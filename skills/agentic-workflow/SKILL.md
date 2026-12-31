---
name: agentic-workflow
description: Onboard an existing Git project into the shared working documents, or classify and guide its spec-driven code changes. Use for repository onboarding, resuming registered work, or preparing development with project-specific decisions and validation.
---

# Agentic Workflow

Read the installed project's root instructions and canonical profile. The `agentic-workflow doctor` command can identify the profile, document paths and local integration. Respect repository-specific rules and authority; the shared workflow adds coordination and spec practices.

## Onboard a project

1. Discover the selected repository, its worktrees, branch, remote references and uncommitted work using read-only inspection. Review applicable AGENTS/CLAUDE instructions, README, contribution and security policy, existing decisions, roadmap, issue records, architecture and CI/test configuration.
2. Map the nine working context documents and the optional maintenance register to existing sources. Identify overlaps, contradictions, unknown authorities and privacy boundaries. Verify project scope, branch conventions and validation from evidence; distinguish existing rules, proposed choices and open questions.
3. Ask only for consequential missing choices, such as approval owners, shared/private storage, product priorities and conflicting policies that evidence cannot resolve. Explain the tradeoff. Preserve existing content and record unverified claims as unknown.
4. Populate or update the canonical files only within the user's approved onboarding scope, retaining existing task IDs and source links. Leave existing instructions, production code, credentials and private data in place. Review the result with the user.

Use the central [workflow guide](../../docs/workflow.md) for detailed onboarding and project policy boundaries.

## Start and continue a development task

Read the canonical AGENTS.md and scan BUGS.md and DEVELOPMENT.md. Load relevant entries from MISSION, ROADMAP, COMPLETED, INSIGHTS, DECISIONS and ARCHITECTURE. Reuse an existing task ID and confirm ownership, branch and worktree. Match the profile's task ID convention; if legacy IDs need another pattern, reconcile it with the owner before adjusting the project profile. Register the outcome, next action and known evidence in the appropriate canonical record. Compare the recorded integration revision with the latest known central ref; after fetch or integration review relevant incoming commits and PRs from all contributors and reconcile affected documents. Record sources, actual status and gaps, and advance the review checkpoint only across reviewed changes.

Choose one level before code edits.

- **Level 1** — Bounded, understood change. Record the intended outcome and planned check in the task entry.
- **Level 2** — Ordinary multi-step work. Write a compact Markdown spec with exact headings `## Requirements`, `## Plan`, `## Validation`. Obtain actual approval when a consequential choice requires it.
- **Level 3** — High-impact scientific, architectural, behavioral, security or data-sensitive work. Write the same spec and obtain explicit approval from the relevant project authorities before implementation.

Use [the central spec template](../../templates/SPEC-TEMPLATE.md), placing it under a configured spec root. Keep private evidence local. A spec can use the existing shared Git documentation workflow when the project permits it. Keep validation results in the separate `## Validation results` section.

Reuse relevant available skills and the project's own build, test, review and validation practices. Ordinary read-only questions need no binding. For significant research or integration work, bind the existing task with `--knowledge-task` when the knowledge pilot is enabled and record useful findings in its canonical entry.

## Provider guard

For a configured Codex or Claude session, use the **actual hook-provided session ID**, selected worktree, exact provider and canonical absolute profile path. The guard runs from the central checkout; use its actual installation path. Replace example placeholders below.

```sh
python3 "$WORKFLOW_ROOT/agentic_workflow/guard.py" --profile "$PROFILE" bind \
  --session-id "$SESSION_ID" --cwd "$WORKTREE" --provider codex \
  --task-id "$TASK_ID" --level 1
```

Use `--provider claude` for Claude. For levels 2/3 select the appropriate level and pass `--spec "$SPEC"`. Add `--approval-required` for Level 3 or a consequential Level 2 decision. Supply `--approval-ref "$APPROVAL_REFERENCE"` only after the actual approval. The guard binds approval to the Requirements, Plan and Validation sections; rebind when those sections change and obtain fresh approval where required. A separate validation-results entry can be updated during execution.

When checking state, use `status` with the same profile, session, worktree and provider. If the hook is still in warning mode, follow the process and use its observations to assess coverage before enforcement. Other agents can apply the workflow manually without provider-specific integration.

After actual validation, record evidence using the same profile and task binding:

```sh
python3 "$WORKFLOW_ROOT/agentic_workflow/guard.py" --profile "$PROFILE" record-validation \
  --session-id "$SESSION_ID" --cwd "$WORKTREE" --provider codex \
  --evidence "$ACTUAL_VALIDATION_REFERENCE"
```

Record actual commands, results, revision, environment, skipped checks and uncertainty in the task/spec. A receipt records an evidence reference; independent review or scientific acceptance still depends on applicable results and authority. On completion update the original record and COMPLETED.md, preserving unresolved questions. Keep policy in AGENTS.md, decisions in DECISIONS.md, durable insights in INSIGHTS.md and live progress in the task record.

## Knowledge handoff

When `knowledge_check` is `warn`, the guard compares the bound task's working-document content at handoff. Record a meaningful update in its BUGS.md or DEVELOPMENT.md entry after recognized source edits and during significant bound research or integration work. On completion, update that entry and the matching task ID in COMPLETED.md. Update other documents only as warranted by the work.

For significant work without expected source edits, add `--knowledge-task` to the binding command above. For an optional progress update that also changes INSIGHTS.md, run the following command.

```sh
python3 "$WORKFLOW_ROOT/agentic_workflow/guard.py" --profile "$PROFILE" record-handoff \
  --session-id "$SESSION_ID" --cwd "$WORKTREE" --provider codex \
  --status progress --document INSIGHTS.md
```

Use `progress` or `blocked` to keep the task active. After final checks and register updates, run the same command with `--status completed`, even when the pilot is off. Resolve any incomplete handoff. Accepted completion ends task reminders and recovery for this binding. Bind the task again to return with current evidence and applicable approvals.

Repeat `--document` for relevant additional documents, or omit it when only the task's usual records need an update. The pilot is advisory, including when provider code enforcement is enabled. Review any reported missing content or stale integration checkpoint and update it truthfully. See [knowledge handoff coverage](../../docs/workflow.md#knowledge-handoff-pilot).

## Simplify maintenance

Use the shared [Simplify skill](../simplify/SKILL.md) for an explicit maintenance request. When Simplify is opted in, finish meaningful source-edit tasks with the bounded `agentic-workflow simplify . --task --session-id "$SESSION_ID" --provider codex` check (use the actual provider). Read `CLEANUP.md` only when cleanup is relevant. A fast task check remains scoped to the task; a deep scan requires an explicit request and complex cleanup requires scoped approval and a pre-change Git checkpoint. Revalidate after actual simplification changes before recording final task validation and handoff.

## Optional workflow features

Use only the switches enabled in the project's `workflow_features` profile. Routine questions need no new commands. Preserve the startup policy and document map. Keep detailed evidence in the existing task or spec.

- **Recovery.** On continuation check the objective, constraints, superseding decisions, failed approaches, changed evidence and next safe action. Read only missing records and original sources that affect the decision. Ask for a manual refresh with `guard.py resume` using the usual profile, provider, working directory and session ID if context is missing after compaction. Resolve conflicting evidence before the affected decision.
- **Coordination.** Check overlapping task and file notices. Confirm the other writer's intent and reconcile changes before saving. A branch overlap can require a later merge. Release an abandoned assignment with `guard.py release` using the same session arguments.
- **Validation.** After Simplify select checks with `agentic-workflow validate . --session-id "$SESSION_ID" --provider codex`. Substitute the actual provider throughout. Inspect the coverage and add `--run` for approved local commands. Record actual results and gaps. Revalidate changed code and keep incomplete or skipped checks visible.
- **Independent review.** For Level 3 and consequential Level 2, run `agentic-workflow review . --session-id "$SESSION_ID" --provider codex` to inspect scope. Request a permitted independent, read-only review against requirements, diff, tests and risks. Record actual findings and disposition using the command's evidence options. Check fixes against the current fingerprint. Leave unavailable reviews pending. Never treat a review as approval.
- **Maintenance.** Reconcile flagged records with their sources. Use `agentic-workflow knowledge check . --changed --session-id "$SESSION_ID" --provider codex` to inspect the current task explicitly. Reserve `--full` for a requested audit. See [coverage and limits](../../docs/maintenance.md).

## Reuse before implementation

When `workflow_features.reuse` is enabled, skip extra searches for a typo or routine local fix. Before introducing a helper or replacing an algorithm, inspect the nearest callers, existing interfaces, relevant tests and rejected approaches. Expand the search only while compatibility or ownership remains uncertain. Extend an existing implementation when its behavior fits. Keep similar names with different contracts separate. Capture a material decision in the existing Plan section before approval, linking the evidence. No additional form or repository-wide scan is required.
