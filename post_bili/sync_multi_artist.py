"""Sync online multi-artist (2–5 non-group) Bilibili videos to the updated full-name title & co-frame cover rules.

Usage:
    .venv/bin/python -m post_bili.sync_multi_artist --bvids BV15hCWzHEiy,BV1sDCWzBEUn
    .venv/bin/python -m post_bili.sync_multi_artist --run
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import random
import tempfile
import time
from zoneinfo import ZoneInfo

import cv2

from post_bili import edit_cover, edit_title
from post_bili.receipt import current_receipt
from post_bili.rebuild_collections import fetch_live_pubed_archives
from workflow.artist_credit import resolved_chinese_artist
from workflow.bili_title import build_title, posting_artist, split_artist_names, title_events
from workflow.cover_v2 import _co_lead_faces, detect_faces_with_features, select_and_render_v2
from workflow.delivery_bundle import write_bundle
from workflow.live.paths import CONCERTS, ROOT, Concert, read_json, write_json

WORK_DIR = ROOT / "work/multi_artist_sync_20261211"
STATE_PATH = WORK_DIR / "state.json"
SNAPSHOT_PATH = ROOT / "work/live_archives_snapshot_20261211.json"

PRIORITY_BVIDS = [
    "BV15hCWzHEiy",  # Lady Gaga & Bruno Mars - Die With A Smile
    "BV1sDCWzBEUn",  # BLACKPINK & Selena Gomez - Ice Cream
    "BV1S71vz2EkG",  # HKT48 & Kishidan
    "BV1EsWC6EEmq",  # ROSÉ & Bruno Mars - APT.
    "BV1aRsG6nETS",  # Lady Gaga & Bruno Mars - California Dreamin'
    "BV1XoWk6qEQr",  # Olivia Rodrigo & Robert Smith - Friday I'm in Love
    "BV12JsG65E9Z",  # Olivia Rodrigo & Robert Smith - Just Like Heaven
]


def _now_iso():
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


def _resolve_cover_path(song_dir):
    up = read_json(song_dir / "post/bili_upload.json", {})
    cov = up.get("bili 16x9封面路径")
    if cov:
        p = Path(cov)
        if not p.is_absolute():
            p = ROOT / p
        if p.is_file():
            return p
    pub = read_json(song_dir / "post/publish.json", {})
    if pub.get("cover") and Path(pub["cover"]).is_file():
        return Path(pub["cover"])
    return None


def _count_co_faces(img_path):
    if not img_path or not Path(img_path).is_file():
        return 0
    bgr = cv2.imread(str(img_path))
    if bgr is None:
        return 0
    faces = detect_faces_with_features(bgr)
    return len(_co_lead_faces(faces, min_fh=0.055, area_ratio=0.14, allow_profile=True))


def build_targets(*, refresh_live=False, only_bvids=None):
    if refresh_live or not SNAPSHOT_PATH.is_file():
        pubed = fetch_live_pubed_archives()
        live_by_bvid = {v["bvid"]: {**v, "aid": aid} for aid, v in pubed.items() if v.get("bvid")}
    else:
        snap = read_json(SNAPSHOT_PATH, {}) or {}
        live_by_bvid = {a["bvid"]: a for a in (snap.get("all") or []) if a.get("bvid")}

    oct1 = int(datetime(2026, 10, 1).timestamp())
    only_set = set(only_bvids) if only_bvids else None
    targets = []

    for cdir in sorted(CONCERTS.iterdir()):
        if not cdir.is_dir() or not (cdir / "setlist.json").is_file():
            continue
        c = Concert(cdir.name)
        info = read_json(c.info, {})
        vp = read_json(cdir / "vertical_preview.json", {})
        for it in c.song_items():
            d = c.song_dir(it)
            rec = current_receipt(d)
            if not rec or not rec.get("bvid"):
                # Fallback check legacy receipt files
                bvid = None
                for fname in ("publish.json", "bili_published.json", "published.json", "receipt.json"):
                    p = d / "post" / fname
                    if p.is_file():
                        j = read_json(p, {})
                        bvid = j.get("bvid") or (j.get("bilibili") or {}).get("bvid") if isinstance(j, dict) else None
                        if bvid:
                            rec = j
                            break
            else:
                bvid = rec["bvid"]
            if not bvid or bvid not in live_by_bvid:
                continue
            if only_set and bvid not in only_set:
                continue
            live = live_by_bvid[bvid]
            ts = live.get("ptime") or live.get("ctime") or 0
            if not only_set and ts and ts < oct1:
                continue
            draft = read_json(d / "post_draft.json", {})
            if not draft:
                continue
            song = dict(draft.get("song") or {})
            reg = vp.get("cover_artist_en", {}).get(d.name)
            if reg:
                song["artist"] = reg
                if vp.get("cover_artist_zh", {}).get(d.name):
                    song["artist_zh"] = vp["cover_artist_zh"][d.name]
            art_zh, art_en = posting_artist(song, info)
            art_zh = resolved_chinese_artist(d, art_en, info.get("artist") or song.get("artist"), art_zh)
            names = split_artist_names(art_en)
            if not (2 <= len(names) <= 5) or any(n.casefold() == "friends" for n in names[1:]):
                continue

            tr = read_json(d / "title_translation.json", {})
            track = song.get("title") or song.get("title_song") or ""
            ev_en, ev_zh = title_events(info, draft.get("performance") or {})
            try:
                new_t = build_title(
                    art_zh, art_en, track, tr.get("title_zh") or song.get("title_zh"),
                    ev_zh, ev_en, nicknames=song.get("nicknames_zh"),
                )
            except ValueError:
                short_zh = ev_zh or info.get("cover_event_short") or (info.get("cover_copy") or {}).get("event_short") or ""
                if not short_zh and "grammy" in (ev_en or "").lower():
                    yr = str(info.get("date") or "")[:4]
                    short_zh = f"{yr}格莱美" if yr else "格莱美"
                try:
                    new_t = build_title(
                        art_zh, art_en, track, tr.get("title_zh") or song.get("title_zh"),
                        short_zh, ev_en, nicknames=song.get("nicknames_zh"),
                    )
                except Exception:
                    continue

            live_t = live.get("title") or ""
            title_needs = (new_t != live_t) and (
                "等" in live_t.replace("等串烧", "")
                or any(n.casefold() not in live_t.casefold() for n in names)
                or bool(only_set)
            )
            cov_p = _resolve_cover_path(d)
            cur_faces = _count_co_faces(cov_p)
            cover_needs = cur_faces < 2
            if not title_needs and not cover_needs:
                continue

            targets.append({
                "bvid": bvid,
                "aid": int(live.get("aid") or rec.get("aid") or 0),
                "concert": cdir.name,
                "song": it["name"],
                "dir": str(d),
                "artist_en": art_en,
                "n_artists": len(names),
                "old_title": live_t,
                "new_title": new_t,
                "title_needs": title_needs,
                "cur_faces": cur_faces,
                "cover_needs": cover_needs,
            })

    prio_map = {bv: i for i, bv in enumerate(PRIORITY_BVIDS)}
    targets.sort(key=lambda r: (prio_map.get(r["bvid"], 999), 0 if r["cover_needs"] else 1, r["concert"], r["song"]))
    return targets


def _update_review_and_bundle(concert_slug, song_name, new_title):
    """Clear stale multi-artist '等' override in review.json (or set concise title when needed) and resync bundle."""
    rev_path = CONCERTS / concert_slug / "review.json"
    if rev_path.is_file():
        rev = read_json(rev_path, {})
        entry = (rev.get("songs") or {}).get(song_name)
        if isinstance(entry, dict) and isinstance(entry.get("title"), str):
            old_ov = entry["title"]
            if "等" in old_ov.replace("等串烧", "") and old_ov != new_title:
                entry["title"] = new_title
                write_json(rev_path, rev)
    c = Concert(concert_slug)
    it = c.item(song_name)
    try:
        write_bundle(c, it)
    except Exception:
        # Ensure bili_upload.json still stays in sync even if legacy draft lacks optional fields
        d = c.song_dir(it)
        up_p = d / "post/bili_upload.json"
        if up_p.is_file():
            up = read_json(up_p, {})
            up["标题"] = new_title
            up["标题字符数"] = len(new_title)
            write_json(up_p, up)


def process_one(target, *, do_cover=True):
    bvid = target["bvid"]
    c = Concert(target["concert"])
    it = c.item(target["song"])
    d = c.song_dir(it)
    new_title = target["new_title"]
    rec = current_receipt(d) or {"bvid": bvid, "aid": target["aid"]}
    if not rec.get("aid"):
        rec["aid"] = target["aid"]
    if not rec.get("bvid"):
        rec["bvid"] = bvid

    # Fix Die With A Smile cached cover_copy event_short ("MV" -> "拉斯维加斯")
    if bvid == "BV15hCWzHEiy":
        mp = d / "covers/ai/masters.json"
        if mp.is_file():
            masters = read_json(mp, [])
            if isinstance(masters, list) and masters and isinstance(masters[0], dict):
                cc = masters[0].setdefault("cover_copy", {})
                if cc.get("event_short") in (None, "", "MV"):
                    cc["event_short"] = "拉斯维加斯"
                    write_json(mp, masters)

    _update_review_and_bundle(target["concert"], target["song"], new_title)

    updated_cover = False
    cov_note = "kept"
    if do_cover and target["cover_needs"]:
        info = read_json(d / "song.json", {})
        src = info.get("source_file") or read_json(c.info, {}).get("source_file")
        if src and Path(src).is_file():
            stamp = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%y%m%d%H%M")
            with tempfile.TemporaryDirectory() as tmp:
                res = select_and_render_v2(c, it, Path(tmp))
                tmp16 = Path(tmp) / "cand_16x9.jpg"
                tmp43 = Path(tmp) / "cand_4x3.jpg"
                res["image"].save(tmp16, format="JPEG", quality=94, subsampling=0)
                res["image_4x3"].save(tmp43, format="JPEG", quality=94, subsampling=0)
                new_faces = _count_co_faces(tmp16)
                if new_faces >= 2 and (res.get("qc_ok") or int(res.get("qc_score") or 0) >= 7):
                    ai_dir = d / "covers/ai"
                    ai_dir.mkdir(parents=True, exist_ok=True)
                    dst16 = ai_dir / f"bili_ai_16x9_{stamp}_coframe.jpg"
                    dst43 = ai_dir / f"bili_ai_4x3_{stamp}_coframe.jpg"
                    res["image"].save(dst16, format="JPEG", quality=94, subsampling=0)
                    res["image_4x3"].save(dst43, format="JPEG", quality=94, subsampling=0)
                    up_p = d / "post/bili_upload.json"
                    up_backup = up_p.read_text() if up_p.is_file() else None
                    up = read_json(up_p, {})
                    up["封面16:9"] = str(dst16)
                    up["封面4:3"] = str(dst43)
                    up["bili 16x9封面路径"] = str(dst16)
                    up["bili 4x3封面路径"] = str(dst43)
                    up["标题"] = new_title
                    up["标题字符数"] = len(new_title)
                    write_json(up_p, up)
                    # Atomic cover (16:9 + 4:3) + title update!
                    try:
                        edit_cover.sync(
                            d, WORK_DIR / "online-before",
                            title=new_title,
                            allow_published_fallback=True,
                            retry_unconfirmed=True,
                        )
                    except BaseException:
                        if up_backup is not None:
                            up_p.write_text(up_backup)
                        raise
                    updated_cover = True
                    cov_note = f"coframe_replaced(faces={new_faces},qc={res.get('qc_score')},t={res.get('new_time')})"
                else:
                    cov_note = f"no_better_coframe(faces={new_faces},qc={res.get('qc_score')})"
        else:
            cov_note = "no_source_video"

    if not updated_cover:
        edit_title.sync(d, new_title, WORK_DIR, receipt=rec)

    return {
        "status": "verified",
        "bvid": bvid,
        "title": new_title,
        "old_title": target["old_title"],
        "updated_cover": updated_cover,
        "cover_note": cov_note,
        "verified_at": _now_iso(),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bvids", help="逗号分隔的 BVID 列表（精准优先更新）")
    ap.add_argument("--run", action="store_true", help="批量更新全部待修的多人合作线上稿件")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-cover", action="store_true", help="仅修标题，不重选多人同框封面")
    ap.add_argument("--min-delay", type=float, default=25.0)
    ap.add_argument("--max-delay", type=float, default=35.0)
    args = ap.parse_args()

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    only_bvids = [x.strip() for x in args.bvids.split(",") if x.strip()] if args.bvids else None
    targets = build_targets(only_bvids=only_bvids)
    print(f"MULTI_ARTIST_SYNC: {len(targets)} targets (cover_candidates={sum(1 for t in targets if t['cover_needs'])})", flush=True)
    if args.dry_run or (not args.run and not only_bvids):
        for t in targets:
            print(f"  [{t['bvid']}] cov={'Y' if t['cover_needs'] else 'N'}(f={t['cur_faces']}) {t['concert']}/{t['song']}")
            print(f"     OLD: {t['old_title']}")
            print(f"     NEW: {t['new_title']}")
        return

    state = read_json(STATE_PATH, {"done": {}, "errors": {}, "status": "running"})
    state["status"] = "running"
    write_json(STATE_PATH, state)

    processed = 0
    for idx, t in enumerate(targets, 1):
        bv = t["bvid"]
        if bv in state.get("done", {}) and not only_bvids:
            continue
        if processed > 0:
            wait = random.uniform(args.min_delay, args.max_delay)
            print(f"  sleeping {wait:.1f}s...", flush=True)
            time.sleep(wait)
        print(f"[{idx}/{len(targets)}] {bv} {t['concert']}/{t['song']} (cov_need={t['cover_needs']})", flush=True)
        print(f"   NEW: {t['new_title']}", flush=True)
        try:
            res = process_one(t, do_cover=(not args.no_cover))
            state.setdefault("done", {})[bv] = res
            state.get("errors", {}).pop(bv, None)
            write_json(STATE_PATH, state)
            print(f"   -> OK ({res['cover_note']})", flush=True)
            processed += 1
        except BaseException as exc:
            msg = str(exc)
            print(f"   -> ERR: {msg}", flush=True)
            state.setdefault("errors", {})[bv] = {"error": msg[:400], "at": _now_iso()}
            if any(k in msg for k in ("-702", "412", "429", "频率", "封禁", "-101", "未登录")) or isinstance(exc, SystemExit):
                state["status"] = "paused_rate_limit"
                write_json(STATE_PATH, state)
                print("STOPPING due to rate limit / auth!", flush=True)
                return
            write_json(STATE_PATH, state)
            processed += 1

    state["status"] = "complete"
    state["finished_at"] = _now_iso()
    write_json(STATE_PATH, state)
    print(f"MULTI_ARTIST_SYNC DONE: done={len(state.get('done', {}))}, errors={len(state.get('errors', {}))}", flush=True)


if __name__ == "__main__":
    main()
