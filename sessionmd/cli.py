import argparse
import json
import math
import os
import re
import sys

from .model import Problem
from .project import PROVIDERS, project_at, root_for
from .storage import busy, lock
from .sync import manifest, reconcile
from .watch import detach, stop, watch, worker


def arguments():
    p = argparse.ArgumentParser(
        prog='sessionmd',
        description='Read-only native histories → private project-local Markdown.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Watcher commands for the current project:
  sessionmd init             Set up the project before the first sync or watch
  sessionmd watch            Watch in this terminal until you press Ctrl-C
  sessionmd watch --detach   Watch in the background after closing this terminal
  sessionmd restart --detach Replace a detached watcher after an update (or start one)
  sessionmd status           Check whether the watcher is running
  sessionmd stop             Stop the detached watcher for this project

To switch to the background, press Ctrl-C and restart with --detach.
Run 'sessionmd watch --help' for all watcher options.

Update the uv tool installation from any directory with 'sessionmd update'.

Only attributable persisted dialogue is exported. See README for format limitations.""",
    )
    p.add_argument('--project', help='explicit project root (default: configured ancestor, Git root, then cwd)')
    subs = p.add_subparsers(dest='command', required=True)
    subs.add_parser('update', help='upgrade the uv tool installation of sessionmd',
                    description="Run 'uv tool upgrade sessionmd' using the original install source. "
                                "No project is needed. Run 'sessionmd restart --detach' in each detached watcher's project afterward.")
    for name, help_text in [('init', 'create private output and configure local Git exclusion'),
                            ('sync', 'backfill and update once'), ('watch', 'backfill then follow changes'),
                            ('restart', 'stop any detached watcher, then watch with the supplied options'),
                            ('status', 'show worker and last scan results'), ('stop', 'stop this detached watcher')]:
        s = subs.add_parser(name, help=help_text)
        s.add_argument('--project', default=argparse.SUPPRESS, help='explicit project root')
        if name == 'init':
            s.add_argument('--output', help='initial project-relative output (default .sessions)')
        if name in ('sync', 'watch', 'restart'):
            s.add_argument('--agent', choices=(*PROVIDERS, 'all'), default='all')
            s.add_argument('--timestamps', action=argparse.BooleanOptionalAction, default=None,
                           help='show recorded message times in UTC (default: project setting, initially off)')
            s.add_argument('--turn-stats', action=argparse.BooleanOptionalAction, default=None,
                           help='show recorded Pi and Antigravity turn stats (default: project setting, initially off)')
            view = s.add_mutually_exclusive_group()
            view.add_argument('--final-replies-only', action='store_true',
                              help='include user prompts and recognized final replies (default)')
            view.add_argument('--include-intermediate', dest='final_replies_only', action='store_false',
                              help='also include visible assistant progress messages, but not tool traces')
            s.set_defaults(final_replies_only=True)
        if name == 'status':
            s.add_argument('--verbose', action='store_true', help='include store paths and sources with scan issues')
        if name == 'sync':
            s.add_argument('--dry-run', action='store_true', help='report changes without writing')
        if name in ('watch', 'restart'):
            s.add_argument('--detach', action='store_true',
                           help='return to the shell and keep watching in the background')
            s.add_argument('--poll-only', action='store_true', help='disable filesystem notifications')
            s.add_argument('--poll-interval', type=float, default=30, metavar='SECONDS', help='reconciliation interval (default 30)')
        if name == 'watch':
            s.add_argument('--worker-token', help=argparse.SUPPRESS)
    return p.parse_args()


def main():
    a = arguments()
    try:
        if a.command == 'update':
            try:
                os.execlp('uv', 'uv', 'tool', 'upgrade', 'sessionmd')
            except FileNotFoundError:
                raise Problem("uv not found on PATH; update sessionmd with the tool you used to install it") from None
        root = root_for(a.project)
        config_error = False
        try:
            project = project_at(root, getattr(a, 'output', None), a.command == 'init',
                                 lifecycle_only=a.command == 'stop')
        except Problem as exc:
            if a.command != 'status':
                raise
            project = project_at(root, lifecycle_only=True)
            config_error = True
            print(f'Configuration: {exc}', file=sys.stderr)
        if getattr(a, 'timestamps', None) is not None:
            project.timestamps = a.timestamps
        if getattr(a, 'turn_stats', None) is not None:
            project.turn_stats = a.turn_stats
        print(f'Project: {project.root}', flush=True)
        agents = PROVIDERS if getattr(a, 'agent', 'all') == 'all' else (a.agent,)
        if a.command == 'init':
            print(f'Output: {project.output}\nGit ignore cannot protect tracked files or forced adds.')
        elif a.command == 'sync':
            if a.dry_run:
                result = reconcile(project, agents, dry=True, final_replies_only=a.final_replies_only)
            else:
                with lock(project.state / 'writer.lock'):
                    result = reconcile(project, agents, final_replies_only=a.final_replies_only)
            changes, failures, state = result
            print(f'{changes} export(s) {"would change" if a.dry_run else "changed"}.')
            for k in agents:
                print(k, json.dumps(state['agents'][k]))
            return int(bool(failures))
        elif a.command == 'status':
            info = worker(project)
            status = ('detached' if info.get('detached') else 'foreground') if info else (
                'writer busy' if busy(project.state / 'writer.lock') else 'stopped')
            state = manifest(project)
            print(f'Output: {project.output}\nWorker: {status}\nLast scan: {state.get("last_scan", "never")}\nLast successful sync: {state.get("last_success", "never")}')
            if a.verbose and 'settings' in info:
                print('Worker settings:', json.dumps(info['settings']))
            for k in PROVIDERS:
                print(k, json.dumps(state['agents'].get(k, 'not scanned')))
                if a.verbose:
                    if not config_error:
                        print('  roots:', json.dumps([str(p) for p in project.stores[k]]))
                    for source, record in state['sources'].get(k, {}).items():
                        if 'issue' in record:
                            print(' ', json.dumps(source), record['issue'])
            return int(config_error)
        elif a.command == 'stop':
            print(stop(project))
        else:
            if not math.isfinite(a.poll_interval) or a.poll_interval <= 0:
                raise Problem('poll interval must be positive and finite')
            token = getattr(a, 'worker_token', None)
            if token and not re.fullmatch('[0-9a-f]{48}', token):
                raise Problem('invalid worker token')
            if a.command == 'restart':
                print(stop(project), flush=True)
            if a.detach:
                print(f'Detached worker PID: {detach(project, a)}')
            else:
                watch(project, agents, a.poll_interval, a.poll_only, token, final_replies_only=a.final_replies_only)
    except (Problem, OSError) as e:
        print('sessionmd:', e.strerror if isinstance(e, OSError) else str(e), file=sys.stderr)
        return 1
    return 0
