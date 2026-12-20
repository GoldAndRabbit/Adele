import subprocess
import sys
from datetime import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from post_bili import rating_danmaku as danmaku
from post_bili import rating_danmaku_queue as queue
from post_bili.receipt import save_new_receipt
from post_bili.upload import POSTING_RATE_LIMIT_EXIT, POSTING_RATE_LIMIT_REST, submit
from workflow.live.paths import read_json, write_json


class RatingQueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.song = self.root / "song"
        (self.song / "post").mkdir(parents=True)
        self.receipt = {"bvid": "BV1234567890", "aid": 17, "dtime": 5000}
        queue_dir = patch.object(queue, "QUEUE", self.root / "queue")
        queue_dir.start()
        self.addCleanup(queue_dir.stop)
        pacing = patch("post_bili.upload.POSTING_STATE", self.root / "pacing.json")
        pacing.start()
        self.addCleanup(pacing.stop)

    def test_new_receipt_queues_one_scheduled_job_and_keeps_existing_progress(self):
        with patch.object(queue, "wake") as wake:
            save_new_receipt(self.song, self.receipt)
        wake.assert_called_once()
        file = self.root / "queue/BV1234567890.json"
        job = read_json(file)
        self.assertEqual(job["next_at"], 5000)
        self.assertIn(job["start"], range(15, 46))
        self.assertIn(job["vote"]["start"], range(45, 71))
        self.assertEqual(len(job["vote"]["options"]), 2)
        self.assertTrue(all(danmaku.bili_units(opt) <= 6 for opt in job["vote"]["options"]))
        self.assertTrue(job["vote"]["sync_comment"])
        self.assertIn(job["guide"]["start"], range(105, 116))
        self.assertEqual(job["guide"]["style"], "follow")
        self.assertEqual(job["guide"]["fallback_countdown"], 30)
        self.assertEqual(read_json(self.song / "post/publish.json"), self.receipt)
        write_json(file, {**job, "result": {
            "status": "verified",
            "rating": {"status": "verified"},
            "vote": {"status": "verified"},
            "guide": {"status": "verified"},
        }})
        self.assertEqual(queue.enqueue({"aid": 17, "bvid": "BV1234567890"}), file)
        self.assertEqual(queue.pending_jobs(), [])

    def test_rating_failure_preserves_upload_receipt(self):
        with patch.object(queue, "enqueue", side_effect=OSError), patch.object(queue, "wake") as wake:
            save_new_receipt(self.song, self.receipt)
        wake.assert_not_called()
        self.assertEqual(read_json(self.song / "post/publish.json"), self.receipt)

    def test_successful_upload_wakes_queue_after_receipt_is_saved(self):
        def confirm_handoff():
            self.assertEqual(read_json(self.song / "post/publish.json")["bvid"], self.receipt["bvid"])
            self.assertEqual(queue.pending_jobs()[0][2]["aid"], self.receipt["aid"])

        command = [sys.executable, "-c", 'print("BV1234567890 aid: 17")']
        with patch("post_bili.receipt.video_identity", return_value={}), patch.object(queue, "wake", side_effect=confirm_handoff) as wake:
            submit(self.song, {"video": "test.mp4"}, command)
        wake.assert_called_once()

    def test_unsuccessful_upload_never_enqueues(self):
        command = [sys.executable, "-c", 'print("BV1234567890 aid: 17"); raise SystemExit(1)']
        with patch("post_bili.receipt.video_identity", return_value={}), patch.object(queue, "wake") as wake:
            with self.assertRaises(SystemExit):
                submit(self.song, {"video": "test.mp4"}, command)
        wake.assert_not_called()
        self.assertFalse(queue.QUEUE.exists())

    def test_posting_adds_five_minutes_after_every_sixth_attempt(self):
        now = [1000]
        posted = []

        def advance(seconds):
            now[0] += seconds

        draws = []

        def draw(low, high):
            draws.append((low, high))
            return high if len(draws) % 2 else low

        with patch("post_bili.upload.random.randint", side_effect=draw), \
             patch("post_bili.upload.time.time", side_effect=lambda: now[0]), \
             patch("post_bili.upload.time.sleep", side_effect=advance), \
             patch("post_bili.upload.submit_video", side_effect=lambda *_: posted.append(now[0])):
            for _ in range(7):
                submit(self.song, {}, [])
        self.assertEqual(draws, [(480, 600)] * 5 + [(780, 900), (480, 600)])
        self.assertEqual(posted, [1000, 1600, 2080, 2680, 3160, 3760, 4540])
        self.assertEqual(read_json(self.root / "pacing.json")["group_progress"], 1)

    def test_posting_has_no_daily_cap(self):
        now = [datetime(2026, 11, 25, 9, 0).timestamp()]
        with patch("post_bili.upload.time.time", side_effect=lambda: now[0]), \
             patch("post_bili.upload.time.sleep", side_effect=lambda s: now.__setitem__(0, now[0] + s)), \
             patch("post_bili.upload.submit_video") as posted:
            for _ in range(60):
                submit(self.song, {}, [])
        self.assertEqual(posted.call_count, 60)
        self.assertNotIn("day_count", read_json(self.root / "pacing.json"))

    def test_platform_frequency_limit_is_persisted(self):
        command = [sys.executable, "-c",
                   'print("ResponseData { code: 137022, message: 投稿过于频繁 }"); raise SystemExit(1)']
        with patch("post_bili.receipt.video_identity", return_value={}), \
             patch("post_bili.upload.time.time", return_value=1000):
            with self.assertRaises(SystemExit) as error:
                submit(self.song, {"video": "test.mp4"}, command)
            self.assertEqual(error.exception.code, POSTING_RATE_LIMIT_EXIT)
            self.assertEqual(read_json(self.root / "pacing.json")["cooldown_until"], 1000 + POSTING_RATE_LIMIT_REST)
            self.assertEqual(POSTING_RATE_LIMIT_REST, 24 * 3600)
            with patch("post_bili.upload.submit_video") as upload, self.assertRaises(SystemExit):
                submit(self.song, {}, [])
            upload.assert_not_called()

    def test_interrupted_submit_keeps_intent_for_next_readback(self):
        file = queue.enqueue(self.receipt)
        job = read_json(file)
        checkpoint = {"bvid": job["bvid"], "start": job["start"], "cid": "123",
                      "status": "pending_verification", "title": "艺术氛围设计", "type": "heart"}

        def interrupt(*args, **kwargs):
            write_json(file, {**job, "result": checkpoint})
            raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

        with patch.object(queue.subprocess, "run", side_effect=interrupt), patch.object(queue.time, "time", return_value=5000):
            self.assertEqual(queue.attempt(file, job, ["node"], 5), 1)
        stored = read_json(file)
        self.assertEqual(stored["result"], checkpoint)
        self.assertEqual(stored["next_at"], 5030)
        self.assertEqual(queue.pending_jobs()[0][2], stored)

    def test_aid_only_job_is_resolved_without_resampling(self):
        file = queue.enqueue({"aid": 17})
        self.assertEqual(queue.enqueue(self.receipt), file)
        job = read_json(file)

        def run(*args, **kwargs):
            resolved = read_json(file)
            self.assertEqual(resolved["bvid"], self.receipt["bvid"])
            self.assertEqual(resolved["start"], job["start"])
            write_json(file, {**resolved, "result": {
                "status": "already_present",
                "rating": {"status": "already_present"},
                "vote": {"status": "already_present"},
                "guide": {"status": "already_present"},
            }})
            return subprocess.CompletedProcess(args[0], 0)

        with patch.object(queue, "resolve_bvid", return_value=self.receipt["bvid"]), patch.object(queue.subprocess, "run", side_effect=run):
            self.assertEqual(queue.attempt(file, job, ["node"], 5), 0)
        self.assertEqual(queue.pending_jobs(), [])

    def test_vote_templates_respect_bilibili_limits_groups_and_mv_detection(self):
        self.assertEqual(len(danmaku.LIVE_VOTE_TEMPLATES), 16)
        self.assertEqual(len(danmaku.MV_VOTE_TEMPLATES), 16)
        # Verify group weights: Live = 3+3+3+3+2+2, MV = 6 visual/art + 3 vibe + 3 lyrics + 2 feel + 2 fan
        live_groups = {}
        for _, grp, tpl, fb, opts in danmaku.LIVE_VOTE_TEMPLATES:
            live_groups[grp] = live_groups.get(grp, 0) + 1
            self.assertNotIn("这首", tpl)
            self.assertNotIn("开口", tpl)
            self.assertNotIn("这首", fb)
            for opt in opts:
                self.assertNotIn("开口", opt)
                self.assertLessEqual(danmaku.bili_units(opt), 6)
            for artist in ("Eminem", "Chappell Roan", "Beyoncé", "OneRepublic"):
                q = danmaku.vote_question(artist=artist, template=("t", grp, tpl, fb, opts))
                self.assertLessEqual(danmaku.bili_units(q), 12)
                self.assertTrue(q.endswith("？"))
        self.assertEqual(live_groups, {"vibe": 3, "lyrics": 3, "feel": 3, "fan": 3, "art": 2, "replay": 2})

        mv_visual = sum(1 for t in danmaku.MV_VOTE_TEMPLATES if t[1] in {"mv_art", "art"})
        self.assertEqual(mv_visual, 6)
        for _, grp, tpl, fb, opts in danmaku.MV_EXCLUSIVE_VOTE_TEMPLATES:
            for artist in ("Eminem", "Beyoncé", "OneRepublic"):
                q = danmaku.vote_question(artist=artist, template=("t", grp, tpl, fb, opts))
                self.assertLessEqual(danmaku.bili_units(q), 12)
            for opt in opts:
                self.assertLessEqual(danmaku.bili_units(opt), 6)

        # MV detection from song files and receipt titles
        mv_song = self.root / "mv_song"
        (mv_song / "post").mkdir(parents=True)
        (mv_song / "stage_notes_mv.json").write_text("{}")
        self.assertTrue(danmaku.is_mv(song=mv_song))
        self.assertTrue(danmaku.is_mv(receipt={"title": "阿呆 Adele Rolling in the Deep Official Music Video"}))
        self.assertFalse(danmaku.is_mv(receipt={"title": "姆爷 Eminem The Set Up Live from NYC 2005 欧美现场"}))

        # Song nickname resolution from bili_upload.json
        write_json(self.song / "post/bili_upload.json", {"歌手中文昵称": ["姆爷"]})
        sample_q = danmaku.vote_question(song=self.song, template=danmaku.LIVE_VOTE_TEMPLATES[0])
        self.assertEqual(sample_q, "姆爷的vibe对味吗？")

    def test_legacy_rating_only_job_stays_finished_until_explicitly_upgraded(self):
        legacy = self.root / "queue/BV1legacy123.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        write_json(legacy, {
            "bvid": "BV1legacy123", "aid": 99, "start": 25, "next_at": 0,
            "result": {"bvid": "BV1legacy123", "cid": "1", "start": 25, "status": "verified",
                       "title": "艺术氛围设计", "type": "heart"},
        })
        self.assertEqual(queue.pending_jobs(), [])
        # Repeated default enqueue leaves legacy job untouched
        queue.enqueue({"bvid": "BV1legacy123", "aid": 99, "title": "姆爷 Eminem Lose Yourself"})
        self.assertEqual(queue.pending_jobs(), [])
        # Explicit upgrade attaches vote & guide while preserving rating start and verified result
        queue.enqueue({"bvid": "BV1legacy123", "aid": 99, "title": "姆爷 Eminem Lose Yourself"}, upgrade=True)
        upgraded = read_json(legacy)
        self.assertEqual(upgraded["start"], 25)
        self.assertIn("姆爷", upgraded["vote"]["question"])
        self.assertEqual(len(upgraded["vote"]["options"]), 2)
        self.assertTrue(upgraded["vote"]["sync_comment"])
        self.assertEqual(upgraded["guide"]["style"], "follow")
        self.assertEqual(upgraded["guide"]["fallback_countdown"], 30)
        self.assertEqual(len(queue.pending_jobs()), 1)

    def test_enqueue_latest_skips_already_upgraded_and_respects_limit(self):
        posts = self.root / "posts"
        for idx, (bvid, ts, title) in enumerate([
            ("BV1aaaaaaa11", "2026-12-09T10:00:00", "阿呆 Adele Hello Live 2021"),
            ("BV1aaaaaaa22", "2026-12-08T10:00:00", "霉霉 Taylor Swift Blank Space Official Music Video"),
            ("BV1aaaaaaa33", "2026-12-07T10:00:00", "姆爷 Eminem Lose Yourself Live 2005"),
        ]):
            sdir = posts / f"song_{idx}" / "post"
            sdir.mkdir(parents=True)
            write_json(sdir / "publish.json", {"bvid": bvid, "aid": 100 + idx, "submitted_at": ts, "title": title})
        # Pre-upgrade the newest one so enqueue_latest(2) picks the next two
        queue.enqueue({"bvid": "BV1aaaaaaa11", "aid": 100, "title": "阿呆 Adele Hello", "up_comment": "测试评论"}, upgrade=True)
        picked = queue.enqueue_latest(2, posts=posts, concerts=self.root / "no_concerts", include_comment=False)
        self.assertEqual([item["bvid"] for item in picked], ["BV1aaaaaaa22", "BV1aaaaaaa33"])
        self.assertTrue(picked[0]["is_mv"])
        self.assertFalse(picked[1]["is_mv"])

    def test_up_comment_included_in_spec_and_required_for_job_completion(self):
        from workflow.make_meta import fallback_up_comment
        intro = {
            "song": "《Hello》是阿黛尔 2015 年专辑《25》首单，斩获多项格莱美大奖。",
            "performance": "这场出自 2021 年洛杉矶格里菲斯天文台 CBS 特别演唱会，夜幕与暖光交织。",
            "lyrics": "歌词以电话留言开场，讲述对往事的遗憾与释然。",
        }
        live_c = fallback_up_comment(intro, is_mv=False)
        mv_c = fallback_up_comment(intro, is_mv=True)
        self.assertIn("《Hello》", live_c)
        self.assertIn("格里菲斯天文台", live_c)
        self.assertIn("电话留言", mv_c)
        self.assertLessEqual(len(mv_c), 220)

        write_json(self.song / "post/bili_upload.json", {"UP主评论": live_c})
        job_path = queue.enqueue({"bvid": "BV1comm12345", "aid": 201}, song=self.song)
        job = read_json(job_path)
        self.assertEqual(job["comment"], {"text": live_c, "pin": True})
        # Not finished until comment is also terminal
        write_json(job_path, {**job, "result": {
            "status": "verified",
            "rating": {"status": "verified"},
            "vote": {"status": "verified"},
            "guide": {"status": "verified"},
        }})
        self.assertFalse(danmaku.is_job_finished(read_json(job_path)))
        write_json(job_path, {**job, "result": {
            "status": "verified",
            "rating": {"status": "verified"},
            "vote": {"status": "verified"},
            "guide": {"status": "verified"},
            "comment": {"status": "verified", "rpid": "999", "pinned": True, "text": live_c},
        }})
        self.assertTrue(danmaku.is_job_finished(read_json(job_path)))

    def test_review_bili_danmaku_info_exposes_status_and_content(self):
        from server.app import bili_danmaku_info
        # Unpublished song
        self.assertEqual(bili_danmaku_info(self.song)["state"], "not_published")
        # Published but not yet in queue
        write_json(self.song / "post/publish.json", {"bvid": "BV1n8kdzEEqa", "aid": 117})
        self.assertEqual(bili_danmaku_info(self.song)["state"], "not_queued")
        # Verified unified job including pinned UP comment
        (self.root / "queue").mkdir(parents=True, exist_ok=True)
        write_json(self.root / "queue/BV1n8kdzEEqa.json", {
            "bvid": "BV1n8kdzEEqa", "aid": 117, "start": 25, "next_at": 0,
            "vote": {"start": 62, "template_id": "mv_2", "group": "mv_art", "is_mv": True,
                     "question": "日日的MV质感顶吗？", "options": ["电影级质感", "视觉艺术拉满"], "sync_comment": True},
            "guide": {"start": 109, "style": "follow", "fallback_countdown": 30},
            "comment": {"text": "浓缩评论内容", "pin": True},
            "result": {
                "bvid": "BV1n8kdzEEqa", "cid": "44263", "status": "verified",
                "rating": {"status": "verified", "start": 25, "title": "艺术氛围设计", "type": "heart"},
                "vote": {"status": "verified", "start": 62, "question": "日日的MV质感顶吗？",
                         "options": ["电影级质感", "视觉艺术拉满"], "sync_comment": True},
                "guide": {"status": "verified", "start": 109, "style": "follow", "fallback_countdown": 30, "used_fallback": False},
                "comment": {"status": "verified", "rpid": "888", "pinned": True, "text": "浓缩评论内容"},
                "checked_at": "2026-12-09T03:15:48Z",
            },
        })
        info = bili_danmaku_info(self.song)
        self.assertEqual(info["state"], "done")
        self.assertEqual(info["label"], "已全部生效")
        self.assertEqual(info["rating"]["time"], "00:25–00:30")
        self.assertEqual(info["vote"]["question"], "日日的MV质感顶吗？")
        self.assertEqual(info["vote"]["group_label"], "MV 视觉美学")
        self.assertEqual(info["vote"]["time"], "01:02–01:09")
        self.assertTrue(info["vote"]["sync_comment"])
        self.assertEqual(info["guide"]["style"], "仅关注")
        self.assertEqual(info["guide"]["time"], "01:49–01:54")
        self.assertEqual(info["comment"]["status"], "verified")
        self.assertTrue(info["comment"]["pinned"])
        self.assertEqual(info["comment"]["text"], "浓缩评论内容")
        self.assertEqual(info["checked_at"], "12-09 11:15")

    def test_enqueue_since_uses_only_online_archives_and_attaches_lazy_comment_slot(self):
        posts = self.root / "posts"
        online_dir = posts / "song_live" / "post"
        online_dir.mkdir(parents=True)
        write_json(online_dir / "publish.json", {
            "bvid": "BV1online001", "aid": 501, "submitted_at": "2026-11-10T10:00:00",
            "title": "阿呆 Adele Hello Live 2021",
        })
        offline_dir = posts / "song_offline" / "post"
        offline_dir.mkdir(parents=True)
        write_json(offline_dir / "publish.json", {
            "bvid": "BV1offlin002", "aid": 502, "submitted_at": "2026-11-12T10:00:00",
            "title": "霉霉 Taylor Swift Lover Live",
        })
        online_archives = [
            {"bvid": "BV1online001", "aid": 501, "title": "阿呆 Adele Hello Live 2021", "ptime": 1794276000},
            {"bvid": "BV1online003", "aid": 503, "title": "黄老板 Ed Sheeran Shape of You Official Music Video", "ptime": 1794100000},
        ]
        stats = queue.enqueue_since("20261001", posts=posts, concerts=self.root / "no_concerts",
                                    online_archives=online_archives)
        self.assertEqual(stats["total_online"], 2)
        self.assertEqual(stats["queued_or_upgraded"], 2)
        self.assertEqual(stats["matched_local"], 1)
        self.assertFalse((self.root / "queue/BV1offlin002.json").exists())
        j1 = read_json(self.root / "queue/BV1online001.json")
        self.assertEqual(j1["comment"]["text"], "")
        self.assertEqual(j1["comment"]["song_dir"], str(posts / "song_live"))
        self.assertTrue(j1["comment"]["pin"])
        j3 = read_json(self.root / "queue/BV1online003.json")
        self.assertTrue(j3["vote"]["is_mv"])
        self.assertNotIn("comment", j3)
