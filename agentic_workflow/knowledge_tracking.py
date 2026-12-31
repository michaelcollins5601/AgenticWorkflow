"""Advisory knowledge handoffs for a bound task, with bounded local observations."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import stat
from typing import Any

from agentic_workflow.knowledge import problems, reviewed_checkpoint, snapshot
from agentic_workflow.profile import Profile, Scope, git


MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_WATCHED_PATHS = 256


def start(settings: Profile, scope: Scope, data: dict[str, Any], *, significant: bool = False) -> dict | None:
    """Initialize only for opted-in, bound tasks, including an already-running session."""
    if settings.knowledge_check != "warn" or not isinstance(data.get("task_id"), str):
        return None
    state = data.get("knowledge_handoff")
    if not isinstance(state, dict) or "baseline" not in state:
        state = {"baseline": snapshot(settings, scope, data["task_id"]), "source_before": {}}
    if significant:
        state = {**state, "significant_pending": True}
    data["knowledge_handoff"] = state
    return state


def source_signature(path: Path) -> str | None:
    """Compare bounded file content, with a stat fallback for very large regular files."""
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            return "link:" + hashlib.sha256(str(path.readlink()).encode("utf-8", errors="surrogateescape")).hexdigest()
        if not stat.S_ISREG(info.st_mode):
            return None
        if info.st_size <= MAX_SOURCE_BYTES:
            with path.open("rb") as source:
                content = source.read(MAX_SOURCE_BYTES + 1)
            if len(content) <= MAX_SOURCE_BYTES:
                return "sha256:" + hashlib.sha256(content).hexdigest()
        return f"stat:{info.st_size}:{info.st_mtime_ns}"
    except FileNotFoundError:
        return "missing"
    except OSError:
        return None


def watch(settings: Profile, scope: Scope, data: dict[str, Any], paths: set[Path]) -> None:
    """Capture known write targets before the tool runs; failed/no-op writes stay quiet."""
    state = start(settings, scope, data)
    if state is None:
        return
    watched = dict(state.get("source_before", {}))
    for path in sorted(paths):
        if str(path) not in watched and len(watched) < MAX_WATCHED_PATHS:
            signature = source_signature(path)
            if signature is not None:
                watched[str(path)] = signature
    data["knowledge_handoff"] = {**state, "source_before": watched}


def changed_sources(state: dict) -> dict[str, str]:
    changed = {}
    for name, original in state.get("source_before", {}).items():
        current = source_signature(Path(name))
        if current is not None and current != original:
            changed[name] = current
    return changed


def count_event(data: dict[str, Any], name: str) -> None:
    counters = dict(data.get("knowledge_stats", {}))
    counters[name] = counters.get(name, 0) + 1
    data["knowledge_stats"] = counters


def check(settings: Profile, scope: Scope, data: dict[str, Any], *, status: str | None = None,
          required_documents: list[str] | None = None) -> tuple[list[str], bool]:
    """Verify a handoff on demand or after actual observed activity; deduplicate warnings."""
    state = start(settings, scope, data)
    if state is None:
        return [], False
    explicit = status is not None
    required = sorted(set(required_documents or state.get("required_documents", [])))
    requested = status or state.get("requested_status")
    changed = changed_sources(state)
    pending = bool(changed or state.get("significant_pending") or state.get("requested_status"))
    if not pending and not explicit:
        if state.get("source_before"):
            data["knowledge_handoff"] = {key: value for key, value in state.items() if key != "warned"}
            data["knowledge_handoff"]["source_before"] = {}
        return [], False

    current = snapshot(settings, scope, data["task_id"])
    if (explicit and not pending and current == state["baseline"] and
            state.get("last_status") == status and required == state.get("last_documents", [])):
        return [], False  # Repeating an already-accepted receipt is idempotent.
    findings = problems(state["baseline"], current, requested, required)
    if not findings:
        count_event(data, "accepted")
        data["knowledge_handoff"] = {"baseline": current, "source_before": {},
                                    "last_status": requested or ("completed" if current.get("completed") else "progress"),
                                    "last_documents": required}
        return [], False

    fingerprint = hashlib.sha256(json.dumps([changed, requested, required, findings], sort_keys=True).encode()).hexdigest()
    fresh = fingerprint != state.get("warned")
    data["knowledge_handoff"] = {**state, "requested_status": requested, "required_documents": required}
    if not explicit:
        data["knowledge_handoff"] = {**data["knowledge_handoff"], "warned": fingerprint}
        if fresh:
            count_event(data, "warnings")
    return findings, fresh


def sync_command(payload: dict[str, Any]) -> bool:
    """Recognize common Git sync invocations without executing or parsing arbitrary scripts."""
    arguments = payload.get("tool_input")
    if not isinstance(arguments, dict):
        return False
    command = arguments.get("command") or arguments.get("cmd")
    if not isinstance(command, str):
        return False
    return bool(re.search(r"(?:^|[;&|\n])\s*git\s+(?:-C\s+(?:'[^']*'|\"[^\"]*\"|\S+)\s+)?(?:fetch|pull|merge|rebase)\b", command))


def upstream(settings: Profile, scope: Scope, data: dict[str, Any]) -> str | None:
    """Compare the recorded checkpoint to the known local remote-tracking ref, without fetching."""
    if settings.knowledge_check != "warn" or not settings.pr_base:
        return None
    if not data.get("task_id") and not data.get("knowledge_sync"):
        return None
    ref = f"refs/remotes/origin/{settings.pr_base}"
    revision = git(settings.repo, "rev-parse", "--verify", ref, isolate_repository=True)
    if revision is None:
        return None
    revision = revision.strip().lower()
    reviewed = reviewed_checkpoint(settings, scope)
    if reviewed and revision.startswith(reviewed.lower()):
        data.pop("knowledge_upstream_warned", None)
        data.pop("knowledge_sync", None)
        return None
    if reviewed is None and not data.get("knowledge_sync"):
        return None
    if revision == data.get("knowledge_upstream_warned"):
        return None
    data["knowledge_upstream_warned"] = revision
    count_event(data, "upstream_warnings")
    source = f"reviewed checkpoint {reviewed}" if reviewed else "no recorded integration checkpoint"
    return (f"Central ref origin/{settings.pr_base} is {revision[:12]} ({source}). "
            "Review incoming changes from all contributors and update affected working records and the checkpoint.")
