"""Discover newly uploaded YouTube music MVs and live concerts across official and show channels.

Anti-rate-limit design:
- Optional official YouTube Data API v3 when YOUTUBE_API_KEY is set (zero HTML scraping).
- Otherwise RSS-first incremental polling with cached channel IDs, HTTP ETag/304,
  polite jitter, zero /watch scraping, and automatic 429 circuit-breaking.

Run once: .venv/bin/python -m workflow.selection_discovery
Full channel page scan: .venv/bin/python -m workflow.selection_discovery --full-scan
Daemon (up to 8x/day, 2-3h random intervals with ETag/304 + 429/403 exponential backoff): .venv/bin/python -m workflow.selection_discovery --daemon
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import fcntl
import io
import json
import os
from pathlib import Path
import random
import re
import time
import unicodedata
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET

import requests

from workflow.compliance import is_blocked_artist
from workflow.live.paths import CONCERTS, ROOT, read_json
from workflow.selection_dates import OUTPUT as DATES_OUTPUT
from workflow.selection_library import CHANNELS, NON_SONG, exclusion_reason, text, walk
from workflow.youtube_identity import singles_index, youtube_video_id

OUTPUT = ROOT / 'web' / 'selection-discovery.json'
STATE_DIR = ROOT / 'work' / 'selection_discovery'
KNOWN_CACHE_PATH = STATE_DIR / 'known_cache.json'
CHANNEL_CACHE_PATH = STATE_DIR / 'channel_ids.json'
SCHEDULE_PATH = STATE_DIR / 'schedule.json'
LOCK_PATH = STATE_DIR / 'worker.lock'
SHANGHAI = ZoneInfo('Asia/Shanghai')
MIN_INTERVAL_SECONDS = 2 * 3600
MAX_INTERVAL_SECONDS = 3 * 3600
MAX_RUNS_PER_DAY = 8
MAX_HTML_FETCHES_PER_RUN = 12
RATE_LIMIT_BACKOFF_HOURS = (6.0, 12.0, 24.0)
CONCERT_MIN_SECONDS = 20 * 60
AVERAGE_LIVE_SONG_SECONDS = 240
STATIC_FRAME_DIFF_THRESHOLD = 4.0

THIRD_PARTY_CHANNELS = [
    ('fallontonight', '吉米法伦秀', 'late_night'),
    ('JimmyKimmelLive', '鸡毛秀', 'late_night'),
    ('ColbertLateShow', '扣熊秀', 'late_night'),
    ('LateNightSeth', '赛斯秀', 'late_night'),
    ('GrahamNortonShow', '诺顿秀', 'late_night'),
    ('SaturdayNightLive', 'SNL', 'late_night'),
    ('GRAMMYs', '格莱美', 'award'),
    ('MTV', 'MTV', 'award'),
    ('BRITs', '全英音乐奖 BRITs', 'award'),
    ('nprmusic', 'NPR Tiny Desk', 'live_session'),
    ('THE_FIRSTTAKE', 'THE FIRST TAKE', 'live_session'),
    ('COLORSxSTUDIOS', 'COLORS', 'live_session'),
    ('KEXP', 'KEXP', 'live_session'),
    ('bbcradio1', 'BBC Live Lounge', 'radio_live'),
    ('capitalofficial', 'Capital FM', 'festival'),
    ('Coachella', 'Coachella', 'festival'),
    ('iHeartRadio', 'iHeartRadio', 'festival'),
    ('Billboard', 'Billboard', 'award'),
    ('Vevo', 'Vevo', 'music'),
]

# Dedicated show music playlists (100% pure live performances via playlist Atom RSS).
THIRD_PARTY_PLAYLISTS = [
    ('PLxLsLcpMLqyS2aB60aeg64rW580tASOof', 'kellyclarksonshow', 'Kellyoke', 'music'),
]

# Global reach tiers: 3 = household global megastars; 2 = established mainstream/regional stars;
# 1 = emerging/indie/niche acts.
TIER_3_ARTISTS = {
    'adele', 'ariana grande', 'bad bunny', 'beyonce', 'billie eilish', 'blackpink',
    'bruno mars', 'bts', 'camila cabello', 'chappell roan', 'charli xcx', 'coldplay',
    'doja cat', 'drake', 'dua lipa', 'ed sheeran', 'eminem', 'harry styles',
    'imagine dragons', 'jennie', 'jisoo', 'justin bieber', 'kanye west', 'katy perry',
    'kendrick lamar', 'lady gaga', 'lisa', 'lorde', 'madonna',
    'maroon 5', 'miley cyrus', 'olivia rodrigo', 'onerepublic', 'pink', 'post malone',
    'rihanna', 'rose', 'sabrina carpenter', 'sam smith', 'selena gomez', 'shakira',
    'shawn mendes', 'sia', 'snoop dogg', 'sza', 'taylor swift', 'the weeknd',
    'travis scott',
}
TIER_2_ARTISTS = {
    '2 chainz', 'adam lambert', 'anastacia', 'anderson paak', 'arctic monkeys', 'ashe',
    'beabadoobee', 'benson boone', 'clean bandit', 'cordae', 'don toliver', 'erykah badu',
    'fat joe', 'gracie abrams', 'green day', 'gunna', 'hkt48', 'hozier', 'interpol',
    'jason derulo', 'jungle', 'kacey musgraves', 'kim gordon', 'lana del rey',
    'leona lewis', 'lizzy mcalpine', 'noah kahan', 'olivia dean', 'paramore',
    'patti smith', 'phoebe bridgers', 'raye', 'robyn', 'royal blood', 'rudimental',
    'shaboozey', 't i', 'tate mcrae', 'teddy swims', 'team', 'the 1975', 'tove lo',
    'vince staples', 'willow', 'yung lean',
}

RSS_NS = {
    'atom': 'http://www.w3.org/2005/Atom',
    'yt': 'http://www.youtube.com/xml/schemas/2015',
    'media': 'http://search.yahoo.com/mrss/',
}
CANONICAL_CHANNEL_RE = re.compile(
    r'<link[^>]+rel="canonical"[^>]+href="https://www\.youtube\.com/channel/(UC[^"]+)"'
)
INITIAL_DATA_MARKER = 'var ytInitialData = '
RELATIVE_AGE_RE = re.compile(r'\b(\d+\s+(?:second|minute|hour|day|week|month|year)s?\s+ago)\b', re.I)
ISO_DURATION_RE = re.compile(r'^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$')

NON_MUSIC_VIDEO_RE = re.compile(
    r'(?:'
    r'\b(?:sketch|making(?:\s+of)?|behind(?:\s+the\s+scenes)?|teaser|trailer|preview|promo|announcement|announcing|'
    r'(?:tour|studio|road|rehearsal|recording|writing)\s+diar(?:y|ies)|diaries\s*[-–—|:]|'
    r'tour\s+(?:vlogs?|guides?|recaps?|announcements?|films?\s+trailer)|vlogs?|'
    r'docu(?:mentary|series)|recap|highlights?|episode|ep\.?\s*\d+|'
    r'podcast|interview|reaction|commentary|track\s+by\s+track|listening\s+party|q\s*&\s*a|'
    r'rehearsal|soundcheck|dance\s+practice|choreography\s+video|unboxing|audition|'
    r'visuali[sz]er|lyric(?:s)?(?:\s+video)?|official\s+audio|audio\s+(?:only|version)|'
    r'karaoke|sing[- ]?along|instrumental|backing\s+track|sped\s+up|slowed(?:\s*\+\s*reverb)?|8d\s+audio)\b|'
    r'カラオケ|伴奏|卡拉OK|纯歌词|歌词版|纯音频|'
    r'リリース決定|発売決定|メイキング|ティザー|トレーラー|予告|告知|ガイド|密着|舞台裏|'
    r'ドキュメンタリー|ダイジェスト|インタビュー|振り返り|お知らせ|開催記念|'
    r'비하인드|티저|트레일러|메이킹|스케치|코멘터리|인터뷰|하이라이트|브이로그|'
    r'预告|花絮|幕后|官宣|采访|先导|特辑|巡演日记|导览|练习室|彩排'
    r')',
    re.I,
)
CONCERT_SIGNAL_RE = re.compile(
    r'(?:'
    r'\b(?:live|concert|tour|festival|show|session|unplugged|tiny\s+desk|live\s+lounge|'
    r'performance|stage|stadium|arena|wembley|coachella|glastonbury|lollapalooza|'
    r'halftime|super\s+bowl|mtv|grammys?|vmas?|brits?|snl|bbmas?|apple\s+music\s+live|'
    r'full\s+set)\b|'
    r'【\s*live\s*】|公演|ライブ|コンサート|演唱会|现场'
    r')',
    re.I,
)
THIRD_PARTY_NON_PERF_RE = re.compile(
    r'\b(?:talks|monologue|weekend\s+update|cold\s+open|wins?\b|accepts?|acceptance|speech|'
    r'nominations?|wrap-up|red\s+carpet|custom\s+playlist|speed\s+test|unpopular\s+opinions|'
    r'guesses\s+songs|fast\s+facts|recaps?|challenge|sweaters|takes\s+over|shocks\s+jimmy|'
    r'mind[- ]reading|group\s+chat|cast\s+creates|career\s+highlights|tries|plays|recites|'
    r'how\s+.+\s+uses|thank\s+you\s+notes?|a\s+closer\s+look|interview|podcast|rehearsal|'
    r'ad\s+-\s+snl|essential\s+mix|shares\b|wants\s+to\b|on\s+loving\b|rips\b|summit\b|'
    r'shows\s+off\b|bring\s+back\b|mean\s+tweets|carpool|drops\s+by|visits\b|'
    r'cameo|upset|secret|reveals?|reacts?|remembers?|explains?|confesses?|admits?|'
    r'jokes?|roast)\b',
    re.I,
)
THIRD_PARTY_PERF_RE = {
    'live_session': re.compile(r'tiny\s+desk\s+concert|the\s+first\s+take|colors|kexp|live\s+on\s+kexp', re.I),
    'radio_live': re.compile(r'live\s+lounge', re.I),
    'festival': re.compile(r'live\s+at|full\s+set|jingle\s+bell\s+ball|summertime\s+ball|coachella|music\s+festival|performs?|official\s+video', re.I),
    'late_night': re.compile(
        r'\(live\)\s*-\s*snl|'
        r'^[^|:–-]{2,45}\s+–\s+[^|]{2,70}$|'
        r'\b(?:musical\s+guest|performs?\s+(?:["“]|live\b|on\s+the\b)|sings?\s+["“])',
        re.I,
    ),
    'award': re.compile(r'\b(?:performs?|covers?|tribute|global\s+spin|reimagined|mtv\s+underground)\b', re.I),
    'music': re.compile(r'.+'),
}
DESC_MUSIC_SIGNAL_RE = re.compile(
    r'\b(?:musical\s+guest|performs?\s+["“]|performs?\s+(?:his|her|their)\s+(?:new\s+)?(?:single|song)|live\s+performance\s+of)\b',
    re.I,
)
DESC_TALK_NOISE_RE = re.compile(
    r'\b(?:talks\s+about|discusses\s+(?:his|her|their|the)|opening\s+monologue|a\s+closer\s+look|'
    r'joins\s+(?:seth|jimmy|stephen|graham)|sits\s+down\s+with|chats\s+with)\b',
    re.I,
)
TITLE_SUFFIX_NOISE_RE = re.compile(
    r'\s*[\(\[]\s*(?:official\s+(?:music\s+)?video|music\s+video|official\s+video|video\s+oficial|mv)\s*[\)\]]\s*',
    re.I,
)
LIVE_QUALIFIER_RE = re.compile(r'\s*[\(\[]\s*live\b[^\)\]]*[\)\]]\s*', re.I)
LIVE_TRAILER_RE = re.compile(
    r'\s*(?:\||@|–|—|-)\s*(?:live\b|stage\s+cam\b|full\s+set\b|official\s+live\b|at\s+the\b|\d{4}\s+(?:grammy|vma|vmas|brit|bbma|coachella|lollapalooza)).*$',
    re.I,
)
PERFORMS_QUOTE_RE = re.compile(r'\bperforms?\s+["“‘\']([^"”’\']+)["”’\']', re.I)
YEAR_4DIGIT_RE = re.compile(r'\b(20\d{2})\b')


class RateLimitTriggered(RuntimeError):
    """Stop the current scrape pass cleanly without retrying into a 429 block."""


def extract_initial_data(html):
    if INITIAL_DATA_MARKER not in html:
        raise ValueError('Missing ytInitialData in YouTube channel page')
    return json.JSONDecoder().raw_decode(html.split(INITIAL_DATA_MARKER, 1)[1])[0]


def extract_channel_id(html):
    match = CANONICAL_CHANNEL_RE.search(html)
    return match.group(1) if match else None


def parse_views_count(value):
    if isinstance(value, (int, float)):
        return max(0, int(value))
    raw = str(value or '').strip()
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    match = re.search(r'(\d[\d,.]*)\s*([KMB]|billion|million|thousand)?\s*(?:views?)?', raw, re.I)
    if not match:
        return None
    try:
        number = float(match.group(1).replace(',', ''))
    except ValueError:
        return None
    unit = (match.group(2) or '').lower()
    scale = {'': 1, 'k': 1_000, 'thousand': 1_000, 'm': 1_000_000, 'million': 1_000_000, 'b': 1_000_000_000, 'billion': 1_000_000_000}
    return round(number * scale.get(unit, 1))


def virality_tier(views, published_date, *, reference_date=None):
    """Score traffic burstiness into 3 (viral), 2 (solid), or 1 (low traffic)."""
    if views is None or views < 0:
        return 1
    age_days = 1
    if published_date:
        try:
            ref = datetime.fromisoformat(reference_date).date() if reference_date else datetime.now(SHANGHAI).date()
            pub = datetime.fromisoformat(published_date[:10]).date()
            age_days = max(1, (ref - pub).days)
        except ValueError:
            age_days = 7
    views_per_day = views / age_days
    if views >= 1_000_000 or views_per_day >= 50_000 or (age_days <= 3 and views >= 100_000):
        return 3
    if views >= 150_000 or views_per_day >= 8_000 or (age_days <= 3 and views >= 20_000):
        return 2
    return 1


def parse_rss_entries(xml_text):
    entries = []
    root = ET.fromstring(xml_text)
    for entry in root.findall('atom:entry', RSS_NS):
        video_id = entry.find('yt:videoId', RSS_NS)
        title = entry.find('atom:title', RSS_NS)
        published = entry.find('atom:published', RSS_NS)
        link = entry.find('atom:link', RSS_NS)
        stat = entry.find('media:group/media:community/media:statistics', RSS_NS)
        desc = entry.find('media:group/media:description', RSS_NS)
        href = link.attrib.get('href', '') if link is not None else ''
        if video_id is None or not video_id.text:
            continue
        entries.append({
            'video_id': video_id.text,
            'title': (title.text or '').strip() if title is not None else '',
            'description': (desc.text or '').strip() if desc is not None else '',
            'published_date': published.text[:10] if published is not None and published.text else '',
            'views': parse_views_count(stat.attrib.get('views')) if stat is not None else None,
            'is_short': '/shorts/' in href,
        })
    return entries


def parse_rss_dates(xml_text):
    return {
        entry['video_id']: entry['published_date']
        for entry in parse_rss_entries(xml_text)
        if entry.get('published_date')
    }


def parse_iso_duration(value):
    match = ISO_DURATION_RE.match(str(value or ''))
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    total = hours * 3600 + minutes * 60 + seconds
    if hours:
        label = f'{hours}:{minutes:02d}:{seconds:02d}'
    else:
        label = f'{minutes}:{seconds:02d}'
    return label, total


def parse_uploaded_videos(response):
    """Parse playable uploaded videos, skipping scheduled premieres without duration."""
    videos = []
    seen = set()
    for item in walk(response):
        if 'lockupViewModel' in item:
            video = item['lockupViewModel']
            if video.get('contentType') != 'LOCKUP_CONTENT_TYPE_VIDEO':
                continue
            video_id = video.get('contentId')
            title = video.get('metadata', {}).get('lockupMetadataViewModel', {}).get('title', {}).get('content', '')
            badges = [
                d['thumbnailBadgeViewModel'].get('text', '')
                for d in walk(video.get('contentImage', {}))
                if 'thumbnailBadgeViewModel' in d
            ]
            duration = next((t for t in badges if re.fullmatch(r'\d+(?::\d{2}){1,2}', t)), '')
            meta_texts = [
                d.get('content', '')
                for d in walk(video.get('metadata', {}))
                if isinstance(d.get('content'), str)
            ]
            meta_labels = [
                d.get('accessibilityLabel', '')
                for d in walk(video.get('metadata', {}))
                if isinstance(d.get('accessibilityLabel'), str)
            ]
            age_match = RELATIVE_AGE_RE.search(' '.join(meta_labels + meta_texts))
            published_text = age_match.group(1) if age_match else ''
            views_text = next(
                (t for t in meta_labels if re.search(r'\b\d[\d,.]*\s*(?:[KMB]|billion|million|thousand)?\s*views?\b', t, re.I)),
                '',
            ) or next(
                (t for t in meta_texts if re.fullmatch(r'\d[\d,.]*[KMB]?', t.strip(), re.I)),
                '',
            )
        elif 'videoRenderer' in item:
            video = item['videoRenderer']
            video_id = video.get('videoId')
            title = text(video.get('title', {}))
            duration = text(video.get('lengthText', {}))
            published_text = text(video.get('publishedTimeText', {}))
            views_text = text(video.get('viewCountText', {}))
        else:
            continue
        if not video_id or video_id in seen or not duration or not re.fullmatch(r'\d+(?::\d{2}){1,2}', duration):
            continue
        seen.add(video_id)
        parts = [int(part) for part in duration.split(':')]
        seconds = sum(part * 60 ** i for i, part in enumerate(reversed(parts)))
        videos.append({
            'video_id': video_id,
            'title': title,
            'url': f'https://www.youtube.com/watch?v={video_id}',
            'duration': duration,
            'duration_seconds': seconds,
            'views': parse_views_count(views_text),
            'published_text': published_text,
            'is_song': not bool(NON_SONG.search(title)),
        })
    return videos


def is_music_mv_or_live(video):
    """Keep genuine music MVs, live performances, and full concerts; reject promos/sketches."""
    if exclusion_reason(video):
        return False
    title = video.get('title') or ''
    if NON_MUSIC_VIDEO_RE.search(title):
        return False
    seconds = int(video.get('duration_seconds') or 0)
    if seconds >= CONCERT_MIN_SECONDS and not CONCERT_SIGNAL_RE.search(title):
        return False
    return True


def frame_motion_score(session, video_id, *, timeout=6):
    """Compare YouTube's 3 auto-sampled frames (1/2/3.jpg) to detect static still-image uploads."""
    try:
        from PIL import Image, ImageChops, ImageStat
    except ImportError:
        return None
    frames = []
    for idx in (1, 2, 3):
        try:
            resp = session.get(f'https://i.ytimg.com/vi/{video_id}/{idx}.jpg', timeout=timeout)
            if not getattr(resp, 'ok', False):
                return None
            img = Image.open(io.BytesIO(resp.content)).convert('RGB')
            w, h = img.size
            frames.append(img.crop((0, int(h * 0.15), w, int(h * 0.85))))
        except Exception:
            return None
    diffs = []
    for a, b in ((0, 1), (1, 2), (0, 2)):
        diff = ImageChops.difference(frames[a], frames[b])
        diffs.append(sum(ImageStat.Stat(diff).mean) / 3.0)
    return max(diffs)


def is_static_image_video(session, video_id, *, threshold=STATIC_FRAME_DIFF_THRESHOLD):
    """Return True when a video has no dynamic visuals (e.g. frozen photo / cover art audio)."""
    score = frame_motion_score(session, video_id)
    return score is not None and score < threshold


def is_third_party_music_performance(video, channel_kind, *, handle='', description=''):
    if not is_music_mv_or_live(video):
        return False
    title = video.get('title') or ''
    if THIRD_PARTY_NON_PERF_RE.search(title):
        return False
    if channel_kind == 'late_night':
        seconds = int(video.get('duration_seconds') or 0)
        if seconds and (seconds < 60 or seconds > 480):
            return False
        if description and DESC_TALK_NOISE_RE.search(description):
            return False
    if handle == 'SaturdayNightLive':
        return bool(re.search(r'\(live\)\s*-\s*snl\b', title, re.I))
    pattern = THIRD_PARTY_PERF_RE.get(channel_kind)
    if pattern and pattern.search(title):
        return True
    if channel_kind == 'late_night' and description:
        if DESC_MUSIC_SIGNAL_RE.search(description) and 90 <= int(video.get('duration_seconds') or 0) <= 480:
            return True
    return False


def candidate_title_passes(title, channel_kind, *, handle='', description=''):
    """Pre-check title/description rules from RSS before fetching channel HTML for duration."""
    probe_duration = 240 if channel_kind == 'late_night' else CONCERT_MIN_SECONDS - 1
    probe = {'title': title, 'duration_seconds': probe_duration, 'is_song': not bool(NON_SONG.search(title))}
    if channel_kind == 'official':
        return is_music_mv_or_live(probe)
    return is_third_party_music_performance(probe, channel_kind, handle=handle, description=description)


def extract_third_party_artist(title, fallback):
    clean = re.sub(r'\s*\(live\)\s*-\s*snl\s*$', '', title.strip(), flags=re.I)
    clean = re.sub(r'\s+in\s+the\s+radio\s+1\s+live\s+lounge\s*$', '', clean, flags=re.I)
    clean = re.sub(r'\s*:\s*tiny\s+desk\s+concert\s*$', '', clean, flags=re.I)
    clean = re.sub(r'\s*/\s*THE\s+FIRST\s+TAKE\s*$', '', clean, flags=re.I)
    clean = re.sub(r'\s*\|\s*A\s+COLORS\s+SHOW\s*$', '', clean, flags=re.I)
    clean = re.sub(r'\s*\(Live\s+on\s+KEXP\)\s*$', '', clean, flags=re.I)
    action = re.split(r'\s+(?:performs?|covers?)\s+', clean, maxsplit=1, flags=re.I)
    if len(action) == 2 and 1 <= len(action[0].strip()) <= 60:
        return action[0].strip()
    for sep in (' - ', ' – ', ': '):
        if sep in clean:
            candidate = clean.split(sep, 1)[0].strip()
            if 1 <= len(candidate) <= 50:
                return candidate
    quote_match = re.match(r'^([^"“”‘’|]{2,45}?)\s+[“"‘]', clean)
    if quote_match:
        return quote_match.group(1).strip()
    paren_match = re.search(r'\(([^()]{2,40})\)\s*\|', clean)
    if paren_match:
        return paren_match.group(1).strip()
    if 1 <= len(clean) <= 45 and '|' not in clean:
        return clean
    return fallback


def artist_popularity_tier(artist, title='', *, social=None):
    """Classify global influence into 3 (megastar), 2 (mainstream), or 1 (indie/niche)."""
    haystack = ' '.join(filter(None, [_clean_token(artist), _clean_token(title)]))
    best = 1
    for name in TIER_3_ARTISTS:
        if re.search(rf'(?:^|\s){re.escape(name)}(?:\s|$)', haystack):
            return 3
    for name in TIER_2_ARTISTS:
        if re.search(rf'(?:^|\s){re.escape(name)}(?:\s|$)', haystack):
            best = max(best, 2)
    if social and artist:
        for row in social.values():
            yt = (row.get('youtube') or {}).get('count') or 0
            ig = (row.get('instagram') or {}).get('count') or 0
            if yt >= 20_000_000 or ig >= 30_000_000:
                tier = 3
            elif yt >= 3_000_000 or ig >= 5_000_000:
                tier = 2
            else:
                tier = 1
            if _clean_token(artist) == _clean_token(row.get('name', '')):
                best = max(best, tier)
    return best


def count_chapters_from_html(html):
    if INITIAL_DATA_MARKER not in html:
        return 0
    try:
        initial = extract_initial_data(html)
    except ValueError:
        return 0
    chapters = [d for d in walk(initial) if 'chapterRenderer' in d or 'macroMarkersListItemRenderer' in d]
    return len(chapters)


def estimate_song_count(video):
    seconds = int(video.get('duration_seconds') or 0)
    title = video.get('title') or ''
    if seconds < CONCERT_MIN_SECONDS or not CONCERT_SIGNAL_RE.search(title):
        return 1
    return max(2, round(seconds / AVERAGE_LIVE_SONG_SECONDS))


def _ascii_fold(value):
    decomposed = unicodedata.normalize('NFKD', value or '')
    return ''.join(ch for ch in decomposed if not unicodedata.combining(ch))


def _clean_token(value):
    folded = _ascii_fold(value).casefold()
    return re.sub(r'[^a-z0-9\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+', ' ', folded).strip()


def normalize_work_key(artist, title):
    clean_artist = _clean_token(artist)
    clean_title = TITLE_SUFFIX_NOISE_RE.sub(' ', title or '')
    if clean_artist and clean_title.casefold().startswith(clean_artist + ' - '):
        clean_title = clean_title[len(clean_artist) + 3:]
    elif ' - ' in clean_title:
        prefix, rest = clean_title.split(' - ', 1)
        if clean_artist and clean_artist in _clean_token(prefix):
            clean_title = rest
    clean_title = _clean_token(clean_title)
    if not clean_artist or not clean_title:
        return None
    return (clean_artist, clean_title)


def _split_artist_variants(artist):
    """Return full normalized artist plus primary individual artist tokens for collab/Grammy tracks."""
    raw = str(artist or '').strip()
    if not raw:
        return []
    out = []
    full = _clean_token(raw)
    if full:
        out.append(full)
    parts = re.split(r'\s*(?:&|feat\.?|ft\.?|,|\bx\b|\bwith\b|\band\b)\s*', raw, flags=re.I)
    for part in parts[:3]:
        tok = _clean_token(part)
        if tok and len(tok) >= 2 and tok not in out:
            out.append(tok)
    return out


def _split_song_variants(title):
    """Return full core title plus individual medley segments split on `/`."""
    raw = str(title or '').strip()
    if not raw:
        return []
    out = []
    full = _clean_token(raw)
    if full:
        out.append(full)
    if '/' in raw:
        for seg in raw.split('/'):
            tok = _clean_token(seg)
            if tok and len(tok) >= 3 and tok not in out:
                out.append(tok)
    return out


def normalize_live_song_key(artist, title, year=''):
    """Extract (primary_artist, core_song_title, year) for matching finished concert tracks."""
    clean_artist = _clean_token(artist)
    raw = TITLE_SUFFIX_NOISE_RE.sub(' ', title or '')
    m_perf = PERFORMS_QUOTE_RE.search(raw)
    if m_perf:
        raw = m_perf.group(1)
    else:
        raw = LIVE_QUALIFIER_RE.sub(' ', raw)
        raw = LIVE_TRAILER_RE.sub(' ', raw)
        if ' - ' in raw:
            prefix, rest = raw.split(' - ', 1)
            if not clean_artist or clean_artist in _clean_token(prefix):
                raw = rest
    core = _clean_token(raw)
    if not clean_artist or not core:
        return None
    return (clean_artist, core, str(year or ''))


def _record_youtube_ids(record):
    if not isinstance(record, dict):
        return []
    values = [record.get(key) for key in ('url', 'source_url', 'youtube_url', 'original_url')]
    source = record.get('source')
    values.append(source.get('url') if isinstance(source, dict) else source)
    explicit = record.get('youtube_id') or record.get('video_id')
    if isinstance(explicit, str) and re.fullmatch(r'[\w-]{11}', explicit, re.ASCII):
        values.insert(0, 'https://youtu.be/' + explicit)
    return [identity for identity in (youtube_video_id(value) for value in values) if identity]


def _scan_song_json_cached(*, concerts_dir=CONCERTS, cache_path=KNOWN_CACHE_PATH):
    """Incrementally index YouTube IDs and work keys from all concert/single song.json files."""
    if not concerts_dir.exists():
        return set(), set()
    cache = read_json(cache_path, {'files': {}})
    old_files = cache.get('files', {}) if isinstance(cache, dict) else {}
    new_files = {}
    ids, keys = set(), set()
    for song_json in concerts_dir.glob('*/songs/*/song.json'):
        try:
            mtime = song_json.stat().st_mtime_ns
        except OSError:
            continue
        key = str(song_json)
        cached = old_files.get(key)
        if isinstance(cached, dict) and cached.get('mtime') == mtime:
            entry = cached
        else:
            data = read_json(song_json, {})
            row_ids = _record_youtube_ids(data)
            work = normalize_work_key(data.get('artist'), data.get('title'))
            entry = {
                'mtime': mtime,
                'ids': row_ids,
                'work': list(work) if work else None,
            }
        new_files[key] = entry
        ids.update(entry.get('ids', []))
        if entry.get('work'):
            keys.add(tuple(entry['work']))
    if cache_path is not None and new_files != old_files:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix('.tmp')
        tmp.write_text(json.dumps({'files': new_files}, ensure_ascii=False) + '\n')
        tmp.replace(cache_path)
    return ids, keys


def known_production_state(*, root=ROOT, concerts_dir=CONCERTS, cache_path=KNOWN_CACHE_PATH):
    """Collect all YouTube IDs, single work keys, and finished concert song keys."""
    ids = set(singles_index(include_selection=True)) if concerts_dir == CONCERTS else set()
    keys = set()
    concert_song_keys = set()

    library = read_json(root / 'web' / 'selection-library.json', {})
    for artist in library.get('artists', []):
        for video in artist.get('videos', []):
            if video.get('video_id'):
                ids.add(video['video_id'])

    storage_cfg = read_json(root / 'external_storage.json', {})
    storage_root = Path(storage_cfg['root']) if storage_cfg.get('root') else None
    queue_files = []
    if storage_root and storage_root.exists():
        queue_files.append(storage_root / 'selection-downloads' / '_queue' / 'queue.json')
        concert_dl = storage_root / 'concert-downloads'
        if concert_dl.exists():
            queue_files.extend(concert_dl.glob('*/_queue/queue.json'))
    for folder_name in ('posts', 'work'):
        base = root / folder_name
        if base.exists():
            queue_files.extend(base.glob('*/queue.json'))

    for qfile in queue_files:
        data = read_json(qfile, None)
        rows = data.get('items', []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        for row in rows:
            if not isinstance(row, dict):
                continue
            ids.update(_record_youtube_ids(row))
            work = normalize_work_key(row.get('artist'), row.get('title'))
            if work:
                keys.add(work)
        if isinstance(data, dict):
            ids.update(_record_youtube_ids(data))

    if concerts_dir.exists():
        for folder in concerts_dir.iterdir():
            if not folder.is_dir():
                continue
            info = read_json(folder / 'concert.json', {})
            ids.update(_record_youtube_ids(info))
            is_single_bucket = (
                folder.name in ('singles', 'selection_singles')
                or folder.name.startswith('disc_')
                or info.get('input_kind') == 'single'
            )
            concert_years = set()
            if str(info.get('date') or '')[:4].isdigit():
                y0 = int(str(info.get('date'))[:4])
                concert_years.update({str(y0), str(y0 + 1)})
            for m_yr in YEAR_4DIGIT_RE.findall(f"{folder.name} {info.get('title') or ''}"):
                concert_years.add(m_yr)
            setlist = read_json(folder / 'setlist.json', {})
            sl_items = setlist.get('items', [])
            concert_has_any_covered = False
            if not is_single_bucket and len([x for x in sl_items if x.get('kind', 'song') == 'song']) >= 2:
                for it_chk in sl_items:
                    if it_chk.get('kind', 'song') != 'song':
                        continue
                    sd_chk = folder / 'songs' / str(it_chk.get('name') or '')
                    if (
                        (sd_chk / 'post' / 'publish.json').exists()
                        or (sd_chk / 'products' / 'bilibili-4k60.mp4').exists()
                        or (sd_chk / 'products' / 'douyin-1080p60.mp4').exists()
                        or it_chk.get('current_batch')
                    ):
                        concert_has_any_covered = True
                        break
                    bu_chk = read_json(sd_chk / 'post' / 'bili_upload.json', {})
                    if isinstance(bu_chk, dict) and bu_chk.get('视频文件') and Path(str(bu_chk['视频文件'])).exists():
                        concert_has_any_covered = True
                        break
            for item in sl_items:
                ids.update(_record_youtube_ids(item))
                item_artist = item.get('artist') or info.get('artist')
                if is_single_bucket:
                    work = normalize_work_key(item_artist, item.get('title'))
                    if work:
                        keys.add(work)
                else:
                    sdir = folder / 'songs' / str(item.get('name') or '')
                    song_covered = concert_has_any_covered or (
                        (sdir / 'post' / 'publish.json').exists()
                        or (sdir / 'products' / 'bilibili-4k60.mp4').exists()
                        or (sdir / 'products' / 'douyin-1080p60.mp4').exists()
                        or bool(item.get('current_batch'))
                    )
                    if not song_covered:
                        bu_item = read_json(sdir / 'post' / 'bili_upload.json', {})
                        song_covered = bool(isinstance(bu_item, dict) and bu_item.get('视频文件') and Path(str(bu_item['视频文件'])).exists())
                    if concert_years and item.get('kind', 'song') == 'song' and song_covered:
                        a_raw = item_artist
                        t_raw = item.get('title')
                        if (not a_raw or str(a_raw).strip().lower() == 'various artists') and (sdir / 'song.json').is_file():
                            sj = read_json(sdir / 'song.json', {}) or {}
                            a_raw = sj.get('artist') or a_raw
                            t_raw = sj.get('title') or t_raw
                        for a_tok in _split_artist_variants(a_raw):
                            for s_tok in _split_song_variants(t_raw):
                                for yr in concert_years:
                                    concert_song_keys.add((a_tok, s_tok, yr))

    song_ids, song_keys = _scan_song_json_cached(concerts_dir=concerts_dir, cache_path=cache_path)
    ids.update(song_ids)
    keys.update(song_keys)
    return ids, keys, concert_song_keys


def approx_date_from_text(published_text, now=None):
    if not published_text:
        return ''
    match = re.search(r'(\d+)\s+(year|month|week|day|hour|minute|second)s?\s+ago', published_text.strip(), re.I)
    if not match:
        return ''
    count = int(match.group(1))
    unit = match.group(2).lower()
    delta_days = {'year': 365, 'month': 30, 'week': 7, 'day': 1, 'hour': 0, 'minute': 0, 'second': 0}[unit] * count
    ref = (now or datetime.now(SHANGHAI)).date()
    return (ref - timedelta(days=delta_days)).isoformat()


def _age_is_beyond_window(published_text, days):
    if not published_text:
        return False
    match = re.match(r'(\d+)\s+(year|month|week|day|hour|minute|second)s?\s+ago', published_text.strip(), re.I)
    if not match:
        return False
    count = int(match.group(1))
    unit = match.group(2).lower()
    approx_days = {'year': 365, 'month': 30, 'week': 7, 'day': 1, 'hour': 0, 'minute': 0, 'second': 0}[unit] * count
    return approx_days > days + 15


def _polite_get(session, url, *, params=None, headers=None, timeout=25, jitter=(0.5, 1.3)):
    time.sleep(random.uniform(*jitter))
    response = session.get(url, params=params, headers=headers, timeout=timeout)
    if response.status_code in (429, 403):
        raise RateLimitTriggered(f'HTTP {response.status_code} from {url}')
    return response


def _build_item(video, *, artist_name, handle, source_label, channel_kind, pub_date):
    resolved_artist = (
        artist_name
        if channel_kind == 'official'
        else extract_third_party_artist(video['title'], artist_name)
    )
    views = video.get('views')
    return {
        'video_id': video['video_id'],
        'artist': resolved_artist,
        'artist_id': handle,
        'source': source_label,
        'popularity': artist_popularity_tier(resolved_artist, video['title']),
        'virality': virality_tier(views, pub_date),
        'views': views,
        'title': video['title'],
        'url': video['url'],
        'duration': video['duration'],
        'duration_seconds': video['duration_seconds'],
        'song_count': estimate_song_count(video),
        'published_date': pub_date,
    }


def fetch_channel_via_api(
    session,
    api_key,
    channel,
    *,
    channel_id,
    source_label,
    channel_kind,
    cutoff_date,
):
    """Official YouTube Data API v3 fetch (zero HTML scraping)."""
    handle, artist_name = channel
    if not channel_id or not channel_id.startswith('UC'):
        return []
    uploads_playlist = 'UU' + channel_id[2:]
    pl_resp = session.get(
        'https://www.googleapis.com/youtube/v3/playlistItems',
        params={'part': 'snippet,contentDetails', 'playlistId': uploads_playlist, 'maxResults': 25, 'key': api_key},
        timeout=20,
    )
    if pl_resp.status_code == 429:
        raise RateLimitTriggered('YouTube Data API quota/rate limit')
    pl_resp.raise_for_status()
    entries = []
    for row in pl_resp.json().get('items', []):
        vid = row.get('contentDetails', {}).get('videoId')
        snippet = row.get('snippet', {})
        pub_date = (row.get('contentDetails', {}).get('videoPublishedAt') or snippet.get('publishedAt') or '')[:10]
        if vid and (not cutoff_date or pub_date >= cutoff_date):
            entries.append((vid, snippet.get('title', ''), pub_date))
    if not entries:
        return []
    vid_resp = session.get(
        'https://www.googleapis.com/youtube/v3/videos',
        params={'part': 'contentDetails,snippet,statistics', 'id': ','.join(v[0] for v in entries), 'key': api_key},
        timeout=20,
    )
    vid_resp.raise_for_status()
    meta_by_id = {row['id']: row for row in vid_resp.json().get('items', [])}
    discovered = []
    for vid, title, pub_date in entries:
        meta = meta_by_id.get(vid)
        if not meta:
            continue
        parsed = parse_iso_duration(meta.get('contentDetails', {}).get('duration'))
        if not parsed:
            continue
        duration_label, seconds = parsed
        video = {
            'video_id': vid,
            'title': meta.get('snippet', {}).get('title') or title,
            'url': f'https://www.youtube.com/watch?v={vid}',
            'duration': duration_label,
            'duration_seconds': seconds,
            'views': parse_views_count(meta.get('statistics', {}).get('viewCount')),
            'is_song': not bool(NON_SONG.search(title)),
        }
        ok = (
            is_music_mv_or_live(video)
            if channel_kind == 'official'
            else is_third_party_music_performance(video, channel_kind, handle=handle)
        )
        if ok:
            discovered.append(
                _build_item(
                    video,
                    artist_name=artist_name,
                    handle=handle,
                    source_label=source_label,
                    channel_kind=channel_kind,
                    pub_date=pub_date,
                )
            )
    return discovered


def fetch_channel_rss_first(
    session,
    channel,
    *,
    channel_cache,
    source_label,
    channel_kind,
    cached_dates,
    cutoff_date,
    days,
    known_ids,
    seen_ids,
    full_scan=False,
    refresh_views=False,
    skip_html=False,
):
    """Check lightweight RSS with ETag/304 first; only hit @handle/videos when needed."""
    handle, artist_name = channel
    entry = channel_cache.setdefault(handle, {})
    channel_id = entry.get('channel_id')
    videos_html = None

    if not channel_id:
        page = _polite_get(session, f'https://www.youtube.com/@{handle}/videos', params={'hl': 'en'}, jitter=(0.8, 1.8))
        page.raise_for_status()
        videos_html = page.text
        channel_id = extract_channel_id(videos_html)
        if channel_id:
            entry['channel_id'] = channel_id

    rss_dates = {}
    rss_views = {}
    rss_descs = {}
    rss_has_candidate = False
    rss_modified = True
    if channel_id:
        headers = {}
        if not full_scan and not refresh_views:
            if entry.get('etag'):
                headers['If-None-Match'] = entry['etag']
            if entry.get('last_modified'):
                headers['If-Modified-Since'] = entry['last_modified']
        rss_resp = _polite_get(
            session,
            f'https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}',
            headers=headers,
            jitter=(0.45, 1.25),
        )
        if rss_resp.status_code == 304:
            rss_modified = False
        elif rss_resp.ok:
            if rss_resp.headers.get('ETag'):
                entry['etag'] = rss_resp.headers['ETag']
            if rss_resp.headers.get('Last-Modified'):
                entry['last_modified'] = rss_resp.headers['Last-Modified']
            rss_entries = parse_rss_entries(rss_resp.text)
            for row in rss_entries:
                vid = row['video_id']
                if row['published_date']:
                    rss_dates[vid] = row['published_date']
                if row.get('views') is not None:
                    rss_views[vid] = row['views']
                if row.get('description'):
                    rss_descs[vid] = row['description']
                if (
                    not row['is_short']
                    and vid not in known_ids
                    and vid not in seen_ids
                    and (not cutoff_date or not row['published_date'] or row['published_date'] >= cutoff_date)
                    and candidate_title_passes(
                        row['title'],
                        channel_kind,
                        handle=handle,
                        description=row.get('description', ''),
                    )
                ):
                    rss_has_candidate = True

    should_scan_late_night = channel_kind == 'late_night' and rss_modified
    if not full_scan and channel_id and (skip_html or not rss_modified or (not rss_has_candidate and not should_scan_late_night)):
        return [], rss_views

    if videos_html is None:
        page = _polite_get(session, f'https://www.youtube.com/@{handle}/videos', params={'hl': 'en'}, jitter=(1.5, 3.2))
        page.raise_for_status()
        videos_html = page.text

    candidates = parse_uploaded_videos(extract_initial_data(videos_html))[:25]
    if full_scan and channel_kind == 'official':
        streams_page = _polite_get(session, f'https://www.youtube.com/@{handle}/streams', params={'hl': 'en'}, jitter=(1.5, 3.2))
        if streams_page.ok and INITIAL_DATA_MARKER in streams_page.text:
            seen = {video['video_id'] for video in candidates}
            for video in parse_uploaded_videos(extract_initial_data(streams_page.text))[:10]:
                if video['video_id'] not in seen:
                    seen.add(video['video_id'])
                    candidates.append(video)

    stats = dict(rss_views)
    for video in candidates:
        if video.get('views') is not None:
            stats[video['video_id']] = max(stats.get(video['video_id']) or 0, video['views'])

    discovered = []
    for video in candidates:
        vid = video['video_id']
        ok = (
            is_music_mv_or_live(video)
            if channel_kind == 'official'
            else is_third_party_music_performance(
                video,
                channel_kind,
                handle=handle,
                description=rss_descs.get(vid, ''),
            )
        )
        if not ok:
            continue
        if _age_is_beyond_window(video.get('published_text', ''), days):
            continue
        if stats.get(vid) is not None and video.get('views') is None:
            video['views'] = stats[vid]
        pub_date = (
            rss_dates.get(vid)
            or cached_dates.get(vid, {}).get('date')
            or approx_date_from_text(video.get('published_text', ''))
        )
        if not pub_date or (cutoff_date and pub_date < cutoff_date):
            continue
        discovered.append(
            _build_item(
                video,
                artist_name=artist_name,
                handle=handle,
                source_label=source_label,
                channel_kind=channel_kind,
                pub_date=pub_date,
            )
        )
    return discovered, stats


def fetch_playlist_rss(
    session,
    playlist_id,
    *,
    handle,
    source_label,
    channel_kind,
    channel_cache,
    cutoff_date,
    known_ids,
    seen_ids,
    full_scan=False,
):
    """Fetch dedicated show music playlists directly via playlist Atom RSS."""
    cache_key = f'playlist:{playlist_id}'
    entry = channel_cache.setdefault(cache_key, {})
    headers = {}
    if not full_scan:
        if entry.get('etag'):
            headers['If-None-Match'] = entry['etag']
        if entry.get('last_modified'):
            headers['If-Modified-Since'] = entry['last_modified']
    resp = _polite_get(
        session,
        f'https://www.youtube.com/feeds/videos.xml?playlist_id={playlist_id}',
        headers=headers,
        jitter=(0.25, 0.7),
    )
    if resp.status_code == 304 or not resp.ok:
        return [], {}
    if resp.headers.get('ETag'):
        entry['etag'] = resp.headers['ETag']
    if resp.headers.get('Last-Modified'):
        entry['last_modified'] = resp.headers['Last-Modified']

    entries = parse_rss_entries(resp.text)
    stats = {row['video_id']: row['views'] for row in entries if row.get('views') is not None}
    new_entries = [
        row for row in entries
        if not row['is_short']
        and row['video_id'] not in known_ids
        and row['video_id'] not in seen_ids
        and (not cutoff_date or not row['published_date'] or row['published_date'] >= cutoff_date)
        and candidate_title_passes(row['title'], channel_kind, handle=handle, description=row.get('description', ''))
    ]
    if not new_entries:
        return [], stats

    page = _polite_get(session, f'https://www.youtube.com/playlist?list={playlist_id}', params={'hl': 'en'}, jitter=(0.8, 1.6))
    durations = {}
    if page.ok and INITIAL_DATA_MARKER in page.text:
        for video in parse_uploaded_videos(extract_initial_data(page.text)):
            durations[video['video_id']] = video

    discovered = []
    for row in new_entries:
        vid = row['video_id']
        pl_video = durations.get(vid)
        video = {
            'video_id': vid,
            'title': row['title'],
            'url': f'https://www.youtube.com/watch?v={vid}',
            'duration': pl_video['duration'] if pl_video else '3:30',
            'duration_seconds': pl_video['duration_seconds'] if pl_video else 210,
            'views': stats.get(vid),
            'is_song': True,
        }
        if is_third_party_music_performance(video, channel_kind, handle=handle, description=row.get('description', '')):
            discovered.append(
                _build_item(
                    video,
                    artist_name=source_label,
                    handle=handle,
                    source_label=source_label,
                    channel_kind=channel_kind,
                    pub_date=row['published_date'],
                )
            )
    return discovered, stats


def day_converted_count(items):
    return sum(max(1, int(item.get('song_count') or 1)) for item in items)


def day_tier_counts(items):
    counts = {'3': 0, '2': 0, '1': 0}
    for item in items:
        tier = str(int(item.get('popularity') or artist_popularity_tier(item.get('artist'), item.get('title'))))
        counts[tier if tier in counts else '1'] += max(1, int(item.get('song_count') or 1))
    return counts


def matches_covered_concert_live(item, concert_song_keys):
    """Return True if a live-performance item overlaps an already-covered full concert song."""
    if not concert_song_keys:
        return False
    title = str(item.get('title') or '')
    if not CONCERT_SIGNAL_RE.search(title):
        return False
    years = set()
    pub_yr = str(item.get('published_date') or '')[:4]
    if pub_yr.isdigit():
        years.add(pub_yr)
    for m_yr in YEAR_4DIGIT_RE.findall(title):
        years.add(m_yr)
    if not years:
        return False
    artist_variants = _split_artist_variants(item.get('artist'))
    if not artist_variants:
        return False
    raw = TITLE_SUFFIX_NOISE_RE.sub(' ', title)
    m_perf = PERFORMS_QUOTE_RE.search(raw)
    if m_perf:
        core_raw = m_perf.group(1)
    else:
        core_raw = LIVE_TRAILER_RE.sub(' ', LIVE_QUALIFIER_RE.sub(' ', raw))
        if ' - ' in core_raw:
            prefix, rest = core_raw.split(' - ', 1)
            p_tok = _clean_token(prefix)
            if any(a in p_tok for a in artist_variants):
                core_raw = rest
    song_variants = _split_song_variants(core_raw)
    for a_tok in artist_variants:
        for s_tok in song_variants:
            for yr in years:
                if (a_tok, s_tok, yr) in concert_song_keys:
                    return True
    return False


_matches_finished_concert_song = matches_covered_concert_live


def _refresh_existing_virality(days_by_date, refresh_stats, *, discovery_date, updated_at):
    """Roll updated view counts onto already-discovered items; promote tier-ups to current batch."""
    if not refresh_stats:
        return []
    promoted = []
    reference_date = discovery_date[:10]
    for date_key, items in list(days_by_date.items()):
        remaining = []
        for item in items:
            vid = item.get('video_id')
            latest_views = refresh_stats.get(vid)
            if latest_views is None:
                remaining.append(item)
                continue
            prev_views = item.get('views')
            merged_views = max(prev_views or 0, int(latest_views))
            old_viral = int(item.get('virality') or virality_tier(prev_views, item.get('published_date'), reference_date=reference_date))
            new_viral = max(old_viral, virality_tier(merged_views, item.get('published_date'), reference_date=reference_date))
            updated_item = {
                **item,
                'views': merged_views,
                'virality': new_viral,
                'views_updated_at': updated_at,
            }
            if new_viral > old_viral:
                updated_item['virality_prev'] = old_viral
                updated_item['virality_upgraded_at'] = updated_at
                if date_key != discovery_date:
                    promoted.append(updated_item)
                    continue
            remaining.append(updated_item)
        days_by_date[date_key] = remaining
    return promoted


def merge_discovery_snapshot(
    existing,
    new_items,
    *,
    discovery_date,
    known_ids,
    known_keys=None,
    concert_song_keys=None,
    refresh_stats=None,
    updated_at,
    reset_current_date=False,
):
    known_keys = known_keys or set()
    concert_song_keys = concert_song_keys or set()
    days_by_date = {
        row['date']: list(row.get('items', []))
        for row in existing.get('days', [])
        if row.get('date')
    }
    if reset_current_date:
        day_prefix = discovery_date[:10]
        for key in [k for k in days_by_date if k == discovery_date or k.startswith(day_prefix)]:
            days_by_date.pop(key, None)

    if concert_song_keys:
        for dk in list(days_by_date):
            days_by_date[dk] = [
                it for it in days_by_date[dk]
                if not matches_covered_concert_live(it, concert_song_keys)
            ]

    promoted = _refresh_existing_virality(
        days_by_date,
        refresh_stats,
        discovery_date=discovery_date,
        updated_at=updated_at,
    )

    seen_ids = set() if reset_current_date else set(existing.get('seen_video_ids', []))
    for items in days_by_date.values():
        for item in items:
            if item.get('video_id'):
                seen_ids.add(item['video_id'])

    seen_keys = set()
    for items in days_by_date.values():
        for item in items:
            work = normalize_work_key(item.get('artist'), item.get('title'))
            if work:
                seen_keys.add(work)

    current_items = list(days_by_date.get(discovery_date, [])) + promoted
    for item in new_items:
        vid = item['video_id']
        if vid in known_ids or vid in seen_ids:
            continue
        if is_blocked_artist(item.get('artist'), item.get('title')):
            continue
        work = normalize_work_key(item.get('artist'), item.get('title'))
        if work and (work in known_keys or work in seen_keys):
            continue
        if _matches_finished_concert_song(item, concert_song_keys):
            continue
        item_with_stamp = {
            **item,
            'source': item.get('source') or '官方频道',
            'popularity': int(item.get('popularity') or artist_popularity_tier(item.get('artist'), item.get('title'))),
            'virality': int(item.get('virality') or virality_tier(item.get('views'), item.get('published_date'), reference_date=discovery_date)),
            'discovered_at': item.get('discovered_at') or updated_at,
        }
        current_items.append(item_with_stamp)
        seen_ids.add(vid)
        if work:
            seen_keys.add(work)

    days_by_date[discovery_date] = sorted(
        current_items,
        key=lambda row: (
            row.get('published_date', ''),
            int(row.get('popularity') or artist_popularity_tier(row.get('artist'), row.get('title'))),
            int(row.get('virality') or virality_tier(row.get('views'), row.get('published_date'), reference_date=discovery_date)),
            row.get('artist', ''),
            row.get('title', ''),
        ),
        reverse=True,
    )
    days = [
        {
            'date': date,
            'updated_at': max((it.get('discovered_at', '') for it in items), default=updated_at),
            'count': day_converted_count(items),
            'tier_counts': day_tier_counts(items),
            'items': items,
        }
        for date, items in sorted(days_by_date.items(), key=lambda pair: pair[0], reverse=True)
        if items
    ]
    return {
        'updated_at': updated_at,
        'seen_video_ids': sorted(seen_ids),
        'days': days,
    }


def _youtube_api_key():
    key = os.environ.get('YOUTUBE_API_KEY', '').strip()
    if key:
        return key
    env_file = ROOT / '.env'
    if env_file.is_file():
        for line in env_file.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith('YOUTUBE_API_KEY='):
                return stripped.split('=', 1)[1].strip().strip('"\'')
    return ''


def _save_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


def discover(*, days=90, discovery_date=None, output=OUTPUT, dry_run=False, reset_current_date=False, full_scan=False):
    now = datetime.now(SHANGHAI)
    discovery_date = discovery_date or now.strftime('%Y-%m-%d %H:%M')
    cutoff_date = (datetime.fromisoformat(discovery_date[:10]).date() - timedelta(days=days)).isoformat()
    cached_dates = read_json(DATES_OUTPUT, {}).get('videos', {})
    known_ids, known_keys, concert_song_keys = known_production_state()
    existing = read_json(output, {'days': [], 'seen_video_ids': []})
    seen_ids = set() if reset_current_date else set(existing.get('seen_video_ids', []))
    channel_cache = read_json(CHANNEL_CACHE_PATH, {})
    if not isinstance(channel_cache, dict):
        channel_cache = {}
    api_key = _youtube_api_key()

    targets = [
        ((handle, artist), '官方频道', 'official')
        for handle, artist in CHANNELS
    ] + [
        ((handle, label), label, kind)
        for handle, label, kind in THIRD_PARTY_CHANNELS
    ]

    recent_cutoff = (now.date() - timedelta(days=7)).isoformat()
    channels_needing_view_refresh = {
        item.get('artist_id')
        for day in existing.get('days', [])
        for item in day.get('items', [])
        if item.get('artist_id')
        and int(item.get('virality') or 1) < 3
        and (item.get('published_date') or '') >= recent_cutoff
    }

    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
        'Accept-Language': 'en-US,en;q=0.9',
    })
    random.shuffle(targets)
    all_items = []
    rolling_stats = {}
    rate_limited = False
    html_fetches = 0
    for channel, source_label, channel_kind in targets:
        handle = channel[0]
        try:
            if api_key and channel_cache.get(handle, {}).get('channel_id'):
                batch = fetch_channel_via_api(
                    session,
                    api_key,
                    channel,
                    channel_id=channel_cache[handle]['channel_id'],
                    source_label=source_label,
                    channel_kind=channel_kind,
                    cutoff_date=cutoff_date,
                )
                for row in batch:
                    if row.get('views') is not None:
                        rolling_stats[row['video_id']] = row['views']
            else:
                had_cid = bool(channel_cache.get(handle, {}).get('channel_id'))
                if not full_scan and not had_cid and html_fetches >= MAX_HTML_FETCHES_PER_RUN:
                    continue
                batch, channel_stats = fetch_channel_rss_first(
                    session,
                    channel,
                    channel_cache=channel_cache,
                    source_label=source_label,
                    channel_kind=channel_kind,
                    cached_dates=cached_dates,
                    cutoff_date=cutoff_date,
                    days=days,
                    known_ids=known_ids,
                    seen_ids=seen_ids,
                    full_scan=full_scan,
                    refresh_views=(handle in channels_needing_view_refresh),
                    skip_html=(not full_scan and html_fetches >= MAX_HTML_FETCHES_PER_RUN),
                )
                if batch or not had_cid:
                    html_fetches += 1
                for vid, cnt in channel_stats.items():
                    if cnt is not None:
                        rolling_stats[vid] = max(rolling_stats.get(vid) or 0, cnt)
            all_items.extend(batch)
        except RateLimitTriggered as error:
            rate_limited = True
            print(f'Rate limit detected ({error}); stopping further requests for this run.', flush=True)
            break
        except (requests.RequestException, ValueError, ET.ParseError) as error:
            print(f'{handle}: skipped after {type(error).__name__}: {error}', flush=True)

    for playlist_id, handle, source_label, channel_kind in THIRD_PARTY_PLAYLISTS:
        try:
            batch, pl_stats = fetch_playlist_rss(
                session,
                playlist_id,
                handle=handle,
                source_label=source_label,
                channel_kind=channel_kind,
                channel_cache=channel_cache,
                cutoff_date=cutoff_date,
                known_ids=known_ids,
                seen_ids=seen_ids,
                full_scan=full_scan,
            )
            for vid, cnt in pl_stats.items():
                if cnt is not None:
                    rolling_stats[vid] = max(rolling_stats.get(vid) or 0, cnt)
            all_items.extend(batch)
        except RateLimitTriggered as error:
            print(f'Rate limit detected ({error}); stopping playlist requests for this run.', flush=True)
            break
        except (requests.RequestException, ValueError, ET.ParseError) as error:
            print(f'playlist {playlist_id}: skipped after {type(error).__name__}: {error}', flush=True)

    dynamic_items = []
    static_rejected = []
    for item in all_items:
        vid = item.get('video_id')
        if vid and vid not in seen_ids and vid not in known_ids and is_static_image_video(session, vid):
            static_rejected.append(vid)
            print(f'Static still-image video skipped: {vid} | {item.get("title")}', flush=True)
            continue
        dynamic_items.append(item)

    if static_rejected:
        existing_seen = list(existing.get('seen_video_ids', []))
        existing_seen_set = set(existing_seen)
        for vid in static_rejected:
            if vid not in existing_seen_set:
                existing_seen.append(vid)
                existing_seen_set.add(vid)
        existing = {**existing, 'seen_video_ids': existing_seen}

    snapshot = merge_discovery_snapshot(
        existing,
        dynamic_items,
        discovery_date=discovery_date,
        known_ids=known_ids,
        known_keys=known_keys,
        concert_song_keys=concert_song_keys,
        refresh_stats=rolling_stats,
        updated_at=now.isoformat(timespec='seconds'),
        reset_current_date=reset_current_date,
    )
    if rate_limited:
        snapshot['rate_limited'] = True
    if not dry_run:
        _save_json(CHANNEL_CACHE_PATH, channel_cache)
        _save_json(output, snapshot)
    return snapshot


def compute_next_run(now, runs_by_date, *, rng=None, max_runs_per_day=MAX_RUNS_PER_DAY, backoff_level=0):
    """Schedule the next run 2-3 hours ahead (capped at 8 runs/day), with exponential backoff on 429/403."""
    rng = rng or random
    if backoff_level and backoff_level > 0:
        base_hours = RATE_LIMIT_BACKOFF_HOURS[min(int(backoff_level) - 1, len(RATE_LIMIT_BACKOFF_HOURS) - 1)]
        delay = rng.uniform(base_hours * 3600, (base_hours + 2.0) * 3600)
        return now.astimezone(SHANGHAI) + timedelta(seconds=delay)
    delay = rng.uniform(MIN_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS)
    candidate = now.astimezone(SHANGHAI) + timedelta(seconds=delay)
    day_key = candidate.date().isoformat()
    if len(runs_by_date.get(day_key, [])) >= max_runs_per_day:
        next_day = datetime.combine(candidate.date() + timedelta(days=1), datetime.min.time(), tzinfo=SHANGHAI)
        jitter = timedelta(minutes=rng.uniform(10, 50))
        candidate = max(candidate, next_day + jitter)
    return candidate


def run_daemon(*, days=90, output=OUTPUT, schedule_path=SCHEDULE_PATH):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK_PATH.open('a') as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            now = datetime.now(SHANGHAI)
            state = read_json(schedule_path, {})
            runs_by_date = state.get('runs_by_date', {}) if isinstance(state, dict) else {}
            backoff_level = int(state.get('backoff_level') or 0) if isinstance(state, dict) else 0
            next_iso = state.get('next_run_at') if isinstance(state, dict) else None
            next_run = datetime.fromisoformat(next_iso) if next_iso else now

            if now >= next_run:
                day_key = now.date().isoformat()
                batch_key = now.strftime('%Y-%m-%d %H:%M')
                if len(runs_by_date.get(day_key, [])) < MAX_RUNS_PER_DAY:
                    print(f'[{now.isoformat(timespec="seconds")}] Running RSS-first discovery (backoff={backoff_level})...', flush=True)
                    try:
                        snapshot = discover(days=days, discovery_date=batch_key, output=output, full_scan=False)
                        if snapshot.get('rate_limited'):
                            backoff_level = min(backoff_level + 1, len(RATE_LIMIT_BACKOFF_HOURS))
                            print(f'[{now.isoformat(timespec="seconds")}] Rate-limit circuit breaker tripped -> backoff_level={backoff_level}', flush=True)
                        else:
                            backoff_level = 0
                        latest = snapshot['days'][0] if snapshot['days'] else {'date': day_key, 'count': 0, 'items': []}
                        print(
                            f"[{now.isoformat(timespec='seconds')}] Done {latest['date']}: "
                            f"{len(latest['items'])} videos ({latest.get('count', 0)} converted items)",
                            flush=True,
                        )
                        runs_by_date.setdefault(day_key, []).append(now.isoformat(timespec='seconds'))
                        runs_by_date = {k: runs_by_date[k] for k in sorted(runs_by_date)[-14:]}
                    except Exception as exc:
                        backoff_level = min(backoff_level + 1, len(RATE_LIMIT_BACKOFF_HOURS))
                        print(f'[{now.isoformat(timespec="seconds")}] Sweep error ({exc}); backing off (level={backoff_level})', flush=True)

                billboard_date = state.get('billboard_date') if isinstance(state, dict) else None
                if billboard_date != day_key:
                    try:
                        from .billboard_tracker import track_billboard

                        bb = track_billboard()
                        billboard_date = day_key
                        print(
                            f"[{now.isoformat(timespec='seconds')}] Billboard updated: latest={bb.get('latest_week')}",
                            flush=True,
                        )
                    except Exception as exc:
                        print(f'[{now.isoformat(timespec="seconds")}] Billboard update error: {exc}', flush=True)

                next_run = compute_next_run(now, runs_by_date, backoff_level=backoff_level)
                state = {
                    'last_run_at': now.isoformat(timespec='seconds'),
                    'next_run_at': next_run.isoformat(timespec='seconds'),
                    'interval_hours': [MIN_INTERVAL_SECONDS / 3600, MAX_INTERVAL_SECONDS / 3600],
                    'max_runs_per_day': MAX_RUNS_PER_DAY,
                    'backoff_level': backoff_level,
                    'runs_by_date': runs_by_date,
                    'billboard_date': billboard_date,
                }
                _save_json(schedule_path, state)
                print(f'[{now.isoformat(timespec="seconds")}] Next run at {state["next_run_at"]}', flush=True)

            wait_seconds = max(15.0, min(60.0, (next_run - datetime.now(SHANGHAI)).total_seconds()))
            time.sleep(wait_seconds)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Discover newly uploaded YouTube music MVs and concerts.')
    parser.add_argument('--days', type=int, default=90, help='Include uploads from the past N days')
    parser.add_argument('--date', help='Discovery date bucket (YYYY-MM-DD, defaults to today)')
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--reset-current-date', action='store_true', help='Replace the current date bucket cleanly')
    parser.add_argument('--full-scan', action='store_true', help='Fetch full channel videos/streams pages')
    parser.add_argument('--daemon', action='store_true', help='Run continuously up to 8x/day with random 2-3h intervals and 429/403 backoff')
    args = parser.parse_args(argv)
    if args.daemon:
        run_daemon(days=args.days, output=args.output)
        return
    snapshot = discover(
        days=args.days,
        discovery_date=args.date,
        output=args.output,
        dry_run=args.dry_run,
        reset_current_date=args.reset_current_date,
        full_scan=args.full_scan,
    )
    total_videos = sum(len(day['items']) for day in snapshot['days'])
    total_converted = sum(day.get('count', day_converted_count(day['items'])) for day in snapshot['days'])
    latest = snapshot['days'][0] if snapshot['days'] else {'date': args.date or 'none', 'count': 0, 'items': []}
    print(
        f"Discovery {latest['date']}: {len(latest['items'])} videos "
        f"({latest.get('count', 0)} converted) | total {total_videos} videos ({total_converted} converted)"
    )


if __name__ == '__main__':
    main()
