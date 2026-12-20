# -*- coding: utf-8 -*-
"""歌曲创作工作台：music_gen/web/ 是通用页面，每首歌的数据在 posts/music_gen/<slug>/。

    .venv/bin/python -m uvicorn music_gen.server:app --host 127.0.0.1 --port 8765

端口固定 8765：故事草稿和素材收藏存于浏览器 localStorage，换端口会读不到。
页面里人工编辑的歌词稿经 /api/lyric-edits 写入 <slug>/lyric-edits.json，随仓库保存。
"""

import html
import json
import re
import threading
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from music_gen import creation
from music_gen.suno import check_host, check_origin, router as suno_router

ROOT = Path(__file__).resolve().parent.parent
WEB = Path(__file__).resolve().parent / "web"
SONGS = ROOT / "posts" / "music_gen"
AUDIO_TYPES = {".m4a", ".mp3", ".wav"}
NO_CACHE = {"Cache-Control": "no-cache"}

router = APIRouter()
router.include_router(suno_router)
app = FastAPI(title="music_gen")


def song_dir(slug):
    path = SONGS / slug
    if not re.fullmatch(r"[a-z0-9_]+", slug) or not (path / "song.json").is_file():
        raise HTTPException(404)
    return path


def song_config(slug):
    return json.loads((song_dir(slug) / "song.json").read_text())


def song_slugs():
    return sorted(p.parent.name for p in SONGS.glob("*/song.json"))


@app.get("/")
def home():
    slugs = song_slugs()
    if len(slugs) == 1:
        return RedirectResponse(f"/songs/{slugs[0]}/")
    items = "".join(f'<li><a href="/songs/{s}/">{html.escape(song_config(s)["title"])}</a></li>' for s in slugs)
    return HTMLResponse(f'<!doctype html><meta charset="utf-8"><title>歌曲创作</title><h1>歌曲创作</h1><ul>{items}</ul>')


@router.get("/api/songs")
def songs():
    return [{"slug": s, "title": song_config(s)["title"]} for s in song_slugs()]


@router.get("/songs/{slug}")
def song_root(slug: str):
    song_dir(slug)
    return RedirectResponse(f"/songs/{slug}/")


@router.get("/songs/{slug}/song.js")
def song_js(slug: str):
    body = "window.SONG=" + json.dumps(song_config(slug), ensure_ascii=False) + ";"
    return Response(body, media_type="text/javascript; charset=utf-8", headers=NO_CACHE)


@router.get("/songs/{slug}/api/lyrics")
def lyrics(slug: str):
    ref = song_config(slug).get("reference_lyrics")
    if not ref:
        raise HTTPException(404)
    try:
        lines = [line.strip() for line in (ROOT / ref["path"]).read_text().splitlines() if line.strip()]
    except OSError:
        raise HTTPException(500, "Local lyrics file unavailable")
    # 参考原词有时把一句拆成两行；行数与登记一致时按 1 起始的行号合并。
    join = ref.get("join")
    if join and len(lines) == ref.get("line_count"):
        first, last = join
        lines[first - 1:last] = [" ".join(lines[first - 1:last])]
    body = json.dumps({"lines": lines}, ensure_ascii=False)
    return Response(body, media_type="application/json; charset=utf-8", headers={"Cache-Control": "no-store"})


class LyricEditVersion(BaseModel, extra="allow"):
    id: str = Field(pattern=r"^edit-[0-9a-f-]{36}$")
    version_stamp: str = Field(pattern=r"^\d{12}$")
    label: str
    lyrics: str = Field(min_length=1)


class LyricEdit(BaseModel):
    name: str = Field(min_length=1)
    version: LyricEditVersion


_edits_lock = threading.Lock()


@router.post("/songs/{slug}/api/lyric-edits")
def save_lyric_edit(slug: str, payload: LyricEdit, request: Request):
    """人工编辑的歌词稿按 id 写入 lyric-edits.json；同 id 重复提交只更新内容。"""
    check_origin(request)
    file = song_dir(slug) / "lyric-edits.json"
    item = payload.model_dump()
    with _edits_lock:
        items = json.loads(file.read_text()) if file.is_file() else []
        items = [old for old in items if old["version"]["id"] != item["version"]["id"]] + [item]
        items.sort(key=lambda edit: (edit["version"]["version_stamp"], edit["version"].get("created", 0)))
        creation.save_json(file, items)
    return {"id": item["version"]["id"], "count": len(items)}


class LyricText(BaseModel):
    lyrics: str = Field(min_length=1, max_length=5000)


@router.post("/songs/{slug}/api/suno/lyrics-preview")
def preview_submission_lyrics(slug: str, payload: LyricText, request: Request):
    """与提交时同一份清理规则，页面据此预览真正发给 Suno 的歌词。"""
    check_origin(request)
    song_dir(slug)
    return {"lyrics": creation.submission_lyrics(payload.lyrics)}


@router.get("/songs/{slug}/api/video-clips")
def video_clips(slug: str):
    work = song_dir(slug) / "video-work"
    groups = []
    for timeline in sorted(work.glob("*/timeline.json"), reverse=True):
        batch = timeline.parent.name
        if not re.fullmatch(r"[A-Za-z0-9_-]+", batch):
            continue
        plan = json.loads(timeline.read_text())
        clips = {}
        for shot in plan["shots"]:
            match = re.fullmatch(r"scene-([a-z0-9_-]+)\.png", shot["image"])
            if not match:
                continue
            name = match[1]
            if name not in clips and (timeline.parent / f"{name}.mp4").is_file():
                clips[name] = {"title": shot["title"], "poster": shot["image"],
                               "src": f"clips/{batch}/{name}.mp4"}
        if clips:
            groups.append({"version": plan["version"], "clips": list(clips.values())})
    return groups


@router.get("/songs/{slug}/clips/{batch}/{name}.mp4")
def video_clip(slug: str, batch: str, name: str):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", batch) or not re.fullmatch(r"[a-z0-9_-]+", name) or name.startswith("cut-"):
        raise HTTPException(404)
    path = song_dir(slug) / "video-work" / batch / f"{name}.mp4"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp4", headers=NO_CACHE)


@router.get("/songs/{slug}/previews/{identifier}.mp4")
def video_preview(slug: str, identifier: UUID):
    path = song_dir(slug) / "previews" / f"{identifier}.mp4"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp4", headers=NO_CACHE)


@router.get("/songs/{slug}/audio/{name}")
def audio(slug: str, name: str):
    path = song_dir(slug) / "audio" / name
    if path.suffix.lower() not in AUDIO_TYPES or path.name != name or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


@router.post("/songs/{slug}/api/suno/jobs", status_code=202)
async def submit_music(slug: str, payload: creation.CreationRequest, request: Request):
    check_origin(request)
    return await creation.submit(song_dir(slug), payload)


@router.get("/songs/{slug}/api/suno/jobs/active")
async def active_music_job(slug: str, request: Request):
    check_host(request)
    return creation.active_job(song_dir(slug))


@router.get("/songs/{slug}/api/suno/jobs/{identifier}")
async def music_job(slug: str, identifier: UUID, request: Request):
    check_host(request)
    return creation.job_status(song_dir(slug), identifier)


@router.post("/songs/{slug}/api/suno/jobs/{identifier}/unlock")
async def unlock_music(slug: str, identifier: UUID, request: Request):
    check_origin(request)
    return creation.unlock_job(song_dir(slug), identifier)


@router.get("/songs/{slug}/api/suno/audio/{identifier}")
async def suno_audio(slug: str, identifier: UUID, request: Request):
    path = song_dir(slug)
    creation.song_recording(path, identifier)
    local = creation.cached_audio(path, identifier)
    if local.is_file():
        return FileResponse(local, media_type="audio/mpeg")
    # 第一次播放先从 Suno 转发，同时在后台存一份完整副本，之后切换直接读本地。
    creation.schedule_cache(path, identifier)
    return await creation.stream_audio(identifier, request.headers.get("range"))


@router.post("/songs/{slug}/api/suno/subtitles/{identifier}")
async def suno_subtitles(slug: str, identifier: UUID, request: Request):
    check_origin(request)
    try:
        return await creation.subtitles(song_dir(slug), identifier)
    except RuntimeError as error:
        raise HTTPException(502, str(error)) from error


@router.get("/songs/{slug}/{name}")
def song_file(slug: str, name: str = "index.html"):
    data = song_dir(slug) / name
    is_reference = name.startswith(("character-", "scene-")) and data.suffix == ".png"
    if data.name == name and (is_reference or data.suffix in {".js", ".json"}) and name != "song.json" and data.is_file():
        return FileResponse(data, headers=NO_CACHE)
    page = WEB / name
    if page.name != name or not page.is_file():
        raise HTTPException(404)
    return FileResponse(page, headers=NO_CACHE)


@router.get("/songs/{slug}/")
def song_page(slug: str):
    return song_file(slug, "index.html")


app.include_router(router)
