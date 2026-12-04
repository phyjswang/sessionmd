import json
import sqlite3
from pathlib import Path

from sessionmd.adapters import antigravity
from sessionmd.sync import reconcile
from support import Sandbox, fixture


def field(n, value):
    if isinstance(value, str):
        value = value.encode()
    length = len(value)
    prefix = bytearray([n * 8 + 2])
    while length >= 128:
        prefix.append(128 | (length & 127))
        length >>= 7
    return bytes(prefix) + bytes([length]) + value


class Antigravity(Sandbox):
    def setUp(self):
        super().setUp()
        self.home = self.project.stores['antigravity'][0]
        (self.home / 'conversations').mkdir(parents=True)

    def log(self, sid, name='transcript_full.jsonl'):
        p = self.home / 'brain' / sid / antigravity.LOGS / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(fixture('antigravity'))
        return p

    def db(self, sid, cwd, wal=False, parent=None):
        p = self.home / 'conversations' / (sid + '.db')
        db = sqlite3.connect(p)
        self.addCleanup(db.close)
        if wal:
            db.execute('pragma journal_mode=wal')
        db.execute('create table trajectory_metadata_blob(id text, data blob)')
        uri = cwd.as_uri()
        data = field(1, field(1, uri)) + field(6, parent or sid) + field(7, uri)
        db.execute('insert into trajectory_metadata_blob values (?,?)', ('main', data))
        db.commit()
        return p

    def summary(self, sid, uris):
        db = sqlite3.connect(self.home / 'conversation_summaries.db')
        try:
            db.execute('create table conversation_summaries(conversation_id, workspace_uris, parent_conversation_id, step_count)')
            db.execute('insert into conversation_summaries values (?,?,null,4)', (sid, json.dumps(uris)))
            db.commit()
        finally:
            db.close()

    def scan(self):
        return reconcile(self.project, ['antigravity'])[:2]

    def test_late_metadata_wal_and_two_projects(self):
        path = self.log('one')
        self.log('two')
        self.db('two', self.base / 'demo-old')
        self.assertEqual(self.scan(), (0, 1))
        db = self.db('one', self.root / 'folder with spaces', wal=True)
        deps = [db, Path(str(db) + '-wal'), Path(str(db) + '-shm'), path]
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in deps]
        self.assertEqual(self.scan(), (1, 0))
        self.assertEqual(before, [(p.read_bytes(), p.stat().st_mtime_ns) for p in deps])
        out, = (self.project.output / 'antigravity').glob('*.md')
        text = out.read_text()
        self.assertIn('## User\n\nIs the state normalized?', text)
        self.assertNotIn('Checking the norm.', text)
        self.assertIn('## Assistant\n\nThe norm is one.', text)
        self.assertNotRegex(text, 'HIDDEN|PRIVATE|SECRET|tool_calls')

    def test_local_file_links_in_export(self):
        path = self.log('one')
        self.db('one', self.root)
        link = '[`slide7.md`](file:///home/matlab/notes/slide7.md)'
        other = ('[remote](file://server/notes/a) [web](https://example.org/a) '
                 '[relative](notes/a) [ambiguous](file:////server/a) file:///notes/a')
        example = '`[a](file:///notes/a)`\n\n```md\n' + link + '\n```'
        content = '\n\n'.join([link, '[notes](<file://localhost/notes/a%20b.md#part> "Title")', other, example])
        with path.open('a') as f:
            f.write(json.dumps(dict(step_index=10, type='PLANNER_RESPONSE', source='MODEL',
                                    status='DONE', content=content)) + '\n')
        self.assertEqual(self.scan(), (1, 0))
        out, = self.project.output.glob('antigravity/*.md')
        self.assertIn('\n\n'.join(['[`slide7.md`](/home/matlab/notes/slide7.md)',
                                   '[notes](</notes/a%20b.md#part> "Title")', other, example]), out.read_text())
        self.assertEqual(self.scan(), (0, 0))

    def test_full_upgrade_does_not_duplicate_or_downgrade(self):
        self.db('one', self.root)
        short = self.log('one', 'transcript.jsonl')
        short.write_text(short.read_text().replace('The norm is one.', 'The norm...'))
        self.assertEqual(self.scan(), (1, 0))
        full = self.log('one')
        self.assertEqual(self.scan(), (1, 0))
        out, = (self.project.output / 'antigravity').glob('*.md')
        before = out.read_bytes()
        full.unlink()
        self.assertEqual(self.scan(), (0, 1))
        self.assertEqual(out.read_bytes(), before)

    def test_incomplete_or_tool_call_planner_response_is_not_a_final(self):
        path = self.log('one')
        self.db('one', self.root)
        with path.open('a') as f:
            for i, row in enumerate([
                dict(type='USER_INPUT', source='USER_EXPLICIT', content='Check again.'),
                dict(type='PLANNER_RESPONSE', source='MODEL', content='Working.'),
                dict(type='PLANNER_RESPONSE', source='MODEL', tool_calls=[{'name': 'read'}]),
                dict(type='PLANNER_RESPONSE', source='MODEL', status='RUNNING', content='Draft.')], 4):
                f.write(json.dumps({'step_index': i, 'status': 'DONE', **row}) + '\n')
        self.assertEqual(self.scan(), (1, 0))
        out, = self.project.output.glob('antigravity/*.md')
        quiet = out.read_text()
        self.assertIn('The norm is one.', quiet)
        self.assertIn('Check again.', quiet)
        self.assertNotRegex(quiet, 'Checking the norm|Working|Draft')
        self.cli('sync', '--agent', 'antigravity', '--include-intermediate')
        full = out.read_text()
        for visible in ['Checking the norm.', 'Working.', 'Draft.']:
            self.assertIn(visible, full)
        self.assertNotRegex(full, 'HIDDEN|SECRET|tool_calls')

    def test_conflict_and_explicit_mapping(self):
        self.log('one')
        self.db('one', self.root)
        self.summary('one', [(self.base / 'unrelated').as_uri()])
        self.assertEqual(self.scan(), (0, 1))
        self.project.mapping['one'] = str(self.root)
        self.assertEqual(self.scan(), (1, 0))

    def test_summary_only_and_nonlocal_or_multiple_workspaces(self):
        self.log('one')
        self.summary('one', ['file://elsewhere/a', self.root.as_uri()])
        self.assertEqual(self.scan(), (0, 1))
        db = sqlite3.connect(self.home / 'conversation_summaries.db')
        db.execute('update conversation_summaries set workspace_uris=?', (json.dumps([self.root.as_uri()]),))
        db.commit()
        db.close()
        self.assertEqual(self.scan(), (1, 0))

    def test_corrupt_db_or_subagent_does_not_export(self):
        self.log('one')
        (self.home / 'conversations/one.db').write_bytes(b'not sqlite')
        self.log('child')
        self.db('child', self.root, parent='different')
        self.assertEqual(self.scan(), (0, 1))
        self.assertFalse((self.project.output / 'antigravity').exists())
