#!/usr/bin/env python3
"""Translate Codex and Claude Code lifecycle hooks into the local SDD guard."""

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path


CONTEXT_EVENTS = {
    "SessionStart", "SubagentStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
}
EVENTS = CONTEXT_EVENTS | {"Stop", "SubagentStop", "PreCompact"}
GUARD_PATH = Path(__file__).resolve().with_name("guard.py")


def guard_command(profile, provider, event, payload):
    guard_event = "Stop" if event == "SubagentStop" else event
    return [
        sys.executable, str(GUARD_PATH), "--profile", str(profile), "event", "--provider", provider,
        "--event", guard_event, "--cwd", payload["cwd"], "--session-id", payload["session_id"],
    ]


def _recovery_enabled(profile):
    # Keep the legacy subprocess for projects outside this pilot.
    with Path(profile).open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Oversized profile")
    data = json.loads(raw)
    features = data.get("workflow_features") if isinstance(data, dict) else None
    return isinstance(features, dict) and features.get("recovery") is True


def call_guard(profile, provider, payload):
    event = payload["hook_event_name"]
    try:
        inline = _recovery_enabled(profile)
    except (ValueError, OSError):
        inline = False
    if inline:
        # Reuse the hook interpreter. Same guard and state, one less process.
        if __package__ in (None, ""):
            sys.path.insert(0, str(GUARD_PATH.parents[1]))
        from agentic_workflow import guard
        settings = guard.Profile.load(profile)
        args = argparse.Namespace(provider=provider, cwd=payload["cwd"],
                                  session_id=guard.session_id(payload["session_id"]),
                                  event="Stop" if event == "SubagentStop" else event)
        return guard.handle_event(args, payload, settings, guard.Scopes(settings))
    result = subprocess.run(
        guard_command(profile, provider, event, payload), input=json.dumps(payload),
        capture_output=True, text=True, timeout=8, check=True,
    )
    verdict = json.loads(result.stdout)
    if verdict.get("decision") not in {"allow", "warn", "block"}:
        raise ValueError("Unknown guard verdict")
    if any(not isinstance(verdict.get(key, ""), str) for key in ("message", "context")):
        raise ValueError("Invalid guard message or context")
    return verdict


def provider_output(provider, event, verdict, stop_hook_active=False):
    """The shared events use the same native decision fields in both providers."""
    if provider not in {"codex", "claude"}:
        raise ValueError("Unknown provider")
    decision = verdict["decision"]
    message = verdict.get("message", "")
    context = verdict.get("context", "")
    reason = message if message.startswith("Workflow SDD") else "Workflow SDD: " + (
        message or "Resolve the task guard finding before continuing."
    )
    output = {}

    if decision == "block":
        if event == "PreToolUse":
            return {"hookSpecificOutput": {
                "hookEventName": event,
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }}
        if event == "UserPromptSubmit" or (
            event in {"Stop", "SubagentStop"} and not stop_hook_active
        ):
            return {"decision": "block", "reason": reason}
        # A post-tool hook cannot reverse the operation, and an active Stop hook must
        # not start a continuation loop. Surface these findings as warnings.
        decision = "warn"

    if decision == "warn":
        if event in CONTEXT_EVENTS:
            if message:
                context = "\n".join(part for part in (reason, context) if part)
            elif not context:
                context = reason
        else:
            output["systemMessage"] = "\n".join(part for part in (reason, context) if part)
    if context and event in CONTEXT_EVENTS:
        output["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": context}
    elif context and "systemMessage" not in output:
        output["systemMessage"] = context
    return output


def run(profile, provider, payload):
    if not isinstance(payload, dict):
        raise ValueError("Expected a hook event object")
    event = payload.get("hook_event_name")
    if event not in EVENTS:
        raise ValueError("Unsupported hook event")
    if any(not isinstance(payload.get(key), str) or not payload[key] for key in ("cwd", "session_id")):
        raise ValueError("Missing hook cwd or session ID")
    verdict = call_guard(profile, provider, payload)
    if verdict.get("context") and event in {"SessionStart", "SubagentStart", "UserPromptSubmit"}:
        context = verdict["context"] + (
            f"\n\nProvider: {provider}. Session ID: {payload['session_id']}. Working directory: {payload['cwd']}."
        )
        if event != "UserPromptSubmit":
            command = [sys.executable, str(GUARD_PATH), "--profile", str(profile), "bind", "--provider", provider,
                       "--cwd", payload["cwd"], "--session-id", payload["session_id"],
                       "--task-id", "TASK_ID", "--level", "LEVEL"]
            context += ("\nBind an actual task by replacing TASK_ID and LEVEL (1-3) in: "
                        + shlex.join(command)
                        + ". For levels 2 and 3 include --spec and applicable recorded approval fields.")
        verdict = {**verdict, "context": context}
    return provider_output(provider, event, verdict, payload.get("stop_hook_active", False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, help="Absolute project profile JSON path")
    parser.add_argument("--provider", choices=("codex", "claude"), required=True)
    args = parser.parse_args()
    try:
        result = run(args.profile, args.provider, json.load(sys.stdin))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        # Avoid copying raw provider payloads, stdout or stderr into hook logs.
        result = {"systemMessage": "Workflow SDD guard could not validate this event. Check the local adapter and guard."}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
