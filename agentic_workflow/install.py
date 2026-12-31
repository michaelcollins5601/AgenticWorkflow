"""Install a project-specific view and hook configuration without copying the runtime."""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .identity import project_identity, registry_root

CENTRAL = Path(__file__).resolve().parents[1]
DOCUMENTS = (
    "AGENTS.md", "MISSION.md", "ROADMAP.md", "BUGS.md", "DEVELOPMENT.md",
    "COMPLETED.md", "INSIGHTS.md", "DECISIONS.md", "ARCHITECTURE.md",
)
PROVIDERS = ("codex", "claude")
DEFAULT_SHARED = {"MISSION.md", "ROADMAP.md", "ARCHITECTURE.md"}
EVENT_MATCHER = (
    r"^(?:Bash|PowerShell|apply_patch|Edit|Write|MultiEdit|NotebookEdit|"
    r"exec_command|shell|run_command|terminal|exec|js|python|node_repl|"
    r"mcp__.*(?:write|edit|apply_patch|delete|remove|create|update|commit|push|"
    r"exec|shell|run_command|terminal|js|python|node_repl).*)$"
)
MANAGED_START = "<!-- agentic-workflow:begin -->"
MANAGED_END = "<!-- agentic-workflow:end -->"


class InstallError(RuntimeError):
    pass


def git(path: Path, *args: str, required: bool = True) -> str | None:
    result = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True)
    if result.returncode == 0:
        return result.stdout.rstrip("\n")
    if required:
        raise InstallError(f"Git {' '.join(args)} failed in {path}: {result.stderr.strip()}")
    return None


@dataclass(frozen=True)
class Project:
    repository: Path
    worktree: Path
    common: Path
    worktrees: tuple[Path, ...]
    project_id: str

    @property
    def registry(self) -> Path:
        return registry_root() / "projects" / self.project_id

    @property
    def profile(self) -> Path:
        return self.registry / "profile.json"


def discover(path: Path) -> Project:
    cwd = path.expanduser().resolve()
    if not cwd.is_dir():
        raise InstallError(f"Project directory does not exist: {cwd}")
    identity = project_identity(cwd)
    if identity is None:
        raise InstallError(f"Not a registered Git worktree: {cwd}")
    worktree = Path(git(cwd, "rev-parse", "--show-toplevel")).resolve()
    listing = git(cwd, "worktree", "list", "--porcelain", "-z")
    paths = tuple(Path(line.removeprefix("worktree ")).resolve() for line in listing.split("\0")
                  if line.startswith("worktree ") and Path(line.removeprefix("worktree ")).is_dir())
    if not paths or worktree not in paths:
        raise InstallError("Could not resolve a non-bare registered Git worktree.")
    if paths[0] != identity.repository:
        raise InstallError("Main worktree is unavailable; use an explicit migration.")
    return Project(identity.repository, worktree, identity.common_dir, paths, identity.project_id)


def exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def symlink_parent(worktree: Path, path: Path) -> bool:
    return any(parent.is_symlink() for parent in path.parents if parent != worktree and parent.is_relative_to(worktree))


def tracked(worktree: Path, path: Path) -> bool:
    try:
        relative = path.relative_to(worktree)
    except ValueError:
        return False
    return git(worktree, "ls-files", "--error-unmatch", "--", relative.as_posix(), required=False) is not None


def known_branch(project: Project) -> str:
    remote = git(project.repository, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", required=False)
    if remote and remote.startswith("origin/"):
        return remote.removeprefix("origin/")
    for branch in ("main", "master"):
        if git(project.repository, "show-ref", "--verify", f"refs/heads/{branch}", required=False):
            return branch
    current = git(project.repository, "symbolic-ref", "--short", "HEAD", required=False)
    return current or "main"


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise InstallError(f"Could not read {path}: {error}") from error
    if not isinstance(data, dict):
        raise InstallError(f"Expected a JSON object in {path}")
    return data


@dataclass
class Changes:
    dry_run: bool
    actions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    excludes: set[str] = field(default_factory=set)

    def note(self, text: str) -> None:
        self.actions.append(text)

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def directory(self, path: Path, *, private: bool = False) -> None:
        if path.is_dir():
            return
        if exists(path):
            raise InstallError(f"Cannot create a directory over {path}")
        if not self.dry_run:
            path.mkdir(parents=True, exist_ok=True, mode=0o700 if private else 0o755)

    def text(self, path: Path, content: str, *, replace: bool = False, executable: bool = False) -> bool:
        if exists(path):
            if path.is_symlink() or not path.is_file():
                self.warn(f"Preserved existing path {path}")
                return False
            if path.read_text(encoding="utf-8") == content:
                return True
            if not replace:
                self.warn(f"Preserved existing file {path}")
                return False
        self.note(f"{'Update' if exists(path) else 'Create'} {path}")
        if not self.dry_run:
            self.directory(path.parent)
            if replace:
                path.write_text(content, encoding="utf-8")
            else:
                with path.open("x", encoding="utf-8") as stream:
                    stream.write(content)
            if executable:
                path.chmod(0o755)
        return True

    def link(self, path: Path, target: Path) -> bool:
        if path.is_symlink() and path.resolve() == target.resolve():
            return True
        if exists(path):
            self.warn(f"Preserved existing path {path}")
            return False
        self.note(f"Link {path} -> {target}")
        if not self.dry_run:
            self.directory(path.parent)
            path.symlink_to(target, target_is_directory=target.is_dir())
        return True


def ignore(project: Project, changes: Changes, *paths: str) -> None:
    exclude = project.common / "info/exclude"
    contents = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    existing = set(contents.splitlines()) | changes.excludes
    new = [f"/{path}" for path in sorted(set(paths)) if f"/{path}" not in existing]
    if not new:
        return
    changes.excludes.update(new)
    changes.note(f"Add scoped local Git excludes in {exclude}: {', '.join(new)}")
    if not changes.dry_run:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as stream:
            stream.write("\n# Agentic Workflow local artifacts\n" + "\n".join(new) + "\n")


def new_profile(project: Project, storage: str, shared: set[str], display_name: str,
                pr_base: str, protected: list[str]) -> dict:
    private = project.registry / "knowledge"
    view = project.repository / "agentic-workflow"
    knowledge = view if storage == "git" else private
    docs = {name: str((view if name in shared else private) / name) for name in DOCUMENTS}
    specs = (view if "specs" in shared else private) / "specs"
    private_paths = [f"agentic-workflow/{name}" for name in DOCUMENTS if name not in shared]
    if "specs" not in shared:
        private_paths.append("agentic-workflow/specs")
    private_paths.extend(("agentic-workflow/skill", ".agents/skills/agentic-workflow",
                          ".claude/skills/agentic-workflow"))
    return {
        "schema_version": 1,
        "project_id": project.project_id,
        "display_name": display_name,
        "repository": str(project.repository),
        "knowledge_root": str(knowledge),
        "state_dir": str(project.registry / "state"),
        "storage": storage,
        "document_paths": docs,
        "spec_roots": [str(specs)],
        "protected_branches": protected,
        "pr_base": pr_base,
        "private_directories": private_paths,
        "private_names": [".env", ".env.local", ".env.production", "auth.json", "credentials.json",
                          "id_rsa", "id_ed25519", "id_ecdsa", "CLAUDE.local.md"],
        "raw_advisory_suffixes": [],
        "modes": {"codex": "warn", "claude": "warn", "git": "warn"},
        "validation_commands": [],
        "authorities": {},
    }


def is_private(path: Path, project: Project) -> bool:
    return not path.is_relative_to(project.repository)


def bridge_text() -> str:
    links = "\n".join(f"- [{name}](agentic-workflow/{name})" for name in DOCUMENTS)
    return (f"{MANAGED_START}\n# Agentic Workflow\n\n"
            "Read [AGENTS.md](agentic-workflow/AGENTS.md), scan [BUGS.md](agentic-workflow/BUGS.md) "
            "and [DEVELOPMENT.md](agentic-workflow/DEVELOPMENT.md) at task start. Use the canonical document paths "
            "reported by `agentic-workflow doctor` when working across linked worktrees. Follow existing repository instructions.\n\n"
            f"{links}\n- [Task specification template](agentic-workflow/specs/SPEC-TEMPLATE.md)\n"
            "- [Workflow skill](agentic-workflow/skill/SKILL.md)\n"
            f"{MANAGED_END}\n")


def install_bridge(project: Project, worktree: Path, changes: Changes, managed: bool) -> None:
    path = worktree / "AGENTS.md"
    block = bridge_text()
    if not exists(path):
        ignore(project, changes, "AGENTS.md")
        changes.text(path, block)
        return
    if path.is_symlink() or not path.is_file():
        changes.warn(f"Kept existing instructions {path}; link the workflow policy manually if needed.")
        return
    content = path.read_text(encoding="utf-8")
    if block.strip() in content:
        return
    if not managed:
        changes.warn(f"Kept existing instructions {path}; use --managed-instructions to append a managed pointer.")
        return
    if MANAGED_START in content or MANAGED_END in content:
        changes.warn(f"Kept existing managed block at {path}; inspect it before migration.")
        return
    changes.text(path, content.rstrip() + "\n\n" + block, replace=True)


def install_document_view(project: Project, profile: dict, changes: Changes) -> None:
    paths = {name: Path(path) for name, path in profile["document_paths"].items()}
    specs = Path(profile["spec_roots"][0])
    for name, path in paths.items():
        changes.text(path, (CENTRAL / "templates" / name).read_text(encoding="utf-8"))
    changes.text(specs / "SPEC-TEMPLATE.md", (CENTRAL / "templates/SPEC-TEMPLATE.md").read_text(encoding="utf-8"))
    if profile.get("storage") == "mixed":
        private_root = Path(profile["knowledge_root"])
        for name, target in [*paths.items(), ("specs", specs)]:
            if not is_private(target, project):
                changes.link(private_root / name, target)
    for worktree in project.worktrees:
        view = worktree / "agentic-workflow"
        if view.is_symlink() or (exists(view) and not view.is_dir()):
            changes.warn(f"Preserved user-owned IDE view {view}; use canonical document paths directly.")
            continue
        changes.directory(view)
        for name, target in [*paths.items(), ("specs", specs)]:
            link = view / name
            if link == target:
                continue
            if not is_private(target, project):
                # Shared docs are versioned. A linked worktree obtains its own copies from Git.
                # The profile continues to resolve the canonical shared files in the main checkout.
                if not exists(link):
                    changes.warn(f"Shared document {link} is not present in this branch; use the profile's canonical path.")
                continue
            if tracked(worktree, link):
                changes.warn(f"Kept tracked path {link}; local document remains in the profile's knowledge root.")
                continue
            if not exists(link) or (link.is_symlink() and link.resolve() == target.resolve()):
                ignore(project, changes, f"agentic-workflow/{name}")
            changes.link(link, target)
        skill = view / "skill"
        if not tracked(worktree, skill):
            if not exists(skill):
                ignore(project, changes, "agentic-workflow/skill")
            changes.link(skill, CENTRAL / "skills/agentic-workflow")


def hook_definition(provider: str, profile_path: Path) -> dict:
    command = shlex.join([sys.executable, "-B", str(CENTRAL / "agentic_workflow/adapter.py"),
                          "--profile", str(profile_path), "--provider", provider])
    matchers = {"SessionStart": "startup|resume|clear|compact|fork", "SubagentStart": None,
                "UserPromptSubmit": None, "PreToolUse": EVENT_MATCHER, "PostToolUse": EVENT_MATCHER,
                "Stop": None, "SubagentStop": None}
    hooks = {}
    for event, matcher in matchers.items():
        group = {"hooks": [{"type": "command", "command": command, "timeout": 12,
                            "statusMessage": f"Agentic Workflow {event}"}]}
        if matcher:
            group["matcher"] = matcher
        hooks[event] = [group]
    return {"hooks": hooks}


def hooks_present(config: dict, expected: dict) -> bool:
    all_hooks = config.get("hooks", {})
    if not isinstance(all_hooks, dict):
        return False
    return all(isinstance(all_hooks.get(event), list) and group in all_hooks[event]
               for event, groups in expected["hooks"].items() for group in groups)


def install_provider(project: Project, provider: str, changes: Changes, *, merge: bool) -> bool:
    relative = ".codex/hooks.json" if provider == "codex" else ".claude/settings.local.json"
    path = project.repository / relative
    if symlink_parent(project.repository, path):
        changes.warn(f"Preserved provider configuration through user-owned parent link: {path}")
        return False
    if provider == "codex":
        config_toml = project.repository / ".codex/config.toml"
        if config_toml.is_file() and not exists(path) and not merge:
            changes.warn(f"Kept existing Codex config {config_toml}; review existing hooks or explicitly use --merge-hooks.")
            return False
    expected = hook_definition(provider, project.profile)
    if exists(path):
        try:
            config = read_json(path)
        except InstallError as error:
            changes.warn(str(error) + "; preserved")
            return False
        if not hooks_present(config, expected):
            if tracked(project.repository, path) or path.is_symlink() or not merge:
                changes.warn(f"Preserved existing {provider} settings {path}; manually merge definitions or use --merge-hooks for an untracked file.")
                return False
            hooks = config.setdefault("hooks", {})
            if not isinstance(hooks, dict):
                raise InstallError(f"Cannot merge non-object hooks setting in {path}")
            for event, groups in expected["hooks"].items():
                event_groups = hooks.setdefault(event, [])
                if not isinstance(event_groups, list):
                    raise InstallError(f"Cannot merge non-list event {event} in {path}")
                for group in groups:
                    if group in event_groups:
                        continue
                    commands = [h for old in event_groups if isinstance(old, dict)
                                for h in old.get("hooks", []) if isinstance(h, dict)]
                    if any(h.get("statusMessage") == f"Agentic Workflow {event}" for h in commands):
                        changes.warn(f"Kept existing Agentic Workflow hook for {event}; inspect {path} before migration.")
                        return False
                    event_groups.append(group)
            ignore(project, changes, relative)
            changes.text(path, json.dumps(config, indent=2) + "\n", replace=True)
    else:
        ignore(project, changes, relative)
        changes.text(path, json.dumps(expected, indent=2) + "\n")
    # Linked Codex worktrees require an explicit local entry in currently tested clients.
    # Claude local settings are discovered at the main worktree.
    for worktree in project.worktrees:
        if provider == "codex" and worktree != project.repository:
            link = worktree / relative
            if symlink_parent(worktree, link):
                changes.warn(f"Preserved user-owned provider directory link: {link}")
            elif not tracked(worktree, link):
                if not exists(link) or (link.is_symlink() and link.resolve() == path.resolve()):
                    ignore(project, changes, relative)
                changes.link(link, path)
            else:
                changes.warn(f"Kept tracked Codex settings {link}; review its hook configuration.")
        skill_path = worktree / (".agents/skills/agentic-workflow" if provider == "codex"
                                 else ".claude/skills/agentic-workflow")
        if symlink_parent(worktree, skill_path):
            changes.warn(f"Preserved user-owned skill directory link: {skill_path}")
        elif not tracked(worktree, skill_path):
            if not exists(skill_path):
                ignore(project, changes, skill_path.relative_to(worktree).as_posix())
            changes.link(skill_path, CENTRAL / "skills/agentic-workflow")
    return True


def install_git_hooks(project: Project, changes: Changes) -> bool:
    directory = project.registry / "git-hooks"
    old = git(project.repository, "config", "--get", "core.hooksPath", required=False)
    if old:
        configured = Path(old).expanduser()
        if not configured.is_absolute():
            configured = project.repository / configured
        if configured.resolve() != directory.resolve():
            changes.warn(f"Kept configured Git hooksPath {old}; explicit migration/chain is required before installing workflow hooks.")
            return False
    else:
        default = Path(git(project.repository, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
        if default.is_dir() and any(not path.name.endswith(".sample") for path in default.iterdir()):
            changes.warn(f"Kept existing Git hooks in {default}; explicit migration/chain is required.")
            return False
    command = shlex.join([sys.executable, "-B", str(CENTRAL / "agentic_workflow/git_guard.py"),
                          "--profile", str(project.profile)])
    for event in ("pre-commit", "pre-push"):
        wrapper = f"#!/bin/sh\nset -eu\nexec {command} {event} \"$@\"\n"
        if not changes.text(directory / event, wrapper, executable=True):
            changes.warn("Git hook wrappers were not installed because a file already exists.")
            return False
    if not old:
        changes.note(f"Set local core.hooksPath to {directory}")
        if not changes.dry_run:
            git(project.repository, "config", "--local", "core.hooksPath", str(directory))
    return True


def init_project(project: Project, *, storage: str, shared: set[str], providers: tuple[str, ...],
                 display_name: str, pr_base: str, protected: list[str], git_hooks: bool,
                 merge_hooks: bool = False, managed: bool = False, dry_run: bool = False) -> tuple[dict, Changes]:
    changes = Changes(dry_run)
    if project.profile.exists():
        profile = read_json(project.profile)
        if profile.get("project_id") != project.project_id or Path(profile.get("repository", "/")).resolve() != project.repository:
            raise InstallError("Existing profile belongs to a different repository; use explicit migration.")
        if profile.get("storage") != storage:
            raise InstallError("Existing storage differs; choose the existing storage or explicitly migrate documents.")
        # Preserve all user-edited settings, modes, and document paths.
    else:
        profile = new_profile(project, storage, shared, display_name, pr_base, protected)
        for value in [*profile["document_paths"].values(), *profile["spec_roots"]]:
            path = Path(value)
            if path.is_relative_to(project.repository) and (path.is_symlink() or symlink_parent(project.repository, path)):
                raise InstallError(f"Shared canonical path is a user-owned link; choose a different storage policy: {path}")
        changes.directory(project.registry, private=True)
        changes.text(project.profile, json.dumps(profile, indent=2, ensure_ascii=False) + "\n")
    for name, canonical in profile["document_paths"].items():
        if name == "AGENTS.md":
            continue
        candidates = (project.repository / name, project.repository / "docs" / name)
        for candidate in candidates:
            if candidate.is_file() and candidate.resolve() != Path(canonical).resolve():
                changes.warn(f"Found existing project document {candidate}; preserved it. Reconcile it with the selected canonical document during onboarding.")
    changes.directory(Path(profile["state_dir"]), private=True)
    install_document_view(project, profile, changes)
    for worktree in project.worktrees:
        install_bridge(project, worktree, changes, managed)
    for provider in providers:
        install_provider(project, provider, changes, merge=merge_hooks)
    if git_hooks:
        install_git_hooks(project, changes)
    return profile, changes
