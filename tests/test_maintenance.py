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
        path = self.docs / "DEVELOPMENT.md"
        payload = {"tool_name": "Write", "tool_input": {"file_path": str(path)}}
        invoke("event", "--event", "PreToolUse", payload=payload)
        path.write_text(self.active + "[missing](missing.md)\n")
        invoke("event", "--event", "PostToolUse", payload=payload)
        report = invoke("event", "--event", "Stop")
        self.assertEqual(report["decision"], "warn")
        self.assertIn("broken", str(report))
        self.assertNotIn("authorship", str(report))
        self.assertEqual(invoke("event", "--event", "Stop")["decision"], "allow")
        self.assertIn("broken", self.run_cli("--changed", "--session-id", "fixture", "--provider", "codex"))

    def test_document_over_budget_reported(self):
        self.write("ARCHITECTURE.md", "a" * (1024 * 1024 + 1))
        self.assertIn("unavailable", self.run_cli("--full"))


class DocumentHookTests(unittest.TestCase):
    """Run the actual guard against files written by real subprocesses."""

    write = MaintenanceTests.write
    start = MaintenanceTests.start

    def setUp(self):
        MaintenanceTests.setUp(self)
        config = json.loads(self.profile.read_text())
        config["workflow_features"]["recovery"] = True
        self.profile.write_text(json.dumps(config))
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Fixture"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "fixture@example.invalid"], check=True)
        (self.repo / "app.py").write_text("answer = 1\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "app.py"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "fixture"], check=True)
        self.second = self.root / "second"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-qb", "second", str(self.second)], check=True)

    def invoke(self, command, *args, cwd=None, session="writer", provider="codex", payload=None):
        guard = Path(maintenance.__file__).with_name("guard.py")
        output = subprocess.run(
            [sys.executable, "-B", str(guard), "--profile", str(self.profile), command,
             "--session-id", session, "--cwd", str(cwd or self.docs), "--provider", provider, *args],
            check=True, capture_output=True, text=True, input=json.dumps(payload or {}))
        return json.loads(output.stdout)

    def bind(self, **kwargs):
        return self.invoke("bind", "--level", "1", "--task-id", "DEV-1", **kwargs)

    def event(self, name, payload=None, **kwargs):
        return self.invoke("event", "--event", name, payload=payload, **kwargs)

    def script(self, content, *, wrapped=False, **kwargs):
        # Dynamic filename, computed content and a multiline script are opaque to the path parser.
        command = ("from pathlib import Path\n"
                   "root = Path.cwd()\n"
                   "name = 'DEVELOPMENT' + '.md'\n"
                   f"(root / name).write_text({content!r})\n")
        shell = "python3 - <<'PY'\n" + command + "PY"
        payload = {"tool_name": "functions.exec" if wrapped else "exec_command",
                   "tool_input": {"code": "await tools.exec_command(...)"}
                   if wrapped else {"cmd": shell, "workdir": str(self.docs)},
                   "tool_use_id": "script-1"}
        self.assertNotEqual("block", self.event("PreToolUse", payload, **kwargs)["decision"])
        subprocess.run([sys.executable, "-c", command], cwd=self.docs, check=True)
        return self.event("PostToolUse", payload, **kwargs)

    def test_opaque_python_and_wrapped_tool_attributed_to_writer_only(self):
        self.bind()
        self.bind(session="reader")
        for wrapped in (False, True):
            text = self.active + f"Writer update {wrapped}.\n"
            post = self.script(text, wrapped=wrapped)
            self.assertNotIn("Writer update", post.get("context", ""))
            self.assertEqual(self.event("Stop")["decision"], "allow")
            report = self.event("Stop", session="reader")
            self.assertIn("authorship uncertain", report["message"])
            self.assertIn(f"Writer update {wrapped}", report["message"])
            self.assertEqual(self.event("Stop", session="reader")["decision"], "allow")

    def test_shared_registers_report_once_across_scope_and_linked_stop(self):
        self.bind()
        self.bind(cwd=self.second)
        source = self.second / "app.py"
        payload = {"tool_name": "Write", "tool_input": {"file_path": str(source)}}
        self.event("PreToolUse", payload)
        source.write_text("answer = 2\n")
        self.event("PostToolUse", payload)
        self.invoke("record-validation", "--evidence", "Fixture source checked", cwd=self.second)
        self.script(self.active + "Own update.\n", wrapped=True)
        self.assertEqual(self.event("Stop")["decision"], "allow")
        self.write("DEVELOPMENT.md", self.active + "External update.\n")
        report = self.event("Stop")
        self.assertEqual(report["message"].count("authorship uncertain"), 1)
        self.assertEqual(report["message"].count("External update."), 1)
        self.assertEqual(self.event("Stop", cwd=self.second)["decision"], "allow")
        self.assertEqual(self.event("Stop")["decision"], "allow")

    def test_one_external_notice_across_two_bindings(self):
        self.bind()
        self.bind(cwd=self.second)
        self.write("DEVELOPMENT.md", self.active + "External note.\n")
        first = self.event("Stop")
        self.assertIn("External note.", first["message"])
        self.assertEqual(self.event("Stop", cwd=self.second)["decision"], "allow")

    def test_overlapping_sessions_do_not_claim_ambiguous_changes(self):
        self.bind()
        self.bind(session="other")
        opaque = {"tool_name": "functions.exec", "tool_input": {"code": "script"}, "tool_use_id": "one"}
        direct = {"tool_name": "Write", "tool_input": {"file_path": str(self.docs / "DEVELOPMENT.md")},
                  "tool_use_id": "two"}
        self.event("PreToolUse", opaque)
        self.event("PreToolUse", direct, session="other")
        self.write("DEVELOPMENT.md", self.active + "Concurrent change.\n")
        self.event("PostToolUse", direct, session="other")
        self.event("PostToolUse", opaque)
        self.assertIn("authorship uncertain", self.event("Stop")["message"])

    def test_unmatched_opaque_post_does_not_claim_external_write(self):
        self.bind()
        self.write("DEVELOPMENT.md", self.active + "Unobserved change.\n")
        self.event("PostToolUse", {"tool_name": "functions.exec", "tool_input": {"code": "script"},
                                   "tool_use_id": "missing"})
        self.assertIn("authorship uncertain", self.event("Stop")["message"])

    def test_retried_direct_post_does_not_claim_later_external_write(self):
        self.bind()
        payload = {"tool_name": "Write", "tool_input": {"file_path": str(self.docs / "DEVELOPMENT.md")}}
        self.event("PreToolUse", payload)
        self.write("DEVELOPMENT.md", self.active + "Own update.\n")
        self.event("PostToolUse", payload)
        self.assertEqual(self.event("Stop")["decision"], "allow")
        self.write("DEVELOPMENT.md", self.active + "Later external update.\n")
        self.event("PostToolUse", payload)
        self.assertIn("authorship uncertain", self.event("Stop")["message"])

    def test_expired_pre_event_cannot_claim_later_write(self):
        from agentic_workflow.document_tracking import journal_path, PENDING_SECONDS
        self.bind()
        payload = {"tool_name": "functions.exec", "tool_input": {"code": "old call"}, "tool_use_id": "old"}
        self.event("PreToolUse", payload)
        path = journal_path(self.settings)
        state = json.loads(path.read_text())
        for entry in state["pending"].values():
            entry["at"] -= PENDING_SECONDS + 1
        path.write_text(json.dumps(state))
        self.write("DEVELOPMENT.md", self.active + "Unobserved later update.\n")
        self.event("PostToolUse", payload)
        self.assertIn("authorship uncertain", self.event("Stop")["message"])

    def test_prior_external_edit_is_not_claimed_by_later_script(self):
        self.bind()
        self.write("DEVELOPMENT.md", self.active + "External task update.\n")
        post = self.script(self.active + "External task update.\n## DEV-2\nWriter edits other task.\n")
        self.assertIn("External task update.", post["context"])
        self.assertIn("authorship uncertain", self.event("Stop")["message"])

    def test_consecutive_own_script_writes_before_stop(self):
        self.bind()
        for value in range(3):
            self.script(self.active + f"Own update {value}.\n", wrapped=True)
        self.assertEqual(self.event("Stop")["decision"], "allow")

    def test_unbound_knowledge_scope_writer_observed_by_bound_worktree(self):
        self.bind(cwd=self.second)
        self.script(self.active + "Changed through the knowledge root.\n", wrapped=True)
        self.assertEqual(self.event("Stop", cwd=self.second)["decision"], "allow")

    def test_mixed_shared_and_worktree_registers_keep_distinct_baselines(self):
        config = json.loads(self.profile.read_text())
        config["document_paths"]["DEVELOPMENT.md"] = str(self.repo / "DEVELOPMENT.md")
        self.profile.write_text(json.dumps(config))
        for worktree in (self.repo, self.second):
            (worktree / "DEVELOPMENT.md").write_text(self.active)
            self.bind(cwd=worktree)
        self.write("COMPLETED.md", "- **DEV-1** · External milestone.\n")
        (self.repo / "DEVELOPMENT.md").write_text(self.active + "First tree.\n")
        (self.second / "DEVELOPMENT.md").write_text(self.active + "Second tree.\n")
        first = self.event("Stop", cwd=self.repo)["message"]
        second = self.event("Stop", cwd=self.second)["message"]
        self.assertIn("COMPLETED.md (DEV-1)", first)
        self.assertNotIn("COMPLETED.md (DEV-1)", second)
        self.assertIn("First tree.", first)
        self.assertIn("Second tree.", second)
        self.assertEqual(self.event("Stop", cwd=self.repo)["decision"], "allow")
        self.assertEqual(self.event("Stop", cwd=self.second)["decision"], "allow")

    def test_real_provider_adapter_keeps_provider_identity(self):
        self.bind(provider="codex")
        self.bind(provider="claude")
        script = "from pathlib import Path; Path('DEVELOPMENT.md').write_text(" + repr(
            self.active + "Codex adapter write.\n") + ")"
        base = {"cwd": str(self.docs), "session_id": "writer", "tool_name": "functions.exec",
                "tool_input": {"code": script}, "tool_use_id": "adapter-write"}
        adapter = Path(maintenance.__file__).with_name("adapter.py")

        def hook(event, provider):
            output = subprocess.run(
                [sys.executable, "-B", str(adapter), "--profile", str(self.profile), "--provider", provider],
                check=True, capture_output=True, text=True,
                input=json.dumps({**base, "hook_event_name": event}))
            return json.loads(output.stdout)

        self.assertEqual(hook("PreToolUse", "codex"), {})
        subprocess.run([sys.executable, "-c", script], cwd=self.docs, check=True)
        self.assertEqual(hook("PostToolUse", "codex"), {})
        self.assertEqual(hook("Stop", "codex"), {})
        warning = hook("Stop", "claude")["systemMessage"]
        self.assertEqual(warning.count("authorship uncertain"), 1)
        self.assertIn("Codex adapter write.", warning)
        self.assertEqual(hook("Stop", "claude"), {})

    def test_shared_decisions_recovery_uses_each_worktrees_task_links(self):
        config = json.loads(self.profile.read_text())
        config["document_paths"]["DEVELOPMENT.md"] = str(self.repo / "DEVELOPMENT.md")
        self.profile.write_text(json.dumps(config))
        self.write("DECISIONS.md", "## DecisionA\nOriginal A.\n## DecisionB\nOriginal B.\n")
        for tree, link in ((self.repo, "decisiona"), (self.second, "decisionb")):
            (tree / "DEVELOPMENT.md").write_text(self.active + f"[Decision](DECISIONS.md#{link})\n")
            self.bind(cwd=tree)
        self.write("DECISIONS.md", "## DecisionA\nOriginal A.\n## DecisionB\nChanged B.\n")
        self.assertNotIn("Original A.", self.event("Stop", cwd=self.repo).get("message", ""))
        self.assertIn("Changed B.", self.event("Stop", cwd=self.second)["message"])
        self.assertEqual(self.event("Stop", cwd=self.second)["decision"], "allow")

    def test_identical_edits_to_distinct_worktree_registers_are_both_reported(self):
        config = json.loads(self.profile.read_text())
        config["document_paths"]["DEVELOPMENT.md"] = str(self.repo / "DEVELOPMENT.md")
        self.profile.write_text(json.dumps(config))
        for tree in (self.repo, self.second):
            (tree / "DEVELOPMENT.md").write_text(self.active)
            self.bind(cwd=tree)
        target = self.second / "app.py"
        payload = {"tool_name": "Write", "tool_input": {"file_path": str(target)}}
        self.event("PreToolUse", payload, cwd=self.repo)
        target.write_text("answer = 3\n")
        self.event("PostToolUse", payload, cwd=self.repo)
        self.invoke("record-validation", "--evidence", "Fixture checked", cwd=self.second)
        for tree in (self.repo, self.second):
            (tree / "DEVELOPMENT.md").write_text(self.active + "Same separate change.\n")
        report = self.event("Stop", cwd=self.repo)["message"]
        self.assertEqual(report.count("authorship uncertain"), 2)
        self.assertIn(str(self.repo), report)
        self.assertIn(str(self.second), report)
