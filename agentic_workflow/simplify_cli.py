"""Command-line workflow for bounded and on-demand project cleanup."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

from .install import InstallError
from .profile import Profile, Scope


def register_command(sub: argparse._SubParsersAction) -> None:
    command = sub.add_parser("simplify", help="Review and safely simplify a Git project")
    command.add_argument("path", nargs="?", default=".", help="Project or target directory")
    mode = command.add_mutually_exclusive_group(required=True)
    mode.add_argument("--task", action="store_true", help="Check the bound task's observed changes only")
    mode.add_argument("--deep", action="store_true", help="Audit the repository or selected directory")
    mode.add_argument("--enable", choices=("off", "warn", "auto"), help="Configure the project's Simplify mode")
    mode.add_argument("--checkpoint", action="store_true", help="Commit a local checkpoint for an approved complex cleanup")
    command.add_argument("--profile")
    command.add_argument("--dry-run", action="store_true", help="Report without writing files or state")
    command.add_argument("--storage", choices=("local", "git"), help="Cleanup register storage when enabling")
    command.add_argument("--session-id", help="Actual hook-supplied session ID for --task")
    command.add_argument("--provider", choices=("codex", "claude"), help="Actual provider for --task or interactive review")
    command.add_argument("--launch", action="store_true", help="Open the selected assistant for deep review")
    command.add_argument("--approval-ref", help="Actual documented approval for a complex checkpoint")
    command.add_argument("--candidate-id", action="append", default=[], help="Approved complex candidate ID (repeatable)")
    command.add_argument("--json", action="store_true", help="Emit evidence and results as JSON")
    command.set_defaults(handler=run)


def candidate_report(candidate) -> dict:
    # Never expose source bytes, replacement content or protected scanner input.
    return {"id": candidate.id, "kind": candidate.kind, "risk": candidate.risk, "path": candidate.path,
            "symbol": candidate.symbol, "reason": candidate.reason, "evidence": list(candidate.evidence)}


def output(report: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return
    print(f"Simplify: {report.get('status', 'complete')}")
    coverage = report.get("coverage", {})
    if coverage:
        print(f"  Inspected {coverage.get('inspected_files', 0)} files; reported {coverage.get('findings_reported', 0)} of {coverage.get('findings_total', 0)} findings.")
        if not coverage.get("reference_proof_complete", True) or coverage.get("findings_truncated"):
            print("  Some reference evidence or findings exceeded inspection coverage; uncertain removals require review.")
    for candidate in report.get("candidates", []):
        print(f"  {candidate['id']} [{candidate['risk']}] {candidate['path']}: {candidate['reason']}")
    for result in report.get("outcomes", []):
        print(f"  {result['id']}: {result['status']} ({result['detail']})")
    if not report.get("candidates") and "candidates" in report:
        print("  No cleanup candidates in the inspected scope.")
    for key in ("mode", "cleanup", "checkpoint", "note"):
        if report.get(key):
            print(f"  {key}: {report[key]}")
    for key in ("actions", "warnings"):
        for message in report.get(key, []):
            print(f"  {message}")


def run(args: argparse.Namespace) -> int:
    from .cli import profile_for
    from .guard import Sessions
    from .simplify_tracking import task_changes, mark_checked

    if args.storage and args.enable is None:
        raise InstallError("--storage is only used with --enable.")
    if args.launch and (not args.deep or args.json or args.dry_run):
        raise InstallError("--launch is only used with an interactive, non-JSON deep run; use --dry-run alone for a guaranteed read-only scan.")
    if args.launch and (not sys.stdin.isatty() or not shutil.which(args.provider or "codex")):
        raise InstallError("--launch requires the selected assistant CLI in an interactive terminal.")
    if (args.approval_ref or args.candidate_id) and not args.checkpoint:
        raise InstallError("Approval fields are only used for --checkpoint.")
    project, profile_path, _ = profile_for(args.path, args.profile)
    if args.enable is not None:
        from .simplify_setup import enable_simplify
        result = enable_simplify(project, profile_path, args.enable, storage=args.storage, dry_run=args.dry_run)
        output({"status": "preview" if args.dry_run else "configured", **result}, args.json)
        return 0

    settings = Profile.load(profile_path)
    scope = Scope(project.worktree, True)
    mode = settings.simplify["mode"]
    if mode == "off" and not (args.deep and args.dry_run):
        raise InstallError("Simplify is off for this project. Use --enable warn or --enable auto, or preview with --deep --dry-run.")
    if args.checkpoint:
        if not args.approval_ref or not args.candidate_id:
            raise InstallError("Checkpoint requires a documented --approval-ref and one or more --candidate-id values.")
        if args.dry_run:
            output({"status": "preview", "note": "Would validate clean task branch and create a local checkpoint commit."}, args.json)
            return 0
        from .simplify_apply import checkpoint
        commit = checkpoint(settings, project.worktree, args.approval_ref, tuple(args.candidate_id))
        output({"status": "checkpoint created", "checkpoint": commit}, args.json)
        return 0

    from .simplify_scan import scan
    from .simplify_apply import apply_safe, update_register

    paths = None
    eligible = None
    token = None
    changed = {}
    task_id = None
    before = None
    session = None
    target = Path(args.path).expanduser().resolve()
    if target == project.worktree:
        target = None
    elif args.task:
        raise InstallError("Run --task from its registered worktree root; use --deep for directory scope.")

    if args.task:
        if not args.session_id or not args.provider:
            raise InstallError("--task requires the actual hook-supplied --session-id and --provider.")
        session = Sessions(settings, scope, args.session_id)
        path = session.path(args.provider)
        state = session.active_snapshot(path if path.is_file() else session.path("pending"))
        task_id = state.get("task_id")
        if not task_id:
            raise InstallError("Bind a task to the supplied session and worktree before running --task.")
        changed, eligible, token = task_changes(scope, state)
        before = dict(state.get("simplify_task", {}).get("before", {}))
        if token is None or (not args.dry_run and token == state.get("simplify_task", {}).get("checked")):
            output({"status": "quiet", "candidates": [], "outcomes": []}, args.json)
            return 0
        paths = set(changed)

    coverage: dict = {}
    candidates = scan(settings, project.worktree, deep=args.deep, paths=paths,
                      eligible_dirty=eligible, target=target, stats=coverage)
    outcomes = []
    if not args.dry_run and mode == "auto":
        if session is not None and settings.knowledge_check == "warn":
            from .knowledge_tracking import watch as knowledge_watch
            source_candidates = {project.worktree / candidate.path for candidate in candidates
                                 if candidate.risk == "safe" and candidate.kind == "python-local-unused"}
            if source_candidates:
                with session.state(args.provider) as state:
                    if state.get("task_id") == task_id:
                        knowledge_watch(settings, scope, state, source_candidates)
        outcomes = apply_safe(settings, project.worktree, candidates, deep=args.deep, paths=paths,
                              eligible_dirty=eligible, target=target) if candidates else []
    if not args.dry_run and candidates:
        update_register(settings, project.worktree, candidates, outcomes)
    note = None
    if not args.dry_run and session is not None:
        with session.state(args.provider) as state:
            now_changed, _, now_token = task_changes(scope, state)
            applied_ids = {outcome["id"] for outcome in outcomes if outcome["status"] == "applied"}
            applied = {candidate.path for candidate in candidates if candidate.id in applied_ids}
            same_scope = task_id == state.get("task_id") and before == state.get("simplify_task", {}).get("before", {})
            unchanged = all(now_changed.get(name) == changed.get(name)
                            for name in (now_changed.keys() | changed.keys()) - applied)
            if same_scope:
                # A real Simplify source edit makes any pre-cleanup validation stale.
                source_edits = sum(item.kind == "python-local-unused" and item.id in applied_ids for item in candidates)
                if source_edits:
                    state["mutation_count"] = state.get("mutation_count", 0) + source_edits
                observed = dict(state.get("simplify_task", {}).get("observed", {}))
                import hashlib
                from .knowledge_tracking import source_signature
                exact = True
                for item in candidates:
                    if item.id not in applied_ids:
                        continue
                    expected = "missing" if item.replacement is None else "sha256:" + hashlib.sha256(item.replacement).hexdigest()
                    if source_signature(project.worktree / item.path) == expected:
                        observed[item.path] = expected
                    else:
                        exact = False
                state["simplify_task"] = {**state.get("simplify_task", {}), "observed": observed}
                unchanged = unchanged and exact
            if same_scope and unchanged:
                limited = any(coverage.get(key) for key in ("byte_budget_exceeded", "file_budget_exceeded", "size_budget_exceeded", "findings_truncated"))
                if limited or state.get("simplify_task", {}).get("overflow"):
                    state["simplify_task"] = {**state.get("simplify_task", {}), "alerted": now_token}
                    note = "Task-local inspection was bounded. Request a deeper scoped review if warranted."
                else:
                    mark_checked(state, now_token)
            else:
                note = "Task changes advanced during inspection; rerun the scoped check before handoff."
    if args.task and before is not None and state.get("simplify_task", {}).get("overflow"):
        note = "Task file budget exceeded; only observed files were inspected. Request a deeper scoped review if needed."
    report = {"status": "dry-run" if args.dry_run else "complete", "mode": mode,
              "candidates": [candidate_report(item) for item in candidates], "outcomes": outcomes, "coverage": coverage,
              "note": note, "cleanup": str(settings.document_paths.get("CLEANUP.md", ""))}
    output(report, args.json)
    if args.launch:
        provider = args.provider or "codex"
        action = (
            "Use the shared simplify skill and recorded findings. Review complex candidates and request explicit approval before each coherent batch; "
            "create the required local checkpoint after approval. Apply only approved, validated changes. Preserve unrelated work and private data.")
        prompt = f"Run a deep Simplify review of {target or project.worktree}. Read project policy and the shared simplify skill. {action}"
        return subprocess.run([provider, prompt], cwd=project.worktree).returncode
    return 1 if any(item["status"] in {"failed", "rolled-back"} for item in outcomes) else 0
