# Simplify maintenance workflow

Simplify is a shared, optional cleanup component. It has its own per-project opt-in and does not alter source, Git or knowledge guard modes. It maintains one project-specific `CLEANUP.md` for actionable findings and decisions, following the installed project's existing document storage policy.

## Configure a project

```sh
agentic-workflow simplify /path/to/project --enable warn --dry-run
agentic-workflow simplify /path/to/project --enable warn
agentic-workflow doctor /path/to/project
```

New installations include a cleanup register. Existing projects receive one when they enable the feature. Local storage keeps canonical content outside Git and links the same document into linked worktrees. Git storage makes it shareable. Mixed storage defaults to private for this register, unless explicitly configured for Git. Existing registered or compatible documents are preserved; reconcile conflicting copies before enabling. The canonical path is authoritative even when a worktree's view is unavailable.

The profile's `simplify` object defaults to off. `warn` reports candidates and missing handoff checks. `auto` authorizes automatic changes only for proven safe candidates under this configuration. Enable auto after the project's pilot and approval. Turning it off stops Simplify checks and cleanup while retaining the register.

The following is an illustrative profile fragment. Each project must establish its own exact protection paths, approved regeneration recipes and targeted validation commands. Paths are normalized, literal, repository-relative file or directory prefixes; regeneration keys are exact paths, not glob patterns. Recipes directly use argv and must accept `{output}` so the verification can regenerate into a disposable location. Only explicitly approved profile commands may be executed, with resource limits. Do not configure shell commands that could modify shared environments or violate the project's policy.

```json
"simplify": {
  "mode": "warn",
  "protected_paths": ["docs/decisions", "research", "migrations"],
  "regenerable_files": {
    "generated/example.txt": ["python3", "/approved/path/generate_example.py", "--output", "{output}"]
  },
  "validation_commands": []
}
```

The source, private data, document and specification paths in the existing profile still apply. Core safety rules protect canonical documents, uncertain user-owned changes, private material, and unsupported or unsafe paths. A generated file is not removed solely because it is ignored or named like a temporary artifact. Configure and confirm any validation commands based on the actual project; risk determines whether a check is required, and a failed or unavailable required check prevents automatic acceptance.

## Normal task completion

The agent uses the actual bound session ID to run the lightweight check before handoff:

```sh
agentic-workflow simplify . --task --session-id "$SESSION_ID" --provider codex
```

Use `claude` for Claude. The Stop advisory checks that the task's meaningful changed files were handled; it does not directly edit files or launch a full repository review. Routine read-only tasks and repeated unchanged handoffs remain quiet. The scan is time/file bounded; large or ambiguous findings are deferred to an explicit deep scan. Review and record cleanup only when it is relevant. If the agent applies cleanup, record applicable validation after the last source change.

## Explicit deep cleanup

```sh
agentic-workflow simplify . --deep --dry-run
agentic-workflow simplify . --deep
agentic-workflow simplify . --deep --launch --provider codex
```

A dry run does not write files. The CLI inventories local evidence and separates safe actions from review candidates. When explicitly enabled in `auto`, it can apply only mechanically supported safe actions, with stale-candidate checks and targeted validation. A review candidate has no authority to delete files until the project owner has approved a coherent change scope. Missing references or passing tests alone do not prove that a function, public interface, generated artifact, or historical document is obsolete. Unsupported language constructs and dynamic reachability remain review candidates.

The `simplify` skill can also be invoked from a supported assistant when the user asks to run Simplify. The agent checks the proposed paths, actual references, scope and project-specific authorities. For any complex cleanup, obtain explicit approval of the exact scope and create a Git checkpoint before modifying files:

```sh
agentic-workflow simplify . --checkpoint --approval-ref "$APPROVAL_REFERENCE" --candidate-id "$CANDIDATE_ID"
```

The checkpoint is local; it requires a clean eligible named branch and does not stage or commit other files. Record the hash and use the normal SDD task/spec for the approved work. Apply only the approved patch and verify affected behavior, including appropriate pre/post regression evidence. On failure, revert only that patch and retain the candidate with its evidence. Unique information, scientific choices, live environments and publishing changes require their applicable project authorities.

## Record concise evidence

Use one canonical `CLEANUP.md` with stable candidate IDs, path/symbol, reason, evidence, risk, status, validation and checkpoint hash where relevant. Preserve untouched rows and other contributor decisions. Keep no-op checks quiet and link substantial validation or research evidence rather than duplicating it. Update the ordinary task record when cleanup belongs to a development task. Do not create a per-worktree copy of the private ledger. The first pilot measures scope, false positives, actual safe changes, applicable validation and added task handoff cost. See the [shared skill](../skills/simplify/SKILL.md).
