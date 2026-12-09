from __future__ import annotations

import fcntl
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .adapters import ADAPTERS
from .model import Problem
from .storage import directory, load, lock, private_dir, regular, relative, save

PROVIDERS = tuple(ADAPTERS)
POINTER = '.sessionmd.json'
DEFAULT = '.sessions'
CONFIG = Path('.sessionmd/config.json')


def git(root, *args):
    try:
        p = subprocess.run(['git', '-C', root, 'rev-parse', *args], capture_output=True, timeout=5,
                                   env={**os.environ, 'LC_ALL': 'C'})
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired:
        raise Problem('Git discovery timed out') from None
    if p.returncode:
        if b'not a git repository' in p.stderr:
            return None
        raise Problem('Git root/exclude discovery failed; check permissions and repository ownership')
    return Path(os.fsdecode(p.stdout).rstrip('\n'))


def configured(root):
    return (root / POINTER).is_file() or (root / DEFAULT / CONFIG).is_file()


def root_for(explicit=None):
    if explicit:
        root = Path(explicit).expanduser().resolve(strict=True)
    else:
        cwd = Path.cwd().resolve()
        root = next((p for p in (cwd, *cwd.parents) if configured(p)), None)
        if root is None:
            root = git(cwd, '--show-toplevel') or cwd
    if not root.is_dir():
        raise Problem('project must be an existing directory')
    return root.resolve()


def defaults():
    def env(name, default):
        return Path(os.environ.get(name) or Path.home() / default).expanduser()
    codex = env('CODEX_HOME', '.codex')
    return {'codex': [codex / 'sessions', codex / 'archived_sessions'],
            'pi': [Path(os.environ['PI_CODING_AGENT_SESSION_DIR']).expanduser() if os.environ.get('PI_CODING_AGENT_SESSION_DIR')
                               else env('PI_CODING_AGENT_DIR', '.pi/agent') / 'sessions'],
            'antigravity': [Path.home() / '.gemini/antigravity-cli']}


def same_path(a, b):
    if a == b:
        return True
    try:
        return a.samefile(b)
    except (FileNotFoundError, NotADirectoryError):
        return False


def within(path, root):
    return path.is_relative_to(root) or any(same_path(p, root) for p in (path, *path.parents))


@dataclass
class Project:
    root: Path
    output: Path
    stores: dict
    excludes: list
    mapping: dict
    timestamps: bool = False
    turn_stats: bool = False

    @property
    def state(self):
        path = directory(self.root, self.output.relative_to(self.root) / '.sessionmd')
        private_dir(self.output)
        private_dir(path)
        return path

    def owns(self, cwd):
        if not isinstance(cwd, str) or not Path(cwd).is_absolute():
            raise Problem('origin is not an absolute path')
        origin = Path(cwd).resolve()
        if not within(origin, self.root) or any(within(origin, p) for p in self.excludes):
            return False
        for here in (origin, *origin.parents):
            if same_path(here, self.root):
                return True
            if configured(here):
                return False
        return False


def project_at(root, setting=None, init=False, *, lifecycle_only=False):
    pointer = load(root / POINTER, {})
    name = pointer.get('output', DEFAULT)
    if setting:
        if configured(root) and str(relative(setting)) != name:
            raise Problem('output differs from existing configuration')
        name = str(relative(setting))
    parts = relative(name).parts
    if init and (parts[0].casefold() == POINTER or (len(parts) > 1 and parts[-1].casefold() == DEFAULT)):
        raise Problem('reserved output name: conflicts with project discovery')
    output = directory(root, relative(name))
    state = directory(root, relative(name) / '.sessionmd')
    config = state / 'config.json'
    if lifecycle_only:
        if not output.exists() or not state.exists():
            raise Problem('project not initialized; run sessionmd init')
        private_dir(output)
        private_dir(state)
        return Project(root, output, {}, [], {})
    cfg = load(config)
    if cfg is None and not init:
        raise Problem('project not initialized; run sessionmd init')
    empty = {'version': 1, 'history_roots': {}, 'exclude': [], 'antigravity_projects': {},
             'timestamps': False, 'turn_stats': False}
    cfg = empty if cfg is None else cfg
    if cfg.get('version') != 1:
        raise Problem('unsupported config version')
    stores = defaults()
    overrides = cfg.get('history_roots', {})
    if not isinstance(overrides, dict):
        raise Problem('history_roots must be an object')
    for agent, roots in overrides.items():
        if agent not in PROVIDERS or not isinstance(roots, list) or not all(isinstance(p, str) for p in roots):
            raise Problem('expected a list of absolute history roots per known provider')
        stores[agent] = [Path(p).expanduser() for p in roots]
    for agent, roots in stores.items():
        if not all(p.is_absolute() for p in roots):
            raise Problem('history roots must be absolute paths')
        stores[agent] = [p.resolve() for p in roots]
        if any(within(output, p) or within(p, output) for p in stores[agent]):
            raise Problem('output overlaps a native history store')
    excluded = cfg.get('exclude', [])
    if not isinstance(excluded, list):
        raise Problem('exclude must contain project-relative directories')
    excludes = [(root / relative(p)).resolve() for p in excluded]
    mapping = cfg.get('antigravity_projects', {})
    if not isinstance(mapping, dict) or not all(isinstance(v, str) and Path(v).is_absolute() for v in mapping.values()):
        raise Problem('antigravity_projects must map IDs to absolute origins')
    timestamps = cfg.get('timestamps', False)
    if not isinstance(timestamps, bool):
        raise Problem('timestamps must be true or false')
    turn_stats = cfg.get('turn_stats', False)
    if not isinstance(turn_stats, bool):
        raise Problem('turn_stats must be true or false')
    p = Project(root, output, stores, excludes, mapping, timestamps, turn_stats)
    if init:
        directory(root, relative(name) / '.sessionmd', create=True)
    private_dir(output)
    private_dir(state)
    if init:
        with lock(state / 'writer.lock'):
            exclude_git(p)
            if not regular(config):
                save(config, cfg)
            if name != DEFAULT and not regular(root / POINTER):
                save(root / POINTER, {'output': name})
    return p


def exclude_git(project):
    top = git(project.root, '--show-toplevel')
    output_top = git(project.output, '--show-toplevel')
    if output_top != top and not (output_top and top and same_path(output_top, top)):
        raise Problem('output belongs to a different Git worktree')
    if not top:
        return
    top = top.resolve()
    path = git(project.root, '--path-format=absolute', '--git-path', 'info/exclude')
    if path is None or not path.is_absolute() or path.parent.is_symlink():
        raise Problem('unsafe Git exclude location')
    path.parent.mkdir(parents=True, exist_ok=True)
    regular(path)
    targets = [(project.output, '/')]
    if project.output != project.root / DEFAULT:
        targets.append((project.root / POINTER, ''))
    with path.open('a+b') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        data = f.read()
        for target, suffix in targets:
            name = target.relative_to(top).as_posix()
            escaped = ''.join('\\' + c if c in '\\*?[] ' else c for c in name)
            entry = os.fsencode('/' + escaped + suffix)
            if entry not in data.splitlines():
                f.write((b'\n' if data and not data.endswith(b'\n') else b'') + entry + b'\n')
                data += b'\n'
    for target, _ in targets:
        try:
            check = subprocess.run(['git', '-C', top, 'check-ignore', '--no-index', '-q', '--',
                                    target.relative_to(top)], capture_output=True, timeout=5)
        except subprocess.TimeoutExpired:
            raise Problem('Git exclusion verification timed out') from None
        if check.returncode:
            raise Problem('Git exclusion is not effective; check higher-priority ignore rules before syncing')
