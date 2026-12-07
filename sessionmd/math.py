"""Conservative Markdown prose normalization. Keep code examples literal."""
import os
import re
from pathlib import Path
from urllib.parse import unquote

_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
_QUOTE = re.compile(r'^(?: {0,3}>[ \t]?)+')
_TOKENS = re.compile(r'`+|\\[()\[\]]|\$+')
_LINK_TOKENS = re.compile(_TOKENS.pattern + r'|\[|\]')
_SCHEME = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*:')
# Match only local file URIs, never producing a //host destination.
_LOCAL_URI = re.compile(r'^file://(?:localhost)?(?=/(?!/))', re.I)
_CM_ESCAPE = re.compile(r'\\([!"#$%&\'()*+,\-./:;<=>?@\[\\\]^_`{|}~])')
_OPT_WS = re.compile(r'[ \t]*(?:\r?\n[ \t]*)?')
_REQ_WS = re.compile(r'(?:[ \t]+(?:\r?\n[ \t]*)?|\r?\n[ \t]*)')
_CM_PUNCT = set('!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~')


def _escaped(s, pos):
    start = pos
    while pos and s[pos - 1] == '\\':
        pos -= 1
    return (start - pos) % 2 == 1


def _parse_link(s, pos):
    if pos >= len(s) or s[pos] != '(':
        return None
    i = _OPT_WS.match(s, pos + 1).end()
    if i >= len(s):
        return None
    if s[i] == '<':
        start = i
        j = i + 1
        while j < len(s):
            ch = s[j]
            if ch in '<\r\n':
                return None
            if ch == '\\' and j + 1 < len(s) and s[j + 1] not in '\r\n':
                j += 2
                continue
            if ch == '>':
                raw, end, angle = s[i + 1:j], j + 1, True
                break
            j += 1
        else:
            return None
    else:
        start = j = i
        depth = 0
        while j < len(s):
            ch = s[j]
            if ord(ch) <= 0x20 or ch == '\x7f':
                break
            if ch == '\\' and j + 1 < len(s) and s[j + 1] in _CM_PUNCT:
                j += 2
                continue
            if ch == '(':
                depth += 1
            elif ch == ')':
                if depth == 0:
                    break
                depth -= 1
            j += 1
        if j == start or depth != 0:
            return None
        raw, end, angle = s[start:j], j, False
    k = _OPT_WS.match(s, end).end()
    if k < len(s) and s[k] == ')':
        return start, end, raw, angle
    ws = _REQ_WS.match(s, end)
    if not ws:
        return None
    k = ws.end()
    if k >= len(s) or s[k] not in '"\'(':
        return None
    close = ')' if s[k] == '(' else s[k]
    k += 1
    while k < len(s):
        ch = s[k]
        if ch == '\\' and k + 1 < len(s):
            k += 2
            continue
        if close == ')' and ch == '(':
            return None
        if ch == close:
            k = _OPT_WS.match(s, k + 1).end()
            return (start, end, raw, angle) if k < len(s) and s[k] == ')' else None
        k += 1
    return None


def _encode_link_path(path, angle):
    unsafe = '<>\\#?%\x7f' if angle else '<>()\\#?%\x7f'
    out = []
    for ch in path:
        code = ord(ch)
        if (code < 0x20 if angle else code <= 0x20) or ch in unsafe:
            out.append(''.join(f'%{b:02X}' for b in ch.encode('utf-8')))
        else:
            out.append(ch)
    return ''.join(out)


def _link_rewriter(local_file_links, cwd, output_dir, project_root):
    if not local_file_links and not (cwd and output_dir):
        return None
    rebase = None
    if cwd and output_dir:
        try:
            cwd_raw = Path(os.path.abspath(cwd))
            cwd_resolved = Path(cwd).resolve()
            out_resolved = Path(output_dir).resolve()
            root_resolved = Path(project_root).resolve() if project_root is not None else cwd_resolved
            boundary = root_resolved if cwd_resolved.is_relative_to(root_resolved) else cwd_resolved
            rebase = (cwd_raw, cwd_resolved, out_resolved, boundary)
        except OSError:
            rebase = None
    if not local_file_links and rebase is None:
        return None

    def resolve_existing(path_part, *, absolute):
        if rebase is None:
            return None
        cwd_raw, cwd_resolved, out_resolved, boundary = rebase
        decoded = unquote(_CM_ESCAPE.sub(r'\1', path_part))
        if not decoded or '\x00' in decoded:
            return None
        trailing = decoded.endswith('/')
        try:
            if absolute:
                norm = Path(os.path.normpath(decoded))
                if norm.is_relative_to(cwd_raw):
                    logical = cwd_resolved / norm.relative_to(cwd_raw)
                elif norm.is_relative_to(boundary):
                    logical = norm
                else:
                    parent = norm.parent.resolve()
                    logical = parent / norm.name if norm.name else parent
            else:
                logical = Path(os.path.normpath(cwd_resolved / decoded))
            if not logical.is_relative_to(boundary) or not logical.exists():
                return None
        except OSError:
            return None
        rel = Path(os.path.relpath(logical, out_resolved)).as_posix()
        if trailing and not rel.endswith('/'):
            rel += '/'
        return rel

    def rewrite(raw, angle):
        if not raw:
            return None
        split = re.search(r'[?#]', raw)
        path_part, suffix = (raw[:split.start()], raw[split.start():]) if split else (raw, '')
        if not path_part:
            return None
        local = _LOCAL_URI.match(path_part)
        if local:
            rel = resolve_existing(path_part[local.end():], absolute=True)
            if rel is not None:
                dest = _encode_link_path(rel, angle) + suffix
                return f'<{dest}>' if angle else dest
            if local_file_links:
                stripped = raw[local.end():]
                return f'<{stripped}>' if angle else stripped
            return None
        if _SCHEME.match(path_part) or path_part.startswith('//'):
            return None
        rel = resolve_existing(path_part, absolute=path_part.startswith('/'))
        if rel is None:
            return None
        dest = _encode_link_path(rel, angle) + suffix
        return f'<{dest}>' if angle else dest

    return rewrite


def _prose(s, rewrite_link):
    # Mark code spans by equal-length runs; unmatched backticks are literal.
    tokens = list((_LINK_TOKENS if rewrite_link else _TOKENS).finditer(s))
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
                        parsed = _parse_link(s, m.end())
                        if parsed is not None:
                            start, end, raw, angle = parsed
                            replacement = rewrite_link(raw, angle)
                            if replacement is not None and replacement != s[start:end]:
                                edits.append((start, end, replacement))
                                while i + 1 < len(tokens) and tokens[i + 1].start() < end:
                                    i += 1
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


def normalize_markdown(text, *, local_file_links=False, cwd=None, output_dir=None, project_root=None):
    rewrite_link = _link_rewriter(local_file_links, cwd, output_dir, project_root)
    out, prose = [], []
    fence = None
    fence_quote_depth = 0
    display_end = None

    def flush():
        if prose:
            out.append(_prose(''.join(prose), rewrite_link))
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
