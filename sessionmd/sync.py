"""Reconcile complete native sessions. A failed parse never replaces a good archive."""
from __future__ import annotations

import copy
import hashlib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .adapters import ADAPTERS, agy_metadata, antigravity
from .model import Problem
from .project import same_path
from .render import filename, render
from .storage import atomic, directory, load, private_dir, regular, save


def stamp(path):
    s = path.stat()
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def validate_archive(record):
    if (not isinstance(record, dict) or not isinstance(record.get('file'), str)
            or Path(record['file']).name != record['file'] or not record['file'].endswith('.md')
            or not isinstance(record.get('source'), str) or not Path(record['source']).is_absolute()
            or not isinstance(record.get('cwd'), str) or not Path(record['cwd']).is_absolute()
            or type(record.get('messages')) is not int or record['messages'] < 0
            or not isinstance(record.get('warnings'), list) or not isinstance(record.get('output_stat'), list)):
        raise Problem('invalid archive record; refusing to replace state')


def manifest(project):
    m = load(project.state / 'state.json', {'version': 1, 'sessions': {}, 'sources': {}, 'agents': {}})
    if m.get('version') != 1 or not all(isinstance(m.get(k), dict) for k in ('sessions', 'sources', 'agents')):
        raise Problem('invalid state manifest; refusing to replace it')
    for agent in ADAPTERS:
        sessions = m['sessions'].get(agent, {})
        sources = m['sources'].get(agent, {})
        if not isinstance(sessions, dict) or not isinstance(sources, dict):
            raise Problem('invalid provider records in manifest')
        files = set()
        for record in sessions.values():
            validate_archive(record)
            if record['file'] in files:
                raise Problem('duplicate archive destination in manifest')
            files.add(record['file'])
        for info in sources.values():
            if (not isinstance(info, dict) or ('issue' not in info and type(info.get('owned')) is not bool)
                    or ('id' in info and (not isinstance(info['id'], str) or info['id'] not in sessions))):
                raise Problem('invalid source record in manifest')
    return m


def destination(project, provider, name, create=False):
    if not isinstance(name, str) or Path(name).name != name or not name.endswith('.md'):
        raise Problem('unsafe filename in manifest')
    parent = directory(project.output, provider, create=create)
    if parent.exists():
        private_dir(parent)
    return parent / name


def unchanged(project, agent, info, signature, sessions, final_replies_only, turn_stats):
    if info.get('stat') != signature:
        return False
    eligible = project.owns(info['origin']) if info.get('origin') else False
    if info['owned'] != eligible:
        return False
    if not eligible or 'id' not in info:
        return True
    archive = sessions[info['id']]
    if (archive.get('final_replies_only', False) != final_replies_only
            or archive.get('timestamps', False) != project.timestamps
            or archive.get('turn_stats', False) != turn_stats):
        return False
    dest = destination(project, agent, archive['file'])
    return regular(dest) and archive['output_stat'] == stamp(dest)


def recover_creations(project, state, dry):
    """Only recover ownership when the output matches a durable write intent."""
    pending = list(project.state.glob('creating-*.json'))
    recovered = False
    blocked = {}
    keep = set()
    for path in pending:
        intent = load(path)
        if intent is None and dry:
            continue  # concurrent writer finished cleanup
        try:
            agent, sid, record = intent['agent'], intent['id'], intent['record']
            if agent not in ADAPTERS or not isinstance(sid, str):
                raise Problem('invalid pending export identity')
            sessions = state['sessions'].setdefault(agent, {})
            if sid in sessions:
                continue  # manifest commit succeeded before cleanup
            dest = destination(project, agent, record['file'])
            if regular(dest):
                if hashlib.sha256(dest.read_bytes()).hexdigest() != intent['sha256']:
                    blocked[agent, sid] = record['source']
                    keep.add(path)
                    continue  # retain intent; unrelated archives can still update
                record['output_stat'] = stamp(dest)
                validate_archive(record)
                sessions[sid] = record
                recovered = True
        except (TypeError, KeyError):
            raise Problem('invalid pending export record') from None
    if not dry and pending:
        if recovered:
            save(project.state / 'state.json', state)
        for path in set(pending) - keep:
            path.unlink(missing_ok=True)
    return blocked


def check_replacement(path, session, prior, cache):
    old = Path(prior['source'])
    upgrade = False
    if session.provider == 'antigravity':
        upgrade = (path.name == antigravity.FULL and old.name == antigravity.SHORT and old.parent == path.parent)
        if old.name == antigravity.FULL and path.name == antigravity.SHORT:
            raise Problem('full transcript missing; retained full export')
    if old != path and old.exists() and not upgrade:
        previous = cache.get(str(old), {})
        if (not previous.get('id') or previous['id'] == session.native_id
                or previous.get('stat', [])[1:6] != stamp(old)):
            raise Problem('multiple live sources for one ID; retained previous export')
    if len(session.messages) < prior['messages']:
        raise Problem('shorter replacement; retained longer export')
    if not same_path(Path(session.cwd).resolve(), Path(prior['cwd']).resolve()):
        raise Problem('conflicting origin for existing session ID')


def visit(project, agent, path, store, summaries, sessions, cache, dry, final_replies_only, intents, blocked):
    if path.resolve() != path or not path.is_relative_to(store) or not path.is_file():
        raise Problem('skipped unsafe source path')
    key = str(path)
    before = stamp(path)
    ident = agy_metadata.identity(store, path, summaries, project.mapping) if agent == 'antigravity' else None
    signature = ['reader-v5', *before, *(ident or [])]
    turn_stats = project.turn_stats and agent in ('pi', 'antigravity')
    if unchanged(project, agent, cache.get(key, {}), signature, sessions, final_replies_only, turn_stats):
        return 0
    observation = {'stat': signature, 'owned': False}

    def owns(cwd):
        observation.update(origin=cwd, owned=project.owns(cwd))
        return observation['owned']

    session = antigravity.parse(path, owns, ident) if ident else ADAPTERS[agent].parse(path, owns)
    if session and (agent, session.native_id) in blocked:
        return 0  # recovery already recorded the per-source issue
    prior = sessions.get(session.native_id) if session else None
    if prior:
        check_replacement(path, session, prior, cache)
    if not session or not session.messages:
        if session and session.warnings:
            raise Problem(session.warnings[0])
        cache[key] = observation
        return 0
    name = prior['file'] if prior else filename(session)
    dest = destination(project, agent, name, create=not dry)
    data = render(session, project.root, final_replies_only=final_replies_only, timestamps=project.timestamps,
                  turn_stats=turn_stats, output_dir=dest.parent).encode('utf-8')
    exists = regular(dest)
    changed = not exists or dest.read_bytes() != data
    if exists and not prior:
        raise Problem('destination already exists and is not owned by sessionmd')
    if stamp(path) != before:
        raise Problem('source changed during conversion; retry next scan')
    if ident and ident != agy_metadata.identity(store, path, agy_metadata.index(store), project.mapping):
        raise Problem('Antigravity origin changed during conversion; retry next scan')
    record = {'file': name, 'source': key, 'cwd': session.cwd, 'messages': len(session.messages),
              'final_replies_only': final_replies_only, 'timestamps': project.timestamps, 'turn_stats': turn_stats,
              'warnings': session.warnings}
    if changed and not dry:
        if not prior:
            key_hash = hashlib.sha256(session.native_id.encode()).hexdigest()
            intent = project.state / f'creating-{agent}-{key_hash}.json'
            save(intent, {'agent': agent, 'id': session.native_id, 'record': record,
                          'sha256': hashlib.sha256(data).hexdigest()})
        atomic(dest, data)
    sessions[session.native_id] = {**record, 'output_stat': stamp(dest) if not dry else None}
    if not dry and not prior:
        intents.append(intent)
    cache[key] = {**observation, 'id': session.native_id}
    return int(changed)


def diagnostic(exc):
    # Never expose offending JSON, output slugs or native payloads in status/logs.
    if isinstance(exc, Problem):
        return str(exc)
    if isinstance(exc, OSError):
        return f'filesystem error ({exc.strerror})'
    return 'unsupported record shape or metadata'


def reconcile(project, agents, dry=False, *, final_replies_only=True):
    state = manifest(project)
    blocked = recover_creations(project, state, dry)
    intents = []
    previous = copy.deepcopy(state)
    changes = failures = 0
    for agent in agents:
        sessions = state['sessions'].setdefault(agent, {})
        cache = state['sources'].setdefault(agent, {})
        issues = Counter()
        seen = set()
        for (provider, _), source in blocked.items():
            if provider == agent:
                issue = 'interrupted export has been modified; move it aside before retrying'
                issues[issue] += 1
                cache[source] = {'issue': issue}
        stores = project.stores[agent]
        available = 0
        inaccessible = set()

        def traversal_error(exc):
            issues[diagnostic(exc)] += 1
            inaccessible.add(Path(exc.filename) if exc.filename else store)

        for store in stores:
            try:
                if not store.is_dir():
                    continue
                available += 1
                summaries = agy_metadata.index(store) if agent == 'antigravity' else None
                for path in sorted(ADAPTERS[agent].candidates(store, traversal_error)):
                    key = str(path)
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        changes += visit(project, agent, path, store, summaries, sessions, cache, dry,
                                         final_replies_only, intents, blocked)
                    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
                        message = diagnostic(exc)
                        issues[message] += 1
                        cache[key] = {'issue': message}  # retry even without a new source event
            except (Problem, OSError) as exc:
                issues[diagnostic(exc)] += 1
                inaccessible.add(store)

        def absent(key):
            return key not in seen and not any(Path(key).is_relative_to(p) for p in inaccessible)

        for key in set(cache) - seen:
            if absent(key):
                del cache[key]
        state['agents'][agent] = {'stores': f'{available}/{len(stores)} available', 'exports': len(sessions),
                                  'missing_sources': sum(absent(v['source']) or cache.get(v['source'], {}).get('id', sid) != sid
                                                         for sid, v in sessions.items()),
                                  'issues': dict(issues), 'warnings': sum(len(v['warnings']) for v in sessions.values())}
        failures += sum(issues.values())
    if previous != state or changes:
        state['last_scan'] = datetime.now(timezone.utc).isoformat()
        if not failures:
            state['last_success'] = state['last_scan']
        if not dry:
            save(project.state / 'state.json', state)
            for intent in intents:
                intent.unlink(missing_ok=True)
    return changes, failures, state
