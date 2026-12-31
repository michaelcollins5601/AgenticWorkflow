import contextlib
import io
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agentic_workflow import cli
from agentic_workflow.identity import project_identity, registered_profile
from agentic_workflow.install import CENTRAL, DOCUMENTS, LEGACY_EVENT_MATCHER, EVENT_MATCHER
from agentic_workflow.profile import Profile


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="workflow-install-test-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name).resolve()
        self.repo = self.directory / "example repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "README.md").write_text("# Example\n")
        self.git("add", "README.md")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Initial")
        self.registry = self.directory / "registry"
        self.environment = patch.dict(os.environ, {
            "AGENTIC_WORKFLOW_HOME": str(self.registry),
            "CODEX_HOME": str(self.directory / "codex home"),
            "CLAUDE_CONFIG_DIR": str(self.directory / "claude home"),
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.repo), *args], text=True,
                              capture_output=True, check=True).stdout.strip()

    def invoke(self, *args, exit_code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = cli.main(list(args))
        self.assertEqual(result, exit_code, out.getvalue() + err.getvalue())
        return out.getvalue(), err.getvalue()

    @property
    def profile(self):
        return registered_profile(project_identity(self.repo))

    def install(self, *args):
        return self.invoke("init", str(self.repo), "--storage", "local", "--providers", "codex,claude", *args)

    def test_dry_run_no_mutation(self):
        before = self.git("status", "--porcelain")
        config_before = (self.repo / ".git/config").read_bytes()
        output, _ = self.install("--dry-run")
        self.assertIn("Dry run", output)
        self.assertFalse(self.registry.exists())
        self.assertFalse((self.repo / "AGENTS.md").exists())
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertEqual((self.repo / ".git/config").read_bytes(), config_before)

    def test_local_install_clean_idempotent_and_doctor(self):
        self.install()
        profile = Profile.load(self.profile)
        self.assertEqual(profile.storage, "local")
        self.assertEqual(set(profile.document_paths), set(DOCUMENTS))
        self.assertEqual(dict(profile.modes), {"codex": "warn", "claude": "warn", "git": "warn"})
        for name, canonical in profile.document_paths.items():
            self.assertTrue(canonical.is_file())
            self.assertEqual((self.repo / "agentic-workflow" / name).resolve(), canonical)
        root_policy = (self.repo / "AGENTS.md").read_text()
        for target in re.findall(r"\]\(([^)]+)\)", root_policy):
            self.assertTrue((self.repo / target).exists(), target)
        self.assertNotIn(str(self.profile), root_policy)
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")
        before = self.profile.read_bytes()
        config_before = (self.repo / ".codex/hooks.json").read_bytes()
        user_document = profile.document_paths["MISSION.md"]
        user_document.write_text("# Real mission\n")
        self.install()
        self.assertEqual(self.profile.read_bytes(), before)
        self.assertEqual((self.repo / ".codex/hooks.json").read_bytes(), config_before)
        self.assertEqual(user_document.read_text(), "# Real mission\n")
        self.invoke("doctor", str(self.repo))
        prompt, _ = self.invoke("onboard", str(self.repo), "--provider", "codex")
        self.assertIn(str(self.profile), prompt)
        self.assertIn("without changing code", prompt)

    def test_git_storage_docs_are_shareable_profile_is_private(self):
        self.invoke("init", str(self.repo), "--storage", "git", "--providers", "none", "--no-install-git-hooks")
        profile = Profile.load(self.profile)
        self.assertEqual(profile.root, self.repo / "agentic-workflow")
        self.assertFalse(profile.state_dir.is_relative_to(self.repo))
        for name in DOCUMENTS:
            path = self.repo / "agentic-workflow" / name
            self.assertTrue(path.is_file())
            self.assertFalse(path.is_symlink())
        status = self.git("status", "--porcelain", "--untracked-files=all")
        self.assertIn("?? agentic-workflow/MISSION.md", status)
        self.assertNotIn("?? AGENTS.md", status)
        self.assertNotIn("agentic-workflow/skill", status)

    def test_mixed_storage_mirrors_cross_document_links(self):
        self.invoke("init", str(self.repo), "--storage", "mixed", "--shared-docs", "MISSION,ROADMAP,specs",
                    "--providers", "none", "--no-install-git-hooks")
        profile = Profile.load(self.profile)
        self.assertEqual(profile.document_paths["MISSION.md"], self.repo / "agentic-workflow/MISSION.md")
        self.assertEqual((profile.root / "MISSION.md").resolve(), profile.document_paths["MISSION.md"])
        self.assertEqual((self.repo / "agentic-workflow/BUGS.md").resolve(), profile.document_paths["BUGS.md"])
        self.assertEqual((profile.root / "specs").resolve(), profile.spec_roots[0])
        self.invoke("doctor", str(self.repo))

    def test_linked_worktree_uses_same_profile_and_local_hook_link(self):
        linked = self.directory / "linked repo"
        self.git("worktree", "add", "-qb", "task", str(linked))
        self.invoke("init", str(linked), "--storage", "local", "--providers", "codex", "--no-install-git-hooks")
        self.assertEqual(registered_profile(project_identity(linked)), self.profile)
        self.assertEqual((linked / ".codex/hooks.json").resolve(), self.repo / ".codex/hooks.json")
        self.assertEqual(self.git("status", "--porcelain", cwd=linked), "")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.invoke("doctor", str(linked))

    def test_preserves_existing_settings_instructions_and_git_hooks(self):
        instructions = self.repo / "AGENTS.md"
        instructions.write_text("# Existing user policy\n")
        self.git("add", "AGENTS.md")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Policy")
        settings = self.repo / ".claude/settings.local.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"permissions": {"allow": ["Read"]}, "hooks": {"SessionStart": []}}))
        current = settings.read_bytes()
        custom = self.repo / "custom-hooks"
        custom.mkdir()
        self.git("config", "--local", "core.hooksPath", str(custom))
        self.install()
        self.assertEqual(instructions.read_text(), "# Existing user policy\n")
        self.assertEqual(settings.read_bytes(), current)
        self.assertEqual(self.git("config", "--get", "core.hooksPath"), str(custom))
        self.install("--merge-hooks", "--managed-instructions")
        data = json.loads(settings.read_text())
        self.assertEqual(data["permissions"], {"allow": ["Read"]})
        self.assertTrue(data["hooks"]["SessionStart"])
        self.assertTrue(instructions.read_text().startswith("# Existing user policy\n"))
        self.assertEqual(instructions.read_text().count("agentic-workflow:begin"), 1)
        self.assertNotIn(str(self.profile), instructions.read_text())
        self.install("--merge-hooks", "--managed-instructions")
        self.assertEqual(len(json.loads(settings.read_text())["hooks"]["SessionStart"]), 1)

    def test_existing_standard_hook_is_not_disabled(self):
        old = self.repo / ".git/hooks/commit-msg"
        old.write_text("#!/bin/sh\nexit 0\n")
        old.chmod(0o755)
        output, _ = self.install()
        self.assertIn("Kept existing Git hooks", output)
        self.assertTrue(old.exists())
        result = subprocess.run(["git", "-C", str(self.repo), "config", "--get", "core.hooksPath"], capture_output=True)
        self.assertNotEqual(result.returncode, 0)

    def test_discovery_opt_in_preserves_unrelated_settings_and_removes_only_own(self):
        directory = Path(os.environ["CODEX_HOME"])
        directory.mkdir()
        settings = directory / "hooks.json"
        previous = {"description": "Example", "hooks": {"SessionStart": [
            {"matcher": "startup", "hooks": [{"type": "command", "command": "echo existing"}]}
        ], "Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}]}}
        settings.write_text(json.dumps(previous))
        self.invoke("discovery", "enable", exit_code=2)
        self.invoke("discovery", "status")
        self.assertFalse(self.registry.exists())
        self.invoke("discovery", "enable", "--provider", "codex")
        self.invoke("discovery", "enable", "--provider", "codex")
        current = json.loads(settings.read_text())
        self.assertEqual(len(current["hooks"]["SessionStart"]), 2)
        self.assertEqual(json.loads((self.registry / "discovery/opt-in.json").read_text()), {"providers": ["codex"]})
        self.invoke("discovery", "disable", "--provider", "codex")
        self.assertEqual(json.loads(settings.read_text()), previous)
        self.assertEqual(json.loads((self.registry / "discovery/opt-in.json").read_text()), {"providers": []})

    def test_update_tests_candidate_before_fast_forward(self):
        seed = self.repo
        bare = self.directory / "upstream.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        self.git("remote", "add", "origin", str(bare))
        self.git("push", "-qu", "origin", "main")
        central = self.directory / "central"
        subprocess.run(["git", "clone", "-q", str(bare), str(central)], check=True)
        baseline = self.git("rev-parse", "HEAD", cwd=central)
        tests = seed / "tests"
        tests.mkdir()
        check = tests / "test_candidate.py"
        check.write_text("import unittest\nclass Check(unittest.TestCase):\n    def test_candidate(self):\n        self.assertTrue(False)\n")
        self.git("add", "tests")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Bad candidate")
        self.git("push", "-q")
        with patch.object(cli, "CENTRAL", central):
            self.invoke("update")
            self.invoke("update", "--apply", exit_code=2)
            self.assertEqual(self.git("rev-parse", "HEAD", cwd=central), baseline)
            self.assertEqual(len(self.git("worktree", "list", "--porcelain", cwd=central).split("worktree ")), 2)
            check.write_text("import unittest\nclass Check(unittest.TestCase):\n    def test_candidate(self):\n        self.assertTrue(True)\n")
            self.git("add", "tests")
            self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Good candidate")
            self.git("push", "-q")
            self.invoke("update", "--apply")
            self.assertEqual(self.git("rev-parse", "HEAD", cwd=central), self.git("rev-parse", "HEAD"))

    def test_merge_upgrades_legacy_tool_matcher_without_duplicate_hook(self):
        self.install()
        path = self.repo / ".codex/hooks.json"
        config = json.loads(path.read_text())
        for event in ("PreToolUse", "PostToolUse"):
            config["hooks"][event][0]["matcher"] = LEGACY_EVENT_MATCHER
        custom = {"matcher": "Read", "hooks": [{"type": "command", "command": "echo custom"}]}
        config["hooks"]["PreToolUse"].append(custom)
        path.write_text(json.dumps(config))
        self.install("--merge-hooks")
        updated = json.loads(path.read_text())["hooks"]
        self.assertEqual(updated["PreToolUse"][1:], [custom])
        self.assertEqual(len(updated["PostToolUse"]), 1)
        for event in ("PreToolUse", "PostToolUse"):
            matcher = updated[event][0]["matcher"]
            self.assertEqual(matcher, EVENT_MATCHER)
            for name in ("exec", "functions.exec", "functions.apply_patch", "mcp__host__exec_command"):
                self.assertIsNotNone(re.fullmatch(matcher, name), name)

    def test_launcher_works_through_symlink(self):
        launcher = self.directory / "workflow"
        launcher.symlink_to(CENTRAL / "bin/agentic-workflow")
        result = subprocess.run([str(launcher), "--help"], cwd=self.directory, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("init", result.stdout)


if __name__ == "__main__":
    unittest.main()
