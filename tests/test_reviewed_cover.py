import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw
from unittest.mock import Mock, patch

from workflow.fibo_reference import reselect
from workflow.fibo_concert import generate_one

from workflow.reviewed_cover import compose_crop, digest, publish, stage
from workflow.live.paths import write_json


class ReviewedCoverTests(unittest.TestCase):
    def test_cover_cannot_add_a_caption_panel_or_padding(self):
        frame = Image.new('RGB', (160, 90), '#242c40')
        with self.assertRaisesRegex(ValueError, '禁止使用纯色文字底板'):
            compose_crop(frame, (120, 90), dict(focus=[.5, .3], photo_above_caption=['4x3']))
        with self.assertRaisesRegex(ValueError, '无法满版容纳'):
            compose_crop(frame, (120, 90), dict(focus=[.5, .3], span=[.05, .95]))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_json(root/'stage.json', {'framing': {'photo_above_caption': ['4x3']}, 'files': {}})
            with self.assertRaisesRegex(ValueError, '禁止使用纯色文字底板'):
                publish(root, digest(root/'stage.json'))

    def test_portrait_uses_full_height_source_around_reviewed_lead(self):
        frame = Image.new('RGB', (160, 90), '#242c40')
        draw = ImageDraw.Draw(frame)
        draw.rectangle((0, 0, 159, 4), fill='red')
        draw.rectangle((0, 85, 159, 89), fill='blue')
        draw.rectangle((128, 12, 136, 30), fill='green')
        poster = compose_crop(frame, (90, 120), dict(focus=[.5, .25], portrait_focus=[.80, .25], span=[.10, .90]))
        self.assertEqual(poster.getpixel((45, 0)), (255, 0, 0))
        self.assertEqual(poster.getpixel((45, 119)), (0, 0, 255))
        self.assertGreater(poster.getpixel((48, 27))[1], 120)

    def test_changed_candidate_cannot_be_released_with_old_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            frame = root/'review.jpg'
            frame.write_bytes(b'original')
            write_json(root/'stage.json', {'files':{str(frame): digest(frame)}})
            review_hash = digest(root/'stage.json')
            frame.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'Reviewed file changed'):
                publish(root, review_hash)
            write_json(root/'stage.json', {'files':{}})
            with self.assertRaisesRegex(ValueError, 'changed after visual review'):
                publish(root, review_hash)

    def test_manual_reference_lock_survives_blink_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            concert = Mock()
            concert.dir = Path(folder)
            write_json(concert.dir/'fibo-cover-plan.json',
                       {'song': {'reference_lock': {'source_time': 99}}})
            with self.assertRaisesRegex(ValueError, 'explicitly reviewed reference'):
                reselect(concert, {'name': 'song'})

    def test_reference_ranking_and_final_pick_use_distinct_output_formats(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            concert = Mock(slug='concert', dir=root)
            concert.song_dir.return_value = root/'song'
            item = {'name': 'song', 'title': 'Song', 'artist': 'Taylor Swift'}
            selection = root/'work/fibo-batch/concert/selection/song'
            selection.mkdir(parents=True)
            frame = selection/'frame.jpg'
            Image.new('RGB', (30, 20)).save(frame)
            write_json(selection/'times.json', [[str(frame), at] for at in (4, 8, 11, 12, 14)])
            write_json(root/'vertical_source.json', {'songs': {'song': {'source': 'video.mp4', 'slice': [0, 15]}}})
            (root/'song').mkdir()
            logo_boxes = [[.90, .034, .979, .115]]
            write_json(root/'song'/'song.json', {'cover_logo_boxes': logo_boxes})

            def select(system, prompt, images, *, label):
                if label == '全曲封面候选比较':
                    self.assertIn('"ranked"', prompt)
                    self.assertNotIn('"index"', prompt)
                    self.assertTrue(images[0][0].endswith('0, 1, 2, 3, 4'))
                    return {'ranked': [2, 4, 3, 1, 99]}
                self.assertIn('"index"', prompt)
                self.assertNotIn('"ranked"', prompt)
                if images[0][0].startswith('index=2,'):
                    self.assertEqual([x[0].split(',')[0] for x in images], ['index=2', 'index=4', 'index=3'])
                    return {'index': None, 'reason': 'Motion blur'}
                self.assertEqual([x[0].split(',')[0] for x in images], ['index=1'])
                return {'index': 1, 'lead_x': .5, 'scene_note': 'Singer at the microphone'}

            with patch('workflow.fibo_reference.ROOT', root), \
                 patch('workflow.fibo_dense_samples.refine'), \
                 patch('workflow.sources.ensure_selection', return_value={'slice': [0, 15]}), \
                 patch('workflow.fibo_identity.add_identity_detail', side_effect=lambda _c, _i, spec: spec), \
                 patch('workflow.fibo_reference.vision_json', side_effect=select):
                reference = reselect(concert, item)
            self.assertEqual(reference['source_time'], 8)
            self.assertEqual(reference['logo_boxes'], logo_boxes)

    def test_changed_reference_must_not_start_inference(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            concert = Mock()
            concert.song_dir.return_value = root
            source = root/'covers/ai/reference.jpg'
            source.parent.mkdir(parents=True)
            source.write_bytes(b'previous frame')
            spec = dict(reference=source.name, source_time=99,
                        reference_lock=dict(source_time=99, reference_sha256=digest(source)))
            source.write_bytes(b'different frame')
            # Reference validation must not wait for a real production GPU slot.
            with patch('workflow.fibo_concert.Path.home', return_value=root), self.assertRaisesRegex(ValueError, '已确认'):
                generate_one(concert, {'name':'song'}, spec, root, root/'weights')

    def test_full_ai_request_rejects_source_treatment(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for job in ({'mode':'oil', 'input':'original.jpg'},
                        {'mode':'oil', 'art':'generated.png', 'palette':'generated.png'}):
                write_json(root/'request.json', job)
                with self.assertRaisesRegex(ValueError, '模型直接输出'):
                    stage(root/'request.json', root/'output')
                self.assertFalse((root/'output').exists())
