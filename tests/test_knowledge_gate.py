"""Exercise knowledge advisories through the shared guard's public CLI."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


GUARD = Path(__file__).resolve().parents[1] / "agentic_workflow" / "guard.py"


class KnowledgeGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.repo = base / "code"
        self.repo.mkdir()
        self.knowledge = base / "knowledge"
        self.knowledge.mkdir()
        self.git("init", "-qb", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / "src").mkdir()
        (self.repo / "src/app.py").write_text("answer = 1\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.initial_revision = self.git("rev-parse", "HEAD").strip()
        self.git("update-ref", "refs/remotes/origin/main", self.initial_revision)
        self.documents = {
            "AGENTS.md": "# Working instructions\nRead the task registers.\n",
            "BUGS.md": "# Bugs\n\n### BUG-01\nStatus: active\nNext: reproduce.\n",
            "DEVELOPMENT.md": (
                "# Development\n\n## Integration review checkpoint\n\n"
                f"- Central `origin/main` reviewed through `{self.initial_revision}`.\n\n"
                "## DEV-01 · Current task\n\n"
                "**Status:** active.\nUpdated: 2026-01-01\nNext: run the targeted check.\n\n"
                "## DEV-010 · Different task\n\nStatus: active.\nNext: investigate independently.\n"
            ),
            "COMPLETED.md": "# Completed\n\n- **DEV-02**: Earlier work delivered.\n",
            "INSIGHTS.md": "# Insights\n\n- Prior insight.\n",
            "DECISIONS.md": "# Decisions\n\n- Prior decision.\n",
        }
        for name, content in self.documents.items():
            (self.knowledge / name).write_text(content, encoding="utf-8")
        self.profile = base / "profile.json"
        self.profile_data = {
            "schema_version": 1,
            "project_id": "knowledge-fixture",
            "display_name": "Knowledge fixture",
            "repository": str(self.repo),
            "knowledge_root": str(self.knowledge),
            "state_dir": str(base / "state"),
            "storage": "local",
            "document_paths": {name: str(self.knowledge / name) for name in self.documents},
            "spec_roots": [str(self.knowledge)],
            "protected_branches": ["main"],
            "pr_base": "main",
            "modes": {"codex": "enforce", "claude": "enforce"},
            "knowledge_check": "warn",
        }
        self.write_profile()

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", "-C", str(cwd or self.repo), *args],
            check=True, capture_output=True, text=True,
        ).stdout

    def write_profile(self):
        self.profile.write_text(json.dumps(self.profile_data), encoding="utf-8")

    def cli(self, command, *args, cwd=None, provider="codex", session="session-1", payload=None):
        completed = subprocess.run(
            [sys.executable, "-B", str(GUARD), "--profile", str(self.profile), command,
             "--cwd", str(cwd or self.repo), "--session-id", session, "--provider", provider, *args],
            input=json.dumps(payload or {}), capture_output=True, text=True,
        )
        self.assertEqual(completed.stderr, "", completed.stderr)
        return completed.returncode, json.loads(completed.stdout)

    def event(self, event, tool=None, arguments=None, **kwargs):
        payload = {"hook_event_name": event}
        if tool is not None:
            payload.update(tool_name=tool, tool_input=arguments or {})
        code, result = self.cli("event", "--event", event, payload=payload, **kwargs)
        self.assertEqual(code, 0, result)
        return result

    def bind(self, task="DEV-01", *args, **kwargs):
        code, result = self.cli("bind", "--task-id", task, "--level", "1", *args, **kwargs)
        self.assertEqual(code, 0, result)
        self.assertTrue(result["ready_for_source_edits"], result)

    def validate(self, **kwargs):
        code, result = self.cli("record-validation", "--evidence", "Targeted fixture check", **kwargs)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "recorded")

    def source_attempt(self, text=None, path=None, **kwargs):
        source = path or self.repo / "src/app.py"
        arguments = {"file_path": str(source), "content": text or "answer = 2\n"}
        before = self.event("PreToolUse", "Write", arguments, **kwargs)
        self.assertEqual(before["decision"], "allow", before)
        if text is not None:
            source.write_text(text, encoding="utf-8")
        after = self.event("PostToolUse", "Write", arguments, **kwargs)
        self.assertEqual(after["decision"], "allow", after)

    def edit_document(self, name, previous, replacement):
        path = self.knowledge / name
        content = path.read_text(encoding="utf-8")
        self.assertIn(previous, content)
        path.write_text(content.replace(previous, replacement, 1), encoding="utf-8")

    def append_document(self, name, content):
        with (self.knowledge / name).open("a", encoding="utf-8") as document:
            document.write(content)

    def assert_advisory(self, result, *indications):
        self.assertEqual(result["decision"], "warn", result)
        explanation = f"{result.get('message', '')} {result.get('context', '')}".lower()
        for indication in indications:
            self.assertIn(indication.lower(), explanation, result)

    def assert_quiet_stop(self, **kwargs):
        result = self.event("Stop", **kwargs)
        self.assertEqual(result["decision"], "allow", result)

    def test_unbound_read_only_and_binding_without_work_are_quiet(self):
        result = self.event("PreToolUse", "Bash", {"command": "git status --short"})
        self.assertEqual(result["decision"], "allow")
        self.assert_quiet_stop()
        self.bind()
        self.assert_quiet_stop()

    def test_opt_out_and_legacy_default_preserve_existing_behavior(self):
        for mode in (None, "off"):
            with self.subTest(mode=mode):
                if mode is None:
                    self.profile_data.pop("knowledge_check", None)
                else:
                    self.profile_data["knowledge_check"] = mode
                self.write_profile()
                session = f"mode-{mode}"
                self.bind(session=session)
                self.source_attempt(f"answer = {mode!r}\n", session=session)
                self.validate(session=session)
                self.assert_quiet_stop(session=session)

    def test_actual_source_change_warns_even_with_validation_and_deduplicates(self):
        self.bind()
        self.source_attempt("answer = 2\n")
        self.validate()
        self.assert_advisory(self.event("Stop"), "DEV-01")
        self.assert_quiet_stop()
        self.assertEqual(self.cli("status")[1]["knowledge_stats"], {"warnings": 1})
        self.source_attempt("answer = 3\n")
        self.validate()
        self.assert_advisory(self.event("Stop"), "DEV-01")
        self.assert_quiet_stop()

    def test_provider_adapter_exposes_advice_without_blocking(self):
        for provider in ("codex", "claude"):
            with self.subTest(provider=provider):
                self.bind(provider=provider)
                self.source_attempt(f"answer = {provider!r}\n", provider=provider)
                self.validate(provider=provider)
                payload = {"hook_event_name": "Stop", "session_id": "session-1", "cwd": str(self.repo)}
                command = [sys.executable, "-B", str(GUARD.with_name("adapter.py")),
                           "--profile", str(self.profile), "--provider", provider]
                first = subprocess.run(command, input=json.dumps(payload), capture_output=True,
                                       text=True, check=True)
                self.assertEqual(first.stderr, "")
                output = json.loads(first.stdout)
                self.assertIn("DEV-01", output["systemMessage"])
                self.assertNotIn("decision", output)
                self.assertNotIn("permissionDecision", output.get("hookSpecificOutput", {}))
                second = subprocess.run(command, input=json.dumps(payload), capture_output=True,
                                        text=True, check=True)
                self.assertEqual(json.loads(second.stdout), {})

    def test_reverted_change_then_repeated_change_gets_a_fresh_notice(self):
        self.bind()
        self.source_attempt("answer = 2\n")
        self.validate()
        self.assert_advisory(self.event("Stop"), "DEV-01")
        self.source_attempt("answer = 1\n")
        self.validate()
        self.assert_quiet_stop()
        self.source_attempt("answer = 2\n")
        self.validate()
        self.assert_advisory(self.event("Stop"), "DEV-01")

    def test_no_actual_source_change_does_not_require_knowledge_update(self):
        self.bind()
        self.source_attempt()  # The proposed tool input never changes the file.
        self.validate()
        self.assert_quiet_stop()
        self.source_attempt("answer = 1\n")  # A byte-identical write is also a no-op.
        self.validate()
        self.assert_quiet_stop()

    def test_level_one_actual_progress_requires_no_extra_command(self):
        self.bind()
        self.source_attempt("answer = 2\n")
        self.edit_document("DEVELOPMENT.md", "Next: run the targeted check.",
                           "Next: reviewed the targeted check and isolated a second case.")
        self.validate()
        self.assert_quiet_stop()
        self.source_attempt("answer = 3\n")
        self.validate()
        self.assert_advisory(self.event("Stop"), "DEV-01")

    def test_unrelated_task_date_and_whitespace_do_not_count_as_progress(self):
        self.bind()
        self.source_attempt("answer = 2\n")
        self.edit_document("DEVELOPMENT.md", "investigate independently.", "independent task fixed.")
        self.edit_document("DEVELOPMENT.md", "Updated: 2026-01-01", "Updated: 2026-01-02")
        self.edit_document("DEVELOPMENT.md", "Next: run the targeted check.", "Next:  run the targeted check.  ")
        self.validate()
        self.assert_advisory(self.event("Stop"), "DEV-01")

    def test_switching_tasks_reports_incomplete_earlier_handoff(self):
        self.bind()
        self.source_attempt("answer = 2\n")
        self.validate()
        code, result = self.cli("bind", "--task-id", "BUG-01", "--level", "1")
        self.assertEqual(code, 0, result)
        self.assertTrue(result["ready_for_source_edits"], result)
        self.assertTrue(result.get("previous_handoff_warnings"), result)
        self.assert_quiet_stop()

    def test_status_completion_requires_matching_completed_entry(self):
        self.bind()
        self.source_attempt("answer = 2\n")
        self.edit_document("DEVELOPMENT.md", "**Status:** active.", "**Status:** completed.")
        self.edit_document("DEVELOPMENT.md", "Next: run the targeted check.", "Result: targeted check passed.")
        self.append_document("COMPLETED.md", "- **DEV-010**: Different work completed.\n")
        self.validate()
        self.assert_advisory(self.event("Stop"), "COMPLETED.md")
        self.append_document("COMPLETED.md", "- **DEV-01**: Implemented the change; targeted check passed.\n")
        self.assert_quiet_stop()
        self.assertEqual(self.cli("status")[1]["status"], "unbound")

    def test_completed_task_stays_quiet_until_fresh_bind(self):
        self.profile_data["workflow_features"] = {"maintenance": True, "recovery": True, "coordination": True}
        self.write_profile()
        self.bind()
        self.bind(provider="claude")
        self.validate()
        self.edit_document("DEVELOPMENT.md", "run the targeted check", "publish the result")
        self.append_document("COMPLETED.md", "- **DEV-01**: Targeted check passed.\n")
        _, receipt = self.cli("record-handoff", "--status", "completed")
        self.assertEqual(receipt["status"], "recorded")
        self.edit_document("DEVELOPMENT.md", "publish the result", "verify the new control")
        self.append_document("COMPLETED.md", "- **DEV-01**: Another session updated the results.\n")
        self.assert_quiet_stop()
        self.assert_quiet_stop()
        for event in ("SessionStart", "SubagentStart", "PreCompact", "UserPromptSubmit"):
            context = self.event(event)["context"]
            self.assertNotIn("Task DEV-01 evidence", context)
            self.assertNotIn("Bound task: DEV-01", context)
        self.assertEqual(self.cli("record-handoff", "--status", "completed")[1]["status"], "recorded")
        self.assertEqual(self.cli("status")[1]["status"], "unbound")
        self.assertEqual(self.cli("status", provider="claude")[1]["task_id"], "DEV-01")
        self.assert_advisory(self.event("Stop", provider="claude"), "DEV-01")
        write = self.event("PreToolUse", "Write", {"file_path": str(self.repo / "src/app.py")})
        self.assertEqual(write["decision"], "block")
        _, bound = self.cli("bind", "--task-id", "DEV-01", "--level", "1")
        self.assertIn("verify the new control", bound["context"])
        self.assertIsNone(self.cli("status")[1]["validation_ref"])
        self.assert_quiet_stop()
        self.edit_document("DEVELOPMENT.md", "verify the new control", "repeat with fresh evidence")
        self.assert_advisory(self.event("Stop"), "DEV-01")

    def test_legacy_completion_and_pending_work(self):
        self.bind()
        path, = (self.profile.parent / "state").glob("*-codex.json")
        state = json.loads(path.read_text())
        handoff = state["knowledge_handoff"]
        handoff.update(last_status="completed", significant_pending=True)
        path.write_text(json.dumps(state))
        self.assert_advisory(self.event("Stop"), "DEV-01")
        handoff.pop("significant_pending")
        path.write_text(json.dumps(state))
        self.assertNotIn("Bound task: DEV-01", self.event("SessionStart")["context"])
        self.assertEqual(self.cli("status")[1]["status"], "unbound")

    def test_explicit_close_without_knowledge_pilot(self):
        self.profile_data["knowledge_check"] = "off"
        self.write_profile()
        self.bind(provider="claude")
        self.assertEqual(self.cli("record-handoff", "--status", "completed", provider="claude")[1]["status"], "recorded")
        self.assertEqual(self.cli("status", provider="claude")[1]["status"], "unbound")

    def test_explicit_completed_handoff_validates_both_entries(self):
        self.bind()
        self.source_attempt("answer = 2\n")
        self.validate()
        self.edit_document("DEVELOPMENT.md", "Next: run the targeted check.", "Result: targeted check passed.")
        _, result = self.cli("record-handoff", "--status", "completed")
        self.assertEqual(result["status"], "incomplete", result)
        self.assertTrue(result.get("problems"), result)
        self.assertIn("COMPLETED.md", json.dumps(result["problems"]))
        self.assertEqual(self.cli("status")[1]["status"], "bound")
        self.append_document("COMPLETED.md", "- **DEV-01**: Implemented the change; targeted check passed.\n")
        code, result = self.cli("record-handoff", "--status", "completed")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "recorded", result)
        self.assert_quiet_stop()

    def test_meaningful_non_code_research_uses_task_record(self):
        self.bind("BUG-01", "--knowledge-task")
        self.assert_advisory(self.event("Stop"), "BUG-01")
        self.assertEqual(self.cli("status")[1]["status"], "bound")
        self.assert_quiet_stop()
        self.edit_document("BUGS.md", "Next: reproduce.", "Finding: reproduction confirmed on the control.\nNext: compare the baseline.")
        code, result = self.cli("record-handoff", "--status", "progress")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "recorded", result)
        self.assert_quiet_stop()

    def test_non_code_research_update_can_satisfy_stop_without_extra_receipt(self):
        self.bind("BUG-01", "--knowledge-task")
        self.edit_document("BUGS.md", "Next: reproduce.",
                           "Finding: known original measurement supports the hypothesis.")
        self.assert_quiet_stop()

    def test_additional_declared_knowledge_documents_are_verified(self):
        self.bind("BUG-01", "--knowledge-task")
        self.edit_document("BUGS.md", "Next: reproduce.", "Blocked: missing the independent control.")
        _, result = self.cli("record-handoff", "--status", "blocked", "--document", "INSIGHTS.md",
                             "--document", "DECISIONS.md")
        self.assertEqual(result["status"], "incomplete", result)
        self.assertIn("INSIGHTS.md", json.dumps(result.get("problems")))
        self.assertIn("DECISIONS.md", json.dumps(result.get("problems")))
        self.append_document("INSIGHTS.md", "\n- Match the independent control to the acquisition.\n")
        self.append_document("DECISIONS.md", "\n- Wait for the independent control before changing the rule.\n")
        code, result = self.cli("record-handoff", "--status", "blocked", "--document", "INSIGHTS.md",
                                "--document", "DECISIONS.md")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "recorded", result)
        self.assertEqual(self.cli("status")[1]["status"], "bound")
        self.assert_quiet_stop()

    def test_linked_worktree_write_is_checked_from_knowledge_scope(self):
        linked = self.repo.parent / "linked worktree"
        self.git("worktree", "add", "-qb", "feature", str(linked))
        self.bind(cwd=linked)
        self.source_attempt("answer = 2\n", path=linked / "src/app.py", cwd=self.knowledge)
        self.validate(cwd=linked)
        self.assert_advisory(self.event("Stop", cwd=self.knowledge), "DEV-01")
        self.assert_quiet_stop(cwd=self.knowledge)
        self.assert_quiet_stop(cwd=linked, session="independent")
        self.assert_quiet_stop(cwd=linked, provider="claude")

    def test_upstream_checkpoint_warns_once_and_refresh_resolves_it(self):
        self.bind()
        self.git("commit", "--allow-empty", "-qm", "upstream change")
        revised = self.git("rev-parse", "HEAD").strip()
        self.git("update-ref", "refs/remotes/origin/main", revised)
        result = self.event("Stop")
        self.assert_advisory(result, "checkpoint")
        self.assert_quiet_stop()
        self.edit_document("DEVELOPMENT.md", self.initial_revision, revised)
        self.assert_quiet_stop()
        self.git("commit", "--allow-empty", "-qm", "another upstream change")
        self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD").strip())
        self.assert_advisory(self.event("Stop"), "checkpoint")

    def test_observed_git_sync_checks_checkpoint_without_task_binding(self):
        self.git("commit", "--allow-empty", "-qm", "teammate change")
        revised = self.git("rev-parse", "HEAD").strip()
        self.git("update-ref", "refs/remotes/origin/main", revised)
        self.assert_quiet_stop()  # A stale ref alone does not burden a simple read-only task.
        response = self.event("PostToolUse", "Bash", {"command": "git fetch origin"})
        self.assertEqual(response["decision"], "allow", response)
        self.assert_advisory(self.event("Stop"), "checkpoint")
        self.assert_quiet_stop()
        self.edit_document("DEVELOPMENT.md", self.initial_revision, revised)
        self.assert_quiet_stop()

    def test_enabling_advisory_does_not_retroactively_warn_existing_state(self):
        self.profile_data["knowledge_check"] = "off"
        self.write_profile()
        self.bind()
        self.source_attempt("answer = 2\n")
        self.validate()
        self.profile_data["knowledge_check"] = "warn"
        self.write_profile()
        self.assert_quiet_stop()
        self.source_attempt("answer = 3\n")
        self.validate()
        self.assert_advisory(self.event("Stop"), "DEV-01")


if __name__ == "__main__":
    unittest.main()
