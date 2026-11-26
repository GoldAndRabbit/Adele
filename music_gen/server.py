# -*- coding: utf-8 -*-
"""歌曲创作工作台：music_gen/web/ 是通用页面，每首歌的数据在 posts/music_gen/<slug>/。

    .venv/bin/python -m uvicorn music_gen.server:app --host 127.0.0.1 --port 8765

端口固定 8765：歌词修改、故事草稿和素材收藏存于浏览器 localStorage，换端口会读不到。
"""

import html
import json
import re
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from music_gen import creation
from music_gen.suno import check_origin, router as suno_router

ROOT = Path(__file__).resolve().parent.parent
WEB = Path(__file__).resolve().parent / "web"
SONGS = ROOT / "posts" / "music_gen"
AUDIO_TYPES = {".m4a", ".mp3", ".wav"}
NO_CACHE = {"Cache-Control": "no-cache"}

app = FastAPI(title="music_gen")
app.include_router(suno_router)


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


@app.get("/api/songs")
def songs():
    return [{"slug": s, "title": song_config(s)["title"]} for s in song_slugs()]


@app.get("/songs/{slug}")
def song_root(slug: str):
    song_dir(slug)
    return RedirectResponse(f"/songs/{slug}/")


@app.get("/songs/{slug}/song.js")
def song_js(slug: str):
    body = "window.SONG=" + json.dumps(song_config(slug), ensure_ascii=False) + ";"
    return Response(body, media_type="text/javascript; charset=utf-8", headers=NO_CACHE)


@app.get("/songs/{slug}/api/lyrics")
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


@app.get("/songs/{slug}/audio/{name}")
def audio(slug: str, name: str):
    path = song_dir(slug) / "audio" / name
    if path.suffix.lower() not in AUDIO_TYPES or path.name != name or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


@app.post("/songs/{slug}/api/suno/jobs", status_code=202)
async def submit_music(slug: str, payload: creation.CreationRequest, request: Request):
    check_origin(request)
    return await creation.submit(song_dir(slug), payload)


@app.get("/songs/{slug}/api/suno/jobs/{identifier}")
async def music_job(slug: str, identifier: UUID, request: Request):
    if request.headers.get("host") != "127.0.0.1:8765":
        raise HTTPException(403)
    return creation.job_status(song_dir(slug), identifier)


@app.post("/songs/{slug}/api/suno/jobs/{identifier}/unlock")
async def unlock_music(slug: str, identifier: UUID, request: Request):
    check_origin(request)
    return creation.unlock_job(song_dir(slug), identifier)


@app.get("/songs/{slug}/api/suno/audio/{identifier}")
async def suno_audio(slug: str, identifier: UUID, request: Request):
    creation.song_recording(song_dir(slug), identifier)
    return await creation.stream_audio(identifier, request.headers.get("range"))


@app.post("/songs/{slug}/api/suno/subtitles/{identifier}")
async def suno_subtitles(slug: str, identifier: UUID, request: Request):
    check_origin(request)
    try:
        return await creation.subtitles(song_dir(slug), identifier)
    except RuntimeError as error:
        raise HTTPException(502, str(error)) from error


@app.get("/songs/{slug}/{name}")
def song_file(slug: str, name: str = "index.html"):
    data = song_dir(slug) / name
    if data.name == name and data.suffix in {".js", ".json"} and name != "song.json" and data.is_file():
        return FileResponse(data, headers=NO_CACHE)
    page = WEB / name
    if page.name != name or not page.is_file():
        raise HTTPException(404)
    return FileResponse(page, headers=NO_CACHE)


@app.get("/songs/{slug}/")
def song_page(slug: str):
    return song_file(slug, "index.html")
