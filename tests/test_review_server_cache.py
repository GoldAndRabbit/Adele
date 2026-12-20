import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from server import metadata
from server import app as review_server
from workflow.live import paths


class MetadataCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "variants.json"
        metadata._load.cache_clear()

    def test_cached_cover_data_is_independent_and_invalidates_on_replace(self):
        self.path.write_text(json.dumps({"file": "old.jpg"}))
        original = self.path.stat()
        result = metadata.read_json(self.path)
        result["url"] = "/temporary-response-field"
        self.assertEqual(metadata.read_json(self.path), {"file": "old.jpg"})
        replacement = self.path.with_suffix(".tmp")
        replacement.write_text(json.dumps({"file": "new.jpg"}))
        os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
        replacement.replace(self.path)
        self.assertEqual(metadata.read_json(self.path), {"file": "new.jpg"})

    def test_removed_or_newly_created_metadata_does_not_stay_cached(self):
        self.assertEqual(metadata.read_json(self.path, []), [])
        self.path.write_text('{"ready":true}')
        self.assertEqual(metadata.read_json(self.path), {"ready": True})
        self.path.unlink()
        self.assertIsNone(metadata.read_json(self.path))

    def test_repeated_scan_reuses_file_contents(self):
        self.path.write_text('{"ready":true}')
        for _ in range(3):
            metadata.read_json(self.path)
        stats = metadata._load.cache_info()
        self.assertEqual((stats.misses, stats.hits), (1, 2))


class ProgressRefreshTests(unittest.TestCase):
    def test_standalone_single_versions_share_one_artist_with_distinct_routes(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(
            review_server, "CONCERTS", Path(temp)
        ), patch.object(paths, "CONCERTS", Path(temp)), patch.object(
            review_server, "content_box", return_value=None
        ), patch.object(review_server, "video_format", return_value="1080p"):
            root = Path(temp)
            (root / "singles").mkdir()
            (root / "singles/concert.json").write_text('{"title":"单曲"}')
            name = "01_same_song"
            projects = {"example_tv": ("电视现场", 2), "example_mv": ("官方 MV", 0)}
            for slug, (version, start) in projects.items():
                folder = root / slug
                directory = folder / "songs" / name
                directory.mkdir(parents=True)
                item = {"idx": 1, "name": name, "title": "Same Song", "kind": "song", "artist": "Example"}
                (folder / "concert.json").write_text(json.dumps({
                    "title": version, "title_zh": version, "input_kind": "single",
                    "artist": "Example", "artist_zh": "示例歌手"
                }))
                (folder / "setlist.json").write_text(json.dumps({"items": [item]}))
                (folder / "segments.json").write_text(json.dumps({"items": [
                    {"name": name, "start": start, "end": 180}
                ]}))
                (directory / "preview.mp4").write_bytes(b"preview")

            group = review_server.artist_slug("Example")
            index = review_server.build_concert_index()
            self.assertEqual([(row["slug"], row["songs"]) for row in index], [(group, 2)])
            navigation = review_server.get_concert(group, navigation=True)
            summaries = review_server.get_concert(group)
            album = review_server.build_album_covers(review_server.concert(group), group)
            expected = {f"{slug}~{name}" for slug in projects}
            for rows in (index[0]["tracks"], navigation["items"], summaries["songs"], album["covers"]):
                self.assertEqual({row["name"] for row in rows}, expected)
            for slug, (version, start) in projects.items():
                entry = next(row for row in navigation["songs"] if row["name"] == f"{slug}~{name}")
                self.assertEqual((entry["title"], entry["start"]), (f"Same Song · {version}", start))
                detail = review_server.get_song(group, entry["name"])
                self.assertEqual((detail["concert"]["slug"], detail["name"]), (slug, name))
                self.assertEqual(detail["preview"], f"/media/{slug}/songs/{name}/preview.mp4")

    def test_artist_library_distinguishes_pending_previews_without_duplicates(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def register(slug, songs, **info):
                folder = root / slug
                folder.mkdir()
                (folder / "concert.json").write_text(json.dumps({"title": slug, **info}))
                (folder / "setlist.json").write_text(json.dumps({"items": [
                    {"idx": index, "name": name, "title": name, "kind": "song", "artist": "Adele",
                     "notes": "测试场次",
                     "youtube_id": video_id}
                    for index, (name, video_id) in enumerate(songs, 1)
                ]}))

            finished = "Finished123"
            preview = "NewPreview1"
            pending = "StillWait12"
            register("singles", [("already_finished", finished)], artist="Adele", artist_zh="阿黛尔")
            register("selection_singles", [(f"youtube_{key}", key) for key in (finished, preview, pending)],
                     selection_only=True, input_kind="single")
            register("concert", [("opening", None), ("closing", None)])
            for key in (finished, preview):
                directory = root / "selection_singles" / "songs" / f"youtube_{key}"
                (directory / "vertical").mkdir(parents=True)
                (directory / "vertical/original-selected.mp4").write_bytes(b"video")
                (directory / "subs").mkdir()
                (directory / "subs/lyrics_poetic.ass").write_text("captions")
                (directory / "song.json").write_text('{"slice": [30, 90]}')
            posting_folder = root / "selection_singles" / "songs" / f"youtube_{preview}" / "post"
            posting_folder.mkdir()
            (posting_folder / "bili_upload.json").write_text(json.dumps({"标题": "Example post"}))

            slug = review_server.artist_slug("Adele")
            with patch.object(paths, "CONCERTS", root), patch.object(review_server, "CONCERTS", root), patch.object(
                review_server, "workflow_singles_index", return_value={finished: {"name": "already_finished"}}
            ), patch.object(review_server, "dual_products_ready", side_effect=lambda d: d.name == "already_finished"
            ), patch.object(review_server, "video_format", return_value="1080p"):
                index = {row["slug"]: row for row in review_server.build_concert_index()}
                expected = [f"youtube_{preview}", f"youtube_{pending}", "already_finished"]
                self.assertEqual([row["name"] for row in index[slug]["tracks"]], expected)
                self.assertEqual([row["portrait_preview_ready"] for row in index[slug]["tracks"][:2]], [True, False])
                self.assertNotIn("selection_singles", index)
                nav = review_server.get_concert(slug, navigation=True)
                self.assertEqual([row["name"] for row in nav["songs"]], expected)
                self.assertEqual([row["subtitles_ready"] for row in nav["songs"][:2]], [True, False])
                summaries = review_server.get_concert(slug)["songs"]
                self.assertEqual([row["bili_post_ready"] for row in summaries[:2]], [True, False])
                self.assertEqual(review_server.get_posting(slug, expected[1]), {"bilibili": {}, "douyin": {}})
                with patch("workflow.delivery_bundle.submission_records") as records:
                    review_server.get_posting(slug, expected[0])
                    source, item = records.call_args.args
                    self.assertEqual((source.slug, item["name"]), ("selection_singles", expected[0]))
                concert = review_server.get_concert("concert", navigation=True)
                self.assertEqual([row["name"] for row in concert["songs"]], ["opening", "closing"])
                detail = review_server.get_song(slug, expected[0])
                self.assertTrue(detail["selection_preview"])
                self.assertEqual(detail["preview_span"], [30, 90])
                self.assertIn("/media/selection_singles/songs/", detail["preview"])
                self.assertIn("/subs/lyrics_poetic.ass", detail["ass"])
                self.assertNotIn("preview", review_server.get_song(slug, expected[1]))
                artist = review_server.concert(slug)
                album = review_server.build_album_covers(artist, slug)
                self.assertTrue(album["artist_collection"])
                self.assertEqual([row["name"] for row in album["covers"]], expected)
                self.assertEqual([row["number"] for row in album["covers"]], [0, 1, 2])
                self.assertEqual([row["selection_preview"] for row in album["covers"]], [True, True, False])
                self.assertTrue(all(row["url"] is None and row["bili_4x3_url"] is None for row in album["covers"]))
                self.assertEqual(review_server.collection_info(artist, slug, album["title"])["title"], "Adele")

    def test_just_published_cover_uses_fresh_album_catalog(self):
        stale = {'title': 'Show', 'covers': [{'name': 'old_song'}]}
        fresh = {'title': 'Show', 'covers': [{'name': 'old_song'}, {'name': 'new_song'}]}
        with patch.object(review_server, 'concert', return_value=object()), patch.object(
                review_server, 'build_album_covers', return_value=fresh), patch.object(
                review_server, 'collection_info', return_value={}), patch.object(
                review_server, 'review_snapshot') as snapshot:
            snapshot.return_value.get.return_value = stale
            result = review_server.get_album_covers('sample', fresh=True)
            # 先回旧快照，后台重扫；前端轮询下一次拿到新目录。
            self.assertEqual([r['name'] for r in result['covers']], ['old_song'])
            snapshot.return_value.get.assert_called_once()
            self.assertTrue(snapshot.return_value.get.call_args.kwargs["force"])
            snapshot.return_value.refresh.assert_not_called()
            self.assertNotIn('collection', stale)

    def test_reload_refreshes_covers_products_and_visible_songs_together(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(
            review_server, "CONCERTS", Path(temp)
        ), patch.object(paths, "CONCERTS", Path(temp)):
            root = Path(temp)

            def write(path, data):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data))

            items = [{"idx": 1, "name": "hello", "title": "Hello", "kind": "song", "artist": "Adele"},
                     {"idx": 2, "name": "new_song", "title": "New song", "kind": "song", "review_hidden": True}]
            for slug in ("concert", "singles"):
                write(root / slug / "concert.json", {"title": slug})
                write(root / slug / "setlist.json", {"items": items[:1] if slug == "singles" else items})
                (root / slug / "songs/hello").mkdir(parents=True)

            snapshot = review_server.ReviewSnapshot("test-progress-refresh")
            snapshot.path = root / "snapshot.json"
            cached = snapshot.refresh(review_server.build_concert_index, 60)
            self.assertTrue(all(len(g["tracks"]) == 1 for g in cached))
            self.assertTrue(all(not g["tracks"][0]["platform_covers_ready"] for g in cached))

            items[1]["review_hidden"] = False
            write(root / "concert/setlist.json", {"items": items})
            for slug, name in (("concert", "hello"), ("concert", "new_song"), ("singles", "hello")):
                song = root / slug / "songs" / name
                ai = song / "covers/ai"
                write(ai / "masters.json", [{"file": "master.jpg"}])
                variants = [{"master": "master.jpg", "platform": platform, "ratio": ratio,
                             "file": f"{platform}-{ratio}.jpg"}
                            for platform, ratio in (("bili-ai", "16x9"), ("bili-ai", "4x3"),
                                                    ("douyin-ai", "3x4"), ("douyin-ai", "4x3"))]
                write(ai / "variants.json", variants)
                for row in variants:
                    (ai / row["file"]).touch()
                write(song / "products/products.json", {"status": "ready", "items": [
                    {"platform": platform, "status": "ready", "file": f"{platform}.mp4"}
                    for platform in ("bilibili", "douyin")]})
                for platform in ("bilibili", "douyin"):
                    (song / "products" / f"{platform}.mp4").write_bytes(b'video')
                (song / "vertical").mkdir()
                (song / "vertical/full.mp4").touch()

            def reload():
                # 刷新页面：立即拿到旧快照，后台重扫完成后再取到新结果。
                generation = review_server.INDEX_GENERATION
                stale = review_server.list_concerts(progress=True)
                while snapshot.refreshing:
                    time.sleep(0.01)
                fresh = review_server.list_concerts()
                if fresh != stale:
                    self.assertGreater(review_server.INDEX_GENERATION, generation)
                return fresh

            with patch.object(review_server, "review_snapshot", return_value=snapshot):
                self.assertIs(review_server.list_concerts(), cached)
                self.assertIs(review_server.list_concerts(progress=True), cached)
                while snapshot.refreshing:
                    time.sleep(0.01)
                result = review_server.list_concerts()
                self.assertEqual(len(result[0]["tracks"]), 2)
                for group in result:
                    for track in group["tracks"]:
                        for key in ("dual_products_ready", "platform_covers_ready", "portrait_preview_ready"):
                            self.assertTrue(track[key])
                self.assertEqual(review_server.list_concerts(), result)
                self.assertFalse(cached[0]["tracks"][0]["platform_covers_ready"])

                # Metadata alone is insufficient if one actual cover disappears.
                (root / "concert/songs/hello/covers/ai/bili-ai-4x3.jpg").unlink()
                result = reload()
                self.assertFalse(result[0]["tracks"][0]["platform_covers_ready"])


if __name__ == "__main__":
    unittest.main()
