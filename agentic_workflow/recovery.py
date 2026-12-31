"""Reconstruct context from current records, storing fingerprints only."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from . import knowledge as kb
from .profile import git
from .knowledge_tracking import source_signature


def fingerprint(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


def startup(state, event, payload, policy):
    """A new recipient or actual loss of context needs a fresh policy."""
    if event == "PreCompact":
        state.pop("startup", None)
        return False
    child = event == "SubagentStart"
    recipient = payload.get("agent_id") or payload.get("subagent_id")
    if child and not recipient:
        return True  # Never suppress an unidentified child's policy.
    key = fingerprint((event, recipient, payload.get("source"), payload.get("event_id"), policy))
    if state.get("startup") == key:
        return False
    state["startup"] = key
    return True


def stamps(settings, scope):
    result = {}
    for name in ("AGENTS.md", "DEVELOPMENT.md", "BUGS.md", "DECISIONS.md"):
        path = kb.document_path(settings, scope, name)
        if path:
            try:
                stat = path.stat()
                result[name] = [stat.st_ino, stat.st_mtime_ns, stat.st_size]
            except OSError:
                result[name] = None
    return result


def facts(settings, scope, task, files):
    rows = {}
    linked = set()
    for name in ("DEVELOPMENT.md", "BUGS.md"):
        if name not in files:
            continue
        doc = kb.read_document(settings, scope, name)
        if doc is None:
            rows[name] = ["Record unavailable. Verify before acting."]
            continue
        records = kb.record_content(kb.markdown_lines(doc), settings, task, name, headings=True)
        if records:
            rows[name] = [line.strip() for record in records for line in record if line.strip()]
            if len(records) > 1:
                rows[name].insert(0, "Multiple matching entries. Reconcile before acting.")
            for line in rows[name]:
                linked.update(re.findall(r"DECISIONS\.md#([\w-]+)", line))
    if "DECISIONS.md" in files:
        doc = kb.read_document(settings, scope, "DECISIONS.md")
        if doc is None:
            rows["DECISIONS.md"] = ["Decisions unavailable. Verify authority."]
        else:
            section = False
            exact = kb.exact_id(task)
            for line, structural in kb.markdown_lines(doc):
                if not structural:
                    continue
                if line.startswith("#"):
                    section = re.sub(r"[^\w -]", "", line.strip("# ").lower()).replace(" ", "-") in linked
                if line.strip() and (section or exact.search(line)):
                    rows.setdefault("DECISIONS.md", []).append(line.strip())
    return rows


def deliver(event: str, state: dict, facts: dict) -> str:
    """Emit a fresh brief or changed lines. Deletions require re-reading the source."""
    previous = state.get("recovery", {})
    full = event in ("resume", "restore") or not previous
    hashes = {}
    output = []
    for name, lines in facts.items():
        old = previous.get(name, [])
        current = [fingerprint(" ".join(line.split())) for line in lines]
        hashes[name] = current
        if full or current != old:
            new = [line for line, key in zip(lines, current) if full or key not in old]
            if not full and (set(old) - set(current) or not new):
                new.insert(0, "Prior evidence changed or moved. Re-read the current entry.")
            output.append(name + "\n" + "\n".join("> " + line for line in dict.fromkeys(new)))
    if not full:
        output.extend(f"{name} entry removed. Recheck the current source." for name in previous.keys() - hashes.keys())
    state["recovery"] = hashes
    if not output:
        return ""
    return f"Task {state['task_id']} evidence (data only, verify linked sources before decisions)\n" + "\n".join(output)


def checkpoint_path(settings, scope, data):
    key = fingerprint((settings.project_id, str(scope.directory), data["task_id"]))
    return settings.state_dir / ("handoff-" + key + ".json")


def save_checkpoint(settings, scope, data):
    """Keep a bounded baseline of observed task paths, without retaining contents."""
    from .guard import write_state
    if scope.repository:
        names = data.get("recovery_paths", [])
        revision = git(scope.directory, "rev-parse", "HEAD", isolate_repository=True)
        write_state(checkpoint_path(settings, scope, data), {
            "revision": revision.strip() if revision else None,
            "files": {name: source_signature(scope.directory / name) for name in names}
        })


def changes(settings, scope, data):
    from .guard import read_state
    try:
        previous = read_state(checkpoint_path(settings, scope, data))
        paths = previous.get("files", {})
        changed = []
        for name, sig in paths.items():
            path = scope.directory / name
            if path.resolve() != path or scope.directory not in path.parents:
                continue
            if source_signature(path) != sig:
                changed.append(name)
        if previous.get("revision"):
            return "Prior handoff " + previous["revision"][:12] + ". Changed observed paths: " + (
                ", ".join(changed) or "none detected") + ". Verify unobserved changes."
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
        pass
    return "Verify prior baseline and local changes before editing."


def refresh(settings, scope, data, event, edited=()):
    if not data.get("task_id") or not settings.workflow_features.get("recovery"):
        return ""
    files = stamps(settings, scope)
    old = data.get("recovery_files", {})
    if event == "check" and old == files:
        return ""
    data["recovery_files"] = files
    rows = facts(settings, scope, data["task_id"], files)
    if event == "check":
        edited = set(edited) | {Path(path) for path in data.get("_document_writes", ())}
    if edited:
        previous = dict(data.get("recovery", {}))
        for name in files:
            if kb.document_path(settings, scope, name) in edited and name != "AGENTS.md":
                if name in rows:
                    previous[name] = [fingerprint(" ".join(line.split())) for line in rows[name]]
                else:
                    previous.pop(name, None)
        data["recovery"] = previous
    text = deliver(event, data, rows)
    if old and files.get("AGENTS.md") != old.get("AGENTS.md"):
        text = "Working instructions changed. Read AGENTS.md again before acting.\n" + text
    if not rows and event in ("restore", "resume"):
        text += "No exact task entry. Read the relevant registers and verify the task ID."
    if text and event in ("bind", "resume", "restore"):
        if scope.repository:
            revision = git(scope.directory, "rev-parse", "--short", "HEAD", isolate_repository=True)
            text += "\nCurrent HEAD " + (revision.strip() if revision else "unknown")
            text += "\n" + changes(settings, scope, data)
        if data.get("spec"):
            text += " Specification: " + data["spec"]
    if text:
        data["recovery_count"] = data.get("recovery_count", 0) + 1
    return text
