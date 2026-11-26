import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from server import selection_preview as preview


class SelectionPreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.concerts = Path(self.temp.name) / 'concerts'
        self.concerts.mkdir()
        for target in ('server.selection_preview.CONCERTS', 'workflow.live.paths.CONCERTS'):
            patcher = patch(target, self.concerts)
            patcher.start()
            self.addCleanup(patcher.stop)
        preview.workflow_singles_index.cache_clear()
        self.addCleanup(preview.workflow_singles_index.cache_clear)
        self.root = Path(self.temp.name) / 'downloads'
        (self.root / '_queue').mkdir(parents=True)
        self.source = self.root / 'Artist/song.mkv'
        self.source.parent.mkdir()
        self.source.write_bytes(b'original media')
        self.row = dict(video_id='abcdefghijk', title='Song', artist='Artist', status='completed', path=str(self.source))
        self.write_queue()
        self.patch = patch.object(preview, 'storage', return_value=self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        app = FastAPI()
        app.include_router(preview.router)
        self.client = TestClient(app)

    def write_queue(self):
        (self.root / '_queue/queue.json').write_text(json.dumps({'items': [self.row]}))

    def test_listing_and_status_do_not_load_or_prepare_media(self):
        with patch.object(preview, 'Thread') as thread, patch.object(preview, 'build') as build:
            response = self.client.get('/api/selection-downloads')
            self.assertEqual(response.json()['videos']['abcdefghijk']['preview_url'], '/selection-preview.html?id=abcdefghijk')
            self.assertEqual(self.client.get('/api/selection-downloads/abcdefghijk/preview?compatible=true').json()['status'], 'not_started')
            thread.assert_not_called()
            build.assert_not_called()
        self.assertFalse((self.root / '_previews').exists())

    def test_download_inventory_does_not_wait_for_workflow_or_subtitle_files(self):
        with patch.object(preview, 'workflow_singles_index', side_effect=AssertionError('slow workflow inventory')), \
                patch.object(preview, 'preferred_state', side_effect=AssertionError('slow subtitle inventory')), \
                patch.object(preview, 'Thread') as thread:
            response = self.client.get('/api/selection-downloads?details=false')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['details'])
        row = response.json()['videos']['abcdefghijk']
        self.assertEqual(row['status'], 'completed')
        self.assertIsNone(row['in_workflow_single'])
        self.assertEqual(row['refined_subtitles']['status'], 'unknown')
        self.assertIsNone(row['playback'])
        thread.assert_not_called()

    def test_workflow_single_matches_source_id_instead_of_title(self):
        c = self.concerts / 'singles'
        d = c / 'songs/known/post'
        d.mkdir(parents=True)
        (c / 'concert.json').write_text('{}')
        (c / 'setlist.json').write_text(json.dumps({'items': [
            {'kind': 'song', 'idx': 1, 'name': 'known', 'title': 'Different display title'}]}))
        (d / 'known.json').write_text(json.dumps({'source': {'url': 'https://youtu.be/abcdefghijk?t=10'}}))
        with patch.object(preview.subprocess, 'run') as run:
            row = self.client.get('/api/selection-downloads').json()['videos']['abcdefghijk']
            self.assertTrue(row['in_workflow_single'])
            self.assertEqual(row['workflow_single']['href'], '#/singles/known')
            run.assert_not_called()
        self.row['video_id'] = 'ABCDEFGHIJK'
        self.row['title'] = 'Different display title'
        self.write_queue()
        row = self.client.get('/api/selection-downloads').json()['videos']['ABCDEFGHIJK']
        self.assertFalse(row['in_workflow_single'])
        self.assertIsNone(row['workflow_single'])
        self.row['status'] = 'pending'
        self.write_queue()
        self.assertIsNone(self.client.get('/api/selection-downloads').json()['videos']['ABCDEFGHIJK']['in_workflow_single'])

    def test_source_id_parsing(self):
        for url in ('https://www.youtube.com/watch?v=abcdefghijk&list=test',
                    'https://youtu.be/abcdefghijk?t=10', 'https://www.youtube.com/shorts/abcdefghijk'):
            self.assertEqual(preview.youtube_video_id(url), 'abcdefghijk')
        self.assertIsNone(preview.youtube_video_id('https://example.com/watch?v=abcdefghijk'))

    def test_original_playback_never_builds_a_preview_and_supports_ranges(self):
        with patch.object(preview, 'Thread') as thread, patch.object(preview, 'build') as build:
            for method in (self.client.get, self.client.post):
                row = method('/api/selection-downloads/abcdefghijk/preview').json()
                self.assertEqual(row['status'], 'ready')
                self.assertEqual(row['mode'], 'original')
                self.assertEqual(row['media_url'], '/api/selection-downloads/abcdefghijk/original')
            response = self.client.get(row['media_url'], headers={'Range': 'bytes=0-7'})
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.content, b'original')
            thread.assert_not_called()
            build.assert_not_called()
        self.assertFalse((self.root / '_previews').exists())

    def test_listing_reports_original_specs_without_probing_video(self):
        self.row['media'] = {'streams': [{'codec_type': 'audio'},
            {'codec_type': 'video', 'width': 3840, 'height': 2160, 'r_frame_rate': '60000/1001'}]}
        self.write_queue()
        with patch.object(preview.subprocess, 'run') as run:
            row = self.client.get('/api/selection-downloads').json()['videos']['abcdefghijk']
            self.assertEqual(row['fps'], 59.94)
            self.assertEqual(row['resolution'], '2160p（4K）')
            run.assert_not_called()
        self.assertEqual(preview.source_specs({}), {'fps': None, 'resolution': None})
        self.assertEqual(preview.source_specs({'media': {'streams': [
            {'codec_type': 'video', 'width': 1280, 'height': 720,
             'avg_frame_rate': '0/0', 'r_frame_rate': '25/1'}]}}),
            {'fps': 25.0, 'resolution': '720p'})

    def test_click_starts_one_job_and_ready_media_supports_byte_ranges(self):
        target = preview.target_for(self.source, self.row['video_id'])
        with patch.object(preview, 'Thread') as thread:
            for _ in range(2):
                self.assertEqual(self.client.post('/api/selection-downloads/abcdefghijk/preview?compatible=true').json()['status'], 'building')
            self.assertEqual(thread.call_count, 1)
        target.parent.mkdir()
        target.write_bytes(b'0123456789')
        response = self.client.get('/api/selection-downloads/abcdefghijk/media', headers={'Range':'bytes=2-5'})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, b'2345')
        self.assertEqual(self.client.get('/api/selection-downloads/abcdefghijk/preview').json()['status'], 'ready')

    def test_pending_missing_and_escaped_media_are_not_served(self):
        self.row['status'] = 'pending'
        self.write_queue()
        self.assertEqual(self.client.post('/api/selection-downloads/abcdefghijk/preview').status_code, 404)
        outside = Path(self.temp.name) / 'private.mkv'
        outside.write_bytes(b'private')
        self.row.update(status='completed', path=str(outside))
        self.write_queue()
        self.assertEqual(self.client.get('/api/selection-downloads/abcdefghijk/preview').status_code, 404)
        self.assertEqual(self.client.get('/api/selection-downloads/not-valid/preview').status_code, 404)
        self.assertEqual(self.client.get('/api/selection-downloads/abcdefghijk/original').status_code, 404)

    def test_refined_preview_is_reused_in_listing_modal_and_compatible_playback(self):
        c = self.concerts / 'singles'; d = c / 'songs/known'
        (d / 'subs').mkdir(parents=True)
        (d / 'vertical').mkdir()
        (c / 'concert.json').write_text('{}')
        (c / 'setlist.json').write_text(json.dumps({'items': [
            {'kind': 'song', 'idx': 1, 'name': 'known', 'title': 'Other title', 'youtube_id': 'abcdefghijk'}]}))
        (d / 'subs/lyrics_literal.ass').write_text('bilingual refined captions')
        (d / 'vertical/original-selected.mp4').write_bytes(b'preview media')
        with patch.object(preview, 'Thread') as thread, patch.object(preview.subprocess, 'run') as run:
            row = self.client.get('/api/selection-downloads').json()['videos']['abcdefghijk']
            self.assertEqual(row['refined_subtitles']['status'], 'completed')
            self.assertEqual(row['playback']['mode'], 'refined')
            for method in (self.client.get, self.client.post):
                self.assertEqual(method('/api/selection-downloads/abcdefghijk/preview?compatible=true').json()['mode'], 'refined')
            self.assertEqual(self.client.get(row['playback']['media_url'], headers={'Range': 'bytes=0-6'}).content, b'preview')
            self.assertEqual(self.client.get(row['playback']['ass_url']).text, 'bilingual refined captions')
            thread.assert_not_called(); run.assert_not_called()

    def test_caption_only_or_old_initial_translation_is_not_completed(self):
        c = self.concerts / 'singles'; d = c / 'songs/known'
        (d / 'subs').mkdir(parents=True)
        (c / 'concert.json').write_text('{}')
        (c / 'setlist.json').write_text(json.dumps({'items': [
            {'kind': 'song', 'idx': 1, 'name': 'known', 'title': 'Song', 'youtube_id': 'abcdefghijk'}]}))
        (d / 'subs/lyrics.ass').write_text('old initial translation')
        (d / 'preview.mp4').write_bytes(b'preview')
        self.assertEqual(self.client.get('/api/selection-downloads').json()['videos']['abcdefghijk']['refined_subtitles']['status'], 'not_started')

    def test_selection_only_subtitles_do_not_claim_full_workflow_membership(self):
        c = self.concerts / 'selection_singles'; d = c / 'songs/known'
        (d / 'subs').mkdir(parents=True)
        (c / 'concert.json').write_text(json.dumps({'input_kind': 'single', 'selection_only': True}))
        (c / 'setlist.json').write_text(json.dumps({'items': [
            {'kind': 'song', 'idx': 1, 'name': 'known', 'title': 'Song', 'youtube_id': 'abcdefghijk'}]}))
        (d / 'subs/lyrics_literal.ass').write_text('refined')
        (d / 'preview.mp4').write_bytes(b'preview')
        (d / 'song.json').write_text(json.dumps({'slice': [10, 100], 'preview': [0, 110]}))
        row = self.client.get('/api/selection-downloads').json()['videos']['abcdefghijk']
        self.assertFalse(row['in_workflow_single'])
        self.assertEqual(row['refined_subtitles']['status'], 'completed')
        self.assertEqual(row['playback']['subtitle_offset'], 10)
        (d / 'subs/lyrics_literal.ass').write_text('final')
        (d / 'preview.mp4').unlink()
        self.assertEqual(self.client.get('/api/selection-downloads').json()['videos']['abcdefghijk']['refined_subtitles']['status'], 'not_started')

    def test_status_listing_reads_selection_setlist_once_not_once_per_song(self):
        from workflow.live.paths import Concert, read_json
        c = self.concerts / 'selection_singles'
        c.mkdir()
        (c / 'concert.json').write_text(json.dumps({'input_kind': 'single', 'selection_only': True}))
        ids = ['abcdefghijk', 'ABCDEFGHIJL', '0123456789_']
        items = []
        for idx, identity in enumerate(ids, 1):
            name = 'youtube_' + identity
            items.append({'kind': 'song', 'idx': idx, 'name': name, 'title': 'Song',
                          'youtube_id': identity, 'source_url': 'https://youtu.be/' + identity})
            directory = c / 'songs' / name
            (directory / 'subs').mkdir(parents=True)
            (directory / 'subs/lyrics_literal.ass').write_text('refined')
            (directory / 'preview.mp4').write_bytes(b'preview')
        (c / 'setlist.json').write_text(json.dumps({'items': items}))
        (self.root / '_queue/queue.json').write_text(json.dumps({'items': [
            {**self.row, 'video_id': identity} for identity in ids]}))
        with patch.object(Concert, 'item', side_effect=AssertionError('per-song setlist reread')), \
                patch('workflow.live.paths.read_json', wraps=read_json) as reads:
            data = self.client.get('/api/selection-downloads').json()['videos']
        self.assertTrue(all(data[identity]['refined_subtitles']['status'] == 'completed' for identity in ids))
        self.assertEqual(sum(Path(call.args[0]) == c / 'setlist.json' for call in reads.call_args_list), 1)
