import unittest
from workflow.bili_title import build_title, posting_artist, title_events

class TitleBudgetTest(unittest.TestCase):
    def test_template_order_with_nickname_and_chinese_name_both_present(self):
        # 昵称 / 歌手英文名 / 歌手中文名 / 英文歌名 / 中文歌名 / 英文演出信息 / 中文演出信息 / 关键词
        self.assertEqual(
            build_title('嘎嘎小姐', 'Lady Gaga', 'Alice', '爱丽丝', '洛杉矶道奇球场', 'Chromatica Ball'),
            '嘎嘎 Lady Gaga 嘎嘎小姐 Alice 爱丽丝 Chromatica Ball 洛杉矶道奇球场 欧美现场 Billboard Grammy 中英字幕')
        # 登记的昵称里混着旧写法「嘎嘎小姐」时，只有与中文名完全相同的那个算重复
        self.assertEqual(
            build_title('嘎嘎小姐', 'Lady Gaga', 'Judas', '犹大', '', 'Coachella',
                        nicknames=['嘎嘎小姐', '嘎嘎'], limit=None).split(' 欧美现场')[0],
            '嘎嘎 Lady Gaga 嘎嘎小姐 Judas 犹大 Coachella')

    def test_registered_chinese_credit_survives_english_model_placeholder(self):
        info = {'artist':'Chappell Roan', 'artist_zh':'查普尔·罗恩'}
        cast = {'artist':'Chappell Roan', 'artist_zh':'Chappell Roan'}
        zh, en = posting_artist(cast, info)
        self.assertEqual(build_title(zh, en, 'Kaleidoscope', '万花筒', '', 'Lowlands Festival'),
                         'Chappell Roan 查普尔·罗恩 Kaleidoscope 万花筒 Lowlands Festival 欧美现场 Billboard Grammy')

    def test_guest_does_not_inherit_headliner_chinese_credit(self):
        info = {'artist':'Chappell Roan', 'artist_zh':'查普尔·罗恩'}
        self.assertEqual(posting_artist({'artist':'Guest', 'artist_zh':'Guest'}, info), ('Guest','Guest'))
        self.assertEqual(posting_artist({'artist':'Chappell Roan', 'artist_zh':'人工署名'}, info),
                         ('人工署名','Chappell Roan'))

    def test_requested_order(self):
        self.assertEqual(
            build_title('洛德','Lorde','Royals','皇室','格莱美','Grammy'),
            '神婆 洛奶 Lorde 洛德 Royals 皇室 Grammy 格莱美 欧美现场 Billboard Grammy 中英字幕')

    def test_keywords_only_use_the_room_left_after_all_fields(self):
        args=('阿黛尔','Adele','Send My Love','致你的新恋人','伦敦现场','An Audience with Adele')
        full=build_title(*args,limit=None)
        title = build_title(*args)
        self.assertEqual(full, '阿呆 Adele 阿黛尔 Send My Love 致你的新恋人 An Audience with Adele 伦敦现场 欧美现场 Billboard Grammy 中英字幕')
        self.assertTrue(full.startswith(title + " "))
        self.assertTrue(title.endswith(("Billboard", "Grammy", "欧美现场")))
        self.assertLessEqual(len(title), 80)
        # 关键词整项从末尾去掉：再多放下一项就超过 80
        remaining = full[len(title):].strip()
        self.assertGreater(len(title) + 1 + len(remaining.split()[0]), 80)

    def test_fields_that_fill_the_budget_leave_no_keyword(self):
        title = build_title('阿黛尔','Adele','Send My Love (To Your New Lover)','致你的新恋人','伦敦现场','An Audience with Adele')
        self.assertEqual(len(title), 80)
        self.assertEqual(title, '阿呆 Adele 阿黛尔 Send My Love (To Your New Lover) 致你的新恋人 An Audience with Adele 伦敦现场')

    def test_disturbed_chinese_credit(self):
        title=build_title('Disturbed','Disturbed','The Sound Of Silence','寂静之声','','CONAN')
        self.assertEqual(title,'Disturbed 骚动乐团 The Sound Of Silence 寂静之声 CONAN 欧美现场 Billboard Grammy 中英字幕')

    def test_missing_fields_do_not_leave_placeholders(self):
        self.assertEqual(build_title('', 'New Artist', 'Song', '', '', ''),
                         'New Artist Song 欧美现场 Billboard Grammy 中英字幕')

    def test_medley_compacts_performers_and_keeps_complete_first_song(self):
        title = build_title(
            "史蒂维·旺德、安妮·蓝妮克丝、温迪与莉萨",
            "Stevie Wonder & Annie Lennox & Wendy & Lisa",
            "For Once in My Life / The Best Is Yet to Come / Nothing Compares 2 U / Ain't No Sunshine",
            "骄傲的玛丽号", "2024年第66届格莱美颁奖典礼", "66th Annual Grammy Awards")
        self.assertTrue(title.startswith("Stevie Wonder等 史蒂维·旺德等 For Once in My Life等串烧"))
        self.assertLessEqual(len(title), 80)
        self.assertNotIn("Annie Lennox", title)
        self.assertNotIn(" / ", title)
        self.assertIn("2024年第66届格莱美颁奖典礼", title)

    def test_medley_uses_the_same_space_separated_field_order_as_a_single(self):
        self.assertEqual(
            build_title('洛德', 'Lorde', 'Royals / Team', '贵族 / 团队', '', 'Grammy', limit=None),
            '神婆 洛奶 Lorde 洛德 Royals等串烧 贵族等串烧 Grammy 欧美现场 Billboard Grammy 中英字幕')

    def test_mixed_artist_credit_does_not_repeat_english_name_or_nickname(self):
        title = build_title('火星哥 Bruno Mars & 红辣椒乐队',
                            'Bruno Mars & Red Hot Chili Peppers', 'Song', '歌', '', '', limit=None)
        self.assertTrue(title.startswith('Bruno Mars等 火星哥等 Song'))
        self.assertEqual(title.count('火星哥'), 1)
        self.assertEqual(title.count('Bruno Mars'), 1)

    def test_song_punctuation_is_preserved_without_inserting_a_separator(self):
        self.assertTrue(build_title('德瑞博士', 'Dr. Dre', 'Still D.R.E.', '', '', '').startswith(
            'Dr. Dre 德瑞博士 Still D.R.E.'))

    def test_letter_named_groups_keep_their_identity_in_chinese_credits(self):
        self.assertTrue(build_title('U2乐队', 'U2', 'Atomic City', '原子城', '', '').startswith('U2 U2乐队 Atomic City'))
        self.assertTrue(build_title('HKT48组合', 'HKT48', 'Song', '歌', '', '').startswith('HKT48 HKT48组合 Song'))

    def test_ampersand_inside_band_name_is_not_a_guest_separator(self):
        title = build_title('蒙福之子乐团', 'Mumford & Sons', 'I Will Wait', '我会等你', '', '')
        self.assertTrue(title.startswith('Mumford & Sons 蒙福之子乐团 I Will Wait'))
        self.assertNotIn('等', title.split(' I Will Wait')[0])

    def test_oversized_lead_is_rejected_instead_of_dropping_the_song(self):
        with self.assertRaises(ValueError):
            build_title('歌手', 'Artist', 'Very Long Song ' * 10, '', '', '')

    def test_drop_order_when_fields_alone_are_too_long(self):
        # 中文歌手名称先去（还有昵称），其次英文演出信息（还有中文演出信息），再中文歌名，最后昵称
        args = ('嘎嘎小姐', 'Lady Gaga', 'How Bad Do U Want Me', '到底多想要我',
                '科切拉音乐节2025', 'Coachella Valley Music and Arts Festival')
        self.assertEqual(build_title(*args),
                         '嘎嘎 Lady Gaga How Bad Do U Want Me 到底多想要我 科切拉音乐节2025 欧美现场 Billboard Grammy 中英字幕')
        long_song = ('嘎嘎小姐', 'Lady Gaga', 'A Very Long Song Name Indeed Number One', '一首很长很长的歌名',
                     '科切拉音乐节2025', 'Coachella Valley Music and Arts Festival')
        title = build_title(*long_song, limit=64)
        self.assertEqual(title, '嘎嘎 Lady Gaga A Very Long Song Name Indeed Number One 科切拉音乐节2025')
        # 还有昵称时中文歌手名称已经去掉，昵称不能再去：装不下就要求人工处理，不静默丢掉歌手称呼
        with self.assertRaises(ValueError):
            build_title(*long_song, limit=62)

    def test_chinese_artist_is_kept_when_there_is_no_nickname(self):
        title = build_title('共和时代', 'OneRepublic', 'Counting Stars', '数星星',
                            '马里布之夜', 'One Night in Malibu Special Edition Concert Film', limit=70)
        self.assertTrue(title.startswith('OneRepublic 共和时代 Counting Stars 数星星 马里布之夜'))
        self.assertNotIn('Special Edition', title)
        self.assertLessEqual(len(title), 70)

    def test_english_event_is_kept_when_it_is_the_only_one(self):
        title = build_title('洛德', 'Lorde', 'Green Light', '绿灯', '', 'iHeartRadio Music Festival 2017')
        self.assertIn('iHeartRadio Music Festival 2017', title)
        self.assertLessEqual(len(title), 80)

    def test_tiny_desk_medley_keeps_chinese_event_and_drops_english_event_and_artist_name(self):
        title = build_title('奥利维亚·罗德里戈', 'Olivia Rodrigo',
                            'Love Is Embarrassing / Vampire / Lacy / Making The Bed',
                            '爱情真丢人 / 吸血鬼 / 莱西 / 自作自受',
                            'Tiny Desk 音乐会 2023', 'Tiny Desk Concert 2023')
        self.assertEqual(title, '娅娅 Olivia Rodrigo Love Is Embarrassing等串烧 爱情真丢人等串烧 Tiny Desk 音乐会 2023 欧美现场')
        self.assertLessEqual(len(title), 80)

    def test_unfittable_event_requires_review_instead_of_being_dropped(self):
        with self.assertRaisesRegex(ValueError, '演出简称'):
            build_title('歌手', 'Artist', 'Complete song name', '歌名', '', 'Complete event name ' * 8)

    def test_full_show_does_not_repeat_event_already_in_translation(self):
        title = build_title('嘎嘎小姐', 'Lady Gaga', 'Super Bowl LI Halftime Show',
                            '2017超级碗中场秀', '2017超级碗中场秀', 'Super Bowl LI Halftime Show 2017')
        self.assertEqual(title.count('Super Bowl'), 1)
        self.assertEqual(title.count('2017超级碗中场秀'), 1)

    def test_full_show_recognizes_year_before_or_after_event_name(self):
        title = build_title('碧昂丝等', 'Beyoncé & Destiny\'s Child', 'Super Bowl XLVII Halftime Show',
                            '2013超级碗中场秀', '超级碗中场秀2013', 'Super Bowl XLVIIl Halftime Show 2013')
        self.assertEqual(title.count('超级碗中场秀'), 1)
        self.assertIn('2013超级碗中场秀', title)

    def test_screenshot_keywords_are_not_cut_into_fragments(self):
        title = build_title("洛德", "Lorde", "Green Light", "绿灯", "",
                            "iHeartRadio Music Festival 2017")
        self.assertTrue(title.endswith("Billboard"))
        self.assertLessEqual(len(title), 80)
        full = build_title("洛德", "Lorde", "Green Light", "绿灯", "",
                           "iHeartRadio Music Festival 2017", limit=None)
        self.assertGreater(len(title + " Grammy"), 80)
        self.assertTrue(full.startswith(title))

    def test_collaboration_uses_first_performer_without_calling_it_a_medley(self):
        title = build_title(
            "斯坦利·克拉克 & 奇克·科里亚 & 肯尼·加勒特",
            "Stanley Clarke & Chick Corea & Kenny Garrett",
            "Take Five", "", "2013年第55届格莱美", "55th Annual Grammy Awards")
        self.assertTrue(title.startswith("Stanley Clarke等 斯坦利·克拉克等 Take Five"))
        self.assertNotIn("Chick", title)
        self.assertNotIn("奇克", title)
        self.assertNotIn("串烧", title)
        self.assertLessEqual(len(title), 80)


class TitleEventsTest(unittest.TestCase):
    def test_english_name_and_registered_cover_short_are_the_two_event_fields(self):
        info = {'title_en': 'Gaga Chromatica Ball', 'title_en_short': 'Chromatica Ball', 'cover_event_short': '洛杉矶道奇球场'}
        self.assertEqual(title_events(info, {}), ('Chromatica Ball', '洛杉矶道奇球场'))

    def test_legacy_single_event_goes_to_the_language_it_is_written_in(self):
        self.assertEqual(title_events({'bili_title_event': '2023洛杉矶加长版', 'title_en_short': 'Eras Tour'}, {}),
                         ('Eras Tour', '2023洛杉矶加长版'))
        info = {'bili_title_event': 'MAYHEM on the Beach', 'bili_title_use_cover_event': True,
                'cover_copy': {'event_short': '巴西里约海滩'}}
        self.assertEqual(title_events(info, {}), ('MAYHEM on the Beach', '巴西里约海滩'))

    def test_explicit_event_fields_win(self):
        info = {'bili_title_event_en': 'Eras Tour', 'bili_title_event_zh': '2023洛杉矶加长版',
                'title_en': 'ignored', 'cover_event_short': 'ignored'}
        self.assertEqual(title_events(info, {}), ('Eras Tour', '2023洛杉矶加长版'))

    def test_cover_event_is_required_when_the_title_uses_it(self):
        with self.assertRaises(ValueError):
            title_events({'bili_title_use_cover_event': True, 'title_en': 'X'}, {})

    def test_chinese_title_is_only_the_last_resort(self):
        self.assertEqual(title_events({'title_zh': '夏奇拉马德里演唱会2026'}, {}), ('', '夏奇拉马德里演唱会2026'))
