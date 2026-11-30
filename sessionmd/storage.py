"""POSIX private files; atomically replace complete files, never follow leaf links."""
import fcntl
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .model import Problem


def relative(value):
    if not isinstance(value, str) or not value or any(c in value for c in '\x00\n\r'):
        raise Problem('expected a project-relative path')
    path = Path(value)
    if path.is_absolute() or not path.parts or '..' in path.parts or any(p.lower() == '.git' for p in path.parts):
        raise Problem('unsafe project-relative path')
    return path


def directory(root, rel, create=False):
    if root.resolve() != root:
        raise Problem('unsafe directory root')
    here = root
    for part in relative(str(rel)).parts:
        here = here / part
        if create:
            here.mkdir(mode=0o700, exist_ok=True)
        if here.is_symlink() or (here.exists() and not here.is_dir()):
            raise Problem('unsafe directory in configured path')
    return here


def private_dir(path):
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise Problem('output and state directories must be owned by you and private (chmod 700)')


def regular(path):
    try:
        s = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise Problem('refusing symlink, hard link or special file')
    return True


def load(path, default=None):
    if not regular(path):
        return default
    try:
        with path.open(encoding='utf-8') as stream:
            obj = json.load(stream)
        if not isinstance(obj, dict):
            raise ValueError
        return obj
    except (ValueError, RecursionError):
        raise Problem('invalid sessionmd JSON file; refusing to overwrite') from None


def atomic(path, data):
    regular(path)
    fd, tmp = tempfile.mkstemp(prefix='.tmp-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    finally:
        Path(tmp).unlink(missing_ok=True)


def save(path, obj):
    atomic(path, (json.dumps(obj, indent=2, ensure_ascii=True) + '\n').encode())


@contextmanager
def lock(path):
    regular(path)
    fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Problem('another writer holds this project lock') from None
        yield
    finally:
        os.close(fd)  # kernel releases ownership, including on crash; never unlink lock


def busy(path):
    if not regular(path):
        return False
    with path.open('rb') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False
