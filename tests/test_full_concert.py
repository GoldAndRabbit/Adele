# -*- coding: utf-8 -*-
"""Regression tests for shared timeline anchors and Full-Concert Preview Edition."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from workflow.live.paths import Concert, write_json
from workflow.timeline_anchor import export_song_anchor, load_song_anchor
from workflow.full_concert import (
    FULL_TRACK_NAME,
    _is_hallucination,
    _overlaps_existing_song_cues,
    _split_utterance_to_cues,
    compute_uncovered_gaps,
    propagate_full_concert_edit,
    rebuild_full_concert_subs,
)


class _DummyConcert(Concert):
    def __init__(self, root: Path, slug: str = "demo_tour"):
        self.slug = slug
        self.dir = root / "concerts" / slug
        self.songs = self.dir / "songs"
        self.logs = self.dir / "logs"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.songs.mkdir(parents=True, exist_ok=True)


class FullConcertEditionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.c = _DummyConcert(self.root, "demo_tour")
        write_json(self.c.info, {
            "slug": "demo_tour",
            "artist": "Ariana Grande",
            "artist_zh": "爱莉安娜·格兰德",
            "title_zh": "永恒阳光巡演",
            "title_en": "The Eternal Sunshine Tour",
            "title_short": "永恒阳光巡演",
            "duration": 600.0,
            "fps": 30.0,
        })
        write_json(self.c.setlist, {
            "items": [
                {"idx": 1, "name": "01_yes_and", "title": "yes, and?", "artist": "Ariana Grande", "kind": "song"},
                {"idx": 2, "name": "02_positions", "title": "positions", "artist": "Ariana Grande", "kind": "song"},
            ]
        })
        write_json(self.c.segments, {
            "items": [
                {"idx": 1, "name": "01_yes_and", "start": 60.0, "end": 220.0},
                {"idx": 2, "name": "02_positions", "start": 340.0, "end": 500.0},
            ],
            "gaps": [],
        })
        # Create song 1 offline subtitle data
        s1 = self.c.songs / "01_yes_and"
        (s1 / "subs/translation").mkdir(parents=True, exist_ok=True)
        write_json(s1 / "audio_source.json", {"source": "/tmp/source.mp4", "slice": [60.0, 220.0]})
        write_json(s1 / "subs/profile.json", {"subtitle_lead_ms": 800})
        write_json(s1 / "subs/translation/result.json", {
            "title": "yes, and?",
            "title_zh": "是啊，然后呢",
            "notes": {},
            "units": [
                {"i": 0, "start": 10000, "end": 14000, "orig": "London, how are you?", "v1": "伦敦你好吗", "v2_final": "伦敦，你们好吗？", "v3_final": "伦敦，你们好吗？", "type": "讲话"},
                {"i": 1, "start": 20000, "end": 24000, "orig": "Say that shit with your chest", "v1": "挺起胸膛说", "v2_final": "挺起胸膛大声说", "v3_final": "挺起胸膛大声说出", "type": "歌词"},
            ],
        })
        # Create gap_speech.json
        write_json(self.c.dir / "gap_speech.json", {
            "schema_version": 1,
            "concert": "demo_tour",
            "gaps": [
                {
                    "gap_id": "gap_00", "kind": "intro", "prev_song": None, "next_song": "01_yes_and",
                    "abs_start_s": 0.0, "abs_end_s": 60.0, "processed": True, "speech_detected": True,
                    "segments": [
                        {"unit_id": "gap_00#0", "abs_start_ms": 15000, "abs_end_ms": 19000,
                         "orig": "Welcome to the Eternal Sunshine Tour.", "zh": "欢迎来到永恒阳光巡演。", "locked": False},
                    ],
                },
                {
                    "gap_id": "gap_01", "kind": "interlude_monologue", "prev_song": "01_yes_and", "next_song": "02_positions",
                    "abs_start_s": 220.0, "abs_end_s": 340.0, "processed": True, "speech_detected": True,
                    "segments": [
                        {"unit_id": "gap_01#0", "abs_start_ms": 250000, "abs_end_ms": 255000,
                         "orig": "Thank you so much for being here tonight.", "zh": "非常感谢你们今晚来到这里。", "locked": False},
                    ],
                },
            ],
        })

    def tearDown(self):
        self.tmp.cleanup()

    def test_timeline_anchor_dual_coordinates(self):
        it = self.c.song_items()[0]
        anc = export_song_anchor(self.c, it)
        self.assertIsNotNone(anc)
        self.assertEqual(anc["origin_ms"], 60000)
        self.assertEqual(anc["lyrics_span_abs_ms"], [80000, 84000])
        self.assertEqual(anc["speech_span_abs_ms"], [70000, 74000])
        self.assertEqual(anc["units"][0]["unit_id"], "01_yes_and#0")
        self.assertEqual(anc["units"][1]["abs_start_ms"], 80000)
        # Cached load matches fingerprint
        anc2 = load_song_anchor(self.c, it, auto_backfill=False)
        self.assertEqual(anc2["result_sha256"], anc["result_sha256"])

    def test_compute_uncovered_gaps_and_classification(self):
        gaps = compute_uncovered_gaps(self.c)
        self.assertEqual(len(gaps), 3)
        self.assertEqual(gaps[0]["kind"], "intro")
        self.assertEqual((gaps[0]["abs_start_s"], gaps[0]["abs_end_s"]), (0.0, 60.0))
        self.assertEqual(gaps[1]["kind"], "interlude_monologue")
        self.assertEqual((gaps[1]["abs_start_s"], gaps[1]["abs_end_s"]), (220.0, 340.0))
        self.assertEqual(gaps[2]["kind"], "outro_credits")
        self.assertEqual((gaps[2]["abs_start_s"], gaps[2]["abs_end_s"]), (500.0, 600.0))

    def test_hallucination_and_boundary_dedup(self):
        self.assertTrue(_is_hallucination("Thank you for watching!"))
        self.assertTrue(_is_hallucination("you you you you you you"))
        self.assertFalse(_is_hallucination("London, thank you so much!"))

        cues = _split_utterance_to_cues("Hello London! Thank you for being here tonight.", 10.0, 16.0)
        self.assertGreaterEqual(len(cues), 1)
        self.assertEqual(cues[0][0], 9800)  # 10000 - 200ms lead

        song_units = [{"abs_start_ms": 70000, "abs_end_ms": 74000, "orig": "London, how are you?"}]
        self.assertTrue(_overlaps_existing_song_cues(70500, 73800, "London how are you", song_units))
        self.assertFalse(_overlaps_existing_song_cues(85000, 88000, "Next song is positions", song_units))

    def test_rebuild_full_subs_isolation_and_bidirectional_edit(self):
        with patch("workflow.full_concert.POSTS", self.root / "posts"):
            res = rebuild_full_concert_subs(self.c)
            self.assertEqual(res["ready_songs"], 1)
            self.assertEqual(res["total_songs"], 2)
            self.assertEqual(res["gap_cues"], 2)
            self.assertEqual(res["total_units"], 4)

            # Isolation: Concert.song_items() MUST NOT include 00_full_concert!
            write_json(self.c.dir / "full_concert.json", {"name": FULL_TRACK_NAME, "kind": "full_concert"})
            self.assertEqual([it["name"] for it in self.c.song_items()], ["01_yes_and", "02_positions"])
            fc = self.c.full_concert_item()
            self.assertIsNotNone(fc)
            self.assertEqual(fc["name"], FULL_TRACK_NAME)
            self.assertEqual(self.c.item(FULL_TRACK_NAME)["kind"], "full_concert")

            # Bidirectional edit on gap speech -> updates gap_speech.json & locks
            out_gap = propagate_full_concert_edit(self.c, 0, zh="欢迎来到《永恒阳光》巡演！")
            self.assertEqual(out_gap["routed_to"], "gap_speech")
            gdata = json.loads((self.c.dir / "gap_speech.json").read_text())
            self.assertEqual(gdata["gaps"][0]["segments"][0]["zh"], "欢迎来到《永恒阳光》巡演！")
            self.assertTrue(gdata["gaps"][0]["segments"][0]["locked"])

            # Bidirectional edit on song unit -> propagates back into 01_yes_and/subs/translation/result.json!
            out_song = propagate_full_concert_edit(self.c, 2, zh="挺起胸膛大声喊出来")
            self.assertEqual(out_song["routed_to"], "song")
            s1_res = json.loads((self.c.songs / "01_yes_and/subs/translation/result.json").read_text())
            self.assertEqual(s1_res["units"][1]["v3_final"], "挺起胸膛大声喊出来")
            self.assertTrue(s1_res["units"][1]["locked"])

    def test_full_concert_poster_always_uses_standard_cover_v3_pipeline(self):
        from PIL import Image
        from workflow.full_concert import render_poster_cover

        poster = self.root / "poster.jpg"
        Image.new("RGB", (1344, 756), (32, 48, 86)).save(poster)
        img16, info16 = render_poster_cover(poster, title="The Eternal Sunshine Tour", subtitle="A妹 Ariana Grande 完整全场", size=(1920, 1080))
        img43, info43 = render_poster_cover(poster, title="The Eternal Sunshine Tour", subtitle="A妹 Ariana Grande 完整全场", size=(1440, 1080))
        self.assertEqual(img16.size, (1920, 1080))
        self.assertEqual(img43.size, (1440, 1080))
        self.assertGreater(info16["title_size"], 70)
        self.assertGreater(info16["subtitle_size"], 40)
        self.assertGreater(info43["title_size"], 70)
        self.assertGreater(info43["subtitle_size"], 40)


if __name__ == "__main__":
    unittest.main()
