"""Profile validation fixtures: explicit configuration and no implicit project selection."""

import json
from pathlib import Path
import tempfile
import unittest

from agentic_workflow.profile import Profile, ProfileError


class ProfileTests(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name).resolve()
        self.repo = self.root / "checkout"
        self.knowledge = self.root / "knowledge"
        self.path = self.root / "profile.json"
        self.config = {"schema_version": 1, "project_id": "fixture", "display_name": "Fixture",
                       "repository": str(self.repo), "knowledge_root": str(self.knowledge),
                       "state_dir": str(self.root / "state"), "document_paths": {"AGENTS.md": str(self.knowledge / "AGENTS.md")},
                       "spec_roots": [str(self.knowledge / "specs"), str(self.repo / "docs/plans")]}

    def load(self, **changes):
        self.path.write_text(json.dumps({**self.config, **changes}), encoding="utf-8")
        return Profile.load(self.path)

    def test_deterministic_defaults_and_no_protected_branch_assumption(self):
        profile = self.load()
        self.assertEqual(profile.state_key_version, 2)
        self.assertEqual(profile.modes, {"codex": "warn", "claude": "warn", "git": "warn"})
        self.assertEqual(profile.knowledge_check, "off")
        self.assertEqual(profile.simplify, {"mode": "off", "protected_paths": [],
                                           "regenerable_files": {}, "validation_commands": []})
        self.assertFalse(profile.protected_branches)
        self.assertIsNone(profile.pr_base)
        self.assertFalse(profile.source_dirs)
        self.assertIn(".py", profile.source_extensions)

    def test_profile_settings_are_loaded_without_execution(self):
        profile = self.load(storage={"kind": "local"}, protected_branches=["release", "refs/heads/stable"],
                            pr_base="refs/heads/release", raw_advisory_suffixes=[".RAW"],
                            source_dirs=["packages/service"], source_excluded_dirs=["packages/service/generated"],
                            private_names=["local-secret.txt"], task_id_pattern="task_[0-9]+",
                            validation_commands=["example check"], authorities={"architecture": "Maintainer"})
        self.assertEqual(profile.protected_branches, {"refs/heads/release", "refs/heads/stable"})
        self.assertEqual(profile.pr_base, "release")
        self.assertEqual(profile.raw_advisory_suffixes, {".raw"})
        self.assertEqual(profile.source_dirs, {"packages/service"})
        self.assertTrue(profile.task_id_pattern.fullmatch("task_201"))
        self.assertEqual(profile.authorities, {"architecture": "Maintainer"})
        self.assertEqual(profile.validation_commands, ["example check"])

    def test_invalid_schema_paths_and_policies_are_rejected(self):
        invalid = [
            {"schema_version": True}, {"schema_version": 2}, {"state_key_version": 3},
            {"repository": "relative/repo"}, {"project_id": "../outside"},
            {"document_paths": {"AGENTS.md": str(self.root / "outside.md")}},
            {"spec_roots": [str(self.root / "outside")]}, {"modes": {"claude": "sometimes"}},
            {"modes": {"other": "enforce"}}, {"private_names": ["nested/path"]},
            {"private_directories": ["../outside"]}, {"protected_branches": ["bad branch"]},
            {"task_id_pattern": "[unterminated"}, {"raw_advisory_suffixes": ["no-dot"]},
            {"knowledge_check": "enforce"}, {"knowledge_check": True}, {"knowledge_check": None},
            {"knowledge_check": ["warn"]},
            {"simplify": None}, {"simplify": {"mode": "enforce"}},
            {"simplify": {"unknown": True}}, {"simplify": {"protected_paths": ["../outside"]}},
            {"simplify": {"protected_paths": ["foo/./bar"]}},
            {"simplify": {"regenerable_files": {"../other": ["make", "{output}"]}}},
            {"simplify": {"regenerable_files": {"*.generated": ["make", "{output}"]}}},
            {"simplify": {"regenerable_files": {"doc.txt": ["make"]}}},
            {"simplify": {"regenerable_files": {"doc.txt": ["{output}"]}}},
            {"simplify": {"validation_commands": ["pytest"]}},
            {"simplify": {"validation_commands": [["pytest", 4]]}},
            {"simplify": {"validation_commands": [["", "arg"]]}},
        ]
        for values in invalid:
            with self.subTest(values=values):
                with self.assertRaises(ProfileError):
                    self.load(**values)
        with self.assertRaises(ProfileError):
            Profile.load("relative-profile.json")
        with self.assertRaises(ProfileError):
            Profile.load(self.root / "does-not-exist.json")

    def test_knowledge_check_can_be_enabled_independently(self):
        profile = self.load(knowledge_check="warn", modes={"codex": "enforce", "claude": "warn"})
        self.assertEqual(profile.knowledge_check, "warn")
        self.assertEqual(profile.mode_for("codex"), "enforce")
        self.assertEqual(profile.mode_for("claude"), "warn")


    def test_simplify_profile_opt_in_and_commands_are_not_executed(self):
        profile = self.load(knowledge_check="warn", modes={"codex": "enforce"}, simplify={
            "mode": "auto", "protected_paths": ["docs/decisions", "migrations"],
            "regenerable_files": {"generated/demo.txt": ["missing-command", "--output={output}"]},
            "validation_commands": [["missing-command", "--check"]],
        })
        self.assertEqual(profile.simplify, {
            "mode": "auto", "protected_paths": ["docs/decisions", "migrations"],
            "regenerable_files": {"generated/demo.txt": ["missing-command", "--output={output}"]},
            "validation_commands": [["missing-command", "--check"]],
        })
        self.assertEqual(profile.knowledge_check, "warn")
        self.assertEqual(profile.mode_for("codex"), "enforce")


if __name__ == "__main__":
    unittest.main()
