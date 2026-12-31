"""Exercise content-aware knowledge checks against private and worktree documents."""

import json
from pathlib import Path
import tempfile
import unittest

from agentic_workflow.knowledge import MAX_DOCUMENT_BYTES, problems, reviewed_checkpoint, snapshot
from agentic_workflow.profile import Profile, Scope


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.repo = base / "main"
        self.linked = base / "linked"
        self.knowledge = base / "private"
        for path in (self.repo, self.linked, self.knowledge):
            path.mkdir()
        self.profile_file = base / "profile.json"
        self.paths = {name: str(self.knowledge / name) for name in
                      ("BUGS.md", "DEVELOPMENT.md", "COMPLETED.md", "INSIGHTS.md")}
        self.config = {"schema_version": 1, "project_id": "fixture", "display_name": "Fixture",
                       "repository": str(self.repo), "knowledge_root": str(self.knowledge),
                       "state_dir": str(base / "state"), "document_paths": self.paths}
        self.scope = Scope(self.repo, True)
        self.settings = self.load_profile()
        self.write("BUGS.md", "# Bugs\n\n### BUG-01\nStatus: open\nObserved: missing value.\n")
        self.write("DEVELOPMENT.md", "# Active\n\n## DEV-01 — Feature\n**Status:** In progress.\n**Updated:** 2026-01-01\n"
                                    "Plan: compare two values.\n\n## DEV-010 — Other\nOwner: Ari.\n")
        self.write("COMPLETED.md", "# Completed\n")
        self.write("INSIGHTS.md", "# Insights\n**Updated:** 2026-01-01\nLesson: preserve evidence.\n")

    def load_profile(self):
        self.profile_file.write_text(json.dumps(self.config), encoding="utf-8")
        return Profile.load(self.profile_file)

    def write(self, name, text):
        Path(self.paths[name]).write_text(text, encoding="utf-8")

    def get(self, task="DEV-01", scope=None):
        return snapshot(self.settings, scope or self.scope, task)

    def test_meaningful_entry_change_ignores_heading_date_whitespace_and_other_task(self):
        before = self.get()
        self.write("DEVELOPMENT.md", "# Active\n\n## DEV-01 — Different title\nStatus:  In progress.\n"
                                    "Updated: 2026-01-02\n\nPlan: compare   two values.\n\n"
                                    "## DEV-010 — Other\nOwner: Maya.\n")
        self.assertEqual(self.get()["entries"], before["entries"])
        self.assertEqual(len(problems(before, self.get())), 1)
        self.write("DEVELOPMENT.md", "# Active\n## DEV-01\nStatus: in progress\nProgress: comparison succeeded.\n")
        self.assertEqual(problems(before, self.get()), [])

    def test_heading_only_dated_shell_and_templates_do_not_count(self):
        self.write("BUGS.md", "# Bugs\n")
        before = self.get("BUG-01")
        self.write("BUGS.md", "# Bugs\n## BUG-01\nUpdated: 2026-01-02\n<!-- Observed: example -->\n")
        after = self.get("BUG-01")
        self.assertIsNone(after["entries"]["BUGS.md"])
        self.assertTrue(problems(before, after))

    def test_new_bug_record_is_relevant_without_development_change(self):
        self.write("BUGS.md", "# Bugs\n")
        before = self.get("BUG-01")
        self.write("BUGS.md", "# Bugs\n- **BUG-01** — Observed duplicate output; reproduced locally.\n")
        self.assertEqual(problems(before, self.get("BUG-01")), [])

    def test_primary_flat_rows_require_exact_leading_id(self):
        before = self.get()
        self.write("DEVELOPMENT.md", "# Active\n- DEV-010 mentions DEV-01.\n"
                                    "| DEV-01-OTHER | Related DEV-01 |\n")
        self.assertIsNone(self.get()["entries"]["DEVELOPMENT.md"])
        self.assertTrue(problems(before, self.get()))
        self.write("DEVELOPMENT.md", "# Active\n| ID | Status |\n| --- | --- |\n"
                                    "| DEV-01 | Waiting on a verified result |\n")
        self.assertEqual(problems(before, self.get()), [])

    def test_indented_bullet_continuation_is_meaningful(self):
        self.write("DEVELOPMENT.md", "# Active\n- DEV-01 started\n\n  Progress: one finding.\n- DEV-02 different.\n")
        before = self.get()
        self.write("DEVELOPMENT.md", "# Active\n- DEV-01 started\n\n  Progress: two findings.\n- DEV-02 different.\n")
        self.assertEqual(problems(before, self.get()), [])

    def test_nested_keyed_records_do_not_change_parent(self):
        self.write("DEVELOPMENT.md", "# Active\n## DEV-01\nStatus: open\n- DEV-02 other\n"
                                    "  This is the other record.\n### DEV-03\nOther outcome.\n")
        before = self.get()
        self.write("DEVELOPMENT.md", "# Active\n## DEV-01\nStatus: open\n- DEV-02 other\n"
                                    "  Other record changed.\n### DEV-03\nAnother outcome.\n")
        self.assertEqual(self.get()["entries"], before["entries"])

    def test_duplicate_identical_record_and_reordering_are_ignored(self):
        self.write("DEVELOPMENT.md", "# Active\n- DEV-01 Progress: one.\n- DEV-01 Progress: two.\n")
        before = self.get()
        self.write("DEVELOPMENT.md", "# Active\n- DEV-01 Progress: two.\n- DEV-01 Progress: one.\n"
                                    "- DEV-01 Progress: one.\n")
        self.assertEqual(self.get()["entries"], before["entries"])

    def test_completed_status_requires_changed_completed_entry(self):
        before = self.get()
        self.write("DEVELOPMENT.md", "# Active\n## DEV-01\n**Status:** completed locally.\nOutcome: one change.\n")
        after = self.get()
        self.assertTrue(after["completed"])
        self.assertEqual(len(problems(before, after)), 1)
        self.assertIn("COMPLETED.md", problems(before, after)[0])
        self.write("COMPLETED.md", "# Completed\n- **2026-02-01** · [DEV-01 results](results.md) — checks passed.\n")
        self.assertEqual(problems(before, self.get()), [])

    def test_explicit_completion_for_table_or_bullet(self):
        before = self.get()
        self.write("DEVELOPMENT.md", "# Active\n| DEV-01 | Completed | Tests verified |\n")
        self.assertEqual(len(problems(before, self.get(), status="completed")), 1)
        self.write("COMPLETED.md", "# Completed\n| PR 7 | DEV-01, tests verified |\n")
        self.assertEqual(problems(before, self.get(), status="completed"), [])

    def test_completion_in_prose_pending_question_or_code_not_inferred(self):
        self.write("DEVELOPMENT.md", "# Active\n## DEV-01\nStatus: in progress, planned checks completed.\n"
                                    "Next: finish implementation.\n```md\nStatus: completed\n```\n")
        self.assertFalse(self.get()["completed"])
        self.write("DEVELOPMENT.md", "## DEV-01\nStatus: completed?\nNeed to verify.\n")
        self.assertFalse(self.get()["completed"])
        self.write("DEVELOPMENT.md", "## DEV-01\nStatus: closed.\n")
        self.assertTrue(self.get()["completed"])
        self.write("DEVELOPMENT.md", "## DEV-01\nStatus: closed.\n## DEV-01\nStatus: open.\n")
        self.assertFalse(self.get()["completed"])
        self.write("DEVELOPMENT.md", "- DEV-01 · **Status:** done.\n")
        self.assertTrue(self.get()["completed"])

    def test_explicit_complete_cannot_be_overridden_by_progress_and_pending_is_distinct(self):
        before = self.get()
        for status in ("complete pending approval", "completed? pending review", "completed (pending approval)",
                       "not complete", "complete the next check", "partially complete", "complete-ish"):
            with self.subTest(status=status):
                self.write("DEVELOPMENT.md", f"## DEV-01\nStatus: {status}.\n")
                self.assertFalse(self.get()["completed"])
        self.write("DEVELOPMENT.md", "## DEV-01\n**Status:** complete; deployment remains unverified.\n")
        after = self.get()
        self.assertTrue(after["completed"])
        self.assertIn("COMPLETED.md", problems(before, after, status="progress")[0])
        self.assertIn("COMPLETED.md", problems(before, after, status="blocked")[0])

    def test_completed_cross_references_and_other_grouped_outcomes_are_ignored(self):
        before = self.get()
        self.write("COMPLETED.md", "# Completed\n- DEV-02 finished, related DEV-01.\n"
                                  "| DEV-02 | Done | DEV-01 related |\n| PR #4 | DEV-02 outcome | DEV-01 evidence |\n")
        self.assertIsNone(self.get()["entries"]["COMPLETED.md"])
        self.write("COMPLETED.md", "# Completed\n| PR #4 | DEV-01 outcome; DEV-02 first | Evidence |\n")
        first = self.get()
        self.assertIsNotNone(first["entries"]["COMPLETED.md"])
        self.write("COMPLETED.md", "# Completed\n| PR #4 | DEV-01 outcome; DEV-02 different | Evidence |\n")
        self.assertEqual(self.get()["entries"]["COMPLETED.md"], first["entries"]["COMPLETED.md"])
        self.write("DEVELOPMENT.md", "## DEV-01\nStatus: done.\n")
        self.assertEqual(problems(before, self.get()), [])

    def test_completion_date_only_change_does_not_pass(self):
        self.write("COMPLETED.md", "# Completed\n## DEV-01\nCompleted: 2026-01-01\nOutcome: verified.\n")
        before = self.get()
        self.write("DEVELOPMENT.md", "## DEV-01\nStatus: completed.\n")
        self.write("COMPLETED.md", "# Finished\n## DEV-01 renamed\nCompleted: 2026-01-02\nOutcome: verified.\n")
        self.assertEqual(len(problems(before, self.get())), 1)

    def test_additional_document_requires_content_not_cosmetic_change(self):
        before = self.get()
        self.write("DEVELOPMENT.md", "## DEV-01\nProgress: completed first comparison.\n")
        self.write("INSIGHTS.md", "# New title\nUpdated: 2026-01-02\nLesson:   preserve evidence.\n")
        after = self.get()
        self.assertEqual(len(problems(before, after, required_documents=["INSIGHTS.md"])), 1)
        self.write("INSIGHTS.md", "# New title\nLesson: compare repeated independent controls.\n")
        self.assertEqual(problems(before, self.get(), required_documents=["INSIGHTS.md"]), [])

    def test_fenced_and_commented_fake_records_ignored(self):
        self.write("DEVELOPMENT.md", "# Active\n<!--\n## DEV-01\nStatus: completed\n-->\n"
                                    "```md\n## DEV-01\nStatus: done\n```\n")
        after = self.get()
        self.assertIsNone(after["entries"]["DEVELOPMENT.md"])
        self.assertFalse(after["completed"])

    def test_missing_non_utf8_and_deliberately_oversized_documents(self):
        Path(self.paths["BUGS.md"]).unlink()
        Path(self.paths["DEVELOPMENT.md"]).write_bytes(b"\xff\xfe")
        Path(self.paths["INSIGHTS.md"]).write_bytes(b"x" * (MAX_DOCUMENT_BYTES + 1))
        after = self.get()
        self.assertIsNone(after["entries"]["BUGS.md"])
        self.assertIsNone(after["entries"]["DEVELOPMENT.md"])
        self.assertIsNone(after["documents"]["INSIGHTS.md"])
        self.assertTrue(json.dumps(after))

    def test_checkpoint_inline_heading_and_unreviewed_ranges(self):
        self.write("DEVELOPMENT.md", "# Active\nIntegration review checkpoint: [Central ref, reviewed revision, date].\n")
        self.assertIsNone(reviewed_checkpoint(self.settings, self.scope))
        self.write("DEVELOPMENT.md", "Integration review checkpoint: origin/main 8fa9B123, 2026-01-01\n")
        self.assertEqual(reviewed_checkpoint(self.settings, self.scope), "8fa9b123")
        self.write("DEVELOPMENT.md", "## Integration review checkpoint\n"
                                    "- Unreviewed changes: aabbccdd.\n"
                                    "- Central `origin/main` reviewed through [`deafbeef1`](https://host/rev/deafbeef1), 2026-01-01.\n"
                                    "- Related ref: feedbeef.\n")
        self.assertEqual(reviewed_checkpoint(self.settings, self.scope), "deafbeef1")
        self.assertEqual(self.get()["checkpoint"], "deafbeef1")

    def test_repo_documents_mapped_to_selected_worktree_local_shared(self):
        self.paths["DEVELOPMENT.md"] = str(self.repo / "DEVELOPMENT.md")
        self.settings = self.load_profile()
        self.write("DEVELOPMENT.md", "## DEV-01\nProgress: main only.\n")
        (self.linked / "DEVELOPMENT.md").write_text("## DEV-01\nProgress: linked only.\n", encoding="utf-8")
        linked = Scope(self.linked, True)
        before = self.get(scope=linked)
        self.write("DEVELOPMENT.md", "## DEV-01\nProgress: main changed.\n")
        self.assertEqual(self.get(scope=linked)["entries"], before["entries"])
        self.assertNotEqual(self.get()["entries"], before["entries"])
        self.write("BUGS.md", "## BUG-01\nProgress: shared change.\n")
        self.assertEqual(self.get("BUG-01", linked)["entries"], self.get("BUG-01")["entries"])

    def test_mapped_symlink_outside_profile_is_unavailable(self):
        self.paths["DEVELOPMENT.md"] = str(self.repo / "DEVELOPMENT.md")
        self.settings = self.load_profile()
        secret = self.knowledge.parent / "unrelated.md"
        secret.write_text("## DEV-01\nPrivate unrelated.\n", encoding="utf-8")
        (self.linked / "DEVELOPMENT.md").symlink_to(secret)
        result = self.get(scope=Scope(self.linked, True))
        self.assertIsNone(result["documents"]["DEVELOPMENT.md"])

    def test_private_alias_resolves_to_configured_knowledge(self):
        canonical = self.knowledge / "DEVELOPMENT.md"
        alias = self.knowledge / "alias.md"
        alias.symlink_to(canonical)
        self.paths["DEVELOPMENT.md"] = str(alias)
        self.settings = self.load_profile()
        self.assertEqual(self.settings.document_paths["DEVELOPMENT.md"], canonical)
        self.assertIsNotNone(self.get()["entries"]["DEVELOPMENT.md"])

    def test_custom_id_pattern_and_no_raw_content_in_snapshot(self):
        self.config["task_id_pattern"] = r"issue/[0-9]+"
        self.settings = self.load_profile()
        self.write("DEVELOPMENT.md", "## issue/12\nProgress: hidden unique narrative.\n"
                                    "## issue/123\nUnrelated.\n")
        before = self.get("issue/12")
        self.assertNotIn("hidden unique narrative", json.dumps(before))
        self.write("DEVELOPMENT.md", "## issue/12\nProgress: hidden unique narrative.\n"
                                    "## issue/123\nChanged other task.\n")
        self.assertEqual(self.get("issue/12")["entries"], before["entries"])


if __name__ == "__main__":
    unittest.main()
