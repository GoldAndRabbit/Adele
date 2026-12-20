import unittest

from post_bili.edit_cover import complete_body


class CompleteCoverCopyTests(unittest.TestCase):
    def test_cover_edit_uses_full_recorded_copy_instead_of_250_character_preview(self):
        body = '歌曲介绍。' * 300
        self.assertEqual(complete_body(body[:250], [body, None]), body)

    def test_pending_editor_copy_is_preserved_when_public_copy_is_older(self):
        current = '当前已保存的完整介绍。' * 180
        older = '原先公开的介绍。' * 180
        self.assertEqual(complete_body(current, [older, current]), current)

    def test_shared_preview_cannot_choose_between_two_unverified_versions(self):
        prefix = '前' * 250
        with self.assertRaises(ValueError):
            complete_body(prefix, [prefix + '版本甲', prefix + '版本乙'])

    def test_unknown_editor_copy_is_not_overwritten_with_local_text(self):
        with self.assertRaises(ValueError):
            complete_body('线上已有其他修改。' * 100, ['本地原稿。' * 300])


class CoverQueueTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from workflow.live.paths import write_json
        self.dir = Path(tempfile.mkdtemp())
        self.queue = self.dir / 'queue.json'
        write_json(self.queue, [
            {'key': 'show/01_a', 'bvid': 'BV1', 'title': '标题甲'},
            {'key': 'show/02_b', 'bvid': 'BV2', 'title': '标题乙'}])

    def test_each_edit_goes_through_shared_pacing_with_title_in_same_edit(self):
        from unittest.mock import patch
        from post_bili import edit_cover
        from workflow.live.paths import read_json
        calls = []
        with patch.object(edit_cover, 'sync', side_effect=lambda *a, **k: calls.append(k.get('title')) or {'status': 'verified'}), \
             patch('post_bili.upload.paced', side_effect=lambda action: action()) as paced:
            edit_cover.sync_queue(self.queue)
        self.assertEqual(paced.call_count, 2)
        self.assertEqual(calls, ['标题甲', '标题乙'])
        self.assertEqual(read_json(self.dir / 'status.json')['status'], 'complete')

    def test_platform_cooldown_stops_without_marking_the_archive_failed(self):
        from unittest.mock import patch
        from post_bili import edit_cover
        from post_bili.upload import POSTING_RATE_LIMIT_EXIT
        from workflow.live.paths import read_json
        outcomes = [{'status': 'verified'}, SystemExit(POSTING_RATE_LIMIT_EXIT)]

        def paced(action):
            outcome = outcomes.pop(0)
            if isinstance(outcome, SystemExit):
                raise outcome
            return action()
        with patch.object(edit_cover, 'sync', return_value={'status': 'verified'}), \
             patch('post_bili.upload.paced', side_effect=paced):
            edit_cover.sync_queue(self.queue)
        state = read_json(self.dir / 'status.json')
        self.assertEqual(state['status'], 'cooldown')
        self.assertEqual(list(state['results']), ['show/01_a'])

    def test_title_over_platform_limit_is_rejected_before_any_request(self):
        from post_bili import edit_cover
        with self.assertRaises(ValueError):
            edit_cover.sync(self.dir, self.dir / 'b', title='字' * 81)
