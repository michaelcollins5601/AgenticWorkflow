---
name: simplify
description: Inspect changed Git task files or perform an explicitly requested deep Simplify scan, classify cleanup candidates, apply proven-safe cleanup in auto mode, and obtain scoped approval and a checkpoint before complex cleanup. Use in any provider with the shared AgenticWorkflow CLI.
---

# Simplify

Identify unnecessary code, redundant documents, and reproducible generated output. Preserve scientific and business behavior, unique history, private data, staged work, other developers' edits and project-specific policy.

Read the project's canonical `AGENTS.md` and relevant task entry. Use `agentic-workflow doctor .` to confirm the local profile, worktree, Simplify mode and `CLEANUP.md` location. Review `CLEANUP.md` only when doing cleanup or reconciling a finding. The shared skill lives in one central checkout; use the installed CLI rather than copying implementation files.

## Fast task handoff

After meaningful source edits, run the bounded task check using the actual bound provider session ID from the workflow hook:

```sh
agentic-workflow simplify . --task --session-id "$SESSION_ID" --provider codex
```

Use `claude` for Claude. The task scan uses only relevant task changes. Ordinary read-only work needs neither a scan nor a receipt. The hook only issues a lightweight advisory when the scan is missing; the command and agent own all actual changes and verification.

Mode `off` requires no scan, `warn` records evidence and findings without applying cleanup, and `auto` can apply only verified safe candidates. Respect the chosen mode. Avoid broad analysis or full suites merely to decide on trivial cleanup. Defer anything the bounded check cannot prove to a separately requested deep scan. If cleanup changes source, rerun the appropriate checks and record actual validation and task handoff after it.

## On-demand deep scan

A deep scan is initiated only by explicit request. The command has a no-write preview:

```sh
agentic-workflow simplify . --deep --dry-run
agentic-workflow simplify . --deep
```

Use the same project profile and selected worktree; optionally narrow the path. Provider-neutral manual assessment is supported. When an installed agent is requested, `--deep --launch --provider codex` or `--provider claude` starts the provider-specific review. Existing profiles can enable maintenance with `agentic-workflow simplify . --enable warn` and subsequently opt into `--enable auto` after reviewing evidence. `--enable off` disables automatic cleanup and task reminders.

Check candidate IDs, paths, rationale, risk, source digests and relevant references. Deterministic checks can produce safe candidates and review leads; the absence of a reference or a compiler warning alone is insufficient proof. Python dynamic references, C# reflection, JavaScript dynamic imports, public surfaces, fallbacks, test/fixture dependencies and unique decisions all require care. Protect project-specific paths and never automatically delete research data, migration records, private documents, or canonical knowledge.

A safe duplicate document maintains one identical canonical copy and all inbound references; unique information requires approval. Generated files require an approved regeneration recipe and independent byte comparison. If proof or a required check is missing, keep the candidate for review. Passing tests alone does not establish that a candidate is safe.

## Complex cleanup

Group related review findings by a coherent task, present the exact paths and proposed change, its evidence and dependencies, expected behavior, appropriate validation, and recovery plan. Obtain explicit user approval and any applicable scientific/architectural approval for that exact scope. Recheck the candidate and branch state immediately before the approved change. Preserve earlier uncommitted and private work; use a separate clean local task branch/worktree for the approved complex change if needed.

Before applying the complex cleanup, create the required checkpoint commit (an empty commit is allowed on an already-clean branch):

```sh
agentic-workflow simplify . --checkpoint --approval-ref "$APPROVAL_REFERENCE" --candidate-id "$CANDIDATE_ID"
```

Repeat `--candidate-id` for each approved related candidate. This command creates a local Git checkpoint only after confirming the eligible branch and clean worktree. Record its returned hash. Keep the normal SDD task/spec binding and approval references where applicable. Do not create a checkpoint on a protected branch, bulk-stage other work, bypass Git hooks, force-push, or perform a broad reset/clean. Apply only the reviewed patch; compare before/after behavior and rerun relevant validation. If validation fails, undo only the cleanup patch and retain the finding with the failure evidence.

Record meaningful decisions and actual validation in the one canonical `CLEANUP.md` register and relevant existing task record. Review leads remain open until evidence, implementation and validation support closure. Do not report a cleanup as completed merely because it was proposed. See [the shared Simplify guide](../../docs/simplify.md).
