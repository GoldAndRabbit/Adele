# -*- coding: utf-8 -*-
"""lyrics：按歌单逐首从 Genius 取歌词（用歌单的歌名 + 歌手直接搜，不从视频标题反推）。
产物 songs/<nn>/lyrics.txt、lyrics_sections.txt、song.json；串烧把各段歌词按顺序拼起来，段落名加上第几首。"""

import re
import time

import requests

from .paths import write_json, read_json
from workflow.get_ytb_lyrics_from_link import without_video_suffix

STOP = {
    "es": {"que", "de", "no", "me", "la", "el", "y", "te", "lo", "mi", "en", "un", "una", "por", "con", "tu", "yo", "se", "es", "para"},
    "en": {"the", "you", "i", "and", "to", "me", "my", "it", "a", "in", "of", "your", "is", "on", "that", "be", "for", "with", "this"},
    "la": {"et", "in", "ad", "de", "ex", "cum", "per", "est", "non", "qui", "quae", "quod", "sanguine", "sanctum", "sancto", "deus", "dei", "vita", "nobis", "vobis", "nos", "isti", "tibi", "dium", "forsan", "forsit", "morbi", "corrupti"},
}


def guess_lang(text):
    from .line_match import HAN, HANGUL, KANA
    if KANA.search(text):
        return "ja"
    if HANGUL.search(text):
        return "ko"
    if HAN.search(text):
        return "zh"
    words = re.findall(r"[a-záéíóúñü']+", text.lower())
    score = {k: sum(w in v for w in words) for k, v in STOP.items()}
    return max(score, key=score.get)


def candidates(title):
    """先用原标题搜，搜不到再去掉括号里的副标题（Suerte (Whenever, Wherever) -> Suerte）。"""
    cleaned = without_video_suffix(title)
    if cleaned != title:
        title = cleaned
    yield title
    # Bilingual K-pop uploads often wrap the English catalog name in parentheses.
    bilingual = re.fullmatch(r"(.*[가-힣].*)\(([^()]*[A-Za-z][^()]*)\)", title)
    if bilingual:
        yield bilingual[2].strip()
    short = re.sub(r"\s*\([^)]*\)", "", title).strip()
    if short != title:
        yield short
    # VEVO LIFT's "- Stripped" is a performance label, not a song name.
    # Try its base reference only after the full performance title fails;
    # ASR still decides what was actually sung in this recording.
    if re.search(r"\bVEVO\s+LIFT\b", title, re.I):
        base = re.sub(r"\s+[-–—]\s+Stripped\s*$", "", short, flags=re.I).strip()
        if base and base not in {title, short}:
            yield base
    # Event/date suffixes are also upload metadata. Keep remix/version titles
    # intact and always give a matching live-specific reference first priority.
    base = re.sub(r"\s+[-–—]\s+Live\s+(?:at|from|on)\s+.+$", "", short, flags=re.I).strip()
    if base and base not in {title, short}:
        yield base


def search(session, title, artist):
    """Genius 搜索，返回歌曲条目（含 url、发行日期、艺人）。"""
    import os
    from workflow import get_ytb_lyrics_from_link as g
    err = None
    for t in candidates(title):
        try:
            return g.search_song(session, t, artist, os.environ.get("GENIUS_ACCESS_TOKEN"))
        except ValueError as e:
            err = e
    raise ValueError(f"{artist} — {title}: {err}")


def song_facts(song):
    """Genius 条目里可以当事实写进介绍的字段。"""
    if not song:
        return None
    return {
        "title": song.get("title"), "full_title": song.get("full_title"), "artists": song.get("artist_names"),
        "primary_artist": (song.get("primary_artist") or {}).get("name"),
        "featured": [a.get("name") for a in song.get("featured_artists") or []],
        "release_date": song.get("release_date_for_display"), "url": song.get("url"),
    }


# Genius 歌词里夹着 U+2005 等特殊空格：看着一样、字符串不相等（同一句会被当成两句），统一成普通空格
SPACES = re.compile(r"[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]")
# Genius 歌词里混着长得一样的西里尔字母（quе 的 е 是 U+0435）：显示没区别，但匹配、翻译缓存都会当成另一个词
HOMOGLYPHS = str.maketrans("еаорсхуіЕАОРСХІ", "eaopcxyiEAOPCXI")
# 偶发混入参考歌词（如 CC 字幕或第三方库）的音符符号，统一清洗，避免带入英文字幕行
MUSIC_NOTES = re.compile(r"[♪♫♬🎵🎶]+")


def clean_text(s):
    s = SPACES.sub(" ", s).translate(HOMOGLYPHS)
    if MUSIC_NOTES.search(s):
        s = "\n".join(re.sub(r" {2,}", " ", MUSIC_NOTES.sub(" ", line)).strip() for line in s.splitlines())
    return s


class ReferenceProviderUnavailable(ValueError):
    """The fallback provider could not answer, rather than reporting no match."""


def fetch_part(session, title, artist, genius_url=None, *, refresh=False):
    from workflow.lyrics_library import genius_lookup, reference_lookup, store
    cached = None if refresh else genius_lookup(artist, title, genius_url)
    if cached:
        return cached["url"], clean_text(cached["plain"]), clean_text(cached["sections"]), cached["facts"]
    if not genius_url and not refresh:
        cached = reference_lookup(artist, title, 'lrclib') or reference_lookup(artist, title, 'verified')
        if cached:
            return cached['url'], cached['plain'], cached['sections'], cached['facts']
    from workflow import get_ytb_lyrics_from_link as g
    from workflow.runtime import CACHE
    cooldown = CACHE / 'lyrics-providers/genius.json'
    explicit = bool(genius_url)
    try:
        if not explicit and read_json(cooldown, {}).get('retry_at', 0) > time.time():
            raise ValueError('Genius 访问退避中，使用备用歌词源')
        song = None
        if not genius_url:
            song = search(session, title, artist)
            genius_url = g.validate_url(song['url'], genius=True)
        html = session.get(genius_url, timeout=g.TIMEOUT)
        html.raise_for_status()
        plain, secs = (clean_text(g.extract_lyrics(html.text, k)) for k in (False, True))
        facts = song_facts(song)
        store(artist, title, 'genius', genius_url, dict(url=genius_url, plain=plain, sections=secs, facts=facts))
        return genius_url, plain, secs, facts
    except (ValueError, requests.RequestException) as error:
        status = error.response.status_code if isinstance(error, requests.RequestException) and error.response is not None else None
        if isinstance(error, requests.RequestException) and (status is None or status in {403, 429} or status >= 500):
            cooldown.parent.mkdir(parents=True, exist_ok=True)
            write_json(cooldown, {'retry_at': time.time() + 600, 'reason': type(error).__name__})
        if explicit:
            raise
        from workflow.lyrics_fallback import reference
        print(f'Genius 暂不可用或未能确认版本，尝试 LRCLIB：{artist} — {title}', flush=True)
        try:
            url, plain, secs, facts = reference(session, title, artist)
        except (ValueError, requests.RequestException) as fallback_error:
            failure = (ReferenceProviderUnavailable
                       if isinstance(fallback_error, requests.RequestException) else ValueError)
            raise failure(f'Genius: {error}; LRCLIB: {fallback_error}') from fallback_error
        store(artist, title, 'lrclib', url, dict(url=url, plain=plain, sections=secs, facts=facts))
        return url, plain, secs, facts


def reference_title(it, part):
    """带合作者的检索歌名：Genius 的搜索会要求署名里有这些嘉宾，合唱版不会被取成单人版（见 search_song）。"""
    guests = it.get("reference_guests") or []
    return f"{part} ft. {' & '.join(guests)}" if guests and len(it.get("parts") or []) == 1 else part


def fetch_reference(session, it, part, artist, reference_url, *, refresh=False):
    """先按带合作者的歌名找；Genius 上没有这个合唱条目（嘉宾只是现场合唱）就退回不带合作者的歌名。"""
    title = reference_title(it, part)
    if title != part:
        try:
            return fetch_part(session, title, artist, reference_url, refresh=refresh)
        except ValueError:
            pass
    return fetch_part(session, part, artist, reference_url, refresh=refresh)


def stage_lyrics(c, a):
    from llm import load_env
    load_env()
    sel = set(a.songs) if a.songs else None
    failed = []
    errors = []
    with requests.Session() as session:
        # A short network interruption is safe to retry for lyric GET requests;
        # do not discard an entire song because one TLS/read attempt failed.
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry
        session.mount('https://', HTTPAdapter(max_retries=Retry(
            total=2, connect=2, read=2, backoff_factor=1,
            status_forcelist=[429, 502, 503, 504], allowed_methods={'GET'})))
        session.headers["User-Agent"] = "Mozilla/5.0 (compatible; YouTubeLyrics/1.0)"
        for it in c.song_items():
            if sel and not ({it["name"], str(it["idx"]), f"{it['idx']:02d}"} & sel):
                continue
            d = c.make_song_dir(it)
            info = read_json(d / "song.json", {})
            info.update({k: it[k] for k in ("idx", "name", "title", "artist", "parts", "notes")})
            if (d / "lyrics.txt").exists() and not a.force:
                print(f"{it['idx']:>2} {it['title']}: 已有 lyrics.txt")
            else:
                plain, secs, urls, facts = [], [], [], []
                try:
                    reference_artist = it.get("reference_artist") or it["artist"]
                    reference_url = it.get("genius_url") if len(it["parts"]) == 1 else None
                    utaten_url = it.get("utaten_url") if len(it["parts"]) == 1 else None
                    for k, part in enumerate(it["parts"], 1):
                        reference = (it.get("part_references") or {}).get(part, {})
                        part_artist = reference.get("artist") or reference_artist
                        japanese_source = reference.get("utaten_url") or utaten_url
                        if japanese_source and not reference_url:
                            from workflow.lyrics_fallback import utaten_reference
                            url, txt, sec, fact = utaten_reference(session, japanese_source, part, part_artist)
                        else:
                            url, txt, sec, fact = fetch_reference(session, it, part, part_artist, reference_url, refresh=a.force)
                        urls.append(url)
                        facts.append(fact)
                        plain.append(txt.strip())
                        if len(it["parts"]) > 1:
                            # 串烧：各首的段落名加上序号，避免两首的 [Chorus] 被当成同一段
                            sec = re.sub(r"(?m)^\s*\[", f"[{k}·", sec)
                            sec = f'[{k}·{part}]\n' + sec
                        secs.append(sec.strip())
                except (ValueError, requests.RequestException) as e:
                    print(f"{it['idx']:>2} {it['title']}: 取歌词失败 {e}\n    在 setlist.txt 这一行加 genius=<歌词页>，或手动放 {d / 'lyrics.txt'}")
                    failed.append(it["title"])
                    errors.append({"song": it["name"], "error": str(e),
                                   "provider_unavailable": isinstance(e, ReferenceProviderUnavailable)})
                    write_json(d / "song.json", info)
                    continue
                (d / "lyrics.txt").write_text("\n\n\n".join(plain) + "\n", encoding="utf-8")  # 串烧各首之间空两行
                (d / "lyrics_sections.txt").write_text("\n\n".join(secs) + "\n", encoding="utf-8")
                (d / "lyrics_source").write_text("reference")
                info['lyrics_urls'] = urls
                info['reference_facts'] = facts
                info['reference_sources'] = [{'url': url, 'provider': (fact or {}).get('provider', 'genius')}
                                             for url, fact in zip(urls, facts)]
                info['genius_urls'] = [url for url, fact in zip(urls, facts)
                                       if (fact or {}).get('provider', 'genius') == 'genius']
                info['genius'] = [fact if (fact or {}).get('provider', 'genius') == 'genius' else None
                                  for fact in facts]
                print(f"{it['idx']:>2} {it['title']}: {len(plain[0].splitlines())} 行  {' '.join(urls)}")
            if "genius" not in info and not it.get("genius_url"):  # 早先取的歌词没存歌曲信息：补搜一次
                try:
                    info["genius"] = [song_facts(search(session, part, it["artist"])) for part in it["parts"]]
                except (ValueError, requests.RequestException) as e:
                    print(f"    Genius 歌曲信息没取到：{e}")
            text = (d / "lyrics.txt").read_text(encoding="utf-8")
            info["lang"] = info.get("lang_override") or guess_lang(text)
            # 串烧各段语言可能不同（Empire 英语 / Inevitable 西语）：对齐用主语言，字幕标签写全
            parts = text.split("\n\n\n") if len(it["parts"]) > 1 else []
            info["langs"] = list(dict.fromkeys([info["lang"], *(guess_lang(part) for part in parts)]))
            write_json(d / "song.json", info)
    if failed:
        print(f"\n⚠ {len(failed)} 首没取到歌词：{', '.join(failed)}")
    return errors
