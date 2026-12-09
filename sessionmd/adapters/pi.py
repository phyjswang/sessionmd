from ..model import FormatError, Message, Session, TurnStats, message_time, records, required, setting, text_blocks, tree_messages
from .discovery import raise_error, recursive_files


def candidates(root, on_error=raise_error):
    return recursive_files(root, '*.jsonl', on_error)


def record_call(turn, row, payload):
    usage = payload.get('usage')
    usage = usage if isinstance(usage, dict) else {}
    content = payload['content']
    calls = sum(b.get('type') == 'toolCall' for b in content) if isinstance(content, list) else 0
    # The assistant message clock is request start, not completion.
    end = message_time(row.get('timestamp'))
    start_ms, duration = payload.get('timestamp'), payload.get('durationMs')
    if type(start_ms) is int and type(duration) is int and duration >= 0:
        end = message_time(None, epoch_ms=start_ms + duration) or end
    return turn.record(end, calls, (usage.get('input'), usage.get('cacheRead', 0), usage.get('cacheWrite', 0)),
                       usage.get('output'))


def parse(path, owns):
    rows = records(path)
    header = next(rows, {})
    if header.get('type') != 'session':
        raise FormatError('missing Pi session header')
    cwd = required(header.get('cwd'), 'origin')
    if not owns(cwd):
        return None
    if header.get('version') not in (2, 3):
        raise FormatError('unsupported Pi session version')
    session = Session('pi', required(header.get('id'), 'session ID'), cwd, header.get('timestamp'),
                      parent_id=header.get('parentSession'))
    nodes = []
    states = {}  # Each branch inherits its own settings and unfinished turn.
    for row in rows:
        key, parent = row.get('id'), row['parentId']
        model, level, turn = states.get(parent, (None, None, None))
        kind = row.get('type')
        msg = None
        if kind == 'model_change':
            model = setting(row.get('modelId'))
        elif kind == 'thinking_level_change':
            level = setting(row.get('thinkingLevel'))
        elif kind == 'message':
            payload = row['message']
            role = payload.get('role')
            if role in ('assistant', 'user'):
                text = text_blocks(payload.get('content'), session.warnings)
                recorded = message_time(row.get('timestamp'), epoch_ms=payload.get('timestamp'))
                if role == 'user':
                    turn = TurnStats(recorded)
                elif turn is not None:
                    turn = record_call(turn, row, payload)
                final = role == 'assistant' and payload.get('stopReason') == 'stop'
                if text:
                    msg = Message(role, text, is_final=final, timestamp=recorded, stats=turn if final else None)
                    if role == 'assistant':
                        msg.model = setting(payload.get('responseModel')) or setting(payload.get('model')) or model
                        msg.thinking_level = (setting(payload.get('thinkingLevel'))
                                              or setting(payload.get('providerThinkingLevel')) or level)
                if final:
                    turn = None
        states[key] = model, level, turn
        # Invisible entries (including compaction) still connect tree edges.
        nodes.append((key, parent, msg))
    session.messages, session.branched = tree_messages(nodes)
    return session
