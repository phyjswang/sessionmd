from ..model import FormatError, Message, Session, message_time, records, required, setting, text_blocks
from .discovery import raise_error, recursive_files


def candidates(root, on_error=raise_error):
    return recursive_files(root, 'rollout-*.jsonl', on_error)


def parse(path, owns):
    rows = records(path)
    header = next(rows, {})
    if header.get('type') != 'session_meta':
        raise FormatError('missing initial Codex session metadata')
    meta = header['payload']
    cwd = required(meta.get('cwd'), 'origin')
    if not owns(cwd):
        return None
    session = Session('codex', required(meta.get('id'), 'session ID'), cwd,
                      meta.get('timestamp') or header.get('timestamp'), parent_id=meta.get('forked_from_id'))
    if isinstance(meta.get('source'), dict) and 'subagent' in meta['source']:
        return None
    # Each turn can come from a different CLI version after resume. Rank its streams
    # separately. Raw user response_items also contain injected developer context.
    streams = []
    seen = set()
    # At rollback boundaries the native count is reliable, but missing turns can
    # make reconstructing a precise parent impossible. Label segments, don't guess.
    segment = None
    model = level = None
    last_completed = None

    def flush(last=None, completion_time=None):
        nonlocal last_completed
        # Match the nth occurrence across representations. Keep its first
        # observed position but take the preferred copy's metadata. A partial
        # higher-priority stream must not suppress a distinct final answer.
        copies = {}
        counts = {}
        user_rank = min((rank for rank, msg in streams if msg.role == 'user'), default=None)
        for rank, msg in streams:
            if msg.role == 'user' and rank != user_rank:
                continue  # attachment representations may use different text
            key = (msg.role, msg.text)
            occurrence = counts.get((rank, key), 0)
            counts[rank, key] = occurrence + 1
            slot = key, occurrence
            if slot not in copies:
                copies[slot] = rank, msg
            else:
                old_rank, old = copies[slot]
                preferred, other = (msg, old) if rank < old_rank else (old, msg)
                preferred.is_final |= other.is_final
                preferred.timestamp = preferred.timestamp or other.timestamp
                preferred.model = preferred.model or other.model
                preferred.thinking_level = preferred.thinking_level or other.thinking_level
                copies[slot] = min(rank, old_rank), preferred
        chosen = [msg for _, msg in copies.values()]
        if isinstance(last, str) and last:
            matches = [m for m in reversed(chosen) if m.role == 'assistant' and m.text == last]
            reply = next((m for m in matches if m.is_final), matches[0] if matches else None)
            if reply is None and not chosen and last_completed is not None and last_completed.text == last:
                reply = last_completed  # repeated completion, not an identical answer to a new turn
            if reply is None:
                reply = Message('assistant', last, model=model, thinking_level=level)
                chosen.append(reply)
            reply.is_final = True
            if reply.timestamp is None:
                reply.timestamp = message_time(completion_time)
            last_completed = reply
        else:
            last_completed = None
        session.messages.extend(chosen)
        if segment:
            for msg in chosen:
                msg.label = segment
        streams.clear()
        seen.clear()

    for row in rows:
        p = row.get('payload') or {}
        if not isinstance(p, dict):
            continue
        if row.get('type') == 'session_meta' and (p.get('id'), p.get('cwd')) != (session.native_id, cwd):
            raise FormatError('conflicting Codex session headers')
        if row.get('type') == 'turn_context':
            last_completed = None
            model, level = setting(p.get('model')), setting(p.get('effort'))
            continue
        if row.get('type') == 'response_item' and p.get('type') == 'message' and p.get('role') == 'assistant':
            if p.get('phase') in (None, 'commentary', 'final_answer') and p.get('channel') in (None, 'final', 'commentary') and p.get('recipient') in (None, 'all'):
                text = text_blocks(p.get('content'), session.warnings)
                if text:
                    final = p.get('phase') == 'final_answer' or p.get('channel') == 'final'
                    streams.append((2, Message('assistant', text, is_final=final, model=model, thinking_level=level,
                                               timestamp=message_time(row.get('timestamp')))))
            continue
        if row.get('type') != 'event_msg':
            continue
        kind = p.get('type')
        if kind == 'thread_rolled_back':
            count = p.get('num_turns')
            if type(count) is not int or count < 0:
                raise FormatError('ambiguous Codex rollback count')
            flush()
            model = level = None
            if count:
                session.branched = True
                for msg in session.messages:
                    if not msg.label:
                        msg.label = 'Before rollback'
                segment = f'After rollback at entry {len(session.messages)} ({count} user turns removed)'
            continue
        if kind in ('task_started', 'task_complete', 'turn_aborted'):
            flush(p.get('last_agent_message') if kind == 'task_complete' else None, row.get('timestamp'))
            model = level = None
            continue
        if kind == 'item_completed':
            item = p.get('item') or {}
            role = {'UserMessage': 'user', 'AgentMessage': 'assistant'}.get(item.get('type'))
            if not role:
                continue
            key = (role, item.get('id'))
            if key[1] and key in seen:
                continue
            seen.add(key)
            text = text_blocks(item.get('content'), session.warnings)
            phase = item.get('phase')
            rank = 0
        elif kind in ('user_message', 'agent_message'):
            role = 'user' if kind == 'user_message' else 'assistant'
            text = text_blocks(p.get('message', ''), session.warnings)
            if role == 'user' and (p.get('images') or p.get('local_images')):
                text = (text + '\n\n' if text else '') + '[Non-text attachment omitted]'
            phase = p.get('phase')
            rank = 1
        else:
            continue
        if text:
            msg = Message(role, text, is_final=role == 'assistant' and phase == 'final_answer',
                          timestamp=message_time(row.get('timestamp')))
            if role == 'assistant':
                msg.model, msg.thinking_level = model, level
            streams.append((rank, msg))
    flush()
    if not session.messages:
        session.warnings.append('No persisted user-facing Codex events')
    return session
