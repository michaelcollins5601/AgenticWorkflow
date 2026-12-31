#!/usr/bin/env python3
"""Profile-scoped staged-file and protected-branch checks for Git hooks."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path, PurePosixPath

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentic_workflow.profile import Profile, ProfileError, Scopes, inside


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL, timeout=5)


def staged_paths(repo: Path) -> list[str]:
    data = git(repo, "diff", "--cached", "--name-only", "--diff-filter=ACMRT", "-z")
    return [name.decode("utf-8", errors="surrogateescape") for name in data.split(b"\0") if name]


def private_directory(path: PurePosixPath, profile: Profile) -> bool:
    for entry in profile.private_directories:
        relative = PurePosixPath(entry)
        if len(relative.parts) == 1:
            if entry in path.parts:
                return True
        elif path.is_relative_to(relative):
            return True
    return False


def belongs_to_local_configuration(name: str, profile: Profile) -> bool:
    local_names = set(profile.document_paths)
    local_names.add("AGENTS.md")
    for file in (profile.path, *profile.document_paths.values()):
        if inside(file, profile.repo):
            local_names.add(file.relative_to(profile.repo).as_posix())
    return (name in local_names or name in {".codex/hooks.json", ".claude/settings.json"}
            or name.startswith((".agents/skills/", ".claude/skills/")))


def staged_private_path(repo: Path, name: str, profile: Profile) -> bool:
    path = PurePosixPath(name)
    if private_directory(path, profile) or path.name in profile.private_names or path.suffix.lower() in {".p12", ".pfx"}:
        return True
    if name in {".claude/settings.local.json", ".codex/hooks.local.json", ".codex/config.local.toml"}:
        return True
    # The explicit state directory and profile file are private even when stored inside a worktree.
    actual = repo / Path(name)
    relative_state = profile.state_dir.relative_to(profile.repo) if inside(profile.state_dir, profile.repo) else None
    if relative_state is not None and inside(Path(name), relative_state):
        return True
    if inside(profile.path, profile.repo) and Path(name) == profile.path.relative_to(profile.repo):
        return True
    scoped_config = belongs_to_local_configuration(name, profile)
    key_material = path.suffix.lower() in {".pem", ".key"}
    if not scoped_config and not key_material:
        return False
    size = int(git(repo, "cat-file", "-s", ":" + name).strip())
    if size > 256 * 1024:
        return False
    data = git(repo, "show", ":" + name)
    if key_material and b"PRIVATE KEY-----" in data:
        return True
    if scoped_config:
        local_paths = {profile.root, profile.repo, profile.state_dir, profile.path}
        for local_path in local_paths:
            plain = str(local_path).encode("utf-8")
            escaped = json.dumps(str(local_path), ensure_ascii=True)[1:-1].encode("utf-8")
            if plain in data or escaped in data:
                return True
        # Git stores a link target as blob content. Resolve only the target text, never
        # read the linked file; ordinary relative in-repository documentation links are portable.
        index = git(repo, "ls-files", "--stage", "--", name)
        if index.startswith(b"120000 "):
            try:
                link = Path(data.decode("utf-8"))
                destination = (actual.parent / link).resolve()
            except (UnicodeError, ValueError, OSError):
                return False
            if destination in profile.document_paths.values() and (link.is_absolute() or not inside(destination, repo)):
                return True
            if inside(destination, profile.state_dir) or destination == profile.path:
                return True
            if inside(destination, profile.root) and (link.is_absolute() or not inside(destination, repo)):
                return True
    return False


def pre_commit(repo: Path, profile: Profile) -> tuple[list[str], list[str]]:
    violations = []
    advisories = []
    for name in staged_paths(repo):
        if staged_private_path(repo, name, profile):
            violations.append("Known private or credential path is staged. Review the staged files.")
        elif PurePosixPath(name).suffix.lower() in profile.raw_advisory_suffixes:
            advisories.append("A configured raw-data format is staged. Confirm the material is permitted to be shared.")
    return list(dict.fromkeys(violations)), list(dict.fromkeys(advisories))


def pre_push(lines, profile: Profile) -> tuple[list[str], list[str]]:
    violations = []
    process = f"use a task PR to {profile.pr_base}." if profile.pr_base else "use the project's reviewed integration process."
    for line in lines:
        fields = line.split()
        if len(fields) == 4 and fields[2] in profile.protected_branches:
            violations.append(f"Direct update of protected branch {fields[2]} is prohibited; {process}")
    return list(dict.fromkeys(violations)), []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, help="Absolute project profile JSON path")
    parser.add_argument("hook", choices=("pre-commit", "pre-push"))
    parser.add_argument("hook_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        profile = Profile.load(args.profile)
    except ProfileError as error:
        print(f"Workflow SDD: invalid profile. {error}", file=sys.stderr)
        return 2
    scope = Scopes(profile).find(Path.cwd())
    if scope is None or not scope.repository:
        return 0
    mode = profile.mode_for("git")
    try:
        if args.hook == "pre-commit":
            violations, advisories = pre_commit(scope.directory, profile)
        else:
            violations, advisories = pre_push(sys.stdin, profile)
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Workflow SDD: Git check could not inspect the change. Review the staged files or push target.", file=sys.stderr)
        return 0
    for alert in advisories:
        print(f"Workflow SDD advisory: {alert}", file=sys.stderr)
    for alert in violations:
        print(f"Workflow SDD {mode}: {alert}", file=sys.stderr)
    return int(mode == "enforce" and bool(violations))


if __name__ == "__main__":
    raise SystemExit(main())
