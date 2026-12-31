"""Command line entry point for the portable Agentic Workflow installation."""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

from .identity import registry_root
from .install import (
    CENTRAL, DEFAULT_SHARED, DOCUMENTS, PROVIDERS, InstallError, discover,
    exists, git, hook_definition, hooks_present, init_project, known_branch, read_json, tracked,
)


def choices(value: str) -> tuple[str, ...]:
    if value.strip().casefold() == "none":
        return ()
    return tuple(dict.fromkeys(item.strip() for item in value.split(",") if item.strip()))


def document_choices(value: str) -> set[str]:
    result = set()
    for item in choices(value):
        if item.casefold() == "specs":
            result.add("specs")
            continue
        name = item.upper().removesuffix(".MD") + ".md"
        if name not in DOCUMENTS:
            raise InstallError(f"Unknown shared document {item}; choose names from {', '.join(DOCUMENTS)} or specs.")
        result.add(name)
    return result


def ask(label: str, default: str) -> str:
    return input(f"{label} [{default}]: ").strip() or default


def init(args: argparse.Namespace) -> int:
    project = discover(Path(args.path))
    prior = read_json(project.profile) if project.profile.is_file() else None
    interactive = sys.stdin.isatty() and not args.dry_run and prior is None
    storage = args.storage or (prior or {}).get("storage") or (
        ask("Document storage (local/git/mixed)", "local") if interactive else "local"
    )
    if storage not in {"local", "git", "mixed"}:
        raise InstallError("Choose local, git, or mixed storage.")
    if storage == "git":
        shared = {*DOCUMENTS, "specs"}
    elif storage == "local":
        shared = set()
    elif prior:
        shared = {name for name, path in prior["document_paths"].items()
                  if Path(path).is_relative_to(project.repository)}
        if Path(prior["spec_roots"][0]).is_relative_to(project.repository):
            shared.add("specs")
    else:
        raw = args.shared_docs if args.shared_docs is not None else (
            ask("Shared files separated by commas, or none", ",".join(sorted(DEFAULT_SHARED)))
            if interactive else ",".join(sorted(DEFAULT_SHARED))
        )
        shared = document_choices(raw)
    if args.shared_docs is not None and storage != "mixed":
        raise InstallError("--shared-docs requires --storage mixed.")
    if prior and args.shared_docs is not None and document_choices(args.shared_docs) != shared:
        raise InstallError("Changing existing shared documents requires an explicit storage migration.")
    provider_text = args.providers if args.providers is not None else (
        ask("Install local advisory provider hooks (codex,claude or none)", "codex,claude")
        if interactive else "codex,claude"
    )
    providers = choices(provider_text)
    if any(provider not in PROVIDERS for provider in providers):
        raise InstallError("Choose providers codex, claude, codex,claude, or none.")
    base = args.pr_base or (prior or {}).get("pr_base") or (
        ask("PR base branch", known_branch(project)) if interactive else known_branch(project)
    )
    protected = list(choices(args.protected_branches)) if args.protected_branches is not None else (
        (prior or {}).get("protected_branches") or list(choices(
            ask("Protected branches separated by commas, or none", base) if interactive else base
        ))
    )
    git_hooks = args.install_git_hooks if args.install_git_hooks is not None else (
        ask("Install local advisory Git hooks if no existing hooks are active (yes/no)", "yes").lower() == "yes"
        if interactive else True
    )
    display_name = args.display_name or (prior or {}).get("display_name") or project.repository.name
    if interactive and args.storage is None and any(shared) and ask("Allow the selected workflow templates to be Git-shareable (yes/no)", "no").lower() != "yes":
        raise InstallError("No files created. Select local storage, or run with explicit --storage/--shared-docs.")
    profile, changes = init_project(project, storage=storage, shared=shared, providers=providers,
        display_name=display_name, pr_base=base, protected=protected, git_hooks=git_hooks,
        merge_hooks=args.merge_hooks, managed=args.managed_instructions, dry_run=args.dry_run)
    print(f"{'Dry run' if args.dry_run else 'Project initialized'}: {profile['display_name']}")
    print(f"Profile: {project.profile}\nStorage: {storage}")
    for action in changes.actions:
        print(f"  {action}")
    for warning in changes.warnings:
        print(f"  Preserved: {warning}")
    if not args.dry_run:
        print("Review provider trust prompts and run `agentic-workflow doctor` before enabling enforcement.")
    return 0


def profile_for(path: str, explicit: str | None):
    project = discover(Path(path))
    profile_path = Path(explicit).expanduser().resolve() if explicit else project.profile
    if not profile_path.is_file():
        raise InstallError(f"No workflow profile found at {profile_path}. Run `agentic-workflow init --dry-run` first.")
    profile = read_json(profile_path)
    if Path(profile.get("repository", "/")).resolve() != project.repository:
        raise InstallError("Profile repository does not match the selected Git common directory.")
    return project, profile_path, profile


def doctor(args: argparse.Namespace) -> int:
    from .profile import Profile, ProfileError
    project, profile_path, data = profile_for(args.path, args.profile)
    try:
        profile = Profile.load(profile_path)
    except ProfileError as error:
        raise InstallError(f"Invalid workflow profile: {error}") from error
    print(f"Project: {data['display_name']}\nProfile: {profile_path}\nRepository: {project.repository}")
    warnings = []
    for name, value in data.get("document_paths", {}).items():
        document = Path(value)
        print(f"{'OK' if document.is_file() else 'MISSING'} document {name}: {document}")
        if not document.is_file():
            warnings.append(f"Missing document {name}")
    for spec_root in data.get("spec_roots", []):
        path = Path(spec_root)
        if not path.is_dir():
            warnings.append(f"Missing specification root {path}")
    state = Path(data["state_dir"])
    if not state.is_dir():
        warnings.append(f"Missing state directory {state}")
    modes = data.get("modes", {})
    print("Modes: " + ", ".join(f"{key}={modes.get(key, 'warn')}" for key in ("codex", "claude", "git")))
    print("Workflow features: " + (", ".join(sorted(k for k,v in profile.workflow_features.items() if v)) or "off"))
    print(f"Knowledge check: {profile.knowledge_check}")
    print(f"Simplify: {profile.simplify['mode']}")
    for worktree in project.worktrees:
        bridge = worktree / "AGENTS.md"
        if not bridge.is_file():
            warnings.append(f"Missing root AGENTS.md in {worktree}")
        print(f"Worktree: {worktree} ({'instructions found' if bridge.is_file() else 'no instructions'})")
        if bridge.is_file():
            instructions = bridge.read_text(encoding="utf-8")
            if "<!-- agentic-workflow:begin -->" in instructions:
                managed = instructions.split("<!-- agentic-workflow:begin -->", 1)[1].split("<!-- agentic-workflow:end -->", 1)[0]
                for target in re.findall(r"\]\((agentic-workflow/[^)]+)\)", managed):
                    if not (worktree / target).exists():
                        warnings.append(f"Managed IDE link missing: {worktree / target}; use the canonical profile path until shared docs are synchronized.")
        for name, canonical in data.get("document_paths", {}).items():
            target = Path(canonical)
            view = worktree / "agentic-workflow" / name
            if not target.is_relative_to(project.repository):
                if not view.is_symlink() or view.resolve() != target.resolve():
                    warnings.append(f"Private IDE link missing or different: {view}")
                elif git(worktree, "check-ignore", "-q", str(view), required=False) is None:
                    warnings.append(f"Private IDE link is not ignored: {view}")
        for provider, relative in (("codex", ".codex/hooks.json"), ("claude", ".claude/settings.local.json")):
            source = worktree / relative if provider == "codex" else project.repository / relative
            if source.is_file():
                try:
                    matched = hooks_present(read_json(source), hook_definition(provider, profile_path))
                except InstallError:
                    matched = False
                print(f"  {provider} hooks: {'definitions present' if matched else 'existing configuration; verify manually'}")
                if not matched:
                    print(f"  Review {provider} configuration manually before enabling workflow enforcement.")
            else:
                print(f"  {provider} hooks: not installed")
    configured = git(project.repository, "config", "--get", "core.hooksPath", required=False)
    print(f"Git hooksPath: {configured or '(default)'}")
    if configured:
        directory = Path(configured).expanduser()
        if not directory.is_absolute():
            directory = project.repository / directory
        for event in ("pre-commit", "pre-push"):
            hook = directory / event
            if not hook.is_file() or not os.access(hook, os.X_OK):
                print(f"  {event}: no executable configured wrapper; verify custom hooks if applicable.")
            elif str(profile_path) not in hook.read_text(encoding="utf-8", errors="replace"):
                print(f"  {event}: existing custom wrapper; verify manually.")
            else:
                print(f"  {event}: explicit profile wrapper present")
    for message in dict.fromkeys(warnings):
        print(f"CHECK: {message}")
    print("Provider trust and live lifecycle execution must be verified in the provider; doctor only inspects local configuration.")
    return 1 if warnings else 0


def onboard(args: argparse.Namespace) -> int:
    project, profile_path, data = profile_for(args.path, args.profile)
    prompt = (f"Set up the Agentic Workflow knowledge for {data['display_name']}. Read the explicit profile at {profile_path} "
              f"and its canonical AGENTS.md. Inspect the existing repository at {project.worktree}, without changing code. "
              "Summarize existing documentation, architecture and development conventions. Ask focused questions about the "
              "project mission, initial roadmap, decision authority, validation commands and preferred branch/approval policy. "
              "Fill only the user-approved context into the canonical workflow document paths. Preserve existing instructions, "
              "private data and current development work. Keep the conversation concise. Do not enable enforcement, alter production "
              "code, commit, push or deploy during onboarding. Clearly mark proposals and unresolved decisions.")
    if not args.launch:
        print(prompt)
        return 0
    if not sys.stdin.isatty():
        raise InstallError("--launch requires an interactive terminal; omit it for a copy/paste prompt.")
    if not shutil.which(args.provider):
        raise InstallError(f"The {args.provider} CLI is not installed or not on PATH.")
    return subprocess.run([args.provider, prompt], cwd=project.worktree).returncode


def run_tests(directory: Path) -> bool:
    return subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"], cwd=directory).returncode == 0


def update(args: argparse.Namespace) -> int:
    if git(CENTRAL, "status", "--porcelain"):
        raise InstallError("The central checkout contains local changes; finish or preserve them before updating.")
    upstream = git(CENTRAL, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}", required=False)
    if not upstream:
        raise InstallError("The central checkout has no configured upstream; no download or merge was attempted.")
    if not args.apply:
        print(f"Preview: fetch and verify {upstream} in an isolated worktree, then fast-forward {CENTRAL} only if tests pass. Use update --apply.")
        return 0
    remote = upstream.split("/", 1)[0]
    git(CENTRAL, "fetch", remote)
    head = git(CENTRAL, "rev-parse", "HEAD")
    candidate = git(CENTRAL, "rev-parse", "@{upstream}")
    if head == candidate:
        print("Central checkout is current. Verifying tests.")
        return 0 if run_tests(CENTRAL) else 1
    if git(CENTRAL, "merge-base", "--is-ancestor", head, candidate, required=False) is None:
        raise InstallError("The update is not a fast-forward; resolve the branch explicitly.")
    temp = Path(tempfile.mkdtemp(prefix="agentic-workflow-update-"))
    worktree = temp / "candidate"
    git(CENTRAL, "worktree", "add", "--detach", str(worktree), candidate)
    try:
        if not run_tests(worktree):
            raise InstallError("Candidate tests failed; central checkout was not updated.")
    finally:
        if git(worktree, "status", "--porcelain"):
            raise InstallError(f"Tests left changes in candidate worktree {worktree}; preserved for review.")
        git(CENTRAL, "worktree", "remove", str(worktree))
        temp.rmdir()
    if git(CENTRAL, "status", "--porcelain") or git(CENTRAL, "rev-parse", "HEAD") != head:
        raise InstallError("Central checkout changed while testing; retry after resolving concurrent work.")
    git(CENTRAL, "merge", "--ff-only", candidate)
    print(f"Updated to {candidate[:12]} after candidate tests. Project profiles were preserved; review provider hooks before continuing.")
    return 0


def atomic_json(path: Path, data: dict) -> None:
    if path.is_symlink():
        raise InstallError(f"Refusing to replace user-owned symlink {path}")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix="workflow-config-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def discovery_paths(provider: str) -> tuple[Path, Path]:
    marker = registry_root() / "discovery/opt-in.json"
    if provider == "codex":
        destination = Path(os.getenv("CODEX_HOME", str(Path.home() / ".codex"))) / "hooks.json"
    else:
        destination = Path(os.getenv("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude"))) / "settings.json"
    return marker, destination.expanduser().parent.resolve() / destination.name


def discovery(args: argparse.Namespace) -> int:
    providers = args.provider or list(PROVIDERS)
    marker = registry_root() / "discovery/opt-in.json"
    opted_in = read_json(marker).get("providers", []) if marker.is_file() else []
    if not isinstance(opted_in, list) or any(provider not in PROVIDERS for provider in opted_in):
        raise InstallError("Invalid discovery opt-in config; review it manually.")
    enabled = set(opted_in)
    if args.action == "status":
        for provider in providers:
            print(f"{provider}: {'enabled' if provider in enabled else 'disabled'} ({discovery_paths(provider)[1]})")
        return 0
    if not args.provider:
        raise InstallError("Explicitly choose --provider codex or --provider claude when enabling or disabling discovery.")
    for provider in providers:
        _, destination = discovery_paths(provider)
        command = shlex.join([sys.executable, "-B", str(CENTRAL / "agentic_workflow/discovery.py"), "--provider", provider])
        handler = {"type": "command", "command": command, "timeout": 6, "statusMessage": "Agentic Workflow discovery"}
        if destination.is_symlink():
            raise InstallError(f"Preserved user-owned config link {destination}; edit its discovery hook manually.")
        config = read_json(destination) if destination.is_file() else {}
        hooks = config.get("hooks", {})
        if not isinstance(hooks, dict):
            raise InstallError(f"Preserved existing non-object hook settings in {destination}")
        groups = hooks.get("SessionStart", [])
        if not isinstance(groups, list):
            raise InstallError(f"Preserved existing non-list SessionStart settings in {destination}")
        if args.action == "enable":
            if not any(handler in group.get("hooks", []) for group in groups if isinstance(group, dict)):
                groups = [*groups, {"matcher": "startup|resume", "hooks": [handler]}]
                config["hooks"] = {**hooks, "SessionStart": groups}
                atomic_json(destination, config)
            enabled.add(provider)
        else:
            replacement = []
            for group in groups:
                if isinstance(group, dict) and handler in group.get("hooks", []):
                    remaining = [current for current in group["hooks"] if current != handler]
                    if remaining:
                        replacement.append({**group, "hooks": remaining})
                else:
                    replacement.append(group)
            if replacement != groups:
                config["hooks"] = {**hooks, "SessionStart": replacement}
                atomic_json(destination, config)
            enabled.discard(provider)
        atomic_json(marker, {"providers": sorted(enabled)})
        print(f"Discovery {args.action}d for {provider}; existing unrelated settings were preserved.")
    if args.action == "enable":
        print("Review the new SessionStart command in the provider's normal trust workflow. No projects are installed automatically.")
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="agentic-workflow", description=__doc__)
    sub = root.add_subparsers(dest="command", required=True)
    command = sub.add_parser("init", help="Set up a Git project")
    command.add_argument("path", nargs="?", default=".")
    command.add_argument("--dry-run", action="store_true")
    command.add_argument("--storage", choices=("local", "git", "mixed"))
    command.add_argument("--shared-docs", help="Comma-separated names for mixed storage, including specs if desired")
    command.add_argument("--providers", help="Comma-separated codex,claude or none")
    command.add_argument("--pr-base")
    command.add_argument("--protected-branches")
    command.add_argument("--display-name")
    command.add_argument("--install-git-hooks", action=argparse.BooleanOptionalAction, default=None)
    command.add_argument("--merge-hooks", action="store_true")
    command.add_argument("--managed-instructions", action="store_true")
    command.set_defaults(handler=init)
    command = sub.add_parser("doctor", help="Inspect a project profile and integration")
    command.add_argument("path", nargs="?", default=".")
    command.add_argument("--profile")
    command.set_defaults(handler=doctor)
    command = sub.add_parser("onboard", help="Print or launch a project onboarding prompt")
    command.add_argument("path", nargs="?", default=".")
    command.add_argument("--profile")
    command.add_argument("--provider", choices=PROVIDERS, default="codex")
    command.add_argument("--launch", action="store_true")
    command.set_defaults(handler=onboard)
    command = sub.add_parser("update", help="Verify and fast-forward the central checkout")
    command.add_argument("--apply", action="store_true")
    command.set_defaults(handler=update)
    command = sub.add_parser("discovery", help="Explicitly opt in to provider project discovery")
    command.add_argument("action", choices=("status", "enable", "disable"))
    command.add_argument("--provider", action="append", choices=PROVIDERS)
    command.set_defaults(handler=discovery)
    from .simplify_cli import register_command
    from . import validation, review, maintenance
    for module in (validation, review, maintenance):
        module.add_parser(sub)
    register_command(sub)
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.handler(args)
    except (InstallError, OSError, ValueError) as error:
        print(f"Agentic Workflow: {error}", file=sys.stderr)
        return 2
