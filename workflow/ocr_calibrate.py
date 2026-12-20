# -*- coding: utf-8 -*-
"""Zero-cost local macOS Vision OCR + audio cross-correlation subtitle calibration for full concerts.

Uses macOS native Apple Vision (`Vision.VNRecognizeTextRequest`, 100% local, zero API fee)
plus fast audio envelope cross-correlation to transfer accurate burned-in subtitles from a
reference concert video (e.g. Bilibili bilingual or English-subbed upload) onto our local
high-bitrate concert source and all split song directories.

Usage:
    .venv/bin/python -m workflow.ocr_calibrate probe <video> --out <dir>
    .venv/bin/python -m workflow.ocr_calibrate ocr <video> --out <dir> --band 0.78,0.97 --fps 2.0 --mode bilingual|en
    .venv/bin/python -m workflow.ocr_calibrate offset <ref_video> <concert_slug>
    .venv/bin/python -m workflow.ocr_calibrate apply <concert_slug> --ocr <ocr.json> --offset <sec> [--translate]
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

import cv2
import numpy as np
import pysubs2

from workflow import ocr_subs
from workflow.live.paths import ROOT, Concert, read_json, write_json
from workflow.sources import ensure_selection
from workflow.storage import external_root
from workflow.subtitle_presentation import style_ass, trim_caption_punctuation
from workflow.timeline_anchor import export_song_anchor
from workflow.translate_ass import build_ass, no_period


CJK_RE = re.compile(r"[\u3400-\u9fff]")


def _temp_root() -> Path:
    ext = external_root()
    base = (ext / "tmp_ocr") if (ext and ext.exists()) else (ROOT / "work/tmp_ocr")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _probe_duration(video: Path) -> float:
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(video)],
        text=True,
    ).strip()
    return float(out)


def probe_subtitle_band(video: Path, out_dir: Path, samples: int = 12) -> dict:
    """Sample frames across the video, run Apple Vision on full frames, and detect the subtitle vertical band."""
    video = Path(video)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dur = _probe_duration(video)
    ts_list = [round(dur * f, 1) for f in np.linspace(0.08, 0.88, samples)]
    boxes = []
    sample_texts = []
    for idx, ts in enumerate(ts_list, 1):
        fp = out_dir / f"probe_{idx:02d}_{int(ts)}s.jpg"
        subprocess.run(
            ["ffmpeg", "-y", "-nostdin", "-v", "error", "-ss", f"{ts:.2f}", "-i", str(video),
             "-frames:v", "1", "-q:v", "3", str(fp)],
            check=True,
        )
        rows = ocr_subs.vision(fp, langs=("zh-Hans", "en-US"))
        centered = []
        for text, (x0, y0, x1, y1) in rows:
            cx = (x0 + x1) / 2.0
            if abs(cx - 0.5) <= 0.18 and y0 >= 0.55 and len(text.strip()) >= 2:
                boxes.append((y0, y1))
                centered.append({"text": text, "y0": round(y0, 3), "y1": round(y1, 3), "x0": round(x0, 3), "x1": round(x1, 3)})
        sample_texts.append({"time_s": ts, "frame": str(fp), "centered_bottom": centered})

    if boxes:
        y_min = max(0.55, round(min(b[0] for b in boxes) - 0.03, 3))
        y_max = min(1.0, round(max(b[1] for b in boxes) + 0.03, 3))
    else:
        y_min, y_max = 0.72, 0.98
    report = {"video": str(video), "duration_s": round(dur, 2), "suggested_band": [y_min, y_max], "samples": sample_texts}
    write_json(out_dir / "probe_report.json", report)
    return report


def _fix_common_en_ocr_typos(text: str, words_ok: set[str]) -> str:
    """Fix classic sans/italic OCR confusions: leading `I` for `l` (`Iike` -> `like`, `Iove` -> `love`)."""
    def _repl(m):
        w = m.group(0)
        cand = "l" + w[1:]
        if w.lower() not in words_ok and cand.lower() in words_ok:
            return cand
        return w
    return re.sub(r"\bI[a-z]{2,}\b", _repl, text)


def _snap_one_char_typos(cues: list[dict], ref_lines: list[str]) -> None:
    """Repair 1-char real-word OCR typos (e.g. `tame` -> `time`, `Rind` -> `kind`) when a cue matches a
    contiguous window of a reference lyric line at >= 86% similarity; live ad-libs (like `São Paulo!`) stay untouched."""
    if not ref_lines:
        return
    import difflib
    from rapidfuzz import fuzz
    refs = [r.translate(ocr_subs.HOMO).split() for r in ref_lines if r.strip()]
    key = lambda w: re.sub(r"[^\w]", "", w.translate(ocr_subs.HOMO).lower())
    for cue in cues:
        orig = cue.get("orig") or ""
        toks = orig.split()
        n = len(toks)
        if n < 2:
            continue
        best_sc, best_ref = 0.0, None
        for rwords in refs:
            if len(rwords) < n:
                continue
            for i in range(0, len(rwords) - n + 1):
                win = rwords[i : i + n]
                sc = fuzz.ratio(ocr_subs.norm(orig), ocr_subs.norm(" ".join(win)))
                if sc > best_sc:
                    best_sc, best_ref = sc, win
        if best_sc < 86.0 or not best_ref:
            continue
        out = list(toks)
        for i, (tw, rw) in enumerate(zip(toks, best_ref)):
            kt, kr = key(tw), key(rw)
            if not kt or not kr:
                continue
            clean_rw = re.sub(r"[,.;:]+$", "", rw)
            if kt == kr:
                # Fix random OCR mid-sentence capitalization (`And I can't Find` -> `And I can't find`)
                if i > 0 and tw[:1].isupper() and not rw[:1].isupper() and tw != "I" and not tw.startswith("I'"):
                    out[i] = tw[:1].lower() + tw[1:]
                continue
            # Only snap tiny OCR confusions (1-char substitution/omission on words >= 3 chars, never city names)
            if len(kt) >= 3 and len(kr) >= 3 and abs(len(kt) - len(kr)) <= 1:
                sm = difflib.SequenceMatcher(None, kt, kr)
                if sm.ratio() >= 0.72 and kt not in ("paulo", "angeles", "sofi", "brazil", "brasil"):
                    if i == 0 and tw[:1].isupper():
                        clean_rw = clean_rw[:1].upper() + clean_rw[1:]
                    elif i > 0 and tw[:1].islower():
                        clean_rw = clean_rw.lower()
                    out[i] = clean_rw
        cue["orig"] = " ".join(out)


def _clean_en_cc(text: str) -> str:
    """Clean HBO/broadcast English CC artifacts: ♪ misread as leading/trailing junk symbols, and SDH tags."""
    # Drop pure SDH sound-effect annotations like [crowd cheering], ("Song" playing), (music playing)
    t = re.sub(r"[\[(][^\]()]{1,60}[\])]", " ", text)
    # Fix ♪ glued directly onto leading `I` (e.g. `JI wanna` -> `I wanna`, `SI'm` -> `I'm`)
    t = re.sub(r"^[JSpP›♪♫]+(I(?:\s|'))", r"\1", t.strip())
    # Strip leading music note OCR artifacts (♪ often read as S, s, P, p, J, ›, $, !, 1, ), &, /, s_, $.)
    # Deliberately preserves valid single-letter English starters: I, A, O.
    t = re.sub(r"^(?:(?:[♪♫›»>‹«<SsPpJjFf&/•|!1)$_~-]+|[$.]{1,2}|[Ss]_)\s+)+", "", t.strip())
    # Strip trailing music note OCR artifacts preceded by whitespace (♪ read as ›, p, b, f, s, !, ), J, &, 1)
    t = re.sub(r"(?:\s+[♪♫›»>‹«<bBpPfFsSJ&/•|!1)])+$", "", t.strip())
    # Clean stray combining/Vietnamese OCR glitches from italic fonts (e.g. `fuckinỊlove`) and stray underscores
    t = re.sub(r"[\u1ea0-\u1ef9]", "' ", t)
    t = re.sub(r"([a-zA-Z])_([a-zA-Z])", r"\1 \2", t)
    # Italic `I` occasionally read as `1` before common first-person verbs
    t = re.sub(
        r"\b1(?=\s+(?:usually|could|can|can't|was|wanna|want|know|don't|didn't|got|feel|need|am|have|had|think|swear|will|would|never|just|ain't|still|been|said|love|like|hope|saw|heard|told|made|gave|took|came|went|tried|keep|see|hear|believe|remember|promise|pray|turn|found|lost|say|do|go|run|cry|die|lie|fly|try|miss|hate|wish)\b)",
        "I",
        t,
    )
    return re.sub(r"\s+", " ", t).strip()


_VISION_API = None


def _get_vision_api():
    """Pre-resolve PyObjC Quartz/Vision/Foundation symbols once on the main thread (PyObjC lazyimport is not thread-safe)."""
    global _VISION_API
    if _VISION_API is None:
        import objc
        import Quartz
        import Vision
        from Foundation import NSData
        _VISION_API = (
            objc.autorelease_pool,
            Quartz.CGImageSourceCreateWithData,
            Quartz.CGImageSourceCreateImageAtIndex,
            Vision.VNRecognizeTextRequest,
            Vision.VNRequestTextRecognitionLevelAccurate,
            Vision.VNImageRequestHandler,
            NSData.dataWithBytes_length_,
        )
    return _VISION_API


def _vision_from_jpeg_bytes(jpeg_bytes: bytes, langs: tuple[str, ...]) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Run macOS Apple Vision OCR directly on in-memory JPEG bytes (zero disk I/O, thread-safe, autoreleased)."""
    autorelease_pool, create_src, create_img, ReqCls, level_acc, HandlerCls, nsdata_from_bytes = _get_vision_api()
    with autorelease_pool():
        data = nsdata_from_bytes(jpeg_bytes, len(jpeg_bytes))
        src = create_src(data, None)
        if src is None:
            return []
        img = create_img(src, 0, None)
        if img is None:
            return []
        req = ReqCls.alloc().init()
        req.setRecognitionLevel_(level_acc)
        req.setRecognitionLanguages_(list(langs))
        req.setUsesLanguageCorrection_(False)
        HandlerCls.alloc().initWithCGImage_options_(img, None).performRequests_error_([req], None)
        out = []
        for ob in req.results() or []:
            cand = ob.topCandidates_(1)
            if cand:
                b = ob.boundingBox()
                out.append((str(cand[0].string()), (b.origin.x, 1.0 - b.origin.y - b.size.height, b.origin.x + b.size.width, 1.0 - b.origin.y)))
        return sorted(out, key=lambda x: x[1][1])


def _ocr_single_frame(args):
    idx, jpeg_bytes, langs, mode = args
    rows = _vision_from_jpeg_bytes(jpeg_bytes, langs=langs)
    orig, zh = [], []
    for t, (x0, y0, x1, y1) in rows:
        if abs((x0 + x1) / 2.0 - 0.5) > 0.22:
            continue
        is_zh = bool(CJK_RE.search(t))
        if mode == "en" and is_zh:
            continue
        cleaned = ocr_subs.clean(t, is_zh)
        if mode == "en" and not is_zh:
            cleaned = _clean_en_cc(cleaned)
        if cleaned:
            (zh if is_zh else orig).append(cleaned)
    return idx, " ".join(orig), " ".join(zh)


def _probe_dimensions(video: Path) -> tuple[int, int]:
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(video)],
        text=True,
    ).strip().splitlines()[0]
    w, h = out.split("x")
    return int(w), int(h)


def ocr_concert_video(
    video: Path,
    out_dir: Path,
    *,
    band: tuple[float, float] = (0.72, 0.98),
    fps: float = 2.0,
    workers: int = 8,
    mode: str = "bilingual",
    diff_thr: float = 0.004,
) -> list[dict]:
    """Stream cropped subtitle-band frames directly via ffmpeg pipe and run parallel Apple Vision OCR ($0 cost, zero temp files)."""
    video = Path(video)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    b0, b1 = band
    t_start = time.monotonic()

    # Pre-resolve PyObjC symbols on the main thread before spawning workers
    _get_vision_api()

    src_w, src_h = _probe_dimensions(video)
    crop_y = int(round(src_h * b0))
    crop_h = max(16, int(round(src_h * (b1 - b0))) // 2 * 2)
    out_w = 1280
    out_h = max(16, int(round(crop_h * (out_w / max(1, src_w)))) // 2 * 2)
    frame_bytes = out_w * out_h * 3
    langs = ("en-US",) if mode == "en" else ("zh-Hans", "en-US")

    print(
        f"[OCR] Streaming band [{b0:.3f}, {b1:.3f}] ({out_w}x{out_h}) at {fps} fps from {video.name} "
        f"(workers={workers}, mode={mode})...",
        flush=True,
    )
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(video),
        "-vf", f"fps={fps},crop={src_w}:{crop_h}:0:{crop_y},scale={out_w}:{out_h}",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    # Deduplicate using bright-white subtitle mask in the centered horizontal zone [12%..88%];
    # avoids re-OCR'ing identical subtitles when stage lights move behind them, and skips blank frames.
    cx0, cx1 = int(out_w * 0.12), int(out_w * 0.88)
    results: dict[int, tuple[str, str]] = {}
    copy_from: dict[int, int] = {}
    prev_mask = None
    last_ocr_idx = None
    same_run = 0
    n_frames = 0
    n_blank = 0
    n_static = 0
    n_submitted = 0
    pending = []

    def _drain(pool_futs, block_all=False):
        nonlocal pending
        if block_all:
            for fut in pool_futs:
                idx_r, o, z = fut.result()
                results[idx_r] = (o, z)
            pending = []
            return
        keep = []
        for fut in pool_futs:
            if fut.done():
                idx_r, o, z = fut.result()
                results[idx_r] = (o, z)
            else:
                keep.append(fut)
        pending = keep

    with ThreadPoolExecutor(max_workers=workers) as pool:
        assert proc.stdout is not None
        while True:
            buf = proc.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            idx = n_frames
            n_frames += 1

            bgr = np.frombuffer(buf, dtype=np.uint8).reshape((out_h, out_w, 3))
            center = bgr[:, cx0:cx1, :]
            cmin = center.min(axis=2)
            cmax = center.max(axis=2)
            # White subtitle pixels: bright across all channels and low color saturation
            wmask = (cmin >= 185) & ((cmax - cmin) <= 60)
            wratio = float(wmask.mean())

            if wratio < 0.0006:
                results[idx] = ("", "")
                prev_mask = None
                last_ocr_idx = None
                same_run = 0
                n_blank += 1
                continue

            small_mask = cv2.resize(wmask.astype(np.uint8), (160, 32), interpolation=cv2.INTER_AREA) > 0
            is_same_as_prev = (
                prev_mask is not None
                and last_ocr_idx is not None
                and wratio <= 0.25
                and float(np.logical_xor(small_mask, prev_mask).mean()) < diff_thr
            )
            if is_same_as_prev and same_run != 1:
                copy_from[idx] = last_ocr_idx
                same_run += 1
                n_static += 1
                continue

            prev_mask = small_mask
            same_run = 2 if (is_same_as_prev and same_run == 1) else 1
            last_ocr_idx = idx
            ok, enc = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            if not ok:
                results[idx] = ("", "")
                continue
            pending.append(pool.submit(_ocr_single_frame, (idx, enc.tobytes(), langs, mode)))
            n_submitted += 1
            if len(pending) >= workers * 8:
                # Backpressure so RAM stays tiny (<20 MB)
                idx_r, o, z = pending.pop(0).result()
                results[idx_r] = (o, z)
                _drain(pending, block_all=False)
            if n_frames % 2000 == 0:
                print(
                    f"[OCR] Frame {n_frames} ({time.monotonic() - t_start:.1f}s) | "
                    f"ocr={n_submitted} blank={n_blank} static={n_static}",
                    flush=True,
                )

        _drain(pending, block_all=True)

    proc.wait()
    if proc.returncode != 0:
        err = (proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else "").strip()
        raise RuntimeError(f"ffmpeg stream failed (rc={proc.returncode}): {err}")

    reads = []
    for idx in range(n_frames):
        src_idx = copy_from.get(idx, idx)
        o, z = results.get(src_idx, ("", ""))
        reads.append((idx / fps, o, z))

    segs = ocr_subs.segments(reads, 1.0 / fps)
    write_json(out_dir / "ocr.json", segs)
    (out_dir / "lyrics.txt").write_text("\n".join(s["orig"] for s in segs if s["orig"]) + "\n", encoding="utf-8")
    (out_dir / "lyrics_zh.txt").write_text(
        "\n".join(f"{s['start']:.2f}-{s['end']:.2f}\t{s['orig']}\t{s['zh']}" for s in segs) + "\n",
        encoding="utf-8",
    )
    print(
        f"[OCR] DONE: {len(segs)} subtitle cues from {n_frames} frames "
        f"(ocr={n_submitted}, blank={n_blank}, static={n_static}) in {time.monotonic() - t_start:.1f}s -> {out_dir / 'ocr.json'}",
        flush=True,
    )
    return segs


def _audio_envelope_100hz(media_path: Path, start_s: float, dur_s: float) -> np.ndarray:
    """Extract 100Hz RMS audio energy envelope (10ms per bin) via fast ffmpeg pipe."""
    sr = 8000
    proc = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error",
            "-ss", f"{max(0.0, start_s):.3f}", "-t", f"{dur_s:.3f}",
            "-i", str(media_path),
            "-ac", "1", "-ar", str(sr), "-f", "f32le", "pipe:1",
        ],
        capture_output=True, check=True, timeout=90,
    )
    y = np.frombuffer(proc.stdout, dtype=np.float32)
    hop = sr // 100  # 80 samples = 10ms
    n = len(y) // hop
    if n < 100:
        return np.zeros(0, dtype=np.float32)
    env = np.sqrt(np.mean(y[: n * hop].reshape(n, hop) ** 2, axis=1))
    env = env - env.mean()
    std = float(env.std())
    return (env / std) if std > 1e-6 else env


def estimate_audio_offset(ref_video: Path, local_source: Path, *, max_lag_s: float = 120.0) -> dict:
    """Measure exact `offset_s` where `t_local = t_ref + offset_s` at 3 anchor windows across the concert."""
    from scipy.signal import correlate

    dur_ref = _probe_duration(ref_video)
    dur_loc = _probe_duration(local_source)
    anchors = []
    for frac in (0.18, 0.50, 0.78):
        t_center = min(dur_ref, dur_loc) * frac
        win_ref_s = max(0.0, t_center - 90.0)
        win_loc_s = max(0.0, t_center - 90.0 - max_lag_s)
        env_ref = _audio_envelope_100hz(ref_video, win_ref_s, 180.0)
        env_loc = _audio_envelope_100hz(local_source, win_loc_s, 180.0 + 2 * max_lag_s)
        if len(env_ref) < 500 or len(env_loc) < len(env_ref):
            continue
        corr = correlate(env_loc, env_ref, mode="valid", method="fft") / len(env_ref)
        best_i = int(np.argmax(corr))
        peak = float(corr[best_i])
        t_loc_match = win_loc_s + best_i * 0.01
        offset_s = round(t_loc_match - win_ref_s, 3)
        anchors.append({"at_s": round(t_center, 1), "offset_s": offset_s, "corr": round(peak, 4)})
    med_offset = round(float(np.median([a["offset_s"] for a in anchors])), 3) if anchors else 0.0
    drift = round(max(a["offset_s"] for a in anchors) - min(a["offset_s"] for a in anchors), 3) if len(anchors) >= 2 else 0.0
    return {
        "ref_duration_s": round(dur_ref, 3),
        "local_duration_s": round(dur_loc, 3),
        "offset_s": med_offset,
        "drift_s": drift,
        "anchors": anchors,
    }


def _interp_offset(t_ref: float, offset_info: dict) -> float:
    """Piecewise-linear offset interpolation across verified audio anchors (handles any minor clock drift)."""
    anchors = sorted(
        [a for a in (offset_info.get("anchors") or []) if float(a.get("corr") or 0) >= 0.25],
        key=lambda x: x["at_s"],
    )
    if not anchors:
        return float(offset_info.get("offset_s") or 0.0)
    if len(anchors) == 1 or t_ref <= anchors[0]["at_s"]:
        return float(anchors[0]["offset_s"])
    if t_ref >= anchors[-1]["at_s"]:
        return float(anchors[-1]["offset_s"])
    for a, b in zip(anchors, anchors[1:]):
        if a["at_s"] <= t_ref <= b["at_s"]:
            frac = (t_ref - a["at_s"]) / max(1e-6, b["at_s"] - a["at_s"])
            return float(a["offset_s"]) + frac * (float(b["offset_s"]) - float(a["offset_s"]))
    return float(offset_info.get("offset_s") or 0.0)


def apply_ocr_to_concert(
    slug: str,
    ocr_json: Path,
    offset_info: dict,
    *,
    bilingual: bool = True,
    run_translation: bool = False,
    translate_workers: int = 6,
    archive_unpublished_4k: bool = True,
    songs_filter: set[str] | None = None,
) -> dict:
    """Calibrate every song's subtitles in `slug` using OCR ground truth + exact audio offset."""
    c = Concert(slug)
    cinfo = read_json(c.info, {}) or {}
    segs = read_json(ocr_json, []) or []
    artist = cinfo.get("artist") or "The Weeknd"
    artist_zh = cinfo.get("artist_zh") or ""
    ext_root = external_root()
    legacy_prod_root = (ext_root / "products/.legacy_pre_ocr_subs" / slug) if ext_root else None

    updated = []
    skipped = []
    re_render_needed = []
    published_replace_candidates = []
    pending_translate: list[tuple[dict, Path, list[dict]]] = []
    seg_rows = {r["name"]: r for r in (read_json(c.segments, {}) or {}).get("items", [])}

    for it in c.song_items():
        nm = it["name"]
        if songs_filter and nm not in songs_filter:
            continue
        d = c.song_dir(it)
        d.mkdir(parents=True, exist_ok=True)
        sj = read_json(d / "song.json", {}) or {}
        sl = sj.get("slice")
        if (not sl or len(sl) != 2) and nm in seg_rows and seg_rows[nm].get("start") is not None:
            sl = [seg_rows[nm]["start"], seg_rows[nm]["end"]]
            sj["slice"] = sl
            sj.setdefault("title", it.get("title") or nm)
            sj.setdefault("artist", it.get("artist") or artist)
            write_json(d / "song.json", sj)
        if not sl or len(sl) != 2:
            skipped.append((nm, "no_slice"))
            continue
        s0, s1 = float(sl[0]), float(sl[1])
        dur = max(1.0, s1 - s0)

        # Slice cues whose local start/midpoint falls cleanly inside [s0, s1]
        # (skip previous song's tail that started >1.2s before s0 so it doesn't crush the intro title card)
        song_cues = []
        for s in segs:
            off = _interp_offset(float(s["start"]), offset_info)
            ls = float(s["start"]) + off
            le = float(s["end"]) + off
            mid = 0.5 * (ls + le)
            if ls < s0 - 1.2 or mid < s0 - 0.3 or mid > s1 + 0.5:
                continue
            rs = max(0.0, round(ls - s0, 2))
            re_ = min(dur, round(le - s0, 2))
            if re_ - rs < 0.35:
                continue
            orig_t = str(s.get("orig") or "").strip()
            zh_t = str(s.get("zh") or "").strip()
            if not bilingual and orig_t:
                orig_t = _clean_en_cc(orig_t)
            if not orig_t and not zh_t:
                continue
            song_cues.append({"start": rs, "end": re_, "orig": orig_t, "zh": zh_t})

        if len(song_cues) < 3:
            skipped.append((nm, f"too_few_ocr_cues={len(song_cues)}"))
            continue

        # Snap minor OCR typos against song's official lyrics.txt (keeps live ad-libs like "São Paulo!" untouched!)
        words_ok = ocr_subs.english_words()
        for cue in song_cues:
            if cue["orig"]:
                cue["orig"] = _fix_common_en_ocr_typos(cue["orig"], words_ok)
        lyr_path = d / "lyrics.txt"
        if lyr_path.is_file():
            ref_lines = [ln.strip() for ln in lyr_path.read_text(errors="ignore").splitlines() if ln.strip() and not ln.startswith("[")]
            if ref_lines:
                ocr_subs.snap(song_cues, ref_lines, thr=82)
                _snap_one_char_typos(song_cues, ref_lines)

        # Enforce clean non-overlapping display intervals
        song_cues.sort(key=lambda x: (x["start"], x["end"]))
        for i in range(len(song_cues) - 1):
            if song_cues[i]["end"] > song_cues[i + 1]["start"] - 0.05:
                song_cues[i]["end"] = max(song_cues[i]["start"] + 0.3, round(song_cues[i + 1]["start"] - 0.05, 2))

        subs_dir = d / "subs"
        subs_dir.mkdir(parents=True, exist_ok=True)
        # Backup old subs cleanly once
        backup_dir = d / "reports/before_ocr_calibration"
        if not backup_dir.exists() and (subs_dir / "lyrics_poetic.ass").is_file():
            backup_dir.mkdir(parents=True, exist_ok=True)
            for fn in ("lyrics.srt", "lyrics.ass", "lyrics_literal.ass", "lyrics_poetic.ass", "lines.json"):
                fp = subs_dir / fn
                if fp.is_file():
                    shutil.copy2(fp, backup_dir / fn)

        # Write lyrics.srt & lines.json (compatible with review UI & song_translation_workflow)
        srt = pysubs2.SSAFile()
        lines_table = []
        for cue in song_cues:
            txt = cue["orig"] or cue["zh"]
            srt.events.append(pysubs2.SSAEvent(start=int(cue["start"] * 1000), end=int(cue["end"] * 1000), text=txt))
            lines_table.append({
                "start_ms": int(cue["start"] * 1000),
                "end_ms": int(cue["end"] * 1000),
                "genius": txt,
                "qwen": cue.get("ocr") or txt,
                "text": txt,
                "lang": "en",
                "speech": False,
                "verdict": "ok",
                "removed": False,
                "agree": ["OCR"],
                "style": "sing",
                "steady": 0.9,
                "conf": 0.98,
                "anchor": True,
                "strategy": "B站参考视频本地 Apple Vision OCR 音频对齐精校",
            })
        srt.save(str(subs_dir / "lyrics.srt"))
        (subs_dir / "speech.srt").unlink(missing_ok=True)
        write_json(subs_dir / "lines.json", lines_table)

        title_tr = read_json(d / "title_translation.json", {}) or {}
        song_title = it.get("title") or sj.get("title") or nm
        song_title_zh = title_tr.get("title_zh") or None
        title_line = f"《{song_title}》 {artist}"
        title_zh_line = f"《{song_title_zh}》 {artist_zh}".strip() if song_title_zh else None
        title_dur = min(6.0, max(3.0, song_cues[0]["start"] - 0.5))

        if bilingual:
            zh_list = [no_period(cue["zh"]) if cue["zh"] else "" for cue in song_cues]
            ass_obj = build_ass(srt, zh_list, title_line, title_dur, style="bzrp", title_zh=title_zh_line)
            style_ass(ass_obj, trim_trailing=trim_caption_punctuation(d))
            for fn in ("lyrics.ass", "lyrics_literal.ass", "lyrics_poetic.ass"):
                ass_obj.save(str(subs_dir / fn))
            tr_dir = subs_dir / "translation"
            tr_dir.mkdir(parents=True, exist_ok=True)
            write_json(tr_dir / "result.json", {
                "source": "apple_vision_ocr_bilingual",
                "units": [
                    {"start": int(c_["start"] * 1000), "end": int(c_["end"] * 1000), "orig": c_["orig"], "zh": c_["zh"], "poetic": c_["zh"], "speech": False}
                    for c_ in song_cues
                ],
            })
        elif run_translation:
            if not lyr_path.is_file():
                lyr_path.write_text("\n".join(c_["orig"] for c_ in song_cues if c_["orig"]) + "\n", encoding="utf-8")
            pending_translate.append((it, d, song_cues))
            continue

        _finalize_calibrated_song(c, it, d, song_cues, archive_unpublished_4k, legacy_prod_root, re_render_needed, published_replace_candidates, updated)

    if pending_translate:
        import sys
        def _run_tr(entry):
            it_, d_, cues_ = entry
            nm_ = it_["name"]
            proc = subprocess.run(
                [sys.executable, "-u", "-m", "workflow.song.song_translation_workflow", "song", slug, nm_],
                cwd=ROOT, capture_output=True, text=True, timeout=600,
            )
            return it_, d_, cues_, proc.returncode, (proc.stdout or "") + "\n" + (proc.stderr or "")

        print(f"[CAL] Translating {len(pending_translate)} OCR-calibrated songs in {slug} (workers={translate_workers})...", flush=True)
        with ThreadPoolExecutor(max_workers=max(1, translate_workers)) as pool:
            for it_, d_, cues_, rc, out in pool.map(_run_tr, pending_translate):
                nm_ = it_["name"]
                if rc != 0 or not (d_ / "subs/lyrics_poetic.ass").is_file():
                    tail = " | ".join(ln.strip() for ln in out.strip().splitlines()[-3:])
                    skipped.append((nm_, f"translate_failed rc={rc}: {tail[:160]}"))
                    print(f"  [CAL ERR] {slug}/{nm_}: rc={rc} {tail[:160]}", flush=True)
                    continue
                _finalize_calibrated_song(c, it_, d_, cues_, archive_unpublished_4k, legacy_prod_root, re_render_needed, published_replace_candidates, updated)

    return {
        "concert": slug,
        "updated_count": len(updated),
        "skipped": skipped,
        "archived_unpublished_4k_for_rerender": re_render_needed,
        "published_replace_candidates": published_replace_candidates,
        "updated": updated,
    }


def _finalize_calibrated_song(
    c: Concert,
    it: dict,
    d: Path,
    song_cues: list[dict],
    archive_unpublished_4k: bool,
    legacy_prod_root: Path | None,
    re_render_needed: list[str],
    published_replace_candidates: list[dict],
    updated: list[dict],
) -> None:
    nm = it["name"]
    slug = c.slug
    # Record audio_source.json so workflow.live stages.subtitles REUSES our OCR-calibrated ASS
    # and never overwrites it with fresh Qwen ASR.
    try:
        policy = ensure_selection(c, it)
        write_json(d / "audio_source.json", {"source": policy["source"], "slice": policy["slice"]})
    except Exception:
        pass

    # Refresh timeline_anchor.json (keeps full-concert edition synced!)
    try:
        export_song_anchor(c, it)
    except Exception:
        pass

    # Remove stale preview.mp4 so preview reflects the calibrated subtitles on regeneration
    prev_mp4 = d / "preview.mp4"
    if prev_mp4.is_file():
        prev_mp4.unlink(missing_ok=True)

    # Handle existing 4K60 renders:
    # - Published songs -> record for in-place video replacement after re-render
    # - Unpublished already-rendered 4K60 -> archive old pre-OCR mp4 so continuous_pipeline re-renders with new subs!
    pub_p = d / "post/publish.json"
    bu_p = d / "post/bili_upload.json"
    bu = read_json(bu_p, {}) or {}
    ext_root = external_root()
    has_4k = bool(bu.get("视频文件") and Path(bu["视频文件"]).is_file())
    if pub_p.is_file():
        published_replace_candidates.append({"song": nm, "bvid": (read_json(pub_p, {}) or {}).get("bvid"), "cues": len(song_cues)})
    elif has_4k and archive_unpublished_4k and legacy_prod_root is not None and ext_root is not None:
        pdir = ext_root / "products" / slug / nm
        if pdir.is_dir():
            for rdir in list(pdir.iterdir()):
                if rdir.is_dir():
                    dst = legacy_prod_root / nm / rdir.name
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(rdir), str(dst))
        bu["视频文件"] = ""
        bu_p.write_text(json.dumps(bu, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        re_render_needed.append(nm)

    updated.append({"song": nm, "cues": len(song_cues), "bilingual_hits": sum(1 for x in song_cues if x["zh"])})
    print(f"  [CAL] {slug}/{nm}: {len(song_cues)} cues -> lyrics_poetic.ass ready", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_probe = sub.add_parser("probe")
    p_probe.add_argument("video", type=Path)
    p_probe.add_argument("--out", type=Path, required=True)
    p_probe.add_argument("--samples", type=int, default=12)

    p_ocr = sub.add_parser("ocr")
    p_ocr.add_argument("video", type=Path)
    p_ocr.add_argument("--out", type=Path, required=True)
    p_ocr.add_argument("--band", default="0.72,0.98")
    p_ocr.add_argument("--fps", type=float, default=2.0)
    p_ocr.add_argument("--workers", type=int, default=8)
    p_ocr.add_argument("--mode", choices=("bilingual", "en"), default="bilingual")

    p_off = sub.add_parser("offset")
    p_off.add_argument("ref_video", type=Path)
    p_off.add_argument("slug")
    p_off.add_argument("--out", type=Path)

    p_app = sub.add_parser("apply")
    p_app.add_argument("slug")
    p_app.add_argument("--ocr", type=Path, required=True)
    p_app.add_argument("--offset-json", type=Path, required=True)
    p_app.add_argument("--mode", choices=("bilingual", "en"), default="bilingual")
    p_app.add_argument("--translate", action="store_true")
    p_app.add_argument("--translate-workers", type=int, default=6)
    p_app.add_argument("--no-archive-4k", action="store_true")
    p_app.add_argument("--songs", help="Comma-separated song subset")

    args = ap.parse_args()
    if args.cmd == "probe":
        rep = probe_subtitle_band(args.video, args.out, samples=args.samples)
        print(json.dumps({"suggested_band": rep["suggested_band"], "duration_s": rep["duration_s"]}, ensure_ascii=False))
    elif args.cmd == "ocr":
        b0, b1 = (float(x) for x in args.band.split(","))
        ocr_concert_video(args.video, args.out, band=(b0, b1), fps=args.fps, workers=args.workers, mode=args.mode)
    elif args.cmd == "offset":
        c = Concert(args.slug)
        cinfo = read_json(c.info, {}) or {}
        loc = Path(cinfo["source_file"])
        res = estimate_audio_offset(args.ref_video, loc)
        if args.out:
            write_json(args.out, res)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "apply":
        off = read_json(args.offset_json, {}) or {}
        sfilter = set(args.songs.split(",")) if args.songs else None
        res = apply_ocr_to_concert(
            args.slug,
            args.ocr,
            off,
            bilingual=(args.mode == "bilingual"),
            run_translation=args.translate,
            translate_workers=args.translate_workers,
            archive_unpublished_4k=not args.no_archive_4k,
            songs_filter=sfilter,
        )
        print(json.dumps({k: v for k, v in res.items() if k != "updated"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
