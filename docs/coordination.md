# Coordinating parallel work

Enable `workflow_features.coordination` in the private profile to receive local advisories about overlapping assignments and edits. The default is off. Sessions using the same private state directory and Git common directory can see each other's claims across providers and linked worktrees. Other computers and clones have separate state.

## How to respond

- **Same assignment.** Check who is handling each part and agree on ownership before editing. Refresh the relevant task entry.
- **Same worktree or shared entry.** Read the current file again. Preserve the other writer's changes and coordinate the next edit. A recognized task register is scoped by the bound task ID, so two different tasks can update separate entries quietly. The tool cannot determine whether an edit stays within its declared entry.
- **Possible merge conflict.** Two worktrees intend to edit the same relative path. Compare scope and agree on the integration order. Their working files are separate.

Binding registers the task, session and current branch. Bind again after switching branches. Recognized write intentions refresh the assignment and record paths before the edit. The guard reports each overlap once per pair of active assignments and scope. Prompt submission and ordinary reads do not scan other worktrees. A failed edit may retain a claim. Opaque commands, external editors and unbound sessions may be invisible.

A completed handoff, explicit release or binding another task in the same worktree ends the claim. An ordinary Stop preserves it. Claims expire after 30 minutes without a refresh and are pruned at the next transaction. Rebind when resuming long-idle work.

The private ledger stores hashed session and worktree identifiers, provider, branch at bind, task, relative paths, timestamps and previously reported overlaps. Claims are advisory. A busy or unavailable ledger leaves existing guard decisions intact. Verify ownership independently whenever the guard cannot see an edit.
