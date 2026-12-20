"""Regression tests for minimal Bilibili collection naming rules."""
import unittest

from workflow.bili_collection import (
    default_collection_title,
    defaults,
    format_collection_episode_title,
    needs_chinese_episode_title,
    short_episode_cue,
)


class BiliCollectionNamingTests(unittest.TestCase):
    def test_concert_and_awards_minimal_titles(self):
        cases = [
            ({"artist": "Lorde", "date": "2026", "title_zh": "奥斯汀城市极限音乐节"}, "lorde_acl_2026", "", "Lorde-Austin-26"),
            ({"artist": "Olivia Rodrigo", "date": "2026", "title_zh": "奥斯汀城市极限音乐现场"}, "olivia_acl_2026", "", "Olivia Rodrigo-Austin-26"),
            ({"artist": "Adele", "date": "2021", "title_zh": "阿黛尔伦敦帕拉迪姆剧院现场"}, "adele_palladium_2021", "", "Adele-London-21"),
            ({"artist": "Various Artists", "date": "2023", "title_zh": "2023-格莱美-第65届"}, "grammys_2023", "", "Grammy-65th-23"),
            ({"artist": "Lorde", "date": "2017", "title_zh": "iHeartRadio音乐节"}, "lorde_iheart_2017", "", "Lorde-iHeartRadio-17"),
            ({"artist": "Various Artists", "title_zh": "历届超级碗中场秀 Super Bowl Halftime Show"}, "super_bowl", "", "历届超级碗中场秀"),
            ({"artist": "OneRepublic", "date": "2022", "title_zh": "One Night in Malibu · 马里布之夜"}, "onerepublic_one_night_in_malibu", "", "OneRepublic-Malibu-22"),
            ({"artist": "Eminem", "date": "2005-08-08", "title_zh": "2005纽约现场"}, "eminem_nyc_2005", "", "Eminem-NYC-05"),
        ]
        for info, slug, fallback, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(default_collection_title(info, slug, fallback), expected)

    def test_personal_artist_collection_titles(self):
        self.assertEqual(default_collection_title({"selection_only": True}, "artist_6368617070656c6c", "Chappell Roan"), "Chappell Roan-精选&MV")
        self.assertEqual(default_collection_title({"selection_only": True}, "artist_6564", "Ed Sheeran"), "Ed Sheeran-精选&MV")
        d = defaults("Ed Sheeran-精选&MV", [{"title": "Perfect"}])
        self.assertEqual(d["title"], "Ed Sheeran-精选&MV")
        self.assertIn("4K60FPS", d["description"])

    def test_artist_singles_episode_names_english_and_multiversion(self):
        self.assertEqual(
            format_collection_episode_title(
                kind="artist_singles",
                title="Save Your Tears",
                title_zh="留着你的眼泪",
                lang="en",
                source_file="The Weeknd - Save Your Tears (Official Music Video) [XXYlFuWEuKI].mkv",
            ),
            "Save Your Tears · MV",
        )
        self.assertEqual(
            format_collection_episode_title(
                kind="artist_singles",
                title="Save Your Tears",
                title_zh="留着你的眼泪",
                lang="en",
                arc_title="【2021全英音乐奖】盆栽哥《Save Your Tears》超清现场｜The Weeknd",
            ),
            "Save Your Tears · 2021全英",
        )
        self.assertEqual(
            format_collection_episode_title(
                kind="artist_singles",
                title="Save Your Tears",
                lang="en",
                source_file="The Weeknd & Ariana Grande – Save Your Tears (Live on The 2021 iHeart Radio Music Awards) [s37x2VSZrLw].mkv",
            ),
            "Save Your Tears · 2021 iHeart",
        )
        self.assertEqual(
            short_episode_cue(event="N/A", arc_title="喇嘛《N95》超清修复MV｜Kendrick Lamar"),
            "MV",
        )

    def test_non_english_languages_include_chinese_song_title(self):
        # Japanese
        self.assertEqual(
            format_collection_episode_title(
                kind="artist_singles",
                title="桜、みんなで食べた",
                title_zh="一起吃樱花",
                lang="ja",
                event="MV",
            ),
            "桜、みんなで食べた 一起吃樱花 · MV",
        )
        # Korean (MV must not be hijacked by prose intro mentioning 舞蹈表演)
        self.assertEqual(
            format_collection_episode_title(
                kind="artist_singles",
                title="불장난 (PLAYING WITH FIRE)",
                title_zh="玩火",
                lang="ko",
                event="MV",
                intro_perf="这支MV展现了成员精彩的舞蹈表演与强烈视觉风格。",
            ),
            "불장난 (PLAYING WITH FIRE) 玩火 · MV",
        )
        # Spanish (must not match AMAs inside "Ama De Mi Sol")
        self.assertEqual(
            format_collection_episode_title(
                kind="artist_singles",
                title="Ama De Mi Sol",
                title_zh="我太阳的主宰",
                lang="es",
                arc_title="【2026 COLORS】米洛·J《Ama De Mi Sol》超清现场｜Milo J 中西字幕",
            ),
            "Ama De Mi Sol 我太阳的主宰 · COLORS",
        )
        # French, Italian, Portuguese
        self.assertTrue(needs_chinese_episode_title(title="On Verra", lang="fr"))
        self.assertEqual(
            format_collection_episode_title(
                kind="artist_singles",
                title="On Verra",
                title_zh="到时候再说",
                lang="fr",
                event="NEIRO 音色 | A COLORS SERIES",
            ),
            "On Verra 到时候再说 · COLORS",
        )
        self.assertEqual(
            format_collection_episode_title(
                kind="artist_singles",
                title="Sarà perché ti amo",
                title_zh="因为爱你",
                lang="it",
                arc_title="【圣雷莫音乐节2020】富裕与贫穷《Sarà perché ti amo》超清现场｜中意字幕",
            ),
            "Sarà perché ti amo 因为爱你 · 2020圣雷莫",
        )
        self.assertEqual(
            format_collection_episode_title(
                kind="artist_singles",
                title="Balada (Tchê Tcherere Tchê Tchê)",
                title_zh="派对之夜",
                lang="pt",
                arc_title="古斯塔沃·利马《Balada》超清现场｜Gusttavo Lima 2012",
            ),
            "Balada (Tchê Tcherere Tchê Tchê) 派对之夜 · 2012现场",
        )

    def test_grammy_and_super_bowl_and_concert_episode_names(self):
        self.assertEqual(
            format_collection_episode_title(
                kind="grammy",
                title="Royals",
                title_zh="贵族",
                artist_en="Lorde",
                lang="en",
            ),
            "Royals · 神婆",
        )
        self.assertEqual(
            format_collection_episode_title(
                kind="super_bowl",
                title="2013 Super Bowl",
                year="2013",
                cue_override="Bee姐&真命天女",
                manual_display_name="2013 届超级碗中场秀",
            ),
            "2013超级碗 · Bee姐&真命天女",
        )
        self.assertEqual(
            format_collection_episode_title(
                kind="concert",
                title="La fuerte",
                title_zh="硬撑",
                lang="es",
            ),
            "La fuerte 硬撑",
        )


if __name__ == "__main__":
    unittest.main()
