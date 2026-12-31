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

Check each report against the named source and task. An uncertain authorship message indicates a changed task without a matching observed write. Opaque tools and other sessions can both cause this. Even a matching write cannot establish the actual author. Reconcile concurrent edits before accepting the handoff. Multiple explicit statuses can represent legitimate history. Review superseded decisions and preserve the original evidence. No check infers project approval from prose.

The reader caps each document at 1 MiB and inspects up to 48 links per handoff or 2,048 in a full audit. Treat incomplete checks as unknown. Reports are leads for review. No automatic correction, deletion or remote access occurs.

The separate `workflow_features.reuse` switch enables a [skill procedure](../skills/agentic-workflow/SKILL.md#reuse-before-implementation) before meaningful new code. It requires no scanner. For a new date parser, look for a tested implementation accepting the same timezone rules. If two similarly named parsers intentionally apply different timezone semantics, preserve their contracts. Before replacing an algorithm, check the earlier evidence and change only the behavior supported by the current requirements.
