"""Backend helpers and live status aggregation for the Series / Compilations UI tab."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "posts" / "series" / "registry.json"
MEDIA_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4a", ".mp3", ".jpg", ".jpeg", ".png", ".webp"}


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _external_root() -> Path | None:
    cfg = _read_json(ROOT / "external_storage.json", {})
    raw = cfg.get("root") if isinstance(cfg, dict) else None
    if not raw:
        return None
    p = Path(raw)
    return p if p.exists() else None


def _extract_yt_id(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if host in ("youtu.be", "www.youtu.be"):
        vid = parsed.path.strip("/").split("/")[0]
    elif "youtube.com" in host:
        parts = [p for p in parsed.path.split("/") if p]
        if parts[:1] == ["watch"]:
            vid = (parse_qs(parsed.query).get("v") or [None])[0]
        elif len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
            vid = parts[1]
        else:
            vid = None
    else:
        vid = None
    return vid if vid and re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None


def _load_registry() -> list[dict[str, Any]]:
    data = _read_json(REGISTRY_PATH, {})
    items = data.get("series") if isinstance(data, dict) else []
    return [x for x in (items or []) if isinstance(x, dict) and x.get("id")]


def _find_series_cfg(series_id: str) -> dict[str, Any]:
    for item in _load_registry():
        if item.get("id") == series_id:
            return item
    raise HTTPException(404, f"Series not found: {series_id}")


def _collect_download_index(folder_names: list[str]) -> dict[str, dict[str, Any]]:
    """Index downloaded YouTube items across external concert-downloads folders."""
    ext = _external_root()
    if not ext:
        return {}
    index: dict[str, dict[str, Any]] = {}
    base = ext / "concert-downloads"
    for name in folder_names:
        qpath = base / name / "_queue" / "queue.json"
        q = _read_json(qpath, {})
        for row in q.get("items", []) if isinstance(q, dict) else []:
            vid = row.get("video_id")
            if not vid:
                continue
            prev = index.get(vid)
            # Prefer completed entries over pending ones.
            if prev and prev.get("status") == "completed" and row.get("status") != "completed":
                continue
            media = row.get("media") or {}
            streams = media.get("streams") or []
            vstream = next((s for s in streams if s.get("codec_type") == "video"), {})
            dur = float((media.get("format") or {}).get("duration") or 0)
            size = int((media.get("format") or {}).get("size") or 0)
            index[vid] = {
                "video_id": vid,
                "status": row.get("status", "pending"),
                "path": row.get("path"),
                "title": row.get("title"),
                "width": vstream.get("width"),
                "height": vstream.get("height"),
                "fps": vstream.get("r_frame_rate"),
                "duration": dur,
                "size_mb": round(size / (1024 * 1024), 1) if size else None,
            }
    return index


def _resolve_workflow_song(track: dict[str, Any]) -> tuple[str | None, str | None, Path | None]:
    concert_slug = track.get("workflow_concert")
    song_name = track.get("workflow_song")
    if not concert_slug:
        return None, None, None
    cdir = ROOT / "concerts" / concert_slug
    if not cdir.exists():
        return concert_slug, song_name, None
    songs_dir = cdir / "songs"
    if song_name:
        sdir = songs_dir / song_name
        return concert_slug, song_name, (sdir if sdir.exists() else None)
    if songs_dir.exists():
        dirs = sorted(p for p in songs_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
        if dirs:
            return concert_slug, dirs[0].name, dirs[0]
    return concert_slug, None, None


def _fmt_fps(rate: str | float | int | None) -> str | None:
    if rate is None:
        return None
    if isinstance(rate, (int, float)):
        return f"{round(float(rate))}fps"
    s = str(rate)
    if "/" in s:
        try:
            a, b = s.split("/", 1)
            val = float(a) / float(b)
            return f"{round(val)}fps"
        except Exception:
            return s
    return s


def _enrich_track(
    series_id: str,
    track: dict[str, Any],
    dl_index: dict[str, dict[str, Any]],
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    concert_slug, song_name, sdir = _resolve_workflow_song(track)
    preview_url = None
    ass_url = None
    final_url = None
    cover_url = None
    has_preview = False
    has_ass = False
    has_4k = False
    duration = None
    fps_label = None
    resolution_label = None

    if sdir is not None and concert_slug and song_name:
        preview_file = sdir / "preview.mp4"
        if preview_file.exists():
            has_preview = True
            preview_url = f"/media/{concert_slug}/songs/{song_name}/preview.mp4?v={preview_file.stat().st_mtime_ns}"
        for ass_name in ("lyrics_poetic.ass", "lyrics.ass", "lyrics_literal.ass"):
            ass_file = sdir / "subs" / ass_name
            if ass_file.exists():
                has_ass = True
                ass_url = f"/media/{concert_slug}/songs/{song_name}/subs/{ass_name}?v={ass_file.stat().st_mtime_ns}"
                break
        final_file = sdir / "products" / "bilibili-4k60.mp4"
        if final_file.exists():
            has_4k = True
            final_url = f"/media/{concert_slug}/songs/{song_name}/products/bilibili-4k60.mp4?v={final_file.stat().st_mtime_ns}"
        sj = _read_json(sdir / "song.json", {})
        if isinstance(sj, dict):
            sl = sj.get("slice") or sj.get("preview")
            if isinstance(sl, list) and len(sl) == 2 and sl[1] is not None and sl[0] is not None:
                duration = round(float(sl[1]) - float(sl[0]), 1)
            if sj.get("fps"):
                fps_label = _fmt_fps(sj.get("fps"))
        # Optional existing cover preview
        covers_dir = sdir / "covers"
        if covers_dir.exists():
            for cand in sorted(covers_dir.glob("*16x9*.jpg")):
                cover_url = f"/media/{concert_slug}/songs/{song_name}/covers/{cand.name}?v={cand.stat().st_mtime_ns}&thumb=1"
                break

    # Check raw/muxed download status
    raw_file = None
    muxed_path = Path(track["muxed_file"]) if track.get("muxed_file") else None
    if muxed_path and muxed_path.is_file():
        raw_file = muxed_path

    url_ids = []
    for u in list(track.get("video_urls") or []) + ([track.get("audio_url")] if track.get("audio_url") else []):
        vid = _extract_yt_id(u)
        if vid and vid not in url_ids:
            url_ids.append(vid)

    dl_statuses = []
    for vid in url_ids:
        entry = dl_index.get(vid)
        if entry:
            dl_statuses.append(entry)
            if raw_file is None and entry.get("status") == "completed" and entry.get("path"):
                p = Path(entry["path"])
                if p.is_file():
                    raw_file = p
            if resolution_label is None and entry.get("width") and entry.get("height"):
                resolution_label = f"{entry['width']}×{entry['height']}"
            if fps_label is None and entry.get("fps"):
                fps_label = _fmt_fps(entry["fps"])
            if duration is None and entry.get("duration"):
                trim_s = float(track.get("suggested_trim_start") or 0)
                duration = round(max(0.0, float(entry["duration"]) - trim_s), 1)

    # Curated candidates download count (e.g. AC Milan 7-clip queue)
    curated_total = 0
    curated_done = 0
    curated = track.get("curated_hd_video_candidates") or {}
    if isinstance(curated, dict):
        for bucket in curated.values():
            if not isinstance(bucket, list):
                continue
            for item in bucket:
                vid = item.get("id") if isinstance(item, dict) else None
                if not vid:
                    continue
                curated_total += 1
                if (dl_index.get(vid) or {}).get("status") == "completed":
                    curated_done += 1

    # Compute overall unified status
    if has_4k:
        state_code, state_label = "ready_4k", "4K 成片就绪"
    elif has_preview and has_ass:
        state_code, state_label = "preview_ready", "精校预览就绪"
    elif has_preview:
        state_code, state_label = "preview_ready", "预览就绪"
    elif concert_slug:
        state_code, state_label = "workflow_running", "精校队列中"
    elif any(d.get("status") == "downloading" for d in dl_statuses) or (curated_total and 0 < curated_done < curated_total):
        state_code, state_label = "downloading", f"素材下载中 ({curated_done}/{curated_total})" if curated_total else "素材下载中"
    elif raw_file is not None:
        state_code, state_label = "raw_downloaded", "原片已就绪"
    else:
        state_code, state_label = "pending", "待补高清素材"

    raw_url = f"/api/series/{series_id}/raw/{track['id']}" if raw_file is not None else None
    workflow_link = f"?flow=workflow#/{concert_slug}/{song_name}" if (concert_slug and song_name) else (
        f"?flow=workflow#/{concert_slug}" if concert_slug else None
    )

    clips_slug = None
    clip_count = 0
    clip_duration = 0.0
    if cfg is not None:
        clips_map = cfg.get("track_clips_map") or {}
        clips_slug = track.get("clips_slug") or clips_map.get(track["id"])
        if clips_slug:
            clip_count, clip_duration = _count_club_clips(cfg, clips_slug)
            cr = _resolve_clips_root(cfg)
            if cr is not None:
                local_ass = cr / clips_slug / "lyrics_poetic.ass"
                if local_ass.is_file():
                    has_ass = True
                    ass_url = f"/api/series/{series_id}/clips/{clips_slug}/lyrics_poetic.ass?v={local_ass.stat().st_mtime_ns}"

    return {
        "id": track["id"],
        "club": track.get("club") or track["id"],
        "club_en": track.get("club_en") or "",
        "song_title": track.get("song_title") or "",
        "mode": track.get("mode") or "single_source",
        "notes": track.get("notes") or "",
        "state_code": state_code,
        "state_label": state_label,
        "has_preview": has_preview,
        "has_ass": has_ass,
        "has_4k": has_4k,
        "preview_url": preview_url,
        "ass_url": ass_url,
        "final_url": final_url,
        "raw_url": raw_url,
        "cover_url": cover_url,
        "workflow_concert": concert_slug,
        "workflow_song": song_name,
        "workflow_link": workflow_link,
        "duration": duration,
        "resolution": resolution_label,
        "fps": fps_label,
        "suggested_trim_start": track.get("suggested_trim_start"),
        "video_urls": track.get("video_urls") or [],
        "audio_url": track.get("audio_url"),
        "alternate_urls": track.get("alternate_urls") or [],
        "curated_progress": {"done": curated_done, "total": curated_total} if curated_total else None,
        "raw_file_path": str(raw_file) if raw_file else None,
        "clips_slug": clips_slug,
        "clip_count": clip_count,
        "clip_duration": round(clip_duration, 1),
        "sequence_role": track.get("sequence_role") or "",
        "in_major_edition": bool(track.get("in_major_edition", True)),
        "skip_remix": bool(track.get("skip_remix", False)),
        "passthrough_preview_url": _resolve_passthrough_preview_url(cfg, series_id, clips_slug) if (cfg and clips_slug and track.get("skip_remix")) else None,
    }


def _enrich_edition(series_id: str, data_dir: Path, ed: dict[str, Any], saved_map: dict[str, Any]) -> dict[str, Any]:
    ed_id = ed["id"]
    posting = dict(ed.get("default_posting") or {})
    if isinstance(saved_map.get(ed_id), dict):
        posting.update(saved_map[ed_id])

    def media_info(key: str) -> tuple[str | None, dict[str, Any] | None]:
        fname = ed.get(key)
        if not fname:
            return None, None
        for candidate in (data_dir / fname, data_dir / "editions" / fname):
            if candidate.is_file():
                rel = candidate.relative_to(data_dir).as_posix()
                st = candidate.stat()
                return (
                    f"/api/series/{series_id}/media/{rel}?v={st.st_mtime_ns}",
                    {"path": str(candidate), "size_mb": round(st.st_size / (1024 * 1024), 1), "mtime": st.st_mtime},
                )
        return None, None

    preview_url, preview_meta = media_info("preview_file")
    final_url, final_meta = media_info("final_file")
    cover_16x9_url, _ = media_info("cover_16x9")
    cover_4x3_url, _ = media_info("cover_4x3")
    receipt = _read_json(data_dir / f"receipt_{ed_id}.json", None)

    chapters_path = data_dir / f"chapters_{ed_id}.json"
    chapters = _read_json(chapters_path, [])
    if not isinstance(chapters, list):
        chapters = []

    if final_url:
        status, status_label = "ready_4k", "4K 成片就绪"
    elif preview_url:
        status, status_label = "preview_ready", "预览版就绪"
    else:
        status, status_label = "pending", "待单曲齐备后合成"

    return {
        "id": ed_id,
        "name": ed.get("name") or ed_id,
        "short_name": ed.get("short_name") or ed.get("name") or ed_id,
        "mode": ed.get("mode") or "standard_card",
        "target_duration": ed.get("target_duration") or "",
        "description_note": ed.get("description_note") or "",
        "status": status,
        "status_label": status_label,
        "preview_url": preview_url,
        "preview_meta": preview_meta,
        "final_url": final_url,
        "final_meta": final_meta,
        "receipt": receipt,
        "cover_16x9_url": cover_16x9_url,
        "cover_4x3_url": cover_4x3_url,
        "chapters": chapters,
        "posting": posting,
    }


def list_series() -> dict[str, Any]:
    out = []
    for cfg in _load_registry():
        sid = cfg["id"]
        src_path = ROOT / cfg["sources_file"]
        src_data = _read_json(src_path, {})
        raw_tracks = src_data.get("tracks") if isinstance(src_data, dict) else []
        dl_index = _collect_download_index(cfg.get("download_folders") or [])
        tracks = [_enrich_track(sid, t, dl_index, cfg) for t in raw_tracks if isinstance(t, dict)]
        ready = sum(1 for t in tracks if t["state_code"] in ("ready_4k", "preview_ready"))
        downloaded = sum(1 for t in tracks if t["raw_url"] or t["has_preview"])
        total_clips = sum(int(t.get("clip_count") or 0) for t in tracks)
        out.append({
            "id": sid,
            "title": cfg.get("title") or sid,
            "subtitle": cfg.get("subtitle") or "",
            "category": cfg.get("category") or "系列专题",
            "collection_name": cfg.get("collection_name") or "",
            "track_count": len(tracks),
            "ready_count": ready,
            "downloaded_count": downloaded,
            "total_clips": total_clips,
            "edition_count": len(cfg.get("editions") or []),
        })
    return {"series": out}


def get_series_detail(series_id: str) -> dict[str, Any]:
    cfg = _find_series_cfg(series_id)
    data_dir = ROOT / cfg["data_dir"]
    src_data = _read_json(ROOT / cfg["sources_file"], {})
    raw_tracks = src_data.get("tracks") if isinstance(src_data, dict) else []
    dl_index = _collect_download_index(cfg.get("download_folders") or [])
    tracks = [_enrich_track(series_id, t, dl_index, cfg) for t in raw_tracks if isinstance(t, dict)]
    saved_posting = _read_json(data_dir / "editions_posting.json", {})
    if not isinstance(saved_posting, dict):
        saved_posting = {}
    editions = [_enrich_edition(series_id, data_dir, ed, saved_posting) for ed in (cfg.get("editions") or [])]

    return {
        "id": series_id,
        "title": cfg.get("title") or series_id,
        "subtitle": cfg.get("subtitle") or "",
        "category": cfg.get("category") or "系列专题",
        "collection_name": cfg.get("collection_name") or "",
        "goal": src_data.get("goal") or "",
        "policy": src_data.get("policy") or {},
        "editions": editions,
        "tracks": tracks,
        "counts": {
            "total": len(tracks),
            "preview_ready": sum(1 for t in tracks if t["state_code"] in ("ready_4k", "preview_ready")),
            "workflow_running": sum(1 for t in tracks if t["state_code"] == "workflow_running"),
            "raw_ready": sum(1 for t in tracks if t["raw_url"] or t["has_preview"]),
            "total_clips": sum(int(t.get("clip_count") or 0) for t in tracks),
        },
    }


def save_edition_posting(series_id: str, edition_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    cfg = _find_series_cfg(series_id)
    valid_ids = {ed["id"] for ed in (cfg.get("editions") or [])}
    if edition_id not in valid_ids:
        raise HTTPException(404, f"Edition not found: {edition_id}")
    data_dir = ROOT / cfg["data_dir"]
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "editions_posting.json"
    saved = _read_json(path, {})
    if not isinstance(saved, dict):
        saved = {}
    allowed = {"title", "collection", "tags", "description", "up_comment"}
    clean = {k: v for k, v in payload.items() if k in allowed}
    if "tags" in clean and isinstance(clean["tags"], str):
        clean["tags"] = [t.strip() for t in re.split(r"[,，\n]+", clean["tags"]) if t.strip()]
    saved[edition_id] = {**(saved.get(edition_id) or {}), **clean}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return {"ok": True, "edition_id": edition_id, "posting": saved[edition_id]}


def resolve_series_media_file(series_id: str, rel_path: str) -> Path:
    cfg = _find_series_cfg(series_id)
    data_dir = (ROOT / cfg["data_dir"]).resolve()
    parts = Path(rel_path).parts
    if ".." in parts:
        raise HTTPException(404)
    target = (data_dir / rel_path).resolve()
    if data_dir not in target.parents or target.suffix.lower() not in MEDIA_EXTS or not target.is_file():
        raise HTTPException(404)
    return target


def resolve_track_raw_file(series_id: str, track_id: str) -> Path:
    detail = get_series_detail(series_id)
    for t in detail["tracks"]:
        if t["id"] == track_id:
            raw_path = t.get("raw_file_path")
            if raw_path:
                p = Path(raw_path).resolve()
                if p.is_file() and p.suffix.lower() in MEDIA_EXTS:
                    return p
            break
    raise HTTPException(404, "Raw media not available yet")


def _resolve_clips_root(cfg: dict[str, Any]) -> Path | None:
    folder = cfg.get("clips_folder")
    if not folder:
        return None
    ext = _external_root()
    if not ext:
        return None
    p = (ext / "concert-downloads" / folder).resolve()
    return p if p.is_dir() else None


def _resolve_passthrough_preview_url(cfg: dict[str, Any], series_id: str, club_slug: str) -> str | None:
    root = _resolve_clips_root(cfg)
    if not root or "/" in club_slug or ".." in club_slug:
        return None
    for fname in ("original_preview.mp4",):
        fp = root / club_slug / fname
        if fp.is_file():
            return f"/api/series/{series_id}/clips/{club_slug}/{fname}?v={fp.stat().st_mtime_ns}"
    return None


def _count_club_clips(cfg: dict[str, Any], club_slug: str) -> tuple[int, float]:
    root = _resolve_clips_root(cfg)
    if not root or "/" in club_slug or ".." in club_slug:
        return 0, 0.0
    cdir = root / club_slug
    man = _read_json(cdir / "clips_manifest.json", None)
    if not isinstance(man, list):
        return 0, 0.0
    active = [x for x in man if isinstance(x, dict) and not x.get("excluded")]
    dur = sum(float(x.get("duration") or 0) for x in active)
    return len(active), dur


def get_series_clips(series_id: str) -> dict[str, Any]:
    cfg = _find_series_cfg(series_id)
    clips_root = _resolve_clips_root(cfg)
    if clips_root is None:
        return {"series_id": series_id, "clips_root": None, "total_clips": 0, "clubs": []}

    src_data = _read_json(ROOT / cfg["sources_file"], {})
    raw_tracks = src_data.get("tracks") if isinstance(src_data, dict) else []
    clips_map = cfg.get("track_clips_map") or {}
    track_by_slug: dict[str, dict[str, Any]] = {}
    ordered_slugs: list[str] = []
    for t in raw_tracks:
        if not isinstance(t, dict) or not t.get("id"):
            continue
        slug = t.get("clips_slug") or clips_map.get(t["id"])
        if slug and slug not in track_by_slug:
            track_by_slug[slug] = t
            ordered_slugs.append(slug)
    # Append any extra manifest directories on disk not yet in track_clips_map
    for d in sorted(clips_root.iterdir()):
        if d.is_dir() and (d / "clips_manifest.json").is_file() and d.name not in track_by_slug:
            ordered_slugs.append(d.name)

    clubs = []
    total_clips = 0
    total_excluded = 0
    for slug in ordered_slugs:
        cdir = clips_root / slug
        man = _read_json(cdir / "clips_manifest.json", None)
        if not isinstance(man, list):
            continue
        t = track_by_slug.get(slug) or {}
        items = []
        beats: dict[str, int] = {}
        club_dur = 0.0
        active_count = 0
        excluded_count = 0
        for row in man:
            if not isinstance(row, dict) or not row.get("file"):
                continue
            fn = str(row["file"])
            fp = cdir / fn
            exists = fp.is_file()
            st = fp.stat() if exists else None
            sz_mb = round(st.st_size / (1024 * 1024), 2) if st else None
            ver = f"?v={st.st_mtime_ns}" if st else ""
            beat = str(row.get("beat") or "other")
            excluded = bool(row.get("excluded"))
            dur = float(row.get("duration") or 0)
            if excluded:
                excluded_count += 1
            else:
                active_count += 1
                beats[beat] = beats.get(beat, 0) + 1
                club_dur += dur
            vid = row.get("source_vid")
            start = row.get("start")
            source_url = (
                f"https://www.youtube.com/watch?v={vid}&t={int(float(start or 0))}s"
                if isinstance(vid, str) and re.fullmatch(r"[A-Za-z0-9_-]{11}", vid)
                else None
            )
            items.append({
                "file": fn,
                "beat": beat,
                "source_vid": vid,
                "start": start,
                "duration": dur,
                "desc": row.get("desc") or fn,
                "minute": row.get("minute") or "",
                "vf": row.get("vf"),
                "excluded": excluded,
                "exclude_reason": row.get("exclude_reason") or "",
                "exists": exists,
                "size_mb": sz_mb,
                "url": f"/api/series/{series_id}/clips/{slug}/{fn}{ver}",
                "source_url": source_url,
            })
        total_clips += active_count
        total_excluded += excluded_count
        clubs.append({
            "slug": slug,
            "track_id": t.get("id"),
            "club": t.get("club") or slug,
            "club_en": t.get("club_en") or "",
            "song_title": t.get("song_title") or "",
            "sequence_role": t.get("sequence_role") or "",
            "in_major_edition": bool(t.get("in_major_edition", True)),
            "count": active_count,
            "excluded_count": excluded_count,
            "raw_total": len(items),
            "duration": round(club_dur, 1),
            "beats": beats,
            "dir": str(cdir),
            "clips": items,
        })

    return {
        "series_id": series_id,
        "clips_root": str(clips_root),
        "total_clips": total_clips,
        "total_excluded": total_excluded,
        "clubs": clubs,
    }


def resolve_series_clip_file(series_id: str, club: str, filename: str) -> Path:
    cfg = _find_series_cfg(series_id)
    clips_root = _resolve_clips_root(cfg)
    if clips_root is None:
        raise HTTPException(404, "Clips folder not configured")
    if (
        not club
        or not filename
        or "/" in club
        or "\\" in club
        or "/" in filename
        or "\\" in filename
        or club in (".", "..")
        or filename in (".", "..")
    ):
        raise HTTPException(404)
    target = (clips_root / club / filename).resolve()
    if clips_root not in target.parents or target.suffix.lower() not in (MEDIA_EXTS | {".ass", ".srt", ".vtt"}) or not target.is_file():
        raise HTTPException(404, "Clip not found")
    return target


VALID_CLIP_BEATS = {"goal_closeup", "goal_team", "goal", "celebration", "manager", "tifo", "fans", "walkout", "trophy", "landmark", "tears"}


def update_series_clip(series_id: str, club: str, filename: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Soft-exclude/restore a clip or update its beat/shot-type label inside clips_manifest.json."""
    cfg = _find_series_cfg(series_id)
    clips_root = _resolve_clips_root(cfg)
    if clips_root is None or not club or "/" in club or "\\" in club or club in (".", ".."):
        raise HTTPException(404, "Clip club not found")
    cdir = (clips_root / club).resolve()
    if clips_root not in cdir.parents:
        raise HTTPException(404)
    man_path = cdir / "clips_manifest.json"
    man = _read_json(man_path, None)
    if not isinstance(man, list):
        raise HTTPException(404, "Manifest not found")
    updated = None
    for row in man:
        if isinstance(row, dict) and row.get("file") == filename:
            if "excluded" in payload:
                ex = bool(payload["excluded"])
                if ex:
                    row["excluded"] = True
                    reason = str(payload.get("exclude_reason") or "").strip()
                    if reason:
                        row["exclude_reason"] = reason
                else:
                    row.pop("excluded", None)
                    row.pop("exclude_reason", None)
            if "beat" in payload:
                b = str(payload["beat"] or "").strip()
                if b not in VALID_CLIP_BEATS:
                    raise HTTPException(400, f"Invalid beat: {b}")
                row["beat"] = b
            if "desc" in payload:
                d = str(payload["desc"] or "").strip()
                if d:
                    row["desc"] = d
            updated = row
            break
    if updated is None:
        raise HTTPException(404, f"Clip not in manifest: {filename}")
    tmp = man_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(man, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(man_path)
    return {"ok": True, "clip": updated}


def _resolve_club_dir(series_id: str, club: str) -> tuple[dict[str, Any], Path]:
    cfg = _find_series_cfg(series_id)
    clips_root = _resolve_clips_root(cfg)
    if clips_root is None or not club or "/" in club or "\\" in club or club in (".", ".."):
        raise HTTPException(404, "Clip club not found")
    cdir = (clips_root / club).resolve()
    if clips_root not in cdir.parents or not cdir.is_dir():
        raise HTTPException(404, "Clip club not found")
    return cfg, cdir


def _decorate_edit_plan(series_id: str, club: str, cfg: dict[str, Any], cdir: Path, plan: dict[str, Any]) -> dict[str, Any]:
    out = dict(plan)
    audio_file = plan.get("audio_file") or "anthem_audio.m4a"
    ap = cdir / audio_file
    out["audio_url"] = f"/api/series/{series_id}/clips/{club}/{audio_file}?v={ap.stat().st_mtime_ns}" if ap.is_file() else None
    # Attach versioned clip URLs
    segs = []
    for s in plan.get("segments") or []:
        if not isinstance(s, dict):
            continue
        if s.get("beat") == "blackout" or not s.get("file"):
            if s.get("beat") == "blackout":
                segs.append({**s, "url": None})
            continue
        fn = str(s["file"])
        fp = cdir / fn
        ver = f"?v={fp.stat().st_mtime_ns}" if fp.is_file() else ""
        segs.append({**s, "url": f"/api/series/{series_id}/clips/{club}/{fn}{ver}"})
    out["segments"] = segs
    # Attach ASS subtitle URL if the corresponding track has one
    out["ass_url"] = None
    out["club_name"] = club
    out["song_title"] = ""
    out["primary_audio_vid"] = None
    cmap = cfg.get("track_clips_map") or {}
    src_data = _read_json(ROOT / cfg["sources_file"], {})
    for t in (src_data.get("tracks") or []):
        if isinstance(t, dict) and (t.get("clips_slug") or cmap.get(t.get("id"))) == club:
            out["club_name"] = t.get("club") or club
            out["song_title"] = t.get("song_title") or ""
            au_vid = _extract_yt_id(t.get("audio_url")) or next((_extract_yt_id(u) for u in (t.get("video_urls") or []) if _extract_yt_id(u)), None)
            out["primary_audio_vid"] = au_vid
            _, _, sdir = _resolve_workflow_song(t)
            c_slug, s_name, _ = _resolve_workflow_song(t)
            local_ass = cdir / "lyrics_poetic.ass"
            if local_ass.is_file():
                out["ass_url"] = f"/api/series/{series_id}/clips/{club}/lyrics_poetic.ass?v={local_ass.stat().st_mtime_ns}"
            elif sdir and c_slug and s_name:
                for ass_name in ("lyrics_poetic.ass", "lyrics.ass", "lyrics_literal.ass"):
                    af = sdir / "subs" / ass_name
                    if af.is_file():
                        out["ass_url"] = f"/media/{c_slug}/songs/{s_name}/subs/{ass_name}?v={af.stat().st_mtime_ns}"
                        break
            break
    return out


def get_club_edit_plan(series_id: str, club: str) -> dict[str, Any]:
    cfg, cdir = _resolve_club_dir(series_id, club)
    pp = cdir / "edit_plan.json"
    plan = _read_json(pp, None)
    if not isinstance(plan, dict) or not isinstance(plan.get("segments"), list):
        from workflow.series_preview_plan import build_club_edit_plan
        plan = build_club_edit_plan(cdir)
    return _decorate_edit_plan(series_id, club, cfg, cdir, plan)


def rebuild_club_edit_plan(series_id: str, club: str) -> dict[str, Any]:
    cfg, cdir = _resolve_club_dir(series_id, club)
    from workflow.series_preview_plan import build_club_edit_plan
    plan = build_club_edit_plan(cdir)
    return _decorate_edit_plan(series_id, club, cfg, cdir, plan)


def save_club_edit_plan(series_id: str, club: str, payload: dict[str, Any]) -> dict[str, Any]:
    cfg, cdir = _resolve_club_dir(series_id, club)
    pp = cdir / "edit_plan.json"
    plan = _read_json(pp, None)
    if not isinstance(plan, dict):
        from workflow.series_preview_plan import build_club_edit_plan
        plan = build_club_edit_plan(cdir)
    if isinstance(payload.get("segments"), list):
        audio_inserts = plan.get("audio_inserts") if isinstance(plan.get("audio_inserts"), list) else []
        clean_segs = []
        t = 0.0
        for s in payload["segments"]:
            if not isinstance(s, dict) or (not s.get("file") and s.get("beat") != "blackout"):
                continue
            dur = round(max(0.8, float(s.get("dur") or 4.0)), 2)
            mid = t + dur / 2.0
            hit = next((ins for ins in audio_inserts if float(ins.get("start", 0)) <= mid < float(ins.get("end", 0))), None)
            live_lbl = str(hit.get("label") or "现场版") if hit else str(s.get("live_audio_label") or "")
            clean_segs.append({
                "file": str(s["file"]),
                "beat": str(s.get("beat") or "other"),
                "role": str(s.get("role") or "history"),
                "unit_label": str(s.get("unit_label") or ""),
                "era": s.get("era"),
                "year_label": str(s.get("year_label") or ""),
                "date_ym": str(s.get("date_ym") or ""),
                "match_name": str(s.get("match_name") or ""),
                "minute": str(s.get("minute") or ""),
                "people": str(s.get("people") or ""),
                "event": str(s.get("event") or ""),
                "rate": float(s.get("rate") or 1.0),
                "section": str(s.get("section") or ""),
                "section_kind": str(s.get("section_kind") or "chorus"),
                "in": round(max(0.0, float(s.get("in") or 0.0)), 2),
                "dur": dur,
                "t_start": round(t, 2),
                "t_end": round(t + dur, 2),
                "desc": str(s.get("desc") or s["file"]),
                "live_audio_label": live_lbl,
            })
            t += dur
        plan["segments"] = clean_segs
    if isinstance(payload.get("sections"), list):
        plan["sections"] = payload["sections"]
    tmp = pp.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(pp)
    return _decorate_edit_plan(series_id, club, cfg, cdir, plan)


_BLUEPRINT_HEADING_RE = re.compile(r"^###\s+(\d+)\.\s*(.+?)\s*$")
_CLUB_NAME_ALIASES: dict[str, tuple[str, ...]] = {
    "man_utd": ("曼联", "Manchester United"),
    "psg": ("巴黎圣日耳曼", "巴黎", "PSG"),
    "barcelona": ("巴塞罗那", "巴萨", "FC Barcelona"),
    "man_city": ("曼城", "Manchester City"),
    "chelsea": ("切尔西", "Chelsea"),
    "inter_milan": ("国际米兰", "国米", "Inter Milan"),
    "liverpool": ("利物浦", "Liverpool"),
    "bayern_munich": ("拜仁慕尼黑", "拜仁", "Bayern Munich"),
    "real_madrid": ("皇家马德里", "皇马", "Real Madrid"),
    "ac_milan": ("AC 米兰", "AC米兰", "AC Milan"),
    "arsenal": ("阿森纳", "Arsenal"),
}


def _match_blueprint_slug(idx_str: str, heading_rest: str, ordered_slugs: list[str]) -> str:
    head_name = heading_rest.split("（", 1)[0].split("(", 1)[0].strip()
    for slug, aliases in _CLUB_NAME_ALIASES.items():
        if any(a == head_name or a in heading_rest for a in aliases):
            return slug
    idx = int(idx_str) - 1
    if 0 <= idx < len(ordered_slugs):
        return ordered_slugs[idx]
    return f"club_{idx_str}"


def _extract_meta_chips(heading_rest: str) -> list[str]:
    m = re.search(r"（(.+)）|\((.+)\)", heading_rest)
    if not m:
        return []
    inner = m.group(1) or m.group(2) or ""
    chips: list[str] = []
    for part in inner.split("·"):
        cleaned = part.strip().strip("*").strip("`").strip()
        if not cleaned:
            continue
        chips.append(cleaned)
    return chips


def get_series_blueprint(series_id: str) -> dict[str, Any]:
    cfg = _find_series_cfg(series_id)
    rel = cfg.get("blueprint_doc")
    if not rel:
        return {
            "series_id": series_id,
            "available": False,
            "doc_path": None,
            "title": "",
            "intro": "",
            "overview": "",
            "rules": "",
            "decisions": "",
            "clubs": {},
        }
    doc_path = (ROOT / str(rel)).resolve()
    try:
        doc_path.relative_to(ROOT.resolve())
    except ValueError:
        raise HTTPException(400, "Invalid blueprint_doc path")
    if not doc_path.is_file():
        return {
            "series_id": series_id,
            "available": False,
            "doc_path": str(rel),
            "title": "",
            "intro": "",
            "overview": "",
            "rules": "",
            "decisions": "",
            "clubs": {},
        }

    text = doc_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    title = ""
    top_sections: dict[str, list[str]] = {"intro": [], "overview": [], "rules": [], "clubs_raw": [], "decisions": []}
    cur_bucket = "intro"
    for line in lines:
        if not title and line.startswith("# "):
            title = line[2:].strip()
            continue
        if line.startswith("## 一、"):
            cur_bucket = "overview"
            continue
        if line.startswith("## 二、"):
            cur_bucket = "rules"
            continue
        if line.startswith("## 三、"):
            cur_bucket = "clubs_raw"
            continue
        if line.startswith("## 四、"):
            cur_bucket = "decisions"
            continue
        top_sections[cur_bucket].append(line)

    track_map = cfg.get("track_clips_map") if isinstance(cfg.get("track_clips_map"), dict) else {}
    ordered_slugs = [str(v) for v in track_map.values() if v]

    clubs: dict[str, dict[str, Any]] = {}
    cur_slug: str | None = None
    cur_lines: list[str] = []
    cur_heading = ""
    cur_chips: list[str] = []
    cur_index = 0

    def _flush() -> None:
        if cur_slug is None:
            return
        body_lines = list(cur_lines)
        while body_lines and body_lines[-1].strip() in ("", "---"):
            body_lines.pop()
        while body_lines and body_lines[0].strip() in ("", "---"):
            body_lines.pop(0)
        clubs[cur_slug] = {
            "slug": cur_slug,
            "index": cur_index,
            "heading": cur_heading,
            "chips": cur_chips,
            "markdown": "\n".join(body_lines),
        }

    for line in top_sections["clubs_raw"]:
        m = _BLUEPRINT_HEADING_RE.match(line)
        if m:
            _flush()
            idx_str, rest = m.group(1), m.group(2)
            cur_index = int(idx_str)
            cur_slug = _match_blueprint_slug(idx_str, rest, ordered_slugs)
            cur_heading = rest.split("（", 1)[0].split("(", 1)[0].strip()
            cur_chips = _extract_meta_chips(rest)
            cur_lines = []
        elif cur_slug is not None:
            cur_lines.append(line)
    _flush()

    def _clean(bucket: str) -> str:
        arr = list(top_sections[bucket])
        while arr and arr[-1].strip() in ("", "---"):
            arr.pop()
        while arr and arr[0].strip() in ("", "---"):
            arr.pop(0)
        return "\n".join(arr)

    return {
        "series_id": series_id,
        "available": True,
        "doc_path": str(rel),
        "title": title,
        "intro": _clean("intro"),
        "overview": _clean("overview"),
        "rules": _clean("rules"),
        "decisions": _clean("decisions"),
        "clubs": clubs,
    }
