"""Inspect bounded canonical documents without retaining private document contents."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
from typing import Any

from agentic_workflow.profile import Profile, Scope, inside


REGISTERS = ("BUGS.md", "DEVELOPMENT.md", "COMPLETED.md")
MAX_DOCUMENT_BYTES = 1024 * 1024
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
BULLET = re.compile(r"^(\s*)(?:[-+*]|\d+[.)])\s+(.+)$")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?\b")
ID_TOKEN = re.compile(r"^[\w/#.-]+")
REVISION = re.compile(r"(?<![\w])([0-9a-f]{7,64})(?![\w])", re.I)
CHECKPOINT = re.compile(r"^integration review checkpoint\b", re.I)
STATUS = re.compile(r"(?:^|(?<=[.!?;·|–—])\s*)status(?:\s*\([^)]*\))?\s*:\s*(.+)", re.I)
COMPLETE = re.compile(r"^(?:complete(?:d)?|done|closed|resolved)\b", re.I)
CONDITIONAL_COMPLETION = re.compile(r"^(?:\?|[-–—]|(?:but\s+)?(?:pending|awaiting|subject to|if|when|after|once|until|except|temporarily)\b)", re.I)


def document_path(settings: Profile, scope: Scope, name: str) -> Path | None:
    """Map repository-backed documents to the selected registered worktree."""
    path = settings.document_paths.get(name)
    if path is None:
        return None
    if scope.repository and inside(path, settings.repo):
        try:
            mapped = (scope.directory / path.relative_to(settings.repo)).resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        return mapped if inside(mapped, scope.directory) or inside(mapped, settings.root) else None
    return path


def read_document(settings: Profile, scope: Scope, name: str) -> str | None:
    path = document_path(settings, scope, name)
    try:
        if path is None or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(MAX_DOCUMENT_BYTES + 1)
        if len(raw) > MAX_DOCUMENT_BYTES:
            return None
        return raw.decode("utf-8")
    except (OSError, UnicodeError):
        return None


def markdown_lines(text: str) -> list[tuple[str, bool]]:
    """Identify structural Markdown lines, excluding hidden examples and code fences."""
    lines = []
    text = re.sub(r"<!--.*?(?:-->|\Z)", "", text, flags=re.S)
    fence = None
    for line in text.splitlines():
        marker = FENCE.match(line)
        if marker:
            if fence is None:
                fence = marker.group(1)
            elif marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence) and not marker.group(2).strip():
                fence = None
            lines.append((line, False))
        else:
            lines.append((line, fence is None))
    return lines


def plain_heading(title: str) -> str:
    title = title.strip().lstrip("*_`[ ")
    # A completed milestone can start with a date, then its task ID.
    dated = DATE.match(title)
    if dated:
        title = title[dated.end():].lstrip("*_`[] ·:–—- ")
    return title


def exact_id(task_id: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w/-]){re.escape(task_id)}(?![\w/-])")


def leading_task(text: str, settings: Profile) -> str | None:
    candidate = ID_TOKEN.match(plain_heading(text))
    if candidate:
        value = candidate.group(0).rstrip(".")
        if settings.task_id_pattern.fullmatch(value):
            return value
    return None


def heading_task(line: str, settings: Profile) -> str | None:
    match = HEADING.match(line)
    return leading_task(match.group(2), settings) if match else None


def flat_record(line: str) -> tuple[str, int, bool] | None:
    bullet = BULLET.match(line)
    if bullet:
        return bullet.group(2), len(bullet.group(1)), False
    if line.lstrip().startswith("|") and "|" in line.lstrip()[1:]:
        return line.strip(), 0, True
    return None


def flat_task(content: str, table: bool, settings: Profile) -> str | None:
    if table:
        content = content.split("|", 2)[1].strip()
    return leading_task(content, settings)


def normalize(lines: list[str], identifier: re.Pattern[str] | None = None) -> str:
    """Ignore formatting, date-only edits and empty record shells."""
    content = "\n".join(lines)
    content = content.replace("**", "").replace("__", "")
    content = DATE.sub("", content)
    content = re.sub(r"\b(?:last\s+)?updated\s*:\s*(?=(?:\n|\Z|\w+\s*:))", "", content, flags=re.I)
    if identifier:
        content = identifier.sub("", content)
    content = re.sub(r"\s+", " ", content).strip(" \t\n|*-·:–—`[]")
    return content if any(character.isalnum() for character in content) else ""


def digest(content: str) -> str | None:
    return hashlib.sha256(content.encode("utf-8")).hexdigest() if content else None


def flat_continuation(lines: list[tuple[str, bool]], index: int, indent: int) -> tuple[list[str], int]:
    body = []
    while index < len(lines):
        continued, structural = lines[index]
        if not continued.strip():
            following = index + 1
            while following < len(lines) and not lines[following][0].strip():
                following += 1
            if following == len(lines) or len(lines[following][0]) - len(lines[following][0].lstrip()) <= indent:
                break
            index = following
            continue
        if len(continued) - len(continued.lstrip()) <= indent or structural and HEADING.match(continued):
            break
        body.append(continued)
        index += 1
    return body, index


def keyed_clauses(content: str, settings: Profile) -> list[tuple[str, str]]:
    """Separate explicitly listed outcomes, retaining ordinary comma/semicolon prose."""
    chunks = re.split(r"([;,]\s+)", content)
    records = []
    for i in range(0, len(chunks), 2):
        piece = chunks[i]
        key = leading_task(piece, settings)
        if key is not None:
            records.append((key, piece))
        elif records and i:
            last_key, last_text = records[-1]
            records[-1] = (last_key, last_text + chunks[i - 1] + piece)
    return records


def completed_flat_body(content: str, table: bool, task_id: str, settings: Profile) -> str | None:
    """Accept keyed outcomes, while ignoring incidental mentions in related/evidence cells."""
    if not table:
        clauses = keyed_clauses(content, settings)
    else:
        cells = content.lstrip("|").rstrip("|").split("|")
        identifiers = keyed_clauses(cells[0].strip(), settings)
        if identifiers:
            return content if any(key == task_id for key, _ in identifiers) else None
        clauses = keyed_clauses(cells[1].strip(), settings) if len(cells) > 1 else []
    related = [outcome for key, outcome in clauses if key == task_id]
    if not related:
        return None
    return content if all(key == task_id for key, _ in clauses) else "\n".join(related)


def record_content(lines: list[tuple[str, bool]], settings: Profile, task_id: str, name: str, *, headings=False) -> list[list[str]]:
    """Collect exact-ID heading records or flat list/table records, without sibling tasks."""
    records: list[list[str]] = []
    i = 0
    while i < len(lines):
        line, structural = lines[i]
        heading = HEADING.match(line) if structural else None
        keyed_heading = heading_task(line, settings) if heading else None
        if keyed_heading:
            # A task section ends at its next sibling or an explicit nested task.
            level = len(heading.group(1))
            i += 1
            body = [line] if headings else []
            while i < len(lines):
                current, is_structure = lines[i]
                nested = HEADING.match(current) if is_structure else None
                if nested and (len(nested.group(1)) <= level or heading_task(current, settings)):
                    break
                if nested and headings:
                    body.append(current)
                if not nested:
                    flat = flat_record(current) if is_structure else None
                    other = flat_task(flat[0], flat[2], settings) if flat else None
                    if other is None or other == task_id:
                        body.append(current)
                    elif not flat[2]:
                        _, i = flat_continuation(lines, i + 1, flat[1])
                        continue
                i += 1
            if keyed_heading == task_id:
                records.append(body)
            continue
        flat = flat_record(line) if structural else None
        if flat:
            content, indent, table = flat
            key = flat_task(content, table, settings)
            selected = completed_flat_body(content, table, task_id, settings) if name == "COMPLETED.md" else (
                content if key == task_id else None
            )
            i += 1
            body = [selected] if selected is not None else []
            if not table:
                # Indented continuations and nested lists belong to this bullet.
                continuation, i = flat_continuation(lines, i, indent)
                if selected == content:
                    body.extend(continuation)
            if body:
                records.append(body)
            continue
        i += 1
    return records


def record_digest(records: list[list[str]], task_id: str) -> str | None:
    identifier = exact_id(task_id)
    # Ignore duplicate identical copies and ordering of independent flat records.
    contents = sorted({normalize(record, identifier) for record in records} - {""})
    return digest("\0".join(contents))


def complete_status(value: str) -> bool:
    match = COMPLETE.match(value)
    if not match:
        return False
    suffix = value[match.end():].lstrip()
    if CONDITIONAL_COMPLETION.match(suffix.lstrip(",(: ")):
        return False
    # Avoid treating an imperative such as "complete the test" as a status.
    if match.group(0).casefold() == "complete" and suffix and suffix[0].isalpha():
        return bool(re.match(r"^(?:locally|offline|online|with|for|in)\b", suffix, re.I))
    return True


def completed_record(records: list[list[str]]) -> bool:
    statuses = []
    for record in records:
        for line, structural in markdown_lines("\n".join(record)):
            if not structural:
                continue
            plain = line.replace("**", "").replace("__", "").strip()
            bullet = BULLET.match(plain)
            if bullet:
                plain = bullet.group(2)
            for match in STATUS.finditer(plain):
                statuses.append(complete_status(match.group(1).strip()))
    # Conflicting explicit statuses require an explicit completion declaration.
    return bool(statuses) and all(statuses)


def checkpoint_revision(lines: list[tuple[str, bool]]) -> str | None:
    """Prefer the first explicitly reviewed revision of the designated checkpoint."""
    for i, (line, structural) in enumerate(lines):
        if not structural:
            continue
        heading = HEADING.match(line)
        title = heading.group(2) if heading else line.strip().replace("**", "")
        if not CHECKPOINT.match(title):
            continue
        match = REVISION.search(title)
        if match:
            return match.group(1).lower()
        if heading:
            level = len(heading.group(1))
            for current, is_structure in lines[i + 1:]:
                if not is_structure:
                    continue
                nested = HEADING.match(current)
                if nested and len(nested.group(1)) <= level:
                    break
                reviewed = re.search(r"\breviewed(?:\s+through|\s+revision)?\b", current, re.I)
                if reviewed:
                    match = REVISION.search(current, reviewed.end())
                    if match:
                        return match.group(1).lower()
                if re.match(r"\s*[-*]?\s*central\b", current, re.I):
                    match = REVISION.search(current)
                    if match:
                        return match.group(1).lower()
        return None
    return None


def reviewed_checkpoint(settings: Profile, scope: Scope) -> str | None:
    text = read_document(settings, scope, "DEVELOPMENT.md")
    return checkpoint_revision(markdown_lines(text)) if text is not None else None


def snapshot(settings: Profile, scope: Scope, task_id: str) -> dict[str, Any]:
    """Return only digests and completion/checkpoint metadata for the caller's task."""
    entries = dict.fromkeys(REGISTERS)
    documents = {}
    statuses = []
    checkpoint = None
    for name in settings.document_paths:
        text = read_document(settings, scope, name)
        if text is None:
            documents[name] = None
            continue
        lines = markdown_lines(text)
        documents[name] = digest(normalize([line for line, structural in lines if not (structural and HEADING.match(line))]))
        if name in REGISTERS:
            records = record_content(lines, settings, task_id, name)
            entries[name] = record_digest(records, task_id)
            if name != "COMPLETED.md":
                statuses.extend(records)
        if name == "DEVELOPMENT.md":
            checkpoint = checkpoint_revision(lines)
    return {"entries": entries, "documents": documents, "completed": completed_record(statuses), "checkpoint": checkpoint}


def problems(before: dict[str, Any], after: dict[str, Any], status: str | None = None,
             required_documents: list[str] | None = None) -> list[str]:
    """Check for a meaningful change to the designated task and relevant documents."""
    old = before.get("entries", {})
    new = after.get("entries", {})
    issues = []
    primary = [name for name in REGISTERS[:2] if new.get(name) and new[name] != old.get(name)]
    if not primary:
        issues.append("Update the task's own entry in BUGS.md or DEVELOPMENT.md with meaningful progress, evidence, or next action.")
    finished = status == "completed" or after.get("completed", False)
    if finished and (not new.get("COMPLETED.md") or new["COMPLETED.md"] == old.get("COMPLETED.md")):
        issues.append("Record the completed task and validation or remaining gaps in COMPLETED.md.")
    old_documents = before.get("documents", {})
    new_documents = after.get("documents", {})
    for name in sorted(set(required_documents or ())):
        if not new_documents.get(name) or new_documents[name] == old_documents.get(name):
            issues.append(f"Record the relevant update in {name}.")
    return issues
