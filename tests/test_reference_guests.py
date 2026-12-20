"""合唱版 / 现场合唱的参考歌词：标题里的合作者要带去找歌词，找不到再退回单人版。"""
import unittest
from unittest.mock import patch

from workflow.get_ytb_lyrics_from_link import credited_guests
from workflow.live import lyrics


class CreditedGuestsTests(unittest.TestCase):
    def test_guest_listed_after_the_artist(self):
        self.assertEqual(credited_guests("The Weeknd & Ariana Grande – Save Your Tears (Live on The 2021 iHeart Radio Music Awards)",
                                         "The Weeknd"), ["Ariana Grande"])

    def test_guest_listed_before_the_artist(self):
        self.assertEqual(credited_guests("Swedish House Mafia and The Weeknd - Moth To A Flame (Official Video)",
                                         "The Weeknd"), ["Swedish House Mafia"])

    def test_several_guests_in_order(self):
        self.assertEqual(credited_guests("The Weeknd, JENNIE, Lily-Rose Depp - One Of The Girls", "The Weeknd"),
                         ["JENNIE", "Lily-Rose Depp"])

    def test_solo_titles_and_version_suffixes_have_no_guests(self):
        self.assertEqual(credited_guests("The Weeknd - Blinding Lights (Official Video)", "The Weeknd"), [])
        self.assertEqual(credited_guests("Taylor Swift - Love Story (Taylor's Version)", "Taylor Swift"), [])

    def test_artist_names_containing_separators_are_not_split(self):
        self.assertEqual(credited_guests("Earth, Wind & Fire - September", "Earth, Wind & Fire"), [])

    def test_title_without_a_credit_prefix_or_unknown_artist(self):
        self.assertEqual(credited_guests("Save Your Tears", "The Weeknd"), [])
        self.assertEqual(credited_guests("Some Show - Clip", "The Weeknd"), [])
        self.assertEqual(credited_guests("The Weeknd & Ariana Grande – Save Your Tears", ""), [])


class ReferenceLookupTests(unittest.TestCase):
    item = {"parts": ["Save Your Tears"], "reference_guests": ["Ariana Grande"]}

    def test_title_carries_the_guests_for_single_part_songs(self):
        self.assertEqual(lyrics.reference_title(self.item, "Save Your Tears"), "Save Your Tears ft. Ariana Grande")

    def test_medleys_and_solo_items_keep_the_plain_title(self):
        self.assertEqual(lyrics.reference_title({"parts": ["a", "b"], "reference_guests": ["X"]}, "a"), "a")
        self.assertEqual(lyrics.reference_title({"parts": ["a"]}, "a"), "a")

    def test_guest_version_is_used_when_it_exists(self):
        calls = []
        with patch.object(lyrics, "fetch_part", side_effect=lambda s, t, a, u, refresh=False: calls.append(t) or ("remix", "", "", {})):
            self.assertEqual(lyrics.fetch_reference(None, self.item, "Save Your Tears", "The Weeknd", None)[0], "remix")
        self.assertEqual(calls, ["Save Your Tears ft. Ariana Grande"])

    def test_falls_back_to_the_plain_title_when_no_guest_entry_exists(self):
        calls = []

        def fake(session, title, artist, url, refresh=False):
            calls.append(title)
            if "ft." in title:
                raise ValueError("没有合唱条目")
            return ("album", "", "", {})
        with patch.object(lyrics, "fetch_part", side_effect=fake):
            self.assertEqual(lyrics.fetch_reference(None, self.item, "Save Your Tears", "The Weeknd", None)[0], "album")
        self.assertEqual(calls, ["Save Your Tears ft. Ariana Grande", "Save Your Tears"])

    def test_plain_failure_still_propagates(self):
        with patch.object(lyrics, "fetch_part", side_effect=ValueError("无歌词")):
            with self.assertRaises(ValueError):
                lyrics.fetch_reference(None, {"parts": ["x"]}, "x", "A", None)


if __name__ == "__main__":
    unittest.main()
