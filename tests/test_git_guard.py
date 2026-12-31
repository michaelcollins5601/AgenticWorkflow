"""Staging and actual Git-hook tests with disposable repositories and profiles."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agentic_workflow.git_guard import pre_commit, pre_push
from agentic_workflow.profile import Profile


GIT_GUARD = Path(__file__).resolve().parents[1] / "agentic_workflow" / "git_guard.py"


class GitGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.repo = self.base / "checkout"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.knowledge = self.base / "knowledge"
        self.knowledge.mkdir()
        self.profile_path = self.base / "profile.json"
        self.config = {"schema_version": 1, "project_id": "git-fixture", "display_name": "Git fixture",
                       "repository": str(self.repo), "knowledge_root": str(self.knowledge),
                       "state_dir": str(self.base / "state"), "document_paths": {"AGENTS.md": str(self.knowledge / "AGENTS.md"),
                           "BUGS.md": str(self.knowledge / "BUGS.md")},
                       "spec_roots": [str(self.knowledge)], "protected_branches": ["release", "stable", "refs/heads/trunk"],
                       "pr_base": "release", "private_directories": ["private-research", "local-workflow", "records/private"],
                       "raw_advisory_suffixes": [".rawfixture"], "modes": {"git": "enforce"}}
        self.set_profile()

    def set_profile(self, **changes):
        self.config.update(changes)
        self.profile_path.write_text(json.dumps(self.config), encoding="utf-8")
        self.profile = Profile.load(self.profile_path)

    def stage(self, name, text="synthetic fixture", *, repo=None):
        repo = repo or self.repo
        file = repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "--", name], check=True)

    def test_source_and_public_data_are_permitted(self):
        self.stage("src/example.py", "print('test')\n")
        self.stage("docs/plan.md", "# plan\n")
        self.stage("data/public.xlsx")
        self.stage(".env.example", "TOKEN=example")
        self.assertEqual(pre_commit(self.repo, self.profile), ([], []))

    def test_known_private_directory_blocks_without_disclosing_path(self):
        self.stage("nested/private-research/fixture.txt")
        violations, advisories = pre_commit(self.repo, self.profile)
        self.assertTrue(violations)
        self.assertFalse(advisories)
        self.assertNotIn("fixture.txt", str(violations))

    def test_private_directory_path_prefix_is_project_relative(self):
        self.stage("other/records/private/allowed.txt")
        self.assertEqual(pre_commit(self.repo, self.profile), ([], []))
        self.stage("records/private/blocked.txt")
        self.assertTrue(pre_commit(self.repo, self.profile)[0])

    def test_unstaged_private_file_is_ignored(self):
        (self.repo / ".env.local").write_text("fake", encoding="utf-8")
        self.stage("src/example.py")
        self.assertEqual(pre_commit(self.repo, self.profile), ([], []))

    def test_private_key_and_public_certificate_differ(self):
        self.stage("public.pem", "-----BEGIN CERTIFICATE-----\n")
        self.assertEqual(pre_commit(self.repo, self.profile), ([], []))
        self.stage("key.pem", "-----BEGIN PRIVATE KEY-----\nsynthetic\n")
        self.assertTrue(pre_commit(self.repo, self.profile)[0])

    def test_configured_raw_format_requires_provenance_review(self):
        self.stage("tests/synthetic.RAWFIXTURE")
        violations, advisories = pre_commit(self.repo, self.profile)
        self.assertFalse(violations)
        self.assertTrue(advisories)

    def test_local_configuration_is_protected(self):
        self.stage(".codex/hooks.json", str(self.profile_path))
        self.assertTrue(pre_commit(self.repo, self.profile)[0])

    def test_json_escaped_local_path_is_protected(self):
        unicode_path = self.base / "configuration café.json"
        self.config["state_dir"] = str(unicode_path)
        self.set_profile()
        self.stage(".codex/hooks.json", json.dumps({"path": str(unicode_path)}, ensure_ascii=True))
        self.assertTrue(pre_commit(self.repo, self.profile)[0])

    def test_local_knowledge_link_is_protected(self):
        (self.repo / "BUGS.md").symlink_to(self.knowledge / "BUGS.md")
        subprocess.run(["git", "-C", str(self.repo), "add", "--", "BUGS.md"], check=True)
        self.assertTrue(pre_commit(self.repo, self.profile)[0])

    def test_relative_external_link_protected_but_portable_link_allowed(self):
        self.stage("docs/portable.md", "# Portable instructions\n")
        (self.repo / "AGENTS.md").symlink_to("docs/portable.md")
        subprocess.run(["git", "-C", str(self.repo), "add", "--", "AGENTS.md"], check=True)
        self.assertEqual(pre_commit(self.repo, self.profile), ([], []))
        (self.repo / "AGENTS.md").unlink()
        (self.repo / "AGENTS.md").symlink_to(os.path.relpath(self.knowledge / "AGENTS.md", self.repo))
        subprocess.run(["git", "-C", str(self.repo), "add", "--", "AGENTS.md"], check=True)
        self.assertTrue(pre_commit(self.repo, self.profile)[0])

    def test_local_portable_agents_entrypoint_is_protected_only_if_specific(self):
        self.stage("AGENTS.md", "# Portable instructions\n")
        self.assertEqual(pre_commit(self.repo, self.profile), ([], []))
        self.stage("AGENTS.md", f"Local policy at {self.knowledge}/AGENTS.md")
        self.assertTrue(pre_commit(self.repo, self.profile)[0])

    def test_local_workflow_folder_is_protected(self):
        folder = self.repo / "local-workflow"
        folder.mkdir()
        (folder / "BUGS.md").symlink_to(self.knowledge / "BUGS.md")
        subprocess.run(["git", "-C", str(self.repo), "add", "--", "local-workflow/BUGS.md"], check=True)
        self.assertTrue(pre_commit(self.repo, self.profile)[0])

    def test_protected_remote_branches(self):
        lines = ["refs/heads/task sha refs/heads/release remote\n", "refs/heads/task sha refs/heads/stable remote\n",
                 "(delete) 000 refs/heads/trunk remote\n"]
        self.assertEqual(len(pre_push(lines, self.profile)[0]), 3)
        self.assertIn("task PR to release", pre_push(lines, self.profile)[0][0])

    def test_task_branch_push_and_cleanup_are_permitted(self):
        lines = ["refs/heads/task sha refs/heads/task remote\n", "(delete) 000 refs/heads/done remote\n"]
        self.assertEqual(pre_push(lines, self.profile), ([], []))

    def test_second_profile_has_separate_branch_and_private_rules(self):
        self.stage("private-research/fixture.txt")
        self.assertTrue(pre_commit(self.repo, self.profile)[0])
        original = self.profile
        self.set_profile(private_directories=["other-private"], protected_branches=["development"], pr_base="development",
                         private_names=["local-secret.txt"], raw_advisory_suffixes=[".different"])
        self.assertEqual(pre_commit(self.repo, self.profile), ([], []))
        self.stage("local-secret.txt")
        self.assertTrue(pre_commit(self.repo, self.profile)[0])
        release_push = ["refs/heads/task sha refs/heads/release remote\n"]
        self.assertTrue(pre_push(release_push, original)[0])
        self.assertFalse(pre_push(release_push, self.profile)[0])
        development_push = ["refs/heads/task sha refs/heads/development remote\n"]
        self.assertIn("task PR to development", pre_push(development_push, self.profile)[0][0])

    def test_real_git_hook_pilot_in_isolated_repository_and_linked_worktree(self):
        hooks = self.repo / ".git" / "workflow-test-hooks"
        hooks.mkdir()
        self.set_profile(modes={"git": "warn"})
        for name in ("pre-commit", "pre-push"):
            command = [sys.executable, str(GIT_GUARD), "--profile", str(self.profile_path), name]
            hook = hooks / name
            hook.write_text("#!/bin/sh\nexec " + shlex.join(command) + "\n", encoding="utf-8")
            hook.chmod(0o700)

        def run(*args, repo=None):
            return subprocess.run(["git", "-C", str(repo or self.repo), *args], capture_output=True, text=True)

        for key, value in (("core.hooksPath", str(hooks)), ("user.name", "Workflow fixture"),
                           ("user.email", "test@example.invalid")):
            self.assertEqual(run("config", key, value).returncode, 0)
        self.stage(".env.local", "FAKE=fixture")
        warned = run("commit", "-m", "warning fixture")
        self.assertEqual(warned.returncode, 0, warned.stderr)
        self.assertIn("Workflow SDD warn", warned.stderr)
        self.set_profile(modes={"git": "enforce"})
        self.stage(".env.local", "FAKE=second-fixture")
        blocked = run("commit", "-m", "blocked fixture")
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("Workflow SDD enforce", blocked.stderr)
        self.assertEqual(run("restore", "--staged", ".env.local").returncode, 0)
        self.stage("src/healthy.py", "print('synthetic')\n")
        self.assertEqual(run("commit", "-m", "allowed source fixture").returncode, 0)
        linked = self.base / "linked worktree"
        self.assertEqual(run("worktree", "add", "-qb", "linked", str(linked)).returncode, 0)
        self.stage("private-research/fixture.txt", repo=linked)
        linked_block = run("commit", "-m", "linked private fixture", repo=linked)
        self.assertNotEqual(linked_block.returncode, 0)
        self.assertIn("Workflow SDD enforce", linked_block.stderr)
        remote = self.repo / ".git" / "fixture-remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
        rejected = run("push", str(remote), "HEAD:refs/heads/release")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("protected branch", rejected.stderr)
        self.assertEqual(run("push", str(remote), "HEAD:refs/heads/task").returncode, 0)

    def test_unrelated_repo_and_invalid_profile(self):
        other = self.base / "other checkout"
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        self.stage(".env.local", repo=other)
        command = [sys.executable, str(GIT_GUARD), "--profile", str(self.profile_path), "pre-commit"]
        result = subprocess.run(command, cwd=other, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.profile_path.unlink()
        result = subprocess.run(command, cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid profile", result.stderr)


if __name__ == "__main__":
    unittest.main()
