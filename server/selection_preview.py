"""On-demand local previews; never open media while listing downloads."""
import hashlib
from functools import lru_cache
from fractions import Fraction
import json
from pathlib import Path
import re
import subprocess
import time
from threading import Lock, Semaphore, Thread

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from workflow.live.paths import CONCERTS, Concert, read_json
from workflow.youtube_identity import singles_index, youtube_video_id

ROOT = Path(__file__).resolve().parents[1]
router = APIRouter(prefix='/api/selection-downloads')
_lock = Lock()
_slots = Semaphore(1)
_jobs = {}


def storage():
    root = Path(json.loads((ROOT / 'external_storage.json').read_text())['root'])
    if not (Path('/Volumes') / root.parts[2]).is_mount():
        raise HTTPException(503, '移动硬盘尚未挂载')
    return root / 'selection-downloads'


def queue():
    path = storage() / '_queue/queue.json'
    if not path.is_file():
        return {'items': []}
    return json.loads(path.read_text())


def downloaded(video_id):
    if not re.fullmatch(r'[\w-]{11}', video_id, re.ASCII):
        raise HTTPException(404, '没有这个视频')
    root = storage().resolve()
    item = next((i for i in queue()['items'] if i['video_id'] == video_id and i['status'] == 'completed'), None)
    if not item or not item.get('path'):
        raise HTTPException(404, '视频尚未下载完成')
    source = Path(item['path']).resolve()
    if not source.is_relative_to(root) or not source.is_file():
        raise HTTPException(404, '原视频不存在或不在下载目录')
    return item, source


def target_for(source, video_id):
    source = source.resolve()
    stat = source.stat()
    key = hashlib.sha256(f'{source}:{stat.st_size}:{stat.st_mtime_ns}:720p-v1'.encode()).hexdigest()[:20]
    return storage() / '_previews' / f'{video_id}-{key}.mp4'


def preview_state(item, target):
    if target.is_file():
        return {'status': 'ready', 'title': item['title'], 'artist': item['artist'],
                'media_url': f"/api/selection-downloads/{item['video_id']}/media"}
    return {'status': _jobs.get(str(target), 'not_started'), 'title': item['title'], 'artist': item['artist']}


def source_specs(item):
    video = next((stream for stream in (item.get('media') or {}).get('streams', [])
                  if stream.get('codec_type') == 'video'), {})
    fps = None
    for key in ('avg_frame_rate', 'r_frame_rate'):
        try:
            rate = float(Fraction(str(video.get(key, '0'))))
            if rate > 0:
                fps = round(rate, 2)
                break
        except (ValueError, ZeroDivisionError, OverflowError):
            continue
    width, height = video.get('width'), video.get('height')
    resolution = None
    if width and height:
        short = min(width, height)
        resolution = f'{short}p' + ('（4K）' if short == 2160 else '（8K）' if short == 4320 else '')
    return {'fps': fps, 'resolution': resolution}


@lru_cache(maxsize=2)
def workflow_singles_index(bucket, include_selection=False):
    """Registered singles only; match source identities, never song title similarity."""
    return singles_index(include_selection=include_selection)


def refined_assets(video_id, *, index=None):
    """Only finalized bilingual captions and an existing workflow preview qualify.

    Read small manifests/file metadata only. Browsing never launches subtitle,
    model or video work. Workflow single and YouTube identity use the same index
    as the standard selection adapter, including previously hidden records.
    """
    index = workflow_singles_index(int(time.monotonic() // 30), True) if index is None else index
    match = index.get(video_id)
    if not match:
        return None
    # The ID index already resolved this exact song. Concert.item() would parse
    # the whole 500-song setlist again for every row (quadratic disk/JSON work).
    return refined_song_assets(CONCERTS / match['concert'] / 'songs' / match['name'])


def refined_song_assets(directory):
    from workflow.paths import render_subtitle
    ass = render_subtitle(directory)
    if not ass.is_file() or not ass.stat().st_size:
        return None
    source = directory / 'vertical/original-selected.mp4'
    song = read_json(directory / 'song.json', {})
    offset = 0
    source_start = (song.get('slice') or [0])[0]
    if not source.is_file():
        source = directory / 'preview.mp4'
        offset = (song.get('slice') or [0])[0] - (song.get('preview') or [0])[0]
        source_start = (song.get('preview') or [0])[0]
    if not source.is_file() or not source.stat().st_size:
        return None
    return {'source': source, 'ass': ass, 'offset': offset, 'source_start': source_start}


def preferred_state(item, *, index=None):
    assets = refined_assets(item['video_id'], index=index)
    if assets:
        return {'status': 'ready', 'mode': 'refined', 'title': item['title'], 'artist': item['artist'],
                'media_url': f"/api/selection-downloads/{item['video_id']}/refined-media",
                'ass_url': f"/api/selection-downloads/{item['video_id']}/subtitles.ass?v={assets['ass'].stat().st_mtime_ns}",
                'subtitle_offset': assets['offset'], 'source_start': assets['source_start']}
    return original_state(item)


@router.get('')
def downloads(details: bool = True):
    # JSON/status only: no video reads, thumbnail extraction or preview generation.
    bucket = int(time.monotonic() // 30)
    singles = workflow_singles_index(bucket) if details else {}
    all_singles = workflow_singles_index(bucket, True) if details else {}
    videos = {}
    for i in queue()['items']:
        playback = preferred_state(i, index=all_singles) if details and i['status'] == 'completed' else None
        videos[i['video_id']] = {'status': i['status'], 'youtube_id': i['video_id'], **source_specs(i),
                       'workflow_single': singles.get(i['video_id']) if details and i['status'] == 'completed' else None,
                       'in_workflow_single': i['video_id'] in singles if details and i['status'] == 'completed' else None,
                       'refined_subtitles': {'status': ('completed' if playback and playback['mode'] == 'refined'
                                                       else 'not_started') if details else 'unknown'},
                       'playback': playback,
                       'preview_url': f"/selection-preview.html?id={i['video_id']}" if i['status'] == 'completed' else None}
    return {'videos': videos, 'details': details}


def build(source, target):
    partial = target.with_suffix('.partial.mp4')
    try:
        with _slots:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.with_suffix('.log').open('a') as log:
                # All generated media, including partial files, stays on the external disk.
                subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-threads', '2',
                                '-i', str(source), '-map', '0:v:0', '-map', '0:a:0',
                                '-vf', 'scale=w=min(1280\\,iw):h=min(720\\,ih):force_original_aspect_ratio=decrease:force_divisible_by=2',
                                '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-threads', '2',
                                '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '160k',
                                '-movflags', '+faststart', str(partial)], stdout=log, stderr=log,
                               check=True, timeout=1800)
            partial.replace(target)
        with _lock:
            _jobs.pop(str(target), None)
    except (OSError, subprocess.SubprocessError):
        partial.unlink(missing_ok=True)
        with _lock:
            _jobs[str(target)] = 'failed'


def original_state(item):
    return {'status': 'ready', 'mode': 'original', 'title': item['title'], 'artist': item['artist'],
            'media_url': f"/api/selection-downloads/{item['video_id']}/original"}


@router.get('/{video_id}/original')
def original_media(video_id: str):
    _, source = downloaded(video_id)
    mime = {'.mp4': 'video/mp4', '.webm': 'video/webm', '.mkv': 'video/x-matroska'}.get(source.suffix.lower(), 'application/octet-stream')
    return FileResponse(source, media_type=mime, headers={'Cache-Control': 'no-cache'})


@router.post('/{video_id}/preview')
def prepare(video_id: str, compatible: bool = False):
    item, source = downloaded(video_id)
    preferred = preferred_state(item)
    if preferred['mode'] == 'refined' or not compatible:
        return preferred
    target = target_for(source, video_id)
    with _lock:
        if not target.is_file() and _jobs.get(str(target)) != 'building':
            _jobs[str(target)] = 'building'
            Thread(target=build, args=(source, target), daemon=True).start()
        return preview_state(item, target)


@router.get('/{video_id}/preview')
def status(video_id: str, compatible: bool = False):
    item, source = downloaded(video_id)
    preferred = preferred_state(item)
    if preferred['mode'] == 'refined' or not compatible:
        return preferred
    with _lock:
        return preview_state(item, target_for(source, video_id))


@router.get('/{video_id}/media')
def media(video_id: str):
    _, source = downloaded(video_id)
    target = target_for(source, video_id)
    if not target.is_file():
        raise HTTPException(404, '请先打开预览页准备视频')
    return FileResponse(target, media_type='video/mp4', headers={'Cache-Control': 'no-cache'})


@router.get('/{video_id}/refined-media')
def refined_media(video_id: str):
    downloaded(video_id)
    assets = refined_assets(video_id)
    if not assets:
        raise HTTPException(404, '精校字幕预览尚未完成')
    return FileResponse(assets['source'], media_type='video/mp4', headers={'Cache-Control': 'no-cache'})


@router.get('/{video_id}/subtitles.ass')
def refined_captions(video_id: str):
    downloaded(video_id)
    assets = refined_assets(video_id)
    if not assets:
        raise HTTPException(404, '精校字幕尚未完成')
    return FileResponse(assets['ass'], media_type='text/plain; charset=utf-8', headers={'Cache-Control': 'no-cache'})
