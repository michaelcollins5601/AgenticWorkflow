"""Identify a Git project consistently from any of its linked worktrees."""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import subprocess


@dataclass(frozen=True)
class RepositoryIdentity:
    repository: Path
    common_dir: Path
    project_id: str


def registry_root() -> Path:
    """Machine-local registry; tests may select a disposable registry."""
    return Path(os.environ.get(
        "AGENTIC_WORKFLOW_HOME", str(Path.home() / ".local/share/agentic-workflow")
    )).expanduser().resolve()


def project_identity(directory: str | Path) -> RepositoryIdentity | None:
    try:
        cwd = Path(directory).expanduser().resolve()
        common = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--path-format=absolute",
             "--show-toplevel", "--git-common-dir"],
            capture_output=True, text=True, timeout=3, check=True,
        ).stdout.splitlines()
        if len(common) != 2:
            return None
        _, common_dir = (Path(line).resolve() for line in common)
        listing = subprocess.run(
            ["git", "-C", str(cwd), "worktree", "list", "--porcelain", "-z"],
            capture_output=True, text=True, timeout=3, check=True,
        ).stdout
        main = next(
            (Path(record.removeprefix("worktree ")).resolve()
             for record in listing.split("\0") if record.startswith("worktree ")),
            None,
        )
        if main is None:
            return None
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None
    slug = re.sub(r"[^a-z0-9]+", "-", main.name.casefold()).strip("-") or "project"
    key = hashlib.sha256(str(common_dir).encode()).hexdigest()[:12]
    return RepositoryIdentity(main, common_dir, slug + "-" + key)


def registered_profile(identity: RepositoryIdentity, registry: Path | None = None) -> Path:
    return (registry or registry_root()) / "projects" / identity.project_id / "profile.json"
