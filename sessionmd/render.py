import hashlib
import re
import unicodedata
from datetime import date

import yaml

from .math import normalize_markdown
from .model import final_dialogue


def title(session):
    for msg in session.messages:
        if msg.role == 'user' and msg.text.strip():
            return ' '.join(msg.text.strip().splitlines()[0].split())[:80]
    return 'Untitled session'


def filename(session):
    raw = session.native_id
    safe_id = raw if re.fullmatch(r'[a-zA-Z0-9_-]{1,96}', raw) else '~' + hashlib.sha256(raw.encode()).hexdigest()
    slug = unicodedata.normalize('NFKD', title(session)).encode('ascii', 'ignore').decode().lower()
    slug = re.sub('[^a-z0-9]+', '-', slug)[:60].strip('-') or 'session'
    try:
        raw_date = session.created_at[:10] if isinstance(session.created_at, str) else ''
        day = date.fromisoformat(raw_date).isoformat()
    except ValueError:
        day = 'undated'
    return f'{day}--{slug}--{safe_id}.md'


def stats_line(stats, provider):
    parts = []
    if stats.started is not None and stats.ended is not None and stats.ended >= stats.started:
        seconds = f'{(stats.ended - stats.started).total_seconds():.1f}'.removesuffix('.0')
        label = 'To final step' if provider == 'antigravity' else 'Elapsed'
        parts.append(f'{label}: {seconds}s')
    if stats.tokens is not None:
        incoming, outgoing = stats.tokens
        parts.append(f'Tokens: {incoming:,} in / {outgoing:,} out')
    if stats.calls is not None:
        parts.append(f'Tool calls: {stats.calls}')
    return ' · '.join(parts)


def render(session, project, *, final_replies_only=True, timestamps=False, turn_stats=False, output_dir=None):
    meta = dict(provider=session.provider, session_id=session.native_id, project=project.name, cwd=session.cwd)
    if final_replies_only:
        meta['view'] = 'final-replies-only'
    if session.created_at:
        meta['created_at'] = session.created_at
    if session.parent_id:
        meta['parent_session'] = session.parent_id
    if session.warnings:
        meta['warnings'] = session.warnings
    sections = ['---\n' + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False) + '---', '# ' + title(session)]
    if session.branched:
        sections.append('Branched history. Labels distinguish alternate paths or rollback boundaries; the active branch is unknown.')
    messages = final_dialogue(session.messages) if final_replies_only else session.messages
    for msg in messages:
        heading = '## ' + msg.role.capitalize()
        if msg.role == 'assistant':
            if msg.model:
                heading += f' — Model: `{msg.model}`'
            if msg.thinking_level:
                heading += f' — Thinking: `{msg.thinking_level}`'
        if timestamps and msg.timestamp is not None:
            heading += f' — {msg.timestamp:%Y-%m-%d %H:%M:%S} UTC'
        if msg.label:
            heading += ' — ' + msg.label
        sections.append(heading)
        if turn_stats and msg.is_final and msg.stats is not None:
            if line := stats_line(msg.stats, session.provider):
                sections.append('> ' + line)
        sections.append(normalize_markdown(msg.text, local_file_links=session.provider == 'antigravity',
                                           cwd=session.cwd, output_dir=output_dir, project_root=project))
    return '\n\n'.join(sections) + '\n'
