import json

from sessionmd.adapters import antigravity, pi
from sessionmd.render import render
from sessionmd.storage import save
from support import Sandbox, fixture


class TurnStats(Sandbox):
    def pi_log(self):
        rows = [json.loads(line) for line in fixture('pi', self.root).splitlines()]
        path = self.project.stores['pi'][0] / 'turns.jsonl'
        path.parent.mkdir(parents=True)
        # A tool-only call and its result are invisible, but their branch still matters.
        tool = rows[2]['message']
        tool.update(content=[{'type': 'toolCall', 'arguments': 'SECRET'}],
                    usage=dict(input=7, cacheRead=1000, cacheWrite=5, output=11, reasoning=4))
        rows.insert(3, dict(type='message', id='r', parentId='a', message=dict(role='toolResult', content='SECRET')))
        rows[4]['parentId'] = 'r'
        rows[5]['message'].update(timestamp=1767312001123, durationMs=2500, usage=dict(input=3, output=9))
        rows[-1]['message']['usage'] = dict(input=17, output=4)
        path.write_text('\n'.join(map(json.dumps, rows)) + '\n')
        return path

    def test_pi_counts_hidden_calls_on_own_branch_and_uses_completion_time(self):
        session = pi.parse(self.pi_log(), self.project.owns)
        for view in (True, False):
            text = render(session, self.root, final_replies_only=view, turn_stats=True)
            self.assertIn('> Elapsed: 3.5s · Tokens: 1,015 in / 20 out · Tool calls: 1\n\nSecond step.', text)
            self.assertIn('> Tokens: 17 in / 4 out · Tool calls: 0\n\nSpectral expansion.', text)
            self.assertEqual(text.count('Tool calls:'), 2)
            self.assertNotIn('SECRET', text)

    def test_antigravity_aggregates_planners_only_and_omits_partial_stats(self):
        rows = [json.loads(line) for line in fixture('antigravity').splitlines()]
        rows[1].update(input_tokens=2, cache_read_tokens=90, output_tokens=4)
        rows[2].update(input_tokens=100, output_tokens=100)  # tool execution, not another call
        rows[3].update(input_tokens=5, output_tokens=3)
        rows += [dict(rows[0], step_index=4), dict(rows[1], step_index=5, input_tokens=True),
                 dict(rows[3], step_index=6, created_at='2000-01-01T00:00:00Z'),
                 dict(rows[0], step_index=7), dict(rows[3], step_index=8),
                 dict(rows[1], step_index=9, status='RUNNING')]
        path = self.base / 'transcript.jsonl'
        path.write_text('\n'.join(map(json.dumps, rows)))
        session = antigravity.parse(path, self.project.owns, ('id', str(self.root), False, len(rows)))
        text = render(session, self.root, turn_stats=True, final_replies_only=False)
        self.assertIn('> To final step: 5s · Tokens: 97 in / 7 out · Tool calls: 1\n\nThe norm', text)
        self.assertIn('> Tool calls: 1\n\nThe norm', text)
        self.assertEqual(text.count('Tool calls:'), 2)  # no stats on superseded candidate or running step

    def test_config_backfills_same_file_and_command_override_is_temporary(self):
        self.pi_log()
        self.write_codex()
        self.cli('sync')
        out, = self.project.output.glob('pi/*.md')
        original = out.read_bytes()
        self.assertNotIn(b'Tool calls:', original)
        self.assertIn('1 export(s) would change', self.cli('sync', '--turn-stats', '--dry-run').stdout)
        self.assertEqual(out.read_bytes(), original)
        config = self.project.state / 'config.json'
        save(config, {'version': 1, 'turn_stats': True})
        self.assertIn('1 export(s) changed', self.cli('sync').stdout)
        self.assertIn('Tool calls:', out.read_text())
        self.assertIn('0 export(s) changed', self.cli('sync').stdout)
        self.cli('sync', '--no-turn-stats')
        self.assertEqual(out.read_bytes(), original)
        self.cli('sync')
        self.assertIn('Tool calls:', out.read_text())
        save(config, {'version': 1, 'turn_stats': 'false'})
        self.assertIn('turn_stats must be true or false', self.cli('sync', check=False).stderr)
