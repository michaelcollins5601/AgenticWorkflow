"""Apply independently rechecked cleanup patches and record compact local findings."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile
from typing import TYPE_CHECKING, Iterable

from .profile import Profile, Scopes, inside

if TYPE_CHECKING:
    from .simplify_scan import Candidate


MAX_BYTES = 2 * 1024 * 1024
COMMAND_TIMEOUT = 60
REGENERATE_TIMEOUT = 30
REGISTER_START = "<!-- agentic-workflow:simplify:begin -->"
REGISTER_END = "<!-- agentic-workflow:simplify:end -->"
TABLE_HEADER = "| ID | Status | Risk | Path / symbol | Reason and evidence | Verification |"
TABLE_DIVIDER = "|---|---|---|---|---|---|"


@dataclass(frozen=True)
class FileSnapshot:
    data: bytes
    mode: int
    identity: tuple[int, int, int, int, int, int]

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def _identity(info: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode)


def _configuration(settings: Profile) -> dict:
    return getattr(settings, "simplify", {}) or {}


def _worktree(settings: Profile, worktree: Path) -> Path:
    root = Path(worktree).resolve(strict=True)
    scope = Scopes(settings).find(root)
    if not scope or not scope.repository or scope.directory != root:
        raise ValueError("Simplify requires a registered project worktree root.")
    return root


def _git(worktree: Path, *arguments: str, timeout: int = 10) -> bytes:
    env = {key: value for key, value in os.environ.items()
           if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
                          "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_QUARANTINE_PATH"}}
    return subprocess.check_output(["git", "-C", str(worktree), "--literal-pathspecs", *arguments],
                                   env=env, stderr=subprocess.DEVNULL, timeout=timeout)


def _check_branch(settings: Profile, worktree: Path) -> None:
    try:
        ref = _git(worktree, "symbolic-ref", "-q", "HEAD").decode().strip()
    except subprocess.SubprocessError as error:
        raise ValueError("Use a named cleanup task branch.") from error
    if (not ref.startswith("refs/heads/") or ref in settings.protected_branches
            or ref == f"refs/heads/{settings.pr_base}"):
        raise ValueError("Use an isolated, named, non-protected cleanup branch.")


@contextmanager
def _project_lock(settings: Profile):
    settings.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (settings.state_dir / ".simplify.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _relative(name: str) -> PurePosixPath:
    relative = PurePosixPath(name)
    if (not name or relative.is_absolute() or str(relative) != name or name in {".", ".."}
            or ".." in relative.parts or "\\" in name or any(ord(char) < 32 for char in name)):
        raise ValueError("Invalid repository-relative cleanup path.")
    return relative


def _path_protected(settings: Profile, relative: PurePosixPath) -> bool:
    config = _configuration(settings)
    if relative.parts[0] in {".git", ".codex", ".claude", ".agents", "agentic-workflow"}:
        return True
    if relative.name in settings.private_names or relative.name.startswith(".env"):
        return True
    if relative.suffix.lower() in {".key", ".pem", ".p12", ".pfx", *settings.raw_advisory_suffixes}:
        return True
    if relative.name in {"AGENTS.md", "CLAUDE.md", "CLEANUP.md", *settings.document_paths}:
        return True
    for prefix in settings.private_directories:
        part = PurePosixPath(prefix)
        if (len(part.parts) == 1 and prefix in relative.parts) or relative.is_relative_to(part):
            return True
    if any(relative.is_relative_to(PurePosixPath(prefix)) for prefix in config.get("protected_paths", ())):
        return True
    if any(part.casefold() in {"migration", "migrations", "decision", "decisions", "history", "archive", "research",
                               "physics-research", "evidence", "fixtures", "testdata"} for part in relative.parts[:-1]):
        return True
    for path in (settings.path, settings.state_dir, *settings.document_paths.values(), *settings.spec_roots):
        if inside(path, settings.repo) and relative.is_relative_to(PurePosixPath(path.relative_to(settings.repo).as_posix())):
            return True
    return False


def _regular_path(worktree: Path, name: str) -> Path:
    relative = _relative(name)
    path = worktree.joinpath(*relative.parts)
    if any(item.is_symlink() for item in (path, *[parent for parent in path.parents if parent != worktree and inside(parent, worktree)])):
        raise ValueError("Cleanup does not follow symbolic links.")
    if path.resolve() != path or not inside(path, worktree):
        raise ValueError("Cleanup path escaped the worktree.")
    return path


def _read_regular(path: Path) -> FileSnapshot:
    if path.resolve() != path:
        raise ValueError("Cleanup does not follow symbolic links.")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > MAX_BYTES:
            raise ValueError("Cleanup requires a bounded regular file with no hard links.")
        data = source.read(MAX_BYTES + 1)
        after = os.fstat(source.fileno())
    if len(data) > MAX_BYTES or _identity(before) != _identity(after) or _identity(after) != _identity(path.lstat()):
        raise ValueError("File changed during inspection.")
    return FileSnapshot(data, stat.S_IMODE(before.st_mode), _identity(before))


def _atomic_replace(path: Path, original: FileSnapshot, replacement: bytes) -> None:
    if len(replacement) > MAX_BYTES:
        raise ValueError("Replacement exceeds the automatic cleanup limit.")
    if _read_regular(path) != original:
        raise ValueError("File changed concurrently; preserved its current contents.")
    fd, name = tempfile.mkstemp(prefix=".simplify-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(replacement)
            os.fchmod(output.fileno(), original.mode)
        if _read_regular(path) != original:
            raise ValueError("File changed concurrently; preserved its current contents.")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _delete(path: Path, original: FileSnapshot) -> None:
    if _read_regular(path) != original:
        raise ValueError("File changed concurrently; preserved its current contents.")
    path.unlink()


def _current_matches(path: Path, snapshot: FileSnapshot) -> bool:
    try:
        return _read_regular(path) == snapshot
    except (OSError, ValueError):
        return False


def _restore(path: Path, original: FileSnapshot, changed: FileSnapshot | None) -> bool:
    """Rollback only our own current output; never overwrite a later external edit."""
    try:
        if changed is not None:
            if _read_regular(path) != changed:
                return False
            _atomic_replace(path, changed, original.data)
        else:
            # Restore a deletion without overwriting a file another process recreated.
            if path.exists() or path.is_symlink():
                return False
            fd, name = tempfile.mkstemp(prefix=".simplify-", dir=path.parent)
            temporary = Path(name)
            try:
                with os.fdopen(fd, "wb") as output:
                    output.write(original.data)
                    os.fchmod(output.fileno(), original.mode)
                os.link(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return True
    except (OSError, ValueError):
        return False


def _eligible(worktree: Path, name: str, *, regenerable: bool, deep: bool, eligible_dirty: set[str]) -> bool:
    staged = _git(worktree, "diff", "--cached", "--name-only", "-z", "--", name)
    if staged:
        return False
    status = _git(worktree, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", name)
    if status:
        if status.startswith(b"?? ") and regenerable:
            return deep
        if deep or name not in eligible_dirty:
            return False
        # A task may edit its own source or create a file, but a merge/rename is ambiguous.
        return status.startswith((b" M ", b"?? ")) and status.count(b"\0") == 1
    tracked = _git(worktree, "ls-files", "-z", "--", name)
    if tracked == os.fsencode(name) + b"\0":
        return True
    # Only an exact configured and verified recipe can establish an ignored file is disposable.
    return regenerable and deep


def _result(candidate: Candidate, status: str, detail: str, checks: Iterable[str] = ()) -> dict:
    return {"id": candidate.id, "status": status, "detail": detail, "checks": list(checks)}


def _same_patch(before: Candidate, after: Candidate) -> bool:
    return (before.id, before.kind, before.risk, before.path, before.symbol, before.digest, before.replacement, before.witnesses) == (
        after.id, after.kind, after.risk, after.path, after.symbol, after.digest, after.replacement, after.witnesses)


def _command(argv: list[str], cwd: Path, timeout: int) -> bool:
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(value, str) and value for value in argv):
        return False
    try:
        result = subprocess.run(list(argv), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=timeout, check=False)
        return result.returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _verify_recipe(settings: Profile, candidate: Candidate, expected: FileSnapshot) -> bool:
    argv = _configuration(settings).get("regenerable_files", {}).get(candidate.path)
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(value, str) for value in argv):
        return False
    if not any("{output}" in argument for argument in argv):
        return False
    with tempfile.TemporaryDirectory(prefix="simplify-regenerate-") as temporary:
        isolated = Path(temporary).resolve(strict=True)
        output = isolated / "regenerated"
        command = [argument.replace("{output}", str(output)) for argument in argv]
        if not _command(command, isolated, REGENERATE_TIMEOUT):
            return False
        try:
            return _read_regular(output).data == expected.data
        except (OSError, ValueError):
            return False


def _prepare(settings: Profile, worktree: Path, candidate: Candidate, *, deep: bool,
             eligible_dirty: set[str], allowed_paths: set[str] | None, target: Path | None) -> tuple[Path, FileSnapshot, list[str]]:
    relative = _relative(candidate.path)
    if _path_protected(settings, relative) or (allowed_paths is not None and candidate.path not in allowed_paths):
        raise ValueError("Candidate is protected or outside the selected task scope.")
    path = _regular_path(worktree, candidate.path)
    if target is not None and not inside(path, target):
        raise ValueError("Candidate is outside the selected target.")
    regenerable = candidate.kind == "regenerable"
    if not _eligible(worktree, candidate.path, regenerable=regenerable, deep=deep, eligible_dirty=eligible_dirty):
        raise ValueError("Candidate has staged, unrelated, or unverified untracked changes.")
    original = _read_regular(path)
    if candidate.digest != original.digest:
        raise ValueError("Candidate content changed since the scan.")
    checks = ["Fresh candidate matched", "Original content and Git scope verified"]
    for name, digest in candidate.witnesses:
        witness = _regular_path(worktree, name)
        if witness == path or _path_protected(settings, _relative(name)) or _read_regular(witness).digest != digest:
            raise ValueError("Dependency evidence changed since the scan.")
    if candidate.kind == "python-local-unused":
        if path.suffix != ".py" or not isinstance(candidate.replacement, bytes) or candidate.replacement == original.data:
            raise ValueError("Invalid Python cleanup patch.")
        compile(original.data, path.name, "exec", dont_inherit=True)
        compile(candidate.replacement, path.name, "exec", dont_inherit=True)
        checks.append("Original and replacement Python syntax verified")
    elif candidate.kind == "document-duplicate":
        if not deep or candidate.replacement is not None or len(candidate.witnesses) != 1:
            raise ValueError("Document removal requires a deep duplicate and link check.")
        keeper, digest = candidate.witnesses[0]
        if digest != original.digest or _read_regular(_regular_path(worktree, keeper)).data != original.data:
            raise ValueError("Remaining document is no longer an exact duplicate.")
        checks.append("Remaining document bytes and fresh link evidence verified")
    elif regenerable:
        if not deep or candidate.replacement is not None or not _verify_recipe(settings, candidate, original):
            raise ValueError("Configured recipe did not regenerate byte-identical content in isolation.")
        checks.append("Byte-identical regeneration in a temporary directory verified")
    else:
        raise ValueError("Unsupported automatic cleanup kind.")
    return path, original, checks


def _change(path: Path, original: FileSnapshot, candidate: Candidate) -> FileSnapshot | None:
    if candidate.replacement is None:
        _delete(path, original)
        if path.exists() or path.is_symlink():
            raise RuntimeError("File was recreated concurrently after cleanup; inspect current contents.")
        return None
    _atomic_replace(path, original, candidate.replacement)
    try:
        changed = _read_regular(path)
    except (OSError, ValueError) as error:
        raise RuntimeError("Cleanup patch was applied but the resulting file changed or is unavailable; inspect it.") from error
    if changed.data != candidate.replacement:
        raise RuntimeError("File changed concurrently after applying cleanup; inspect current contents.")
    return changed


def apply_safe(settings: Profile, worktree: Path, candidates: Iterable[Candidate], *, deep: bool,
               paths: set[str] | None = None, eligible_dirty: set[str] | None = None,
               target: Path | None = None) -> list[dict]:
    """Apply safe patches only after a fresh independent scan and scoped validation."""
    from .simplify_scan import scan

    worktree = _worktree(settings, worktree)
    candidates = list(candidates)
    if not candidates:
        return []
    if _configuration(settings).get("mode", "off") != "auto":
        return [_result(candidate, "review", "Project is not in automatic cleanup mode.") for candidate in candidates]
    try:
        _check_branch(settings, worktree)
    except ValueError as error:
        return [_result(candidate, "review", str(error)) for candidate in candidates]
    dirty = set(eligible_dirty or ())
    if not deep and paths is None:
        return [_result(candidate, "skipped", "Fast cleanup requires an explicit owned task scope.") for candidate in candidates]
    if target is not None:
        target = Path(target).resolve()
        if not inside(target, worktree):
            raise ValueError("Cleanup target is outside the worktree.")
    outcomes = {}
    code_changes: list[tuple[Candidate, Path, FileSnapshot, FileSnapshot | None, list[str]]] = []
    validation_commands = _configuration(settings).get("validation_commands", ()) if deep else ()
    baseline_ok: bool | None = None
    with _project_lock(settings):
        fresh = {candidate.id: candidate for candidate in scan(settings, worktree, deep=deep, paths=paths,
                                                                eligible_dirty=dirty, target=target)}
        for candidate in candidates:
            if candidate.id in outcomes:
                continue
            if candidate.risk != "safe":
                outcomes[candidate.id] = _result(candidate, "review", "Complex or uncertain findings require approval.")
                continue
            current = fresh.get(candidate.id)
            if current is None or not _same_patch(candidate, current):
                outcomes[candidate.id] = _result(candidate, "skipped", "Candidate no longer matches a fresh safe scan.")
                continue
            try:
                path, original, checks = _prepare(settings, worktree, candidate, deep=deep, eligible_dirty=dirty,
                                                  allowed_paths=paths, target=target)
                is_code = candidate.kind == "python-local-unused"
                if is_code and validation_commands:
                    if baseline_ok is None:
                        baseline_ok = all(_command(command, worktree, COMMAND_TIMEOUT) for command in validation_commands)
                    if not baseline_ok:
                        outcomes[candidate.id] = _result(candidate, "failed", "Configured baseline validation failed.", checks)
                        continue
                    checks.append("Configured baseline validation passed")
                # Verify witnesses again after any configured commands; commands may change files.
                for name, digest in candidate.witnesses:
                    if _read_regular(_regular_path(worktree, name)).digest != digest:
                        raise ValueError("Dependency evidence changed before applying cleanup.")
                if not _eligible(worktree, candidate.path, regenerable=candidate.kind == "regenerable", deep=deep,
                                 eligible_dirty=dirty):
                    raise ValueError("Git scope changed before applying cleanup.")
                changed = _change(path, original, candidate)
                if is_code and validation_commands:
                    code_changes.append((candidate, path, original, changed, checks))
                else:
                    outcomes[candidate.id] = _result(candidate, "applied", "Verified cleanup applied.", checks)
            except RuntimeError as error:
                outcomes[candidate.id] = _result(candidate, "failed", str(error))
            except ValueError as error:
                outcomes[candidate.id] = _result(candidate, "skipped", str(error))
            except (OSError, subprocess.SubprocessError, SyntaxError):
                outcomes[candidate.id] = _result(candidate, "skipped", "Safety, scope, or required verification did not pass.")
        if code_changes:
            validation_ok = all(_command(command, worktree, COMMAND_TIMEOUT) for command in validation_commands)
            for candidate, path, original, changed, checks in code_changes:
                if validation_ok and changed is not None and _current_matches(path, changed):
                    checks.append("Configured post-change validation passed")
                    outcomes[candidate.id] = _result(candidate, "applied", "Verified cleanup applied.", checks)
                elif validation_ok:
                    outcomes[candidate.id] = _result(candidate, "failed", "File changed during validation; inspect current contents.", checks)
                else:
                    checks.append("Configured post-change validation failed")
                    if _restore(path, original, changed):
                        outcomes[candidate.id] = _result(candidate, "rolled-back", "Reverted cleanup after validation failed.", checks)
                    else:
                        outcomes[candidate.id] = _result(candidate, "failed", "Rollback could not safely proceed; inspect current file.", checks)
    return [outcomes[candidate.id] for candidate in candidates]


def checkpoint(settings: Profile, worktree: Path, approval_ref: str, candidate_ids: Iterable[str] = ()) -> str:
    """Create the approved local pre-cleanup marker without staging anybody's work."""
    worktree = _worktree(settings, worktree)
    candidate_ids = tuple(candidate_ids)
    if not isinstance(approval_ref, str) or not approval_ref.strip() or any(ord(char) < 32 for char in approval_ref):
        raise ValueError("An explicit approval reference is required for a complex cleanup checkpoint.")
    with _project_lock(settings):
        try:
            _check_branch(settings, worktree)
            status = _git(worktree, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all")
            if status:
                ledger = _register_path(settings, worktree) if candidate_ids else None
                permitted = set()
                if ledger is not None and ledger.is_relative_to(worktree):
                    name = os.fsencode(ledger.relative_to(worktree).as_posix())
                    # A tracked or new unstaged register is the only allowed dirty path.
                    permitted = {b" M " + name + b"\0", b"?? " + name + b"\0"}
                if status not in permitted:
                    raise ValueError("Checkpoint requires a clean product worktree and index; preserve other changes.")
            if candidate_ids:
                register = _read_regular(_register_path(settings, worktree))
                _, _, rows = _managed_rows(register.data.decode("utf-8"))
                if any(identifier not in rows for identifier in candidate_ids):
                    raise ValueError("Record the approved candidate IDs in CLEANUP.md before creating their checkpoint.")
            original = _git(worktree, "rev-parse", "HEAD").decode().strip()
            original_tree = _git(worktree, "rev-parse", "HEAD^{tree}").decode().strip()
            # --only prevents accidentally including newly staged unrelated paths even if another writer races.
            _git(worktree, "commit", "--allow-empty", "--only", "-m", "Checkpoint before approved simplify cleanup", timeout=COMMAND_TIMEOUT)
            result = _git(worktree, "rev-parse", "HEAD").decode().strip()
            if (result == original or _git(worktree, "rev-parse", "HEAD^").decode().strip() != original
                    or _git(worktree, "rev-parse", "HEAD^{tree}").decode().strip() != original_tree):
                raise ValueError("Checkpoint verification failed; stop and inspect the local branch.")
        except subprocess.SubprocessError as error:
            raise ValueError("Could not create the checkpoint through normal Git hooks; inspect the branch.") from error
    if candidate_ids:
        try:
            record_checkpoint(settings, worktree, candidate_ids, result)
        except (OSError, ValueError) as error:
            raise ValueError(f"Checkpoint {result} was created; CLEANUP.md update failed. Record the existing checkpoint instead of creating another.") from error
    return result


def _register_path(settings: Profile, worktree: Path) -> Path:
    path = settings.document_paths.get("CLEANUP.md")
    if path is None:
        raise ValueError("Install the canonical CLEANUP.md before recording simplify findings.")
    if inside(path, settings.repo):
        relative = path.relative_to(settings.repo).as_posix()
        if _git(worktree, "diff", "--cached", "--name-only", "-z", "--", relative):
            raise ValueError("CLEANUP.md is staged; preserve the existing staged work.")
        return _regular_path(worktree, relative)
    if not inside(path, settings.root) or path.is_symlink() or path.resolve() != path:
        raise ValueError("Canonical CLEANUP.md escaped the configured knowledge root.")
    return path


def _cell(value: object, limit: int = 220) -> str:
    text = re.sub(r"\s+", " ", str(value)).strip().replace("|", "&#124;").replace("<", "&lt;").replace(">", "&gt;")
    return text[:limit]


def _row(candidate: Candidate, outcome: dict | None) -> str:
    result = outcome or {}
    status = result.get("status", "pending")
    verification = "; ".join(str(check) for check in result.get("checks", ()))
    evidence = "; ".join(candidate.evidence)
    reason = "; ".join(value for value in (candidate.reason, evidence) if value)
    path = candidate.path + (f" ({candidate.symbol})" if candidate.symbol else "")
    columns = [candidate.id, status, candidate.risk, path, reason,
               "; ".join(value for value in (result.get("detail", ""), verification) if value)]
    return "| " + " | ".join(_cell(value) for value in columns) + " |"


def _managed_rows(text: str) -> tuple[int, int, dict[str, str]]:
    starts = text.count(REGISTER_START)
    ends = text.count(REGISTER_END)
    if starts != ends or starts > 1:
        raise ValueError("CLEANUP.md managed section is malformed; preserve it for review.")
    if not starts:
        return len(text), len(text), {}
    start, end = text.index(REGISTER_START), text.index(REGISTER_END)
    if end < start:
        raise ValueError("CLEANUP.md managed section is malformed; preserve it for review.")
    rows = {}
    for line in text[start + len(REGISTER_START):end].splitlines():
        if not line.strip() or line in {TABLE_HEADER, TABLE_DIVIDER}:
            continue
        match = re.match(r"^\|\s*([^|]+?)\s*\|", line)
        if not match or match[1] in rows:
            raise ValueError("Unrecognized or duplicate CLEANUP.md rows; preserve user content.")
        rows[match[1]] = line
    return start, end + len(REGISTER_END), rows


def _write_rows(path: Path, original: FileSnapshot, text: str, start: int, end: int, rows: dict[str, str]) -> None:
    section = "\n".join((REGISTER_START, TABLE_HEADER, TABLE_DIVIDER, *rows.values(), REGISTER_END))
    if start == len(text):
        updated = text.rstrip() + "\n\n" + section + "\n"
    else:
        updated = text[:start] + section + text[end:]
    if updated.encode("utf-8") != original.data:
        _atomic_replace(path, original, updated.encode("utf-8"))


def _append_checkpoint(row: str, commit_hash: str) -> str:
    marker = f"Checkpoint `{commit_hash}`"
    if marker in row:
        return row
    cells = row.split("|")
    if len(cells) != 8 or cells[0].strip() or cells[-1].strip():
        raise ValueError("Malformed cleanup checkpoint row; preserve user content.")
    verification = cells[-2].strip()
    cells[-2] = " " + "; ".join(value for value in (verification, marker) if value) + " "
    return "|".join(cells)


def record_checkpoint(settings: Profile, worktree: Path, candidate_ids: Iterable[str], commit_hash: str) -> None:
    """Record an already-created checkpoint against known cleanup candidates."""
    candidate_ids = tuple(dict.fromkeys(candidate_ids))
    if not candidate_ids:
        return
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit_hash):
        raise ValueError("A full Git checkpoint commit hash is required.")
    worktree = _worktree(settings, worktree)
    try:
        subject = _git(worktree, "show", "-s", "--format=%s", commit_hash).decode().strip()
        tree = _git(worktree, "rev-parse", f"{commit_hash}^{{tree}}")
        parent_tree = _git(worktree, "rev-parse", f"{commit_hash}^^{{tree}}")
        _git(worktree, "merge-base", "--is-ancestor", commit_hash, "HEAD")
    except subprocess.SubprocessError as error:
        raise ValueError("Checkpoint is not an available commit on this branch.") from error
    if subject != "Checkpoint before approved simplify cleanup" or tree != parent_tree:
        raise ValueError("Commit does not match the required cleanup checkpoint.")
    path = _register_path(settings, worktree)
    with _project_lock(settings):
        original = _read_regular(path)
        text = original.data.decode("utf-8")
        start, end, rows = _managed_rows(text)
        if any(identifier not in rows for identifier in candidate_ids):
            raise ValueError("Record the approved candidate IDs in CLEANUP.md before recording their checkpoint.")
        for identifier in candidate_ids:
            rows[identifier] = _append_checkpoint(rows[identifier], commit_hash)
        _write_rows(path, original, text, start, end, rows)


def update_register(settings: Profile, worktree: Path, candidates: Iterable[Candidate], outcomes: Iterable[dict]) -> None:
    """Upsert managed rows without overwriting user prose or adding duplicate no-op runs."""
    candidates = list(candidates)
    if not candidates:
        return
    worktree = _worktree(settings, worktree)
    outcomes_by_id = {outcome["id"]: outcome for outcome in outcomes}
    path = _register_path(settings, worktree)
    with _project_lock(settings):
        original = _read_regular(path)
        text = original.data.decode("utf-8")
        start, end, rows = _managed_rows(text)
        for candidate in candidates:
            # A later report without an outcome must not downgrade a previously recorded result.
            outcome = outcomes_by_id.get(candidate.id)
            if outcome is not None or candidate.id not in rows:
                row = _row(candidate, outcome)
                for commit_hash in re.findall(r"Checkpoint `([0-9a-f]{40}|[0-9a-f]{64})`", rows.get(candidate.id, "")):
                    row = _append_checkpoint(row, commit_hash)
                rows[candidate.id] = row
        _write_rows(path, original, text, start, end, rows)
