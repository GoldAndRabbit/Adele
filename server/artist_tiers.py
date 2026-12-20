"""Artist canonicalization, global fame scoring, and 3-star/2-star/1-star tiering for the 3-tier UI."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIERS_PATH = Path(__file__).with_name("artist_tiers.json")
SOCIAL_PATH = ROOT / "web" / "selection-social.json"

VARIOUS_ARTISTS_ID = "various_artists"
VARIOUS_ARTISTS_LABEL = "群星 / 颁奖礼"
VARIOUS_RAW = {"various artists", "various", "群星", "群星 / 颁奖礼", "历届超级碗中场秀"}

# Multi-word fixed bands/groups that must never be split by `&` or `and`
FIXED_GROUPS = {
    "mumford & sons",
    "florence + the machine",
    "simon & garfunkel",
    "hall & oates",
    "earth, wind & fire",
    "crosby, stills & nash",
    "hiromi go×atarashii gakko!",
}


@lru_cache(maxsize=4)
def _load_json_cached(path_str: str, mtime_ns: int) -> dict:
    try:
        return json.loads(Path(path_str).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _tiers_cfg() -> dict:
    mtime = TIERS_PATH.stat().st_mtime_ns if TIERS_PATH.is_file() else 0
    return _load_json_cached(str(TIERS_PATH), mtime)


def _social_cfg() -> dict:
    mtime = SOCIAL_PATH.stat().st_mtime_ns if SOCIAL_PATH.is_file() else 0
    return (_load_json_cached(str(SOCIAL_PATH), mtime) or {}).get("artists") or {}


def canonical_artist(raw: str | None) -> str:
    """Normalize collaboration/alias artist strings onto a single lead artist name."""
    text = (raw or "").strip()
    if not text:
        return "未知歌手"
    if text.casefold() in VARIOUS_RAW:
        return VARIOUS_ARTISTS_LABEL

    cfg = _tiers_cfg()
    aliases = cfg.get("aliases") or {}
    # Case-insensitive exact alias match first
    lower_aliases = {k.casefold(): v for k, v in aliases.items()}
    if text.casefold() in lower_aliases:
        return lower_aliases[text.casefold()]

    # Split collaboration strings (`feat.`, `ft.`, `with`, `&`, `,`) unless it is a fixed band
    if text.casefold() not in FIXED_GROUPS:
        lead = re.split(r"\s+(?:feat\.?|ft\.?|featuring|with)\s+|\s*[&+,，]\s*", text, maxsplit=1, flags=re.I)[0].strip()
        if lead:
            if lead.casefold() in lower_aliases:
                return lower_aliases[lead.casefold()]
            text = lead

    # Match canonical casing in `artists` table if present
    known = cfg.get("artists") or {}
    lower_known = {k.casefold(): k for k in known}
    return lower_known.get(text.casefold(), text)


def is_various_artist(name: str | None) -> bool:
    return (name or "").strip().casefold() in VARIOUS_RAW or canonical_artist(name) == VARIOUS_ARTISTS_LABEL


def artist_profile(name: str) -> dict:
    """Return star tier (3/2/1, or 0 for Various Artists), fame_score, nickname, and social stats."""
    canon = canonical_artist(name)
    if is_various_artist(canon):
        return {
            "name": VARIOUS_ARTISTS_LABEL,
            "nickname": "",
            "star": 0,
            "fame_score": -1.0,
            "yt_subs_m": 0.0,
            "ig_m": 0.0,
            "yt_views_b": 0.0,
            "is_various": True,
        }

    cfg = _tiers_cfg()
    meta = dict((cfg.get("artists") or {}).get(canon) or {})
    social = _social_cfg()
    skey = (cfg.get("social_key_map") or {}).get(canon)
    if not skey:
        compact = re.sub(r"[^a-z0-9]+", "", canon.casefold())
        for k in social:
            if re.sub(r"[^a-z0-9]+", "", k.casefold()) == compact:
                skey = k
                break
    srow = social.get(skey) if skey else None
    if isinstance(srow, dict):
        yt_live = ((srow.get("youtube") or {}).get("count") or 0) / 1e6
        ig_live = ((srow.get("instagram") or {}).get("count") or 0) / 1e6
        if yt_live > 0:
            meta["yt_subs_m"] = max(float(meta.get("yt_subs_m") or 0.0), round(yt_live, 2))
        if ig_live > 0:
            meta["ig_m"] = max(float(meta.get("ig_m") or 0.0), round(ig_live, 2))

    yt_subs_m = float(meta.get("yt_subs_m") or 0.0)
    ig_m = float(meta.get("ig_m") or 0.0)
    yt_views_b = float(meta.get("yt_views_b") or 0.0)
    fame_score = round(yt_subs_m * 1.5 + ig_m * 0.5 + yt_views_b * 2.0, 2)

    override = meta.get("star_override")
    if override in (1, 2, 3):
        star = int(override)
    elif ig_m >= 50.0 or yt_subs_m >= 28.0 or yt_views_b >= 15.0 or fame_score >= 55.0:
        star = 3
    elif ig_m >= 5.0 or yt_subs_m >= 3.0 or yt_views_b >= 2.0 or fame_score >= 10.0:
        star = 2
    else:
        star = 1

    return {
        "name": canon,
        "nickname": str(meta.get("nickname") or ""),
        "star": star,
        "fame_score": fame_score,
        "yt_subs_m": round(yt_subs_m, 2),
        "ig_m": round(ig_m, 2),
        "yt_views_b": round(yt_views_b, 2),
        "is_various": False,
    }


def concert_tier2_title(info: dict, slug: str) -> str:
    """Format a full concert's Tier-2 label strictly as `{yyyy}-{演唱会名称}` (without repeating artist/year)."""
    title = str(info.get("title") or info.get("title_zh") or slug).strip()
    date = str(info.get("date") or "").strip()
    year = date[:4] if re.match(r"^\d{4}(?:-|$)", date) else ""
    if not year:
        m_y = re.search(r"(19\d{2}|20\d{2})", title) or re.search(r"(19\d{2}|20\d{2})", slug)
        year = m_y.group(1) if m_y else ""

    if slug.startswith("grammys_"):
        edition = re.search(r"第\s*(\d+)\s*届", title)
        if edition and year:
            return f"{year}-格莱美第{edition.group(1)}届"
        return f"{year}-{title}" if year and not title.startswith(year) else title

    event = title
    if year:
        event = re.sub(rf"^{year}年?\s*[-–—·:\s]*", "", event).strip()
        event = re.sub(rf"[\s·\-–—]*{year}年?$", "", event).strip()

    # Strip redundant artist / artist_zh / nickname prefixes already shown in Tier 1
    prefixes = [
        (info.get("artist") or "").strip(),
        (info.get("artist_zh") or "").strip(),
        artist_profile(info.get("artist") or "").get("nickname") or "",
    ]
    for p in prefixes:
        if not p:
            continue
        event = re.sub(rf"^{re.escape(p)}\s*[-–—·:\s]+", "", event, flags=re.I).strip()

    if not event:
        event = title
    return f"{year}-{event}" if year else event
