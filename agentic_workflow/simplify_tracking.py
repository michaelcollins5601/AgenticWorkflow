"""Bounded task-local cleanup handoff observations. No edits from lifecycle hooks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .knowledge_tracking import source_signature
from .profile import Profile, Scope, git

MAX_TASK_PATHS = 24


def enabled(settings: Profile) -> bool:
    return settings.simplify.get("mode", "off") in {"warn", "auto"}


def watch(settings: Profile, scope: Scope, data: dict[str, Any], paths: set[Path]) -> None:
    if not enabled(settings) or not scope.repository or not data.get("task_id"):
        return
    from .simplify_scan import protected
    state = data.get("simplify_task", {})
    before = dict(state.get("before", {}))
    eligible = set(state.get("eligible", []))
    observed = dict(state.get("observed", {}))
    selected = {path.relative_to(scope.directory).as_posix() for path in paths
                if path.resolve() == path and not protected(path.relative_to(scope.directory).as_posix(), settings)}
    fresh = []
    for relative in sorted(selected):
        if relative in observed and source_signature(scope.directory / relative) != observed[relative]:
            eligible.discard(relative)
        if relative not in before and len(before) + len(fresh) < MAX_TASK_PATHS:
            fresh.append(relative)
    overflow = state.get("overflow", False) or len(set(before) | selected) > MAX_TASK_PATHS
    if fresh:
        # Check only newly observed, literal paths. An already-dirty file may contain
        # pre-existing work, so it never enters the automatic cleanup ownership set.
        status = git(scope.directory, "--literal-pathspecs", "status", "--porcelain=v1",
                     "--untracked-files=all", "--no-renames", "-z", "--", *fresh, isolate_repository=True)
        dirty = {entry[3:] for entry in (status or "").split("\0") if len(entry) > 3}
        for relative in fresh:
            signature = source_signature(scope.directory / relative)
            if signature is not None:
                before[relative] = signature
                if status is not None and relative not in dirty:
                    eligible.add(relative)
    if fresh or eligible != set(state.get("eligible", [])) or overflow != state.get("overflow", False):
        data["simplify_task"] = {**state, "before": before, "eligible": sorted(eligible), "overflow": overflow}


def observe(settings: Profile, scope: Scope, data: dict[str, Any], paths: set[Path]) -> None:
    """Only post-tool-observed bytes can grant automatic task-local ownership."""
    if not enabled(settings) or not data.get("simplify_task"):
        return
    state = data["simplify_task"]
    observed = dict(state.get("observed", {}))
    for path in paths:
        name = path.relative_to(scope.directory).as_posix()
        if name in state.get("before", {}) and path.resolve() == path:
            signature = source_signature(path)
            if signature is not None:
                observed[name] = signature
    if observed != state.get("observed", {}):
        data["simplify_task"] = {**state, "observed": observed}


def task_changes(scope: Scope, data: dict[str, Any]) -> tuple[dict[str, str], set[str], str | None]:
    state = data.get("simplify_task", {})
    before = state.get("before", {})
    changed = {}
    for relative, original in before.items():
        target = scope.directory / relative
        if not target.is_relative_to(scope.directory) or target.resolve() != target:
            continue
        signature = source_signature(target)
        if signature is not None and signature != original:
            changed[relative] = signature
    token = None
    if changed or state.get("overflow"):
        token = hashlib.sha256(json.dumps([changed, state.get("overflow", False)], sort_keys=True).encode()).hexdigest()
    eligible = {name for name in state.get("eligible", []) if name in changed and state.get("observed", {}).get(name) == changed[name]}
    return changed, eligible, token


def mark_checked(data: dict[str, Any], token: str | None) -> None:
    if token is not None:
        data["simplify_task"] = {**data.get("simplify_task", {}), "checked": token}


def reminder(settings: Profile, scope: Scope, data: dict[str, Any]) -> str | None:
    if not enabled(settings) or not scope.repository or not data.get("simplify_task"):
        return None
    changed, eligible, token = task_changes(scope, data)
    state = data["simplify_task"]
    if token is None or token in (state.get("checked"), state.get("alerted")):
        return None
    from .simplify_scan import scan
    stats: dict = {}
    candidates = scan(settings, scope.directory, deep=False, paths=set(changed), eligible_dirty=eligible, stats=stats)
    limited = state.get("overflow") or any(stats.get(key) for key in ("byte_budget_exceeded", "file_budget_exceeded", "size_budget_exceeded", "findings_truncated"))
    if not candidates and not limited:
        mark_checked(data, token)
        return None
    data["simplify_task"] = {**state, "alerted": token}
    if limited:
        return "Simplify: task-local inspection was bounded. Run a scoped Simplify review if warranted."
    return (f"Simplify: {len(candidates)} task-local cleanup candidate(s) need review. "
            "Run the shared simplify skill or `agentic-workflow simplify <worktree> --task` with the actual session ID and provider before handoff when practical.")
