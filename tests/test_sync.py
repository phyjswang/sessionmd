import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

from sessionmd.adapters import codex
from sessionmd.model import Problem
from sessionmd.project import project_at
from sessionmd.storage import save
from sessionmd.sync import manifest, reconcile
from support import Sandbox, append, event


class Sync(Sandbox):
    def scan(self):
        return reconcile(self.project, ['codex'])[:2]

    def test_only_supported_providers_are_scanned(self):
        claude_store = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects/encoded'
        claude_store.mkdir(parents=True)
        (claude_store / 'ignored.jsonl').write_text('this is not JSON')
        self.cli('sync', '--agent', 'all')
        supported = {'codex', 'antigravity', 'pi'}
        self.assertEqual(set(self.project.stores), supported)
        self.assertEqual(set(manifest(self.project)['agents']), supported)
        self.assertNotIn('claude', self.cli('sync', '--help').stdout)
        self.assertNotEqual(self.cli('sync', '--agent', 'claude', check=False).returncode, 0)

    def test_resume_archive_replacement_and_unchanged_mtime(self):
        path = self.write_codex()
        other = self.write_codex('other')
        self.assertEqual(self.scan(), (2, 0))
        out = self.project.output / 'codex'
        first, = out.glob('*--thread.md')
        untouched, = out.glob('*--other.md')
        stamp = untouched.stat().st_mtime_ns
        state_mtime = (self.project.state / 'state.json').stat().st_mtime_ns
        with patch.object(codex, 'parse', side_effect=AssertionError('reparsed unchanged source')):
            self.assertEqual(self.scan(), (0, 0))
        self.assertEqual(state_mtime, (self.project.state / 'state.json').stat().st_mtime_ns)
        archive = self.project.stores['codex'][1]
        archive.mkdir()
        path = path.rename(archive / path.name)
        append(path, event('Resumed.'))
        self.assertEqual(self.scan(), (1, 0))
        replacement = path.with_suffix('.new')
        replacement.write_text(path.read_text().replace('Derive the energy.', 'A different title.'))
        replacement.replace(path)
        self.assertEqual(self.scan(), (1, 0))
        self.assertEqual(first.read_text().count('Resumed.'), 1)
        self.assertIn('# A different title.', first.read_text())
        self.assertEqual(len(list(out.iterdir())), 2)
        self.assertEqual(untouched.stat().st_mtime_ns, stamp)
        other.unlink()
        self.assertEqual(self.scan(), (0, 0))
        self.assertTrue(untouched.exists())
        self.assertEqual(manifest(self.project)['agents']['codex']['missing_sources'], 1)

    def test_partial_malformed_or_shorter_source_retains_last_good(self):
        path = self.write_codex()
        self.scan()
        out, = self.project.output.glob('codex/*.md')
        saved, original = out.read_bytes(), path.read_bytes()
        for broken in (original + b'{"incomplete":', original + b'{private invalid!}\n{}\n',
                       b'\n'.join(original.splitlines()[:5]), original + b'\xff'):
            path.write_bytes(broken)
            self.assertEqual(self.scan(), (0, 1))
            self.assertEqual(out.read_bytes(), saved)
            self.assertNotIn('private invalid', json.dumps(manifest(self.project)))
        path.write_bytes(original)
        append(path, event('Recovered.'))
        self.assertEqual(self.scan(), (1, 0))
        self.assertIn('Recovered.', out.read_text())

    def test_reply_view_switch_is_reversible_on_unchanged_source(self):
        source = self.write_codex()
        self.cli('sync')
        out, = self.project.output.glob('codex/*.md')
        quiet, mtime = out.read_text(), out.stat().st_mtime_ns
        self.assertNotIn('First choose a basis.', quiet)
        self.assertIn('view: final-replies-only', quiet)
        self.cli('sync', '--final-replies-only')
        self.assertEqual(out.stat().st_mtime_ns, mtime)
        self.assertIn('1 export(s) would change', self.cli('sync', '--dry-run', '--include-intermediate').stdout)
        self.assertEqual(out.read_text(), quiet)
        self.cli('sync', '--include-intermediate')
        full = out.read_text()
        self.assertIn('First choose a basis.', full)
        # Prior versions stored full exports without recording a view.
        state = manifest(self.project)
        del state['sessions']['codex']['thread']['final_replies_only']
        save(self.project.state / 'state.json', state)
        self.cli('sync')
        self.assertEqual(out.read_text(), quiet)
        self.cli('sync', '--include-intermediate')
        self.assertEqual(out.read_text(), full)
        source.unlink()
        self.cli('sync')
        self.assertEqual(out.read_text(), full)

    def test_dry_run_does_not_create_files_and_exports_are_private(self):
        self.write_codex()
        before = list(self.project.output.rglob('*'))
        self.cli('sync', '--dry-run')
        self.assertEqual(list(self.project.output.rglob('*')), before)
        self.cli('sync')
        for p in [self.project.output, *self.project.output.rglob('*')]:
            self.assertEqual(p.stat().st_mode & 0o777, 0o700 if p.is_dir() else 0o600)

    def test_change_during_parse_is_retried(self):
        path = self.write_codex()
        parser = codex.parse

        def race(p, owns):
            session = parser(p, owns)
            append(path, event('Arrived during backfill.'))
            return session
        with patch.object(codex, 'parse', race):
            self.assertEqual(self.scan(), (0, 1))
        self.assertEqual(self.scan(), (1, 0))

    def test_root_sibling_symlink_nested_project_and_exclusion(self):
        nested = self.root / 'child'; nested.mkdir()
        project_at(nested, setting='notes', init=True)
        (self.root / 'link').symlink_to(self.base / 'external')
        alias = self.base / 'alias'; alias.symlink_to(self.root)
        for i, cwd in enumerate([self.root, alias / 'src', self.base / 'demo-old', self.root / 'link/work',
                                 nested / 'src', self.root / 'excluded/project']):
            self.write_codex(str(i), cwd)
        self.project.excludes.append(self.root / 'excluded')
        self.assertEqual(self.scan(), (2, 0))
        self.assertEqual(set(manifest(self.project)['sessions']['codex']), {'0', '1'})
        self.assertIn(str(nested / 'notes'), self.cli('status', cwd=nested).stdout)

    def test_history_override_and_root_resolution(self):
        path = self.write_codex()
        new = self.base / 'elsewhere'; new.mkdir()
        path.rename(new / path.name)
        save(self.project.state / 'config.json', {'version': 1, 'history_roots': {'codex': [str(new)]}})
        sub = self.root / 'sub'; sub.mkdir()
        self.cli('sync', cwd=sub)
        self.assertEqual(len(list(self.project.output.glob('codex/*.md'))), 1)

    def test_output_traversal_symlink_and_existing_permissions(self):
        empty = self.base / 'empty'; empty.mkdir()
        (empty / 'link').symlink_to(self.root)
        (empty / 'public').mkdir(mode=0o755)
        (empty / 'public').chmod(0o755)
        for name in ('../escape', '/tmp/escape', '.git/out', 'link/notes', 'public'):
            with self.subTest(name=name), self.assertRaises(Problem):
                project_at(empty, setting=name, init=True)
        self.write_codex()
        (self.project.output / 'codex').symlink_to(empty)
        self.assertEqual(self.scan(), (0, 1))
        self.assertEqual(list(empty.glob('*.md')), [])

    def test_custom_git_exclude_is_local_escaped_and_idempotent(self):
        repo = self.base / 'git'; repo.mkdir()
        def git(*args):
            return subprocess.run(['git', '--no-pager', '-C', repo, *args], check=True, capture_output=True, text=True).stdout
        git('init', '-q')
        name = 'research [notes]'
        for _ in range(2):
            self.cli('init', '--output', name, cwd=repo)
        self.assertFalse((repo / '.gitignore').exists())
        self.assertTrue(git('check-ignore', name + '/codex/x.md', '.sessionmd.json'))
        self.assertEqual((repo / '.git/info/exclude').read_text().count('research'), 1)
        # Worktree-specific gitdir differs from the shared info/exclude location.
        git('-c', 'user.name=Test', '-c', 'user.email=t@example.invalid', 'commit', '--allow-empty', '-qm', 'test')
        other = self.base / 'worktree'
        git('worktree', 'add', '-q', '--detach', str(other))
        sub = other / 'sub'; sub.mkdir()
        self.assertIn(str(other) + '\n', self.cli('init', cwd=sub).stdout)
        self.assertTrue((other / '.sessions/.sessionmd/config.json').exists())
        subprocess.run(['git', '--no-pager', '-C', other, 'check-ignore', '.sessions/pi/test.md'], check=True, capture_output=True)
