import json
from pathlib import Path

from contrib import claude  # prototype; not part of the installed CLI
from sessionmd.adapters import codex, pi
from sessionmd.model import FormatError, Session
from sessionmd.render import filename, render
from support import FIXTURES, Sandbox, append, fixture


class Adapters(Sandbox):
    def parse(self, module):
        name = module.__name__.split('.')[-1]
        path = self.base / 'native.jsonl'
        path.write_text(fixture(name))
        return module.parse(path, lambda p: p == '/research/demo/src')

    def test_codex_golden_mixed_versions_and_repeated_completion(self):
        s = self.parse(codex)
        self.assertEqual(render(s, Path('/research/demo'), final_replies_only=False), (FIXTURES / 'codex.md').read_text())
        quiet = render(s, self.root)
        self.assertNotIn('First choose a basis.', quiet)
        self.assertEqual(quiet.count('## User'), 2)
        self.assertEqual(quiet.count('## Assistant'), 2)
        self.assertIn('The energy is $E=mc^2$.', quiet)
        self.assertIn('Joules.', quiet)

    def test_codex_phase_without_completion_and_interrupted_turn(self):
        path = self.write_codex()
        for phase, text in [('commentary', 'Progress.'), ('final_answer', 'Result.')]:
            append(path, {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant', 'phase': phase,
                                                                'content': [{'type': 'output_text', 'text': text}]}})
            append(path, {'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': text}})
        append(path, {'type': 'event_msg', 'payload': {'type': 'task_started'}})
        append(path, {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'Another question?'}})
        append(path, {'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': 'Still working.'}})
        append(path, {'type': 'event_msg', 'payload': {'type': 'turn_aborted'}})
        s = codex.parse(path, self.project.owns)
        quiet = render(s, self.root)
        self.assertEqual(quiet.count('Result.'), 1)
        self.assertNotIn('Progress.', quiet)
        self.assertNotIn('Still working.', quiet)
        self.assertIn('Another question?', quiet)

    def test_claude_synthetic_events_and_branch_topology(self):
        s = self.parse(claude)
        self.assertTrue(s.branched)
        self.assertEqual([m.text for m in s.messages], ['Show the integral.', 'First fix the boundary.',
                                                       'The integral vanishes.', 'Use a contour instead.'])
        self.assertEqual(s.messages[-1].label, 'Entry 4 (after 1)')
        self.assertEqual(s.cwd, '/research/demo/src')

    def test_pi_branch_after_compaction(self):
        s = self.parse(pi)
        self.assertEqual([m.text for m in s.messages], ['Compare methods.\n\n[Non-text attachment omitted]',
                                                       'Direct integration.', 'Second step.', 'Spectral expansion.'])
        self.assertTrue(s.branched)
        self.assertEqual(s.messages[-1].label, 'Entry 4 (after 1)')
        quiet = render(s, self.root)
        self.assertIn('active branch is unknown', quiet)
        self.assertNotIn('Direct integration.', quiet)
        self.assertIn('Entry 3 (after 1)\n\nSecond step.', quiet)
        self.assertIn('Entry 4 (after 1)\n\nSpectral expansion.', quiet)
        self.assertIn('Entry 3 (after 2)', render(s, self.root, final_replies_only=False))

    def test_pi_unknown_version_not_assumed_linear(self):
        path = self.base / 'pi.jsonl'
        path.write_text(fixture('pi').replace('"version":3', '"version":42'))
        with self.assertRaises(FormatError):
            pi.parse(path, lambda _: True)

    def test_codex_rollback_is_not_linear_history(self):
        path = self.write_codex()
        append(path, {'type': 'event_msg', 'payload': {'type': 'thread_rolled_back', 'num_turns': 1}})
        append(path, {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'Try again.'}})
        s = codex.parse(path, self.project.owns)
        self.assertTrue(s.branched)
        self.assertEqual(s.messages[0].label, 'Before rollback')
        self.assertIn('After rollback', s.messages[-1].label)
        append(path, {'type': 'event_msg', 'payload': {'type': 'thread_rolled_back'}})
        with self.assertRaisesRegex(FormatError, 'rollback'):
            codex.parse(path, self.project.owns)

    def test_ids_cannot_escape_or_collide_by_sanitization(self):
        names = {filename(Session('pi', sid, '/', None)) for sid in ('../../id', '../id', 'id', '💡' * 300)}
        self.assertEqual(len(names), 4)
        self.assertTrue(all(Path(n).name == n and len(n) < 255 for n in names))

    def test_missing_first_claude_id_is_not_replaced_by_a_later_origin(self):
        path = self.base / 'claude.jsonl'
        path.write_text(fixture('claude', self.base / 'unrelated').replace('"uuid":"u1",', '', 1))
        with self.assertRaisesRegex(FormatError, 'entry ID'):
            claude.parse(path, self.project.owns)

    def test_separate_claude_reminder_block_does_not_hide_user_text(self):
        path = self.base / 'claude.jsonl'
        row = json.loads(fixture('claude').splitlines()[0])
        row['message']['content'] = [{'type': 'text', 'text': '<system-reminder>private</system-reminder>'},
                                     {'type': 'text', 'text': 'My prompt.'}]
        append(path, row)
        self.assertEqual(claude.parse(path, lambda _: True).messages[0].text, 'My prompt.')

    def test_public_preview_example_matches_renderer(self):
        s = pi.parse(FIXTURES / 'pi-math.jsonl', lambda _: True)
        example = FIXTURES.parents[1] / 'docs/preview-example.md'
        self.assertEqual(render(s, Path(s.cwd)), example.read_text())

    def test_long_content_not_truncated(self):
        text = 'long text β ' * 45000
        path = self.write_codex()
        append(path, {'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': text}})
        self.assertEqual(codex.parse(path, self.project.owns).messages[-1].text, text)
