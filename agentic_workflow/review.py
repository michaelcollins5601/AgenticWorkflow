"""Advisory independent review evidence. No reviewer is launched from this module."""
from __future__ import annotations

import json

from .profile import text_field
from .validation import common_options, task


def required(level: int, consequential: bool) -> bool:
    return level == 3 or (level == 2 and consequential)


def reminder(data: dict) -> str | None:
    if not required(data.get('level'), data.get('approval_required')):
        return None
    revision = data.get('mutation_count', 0)
    if not revision:
        return None
    row = data.get('independent_review', {})
    current = row.get('mutation') == revision and row.get('spec') == data.get('approved_digest')
    if current and row.get('status') == 'reviewed':
        return None
    risk = row.get('severity') if row.get('status') == 'open' else None
    key = [revision, risk, row.get('fingerprint'), data.get('approved_digest')]
    if data.get('review_warned') != key:
        data['review_warned'] = key
        issue = f'Open {risk} finding. ' if risk else ''
        return issue + 'Independent review pending. Verify the current scope and record real evidence before handoff.'
    return None


def review(args) -> int:
    work = task(args)
    is_required = required(work.data['level'], work.data.get('approval_required'))
    record = any(item is not None for item in (
        args.reviewer, args.fingerprint, args.evidence, args.disposition, args.severity))
    if not is_required and not record:
        print(json.dumps({'status':'not-required'}))
        return 0
    scope = work.fingerprint()
    previous = work.data.get('independent_review', {})
    if not record:
        status = 'pending'
        if previous:
            status = previous['status'] if previous['fingerprint'] == scope['fingerprint'] else 'stale'
        print(json.dumps({**scope, 'status':status, 'prior':previous}))
        return 0
    if args.fingerprint != scope['fingerprint']:
        raise ValueError('Supply the fingerprint originally reviewed. Refresh stale reviews first.')
    reviewer = text_field(args.reviewer, 'reviewer', max_length=240).strip()
    if reviewer.casefold() in {args.session_id.casefold(), f'{args.provider}:{args.session_id}'.casefold(),
                               'self','none','unknown','pending'}:
        raise ValueError('Identify an independent reviewer.')
    evidence = text_field(args.evidence, 'evidence', max_length=1000).strip()
    if not args.disposition or not args.severity:
        raise ValueError('Supply a severity and disposition.')
    if (args.severity == 'none') != (args.disposition == 'accepted'):
        raise ValueError('Use accepted only with no findings. Use open or resolved for a finding.')
    if previous.get('status') == 'open' and args.disposition == 'accepted':
        raise ValueError('Document the resolution of open findings before closing review.')
    row = {**scope, 'reviewer':reviewer, 'evidence':evidence, 'severity':args.severity,
           'disposition':args.disposition, 'status':'open' if args.disposition == 'open' else 'reviewed'}
    with work.session.state(args.provider) as state:
        if not work.current(state) or state.get('independent_review', {}) != previous:
            raise ValueError('Task or review changed during recording. Recheck the scope.')
        state['independent_review'] = row
        state.pop('review_warned', None)
    print(json.dumps(row))
    return 0


def add_parser(subparsers) -> None:
    command = subparsers.add_parser('review', help='Inspect review scope or record an independent review reference')
    common_options(command)
    command.add_argument('--fingerprint')
    command.add_argument('--reviewer')
    command.add_argument('--evidence')
    command.add_argument('--severity', choices=('none','low','medium','high'))
    command.add_argument('--disposition', choices=('accepted','open','resolved'))
    command.set_defaults(handler=review, feature='review')
