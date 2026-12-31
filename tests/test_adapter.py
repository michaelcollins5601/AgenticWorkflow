import unittest
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

from agentic_workflow import adapter

PROFILE = "/example/profile with spaces.json"


def payload(event, **fields):
    return {
        "hook_event_name": event,
        "session_id": "fixture-session",
        "cwd": "/example/project worktree",
        **fields,
    }


class AdapterTests(unittest.TestCase):
    def test_codex_apply_patch_arguments_pass_through(self):
        event = payload("PreToolUse", tool_name="apply_patch", tool_input={"command": "fixture patch"})
        with patch.object(adapter, "call_guard", return_value={"decision": "allow"}) as guard:
            self.assertEqual(adapter.run(PROFILE, "codex", event), {})
            guard.assert_called_once_with(PROFILE, "codex", event)

    def test_claude_edit_arguments_pass_through(self):
        event = payload("PreToolUse", tool_name="Edit", tool_input={"file_path": "/example/a.py"})
        with patch.object(adapter, "call_guard", return_value={"decision": "allow"}) as guard:
            self.assertEqual(adapter.run(PROFILE, "claude", event), {})
            guard.assert_called_once_with(PROFILE, "claude", event)

    def test_guard_command_preserves_paths(self):
        command = adapter.guard_command(PROFILE, "codex", "SessionStart", payload("SessionStart"))
        self.assertEqual(command[-8:], [
            "--provider", "codex", "--event", "SessionStart", "--cwd", "/example/project worktree",
            "--session-id", "fixture-session",
        ])

    def test_subagent_stop_uses_guard_stop_event(self):
        command = adapter.guard_command(PROFILE, "claude", "SubagentStop", payload("SubagentStop"))
        self.assertEqual(command[command.index("--event") + 1], "Stop")

    def test_full_context_contains_binding_command(self):
        event = payload("SessionStart", source="startup")
        with patch.object(adapter, "call_guard", return_value={"decision": "allow", "context": "Read task."}):
            output = adapter.run(PROFILE, "codex", event)["hookSpecificOutput"]["additionalContext"]
            self.assertIn("Session ID: fixture-session", output)
            self.assertIn("--cwd '/example/project worktree'", output)
            self.assertIn("--task-id TASK_ID --level LEVEL", output)
            self.assertIn("--profile '/example/profile with spaces.json'", output)

    def test_context_events(self):
        for provider in ("codex", "claude"):
            for event in ("SessionStart", "SubagentStart", "UserPromptSubmit"):
                with self.subTest(provider=provider, event=event):
                    output = adapter.provider_output(provider, event, {"decision": "allow", "context": "Read task."})
                    self.assertEqual(output, {"hookSpecificOutput": {
                        "hookEventName": event, "additionalContext": "Read task.",
                    }})

    def test_advisory_never_denies(self):
        for provider in ("codex", "claude"):
            for event in ("PreToolUse", "PostToolUse", "Stop", "SubagentStop"):
                with self.subTest(provider=provider, event=event):
                    output = adapter.provider_output(provider, event, {"decision": "warn", "message": "Missing task spec."})
                    self.assertNotIn("decision", output)
                    self.assertNotIn("permissionDecision", output.get("hookSpecificOutput", {}))
                    self.assertIn("Missing task spec.", str(output))

    def test_pre_tool_block(self):
        for provider in ("codex", "claude"):
            output = adapter.provider_output(provider, "PreToolUse", {"decision": "block", "message": "Unsafe scope."})
            self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_post_tool_block_recovers_as_context(self):
        output = adapter.provider_output("codex", "PostToolUse", {"decision": "block", "message": "Check change."})
        self.assertNotIn("decision", output)
        self.assertIn("Check change.", output["hookSpecificOutput"]["additionalContext"])

    def test_stop_only_blocks_first_attempt(self):
        for event in ("Stop", "SubagentStop"):
            verdict = {"decision": "block", "message": "Finish handoff."}
            self.assertEqual(adapter.provider_output("codex", event, verdict)["decision"], "block")
            output = adapter.provider_output("codex", event, verdict, stop_hook_active=True)
            self.assertNotIn("decision", output)
            self.assertIn("Finish handoff.", output["systemMessage"])

    def test_invalid_payload_is_rejected(self):
        for event in ({}, {"hook_event_name": "Stop", "session_id": "", "cwd": "/tmp"}):
            with self.assertRaises(ValueError):
                adapter.run(PROFILE, "codex", event)


    def test_actual_adapter_routes_provider_modes_and_explicit_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repo = root / "project checkout"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            knowledge = root / "knowledge"
            knowledge.mkdir()
            policy = knowledge / "AGENTS.md"
            policy.write_text("# Policy for this fixture\n", encoding="utf-8")
            profile = root / "the project profile.json"
            profile.write_text(json.dumps({"schema_version": 1, "project_id": "adapter-fixture",
                "display_name": "Adapter Fixture", "repository": str(repo), "knowledge_root": str(knowledge),
                "state_dir": str(root / "state"), "document_paths": {"AGENTS.md": str(policy)},
                "spec_roots": [str(knowledge)], "modes": {"codex": "enforce", "claude": "warn"}}), encoding="utf-8")
            for provider in ("codex", "claude"):
                command = [sys.executable, str(Path(adapter.__file__).resolve()), "--profile", str(profile), "--provider", provider]
                with self.subTest(provider=provider):
                    startup = subprocess.run(command, input=json.dumps(payload("SessionStart", cwd=str(repo))),
                                             capture_output=True, text=True, check=True)
                    context = json.loads(startup.stdout)["hookSpecificOutput"]["additionalContext"]
                    self.assertIn("Policy for this fixture", context)
                    self.assertIn(str(profile), context)
                    edit = subprocess.run(command, input=json.dumps(payload("PreToolUse", cwd=str(repo),
                        tool_name="Write", tool_input={"file_path": "app/module.py"})), capture_output=True, text=True, check=True)
                    decision = json.loads(edit.stdout)["hookSpecificOutput"]
                    if provider == "codex":
                        self.assertEqual(decision["permissionDecision"], "deny")
                    else:
                        self.assertIn("advisory", decision["additionalContext"])
            invalid = subprocess.run([sys.executable, str(Path(adapter.__file__).resolve()), "--profile", str(root / "missing.json"),
                                      "--provider", "codex"], input=json.dumps(payload("SessionStart", cwd=str(repo))),
                                     capture_output=True, text=True, check=True)
            self.assertNotIn("Policy for this fixture", invalid.stdout)
            self.assertIn("could not inspect", invalid.stdout)


if __name__ == "__main__":
    unittest.main()
