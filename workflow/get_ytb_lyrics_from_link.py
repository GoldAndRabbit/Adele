#!/usr/bin/env python3
"""YouTube 音乐视频 → Genius 歌词 → posts/<name>/lyrics.txt。"""

import argparse
from difflib import SequenceMatcher
import os
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT = 30


def validate_url(url, genius=False):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    allowed = {"genius.com", "www.genius.com"} if genius else {
        "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be",
    }
    if parsed.scheme not in {"https", "http"} or host not in allowed:
        raise ValueError("请输入有效的 Genius 歌词页链接" if genius else "请输入有效的 YouTube 视频链接")
    return url


VIDEO_SUFFIX = re.compile(
    r"\s+(?:[-–—|]\s*)?(?:M\s*[/／⧸]\s*V|(?:exclusive\s+)?dance\s+(?:performance|practice)"
    r"(?:\s+video)?|exclusive\s+performance\s+video)"
    r"(?:\s*\(\s*(?:moving|fixed)\s+ver\.?\s*\))?\s*$",
    re.IGNORECASE,
)


def without_video_suffix(title):
    """Remove explicit upload-format markers while preserving the song version."""
    base = VIDEO_SUFFIX.sub("", title).strip()
    return base.strip(" \"'“”‘’") if base and base != title.strip() else title


def clean_title(title):
    title = re.sub(r"【\s*MV\s*(?:full|short)?\s*】", "", title, flags=re.I)
    title = without_video_suffix(title)
    # 只清理视频格式标签，保留 remix / acoustic 等歌曲版本信息。
    noise = r"official|music video|lyric(?:s)?(?: video)?|visuali[sz]er|audio|video|4k|8k|hd|hq|1080p|720p|mv|字幕|live|explicit|clean version"
    title = re.sub(r"[\[(]([^\])]+)[\])]", lambda m: "" if re.search(
        rf"\b(?:{noise})\b", m[1], re.I) else m[0], title)
    title = re.sub(rf"\s*\|\s*(?:{noise}).*$", "", title, flags=re.I)
    return re.sub(r"\s+", " ", title).strip(" \"'“”")


GUEST_SPLIT = re.compile(r"\s*(?:&|,|\band\b|\bx\b|×|\bwith\b|\bfeat(?:uring)?\.?|\bft\.?)\s*", re.I)


def credited_guests(title, artist):
    """“A & B – 歌名”这类标题前缀里除主歌手以外的合作者。

    identify_song 在主歌手已知时只留歌名，合作者就丢了；而合唱版（Remix、现场合唱）的歌词常和单人版不同。
    这里把合作者单独取出来，只用于找对版本的参考歌词，不改投稿标题和封面。"""
    head = re.split(r"\s+[-–—]\s+", re.sub(r"\s*\|.*$", "", title or ""), maxsplit=1)
    if len(head) != 2 or not artist or normalized(artist) not in normalized(head[0]):
        return []
    mine = normalized(artist)
    guests = []
    for name in GUEST_SPLIT.split(head[0]):
        name = name.strip(" \"'“”")
        if name and normalized(name) not in mine and mine not in normalized(name) and name not in guests:
            guests.append(name)
    return guests


def identify_song(info):
    artist = info.get("artist") or ", ".join(info.get("artists") or [])
    if info.get("track"):
        return clean_title(info["track"]), artist or ""
    title = clean_title(info.get("title") or "")
    if artist:
        suffix = re.match(r"^(.*?)\s*[/／]\s*(.*?)\s*\[(?:公式|official)\]\s*$", title, re.I)
        if suffix and normalized(suffix[2]) == normalized(artist):
            return clean_title(suffix[1]).strip('「」『』'), artist
    # 节目上传常用 Artist "Song" 日期 | 节目名，不把日期里的 / 当作分隔符。
    quoted = re.match(r'^(.+?)\s+["“](.+?)["”](?:\s|$)', title)
    if quoted:
        return clean_title(quoted[2]), artist or quoted[1].strip()
    title = re.sub(r"\s+\|\s+.*$", "", title)
    title = re.sub(r"\s+\d{1,2}/\d{1,2}/\d{2,4}\s*$", "", title)
    parts = re.split(r"\s+[-–—/]\s+", title, maxsplit=1)
    if len(parts) == 2:
        credited = re.sub(r"\s*\[(?:公式|official)\]\s*$", "", parts[1], flags=re.I).strip()
        credited_base = re.sub(r"\s*(?:\(|\[)?\s*(?:feat\.?|ft\.?|featuring)\b[^)\]]*(?:\)|\])?\s*$",
                               "", credited, flags=re.I).strip()
        if artist and normalized(credited_base) == normalized(artist):
            return clean_title(parts[0]), artist
        return clean_title(parts[1]), artist or parts[0].strip()
    # 普通上传者不一定是歌手；只使用明确的艺人频道命名。
    channel = info.get("channel") or info.get("uploader") or ""
    if not artist and (channel.endswith(" - Topic") or channel.upper().endswith("VEVO")):
        artist = re.sub(r"(?: - Topic|VEVO)$", "", channel, flags=re.I)
    return title, artist or ""


def youtube_info(url, session, cookies=None):
    options = {"quiet": True, "no_warnings": True, "skip_download": True,
               "noplaylist": True, "socket_timeout": TIMEOUT, "retries": 2}
    if cookies:
        options["cookiefile"] = cookies
    try:
        if __package__:
            from .youtube_download import extractor_options
        else:
            from youtube_download import extractor_options
        options["extractor_args"] = extractor_options(url)
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
        if not info or info.get("_type") in {"playlist", "multi_video"}:
            raise ValueError("请提供单个音乐视频链接，不支持播放列表")
        return info
    except (DownloadError, RuntimeError):
        print("yt-dlp 获取元数据失败，尝试 YouTube oEmbed…", file=sys.stderr)
        response = session.get("https://www.youtube.com/oembed", params={"url": url, "format": "json"},
                               timeout=TIMEOUT)
        response.raise_for_status()
        data = response.json()
        return {"title": data["title"], "channel": data.get("author_name", "")}


def normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def similarity(a, b):
    a, b = normalized(a), normalized(b)
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def search_song(session, title, artist, token=None):
    endpoint = "https://api.genius.com/search" if token else "https://genius.com/api/search/song"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    # YouTube appends feature credits to the title; Genius keeps them in artist
    # fields. Search the names, compare the actual song title, and require those
    # guests in the returned credits so a remix never becomes the solo version.
    feature = re.split(r"\s+(?:ft|feat|featuring)\.?\s+", title, maxsplit=1, flags=re.I)
    match_title = feature[0]
    guests = [part.strip() for part in re.split(r"\s+(?:ft|feat|featuring)\.?\s+|\s*&\s*|,\s*", feature[1], flags=re.I)
              if part.strip()] if len(feature) == 2 else []
    query = ' '.join([artist, match_title, *dict.fromkeys(guests)]).strip()
    queries = list(dict.fromkeys([query, f'{artist} {match_title}'.strip()]))
    hits, seen = [], set()
    for query in queries:
        response = session.get(endpoint, params={"q": query}, headers=headers, timeout=TIMEOUT)
        response.raise_for_status()
        data = response.json()["response"]
        found = list(data.get("hits", []))
        for section in data.get("sections", []):
            if section.get("type") == "song":
                found.extend(section.get("hits", []))
        for hit in found:
            song = hit.get('result', {})
            identity = song.get('id') or song.get('url')
            if identity not in seen:
                hits.append(hit)
                seen.add(identity)
    ranked = []
    for hit in hits:
        song = hit.get("result", {})
        if song.get("instrumental") or song.get("lyrics_state") not in {None, "complete"}:
            continue
        name = song.get("title", "")
        if re.search(r"translation|romanization|翻译|ローマ字", name, re.I):
            continue
        singer = song.get("primary_artist", {}).get("name", "")
        credited_artists = [singer, song.get('artist_names') or '',
                            *(row.get('name', '') for row in (song.get('featured_artists') or []))]
        credits = normalized(' '.join(credited_artists))
        if any(normalized(guest) not in credits for guest in guests):
            continue
        title_score = similarity(match_title, name)
        # A cover/remix may list the original singer as a featured artist.
        # Genuine joint/featured credits are eligible, but the primary artist
        # remains stronger evidence when otherwise identical titles compete.
        artist_score = (max(similarity(artist, singer),
                            .8 * max(similarity(artist, credit) for credit in credited_artists))
                        if artist else 1.0)
        if title_score >= 0.72 and artist_score >= 0.55 and song.get("url"):
            ranked.append((0.75 * title_score + 0.25 * artist_score, song))
    ranked.sort(key=lambda item: item[0], reverse=True)
    if not ranked:
        candidates = "；".join(hit.get("result", {}).get("full_title", "") for hit in hits[:5])
        raise ValueError(f"没有可靠的歌曲匹配。候选：{candidates or '无'}。"
                         "请用 --title / --artist 修正，或用 --genius-url 指定歌词页")
    if len(ranked) > 1 and ranked[0][1].get("id") != ranked[1][1].get("id") and ranked[0][0] - ranked[1][0] < 0.04:
        raise ValueError("搜索结果存在多个相近版本，请用 --artist 或 --genius-url 指定")
    return ranked[0][1]


# Genius 会在歌词里夹长得一模一样的西里尔字母（防抓取，如 necеsario 里的 е），对齐 / 识别比对时这个词就对不上
HOMOGLYPHS = str.maketrans("аеорсухіјѕԁАВЕКМНОРСТХІЈЅ", "aeopcyxijsdABEKMHOPCTXIJS")


def fix_homoglyphs(line):
    """拉丁字母为主的行：夹在里面的西里尔字母换回拉丁字母（真正的俄文行不动）。"""
    latin = sum(c.isascii() and c.isalpha() for c in line)
    cyr = sum("\u0400" <= c <= "\u04ff" for c in line)
    return line.translate(HOMOGLYPHS) if cyr and latin > cyr * 3 else line


def extract_lyrics(html, keep_sections=False):
    soup = BeautifulSoup(html, "html.parser")
    for unwanted in soup.select('[data-exclude-from-selection="true"], [class*="LyricsHeader"], script, style'):
        unwanted.decompose()
    containers = soup.select('[data-lyrics-container="true"]') or soup.select("div.lyrics")
    if not containers:
        raise ValueError("Genius 页面未找到歌词区域，可能被访问限制或页面结构已变更")
    blocks = []
    for container in containers:
        for br in container.find_all("br"):
            br.replace_with("\n")
        # 内联注解链接不能变成新行。
        blocks.append(container.get_text().strip())
    lyrics = "\n\n".join(block for block in blocks if block)
    lyrics = lyrics.replace("\r", "").replace("\u200b", "")
    if not keep_sections:
        lyrics = re.sub(r"(?m)^\s*\[[^\]\n]+\]\s*$", "", lyrics)
    lyrics = "\n".join(fix_homoglyphs(line.rstrip()) for line in lyrics.splitlines())
    lyrics = re.sub(r"\n{3,}", "\n\n", lyrics).strip()
    if not lyrics:
        raise ValueError("Genius 歌词区域为空，不保存文件")
    return lyrics + "\n"


def output_path(name):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    if stem.lower().endswith(".txt"):
        stem = stem[:-4].rstrip(" .")
    if not stem:
        raise ValueError("输出文件名不能为空")
    # 限制 UTF-8 文件名的字节长度。
    stem = stem.encode("utf-8")[:200].decode("utf-8", errors="ignore")
    return ROOT / "posts" / stem / "lyrics.txt"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="YouTube 音乐视频链接")
    parser.add_argument("--title", help="手动指定歌名")
    parser.add_argument("--artist", help="手动指定歌手")
    parser.add_argument("--name", help="输出文件名，例如 emptiness_machine（无需 .txt）")
    parser.add_argument("--genius-url", help="直接指定 Genius 歌词页，跳过搜索")
    parser.add_argument("--cookies", help="yt-dlp 使用的 Netscape cookies 文件")
    parser.add_argument("--keep-sections", action="store_true", help="保留 [Verse] / [Chorus] 等标签")
    parser.add_argument("--overwrite", action="store_true", help="允许覆盖已有歌词文件")
    args = parser.parse_args(argv)
    try:
        validate_url(args.url)
        with requests.Session() as session:
            session.headers["User-Agent"] = "Mozilla/5.0 (compatible; YouTubeLyrics/1.0)"
            if args.genius_url:
                genius_url = validate_url(args.genius_url, genius=True)
                title = args.title or urlparse(genius_url).path.strip("/").removesuffix("-lyrics")
                artist = args.artist or ""
            else:
                if args.title and args.artist:
                    title, artist = args.title, args.artist
                else:
                    title, artist = identify_song(youtube_info(args.url, session, args.cookies))
                    title, artist = args.title or title, args.artist if args.artist is not None else artist
                if not title.strip():
                    raise ValueError("无法识别歌名，请提供 --title 和 --artist")
                genius_url = None
            # Also support invoking this file directly from outside the repository.
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from workflow.live.lyrics import fetch_part
            genius_url, plain, sections, fact = fetch_part(session, title, artist, genius_url)
            if not args.genius_url and fact:
                artist = fact.get("primary_artist") or artist
                title = fact.get("title") or title
            dest = output_path(args.name or f"{artist} - {title}".strip(" -"))
            if dest.exists() and not args.overwrite:
                raise FileExistsError(f"文件已存在：{dest}；如需覆盖请添加 --overwrite")
            print(f"歌词页：{genius_url}")
            lyrics = sections if args.keep_sections else plain
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("w" if args.overwrite else "x", encoding="utf-8") as handle:
            handle.write(lyrics)
        print(f"已保存：{dest}（{len(lyrics.splitlines())} 行）")
        return 0
    except (requests.RequestException, DownloadError, ValueError, KeyError, OSError) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
