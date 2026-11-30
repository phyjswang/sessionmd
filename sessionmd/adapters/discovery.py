"""Source traversal that reports inaccessible directories rather than hiding them."""
import fnmatch
import os
from pathlib import Path


def raise_error(error):
    raise error


def recursive_files(root, pattern, on_error=raise_error):
    for parent, _, files in os.walk(root, onerror=on_error, followlinks=False):
        for name in fnmatch.filter(files, pattern):
            yield Path(parent) / name


def entries(path, on_error):
    try:
        yield from path.iterdir()
    except FileNotFoundError:
        pass  # optional native subdirectory
    except OSError as exc:
        on_error(exc)
