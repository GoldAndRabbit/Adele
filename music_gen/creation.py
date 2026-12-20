"""Submit a Suno creation batch and import its two recordings into the workbench."""
import asyncio
import json
import re
import time
from collections.abc import Mapping
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from music_gen.suno import SunoSession, access_token

_audio_links = {}
_tasks = {}
MEDIA_HEADERS = {"content-type", "content-length", "content-range", "accept-ranges"}


# 写作批注：押韵、拼音这类括号里只有拉丁字母（含声调）与分隔符的标注，例如（ang）（shuō）。
_WRITING_NOTE = re.compile(r"\s*[（(][\sA-Za-zÀ-ɏ/、,，|-]+[)）]")


def submission_lyrics(text):
    """提交 Suno 的纯歌词：去掉押韵/拼音批注和多余空行，保留段落标签。"""
    lines = [_WRITING_NOTE.sub("", line).rstrip() for line in text.strip().splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


class CreationRequest(BaseModel):
    id: UUID
    song: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=40)
    lyrics: str = Field(min_length=1, max_length=5000)
    prompt: str = Field(min_length=1, max_length=1000)
    prompt_zh: str = Field(default="", max_length=5000)
    model: str | None = None
    outline: list[str] = Field(default_factory=list)


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)


def records(path):
    file = path / "recordings.json"
    return json.loads(file.read_text()) if file.exists() else []


def song_recording(path, identifier):
    url = f"https://suno.com/song/{identifier}"
    record = next((item for item in records(path) if item["url"] == url), None)
    if not record:
        raise HTTPException(404, "找不到录音。")
    return record


async def official_audio_url(session, identifier, approved=False):
    arguments = {"id": str(identifier), "format": "mp3"}
    confirmed = False
    for _attempt in range(6):
        info = await session.call("audio-download", arguments)
        if info.get("status") == "requires_credit":
            if not approved:
                return None
            if confirmed:
                raise RuntimeError("Suno 未确认本次音频解锁，请在曲库检查。")
            arguments["confirm"] = True
            confirmed = True
        elif info.get("status") in {"processing", "pending"}:
            # Confirming can consume a credit. Further polls only request the unlocked URL.
            arguments.pop("confirm", None)
            await asyncio.sleep(2)
        elif info.get("url") and urlsplit(info["url"]).scheme == "https":
            _audio_links[str(identifier)] = (info["url"], time.monotonic() + 90)
            return info["url"]
        else:
            raise RuntimeError("Suno 暂时未提供可播放的下载音频。")
    raise RuntimeError("Suno 仍在准备试听音频，请稍后重试。")


def cached_audio(path, identifier):
    """Suno 录音的本地副本，存在歌曲目录 audio/ 下；有副本就不再经 Suno 转发。"""
    return path / "audio" / f"{identifier}.mp3"


_cache_tasks = {}


async def cache_audio(path, identifier):
    """把整首录音下载到本地。同一首只下载一次；失败时下次播放再试。"""
    target = cached_audio(path, identifier)
    if target.is_file():
        return target
    partial = target.with_suffix(".part")
    async with httpx.AsyncClient(timeout=120) as client:
        session = SunoSession(client, await access_token())
        await session.initialize()
        url = await official_audio_url(session, identifier)
        if not url:
            raise RuntimeError("这条录音需要授权使用下载额度。")
        target.parent.mkdir(parents=True, exist_ok=True)
        async with client.stream("GET", url, follow_redirects=True) as remote:
            remote.raise_for_status()
            with partial.open("wb") as file:
                async for chunk in remote.aiter_bytes():
                    file.write(chunk)
    partial.replace(target)
    return target


def schedule_cache(path, identifier):
    key = str(identifier)
    if key in _cache_tasks or cached_audio(path, identifier).is_file():
        return
    task = asyncio.create_task(cache_audio(path, identifier))
    _cache_tasks[key] = task
    task.add_done_callback(lambda done: (_cache_tasks.pop(key, None), done.cancelled() or done.exception()))


async def stream_audio(identifier, byte_range=None):
    client = httpx.AsyncClient(timeout=65)
    try:
        identifier = str(identifier)
        url, expires = _audio_links.get(identifier, ("", 0))
        if expires <= time.monotonic():
            session = SunoSession(client, await access_token())
            await session.initialize()
            url = await official_audio_url(session, identifier)
        if not url:
            raise HTTPException(409, "这条录音需要授权使用下载额度。")
        headers = {"Range": byte_range} if byte_range else {}
        remote = await client.send(client.build_request("GET", url, headers=headers), stream=True,
                                   follow_redirects=True)
        if remote.status_code not in (200, 206):
            _audio_links.pop(identifier, None)
            raise HTTPException(remote.status_code, "Suno 音频暂时无法播放。")
        content_type = remote.headers.get("content-type", "")
        if not content_type.startswith(("audio/", "application/octet-stream", "video/mp4")):
            raise HTTPException(502, "Suno 没有返回可直接播放的音频。")
    except RuntimeError as error:
        await client.aclose()
        raise HTTPException(502, str(error)) from error
    except httpx.HTTPError as error:
        await client.aclose()
        raise HTTPException(502, "连不上 Suno，音频暂时无法播放，请稍后重试。") from error
    except BaseException:
        await client.aclose()
        raise

    async def body():
        try:
            async for chunk in remote.aiter_raw():
                yield chunk
        finally:
            await remote.aclose()
            await client.aclose()

    return StreamingResponse(body(), status_code=remote.status_code,
                             headers={k: v for k, v in remote.headers.items() if k in MEDIA_HEADERS})


# 每首录音状态对应的进度（%）；整批取平均。
CLIP_PROGRESS = {"submitted": 20, "queued": 25, "streaming": 60, "complete": 85, "error": 85, "failed": 85}


def set_progress(job_file, job, percent, stage):
    job["progress"] = dict(percent=int(percent), stage=stage)
    save_json(job_file, job)


def clip_stage(clips, identifiers):
    states = [clips.get(i, {}).get("status", "submitted") for i in identifiers]
    percent = sum(CLIP_PROGRESS.get(state, 20) for state in states) / len(states)
    if all(state in {"complete", "error", "failed"} for state in states):
        stage = "生成完毕，正在接入音频"
    elif "streaming" in states:
        stage = "Suno 正在生成人声与伴奏"
    else:
        stage = "Suno 已接单，排队中"
    return percent, stage


async def run_creation(path, job_file, job):
    try:
        args = job["request"]
        token = await access_token()
        async with httpx.AsyncClient(timeout=65) as client:
            session = SunoSession(client, token)
            await session.initialize()
            identifiers = job.get("clips")
            if not identifiers:
                set_progress(job_file, job, 5, "正在向 Suno 提交歌词与风格")
                parameters = dict(title=f"{args['song']} {job['stamp']}", style=args["prompt"],
                                  lyrics=args["lyrics"], idempotency_key=args["id"])
                if args["model"]:
                    parameters["model"] = args["model"]
                result = await session.call("audio-create", parameters)
                identifiers = [str(UUID(item)) for item in result["clip_ids"]]
                if not identifiers:
                    raise RuntimeError("Suno 没有返回录音编号。")
                job.update(clips=identifiers, status="generating")
                set_progress(job_file, job, 15, "Suno 已接单，排队中")

            for _attempt in range(18):
                result = await session.call("audio-wait", {"ids": identifiers, "until": "complete"})
                clips = {str(clip["id"]): clip for clip in result.get("clips", [result])}
                set_progress(job_file, job, *clip_stage(clips, identifiers))
                if all(clips.get(i, {}).get("status") in {"complete", "error", "failed"}
                       or clips.get(i, {}).get("error") for i in identifiers):
                    break
                await asyncio.sleep(3)
            else:
                raise RuntimeError("Suno 仍在生成，请稍后查看任务。")

            listen_first = job.get("listen_first", False)
            set_progress(job_file, job, 90, "生成完毕，正在整理试听版本" if listen_first else "生成完毕，正在接入音频")
            playable = []
            needs_credit = []
            for identifier in identifiers:
                if clips.get(identifier, {}).get("status") != "complete":
                    continue
                if listen_first or await official_audio_url(session, identifier, job.get("download_approved", False)):
                    playable.append(identifier)
                else:
                    needs_credit.append(identifier)
            if needs_credit:
                job.update(status="needs_download", download_count=len(needs_credit))
                save_json(job_file, job)
                return

        items = records(path)
        imported = []
        for index, identifier in enumerate(identifiers):
            if identifier not in playable:
                continue
            clip = clips[identifier]
            url = f"https://suno.com/song/{identifier}"
            item = next((row for row in items if row["url"] == url), None)
            if item is None:
                item = dict(title=f"{args['song']} · Suno MCP {chr(65 + index)}", url=url,
                            version_stamp=job["stamp"], src="" if listen_first else f"api/suno/audio/{identifier}",
                            batch_suffix=chr(65 + index), batch_id=args["id"], created=job["created"],
                            story_outline=args["outline"], duration=clip.get("metadata", {}).get("duration"),
                            generation=dict(lyrics=args["lyrics"], prompt=args["prompt"],
                                            prompt_zh=args["prompt_zh"], model=args["model"]))
                items.append(item)
            imported.append(item)
        save_json(path / "recordings.json", items)
        if not listen_first:
            for identifier in playable:
                schedule_cache(path, identifier)
        if not imported:
            raise RuntimeError("这批录音未生成成功，请查看 Suno 曲库。")
        job.update(status="complete", recordings=imported, total=len(identifiers),
                   progress=dict(percent=100, stage="完成"))
    except HTTPException as error:
        job.update(status="error", message=error.detail)
    except RuntimeError as error:
        job.update(status="error", message=str(error))
    except (ValueError, TypeError, KeyError, httpx.HTTPError, OSError):
        job.update(status="error", message="Suno 返回异常。可在 Suno 曲库确认是否已生成。")
    save_json(job_file, job)


def public_job(job):
    keys = ("status", "message", "recordings", "total", "download_count", "progress", "created")
    return {key: job[key] for key in keys if key in job}


def start_job(path, job_file, job):
    if job_file not in _tasks:
        task = asyncio.create_task(run_creation(path, job_file, job))
        _tasks[job_file] = task
        task.add_done_callback(lambda _: _tasks.pop(job_file, None))


async def submit(path, request):
    await access_token()
    if not request.lyrics.strip() or not request.prompt.strip():
        raise HTTPException(422, "提交需要歌词和完整的风格提示词。")
    job_file = path / "creation-jobs" / f"{request.id}.json"
    payload = request.model_dump(mode="json")
    payload["lyrics"] = submission_lyrics(payload["lyrics"])
    if job_file.exists():
        job = json.loads(job_file.read_text())
        if job["request"] != payload:
            raise HTTPException(409, "提交内容已改变，请重新提交。")
    else:
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        job = dict(status="queued", request=payload, stamp=now.strftime("%y%m%d%H%M%S"),
                   created=int(now.timestamp() * 1000), listen_first=True, download_approved=False)
        save_json(job_file, job)
    if job["status"] in {"queued", "generating"}:
        start_job(path, job_file, job)
    return public_job(job)


def active_job(path):
    """最近一个未结束的创作任务（排队、生成中、待授权额度），页面打开时据此接上进度。"""
    jobs = []
    for file in (path / "creation-jobs").glob("*.json"):
        job = json.loads(file.read_text())
        if job["status"] in {"queued", "generating", "needs_download"}:
            jobs.append((job.get("created", 0), file.stem))
    return {"id": max(jobs)[1] if jobs else None}


def job_status(path, identifier):
    job_file = path / "creation-jobs" / f"{identifier}.json"
    if not job_file.is_file():
        raise HTTPException(404, "找不到创作任务。")
    job = json.loads(job_file.read_text())
    if job["status"] in {"queued", "generating"}:
        start_job(path, job_file, job)
    return public_job(job)


def unlock_job(path, identifier):
    job_file = path / "creation-jobs" / f"{identifier}.json"
    if not job_file.is_file():
        raise HTTPException(404, "找不到创作任务。")
    job = json.loads(job_file.read_text())
    if job["status"] == "needs_download":
        job.update(status="generating", download_approved=True)
        save_json(job_file, job)
        start_job(path, job_file, job)
    return public_job(job)


def lyric_timings(lyrics, words):
    def normalize(text):
        return "".join(c for c in text.casefold() if c.isalnum())

    lines = [line.strip() for line in lyrics.splitlines()
             if line.strip() and not line.lstrip().startswith("[")]
    spans, target = [], ""
    for line in lines:
        start = len(target)
        target += normalize(line)
        spans.append((start, len(target)))

    heard, times = "", []
    for word in words:
        text = normalize(word.get("word") or word.get("text") or "")
        start = word.get("start_s", word.get("start"))
        end = word.get("end_s", word.get("end"))
        heard += text
        reliable = word.get("success") is not False and isinstance(start, (float, int)) and isinstance(end, (float, int))
        times.extend([(start, end) if reliable else None] * len(text))
    matched = {}
    for match in SequenceMatcher(None, target, heard, autojunk=False).get_matching_blocks():
        for index in range(match.size):
            matched[match.a + index] = times[match.b + index]
    result = []
    for start, end in spans:
        hits = [matched[i] for i in range(start, end) if matched.get(i)]
        result.append({"start": hits[0][0], "end": hits[-1][1]}
                      if hits and len(hits) >= (end - start) * .6 and hits[0][0] < hits[-1][1] else None)
    return result


async def subtitles(path, identifier):
    track = song_recording(path, identifier)
    lyrics = track.get("generation", {}).get("lyrics", "")
    if not lyrics:
        raise HTTPException(422, "这条录音没有可对齐的歌词。")
    token = await access_token()
    async with httpx.AsyncClient(timeout=30) as client:
        session = SunoSession(client, token)
        await session.initialize()
        result = await session.call("audio-lyrics-alignment", {"id": str(identifier)})
    if not isinstance(result, Mapping) or result.get("status") not in {"processing", "complete"}:
        raise HTTPException(422, "Suno 暂时无法为这条录音提供歌词时间轴。")
    if result["status"] == "processing":
        return {"status": "processing"}
    timings = lyric_timings(lyrics, result["words"])
    if not any(timings):
        raise HTTPException(422, "录音中没有识别到可可靠对齐的歌词。")
    items = records(path)
    row = next(item for item in items if item["url"] == track["url"])
    row.update(timings=timings, timingMethod="Suno MCP lyric alignment")
    save_json(path / "recordings.json", items)
    return {"status": "complete", "timings": timings}
