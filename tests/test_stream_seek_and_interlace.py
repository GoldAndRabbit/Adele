"""Regression tests for hybrid pre-roll seeking and interlaced field-rate normalization."""

from fractions import Fraction
import unittest

from workflow.original_master import seek_args, video_recipe


class StreamSeekAndInterlaceTests(unittest.TestCase):
    def test_seek_args_zero_start_no_flags(self):
        self.assertEqual(seek_args(0), ([], []))
        self.assertEqual(seek_args(0.0), ([], []))

    def test_seek_args_short_start_decodes_from_beginning(self):
        self.assertEqual(seek_args(3.5, pre_roll=10.0), ([], ["-ss", "3.5"]))

    def test_seek_args_long_start_splits_fast_preroll_and_accurate_trim(self):
        self.assertEqual(seek_args(809.0, pre_roll=10.0), (["-ss", "799.0"], ["-ss", "10.0"]))

    def test_video_recipe_does_not_double_paff_field_rate(self):
        # Broadcast 1080i H.264 PAFF reports r_frame_rate=50/1 and avg_frame_rate=25/1
        video = {
            "width": 1920,
            "height": 1080,
            "r_frame_rate": "50/1",
            "avg_frame_rate": "25/1",
            "field_order": "tt",
            "sample_aspect_ratio": "1:1",
        }
        rate, w, h, filters = video_recipe(video)
        self.assertEqual(rate, Fraction(50, 1))
        self.assertEqual((w, h), (1920, 1080))
        self.assertIn("bwdif=mode=send_field:parity=auto:deint=all", filters)

    def test_video_recipe_doubles_frame_rate_when_r_matches_avg(self):
        # Standard 1080i reporting r_frame_rate=25/1 and avg_frame_rate=25/1
        video = {
            "width": 1920,
            "height": 1080,
            "r_frame_rate": "25/1",
            "avg_frame_rate": "25/1",
            "field_order": "tt",
            "sample_aspect_ratio": "1:1",
        }
        rate, _, _, filters = video_recipe(video)
        self.assertEqual(rate, Fraction(50, 1))
        self.assertIn("bwdif=mode=send_field:parity=auto:deint=all", filters)

    def test_video_recipe_ntsc_interlaced_paff(self):
        video = {
            "width": 1920,
            "height": 1080,
            "r_frame_rate": "60000/1001",
            "avg_frame_rate": "30000/1001",
            "field_order": "tt",
            "sample_aspect_ratio": "1:1",
        }
        rate, _, _, _ = video_recipe(video)
        self.assertEqual(rate, Fraction(60000, 1001))

    def test_drop_weak_intro_false_starts(self):
        from workflow.song.run import drop_weak_intro_false_starts, has_lyric_evidence

        self.assertFalse(has_lyric_evidence({"anchor": False, "coverage": 0.5, "sim": 1.0, "support": 1.0, "conf": 0.25}))
        self.assertTrue(has_lyric_evidence({"anchor": False, "coverage": 0.6, "sim": 0.9, "support": 2.0, "conf": 0.55}))
        occ = [
            {"k": 1, "s": 41.0, "anchor": True, "support": 1.0, "conf": 0.50},
            {"k": 2, "s": 54.7, "anchor": True, "support": 1.5, "conf": 0.50},
            {"k": 0, "s": 55.85, "anchor": True, "support": 3.0, "conf": 0.79},
            {"k": 1, "s": 58.0, "anchor": True, "support": 3.0, "conf": 0.85},
        ]
        self.assertEqual([o["s"] for o in drop_weak_intro_false_starts(occ)], [55.85, 58.0])


if __name__ == "__main__":
    unittest.main()
