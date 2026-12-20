"""Resumable, single-worker downloads for the selection-flow library.

State, logs, media, temporary fragments and yt-dlp's archive live on the external
volume. Cookies are read directly from Chrome and are never exported to disk.
"""
from __future__ import annotations

import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from workflow.selection_library import exclusion_reason
from workflow.youtube_download import cli_args

ROOT = Path(__file__).resolve().parents[1]
MIN_DURATION = 120
VERIFICATION_COOLDOWN = 5 * 60
DISCOVERY_PRIORITY_MIN_DATE = '2026-12-16'
DISCOVERY_SKIPPED_IDS = {'JlzY6KjIV34'}


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def folder_name(value):
    return re.sub(r'[/\\\x00-\x1f:]', '_', value).strip('. ') or 'Unknown'


def extract_youtube_id(url):
    parsed = urlsplit(url)
    host = (parsed.hostname or '').lower()
    video_id = None
    if host in ('youtu.be', 'www.youtu.be'):
        video_id = parsed.path.strip('/').split('/')[0]
    elif host in ('youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'):
        parts = [part for part in parsed.path.split('/') if part]
        if parts[:1] == ['watch']:
            video_id = (parse_qs(parsed.query).get('v') or [None])[0]
        elif len(parts) >= 2 and parts[0] in ('shorts', 'live', 'embed', 'v'):
            video_id = parts[1]
    if not video_id or not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
        raise ValueError(f'Invalid YouTube video URL: {url}')
    return video_id


def extract_source_url(url):
    """Return `(video_id, canonical_url)` for supported YouTube or Bilibili video URLs."""
    parsed = urlsplit(url)
    host = (parsed.hostname or '').lower()
    if host in ('bilibili.com', 'www.bilibili.com', 'm.bilibili.com'):
        m = re.search(r'\b(BV[0-9A-Za-z]{10})\b', parsed.path)
        if m:
            bvid = m.group(1)
            return bvid, f'https://www.bilibili.com/video/{bvid}'
        raise ValueError(f'Invalid Bilibili video URL: {url}')
    vid = extract_youtube_id(url)
    return vid, 'https://www.youtube.com/watch?v=' + vid


def fetch_video_metadata(url, session):
    result = subprocess.run(
        [sys.executable, '-m', 'yt_dlp', *session, '--no-playlist', '--skip-download', '-J', url],
        capture_output=True, text=True, check=True, cwd=ROOT,
    )
    info = json.loads(result.stdout)
    return dict(
        title=info.get('title') or info.get('id'),
        artist=info.get('channel') or info.get('uploader') or 'Unknown',
        duration_seconds=info.get('duration'),
    )


def build_queue(library):
    return [dict(artist=artist['name'], artist_id=artist['id'],
                 video_id=video['video_id'], title=video['title'], url=video['url'],
                 duration_seconds=video['duration_seconds'], status='pending', attempts=0)
            for artist in library['artists'] for video in artist['videos']
            if video.get('is_song') and not exclusion_reason(video)]


def sync_queue(state, library, destination=None, batch_id=None):
    """Append newly added library songs to an existing queue while preserving prior entries."""
    items = state.setdefault('items', [])
    seen = {item['video_id'] for item in items if item.get('video_id')}
    batch_tag = batch_id or datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
    added = 0
    for entry in build_queue(library):
        vid = entry['video_id']
        if vid in seen:
            continue
        seen.add(vid)
        entry['selection_batch'] = batch_tag
        if destination is not None:
            artist_dir = destination / folder_name(entry['artist'])
            existing = next(
                (f for f in artist_dir.glob('*.mkv') if f.stem.endswith(f'[{vid}]')),
                None,
            ) if artist_dir.exists() else None
            if existing:
                try:
                    entry.update(status='completed', path=str(existing), media=probe(existing))
                except (ValueError, OSError, subprocess.CalledProcessError):
                    pass
        items.append(entry)
        added += 1
    return added


def sync_discovery_priority(
    state,
    discovery,
    *,
    destination=None,
    min_batch_date=DISCOVERY_PRIORITY_MIN_DATE,
    min_popularity=3,
):
    """Preempt the selection download queue with fresh high-priority discovery 3-star items."""
    items = state.setdefault('items', [])
    seen = {item['video_id'] for item in items if item.get('video_id')}
    added = 0
    for day in discovery.get('days', []):
        batch_date = str(day.get('date') or '')[:10]
        if min_batch_date and batch_date and batch_date < min_batch_date:
            continue
        batch_tag = f'新品 {batch_date}' if batch_date else '新品发现'
        for row in day.get('items', []):
            vid = row.get('video_id')
            if not vid or vid in seen or vid in DISCOVERY_SKIPPED_IDS:
                continue
            if int(row.get('popularity') or 1) < min_popularity:
                continue
            duration = int(row.get('duration_seconds') or 0)
            if duration and duration < MIN_DURATION:
                continue
            seen.add(vid)
            entry = dict(
                artist=row.get('artist') or 'Unknown',
                artist_id=row.get('artist_id') or folder_name(row.get('artist') or 'Unknown'),
                video_id=vid,
                title=row.get('title') or vid,
                url=row.get('url') or f'https://www.youtube.com/watch?v={vid}',
                duration_seconds=duration or MIN_DURATION,
                status='pending',
                attempts=0,
                priority=1,
                source='discovery',
                selection_batch=batch_tag,
            )
            if destination is not None:
                artist_dir = destination / folder_name(entry['artist'])
                existing = next(
                    (f for f in artist_dir.glob('*.mkv') if f.stem.endswith(f'[{vid}]')),
                    None,
                ) if artist_dir.exists() else None
                if existing:
                    try:
                        entry.update(status='completed', path=str(existing), media=probe(existing))
                    except (ValueError, OSError, subprocess.CalledProcessError):
                        pass
            items.append(entry)
            added += 1
    return added


def register_completed_downloads(destination):
    """Register newly downloaded selection songs into concerts/selection_singles."""
    if not (ROOT / 'concerts').is_dir():
        return
    try:
        from workflow.selection_subtitles import prepare_batch

        prepare_batch(batch=ROOT / 'posts/selection_subtitles', root=destination)
    except Exception as exc:
        print(f'{now()} Warning: failed to register completed downloads into workflow: {exc}', flush=True)


def probe(path, minimum=MIN_DURATION):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                             'stream=codec_type,codec_name,width,height,r_frame_rate:format=duration,size',
                             '-of', 'json', str(path)], capture_output=True, text=True, check=True)
    info = json.loads(result.stdout)
    kinds = {stream['codec_type'] for stream in info['streams']}
    if not {'video', 'audio'} <= kinds or float(info['format']['duration']) < minimum:
        raise ValueError('Downloaded media must have video, audio and the required duration')
    return info


def download_attempt(command, log_path):
    """Classify only this attempt; an old challenge must not taint a retry."""
    with log_path.open('a') as log:
        offset = log.tell()
        code = subprocess.run(command, stdout=log, stderr=log, cwd=ROOT).returncode
    with log_path.open('rb') as log:
        log.seek(offset)
        tail = log.read().decode(errors='replace')[-12000:]
    return code, tail


def verification_action(item, tail):
    if 'sign in to confirm' not in tail.lower():
        return None
    if item.get('verification_retries', 0) == 0:
        item['verification_retries'] = 1
        return 'retry'
    return 'stop'


def run(args):
    retry_id = getattr(args, 'retry_failed_after_queue', None)
    storage = Path(json.loads((ROOT / 'external_storage.json').read_text())['root'])
    volume = Path('/Volumes') / storage.parts[2]
    if not volume.is_mount():
        raise RuntimeError(f'External volume is not mounted: {volume}')
    playlist = getattr(args, 'playlist_manifest', None)
    single_url = getattr(args, 'url', None)
    if playlist and single_url:
        raise ValueError('Provide either --playlist-manifest or --url, not both')
    concert_mode = bool(playlist or single_url)
    destination = storage / 'selection-downloads'
    single_video_id = None
    single_canonical_url = None
    if concert_mode:
        if not args.concert_folder or folder_name(args.concert_folder) != args.concert_folder:
            raise ValueError('Provide a single external concert folder name')
        destination = storage / 'concert-downloads' / args.concert_folder
    if playlist:
        manifest = json.loads(Path(playlist).read_text())
        if not manifest.get('entries') or not manifest.get('id'):
            raise ValueError('Empty playlist manifest')
    elif single_url:
        single_video_id, single_canonical_url = extract_source_url(single_url)
    job = destination / '_queue'
    job.mkdir(parents=True, exist_ok=True)
    paused = job / 'PAUSED'
    with (job / 'worker.lock').open('a') as lock:
        if retry_id:
            print(f'{now()} Waiting for the queue to finish before retrying {retry_id}', flush=True)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX if retry_id else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('A selection download worker is already running')
        queue_path = job / 'queue.json'
        session = None
        if queue_path.exists():
            state = json.loads(queue_path.read_text())
            if playlist and state.get('playlist_id') != manifest['id']:
                raise ValueError('Playlist does not match the existing queue')
            if single_url and state.get('source_video_id') != single_video_id:
                raise ValueError('Video does not match the existing queue')
            library_path = ROOT / 'web/selection-library.json'
            if not concert_mode and not retry_id and library_path.exists():
                added = sync_queue(state, json.loads(library_path.read_text()), destination=destination)
                if added:
                    print(f'{now()} Synced {added} new songs into selection queue', flush=True)
        elif retry_id:
            raise RuntimeError('No selection download queue to retry')
        elif playlist:
            items = []
            files = list(destination.glob('*.mkv'))
            for index, entry in enumerate(manifest['entries'], 1):
                video_id = entry['id']
                if not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
                    raise ValueError('Invalid video ID in playlist')
                item = dict(video_id=video_id, title=entry['title'], artist=entry.get('channel') or manifest['title'],
                            url='https://www.youtube.com/watch?v=' + video_id, playlist_index=index,
                            duration_seconds=entry.get('duration'), status='pending', attempts=0)
                existing = next((f for f in files if f.name.startswith(f'{index:02d} - ')
                                 and f.stem.endswith(f'[{video_id}]')), None)
                if existing:
                    item.update(status='completed', path=str(existing), media=probe(existing, 0))
                items.append(item)
            state = dict(created_at=now(), playlist_id=manifest['id'], items=items)
        elif single_url:
            canonical_url = single_canonical_url
            title = getattr(args, 'title', None)
            artist = getattr(args, 'artist', None)
            duration_seconds = None
            if not title or not artist:
                session = cli_args(canonical_url, browser=args.browser)
                meta = fetch_video_metadata(canonical_url, session)
                title = title or meta['title']
                artist = artist or meta['artist']
                duration_seconds = meta.get('duration_seconds')
            item = dict(video_id=single_video_id, title=title, artist=artist,
                        url=canonical_url, duration_seconds=duration_seconds, status='pending', attempts=0)
            existing = next((f for f in destination.glob('*.mkv')
                             if f.stem.endswith(f'[{single_video_id}]')), None)
            if existing:
                item.update(status='completed', path=str(existing), media=probe(existing, 0))
            state = dict(created_at=now(), source_video_id=single_video_id, items=[item])
        else:
            library = json.loads((ROOT / 'web/selection-library.json').read_text())
            state = dict(created_at=now(), items=build_queue(library))
        if retry_id:
            if paused.exists() or state.get('status') != 'complete_with_errors' or any(
                item['status'] not in ('completed', 'failed', 'skipped') for item in state['items']
            ):
                print(f'{now()} Queue did not finish with errors; retry not started', flush=True)
                return
            target = next((item for item in state['items']
                           if item['video_id'] == retry_id and item['status'] == 'failed'), None)
            if target is None:
                print(f'{now()} No failed queue entry for {retry_id}', flush=True)
                return
            target['status'] = 'pending'
            target.pop('error', None)
        resume_wait = max(0, datetime.fromisoformat(state['next_action_at']).timestamp() - time.time()) if state.get('next_action_at') else 0
        resume_reason = state.get('wait_reason') or 'scheduled wait'
        state.update(pid=os.getpid(), status='starting', error=None, updated_at=now(),
                     settings=dict(browser=args.browser, batch_size=args.batch_size,
                                   gap_seconds=[args.gap_min, args.gap_max],
                                   batch_pause_seconds=args.batch_pause,
                                   format='bestvideo+bestaudio/best', format_sort='res,fps,vbr,abr', container='mkv',
                                   min_duration_seconds=0 if concert_mode else MIN_DURATION,
                                   verification_cooldown_seconds=VERIFICATION_COOLDOWN,
                                   verification_retry_limit=1), destination=str(destination))
        for item in state['items']:
            if item['status'] == 'downloading':
                item['status'] = 'pending'
        def checkpoint(**updates):
            state.update(updates, updated_at=now())
            state['counts'] = dict(Counter(item['status'] for item in state['items']))
            save(queue_path, state)
        def pause(seconds, reason):
            checkpoint(status='waiting', wait_reason=reason,
                       next_action_at=datetime.fromtimestamp(time.time() + seconds, timezone.utc).isoformat())
            print(f'{now()} Waiting {seconds:.0f}s: {reason}', flush=True)
            time.sleep(seconds)
        if getattr(args, 'resume', False):
            paused.unlink(missing_ok=True)
        def stop_requested():
            if paused.exists():
                checkpoint(status='paused', wait_reason='user pause', next_action_at=None, current=None)
                return True
            return False
        checkpoint()
        try:
            if stop_requested():
                return
            if resume_wait:
                pause(resume_wait, resume_reason)
            # Cookie/format preflight is performed before starting this worker.
            if session is None:
                session = cli_args(state['items'][0]['url'], browser=args.browser)
            batch_count = 0
            while True:
                if stop_requested():
                    return
                if not concert_mode and not retry_id:
                    library_path = ROOT / 'web/selection-library.json'
                    if library_path.exists():
                        l_added = sync_queue(
                            state,
                            json.loads(library_path.read_text()),
                            destination=destination,
                        )
                        if l_added:
                            checkpoint()
                            print(f'{now()} Synced {l_added} new songs into selection queue', flush=True)
                    discovery_path = ROOT / 'web/selection-discovery.json'
                    if discovery_path.exists():
                        p_added = sync_discovery_priority(
                            state,
                            json.loads(discovery_path.read_text()),
                            destination=destination,
                        )
                        if p_added:
                            checkpoint()
                            print(f'{now()} Prioritized {p_added} new discovery item(s) at front of queue', flush=True)
                pending_items = [row for row in state['items'] if row['status'] not in ('completed', 'failed', 'skipped')]
                if not pending_items:
                    break
                pending_items.sort(key=lambda row: (0 if row.get('priority') else 1))
                item = pending_items[0]
                if not volume.is_mount():
                    raise RuntimeError('External volume disconnected')
                if shutil.disk_usage(destination).free < 20 * 1024**3:
                    raise RuntimeError('External volume has less than 20 GiB free')
                if batch_count:
                    pause(args.batch_pause if batch_count % args.batch_size == 0
                          else random.uniform(args.gap_min, args.gap_max),
                          'batch rest' if batch_count % args.batch_size == 0 else 'between videos')
                if stop_requested():
                    return
                artist_dir = destination if concert_mode else destination / folder_name(item['artist'])
                artist_dir.mkdir(exist_ok=True)
                log_path = job / (item['video_id'] + '.log')
                receipt = job / (item['video_id'] + '.path')
                max_h = getattr(args, 'max_height', None)
                fmt_spec = (f'bestvideo[height<={int(max_h)}]+bestaudio/best[height<={int(max_h)}]/best'
                            if max_h else 'bestvideo+bestaudio/best')
                command = [sys.executable, '-m', 'yt_dlp', *session,
                           '--no-playlist', '--continue', '--no-overwrites', '--no-progress',
                           '--concurrent-fragments', '1', '--sleep-requests', '2',
                           '--retries', '3', '--fragment-retries', '3',
                           '--retry-sleep', 'http:exp=5:60', '--retry-sleep', 'fragment:exp=5:60',
                           '--socket-timeout', '30', '--abort-on-unavailable-fragments',
                           *([] if concert_mode else ['--match-filters', 'duration >= 120']),
                           '--download-archive', str(job / 'download-archive.txt'),
                           '-f', fmt_spec, '-S', 'res,fps,vbr,abr', '--merge-output-format', 'mkv',
                           '-P', str(artist_dir), '-P', f'temp:{artist_dir}',
                           '-o', (f"{item['playlist_index']:02d} - " if playlist else '') + '%(title).160B [%(id)s].%(ext)s',
                           '--print-to-file', 'after_move:%(filepath)s', str(receipt),
                           '--no-simulate', item['url']]
                run_attempts = 0
                verification_retry_due = False
                while run_attempts < 3 or verification_retry_due:
                    verification_retry_due = False
                    run_attempts += 1
                    item.update(status='downloading', attempts=item['attempts'] + 1, started_at=now())
                    checkpoint(status='downloading', current=dict(artist=item['artist'], title=item['title'], video_id=item['video_id']),
                               next_action_at=None, wait_reason=None)
                    print(f"{now()} Downloading {item['artist']}: {item['title']}", flush=True)
                    code, tail = download_attempt(command, log_path)
                    if code == 0 and receipt.exists():
                        path = Path(receipt.read_text().splitlines()[-1])
                        try:
                            media = probe(path, 0) if concert_mode else probe(path)
                            item.update(status='completed', finished_at=now(), path=str(path), media=media)
                            checkpoint()
                            if not concert_mode:
                                register_completed_downloads(destination)
                            print(f"{now()} Completed {item['video_id']}", flush=True)
                            break
                        except (ValueError, OSError, subprocess.CalledProcessError) as error:
                            item['error'] = str(error)
                    if code == 0 and 'does not pass filter' in tail:
                        item.update(status='skipped', error='Source duration below 120 seconds')
                        checkpoint()
                        break
                    challenge = verification_action(item, tail)
                    if challenge:
                        item['status'] = 'pending'
                        if challenge == 'retry':
                            verification_retry_due = True
                            pause(VERIFICATION_COOLDOWN, 'YouTube verification cooldown before one automatic retry')
                            continue
                        checkpoint(status='needs_verification', error='YouTube bot-verification challenge persisted after a 5-minute cooldown and one retry; user action required')
                        return
                    if any(value in tail.lower() for value in ('cookies are no longer valid', 'login required')):
                        item['status'] = 'pending'
                        checkpoint(status='needs_login', error='YouTube explicitly requires a refreshed login')
                        return
                    limited = any(value in tail.lower() for value in ('429', 'too many requests', 'rate-limit', 'rate limit'))
                    if run_attempts < 3:
                        item['status'] = 'pending'
                        pause(1800 * run_attempts if limited else 300 * run_attempts,
                              'YouTube rate limit' if limited else 'download retry backoff')
                    else:
                        item.update(status='failed', error=f'Download or verification failed; see {log_path.name}')
                        checkpoint()
                batch_count += 1
                if stop_requested():
                    return
                # Stop a run of repeated failures instead of hammering the service.
                recent = [row['status'] for row in state['items'] if row['status'] in ('completed', 'failed')]
                if recent[-3:] == ['failed'] * 3:
                    checkpoint(status='needs_attention', error='Three consecutive downloads failed')
                    return
            checkpoint(status='complete_with_errors' if any(i['status'] == 'failed' for i in state['items']) else 'completed', current=None)
        except BaseException as error:
            checkpoint(status='interrupted' if isinstance(error, KeyboardInterrupt) else 'needs_attention', error=str(error))
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--playlist-manifest', type=Path)
    source.add_argument('--url', help='单个 YouTube 或 Bilibili 视频链接，配合 --concert-folder 走同一可断点续传队列')
    parser.add_argument('--concert-folder')
    parser.add_argument('--max-height', type=int, default=None, help='可选，限制最大下载分辨率（如 OCR 参考视频传 1080/720）')
    parser.add_argument('--title', help='可选，覆盖单视频队列标题')
    parser.add_argument('--artist', help='可选，覆盖单视频队列歌手或频道名')
    parser.add_argument('--browser', default='chrome:Default', help='选品下载使用的 Chrome 配置，可覆盖默认会话')
    parser.add_argument('--batch-size', type=int, default=5)
    parser.add_argument('--gap-min', type=int, default=60)
    parser.add_argument('--gap-max', type=int, default=120)
    parser.add_argument('--batch-pause', type=int, default=600)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--resume', action='store_true', help='清除人工暂停，接续剩余下载')
    action.add_argument('--retry-failed-after-queue', metavar='VIDEO_ID',
                        help='等待当前队列跑完后，仅重试指定的失败视频')
    args = parser.parse_args()
    if args.batch_size < 1 or args.gap_min < 0 or args.gap_max < args.gap_min or args.batch_pause < 0:
        parser.error('Invalid batch or interval settings')
    run(args)


if __name__ == '__main__':
    main()
