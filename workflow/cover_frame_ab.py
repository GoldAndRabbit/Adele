"""封面选帧对比：原有选帧 vs 镜头锦标赛选帧（workflow.cover_shot_pick）。

每次对比是 work/cover_ab/<yymmddhhmm>/ 一个目录（run.json 记录范围，songs.json 是歌曲清单，
<场次>/<歌>/ 下是召回、排名和审核页缩略图）。审核页「封面选帧优化」只读这些目录。

    .venv/bin/python -m workflow.cover_frame_ab run --concert taylor_eras_extended_2023 [--limit 10]
    .venv/bin/python -m workflow.cover_frame_ab resume 2611251030
    .venv/bin/python -m workflow.cover_frame_ab list

召回（ffmpeg 解码 + Apple Vision）用 nice 降到最低优先级、默认 2 个进程；排名只调远程看图接口，4 线程。
不写入歌曲目录，不改封面和投稿资料。
"""
import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AB_ROOT = ROOT / "work" / "cover_ab"
RUN_ID = re.compile(r"\d{10}")
SHOW = 30                # 每首召回留多少个镜头
RECALL_WORKERS = 2
RANK_WORKERS = 4
NICE = 15
ALGO = "分档召回 20 个（近景少、半身全身多）→ 本地只淘汰明确不行的 → 镜头内选最自然的时刻 → 通过的候选一次全部放在一起相对排名（层次、色彩对比、人物识别度，结合本曲风格图，近景降权）→ 眼神复核"


# ------------------------------------------------------------------ 清单

def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, value):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1))
    tmp.replace(path)


def candidate(c, it):
    """一首能进对比的歌：有已确认的历史母图（含当时选中的片源时间），片源在盘上。历史候选可以没有。"""
    from workflow.sources import selection
    m = read_json(c.song_dir(it) / "covers/ai/masters.json", [])
    if not m or m[0].get("source_time") is None:
        return None
    sel = ROOT / "work/fibo-batch" / c.slug / "selection" / it["name"]
    history = [(p, t) for p, t in read_json(sel / "times.json", []) if Path(p).is_file()]
    try:
        p = selection(c, it)
    except Exception:  # noqa: BLE001
        return None
    if not p.get("slice") or not Path(p["source"]).is_file():
        return None
    info = c.load("info") or {}
    return dict(slug=c.slug, name=it["name"], title=it["title"], artist=it.get("artist") or info.get("artist") or "",
                show=info.get("title_zh") or info.get("title") or c.slug, source=str(p["source"]),
                slice=list(p["slice"]), history_time=m[0]["source_time"], history=history)


def pick_songs(slugs, limit=None, seed=20261124, only=None):
    from workflow.live.paths import Concert
    out = []
    for slug in slugs:
        c = Concert(slug)
        items = c.song_items()
        if limit and limit < len(items):
            items = random.Random(seed).sample(items, len(items))   # 抽样时不偏向歌单前半
        wanted = {t.casefold() for t in only} if only else None
        for it in items:
            if wanted and it["title"].casefold() not in wanted:
                continue
            row = candidate(c, it)
            if row:
                out.append(row)
            if limit and len(out) >= limit:
                return out
    return out


def new_run_id():
    stamp = time.time()
    while True:
        rid = time.strftime("%y%m%d%H%M", time.localtime(stamp))
        if not (AB_ROOT / rid).exists():
            return rid
        stamp += 60


def create_run(slugs, limit=None, note=None, name=None, only=None):
    songs = pick_songs(slugs, limit, only=only)
    if not songs:
        raise SystemExit("没有可对比的歌曲：需要已确认的历史母图和在盘的片源")
    rid = new_run_id()
    d = AB_ROOT / rid
    d.mkdir(parents=True)
    write_json(d / "songs.json", songs)
    write_json(d / "run.json", dict(id=rid, created=time.strftime("%Y-%m-%dT%H:%M:%S%z"), concerts=list(slugs),
                                    total=len(songs), note=note or ALGO, name=name or ""))
    return rid


def run_dir(rid):
    if not RUN_ID.fullmatch(rid or "") or not (AB_ROOT / rid / "run.json").is_file():
        raise ValueError(f"没有这次对比：{rid}")
    return AB_ROOT / rid


def song_dir(d, s):
    return Path(d) / s["slug"] / s["name"]


TIER_NAMES = {"closeup": "近景", "half": "半身", "full": "全身", "scene": "舞台", "history": "无合格候选，沿用原有"}
_INDEX_LOCK = threading.Lock()


def index_row(d, s, rank):
    """审核页一行要显示的内容（从 rank.json 摘出来，页面只读汇总文件不用逐首读）。"""
    winner = rank.get("winner") or {}
    thumb = song_dir(d, s) / "ab_new.jpg"
    return dict(new_time=winner.get("t"), tier=TIER_NAMES.get(winner.get("group"), ""), borrowed=winner.get("source"),
                reason=next((r for r in rank.get("reasons") or [] if r), ""), v=str(thumb.stat().st_mtime_ns),
                cands=(song_dir(d, s) / "cands.json").is_file())


def update_index(d, s, rank):
    """每首排完把这一首的行写进 index.json（原子替换；同一进程内的线程用锁串行）。"""
    with _INDEX_LOCK:
        f = Path(d) / "index.json"
        index = read_json(f, {})
        index[f"{s['slug']}/{s['name']}"] = index_row(d, s, rank)
        write_json(f, index)


def rebuild_index(rid):
    """从各首的 rank.json 重建 index.json（旧记录或汇总丢失时用一次）。"""
    d = run_dir(rid)
    index = {}
    for s in read_json(d / "songs.json", []):
        rank = read_json(song_dir(d, s) / "rank.json")
        if rank and (song_dir(d, s) / "ab_new.jpg").is_file():
            index[f"{s['slug']}/{s['name']}"] = index_row(d, s, rank)
    write_json(d / "index.json", index)
    return len(index)


def clean_song(out):
    """排完名后中间截帧（全曲 1 帧/秒扫描、镜头精修、表情时刻）没有用了，删掉；
    留 recall.json、rank.json、history.jpg 和两张缩略图。"""
    out = Path(out)
    for child in out.iterdir():
        if child.is_dir() and (child.name == "scan" or child.name.startswith(("refine_", "moments_"))):
            shutil.rmtree(child, ignore_errors=True)


CELL = (400, 225)
CELL_COLS = 6


def build_candidates(d, s, cands, final=(), order=(), points=None, rejects=None, eyes=None, winner=None):
    """全部候选帧拼成一张图 cands.jpg（每格 400×225，6 列）+ 说明 cands.json，审核页浮层用。
    顺序：进了排名的按名次，然后是本地检查淘汰的，最后是名额已满没进排名的。清理中间截帧之前调用。"""
    from PIL import Image, ImageOps
    points, rejects, eyes = points or {}, rejects or {}, eyes or {}
    rank_of = {id(final[k]): (pos, k) for pos, k in enumerate(order, 1)}
    rows = []
    for r in cands:
        pos, k = rank_of.get(id(r), (None, None))
        chk = r.get("check") or {}
        status = "ranked" if pos else "dropped" if chk.get("ok") is False else "unused"
        eye = eyes.get(k)
        rows.append(dict(r=r, status=status, rank=pos, key=(0, pos) if pos else (1, r["t"]) if status == "dropped" else (2, r["t"]),
                         item=dict(t=round(r["t"], 2), rep_t=round(r["rep_t"], 2) if r.get("rep_t") is not None else None,
                                   group=r.get("group"), status=status, rank=pos,
                                   points=points.get(k) if pos else None, rejects=rejects.get(k) if pos else None,
                                   eye_ok=eye[0] if eye else None, eye_why=eye[1] if eye else None,
                                   reasons=chk.get("reasons") or [], winner=bool(winner is not None and r is winner),
                                   borrowed=r.get("from"))))
    rows.sort(key=lambda x: x["key"])
    w, h = CELL
    rows_n = (len(rows) + CELL_COLS - 1) // CELL_COLS
    sheet = Image.new("RGB", (CELL_COLS * w, max(1, rows_n) * h), "#000000")
    for n, row in enumerate(rows):
        try:
            im = ImageOps.contain(Image.open(row["r"]["refined"]).convert("RGB"), CELL)
        except OSError:
            continue
        sheet.paste(im, ((n % CELL_COLS) * w + (w - im.width) // 2, (n // CELL_COLS) * h + (h - im.height) // 2))
    out = song_dir(d, s)
    sheet.save(out / "cands.jpg", quality=80)
    write_json(out / "cands.json", dict(cell=list(CELL), cols=CELL_COLS, items=[x["item"] for x in rows]))
    return len(rows)


def finish_song(d, s, rank, **candidates):
    """缩略图 + 候选拼图 + 汇总行，然后清掉中间截帧。"""
    write_thumbs(d, s, rank)
    if candidates:
        build_candidates(d, s, **candidates)
    update_index(d, s, rank)
    clean_song(song_dir(d, s))


def list_runs():
    """[{id, created, concerts, total, done, note, shows, artists}] 新的在前。done 来自 index.json（只读一个文件）。"""
    out = []
    for f in sorted(AB_ROOT.glob("*/run.json"), reverse=True) if AB_ROOT.is_dir() else []:
        meta = read_json(f, {})
        d = f.parent
        songs = read_json(d / "songs.json", [])
        shows = list(dict.fromkeys(s.get("show") or s["slug"] for s in songs))
        artists = list(dict.fromkeys(s.get("artist") or "" for s in songs if s.get("artist")))
        out.append(dict(meta, id=d.name, total=len(songs), done=len(read_json(d / "index.json", {})),
                        shows=shows, artists=artists))
    return out


# ------------------------------------------------------------------ 召回

def usable(m):
    """本地门槛（和召回一致），给历史候选计数用。"""
    from workflow.cover_shot_pick import centered
    if m.get("face_h", 0) < .07:
        return "noface"
    if m.get("not_lead") or m.get("crowd", 1) >= 4:
        return "other"
    if m.get("closed"):
        return "closed"
    if m.get("edge") or not centered(m["face_cx"], m.get("group_cx")) or m["face_cy"] > .72:
        return "frame"
    if m["face_light"] < 25 or m["face_light"] > 225:
        return "light"
    return "ok"


def slim(m):
    keep = ("t", "group", "score", "face_w", "face_h", "eye", "face_cx", "shot_len", "from", "lit", "src", "out")
    return {k: m.get(k) for k in keep if k in m}


def measure_rows(sp, src, a, b, out, tag=None):
    rows = []
    for f, t in sp.scan(src, a, b, out):
        m = sp.measure(f, identity=True)
        m.update(file=f, t=t, src=src, out=str(out))
        if tag:
            m["from"] = tag
        rows.append(m)
    return rows


def neighbours(s):
    """同场前后各一首（同一套服装的可能性最大）：[(歌名, 目录名, 片源, 范围)]。"""
    from workflow.live.paths import Concert
    from workflow.sources import selection
    c = Concert(s["slug"])
    items = c.song_items()
    k = next(i for i, it in enumerate(items) if it["name"] == s["name"])
    out = []
    for j in (k - 1, k + 1):
        if 0 <= j < len(items):
            try:
                p = selection(c, items[j])
            except Exception:  # noqa: BLE001
                continue
            if p.get("slice") and Path(p["source"]).is_file():
                out.append((items[j]["title"], items[j]["name"], str(p["source"]), p["slice"]))
    return out


def _low_priority():
    os.nice(NICE)


def scan_song(rid, i):
    """召回一首：每秒 1 帧 → 量脸 + 身份 → 分档打分 → 切镜头 → 按档取名额 → 镜头内精修。"""
    import cv2
    from workflow import cover_shot_pick as sp
    d = run_dir(rid)
    s = read_json(d / "songs.json")[i]
    out = song_dir(d, s)
    res = out / "recall.json"
    if res.is_file():
        return i, "cached"
    out.mkdir(parents=True, exist_ok=True)
    a, b = s["slice"]
    rows = measure_rows(sp, s["source"], a, b, out)
    leads = sp.identify(rows)
    sp.score_rows(rows)
    shots = sp.shots(rows)
    ok_shots = sum(1 for sh in shots if any(usable(r) == "ok" for r in sh))
    borrowed, rows_all = 0, rows
    if ok_shots < 6:       # 本曲可用镜头太少：从同场前后两首里补同一套服装的画面
        own_torso = [r["torso"] for r in rows if r.get("torso") is not None]
        extra = []
        for title, name, src, (na, nb) in neighbours(s):
            nrows = measure_rows(sp, src, na, nb, d / s["slug"] / "_neighbour" / name, tag=title)
            sp.identify(nrows)
            for r in nrows:
                if r.get("torso") is None or r.get("face_h", 0) < sp.TIERS[-1][1]:
                    continue
                if own_torso and max(cv2.compareHist(r["torso"], t, cv2.HISTCMP_CORREL) for t in own_torso) < .5:
                    continue
                if leads and r.get("feat") is not None and max(float(r["feat"] @ c) for c in leads) < .4:
                    continue
                extra.append(r)
        sp.score_rows(extra)
        borrowed = sum(1 for r in extra if r.get("score") is not None)
        rows_all = rows + extra
    hist = []
    for p, t in s["history"]:
        m = sp.measure(p, identity=True)
        if leads and m.get("feat") is not None and max(float(m["feat"] @ c) for c in leads) < .4:
            m["not_lead"] = True
        hist.append(dict(file=p, t=t, verdict=usable(m) if m.get("face_h") else "noface"))
    chosen = sp.finalists(rows_all)
    refined = sp.refine_unique(s["source"], chosen, out, len(chosen))
    tiers = Counter(r.get("group") for r in refined)
    write_json(res, dict(history=hist, scanned=len(rows), shots=len(shots), shots_ok=ok_shots, leads=len(leads),
                         borrowed=borrowed, tiers=dict(tiers),
                         recall=[dict(slim(r), refined=str(r["refined"])) for r in refined]))
    return i, f"召回 {len(refined)} 个镜头 {dict(tiers)}" + (f"，借邻曲 {borrowed}" if borrowed else "")


# ------------------------------------------------------------------ 排名

def identity_refs(s, n=3):
    """同场同一歌手其他歌已确认的母图参考帧（人工审过，主唱本人）；不用本曲，避免偏向历史选择。
    多艺人场次只取同一歌手的，找不到就不比身份。"""
    from workflow.live.paths import Concert
    c = Concert(s["slug"])
    out = []
    items = [it for it in c.song_items() if it["name"] != s["name"]]
    random.Random(s["name"]).shuffle(items)
    for it in items:
        d = c.song_dir(it) / "covers/ai"
        m = read_json(d / "masters.json", [])
        ref = m and m[0].get("original_reference")
        same = (it.get("artist") or "").casefold() == (s.get("artist") or "").casefold()
        if same and ref and (d / ref).is_file() and not it.get("guests"):
            out.append(d / ref)
        if len(out) >= n:
            break
    return out


def history_frame(d, s):
    """历史选中帧：按当时的片源时间重新取 1280 宽原帧（和新选同样的颜色处理）。"""
    from workflow.vertical_cover import cover_ffmpeg, cover_frame_filter
    f = song_dir(d, s) / "history.jpg"
    if not f.is_file():
        f.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([cover_ffmpeg(), "-nostdin", "-v", "error", "-ss", f"{max(0, s['history_time']):.3f}", "-i", s["source"],
                        "-frames:v", "1", "-vf", cover_frame_filter(Path(s["source"]), "scale=1280:-2"), "-q:v", "2", "-y", str(f)],
                       check=True)
    return f


def write_thumbs(d, s, rank):
    """审核页用的 640 宽缩略图：ab_old.jpg（原有选帧）、ab_new.jpg（新算法选帧，没有合格候选时沿用原有）。"""
    from PIL import Image
    out = song_dir(d, s)
    old = history_frame(d, s)
    new = Path(rank["winner"]["file"]) if rank["winner"].get("file") else old
    for src, name in ((old, "ab_old.jpg"), (new, "ab_new.jpg")):
        im = Image.open(src).convert("RGB")
        im.thumbnail((640, 360))
        im.save(out / name, quality=88)


def rank_song(rid, i):
    """排序：每档按名额取通过本地检查的镜头，镜头内挑表情时刻，看图模型两遍相对排名，前 4 名眼神复核。"""
    from workflow import cover_shot_pick as sp
    d = run_dir(rid)
    s = read_json(d / "songs.json")[i]
    out = song_dir(d, s)
    res = out / "rank.json"
    if res.is_file():
        if not (out / "ab_new.jpg").is_file():
            finish_song(d, s, read_json(res))
        return i, "cached"
    rec = read_json(out / "recall.json")
    cands = [dict(r, refined=Path(r["refined"])) for r in rec["recall"]]
    refs = identity_refs(s)
    ref_feats = [f for f in (sp.largest_face_feature(p) for p in refs) if f is not None]
    # 本地检查只淘汰明确不行的（闭眼、偏一侧、被切、非主唱、抢镜）；通过的候选（最多 20 个）一次全部交给模型排，不再砍名额
    passed, scenes, dropped = [], [], []
    for r in cands:
        chk = sp.lead_check(r["refined"], ref_feats)
        r["check"] = chk
        if chk["ok"] is False:
            dropped.append(r)
        elif chk["ok"] and r.get("group") in sp.TIER_NAMES:
            passed.append(r)
        else:
            scenes.append(r)
    if len(passed) < 3:
        passed += scenes[:8 - len(passed)]
    out_style = sp.style_strip(out / "scan")
    final = passed[:20]
    artist = s.get("artist") or s["slug"]
    if not final:
        write_json(res, dict(fallback="history", reasons=["没有通过本地检查的候选"], eye_review=[], order=[],
                             winner=dict(t=s["history_time"], file=None, group="history")))
        finish_song(d, s, read_json(res), cands=cands)
        return i, "没有合格候选，沿用原有"
    # 镜头内选时刻：每个入围镜头在整段里留几个合格时刻，让模型专门比表情，选中的时刻替换代表帧
    moments = [sp.shot_moments(s["source"], r, out, bounds=s["slice"]) for r in final]
    pick = sp.expression_pick(moments, label=f"表情挑帧 {s['title']}")
    for r, (ms, _), k in zip(final, moments, pick):
        m = ms[k]
        r["rep_t"], r["moments"] = r["t"], len(ms)
        r["t"], r["refined"] = m["t"], Path(m["file"])
        if m.get("lead"):
            r["check"] = dict(r["check"], lead=m["lead"])
    order, points, rejects, reasons = sp.tournament(final, s["title"], artist, seed=i, identity=refs, style=out_style)
    top = order[:4]
    verdict = sp.eye_review([(final[k]["refined"], final[k]["check"].get("lead")) for k in top], label=f"眼神复核 {s['title']}")
    eyes = dict(zip(top, verdict))
    order = [k for k in top if eyes[k][0]] + [k for k in top if not eyes[k][0]] + order[4:]
    if rejects[order[0]] >= 2:     # 全部候选都被模型两遍判为硬伤：不硬选，沿用原有
        write_json(res, dict(fallback="history", reasons=reasons, eye_review=[], order=[],
                             winner=dict(t=s["history_time"], file=None, group="history")))
        finish_song(d, s, read_json(res), cands=cands, final=final, order=order, points=points, rejects=rejects, eyes=eyes)
        return i, "全部候选有硬伤，沿用原有"
    win = final[order[0]]
    write_json(res, dict(
        eye_review=[dict(t=final[k]["t"], ok=eyes[k][0], why=eyes[k][1]) for k in top],
        winner=dict(t=win["t"], file=str(win["refined"]), source=win.get("from"), group=win.get("group")),
        reasons=reasons, identity_refs=[str(p) for p in refs],
        dropped=[dict(t=r["t"], reasons=r["check"]["reasons"], sim=r["check"]["sim"]) for r in dropped],
        order=[dict(sim=final[k]["check"]["sim"], t=final[k]["t"], rep_t=final[k].get("rep_t"), moments=final[k].get("moments"),
                    file=str(final[k]["refined"]), points=points[k], rejects=rejects[k], group=final[k].get("group"),
                    source=final[k].get("from")) for k in order]))
    finish_song(d, s, read_json(res), cands=cands, final=final, order=order, points=points, rejects=rejects,
                eyes=eyes, winner=win)
    return i, f"选中 {win['t']:.1f}s（{win.get('group')}）"


# ------------------------------------------------------------------ 执行

def execute(rid):
    """逐首：召回（低优先级进程池）完成后立刻交给排名线程；已完成的歌跳过，可反复调用接着跑。"""
    d = run_dir(rid)
    songs = read_json(d / "songs.json")
    todo = [i for i, s in enumerate(songs) if not (song_dir(d, s) / "ab_new.jpg").is_file()]
    print(f"{rid}: {len(songs)} 首，待处理 {len(todo)} 首", flush=True)
    failed = []
    with ProcessPoolExecutor(RECALL_WORKERS, initializer=_low_priority) as recall, ThreadPoolExecutor(RANK_WORKERS) as rank:
        scans = {recall.submit(scan_song, rid, i): i for i in todo}
        ranks = {}
        for f in as_completed(scans):
            i = scans[f]
            try:
                print(f"[{songs[i]['title']}] {f.result()[1]}", flush=True)
            except Exception as e:  # noqa: BLE001
                failed.append((i, f"召回 {type(e).__name__}: {str(e)[:120]}"))
                continue
            ranks[rank.submit(rank_song, rid, i)] = i
        for f in as_completed(ranks):
            i = ranks[f]
            try:
                print(f"[{songs[i]['title']}] {f.result()[1]}", flush=True)
            except Exception as e:  # noqa: BLE001
                failed.append((i, f"排名 {type(e).__name__}: {str(e)[:120]}"))
    for slug in {s["slug"] for s in songs}:
        shutil.rmtree(d / slug / "_neighbour", ignore_errors=True)    # 借邻曲用的扫描帧
    done = rebuild_index(rid)
    print(f"完成 {done}/{len(songs)}", flush=True)
    for i, why in failed:
        print(f"失败 {songs[i]['title']}: {why}", flush=True)
    return failed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="新建一次对比并执行")
    r.add_argument("--concert", action="append", required=True, help="场次 slug，可重复")
    r.add_argument("--limit", type=int, help="只对比随机抽到的 N 首")
    r.add_argument("--song", action="append", help="只对比这些歌（按歌名，可重复），用于复测")
    r.add_argument("--note", help="备注，默认写算法说明")
    r.add_argument("--name", help="侧边栏显示的名字，例如 时代巡演洛杉矶；不填就显示歌手和场次")
    sub.add_parser("list", help="列出所有对比")
    x = sub.add_parser("reindex", help="重建汇总 index.json，并清掉已完成歌曲的中间截帧")
    x.add_argument("id")
    z = sub.add_parser("resume", help="接着跑没完成的歌")
    z.add_argument("id")
    args = ap.parse_args(argv)
    if args.cmd == "list":
        for x in list_runs():
            print(x["id"], f"{x['done']}/{x['total']}", " · ".join(x["shows"][:3]))
        return 0
    if args.cmd == "reindex":
        d = run_dir(args.id)
        print("汇总", rebuild_index(args.id), "首")
        for s in read_json(d / "songs.json", []):
            if (song_dir(d, s) / "ab_new.jpg").is_file():
                clean_song(song_dir(d, s))
        for slug in {s["slug"] for s in read_json(d / "songs.json", [])}:
            shutil.rmtree(d / slug / "_neighbour", ignore_errors=True)
        return 0
    rid = create_run(args.concert, args.limit, args.note, args.name, args.song) if args.cmd == "run" else args.id
    return 1 if execute(rid) else 0


if __name__ == "__main__":
    sys.exit(main())
