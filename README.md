# AgenticWorkflow

AgenticWorkflow gives AI coding agents shared project memory and a consistent development process. Pick up work in a fresh chat or another provider, coordinate parallel investigations, and recover prior findings, decisions, and validation evidence from the project records.

Install the shared core once and connect Git repositories. Each project controls its own policy, storage, and approvals. Hooks and skills help agents follow the workflow at the appropriate level of effort.

**Status:** Alpha. The core and automated provider adapter tests are available. Live Codex integration has been exercised. Live Claude verification is pending. Treat new hook installations as pilots.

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

Clone AgenticWorkflow to a stable directory and add its launcher to your PATH.

```sh
git clone https://github.com/michaelcollins5601/AgenticWorkflow.git
export PATH="$(pwd)/AgenticWorkflow/bin:$PATH"

agentic-workflow init /path/to/project --dry-run
agentic-workflow init /path/to/project --storage local --providers codex,claude
agentic-workflow doctor /path/to/project
agentic-workflow onboard /path/to/project --provider codex
```

Replace `/path/to/project` with an existing Git checkout. Choose only the provider integrations you use, or specify `--providers none` for a manual workflow. The onboarding command prints a tailored prompt for your assistant. Use `--launch` when you want it to start the selected installed CLI. See [installation and storage choices](docs/installation.md) for mixed/tracked documents, provider integration, project paths and central updates.

## Example: parallel bug investigation

A developer notices intermittent test failures and registers `BUG-01` in `BUGS.md`. Two agents investigate in separate Git worktrees, recording their findings and linking to validation evidence. The next agent reads the relevant task and attempts without needing the original conversations.

After meaningful progress, agents update the same task record. When the fix is completed, they record it in `COMPLETED.md` and close their task binding. Later changes to that record do not trigger alerts for the closed binding. Rebinding the task retrieves current evidence.

See [the workflow guide](docs/workflow.md) for the task lifecycle and [the shared skill](skills/agentic-workflow/SKILL.md) for practical commands.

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

## Contributing

Run the automated suite from the checkout root:

```sh
python3 -B -m unittest discover -s tests
```

See [contribution guidelines](CONTRIBUTING.md) and the [MIT license](LICENSE).
