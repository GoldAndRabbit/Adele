"""Refresh the selection-flow snapshot from each channel's actual Popular button.

Run: .venv/bin/python -m workflow.selection_library
Only public video metadata is requested; no videos are downloaded.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

CHANNELS = [
    ('TaylorSwift', 'Taylor Swift'), ('LadyGaga', 'Lady Gaga'),
    ('Lorde', 'Lorde'), ('adele', 'Adele'), ('TheWeeknd', 'The Weeknd'),
    ('rihanna', 'Rihanna'), ('KatyPerry', 'Katy Perry'), ('Shakira', 'Shakira'),
    ('beyonce', 'Beyoncé'), ('HKT48', 'HKT48'),
    ('OneRepublic', 'OneRepublic'), ('kendricklamar', 'Kendrick Lamar'),
    ('OliviaRodrigo', 'Olivia Rodrigo'), ('justinbieber', 'Justin Bieber'),
    ('EdSheeran', 'Ed Sheeran'), ('BTS', 'BTS'),
    ('BadBunnyPR', 'Bad Bunny'), ('DrakeOfficial', 'Drake'),
    ('brunomars', 'Bruno Mars'), ('DuaLipa', 'Dua Lipa'),
    ('BillieEilish', 'Billie Eilish'), ('ArianaGrande', 'Ariana Grande'),
    ('BLACKPINK', 'BLACKPINK'), ('sza', 'SZA'),
    ('sabrinacarpenter', 'Sabrina Carpenter'), ('ChappellRoan', 'Chappell Roan'),
    ('LinkinPark', 'Linkin Park'), ('oliviadean', 'Olivia Dean'),
    ('RAYEofficial', 'RAYE'),
]
LIMIT = 25
SOURCE_LIMIT = 50
# Per-channel overrides: (selection_limit, source_scan_limit)
ARTIST_TARGETS = {
    'oliviadean': (40, 100),
    'OliviaRodrigo': (40, 100),
    'BTS': (40, 100),
    'TheWeeknd': (40, 100),
    'BLACKPINK': (40, 100),
    'LadyGaga': (40, 100),
    'TaylorSwift': (40, 100),
    'RAYEofficial': (40, 100),
    'KatyPerry': (40, 100),
    'ArianaGrande': (40, 100),
    'Shakira': (40, 100),
    'adele': (40, 100),
}
MIN_DURATION_SECONDS = 120
NON_SONG = re.compile(
    r'\b(interview|behind the scenes|behind-the-scenes|making of|making the|'
    r'trailer|teaser|documentary|q\s*&\s*a|in conversation|vlog|announcement|'
    r'backstage|sneak peek|commencement speech|burn the stage ep\s*\d+)\b', re.I,
)

# Audio uploads whose channel titles omit the Audio label.
AUDIO_VIDEO_IDS = {'V2G8ESoDXm8', 'zSLLyBci-EI'}
NON_SONG_VIDEO_IDS = {
    'xR55tIcWNVg',  # Chappell Roan: documentary episode
    'eqKL3vES8bo',  # Adele: ASK:REPLY Q&A
    'QKAQ4baruqc',  # Adele's 21: The Inspiration - Part 1
    '-PgQ6JP8zxg',  # Adele's 21: The Inspiration - Part 2
    'Q_cJ6avcJQk',  # Adele's 21: The Inspiration - Part 3
    'C6qBhiyNvAs',  # Adele's 21: The Inspiration - Part 4
    'ubNrGlGbH3Y',  # Adele "Live From Royal Albert Hall" | Fan Reactions
    '1tipEikJcik',  # Adele's Celebrity Youtube Playlist
}
LYRIC_OR_AUDIO = re.compile(r'\b(?:lyrics?|audio)\b|歌詞|歌词|리릭|오디오', re.I)


def exclusion_reason(video):
    if not video['is_song'] or video.get('video_id') in NON_SONG_VIDEO_IDS:
        return 'non_song'
    if video['duration_seconds'] < MIN_DURATION_SECONDS:
        return 'shorter_than_120_seconds'
    if LYRIC_OR_AUDIO.search(video['title']) or video.get('video_id') in AUDIO_VIDEO_IDS:
        return 'lyric_or_audio'
    return None


def select_videos(videos, limit=LIMIT, source_limit=SOURCE_LIMIT):
    selected, excluded = [], []
    for video in videos[:source_limit]:
        video.pop('exclusion_reason', None)
        reason = exclusion_reason(video)
        if reason:
            video['exclusion_reason'] = reason
            excluded.append(video)
        elif len(selected) < limit:
            selected.append(video)
    return selected, excluded


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def text(value):
    return value.get('simpleText') or ''.join(run['text'] for run in value.get('runs', []))


def parse_videos(response):
    videos = []
    seen = set()
    for item in walk(response):
        if 'lockupViewModel' in item:
            video = item['lockupViewModel']
            if video.get('contentType') != 'LOCKUP_CONTENT_TYPE_VIDEO':
                continue
            video_id = video['contentId']
            title = video['metadata']['lockupMetadataViewModel']['title']['content']
            badges = [d['thumbnailBadgeViewModel'].get('text', '') for d in walk(video.get('contentImage', {})) if 'thumbnailBadgeViewModel' in d]
            duration = next((t for t in badges if re.fullmatch(r'\d+(?::\d{2}){1,2}', t)), '')
            metadata = video['metadata']['lockupMetadataViewModel'].get('metadata', {})
            views = next((d['accessibilityLabel'] for d in walk(metadata) if 'view' in d.get('accessibilityLabel', '').lower()), '')
        elif 'videoRenderer' in item:
            video = item['videoRenderer']
            video_id = video['videoId']
            title = text(video['title'])
            duration = text(video.get('lengthText', {}))
            views = text(video.get('viewCountText', {}))
        else:
            continue
        if video_id in seen:
            continue
        seen.add(video_id)
        if not duration or not views:
            raise ValueError(f'Missing duration/views for {title}')
        parts = [int(part) for part in duration.split(':')]
        seconds = sum(part * 60 ** i for i, part in enumerate(reversed(parts)))
        videos.append(dict(rank=len(videos) + 1, video_id=video_id, title=title,
                           url=f'https://www.youtube.com/watch?v={video_id}',
                           duration=duration, duration_seconds=seconds,
                           views=views, is_song=not bool(NON_SONG.search(title))))
    return videos


def fetch_artist(channel, *, selection_limit=None, source_limit=None):
    handle, name = channel
    default_limit, default_source = ARTIST_TARGETS.get(handle, (LIMIT, SOURCE_LIMIT))
    target_limit = selection_limit if selection_limit is not None else default_limit
    scan_limit = source_limit if source_limit is not None else default_source
    url = f'https://www.youtube.com/@{handle}/videos'
    session = requests.Session()
    page = session.get(url, params={'hl': 'en'}, timeout=60)
    page.raise_for_status()
    html = page.text
    decoder = json.JSONDecoder()
    initial = decoder.raw_decode(html.split('var ytInitialData = ', 1)[1])[0]
    configs = []
    for match in re.finditer(r'ytcfg.set\(', html):
        try:
            configs.append(decoder.raw_decode(html[match.end():])[0])
        except ValueError:
            pass
    config = next(c for c in configs if 'INNERTUBE_CONTEXT' in c)
    chip = next(d['chipViewModel'] for d in walk(initial) if d.get('chipViewModel', {}).get('text') == 'Popular')
    command = chip['tapCommand']['innertubeCommand']
    response = session.post('https://www.youtube.com/youtubei/v1/browse', json={
        'context': config['INNERTUBE_CONTEXT'],
        'continuation': command['continuationCommand']['token'],
    }, timeout=60)
    response.raise_for_status()
    popular = response.json()
    assert any(d.get('chipViewModel', {}).get('text') == 'Popular' and d['chipViewModel'].get('selected') for d in walk(popular)), 'Popular selection not confirmed'
    videos = []
    seen = set()
    exhausted = False
    while True:
        for video in parse_videos(popular):
            if video['video_id'] in seen:
                continue
            seen.add(video['video_id'])
            video['rank'] = len(videos) + 1
            videos.append(video)
        if len(videos) >= scan_limit:
            break
        continuation = next((d['continuationItemRenderer'].get('continuationEndpoint', {})
                             .get('continuationCommand', {}).get('token')
                             for d in walk(popular) if 'continuationItemRenderer' in d), None)
        if not continuation:
            exhausted = True
            break
        time.sleep(2)
        response = session.post('https://www.youtube.com/youtubei/v1/browse', json={
            'context': config['INNERTUBE_CONTEXT'], 'continuation': continuation,
        }, timeout=60)
        response.raise_for_status()
        popular = response.json()
    videos = videos[:scan_limit]
    if not videos or (len(videos) < scan_limit and not exhausted):
        raise ValueError(f'{name}: expected {scan_limit} Popular videos, got {len(videos)}')
    actual_scan = len(videos)
    selected, excluded = select_videos(videos, limit=target_limit, source_limit=actual_scan)
    print(f'{name}: scanned {actual_scan}, selected {len(selected)}, excluded {len(excluded)}', flush=True)
    for video in selected:
        print(f"  {video['rank']:2} {video['title']} | {video['duration']}", flush=True)
    return dict(id=handle, name=name, channel_url=url, popular_limit=actual_scan,
                selection_limit=target_limit, source_videos=videos,
                videos=selected, excluded_videos=excluded)


def fetch_with_retry(channel, *, selection_limit=None, source_limit=None):
    for attempt in range(3):
        try:
            return fetch_artist(channel, selection_limit=selection_limit, source_limit=source_limit)
        except (requests.RequestException, IndexError, StopIteration) as error:
            if attempt == 2:
                raise
            print(f'{channel[0]}: retry after {type(error).__name__}', flush=True)
            time.sleep(10 * (attempt + 1))


def merge_artists(existing_artists, updated_artists, channels=CHANNELS):
    """Merge refreshed artist snapshots while preserving configured CHANNELS ordering."""
    by_id = {artist['id']: artist for artist in existing_artists}
    for artist in updated_artists:
        by_id[artist['id']] = artist
    ordered = [by_id.pop(handle) for handle, _ in channels if handle in by_id]
    ordered.extend(by_id.values())
    return ordered


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artists', nargs='+', help='Only refresh specified channel handles and merge into snapshot')
    parser.add_argument('--limit', type=int, help='Override target song count per artist')
    parser.add_argument('--source-limit', type=int, help='Override Popular scan depth per artist')
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'web' / 'selection-library.json')
    args = parser.parse_args(argv)

    targets = CHANNELS
    if args.artists:
        wanted = {item.casefold() for item in args.artists}
        targets = [ch for ch in CHANNELS if ch[0].casefold() in wanted or ch[1].casefold() in wanted]
        if not targets:
            raise SystemExit(f'No matching channels in CHANNELS for {args.artists}')

    with ThreadPoolExecutor(max_workers=4) as pool:
        fetched = list(pool.map(
            lambda ch: fetch_with_retry(ch, selection_limit=args.limit, source_limit=args.source_limit),
            targets,
        ))

    output = args.output
    existing = json.loads(output.read_text()) if args.artists and output.exists() else {}
    artists = merge_artists(existing.get('artists', []), fetched) if existing else fetched
    fetched_date = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
    snapshot = dict(
        fetched_date=fetched_date,
        sort='Popular',
        popular_limit=existing.get('popular_limit', SOURCE_LIMIT) if existing else (args.source_limit or SOURCE_LIMIT),
        selection_limit=existing.get('selection_limit', LIMIT) if existing else (args.limit or LIMIT),
        min_duration_seconds=MIN_DURATION_SECONDS,
        artists=artists,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix('.tmp')
    temporary.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(output)
    print(f'Saved {sum(len(a["videos"]) for a in artists)} songs ({len(artists)} artists) to {output}')


if __name__ == '__main__':
    main()
