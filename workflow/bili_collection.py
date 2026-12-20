"""Bilibili collection metadata and title artwork from existing AI masters."""
import hashlib
import re
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from workflow.live.paths import read_json

TITLE_LIMIT = 50
EPISODE_TITLE_LIMIT = 80
DESCRIPTION_LIMIT = 500
COVER_LAYOUT_VERSION = "v3-centered-single-line"

# Non-English / non-Chinese languages whose collection episode names MUST carry a Chinese song title
NON_ENGLISH_LANGS = frozenset({"ja", "ko", "es", "fr", "it", "pt", "de", "ru", "ar", "la"})
_NON_EN_SUB_MARKERS = (
    "中日字幕", "中韩字幕", "中西字幕", "中法字幕",
    "中意字幕", "中葡字幕", "中德字幕", "中俄字幕", "中阿字幕",
)
_NON_EN_SCRIPT_RE = re.compile(r"[\u3040-\u30ff\uac00-\ud7af\u0400-\u04ff\u0600-\u06ff]")
_NON_EN_DIACRITIC_RE = re.compile(r"[ñ¿¡àèìòùçêôãõäöüßœáíóú]", re.I)
_EP_NOISE_TAIL_RE = re.compile(
    r"\s*[\(\[]\s*(?:official\s*(?:hd\s*|4k\s*)?(?:music\s*)?video|video\s*oficial|nsfw|"
    r"from\s+the\s+\d{4}\s+[^)\]]+|live\s+(?:at|from|in|on)\s+[^)\]]+|"
    r"billboard\s+music\s+awards[^)\]]*|official\s*(?:audio|visualizer|lyric\s*video))\s*[\)\]]",
    re.I,
)
_GENERIC_EVENT_VALUES = frozenset({
    "", "选品流单曲", "单曲", "单曲视频", "单曲现场", "单曲mv",
    "现场", "现场版", "现场演出", "live", "single", "n/a", "none", "unknown",
})
_EP_CUE_RULES = (
    # Special cuts / practice / visual / audio variants (checked before generic MV/Live)
    (re.compile(r"the\s+lost\s+video", re.I), "Lost MV", False),
    (re.compile(r"magician'?s\s+cut|魔术师版", re.I), "魔术师版", False),
    (re.compile(r"behind\s+the\s+curtain|幕后", re.I), "幕后", False),
    (re.compile(r"万圣节.*舞蹈练习|halloween.*dance\s*practice", re.I), "万圣节练习版", False),
    (re.compile(r"mama.*舞蹈练习|mama.*dance\s*practice", re.I), "MAMA练习版", False),
    (re.compile(r"舞蹈练习|dance\s*practice", re.I), "舞蹈练习版", False),
    (re.compile(r"舞蹈表演|dance\s*performance", re.I), "舞蹈表演版", False),
    (re.compile(r"special\s+performance|特别表演", re.I), "特别表演版", False),
    (re.compile(r"官方表演|official\s+live\s+performance", re.I), "官方表演版", False),
    (re.compile(r"visualizer|视觉版|视觉视频", re.I), "视觉版", False),
    (re.compile(r"lyric\s*video|歌词版|歌词视频", re.I), "歌词版", False),
    (re.compile(r"official\s+audio|卫星地图|平铺的短袖|静态.*平铺|音频版", re.I), "音频版", False),
    (re.compile(r"drone\s+music\s+video|航拍", re.I), "航拍MV", False),
    (re.compile(r"acoustic|原声版|不插电", re.I), "原声版", False),
    (re.compile(r"tinytan", re.I), "TinyTAN版", False),
    # Awards / TV / Festivals / Iconic Venues (year-aware)
    (re.compile(r"grammy|格莱美", re.I), "格莱美", True),
    (re.compile(r"oscar|奥斯卡", re.I), "奥斯卡", True),
    (re.compile(r"billboard\s*music\s*awards|公告牌音乐奖|公告牌", re.I), "公告牌", True),
    (re.compile(r"brit\s*awards|全英音乐奖|全英", re.I), "全英", True),
    (re.compile(r"american\s*music\s*awards|\bAMAs\b|全美音乐奖", re.I), "全美", True),
    (re.compile(r"iheartradio|\biheart\b", re.I), "iHeart", True),
    (re.compile(r"mtv.*video\s*music|\bvmas?\b|音乐录影带大奖", re.I), "VMAs", True),
    (re.compile(r"nrj", re.I), "NRJ", True),
    (re.compile(r"the\s*game\s*awards|\btga\b|游戏大奖", re.I), "TGA", True),
    (re.compile(r"super\s*bowl|超级碗", re.I), "超级碗", True),
    (re.compile(r"fifa|world\s*cup|世界杯", re.I), "世界杯", True),
    (re.compile(r"rock\s*(?:&|and)\s*roll\s*hall\s*of\s*fame|摇滚名人堂", re.I), "摇滚名人堂", True),
    (re.compile(r"coachella|科切拉", re.I), "科切拉", True),
    (re.compile(r"glastonbury|格拉斯顿", re.I), "格拉斯顿", True),
    (re.compile(r"austin\s*city\s*limits|\bacl\b|奥斯汀城市极限|奥斯汀", re.I), "ACL", True),
    (re.compile(r"tiny\s*desk", re.I), "Tiny Desk", True),
    (re.compile(r"\bcolors\b|a\s+colors\s+show|a\s+colors\s+series", re.I), "COLORS", False),
    (re.compile(r"the\s*first\s*take", re.I), "FIRST TAKE", False),
    (re.compile(r"saturday\s*night\s*live|\bsnl\b|周六夜现场", re.I), "SNL", True),
    (re.compile(r"jimmy\s*fallon|tonight\s*show|法伦今夜秀|法伦秀", re.I), "法伦秀", True),
    (re.compile(r"jimmy\s*kimmel|吉米·?坎摩尔|鸡毛秀", re.I), "鸡毛秀", True),
    (re.compile(r"good\s*morning\s*america|早安美国", re.I), "早安美国", False),
    (re.compile(r"america'?s\s*got\s*talent|美国达人秀", re.I), "美国达人秀", True),
    (re.compile(r"sesame\s*street|芝麻街", re.I), "芝麻街", False),
    (re.compile(r"bbc.*big\s*weekend|bbc大周末", re.I), "BBC音乐节", True),
    (re.compile(r"bbc.*live\s*lounge", re.I), "BBC现场", False),
    (re.compile(r"bbc", re.I), "BBC现场", True),
    (re.compile(r"today\s*citi|today\s*show", re.I), "TODAY秀", False),
    (re.compile(r"vevo\s*dscvr|vevo\s*live|vevo", re.I), "Vevo现场", True),
    (re.compile(r"amazon\s*music\s*city\s*sessions", re.I), "城市现场", True),
    (re.compile(r"amazon\s*music\s*songline|amazon\s*music", re.I), "Amazon现场", True),
    (re.compile(r"spotify", re.I), "Spotify现场", True),
    (re.compile(r"inkigayo|人气歌谣", re.I), "人气歌谣", True),
    (re.compile(r"sanremo|圣雷莫", re.I), "圣雷莫", True),
    (re.compile(r"giovanni\s*zarrella|乔瓦尼·?扎雷拉", re.I), "扎雷拉秀", True),
    (re.compile(r"royal\s*albert\s*hall|皇家阿尔伯特", re.I), "阿尔伯特厅", False),
    (re.compile(r"wembley|温布利", re.I), "温布利", True),
    (re.compile(r"barcelona|巴塞罗那", re.I), "巴塞罗那", True),
    (re.compile(r"kansas\s*city|堪萨斯", re.I), "堪萨斯现场", False),
    (re.compile(r"live\s+in\s+la\b|los\s+angeles", re.I), "洛杉矶现场", True),
    (re.compile(r"live\s+at\s+largo|\blargo\b", re.I), "Largo现场", False),
    (re.compile(r"live\s+in\s+her\s+home", re.I), "居家现场", False),
    (re.compile(r"church\s+studios", re.I), "教堂录音室", False),
    (re.compile(r"hammersmith|哈默史密斯", re.I), "哈默史密斯", False),
    (re.compile(r"北伦敦现场", re.I), "北伦敦现场", False),
    (re.compile(r"阿森纳.*夺冠|英超夺冠庆典", re.I), "夺冠庆典", True),
    (re.compile(r"charlotte|夏洛特", re.I), "夏洛特巡演", True),
    (re.compile(r"madrid|马德里", re.I), "马德里现场", True),
    (re.compile(r"时代巡回演唱会|eras\s*tour", re.I), "时代巡演", False),
    (re.compile(r"7周年公演|七周年公演", re.I), "7周年公演", False),
    (re.compile(r"毕业演唱会", re.I), "毕业演唱会", False),
    (re.compile(r"大期望秀", re.I), "大期望秀", True),
    (re.compile(r"德国流行音乐节目|德国电视现场", re.I), "德视现场", True),
    (re.compile(r"gusttavo\s*lima\s*e\s*você|\bdvd\b", re.I), "DVD现场", False),
    (re.compile(r"交响|管弦乐|symphon|orchestra|game\s*ost|原声演奏", re.I), "交响现场", False),
)
_MV_CUE_RE = re.compile(
    r"(?:^|\b)(?:official\s*(?:hd\s*|4k\s*|music\s*)?video|video\s*oficial|music\s*video|music\s*film|mv)(?:\b|$)"
    r"|超清修复MV|官方音乐录影带|官方音乐视频|音乐录影带|单曲MV",
    re.I,
)

# Single-word venue / festival / tour short names for minimal concert collection titles
# Format: `{Artist}-{EventOrPlace}-{YY}`, e.g. `Lorde-Austin-26`, `OneRepublic-Malibu-22`.
_EVENT_WORD_RULES = (
    (re.compile(r"austin\s+city\s+limits|奥斯汀", re.I), "Austin"),
    (re.compile(r"glastonbury|格拉斯顿伯里", re.I), "Glastonbury"),
    (re.compile(r"iheartradio", re.I), "iHeartRadio"),
    (re.compile(r"coachella|科切拉", re.I), "Coachella"),
    (re.compile(r"reading|雷丁", re.I), "Reading"),
    (re.compile(r"lowlands|低地", re.I), "Lowlands"),
    (re.compile(r"malibu|马里布", re.I), "Malibu"),
    (re.compile(r"one\s+night\s+only|一夜限定", re.I), "OneNightOnly"),
    (re.compile(r"royal\s+albert|阿尔伯特", re.I), "AlbertHall"),
    (re.compile(r"palladium|帕拉迪姆|london|伦敦", re.I), "London"),
    (re.compile(r"mexico|墨西哥", re.I), "Mexico"),
    (re.compile(r"madrid|马德里", re.I), "Madrid"),
    (re.compile(r"el\s+dorado|黄金国", re.I), "ElDorado"),
    (re.compile(r"chile|智利", re.I), "Chile"),
    (re.compile(r"copacabana|rio|里约", re.I), "Rio"),
    (re.compile(r"brazil|brasil|圣保罗|巴西", re.I), "Brazil"),
    (re.compile(r"chromatica|道奇体育场", re.I), "Chromatica"),
    (re.compile(r"monster\s+ball|麦迪逊", re.I), "NYC"),
    (re.compile(r"vancouver|温哥华|final_show", re.I), "Vancouver"),
    (re.compile(r"los\s+angeles|洛杉矶|\bla\b", re.I), "LA"),
    (re.compile(r"detroit|底特律", re.I), "Detroit"),
    (re.compile(r"new\s+york|\bnyc\b|纽约", re.I), "NYC"),
)


def _ordinal(num):
    n = int(num)
    if 11 <= (n % 100) <= 13:
        suf = "th"
    else:
        suf = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def default_collection_title(concert_info, slug, fallback_title=""):
    """Formal Bilibili collection naming rule:
    - Concert: `{Artist}-{EventOrPlace}-{YY}` (e.g. `Lorde-Austin-26`, `OneRepublic-Malibu-22`)
    - Grammy: `Grammy-{Nth}-{YY}` (e.g. `Grammy-65th-23`)
    - Super Bowl: `历届超级碗中场秀`
    - Personal / artist singles: `{Artist}-精选&MV` (e.g. `Ed Sheeran-精选&MV`)
    """
    info = concert_info if isinstance(concert_info, dict) else {}
    slug_str = str(slug or "")
    raw_title = str(fallback_title or info.get("title_zh") or info.get("title") or "").strip()

    # Personal artist collection
    if slug_str.startswith("artist_") or info.get("selection_only") or slug_str == "singles":
        artist = raw_title or str(info.get("artist") or slug_str).strip()
        if not artist.endswith("-精选&MV"):
            artist = f"{artist}-精选&MV"
        return artist[:TITLE_LIMIT]

    blob = " ".join(str(x or "") for x in (
        slug_str, raw_title, info.get("title"), info.get("title_zh"),
        info.get("title_en"), info.get("city"), info.get("tour"), info.get("venue"),
    ))

    if re.search(r"super[\s_]*bowl|超级碗", blob, re.I):
        return "历届超级碗中场秀"

    m_grammy = re.search(r"第\s*(\d+)\s*届", blob)
    if re.search(r"grammy|格莱美", blob, re.I):
        m_year = re.search(r"(20\d{2}|19\d{2})", str(info.get("date") or blob))
        yy = m_year.group(1)[-2:] if m_year else ""
        ed = _ordinal(m_grammy.group(1)) if m_grammy else ""
        parts = [p for p in ("Grammy", ed, yy) if p]
        return "-".join(parts)[:TITLE_LIMIT]

    artist = str(info.get("artist") or "").strip()
    if not artist and "-" in raw_title:
        artist = raw_title.split("-", 1)[0].strip()

    event_word = ""
    for pat, label in _EVENT_WORD_RULES:
        if pat.search(blob):
            event_word = label
            break
    if not event_word:
        fallback_word = str(info.get("cover_event_short") or info.get("city") or info.get("tour") or "").strip()
        event_word = re.sub(r"\s+", "", fallback_word)[:16]

    m_year = re.search(r"(20\d{2}|19\d{2})", str(info.get("date") or blob))
    yy = m_year.group(1)[-2:] if m_year else ""
    parts = [p for p in (artist, event_word, yy) if p]
    if len(parts) >= 2:
        return "-".join(parts)[:TITLE_LIMIT]
    return (raw_title or slug_str)[:TITLE_LIMIT]


def storage_path(c, slug):
    # Artist/day views share the singles directory but own separate collection data.
    key = hashlib.sha256(slug.encode()).hexdigest()[:24]
    return c.dir / "collections" / key / "collection.json"


def candidates(c, songs):
    rows = []
    for item in songs:
        directory = c.song_dir(item) / "covers/ai"
        variants = read_json(directory / "variants.json", [])
        for master in read_json(directory / "masters.json", []):
            file = master.get("file", "")
            if not file or Path(file).name != file or not (directory / file).is_file():
                continue
            if not any(v.get("master") == file and v.get("platform") == "bili-ai"
                       and v.get("ratio") == "16x9" and v.get("file")
                       and Path(v["file"]).name == v["file"] and (directory / v["file"]).is_file()
                       for v in variants):
                continue
            key = hashlib.sha256(f"{item['name']}:{file}".encode()).hexdigest()[:24]
            rows.append({"id": key, "name": item["name"], "title": item["title"],
                         "file": file, "path": directory / file})
    return rows


def defaults(title, songs):
    title = title[:TITLE_LIMIT]
    if title.endswith("-精选&MV"):
        artist = title[:-len("-精选&MV")]
        description = f"{artist} 精选 MV 与经典现场合集（4K60FPS 中英双语字幕）。"
    else:
        description = f"{title} 现场合集（4K60FPS 中英双语字幕）。" if songs else f"{title} 合集。"
    return {"title": title, "description": description[:DESCRIPTION_LIMIT], "sections_enabled": True}


def performance_description(c, songs, title):
    """Migrate existing performance prose; omit song-specific sequencing."""
    event = read_json(c.info, {})
    if c.slug == "singles":
        return None  # A mixed collection must not inherit one event's setting.
    if event.get("artist") not in {"Various Artists", "Various", "群星"}:
        for item in songs:
            draft = read_json(c.song_dir(item) / "post_draft.json", {})
            intro = draft.get("intro", {})
            text = intro.get("performance") if isinstance(intro, dict) else None
            if not isinstance(text, str) or not text.strip():
                continue
            # Keep the event introduction when its final clause describes the
            # source song's place in the set (as in the Olivia ACL draft).
            text = re.sub(r"[，,](?:本曲|这首歌|本首|该曲)[^。！？]*", "", text)
            sentences = re.findall(r"[^。！？]+[。！？]?", text)
            kept = []
            for sentence in sentences:
                sentence = sentence.strip()
                if re.search(r"本曲|这首歌|本首|该曲|整首歌|全曲|第[一二三四五六七八九十百\d]+首|开场曲", sentence):
                    continue
                if "《" + item["title"] + "》" in sentence:
                    continue
                if len("".join(kept)) + len(sentence) <= DESCRIPTION_LIMIT:
                    kept.append(sentence)
            if kept:
                return "".join(kept)
    # For awards and missing prose, use recorded event facts rather than
    # presenting one performer's stage/wardrobe as the entire event.
    name = event.get("title_zh") or event.get("title") or title
    parts = [f"本合集收录「{name}」的现场表演。"]
    if event.get("date"):
        parts.append(f"演出时间：{event['date']}。")
    place = " · ".join(str(event[k]) for k in ("city", "venue") if event.get(k))
    if place:
        parts.append(f"举办地点：{place}。")
    if event.get("tour"):
        parts.append(f"本场属于「{event['tour']}」巡演。")
    if event.get("broadcast"):
        parts.append(f"转播信息：{event['broadcast']}。")
    description = ""
    for part in parts:
        if len(description) + len(part) <= DESCRIPTION_LIMIT:
            description += part
    return description


def validate(body, options):
    title, description = body.get("title"), body.get("description", "")
    if not isinstance(title, str) or not title.strip() or len(title) > TITLE_LIMIT or "\n" in title or "\r" in title:
        raise ValueError("合集标题必填，最多 50 字符，不能换行")
    if not isinstance(description, str) or len(description) > DESCRIPTION_LIMIT:
        raise ValueError("合集简介最多 500 字符")
    enabled = body.get("sections_enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("分组小节必须为开启或关闭")
    source_id = body.get("source_id")
    if source_id and not any(row["id"] == source_id for row in options):
        source_id = options[0]["id"] if options else None
    return {"title": title.strip(), "description": description, "sections_enabled": enabled,
            "source_id": source_id or (options[0]["id"] if options else None)}


def cover_output_path(c, slug, source, title):
    stat = source["path"].stat()
    revision = hashlib.sha256(f"{source['id']}:{stat.st_mtime_ns}:{stat.st_size}:{title}:{COVER_LAYOUT_VERSION}".encode()).hexdigest()[:24]
    return storage_path(c, slug).parent / f"cover-{revision}.jpg"


def title_font_key(title):
    """Use the Chinese face when the display face lacks a title glyph."""
    from workflow.make_cover import font
    probe = font("cjk", 64)
    missing = bytes(probe.getmask(chr(0x10FFFF)))
    return "cjk_sc" if any(not ch.isspace() and bytes(probe.getmask(ch)) == missing
                           for ch in title) else "cjk"


def title_layout(title):
    """Fit the title's actual ink (including outline) into one centered line."""
    from workflow.make_cover import font
    key = title_font_key(title)
    for size in range(112, 1, -1):
        face = font(key, size)
        box = face.getbbox(title, stroke_width=2)
        if box[2] - box[0] <= 1660:
            break
    # Align visible ink, rather than the font's advance or side bearings.
    xy = (960 - (box[0] + box[2]) / 2, 930 - box[3])
    return face, xy, box


def render_cover(source, title, output):
    """Compose fresh title text on the master, never on a song's titled export."""
    with Image.open(source) as image:
        image = ImageOps.fit(image.convert("RGB"), (1920, 1080))
    overlay = Image.new("RGBA", image.size)
    draw = ImageDraw.Draw(overlay)
    for y in range(540, 1080):
        draw.line((0, y, 1920, y), fill=(0, 0, 0, round(215 * (y - 540) / 540)))
    face, xy, _ = title_layout(title)
    draw.text(xy, title, font=face, fill="white",
              stroke_width=2, stroke_fill=(0, 0, 0, 180))
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".jpg", delete=False) as temp:
        temporary = Path(temp.name)
    try:
        image.save(temporary, quality=95)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return output


def _extract_ep_year(*values):
    for v in values:
        m = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", str(v or ""))
        if m:
            return m.group(1)
    return ""


def clean_episode_song_title(raw_title):
    """Clean source-title noise (duplicate `ft.`, `(NSFW)`, `(Official Video)`, etc.) while keeping real song titles."""
    t = re.sub(r"\s+", " ", str(raw_title or "")).strip()
    if not t:
        return ""
    # Deduplicate accidental repeated `ft. X ft. X`
    t = re.sub(r"(\b(?:ft\.?|feat\.?)\s+[A-Za-z0-9À-ÿ.\s'&-]+?)\s+\1\b", r"\1", t, flags=re.I)
    # Remove `(featuring X) ft. X` duplication
    t = re.sub(r"\s*\((?:featuring|feat\.?|ft\.?)\s+([^)]+)\)\s*(?:ft\.?|feat\.?)\s+\1\b", r" (feat. \1)", t, flags=re.I)
    t = _EP_NOISE_TAIL_RE.sub("", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -·")
    return t


def needs_chinese_episode_title(
    *,
    title="",
    lang="",
    langs=(),
    subtitle_label="",
    tags=(),
    arc_title="",
    genre="",
):
    """Return True when a collection episode name must carry a Chinese song translation.

    Covers Japanese, Korean, Spanish, French, Italian, Portuguese, German, Russian, Arabic, Latin,
    and game/symphony OSTs; pure English and pure Chinese titles return False.
    """
    lang_set = {str(x).strip().lower() for x in ([lang] + list(langs or [])) if str(x or "").strip()}
    if lang_set & NON_ENGLISH_LANGS:
        return True
    if str(genre or "").strip().lower() == "game_ost":
        return True
    meta_blob = " ".join(str(x or "") for x in (subtitle_label, arc_title, " ".join(str(t) for t in (tags or []))))
    if any(m in meta_blob for m in _NON_EN_SUB_MARKERS):
        return True
    t = str(title or "").strip()
    if _NON_EN_SCRIPT_RE.search(t):
        return True
    # Strip known English/artist accented names before checking Latin diacritics
    t_no_names = re.sub(r"\b(?:beyoncé|rosé|chloé|zoë)\b", "", t, flags=re.I)
    if _NON_EN_DIACRITIC_RE.search(t_no_names):
        return True
    return False


def _attach_cue_year(label, year):
    if not label or not year or _extract_ep_year(label):
        return label
    sep = " " if re.match(r"^[A-Za-z]", label) else ""
    return f"{year}{sep}{label}"


def short_episode_cue(
    *,
    event_zh="",
    event_en="",
    event="",
    source_file="",
    arc_title="",
    intro_perf="",
    year="",
    raw_title="",
):
    """Build an ultra-concise 2–9 char version/event cue for artist singles collections (e.g. `MV`, `2021全英`, `舞蹈练习版`)."""
    arc_str = str(arc_title or "")
    # Extract bracketed prefix `【...】` from archive title if present
    arc_bracket = ""
    m_br = re.match(r"^\s*【([^】]+)】", arc_str)
    if m_br:
        cand = m_br.group(1).strip()
        if cand.casefold() not in _GENERIC_EVENT_VALUES and cand not in ("单曲MV", "单曲视频", "单曲"):
            arc_bracket = cand

    src_name = Path(str(source_file)).stem if source_file else ""
    # Only inspect parenthetical annotations in raw_title (e.g. `(Acoustic)`, `(The Lost Video)`), never plain song words
    raw_parens = " ".join(re.findall(r"[\(\[（]([^)\]）]+)[\)\]）]", str(raw_title or "")))

    ev_candidates = []
    for raw in (event_zh, event_en, event, arc_bracket):
        s = re.sub(r"\s+", " ", str(raw or "")).strip()
        if s and s.casefold() not in _GENERIC_EVENT_VALUES:
            ev_candidates.append(s)

    primary_blob = " | ".join(x for x in (*ev_candidates, src_name, raw_parens) if x)
    intro_head = str(intro_perf or "")[:160]
    eff_year = _extract_ep_year(primary_blob, arc_bracket, year, intro_head, arc_str)

    # 1. Check specific version/stage/award rules on structured primary metadata FIRST
    if primary_blob:
        for pat, label, use_year in _EP_CUE_RULES:
            if pat.search(primary_blob):
                return _attach_cue_year(label, eff_year) if use_year else label

    # 2. Check explicit MV markers in structured primary metadata BEFORE scanning prose intro
    if re.search(r"二维动画|动画.*视觉|animated", intro_head, re.I) and _MV_CUE_RE.search(primary_blob + " " + arc_str):
        return "动画MV"
    if primary_blob and _MV_CUE_RE.search(primary_blob):
        if re.search(r"\bclean\b", raw_parens + " " + src_name, re.I):
            return "洁净版MV"
        return "MV"

    # 3. Scan archive title & intro_perf when structured primary metadata was generic/empty
    fallback_blob = " | ".join(x for x in (arc_str, intro_head) if x)
    if fallback_blob:
        for pat, label, use_year in _EP_CUE_RULES:
            if pat.search(fallback_blob):
                return _attach_cue_year(label, eff_year) if use_year else label
        if re.search(r"二维动画|动画.*视觉|animated", intro_head, re.I):
            return "动画MV"
        if _MV_CUE_RE.search(fallback_blob):
            if re.search(r"\bclean\b", raw_parens + " " + src_name, re.I):
                return "洁净版MV"
            return "MV"

    # 4. Clean short custom event label if present
    for cand in ev_candidates:
        c = re.sub(r"^((?:19|20)\d{2})年\s*", r"\1", cand)
        c = re.sub(r"\s*(?:超清现场|现场演出|官方现场|Live\s+Performance|Live)$", "", c, flags=re.I).strip()
        if 2 <= len(c) <= 10 and not re.search(r"[\(\)]", c):
            return _attach_cue_year(c, eff_year) if not _extract_ep_year(c) else c

    # 5. Fallback: dated live vs generic live
    full_blob = f"{primary_blob} | {fallback_blob}"
    if eff_year and re.search(r"现场|live|concert|tour|show|演唱|演出", full_blob, re.I):
        return f"{eff_year}现场"
    if re.search(r"现场|live|concert|tour|演唱|演出", full_blob, re.I):
        return "现场"
    return "MV"


def short_artist_cue(artist_en="", artist_zh="", nicknames=None):
    """Build compact artist credit for multi-artist collections (`Grammy`, `Super Bowl`)."""
    from workflow.bili_title import _format_artists
    front, _, _, _ = _format_artists(artist_zh, artist_en, nicknames=nicknames, is_mv=False)
    return front or str(artist_zh or artist_en or "").strip()


def _trim_medley_to_fit(base, suffix, limit=EPISODE_TITLE_LIMIT):
    """Fit `{base}{suffix}` within Bilibili's 80-char episode limit without cutting the trailing cue."""
    full = f"{base}{suffix}"
    if len(full) <= limit:
        return full
    budget = limit - len(suffix)
    if budget <= 8:
        return full[:limit]
    if " / " in base:
        parts = [p.strip() for p in base.split(" / ") if p.strip()]
        for n in (3, 2, 1):
            cand = " / ".join(parts[:n]) + " 等串烧"
            if len(cand) <= budget:
                return f"{cand}{suffix}"
    return base[: max(1, budget - 1)].rstrip(" /·-(") + "…" + suffix


def format_collection_episode_title(
    *,
    kind="artist_singles",
    title="",
    title_zh="",
    artist_en="",
    artist_zh="",
    nicknames=None,
    lang="",
    langs=(),
    subtitle_label="",
    tags=(),
    event_zh="",
    event_en="",
    event="",
    source_file="",
    arc_title="",
    intro_perf="",
    year="",
    genre="",
    is_full_concert=False,
    concert_short="",
    manual_display_name="",
    cue_override="",
):
    """Canonical Bilibili collection episode display name (`合集显示名称`, <= 80 chars).

    Rules:
    - Manual `song.json["collection_display_name"]` always wins.
    - Pure English tracks omit redundant Chinese translations in multi-version collections so the
      narrow sidebar keeps the trailing ` · {cue}` visible.
    - Non-English / non-Chinese tracks (Japanese, Korean, Spanish, French, Italian, Portuguese,
      German, etc.) and game OSTs always include their Chinese song title: `{track} {zh}`.
    - `artist_singles`: `{song_base} · {short_cue}` (e.g. `Save Your Tears · 2021全英`).
    - `grammy`: `{song_base} · {artist_short}` (e.g. `Royals · 洛德`).
    - `super_bowl`: `{year}超级碗 · {artist_short}` (e.g. `2013超级碗 · 碧昂丝&真命天女`).
    - `concert`: `{song_base}` (no redundant event suffix; `00_full_concert` keeps `【完整全场】...`).
    """
    if manual_display_name and str(manual_display_name).strip():
        md = str(manual_display_name).strip()
        if not (kind == "super_bowl" and re.fullmatch(r"\d{4}\s*届超级碗中场秀", md)):
            return md[:EPISODE_TITLE_LIMIT]

    if is_full_concert and concert_short:
        return f"【完整全场】{str(concert_short).strip()}"[:EPISODE_TITLE_LIMIT]

    if kind == "super_bowl":
        yr = _extract_ep_year(year, title, arc_title, event_zh, event_en)
        who = cue_override or short_artist_cue(artist_en, artist_zh, nicknames=nicknames)
        head = f"{yr}超级碗" if yr else "超级碗中场秀"
        return (f"{head} · {who}" if who else head)[:EPISODE_TITLE_LIMIT]

    track = clean_episode_song_title(title)
    zh = re.sub(r"\s+", " ", str(title_zh or "")).strip().strip("《》")
    # Only accept zh if it actually contains Chinese characters and differs from track
    if not re.search(r"[\u4e00-\u9fff]", zh) or zh.casefold() == track.casefold():
        zh = ""
    if zh and zh in track:
        zh = ""

    need_zh = needs_chinese_episode_title(
        title=track,
        lang=lang,
        langs=langs,
        subtitle_label=subtitle_label,
        tags=tags,
        arc_title=arc_title,
        genre=genre,
    )
    if need_zh and zh:
        song_base = f"{track} {zh}" if track else zh
    else:
        song_base = track or zh

    if kind == "concert":
        return _trim_medley_to_fit(song_base, "")

    if kind == "grammy":
        who = cue_override or short_artist_cue(artist_en, artist_zh, nicknames=nicknames)
        suffix = f" · {who}" if who else ""
        return _trim_medley_to_fit(song_base, suffix)

    # Default: `artist_singles`
    cue = cue_override or short_episode_cue(
        event_zh=event_zh,
        event_en=event_en,
        event=event,
        source_file=source_file,
        arc_title=arc_title,
        intro_perf=intro_perf,
        year=year,
        raw_title=title,
    )
    suffix = f" · {cue}" if cue else ""
    return _trim_medley_to_fit(song_base, suffix)
