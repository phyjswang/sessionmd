"""Provider-neutral model. Exceptions are safe to show without native payloads."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path


class Problem(ValueError):
    pass


class FormatError(Problem):
    pass


@dataclass(frozen=True)
class TurnStats:
    started: datetime | None
    ended: datetime | None = None
    tokens: tuple[int, int] | None = (0, 0)
    calls: int | None = 0

    def record(self, ended, calls, inputs, output):
        """Return a branch-local snapshot. Never report a partial token sum."""
        tokens = None
        if self.tokens is not None and all(type(n) is int and n >= 0 for n in (*inputs, output)):
            tokens = self.tokens[0] + sum(inputs), self.tokens[1] + output
        calls = None if self.calls is None or calls is None else self.calls + calls
        return TurnStats(self.started, ended, tokens, calls)


@dataclass
class Message:
    role: str
    text: str
    label: str | None = None
    is_final: bool = False
    tree_parent: int | str | None = None
    timestamp: datetime | None = None
    model: str | None = None
    thinking_level: str | None = None
    stats: TurnStats | None = None


@dataclass
class Session:
    provider: str
    native_id: str
    cwd: str
    created_at: str | None
    messages: list[Message] = field(default_factory=list)
    parent_id: str | None = None
    warnings: list[str] = field(default_factory=list)
    branched: bool = False


# Normalize fractional seconds for Python 3.10; headings still display whole seconds.
_ISO_TIME = re.compile(r'(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:[0-5]\d)')
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def message_time(iso, *, epoch_ms=None):
    """Return a recorded UTC time, never the export time or an assumed local timezone."""
    if type(epoch_ms) is int:
        try:
            return _EPOCH + timedelta(milliseconds=epoch_ms)
        except OverflowError:
            pass  # Pi may still have a usable timestamp on the enclosing entry.
    match = _ISO_TIME.fullmatch(iso) if isinstance(iso, str) else None
    if match:
        try:
            fraction = (match[2] or '')[:6].ljust(6, '0')
            zone = match[3].replace('Z', '+00:00')
            return datetime.fromisoformat(match[1] + '.' + fraction + zone).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    return None


def records(path: Path):
    with path.open('rb') as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line.decode('utf-8'))
            except (UnicodeError, ValueError, RecursionError):
                why = 'partial trailing record' if not line.endswith(b'\n') else 'malformed JSONL'
                raise FormatError(f'{why} at line {number}') from None
            if not isinstance(row, dict):
                raise FormatError(f'expected object at line {number}')
            yield row


def required(value, label):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise FormatError(f'missing or invalid {label}')
    return value


def setting(value):
    """Only short, printable identifiers can go into a Markdown heading/code span."""
    if isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable() and '`' not in value:
        return value.strip() or None
    return None


def text_blocks(content, warnings):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise FormatError('invalid message content')
    parts = []
    for block in content:
        if not isinstance(block, dict):
            raise FormatError('invalid message block')
        kind = block.get('type')
        if kind in ('text', 'Text', 'input_text', 'output_text'):
            if not isinstance(block.get('text'), str):
                raise FormatError('invalid text block')
            parts.append(block['text'])
        elif kind in ('image', 'local_image', 'input_image', 'document', 'audio', 'file'):
            parts.append('[Non-text attachment omitted]')
        elif kind not in ('tool_use', 'tool_result', 'thinking', 'redacted_thinking', 'toolCall', 'toolResult'):
            if 'Unrecognized content block omitted' not in warnings:
                warnings.append('Unrecognized content block omitted')
    return '\n\n'.join(parts)


def _entry_label(index, parent):
    origin = 'root' if parent is None else f'after {parent}'
    return f'Entry {index} ({origin})'


def final_dialogue(messages):
    """Keep original entry numbers, bypassing hidden parents in branched histories."""
    hidden = {}
    for index, msg in enumerate(messages, 1):
        parent = hidden.get(msg.tree_parent, msg.tree_parent)
        if msg.role == 'assistant' and not msg.is_final:
            hidden[index] = parent
        elif parent != msg.tree_parent:
            yield replace(msg, label=_entry_label(index, parent), tree_parent=parent)
        else:
            yield msg


def tree_messages(nodes):
    """Collapse invisible entries. In a fork label visible nodes by predecessor.

    Numbers, rather than untrusted native IDs, are stable and safe as headings.
    A missing parent is not assumed to be the previous message.
    """
    nearest = {None: None}
    children = set()
    branched = False
    messages = []
    parents = []
    for key, parent, msg in nodes:
        if not isinstance(key, str) or not key or key in nearest:
            raise FormatError('missing or duplicate tree entry ID')
        if parent is not None and not isinstance(parent, str):
            raise FormatError('invalid parent ID')
        previous = nearest.get(parent, 'unavailable')
        if previous == 'unavailable':
            branched = True
        if msg is not None:
            if previous in children:
                branched = True
            children.add(previous)
            parents.append(previous)
            messages.append(msg)
            nearest[key] = len(messages)
        else:
            nearest[key] = previous
    if branched:
        for i, (msg, parent) in enumerate(zip(messages, parents), 1):
            msg.tree_parent = parent
            msg.label = _entry_label(i, parent)
    return messages, branched
