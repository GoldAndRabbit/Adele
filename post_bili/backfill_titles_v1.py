"""Resumable historical Bilibili title backfill to CTR-first v1.0 Final (`workflow/bili_title.py`).

Uses `post_bili.edit_title.sync()` (preserving full description, 16:9 + 4:3 covers, and video CIDs),
strictly skips permanently blocked artists (Linkin Park) and special minimalist concerts (`taylor_eras_la_2023`),
paces requests safely (32–48s) with automatic cooldown on Bilibili `-702 / 412 / 429` rate limits.

Usage:
    .venv/bin/python -m post_bili.backfill_titles_v1 --dry-run
    .venv/bin/python -m post_bili.backfill_titles_v1 --run --min-delay 32 --max-delay 48
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import random
import time
from zoneinfo import ZoneInfo

from post_bili import edit_title
from post_bili.receipt import current_receipt
from post_bili.upload import dump, load_post
from workflow.bili_title import VERSION, detect_content_genre, for_post
from workflow.compliance import is_blocked_artist
from workflow.live.paths import CONCERTS, ROOT, Concert, read_json, write_json

WORK_DIR = ROOT / "work/backfill_titles_v1_1_20261214"
STATE_PATH = WORK_DIR / "state.json"

EXCLUDED_CONCERTS = {
    "taylor_eras_la_2023",       # P2 special minimalist workflow (`霉霉《<歌名>》` + empty desc + no line-2 cover)
    "taylor_eras_extended_2023", # 43/43 old archives are state=-4 locked; re-uploading fresh in minimalist mode
}

TIER0_CONCERTS = {
    "ariana_eternal_sunshine_tour_2026": 0,
    "dualipa_mexico2025": 1,
    "olivia_acl_lclxvyamuce": 2,
    "olivia_lolla_brasil_2025": 3,
    "olivia_glastonbury_2025": 4,
    "an_audience_with_adele_2021": 5,
    "adele_one_night_only_2021": 6,
}


def _now_iso():
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


def collect_targets():
    """Collect all live published archives whose title differs from CTR-first v1.0, ordered by ROI tier."""
    rows = []
    seen_bvids = set()
    for p in sorted(CONCERTS.iterdir()):
        if not p.is_dir() or p.name in EXCLUDED_CONCERTS or not (p / "setlist.json").is_file():
            continue
        slug = p.name
        try:
            c = Concert(slug)
            cinfo = read_json(c.info, {}) or {}
            items = c.song_items()
        except Exception:
            continue
        for it in items:
            nm = it["name"]
            if is_blocked_artist(it.get("artist"), it.get("title"), slug):
                continue
            d = c.song_dir(it)
            pub = read_json(d / "post/publish.json", {}) or {}
            bvid = pub.get("bvid") or (pub.get("bilibili") or {}).get("bvid")
            aid = pub.get("aid") or (pub.get("bilibili") or {}).get("aid")
            if not bvid:
                continue
            rec = {"bvid": bvid, "aid": aid, "title": pub.get("title"), "submitted_at": pub.get("submitted_at")}
            bvid = rec["bvid"]
            if bvid in seen_bvids:
                continue
            seen_bvids.add(bvid)

            bu_path = d / "post/bili_upload.json"
            if not bu_path.is_file():
                continue
            bu = read_json(bu_path, {}) or {}
            old_title = (bu.get("标题") or rec.get("title") or "").strip()
            try:
                post, _, _ = load_post(d)
                new_title = for_post(d, post)
            except Exception:
                continue
            if not new_title or new_title == old_title:
                continue

            artist = str(it.get("artist") or cinfo.get("artist") or "")
            title_s = str(it.get("title") or nm)
            perf = post.get("performance") or {}
            genre = detect_content_genre(
                artist,
                str((post.get("song") or {}).get("artist_zh") or cinfo.get("artist_zh") or ""),
                str(perf.get("event_en") or cinfo.get("title_en") or ""),
                str(perf.get("event_zh") or perf.get("event") or cinfo.get("title_zh") or ""),
                title_s,
                slug,
            )
            sub_at = str(rec.get("submitted_at") or "")

            # Priority buckets:
            # 0 = Ariana Eternal Sunshine 22 live singles (align with 00_full_concert!)
            # 1 = Rihanna Super Bowl / Dua Lipa Mexico / Olivia Lollapalooza Brasil
            # 2 = Non-Western genre pollution fixes (HKT48, K-Pop, Game OST)
            # 3 = Remaining library (newest first)
            low_all = f"{slug} {artist} {title_s} {old_title}".lower()
            if slug in TIER0_CONCERTS:
                bucket = TIER0_CONCERTS[slug]
            elif "super bowl" in low_all or "超级碗" in low_all or "live from mexico" in low_all or "lollapalooza brasil" in low_all:
                bucket = 1
            elif genre in ("jpop", "kpop", "game_ost"):
                bucket = 2
            else:
                bucket = 3

            rows.append({
                "key": f"{slug}/{nm}",
                "bvid": bvid,
                "aid": rec["aid"],
                "dir": str(d.resolve()),
                "genre": genre,
                "bucket": bucket,
                "submitted_at": sub_at,
                "old_title": old_title,
                "new_title": new_title,
            })

    # Sort: bucket ascending (0 -> 1 -> 2 -> 3), then newest submitted_at first!
    rows.sort(key=lambda r: (r["bucket"], tuple(-ord(ch) for ch in (r["submitted_at"] or "")), r["key"]))
    return rows


def run_backfill(*, dry_run=False, min_delay=32.0, max_delay=48.0, limit=None):
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    state = read_json(STATE_PATH, {"rule_version": VERSION, "done": {}, "skipped": {}, "failed": {}})
    if state.get("rule_version") != VERSION:
        state = {"rule_version": VERSION, "done": {}, "skipped": {}, "failed": {}}

    targets = collect_targets()
    pending = [r for r in targets if r["bvid"] not in state["done"] and r["bvid"] not in state["skipped"]]
    if limit:
        pending = pending[:limit]

    print(f"BACKFILL TITLES v1 ({VERSION}): total_diff={len(targets)}, pending={len(pending)}, already_done={len(state['done'])}", flush=True)
    if dry_run:
        by_bucket = {}
        for r in pending:
            by_bucket[r["bucket"]] = by_bucket.get(r["bucket"], 0) + 1
        print("By priority bucket (0=Ariana, 1=Hero/Dua/Olivia, 2=Non-Western, 3=Rest):", by_bucket)
        for idx, r in enumerate(pending[:25], 1):
            print(f"[{idx:2d}] B{r['bucket']} ({r['genre']}) {r['bvid']} {r['key']}")
            print(f"     OLD: {r['old_title']}")
            print(f"     NEW: {r['new_title']}")
        return

    cooldown_hits = 0
    for idx, r in enumerate(pending, 1):
        bvid = r["bvid"]
        d = Path(r["dir"])
        print(f"[{idx}/{len(pending)}] B{r['bucket']} {r['key']} ({bvid}) -> {r['new_title']}", flush=True)
        try:
            pub = read_json(d / "post/publish.json", {}) or {}
            explicit_rec = (
                {"bvid": pub.get("bvid"), "aid": pub.get("aid"), "video": pub.get("video"), "title": pub.get("title")}
                if pub.get("bvid") and pub.get("aid") else None
            )
            res = edit_title.sync(d, r["new_title"], WORK_DIR, receipt=explicit_rec)
            # Sync local bili_upload.json title to match live verified title
            bu_p = d / "post/bili_upload.json"
            if bu_p.is_file():
                bu = read_json(bu_p, {}) or {}
                bu["标题"] = r["new_title"]
                bu_p.write_text(dump(bu), encoding="utf-8")
            state["done"][bvid] = {
                "key": r["key"],
                "old_title": r["old_title"],
                "new_title": r["new_title"],
                "verified_at": _now_iso(),
                "changed": res.get("changed"),
            }
            state["failed"].pop(bvid, None)
            cooldown_hits = 0
            write_json(STATE_PATH, state)
            print(f"   -> OK ({res.get('status')})", flush=True)
        except Exception as exc:
            msg = str(exc)
            print(f"   -> ERR: {msg}", flush=True)
            if any(code in msg for code in ("-702", "412", "429", "操作频繁", "请求过于频繁")):
                cooldown_hits += 1
                wait_s = min(3600, 600 * cooldown_hits)
                print(f"   -> RATE LIMIT COOLDOWN ({cooldown_hits}): sleeping {wait_s}s...", flush=True)
                state["paused_reason"] = f"rate_limit_cooldown_{wait_s}s @ {_now_iso()}"
                write_json(STATE_PATH, state)
                time.sleep(wait_s)
                state["paused_reason"] = None
                continue
            if any(code in msg for code in ("10010", "已删除", "已锁定", "-100")):
                state["skipped"][bvid] = {"key": r["key"], "reason": msg[:180], "at": _now_iso()}
            else:
                state["failed"][bvid] = {"key": r["key"], "error": msg[:240], "at": _now_iso()}
            write_json(STATE_PATH, state)

        if idx < len(pending):
            delay = random.uniform(min_delay, max_delay)
            time.sleep(delay)

    print(f"BACKFILL TITLES v1 DONE: done={len(state['done'])}, skipped={len(state['skipped'])}, failed={len(state['failed'])}", flush=True)


def sync_history_archives(*, dry_run=False, min_delay=26.0, max_delay=40.0, limit=None):
    """Upgrade live historical `publish-history/stale-*.json` archives (Oct–Nov first-gen uploads)
    with their song's latest Cover v3 (16:9 + 4:3) AND CTR-first v1.1 Title in a SINGLE edit per archive."""
    from post_bili import edit_cover
    from post_bili.rebuild_collections import fetch_live_pubed_archives
    from workflow.live.paths import POSTS

    hist_work = ROOT / "work/sync_history_archives_20261215"
    hist_work.mkdir(parents=True, exist_ok=True)
    hist_state_p = hist_work / "state.json"
    state = read_json(hist_state_p, {"rule_version": VERSION, "done": {}, "skipped": {}, "failed": {}})

    raw_online = fetch_live_pubed_archives()
    online = {a["bvid"]: a for a in (raw_online.values() if isinstance(raw_online, dict) else raw_online) if a.get("bvid")}

    rows = []
    seen = set()
    for hp in sorted(POSTS.rglob("publish-history/*.json")):
        rec = read_json(hp, {})
        if not isinstance(rec, dict):
            continue
        bvid = rec.get("bvid")
        aid = rec.get("aid")
        if not bvid or not aid or bvid in seen or bvid not in online:
            continue
        seen.add(bvid)
        live = online[bvid]
        live_title = str(live.get("title") or "")
        if is_blocked_artist(live_title, hp.parent.parent.parent.name):
            continue
        song_dir = hp.parent.parent.parent
        bu_p = song_dir / "post/bili_upload.json"
        if not bu_p.is_file():
            continue
        bu = read_json(bu_p, {}) or {}
        cov16 = str(bu.get("封面16:9") or "")
        cov43 = str(bu.get("封面4:3") or "")
        if not cov16 or not cov43 or not Path(cov16).is_file() or not Path(cov43).is_file():
            continue
        try:
            post, _, _ = load_post(song_dir)
            new_title = for_post(song_dir, post)
        except Exception:
            new_title = str(bu.get("标题") or "").strip()
        if not new_title or len(new_title) > 80:
            continue
        rows.append({
            "bvid": bvid,
            "aid": int(aid),
            "dir": str(song_dir.resolve()),
            "song": song_dir.name,
            "old_title": live_title,
            "new_title": new_title,
            "receipt": rec,
        })

    pending = [r for r in rows if r["bvid"] not in state["done"] and r["bvid"] not in state["skipped"]]
    if limit:
        pending = pending[:limit]
    print(f"SYNC_HISTORY: total={len(rows)}, pending={len(pending)}, done={len(state['done'])}", flush=True)
    if dry_run:
        for i, r in enumerate(pending[:20], 1):
            print(f"[{i:2d}] {r['bvid']} {r['song']} | {r['old_title'][:38]} -> {r['new_title'][:45]}")
        return

    cooldown_hits = 0
    for idx, r in enumerate(pending, 1):
        bvid = r["bvid"]
        d = Path(r["dir"])
        rec_p = hist_work / "records" / f"{bvid}.json"
        rec_p.parent.mkdir(parents=True, exist_ok=True)
        print(f"[{idx}/{len(pending)}] HIST {bvid} ({r['song']}) -> {r['new_title']}", flush=True)
        try:
            res = edit_cover.sync(
                d, hist_work / "online-before",
                receipt=r["receipt"],
                record_path=rec_p,
                title=r["new_title"],
                retry_unconfirmed=True,
            )
            state["done"][bvid] = {
                "song": r["song"],
                "old_title": r["old_title"],
                "new_title": r["new_title"],
                "verified_at": _now_iso(),
                "status": res.get("status"),
            }
            state["failed"].pop(bvid, None)
            cooldown_hits = 0
            write_json(hist_state_p, state)
            print(f"   -> OK ({res.get('status')})", flush=True)
        except Exception as exc:
            msg = str(exc)
            print(f"   -> ERR: {msg}", flush=True)
            if any(code in msg for code in ("-702", "412", "429", "操作频繁", "请求过于频繁")):
                cooldown_hits += 1
                wait_s = min(3600, 600 * cooldown_hits)
                print(f"   -> RATE LIMIT COOLDOWN ({cooldown_hits}): sleeping {wait_s}s...", flush=True)
                time.sleep(wait_s)
                continue
            if any(code in msg for code in ("10010", "已删除", "已锁定", "-100")):
                state["skipped"][bvid] = {"song": r["song"], "reason": msg[:180], "at": _now_iso()}
            else:
                state["failed"][bvid] = {"song": r["song"], "error": msg[:240], "at": _now_iso()}
            write_json(hist_state_p, state)
        if idx < len(pending):
            time.sleep(random.uniform(min_delay, max_delay))

    print(f"SYNC_HISTORY_DONE: done={len(state['done'])}, skipped={len(state['skipped'])}, failed={len(state['failed'])}", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="仅预览待更新标题清单，不提交 B 站")
    ap.add_argument("--run", action="store_true", help="开始执行线上历史标题回溯更新")
    ap.add_argument("--sync-history", action="store_true", help="升级历史 publish-history 线上稿件的封面(16:9+4:3)与新版标题")
    ap.add_argument("--min-delay", type=float, default=32.0)
    ap.add_argument("--max-delay", type=float, default=48.0)
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    if args.sync_history:
        sync_history_archives(
            dry_run=args.dry_run or not args.run,
            min_delay=args.min_delay,
            max_delay=args.max_delay,
            limit=args.limit,
        )
        return
    run_backfill(
        dry_run=args.dry_run or not args.run,
        min_delay=args.min_delay,
        max_delay=args.max_delay,
        limit=args.limit,
    )


if __name__ == "__main__":
    main()
