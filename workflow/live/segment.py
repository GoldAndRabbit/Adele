# -*- coding: utf-8 -*-
"""
segment：整场切分 -> segments.json（方案见 docs/design/song_segmentation.md）。

1) 词流：有转播字幕用字幕；没有用 signals.asr_words（人声轨按停顿切成不重叠的小段识别）。
2) 认歌：每 3 个词一个 10 词窗口，和每首歌的歌词比分；按歌单顺序走的状态模型（每首歌 + 歌前的非歌状态）：
   - 窗口归某首歌得软分数 clip((分数 − 70) / 15, −1, 1)
   - 窗口在唱（任何一首 ≥ SING）却归非歌状态，要扣分：非歌状态只在没歌词的地方免费
   - 换状态有固定代价，跳过歌单里的歌另外扣分
   得到每首歌的歌词核心（归这首、分数 ≥ TRIM 的第一个 ~ 最后一个窗口）。有歌名字幕（title_box）时用歌名时段扩大核心。
3) 起止：music_edges.boundaries 按每秒的声音类别定（signals.sound_events，AudioSet 分类模型，不用响度阈值）：
   包住歌词核心的那段连续音乐 + 紧跟的欢呼；歌前紧挨着前奏的讲话 ≤ 60 s 归下一首。
4) 歌与歌之间逐段标类型（音乐 / 讲话 / 欢呼 / 安静），讲话带识别原文；歌单里的 tape 标成过场。
5) 检查：歌词覆盖率低、空档里有歌词、空档里有认不出的长段音乐，都写进 flags。
6) 人工改过的边界（manual=true）保留，新算法的结果记在 auto 里对照；--force 才覆盖。
   边界变了的歌同步 song.json 和 vertical_source.json 的 slice（旧值备份在 cut-revisions/），
   变了哪些写 reports/segment_changes.json，后面只重跑这些歌的字幕。

    .venv/bin/python -m workflow.live.segment <场次> [--dry-run] [--force]
"""

import hashlib
import json
import re
import sys
import unicodedata

import numpy as np

from .paths import Concert, read_json, write_json
from .util import hms

WIN, STEP = 10, 3            # 词窗口：10 个词，步长 3
MIN_LINE = 12                # 参与匹配的歌词行至少这么多字符（太短的行到处都能匹配上）
HIT = 85                     # 强证据（统计置信度、检查空档用）
SOFT_LO, SOFT_SPAN = 70, 15  # 软分数 clip((S − 70) / 15, −1, 1)
SING = 80                    # 窗口里任何一首 ≥ 这个 = 在唱
GAP_PEN = 0.5                # 在唱却归非歌状态，每个窗口扣这么多
SWITCH = 3.0                 # 换状态的代价（防止一首歌被切碎）
SKIP_PEN = 30.0              # 每跳过歌单里一首歌
POOL = 2                     # 软分数取前后这么多个窗口里的最大值
TRIM = 60                    # 歌词核心两头去掉低于这个分的窗口
LINE_HIT = 80                # 一行歌词算「唱到了」的分数
CAPTION_LAG = 2.5            # 转播实时字幕比开口晚的秒数（只对字幕用）
MAX_WIN_SPAN = 6.0           # 词稀疏时一个窗口会跨很长的空白，按这么长算
MIN_PART = 2.0               # 空档里的小段至少这么长才列出来
UNKNOWN_MUSIC = 20.0         # 空档里认不出是哪首的音乐超过这么久：可能漏了歌
LOW_COVER = 0.4              # 歌词覆盖率低于这个标红
GAP_SHARE = 0.25             # 全场非歌（扣掉过场）超过这个比例，整场标「需人工确认」


def norm(s):
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", s)).strip()


# ---------------------------------------------------------------- 文本：字幕词流 + 匹配 + DP

def caption_words(path):
    """滚动字幕每条事件显示最近一两行；和上一条重叠的前缀去掉，只留新出现的词，时间取事件开始。"""
    import pysubs2
    words, prev = [], []
    for e in pysubs2.load(str(path)).events:
        cur = norm(e.plaintext.replace("\n", " ")).split()
        k = next((n for n in range(min(len(prev), len(cur)), 0, -1) if prev[-n:] == cur[:n]), 0)
        words += [(e.start / 1000, w) for w in cur[k:]]
        if cur:
            prev = cur
    return words


def windows(words):
    return [(words[i][0], words[min(i + WIN, len(words)) - 1][0], " ".join(w for _, w in words[i:i + WIN]))
            for i in range(0, max(1, len(words) - WIN + 1), STEP) if words]


def score_lines(wins, songs, lyrics):
    """M[i, j] = 第 i 个窗口和第 j 行歌词的 partial_ratio；owner[j] = 这行属于第几首。"""
    from rapidfuzz import fuzz, process
    lines, owner = [], []
    for k, it in enumerate(songs):
        for l in lyrics[it["name"]]:
            l = norm(l)
            if len(l) >= MIN_LINE:
                lines.append(l)
                owner.append(k)
    M = process.cdist([w for *_, w in wins], lines, scorer=fuzz.partial_ratio, workers=-1, dtype=np.uint8)
    return M, np.array(owner, int)


def song_scores(M, owner, K):
    S = np.zeros((M.shape[0], K), np.float32)
    for k in range(K):
        if (owner == k).any():
            S[:, k] = M[:, owner == k].max(1)
    return S


def emissions(S):
    """每个窗口在每个状态的得分。状态 2k = 第 k 首之前的非歌状态，2k+1 = 第 k 首，2K = 最后一首之后。"""
    N, K = S.shape
    E = np.zeros((N, 2 * K + 1), np.float32)
    # 现场识别好坏交替（一个窗口 90 分、下一个 55 分）：填低谷——前后 POOL 个窗口里两边都有高分，取两边较低的那个；
    # 只填中间、不往外扩（两首歌交界处不会互相渗透）
    pad = np.pad(S, ((POOL, POOL), (0, 0)), mode="edge")
    left = np.stack([pad[POOL - d:POOL - d + N] for d in range(POOL + 1)]).max(0)
    right = np.stack([pad[POOL + d:POOL + d + N] for d in range(POOL + 1)]).max(0)
    P = np.maximum(S, np.minimum(left, right))
    E[:, 1::2] = np.clip((P - SOFT_LO) / SOFT_SPAN, -1, 1)
    singing = np.clip((S.max(1) - SING) / 10, 0, 1) if K else np.zeros(N)
    E[:, 0::2] = -GAP_PEN * singing[:, None]
    return E


def order_dp(S, max_jump=8):
    """按歌单顺序的 Viterbi：只能停留或往后走；换状态扣 SWITCH，每跳过一首歌扣 SKIP_PEN。返回每个窗口的状态。"""
    E = emissions(S)
    N, ns = E.shape
    if N == 0:
        return np.zeros(0, int)
    NEG = -1e18
    # 从 f 走到 s 跳过的歌 = (f, s) 之间的奇数状态个数
    cost = {d: [SWITCH + SKIP_PEN * sum(1 for t in range(s - d + 1, s) if t % 2) for s in range(ns)]
            for d in range(1, max_jump + 1)}
    dp = np.full(ns, NEG)
    dp[0], dp[1] = E[0, 0], E[0, 1]
    back = np.zeros((N, ns), np.int16)
    for i in range(1, N):
        best, arg = dp.copy(), np.arange(ns)
        for d in range(1, max_jump + 1):
            cand = np.full(ns, NEG)
            cand[d:] = dp[:-d] - np.array(cost[d][d:])
            better = cand > best
            best[better], arg[better] = cand[better], (np.arange(ns) - d)[better]
        dp = best + E[i]
        back[i] = arg
    s = int(np.argmax(dp))
    path = np.zeros(N, int)
    for i in range(N - 1, -1, -1):
        path[i] = s
        s = back[i, s]
    return path


def split_repeats(path, songs, lyrics, T0, min_gap=20.0):
    """歌单里连着两首歌词一样（同一首唱两遍，比如正式版 + 后台清唱）：DP 分不开，全归了前一首。
    把前一首的窗口在中间最长的停顿（≥ min_gap）处切开，后半归后一首。"""
    for k in range(len(songs) - 1):
        if lyrics[songs[k]["name"]] != lyrics[songs[k + 1]["name"]] or (path == 2 * k + 3).any():
            continue
        idx = np.where(path == 2 * k + 1)[0]
        if len(idx) < 2:
            continue
        gaps = np.diff(T0[idx])
        j = int(gaps.argmax())
        if gaps[j] >= min_gap:
            path[idx[j + 1]:idx[-1] + 1][path[idx[j + 1]:idx[-1] + 1] == 2 * k + 1] = 2 * k + 3


def coarse(words, songs, lyrics, lag):
    """每首歌的歌词核心 + 每个窗口的信息。返回 (spans, ctx)。"""
    wins = windows(words)
    M, owner = score_lines(wins, songs, lyrics)
    S = song_scores(M, owner, len(songs))
    path = order_dp(S)
    T0 = np.array([w[0] for w in wins]) - lag
    Tend = np.array([w[1] for w in wins]) - lag
    T1 = np.minimum(Tend, T0 + MAX_WIN_SPAN) + 1.0
    Ta = np.maximum(T0, Tend - MAX_WIN_SPAN)   # 窗口跨了很长的空白（过场里没词）：开头按最后几个词算
    split_repeats(path, songs, lyrics, T0)
    spans = []
    for k, it in enumerate(songs):
        idx = np.where(path == 2 * k + 1)[0]
        idx = idx[S[idx, k] >= TRIM]
        if len(idx) == 0:
            spans.append(None)
            continue
        a, b = float(Ta[idx[0]]), float(T1[idx[-1]])
        inside = np.where((T0 >= a) & (T0 <= b))[0]
        mine = owner == k
        cover = float((M[np.ix_(inside, mine)].max(0) >= LINE_HIT).mean()) if mine.any() and len(inside) else 0.0
        spans.append({"first": a, "last": b, "hits": int((S[idx, k] >= HIT).sum()), "cover": round(cover, 2)})
    return spans, {"wins": wins, "S": S, "path": path, "T0": T0, "T1": T1, "Ta": Ta}


# ---------------------------------------------------------------- 画面：歌名字幕 OCR

def title_ocr(c):
    """整场关键帧（约 1s 一个，只解码关键帧很快）裁出歌名字幕区域，阈值成黑字白底后 tesseract 识别。
    返回 [(秒, 文字)]，缓存 title_ocr.json。concert.json 没有 title_box 就返回 []。"""
    import re as _re
    import shutil
    import subprocess
    from concurrent.futures import ThreadPoolExecutor
    box = read_json(c.info).get("title_box")
    if not box:
        return []
    cache = c.dir / "title_ocr.json"
    if cache.exists():
        return [tuple(x) for x in read_json(cache)]
    if not shutil.which("tesseract"):
        print("⚠ 没有 tesseract（brew install tesseract），不用歌名字幕")
        return []
    tmp = c.dir / "_title_ocr"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    x, y, w, h = box
    print("整场关键帧歌名 OCR（一次）...", flush=True)
    r = subprocess.run(["ffmpeg", "-hide_banner", "-skip_frame", "nokey", "-i", str(c.source), "-an",
                        "-vf", f"crop={w}:{h}:{x}:{y},format=gray,lut=y='if(gt(val,200),0,255)',scale=iw*2:-1,showinfo",
                        "-fps_mode", "passthrough", str(tmp / "%06d.png")], capture_output=True, text=True)
    times = [float(m) for m in _re.findall(r"pts_time:([\d.]+)", r.stderr)]
    files = sorted(tmp.glob("*.png"))

    def ocr(f):
        out = subprocess.run(["tesseract", str(f), "-", "--psm", "7"], capture_output=True, text=True).stdout
        return " ".join(out.split())
    with ThreadPoolExecutor(8) as ex:
        texts = list(ex.map(ocr, files))
    res = [(t, tx) for t, tx in zip(times, texts) if len(norm(tx)) >= 3]
    write_json(cache, res)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"  {len(files)} 帧，{len(res)} 帧有文字")
    return res


def title_match(tx, names):
    """OCR 文字是不是这首歌的歌名。只允许 OCR 文字比歌名长时做部分匹配（MADRID 不能算 TE DEJO MADRID）。"""
    from rapidfuzz import fuzz
    t = norm(tx).replace(" ", "")
    for n in names:
        n = n.replace(" ", "")  # OCR 常把空格吃掉：LABICICLETA
        if len(n) < 3:
            continue
        if fuzz.ratio(t, n) >= 80 or (len(t) >= len(n) >= 6 and fuzz.partial_ratio(n, t) >= 90):
            return True
        # 转播只写歌名前半截：PIES DESCALZOS = Pies descalzos, sueños blancos
        if len(t) >= 8 and len(n) > len(t) and fuzz.ratio(t, n[:len(t)]) >= 90:
            return True
    return False


def title_spans(ocr, songs, coarse, gap=20.0):
    """每首歌：OCR 文字对得上歌名（或串烧里任一首）的关键帧，按间隔分簇，取和字幕粗区间重叠最多的一簇。
    另外记下前后最近的「分隔帧」（别的文字，如歌间显示的 MADRID、别的歌名）：这首歌的边界不能越过它们。"""
    names = []
    for it in songs:
        ns = [norm(x) for x in [it["title"], *it.get("parts", [])]]
        # 括号里的副标题转播上不一定写（Suerte (Whenever, Wherever) 只显示 SUERTE）
        ns += [norm(re.sub(r"\s*\([^)]*\)", "", x)) for x in [it["title"], *it.get("parts", [])]]
        names.append(set(ns))
    owner = [next((k for k, ns in enumerate(names) if title_match(tx, ns)), None) for _, tx in ocr]
    out = []
    for k, sp in enumerate(coarse):
        ts = sorted(t for (t, _), o in zip(ocr, owner) if o == k)
        if not ts or sp is None:
            out.append(None)
            continue
        clusters, cur = [], [ts[0]]
        for t in ts[1:]:
            if t - cur[-1] > gap:
                clusters.append(cur)
                cur = []
            cur.append(t)
        clusters.append(cur)

        def overlap(cl):
            return max(0.0, min(cl[-1], sp["last"]) - max(cl[0], sp["first"]))
        best = max(clusters, key=lambda cl: (overlap(cl), len(cl)))
        if overlap(best) <= 0 and not (best[0] - 120 < sp["first"] < best[-1] + 120):
            out.append(None)
            continue
        # 同一首歌字幕中途被别的画面盖住一会儿：把挨着的簇（间隔 < 60s）也并进来
        i = clusters.index(best)
        lo, hi = best[0], best[-1]
        for cl in reversed(clusters[:i]):
            if lo - cl[-1] < 60:
                lo = cl[0]
            else:
                break
        for cl in clusters[i + 1:]:
            if cl[0] - hi < 60:
                hi = cl[-1]
            else:
                break
        # 分隔帧：连续 3 帧以上不是这首歌的文字（单帧 OCR 噪声不算）
        others = [t for (t, tx), o in zip(ocr, owner) if o != k and len(norm(tx)) >= 4]
        def solid(ts_, t):
            return sum(abs(x - t) <= 3.5 for x in ts_) >= 3
        before = max((t for t in others if t < lo and solid(others, t)), default=None)
        after = min((t for t in others if t > hi and solid(others, t)), default=None)
        out.append({"start": lo - 1.0, "end": hi + 1.0, "frames": len(best), "sep_before": before, "sep_after": after})
    return out


# ---------------------------------------------------------------- 起止、空档、检查

def gap_parts(L, g0, g1, words):
    """[g0, g1) 按声音类别（已去抖）切成小段：音乐、讲话、欢呼、安静/其他。讲话和音乐段带识别原文。"""
    from .music_edges import NAMES, label_runs
    parts = []
    for g, t0, t1 in label_runs(L, g0, g1):
        t0, t1 = max(t0, g0), min(t1, g1)
        if parts and (t1 - t0 < MIN_PART or parts[-1]["kind"] == NAMES[g]):
            parts[-1]["end"] = round(t1, 1)   # 太短的并进前一段
        else:
            parts.append({"kind": NAMES[g], "start": round(t0, 1), "end": round(t1, 1)})
    for p in parts:
        if p["kind"] in ("讲话", "音乐"):
            text = " ".join(w for t, w in words if p["start"] <= t < p["end"])
            if text:
                p["text"] = text
    return parts


def build_gaps(items, setlist, L, words, ctx, songs, duration):
    """歌与歌之间的每段空档：小段类型、过场名、空档里的歌词证据、认不出的音乐。"""
    placed = sorted((x for x in items if x.get("start") is not None), key=lambda x: x["start"])
    gaps = []
    for x, y in zip([None] + placed, placed + [None]):
        g0 = x["end"] if x else 0.0
        g1 = y["start"] if y else duration
        if g1 - g0 < 1.0:
            continue
        i0, i1 = (x["idx"] if x else 0), (y["idx"] if y else 10 ** 6)
        tapes = [it["title"] for it in setlist if i0 < it["idx"] < i1 and it["kind"] != "song"]
        parts = gap_parts(L, g0, g1, words)
        flags = []
        # 紧挨着两边歌的边界（5 s 内）的歌词不算：是前奏 / 尾奏里的零星词
        sel = np.where((ctx["T0"] >= g0 + 5) & (ctx["T0"] < g1 - 5) & (ctx["S"].max(1) >= HIT))[0] if len(ctx["T0"]) else []
        for k in sorted({int(ctx["S"][i].argmax()) for i in sel}):
            ts = [float(ctx["T0"][i]) for i in sel if int(ctx["S"][i].argmax()) == k]
            if len(ts) >= 2:
                flags.append(f"空档里有《{songs[k]['title']}》的歌词（{hms(ts[0])} 起 {len(ts)} 处）")
        music = sum(p["end"] - p["start"] for p in parts if p["kind"] == "音乐")
        if tapes:   # 歌单标了过场：过场影片的音乐常比歌轻很多，不讲话的部分都算过场；讲话算过场里的旁白
            for p in parts:
                p["kind"] = "过场（旁白）" if p["kind"] == "讲话" else "过场"
        elif music >= UNKNOWN_MUSIC:
            flags.append(f"空档里有 {music:.0f} s 认不出的音乐（可能漏了歌，或歌单没写这段过场）")
        gaps.append({"start": round(g0, 2), "end": round(g1, 2), "interludes": tapes, "parts": parts,
                     "talk": [[p["start"], p["end"]] for p in parts if p["kind"] == "讲话"], "flags": flags})
    return gaps


def keep_order(items):
    """保留的人工边界和新算法的边界之间不重叠：新算法的那首让给人工的。"""
    placed = [x for x in items if x.get("start") is not None]
    for a, b in zip(placed, placed[1:]):
        if a["end"] > b["start"]:
            if b.get("manual") and not a.get("manual"):
                a["end"] = b["start"]
            else:
                b["start"] = a["end"]


def sync_songs(c, items):
    """边界变了、不是人工锁定的歌：同步 song.json 和 vertical_source.json 的 slice，旧值备份。返回变了的歌名。"""
    from workflow.runtime import locked
    changed = []
    with locked(c.dir / ".source-policy.lock", blocking=True):
        policy_path = c.dir / "vertical_source.json"
        policies = read_json(policy_path, {"songs": {}})
        version = hashlib.sha256(json.dumps([[x["name"], x["start"], x["end"]] for x in items]).encode()).hexdigest()[:16]
        backup = c.dir / "cut-revisions" / version
        for x in items:
            if x.get("start") is None or x.get("manual"):
                continue
            song_path = c.song_dir(x) / "song.json"
            song = read_json(song_path, {})
            span = [x["start"], x["end"]]
            old = song.get("slice")
            if old and abs(old[0] - span[0]) < 0.5 and abs(old[1] - span[1]) < 0.5:
                continue
            backup.mkdir(parents=True, exist_ok=True)
            if not (backup / (x["name"] + ".json")).exists():
                write_json(backup / (x["name"] + ".json"), song)
            song["slice"] = span
            write_json(song_path, song)
            if x["name"] in policies.get("songs", {}):
                policies["songs"][x["name"]]["slice"] = span
            changed.append({"name": x["name"], "old": old, "new": span})
        if changed:
            if not (backup / "vertical_source.json").exists():
                write_json(backup / "vertical_source.json", read_json(policy_path, {}))
            write_json(policy_path, policies)
    return changed


def stage_segment(c, a):
    from . import music_edges as ME
    from .signals import asr_words
    info = read_json(c.info)
    setlist = c.items()
    songs = [it for it in setlist if it["kind"] == "song"]
    lyrics = {}
    for it in songs:
        p = c.song_dir(it) / "lyrics.txt"
        lyrics[it["name"]] = [l for l in p.read_text(encoding="utf-8").splitlines() if not l.startswith("[")] if p.exists() else []
        if not lyrics[it["name"]]:
            print(f"⚠ {it['title']} 没有歌词，只能靠前后歌曲夹出位置")
    if c.captions.exists():
        words, lag = caption_words(c.captions), CAPTION_LAG
    else:
        words, lag = asr_words(c), 0.0
    words = [(t - lag, w) for t, w in words]
    spans, ctx = coarse(words, songs, lyrics, 0.0)
    titles = title_spans(title_ocr(c), songs, spans) if c.source.exists() and info.get("title_box") else None
    if titles:
        print(f"歌名字幕定位到 {sum(t is not None for t in titles)}/{len(songs)} 首")
        for sp, ti in zip(spans, titles):
            if sp and ti:
                sp["first"], sp["last"] = min(sp["first"], ti["start"] + 1.0), max(sp["last"], ti["end"] - 1.0)

    from .signals import sound_events
    found = [(it, sp) for it, sp in zip(songs, spans) if sp]
    # 只判断空档：歌词核心里本来就在唱（算音乐），不用过一遍分类模型
    cores = sorted((sp["first"], sp["last"]) for _, sp in found)
    dur = info["duration"]
    gaps_todo = [(b0, a1) for (a0, b0), (a1, b1) in zip(cores, cores[1:]) if a1 > b0]
    gaps_todo += [(0.0, cores[0][0])] if cores else []
    gaps_todo += [(cores[-1][1], dur)] if cores else []
    ev = sound_events(c, gaps_todo)["label"].astype(int)
    for a0, b0 in cores:
        ev[max(0, int(a0)):int(np.ceil(b0))] = ME.MUSIC
    ev[ev < 0] = ME.OTHER
    L = ME.smooth_labels(ev)
    C = [{"name": it["name"], "title": it["title"], "a": sp["first"], "b": sp["last"],
          "key": norm(re.sub(r"\s*\([^)]*\)", "", it["title"])).replace("'", "")} for it, sp in found]
    # 歌单里前面紧挨着过场的歌（中间只有 tape / interlude）
    tape_before, prev = set(), None
    for it in setlist:
        if it["kind"] == "song":
            if prev == "tape":
                tape_before.add(it["name"])
            prev = "song"
        elif prev:
            prev = "tape"
    bounds = {x["name"]: x for x in ME.boundaries(L, C, tape_before, words)} if C else {}

    old = {x["name"]: x for x in (c.load("segments") or {}).get("items", [])}
    items, auto = [], []
    for it, sp in zip(songs, spans):
        seg = {"idx": it["idx"], "name": it["name"], "title": it["title"], "kind": "song"}
        if sp is None:
            seg.update({"start": None, "end": None, "confidence": 0.0, "flags": ["没找到这首歌的歌词，需人工定位"]})
        else:
            bd = bounds[it["name"]]
            flags = []
            if sp["cover"] < LOW_COVER:
                flags.append(f"歌词只覆盖 {sp['cover']:.0%}（可能切丢了，或现场是短版）")
            if bd.get("confirm"):
                flags.append("和相邻的歌连着唱，切点需确认")
            seg.update({"start": round(bd["start"], 2), "end": round(bd["end"], 2),
                        "lyric_start": round(sp["first"], 2), "lyric_end": round(sp["last"], 2),
                        "hits": sp["hits"], "confidence": sp["cover"], "why": bd["why"], "flags": flags})
        auto.append(dict(seg))
        prev = old.get(it["name"])
        if prev and prev.get("manual") and not a.force:
            if seg.get("start") is not None:
                d = max(abs(seg["start"] - prev["start"]), abs(seg["end"] - prev["end"]))
                seg["auto"] = {"start": seg["start"], "end": seg["end"], "diff": round(d, 1)}
                if d > 3:
                    seg["flags"] = seg["flags"] + [f"新算法 {hms(seg['start'])}–{hms(seg['end'])}，和人工边界差 {d:.0f} s"]
            for k in ("start", "end", "manual", "cut_revision", "transition_quotes"):
                if k in prev:
                    seg[k] = prev[k]
            seg["flags"] = seg.get("flags", []) + ["边界已人工确认"]
        items.append(seg)
    keep_order(items)

    gaps = build_gaps(items, setlist, L, words, ctx, songs, info["duration"])
    other = sum(g["end"] - g["start"] for g in gaps if not g["interludes"])
    flags = []
    if other / info["duration"] > GAP_SHARE:
        flags.append(f"非歌时间（不算过场）占 {other / info['duration']:.0%}，整场切分需人工确认")
    out = {"items": items, "gaps": gaps, "flags": flags}

    report = c.dir / "reports"
    report.mkdir(exist_ok=True)
    write_json(report / "segments_auto.json", {"items": auto, "gaps": gaps, "flags": flags})
    print_summary(items, gaps, flags)
    if getattr(a, "dry_run", False):
        print(f"\n只算不写（--dry-run），结果在 {report / 'segments_auto.json'}")
        return out
    write_json(c.segments, out)
    changed = sync_songs(c, items)
    write_json(report / "segment_changes.json", changed)
    print(f"\n写入 {c.segments}；边界变了的歌 {len(changed)} 首：{', '.join(x['name'] for x in changed) or '无'}")
    return out


def print_summary(items, gaps, flags):
    rows = [("song", x) for x in items if x.get("start") is not None] + [("gap", g) for g in gaps]
    for kind, x in sorted(rows, key=lambda r: r[1]["start"]):
        if kind == "song":
            mark = "人工" if x.get("manual") else "    "
            print(f"{x['idx']:>3} {x['title'][:28]:<28} {hms(x['start'])} – {hms(x['end'])} ({x['end'] - x['start']:5.0f}s) "
                  f"{mark} 覆盖 {x.get('confidence', 0):.2f}  {'；'.join(x.get('flags', []))}")
        else:
            desc = "，".join(f"{p['kind']} {p['end'] - p['start']:.0f}s" + (f"「{p['text'][:40]}」" if p["kind"].startswith(("讲话", "过场（")) and p.get("text") else "")
                            for p in x["parts"] if p["end"] - p["start"] >= 5)
            tape = f"[{' / '.join(x['interludes'])}] " if x["interludes"] else ""
            print(f"    ┄ 空档 {hms(x['start'])} – {hms(x['end'])} ({x['end'] - x['start']:4.0f}s) {tape}{desc}  "
                  f"{'；'.join(x['flags'])}")
    for x in items:
        if x.get("start") is None:
            print(f"{x['idx']:>3} {x['title'][:28]:<28} ⚠ 未定位")
    for f in flags:
        print("⚠ " + f)


def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("slug")
    p.add_argument("--dry-run", action="store_true", help="只算、写 reports/segments_auto.json，不改 segments.json 和各首 slice")
    p.add_argument("--force", action="store_true", help="人工确认过的边界也用新算法覆盖")
    a = p.parse_args()
    stage_segment(Concert(a.slug), a)


if __name__ == "__main__":
    main()
