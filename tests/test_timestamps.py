import json
from pathlib import Path

from sessionmd.adapters import antigravity, codex, pi
from sessionmd.model import message_time
from sessionmd.render import render
from sessionmd.storage import save
from sessionmd.sync import manifest
from support import FIXTURES, Sandbox, fixture


class Timestamps(Sandbox):
    def test_codex_event_times_survive_deduplication(self):
        s = codex.parse(self.write_codex(), self.project.owns)
        text = render(s, self.root, timestamps=True)
        self.assertIn('## User — 2026-01-02 03:04:06 UTC\n\nDerive the energy.', text)
        self.assertIn('## Assistant — 2026-01-02 03:04:08 UTC\n\nThe energy', text)
        self.assertIn('## Assistant — 2026-01-02 03:04:12 UTC\n\nJoules.', text)
        # No event time for this user item: don't borrow the session header time.
        self.assertIn('## User\n\nShow the units.', text)
        full = render(s, self.root, timestamps=True, final_replies_only=False)
        self.assertIn('## Assistant — 2026-01-02 03:04:07 UTC\n\nFirst choose a basis.', full)

    def test_pi_uses_message_milliseconds_then_entry_time_and_keeps_branch_labels(self):
        path = self.base / 'pi.jsonl'
        path.write_text(fixture('pi', self.root))
        s = pi.parse(path, self.project.owns)
        text = render(s, self.root, timestamps=True)
        self.assertIn('## User — 2026-01-02 00:00:00 UTC — Entry 1 (root)', text)
        self.assertIn('## Assistant — 2026-01-02 00:00:03 UTC — Entry 3 (after 1)', text)
        self.assertIn('## Assistant — Entry 4 (after 1)', text)

    def test_antigravity_uses_each_steps_creation_time(self):
        s = antigravity.parse(FIXTURES / 'antigravity.jsonl', self.project.owns, ('one', str(self.root), False, 4))
        text = render(s, self.root, timestamps=True)
        self.assertIn('## User — 2026-01-02 03:04:05 UTC', text)
        self.assertIn('## Assistant — 2026-01-02 03:04:10 UTC', text)

    def test_unusable_times_omitted_not_guessed(self):
        for value in (None, [], '2026-01-02', '2026-01-02T03:04:05', '2026-02-31T00:00:00Z', 'bad\n## Heading'):
            with self.subTest(value=value):
                self.assertIsNone(message_time(value))
        self.assertIsNone(message_time(None, epoch_ms=True))
        self.assertEqual(message_time('2026-01-02T03:04:05Z', epoch_ms=10**30), message_time('2026-01-02T03:04:05Z'))

    def test_project_setting_refreshes_unmodified_files_and_cli_override_is_temporary(self):
        for sid in ('first', 'second'):
            self.write_codex(sid)
        self.cli('sync')
        paths = list(self.project.output.glob('codex/*.md'))
        self.assertEqual(len(paths), 2)
        original = {p: p.read_bytes() for p in paths}
        # Simulate a manifest written before the timestamps option existed.
        state = manifest(self.project)
        for record in state['sessions']['codex'].values():
            del record['timestamps']
        save(self.project.state / 'state.json', state)
        self.assertIn('2 export(s) would change', self.cli('sync', '--timestamps', '--dry-run').stdout)
        self.assertEqual({p: p.read_bytes() for p in paths}, original)
        config = self.project.state / 'config.json'
        cfg = json.loads(config.read_text())
        cfg['timestamps'] = True
        save(config, cfg)
        self.assertIn('2 export(s) changed', self.cli('sync').stdout)
        for p in paths:
            self.assertIn('## User — 2026-01-02 03:04:06 UTC', p.read_text())
        stamps = [p.stat().st_mtime_ns for p in paths]
        self.assertIn('0 export(s) changed', self.cli('sync').stdout)
        self.assertEqual(stamps, [p.stat().st_mtime_ns for p in paths])
        self.cli('sync', '--no-timestamps')
        self.assertEqual({p: p.read_bytes() for p in paths}, original)
        self.assertIn('2 export(s) changed', self.cli('sync').stdout)
        cfg['timestamps'] = 'false'
        save(config, cfg)
        failed = self.cli('sync', check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn('timestamps must be true or false', failed.stderr)
