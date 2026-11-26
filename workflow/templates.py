"""Publication and cover copy contracts, shared by generators, UI and exports.

Video headers and posting titles have different field orders. Keeping named
templates here prevents a caller from reusing one as the other. Manual reviewed
copy remains authoritative; these rules generate and validate automatic copy.
"""
from types import MappingProxyType

# 昵称 / 歌手英文名 / 歌手中文名 / 英文歌名 / 中文歌名 / 英文演出信息 / 中文演出信息，之后是关键词。
BILI_TITLE_FIELDS = ("nicknames", "artist_en", "artist_zh", "song", "song_zh", "event_en", "event_zh")
BILI_KEYWORDS = ("欧美现场", "Billboard", "Grammy", "中英字幕")
# 关键词优先级最低：字段加起来放得下就保留全部字段，关键词只用剩下的空间（从末尾整项去）。
# 字段本身超过 TITLE_MAX 时按下面的顺序整项去掉，条件在 bili_title.build_title：中文歌手名称只在还有昵称时才去，
# 英文演出信息只在还有中文演出信息时才去；英文歌名、歌手英文名、至少一个演出信息、至少一个中文歌手称呼永远保留。
BILI_TITLE_DROP_ORDER = ("artist_zh", "event_en", "song_zh", "nicknames")
TITLE_MAX = 80
DESC_MIN, DESC_MAX = 1800, 2000
TAG_MAX, TAG_LEN = 12, 20
INTRO_SECTIONS = ("song", "performance", "lyrics")
INTRO_FLOORS = {"intro_song": 350, "intro_performance": 350, "intro_lyrics": 500}
COVER_FORMATS = (("douyin", "3x4"), ("douyin", "4x3"), ("bili", "4x3"), ("bili", "16x9"))
COVER_SIZES = {("bili-ai", "16x9"): (1920, 1080), ("bili-ai", "4x3"): (1440, 1080),
               ("douyin-ai", "3x4"): (1080, 1440), ("douyin-ai", "4x3"): (1440, 1080)}
BILI_COVER_SIZES = {key: size for key, size in COVER_SIZES.items() if key[0] == "bili-ai"}
COVER_CREDIT_LAYOUT_VERSION = "fixed-credit-conditional-position-v4"
COVER_CREDIT_SAFE_BOTTOM = .85
COVER_CREDIT_SHIFTS = (20, 40)  # Pixels on a canvas 1080 pixels high.
COVER_COPY_VERSION = "nickname-short-event-v1"


def relayout_cover_text(copy):
    """Validate structured replacement copy, rather than editing posting JSON."""
    if copy.get("manual_subtitle"):
        return copy["manual_subtitle"].strip()
    names = copy.get("artists") or []
    if (not isinstance(names, list) or not names or
            any(not isinstance(n, str) or not n.strip() for n in names)):
        raise ValueError("封面缺少正式英文署名")
    names = [n.strip() for n in names]
    if copy.get("team"):
        return copy["team"] + "队歌 " + " & ".join(names[:2]) + ("等" if len(names)>2 else "")
    if len(names) > 1:
        return " & ".join(names[:2]) + ("等" if len(names)>2 else "")
    nickname = copy.get("nickname", "").strip()
    event = copy.get("event_short", "").strip()
    if not nickname:
        raise ValueError("封面缺少中文昵称")
    if not copy.get("event_in_title") and not 1 <= len(event) <= 7:
        raise ValueError("中文演出简称须为1–7字符")
    return " ".join(part for part in [nickname, names[0],
                        "" if copy.get("event_in_title") else event] if part)


def cover_credit_font_size(width, height):
    """Independent of the title: 110px at landscape 1920w / portrait 1080w."""
    return round(110 * width / (1080 if width < height else 1920))
COVER_PATH_LABELS = MappingProxyType({(platform, ratio): f"{platform} {ratio}封面路径"
                                    for platform, ratio in COVER_FORMATS})


def ordered_bili_fields(**values):
    fields = []
    for name in BILI_TITLE_FIELDS:
        value = values.get(name)
        fields.extend(value if name == "nicknames" and value else [value])
    return [value for value in fields if value]


def normalize_tags(candidates):
    """Keep the first usable spelling of each tag, in priority order."""
    tags = []
    seen = set()
    for value in candidates:
        if not isinstance(value, str):
            continue
        tag = value.strip()
        if not tag or len(tag) > TAG_LEN or tag.casefold() in seen:
            continue
        seen.add(tag.casefold())
        tags.append(tag)
        if len(tags) == TAG_MAX:
            break
    return tags


def valid_tags(tags):
    return isinstance(tags, list) and bool(tags) and normalize_tags(tags) == tags


def posting_issues(record):
    """Check the actual exported copy, including explicit review overrides."""
    title, body = record.get("标题") or "", record.get("简介") or ""
    issues = []
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= TITLE_MAX:
        issues.append("最终投稿标题需为1–80字符")
    if not isinstance(body, str) or not DESC_MIN <= len(body.strip()) <= DESC_MAX:
        issues.append("最终投稿简介需为1800–2000字符")
    if not valid_tags(record.get("标签")):
        issues.append("最终投稿资料需有1至12个有效且不重复的标签")
    return issues


def cover_text(song, song_zh, artist_en, event):
    """Approved cover/header order: original title, translation, English artist.

    Event and subtitle language are the footer. Chinese artist credits remain
    in publication copy and the approved landscape credit layout where used.
    """
    return {"song": song, "song_zh": song_zh or "", "en": artist_en.upper(),
            "event": event, "subtitles": "中英字幕"}


def compact_cover_text(song, artist, event, *, subtitle_override=None):
    """Current FIBO template for all four posting ratios, including 3x4.

    Only the canvas/crop and safe margins change between ratios. Publishing
    keywords and nicknames never enter the artwork's title or credit line.
    """
    return {"title": song, "subtitle": subtitle_override if subtitle_override is not None
            else " · ".join(value for value in (artist, event) if value)}


def cover_filename(platform, ratio, stamp, suffix):
    if (platform, ratio) not in COVER_PATH_LABELS:
        raise ValueError("不支持的投稿封面比例")
    return f"{platform}_ai_{ratio}_{stamp}{suffix.lower()}"
