"""CLI only. Select one transcript per conversation; never concatenate variants."""
import re
from pathlib import Path

from ..model import FormatError, Message, Session, TurnStats, message_time, records, required, setting

from .discovery import entries, raise_error

LOGS = Path('.system_generated/logs')
FULL = 'transcript_full.jsonl'
SHORT = 'transcript.jsonl'


def candidates(root, on_error=raise_error):
    covered = set()
    for session_dir in entries(root / 'brain', on_error):
        try:
            if not session_dir.is_dir():
                continue
            for name in (FULL, SHORT):
                path = session_dir / LOGS / name
                try:
                    path.stat()
                except FileNotFoundError:
                    continue
                covered.add(session_dir.name)
                yield path
                break
        except OSError as exc:
            on_error(exc)
    for db in entries(root / 'conversations', on_error):
        if db.suffix == '.db' and db.stem not in covered:
            yield db


def parse(path, owns, identity):
    sid, cwd, child, count = identity
    if child or (path.suffix == '.db' and count == 0):
        return None
    if not cwd:
        raise FormatError('Antigravity origin missing or ambiguous; configure antigravity_projects')
    if not owns(cwd):
        return None
    if path.suffix == '.db':
        raise FormatError('Antigravity trajectory has no readable brain transcript')
    session = Session('antigravity', sid, cwd, None)
    last_step = -1
    planner = None
    turn = None
    for row in records(path):
        step = row.get('step_index')
        if type(step) is not int or step <= last_step:
            raise FormatError('ambiguous Antigravity step order')
        if step != last_step + 1:
            turn = None  # Missing steps may include a prompt or model call.
        last_step = step
        if session.created_at is None:
            session.created_at = row.get('created_at')
        if row.get('type') == 'USER_INPUT' and row.get('source') == 'USER_EXPLICIT':
            text = required(row.get('content'), 'user request')
            if text.startswith('<USER_REQUEST>'):
                request = text[len('<USER_REQUEST>'):]
                # A tag mentioned inside the metadata is not a request boundary.
                boundary = re.search(r'</USER_REQUEST>\s*(?=<ADDITIONAL_METADATA>|\Z)', request)
                if boundary is None:
                    raise FormatError('unrecognized Antigravity user request wrapper')
                text = request[:boundary.start()].removeprefix('\n').removesuffix('\n')
            elif '<ADDITIONAL_METADATA>' in text:
                raise FormatError('unrecognized Antigravity user request wrapper')
            planner = None
            turn = TurnStats(message_time(row.get('created_at')))
            session.messages.append(Message('user', text, timestamp=turn.started))
        elif row.get('type') == 'PLANNER_RESPONSE' and row.get('source') == 'MODEL':
            # A later planner step in the same turn supersedes the candidate,
            # even when the new step is tool-only or still in progress.
            if planner is not None:
                planner.is_final = False
            recorded = message_time(row.get('created_at'))
            if turn is not None:
                calls = row.get('tool_calls', [])
                count = len(calls) if isinstance(calls, list) else None
                truncated = row.get('truncated_fields')
                if isinstance(truncated, list) and 'tool_calls' in truncated:
                    count = None
                turn = turn.record(recorded, count, (row.get('input_tokens'), row.get('cache_read_tokens', 0)),
                                   row.get('output_tokens'))
            content = row.get('content')
            if content is not None:
                if not isinstance(content, str) or '\x00' in content:
                    raise FormatError('missing or invalid assistant response')
                if content.strip():
                    planner = Message('assistant', content, is_final=row.get('status') == 'DONE' and not row.get('tool_calls'),
                                      model=setting(row.get('model')), thinking_level=setting(row.get('thinking_level')),
                                      timestamp=recorded)
                    if planner.is_final:
                        planner.stats = turn
                    session.messages.append(planner)
    return session
