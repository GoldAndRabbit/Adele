"""Pre-production deduplication index and gate (`work/dedup_index.json`).

Extracts normalized artist, core song title, media kind (mv/live/performance/acoustic),
event tokens, year window, and YouTube IDs across all concerts and singles so that ANY
production pipeline can reject duplicate live clips or duplicate MVs *before* spending
ASR / LLM translation / preview / 4K60 render resources.

CLI:
  .venv/bin/python -m workflow.dedup --rebuild
  .venv/bin/python -m workflow.dedup --audit-queue
"""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from workflow.live.paths import CONCERTS, ROOT
from workflow.selection_discovery import (
    CONCERT_SIGNAL_RE,
    LIVE_QUALIFIER_RE,
    LIVE_TRAILER_RE,
    PERFORMS_QUOTE_RE,
    TITLE_SUFFIX_NOISE_RE,
    YEAR_4DIGIT_RE,
    _clean_token,
    _record_youtube_ids,
    _split_artist_variants,
    _split_song_variants,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
DEDUP_INDEX_PATH = ROOT / "work/dedup_index.json"

# Recognized recurring venues / tours / festivals / awards for same-event matching.
EVENT_PATTERNS = [
    ("grammy", re.compile(r"\bgrammys?\b|格莱美", re.I)),
    ("vma", re.compile(r"\bvmas?\b", re.I)),
    ("brit", re.compile(r"\bbrits?\b|\bbrit\s+awards?\b|全英音乐奖", re.I)),
    ("bbma", re.compile(r"\bbbmas?\b|公告牌", re.I)),
    ("ama", re.compile(r"\bamas?\b|全美音乐奖", re.I)),
    ("mobo", re.compile(r"\bmobo\b", re.I)),
    ("super_bowl", re.compile(r"\bsuper\s+bowl\b|\bhalftime\b|超级碗", re.I)),
    ("coachella", re.compile(r"\bcoachella\b|科切拉", re.I)),
    ("glastonbury", re.compile(r"\bglastonbury\b|格拉斯顿伯里", re.I)),
    ("lollapalooza", re.compile(r"\blollapalooza\b|\blolla\b", re.I)),
    ("lowlands", re.compile(r"\blowlands\b", re.I)),
    ("reading", re.compile(r"\breading\b(?:\s+(?:festival|20\d{2}))?", re.I)),
    ("acl", re.compile(r"\baustin\s+city\s+limits\b|\bacl\b", re.I)),
    ("snl", re.compile(r"\bsnl\b|\bsaturday\s+night\s+live\b", re.I)),
    ("tiny_desk", re.compile(r"\btiny\s+desk\b", re.I)),
    ("live_lounge", re.compile(r"\blive\s+lounge\b", re.I)),
    ("kexp", re.compile(r"\bkexp\b", re.I)),
    ("first_take", re.compile(r"\bthe\s+first\s+take\b", re.I)),
    ("colors", re.compile(r"\bcolors\b", re.I)),
    ("jingle_bell_ball", re.compile(r"\bjingle\s+bell\s+ball\b", re.I)),
    ("iheart", re.compile(r"\biheart(?:radio)?\b", re.I)),
    ("fallon", re.compile(r"\bfallon\b|\btonight\s+show\b|今夜秀", re.I)),
    ("kimmel", re.compile(r"\bkimmel\b|鸡毛秀", re.I)),
    ("graham_norton", re.compile(r"\bgraham\s+norton\b", re.I)),
    ("royal_albert_hall", re.compile(r"\broyal\s+albert\s+hall\b", re.I)),
    ("abbey_road", re.compile(r"\babbey\s+road\b", re.I)),
    ("sofi", re.compile(r"\bsofi\b", re.I)),
    ("sao_paulo", re.compile(r"\bsao\s+paulo\b|圣保罗", re.I)),
    ("eternal_sunshine_tour", re.compile(r"\beternal\s+sunshine\s+tour\b|永恒阳光巡演", re.I)),
    ("eras_tour", re.compile(r"\beras\s+tour\b|时代巡演", re.I)),
    ("mayhem", re.compile(r"\bmayhem\b", re.I)),
    ("chromatica_ball", re.compile(r"\bchromatica\s+ball\b", re.I)),
    ("monster_ball", re.compile(r"\bmonster\s+ball\b", re.I)),
    ("big_steppers", re.compile(r"\bbig\s+steppers\b|大步者", re.I)),
    ("speak_yourself", re.compile(r"\bspeak\s+yourself\b|\bsy\s+in\s+seoul\b", re.I)),
    ("madrid", re.compile(r"\bmadrid\b|马德里", re.I)),
    ("mexico", re.compile(r"\bmexico\b|墨西哥", re.I)),
    ("rio", re.compile(r"\brio\b|\bcopacabana\b|里约", re.I)),
    ("chile", re.compile(r"\bchile\b|智利", re.I)),
    ("brasil", re.compile(r"\bbrasil\b|\bbrazil\b|巴西", re.I)),
    ("busan", re.compile(r"\bbusan\b|\byet\s+to\s+come\b", re.I)),
    ("montreux", re.compile(r"\bmontreux\b", re.I)),
]

MV_EDITION_NOISE_RE = re.compile(
    r"\s*[\(\[]\s*(?:explicit|clean|director'?s\s+cut|extended(?:\s+version)?|short\s+film|"
    r"official\s+(?:hd\s+|4k\s+)?(?:music\s+)?video|official|hd|4k|remastered|vevo)\s*[\)\]]\s*",
    re.I,
)
DANCE_PERF_RE = re.compile(r"\b(?:dance\s+practice|dance\s+performance|choreography|performance\s+video)\b", re.I)
ACOUSTIC_RE = re.compile(r"\b(?:acoustic|stripped|unplugged|piano\s+version)\b", re.I)
FEAT_TRAILER_RE = re.compile(r"\s+(?:feat\.?|ft\.?)\s+.+$", re.I)
SHOW_SUFFIX_RE = re.compile(
    r"\s*(?:/|\|)\s*(?:the\s+first\s+take|a\s+(?:performance\s+on\s+)?colors(?:\s+show)?|"
    r"tiny\s+desk(?:\s+concert)?|bbc\s+radio\s+1\s+live\s+lounge|live\s+on\s+kexp|"
    r"vevo\s+live|capital(?:'s)?\s+jingle\s+bell\s+ball.*|global\s+spin.*|reimagined.*)\s*$",
    re.I,
)
NON_SONG_TOKENS = {
    "the first take", "first take", "colors", "a colors show", "tiny desk", "tiny desk concert",
    "live", "live lounge", "kexp", "snl", "mv", "official video", "official music video",
}


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json_atomic(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def extract_event_tokens(*texts: str) -> list[str]:
    joined = " ".join(str(t or "") for t in texts)
    folded = _clean_token(joined)
    tokens = []
    for tag, pat in EVENT_PATTERNS:
        if pat.search(joined) or pat.search(folded):
            tokens.append(tag)
    return tokens


def classify_media_kind(title: str, *, concert_title: str = "", is_full_concert: bool = False) -> str:
    if is_full_concert:
        return "live"
    t = str(title or "")
    ct = str(concert_title or "")
    if DANCE_PERF_RE.search(t):
        return "performance"
    if (
        CONCERT_SIGNAL_RE.search(t)
        or SHOW_SUFFIX_RE.search(t)
        or (ct and (CONCERT_SIGNAL_RE.search(ct) or SHOW_SUFFIX_RE.search(f"/ {ct}")))
    ):
        return "live"
    if ACOUSTIC_RE.search(t):
        return "acoustic"
    return "mv"


def extract_core_song_keys(artist: str, title: str) -> list[str]:
    artist_variants = _split_artist_variants(artist)
    raw = str(title or "").strip()
    m_perf = PERFORMS_QUOTE_RE.search(raw)
    if m_perf:
        core = m_perf.group(1)
    else:
        core = SHOW_SUFFIX_RE.sub("", raw)
        core = TITLE_SUFFIX_NOISE_RE.sub(" ", core)
        core = LIVE_QUALIFIER_RE.sub(" ", core)
        core = LIVE_TRAILER_RE.sub(" ", core)
        core = MV_EDITION_NOISE_RE.sub(" ", core)
        if " - " in core or " – " in core:
            sep = " - " if " - " in core else " – "
            prefix, rest = core.split(sep, 1)
            p_tok = _clean_token(prefix)
            if not artist_variants or any(a in p_tok for a in artist_variants):
                core = rest
        # Strip trailing `ft. X` outside parens too so `Telephone ft. Beyoncé` matches `Telephone`.
        core_no_feat = FEAT_TRAILER_RE.sub("", core).strip()
        if len(_clean_token(core_no_feat)) >= 2:
            core = core_no_feat
    return [tok for tok in _split_song_variants(core) if tok not in NON_SONG_TOKENS]


def _load_raw_titles_by_vid(root: Path = ROOT) -> dict[str, str]:
    """Load raw YouTube titles keyed by video_id from selection-library.json & selection-discovery.json."""
    out: dict[str, str] = {}
    lib = _read_json(root / "web/selection-library.json", {})
    if isinstance(lib, dict):
        for artist in lib.get("artists") or []:
            for v in artist.get("videos") or []:
                vid = str(v.get("video_id") or "").strip()
                t = str(v.get("title") or "").strip()
                if vid and t:
                    out[vid] = t
    disc = _read_json(root / "web/selection-discovery.json", {})
    if isinstance(disc, dict):
        for day in disc.get("days") or []:
            for it in day.get("items") or []:
                vid = str(it.get("video_id") or "").strip()
                t = str(it.get("title") or "").strip()
                if vid and t and vid not in out:
                    out[vid] = t
    return out


def extract_dedup_fields(
    *,
    artist: str,
    title: str,
    raw_title: str = "",
    concert_slug: str = "",
    concert_title: str = "",
    date: str = "",
    youtube_id: str = "",
    is_full_concert: bool = False,
) -> dict:
    effective_title = str(raw_title or title or "").strip()
    artist_keys = _split_artist_variants(artist)
    song_keys = extract_core_song_keys(artist, effective_title)
    media_kind = classify_media_kind(effective_title, concert_title=concert_title, is_full_concert=is_full_concert)
    event_tokens = extract_event_tokens(effective_title, concert_title, concert_slug)
    feat_match = FEAT_TRAILER_RE.search(MV_EDITION_NOISE_RE.sub(" ", TITLE_SUFFIX_NOISE_RE.sub(" ", effective_title)))
    feat_key = _clean_token(feat_match.group(0)) if feat_match else ""
    years: set[str] = set()
    d_str = str(date or "")
    if len(d_str) >= 4 and d_str[:4].isdigit():
        y0 = int(d_str[:4])
        years.add(str(y0))
        if is_full_concert:
            years.add(str(y0 + 1))
    for y in YEAR_4DIGIT_RE.findall(f"{effective_title} {concert_title} {concert_slug}"):
        years.add(y)
    return {
        "artist_raw": str(artist or "").strip(),
        "artist_keys": artist_keys,
        "song_raw": str(title or "").strip(),
        "raw_title": effective_title,
        "song_keys": song_keys,
        "feat_key": feat_key,
        "media_kind": media_kind,
        "event_tokens": event_tokens,
        "years": sorted(years),
        "youtube_id": str(youtube_id or "").strip(),
    }


def build_dedup_index(*, concerts_dir: Path = CONCERTS, save_path: Path | None = DEDUP_INDEX_PATH) -> dict:
    """Scan concerts/ and build the structured dedup index (`work/dedup_index.json`)."""
    records: list[dict] = []
    raw_titles = _load_raw_titles_by_vid(ROOT) if concerts_dir == CONCERTS else {}
    if concerts_dir.exists():
        for folder in sorted(concerts_dir.iterdir()):
            if not folder.is_dir():
                continue
            info = _read_json(folder / "concert.json", {})
            if not isinstance(info, dict) or not info:
                continue
            slug = folder.name
            is_single_bucket = (
                slug in ("singles", "selection_singles")
                or slug.startswith("disc_")
                or info.get("input_kind") == "single"
            )
            setlist = _read_json(folder / "setlist.json", {})
            sl_items = [it for it in (setlist.get("items") or []) if it.get("kind", "song") == "song"]
            is_full_concert = (not is_single_bucket) and len(sl_items) >= 2

            concert_has_covered = False
            song_status_map: dict[str, tuple[str, str]] = {}
            for it in sl_items:
                nm = str(it.get("name") or "")
                sdir = folder / "songs" / nm
                pub = _read_json(sdir / "post/publish.json", {})
                bvid = ""
                if isinstance(pub, dict):
                    bvid = str(pub.get("bvid") or (pub.get("bilibili") or {}).get("bvid") or "").strip()
                if bvid:
                    song_status_map[nm] = ("published", bvid)
                    concert_has_covered = True
                    continue
                bu = _read_json(sdir / "post/bili_upload.json", {})
                has_4k = bool(isinstance(bu, dict) and bu.get("视频文件") and Path(str(bu["视频文件"])).exists())
                if not has_4k:
                    has_4k = (sdir / "products/bilibili-4k60.mp4").exists() or (sdir / "products/douyin-1080p60.mp4").exists()
                if has_4k or it.get("current_batch"):
                    song_status_map[nm] = ("delivered_4k", "")
                    concert_has_covered = True

            for it in sl_items:
                nm = str(it.get("name") or "")
                status, bvid = song_status_map.get(nm, ("", ""))
                if not status:
                    if is_full_concert and concert_has_covered:
                        status = "covered_in_concert"
                    else:
                        continue
                sdir = folder / "songs" / nm
                sj = _read_json(sdir / "song.json", {}) if (sdir / "song.json").is_file() else {}
                artist = it.get("artist") or info.get("artist") or ""
                if (not artist or str(artist).strip().lower() == "various artists") and isinstance(sj, dict):
                    artist = sj.get("artist") or artist
                title = it.get("title") or (sj.get("title") if isinstance(sj, dict) else "") or nm
                yt_ids = _record_youtube_ids(it) or _record_youtube_ids(sj) or _record_youtube_ids(info)
                if not yt_ids and nm.startswith("youtube_") and len(nm) == len("youtube_") + 11:
                    yt_ids = [nm[len("youtube_"):]]
                yt_id = yt_ids[0] if yt_ids else ""
                fields = extract_dedup_fields(
                    artist=str(artist),
                    title=str(title),
                    raw_title=raw_titles.get(yt_id, ""),
                    concert_slug=slug,
                    concert_title=str(info.get("title") or ""),
                    date=str(info.get("date") or ""),
                    youtube_id=yt_id,
                    is_full_concert=is_full_concert,
                )
                records.append({
                    "key": f"{slug}/{nm}",
                    "concert_slug": slug,
                    "song_name": nm,
                    "status": status,
                    "bvid": bvid,
                    "is_full_concert": is_full_concert,
                    **fields,
                })

    payload = {
        "updated_at": datetime.now(SHANGHAI).isoformat(timespec="seconds"),
        "count": len(records),
        "records": records,
    }
    if save_path is not None:
        _write_json_atomic(save_path, payload)
    return payload


def load_or_refresh_index(
    *,
    concerts_dir: Path = CONCERTS,
    index_path: Path | None = DEDUP_INDEX_PATH,
    max_age_seconds: float = 300.0,
) -> dict:
    """Return cached `work/dedup_index.json` if fresh, otherwise rebuild and persist it."""
    if index_path is not None and concerts_dir == CONCERTS and index_path.is_file():
        try:
            age = datetime.now(SHANGHAI).timestamp() - index_path.stat().st_mtime
            if 0 <= age <= max_age_seconds:
                cached = _read_json(index_path, None)
                if isinstance(cached, dict) and isinstance(cached.get("records"), list):
                    return cached
        except OSError:
            pass
    save_target = index_path if concerts_dir == CONCERTS else None
    return build_dedup_index(concerts_dir=concerts_dir, save_path=save_target)


def check_duplicate(candidate: dict, index: dict, *, self_key: str | None = None) -> dict | None:
    """Return a match dict `{reason, matched_key, matched_bvid, matched_status}` if duplicate, else None."""
    c_yt = str(candidate.get("youtube_id") or "").strip()
    c_artists = set(candidate.get("artist_keys") or [])
    c_songs = set(candidate.get("song_keys") or [])
    c_kind = str(candidate.get("media_kind") or "mv")
    c_events = set(candidate.get("event_tokens") or [])
    c_years = set(candidate.get("years") or [])

    for rec in index.get("records") or []:
        r_key = rec.get("key") or ""
        if self_key and r_key == self_key:
            continue

        # Rule A: Exact YouTube ID match against any published/delivered work
        r_yt = str(rec.get("youtube_id") or "").strip()
        if c_yt and r_yt and c_yt == r_yt and rec.get("status") in ("published", "delivered_4k"):
            return {
                "reason": "same_youtube_id",
                "matched_key": r_key,
                "matched_bvid": rec.get("bvid") or "",
                "matched_status": rec.get("status") or "",
                "matched_title": rec.get("song_raw") or "",
            }

        if not (c_artists & set(rec.get("artist_keys") or [])):
            continue
        if not (c_songs & set(rec.get("song_keys") or [])):
            continue

        r_kind = str(rec.get("media_kind") or "mv")
        r_events = set(rec.get("event_tokens") or [])
        r_years = set(rec.get("years") or [])

        # Rule B: Live performance overlapping a covered full concert or same live event/year
        if c_kind == "live" and r_kind == "live":
            same_year = bool(c_years and r_years and (c_years & r_years))
            same_event = bool(c_events and r_events and (c_events & r_events))
            conflicting_events = bool(c_events and r_events and not same_event)
            if conflicting_events:
                continue
            if rec.get("is_full_concert") and (same_year or same_event):
                return {
                    "reason": "covered_by_concert",
                    "matched_key": r_key,
                    "matched_bvid": rec.get("bvid") or "",
                    "matched_status": rec.get("status") or "",
                    "matched_title": rec.get("raw_title") or rec.get("song_raw") or "",
                }
            if same_event and (same_year or not c_years or not r_years):
                return {
                    "reason": "same_live_event",
                    "matched_key": r_key,
                    "matched_bvid": rec.get("bvid") or "",
                    "matched_status": rec.get("status") or "",
                    "matched_title": rec.get("raw_title") or rec.get("song_raw") or "",
                }

        # Rule C: Duplicate studio MV of the exact same song (same artist, same song, same feat/solo)
        if (
            c_kind == "mv"
            and r_kind == "mv"
            and rec.get("status") in ("published", "delivered_4k")
            and str(candidate.get("feat_key") or "") == str(rec.get("feat_key") or "")
        ):
            return {
                "reason": "duplicate_mv",
                "matched_key": r_key,
                "matched_bvid": rec.get("bvid") or "",
                "matched_status": rec.get("status") or "",
                "matched_title": rec.get("raw_title") or rec.get("song_raw") or "",
            }

    return None


def check_song_pre_production(
    concert,
    item: dict,
    *,
    index: dict | None = None,
    concerts_dir: Path = CONCERTS,
) -> dict | None:
    """Pre-production gate called before subtitles/preview for any single-bucket song."""
    slug = concert.slug
    nm = str(item.get("name") or "")
    sdir = concert.song_dir(item)
    sj = _read_json(sdir / "song.json", {}) if (sdir / "song.json").is_file() else {}
    if isinstance(sj, dict) and sj.get("allow_duplicate"):
        return None
    info = _read_json(concert.info, {}) if concert.info.is_file() else {}
    is_single_bucket = (
        slug in ("singles", "selection_singles")
        or slug.startswith("disc_")
        or info.get("input_kind") == "single"
    )
    if not is_single_bucket:
        return None
    if index is None:
        index = build_dedup_index(concerts_dir=concerts_dir, save_path=DEDUP_INDEX_PATH if concerts_dir == CONCERTS else None)
    yt_ids = _record_youtube_ids(item) or _record_youtube_ids(sj)
    if not yt_ids and nm.startswith("youtube_") and len(nm) == len("youtube_") + 11:
        yt_ids = [nm[len("youtube_"):]]
    yt_id = yt_ids[0] if yt_ids else ""
    raw_titles = _load_raw_titles_by_vid(ROOT) if concerts_dir == CONCERTS else {}
    artist = item.get("artist") or info.get("artist") or ""
    title = item.get("title") or (sj.get("title") if isinstance(sj, dict) else "") or nm
    date = str(item.get("published_date") or item.get("upload_date") or info.get("date") or "")
    cand = extract_dedup_fields(
        artist=str(artist),
        title=str(title),
        raw_title=raw_titles.get(yt_id, ""),
        concert_slug=slug,
        concert_title=str(info.get("title") or ""),
        date=date,
        youtube_id=yt_id,
        is_full_concert=False,
    )
    return check_duplicate(cand, index, self_key=f"{slug}/{nm}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build/query pre-production dedup index.")
    ap.add_argument("--rebuild", action="store_true", help="Rebuild work/dedup_index.json from concerts/.")
    ap.add_argument("--audit-queue", action="store_true", help="Audit priority_concerts.json singles for duplicates.")
    args = ap.parse_args()
    idx = build_dedup_index()
    print(f"dedup_index built: {idx['count']} records -> {DEDUP_INDEX_PATH}")
    if args.audit_queue:
        from workflow.live.paths import Concert
        pc = _read_json(ROOT / "work/continuous_pipeline/priority_concerts.json", []) or []
        hits = 0
        for spec in pc:
            if not isinstance(spec, dict) or spec.get("slug") != "selection_singles":
                continue
            c = Concert("selection_singles")
            by_nm = {it["name"]: it for it in c.song_items()}
            for nm in spec.get("songs") or []:
                it = by_nm.get(nm)
                if not it:
                    continue
                if (c.song_dir(it) / "post/publish.json").is_file():
                    continue
                hit = check_song_pre_production(c, it, index=idx)
                if hit:
                    hits += 1
                    print(f"  DUP: {nm} ({it.get('artist')} - {it.get('title')}) -> {hit['reason']} ({hit['matched_key']} {hit['matched_bvid']})")
        print(f"queue audit complete: {hits} duplicates found")


if __name__ == "__main__":
    main()
