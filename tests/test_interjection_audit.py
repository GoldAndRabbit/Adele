import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pysubs2

from workflow.live.paths import read_json, write_json
from workflow.song.interjection_audit import analyze, inventory, repair


class InterjectionAuditTests(unittest.TestCase):
    def fixture(self, root):
        d = root / 'posts/project/song'
        (d / 'subs/translation').mkdir(parents=True)
        units = []
        for i, (orig, zh, typ, locked) in enumerate([
                ('Oh-oh', '哦哦', '歌词', False),
                ('I like it (hey)', '我钟情于它（嘿）', '歌词', False),
                ('Yeah', '是的', '讲话', False),
                ('Oh', '人工语义', '歌词', True)]):
            units.append(dict(i=i, start=i * 2000, end=i * 2000 + 1000, orig=orig,
                              v1=zh, v2='原始未定稿', v3='原始诗意', v2_final=zh,
                              v3_final=zh, type=typ, locked=locked))
        result = dict(title='Song Artist', title_zh='人工标题', units=units,
                      notes={'0': '已删除的旧注释'}, final_notes={})
        write_json(d / 'subs/translation/result.json', result)
        write_json(d / 'zh_notes.json', {'Oh-oh': '不能恢复的旧注释'})
        (d / 'post').mkdir()
        write_json(d / 'post/publish.json', {'bvid': 'BVTEST'})
        video = d / 'final.mp4'; video.write_bytes(b'untouched final video')
        return d, result, {'directory': str(d), 'aliases': [], 'ass': {}}

    def test_inventory_deduplicates_aliases_and_excludes_backups(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); d, _, _ = self.fixture(root)
            (root / 'posts/alias').symlink_to(d, target_is_directory=True)
            (root / 'posts/backups').mkdir()
            (root / 'posts/backups/song').symlink_to(d, target_is_directory=True)
            alias = root / 'posts/individual_alias'; alias.mkdir()
            (alias / 'subs').symlink_to(d / 'subs', target_is_directory=True)
            snapshot = root / 'posts/project/song_backup_20260101/subs/translation'
            snapshot.mkdir(parents=True)
            write_json(snapshot / 'result.json', {'units': []})
            with patch('workflow.song.interjection_audit.ROOT', root):
                self.assertEqual([x['directory'] for x in inventory()], [str(d.resolve())])

    def test_repair_uses_canonical_export_preserves_manual_speech_notes_and_media(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); d, original, target = self.fixture(root)
            source = d / 'subs/translation/result.json'
            before = source.read_bytes()
            receipt = (d / 'post/publish.json').read_bytes()
            with patch('workflow.lyrics_library.DB', root / 'archive.sqlite3'):
                row = repair(target, root / 'report')
                self.assertTrue(row['repaired'])
                self.assertEqual((Path(row['backup']) / 'translation/result.json').read_bytes(), before)
                result = read_json(source)
                self.assertEqual(result['title_zh'], '人工标题')
                self.assertEqual(result['final_notes'], {})
                self.assertEqual(result['units'][0]['v2_final'], '')
                self.assertEqual(result['units'][1]['v2_final'], '我钟情于它')
                self.assertEqual(result['units'][2:], original['units'][2:])
                self.assertEqual(result['units'][1]['v2'], '原始未定稿')
                self.assertEqual((d / 'post/publish.json').read_bytes(), receipt)
                self.assertEqual((d / 'final.mp4').read_bytes(), b'untouched final video')
                target['ass'] = {str(p): p for p in (d / 'subs').glob('*.ass')}
                self.assertFalse(analyze(target)['stale_ass'])
                self.assertFalse(analyze(target)['changes'])
                after = source.read_bytes()
                self.assertFalse(repair(target, root / 'second').get('repaired'))
                self.assertEqual(source.read_bytes(), after)

    def test_rollback_restores_result_and_ass_on_export_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); d, _, target = self.fixture(root)
            source = d / 'subs/translation/result.json'; before = source.read_bytes()
            ass = d / 'subs/lyrics.ass'; ass.write_text('existing ass')
            def fail(*args, **kwargs):
                source.write_text('{}'); ass.write_text('broken'); raise RuntimeError('test failure')
            with patch('workflow.song.interjection_audit.build_outputs', side_effect=fail):
                with self.assertRaisesRegex(RuntimeError, 'test failure'):
                    repair(target, root / 'report')
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(ass.read_text(), 'existing ass')

    def test_legacy_ass_is_reported_without_rewrite_and_speech_matches_by_time(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); d, original, target = self.fixture(root)
            units = original['units']
            units.append(dict(copy.deepcopy(units[0]), i=4, start=9000, end=10000, type='讲话'))
            write_json(d / 'subs/translation/result.json', original)
            legacy = d / 'lyrics.ass'; current = d / 'subs/lyrics.ass'
            for path, start in [(legacy, 0), (current, 9000)]:
                captions = pysubs2.SSAFile()
                captions.append(pysubs2.SSAEvent(start=start, end=start+1000, text=r'Oh-oh\N哦哦'))
                captions.save(str(path)); target['ass'][str(path)] = path
            row = analyze(target)
            self.assertEqual(len(row['ass_review']), 1)
            self.assertEqual(row['ass_review'][0]['file'], str(legacy))
            self.assertFalse(row['stale_ass'])
