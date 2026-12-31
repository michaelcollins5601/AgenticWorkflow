"""Read-only document diagnostics, scoped to one changed record at handoff."""
from __future__ import annotations

from collections import defaultdict
import re
from urllib.parse import unquote

from agentic_workflow import knowledge as k
from agentic_workflow.document_tracking import stamp as _stamp
from agentic_workflow.profile import Profile, Scope, inside, git

SOURCES = (*k.REGISTERS, "DECISIONS.md")
LINK = re.compile(r"\]\(\s*(?:<([^>\n]+)>|([^()\s]+))(?:\s+\"[^\"]*\")?\s*\)")
STATUS = re.compile(r"(?:^|[|·;.—-]\s*)status\s*:\s*(.+)", re.I)
ACTIVE = re.compile(r"^(active|open|in progress|approved|current|blocked)\b", re.I)


def _stamps(settings, scope):
    return {name: _stamp(k.document_path(settings, scope, name))
            for name in SOURCES if name in settings.document_paths}


def _lines(settings, scope, name):
    path = k.document_path(settings, scope, name)
    try:
        if not path or not any(inside(path.resolve(), root) for root in (settings.repo, settings.root, scope.directory)):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    text = k.read_document(settings, scope, name)
    if text is None:
        return None
    return k.markdown_lines(text)


def _records(settings, lines, name, task):
    # Keep code examples out of both status and link checks.
    visible = [(line if structural else "", structural) for line, structural in lines]
    return k.record_content(visible, settings, task, name)


def _signature(records):
    # Include count because an exact duplicate is itself a maintenance finding.
    bodies = sorted(k.normalize(record) for record in records)
    return [len(records), k.digest("\0".join(bodies))]


def start(settings, scope, data):
    task = data.get("task_id")
    if not task or not settings.workflow_features.get("maintenance"):
        return
    state = data.get("maintenance", {})
    if state.get("task") != task:
        state = {"task": task}
    bound = dict(state.get("bind", {}))
    last = dict(state.get("last", {}))
    stamps = dict(state.get("stamps", {}))
    for name, current in _stamps(settings, scope).items():
        if name in bound:
            continue
        lines = _lines(settings, scope, name)
        bound[name] = last[name] = _signature(_records(settings, lines, name, task)) if lines is not None else None
        stamps[name] = current
    data["maintenance"] = {**state, "bind": bound, "last": last, "stamps": stamps}


def observe(settings, scope, data, paths):
    """Associate an observed post-write stamp with this session, never certify authorship."""
    state = data.get("maintenance")
    if not state or not paths or not settings.workflow_features.get("maintenance"):
        return
    seen = dict(state.get("seen", {}))
    for name in state["bind"]:
        path = k.document_path(settings, scope, name)
        if path in paths:
            seen[name] = _stamp(path)
    data["maintenance"] = {**state, "seen": seen}


def _slug(title):
    return re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")


def _links(settings, scope, docs, selected, limit):
    """Check local inline link targets and simple anchors in the inspected documents."""
    paths = {k.document_path(settings, scope, name): name for name in docs}
    anchors = {}
    for name, lines in selected.items():
        source = k.document_path(settings, scope, name)
        if source is None:
            continue
        number = 0
        for line in lines:
            for match in LINK.finditer(re.sub(r"`[^`]*`", "", line)):
                number += 1
                raw = match.group(1) or match.group(2)
                if re.match(r"(?:[\w+.-]+:|//|~)", raw):
                    continue
                limit -= 1
                if limit < 0:
                    yield "Link budget reached. Inspect remaining links separately."
                    return
                path, _, anchor = raw.partition("#")
                path = unquote(path.partition("?")[0])
                try:
                    target = (source.parent / path).resolve() if path else source
                    if not any(inside(target, root) for root in (settings.repo, settings.root, scope.directory)):
                        continue
                    if not target.exists():
                        yield f"{name}: broken local link #{number}. Verify the target."
                    elif anchor and target in paths:
                        if target not in anchors:
                            headings = (k.HEADING.match(l) for l, visible in docs[paths[target]] if visible)
                            anchors[target] = {_slug(h.group(2)) for h in headings if h}
                        if unquote(anchor).lower() not in anchors[target]:
                            yield f"{name}: possible broken anchor in link #{number}. Verify the heading."
                except (OSError, RuntimeError, ValueError):
                    yield f"{name}: unavailable link target. Verify locally."


def _index(settings, docs):
    """Group potential status records in a single pass for large canonical registers."""
    index = defaultdict(lambda: defaultdict(list))
    for name, lines in docs.items():
        if name not in (*k.REGISTERS[:2], "DECISIONS.md"):
            continue
        section = None
        depth = 0
        for line, visible in lines:
            if not visible:
                continue
            heading = k.HEADING.match(line)
            if heading:
                key = k.heading_task(line, settings)
                if key:
                    depth = len(heading.group(1))
                    section = []
                    index[key][name].append(section)
                elif len(heading.group(1)) <= depth:
                    section = None
                continue
            flat = k.flat_record(line)
            key = k.flat_task(flat[0], flat[2], settings) if flat else None
            if key:
                index[key][name].append([flat[0]])
            elif section is not None:
                section.append(line)
    return index


def _consistency(task, records):
    for sources in (k.REGISTERS[:2], ("DECISIONS.md",)):
        names = [name for name in sources if records.get(name)]
        statuses = set()
        count = 0
        for name in names:
            for record in records[name]:
                count += 1
                for line in record:
                    plain = line.replace("**", "").strip()
                    match = STATUS.search(plain)
                    if match:
                        value = match.group(1)
                        if k.complete_status(value):
                            statuses.add("closed")
                        elif ACTIVE.match(value):
                            statuses.add("active")
                        elif re.match(r"^(superseded|revoked)\b", value, re.I):
                            statuses.add("superseded")
        source = " and ".join(names)
        if count > 1 and ("active" in statuses or not statuses and sources == k.REGISTERS[:2]):
            yield f"{source} ({task}): duplicate active ID. Verify ownership."
        if len(statuses) > 1:
            label = "superseded decision" if "superseded" in statuses else "status"
            yield f"{source} ({task}): possible {label} conflict. Reconcile the authoritative record."


def _audit(settings, scope, state=None, *, full=False, explicit=False):
    task = None if full else state["task"]
    names = settings.document_paths if full else state["bind"]
    docs = {}
    findings = []
    for name in names:
        lines = _lines(settings, scope, name)
        if lines is None:
            if full or state["last"].get(name) is not None:
                findings.append(f"{name}: unavailable or over budget. Check the document.")
            continue
        docs[name] = lines
    selected = {}
    signatures = {}
    if full:
        selected = {name: [line for line, structural in lines if structural] for name, lines in docs.items()}
        for key, records in _index(settings, docs).items():
            findings.extend(_consistency(key, records))
    else:
        records = {name: _records(settings, lines, name, task) for name, lines in docs.items()}
        before = state["bind" if explicit else "last"]
        for name, bodies in records.items():
            signatures[name] = _signature(bodies)
            if signatures[name] == before.get(name):
                continue
            selected[name] = [line for body in bodies for line in body]
            if not bodies and before.get(name) and before[name][0]:
                findings.append(f"{name} ({task}): entry removed. Verify the handoff.")
            path = k.document_path(settings, scope, name)
            if state.get("seen", {}).get(name) != _stamp(path):
                findings.append(f"{name} ({task}): authorship uncertain. Reconcile other edits before handoff.")
        if selected:
            findings.extend(_consistency(task, records))
    findings.extend(_links(settings, scope, docs, selected, 2048 if full else 48))
    if explicit and settings.pr_base and (full or "DEVELOPMENT.md" in selected):
        checkpoint = k.checkpoint_revision(docs.get("DEVELOPMENT.md", []))
        if checkpoint:
            tip = git(settings.repo, "rev-parse", "--verify", "refs/remotes/origin/" + settings.pr_base,
                      isolate_repository=True)
            if tip and not tip.strip().lower().startswith(checkpoint):
                findings.append("DEVELOPMENT.md: stale checkpoint. Review incoming commits before updating.")
    return list(dict.fromkeys(findings)), signatures


def check(settings, scope, data):
    state = data.get("maintenance")
    if not settings.workflow_features.get("maintenance") or not state or state["task"] != data.get("task_id"):
        return None
    stamps = _stamps(settings, scope)
    if stamps == state["stamps"]:
        return None
    findings, signatures = _audit(settings, scope, state)
    data["maintenance"] = {**state, "last": signatures, "stamps": stamps}
    if findings:
        rest = f" (+{len(findings) - 3} more, run knowledge check --changed)." if len(findings) > 3 else ""
        return f"Knowledge maintenance ({state['task']}): " + " ".join(findings[:3]) + rest
    return None


def add_parser(subparsers):
    knowledge = subparsers.add_parser("knowledge", help="Inspect canonical records without modifying them")
    parser = knowledge.add_subparsers(required=True).add_parser("check")
    parser.add_argument("path", nargs="?", default=".")
    parser.add_argument("--profile")
    parser.add_argument("--session-id")
    parser.add_argument("--provider", choices=("codex", "claude"))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--changed", action="store_true")
    mode.add_argument("--full", action="store_true")
    parser.set_defaults(handler=_run)


def _run(args):
    from .cli import profile_for
    from .guard import Sessions

    project, path, _ = profile_for(args.path, args.profile)
    settings = Profile.load(path)
    if not settings.workflow_features.get("maintenance"):
        raise ValueError("Enable workflow_features.maintenance for this project.")
    scope = Scope(project.worktree, True)
    state = None
    if args.changed:
        if not args.provider or not args.session_id:
            raise ValueError("--changed requires the bound --provider and --session-id.")
        session = Sessions(settings, scope, args.session_id)
        data = session.active_snapshot(session.path(args.provider))
        session.load_documents(data, args.provider)
        state = data.get("maintenance")
        if not state:
            raise ValueError("Bind a task in this worktree with maintenance enabled first.")
    findings, _ = _audit(settings, scope, state, full=args.full, explicit=True)
    print("\n".join(findings) or "No findings in the inspected scope.")
    return 0
