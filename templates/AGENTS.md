# Project working policy

Keep project context current and concise. Use the canonical document paths recorded by the installed project profile; follow any repository-specific instructions that apply to the files being changed.

## Shared context

At task start, read this policy and scan `BUGS.md` and `DEVELOPMENT.md`. Check relevant entries in the other six context documents and follow their evidence links as needed. Read `CLEANUP.md` when maintenance is relevant.

| File | Purpose |
|---|---|
| AGENTS.md | Working policy |
| MISSION.md | Users, objectives and success criteria |
| ROADMAP.md | Priorities, dependencies and proposed work |
| BUGS.md | Open issues and evidence |
| DEVELOPMENT.md | Active development, ownership and handoff |
| COMPLETED.md | Delivered work and verification |
| INSIGHTS.md | Reusable lessons and principles |
| DECISIONS.md | Recorded decisions, ownership and approval |
| ARCHITECTURE.md | System map and technical references |
| CLEANUP.md | Maintenance findings and validation; review only for relevant maintenance |

Use existing task IDs and check ownership, related work and prior evidence. Register new work with its intended outcome, owner, status, next action and links. Keep one live record per item; link details instead of copying them. Refresh and reconcile records before changing direction or resuming work. Record actual checks, remaining uncertainty and handoffs at completion. Reconcile these documents with relevant changes by every contributor when reviewing or integrating upstream changes. Check the recorded integration revision against current refs, update affected records with source, status and validation, and advance the review checkpoint only for reviewed changes.

When the knowledge-handoff pilot is enabled, record meaningful progress in the bound task entry and completed work under the same ID in COMPLETED.md. Bind significant research or integration with `--knowledge-task`; ordinary read-only questions remain lightweight. Follow the shared skill for advisory findings and optional handoff receipts.

When Simplify is enabled, run the bounded task check after meaningful source changes using the actual bound session and provider. Deep scans require an explicit request. Use the shared `simplify` skill for safe cleanup, reviewed changes, checkpoint commits and risk-appropriate validation.

## Spec-driven development

Use the shared `agentic-workflow` skill to classify changes and follow the features listed at bind. Recover missing decisions and failed approaches before resuming. Keep routine work focused.

| Level | Required workflow |
|---|---|
| 1 | Bounded, understood change. Record outcome and planned check in the task entry. |
| 2 | Ordinary multi-step change. Write a spec with Requirements, Plan and Validation. Seek approval for consequential decisions. |
| 3 | High-impact or sensitive change. Write the same spec and obtain explicit approval from the applicable project authorities before implementation. |

Use the project's approved private or tracked spec location. Bind code work when the local guard is enabled; record actual validation afterwards. Ordinary read-only investigation requires no binding. Use the knowledge-task routine above for significant research when the pilot is enabled. A guard receipt records workflow prerequisites and evidence references; independent review remains necessary where appropriate.

## Project-specific boundaries

Complete this section during onboarding from existing project evidence and owner input. Keep unknowns explicit.

- Decision authorities and approval scope: Unknown.
- Git base, review and merge process: Unknown.
- Data and environment restrictions: Unknown.
- Validation requirements and environments: Unknown.
- Engineering conventions and relevant project-specific skills: Unknown.
