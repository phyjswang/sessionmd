import json
import sqlite3
from pathlib import Path

from sessionmd.adapters import antigravity
from sessionmd.project import project_at
from sessionmd.storage import save
from sessionmd.sync import manifest, reconcile, stamp
from support import Sandbox, append, event, fixture


class Links(Sandbox):
    def write_pi(self, body, *, cwd=None, sid='pi-links'):
        store = self.project.stores['pi'][0]
        store.mkdir(parents=True, exist_ok=True)
        path = store / f'{sid}.jsonl'
        rows = [
            {'type': 'session', 'version': 3, 'id': sid, 'timestamp': '2026-12-06T13:50:37.968Z',
             'cwd': str(cwd or self.root)},
            {'type': 'message', 'id': 'u1', 'parentId': None, 'timestamp': '2026-12-06T13:50:38Z',
             'message': {'role': 'user', 'content': [{'type': 'text', 'text': 'Review @notes/overview.md'}]}},
            {'type': 'message', 'id': 'a1', 'parentId': 'u1', 'timestamp': '2026-12-06T13:50:39Z',
             'message': {'role': 'assistant', 'stopReason': 'stop', 'content': [{'type': 'text', 'text': body}]}},
        ]
        path.write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
        return path

    def test_pi_relative_table_and_missing_links(self):
        (self.root / 'scripts').mkdir()
        (self.root / 'scripts/check.jl').write_text('1 + 1\n')
        (self.root / 'notes/reviews').mkdir(parents=True)
        (self.root / 'notes/time-units.md').write_text('# Units\n')
        (self.root / 'notes/reviews/1-qsc.md').write_text('# P1\n')
        body = (
            'I [checked in Julia](scripts/check.jl) and used [units](notes/time-units.md#L10-L20).\n\n'
            '| Proposal | Summary |\n'
            '|---|---|\n'
            '| **[P1](notes/reviews/1-qsc.md)** | At $h/J=-0.24$, see [missing](notes/missing.md). |\n\n'
            'See [dir](notes/reviews/), [dot](./notes/time-units.md), and [site](example.com/a).\n'
            'Literal code: `[a](notes/time-units.md)` and\n\n'
            '```md\n[b](notes/time-units.md)\n```\n'
        )
        self.write_pi(body)
        self.assertEqual(reconcile(self.project, ['pi'])[:2], (1, 0))
        out, = self.project.output.glob('pi/*.md')
        text = out.read_text()
        self.assertIn('Review @notes/overview.md', text)
        self.assertIn('[checked in Julia](../../scripts/check.jl)', text)
        self.assertIn('[units](../../notes/time-units.md#L10-L20)', text)
        self.assertIn('**[P1](../../notes/reviews/1-qsc.md)**', text)
        self.assertIn('[missing](notes/missing.md)', text)
        self.assertIn('[dir](../../notes/reviews/)', text)
        self.assertIn('[dot](../../notes/time-units.md)', text)
        self.assertIn('[site](example.com/a)', text)
        self.assertIn('`[a](notes/time-units.md)`', text)
        self.assertIn('```md\n[b](notes/time-units.md)\n```', text)
        self.assertEqual(reconcile(self.project, ['pi'])[:2], (0, 0))

    def test_absolute_file_uri_special_chars_images_and_protected_destinations(self):
        notes = self.root / 'notes'
        notes.mkdir()
        (notes / 'a b.md').write_text('spaces\n')
        (notes / 'foo(1).md').write_text('parens\n')
        (notes / 'arr[0].md').write_text('brackets\n')
        (notes / '笔记.md').write_text('utf8\n')
        (notes / '100%.md').write_text('pct\n')
        (notes / 'plot.png').write_bytes(b'png')
        outside = self.base / 'outside.md'
        outside.write_text('external\n')

        body = '\n'.join([
            f'[abs]({notes / "笔记.md"}#sec)',
            f'[uri]({(notes / "a b.md").as_uri()}#L1-L2)',
            f'[angle](<{notes / "a b.md"}#part> "Title")',
            '[bare-space](notes/a%20b.md "Title")',
            '[parens](notes/foo(1).md)',
            '[escaped-parens](notes/foo\\(1\\).md)',
            '[brackets](notes/arr[0].md) and \\(x\\)',
            '[pct](notes/100%25.md)',
            '[![plot](notes/plot.png)](notes/笔记.md)',
            f'[ext-abs]({outside})',
            f'[ext-uri]({outside.as_uri()})',
            '[ext-rel](../outside.md)',
            '[anchor](#heading) [query](?a=1) [web](https://example.org/a) [mail](mailto:a@b.c)',
            '[proto](//example.org/a) [api](/v1/users) F[0](\\(y\\))',
        ])
        path = self.write_codex(cwd=self.root)
        append(path, event(body))
        self.assertEqual(reconcile(self.project, ['codex'])[:2], (1, 0))
        out, = self.project.output.glob('codex/*.md')
        text = out.read_text()
        for expected in (
            '[abs](../../notes/笔记.md#sec)',
            '[uri](../../notes/a%20b.md#L1-L2)',
            '[angle](<../../notes/a b.md#part> "Title")',
            '[bare-space](../../notes/a%20b.md "Title")',
            '[parens](../../notes/foo%281%29.md)',
            '[escaped-parens](../../notes/foo%281%29.md)',
            '[brackets](../../notes/arr[0].md) and $x$',
            '[pct](../../notes/100%25.md)',
            '[![plot](../../notes/plot.png)](../../notes/笔记.md)',
            f'[ext-abs]({outside})',
            f'[ext-uri]({outside.as_uri()})',
            '[ext-rel](../outside.md)',
            '[anchor](#heading) [query](?a=1) [web](https://example.org/a) [mail](mailto:a@b.c)',
            '[proto](//example.org/a) [api](/v1/users) F[0]($y$)',
        ):
            self.assertIn(expected, text)

    def test_subdir_cwd_symlinks_and_nested_custom_output(self):
        repo = self.base / 'nested-out'
        repo.mkdir()
        (repo / 'top.md').write_text('top\n')
        (repo / 'sub').mkdir()
        (repo / 'sub/local.md').write_text('local\n')
        outside = self.base / 'outside.md'
        outside.write_text('outside\n')
        (repo / 'sub/link.md').symlink_to(outside)
        alias = self.base / 'alias-repo'
        alias.symlink_to(repo)

        project = project_at(repo, setting='docs/sessions', init=True)
        store = project.stores['pi'][0]
        store.mkdir(parents=True, exist_ok=True)
        body = ' '.join([
            '[local](local.md)',
            '[parent](../top.md)',
            '[wrong-base](top.md)',
            '[symlink](link.md)',
            f'[alias-uri]({(alias / "sub/local.md").as_uri()})',
            '[escape](../../outside.md)',
        ])
        rows = [
            {'type': 'session', 'version': 3, 'id': 'sub', 'timestamp': '2026-12-06T00:00:00Z',
             'cwd': str(alias / 'sub')},
            {'type': 'message', 'id': 'u1', 'parentId': None,
             'message': {'role': 'user', 'content': [{'type': 'text', 'text': 'Check links'}]}},
            {'type': 'message', 'id': 'a1', 'parentId': 'u1',
             'message': {'role': 'assistant', 'stopReason': 'stop', 'content': [{'type': 'text', 'text': body}]}},
        ]
        (store / 'sub.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n')

        # Dry run succeeds before docs/sessions/pi exists.
        self.assertEqual(reconcile(project, ['pi'], dry=True)[:2], (1, 0))
        self.assertEqual(reconcile(project, ['pi'])[:2], (1, 0))
        out, = project.output.glob('pi/*.md')
        text = out.read_text()
        self.assertIn('[local](../../../sub/local.md)', text)
        self.assertIn('[parent](../../../top.md)', text)
        self.assertIn('[wrong-base](top.md)', text)
        self.assertIn('[symlink](../../../sub/link.md)', text)
        self.assertIn('[alias-uri](../../../sub/local.md)', text)
        self.assertIn('[escape](../../outside.md)', text)

    def test_antigravity_rebases_project_files_and_keeps_external_absolute(self):
        home = self.project.stores['antigravity'][0]
        (home / 'conversations').mkdir(parents=True)
        log = home / 'brain' / 'one' / antigravity.LOGS / antigravity.FULL
        log.parent.mkdir(parents=True)
        log.write_text(fixture('antigravity'))
        db_path = home / 'conversations' / 'one.db'
        db = sqlite3.connect(db_path)
        self.addCleanup(db.close)
        uri = self.root.as_uri()
        from test_antigravity import field
        data = field(1, field(1, uri)) + field(6, 'one') + field(7, uri)
        db.execute('create table trajectory_metadata_blob(id text, data blob)')
        db.execute('insert into trajectory_metadata_blob values (?,?)', ('main', data))
        db.commit()

        (self.root / 'notes').mkdir()
        local_file = self.root / 'notes/in project.md'
        local_file.write_text('# Local\n')
        outside = self.base / 'external.md'
        outside.write_text('# External\n')

        content = '\n'.join([
            f'[local-uri]({local_file.as_uri()}#L5)',
            f'[local-rel](notes/in%20project.md)',
            f'[outside-uri]({outside.as_uri()})',
        ])
        with log.open('a') as f:
            f.write(json.dumps(dict(step_index=10, type='PLANNER_RESPONSE', source='MODEL',
                                    status='DONE', content=content)) + '\n')
        self.assertEqual(reconcile(self.project, ['antigravity'])[:2], (1, 0))
        out, = self.project.output.glob('antigravity/*.md')
        text = out.read_text()
        self.assertIn('[local-uri](../../notes/in%20project.md#L5)', text)
        self.assertIn('[local-rel](../../notes/in%20project.md)', text)
        self.assertIn(f'[outside-uri]({outside})', text)

    def test_reader_v5_refreshes_cached_v3_export(self):
        (self.root / 'notes').mkdir()
        (self.root / 'notes/a.md').write_text('ok\n')
        path = self.write_pi('[a](notes/a.md)')
        self.assertEqual(reconcile(self.project, ['pi'])[:2], (1, 0))
        out, = self.project.output.glob('pi/*.md')
        out.write_text(out.read_text().replace('../../notes/a.md', 'notes/a.md'))
        state = manifest(self.project)
        state['sources']['pi'][str(path)]['stat'][0] = 'reader-v3'
        state['sessions']['pi']['pi-links']['output_stat'] = stamp(out)
        save(self.project.state / 'state.json', state)
        self.assertEqual(reconcile(self.project, ['pi'])[:2], (1, 0))
        self.assertIn('[a](../../notes/a.md)', out.read_text())
