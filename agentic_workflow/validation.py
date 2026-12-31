"""Explicit task-scoped verification. Only the CLI may run a configured test."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time

from .profile import Profile, Scope, Scopes, PROVIDERS, argv_list, git, inside, relative_entries


def watch(data: dict, scope: Scope, paths: set[Path]) -> None:
    """Collect only known targets. Hashing and test selection happen outside hooks."""
    if not data.get('task_id'):
        return
    tracked = set(data.get('verification_paths', []))
    tracked.update(p.relative_to(scope.directory).as_posix() for p in paths)
    if len(tracked) > 256:
        data['verification_overflow'] = True
    data['verification_paths'] = sorted(tracked)[:256]


def reminder(data: dict) -> str | None:
    # The existing guard already handles missing validation after mutations.
    result = data.get('verification', {})
    if result and result['status'] != 'passed' and data.get('verification_warned') != result['time']:
        data['verification_warned'] = result['time']
        return f"Validation {result['status']}. Check the scoped results before handoff."
    return None


def select(paths: tuple[str, ...], level: int, rules: list[dict]) -> list[str]:
    return [rule['id'] for rule in rules if level in rule['levels'] and any(
        inside(Path(path), Path(prefix)) for path in paths for prefix in rule['prefixes'])]


def _path(root: Path, name: str) -> Path:
    if name != '.':
        relative_entries({'paths':[name]}, 'paths')
    path = root / name
    if '.git' in Path(name).parts or path.resolve() != path:
        raise ValueError("Verification requires literal worktree paths without symlinks.")
    return path


def _rules(settings: Profile, root: Path) -> list[dict]:
    rules = list(settings.validation_rules)
    ids = set()
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) != {'id','prefixes','levels','argv','cwd','timeout','format','inputs'}:
            raise ValueError('Invalid validation rule fields.')
        label = rule['id']
        if not isinstance(label, str) or not re.fullmatch(r'[a-zA-Z0-9_.-]{1,80}', label) or label in ids:
            raise ValueError('Validation rule IDs must be unique identifiers.')
        ids.add(label)
        if (not isinstance(rule['levels'], list) or not rule['levels']
                or any(type(i) is not int or i not in (1,2,3) for i in rule['levels'])
                or rule['format'] not in ('json','unittest','pytest','dotnet','vitest')
                or type(rule['timeout']) is not int or not 1 <= rule['timeout'] <= 1800):
            raise ValueError('Invalid validation levels, format or timeout.')
        for key in ('prefixes','inputs'):
            if not relative_entries(rule, key):
                raise ValueError(f'Validation needs explicit {key}.')
        _path(root, rule['cwd'])
        executable = Path(argv_list(rule['argv'], 'argv')[0])
        if (not executable.is_absolute() and '/' in rule['argv'][0]) or executable.name.lower() in {
            'bash','sh','zsh','fish','dash','cmd','cmd.exe','pwsh','powershell','env','sudo'}:
            raise ValueError('Use a direct, approved test executable.')
    return rules


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@dataclass
class Task:
    settings: Profile
    scope: Scope
    session: object
    provider: str
    data: dict
    paths: tuple[str, ...]

    @property
    def root(self):
        return self.scope.directory

    def fingerprint(self, rules=()) -> dict:
        """Include sources, untracked inputs, test/config files and the current spec."""
        from .guard import validate_binding
        digest, problems = validate_binding(self.data, self.scope, Scopes(self.settings))
        if problems:
            raise ValueError("Resolve the task binding before verifying. " + ' '.join(problems))
        revision = git(self.root, 'rev-parse', '--verify', 'HEAD', isolate_repository=True)
        if revision is None:
            raise ValueError('No Git revision available for verification.')
        names = set(self.paths)
        inputs = {key for rule in rules for key in rule['inputs']}
        roots = inputs | {key for rule in rules for key in rule['prefixes']}
        if roots:
            listing = git(self.root, '--literal-pathspecs', 'ls-files', '--cached', '--others',
                          '--exclude-standard', '-z', '--', *sorted(roots), isolate_repository=True)
            if listing is None:
                raise ValueError('Cannot enumerate verification inputs.')
            names.update(filter(None, listing.split('\0')))
            for key in inputs:
                candidate = _path(self.root, key)
                if candidate.is_file():
                    names.add(key)
                elif not candidate.is_dir() or not any(inside(Path(n), Path(key)) for n in names):
                    raise ValueError(f'Unavailable verification input: {key}')
        if not self.paths or len(names) > 4096:
            raise ValueError('Provide a known task scope of up to 4096 files including test inputs.')
        files = {}
        remaining = 64 * 1024 * 1024
        for name in sorted(names):
            target = _path(self.root, name)
            if not target.exists():
                files[name] = 'missing'
                continue
            if not target.is_file() or target.stat().st_size > remaining:
                raise ValueError('Input scope incomplete or exceeds 64 MiB. Narrow the rule.')
            content = target.read_bytes()
            remaining -= len(content)
            files[name] = hashlib.sha256(content).hexdigest()
        info = {'revision':revision.strip(), 'inputs':_hash(files), 'rules':_hash(rules), 'spec':digest,
                'paths':self.paths, 'task':self.data['task_id'], 'level':self.data['level'],
                'mutation':self.data.get('mutation_count',0)}
        return {**info, 'fingerprint':_hash(info)}

    def current(self, state: dict) -> bool:
        return all(self.data.get(k) == state.get(k) for k in (
            'task_id','level','spec','approved_digest','approval_required','verification_paths','mutation_count'))


def task(args) -> Task:
    from .cli import profile_for
    from .guard import Sessions
    project, profile, _ = profile_for(args.project, args.profile)
    if any(inside(profile, root) for root in project.worktrees):
        raise ValueError('Use a trusted profile outside all project worktrees.')
    settings = Profile.load(profile)
    if not settings.workflow_features.get(args.feature):
        raise ValueError(f'{args.feature} is disabled.')
    scope = Scopes(settings).find(project.worktree)
    if not scope or not scope.repository:
        raise ValueError('Select the bound Git worktree.')
    session = Sessions(settings, scope, args.session_id)
    with session.state(args.provider) as state:
        data = dict(state)
    if not data.get('task_id') or data.get('verification_overflow'):
        raise ValueError('A bound task with a complete scope is required.')
    paths = set(data.get('verification_paths', [])) | set(args.path)
    for name in paths:
        _path(scope.directory, name)
    return Task(settings, scope, session, args.provider, data, tuple(sorted(paths)))


def counts(fmt: str, output: str) -> dict | None:
    """Accept recognizable summaries. Any unsupported output remains incomplete."""
    output = re.sub(r'\x1b\[[0-9;]*m', '', output).strip()
    if not output:
        return None
    if fmt == 'json':
        try:
            value = json.loads(output)
        except ValueError:
            return None
        if (isinstance(value, dict) and set(value) == {'passed','failed','skipped'}
                and all(type(n) is int and n >= 0 for n in value.values())):
            return value
    if fmt == 'unittest':
        match = re.search(r'Ran (\d+) tests? in .*?\n+OK(?: \(skipped=(\d+)\))?$', output)
        if match:
            skipped = int(match[2] or 0)
            return dict(passed=int(match[1])-skipped, failed=0, skipped=skipped)
    if fmt == 'dotnet':
        rows = re.findall(r'Failed:\s*(\d+),\s*Passed:\s*(\d+),\s*Skipped:\s*(\d+),\s*Total:\s*(\d+)', output)
        if rows and all(sum(map(int, row[:3])) == int(row[3]) for row in rows):
            failed, passed, skipped, _ = (sum(map(int, col)) for col in zip(*rows))
            return dict(passed=passed, failed=failed, skipped=skipped)
    if fmt in ('pytest','vitest'):
        rows = [output.splitlines()[-1]] if fmt == 'pytest' else re.findall(r'^\s*Tests\s+(.+)$', output, re.M)
        if len(rows) != 1:
            return None
        if fmt == 'pytest' and not re.fullmatch(
                r'=*\s*(?:\d+ (?:passed|failed|skipped|errors?|xfailed|xpassed|deselected|warnings?)(?:, )?)+'
                r' in [0-9.]+s(?: \([0-9:]+\))?\s*=*', rows[0]):
            return None
        pairs = re.findall(r'(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|todo)\b', rows[0])
        if fmt == 'vitest':
            total = re.search(r'\((\d+)\)\s*$', rows[0])
            if not total or int(total[1]) != sum(int(n) for n,_ in pairs):
                return None
        if pairs:
            passed = sum(int(n) for n,key in pairs if key == 'passed')
            failed = sum(int(n) for n,key in pairs if key in ('failed','error','errors'))
            return dict(passed=passed, failed=failed, skipped=sum(int(n) for n,_ in pairs)-passed-failed)
    return None


def execute(root: Path, rule: dict) -> dict:
    start = time.monotonic()
    result = dict(id=rule['id'], status='unavailable', exit=None, counts=None)
    try:
        with tempfile.TemporaryFile() as stream:
            proc = subprocess.Popen(rule['argv'], cwd=_path(root, rule['cwd']), stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                result['exit'] = proc.wait(timeout=rule['timeout'])
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
                result['status'] = 'timeout'
            else:
                stream.seek(max(0,stream.tell()-128*1024))
                summary = counts(rule['format'], stream.read().decode(errors='replace'))
                result['counts'] = summary
                if proc.returncode or (summary and summary['failed']):
                    result['status'] = 'failed'
                elif not summary or summary['passed'] <= 0 or summary['skipped']:
                    result['status'] = 'incomplete'
                else:
                    result['status'] = 'passed'
    except OSError:
        pass
    result['duration_ms'] = round((time.monotonic()-start)*1000)
    return result


def validate(args) -> int:
    work = task(args)
    rules = _rules(work.settings, work.root)
    selected = select(work.paths, work.data['level'], rules)
    unknown = [p for p in work.paths if not select((p,), work.data['level'], rules)]
    report = dict(selected=selected, uncovered=unknown, paths=work.paths)
    if not args.run:
        print(json.dumps(dict(report,status='selected' if selected and not unknown else 'incomplete')))
        return 0
    prior = work.data.get('verification', {})
    claim = time.time_ns()
    with work.session.state(work.provider) as state:
        if not work.current(state) or state.get('verification', {}) != prior:
            raise ValueError('Task changed before verification.')
        state['verification'] = {'status':'pending', 'time':claim}
        if state.get('validation_ref','').startswith('automated:'):
            state.pop('validation_ref', None)
            state.pop('validated_mutation_count', None)
        if unknown or not selected:
            state['verification'] = dict(report,status='incomplete',time=claim)
            print(json.dumps(state['verification']))
            return 1
    matched = [r for r in rules if r['id'] in selected]
    before = work.fingerprint(matched)
    cached = prior.get('status') == 'passed' and before['fingerprint'] == prior['fingerprint']
    results = prior['results'] if cached else [execute(work.root, r) for r in matched]
    status = next((row['status'] for row in results if row['status'] != 'passed'), 'passed')
    if work.fingerprint(matched) != before or Profile.load(work.settings.path) != work.settings:
        status = 'stale'
    with work.session.state(work.provider) as state:
        if not work.current(state) or state.get('verification', {}).get('time') != claim:
            raise ValueError('Task changed during verification. Repeat on the current scope.')
        receipt = {**report, **before, 'cached':cached, 'time':prior['time'] if cached else time.time_ns(), 'results':results, 'status':status}
        state['verification'] = receipt
        if status == 'passed':
            state['validation_ref'] = 'automated:' + before['fingerprint']
            state['validated_mutation_count'] = before['mutation']
    print(json.dumps(receipt))
    return int(status != 'passed')


def common_options(command) -> None:
    command.add_argument('project', nargs='?', default='.')
    command.add_argument('--profile')
    command.add_argument('--session-id', required=True)
    command.add_argument('--provider', choices=PROVIDERS, required=True)
    command.add_argument('--path', action='append', default=[])


def add_parser(subparsers) -> None:
    command = subparsers.add_parser('validate', help='Select task checks or explicitly execute approved local rules')
    common_options(command)
    command.add_argument('--run', action='store_true')
    command.set_defaults(handler=validate, feature='validation')
