# -*- coding: utf-8 -*-
"""Canonical posting drafts and cover text/candidate compatibility helpers.

Metadata generation is called by live.stages.posting. AI image production and
release belong to workflow.covers; this module never owns a batch or model queue.
"""

import json
import re
from pathlib import Path

from .paths import ROOT, read_json, write_json

LANG_ZH = {"es": "西班牙语", "en": "英语", "it": "意大利语", "ja": "日语", "ko": "韩语", "zh": "中文", "pt": "葡萄牙语", "fr": "法语", "la": "拉丁语"}
COVER_RE = re.compile(r"^(closeup|half|full|scene|pool|cover)_(\d\d)\.jpg$")   # pool：从整场封面池排的（cover_pool.py）
FRAME_RE = re.compile(r"^frame_(?:(closeup|half|full|scene|pool)_)?(\d\d)_([\d.]+)s\.jpg$")


def save_picked(c, it, cid):
    """选定的候选封面（cid）存成 PNG 放进这首成品所在的 post/：post/<歌>_cover_picked_<日时分>.png 和 _4x3_ 那张；
    审核页「下载」、封面池随机分配都用。单曲的 covers 在 <歌>/post/cover，顺着软链接找。返回存下的路径。"""
    import time
    from PIL import Image
    covers = (c.song_dir(it) / "covers").resolve()
    base = covers.parent.parent if covers.parent.name in ("exp", "post") else covers.parent
    post = base / "post"
    post.mkdir(exist_ok=True)
    stamp = time.strftime("%d%H%M")
    saved = []
    for src, suffix in ((covers / f"{cid}.jpg", ""), (covers / f"{cid}_4x3.jpg", "_4x3")):
        if src.exists():
            dst = post / f"{it['name']}_cover_picked{suffix}_{stamp}.png"
            Image.open(src).convert("RGB").save(dst)
            saved.append(str(dst.relative_to(ROOT)))
    return saved


def cover_candidates(d):
    """covers/ 下的候选：[{id, file, file_4x3, t}]，t 是在整场里的时间（秒）。"""
    cdir = d / "covers"
    if not cdir.exists():
        return []
    reconstructed = read_json(cdir / "reconstructed.json", {}) or {}
    names = sorted(f.name for f in cdir.iterdir())   # 外接盘上 listdir 慢，只列一次
    present = set(names)
    times = {}
    for name in names:
        m = FRAME_RE.match(name)
        if m:
            times[f"{m[1] or 'cover'}_{m[2]}"] = float(m[3])
    out = []
    for name in names:
        m = COVER_RE.match(name)
        if m:
            cid = f"{m[1]}_{m[2]}"
            f43 = f"{cid}_4x3.jpg"
            out.append({"id": cid, "file": f"covers/{name}", "file_4x3": f"covers/{f43}" if f43 in present else None,
                        "t": times.get(cid), "reconstructed": cid in reconstructed})
    order = {"closeup": 0, "half": 1, "full": 2, "cover": 3}   # 特写、半身、全身，按清晰度补的放最后
    out.sort(key=lambda x: (order.get(x["id"].split("_")[0], 9), x["id"]))
    # 排过序（cover_rank.py 的 rank.json）就按名次排：前三是算法推荐，审核页单独一组
    ranked = {x["id"]: x for x in (read_json(cdir / "rank.json", {}) or {}).get("items", [])}
    if ranked:
        for x in out:
            r = ranked.get(x["id"])
            if r:
                x.update(rank=r["rank"], score=r["score"], why=r.get("why"), eyes=r.get("eyes"))
        out.sort(key=lambda x: x.get("rank") or 999)
    return out


def subtitle_line(c, it):
    info = read_json(c.info)
    song = read_json(c.song_dir(it) / "song.json", {})
    if song.get("cover_subtitle"):
        return song["cover_subtitle"]
    langs = song.get("langs") or [song.get("lang", "en")]
    cast = read_json(c.song_dir(it) / "post_draft.json", {}).get("song") or {}
    zh = info.get("title_artist_zh") or cast.get("artist_zh") or info.get("artist_zh")
    en = info.get("title_artist_en") or cast.get("artist") or it.get("artist") or info.get("artist", "")
    if (en.casefold() == info.get("artist", "").casefold() and info.get("artist_zh")
            and not re.search(r"[\u3400-\u9fff]", zh or "")):
        zh = info["artist_zh"]
    # 明确的封面定稿优先；默认同时保留中英文艺名。
    who = song.get("cover_artist") or info.get("cover_artist") or " ".join(dict.fromkeys(x for x in (zh, en) if x))
    # 同台合唱的嘉宾（song.json guests）写在歌手后面：夏奇拉 × 杜阿·利帕（用户 2026-10-26：不能只写夏奇拉）
    who = " × ".join([who] + [g.get("zh") or g["name"] for g in song.get("guests") or []])
    # 第二行带演唱会简称（title_short，没有就用中文名）：洛德 Lorde · ACL音乐节2026 · 中英字幕
    if info.get("selection_only"):
        from workflow.vertical_cover import event_label
        event = event_label(c, it)
    else:
        event = info.get("title_short") or concert_names(info)[0]
    if not who or not event:
        raise ValueError("封面缺少歌手或演出简称，请先补齐投稿资料")
    return " · ".join(x for x in (who, event, f"中{''.join(LANG_ZH.get(x, '外')[0] for x in langs)}字幕") if x)


def concert_names(info):
    """演唱会中文名 / 英文名，都去掉歌手名。英文名优先用 title_en（正式名太长时的简称，如 ACL Festival 2026）。"""
    zh, en = info.get("artist_zh") or info["artist"], info["artist"]
    c_zh = (info.get("title_zh") or "").replace(zh, "", 1).strip()
    c_en = re.sub(rf"^{re.escape(en)}\s+", "", info.get("title_en") or info.get("title") or "").strip()
    return c_zh, c_en


def cover_title(c, it):
    return read_json(c.song_dir(it) / "song.json", {}).get("cover_title") or it["title"]


def _sanitize_cover_title(title):
    """Strip dangling unmatched brackets (e.g. `Intentions ) ft. Quavo`) and noisy soundtrack parentheticals."""
    s = str(title or "").strip()
    # Strip soundtrack / promo parentheticals like "(From Barbie The Album)" or "(Official Video)"
    s = re.sub(r"\s*[\(\[](?:From\s+[^)\]]*Album|From\s+the\s+[^)\]]+|Official\s+[^)\]]+)[\)\]]", "", s, flags=re.I)
    from workflow.bili_title import strip_featured_from_title
    s = strip_featured_from_title(s)
    # Remove unmatched stray closing/opening parentheses or brackets
    if s.count(")") > s.count("("):
        s = re.sub(r"\s*\)\s*", " ", s)
    if s.count("(") > s.count(")"):
        s = re.sub(r"\s*\(\s*", " ", s)
    if s.count("]") > s.count("["):
        s = re.sub(r"\s*\]\s*", " ", s)
    if s.count("[") > s.count("]"):
        s = re.sub(r"\s*\[\s*", " ", s)
    return re.sub(r"\s{2,}", " ", s).strip(" -·")


def compact_cover_title(c, item):
    title = _sanitize_cover_title(cover_title(c, item))
    parts = [part.strip() for part in title.split(" / ")]
    if len(parts) >= 3 or (len(parts) > 1 and len(item["title"].split(" / ")) >= 3):
        return parts[0] + "等串烧"
    return title




def song_title_zh(c, it):
    """歌名的中文译名：翻译流程的歌名步骤（subs result.json 的 title_zh），没有再看字幕片头的 __title__ 缓存；
    和原文一样（TQG / Dai Dai）就没有。"""
    from workflow.song.title_translation import resolved
    chosen = resolved(c.song_dir(it))
    if chosen:
        return chosen if chosen.lower() != it["title"].lower() else ""
    res = read_json(c.song_dir(it) / "subs" / "translation" / "result.json", {}) or {}
    cache = read_json(c.song_dir(it) / "zh_cache.json", {}) or {}
    zh = res.get("title_zh") or next((v for k, v in cache.items() if k.startswith("__title__::")), "")
    m = re.match(r"\s*《(.+?)》", zh or "")
    t = m.group(1).strip() if m else ""
    return "" if not t or t.lower() == it["title"].lower() else t


def post_title(c, it, cast=None, performance=None):
    from workflow.bili_title import for_post
    info = read_json(c.info)
    directory = c.song_dir(it)
    if cast is None:
        post = (read_json(directory / 'post' / (it['name'] + '.json'), {})
                or read_json(directory / 'post_draft.json', {}))
    else:
        post = {'song': cast, 'performance': performance}
    song = post.get('song') or {}
    fallback_event = {'event_zh': info.get('title_zh') or info.get('title'),
                      'event_en': info.get('title_en'), 'date': info.get('date')}
    if info.get('selection_only'):
        fallback_event = {'event': '单曲'}
    post = {**post, 'song': {**song, 'title': song.get('title') or song.get('title_song') or it['title'],
                            'artist': song.get('artist') or it.get('artist') or info.get('artist')},
            'performance': post.get('performance') or fallback_event}
    return for_post(directory, post)


def draft_meta(c, it, seg, a):
    d = c.song_dir(it)
    dst = d / "post_draft.json"
    from post_bili.upload import description
    existing = read_json(dst, {})
    info = read_json(c.info)
    registered_event = it.get("event") if info.get("selection_only") else None
    from workflow.templates import valid_tags
    if existing and len(description(existing)) > 2000 and isinstance(existing.get("intro"), dict):
        existing["intro"] = _trim_intro_to_limit(existing["intro"], max_chars=2000)
        existing["intro_text"] = "\n\n".join(
            existing["intro"][k] for k in ("song", "performance", "lyrics") if existing["intro"].get(k)
        )
        write_json(dst, existing)
    complete = (all((existing.get("intro") or {}).get(k) for k in ("song", "performance", "lyrics"))
                and 200 <= len(description(existing)) <= 2000
                )
    if dst.exists() and not a.force and complete:
        draft = existing
        if registered_event and (draft.get("performance") or {}).get("event") != registered_event:
            draft["performance"] = {**(draft.get("performance") or {}), "event": registered_event}
            write_json(dst, draft)
        from workflow.artist_credit import resolved_chinese_artist
        cast = draft.get('song') or {}
        chinese = resolved_chinese_artist(d, cast.get('artist'), it.get('artist') or read_json(c.info).get('artist'), cast.get('artist_zh'))
        if chinese != cast.get('artist_zh'):
            draft['song'] = {**cast, 'artist_zh': chinese}
            write_json(dst, draft)
        if not valid_tags(draft.get("tags")):
            from workflow.make_meta import generate_tags
            draft["tags"] = generate_tags(draft.get("tags"), cast.get("artist"), it.get("title"),
                                          (draft.get("performance") or {}).get("event"))
            write_json(dst, draft)
        if draft.get("title") != post_title(c, it) or draft.get("intro_text") != description(draft):
            draft["title"] = post_title(c, it)
            draft["intro_text"] = description(draft)
            write_json(dst, draft)
        return
    from workflow import make_meta
    song = read_json(d / "song.json", {})
    lang = "、".join(LANG_ZH.get(x, "原文") for x in (song.get("langs") or [song.get("lang", "en")]))
    songs = c.song_items()
    pos = next(i for i, x in enumerate(songs, 1) if x["name"] == it["name"])
    single = info.get('input_kind') == 'single' or c.slug == 'singles'
    facts = {
        "演唱会": info.get("title"), "艺人": info.get("artist"), "巡演": info.get("tour"),
        "日期": info.get("date"), "场馆": info.get("venue"), "城市": info.get("city"),
        "本场第几首": f"{pos} / {len(songs)}", "歌名": it["title"],
        "原唱 / 合作": it.get("artist"), "歌单备注（setlist.fm）": it.get("notes") or "无",
        "片段时长（秒）": round(seg["end"] - seg["start"]),
        "转播": info.get("broadcast"),
        "参考歌词曲目信息（发行日期、原唱、合作艺人）": [
            x for x in (song.get("reference_facts") or song.get("genius") or []) if x],
    }
    if single:
        source_meta = read_json(c.dir / 'download/meta.json', {})
        facts.pop('本场第几首', None)
        facts['素材名称'] = facts.pop('演唱会')
        source_name = Path(song['source_file']).stem if song.get('source_file') else None
        facts['视频原标题'] = source_meta.get('title') or info.get('video_title') or source_name
        facts['来源频道'] = source_meta.get('channel')
        facts['视频发布日期（不等于歌曲发行或演出日期）'] = source_meta.get('upload_date') or info.get('youtube_upload_date')
        facts['视频原始说明'] = (source_meta.get('description') or '')[:6000]
    performer = it.get("performer") or it.get("artist")
    if it.get("reference_artist"):
        facts["原唱 / 合作"] = it["reference_artist"]
        facts["本视频演唱者"] = performer
    subject = '单曲视频，可能是MV或单次现场' if single else '整场演唱会中的一首'
    performance = ("intro_performance 按本条单曲的实际画面写：MV写叙事、场景与镜头；"
                   "电视或其他现场写已知节目、舞台、演唱方式和实际造型。不要给MV编造现场观众、"
                   "巡演场次、安可或前后曲目，不要混用同名歌曲另一个版本的画面；"
                   if single else
                   "intro_performance 写这场演唱会（巡演、场馆、城市、转播）、这首歌在本场的位置和前后衔接、"
                   "歌单备注里的现场改编或嘉宾，以及这首歌的演出风格、舞台上特别的地方和主唱造型（按「现场画面观察」写）；")
    user = (f"原视频信息（{subject}，以下是全部可用事实）：\n" + json.dumps(facts, ensure_ascii=False, indent=2)
            + f"\n\n字幕：{lang} + 中文（标签写作“中{''.join(x[0] for x in lang.split('、'))}字幕”）"
            + "\n\n补充说明：歌单备注里的英文请转述成中文，不要照抄。"
            + "\n\n介绍篇幅（覆盖上面的字数要求）：intro_song 和 intro_performance 各写约 550 字，intro_lyrics 写约 800 字，三部分合并含空行1800–2000字符，内容要充实："
            + "intro_song 写这首歌的创作 / 发行背景、原唱与合作、风格和主题、成绩与影响；"
            + performance
            + "intro_lyrics 按要求详细讲歌词。只写材料里有的事实和广为人知的常识，不编数字和日期；"
            + ("视频发布日期不能作为歌曲发行或演出日期，来源说明未核实的推断不要写。" if single else
               "这站是巡演的第几站、是不是最后一站，这首是不是安可，材料里没有就不要写（「本场第几首」只说第几首）。"))
    if existing and not (d / "post_draft.before_standard_meta.json").exists():
        write_json(d / "post_draft.before_standard_meta.json", existing)
    video, begin, finish = c.source, seg["start"], seg["end"]
    clip = d / "vertical/original-selected.mp4"
    if clip.is_file():
        video, begin, finish = clip, 0, seg["end"] - seg["start"]
    elif not video.is_file() and song.get("source_file"):
        video = Path(song["source_file"])
    mv = single and (registered_event == 'MV' or re.search(
        r'official\s+(?:music\s+)?video|\bmv\b|\bm\s*[/／⧸]\s*v\b|官方\s*mv',
        ' '.join(str(x or '') for x in [info.get('title'), info.get('title_en'), facts.get('视频原标题')]), re.I))
    notes = make_meta.stage_notes(video, begin, finish, d / ('stage_notes_mv.json' if mv else 'stage_notes.json'),
                                  kind='mv' if mv else 'performance')
    user += make_meta.media_material(notes, make_meta.lyrics_material(d / "lyrics.txt", d / "zh_cache.json"))
    gen = make_meta.generate_intro(user, label=f"元数据 {it['title']}")
    if not valid_tags(gen.get("tags")):
        gen["tags"] = make_meta.generate_tags(gen.get("tags"), it.get("artist") or info.get("artist"), it.get("title"), info.get("title"))
    from workflow.bili_title import posting_artist
    artist_en = gen.get("artist_en") or performer
    artist_zh = gen.get("artist_zh")
    if (it.get("reference_artist") or it.get("performer")) and artist_en != performer:
        artist_en, artist_zh = performer, None
    artist_zh, artist_en = posting_artist(
        {"artist": artist_en, "artist_zh": artist_zh}, info)
    from workflow.artist_credit import resolved_chinese_artist
    artist_zh = resolved_chinese_artist(d, artist_en, performer or info.get('artist'), artist_zh)
    event = registered_event or ("MV" if mv and info.get("selection_only") else gen.get("event"))
    performance = {"event": event or ("单曲" if info.get("selection_only") else info.get("title")),
                   "date": gen.get("event_date") or info.get("date")}
    track = it["title"] if info.get("selection_only") else gen.get("song_title") or it["title"]
    cast = {"artist": artist_en, "artist_zh": artist_zh}
    title_event = performance if info.get("selection_only") else None
    intro_obj = _trim_intro_to_limit(
        {"song": gen.get("intro_song"), "performance": gen.get("intro_performance"), "lyrics": gen.get("intro_lyrics")},
        max_chars=2000,
    )
    gen["intro_song"], gen["intro_performance"], gen["intro_lyrics"] = (
        intro_obj["song"], intro_obj["performance"], intro_obj["lyrics"],
    )
    from workflow.artist_nicknames import artist_nicknames
    nicks = artist_nicknames(artist_en)
    artist_label = " / ".join(dict.fromkeys(p for p in (*nicks[:1], artist_zh, artist_en) if p))
    up_comment = make_meta.generate_up_comment(
        intro_obj, artist_name=artist_label, song_title=track, is_mv=bool(mv), label=f"UP主评论 {it['title']}",
    )
    write_json(dst, {
        "title": post_title(c, it, cast, title_event),
        "song": {"title": track, "artist": artist_en,
                 "artist_zh": artist_zh, "release_year": gen.get("release_year")},
        "performance": performance,
        "intro": intro_obj,
        "intro_text": make_meta.intro_text(gen),
        "up_comment": up_comment,
        "tags": gen.get("tags", []),
        "subtitles": lang.split("、") + ["中文"],
    })


_SENTENCE_END_RE = re.compile(r"[。！？!?\.](?=[”’」』）\)\s]*$)")


def _trim_section_sentence(text, target_len):
    """Trim `text` to <= `target_len` preferring a clean sentence boundary (。！？!?.)."""
    s = str(text or "").strip()
    if len(s) <= target_len:
        return s
    if target_len <= 0:
        return ""
    window = s[:target_len].rstrip()
    # Find last sentence-ending punctuation inside the window (prefer keeping at least 40% of window)
    best = -1
    for m in re.finditer(r"[。！？!?](?:[”’」』）\)])?", window):
        best = m.end()
    if best < 0:
        for m in re.finditer(r"\.(?:\s|$)", window):
            best = m.start() + 1
    if best >= max(20, int(target_len * 0.4)):
        return window[:best].rstrip()
    # Fall back to comma/semicolon boundary before hard slice
    for m in re.finditer(r"[，；,;、]", window):
        best = m.start()
    if best >= max(20, int(target_len * 0.6)):
        return window[:best].rstrip() + "。"
    return window.rstrip("，；,;、 ") + ("。" if re.search(r"[\u3400-\u9fff]", window) and not _SENTENCE_END_RE.search(window) else "")


def _trim_intro_to_limit(intro_obj, max_chars=2000):
    """Deterministically trim the 3 intro sections so `\\n\\n`-joined text is <= `max_chars` (0 LLM calls)."""
    keys = ("song", "performance", "lyrics")
    out = {k: str((intro_obj or {}).get(k) or "").strip() for k in keys}
    for k, v in (intro_obj or {}).items():
        if k not in out:
            out[k] = v

    def _joined_len():
        parts = [out[k] for k in keys if out[k]]
        return len("\n\n".join(parts))

    while _joined_len() > max_chars:
        excess = _joined_len() - max_chars
        # Trim the longest section first (tie-break: lyrics -> performance -> song)
        pick = max(keys, key=lambda k: (len(out[k]), keys.index(k)))
        cur = out[pick]
        if len(cur) <= 30:
            break
        new_target = max(20, len(cur) - excess)
        trimmed = _trim_section_sentence(cur, new_target)
        if len(trimmed) >= len(cur):
            trimmed = cur[: max(1, new_target)].rstrip()
        out[pick] = trimmed
    # Final hard-cap guard if punctuation append pushed 1 char over
    if _joined_len() > max_chars:
        pick = max(keys, key=lambda k: (len(out[k]), keys.index(k)))
        excess = _joined_len() - max_chars
        out[pick] = out[pick][: max(0, len(out[pick]) - excess)].rstrip()
    return out


def validate_presentation(c, it):
    """完成标记前核验实际投稿资料，不能用生成成功代替格式合格。"""
    info = read_json(c.info)
    draft_path = c.song_dir(it) / "post_draft.json"
    draft = read_json(draft_path, {})
    title = draft.get("title") or ""
    target = info.get("title_target_length", 80)
    errors = []
    expected = post_title(c, it)
    if title != expected:
        errors.append("标题与当前统一标题规则不一致")
    if not 1 <= len(title) <= target:
        errors.append(f"标题字符数 {len(title)}，要求 1–{target}")
    cast = draft.get("song") or {}
    if not (cast.get("artist") or info.get("artist")):
        errors.append("缺少歌手资料")
    if not (cast.get("title") or it.get("title")):
        errors.append("缺少歌名资料")
    from post_bili.upload import description
    is_minimalist = bool(
        draft.get("minimalist")
        or info.get("title_mode") == "minimalist"
        or (it or {}).get("title_mode") == "minimalist"
    )
    body = description(draft)
    if not is_minimalist:
        if len(body) > 2000:
            intro = draft.get("intro")
            if isinstance(intro, dict) and any(str(intro.get(k) or "").strip() for k in ("song", "performance", "lyrics")):
                draft["intro"] = _trim_intro_to_limit(intro, max_chars=2000)
                draft["intro_text"] = "\n\n".join(
                    draft["intro"][k] for k in ("song", "performance", "lyrics") if draft["intro"].get(k)
                )
            else:
                draft["intro_text"] = _trim_section_sentence(body, 2000)[:2000]
            write_json(draft_path, draft)
            body = description(draft)
        if not 200 <= len(body) <= 2000:
            errors.append(f"简介字符数 {len(body)}，要求 200–2000")
        if not all((draft.get("intro") or {}).get(k) for k in ("song", "performance", "lyrics")):
            errors.append("简介缺少歌曲、演出或歌词部分")
    subtitle = subtitle_line(c, it)
    if errors:
        raise ValueError("投稿格式检查失败：" + "；".join(errors))
    return {"title_length": len(title), "cover_subtitle": subtitle}
