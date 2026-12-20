# -*- coding: utf-8 -*-
"""Shared offline timeline anchor between split-song editions and the full-concert edition.

Every finalized song subtitle/speech unit is persisted in `posts/<slug>/<song>/subs/timeline_anchor.json`
with dual coordinates:
  - `local_start_ms / local_end_ms`: clock relative to the song's own slice origin (matches `lyrics_poetic.ass`)
  - `abs_start_ms / abs_end_ms`: absolute concert clock (`round(slice[0] * 1000) + local_ms`)

Because both editions read and write this shared anchor (and `concerts/<slug>/gap_speech.json` for
non-song intervals), neither edition ever repeats ASR or translation work done by the other.
"""

import hashlib
from pathlib import Path

from workflow.live.paths import Concert, read_json, write_json

SCHEMA_VERSION = 1


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _resolve_song_slice(concert: Concert, item: dict) -> tuple[str | None, list[float] | None]:
    d = concert.song_dir(item)
    audio_src = read_json(d / "audio_source.json", {}) or {}
    song_meta = read_json(d / "song.json", {}) or {}
    cinfo = read_json(concert.info, {}) or {}

    src = audio_src.get("source") or song_meta.get("source_file") or cinfo.get("source_file")
    sl = audio_src.get("slice") or song_meta.get("slice")
    if not sl:
        segs = read_json(concert.segments, {}) or {}
        row = next((r for r in segs.get("items", []) if r.get("name") == item["name"]), None)
        if row and row.get("start") is not None and row.get("end") is not None:
            sl = [float(row["start"]), float(row["end"])]
    if sl and len(sl) == 2:
        sl = [round(float(sl[0]), 3), round(float(sl[1]), 3)]
    else:
        sl = None
    return src, sl


def _result_fingerprint(song_dir: Path, slice_s: list[float] | None) -> str:
    res_p = song_dir / "subs/translation/result.json"
    prof_p = song_dir / "subs/profile.json"
    h = hashlib.sha256()
    if res_p.is_file():
        h.update(res_p.read_bytes())
    if prof_p.is_file():
        h.update(prof_p.read_bytes())
    h.update(repr(slice_s).encode("utf-8"))
    return h.hexdigest()


def export_song_anchor(concert: Concert, item: dict) -> dict | None:
    """Export `subs/timeline_anchor.json` for one song from its finalized `result.json` + slice.

    Returns the written anchor dict, or None if the song has no finalized subtitles yet.
    """
    d = concert.song_dir(item)
    res_p = d / "subs/translation/result.json"
    if not res_p.is_file():
        return None
    res = read_json(res_p, {}) or {}
    raw_units = res.get("units") or []
    if not raw_units:
        return None

    src, slice_s = _resolve_song_slice(concert, item)
    if not slice_s:
        return None

    origin_ms = int(round(slice_s[0] * 1000))
    prof = read_json(d / "subs/profile.json", {}) or {}
    lead_ms = int(prof.get("subtitle_lead_ms") if prof.get("subtitle_lead_ms") is not None else 800)

    src_mtime_ns = None
    if src and Path(src).is_file():
        try:
            src_mtime_ns = Path(src).resolve().stat().st_mtime_ns
        except OSError:
            src_mtime_ns = None

    final_notes = res.get("final_notes") if isinstance(res.get("final_notes"), dict) else (res.get("notes") or {})
    units = []
    lyric_abs = []
    speech_abs = []

    for i, u in enumerate(raw_units):
        if u.get("dropped"):
            continue
        loc_s = int(round(float(u.get("start") or 0)))
        loc_e = int(round(float(u.get("end") or loc_s)))
        if loc_e <= loc_s:
            continue
        abs_s = origin_ms + loc_s
        abs_e = origin_ms + loc_e
        kind = str(u.get("type") or "歌词")
        zh_poetic = u.get("v3_final") if isinstance(u.get("v3_final"), str) and u.get("v3_final").strip() else None
        zh_literal = u.get("v2_final") if isinstance(u.get("v2_final"), str) else (u.get("v1") or "")
        zh = zh_poetic if zh_poetic is not None else zh_literal
        uidx = int(u.get("i", i))
        note_text = final_notes.get(str(uidx)) if isinstance(final_notes, dict) else None
        entry = {
            "unit_id": f"{item['name']}#{uidx}",
            "unit_idx": uidx,
            "type": kind,
            "local_start_ms": loc_s,
            "local_end_ms": loc_e,
            "abs_start_ms": abs_s,
            "abs_end_ms": abs_e,
            "orig": str(u.get("orig") or ""),
            "zh": str(zh or ""),
            "zh_literal": str(zh_literal or ""),
            "locked": bool(u.get("locked")),
        }
        if note_text:
            entry["note"] = str(note_text)
        units.append(entry)
        if kind == "讲话":
            speech_abs.append((abs_s, abs_e))
        else:
            lyric_abs.append((abs_s, abs_e))

    units.sort(key=lambda x: (x["abs_start_ms"], x["abs_end_ms"]))
    anchor = {
        "schema_version": SCHEMA_VERSION,
        "concert": concert.slug,
        "song": item["name"],
        "idx": int(item.get("idx") or 0),
        "title": str(item.get("title") or res.get("title") or item["name"]),
        "title_zh": str(res.get("title_zh") or ""),
        "source_file": str(Path(src).resolve()) if (src and Path(src).exists()) else src,
        "source_mtime_ns": src_mtime_ns,
        "slice_s": slice_s,
        "origin_ms": origin_ms,
        "subtitle_lead_ms": lead_ms,
        "lyrics_span_abs_ms": [min(a for a, _ in lyric_abs), max(b for _, b in lyric_abs)] if lyric_abs else None,
        "speech_span_abs_ms": [min(a for a, _ in speech_abs), max(b for _, b in speech_abs)] if speech_abs else None,
        "result_sha256": _result_fingerprint(d, slice_s),
        "units": units,
    }
    out_path = d / "subs/timeline_anchor.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(out_path, anchor)
    return anchor


def load_song_anchor(concert: Concert, item: dict, *, auto_backfill: bool = True) -> dict | None:
    """Return an up-to-date offline timeline anchor for `item`, auto-refreshing if `result.json` changed."""
    d = concert.song_dir(item)
    anchor_p = d / "subs/timeline_anchor.json"
    _, slice_s = _resolve_song_slice(concert, item)
    if anchor_p.is_file():
        cached = read_json(anchor_p, {}) or {}
        if (
            cached.get("schema_version") == SCHEMA_VERSION
            and cached.get("slice_s") == slice_s
            and cached.get("result_sha256") == _result_fingerprint(d, slice_s)
        ):
            return cached
    if not auto_backfill:
        return None
    return export_song_anchor(concert, item)


def backfill_concert_anchors(concert: Concert) -> dict:
    """Ensure all finished songs in `concert` have fresh `subs/timeline_anchor.json`. Returns summary."""
    ready, missing = [], []
    for it in concert.song_items():
        anc = load_song_anchor(concert, it, auto_backfill=True)
        if anc and anc.get("units"):
            ready.append(it["name"])
        else:
            missing.append(it["name"])
    return {"concert": concert.slug, "ready": ready, "missing": missing}


def propagate_edit_to_song(
    concert: Concert,
    song_name: str,
    unit_idx: int,
    *,
    orig: str | None = None,
    zh: str | None = None,
    abs_start_ms: int | None = None,
    abs_end_ms: int | None = None,
    dropped: bool | None = None,
) -> dict:
    """Reverse-sync a manual subtitle edit from full-concert review back into the source split song.

    Locks the edited unit, updates `subs/translation/result.json`, rebuilds the split song's ASS files,
    and refreshes `subs/timeline_anchor.json`.
    """
    it = concert.item(song_name)
    d = concert.song_dir(it)
    res_p = d / "subs/translation/result.json"
    if not res_p.is_file():
        raise FileNotFoundError(f"单曲尚无字幕数据：{concert.slug}/{song_name}")
    res = read_json(res_p)
    _, slice_s = _resolve_song_slice(concert, it)
    origin_ms = int(round((slice_s[0] if slice_s else 0.0) * 1000))

    target = next((u for u in res.get("units", []) if int(u.get("i", -1)) == int(unit_idx)), None)
    if target is None:
        raise KeyError(f"单曲 {song_name} 中未找到 unit_idx={unit_idx}")

    if orig is not None:
        target["orig"] = orig
    if zh is not None:
        target["v2"] = zh
        target["v2_final"] = zh
        if "v3_final" in target or any("v3_final" in u for u in res.get("units", [])):
            target["v3"] = zh
            target["v3_final"] = zh
        target["locked"] = True
    if abs_start_ms is not None:
        target["start"] = max(0, int(abs_start_ms) - origin_ms)
    if abs_end_ms is not None:
        target["end"] = max(target["start"] + 100, int(abs_end_ms) - origin_ms)
    if dropped is not None:
        target["dropped"] = bool(dropped) or None

    write_json(res_p, res)
    from workflow.song.song_translation_workflow import build_outputs
    build_outputs(d, d / "subs", interjections_only=True)
    anchor = export_song_anchor(concert, it)
    return {"song": song_name, "unit_idx": unit_idx, "anchor_units": len((anchor or {}).get("units", []))}
