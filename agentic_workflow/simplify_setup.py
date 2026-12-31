"""Connect Simplify to an existing project without relocating its knowledge."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile

from .install import (
    CENTRAL, MANAGED_END, MANAGED_START, Changes, InstallError, Project, exists,
    existing_cleanup_path, ignore, install_skill_link, tracked,
)
from .profile import Profile, SIMPLIFY_MODES, simplify_config


LEDGER = "CLEANUP.md"


def storage_kind(profile: Profile) -> str:
    kind = profile.storage.get("kind") if isinstance(profile.storage, dict) else profile.storage
    if kind not in {"local", "git", "mixed"}:
        raise InstallError("Unknown project storage model; reconcile the profile before enabling Simplify.")
    return kind


def ledger_path(project: Project, profile: Profile, data: dict, storage: str | None) -> Path:
    kind = storage_kind(profile)
    if storage not in (None, "local", "git"):
        raise InstallError("Choose local or git for CLEANUP.md storage.")
    if storage is not None and kind != "mixed" and storage != kind:
        raise InstallError("Changing document storage requires an explicit project migration.")
    current = data["document_paths"].get(LEDGER)
    if current is not None:
        path = Path(current)
        if path.is_symlink() or path.resolve() != path:
            raise InstallError(f"Preserved user-owned ledger link {path}; select a canonical file first.")
        current_storage = "git" if path.is_relative_to(project.repository) else "local"
        if storage is not None and current_storage != storage:
            raise InstallError("CLEANUP.md is already configured; reconcile its storage explicitly.")
        return path

    selected = storage or ("git" if kind == "git" else "local")
    canonical = (project.repository / "agentic-workflow" if selected == "git" else profile.root) / LEDGER
    if selected == "local" and canonical.is_relative_to(project.repository):
        raise InstallError("This profile has no private knowledge root for a local CLEANUP.md.")
    return existing_cleanup_path(project, profile.root, canonical, shared=selected == "git")


def add_ledger_pointer(project: Project, worktree: Path, changes: Changes) -> None:
    root_policy = worktree / "AGENTS.md"
    if not root_policy.is_file() or root_policy.is_symlink() or tracked(worktree, root_policy):
        return
    content = root_policy.read_text(encoding="utf-8")
    if content.count(MANAGED_START) != 1 or content.count(MANAGED_END) != 1:
        return
    prefix, _, tail = content.partition(MANAGED_START)
    block, _, suffix = tail.partition(MANAGED_END)
    if "agentic-workflow/CLEANUP.md" in block:
        return
    pointer = "\n- [Cleanup register](agentic-workflow/CLEANUP.md) (maintenance only)\n- [Simplify skill](agentic-workflow/simplify/SKILL.md)"
    changes.text(root_policy, prefix + MANAGED_START + block.rstrip() + pointer + "\n" + MANAGED_END + suffix, replace=True)


def expose_ledger(project: Project, canonical: Path, changes: Changes) -> None:
    private = not canonical.is_relative_to(project.repository)
    for worktree in project.worktrees:
        view = worktree / "agentic-workflow"
        if view.is_symlink() or (exists(view) and not view.is_dir()):
            changes.warn(f"Preserved user-owned IDE view {view}; use the canonical ledger path.")
        else:
            if private:
                link = view / LEDGER
                if tracked(worktree, link):
                    changes.warn(f"Kept tracked path {link}; use the private canonical ledger.")
                else:
                    if not exists(link) or (link.is_symlink() and link.resolve() == canonical):
                        ignore(project, changes, f"agentic-workflow/{LEDGER}")
                    changes.link(link, canonical)
            else:
                target = worktree / canonical.relative_to(project.repository)
                if worktree != project.repository and not exists(target):
                    changes.warn(f"Shared ledger {target} is not present in this branch; use the profile's canonical path until integrated.")
            install_skill_link(project, worktree, "agentic-workflow/simplify", "simplify", changes)
            # Add convenience links only where a workflow-owned local pointer already exists.
            expected_shared_path = worktree / "agentic-workflow" / LEDGER
            if (not private and canonical == project.repository / "agentic-workflow" / LEDGER
                    and (expected_shared_path.exists() or (changes.dry_run and worktree == project.repository))) or (
                    private and not tracked(worktree, view / LEDGER)
                    and (changes.dry_run or (view / LEDGER).is_symlink())
                    and (changes.dry_run or (view / LEDGER).resolve() == canonical)):
                add_ledger_pointer(project, worktree, changes)
        # Installed provider configurations or skill links are evidence of prior provider opt-in.
        for skills, config in ((".agents/skills", ".codex/hooks.json"),
                               (".claude/skills", ".claude/settings.local.json")):
            if (worktree / config).is_file() or (project.repository / config).is_file() or (
                    worktree / skills / "agentic-workflow").exists():
                install_skill_link(project, worktree, f"{skills}/simplify", "simplify", changes)


def write_profile_atomically(profile_path: Path, original: bytes, data: dict) -> None:
    if profile_path.read_bytes() != original or profile_path.is_symlink():
        raise InstallError("The profile changed during setup; reconcile it before retrying.")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=profile_path.parent,
                                     prefix=".simplify-profile-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            temporary.chmod(stat.S_IMODE(profile_path.stat().st_mode))
            Profile.load(temporary)
            if profile_path.read_bytes() != original or profile_path.is_symlink():
                raise InstallError("The profile changed during setup; reconcile it before retrying.")
            os.replace(temporary, profile_path)
        finally:
            temporary.unlink(missing_ok=True)


def enable_simplify(project: Project, profile_path: Path, mode: str, *, storage: str | None = None,
                    dry_run: bool = False) -> dict:
    """Enable a mode and provision one canonical project register; preserve all existing content."""
    if mode not in SIMPLIFY_MODES:
        raise InstallError("Simplify mode must be off, warn or auto.")
    if profile_path.is_symlink() or not profile_path.is_file():
        raise InstallError(f"Simplify needs the explicit regular profile file {profile_path}.")
    original = profile_path.read_bytes()
    profile = Profile.load(profile_path)
    if profile.repo != project.repository or profile.project_id != project.project_id:
        raise InstallError("Profile repository or project identity does not match the selected Git common directory.")
    data = json.loads(original)
    data["simplify"] = simplify_config({**profile.simplify, "mode": mode})
    changes = Changes(dry_run)
    canonical = None
    if mode == "off":
        if storage is not None:
            raise InstallError("Choose ledger storage when enabling Simplify in warn or auto mode.")
        canonical = profile.document_paths.get(LEDGER)
    else:
        canonical = ledger_path(project, profile, data, storage)
        data["document_paths"][LEDGER] = str(canonical)
        private_paths = data.setdefault("private_directories", [])
        managed_paths = ("agentic-workflow/simplify", ".agents/skills/simplify", ".claude/skills/simplify")
        if not canonical.is_relative_to(project.repository):
            managed_paths += (f"agentic-workflow/{LEDGER}",)
        private_paths.extend(path for path in managed_paths if path not in private_paths)
        if not exists(canonical):
            changes.text(canonical, (CENTRAL / "templates" / LEDGER).read_text(encoding="utf-8"))
        elif not canonical.is_file() or canonical.is_symlink():
            raise InstallError(f"Preserved existing ledger path {canonical}; reconcile it before enabling Simplify.")
        expose_ledger(project, canonical, changes)
    if data != json.loads(original):
        changes.note(f"Set Simplify mode {mode} in {profile_path}")
        if not dry_run:
            write_profile_atomically(profile_path, original, data)
    return {"mode": mode, "cleanup": str(canonical) if canonical else None, "dry_run": dry_run,
            "actions": changes.actions, "warnings": changes.warnings}
