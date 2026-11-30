"""Read only the verified workspace fields from Antigravity CLI metadata."""
import json
import re
import shutil
import sqlite3
import stat
import tempfile
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..model import FormatError

SUMMARY = 'SELECT conversation_id, workspace_uris, parent_conversation_id, step_count FROM conversation_summaries'
TRAJECTORY = "SELECT CASE WHEN length(data) <= 1048576 THEN data END FROM trajectory_metadata_blob WHERE id='main'"


def version(path):
    if path.resolve() != path:
        raise FormatError('unsafe Antigravity metadata path')
    try:
        s = path.stat()
        if not stat.S_ISREG(s.st_mode):
            raise FormatError('unsafe Antigravity metadata file')
        return (s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns, s.st_mtime_ns)
    except FileNotFoundError:
        return None


def query(db, sql):
    wal = db.with_name(db.name + '-wal')
    journal = db.with_name(db.name + '-journal')

    def fingerprint():
        db_version = version(db)
        rollback = version(journal)
        if rollback and rollback[2]:
            # immutable readers bypass SQLite locks and would see spilled,
            # potentially uncommitted pages. Never recover a native DB in place.
            raise FormatError('Antigravity rollback journal present; deferring metadata read')
        return db_version, version(wal)

    key = fingerprint()
    if not key[0]:
        return []
    rows = _query(db, wal, key, sql)
    if key != fingerprint():
        raise FormatError('Antigravity metadata changed during read')
    return rows


@lru_cache(maxsize=64)
def _query(db, wal, key, sql):
    def read(path, immutable):
        conn = sqlite3.connect(path.as_uri() + '?mode=ro' + ('&immutable=1' if immutable else ''), uri=True)
        try:
            conn.execute('PRAGMA trusted_schema=OFF')
            return conn.execute(sql).fetchall()
        finally:
            conn.close()
    try:
        if not key[1] or not key[1][2]:
            return read(db, True)
        # immutable=1 ignores WAL; regular SQLite readers can create/update -shm.
        # Read committed WAL frames only on a disposable owner-private snapshot.
        with tempfile.TemporaryDirectory(prefix='sessionmd-meta-') as tmp:
            copy = Path(tmp) / db.name
            shutil.copyfile(db, copy)
            shutil.copyfile(wal, Path(tmp) / wal.name)
            return read(copy, False)
    except sqlite3.Error:
        raise FormatError('unreadable or unsupported Antigravity metadata database') from None


def file_path(uri):
    if not isinstance(uri, str) or not uri.startswith('file://') or re.search(r'%(?![\da-fA-F]{2})', uri):
        return None
    u = urlsplit(uri)
    if u.netloc not in ('', 'localhost') or u.query or u.fragment:
        return None
    p = unquote(u.path, errors='strict')
    if not Path(p).is_absolute() or '\x00' in p:
        return None
    return str(Path(p).resolve())


def fields(data):
    """Yield length-delimited protobuf fields, skipping scalar wire types."""
    pos = 0

    def number():
        nonlocal pos
        n = 0
        for shift in range(0, 70, 7):
            if pos >= len(data):
                break
            byte = data[pos]
            pos += 1
            n |= (byte & 127) << shift
            if byte < 128:
                return n
        raise FormatError('invalid Antigravity metadata varint')

    while pos < len(data):
        tag, wire = divmod(number(), 8)
        if not tag or wire not in (0, 1, 2, 5):
            raise FormatError('unsupported Antigravity metadata field')
        if wire == 0:
            number()
        else:
            size = number() if wire == 2 else (8 if wire == 1 else 4)
            end = pos + size
            if end > len(data):
                raise FormatError('incomplete Antigravity metadata field')
            if wire == 2:
                yield tag, data[pos:end]
            pos = end


def trajectory(db, sid):
    rows = query(db, TRAJECTORY)
    uris = []
    child = False
    for (blob,) in rows:
        if not isinstance(blob, bytes):
            raise FormatError('unsupported Antigravity workspace metadata')
        for tag, value in fields(blob):
            if tag == 1:
                uris.extend(v.decode() for k, v in fields(value) if k == 1)
            elif tag == 7:
                uris.append(value.decode())
            elif (tag == 5 and value) or (tag == 6 and value and value.decode().lower() != sid.lower()):
                child = True
    return uris, child


def index(root):
    summaries = {}
    for sid, uris, parent, count in query(root / 'conversation_summaries.db', SUMMARY):
        record = uris, parent, count
        if sid in summaries and summaries[sid] != record:
            raise FormatError('conflicting Antigravity summary rows')
        summaries[sid] = record
    return summaries


def identity(root, path, summaries, mapping):
    sid = path.stem if path.suffix == '.db' else path.parents[2].name
    encoded, parent, count = summaries.get(sid, (None, None, None))
    uris = json.loads(encoded or '[]')
    if not isinstance(uris, list):
        raise FormatError('invalid Antigravity workspace list')
    local_uris, child = trajectory(root / 'conversations' / (sid + '.db'), sid)
    origins = {file_path(u) for u in uris + local_uris}
    cwd = origins.pop() if len(origins) == 1 else None
    return [sid, cwd or mapping.get(sid), bool(parent or child), count if path.suffix == '.db' else None]
