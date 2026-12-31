"""Exercise advisory coordination across processes and real linked worktrees."""
from dataclasses import replace
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from agentic_workflow import coordination
from agentic_workflow.profile import Profile, Scope


class CoordinationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        space = tempfile.TemporaryDirectory()
        cls.addClassCleanup(space.cleanup)
        cls.root = Path(space.name).resolve()
        cls.repo = cls.root / 'code'
        cls.linked = cls.root / 'second tree'
        cls.other = cls.root / 'unrelated'
        for tree in (cls.repo, cls.other):
            def git(*args):
                subprocess.run(['git', '-C', str(tree), *args], capture_output=True, check=True)
            tree.mkdir()
            git('init', '-q')
            git('-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
                'commit', '--allow-empty', '-qm', 'fixture')
        subprocess.run(['git', '-C', str(cls.repo), 'worktree', 'add', '-qb', 'feature', str(cls.linked)],
                       capture_output=True, check=True)

    def setUp(self):
        self.state = self.root / self._testMethodName
        self.profile = self.root / 'settings.json'
        self.profile.write_text(json.dumps({
            'schema_version': 1, 'project_id': 'fixture', 'display_name': 'Fixture',
            'repository': str(self.repo), 'knowledge_root': str(self.root),
            'state_dir': str(self.state), 'document_paths': {'BUGS.md': str(self.root / 'BUGS.md')},
            'workflow_features': {'coordination': True}
        }))
        self.settings = Profile.load(self.profile)
        self.main = Scope(self.repo, True)
        self.second = Scope(self.linked, True)
        self.a, self.b = {'task_id': 'TASK-1'}, {'task_id': 'TASK-2'}

    def bind(self, scope, data, provider='codex', session='same-id'):
        return coordination.bind(self.settings, scope, data, provider, session)

    def write(self, scope, data, path='app.py'):
        return coordination.write(self.settings, scope, data, {scope.directory / path})

    def test_concurrent_providers_and_linked_worktrees(self):
        script = """
import json,sys
from pathlib import Path
from agentic_workflow import coordination
from agentic_workflow.profile import Profile, Scope
profile, tree, provider = sys.argv[1:]
settings, scope = Profile.load(profile), Scope(Path(tree), True)
data = {'task_id': provider+'-task'}
print('ready', flush=True)
sys.stdin.readline()
warnings = coordination.bind(settings, scope, data, provider, 'same-id')
warnings.extend(coordination.write(settings, scope, data, {scope.directory / 'shared.py'}))
print(json.dumps(warnings))
"""
        workers = [subprocess.Popen([sys.executable, '-B', '-c', script, str(self.profile), str(tree), provider],
                                    cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    text=True) for tree, provider in [(self.repo, 'codex'), (self.linked, 'claude')]]
        try:
            for worker in workers:
                self.assertEqual(worker.stdout.readline().strip(), 'ready')
            for worker in workers:
                worker.stdin.write('go\n')
                worker.stdin.flush()
            result = [json.loads(worker.communicate(timeout=10)[0]) for worker in workers]
            notices = result[0] + result[1]
            self.assertEqual(len(notices), 1, notices)
            self.assertIn('merge', notices[0].lower())
            self.assertIn('shared.py', notices[0])
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.kill()
                worker.communicate()

    def test_overlap_once_then_release_and_rebind(self):
        self.assertEqual(self.bind(self.second, self.a), [])
        self.assertEqual(self.bind(self.main, self.b, 'claude'), [])
        self.assertEqual(self.write(self.second, self.a), [])
        self.assertEqual(self.write(self.main, self.b, 'other.py'), [])
        self.assertIn('feature', self.write(self.main, self.b, 'dir/../app.py')[0])
        self.assertEqual(self.write(self.main, self.b), [])
        self.assertEqual(self.write(self.second, self.a), [])
        self.assertEqual(coordination.release(self.settings, self.b), [])
        self.assertEqual(self.bind(self.main, self.b, 'claude'), [])
        self.assertEqual(len(self.write(self.main, self.b)), 1)
        self.a['task_id'] = 'TASK-3'
        self.assertEqual(self.bind(self.second, self.a), [])
        self.assertEqual(self.write(self.main, self.b), [])

    def test_shared_records_and_same_worktree(self):
        self.bind(self.main, self.a)
        self.bind(self.main, self.b, 'claude')
        for data in (self.a, self.b):
            self.assertEqual(self.write(self.main, data, '../BUGS.md'), [])
        self.assertEqual(self.write(self.main, self.a), [])
        self.assertIn('same worktree', self.write(self.main, self.b)[0].lower())
        self.b['task_id'] = self.a['task_id']
        self.assertIn('TASK-1', self.bind(self.second, self.b, 'claude')[0])
        self.assertEqual(self.bind(self.second, self.b, 'claude'), [])
        self.assertIn('BUGS.md', self.write(self.second, self.b, '../BUGS.md')[0])

    def test_same_session_not_warned_unrelated_projects_isolated(self):
        self.bind(self.main, self.a)
        self.write(self.main, self.a)
        self.assertEqual(self.bind(self.second, self.a), [])
        self.assertEqual(self.write(self.second, self.a), [])
        settings = replace(self.settings, repo=self.other)
        other = Scope(self.other, True)
        self.assertEqual(coordination.bind(settings, other, self.a, 'claude', 'other'), [])
        self.assertEqual(coordination.write(settings, other, self.a, {self.other / 'app.py'}), [])

    def test_expiry_disabled_unbound_and_absent_paths(self):
        enabled = self.settings
        self.settings = replace(enabled, workflow_features={})
        self.assertEqual(self.bind(self.main, self.a), [])
        self.assertFalse(self.state.exists())
        self.settings = enabled
        self.assertEqual(self.write(self.main, {}), [])
        with patch.object(coordination.time, 'time', return_value=100):
            self.bind(self.main, self.a)
            self.write(self.main, self.a)
        with patch.object(coordination.time, 'time', return_value=1900):
            self.assertEqual(self.bind(self.second, self.b, 'claude'), [])
            self.assertEqual(self.write(self.second, self.b), [])
            self.assertEqual(self.write(self.main, self.a, '../unrelated/other.py'), [])

    def test_unavailable_registry_and_knowledge_scope(self):
        knowledge = Scope(self.root, False)
        self.assertEqual(self.bind(knowledge, self.a), [])
        self.assertEqual(self.write(knowledge, self.a, 'BUGS.md'), [])
        self.b['task_id'] = self.a['task_id']
        self.assertIn('knowledge', self.bind(self.main, self.b, 'claude')[0])
        self.assertIn('shared entry', self.write(self.main, self.b, '../BUGS.md')[0])
        ledger = next(self.state.glob('coordination-*.json'))
        self.assertEqual(ledger.stat().st_mode & 0o077, 0)
        self.assertNotIn('same-id', ledger.read_text())
        ledger.write_text('invalid')
        self.assertIn('unavailable', self.write(self.main, self.b)[0])
        self.assertEqual(ledger.read_text(), 'invalid')

    def test_guard_advisory_preserves_enforcement(self):
        def run(cmd, tree, provider, *args, payload=None):
            module = Path(__file__).resolve().parents[1] / 'agentic_workflow/guard.py'
            proc = subprocess.run([sys.executable, '-B', str(module), '--profile', str(self.profile),
                                   cmd, '--cwd', str(tree), '--provider', provider,
                                   '--session-id', 'test-session', *args], check=True, text=True,
                                   capture_output=True, input=json.dumps(payload or {}))
            return json.loads(proc.stdout)
        def edit(tree, provider, target='source.py'):
            return run('event', tree, provider, '--event', 'PreToolUse',
                       payload={'tool_name': 'Write', 'tool_input': {'file_path': target}})
        config = json.loads(self.profile.read_text())
        config['modes'] = {'codex': 'enforce', 'claude': 'enforce'}
        self.profile.write_text(json.dumps(config))
        self.assertEqual(edit(self.repo, 'codex')['decision'], 'block')
        args = ('--task-id', 'TASK-1', '--level', '1')
        run('bind', self.repo, 'codex', *args)
        self.assertIn('same assignment', str(run('bind', self.linked, 'claude', *args)))
        self.assertEqual(edit(self.repo, 'codex')['decision'], 'allow')
        run('event', self.repo, 'codex', '--event', 'Stop')
        result = edit(self.linked, 'claude')
        self.assertNotEqual(result['decision'], 'block')
        self.assertIn('possible merge conflict', str(result))
        self.assertNotIn('possible merge conflict', str(edit(self.linked, 'claude')))
        edit(self.repo, 'codex', str(self.root / 'BUGS.md'))
        self.assertIn('shared entry', str(edit(self.linked, 'claude', str(self.root / 'BUGS.md'))))

    def test_contention_is_bounded(self):
        self.bind(self.main, self.a)
        with next(self.state.glob('coordination-*.lock')).open('a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            started = time.monotonic()
            self.assertIn('unavailable', self.write(self.main, self.a)[0])
            self.assertLess(time.monotonic() - started, .25)
