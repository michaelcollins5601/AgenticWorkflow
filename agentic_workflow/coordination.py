"""Local, advisory assignment and edit claims. Never run tools under the claims lock."""
from __future__ import annotations

import fcntl
import hashlib
from pathlib import Path
import time

from .identity import project_identity
from .knowledge import REGISTERS, document_path
from .profile import Profile, Scope, git, inside

TTL = 30 * 60
UNAVAILABLE = "Coordination unavailable. Check ownership before overlapping edits."
ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError)


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _warnings(key: str, current: dict, paths: tuple[str, ...], active: dict, seen: dict) -> list[str]:
    warnings = []
    for peer, other in active.items():
        if other['session'] == current['session']:
            continue
        pair = '/'.join(sorted([key, peer]))
        overlap = set(paths).intersection(other['paths'])
        if current['task'] == other['task']:
            overlap.add('assignment')
        fresh = overlap.difference(seen.get(pair, ()))
        if not fresh:
            continue
        seen[pair] = sorted(overlap.union(seen.get(pair, ())))
        owner = f"{other['provider']} {other['session'][:8]} ({other['task']} on {other['branch']})"
        reason = []
        if 'assignment' in fresh:
            reason.append('same assignment')
            fresh.remove('assignment')
        for item in sorted(fresh):
            if item.startswith('record:'):
                label = 'shared entry'
            elif current['tree'] == other['tree']:
                label = 'same worktree'
            else:
                label = 'possible merge conflict'
            reason.append(f"{label} {item.partition(':')[2]!r}")
        warnings.append(f"Coordinate with {owner} before editing ({', '.join(reason)}).")
    return warnings


def _update(actor: dict, paths: tuple[str, ...], now: int, *, remove=False) -> list[str]:
    """Serialize short transactions separately from the session store."""
    from .guard import read_state, write_state

    directory = Path(actor['state_dir'])
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / ('coordination-' + _digest(actor['project']) + '.json')
    with path.with_suffix('.lock').open('a') as lock:
        until = time.monotonic() + .025
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    return [UNAVAILABLE]
                time.sleep(.001)
        state = read_state(path)
        active = state.get('active', {})
        key = actor['id']
        dropped = {k for k, v in active.items() if abs(now - v['last']) >= TTL}
        if remove and key in active and active[key]['task'] != actor['task']:
            return []  # A delayed release cannot cancel a newer assignment.
        if remove or (key in active and active[key]['task'] != actor['task']):
            dropped.add(key)
        for stale in dropped:
            active.pop(stale, None)
        seen = {pair: notices for pair, notices in state.get('seen', {}).items()
                if not dropped.intersection(pair.split('/'))}
        warnings = []
        if not remove:
            current = {name: actor[name] for name in ('provider', 'session', 'tree', 'branch', 'task')}
            current['last'] = now
            current['paths'] = sorted(set(active.get(key, {}).get('paths', ())).union(paths))
            active[key] = current
            warnings = _warnings(key, current, paths, active, seen)
        write_state(path, {'active': active, 'seen': seen})
        return warnings


def claim(actor: dict, paths: tuple[str, ...], now: int) -> list[str]:
    """Register normalized scopes atomically and report fresh collisions only."""
    try:
        return _update(actor, paths, now)
    except ERRORS:
        return [UNAVAILABLE]


def _actor(settings: Profile, data: dict) -> dict | None:
    if settings.workflow_features.get('coordination') and data.get('coordination'):
        return {**data['coordination'], 'state_dir': str(settings.state_dir)}
    return None


def bind(settings: Profile, scope: Scope, data: dict, provider: str, session_id: str) -> list[str]:
    if not settings.workflow_features.get('coordination') or not data.get('task_id') or not provider:
        return []
    try:
        identity = project_identity(scope.directory if scope.repository else settings.repo)
        if not identity:
            return [UNAVAILABLE]
        tree = _digest(str(scope.directory))
        session = _digest(provider, session_id)
        branch = ('knowledge' if not scope.repository else
                  (git(scope.directory, 'branch', '--show-current', isolate_repository=True) or '').strip()
                  or 'detached/unknown')
        data['coordination'] = {
            'project': _digest(str(identity.common_dir)), 'id': _digest(tree, session),
            'tree': tree, 'session': session, 'branch': branch, 'provider': provider,
            'task': data['task_id']
        }
        return claim(_actor(settings, data), (), int(time.time()))
    except ERRORS:
        return [UNAVAILABLE]


def write(settings: Profile, scope: Scope, data: dict, paths) -> list[str]:
    try:
        actor = _actor(settings, data)
        if not actor or actor['task'] != data.get('task_id') or not paths:
            return []
        docs = {document_path(settings, scope, name): name for name in settings.document_paths}
        keys = set()
        for path in paths:
            path = Path(path).resolve()
            if path in docs:
                name = docs[path]
                suffix = '#' + actor['task'] if name in REGISTERS else ''
                keys.add('record:' + name + suffix)
            elif scope.repository and inside(path, scope.directory):
                keys.add('file:' + path.relative_to(scope.directory).as_posix())
        return claim(actor, tuple(sorted(keys)), int(time.time())) if keys else []
    except ERRORS:
        return [UNAVAILABLE]


def release(settings: Profile, data: dict) -> list[str]:
    try:
        actor = _actor(settings, data)
        if not actor:
            return []
        warnings = _update(actor, (), int(time.time()), remove=True)
        if not warnings:
            data.pop('coordination', None)
        return warnings
    except ERRORS:
        return [UNAVAILABLE]
