import asyncio
import json
import unittest
from unittest import mock

from music_gen import creation, suno

LIMITED = json.dumps({"code": "rate_limited", "retry_after_seconds": 1})


class FakeSession(suno.SunoSession):
    def __init__(self, replies):
        self.replies = list(replies)

    async def send(self, method, params=None):
        return self.replies.pop(0)


def error(text):
    return {"isError": True, "content": [{"type": "text", "text": text}]}


class SunoCallTests(unittest.TestCase):
    def run_call(self, replies):
        with mock.patch.object(suno.asyncio, "sleep", mock.AsyncMock()) as sleep:
            result = asyncio.run(FakeSession(replies).call("audio-download", {}))
        return result, sleep

    def test_rate_limited_download_is_retried(self):
        result, sleep = self.run_call([error(LIMITED), error(LIMITED), {"structuredContent": {"url": "https://x"}}])
        self.assertEqual(result, {"url": "https://x"})
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [1, 2])

    def test_other_errors_fail_immediately_with_readable_text(self):
        with self.assertRaisesRegex(RuntimeError, "bad lyrics"):
            self.run_call([error(json.dumps({"code": "invalid", "error": "bad lyrics"}))])

    def test_persistent_rate_limit_gives_up_with_chinese_message(self):
        with self.assertRaisesRegex(RuntimeError, "限流"):
            self.run_call([error(LIMITED)] * 7)


class ProgressTests(unittest.TestCase):
    def test_clip_stage_follows_slowest_clip(self):
        ids = ["a", "b"]
        self.assertEqual(creation.clip_stage({"a": {"status": "queued"}}, ids), (22.5, "Suno 已接单，排队中"))
        self.assertEqual(creation.clip_stage({"a": {"status": "streaming"}, "b": {"status": "complete"}}, ids)[1],
                         "Suno 正在生成人声与伴奏")
        self.assertEqual(creation.clip_stage({"a": {"status": "complete"}, "b": {"status": "error"}}, ids),
                         (85, "生成完毕，正在接入音频"))

    def test_public_job_exposes_progress(self):
        job = {"status": "generating", "progress": {"percent": 60, "stage": "x"}, "created": 1, "request": {}}
        self.assertEqual(creation.public_job(job), {"status": "generating", "progress": {"percent": 60, "stage": "x"},
                                                    "created": 1})


class ActiveJobTests(unittest.TestCase):
    def test_latest_unfinished_job_is_found(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            jobs = Path(tmp) / "creation-jobs"
            jobs.mkdir()
            for name, status, created in [("old", "needs_download", 1), ("new", "generating", 3), ("done", "complete", 5)]:
                (jobs / f"{name}.json").write_text(json.dumps({"status": status, "created": created}))
            self.assertEqual(creation.active_job(Path(tmp)), {"id": "new"})
            self.assertEqual(creation.active_job(Path(tmp) / "none"), {"id": None})


class SubmitTests(unittest.TestCase):
    def test_submission_defaults_to_listening_only(self):
        import tempfile, uuid
        from pathlib import Path
        request = creation.CreationRequest(id=uuid.uuid4(), song="歌", version="v", lyrics="[Verse]\n一句（ang）", prompt="p")
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(creation, "access_token", mock.AsyncMock()), \
                mock.patch.object(creation, "start_job"):
            asyncio.run(creation.submit(Path(tmp), request))
            job = json.loads((Path(tmp) / "creation-jobs" / f"{request.id}.json").read_text())
        self.assertFalse(job["download_approved"])
        self.assertTrue(job["listen_first"])
        self.assertEqual(job["request"]["lyrics"], "[Verse]\n一句")


class AudioCacheTests(unittest.TestCase):
    def test_cached_recording_is_served_from_disk_without_suno(self):
        import tempfile, uuid
        from pathlib import Path
        from fastapi.testclient import TestClient
        from music_gen import server
        identifier = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as tmp:
            song = Path(tmp) / "demo"
            (song / "audio").mkdir(parents=True)
            (song / "song.json").write_text('{"title": "t"}')
            (song / "recordings.json").write_text(json.dumps([{"url": f"https://suno.com/song/{identifier}"}]))
            (song / "audio" / f"{identifier}.mp3").write_bytes(b"0123456789")
            with mock.patch.object(server, "SONGS", Path(tmp)), \
                    mock.patch.object(creation, "stream_audio", mock.AsyncMock()) as remote:
                response = TestClient(server.app).get(f"/songs/demo/api/suno/audio/{identifier}",
                                                      headers={"range": "bytes=2-5"})
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.content, b"2345")
            remote.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
