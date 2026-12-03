import os
from unittest.mock import patch

from support import Sandbox


class Update(Sandbox):
    def test_delegates_to_uv_outside_a_project_and_preserves_exit_status(self):
        fresh = self.base / 'uninitialized'
        fresh.mkdir()
        uv = self.base / 'uv'
        uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\nexit "$UV_TEST_STATUS"\n')
        uv.chmod(0o700)
        for code in (0, 17):
            with self.subTest(code=code), patch.dict(os.environ, PATH=str(self.base), UV_TEST_STATUS=str(code)):
                result = self.cli('update', cwd=fresh, check=False)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ['tool', 'upgrade', 'sessionmd'])
        self.assertEqual(list(fresh.iterdir()), [])

    def test_missing_uv_reports_actionable_error(self):
        with patch.dict(os.environ, PATH=str(self.base)):
            result = self.cli('update', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('uv not found on PATH', result.stderr)
        self.assertNotIn('Traceback', result.stderr)
