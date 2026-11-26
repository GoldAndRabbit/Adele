# -*- coding: utf-8 -*-
"""
整场一起改边界（按音乐切分，workflow/live/music_edges.py）：不重跑对齐，把各首已有的字幕和翻译按整场时间重新分到新范围里。

    1) 各首的逐句结果、翻译（含注释）、观众合唱段从 reports/before_reslice 备份读（第一次用时备份），换算成整场时间
    2) 每句歌词归哪首按 music_edges.lyric_owner（文字 + 听到的内容）；讲话行按时间；落进新范围的都收进来
    3) 从整场 audio.flac / vocals.wav 重切每首（refine.cut_audio），字幕预览版按新起止重切（不多留），
       水印按新长度重新生成，segments.json 记新边界；双语字幕从翻译结果重新生成（不调模型）

    .venv/bin/python -m workflow.live.music_edges lorde_acl2026 --write
    .venv/bin/python -m workflow.song.reslice lorde_acl2026 concerts/lorde_acl2026/reports/music_edges.json
"""

import json
import subprocess
import sys
from pathlib import Path

from workflow.live.line_match import tidy
from workflow.live.paths import ROOT, Concert, read_json, write_json


def trim_rows(rows, begin, end, start_key='start', end_key='end'):
    """Clip intersecting intervals and rebase their clock, preserving payloads."""
    result = []
    for row in rows:
        if row[end_key] <= begin or row[start_key] >= end:
            continue
        value = dict(row)
        value[start_key] = max(0, row[start_key] - begin)
        value[end_key] = min(end, row[end_key]) - begin
        result.append(value)
    return result


def trim_song(c, item, start, end):
    """Trim an already refined song without new ASR or translation model calls.

    Bounds use the original video's clock. Originals, prior captions, audio and
    manual decisions are backed up before changing the selected source policy.
    """
    import copy
    import hashlib
    import shutil
    from workflow.sources import ensure_selection
    from workflow.runtime import locked
    d = c.song_dir(item)
    old = ensure_selection(c, item)
    span = [float(start), float(end)]
    if span == old['slice']:
        return False
    if not old['slice'][0] <= start < end <= old['slice'][1]:
        raise ValueError('只能在已有精校范围内直接裁剪；扩大范围需要重新精校')
    out = d / 'subs'
    path = out / 'translation/result.json'
    result = read_json(path)
    if not result or 'units' not in result:
        raise ValueError('裁剪自适应需要已完成的精校结果')
    begin_ms = round((start - old['slice'][0]) * 1000)
    end_ms = round((end - old['slice'][0]) * 1000)
    key = hashlib.sha256(json.dumps([old, span], sort_keys=True).encode()).hexdigest()[:16]
    backup = d / 'reports' / ('before_trim_' + key)
    if not backup.exists():
        backup.mkdir(parents=True)
        shutil.copytree(out, backup / 'subs')
        for name in ['song.json', 'audio_source.json', 'audio.flac', 'vocals.wav', 'watermark.json', 'stage_notes.json', 'stage_notes_mv.json']:
            if (d / name).is_file():
                shutil.copy2(d / name, backup / name)
        for name in ['vertical_source.json', 'segments.json', 'concert.json']:
            if (c.dir / name).is_file():
                shutil.copy2(c.dir / name, backup / name)
    updated = copy.deepcopy(result)
    units = trim_rows(result['units'], begin_ms, end_ms)
    indices = {u['i']: i for i, u in enumerate(units)}
    for i, unit in enumerate(units):
        unit['i'] = i
    updated['units'] = units
    for field in ['notes', 'final_notes']:
        updated[field] = {str(indices[int(k)]): v for k, v in (result.get(field) or {}).items()
                          if int(k) in indices}
    lines = trim_rows(read_json(out / 'lines.json', []), begin_ms, end_ms, 'start_ms', 'end_ms')
    cropped = []
    for name in ['audio.flac', 'vocals.wav']:
        original = backup / name
        if not original.is_file():
            continue
        pending = d / (Path(name).stem + '.trim-pending' + Path(name).suffix)
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-ss', str(begin_ms / 1000),
                        '-t', str((end_ms - begin_ms) / 1000), '-i', str(original),
                        '-map', '0:a:0', '-c:a', 'flac' if name.endswith('.flac') else 'pcm_s16le',
                        str(pending)], check=True)
        cropped.append((pending, d / name))
    write_json(out / 'lines.json', lines)
    write_json(path, updated)
    crowd = read_json(out / 'crowd.json')
    if crowd:
        crowd['segments'] = trim_rows(crowd.get('segments', []), begin_ms / 1000, end_ms / 1000, 's', 'e')
        write_json(out / 'crowd.json', crowd)
    for pending, target in cropped:
        pending.replace(target)
    for pattern in ['*.srt', 'asr_words*.json']:
        for stale in out.glob(pattern):
            stale.unlink()
    for name in ['beats.npy', 'pitch.npz', 'stereo.npz']:
        (d / 'reports' / name).unlink(missing_ok=True)
    (d / 'stage_notes.json').unlink(missing_ok=True)
    (d / 'stage_notes_mv.json').unlink(missing_ok=True)
    info = read_json(d / 'song.json', {})
    info.update(slice=span, preview=span, source_file=old['source'])
    write_json(d / 'song.json', info)
    if len(cropped) == 2:
        write_json(d / 'audio_source.json', {'source': old['source'], 'slice': span})
    segs = c.load('segments')
    for row in segs['items']:
        if row['name'] == item['name']:
            row.update(start=start, end=end, manual=True)
    write_json(c.segments, segs)
    if c.load('info', {}).get('input_kind') == 'single':
        event = c.load('info'); event['source_slice'] = span; write_json(c.info, event)
    with locked(c.dir / '.source-policy.lock', blocking=True):
        policies = read_json(c.dir / 'vertical_source.json')
        policies['songs'][item['name']]['slice'] = span
        write_json(c.dir / 'vertical_source.json', policies)
    from workflow.song.song_translation_workflow import build_outputs
    build_outputs(d, out)
    from workflow.preview import enable_browser
    enable_browser(c, item)
    from workflow.song.watermark import run_song
    run_song(c.slug, item['name'])
    print(f"{item['name']}: 原片{start:.3f}–{end:.3f}s，复用精校{len(units)}行，时长{end-start:.3f}s", flush=True)
    return True


def reslice_all(c, edges):
    """edges = [{name, start, end, why}]（整场时间）。所有歌改边界前的结果（reports/before_reslice 备份）放到整场时间上，
    每首取落在自己新范围里的字幕行和翻译（不管原来在哪首的结果里，中文、注释跟着走）；
    文字对得上这首歌词、却被标成讲话的行改回歌词。改完重切音频、字幕预览版、水印，更新 segments.json。"""
    import shutil
    from workflow.live.music_edges import lyric_owner, song_rows
    from workflow.live.refine import cut_audio
    from workflow.song.song_translation_workflow import build_outputs
    rows = song_rows(c)
    fixes = {}
    owner = lyric_owner(c, rows, fixes)   # fixes：听到的其实是相邻那首的某句（字幕换成那句、翻译用那首里同一句的）
    import re as _re
    nz = lambda t: " ".join(_re.sub(r"[^\w' ]+", " ", (t or "").lower()).split())
    fixed_at = {round(rows[k][1], 2): fixes[k] for k in fixes}   # 整场时间 -> (歌, 原句)
    src = {}
    for it in c.song_items():
        d = c.song_dir(it)
        b = d / "reports" / "before_reslice"
        if not (b / "subs").exists() and not (d / "subs").exists():   # 这首没出字幕（只做部分歌的场次）
            continue
        if not (b / "subs").exists():   # 第一次改：先备份
            b.mkdir(parents=True, exist_ok=True)
            shutil.copytree(d / "subs", b / "subs")
            shutil.copy(d / "song.json", b / "song.json")
        s0 = read_json(b / "song.json", {})["slice"][0]
        R = read_json(b / "subs" / "translation" / "result.json", {}) or {}
        notes = {int(k): v for k, v in (R.get("notes") or {}).items()}
        crowd = (read_json(b / "subs" / "crowd.json", {}) or {}).get("segments", [])
        src[it["name"]] = {"s0": s0, "R": R, "notes": notes, "crowd": crowd}
    for e in edges:
        it = c.item(e["name"])
        d = c.song_dir(it)
        start, end = e["start"], e["end"]
        dur_ms = round((end - start) * 1000)
        to = lambda t: round((t - start) * 1000)
        # 字幕行
        lines = []
        for k, ((n, t0, t1, r), o) in enumerate(zip(rows, owner)):
            if not (start <= t0 < end):
                continue
            r = {kk: v for kk, v in r.items() if kk != "heard_full"}
            r["text"] = tidy(r.get("text") or "")
            if k in fixes:
                r.update({"text": fixes[k][1], "genius": fixes[k][1], "speech": False, "verdict": "calib"})
            ms, s_old = to(t0), r["start_ms"]
            for k in list(r):
                if k.endswith("_ms") and isinstance(r[k], (int, float)):
                    r[k] = min(r[k] - s_old + ms, dur_ms)
            if r.get("speech") and o == e["name"]:   # 其实是这首的歌词
                r["speech"] = False
                r["verdict"] = "calib"
            lines.append(r)
        lines.sort(key=lambda r: r["start_ms"])
        # 翻译：所有歌的翻译单元放到整场时间上，取落在范围里的
        units, notes = [], {}
        for n, x in src.items():
            for u in x["R"].get("units", []):
                t = x["s0"] + u["start"] / 1000
                if start <= t < end:
                    v = dict(u)
                    v["start"], v["end"] = to(t), min(to(x["s0"] + u["end"] / 1000), dur_ms)
                    if v.get("type") == "讲话" and any(r["start_ms"] == v["start"] and not r.get("speech") for r in lines):
                        v["type"] = "歌词"
                    if u["i"] in x["notes"]:
                        v["_note"] = x["notes"][u["i"]]
                    fx = fixed_at.get(round(t, 2))
                    if fx:   # 这句其实是相邻那首的：原文换成那句，翻译用那首里同一句的
                        same = next((w for w in src[fx[0]]["R"].get("units", []) if nz(w["orig"]) == nz(fx[1])), None)
                        v.update({"orig": fx[1], "type": "歌词", "dropped": None})
                        for kk in ("v1", "v2", "v2_final", "v3", "v3_final"):
                            v[kk] = (same or {}).get(kk, "")
                        v.pop("_note", None)
                    v["orig"] = tidy(v["orig"])
                    units.append(v)
        units.sort(key=lambda u: u["start"])
        for k, u in enumerate(units):
            u["i"] = k
            if "_note" in u:
                notes[str(k)] = u.pop("_note")
        crowd = [{**s, "s": round(max(0.0, x["s0"] + s["s"] - start), 2), "e": round(min(end - start, x["s0"] + s["e"] - start), 2)}
                 for x in src.values() for s in x["crowd"] if x["s0"] + s["e"] > start and x["s0"] + s["s"] < end]
        out = d / "subs"
        write_json(out / "lines.json", lines)
        R = dict(src[e["name"]]["R"])
        R.update({"units": units, "notes": notes})
        (out / "translation").mkdir(parents=True, exist_ok=True)
        write_json(out / "translation" / "result.json", R)
        if (out / "crowd.json").exists() or crowd:
            cj = read_json(out / "crowd.json", {}) or {}
            cj["segments"] = crowd
            write_json(out / "crowd.json", cj)
        for f in out.glob("*.srt"):
            f.unlink()   # 旧的 srt 时间轴不对了；审核页和成品用的是 lines.json / lyrics*.ass
        for f in out.glob("asr_words*.json"):
            f.unlink()   # 识别结果按旧切片；要重跑这首的字幕流程时会重新识别（有缓存）
        sys.path.insert(0, str(ROOT / "workflow"))
        build_outputs(d, out)
        # 音频、字幕预览版、水印、边界
        cut_audio(c, it, {"start": start, "end": end}, force=True)
        tmp = d / "preview.partial.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(c.source),
                        "-vf", "scale=1280:-2", "-c:v", "h264_videotoolbox", "-b:v", "3500k", "-c:a", "aac", "-b:a", "160k",
                        "-movflags", "+faststart", str(tmp)], check=True)
        tmp.replace(d / "preview.mp4")
        info = read_json(d / "song.json", {})
        info["preview"] = [round(start, 2), round(end, 2)]
        write_json(d / "song.json", info)
        subprocess.run([sys.executable, "-m", "workflow.song.watermark", "song", c.slug, it["name"]], cwd=ROOT, check=True,
                       capture_output=True)
        segs = c.load("segments")
        s = next(x for x in segs["items"] if x["name"] == it["name"])
        s.update({"start": round(start, 2), "end": round(end, 2), "manual": True,
                  "flags": [f for f in s.get("flags", []) if "人工" not in f and "参考" not in f and "推边界" not in f]
                  + [f"按音乐推边界：{e.get('why', '')}"]})
        write_json(c.segments, segs)
        n_sp = sum(1 for r in lines if r.get("speech"))
        print(f"{it['name']}: {start:.1f}–{end:.1f}，字幕 {len(lines)} 行（讲话 {n_sp}），翻译 {len(units)} 句，注释 {len(notes)} 条", flush=True)


if __name__ == "__main__":
    c = Concert(sys.argv[1])
    E = json.loads(Path(sys.argv[2]).read_text())
    reslice_all(c, [{"name": e["name"], "start": e["start"], "end": e["end"],
                     "why": "；".join(e["why"]) if isinstance(e.get("why"), list) else e.get("why", "")} for e in E])
