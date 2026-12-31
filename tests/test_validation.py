"""Opt-in task verification in private, disposable Git fixtures."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.source = self.repo / 'src' / 'file.py'
        self.source.parent.mkdir()
        self.source.write_text('original')
        for args in [('init', '-q'), ('add', '.'), ('-c', 'user.name=Tester', '-c', 'user.email=test@example.org',
                                                'commit', '-qm', 'initial')]:
            subprocess.run(['git', *args], cwd=self.repo, check=True)
        self.rule = dict(id='targeted', prefixes=['src'], levels=[1, 2, 3], argv=[sys.executable, 'check.py'],
                         cwd='.', timeout=5, format='json', inputs=['check.py'])
        self.check = self.repo / 'check.py'
        self.check.write_text('print(\'{"passed":1,"failed":0,"skipped":0}\')')
        self.profile = self.root / 'profile.json'
        self.config = dict(schema_version=1, project_id='demo', display_name='Demo', repository=str(self.repo),
                           knowledge_root=str(self.root), document_paths={}, state_dir=str(self.root / 'state'),
                           spec_roots=[str(self.root)], validation_rules=[self.rule],
                           workflow_features={'validation': True, 'review': True})
        self.save()

    def save(self):
        self.profile.write_text(json.dumps(self.config))

    def guard(self, command, *args, payload=None):
        run = subprocess.run([sys.executable, '-B', str(ROOT / 'agentic_workflow/guard.py'),
                              '--profile', str(self.profile), command, '--provider', 'codex', '--session-id', 'writer',
                              '--cwd', str(self.repo), *args], text=True, input=json.dumps(payload or {}), capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def edit(self, level=1):
        args = []
        if level > 1:
            spec = self.root / 'spec.md'
            spec.write_text('## Requirements\nOutcome\n## Plan\nImplement\n## Validation\nTest')
            args = ['--spec', str(spec), '--approval-ref', 'owner decision #57']
        self.guard('bind', '--task-id', 'DEV-01', '--level', str(level), *args)
        self.guard('event', '--event', 'PreToolUse',
                   payload={'tool_name':'Write', 'tool_input':{'file_path':str(self.source)}})
        self.source.write_text('updated')

    def cli(self, *args, code=0, command='validate'):
        result = subprocess.run([sys.executable, '-B', '-m', 'agentic_workflow', command, str(self.repo),
                                 '--profile', str(self.profile), '--session-id', 'writer', '--provider', 'codex', *args],
                                text=True, cwd=ROOT, capture_output=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout else result.stderr


class ValidationTests(Fixture):
    def test_select_layers_and_levels(self):
        from agentic_workflow.validation import select
        rules = [self.rule, dict(self.rule, id='ui', prefixes=['web'], levels=[2,3])]
        self.assertEqual(select(('src/a', 'src/b', 'web/x'), 2, rules), ['targeted','ui'])
        self.assertEqual(select(('src-other/a', 'web/x'), 1, rules), [])

    def test_guard_selection_cache_invalidation_and_stop(self):
        self.edit()
        self.assertEqual(self.cli()['selected'], ['targeted'])
        self.assertEqual(self.cli('--run')['status'], 'passed')
        self.assertEqual(self.guard('event', '--event', 'Stop')['decision'], 'allow')
        self.assertTrue(self.cli('--run')['cached'])
        (self.repo / 'src/extra.py').write_text('another input')
        self.assertFalse(self.cli('--run')['cached'])
        self.check.write_text(self.check.read_text() + '\n# changed test')
        self.assertFalse(self.cli('--run')['cached'])
        self.source.write_text('external change')
        self.assertFalse(self.cli('--run')['cached'])
        self.rule['timeout'] += 1
        self.save()
        self.assertFalse(self.cli('--run')['cached'])

    def test_incomplete_failing_and_concurrent_validation(self):
        self.edit()
        for snippet, status in [
            ('print(\'{"passed":0,"failed":0,"skipped":0}\')', 'incomplete'),
            ('print(\'{"passed":1,"failed":0,"skipped":1}\')', 'incomplete'),
            ('raise SystemExit(3)', 'failed'),
            ('print("ok")', 'incomplete'),
            ('import time; time.sleep(10)', 'timeout'),
            ('open("src/file.py","w").write("modified"); print(\'{"passed":2,"failed":0,"skipped":0}\')', 'stale'),
        ]:
            self.rule['timeout'] = 1
            self.save()
            self.check.write_text(snippet)
            with self.subTest(status=status):
                self.assertEqual(self.cli('--run', code=1)['status'], status)
        self.assertEqual(self.guard('event', '--event', 'Stop')['decision'], 'warn')

    def test_unknown_and_unsafe_rules(self):
        self.edit()
        self.assertEqual(self.cli('--run', '--path', 'other.py', code=1)['status'], 'incomplete')
        self.rule['cwd'] = '..'
        self.save()
        self.cli('--run', code=2)
        self.rule['cwd'] = '.'
        self.rule['argv'] = ['sh', '-c', 'echo bad']
        self.save()
        self.cli('--run', code=2)

    def test_tracked_profile_refused_even_from_linked_worktree(self):
        self.edit()
        linked = self.root / 'linked'
        subprocess.run(['git', 'worktree', 'add', '-q', '-b', 'second', str(linked)], cwd=self.repo, check=True)
        self.profile = linked / 'profile.json'
        self.save()
        subprocess.run(['git', 'add', 'profile.json'], cwd=linked, check=True)
        self.assertIn('outside', self.cli('--run', code=2))

    def test_changed_mutation_invalidates_reuse(self):
        self.edit()
        first = self.cli('--run')
        self.guard('event', '--event', 'PreToolUse',
                   payload={'tool_name':'Write', 'tool_input':{'file_path':str(self.source)}})
        second = self.cli('--run')
        self.assertFalse(second['cached'])
        self.assertEqual(second['mutation'], first['mutation'] + 1)

    def test_missing_rule_invalidates_automated_reference(self):
        self.edit()
        self.cli('--run')
        self.config['validation_rules'] = []
        self.save()
        self.cli('--run', code=1)
        self.assertIsNone(self.guard('status')['validation_ref'])

    def test_format_summaries(self):
        from agentic_workflow.validation import counts
        for fmt, summary in [('pytest','=== 3 passed, 1 skipped in 0.35s ==='),
                             ('dotnet','Passed! - Failed: 0, Passed: 3, Skipped: 1, Total: 4, Duration: 1 ms'),
                             ('unittest','Ran 4 tests in 1s\n\nOK (skipped=1)'),
                             ('vitest',' Tests  3 passed | 1 skipped (4)')]:
            with self.subTest(fmt=fmt):
                self.assertEqual(counts(fmt, summary), dict(passed=3,failed=0,skipped=1))
        for fmt, summary in [('pytest', 'maybe 3 passed this time'),
                             ('unittest', 'Ran 2 tests in 0.2s\nOK (expected failures=1)'),
                             ('dotnet', 'Failed: 0, Passed: 2, Skipped: 0, Total: 4'),
                             ('vitest', 'Tests 1 passed (7)')]:
            with self.subTest(fmt=fmt):
                self.assertIsNone(counts(fmt, summary))
