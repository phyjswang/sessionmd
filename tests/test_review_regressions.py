import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

from sessionmd.adapters import agy_metadata, antigravity, codex
from sessionmd.math import normalize_math
from sessionmd.model import FormatError, Problem, Session
from sessionmd.project import project_at
from sessionmd.render import filename, render
from sessionmd.storage import lock, save
from sessionmd.sync import manifest, reconcile
from sessionmd.watch import stop
from support import Sandbox, append, event


class ReviewRegressions(Sandbox):
    def test_case_alias_cannot_bypass_exclusion(self):
        excluded = self.root / 'Independent'
        excluded.mkdir()
        alias = self.root / 'independent'
        if not alias.exists():
            self.skipTest('requires case-insensitive volume')
        self.project.excludes = [excluded]
        self.assertFalse(self.project.owns(str(alias / 'historical-subdir')))
        self.assertTrue(self.project.owns(str(self.root.with_name(self.root.name.upper()) / 'src')))

    def test_open_rollback_transaction_is_not_attribution(self):
        p = self.base / 'conversation_summaries.db'
        db = sqlite3.connect(p)
        self.addCleanup(db.close)
        db.execute('pragma journal_mode=delete')
        db.execute('create table conversation_summaries(conversation_id, workspace_uris, parent_conversation_id, step_count)')
        db.execute("insert into conversation_summaries values ('id','[]',null,1)")
        db.commit()
        agy_metadata.index(self.base)  # also exercise a warm cache
        db.execute("update conversation_summaries set workspace_uris='[1]'")
        with self.assertRaisesRegex(FormatError, 'rollback journal'):
            agy_metadata.index(self.base)
        db.rollback()
        self.assertEqual(agy_metadata.index(self.base)['id'][0], '[]')

    def test_unique_codex_final_survives_higher_rank_commentary(self):
        p = self.write_codex()
        append(p, {'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': 'Working.'}})
        append(p, {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant',
               'phase': 'final_answer', 'content': [{'type': 'output_text', 'text': 'Distinct result.'}]}})
        session = codex.parse(p, self.project.owns)
        for final_only in (True, False):
            text = render(session, self.root, final_replies_only=final_only)
            self.assertEqual(text.count('Distinct result.'), 1)
            self.assertEqual('Working.' in text, not final_only)

    def test_init_fails_if_archive_is_not_ignored(self):
        repo = self.base / 'repo'; repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        (repo / '.gitignore').write_text('!/.sessions/\n')
        with self.assertRaisesRegex(Problem, 'exclusion'):
            project_at(repo, init=True)
        self.assertFalse((repo / '.sessions/.sessionmd/config.json').exists())

    def test_interrupted_initial_export_recovers_without_adopting_unrelated_files(self):
        p = self.write_codex()
        def fail_commit(path, data):
            if path.name == 'state.json':
                raise OSError('interrupted commit')
            save(path, data)
        with patch('sessionmd.sync.save', side_effect=fail_commit), self.assertRaises(OSError):
            reconcile(self.project, ['codex'])
        dest, = self.project.output.glob('codex/*.md')
        original = dest.read_bytes()
        append(p, event('New after interruption.'))
        dest.write_text('unrelated file')
        self.write_codex('unrelated-session')
        changed, failures, state = reconcile(self.project, ['codex'])
        self.assertEqual((changed, failures), (1, 1))
        self.assertIn('modified', next(iter(state['agents']['codex']['issues'])))
        self.assertEqual(dest.read_text(), 'unrelated file')
        dest.write_bytes(original)
        self.assertEqual(reconcile(self.project, ['codex'])[:2], (1, 0))
        self.assertIn('New after interruption.', dest.read_text())
        self.assertEqual(list(self.project.state.glob('creating-*')), [])

    def test_detached_worker_isolated_and_stoppable_after_invalid_config(self):
        # A benign filename collision should not break startup of the installed worker.
        (self.root / 'yaml.py').write_text('raise ImportError("not PyYAML")\n')
        # Use the console script, not python -m, for the parent invocation.
        cli = Path(sys.executable).with_name('sessionmd')
        def run(*args):
            return subprocess.run([cli, *args], cwd=self.root, capture_output=True, timeout=10,
                                  env={k: v for k, v in os.environ.items() if k != 'PYTHONPATH'})
        result = run('watch', '--detach', '--poll-only')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.addCleanup(run, 'stop')
        (self.project.state / 'config.json').write_text('{')
        status = run('status', '--verbose')
        self.assertNotEqual(status.returncode, 0)
        self.assertIn(b'Worker: detached', status.stdout)
        self.assertIn(b'Worker settings:', status.stdout)
        self.assertIn(b'Watcher stopped', run('stop').stdout)

    def test_reserved_output_names_do_not_leave_a_broken_project(self):
        repo = self.base / 'new'; repo.mkdir()
        for name in ('.sessionmd.json', 'inner/.sessions'):
            with self.assertRaises(Problem):
                project_at(repo, setting=name, init=True)
        self.assertEqual(list(repo.iterdir()), [])

    def test_permission_error_is_not_a_deleted_source(self):
        if os.getuid() == 0:
            self.skipTest('requires unprivileged user')
        folder = self.store / 'restricted'; folder.mkdir()
        self.write_codex().rename(folder / 'rollout-moved.jsonl')
        reconcile(self.project, ['codex'])
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o700)
        self.write_codex('accessible')
        changed, errors, state = reconcile(self.project, ['codex'])
        self.assertEqual((changed, errors), (1, 1))
        self.assertEqual(state['agents']['codex']['missing_sources'], 0)
        self.assertEqual(len(state['sources']['codex']), 2)

    def test_reused_source_path_is_not_a_live_copy_of_archived_id(self):
        p = self.write_codex()
        reconcile(self.project, ['codex'])
        archive = self.project.stores['codex'][1]; archive.mkdir()
        moved = p.rename(archive / p.name)
        self.write_codex('replacement').rename(p)
        append(moved, event('More from the archive.'))
        self.assertEqual(reconcile(self.project, ['codex'])[:2], (2, 0))
        moved.unlink()
        state = reconcile(self.project, ['codex'])[2]
        self.assertEqual(state['agents']['codex']['missing_sources'], 1)

    def test_malformed_manifest_is_not_overwritten(self):
        self.write_codex(); reconcile(self.project, ['codex'])
        state = manifest(self.project)
        del state['sessions']['codex']['thread']['warnings']
        path = self.project.state / 'state.json'
        save(path, state); original = path.read_bytes()
        run = self.cli('sync', check=False)
        self.assertNotEqual(run.returncode, 0)
        self.assertNotIn('Traceback', run.stderr)
        self.assertEqual(path.read_bytes(), original)

    def test_marker_mention_in_antigravity_metadata_is_not_dialogue(self):
        p = self.base / 'transcript.jsonl'
        append(p, dict(type='USER_INPUT', source='USER_EXPLICIT', step_index=0,
               content='<USER_REQUEST>Question.</USER_REQUEST>\n<ADDITIONAL_METADATA>mention </USER_REQUEST> only</ADDITIONAL_METADATA>'))
        session = antigravity.parse(p, self.project.owns, ('one', str(self.root), False, 1))
        self.assertEqual([m.text for m in session.messages], ['Question.'])

    def test_literal_quoted_fence_does_not_close_outer_code(self):
        literal = '```text\n> ```\n\\(literal\\)\n```\n'
        self.assertEqual(normalize_math(literal + r'\(x\)'), literal + '$x$')
        self.assertEqual(normalize_math(r'> \[x\]'), r'> \[x\]')

    def test_antigravity_whitespace_planner_content_and_bool_step_index(self):
        p = self.base / 'whitespace.jsonl'
        append(p, dict(type='USER_INPUT', source='USER_EXPLICIT', step_index=0, content='Hello.'))
        append(p, dict(type='PLANNER_RESPONSE', source='MODEL', step_index=1, status='DONE', content='\n  ',
                       tool_calls=[{'name': 'read'}]))
        append(p, dict(type='PLANNER_RESPONSE', source='MODEL', step_index=2, status='DONE', content='Done.'))
        session = antigravity.parse(p, self.project.owns, ('one', str(self.root), False, 3))
        self.assertEqual([(m.role, m.text, m.is_final) for m in session.messages],
                         [('user', 'Hello.', False), ('assistant', 'Done.', True)])
        for bad in (dict(type='PLANNER_RESPONSE', source='MODEL', step_index=3, content=['bad']),
                    dict(type='PLANNER_RESPONSE', source='MODEL', step_index=3, content='bad\x00'),
                    dict(type='USER_INPUT', source='USER_EXPLICIT', step_index=True, content='Hi.')):
            bad_path = self.base / 'bad.jsonl'
            bad_path.write_text('')
            append(bad_path, bad)
            with self.subTest(bad=bad), self.assertRaises(FormatError):
                antigravity.parse(bad_path, self.project.owns, ('one', str(self.root), False, 1))

    def test_uninitialized_status_and_stop_report_not_initialized(self):
        fresh = self.base / 'uninitialized'
        fresh.mkdir()
        for cmd in ('status', 'stop'):
            result = self.cli(cmd, '--project', str(fresh), check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('project not initialized; run sessionmd init', result.stderr)

    def test_codex_image_only_message_and_non_string_created_at(self):
        p = self.write_codex()
        append(p, {'type': 'event_msg', 'payload': {'type': 'task_started'}})
        append(p, {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '', 'images': ['a.png']}})
        session = codex.parse(p, self.project.owns)
        self.assertEqual(session.messages[-1].text, '[Non-text attachment omitted]')
        self.assertTrue(filename(Session('codex', 'id', '/demo', 1767312000)).startswith('undated--'))

    def test_stop_waits_for_writer_lock_release(self):
        acquired, released = threading.Event(), threading.Event()
        def hold():
            with lock(self.project.state / 'writer.lock'):
                acquired.set()
                time.sleep(0.15)
            released.set()
        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.assertTrue(acquired.wait(2))
        calls = iter([{'token': 'a' * 48, 'detached': True}])
        with patch('sessionmd.watch.worker', side_effect=lambda _: next(calls, {})):
            self.assertIn('Watcher stopped', stop(self.project))
        self.assertTrue(released.is_set())
        with lock(self.project.state / 'writer.lock'):
            pass
