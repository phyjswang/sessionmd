import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sessionmd.project import project_at

FIXTURES = Path(__file__).parent / 'fixtures'


def fixture(agent, cwd='/research/demo/src'):
    return (FIXTURES / (agent + '.jsonl')).read_text().replace('__CWD__', str(cwd))


def append(path, row):
    with path.open('a') as f:
        f.write(json.dumps(row) + '\n')


def event(text):
    return {'type': 'event_msg', 'payload': {'type': 'task_complete', 'last_agent_message': text}}


class Sandbox(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name).resolve()
        self.root = self.base / 'demo'
        self.root.mkdir()
        env = {'HOME': str(self.base / 'home'), 'CODEX_HOME': str(self.base / 'codex'),
               'CLAUDE_CONFIG_DIR': str(self.base / 'claude'), 'PI_CODING_AGENT_DIR': str(self.base / 'pi'),
               'PI_CODING_AGENT_SESSION_DIR': str(self.base / 'pi/sessions'),
               'PYTHONPATH': str(FIXTURES.parents[1]), 'GIT_CONFIG_NOSYSTEM': '1'}

        ctx = patch.dict(os.environ, env)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.project = project_at(self.root, init=True)
        self.store = self.project.stores['codex'][0]
        self.store.mkdir(parents=True)

    def write_codex(self, sid='thread', cwd=None):
        path = self.store / ('rollout-' + sid + '.jsonl')
        path.write_text(fixture('codex', cwd or self.root / 'src').replace('"thread"', json.dumps(sid)))
        return path

    def cli(self, *args, check=True, cwd=None):
        result = subprocess.run([sys.executable, '-m', 'sessionmd', *args], cwd=cwd or self.root,
                                capture_output=True, text=True, timeout=10)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result
