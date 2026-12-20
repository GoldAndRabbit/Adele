# -*- coding: utf-8 -*-
"""路径约定：整场的文件在 concerts/<slug>/ 下；每首歌的目录在 posts/<slug>/<nn>_<slug>/，concerts/<slug>/songs/ 下是指过去的软链接。"""

import json
import re
from copy import deepcopy
from functools import lru_cache
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONCERTS = ROOT / "concerts"
POSTS = ROOT / "posts"   # 每首歌的目录：演唱会的歌在 posts/<场次>/<歌名>/，单曲在 posts/<歌名>/；成品在各自的 post/
VENV_PY = ROOT / ".venv" / "bin" / "python"
SEP_PY = ROOT / ".venv-sep" / "bin" / "python"


def slugify(text, n=32):
    s = unicodedata.normalize("NFKD", text)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s[:n].rstrip("_") or "song"


@lru_cache(maxsize=8192)
def _load_json(path, modified, size, inode):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_json(path, default=None):
    """按 mtime/大小/inode 缓存解析结果：工作区在外接盘上，重复读几千个小 JSON 很慢。
    write_json 是临时文件改名，写入后 inode 必变，缓存一定失效。返回副本，调用方可随意改。"""
    path = Path(path)
    try:
        version = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return default
    if version.st_size > 256 * 1024:  # 大文件（对齐/逐字时间）直接读，不占常驻缓存
        return json.loads(path.read_text(encoding="utf-8"))
    return deepcopy(_load_json(str(path), version.st_mtime_ns, version.st_size, version.st_ino))


def write_json(path, data):
    """先写临时文件再改名：网页和流水线同时读写时不会读到半截文件。"""
    path = Path(path)
    import tempfile
    # Concurrent review/render writers must not share the same .tmp filename.
    # Keep the temporary file on this filesystem so replacement stays atomic.
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,
            prefix='.'+path.name+'.',suffix='.tmp',delete=False) as handle:
        tmp=Path(handle.name)
        handle.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    try:
        tmp.replace(path)
        if path.name in REVIEW_INDEX_FILES:
            try:
                REVIEW_REVISION.touch()
            except OSError:
                pass  # A review notification must not interrupt a media job.
    finally:
        tmp.unlink(missing_ok=True)


# The review server watches this small local file, never the media tree.
REVIEW_REVISION = ROOT / "work" / ".review-library-revision"
REVIEW_INDEX_FILES = {"concert.json", "setlist.json", "browser_previews.json",
                      "vertical_source.json", "delivery_bundle.json", "variants.json",
                      "masters.json", "workflow_status.json", "full_concert.json"}


class Concert:
    """concerts/<slug>/
         concert.json   源文件、时长、fps、艺人、日期、场馆        setlist.txt / setlist.json   歌单
         source.mp4     无损 remux（网页预览、高清切片都用它）    captions.srt   内嵌字幕轨
         audio.flac     整场 48k/24bit                           vocals.wav     整场人声
         segments.json  每首歌的起止                              review.json    人工审核结果
         songs/<nn>_<slug>    每首歌：指向 posts/<场次>/<nn>_<slug>/ 的软链接（audio.flac vocals.wav lyrics.txt subs/ covers/ post/）
    """

    def __init__(self, slug):
        self.slug = slug
        self.dir = CONCERTS / slug
        self.songs = self.dir / "songs"
        self.logs = self.dir / "logs"

    def __getattr__(self, key):
        files = {
            "info": "concert.json", "source": "source.mp4", "captions": "captions.srt",
            "audio": "audio.flac", "vocals": "vocals.wav", "setlist_txt": "setlist.txt",
            "setlist": "setlist.json", "segments": "segments.json", "review": "review.json",
            "captions_lines": "captions_lines.json", "features": "features.npz",
        }
        if key in files:
            return self.dir / files[key]
        raise AttributeError(key)

    def load(self, key, default=None):
        return read_json(getattr(self, key), default)

    @property
    def has_cover_pool(self):
        # Kept for older API clients. All current covers are sourced per performance.
        return False

    def items(self):
        return (self.load("setlist") or {}).get("items", [])

    def song_items(self):
        return [it for it in self.items() if it["kind"] == "song"]

    def full_concert_item(self):
        """Return the `00_full_concert` preview descriptor if present (isolated from `song_items()`)."""
        meta = read_json(self.dir / "full_concert.json", None)
        d = self.songs / "00_full_concert"
        if not meta or not d.is_dir():
            return None
        cinfo = read_json(self.info, {}) or {}
        return {
            "idx": 0,
            "name": "00_full_concert",
            "title": meta.get("title") or f"【完整全场】{cinfo.get('title_short') or cinfo.get('title_zh') or self.slug}",
            "artist": cinfo.get("artist") or "",
            "kind": "full_concert",
            "notes": "完整全篇演唱会预览版（与拆分单曲共享字幕时间锚点）",
            "is_full_concert": True,
        }

    def song_dir(self, it):
        return self.songs / it["name"]

    def make_song_dir(self, it):
        """新歌的目录建在 posts/<场次>/<歌名>/，songs/<歌名> 是指过去的软链接（找成品只看 posts/）。"""
        d = self.song_dir(it)
        if not d.exists() and not d.is_symlink():
            real = POSTS / self.slug / it["name"]
            real.mkdir(parents=True, exist_ok=True)
            self.songs.mkdir(parents=True, exist_ok=True)
            d.symlink_to(real)
        return d

    def item(self, key):
        """按序号（8 / "08"）或目录名找歌单条目（同时支持 00_full_concert 全场预览条目）。"""
        if str(key) in ("00_full_concert", "0", "00"):
            fc = self.full_concert_item()
            if fc is not None:
                return fc
        for it in self.items():
            if str(key) in (it["name"], str(it["idx"]), f"{it['idx']:02d}"):
                return it
        raise KeyError(f"歌单里没有 {key}")


def subtitle_video(concert, item, info):
    """Return the visual reference and song-time offset for subtitle and watermark checks."""
    selection = read_json(concert.dir / "vertical_source.json", {}).get("songs", {}).get(item["name"])
    if selection:
        from workflow.vertical_source import prepare
        return prepare(concert, item), 0
    start = (info.get("slice") or [0])[0]
    preview = concert.song_dir(item) / "preview.mp4"
    if preview.is_file():
        return preview, start - (info.get("preview") or [0])[0]
    if concert.source.is_file():
        return concert.source, start
    raise FileNotFoundError(f"{item['name']} 缺少逐曲参考视频和整场原片")
