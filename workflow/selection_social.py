"""Read public artist follower snapshots without fetching videos or credentials."""
import html
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'web/selection-social.json'
INSTAGRAM = {
    'TaylorSwift': 'taylorswift', 'LadyGaga': 'ladygaga', 'Lorde': 'lorde', 'adele': 'adele',
    'TheWeeknd': 'theweeknd', 'rihanna': 'badgalriri', 'KatyPerry': 'katyperry', 'Shakira': 'shakira',
    'beyonce': 'beyonce', 'HKT48': 'official_hkt48', 'OneRepublic': 'onerepublic',
    'kendricklamar': 'kendricklamar', 'OliviaRodrigo': 'oliviarodrigo', 'justinbieber': 'justinbieber',
    'EdSheeran': 'teddysphotos', 'BTS': 'bts.bighitofficial', 'BadBunnyPR': 'badbunnypr',
    'DrakeOfficial': 'champagnepapi', 'brunomars': 'brunomars', 'DuaLipa': 'dualipa',
    'BillieEilish': 'billieeilish', 'ArianaGrande': 'arianagrande', 'BLACKPINK': 'blackpinkofficial',
    'sza': 'sza', 'sabrinacarpenter': 'sabrinacarpenter', 'ChappellRoan': 'chappellroan',
    'LinkinPark': 'linkinpark',
}


def compact_count(text):
    match = re.search(r'([\d,.]+)\s*([KMB])?\s*(?:subscribers|followers)', text, re.I)
    if not match:
        raise ValueError('Public follower count unavailable')
    number = float(match[1].replace(',', ''))
    return round(number * {'': 1, 'K': 1000, 'M': 1000000, 'B': 1000000000}[(match[2] or '').upper()])


def text_values(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from text_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from text_values(child)
    elif isinstance(value, str):
        yield value


def youtube_count(page):
    match = re.search(r'var\s+ytInitialData\s*=\s*', page)
    if not match:
        raise ValueError('Channel header unavailable')
    initial = json.JSONDecoder().raw_decode(page[match.end():])[0]
    for value in text_values(initial.get('header', {})):
        if re.search(r'\d[\d.,]*\s*[KMB]?\s+subscribers', value, re.I):
            return compact_count(value)
    raise ValueError('Channel subscriber count unavailable')


def instagram_count(page):
    for meta in re.findall(r'<meta\b[^>]+>', page, re.I):
        if 'og:description' in meta:
            value = re.search(r'content="([^"]*)"', meta)
            if value:
                return compact_count(html.unescape(value[1]))
    raise ValueError('Instagram follower count unavailable')


def fetch(platform, url):
    result = {'source_url': url, 'checked_at': datetime.now(timezone.utc).isoformat()}
    try:
        response = requests.get(url, params={'hl': 'en'} if platform == 'youtube' else None, timeout=(8, 15))
        response.raise_for_status()
        count = (youtube_count if platform == 'youtube' else instagram_count)(response.text)
        return {**result, 'count': count, 'approximate': True, 'status': 'ready'}
    except (requests.RequestException, ValueError):
        return {**result, 'count': None, 'status': 'unavailable'}


def refresh():
    artists = json.loads((ROOT / 'web/selection-library.json').read_text())['artists']
    data = json.loads(OUTPUT.read_text()) if OUTPUT.exists() else {'artists': {}}
    def save():
        temporary = OUTPUT.with_suffix('.tmp')
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
        temporary.replace(OUTPUT)
    tasks = []
    for artist in artists:
        key = artist['id']
        data['artists'].setdefault(key, {})
        tasks.append((key, 'youtube', f'https://www.youtube.com/@{key}'))
        if INSTAGRAM.get(key):
            tasks.append((key, 'instagram', f'https://www.instagram.com/{INSTAGRAM[key]}/'))
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(fetch, platform, url): (key, platform) for key, platform, url in tasks}
        for future in as_completed(futures):
            key, platform = futures[future]
            result = future.result()
            prior = data['artists'][key].get(platform, {})
            # An unavailable response must not erase a previous successful snapshot.
            if result['count'] is not None or prior.get('count') is None:
                data['artists'][key][platform] = result
            save()
            print(key, platform, result['status'], result['count'], flush=True)


if __name__ == '__main__':
    refresh()
