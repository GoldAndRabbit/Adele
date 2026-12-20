"""Selection-download adapter; execution stays in the standard live pipeline.

Take a snapshot of completed downloads, resolve existing singles by YouTube ID,
register only missing identities, then run subtitles + preview on HostPool.
The downloader's queue and manual workflow choices are never rewritten here.
"""
from pathlib import Path
from contextlib import nullcontext

from workflow.live.paths import ROOT, Concert, read_json, write_json
from workflow.runtime import locked
from workflow.youtube_identity import singles_index


def download_root():
    return Path(read_json(ROOT / 'external_storage.json')['root']) / 'selection-downloads'


def refresh_downloads(batch):
    """Called between songs, never by a timer or while rendering a song.

    Only a newly completed source changes the registered queue. Progress writes
    from the downloader do not cause repeated registration or content checks.
    """
    status = read_json(Path(batch) / 'selection.json', {})
    registered = set(status.get('videos', {})) | {row['video_id'] for row in status.get('rejected', [])}
    current = read_json(download_root() / '_queue/queue.json', {'items': []})['items']
    if any(row.get('status') == 'completed' and row['video_id'] not in registered for row in current):
        prepare_batch(batch=batch)


def prepare_batch(*, batch=None, root=None, persist=True):
    root = Path(root) if root is not None else download_root()
    batch = Path(batch) if batch is not None else ROOT / 'posts/selection_subtitles'
    if persist:
        batch.mkdir(parents=True, exist_ok=True)
    with locked(batch / 'registration.lock') if persist else nullcontext():
        index = singles_index()
        concert = Concert('selection_singles')
        if persist:
            concert.dir.mkdir(parents=True, exist_ok=True)
        info = read_json(concert.info, {})
        if persist:
            write_json(concert.info, {**info, 'slug': concert.slug, 'title': '选品流单曲',
                                      'title_zh': '选品流单曲', 'input_kind': 'single', 'selection_only': True})
        setlist = read_json(concert.setlist, {'source': 'selection-downloads', 'items': []})
        mappings, rejected, groups = {}, [], {}
        from workflow.get_ytb_lyrics_from_link import credited_guests, identify_song
        for row in read_json(root / '_queue/queue.json', {'items': []})['items']:
            identity = row['video_id']
            if row.get('status') != 'completed' or identity in mappings:
                continue
            source = Path(row.get('path') or '').resolve()
            if not source.is_relative_to(root.resolve()) or not source.is_file():
                rejected.append({'video_id': identity, 'reason': '已下载记录对应的原片不可用'})
                continue
            match = index.get(identity)
            if match is None:
                duration = float((row.get('media') or {}).get('format', {}).get('duration') or 0)
                if duration <= 0:
                    rejected.append({'video_id': identity, 'reason': '缺少下载校验时长'})
                    continue
                title, artist = identify_song({'title': row['title'], 'artist': row['artist']})
                name = 'youtube_' + identity
                batch_tag = row.get('selection_batch') or ((row.get('finished_at') or '')[:10] or None)
                item = {'idx': max((x['idx'] for x in setlist['items']), default=0) + 1,
                        'name': name, 'title': title, 'artist': artist, 'kind': 'song',
                        'parts': [title], 'notes': '', 'youtube_id': identity,
                        'source_url': row['url'],
                        **({'selection_batch': batch_tag} if batch_tag else {})}
                guests = credited_guests(row['title'], artist)
                if guests:
                    item['reference_guests'] = guests
                setlist['items'].append(item)
                if persist:
                    directory = concert.make_song_dir(item)
                    write_json(directory / 'song.json', {**item, 'source_file': str(source),
                                                         'slice': [0, duration], 'preview': [0, duration]})
                match = {'concert': concert.slug, 'name': name}
                index[identity] = match
            if match['concert'] == concert.slug:
                registered = next((item for item in setlist['items'] if item['name'] == match['name']), None)
                guests = credited_guests(row['title'], registered['artist']) if registered else []
                if guests and registered.get('reference_guests') != guests:
                    registered['reference_guests'] = guests   # 只补字段；已取的歌词不会因此重取
                    if persist:
                        directory = concert.song_dir(registered)
                        song_info = read_json(directory / 'song.json', {})
                        song_info['reference_guests'] = guests
                        write_json(directory / 'song.json', song_info)
                if registered and (registered['title'] == row['artist'] + '[公式]'
                                   or (registered['title'] == row['title'] and row['title'].endswith('[公式]'))):
                    title, artist = identify_song({'title': row['title'], 'artist': row['artist']})
                    registered.update(title=title, artist=artist, parts=[title])
                    if persist:
                        directory = concert.song_dir(registered)
                        song_info = read_json(directory / 'song.json', {})
                        song_info.update(title=title, artist=artist, parts=[title])
                        write_json(directory / 'song.json', song_info)
            mappings[identity] = {**match, 'reused_workflow_single': match['concert'] != concert.slug,
                                   'source_path': str(source)}
            names = groups.setdefault(match['concert'], [])
            if match['name'] not in names:
                names.append(match['name'])
        if persist:
            write_json(concert.setlist, setlist)
        if concert.slug in groups:
            batch_by_name = {item['name']: item.get('selection_batch') or '' for item in setlist['items']}
            groups[concert.slug].sort(key=lambda n: (0 if batch_by_name.get(n, '').startswith('新品') else 1))
        old = read_json(batch / 'queue.json', {})
        config = {**old, 'workflow': 'workflow.live',
                  'projects': [{'concert': slug, 'songs': names} for slug, names in groups.items()],
                  'options': {**old.get('options', {}), 'reuse_existing_subtitles': True},
                  'purpose': 'selection subtitles and browser preview only; no covers, copy, delivery or upload'}
        if persist:
            write_json(batch / 'queue.json', config)
            write_json(batch / 'selection.json', {'videos': mappings, 'rejected': rejected})
    return batch, {'downloaded': len(mappings),
                   'existing_singles': sum(row['reused_workflow_single'] for row in mappings.values()),
                   'unavailable': len(rejected)}
