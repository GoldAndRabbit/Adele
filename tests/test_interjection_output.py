from pathlib import Path
import tempfile
import unittest

from workflow.live.paths import write_json
from workflow.song.song_translation_workflow import finalize, cleanup_interjection_units
from workflow.translate_ass import strip_interjections, is_interjection_line


class InterjectionOutputTests(unittest.TestCase):
    def test_cached_lyric_type_cannot_leak_chinese_vocalizations_to_any_output(self):
        with tempfile.TemporaryDirectory() as temp:
            unit = {'orig': 'Oh-oh-oh-oh-oh, oh-oh-oh-oh, oh-oh-oh', 'type': '歌词',
                    'v1': '哦哦哦', 'v2': '哦哦哦', 'v3': '啊啊啊'}
            got = finalize(Path(temp), [unit])[0]
        self.assertEqual(got['type'], '语气词')
        for key in ['v1', 'v2_final', 'v3_final']:
            self.assertEqual(got[key], '')

    def test_parenthetical_filler_is_removed_but_meaningful_lyric_is_kept(self):
        src = 'We could write a bad romance (oh-oh-oh-oh-oh)'
        self.assertEqual(strip_interjections(src, '我们可以谱写坏浪漫（哦哦哦哦哦）'), '我们可以谱写坏浪漫')

    def test_quoted_greeting_and_normal_lyrics_are_preserved(self):
        self.assertEqual(strip_interjections('"Hey," and I said, "Hey"', '嘿，我说，嘿'), '嘿，我说，嘿')
        self.assertEqual(strip_interjections('Only you can stop the wedding', '只有你能叫停婚礼'), '只有你能叫停婚礼')

    def test_stretched_and_repeated_vocables_but_not_names(self):
        for text in ['Oooh', 'Ah-h-h-h', 'Woooo Oohhh', 'Ra-ra, ah-ah-ah', 'Hm, hm, hm']:
            self.assertTrue(is_interjection_line(text), text)
            self.assertEqual(strip_interjections(text, '哼唱'), '')
        for text in ['Ra', 'Ra is the name', 'Only you', 'Mi amor']:
            self.assertFalse(is_interjection_line(text), text)

    def test_filler_removal_cleans_its_punctuation_only(self):
        cases = [('I like it (hey, hey)', '我喜欢（嘿，嘿）', '我喜欢'),
                 ('I like it (hey, I love it)', '我喜欢（嘿，我爱）', '我喜欢（我爱）'),
                 ('Hey! I like it', '嘿！我喜欢', '我喜欢'),
                 ('Oh I like it', '嗯？哦，我喜欢', '我喜欢'),
                 ('It is nice, mmm', '真好，嗯', '真好'),
                 ('Everything na-na-na', '一切，呐-呐-呐，', '一切'),
                 ('Well, I will stay', '嗯，我会留下', '我会留下'),
                 ('Well, I will stay', '好吧，我会留下', '好吧，我会留下'),
                 ('I am well', '我很好', '我很好'),
                 ('No calor, io, io, io', '不热，咿喔咿喔', '不热'),
                 ('Io ti amo', '我爱你，啊', '我爱你，啊'),
                 ('Mi amore yah', '我的爱，耶', '我的爱'),
                 ('Oh God', '天啊，', '天啊，'),
                 ('En la calle', '在街上，', '在街上，')]
        for src, zh, expected in cases:
            self.assertEqual(strip_interjections(src, zh), expected, src)

    def test_speech_and_manual_override_survive_normal_finalization(self):
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            write_json(d / 'zh_fixed.json', {'Oh': '人工语义'})
            units = [{'orig': 'Oh', 'type': '歌词', 'v1': '哦', 'v2': '哦', 'v3': '啊'},
                     {'orig': 'Yeah', 'type': '讲话', 'v1': '是的', 'v2': '是的', 'v3': '是的'}]
            result = finalize(d, units)
            self.assertEqual(result[0]['v2_final'], '人工语义')
            self.assertEqual(result[1]['v2_final'], '是的')
            self.assertEqual(result[1]['type'], '讲话')

    def test_historical_cleanup_never_replaces_finals_with_raw_model_text(self):
        with tempfile.TemporaryDirectory() as temp:
            units = [{'orig': 'Oh I like it', 'type': '歌词', 'v1': '哦，我喜欢',
                      'v2': '另一个原始版本', 'v3': '诗意原始版本', 'v2_final': '哦，我钟情于它',
                      'v3_final': '我心所向', 'start': 123, 'end': 456},
                     {'orig': 'Oh', 'type': '歌词', 'locked': True, 'v2_final': '人工定稿'},
                     {'orig': 'Yeah', 'type': '讲话', 'v2_final': '是的'}]
            result = cleanup_interjection_units(Path(temp), units)
            self.assertEqual(result[0]['v2_final'], '我钟情于它')
            self.assertEqual(result[0]['v2'], '另一个原始版本')
            self.assertEqual(result[0]['v3_final'], '我心所向')
            self.assertEqual((result[0]['start'], result[0]['end']), (123, 456))
            self.assertEqual(result[1]['v2_final'], '人工定稿')
            self.assertEqual(result[2]['v2_final'], '是的')
