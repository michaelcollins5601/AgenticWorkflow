# Install and connect a project

AgenticWorkflow initially targets macOS Git checkouts with Python 3.10 or newer and Git available. Codex and Claude command-line clients are optional for their corresponding integrations. A project can use the Markdown workflow manually without either provider.

## Install the shared checkout

Use the AgenticWorkflow repository or an authorized mirror. Keep one central checkout at a stable location so its launcher, skill and hooks can be reused by every project. The example uses the project repository URL.

```sh
WORKFLOW_ROOT="$HOME/Developer/AgenticWorkflow"
WORKFLOW_REMOTE="https://github.com/michaelcollins5601/AgenticWorkflow.git"
git clone "$WORKFLOW_REMOTE" "$WORKFLOW_ROOT"
export PATH="$WORKFLOW_ROOT/bin:$PATH"
agentic-workflow --help
```

Use a shell-specific PATH setting if you want the launcher to remain accessible in other terminals. The launcher operates on the shared checkout; an installation does not copy the runtime into each project.

## Connect an existing Git project

Inspect the planned changes first.

```sh
agentic-workflow init /path/to/project --dry-run
```

Choose the document storage model for that project:

| Model | Canonical documents and specs |
|---|---|
| `local` | Private local documents and specs; visible from the project using local ignored links. |
| `git` | Working documents and specs intended for review and sharing through Git. Runtime state is private. |
| `mixed` | Selected documents or specs tracked in Git; remaining documents and runtime state private. |

Example of an explicitly local installation:

```sh
agentic-workflow init /path/to/project --storage local --providers codex,claude
agentic-workflow doctor /path/to/project
```

A mixed example, using illustrative public documents, is:

```sh
agentic-workflow init /path/to/project --storage mixed \
  --shared-docs MISSION.md,ROADMAP.md,ARCHITECTURE.md
```

Only choose files you are authorized to share through Git. This example keeps specifications private. To share specifications through Git, include `specs` among the shared items and keep sensitive evidence in approved private storage. Use `--pr-base` and `--protected-branches` to record the project's actual branch policy; branch names are project-specific.

Use `--providers none` to use the documents and manual skill workflow without provider hooks. The Git integration is controlled separately by `--install-git-hooks` or `--no-install-git-hooks`.

The installer preserves existing project documents and instructions by default. When a root AGENTS.md already exists, use the reported canonical path or explicitly opt into its managed routing block with `--managed-instructions`. Existing local provider hooks are preserved; use `--merge-hooks` to request integration with untracked local configuration. Tracked provider configuration and custom Git hooks require review before any deliberate migration.

The path defaults to the working directory. Use `--display-name` for a project name that differs from its repository name. Local storage is the default for unattended initialization. Interactive setup can collect the choices. Inspect all choices with `agentic-workflow init --help`.

## Local layout and IDE visibility

By default, a project gets a private profile, knowledge storage when needed and runtime state at the following location.

```text
~/.local/share/agentic-workflow/projects/<project-key>/
    profile.json
    knowledge/
    state/
```

The checkout's visible `agentic-workflow/` directory exposes shared Git documents and local links to private documents/specs. The local root instructions route agents to the canonical profile and document paths. Review any managed routing block in a pre-existing tracked policy before staging it because it contains machine-specific paths. Linked worktrees reuse the same project profile and canonical context; task binding is scoped to the actual worktree and provider session. Confirm paths with `doctor`. If automatic skill discovery is unavailable, open the shared skill through `agentic-workflow/skill/SKILL.md` in the project view. Opening the checkout root in an IDE makes these files and root instructions accessible even when private content lives outside Git.

Shared documents may need separate review from the code change. Before committing anything, verify staged content and confirm that local/private paths and data have not been added.

## Onboard the actual project

```sh
agentic-workflow onboard /path/to/project --provider codex
```

This prints a project-specific prompt for the selected assistant to review repository context and prepare the working documents. Add `--launch` from an interactive terminal to launch the corresponding installed CLI. The agent should do discovery before writing and fill the documents from evidence, preserve existing content, and ask only about consequential missing choices. See [the workflow guide](workflow.md).

## Check and update the central version

```sh
agentic-workflow doctor /path/to/project
agentic-workflow update
```

The first command reports project wiring and can be directed to a specific profile using `--profile PATH`. The second previews an update to the central checkout. When you intentionally want the update, use:

```sh
agentic-workflow update --apply
```

The updater tests the candidate in an isolated checkout before a compatible fast-forward of the clean central branch. It preserves project profiles and working documents. Existing projects using the central checkout receive its new executable/skill content on subsequent invocations. Changes to the project configuration or installed integration still need explicit review.

## Pilot and enforcement

Use the exact profile path reported by `doctor`. New profiles store per-provider and Git modes in the following form.

```json
"modes": {
  "codex": "warn",
  "claude": "warn",
  "git": "warn"
}
```

The fragment belongs inside the existing project profile. Review an actual session, including startup, binding before a code edit and recording completed validation, for each enabled provider. Advance an individually verified integration to `enforce` only with the project owner's agreement. Keep other providers in warning mode until verified. Use the actual project branch policy, document paths and spec roots; record confirmed `authorities` and `validation_commands` in the profile where relevant.

To opt into the independent knowledge-handoff pilot, add this field to the existing profile and confirm it with `doctor`.

```json
"knowledge_check": "warn"
```

`off` is the default, including for existing profiles without the field. `warn` provides non-blocking advisories independently of the provider and Git modes. Knowledge enforcement is deferred until pilot behavior has been reviewed. See the [handoff workflow](workflow.md#knowledge-handoff-pilot) and shared skill for the lightweight task and handoff routine.

The profile uses schema version 1 and explicit absolute paths for the repository, knowledge root, document paths, spec roots and private state. Set `pr_base` and `protected_branches` to the agreed branch policy. Configure `private_directories`, `private_names` and `raw_advisory_suffixes` for the project's private-material rules. Use `task_id_pattern` to accommodate the approved task ID format. Keep the actual profile private.

The Git pre-commit check examines staged added, modified, copied, renamed and type-changed files for configured private paths, common credential patterns and machine-local workflow references. Raw file-extension advisories remain warnings. The pre-push check handles protected remote branch updates and deletions. Enforcement checks these supported cases; remote branch policy and broader content review remain important. Opaque tool commands, arbitrary private content, unsupported events and previously pushed material can escape local checks.

## Optional Simplify maintenance

Each new installation provisions the dedicated `CLEANUP.md` register. Mixed storage keeps it private by default; include `CLEANUP.md` in `--shared-docs` to choose Git storage. Existing projects can enable Simplify without reinstalling their other documents or provider hooks.

```sh
agentic-workflow simplify /path/to/project --enable warn --dry-run
agentic-workflow simplify /path/to/project --enable warn
agentic-workflow simplify /path/to/project --deep --dry-run
```

The default is `off`; `warn` provides findings and bounded handoff advisories. Opt into `auto` after reviewing the project's pilot. Simplify uses the existing profile and shared skill; the [maintenance guide](simplify.md) explains storage, candidate handling, and approval/validation boundaries.

## Optional workflow features

New profiles include six disabled switches and an empty validation rule list. Older profiles retain the same defaults without migration. Follow the [feature guide](workflow.md#optional-workflow-features) to pilot one switch at a time. Edit the trusted local profile, preserve unrelated keys and confirm the resulting switches with `agentic-workflow doctor .`. Use a fresh binding after changing features. Existing provider hook commands remain unchanged.
