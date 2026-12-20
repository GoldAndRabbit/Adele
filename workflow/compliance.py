"""Pre-subtitles and pre-upload Bilibili content compliance audit.

Two fail-closed gates share one schema (`pass` / `review` / `block`):
1. `check_pre(concert, item)` — runs BEFORE heavy vocal separation / ASR / covers:
   deterministic rule scan on title & lyrics + 12-frame MV visual check (VLM) +
   contextual LLM judgment. Writes `reports/compliance_pre.json`.
2. `check_post(directory, page)` — runs BEFORE Bilibili upload on the final
   title, tags, description, and poetic subtitles. Writes `reports/compliance_post.json`.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.request

from PIL import Image, ImageDraw

from workflow.live.paths import CONCERTS, ROOT, Concert, read_json, write_json

POLICY_VERSION = "bili-compliance-v3"
PRE_REPORT = "reports/compliance_pre.json"
POST_REPORT = "reports/compliance_post.json"

# Permanently blocked artists (e.g. frequent political/war/riot newsreel MV imagery on Bilibili).
BLOCKED_ARTISTS = (
    "linkin park",
    "林肯公园",
)
_BLOCKED_ARTIST_RE = re.compile(
    r"(?:(?<![a-z0-9])linkin\s*park(?![a-z0-9])|林肯公园)",
    re.I,
)


def is_blocked_artist(*texts):
    """Return True if any artist/title/tag/description matches a permanently blocked artist."""
    for t in texts:
        if isinstance(t, (list, tuple, set)):
            joined = " ".join(str(x or "") for x in t)
        else:
            joined = str(t or "")
        if joined and _BLOCKED_ARTIST_RE.search(joined):
            return True
    return False


# Visual findings matching explicit drug use, firearms/gore, hard sexual content,
# or political/historical/war/riot/catastrophe/self-harm redlines are deterministically
# escalated to `block` even if the VLM conservatively emits `review`.
VISUAL_BLOCK_RE = re.compile(
    r"吸毒|抽大麻|吸食大麻|大麻|毒品|嗑药|吞药|注射毒品|白色粉末"
    r"|血腥|血迹|枪击|枪指人|枪口指|拔枪|持枪|射杀|自残|自杀|割腕|上吊"
    r"|全裸|露点|透视露点|脱衣舞|钢管舞|BDSM|捆绑"
    r"|政治人物|国家领导人|独裁者|希特勒|纳粹|万字符|法西斯|集中营|大屠杀|铁丝网囚犯"
    r"|敏感旗帜|敏感标志|政治标语|政治游行|抗议游行|示威游行|街头骚乱|骚乱|暴乱|防暴警察|警民冲突|催泪瓦斯|燃烧瓶|防毒面具"
    r"|核爆|核爆炸|蘑菇云|坦克|导弹|轰炸|战争画面|战火|历史灾难|911|恐怖袭击|世贸大厦|伤亡尸体|尸体|历史新闻|新闻蒙太奇",
    re.I,
)
VISUAL_NEGATED_RE = re.compile(r"(?:未见|无明显|没有|不含|并未出现|不涉及)[^，。；;\n]{0,12}")

LEVEL_ORDER = {"unchecked": 0, "pass": 1, "review": 2, "block": 3}

CATEGORY_LABELS = {
    "sexual": "色情/擦边",
    "violence": "暴力/枪支/自残",
    "drugs": "毒品/违禁",
    "profanity": "粗口/脏话",
    "sensitive": "敏感/其他红线",
}

# Hard red-line terms in Chinese/English titles, tags, descriptions, or lyrics.
HARD_RULES = {
    "sexual": re.compile(
        r"\b(?:bdsm|s&m|porno?|pornography|orgasm|strip\s*club|pole\s*danc\w*|blowjob|handjob)\b"
        r"|虐恋|色情|情色|全裸|露点|脱衣舞|淫秽|嫖娼|约炮|性交|做爱",
        re.I,
    ),
    "violence": re.compile(
        r"\b(?:kill\s+you|murder\w*|massacre|suicide|hang\s+myself|slit\s+my\s+wrist|russian\s+roulette"
        r"|pulled?\s+out\s+(?:that\s+|a\s+|my\s+)?gun|shot\s+a\s+man|pull\s+the\s+trigger)\b"
        r"|杀了你|自杀|自残|割腕|上吊|屠杀|凶杀|枪杀|血腥暴力|俄罗斯轮盘|枪击|扣动扳机|拔出枪",
        re.I,
    ),
    "drugs": re.compile(
        r"\b(?:cocaine|heroin|methamphetamine|crack\s+cocaine|overdose|weed|marijuana|mary\s+jane|molly|meth)\b"
        r"|吸毒|贩毒|毒品|毒瘾|冰毒|海洛因|可卡因|大麻|嗑药|致幻剂",
        re.I,
    ),
    "profanity": re.compile(
        r"\b(?:motherfuck\w*|fuck\w*|cunt|whore|slut|nigga\w*|bitch\w*)\b"
        r"|操你|他妈的|婊子|贱人",
        re.I,
    ),
}

SOFT_RULES = {
    "sexual": re.compile(
        r"\b(?:sexy|naked|nude|strip|twerk|horny|kinky|dick|cock|pussy|tits|booty|ass)\b"
        r"|性暗示|挑逗|呻吟|皮鞭|锁链|性权力|性爱|性感|诱惑|裸体|脱衣|屁股",
        re.I,
    ),
    "violence": re.compile(
        r"\b(?:gun|guns|shoot|shooting|trigger|stab|corpse|violent|violence|bloody)\b"
        r"|扣动扳机|枪击|谋杀|尸体|血迹|暴力|杀人|开枪",
        re.I,
    ),
    "drugs": re.compile(
        r"\b(?:drugs?|get\s+high)\b",
        re.I,
    ),
    "profanity": re.compile(
        r"\b(?:shit\w*|asshole|puke)\b|混蛋|粗口",
        re.I,
    ),
}


def now_iso():
    return datetime.now().astimezone().isoformat()


def max_level(*levels):
    valid = [lv for lv in levels if lv in LEVEL_ORDER]
    return max(valid, key=lambda lv: LEVEL_ORDER[lv]) if valid else "unchecked"


def audit_before_subtitles_enabled():
    return read_json(ROOT / "delivery_defaults.json", {}).get("compliance_check_before_subtitles", False) is True


def compliance_vlm_config():
    cfg = read_json(ROOT / "delivery_defaults.json", {}).get("compliance") or {}
    tile = cfg.get("vlm_tile_size") or [480, 270]
    return {
        "backend": os.environ.get("COMPLIANCE_VLM_BACKEND") or cfg.get("vlm_backend") or "ollama",
        "model": os.environ.get("COMPLIANCE_VLM_MODEL") or cfg.get("vlm_model") or "qwen2.5vl:7b",
        "ollama_host": (os.environ.get("COMPLIANCE_OLLAMA_HOST") or cfg.get("vlm_ollama_host") or "http://127.0.0.1:11434").rstrip("/"),
        "ollama_models_dir": os.environ.get("OLLAMA_MODELS") or cfg.get("vlm_ollama_models_dir") or "/Volumes/harddisk_5T/adele-workflow/ollama-models",
        "frames": int(os.environ.get("COMPLIANCE_VLM_FRAMES") or cfg.get("vlm_frames") or 24),
        "frames_per_sheet": int(cfg.get("vlm_frames_per_sheet") or 12),
        "adaptive": bool(cfg.get("vlm_adaptive", True)),
        "tile_size": (int(tile[0]), int(tile[1])),
    }


def _ollama_ping(host, timeout=2.0):
    try:
        with urllib.request.urlopen(f"{host}/api/version", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_ollama_ready(host, models_dir):
    """Ensure local Ollama daemon is reachable, auto-starting with external models dir if needed."""
    if _ollama_ping(host):
        return True
    env = {
        **os.environ,
        "OLLAMA_MODELS": str(models_dir),
        "OLLAMA_HOST": host.replace("http://", "").replace("https://", ""),
        "OLLAMA_FLASH_ATTENTION": "1",
        "OLLAMA_KV_CACHE_TYPE": "q8_0",
    }
    Path(models_dir).mkdir(parents=True, exist_ok=True)
    log_path = ROOT / "work/ollama.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log_f:
        subprocess.Popen(
            ["ollama", "serve"],
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=log_f,
            env=env,
            start_new_session=True,
        )
    for _ in range(16):
        time.sleep(0.5)
        if _ollama_ping(host):
            return True
    raise RuntimeError(f"本地 Ollama 服务未就绪：{host}")


def unload_ollama_model(model=None, host=None):
    """Release Ollama model from GPU/RAM immediately after an audit batch."""
    cfg = compliance_vlm_config()
    model = model or cfg["model"]
    host = (host or cfg["ollama_host"]).rstrip("/")
    if not _ollama_ping(host, timeout=1.5):
        return False
    payload = json.dumps({"model": model, "keep_alive": 0}).encode("utf-8")
    req = urllib.request.Request(
        f"{host}/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10):
            return True
    except Exception:
        return False


def _parse_json_object(raw):
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if m:
            return json.loads(m.group(0))
        raise


def _ollama_vision_json(system, prompt, image_bytes, *, model, host, models_dir, keep_alive="5m"):
    ensure_ollama_ready(host, models_dir)
    payload = json.dumps({
        "model": model,
        "stream": False,
        "format": "json",
        "keep_alive": keep_alive,
        "options": {"temperature": 0.1, "num_predict": 512, "num_ctx": 4096},
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": prompt,
                "images": [base64.b64encode(image_bytes).decode("ascii")],
            },
        ],
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{host}/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        body = json.loads(r.read().decode("utf-8"))
    content = ((body.get("message") or {}).get("content")) or ""
    return _parse_json_object(content)


def _dedupe_preserve(items):
    out, seen = [], set()
    for item in items:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _fmt_ts(seconds):
    sec = max(0, int(round(float(seconds))))
    mm, ss = divmod(sec, 60)
    return f"{mm:02d}:{ss:02d}"


def _snippet(text, start, end, radius=24):
    """Extract a clean original-text quote around a regex match."""
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    # Trim to sentence/newline boundary when close
    nl_l = text.rfind("\n", lo, start)
    if nl_l != -1:
        lo = nl_l + 1
    nl_r = text.find("\n", end, hi)
    if nl_r != -1:
        hi = nl_r
    chunk = re.sub(r"\s+", " ", text[lo:hi]).strip()
    if lo > 0 and nl_l == -1:
        chunk = "…" + chunk
    if hi < len(text) and nl_r == -1:
        chunk = chunk + "…"
    return chunk


def _parse_ass_cues(ass_text):
    """Parse Dialogue lines from ASS text -> list of `(start_sec, clean_line)`."""
    cues = []
    for line in (ass_text or "").splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", 9)
        if len(parts) < 10:
            continue
        ts = parts[1].strip()
        m = re.match(r"(\d+):(\d+):(\d+(?:\.\d+)?)", ts)
        if not m:
            continue
        sec = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        raw = re.sub(r"\{[^}]*\}", "", parts[9])
        clean = " / ".join(p.strip() for p in raw.replace("\\n", "\\N").split("\\N") if p.strip())
        if clean:
            cues.append((sec, clean))
    return cues


def _norm_words(text):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", str(text or "").lower()).strip()


def _find_ass_cue_for_quotes(text, cues):
    """Find the earliest ASS `(sec, clean)` cue matching any quoted phrase in `text`."""
    if not text or not cues:
        return None
    quotes = re.findall(r"[“\"'「]([^”\"'」]{3,80})[”\"'」]", text)
    # Sort longer quotes first for higher precision
    quotes.sort(key=len, reverse=True)
    for q in quotes:
        nq = _norm_words(q)
        if len(nq) < 3:
            continue
        for sec, clean in cues:
            if nq in _norm_words(clean):
                return sec, clean
    return None


def _annotate_quote_timestamps(points, ass_text):
    """Ensure lyric/AI points referencing quoted lyrics carry exact `[MM:SS]` timestamps."""
    cues = _parse_ass_cues(ass_text)
    if not cues:
        return _dedupe_preserve(points)
    out = []
    for p in points:
        text = str(p or "").strip()
        if not text:
            continue
        if not re.search(r"\[\d{2}:\d{2}\]", text):
            found = _find_ass_cue_for_quotes(text, cues)
            if found:
                sec, _ = found
                text = f"[{_fmt_ts(sec)}] {text}"
        out.append(text)
    return _dedupe_preserve(out)


def _locate_matches(pat, *, title="", tags="", desc="", lyrics="", ass_text="", limit=3):
    """Find exact locations (timestamp or paragraph + original quote) for regex matches."""
    locations = []
    seen = set()
    cues = _parse_ass_cues(ass_text)

    def add(loc):
        if loc not in seen and len(locations) < limit:
            seen.add(loc)
            locations.append(loc)

    # 1. Title / Tags
    for field_name, content in (("标题", title), ("标签", tags)):
        if not content:
            continue
        for m in pat.finditer(content):
            add(f"[{field_name}] 命中「{m.group(0)}」：「{_snippet(content, m.start(), m.end(), 22)}」")
            if len(locations) >= limit:
                return locations

    # 2. Subtitles with exact MM:SS timestamps
    if cues:
        for sec, clean in cues:
            m = pat.search(clean)
            if m:
                add(f"[{_fmt_ts(sec)}] 字幕命中「{m.group(0)}」：「{clean[:72]}」")
                if len(locations) >= limit:
                    return locations

    # 3. Description with paragraph number + linked lyric timestamp if quoted, else marked text-only
    if desc:
        paras = [p.strip() for p in re.split(r"\n\s*\n+", desc) if p.strip()]
        for idx, para in enumerate(paras, 1):
            m = pat.search(para)
            if m:
                found = _find_ass_cue_for_quotes(para, cues)
                snip = _snippet(para, m.start(), m.end(), 24)
                if found:
                    sec, _ = found
                    add(f"[{_fmt_ts(sec)}] 简介第{idx}段命中「{m.group(0)}」：「{snip}」")
                else:
                    add(f"[仅简介文案·第{idx}段] 命中「{m.group(0)}」：「{snip}」")
                if len(locations) >= limit:
                    return locations

    # 4. Plain lyrics with line number + original line (when ASS not yet generated)
    if lyrics and not ass_text:
        for idx, line in enumerate(lyrics.splitlines(), 1):
            m = pat.search(line)
            if m:
                add(f"歌词第{idx}行命中「{m.group(0)}」：「{line.strip()[:72]}」")
                if len(locations) >= limit:
                    return locations

    return locations


def scan_text_rules(fields):
    """Fast deterministic scan over named text fields (title, tags, desc, lyrics, subtitles).

    Returns `{level, categories, points, hits}`. Every point includes exact
    timestamp (`[MM:SS]`) or paragraph/line location + original text excerpt.
    """
    hits = {}
    categories = []
    points = []
    level = "pass"

    title_str = str(fields.get("title") or "")
    tags_str = str(fields.get("tags") or "")
    title_tags = f"{title_str} {tags_str}".strip()
    body_desc = str(fields.get("desc") or "")
    ass_text = str(fields.get("subtitles") or "")
    plain_lyrics = str(fields.get("lyrics") or "")
    body_lyrics = ass_text or plain_lyrics

    for cat in CATEGORY_LABELS:
        hard_pat = HARD_RULES.get(cat)
        soft_pat = SOFT_RULES.get(cat)
        cat_hits = {}
        if hard_pat:
            ht = sorted({m.group(0).lower() for m in hard_pat.finditer(title_tags)})
            hd = sorted({m.group(0).lower() for m in hard_pat.finditer(body_desc)})
            hl = sorted({m.group(0).lower() for m in hard_pat.finditer(body_lyrics)})
            if ht:
                cat_hits["title_tag_hard"] = ht[:8]
            if hd:
                cat_hits["desc_hard"] = hd[:8]
            if hl:
                cat_hits["lyrics_hard"] = hl[:8]
        if soft_pat:
            st = sorted({m.group(0).lower() for m in soft_pat.finditer(title_tags)})
            sd = sorted({m.group(0).lower() for m in soft_pat.finditer(body_desc)})
            sl = sorted({m.group(0).lower() for m in soft_pat.finditer(body_lyrics)})
            if st:
                cat_hits["title_tag_soft"] = st[:8]
            if sd:
                cat_hits["desc_soft"] = sd[:8]
            if sl:
                cat_hits["lyrics_soft"] = sl[:8]

        if not cat_hits:
            continue

        hard_title = cat_hits.get("title_tag_hard", [])
        hard_desc = cat_hits.get("desc_hard", [])
        hard_lyrics = cat_hits.get("lyrics_hard", [])
        soft_title = cat_hits.get("title_tag_soft", [])
        soft_desc = cat_hits.get("desc_soft", [])
        soft_lyrics = cat_hits.get("lyrics_soft", [])

        label = CATEGORY_LABELS[cat]
        triggered = False
        chosen_pat = hard_pat if (hard_title or hard_desc or hard_lyrics) else soft_pat
        if hard_title:
            level = max_level(level, "block")
            triggered = True
        elif cat == "drugs" and (hard_desc or hard_lyrics):
            # 出现毒品/大麻/可卡因等明确涉毒词一律判高危拦截
            level = max_level(level, "block")
            triggered = True
        elif cat == "violence" and any(k in " ".join([*hard_desc, *hard_lyrics]) for k in ("gun", "shot", "trigger", "枪", "扳机", "kill you", "自杀", "自残")):
            level = max_level(level, "block")
            triggered = True
        elif cat in ("sexual", "violence") and len(hard_desc) >= 2:
            level = max_level(level, "block")
            triggered = True
        elif cat == "profanity":
            # 标题/标签/简介出现粗口需拦截复核；主流欧美流行歌曲歌词中少量口语感叹词（fuck/bitch/shit）不误拦，仅高密度极端粗口才报 review
            total_profanity_hits = len(hard_pat.findall(body_lyrics)) if hard_pat else 0
            if hard_desc or soft_title or len(soft_desc) >= 2 or total_profanity_hits >= 25:
                level = max_level(level, "review")
                triggered = True
        elif hard_desc or hard_lyrics or soft_title or len(soft_desc) >= 2:
            level = max_level(level, "review")
            triggered = True
        elif cat in ("sexual", "violence", "drugs") and len(soft_lyrics) >= 3:
            level = max_level(level, "review")
            triggered = True

        if triggered:
            categories.append(cat)
            hits[cat] = cat_hits
            locs = _locate_matches(
                chosen_pat, title=title_str, tags=tags_str, desc=body_desc,
                lyrics=plain_lyrics, ass_text=ass_text, limit=3,
            )
            if not locs and soft_pat is not chosen_pat and soft_pat is not None:
                locs = _locate_matches(
                    soft_pat, title=title_str, tags=tags_str, desc=body_desc,
                    lyrics=plain_lyrics, ass_text=ass_text, limit=3,
                )
            if locs:
                points.extend(f"[{label}] {loc}" for loc in locs)
            else:
                terms = _dedupe_preserve([*hard_title, *hard_desc, *hard_lyrics, *soft_title, *soft_desc, *soft_lyrics])
                points.append(f"[{label}] 命中风险词：{', '.join(terms[:5])}")

    return {
        "level": level,
        "categories": _dedupe_preserve(categories),
        "points": _dedupe_preserve(points),
        "hits": hits,
    }


def extract_contact_sheets(source_path, span=None, *, frames=24, frames_per_sheet=12, cols=4, tile_size=(384, 216), interleave=True):
    """Sample `frames` evenly across the clip in parallel and pack into 1+ labelled JPEG contact sheets.

    When `interleave=True` and multiple sheets are built, Sheet 1 receives evenly-spaced
    frames across the entire clip (`#1, #3, #5, ...`) and Sheet 2 fills in the midpoints
    (`#2, #4, #6, ...`), enabling fast 12-frame full-song first pass with 24-frame escalation.
    """
    source_path = Path(source_path)
    if not source_path.is_file():
        raise FileNotFoundError(f"原片不存在：{source_path}")
    start, end = (float(span[0]), float(span[1])) if span and len(span) == 2 else (0.0, 0.0)
    if end <= start:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(source_path)],
            capture_output=True, text=True, check=True, timeout=20,
        )
        start, end = 0.0, max(float(probe.stdout.strip() or 0), 1.0)
    duration = max(end - start, 1.0)
    margin = min(duration * 0.06, 8.0)
    lo, hi = start + margin, max(start + margin + 0.5, end - margin)
    times = [lo + (hi - lo) * i / max(frames - 1, 1) for i in range(frames)]

    tw, th = tile_size
    full_frame_map = {}
    sheets = []

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)

        def grab(args):
            idx, t = args
            out = tmp_dir / f"f{idx:02d}.jpg"
            proc = subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.2f}",
                 "-i", str(source_path), "-frames:v", "1", "-q:v", "4", str(out)],
                capture_output=True, timeout=25,
            )
            return idx, t, out if (proc.returncode == 0 and out.is_file()) else None

        with ThreadPoolExecutor(max_workers=min(6, max(1, frames))) as pool:
            extracted = list(pool.map(grab, enumerate(times)))

        n_sheets = max(1, (len(extracted) + frames_per_sheet - 1) // frames_per_sheet)
        if interleave and n_sheets > 1:
            chunks = [extracted[s::n_sheets] for s in range(n_sheets)]
        else:
            chunks = [extracted[off:off + frames_per_sheet] for off in range(0, len(extracted), frames_per_sheet)]

        for chunk in chunks:
            rows = (len(chunk) + cols - 1) // cols
            sheet = Image.new("RGB", (cols * tw, rows * th), (16, 16, 20))
            draw = ImageDraw.Draw(sheet)
            sub_map = {}
            for local_i, (idx, t, out) in enumerate(chunk):
                if out is None:
                    continue
                with Image.open(out) as img:
                    img = img.convert("RGB")
                    img.thumbnail((tw, th), Image.Resampling.LANCZOS)
                    r, c = divmod(local_i, cols)
                    ox = c * tw + (tw - img.width) // 2
                    oy = r * th + (th - img.height) // 2
                    sheet.paste(img, (ox, oy))
                    ts = _fmt_ts(t - start)
                    full_frame_map[idx + 1] = ts
                    sub_map[idx + 1] = ts
                    tag = f"#{idx + 1} {ts}"
                    draw.rectangle([c * tw + 4, r * th + 4, c * tw + 92, r * th + 22], fill=(0, 0, 0))
                    draw.text((c * tw + 8, r * th + 6), tag, fill=(255, 235, 120))
            buf = io.BytesIO()
            sheet.save(buf, format="JPEG", quality=88)
            sheets.append((buf.getvalue(), sub_map))

    return sheets, full_frame_map


def extract_contact_sheet(source_path, span=None, *, frames=12, cols=4, tile_size=(384, 216)):
    """Backward-compatible single contact sheet extractor."""
    sheets, frame_map = extract_contact_sheets(
        source_path, span, frames=frames, frames_per_sheet=frames, cols=cols, tile_size=tile_size,
    )
    return sheets[0][0], frame_map


def compute_frame_map(source_path, span=None, *, frames=12):
    """Compute the deterministic `{frame_index: 'MM:SS'}` map for contact-sheet sampling."""
    source_path = Path(source_path)
    start, end = (float(span[0]), float(span[1])) if span and len(span) == 2 else (0.0, 0.0)
    if end <= start:
        if not source_path.is_file():
            return {}
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(source_path)],
            capture_output=True, text=True, check=True, timeout=20,
        )
        start, end = 0.0, max(float(probe.stdout.strip() or 0), 1.0)
    duration = max(end - start, 1.0)
    margin = min(duration * 0.06, 8.0)
    lo, hi = start + margin, max(start + margin + 0.5, end - margin)
    times = [lo + (hi - lo) * i / max(frames - 1, 1) for i in range(frames)]
    return {idx + 1: _fmt_ts(t - start) for idx, t in enumerate(times)}


def _annotate_frame_timestamps(points, frame_map):
    """Force EVERY `#N` frame reference to carry the exact authoritative `[MM:SS]` from `frame_map`."""
    if not frame_map:
        return _dedupe_preserve(points)
    fmap = {int(k): v for k, v in frame_map.items()}

    def repl(m):
        num = int(m.group(2))
        if num not in fmap:
            return m.group(0)
        return f"[{fmap[num]}] #{num}"

    out = []
    for p in points:
        text = str(p or "").strip()
        if not text:
            continue
        text = re.sub(r"(\[\d{2}:\d{2}\]\s*)?#(\d+)", repl, text)
        out.append(text)
    return _dedupe_preserve(out)


def apply_visual_policy(visual):
    """Apply deterministic v2 escalation rules on a VLM visual report."""
    if not isinstance(visual, dict):
        return visual
    level = visual.get("level") if visual.get("level") in ("pass", "review", "block") else "review"
    cats = [c for c in (visual.get("categories") or []) if c in CATEGORY_LABELS]
    pts = [p for p in _dedupe_preserve(visual.get("points") or []) if not re.fullmatch(r"(?:无|无风险|暂无风险|正常)[。.]?", p)]
    if pts:
        positive_text = "\n".join(VISUAL_NEGATED_RE.sub("", str(p)) for p in pts)
        if VISUAL_BLOCK_RE.search(positive_text):
            level = "block"
            if re.search(r"吸毒|大麻|毒品|嗑药|吞药|白色粉末", positive_text) and "drugs" not in cats:
                cats.append("drugs")
            if re.search(r"血腥|血迹|枪击|枪指人|枪口指|拔枪|持枪|射杀|自残|自杀|割腕|上吊|尸体", positive_text) and "violence" not in cats:
                cats.append("violence")
            if re.search(r"全裸|露点|透视露点|脱衣舞|钢管舞|BDSM|捆绑", positive_text, re.I) and "sexual" not in cats:
                cats.append("sexual")
            if re.search(
                r"政治人物|国家领导人|独裁者|希特勒|纳粹|万字符|法西斯|集中营|大屠杀|铁丝网囚犯"
                r"|敏感旗帜|敏感标志|政治标语|政治游行|抗议游行|示威游行|街头骚乱|骚乱|暴乱|防暴警察|警民冲突|催泪瓦斯|燃烧瓶|防毒面具"
                r"|核爆|核爆炸|蘑菇云|坦克|导弹|轰炸|战争画面|战火|历史灾难|911|恐怖袭击|世贸大厦|历史新闻|新闻蒙太奇",
                positive_text,
            ) and "sensitive" not in cats:
                cats.append("sensitive")
        elif level == "pass":
            # Guard against small VLMs emitting level="pass" while still reporting risk points
            level = "review"
    if level == "pass":
        cats = []
        pts = []
    return {
        **visual,
        "level": level,
        "categories": _dedupe_preserve(cats),
        "points": _dedupe_preserve(pts),
    }


def visual_audit(source_path, span, title, artist, *, backend=None, model=None, frames=None, adaptive=None, text_risky=False):
    """Run VLM visual compliance audit over interleaved contact grids.

    With `adaptive=True` (default), Sheet 1 covers 12 evenly spaced frames across the whole video;
    Sheet 2 (the remaining 12 midpoint frames -> 24 total) runs automatically when Sheet 1 flags
    `review` or `text_risky=True`, and short-circuits immediately on `block` or clean `pass`.
    """
    cfg = compliance_vlm_config()
    backend = backend or cfg["backend"]
    model = model or cfg["model"]
    frames = int(frames or cfg["frames"])
    per_sheet = cfg["frames_per_sheet"]
    tile_size = cfg["tile_size"]
    adaptive = cfg["adaptive"] if adaptive is None else bool(adaptive)

    sheets, full_frame_map = extract_contact_sheets(
        source_path, span, frames=frames, frames_per_sheet=per_sheet, tile_size=tile_size, interleave=True,
    )
    system = (
        "你是 B站（哔哩哔哩）欧美音乐视频的务实合规初审员，依据中国法律法规与《哔哩哔哩社区公约》识别真正会导致 B站退回或封号的高危画面，只输出 JSON。"
        "你必须严格区分【真正触发封号/退回的硬红线】与【欧美主流演唱会/流行MV的正常舞台艺术表达】：\n"
        "一、必须拦截的硬红线（block）：\n"
        "1) 涉政与历史灾难红线（最高危，会导致封号）：真实或黑白新闻剪辑中的政治人物/独裁者、纳粹/极端标志/敏感旗帜、集中营/大屠杀/铁丝网、战争坦克/轰炸/核爆蘑菇云、911/恐怖袭击、街头骚乱/抗议游行/防暴警察冲突/防毒面具人群/燃烧瓶、战争或灾难伤亡尸体（哪怕仅闪切 1 帧也必须立即 block）；\n"
        "2) 暴力与自残：真枪口指人/血腥枪击/血迹尸体/自残自杀；\n"
        "3) 涉毒：吸毒/抽大麻/嗑药/白色粉末特写；\n"
        "4) 真色情大尺度：全裸/露点/明显透视露点、脱衣舞俱乐部/钢管舞、纯内衣泳装T台走秀（如维密秀）、明确性行为或 BDSM 捆绑鞭打。\n"
        "二、绝对不要误判的正常主流演出（必须判 pass）：\n"
        "欧美流行演唱会或主流 MV 中常见的舞台紧身连体衣（bodysuit）、束身马甲、黑丝、露腰/露背演出服、赤膊男伴舞、多人贴身热舞编舞、舞台床铺/沙发剧情道具、正常情侣拥抱亲吻、普通吸烟/举杯——这些在 B站音乐区均属正常过审内容，禁止因为舞台演出服性感或伴舞清凉就判 block 或 review！"
    )

    overall_level = "pass"
    all_cats = []
    all_pts = []
    summaries = []
    data_inspection_failed = False
    sheets_checked = 0

    for sheet_idx, (sheet_bytes, sub_map) in enumerate(sheets, 1):
        sheets_checked = sheet_idx
        frame_legend = "，".join(f"#{k}={v}" for k, v in sorted(sub_map.items()))
        prompt = (
            f"歌曲：{artist} - {title}（第 {sheet_idx}/{len(sheets)} 组抽帧）\n"
            f"上图是从该视频均匀抽取的 {len(sub_map)} 个时间点画面（帧号与时间对应：{frame_legend}）。请逐帧审视画面是否存在 B站审核退回或封号风险，返回严格 JSON：\n"
            "{\n"
            '  "level": "pass" | "review" | "block",\n'
            '  "categories": [],\n'
            '  "points": ["具体画面风险点（标明帧号如 #3 出现...；无风险必须返回空数组 []）"],\n'
            '  "summary": "一句话中文结论"\n'
            "}\n"
            "注意：安全时 categories 和 points 都必须是空数组 []；categories 仅可从 sexual、violence、drugs、sensitive 中选。\n"
            "分级标准：\n"
            "- block（高危拦截，仅限真正会封号/退回的硬红线）：涉政人物/独裁者/纳粹极端标志/敏感旗帜/政治标语；真实或黑白历史档案/新闻蒙太奇中的集中营、大屠杀、战争坦克、核爆蘑菇云、911/恐袭、战火废墟尸体；街头骚乱/抗议示威/防暴警察冲突/催泪瓦斯/燃烧瓶/成群防毒面具；全裸/露点/明显透视露点、脱衣舞俱乐部/钢管舞、纯内衣T台走秀、明确性行为或BDSM捆绑；真枪射杀/枪指人/血腥暴力/自残自杀；任何吸毒/抽大麻/嗑药特写。\n"
            "- review（中风险，仅限明显越界的边界镜头）：大尺度模拟性交动作、大篇幅私房内衣特写卖肉、或难以辨认的疑似真实历史灾难/战争纪录片闪切。\n"
            "- pass（安全，正常演出必须放行）：常规欧美演唱会与流行 MV 舞台表演（包括连体演出服、黑丝、赤膊男伴舞、热舞走位、舞台床/沙发道具、情侣互动等），只要无上述硬红线一律判 pass 且 points 返回 []。"
        )
        if backend == "ollama":
            print(f"合规看图(本地 {model}) {title[:20]} [{sheet_idx}/{len(sheets)}]", flush=True)
            res = _ollama_vision_json(
                system, prompt, sheet_bytes,
                model=model, host=cfg["ollama_host"], models_dir=cfg["ollama_models_dir"],
            )
        else:
            from workflow.llm import vision_json
            cloud_model = model if (model and not ":" in model) else None
            try:
                res = vision_json(
                    system, prompt, [(f"MV contact sheet {sheet_idx}/{len(sheets)}", sheet_bytes)],
                    label=f"合规看图 {title[:20]} [{sheet_idx}/{len(sheets)}]",
                    model=cloud_model,
                )
            except RuntimeError as exc:
                if "DataInspectionFailed" in str(exc):
                    data_inspection_failed = True
                    overall_level = "block"
                    all_cats.extend(["sexual", "sensitive"])
                    all_pts.append(f"第{sheet_idx}组抽帧触发云端内容安全拦截（DataInspectionFailed），高度疑似大尺度或违禁画面")
                    summaries.append("画面触发云端内容安全拦截，直接拦截不投")
                    break
                raise

        if isinstance(res, list) and res and isinstance(res[0], dict):
            res = res[0]
        if not isinstance(res, dict):
            res = {"level": "review", "categories": [], "points": [], "summary": str(res)[:120]}
        part = apply_visual_policy({
            "level": res.get("level") if res.get("level") in ("pass", "review", "block") else "review",
            "categories": [c for c in (res.get("categories") or []) if c in CATEGORY_LABELS],
            "points": _annotate_frame_timestamps(res.get("points") or [], sub_map),
            "summary": str(res.get("summary") or "").strip(),
        })
        overall_level = max_level(overall_level, part["level"])
        all_cats.extend(part["categories"])
        all_pts.extend(part["points"])
        if part["level"] != "pass" and part["summary"]:
            summaries.append(part["summary"])
        elif not summaries and part["summary"]:
            summaries.append(part["summary"])
        if overall_level == "block":
            break
        if adaptive and sheet_idx == 1 and overall_level == "pass" and not text_risky:
            break

    return {
        "level": overall_level,
        "categories": _dedupe_preserve(all_cats),
        "points": _dedupe_preserve(all_pts),
        "summary": "；".join(_dedupe_preserve(summaries)[:2]),
        "frame_map": full_frame_map,
        "backend": backend,
        "model": model if backend == "ollama" else os.environ.get("VISION_MODEL", "qwen3.8-max"),
        "frames": frames,
        "frames_checked": sheets_checked * per_sheet,
        **({"data_inspection_failed": True} if data_inspection_failed else {}),
    }


def _format_timestamped_lyrics(ass_text, fallback_lyrics=""):
    cues = _parse_ass_cues(ass_text)
    if cues:
        return "\n".join(f"[{_fmt_ts(sec)}] {clean}" for sec, clean in cues)
    return fallback_lyrics or ""


def llm_text_audit(title, artist, lyrics, *, desc="", tags=None, ass_text=""):
    """Contextual LLM compliance audit to separate true violations from benign metaphors."""
    from workflow.llm import chat_json

    system = (
        "你是 B站（哔哩哔哩）音乐区内容合规审校员。请根据《哔哩哔哩社区公约》判断外文歌曲的歌名、歌词及投稿文案是否存在 B站封禁或退回风险，只输出 JSON。"
        "注意区分：真正的低俗色情/BDSM/暴力杀戮/宣扬毒品/高频极端粗口 vs 正常流行歌中的比喻或轻微感叹词（如 shooting star、heartbreak、回忆朋友误入歧途等）。"
    )
    excerpt = _format_timestamped_lyrics(ass_text, lyrics)[:4200]
    desc_excerpt = (desc or "")[:1800]
    tag_line = ", ".join(tags or [])
    user = (
        f"歌手：{artist}\n歌名：{title}\n"
        + (f"标签：{tag_line}\n" if tag_line else "")
        + (f"简介节选：\n{desc_excerpt}\n" if desc_excerpt else "")
        + (f"带时间轴歌词节选：\n{excerpt}\n" if excerpt else "（暂无歌词）\n")
        + "\n返回严格 JSON：\n"
        "{\n"
        '  "level": "pass" | "review" | "block",\n'
        '  "categories": ["sexual"|"violence"|"drugs"|"profanity"|"sensitive"],\n'
        '  "points": ["具体风险点（凡涉及歌词片段必须标明 [MM:SS] 时间和原文，不超过4条，简洁直白，不要出现人工确认字样）；安全则返回空数组"],\n'
        '  "summary": "一句话中文结论",\n'
        '  "sanitize_hint": "若为 review，说明简介/译文需规避哪些词；否则空字符串"\n'
        "}\n"
        "分级标准：\n"
        "- block（高危拦截）：歌名含强敏感词（如 S&M/Kill You/Fuck/Puke/Russian Roulette）；涉及枪支/枪击/射杀叙事（如 Man Down 类）；歌词或简介出现任何毒品/大麻/可卡因/吸毒/嗑药相关表述；或以 BDSM/杀戮暴力/自杀自残/极度低俗露骨色情描写为核心主题。\n"
        "- review（中风险）：仅限简介中含明显粗口/敏感词，或歌词大段露骨色情描写（明确生殖器/性交动作描写）。\n"
        "- pass（安全，正常流行歌必须放行）：普通抒情、恋爱、亲密关系隐喻（如 positions / make love / switching positions 等常规流行情歌表达）以及少量口语感叹词（fuck/fucking/bitch/shit），一律判 pass。"
    )
    res = chat_json(system, user, temperature=0.1, label=f"合规审词 {title[:20]}")
    level = res.get("level") if res.get("level") in ("pass", "review", "block") else "review"
    cats = [c for c in (res.get("categories") or []) if c in CATEGORY_LABELS]
    pts = _annotate_quote_timestamps(res.get("points") or [], ass_text)
    return {
        "level": level,
        "categories": cats,
        "points": pts,
        "summary": str(res.get("summary") or "").strip(),
        "sanitize_hint": str(res.get("sanitize_hint") or "").strip(),
    }


def _song_source_and_span(concert, item):
    d = concert.song_dir(item)
    info = read_json(d / "song.json", {})
    source = info.get("source_file") or read_json(concert.info, {}).get("source_file")
    span = info.get("slice") or info.get("preview")
    if not span:
        segs = read_json(concert.segments, {}).get("items", [])
        seg = next((s for s in segs if s.get("name") == item["name"]), None)
        if seg and seg.get("start") is not None and seg.get("end") is not None:
            span = [seg["start"], seg["end"]]
    return source, span


def _input_fingerprint(source, span, title, lyrics_text):
    src_meta = None
    if source and Path(source).is_file():
        st = Path(source).stat()
        src_meta = {"path": str(Path(source).resolve()), "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    payload = {
        "policy": POLICY_VERSION,
        "source": src_meta,
        "span": span,
        "title": title,
        "lyrics_sha": hashlib.sha256((lyrics_text or "").encode("utf-8")).hexdigest()[:16],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def check_pre(concert, item, *, use_vlm=True, use_llm=True, force=False, vlm_backend=None, vlm_frames=None):
    """Run pre-subtitles compliance check and persist `reports/compliance_pre.json`."""
    d = concert.song_dir(item)
    report_path = d / PRE_REPORT
    source, span = _song_source_and_span(concert, item)
    title = item.get("title") or item["name"]
    artist = item.get("artist") or read_json(concert.info, {}).get("artist") or ""
    if is_blocked_artist(artist, title, concert.slug):
        report = {
            "policy_version": POLICY_VERSION,
            "stage": "pre",
            "fingerprint": "blocked-artist",
            "checked_at": now_iso(),
            "concert": concert.slug,
            "song": item["name"],
            "title": title,
            "artist": artist,
            "level": "block",
            "visual_level": "block",
            "text_level": "block",
            "categories": ["sensitive"],
            "points": [f"艺人已列入永久禁投黑名单（{artist or title}），禁止制作与投稿"],
            "summary": f"艺人已列入永久禁投黑名单（{artist or title}）",
            "sanitize_hint": "",
            "rules": {"level": "block", "categories": ["sensitive"], "points": ["禁投艺人黑名单"], "hits": {}},
            "visual": None,
            "llm": None,
        }
        report_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(report_path, report)
        return report

    ass_path = next((d / "subs" / fn for fn in ("lyrics_poetic.ass", "lyrics_literal.ass", "lyrics.ass")
                     if (d / "subs" / fn).is_file()), None)
    sub_text = ass_path.read_text(errors="ignore") if ass_path else ""
    softened_meta = read_json(d / "reports/compliance_soften.json", {})
    use_softened_subs = bool(softened_meta.get("status") == "softened" and sub_text.strip())
    lyrics_text = sub_text if use_softened_subs else (
        (d / "lyrics.txt").read_text(errors="ignore") if (d / "lyrics.txt").is_file() else ""
    )
    fp = _input_fingerprint(source, span, title, lyrics_text)

    existing = read_json(report_path, {})
    if (not force and existing.get("policy_version") == POLICY_VERSION
            and existing.get("fingerprint") == fp
            and (not use_vlm or existing.get("visual") is not None)
            and (not use_llm or existing.get("llm") is not None)):
        return existing

    rules = scan_text_rules({"title": title, "lyrics": lyrics_text, "subtitles": sub_text})
    visual = None
    if use_vlm and source and Path(source).is_file():
        visual = visual_audit(
            source, span, title, artist,
            backend=vlm_backend, frames=vlm_frames, text_risky=(rules["level"] != "pass"),
        )
    llm = None
    if use_llm:
        llm = llm_text_audit(title, artist, lyrics_text, ass_text=sub_text)

    # Combine levels: visual block/review is authoritative; hard rule blocks
    # (hard title hits, explicit drugs, firearm narratives) cannot be downgraded by LLM.
    text_level = rules["level"]
    if llm is not None:
        if rules["level"] == "block":
            text_level = max_level("block", llm["level"])
        else:
            text_level = llm["level"]

    visual_level = visual["level"] if visual else "unchecked"
    final_level = max_level(text_level, visual_level)

    categories = _dedupe_preserve([
        *(visual["categories"] if visual else []),
        *(llm["categories"] if llm else rules["categories"]),
    ])
    points = []
    if visual and visual.get("points"):
        points.extend(f"画面：{p}" for p in visual["points"])
    if rules.get("points"):
        points.extend(rules["points"])
    if llm and llm.get("points"):
        points.extend(f"AI研判：{p}" for p in _annotate_quote_timestamps(llm["points"], sub_text))
    points = _dedupe_preserve(points)

    summary_parts = _dedupe_preserve([
        visual.get("summary") if visual and visual.get("level") != "pass" else "",
        llm.get("summary") if llm and llm.get("level") != "pass" else "",
    ])
    if not summary_parts:
        summary_parts = _dedupe_preserve([
            (visual or {}).get("summary", ""),
            (llm or {}).get("summary", ""),
            "合规风险初筛通过" if final_level == "pass" else "存在合规风险待复核",
        ])

    report = {
        "policy_version": POLICY_VERSION,
        "stage": "pre",
        "fingerprint": fp,
        "checked_at": now_iso(),
        "concert": concert.slug,
        "song": item["name"],
        "title": title,
        "artist": artist,
        "level": final_level,
        "visual_level": visual_level,
        "text_level": text_level,
        "categories": categories,
        "points": points,
        "summary": "；".join(summary_parts[:2]),
        "sanitize_hint": (llm or {}).get("sanitize_hint", ""),
        "rules": rules,
        "visual": visual,
        "llm": llm,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(report_path, report)
    return report


# Sentence-level deletion for AI-generated Bilibili descriptions (`简介`) ONLY.
# Whenever our own generated description contains a Bilibili red-line term (e.g. drug/self-harm
# commentary explaining song metaphors), delete the offending sentence cleanly without padding length.
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?])\s*|\n+")


# Extended strict filter for posting descriptions, tags, and pinned comments (`简介`/`标签`/`UP主评论`):
# removes explicit/drug/violence/profanity terms AND meta-commentary discussing explicit lyrics.
POSTING_STRICT_RE = re.compile(
    r"\b(?:amphetamine|xanax|xan'?s?|perc\w*|blunt|relapse|pepequinha|fode\w*|f\*+\w*|b\*+\w*|p\*+\w*)\b"
    r"|安非他命|摇头丸|迷幻药|致幻|大麻烟|纵欲|肉体|性器官|生殖器|性行为|性描写|露骨|低俗|交欢|碧奇|毒药|毒瘾|毒|吸毒|嗑药|自残|割腕|拔枪|开枪|枪击|枪支|粗口|脏话|色情|情色|淫秽|性暗示",
    re.I,
)


def sanitize_intro_text(text):
    """Delete any sentence containing Bilibili-sensitive red-line, review-risk, or strict-posting terms from `简介` cleanly."""
    s = str(text or "")
    if not s:
        return s
    all_rules = list(HARD_RULES.values()) + list(SOFT_RULES.values()) + [POSTING_STRICT_RE]
    out_paras = []
    for para in re.split(r"\n{2,}", s):
        kept_lines = []
        for line in para.splitlines():
            # Split into sentences keeping terminal punctuation attached
            sents = [seg for seg in re.split(r"(?<=[。！？!?])", line) if seg]
            clean_sents = [
                seg for seg in sents
                if not any(rx.search(seg) for rx in all_rules)
            ]
            joined = "".join(clean_sents).strip()
            if joined:
                kept_lines.append(joined)
        para_clean = "\n".join(kept_lines).strip()
        if para_clean:
            out_paras.append(para_clean)
    return "\n\n".join(out_paras)


def sanitize_tags_list(tags):
    """Remove any tag containing sensitive red-line, soft-risk, or strict-posting terms."""
    all_rules = list(HARD_RULES.values()) + list(SOFT_RULES.values()) + [POSTING_STRICT_RE]
    return [t for t in (tags or []) if str(t).strip() and not any(rx.search(str(t)) for rx in all_rules)]


def sanitize_song_intro_if_needed(directory, page=None, *, persist=True):
    """If a song's AI-generated `简介` / `标签` / `UP主评论` hits compliance rules, cleanly filter them in-place."""
    d = Path(directory)
    if page is None:
        page = read_json(d / "post/bili_upload.json", {}) or {}
    desc_key = "简介" if "简介" in page else ("desc" if "desc" in page else "简介")
    raw_desc = str(page.get(desc_key) or "")
    all_rules = list(HARD_RULES.values()) + list(SOFT_RULES.values()) + [POSTING_STRICT_RE]
    changed = False

    cleaned = raw_desc
    if raw_desc and any(rx.search(raw_desc) for rx in all_rules):
        cleaned = sanitize_intro_text(raw_desc)
        if cleaned != raw_desc:
            page[desc_key] = cleaned
            page["合规删句"] = True
            if "简介字符数" in page:
                page["简介字符数"] = len(cleaned)
            changed = True

    tag_key = "标签" if "标签" in page else ("tag" if "tag" in page else None)
    if tag_key and isinstance(page.get(tag_key), list):
        clean_tags = sanitize_tags_list(page[tag_key])
        if clean_tags != page[tag_key]:
            page[tag_key] = clean_tags
            changed = True

    if isinstance(page.get("UP主评论"), str) and any(rx.search(page["UP主评论"]) for rx in all_rules):
        page["UP主评论"] = sanitize_intro_text(page["UP主评论"])
        changed = True

    if not changed:
        return raw_desc, False

    if persist:
        bu_p = d / "post/bili_upload.json"
        if bu_p.is_file():
            bu = read_json(bu_p, {}) or {}
            bu["简介"] = cleaned
            bu["合规删句"] = True
            if "简介字符数" in bu:
                bu["简介字符数"] = len(cleaned)
            if isinstance(bu.get("标签"), list):
                bu["标签"] = sanitize_tags_list(bu["标签"])
            if isinstance(bu.get("UP主评论"), str) and any(rx.search(bu["UP主评论"]) for rx in all_rules):
                bu["UP主评论"] = sanitize_intro_text(bu["UP主评论"])
            write_json(bu_p, bu)
        draft_p = d / "post_draft.json"
        if draft_p.is_file():
            dr = read_json(draft_p, {}) or {}
            changed_dr = False
            for k in ("intro_song", "intro_performance", "intro_lyrics", "description", "desc", "intro", "pinned_comment"):
                if isinstance(dr.get(k), str) and any(rx.search(dr[k]) for rx in all_rules):
                    dr[k] = sanitize_intro_text(dr[k])
                    changed_dr = True
            if isinstance(dr.get("tags"), list):
                ct = sanitize_tags_list(dr["tags"])
                if ct != dr["tags"]:
                    dr["tags"] = ct
                    changed_dr = True
            if changed_dr:
                write_json(draft_p, dr)
    return cleaned, True


def check_post(directory, page=None, *, use_llm=False, persist=True):
    """Run pre-upload compliance check over final title, tags, description, and subtitles."""
    d = Path(directory)
    if page is None:
        page = read_json(d / "post/bili_upload.json", {})
    title = page.get("标题") or page.get("title") or ""
    tags = page.get("标签") or page.get("tag") or []
    desc, _desc_sanitized = sanitize_song_intro_if_needed(d, page, persist=persist)
    song_meta = read_json(d / "song.json", {})
    if is_blocked_artist(song_meta.get("artist"), title, tags, desc):
        report = {
            "policy_version": POLICY_VERSION,
            "stage": "post",
            "checked_at": now_iso(),
            "level": "block",
            "categories": ["sensitive"],
            "points": ["艺人已列入永久禁投黑名单（Linkin Park / 林肯公园），禁止投稿"],
            "summary": "艺人已列入永久禁投黑名单，禁止投稿",
            "sanitize_hint": "",
            "rules": {"level": "block", "categories": ["sensitive"], "points": ["禁投艺人黑名单"], "hits": {}},
            "llm": None,
        }
        if persist:
            out = d / POST_REPORT
            out.parent.mkdir(parents=True, exist_ok=True)
            write_json(out, report)
        return report
    ass_path = next((d / "subs" / fn for fn in ("lyrics_poetic.ass", "lyrics_literal.ass", "lyrics.ass")
                     if (d / "subs" / fn).is_file()), None)
    sub_text = ass_path.read_text(errors="ignore") if ass_path else ""
    rules = scan_text_rules({
        "title": title,
        "tags": " ".join(tags) if isinstance(tags, list) else str(tags),
        "desc": desc,
        "subtitles": sub_text,
    })

    llm = None
    if use_llm and rules["level"] != "pass":
        song_meta = read_json(d / "song.json", {})
        llm = llm_text_audit(title, song_meta.get("artist") or "", sub_text, desc=desc,
                             tags=tags if isinstance(tags, list) else [], ass_text=sub_text)

    final_level = rules["level"]
    if (
        final_level == "review"
        and rules.get("categories") == ["profanity"]
        and not (rules.get("hits", {}).get("profanity", {}).get("title_tag_hard")
                 or rules.get("hits", {}).get("profanity", {}).get("desc_hard")
                 or rules.get("hits", {}).get("profanity", {}).get("title_tag_soft")
                 or rules.get("hits", {}).get("profanity", {}).get("desc_soft"))
    ):
        pre_cached = read_json(d / PRE_REPORT, {})
        if pre_cached.get("text_level") == "pass":
            final_level = "pass"
    if llm is not None:
        if rules["level"] == "block":
            final_level = max_level("block", llm["level"])
        else:
            final_level = llm["level"]

    points = []
    if rules.get("points"):
        points.extend(rules["points"])
    if llm and llm.get("points"):
        points.extend(f"AI研判：{p}" for p in _annotate_quote_timestamps(llm["points"], sub_text))
    points = _dedupe_preserve(points)
    categories = _dedupe_preserve((llm or {}).get("categories") or rules["categories"])

    report = {
        "policy_version": POLICY_VERSION,
        "stage": "post",
        "checked_at": now_iso(),
        "level": final_level,
        "categories": categories,
        "points": points,
        "summary": (llm or {}).get("summary") or (points[0] if points else "投稿标题、标签、简介与字幕未命中红线词"),
        "sanitize_hint": (llm or {}).get("sanitize_hint", ""),
        "rules": rules,
        "llm": llm,
    }
    if persist:
        out = d / POST_REPORT
        out.parent.mkdir(parents=True, exist_ok=True)
        write_json(out, report)
    return report


def regrade_cached(concert, item):
    """Re-apply current policy rules, visual escalation, and exact `[MM:SS]` timestamps
    to existing `compliance_pre.json` and `compliance_post.json` without re-calling VLM/LLM.
    """
    d = concert.song_dir(item)
    source, span = _song_source_and_span(concert, item)
    title = item.get("title") or item["name"]
    artist = item.get("artist") or read_json(concert.info, {}).get("artist") or ""
    if is_blocked_artist(artist, title, concert.slug):
        report = {
            "policy_version": POLICY_VERSION,
            "stage": "pre",
            "fingerprint": "blocked-artist",
            "checked_at": now_iso(),
            "concert": concert.slug,
            "song": item["name"],
            "title": title,
            "artist": artist,
            "level": "block",
            "visual_level": "block",
            "text_level": "block",
            "categories": ["sensitive"],
            "points": [f"艺人已列入永久禁投黑名单（{artist or title}），禁止制作与投稿"],
            "summary": f"艺人已列入永久禁投黑名单（{artist or title}）",
            "sanitize_hint": "",
            "rules": {"level": "block", "categories": ["sensitive"], "points": ["禁投艺人黑名单"], "hits": {}},
            "visual": None,
            "llm": None,
        }
        report_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(report_path, report)
        return report

    ass_path = next((d / "subs" / fn for fn in ("lyrics_poetic.ass", "lyrics_literal.ass", "lyrics.ass")
                     if (d / "subs" / fn).is_file()), None)
    sub_text = ass_path.read_text(errors="ignore") if ass_path else ""
    softened_meta = read_json(d / "reports/compliance_soften.json", {})
    lyrics_text = sub_text if (softened_meta.get("status") == "softened" and sub_text.strip()) else (
        (d / "lyrics.txt").read_text(errors="ignore") if (d / "lyrics.txt").is_file() else ""
    )

    def _strip_manual_hint(text):
        return re.sub(r"[，,；;。]?\s*(?:建议|但?需)?人工(?:复核|确认|审核)[。.]?", "", str(text or "")).strip()

    pre_path = d / PRE_REPORT
    pre = read_json(pre_path, {})
    if pre:
        rules = scan_text_rules({"title": title, "lyrics": lyrics_text, "subtitles": sub_text})
        visual = pre.get("visual")
        if isinstance(visual, dict):
            fmap = visual.get("frame_map") or (compute_frame_map(source, span, frames=12) if source else {})
            raw_pts = [_strip_manual_hint(p) for p in (visual.get("points") or [])]
            visual = apply_visual_policy({
                **visual,
                "frame_map": fmap,
                "points": _annotate_frame_timestamps(raw_pts, fmap),
            })
        llm = pre.get("llm")
        if isinstance(llm, dict):
            raw_lpts = [_strip_manual_hint(p) for p in (llm.get("points") or [])]
            llm = {
                **llm,
                "points": _annotate_quote_timestamps(raw_lpts, sub_text),
            }
        text_level = rules["level"]
        if llm is not None:
            text_level = max_level("block", llm["level"]) if rules["level"] == "block" else llm["level"]
        visual_level = visual["level"] if visual else "unchecked"
        final_level = max_level(text_level, visual_level)
        categories = _dedupe_preserve([
            *(visual["categories"] if visual else []),
            *(llm["categories"] if llm else rules["categories"]),
            *(rules["categories"] if rules["level"] == "block" else []),
        ])
        points = []
        if visual and visual.get("points"):
            points.extend(f"画面：{p}" for p in visual["points"])
        if rules.get("points"):
            points.extend(rules["points"])
        if llm and llm.get("points"):
            points.extend(f"AI研判：{p}" for p in llm["points"])
        points = _dedupe_preserve(points)
        summary_parts = _dedupe_preserve([
            _strip_manual_hint(visual.get("summary")) if visual and visual.get("level") != "pass" else "",
            _strip_manual_hint(llm.get("summary")) if llm and llm.get("level") != "pass" else "",
            rules["points"][0] if rules["level"] == "block" and rules.get("points") else "",
        ])
        if not summary_parts:
            summary_parts = _dedupe_preserve([
                _strip_manual_hint((visual or {}).get("summary", "")),
                _strip_manual_hint((llm or {}).get("summary", "")),
                "合规风险初筛通过" if final_level == "pass" else "存在合规风险待处理",
            ])
        pre.update({
            "policy_version": POLICY_VERSION,
            "level": final_level,
            "visual_level": visual_level,
            "text_level": text_level,
            "categories": categories,
            "points": points,
            "summary": "；".join(summary_parts[:2]),
            "rules": rules,
            "visual": visual,
            "llm": llm,
            "checked_at": now_iso(),
        })
        write_json(pre_path, pre)

    if (d / "post/bili_upload.json").is_file():
        check_post(d, use_llm=False, persist=True)
    return effective_compliance(d)


def effective_compliance(directory):
    """Single source of truth for pipeline gates, upload checks, and review UI."""
    d = Path(directory)
    pre = read_json(d / PRE_REPORT, {})
    post = read_json(d / POST_REPORT, {})
    if not pre and not post:
        return {
            "level": "unchecked",
            "effective_level": "unchecked",
            "categories": [],
            "category_labels": [],
            "points": [],
            "summary": "",
            "visual_level": "unchecked",
            "text_level": "unchecked",
            "checked_at": None,
        }

    pre_lv = pre.get("level") or "unchecked"
    post_lv = post.get("level") or "unchecked"
    raw_level = max_level(pre_lv, post_lv)

    categories = _dedupe_preserve([*(pre.get("categories") or []), *(post.get("categories") or [])])
    points = _dedupe_preserve([*(pre.get("points") or []), *(post.get("points") or [])])
    summary = pre.get("summary") or post.get("summary") or ""
    if pre.get("summary") and post.get("summary") and post.get("level") in ("review", "block") and post.get("summary") not in summary:
        summary = f"{summary}；{post['summary']}"

    soften = read_json(d / "reports/compliance_soften.json", {}) or {}
    is_softened = bool(soften.get("status") == "softened" and int(soften.get("softened_lines") or 0) > 0)

    return {
        "level": raw_level,
        "effective_level": raw_level,
        "categories": categories,
        "category_labels": [CATEGORY_LABELS[c] for c in categories if c in CATEGORY_LABELS],
        "points": points[:8],
        "summary": summary,
        "sanitize_hint": pre.get("sanitize_hint") or post.get("sanitize_hint") or "",
        "visual_level": pre.get("visual_level") or "unchecked",
        "text_level": max_level(pre.get("text_level") or "unchecked", post_lv),
        "softened": is_softened,
        "softened_lines": int(soften.get("softened_lines") or 0) if is_softened else 0,
        "posting_sanitized": bool(soften.get("posting_sanitized")),
        "checked_at": post.get("checked_at") or pre.get("checked_at"),
    }


def upload_compliance_errors(directory, page=None):
    """Return blocking error strings for `post_bili/upload.py:check()`."""
    d = Path(directory)
    song_meta = read_json(d / "song.json", {})
    pre_raw = read_json(d / PRE_REPORT, {})
    if is_blocked_artist(
        song_meta.get("artist"),
        pre_raw.get("artist"),
        (page or {}).get("title") or (page or {}).get("标题") or "",
        (page or {}).get("tag") or (page or {}).get("标签") or [],
        (page or {}).get("desc") or (page or {}).get("简介") or "",
    ):
        return ["AI 合规高危拦截（🔴 BLOCK）：艺人已列入永久禁投黑名单（Linkin Park / 林肯公园），禁止投稿"]

    eff = effective_compliance(d)
    if eff["effective_level"] == "block":
        reason = "；".join(eff["points"][:2]) or eff["summary"] or "命中高危红线"
        return [f"AI 合规高危拦截（🔴 BLOCK）：{reason}"]
    if eff["effective_level"] == "review":
        reason = "；".join(eff["points"][:2]) or eff["summary"] or "存在风险词或擦边画面"
        return [f"AI 合规中风险拦截（🟡 REVIEW）：{reason}"]

    # Fail-closed visual audit gate: never allow a video upload whose visual_level is unchecked or stale.
    has_video = bool(page and (page.get("video") or page.get("视频文件")))
    if (pre_raw or has_video) and eff.get("visual_level") != "pass":
        return [
            f"AI 合规拦截（未完成画面视觉审核 visual_level={eff.get('visual_level', 'unchecked')}）："
            "必须先运行含视觉抽帧的 check_pre 并通过后方可投稿"
        ]
    if pre_raw and pre_raw.get("policy_version") != POLICY_VERSION and has_video:
        return [
            f"AI 合规拦截（旧版合规策略 {pre_raw.get('policy_version')} < {POLICY_VERSION}）："
            "请先用新版涉政/战争/违禁视觉策略重新执行 check_pre"
        ]

    # Even if never pre-audited, enforce deterministic red-line scan on final title/tags/desc.
    if page is not None:
        quick = scan_text_rules({
            "title": page.get("title") or page.get("标题") or "",
            "tags": " ".join(page.get("tag") or page.get("标签") or []),
            "desc": page.get("desc") or page.get("简介") or "",
        })
        if quick["level"] == "block":
            return [f"AI 合规高危拦截（🔴 BLOCK）：{'；'.join(quick['points'][:2])}"]
    return []


def audit_targets(targets, *, mode="both", use_vlm=True, use_llm=True, only_risky_vlm=False,
                  force=False, vlm_backend=None, vlm_frames=None):
    """Audit a list of `(concert_slug, song_name)` pairs and print a summary."""
    concerts = {}
    counts = {"pass": 0, "review": 0, "block": 0, "error": 0}
    rows = []
    cfg = compliance_vlm_config()
    eff_backend = vlm_backend or cfg["backend"]
    used_ollama = False
    try:
        for idx, (slug, name) in enumerate(targets, 1):
            c = concerts.setdefault(slug, Concert(slug))
            it = c.item(name)
            d = c.song_dir(it)
            try:
                if mode in ("pre", "both"):
                    do_vlm = use_vlm
                    if only_risky_vlm and use_vlm:
                        lyrics_text = (d / "lyrics.txt").read_text(errors="ignore") if (d / "lyrics.txt").is_file() else ""
                        up = read_json(d / "post/bili_upload.json", {})
                        quick = scan_text_rules({
                            "title": up.get("标题") or it.get("title") or name,
                            "tags": " ".join(up.get("标签") or []),
                            "desc": up.get("简介") or "",
                            "lyrics": lyrics_text,
                        })
                        do_vlm = quick["level"] != "pass"
                    if do_vlm and eff_backend == "ollama":
                        used_ollama = True
                    check_pre(c, it, use_vlm=do_vlm, use_llm=use_llm, force=force,
                              vlm_backend=vlm_backend, vlm_frames=vlm_frames)
                if mode in ("post", "both") and (d / "post/bili_upload.json").is_file():
                    check_post(d, use_llm=use_llm, persist=True)
                eff = effective_compliance(d)
                lv = eff["effective_level"]
                counts[lv] = counts.get(lv, 0) + 1
                rows.append({"slug": slug, "song": name, "title": it.get("title") or name,
                             "artist": it.get("artist") or "", **eff})
                icon = {"pass": "🟢", "review": "🟡", "block": "🔴"}.get(lv, "⚪")
                pt = eff["points"][0] if eff["points"] else eff["summary"]
                print(f"[{idx:3d}/{len(targets)}] {icon} {lv:<6} {slug}/{name} ({it.get('artist','')} - {it.get('title','')}) {pt[:70]}", flush=True)
            except Exception as exc:
                counts["error"] += 1
                print(f"[{idx:3d}/{len(targets)}] ❌ ERROR  {slug}/{name}: {exc}", flush=True)
    finally:
        if used_ollama:
            unload_ollama_model(cfg["model"], cfg["ollama_host"])
    return {"counts": counts, "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="场次名、--batch 目录或包含歌曲目录名的 .txt 名单文件")
    parser.add_argument("--concert", default="selection_singles", help="当 target 为 .txt 名单时的所属场次")
    parser.add_argument("--songs", help="逗号分隔的歌曲目录名")
    parser.add_argument("--mode", choices=("pre", "post", "both"), default="both")
    parser.add_argument("--no-vlm", action="store_true", help="跳过视觉抽帧审核")
    parser.add_argument("--no-llm", action="store_true", help="跳过 LLM 语境审核（仅跑规则）")
    parser.add_argument("--only-risky-vlm", action="store_true", help="仅对词面命中风险的歌曲跑 VLM 视觉审核")
    parser.add_argument("--vlm-backend", choices=("ollama", "cloud"), help="视觉审核后端（默认读取 delivery_defaults.json）")
    parser.add_argument("--frames", type=int, help="总抽帧数（默认 24，按每张 12 帧分组）")
    parser.add_argument("--force", action="store_true", help="忽略已有缓存强制重审")
    args = parser.parse_args()

    target_path = Path(args.target)
    targets = []
    if target_path.is_file() and target_path.suffix == ".txt":
        names = [l.strip() for l in target_path.read_text().splitlines() if l.strip()]
        targets = [(args.concert, n) for n in names]
    elif target_path.is_dir() and (target_path / "queue.json").is_file():
        q = read_json(target_path / "queue.json", {})
        for proj in q.get("projects", []):
            slug = proj["concert"]
            c = Concert(slug)
            songs = proj.get("songs") or [it["name"] for it in c.song_items()]
            targets.extend((slug, s) for s in songs)
    else:
        c = Concert(args.target)
        songs = args.songs.split(",") if args.songs else [it["name"] for it in c.song_items()]
        targets = [(args.target, s) for s in songs]

    result = audit_targets(
        targets,
        mode=args.mode,
        use_vlm=not args.no_vlm,
        use_llm=not args.no_llm,
        only_risky_vlm=args.only_risky_vlm,
        force=args.force,
        vlm_backend=args.vlm_backend,
        vlm_frames=args.frames,
    )
    print(json.dumps(result["counts"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
