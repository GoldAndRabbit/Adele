import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from music_gen import creation, server

HEADERS = {"origin": "http://127.0.0.1:8765", "host": "127.0.0.1:8765"}


def edit(identifier, stamp, lyrics="[Verse 1]\n一句"):
    return {"name": "测试歌", "version": {
        "id": "edit-" + identifier, "version_stamp": stamp, "created": int(stamp[:10]),
        "label": "人工编辑", "parent": "original-1", "lyrics": lyrics,
        "generation": {"prompt": "p"}, "story_outline": ["a"]}}


class LyricEditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "demo").mkdir()
        (root / "demo" / "song.json").write_text('{"title": "测试"}')
        self.file = root / "demo" / "lyric-edits.json"
        patcher = mock.patch.object(server, "SONGS", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        self.client = TestClient(server.app, base_url="http://127.0.0.1:8765")

    def post(self, body, headers=HEADERS):
        return self.client.post("/songs/demo/api/lyric-edits", json=body, headers=headers)

    def test_saved_edits_are_served_back_in_stamp_order(self):
        a, b = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
        self.assertEqual(self.post(edit(b, "261126100800")).status_code, 200)
        self.assertEqual(self.post(edit(a, "261125190030")).status_code, 200)
        served = self.client.get("/songs/demo/lyric-edits.json").json()
        self.assertEqual([e["version"]["version_stamp"] for e in served], ["261125190030", "261126100800"])
        self.assertEqual(served[1]["version"]["story_outline"], ["a"])

    def test_resubmitting_same_id_updates_instead_of_duplicating(self):
        a = "11111111-1111-1111-1111-111111111111"
        self.post(edit(a, "261126100812", "旧"))
        self.post(edit(a, "261126100812", "新"))
        saved = json.loads(self.file.read_text())
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["version"]["lyrics"], "新")

    def test_rejects_foreign_origin_and_bad_ids(self):
        good = edit("11111111-1111-1111-1111-111111111111", "261126100812")
        self.assertEqual(self.post(good, {"origin": "http://evil", "host": "127.0.0.1:8765"}).status_code, 403)
        bad = edit("../x", "261126100812")
        self.assertEqual(self.post(edit("33333333-3333-3333-3333-333333333333", "2611261008")).status_code, 422)
        self.assertEqual(self.post(bad).status_code, 422)
        self.assertFalse(self.file.exists())


    def test_preview_strips_rhyme_and_pinyin_notes(self):
        text = "[Verse 2]\n你说 你以前钓过吧（shuō）\n有人下班 有人正赶往（uang） \n\n\n\n[Chorus]\n太原啊（同上）灯火正亮 (ang)"
        expected = "[Verse 2]\n你说 你以前钓过吧\n有人下班 有人正赶往\n\n[Chorus]\n太原啊（同上）灯火正亮"
        self.assertEqual(creation.submission_lyrics(text), expected)
        response = self.client.post("/songs/demo/api/suno/lyrics-preview", json={"lyrics": text}, headers=HEADERS)
        self.assertEqual(response.json()["lyrics"], expected)


if __name__ == "__main__":
    unittest.main()
