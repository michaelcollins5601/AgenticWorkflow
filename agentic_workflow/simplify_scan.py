"""Bounded, read-only cleanup candidate discovery for Git worktrees.

A scanner finding is evidence, not authority to edit. Only deliberately narrow,
mechanically justified cases are marked safe. The apply step must recheck the
finding and validate the proposed change before it writes anything.
"""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tokenize
from urllib.parse import quote

from .profile import Profile


FAST_FILES = 24
FAST_FILE_BYTES = 128 * 1024
FAST_TOTAL_BYTES = 1024 * 1024
DEEP_FILES = 12000
DEEP_FILE_BYTES = 512 * 1024
DEEP_TOTAL_BYTES = 64 * 1024 * 1024
MAX_FINDINGS = 300
DOC_EXTENSIONS = {".md", ".markdown", ".rst", ".adoc", ".txt"}
CODE_REVIEW_EXTENSIONS = {".cs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
PROTECTED_COMPONENTS = {
    ".git", ".agents", ".claude", ".codex", "agentic-workflow", "node_modules",
    "migrations", "migration", "schema", "schemas", "archive", "archives", "history", "historical",
    "decisions", "decision", "research", "evidence", "fixtures", "fixture", "datasets", "samples",
    "tests", "test", "__tests__", "validation", "specs", "spec", "plans", "secrets", "private",
    "reports", "results", "data", "measurements", "logs",
}
# Keep conventional entry points and unique legal/policy documentation out of automatic deletion.
PROTECTED_NAMES = {
    "agents.md", "claude.md", "readme.md", "license", "license.md", "copying", "changelog.md",
    "security.md", "contributing.md", "codeowners", "cleanup.md", "dockerfile", "makefile",
}
SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".kdbx"}
REFLECTIVE = re.compile(r"\b(?:locals|globals|vars|eval|exec|inspect|_getframe|currentframe|f_locals|__code__|settrace|setprofile|__import__|importlib|__dict__)\b")
COPY_MARKER = re.compile(r"(?i)[ ._-]+(?:copy|duplicate)(?:[ ._-]*\d+)?$")
DYNAMIC_DOCS = re.compile(r"\b(?:glob|rglob|globSync|scandir|readdir|readdirSync|walk|GetFiles|EnumerateFiles|auto-discover)\b|\*\.(?:md|markdown|rst|adoc|txt)\b|require\.context|import\.meta\.glob", re.I)
IDENTIFIER = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*)(?![\w$])")
PRIVATE_CS = re.compile(r"(?m)^\s*private\s+(?:(?:static|async|unsafe|new|sealed|virtual)\s+)*[\w<>,.\[\]?]+\s+([A-Za-z_]\w*)\s*\(")
PRIVATE_JS = re.compile(r"(?m)^\s*(?:async\s+)?function\s+(_[A-Za-z_]\w*)\s*\(")
REGULAR_GIT_MODES = {b"100644", b"100755"}


@dataclass(frozen=True)
class Candidate:
    id: str
    kind: str
    risk: str
    path: str
    symbol: str
    reason: str
    evidence: tuple[str, ...]
    digest: str
    replacement: bytes | None
    witnesses: tuple[tuple[str, str], ...] = ()


def candidate(kind: str, risk: str, path: str, symbol: str, reason: str,
              evidence: tuple[str, ...], content: bytes, replacement: bytes | None = None,
              witnesses: tuple[tuple[str, str], ...] = ()) -> Candidate:
    identity = hashlib.sha256(f"{kind}\0{path}\0{symbol}".encode("utf-8", errors="surrogateescape")).hexdigest()[:16]
    return Candidate("CLN-" + identity, kind, risk, path, symbol, reason, evidence,
                     hashlib.sha256(content).hexdigest(), replacement, witnesses)


def normalized(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(name and name not in {".", ".."} and not path.is_absolute() and ".." not in path.parts
                and str(path) == name and "\\" not in name and all(ord(char) >= 32 for char in name))


def git_bytes(worktree: Path, *args: str, timeout: float = 3) -> bytes | None:
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_QUARANTINE_PATH"):
        env.pop(key, None)
    try:
        result = subprocess.run(["git", "-C", str(worktree), "--literal-pathspecs", *args],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=timeout, check=False, env=env)
        return result.stdout if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def names(data: bytes) -> list[str]:
    return [name.decode("utf-8", errors="surrogateescape") for name in data.split(b"\0") if name]


def git_inventory(worktree: Path, paths: set[str] | None) -> tuple[set[str], set[str], set[str], bool] | None:
    """Return regular tracked files, dirty files, untracked names and completeness."""
    args = ["--", *sorted(paths)] if paths is not None else []
    timeout = 1.5 if paths is not None else 5
    listing = git_bytes(worktree, "ls-files", "-v", "--stage", "-z", *args, timeout=timeout)
    status = git_bytes(worktree, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all", *args, timeout=timeout)
    if listing is None or status is None:
        return None
    regular, dirty, untracked = set(), set(), set()
    complete = True
    for item in listing.split(b"\0"):
        if not item:
            continue
        info, separator, literal = item.partition(b"\t")
        modes = info.split()
        name = literal.decode("utf-8", errors="surrogateescape")
        if not separator or len(modes) != 4 or not normalized(name) or modes[0] != b"H" or modes[1] not in REGULAR_GIT_MODES or modes[3] != b"0":
            complete = False
            continue
        regular.add(name)
    for item in names(status):
        if len(item) < 4 or item[2] != " " or not normalized(item[3:]):
            complete = False
            continue
        name = item[3:]
        dirty.add(name)
        if item.startswith("??"):
            untracked.add(name)
    return regular, dirty, untracked, complete


def protected(name: str, settings: Profile) -> bool:
    relative = PurePosixPath(name)
    lower = {part.lower() for part in relative.parts}
    basename = relative.name.lower()
    if lower & PROTECTED_COMPONENTS or basename in PROTECTED_NAMES or basename.startswith(".env") or relative.suffix.lower() in SECRET_SUFFIXES:
        return True
    if basename in {str(item).lower() for item in settings.private_names} or basename in {item.lower() for item in settings.document_paths}:
        return True
    if relative.suffix.lower() in settings.raw_advisory_suffixes:
        return True
    if relative.suffix.lower() in settings.source_extensions and any(relative.is_relative_to(PurePosixPath(item)) for item in settings.source_excluded_dirs):
        return True
    for prefix in settings.private_directories:
        root = PurePosixPath(prefix)
        if (len(root.parts) == 1 and root.parts[0] in relative.parts) or relative.is_relative_to(root):
            return True
    for prefix in getattr(settings, "simplify", {}).get("protected_paths", []):
        if normalized(prefix) and relative.is_relative_to(PurePosixPath(prefix)):
            return True
    tracked_protected = [settings.path, settings.state_dir, *settings.document_paths.values(), *settings.spec_roots]
    for path in tracked_protected:
        if path.is_relative_to(settings.repo) and relative.is_relative_to(PurePosixPath(path.relative_to(settings.repo).as_posix())):
            return True
    return False


def secret_or_private(name: str, settings: Profile) -> bool:
    """Private bytes are never read to establish a repository-wide reference proof."""
    path = PurePosixPath(name)
    if path.name.lower().startswith(".env") or path.name in settings.private_names or path.suffix.lower() in (SECRET_SUFFIXES | settings.raw_advisory_suffixes):
        return True
    if {part.lower() for part in path.parts} & {".git", "secrets", "private", "node_modules", ".codex", ".claude"}:
        return True
    for entry in settings.private_directories:
        prefix = PurePosixPath(entry)
        if (len(prefix.parts) == 1 and prefix.parts[0] in path.parts) or path.is_relative_to(prefix):
            return True
    return False


def regular_bytes(path: Path, limit: int) -> bytes | None:
    """Read only bounded regular files via their actual path, never symlinks."""
    descriptor: int | None = None
    try:
        if path.resolve(strict=True) != path or not stat.S_ISREG(path.lstat().st_mode):
            return None
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            return None
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            data = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
        if len(data) > limit or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            return None
        return data
    except (OSError, RuntimeError, ValueError):
        return None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def decode(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def private_name(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__") and name != "_"


def scalar_constant(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) in {str, int, float, complex, bool, bytes, type(None)}


def inert_value(node: ast.AST | None) -> bool:
    # Local variable lookup and literal scalar loads have no evaluation side effects.
    return node is None or isinstance(node, ast.Name) or scalar_constant(node)


def pure_helper_expression(node: ast.AST | None) -> bool:
    """An uncalled helper's simple computation is eligible; its definition is inert."""
    if inert_value(node):
        return True
    if isinstance(node, ast.BinOp):
        return pure_helper_expression(node.left) and pure_helper_expression(node.right)
    if isinstance(node, ast.UnaryOp):
        return pure_helper_expression(node.operand)
    return False


def trivial_helper(node: ast.AST) -> bool:
    if not isinstance(node, ast.FunctionDef) or not private_name(node.name):
        return False
    arguments = node.args
    params = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
    params.extend(arg for arg in (arguments.vararg, arguments.kwarg) if arg is not None)
    return (not node.decorator_list and node.returns is None and not node.type_comment and not getattr(node, "type_params", [])
            and not arguments.defaults and not any(value is not None for value in arguments.kw_defaults)
            and all(arg.annotation is None and not arg.type_comment for arg in params)
            and len(node.body) == 1 and isinstance(node.body[0], ast.Return)
            and pure_helper_expression(node.body[0].value))


def constant_assignment(node: ast.AST) -> bool:
    return (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
            and private_name(node.targets[0].id) and scalar_constant(node.value) and not node.type_comment)


def simple_statement(node: ast.stmt) -> bool:
    # Constrain the enclosing scope to statements without argument calls, classes,
    # reflective lookups, control flow or other nested scopes which can inspect its locals.
    return (constant_assignment(node) or trivial_helper(node) or isinstance(node, ast.Pass)
            or isinstance(node, ast.Return) and inert_value(node.value)
            or isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
            or isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
            and inert_value(node.value) and not node.type_comment)


def referenced_elsewhere(function: ast.FunctionDef, item: ast.stmt, name: str, *, ignored: set[ast.stmt]) -> bool:
    for part in (function.args, *(statement for statement in function.body if statement is not item and statement not in ignored)):
        for node in ast.walk(part):
            if isinstance(node, ast.Name) and node.id == name or isinstance(node, ast.arg) and node.arg == name:
                return True
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return True
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and name in node.value:
                return True
    return False


def clean_lines(source: str, item: ast.stmt) -> bool:
    """Only remove complete physical source lines without attached unique comments."""
    lines = source.splitlines(keepends=True)
    start, stop = item.lineno - 1, item.end_lineno
    if stop is None or item.end_col_offset is None or stop > len(lines):
        return False
    first = lines[start].encode("utf-8")
    last = lines[stop - 1].encode("utf-8")
    if first[:item.col_offset].strip() or last[item.end_col_offset:].strip():
        return False
    try:
        snippet = "".join(lines[start:stop])
        return not any(token.type == tokenize.COMMENT for token in tokenize.generate_tokens(io.StringIO(snippet).readline))
    except (tokenize.TokenError, IndentationError):
        return False


def python_cleanup(path: str, content: bytes, source: str, tree: ast.Module, *, writable: bool) -> tuple[Candidate | None, set[str]]:
    if REFLECTIVE.search(source) or "\r" in source:
        return None, set()
    removals: list[tuple[int, int, str]] = []
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef) or function.decorator_list or not all(simple_statement(part) for part in function.body):
            continue
        local = []
        duplicate_items = set()
        for first, last in zip(function.body, function.body[1:]):
            if (constant_assignment(first) and constant_assignment(last)
                    and ast.dump(first, include_attributes=False) == ast.dump(last, include_attributes=False)
                    and first.end_lineno + 1 == last.lineno and clean_lines(source, first) and clean_lines(source, last)):
                # Retain the final assignment. Both bind the same immutable scalar
                # and the consecutive statements have no observable evaluation.
                duplicate_items.add(first)
                local.append((first.lineno - 1, first.end_lineno, first.targets[0].id))
        for item in function.body:
            if item in duplicate_items:
                continue
            if constant_assignment(item):
                name = item.targets[0].id
            elif trivial_helper(item):
                name = item.name
            else:
                continue
            if clean_lines(source, item) and not referenced_elsewhere(function, item, name, ignored=duplicate_items):
                local.append((item.lineno - 1, item.end_lineno, name))
        if len(local) < len(function.body):
            removals.extend(local)
    if not removals or not writable:
        return None, set()
    lines = source.splitlines(keepends=True)
    # AST offsets are inclusive one-based line indices. Delete each complete range once.
    removed_lines = {index for start, stop, _ in removals for index in range(start, stop)}
    replacement = "".join(line for index, line in enumerate(lines) if index not in removed_lines)
    try:
        compile(replacement, path, "exec")
    except (SyntaxError, ValueError):
        return None, set()
    symbols = {name for _, _, name in removals}
    labels = ", ".join(sorted(symbols))
    return candidate("python-local-unused", "safe", path, labels,
                     "Remove unused local literal bindings, inert private nested helpers, or consecutive identical scalar assignments.",
                     ("Restricted Python AST scope contains no dynamic calls or reflective references; removed statements have no remaining lexical consumer or repeat an identical adjacent assignment.",
                      "The proposed edit removes only complete comment-free lines and compiles successfully."),
                     content, replacement.encode("utf-8")), symbols


def text_has_reference(text: str, relative: str) -> bool:
    path = PurePosixPath(relative)
    # Look for both literal and URL-escaped names and extensionless doc links. A
    # possible (even unrelated) textual mention is enough to defer deletion.
    parts = {relative, path.name, path.stem, quote(relative), quote(path.name), quote(path.stem)}
    folded = text.casefold()
    return any(part.casefold() in folded for part in parts if part)


def canonical_copy(path: str, choices: set[str]) -> str | None:
    name = PurePosixPath(path)
    clean = COPY_MARKER.sub("", name.stem)
    if not clean or clean == name.stem:
        return None
    target = name.with_name(clean + name.suffix).as_posix()
    return target if target in choices else None


def scan(settings: Profile, worktree: Path, *, deep: bool, paths: set[str] | None = None,
         eligible_dirty: set[str] | None = None, target: Path | None = None,
         stats: dict | None = None) -> list[Candidate]:
    """Discover deterministic candidates without invoking build tools or editing files."""
    worktree = worktree.resolve()
    target = worktree if target is None else (worktree / target).resolve() if not target.is_absolute() else target.resolve()
    if not target.is_relative_to(worktree):
        raise ValueError("Simplify target must belong to the selected worktree.")
    explicit = {name for name in (paths or set()) if normalized(name)}
    if stats is not None:
        stats.update(candidate_scope_total=0, inspected_files=0, skipped_files=0, byte_budget_exceeded=False,
                     file_budget_exceeded=False, size_budget_exceeded=False, reference_proof_complete=False,
                     findings_total=0, findings_reported=0, findings_truncated=False)
    if not deep and not explicit:
        return []
    profile_root = git_bytes(settings.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    local_root = git_bytes(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir")
    local_top = git_bytes(worktree, "rev-parse", "--show-toplevel")
    if not profile_root or local_root != profile_root or not local_top or Path(os.fsdecode(local_top).strip()).resolve() != worktree:
        raise ValueError("Simplify requires a registered project Git worktree.")
    allowed_dirty = {name for name in (eligible_dirty or set()) if normalized(name)} & explicit
    fast_scope_total = 0
    if not deep:
        explicit = {name for name in explicit if (worktree / name).is_relative_to(target) and not protected(name, settings)}
        fast_scope_total = len(explicit)
        explicit = set(sorted(explicit)[:FAST_FILES])
        if not explicit:
            return []
    inventory = git_inventory(worktree, None if deep else explicit)
    if inventory is None:
        raise ValueError("Simplify could not inspect Git ownership; no candidates were computed.")
    tracked, dirty, untracked, complete = inventory
    if untracked:
        complete = False
    config = getattr(settings, "simplify", {})
    regenerables = config.get("regenerable_files", {})
    if deep:
        # Ignored user-created files might refer to documentation even though they
        # are outside Git's ordinary inventory. Never read them or claim proof of
        # missing references when they exist outside the exact proven recipes.
        ignored = git_bytes(worktree, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z", timeout=5)
        if ignored is None or any(name not in regenerables for name in names(ignored)):
            complete = False
    candidate_paths = (tracked | (untracked & allowed_dirty) | set(regenerables)) if deep else explicit & (tracked | (untracked & allowed_dirty))
    candidate_paths = {name for name in candidate_paths if normalized(name) and (worktree / name).is_relative_to(target) and not protected(name, settings)}
    if not deep:
        candidate_paths &= explicit
    # A deep run reads potential candidates first, then the remaining inventory for
    # dependency evidence. Excluded/private files make deletion proof incomplete.
    reference_paths = tracked | untracked if deep else explicit
    possible = sorted(candidate_paths, key=lambda name: (Path(name).suffix.lower() not in ({".py"} | DOC_EXTENSIONS | CODE_REVIEW_EXTENSIONS), name))
    ordered = possible + sorted(reference_paths - candidate_paths) if deep else possible
    file_limited = len(ordered) > DEEP_FILES if deep else fast_scope_total > FAST_FILES
    if file_limited:
        complete = False
    total = 0
    budget = DEEP_TOTAL_BYTES if deep else FAST_TOTAL_BYTES
    per_file = DEEP_FILE_BYTES if deep else FAST_FILE_BYTES
    read: dict[str, tuple[bytes, str | None]] = {}
    byte_limited = False
    size_limited = False
    for name in ordered[:DEEP_FILES if deep else FAST_FILES]:
        if total >= budget:
            complete = False
            byte_limited = True
            break
        if not normalized(name) or secret_or_private(name, settings) or name in untracked and name not in allowed_dirty and name not in regenerables:
            complete = False
            continue
        data = regular_bytes(worktree / name, min(per_file, budget - total))
        if data is None:
            complete = False
            try:
                info = (worktree / name).lstat()
                if stat.S_ISREG(info.st_mode) and info.st_size > min(per_file, budget - total):
                    size_limited = True
                    byte_limited |= info.st_size > budget - total
            except (OSError, ValueError):
                pass
            continue
        total += len(data)
        text = decode(data)
        if text is None:
            complete = False
        read[name] = (data, text)

    # Configured canonical documents can link into the worktree. Read only their
    # bounded contents for proof, and never disclose a private reference path.
    private_references = []
    if deep:
        for canonical in settings.document_paths.values():
            if canonical.is_relative_to(settings.repo):
                name = canonical.relative_to(settings.repo).as_posix()
                if name in read and read[name][1] is not None:
                    continue
                canonical = worktree / name
            data = regular_bytes(canonical, min(DEEP_FILE_BYTES, max(0, budget - total)))
            text = decode(data) if data is not None else None
            if text is None:
                complete = False
            else:
                total += len(data)
                private_references.append(text)
        for root in settings.spec_roots:
            local = worktree / root.relative_to(settings.repo) if root.is_relative_to(settings.repo) else root
            if not local.is_dir() or local.resolve() != local:
                continue
            limit = 256
            for directory, dirs, files in os.walk(local, followlinks=False):
                limit -= 1
                if limit < 0:
                    complete = False
                    file_limited = True
                    break
                if any((Path(directory) / name).is_symlink() or name in {".git", "node_modules"} for name in dirs):
                    complete = False
                dirs[:] = [name for name in dirs if not (Path(directory) / name).is_symlink() and name not in {".git", "node_modules"}]
                for name in files:
                    path = Path(directory) / name
                    if path.suffix.lower() not in DOC_EXTENSIONS:
                        continue
                    if path.is_relative_to(worktree) and path.relative_to(worktree).as_posix() in read:
                        continue
                    limit -= 1
                    if limit < 0:
                        complete = False
                        file_limited = True
                        break
                    data = regular_bytes(path, min(DEEP_FILE_BYTES, max(0, budget - total)))
                    text = decode(data) if data is not None else None
                    if text is None:
                        complete = False
                    else:
                        total += len(data)
                        private_references.append(text)
                if limit < 0:
                    break

    findings: list[Candidate] = []
    code_shapes: dict[str, list[tuple[str, str, bytes]]] = defaultdict(list)
    symbol_leads: list[tuple[str, str, bytes, str]] = []
    documents: dict[str, set[str]] = defaultdict(set)
    for name in sorted(candidate_paths & read.keys()):
        data, source = read[name]
        suffix = Path(name).suffix.lower()
        try:
            single_link = (worktree / name).lstat().st_nlink == 1
        except OSError:
            single_link = False
        writable = single_link and (name not in dirty or name in allowed_dirty)
        if name in regenerables and deep:
            # The configured recipe is a lead; the apply engine must regenerate in
            # a temporary output path and compare content before allowing deletion.
            risk = "safe" if single_link and name not in tracked else "review"
            findings.append(candidate("regenerable", risk, name, "", "Project-declared regenerable artifact.",
                                      ("Exact project recipe; byte-for-byte regeneration must succeed before deletion.",), data))
            continue
        if source is None:
            continue
        if suffix in DOC_EXTENSIONS and data.strip() and deep:
            documents[hashlib.sha256(data).hexdigest()].add(name)
        if suffix == ".py":
            try:
                tree = ast.parse(source, filename=name)
            except (SyntaxError, ValueError, RecursionError):
                continue
            safe, removed = python_cleanup(name, data, source, tree, writable=writable)
            if safe is not None:
                findings.append(safe)
            if not deep:
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and private_name(node.name) and node.name not in removed:
                    symbol_leads.append((name, node.name, data, "python-private-unused"))
                    if deep and isinstance(node, ast.FunctionDef) and len(node.body) >= 2 and sum(1 for _ in ast.walk(node)) <= 80:
                        key = ast.dump(ast.Module(body=node.body, type_ignores=[]), include_attributes=False) + ast.dump(node.args, include_attributes=False)
                        code_shapes[key].append((name, node.name, data))
        elif deep and suffix in CODE_REVIEW_EXTENSIONS:
            pattern = PRIVATE_CS if suffix == ".cs" else PRIVATE_JS
            symbol_leads.extend((name, match.group(1), data, "unused-language-symbol") for match in pattern.finditer(source))

    # Only count symbols we actually found. A single textual occurrence is a lead,
    # not proof; dynamic registrations, exports and unsupported languages may hide usage.
    sought = {symbol for _, symbol, _, _ in symbol_leads}
    counts: Counter[str] = Counter()
    if sought:
        for _, source in read.values():
            if source is not None:
                counts.update(match.group(1) for match in IDENTIFIER.finditer(source) if match.group(1) in sought)
        for text in private_references:
            counts.update(match.group(1) for match in IDENTIFIER.finditer(text) if match.group(1) in sought)
    for name, symbol, data, kind in symbol_leads:
        if counts[symbol] == 1:
            coverage = "bounded repository inventory"
            findings.append(candidate(kind, "review", name, symbol, "Potentially unreferenced private declaration.",
                                      (f"One textual identifier occurrence in {coverage}.",
                                       "Compiler/call-graph, dynamic registration and ownership evidence is required."), data))
    for group in code_shapes.values():
        if len(group) >= 2:
            ordered_group = sorted(set((name, symbol) for name, symbol, _ in group))
            if len(ordered_group) < 2:
                continue
            keeper = ordered_group[0]
            for name, symbol, data in group:
                if (name, symbol) != keeper:
                    findings.append(candidate("duplicate-code", "review", name, symbol,
                                              "Structurally identical Python function body and parameters found.",
                                              (f"Matching declaration: {keeper[0]} ({keeper[1]}).",
                                               "Behavior, closure, call sites and compatibility require review."), data))
    dynamic_docs = deep and (any(source and DYNAMIC_DOCS.search(source) for _, source in read.values())
                            or any(DYNAMIC_DOCS.search(source) for source in private_references))
    for group in documents.values():
        if len(group) < 2:
            continue
        default_keeper = sorted(group, key=lambda path: (len(path), path))[0]
        for name in sorted(group):
            keeper = canonical_copy(name, group)
            if keeper is None and name == default_keeper:
                continue
            other = keeper or default_keeper
            if name == other:
                continue
            data, _ = read[name]
            inbound = any(source is not None and text_has_reference(source, name)
                          for path, (_, source) in read.items() if path != name)
            inbound = inbound or any(text_has_reference(source, name) for source in private_references)
            safe = bool(keeper and complete and not dynamic_docs and not inbound and name in tracked and keeper in tracked and name not in dirty and keeper not in dirty)
            evidence = (f"Byte-identical remaining copy: {other}.",
                        "No inbound filename/path mentions or dynamic document discovery in the complete bounded inventory." if complete and not inbound and not dynamic_docs else "Reference, ownership or complete-inventory proof is insufficient.")
            findings.append(candidate("document-duplicate" if safe else "duplicate-document", "safe" if safe else "review", name, "",
                                      "Exact duplicate with an explicit copy-name variant." if safe else "Identical documentation requires ownership and link review.",
                                      evidence, data, witnesses=((other, hashlib.sha256(read[other][0]).hexdigest()),)))
    # Prioritize safe results while keeping output bounded and stable.
    unique = {item.id: item for item in findings}
    reported = sorted(unique.values(), key=lambda item: (item.risk != "safe", item.path, item.kind, item.symbol))[:MAX_FINDINGS]
    if stats is not None:
        total_candidates = len(candidate_paths) if deep else fast_scope_total
        count = len(candidate_paths & read.keys())
        stats.update(candidate_scope_total=total_candidates, inspected_files=count,
                     skipped_files=max(0, total_candidates - count), byte_budget_exceeded=byte_limited,
                     file_budget_exceeded=file_limited, size_budget_exceeded=size_limited,
                     reference_proof_complete=bool(deep and complete and not dynamic_docs),
                     findings_total=len(unique), findings_reported=len(reported), findings_truncated=len(reported) < len(unique))
    return reported
