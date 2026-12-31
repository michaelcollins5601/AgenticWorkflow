# Task validation and independent review

These are independent, advisory features. Add only the agreed switches and rules to a trusted external project profile. Existing command hints are never executed. The following example assumes a project with a Python source tree and a unittest suite.

```json
{
  "workflow_features": {"validation": true, "review": true},
  "validation_rules": [
    {
      "id": "unit",
      "prefixes": ["src", "tests"],
      "levels": [1, 2, 3],
      "argv": ["python3", "-m", "unittest", "discover", "-s", "tests"],
      "cwd": ".",
      "timeout": 60,
      "format": "unittest",
      "inputs": ["tests", "pyproject.toml"]
    }
  ]
}
```

Use the actual provider, bound session ID and worktree. A task started before activation, an unsupported edit tool or an unobserved dependency can leave gaps. Inspect the diff and supplement the observed scope with repeated `--path` arguments on each invocation. Paths are literal and relative to the worktree root. The command includes observed write targets even if an edit was attempted but had no effect.

## Select and run

```sh
agentic-workflow validate . --provider codex --session-id "$SESSION_ID"
agentic-workflow validate . --provider codex --session-id "$SESSION_ID" --run
```

Preview the selected IDs first. A covered file matches at least one rule by level and complete path component. The runner takes the union of matches. Review every uncovered file manually. Unknown scope, missing rules and incomplete checks cannot issue a pass. Choose a focused rule for small tasks and broader rules for higher levels.

Run after final edits and Simplify. Only explicit `--run` executes approved argv, directly without shell interpolation. Only run on trusted code in a suitable local environment. Test code inherits the user's access and may change files or contact services. The runner is not a sandbox. Avoid shared data, secrets and deployment commands. Use a single suite per rule, a working directory inside the selected worktree and a timeout of 1–1800 seconds.

Recognized summaries include standard English unittest, pytest, dotnet and vitest output. For other tools, approve a local wrapper returning one JSON object with integer counts, such as `{"passed": 8, "failed": 0, "skipped": 0}`, and use format `json`. A nonzero exit, timeout, skips, missing summary or zero passing tests requires follow-up. Inspect private results and skips. No raw tool output is retained. Exit codes are 0 for a preview or successful verification, 1 for an unverified run, and 2 for invalid inputs or configuration.

Only a complete, unchanged pass records an automated validation reference. The next run reuses it only after comparing task, mutation count, spec, HEAD, selected rules and content fingerprints. Fingerprints cover observed paths, explicit paths and tracked or non-ignored untracked files under the selected prefixes and inputs. Add every relevant test and configuration input. List individual ignored files explicitly when required. Scopes above 4,096 files or 64 MiB and symlinks require manual handling. Do not rely on reuse after changes outside these inputs, such as an interpreter or external database change. Follow the existing manual evidence workflow for independent checks. Record real results and gaps in the canonical task or spec.

## Review significant changes

Level 3 and consequential Level 2 tasks require independent review under this policy. The guard recognizes consequential work using the existing approval-required binding. The author should request a read-only review of the changed scope, requirements, tests and risks by another authorized agent or human. No hook launches reviewers. If unavailable, leave the review pending.

```sh
agentic-workflow review . --provider codex --session-id "$SESSION_ID"
agentic-workflow review . --provider codex --session-id "$SESSION_ID" \
  --reviewer "$INDEPENDENT_REVIEWER" --fingerprint "$REVIEWED_FINGERPRINT" \
  --severity high --disposition open --evidence "$FINDINGS_REFERENCE"
```

Use the first command before review and give its exact fingerprint and paths to the reviewer. Confirm the scope includes all relevant changes. Use the second only after receiving actual evidence. Supply an independent identifier, using provider and session ID for an agent. The tool rejects obvious self-references but cannot authenticate reviewer identity. Use severity `none` with `accepted` for no findings, otherwise `low`, `medium` or `high` with `open` or `resolved`. Report the highest unresolved severity. Keep all findings and their disposition in the existing spec or task evidence, including open high-risk issues after subsequent edits. The private receipt records the latest reference. Rerun the first command before handoff to detect stale reviews. Verify changed scope again after any fix. No review substitutes for project approvals.
