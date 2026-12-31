"""Check the opt-in reuse procedure and the existing three-section spec contract."""
from pathlib import Path
import unittest

from agentic_workflow.guard import inspect_spec

ROOT = Path(__file__).resolve().parents[1]


class ReuseTests(unittest.TestCase):
    def test_optional_plan_question_preserves_spec_contract(self):
        path = ROOT / "templates/SPEC-TEMPLATE.md"
        digest, missing = inspect_spec(path)
        self.assertTrue(digest)
        self.assertFalse(missing)
        plan = path.read_text().split("## Plan\n")[1].split("## Validation\n")[0]
        self.assertIn("reuse", plan)
        self.assertIn("Optional", plan)

    def test_feature_gated_examples_cover_both_reuse_and_separation(self):
        skill = (ROOT / "skills/agentic-workflow/SKILL.md").read_text()
        section = skill.split("## Reuse before implementation\n")[-1]
        for term in ("workflow_features.reuse", "typo", "helper", "algorithm", "different contracts"):
            self.assertIn(term, section)
