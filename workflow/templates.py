"""Publication and cover copy contracts, shared by generators, UI and exports.

Video headers and posting titles have different field orders. Keeping named
templates here prevents a caller from reusing one as the other. Manual reviewed
copy remains authoritative; these rules generate and validate automatic copy.
"""
from types import MappingProxyType

# CTR 优先 v1.0 标题规范（docs/design/growth_and_title_optimization.md）：
# 标题 100% 服务信息流点击率：去掉 4K60 与无关 Billboard/Grammy，歌名加《》，最多 1 个｜分隔符；
# 完整中英文歌手/场次/译名等搜索词全部下沉至 10–12 个标签（Tag）与简介首段。
BILI_TITLE_FIELDS = ("nicknames", "artist_en", "artist_zh", "song", "song_zh", "event_en", "event_zh")
BILI_MULTI_TITLE_FIELDS = ("nicknames", "song", "artist_en", "artist_zh", "song_zh", "event_en", "event_zh")
MULTI_ARTIST_MAX_LIST = 4
MULTI_ARTIST_FOUR_MAX_CHARS = 14
BILI_KEYWORDS = ()  # 已废弃旧版默认硬塞 Billboard/Grammy 关键词；改由语种与场景路由精确生成标签与标题尾部
BILI_TITLE_DROP_ORDER = ("artist_zh", "event_en", "song_zh", "nicknames")
GENRE_FIXED_TAGS = {
    "western_live": ("音乐分享官", "欧美现场", "中英字幕", "高清修复"),
    "western_mv": ("音乐分享官", "欧美MV", "中英字幕", "高清修复"),
    "kpop": ("音乐分享官", "K-Pop", "中文字幕", "高清修复"),
    "jpop": ("音乐分享官", "日本现场", "中文字幕", "高清修复"),
    "game_ost": ("音乐分享官", "游戏音乐", "交响乐", "无损音质"),
}
TITLE_MAX = 80
DESC_MIN, DESC_MAX = 1800, 2000
DESC_MIN_ACCEPTED = 200  # 校验下限（生成目标仍为 1800–2000；合规删词或句末裁切后无需硬凑字数）
UP_COMMENT_MIN, UP_COMMENT_MAX = 80, 220
TAG_MAX, TAG_LEN = 12, 20
INTRO_SECTIONS = ("song", "performance", "lyrics")
INTRO_FLOORS = {"intro_song": 350, "intro_performance": 350, "intro_lyrics": 500}
COVER_FORMATS = (("douyin", "3x4"), ("douyin", "4x3"), ("bili", "4x3"), ("bili", "16x9"))
COVER_SIZES = {("bili-ai", "16x9"): (1920, 1080), ("bili-ai", "4x3"): (1440, 1080),
               ("douyin-ai", "3x4"): (1080, 1440), ("douyin-ai", "4x3"): (1440, 1080)}
BILI_COVER_SIZES = {key: size for key, size in COVER_SIZES.items() if key[0] == "bili-ai"}
COVER_CREDIT_LAYOUT_VERSION = "fixed-credit-conditional-position-v6"
COVER_CREDIT_SAFE_BOTTOM = .85
COVER_CREDIT_SHIFTS = (20, 40)  # Pixels on a canvas 1080 pixels high.
COVER_COPY_VERSION = "nickname-short-event-v1"


def relayout_cover_text(copy):
    """Validate structured replacement copy, rather than editing posting JSON."""
    if "manual_subtitle" in copy and copy["manual_subtitle"] is not None:
        return str(copy["manual_subtitle"]).strip()
    names = copy.get("artists") or []
    if (not isinstance(names, list) or not names or
            any(not isinstance(n, str) or not n.strip() for n in names)):
        raise ValueError("封面缺少正式英文署名")
    names = [n.strip() for n in names]
    if copy.get("team"):
        return copy["team"] + "队歌 " + " & ".join(names[:2]) + ("等" if len(names)>2 else "")
    event = copy.get("event_short", "").strip()
    if len(names) > 1:
        from workflow.artist_nicknames import artist_nicknames
        labels = []
        for n in names:
            nicks = artist_nicknames(n)
            lbl = nicks[0] if nicks else n
            if lbl not in labels:
                labels.append(lbl)
        if len(labels) == 1:
            collab = labels[0]
        elif len(labels) == 2:
            collab = f"{labels[0]}&{labels[1]}"
        elif len(labels) == 3:
            collab = f"{labels[0]}&{labels[1]}&{labels[2]}"
        elif len(labels) == 4:
            four = f"{labels[0]}&{labels[1]}&{labels[2]}&{labels[3]}"
            collab = four if len(four.replace("&", "")) <= 12 else f"{labels[0]}&{labels[1]}&{labels[2]}等"
        else:
            three = f"{labels[0]}&{labels[1]}&{labels[2]}"
            collab = (three if len(three.replace("&", "")) <= 8 else f"{labels[0]}&{labels[1]}") + "等"
        ev = "" if copy.get("event_in_title") else event
        return f"{collab} {ev}".strip()
    nickname = copy.get("nickname", "").strip()
    if not nickname:
        raise ValueError("封面缺少中文昵称")
    if not copy.get("event_in_title") and not 1 <= len(event) <= 7:
        raise ValueError("中文演出简称须为1–7字符")
    return " ".join(dict.fromkeys(part for part in [nickname, names[0],
                        "" if copy.get("event_in_title") else event] if part))


def cover_credit_font_size(width, height):
    """Independent of the title: 110px at landscape 1920w / portrait 1080w."""
    return round(110 * width / (1080 if width < height else 1920))
COVER_PATH_LABELS = MappingProxyType({(platform, ratio): f"{platform} {ratio}封面路径"
                                    for platform, ratio in COVER_FORMATS})


def ordered_bili_fields(*, field_order=BILI_TITLE_FIELDS, **values):
    fields = []
    for name in field_order:
        value = values.get(name)
        fields.extend(value if name == "nicknames" and value else [value])
    return [value for value in fields if value]


def normalize_tags(candidates):
    """Keep the first usable spelling of each tag, in priority order.
    Bilibili splits tags on ASCII/full-width commas, so replace internal commas with spaces."""
    tags = []
    seen = set()
    for value in candidates:
        if not isinstance(value, str):
            continue
        tag = " ".join(value.replace(",", " ").replace("，", " ").split())
        if not tag or len(tag) > TAG_LEN or tag.casefold() in seen:
            continue
        seen.add(tag.casefold())
        tags.append(tag)
        if len(tags) == TAG_MAX:
            break
    return tags


_ALL_SUBTITLE_TAGS = {"中英字幕", "中法字幕", "中西字幕", "中日字幕", "中韩字幕", "中葡字幕", "中意字幕", "中德字幕", "中俄字幕", "中阿字幕", "双语字幕"}


def tags_for_genre(genre, candidates, *, event_en="", event_zh="", subtitle_label=None):
    """Build genre-isolated Bilibili tags (no Western/Grammy/Billboard pollution on J-Pop/K-Pop/Game OST; accurate subtitle language tag)."""
    fixed = list(GENRE_FIXED_TAGS.get(genre, GENRE_FIXED_TAGS["western_live"]))
    if subtitle_label and subtitle_label in _ALL_SUBTITLE_TAGS:
        fixed = [subtitle_label if t in _ALL_SUBTITLE_TAGS else t for t in fixed]
        if subtitle_label not in fixed:
            fixed.insert(0, subtitle_label)
    ev_text = f"{event_en} {event_zh}".lower()
    if "grammy" in ev_text or "格莱美" in ev_text:
        fixed.append("格莱美")
    if "billboard" in ev_text or "公告牌" in ev_text:
        fixed.append("Billboard")
    if "super bowl" in ev_text or "超级碗" in ev_text:
        fixed.append("超级碗")
    # Filter out mismatched legacy tags from non-Western genres and wrong subtitle language tags
    banned = set()
    if genre in ("kpop", "jpop", "game_ost"):
        banned = {"欧美现场", "欧美mv", "billboard", "格莱美", "grammy"}
    wrong_subs = (_ALL_SUBTITLE_TAGS - {subtitle_label}) if (subtitle_label and subtitle_label in _ALL_SUBTITLE_TAGS) else set()
    cleaned = [
        c for c in candidates
        if isinstance(c, str) and c.strip() and c.strip().lower() not in banned and c.strip() not in wrong_subs
    ]
    return normalize_tags([*cleaned, *fixed])


def valid_tags(tags):
    return isinstance(tags, list) and bool(tags) and normalize_tags(tags) == tags


def posting_issues(record, *, allow_empty_desc=False):
    """Check the actual exported copy, including explicit review overrides."""
    title, body = record.get("标题") or "", record.get("简介") or ""
    empty_ok = bool(allow_empty_desc or record.get("极简模式"))
    issues = []
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= TITLE_MAX:
        issues.append("最终投稿标题需为1–80字符")
    if not isinstance(body, str):
        issues.append("最终投稿简介需为字符串")
    elif empty_ok:
        if len(body.strip()) > DESC_MAX:
            issues.append(f"最终投稿简介不可超过{DESC_MAX}字符")
    elif not DESC_MIN_ACCEPTED <= len(body.strip()) <= DESC_MAX:
        issues.append(f"最终投稿简介需为{DESC_MIN_ACCEPTED}–{DESC_MAX}字符")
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
