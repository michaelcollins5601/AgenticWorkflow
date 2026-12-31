# Knowledge maintenance and reuse

Set `workflow_features.maintenance` to `true` in the private profile to enable read-only advisories. Bind a task to the selected worktree. At handoff the guard compares file metadata first, then rechecks affected task records only when a monitored register changed. Unbound sessions have no maintenance work. The independent knowledge handoff pilot, approval and validation gates keep their existing modes.

To inspect the bound task since binding, use the same provider, worktree and session. Run a full audit only on request.

```sh
agentic-workflow knowledge check . --changed --provider codex --session-id "$SESSION_ID"
agentic-workflow knowledge check . --full
```

The commands do not mark findings as resolved or modify files. Findings are advisory. A configuration error or missing binding returns a nonzero status.

| Inspection | Scope |
|---|---|
| Changed | Exact task ID in BUGS, DEVELOPMENT, COMPLETED and DECISIONS. A matching ID in an earlier completion milestone alone does not close an active task. |
| Full | Canonical Markdown files configured for the selected project, excluding hidden comments and fenced examples. |
| Links | Inline local targets inside the approved roots. Anchor checks are approximate and cover documents in the inspection. External URLs are never fetched. |
| Review checkpoint | The explicit audit compares a recorded revision with the known local origin ref. It never fetches or advances the checkpoint. |

Check each report against the named source and task. An uncertain authorship message indicates a changed task without a matching observed write. The guard pairs pre-tool and post-tool events by provider, session and tool call ID (or a fingerprint of the input for older providers). It compares canonical document metadata before and after opaque calls, including shell scripts and dynamic Python or JavaScript edits. It retains metadata and fingerprints locally. An unmatched, duplicate or expired post-tool event cannot claim a change. Overlapping calls from different sessions leave affected changes uncertain, as do prior external edits outside a continuous sequence of observed writes. Even a matching write cannot establish the actual author of an unhooked process that edits a file during the same interval.

Diagnostic baselines are shared by provider, session, task and canonical document path. Knowledge-root and worktree bindings therefore report changes to the same physical register once. Repository-backed documents in separate worktrees retain their individual baselines. Recovery of decision sections also accounts for which bug and development registers link to them. Source validation, specification and approval state remain worktree-specific.

Reconcile concurrent edits before accepting the handoff. Multiple explicit statuses can represent legitimate history. Review superseded decisions and preserve the original evidence. No check infers project approval from prose.

The installed tool matcher now also accepts names with the `functions.` prefix. Existing managed hooks can be refreshed using the project init command with `--merge-hooks`. The exact previous managed matcher is replaced in place. Custom and tracked definitions retain the existing manual reconciliation behavior. A provider that omits relevant hook events or runs asynchronous writes after its post-tool event may still leave changes uncertain.

The reader caps each document at 1 MiB and inspects up to 48 links per handoff or 2,048 in a full audit. Treat incomplete checks as unknown. Reports are leads for review. No automatic correction, deletion or remote access occurs.

The separate `workflow_features.reuse` switch enables a [skill procedure](../skills/agentic-workflow/SKILL.md#reuse-before-implementation) before meaningful new code. It requires no scanner. For a new date parser, look for a tested implementation accepting the same timezone rules. If two similarly named parsers intentionally apply different timezone semantics, preserve their contracts. Before replacing an algorithm, check the earlier evidence and change only the behavior supported by the current requirements.
