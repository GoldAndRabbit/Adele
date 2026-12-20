"""Unit tests for 3-tier UI artist tiering, normalization, and Tier-2 concert title formatting."""
import unittest

from server.artist_tiers import (
    VARIOUS_ARTISTS_LABEL,
    artist_profile,
    canonical_artist,
    concert_tier2_title,
)


class LibraryTreeTest(unittest.TestCase):
    def test_canonical_artist_merges_collabs_and_preserves_fixed_bands(self):
        self.assertEqual(canonical_artist("The Weeknd & Michael McDonald & Justice"), "The Weeknd")
        self.assertEqual(canonical_artist("Phoebe Bridgers with Punch Brothers"), "Phoebe Bridgers")
        self.assertEqual(canonical_artist("Giovanni Zarrella & Ricchi e Poveri"), "Ricchi e Poveri")
        self.assertEqual(canonical_artist("Mumford & Sons"), "Mumford & Sons")
        self.assertEqual(canonical_artist("Various Artists"), VARIOUS_ARTISTS_LABEL)

    def test_star_tiers_3_2_1_and_various(self):
        self.assertEqual(artist_profile("Taylor Swift")["star"], 3)
        self.assertEqual(artist_profile("The Weeknd")["star"], 3)
        self.assertEqual(artist_profile("Lady Gaga")["star"], 3)
        self.assertEqual(artist_profile("Sabrina Carpenter")["star"], 3)
        self.assertEqual(artist_profile("Chappell Roan")["star"], 2)
        self.assertEqual(artist_profile("Lorde")["star"], 2)
        self.assertEqual(artist_profile("HKT48")["star"], 1)
        self.assertEqual(artist_profile("Unknown Newcomer")["star"], 1)
        various = artist_profile("Various Artists")
        self.assertTrue(various["is_various"])
        self.assertEqual(various["star"], 0)

    def test_concert_tier2_title_formats_yyyy_dash_name(self):
        self.assertEqual(
            concert_tier2_title(
                {"artist": "Lady Gaga", "artist_zh": "嘎嘎小姐", "date": "2026", "title": "Apple Music Live: MAYHEM Requiem"},
                "gaga_mayhem_requiem_2026",
            ),
            "2026-Apple Music Live: MAYHEM Requiem",
        )
        self.assertEqual(
            concert_tier2_title(
                {"artist": "The Weeknd", "artist_zh": "威肯", "date": "2024-09-07", "title": "威肯 圣保罗演唱会"},
                "weeknd_sao_paulo_2024",
            ),
            "2024-圣保罗演唱会",
        )
        self.assertEqual(
            concert_tier2_title(
                {"artist": "Lady Gaga", "artist_zh": "嘎嘎小姐", "date": "2025", "title": "2025年科切拉音乐节"},
                "gaga_coachella_2025",
            ),
            "2025-科切拉音乐节",
        )
        self.assertEqual(
            concert_tier2_title(
                {"artist": "Various Artists", "date": "2024", "title": "第66届格莱美颁奖礼"},
                "grammys_2024",
            ),
            "2024-格莱美第66届",
        )


if __name__ == "__main__":
    unittest.main()
