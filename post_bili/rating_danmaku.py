"""Freeze the latest Bilibili song receipts and track interactive-danmaku readbacks."""
import argparse
from datetime import datetime
import fcntl
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import random
import re
from secrets import token_urlsafe
import sys
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from workflow.artist_credit import canonical_artist_zh, resolved_chinese_artist
from workflow.artist_nicknames import NICKNAMES, artist_nicknames
from workflow.bili_title import concert_directory, posting_artist
from workflow.live.paths import CONCERTS, POSTS, read_json, write_json


TITLE = "艺术氛围设计"
MIN_START = 15
MAX_START = 45
VOTE_MIN_START = 45
VOTE_MAX_START = 70
VOTE_DURATION = 7
VOTE_QUESTION_MAX_UNITS = 12
VOTE_OPTION_MAX_UNITS = 6
VOTE_SYNC_COMMENT = True

# 6-group non-uniform 16-template pool (3+3+3+3+2+2) for live / general music videos.
# Each entry: (template_id, group, question_template, no_artist_fallback, (option1, option2))
LIVE_VOTE_TEMPLATES = (
    # 1. Vibe / 氛围体感 (3)
    ("vibe_1", "vibe", "{artist}的vibe对味吗？", "这段vibe对味吗？", ("越听越沉浸", "氛围直接拉满")),
    ("vibe_2", "vibe", "{artist}的氛围感绝吗？", "这段氛围感绝吗？", ("彻底听进去了", "质感直接封神")),
    ("vibe_3", "vibe", "{artist}的气场太绝了吧？", "这气场也太绝了吧？", ("气场无可替代", "沉浸感拉满了")),
    # 2. 歌词体感 / 双语共鸣 (3)
    ("lyrics_1", "lyrics", "{artist}的歌词戳心吗？", "歌词写进心里了吗？", ("句句写进心里", "越品越有味道")),
    ("lyrics_2", "lyrics", "{artist}最绝的是哪一点？", "最绝的是哪一点？", ("旋律太抓耳了", "唱腔质感绝了")),
    ("lyrics_3", "lyrics", "{artist}哪句词最戳你？", "哪句歌词最戳你？", ("副歌太上头了", "每句都好戳心")),
    # 3. 听感 / 情绪后劲 (3)
    ("feel_1", "feel", "听{artist}是什么体感？", "听完是什么体感？", ("耳朵彻底沦陷", "灵魂都在共振")),
    ("feel_2", "feel", "{artist}的后劲大不大？", "听完后劲大不大？", ("鸡皮疙瘩起来", "根本停不下来")),
    ("feel_3", "feel", "{artist}的情绪拉满了吗？", "情绪直接拉满了吗？", ("直接代入进去", "情绪直击心灵")),
    # 4. 粉丝团建 / 入坑打卡 (3)
    ("fan_1", "fan", "{artist}的粉丝来报到？", "爱听的来报个到？", ("铁粉一直都在", "直接垂直入坑")),
    ("fan_2", "fan", "因为什么爱上{artist}的？", "为什么爱上这旋律？", ("歌声太有魅力", "风格独一无二")),
    ("fan_3", "fan", "听{artist}多少年了？", "单曲循环多少年了？", ("多年的老粉了", "刚入坑就爱上")),
    # 5. 艺术设计 / 视觉美学 (2)
    ("art_1", "art", "{artist}的艺术氛围绝吗？", "艺术氛围设计绝吗？", ("每帧都是艺术", "美学直接拉满")),
    ("art_2", "art", "{artist}的审美在线吗？", "整体审美在线吗？", ("高级感拉满了", "视觉太享受了")),
    # 6. 私藏循环 / 重温陪伴 (2)
    ("replay_1", "replay", "{artist}值得反复重刷吗？", "值得反复重刷吗？", ("必进私藏歌单", "无限重刷预定")),
    ("replay_2", "replay", "今天又来重温{artist}啦？", "今天又来重温啦？", ("听多少遍都爱", "永远听不腻")),
)

# 4 MV-exclusive visual / art-design templates.
MV_EXCLUSIVE_VOTE_TEMPLATES = (
    ("mv_1", "mv_art", "{artist}的MV画面绝吗？", "MV画面也太绝了吧？", ("每帧都能壁纸", "构图光影封神")),
    ("mv_2", "mv_art", "{artist}的MV质感顶吗？", "MV质感太顶了吧？", ("电影级质感", "视觉艺术拉满")),
    ("mv_3", "mv_art", "{artist}的MV镜头绝吗？", "MV镜头也太绝了吧？", ("运镜丝滑封神", "光影构图太绝")),
    ("mv_4", "mv_art", "{artist}的MV导演太懂了？", "MV导演太懂了吧？", ("镜头语言封神", "意境太有味道")),
)

# MV 16-template pool: 6 visual/art (4 MV-exclusive + 2 general art) + 3 vibe + 3 lyrics + 2 feel + 2 fan.
MV_VOTE_TEMPLATES = (
    *MV_EXCLUSIVE_VOTE_TEMPLATES,
    *(t for t in LIVE_VOTE_TEMPLATES if t[1] == "art"),
    *(t for t in LIVE_VOTE_TEMPLATES if t[1] == "vibe"),
    *(t for t in LIVE_VOTE_TEMPLATES if t[1] == "lyrics"),
    *(t for t in LIVE_VOTE_TEMPLATES if t[0] in {"feel_1", "feel_2"}),
    *(t for t in LIVE_VOTE_TEMPLATES if t[0] in {"fan_1", "fan_2"}),
)

GUIDE_STYLE = "follow"
GUIDE_MIN_START = 105
GUIDE_MAX_START = 115
GUIDE_FALLBACK_COUNTDOWN = 30
GUIDE_DURATION = 5
BVID = re.compile(r"BV[0-9A-Za-z]{10}")
_MV_PATTERN = re.compile(
    r"official\s+(?:music\s+)?video|\bmv\b|\bm\s*[/／⧸]\s*v\b|官方\s*mv|官方音乐录影带",
    re.I,
)
COMPLETE = {"verified", "already_present"}
WIDGET_TERMINAL = COMPLETE | {
    "existing_rating", "other_rating",
    "existing_vote", "other_vote",
    "existing_guide", "other_guide",
    "existing_pinned", "comment_disabled", "comment_skipped",
    "offline", "too_short",
}
RETRYABLE = {"not_playable", "too_short", "existing_rating", "other_rating",
             "existing_vote", "other_vote", "existing_guide", "other_guide",
             "existing_pinned", "comment_disabled"}
PENDING = "pending_verification"
SHANGHAI = ZoneInfo("Asia/Shanghai")
_GENERIC_ARTISTS = {"群星", "various artists"}
_NON_ARTIST_TOKENS = {"欧美现场", "中英字幕", "双语字幕", "音乐分享官", "格莱美", "超级碗", "billboard", "grammy"}
_KNOWN_NICKNAMES = {alias for aliases in NICKNAMES.values() for alias in aliases}


def bili_units(text):
    """Match Bilibili's vote-question length counter: ASCII=0.5, non-ASCII=1, rounded up."""
    total = sum(1 if ord(ch) < 128 else 2 for ch in str(text or ""))
    return (total + 1) // 2


def _primary_name(text):
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if not raw:
        return ""
    protected = raw.replace("Mumford & Sons", "Mumford \ue000 Sons")
    first = re.split(r"\s*&\s*|、|，|;|、|\s+(?:feat\.?|ft\.?|with)\s+", protected, maxsplit=1, flags=re.I)[0]
    first = first.replace("\ue000", "&").strip()
    if re.search(r"[\u3400-\u9fff]", first):
        first = first.removesuffix("等").strip()
    return first


def _clean_candidate(name):
    value = _primary_name(name)
    if not value or value.casefold() in _GENERIC_ARTISTS or value.casefold() in _NON_ARTIST_TOKENS:
        return ""
    return value


def artist_candidates(song=None, receipt=None, *, artist=None):
    """Return ordered artist display candidates: Chinese nicknames first, then Chinese name, then English."""
    nicknames = []
    zh_names = []
    en_names = []

    def add_nick(value):
        v = _clean_candidate(value)
        if v and v not in nicknames:
            nicknames.append(v)

    def add_zh(value):
        v = _clean_candidate(value)
        if v and re.search(r"[\u3400-\u9fff]", v) and v not in zh_names:
            zh_names.append(v)

    def add_en(value):
        v = _clean_candidate(value)
        if v and not re.search(r"[\u3400-\u9fff]", v) and v not in en_names:
            en_names.append(v)

    if artist:
        for alias in artist_nicknames(artist):
            add_nick(alias)
        if re.search(r"[\u3400-\u9fff]", artist):
            add_zh(artist)
        else:
            canon = canonical_artist_zh(artist)
            if canon:
                add_zh(canon)
            add_en(artist)

    if song is not None:
        song_dir = Path(song)
        if song_dir.exists():
            page = read_json(song_dir / "post/bili_upload.json", {}) or {}
            for alias in page.get("歌手中文昵称") or []:
                add_nick(alias)
            post = read_json(song_dir / "post" / f"{song_dir.name}.json") or read_json(song_dir / "post_draft.json") or {}
            song_meta = post.get("song") or {}
            info_path = concert_directory(song_dir) / "concert.json"
            info = read_json(info_path, {}) or {}
            credits = read_json(info_path.parent / "vertical_preview.json", {}) or {}
            registered_en = (credits.get("cover_artist_en") or {}).get(song_dir.name)
            registered_zh = (credits.get("cover_artist_zh") or {}).get(song_dir.name)
            if registered_en:
                song_meta = {**song_meta, "artist": registered_en,
                             "artist_zh": registered_zh or song_meta.get("artist_zh")}
            artist_zh, artist_en = posting_artist(song_meta, info)
            artist_zh = resolved_chinese_artist(song_dir, artist_en, info.get("artist") or song_meta.get("artist"), artist_zh)
            curated = song_meta.get("nicknames_zh")
            for alias in artist_nicknames(artist_en, curated):
                add_nick(alias)
            add_zh(artist_zh)
            add_en(artist_en)
            title_from_page = page.get("标题") or ""
            if title_from_page:
                for alias in artist_nicknames(title_from_page):
                    add_nick(alias)

    if isinstance(receipt, dict):
        title = str(receipt.get("title") or "").strip()
        if title:
            for alias in artist_nicknames(title):
                add_nick(alias)
            tokens = title.split()
            if tokens:
                first = tokens[0]
                if first in _KNOWN_NICKNAMES:
                    add_nick(first)
                elif re.search(r"[\u3400-\u9fff]", first) and len(first) <= 6:
                    add_zh(first)
        for tag in receipt.get("tag") or []:
            if isinstance(tag, str):
                for alias in artist_nicknames(tag):
                    add_nick(alias)
                canon = canonical_artist_zh(tag)
                if canon:
                    add_zh(canon)

    return list(dict.fromkeys([*nicknames, *zh_names, *en_names]))


def is_mv(song=None, receipt=None):
    """Detect whether a song/receipt is an official MV (aligned with workflow.live.package)."""
    if song is not None:
        song_dir = Path(song)
        if (song_dir / "stage_notes_mv.json").is_file():
            return True
        info = read_json(concert_directory(song_dir) / "concert.json", {}) or {}
        if info.get("input_kind") == "concert" and not info.get("selection_only"):
            return False
        post = read_json(song_dir / "post" / f"{song_dir.name}.json") or read_json(song_dir / "post_draft.json") or {}
        perf = post.get("performance") or {}
        source = post.get("source") or {}
        page = read_json(song_dir / "post/bili_upload.json", {}) or {}
        haystack = " ".join(str(x or "") for x in (
            info.get("title"), info.get("title_zh"), info.get("title_en"),
            info.get("cover_event_short"),
            perf.get("event"), perf.get("event_zh"), perf.get("event_en"),
            source.get("title"), page.get("标题"),
        ))
        if _MV_PATTERN.search(haystack):
            return True
    if isinstance(receipt, dict):
        haystack = " ".join([
            str(receipt.get("title") or ""),
            *(str(t) for t in (receipt.get("tag") or [])),
        ])
        if _MV_PATTERN.search(haystack):
            return True
    return False


def render_vote_question(template_text, fallback_text, candidates):
    """Fill {artist} into template_text within Bilibili's 12-unit limit."""
    for name in candidates:
        q = template_text.format(artist=name)
        if bili_units(q) <= VOTE_QUESTION_MAX_UNITS:
            return q
    short_tpl = template_text.rstrip("？")
    if short_tpl != template_text:
        for name in candidates:
            q = short_tpl.format(artist=name)
            if bili_units(q) <= VOTE_QUESTION_MAX_UNITS:
                return q
    for name in candidates:
        if "·" in name:
            short = name.split("·", 1)[0].strip()
            if short:
                for tpl in (template_text, short_tpl):
                    q = tpl.format(artist=short)
                    if bili_units(q) <= VOTE_QUESTION_MAX_UNITS:
                        return q
    return fallback_text


def build_vote_payload(song=None, receipt=None, *, artist=None, mv=None, template=None, rng=None):
    """Choose a template from the 16-item Live or MV pool and render question + options."""
    mv_flag = is_mv(song=song, receipt=receipt) if mv is None else bool(mv)
    pool = MV_VOTE_TEMPLATES if mv_flag else LIVE_VOTE_TEMPLATES
    chosen = template or (rng or random).choice(pool)
    candidates = artist_candidates(song=song, receipt=receipt, artist=artist)
    question = render_vote_question(chosen[2], chosen[3], candidates)
    return {
        "template_id": chosen[0],
        "group": chosen[1],
        "is_mv": mv_flag,
        "question": question,
        "options": list(chosen[4]),
        "sync_comment": VOTE_SYNC_COMMENT,
    }


def vote_question(song=None, receipt=None, *, artist=None, mv=None, template=None, rng=None):
    """Convenience helper returning the rendered vote question string."""
    return build_vote_payload(song=song, receipt=receipt, artist=artist, mv=mv, template=template, rng=rng)["question"]


def resolve_up_comment(song=None, receipt=None, *, comment=None, generate=False):
    """Resolve persisted UP owner comment from explicit text, review override, draft, or bili_upload.json."""
    if comment is not None:
        return re.sub(r"\s+", " ", str(comment)).strip()
    if song is not None:
        song_dir = Path(song)
        if song_dir.exists():
            review_path = concert_directory(song_dir) / "review.json"
            review_entry = (read_json(review_path, {}) or {}).get("songs", {}).get(song_dir.name, {})
            for candidate in (
                review_entry.get("up_comment"),
                (read_json(song_dir / "post/bili_upload.json", {}) or {}).get("UP主评论"),
                (read_json(song_dir / "post" / f"{song_dir.name}.json", {}) or {}).get("up_comment"),
                (read_json(song_dir / "post_draft.json", {}) or {}).get("up_comment"),
            ):
                if isinstance(candidate, str) and candidate.strip():
                    return re.sub(r"\s+", " ", candidate).strip()
            if generate:
                from workflow.make_meta import ensure_up_comment
                return ensure_up_comment(song_dir)
    if isinstance(receipt, dict):
        for key in ("up_comment", "UP主评论"):
            val = receipt.get(key)
            if isinstance(val, str) and val.strip():
                return re.sub(r"\s+", " ", val).strip()
    return ""


def build_interactive_spec(song=None, receipt=None, *, artist=None, mv=None,
                           rating_start=None, vote_start=None, guide_start=None,
                           vote_template=None, up_comment=None, generate_comment=False,
                           include_comment_slot=False, rng=None):
    """Build the unified rating + vote + guide (+ pinned UP comment) spec for a video."""
    picker = rng or random
    r_start = picker.randint(MIN_START, MAX_START) if rating_start is None else int(rating_start)
    v_start = picker.randint(VOTE_MIN_START, VOTE_MAX_START) if vote_start is None else int(vote_start)
    g_start = picker.randint(GUIDE_MIN_START, GUIDE_MAX_START) if guide_start is None else int(guide_start)
    vote_info = build_vote_payload(song=song, receipt=receipt, artist=artist, mv=mv, template=vote_template, rng=picker)
    spec = {
        "start": r_start,
        "vote": {
            "start": v_start,
            **vote_info,
        },
        "guide": {
            "start": g_start,
            "style": GUIDE_STYLE,
            "fallback_countdown": GUIDE_FALLBACK_COUNTDOWN,
        },
    }
    comment_text = resolve_up_comment(song=song, receipt=receipt, comment=up_comment, generate=generate_comment)
    if comment_text:
        spec["comment"] = {"text": comment_text, "pin": True}
    elif include_comment_slot and song is not None and Path(song).exists():
        spec["comment"] = {"text": "", "pin": True, "song_dir": str(Path(song))}
    return spec


def now():
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def _publish_json_paths(posts, concerts=CONCERTS):
    paths = []
    seen_real = set()

    def add(p):
        try:
            key = os.path.realpath(p)
        except OSError:
            key = str(p)
        if key not in seen_real:
            seen_real.add(key)
            paths.append(p)

    if posts and Path(posts).is_dir():
        for entry in os.scandir(posts):
            if not entry.is_dir() or entry.name.startswith(("bili_", ".")):
                continue
            direct = Path(entry.path) / "post" / "publish.json"
            if direct.is_file():
                add(direct)
                continue
            try:
                for sub in os.scandir(entry.path):
                    if sub.is_dir():
                        nested = Path(sub.path) / "post" / "publish.json"
                        if nested.is_file():
                            add(nested)
            except OSError:
                continue
    if concerts and Path(concerts).is_dir():
        for entry in os.scandir(concerts):
            if not entry.is_dir():
                continue
            songs_dir = Path(entry.path) / "songs"
            if not songs_dir.is_dir():
                continue
            try:
                for sub in os.scandir(songs_dir):
                    if sub.is_dir():
                        nested = Path(sub.path) / "post" / "publish.json"
                        if nested.is_file():
                            add(nested)
            except OSError:
                continue
    return paths


def latest_receipts(posts, count, *, concerts=CONCERTS):
    paths = _publish_json_paths(posts, concerts=concerts)
    records = {}
    for path in paths:
        receipt = read_json(path, {})
        bvid = receipt.get("bvid") or ""
        submitted = receipt.get("submitted_at")
        if not BVID.fullmatch(bvid) or not submitted:
            continue
        date = datetime.fromisoformat(submitted)
        if date.tzinfo is None:
            date = date.replace(tzinfo=SHANGHAI)
        song_dir = path.parent.parent
        try:
            song_rel = str(song_dir.relative_to(posts))
        except ValueError:
            song_rel = str(song_dir)
        row = {
            "bvid": bvid,
            "aid": receipt.get("aid"),
            "title": receipt.get("title", ""),
            "tag": receipt.get("tag") or [],
            "submitted_at": date.astimezone(SHANGHAI).isoformat(),
            "song": song_rel,
            "song_dir": str(song_dir),
        }
        if bvid not in records or row["submitted_at"] < records[bvid]["submitted_at"]:
            records[bvid] = row
    ordered = sorted(records.values(), key=lambda row: (row["submitted_at"], row["bvid"]), reverse=True)
    if count is not None and len(ordered) < count:
        raise ValueError(f"歌曲投稿回执只有 {len(ordered)} 条，无法生成 {count} 首计划")
    return ordered if count is None else ordered[:count]


def is_job_finished(job):
    """Return True only when every widget requested by the job reached a terminal status."""
    result = job.get("result") or {}
    status = result.get("status")
    if not status:
        return False
    # Legacy rating-only jobs without vote/guide/comment specs stay compatible.
    if "vote" not in job and "guide" not in job and "comment" not in job:
        return status in WIDGET_TERMINAL
    if status == PENDING or status == "not_playable":
        return False
    rating_status = (result.get("rating") or {}).get("status") or status
    if rating_status not in WIDGET_TERMINAL:
        return False
    if "vote" in job and (result.get("vote") or {}).get("status") not in WIDGET_TERMINAL:
        return False
    if "guide" in job and (result.get("guide") or {}).get("status") not in WIDGET_TERMINAL:
        return False
    if "comment" in job and (result.get("comment") or {}).get("status") not in WIDGET_TERMINAL:
        return False
    return status in WIDGET_TERMINAL | {"partial_complete"}


def create_plan(posts, count):
    rows = latest_receipts(posts, count)
    for row in rows:
        song_path = Path(row.get("song_dir") or (posts / row["song"]))
        spec = build_interactive_spec(song=song_path, receipt=row)
        row.update(spec)
    return {"created_at": now(), "title": TITLE, "type": "heart",
            "vote": {"live_templates": len(LIVE_VOTE_TEMPLATES), "mv_templates": len(MV_VOTE_TEMPLATES),
                     "sync_comment": VOTE_SYNC_COMMENT},
            "guide": {"style": GUIDE_STYLE, "fallback_countdown": GUIDE_FALLBACK_COUNTDOWN},
            "records": rows, "results": {}}


def record_results(plan, results):
    candidates = {row["bvid"]: row for row in plan["records"]}
    valid_statuses = COMPLETE | RETRYABLE | {PENDING, "partial_complete"}
    for result in results:
        bvid = result["bvid"]
        if bvid not in candidates:
            raise ValueError(f"{bvid} 不在本次计划中")
        status = result["status"]
        if status not in valid_statuses:
            raise ValueError(f"{bvid} 的处理状态未知")
        rating_res = result.get("rating") or result
        rating_status = rating_res.get("status") or status
        if rating_status in COMPLETE | {PENDING} and not (
                type(rating_res.get("start")) is int and MIN_START <= rating_res["start"] <= MAX_START
                and rating_res.get("type") == "heart" and rating_res.get("title") == TITLE
                and str(result.get("cid", "")).isdigit()):
            raise ValueError(f"{bvid} 缺少稿件分 P、起点或爱心样式记录")
        previous = plan["results"].get(bvid, {})
        if previous.get("status") in COMPLETE and status not in COMPLETE:
            continue
        if previous.get("status") == PENDING and result.get("cid") and previous.get("cid") and result["cid"] != previous["cid"]:
            raise ValueError(f"{bvid} 的回读结果与待核验提交不一致")
        if previous.get("status") not in COMPLETE:
            plan["results"][bvid] = {**result, "checked_at": now()}


def serve_progress(path):
    """Move queue rows and checkpoints between cua_repl and the local plan."""
    if not path.is_file():
        raise FileNotFoundError(path)
    endpoint = "/" + token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, ack=None):
            plan = read_json(path)
            queue = [{
                "bvid": row["bvid"],
                "start": row["start"],
                **({"vote": row["vote"]} if "vote" in row else {}),
                **({"guide": row["guide"]} if "guide" in row else {}),
                "result": plan["results"].get(row["bvid"]),
            } for row in plan["records"]]
            body = (
                '<!doctype html><meta charset="utf-8"><title>B 站互动弹幕进度</title>'
                '<form method="post"><label for="result">本次回读结果</label>'
                '<textarea id="result" name="result" required></textarea>'
                '<button type="submit">记录结果</button></form>'
                '<pre id="ack">' + escape(json.dumps(ack, ensure_ascii=False)) + '</pre>'
                '<details><summary>批次</summary><pre id="queue">'
                + escape(json.dumps(queue, ensure_ascii=False)) + '</pre></details>'
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; form-action 'self'")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == endpoint:
                self.respond()
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != endpoint or self.headers.get("Origin") != origin:
                self.send_error(403)
                return
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 8192:
                    raise ValueError("结果大小不符合预期")
                result = json.loads(parse_qs(self.rfile.read(size).decode())["result"][0])
                with path.with_suffix(".lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    plan = read_json(path)
                    record_results(plan, [result])
                    write_json(path, plan)
                    ack = plan["results"][result["bvid"]]
            except (KeyError, TypeError, ValueError):
                self.send_error(400)
                return
            self.respond(ack)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        print(origin + endpoint, flush=True)
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    plan_parser = commands.add_parser("plan")
    plan_parser.add_argument("--count", type=int, default=380)
    next_parser = commands.add_parser("next")
    next_parser.add_argument("--limit", type=int, default=10)
    mode = next_parser.add_mutually_exclusive_group()
    mode.add_argument("--retry", action="store_true")
    mode.add_argument("--verify-only", action="store_true")
    commands.add_parser("record", help="Read a JSON array of browser results from stdin")
    commands.add_parser("serve", help="Connect the local progress file to cua_repl")
    args = parser.parse_args()
    if getattr(args, "count", 1) < 1 or getattr(args, "limit", 1) < 1:
        parser.error("数量必须为正整数")
    if args.command == "plan":
        args.plan.parent.mkdir(parents=True, exist_ok=True)
    if args.command == "serve":
        serve_progress(args.plan)
        return
    with args.plan.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        plan = read_json(args.plan)
        if args.command == "plan":
            if plan is None:
                plan = create_plan(POSTS, args.count)
                write_json(args.plan, plan)
            elif len(plan["records"]) != args.count:
                parser.error("现有计划数量不同")
            print(len(plan["records"]))
        elif plan is None:
            parser.error("指定的计划不存在")
        elif args.command == "record":
            record_results(plan, json.load(sys.stdin))
            write_json(args.plan, plan)
        else:
            results = plan["results"]
            if args.verify_only:
                rows = [result for result in results.values() if result["status"] == PENDING]
            else:
                rows = [row for row in plan["records"] if row["bvid"] not in results]
                if args.retry:
                    rows.extend(row for row in plan["records"]
                                if results.get(row["bvid"], {}).get("status") in RETRYABLE)
            print(json.dumps(rows[:args.limit], ensure_ascii=False))


if __name__ == "__main__":
    main()
