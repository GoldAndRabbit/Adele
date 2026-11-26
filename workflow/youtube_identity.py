"""Canonical YouTube source identities shared by review and selection views."""
import re
from urllib.parse import parse_qs, urlsplit

from workflow.live.paths import read_json


def youtube_video_id(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or '').lower()
    except ValueError:
        return None
    if host == 'youtu.be':
        candidate = parsed.path.strip('/').split('/')[0]
    elif host in {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'}:
        parts = parsed.path.strip('/').split('/')
        candidate = (parts[1] if len(parts) > 1 and parts[0] in {'embed', 'shorts', 'live'}
                     else parse_qs(parsed.query).get('v', [''])[0])
    else:
        return None
    return candidate if re.fullmatch(r'[\w-]{11}', candidate, re.ASCII) else None


def source_youtube_ids(concert, item, *, info=None):
    directory = concert.song_dir(item)
    records = [read_json(directory / 'song.json', {}), item,
               read_json(directory / 'post' / (item['name'] + '.json'), {}),
               read_json(directory / 'post_draft.json', {}),
               info if info is not None else read_json(concert.info, {})]
    identities = []
    for record in records:
        values = [record.get(key) for key in ('url', 'source_url', 'youtube_url', 'original_url')]
        source = record.get('source')
        values.append(source.get('url') if isinstance(source, dict) else source)
        explicit = record.get('youtube_id')
        if isinstance(explicit, str) and re.fullmatch(r'[\w-]{11}', explicit, re.ASCII):
            values.insert(0, 'https://youtu.be/' + explicit)
        for value in values:
            identity = youtube_video_id(value)
            if identity and identity not in identities:
                identities.append(identity)
    return identities


def singles_index(*, include_selection=True):
    """One ID-based mapping for selection playback and subtitle dispatch.

    Prefer existing refined results when an ID appears in several singles;
    never infer identity from display titles. No media probing or generation.
    """
    from workflow.live.paths import CONCERTS, Concert
    from workflow.paths import render_subtitle
    result, scores = {}, {}
    for folder in sorted(CONCERTS.iterdir()) if CONCERTS.exists() else []:
        info = read_json(folder / 'concert.json', {})
        if info.get('selection_only') and not include_selection:
            continue
        if folder.name != 'singles' and info.get('input_kind') != 'single':
            continue
        concert = Concert(folder.name)
        for item in concert.song_items():
            subtitle = render_subtitle(concert.song_dir(item))
            refined = subtitle.is_file() and subtitle.stat().st_size > 0
            score = (refined, not item.get('review_hidden', False))
            match = {'concert': concert.slug, 'name': item['name'],
                     'title': item.get('display_title') or item['title'],
                     'hidden': bool(item.get('review_hidden')),
                     'href': None if item.get('review_hidden') else f"#/{concert.slug}/{item['name']}"}
            # Adapter-created selection records already bind an immutable ID in
            # their setlist and directory name. Resolving each one through four
            # additional files just rereads that same identity hundreds of times.
            explicit = item.get('youtube_id')
            registered = (info.get('selection_only') and isinstance(explicit, str)
                          and re.fullmatch(r'[\w-]{11}', explicit, re.ASCII)
                          and item['name'] == 'youtube_' + explicit
                          and youtube_video_id(item.get('source_url')) == explicit)
            identities = [explicit] if registered else source_youtube_ids(concert, item, info=info)
            for identity in identities:
                if identity not in result or score > scores[identity]:
                    result[identity], scores[identity] = match, score
    return result
