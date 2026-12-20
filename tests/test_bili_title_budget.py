"""Regression tests for Bilibili CTR-first v1.0 title builder, multi-artist rules, and genre isolation."""
import unittest

from workflow.bili_title import (
    VERSION,
    build_title,
    detect_content_genre,
    posting_artist,
    split_artist_names,
    title_events,
)
from workflow.templates import tags_for_genre


class TitleBudgetTest(unittest.TestCase):
    def test_strong_event_tour_puts_event_bracket_first_without_4k60_or_billboard(self):
        title = build_title(
            "爱莉安娜·格兰德", "Ariana Grande",
            "7 rings", "七枚戒指",
            "永恒阳光巡演", "The Eternal Sunshine Tour",
            year="2026-12-12",
        )
        self.assertEqual(
            title,
            "【2026永恒阳光巡演】A妹《7 rings》超清现场｜Ariana Grande 爱莉安娜·格兰德 7rings 中英字幕 arianagrande",
        )
        self.assertNotIn("4K60", title)
        self.assertNotIn("Billboard", title)
        self.assertNotIn("Grammy", title)
        self.assertEqual(title.count("｜"), 1)
        self.assertLessEqual(len(title), 80)

    def test_regular_concert_puts_event_bracket_first(self):
        dua = build_title(
            "杜阿·利帕", "Dua Lipa",
            "Falling Forever", "永远坠入爱河",
            "", "Live From Mexico",
            year="2025",
        )
        self.assertEqual(dua, "【2025墨西哥站】啪姐《Falling Forever》超清现场｜Dua Lipa 杜阿·利帕 fallingforever 中英字幕 dualipa")

        olivia = build_title(
            "奥利维亚·罗德里戈", "Olivia Rodrigo",
            "Obsessed", "痴迷你的前任",
            "", "Lollapalooza Brasil 2025",
            year="2025",
        )
        self.assertEqual(olivia, "【2025巴西Lollapalooza音乐节】娅娅《Obsessed》超清现场｜Olivia Rodrigo 奥利维亚·罗德里戈 oliviarodrigo")

        acl = build_title(
            "奥利维亚·罗德里戈", "Olivia Rodrigo",
            "Purple", "紫色",
            "Olivia Rodrigo - Live on Austin City Limits TV", "Austin City Limits",
            year="2026",
        )
        self.assertEqual(acl, "【2026奥斯汀ACL音乐节】娅娅《Purple》超清现场｜Olivia Rodrigo 奥利维亚·罗德里戈 中英字幕 oliviarodrigo")

        adele = build_title(
            "阿黛尔", "Adele",
            "Hello", "你好",
            "An Audience with Adele", "An Audience with Adele",
            year="2021",
        )
        self.assertEqual(adele, "【2021与阿黛尔共度夜晚】阿呆《Hello》超清现场｜Adele 阿黛尔 中英字幕")

    def test_western_mv_uses_mv_template_with_formal_zh_and_compact_song_slug(self):
        bey = build_title("碧昂丝", "Beyoncé", "Dance for You", "", "", "MV")
        self.assertEqual(bey, "Bee姐《Dance for You》超清修复MV｜Beyoncé 碧昂丝 danceforyou 中英字幕")

        ed = build_title("", "Ed Sheeran", "Galway Girl", "", "", "MV")
        self.assertEqual(ed, "黄老板《Galway Girl》超清修复MV｜Ed Sheeran 艾德·希兰 galwaygirl 中英字幕 edsheeran")

        bhg = build_title("碧昂丝", "Beyoncé", "Broken-Hearted Girl", "", "", "MV")
        self.assertEqual(bhg, "Bee姐《Broken-Hearted Girl》超清修复MV｜Beyoncé 碧昂丝 brokenheartedgirl 中英字幕")

        em = build_title("埃米纳姆", "Eminem", "Lose Yourself", "", "愤怒管理巡演", "Anger Management Tour", year="2002")
        self.assertEqual(em, "【2002愤怒管理巡演】姆爷《Lose Yourself》超清现场｜Eminem 埃米纳姆 loseyourself 中英字幕")

        or_band = build_title("共和时代", "OneRepublic", "Horizon", "", "马里布之夜", "One Night in Malibu", year="2022")
        self.assertEqual(or_band, "【2022马里布之夜】共和时代《Horizon》超清现场｜OneRepublic 中英字幕")

        title = build_title("爱莉安娜·格兰德", "Ariana Grande", "God is a woman", "上帝是女人", "", "MV")
        self.assertEqual(title, "A妹《God is a woman》超清修复MV｜Ariana Grande 爱莉安娜·格兰德 godisawoman 中英字幕 arianagrande")
        self.assertNotIn("欧美现场", title)
        self.assertNotIn("Billboard", title)
        self.assertNotIn("Grammy", title)

    def test_non_western_genres_never_emit_western_live_billboard_or_grammy(self):
        # J-Pop (HKT48)
        hkt = build_title("HKT48", "HKT48", "Saikou ka yo", "最高かよ", "福冈演唱会", "", year="2025")
        self.assertEqual(detect_content_genre("HKT48", "HKT48", "", "福冈演唱会"), "jpop")
        self.assertNotIn("欧美现场", hkt)
        self.assertNotIn("Billboard", hkt)
        self.assertNotIn("Grammy", hkt)
        self.assertTrue(hkt.startswith("【2025福冈演唱会】HKT48《Saikou ka yo》超清修复现场"))
        self.assertIn("中日字幕", hkt)

        # Lyric language detection: NEVER stamp 中英字幕 on French/Spanish/Japanese/Korean songs
        from workflow.bili_title import detect_lyric_language, SUBTITLE_LABELS
        self.assertEqual(detect_lyric_language("On verra bien qui refera sa vie, on verra bien combien de temps perdu, je ne sais pas mais c'est la vie"), "fr")
        self.assertEqual(detect_lyric_language("Oye mi amor no me digas que no, vamos a juntar las almas porque te quiero siempre en mi corazón"), "es")
        self.assertEqual(detect_lyric_language("ありがとう ずっと君のそばにいるよ 忘れないで"), "ja")
        self.assertEqual(detect_lyric_language("사랑해 너를 영원히 기억할게 우리 함께"), "ko")
        self.assertEqual(detect_lyric_language("Cause baby now we got bad blood, you know it used to be mad love, so take a look what you've done"), "en")

        fr_title = build_title("安热勒", "Angèle", "On Verra", "", "COLORS", "COLORS", year="2026", subtitle_label=SUBTITLE_LABELS["fr"])
        self.assertEqual(fr_title, "【2026 COLORS】安热勒《On Verra》超清现场｜Angèle onverra 中法字幕")
        self.assertNotIn("中英字幕", fr_title)

        fr_tags = tags_for_genre("western_live", ["Angèle", "中英字幕", "中西字幕", "法语流行"], subtitle_label="中法字幕")
        self.assertIn("中法字幕", fr_tags)
        self.assertNotIn("中英字幕", fr_tags)
        self.assertNotIn("中西字幕", fr_tags)

        # K-Pop (LISA / BLACKPINK)
        lisa = build_title("丽莎", "LISA", "LALISA", "拉莉莎", "", "MV")
        self.assertEqual(detect_content_genre("LISA", "丽莎", "MV", ""), "kpop")
        self.assertEqual(lisa, "丽莎《LALISA》超清修复MV｜LISA 中字无损音质")
        self.assertNotIn("欧美现场", lisa)

        bp = build_title("粉墨", "BLACKPINK", "Kill This Love", "", "", "Coachella 2023")
        self.assertTrue(bp.startswith("【2023科切拉音乐节】BLACKPINK《Kill This Love》超清现场"))
        self.assertNotIn("欧美现场", bp)

        # Game OST (Dark Souls / Bloodborne)
        ds3 = build_title("", "Yuka Kitamura", "Dark Souls III Main Theme", "黑暗之魂3主题曲", "交响乐团", "Recording Session")
        self.assertEqual(detect_content_genre("Yuka Kitamura", "", "Recording Session", "交响乐团", "Dark Souls III Main Theme"), "game_ost")
        self.assertTrue(ds3.startswith("【交响现场】《黑暗之魂3主题曲》神级原声演奏"))
        self.assertNotIn("欧美现场", ds3)

    def test_genre_isolated_tags_strip_mismatched_western_tags(self):
        jpop_tags = tags_for_genre("jpop", ["HKT48", "欧美现场", "Billboard", "格莱美", "日本女团"])
        self.assertIn("HKT48", jpop_tags)
        self.assertIn("日本现场", jpop_tags)
        self.assertNotIn("欧美现场", jpop_tags)
        self.assertNotIn("Billboard", jpop_tags)
        self.assertNotIn("格莱美", jpop_tags)

        grammy_tags = tags_for_genre("western_live", ["Lady Gaga", "嘎嘎"], event_en="Grammy Awards", event_zh="格莱美")
        self.assertIn("格莱美", grammy_tags)
        self.assertIn("欧美现场", grammy_tags)

    def test_multi_artist_collab_1_2_3_4_5_and_fixed_groups(self):
        # 2 artists: MUST list both nicknames without "等"
        two = build_title("嘎嘎小姐", "Lady Gaga & Bruno Mars", "Die With A Smile", "含笑离开", "拉斯维加斯", "Live in Las Vegas")
        self.assertEqual(two, "【拉斯维加斯】嘎嘎&火星哥《Die With A Smile》超清现场｜Lady Gaga & Bruno Mars 嘎嘎小姐 ladygaga")
        self.assertLessEqual(len(two), 80)
        self.assertNotIn("等", two)

        two_mv = build_title("蕾哈娜 & 德雷克", "Rihanna & Drake", "What's My Name?", "", "", "MV")
        self.assertEqual(two_mv, "日日&公鸭《What's My Name?》超清修复MV｜Rihanna ft. Drake 蕾哈娜 德雷克 whatsmyname 中英字幕")

        # 3 artists: MUST list all 3 nicknames without "等", omit individual English names in tail
        three = build_title(
            "威肯 & 麦当娜 & 正义",
            "The Weeknd & Madonna & Justice",
            "My Only Vice", "",
            "TGA盛典", "The Game Awards",
            year="2026",
        )
        self.assertTrue(three.startswith("【2026 TGA】盆栽&麦当娜&正义《My Only Vice》超清现场"))
        self.assertNotIn("等", three)
        self.assertLessEqual(len(three), 80)

        # 4 artists: concise (<=14 chars) lists all 4 without "等"
        four = build_title(
            "", "The Weeknd & Ariana Grande & Lady Gaga & Bruno Mars",
            "Save Your Tears", "",
            "格莱美", "Grammy", year="2026",
        )
        self.assertTrue(four.startswith("【2026格莱美】盆栽&A妹&嘎嘎&火星哥《Save Your Tears》超清现场"))
        self.assertNotIn("等", four)

        # 5+ non-group artists: collapses cleanly with "等"
        six = build_title(
            "", "Lady Gaga & Bruno Mars & Beyoncé & Adele & Lorde & Taylor Swift",
            "We Are The World", "天下一家",
            "慈善演唱会", "Charity Live",
        )
        self.assertIn("等《We Are The World》", six)
        self.assertLessEqual(len(six), 80)

        # Fixed band with "&" in name is NOT split as multi-artist
        band = build_title("蒙福之子乐团", "Mumford & Sons", "I Will Wait", "我会等你", "", "Glastonbury 2025")
        self.assertIn("蒙福之子乐团《I Will Wait》", band)
        self.assertNotIn("等", band)
        self.assertEqual(split_artist_names("Mumford & Sons"), ["Mumford & Sons"])

    def test_minimalist_title_mode_for_taylor_swift_la(self):
        title = build_title(
            "泰勒·斯威夫特", "Taylor Swift",
            "Cruel Summer", "残酷夏末",
            "时代巡演洛杉矶站", "The Eras Tour LA",
            title_mode="minimalist",
        )
        self.assertEqual(title, "霉霉《Cruel Summer》")

    def test_full_show_super_bowl_does_not_repeat_event_name(self):
        title = build_title(
            "蕾哈娜", "Rihanna",
            "Super Bowl LVII Halftime Show", "2023超级碗中场秀",
            "2023超级碗中场秀", "Super Bowl LVII Halftime Show 2023",
            year="2023",
        )
        self.assertEqual(title.count("超级碗中场秀"), 1)
        self.assertTrue(title.startswith("【2023超级碗中场秀】日日"))
        self.assertLessEqual(len(title), 80)

    def test_medley_keeps_first_song_plus_chuan_shao(self):
        title = build_title(
            "奥利维亚·罗德里戈", "Olivia Rodrigo",
            "Love Is Embarrassing / Vampire / Lacy",
            "爱情真丢人 / 吸血鬼 / 莱西",
            "Tiny Desk音乐会", "Tiny Desk Concert 2023",
            year="2023",
        )
        self.assertIn("《Love Is Embarrassing等串烧》", title)
        self.assertNotIn(" / ", title)
        self.assertLessEqual(len(title), 80)

    def test_oversized_lead_or_event_raises_clear_error(self):
        with self.assertRaises(ValueError):
            build_title("歌手", "Artist", "Very Long Song " * 10, "", "", "")
        with self.assertRaisesRegex(ValueError, "演出简称"):
            build_title("歌手", "Artist", "Complete song name", "歌名", "", "Complete event name " * 8)

    def test_posting_artist_and_title_events_contracts(self):
        info = {"artist": "Chappell Roan", "artist_zh": "查普尔·罗恩"}
        self.assertEqual(posting_artist({"artist": "Chappell Roan", "artist_zh": "Chappell Roan"}, info), ("查普尔·罗恩", "Chappell Roan"))
        self.assertEqual(posting_artist({"artist": "Guest", "artist_zh": "Guest"}, info), ("Guest", "Guest"))
        self.assertEqual(title_events({"selection_only": True}, {"event": "MV"}), ("", "MV"))
        self.assertTrue(VERSION.startswith("ctr-first-v1"))

    def test_minimalist_mode_title_desc_and_single_line_cover(self):
        from workflow.templates import posting_issues
        from workflow.cover_v2 import render_v2_cover
        from PIL import Image
        import tempfile, pathlib

        title = build_title("泰勒·斯威夫特", "Taylor Swift", "Cruel Summer", "残酷夏日", "时代巡演洛杉矶", "", title_mode="minimalist")
        self.assertEqual(title, "霉霉《Cruel Summer》")

        rec = {"标题": title, "简介": "", "标签": ["霉霉", "Taylor Swift"], "极简模式": True}
        self.assertEqual(posting_issues(rec), [])
        rec_normal = {"标题": title, "简介": "", "标签": ["霉霉", "Taylor Swift"]}
        self.assertTrue(any("200–2000" in x for x in posting_issues(rec_normal)))

        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "frame.jpg"
            Image.new("RGB", (1920, 1080), (40, 20, 60)).save(src)
            img, info = render_v2_cover(src, "Cruel Summer", "", size=(1920, 1080))
            self.assertIsNotNone(img)
            self.assertEqual(info["subtitle_size"], 0)
            self.assertGreater(info["title_size"], 80)

    def test_collab_extraction_clean_title_and_nickname_updates(self):
        from workflow.bili_title import extract_collab_metadata, strip_featured_from_title

        # 1. `ft.` in song title extracted to front artists & stripped from 《》 and cover line 1
        t1 = build_title("德雷克", "Drake", "Take Care ft. Rihanna", "", "MV", "MV")
        self.assertTrue(t1.startswith("公鸭&日日《Take Care》超清修复MV｜"))
        self.assertNotIn("ft. Rihanna》", t1)
        self.assertIn("Rihanna", t1)

        # 2. Duplicate `ft. Daft Punk ft. Daft Punk` stripped cleanly + 盆栽哥 -> 盆栽
        t2 = build_title("威肯", "The Weeknd", "Starboy ft. Daft Punk ft. Daft Punk", "", "MV", "MV")
        self.assertTrue(t2.startswith("盆栽&蠢朋克《Starboy》超清修复MV｜"))
        self.assertNotIn("盆栽哥", t2)
        self.assertNotIn("ft. Daft Punk》", t2)
        self.assertEqual(strip_featured_from_title("Starboy ft. Daft Punk ft. Daft Punk"), "Starboy")
        self.assertEqual(strip_featured_from_title("La La La (Brazil 2014) ft. Carlinhos Brown"), "La La La (Brazil 2014)")

        # 3. Chappell Roan -> 插排 (not 插排姐) + compact multi-word artist slug at the very end
        t3 = build_title("查佩尔·罗恩", "Chappell Roan", "Good Luck, Babe!", "", "Lollapalooza 2026", "Lollapalooza 2026", year="2026")
        self.assertIn("插排《Good Luck, Babe!》", t3)
        self.assertNotIn("插排姐", t3)
        self.assertTrue(t3.endswith("chappellroan"))

        # 4. 4-artist uncredited intro collab (Forever -> Drake, Kanye West, Lil Wayne, Eminem)
        meta = extract_collab_metadata(
            "Drake",
            "Forever",
            intro="《Forever》是2009年8月27日发行的一首嘻哈重磅合作曲，由Drake、Kanye West、Lil Wayne和Eminem四位说唱巨星联手演绎。",
            tags=["Drake", "Kanye West", "Lil Wayne", "Eminem"],
        )
        self.assertEqual(meta["artists"], ["Drake", "Kanye West", "Lil Wayne", "Eminem"])
        self.assertEqual(meta["artist_count"], 4)
        self.assertEqual(meta["artists_nicknames"], ["公鸭", "侃爷", "小韦恩", "姆爷"])
        t4 = build_title("", " & ".join(meta["artists"]), meta["clean_title"], "", "MV", "MV")
        self.assertTrue(t4.startswith("公鸭&侃爷&小韦恩&姆爷《Forever》超清修复MV｜"))
        self.assertTrue(t4.endswith("kanyewest lilwayne"))

        # 5. Regression: mismatched single artist_zh must NEVER duplicate onto guest artist (e.g. D12 & Eminem -> D12&姆爷, NOT 埃米纳姆&姆爷)
        t5 = build_title("埃米纳姆", "D12 & Eminem", "Fight Music", "", "愤怒管理巡演", "Anger Management Tour", year="2005")
        self.assertIn("D12&姆爷《Fight Music》", t5)
        self.assertNotIn("埃米纳姆&姆爷", t5)
        t6 = build_title("杜阿·利帕", "Maná & Dua Lipa", "Oye Mi Amor", "", "墨西哥站", "Live From Mexico", year="2025")
        self.assertIn("Maná&啪姐《Oye Mi Amor》", t6)
        self.assertNotIn("杜阿·利帕&啪姐", t6)
        self.assertTrue(t6.endswith("dualipa"))

        # 6. Regression: solo tour live performance must NOT inherit studio collab partner from intro text
        solo = extract_collab_metadata(
            "Ariana Grande",
            "Rain On Me",
            intro="这首歌是 Lady Gaga 和 Ariana Grande 合作的格莱美获奖单曲。",
            tags=["Ariana Grande", "Lady Gaga"],
            allow_intro_collab=False,
        )
        self.assertEqual(solo["artists"], ["Ariana Grande"])
        self.assertEqual(solo["artist_count"], 1)

        # 7. Compact multi-word artist slug unit contract
        from workflow.bili_title import compact_artist_slug
        self.assertEqual(compact_artist_slug("Chappell Roan"), "chappellroan")
        self.assertEqual(compact_artist_slug("Olivia Rodrigo"), "oliviarodrigo")
        self.assertEqual(compact_artist_slug("Dua Lipa"), "dualipa")
        self.assertEqual(compact_artist_slug("Ariana Grande"), "arianagrande")
        self.assertEqual(compact_artist_slug("The Weeknd"), "theweeknd")
        self.assertEqual(compact_artist_slug("Lana Del Rey"), "lanadelrey")
        self.assertEqual(compact_artist_slug("Beyoncé"), "")
        self.assertEqual(compact_artist_slug("Adele"), "")
        self.assertEqual(compact_artist_slug("OneRepublic"), "")
        self.assertEqual(compact_artist_slug("P!nk"), "")

    def test_trailing_year_normalized_to_front(self):
        from workflow.bili_title import _attach_year
        self.assertEqual(_attach_year("格莱美颁奖礼2017", "2017"), "2017格莱美颁奖礼")
        self.assertEqual(_attach_year("超级碗中场秀2022", ""), "2022超级碗中场秀")
        self.assertEqual(_attach_year("Live in LA, 2019", ""), "2019 Live in LA")
        self.assertEqual(_attach_year("Billboard Music Awards 2017", ""), "2017 Billboard Music Awards")
        self.assertEqual(_attach_year("Dear Class of 2020", ""), "Dear Class of 2020")
        self.assertEqual(_attach_year("2017格莱美颁奖礼", "2017"), "2017格莱美颁奖礼")


if __name__ == "__main__":
    unittest.main()
