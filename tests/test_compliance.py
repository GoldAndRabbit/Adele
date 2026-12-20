"""Regression tests for Bilibili compliance dual-gate audit, upload circuit-breaker, and UI override."""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from workflow import compliance
from workflow.live import stages
from workflow.live.paths import Concert, write_json
from post_bili import post_list


class ComplianceTests(unittest.TestCase):
    def test_text_rules_grade_hard_redlines_review_and_clean(self):
        hard = compliance.scan_text_rules({
            "title": "Rihanna S&M 虐恋",
            "tags": "BDSM S&M",
            "desc": "歌曲大胆唱出BDSM文化，锁链和皮鞭",
        })
        self.assertEqual(hard["level"], "block")
        self.assertIn("sexual", hard["categories"])

        drugs = compliance.scan_text_rules({
            "title": "Rihanna What's My Name?",
            "tags": "Rihanna 流行",
            "desc": "歌词提到了大麻与街头派对氛围。",
        })
        self.assertEqual(drugs["level"], "block")
        self.assertIn("drugs", drugs["categories"])

        gun = compliance.scan_text_rules({
            "title": "Rihanna Man Down",
            "tags": "Rihanna 雷鬼",
            "lyrics": "Oh mama mama mama I just shot a man down, I pulled out that gun.",
        })
        self.assertEqual(gun["level"], "block")
        self.assertIn("violence", gun["categories"])

        casual_pop = compliance.scan_text_rules({
            "title": "Dua Lipa IDGAF",
            "tags": "Dua Lipa 流行",
            "lyrics": "So I cut you off, I don't give a fuck.",
        })
        self.assertEqual(casual_pop["level"], "pass")

        dense_profanity = compliance.scan_text_rules({
            "title": "Demo Rap",
            "tags": "Rap",
            "lyrics": "\n".join(["fuck this bitch"] * 15),
        })
        self.assertEqual(dense_profanity["level"], "review")
        self.assertIn("profanity", dense_profanity["categories"])

        clean = compliance.scan_text_rules({
            "title": "Adele Hello 你好",
            "tags": "Adele 欧美现场",
            "desc": "这首抒情流行曲讲述多年后致电旧友的释怀与思念。",
            "lyrics": "Hello from the other side, I must have called a thousand times.",
        })
        self.assertEqual(clean["level"], "pass")
        self.assertEqual(clean["points"], [])

    def test_visual_policy_escalates_drug_and_gore_scenes_to_block(self):
        escalated = compliance.apply_visual_policy({
            "level": "review",
            "categories": ["sexual"],
            "points": ["[03:17] #9 出现男女主角近距离面部接触并伴有明显烟雾缭绕的画面，存在疑似吸食大麻/烟草的擦边风险"],
            "summary": "疑似吸食大麻烟雾镜头",
        })
        self.assertEqual(escalated["level"], "block")
        self.assertIn("drugs", escalated["categories"])

        non_escalated = compliance.apply_visual_policy({
            "level": "review",
            "categories": ["sexual"],
            "points": ["[01:10] #4 泳装特写，未见吸毒或血腥画面"],
            "summary": "泳装特写",
        })
        self.assertEqual(non_escalated["level"], "review")

    def test_timestamp_annotations_cover_all_frames_quotes_and_desc_links(self):
        fmap = {5: "01:12", 9: "02:20", 11: "03:05"}
        annotated = compliance._annotate_frame_timestamps(
            ["#5、#9、#11 出现高危舞蹈画面"], fmap
        )
        self.assertEqual(annotated, ["[01:12] #5、[02:20] #9、[03:05] #11 出现高危舞蹈画面"])

        ass = (
            "Dialogue: 0,0:01:25.00,0:01:29.00,Default,,0,0,0,,Lying on the floor\\N倒在地板上\n"
            "Dialogue: 0,0:02:10.00,0:02:14.00,Default,,0,0,0,,Can you get it up?\\N你行不行\n"
        )
        quoted = compliance._annotate_quote_timestamps(
            ['歌词包含性暗示，如“Can you get it up?”'], ass
        )
        self.assertTrue(quoted[0].startswith("[02:10] "))

        desc_hit = compliance.scan_text_rules({
            "title": "Demo Song",
            "desc": '段落一正常。\n\n“Lying on the floor”暗示紧抓解药——可能是自残或逃避行为。',
            "subtitles": ass,
        })
        self.assertEqual(desc_hit["level"], "block")
        self.assertTrue(any("[01:25]" in p for p in desc_hit["points"]))

    def test_visual_audit_ollama_short_circuits_on_sheet1_block(self):
        fake_sheets = [
            (b"sheet1-jpg", {1: "00:10", 2: "00:25"}),
            (b"sheet2-jpg", {13: "02:10", 14: "02:25"}),
        ]
        calls = []

        def fake_ollama(system, prompt, image_bytes, **kwargs):
            calls.append(image_bytes)
            return {
                "level": "review",
                "categories": ["drugs"],
                "points": ["#2 出现疑似吸食大麻烟雾特写"],
                "summary": "疑似吸食大麻",
            }

        with patch.object(compliance, "extract_contact_sheets", return_value=(fake_sheets, {1: "00:10", 2: "00:25", 13: "02:10", 14: "02:25"})), \
                patch.object(compliance, "_ollama_vision_json", side_effect=fake_ollama):
            res = compliance.visual_audit("/tmp/demo.mp4", None, "Demo", "Artist", backend="ollama", model="qwen2.5vl:7b", frames=24)
        self.assertEqual(res["level"], "block")
        self.assertEqual(len(calls), 1)
        self.assertEqual(res["backend"], "ollama")
        self.assertTrue(res["points"][0].startswith("[00:25] #2"))

    def test_upload_errors_block_and_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            compliance.check_post(d, {
                "标题": "Rihanna S&M 虐恋",
                "标签": ["BDSM", "S&M"],
                "简介": "探讨BDSM与虐恋文化",
            }, use_llm=False, persist=True)
            errs = compliance.upload_compliance_errors(d)
            self.assertTrue(errs and "BLOCK" in errs[0])

            compliance.check_post(d, {
                "标题": "Adele Hello 你好",
                "标签": ["Adele", "欧美现场"],
                "简介": "一首温暖抒情的流行经典。",
            }, use_llm=False, persist=True)
            self.assertEqual(compliance.upload_compliance_errors(d), [])

    def test_post_list_circuit_breaks_on_137001_without_retrying(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "logs").mkdir()
            calls = []

            def fake_run(cmd, cwd=None):
                calls.append(cmd)
                (d / "logs/publish_20261209_001014.log").write_text(
                    'ResponseData { code: 137001, data: None, message: "账号封禁中，无法完成操作" }'
                )
                return SimpleNamespace(returncode=1)

            with patch.object(post_list, "current_receipt", return_value=None):
                outcome = post_list.post_one(d, run=fake_run, sleep=lambda _: self.fail("should not sleep"))
            self.assertEqual(outcome, post_list.ACCOUNT_BANNED)
            self.assertEqual(len(calls), 1)

    def test_subtitles_gate_stops_blocked_song_before_audio_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c = Concert("demo")
            c.dir = root / "demo"
            c.songs = c.dir / "songs"
            c.songs.mkdir(parents=True)
            src = c.dir / "source.mp4"
            src.write_bytes(b"video")
            write_json(c.info, {"source_file": str(src), "artist": "Rihanna"})
            item = {"idx": 1, "name": "sm", "title": "S&M", "artist": "Rihanna", "kind": "song"}
            write_json(c.setlist, {"items": [item]})
            d = c.song_dir(item)
            d.mkdir()
            write_json(d / "song.json", {"slice": [0, 10], "source_file": str(src)})
            (d / "lyrics.txt").write_text("Sticks and stones may break my bones, chains and whips excite me\n")

            def fake_pre(concert, it):
                (d / "reports").mkdir(exist_ok=True)
                write_json(d / compliance.PRE_REPORT, {
                    "policy_version": compliance.POLICY_VERSION,
                    "stage": "pre",
                    "level": "block",
                    "categories": ["sexual"],
                    "points": ["高危 BDSM 内容"],
                    "summary": "高危拦截",
                })

            with patch.object(stages, "ensure_selection", return_value={"source": str(src), "slice": [0, 10]}), \
                    patch.object(compliance, "audit_before_subtitles_enabled", return_value=True), \
                    patch.object(compliance, "check_pre", side_effect=fake_pre), \
                    patch("workflow.preparation.prepare_audio", side_effect=AssertionError("should not prepare audio")), \
                    patch("workflow.song.run.run_song", side_effect=AssertionError("should not run_song")):
                res = stages.subtitles(c, item, {}, "local")
            self.assertEqual(res["status"], "waiting_for_review")
            self.assertEqual(res["compliance"]["effective_level"], "block")

    def test_blocked_artist_linkin_park_is_hard_blocked_everywhere(self):
        self.assertTrue(compliance.is_blocked_artist("Linkin Park"))
        self.assertTrue(compliance.is_blocked_artist("林肯公园 What I've Done"))
        self.assertFalse(compliance.is_blocked_artist("Ariana Grande"))

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            write_json(d / "song.json", {"artist": "Linkin Park", "title": "Numb"})
            post = compliance.check_post(d, {
                "标题": "Linkin Park 林肯公园 Numb MV",
                "标签": ["Linkin Park", "欧美现场"],
                "简介": "一首经典摇滚歌曲。",
            }, use_llm=False, persist=True)
            self.assertEqual(post["level"], "block")
            errs = compliance.upload_compliance_errors(d, {"title": "Linkin Park Numb", "video": "demo.mp4"})
            self.assertTrue(errs and "黑名单" in errs[0])

    def test_visual_policy_escalates_political_war_riot_and_catastrophe(self):
        war = compliance.apply_visual_policy({
            "level": "review",
            "categories": [],
            "points": ["[03:12] #19 出现黑白历史档案中的集中营铁丝网与核爆蘑菇云闪切画面"],
            "summary": "历史灾难新闻闪切",
        })
        self.assertEqual(war["level"], "block")
        self.assertIn("sensitive", war["categories"])

        riot = compliance.apply_visual_policy({
            "level": "review",
            "categories": [],
            "points": ["[02:10] #12 出现街头骚乱人群与防毒面具烟雾场面"],
            "summary": "街头骚乱画面",
        })
        self.assertEqual(riot["level"], "block")
        self.assertIn("sensitive", riot["categories"])

    def test_upload_errors_fail_closed_when_visual_level_unchecked(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "reports").mkdir()
            write_json(d / compliance.PRE_REPORT, {
                "policy_version": "bili-compliance-v2",
                "stage": "pre",
                "level": "pass",
                "visual_level": "unchecked",
                "text_level": "pass",
                "categories": [],
                "points": [],
                "summary": "合规风险初筛通过",
            })
            errs = compliance.upload_compliance_errors(d, {"title": "Adele Hello", "video": "demo.mp4"})
            self.assertTrue(errs and "visual_level=unchecked" in errs[0])

            # Passing v3 with visual_level='pass' clears the upload gate
            write_json(d / compliance.PRE_REPORT, {
                "policy_version": compliance.POLICY_VERSION,
                "stage": "pre",
                "level": "pass",
                "visual_level": "pass",
                "text_level": "pass",
                "categories": [],
                "points": [],
                "summary": "通过",
            })
            self.assertEqual(compliance.upload_compliance_errors(d, {"title": "Adele Hello", "video": "demo.mp4"}), [])


if __name__ == "__main__":
    unittest.main()
