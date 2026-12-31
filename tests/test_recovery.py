"""Exercise optional context delivery through the shared guard."""
import json
import unittest
import test_core_guard as core
from agentic_workflow import adapter, profile


class RecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        core.GuardTests.setUpClass.__func__(cls)

    git = staticmethod(core.GuardTests.git)
    cli = core.GuardTests.cli
    hook = core.GuardTests.hook
    bind = core.GuardTests.bind

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        core.GuardTests.setUp(self)
        (self.knowledge / "AGENTS.md").write_text("# Working policy\nRead the registers.\n")
        self.decision = self.knowledge / "DECISIONS.md"
        self.decision.write_text("| DEV-01 | retain |\n")
        self.docs = self.knowledge / "DEVELOPMENT.md"
        self.docs.write_text("## DEV-01\nTried first. Failed.\nNext: check signal\n## DEV-02\nOther task\n")
        self.config = dict(self.profile_data, workflow_features={"recovery": True},
                           document_paths=dict(self.profile_data["document_paths"], **{"DECISIONS.md": str(self.decision)}))
        self.profile.write_text(json.dumps(self.config))

    def test_quiet_and_safety(self):
        for provider in ["claude", "codex"]:
            self.assertIn("Working policy", self.hook(event="SessionStart", provider=provider)["context"])
            self.assertFalse(self.hook(event="SessionStart", provider=provider).get("context"))
            self.assertEqual(self.hook(provider=provider)["decision"], "block")
            for i in range(20):
                if i == 10:
                    self.assertIn("Failed", self.bind(provider=provider)[1]["context"])
                self.assertFalse(self.hook(event="UserPromptSubmit", provider=provider).get("context"))
            self.assertFalse(self.bind(provider=provider)[1].get("context"))

    def test_boundaries(self):
        self.bind(provider="codex")
        def start(source="compact", **kw):
            return self.cli("event", "--event", "SessionStart", provider="codex", payload=dict(source=source, **kw))[1].get("context")
        self.assertIn("Failed", start())
        self.assertFalse(start())
        self.hook(event="UserPromptSubmit",provider="codex")
        self.assertIn("Failed",start())
        self.assertIn("Failed",start("fork"))
        self.assertIn("Failed",self.hook(event="SubagentStart",provider="codex")["context"])
        self.assertNotIn("Failed",self.hook(event="SessionStart",provider="codex",cwd=self.second)["context"])
        self.assertFalse(self.hook(event="SessionStart",provider="codex",cwd=self.unrelated).get("context"))
        self.assertIn("Next",self.cli("resume",provider="codex")[1]["context"])
        self.assertIn("Other task",self.cli("bind","--task-id","DEV-02","--level","1",provider="codex")[1]["context"])
        self.assertIn("Failed", self.bind(provider="codex")[1]["context"])

    def test_critical_tail_and_delta(self):
        self.docs.write_text("## DEV-01\n" + "Long observation.\n"*200 + "Decision reversed.\n## DEV-03\nUnrelated\n")
        context = self.bind(provider="claude")[1]["context"]
        self.assertIn("reversed",context)
        self.assertNotIn("Unrelated",context)
        self.docs.write_text(self.docs.read_text()+"more unrelated\n")
        self.assertFalse(self.hook().get("context"))
        self.decision.write_text("| DEV-01 | revised |\n")
        self.assertIn("revised",self.hook().get("context",""))
        self.assertFalse(self.hook().get("context"))
        self.docs.unlink()
        self.assertIn("unavailable", self.cli("resume",provider="claude")[1]["context"])

    def test_disabled_and_invalid_profile(self):
        self.profile.write_text(json.dumps(self.profile_data))
        self.assertIn("knowledge root",self.hook(event="UserPromptSubmit")["context"])
        for settings in ({"bad":True},{"review":1}):
            self.profile.write_text(json.dumps(dict(self.config,workflow_features=settings)))
            with self.assertRaises(profile.ProfileError):
                profile.Profile.load(self.profile)

    def test_explicit_handoff_tracks_observed_changes_between_sessions(self):
        self.bind(provider="codex")
        self.hook(provider="codex")
        rc, handoff = self.cli("record-handoff", "--status", "progress", provider="codex")
        self.assertEqual(rc, 0, handoff)
        (self.repo/"src/app.py").write_text("answer = 7\n")
        context = self.bind(provider="codex", session="next-session")[1]["context"]
        self.assertIn("Changed observed paths: src/app.py", context)
        self.assertNotIn("answer = 7", context)

    def test_inline_prompt_and_authorization(self):
        from unittest.mock import patch
        for provider in ("codex", "claude"):
            payload = dict(cwd=str(self.repo), session_id=provider, hook_event_name="UserPromptSubmit")
            with patch("subprocess.run", side_effect=AssertionError("Unneeded subprocess")):
                self.assertEqual(adapter.run(str(self.profile), provider, payload), {})
            payload.update(hook_event_name="PreToolUse", tool_name="Write",
                           tool_input={"file_path": "src/app.py"})
            output = adapter.run(str(self.profile), provider, payload)
            self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_linked_decision_and_policy_change(self):
        self.docs.write_text("## DEV-01\n[rule](DECISIONS.md#review-rule)\n")
        self.decision.write_text("## Review rule\nPrior rule\n## Other\nUnrelated\n")
        first = self.bind(provider="codex")[1]["context"]
        self.assertIn("Prior rule", first)
        self.assertNotIn("Unrelated", first)
        self.decision.write_text("## Review rule\nNew rule\n")
        self.assertIn("New rule", self.hook(provider="codex")["context"])
        (self.knowledge/"AGENTS.md").write_text("New policy\n")
        self.assertIn("instructions changed", self.hook(provider="codex")["context"])
