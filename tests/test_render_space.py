import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

from workflow import render_space as rs

Usage = namedtuple('Usage', 'total used free')


class RenderSpaceTests(unittest.TestCase):
    def setUp(self):
        self.cache = Path(tempfile.mkdtemp())
        self.free = 100
        self.sizes = {}

    def fake_usage(self, _path):
        return Usage(1000, 1000 - self.free, self.free)

    def make(self, path, size=0):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'x')
        self.sizes[path] = size
        return path

    def run_check(self, required, sizes, **kwargs):
        """free 随删除的文件增加，模拟真实磁盘。"""
        self.sizes.update(sizes)
        real_unlink, real_rmtree = Path.unlink, rs.shutil.rmtree

        def unlink(path, missing_ok=False):
            self.free += self.sizes.get(path, 0)
            real_unlink(path, missing_ok=missing_ok)

        def rmtree(path, ignore_errors=False):
            self.free += sum(v for k, v in self.sizes.items() if path in k.parents)
            real_rmtree(path, ignore_errors=ignore_errors)
        with patch.object(rs.shutil, 'disk_usage', self.fake_usage), \
             patch.object(Path, 'unlink', unlink), patch.object(rs.shutil, 'rmtree', rmtree):
            rs.ensure_space(self.cache, required, 'p' * 64, **kwargs)

    def test_nothing_is_removed_when_space_is_already_enough(self):
        old = self.make(self.cache / 'interpolate-old' / 'audio.flac', 50)
        self.run_check(90, {old: 50})
        self.assertTrue(old.exists())

    def test_orphaned_work_folders_are_removed_but_the_running_one_is_kept(self):
        stale = self.make(self.cache / 'interpolate-stale' / 'audio.flac', 30)
        current = self.make(self.cache / 'interpolate-current' / 'audio.flac', 30)
        self.run_check(120, {stale: 30, current: 30}, keep=(self.cache / 'interpolate-current',))
        self.assertFalse(stale.exists())
        self.assertTrue(current.exists())

    def test_review_audio_cache_is_removed_oldest_first_only_as_far_as_needed(self):
        root = self.cache / 'content-review-audio'
        sizes = {}
        for i, name in enumerate(('a', 'b')):
            for suffix, size in (('.flac', 30), ('.json', 0), ('.lock', 0)):
                path = root / (name + suffix)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'x')
                sizes[path] = size
            import os
            os.utime(root / (name + '.flac'), (1000 + i, 1000 + i))
        self.run_check(125, sizes)
        self.assertFalse((root / 'a.flac').exists())
        self.assertTrue((root / 'b.flac').exists())

    def test_models_and_unrelated_files_are_never_removed(self):
        model = self.make(self.cache / 'fibo2-edit-turbo-q4' / 'weights.bin', 500)
        diag = self.make(self.cache / 'lowlands-audio-diagnosis.flac', 40)
        with self.assertRaises(RuntimeError):
            self.run_check(10_000, {model: 500, diag: 40})
        self.assertTrue(model.exists() and diag.exists())

    def test_error_reports_the_remaining_shortfall(self):
        with self.assertRaisesRegex(RuntimeError, '清理可重建缓存后仍缺'):
            self.run_check(10 ** 10, {})


if __name__ == '__main__':
    unittest.main()


class GitLeftoverTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.packs = self.repo / '.git/objects/pack'
        self.packs.mkdir(parents=True)

    def make(self, name, age_hours):
        path = self.packs / name
        path.write_bytes(b'x' * 10)
        import os
        os.utime(path, (1_000_000 - age_hours * 3600,) * 2)
        return path

    def clean(self):
        with patch.object(rs.subprocess, 'run') as run:
            run.return_value.stdout = ''
            return rs.clean_git_leftovers(self.repo, now=1_000_000)

    def test_old_leftovers_are_removed_and_counted(self):
        old = self.make('tmp_pack_old', 72)
        self.assertEqual(self.clean(), 10)
        self.assertFalse(old.exists())

    def test_recent_temp_packs_and_real_packs_are_kept(self):
        fresh = self.make('tmp_pack_fresh', 1)
        real = self.make('pack-abc.pack', 500)
        self.assertEqual(self.clean(), 0)
        self.assertTrue(fresh.exists() and real.exists())

    def test_a_file_a_running_git_holds_open_is_kept(self):
        busy = self.make('tmp_pack_busy', 72)
        with patch.object(rs.subprocess, 'run') as run:
            run.return_value.stdout = 'git 123 user 5w REG ...'
            self.assertEqual(rs.clean_git_leftovers(self.repo, now=1_000_000), 0)
        self.assertTrue(busy.exists())

    def test_missing_repository_is_not_an_error(self):
        self.assertEqual(rs.clean_git_leftovers(self.repo / 'nowhere'), 0)
