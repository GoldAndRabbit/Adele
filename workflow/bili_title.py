"""Deterministic Bilibili CTR-first title builder (v1.0 Final), independent from Douyin metadata.

Design specification: `docs/design/growth_and_title_optimization.md`.
- Title serves home-feed CTR (no `4K60`, no unrelated `Billboard`/`Grammy`/`欧美现场`, song in `《》`, at most 1 `｜`).
- Search keywords (formal Chinese names, full English tour names, song translations) move to 10–12 Tags + Intro line 1.
- Strict genre isolation (`western_live`, `western_mv`, `kpop`, `jpop`, `game_ost`) and exact 1/2/3/4/5+/Group rules.
"""
import re
import unicodedata

from workflow.templates import (
    MULTI_ARTIST_FOUR_MAX_CHARS,
    MULTI_ARTIST_MAX_LIST,
    TITLE_MAX,
)

if __package__:
    from .artist_nicknames import artist_nicknames
else:
    from artist_nicknames import artist_nicknames

VERSION = "ctr-first-v1.1-20261214"

# Registered groups/bands/artists whose official name contains "&", "," or "and" — never split as multiple soloists.
PROTECTED_ARTIST_NAMES = (
    "Mumford & Sons",
    "Earth, Wind & Fire",
    "Florence & The Machine",
    "Simon & Garfunkel",
    "Daryl Hall & John Oates",
    "Hall & Oates",
    "Tegan and Sara",
    "Tyler, The Creator",
    "Above & Beyond",
    "Chase & Status",
    "Of Monsters and Men",
    "Brooks & Dunn",
    "Dan + Shay",
    "Crosby, Stills, Nash & Young",
)

# Fixed groups/bands treated as one unified performer (never split members, never append "等").
FIXED_GROUP_NAMES = {
    "bts", "blackpink", "hkt48", "akb48", "onerepublic", "coldplay",
    "imagine dragons", "maroon 5", "u2", "queen", "linkin park",
    "daft punk", "metallica", "the beatles", "beatles", "one direction",
    "destiny's child", "red hot chili peppers", "justice", "disturbed",
    "newjeans", "aespa", "twice", "seventeen", "stray kids", "bigbang",
    "yoasobi", "mumford & sons", "florence & the machine",
}

_KPOP_ARTISTS = {
    "blackpink", "bts", "lisa", "jennie", "rosé", "rose", "jisoo",
    "newjeans", "aespa", "twice", "seventeen", "stray kids", "bigbang",
    "jungkook", "jung kook", "jimin", "v", "suga", "rm", "j-hope", "jin",
    "粉墨", "防弹少年团", "丽莎",
}
_JPOP_ARTISTS = {
    "hkt48", "akb48", "nogizaka46", "yoasobi", "ado", "kenshi yonezu",
    "米津玄师", "藤井风", "fujii kaze", "radwimps", "official higedandism",
    "babymetal", "one ok rock",
}
_GAME_OST_RE = re.compile(
    r"dark\s*souls|bloodborne|elden\s*ring|hollow\s*knight|sekiro|final\s*fantasy|genshin|monster\s*hunter"
    r"|黑暗之魂|黑魂|血源诅咒|艾尔登法环|只狼|游戏原声|交响乐团|管弦乐|recording\s+session",
    re.I,
)
_MV_RE = re.compile(
    r"(?:^|\b)(?:mv|official\s*(?:hd\s*|4k\s*|music\s*)?video|video\s*oficial|music\s*video|music\s*film)(?:\b|$)|官方\s*MV|音乐录影带|棚拍",
    re.I,
)
_STRONG_EVENT_RE = re.compile(
    r"永恒阳光|eternal\s*sunshine\s*tour|时代巡演|eras\s*tour|超级碗|super\s*bowl|halftime\s*show"
    r"|格莱美|grammy|科切拉|coachella|全英音乐奖|brit\s*awards|奥斯卡|oscars?|academy\s*awards"
    r"|game\s*awards|\btga\b|维密|victoria'?s?\s*secret|glastonbury|格拉斯顿|巡演|\btour\b"
    r"|chromatica\s*ball|renaissance|cowboy\s*carter|after\s*hours|radical\s*optimism|mayhem|vmas?",
    re.I,
)

# Concise Chinese event display names for common English concert/festival labels.
_EVENT_ZH_MAP = (
    (re.compile(r"eternal\s*sunshine\s*tour", re.I), "永恒阳光巡演"),
    (re.compile(r"eras\s*tour", re.I), "时代巡演"),
    (re.compile(r"super\s*bowl.*halftime|super\s*bowl", re.I), "超级碗中场秀"),
    (re.compile(r"grammy", re.I), "格莱美"),
    (re.compile(r"coachella", re.I), "科切拉音乐节"),
    (re.compile(r"glastonbury|格拉斯顿伯里", re.I), "格拉斯顿伯里音乐节"),
    (re.compile(r"the\s*game\s*awards|游戏大奖|tga盛典|\btga\b", re.I), "TGA"),
    (re.compile(r"victoria'?s?\s*secret", re.I), "维密大秀"),
    (re.compile(r"brit\s*awards", re.I), "全英音乐奖"),
    (re.compile(r"an\s+audience\s+with\s+adele", re.I), "与阿黛尔共度夜晚"),
    (re.compile(r"one\s+night\s+only|一夜限定", re.I), "一夜限定演唱会"),
    (re.compile(r"an\s+evening\s+with\s+dua\s+lipa", re.I), "伦敦之夜专场"),
    (re.compile(r"live\s*from\s*mexico|mexico\s*city", re.I), "墨西哥站"),
    (re.compile(r"live\s*from\s*madrid", re.I), "马德里演唱会"),
    (re.compile(r"el\s*dorado|黄金国", re.I), "黄金国世界巡演"),
    (re.compile(r"mayhem\s*on\s*the\s*beach|里约.*海滩", re.I), "里约海滩演唱会"),
    (re.compile(r"monster\s*ball|麦迪逊广场花园", re.I), "麦迪逊广场花园巡演"),
    (re.compile(r"lollapalooza\s*brasil|lollapalooza\s*brazil|巴西\s*lollapalooza", re.I), "巴西Lollapalooza音乐节"),
    (re.compile(r"lollapalooza\s*chile|智利\s*lollapalooza", re.I), "智利Lollapalooza音乐节"),
    (re.compile(r"lollapalooza", re.I), "Lollapalooza音乐节"),
    (re.compile(r"austin\s*city\s*limits|\bacl\b", re.I), "奥斯汀ACL音乐节"),
    (re.compile(r"lowlands", re.I), "荷兰Lowlands音乐节"),
    (re.compile(r"\breading\b", re.I), "英国Reading音乐节"),
    (re.compile(r"tiny\s*desk", re.I), "Tiny Desk音乐会"),
    (re.compile(r"bbc\s*(?:radio\s*1\s*)?live\s*lounge", re.I), "BBC Live Lounge"),
    (re.compile(r"the\s*first\s*take|\bthe\s+firs\b", re.I), "THE FIRST TAKE"),
    (re.compile(r"iheartradio", re.I), "iHeartRadio音乐节"),
    (re.compile(r"jimmy\s*kimmel", re.I), "鸡毛秀"),
    (re.compile(r"tonight\s*show|jimmy\s*fallon", re.I), "法伦今夜秀"),
    (re.compile(r"saturday\s*night\s*live|\bsnl\b", re.I), "SNL"),
    (re.compile(r"royal\s*albert\s*hall", re.I), "皇家阿尔伯特厅"),
    (re.compile(r"chromatica\s*ball", re.I), "Chromatica巡演"),
    (re.compile(r"anger\s*management\s*tour", re.I), "愤怒管理巡演"),
    (re.compile(r"one\s*night\s*in\s*malibu", re.I), "马里布之夜"),
    (re.compile(r"cma\s*awards|美国乡村音乐协会奖", re.I), "美国乡村音乐奖"),
)


_NICKNAME_REMAP = {
    "盆栽哥": "盆栽",
    "插排姐": "插排",
}

_FEAT_PAREN_RE = re.compile(
    r"\s*[\(\[]\s*(?:ft\.?|feat\.?|featuring|with)\s+([^)\]]+)[\)\]]",
    re.I,
)
_FEAT_TAIL_RE = re.compile(
    r"\s+\b(?:ft\.?|feat\.?|featuring)\s+([^(\[\|]+?)(?=\s+[-–—]\s+|\s*[\(\[\|]|$)",
    re.I,
)
_COLLAB_INTRO_WORDS = ("合作", "合唱", "同台", "携手", "对唱", "联手", "助阵", "两位", "三位", "四位")


def normalize_nickname(nick):
    s = str(nick or "").strip()
    return _NICKNAME_REMAP.get(s, s)


def strip_featured_from_title(title):
    """Remove `ft./feat./featuring/with <artists>` segments (including duplicates) from a song title."""
    s = re.sub(r"\s+", " ", str(title or "")).strip()
    if not s:
        return ""
    for _ in range(4):
        prev = s
        s = _FEAT_PAREN_RE.sub("", s)
        s = _FEAT_TAIL_RE.sub("", s)
        s = re.sub(r"\s{2,}", " ", s).strip(" -·,/")
        if s == prev:
            break
    # Clean stray unmatched closing/opening brackets left by malformed source titles like `(ft. Quavo)` inside parens
    while s.endswith(")") and s.count(")") > s.count("("):
        s = s[:-1].rstrip(" -·,/")
    while s.endswith("]") and s.count("]") > s.count("["):
        s = s[:-1].rstrip(" -·,/")
    return s or str(title or "").strip()


def extract_collab_metadata(artist_en, title, *, intro="", tags=None, explicit_artists=None, allow_intro_collab=True):
    """Canonical multi-artist & clean-title extractor shared by titles, covers, and offline bundle JSON.

    Collects credited artists from `explicit_artists`, `artist_en`, `ft./feat./with` in `title`,
    and (when `allow_intro_collab=True`, e.g. MVs/singles) explicit collaboration mentions in the
    first sentence of `intro` (catching un-credited collabs like Drake's `Forever` with Kanye West,
    Lil Wayne & Eminem).
    """
    raw_list = []
    if explicit_artists and isinstance(explicit_artists, (list, tuple)):
        for a in explicit_artists:
            raw_list.extend(split_artist_names(a))
    raw_list.extend(split_artist_names(artist_en))

    t = str(title or "")
    for pat in (_FEAT_PAREN_RE, _FEAT_TAIL_RE):
        for m in pat.finditer(t):
            chunk = m.group(1).strip()
            chunk = re.sub(
                r"\b(?:remix|live|version|ver\.?|official|video|mv|audio)\b.*$",
                "",
                chunk,
                flags=re.I,
            ).strip(" -·,)")
            for p in re.split(r"\s*(?:[&,×]|\band\b)\s*", chunk, flags=re.I):
                p = p.strip(" .)")
                if p and len(p) <= 32:
                    raw_list.append(p)

    # Detect un-credited all-star collabs / remixes (e.g. Forever -> Drake, Kanye West, Lil Wayne, Eminem)
    # ONLY on MVs/singles (never inject original studio collaborators into a solo tour live performance!).
    first_sent = str(intro or "").split("。")[0] if (allow_intro_collab and intro) else ""
    if first_sent and any(w in first_sent for w in _COLLAB_INTRO_WORDS):
        from workflow.artist_nicknames import NICKNAMES, normalize as _norm_artist
        tags_norm = {_norm_artist(str(tg)) for tg in (tags or []) if isinstance(tg, str) and tg.strip()}
        found_spans = []
        # Match longest known artist names first so "Kanye" never double-matches inside "Kanye West"
        for known in sorted(NICKNAMES.keys(), key=len, reverse=True):
            if len(known) < 2:
                continue
            for m in re.finditer(r"(?<![A-Za-z0-9])" + re.escape(known) + r"(?![A-Za-z0-9])", first_sent, flags=re.I):
                s0, e0 = m.start(), m.end()
                if any(not (e0 <= os0 or s0 >= oe0) for os0, oe0, _ in found_spans):
                    continue
                if not tags_norm or _norm_artist(known) in tags_norm or len(known) >= 5:
                    found_spans.append((s0, e0, known))
                    break
        # Reject noisy mega-lists (>5 names in a summary sentence)
        if 1 <= len(found_spans) <= 5:
            found_spans.sort(key=lambda x: x[0])
            for _, _, known in found_spans:
                raw_list.append(known)

    artists = []
    seen = set()
    for a in raw_list:
        cleaned = re.sub(r"\s+", " ", str(a or "")).strip()
        if not cleaned:
            continue
        k = cleaned.casefold()
        if k not in seen:
            seen.add(k)
            artists.append(cleaned)

    nicks = []
    seen_n = set()
    for a in artists:
        ns = [normalize_nickname(n) for n in artist_nicknames(a) if n]
        lbl = ns[0] if ns else a
        if lbl and lbl.casefold() not in seen_n:
            seen_n.add(lbl.casefold())
            nicks.append(lbl)

    return {
        "clean_title": strip_featured_from_title(t),
        "artists": artists,
        "artist_count": len(artists),
        "artists_nicknames": nicks,
    }


def split_artist_names(english_artist):
    """Split collaboration credits into individual artist names while keeping registered band names intact."""
    text = re.sub(r"\s+", " ", str(english_artist or "")).strip()
    if not text:
        return []
    protected = text
    placeholders = {}
    for idx, band in enumerate(PROTECTED_ARTIST_NAMES):
        token = f"\ue000{idx}\ue001"
        new_protected = re.sub(re.escape(band), token, protected, flags=re.I)
        if new_protected != protected:
            m = re.search(re.escape(band), protected, flags=re.I)
            placeholders[token] = m.group(0) if m else band
            protected = new_protected
    artist_separator = r"\s*&\s*|、|，|;|\s+(?:feat\.?|ft\.?|featuring|with)\s+|\s+(?:feat\.|ft\.)(?=\S)|\s+x\s+"
    if "&" in protected or "," in protected:
        artist_separator += r"|,\s+(?!Jr\.?(?:\s|$))"
    raw_parts = re.split(artist_separator, protected, flags=re.I)
    out = []
    seen = set()
    for part in raw_parts:
        name = part.strip()
        for token, orig in placeholders.items():
            name = name.replace(token, orig)
        name = name.strip()
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            out.append(name)
    return out


def event_in_title(title, event):
    """Recognize the same event with the year before or after its name."""
    year_pattern = r"(?<!\d)(?:19|20)\d{2}(?!\d)"

    def parts(value):
        value = str(value or "").casefold()
        years = set(re.findall(year_pattern, value))
        name = re.sub(r"\s+", "", re.sub(year_pattern, "", value))
        return name, years

    title_name, title_years = parts(title)
    event_name, event_years = parts(event)
    return bool(event_name and event_name in title_name and event_years <= title_years)


def posting_artist(song, info):
    """Use the registered Chinese credit when a model repeats the English name."""
    english = song.get("artist") or info.get("artist") or ""
    chinese = song.get("artist_zh") or ""
    normalized = lambda text: re.sub(r"\s+", " ", str(text)).strip().casefold()
    if (
        normalized(english) == normalized(info.get("artist") or "")
        and not re.search(r"[\u3400-\u9fff]", chinese)
    ):
        chinese = info.get("artist_zh") or chinese
    return chinese, english


SUBTITLE_LABELS = {
    "en": "中英字幕",
    "fr": "中法字幕",
    "es": "中西字幕",
    "ja": "中日字幕",
    "ko": "中韩字幕",
    "pt": "中葡字幕",
    "it": "中意字幕",
    "de": "中德字幕",
    "ru": "中俄字幕",
    "ar": "中阿字幕",
    "zh": "中文字幕",
}

_LYRIC_STOPWORDS = {
    "en": {"the","and","you","that","this","with","for","are","was","have","your","from","what","just","know","like","when","they","been","will","would","could","should","about","there","their","where","never","gonna","wanna","cause","yeah","don","can","ain","isn","didn","won","wasn","couldn","i'm","you're","we're","it's","that's","don't","can't","won't","didn't","ain't","all","not","but","out","now","see","get","got","let","say","one","two","my","me","we","us","he","she","her","his","him","our","who","why","how"},
    "fr": {"le","la","les","des","une","un","est","dans","pour","pas","mais","qui","que","avec","tout","tous","plus","bien","fait","faire","suis","sont","être","avoir","nous","vous","ils","elles","elle","mon","ton","son","mes","tes","ses","moi","toi","lui","leur","sur","sous","sans","chez","quand","comme","rien","jamais","toujours","encore","ici","où","c'est","j'ai","d'un","d'une","l'amour","n'est","qu'on","qu'il","qu'elle","t'es","m'a","s'est","verra","vie","coeur","cœur","temps","nuit","jour"},
    "es": {"el","la","los","las","una","uno","que","por","para","con","sin","pero","como","cómo","todo","toda","todos","más","mas","muy","soy","eres","está","esta","están","estoy","tengo","tienes","tiene","quiero","quieres","puedo","puede","nada","nunca","siempre","ahora","aquí","aqui","donde","dónde","cuando","cuándo","quien","quién","porque","también","solo","sólo","mi","mis","tu","tus","su","sus","nos","ellos","ellas","ella","yo","tú","te","ti","me","se","del","al","amor","corazón","corazon","vida","noche","días","ojos","beso","besos","fuego","cielo","cuerpo","fuerte","oye"},
    "pt": {"não","nao","você","voce","vocês","eu","com","pra","para","tudo","mais","meu","minha","meus","minhas","seu","sua","seus","suas","isso","esse","essa","aqui","agora","sempre","nunca","muito","muita","quando","onde","quem","porque","também","tambem","então","entao","assim","ainda","bem","bom","boa","fazer","quero","posso","estou","está","são","sao","foi","era","tem","ter","dar","ver","vai","vou","uma","uns","umas","dos","das","nos","nas","pelo","pela","coração","coracao","saudade"},
    "it": {"che","non","per","una","uno","con","sono","sei","siamo","siete","più","piu","tutto","tutta","tutti","mio","mia","miei","tuo","tua","suo","sua","noi","voi","loro","questo","questa","quello","quella","come","quando","dove","perché","perche","anche","ancora","sempre","mai","ora","qui","così","cosi","cosa","bene","male","vita","cuore","amore","notte","giorno","occhi","mani","senza","dentro","fuori","sopra","sotto","degli","delle","nella","nello","dalla","dallo","alla","allo"},
    "de": {"ich","und","nicht","das","der","die","den","dem","des","ein","eine","einen","einem","einer","ist","sind","war","waren","bin","bist","wir","ihr","sie","mit","für","fuer","auf","aus","bei","von","vor","nach","über","ueber","unter","durch","gegen","ohne","aber","oder","wenn","weil","dass","noch","schon","immer","nie","hier","jetzt","mein","meine","dein","deine","sein","seine","unser","euer","mich","dich","sich","mir","dir","uns","euch","kann","will","muss","soll","weiß","weiss","liebe","herz","nacht","welt","leben"},
}


def detect_lyric_language(text):
    """Detect actual primary lyric language from real aligned lyrics (`en`/`fr`/`es`/`ja`/`ko`/`pt`/`it`/`de`/`ru`/`ar`/`zh`)."""
    if not text or len(str(text).strip()) < 15:
        return None
    s = str(text)
    hangul = len(re.findall(r"[\uac00-\ud7af]", s))
    kana = len(re.findall(r"[\u3040-\u30ff]", s))
    han = len(re.findall(r"[\u4e00-\u9fff]", s))
    cyr = len(re.findall(r"[\u0400-\u04ff]", s))
    arab = len(re.findall(r"[\u0600-\u06ff]", s))
    latin = len(re.findall(r"[A-Za-zÀ-ÿ]", s))
    total = hangul + kana + han + cyr + arab + latin
    if total < 10:
        return None
    if kana >= 10 and (kana + han) / total >= 0.25:
        return "ja"
    if hangul >= 10 and hangul / total >= 0.20:
        return "ko"
    if cyr >= 15 and cyr / total >= 0.30:
        return "ru"
    if arab >= 15 and arab / total >= 0.30:
        return "ar"
    if han >= 15 and han / total >= 0.40 and kana < 5:
        return "zh"

    tokens = re.findall(r"[a-zà-ÿ']+", s.lower())
    if len(tokens) < 12:
        return None
    scores = {lang: sum(1 for tok in tokens if tok in words) for lang, words in _LYRIC_STOPWORDS.items()}
    low = s.lower()
    # Cap diacritic bonus so a single repeated loanword (e.g. "Scheiße" in an English song) never overrides real English lyrics
    scores["es"] += min(12, len(re.findall(r"[ñ¿¡]", low)) * 2)
    scores["fr"] += min(10, len(re.findall(r"[œùêèàç]", low)) * 1.0)
    scores["pt"] += min(12, len(re.findall(r"[ãõ]", low)) * 3)
    scores["de"] += min(8, len(re.findall(r"[äöü]", low)) * 1.5)

    en_s = scores["en"]
    best_non_en = max(("fr", "es", "pt", "it", "de"), key=lambda l: scores[l])
    if scores[best_non_en] >= 8 and scores[best_non_en] >= en_s * 1.25:
        return best_non_en
    return "en"


def subtitle_label_for_dir(directory, *, genre=None):
    """Resolve accurate subtitle language tag from actual aligned lyrics on disk (never mislabel French/Spanish as 中英字幕)."""
    import json
    from pathlib import Path
    d = Path(directory)
    text = ""
    res_p = d / "subs/translation/result.json"
    if res_p.is_file():
        try:
            rj = json.loads(res_p.read_text())
            units = rj.get("units") or []
            text = " ".join(str(u.get("orig") or "") for u in units if isinstance(u, dict))
        except Exception:
            text = ""
    if not text:
        for cand in (d / "subs/lyrics.txt", d / "subs/final_refined.ass"):
            if cand.is_file():
                try:
                    raw = cand.read_text(errors="ignore")
                    if cand.suffix == ".ass":
                        lines = [re.sub(r"\{[^}]*\}", "", l.split(",", 9)[-1]).split("\\N")[0]
                                 for l in raw.splitlines() if l.startswith("Dialogue:")]
                        text = " ".join(lines)
                    else:
                        text = raw
                    if text.strip():
                        break
                except Exception:
                    pass
    lang = detect_lyric_language(text)
    if lang:
        return SUBTITLE_LABELS.get(lang, "双语字幕")
    if genre == "jpop":
        return "中日字幕"
    if genre == "kpop":
        return "中字无损音质"
    if genre == "game_ost":
        return "Hi-Res无损"
    return "中英字幕"


def detect_content_genre(artist_en="", artist_zh="", event_en="", event_zh="", song="", slug=""):
    """Classify content into strict genre buckets so non-Western works never inherit Western/Grammy/Billboard copy."""
    all_text = f"{artist_en} {artist_zh} {event_en} {event_zh} {song} {slug}"
    if _GAME_OST_RE.search(all_text):
        return "game_ost"
    names = [n.casefold() for n in split_artist_names(artist_en)]
    zh_low = str(artist_zh or "").casefold()
    if any(n in _JPOP_ARTISTS for n in names) or any(k in zh_low for k in ("hkt48", "akb48", "米津玄师", "日本女团")) or re.search(r"公演|ライブ|日本女团", all_text):
        return "jpop"
    if any(n in _KPOP_ARTISTS for n in names) or any(k in zh_low for k in ("粉墨", "防弹少年团", "丽莎")):
        return "kpop"
    ev_text = f"{event_en} {event_zh}".strip()
    if _MV_RE.search(ev_text) or ev_text.strip() in ("单曲", "MV", "官方MV"):
        return "western_mv"
    return "western_live"


def is_strong_event(event_zh="", event_en=""):
    return bool(_STRONG_EVENT_RE.search(f"{event_zh} {event_en}"))


def _extract_year(*values):
    for v in values:
        m = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", str(v or ""))
        if m:
            return m.group(1)
    return ""


def _attach_year(label, year):
    if not label:
        return label
    existing = _extract_year(label)
    if existing:
        # Normalize trailing 4-digit year to the front: "格莱美颁奖礼2017" -> "2017格莱美颁奖礼",
        # "Live in LA, 2019" -> "2019 Live in LA". Keep natural English phrases like "Class of 2020".
        m_tail = re.match(r"^(.*?)[\s,，·\-]*((?:19|20)\d{2})$", label.strip())
        if m_tail and not re.match(r"^(?:19|20)\d{2}", label.strip()):
            base = m_tail.group(1).strip(" ,，·-")
            yr = m_tail.group(2)
            if base and not re.search(r"\b(?:of|watch|to|in|for)\s*$", base, re.I):
                if base in ("现场", "现场版", "Live", "live"):
                    return yr
                sep = " " if (re.match(r"^[A-Za-z]", base) and not re.search(r"[\u3400-\u9fff]", base)) else ""
                return f"{yr}{sep}{base}"
        return label
    if not year:
        return label
    # Add space only for pure-ASCII event names ("2026 SNL", "2026 THE FIRST TAKE"); keep Chinese-containing labels tight ("2026TGA盛典", "2026奥斯汀ACL音乐节")
    sep = " " if (re.match(r"^[A-Za-z]", label) and not re.search(r"[\u3400-\u9fff]", label)) else ""
    return f"{year}{sep}{label}"


# Formal Chinese artist translations for search discoverability in title tail (`｜Beyoncé 碧昂丝 ...`).
_FORMAL_ARTIST_ZH = {
    "beyonce": "碧昂丝", "ariana grande": "爱莉安娜·格兰德", "taylor swift": "泰勒·斯威夫特",
    "olivia rodrigo": "奥利维亚·罗德里戈", "ed sheeran": "艾德·希兰", "dua lipa": "杜阿·利帕",
    "adele": "阿黛尔", "eminem": "埃米纳姆", "rihanna": "蕾哈娜", "lady gaga": "嘎嘎小姐",
    "bruno mars": "布鲁诺·马尔斯", "chappell roan": "查普尔·罗恩", "katy perry": "凯蒂·佩里",
    "billie eilish": "比莉·艾利什", "the weeknd": "威肯", "justin bieber": "贾斯汀·比伯",
    "sabrina carpenter": "萨布丽娜·卡彭特", "shakira": "夏奇拉", "lorde": "洛德",
    "lana del rey": "拉娜·德雷", "miley cyrus": "麦莉·赛勒斯", "selena gomez": "赛琳娜·戈麦斯",
    "drake": "德雷克", "kendrick lamar": "肯德里克·拉马尔", "post malone": "波兹·马龙",
    "charlie puth": "查理·普斯", "harry styles": "哈里·斯泰尔斯", "sam smith": "萨姆·史密斯",
    "coldplay": "酷玩乐队", "imagine dragons": "梦龙乐队", "maroon 5": "魔力红",
    "kanye west": "坎耶·韦斯特", "nicki minaj": "妮琪·米娜", "justin timberlake": "贾斯汀·汀布莱克",
    "bad bunny": "坏兔子", "bts": "防弹少年团", "blackpink": "粉墨", "john legend": "约翰·传奇",
    "shawn mendes": "肖恩·蒙德兹", "camila cabello": "卡米拉·卡贝洛", "cardi b": "卡迪·B",
    "madonna": "麦当娜", "michael jackson": "迈克尔·杰克逊", "elton john": "埃尔顿·约翰",
    "lisa": "丽莎", "jennie": "珍妮", "rose": "朴彩英",
}


def _lookup_formal_zh(en_name):
    norm = "".join(c for c in unicodedata.normalize("NFKD", str(en_name or "").strip().casefold()) if not unicodedata.combining(c))
    return _FORMAL_ARTIST_ZH.get(norm, "")


def _compact_song_slug(raw_song):
    """Build search-friendly lowercase alphanumeric song slug (`Galway Girl` -> `galwaygirl`, `Broken-Hearted Girl` -> `brokenheartedgirl`).

    Returns empty string for pure CJK titles or single-word ASCII titles that already match verbatim (`Hello` -> `""`).
    """
    text = re.sub(r"\s+", " ", str(raw_song or "")).strip()
    if not text:
        return ""
    first = text.split(" / ")[0].strip()
    first = re.sub(r"等串烧$", "", first).strip()
    ascii_first = "".join(c for c in unicodedata.normalize("NFKD", first.lower()) if not unicodedata.combining(c))
    compact = re.sub(r"[^a-z0-9]+", "", ascii_first)
    if not compact or not re.search(r"[a-z]", compact):
        return ""
    if compact == ascii_first:
        return ""
    if len(compact) > 36:
        return ""
    return compact


def compact_artist_slug(name):
    """Return lowercase no-space artist slug ONLY when the English artist name has 2+ words.

    Examples:
        `Chappell Roan` -> `chappellroan`
        `Olivia Rodrigo` -> `oliviarodrigo`
        `Dua Lipa` -> `dualipa`
        `Ariana Grande` -> `arianagrande`
        `Adele` / `Beyoncé` / `Drake` / `OneRepublic` -> `""`
    """
    text = re.sub(r"\s+", " ", str(name or "")).strip()
    if not text:
        return ""
    ascii_norm = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    space_tokens = [tok for tok in re.split(r"\s+", ascii_norm) if re.search(r"[a-z0-9]", tok)]
    if len(space_tokens) < 2:
        return ""
    compact = re.sub(r"[^a-z0-9]+", "", ascii_norm)
    if not compact or not re.search(r"[a-z]", compact) or len(compact) > 32:
        return ""
    return compact


def _compact_artist_slugs(names):
    out = []
    seen = set()
    for n in names or []:
        s = compact_artist_slug(n)
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _short_event_label(event_zh, event_en, *, year=""):
    zh = re.sub(r"\s+", " ", str(event_zh or "")).strip()
    en = re.sub(r"\s+", " ", str(event_en or "")).strip()
    # Ignore placeholder / MV markers
    if zh in ("单曲", "选品流单曲", "MV", "官方MV", "官方 MV", "现场", "现场版"):
        zh = ""
    if _MV_RE.fullmatch(en) or en.lower() in ("single", "live", "live performance"):
        en = ""
    # Normalize "2026年XXX" -> "2026XXX" and strip leading "Artist - " prefixes
    zh = re.sub(r"^((?:19|20)\d{2})年\s*", r"\1", zh)
    zh = re.sub(r"^[A-Za-z][A-Za-z0-9\s.'&]{1,28}\s*[-–—]\s*", "", zh).strip()
    en = re.sub(r"^[A-Za-z][A-Za-z0-9\s.'&]{1,28}\s*[-–—]\s*", "", en).strip()
    chosen = zh
    # Map well-known concerts/festivals/specials to concise canonical Chinese labels
    if chosen:
        for pat, mapped in _EVENT_ZH_MAP:
            if pat.search(chosen):
                # Preserve existing concise Chinese labels with city/edition info (e.g. "2024温哥华收官场", "愤怒管理巡演第二季·底特律站")
                if re.search(r"[\u3400-\u9fff]", chosen) and not re.search(r"[A-Za-z]{4,}", chosen) and len(chosen) <= 18 and not any(k in chosen for k in ("阿黛尔", "音乐节", "游戏大奖", "TGA盛典")):
                    break
                ev_yr = _extract_year(chosen)
                chosen = _attach_year(mapped, ev_yr)
                break
        else:
            if re.search(r"^[A-Za-z0-9'\-\s]{6,}\s+([\u3400-\u9fff].{1,16})$", chosen):
                m_tail = re.search(r"([\u3400-\u9fff][^\s]{1,16})$", chosen)
                if m_tail:
                    chosen = m_tail.group(1)
    if not chosen and en:
        for pat, mapped in _EVENT_ZH_MAP:
            if pat.search(en):
                chosen = mapped
                break
        if not chosen:
            chosen = en
    if not chosen:
        return ""
    # Strip trailing generic "现场" / "Live" so appending "超清现场" never duplicates
    chosen = re.sub(r"(?:超清现场|神级现场|高能现场|欧美现场|现场版|现场)$", "", chosen).strip()
    if not chosen:
        return ""
    # Attach year cleanly for all concrete events when missing
    return _attach_year(chosen, year)


def _is_mv_event(event_zh, event_en):
    ev = f"{event_zh} {event_en}".strip()
    return bool(_MV_RE.search(ev) or ev in ("单曲", "MV", "官方MV", "官方 MV"))


def _format_artists(artist_zh, artist_en, *, nicknames=None, is_mv=False):
    """Return `(front_label, tail_en, count)` following exact v1.0 1/2/3/4/5+/Group collaboration rules."""
    clean = lambda s: re.sub(r"\s+", " ", str(s or "")).strip()
    en_raw = clean(artist_en)
    zh_raw = clean(artist_zh)
    if en_raw == "Disturbed" and zh_raw in ("", "Disturbed"):
        zh_raw = "骚动乐团"
    if zh_raw.casefold() == en_raw.casefold() and not re.search(r"[\u3400-\u9fff]", zh_raw):
        zh_raw = ""

    names = split_artist_names(en_raw)
    if not names and zh_raw:
        names = [zh_raw]
    if not names:
        return "", "", "", 0

    has_generic_friends = any(n.casefold() == "friends" for n in names[1:])
    if has_generic_friends:
        names = [names[0]]

    # Parse optional formal Chinese credits aligned with `names` (NEVER split single artist like "共和时代" on "和"!)
    if len(names) <= 1:
        zh_parts = [zh_raw.removesuffix("等").strip()] if zh_raw else []
    else:
        zh_sep = r"\s*&\s*|、|，|;|,\s+" if re.search(r"&|、|，|;|,\s+", zh_raw) else r"\s*&\s*|、|，|;|与|和|,\s+"
        zh_parts = [p.strip().removesuffix("等").strip() for p in re.split(zh_sep, zh_raw) if p.strip()]
    cleaned_zh = []
    for zp in zh_parts:
        for ep in names:
            if ep and not re.search(r"[\u3400-\u9fff]", ep) and re.search(r"[\u3400-\u9fff]", zp):
                zp = re.sub(r"(?<!\S)" + re.escape(ep) + r"(?=\s|$)", "", zp, flags=re.I).strip()
        if zp:
            cleaned_zh.append(zp)

    curated = [nicknames] if isinstance(nicknames, str) else list(nicknames or [])
    curated = [normalize_nickname(c) for c in curated if isinstance(c, str) and c.strip()]

    def _label_for(idx, en_name):
        aligned_zh = cleaned_zh[idx] if (len(cleaned_zh) == len(names) and idx < len(cleaned_zh) and cleaned_zh[idx]) else ""
        # Fixed groups/bands keep their iconic band/group identity cleanly
        if en_name.casefold() in FIXED_GROUP_NAMES:
            nicks = [normalize_nickname(n) for n in artist_nicknames(en_name) if n.casefold() != en_name.casefold()]
            # Keep uppercase ASCII group names (BTS, BLACKPINK, HKT48, U2) directly if recognizable
            if en_name.upper() in ("BTS", "BLACKPINK", "HKT48", "AKB48", "U2"):
                return en_name.upper()
            if nicks:
                return nicks[0]
            return aligned_zh or en_name
        if idx < len(curated):
            return curated[idx]
        nicks = [normalize_nickname(n) for n in artist_nicknames(en_name) if n.casefold() != en_name.casefold()]
        if nicks:
            return nicks[0]
        if aligned_zh:
            return aligned_zh
        return en_name

    # Single performer / fixed group
    if len(names) == 1:
        lead_en = names[0]
        front = _label_for(0, lead_en)
        zh_formal = (cleaned_zh[0] if cleaned_zh else "") or _lookup_formal_zh(lead_en)
        if zh_formal and zh_formal.casefold() in (front.casefold(), lead_en.casefold()):
            zh_formal = _lookup_formal_zh(lead_en)
            if zh_formal and zh_formal.casefold() in (front.casefold(), lead_en.casefold()):
                zh_formal = ""
        if has_generic_friends:
            front = f"{front}等"
            tail_en = f"{lead_en}等"
        else:
            tail_en = lead_en if front.casefold() != lead_en.casefold() else ""
        return front, tail_en, zh_formal, 1

    labels = []
    for idx, ep in enumerate(names):
        lbl = _label_for(idx, ep)
        if lbl and lbl not in labels:
            labels.append(lbl)

    # Formal Chinese names distinct from front nicknames for search discoverability
    zh_distinct = [z for z in cleaned_zh if z and z not in labels and re.search(r"[\u3400-\u9fff]", z)]
    if not zh_distinct:
        for ep in names:
            fz = _lookup_formal_zh(ep)
            if fz and fz not in labels and fz not in zh_distinct:
                zh_distinct.append(fz)
    tail_zh = " ".join(zh_distinct[:2]) if len(names) == 2 else ""

    n = len(names)
    if n == 2:
        front = f"{labels[0]}&{labels[1]}" if len(labels) >= 2 else labels[0]
        sep = " ft. " if is_mv else " & "
        tail_en = sep.join(names[:2])
    elif n == 3:
        front = "&".join(labels[:3])
        tail_en = " ".join(names[:3])
    elif n == 4:
        four = "&".join(labels[:4])
        if len(four.replace("&", "")) <= MULTI_ARTIST_FOUR_MAX_CHARS:
            front = four
        else:
            front = "&".join(labels[:3]) + "等"
        tail_en = " ".join(names[:4])
    else:
        # 5+ non-group artists: top 2-3 headliners + "等"
        three = "&".join(labels[:3])
        front = (three if len(three.replace("&", "")) <= 8 else "&".join(labels[:2])) + "等"
        tail_en = ""
    return front, tail_en, tail_zh, n


def build_title(
    artist_zh,
    artist_en,
    song,
    song_zh,
    event_zh,
    event_en,
    subs=None,
    *,
    year=None,
    nicknames=None,
    limit=TITLE_MAX,
    genre=None,
    title_mode=None,
    slug="",
    subtitle_label=None,
):
    """Build deterministic CTR-first v1.0 Bilibili title (no `4K60`, no unrelated `Billboard`/`Grammy`)."""
    clean = lambda v: re.sub(r"\s+", " ", str(v or "")).strip()
    raw_track = clean(song)
    collab = extract_collab_metadata(artist_en, raw_track)
    track = collab["clean_title"] or raw_track
    eff_artist_en = " & ".join(collab["artists"]) if collab["artists"] else artist_en
    translated = clean(song_zh).strip("《》")
    if translated.casefold() == track.casefold():
        translated = ""

    # Medley formatting: preserve complete first song + 等串烧
    tracks = [p.strip() for p in track.split(" / ") if p.strip()]
    if len(tracks) > 1:
        track = tracks[0] + "等串烧"
        translations = [p.strip() for p in re.split(r"\s*[/／]\s*", translated) if p.strip()]
        if len(translations) > 1:
            translated = translations[0] + "等串烧"

    ev_zh = clean(event_zh)
    ev_en = clean(event_en)
    if ev_en.casefold() == ev_zh.casefold():
        ev_zh = ev_zh if re.search(r"[\u3400-\u9fff]", ev_zh) else ""
        if ev_zh:
            ev_en = ""

    eff_year = _extract_year(year, ev_zh, ev_en, track, translated)
    is_mv = _is_mv_event(ev_zh, ev_en)
    eff_genre = genre or detect_content_genre(eff_artist_en, artist_zh, ev_en, ev_zh, track, slug)

    front_artist, tail_en, tail_zh, artist_count = _format_artists(
        artist_zh, eff_artist_en, nicknames=nicknames, is_mv=is_mv
    )
    song_slug = _compact_song_slug(track)
    artist_slugs = _compact_artist_slugs(collab["artists"] or split_artist_names(eff_artist_en))

    # Scenario E: Custom minimalist override (e.g., Taylor Swift LA -> `霉霉《Cruel Summer》`)
    if title_mode == "minimalist":
        out = f"{front_artist}《{track}》" if front_artist else f"《{track}》"
        if limit is not None and len(out) > limit:
            raise ValueError("极简标题超过80字符，请缩短歌名")
        return out

    # Guard against impossibly long song/artist lead
    core_lead = f"{front_artist}《{track}》" if track else front_artist
    if limit is not None and len(core_lead) > limit:
        raise ValueError("完整歌手署名与首曲歌名超过标题字数限制，请先整理署名")

    # Scenario D4: Game / Symphony OST
    if eff_genre == "game_ost":
        main_song = translated or track
        tail_parts = [p for p in (track if translated else tail_en, song_slug, "Hi-Res无损", *artist_slugs) if p]
        head = f"【交响现场】《{main_song}》神级原声演奏"
        return _assemble_within_limit(head, tail_parts, limit, artist_slugs=artist_slugs, song_slug=song_slug)

    # Scenario D2 / D3: K-Pop & J-Pop (strictly isolated — ZERO 欧美现场 / Billboard / Grammy)
    if eff_genre == "kpop":
        if is_mv:
            head = f"{front_artist}《{track}》超清修复MV"
        else:
            ev_short = _short_event_label(ev_zh, ev_en, year=eff_year)
            head = f"【{ev_short}】{front_artist}《{track}》超清现场" if ev_short else f"{front_artist}《{track}》超清现场"
        sub_tag = subtitle_label if (subtitle_label and subtitle_label != "中英字幕") else "中字无损音质"
        tail_parts = [p for p in (tail_en, tail_zh, song_slug, sub_tag, *artist_slugs) if p]
        return _assemble_within_limit(head, tail_parts, limit, artist_slugs=artist_slugs, song_slug=song_slug)

    if eff_genre == "jpop":
        ev_short = _short_event_label(ev_zh, ev_en, year=eff_year)
        if is_mv:
            head = f"{front_artist}《{track}》超清修复MV"
        elif ev_short:
            head = f"【{ev_short}】{front_artist}《{track}》超清修复现场"
        else:
            head = f"{front_artist}《{track}》超清修复现场"
        sub_tag = subtitle_label or "中日字幕"
        tail_parts = [p for p in (tail_en, tail_zh, song_slug, sub_tag, *artist_slugs) if p]
        return _assemble_within_limit(head, tail_parts, limit, artist_slugs=artist_slugs, song_slug=song_slug)

    eff_sub = subtitle_label or "中英字幕"

    # Scenario D1: Western Official MV
    if eff_genre == "western_mv" or is_mv:
        head = f"{front_artist}《{track}》超清修复MV"
        tail_parts = [p for p in (tail_en, tail_zh, song_slug, eff_sub, *artist_slugs) if p]
        return _assemble_within_limit(head, tail_parts, limit, artist_slugs=artist_slugs, song_slug=song_slug)

    # Live Concert / Festival / Award Show / Named Show -> unify 【{ev_short}】 at the very front!
    ev_short = _short_event_label(ev_zh, ev_en, year=eff_year)

    # Full-show / Halftime special case where song title itself IS the event (avoid repeating Super Bowl twice)
    is_full_event_song = bool(
        (ev_zh and event_in_title(track, ev_zh))
        or (ev_en and event_in_title(track, ev_en))
        or (ev_zh and translated and event_in_title(translated, ev_zh))
    )

    if ev_short:
        if is_full_event_song:
            highlight = translated if (translated and not event_in_title(translated, ev_short)) else "封神全场"
            head = f"【{ev_short}】{front_artist} {highlight}".strip()
            tail_parts = [p for p in (tail_en or ev_en, tail_zh, "超清无损现场", *artist_slugs) if p]
        else:
            head = f"【{ev_short}】{front_artist}《{track}》超清现场"
            ev_en_dup = bool(ev_en and event_in_title(ev_short, ev_en))
            tail_anchor = tail_en if tail_en else (ev_en if (ev_en and not ev_en_dup and len(ev_en) <= 24) else "")
            tail_parts = [p for p in (tail_anchor, tail_zh, song_slug, eff_sub, *artist_slugs) if p]
        return _assemble_within_limit(head, tail_parts, limit, artist_slugs=artist_slugs, song_slug=song_slug)

    # Generic live clip with no concrete event name
    head = f"{front_artist}《{track}》超清现场"
    tail_parts = [p for p in (tail_en, tail_zh, eff_year if (eff_year and eff_year not in head) else "", song_slug, eff_sub, *artist_slugs) if p]
    return _assemble_within_limit(head, tail_parts, limit, artist_slugs=artist_slugs, song_slug=song_slug)


_OPTIONAL_SUBTITLE_TOKENS = {
    "中英字幕", "中法字幕", "中西字幕", "中日字幕", "中韩字幕", "中葡字幕",
    "中意字幕", "中德字幕", "中俄字幕", "中阿字幕", "双语字幕", "中字无损音质",
    "中文字幕", "Hi-Res无损", "超清无损现场",
}


def _assemble_within_limit(head, tail_parts, limit, *, artist_slugs=(), song_slug=""):
    head = re.sub(r"\s+", " ", str(head or "")).strip()
    if isinstance(tail_parts, str):
        parts = [p for p in re.sub(r"\s+", " ", tail_parts).strip().split(" ") if p]
    else:
        parts = [re.sub(r"\s+", " ", str(p)).strip() for p in tail_parts if str(p or "").strip()]
    dedup = []
    seen = set()
    for p in parts:
        k = p.casefold()
        if k not in seen:
            seen.add(k)
            dedup.append(p)
    parts = dedup
    if limit is None:
        return f"{head}｜{' '.join(parts)}" if parts else head
    if len(head) > limit:
        raise ValueError("完整歌手、歌名与演出信息超过80字符，请提供经核对的演出简称或人工标题")
    if not parts:
        return head
    full = f"{head}｜{' '.join(parts)}"
    if len(full) <= limit:
        return full

    # Smart priority trimming (keeps compact multi-word artist slug at the VERY END whenever possible):
    # 1. Drop optional subtitle/quality suffix (`中英字幕`, etc.) first
    # 2. Drop secondary artist slugs (`artist_slugs[1:]`) from right to left
    # 3. Drop `song_slug` if still too long
    # 4. Drop remaining trailing tokens from right to left (primary `artist_slug`, `tail_zh`, `tail_en`)
    cur = list(parts)

    def _try_remove(token):
        if token in cur:
            cur.remove(token)
            return True
        return False

    for sub_tok in list(cur):
        if sub_tok in _OPTIONAL_SUBTITLE_TOKENS:
            _try_remove(sub_tok)
            if cur and len(f"{head}｜{' '.join(cur)}") <= limit:
                return f"{head}｜{' '.join(cur)}"

    for sec_slug in reversed(list(artist_slugs)[1:]):
        if _try_remove(sec_slug):
            if cur and len(f"{head}｜{' '.join(cur)}") <= limit:
                return f"{head}｜{' '.join(cur)}"

    if song_slug and _try_remove(song_slug):
        if cur and len(f"{head}｜{' '.join(cur)}") <= limit:
            return f"{head}｜{' '.join(cur)}"

    while cur:
        if len(f"{head}｜{' '.join(cur)}") <= limit:
            return f"{head}｜{' '.join(cur)}"
        cur.pop()
    return head


def concert_directory(directory):
    from pathlib import Path
    directory = Path(directory)
    if directory.parent.name == "songs":
        return directory.parent.parent
    slug = "singles" if directory.parent.name == "posts" else directory.parent.name
    return Path(__file__).resolve().parents[1] / "concerts" / slug


def reviewed_title(directory, *, limit=TITLE_MAX):
    import json
    from pathlib import Path
    path = concert_directory(directory) / "review.json"
    if not path.is_file():
        return None
    entry = json.loads(path.read_text()).get("songs", {}).get(Path(directory).name, {})
    title = entry.get("title")
    if not isinstance(title, str) or not title.strip():
        return None
    if limit is not None and len(title) > limit:
        raise ValueError("人工标题超过80字符，请按完整字段调整后重新审核")
    return title


def for_post(directory, post, *, limit=TITLE_MAX):
    """Use concert metadata when present; cached upload JSON uses the same rule."""
    from pathlib import Path
    import json
    directory = Path(directory)
    manual = reviewed_title(directory, limit=limit)
    if manual is not None:
        return manual
    info_path = concert_directory(directory) / "concert.json"
    song = post.get("song") or {}
    perf = post.get("performance") or {}
    info = json.loads(info_path.read_text()) if info_path.is_file() else {}
    preferences = info_path.parent / "vertical_preview.json"
    credits = json.loads(preferences.read_text()) if preferences.is_file() else {}
    registered = credits.get("cover_artist_en", {}).get(directory.name)
    if registered:
        song = {
            **song,
            "artist": registered,
            "artist_zh": credits.get("cover_artist_zh", {}).get(directory.name) or song.get("artist_zh"),
        }
    translation = directory / "title_translation.json"
    translated_info = json.loads(translation.read_text()) if translation.is_file() else {}
    chosen = translated_info.get("title_zh")
    track = song.get("title") or song.get("title_song")
    if "阿森纳队歌" in (song.get("title_song") or "") and "阿森纳队歌" not in (track or ""):
        track = (track or "") + " 阿森纳队歌"
    artist_zh, artist_en = posting_artist(song, info)
    from workflow.artist_credit import resolved_chinese_artist
    artist_zh = resolved_chinese_artist(directory, artist_en, info.get("artist") or song.get("artist"), artist_zh)
    if track and " / " in track and translation.is_file():
        artist_zh = translated_info.get("artist_zh") or artist_zh
    # Enrich collaborators from structured song.json["artists"], title ft./with, and intro+tags (e.g. Forever 4-star collab)
    sj_path = directory / "song.json"
    sj_data = json.loads(sj_path.read_text()) if sj_path.is_file() else {}
    bu_path = directory / "post" / "bili_upload.json"
    bu_data = json.loads(bu_path.read_text()) if bu_path.is_file() else {}
    intro_text = post.get("intro_song") or bu_data.get("简介") or ""
    tags_list = post.get("tags") or bu_data.get("标签") or []
    event_en, event_zh = title_events(info, perf)
    _slug = info_path.parent.name
    _allow_intro_collab = bool(
        info.get("selection_only")
        or _slug in ("selection_singles", "singles")
        or _slug.startswith("disc_")
        or _is_mv_event(event_zh, event_en)
    )
    collab = extract_collab_metadata(
        artist_en,
        track or "",
        intro=intro_text,
        tags=tags_list,
        explicit_artists=sj_data.get("artists") or song.get("artists"),
        allow_intro_collab=_allow_intro_collab,
    )
    eff_artist_en = " & ".join(collab["artists"]) if collab["artists"] else artist_en
    eff_track = collab["clean_title"] or track
    eff_genre = detect_content_genre(eff_artist_en, artist_zh, event_en, event_zh, eff_track or "", _slug)
    sub_lbl = subtitle_label_for_dir(directory, genre=eff_genre)
    return build_title(
        artist_zh,
        eff_artist_en,
        eff_track,
        chosen or song.get("title_zh"),
        event_zh,
        event_en,
        year=perf.get("date") or info.get("date") or info.get("year"),
        nicknames=song.get("nicknames_zh"),
        limit=limit,
        genre=eff_genre,
        title_mode=sj_data.get("title_mode") or info.get("title_mode"),
        slug=info_path.parent.name,
        subtitle_label=sub_lbl,
    )


def title_events(info, perf):
    """(英文演出信息, 中文演出信息)。"""
    if info.get("selection_only"):
        return perf.get("event_en") or "", perf.get("event_zh") or perf.get("event") or "单曲"
    cjk = lambda text: bool(re.search(r"[\u3400-\u9fff]", text or ""))
    legacy = info.get("bili_title_event") or ""
    cover = (info.get("cover_copy") or {}).get("event_short") or info.get("cover_event_short")
    if info.get("bili_title_use_cover_event"):
        cover = (info.get("cover_copy") or {}).get("event_short")
        if not cover:
            raise ValueError("B站标题缺少已确认的封面演出简称")
    event_en = (
        info.get("bili_title_event_en")
        or (legacy if legacy and not cjk(legacy) else "")
        or (
            perf["event_en_short"]
            if "event_en_short" in perf
            else (info.get("title_en_short") or info.get("title_en") or perf.get("event_en"))
        )
        or ""
    )
    event_zh = (
        info.get("bili_title_event_zh")
        or (legacy if cjk(legacy) else "")
        or cover
        or perf.get("event_zh")
        or ""
    )
    if not event_en and not event_zh:
        event_zh = info.get("title_zh") or perf.get("event") or ""
    return event_en, event_zh


def apply_submission_names(page, directory, post, *, title_override=None):
    """Apply the song's structured names to a new or previously reviewed document."""
    from pathlib import Path
    import json
    song = post.get("song") or {}
    translation = Path(directory) / "title_translation.json"
    chosen = json.loads(translation.read_text()) if translation.is_file() else {}
    track = song.get("title_song") or song.get("title") or chosen.get("title") or ""
    config_path = Path(directory) / "song.json"
    sj_data = json.loads(config_path.read_text()) if config_path.is_file() else {}
    display = sj_data.get("collection_display_name")
    zh = (chosen.get("title_zh") or song.get("title_zh") or "").strip().strip("《》")
    info_path = concert_directory(directory) / "concert.json"
    info_data = json.loads(info_path.read_text()) if info_path.is_file() else {}
    _, raw_artist_en = posting_artist(song, info_data)
    _slug = info_path.parent.name
    _ev_en, _ev_zh = title_events(info_data, post.get("performance") or {})
    _allow_intro_collab = bool(
        info_data.get("selection_only")
        or _slug in ("selection_singles", "singles")
        or _slug.startswith("disc_")
        or _is_mv_event(_ev_zh, _ev_en)
    )
    collab = extract_collab_metadata(
        raw_artist_en,
        track,
        intro=post.get("intro_song") or page.get("简介") or "",
        tags=post.get("tags") or page.get("标签") or [],
        explicit_artists=sj_data.get("artists") or song.get("artists"),
        allow_intro_collab=_allow_intro_collab,
    )
    page["合作艺人列表"] = collab["artists"]
    page["合作艺人数量"] = collab["artist_count"]
    page["歌手中文昵称"] = collab["artists_nicknames"]
    if collab["clean_title"]:
        page["净歌名"] = collab["clean_title"]
    if title_override is not None and title_override.strip():
        if len(title_override) > 80:
            raise ValueError("人工标题超过80字符，请按完整字段调整后重新审核")
        page["标题"] = title_override
    else:
        page["标题"] = for_post(directory, post)
    if display:
        page["合集显示名称"] = display
    elif track:
        from workflow.bili_collection import format_collection_episode_title
        perf = post.get("performance") or {}
        if _slug.startswith("grammys_") or "格莱美" in str(info_data.get("title_zh") or ""):
            ep_kind = "grammy"
        elif "super_bowl" in _slug or "超级碗" in str(info_data.get("title_zh") or ""):
            ep_kind = "super_bowl"
        elif _slug in ("selection_singles", "singles") or _slug.startswith("disc_") or info_data.get("selection_only"):
            ep_kind = "artist_singles"
        else:
            ep_kind = "concert"
        eff_genre = detect_content_genre(
            " & ".join(collab["artists"]) if collab["artists"] else raw_artist_en,
            song.get("artist_zh") or info_data.get("artist_zh") or "",
            _ev_en,
            _ev_zh,
            collab["clean_title"] or track.strip(),
            _slug,
        )
        ep_name = format_collection_episode_title(
            kind=ep_kind,
            title=track.strip(),
            title_zh=zh,
            artist_en=" & ".join(collab["artists"]) if collab["artists"] else raw_artist_en,
            artist_zh=song.get("artist_zh") or info_data.get("artist_zh") or "",
            nicknames=collab["artists_nicknames"] or song.get("nicknames_zh"),
            lang=sj_data.get("lang") or "",
            langs=sj_data.get("langs") or (),
            tags=post.get("tags") or page.get("标签") or (),
            event_zh=_ev_zh,
            event_en=_ev_en,
            event=perf.get("event") or "",
            source_file=sj_data.get("source_file") or "",
            arc_title=page.get("标题") or "",
            intro_perf=((post.get("intro") or {}).get("performance") if isinstance(post.get("intro"), dict) else "") or "",
            year=perf.get("date") or info_data.get("date") or "",
            genre=eff_genre,
            is_full_concert=(Path(directory).name == "00_full_concert"),
            concert_short=(info_data.get("title_short") or info_data.get("title_zh") or info_data.get("title") or "").strip(),
        )
        page.setdefault("合集显示名称", ep_name)
    page["标题字符数"] = len(page["标题"])
