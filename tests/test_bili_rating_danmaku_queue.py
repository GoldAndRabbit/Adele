import subprocess
import sys
from datetime import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from post_bili import rating_danmaku_queue as queue
from post_bili.receipt import save_new_receipt
from post_bili.upload import POSTING_RATE_LIMIT_EXIT, submit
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
        self.assertEqual(read_json(self.song / "post/publish.json"), self.receipt)
        write_json(file, {**job, "result": {"status": "verified"}})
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
            self.assertEqual(read_json(self.root / "pacing.json")["cooldown_until"], 2800)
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
            write_json(file, {**resolved, "result": {"status": "already_present"}})
            return subprocess.CompletedProcess(args[0], 0)

        with patch.object(queue, "resolve_bvid", return_value=self.receipt["bvid"]), patch.object(queue.subprocess, "run", side_effect=run):
            self.assertEqual(queue.attempt(file, job, ["node"], 5), 0)
        self.assertEqual(queue.pending_jobs(), [])
