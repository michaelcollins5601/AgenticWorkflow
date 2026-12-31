"""Exercise verified cleanup, rollback, checkpoint, and compact local evidence."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from agentic_workflow.profile import Profile
from agentic_workflow.simplify_scan import scan
from agentic_workflow.simplify_apply import apply_safe, checkpoint, update_register


SOURCE = b"def answer():\n    _unused = 42\n    return 1\n"
CLEANED = b"def answer():\n    return 1\n"


class SimplifyApplyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.repo = self.base / "code"
        self.repo.mkdir()
        self.knowledge = self.base / "knowledge"
        self.knowledge.mkdir()
        self.register = self.knowledge / "CLEANUP.md"
        self.register.write_text("# Cleanup register\n\nKeep user notes.\n", encoding="utf-8")
        self.git("init", "-qb", "cleanup-task")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        (self.repo / "src").mkdir()
        self.source = self.repo / "src" / "app.py"
        self.source.write_bytes(SOURCE)
        (self.repo / "docs").mkdir()
        self.keeper = self.repo / "docs" / "guide.md"
        self.copy = self.repo / "docs" / "guide-copy.md"
        self.keeper.write_text("# Useful example\n\nThe original paragraph.\n", encoding="utf-8")
        self.copy.write_bytes(self.keeper.read_bytes())
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.profile_path = self.base / "profile.json"
        self.data = {
            "schema_version": 1, "project_id": "simplify-apply-fixture", "display_name": "Fixture",
            "repository": str(self.repo), "knowledge_root": str(self.knowledge),
            "state_dir": str(self.base / "state"), "storage": "local",
            "document_paths": {"CLEANUP.md": str(self.register)}, "spec_roots": [],
            "protected_branches": ["main"], "pr_base": "main",
            "modes": {"git": "warn"}, "simplify": {"mode": "auto"},
        }

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True, stderr=subprocess.DEVNULL)

    def profile(self):
        self.profile_path.write_text(json.dumps(self.data), encoding="utf-8")
        return Profile.load(self.profile_path)

    def safe_source(self, profile, *, deep=False, eligible_dirty=None):
        candidates = scan(profile, self.repo, deep=deep, paths=None if deep else {"src/app.py"}, eligible_dirty=eligible_dirty)
        return next(item for item in candidates if item.kind == "python-local-unused" and item.risk == "safe")

    def test_safe_task_edit_and_register_idempotence(self):
        profile = self.profile()
        candidate = self.safe_source(profile)
        result = apply_safe(profile, self.repo, [candidate], deep=False, paths={candidate.path})
        self.assertEqual(result[0]["status"], "applied", result)
        self.assertEqual(self.source.read_bytes(), CLEANED)
        self.assertNotIn("src/app.py", self.git("diff", "--cached", "--name-only"))
        update_register(profile, self.repo, [candidate], result)
        recorded = self.register.read_bytes()
        self.assertIn(b"Keep user notes", recorded)
        self.assertIn(candidate.id.encode(), recorded)
        self.assertEqual(recorded.count(candidate.id.encode()), 1)
        update_register(profile, self.repo, [candidate], result)
        self.assertEqual(self.register.read_bytes(), recorded)
        self.assertEqual(apply_safe(profile, self.repo, [candidate], deep=False, paths={candidate.path})[0]["status"], "skipped")

    def test_reject_forged_patch_and_protected_branch(self):
        profile = self.profile()
        candidate = self.safe_source(profile)
        forged = replace(candidate, replacement=b"answer = 900\n")
        result = apply_safe(profile, self.repo, [forged], deep=False, paths={candidate.path})
        self.assertEqual(result[0]["status"], "skipped")
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.git("switch", "-qc", "main")
        result = apply_safe(profile, self.repo, [candidate], deep=False, paths={candidate.path})
        self.assertEqual(result[0]["status"], "review")
        self.assertEqual(self.source.read_bytes(), SOURCE)

    def test_staged_source_is_never_changed(self):
        profile = self.profile()
        local = SOURCE + b"\n# Existing task change.\n"
        self.source.write_bytes(local)
        candidate = self.safe_source(profile, eligible_dirty={"src/app.py"})
        self.git("add", "src/app.py")
        result = apply_safe(profile, self.repo, [candidate], deep=False, paths={candidate.path}, eligible_dirty={candidate.path})
        self.assertNotEqual(result[0]["status"], "applied")
        self.assertEqual(self.source.read_bytes(), local)
        self.assertEqual(self.git("show", ":src/app.py").encode(), local)

    def test_stale_duplicate_link_and_successful_exact_copy_removal(self):
        profile = self.profile()
        candidates = scan(profile, self.repo, deep=True)
        candidate = next(item for item in candidates if item.kind == "document-duplicate" and item.risk == "safe")
        reference = self.repo / "docs" / "index.md"
        reference.write_text("[Copy](guide-copy.md)\n", encoding="utf-8")
        self.git("add", "docs/index.md")
        self.git("commit", "-qm", "add reference")
        result = apply_safe(profile, self.repo, [candidate], deep=True)
        self.assertEqual(result[0]["status"], "skipped")
        self.assertTrue(self.copy.is_file())
        reference.unlink()
        self.git("add", "docs/index.md")
        self.git("commit", "-qm", "remove reference")
        candidate = next(item for item in scan(profile, self.repo, deep=True) if item.kind == "document-duplicate" and item.risk == "safe")
        result = apply_safe(profile, self.repo, [candidate], deep=True)
        self.assertEqual(result[0]["status"], "applied", result)
        self.assertFalse(self.copy.exists())
        self.assertEqual(self.keeper.read_text(), "# Useful example\n\nThe original paragraph.\n")

    def test_exact_regeneration_requires_byte_identical_output(self):
        artifact = self.repo / "cache.tmp"
        artifact.write_text("generated", encoding="utf-8")
        self.data["simplify"]["regenerable_files"] = {
            "cache.tmp": [sys.executable, "-c", "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('wrong')", "{output}"]
        }
        profile = self.profile()
        candidate = next(item for item in scan(profile, self.repo, deep=True) if item.kind == "regenerable")
        result = apply_safe(profile, self.repo, [candidate], deep=True)
        self.assertEqual(result[0]["status"], "skipped")
        self.assertEqual(artifact.read_text(), "generated")
        self.data["simplify"]["regenerable_files"]["cache.tmp"][2] = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('generated')"
        profile = self.profile()
        candidate = next(item for item in scan(profile, self.repo, deep=True) if item.kind == "regenerable")
        result = apply_safe(profile, self.repo, [candidate], deep=True)
        self.assertEqual(result[0]["status"], "applied", result)
        self.assertFalse(artifact.exists())

    def test_failed_validation_rolls_back_own_patch_only(self):
        other = self.repo / "other.txt"
        other.write_text("Unrelated work.\n", encoding="utf-8")
        self.data["simplify"]["validation_commands"] = [
            [sys.executable, "-c", "from pathlib import Path; assert '_unused' in Path('src/app.py').read_text()"]]
        profile = self.profile()
        candidate = self.safe_source(profile, deep=True)
        result = apply_safe(profile, self.repo, [candidate], deep=True)
        self.assertEqual(result[0]["status"], "rolled-back", result)
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertEqual(other.read_text(), "Unrelated work.\n")

    def test_concurrent_edit_after_cleanup_is_not_overwritten(self):
        self.data["simplify"]["validation_commands"] = [[sys.executable, "-c",
            "from pathlib import Path; p=Path('src/app.py'); s=p.read_text(); "
            "_ = p.write_text(s+'# later external edit\\n') if '_unused' not in s else None; "
            "raise SystemExit(0 if '_unused' in s else 1)"]]
        profile = self.profile()
        candidate = self.safe_source(profile, deep=True)
        result = apply_safe(profile, self.repo, [candidate], deep=True)
        self.assertEqual(result[0]["status"], "failed", result)
        self.assertEqual(self.source.read_bytes(), CLEANED + b"# later external edit\n")

    def test_checkpoint_is_empty_local_and_register_retains_hash(self):
        profile = self.profile()
        candidate = self.safe_source(profile, deep=True)
        update_register(profile, self.repo, [candidate], [])
        parent = self.git("rev-parse", "HEAD").strip()
        tree = self.git("rev-parse", "HEAD^{tree}").strip()
        committed = checkpoint(profile, self.repo, "Actual documented approval", [candidate.id])
        self.assertNotEqual(committed, parent)
        self.assertEqual(self.git("rev-parse", "HEAD^").strip(), parent)
        self.assertEqual(self.git("rev-parse", "HEAD^{tree}").strip(), tree)
        self.assertNotIn("Actual documented approval", self.git("log", "-1", "--format=%B"))
        self.assertIn(committed, self.register.read_text())
        update_register(profile, self.repo, [candidate], [{"id": candidate.id, "status": "applied", "detail": "Verified", "checks": []}])
        self.assertIn(committed, self.register.read_text())

    def test_checkpoint_rejects_staged_and_unknown_candidate_before_commit(self):
        profile = self.profile()
        revision = self.git("rev-parse", "HEAD").strip()
        with self.assertRaises(ValueError):
            checkpoint(profile, self.repo, "Approval", ["CLN-unknown"])
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), revision)
        self.source.write_bytes(SOURCE + b"# user change\n")
        self.git("add", "src/app.py")
        with self.assertRaises(ValueError):
            checkpoint(profile, self.repo, "Approval")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), revision)
        self.assertIn("src/app.py", self.git("diff", "--cached", "--name-only"))

    def test_checkpoint_allows_only_unstaged_registered_git_ledger(self):
        ledger = self.repo / "CLEANUP.md"
        ledger.write_bytes(self.register.read_bytes())
        self.git("add", "CLEANUP.md")
        self.git("commit", "-qm", "register")
        self.data["document_paths"]["CLEANUP.md"] = str(ledger)
        profile = self.profile()
        candidate = self.safe_source(profile)
        update_register(profile, self.repo, [candidate], [])
        self.assertIn(" M CLEANUP.md", self.git("status", "--short"))
        commit = checkpoint(profile, self.repo, "Approval", [candidate.id])
        self.assertIn(commit, ledger.read_text())
        self.assertIn(" M CLEANUP.md", self.git("status", "--short"))
        self.assertFalse(self.git("diff", "HEAD^", "HEAD", "--name-only").strip())


if __name__ == "__main__":
    unittest.main()
