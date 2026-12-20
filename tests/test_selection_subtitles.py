import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from workflow import selection_subtitles as selection
from workflow.live.paths import Concert, read_json, write_json
from workflow.youtube_identity import singles_index


class SelectionSubtitleAudioTests(unittest.TestCase):
    def test_empty_vocals_retry_on_the_original_mix(self):
        from workflow.song import run

        vocals, mix = object(), object()
        original = Mock(return_value=mix)
        heard = [[{"w": "hello", "s": 1.0, "e": 1.4}]]
        with patch.object(run.L, 'listen', side_effect=[([[], []], [], []), (heard, [], [])]) as listen:
            signal, reads, _, _, track = run.listen_performance(vocals, 16000, None, None, None, None, original)
        self.assertIs(signal, mix)
        self.assertEqual((reads, track), (heard, 'source_mix'))
        self.assertEqual(listen.call_args.args[0], mix)
        self.assertEqual(listen.call_args.kwargs, {'n': 2})

    def test_successful_vocals_do_not_load_the_mix(self):
        from workflow.song import run

        vocals = object()
        original = Mock()
        heard = [[{"w": "hello", "s": 1.0, "e": 1.4}]]
        with patch.object(run.L, 'listen', return_value=(heard, [], [])):
            signal, reads, _, _, track = run.listen_performance(vocals, 16000, None, None, None, None, original)
        original.assert_not_called()
        self.assertIs(signal, vocals)
        self.assertEqual((reads, track), (heard, 'vocals'))

    def test_speech_can_be_loaded_when_the_lyrics_track_is_empty(self):
        from workflow.song.song_translation_workflow import load_units

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / 'lyrics.srt').touch()
            (path / 'speech.srt').write_text('1\n00:00:01,000 --> 00:00:02,000\nHello there\n')
            self.assertEqual([(row['orig'], row['type']) for row in load_units(path)], [('Hello there', '讲话')])


class SelectionSubtitleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ('concerts', 'posts', 'downloads/_queue'):
            (self.root / name).mkdir(parents=True)
        for name in ('CONCERTS', 'POSTS'):
            p = patch('workflow.live.paths.' + name, self.root / name.lower())
            p.start(); self.addCleanup(p.stop)
        self.downloads = self.root / 'downloads'
        self.batch = self.root / 'batch'

    def row(self, identity='abcdefghijk', title='Artist - Song (Official Video)'):
        source = self.downloads / (identity + '.mkv')
        source.write_bytes(b'original')
        return {'video_id': identity, 'title': title, 'artist': 'Artist',
                'url': 'https://youtu.be/' + identity, 'status': 'completed',
                'path': str(source), 'media': {'format': {'duration': '201.25'}}}

    def existing(self, name='existing', identity='abcdefghijk', refined=False):
        c = Concert('singles')
        c.dir.mkdir(exist_ok=True)
        item = {'idx': 1, 'kind': 'song', 'name': name, 'title': 'Different title',
                'artist': 'Artist', 'parts': ['Different title'], 'notes': '',
                'source_url': 'https://youtu.be/' + identity}
        write_json(c.info, {})
        write_json(c.setlist, {'items': [item]})
        d = c.make_song_dir(item)
        if refined:
            (d / 'subs').mkdir()
            (d / 'subs/lyrics_literal.ass').write_text('refined')
        return c, item

    def prepare(self, rows):
        write_json(self.downloads / '_queue/queue.json', {'items': rows})
        return selection.prepare_batch(batch=self.batch, root=self.downloads)

    def test_same_id_reuses_workflow_single_without_changing_manual_data(self):
        c, item = self.existing(refined=True)
        d = c.song_dir(item)
        write_json(d / 'song.json', {'slice': [8, 200], 'manual': True})
        _, counts = self.prepare([self.row()])
        self.assertEqual(counts['existing_singles'], 1)
        config = read_json(self.batch / 'queue.json')
        self.assertEqual(config['projects'], [{'concert': 'singles', 'songs': ['existing']}])
        self.assertEqual(read_json(d / 'song.json'), {'slice': [8, 200], 'manual': True})
        self.assertEqual(Concert('selection_singles').song_items(), [])

    def test_distinct_ids_with_same_title_register_separately_and_resume_once(self):
        self.existing()
        rows = [self.row('ABCDEFGHIJK'), self.row('ABCDEFGHIJL'), self.row('ABCDEFGHIJK')]
        self.prepare(rows)
        self.prepare(rows)
        items = Concert('selection_singles').song_items()
        self.assertEqual(len(items), 2)
        self.assertEqual({x['title'] for x in items}, {'Song'})
        self.assertEqual(len(read_json(self.batch / 'selection.json')['videos']), 2)
        self.assertIn('ABCDEFGHIJK', singles_index())
        self.assertNotIn('ABCDEFGHIJK', singles_index(include_selection=False))
        for item in items:
            self.assertEqual(read_json(Concert('selection_singles').song_dir(item) / 'song.json')['slice'], [0, 201.25])

    def test_pending_missing_unverified_sources_do_not_become_jobs(self):
        pending = {**self.row(), 'status': 'pending'}
        missing = self.row('ABCDEFGHIJK'); Path(missing['path']).unlink()
        unverified = {**self.row('ABCDEFGHIJL'), 'media': {}}
        _, counts = self.prepare([pending, missing, unverified])
        self.assertEqual(counts, {'downloaded': 0, 'existing_singles': 0, 'unavailable': 2})
        self.assertEqual(read_json(self.batch / 'queue.json')['projects'], [])

    def test_dry_run_does_not_register_or_write_a_batch(self):
        write_json(self.downloads / '_queue/queue.json', {'items': [self.row()]})
        _, counts = selection.prepare_batch(batch=self.batch, root=self.downloads, persist=False)
        self.assertEqual(counts['downloaded'], 1)
        self.assertFalse(self.batch.exists())
        self.assertFalse(Concert('selection_singles').dir.exists())

    def test_newly_completed_downloads_are_added_once_between_songs(self):
        first = self.row()
        self.prepare([first])
        second = self.row('ABCDEFGHIJL')
        write_json(self.downloads / '_queue/queue.json', {'items': [first, second]})
        with patch.object(selection, 'download_root', return_value=self.downloads):
            selection.refresh_downloads(self.batch)
            with patch.object(selection, 'prepare_batch') as register:
                selection.refresh_downloads(self.batch)
                register.assert_not_called()
        self.assertEqual(len(read_json(self.batch / 'selection.json')['videos']), 2)

    def test_index_prefers_existing_refined_copy_even_if_hidden(self):
        self.existing()
        c = Concert('second_single'); c.dir.mkdir()
        write_json(c.info, {'input_kind': 'single'})
        item = {'idx': 1, 'kind': 'song', 'name': 'refined', 'title': 'Song',
                'review_hidden': True, 'source_url': 'https://youtu.be/abcdefghijk'}
        write_json(c.setlist, {'items': [item]})
        d = c.make_song_dir(item); (d / 'subs').mkdir()
        (d / 'subs/lyrics_poetic.ass').write_text('final')
        self.assertEqual(singles_index()['abcdefghijk']['concert'], 'second_single')

    def test_existing_refined_subtitles_never_start_acquisition_or_models(self):
        from workflow.live import stages
        c, item = self.existing(refined=True)
        with patch('workflow.preparation.prepare_audio') as audio, patch('workflow.song.run.run_song') as run, \
                patch('workflow.live.lyrics.stage_lyrics') as fetch, patch.object(stages, 'ensure_selection') as source:
            result = stages.subtitles(c, item, {'reuse_existing_subtitles': True}, 'local')
        self.assertEqual(result['status'], 'reused')
        for mock in (audio, run, fetch, source):
            mock.assert_not_called()

    def test_existing_subtitle_preview_never_reencodes_or_requires_cover_copy(self):
        from workflow.live import stages
        c, item = self.existing(refined=True)
        (c.song_dir(item) / 'preview.mp4').write_bytes(b'prepared preview')
        with patch('workflow.preview.enable_browser') as browser, patch.object(stages, 'ensure_selection') as source:
            self.assertEqual(stages.preview(c, item, {'reuse_existing_subtitles': True}, 'local')['status'], 'reused')
        browser.assert_not_called(); source.assert_not_called()

    def test_missing_lyrics_use_standard_acquisition_before_audio(self):
        from workflow.live import stages
        c, item = self.existing()
        d = c.song_dir(item)
        def fetch(*args):
            (d / 'lyrics.txt').write_text('Actual lyrics')
        with patch('workflow.live.lyrics.stage_lyrics', side_effect=fetch) as acquire, \
                patch('workflow.preparation.prepare_audio') as audio, patch('workflow.song.run.run_song') as run, \
                patch.object(stages, 'ensure_selection', return_value={'source': 'source', 'slice': [0, 200]}):
            stages.subtitles(c, item, {}, 'local')
        self.assertEqual(acquire.call_args.args[1].songs, ['existing'])
        audio.assert_called_once(); run.assert_called_once_with('singles', 'existing')

    def test_guest_credits_match_the_featured_version_not_the_solo_lyrics(self):
        from workflow.get_ytb_lyrics_from_link import search_song
        http = Mock()
        solo = {'id': 1, 'title': 'Bad Blood', 'primary_artist': {'name': 'Taylor Swift'},
                'artist_names': 'Taylor Swift', 'url': 'https://genius.com/solo'}
        remix = {**solo, 'id': 2, 'title': 'Bad Blood (Remix)',
                 'featured_artists': [{'name': 'Kendrick Lamar'}], 'url': 'https://genius.com/remix'}
        http.get.return_value.json.return_value = {'response': {'hits': [{'result': solo}, {'result': remix}]}}
        self.assertEqual(search_song(http, 'Bad Blood ft. Kendrick Lamar', 'Taylor Swift')['id'], 2)
        http.get.return_value.json.return_value = {'response': {'hits': [{'result': solo}]}}
        with self.assertRaisesRegex(ValueError, '没有可靠'):
            search_song(http, 'Bad Blood ft. Kendrick Lamar', 'Taylor Swift')

    def test_vevo_lift_stripped_label_falls_back_after_exact_search(self):
        from workflow.live.lyrics import candidates, search
        title = 'Royals - Stripped (VEVO LIFT)'
        self.assertEqual(list(candidates(title)),
                         [title, 'Royals - Stripped', 'Royals'])
        self.assertEqual(list(candidates('Song - Stripped')), ['Song - Stripped'])
        expected = {'title': 'Royals', 'url': 'https://genius.com/Lorde-royals-lyrics'}
        with patch('workflow.get_ytb_lyrics_from_link.search_song',
                   side_effect=[ValueError('no match'), ValueError('no match'), expected]) as lookup:
            self.assertEqual(search(Mock(), title, 'Lorde'), expected)
        self.assertEqual([call.args[1] for call in lookup.call_args_list],
                         [title, 'Royals - Stripped', 'Royals'])

    def test_event_suffix_can_use_base_reference_without_stripping_remixes(self):
        from workflow.live.lyrics import candidates
        title = 'When We Were Young - Live at The BRIT Awards 2016'
        self.assertEqual(list(candidates(title)), [title, 'When We Were Young'])
        self.assertEqual(list(candidates('Song - Live Remix')), ['Song - Live Remix'])

    def test_video_suffix_is_removed_before_querying_reference(self):
        from workflow.live.lyrics import candidates
        self.assertEqual(list(candidates("Kill This Love' M/V")), ["Kill This Love"])
        self.assertEqual(list(candidates("Don't Know What To Do' DANCE PRACTICE VIDEO (MOVING VER.)")),
                         ["Don't Know What To Do"])
        self.assertEqual(list(candidates("‘뚜두뚜두 (DDU-DU DDU-DU)’ M/V")),
                         ["뚜두뚜두 (DDU-DU DDU-DU)", "DDU-DU DDU-DU", "뚜두뚜두"])

    def test_channel_artist_can_be_an_official_duet_credit(self):
        from workflow.get_ytb_lyrics_from_link import search_song
        http = Mock()
        duet = {'id': 1, 'title': "I Don't Wanna Live Forever", 'primary_artist': {'name': 'ZAYN'},
                'artist_names': 'ZAYN & Taylor Swift', 'featured_artists': [{'name': 'Taylor Swift'}],
                'url': 'https://genius.com/duet'}
        http.get.return_value.json.return_value = {'response': {'hits': [{'result': duet}]}}
        self.assertEqual(search_song(http, "I Don't Wanna Live Forever", 'Taylor Swift')['id'], 1)
        with self.assertRaisesRegex(ValueError, '没有可靠'):
            search_song(http, "I Don't Wanna Live Forever", 'Shakira')

    def test_original_singer_beats_cover_listing_that_singer_as_a_feature(self):
        from workflow.get_ytb_lyrics_from_link import search_song
        http = Mock()
        original = {'id': 51012, 'title': 'Just Dance', 'primary_artist': {'name': 'Lady Gaga'},
                    'artist_names': "Lady Gaga (Ft. Colby O'Donis)",
                    'featured_artists': [{'name': "Colby O'Donis"}],
                    'url': 'https://genius.com/Lady-gaga-just-dance-lyrics'}
        cover = {**original, 'id': 6337630, 'primary_artist': {'name': 'John Patiño'},
                 'artist_names': "John Patiño (Ft. Colby O'Donis & Lady Gaga)",
                 'featured_artists': [{'name': "Colby O'Donis"}, {'name': 'Lady Gaga'}],
                 'url': 'https://genius.com/John-patino-just-dance-lyrics'}
        http.get.return_value.json.return_value = {'response': {'hits': [{'result': cover}, {'result': original}]}}
        self.assertEqual(search_song(http, "Just Dance ft. Colby O'Donis", 'Lady Gaga')['id'], 51012)
        other = {**original, 'id': 99, 'url': 'https://genius.com/ambiguous-version'}
        http.get.return_value.json.return_value = {'response': {'hits': [{'result': other}, {'result': original}]}}
        with self.assertRaisesRegex(ValueError, '多个相近版本'):
            search_song(http, "Just Dance ft. Colby O'Donis", 'Lady Gaga')

    def test_subtitle_runtime_configuration_has_an_explicit_allowlist(self):
        import os
        from workflow.preparation import install_runtime_environment, runtime_environment
        with patch.dict(os.environ, {'ALIYUN_BAILIAN_API_KEY': 'test-placeholder', 'UNRELATED_SECRET': 'not-forwarded'}, clear=True), \
                patch('llm.load_env'):
            self.assertEqual(runtime_environment(), {'ALIYUN_BAILIAN_API_KEY': 'test-placeholder'})
            with self.assertRaisesRegex(ValueError, '未允许'):
                install_runtime_environment({'UNRELATED_SECRET': 'not-allowed'})

    def test_reboot_wait_keeps_one_song_until_remote_reconnects(self):
        import subprocess
        from workflow.live.pipeline import worker
        task = self.root / 'batch/jobs/song/task.json'
        task.parent.mkdir(parents=True)
        write_json(task, {'concert': 'test', 'song': 'song', 'stages': ['subtitles'], 'options': {}})
        c = Mock(slug='test'); c.item.return_value = {'name': 'song'}
        c.song_dir.return_value = self.root / 'song'
        with patch('workflow.live.pipeline.Concert', return_value=c), \
                patch('workflow.live.pipeline.perform', return_value={}) as perform, \
                patch('workflow.delivery.Remote') as remote, patch('workflow.live.pipeline.time.sleep') as sleep:
            remote.return_value.command.side_effect = [subprocess.CalledProcessError(255, ['ssh']), None]
            result = worker(task, 'worker@host')
        self.assertEqual(result['status'], 'ready')
        self.assertEqual(remote.return_value.command.call_count, 2)
        sleep.assert_called_once_with(30)
        perform.assert_called_once()

    def test_pausing_while_remote_is_offline_exits_without_performing_song(self):
        import subprocess
        from workflow.live.pipeline import worker
        task = self.root / 'batch/jobs/song/task.json'
        task.parent.mkdir(parents=True)
        write_json(task, {'concert': 'test', 'song': 'song', 'stages': ['subtitles'], 'options': {}})
        (self.root / 'batch/PAUSED').touch()
        c = Mock(slug='test'); c.item.return_value = {'name': 'song'}
        c.song_dir.return_value = self.root / 'song'
        with patch('workflow.live.pipeline.Concert', return_value=c), \
                patch('workflow.live.pipeline.perform') as perform, \
                patch('workflow.delivery.Remote') as remote, patch('workflow.live.pipeline.time.sleep') as sleep:
            remote.return_value.command.side_effect = subprocess.CalledProcessError(255, ['ssh'])
            result = worker(task, 'worker@host')
        self.assertEqual(result['status'], 'paused')
        perform.assert_not_called(); sleep.assert_not_called()

    def test_remote_non_transport_error_is_not_retried_as_a_reboot(self):
        import subprocess
        from workflow.live.pipeline import worker
        task = self.root / 'batch/jobs/song/task.json'
        task.parent.mkdir(parents=True)
        write_json(task, {'concert': 'test', 'song': 'song', 'stages': ['subtitles'], 'options': {}})
        c = Mock(slug='test'); c.item.return_value = {'name': 'song'}
        c.song_dir.return_value = self.root / 'song'
        with patch('workflow.live.pipeline.Concert', return_value=c), \
                patch('workflow.live.pipeline.perform') as perform, \
                patch('workflow.delivery.Remote') as remote, patch('workflow.live.pipeline.time.sleep') as sleep:
            remote.return_value.command.side_effect = subprocess.CalledProcessError(1, ['ssh'])
            with self.assertRaises(subprocess.CalledProcessError):
                worker(task, 'worker@host')
        perform.assert_not_called(); sleep.assert_not_called()


class InterjectionLineTests(unittest.TestCase):
    def test_interjection_line_shows_heard_run(self):
        from workflow.song.run import interjection_heard
        self.assertEqual(interjection_heard("Oh", "Oh-oh-oh-oh-oh-oh-oh-oh-oh-oh-oh-oh"), "Oh-oh-oh-oh-oh-oh")
        self.assertIsNone(interjection_heard("Oh", "Oh caught"))
        self.assertIsNone(interjection_heard("Oh", "Oh"))
        self.assertIsNone(interjection_heard("Caught in a bad romance", "oh oh oh oh"))
