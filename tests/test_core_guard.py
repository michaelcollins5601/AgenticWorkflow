"""Exercise the actual CLI and hook decisions with disposable Git repositories."""

import json
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


GUARD = Path(__file__).resolve().parents[1] / "agentic_workflow" / "guard.py"


class GuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = Path(cls.temp.name).resolve()
        cls.knowledge = base / "knowledge"
        cls.knowledge.mkdir()
        cls.repo = base / "code"
        cls.second = base / "other linked worktree"
        cls.unrelated = base / "unrelated"
        cls.repo.mkdir()
        cls.unrelated.mkdir()
        for repo in (cls.repo, cls.unrelated):
            cls.git(repo, "init", "-q")
            cls.git(repo, "config", "user.name", "Fixture")
            cls.git(repo, "config", "user.email", "fixture@example.invalid")
            (repo / "src").mkdir()
            (repo / "src" / "app.py").write_text("answer = 1\n", encoding="utf-8")
            cls.git(repo, "add", ".")
            cls.git(repo, "commit", "-qm", "fixture")
        cls.git(cls.repo, "worktree", "add", "-qb", "other", str(cls.second))
        (cls.knowledge / "AGENTS.md").write_text("# Working policy\nRead the registers.\n", encoding="utf-8")
        (cls.knowledge / "BUGS.md").write_text("# Bugs\n### BUG-01\n", encoding="utf-8")
        (cls.knowledge / "DEVELOPMENT.md").write_text("# Development\n## DEV-01\n", encoding="utf-8")
        cls.profile = base / "profile.json"
        cls.state = base / "state"
        cls.profile_data = {"schema_version": 1, "project_id": "fixture-a", "display_name": "Fixture A",
                            "repository": str(cls.repo), "knowledge_root": str(cls.knowledge), "state_dir": str(cls.state),
                            "storage": "local", "document_paths": {name: str(cls.knowledge / name)
                                for name in ("AGENTS.md", "BUGS.md", "DEVELOPMENT.md")},
                            "spec_roots": [str(cls.knowledge), str(cls.repo / "docs/specs")],
                            "protected_branches": ["release"], "pr_base": "release", "modes": {"codex": "enforce", "claude": "enforce"}}
        cls.other_knowledge = base / "other knowledge"
        cls.other_knowledge.mkdir()
        (cls.other_knowledge / "AGENTS.md").write_text("# Other project's instructions\n", encoding="utf-8")
        cls.other_profile = base / "other-profile.json"
        cls.other_profile.write_text(json.dumps({**cls.profile_data, "project_id": "fixture-b", "display_name": "Fixture B",
            "repository": str(cls.unrelated), "knowledge_root": str(cls.other_knowledge),
            "document_paths": {"AGENTS.md": str(cls.other_knowledge / "AGENTS.md")},
            "spec_roots": [str(cls.other_knowledge)], "protected_branches": ["stable"], "pr_base": "stable",
            "source_extensions": [".tmpl"], "source_dirs": ["packages"], "source_excluded_dirs": ["packages/skip"],
            "task_id_pattern": r"issue/[0-9]+", "modes": {"codex": "enforce", "claude": "warn"}}), encoding="utf-8")

    @staticmethod
    def git(worktree, *args):
        subprocess.run(["git", "-C", str(worktree), *args], check=True, capture_output=True, text=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.profile.write_text(json.dumps(self.profile_data), encoding="utf-8")
        self.spec = self.knowledge / f"{self._testMethodName}.md"
        self.spec.write_text("# Fixture spec\n\n## Requirements\nDo one thing.\n\n## Plan\nOne edit.\n\n## Validation\nOne targeted check.\n", encoding="utf-8")
        self.session = self._testMethodName
        (self.repo / "src" / "app.py").write_text("answer = 1\n", encoding="utf-8")

    def cli(self, command, *args, cwd=None, provider=None, session=None, payload=None, profile=None):
        params = [sys.executable, str(GUARD), "--profile", str(profile or self.profile), command, "--cwd", str(cwd or self.repo),
                  "--session-id", session or self.session]
        if provider:
            params.extend(("--provider", provider))
        params.extend(args)
        completed = subprocess.run(params, input=json.dumps(payload or {}),
                                   capture_output=True, text=True, check=False)
        self.assertEqual(completed.stderr, "", completed.stderr)
        return completed.returncode, json.loads(completed.stdout)

    def hook(self, tool="Write", arguments=None, *, cwd=None, provider="claude", session=None, event="PreToolUse", profile=None):
        if arguments is None:
            arguments = {"file_path": "src/app.py", "content": "answer = 2"}
        status, data = self.cli("event", "--event", event, cwd=cwd, provider=provider, session=session,
                                payload={"tool_name": tool, "tool_input": arguments}, profile=profile)
        self.assertEqual(status, 0)
        return data

    def bind(self, level=1, *, cwd=None, provider=None, session=None, spec=None, approval_ref=None, approval_required=False):
        args = ["--task-id", "DEV-01", "--level", str(level)]
        if spec:
            args.extend(("--spec", str(spec)))
        if approval_ref:
            args.extend(("--approval-ref", approval_ref))
        if approval_required:
            args.append("--approval-required")
        return self.cli("bind", *args, cwd=cwd, provider=provider, session=session)

    def test_default_advisory_and_enforced_unbound_source(self):
        self.profile.write_text(json.dumps({**self.profile_data, "modes": {}}), encoding="utf-8")
        self.assertEqual(self.hook()["decision"], "warn")
        self.profile.write_text(json.dumps(self.profile_data), encoding="utf-8")
        self.assertEqual(self.hook()["decision"], "block")

    def test_read_and_planning_documents_stay_available(self):
        self.assertEqual(self.hook("Read", {"file_path": "src/app.py"})["decision"], "allow")
        self.assertEqual(self.hook("Write", {"file_path": "docs/superpowers/spec.md"})["decision"], "allow")
        self.assertEqual(self.hook("Write", {"file_path": str(self.spec)})["decision"], "allow")
        self.assertEqual(self.hook("Bash", {"command": "git status --short"})["decision"], "allow")
        self.assertEqual(self.hook("Bash", {"command": 'echo ">" src/app.py'})["decision"], "allow")
        self.assertEqual(self.hook("Bash", {"command": "rg -n answer src/app.py"})["decision"], "allow")

    def test_level_one_binding_is_session_and_worktree_specific(self):
        status, result = self.bind()
        self.assertEqual(status, 0)
        self.assertTrue(result["ready_for_source_edits"])
        self.assertEqual(self.hook()["decision"], "allow")
        self.assertEqual(self.hook(session="independent")["decision"], "block")
        self.assertEqual(self.hook(cwd=self.second)["decision"], "block")
        self.assertEqual(self.hook(provider="codex")["decision"], "block")
        self.assertEqual(self.hook(cwd=self.unrelated)["decision"], "allow")

    def test_provider_modes_allow_independent_pilots(self):
        self.profile.write_text(json.dumps({**self.profile_data,
            "modes": {"codex": "enforce", "claude": "warn"}
        }), encoding="utf-8")
        self.assertEqual(self.hook(provider="codex")["decision"], "block")
        self.assertEqual(self.hook(provider="claude")["decision"], "warn")
        self.assertEqual(self.cli("status", provider="codex")[1]["mode"], "enforce")
        self.assertEqual(self.cli("status", provider="claude")[1]["mode"], "warn")
        self.assertTrue(self.bind(provider="codex")[1]["ready_for_source_edits"])
        self.assertEqual(self.hook(provider="codex")["decision"], "allow")

    def test_incomplete_level_two_can_bind_before_planning(self):
        self.spec.write_text("# Spec\n## Requirements\nDraft.\n", encoding="utf-8")
        status, result = self.bind(2, spec=self.spec)
        self.assertEqual(status, 0)
        self.assertFalse(result["ready_for_source_edits"])
        self.assertEqual(self.hook()["decision"], "block")
        self.spec.write_text("## Requirements\nDraft.\n## Plan\nEdit.\n## Validation\nCheck.\n", encoding="utf-8")
        self.assertEqual(self.hook()["decision"], "allow")

    def test_approval_is_required_and_bound_to_current_spec_digest(self):
        _, before = self.bind(3, spec=self.spec)
        self.assertFalse(before["ready_for_source_edits"])
        self.assertEqual(self.hook()["decision"], "block")
        _, after = self.bind(3, spec=self.spec, approval_ref="Reviewer approved in fixture conversation message 1")
        self.assertTrue(after["ready_for_source_edits"])
        self.assertEqual(self.hook()["decision"], "allow")
        with self.spec.open("a", encoding="utf-8") as output:
            output.write("\n## Validation results\nFixture checks passed.\n\n## Progress\nRecorded results.\n")
        self.assertEqual(self.hook()["decision"], "allow")
        current_spec = self.spec.read_text(encoding="utf-8")
        self.spec.write_text(current_spec.replace("One targeted check.", "A different targeted check.\n```sh\npytest -q\n```"), encoding="utf-8")
        self.assertEqual(self.hook()["decision"], "block")
        status, _ = self.bind(3, spec=self.spec, approval_ref="Reviewer approved in fixture conversation message 1")
        self.assertEqual(status, 2)
        self.assertEqual(self.hook()["decision"], "block")
        _, after = self.bind(3, spec=self.spec, approval_ref="Reviewer approved revised fixture conversation message 2")
        self.assertTrue(after["ready_for_source_edits"])
        self.assertEqual(self.hook()["decision"], "allow")

    def test_level_two_explicit_approval_gate_stays_required(self):
        _, result = self.bind(2, spec=self.spec, approval_required=True)
        self.assertFalse(result["ready_for_source_edits"])
        _, result = self.bind(2, spec=self.spec)
        self.assertFalse(result["ready_for_source_edits"])
        _, result = self.bind(2, spec=self.spec, approval_ref="Actual fixture review entry 123")
        self.assertTrue(result["ready_for_source_edits"])

    def test_reopening_keeps_approval_requirements_without_reusing_authorization(self):
        reference = "Reviewer approved the original specification"
        for level in (2, 3):
            session = f"reopen-{level}"
            args = dict(session=session, spec=self.spec)
            self.assertTrue(self.bind(level, approval_ref=reference, **args)[1]["ready_for_source_edits"])
            self.assertEqual(self.cli("record-handoff", "--status", "completed", session=session)[1]["status"], "recorded")
            self.spec.write_text(self.spec.read_text() + "Check a new edge case.\n")
            self.assertEqual(self.bind(level, approval_ref=reference, **args)[0], 2)
            self.assertFalse(self.bind(level, **args)[1]["ready_for_source_edits"])
            self.assertTrue(self.bind(level, approval_ref="Reviewer approved the revision", **args)[1]["ready_for_source_edits"])

    def test_reject_out_of_scope_spec_and_empty_approval(self):
        other = self.unrelated / "other.md"
        other.write_text(self.spec.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(self.bind(2, spec=other)[0], 2)
        self.assertEqual(self.bind(3, spec=self.spec, approval_ref="approved")[0], 2)
        self.assertEqual(self.bind(cwd=self.unrelated)[0], 2)

    def test_known_shell_writes_and_patch_are_enforced(self):
        for command in ("echo answer > src/app.py", "echo answer >> src/app.py", "echo text | tee src/app.py",
                        "sed -i '' 's/1/2/' src/app.py", "cat > src/app.py <<'END'\nanswer = 2\nEND"):
            with self.subTest(command=command):
                self.assertEqual(self.hook("Bash", {"command": command})["decision"], "block")
        patch = "*** Begin Patch\n*** Update File: src/app.py\n@@\n-answer = 1\n+answer = 2\n*** End Patch"
        self.assertEqual(self.hook("apply_patch", {"patch": patch}, provider="codex")["decision"], "block")
        self.assertEqual(self.hook("Bash", {"command": "apply_patch <<'END'\n" + patch + "\nEND"})["decision"], "block")
        cwd_patch = f"cd '{self.second}' && apply_patch <<'END'\n" + patch + "\nEND"
        self.assertEqual(self.hook("Bash", {"command": cwd_patch}, cwd=self.knowledge)["decision"], "block")
        self.assertEqual(self.hook("Bash", {"command": "cat <<'END'\n" + patch + "\nEND"})["decision"], "warn")
        self.assertEqual(self.hook("Bash", {"command": "python3 -c 'open(\"file\", \"w\")'"})["decision"], "warn")
        self.bind(provider="claude")
        self.assertEqual(self.hook("Bash", {"command": "python3 -m pytest"})["decision"], "allow")

    def test_linked_worktree_outside_knowledge_scope_and_root_stop(self):
        self.assertEqual(self.hook("Bash", {"cmd": "echo answer > src/app.py", "workdir": str(self.second)},
                                   cwd=self.knowledge)["decision"], "block")
        self.assertTrue(self.bind(cwd=self.second)[1]["ready_for_source_edits"])
        self.assertEqual(self.hook("Write", {"file_path": str(self.second / "src/app.py")}, cwd=self.knowledge)["decision"], "allow")
        self.assertEqual(self.hook(cwd=self.knowledge, event="Stop")["decision"], "warn")
        self.assertEqual(self.hook(cwd=self.knowledge, event="Stop")["decision"], "allow")
        self.assertEqual(self.cli("record-validation", "--evidence", "Fixture check", cwd=self.second, provider="claude")[0], 0)
        self.assertEqual(self.hook(cwd=self.knowledge, event="Stop")["decision"], "allow")

    def test_context_injection_and_targeted_post_check(self):
        context = self.hook(cwd=self.knowledge, event="SessionStart")["context"]
        self.assertIn("# Working policy", context)
        self.assertIn("BUG-01", context)
        self.assertIn("DEV-01", context)
        self.assertEqual(self.hook(cwd=self.unrelated, event="SessionStart")["context"], "")
        self.bind()
        self.assertEqual(self.hook()["decision"], "allow")
        with (self.repo / "src/app.py").open("a", encoding="utf-8") as output:
            output.write("bad = 2  \n")
        self.assertEqual(self.hook(event="PostToolUse")["decision"], "warn")
        (self.repo / "src/app.py").write_text("answer = 2\n", encoding="utf-8")
        self.assertEqual(self.hook(event="PostToolUse")["decision"], "allow")
        self.assertEqual(self.cli("record-validation", "--evidence", "Known local fixture check")[0], 0)
        self.assertEqual(self.hook(event="Stop")["decision"], "allow")
        self.assertEqual(self.hook()["decision"], "allow")
        self.assertEqual(self.hook(event="Stop")["decision"], "warn")
        self.assertEqual(self.hook(event="Stop")["decision"], "allow")


    def test_default_catches_new_sources_in_arbitrary_directories(self):
        self.assertEqual(self.hook("Write", {"file_path": "packages/app/new-module.py"})["decision"], "block")
        self.assertEqual(self.hook("Write", {"file_path": "docs/guide.py"})["decision"], "allow")

    def test_linked_worktree_maps_configured_spec_directory(self):
        path = self.second / "docs/specs/task.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.spec.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertTrue(self.bind(2, spec=path, cwd=self.second)[1]["ready_for_source_edits"])
        self.assertEqual(self.hook(cwd=self.second)["decision"], "allow")
        self.assertEqual(self.bind(2, spec=path, cwd=self.repo)[0], 2)
        outside_configured = self.repo / "other.md"
        outside_configured.write_text(self.spec.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(self.bind(2, spec=outside_configured)[0], 2)

    def test_independent_profiles_routing_and_source_rules(self):
        self.bind(provider="codex")
        self.assertEqual(self.hook(provider="codex")["decision"], "allow")
        context_a = self.hook(event="SessionStart", cwd=self.knowledge)["context"]
        context_b = self.hook(event="SessionStart", cwd=self.other_knowledge, profile=self.other_profile)["context"]
        self.assertIn("Fixture A", context_a)
        self.assertIn("Fixture B", context_b)
        self.assertNotIn("Other project's instructions", context_a)
        self.assertNotIn("Working policy", context_b)
        self.assertEqual(self.hook(event="SessionStart", cwd=self.other_knowledge)["context"], "")
        self.assertEqual(self.hook("Write", {"file_path": "packages/new.tmpl"}, provider="codex", cwd=self.unrelated,
                                   profile=self.other_profile)["decision"], "block")
        self.assertEqual(self.hook("Write", {"file_path": "packages/new.tmpl"}, provider="claude", cwd=self.unrelated,
                                   profile=self.other_profile)["decision"], "warn")
        for path in ("packages/skip/new.tmpl", "packages/new.py", "outside/new.tmpl"):
            self.assertEqual(self.hook("Write", {"file_path": path}, provider="codex", cwd=self.unrelated,
                                       profile=self.other_profile)["decision"], "allow")
        status, _ = self.cli("bind", "--task-id", "DEV-01", "--level", "1", provider="codex", cwd=self.unrelated,
                             profile=self.other_profile)
        self.assertEqual(status, 2)
        status, result = self.cli("bind", "--task-id", "issue/17", "--level", "1", provider="codex", cwd=self.unrelated,
                                  profile=self.other_profile)
        self.assertEqual(status, 0)
        self.assertTrue(result["ready_for_source_edits"])
        self.assertEqual(self.hook("Write", {"file_path": "packages/new.tmpl"}, provider="codex", cwd=self.unrelated,
                                   profile=self.other_profile)["decision"], "allow")

    def test_state_key_includes_profile_project_identity(self):
        self.bind(provider="codex")
        other = self.profile.with_name("same-repository-other-identity.json")
        other.write_text(json.dumps({**self.profile_data, "project_id": "separate-identity"}), encoding="utf-8")
        self.assertEqual(self.hook(provider="codex", profile=other)["decision"], "block")
        self.assertEqual(self.hook(provider="codex")["decision"], "allow")

    def test_invalid_explicit_profile_never_falls_back(self):
        self.bind(provider="codex")
        missing = self.profile.with_name("does-not-exist.json")
        self.assertEqual(self.hook(provider="codex", profile=missing)["decision"], "warn")
        self.assertEqual(self.cli("status", provider="codex", profile=missing)[0], 2)
        invalid = self.profile.with_name("invalid.json")
        invalid.write_text(json.dumps({**self.profile_data, "schema_version": 2}), encoding="utf-8")
        self.assertEqual(self.hook(provider="codex", profile=invalid)["decision"], "warn")
        self.assertEqual(self.cli("status", provider="codex", profile=invalid)[0], 2)


    def test_explicit_legacy_state_adoption(self):
        self.state.mkdir(exist_ok=True)
        key = hashlib.sha256(f"{self.repo}\0{self.session}".encode()).hexdigest()
        legacy = self.state / f"{key}-codex.json"
        legacy.write_text(json.dumps({"task_id": "DEV-01", "level": 1, "mutation_count": 1}), encoding="utf-8")
        self.assertEqual(self.hook(provider="codex")["decision"], "block")
        migration = self.profile.with_name("legacy-adoption.json")
        migration.write_text(json.dumps({**self.profile_data, "state_key_version": 1}), encoding="utf-8")
        self.assertEqual(self.hook(provider="codex", profile=migration)["decision"], "allow")
        self.assertEqual(json.loads(legacy.read_text(encoding="utf-8"))["mutation_count"], 2)
        self.assertEqual(self.hook(provider="codex", event="Stop", profile=migration)["decision"], "warn")


    def test_repo_storage_shared_specs_are_worktree_specific(self):
        canonical = self.repo / "workflow/specs/task.md"
        canonical.parent.mkdir(parents=True, exist_ok=True)
        canonical.write_text(self.spec.read_text(encoding="utf-8"), encoding="utf-8")
        linked = self.second / "workflow/specs/task.md"
        linked.parent.mkdir(parents=True, exist_ok=True)
        linked.write_text(self.spec.read_text(encoding="utf-8"), encoding="utf-8")
        profile = self.profile.with_name("git-storage-profile.json")
        profile.write_text(json.dumps({**self.profile_data, "storage": "git", "knowledge_root": str(self.repo / "workflow"),
                                       "document_paths": {}, "spec_roots": [str(canonical.parent)]}), encoding="utf-8")
        def bind_spec(path):
            return self.cli("bind", "--task-id", "DEV-01", "--level", "2", "--spec", str(path),
                            cwd=self.second, profile=profile, provider="codex")
        self.assertEqual(bind_spec(canonical)[0], 2)
        self.assertTrue(bind_spec(linked)[1]["ready_for_source_edits"])


if __name__ == "__main__":
    unittest.main()
