"""Regression tests for sentence-level deletion of red-line terms in AI-generated `简介`."""

import tempfile
import unittest
from pathlib import Path

from workflow.compliance import check_post, sanitize_intro_text
from workflow.live.paths import write_json


class ComplianceIntroSanitizerTests(unittest.TestCase):
    def test_sanitize_intro_text_deletes_redline_sentences_cleanly_without_padding(self):
        s1 = "这是合成器流行代表作。歌词暗示对方就像毒品一样让他上瘾，难以自拔。整首歌节奏推进极强。"
        out1 = sanitize_intro_text(s1)
        self.assertNotIn("毒品", out1)
        self.assertEqual(out1, "这是合成器流行代表作。整首歌节奏推进极强。")

        s2 = "歌曲节奏明快。\n\n许多评论家认为歌词暗指可卡因等毒品。\n\n舞台灯光极具张力。"
        out2 = sanitize_intro_text(s2)
        self.assertNotIn("可卡因", out2)
        self.assertNotIn("毒品", out2)
        self.assertEqual(out2, "歌曲节奏明快。\n\n舞台灯光极具张力。")

        s3 = "前奏氛围克制。歌词表达了抑郁和自杀倾向，以及卷大麻的桥段。副歌爆发力十足。"
        out3 = sanitize_intro_text(s3)
        self.assertNotIn("自杀", out3)
        self.assertNotIn("大麻", out3)
        self.assertEqual(out3, "前奏氛围克制。副歌爆发力十足。")

    def test_check_post_auto_deletes_intro_only_hit_but_keeps_real_subtitle_blocks(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "post").mkdir()
            (d / "subs").mkdir()
            write_json(d / "song.json", {"artist": "The Weeknd", "title": "Blinding Lights"})
            bu = {
                "标题": "【2024圣保罗演唱会】盆栽《Blinding Lights》超清现场｜The Weeknd 威肯",
                "标签": ["The Weeknd", "音乐分享官"],
                "简介": "这首歌充满80年代合成器张力。这段歌词暗示对方就像毒品一样让他上瘾。现场气氛极佳。",
                "简介字符数": 43,
            }
            write_json(d / "post/bili_upload.json", bu)
            (d / "subs/lyrics_poetic.ass").write_text(
                "Dialogue: 0,0:00:10.00,0:00:14.00,Default,,0,0,0,,I said ooh I'm blinded by the lights\n",
                encoding="utf-8",
            )
            rep = check_post(d, bu, persist=True)
            self.assertEqual(rep["level"], "pass")
            self.assertEqual(bu["简介"], "这首歌充满80年代合成器张力。现场气氛极佳。")

            # Genuine hard red-line term inside actual subtitles must STILL be blocked!
            (d / "subs/lyrics_poetic.ass").write_text(
                "Dialogue: 0,0:00:10.00,0:00:14.00,Default,,0,0,0,,Doing cocaine all night long\n",
                encoding="utf-8",
            )
            rep2 = check_post(d, bu, persist=True)
            self.assertEqual(rep2["level"], "block")


if __name__ == "__main__":
    unittest.main()
