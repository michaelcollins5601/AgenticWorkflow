"""Regression checks for recovery interacting with the guard's other responsibilities."""
import unittest

import test_recovery as fixture


class RecoveryIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.RecoveryTests.setUpClass.__func__(cls)
        cls.addClassCleanup(cls.temp.cleanup)

    git = staticmethod(fixture.RecoveryTests.git)
    cli = fixture.RecoveryTests.cli
    hook = fixture.RecoveryTests.hook
    bind = fixture.RecoveryTests.bind

    def setUp(self):
        fixture.RecoveryTests.setUp(self)
        self.assertEqual(self.bind(provider="codex")[0], 0)

    def test_child_receiving_update_does_not_consume_parent_notice(self):
        self.decision.write_text("| DEV-01 | reversed |\n")
        _, child = self.cli("event", "--event", "SubagentStart", provider="codex",
                            payload={"agent_id": "helper"})
        self.assertIn("reversed", child["context"])
        self.assertIn("reversed", self.hook(provider="codex")["context"])
        self.assertFalse(self.hook(provider="codex").get("context"))

    def test_two_compactions_separated_by_tool_activity_only(self):
        def compact():
            return self.cli("event", "--event", "SessionStart", provider="codex",
                            payload={"source": "compact"})[1].get("context")

        self.assertIn("Failed", compact())
        self.assertFalse(compact())
        self.hook(provider="codex")
        self.assertIn("Failed", compact())

    def test_mixed_patch_preserves_both_diff_warning_and_external_decision(self):
        source = self.repo / "src/app.py"
        args = {"command": (
            f"*** Begin Patch\n*** Update File: {source}\n@@\n-answer = 1\n+answer = 2  \n"
            f"*** Update File: {self.docs}\n@@\n-Next: check signal\n+Next: run tests\n*** End Patch"
        )}
        self.assertEqual(self.hook("apply_patch", args, provider="codex")["decision"], "allow")
        source.write_text("answer = 2  \n")
        self.docs.write_text(self.docs.read_text().replace("check signal", "run tests"))
        self.decision.write_text("| DEV-01 | reversed |\n")
        result = self.hook("apply_patch", args, provider="codex", event="PostToolUse")
        self.assertEqual(result["decision"], "warn")
        self.assertIn("diff --check", result["message"])
        self.assertIn("reversed", result["context"])
        self.assertNotIn("run tests", result["context"])
