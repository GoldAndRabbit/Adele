# -*- coding: utf-8 -*-
"""
整场切分的信号层（方案见 docs/design/song_segmentation.md「信号层」），每场算一次、缓存：

  vocals.wav       整场人声：按 10 分钟一段分离再接起来（一次只开一个分离进程，不并行）
  asr_words.json   整场识别词流：在人声轨上按停顿切成 ~12 s、互不重叠的小段送 Qwen 识别，
                   每段的词只摊到这段里「有人声」的时间上（不是整段平均摊），时间误差在一段之内

    .venv/bin/python -m workflow.live.signals <场次> [<场次> ...]   # 准备人声（本机 + 副机）和词流（已有就跳过）
"""

import subprocess
import sys
from pathlib import Path

import numpy as np

from .paths import ROOT, SEP_PY, Concert, read_json, write_json

SEP_CHUNK = 600.0          # 人声分离每段长度（秒）：整场一次进内存太大
ASR_LEN = 12.0             # 识别小段的目标长度
ASR_SLACK = 4.0            # 在目标长度 ± 这么多秒里找人声最弱的点切
ASR_FORMAT = "vad"         # asr_words.json 的切段方式；旧缓存（30 s 重叠段、整段平均摊时间）没有这个标记，要重算


def worker_hosts():
    """本机 + delivery_defaults.json 里的副机（连不上就只用本机）。"""
    hosts = ["local"]
    worker = read_json(ROOT / "delivery_defaults.json", {}).get("worker") or {}
    if worker.get("remote"):
        key = Path(worker.get("key") or "~/.ssh/adele_render_worker").expanduser()
        ok = subprocess.run(["ssh", "-i", str(key), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                             worker["remote"], "true"], capture_output=True).returncode == 0
        if ok:
            hosts.append((worker["remote"], key))
        else:
            print(f"⚠ 副机 {worker['remote']} 连不上，只用本机分离")
    return hosts


def separate(src, out, host):
    """分离一段：本机直接跑；副机把音频同步过去、在副机的分离环境里跑、再取回来。"""
    tmp = out.with_suffix(".part.wav")
    if host == "local":
        subprocess.run([str(SEP_PY), str(ROOT / "workflow/separate_roformer.py"), str(src), "-o", str(tmp)],
                       check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
    else:
        import shlex
        import uuid
        remote, key = host
        ssh = ["ssh", "-i", str(key), "-o", "BatchMode=yes"]
        base = "Library/Caches/adele/subtitle-worker"
        job = f"{base}/jobs/{uuid.uuid4().hex}"
        run = lambda cmd: subprocess.run([*ssh, remote, cmd], check=True, stdout=subprocess.DEVNULL)
        rsync = lambda a, b: subprocess.run(["rsync", "-a", "--partial", "-e", shlex.join(ssh), str(a), str(b)], check=True)
        run(f"mkdir -p {job} {base}/workflow")
        rsync(ROOT / "workflow/separate_roformer.py", f"{remote}:{base}/workflow/")
        rsync(src, f"{remote}:{job}/in.flac")
        run("export PATH=/opt/homebrew/bin:$PATH; " + shlex.join(
            [f"{base}/venv/bin/python", f"{base}/workflow/separate_roformer.py", f"{job}/in.flac",
             "-o", f"{job}/vocals.wav", "--device", "mps"]))
        rsync(f"{remote}:{job}/vocals.wav", tmp)
        run(f"rm -rf {job}")
    tmp.replace(out)


def separate_all(concerts, hosts=None):
    """几场的人声分离：每场切成 SEP_CHUNK 一段，本机和副机从同一个队列里取段（每台一次一段），全部完成后各场拼起来。"""
    import queue
    import threading
    import soundfile as sf
    hosts = hosts or worker_hosts()
    todo, jobs = [c for c in concerts if not (c.vocals.is_file() and c.vocals.stat().st_size)], queue.Queue()
    plan = {}
    for c in todo:
        work = c.dir / "signals" / "sep"
        work.mkdir(parents=True, exist_ok=True)
        dur = sf.info(str(c.audio)).duration
        plan[c.slug] = [work / f"{i:03d}.wav" for i in range(int(np.ceil(dur / SEP_CHUNK)))]
        for i, out in enumerate(plan[c.slug]):
            if not (out.is_file() and out.stat().st_size):
                jobs.put((c, i, out))
    total, errors = jobs.qsize(), []
    print(f"人声分离：{len(todo)} 场，{total} 段待做，机器：{', '.join(h if h == 'local' else h[0] for h in hosts)}", flush=True)

    def worker(host):
        name = "本机" if host == "local" else "副机"
        while True:
            try:
                c, i, out = jobs.get_nowait()
            except queue.Empty:
                return
            src = out.with_name(f"{i:03d}.{'local' if host == 'local' else 'remote'}.flac")
            try:
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{i * SEP_CHUNK:.3f}",
                                "-t", f"{SEP_CHUNK:.3f}", "-i", str(c.audio), "-ac", "2", "-c:a", "flac", str(src)], check=True)
                separate(src, out, host)
                print(f"  {name} 完成 {c.slug} 第 {i + 1}/{len(plan[c.slug])} 段（剩 {jobs.qsize()} 段）", flush=True)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{name} {c.slug} 第 {i + 1} 段：{e}")
                print("  ⚠ " + errors[-1], flush=True)
                if host != "local":
                    jobs.put((c, i, out))   # 副机出错交回队列给本机，副机不再接活
                    return
            finally:
                src.unlink(missing_ok=True)
    threads = [threading.Thread(target=worker, args=(h,)) for h in hosts]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for c in todo:
        parts = plan[c.slug]
        if not all(p.is_file() and p.stat().st_size for p in parts):
            raise RuntimeError(f"{c.slug} 人声分离没做完：" + "；".join(errors))
        lst = parts[0].parent / "list.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in parts))
        part = c.vocals.with_suffix(".part.wav")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-c", "copy", str(part)], check=True)
        if abs(sf.info(str(part)).duration - sf.info(str(c.audio)).duration) > 1.0:
            raise RuntimeError(f"{c.slug} 拼出来的人声时长和原音频对不上")
        part.replace(c.vocals)
        import shutil
        shutil.rmtree(parts[0].parent)
        print(f"写入 {c.vocals}", flush=True)


def ensure_vocals(c):
    """整场人声 c.vocals；没有就分段分离（本机 + 副机）再拼起来。每段结果留在 signals/sep/，中断后接着跑。"""
    if not (c.vocals.is_file() and c.vocals.stat().st_size):
        separate_all([c])
    return c.vocals


def cut_points(rms, hop, length):
    """在人声响度最弱的地方切：每段目标 ASR_LEN 秒，在 ± ASR_SLACK 秒里挑最弱的一帧。"""
    n = len(rms)
    cuts, k = [0], 0
    step, slack = int(ASR_LEN / hop), int(ASR_SLACK / hop)
    while k + step + slack < n:
        lo, hi = k + step - slack, k + step + slack
        k = lo + int(np.argmin(rms[lo:hi]))
        cuts.append(k)
    cuts.append(n)
    return [(a * hop, min(b * hop, length)) for a, b in zip(cuts, cuts[1:]) if b > a]


def spread(text, t0, t1, voiced, hop):
    """一段识别文字的词按顺序摊到 [t0, t1) 里有人声的帧上；整段都没人声就平均摊。"""
    from .segment import norm
    ws = norm(text).split()
    if not ws:
        return []
    a, b = int(t0 / hop), max(int(t0 / hop) + 1, int(t1 / hop))
    frames = np.where(voiced[a:b])[0] + a
    if len(frames) < len(ws):
        frames = np.arange(a, b)
    pos = frames[np.linspace(0, len(frames) - 1, len(ws)).round().astype(int)]
    return [(round(float(p * hop), 2), w) for p, w in zip(pos, ws)]


def asr_words(c):
    """整场词流 [(秒, 词)]。缓存 c.dir/asr_words.json：{"format": "vad", "words": [...]}。"""
    cache = c.dir / "asr_words.json"
    old = read_json(cache) if cache.exists() else None
    if isinstance(old, dict) and old.get("format") == ASR_FORMAT:
        return [tuple(x) for x in old["words"]]
    import os
    from concurrent.futures import ThreadPoolExecutor
    import librosa
    from openai import OpenAI
    sys.path.insert(0, str(ROOT / "workflow"))
    import llm
    from qwen_asr import ENDPOINT, SR, transcribe
    y, _ = librosa.load(str(ensure_vocals(c)), sr=SR, mono=True)
    hop = 0.1
    rms = librosa.amplitude_to_db(librosa.feature.rms(y=y, frame_length=int(SR * hop * 2), hop_length=int(SR * hop))[0])
    voiced = rms > np.percentile(rms, 40)
    chunks = cut_points(rms, hop, len(y) / SR)
    llm.load_env()
    client = OpenAI(base_url=ENDPOINT, api_key=os.environ["ALIYUN_BAILIAN_API_KEY"])
    print(f"整场识别：{len(chunks)} 段（不重叠，按人声停顿切）", flush=True)

    def one(span):
        t0, t1 = span
        if not voiced[int(t0 / hop):int(t1 / hop)].any():
            return span, ""
        return span, transcribe(client, y[int(t0 * SR):int(t1 * SR)], None) or ""
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(one, chunks))
    words = [w for (t0, t1), text in res for w in spread(text, t0, t1, voiced, hop)]
    write_json(cache, {"format": ASR_FORMAT, "chunks": [[round(a, 2), round(b, 2), t] for (a, b), t in res],
                       "words": words})
    return words


EVENT_MODEL = ROOT / "models" / "ast-audioset"   # MIT/ast-finetuned-audioset-10-10-0.4593（AudioSet 527 类）
EVENT_HOP, EVENT_WIN = 2.0, 4.0                  # 每 2 秒一个判断，看前后共 4 s（窗口正好首尾相接，不重复算）
EVENT_GROUPS = ("music", "speech", "cheer", "other")


def event_group_ids(id2label):
    """AudioSet 类别 -> 四组：音乐（Music 到 Scary music 的所有乐器 / 曲风 + 各种唱）、讲话、欢呼掌声、其他。"""
    name = {int(k): v for k, v in id2label.items()}
    by = {v: k for k, v in name.items()}
    music = set(range(by["Music"], by["Scary music"] + 1)) | set(range(by["Singing"], by["Humming"] + 1))
    speech = set(range(by["Speech"], by["Speech synthesizer"] + 1))
    cheer = {by[x] for x in ("Applause", "Cheering", "Clapping", "Crowd", "Whoop", "Yell", "Shout", "Screaming",
                             "Hubbub, speech noise, speech babble", "Children shouting")}
    return [music - cheer, speech - cheer, cheer]


def sound_events(c, ranges=None):
    """每秒的声音类别（每 EVENT_HOP 秒判一次再展开）：AudioSet 分类模型（AST）看前后 4 s，取得分最高的类，
    归到 音乐 / 讲话 / 欢呼 / 其他。不用响度阈值：这一秒「最像什么」就是什么。

    ranges = [(起, 止), ...] 只判断这些时间段（歌与歌之间的空档；歌词核心里本来就在唱，不用判），
    其余格子是 -1（没判）。已经判过的格子缓存在 signals/events.npz，下次只补没判的。
    返回 {"label": 每秒类别（0~3，-1 没判）, "prob": 每组最高的类概率}。"""
    cache = c.dir / "signals" / "events.npz"
    import soundfile as sf
    n = int(sf.info(str(c.audio)).duration)
    if cache.exists():
        z = np.load(cache)
        label, prob = z["label"], z["prob"]
        if len(label) != n:
            label, prob = label[:n], prob[:n]
            label = np.pad(label, (0, n - len(label)), constant_values=-1)
            prob = np.pad(prob, ((0, n - len(prob)), (0, 0)))
    else:
        label, prob = np.full(n, -1, np.int8), np.zeros((n, 3), np.float32)
    want = np.ones(n, bool) if ranges is None else np.zeros(n, bool)
    for t0, t1 in (ranges or []):
        want[max(0, int(t0)):min(n, int(np.ceil(t1)))] = True
    todo = np.where(want & (label < 0))[0]
    if len(todo) == 0:
        return {"label": label, "prob": prob}
    import librosa
    import torch
    from transformers import ASTFeatureExtractor, ASTForAudioClassification
    sr = 16000
    fe = ASTFeatureExtractor.from_pretrained(str(EVENT_MODEL))
    device = "mps" if torch.backends.mps.is_available() else "cpu"
    model = ASTForAudioClassification.from_pretrained(str(EVENT_MODEL)).eval().to(device)
    groups = event_group_ids(model.config.id2label)
    owner = np.full(model.config.num_labels, 3)
    for g, ids in enumerate(groups):
        owner[list(ids)] = g
    y, _ = librosa.load(str(c.audio), sr=sr, mono=True)
    half = int(EVENT_WIN / 2 * sr)
    step = int(EVENT_HOP)
    centres = sorted({int(t) // step * step for t in todo})   # 每 EVENT_HOP 秒一个判断点
    print(f"声音类别：{len(centres)} 个判断点（共 {n} 秒，只判空档；{device}）", flush=True)
    for k in range(0, len(centres), 32):
        cs = centres[k:k + 32]
        wins = [y[max(0, int((t + step / 2) * sr) - half):int((t + step / 2) * sr) + half] for t in cs]
        x = fe(wins, sampling_rate=sr, return_tensors="pt")["input_values"].to(device)
        with torch.no_grad():
            p = torch.sigmoid(model(x).logits).cpu().numpy()
        lab = owner[p.argmax(1)]
        for j, t in enumerate(cs):
            label[t:t + step] = lab[j]
            for g, ids in enumerate(groups):
                prob[t:t + step, g] = p[j, sorted(ids)].max()
        if (k // 32) % 20 == 0:
            print(f"  {k}/{len(centres)}", flush=True)
    cache.parent.mkdir(parents=True, exist_ok=True)
    np.savez(cache, label=label, prob=prob)
    return {"label": label, "prob": prob}


def main():
    """.venv/bin/python -m workflow.live.signals <场次> [<场次> ...] [--vocals-only]"""
    concerts = [Concert(s) for s in sys.argv[1:] if not s.startswith("--")]
    separate_all(concerts)
    if "--vocals-only" not in sys.argv:
        for c in concerts:
            if not c.captions.exists():
                print(f"{c.slug}：{len(asr_words(c))} 个词")


if __name__ == "__main__":
    main()
