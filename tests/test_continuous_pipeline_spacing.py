"""Regression tests for inter-artist / inter-concert upload spacing in continuous_pipeline."""

import unittest

from workflow import continuous_pipeline as cp


class ContinuousPipelineSpacingTests(unittest.TestCase):
    def test_other_uploads_since_counts_strictly_after_latest_match(self):
        # Newest first: immediately after Taylor Swift -> blocked (needs >= 1 other artist)
        events_0 = [
            (1000, "taylor swift", "taylor_eras_extended_2023"),
            (999, "shakira", "selection_singles"),
        ]
        self.assertEqual(cp._other_uploads_since(events_0, artist_key="taylor swift"), 0)
        self.assertTrue(cp._needs_more_other_uploads(events_0, artist_key="taylor swift"))

        # Add 1 other-artist upload (The Weeknd) -> Taylor Swift eligible, The Weeknd blocked back-to-back
        events_1 = [(1001, "the weeknd", "weeknd_sao_paulo_2024"), *events_0]
        self.assertEqual(cp._other_uploads_since(events_1, artist_key="taylor swift"), 1)
        self.assertFalse(cp._needs_more_other_uploads(events_1, artist_key="taylor swift"))
        self.assertTrue(cp._needs_more_other_uploads(events_1, artist_key="the weeknd"))

        # Add 1 more other-artist upload -> The Weeknd eligible again
        events_2 = [(1002, "lady gaga", "selection_singles"), *events_1]
        self.assertFalse(cp._needs_more_other_uploads(events_2, artist_key="the weeknd"))

    def test_other_uploads_since_never_uploaded_is_eligible(self):
        events = [
            (1002, "the weeknd", "weeknd_sao_paulo_2024"),
            (1001, "lady gaga", "selection_singles"),
        ]
        self.assertIsNone(cp._other_uploads_since(events, artist_key="taylor swift"))
        self.assertFalse(cp._needs_more_other_uploads(events, artist_key="taylor swift"))

    def test_concert_override_spacing_applies_even_without_artist_default(self):
        events = [
            (1003, "adele", "selection_singles"),
            (1002, "lady gaga", "gaga_coachella_2025"),
            (1001, "bruno mars", "selection_singles"),
        ]
        self.assertEqual(cp._other_uploads_since(events, concert_slug="gaga_coachella_2025"), 1)
        self.assertTrue(
            cp._needs_more_other_uploads(
                events, artist_key="lady gaga", concert_slug="gaga_coachella_2025", concert_min_gap=3
            )
        )
        self.assertFalse(
            cp._needs_more_other_uploads(
                events, artist_key="lady gaga", concert_slug="gaga_coachella_2025", concert_min_gap=1
            )
        )

    def test_publish_paused_now_respects_flag_and_publish_after(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        self.assertTrue(cp._publish_paused_now({"pause_publish": True}))
        self.assertFalse(cp._publish_paused_now({"pause_publish": False, "publish_after": ""}))
        before = datetime(2026, 12, 15, 17, 30, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
        after = datetime(2026, 12, 16, 14, 5, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
        spec = {"pause_publish": False, "publish_after": "2026-12-16T14:00:00+08:00"}
        self.assertTrue(cp._publish_paused_now(spec, now_ts=before))
        self.assertFalse(cp._publish_paused_now(spec, now_ts=after))

    def test_selected_song_items_preserves_exact_subset_order(self):
        class _DummyConcert:
            def song_items(self):
                return [
                    {"name": "s1", "title": "One"},
                    {"name": "s2", "title": "Two"},
                    {"name": "s3", "title": "Three"},
                ]

        c = _DummyConcert()
        self.assertEqual([x["name"] for x in cp._selected_song_items(c, {"songs": ["s3", "s1", "missing"]})], ["s3", "s1"])
        self.assertEqual([x["name"] for x in cp._selected_song_items(c, {"songs": []})], ["s1", "s2", "s3"])

    def test_high_priority_upload_rotation_cap_and_other_artist_interleave(self):
        self.assertEqual(cp.MAX_PER_ARTIST_24H, 7)
        self.assertEqual(cp.MAX_PER_CONCERT_24H, 7)
        self.assertEqual(cp._artist_max_24h("taylor swift"), cp.MAX_24H_UPLOADS)
        self.assertEqual(cp._artist_max_24h("the weeknd"), cp.MAX_24H_UPLOADS)
        self.assertEqual(cp._concert_max_24h("taylor swift"), cp.MAX_24H_UPLOADS)
        self.assertEqual(cp._concert_max_24h("the weeknd"), cp.MAX_24H_UPLOADS)
        self.assertEqual(cp._artist_max_24h("kendrick lamar"), 7)
        self.assertEqual(cp._artist_max_24h("sabrina carpenter"), 7)
        self.assertEqual(cp._concert_max_24h("lady gaga"), 7)
        self.assertEqual(
            cp.TOP_PRIORITY_UPLOAD_ARTISTS,
            ("lady gaga", "adele", "billie eilish"),
        )
        self.assertEqual(
            cp.HIGH_PRIORITY_UPLOAD_ARTISTS,
            ("lady gaga", "adele", "billie eilish", "the weeknd", "taylor swift", "sabrina carpenter", "kendrick lamar"),
        )
        # Top-priority (Gaga/Adele/Billie) beats Weeknd/Taylor even when Weeknd has fewer 24h uploads
        top_cands = [
            {"spec_idx": 1, "burst": False, "artist_key": "the weeknd", "payload": ("wknd",)},
            {"spec_idx": -100, "burst": False, "artist_key": "lady gaga", "payload": ("gaga",)},
            {"spec_idx": -99, "burst": False, "artist_key": "adele", "payload": ("adele",)},
        ]
        best_top, interleave_top = cp._should_interleave_other_artist(
            top_cands, [(100, "taylor swift", "taylor_eras_extended_2023")],
            {"the weeknd": 0, "lady gaga": 5, "adele": 2},
        )
        self.assertEqual(best_top["artist_key"], "adele")
        self.assertFalse(interleave_top)

        cands = [
            {"spec_idx": 0, "burst": False, "artist_key": "sabrina carpenter", "payload": ("sab",)},
            {"spec_idx": 1, "burst": False, "artist_key": "the weeknd", "payload": ("wknd",)},
            {"spec_idx": 2, "burst": False, "artist_key": "kendrick lamar", "payload": ("kdot",)},
        ]
        # Fresh day, last upload was Bruno Mars -> The Weeknd goes first (rank 3 < Sabrina rank 5 < Kendrick rank 6)
        best, interleave = cp._should_interleave_other_artist(
            cands, [(100, "bruno mars", "selection_singles")], {"the weeknd": 0, "sabrina carpenter": 0, "kendrick lamar": 0}
        )
        self.assertEqual(best["artist_key"], "the weeknd")
        self.assertFalse(interleave)

        # Next upload after Weeknd -> avoids back-to-back Weeknd, picks Sabrina!
        best2, interleave2 = cp._should_interleave_other_artist(
            cands, [(101, "the weeknd", "weeknd_sao_paulo_2024"), (100, "bruno mars", "selection_singles")],
            {"the weeknd": 1, "sabrina carpenter": 0, "kendrick lamar": 0},
        )
        self.assertEqual(best2["artist_key"], "sabrina carpenter")
        self.assertFalse(interleave2)

        # After 3 consecutive high-priority uploads -> weaves in 1 other-artist song for non-top-priority!
        events_3 = [
            (103, "kendrick lamar", "kendrick_big_steppers_paris_2022"),
            (102, "sabrina carpenter", "selection_singles"),
            (101, "the weeknd", "weeknd_sao_paulo_2024"),
        ]
        best3, interleave3 = cp._should_interleave_other_artist(
            cands, events_3, {"the weeknd": 1, "sabrina carpenter": 1, "kendrick lamar": 1}
        )
        self.assertEqual(best3["artist_key"], "the weeknd")
        self.assertTrue(interleave3)

    def test_publisher_loop_runs_independently_and_stops_cleanly(self):
        import threading
        from unittest.mock import patch

        calls = []
        stop_event = threading.Event()

        def _fake_tick(st):
            calls.append(st)
            stop_event.set()
            return True

        with patch.object(cp, "_publish_tick", side_effect=_fake_tick):
            t = threading.Thread(target=cp._publisher_loop, args=({"ok": 1}, stop_event))
            t.start()
            t.join(timeout=2)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(calls), 1)

    def test_subtitle_quality_gate_blocks_huge_head_gap_and_high_unconfirmed(self):
        import json, tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "subs").mkdir()
            (d / "song.json").write_text(json.dumps({"slice": [1900.0, 2057.0]}))
            lines = [{"start_ms": 60000 + i * 2000, "end_ms": 61500 + i * 2000, "text": "" if i < 8 else "ok", "verdict": "unconfirmed" if i < 8 else "ok"} for i in range(16)]
            (d / "subs/lines.json").write_text(json.dumps(lines))
            issues = cp._subtitle_quality_gate(d)
            self.assertEqual(len(issues), 3)
            # Manual approval exempts it
            (d / "song.json").write_text(json.dumps({"slice": [1900.0, 2057.0], "subtitle_review": "approved"}))
            self.assertEqual(cp._subtitle_quality_gate(d), [])

    def test_run_cmd_timeout_kills_process_group_no_orphan(self):
        import os, subprocess, sys, tempfile, time
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            pidfile = Path(td) / "child.pid"
            script = (
                "import subprocess, sys, time; "
                f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                f"open({str(pidfile)!r}, 'w').write(str(p.pid)); "
                "time.sleep(30)"
            )
            with self.assertRaises(subprocess.TimeoutExpired):
                cp._run_cmd([sys.executable, "-c", script], timeout=0.6)
            child_pid = int(pidfile.read_text().strip())
            time.sleep(0.2)
            with self.assertRaises(ProcessLookupError):
                os.kill(child_pid, 0)


    def test_external_uploads_counted_in_24h_and_expire(self):
        import json, tempfile
        from datetime import datetime, timedelta
        from pathlib import Path
        from unittest.mock import patch
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("Asia/Shanghai")
        now = datetime.now(tz)
        with tempfile.TemporaryDirectory() as td:
            ext = Path(td) / "external_uploads.json"
            empty_concerts = Path(td) / "concerts"
            empty_concerts.mkdir()
            ext.write_text(json.dumps([
                {"submitted_at": (now - timedelta(minutes=10)).isoformat(), "note": "AI 小虎"},
                {"submitted_at": (now - timedelta(hours=25)).isoformat(), "note": "expired"},
                {"submitted_at": (now - timedelta(minutes=5)).isoformat(), "artist": "Lady Gaga", "note": "ext gaga"},
            ]))
            with patch.object(cp, "CONCERTS", empty_concerts), patch.object(cp, "EXTERNAL_UPLOADS_JSON", ext):
                tot, by_a, _, _, evs = cp._recent_upload_stats_full()
            self.assertEqual(tot, 2)
            self.assertEqual(by_a, {"lady gaga": 1})
            self.assertEqual(len(evs), 2)
            self.assertEqual(evs[0][1], "lady gaga")
            self.assertEqual(evs[1][1], "__external__")


    def test_discovery_skips_karaoke_and_diaries_and_prioritizes_3x3(self):
        import json, tempfile
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as td:
            disc_path = Path(td) / "discovery.json"
            disc_path.write_text(json.dumps({
                "days": [{
                    "date": "2026-12-19",
                    "items": [
                        {"video_id": "v_kar", "artist": "Katy Perry", "title": "Cozy Little Christmas (Karaoke Version)", "published_date": "2026-12-18", "popularity": 3, "virality": 3, "duration_seconds": 183},
                        {"video_id": "v_diary", "artist": "Ed Sheeran", "title": "Loop Tour Diaries - Latin America", "published_date": "2026-12-18", "popularity": 3, "virality": 3, "duration_seconds": 180},
                        {"video_id": "v_32", "artist": "Some Artist", "title": "New Song", "published_date": "2026-12-19", "popularity": 3, "virality": 2, "duration_seconds": 210},
                        {"video_id": "v_33", "artist": "Ariana Grande", "title": "hate that i made you love me", "published_date": "2026-12-12", "popularity": 3, "virality": 3, "duration_seconds": 221},
                    ],
                }]
            }))
            empty_concerts = Path(td) / "concerts"
            empty_concerts.mkdir()
            st = {"discovery": {}}
            with patch.object(cp, "DISCOVERY_JSON", disc_path), patch.object(cp, "CONCERTS", empty_concerts):
                top = cp.pick_next_discovery(st, top_tier_only=True)
                self.assertEqual(top["video_id"], "v_33")
                st["discovery"]["v_33"] = {"status": "published"}
                self.assertIsNone(cp.pick_next_discovery(st, top_tier_only=True))
                nxt = cp.pick_next_discovery(st)
                self.assertEqual(nxt["video_id"], "v_32")


    def test_discovery_skips_live_covered_by_published_concert(self):
        import json, tempfile
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            concerts = root / "concerts"
            ari = concerts / "ariana_eternal_sunshine_tour_2026"
            (ari / "songs" / "21_hate_that_i_made_you_love_me" / "post").mkdir(parents=True)
            (ari / "concert.json").write_text(json.dumps({
                "artist": "Ariana Grande", "date": "2026-12-12", "title": "永恒阳光巡演"
            }))
            (ari / "setlist.json").write_text(json.dumps({
                "items": [
                    {"name": "01_yes_and", "title": "yes, and?", "kind": "song"},
                    {"name": "21_hate_that_i_made_you_love_me", "title": "hate that i made you love me", "kind": "song"},
                ]
            }))
            (ari / "songs" / "21_hate_that_i_made_you_love_me" / "post" / "publish.json").write_text(
                json.dumps({"bvid": "BV1EXIST001"})
            )
            disc_path = root / "discovery.json"
            disc_path.write_text(json.dumps({
                "days": [{
                    "date": "2026-12-12",
                    "items": [
                        {"video_id": "v_dup_live", "artist": "Ariana Grande", "title": "Ariana Grande - hate that i made you love me (live from the eternal sunshine tour)", "published_date": "2026-12-12", "popularity": 3, "virality": 3, "duration_seconds": 221},
                        {"video_id": "v_ok_mv", "artist": "Ariana Grande", "title": "Ariana Grande - hate that i made you love me (Official Music Video)", "published_date": "2026-12-12", "popularity": 3, "virality": 3, "duration_seconds": 221},
                    ],
                }]
            }))
            st = {"discovery": {}}
            with patch.object(cp, "DISCOVERY_JSON", disc_path), patch.object(cp, "CONCERTS", concerts):
                picked = cp.pick_next_discovery(st, top_tier_only=True)
            self.assertEqual(picked["video_id"], "v_ok_mv")
            self.assertEqual(st["discovery"]["v_dup_live"]["status"], "skipped")
            self.assertEqual(st["discovery"]["v_dup_live"]["skip_reason"], "covered_by_concert")

    def test_dedup_index_blocks_duplicate_mv_and_covered_live_before_preview(self):
        import json, tempfile
        from pathlib import Path
        from workflow.dedup import build_dedup_index, check_duplicate, extract_dedup_fields

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            concerts = root / "concerts"
            # Published MV: Lady Gaga - Telephone
            sel = concerts / "selection_singles"
            (sel / "songs" / "youtube_EVBsypHzF3U" / "post").mkdir(parents=True)
            (sel / "concert.json").write_text(json.dumps({"artist": "Various", "input_kind": "single"}))
            (sel / "setlist.json").write_text(json.dumps({
                "items": [{
                    "name": "youtube_EVBsypHzF3U",
                    "artist": "Lady Gaga",
                    "title": "Lady Gaga - Telephone ft. Beyoncé (Official Music Video)",
                    "kind": "song",
                }]
            }))
            (sel / "songs" / "youtube_EVBsypHzF3U" / "post" / "publish.json").write_text(
                json.dumps({"bvid": "BV1GAGA001"})
            )
            # Published Full Concert: Grammys 2026 (Olivia Dean - Man I Need)
            g26 = concerts / "grammys_2026"
            (g26 / "songs" / "09_man_i_need" / "post").mkdir(parents=True)
            (g26 / "concert.json").write_text(json.dumps({
                "artist": "Various Artists", "date": "2026-02-01", "title": "2026第68届格莱美"
            }))
            (g26 / "setlist.json").write_text(json.dumps({
                "items": [
                    {"name": "01_apt", "artist": "ROSÉ & Bruno Mars", "title": "APT.", "kind": "song"},
                    {"name": "09_man_i_need", "artist": "Olivia Dean", "title": "Man I Need", "kind": "song"},
                ]
            }))
            (g26 / "songs" / "09_man_i_need" / "post" / "publish.json").write_text(
                json.dumps({"bvid": "BV1GRAM026"})
            )

            idx_path = root / "dedup_index.json"
            idx = build_dedup_index(concerts_dir=concerts, save_path=idx_path)
            self.assertTrue(idx_path.is_file())
            self.assertEqual(idx["count"], 3)

            # Explicit MV duplicate -> blocked
            c_mv = extract_dedup_fields(
                artist="Lady Gaga",
                title="Lady Gaga - Telephone ft. Beyoncé (Explicit) (Official Music Video)",
                youtube_id="GQ95z6ywcBY",
            )
            hit_mv = check_duplicate(c_mv, idx)
            self.assertIsNotNone(hit_mv)
            self.assertEqual(hit_mv["reason"], "duplicate_mv")

            # Live clip from covered Grammys 2026 -> blocked
            c_gram = extract_dedup_fields(
                artist="Olivia Dean",
                title="Olivia Dean - Man I Need (Live From The 68th Grammy Awards / 2026)",
                date="2026-02-05",
                youtube_id="JUGCQK8dUhc",
            )
            hit_gram = check_duplicate(c_gram, idx)
            self.assertIsNotNone(hit_gram)
            self.assertEqual(hit_gram["reason"], "covered_by_concert")

            # Live clip from DIFFERENT 2026 event (BRIT Awards != GRAMMY Awards) -> ALLOWED!
            c_brit = extract_dedup_fields(
                artist="Olivia Dean",
                title="Olivia Dean - Man I Need (Live from The BRIT Awards 2026)",
                date="2026-03-01",
                youtube_id="MT5TB9HXVsY",
            )
            self.assertIsNone(check_duplicate(c_brit, idx))

            # Studio MV of Olivia Dean - Man I Need -> ALLOWED (not blocked by Grammy live!)
            c_od_mv = extract_dedup_fields(
                artist="Olivia Dean",
                title="Olivia Dean - Man I Need",
                youtube_id="oIv_Y2RPQ_A",
            )
            self.assertIsNone(check_duplicate(c_od_mv, idx))

            # Two different THE FIRST TAKE songs by same artist -> NOT falsely matched on "the first take"
            tft_a = extract_dedup_fields(artist="POTATO", title="POTATO - Ting Wai Klang Tang / THE FIRST TAKE", youtube_id="HC4J0QS4_mg")
            tft_b = extract_dedup_fields(artist="POTATO", title="POTATO - LOOP / THE FIRST TAKE", youtube_id="iJWmDOh2nqs")
            self.assertEqual(tft_a["media_kind"], "live")
            self.assertNotIn("the first take", tft_a["song_keys"])
            self.assertIsNone(check_duplicate(tft_b, {"records": [{"key": "disc_HC4J0QS4_mg/01", "status": "published", "is_full_concert": False, **tft_a}]}))


if __name__ == "__main__":
    unittest.main()
