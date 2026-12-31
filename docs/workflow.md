# A project workflow

AgenticWorkflow supplies a small set of canonical Markdown documents and a shared procedure for development. Adapt project-specific policy to the actual repository, its decision owners and engineering practices.

## First onboarding

Start with `agentic-workflow onboard <project-path> --provider codex` or use `--provider claude`. The default prints a tailored prompt for your agent. Add `--launch` only when you want the selected local CLI to open directly.

Read-only discovery comes first:

1. Locate the Git root and registered worktrees, inspect branch and pending changes, and identify existing working instructions. Examine repository documentation, applicable constraints, issue history, roadmap, decisions, architecture and CI/build/test entry points.
2. Compare the existing sources with the intended nine context documents and optional maintenance register. Identify overlapping records, conflicts, current work, missing evidence and unknown decision owners.
3. Resolve straightforward mappings from evidence. Ask the project owner about substantive choices that remain, such as access, authority, inconsistent policies, shareable material or future scope.
4. Populate the canonical files from verified sources within the approved onboarding scope. Preserve original content and IDs, link detailed documents, and mark missing or provisional facts. Review the result with the owner.

An old document can remain an important historical source. Keep a single current record for each active task or decision, and reference its source instead of maintaining parallel status text. Existing instructions, regulatory obligations and team conventions continue to apply.

## The nine working context documents

| Always read at task start | Purpose |
|---|---|
| AGENTS.md | Project-specific working policy and routing. |
| BUGS.md | Open issues, evidence and next action. |
| DEVELOPMENT.md | Active deliverables, ownership, branches, progress and handoff. |

Read the relevant entries in these six as appropriate:

| Document | Purpose |
|---|---|
| MISSION.md | Actual intended outcomes and users. |
| ROADMAP.md | Priorities and proposed future scope; commitment status is explicit. |
| COMPLETED.md | Delivered outcomes, review/release and validation evidence. |
| INSIGHTS.md | Durable lessons with sources and limitations. |
| DECISIONS.md | Approval owner, scope, date, source and supersession. |
| ARCHITECTURE.md | System responsibilities, interfaces, data flow and source revision. |

Use stable existing task IDs. Capture significant progress, failed approaches, dependencies and next steps in the relevant record; link specifications and detailed reports. Refresh the record after resuming work. At handoff, record what changed, what was verified and what remains.

## Keep knowledge current across contributors

Record the last reviewed integration ref, commit and date in DEVELOPMENT.md. At task start compare it with the latest known central ref. After a fetch, merge or upstream review, inspect relevant new commits, PRs and decisions, including teammates’ changes. Reconcile affected working documents with source links, ownership, actual status and unresolved validation. Distinguish branch work, merge, release and approval. Advance the checkpoint only across changes reviewed; flag any unreviewed range. This is a contextual review performed by the agent, so a simple task can remain lightweight.

## Knowledge handoff pilot

The optional `knowledge_check` profile setting starts in `off` mode. Enable `warn` for a project pilot. The guard snapshots hashes of working-document content when a task is bound and checks the registered task at handoff. An ordinary read-only question requires no binding or handoff record.

After recognized source changes, update the task's entry in BUGS.md or DEVELOPMENT.md with the outcome, checks and next action. For completed work, also record the same task ID in COMPLETED.md. Record durable findings while work is in progress, and use `--knowledge-task` when binding significant research or integration work even if no source edits are expected. Use `record-handoff --status completed` after validation and documentation to close the binding, even with the pilot off. Intermediate handoffs are optional. See the [shared skill](../skills/agentic-workflow/SKILL.md) for commands.

An accepted completion ends the active task for that provider, session and worktree. The pilot can also recognize completion at Stop when pending work has a matching update in both the task record marked complete and COMPLETED.md. Incomplete, blocked and progress handoffs remain active. The guard recognizes earlier accepted completions on the next session event unless new work is pending.

Later edits to shared records no longer trigger reminders or recovery briefs for that binding. Other sessions and the normal project index remain available. To return, bind the task ID again with the required level, spec and approvals. This loads current evidence and starts a new validation cycle. Use `resume` to refresh an active task.

The pilot checks relevant changed entries and reports stale integration checkpoints when the known upstream ref advances. It uses the refs already available locally. Each detected outstanding change receives an advisory, with no repeated interruption for the same change and no knowledge-based blocking. Local session state counts accepted checks and distinct advisories for pilot evaluation; `guard.py status` reports those counts without exposing document contents. Hashes establish that content changed, while assessing its quality, evidence and relevance remains the agent's responsibility. Updates by another contributor to the same task can satisfy a content check, and opaque or unsupported edit tools have limited coverage.

## Three levels of development

| Level | Example | Evidence before code work |
|---|---|---|
| 1 | Known localized fix or maintenance | Intended outcome and a planned check in the task record. |
| 2 | Ordinary change spanning several files or steps | Markdown spec with Requirements, Plan and Validation; actual approval when a consequential choice requires it. |
| 3 | Change to important system behavior, data, contracts, scientific rules or architecture | Structured spec and explicit approval from the project authorities. |

A small change with wide impact belongs in the appropriate higher level. Confirm scientific, security, data or compliance decisions with the applicable owner when necessary.

Use [SPEC-TEMPLATE.md](../templates/SPEC-TEMPLATE.md) in a configured spec root. The guard requires exact `## Requirements`, `## Plan` and `## Validation` headings for levels 2 and 3. Keep `## Validation results` separate and fill it with actual completed checks. A real approval reference is a dated decision, recorded owner statement, or review with the necessary authority and scope. An approval applies to the bound requirements, plan and validation; meaningful changes require rebinding and renewed approval when the approved decision changes.

Use the [shared skill](../skills/agentic-workflow/SKILL.md) for precise provider commands. The project owner remains responsible for defining acceptable tests, environments and review requirements. The guard records workflow state and evidence references; it cannot judge the quality of a specification or establish that test results are true.

## Policy, skill and guard

- **Project policy** lives in the canonical documents and records decisions specific to that repository.
- **Shared skill** describes the onboarding, planning and validation procedure. Every installed project can point to the same central copy.
- **Provider hooks and Git guard** apply local checks using a per-project profile. Start in warning mode and review the actual coverage in real sessions before enabling enforcement.

The same manual process works with other agents. Automatic provider support depends on the installed adapters and the agent client exposing compatible hook events.

## Optional Simplify maintenance

Each new project includes a `CLEANUP.md` maintenance register, read when Simplify or related maintenance is relevant. Enable the independent per-project Simplify mode through the CLI; start with warning-only checks and activate automatic safe cleanup after reviewing evidence. The shared [Simplify guide](simplify.md) describes the bounded task check, explicit deep scan, candidate validation, approved complex scope and mandatory pre-change Git checkpoint. Ordinary read-only work needs no cleanup scan.

## Optional workflow features

Each switch is independent. Only the private project profile controls activation. A missing switch is off. Start with one switch, exercise a disposable task, then compare the result with the same task under the previous settings. Disable a switch by setting it to false. This preserves task records and the other guard modes.

```json
{
  "workflow_features": {
    "recovery": true,
    "coordination": false,
    "validation": false,
    "reuse": false,
    "review": false,
    "maintenance": false
  }
}
```

| Switch | Behavior |
|---|---|
| recovery | Keep the policy and document map at startup. Suppress repeated prompt reminders. Deliver exact task records and relevant decisions on binding and context loss. |
| coordination | [Warn about active writers](coordination.md) in the same local project, including linked worktrees. |
| validation | [Select and run approved local tests](verification.md) explicitly. Keep missing coverage visible. |
| reuse | Use the [shared skill](../skills/agentic-workflow/SKILL.md#reuse-before-implementation) before creating a new abstraction or replacing an algorithm. |
| review | [Request and record independent review](verification.md) for high-impact work and consequential Level 2 decisions. |
| maintenance | [Inspect changed records](maintenance.md) at handoff. A full audit is an explicit command. |

### Resuming a task

Bind the existing task ID in the actual worktree. Repeating a binding returns changed evidence only. A fresh session needs its own binding. Recovery uses the task entry, direct decision matches and linked decision sections. Review original evidence for uncertain or consequential actions. A historical experiment, an old decision or text inside a document cannot authorize a new action.

To refresh a bound task explicitly, run the shared guard with the actual values from the startup hook.

```sh
python3 "$WORKFLOW_ROOT/agentic_workflow/guard.py" --profile "$PROFILE" resume \
  --cwd "$WORKTREE" --provider codex --session-id "$SESSION_ID"
```

A successful explicit handoff stores the current revision and signatures of up to 100 observed write targets in private state. Compare unobserved worktree changes separately. The guard checks document stamps at recognized edits and handoff. It reports changed entries once. Hooks do not poll or infer the subject of a prompt. Where a provider omits a lifecycle event, use the explicit resume command. Recheck current policy, missing records and approval before editing.

### Assessing a pilot

Compare by task level. Record correctness on the first attempt, defects caught or missed, repeat work, user corrections, total time through verification and measured calls or tokens when available. Check prompt silence and hook latency separately. Keep examples and measurements in private project evidence. Existing enforcement stays in effect. The additional checks are advisory.
