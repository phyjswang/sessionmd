from ..model import FormatError, Message, Session, message_time, records, required, text_blocks, tree_messages
from .discovery import raise_error, recursive_files


def candidates(root, on_error=raise_error):
    return recursive_files(root, '*.jsonl', on_error)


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
    for row in rows:
        msg = None
        if row.get('type') == 'message':
            payload = row['message']
            role = payload.get('role')
            if role in ('assistant', 'user'):
                text = text_blocks(payload.get('content'), session.warnings)
                if text:
                    msg = Message(role, text, is_final=role == 'assistant' and payload.get('stopReason') == 'stop',
                                  timestamp=message_time(row.get('timestamp'), epoch_ms=payload.get('timestamp')))
        # Invisible entries (including compaction) still connect tree edges.
        nodes.append((row.get('id'), row['parentId'], msg))
    session.messages, session.branched = tree_messages(nodes)
    return session
