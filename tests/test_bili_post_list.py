import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from post_bili import post_list as pl


class PostOneTests(unittest.TestCase):
    def setUp(self):
        self.song = Path(tempfile.mkdtemp())
        self.sleeps, self.logs = [], []

    def post(self, results, *, limited=lambda d: False):
        calls = iter(results)
        with patch.object(pl, "current_receipt", side_effect=lambda d: None), \
             patch.object(pl, "rate_limited", side_effect=limited):
            return pl.post_one(self.song, run=lambda *a, **k: SimpleNamespace(returncode=next(calls)),
                               sleep=self.sleeps.append, log=self.logs.append)

    def test_success_needs_no_wait(self):
        self.assertEqual(self.post([0]), pl.OK)
        self.assertEqual(self.sleeps, [])

    def test_disconnects_retry_after_thirty_seconds_then_give_up(self):
        self.assertEqual(self.post([1] * 6), pl.FAILED)
        self.assertEqual(self.sleeps, [30] * 5)

    def test_first_rate_limit_stops_at_once_without_waiting_or_retrying(self):
        uploads = []
        with patch.object(pl, "current_receipt", return_value=None), \
             patch.object(pl, "rate_limited", return_value=True):
            outcome = pl.post_one(self.song, run=lambda *a, **k: uploads.append(1) or SimpleNamespace(returncode=1),
                                  sleep=self.sleeps.append, log=self.logs.append)
        self.assertEqual(outcome, pl.RATE_LIMITED)
        self.assertEqual(len(uploads), 1)
        self.assertEqual(self.sleeps, [])

    def test_a_disconnect_before_the_limit_still_retries_once(self):
        self.assertEqual(self.post([1, 1], limited=lambda d, _s=iter([False, True]): next(_s)), pl.RATE_LIMITED)
        self.assertEqual(self.sleeps, [30])

    def test_recovers_after_one_disconnect(self):
        self.assertEqual(self.post([1, 0]), pl.OK)
        self.assertEqual(self.sleeps, [30])

    def test_existing_current_receipt_is_never_posted_again(self):
        with patch.object(pl, "current_receipt", return_value={"bvid": "BV1"}):
            self.assertEqual(pl.post_one(self.song, run=lambda *a, **k: self.fail("不应上传"),
                                         sleep=self.sleeps.append), pl.OK)


class PostListTests(unittest.TestCase):
    def concert(self, directories):
        return SimpleNamespace(item=lambda name: name, song_dir=lambda item: directories[item])

    def test_stops_at_the_first_failure_and_skips_posted_songs(self):
        dirs = {n: Path(f"/x/{n}") for n in "abc"}
        posted, logs = [], []

        def post(directory, line=None):
            posted.append(directory.name)
            return pl.FAILED if directory.name == "b" else pl.OK
        with patch.object(pl, "Concert", return_value=self.concert(dirs)), \
             patch.object(pl, "current_receipt", side_effect=lambda d: {"x": 1} if d.name == "a" else None):
            self.assertFalse(pl.post_list("show", ["a", "b", "c"], post=post, log=logs.append))
        self.assertEqual(posted, ["b"])
        self.assertIn("跳过已有回执 a", logs)
        self.assertIn("失败 b，停止队列，需核对回执", logs)

    def test_rate_limit_stops_the_list_and_says_where_to_resume(self):
        dirs = {n: Path(f"/x/{n}") for n in "abc"}
        posted, logs = [], []

        def post(directory, line=None):
            posted.append(directory.name)
            return pl.RATE_LIMITED if directory.name == "b" else pl.OK
        with patch.object(pl, "Concert", return_value=self.concert(dirs)), \
             patch.object(pl, "current_receipt", return_value=None):
            self.assertFalse(pl.post_list("show", ["a", "b", "c"], post=post, log=logs.append))
        self.assertEqual(posted, ["a", "b"])
        self.assertTrue(any(l.startswith("限频 b，停止队列，不重试") for l in logs))

    def test_finishes_the_whole_list(self):
        dirs = {n: Path(f"/x/{n}") for n in "ab"}
        with patch.object(pl, "Concert", return_value=self.concert(dirs)), \
             patch.object(pl, "current_receipt", return_value=None):
            self.assertTrue(pl.post_list("show", ["a", "b"], post=lambda d, line=None: pl.OK, log=lambda s: None))


if __name__ == "__main__":
    unittest.main()
