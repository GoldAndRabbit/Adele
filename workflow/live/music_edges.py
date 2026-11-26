# -*- coding: utf-8 -*-
"""
按声音类别定每首歌的起止（方案见 docs/design/song_segmentation.md）：一首歌 = 包住它歌词的那一段连续音乐（含前奏、尾奏），
后面紧跟的欢呼掌声也归它；歌与歌之间是讲话 / 欢呼 / 安静 / 过场。

不用响度阈值。每秒的类别来自 signals.sound_events（AudioSet 分类模型：这一秒最像音乐、讲话、欢呼还是别的），
歌词核心来自文本匹配（segment.coarse，或 reslice 时各首已经精校好的字幕行）。

    .venv/bin/python -m workflow.live.music_edges lorde_acl2026          # 只算、打印每个边界的依据
    .venv/bin/python -m workflow.live.music_edges lorde_acl2026 --write  # 写 reports/music_edges.json
"""

import sys

import numpy as np

from .paths import Concert, read_json, write_json

MUSIC, SPEECH, CHEER, OTHER = 0, 1, 2, 3
NAMES = {MUSIC: "音乐", SPEECH: "讲话", CHEER: "欢呼", OTHER: "安静/其他"}
SMOOTH = 5             # 类别按前后 5 秒多数投票去抖（单独一秒判成「猫头鹰」之类的不算）
TALK_MAX = 60.0        # 规则：紧挨着前奏的歌前讲话不超过 60 s 归下一首（开场白）；更长的单独成段
TALK_NAMED = 120.0     # 讲话里说到了下一首的歌名（「I was just born this way」）：放宽到 120 s
TAPE_INTRO = 20.0      # 歌单在两首之间标了过场、过场音乐和前奏连成一片分不开：下一首从第一句前 20 s 开始，标人工确认


def smooth_labels(label):
    """前后 SMOOTH 秒多数投票。"""
    n, h = len(label), SMOOTH // 2
    out = label.copy()
    counts = np.zeros((4, n + 1), int)
    for g in range(4):
        counts[g, 1:] = np.cumsum(label == g)
    for i in range(n):
        a, b = max(0, i - h), min(n, i + h + 1)
        out[i] = int(np.argmax(counts[:, b] - counts[:, a]))
    return out


def label_runs(L, t0, t1):
    """[t0, t1) 秒内的连续同类段 [(类别, 起, 止)]。"""
    a, b = max(0, int(t0)), min(len(L), int(np.ceil(t1)))
    out = []
    for i in range(a, b):
        if out and out[-1][0] == L[i]:
            out[-1][2] = i + 1
        else:
            out.append([int(L[i]), i, i + 1])
    return [(g, float(s), float(e)) for g, s, e in out]


def song_rows(c):
    """所有歌的字幕行放到整场时间上（有 reports/before_reslice 备份时用备份：改边界前的结果）。
    每行附上「这段时间实际听到的」heard_full：原始识别结果（最早的备份 before_reslice_0 里的 asr_words）里，
    落在这行时间里的词最多的那一遍（行上存的识别文字常常只是一小段）。返回 [(歌名, 起, 止, 行)]。"""
    out = []
    for it in c.song_items():
        d = c.song_dir(it)
        b = d / "reports" / "before_reslice"
        src = b if (b / "subs" / "lines.json").exists() else d
        if not (src / "subs" / "lines.json").exists():   # 这首没出字幕（只做部分歌的场次）
            continue
        s0 = read_json(src / "song.json", {})["slice"][0]
        b0 = d / "reports" / "before_reslice_0"
        wsrc = b0 if (b0 / "subs").exists() else src
        w0 = read_json(wsrc / "song.json", {})["slice"][0]
        reads = [[(w0 + w["s"], w["w"]) for w in read_json(f, [])] for f in sorted((wsrc / "subs").glob("asr_words_[0-9]*.json"))]
        for r in read_json(src / "subs" / "lines.json", []) or []:
            if (r.get("text") or "").strip() and r.get("verdict") != "unconfirmed":
                t0, t1 = s0 + r["start_ms"] / 1000, s0 + r["end_ms"] / 1000
                cand = [[w for t, w in rd if t0 - 0.5 <= t <= t1 + 0.5] for rd in reads]
                r = dict(r, heard_full=" ".join(max(cand, key=len)) if cand else "")
                out.append((it["name"], t0, t1, r))
    return out


def lyric_owner(c, rows, fixes=None):
    """每行字幕属于哪首歌（不管字幕流程标的是歌词还是讲话、原来在哪首的结果里），只在那首原来的范围 ± 2 分钟里找。
    先看实际听到的（识别文字）：对齐的歌词行和听到的对不上（< 70），而听到的明显更像另一首的某句（≥ 60、比原来那首高 4 分以上），
      就归那一首，字幕换成那一句（Girl, so confusing 开头「Tears for the men as if you」其实是 Man of the Year 最后一句，
      被对成了「'Cause I ride for you, Charli」）——换成哪句记在 fixes[行号] = (歌, 原句)
    否则看字幕文字和哪首的歌词对得上（≥ 85）。对不上任何一首的返回 None。"""
    import re
    from rapidfuzz import fuzz
    norm = lambda t: re.sub(r"[^\w' ]+", " ", (t or "").lower()).split()
    lyr, raw, span = {}, {}, {}
    for it in c.song_items():
        d = c.song_dir(it)
        ls = [x.strip() for x in (d / "lyrics.txt").read_text().splitlines() if x.strip() and not x.startswith("[")]
        raw[it["name"]] = [x for x in ls if norm(x)]
        lyr[it["name"]] = [" ".join(norm(x)) for x in raw[it["name"]]]
        b = d / "reports" / "before_reslice" / "song.json"
        sl = read_json(b if b.exists() else d / "song.json", {}).get("slice")
        if sl:   # 没出字幕的歌没有切片，不参与
            span[it["name"]] = sl
    score = lambda t, x: fuzz.ratio(t, x) if len(x) <= len(t) + 10 else fuzz.partial_ratio(t, x)
    near = lambda t0: [n for n, (a, b) in span.items() if a - 120 <= t0 <= b + 120]
    order = [it["name"] for it in c.song_items()]

    def by_text(name, t0, r):
        w = norm(r["text"])
        best, who, own = 0, None, 0
        if len(w) >= 4:   # 太短的句子（「And I And」）在哪首歌里都找得到相似片段，不参与
            t = " ".join(w)
            for n in near(t0):
                sc = max((score(t, x) for x in lyr[n]), default=0)
                if n == name:
                    own = sc
                if sc > best:
                    best, who = sc, n
        if own >= 85:      # 原来所在那首也对得上：算原来那首（别的歌里有相似的句子不抢）
            who, best = name, own
        return who if best >= 85 else None

    owner = [by_text(name, t0, r) for name, t0, t1, r in rows]
    # 每首「靠得住」的范围：字幕文字对得上这首歌词的行
    solid = {}
    for (name, t0, t1, r), o in zip(rows, owner):
        hw = norm(r.get("heard_full") or r.get("qwen"))
        if len(hw) >= 4 and fuzz.ratio(" ".join(hw), " ".join(norm(r["text"]))) < 70:
            continue   # 文字是这首的歌词、听到的却对不上：对齐配错的，不算这首靠得住的范围
        if o == name:
            a0, b0 = solid.get(name, (t0, t1))
            solid[name] = (min(a0, t0), max(b0, t1))
    # 再看实际听到的：只看在自己这首靠得住的范围之外（开头之前 / 结尾之后）的行，只能归相邻那首（之前 → 上一首，之后 → 下一首）
    for k, (name, t0, t1, r) in enumerate(rows):
        hw = norm(r.get("heard_full") or r.get("qwen"))
        if len(hw) < 4 or r.get("speech") or name not in solid:
            continue
        a0, b0 = solid[name]
        i = order.index(name)
        nb = order[i - 1] if t0 < a0 and i > 0 else order[i + 1] if t0 > b0 and i + 1 < len(order) else None
        if nb is None:
            continue
        h = " ".join(hw)
        fit = fuzz.ratio(h, " ".join(norm(r["text"])))
        sc_nb = max(((score(h, x), j) for j, x in enumerate(lyr[nb])), default=(0, -1))
        sc_own = max((score(h, x) for x in lyr[name]), default=0)
        if fit < 70 and sc_nb[0] >= 60 and sc_nb[0] >= sc_own + 4:
            owner[k] = nb
            if fixes is not None:
                fixes[k] = (nb, raw[nb][sc_nb[1]])
    return owner


def cores(c):
    """每首歌的歌词核心（整场时间）：文字对得上这首歌词的行（含被误标成讲话的、在相邻歌结果里的）第一句开始～最后一句结束。"""
    rows = song_rows(c)
    own = lyric_owner(c, rows)
    out = []
    for it in c.song_items():
        ts = [(t0, t1) for (n, t0, t1, r), o in zip(rows, own) if o == it["name"]]
        if not ts:   # 一句都对不上（不应该）：退回这首原来结果里的歌词行
            ts = [(t0, t1) for n, t0, t1, r in rows if n == it["name"] and not r.get("speech")]
        if not ts:   # 这首没出字幕（只做部分歌的场次）
            continue
        out.append({"name": it["name"], "title": it["title"], "a": min(a for a, _ in ts), "b": max(b for _, b in ts)})
    return out


def edges(c):
    """reslice 用：歌词核心取各首已经精校好的字幕行。"""
    from .signals import sound_events
    return boundaries(sound_events(c)["label"], cores(c))


def boundaries(label, C, tape_before=(), words=()):
    """每首的起止（整场秒）+ 依据。label：每秒的类别（signals.sound_events），C：按顺序的歌词核心 [{name, title, a, b}]。

    相邻两首之间（上一首最后一句 ~ 下一首第一句）：
      全是音乐（连着唱）：切在两句歌词正中间，标人工确认
      否则：上一首 = 音乐一直到第一次不是音乐，再带上紧跟着的欢呼；
            下一首 = 第一句往回、音乐一直往回到不是音乐为止（前奏）；
            前奏前面紧挨着的讲话（中间只隔欢呼 / 安静）≤ TALK_MAX 归下一首当开场白（中间是歌单过场时不归：那是过场旁白）
    第一首往前、最后一首往后同样按音乐连续段找。"""
    L = smooth_labels(np.asarray(label))
    end_t = float(len(L))
    res = [{"name": x["name"], "title": x["title"], "core": [round(x["a"], 1), round(x["b"], 1)], "why": []} for x in C]

    def music_back(t, floor):
        """t 往前，音乐连续到哪里开始。"""
        i = int(t)
        while i - 1 >= floor and L[i - 1] == MUSIC:
            i -= 1
        return float(i)

    def music_fwd(t, ceil):
        """t 往后，音乐连续到哪里结束；结束后紧跟的欢呼也带上。返回 (音乐结束, 带上欢呼后的结束)。"""
        i = int(np.ceil(t))
        while i < ceil and L[i] == MUSIC:
            i += 1
        stop = i
        while i < ceil and L[i] == CHEER:
            i += 1
        return float(stop), float(i)

    def talk_before(t, floor):
        """t 之前紧挨着的讲话段（中间可以隔欢呼 / 安静）开头；没有讲话返回 None。"""
        runs = [r for r in label_runs(L, floor, t)]
        first = None
        for g, s, e in reversed(runs):
            if g == SPEECH:
                first = s
            elif g == MUSIC:
                break
        return first

    # 第一首
    res[0]["start"] = music_back(C[0]["a"], 0)
    res[0]["why"].append(f"音乐从 {res[0]['start']:.0f} 开始")
    for i in range(1, len(C)):
        a, b = C[i - 1], C[i]
        lo, hi = a["b"], b["a"]
        between = label_runs(L, lo, hi)
        if all(g == MUSIC for g, _, _ in between):
            cut = round((lo + hi) / 2, 1)
            res[i - 1]["end"], res[i]["start"] = cut, cut
            res[i - 1]["why"].append(f"和下一首连着唱（中间一直是音乐），切在两首歌词正中间 {cut:.1f}")
            res[i]["why"].append("和上一首连着唱，切点需确认")
            res[i - 1]["confirm"] = res[i]["confirm"] = True
            continue
        stop, end = music_fwd(lo, hi)
        start = music_back(hi, stop)
        res[i - 1]["why"].append(f"音乐 {stop:.0f} 停" + (f"，欢呼到 {end:.0f}" if end > stop else ""))
        why = f"前奏 {start:.0f} 开始"
        if b["name"] not in tape_before:
            t = talk_before(start, end)
            if t is not None:
                said = " ".join(w for x, w in words if t <= x < hi + 10)   # 讲话最后一句常压在前奏 / 第一句上（「I was just born this way」被当成了第一句歌词）
                named = bool(b.get("key")) and b["key"] in said.replace("'", "")
                limit = TALK_NAMED if named else TALK_MAX
                if start - t <= limit:
                    why = f"前面 {start - t:.0f} s 讲话归这首（开场白{'，说到了歌名' if named else ''}）；" + why
                    start = t
                else:
                    why += f"；前面有 {start - t:.0f} s 讲话，超过 {limit:.0f} s，单独成段"
        else:
            why += "；前面是歌单里的过场"
            if hi - start > TAPE_INTRO and not any(g != MUSIC for g, s0, e0 in label_runs(L, start, hi)):
                start = hi - TAPE_INTRO
                why += f"，过场音乐和前奏连在一起，从第一句前 {TAPE_INTRO:.0f} s 开始（需确认）"
                res[i]["confirm"] = True
        res[i - 1]["end"] = round(min(end, start), 1)
        res[i]["start"] = round(start, 1)
        res[i]["why"].append(why)
    stop, end = music_fwd(C[-1]["b"], end_t)
    res[-1]["end"] = round(end, 1)
    res[-1]["why"].append(f"音乐 {stop:.0f} 停" + (f"，欢呼到 {end:.0f}" if end > stop else ""))
    return res


def main():
    c = Concert(sys.argv[1])
    res = edges(c)
    for x in res:
        fmt = lambda t: f"{int(t // 60)}:{t % 60:04.1f}"
        print(f"{x['title'][:20]:<20} {fmt(x['start'])} – {fmt(x['end'])}（{x['end'] - x['start']:5.1f}s）"
              f"  歌词 {fmt(x['core'][0])}–{fmt(x['core'][1])}  {'；'.join(x['why'])}")
    if "--write" in sys.argv:
        write_json(c.dir / "reports" / "music_edges.json", res)
        print(f"写入 {c.dir / 'reports' / 'music_edges.json'}")


if __name__ == "__main__":
    main()
