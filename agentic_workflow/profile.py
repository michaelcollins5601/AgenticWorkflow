"""Load explicit, versioned project profiles without global or environment fallback."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from typing import Any


PROVIDERS = ("codex", "claude")
MODE_KEYS = (*PROVIDERS, "git")
DEFAULT_SOURCE_EXTENSIONS = frozenset({
    ".py", ".pyi", ".ipynb", ".cs", ".fs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".sql",
    ".sh", ".bash", ".ps1", ".xml", ".xaml", ".csproj", ".fsproj", ".props", ".targets",
    ".sln", ".slnx", ".json", ".toml", ".yaml", ".yml", ".ini", ".config", ".cfg", ".css",
    ".scss", ".html", ".vue", ".go", ".rs", ".java", ".c", ".h", ".cpp", ".hpp", ".rb",
})
DEFAULT_SOURCE_DIRS = frozenset()
DEFAULT_SOURCE_EXCLUDED_DIRS = frozenset({".git", "docs", "data", "datasets", "samples", "reports"})
DEFAULT_PRIVATE_NAMES = frozenset({
    ".env", ".env.local", ".env.production", "auth.json", "credentials.json",
    "id_rsa", "id_ed25519", "id_ecdsa", "CLAUDE.local.md",
})
DEFAULT_TASK_ID_PATTERN = r"[A-Z][A-Z0-9]*-[A-Z0-9][A-Z0-9-]{0,47}"
FEATURES = ("recovery", "coordination", "validation", "reuse", "review", "maintenance")
SIMPLIFY_MODES = ("off", "warn", "auto")


class ProfileError(ValueError):
    """The explicit caller-supplied profile is unavailable or invalid."""


def inside(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def absolute_path(value: Any, name: str) -> Path:
    if not isinstance(value, str) or not value or not Path(value).is_absolute():
        raise ProfileError(f"{name} must be an absolute path.")
    try:
        return Path(value).resolve()
    except (OSError, RuntimeError, ValueError) as error:
        raise ProfileError(f"Invalid path for {name}.") from error


def text_field(value: Any, name: str, *, max_length: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length or any(ord(char) < 32 for char in value):
        raise ProfileError(f"{name} must be nonempty text.")
    return value


def string_list(data: dict[str, Any], name: str, default=()) -> tuple[str, ...]:
    value = data.get(name, list(default))
    if not isinstance(value, list):
        raise ProfileError(f"{name} must be a list of strings.")
    items = tuple(text_field(item, name) for item in value)
    if len(set(items)) != len(items):
        raise ProfileError(f"{name} contains duplicate values.")
    return items


def relative_entries(data: dict[str, Any], name: str, default=(), *, basename=False) -> frozenset[str]:
    items = string_list(data, name, default)
    for item in items:
        path = PurePosixPath(item)
        if path.is_absolute() or item in {".", ".."} or ".." in path.parts or str(path) != item or "\\" in item:
            raise ProfileError(f"{name} must contain normalized repository-relative paths.")
        if basename and len(path.parts) != 1:
            raise ProfileError(f"{name} must contain basenames.")
    return frozenset(items)


def simplify_defaults() -> dict[str, Any]:
    return {"mode": "off", "protected_paths": [], "regenerable_files": {}, "validation_commands": []}


def argv_list(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > 128:
        raise ProfileError(f"{name} must be a nonempty argv list.")
    text_field(value[0], name, max_length=4096)
    if value[0].startswith("-"):
        raise ProfileError(f"{name} must start with an executable name.")
    for item in value:
        if not isinstance(item, str) or len(item) > 4096 or any(ord(char) < 32 for char in item):
            raise ProfileError(f"{name} must contain bounded argument strings without control characters.")
    return list(value)


def simplify_config(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProfileError("simplify must be a configuration object.")
    defaults = simplify_defaults()
    if set(value) - defaults.keys():
        raise ProfileError("simplify contains an unknown configuration field.")
    mode = value.get("mode", "off")
    if mode not in SIMPLIFY_MODES:
        raise ProfileError("simplify.mode must be off, warn or auto.")
    protected_paths = sorted(relative_entries(value, "protected_paths"))
    regenerable = value.get("regenerable_files", {})
    if not isinstance(regenerable, dict):
        raise ProfileError("simplify.regenerable_files must map exact relative paths to approved argv lists.")
    relative_entries({"paths": list(regenerable)}, "paths")
    recipes = {}
    for path, recipe in regenerable.items():
        # The placeholder must name the disposable verification output, never the executable.
        if any(character in path for character in "*?[]"):
            raise ProfileError("simplify.regenerable_files requires exact paths, without glob patterns.")
        argv = argv_list(recipe, "simplify.regenerable_files argv")
        if "{output}" in argv[0] or not any("{output}" in arg for arg in argv[1:]):
            raise ProfileError("Each regeneration recipe must accept a {output} argument.")
        recipes[path] = argv
    validations = value.get("validation_commands", [])
    if not isinstance(validations, list):
        raise ProfileError("simplify.validation_commands must be a list of argv lists.")
    return {"mode": mode, "protected_paths": protected_paths, "regenerable_files": recipes,
            "validation_commands": [argv_list(command, "simplify.validation_commands argv") for command in validations]}


def suffix_entries(data: dict[str, Any], name: str, default=()) -> frozenset[str]:
    items = string_list(data, name, default)
    if any(not re.fullmatch(r"\.[A-Za-z0-9_.+-]+", item) for item in items):
        raise ProfileError(f"{name} must contain extensions such as .py.")
    return frozenset(item.lower() for item in items)


def branch_ref(value: str) -> str:
    branch = value.removeprefix("refs/heads/")
    if not branch or branch.startswith(("/", "-", "refs/")) or branch.endswith(("/", ".")) or any(char in branch for char in " ~^:?*[\\") or ".." in branch or "//" in branch or "@{" in branch:
        raise ProfileError("Invalid protected branch or PR base name.")
    return "refs/heads/" + branch


@dataclass(frozen=True)
class Profile:
    path: Path
    project_id: str
    display_name: str
    repo: Path
    root: Path
    state_dir: Path
    state_key_version: int
    storage: str | dict[str, Any]
    document_paths: dict[str, Path]
    spec_roots: tuple[Path, ...]
    protected_branches: frozenset[str]
    pr_base: str | None
    private_directories: frozenset[str]
    private_names: frozenset[str]
    raw_advisory_suffixes: frozenset[str]
    source_extensions: frozenset[str]
    source_dirs: frozenset[str]
    source_excluded_dirs: frozenset[str]
    task_id_pattern: re.Pattern[str]
    modes: dict[str, str]
    validation_commands: list[Any] | dict[str, Any]
    authorities: list[Any] | dict[str, Any]
    knowledge_check: str = "off"
    simplify: dict[str, Any] = field(default_factory=simplify_defaults)

    workflow_features: dict[str, bool] = field(default_factory=dict)
    validation_rules: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, profile_path: str | Path) -> Profile:
        path = absolute_path(str(profile_path), "profile")
        try:
            if path.stat().st_size > 1024 * 1024:
                raise ProfileError("Profile exceeds the 1 MiB inspection limit.")
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ProfileError("Could not read the explicit profile as JSON.") from error
        if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
            raise ProfileError("Profile must be an object with schema_version 1.")
        project_id = text_field(data.get("project_id"), "project_id", max_length=128)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", project_id):
            raise ProfileError("project_id must be a stable identifier.")
        name = text_field(data.get("display_name"), "display_name")
        repo = absolute_path(data.get("repository"), "repository")
        root = absolute_path(data.get("knowledge_root"), "knowledge_root")
        state_dir = absolute_path(data.get("state_dir"), "state_dir")
        state_key_version = data.get("state_key_version", 2)
        if type(state_key_version) is not int or state_key_version not in (1, 2):
            raise ProfileError("state_key_version must be 1 or 2.")
        storage = data.get("storage", "local")
        if not isinstance(storage, (str, dict)) or (isinstance(storage, str) and not storage.strip()):
            raise ProfileError("storage must be a nonempty string or an object.")
        documents = data.get("document_paths")
        if not isinstance(documents, dict):
            raise ProfileError("document_paths must be an object of names and absolute paths.")
        document_paths = {}
        for label, value in documents.items():
            text_field(label, "document_paths key", max_length=128)
            if Path(label).name != label or label in {".", ".."}:
                raise ProfileError("document_paths keys must be document names.")
            target = absolute_path(value, "document path")
            if not (inside(target, root) or inside(target, repo)):
                raise ProfileError("document paths must belong to the knowledge root or configured repository.")
            document_paths[label] = target
        spec_roots = tuple(absolute_path(value, "spec root") for value in string_list(data, "spec_roots"))
        if any(not (inside(spec_root, root) or inside(spec_root, repo)) for spec_root in spec_roots):
            raise ProfileError("spec_roots must belong to the knowledge root or configured repository.")
        protected = frozenset(branch_ref(value) for value in string_list(data, "protected_branches"))
        pr_base = data.get("pr_base")
        if pr_base is not None:
            pr_base = branch_ref(text_field(pr_base, "pr_base")).removeprefix("refs/heads/")
        pattern = text_field(data.get("task_id_pattern", DEFAULT_TASK_ID_PATTERN), "task_id_pattern", max_length=300)
        try:
            task_id_pattern = re.compile(pattern)
        except re.error as error:
            raise ProfileError("task_id_pattern is not a valid regular expression.") from error
        modes = data.get("modes", {})
        if not isinstance(modes, dict) or any(key not in MODE_KEYS or value not in ("warn", "enforce") for key, value in modes.items()):
            raise ProfileError("modes must map codex, claude or git to warn or enforce.")
        knowledge_check = data.get("knowledge_check", "off")
        if knowledge_check not in ("off", "warn"):
            raise ProfileError("knowledge_check must be off or warn.")
        validation_commands = data.get("validation_commands", [])
        authorities = data.get("authorities", {})
        if not isinstance(validation_commands, (list, dict)) or not isinstance(authorities, (list, dict)):
            raise ProfileError("validation_commands and authorities must be arrays or objects.")
        features = data.get("workflow_features", {})
        if not isinstance(features, dict) or any(k not in FEATURES or type(v) is not bool for k,v in features.items()):
            raise ProfileError("workflow_features requires known feature names and boolean values.")
        rules = data.get("validation_rules", [])
        if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
            raise ProfileError("validation_rules must be a list of rule objects.")
        return cls(path, project_id, name, repo, root, state_dir, state_key_version, storage, document_paths, spec_roots,
                   protected, pr_base, relative_entries(data, "private_directories"),
                   relative_entries(data, "private_names", DEFAULT_PRIVATE_NAMES, basename=True),
                   suffix_entries(data, "raw_advisory_suffixes"),
                   suffix_entries(data, "source_extensions", DEFAULT_SOURCE_EXTENSIONS),
                   relative_entries(data, "source_dirs", DEFAULT_SOURCE_DIRS),
                   relative_entries(data, "source_excluded_dirs", DEFAULT_SOURCE_EXCLUDED_DIRS),
                   task_id_pattern, {key: modes.get(key, "warn") for key in MODE_KEYS}, validation_commands, authorities,
                   knowledge_check, simplify_config(data.get("simplify", {})), features, rules)

    def mode_for(self, provider: str | None) -> str:
        return self.modes.get(provider, "warn")


def absolute(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def git(directory: Path, *args: str, isolate_repository: bool = False) -> str | None:
    env = None
    if isolate_repository:
        env = os.environ.copy()
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
                    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_QUARANTINE_PATH"):
            env.pop(key, None)
    try:
        completed = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, errors="surrogateescape",
                                   timeout=3, check=False, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return completed.stdout if completed.returncode == 0 else None


@dataclass(frozen=True)
class Scope:
    directory: Path
    repository: bool


class Scopes:
    def __init__(self, settings: Profile) -> None:
        self.settings = settings
        self._common: Path | None = None
        self._registered: set[Path] | None = None
        self._cache: dict[Path, Scope | None] = {}

    def _worktrees(self) -> set[Path]:
        if self._registered is None:
            common = git(self.settings.repo, "rev-parse", "--path-format=absolute", "--git-common-dir", isolate_repository=True)
            listing = git(self.settings.repo, "worktree", "list", "--porcelain", "-z", isolate_repository=True)
            self._common = absolute(common.strip()) if common else None
            self._registered = {absolute(line.removeprefix("worktree ")) for line in (listing or "").split("\0")
                                if line.startswith("worktree ")}
        return self._registered

    def find(self, path: Path) -> Scope | None:
        path = path.resolve()
        directory = path if path.is_dir() else path.parent
        while not directory.is_dir() and directory != directory.parent:
            directory = directory.parent
        if directory in self._cache:
            return self._cache[directory]
        tree = git(directory, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir", isolate_repository=True)
        result = None
        if tree:
            lines = tree.strip().splitlines()
            if len(lines) == 2:
                toplevel, common = (absolute(line) for line in lines)
                if toplevel in self._worktrees() and common == self._common and inside(path, toplevel):
                    result = Scope(toplevel, True)
                elif inside(path, self.settings.root) and inside(self.settings.root, toplevel):
                    # An explicitly configured knowledge root may itself be versioned. Unrelated
                    # repositories nested beneath it are still excluded.
                    result = Scope(self.settings.root, False)
        elif inside(path, self.settings.root):
            result = Scope(self.settings.root, False)
        self._cache[directory] = result
        return result
