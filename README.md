# AgenticWorkflow

A reusable local workflow for AI-assisted software development. It maintains compact project knowledge, a three-level specification process, and optional provider and Git hooks. Install the shared core once and connect existing repositories; every project retains its own policy, storage model and authority.

## What it provides

- **Nine working context documents** — policy, mission, roadmap, open issues, active development, completed work, insights, decisions and architecture.
- **Spec-driven development** — small changes use a lightweight task entry, multi-step work uses a structured spec, and consequential changes follow the project's approval process.
- **One shared skill and runtime** — central updates serve all connected projects without copying core code or overwriting project knowledge.
- **Optional local guard** — Codex and Claude adapters can track task binding, spec requirements, approval references and validation evidence. Git hooks can check staged private-path patterns and protected remote refs.
- **Optional Simplify maintenance** — bounded task checks and explicitly requested deep cleanup with a project-specific `CLEANUP.md`; automatic changes require safe evidence, while complex changes require approval and a Git checkpoint.
- **[Optional workflow features](docs/workflow.md#optional-workflow-features)** — targeted context recovery, parallel work coordination, test selection, code reuse, independent review and knowledge maintenance. Enable each separately in the private project profile.
- **Project onboarding** — read-only repository discovery first, then evidence-based documentation and review with the project owner.

## Quick start

Use a macOS Git checkout with Git and Python 3.10 or newer. Codex and Claude CLI integrations are optional.

Clone the authorized private remote for AgenticWorkflow to a stable central checkout. Add its `bin/` directory to your PATH.

```sh
agentic-workflow init /path/to/project --dry-run
agentic-workflow init /path/to/project --storage local --providers codex,claude
agentic-workflow doctor /path/to/project
agentic-workflow onboard /path/to/project --provider codex
```

The onboarding command prints a tailored prompt for your assistant. Use `--launch` when you want it to start the selected installed CLI. See [installation and storage choices](docs/installation.md) for mixed/tracked documents, provider integration, project paths and central updates.

## Optional project discovery

An explicitly enabled user-level SessionStart hook can offer guided setup when Codex or Claude opens an unconnected Git repository. It records the first eligible encounter by canonical Git common directory, so linked worktrees and providers share one offer. Connected projects and non-Git directories are skipped. The hook adds context only; it performs no repository writes, installs no project workflow and does not block the session. The user decides whether to initialize the project.

```sh
agentic-workflow discovery status
agentic-workflow discovery enable --provider codex --provider claude
agentic-workflow discovery disable --provider claude
```

Choose only the providers you want to integrate. Enabling discovery adds a user-level hook and preserves unrelated settings. Review the new command through the provider's normal trust workflow; status reports the stored opt-in state. Discovery is disabled until explicitly enabled.

## Optional Simplify maintenance

```sh
agentic-workflow simplify . --enable warn
agentic-workflow simplify . --deep --dry-run
```

The feature defaults to off and has its own opt-in. Use the [Simplify guide](docs/simplify.md) and [shared skill](skills/simplify/SKILL.md) for the task handoff, reviewed cleanup and validation workflow.

## Development

Use the [project workflow](docs/workflow.md) and [shared skill](skills/agentic-workflow/SKILL.md). Project-specific policies and decisions live in the project's canonical documents. The reusable template is [SPEC-TEMPLATE.md](templates/SPEC-TEMPLATE.md).

| Level | When | Before code changes |
|---|---|---|
| 1 | Small, understood change | Outcome and planned check in the task entry |
| 2 | Ordinary multi-step change | Structured spec; approval for consequential decisions |
| 3 | High-impact or sensitive change | Structured spec and explicit applicable approval |

A spec has the exact headings `## Requirements`, `## Plan`, and `## Validation`. Record actual checks under `## Validation results`.

## Privacy and reliability

Private or mixed storage keeps designated files outside the repository; local runtime state remains private for every storage model. The installer preserves existing files and reports conflicts. Track only approved shareable information.

New hook profiles start in warning mode. Evaluate real provider sessions and Git checks before intentionally enabling enforcement for a project. Hooks can detect selected actions and patterns through supported events. They do not certify code quality, test results or approvals; independent review and remote branch protection remain applicable. Other agents can use the Markdown workflow manually.

Project-specific data, credentials and private instructions stay in the project or private local storage. This repository contains generic templates and shared tooling.
