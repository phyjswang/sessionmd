"""POSIX lifecycle: kernel-owned writer lock; stop is a private capability, not kill(pid)."""
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .model import Problem
from .storage import busy, load, lock, regular, save
from .sync import manifest, reconcile


class Events(FileSystemEventHandler):
    def __init__(self, wake, roots):
        self.wake = wake
        self.roots = roots

    def on_any_event(self, event):
        if event.event_type in ('modified', 'created', 'moved', 'deleted', 'closed'):
            paths = [Path(s) for s in (event.src_path, getattr(event, 'dest_path', None)) if s]
            if any(p.is_relative_to(root) or (event.is_directory and root.is_relative_to(p))
                   for p in paths for root in self.roots):
                self.wake.set()


def register(observer, watches, roots, handler):
    wanted = {}
    for root in roots:
        parent = root
        while not parent.is_dir() and parent != parent.parent:
            parent = parent.parent
        st = parent.stat()
        wanted[parent, parent == root] = (st.st_dev, st.st_ino)
    for key, (watch_handle, identity) in list(watches.items()):
        if wanted.get(key) != identity:
            observer.unschedule(watch_handle)
            del watches[key]
    for key in wanted.keys() - watches.keys():
        path, recursive = key  # never recursively watch HOME for an uninstalled provider
        watch_handle = observer.schedule(handler, str(path), recursive=recursive)
        watches[key] = watch_handle, wanted[key]


def worker(project):
    with_identity = load(project.state / 'worker.json', {})
    if with_identity and busy(project.state / 'worker.lock'):
        return with_identity
    return {}


def watch(project, agents, interval, polling, token=None, *, final_replies_only=True):
    wake = threading.Event()
    shutdown = threading.Event()
    worker_file = project.state / 'worker.json'
    token_value = token or secrets.token_hex(24)
    request = project.state / ('stop-' + token_value)
    observer = None
    watched = {}
    roots = {r for a in agents for r in project.stores[a]}
    handler = Events(wake, roots)
    with lock(project.state / 'writer.lock'), lock(project.state / 'worker.lock'):
        def finish(*_):
            shutdown.set()
            wake.set()
        old = {s: signal.signal(s, finish) for s in (signal.SIGTERM, signal.SIGINT)}
        try:
            manifest(project)  # do not announce a worker that cannot load its state
            if not polling:
                try:
                    observer = Observer()
                    observer.start()
                except (OSError, RuntimeError):
                    observer = None
                    print('Notifications unavailable; using polling', file=sys.stderr, flush=True)
            settings = {'agents': list(agents), 'poll_interval': interval, 'poll_only': observer is None,
                        'final_replies_only': final_replies_only, 'timestamps': project.timestamps, 'turn_stats': project.turn_stats}
            save(worker_file, {'pid': os.getpid(), 'token': token_value, 'detached': token is not None,
                               'settings': settings})
            deadline = 0
            while not shutdown.is_set() and not request.exists():
                if time.monotonic() >= deadline or wake.is_set():
                    if wake.is_set():
                        shutdown.wait(0.35)  # fixed coalescing window; busy stores cannot starve updates
                    wake.clear()
                    if observer:
                        try:
                            register(observer, watched, roots, handler)
                        except OSError:
                            print('Notification registration failed; using reconciliation', file=sys.stderr, flush=True)
                    try:
                        reconcile(project, agents, final_replies_only=final_replies_only)
                    except OSError as exc:
                        print(f'Reconciliation failed ({exc.strerror}); retrying', file=sys.stderr, flush=True)
                        shutdown.wait(min(5.0, max(1.0, interval)))
                    deadline = time.monotonic() + interval
                wake.wait(min(0.2, max(0, deadline - time.monotonic())))
        finally:
            if observer:
                observer.stop()
                observer.join()
            worker_file.unlink(missing_ok=True)
            request.unlink(missing_ok=True)
            for s, handler in old.items():
                signal.signal(s, handler)


def detach(project, args):
    if busy(project.state / 'writer.lock'):
        raise Problem('another writer holds this project lock')
    token = secrets.token_hex(24)
    cmd = [sys.executable, '-I', '-m', 'sessionmd', 'watch', '--project', str(project.root), '--agent', args.agent,
           '--poll-interval', str(args.poll_interval), '--worker-token', token]
    cmd.append('--timestamps' if project.timestamps else '--no-timestamps')
    cmd.append('--turn-stats' if project.turn_stats else '--no-turn-stats')
    if args.poll_only:
        cmd.append('--poll-only')
    if not args.final_replies_only:
        cmd.append('--include-intermediate')
    log = project.state / 'worker.log'
    regular(log)
    fd = os.open(log, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'ab') as stream:
        child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                 close_fds=True, start_new_session=True)
    for _ in range(100):
        if child.poll() is not None:
            raise Problem('worker failed to start; see private worker.log')
        if worker(project).get('token') == token:
            return child.pid
        time.sleep(0.05)
    raise Problem('worker startup not confirmed; check status')


def stop(project):
    info = worker(project)
    if not info:
        return 'No watcher running.'
    if not info.get('detached'):
        raise Problem('foreground watcher: stop with Ctrl-C')
    token = info.get('token')
    if not isinstance(token, str) or len(token) != 48 or any(c not in '0123456789abcdef' for c in token):
        raise Problem('invalid worker identity')
    request = project.state / ('stop-' + token)
    save(request, {})
    for _ in range(100):
        if worker(project).get('token') != token and not busy(project.state / 'writer.lock'):
            request.unlink(missing_ok=True)
            return 'Watcher stopped; exports retained.'
        time.sleep(0.05)
    raise Problem('stop requested; worker may still be finishing a scan')
