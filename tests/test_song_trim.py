from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from workflow.live.paths import Concert, read_json, write_json
from workflow.song.reslice import trim_rows, trim_song


class SongTrimTests(unittest.TestCase):
    def test_intersections_are_clipped_and_rebased_without_losing_payload(self):
        rows = [{'start': 1, 'end': 5, 'text': 'before'}, {'start': 9, 'end': 12, 'text': 'left'},
                {'start': 20, 'end': 23, 'text': 'right'}, {'start': 25, 'end': 28, 'text': 'after'}]
        self.assertEqual(trim_rows(rows, 11, 21), [{'start': 0, 'end': 1, 'text': 'left'},
                                                 {'start': 9, 'end': 10, 'text': 'right'}])

    def setup_song(self, root):
        c = Concert('test'); c.dir = root; c.songs = root / 'songs'; c.songs.mkdir()
        source = root / 'source.mp4'; source.write_bytes(b'original')
        item = {'name': 'song', 'kind': 'song', 'idx': 1, 'title': 'Song', 'artist': 'Artist'}
        d = c.song_dir(item); (d / 'subs/translation').mkdir(parents=True)
        write_json(c.info, {'input_kind': 'single', 'source_file': str(source)})
        write_json(c.setlist, {'items': [item]})
        write_json(c.segments, {'items': [{'name': 'song', 'start': 0, 'end': 30}]})
        write_json(c.dir / 'vertical_source.json', {'source': str(source), 'songs': {'song': {
            'source': str(source), 'slice': [0, 30], 'directory': str(root / 'selected')}}})
        write_json(d / 'song.json', {'slice': [0, 30], 'manual': True})
        units = [{'i': 0, 'start': 0, 'end': 1000, 'orig': 'before'},
                 {'i': 1, 'start': 9000, 'end': 12000, 'orig': 'left', 'v2_final': '人工定稿', 'locked': True},
                 {'i': 2, 'start': 20000, 'end': 23000, 'orig': 'right'}]
        write_json(d / 'subs/translation/result.json', {'units': units, 'notes': {'0': '去掉', '1': '保留'}})
        write_json(d / 'subs/lines.json', [{'start_ms': 9000, 'end_ms': 12000, 'text': 'left'}])
        return c, item, d

    def test_trim_preserves_manual_text_notes_backups_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            c, item, d = self.setup_song(Path(temp))
            with patch('workflow.song.song_translation_workflow.build_outputs') as export, \
                    patch('workflow.preview.enable_browser') as preview, patch('workflow.song.watermark.run_song'):
                self.assertTrue(trim_song(c, item, 11, 21))
                self.assertFalse(trim_song(c, item, 11, 21))
            result = read_json(d / 'subs/translation/result.json')
            self.assertEqual(result['units'][0]['v2_final'], '人工定稿')
            self.assertTrue(result['units'][0]['locked'])
            self.assertEqual(result['notes'], {'0': '保留'})
            self.assertEqual([(x['start'], x['end']) for x in result['units']], [(0, 1000), (9000, 10000)])
            self.assertEqual(read_json(c.dir / 'vertical_source.json')['songs']['song']['slice'], [11, 21])
            self.assertTrue(read_json(d / 'song.json')['manual'])
            self.assertEqual(len(list((d / 'reports').glob('before_trim_*/subs/translation/result.json'))), 1)
            export.assert_called_once(); preview.assert_called_once()

    def test_expansion_is_rejected_before_mutating_subtitles(self):
        with tempfile.TemporaryDirectory() as temp:
            c, item, d = self.setup_song(Path(temp))
            before = (d / 'subs/translation/result.json').read_bytes()
            with self.assertRaisesRegex(ValueError, '扩大范围'):
                trim_song(c, item, 0, 40)
            self.assertEqual((d / 'subs/translation/result.json').read_bytes(), before)
