"""Track canonical document changes within tool events and share task diagnostics."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import time

from .knowledge import document_path
from .profile import Scope, inside


MAX_PENDING = 128
PENDING_SECONDS = 3600
MAX_BASES = 32


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def actor_id(settings, provider, session):
    return digest([settings.project_id, str(settings.repo), str(settings.root), provider, session])


def stamp(path):
    try:
        info = path.stat()
        return [info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    except (AttributeError, OSError, ValueError):
        return None


def documents(settings, scope):
    return {name: path for name in settings.document_paths
            if (path := document_path(settings, scope, name)) is not None}


def candidates(settings, scopes, scope, paths, opaque):
    """Only inspect configured documents, including distinct repository-backed copies."""
    known = set(documents(settings, scope).values()) | set(settings.document_paths.values())
    if any(inside(path, settings.repo) for path in settings.document_paths.values()):
        for worktree in scopes._worktrees():
            known.update(documents(settings, Scope(worktree, True)).values())
    return known if opaque else known.intersection(paths)


def journal_path(settings):
    return settings.state_dir / ("document-events-" + digest([settings.project_id, str(settings.repo), str(settings.root)]) + ".json")


@contextmanager
def journal(settings):
    # Use the same lock as Sessions. Call outside a Sessions.state context.
    from .guard import read_state, write_state

    settings.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (settings.state_dir / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = journal_path(settings)
        data = read_state(path)
        previous = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != previous:
            write_state(path, data)


def identity(payload, cwd, actor):
    call = payload.get("tool_use_id") or payload.get("tool_call_id")
    # Older providers may omit a call ID. Pair identical inputs within this session;
    # concurrent identical calls are ambiguous. Persist hashes only.
    key = call if isinstance(call, str) and call else [
        payload.get("tool_name"), payload.get("tool_input"), str(cwd)]
    return digest([actor, key])


def observe_event(settings, scope, scopes, args, payload, paths, opaque):
    if scope is None or not (settings.workflow_features.get("maintenance") or settings.workflow_features.get("recovery")):
        return set()
    if not paths and not opaque:
        return set()
    selected = candidates(settings, scopes, scope, paths, opaque)
    if not selected:
        return set()
    actor = actor_id(settings, args.provider, args.session_id)
    key = identity(payload, args.cwd, actor)
    now = time.time()
    with journal(settings) as state:
        pending = state.setdefault("pending", {})
        writes = state.setdefault("writes", {})
        if args.event == "PreToolUse":
            before = {str(path): stamp(path) for path in selected}
            uncertain = set()
            for other_key, other in list(pending.items()):
                overlap = before.keys() & other["before"].keys()
                if other["actor"] != actor or other_key == key:
                    uncertain.update(overlap)
                    other["uncertain"] = sorted(set(other["uncertain"]) | overlap)
                if now - other["at"] > PENDING_SECONDS:
                    uncertain.update(overlap)
                    pending.pop(other_key)
            if len(pending) >= MAX_PENDING:
                return set()  # No before receipt means an opaque post cannot claim a change.
            pending[key] = {"actor": actor, "before": before, "uncertain": sorted(uncertain), "at": now}
            return set()

        operation = pending.pop(key, None)
        if operation is None or now - operation["at"] > PENDING_SECONDS:
            return set()
        before = operation["before"]
        uncertain = set(operation["uncertain"])
        observed = set()
        for name, previous in before.items():
            path = Path(name)
            current = stamp(path)
            if current == previous:
                continue
            for other in pending.values():
                if other["actor"] != actor and name in other["before"]:
                    uncertain.add(name)
                    other["uncertain"] = sorted(set(other["uncertain"]) | {name})
            owner = None if name in uncertain else actor
            # Extend a chain only when the previous exact stamp is still present.
            # A change before PreToolUse must not be silently attributed to this tool.
            prior = writes.get(name, {})
            bases = [previous]
            if prior.get("actor") == owner and owner and prior.get("stamp") == previous and prior.get("bases"):
                earlier = prior["bases"]
                bases = [earlier[0], *earlier[1:][-MAX_BASES + 2:], previous]
            writes[name] = {"actor": owner, "stamp": current, "bases": bases}
            if owner:
                observed.add(path)
        return observed


def shared_path(settings, actor, task):
    return settings.state_dir / ("document-task-" + digest([actor, task]) + ".json")


def recovery_key(name, path, mapping):
    # The selected decision sections depend on links in the task's development
    # and bug records. Two distinct worktrees can share the same decision file.
    if name == "DECISIONS.md":
        return "decision-context-" + digest([str(path), str(mapping.get("DEVELOPMENT.md")), str(mapping.get("BUGS.md"))])
    return str(path)


def load_shared(settings, scope, data, actor):
    """Merge the latest document-specific baselines into a worktree binding.

    Called under the session lock (or for a read-only diagnostic). Scope-specific
    source, approval and validation state never enters this shared file.
    """
    from .guard import read_state

    task = data.get("task_id")
    if not task:
        return
    entries = read_state(shared_path(settings, actor, task))
    writes = read_state(journal_path(settings)).get("writes", {})
    mapping = documents(settings, scope)
    own = []
    for name, path in mapping.items():
        entry = entries.get(str(path), {})
        for field, value in entry.get("maintenance", {}).items():
            state = data.setdefault("maintenance", {"task": task})
            state.setdefault(field, {})[name] = value
        recovery_entry = entries.get(recovery_key(name, path, mapping), {})
        if "recovery_stamp" in recovery_entry:
            data.setdefault("recovery_files", {})[name] = recovery_entry["recovery_stamp"]
            facts = data.setdefault("recovery", {})
            if "recovery_hashes" in recovery_entry:
                facts[name] = recovery_entry["recovery_hashes"]
            else:
                facts.pop(name, None)
        write = writes.get(str(path))
        if write:
            maintenance = data.get("maintenance", {})
            seen = maintenance.setdefault("seen", {})
            if write["actor"] == actor:
                bases = write.get("bases") or []
                stamps = maintenance.get("stamps", {})
                if name in stamps and (stamps[name] in bases or (name in seen and seen[name] in bases)):
                    seen[name] = write["stamp"]
                elif seen.get(name) != write["stamp"]:
                    seen.pop(name, None)
                recovery = data.get("recovery_files", {})
                # Recovery's older stamp format omits ctime and orders fields differently.
                recovery_bases = [[base[0], base[2], base[1]] if base is not None else None
                                  for base in bases or []]
                if (name in recovery and recovery[name] in recovery_bases
                        and write["stamp"] == stamp(path)):
                    own.append(str(path))
            else:
                seen.pop(name, None)
    data["_document_writes"] = own


def save_shared(settings, scope, data, actor):
    from .guard import read_state, write_state

    task = data.get("task_id")
    if not task:
        return
    path = shared_path(settings, actor, task)
    entries = read_state(path)
    previous = json.dumps(entries, sort_keys=True)
    mapping = documents(settings, scope)
    for name, target in mapping.items():
        entry = entries.setdefault(str(target), {})
        state = data.get("maintenance", {})
        fields = {field: state[field][name] for field in ("bind", "last", "stamps", "seen")
                  if name in state.get(field, {})}
        if fields:
            entry["maintenance"] = fields
        files = data.get("recovery_files", {})
        if name in files:
            recovery_entry = entries.setdefault(recovery_key(name, target, mapping), {})
            recovery_entry["recovery_stamp"] = files[name]
            if name in data.get("recovery", {}):
                recovery_entry["recovery_hashes"] = data["recovery"][name]
            else:
                recovery_entry.pop("recovery_hashes", None)
    if json.dumps(entries, sort_keys=True) != previous:
        write_state(path, entries)
