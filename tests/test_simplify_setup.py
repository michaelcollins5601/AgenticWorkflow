"""Safe installation and storage-policy coverage for Simplify."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agentic_workflow.install import CENTRAL, InstallError, discover, init_project
from agentic_workflow.profile import Profile
from agentic_workflow.simplify_setup import enable_simplify


class SimplifySetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="simplify-setup-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "repository"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "README.md").write_text("# Example\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git("-c", "user.name=Example", "-c", "user.email=test@example.invalid", "commit", "-qm", "Initial")
        environment = patch.dict(os.environ, {"AGENTIC_WORKFLOW_HOME": str(self.root / "registry")})
        environment.start()
        self.addCleanup(environment.stop)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.repo), *args], text=True,
                              capture_output=True, check=True).stdout.strip()

    def initialize(self, storage="mixed", shared=None, providers=()):
        project = discover(self.repo)
        if shared is None:
            shared = {"MISSION.md", "specs"} if storage == "mixed" else set()
        if storage == "git":
            from agentic_workflow.install import DOCUMENTS
            shared = {*DOCUMENTS, "specs"}
        init_project(project, storage=storage, shared=shared, providers=providers,
                     display_name="Example", pr_base="main", protected=["main"], git_hooks=False)
        return project

    def legacy(self, project):
        data = json.loads(project.profile.read_text())
        ledger = Path(data["document_paths"].pop("CLEANUP.md"))
        (self.repo / "agentic-workflow/CLEANUP.md").unlink(missing_ok=True)
        ledger.unlink(missing_ok=True)
        data.pop("simplify", None)
        project.profile.write_text(json.dumps(data, indent=2))
        return ledger

    def test_new_profiles_respect_storage_and_discover_skill(self):
        project = self.initialize(storage="local", providers=("codex", "claude"))
        profile = Profile.load(project.profile)
        self.assertEqual(profile.document_paths["CLEANUP.md"], profile.root / "CLEANUP.md")
        self.assertEqual(profile.simplify["mode"], "off")
        self.assertEqual((self.repo / "agentic-workflow/CLEANUP.md").resolve(), profile.root / "CLEANUP.md")
        for path in ("agentic-workflow/simplify", ".agents/skills/simplify", ".claude/skills/simplify"):
            self.assertEqual((self.repo / path).resolve(), CENTRAL / "skills/simplify")
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")

    def test_existing_mixed_enable_is_private_repeatable_and_dry_run_is_quiet(self):
        project = self.initialize(providers=("codex",))
        ledger = self.legacy(project)
        linked = self.root / "linked"
        self.git("worktree", "add", "-qb", "task", str(linked))
        project = discover(linked)
        before = project.profile.read_bytes()
        status_before = self.git("status", "--porcelain")
        self.assertEqual(enable_simplify(project, project.profile, "warn", dry_run=True)["cleanup"], str(ledger))
        self.assertEqual(project.profile.read_bytes(), before)
        self.assertFalse(ledger.exists())
        self.assertEqual(self.git("status", "--porcelain"), status_before)
        result = enable_simplify(project, project.profile, "warn")
        self.assertEqual(result["mode"], "warn")
        self.assertTrue(ledger.is_file())
        for worktree in (self.repo, linked):
            link = worktree / "agentic-workflow/CLEANUP.md"
            self.assertEqual(link.resolve(), ledger)
            self.git("check-ignore", "-q", str(link), cwd=worktree)
        ledger.write_text("# Existing candidate decisions\n", encoding="utf-8")
        data = json.loads(project.profile.read_text())
        data["simplify"]["protected_paths"] = ["reports"]
        data["knowledge_check"] = "warn"
        project.profile.write_text(json.dumps(data, indent=2))
        enabled = enable_simplify(project, project.profile, "auto")
        self.assertEqual(enabled["cleanup"], str(ledger))
        self.assertEqual(ledger.read_text(), "# Existing candidate decisions\n")
        profile = Profile.load(project.profile)
        self.assertEqual(profile.knowledge_check, "warn")
        self.assertEqual(profile.simplify["protected_paths"], ["reports"])
        self.assertEqual(profile.simplify["mode"], "auto")
        saved = project.profile.read_bytes()
        self.assertEqual(enable_simplify(project, project.profile, "auto")["actions"], [])
        self.assertEqual(project.profile.read_bytes(), saved)
        self.assertEqual(enable_simplify(project, project.profile, "off")["mode"], "off")
        self.assertEqual(ledger.read_text(), "# Existing candidate decisions\n")

    def test_new_git_profile_adopts_existing_register_with_correct_ide_route(self):
        own = self.repo / "CLEANUP.md"
        own.write_text("# Existing unique register\n", encoding="utf-8")
        project = self.initialize(storage="git")
        profile = Profile.load(project.profile)
        self.assertEqual(profile.document_paths["CLEANUP.md"], own)
        self.assertEqual(own.read_text(), "# Existing unique register\n")
        self.assertFalse((self.repo / "agentic-workflow/CLEANUP.md").exists())
        self.assertIn("[Cleanup register](CLEANUP.md)", (self.repo / "AGENTS.md").read_text())

    def test_new_local_profile_conflicting_canonical_requires_reconciliation(self):
        own = self.repo / "CLEANUP.md"
        own.write_text("# Existing unique register\n", encoding="utf-8")
        project = discover(self.repo)
        with self.assertRaises(InstallError):
            self.initialize(storage="local")
        self.assertFalse(project.profile.exists())
        self.assertEqual(own.read_text(), "# Existing unique register\n")

    def test_existing_git_profile_adopts_existing_document_without_overwriting(self):
        project = self.initialize(storage="git")
        self.legacy(project)
        own = self.repo / "CLEANUP.md"
        own.write_text("# User-maintained cleanup\n", encoding="utf-8")
        result = enable_simplify(project, project.profile, "warn")
        self.assertEqual(result["cleanup"], str(own))
        self.assertEqual(own.read_text(), "# User-maintained cleanup\n")
        self.assertEqual(Profile.load(project.profile).document_paths["CLEANUP.md"], own)
        self.assertFalse((self.repo / "agentic-workflow/CLEANUP.md").exists())
        self.assertIn("?? CLEANUP.md", self.git("status", "--porcelain", "--untracked-files=all"))

    def test_legacy_off_does_not_create_ledger(self):
        project = self.initialize(storage="local")
        ledger = self.legacy(project)
        self.assertEqual(enable_simplify(project, project.profile, "off")["mode"], "off")
        self.assertFalse(ledger.exists())
        self.assertNotIn("CLEANUP.md", Profile.load(project.profile).document_paths)

    def test_existing_local_conflict_and_symlink_parent_are_preserved(self):
        project = self.initialize(storage="local")
        ledger = self.legacy(project)
        existing = self.repo / "CLEANUP.md"
        existing.write_text("# Unique content\n", encoding="utf-8")
        before = project.profile.read_bytes()
        with self.assertRaises(InstallError):
            enable_simplify(project, project.profile, "warn")
        self.assertEqual(existing.read_text(), "# Unique content\n")
        self.assertEqual(project.profile.read_bytes(), before)
        self.assertFalse(ledger.exists())

    def test_existing_view_symlink_is_not_replaced(self):
        project = self.initialize(storage="local")
        ledger = self.legacy(project)
        outside = self.root / "outside"
        outside.mkdir()
        view = self.repo / "agentic-workflow"
        view.rename(self.repo / "agentic-workflow.saved")
        view.symlink_to(outside, target_is_directory=True)
        result = enable_simplify(project, project.profile, "warn")
        self.assertTrue(view.is_symlink())
        self.assertEqual(view.resolve(), outside)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue(ledger.is_file())
        self.assertTrue(any("Preserved user-owned IDE view" in message for message in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
