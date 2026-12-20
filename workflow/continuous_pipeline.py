"""Continuous Discovery-first production & daily-quota publishing daemon.

Never stops unless `work/continuous_pipeline/PAUSED` exists or the user stops it.

Priority loop:
1. Discovery Flow (`web/selection-discovery.json`, `published_date >= 2026-11-01`):
   - Priority 1a: `popularity == 3` singles (newest / highest views first)
   - Priority 1b: `virality == 3` singles (newest / highest views first)
   For each item:
     a) Download via official resumable `workflow.selection_download` queue
     b) Register single project via `workflow.live new disc_<vid> --kind single`
     c) Run `workflow.live run disc_<vid> --from source --to preview --local --wait-for-dispatch`
        (includes automatic `compliance_pre` before heavy ASR/subtitles)
     d) Render Cover v2.2 (`1920x1080` 16:9 + true full-bleed `1440x1080` 4:3)
     e) Deliver Bilibili 4K60 via `workflow.live run disc_<vid> --from delivery --to delivery --confirmed --local --wait-for-dispatch`
2. Daily-Quota Spaced Publisher (rolling 24h cap <= 42, well below ~51 137022 cliff):
   - Priority A: Newly produced Discovery 4K singles (`check_post == pass`)
   - Priority B: Unpublished historical 4K singles (`check_pre == pass` & `check_post == pass`, upgraded to Cover v2.2)
   - Runs `post_bili.rebuild_collections --sync-new` after uploads
3. Historical 4K Fallback Producer:
   - Whenever no Nov+ 3★ Discovery singles remain pending, produces 1 song at a time from
     `work/priority-4k-20261209/queue.json` via `workflow.live --from delivery --to delivery --confirmed --local`,
     re-checking Discovery after every song so new 3★ releases always preempt historical work.

Usage:
    .venv/bin/python -m workflow.continuous_pipeline
    .venv/bin/python -m workflow.continuous_pipeline --once
"""
from __future__ import annotations

import argparse
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time

from post_bili.batch_replace_covers import stage_local_cover_v2, sync_bundle_after_cover_release
from post_bili.receipt import current_receipt
from workflow.artist_nicknames import artist_nicknames
from workflow.compliance import POLICY_VERSION, check_post, check_pre, is_blocked_artist
from workflow.cover_v2 import select_and_render_v2
from workflow.live.paths import CONCERTS, ROOT, Concert, read_json, write_json

STATE_DIR = ROOT / "work/continuous_pipeline"
STATE_PATH = STATE_DIR / "state.json"
LOCK_PATH = STATE_DIR / "worker.lock"
PAUSED_PATH = STATE_DIR / "PAUSED"
DISCOVERY_JSON = ROOT / "web/selection-discovery.json"
HISTORICAL_4K_QUEUE = ROOT / "work/priority-4k-20261209/queue.json"
PRIORITY_CONCERTS_JSON = STATE_DIR / "priority_concerts.json"
EXTERNAL_UPLOADS_JSON = STATE_DIR / "external_uploads.json"

MIN_PUBLISHED_DATE = "2026-11-01"
SINGLE_MIN_SECONDS = 110
SINGLE_MAX_SECONDS = 780
MAX_24H_UPLOADS = 42
MAX_PER_ARTIST_24H = 7
MAX_PER_CONCERT_24H = 7
# Per-artist rolling 24h cap overrides (The Weeknd & Taylor Swift unlocked up to global 42/24h cap; spaced >=1 apart)
ARTIST_MAX_24H_OVERRIDES = {
    "taylor swift": MAX_24H_UPLOADS,
    "the weeknd": MAX_24H_UPLOADS,
}


def _artist_max_24h(artist_key: str) -> int:
    key = (artist_key or "").strip().lower()
    return ARTIST_MAX_24H_OVERRIDES.get(key, MAX_PER_ARTIST_24H)


def _concert_max_24h(artist_key: str) -> int:
    """Keep per-concert cap at MAX_PER_CONCERT_24H unless the artist has an explicit higher override."""
    return max(MAX_PER_CONCERT_24H, _artist_max_24h(artist_key))


# Top-priority upload artists (always preferred ahead of Weeknd/Taylor while rotating among themselves)
TOP_PRIORITY_UPLOAD_ARTISTS = (
    "lady gaga",
    "adele",
    "billie eilish",
)
# High-priority upload artists (exact priority order; BTS is paused/disabled)
HIGH_PRIORITY_UPLOAD_ARTISTS = (
    *TOP_PRIORITY_UPLOAD_ARTISTS,
    "the weeknd",
    "taylor swift",
    "sabrina carpenter",
    "kendrick lamar",
)
HIGH_PRIORITY_INTERLEAVE_STREAK = 3
# Artist-level minimum number of OTHER-artist uploads required between two uploads of this artist
ARTIST_MIN_OTHER_UPLOADS_BETWEEN = {
    "taylor swift": 1,
    "the weeknd": 1,
}
MIN_PUBLISH_GAP_SECONDS = 240
PUBLISH_POLL_SECONDS = 45
SONG_COOLDOWN_DAYS = 30
IDLE_POLL_SECONDS = 300
RATE_LIMIT_COOLDOWN_SECONDS = 12 * 3600

ARTIST_ZH_MAP = {
    "the weeknd": "威肯",
    "olivia rodrigo": "奥利维亚·罗德里戈",
    "bts": "防弹少年团",
    "coldplay": "酷玩乐队",
    "taylor swift": "泰勒·斯威夫特",
    "lady gaga": "嘎嘎小姐",
    "adele": "阿黛尔",
    "dua lipa": "杜阿·利帕",
    "ed sheeran": "艾德·希兰",
    "bruno mars": "布鲁诺·马尔斯",
    "billie eilish": "比莉·艾利什",
    "blackpink": "粉墨",
    "ariana grande": "爱莉安娜·格兰德",
    "beyoncé": "碧昂丝",
    "beyonce": "碧昂丝",
    "rihanna": "蕾哈娜",
    "shakira": "夏奇拉",
    "eminem": "埃米纳姆",
    "kendrick lamar": "肯德里克·拉马尔",
    "linkin park": "林肯公园",
    "onerepublic": "共和时代",
    "sabrina carpenter": "萨布丽娜·卡彭特",
    "chappell roan": "查普尔·罗恩",
    "lorde": "洛德",
    "justin bieber": "贾斯汀·比伯",
    "bad bunny": "坏痞兔",
    "drake": "德雷克",
    "katy perry": "凯蒂·佩里",
    "sza": "西莎",
    "harry styles": "哈里·斯泰尔斯",
    "miley cyrus": "麦莉·赛勒斯",
    "sam smith": "萨姆·史密斯",
    "post malone": "波斯特·马龙",
    "imagine dragons": "梦龙乐队",
    "maroon 5": "魔力红",
}


def _now_iso():
    return datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


def _log(msg):
    print(f"[{datetime.now().strftime('%m-%d %H:%M:%S')}] {msg}", flush=True)


_STATE_LOCK = threading.RLock()


def _load_state():
    with _STATE_LOCK:
        return read_json(STATE_PATH, {
            "created_at": _now_iso(),
            "discovery": {},
            "concerts_pending_split": {},
            "historical_4k": {},
            "published_count": 0,
            "uploads_since_collection_sync": 0,
            "publish_paused_until": 0,
            "publish_halt_reason": None,
        })


def _save_state(state):
    with _STATE_LOCK:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        state["updated_at"] = _now_iso()
        write_json(STATE_PATH, state)


def _clean_song_title(raw_title, artist):
    t = str(raw_title or "").strip()
    # Handle quoted song title(s) like `Artist1, Artist2 “Song A” & “Song B” Event - Show`
    quoted = re.findall(r'[“"]([^”"]{2,60})[”"]', t)
    if quoted:
        return " / ".join(q.strip() for q in quoted if q.strip())
    # Strip leading "<Artist>:" or "<Artist> - " or "<Artist> (alt) 'Song'"
    if artist:
        for sep in (": ", " - ", " – ", " — "):
            if sep in t:
                left, right = t.split(sep, 1)
                if artist.lower() in left.lower() or left.lower() in artist.lower():
                    t = right.strip()
                    break
        # Strip leading "<Artist> (Korean/alt name) " before quoted song title like BTS (방탄소년단) 'SWIM'
        t = re.sub(r"^" + re.escape(artist) + r"\s*(?:\([^)]*\))?\s+", "", t, flags=re.I)
    # Strip trailing "| Live at ...", "- SNL", "@ Festival", "in the Radio 1 Live Lounge"
    t = re.sub(r"\s*\|\s*.*$", "", t)
    t = re.sub(r"\s+[-–—]\s*(?:SNL|Saturday Night Live|Live|Official.*|Jimmy Kimmel.*|The Tonight Show.*|The Game Awards.*)$", "", t, flags=re.I)
    t = re.sub(r"\s*[\(\[]\s*(?:official\s+(?:music\s+)?video|official\s+audio|official\s+mv|stage\s+cam|live|4k|hd|mv)\s*[\)\]]", "", t, flags=re.I)
    t = re.sub(r"\s+in the Radio 1 Live Lounge.*$", "", t, flags=re.I)
    t = re.sub(r"\s+Stage CAM\s*@.*$", "", t, flags=re.I)
    t = t.strip(" -–—·'\"‘’“”")
    return t or str(raw_title or "Untitled")[:60]


def _infer_event_labels(item):
    src = str(item.get("source") or "").strip()
    title = str(item.get("title") or "")
    low = title.lower()
    if "bbc" in src.lower() or "live lounge" in low:
        return "BBC Live Lounge", "BBC Live Lounge"
    if "iheart" in low or "iheart" in src.lower():
        return "iHeartRadio", "iHeartRadio"
    if "鸡毛秀" in src or "kimmel" in low:
        return "鸡毛秀", "Jimmy Kimmel Live"
    if "法伦" in src or "fallon" in low:
        return "今夜秀", "The Tonight Show"
    if "snl" in src.lower() or "saturday night live" in low:
        return "SNL", "Saturday Night Live"
    if "grammy" in low or "格莱美" in src:
        return "格莱美", "Grammy Awards"
    if "tiny desk" in low or "npr" in src.lower():
        return "NPR现场", "NPR Tiny Desk"
    if src and src not in ("官方频道", "Vevo", "YouTube"):
        return src[:8], src
    if any(k in low for k in ("live", "stage", "performance", "festival", "concert")):
        return "现场版", "Live Performance"
    return "官方MV", "Official Music Video"


def _artist_zh_for(artist):
    low = (artist or "").strip().lower()
    if low in ARTIST_ZH_MAP:
        return ARTIST_ZH_MAP[low]
    nicks = artist_nicknames(artist)
    if nicks:
        return nicks[0]
    return artist


def _external_storage_root():
    return Path(json.loads((ROOT / "external_storage.json").read_text())["root"])


def _existing_youtube_ids():
    ids = set()
    if (CONCERTS / "selection_singles/setlist.json").is_file():
        c = Concert("selection_singles")
        for it in c.song_items():
            if it["name"].startswith("youtube_"):
                ids.add(it["name"][len("youtube_"):])
    for p in CONCERTS.iterdir():
        if p.is_dir() and p.name.startswith("disc_"):
            ids.add(p.name[len("disc_"):])
    return ids


def _norm_artist_key(artist):
    from workflow.bili_title import split_artist_names
    parts = split_artist_names(artist)
    lead = parts[0] if parts else str(artist or "").strip()
    return re.sub(r"\s+", " ", lead).strip().casefold()


def _norm_song_key(title):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(title or "").casefold())


def _recent_upload_stats_full():
    """Return `(total_24h, by_artist_24h, by_concert_24h, recent_songs_30d, recent_events_desc)`.

    `recent_events_desc` is a list of `(pub_ts, artist_key, concert_slug)` sorted newest-first across the
    30-day cooldown window, used for inter-artist/inter-concert upload spacing checks.
    """
    now = time.time()
    total_24h = 0
    by_artist_24h = {}
    by_concert_24h = {}
    recent_songs_30d = set()
    recent_events = []
    for p in CONCERTS.iterdir():
        if not p.is_dir():
            continue
        songs_dir = p / "songs"
        if not songs_dir.is_dir():
            continue
        cinfo = read_json(p / "concert.json", {}) or {}
        c_artist = cinfo.get("artist") or ""
        for sd in songs_dir.iterdir():
            pp = sd / "post/publish.json"
            if not pp.is_file():
                continue
            # Use original `submitted_at` when present so in-place video/title/cover edits (`replaced_at`) never falsely inflate 24h new-upload quota!
            pub_ts = pp.stat().st_mtime
            if now - pub_ts <= SONG_COOLDOWN_DAYS * 86400:
                pub_obj = read_json(pp, {}) or {}
                sub_raw = pub_obj.get("submitted_at") or (pub_obj.get("bilibili") or {}).get("submitted_at")
                if sub_raw:
                    try:
                        from zoneinfo import ZoneInfo
                        dt = datetime.fromisoformat(str(sub_raw))
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                        pub_ts = dt.timestamp()
                    except Exception:
                        pass
            age = now - pub_ts
            if age > SONG_COOLDOWN_DAYS * 86400:
                continue
            sj = read_json(sd / "song.json", {}) or {}
            artist_key = _norm_artist_key(sj.get("artist") or c_artist)
            song_key = _norm_song_key(sj.get("title") or sd.name)
            recent_events.append((pub_ts, artist_key, p.name))
            if artist_key and song_key:
                recent_songs_30d.add((artist_key, song_key))
            if age <= 24 * 3600:
                total_24h += 1
                if artist_key:
                    by_artist_24h[artist_key] = by_artist_24h.get(artist_key, 0) + 1
                if p.name not in ("selection_singles", "singles") and not p.name.startswith("disc_"):
                    by_concert_24h[p.name] = by_concert_24h.get(p.name, 0) + 1
    # Include external/standalone uploads recorded outside `concerts/` (e.g. music_gen or ad-hoc uploads)
    # so the rolling 24h Bilibili quota stays accurate; entries automatically expire after 24h.
    ext_items = read_json(EXTERNAL_UPLOADS_JSON, []) or []
    if isinstance(ext_items, list):
        from zoneinfo import ZoneInfo
        for item in ext_items:
            if not isinstance(item, dict):
                continue
            sub_raw = item.get("submitted_at")
            if not sub_raw:
                continue
            try:
                dt = datetime.fromisoformat(str(sub_raw))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                pub_ts = dt.timestamp()
            except Exception:
                continue
            age = now - pub_ts
            if age < -300 or age > 24 * 3600:
                continue
            total_24h += 1
            artist_key = _norm_artist_key(item.get("artist") or "")
            if artist_key:
                by_artist_24h[artist_key] = by_artist_24h.get(artist_key, 0) + 1
            recent_events.append((pub_ts, artist_key or "__external__", "external"))

    recent_events.sort(key=lambda x: x[0], reverse=True)
    return total_24h, by_artist_24h, by_concert_24h, recent_songs_30d, recent_events


def _recent_upload_stats():
    """Return `(total_24h, by_artist_24h, by_concert_24h, recent_songs_30d)` for diversification & cooldown."""
    total_24h, by_artist_24h, by_concert_24h, recent_songs_30d, _ = _recent_upload_stats_full()
    return total_24h, by_artist_24h, by_concert_24h, recent_songs_30d


def _other_uploads_since(recent_events_desc, *, artist_key="", concert_slug=""):
    """Count uploads of OTHER artists/concerts strictly after the latest upload matching `artist_key` or `concert_slug`.

    Returns `None` when no matching upload appears in `recent_events_desc` (no spacing restriction).
    """
    other = 0
    for _ts, akey, cslug in recent_events_desc:
        matched = (bool(artist_key) and akey == artist_key) or (bool(concert_slug) and cslug == concert_slug)
        if matched:
            return other
        other += 1
    return None


def _needs_more_other_uploads(recent_events_desc, *, artist_key="", concert_slug="", concert_min_gap=0):
    """Return True when an artist/concert must wait for more non-matching uploads before publishing again."""
    min_gap = max(int(concert_min_gap or 0), int(ARTIST_MIN_OTHER_UPLOADS_BETWEEN.get(artist_key, 0)))
    if min_gap <= 0:
        return False
    since = _other_uploads_since(recent_events_desc, artist_key=artist_key, concert_slug=concert_slug)
    return since is not None and since < min_gap


def _count_rolling_24h_uploads():
    total_24h, _, _, _ = _recent_upload_stats()
    return total_24h


def _refresh_upload_title_v1(song_dir):
    """Ensure `post/bili_upload.json` carries the latest CTR-first v1.0 title & genre-isolated tags before upload."""
    from post_bili.upload import DEFAULTS, dump, load_post, tags_of
    from workflow.bili_title import detect_content_genre, for_post, split_artist_names
    from workflow.artist_nicknames import artist_nicknames
    bu_path = Path(song_dir) / "post/bili_upload.json"
    if not bu_path.is_file():
        return
    # Full concert refreshes its own dedicated v1.0 CTR-first title/tags via `workflow.full_concert`
    if Path(song_dir).name == "00_full_concert":
        try:
            from workflow.full_concert import prepare_full_concert_posting
            slug = Path(song_dir).parent.parent.name
            prepare_full_concert_posting(Concert(slug))
        except Exception as exc:
            _log(f"FULL CONCERT TITLE REFRESH WARN {song_dir}: {exc}")
        return
    try:
        bu = read_json(bu_path, {}) or {}
        post, _, names = load_post(Path(song_dir))
        new_title = for_post(song_dir, post)
        song_meta = post.get("song") or {}
        perf_meta = post.get("performance") or {}
        artist_en_raw = song_meta.get("artist") or (names[1] or "")
        artist_zh_raw = song_meta.get("artist_zh") or (names[0] or "")
        ev_en_raw = perf_meta.get("event_en") or ""
        ev_zh_raw = perf_meta.get("event_zh") or perf_meta.get("event") or (names[2] or "")
        genre = detect_content_genre(artist_en_raw, artist_zh_raw, ev_en_raw, ev_zh_raw, song_meta.get("title") or "", Path(song_dir).parent.parent.name)
        en_artists = split_artist_names(artist_en_raw)
        nick_tags = [artist_nicknames(en)[0] for en in en_artists if artist_nicknames(en)]
        tag_pool = [
            *names, *en_artists, *nick_tags,
            song_meta.get("title_zh"), ev_en_raw, ev_zh_raw,
            DEFAULTS["topic"], *(bu.get("标签") or []),
        ]
        new_tags = tags_of(tag_pool, genre=genre, event_en=ev_en_raw, event_zh=ev_zh_raw)
        if bu.get("标题") != new_title or bu.get("标签") != new_tags:
            bu["标题"] = new_title
            bu["标签"] = new_tags
            bu_path.write_text(dump(bu), encoding="utf-8")
    except Exception as exc:
        _log(f"TITLE REFRESH WARN {song_dir}: {exc}")


def _run_cmd(cmd, *, timeout=None):
    _log(f"RUN: {' '.join(str(x) for x in cmd)}")
    proc = subprocess.Popen(cmd, cwd=ROOT, start_new_session=True)
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        raise


def _ensure_v3_visual_pass(concert, item):
    """Fail-closed gate: require non-blocked artist + current v3 policy + visual_level=='pass' + level=='pass'."""
    if is_blocked_artist(item.get("artist"), item.get("title"), concert.slug):
        return False
    d = concert.song_dir(item)
    pre = read_json(d / "reports/compliance_pre.json", {}) or {}
    if pre.get("level") == "block":
        return False
    if (
        pre.get("policy_version") != POLICY_VERSION
        or pre.get("visual_level") != "pass"
        or pre.get("level") not in ("pass", "review", "block")
    ):
        try:
            pre = check_pre(concert, item, force=(pre.get("visual_level") != "pass"))
        except Exception as exc:
            err_s = str(exc)
            _log(f"COMPLIANCE V3 RECHECK ERR {concert.slug}/{item['name']}: {err_s}")
            if "data_inspection_failed" in err_s or "inappropriate content" in err_s.lower():
                blocked = {
                    **pre,
                    "policy_version": POLICY_VERSION,
                    "level": "block",
                    "visual_level": "block",
                    "summary": "阿里云内容安全网关拦截抽帧 (data_inspection_failed)",
                    "gateway_error": err_s[:300],
                    "checked_at": _now_iso(),
                }
                (d / "reports").mkdir(parents=True, exist_ok=True)
                write_json(d / "reports/compliance_pre.json", blocked)
                _log(f"COMPLIANCE V3 BLOCKED (cached gateway reject): {concert.slug}/{item['name']}")
            return False
    return pre.get("level") == "pass" and pre.get("visual_level") == "pass"


def _is_skippable_discovery_item(item):
    """Skip non-MV / non-performance discovery entries using the single `selection_discovery` rule."""
    from workflow.selection_discovery import NON_SONG, is_music_mv_or_live
    title = str(item.get("title") or "").strip()
    dur = int(item.get("duration_seconds") or 240)
    probe = {
        "video_id": item.get("video_id"),
        "title": title,
        "duration_seconds": dur,
        "is_song": not bool(NON_SONG.search(title)),
    }
    return not is_music_mv_or_live(probe)


def pick_next_discovery(state, *, top_tier_only=False):
    """Pick highest-priority pending Nov+ 3-star Discovery single (`3★+3★` first, then `pop==3`, then `vir==3`).

    When `top_tier_only=True`, only considers `popularity==3 and virality==3` (`3★+3★`) singles so they
    preempt regular priority concerts in production.
    """
    data = read_json(DISCOVERY_JSON, {}) or {}
    items_by_vid = {}
    for day in (data.get("days") or []):
        for it in (day.get("items") or []):
            v = str(it.get("video_id") or "").strip()
            if v:
                items_by_vid[v] = it
    for v, rec in (state.get("discovery") or {}).items():
        if v not in items_by_vid and rec.get("status") not in ("published", "ready_to_publish", "blocked_compliance", "skipped"):
            items_by_vid[v] = {
                "video_id": v,
                "artist": rec.get("artist"),
                "title": rec.get("raw_title") or rec.get("title") or v,
                "published_date": rec.get("published_date") or "",
                "popularity": rec.get("popularity") or 3,
                "virality": rec.get("virality") or 3,
                "url": rec.get("url") or f"https://www.youtube.com/watch?v={v}",
                "duration_seconds": 240,
                "song_count": 1,
                "views": 0,
            }
    items = list(items_by_vid.values())
    existing_sel = set()
    if (CONCERTS / "selection_singles/setlist.json").is_file():
        for it in Concert("selection_singles").song_items():
            if it["name"].startswith("youtube_"):
                existing_sel.add(it["name"][len("youtube_"):])

    from workflow.dedup import DEDUP_INDEX_PATH, check_duplicate, extract_dedup_fields, load_or_refresh_index
    from workflow.selection_discovery import known_production_state, matches_covered_concert_live
    _, _, concert_song_keys = known_production_state(concerts_dir=CONCERTS)
    dedup_index = load_or_refresh_index(
        concerts_dir=CONCERTS,
        index_path=DEDUP_INDEX_PATH if CONCERTS == (ROOT / "concerts") else None,
    )

    cands = []
    for it in items:
        vid = str(it.get("video_id") or "").strip()
        if not vid or vid in existing_sel:
            continue
        if is_blocked_artist(it.get("artist"), it.get("title")):
            continue
        if _is_skippable_discovery_item(it):
            continue
        dedup_hit = None
        if matches_covered_concert_live(it, concert_song_keys):
            dedup_hit = {"reason": "covered_by_concert", "matched_key": "", "matched_bvid": ""}
        else:
            cand_fields = extract_dedup_fields(
                artist=str(it.get("artist") or ""),
                title=str(it.get("title") or ""),
                date=str(it.get("published_date") or ""),
                youtube_id=vid,
                is_full_concert=False,
            )
            dedup_hit = check_duplicate(cand_fields, dedup_index)
        if dedup_hit:
            prev_rec = state.setdefault("discovery", {}).get(vid)
            if not prev_rec or prev_rec.get("status") not in ("published", "ready_to_publish", "skipped"):
                rec = state.setdefault("discovery", {}).setdefault(vid, {})
                rec.update({
                    "status": "skipped",
                    "skip_reason": dedup_hit["reason"],
                    "duplicate_of": dedup_hit.get("matched_key") or "",
                    "duplicate_bvid": dedup_hit.get("matched_bvid") or "",
                    "artist": it.get("artist"),
                    "title": it.get("title"),
                    "updated_at": _now_iso(),
                })
            continue
        pub = str(it.get("published_date") or "")
        if pub < MIN_PUBLISHED_DATE:
            continue
        pop = int(it.get("popularity") or 1)
        vir = int(it.get("virality") or 1)
        if top_tier_only:
            if not (pop == 3 and vir == 3):
                continue
        elif pop < 3 and vir < 3:
            continue
        dur = int(it.get("duration_seconds") or 0)
        sc = int(it.get("song_count") or 1)
        if sc > 1 or dur > SINGLE_MAX_SECONDS:
            # Multi-song concert (e.g. Tiny Desk full set) — record for visibility, don't jam single pipeline
            if vid not in state.setdefault("concerts_pending_split", {}):
                state["concerts_pending_split"][vid] = {
                    "artist": it.get("artist"), "title": it.get("title"),
                    "published_date": pub, "popularity": pop, "virality": vir,
                    "duration_seconds": dur, "url": it.get("url"),
                }
            continue
        if dur and dur < SINGLE_MIN_SECONDS:
            continue

        prev = state.setdefault("discovery", {}).get(vid) or {}
        st = prev.get("status")
        if st in ("published", "ready_to_publish", "blocked_compliance", "skipped"):
            continue
        if st == "failed" and int(prev.get("attempts") or 0) >= 2:
            continue

        # Sort: `3★+3★` FIRST, then `popularity==3`, then `virality==3`; within tier newest published_date & views first
        tier = 0 if (pop == 3 and vir == 3) else (1 if pop == 3 else 2)
        cands.append((tier, pub, -vir, int(it.get("views") or 0), it))

    if not cands:
        return None
    cands.sort(key=lambda x: (x[0], tuple(-ord(ch) for ch in x[1]), x[2], -x[3]))
    return cands[0][4]


def produce_discovery_single(item, state):
    """Run full official pipeline for 1 discovered single:
    selection_download -> workflow.live new -> source..preview (with compliance_pre) -> Cover v2.2 -> 4K delivery.
    """
    vid = item["video_id"]
    slug = f"disc_{vid}"
    artist = str(item.get("artist") or "Unknown").strip()
    raw_title = str(item.get("title") or vid).strip()
    if is_blocked_artist(artist, raw_title):
        rec = state.setdefault("discovery", {}).setdefault(vid, {})
        rec["status"] = "blocked_compliance"
        rec["compliance_summary"] = f"艺人已列入永久禁投黑名单（{artist}）"
        _save_state(state)
        _log(f"BLOCKED ARTIST (discovery): {vid} {artist} - {raw_title}")
        return False
    song_title = _clean_song_title(raw_title, artist)
    event_zh, event_en = _infer_event_labels(item)
    artist_zh = _artist_zh_for(artist)
    pub_date = str(item.get("published_date") or datetime.now().strftime("%Y-%m-%d"))[:10]
    url = item.get("url") or f"https://www.youtube.com/watch?v={vid}"

    rec = state.setdefault("discovery", {}).setdefault(vid, {})
    rec.update({
        "slug": slug, "artist": artist, "title": song_title, "raw_title": raw_title,
        "published_date": pub_date, "popularity": item.get("popularity"), "virality": item.get("virality"),
        "url": url, "attempts": int(rec.get("attempts") or 0) + 1, "status": "downloading",
    })
    _save_state(state)

    try:
        # 1. Download via existing resumable project download queue (`workflow.selection_download`)
        dl_folder = _external_storage_root() / "concert-downloads" / slug
        existing_mkv = next((f for f in dl_folder.glob("*.mkv") if vid in f.stem), None) if dl_folder.is_dir() else None
        if not existing_mkv:
            rc = _run_cmd([
                sys.executable, "-m", "workflow.selection_download",
                "--url", url, "--concert-folder", slug,
                "--title", raw_title, "--artist", artist,
            ], timeout=1200)
            if rc != 0:
                raise RuntimeError(f"selection_download failed (rc={rc})")
            existing_mkv = next((f for f in dl_folder.glob("*.mkv") if vid in f.stem), None)
        if not existing_mkv or not existing_mkv.is_file():
            raise RuntimeError(f"Downloaded .mkv not found in {dl_folder}")
        rec["source_file"] = str(existing_mkv)
        rec["status"] = "preparing_subtitles"
        _save_state(state)

        # 2. Register into `workflow.live` if not already registered
        if not (CONCERTS / slug / "concert.json").is_file():
            rc = _run_cmd([
                sys.executable, "-m", "workflow.live", "new", slug,
                "--kind", "single",
                "--source", str(existing_mkv),
                "--song-title", song_title,
                "--artist", artist,
                "--artist-zh", artist_zh,
                "--title", event_zh,
                "--title-en", event_en,
                "--date", pub_date,
            ], timeout=120)
            if rc != 0:
                raise RuntimeError(f"workflow.live new {slug} failed (rc={rc})")

        c = Concert(slug)
        if not c.song_items():
            rc = _run_cmd([
                sys.executable, "-m", "workflow.live", "run", slug,
                "--from", "source", "--to", "split",
                "--local", "--wait-for-dispatch",
            ], timeout=600)
            if rc != 0:
                raise RuntimeError(f"workflow.live source..split stage failed (rc={rc})")
        song_item = c.song_items()[0]
        song_dir = c.song_dir(song_item)

        # 3. Pre-subtitles compliance gate (`check_pre`, v3 visual required) before burning ASR/translation/4K
        comp = read_json(song_dir / "reports/compliance_pre.json", {}) or {}
        if comp.get("policy_version") != POLICY_VERSION or comp.get("visual_level") != "pass":
            comp = check_pre(c, song_item, force=(comp.get("visual_level") != "pass"))
        if comp.get("level") != "pass" or comp.get("visual_level") != "pass":
            rec["status"] = "blocked_compliance"
            rec["compliance_summary"] = comp.get("summary") or f"level={comp.get('level')} visual={comp.get('visual_level')}"
            _save_state(state)
            _log(f"BLOCKED (compliance_pre): {slug} {artist} - {song_title} -> {rec['compliance_summary']}")
            return False

        # 4. Run standard `workflow.live` source -> preview (subtitles + posting + preview)
        rc = _run_cmd([
            sys.executable, "-m", "workflow.live", "run", slug,
            "--from", "source", "--to", "preview",
            "--local", "--wait-for-dispatch",
        ], timeout=3600)
        if rc != 0:
            raise RuntimeError(f"workflow.live source..preview failed (rc={rc})")

        # 5. Render Cover v2.2 (1920x1080 16:9 + true full-bleed 1440x1080 4:3)
        rec["status"] = "rendering_cover_v2"
        _save_state(state)
        cover_out = ROOT / "work/cover_v2_new_uploads/discovery" / slug / song_item["name"]
        cover_out.mkdir(parents=True, exist_ok=True)
        res = select_and_render_v2(c, song_item, cover_out)
        p16 = cover_out / "cover_v2_full.jpg"
        p43 = cover_out / "cover_v2_4x3_full.jpg"
        res["image"].save(p16, format="JPEG", quality=95, subsampling=0)
        if res.get("image_4x3") is not None:
            res["image_4x3"].save(p43, format="JPEG", quality=94, subsampling=0)
        staged = stage_local_cover_v2(c, song_item, p16, "disc_v2", prebuilt_4x3_path=p43 if p43.is_file() else None)
        sync_bundle_after_cover_release(c, song_item, staged)

        # 6. 4K60 Delivery (Bilibili single-channel Apple streaming HEVC)
        rec["status"] = "rendering_4k"
        _save_state(state)
        rc = _run_cmd([
            sys.executable, "-m", "workflow.live", "run", slug,
            "--from", "delivery", "--to", "delivery",
            "--confirmed", "--local", "--wait-for-dispatch",
        ], timeout=3600)
        if rc != 0:
            raise RuntimeError(f"workflow.live delivery failed (rc={rc})")

        # Re-assert Cover v2.2 paths after delivery bundle write
        sync_bundle_after_cover_release(c, song_item, staged)
        rec["status"] = "ready_to_publish"
        rec["song_dir"] = str(song_dir.resolve())
        rec["ready_at"] = _now_iso()
        _save_state(state)
        _log(f"DISCOVERY 4K READY: {slug} {artist} - {song_title}")
        return True
    except Exception as exc:
        rec["status"] = "failed"
        rec["error"] = str(exc)[:400]
        rec["failed_at"] = _now_iso()
        _save_state(state)
        _log(f"DISCOVERY ERR {slug}: {exc}")
        return False


def _priority_concert_specs():
    """Return normalized priority concert dicts from `priority_concerts.json`."""
    raw = read_json(PRIORITY_CONCERTS_JSON, []) or []
    out = []
    for entry in raw:
        if isinstance(entry, str) and entry.strip():
            out.append({
                "slug": entry.strip(),
                "songs": [],
                "burst": True,
                "min_other_uploads_between": 0,
                "pause_publish": False,
                "publish_after": "",
            })
        elif isinstance(entry, dict) and str(entry.get("slug") or "").strip():
            raw_songs = entry.get("songs") or []
            songs = [str(s).strip() for s in raw_songs if str(s).strip()] if isinstance(raw_songs, list) else []
            out.append({
                "slug": str(entry["slug"]).strip(),
                "songs": songs,
                "burst": bool(entry.get("burst", False)),
                "min_other_uploads_between": max(0, int(entry.get("min_other_uploads_between") or 0)),
                "pause_publish": bool(entry.get("pause_publish", False)),
                "pause_produce": bool(entry.get("pause_produce", False)),
                "publish_after": str(entry.get("publish_after") or "").strip(),
            })
    return out


def _publish_paused_now(spec, *, now_ts=None):
    """Return True when publishing for a priority concert is temporarily paused (production still runs)."""
    if spec.get("pause_publish"):
        return True
    after_raw = str(spec.get("publish_after") or "").strip()
    if not after_raw:
        return False
    try:
        from zoneinfo import ZoneInfo
        dt = datetime.fromisoformat(after_raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        cur = time.time() if now_ts is None else float(now_ts)
        return cur < dt.timestamp()
    except Exception:
        return False


def _priority_concert_rules():
    """Return list of `(slug, burst_bool, min_other_uploads_between)` from `priority_concerts.json`."""
    return [
        (s["slug"], s["burst"], s["min_other_uploads_between"])
        for s in _priority_concert_specs()
    ]


def _priority_concert_entries():
    """Return list of `(slug, burst_bool)` from `priority_concerts.json` (supports string or `{slug, burst}`)."""
    return [(slug, burst) for slug, burst, _ in _priority_concert_rules()]


def _priority_concert_slugs():
    return [slug for slug, _ in _priority_concert_entries()]


def _selected_song_items(concert, spec):
    """Return ordered song items for a priority spec (all songs, or exact ordered `spec['songs']` subset)."""
    all_items = list(concert.song_items())
    subset = spec.get("songs") or []
    if not subset:
        return all_items
    by_name = {it["name"]: it for it in all_items}
    return [by_name[nm] for nm in subset if nm in by_name]


def _subtitle_quality_gate(song_dir, *, max_head_gap_s=28.0, max_tail_gap_s=35.0, max_unconfirmed_ratio=0.35):
    """Return list of blocking subtitle/boundary defects for unreviewed auto-pipeline songs.

    Prevents wasting 4K render time or publishing sliced concert tracks with huge dead/interlude
    intros/outros or heavily unaligned/garbled ASR. OCR-calibrated tracks are exempted from the
    unconfirmed ratio check (their cues come from a verified reference).
    """
    d = Path(song_dir)
    if d.name == "00_full_concert":
        return []
    lines = read_json(d / "subs/lines.json", [])
    if not isinstance(lines, list) or not lines:
        return []
    # Respect explicit manual approval or OCR reference calibration
    sj = read_json(d / "song.json", {}) or {}
    if sj.get("subtitle_review") == "approved" or sj.get("source_review") == "approved":
        return []
    is_ocr = any("OCR" in str(r.get("strategy") or "") for r in lines[:5])
    non_empty = [r for r in lines if (r.get("text") or "").strip()]
    issues = []
    if not is_ocr and len(lines) >= 15:
        unconf = sum(1 for r in lines if r.get("verdict") == "unconfirmed" or not (r.get("text") or "").strip())
        ratio = unconf / len(lines)
        if ratio >= max_unconfirmed_ratio:
            issues.append(f"未对齐/空字幕占比过高 ({round(ratio * 100)}%, {unconf}/{len(lines)})")
    sl = sj.get("slice") or [0, 0]
    start_s = float(sl[0] or 0)
    end_s = float(sl[1] or 0)
    dur_s = end_s - start_s
    if not is_ocr and start_s > 5.0 and dur_s > 30.0 and non_empty:
        first_s = min(float(r.get("start_ms") or 0) for r in non_empty) / 1000.0
        last_e = max(float(r.get("end_ms") or 0) for r in non_empty) / 1000.0
        if first_s >= max_head_gap_s:
            issues.append(f"片头无有效字幕过长 ({first_s:.1f}s >= {max_head_gap_s:.0f}s)")
        if dur_s - last_e >= max_tail_gap_s:
            issues.append(f"片尾无有效字幕过长 ({dur_s - last_e:.1f}s >= {max_tail_gap_s:.0f}s)")
    return issues


def _has_any_publish_receipt(song_dir):
    """Return True if a song already has ANY active Bilibili receipt (prevents duplicate upload after in-place re-render)."""
    if current_receipt(song_dir):
        return True
    pub = read_json(Path(song_dir) / "post/publish.json", {}) or {}
    return bool(pub.get("bvid") or (pub.get("bilibili") or {}).get("bvid"))


def produce_one_priority_concert(state):
    """Priority 0 (Top): produce 1 song from `priority_concerts.json` (subtitles -> posting -> preview -> Cover v3 -> 4K60 delivery)."""
    specs = _priority_concert_specs()
    if not specs:
        return False
    pc_state = state.setdefault("priority_concerts", {})
    for spec in specs:
        slug = spec["slug"]
        if spec.get("pause_produce") or (CONCERTS / slug / "workflow/PAUSED").is_file():
            continue
        has_subset = bool(spec.get("songs"))
        cdir = CONCERTS / slug
        if not (cdir / "concert.json").is_file():
            continue
        if has_subset:
            if not (cdir / "setlist.json").is_file():
                continue
        elif not (cdir / "segments.json").is_file() or not (cdir / "setlist.json").is_file():
            _log(f"PRIORITY CONCERT INIT (source..split): {slug}")
            rc = _run_cmd([
                sys.executable, "-m", "workflow.live", "run", slug,
                "--from", "source", "--to", "split",
                "--local", "--wait-for-dispatch",
            ], timeout=None)
            if rc != 0 or not (cdir / "setlist.json").is_file():
                continue
        c = Concert(slug)
        # If full-concert preview exists and ALL split songs have finalized subtitles,
        # prioritize delivering `00_full_concert` 4K60 + Cover v3 so it can be uploaded & pinned at #1 in the collection!
        fc_it = None if has_subset else c.full_concert_item()
        if fc_it is not None:
            fc_key = f"{slug}/{fc_it['name']}"
            fc_rec = pc_state.setdefault(fc_key, {})
            fc_dir = c.song_dir(fc_it)
            fc_bu = read_json(fc_dir / "post/bili_upload.json", {})
            all_subs_ready = all((c.song_dir(it) / "subs/lyrics_poetic.ass").is_file() for it in c.song_items())
            if (
                all_subs_ready
                and not current_receipt(fc_dir)
                and not Path(fc_bu.get("视频文件") or "").is_file()
                and fc_rec.get("status") not in ("ready_to_publish", "published", "failed")
            ):
                _log(f"PRIORITY FULL-CONCERT 4K60 #1: {fc_key} (all {len(c.song_items())} songs subtitles ready!)")
                fc_rec["status"] = "delivering_full_concert_4k"
                fc_rec["updated_at"] = _now_iso()
                _save_state(state)
                rc = _run_cmd([
                    sys.executable, "-m", "workflow.live", "full-concert", slug, "--deliver",
                ], timeout=72000)
                if rc != 0:
                    fc_rec["status"] = "failed"
                    fc_rec["error"] = f"full_concert deliver rc={rc}"
                    _save_state(state)
                    return True
                fc_rec["status"] = "ready_to_publish"
                fc_rec["ready_at"] = _now_iso()
                _save_state(state)
                _log(f"PRIORITY FULL-CONCERT READY TO PUBLISH: {fc_key}")
                return True
        from workflow.dedup import DEDUP_INDEX_PATH, check_song_pre_production, load_or_refresh_index
        dedup_index = None
        for it in _selected_song_items(c, spec):
            nm = it["name"]
            key = f"{slug}/{nm}"
            rec = pc_state.setdefault(key, {})
            d = c.song_dir(it)
            bu = read_json(d / "post/bili_upload.json", {})
            already_has_4k = Path(bu.get("视频文件") or "").is_file()
            if rec.get("status") == "ready_to_publish" and not already_has_4k and not _has_any_publish_receipt(d):
                rec["status"] = "pending_rerender"
                rec["updated_at"] = _now_iso()
            if rec.get("status") in ("ready_to_publish", "published", "blocked_compliance", "blocked_quality", "skipped_duplicate", "failed"):
                continue
            if is_blocked_artist(it.get("artist"), it.get("title"), slug):
                rec["status"] = "blocked_compliance"
                rec["compliance_summary"] = "艺人已列入永久禁投黑名单"
                _save_state(state)
                continue
            if _has_any_publish_receipt(d):
                rec["status"] = "published"
                _save_state(state)
                continue
            if not already_has_4k and slug in ("singles", "selection_singles"):
                if dedup_index is None:
                    dedup_index = load_or_refresh_index(
                        concerts_dir=CONCERTS,
                        index_path=DEDUP_INDEX_PATH if CONCERTS == (ROOT / "concerts") else None,
                    )
                dup_hit = check_song_pre_production(c, it, index=dedup_index, concerts_dir=CONCERTS)
                if dup_hit:
                    (d / "reports").mkdir(parents=True, exist_ok=True)
                    write_json(d / "reports/dedup_check.json", {**dup_hit, "checked_at": _now_iso()})
                    rec["status"] = "skipped_duplicate"
                    rec["duplicate_reason"] = dup_hit["reason"]
                    rec["duplicate_of"] = dup_hit.get("matched_key") or ""
                    rec["duplicate_bvid"] = dup_hit.get("matched_bvid") or ""
                    rec["updated_at"] = _now_iso()
                    _save_state(state)
                    _log(
                        f"SKIPPED DUPLICATE BEFORE PREVIEW: {key} -> {dup_hit['reason']} "
                        f"({dup_hit.get('matched_key')} {dup_hit.get('matched_bvid')})"
                    )
                    continue
            if already_has_4k:
                c16 = str(bu.get("封面16:9") or "")
                c43 = str(bu.get("封面4:3") or "")
                if "_v2_" in c16 and "fullbleed" in c43 and Path(c16).is_file() and Path(c43).is_file():
                    rec["status"] = "ready_to_publish"
                    _save_state(state)
                    continue

            _log(f"PRIORITY CONCERT #1: {key} ({it.get('artist')} - {it.get('title')})")
            if not already_has_4k:
                rec["status"] = "subtitles_preview"
                rec["updated_at"] = _now_iso()
                _save_state(state)

                rc = _run_cmd([
                    sys.executable, "-m", "workflow.live", "run", slug,
                    "--from", "subtitles", "--to", "preview",
                    "--local", "--wait-for-dispatch", "--songs", nm,
                ], timeout=None)
                if rc != 0:
                    rec["status"] = "failed"
                    rec["error"] = f"subtitles_preview rc={rc}"
                    _save_state(state)
                    return True

                q_issues = _subtitle_quality_gate(d)
                if q_issues:
                    rec["status"] = "blocked_quality"
                    rec["reason"] = "; ".join(q_issues)[:240]
                    _save_state(state)
                    _log(f"PRIORITY CONCERT BLOCKED QUALITY {key}: {'; '.join(q_issues)}")
                    return True

                # Refresh 00_full_concert preview subtitles incrementally (<0.5s) if full-concert preview exists
                if not has_subset and ((c.dir / "full_concert.json").is_file() or (c.songs / "00_full_concert").is_dir()):
                    try:
                        from workflow.full_concert import rebuild_full_concert_subs
                        rebuild_full_concert_subs(c)
                    except Exception as exc:
                        _log(f"FULL CONCERT REBUILD WARN {slug}: {exc}")

            pre = check_pre(c, it)
            if pre.get("level") == "block":
                rec["status"] = "blocked_compliance"
                rec["compliance_summary"] = pre.get("summary")
                _save_state(state)
                _log(f"PRIORITY CONCERT BLOCKED PRE {key}: {pre.get('summary')}")
                return True

            # Render Cover v3 (16:9 + full-bleed 4:3) & sync formal delivery_bundle
            try:
                rec["status"] = "rendering_cover_v3"
                _save_state(state)
                cover_out = ROOT / "work/cover_v2_new_uploads/priority_concerts" / slug / nm
                cover_out.mkdir(parents=True, exist_ok=True)
                res = select_and_render_v2(c, it, cover_out)
                p16, p43 = cover_out / "cover_v3_full.jpg", cover_out / "cover_v3_4x3_full.jpg"
                res["image"].save(p16, format="JPEG", quality=95, subsampling=0)
                if res.get("image_4x3") is not None:
                    res["image_4x3"].save(p43, format="JPEG", quality=94, subsampling=0)
                staged = stage_local_cover_v2(c, it, p16, "v3_prio", prebuilt_4x3_path=p43 if p43.is_file() else None)
                sync_bundle_after_cover_release(c, it, staged)
            except Exception as exc:
                _log(f"PRIORITY CONCERT COVER ERR {key}: {exc}")
                rec["status"] = "failed"
                rec["error"] = f"cover_v3: {str(exc)[:200]}"
                _save_state(state)
                return True

            if not already_has_4k:
                rec["status"] = "delivering_4k"
                _save_state(state)
                rc = _run_cmd([
                    sys.executable, "-m", "workflow.live", "run", slug,
                    "--from", "delivery", "--to", "delivery",
                    "--confirmed", "--local", "--wait-for-dispatch", "--songs", nm,
                ], timeout=None)
                if rc != 0:
                    rec["status"] = "failed"
                    rec["error"] = f"delivery rc={rc}"
                    _save_state(state)
                    return True

                # Re-assert Cover v3 paths (16:9 + full-bleed 4:3) after delivery_bundle.write_bundle!
                sync_bundle_after_cover_release(c, it, staged)

            bu = read_json(d / "post/bili_upload.json", {})
            post_rep = check_post(d, bu)
            if post_rep.get("level") == "block":
                rec["status"] = "blocked_compliance"
                rec["compliance_summary"] = post_rep.get("summary")
                _save_state(state)
                _log(f"PRIORITY CONCERT BLOCKED POST {key}: {post_rep.get('summary')}")
                return True

            rec["status"] = "ready_to_publish"
            rec["ready_at"] = _now_iso()
            _save_state(state)
            _log(f"PRIORITY CONCERT READY TO PUBLISH: {key}")
            return True
    return False


def _prio_upload_rank(artist_key):
    try:
        return HIGH_PRIORITY_UPLOAD_ARTISTS.index(artist_key)
    except ValueError:
        return len(HIGH_PRIORITY_UPLOAD_ARTISTS)


def _high_priority_streak(recent_events_desc):
    """Count how many consecutive latest uploads belong to `HIGH_PRIORITY_UPLOAD_ARTISTS`."""
    hi = set(HIGH_PRIORITY_UPLOAD_ARTISTS)
    streak = 0
    for _, akey, _ in recent_events_desc:
        if akey in hi:
            streak += 1
        else:
            break
    return streak


def _should_interleave_other_artist(prio_candidates, recent_events_desc, by_artist_24h):
    """Return `(best_prio_cand, prefer_other_artist_first)` for balanced priority + other-artist interleaving."""
    if not prio_candidates:
        return None, False
    for cand in prio_candidates:
        if cand["burst"]:
            return cand, False
    last_artist = recent_events_desc[0][1] if recent_events_desc else ""
    hi_streak = _high_priority_streak(recent_events_desc)

    def _sort_key(c):
        ak = c["artist_key"]
        same_as_last = 1 if (last_artist and ak == last_artist) else 0
        is_not_top = 0 if (c.get("top_discovery") or ak in TOP_PRIORITY_UPLOAD_ARTISTS) else 1
        return (
            same_as_last,
            is_not_top,
            by_artist_24h.get(ak, 0),
            _prio_upload_rank(ak),
            c["spec_idx"],
        )

    best = min(prio_candidates, key=_sort_key)
    same_artist_back_to_back = bool(last_artist and best["artist_key"] == last_artist)
    is_top = bool(best.get("top_discovery")) or (best["artist_key"] in TOP_PRIORITY_UPLOAD_ARTISTS)
    prefer_other = (not is_top and hi_streak >= HIGH_PRIORITY_INTERLEAVE_STREAK) or same_artist_back_to_back
    return best, prefer_other


def _pick_publish_candidate(state):
    """Priority 0: high-priority artists round-robin (盆栽/霉霉/匠妹/喇嘛) interleaved with
    other ready artists from Discovery (Priority A) and Historical 4K (Priority B).

    Enforces per-artist (`<= 7/24h`; The Weeknd & Taylor Swift unlocked up to `MAX_24H_UPLOADS=42` with `>= 1`
    other-artist upload between consecutive posts) and per-concert rolling 24h diversification. Same-title songs
    from different videos (e.g. MV vs live) are allowed; deduplication is strictly per-video via publish receipts.
    Top-priority artists (Lady Gaga, Adele, Billie Eilish) go first across both concerts and ready `selection_singles`.
    """
    _, by_artist_24h, by_concert_24h, _recent_songs_30d, recent_events_desc = _recent_upload_stats_full()
    last_artist = recent_events_desc[0][1] if recent_events_desc else ""

    # Priority 0: Collect next eligible ready song from each priority spec so high-priority artists rotate fairly
    has_pending_burst_concert = False
    prio_candidates = []
    for spec_idx, spec in enumerate(_priority_concert_specs()):
        slug = spec["slug"]
        burst = spec["burst"]
        min_other_gap = spec["min_other_uploads_between"]
        if _publish_paused_now(spec):
            continue
        cdir = CONCERTS / slug
        if not (cdir / "concert.json").is_file():
            continue
        if not (cdir / "setlist.json").is_file():
            if burst:
                has_pending_burst_concert = True
            continue
        c = Concert(slug)
        c_akey = _norm_artist_key((read_json(c.info, {}) or {}).get("artist"))
        has_subset = bool(spec.get("songs"))
        fc = None if has_subset else c.full_concert_item()
        ordered_items = ([fc] if fc is not None else []) + _selected_song_items(c, spec)
        is_virtual_singles = slug in ("selection_singles", "singles")
        for it in ordered_items:
            nm = it["name"]
            key = f"{slug}/{nm}"
            d = c.song_dir(it)
            if _has_any_publish_receipt(d):
                (state.setdefault("priority_concerts", {}).setdefault(key, {}))["status"] = "published"
                continue
            if (state.get("priority_concerts") or {}).get(key, {}).get("status") in ("publish_uncertain", "blocked_compliance", "blocked_quality", "skipped_duplicate"):
                continue
            if burst:
                has_pending_burst_concert = True
            it_akey = _norm_artist_key(it.get("artist") or c_akey)
            # Non-burst priority concerts respect per-concert & per-artist daily spread + inter-artist spacing
            if not burst and nm != "00_full_concert":
                if not is_virtual_singles and by_concert_24h.get(slug, 0) >= _concert_max_24h(it_akey):
                    break
                if it_akey and by_artist_24h.get(it_akey, 0) >= _artist_max_24h(it_akey):
                    if is_virtual_singles:
                        continue
                    break
                if _needs_more_other_uploads(
                    recent_events_desc,
                    artist_key=it_akey,
                    concert_slug=None if is_virtual_singles else slug,
                    concert_min_gap=min_other_gap,
                ):
                    if is_virtual_singles:
                        continue
                    break
            bu = read_json(d / "post/bili_upload.json", {})
            if not Path(bu.get("视频文件") or "").is_file():
                continue
            if not _ensure_v3_visual_pass(c, it):
                continue
            _refresh_upload_title_v1(d)
            bu = read_json(d / "post/bili_upload.json", {})
            post_rep = check_post(d, bu)
            if post_rep.get("level") != "pass":
                continue
            if _subtitle_quality_gate(d):
                continue
            c16 = str(bu.get("封面16:9") or "")
            c43 = str(bu.get("封面4:3") or "")
            if not (Path(c16).is_file() and Path(c43).is_file() and "fullbleed" in c43):
                continue
            prio_candidates.append({
                "spec_idx": spec_idx,
                "burst": burst,
                "artist_key": it_akey,
                "payload": ("priority_concert", key, d, {"artist": it.get("artist"), "title": it.get("title")}),
            })
            break

    # Promote ready `3★+3★` Discovery singles straight into Priority 0 so they publish ahead of concerts
    for vid, rec in (state.get("discovery") or {}).items():
        if rec.get("status") != "ready_to_publish":
            continue
        if not (int(rec.get("popularity") or 0) == 3 and int(rec.get("virality") or 0) == 3):
            continue
        if is_blocked_artist(rec.get("artist"), rec.get("title"), rec.get("raw_title")):
            rec["status"] = "blocked_compliance"
            rec["compliance_summary"] = "艺人已列入永久禁投黑名单"
            continue
        akey = _norm_artist_key(rec.get("artist"))
        if akey and by_artist_24h.get(akey, 0) >= _artist_max_24h(akey):
            continue
        if akey and _needs_more_other_uploads(recent_events_desc, artist_key=akey):
            continue
        sd = Path(rec.get("song_dir") or "")
        if not sd.is_dir() or current_receipt(sd):
            if sd.is_dir() and current_receipt(sd):
                rec["status"] = "published"
            continue
        bu = read_json(sd / "post/bili_upload.json", {})
        if not Path(bu.get("视频文件") or "").is_file():
            continue
        slug = rec.get("slug") or sd.parent.parent.name
        try:
            dc = Concert(slug)
            dit = dc.item(sd.name)
            if not _ensure_v3_visual_pass(dc, dit):
                rec["status"] = "blocked_compliance"
                rec["compliance_summary"] = "未通过新版视觉合规审核"
                continue
            _refresh_upload_title_v1(sd)
        except Exception as exc:
            _log(f"TOP DISC CHECK SKIP {vid}: {exc}")
            continue
        prio_candidates.append({
            "spec_idx": -200,
            "burst": False,
            "top_discovery": True,
            "artist_key": akey,
            "payload": ("discovery", vid, sd, rec),
        })

    # Also promote 1 already-verified ready single per TOP_PRIORITY_UPLOAD_ARTISTS from `selection_singles`
    # so Gaga / Adele / Billie Eilish beat unlocked Weeknd / Taylor concerts without needing hardcoded IDs.
    top_set = set(TOP_PRIORITY_UPLOAD_ARTISTS)
    seen_top_artists = {c["artist_key"] for c in prio_candidates if c["artist_key"] in top_set}
    if len(seen_top_artists) < len(top_set) and (CONCERTS / "selection_singles/setlist.json").is_file():
        sc = Concert("selection_singles")
        for it in sc.song_items():
            nm = it["name"]
            if nm == "youtube_JGwWNGJdvx8" or (state.get("historical_4k") or {}).get(nm) == "publish_uncertain":
                continue
            akey = _norm_artist_key(it.get("artist"))
            if akey not in top_set or akey in seen_top_artists:
                continue
            if by_artist_24h.get(akey, 0) >= _artist_max_24h(akey):
                continue
            if _needs_more_other_uploads(recent_events_desc, artist_key=akey):
                continue
            d = sc.song_dir(it)
            if _has_any_publish_receipt(d):
                continue
            bu = read_json(d / "post/bili_upload.json", {})
            if not Path(bu.get("视频文件") or "").is_file():
                continue
            pre = read_json(d / "reports/compliance_pre.json", {}) or {}
            if pre.get("level") != "pass" or pre.get("visual_level") != "pass":
                continue
            _refresh_upload_title_v1(d)
            bu = read_json(d / "post/bili_upload.json", {})
            if check_post(d, bu).get("level") != "pass":
                continue
            c16 = str(bu.get("封面16:9") or "")
            c43 = str(bu.get("封面4:3") or "")
            if not ("_v2_" in c16 and "fullbleed" in c43 and Path(c16).is_file() and Path(c43).is_file()):
                continue
            prio_candidates.append({
                "spec_idx": -100 + _prio_upload_rank(akey),
                "burst": False,
                "artist_key": akey,
                "payload": ("historical", nm, d, {"artist": it.get("artist"), "title": it.get("title")}),
            })
            seen_top_artists.add(akey)
            if len(seen_top_artists) >= len(top_set):
                break

    best_prio, prefer_other = _should_interleave_other_artist(prio_candidates, recent_events_desc, by_artist_24h)
    if best_prio is not None and not prefer_other:
        return best_prio["payload"]
    if has_pending_burst_concert:
        return None

    hi_set = set(HIGH_PRIORITY_UPLOAD_ARTISTS)

    # Priority A: Discovery ready_to_publish (spread by artist, newest & 3-star first)
    disc_ready = []
    for vid, rec in (state.get("discovery") or {}).items():
        if rec.get("status") != "ready_to_publish":
            continue
        if is_blocked_artist(rec.get("artist"), rec.get("title"), rec.get("raw_title")):
            rec["status"] = "blocked_compliance"
            rec["compliance_summary"] = "艺人已列入永久禁投黑名单"
            continue
        akey = _norm_artist_key(rec.get("artist"))
        if akey and by_artist_24h.get(akey, 0) >= _artist_max_24h(akey):
            continue
        if akey and _needs_more_other_uploads(recent_events_desc, artist_key=akey):
            continue
        sd = Path(rec.get("song_dir") or "")
        if not sd.is_dir():
            continue
        if current_receipt(sd):
            rec["status"] = "published"
            continue
        bu = read_json(sd / "post/bili_upload.json", {})
        if not Path(bu.get("视频文件") or "").is_file():
            continue
        slug = rec.get("slug") or sd.parent.parent.name
        try:
            dc = Concert(slug)
            dit = dc.item(sd.name)
            if not _ensure_v3_visual_pass(dc, dit):
                rec["status"] = "blocked_compliance"
                rec["compliance_summary"] = "未通过新版视觉合规审核"
                continue
            _refresh_upload_title_v1(sd)
        except Exception as exc:
            _log(f"DISC COMPLIANCE CHECK SKIP {vid}: {exc}")
            continue
        same_last = 1 if (last_artist and akey == last_artist) else 0
        interleave_other_rank = (1 if akey in hi_set else 0) if prefer_other else 0
        disc_ready.append((
            same_last,
            interleave_other_rank,
            by_artist_24h.get(akey, 0),
            rec.get("published_date") or "",
            0 if int(rec.get("popularity") or 0) == 3 else 1,
            -int(rec.get("virality") or 0),
            vid, sd, rec,
        ))
    if disc_ready:
        disc_ready.sort(key=lambda x: (x[0], x[1], x[2], tuple(-ord(ch) for ch in x[3]), x[4], x[5]))
        _, _, _, _, _, _, vid, sd, rec = disc_ready[0]
        return ("discovery", vid, sd, rec)

    # Priority B: Historical ready 4K single from selection_singles
    # Round-robin across artists (`by_artist_24h < MAX_PER_ARTIST_24H`), per-video dedup only, newest first!
    c = Concert("selection_singles")
    pref = ["Lady Gaga", "Adele", "Billie Eilish", "OneRepublic", "Sabrina Carpenter", "Bruno Mars", "BLACKPINK",
            "Justin Bieber", "Lorde", "Dua Lipa", "Ed Sheeran",
            "Shakira", "Bad Bunny", "Drake", "Rihanna"]

    def _hist_date_key(song_dir):
        dr = read_json(song_dir / "post_draft.json", {}) or {}
        perf_d = str((dr.get("performance") or {}).get("date") or "").strip()
        if re.match(r"^(?:19|20)\d{2}", perf_d):
            return perf_d[:10].ljust(10, "0")
        ry = (dr.get("song") or {}).get("release_year")
        if ry and re.match(r"^(?:19|20)\d{2}$", str(ry).strip()):
            return f"{str(ry).strip()}-00-00"
        intro = str((read_json(song_dir / "post/bili_upload.json", {}) or {}).get("简介") or "")[:300]
        m = re.search(r"(20\d{2}|19\d{2})年(?:(\d{1,2})月)?(?:(\d{1,2})日)?", intro)
        if m:
            y, mo, da = m.group(1), (m.group(2) or "00").zfill(2), (m.group(3) or "00").zfill(2)
            return f"{y}-{mo}-{da}"
        return "0000-00-00"

    hist = []
    for it in c.song_items():
        nm = it["name"]
        if nm == "youtube_JGwWNGJdvx8" or (state.get("historical_4k") or {}).get(nm) == "publish_uncertain":
            continue
        if is_blocked_artist(it.get("artist"), it.get("title")):
            continue
        artist = (it.get("artist") or "").strip()
        akey = _norm_artist_key(artist)
        if akey and by_artist_24h.get(akey, 0) >= _artist_max_24h(akey):
            continue
        if akey and _needs_more_other_uploads(recent_events_desc, artist_key=akey):
            continue
        d = c.song_dir(it)
        pub = read_json(d / "post/publish.json", {})
        if pub.get("bvid") or (pub.get("bilibili") or {}).get("bvid"):
            continue
        bu = read_json(d / "post/bili_upload.json", {})
        if not Path(bu.get("视频文件") or "").is_file():
            continue
        pre = read_json(d / "reports/compliance_pre.json", {}) or {}
        if pre.get("level") == "block":
            continue
        same_last = 1 if (last_artist and akey == last_artist) else 0
        is_not_top = 0 if akey in top_set else 1
        interleave_other_rank = (1 if akey in hi_set else 0) if prefer_other else 0
        a_rank = pref.index(artist) if artist in pref else 99
        pre_rank = 0 if pre.get("level") == "pass" else 1
        dkey = _hist_date_key(d)
        hist.append((same_last, is_not_top, interleave_other_rank, by_artist_24h.get(akey, 0), pre_rank, dkey, a_rank, nm, it, d, bu))

    # Spread across artists first (not same as last -> top priority -> other artist if interleaving -> 0 uploaded today), then newest date!
    hist.sort(key=lambda x: (x[0], x[1], x[2], x[3], x[4], tuple(-ord(ch) for ch in x[5]), x[6], x[7]))
    for _, _, _, _, pre_rank, _, _, nm, it, d, bu in hist:
        _refresh_upload_title_v1(d)
        bu = read_json(d / "post/bili_upload.json", {})
        rep_post = check_post(d, bu)
        if rep_post.get("level") != "pass":
            continue
        if not _ensure_v3_visual_pass(c, it):
            continue
        # Ensure Cover v2.2 full-bleed 4:3 + 16:9 before uploading!
        c16 = str(bu.get("封面16:9") or "")
        c43 = str(bu.get("封面4:3") or "")
        if "_v2_" not in c16 or "fullbleed" not in c43 or not Path(c16).is_file() or not Path(c43).is_file():
            try:
                cover_out = ROOT / "work/cover_v2_new_uploads/auto_hist" / nm
                cover_out.mkdir(parents=True, exist_ok=True)
                res = select_and_render_v2(c, it, cover_out)
                p16, p43 = cover_out / "cover_v2_full.jpg", cover_out / "cover_v2_4x3_full.jpg"
                res["image"].save(p16, format="JPEG", quality=95, subsampling=0)
                if res.get("image_4x3") is not None:
                    res["image_4x3"].save(p43, format="JPEG", quality=94, subsampling=0)
                staged = stage_local_cover_v2(c, it, p16, "auto_v2", prebuilt_4x3_path=p43 if p43.is_file() else None)
                sync_bundle_after_cover_release(c, it, staged)
            except Exception as exc:
                _log(f"HIST COVER SKIP {nm}: {exc}")
                continue
        return ("historical", nm, d, {"artist": it.get("artist"), "title": it.get("title")})

    # If we tried interleaving an other-artist song but none were eligible, fall back to our ready priority candidate!
    if best_prio is not None:
        return best_prio["payload"]
    return None


def maybe_publish_one(state):
    """Publish at most 1 video per tick if within safe rolling 24h Bilibili cap (`< 42`)."""
    if state.get("publish_halt_reason"):
        return False
    if time.time() < float(state.get("publish_paused_until") or 0):
        return False
    if time.time() - float(state.get("last_publish_at") or 0) < MIN_PUBLISH_GAP_SECONDS:
        return False
    rolling = _count_rolling_24h_uploads()
    if rolling >= MAX_24H_UPLOADS:
        return False

    cand = _pick_publish_candidate(state)
    if not cand:
        return False
    kind, key, song_dir, meta = cand
    bu = read_json(song_dir / "post/bili_upload.json", {})
    if kind == "priority_concert":
        q_issues = _subtitle_quality_gate(song_dir)
        if q_issues:
            rec = state.setdefault("priority_concerts", {}).setdefault(key, {})
            rec["status"] = "blocked_quality"
            rec["reason"] = "; ".join(q_issues)[:240]
            _save_state(state)
            _log(f"QUALITY GATE BLOCKED PUBLISH ({kind}): {key} -> {'; '.join(q_issues)}")
            return False
    rep_post = check_post(song_dir, bu)
    if rep_post.get("level") == "block":
        if kind == "discovery":
            state["discovery"][key]["status"] = "blocked_compliance"
            state["discovery"][key]["compliance_summary"] = rep_post.get("summary")
            _save_state(state)
        _log(f"POST BLOCKED ({kind}): {key} -> {rep_post.get('summary')}")
        return False

    _log(f"PUBLISHING ({kind}, 24h={rolling}/{MAX_24H_UPLOADS}): {key} {meta.get('artist','')} - {meta.get('title','')}")
    try:
        rc = _run_cmd([sys.executable, str(ROOT / "post_bili/upload.py"), str(song_dir), "--submit"], timeout=3600)
    except subprocess.TimeoutExpired:
        if kind == "discovery" and key in state.get("discovery", {}):
            state["discovery"][key]["status"] = "publish_uncertain"
            state["discovery"][key]["reason"] = "upload.py 超时且无回执，已整组终止子进程，需先线上查重再决定"
        elif kind == "priority_concert":
            rec = state.setdefault("priority_concerts", {}).setdefault(key, {})
            rec["status"] = "publish_uncertain"
            rec["reason"] = "upload.py 超时且无回执，已整组终止子进程，需先线上查重再决定"
        elif kind == "historical":
            state.setdefault("historical_4k", {})[key] = "publish_uncertain"
        _save_state(state)
        _log(f"PUBLISH UNCERTAIN (timeout, killed process group; will NOT auto-retry without dedup): {kind} {key}")
        return False
    if rc == 0 or current_receipt(song_dir):
        if kind == "discovery":
            state["discovery"][key]["status"] = "published"
            state["discovery"][key]["published_at"] = _now_iso()
        elif kind == "priority_concert":
            rec = state.setdefault("priority_concerts", {}).setdefault(key, {})
            rec["status"] = "published"
            rec["published_at"] = _now_iso()
        state["published_count"] = int(state.get("published_count") or 0) + 1
        state["last_publish_at"] = time.time()
        state["uploads_since_collection_sync"] = int(state.get("uploads_since_collection_sync") or 0) + 1
        _save_state(state)
        # Note: `save_new_receipt` already executes Step #1 immediate collection join (<1s) right on receipt save;
        # `retry_pending_collection_joins()` + the 6h periodic catch-up handle any transient retries without stalling uploads.
        # Codified full-concert post-publish step: post clickable song timeline as comment #1 and pin it
        if song_dir.name == "00_full_concert":
            try:
                from workflow.full_concert import publish_full_concert_timeline_comment
                pin_res = publish_full_concert_timeline_comment(Concert(song_dir.parent.parent.name))
                _log(f"FULL CONCERT PINNED TIMELINE COMMENT {key}: {pin_res.get('status')} rpid={pin_res.get('rpid')}")
            except Exception as exc:
                _log(f"FULL CONCERT PINNED COMMENT WARN {key}: {exc}")
        return True

    # Inspect latest publish log for 137022 (rate-limit), 137001 (account ban), or compliance block (prevent head-of-line stall!)
    logs_dir = song_dir / "logs"
    latest = max(logs_dir.glob("publish_*.log"), key=lambda p: p.stat().st_mtime, default=None) if logs_dir.is_dir() else None
    text = latest.read_text(errors="ignore") if latest else ""
    from workflow.compliance import upload_compliance_errors
    bu_cur = read_json(song_dir / "post/bili_upload.json", {}) or {}
    comp_errs = upload_compliance_errors(song_dir, bu_cur)
    if comp_errs:
        if kind == "discovery" and key in state.get("discovery", {}):
            state["discovery"][key]["status"] = "blocked_compliance"
            state["discovery"][key]["reason"] = "; ".join(comp_errs)[:240]
        elif kind == "priority_concert":
            rec = state.setdefault("priority_concerts", {}).setdefault(key, {})
            rec["status"] = "blocked_compliance"
            rec["reason"] = "; ".join(comp_errs)[:240]
        _save_state(state)
        _log(f"MARKED BLOCKED_COMPLIANCE (unblocking queue) {key}: {comp_errs[0][:120]}")
        return False
    if "137001" in text or "账号封禁中" in text:
        state["publish_halt_reason"] = f"账号封禁 (137001) on {key}"
        _save_state(state)
        _log(f"CRITICAL HALT PUBLISH: {state['publish_halt_reason']}")
    elif "137022" in text:
        state["publish_paused_until"] = time.time() + RATE_LIMIT_COOLDOWN_SECONDS
        _save_state(state)
        _log(f"RATE LIMITED (137022) on {key}: pausing uploads for 12h while production continues.")
    return False


def produce_one_historical_4k(state):
    """Fallback: render 1 historical confirmed song from `work/priority-4k-20261209/queue.json`."""
    q = read_json(HISTORICAL_4K_QUEUE, {}) or {}
    projs = q.get("projects") or []
    if not projs:
        return False
    slug = projs[0].get("concert") or "selection_singles"
    songs = projs[0].get("songs") or []
    c = Concert(slug)
    for nm in songs:
        if state.setdefault("historical_4k", {}).get(nm) in ("done", "failed", "blocked"):
            continue
        try:
            it = c.item(nm)
        except Exception:
            continue
        if is_blocked_artist(it.get("artist"), it.get("title")):
            state["historical_4k"][nm] = "blocked"
            _save_state(state)
            continue
        d = c.song_dir(it)
        pub = read_json(d / "post/publish.json", {})
        bu = read_json(d / "post/bili_upload.json", {})
        if pub.get("bvid") or Path(bu.get("视频文件") or "").is_file():
            state["historical_4k"][nm] = "done"
            continue
        if not _ensure_v3_visual_pass(c, it):
            state["historical_4k"][nm] = "blocked"
            _save_state(state)
            continue
        _log(f"HISTORICAL 4K FALLBACK: {slug}/{nm} ({it.get('artist')} - {it.get('title')})")
        rc = _run_cmd([
            sys.executable, "-m", "workflow.live", "run", slug,
            "--from", "delivery", "--to", "delivery",
            "--confirmed", "--local", "--wait-for-dispatch",
            "--songs", nm,
        ], timeout=3600)
        state["historical_4k"][nm] = "done" if rc == 0 else "failed"
        _save_state(state)
        return rc == 0
    return False


def _publish_tick(state):
    """Run one decoupled publish + collection-maintenance pass (safe to call from publisher thread)."""
    did = False
    if maybe_publish_one(state):
        did = True
    try:
        from post_bili.rebuild_collections import retry_pending_collection_joins
        joined = retry_pending_collection_joins()
        if joined:
            _log(f"PENDING_COLLECTIONS_JOINED: {joined}")
    except Exception as exc:
        _log(f"PENDING_COLLECTIONS_WARN: {exc}")
    if time.time() - float(state.get("last_collection_sync_at") or 0) >= 21600:
        try:
            _run_cmd([sys.executable, "-m", "post_bili.rebuild_collections", "--sync-new"], timeout=90)
        except Exception as exc:
            _log(f"COLLECTION_SYNC_WARN: {exc}")
        state["last_collection_sync_at"] = time.time()
        _save_state(state)
    return did


def _publisher_loop(state, stop_event):
    """Independent publishing loop so 24h rolling upload slots never stall behind long 4K renders."""
    _log(f"Decoupled publisher thread STARTED (poll={PUBLISH_POLL_SECONDS}s, min_gap={MIN_PUBLISH_GAP_SECONDS}s).")
    while not stop_event.is_set() and not PAUSED_PATH.exists():
        try:
            did = _publish_tick(state)
        except Exception as exc:
            _log(f"PUBLISHER_THREAD_WARN: {exc}")
            did = False
        wait_s = 15 if did else PUBLISH_POLL_SECONDS
        stop_event.wait(wait_s)
    _log("Decoupled publisher thread STOPPED cleanly.")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--once", action="store_true", help="只执行一轮后退出（用于冒烟测试）")
    args = ap.parse_args()

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK_PATH.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _log("Continuous pipeline already running; exiting.")
            return 0

        _log("Continuous Discovery-first pipeline STARTED (decoupled publish + render; never stops unless PAUSED).")
        state = _load_state()
        stop_event = threading.Event()
        pub_thread = None
        if not args.once:
            pub_thread = threading.Thread(
                target=_publisher_loop, args=(state, stop_event), name="bili-publisher", daemon=True
            )
            pub_thread.start()
        try:
            while True:
                if PAUSED_PATH.exists():
                    _log("PAUSED file detected; stopping cleanly.")
                    return 0
                did_work = False

                if args.once:
                    if _publish_tick(state):
                        did_work = True

                if PAUSED_PATH.exists():
                    _log("PAUSED file detected; stopping cleanly.")
                    return 0

                # Priority 0a: Top-tier `3★+3★` Nov+ Discovery singles preempt regular priority concerts
                disc_top = pick_next_discovery(state, top_tier_only=True)
                _save_state(state)
                if disc_top is not None:
                    produce_discovery_single(disc_top, state)
                    did_work = True
                # Priority 0b: User top-priority concert (`priority_concerts.json`)
                elif produce_one_priority_concert(state):
                    did_work = True
                else:
                    # Priority 1: Remaining Nov+ 3-star Discovery single (`popularity==3` -> `virality==3`)
                    disc_item = pick_next_discovery(state)
                    _save_state(state)
                    if disc_item is not None:
                        produce_discovery_single(disc_item, state)
                        did_work = True
                    else:
                        # Priority 2: Fallback to 1 historical 4K song when no Discovery single is pending
                        if produce_one_historical_4k(state):
                            did_work = True

                if args.once:
                    return 0
                if not did_work:
                    _log(f"Idle (rolling_24h={_count_rolling_24h_uploads()}/{MAX_24H_UPLOADS}); sleeping {IDLE_POLL_SECONDS}s...")
                    time.sleep(IDLE_POLL_SECONDS)
        finally:
            stop_event.set()
            if pub_thread is not None:
                pub_thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
