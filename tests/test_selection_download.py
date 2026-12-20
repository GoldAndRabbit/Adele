import argparse
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from workflow import selection_download as worker


class DownloadRetryTests(unittest.TestCase):
    def run_queue(self, outcomes, retries=0, paused=False, resume=False, pause_after_download=False,
                  retry_id=None, other_status=None):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        storage = root / 'external'
        job = storage / 'selection-downloads/_queue'
        job.mkdir(parents=True)
        (root / 'external_storage.json').write_text(json.dumps({'root': str(storage)}))
        item = dict(artist='Artist', artist_id='artist', title='Music Video', video_id='abc',
                    url='https://youtu.be/abc', duration_seconds=180, attempts=0,
                    verification_retries=retries, status='pending')
        state = {'items': [item]}
        if retry_id:
            item.update(status='failed', attempts=3, error='Network timed out')
            state['status'] = 'complete_with_errors' if other_status != 'pending' else 'waiting'
        if other_status:
            state['items'].append(dict(item, video_id='other', status=other_status))
        (job / 'queue.json').write_text(json.dumps(state))
        if paused:
            (job / 'PAUSED').touch()
        outcomes = iter(outcomes)
        def attempt(command, log_path):
            self.assertIn(f'temp:{storage}/selection-downloads/Artist', command)
            code, tail = next(outcomes)
            if code == 0:
                (job / 'abc.path').write_text(str(storage / 'selection-downloads/Artist/video.mkv') + '\n')
                if pause_after_download:
                    (job / 'PAUSED').touch()
            return code, tail
        args = argparse.Namespace(browser='chrome:Default', batch_size=5, gap_min=60, gap_max=120,
                                  batch_pause=600, resume=resume, retry_failed_after_queue=retry_id)
        with patch.object(worker, 'ROOT', root), patch.object(Path, 'is_mount', return_value=True), \
             patch.object(worker.shutil, 'disk_usage', return_value=SimpleNamespace(free=100 * 1024**3)), \
             patch.object(worker, 'cli_args', return_value=[]), \
             patch.object(worker, 'download_attempt', side_effect=attempt) as download, \
             patch.object(worker, 'probe', return_value={'verified': True}), \
             patch.object(worker.time, 'sleep') as sleep:
            worker.run(args)
        return json.loads((job / 'queue.json').read_text()), download.call_count, sleep

    def test_challenge_waits_5_minutes_then_success_continues(self):
        state, calls, sleep = self.run_queue([(1, "Sign in to confirm you're not a bot"), (0, '')])
        self.assertEqual(calls, 2)
        sleep.assert_called_once_with(300)
        self.assertEqual(state['status'], 'completed')
        self.assertEqual(state['items'][0]['status'], 'completed')

    def test_second_challenge_stops_without_calling_it_expired_login(self):
        state, calls, sleep = self.run_queue([(1, 'Sign in to confirm'), (1, 'Sign in to confirm')])
        self.assertEqual(calls, 2)
        sleep.assert_called_once_with(300)
        self.assertEqual(state['status'], 'needs_verification')
        self.assertEqual(state['items'][0]['status'], 'pending')

    def test_retry_budget_survives_restart(self):
        state, calls, sleep = self.run_queue([(1, 'Sign in to confirm')], retries=1)
        self.assertEqual(calls, 1)
        sleep.assert_not_called()
        self.assertEqual(state['status'], 'needs_verification')

    def test_explicit_invalid_cookie_does_not_use_bot_challenge_retry(self):
        state, calls, sleep = self.run_queue([(1, 'cookies are no longer valid')])
        self.assertEqual(calls, 1)
        sleep.assert_not_called()
        self.assertEqual(state['status'], 'needs_login')

    def test_old_log_challenge_does_not_taint_new_attempt(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'video.log'
            path.write_text('Sign in to confirm\n')
            code, tail = worker.download_attempt([sys.executable, '-c', 'print("temporary network failure");exit(1)'], path)
            self.assertEqual(code, 1)
            self.assertNotIn('Sign in to confirm', tail)
            self.assertIn('temporary network failure', tail)

    def test_user_pause_does_not_start_another_download(self):
        state, calls, sleep = self.run_queue([], paused=True)
        self.assertEqual(calls, 0); sleep.assert_not_called()
        self.assertEqual(state['status'], 'paused')
        self.assertEqual(state['items'][0]['status'], 'pending')

    def test_pause_after_current_download_preserves_verified_completion(self):
        state, calls, sleep = self.run_queue([(0, '')], pause_after_download=True)
        self.assertEqual(calls, 1); sleep.assert_not_called()
        self.assertEqual(state['status'], 'paused')
        self.assertEqual(state['items'][0]['status'], 'completed')

    def test_resume_clears_only_requested_download_pause(self):
        state, calls, sleep = self.run_queue([(0, '')], paused=True, resume=True)
        self.assertEqual(calls, 1)
        self.assertEqual(state['status'], 'completed')

    def test_retry_waits_for_all_other_videos_to_finish(self):
        state, calls, _ = self.run_queue([], retry_id='abc', other_status='pending')
        self.assertEqual(calls, 0)
        self.assertEqual([item['status'] for item in state['items']], ['failed', 'pending'])

    def test_retry_after_queue_downloads_only_requested_failed_video(self):
        state, calls, _ = self.run_queue([(0, '')], retry_id='abc', other_status='failed')
        self.assertEqual(calls, 1)
        target, other = state['items']
        self.assertEqual(target['status'], 'completed')
        self.assertEqual(target['attempts'], 4)
        self.assertNotIn('error', target)
        self.assertEqual(other['status'], 'failed')

    def test_single_url_uses_concert_download_queue(self):
        self.assertEqual(worker.extract_youtube_id('https://www.youtube.com/watch?v=TScGoo1ABeQ'), 'TScGoo1ABeQ')
        self.assertEqual(worker.extract_youtube_id('https://youtu.be/TScGoo1ABeQ?t=10'), 'TScGoo1ABeQ')
        with self.assertRaises(ValueError):
            worker.extract_youtube_id('https://example.com/watch?v=TScGoo1ABeQ')

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        storage = root / 'external'
        storage.mkdir()
        (root / 'external_storage.json').write_text(json.dumps({'root': str(storage)}))
        folder = 'Ariana Grande - Eternal Sunshine Tour'
        destination = storage / 'concert-downloads' / folder
        job = destination / '_queue'

        def attempt(command, log_path):
            self.assertIn(f'temp:{destination}', command)
            self.assertNotIn('--match-filters', command)
            self.assertIn('%(title).160B [%(id)s].%(ext)s', command)
            target = destination / 'Show [TScGoo1ABeQ].mkv'
            target.write_bytes(b'video')
            (job / 'TScGoo1ABeQ.path').write_text(str(target) + '\n')
            return 0, ''

        args = argparse.Namespace(
            url='https://www.youtube.com/watch?v=TScGoo1ABeQ',
            concert_folder=folder,
            title='Show',
            artist='Ariana Grande',
            browser='chrome:Default', batch_size=5, gap_min=60, gap_max=120,
            batch_pause=600, resume=False, retry_failed_after_queue=None,
        )
        with patch.object(worker, 'ROOT', root), patch.object(Path, 'is_mount', return_value=True), \
             patch.object(worker.shutil, 'disk_usage', return_value=SimpleNamespace(free=100 * 1024**3)), \
             patch.object(worker, 'cli_args', return_value=[]), \
             patch.object(worker, 'download_attempt', side_effect=attempt) as download, \
             patch.object(worker, 'probe', return_value={'verified': True}):
            worker.run(args)

        state = json.loads((job / 'queue.json').read_text())
        self.assertEqual(download.call_count, 1)
        self.assertEqual(state['source_video_id'], 'TScGoo1ABeQ')
        self.assertEqual(state['status'], 'completed')
        self.assertEqual(state['items'][0]['status'], 'completed')

        mismatch = argparse.Namespace(**vars(args))
        mismatch.url = 'https://www.youtube.com/watch?v=abcdefghijk'
        with patch.object(worker, 'ROOT', root), patch.object(Path, 'is_mount', return_value=True):
            with self.assertRaises(ValueError):
                worker.run(mismatch)

    def test_sync_queue_preserves_existing_and_appends_new_library_songs(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            artist_dir = dest / 'Olivia Dean'
            artist_dir.mkdir(parents=True)
            existing_file = artist_dir / 'Man I Need [oIv_Y2RPQ_A].mkv'
            existing_file.write_bytes(b'mkv')

            state = {
                'status': 'completed',
                'items': [
                    {
                        'artist': 'Olivia Rodrigo',
                        'artist_id': 'OliviaRodrigo',
                        'video_id': 'cii6ruuycQA',
                        'title': 'deja vu',
                        'url': 'https://www.youtube.com/watch?v=cii6ruuycQA',
                        'duration_seconds': 232,
                        'status': 'completed',
                        'attempts': 1,
                    }
                ],
            }
            library = {
                'artists': [
                    {
                        'id': 'OliviaRodrigo',
                        'name': 'Olivia Rodrigo',
                        'videos': [
                            {'video_id': 'cii6ruuycQA', 'title': 'deja vu', 'url': 'https://www.youtube.com/watch?v=cii6ruuycQA', 'duration_seconds': 232, 'is_song': True},
                            {'video_id': 'ngG2XKJ_y1Q', 'title': 'traitor (AMA)', 'url': 'https://www.youtube.com/watch?v=ngG2XKJ_y1Q', 'duration_seconds': 220, 'is_song': True},
                        ],
                    },
                    {
                        'id': 'oliviadean',
                        'name': 'Olivia Dean',
                        'videos': [
                            {'video_id': 'oIv_Y2RPQ_A', 'title': 'Man I Need', 'url': 'https://www.youtube.com/watch?v=oIv_Y2RPQ_A', 'duration_seconds': 202, 'is_song': True},
                            {'video_id': '3sur4BmjQt8', 'title': 'So Easy', 'url': 'https://www.youtube.com/watch?v=3sur4BmjQt8', 'duration_seconds': 197, 'is_song': True},
                        ],
                    },
                ]
            }
            with patch.object(worker, 'probe', return_value={'verified': True}):
                added = worker.sync_queue(state, library, destination=dest, batch_id='2026-12-16')
            self.assertEqual(added, 3)
            self.assertEqual([i['video_id'] for i in state['items']], ['cii6ruuycQA', 'ngG2XKJ_y1Q', 'oIv_Y2RPQ_A', '3sur4BmjQt8'])
            self.assertEqual([i['status'] for i in state['items']], ['completed', 'pending', 'completed', 'pending'])
            self.assertEqual([i.get('selection_batch') for i in state['items']], [None, '2026-12-16', '2026-12-16', '2026-12-16'])

    def test_discovery_priority_preempts_backlog_and_respects_skipped_ids(self):
        state = {
            'items': [
                {
                    'artist': 'Taylor Swift',
                    'artist_id': 'TaylorSwift',
                    'video_id': 'backlog0001',
                    'title': 'Backlog Song',
                    'url': 'https://www.youtube.com/watch?v=backlog0001',
                    'duration_seconds': 210,
                    'status': 'pending',
                    'attempts': 0,
                    'selection_batch': '2026-12-16',
                }
            ]
        }
        discovery = {
            'days': [
                {
                    'date': '2026-12-16 18:00',
                    'items': [
                        {
                            'video_id': 'JlzY6KjIV34',
                            'artist': 'Olivia Rodrigo',
                            'title': 'Skipped Track',
                            'popularity': 3,
                            'duration_seconds': 397,
                        },
                        {
                            'video_id': 'newHit3Star',
                            'artist': 'Adele',
                            'title': 'Adele - New Single (Official Video)',
                            'popularity': 3,
                            'duration_seconds': 245,
                        },
                        {
                            'video_id': 'lowTier1Str',
                            'artist': 'Indie Act',
                            'title': 'Indie Song',
                            'popularity': 1,
                            'duration_seconds': 200,
                        },
                    ],
                },
                {
                    'date': '2026-12-11 11:27',
                    'items': [
                        {
                            'video_id': 'oldBackfill',
                            'artist': 'Adele',
                            'title': 'Old Backfill',
                            'popularity': 3,
                            'duration_seconds': 240,
                        }
                    ],
                },
            ]
        }
        added = worker.sync_discovery_priority(state, discovery)
        self.assertEqual(added, 1)
        new_item = next(i for i in state['items'] if i['video_id'] == 'newHit3Star')
        self.assertEqual(new_item['priority'], 1)
        self.assertEqual(new_item['selection_batch'], '新品 2026-12-16')
        pending = [i for i in state['items'] if i['status'] == 'pending']
        pending.sort(key=lambda r: (0 if r.get('priority') else 1))
        self.assertEqual(pending[0]['video_id'], 'newHit3Star')
