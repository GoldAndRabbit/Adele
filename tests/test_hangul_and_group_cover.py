import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from workflow.live.paths import Concert, write_json
from workflow.song.align import sim, tokens
from workflow.textnorm import reading
from workflow.fibo_reference import is_group_act


class HangulAlignmentTest(unittest.TestCase):
    def test_tokens_preserves_hangul_and_mixed_english(self):
        toks = tokens("Yeah 누가 내 수저 더럽대")
        hangul = [t[0] for t in toks if t[1] == "k"]
        latin = [t[0] for t in toks if t[1] == "w"]
        self.assertEqual("".join(hangul), "누가내수저더럽대")
        self.assertEqual(latin, ["yea"])

    def test_tokens_keeps_japanese_conversion(self):
        toks = tokens("控えめI love you !")
        kana = "".join(t[0] for t in toks if t[1] == "k")
        self.assertEqual(kana, "ひかえめ")

    def test_hangul_similarity_allows_batchim_mismatch(self):
        self.assertEqual(sim(("누", "k"), ("누", "k")), 1.0)
        self.assertEqual(sim(("열", "k"), ("여", "k")), 0.75)
        self.assertEqual(sim(("누", "k"), ("가", "k")), 0.0)

    def test_textnorm_reading_preserves_hangul(self):
        self.assertEqual(reading("Yeah 누가 내 수저 더럽대"), "yeah누가내수저더럽대")


class GroupCoverDetectionTest(unittest.TestCase):
    def _make_concert(self, tmp, slug, song_name, item_artist, draft_artist=None, song_extra=None):
        root = Path(tmp) / slug
        sdir = root / "songs" / song_name
        sdir.mkdir(parents=True, exist_ok=True)
        write_json(root / "concert.json", {"slug": slug, "artist": item_artist})
        write_json(sdir / "song.json", {"name": song_name, "artist": item_artist, **(song_extra or {})})
        if draft_artist is not None:
            write_json(sdir / "post_draft.json", {"song": {"artist": draft_artist}})
        concert = Concert.__new__(Concert)
        concert.slug = slug
        concert.dir = root
        concert.info = root / "concert.json"
        concert.song_dir = lambda it: root / "songs" / it["name"]
        concert.load = lambda kind: {"slug": slug, "artist": item_artist} if kind == "info" else {}
        return concert, {"name": song_name, "artist": item_artist}

    def test_group_and_solo_distinction(self):
        with TemporaryDirectory() as tmp:
            c, it = self._make_concert(tmp, "sel", "bts_mic", "BTS", "BTS")
            self.assertTrue(is_group_act(c, it))

            c, it = self._make_concert(tmp, "sel", "hkt_song", "HKT48", "HKT48")
            self.assertTrue(is_group_act(c, it))

            c, it = self._make_concert(tmp, "sel", "bp_song", "BLACKPINK", "BLACKPINK")
            self.assertTrue(is_group_act(c, it))

            # Member solos under a group catalog stay solo
            c, it = self._make_concert(tmp, "sel", "lisa_money", "BLACKPINK", "LISA")
            self.assertFalse(is_group_act(c, it))

            c, it = self._make_concert(tmp, "sel", "jk_dreamers", "BTS", "Jung Kook")
            self.assertFalse(is_group_act(c, it))

            # Collaborations enter group mode
            c, it = self._make_concert(tmp, "sel", "dwas", "Bruno Mars", "Lady Gaga & Bruno Mars")
            self.assertTrue(is_group_act(c, it))

            # Regular solo artist stays solo
            c, it = self._make_concert(tmp, "sel", "ariana", "Ariana Grande", "Ariana Grande")
            self.assertFalse(is_group_act(c, it))


class SubtitleQualityGateTests(unittest.TestCase):
    def test_vocal_coverage_flags_large_uncovered_singing_gap(self):
        import numpy as np
        from workflow.song.run import check_subtitle_quality, measure_vocal_coverage

        sr = 100
        # 100s of continuous singing, only 25s covered -> 25% coverage, 75s gap
        y = np.full(100 * sr, 0.1, dtype=np.float32)
        shown = [{"show_s": 0.0, "show_e": 25.0}]
        q = measure_vocal_coverage(y, sr, shown)
        self.assertLess(q["vocal_coverage"], 0.35)
        self.assertGreaterEqual(q["max_uncovered_vocal_s"], 70)
        with self.assertRaisesRegex(ValueError, "精校字幕覆盖率过低"):
            check_subtitle_quality(["line"] * 40, [], q, medley=False)

    def test_vocal_coverage_passes_well_covered_song(self):
        import numpy as np
        from workflow.song.run import check_subtitle_quality, measure_vocal_coverage

        sr = 100
        y = np.full(100 * sr, 0.1, dtype=np.float32)
        shown = [{"show_s": float(t), "show_e": float(t + 4)} for t in range(0, 96, 5)]
        q = measure_vocal_coverage(y, sr, shown)
        self.assertGreaterEqual(q["vocal_coverage"], 0.90)
        check_subtitle_quality(["line"] * 20, [], q, medley=False)

    def test_romanized_lyrics_with_hangul_asr_rejected(self):
        from workflow.song.run import check_subtitle_quality

        romanized = ["Gajin ge kkumbakke eopseonne", "Sesanggwa cheot ssauum"]
        reads = [[{"w": "가진"}, {"w": "게"}, {"w": "꿈밖에"}, {"w": "없었네"},
                  {"w": "눈"}, {"w": "뜨면"}, {"w": "뿌연"}, {"w": "아침뿐"},
                  {"w": "밤새"}, {"w": "춤을"}, {"w": "추며"}, {"w": "노래해"}]]
        with self.assertRaisesRegex(ValueError, "缺少韩文原文"):
            check_subtitle_quality(romanized, reads, {"vocal_coverage": 0.9, "vocal_active_s": 100, "max_uncovered_vocal_s": 5})


if __name__ == "__main__":
    unittest.main()
