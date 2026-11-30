"""Fixture-tested Claude Code prototype; intentionally outside the runtime package."""
from sessionmd.model import FormatError, Message, Session, records, required, text_blocks, tree_messages


def candidates(root):
    # Subagents under <session>/subagents/ are separate, often synthetic tasks.
    return root.glob('*/*.jsonl')


_WRAPPERS = ('<local-command-', '<command-name>', '<command-message>', '<system-reminder>',
             '<task-notification>', '<teammate-message', '<bash-input>', '<bash-stdout>')


def parse(path, owns):
    session = None
    nodes = []
    for row in records(path):
        kind = row.get('type')
        if row.get('isSidechain') or row.get('agentId'):
            continue
        if kind in ('assistant', 'user') and not row.get('uuid'):
            raise FormatError('missing Claude dialogue entry ID')
        if kind not in ('assistant', 'user', 'system', 'progress') or not row.get('uuid'):
            continue
        if session is None:
            if kind not in ('assistant', 'user'):
                if 'parentUuid' in row:
                    nodes.append((row['uuid'], row.get('parentUuid'), None))
                continue
            cwd = required(row.get('cwd'), 'initial Claude cwd')
            if not owns(cwd):
                return None
            session = Session('claude', required(row.get('sessionId'), 'session ID'), cwd, row.get('timestamp'))
        if row.get('sessionId', session.native_id) != session.native_id:
            raise FormatError('multiple Claude session IDs in one transcript')
        msg = None
        if kind in ('assistant', 'user') and not any(row.get(k) for k in (
                'isMeta', 'isCompactSummary', 'isVisibleInTranscriptOnly', 'toolUseResult', 'sourceToolAssistantUUID')):
            payload = row.get('message') or {}
            if payload.get('role') == kind and payload.get('model') != '<synthetic>':
                content = payload.get('content')
                if kind == 'user' and isinstance(content, list):
                    content = [b for b in content if not (isinstance(b, dict) and b.get('type') == 'text'
                               and isinstance(b.get('text'), str) and b['text'].lstrip().startswith(_WRAPPERS))]
                text = text_blocks(content, session.warnings)
                if text and not (kind == 'user' and text.lstrip().startswith(_WRAPPERS)):
                    msg = Message(kind, text)
        nodes.append((row['uuid'], row.get('parentUuid'), msg))
    if session:
        session.messages, session.branched = tree_messages(nodes)
    return session
