#!/usr/bin/env python3
"""Opt-in, read-only project discovery for agent SessionStart hooks."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentic_workflow.identity import project_identity, registered_profile, registry_root


PROVIDERS = ("codex", "claude")


def enabled(provider: str, registry: Path) -> bool:
    try:
        config = json.loads((registry / "discovery" / "opt-in.json").read_text(encoding="utf-8"))
        return isinstance(config, dict) and isinstance(config.get("providers"), list) and provider in config["providers"]
    except (OSError, ValueError, UnicodeError):
        return False


def offer(provider: str, cwd: Path, registry: Path | None = None) -> str:
    """Return a single onboarding offer per canonical Git common directory."""
    registry = registry or registry_root()
    if provider not in PROVIDERS or not enabled(provider, registry):
        return ""
    identity = project_identity(cwd)
    if identity is None or registered_profile(identity, registry).exists():
        return ""
    marker_dir = registry / "discovery" / "offered"
    key = hashlib.sha256(str(identity.common_dir).encode()).hexdigest()
    marker = marker_dir / f"{key}.json"
    try:
        marker_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Exclusive creation makes simultaneous provider/worktree encounters one offer.
        with os.fdopen(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as output:
            json.dump({"offered": True}, output)
            output.write("\n")
    except (FileExistsError, OSError):
        return ""
    preview = shlex.join(["agentic-workflow", "init", str(identity.repository), "--dry-run"])
    onboarding = shlex.join(["agentic-workflow", "onboard", str(identity.repository), "--provider", provider])
    return (
        "AgenticWorkflow is available for this Git project, which has no local installation. "
        "Offer the user guided setup once, without interrupting their current task. "
        "Do not install or change the repository before they accept. If they accept, review the "
        "existing project instructions, architecture, and work records; preview with " + preview + ". "
        "Agree on local, Git, or mixed document storage, provider integration, and project branch "
        "policy. Run init with those choices explicitly, then use " + onboarding +
        " to populate the canonical documents from evidence."
    )


def hook_response(provider: str, payload: object, registry: Path | None = None) -> dict:
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "SessionStart":
        return {}
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return {}
    message = offer(provider, Path(cwd), registry)
    if not message:
        return {}
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": message}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=PROVIDERS, required=True)
    args = parser.parse_args()
    try:
        response = hook_response(args.provider, json.load(sys.stdin))
    except (OSError, ValueError, TypeError):
        response = {}
    print(json.dumps(response, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
