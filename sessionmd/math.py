"""Conservative Markdown prose normalization. Keep code examples literal."""
import re

_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
_QUOTE = re.compile(r'^(?: {0,3}>[ \t]?)+')
_TOKENS = re.compile(r'`+|\\[()\[\]]|\$+')
_LINK_TOKENS = re.compile(_TOKENS.pattern + r'|\[|\]')
# Remove only the local URI prefix, never producing a //host destination.
_LOCAL_FILE = re.compile(r'\([ \t]*<?(?P<prefix>file://(?:localhost)?)(?=/(?!/))', re.I)


def _escaped(s, pos):
    start = pos
    while pos and s[pos - 1] == '\\':
        pos -= 1
    return (start - pos) % 2 == 1


def _prose(s, local_file_links):
    # Mark code spans by equal-length runs; unmatched backticks are literal.
    tokens = list((_LINK_TOKENS if local_file_links else _TOKENS).finditer(s))
    following = {}
    ends = {}
    later_close = set()
    paired = set()
    for i in reversed(range(len(tokens))):
        m = tokens[i]
        t = m.group()
        if t.startswith('$') and not _escaped(s, m.start()):
            if t in later_close:
                paired.add(i)
            if m.start() and not s[m.start()-1].isspace() and not s[m.end():m.end()+1].isdigit():
                later_close.add(t)
        if t.startswith('`'):
            ends[i] = following.get(t)
            following[t] = i
    edits = []
    opening = None
    dollar = None
    brackets = 0
    i = 0
    while i < len(tokens):
        m = tokens[i]
        t = m.group()
        if not _escaped(s, m.start()):
            if t.startswith('`') and ends[i] is not None:
                opening = None
                i = ends[i] + 1
                continue
            if t in ('[', ']'):
                if not dollar and opening is None:
                    if t == '[':
                        brackets += 1
                    elif brackets:
                        brackets -= 1
                        dest = _LOCAL_FILE.match(s, m.end())
                        if dest:
                            edits.append((*dest.span('prefix'), ''))
            elif t.startswith('$'):
                opening = None
                if dollar == t and m.start() and not s[m.start()-1].isspace():
                    dollar = None
                elif dollar is None and m.end() < len(s) and not s[m.end()].isspace():
                    # An unmatched currency sign or shell variable should not start math.
                    if i in paired:
                        dollar = t
            elif not dollar:
                if t in (r'\(', r'\['):
                    opening = m
                elif opening and (opening.group(), t) in ((r'\(', r'\)'), (r'\[', r'\]')):
                    body = s[opening.end():m.start()]
                    if body.strip():
                        if t == r'\)' and '\n' not in body:
                            edits.append((opening.start(), m.end(), '$' + body.strip() + '$'))
                        elif t == r'\]':
                            start = '' if opening.start() == 0 or s[opening.start()-1] == '\n' else '\n'
                            end = '' if m.end() == len(s) or s[m.end()] == '\n' else '\n'
                            edits.append((opening.start(), m.end(), start + '$$\n' + body.strip('\n') + '\n$$' + end))
                    opening = None
                else:
                    opening = None
        i += 1
    out = []
    pos = 0
    for a, b, value in edits:
        out.extend((s[pos:a], value))
        pos = b
    return ''.join(out) + s[pos:]


def normalize_markdown(text, *, local_file_links=False):
    out, prose = [], []
    fence = None
    fence_quote_depth = 0
    display_end = None

    def flush():
        if prose:
            out.append(_prose(''.join(prose), local_file_links))
            prose.clear()

    for line in text.splitlines(keepends=True):
        quote = _QUOTE.match(line)
        depth = quote.group().count('>') if quote else 0
        if fence and depth < fence_quote_depth:
            fence = None  # the surrounding quote ended
        body = _QUOTE.sub('', line).rstrip('\r\n')
        marker = _FENCE.match(body if fence else re.sub(r'^ {0,3}(?:[-*+]|\d+[.)]) +', '', body))
        if fence:
            out.append(line)
            if depth == fence_quote_depth and marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
        elif display_end:
            (out if display_end == '$$' else prose).append(line)
            if body.strip() == display_end:
                display_end = None
                flush()
        elif line.rstrip('\r\n') in ('$$', r'\['):
            flush()
            display_end = '$$' if body == '$$' else r'\]'
            (out if display_end == '$$' else prose).append(line)
        elif marker and not (marker[1][0] == '`' and '`' in marker[2]):
            flush()
            fence = marker[1]
            fence_quote_depth = depth
            out.append(line)
        elif quote and (r'\[' in line or r'\]' in line):
            flush()
            out.append(line)  # don't move display delimiters outside their quote
        elif body.startswith(('    ', '\t')) or not body.strip():
            flush()
            out.append(line)
        else:
            prose.append(line)
    flush()
    return ''.join(out)


def normalize_math(text):
    return normalize_markdown(text)
