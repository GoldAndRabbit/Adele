import unittest
from fastapi.testclient import TestClient

from server import app as server_app


class SeriesApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(server_app.app)

    def test_list_and_detail_european_football_anthems(self):
        resp = self.client.get("/api/series")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("series", data)
        ids = [s["id"] for s in data["series"]]
        self.assertIn("european_football_anthems", ids)
        self.assertEqual(ids[0], "european_football_anthems")

        detail_resp = self.client.get("/api/series/european_football_anthems")
        self.assertEqual(detail_resp.status_code, 200)
        detail = detail_resp.json()
        self.assertEqual(detail["title"], "欧洲足坛十大队歌")
        self.assertEqual(len(detail["editions"]), 2)
        self.assertGreaterEqual(len(detail["tracks"]), 10)
        # Arsenal existing single should resolve preview + ass
        arsenal = next(t for t in detail["tracks"] if t["id"] == "arsenal_the_angel_champions")
        self.assertTrue(arsenal["has_preview"])
        self.assertTrue(arsenal["has_ass"])

    def test_unknown_series_returns_404(self):
        resp = self.client.get("/api/series/nonexistent_xyz")
        self.assertEqual(resp.status_code, 404)

    def test_series_clips_and_traversal_guard(self):
        resp = self.client.get("/api/series/european_football_anthems/clips")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["series_id"], "european_football_anthems")
        self.assertGreaterEqual(len(data["clubs"]), 11)
        self.assertGreaterEqual(data["total_clips"] + data.get("total_excluded", 0), 286)
        rm = next(c for c in data["clubs"] if c["slug"] == "real_madrid")
        self.assertGreaterEqual(rm["count"] + rm.get("excluded_count", 0), 27)
        # Update + restore round-trip on first RM clip
        first = rm["clips"][0]
        was_ex = first.get("excluded", False)
        u1 = self.client.post(
            f"/api/series/european_football_anthems/clips/real_madrid/{first['file']}",
            json={"excluded": not was_ex, "exclude_reason": "test"},
        )
        self.assertEqual(u1.status_code, 200)
        u2 = self.client.post(
            f"/api/series/european_football_anthems/clips/real_madrid/{first['file']}",
            json={"excluded": was_ex},
        )
        self.assertEqual(u2.status_code, 200)
        # Path traversal guard
        bad = self.client.get("/api/series/european_football_anthems/clips/real_madrid/..%2F..%2Fetc%2Fpasswd")
        self.assertEqual(bad.status_code, 404)

    def test_edit_plan_get_and_audio_url(self):
        resp = self.client.get("/api/series/european_football_anthems/edit_plan/real_madrid")
        self.assertEqual(resp.status_code, 200)
        plan = resp.json()
        self.assertEqual(plan["club"], "real_madrid")
        self.assertTrue(plan["audio_url"])
        self.assertGreater(len(plan["sections"]), 2)
        self.assertGreater(len(plan["segments"]), 10)

    def test_series_blueprint_returns_all_11_clubs(self):
        resp = self.client.get("/api/series/european_football_anthems/blueprint")
        self.assertEqual(resp.status_code, 200)
        bp = resp.json()
        self.assertTrue(bp["available"])
        self.assertEqual(bp["doc_path"], "docs/design/european_anthems_per_club_blueprints.md")
        self.assertGreater(len(bp["rules"]), 100)
        self.assertGreater(len(bp["decisions"]), 50)
        expected = {
            "man_utd", "psg", "barcelona", "man_city", "chelsea",
            "inter_milan", "liverpool", "bayern_munich", "real_madrid",
            "ac_milan", "arsenal",
        }
        self.assertEqual(set(bp["clubs"].keys()), expected)
        self.assertIn("坎通纳", bp["clubs"]["man_utd"]["markdown"])
        self.assertIn("skip_remix", bp["clubs"]["bayern_munich"]["markdown"])


if __name__ == "__main__":
    unittest.main()
