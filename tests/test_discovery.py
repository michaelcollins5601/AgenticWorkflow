"""Exercise first-encounter discovery without modifying the inspected repositories."""

import json
from concurrent.futures import ThreadPoolExecutor
import subprocess
import tempfile
import unittest
from pathlib import Path

from agentic_workflow.discovery import hook_response, offer
from agentic_workflow.identity import project_identity, registered_profile


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.registry = self.root / "registry"
        self.first = self.make_repo("first")
        self.second = self.make_repo("second")
        self.linked = self.root / "linked worktree"
        self.git(self.first, "worktree", "add", "-qb", "fixture", str(self.linked))

    def git(self, repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True, stderr=subprocess.DEVNULL)

    def make_repo(self, name):
        repo = self.root / name
        repo.mkdir()
        self.git(repo, "init", "-q")
        self.git(repo, "config", "user.name", "Fixture")
        self.git(repo, "config", "user.email", "fixture@example.invalid")
        self.git(repo, "commit", "--allow-empty", "-qm", "fixture")
        return repo

    def opt_in(self, providers=("codex", "claude")):
        config = self.registry / "discovery" / "opt-in.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"providers": list(providers)}))

    def test_opt_in_required_and_provider_specific(self):
        self.assertEqual(offer("codex", self.first, self.registry), "")
        self.assertFalse(self.registry.exists())
        self.opt_in(("codex",))
        self.assertEqual(offer("claude", self.first, self.registry), "")
        self.assertIn("guided setup", offer("codex", self.first, self.registry))

    def test_cross_provider_and_linked_worktree_once(self):
        self.opt_in()
        self.assertEqual(project_identity(self.first), project_identity(self.linked))
        self.assertIn("guided setup", offer("codex", self.linked, self.registry))
        self.assertEqual(offer("claude", self.first, self.registry), "")
        self.assertEqual(offer("codex", self.linked, self.registry), "")
        self.assertEqual(len(list((self.registry/"discovery"/"offered").glob("*.json"))), 1)

    def test_second_repository_gets_its_own_offer(self):
        self.opt_in()
        self.assertTrue(offer("codex", self.first, self.registry))
        self.assertTrue(offer("claude", self.second, self.registry))
        self.assertEqual(offer("codex", self.second, self.registry), "")

    def test_simultaneous_provider_encounters_offer_once(self):
        self.opt_in()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(offer, "codex", self.first, self.registry)
            second = pool.submit(offer, "claude", self.linked, self.registry)
            self.assertEqual(sum(bool(item.result()) for item in (first, second)), 1)

    def test_existing_installation_and_non_git(self):
        self.opt_in()
        profile = registered_profile(project_identity(self.first), self.registry)
        profile.parent.mkdir(parents=True)
        profile.write_text("{}")
        self.assertEqual(offer("codex", self.first, self.registry), "")
        self.assertEqual(offer("claude", self.linked, self.registry), "")
        self.assertEqual(offer("codex", self.root, self.registry), "")
        self.assertFalse((self.registry/"discovery"/"offered").exists())

    def test_native_startup_output_and_no_repository_changes(self):
        self.opt_in()
        before = self.git(self.first, "status", "--porcelain")
        result = hook_response("codex", {"hook_event_name":"SessionStart","cwd":str(self.first)}, self.registry)
        context = result["hookSpecificOutput"]["additionalContext"]
        self.assertIn("before they accept", context)
        self.assertIn("agentic-workflow init", context)
        self.assertIn("--dry-run", context)
        self.assertIn("local, Git, or mixed", context)
        self.assertIn("agentic-workflow onboard", context)
        self.assertEqual(hook_response("claude", {"hook_event_name":"SessionStart","cwd":str(self.linked)},self.registry), {})
        self.assertEqual(self.git(self.first, "status", "--porcelain"), before)
        self.assertEqual(self.git(self.second, "status", "--porcelain"), "")

    def test_non_startup_and_malformed_events(self):
        self.opt_in()
        self.assertEqual(hook_response("codex", {"hook_event_name":"PreToolUse","cwd":str(self.first)}, self.registry), {})
        self.assertEqual(hook_response("codex", {"hook_event_name":"SessionStart"}, self.registry), {})
        self.assertEqual(hook_response("codex", None, self.registry), {})


if __name__ == "__main__":
    unittest.main()
