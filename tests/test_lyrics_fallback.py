from pathlib import Path
from argparse import Namespace
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from workflow.live.lyrics import fetch_part
from workflow.lyrics_fallback import reference


TEXT = '\n'.join(['Synthetic reference words for a test only without any real song lyrics'] * 3)


def response(row=None, status=200):
    result = Mock(status_code=status)
    result.json.return_value = row
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError('test service blocked', response=result)
    return result


def track(**kwargs):
    return {'id': 123, 'artistName': 'Artist', 'trackName': 'Song', 'duration': 200,
            'plainLyrics': TEXT, 'instrumental': False, **kwargs}


class LyricFallbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for target, value in [('workflow.lyrics_library.DB', self.root / 'archive.sqlite3'),
                              ('workflow.runtime.CACHE', self.root / 'cache')]:
            p = patch(target, value); p.start(); self.addCleanup(p.stop)
        p = patch('workflow.lyrics_fallback.time.sleep'); p.start(); self.addCleanup(p.stop)

    def test_blocked_genius_uses_validated_fallback_then_shared_cache(self):
        session = Mock()
        session.get.side_effect = [response(status=403), response(track())]
        result = fetch_part(session, 'Song', 'Artist')
        self.assertEqual(result[0], 'https://lrclib.net/api/get/123')
        self.assertEqual(result[3]['provider'], 'lrclib')
        self.assertTrue((self.root / 'cache/lyrics-providers/genius.json').exists())
        session.reset_mock()
        self.assertEqual(fetch_part(session, 'Song', 'Artist'), result)
        session.get.assert_not_called()
        session.get.side_effect = [response(track(trackName='Next'))]
        self.assertEqual(fetch_part(session, 'Next', 'Artist')[3]['provider'], 'lrclib')
        session.get.assert_called_once()
        self.assertTrue(session.get.call_args.args[0].endswith('/get'))

    def test_explicit_genius_source_is_never_silently_replaced(self):
        session = Mock(); session.get.return_value = response(status=403)
        with self.assertRaises(requests.HTTPError):
            fetch_part(session, 'Song', 'Artist', 'https://genius.com/Artist-song-lyrics')
        session.get.assert_called_once()

    def test_wrong_artist_title_instrumental_or_empty_text_is_rejected(self):
        for changes in [{'artistName': 'Cover Artist'}, {'trackName': 'Different Song'},
                        {'instrumental': True}, {'plainLyrics': ''}]:
            with self.subTest(changes=changes):
                session = Mock(); session.get.return_value = response(track(**changes))
                with self.assertRaisesRegex(ValueError, '严格匹配'):
                    reference(session, 'Song', 'Artist')

    def test_guest_credits_must_match_both_directions(self):
        session = Mock(); session.get.return_value = response(track())
        with self.assertRaisesRegex(ValueError, '严格匹配'):
            reference(session, 'Song ft. Guest', 'Artist')
        session.get.return_value = response(track(artistName='Artist; Guest'))
        self.assertEqual(reference(session, 'Song ft. Guest', 'Artist')[3]['provider'], 'lrclib')
        with self.assertRaisesRegex(ValueError, '严格匹配'):
            reference(session, 'Song', 'Artist')

    def test_synced_reference_loses_its_timing_before_actual_audio_alignment(self):
        session = Mock(); session.get.return_value = response(track(plainLyrics=None,
            syncedLyrics='\n'.join('[00:01.50]' + line for line in TEXT.splitlines())))
        result = reference(session, 'Song', 'Artist')
        self.assertEqual(result[1], TEXT + '\n')
        self.assertNotIn('[00:', result[2])

    def test_not_found_performance_can_use_base_reference(self):
        session = Mock(); session.get.side_effect = [response(status=404), response([]), response(track())]
        self.assertEqual(reference(session, 'Song - Live at Festival', 'Artist')[3]['title'], 'Song')

    def test_featured_version_is_searched_if_direct_lookup_returns_solo(self):
        session = Mock(); session.get.side_effect = [response(track()),
            response([track(), track(artistName='Artist; Guest', id=124)])]
        result = reference(session, 'Song ft. Guest', 'Artist')
        self.assertEqual(result[0], 'https://lrclib.net/api/get/124')
        self.assertTrue(session.get.call_args.args[0].endswith('/search'))

    def test_service_errors_are_kept_when_both_sources_fail(self):
        session = Mock(); session.get.side_effect = [response(status=403), response(status=503)]
        with self.assertRaisesRegex(ValueError, 'Genius:.*LRCLIB:'):
            fetch_part(session, 'Song', 'Artist')

    def test_selection_priority_keeps_failed_jobs_before_untouched_jobs(self):
        from workflow.live import pipeline
        from workflow.live.paths import write_json
        d = self.root / 'batch'; d.mkdir()
        write_json(d / 'workflow_status.json', {'show/failed': {'status': 'failed'}})
        concert = Mock(); concert.song_items.return_value = [{'name': x} for x in ['new', 'failed', 'newer']]
        with patch.object(pipeline, 'Concert', return_value=concert):
            jobs, _ = pipeline.batch_tasks({'projects': [{'concert': 'show'}]}, d,
                                            ['subtitles'], {'retry_failed_first': True})
        self.assertEqual([x['song'] for x in jobs], ['failed', 'new', 'newer'])

    def test_formal_stage_records_fallback_source_without_claiming_genius(self):
        from workflow.live.lyrics import stage_lyrics
        from workflow.live.paths import read_json, write_json
        directory = self.root / 'song'; directory.mkdir()
        write_json(directory / 'song.json', {'manual': True, 'slice': [1, 200]})
        item = {'idx': 1, 'name': 'song', 'title': 'Song', 'artist': 'Artist', 'parts': ['Song'], 'notes': ''}
        concert = Mock(); concert.song_items.return_value = [item]; concert.make_song_dir.return_value = directory
        facts = {'provider': 'lrclib', 'title': 'Song', 'artists': 'Artist', 'url': 'https://lrclib.net/api/get/123'}
        with patch.dict(sys.modules, {'llm': Mock()}), patch('workflow.live.lyrics.fetch_part',
                return_value=(facts['url'], TEXT, TEXT, facts)):
            stage_lyrics(concert, Namespace(songs=['song'], force=False))
        info = read_json(directory / 'song.json')
        self.assertTrue(info['manual']); self.assertEqual(info['slice'], [1, 200])
        self.assertEqual(info['genius_urls'], [])
        self.assertEqual(info['reference_sources'], [{'provider': 'lrclib', 'url': facts['url']}])
        self.assertEqual(info['reference_facts'], [facts])

    def test_repeated_reference_failures_pause_dispatch_before_next_song(self):
        from workflow.live import pipeline
        from workflow.live.paths import read_json, write_json
        from workflow.runtime import HostPool
        from types import SimpleNamespace
        batch = self.root / 'batch'; batch.mkdir()
        write_json(batch / 'queue.json', {'projects': []})
        jobs = [{'concert': 'show', 'song': str(number), 'stages': ['subtitles'], 'options': {}}
                for number in range(8)]
        calls = []
        def fail_worker(args, **kwargs):
            task_path = Path(args[5])
            calls.append(read_json(task_path)['song'])
            write_json(task_path.parent / 'result.json',
                       {'status': 'failed', 'error': '未获取到参考歌词：Genius 403; LRCLIB 503'})
            return SimpleNamespace(returncode=1)
        with patch.object(pipeline, 'execution_resources', return_value=(self.root / 'dispatch.lock', self.root / 'slots')), patch.object(
                pipeline, 'batch_tasks', return_value=(jobs, {})), patch.object(
                pipeline, 'existing_workers', return_value={}), patch.object(
                pipeline.subprocess, 'run', side_effect=fail_worker):
            result = pipeline.run_batch(batch, ['subtitles'], {})
        self.assertEqual(calls, ['0', '1', '2'])
        self.assertEqual(result['status'], 'paused')
        self.assertEqual(len(read_json(batch / 'PAUSED')['jobs']), 3)
