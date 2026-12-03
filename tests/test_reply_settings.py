import json

from sessionmd.adapters import antigravity, codex, pi
from sessionmd.render import render
from sessionmd.storage import save
from sessionmd.sync import manifest, stamp
from support import FIXTURES, Sandbox, append, event, fixture


class ReplySettings(Sandbox):
    def test_pi_settings_follow_parents_and_reply_fields_take_precedence(self):
        path = self.base / 'pi.jsonl'
        rows = [json.loads(line) for line in fixture('pi', self.root).splitlines()]
        header, user, progress, compaction, answer, branch, alternate = rows
        changes = [
            {'id': 'm1', 'parentId': None, 'type': 'model_change', 'modelId': 'first'},
            {'id': 't1', 'parentId': 'm1', 'type': 'thinking_level_change', 'thinkingLevel': 'low'},
            {'id': 'm2', 'parentId': 'u', 'type': 'model_change', 'modelId': 'second'},
            {'id': 't2', 'parentId': 'm2', 'type': 'thinking_level_change', 'thinkingLevel': 'high'},
        ]
        user['parentId'] = 't1'
        progress['parentId'] = 't2'
        # Direct message metadata overrides the selection for this reply only.
        progress['message'].update(model='alias', responseModel='served', thinkingLevel='medium')
        for row in (header, *changes[:2], user, *changes[2:], progress, compaction, answer, branch, alternate):
            append(path, row)
        s = pi.parse(path, self.project.owns)
        self.assertEqual([(m.model, m.thinking_level) for m in s.messages],
                         [(None, None), ('served', 'medium'), ('second', 'high'), ('first', 'low')])
        quiet = render(s, self.root, timestamps=True)
        self.assertIn('## Assistant — Model: `second` — Thinking: `high` — 2026-01-02 00:00:03 UTC — Entry 3 (after 1)', quiet)
        self.assertIn('## Assistant — Model: `first` — Thinking: `low` — Entry 4 (after 1)', quiet)
        self.assertNotIn('served', quiet)
        self.assertIn('## Assistant — Model: `served` — Thinking: `medium`', render(s, self.root, final_replies_only=False))

    def test_codex_settings_are_turn_local_even_for_identical_completion_text(self):
        path = self.base / 'codex.jsonl'
        append(path, json.loads(fixture('codex', self.root).splitlines()[0]))
        for context in ({'model': 'first', 'effort': 'high'}, {'model': 'second'}, None):
            append(path, {'type': 'event_msg', 'payload': {'type': 'task_started'}})
            if context:
                append(path, {'type': 'turn_context', 'payload': context})
            if context and 'effort' in context:
                append(path, {'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': 'Checking.'}})
                append(path, {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant', 'content': 'Done.'}})
                append(path, {'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
                    'type': 'AgentMessage', 'content': 'Done.', 'phase': 'final_answer'}}})
            append(path, event('Done.'))
            append(path, event('Done.'))  # replay, not another reply
        s = codex.parse(path, self.project.owns)
        self.assertEqual([(m.text, m.model, m.thinking_level) for m in s.messages],
                         [('Checking.', 'first', 'high'), ('Done.', 'first', 'high'),
                          ('Done.', 'second', None), ('Done.', None, None)])

    def test_antigravity_uses_only_step_settings_not_reasoning_or_model_suffix(self):
        path = self.base / 'steps.jsonl'
        rows = [json.loads(line) for line in (FIXTURES / 'antigravity.jsonl').read_text().splitlines()]
        rows[1].update(model='model-high')
        rows[3].update(model='bad\n## Heading', thinking_level='off')
        for row in rows:
            append(path, row)
        s = antigravity.parse(path, self.project.owns, ('one', str(self.root), False, 4))
        full = render(s, self.root, final_replies_only=False)
        self.assertIn('## Assistant — Model: `model-high`\n', full)
        self.assertIn('## Assistant — Thinking: `off`\n', full)
        self.assertNotIn('HIDDEN', full)

    def test_sync_refreshes_cached_exports_after_reader_upgrade(self):
        path = self.write_codex()
        append(path, {'type': 'turn_context', 'payload': {'model': 'new'}})
        append(path, event('Another answer.'))
        self.cli('sync')
        # Simulate an old archive and its valid source/output fingerprints.
        archive, = self.project.output.glob('codex/*.md')
        archive.write_text(archive.read_text().replace(' — Model: `new`', ''))
        state = manifest(self.project)
        state['sources']['codex'][str(path)]['stat'][0] = 'reader-v2'
        state['sessions']['codex']['thread']['output_stat'] = stamp(archive)
        save(self.project.state / 'state.json', state)
        self.assertIn('1 export(s) changed', self.cli('sync').stdout)
        self.assertIn('## Assistant — Model: `new`\n\nAnother answer.', archive.read_text())
        self.assertIn('0 export(s) changed', self.cli('sync').stdout)
