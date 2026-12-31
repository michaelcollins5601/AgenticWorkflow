"""Exercise opt-in document diagnostics on isolated projects."""
from argparse import ArgumentParser
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agentic_workflow import maintenance
from agentic_workflow.guard import Sessions
from agentic_workflow.profile import Profile, Scope


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "code"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.docs = self.root / "docs"
        self.docs.mkdir()
        names = ["DEVELOPMENT.md", "BUGS.md", "DECISIONS.md", "COMPLETED.md", "ARCHITECTURE.md"]
        for name in names:
            self.write(name, "# Register\n")
        self.active = "## DEV-1\nStatus: active\n"
        self.write("DEVELOPMENT.md", self.active)
        self.profile = self.root / "profile.json"
        self.profile.write_text(json.dumps(dict(
            schema_version=1, project_id="fixture", display_name="Fixture", repository=str(self.repo),
            knowledge_root=str(self.docs), state_dir=str(self.root / "state"), pr_base="main",
            document_paths={name: str(self.docs / name) for name in names}, workflow_features={"maintenance": True}
        )), encoding="utf-8")
        self.settings = Profile.load(self.profile)
        self.scope = Scope(self.repo, True)
        self.data = {"task_id": "DEV-1"}
        self.start()

    def write(self, name, content):
        path = self.docs / name
        path.write_text(content, encoding="utf-8")
        return path

    def start(self):
        maintenance.start(self.settings, self.scope, self.data)

    def check(self):
        return maintenance.check(self.settings, self.scope, self.data)

    def run_cli(self, *options):
        parser = ArgumentParser()
        maintenance.add_parser(parser.add_subparsers())
        args = parser.parse_args(["knowledge", "check", str(self.repo), "--profile", str(self.profile), *options])
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(args.handler(args), 0)
        return output.getvalue()

    def test_quiet_unbound_and_unchanged_sessions(self):
        with patch("agentic_workflow.knowledge.read_document", side_effect=AssertionError):
            self.assertIsNone(maintenance.check(self.settings, self.scope, {}))
            self.assertIsNone(self.check())

    def test_changed_task_ignores_sibling_and_milestone(self):
        self.write("DEVELOPMENT.md", self.active + "## DEV-10\n[private](missing.md)\n")
        self.assertIsNone(self.check())
        path = self.write("COMPLETED.md", "- **DEV-1** · Earlier milestone completed.\n")
        maintenance.observe(self.settings, self.scope, self.data, {path})
        self.assertIsNone(self.check())

    def test_stale_writer_evidence_is_not_proof_of_authorship(self):
        path = self.write("DEVELOPMENT.md", self.active + "Pending review.\n")
        maintenance.observe(self.settings, self.scope, self.data, {path})
        self.assertIsNone(self.check())
        self.write("DEVELOPMENT.md", self.active + "Teammate changed this entry.\n")
        self.assertIn("authorship", self.check())
        self.assertIsNone(self.check())
        self.assertNotIn("Teammate", json.dumps(self.data))

    def test_bound_check_and_read_only_cli(self):
        path = self.write("DEVELOPMENT.md", self.active + "[private](missing.md)\n")
        maintenance.observe(self.settings, self.scope, self.data, {path})
        session = Sessions(self.settings, self.scope, "one")
        with session.state("codex") as state:
            state.update(self.data)
        before = session.path("codex").read_bytes()
        result = self.run_cli("--changed", "--provider", "codex", "--session-id", "one")
        self.assertIn("broken", result)
        self.assertNotIn("missing.md", result)
        self.assertEqual(before, session.path("codex").read_bytes())
        self.assertIn("broken", self.check())
        self.assertIsNone(self.check())
        self.write("DEVELOPMENT.md", self.active + "[private](different.md)\n")
        self.assertIn("broken", self.check())

    def test_full_cli_detects_conflicting_records_and_stale_checkpoint(self):
        self.write("BUGS.md", "### DEV-1\nStatus: closed\n")
        self.write("DEVELOPMENT.md", self.active + "## Integration review checkpoint\nReviewed through abcdef1\n")
        self.write("DECISIONS.md", "## DEC-1\nStatus: approved\n## DEC-1\nStatus: superseded\n")
        with patch("agentic_workflow.maintenance.git", return_value="1234567890"):
            report = self.run_cli("--full")
        for term in ("duplicate", "conflict", "checkpoint", "superseded", "DEV-1", "DEC-1"):
            self.assertIn(term, report)

    def test_only_approved_links_and_no_history_false_positives(self):
        (self.docs / "escape").symlink_to(self.root)
        self.write("DECISIONS.md", "## DEC-1\nStatus: superseded\n## DEC-2\nStatus: approved\n")
        self.write("ARCHITECTURE.md", """
[external](https://example.invalid) [ok](DEVELOPMENT.md#dev-1)
[private](../unavailable.md) [symlink](escape/missing.md)
`[inline](example.md)`
<!-- [hidden](hidden.md) -->
```
[fenced](fenced.md)
```
""")
        result = self.run_cli("--full")
        self.assertNotIn("broken", result)
        self.assertNotIn("superseded", result)
        self.assertNotIn("duplicate", result)
        self.write("ARCHITECTURE.md", "[bad](DEVELOPMENT.md#absent)\n")
        self.assertIn("broken", self.run_cli("--full"))

    def test_guard_and_cli_share_bound_scope_and_duplicate_stop_is_quiet(self):
        guard = Path(maintenance.__file__).with_name("guard.py")

        def invoke(command, *args, payload=None):
            output = subprocess.run(
                [sys.executable, "-B", str(guard), "--profile", str(self.profile), command,
                 "--session-id", "fixture", "--cwd", str(self.repo), "--provider", "codex", *args],
                check=True, capture_output=True, text=True, input=json.dumps(payload or {}))
            return json.loads(output.stdout)

        invoke("bind", "--level", "1", "--task-id", "DEV-1")
        path = self.write("DEVELOPMENT.md", self.active + "[missing](missing.md)\n")
        invoke("event", "--event", "PostToolUse", payload={"tool_name": "Write", "tool_input": {"file_path": str(path)}})
        report = invoke("event", "--event", "Stop")
        self.assertEqual(report["decision"], "warn")
        self.assertIn("broken", str(report))
        self.assertNotIn("authorship", str(report))
        self.assertEqual(invoke("event", "--event", "Stop")["decision"], "allow")
        self.assertIn("broken", self.run_cli("--changed", "--session-id", "fixture", "--provider", "codex"))

    def test_document_over_budget_reported(self):
        self.write("ARCHITECTURE.md", "a" * (1024 * 1024 + 1))
        self.assertIn("unavailable", self.run_cli("--full"))
