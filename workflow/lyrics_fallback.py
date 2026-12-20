"""LRCLIB reference adapter, called only by the standard lyric acquisition stage.

Its text is a reference, never subtitle timing: ASR and translation still run on
the actual video. No fuzzy title match or unrelated cover is accepted here.
"""
import re
import time
import json
from urllib.parse import urlsplit

from workflow.get_ytb_lyrics_from_link import normalized

API = 'https://lrclib.net/api'


def utaten_reference(session, url, title, artist):
    """Read an explicitly registered Japanese lyric page and verify its identity."""
    from bs4 import BeautifulSoup
    from workflow.lyrics_library import reference_lookup, store

    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.netloc != 'utaten.com'
            or not re.fullmatch(r'/lyric/[a-z0-9]+/', parsed.path)
            or parsed.query or parsed.fragment):
        raise ValueError('UtaTen 歌词参考链接无效')
    cached = reference_lookup(artist, title, 'utaten')
    if cached and cached['url'] == url:
        return cached['url'], cached['plain'], cached['sections'], cached['facts']
    response = session.get(url, timeout=20)
    response.raise_for_status()
    page = BeautifulSoup(response.text, 'html.parser')
    for node in page.select('script[type="application/ld+json"]'):
        try:
            composition = json.loads(node.get_text())
        except ValueError:
            continue
        if isinstance(composition, dict) and composition.get('@type') == 'MusicComposition':
            break
    else:
        raise ValueError(f'UtaTen 缺少可核对的曲目资料：{url}')
    recorded = composition.get('recordedAs') or {}
    by_artist = (recorded.get('byArtist') or {}).get('name') or ''
    actual_title = composition.get('name') or ''
    if normalized(actual_title) != normalized(title) or normalized(by_artist) != normalized(artist):
        raise ValueError(f'UtaTen 曲目或歌手不匹配：{actual_title} / {by_artist}')
    body = page.select_one('.lyricBody .hiragana')
    if body is None:
        raise ValueError(f'UtaTen 未提供歌词正文：{url}')
    for annotation in body.select('.rt, rt, rp'):
        annotation.decompose()
    for br in body.find_all('br'):
        br.replace_with('\n')
    lines = [line.strip() for line in body.get_text().splitlines() if line.strip()]
    if len(lines) < 3:
        raise ValueError(f'UtaTen 歌词正文不完整：{url}')
    text = '\n'.join(lines) + '\n'
    facts = {'provider': 'utaten', 'title': actual_title, 'artists': by_artist,
             'primary_artist': by_artist, 'url': url}
    store(artist, title, 'utaten', url, dict(url=url, plain=text, sections=text, facts=facts))
    return url, text, text, facts


def request(session, params, endpoint='get'):
    from workflow.runtime import CACHE, locked
    # Both song workers fetch references on the coordinator Mac. Serialize
    # requests and leave a 500ms gap, per the public API's client guidance.
    marker = CACHE / 'lyrics-providers/lrclib.request'
    with locked(marker.with_suffix('.lock'), blocking=True):
        if marker.exists():
            time.sleep(max(0, .5 - (time.time() - marker.stat().st_mtime)))
        try:
            return session.get(API + '/' + endpoint, params=params,
                               headers={'User-Agent': 'AdeleWorkflow/1.0 (http://127.0.0.1:8160)'}, timeout=30)
        finally:
            marker.touch()


def credits(title):
    # Credits may be parenthesized in uploads or stored in artistName by LRCLIB.
    feature = re.split(r'\s+[([]?(?:ft|feat|featuring)\.?\s+', title, maxsplit=1, flags=re.I)
    guests = [x.strip(' )]') for x in re.split(r',|\s+&\s+|\s+and\s+', feature[1], flags=re.I)
              if x.strip(' )]')] if len(feature) == 2 else []
    return feature[0].strip(), guests


def reference(session, title, artist):
    """Use exact title/artist credits, reject instrumental and empty references."""
    from workflow.live.lyrics import candidates
    for candidate in candidates(title):
        base, guests = credits(candidate)
        for endpoint, query in [('get', candidate), ('search', base)]:
            response = request(session, {'artist_name': artist, 'track_name': query}, endpoint)
            if response.status_code == 404:
                continue
            response.raise_for_status()
            data = response.json()
            rows = [data] if endpoint == 'get' else data if isinstance(data, list) else []
            for row in rows:
                result = matched_reference(row, base, guests, artist)
                if result:
                    return result
    raise ValueError(f'LRCLIB 没有严格匹配的参考歌词：{artist} — {title}')


def matched_reference(row, base, guests, artist):
    from workflow.live.line_match import script_of, units
    from workflow.live.lyrics import clean_text, guess_lang
    if not isinstance(row, dict):
        return None
    actual, credited = credits(row.get('trackName') or '')
    singer = row.get('artistName') or ''
    artist_names = [x.strip() for x in re.split(r';|\s+[&×]\s+|\s+feat\.?\s+', singer, flags=re.I)]
    if normalized(base) != normalized(actual) or normalized(artist) not in {
            normalized(singer), *(normalized(x) for x in artist_names)}:
        return None
    all_credits = normalized(' '.join([singer, *credited]))
    if any(normalized(x) not in all_credits for x in guests) or bool(guests) != bool(credited or len(artist_names) > 1):
        # Never substitute solo lyrics for a featured version or vice versa.
        return None
    if row.get('instrumental') or not isinstance(row.get('id'), int):
        return None
    plain = row.get('plainLyrics')
    if not plain and row.get('syncedLyrics'):
        plain = re.sub(r'(?m)^(?:\[\d+:\d+(?:\.\d+)?\])+\s*', '', row['syncedLyrics'])
        plain = re.sub(r'(?m)^\[(?:ar|al|ti|by|offset):[^\]]*\]\s*$', '', plain)
    plain = clean_text(plain or '').strip()
    lang = guess_lang(plain)
    count = units(plain, lang) if script_of(lang) == 'cjk' else len(plain.split())
    if len([x for x in plain.splitlines() if x.strip()]) < 3 or count < 20:
        return None
    url = API + '/get/' + str(row['id'])
    facts = {'provider': 'lrclib', 'title': row['trackName'], 'artists': singer,
             'primary_artist': singer, 'url': url, 'reference_duration': row.get('duration')}
    return url, plain + '\n', plain + '\n', facts
