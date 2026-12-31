"""Exercise the shared CLI and actual task lifecycle in disposable repositories."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CENTRAL = Path(__file__).resolve().parents[1]
GUARD = CENTRAL / "agentic_workflow/guard.py"


class SimplifyWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="simplify-cli-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.knowledge = self.root / "knowledge"
        self.knowledge.mkdir()
        self.git("init", "-qb", "task/cleanup")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / "src").mkdir()
        self.source = self.repo / "src/app.py"
        self.source.write_text("def main():\n    return 2\n", encoding="utf-8")
        (self.repo / "docs").mkdir()
        (self.repo / "docs/guide.md").write_text("# Use\nA unique tested explanation.\n", encoding="utf-8")
        (self.repo / "docs/guide-copy.md").write_text("# Use\nA unique tested explanation.\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "initial fixture")
        docs = {name: str(self.knowledge / name) for name in ["AGENTS.md", "BUGS.md", "DEVELOPMENT.md", "COMPLETED.md", "CLEANUP.md"]}
        for name in docs:
            (self.knowledge / name).write_text("# " + name + "\n", encoding="utf-8")
        (self.knowledge / "DEVELOPMENT.md").write_text("# Development\n\n## DEV-01 · Fixture\n\nStatus: Active.\n", encoding="utf-8")
        self.profile = self.root / "profile.json"
        self.config = {"schema_version": 1, "project_id": "simplify-fixture", "display_name": "Test Project",
                       "repository": str(self.repo), "knowledge_root": str(self.knowledge), "state_dir": str(self.root / "state"),
                       "document_paths": docs, "spec_roots": [], "storage": "local", "pr_base": "main", "protected_branches": ["main"],
                       "modes": {"codex": "enforce"}, "simplify": {"mode": "auto"}}
        self.profile.write_text(json.dumps(self.config))
        self.sid = "simplify-test"

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, text=True, capture_output=True).stdout

    def cli(self, *args):
        run = subprocess.run([str(CENTRAL / "bin/agentic-workflow"), "simplify", str(self.repo), "--profile", str(self.profile), "--json", *args],
                             text=True, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return json.loads(run.stdout)

    def guard(self, command, *args, payload=None):
        run = subprocess.run([sys.executable, "-B", str(GUARD), "--profile", str(self.profile), command,
                              "--session-id", self.sid, "--cwd", str(self.repo), "--provider", "codex", *args],
                             input=json.dumps(payload or {}), text=True, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return json.loads(run.stdout)

    def event(self, name, payload=None):
        return self.guard("event", "--event", name, payload=payload)

    def bind(self):
        self.assertTrue(self.guard("bind", "--task-id", "DEV-01", "--level", "1")["ready_for_source_edits"])

    def change(self, text):
        payload = {"tool_name": "Write", "tool_input": {"file_path": str(self.source)}}
        self.assertEqual(self.event("PreToolUse", payload)["decision"], "allow")
        self.source.write_text(text, encoding="utf-8")
        self.assertEqual(self.event("PostToolUse", payload)["decision"], "allow")
        self.guard("record-validation", "--evidence", "Fixture source checked")

    def test_dry_run_preserves_repository_register_and_state(self):
        ledger = self.knowledge / "CLEANUP.md"
        before = ledger.read_bytes()
        result = self.cli("--deep", "--dry-run")
        self.assertTrue(result["candidates"], result)
        self.assertGreater(result["coverage"]["inspected_files"], 0)
        self.assertFalse(result["outcomes"])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(ledger.read_bytes(), before)
        self.assertFalse((self.root / "state").exists())

    def test_task_scan_rejects_legacy_completed_binding_without_changing_state(self):
        self.bind()
        self.change("def main():\n    def _unused():\n        return 7\n    return 3\n")
        path, = (self.root / "state").glob("*-codex.json")
        state = json.loads(path.read_text())
        state["knowledge_handoff"] = {"last_status": "completed"}
        path.write_text(json.dumps(state))
        before = self.source.read_bytes(), path.read_bytes()
        run = subprocess.run([str(CENTRAL / "bin/agentic-workflow"), "simplify", str(self.repo),
                              "--profile", str(self.profile), "--task", "--session-id", self.sid,
                              "--provider", "codex"], capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("Bind a task", run.stderr + run.stdout)
        self.assertEqual((self.source.read_bytes(), path.read_bytes()), before)

    def test_task_auto_cleanup_and_native_handoff_receipt(self):
        self.bind()
        self.change("def main():\n    def _unused():\n        return 7\n    return 3\n")
        warning = self.event("Stop")
        self.assertEqual(warning["decision"], "warn", warning)
        self.assertIn("Simplify", warning["message"])
        self.assertEqual(self.event("Stop")["decision"], "allow")
        result = self.cli("--task", "--session-id", self.sid, "--provider", "codex")
        self.assertTrue(any(row["status"] == "applied" for row in result["outcomes"]), result)
        self.assertEqual(self.source.read_text(), "def main():\n    return 3\n")
        self.assertIn("applied", (self.knowledge / "CLEANUP.md").read_text().lower())
        self.assertIn("validation", self.event("Stop")["message"].lower())
        self.guard("record-validation", "--evidence", "Fixture source checked after simplification")
        self.assertEqual(self.event("Stop")["decision"], "allow")
        self.assertEqual(self.cli("--task", "--session-id", self.sid, "--provider", "codex")["status"], "quiet")

    def test_read_only_and_simple_source_change_are_quiet(self):
        self.assertEqual(self.event("SessionStart")["decision"], "allow")
        self.assertEqual(self.event("Stop")["decision"], "allow")
        self.bind()
        self.change("def main():\n    return 4\n")
        self.assertEqual(self.event("Stop")["decision"], "allow")
        self.assertEqual(self.cli("--task", "--session-id", self.sid, "--provider", "codex")["status"], "quiet")

    def test_intervening_unobserved_edit_cannot_receive_automatic_cleanup(self):
        self.bind()
        self.change("def main():\n    def _unused():\n        return 7\n    return 3\n")
        self.source.write_text("def main():\n    def _unused():\n        return 7\n    return 4\n")
        result = self.cli("--task", "--session-id", self.sid, "--provider", "codex")
        self.assertFalse(any(row["status"] == "applied" for row in result["outcomes"]))
        self.assertIn("_unused", self.source.read_text())

    def test_preexisting_dirty_file_is_not_automatic_cleanup_scope(self):
        self.source.write_text("def main():\n    return 9\n")
        self.bind()
        self.change("def main():\n    def _unused():\n        return 7\n    return 9\n")
        result = self.cli("--task", "--session-id", self.sid, "--provider", "codex")
        self.assertFalse(any(row["status"] == "applied" for row in result["outcomes"]), result)
        self.assertIn("_unused", self.source.read_text())

    def test_complex_review_checkpoint_records_approved_candidate(self):
        (self.repo / "README.md").write_text("See [copy](docs/guide-copy.md).\n")
        self.git("add", "README.md")
        self.git("commit", "-qm", "references copy")
        report = self.cli("--deep")
        candidates = [row for row in report["candidates"] if row["path"] == "docs/guide-copy.md"]
        self.assertTrue(candidates, report)
        self.assertEqual(candidates[0]["risk"], "review")
        candidate = candidates[0]["id"]
        original = self.git("rev-parse", "HEAD").strip()
        tree = self.git("rev-parse", "HEAD^{tree}").strip()
        result = self.cli("--checkpoint", "--approval-ref", "Fixture user approved this reviewed deletion", "--candidate-id", candidate)
        self.assertEqual(result["status"], "checkpoint created")
        self.assertEqual(self.git("rev-parse", "HEAD^").strip(), original)
        self.assertEqual(self.git("rev-parse", "HEAD^{tree}").strip(), tree)
        self.assertIn(result["checkpoint"], (self.knowledge / "CLEANUP.md").read_text())
        self.assertTrue((self.repo / "docs/guide-copy.md").is_file())

    def test_deep_auto_does_not_change_protected_branch(self):
        self.git("checkout", "-qb", "main")
        result = self.cli("--deep")
        self.assertFalse(any(row["status"] == "applied" for row in result["outcomes"]))
        self.assertTrue((self.repo / "docs/guide-copy.md").exists())


if __name__ == "__main__":
    unittest.main()
