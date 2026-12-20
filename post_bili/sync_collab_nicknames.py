"""Resumable refresh of covers & titles for multi-artist collabs, Line-1 `ft.` stripping,
and nickname updates (`盆栽哥 -> 盆栽`, `插排姐 -> 插排`).

Reads `work/collab_nickname_refresh_20261216/plan.json` produced by the full offline metadata scan.
- Phase A: Re-renders local unpublished covers (so future uploads never carry `ft.` on Line 1 or old nicknames).
- Phase B: Re-renders live affected covers (preserving hand-picked raw frames when available) and syncs
           BOTH 16:9+4:3 covers AND the new multi-artist/nickname title in ONE single Bilibili edit.
- Phase C: Syncs remaining live title-only upgrades (e.g. `Forever` 4-artist title, `盆栽`/`插排` titles).

Usage:
    .venv/bin/python -m post_bili.sync_collab_nicknames --run --min-delay 28 --max-delay 42
"""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import random
import time
from zoneinfo import ZoneInfo

from post_bili import edit_cover, edit_title
from workflow.bili_title import strip_featured_from_title
from workflow.compliance import is_blocked_artist
from workflow.continuous_pipeline import Concert, stage_local_cover_v2, sync_bundle_after_cover_release
from workflow.cover_v2 import clean_cover_subtitle, render_v2_cover, select_and_render_v2
from workflow.live.package import compact_cover_title
from workflow.live.paths import ROOT, read_json, write_json

WORK_DIR = ROOT / "work/collab_nickname_refresh_20261216"
PLAN_PATH = WORK_DIR / "plan.json"
STATE_PATH = WORK_DIR / "sync_state.json"
BACKUP_ROOT = WORK_DIR / "backups"

# Preserved user hand-picked clean source frames (never overwrite these chosen moments!)
PINNED_RAW_FRAMES = {
    ("weeknd_bbma_2021_save_your_tears", "01_save_your_tears"): (
        ROOT / "work/manual_cover_pick_weeknd_20261215/weeknd_bbma_2021_save_your_tears/t_054.0.png",
        False,
    ),
    ("weeknd_brit_2021_save_your_tears", "01_save_your_tears"): (
        ROOT / "work/manual_cover_pick_weeknd_20261215/weeknd_brit_2021_save_your_tears/t_032.5.png",
        False,
    ),
    ("weeknd_jingle_ball_2020_save_your_tears", "01_save_your_tears"): (
        ROOT / "work/manual_cover_pick_weeknd_20261215/weeknd_jingle_ball_2020_save_your_tears/t_017.5.png",
        False,
    ),
}


def _now_iso():
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


def _find_clean_raw_frame(c: Concert, it: dict):
    """Return `(frame_path, clean_logos_bool)` ONLY for user-pinned frames or crisp verified raw frames."""
    key = (c.slug, it["name"])
    if key in PINNED_RAW_FRAMES:
        fp, cl = PINNED_RAW_FRAMES[key]
        if fp.is_file():
            return fp, cl
    # Force fresh Cover v3.1 selection for concerts whose legacy frames were blurry/far/watermarked
    if c.slug.startswith("chappell_"):
        return None, True
    d = c.song_dir(it)
    masters = read_json(d / "covers/ai/masters.json", []) or []
    if isinstance(masters, list) and masters and isinstance(masters[0], dict):
        orig = masters[0].get("original_reference")
        if orig:
            op = Path(orig) if Path(orig).is_absolute() else (d / "covers/ai" / orig)
            if op.is_file():
                try:
                    import cv2
                    from workflow.cover_v2 import detect_faces_with_features, _face_sharpness_160
                    bgr = cv2.imread(str(op))
                    if bgr is not None:
                        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                        faces = detect_faces_with_features(bgr)
                        if float(gray.mean()) >= 34.0 and faces and faces[0]["box"][3] >= 0.13 and _face_sharpness_160(bgr, faces[0]["box"]) >= 50.0:
                            return op, True
                except Exception:
                    pass
    return None, True


def _rerender_and_stage(slug: str, song_name: str, *, tag: str = "v3_collab1216"):
    c = Concert(slug)
    it = c.item(song_name)
    out = WORK_DIR / "renders" / slug / song_name
    out.mkdir(parents=True, exist_ok=True)
    p16 = out / "cover_16x9.jpg"
    p43 = out / "cover_4x3.jpg"

    title = strip_featured_from_title(compact_cover_title(c, it))
    subtitle = clean_cover_subtitle(c, it)
    raw_fp, clean_logos = _find_clean_raw_frame(c, it)

    im16 = im43 = None
    if raw_fp is not None:
        im16, _ = render_v2_cover(
            raw_fp, title, subtitle, size=(1920, 1080), with_badge=True, allow_relaxed=True, clean_logos=clean_logos
        )
        im43, _ = render_v2_cover(
            raw_fp, title, subtitle, size=(1600, 1200), with_badge=True, allow_relaxed=True, clean_logos=clean_logos
        )

    if im16 is None or im43 is None:
        res = select_and_render_v2(c, it, out, title_override=title, subtitle_override=subtitle)
        im16 = res["image"]
        im43 = res.get("image_4x3")
        if im43 is None:
            im43, _ = render_v2_cover(
                res["selected_frame"], title, subtitle, size=(1600, 1200), with_badge=True, allow_relaxed=True
            )

    im16.save(p16, format="JPEG", quality=95, subsampling=0)
    im43.save(p43, format="JPEG", quality=94, subsampling=0)
    staged = stage_local_cover_v2(c, it, p16, tag, prebuilt_4x3_path=p43)
    sync_bundle_after_cover_release(c, it, staged)
    return title, subtitle, staged


def _is_rate_limit(err_msg: str) -> bool:
    s = str(err_msg or "")
    return any(tok in s for tok in ("21540", "-702", "412", "429", "过于频繁", "频控", "冷却"))


def run_sync(min_delay: float = 28.0, max_delay: float = 42.0, skip_unpublished: bool = False):
    plan = read_json(PLAN_PATH, {}) or {}
    state = read_json(STATE_PATH, {"unpub_done": {}, "cover_done": {}, "title_done": {}, "errors": {}})
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)

    # Phase A: Local unpublished covers (zero Bilibili API calls!)
    if not skip_unpublished:
        unpub = plan.get("unpub_need_cover") or []
        print(f"=== Phase A: Re-rendering {len(unpub)} unpublished local covers ===", flush=True)
        for i, row in enumerate(unpub, 1):
            key = f"{row['slug']}/{row['song']}"
            if key in state["unpub_done"]:
                continue
            if is_blocked_artist(" ".join(row.get("artists") or []), row.get("raw_title")):
                continue
            try:
                t, sub, _ = _rerender_and_stage(row["slug"], row["song"])
                state["unpub_done"][key] = {"at": _now_iso(), "title": t, "sub": sub}
                write_json(STATE_PATH, state)
                print(f"  [A {i}/{len(unpub)}] OK {key} -> {t!r} / {sub!r}", flush=True)
            except Exception as exc:
                state["errors"][f"unpub:{key}"] = str(exc)[:300]
                write_json(STATE_PATH, state)
                print(f"  [A {i}/{len(unpub)}] ERR {key}: {exc}", flush=True)

    # Phase B: Live Cover (16:9 + 4:3) + Title in ONE single edit
    live_ct = plan.get("live_need_cover_and_title") or []
    print(f"\n=== Phase B: Syncing {len(live_ct)} live Cover+Title updates ===", flush=True)
    rl_streak = 0
    for i, row in enumerate(live_ct, 1):
        bvid = row["bvid"]
        key = f"{row['slug']}/{row['song']}"
        if bvid in state["cover_done"]:
            continue
        if is_blocked_artist(" ".join(row.get("artists") or []), row.get("raw_title")):
            continue
        try:
            t, sub, _ = _rerender_and_stage(row["slug"], row["song"])
        except Exception as exc:
            state["errors"][f"cover:{bvid}"] = str(exc)[:300]
            write_json(STATE_PATH, state)
            print(f"  [B {i}/{len(live_ct)}] RENDER_ERR {bvid} {key}: {str(exc)[:200]}", flush=True)
            continue
        while True:
            try:
                c = Concert(row["slug"])
                d = c.song_dir(c.item(row["song"]))
                fresh_bu = read_json(d / "post/bili_upload.json", {}) or {}
                new_title = fresh_bu.get("标题") or row["new_title"]
                # Always pass canonical title unconditionally so Cover (16:9 + 4:3) + Title go out in ONE single edit!
                res = edit_cover.sync(
                    d,
                    BACKUP_ROOT / f"{row['slug']}__{row['song']}",
                    title=new_title,
                    allow_published_fallback=True,
                )
                state["cover_done"][bvid] = {
                    "at": _now_iso(), "key": key, "title": new_title, "cover_title": t, "cover_sub": sub,
                    "status": res.get("status"),
                }
                state["errors"].pop(f"cover:{bvid}", None)
                write_json(STATE_PATH, state)
                rl_streak = 0
                print(f"  [B {i}/{len(live_ct)}] OK {bvid} {key} -> {t!r}/{sub!r} | {new_title}", flush=True)
                time.sleep(random.uniform(min_delay, max_delay))
                break
            except Exception as exc:
                msg = str(exc)
                if _is_rate_limit(msg):
                    rl_streak += 1
                    wait_s = min(3600, 600 * rl_streak)
                    print(f"  [B {i}/{len(live_ct)}] RATE_LIMIT ({rl_streak}) on {bvid}: sleeping {wait_s}s ({msg[:120]})", flush=True)
                    time.sleep(wait_s)
                    continue
                state["errors"][f"cover:{bvid}"] = msg[:300]
                write_json(STATE_PATH, state)
                print(f"  [B {i}/{len(live_ct)}] ERR {bvid} {key}: {msg[:200]}", flush=True)
                break

    # Phase C: Live Title-only updates (multi-artist titles like Forever + nickname renames + compact artist slugs)
    live_to = plan.get("live_need_title_only") or []
    print(f"\n=== Phase C: Syncing {len(live_to)} live Title-only updates ===", flush=True)
    title_backup_dir = WORK_DIR / "title_backups"
    title_backup_dir.mkdir(parents=True, exist_ok=True)
    for i, row in enumerate(live_to, 1):
        bvid = row["bvid"]
        key = f"{row['slug']}/{row['song']}"
        if bvid in state["title_done"] or bvid in state["cover_done"]:
            continue
        if is_blocked_artist(" ".join(row.get("artists") or []), row.get("new_title")):
            continue
        from workflow.live.paths import POSTS
        d = POSTS / row["slug"] / row["song"]
        fresh_bu = read_json(d / "post/bili_upload.json", {}) or {}
        new_title = fresh_bu.get("标题") or row["new_title"]
        c16 = str(fresh_bu.get("封面16:9") or "")
        c43 = str(fresh_bu.get("封面4:3") or "")
        needs_cover_upgrade = (
            row["song"] != "00_full_concert"
            and (("_v2_" not in c16) or ("fullbleed" not in c43) or not Path(c16).is_file() or not Path(c43).is_file())
        )
        if needs_cover_upgrade:
            try:
                _rerender_and_stage(row["slug"], row["song"])
                fresh_bu = read_json(d / "post/bili_upload.json", {}) or {}
                new_title = fresh_bu.get("标题") or new_title
            except Exception as exc:
                print(f"  [C {i}/{len(live_to)}] COVER_UPGRADE_WARN {bvid} {key}: {str(exc)[:140]}", flush=True)
                needs_cover_upgrade = False
        while True:
            try:
                if needs_cover_upgrade:
                    res = edit_cover.sync(
                        d,
                        BACKUP_ROOT / f"{row['slug']}__{row['song']}",
                        title=new_title,
                        allow_published_fallback=True,
                    )
                    state["cover_done"][bvid] = {"at": _now_iso(), "key": key, "title": new_title, "status": res.get("status")}
                else:
                    res = edit_title.sync(d, new_title, title_backup_dir)
                    state["title_done"][bvid] = {"at": _now_iso(), "key": key, "title": new_title, "status": res.get("status")}
                state["errors"].pop(f"title:{bvid}", None)
                write_json(STATE_PATH, state)
                rl_streak = 0
                mode_tag = "COVER+TITLE" if needs_cover_upgrade else "TITLE"
                print(f"  [C {i}/{len(live_to)}] OK [{mode_tag}] {bvid} {key} -> {new_title}", flush=True)
                time.sleep(random.uniform(min_delay, max_delay))
                break
            except Exception as exc:
                msg = str(exc)
                if _is_rate_limit(msg):
                    rl_streak += 1
                    wait_s = min(3600, 600 * rl_streak)
                    print(f"  [C {i}/{len(live_to)}] RATE_LIMIT ({rl_streak}) on {bvid}: sleeping {wait_s}s ({msg[:120]})", flush=True)
                    time.sleep(wait_s)
                    continue
                state["errors"][f"title:{bvid}"] = msg[:300]
                write_json(STATE_PATH, state)
                print(f"  [C {i}/{len(live_to)}] ERR {bvid} {key}: {msg[:200]}", flush=True)
                break

    print(
        f"\nSYNC_COLLAB_NICKNAMES_ALL_DONE: unpub={len(state['unpub_done'])} "
        f"cover={len(state['cover_done'])} title={len(state['title_done'])} err={len(state['errors'])}",
        flush=True,
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", action="store_true", help="Execute cover & title refresh")
    ap.add_argument("--min-delay", type=float, default=28.0)
    ap.add_argument("--max-delay", type=float, default=42.0)
    ap.add_argument("--skip-unpublished", action="store_true")
    args = ap.parse_args()
    if args.run:
        run_sync(args.min_delay, args.max_delay, skip_unpublished=args.skip_unpublished)


if __name__ == "__main__":
    main()
