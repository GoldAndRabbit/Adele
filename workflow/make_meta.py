#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
投稿元数据 JSON：标题（固定格式，build_title 拼）、歌曲介绍、演出介绍、歌词介绍、标签、文件路径。

事实依据：posts/<name>/meta.json 里 yt-dlp 抓到的视频标题 / 简介 / 发布日期；
现场画面观察（stage_notes：均匀截 8 帧给 Qwen，只描述看得到的造型、舞台、伴舞）；
歌词原文 + 中文翻译（lyrics_material）。模型负责整理成中文，不允许编造材料里没有的信息。

python workflow/make_meta.py --name sobaniirune --cover posts/sobaniirune/post/cover/cover_01.jpg
产物: posts/<name>/post/<name>.json
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llm import chat_json, vision_json  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TITLE_PREFIX = "[4K60帧/Hi-Res]"
from workflow.templates import (
    TITLE_MAX, DESC_MIN, DESC_MAX as INTRO_MAX, INTRO_FLOORS,
    UP_COMMENT_MIN, UP_COMMENT_MAX, normalize_tags,
)

SYSTEM_PROMPT = """你是 B 站音乐 UP 主「朝阳Adele」的投稿编辑。根据给出的原视频信息，输出 JSON：
{
  "artist_zh": "艺人常用中文名（没有通行译名就用原名）",
  "artist_en": "艺人英文/罗马字名",
  "song_title": "歌名（保持原文）",
  "song_title_zh": "歌名的中文名：有通行译名用通行译名，没有就按意思简短意译（不要音译）；节目名、带编号的、和原文一样的填空字符串",
  "release_year": 发行年份数字，不确定填 null,
  "event": "演出/节目/演唱会名称",
  "event_zh": "演出的简短中文名，不带艺人名、带年份（如“马德里演唱会2026”“圣雷莫音乐节2020”“温布利演唱会2025”）",
  "event_en": "演出的简短英文/原文名，不带艺人名、带年份（如“Live from Madrid 2026”“Sanremo 2020”“THE FIRST TAKE”）",
  "event_date": "演出或视频发布日期 YYYY-MM-DD，不确定填 null",
  "intro_song": "歌曲介绍",
  "intro_performance": "演出介绍",
  "intro_lyrics": "歌词介绍",
  "tags": ["标签", ...]
}

介绍要求：
- 简体中文，口吻自然，像 UP 主写给观众的简介；三部分合并后含空行总长 1800~2000 字符，目标 1900~1980；intro_song 约 500~600 字，intro_performance 约 500~600 字，intro_lyrics 约 750~850 字。三部分均须完整，按实际材料分配篇幅
- intro_song：歌曲背景、发行年份、成绩/影响、风格与主题
- intro_performance：这次演出/节目是什么、在哪里/什么形式；演出风格和氛围；舞台上特别的地方（布景、大屏、灯光特效、
  伴舞编排、走下舞台和观众互动等）；主唱的造型（服装、配饰、发型）。造型和舞台以「现场画面观察」为准，
  观察里没有的不写；观察里认不准的东西（比如大屏上是什么动物）就笼统说，不要坐实
- intro_lyrics：详细讲歌词——讲了一个什么故事 / 什么情绪，按段落怎么推进（主歌、副歌、桥段各写了什么），
  关键的意象、比喻、双关、俚语和文化背景，帮看不懂原文的观众读懂这首歌。以给出的「歌词」材料为准，
  用自己的话解释意象和叙事推进，避免逐句引用或大段翻译原词
- 只使用提供材料里的事实和广为人知的常识；材料里没有、你也不确定的，宁可不写，不要编数字和日期
- 没有明确材料支持时，不写榜单、获奖、评论界反馈、社交媒体热议或“迅速引发广泛关注”等宣传套话。
  不写“具体日期不详”“目前数据尚未公开”“虽然缺乏成绩数据”等资料缺失提示来凑字数；改用可听的音乐表现、已确认的画面和中文歌词解读充实内容
- 频道/节目的通用口号、规则（如 THE FIRST TAKE 的“一支麦克风”）不是这次演出的事实，不要当作演出细节写
- 材料里只给了罗马字/英文的人名，保持原样，不要自己配汉字
- 不确定某人在演出中是唱还是说唱，就统一说“演唱”；避免“国民级”“家喻户晓”这类无依据的夸张
- 艺人英文名用官方英文/罗马字（如 Thelma Aoyama）
- intro_song、intro_performance 不引用歌词
- 不要介绍视频本身的制作（字幕收录了什么、字幕颜色/样式、4K/60帧/画质处理等），观众不需要；只写歌和演出
- 平台合规表达（硬性要求）：简介面向国内视频平台公开展示，严禁出现“毒品、可卡因、海洛因、冰毒、大麻、吸毒、贩毒、嗑药、致幻剂、自杀、自残、割腕、色情、情色、脱衣舞、枪杀、屠杀、脏话粗口”等敏感红线词；即使解读歌曲隐喻、媒体双重解读或暗黑情绪，也必须使用克制优雅的乐评表达（例如用“难以戒断的危险诱惑”“令人麻木又沉溺的依赖感”“失控的派对狂欢”“情绪低谷与自我挣扎”等替代）
- tags 提供相关候选词，最多12个，不重复，每个最多20字符，中文为主，包含本曲歌手、歌曲、演出／节目及相关音乐与字幕标签；不编造、不用无关词凑数"""


def generate_tags(existing, *facts):
    candidates = existing if isinstance(existing, list) else []
    return normalize_tags([*candidates, *facts, "音乐分享官"])


def subs_title_zh(d):
    """字幕片头的中文歌名（翻译流程第 7 步定的，或定稿表里的 __title__）：投稿标题以它为准，两处一致。没有就返回 None。"""
    import re
    from song.title_translation import resolved
    if resolved(d):
        return resolved(d)
    f = Path(d) / "subs" / "translation" / "result.json"
    m = re.match(r"\s*《(.+?)》", (json.loads(f.read_text()).get("title_zh") or "") if f.exists() else "")
    return m.group(1).strip() if m else None


def build_title(artist_zh, artist_en, song, song_zh, event_zh, event_en, subs, **kwargs):
    from bili_title import build_title as fixed_title
    return fixed_title(artist_zh, artist_en, song, song_zh, event_zh, event_en, subs, **kwargs)


def subs_tag(langs):
    """['意大利语', '中文'] -> 中意字幕；['西班牙语', '英语', '中文'] -> 中西英字幕。"""
    xs = [x for x in langs if x and x not in ("中文", "原文")]
    return f"中{''.join(x[0] for x in xs)}字幕" if xs else ""


TITLE_FIELDS_PROMPT = """根据投稿信息，给出标题用的字段，输出 JSON：
{"artist_zh": "艺人常用中文名（没有通行译名就用原名）", "artist_en": "艺人英文/罗马字名",
 "song_title_zh": "歌名的中文名：有通行译名用通行译名，没有就按意思简短意译（不要音译）；节目名、带编号的、和原文一样的填空字符串",
 "event_zh": "演出的简短中文名，不带艺人名、带年份（如“马德里演唱会2026”“圣雷莫音乐节2020”“温布利演唱会2025”）",
 "event_en": "演出的简短英文/原文名，不带艺人名、带年份（如“Live from Madrid 2026”“Sanremo 2020”“THE FIRST TAKE”）"}
只用给出的信息，不要编造。"""


def lyrics_material(lyrics_txt, zh_cache=None, limit=6000):
    """歌词原文 + 中文翻译（translate_ass 的缓存）+ 翻译时写的歌曲解读，给模型写歌词介绍用。"""
    lines = [l.strip() for l in Path(lyrics_txt).read_text().splitlines() if l.strip()] if Path(lyrics_txt).exists() else []
    cache = json.loads(Path(zh_cache).read_text()) if zh_cache and Path(zh_cache).exists() else {}
    out = [f"{l}｜{cache[l]}" if cache.get(l) else l for l in lines]
    text = "\n".join(out)[:limit]
    brief = cache.get("__brief__")
    return (f"翻译时整理的歌曲解读：{brief}\n\n" if brief else "") + ("歌词（原文｜中文）：\n" + text if text else "")


def stage_notes(video, t0, t1, cache_path, n=8, kind='performance'):
    """现场画面观察：在 [t0, t1] 里均匀截 n 帧给 Qwen，只描述看得到的造型、舞台、伴舞和风格。结果缓存到 cache_path。"""
    cache_path = Path(cache_path)
    if cache_path.exists():
        return json.loads(cache_path.read_text())
    import io
    import make_cover
    imgs = []
    for i in range(n):
        b = io.BytesIO()
        make_cover.grab(video, t0 + (t1 - t0) * (i + 0.5) / n).resize((960, 540)).save(b, "JPEG", quality=85)
        imgs.append(b.getvalue())
    subject = '官方MV' if kind == 'mv' else '现场演出'
    context = ('这是MV的叙事画面。室内、车内或外景本身不是舞台大屏，演员不自动叫伴舞。'
               '不要臆测镜头、字幕或装饰上数字的寓意，只描述可见事实。' if kind == 'mv' else '')
    try:
        notes = vision_json(
            f"你是{subject}画面观察员。只描述图里确实看得到的东西，不猜测、不编造。" + context + "大屏影像、道具、雕塑里的动物不要判断具体物种"
            "（低清截图里狼、熊、狗很容易认错），只写“动物形象”加颜色和大小；文字、标志看不清就不写。输出 JSON。",
            f"这 {n} 张是同一首歌的{subject}按时间顺序截的画面。用中文描述，输出 JSON：" + context +
            '{"outfit": "主唱的造型（服装款式、颜色、材质、配饰、发型；中途换装就分别写）", '
            '"stage": "舞台布景、大屏画面、灯光、特效（火焰/烟雾/彩带等）、道具", '
            '"performers": "伴舞 / 乐手 / 嘉宾的人数、服装和动作，主唱有没有走下舞台、和观众互动", '
            '"style": "整体视觉风格和氛围（几个词）"}',
            imgs, label="现场画面")
    except RuntimeError as exc:
        if "DataInspectionFailed" not in str(exc):
            raise
        print("现场画面材料不可用，简介仅使用已确认的歌曲、演出与歌词资料", flush=True)
        return {}
    cache_path.write_text(json.dumps(notes, ensure_ascii=False, indent=1))
    return notes


def media_material(notes, lyrics):
    """拼进 user prompt 的两段材料：现场画面观察 + 歌词。"""
    out = ""
    if notes:
        out += "\n\n现场画面观察（从这段视频均匀截图后看到的，写演出介绍的造型 / 舞台以这个为准）：\n" + json.dumps(notes, ensure_ascii=False, indent=2)
    if lyrics:
        out += "\n\n" + lyrics
    return out


def intro_text(gen):
    """简介正文：歌曲介绍 + 演出介绍 + 歌词介绍，空行分开（自动过滤平台红线词为克制乐评表达）。"""
    from workflow.compliance import sanitize_intro_text
    raw = "\n\n".join(x.strip() for x in (gen.get("intro_song"), gen.get("intro_performance"), gen.get("intro_lyrics")) if x)
    return sanitize_intro_text(raw)




def unique_intro(gen):
    """A repeated model supplement must not count as new description content."""
    seen = set()
    for key in INTRO_FLOORS:
        kept = []
        for sentence in re.split(r'(?<=[。！？])', gen.get(key, '')):
            normalized = re.sub(r'\s+', '', sentence).casefold().strip('。！？')
            if len(normalized) >= 12 and any(normalized in previous for previous in seen):
                continue
            if normalized:
                kept.append(sentence)
                seen.add(normalized)
        gen[key] = ''.join(kept).strip()
    return gen


def complete_intro(gen):
    return (DESC_MIN <= len(intro_text(gen)) <= INTRO_MAX
            and all(len(gen.get(k, '').strip()) >= floor for k, floor in INTRO_FLOORS.items()))


def generate_intro(user, label="介绍"):
    gen = chat_json(SYSTEM_PROMPT, user + "\n先写完整初稿，三部分合计2300–2700个中文字符。可以超2000，程序随后删完整句子。", temperature=0.5, label=label)
    keys = ("intro_song", "intro_performance", "intro_lyrics")
    # Keep useful prose: short model replies are expanded, never discarded.
    for attempt in range(5):
        unique_intro(gen)
        if len(intro_text(gen)) > INTRO_MAX:
            fit_intro(gen, label)
        length = len(intro_text(gen))
        if complete_intro(gen):
            return gen
        print(f"{label} 已保留初稿 {length} 字符，补写后再删减", flush=True)
        extra = chat_json(SYSTEM_PROMPT,
            user + "\n以下是保留的初稿：\n" + json.dumps(gen, ensure_ascii=False)
            + "\n不要重写或重复已有句子。只返回三个intro字段的新增段落，每部分补充约500个中文字符。"
              "只解释材料支持的音乐、现场和歌词意象，不添加未知事实，不引用歌词。程序将拼接，再删完整句子。",
            temperature=0.5, label=label + " 补写")
        for key in keys:
            text = extra.get(key, "").strip()
            if text:
                gen[key] = (gen.get(key, "").strip() + "\n\n" + text).strip()
    fit_intro(gen, label)
    unique_intro(gen)
    if complete_intro(gen):
        return gen
    raise ValueError(f"{label} 简介补写删减仍未达到三部分1800–2000字符要求")


def fit_intro(gen, label=""):
    """Trim whole middle or final sentences, keeping three parts and 1800+ chars."""
    import re
    keys = ("intro_song", "intro_performance", "intro_lyrics")
    if len(intro_text(gen)) <= INTRO_MAX:
        return gen
    original = len(intro_text(gen))
    parts = {key: re.findall(r'[^。！？]+[。！？][”’」』）]*|[^。！？]+$', gen.get(key, "")) for key in keys}
    removed = 0
    while len(intro_text(gen)) > INTRO_MAX:
        candidates = []
        # Trim the longest section first instead of exhausting the song's
        # introduction before touching the other two sections.
        for key in sorted(keys, key=lambda k: len(gen.get(k, '')), reverse=True):
            rows = parts[key]
            # Keep the opening sentence of each section; middle sentences first.
            candidates.extend((key, i) for i in sorted(range(1, len(rows)),
                              key=lambda i: abs(i - (len(rows)-1)/2)))
        for key, index in candidates:
            proposed = "".join(parts[key][:index] + parts[key][index+1:]).strip()
            if len(proposed) < INTRO_FLOORS[key] or len(intro_text({**gen, key: proposed})) < DESC_MIN:
                continue
            parts[key].pop(index)
            gen[key] = proposed
            removed += 1
            break
        else:
            break  # Ask for a new draft rather than cutting a sentence in half.
    print(f"{label} 简介 {original} → {len(intro_text(gen))} 字符，删除 {removed} 个完整句子")
    return gen


UP_COMMENT_LIVE_PROMPT = """你是 B 站欧美音乐现场频道的 UP 主，正在写这条现场视频的置顶评论。
要求：
1. 只基于给出的「第一部分：歌曲背景」和「第二部分：本次演出」的已核对事实进行浓缩，绝不编造日期、奖项、榜单、场馆或未提及的细节。
2. 结构：先用 1–2 句点出歌曲背景与音乐风格，再用 1–2 句写本次现场最具画面感的舞台/氛围亮点，最后用 1 句自然轻松的提问邀请粉丝在评论区互动。
3. 字数严格控制在 120–160 字（单段纯文本，不换行，不带任何标签/话题/Markdown/表情符号，不提画质/字幕制作）。
4. 语气像懂音乐的同好 UP 主，自然顺口，可自然使用给定的歌手中文昵称，避免生硬的百科腔。
只输出严格 JSON：{"up_comment": "..."}"""

UP_COMMENT_MV_PROMPT = """你是 B 站欧美音乐频道的 UP 主，正在写这支官方 MV 的置顶评论。
要求：
1. 只基于给出的「第一部分：歌曲背景」「第二部分：MV 视觉美学」和「第三部分：歌词解读」的已核对事实进行浓缩，绝不编造日期、奖项、榜单或未提及的细节。
2. 结构：先用 1 句点出歌曲背景与风格，再用 1 句凝练 MV 的视觉美学/镜头质感，再用 1–2 句提炼最戳心的核心歌词意象，最后用 1 句自然轻松的提问邀请粉丝在评论区互动。
3. 字数严格控制在 150–195 字（单段纯文本，不换行，不带任何标签/话题/Markdown/表情符号，不提画质/字幕制作）。
4. 语气像懂音乐的同好 UP 主，自然顺口，可自然使用给定的歌手中文昵称，避免生硬的百科腔。
只输出严格 JSON：{"up_comment": "..."}"""


def _clean_up_comment(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _split_cn_sentences(text):
    return [s.strip() for s in re.findall(r"[^。！？!?]+[。！？!?]?", str(text or "")) if s.strip()]


def fallback_up_comment(intro, *, is_mv=False):
    """Deterministic sentence-level condensation when LLM is unavailable."""
    song = _clean_up_comment((intro or {}).get("song"))
    perf = _clean_up_comment((intro or {}).get("performance"))
    lyrics = _clean_up_comment((intro or {}).get("lyrics"))
    chunks = []
    for text, limit in ((song, 1), (perf, 1), (lyrics, 1) if is_mv else ("", 0)):
        if not text or not limit:
            continue
        sents = _split_cn_sentences(text)
        picked = "".join(sents[:limit]).strip() if sents else text[:75]
        if picked:
            chunks.append(picked)
    if not chunks:
        return ""
    ending = "哪一幕画面或哪句歌词最戳你？" if is_mv else "这场现场哪个瞬间最让你惊艳？"
    body = "".join(chunks)
    if len(body) + len(ending) > UP_COMMENT_MAX:
        sents = _split_cn_sentences(body)
        acc = ""
        for s in sents:
            if len(acc) + len(s) + len(ending) <= UP_COMMENT_MAX:
                acc += s
        body = acc or body[:UP_COMMENT_MAX - len(ending)]
    return (body + ending).strip()


def generate_up_comment(intro, *, artist_name="", song_title="", is_mv=False, label="UP主评论"):
    """Generate a concise UP owner pinned comment from intro.song + intro.performance (+ intro.lyrics for MV)."""
    intro = intro or {}
    song_part = (intro.get("song") or "").strip()
    perf_part = (intro.get("performance") or "").strip()
    lyrics_part = (intro.get("lyrics") or "").strip()
    if not (song_part or perf_part):
        return ""
    system = UP_COMMENT_MV_PROMPT if is_mv else UP_COMMENT_LIVE_PROMPT
    payload = [
        f"歌名：{song_title or '未知'}",
        f"歌手称呼：{artist_name or '未知'}",
        f"视频类型：{'官方MV' if is_mv else '现场演出'}",
        f"\n【第一部分：歌曲背景】\n{song_part}",
        f"\n【第二部分：{'MV 视觉与画面' if is_mv else '本次演出与舞台'}】\n{perf_part}",
    ]
    if is_mv and lyrics_part:
        payload.append(f"\n【第三部分：歌词解读】\n{lyrics_part[:900]}")
    user = "\n".join(payload)
    best = ""
    for attempt in range(3):
        try:
            res = chat_json(system, user, temperature=0.4 if attempt == 0 else 0.3,
                            label=f"{label}" + (f" 重试{attempt}" if attempt else ""))
        except Exception as exc:
            print(f"  {label} LLM 生成失败（{str(exc)[:80]}），使用规则浓缩兜底", flush=True)
            return fallback_up_comment(intro, is_mv=is_mv)
        comment = _clean_up_comment((res or {}).get("up_comment"))
        if UP_COMMENT_MIN <= len(comment) <= UP_COMMENT_MAX:
            return comment
        if comment and (not best or abs(len(comment) - 160) < abs(len(best) - 160)):
            best = comment
        user = ("\n".join(payload)
                + f"\n\n上一版共 {len(comment)} 字，超出目标范围，请调整至 "
                + ("150–195" if is_mv else "120–160") + " 字之间，保持完整句子与自然互动收尾。")
    if best and len(best) <= UP_COMMENT_MAX:
        return best
    return fallback_up_comment(intro, is_mv=is_mv)


def _intro_from_desc(desc):
    paras = [p.strip() for p in re.split(r"\n\s*\n", str(desc or "").strip()) if p.strip()]
    if len(paras) >= 3:
        return {"song": paras[0], "performance": paras[1], "lyrics": "\n\n".join(paras[2:])}
    if len(paras) == 2:
        return {"song": paras[0], "performance": paras[1], "lyrics": ""}
    if len(paras) == 1:
        return {"song": paras[0], "performance": "", "lyrics": ""}
    return {}


def ensure_up_comment(directory, *, force=False, use_llm=True):
    """Ensure a song directory has a persisted up_comment in post_draft.json or post/<name>.json."""
    d = Path(directory)
    single_path = d / "post" / f"{d.name}.json"
    draft_path = d / "post_draft.json"
    bili_path = d / "post/bili_upload.json"
    target_path = single_path if single_path.is_file() else (draft_path if draft_path.is_file() else None)
    post = json.loads(target_path.read_text()) if target_path else {}
    bili = json.loads(bili_path.read_text()) if bili_path.is_file() else {}
    existing = _clean_up_comment(post.get("up_comment") or bili.get("UP主评论"))
    if existing and not force:
        return existing
    intro = post.get("intro") or {}
    if not (intro.get("song") or intro.get("performance")):
        intro = _intro_from_desc(bili.get("简介") or post.get("intro_text"))
    if not (intro.get("song") or intro.get("performance")):
        return ""
    from post_bili.rating_danmaku import artist_candidates, is_mv
    mv = is_mv(song=d, receipt={"title": bili.get("标题") or post.get("title") or ""})
    candidates = artist_candidates(song=d, receipt={"title": bili.get("标题") or post.get("title") or ""})
    artist_label = " / ".join(candidates[:2])
    song_title = (post.get("song") or {}).get("title") or d.name
    if use_llm:
        comment = generate_up_comment(intro, artist_name=artist_label, song_title=song_title,
                                      is_mv=mv, label=f"UP主评论 {d.name}")
    else:
        comment = fallback_up_comment(intro, is_mv=mv)
    if comment:
        if target_path:
            post["up_comment"] = comment
            from workflow.live.paths import write_json
            write_json(target_path, post)
        if bili_path.is_file():
            bili["UP主评论"] = comment
            from post_bili.upload import dump
            bili_path.write_text(dump(bili))
    return comment


def reintro(name, note=None):
    """已有投稿只重写介绍（歌曲 + 演出 + 歌词三段），标题、歌名、标签不动。"""
    d = ROOT / "posts" / name
    dst = d / "post" / f"{name}.json"
    post = json.loads(dst.read_text())
    meta = json.loads((d / "meta.json").read_text()) if (d / "meta.json").exists() else {}
    source = {k: meta.get(k) for k in ("title", "channel", "upload_date", "duration", "webpage_url")}
    source["description"] = (meta.get("description") or "")[:4000]
    known = {"歌名": (post.get("song") or {}).get("title"), "艺人": (post.get("song") or {}).get("artist"),
             "演出": post.get("performance")}
    user = ("原视频信息：\n" + json.dumps(source, ensure_ascii=False, indent=2)
            + "\n\n已定的投稿信息（歌名、艺人以这个为准）：\n" + json.dumps(known, ensure_ascii=False, indent=2)
            + f"\n\n字幕：{' + '.join(post.get('subtitles') or [])}")
    if note:
        user += f"\n\n补充说明：{note}"
    dur = float(meta.get("duration") or 0) or None
    notes = stage_notes(d / "source.mp4", 0.0, dur, d / "stage_notes.json") if dur and (d / "source.mp4").exists() else None
    user += media_material(notes, lyrics_material(d / "lyrics.txt", d / "zh_cache.json"))
    gen = generate_intro(user, label=f"介绍 {name}")
    post["intro"] = {"song": gen.get("intro_song"), "performance": gen.get("intro_performance"), "lyrics": gen.get("intro_lyrics")}
    from post_bili.rating_danmaku import artist_candidates, is_mv
    mv = is_mv(song=d, receipt={"title": post.get("title") or ""})
    cands = artist_candidates(song=d, receipt={"title": post.get("title") or ""})
    post["up_comment"] = generate_up_comment(
        post["intro"], artist_name=" / ".join(cands[:2]),
        song_title=(post.get("song") or {}).get("title") or name, is_mv=mv, label=f"UP主评论 {name}",
    )
    dst.write_text(json.dumps(post, ensure_ascii=False, indent=2) + "\n")
    return post["intro"]


def retitle(name):
    """已有投稿只换标题（按新格式），介绍、标签不动。"""
    dst = ROOT / "posts" / name / "post" / f"{name}.json"
    post = json.loads(dst.read_text())
    info = {k: post.get(k) for k in ("title", "song", "performance", "intro", "source")}
    f = chat_json(TITLE_FIELDS_PROMPT, json.dumps(info, ensure_ascii=False, indent=2), temperature=0.2, label="标题字段")
    song = post.get("song") or {}
    perf = post.get("performance") or {}
    from workflow.artist_credit import canonical_artist_zh
    artist_en = f.get("artist_en") or song.get("artist")
    song.update({"artist_zh": canonical_artist_zh(artist_en) or f.get("artist_zh") or song.get("artist_zh"),
                 "title_zh": subs_title_zh(ROOT / "posts" / name) or f.get("song_title_zh") or ""})
    perf.update({"event_zh": f.get("event_zh"), "event_en": f.get("event_en")})
    post["song"], post["performance"] = song, perf
    post["title"] = build_title(song.get("artist_zh"), f.get("artist_en") or song.get("artist"), song.get("title"),
                                song.get("title_zh"), perf.get("event_zh"), perf.get("event_en"),
                                subs_tag(post.get("subtitles") or []))
    dst.write_text(json.dumps(post, ensure_ascii=False, indent=2) + "\n")
    return post["title"]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", required=True)
    p.add_argument("--subtitle-langs", default="", help="字幕语言，如 '日语,中文'；默认从字幕文件推断")
    p.add_argument("--video", help="成品视频，默认 post/<name>/<name> 4K60FPS Sub-WaterMark.mp4")
    p.add_argument("--cover", help="选定的封面")
    p.add_argument("--note", help="补充给模型的信息（如演唱会名称、你想强调的点）")
    p.add_argument("--retitle", action="store_true", help="已有投稿 JSON 只按新格式重写标题，介绍和标签不动")
    p.add_argument("--reintro", action="store_true", help="已有投稿 JSON 只重写介绍（歌曲 + 演出 + 歌词），标题和标签不动")
    a = p.parse_args()
    if a.reintro:
        print(json.dumps(reintro(a.name, a.note), ensure_ascii=False, indent=2))
        return
    if a.retitle:
        t = retitle(a.name)
        print(f"{len(t)} 字：{t}")
        return

    meta_path = ROOT / "posts" / a.name / "meta.json"
    if not meta_path.exists():
        sys.exit(f"缺少 {meta_path}（download 阶段生成）")
    meta = json.loads(meta_path.read_text())

    source = {k: meta.get(k) for k in ("title", "channel", "upload_date", "duration", "tags", "webpage_url")}
    source["description"] = (meta.get("description") or "")[:4000]
    user = "原视频信息：\n" + json.dumps(source, ensure_ascii=False, indent=2)
    langs = [x for x in a.subtitle_langs.split(",") if x] or ["原文", "中文"]
    user += f"\n\n字幕：{' + '.join(langs)}（标签写作“中{langs[0][0]}字幕”这类形式）"
    if a.note:
        user += f"\n\n补充说明：{a.note}"
    d = ROOT / "posts" / a.name
    dur = float(meta.get("duration") or 0) or None
    notes = stage_notes(d / "source.mp4", 0.0, dur, d / "stage_notes.json") if dur and (d / "source.mp4").exists() else None
    user += media_material(notes, lyrics_material(d / "lyrics.txt", d / "zh_cache.json"))

    gen = generate_intro(user, label="元数据")
    from workflow.artist_credit import canonical_artist_zh
    if canonical_artist_zh(gen.get("artist_en")):
        gen["artist_zh"] = canonical_artist_zh(gen.get("artist_en"))
    title = build_title(gen.get("artist_zh"), gen.get("artist_en"), gen.get("song_title") or "",
                        subs_title_zh(ROOT / "posts" / a.name) or gen.get("song_title_zh"), gen.get("event_zh"), gen.get("event_en"), subs_tag(langs))

    video = Path(a.video) if a.video else ROOT / "posts" / a.name / "post" / f"{a.name} 4K60FPS Sub-WaterMark.mp4"
    # 16:9 和 4:3 两种封面（make_cover.py 同时生成 cover_XX.jpg 和 cover_XX_4x3.jpg）
    cover = a.cover or (f"posts/{a.name}/post/cover/cover_01.jpg"
                        if (ROOT / "posts" / a.name / "post" / "cover" / "cover_01.jpg").exists() else None)
    cover_43 = cover[:-4] + "_4x3.jpg" if cover else None
    out = {
        "name": a.name,
        "title": title,
        "song": {
            "title": gen.get("song_title"),
            "artist": gen.get("artist_en"),
            "artist_zh": gen.get("artist_zh"),
            "title_zh": subs_title_zh(ROOT / "posts" / a.name) or gen.get("song_title_zh") or "",
            "release_year": gen.get("release_year"),
        },
        "performance": {
            "event": gen.get("event"),
            "event_zh": gen.get("event_zh"),
            "event_en": gen.get("event_en"),
            "date": gen.get("event_date"),
        },
        "intro": {
            "song": gen.get("intro_song"),
            "performance": gen.get("intro_performance"),
            "lyrics": gen.get("intro_lyrics"),
        },
        "up_comment": generate_up_comment(
            {"song": gen.get("intro_song"), "performance": gen.get("intro_performance"), "lyrics": gen.get("intro_lyrics")},
            artist_name=gen.get("artist_zh") or gen.get("artist_en") or "",
            song_title=gen.get("song_title") or a.name,
            is_mv=bool(re.search(r"official\s+(?:music\s+)?video|\bmv\b|官方\s*mv", f"{title} {meta.get('title') or ''}", re.I)),
            label=f"UP主评论 {a.name}",
        ),
        "tags": generate_tags(gen.get("tags"), gen.get("artist_en"), gen.get("song_title"), gen.get("event")),
        "subtitles": langs,
        "spec": {"resolution": "3840x2160", "fps": 60, "audio": "FLAC 48kHz/24bit (Hi-Res)"},
        "files": {
            "video": str(video.relative_to(ROOT)) if video.is_relative_to(ROOT) else str(video),
            "cover": cover,
            "cover_4x3": cover_43 if cover_43 and (ROOT / cover_43).exists() else None,
            "subtitle": f"posts/{a.name}/lyrics.ass",
        },
        "source": {
            "url": meta.get("webpage_url"),
            "title": meta.get("title"),
            "channel": meta.get("channel"),
        },
    }
    dst = ROOT / "posts" / a.name / "post" / f"{a.name}.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(f"写入 {dst}")


if __name__ == "__main__":
    main()
