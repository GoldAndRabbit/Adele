import json
import tempfile
import unittest
from pathlib import Path

from workflow.live import posting_sync as PS
from workflow.runtime import locked


class FakeConcert:
    slug = "show"

    def __init__(self, root, info, names):
        self.dir = root / "concerts" / "show"
        self.dir.mkdir(parents=True)
        (self.dir / "concert.json").write_text(json.dumps(info, ensure_ascii=False))
        self.info = self.dir / "concert.json"
        self._items = [{"name": n, "title": n, "artist": info["artist"], "kind": "song"} for n in names]
        for name in names:
            (self.song_dir({"name": name})).mkdir(parents=True)

    def song_items(self):
        return self._items

    def song_dir(self, item):
        return self.dir.parent.parent / "posts" / "show" / item["name"]


INFO = {"artist": "OneRepublic", "artist_zh": "共和时代"}


class RegisteredArtistTest(unittest.TestCase):
    def test_headliner_uses_the_registered_chinese_name(self):
        self.assertEqual(PS.registered_artist_zh(INFO, {"name": "a"}, {"artist": "OneRepublic"}), "共和时代")
        self.assertEqual(PS.registered_artist_zh(INFO, {"name": "a", "artist": "OneRepublic"}, {}), "共和时代")

    def test_guest_and_unregistered_names_do_not_inherit(self):
        self.assertIsNone(PS.registered_artist_zh(INFO, {"name": "a"}, {"artist": "Some Guest"}))
        self.assertIsNone(PS.registered_artist_zh({"artist": "Unknown Band"}, {"name": "a"}, {"artist": "Unknown Band"}))
        self.assertIsNone(PS.registered_artist_zh({"artist": "X", "artist_zh": "Latin"}, {"name": "a"}, {"artist": "X"}))

    def test_canonical_artist_zh_applies_in_mixed_artist_singles(self):
        from workflow.artist_credit import resolved_chinese_artist
        self.assertEqual(
            PS.registered_artist_zh({"selection_only": True}, {"name": "a", "artist": "OneRepublic"}, {}),
            "共和时代",
        )
        self.assertEqual(resolved_chinese_artist(Path("."), "OneRepublic", "OneRepublic", "一体共和"), "共和时代")

    def test_manual_credit_wins(self):
        self.assertEqual(PS.registered_artist_zh(INFO, {"name": "a"}, {"artist": "OneRepublic"}, manual="人工署名"), "人工署名")

    def test_retag_replaces_in_place_and_deduplicates(self):
        self.assertEqual(PS.retag(["A", "一体共和", "B"], "一体共和", "共和时代"), ["A", "共和时代", "B"])
        self.assertEqual(PS.retag(["共和时代", "一体共和"], "一体共和", "共和时代"), ["共和时代"])


class RefreshTest(unittest.TestCase):
    def test_draft_name_tags_and_title_record_follow_the_registration(self):
        with tempfile.TemporaryDirectory() as tmp:
            concert = FakeConcert(Path(tmp), INFO, ["01_a"])
            directory = concert.song_dir({"name": "01_a"})
            (directory / "post_draft.json").write_text(json.dumps(
                {"song": {"artist": "OneRepublic", "artist_zh": "一体共和"}, "tags": ["OneRepublic", "一体共和"]}, ensure_ascii=False))
            (directory / "title_translation.json").write_text(json.dumps({"artist_zh": "一体共和"}, ensure_ascii=False))
            calls = []
            result = PS.refresh(concert, posting_stage=lambda c, it, opts, host: calls.append(it["name"]))
            draft = json.loads((directory / "post_draft.json").read_text())
            self.assertEqual(draft["song"]["artist_zh"], "共和时代")
            self.assertEqual(draft["tags"], ["OneRepublic", "共和时代"])
            self.assertEqual(json.loads((directory / "title_translation.json").read_text())["artist_zh"], "共和时代")
            self.assertEqual(calls, ["01_a"])
            self.assertEqual(result["01_a"]["status"], "ok")
            self.assertIn("歌手中文名 一体共和 → 共和时代", result["01_a"]["changes"])

    def test_cover_still_showing_the_old_name_is_reported_not_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            concert = FakeConcert(Path(tmp), INFO, ["01_a"])
            directory = concert.song_dir({"name": "01_a"})
            (directory / "post_draft.json").write_text(json.dumps(
                {"song": {"artist": "OneRepublic", "artist_zh": "一体共和"}}, ensure_ascii=False))
            (directory / "covers/ai").mkdir(parents=True)
            cover = directory / "covers/ai/masters.json"
            cover.write_text(json.dumps({"cover_copy": {"nickname": "一体共和"}}, ensure_ascii=False))
            before = cover.read_text()
            result = PS.refresh(concert, posting_stage=lambda *a: None)
            self.assertTrue(result["01_a"]["warnings"])
            self.assertEqual(cover.read_text(), before)

    def test_songs_being_made_are_skipped_and_the_rest_continue(self):
        with tempfile.TemporaryDirectory() as tmp:
            concert = FakeConcert(Path(tmp), INFO, ["01_a", "02_b"])
            for name in ("01_a", "02_b"):
                (concert.song_dir({"name": name}) / "post_draft.json").write_text(json.dumps({"song": {"artist": "OneRepublic"}}))
            calls = []
            with locked(concert.song_dir({"name": "01_a"}) / ".workflow-job.lock"):
                result = PS.refresh(concert, posting_stage=lambda c, it, opts, host: calls.append(it["name"]))
            self.assertEqual(result["01_a"]["status"], "running")
            self.assertEqual(result["02_b"]["status"], "ok")
            self.assertEqual(calls, ["02_b"])

    def test_one_failing_song_does_not_stop_the_concert(self):
        with tempfile.TemporaryDirectory() as tmp:
            concert = FakeConcert(Path(tmp), INFO, ["01_a", "02_b"])
            def stage(c, it, opts, host):
                if it["name"] == "01_a":
                    raise ValueError("缺少投稿基础资料")
            result = PS.refresh(concert, posting_stage=stage)
            self.assertEqual(result["01_a"]["status"], "failed")
            self.assertEqual(result["02_b"]["status"], "ok")

    def test_songs_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            concert = FakeConcert(Path(tmp), INFO, ["01_a", "02_b"])
            result = PS.refresh(concert, songs=["02_b"], posting_stage=lambda *a: None)
            self.assertEqual(list(result), ["02_b"])


if __name__ == "__main__":
    unittest.main()
