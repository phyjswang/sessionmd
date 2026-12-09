import json
import os
import subprocess
import sys
import time

from sessionmd.storage import save
from support import Sandbox, append, event


def until(check, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = check()
        if result:
            return result
        time.sleep(0.025)
    raise AssertionError('watch condition did not become true before deadline')


class Watch(Sandbox):
    def start(self, *flags):
        self.cli('watch', '--agent', 'codex', '--detach', *flags)
        self.addCleanup(self.cli, 'stop')
        until(lambda: (self.project.state / 'state.json').is_file())

    def test_detached_timestamp_flag_refreshes_existing_export(self):
        path = self.write_codex()
        self.cli('sync')
        out, = self.project.output.glob('codex/*.md')
        self.assertNotIn(' UTC', out.read_text())
        self.start('--timestamps', '--poll-only', '--poll-interval', '0.1')
        until(lambda: '## User — 2026-01-02 03:04:06 UTC' in out.read_text())
        append(path, {'timestamp': '2026-01-03T04:05:06Z', **event('Another reply.')})
        until(lambda: '## Assistant — 2026-01-03 04:05:06 UTC\n\nAnother reply.' in out.read_text())

    def test_restart_replaces_detached_worker_and_backfills_with_new_flags(self):
        self.write_codex()
        self.start('--include-intermediate', '--poll-only', '--poll-interval', '60')
        out, = self.project.output.glob('codex/*.md')
        self.assertIn('First choose a basis.', out.read_text())
        worker_file = self.project.state / 'worker.json'
        old_token = json.loads(worker_file.read_text())['token']

        self.cli('restart', '--detach', '--timestamps', '--turn-stats')
        new = json.loads(worker_file.read_text())
        self.assertNotEqual(new['token'], old_token)
        self.assertTrue(new['detached'])
        self.assertTrue(new['settings']['final_replies_only'])
        self.assertTrue(new['settings']['turn_stats'])
        until(lambda: ' UTC' in out.read_text())
        self.assertNotIn('First choose a basis.', out.read_text())

    def test_invalid_restart_leaves_detached_watcher_running(self):
        self.start('--poll-only')
        worker_file = self.project.state / 'worker.json'
        before = worker_file.read_bytes()
        result = self.cli('restart', '--detach', '--poll-interval', 'nan', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('poll interval', result.stderr)
        save(self.project.state / 'config.json', {'version': 1, 'timestamps': 'invalid'})
        result = self.cli('restart', '--detach', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('timestamps', result.stderr)
        self.assertEqual(worker_file.read_bytes(), before)

    def test_new_store_after_startup(self):
        self.store.rmdir()
        self.start('--poll-interval', '60')
        self.store.mkdir()
        self.write_codex()
        until(lambda: list(self.project.output.glob('codex/*.md')))

    def test_event_driven_create_append_burst_rewrite_and_restart(self):
        still = self.write_codex('untouched')
        self.start('--poll-interval', '60')  # cannot accidentally pass by polling
        frozen, = self.project.output.glob('codex/*--untouched.md')
        self.assertNotIn('First choose a basis.', frozen.read_text())
        stamp = frozen.stat().st_mtime_ns
        path = self.write_codex()
        out = until(lambda: next(self.project.output.glob('codex/*--thread.md'), None))
        with path.open('a') as f:
            f.write('{"type":')
        until(lambda: json.loads((self.project.state / 'state.json').read_text())['agents']['codex']['issues'])
        self.assertIn('Joules.', out.read_text())
        path.write_text(path.read_text().removesuffix('{"type":'))
        start = time.monotonic()
        for i in range(8):
            append(path, event(f'Reply {i}.'))
        until(lambda: 'Reply 7.' in out.read_text())
        print(f'\nLocal event to visible Markdown: {time.monotonic()-start:.3f}s')
        self.assertEqual(out.read_text().count('Reply 0.'), 1)
        tmp = path.with_suffix('.tmp'); tmp.write_text(path.read_text().replace('Reply 7.', 'Edited reply.')); tmp.replace(path)
        until(lambda: 'Edited reply.' in out.read_text())
        self.assertEqual(frozen.stat().st_mtime_ns, stamp)
        self.assertNotEqual(self.cli('sync', check=False).returncode, 0)
        self.assertNotEqual(self.cli('watch', '--detach', check=False).returncode, 0)
        self.cli('stop')
        self.assertIn('Worker: stopped', self.cli('status').stdout)
        append(still, event('While stopped.'))
        self.start('--include-intermediate', '--poll-only', '--poll-interval', '0.1')
        until(lambda: 'While stopped.' in frozen.read_text())
        self.assertIn('First choose a basis.', frozen.read_text())
        append(still, event('Polled.'))
        until(lambda: 'Polled.' in frozen.read_text())
        self.assertEqual(out.read_text().count('Edited reply.'), 1)

    def test_foreground_crash_releases_lock_and_stale_pid_is_never_signaled(self):
        p = subprocess.Popen([sys.executable, '-m', 'sessionmd', 'restart', '--agent', 'codex', '--poll-only'],
                             cwd=self.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            until(lambda: (self.project.state / 'worker.json').exists())
            result = self.cli('restart', '--detach', check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('stop with Ctrl-C', result.stderr)
            self.assertNotEqual(self.cli('stop', check=False).returncode, 0)
        finally:
            p.kill(); p.wait(timeout=5)
        save(self.project.state / 'worker.json', {'pid': os.getpid(), 'token': 'a' * 48, 'detached': True})
        self.assertIn('No watcher running', self.cli('stop').stdout)
        self.write_codex()
        self.cli('sync', '--agent', 'codex')
        self.start('--poll-only')
        self.assertIn('Worker: detached', self.cli('status').stdout)
