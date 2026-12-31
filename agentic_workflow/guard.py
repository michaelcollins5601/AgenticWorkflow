#!/usr/bin/env python3
"""Local Workflow task/spec guard. Hooks only inspect metadata and never execute tool input."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentic_workflow.profile import Profile, Scope, Scopes, PROVIDERS, absolute, git, inside


EVENTS = ("SessionStart", "SubagentStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "PreCompact")
READ_COMMANDS = {"cat", "head", "tail", "ls", "pwd", "rg", "grep", "find", "wc", "stat", "file", "diff", "cmp", "which", "type", "realpath", "printf", "echo", "true", "git"}
READ_GIT = {"status", "diff", "log", "show", "rev-parse", "ls-files", "ls-tree", "branch", "worktree", "remote"}


def session_id(value: str) -> str:
    if not value or len(value) > 240 or any(ord(char) < 32 for char in value):
        raise ValueError("A valid provider session ID is required.")
    return value


def read_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Session state is invalid.")
    return data


def write_state(path: Path, data: dict[str, Any]) -> None:
    fd, temp = tempfile.mkstemp(prefix="session-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, indent=2)
            output.write("\n")
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def completed(data: dict[str, Any]) -> bool:
    """Recognize accepted handoffs, including sessions saved before automatic closure."""
    handoff = data.get("knowledge_handoff", {})
    return (bool(data.get("task_id")) and handoff.get("last_status") == "completed"
            and not any(handoff.get(key) for key in ("requested_status", "significant_pending", "source_before")))


def close_task(settings: Profile, data: dict[str, Any]) -> list[str]:
    """Retire the binding without carrying authorization or task diagnostics into later work."""
    warnings = []
    if data.get("coordination"):
        from agentic_workflow import coordination
        warnings = coordination.release(settings, data)
    receipt = {key: data.get(key) for key in ("task_id", "level", "validation_ref", "approval_required",
                                              "approval_ref", "approved_digest")}
    receipt["documents"] = data.get("knowledge_handoff", {}).get("last_documents", [])
    retained = {key: data[key] for key in ("knowledge_stats", "linked_scopes", "knowledge_sync",
                                         "knowledge_upstream_warned") if key in data}
    data.clear()
    data.update(retained, last_completion=receipt)
    return warnings


class Sessions:
    def __init__(self, settings: Profile, scope: Scope, identifier: str) -> None:
        self.settings = settings
        self.directory = settings.state_dir
        self.scope = scope
        self.identifier = session_id(identifier)
        if settings.state_key_version == 1:
            # Explicit migration of a previous dedicated private session store.
            identity = f"{scope.directory}\0{identifier}"
        else:
            identity = f"{settings.project_id}\0{settings.repo}\0{settings.root}\0{scope.directory}\0{identifier}"
        self.key = hashlib.sha256(identity.encode()).hexdigest()

    def path(self, provider: str) -> Path:
        return self.directory / f"{self.key}-{provider}.json"

    def active_snapshot(self, path: Path) -> dict[str, Any]:
        """Read-only commands must ignore old completions without migrating state on disk."""
        data = read_state(path)
        return {} if completed(data) else data

    def document_actor(self, provider):
        from agentic_workflow.document_tracking import actor_id
        return actor_id(self.settings, provider, self.identifier)

    def load_documents(self, data, provider):
        if any(self.settings.workflow_features.get(feature) for feature in ("maintenance", "recovery")):
            from agentic_workflow.document_tracking import load_shared
            load_shared(self.settings, self.scope, data, self.document_actor(provider))

    @contextmanager
    def state(self, provider: str | None, *, event: bool = False):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.directory / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            neutral = self.path("pending")
            if event:
                assert provider is not None
                path = self.path(provider)
                if not path.exists() and neutral.exists():
                    os.replace(neutral, path)
            elif provider:
                path = self.path(provider)
                if not path.exists() and neutral.exists():
                    os.replace(neutral, path)
            else:
                existing = [self.path(name) for name in PROVIDERS if self.path(name).exists()]
                if len(existing) > 1:
                    raise ValueError("More than one provider uses this session ID. Pass --provider.")
                path = existing[0] if existing else neutral
            data = read_state(path)
            previous = dict(data)
            storage_provider = path.stem.rsplit("-", 1)[-1]
            self.storage_provider = storage_provider
            if completed(data):
                close_task(self.settings, data)
            self.load_documents(data, storage_provider)
            yield data
            if any(self.settings.workflow_features.get(feature) for feature in ("maintenance", "recovery")):
                from agentic_workflow.document_tracking import save_shared
                save_shared(self.settings, self.scope, data, self.document_actor(storage_provider))
                data.pop("_document_writes", None)
            if data != previous:
                write_state(path, data)


def inspect_spec(path: Path) -> tuple[str | None, list[str]]:
    if path.suffix.lower() != ".md" or not path.is_file():
        return None, ["A Markdown specification is required."]
    try:
        if path.stat().st_size > 1024 * 1024:
            return None, ["The specification exceeds the 1 MiB inspection limit."]
        content = path.read_bytes()
        text = content.decode("utf-8")
    except (OSError, UnicodeError):
        return None, ["The specification could not be read as UTF-8 Markdown."]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    required = {"requirements", "plan", "validation"}
    sections: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    fence: str | None = None
    for line in text.splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})(.*)$", line)
        if marker:
            if fence is None:
                fence = marker.group(1)
            elif marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence) and not marker.group(2).strip():
                fence = None
            if current is not None:
                current.append(line)
            continue
        heading = re.match(r"^(#{1,2})\s+(.+?)\s*#*\s*$", line) if fence is None else None
        if heading:
            name = heading.group(2).strip().casefold()
            current = [line] if heading.group(1) == "##" and name in required else None
            if current is not None:
                sections.append((name, current))
        elif current is not None:
            current.append(line)
    missing = []
    for name in ("Requirements", "Plan", "Validation"):
        matching = [lines for key, lines in sections if key == name.casefold()]
        if len(matching) > 1:
            missing.append(f"Duplicate ## {name} sections.")
        elif not matching or not any(any(character.isalnum() for character in line)
                                     for line in matching[0][1:] if not re.match(r"^\s*(`{3,}|~{3,})", line)):
            missing.append(f"Missing or empty ## {name} section.")
    # Scope approval to the three prerequisite sections. Blank separators between headings
    # are not part of the approved content; other lines, including fenced code, are exact.
    chunks = []
    for _, lines in sections:
        while len(lines) > 1 and not lines[-1].strip():
            lines.pop()
        chunks.append("\n".join(lines))
    digest = hashlib.sha256("\0".join(chunks).encode("utf-8")).hexdigest()
    return digest, missing


def spec_path(value: str, cwd: Path, scope: Scope, scopes: Scopes) -> Path:
    path = Path(value).expanduser()
    path = (cwd / path if not path.is_absolute() else path).resolve()
    profile = scopes.settings
    found = scopes.find(path)
    allowed = path in profile.document_paths.values()
    for root in profile.spec_roots:
        if inside(root, profile.repo):
            if scope.repository:
                mapped = (scope.directory / root.relative_to(profile.repo)).resolve()
                if inside(mapped, scope.directory) and inside(path, mapped):
                    allowed = True
        elif inside(root, profile.root) and inside(path, root):
            allowed = True
    if found is None or not allowed or path.suffix.lower() != ".md":
        raise ValueError("Specification must be Markdown in a configured specification root or canonical document path.")
    # A registered but different worktree is not an implicit source of specifications.
    if found.repository and found != scope and path not in profile.document_paths.values():
        raise ValueError("Specification belongs to a different worktree.")
    return path


def validate_binding(data: dict[str, Any], scope: Scope, scopes: Scopes) -> tuple[str | None, list[str]]:
    task = data.get("task_id")
    if not isinstance(task, str) or len(task) > 128 or not scopes.settings.task_id_pattern.fullmatch(task):
        return None, ["No task is bound to this session and worktree. Bind a task ID and level first."]
    level = data.get("level")
    if level == 1:
        return None, []
    if level not in (2, 3):
        return None, ["The bound task has no valid SDD level."]
    if not data.get("spec"):
        return None, ["Bind a Markdown specification before editing source."]
    try:
        path = spec_path(data["spec"], scope.directory, scope, scopes)
    except ValueError as error:
        return None, [str(error)]
    digest, problems = inspect_spec(path)
    if level == 3 or data.get("approval_required"):
        if not data.get("approval_ref") or not digest or data.get("approved_digest") != digest:
            problems.append("Current specification requires recorded approval. Bind its documented approval reference after approval.")
    return digest, problems


def source_target(path: Path, scope: Scope, profile: Profile) -> bool:
    if not scope.repository or not inside(path, scope.directory) or path == scope.directory:
        return False
    relative = path.relative_to(scope.directory)
    if path in profile.document_paths.values():
        return False
    if path.suffix.lower() == ".md" and any(inside(root, profile.repo) and inside(path, scope.directory / root.relative_to(profile.repo))
                                             for root in profile.spec_roots):
        return False
    if relative.parts[0] == ".git" or any(inside(relative, Path(directory)) for directory in profile.source_excluded_dirs):
        return False
    candidate = path.suffix.lower() in profile.source_extensions or path.name in {"Dockerfile", "Makefile", "Jenkinsfile"}
    if not candidate:
        return False
    if not profile.source_dirs or len(relative.parts) == 1 or any(inside(relative, Path(directory)) for directory in profile.source_dirs):
        return True
    return git(scope.directory, "ls-files", "--error-unmatch", "--", str(relative)) is not None


def plain_path(value: Any, cwd: Path) -> Path | None:
    if not isinstance(value, str) or not value or any(ch in value for ch in "$`\n\r*?{}[]") or value.startswith("-"):
        return None
    path = Path(value).expanduser()
    return (cwd / path if not path.is_absolute() else path).resolve()


def patch_targets(text: str, cwd: Path) -> list[Path]:
    paths = []
    for line in text.splitlines():
        match = re.match(r"^\*\*\* (?:Add File|Update File|Delete File|Move to):\s*(.+?)\s*$", line)
        if match:
            path = plain_path(match.group(1), cwd)
            if path:
                paths.append(path)
    return paths


def shell_word(token: str) -> str:
    try:
        words = shlex.split(token)
    except ValueError:
        return ""
    return words[0] if len(words) == 1 else ""


def shell_targets(command: str, cwd: Path) -> tuple[list[Path], bool]:
    """Recognize literal shell write destinations without executing commands."""
    paths: list[Path] = []
    try:
        lexer = shlex.shlex(command.splitlines()[0] if command else "", posix=False, punctuation_chars="|&;><")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return paths, True
    opaque = "\n" in command
    chunks: list[list[str]] = [[]]
    for token in tokens:
        if token in {";", "&&", "||", "|", "&"}:
            chunks.append([])
        else:
            chunks[-1].append(token)
    for chunk in chunks:
        if not chunk:
            continue
        name = Path(shell_word(chunk[0])).name
        if name == "cd" and len(chunk) == 2:
            destination = plain_path(shell_word(chunk[1]), cwd)
            if destination:
                cwd = destination
            else:
                opaque = True
            continue
        for index, token in enumerate(chunk):
            if token in {">", ">>"} and index + 1 < len(chunk):
                path = plain_path(shell_word(chunk[index + 1]), cwd)
                if path:
                    paths.append(path)
                else:
                    opaque = True
        if name == "tee":
            for token in chunk[1:]:
                path = plain_path(shell_word(token), cwd)
                if path:
                    paths.append(path)
        elif name == "sed" and any(token == "-i" or token.startswith("-i.") for token in chunk[1:]):
            for token in chunk[2:]:
                path = plain_path(shell_word(token), cwd)
                if path and path.exists():
                    paths.append(path)
            opaque = True
        elif name == "apply_patch":
            patch_paths = patch_targets(command, cwd)
            paths.extend(patch_paths)
            if patch_paths:
                opaque = False
        elif name == "git":
            args = chunk[1:]
            if len(args) >= 2 and args[0] == "-C":
                args = args[2:]
            if not args or args[0] not in READ_GIT:
                opaque = True
            elif args[0] == "worktree" and args[1:] and args[1] != "list":
                opaque = True
            elif args[0] == "branch" and any(arg in {"-d", "-D", "-m", "-M", "-f", "--delete", "--move"} for arg in args[1:]):
                opaque = True
        elif name not in READ_COMMANDS:
            opaque = True
        if any(char in command for char in ("$(", "`")) or (name == "find" and any(flag in chunk for flag in ("-exec", "-execdir", "-delete"))):
            opaque = True
    return paths, opaque


def action_targets(payload: dict[str, Any], cwd: Path) -> tuple[list[Path], bool]:
    tool = str(payload.get("tool_name", "")).casefold().split(".")[-1]
    tool = tool.split("__")[-1]
    arguments = payload.get("tool_input", {})
    if isinstance(arguments, str):
        return patch_targets(arguments, cwd), tool in {"exec", "bash", "exec_command", "shell", "js", "python", "node_repl", "powershell"}
    if not isinstance(arguments, dict):
        return [], False
    workdir = arguments.get("workdir") or arguments.get("cwd")
    if workdir:
        cwd = plain_path(workdir, cwd) or cwd
    if tool in {"write", "edit", "multiedit", "notebookedit", "write_file", "edit_file", "create_file"}:
        paths = [plain_path(arguments.get(key), cwd) for key in ("file_path", "path", "target_file", "notebook_path")]
        return [path for path in paths if path], not any(paths)
    if tool in {"apply_patch", "patch"}:
        patch = next((arguments[key] for key in ("patch", "input", "command") if isinstance(arguments.get(key), str)), "")
        paths = patch_targets(patch, cwd)
        return paths, not paths
    if tool in {"bash", "exec_command", "shell", "run_command", "terminal"}:
        command = arguments.get("command") or arguments.get("cmd")
        return shell_targets(command, cwd) if isinstance(command, str) else ([], True)
    if tool in {"exec", "js", "python", "node_repl", "powershell"}:
        return [], True
    return [], False


def result(decision: str = "allow", message: str = "", context: str = "") -> dict[str, str]:
    return {"decision": decision, "message": message, "context": context}


def task_context(settings: Profile, data: dict[str, Any], *, full: bool) -> str:
    state = (f"Bound task: {data['task_id']} (SDD level {data['level']})." if data.get("task_id")
             else "No SDD task is bound to this provider session and worktree. Bind the actual selected code worktree before editing source.")
    base = f"{settings.display_name} knowledge root: {settings.root}. {state}"
    if not full:
        return base
    parts = [base]
    if settings.knowledge_check == "warn":
        parts.append("Knowledge handoff pilot: update the bound task entry after meaningful changes; "
                     "for completed work add its completion entry and record-handoff --status completed. "
                     "For significant non-code research, bind with "
                     "--knowledge-task. Simple read-only questions need no binding. See the shared skill.")
    if getattr(settings, "simplify", {}).get("mode", "off") != "off":
        parts.append("Simplify: after actual development changes, use the shared simplify skill for a bounded task check. "
                     "Pass the actual session ID and provider to `agentic-workflow simplify . --task`. "
                     "Use --deep only on request. Complex cleanup requires approval and a prior Git checkpoint commit.")
    if settings.document_paths:
        parts.append("Project documents (read task-start policy and registries, then relevant context):\n" +
                     "\n".join(f"- {name}: {path}" for name, path in settings.document_paths.items())[:6000])
    if settings.authorities:
        parts.append("Configured decision authorities: " + json.dumps(settings.authorities, ensure_ascii=False)[:2000])
    if settings.validation_commands:
        parts.append("Configured validation commands (run applicable checks): " + json.dumps(settings.validation_commands, ensure_ascii=False)[:2000])
    policy_path = settings.document_paths.get("AGENTS.md")
    if policy_path:
        try:
            with policy_path.open(encoding="utf-8") as policy:
                parts.append(policy.read(12000))
        except (OSError, UnicodeError):
            parts.append("AGENTS.md unavailable; check the profile document path.")
    for filename in ("BUGS.md", "DEVELOPMENT.md"):
        path = settings.document_paths.get(filename)
        if not path:
            continue
        try:
            with path.open(encoding="utf-8") as document:
                text = document.read(128 * 1024)
            headings = re.findall(r"^#{2,3}\s+(.+)$", text, re.M)
            parts.append(f"{filename} headings (read relevant full records before acting): " + "; ".join(headings)[:2800])
        except (OSError, UnicodeError):
            parts.append(f"{filename} unavailable; check the profile document path.")
    return "\n\n".join(parts)


def handoff_notices(settings, scope, data):
    """Independent, advisory features. Never run validation or review here."""
    features = settings.workflow_features
    if not data.get("task_id"):
        return []
    notices = []
    if features.get("maintenance"):
        from agentic_workflow import maintenance
        notices.append(maintenance.check(settings, scope, data))
    if features.get("recovery"):
        from agentic_workflow import recovery
        notices.append(recovery.refresh(settings, scope, data, "check"))
    if features.get("validation"):
        from agentic_workflow import validation
        notices.append(validation.reminder(data))
    if features.get("review"):
        from agentic_workflow import review
        notices.append(review.reminder(data))
    return [message for message in notices if message]


def handle_event(args: argparse.Namespace, payload: dict[str, Any], settings: Profile, scopes: Scopes) -> dict[str, str]:
    cwd = absolute(args.cwd)
    if (args.event == "UserPromptSubmit" and settings.workflow_features.get("recovery")
            and cwd in (settings.repo, settings.root)):
        # An unchanged prompt only clears the adjacent startup retry marker.
        scope = Scope(cwd, cwd == settings.repo)
        session = Sessions(settings, scope, args.session_id)
        if session.path(args.provider).exists():
            with session.state(args.provider, event=True) as data:
                data.pop("startup", None)
        return result()
    scope = scopes.find(cwd)
    provider = args.provider
    features = settings.workflow_features
    if features.get("recovery"):
        from agentic_workflow import recovery
    if features.get("coordination"):
        from agentic_workflow import coordination
    if settings.knowledge_check == "warn":
        from agentic_workflow import knowledge_tracking
    simplify_enabled = getattr(settings, "simplify", {}).get("mode", "off") != "off"
    if simplify_enabled:
        from agentic_workflow import simplify_tracking
    if args.event in {"PreToolUse", "PostToolUse"}:
        paths, opaque = action_targets(payload, cwd)
        target_paths: dict[Scope, set[Path]] = {}
        maintenance_paths: dict[Scope, set[Path]] = {}
        for path in paths:
            found = scopes.find(path)
            if found and source_target(path, found, settings):
                target_paths.setdefault(found, set()).add(path)
                if simplify_enabled:
                    maintenance_paths.setdefault(found, set()).add(path)
            elif (simplify_enabled and found and found.repository and path.suffix.lower() in {".md", ".mdx", ".rst", ".txt"}
                  and path not in settings.document_paths.values()):
                maintenance_paths.setdefault(found, set()).add(path)
        targets = set(target_paths)
        docs = set(paths).intersection(settings.document_paths.values())
        if scope and paths and features:
            from agentic_workflow.knowledge import document_path
            for name in settings.document_paths:
                if any(path.name == settings.document_paths[name].name for path in paths):
                    mapped = document_path(settings, scope, name)
                    if mapped in paths:
                        docs.add(mapped)
        notice = ""
        if scope and features.get("recovery") and args.event == "PreToolUse":
            with Sessions(settings, scope, args.session_id).state(provider, event=True) as data:
                data.pop("startup", None)
        if args.event == "PostToolUse" and scope:
            from agentic_workflow import document_tracking
            docs = document_tracking.observe_event(settings, scope, scopes, args, payload, paths, opaque)
        if docs and scope and args.event == "PostToolUse":
            with Sessions(settings, scope, args.session_id).state(provider, event=True) as data:
                if features.get("recovery"):
                    notice = recovery.refresh(settings, scope, data, "check")

        if args.event == "PostToolUse":
            if simplify_enabled:
                for target, observed_paths in maintenance_paths.items():
                    with Sessions(settings, target, args.session_id).state(provider, event=True) as data:
                        simplify_tracking.observe(settings, target, data, observed_paths)
            if settings.knowledge_check == "warn" and scope and knowledge_tracking.sync_command(payload):
                with Sessions(settings, scope, args.session_id).state(provider, event=True) as data:
                    data["knowledge_sync"] = True
            for target, edited in target_paths.items():
                relative = sorted(str(path.relative_to(target.directory)) for path in edited)
                if git(target.directory, "diff", "--check", "--", *relative) is None:
                    return result("warn", "Workflow SDD: a targeted git diff --check reported an issue or was unavailable. Inspect the edited source paths before continuing.", notice)
            return result(context=notice)
        problems = []
        for target in sorted(targets, key=lambda item: str(item.directory)):
            with Sessions(settings, target, args.session_id).state(provider, event=True) as data:
                _, errors = validate_binding(data, target, scopes)
                problems.extend(f"{target.directory}: {error}" for error in errors)
        if problems and settings.mode_for(provider) == "enforce":
            return result("block", "Workflow SDD: " + " ".join(problems))
        if scope:
            from agentic_workflow import document_tracking
            document_tracking.observe_event(settings, scope, scopes, args, payload, paths, opaque)
        notices = []
        if docs and scope and features.get("coordination"):
            with Sessions(settings, scope, args.session_id).state(provider, event=True) as data:
                notices.extend(coordination.write(settings, scope, data, docs))
        for target in targets:
            with Sessions(settings, target, args.session_id).state(provider, event=True) as data:
                if settings.knowledge_check == "warn":
                    knowledge_tracking.watch(settings, target, data, target_paths[target])
                if simplify_enabled:
                    simplify_tracking.watch(settings, target, data, maintenance_paths.get(target, set()))
                if features.get("recovery"):
                    notices.append(recovery.refresh(settings, target, data, "check"))
                if features.get("coordination"):
                    notices.extend(coordination.write(settings, target, data, target_paths[target]))
                if features.get("validation") or features.get("review"):
                    from agentic_workflow import validation
                    validation.watch(data, target, target_paths[target])
                if features.get("recovery"):
                    names = {str(p.relative_to(target.directory)) for p in target_paths[target]}
                    data["recovery_paths"] = sorted(names.union(data.get("recovery_paths", [])))[:100]
                data["mutation_count"] = data.get("mutation_count", 0) + 1
        if simplify_enabled:
            for target in maintenance_paths.keys() - targets:
                with Sessions(settings, target, args.session_id).state(provider, event=True) as data:
                    simplify_tracking.watch(settings, target, data, maintenance_paths[target])
        observed = targets | set(maintenance_paths)
        if scope and any(target != scope for target in observed):
            with Sessions(settings, scope, args.session_id).state(provider, event=True) as data:
                linked = set(data.get("linked_scopes", []))
                linked.update(str(target.directory) for target in observed if target != scope)
                data["linked_scopes"] = sorted(linked)
        context = "\n".join(filter(None, notices))
        if problems:
            return result("warn", "Workflow SDD advisory: " + " ".join(problems), context)
        if opaque:
            arguments = payload.get("tool_input", {})
            tool_directory = cwd
            if isinstance(arguments, dict):
                workdir = arguments.get("workdir") or arguments.get("cwd")
                tool_directory = plain_path(workdir, cwd) or cwd
            command_scope = scopes.find(tool_directory)
            if command_scope:
                with Sessions(settings, command_scope, args.session_id).state(provider, event=True) as data:
                    _, unbound = validate_binding(data, command_scope, scopes)
                    if unbound:
                        return result("warn", "Workflow SDD cannot determine all destinations of this command. Bind the selected code worktree before source changes; opaque commands are advisory only.", context)
        return result(context=context)
    if scope is None:
        return result()
    with Sessions(settings, scope, args.session_id).state(provider, event=True) as data:
        if args.event in {"SessionStart", "SubagentStart", "PreCompact"}:
            data.setdefault("seen", True)
            policy = task_context(settings, data, full=True)
            if features.get("recovery"):
                if not recovery.startup(data, args.event, payload, policy):
                    return result()
                recipient = dict(data) if args.event == "SubagentStart" else data
                brief = recovery.refresh(settings, scope, recipient, "restore")
                if brief:
                    policy += "\n\n" + brief
            return result(context=policy)
        if args.event == "UserPromptSubmit":
            data.setdefault("seen", True)
            if features.get("recovery"):
                data.pop("startup", None)
                return result()
            return result(context=task_context(settings, data, full=False))
        linked = data.get("linked_scopes", [])
    if args.event == "Stop":
        validation_pending = False
        reminders = []
        scoped_notices = []
        linked_targets = [scopes.find(absolute(path)) for path in linked]
        for item in {scope, *(target for target in linked_targets if target)}:
            with Sessions(settings, item, args.session_id).state(provider, event=True) as data:
                scoped_notices.extend((item.directory, notice) for notice in handoff_notices(settings, item, data))
                count = data.get("mutation_count", 0)
                if count > 0 and data.get("validated_mutation_count", -1) < count and data.get("reminded_mutation_count", -1) < count:
                    data["reminded_mutation_count"] = count
                    validation_pending = True
                if settings.knowledge_check == "warn":
                    findings, fresh = knowledge_tracking.check(settings, item, data)
                    if fresh:
                        reminders.append(f"Knowledge handoff for {data['task_id']}: " + " ".join(findings))
                    incoming = knowledge_tracking.upstream(settings, item, data)
                    if incoming and incoming not in reminders:
                        reminders.append(incoming)
                if simplify_enabled:
                    cleanup_notice = simplify_tracking.reminder(settings, item, data)
                    if cleanup_notice and cleanup_notice not in reminders:
                        reminders.append(cleanup_notice)
                if completed(data):
                    reminders.extend(close_task(settings, data))
        # Shared document baselines suppress notices for the same file. Identical
        # text can still describe distinct repository-backed documents.
        counts = Counter(notice for _, notice in scoped_notices)
        for directory, notice in scoped_notices:
            if counts[notice] > 1:
                notice = f"[{directory}] {notice}"
            reminders.append(notice)
        if validation_pending:
            reminders.insert(0, "Source edits were attempted since the last recorded validation. Run applicable checks, record evidence and update the relevant register before handoff.")
        if reminders:
            return result("warn", "Workflow SDD: " + " ".join(reminders) + " This reminder does not prevent stopping.")
    return result()


def metadata_command(args: argparse.Namespace, settings: Profile, scopes: Scopes) -> dict[str, Any]:
    cwd = absolute(args.cwd)
    scope = scopes.find(cwd)
    if scope is None:
        raise ValueError("Bind and validation commands require the configured knowledge root or a registered project worktree.")
    if settings.knowledge_check == "warn":
        from agentic_workflow import knowledge_tracking
    session = Sessions(settings, scope, args.session_id)
    with session.state(args.provider) as data:
        features = settings.workflow_features
        if args.command == "resume":
            if not features.get("recovery") or not data.get("task_id"):
                raise ValueError("Resume requires recovery and an active task. Bind again to reopen completed work.")
            from agentic_workflow import recovery
            return {"task_id": data["task_id"], "context": recovery.refresh(settings, scope, data, "resume")}
        if args.command == "release":
            from agentic_workflow import coordination
            warnings = coordination.release(settings, data)
            return {"status": "pending" if warnings else "released", "warnings": warnings}
        if args.command == "bind":
            if len(args.task_id) > 128 or not settings.task_id_pattern.fullmatch(args.task_id):
                raise ValueError("Task ID must match the profile task_id_pattern.")
            if args.level == 1 and (args.spec or args.approval_required or args.approval_ref):
                raise ValueError("SDD level 1 has no specification or approval gate.")
            if args.approval_ref and (not args.approval_ref.strip() or len(args.approval_ref) > 1000
                                      or args.approval_ref.strip().casefold() in {"yes", "approved", "ok", "okay", "confirmed", "pending", "tbd"}):
                raise ValueError("Approval reference must be a nonempty, concise documented source.")
            path = spec_path(args.spec, cwd, scope, scopes) if args.spec else None
            digest, incomplete = inspect_spec(path) if path else (None, ["No specification bound."])
            previous = dict(data)
            same_task = previous.get("task_id") == args.task_id
            prior = previous if same_task else previous.get("last_completion", {})
            if prior.get("task_id") != args.task_id:
                prior = {}
            if args.approval_ref and args.approval_ref == prior.get("approval_ref") and digest != prior.get("approved_digest"):
                raise ValueError("The specification changed after binding the recorded approval. Record fresh approval for its current content.")
            binding = {"task_id": args.task_id, "level": args.level, "spec": str(path) if path else None,
                       "approval_required": args.level == 3 or args.approval_required or bool(args.approval_ref)
                       or (prior.get("level") == args.level and prior.get("approval_required", False)),
                       "approval_ref": args.approval_ref,
                       "approved_digest": digest if args.approval_ref and not incomplete else None}
            handoff_warnings = []
            simplify_warning = None
            if not same_task:
                if settings.knowledge_check == "warn" and previous.get("task_id"):
                    handoff_warnings, _ = knowledge_tracking.check(settings, scope, data)
                if getattr(settings, "simplify", {}).get("mode", "off") != "off" and previous.get("task_id"):
                    from agentic_workflow import simplify_tracking
                    simplify_warning = simplify_tracking.reminder(settings, scope, data)
                stats = data.get("knowledge_stats")
                data.clear()
                if stats and settings.knowledge_check == "warn":
                    data["knowledge_stats"] = stats
            elif any(previous.get(key) != binding[key] for key in ("level", "spec", "approved_digest")):
                data.pop("validation_ref", None)
                data.pop("validated_mutation_count", None)
            data.update(binding)
            # A reopened task starts from today's records, including changes made while closed.
            if not same_task and not previous.get("last_completion"):
                session.load_documents(data, session.storage_provider)
            if settings.knowledge_check == "warn":
                knowledge_tracking.start(settings, scope, data, significant=args.knowledge_task)
            _, problems = validate_binding(data, scope, scopes)
            response = {"status": "bound", "scope": str(scope.directory), "task_id": args.task_id,
                        "level": args.level, "ready_for_source_edits": not problems, "problems": problems}
            if any(features.values()):
                response["features"] = sorted(key for key, enabled in features.items() if enabled)
            if features.get("recovery"):
                from agentic_workflow import recovery
                brief = recovery.refresh(settings, scope, data, "restore" if not same_task and previous.get("task_id") else "bind")
                if brief:
                    response["context"] = brief
            if features.get("coordination") and args.provider:
                from agentic_workflow import coordination
                conflicts = coordination.bind(settings, scope, data, args.provider, args.session_id)
                if conflicts:
                    response["coordination"] = conflicts
            if features.get("maintenance"):
                from agentic_workflow import maintenance
                maintenance.start(settings, scope, data)
            if handoff_warnings:
                response["previous_handoff_warnings"] = handoff_warnings
            if simplify_warning:
                response["previous_simplify_warning"] = simplify_warning
            return response
        if args.command == "record-handoff":
            if args.status != "completed" and settings.knowledge_check != "warn" and not any(features.values()):
                return {"status": "disabled", "knowledge_check": settings.knowledge_check}
            task = data.get("task_id")
            if not task:
                receipt = data.get("last_completion")
                if (receipt and args.status == "completed"
                        and set(args.document).issubset(receipt["documents"])):
                    return {"status": "recorded", "task_id": receipt["task_id"],
                            "scope": str(scope.directory), "problems": []}
                raise ValueError("Bind the task before recording a knowledge handoff.")
            if any(name not in settings.document_paths for name in args.document):
                raise ValueError("Additional handoff documents must be canonical names in the profile.")
            findings = []
            if settings.knowledge_check == "warn":
                findings, _ = knowledge_tracking.check(settings, scope, data, status=args.status,
                                                      required_documents=args.document)
            if features.get("recovery") and not findings:
                from agentic_workflow import recovery
                recovery.save_checkpoint(settings, scope, data)
            advisory = handoff_notices(settings, scope, data)
            if not findings and args.status == "completed":
                if data.get("mutation_count", 0) > data.get("validated_mutation_count", 0):
                    advisory.append("Source edits lack recorded validation. Verify the result before delivery.")
                if settings.simplify.get("mode", "off") != "off":
                    from agentic_workflow import simplify_tracking
                    cleanup = simplify_tracking.reminder(settings, scope, data)
                    if cleanup:
                        advisory.append(cleanup)
                advisory.extend(close_task(settings, data))
            return {"status": "incomplete" if findings else "recorded", "task_id": task,
                    "scope": str(scope.directory), "problems": findings,
                    **({"advisories": advisory} if advisory else {})}
        if args.command == "record-validation":
            if not data.get("task_id"):
                raise ValueError("Bind the task before recording validation.")
            if not args.evidence.strip() or len(args.evidence) > 1000:
                raise ValueError("Provide a concise, nonempty validation evidence reference.")
            data["validation_ref"] = args.evidence
            data["validated_mutation_count"] = data.get("mutation_count", 0)
            return {"status": "recorded", "task_id": data["task_id"], "scope": str(scope.directory)}
        _, problems = validate_binding(data, scope, scopes)
        return {"status": "bound" if data.get("task_id") else "unbound",
                **({"recovery_count": data.get("recovery_count", 0)} if features.get("recovery") else {}), "task_id": data.get("task_id"),
                "level": data.get("level"), "scope": str(scope.directory), "ready_for_source_edits": not problems,
                "problems": problems, "validation_ref": data.get("validation_ref"), "mode": settings.mode_for(args.provider),
                "knowledge_check": settings.knowledge_check, "knowledge_stats": data.get("knowledge_stats", {})}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, help="Absolute project profile JSON path")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("bind", "status", "resume", "release", "record-validation", "record-handoff", "event"):
        subparser = commands.add_parser(name)
        subparser.add_argument("--session-id", required=True)
        subparser.add_argument("--cwd", required=True)
        subparser.add_argument("--provider", choices=PROVIDERS, required=name == "event")
        if name == "bind":
            subparser.add_argument("--task-id", required=True)
            subparser.add_argument("--level", type=int, choices=(1, 2, 3), required=True)
            subparser.add_argument("--spec")
            subparser.add_argument("--approval-required", action="store_true")
            subparser.add_argument("--approval-ref")
            subparser.add_argument("--knowledge-task", action="store_true", help="Track meaningful non-code research or integration work.")
        elif name == "record-handoff":
            subparser.add_argument("--status", choices=("progress", "blocked", "completed"), required=True)
            subparser.add_argument("--document", action="append", default=[], help="Additional affected canonical document name.")
        elif name == "record-validation":
            subparser.add_argument("--evidence", required=True)
        elif name == "event":
            subparser.add_argument("--event", choices=EVENTS, required=True)
    args = parser.parse_args()
    try:
        settings = Profile.load(args.profile)
        scopes = Scopes(settings)
        session_id(args.session_id)
        if args.command == "event":
            payload = json.load(sys.stdin)
            if not isinstance(payload, dict):
                raise ValueError("Hook payload must be an object.")
            response = handle_event(args, payload, settings, scopes)
        else:
            response = metadata_command(args, settings, scopes)
        print(json.dumps(response, ensure_ascii=False))
        return 0
    except (ValueError, OSError) as error:
        if args.command == "event":
            print(json.dumps(result("warn", "Workflow SDD could not inspect hook metadata; check configuration.")))
            return 0
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
