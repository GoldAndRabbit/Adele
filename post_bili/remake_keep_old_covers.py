"""Remake all A/B `keep_old` covers using their exact original frame + Cover v2 HD polish + new 2-line typography
(both 1920x1080 16:9 and true full-bleed 1440x1080 4:3), update Cover A/B UI, and replace live on Bilibili.

Usage:
    .venv/bin/python -m post_bili.remake_keep_old_covers --keys selection_singles/youtube_Dlh-dzB2U4Y
    .venv/bin/python -m post_bili.remake_keep_old_covers --run --min-delay 20 --max-delay 35
"""
import argparse
from datetime import datetime
from pathlib import Path
import random
import tempfile
import time
from zoneinfo import ZoneInfo

from post_bili import edit_cover
from post_bili.batch_replace_covers import stage_local_cover_v2, sync_bundle_after_cover_release
from post_bili.receipt import current_receipt
from workflow.compliance import is_blocked_artist
from workflow.cover_v2 import clean_cover_subtitle, extract_full_frame, render_v2_cover
from workflow.live.package import compact_cover_title
from workflow.live.paths import ROOT, Concert, read_json, write_json

AB_RUN_DIR = ROOT / "work/cover_ab/2612091210"
AB_INDEX_PATH = AB_RUN_DIR / "index.json"
AB_FALLBACKS_PATH = AB_RUN_DIR / "used_fallbacks.json"
WORK_DIR = ROOT / "work/remake_keep_old_20261212"
STATE_PATH = WORK_DIR / "state.json"

EXCLUDED_CONCERTS = {
    "taylor_eras_extended_2023",
    "taylor_eras_la_2023",
    "dark_souls_3_main_theme",
    "bloodborne_recording_session",
}
EXCLUDED_SONGS = {"cruel_summer_eras"}


def _now_iso():
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


def _resolve_old_frame(concert, item, tmp_dir):
    """Return `(frame_path, source_label, source_time)` for the song's winning old cover frame.

    Priority:
    1. Exact raw textless source frame (`masters[0]['original_reference']`, e.g. `references/source-*.png`)
    2. Exact `source_time` extracted fresh from full-res source video
    3. Legacy clean textless AI master (`masters[0]['file']`)
    """
    d = concert.song_dir(item)
    ai_dir = d / "covers/ai"
    masters = read_json(ai_dir / "masters.json", [])
    m0 = masters[0] if (isinstance(masters, list) and masters and isinstance(masters[0], dict)) else {}
    src_time = m0.get("source_time")

    # 1. Exact original raw frame saved before legacy FIBO
    orig_ref = m0.get("original_reference")
    if orig_ref:
        p = Path(orig_ref) if Path(orig_ref).is_absolute() else (ai_dir / orig_ref)
        if p.is_file():
            return p, "orig_ref", src_time

    # 2. Extract full-res frame from source video at exact source_time
    if src_time is not None:
        info = read_json(d / "song.json", {})
        src = info.get("source_file") or read_json(concert.info, {}).get("source_file")
        if src and Path(src).is_file():
            out_raw = Path(tmp_dir) / "old_src_frame.jpg"
            extract_full_frame(src, float(src_time), out_raw)
            if out_raw.is_file():
                return out_raw, "video_source_time", src_time

    # 3. Clean textless AI master fallback
    mfile = m0.get("file")
    if mfile:
        p = ai_dir / mfile
        if p.is_file():
            return p, "clean_master", src_time

    return None, "missing", src_time


TIER0_PRIORITY_KEYS = [
    "selection_singles/youtube_YSoT3T58QFY",   # Dua Lipa - Don't Start Now (LA 05:42)
    "selection_singles/youtube_OiC1rgCPmUQ",   # Dua Lipa - Dance The Night
    "selection_singles/youtube_RDRwqTNLGDs",   # Adele - Don't You Remember
    "selection_singles/youtube_JS2kenvaIuo",   # Adele - Someone Like You
    "selection_singles/youtube_hLQl3WQQoQ0",   # Adele - Someone Like You
    "selection_singles/youtube_NAc83CF8Ejk",   # Adele - Someone Like You
    "selection_singles/youtube_LwXQ7WUh-D0",   # Adele - I Drink Wine
    "singles/shape_of_you_bbc2018",            # Ed Sheeran - Shape of You (04:24)
    "singles/shape_of_you_grammys2017",        # Ed Sheeran - Shape of You
    "selection_singles/youtube_U0CGsw6h60k",   # Rihanna - What's My Name? ft. Drake
    "selection_singles/youtube_WDZJPJV__bQ",   # Beyoncé - Formation
    "selection_singles/youtube_3AyMjyHu1bA",   # Justin Bieber - Intentions ft. Quavo
]


def collect_targets(*, only_keys=None, mode="keep_old"):
    """Collect remake targets:
    - mode='keep_old': all A/B `keep_old` covers (remake from exact old frame + v2 polish & font)
    - mode='borrowed': all high-risk cross-MV / cross-concert / Wikimedia web-photo covers (strict own-video re-select)
    - mode='borrowed_all': high-risk + same-concert borrowed covers (100% own-song frames across whole library)
    - mode='v3_all': ALL published historical videos >= 2026-10-01 (excl. Taylor Eras & manual Souls/Bloodborne
      & already-upgraded v3 covers), ordered: Tier 0 (user examples) -> Tier 1 (borrowed_all) -> Tier 2 (newest-first).
    """
    idx = read_json(AB_INDEX_PATH, {}) or {}
    fb = read_json(AB_FALLBACKS_PATH, {}) or {}
    only_set = set(only_keys) if only_keys else None

    if mode == "v3_all":
        from workflow.live.paths import CONCERTS
        tier0_rank = {k: i for i, k in enumerate(TIER0_PRIORITY_KEYS)}
        borrowed_keys = set()
        for k, meta in idx.items():
            url = str(fb.get(k) or "")
            tier = str(meta.get("tier") or "")
            if url or "同歌手高质帧" in tier or "联网高清图" in tier:
                borrowed_keys.add(k)
        rows = []
        for p in sorted(CONCERTS.iterdir()):
            if not p.is_dir() or (not only_set and p.name in EXCLUDED_CONCERTS):
                continue
            slug = p.name
            try:
                c = Concert(slug)
                c_src = read_json(c.info, {}).get("source_file")
                items = c.song_items()
            except Exception:
                continue
            for it in items:
                name = it["name"]
                if name in EXCLUDED_SONGS or is_blocked_artist(it.get("artist"), it.get("title"), slug):
                    continue
                key = f"{slug}/{name}"
                if only_set and key not in only_set:
                    continue
                d = c.song_dir(it)
                rec = current_receipt(d)
                pub = read_json(d / "post/publish.json", {})
                bvid = (rec or {}).get("bvid") or pub.get("bvid")
                if not bvid:
                    continue
                sub_at = str(pub.get("submitted_at") or (rec or {}).get("submitted_at") or "")
                if not only_set and sub_at and sub_at < "2026-10-01":
                    continue
                src = read_json(d / "song.json", {}).get("source_file") or c_src
                if not src or not Path(src).is_file():
                    continue
                # Skip videos already upgraded with Cover v3 today unless explicitly requested
                bu = read_json(d / "post/bili_upload.json", {})
                cur_cov = str(bu.get("封面16:9") or pub.get("cover") or "")
                if not only_set and ("v3_261212" in cur_cov or "v3all_" in cur_cov):
                    continue
                if key in tier0_rank:
                    prio = (0, tier0_rank[key], "")
                elif key in borrowed_keys:
                    prio = (1, 0, sub_at)
                else:
                    prio = (2, 0, sub_at)
                rows.append({
                    "key": key,
                    "concert": slug,
                    "song": name,
                    "bvid": bvid,
                    "submitted_at": sub_at,
                    "tier_bucket": prio[0],
                    "_prio": prio,
                    "ab_reason": (idx.get(key) or {}).get("ab_reason") or "",
                    "fb_url": str(fb.get(key) or ""),
                })
        # Tier 0 in exact list order; Tier 1 & Tier 2 strictly newest-first!
        rows.sort(key=lambda r: (
            r["_prio"][0],
            r["_prio"][1] if r["_prio"][0] == 0 else 0,
            "" if r["_prio"][0] == 0 else r["submitted_at"],
        ))
        t0 = [r for r in rows if r["tier_bucket"] == 0]
        t1 = sorted([r for r in rows if r["tier_bucket"] == 1], key=lambda r: r["submitted_at"], reverse=True)
        t2 = sorted([r for r in rows if r["tier_bucket"] == 2], key=lambda r: r["submitted_at"], reverse=True)
        out = t0 + t1 + t2
        for r in out:
            r.pop("_prio", None)
        return out

    targets = []
    for key, meta in sorted(idx.items()):
        slug, name = key.split("/", 1)
        if only_set:
            if key not in only_set:
                continue
        elif mode == "keep_old":
            if meta.get("ab_verdict") != "keep_old":
                continue
        else:
            if meta.get("ab_verdict") == "keep_old":
                continue
            url = str(fb.get(key) or "")
            tier = str(meta.get("tier") or "")
            if not url and "同歌手高质帧" not in tier and "联网高清图" not in tier:
                continue
            is_web = url.startswith("http") or ("联网高清图" in tier)
            is_same_concert = False
            if url.startswith("lib://"):
                src_slug = url[len("lib://"):].split("/", 1)[0]
                is_same_concert = (src_slug == slug and slug not in ("selection_singles", "singles"))
            if mode == "borrowed" and is_same_concert and not is_web:
                continue
        if (not only_set and slug in EXCLUDED_CONCERTS) or name in EXCLUDED_SONGS:
            continue
        c = Concert(slug)
        try:
            it = c.item(name)
        except Exception:
            continue
        d = c.song_dir(it)
        rec = current_receipt(d)
        pub = read_json(d / "post/publish.json", {})
        bvid = (rec or {}).get("bvid") or pub.get("bvid")
        if not bvid:
            continue
        targets.append({
            "key": key,
            "concert": slug,
            "song": name,
            "bvid": bvid,
            "ab_reason": meta.get("ab_reason") or "",
            "fb_url": str(fb.get(key) or ""),
        })
    return targets


def remake_and_replace_one(target, *, upload=True, mode="keep_old", work_dir=WORK_DIR):
    slug, name = target["concert"], target["song"]
    c = Concert(slug)
    it = c.item(name)
    d = c.song_dir(it)
    title = compact_cover_title(c, it)
    subtitle = clean_cover_subtitle(c, it)
    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%y%m%d%H%M")
    ab_folder = AB_RUN_DIR / slug / name
    ab_folder.mkdir(parents=True, exist_ok=True)
    p16_ab = ab_folder / "ab_new.jpg"
    p43_ab = ab_folder / "ab_new_4x3_full.jpg"

    if mode == "keep_old":
        with tempfile.TemporaryDirectory() as tmp:
            raw_frame, src_kind, src_time = _resolve_old_frame(c, it, tmp)
            if raw_frame is None:
                raise RuntimeError(f"未找到旧封面原帧：{target['key']}")
            img16, info16 = render_v2_cover(raw_frame, title, subtitle, size=(1920, 1080), allow_relaxed=True)
            if img16 is None:
                raise RuntimeError(f"16:9 渲染失败：{info16}")
            img43, info43 = render_v2_cover(raw_frame, title, subtitle, size=(1440, 1080), allow_relaxed=True)
            if img43 is None:
                raise RuntimeError(f"4:3 渲染失败：{info43}")
            img16.save(p16_ab, format="JPEG", quality=94, subsampling=0)
            img43.save(p43_ab, format="JPEG", quality=94, subsampling=0)
            tier_text = f"旧帧重制 · {info16.get('layout_mode', 'bottom_center')} · 16:9+真满版4:3"
            reason_text = f"保留旧图选帧({src_kind}) + 新版轻量高清精修与双行字体重制"
            qc_score, qc_ok = 9, True
    else:
        from workflow.cover_v2 import select_and_render_v2
        res = select_and_render_v2(c, it, ab_folder)
        res["image"].save(p16_ab, format="JPEG", quality=94, subsampling=0)
        res["image_4x3"].save(p43_ab, format="JPEG", quality=94, subsampling=0)
        src_kind = "own_video_v3"
        src_time = res.get("new_time")
        tier_text = res.get("tier") or "Cover v3 三段严选"
        reason_text = "Cover v3 三段审美漏斗（100%本视频原帧 + 双比例全量升级）"
        qc_score, qc_ok = res.get("qc_score") or 8, bool(res.get("qc_ok", True))

    # Stage into song covers/ai & sync bili_upload.json via formal delivery_bundle
    up_p = d / "post/bili_upload.json"
    up_backup = up_p.read_text() if up_p.is_file() else None
    run_tag = f"oldframe_{stamp}" if mode == "keep_old" else (f"v3all_{stamp}" if mode == "v3_all" else f"ownframe_{stamp}")
    staged = stage_local_cover_v2(c, it, p16_ab, run_tag, prebuilt_4x3_path=p43_ab)
    sync_bundle_after_cover_release(c, it, staged)

    if upload:
        try:
            edit_cover.sync(
                d, work_dir / "online-before",
                allow_published_fallback=True,
                retry_unconfirmed=True,
            )
        except BaseException:
            if up_backup is not None:
                up_p.write_text(up_backup)
            raise

    # Update index.json & clear used_fallbacks.json if borrowed
    idx = read_json(AB_INDEX_PATH, {}) or {}
    if target["key"] in idx:
        idx[target["key"]].update({
            "ab_verdict": "replace",
            "ab_reason": reason_text,
            "new_time": src_time,
            "tier": tier_text,
            "qc_score": qc_score,
            "qc_ok": qc_ok,
            "remade_from_old_frame": (mode == "keep_old"),
        })
        write_json(AB_INDEX_PATH, idx)
    if mode != "keep_old":
        fb = read_json(AB_FALLBACKS_PATH, {}) or {}
        if target["key"] in fb:
            fb.pop(target["key"], None)
            write_json(AB_FALLBACKS_PATH, fb)

    return {
        "status": "verified" if upload else "rendered_local",
        "bvid": target["bvid"],
        "title": title,
        "subtitle": subtitle,
        "src_kind": src_kind,
        "src_time": src_time,
        "cover16": str(staged.get("dst_16x9") or staged.get("16x9") or p16_ab),
        "cover43": str(staged.get("dst_4x3") or staged.get("4x3") or p43_ab),
        "verified_at": _now_iso(),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=("keep_old", "borrowed", "borrowed_all", "v3_all"), default="keep_old")
    ap.add_argument("--keys", help="逗号分隔的 concert/song 列表（用于单首/抽样测试）")
    ap.add_argument("--run", action="store_true", help="全量重制并替换")
    ap.add_argument("--no-upload", action="store_true", help="仅本地重制并更新 UI，不上传 B 站")
    ap.add_argument("--min-delay", type=float, default=20.0)
    ap.add_argument("--max-delay", type=float, default=35.0)
    ap.add_argument("--initial-sleep", type=float, default=0.0, help="启动前先冷却等待的秒数（用于 -702 窗口冷却后无缝续跑）")
    args = ap.parse_args()

    if args.initial_sleep > 0:
        print(f"Initial cooldown sleep {args.initial_sleep:.0f}s before starting...", flush=True)
        time.sleep(args.initial_sleep)

    work_dir = WORK_DIR if args.mode == "keep_old" else (ROOT / f"work/remake_{args.mode}_20261212")
    state_path = work_dir / "state.json"
    work_dir.mkdir(parents=True, exist_ok=True)
    only_keys = [k.strip() for k in args.keys.split(",") if k.strip()] if args.keys else None
    targets = collect_targets(only_keys=only_keys, mode=args.mode)
    print(f"REMAKE ({args.mode}): {len(targets)} targets (upload={not args.no_upload})", flush=True)
    if not args.run and not only_keys:
        for t in targets[:20]:
            print(f"  {t['key']} [{t['bvid']}] | fb={t.get('fb_url','')[:45]} | {t['ab_reason'][:40]}")
        return

    state = read_json(state_path, {"done": {}, "errors": {}, "status": "running"})
    state["status"] = "running"
    write_json(state_path, state)

    processed = 0
    consec_rate_limits = 0
    idx_pos = 0
    while idx_pos < len(targets):
        t = targets[idx_pos]
        i = idx_pos + 1
        k = t["key"]
        if k in state.get("done", {}) and not only_keys:
            idx_pos += 1
            continue
        if processed > 0 and not args.no_upload:
            wait = random.uniform(args.min_delay, args.max_delay)
            print(f"  sleeping {wait:.1f}s...", flush=True)
            time.sleep(wait)
        print(f"[{i}/{len(targets)}] {k} ({t['bvid']})", flush=True)
        try:
            res = remake_and_replace_one(t, upload=(not args.no_upload), mode=args.mode, work_dir=work_dir)
            state.setdefault("done", {})[k] = res
            state.get("errors", {}).pop(k, None)
            state["status"] = "running"
            write_json(state_path, state)
            print(f"   -> OK ({res['src_kind']} t={res['src_time']} | {res['title']} / {res['subtitle']})", flush=True)
            processed += 1
            consec_rate_limits = 0
            idx_pos += 1
        except BaseException as exc:
            msg = str(exc)
            print(f"   -> ERR: {msg}", flush=True)
            state.setdefault("errors", {})[k] = {"error": msg[:400], "at": _now_iso()}
            # Polite automatic cooldown & retry same song on Bilibili rolling-window rate limit (-702 / 412 / 429)
            # Check rate-limit BEFORE SystemExit because `upload_cover` raises SystemExit on -702!
            if any(w in msg for w in ("-702", "412", "429", "频率")):
                consec_rate_limits += 1
                if consec_rate_limits > 8:
                    state["status"] = "paused_rate_limit"
                    write_json(state_path, state)
                    print("STOPPING after 8 consecutive rate-limit cooldowns!", flush=True)
                    return
                cool_min = min(90, 25 * consec_rate_limits)
                state["status"] = f"cooling_down_{cool_min}m"
                write_json(state_path, state)
                print(f"  ⏳ Hit Bilibili rate limit ({consec_rate_limits}/8); cooling down {cool_min} min then retrying {k}...", flush=True)
                time.sleep(cool_min * 60)
                continue
            # Hard stop ONLY on real auth expiry or account ban
            if any(w in msg for w in ("封禁", "-101", "未登录")) or isinstance(exc, SystemExit):
                state["status"] = "paused_auth"
                write_json(state_path, state)
                print("STOPPING due to auth / account state!", flush=True)
                return
            write_json(state_path, state)
            processed += 1
            idx_pos += 1

    state["status"] = "complete"
    state["finished_at"] = _now_iso()
    write_json(state_path, state)
    print(f"REMAKE ({args.mode}) DONE: done={len(state.get('done', {}))}, errors={len(state.get('errors', {}))}", flush=True)


if __name__ == "__main__":
    main()
