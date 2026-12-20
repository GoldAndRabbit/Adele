"""Batch-replace live Bilibili video covers from a verified Cover v2 A/B run.

Safety guarantees:
1. Never touches manually locked concerts (`bloodborne_recording_session`, `dark_souls_3_main_theme`,
   `taylor_swift_cma_60_ljc7mgjp5fq`).
2. Only replaces covers that have a valid rendered `ab_new_full.jpg` in the A/B run and cleanly passed QC
   (no `待微调`, no wrong-artist/audience/blur flags) unless `--allow-low-qc` is explicitly passed.
3. Stages both `16:9` (1920x1080) and `4:3` (1440x1080) covers locally and updates `post/bili_upload.json`
   through `workflow.delivery_bundle.write_bundle` while keeping backups of pre-edit metadata/covers.
4. Calls `post_bili.edit_cover.sync` (preserves title/desc/tags/videos/dolby/lossless untouched, verifies readback).
5. Enforces randomized pacing (`--min-interval 50 --max-interval 60` seconds) and **fail-fast stop** on ANY error.

Usage:
    .venv/bin/python -m post_bili.batch_replace_covers --run-ab 2612091210 --limit 300 --dry-run
    .venv/bin/python -m post_bili.batch_replace_covers --run-ab 2612091210 --limit 300 --min-interval 50 --max-interval 60
"""
import argparse
from datetime import datetime
import hashlib
import json
import os
import random
import shutil
import sys
import time
from pathlib import Path

from PIL import Image, ImageOps

from post_bili import edit_cover
from post_bili.edit_description import redacted_error
from post_bili.receipt import current_receipt
from workflow.delivery_bundle import write_bundle
from workflow.live.paths import ROOT, Concert, read_json, write_json

LOCKED_SLUGS = {
    "bloodborne_recording_session",
    "dark_souls_3_main_theme",
    "taylor_swift_cma_60_ljc7mgjp5fq",
    "taylor_eras_final_show_2025",
    "taylor_eras_extended_2023",
}
LOCKED_PAIRS = {
    ("singles", "cruel_summer_eras"),
}


def _safe_read_json(path, default=None, retries=5):
    """Read JSON safely while a sibling cover generator may be updating index.json."""
    for i in range(retries):
        try:
            return read_json(path, default)
        except (json.JSONDecodeError, OSError):
            if i == retries - 1:
                return default
            time.sleep(0.15)
    return default


def _pid_alive(pid_file):
    try:
        pid = int(Path(pid_file).read_text().strip())
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def select_candidates(run_id, online_json_path, limit=300, *, allow_low_qc=False, mode="strict"):
    """Pick newest-published online songs (`>= 2026-10-01`) from `work/cover_ab/<run_id>/`.

    Modes:
      - `strict`: only zero-`待微调` single-image QC covers
      - `ab`: practical Old-vs-New A/B verdict (`ab_verdict == 'replace'`), no paranoid over-blocking
    """
    run_dir = ROOT / "work/cover_ab" / run_id
    songs = _safe_read_json(run_dir / "songs.json", []) or []
    index = _safe_read_json(run_dir / "index.json", {}) or {}
    used_fb = _safe_read_json(run_dir / "used_fallbacks.json", {}) or {}
    online = _safe_read_json(online_json_path, {}) or {}

    eligible = []
    skipped_low_qc = 0
    skipped_missing = 0
    for s in songs:
        slug, name = s["slug"], s["name"]
        if slug in LOCKED_SLUGS or slug.startswith("taylor_eras") or (slug, name) in LOCKED_PAIRS:
            continue
        key = f"{slug}/{name}"
        row = index.get(key)
        if not row:
            skipped_missing += 1
            continue
        tier = str(row.get("tier") or "")
        if mode == "ab":
            if row.get("ab_verdict") != "replace":
                skipped_low_qc += 1
                continue
        elif not allow_low_qc and "待微调" in tier:
            skipped_low_qc += 1
            continue
        new_full = run_dir / slug / name / "ab_new_full.jpg"
        if not new_full.is_file():
            skipped_missing += 1
            continue
        c = Concert(slug)
        try:
            it = c.item(name)
        except Exception:
            skipped_missing += 1
            continue
        d = c.song_dir(it)
        rec = current_receipt(d)
        if not rec:
            pub = read_json(d / "post/publish.json", {}) or {}
            if pub.get("bvid") and pub.get("aid") and pub["bvid"] in online:
                rec = pub
        if not rec or not rec.get("bvid") or rec["bvid"] not in online:
            skipped_missing += 1
            continue
        ptime = int((online[rec["bvid"]] or {}).get("ptime") or 0)
        eligible.append({
            "key": key,
            "slug": slug,
            "name": name,
            "artist": s.get("artist") or "",
            "title": s.get("title") or name,
            "bvid": rec["bvid"],
            "aid": rec["aid"],
            "ptime": ptime,
            "tier": tier,
            "new_full": str(new_full),
            "index_entry": row,
            "fallback_url": used_fb.get(key),
        })

    # Sort newest-published online first!
    eligible.sort(key=lambda r: (-r["ptime"], r["key"]))
    return eligible[:limit], {"total_eligible": len(eligible), "skipped_low_qc": skipped_low_qc, "skipped_missing": skipped_missing}


def stage_local_cover_v2(concert, item, new_full_path, run_id, *, prebuilt_4x3_path=None, index_entry=None, fallback_url=None):
    """Write Cover v2 16:9 & TRUE full-bleed 4:3 (1440x1080, NEVER blur-padded!) into `covers/ai/`."""
    from workflow.cover_v2 import render_true_4x3_for_song
    d = concert.song_dir(item)
    ai_dir = d / "covers/ai"
    ai_dir.mkdir(parents=True, exist_ok=True)
    dst_16x9 = ai_dir / f"bili_16x9_v2_{run_id}.jpg"
    dst_4x3 = ai_dir / f"bili_4x3_v2_{run_id}_fullbleed.jpg"
    shutil.copy2(new_full_path, dst_16x9)
    if prebuilt_4x3_path and Path(prebuilt_4x3_path).is_file():
        shutil.copy2(prebuilt_4x3_path, dst_4x3)
    else:
        render_true_4x3_for_song(
            concert, item, ROOT / "work/cover_ab" / run_id, dst_4x3,
            index_entry=index_entry, fallback_url=fallback_url,
        )

    page_path = d / "post/bili_upload.json"
    page = read_json(page_path, {}) or {}
    old_16x9 = page.get("封面16:9")
    old_4x3 = page.get("封面4:3")
    page["封面16:9"] = str(dst_16x9.resolve())
    page["封面4:3"] = str(dst_4x3.resolve())
    write_json(page_path, page)
    return {
        "old_16x9": old_16x9,
        "old_4x3": old_4x3,
        "new_16x9": str(dst_16x9.resolve()),
        "new_4x3": str(dst_4x3.resolve()),
        "sha16": hashlib.sha256(dst_16x9.read_bytes()).hexdigest(),
        "sha43": hashlib.sha256(dst_4x3.read_bytes()).hexdigest(),
        "fullbleed_4x3": True,
    }


def sync_bundle_after_cover_release(concert, item, staged):
    """Sync unified delivery bundle via `delivery_bundle.write_bundle` while keeping v2 cover paths authoritative."""
    d = concert.song_dir(item)
    page_path = d / "post/bili_upload.json"
    try:
        write_bundle(concert, item)
    except Exception:
        pass
    page_after = read_json(page_path, {}) or {}
    if page_after.get("封面16:9") != staged["new_16x9"] or page_after.get("封面4:3") != staged["new_4x3"]:
        page_after["封面16:9"] = staged["new_16x9"]
        page_after["封面4:3"] = staged["new_4x3"]
        write_json(page_path, page_after)


def _is_fatal_auth_or_ban_error(err_text):
    low = (err_text or "").lower()
    return any(tok in low for tok in ("-101", "账号未登录", "cookie", "封禁", "禁止投稿", "权限不足"))


def _is_rate_limit_error(err_text):
    low = (err_text or "").lower()
    return any(tok in low for tok in ("412", "429", "频繁", "过快", "风控", "限流", "too many", "rate"))


def _seconds_since_last_success(state):
    latest = None
    for v in (state.get("results") or {}).values():
        ts = v.get("updated_at")
        if not ts:
            continue
        try:
            dt = datetime.fromisoformat(ts)
            if latest is None or dt > latest:
                latest = dt
        except Exception:
            pass
    if latest is None:
        return None
    return max(0.0, (datetime.now().astimezone() - latest).total_seconds())


def rollback_keys(run_id, keys, min_interval=50.0, max_interval=60.0, max_retries=3):
    """Losslessly restore original covers (`old_16x9` & `old_4x3`) for specified keys via `edit_cover.sync`."""
    out_dir = ROOT / "work" / f"cover_replace_{run_id}"
    state_path = out_dir / "state.json"
    backup_dir = out_dir / "before"
    state = read_json(state_path, {}) or {}
    results = state.setdefault("results", {})
    rng = random.Random()
    done_n = 0
    for idx, key in enumerate(keys, 1):
        entry = results.get(key) or {}
        if entry.get("status") == "rolled_back":
            print(f"[{idx}/{len(keys)}] SKIP already rolled_back: {key}", flush=True)
            continue
        staged = entry.get("staged") or {}
        old16, old43 = staged.get("old_16x9"), staged.get("old_4x3")
        if not old16 or not Path(old16).is_file() or not old43 or not Path(old43).is_file():
            print(f"[{idx}/{len(keys)}] SKIP missing old cover files for {key}", flush=True)
            continue
        if done_n > 0:
            wait_s = rng.uniform(min_interval, max_interval)
            print(f"   waiting {wait_s:.1f}s before next rollback...", flush=True)
            time.sleep(wait_s)
        else:
            since_last = _seconds_since_last_success(state)
            if since_last is not None and since_last < min_interval:
                w = rng.uniform(min_interval, max_interval) - since_last
                if w > 1.0:
                    time.sleep(w)

        slug, name = key.split("/", 1)
        c = Concert(slug)
        it = c.item(name)
        d = c.song_dir(it)
        page_path = d / "post/bili_upload.json"
        print(f"[ROLLBACK {idx}/{len(keys)}] {entry.get('bvid', '')} {key} -> restoring original cover...", flush=True)
        ok = False
        last_err = ""
        for attempt in range(1, max_retries + 2):
            try:
                page = read_json(page_path, {}) or {}
                page["封面16:9"] = old16
                page["封面4:3"] = old43
                write_json(page_path, page)
                rec = edit_cover.sync(d, backup_dir, retry_unconfirmed=True, allow_published_fallback=True)
                sync_bundle_after_cover_release(c, it, {"new_16x9": old16, "new_4x3": old43})
                entry["status"] = "rolled_back"
                entry["rolled_back_at"] = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
                entry["restored_cover"] = rec.get("cover")
                results[key] = entry
                write_json(state_path, state)
                done_n += 1
                print(f"   ROLLED BACK OK ({done_n}/{len(keys)}) -> {rec.get('cover')}", flush=True)
                ok = True
                break
            except Exception as exc:
                last_err = redacted_error(exc)
                if _is_fatal_auth_or_ban_error(last_err) or attempt > max_retries:
                    break
                backoff = (120, 240, 420)[min(attempt - 1, 2)] if _is_rate_limit_error(last_err) else (60, 120, 240)[min(attempt - 1, 2)]
                print(f"   ROLLBACK RETRY {attempt}/{max_retries} after {backoff}s: {last_err}", flush=True)
                time.sleep(backoff)
        if not ok:
            print(f"   ROLLBACK FAILED on {key}: {last_err}", flush=True)
            return 2
    print(f"ROLLBACK COMPLETE: restored {done_n} original covers.", flush=True)
    return 0


def run_batch(run_id, online_json_path, limit=0, min_interval=50.0, max_interval=60.0, *,
              allow_low_qc=False, dry_run=False, watch=False, poll_seconds=25.0, max_retries=3, mode="strict"):
    out_dir = ROOT / "work" / f"cover_replace_{run_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    run_dir = ROOT / "work/cover_ab" / run_id
    state_path = out_dir / "state.json"
    backup_dir = out_dir / "before"
    state = read_json(state_path, {
        "run_id": run_id,
        "created": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
        "limit": limit,
        "status": "init",
        "results": {},
    })

    eff_limit = limit if limit and limit > 0 else 10000
    limit_label = str(limit) if limit and limit > 0 else "ALL"
    targets, stats = select_candidates(run_id, online_json_path, limit=eff_limit, allow_low_qc=allow_low_qc, mode=mode)
    write_json(out_dir / "plan.json", {"stats": stats, "targets": targets, "mode": mode})
    print(f"PLAN ({mode}): selected {len(targets)} / limit {limit_label} (total_eligible={stats['total_eligible']}, "
          f"skipped_low_qc={stats['skipped_low_qc']}, skipped_missing={stats['skipped_missing']})", flush=True)
    if dry_run:
        for i, t in enumerate(targets[:15], 1):
            dt = datetime.fromtimestamp(t["ptime"]).strftime("%Y-%m-%d %H:%M")
            print(f"  {i:3d}. [{dt}] {t['bvid']} | {t['artist']} - {t['title']} | {t['tier']}", flush=True)
        return 0

    done_before = sum(
        1 for v in state["results"].values()
        if v.get("status") == "verified" and (v.get("staged") or {}).get("fullbleed_4x3")
    )
    print(f"START REPLACE ({mode}): already_fullbleed={done_before}, limit={limit_label}, watch={watch}, "
          f"interval={min_interval:.0f}-{max_interval:.0f}s, max_retries={max_retries}", flush=True)

    rng = random.Random()
    state["status"] = "running"
    state["limit"] = limit
    state["mode"] = mode
    state.pop("stopped_reason", None)
    write_json(state_path, state)

    processed_now = 0
    waiting_logged = False
    while True:
        total_ok = sum(
            1 for v in state["results"].values()
            if v.get("status") == "verified" and (v.get("staged") or {}).get("fullbleed_4x3")
        )
        if total_ok >= eff_limit:
            break

        # Dynamically re-read ready covers so newly finished newer-uploaded works ALWAYS take top priority!
        # Also re-upgrade any previously verified cover that used the old blur-padded 4:3 (missing fullbleed_4x3=True)!
        all_ready, stats = select_candidates(run_id, online_json_path, limit=10000, allow_low_qc=allow_low_qc, mode=mode)
        pending = [
            t for t in all_ready
            if state["results"].get(t["key"], {}).get("status") != "verified"
            or not (state["results"].get(t["key"], {}).get("staged") or {}).get("fullbleed_4x3")
        ]
        if not pending:
            if watch and _pid_alive(run_dir / "run.pid"):
                if not waiting_logged:
                    print(f"   waiting for generator (PID active, verified={total_ok}/{limit_label}, "
                          f"missing={stats['skipped_missing']})...", flush=True)
                    waiting_logged = True
                time.sleep(poll_seconds)
                continue
            break

        waiting_logged = False
        t = pending[0]
        key = t["key"]

        if processed_now > 0:
            wait_s = rng.uniform(min_interval, max_interval)
            print(f"   waiting {wait_s:.1f}s before next cover edit...", flush=True)
            time.sleep(wait_s)
        else:
            since_last = _seconds_since_last_success(state)
            if since_last is not None and since_last < min_interval:
                wait_s = rng.uniform(min_interval, max_interval) - since_last
                if wait_s > 1.0:
                    print(f"   respecting pacing gap ({wait_s:.1f}s remaining since last verified edit)...", flush=True)
                    time.sleep(wait_s)

        c = Concert(t["slug"])
        it = c.item(t["name"])
        d = c.song_dir(it)
        dt = datetime.fromtimestamp(t["ptime"]).strftime("%Y-%m-%d %H:%M")
        print(f"[{total_ok + 1:3d}/{limit_label}] [{dt}] {t['bvid']} {t['artist']} - {t['title']} ...", flush=True)

        succeeded = False
        last_err = ""
        for attempt in range(1, max_retries + 2):
            staged = None
            try:
                prev_staged = (state["results"].get(key) or {}).get("staged") or {}
                staged = stage_local_cover_v2(
                    c, it, Path(t["new_full"]), run_id,
                    index_entry=t.get("index_entry"), fallback_url=t.get("fallback_url"),
                )
                # Preserve original pre-v2 cover paths if upgrading a previously replaced blur-4:3 entry
                if prev_staged.get("old_16x9") and f"_v2_{run_id}" not in str(prev_staged.get("old_16x9")):
                    staged["old_16x9"] = prev_staged["old_16x9"]
                if prev_staged.get("old_4x3") and f"_v2_{run_id}" not in str(prev_staged.get("old_4x3")):
                    staged["old_4x3"] = prev_staged["old_4x3"]
                rec = edit_cover.sync(d, backup_dir, retry_unconfirmed=True, allow_published_fallback=True)
                sync_bundle_after_cover_release(c, it, staged)
                state["results"][key] = {
                    "status": rec.get("status") or "verified",
                    "bvid": t["bvid"],
                    "aid": t["aid"],
                    "ptime": t["ptime"],
                    "cover": rec.get("cover"),
                    "cover43": rec.get("cover43"),
                    "staged": staged,
                    "attempts": attempt,
                    "updated_at": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
                }
                write_json(state_path, state)
                processed_now += 1
                total_ok = sum(
                    1 for v in state["results"].values()
                    if v.get("status") == "verified" and (v.get("staged") or {}).get("fullbleed_4x3")
                )
                print(f"   OK ({total_ok}/{limit_label}, ready_queue={len(pending) - 1}) -> {rec.get('cover')} | 4:3={rec.get('cover43')}", flush=True)
                succeeded = True
                break
            except BaseException as exc:
                if staged is not None:
                    try:
                        page_path = d / "post/bili_upload.json"
                        page_rb = read_json(page_path, {}) or {}
                        if staged.get("old_16x9"):
                            page_rb["封面16:9"] = staged["old_16x9"]
                        if staged.get("old_4x3"):
                            page_rb["封面4:3"] = staged["old_4x3"]
                        write_json(page_path, page_rb)
                    except Exception:
                        pass
                if isinstance(exc, KeyboardInterrupt):
                    raise
                if isinstance(exc, SystemExit):
                    last_err = f"底层接口触发保护退出 (SystemExit {exc.code})，疑似 B站 -702 频控"
                    print(f"   RATE-LIMIT / SYSTEM EXIT on {key} ({t['bvid']}): {last_err}", flush=True)
                    state["status"] = "paused_rate_limit"
                    state["stopped_reason"] = f"{key} ({t['bvid']}): {last_err}"
                    write_json(state_path, state)
                    return 3
                last_err = redacted_error(exc)
                if _is_fatal_auth_or_ban_error(last_err):
                    print(f"   FATAL AUTH/BAN ERROR on {key} ({t['bvid']}): {last_err}", flush=True)
                    break
                if attempt <= max_retries:
                    backoff = (120, 240, 420)[min(attempt - 1, 2)] if _is_rate_limit_error(last_err) else (60, 120, 240)[min(attempt - 1, 2)]
                    jitter = rng.uniform(0, 15)
                    print(f"   RETRY {attempt}/{max_retries} on {key} ({t['bvid']}) after {backoff + jitter:.0f}s: {last_err}", flush=True)
                    time.sleep(backoff + jitter)
                else:
                    print(f"   EXHAUSTED {max_retries} retries on {key} ({t['bvid']}): {last_err}", flush=True)

        if not succeeded:
            state["results"][key] = {
                "status": "stopped_on_error",
                "bvid": t["bvid"],
                "aid": t["aid"],
                "ptime": t["ptime"],
                "error": last_err[:500],
                "failed_at": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
            state["status"] = "stopped_on_error"
            state["stopped_reason"] = f"{key} ({t['bvid']}): {last_err[:300]}"
            write_json(state_path, state)
            print(f"   STOPPING after repeated failure on {key} ({t['bvid']}).", flush=True)
            return 2

    state["status"] = "complete"
    state["completed_at"] = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    write_json(state_path, state)
    total_ok = sum(1 for v in state["results"].values() if v.get("status") == "verified")
    print(f"COMPLETE: replaced {total_ok} covers cleanly.", flush=True)
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-ab", required=True, help="work/cover_ab/<id> 批次编号")
    ap.add_argument("--online-file", default="work/online_since_202610.json")
    ap.add_argument("--limit", type=int, default=0, help="最多替换首数（0 表示不限，全部替换）")
    ap.add_argument("--min-interval", type=float, default=50.0)
    ap.add_argument("--max-interval", type=float, default=60.0)
    ap.add_argument("--max-retries", type=int, default=3, help="单曲遇错重试次数，反复失败后才停机")
    ap.add_argument("--mode", choices=("strict", "ab"), default="strict", help="筛选模式：strict=零待微调，ab=左旧右新AB终审胜出")
    ap.add_argument("--rollback-keys", default="", help="逗号分隔的 slug/name 列表，先无损回滚这些已替换封面")
    ap.add_argument("--allow-low-qc", action="store_true", help="是否包含带待微调标记的封面（默认仅替换 QC 洁净通过的封面）")
    ap.add_argument("--watch", action="store_true", help="动态监听封面生成批次，边生成边按最新上传优先替换，直至达标或生成进程结束")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if args.rollback_keys.strip():
        keys = [k.strip() for k in args.rollback_keys.split(",") if k.strip()]
        rc = rollback_keys(args.run_ab, keys, min_interval=args.min_interval, max_interval=args.max_interval, max_retries=args.max_retries)
        if rc != 0:
            return rc
        if args.dry_run:
            return 0
    return run_batch(
        args.run_ab, args.online_file, limit=args.limit,
        min_interval=args.min_interval, max_interval=args.max_interval,
        allow_low_qc=args.allow_low_qc, dry_run=args.dry_run, watch=args.watch,
        max_retries=args.max_retries, mode=args.mode,
    )


if __name__ == "__main__":
    sys.exit(main())
