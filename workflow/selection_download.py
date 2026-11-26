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

from workflow.selection_library import exclusion_reason
from workflow.youtube_download import cli_args

ROOT = Path(__file__).resolve().parents[1]
MIN_DURATION = 120
VERIFICATION_COOLDOWN = 5 * 60


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def folder_name(value):
    return re.sub(r'[/\\\x00-\x1f:]', '_', value).strip('. ') or 'Unknown'


def build_queue(library):
    return [dict(artist=artist['name'], artist_id=artist['id'],
                 video_id=video['video_id'], title=video['title'], url=video['url'],
                 duration_seconds=video['duration_seconds'], status='pending', attempts=0)
            for artist in library['artists'] for video in artist['videos']
            if video.get('is_song') and not exclusion_reason(video)]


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
    destination = storage / 'selection-downloads'
    if playlist:
        if not args.concert_folder or folder_name(args.concert_folder) != args.concert_folder:
            raise ValueError('Provide a single external concert folder name')
        destination = storage / 'concert-downloads' / args.concert_folder
        manifest = json.loads(Path(playlist).read_text())
        if not manifest.get('entries') or not manifest.get('id'):
            raise ValueError('Empty playlist manifest')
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
        if queue_path.exists():
            state = json.loads(queue_path.read_text())
            if playlist and state.get('playlist_id') != manifest['id']:
                raise ValueError('Playlist does not match the existing queue')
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
                                   format='bestvideo+bestaudio/best', container='mkv',
                                   min_duration_seconds=0 if playlist else MIN_DURATION,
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
            session = cli_args(state['items'][0]['url'], browser=args.browser)
            batch_count = 0
            for item in state['items']:
                if stop_requested():
                    return
                if item['status'] in ('completed', 'failed', 'skipped'):
                    continue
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
                artist_dir = destination if playlist else destination / folder_name(item['artist'])
                artist_dir.mkdir(exist_ok=True)
                log_path = job / (item['video_id'] + '.log')
                receipt = job / (item['video_id'] + '.path')
                command = [sys.executable, '-m', 'yt_dlp', *session,
                           '--no-playlist', '--continue', '--no-overwrites', '--no-progress',
                           '--concurrent-fragments', '1', '--sleep-requests', '2',
                           '--retries', '3', '--fragment-retries', '3',
                           '--retry-sleep', 'http:exp=5:60', '--retry-sleep', 'fragment:exp=5:60',
                           '--socket-timeout', '30', '--abort-on-unavailable-fragments',
                           *([] if playlist else ['--match-filters', 'duration >= 120']),
                           '--download-archive', str(job / 'download-archive.txt'),
                           '-f', 'bestvideo+bestaudio/best', '--merge-output-format', 'mkv',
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
                            media = probe(path, 0) if playlist else probe(path)
                            item.update(status='completed', finished_at=now(), path=str(path), media=media)
                            checkpoint()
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
    parser.add_argument('--playlist-manifest', type=Path)
    parser.add_argument('--concert-folder')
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
