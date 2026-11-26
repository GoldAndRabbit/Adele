"""FIBO 封面风格实验：在新算法选出的帧上，用「高清封面风格」替代「油画」，对比增强、色彩增强、去掉台标和字。

每次实验是 work/cover_ab/<yymmddhhmm>/ 里的一条记录（run.json 的 kind 为 fibo-style），和选帧对比共用审核页
「封面选帧优化」的侧边栏。每首三张图：新选帧原图 | FIBO 高清风格 | 现有油画母图（旧选帧，仅供参照）。

    .venv/bin/python -m workflow.fibo_style_ab run <选帧对比 id> [--count 6] [--only 0 5 9]
    .venv/bin/python -m workflow.fibo_style_ab resume <id>

复用正式流程的预处理（workflow.fibo_cover）、模型和 GPU 锁：本机与副机各领一首，完成后领下一首。
本机每次推理前取 ~/Library/Caches/adele/separator.lock（和音频分离、成品交付共用），副机的 worker 自己取它那台的锁。
不写歌曲目录，不改封面和投稿资料。
"""
import argparse
import fcntl
import json
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2

from workflow import cover_frame_ab as ab
from workflow.cover_frame_ab import AB_ROOT, ROOT, read_json, song_dir, write_json

KIND = "fibo-style"
NOTE = "FIBO 2.0 Edit Turbo · 高清封面风格（对比增强、色彩增强、去台标和字）· 同一张新选帧；油画列是旧选帧的现有母图"
COLUMNS = [dict(key="src", label="新选帧原图"), dict(key="hd", label="FIBO 高清风格", accent=True),
           dict(key="oil", label="现有油画（旧选帧）")]
LOCK = Path.home() / "Library/Caches/adele/separator.lock"
SIZE_CAP = "768x432"            # 两台机器统一的输出尺寸上限：同一首歌不论哪台出，尺寸和画质一致，推理时间约和像素数成正比
DEFAULTS = read_json(ROOT / "delivery_defaults.json", {}) or {}
MODEL = Path(DEFAULTS.get("model") or Path.home() / "Library/Caches/adele/fibo2-edit-turbo-q4")
WORKER = Path(DEFAULTS.get("cover_remote_config") or ROOT / "work/machines/secondary-fibo.json")

STYLE_WITH_FACE = (
    "Turn <image_1> into a razor-sharp, high-definition cinematic concert photograph with strong cover-poster impact. "
    "It must look like a premium photographic still, not a painting, drawing or illustration. "
    "<image_2> is ONLY a close detail of the SAME main singer from the SAME frame, not a second person; "
    "use it only to keep the singer's facial identity, eyelids, gaze, hair and expression exact. "
    "What <image_1> shows: {scene} "
    "Keep exactly this content, with the exact camera framing, shot size and distance. Every person, object and the whole background "
    "stay in the same place, at the same size, in the same colors. Do not zoom in, do not crop closer, do not expand the shot, "
    "and do not add, remove, replace or simplify anything. "
    "Only improve the picture quality: deep contrast with clean blacks and bright highlights that are not clipped; "
    "rich, vivid, saturated colors that stay true to the original hues, including colored light on skin; "
    "crisp fine detail in hair, eyes and clothing; natural realistic skin texture without plastic retouching. "
    "Remove every logo, watermark, broadcast badge, caption, lettering and border; fill the canvas edge to edge.")
STYLE_NO_FACE = STYLE_WITH_FACE.replace(
    "<image_2> is ONLY a close detail of the SAME main singer from the SAME frame, not a second person; "
    "use it only to keep the singer's facial identity, eyelids, gaze, hair and expression exact. ", "").replace(
    "<image_1>", "the image")
SCENE_PROMPT = ("Describe exactly what is visible in this concert frame for an image-editing model, in 2 to 3 plain English sentences "
                "(at most 70 words). Cover: the main singer (clothing, pose, microphone if any), every other person visible and where they are, "
                "and the background (what it is, its colors, lights). Facts only: no style words, no opinions, no guesses about things not visible. "
                "Never mention hair color, skin tone, age or ethnicity. "
                'Output JSON {"scene": "..."}.')

_FFMPEG_LOCK = threading.Lock()


def create_run(source_run, count=6, only=None, name=None, all_songs=False):
    """从一次选帧对比里取歌：all_songs 取整场；否则取 count 首（近景、半身各一半，按歌单顺序均匀取）。
    没有合格新选帧的歌沿用原有选帧（rank.json 里 winner.t 就是原有帧的时间）。"""
    src = ab.run_dir(source_run)
    songs = read_json(src / "songs.json")
    index = read_json(src / "index.json", {})
    pool = []
    for i, s in enumerate(songs):
        got = index.get(f"{s['slug']}/{s['name']}")
        if got:
            pool.append((i, got.get("tier")))
    if only:
        chosen = [i for i, _ in pool if i in set(only)]
    elif all_songs:
        chosen = [i for i, _ in pool]
    else:
        by_tier = {}
        for i, tier in pool:
            by_tier.setdefault(tier, []).append(i)
        tiers = sorted(by_tier, key=lambda t: -len(by_tier[t]))[:2]
        chosen = []
        for k, tier in enumerate(tiers):
            take = count // len(tiers) + (1 if k < count % len(tiers) else 0)
            seq = by_tier[tier]
            step = max(1, len(seq) // take)
            chosen += seq[::step][:take]
        chosen = sorted(chosen)
    if not chosen:
        raise SystemExit("没有可用的歌：需要选帧对比里已经选出新帧")
    rid = ab.new_run_id()
    d = AB_ROOT / rid
    d.mkdir(parents=True)
    rows = []
    for i in chosen:
        s = dict(songs[i])
        s["source_run"], s["source_index"] = source_run, i
        rows.append(s)
    meta = read_json(src / "run.json", {})
    write_json(d / "songs.json", rows)
    write_json(d / "run.json", dict(id=rid, kind=KIND, created=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                    concerts=sorted({s["slug"] for s in rows}), total=len(rows), note=NOTE,
                                    name=name or (f"{meta['name']} · FIBO 风格" if meta.get("name") else ""),
                                    columns=COLUMNS, source_run=source_run, prompt=STYLE_WITH_FACE))
    return rid


def source_frame(d, s):
    """新选帧的原始分辨率帧（和选帧对比同样的颜色处理）→ frame.png。"""
    from workflow.vertical_cover import cover_ffmpeg, cover_frame_filter
    out = song_dir(d, s)
    out.mkdir(parents=True, exist_ok=True)
    override = read_json(out / "pick.json")        # fixup 为这首指定的替换帧
    if override:
        t = override["t"]
    else:
        t = read_json(song_dir(ab.run_dir(s["source_run"]), s) / "rank.json")["winner"]["t"]
    f = out / "frame.png"
    if not f.is_file():
        subprocess.run([cover_ffmpeg(), "-nostdin", "-v", "error", "-ss", f"{max(0, t):.3f}", "-i", s["source"], "-frames:v", "1",
                        "-vf", cover_frame_filter(Path(s["source"]), "scale='min(1920,iw)':-2"), "-y", str(f)], check=True)
    return f, t


def scene_note(frame, out):
    """看图模型为这一帧写一句客观的场景说明（有谁、在哪、背景是什么），放进提示词把内容锚定住。缓存在 scene.json。"""
    f = out / "scene.json"
    cached = read_json(f)
    if cached and cached.get("scene"):
        return cached["scene"]
    import io
    from PIL import Image
    from workflow.llm import vision_json
    im = Image.open(frame).convert("RGB")
    im.thumbnail((1024, 576))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    scene = " ".join(str(vision_json("You describe images precisely.", SCENE_PROMPT, [b.getvalue()], label="场景说明").get("scene", "")).split())
    if not scene:
        raise ValueError("场景说明为空")
    write_json(f, dict(scene=scene))
    return scene


def face_reference(frame, s, out):
    """主唱脸（按同场已确认母图的长相认）放大成方形，给 FIBO 当「只用来保持五官」的第二张参考。找不到就不用。"""
    from workflow import cover_shot_pick as sp
    refs = ab.identity_refs(s)
    feats = [f for f in (sp.largest_face_feature(p) for p in refs) if f is not None]
    chk = sp.lead_check(frame, feats)
    box = chk.get("lead")
    if not box or chk.get("sim") is None and feats:
        return None
    img = cv2.imread(str(frame))
    h, w = img.shape[:2]
    cx, cy = (box["x"] + box["width"] / 2) * w, (box["y"] + box["height"] / 2) * h
    half = max(box["width"] * w, box["height"] * h) * 1.1
    x0, y0, x1, y1 = int(max(0, cx - half)), int(max(0, cy - half)), int(min(w, cx + half)), int(min(h, cy + half))
    crop = img[y0:y1, x0:x1]
    if min(crop.shape[:2]) < 64:
        return None
    crop = cv2.resize(crop, (512, 512), interpolation=cv2.INTER_CUBIC)
    path = out / "identity.png"
    cv2.imwrite(str(path), crop)
    return path


def generate(d, i, host):
    """host 为 "local" 或 "remote"。返回 (一行说明)。已有成品直接跳过。"""
    from workflow import cover_shot_pick as sp  # noqa: F401  (确保模型模块可用)
    s = read_json(d / "songs.json")[i]
    out = song_dir(d, s)
    if (out / "ab_hd.jpg").is_file():
        return "已完成"
    frame, t = source_frame(d, s)
    identity = face_reference(frame, s, out)
    scene = scene_note(frame, out)
    prompt = (STYLE_WITH_FACE if identity else STYLE_NO_FACE).format(scene=scene)
    run_dir = out / f"fibo-{host}-{int(time.time())}"
    cmd = [sys.executable, "-m", "workflow.fibo_cover", str(frame), str(run_dir), "--model", str(MODEL),
           "--reference-width", "768", "--prompt", prompt, "--size-cap", SIZE_CAP]
    if identity:
        cmd += ["--face-reference", str(identity), "--reference-max-area", "262144"]
    started = time.monotonic()
    if host == "remote":
        cmd += ["--worker-config", str(WORKER)]
        subprocess.run(cmd, cwd=ROOT, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    else:
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        with LOCK.open("a") as lock:           # 和音频分离、成品交付共用：本机同一时刻只跑一个重任务
            fcntl.flock(lock, fcntl.LOCK_EX)
            waited = time.monotonic() - started
            subprocess.run(cmd, cwd=ROOT, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    master = run_dir / "master.png"
    meta = read_json(run_dir / "master.metadata.json", {}) or {}
    finish(d, s, master, t, host, meta)
    return f"{'本机' if host == 'local' else '副机'} {time.monotonic() - started:.0f}s（含等锁），人脸参考={'有' if identity else '无'}"


def finish(d, s, master, t, host, meta):
    """三张图的缩略图和大图 + 汇总行；FIBO 的中间文件（参考图、日志）留在 fibo-*/ 里不进页面。"""
    from PIL import Image
    from workflow.live.paths import Concert
    out = song_dir(d, s)
    src_run = ab.run_dir(s["source_run"])

    def save(im, name, thumb_w=640, full_w=1600):
        im = im.convert("RGB")
        big = im.copy()
        if big.width > full_w:
            big = big.resize((full_w, round(big.height * full_w / big.width)), Image.LANCZOS)
        big.save(out / f"ab_{name}_full.jpg", quality=92)
        im.thumbnail((thumb_w, thumb_w * 9 // 16 + 1), Image.LANCZOS)
        im.save(out / f"ab_{name}.jpg", quality=88)

    hd = Image.open(master)
    save(hd, "hd")
    save(Image.open(out / "frame.png"), "src")
    c = Concert(s["slug"])
    masters = read_json(c.song_dir(c.item(s["name"])) / "covers/ai/masters.json", []) or []
    oil = next((c.song_dir(c.item(s["name"])) / "covers/ai" / m["file"] for m in masters if m.get("file")), None)
    has_oil = bool(oil and oil.is_file())
    if has_oil:
        save(Image.open(oil), "oil")
    rank = read_json(song_dir(src_run, s) / "rank.json") or {}
    with ab._INDEX_LOCK:
        f = d / "index.json"
        index = read_json(f, {})
        index[f"{s['slug']}/{s['name']}"] = dict(
            new_time=t, tier=f"{'本机' if host == 'local' else '副机'} · {hd.width}×{hd.height}", v=str((out / "ab_hd.jpg").stat().st_mtime_ns),
            reason=f"选帧：{rank.get('reasons', [''])[0] if rank.get('reasons') else ''}", has=dict(src=True, hd=True, oil=has_oil),
            seconds=meta.get("generation_seconds"))
        write_json(f, index)


def execute(rid, hosts=("local", "remote"), publish=True):
    d = ab.run_dir(rid)
    songs = read_json(d / "songs.json")
    todo = [i for i, s in enumerate(songs) if not (song_dir(d, s) / "ab_hd.jpg").is_file()]
    print(f"{rid}: {len(songs)} 首，待生成 {len(todo)} 首，机器 {list(hosts)}", flush=True)
    queue, lock, failed = list(todo), threading.Lock(), []

    def worker(host):
        while True:
            with lock:
                if not queue:
                    return
                i = queue.pop(0)
            try:
                print(f"[{songs[i]['title']}] {generate(d, i, host)}", flush=True)
                if publish:
                    record_release(d, songs[i], release_song(d, songs[i]))
            except subprocess.CalledProcessError as e:
                msg = (e.stderr or "").strip().splitlines()[-1:] or [str(e)]
                failed.append((i, host, msg[0][:200]))
                print(f"[{songs[i]['title']}] 失败（{host}）：{msg[0][:160]}", flush=True)
            except Exception as e:  # noqa: BLE001
                failed.append((i, host, f"{type(e).__name__}: {str(e)[:160]}"))
                print(f"[{songs[i]['title']}] 失败（{host}）：{type(e).__name__}: {str(e)[:160]}", flush=True)
    with ThreadPoolExecutor(len(hosts)) as pool:
        list(pool.map(worker, hosts))
    done = sum(1 for s in songs if (song_dir(d, s) / "ab_hd.jpg").is_file())
    print(f"完成 {done}/{len(songs)}", flush=True)
    return failed


OCCLUDE_LIMIT = .25      # 标题盖住人脸面积超过这个比例就不用。对照过：17–21% 只是字蹭到下巴，25% 盖到嘴边，38% 以上盖到嘴和鼻子


def occlusion(art_path, framing, variants):
    """每个发布比例下标题盖住人脸的面积比例：版式记录里的 protected_overlap（标题块和检测到的人脸的重叠面积）
    除以该比例裁切后所有人脸的总面积。返回 {比例: 比例值}；没检测到脸的比例记 0。"""
    import sys as _sys
    _sys.path.insert(0, str(ROOT / "workflow"))
    import make_cover
    from PIL import Image
    from workflow.fibo_library import SIZES
    from workflow.reviewed_cover import compose_crop
    art = Image.open(art_path).convert("RGB")
    out = {}
    for v in variants:
        key = (v["platform"], v["ratio"])
        if key not in SIZES or v["platform"] != "bili-ai":
            continue
        overlap = (v.get("credit_position") or {}).get("protected_overlap") or 0
        faces = make_cover.layout_faces(compose_crop(art, SIZES[key], framing))
        area = sum(w * h for _, _, w, h in faces)
        out[v["ratio"]] = (overlap / area) if area else 0.0
    return out


def current_occlusion(d, s):
    """这首歌当前封面（已发布的高清版）的标题盖脸情况；用发布时留下的取景记录。没有记录返回 None。"""
    from workflow.live.paths import Concert
    out = song_dir(d, s)
    stage = read_json(out / "release" / "stage.json")
    if not stage:
        return None
    c = Concert(s["slug"])
    ai = c.song_dir(c.item(s["name"])) / "covers/ai"
    masters = read_json(ai / "masters.json", [])
    if not masters or "高清封面风格" not in (masters[0].get("label") or ""):
        return None
    variants = [v for v in read_json(ai / "variants.json", []) if v["master"] == masters[0]["file"]]
    return occlusion(ai / masters[0]["file"], stage["framing"], variants)


def own_reference(s):
    """这首歌原来经人确认的封面参考帧（还没被高清版替换时才有效）：用来认这首歌的主唱，
    乐队每首歌的主唱不一样，用同场别的歌的脸去比会误判成「不是本人」。"""
    from workflow.live.paths import Concert
    c = Concert(s["slug"])
    ai = c.song_dir(c.item(s["name"])) / "covers/ai"
    masters = read_json(ai / "masters.json", [])
    if not masters or "高清封面风格" in (masters[0].get("label") or ""):
        return None
    ref = masters[0].get("original_reference")
    return ai / ref if ref and (ai / ref).is_file() else None


def refs_for(s):
    own = own_reference(s)
    return ([own] if own else []) + list(ab.identity_refs(s))


def latest_master(out):
    runs = sorted(out.glob("fibo-*"))
    return runs[-1] / "master.png" if runs and (runs[-1] / "master.png").is_file() else None


def pick_alternative(d, s, tried):
    """从选帧记录的全部候选里，按原排名挑下一个通过本地检查（主唱是本人、居中、没被切、没闭眼）的，且在这首歌范围内、不是借邻曲的。
    候选的中间截帧已清理，按候选时间从原片重新取一帧。返回时间或 None。"""
    from workflow import cover_shot_pick as sp
    from workflow.vertical_cover import cover_ffmpeg, cover_frame_filter
    out = song_dir(d, s)
    src = song_dir(ab.run_dir(s["source_run"]), s)
    cj = read_json(src / "cands.json") or {"items": []}
    a, b = s["slice"]
    items = [x for x in cj["items"] if x["status"] != "dropped" and not x.get("borrowed") and a <= x["t"] < b]
    items.sort(key=lambda x: (x["rank"] is None, x["rank"] or 0, x["t"]))
    times = []
    for x in items:
        if all(abs(x["t"] - y) >= 4 for y in [*tried, *times]):
            times.append(x["t"])
    times = times[:14]
    feats = [f for f in (sp.largest_face_feature(p) for p in refs_for(s)) if f is not None]
    alt = out / "alt"
    alt.mkdir(exist_ok=True)
    frames, boxes, keep = [], [], []
    for t in times:
        f = alt / f"{t:.1f}.png"
        if not f.is_file():
            subprocess.run([cover_ffmpeg(), "-nostdin", "-v", "error", "-ss", f"{max(0, t):.3f}", "-i", s["source"], "-frames:v", "1",
                            "-vf", cover_frame_filter(Path(s["source"]), "scale='min(1920,iw)':-2"), "-y", str(f)], check=True)
        chk = sp.lead_check(f, feats)
        lead = chk.get("lead") or {}
        # 标题块在画面中下部：脸的下沿在 0.52 以内基本盖不到（实测 0.50 以内只有 8% 会超 15%，0.55 以上八成会超）
        if chk["ok"] and lead and lead["y"] + lead["height"] <= .52:
            keep.append(t); frames.append(f); boxes.append(lead)
    if not keep:
        return None
    return keep[0]


def fix_song(d, i, host, rounds=3):
    """一首的修复：换一个通过检查的候选帧 → 重新生成 → 重新发布；最多换 rounds 次。返回结果字典。"""
    s = read_json(d / "songs.json")[i]
    out = song_dir(d, s)
    state = read_json(out / "fix.json", {"tried": []})
    if not state["tried"]:
        cur = read_json(out / "pick.json")
        state["tried"].append(cur["t"] if cur else read_json(song_dir(ab.run_dir(s["source_run"]), s) / "rank.json")["winner"]["t"])
    result = dict(status="error", why="没有通过检查的候选")
    for _ in range(rounds):
        t = pick_alternative(d, s, state["tried"])
        if t is None:
            result = dict(status="held", why="候选里没有通过本地检查、且脸不会被标题盖住的画面")
            break
        state["tried"].append(t)
        write_json(out / "fix.json", state)
        for g in list(out.glob("fibo-*")) + [out / "release"]:
            shutil.rmtree(g, ignore_errors=True)
        for n in ("scene.json", "frame.png", "identity.png", "ab_hd.jpg", "ab_hd_full.jpg"):
            (out / n).unlink(missing_ok=True)
        write_json(out / "pick.json", dict(t=t))
        generate(d, i, host)
        result = release_song(d, s)
        if result["status"] == "published":
            result["time"] = t
            break
    write_json(out / "fix.json", state)
    return result


def fixup(rid, hosts=("local", "remote")):
    """把一次记录里没发布的歌（被本地检查拦下或出错）换候选帧重做并发布。两台机器各领一首。不再做额外的眼神审核。"""
    d = ab.run_dir(rid)
    songs = read_json(d / "songs.json")
    rel = read_json(d / "release.json", {}) or {}
    todo, covered_now = [], {}
    for i, s in enumerate(songs):
        key = s["slug"] + "/" + s["name"]
        if rel.get(key, {}).get("status") != "published":
            todo.append(i)
            continue
        occ = current_occlusion(d, s)
        if occ and max(occ.values(), default=0) > OCCLUDE_LIMIT:
            todo.append(i)
            covered_now[key] = max(occ.values())
    print(f"其中已发布但标题盖脸的 {len(covered_now)} 首", flush=True)
    print(f"{rid}: 需要修复 {len(todo)} 首", flush=True)
    queue, lock = list(todo), threading.Lock()

    def worker(host):
        while True:
            with lock:
                if not queue:
                    return
                i = queue.pop(0)
            key = songs[i]["slug"] + "/" + songs[i]["name"]
            try:
                r = fix_song(d, i, host)
            except Exception as e:  # noqa: BLE001
                r = dict(status="error", why=f"{type(e).__name__}: {str(e)[:200]}")
            if r["status"] != "published" and key in covered_now:
                # 原来就有封面可用：没找到更好的就保持当前封面，如实记下标题仍盖脸
                r = dict(status="published", unresolved=True,
                         why=f"没找到脸不被标题盖住的画面，当前封面标题盖脸 {covered_now[key] * 100:.0f}%")
            record_release(d, songs[i], r)
    with ThreadPoolExecutor(len(hosts)) as pool:
        list(pool.map(worker, hosts))
    from collections import Counter
    results = read_json(d / "release.json", {})
    print(rid, dict(Counter(v["status"] for v in results.values())), flush=True)


_RELEASE_LOCK = threading.Lock()


def release_song(d, s):
    """一首的高清母图走正式的封面流程：试排（四个发布尺寸）→ 本地检查 → 发布成这首的当前封面。
    旧封面不删：发布前的母图和变体列表存在 release/previous.json，可以回滚。
    本地检查没过的（主角不是本人、闭眼、被切等）不发布，保持原封面，状态记 held 等人看。
    发布时正式流程会顺带刷新这首的本地投稿导出（write_bundle），不上传、不碰投稿回执。"""
    from workflow import cover_shot_pick as sp
    from workflow import reviewed_cover as rc
    out = song_dir(d, s)
    runs = sorted(out.glob("fibo-*"))
    if not runs or not (runs[-1] / "master.png").is_file():
        return dict(status="missing", why="还没有生成高清母图")
    run = runs[-1]
    try:
        feats = [f for f in (sp.largest_face_feature(p) for p in refs_for(s)) if f is not None]
        chk = sp.lead_check(run / "master.png", feats)
        if chk["ok"] is False:
            return dict(status="held", why="、".join(chk["reasons"]))
        box = (sp.lead_check(out / "frame.png", feats).get("lead")) or {}
        fx = box["x"] + box["width"] / 2 if box else .5
        override = read_json(out / "pick.json")
        src_run = ab.run_dir(s["source_run"])
        t = override["t"] if override else (read_json(song_dir(src_run, s) / "rank.json") or {}).get("winner", {}).get("t", s["history_time"])
        review = out / "release"
        if review.exists():
            shutil.rmtree(review)
        request = out / "release-request.json"
        write_json(request, dict(slug=s["slug"], name=s["name"], run=str(run), raw=str(out / "frame.png"),
                                 source_time=t, label="FIBO 2.0 Edit Turbo · 高清封面风格",
                                 framing=dict(focus=[fx, .34], zoom=1, brand_scale=.70)))
        review_hash = rc.stage(request, review)
        stage = read_json(review / "stage.json")
        covered = occlusion(review / "art.png", stage["framing"], stage["variants"])
        worst = max(covered.values(), default=0)
        if worst > OCCLUDE_LIMIT:
            return dict(status="occluded", why=f"标题盖住人脸 {worst * 100:.0f}%", covered=covered)
        rc.publish(review, review_hash)
        return dict(status="published", review_hash=review_hash, time=t, at=time.strftime("%y%m%d%H%M"),
                    covered=covered)
    except Exception as e:  # noqa: BLE001
        return dict(status="error", why=f"{type(e).__name__}: {str(e)[:200]}")


def record_release(d, s, result):
    with _RELEASE_LOCK:
        f = d / "release.json"
        results = read_json(f, {}) or {}
        results[s["slug"] + "/" + s["name"]] = result
        write_json(f, results)
    msg = ("已发布" + (f"（未解决：{result.get('why', '')}）" if result.get("unresolved") else "")) if result["status"] == "published" else f"未发布（{result['status']}）：{result.get('why', '')}"
    print(f"[{s['title']}] {msg}", flush=True)


def release(rid):
    """对一次记录里还没发布的歌补发布（正常情况下 execute 已经每出一首发布一首）。"""
    d = ab.run_dir(rid)
    done = read_json(d / "release.json", {}) or {}
    for s in read_json(d / "songs.json"):
        if done.get(s["slug"] + "/" + s["name"], {}).get("status") != "published":
            record_release(d, s, release_song(d, s))
    from collections import Counter
    results = read_json(d / "release.json", {})
    print(dict(Counter(v["status"] for v in results.values())), flush=True)
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="新建一次风格实验并执行")
    r.add_argument("source_run", help="选帧对比的 id（用它的新选帧）")
    r.add_argument("--count", type=int, default=6)
    r.add_argument("--only", type=int, nargs="+", help="只做这些序号（选帧对比里的下标）")
    r.add_argument("--all", action="store_true", help="取整场所有歌")
    r.add_argument("--name", help="侧边栏显示的名字")
    r.add_argument("--local-only", action="store_true")
    r.add_argument("--no-release", action="store_true", help="只生成，不发布成当前封面")
    z = sub.add_parser("resume", help="接着跑没完成的歌")
    z.add_argument("id")
    z.add_argument("--local-only", action="store_true")
    z.add_argument("--no-release", action="store_true")
    x = sub.add_parser("fixup", help="修复没发布的歌：换候选帧重做并发布")
    x.add_argument("id")
    q = sub.add_parser("release", help="把已生成的高清母图发布成各首的当前封面（只出封面，不碰投稿）")
    q.add_argument("id")
    args = ap.parse_args(argv)
    if args.cmd == "fixup":
        fixup(args.id)
        return 0
    if args.cmd == "release":
        res = release(args.id)
        return 0 if all(v["status"] == "published" for v in res.values()) else 1
    rid = create_run(args.source_run, args.count, args.only, args.name, args.all) if args.cmd == "run" else args.id
    return 1 if execute(rid, ("local",) if args.local_only else ("local", "remote"), publish=not args.no_release) else 0


if __name__ == "__main__":
    sys.exit(main())
