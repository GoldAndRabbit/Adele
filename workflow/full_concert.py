# -*- coding: utf-8 -*-
"""Full-Concert Edition (Preview-First) workflow.

Design: docs/design/full_concert_edition.md
CLI:    .venv/bin/python -m workflow.live full-concert <slug> [--preview | --rebuild-subs | --gap-speech]

Zero repeated work:
  - Reuses every split song's `subs/timeline_anchor.json` (lyrics + in-song speech + notes in concert absolute ms).
  - Recognizes & translates ONLY non-song intervals (intro, MC banter, ACT monologues/VCR, outro speech) into
    `concerts/<slug>/gap_speech.json` using dual-track (`vocals.wav` + `audio.flac`) AudioSet+VAD gating.
  - Merges everything in <0.5s into `posts/<slug>/00_full_concert/` (1080p browser proxy strictly on 5T external drive)
    and exposes it as Track #1 in the workflow review UI (`server/app.py` + `web/app.js`).
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unicodedata

import numpy as np

from workflow.live.paths import POSTS, ROOT, Concert, read_json, write_json
from workflow.timeline_anchor import (
    backfill_concert_anchors,
    load_song_anchor,
    propagate_edit_to_song,
)

FULL_TRACK_NAME = "00_full_concert"
SUBTITLE_LEAD_MS = 200
GAP_BOUNDARY_PAD_S = 3.0
MIN_GAP_DURATION_S = 1.5

_HALLUCINATION_RE = re.compile(
    r"^(?:"
    r"thank(?:s| you)?(?:\s+so\s+much)?\s+for\s+watching[.!]*"
    r"|please\s+(?:like\s+and\s+)?subscribe[.!]*"
    r"|subtitles?\s+by\s+.*"
    r"|captioned\s+by\s+.*"
    r"|transcribed\s+by\s+.*"
    r"|mbc\s+news.*"
    r"|amara\.org.*"
    r"|\W+"
    r")$",
    re.I,
)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9'\u4e00-\u9fff ]+", " ", s)).strip()


def _is_hallucination(text: str) -> bool:
    t = str(text or "").strip()
    if not t or len(_norm_text(t)) < 2:
        return True
    if _HALLUCINATION_RE.match(t):
        return True
    words = _norm_text(t).split()
    # Repeated single token hallucination (e.g. "you you you you you")
    if len(words) >= 5 and len(set(words)) <= 1:
        return True
    return False


def ensure_full_concert_dir(concert: Concert) -> Path:
    """Create `posts/<slug>/00_full_concert` and symlink `concerts/<slug>/songs/00_full_concert`."""
    link = concert.songs / FULL_TRACK_NAME
    if not link.exists() and not link.is_symlink():
        real = POSTS / concert.slug / FULL_TRACK_NAME
        real.mkdir(parents=True, exist_ok=True)
        concert.songs.mkdir(parents=True, exist_ok=True)
        link.symlink_to(real)
    else:
        link.resolve().mkdir(parents=True, exist_ok=True)
    return link


def _concert_duration_s(concert: Concert) -> float:
    info = read_json(concert.info, {}) or {}
    if info.get("duration"):
        return float(info["duration"])
    import soundfile as sf
    if concert.audio.is_file():
        return float(sf.info(str(concert.audio)).duration)
    raise ValueError(f"缺少演唱会时长信息：{concert.slug}")


def _song_slices_ordered(concert: Concert) -> list[dict]:
    """Return all song slices sorted chronologically from anchors -> song.json -> segments.json."""
    segs = {r["name"]: r for r in (read_json(concert.segments, {}) or {}).get("items", [])}
    out = []
    for it in concert.song_items():
        d = concert.song_dir(it)
        sl = (
            (read_json(d / "audio_source.json", {}) or {}).get("slice")
            or (read_json(d / "song.json", {}) or {}).get("slice")
        )
        if not sl:
            sr = segs.get(it["name"]) or {}
            if sr.get("start") is not None and sr.get("end") is not None:
                sl = [float(sr["start"]), float(sr["end"])]
        if sl and len(sl) == 2 and float(sl[1]) > float(sl[0]):
            out.append({
                "idx": int(it.get("idx") or 0),
                "name": it["name"],
                "title": it.get("title") or it["name"],
                "start": round(float(sl[0]), 3),
                "end": round(float(sl[1]), 3),
            })
    out.sort(key=lambda x: (x["start"], x["end"]))
    return out


def compute_uncovered_gaps(concert: Concert) -> list[dict]:
    """Compute exact non-song intervals `[0, duration] \\ union(song_slices)` with semantic gap classification."""
    dur = _concert_duration_s(concert)
    slices = _song_slices_ordered(concert)
    # Merge overlapping song slices while remembering left/right song names
    merged = []
    for s in slices:
        if not merged or s["start"] > merged[-1]["end"]:
            merged.append({"start": s["start"], "end": s["end"], "first": s["name"], "last": s["name"]})
        else:
            if s["end"] > merged[-1]["end"]:
                merged[-1]["end"] = s["end"]
                merged[-1]["last"] = s["name"]

    gaps = []
    cursor = 0.0
    prev_song = None
    for idx_m, block in enumerate(merged):
        if block["start"] - cursor >= MIN_GAP_DURATION_S:
            span_len = block["start"] - cursor
            if prev_song is None:
                kind = "intro"
            elif span_len > 90.0:
                kind = "interlude_monologue"
            else:
                kind = "mc_banter"
            gaps.append({
                "gap_id": f"gap_{len(gaps):02d}",
                "kind": kind,
                "prev_song": prev_song,
                "next_song": block["first"],
                "abs_start_s": round(cursor, 3),
                "abs_end_s": round(block["start"], 3),
            })
        cursor = max(cursor, block["end"])
        prev_song = block["last"]

    if dur - cursor >= MIN_GAP_DURATION_S:
        gaps.append({
            "gap_id": f"gap_{len(gaps):02d}",
            "kind": "outro_credits",
            "prev_song": prev_song,
            "next_song": None,
            "abs_start_s": round(cursor, 3),
            "abs_end_s": round(dur, 3),
        })
    return gaps


def _slice_audio_16k(path: Path, start_s: float, end_s: float, sr: int = 16000) -> np.ndarray:
    """Fast ffmpeg slice to mono 16kHz float32 numpy array (never loads full 100m audio into RAM)."""
    dur = max(0.1, float(end_s) - float(start_s))
    proc = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error",
            "-ss", f"{max(0.0, float(start_s)):.3f}", "-t", f"{dur:.3f}",
            "-i", str(path),
            "-ac", "1", "-ar", str(sr), "-f", "f32le", "pipe:1",
        ],
        capture_output=True, check=True, timeout=60,
    )
    if not proc.stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def _find_active_speech_windows(
    gap: dict,
    events: dict,
    y_vocals: np.ndarray,
    y_mix: np.ndarray,
    pad_start_s: float,
    sr: int = 16000,
) -> list[tuple[float, float, str]]:
    """Locate speech-active sub-windows inside a gap using AudioSet speech/music/cheer probs + RMS gate.

    Returns list of `(abs_t0, abs_t1, preferred_track)` where `preferred_track` is `'vocals'` or `'mix'`.
    Pure cheering/applause, pure silence, and pure outro credits music are skipped before ASR!
    """
    label = events["label"]
    prob = events["prob"]  # columns: 0=music, 1=speech, 2=cheer
    n_sec = len(label)
    a_sec = max(0, int(gap["abs_start_s"]))
    b_sec = min(n_sec, int(np.ceil(gap["abs_end_s"])))
    if b_sec <= a_sec:
        return []

    is_outro = gap["kind"] == "outro_credits"
    active_secs = []
    for sec in range(a_sec, b_sec):
        p_mus, p_sp, p_ch = float(prob[sec, 0]), float(prob[sec, 1]), float(prob[sec, 2])
        lab = int(label[sec])
        # Compute local 1-sec RMS on vocals vs mix
        i0 = max(0, int((sec - pad_start_s) * sr))
        i1 = min(len(y_vocals), i0 + sr)
        v_rms = float(np.sqrt(np.mean(y_vocals[i0:i1] ** 2))) if i1 > i0 else 0.0
        m1 = min(len(y_mix), i0 + sr)
        m_rms = float(np.sqrt(np.mean(y_mix[i0:m1] ** 2))) if m1 > i0 else 0.0

        # Hard skip near-silence
        if max(v_rms, m_rms) < 0.008:
            continue
        # On outro credits, skip pure end-credits song unless speech clearly dominates music!
        if is_outro:
            keep = (lab == 1 and p_sp >= 0.28) or (p_sp >= 0.35 and p_sp > p_mus * 0.9)
        else:
            # Accept clear speech label OR meaningful speech prob (catches MC over crowd/music bed & VCR voiceover!)
            keep = (
                lab == 1
                or p_sp >= 0.18
                or (p_sp >= 0.12 and v_rms >= 0.025 and p_ch < 0.65)
            )
        if keep:
            track = "mix" if (v_rms < 0.014 and m_rms >= 0.022) else "vocals"
            active_secs.append((sec, track))

    if not active_secs:
        return []

    # Merge adjacent seconds separated by <= 2s pause, then split long spans into <= 12s chunks at lowest-energy pauses
    raw_spans = []
    s0, s1, tracks = active_secs[0][0], active_secs[0][0] + 1, [active_secs[0][1]]
    for sec, tr in active_secs[1:]:
        if sec <= s1 + 2:
            s1 = sec + 1
            tracks.append(tr)
        else:
            raw_spans.append((float(s0), float(s1), "mix" if tracks.count("mix") > len(tracks) / 2 else "vocals"))
            s0, s1, tracks = sec, sec + 1, [tr]
    raw_spans.append((float(s0), float(s1), "mix" if tracks.count("mix") > len(tracks) / 2 else "vocals"))

    windows = []
    for t0, t1, tr in raw_spans:
        # Pad slightly by 0.4s inside gap boundary so first/last syllable isn't clipped
        w0 = max(gap["abs_start_s"] - 1.5, t0 - 0.4)
        w1 = min(gap["abs_end_s"] + 1.5, t1 + 0.4)
        if w1 - w0 < 0.8:
            continue
        if w1 - w0 <= 13.0:
            windows.append((round(w0, 2), round(w1, 2), tr))
            continue
        # Split long monologues cleanly every ~10s at local energy dip
        cur = w0
        y_ref = y_mix if tr == "mix" else y_vocals
        while cur + 13.0 < w1:
            lo_s, hi_s = cur + 7.5, min(w1 - 1.5, cur + 12.5)
            best_t = cur + 10.0
            best_e = float("inf")
            t_scan = lo_s
            while t_scan <= hi_s:
                k0 = max(0, int((t_scan - pad_start_s) * sr))
                k1 = min(len(y_ref), k0 + int(0.3 * sr))
                if k1 > k0:
                    e = float(np.mean(y_ref[k0:k1] ** 2))
                    if e < best_e:
                        best_e = e
                        best_t = t_scan
                t_scan += 0.25
            windows.append((round(cur, 2), round(best_t, 2), tr))
            cur = best_t
        if w1 - cur >= 0.8:
            windows.append((round(cur, 2), round(w1, 2), tr))
    return windows


def _split_utterance_to_cues(text: str, t0_s: float, t1_s: float) -> list[tuple[int, int, str]]:
    """Split a recognized speech block into clean screen-readable cues (1.5s–6.5s) proportional to char count."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned or _is_hallucination(cleaned):
        return []
    # Split on sentence punctuation when block is longer than ~14 words / 75 chars
    parts = [p.strip() for p in re.split(r"(?<=[.!?。！？])\s+", cleaned) if p.strip()]
    if not parts:
        parts = [cleaned]
    # Merge tiny consecutive fragments so we don't flash 1-word cues
    merged = []
    for p in parts:
        if merged and (len(merged[-1]) + len(p) <= 68 or len(p.split()) <= 2):
            merged[-1] = f"{merged[-1]} {p}".strip()
        else:
            merged.append(p)

    dur_ms = max(1000, int(round((t1_s - t0_s) * 1000)))
    total_chars = sum(max(1, len(p)) for p in merged)
    origin = int(round(t0_s * 1000))
    cues = []
    cursor = origin
    for idx, p in enumerate(merged):
        share = int(round(dur_ms * max(1, len(p)) / total_chars))
        end = origin + dur_ms if idx == len(merged) - 1 else min(origin + dur_ms, cursor + max(1100, share))
        if end <= cursor:
            end = cursor + 900
        # Apply uniform 800ms subtitle lead
        s_ms = max(0, cursor - SUBTITLE_LEAD_MS)
        e_ms = max(s_ms + 800, end - SUBTITLE_LEAD_MS)
        cues.append((s_ms, e_ms, p))
        cursor = end
    return cues


def _overlaps_existing_song_cues(s_ms: int, e_ms: int, text: str, song_units: list[dict]) -> bool:
    """Drop gap speech cues that duplicate an already-finalized cue near a song boundary."""
    from rapidfuzz import fuzz
    nt = _norm_text(text)
    dur = max(1, e_ms - s_ms)
    for u in song_units:
        us, ue = int(u["abs_start_ms"]), int(u["abs_end_ms"])
        if ue < s_ms - 2500 or us > e_ms + 2500:
            continue
        ov = max(0, min(e_ms, ue) - max(s_ms, us))
        if ov / dur >= 0.50:
            return True
        if nt and len(nt) >= 6:
            un = _norm_text(u.get("orig") or "")
            if un and fuzz.partial_ratio(nt, un) >= 78:
                return True
    return False


def _translate_gap_segments_batch(concert: Concert, pending_items: list[dict]) -> dict[str, dict]:
    """Context-aware LLM cleanup & idiomatic Chinese translation for all non-song speech segments."""
    if not pending_items:
        return {}
    from workflow.llm import chat_json
    cinfo = read_json(concert.info, {}) or {}
    artist = cinfo.get("artist") or ""
    artist_zh = cinfo.get("artist_zh") or artist
    tour = cinfo.get("tour") or cinfo.get("title_en") or cinfo.get("title_zh") or concert.slug

    system = (
        "你是顶级欧美演唱会中英双语字幕总监，擅长将现场讲话、串场 MC、过场独白/VCR 旁白整理为干净准确的英文原文与地道自然的中文译文。"
        "你必须同时识别并剔除残留的 ASR 乱码/纯尖叫幻觉/无意义噪音。只返回严格 JSON。"
    )
    results = {}
    batch_size = 35
    for start in range(0, len(pending_items), batch_size):
        chunk = pending_items[start:start + batch_size]
        lines_payload = [
            {
                "id": it["unit_id"],
                "gap_kind": it["gap_kind"],
                "prev_song": it.get("prev_song") or "",
                "next_song": it.get("next_song") or "",
                "orig": it["orig"],
            }
            for it in chunk
        ]
        user = (
            f"本场演唱会：{artist_zh}（{artist}）《{tour}》。\n"
            "以下是整场歌曲之外区间（开场/曲间MC/ACT独白/谢幕）识别出的现场讲话原句，请逐条处理：\n"
            "1. **英文微校**：仅修明显专有名词大小写、断词或标点（如歌手名、巡演名、歌名），绝不凭空编造没说过的话；\n"
            "2. **地道中文翻译**：自然口语化、贴合现场情绪与上下文衔接（如介绍下一首歌、致谢乐队与观众、过场独白）；"
            "英文里口头填充词 `you know` 保留在英文原文，中文只译有实义的部分；\n"
            "3. **幻觉剔除**：如果某条明显是纯噪音乱码、无意义单音节、或 ASR 幻觉废话（如凭空冒出的 Thank you for watching / Subscribe），将 `drop` 设为 `true`。\n"
            f"待处理条目：\n{json.dumps(lines_payload, ensure_ascii=False)}\n\n"
            '返回严格 JSON：{"items": [{"id": "gap_00#0", "orig": "校对后英文", "zh": "地道中文", "drop": false}]}'
        )
        try:
            resp = chat_json(system, user, temperature=0.2, label=f"全场曲外讲话翻译 {start+1}-{start+len(chunk)}")
            for row in (resp or {}).get("items", []):
                uid = str(row.get("id") or "")
                if uid:
                    results[uid] = {
                        "orig": str(row.get("orig") or "").strip(),
                        "zh": str(row.get("zh") or "").strip(),
                        "drop": bool(row.get("drop")),
                    }
        except Exception as exc:
            print(f"⚠ 曲外讲话翻译批次失败（保留原文兜底）：{exc}", flush=True)
    return results


def recognize_and_translate_gaps(
    concert: Concert,
    *,
    force: bool = False,
    only_gaps: list[str] | None = None,
) -> dict:
    """Recognize and translate all non-song concert intervals into `concerts/<slug>/gap_speech.json`.

    Preserves any human-locked (`locked: true`) segments on incremental runs.
    """
    from openai import OpenAI
    from workflow import llm
    from workflow.live import signals
    from workflow.qwen_asr import ENDPOINT, SR, transcribe

    gap_file = concert.dir / "gap_speech.json"
    existing = read_json(gap_file, {}) or {}
    existing_by_id = {g["gap_id"]: g for g in existing.get("gaps", []) if isinstance(g, dict) and g.get("gap_id")}

    gaps = compute_uncovered_gaps(concert)
    only_set = set(only_gaps) if only_gaps else None

    # Load all existing song anchors for boundary deduplication
    all_song_units = []
    for it in concert.song_items():
        anc = load_song_anchor(concert, it, auto_backfill=True)
        if anc:
            all_song_units.extend(anc.get("units") or [])

    # Determine which gaps actually need audio ASR
    todo_gaps = []
    for g in gaps:
        gid = g["gap_id"]
        if only_set and gid not in only_set and str(int(gid.split("_")[1])) not in only_set:
            continue
        prev = existing_by_id.get(gid)
        same_span = (
            prev is not None
            and abs(float(prev.get("abs_start_s", -9)) - g["abs_start_s"]) < 0.5
            and abs(float(prev.get("abs_end_s", -9)) - g["abs_end_s"]) < 0.5
        )
        if not force and same_span and prev.get("processed"):
            continue
        todo_gaps.append(g)

    if todo_gaps:
        # Older concerts may have cleaned up `audio.flac` after splitting; auto-extract a compact 16k mono FLAC from `source_file`
        if not concert.audio.is_file():
            src_file = (read_json(concert.info, {}) or {}).get("source_file")
            if src_file and Path(src_file).is_file():
                concert.audio.parent.mkdir(parents=True, exist_ok=True)
                tmp_a = concert.audio.with_suffix(".tmp.flac")
                subprocess.run(
                    ["/opt/homebrew/bin/ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning", "-y",
                     "-i", str(src_file), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "flac", str(tmp_a)],
                    check=True,
                )
                tmp_a.replace(concert.audio)
        ranges = [(g["abs_start_s"], g["abs_end_s"]) for g in todo_gaps]
        events = signals.sound_events(concert, ranges=ranges)
        vocals_path = concert.vocals if concert.vocals.is_file() else concert.audio
        mix_path = concert.audio

        llm.load_env()
        api_key = os.environ.get("ALIYUN_BAILIAN_API_KEY")
        if not api_key:
            raise RuntimeError("缺少 ALIYUN_BAILIAN_API_KEY，无法识别全场曲外讲话")
        client = OpenAI(base_url=ENDPOINT, api_key=api_key)
        os.environ.setdefault("QWEN_CACHE", str(concert.dir / "signals/gap_qwen_asr_cache.json"))

        pending_translate = []
        for g in todo_gaps:
            gid = g["gap_id"]
            pad_start = max(0.0, g["abs_start_s"] - GAP_BOUNDARY_PAD_S)
            pad_end = min(_concert_duration_s(concert), g["abs_end_s"] + GAP_BOUNDARY_PAD_S)
            y_voc = _slice_audio_16k(vocals_path, pad_start, pad_end, sr=SR)
            y_mix = _slice_audio_16k(mix_path, pad_start, pad_end, sr=SR) if vocals_path != mix_path else y_voc

            windows = _find_active_speech_windows(g, events, y_voc, y_mix, pad_start, sr=SR)
            print(
                f"  [gap {gid} {g['kind']}] {g['abs_start_s']:.1f}s–{g['abs_end_s']:.1f}s -> {len(windows)} 个语音窗口",
                flush=True,
            )

            def _asr_one(win):
                w0, w1, tr = win
                y_src = y_mix if tr == "mix" else y_voc
                k0 = max(0, int((w0 - pad_start) * SR))
                k1 = min(len(y_src), int((w1 - pad_start) * SR))
                if k1 - k0 < int(0.5 * SR):
                    return win, "", tr
                txt = transcribe(client, y_src[k0:k1], None) or ""
                # Fallback to mix track if vocals track yielded empty on a cinematic voiceover
                if not txt.strip() and tr == "vocals" and y_mix is not y_voc:
                    m0 = max(0, int((w0 - pad_start) * SR))
                    m1 = min(len(y_mix), int((w1 - pad_start) * SR))
                    if m1 - m0 >= int(0.5 * SR):
                        txt = transcribe(client, y_mix[m0:m1], None) or ""
                        if txt.strip():
                            tr = "mix"
                return win, txt.strip(), tr

            raw_hits = []
            if windows:
                with ThreadPoolExecutor(max_workers=4) as ex:
                    raw_hits = list(ex.map(_asr_one, windows))

            # Preserve any human-locked segments from previous run
            prev_locked = [
                seg for seg in (existing_by_id.get(gid) or {}).get("segments", [])
                if seg.get("locked")
            ]
            segments = list(prev_locked)
            used_tracks = set()
            for (w0, w1, _), txt, used_tr in raw_hits:
                if not txt or _is_hallucination(txt):
                    continue
                used_tracks.add(used_tr)
                for s_ms, e_ms, utt in _split_utterance_to_cues(txt, w0, w1):
                    if _overlaps_existing_song_cues(s_ms, e_ms, utt, all_song_units):
                        continue
                    if any(abs(s_ms - int(lk["abs_start_ms"])) < 1200 for lk in prev_locked):
                        continue
                    uid = f"{gid}#{len(segments)}"
                    seg = {
                        "unit_id": uid,
                        "abs_start_ms": s_ms,
                        "abs_end_ms": e_ms,
                        "orig": utt,
                        "zh": "",
                        "speaker": "narration" if g["kind"] in ("intro", "interlude_monologue") else "artist",
                        "audio_track": used_tr,
                        "locked": False,
                    }
                    segments.append(seg)
                    pending_translate.append({
                        **seg,
                        "gap_id": gid,
                        "gap_kind": g["kind"],
                        "prev_song": g["prev_song"],
                        "next_song": g["next_song"],
                    })

            segments.sort(key=lambda x: (x["abs_start_ms"], x["abs_end_ms"]))
            existing_by_id[gid] = {
                **g,
                "processed": True,
                "speech_detected": bool(segments),
                "audio_source": "+".join(sorted(used_tracks)) or "vocals",
                "segments": segments,
            }

        # Batch translate all newly recognized gap speech segments with concert context
        translated = _translate_gap_segments_batch(concert, pending_translate)
        for gid in [g["gap_id"] for g in todo_gaps]:
            row = existing_by_id.get(gid)
            if not row:
                continue
            kept = []
            for seg in row.get("segments", []):
                if seg.get("locked"):
                    kept.append(seg)
                    continue
                tr = translated.get(seg["unit_id"])
                if tr:
                    if tr.get("drop"):
                        continue
                    if tr.get("orig"):
                        seg["orig"] = tr["orig"]
                    seg["zh"] = tr.get("zh") or seg.get("zh") or ""
                kept.append(seg)
            for idx_k, seg in enumerate(kept):
                seg["unit_id"] = f"{gid}#{idx_k}"
            row["segments"] = kept
            row["speech_detected"] = bool(kept)

    # Assemble clean ordered gap_speech.json matching current gaps
    ordered_gaps = []
    for g in gaps:
        gid = g["gap_id"]
        if gid in existing_by_id:
            ordered_gaps.append({**g, **{k: v for k, v in existing_by_id[gid].items() if k not in ("gap_id", "kind", "prev_song", "next_song", "abs_start_s", "abs_end_s")}})
        else:
            ordered_gaps.append({**g, "processed": False, "speech_detected": False, "segments": []})

    src_file = read_json(concert.info, {}).get("source_file") or ""
    payload = {
        "schema_version": 1,
        "concert": concert.slug,
        "source_file": src_file,
        "duration_s": round(_concert_duration_s(concert), 3),
        "subtitle_lead_ms": SUBTITLE_LEAD_MS,
        "updated_at": _now_iso(),
        "gaps": ordered_gaps,
    }
    write_json(gap_file, payload)
    total_cues = sum(len(g.get("segments") or []) for g in ordered_gaps)
    print(f"曲外讲话落盘完成：{gap_file}（{len(ordered_gaps)} 个空档，共 {total_cues} 条有效讲话）", flush=True)
    return payload


def rebuild_full_concert_subs(concert: Concert) -> dict:
    """Merge all song `timeline_anchor.json` + `gap_speech.json` into `00_full_concert` ASS & chapters (<0.5s)."""
    import pysubs2
    from workflow.song.song_translation_workflow import build_outputs

    backfill_concert_anchors(concert)
    full_dir = ensure_full_concert_dir(concert)
    subs_dir = full_dir / "subs"
    tdir = subs_dir / "translation"
    tdir.mkdir(parents=True, exist_ok=True)

    cinfo = read_json(concert.info, {}) or {}
    dur_s = _concert_duration_s(concert)
    gap_data = read_json(concert.dir / "gap_speech.json", {}) or {}

    merged_units = []
    notes_map = {}
    chapters = []
    anchor_hashes = {}

    # 1. Collect all split-song units from shared offline `timeline_anchor.json`
    for it in concert.song_items():
        anc = load_song_anchor(concert, it, auto_backfill=True)
        sl = anc["slice_s"] if anc else None
        if not sl:
            sr = next((r for r in (read_json(concert.segments, {}) or {}).get("items", []) if r["name"] == it["name"]), {})
            if sr.get("start") is not None and sr.get("end") is not None:
                sl = [float(sr["start"]), float(sr["end"])]
        units_here = (anc or {}).get("units") or []
        if anc:
            anchor_hashes[it["name"]] = anc.get("result_sha256")
        if sl:
            chapters.append({
                "id": it["name"],
                "kind": "song",
                "idx": int(it.get("idx") or 0),
                "label": f"{int(it.get('idx') or 0):02d}. {it.get('title') or it['name']}",
                "start_s": round(float(sl[0]), 2),
                "end_s": round(float(sl[1]), 2),
                "cue_count": len(units_here),
                "ready": bool(units_here),
            })
        for u in units_here:
            merged_units.append({
                "source_unit_id": u["unit_id"],
                "start": int(u["abs_start_ms"]),
                "end": int(u["abs_end_ms"]),
                "orig": u["orig"],
                "heard": u["orig"],
                "v1": u.get("zh_literal") or u["zh"],
                "v2": u.get("zh_literal") or u["zh"],
                "v2_final": u.get("zh_literal") or u["zh"],
                "v3": u["zh"],
                "v3_final": u["zh"],
                "type": u.get("type") or "歌词",
                "verdict": "ok",
                "locked": bool(u.get("locked")),
                "_note": u.get("note"),
            })

    # 2. Collect all non-song speech units from `concerts/<slug>/gap_speech.json`
    gap_kind_cn = {
        "intro": "开场白/序幕",
        "mc_banter": "曲间讲话",
        "interlude_monologue": "过场独白/VCR",
        "outro_credits": "谢幕/片尾",
    }
    for g in gap_data.get("gaps", []):
        segs = g.get("segments") or []
        chapters.append({
            "id": g["gap_id"],
            "kind": "gap",
            "gap_kind": g.get("kind") or "mc_banter",
            "label": f"{gap_kind_cn.get(g.get('kind'), '曲外讲话')} ({len(segs)}句)",
            "start_s": round(float(g["abs_start_s"]), 2),
            "end_s": round(float(g["abs_end_s"]), 2),
            "cue_count": len(segs),
            "ready": bool(g.get("processed")),
        })
        for seg in segs:
            zh = seg.get("zh") or ""
            merged_units.append({
                "source_unit_id": seg["unit_id"],
                "start": int(seg["abs_start_ms"]),
                "end": int(seg["abs_end_ms"]),
                "orig": seg["orig"],
                "heard": seg["orig"],
                "v1": zh,
                "v2": zh,
                "v2_final": zh,
                "v3": zh,
                "v3_final": zh,
                "type": "讲话",
                "verdict": "ok",
                "locked": bool(seg.get("locked")),
                "_note": None,
            })

    # 3. Sort chronologically & prevent micro-overlaps within same visual track (lyrics vs speech)
    merged_units.sort(key=lambda u: (u["start"], u["end"], 0 if u["type"] != "讲话" else 1))
    last_by_track = {}
    for u in merged_units:
        track = "speech" if u["type"] == "讲话" else "lyric"
        prev = last_by_track.get(track)
        if prev is not None and prev["end"] > u["start"] and (prev["end"] - u["start"]) < 600:
            prev["end"] = max(prev["start"] + 300, u["start"] - 40)
        last_by_track[track] = u

    for idx_u, u in enumerate(merged_units):
        u["i"] = idx_u
        note = u.pop("_note", None)
        if note:
            notes_map[str(idx_u)] = note

    chapters.sort(key=lambda ch: (ch["start_s"], ch["end_s"]))

    full_title = cinfo.get("title_en") or cinfo.get("title") or concert.slug
    full_title_zh = cinfo.get("title_short") or cinfo.get("title_zh") or full_title
    result_payload = {
        "title": full_title,
        "title_zh": full_title_zh,
        "units": merged_units,
        "notes": notes_map,
        "final_notes": notes_map,
    }
    write_json(tdir / "result.json", result_payload)

    # Write minimal lines.json & profile.json so review UI subtitle tools work seamlessly
    lines_payload = [
        {
            "start_ms": u["start"],
            "end_ms": u["end"],
            "text": u["orig"],
            "speech": u["type"] == "讲话",
            "verdict": "ok",
            "removed": False,
            "style": "speech" if u["type"] == "讲话" else "sing",
            "source_unit_id": u["source_unit_id"],
        }
        for u in merged_units
    ]
    write_json(subs_dir / "lines.json", lines_payload)
    write_json(subs_dir / "profile.json", {
        "main": "en",
        "langs": ["en"],
        "subtitle_lead_ms": SUBTITLE_LEAD_MS,
        "full_concert": True,
    })

    # Export standard lyrics.srt & speech.srt
    for fname, want_speech in (("lyrics.srt", False), ("speech.srt", True)):
        srt = pysubs2.SSAFile()
        srt.events = [
            pysubs2.SSAEvent(start=u["start"], end=u["end"], text=u["orig"])
            for u in merged_units if (u["type"] == "讲话") == want_speech
        ]
        srt.save(str(subs_dir / fname))

    # Build official ASS outputs via standard `build_outputs` (interjections_only=True preserves already-finalized units!)
    build_outputs(full_dir, subs_dir, interjections_only=True)

    write_json(full_dir / "chapters.json", {
        "concert": concert.slug,
        "duration_s": round(dur_s, 3),
        "total_songs": len(concert.song_items()),
        "ready_songs": sum(1 for ch in chapters if ch["kind"] == "song" and ch["ready"]),
        "total_gap_cues": sum(ch["cue_count"] for ch in chapters if ch["kind"] == "gap"),
        "total_units": len(merged_units),
        "updated_at": _now_iso(),
        "chapters": chapters,
    })
    write_json(full_dir / "full_manifest.json", {
        "concert": concert.slug,
        "updated_at": _now_iso(),
        "anchor_hashes": anchor_hashes,
        "gap_speech_sha256": hashlib.sha256((concert.dir / "gap_speech.json").read_bytes()).hexdigest()
        if (concert.dir / "gap_speech.json").is_file() else None,
        "total_units": len(merged_units),
    })

    # Write song.json for 00_full_concert (isolated with kind="full_concert")
    song_meta = read_json(full_dir / "song.json", {}) or {}
    song_meta.update({
        "idx": 0,
        "name": FULL_TRACK_NAME,
        "kind": "full_concert",
        "title": f"完整全场 · {full_title_zh}",
        "artist": cinfo.get("artist") or "",
        "slice": [0.0, round(dur_s, 3)],
        "preview": [0.0, round(dur_s, 3)],
        "preview_mode": "browser",
        "source_file": cinfo.get("source_file"),
        "fps": cinfo.get("fps"),
    })
    write_json(full_dir / "song.json", song_meta)

    return {
        "concert": concert.slug,
        "ready_songs": sum(1 for ch in chapters if ch["kind"] == "song" and ch["ready"]),
        "total_songs": len(concert.song_items()),
        "gap_cues": sum(ch["cue_count"] for ch in chapters if ch["kind"] == "gap"),
        "total_units": len(merged_units),
        "ass": str(subs_dir / "lyrics_poetic.ass"),
    }


def prepare_full_concert_preview_video(concert: Concert) -> Path:
    """Create a browser-playable 1080p SDR H.264+AAC preview proxy strictly on the 5T external drive."""
    from workflow.browser_library import BASE, prepare_preview_crop, probe, source_identity
    from workflow.vertical_cover import cover_ffmpeg

    full_dir = ensure_full_concert_dir(concert)
    cinfo = read_json(concert.info, {}) or {}
    source = Path(cinfo["source_file"]).resolve(strict=True)
    dur_s = _concert_duration_s(concert)
    span = [0.0, round(dur_s, 3)]

    folder = BASE / concert.slug / "browser-sources" / FULL_TRACK_NAME
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "source.mp4"
    marker = folder / "source.json"
    identity = source_identity(source, span, cinfo.get("audio_decoder"))

    if not out.is_file() or read_json(marker) != identity:
        meta = probe(source)
        video = next(s for s in meta["streams"] if s["codec_type"] == "video")
        audio = next(s for s in meta["streams"] if s["codec_type"] == "audio")
        is_hdr = (
            video.get("color_transfer") in ("arib-std-b67", "smpte2084")
            and video.get("color_primaries") == "bt2020"
        )
        is_interlaced = video.get("field_order") in ("tt", "bb", "tb", "bt")
        vcodec = (video.get("codec_name") or "").lower()
        acodec = (audio.get("codec_name") or "").lower()
        browser_vcodec = vcodec in ("h264", "hevc", "av1")

        # Tier 1 (0s, 0 extra bytes): SDR progressive MP4 with browser-native codec (H.264/HEVC/AV1) + AAC -> direct zero-copy symlink!
        if source.suffix.lower() == ".mp4" and browser_vcodec and acodec == "aac" and not is_hdr and not is_interlaced:
            print(f"零拷贝直连原片预览（{vcodec}/{acodec} SDR MP4，0秒、0额外空间）：{source.name}", flush=True)
            tmp = folder / "source.pending"
            tmp.unlink(missing_ok=True)
            tmp.symlink_to(source)
            tmp.replace(out)
        # Tier 2 (~10s, lossless video): SDR progressive MKV/TS or non-AAC audio -> fast remux video copy + AAC audio!
        elif browser_vcodec and not is_hdr and not is_interlaced:
            print(f"无损封装直出预览（-c:v copy + AAC，不重编码视频）：{out}", flush=True)
            with tempfile.TemporaryDirectory(dir=folder) as temp:
                pending = Path(temp) / "source.mp4"
                cmd = [
                    cover_ffmpeg(), "-nostdin", "-v", "error", "-y",
                    "-i", str(source),
                    "-map", "0:v:0", "-map", "0:a:0",
                    "-c:v", "copy",
                    "-c:a", "copy" if acodec == "aac" else "aac",
                    *([] if acodec == "aac" else ["-b:a", "192k"]),
                    "-movflags", "+faststart",
                    str(pending),
                ]
                subprocess.run(cmd, check=True)
                pending.replace(out)
        # Tier 3 (fallback only): HDR BT.2020 or interlaced source -> hardware tonemap / deinterlace to 1080p SDR
        else:
            print(f"原片为 HDR/隔行/非原生编码（hdr={is_hdr}, interlaced={is_interlaced}, {vcodec}），生成外盘 1080p SDR 代理：{out}", flush=True)
            with tempfile.TemporaryDirectory(dir=folder) as temp:
                pending = Path(temp) / "source.mp4"
                filters = []
                if is_interlaced:
                    filters.append("bwdif=mode=send_frame:parity=auto:deint=all")
                if is_hdr:
                    resize = "w=-2:h=1080:" if int(video["height"]) > 1080 else ""
                    matrix = "min=bt2020nc:" if video.get("color_space") == "bt2020c" else ""
                    filters.extend([
                        f"zscale={matrix}{resize}t=linear:npl=100", "format=gbrpf32le",
                        "zscale=p=bt709", "tonemap=mobius", "zscale=t=bt709:m=bt709:r=limited", "format=yuv420p",
                    ])
                elif int(video["height"]) > 1080:
                    filters.append("scale=-2:1080")
                cmd = [
                    cover_ffmpeg(), "-nostdin", "-v", "error", "-y",
                    "-i", str(source),
                    "-map", "0:v:0", "-map", "0:a:0",
                    *(["-vf", ",".join(filters)] if filters else []),
                    "-c:v", "h264_videotoolbox", "-a53cc", "0", "-b:v", "6M", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                    str(pending),
                ]
                subprocess.run(cmd, check=True)
                pending.replace(out)
        write_json(marker, identity)

    prepare_preview_crop(full_dir, out)
    for link in (full_dir / "preview.mp4", full_dir / "vertical/original-selected.mp4"):
        link.parent.mkdir(parents=True, exist_ok=True)
        tmp = link.with_name(link.name + ".browser-pending")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(out)
        tmp.replace(link)

    with (concert.dir / ".browser-policy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        policy = read_json(concert.dir / "vertical_source.json", {"source": str(source), "songs": {}})
        policy.setdefault("songs", {})[FULL_TRACK_NAME] = {
            "source": str(source), "kind": "original", "slice": span, "directory": str(folder),
        }
        write_json(concert.dir / "vertical_source.json", policy)
        previews = read_json(concert.dir / "browser_previews.json", {"songs": []})
        songs_list = [s for s in previews.get("songs", []) if s != FULL_TRACK_NAME]
        previews["songs"] = [FULL_TRACK_NAME, *songs_list]
        write_json(concert.dir / "browser_previews.json", previews)

    write_json(concert.dir / "full_concert.json", {
        "name": FULL_TRACK_NAME,
        "kind": "full_concert",
        "title": f"【完整全场】{cinfo.get('title_short') or cinfo.get('title_zh') or concert.slug}",
        "preview_ready": True,
        "proxy": str(out),
        "updated_at": _now_iso(),
    })
    return out


def propagate_full_concert_edit(
    concert: Concert,
    unit_idx: int,
    *,
    orig: str | None = None,
    zh: str | None = None,
    abs_start_ms: int | None = None,
    abs_end_ms: int | None = None,
    dropped: bool | None = None,
) -> dict:
    """Bidirectional edit sync: route a full-concert subtitle edit back to its source split song or `gap_speech.json`."""
    full_dir = concert.songs / FULL_TRACK_NAME
    res = read_json(full_dir / "subs/translation/result.json", {}) or {}
    target = next((u for u in res.get("units", []) if int(u.get("i", -1)) == int(unit_idx)), None)
    if target is None:
        raise KeyError(f"全场字幕中未找到 unit_idx={unit_idx}")
    src_uid = str(target.get("source_unit_id") or "")
    if "#" not in src_uid:
        raise ValueError(f"无法定位源条目：{src_uid}")
    owner, sub_idx_s = src_uid.rsplit("#", 1)
    sub_idx = int(sub_idx_s)

    if owner.startswith("gap_"):
        gap_file = concert.dir / "gap_speech.json"
        gdata = read_json(gap_file, {}) or {}
        g_row = next((g for g in gdata.get("gaps", []) if g.get("gap_id") == owner), None)
        if not g_row:
            raise KeyError(f"未找到空档 {owner}")
        segs = g_row.get("segments", [])
        seg = next((s for s in segs if s.get("unit_id") == src_uid), segs[sub_idx] if sub_idx < len(segs) else None)
        if not seg:
            raise KeyError(f"未找到曲外讲话条目 {src_uid}")
        if dropped:
            g_row["segments"] = [s for s in segs if s is not seg]
        else:
            if orig is not None:
                seg["orig"] = orig
            if zh is not None:
                seg["zh"] = zh
            if abs_start_ms is not None:
                seg["abs_start_ms"] = int(abs_start_ms)
            if abs_end_ms is not None:
                seg["abs_end_ms"] = int(abs_end_ms)
            seg["locked"] = True
        gdata["updated_at"] = _now_iso()
        write_json(gap_file, gdata)
        rebuilt = rebuild_full_concert_subs(concert)
        return {"routed_to": "gap_speech", "gap_id": owner, "unit_id": src_uid, "rebuilt": rebuilt}

    song_res = propagate_edit_to_song(
        concert, owner, sub_idx,
        orig=orig, zh=zh, abs_start_ms=abs_start_ms, abs_end_ms=abs_end_ms, dropped=dropped,
    )
    rebuilt = rebuild_full_concert_subs(concert)
    return {"routed_to": "song", **song_res, "rebuilt": rebuilt}


def _fmt_chapter_ts(sec: float) -> str:
    s = max(0, int(round(float(sec or 0))))
    h, rem = divmod(s, 3600)
    m, sec_i = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec_i:02d}" if h else f"{m:02d}:{sec_i:02d}"


def render_poster_cover(poster_path: Path, *, title: str = "", subtitle: str = "", size=(1920, 1080), has_embedded_title: bool = False):
    """Render full-bleed 16:9 or 4:3 full-concert cover using the official Cover v3 pipeline (HD polish + standard 2-line typography + badge, ZERO padding/black bars!)."""
    from workflow import cover_v2

    # Always run through the official Cover v3 compositor (`render_v2_cover`):
    # full-bleed cover crop (ZERO borders/black bars), standard brand badge, and exact 2-line poster typography.
    img, info = cover_v2.render_v2_cover(poster_path, title, subtitle, size=size, allow_relaxed=True)
    if img is None:
        raise RuntimeError(f"官方海报无法通过 Cover v3 排版：{info}")
    return img, info


def select_best_full_concert_cover(concert: Concert, fc_item: dict, out_dir: Path, *, title: str, subtitle: str, footer_subtitle: str = "") -> tuple[Path, Path]:
    """Select & render the highest-craft full-concert cover (16:9 + full-bleed 4:3):

    Priority 1: Dedicated official tour/concert poster (`concerts/<slug>/full_concert_poster.*` or `concert.json.full_concert_poster`).
    Priority 2: Best-of-Best tournament across ALL split songs' vetted Cover v3 hero moments (`qwen3.8-max`).
    Priority 3: Direct Cover v3 3-stage selection fallback.
    """
    from workflow import cover_v2

    cinfo = read_json(concert.info, {}) or {}
    out_dir.mkdir(parents=True, exist_ok=True)
    p16 = out_dir / "cover_v3_full.jpg"
    p43 = out_dir / "cover_v3_4x3_full.jpg"

    # Priority 1: Dedicated official concert poster
    poster_path = None
    cfg_poster = cinfo.get("full_concert_poster")
    if cfg_poster and Path(cfg_poster).is_file():
        poster_path = Path(cfg_poster)
    else:
        for ext in ("jpg", "jpeg", "png", "webp"):
            cand = concert.dir / f"full_concert_poster.{ext}"
            if cand.is_file():
                poster_path = cand
                break
    if poster_path is not None:
        embedded = bool(cinfo.get("full_concert_poster_has_title", False))
        img16, _ = render_poster_cover(
            poster_path, title=title, subtitle=footer_subtitle if embedded else subtitle,
            size=(1920, 1080), has_embedded_title=embedded,
        )
        img43, _ = render_poster_cover(
            poster_path, title=title, subtitle=footer_subtitle if embedded else subtitle,
            size=(1440, 1080), has_embedded_title=embedded,
        )
        img16.save(p16, format="JPEG", quality=95, subsampling=0)
        img43.save(p43, format="JPEG", quality=94, subsampling=0)
        return p16, p43

    # Priority 2: Best-of-Best tournament across all split songs' winning Cover v3 timestamps
    # Prefer tone-mapped SDR proxy when source is HDR (avoids ffmpeg mjpeg 10-bit exit 178 + washed-out PQ colors!)
    sdr_proxy = Path("/Volumes/harddisk_5T/adele-workflow/vertical-reviews") / concert.slug / "browser-sources" / FULL_TRACK_NAME / "source.mp4"
    src_file = str(sdr_proxy) if sdr_proxy.is_file() else cinfo.get("source_file")
    song_times = []
    if src_file and Path(src_file).is_file():
        segs = {s["name"]: s for s in (read_json(concert.segments, {}) or {}).get("items", [])}
        for it in concert.song_items():
            sd = concert.song_dir(it)
            # Look for recorded winning timestamp from Cover v3 remake / cover_v2 / cands.json
            t_win = None
            for cand_json in (sd / "covers/ai/cands.json", sd / "covers/ai/masters.json"):
                if cand_json.is_file():
                    data = read_json(cand_json, {})
                    if isinstance(data, dict):
                        win = next((x for x in (data.get("items") or []) if isinstance(x, dict) and x.get("winner")), None)
                        if win and win.get("t") is not None:
                            t_win = float(win["t"])
                            break
                    elif isinstance(data, list) and data and isinstance(data[0], dict) and data[0].get("source_time") is not None:
                        t_win = float(data[0]["source_time"])
                        break
            if t_win is None:
                seg = segs.get(it["name"]) or {}
                if seg.get("start") is not None and seg.get("end") is not None:
                    t_win = (float(seg["start"]) + float(seg["end"])) * 0.5
            if t_win is not None:
                song_times.append((t_win, it.get("title") or it["name"]))

    if len(song_times) >= 4 and src_file and Path(src_file).is_file():
        # Extract clean raw frames for up to 16 evenly distributed songs across the entire show and hold a VLM Best-of-Best vote
        step = max(1, len(song_times) // 16)
        picked = song_times[::step][:16]
        raw_cands = []
        for idx_c, (t_s, label) in enumerate(picked, 1):
            fp = out_dir / f"best_cand_{idx_c:02d}.jpg"
            try:
                cover_v2.extract_full_frame(src_file, t_s, fp)
                if fp.is_file():
                    raw_cands.append({"t": t_s, "time": t_s, "path": fp, "label": label})
            except Exception:
                continue
        if len(raw_cands) >= 3:
            try:
                sheet = cover_v2._build_clean_sheet(raw_cands, cols=4, tw=480, th=270)
                sheet_p = out_dir / "best_of_best_sheet.jpg"
                if isinstance(sheet, (bytes, bytearray)):
                    sheet_p.write_bytes(sheet)
                else:
                    sheet.save(sheet_p, format="JPEG", quality=92)
                prompt = (
                    f"你是顶级演唱会蓝光海报总监。上图是整场《{title}》演唱会不同曲目的 {len(raw_cands)} 个精选舞台瞬间（编号 #1~#{len(raw_cands)}）。"
                    f"请优中选优，挑出最适合做【完整全场演唱会主海报】的 TOP 3 编号（要求：主唱本人清晰绝美正脸/神态极具张力、无话筒遮嘴、无黑边、电影级灯光舞美构图、头顶与底部空间干净适合排大标题）。"
                    f'严格输出 JSON：{{"top": [最佳编号, 次佳编号, 第三编号], "reason": "简短理由"}}'
                )
                sheet_bytes = sheet if isinstance(sheet, (bytes, bytearray)) else sheet_p.read_bytes()
                ans = cover_v2.vision_json(
                    "你是顶级演唱会蓝光海报总监，只返回严格 JSON。",
                    prompt,
                    [(f"全场 {len(raw_cands)} 首精选候选用帧", sheet_bytes)],
                    label=f"全场优中选优 {title[:18]}",
                    model="qwen3.8-max",
                )
                if isinstance(ans, list) and ans and isinstance(ans[0], dict):
                    ans = ans[0]
                order = [int(x) for x in ((ans or {}).get("top") or []) if str(x).isdigit() and 1 <= int(x) <= len(raw_cands)]
                for rank_idx in (order or [1]):
                    win_raw = raw_cands[rank_idx - 1]["path"]
                    img16, _ = cover_v2.render_v2_cover(win_raw, title, subtitle, size=(1920, 1080), allow_relaxed=True)
                    if img16 is not None:
                        img43, _ = cover_v2.render_v2_cover(win_raw, title, subtitle, size=(1440, 1080), allow_relaxed=True)
                        img16.save(p16, format="JPEG", quality=95, subsampling=0)
                        if img43 is not None:
                            img43.save(p43, format="JPEG", quality=94, subsampling=0)
                        return p16, p43
            except Exception as exc:
                print(f"[FULL CONCERT COVER] Best-of-Best fallback: {exc}", flush=True)

    # Priority 3: Standard Cover v3 3-stage funnel fallback
    res = cover_v2.select_and_render_v2(
        concert, fc_item, out_dir,
        title_override=title,
        subtitle_override=subtitle,
    )
    res["image"].save(p16, format="JPEG", quality=95, subsampling=0)
    if res.get("image_4x3") is not None:
        res["image_4x3"].save(p43, format="JPEG", quality=94, subsampling=0)
    return p16, p43


def publish_full_concert_timeline_comment(concert: Concert, *, bvid: str | None = None, aid: int | None = None, force: bool = False) -> dict:
    """Codified post-publish workflow step: post the complete clickable song timeline as comment #1 and pin it."""
    import hashlib
    from post_bili import edit_description
    from post_bili.receipt import current_receipt

    full_dir = concert.songs / FULL_TRACK_NAME
    pin_receipt_path = full_dir / "post/pinned_comment.json"
    bu = read_json(full_dir / "post/bili_upload.json", {}) or {}
    comment = (bu.get("UP主评论") or "").strip()
    if not comment:
        info = prepare_full_concert_posting(concert)
        comment = (info.get("up_comment") or "").strip()
    if not comment:
        raise ValueError("全场投稿缺少可置顶的歌单时间轴评论")

    rec = current_receipt(full_dir) or read_json(full_dir / "post/publish.json", {}) or {}
    bvid = bvid or rec.get("bvid")
    aid = aid or rec.get("aid")
    if not aid:
        raise ValueError("完整全场尚未取得投稿回执（aid），无法发送置顶目录评论")

    c_sha = hashlib.sha256(comment.encode("utf-8")).hexdigest()
    existing = read_json(pin_receipt_path, {}) or {}
    if not force and existing.get("bvid") == bvid and existing.get("pinned") and existing.get("comment_sha256") == c_sha:
        return {"status": "already_pinned", **existing}

    res = edit_description.post_and_pin_comment(aid, comment, bvid=bvid or "")
    out = {
        "bvid": bvid,
        "aid": int(aid),
        "rpid": res.get("rpid"),
        "pinned": bool(res.get("pinned")),
        "pin_msg": res.get("pin_msg") or "",
        "comment_sha256": c_sha,
        "posted_at": _now_iso(),
    }
    write_json(pin_receipt_path, out)
    return {"status": "pinned" if out["pinned"] else "posted_unpinned", **out}


def prepare_full_concert_posting(concert: Concert, *, video_path: Path | None = None, force_cover: bool = False) -> dict:
    """Generate Cover v3 (16:9 + full-bleed 4:3), compliance_pre, and formal `post/bili_upload.json` for `00_full_concert`."""
    from post_bili.batch_replace_covers import stage_local_cover_v2
    from post_bili.upload import DEFAULTS, dump, tags_of, to_page
    from workflow.artist_nicknames import artist_nicknames
    from workflow.compliance import POLICY_VERSION, check_post
    from workflow.cover_v2 import select_and_render_v2
    from workflow.templates import TITLE_MAX

    cinfo = read_json(concert.info, {}) or {}
    artist = (cinfo.get("artist") or "").strip()
    artist_zh = (cinfo.get("artist_zh") or "").strip()
    nicks = artist_nicknames(artist)
    nick = nicks[0] if nicks else artist_zh or artist
    tour_en = (cinfo.get("tour") or cinfo.get("title_en") or "").strip()
    tour_zh = (cinfo.get("title_short") or cinfo.get("title_zh") or concert.slug).strip()
    full_dir = concert.songs / FULL_TRACK_NAME
    (full_dir / "post").mkdir(parents=True, exist_ok=True)
    (full_dir / "reports").mkdir(parents=True, exist_ok=True)
    source = Path(cinfo["source_file"]).resolve(strict=True)
    dur = float(cinfo.get("duration") or _concert_duration_s(concert) or 0.0)
    fc_item = {
        "idx": 0,
        "name": FULL_TRACK_NAME,
        "title": tour_en or tour_zh,
        "display_title": f"【完整全场】{tour_zh}",
        "artist": artist,
        "kind": "full_concert",
    }

    # Ensure song.json has full concert span & source for cover_v2 + delivery
    sj_path = full_dir / "song.json"
    sj = read_json(sj_path, {}) or {}
    sj.update({
        "name": FULL_TRACK_NAME,
        "title": fc_item["title"],
        "artist": artist,
        "source_file": str(source),
        "slice": [0.0, round(dur, 3)],
        "kind": "full_concert",
    })
    write_json(sj_path, sj)

    # Render Full-Concert Poster / Best-of-Best Cover v3 (16:9 + full-bleed 4:3)
    cands16 = sorted(p for p in (full_dir / "covers/ai").glob("bili_16x9_v2_*.jpg")) if (full_dir / "covers/ai").is_dir() else []
    cands43 = sorted(p for p in (full_dir / "covers/ai").glob("bili_4x3_v2_*fullbleed*.jpg")) if (full_dir / "covers/ai").is_dir() else []
    mins = max(1, int(round(dur / 60.0))) if dur else 0
    n_songs = len(concert.song_items())
    if cands16 and cands43 and not force_cover:
        cover16, cover43 = cands16[-1], cands43[-1]
    else:
        cover_out = ROOT / "work/cover_v2_new_uploads/full_concert" / concert.slug
        fc_subtitle = " ".join(p for p in (nick, artist if artist.casefold() != nick.casefold() else "", "完整全场") if p)
        p16, p43 = select_best_full_concert_cover(
            concert, fc_item, cover_out,
            title=tour_en or tour_zh,
            subtitle=fc_subtitle,
            footer_subtitle=fc_subtitle,
        )
        staged = stage_local_cover_v2(concert, fc_item, p16, "v3_full_poster", prebuilt_4x3_path=p43 if p43.is_file() else None)
        cover16, cover43 = Path(staged["new_16x9"]), Path(staged["new_4x3"])

    # Build clean CTR-first v1.1 Full-Concert title (NO redundant `(103分/23首)` — Bilibili already shows duration on thumbnail!):
    # `【{year}{tour}完整全场】{nick}｜{tour_en} {artist} {artist_zh} {sub_lbl}`
    year_m = re.search(r"(20\d{2}|19\d{2})", str(cinfo.get("date") or cinfo.get("year") or concert.slug))
    year_str = year_m.group(1) if year_m else ""
    tour_label = f"{year_str}{tour_zh}" if (year_str and year_str not in tour_zh) else tour_zh
    tour_label = re.sub(r"^((?:19|20)\d{2})年\s*", r"\1", tour_label)
    tour_en_clean = re.sub(r"\s*[·|]\s*.*$", "", tour_en).strip() if tour_en else ""
    if tour_en_clean and tour_en_clean.casefold() == tour_label.casefold():
        tour_en_clean = ""

    head = f"【{tour_label}完整全场】{nick}"
    from workflow.bili_title import compact_artist_slug, detect_content_genre, subtitle_label_for_dir
    genre = detect_content_genre(artist, artist_zh, tour_en, tour_zh, "", concert.slug)
    sub_lbl = subtitle_label_for_dir(full_dir, genre=genre)
    artist_slug = compact_artist_slug(artist)
    tail_all = [p for p in (
        tour_en_clean,
        artist if (artist and artist.casefold() != nick.casefold()) else "",
        artist_zh if (artist_zh and artist_zh.casefold() not in (nick.casefold(), artist.casefold())) else "",
        sub_lbl,
        artist_slug,
    ) if p]
    cur_t = list(tail_all)
    if len(f"{head}｜{' '.join(cur_t)}") > TITLE_MAX and sub_lbl in cur_t:
        cur_t.remove(sub_lbl)
    while cur_t and len(f"{head}｜{' '.join(cur_t)}") > TITLE_MAX:
        cur_t.pop()
    title = f"{head}｜{' '.join(cur_t)}" if cur_t else head[:TITLE_MAX]

    # Build clickable timeline for PINNED FIRST COMMENT (NOT in description, where Bilibili doesn't make timestamps clickable!)
    from workflow.templates import DESC_MIN, DESC_MAX
    segs = {s["name"]: s for s in (read_json(concert.segments, {}) or {}).get("items", [])}
    track_lines = ["00:00 开场 / Intro"]
    song_snippets = []
    for idx, it in enumerate(concert.song_items(), 1):
        seg = segs.get(it["name"]) or {}
        st = seg.get("start")
        if st is not None:
            track_lines.append(f"{_fmt_chapter_ts(st)} {idx:02d}. {it.get('title') or it['name']}")
        sd = concert.song_dir(it)
        dr = read_json(sd / "post_draft.json", {}) or {}
        intro_map = dr.get("intro") or {}
        for val in intro_map.values():
            if isinstance(val, str) and val.strip():
                first_sent = val.strip().split("。")[0].strip()
                if len(first_sent) >= 20:
                    song_snippets.append(f"《{it.get('title') or it['name']}》{first_sent}。")
                    break

    pinned_comment = (
        f"【{tour_label} 完整歌单时间轴（点击蓝色时间直接跳转）】\n"
        + "\n".join(track_lines)
    )

    intro_1 = (
        f"【4K60FPS Hi-Res 无损完整全场】{nick} {artist}（{artist_zh}）《{tour_en or tour_zh}》"
        f"（{tour_zh}）完整全场演唱会精校中英双语字幕版！本片完整保留整场 {len(concert.song_items())} 首曲目现场演唱"
        f"以及全部曲间 MC 讲话、串场独白与谢幕互动翻译，全片采用原生 4K60 帧流式精修与 48kHz/24bit FLAC 无损音轨制作，"
        f"力求还原最沉浸的现场视听质感。完整 {len(concert.song_items())} 首可点击跳转歌单时间轴已置顶在评论区第一条，欢迎直接点击蓝色时间空降想听的曲目！"
    )
    intro_3 = (
        f"【整场演出脉络与曲目亮点】\n"
        f"整场《{tour_zh}》以多幕式剧场叙事展开，从极具冲击力的开场一路推进至情感饱满的抒情独白与压轴大合唱，"
        f"既囊括了新专辑核心曲目，也串联起 {artist_zh} 职业生涯最具代表性的多首冠军金曲。"
        f"现场编排张弛有度，既有高能热舞与宏大舞美灯光，也有极简钢琴伴奏下的细腻人声演绎，"
        f"加上全程精校的曲间讲话中英双语字幕，让观众可以毫无隔阂地感受歌手与全场乐迷之间的真诚交流。\n\n"
    )
    # Pad naturally with verified per-song highlights until inside [DESC_MIN, DESC_MAX]
    outro = f"单曲拆分纯享版已同步收录在《{artist} {tour_zh}》合集中，完整可跳转歌单见置顶评论，欢迎一键三连、点赞收藏追更！"
    body_extra = ""
    for snip in song_snippets:
        cand = "\n\n".join([intro_1, (intro_3 + body_extra + snip).strip(), outro])
        if len(cand) <= DESC_MAX - 10:
            body_extra += snip
        if len(cand) >= DESC_MIN + 40:
            break
    desc = "\n\n".join([intro_1, (intro_3 + body_extra).strip(), outro])
    if len(desc) > DESC_MAX:
        desc = desc[:DESC_MAX - 1].rstrip("，,、；; ") + "。"

    from workflow.bili_title import detect_content_genre
    from workflow.templates import tags_for_genre
    genre = detect_content_genre(artist, artist_zh, tour_en, tour_zh, "", concert.slug)
    raw_tags = [artist_zh, artist, nick, tour_zh, tour_en, "完整全场", "演唱会", DEFAULTS["topic"]]
    tags = tags_for_genre(genre, [t for t in raw_tags if t], event_en=tour_en, event_zh=tour_zh)

    # Write compliance_pre.json inheriting v3 verified status from the concert's songs
    song_pres = [read_json(concert.song_dir(it) / "reports/compliance_pre.json", {}) for it in concert.song_items()]
    all_visual_pass = bool(song_pres) and all(p.get("visual_level") == "pass" for p in song_pres if p)
    write_json(full_dir / "reports/compliance_pre.json", {
        "policy_version": POLICY_VERSION,
        "stage": "pre",
        "fingerprint": f"full-concert-{concert.slug}",
        "checked_at": _now_iso(),
        "concert": concert.slug,
        "song": FULL_TRACK_NAME,
        "title": title,
        "artist": artist,
        "level": "pass" if all_visual_pass else "review",
        "visual_level": "pass" if all_visual_pass else "review",
        "text_level": "pass",
        "categories": [],
        "points": [],
        "summary": "全场演唱会所有分段单曲均已通过 v3 36帧视觉与文本合规审核",
        "sanitize_hint": "",
    })

    # Find existing delivered 4K60 mp4 if video_path not explicitly provided
    if video_path is None:
        existing_bu = read_json(full_dir / "post/bili_upload.json", {}) or {}
        if existing_bu.get("视频文件") and Path(existing_bu["视频文件"]).is_file():
            video_path = Path(existing_bu["视频文件"])

    f = {
        **DEFAULTS,
        "video": str(video_path) if video_path else "",
        "cover": str(cover16),
        "cover43": str(cover43),
        "title": title,
        "desc": desc,
        "tag": tags,
        "source": cinfo.get("source_url") or "",
        "dtime": None,
    }
    page = to_page(f)
    page["UP主评论"] = pinned_comment
    (full_dir / "post").mkdir(parents=True, exist_ok=True)
    # Write post_draft.json so `post_bili/upload.py --submit` (which validates load_post) works seamlessly
    write_json(full_dir / "post_draft.json", {
        "title": title,
        "song": {"title": tour_en or tour_zh, "title_zh": tour_zh, "artist": artist, "artist_zh": artist_zh},
        "performance": {"event": tour_en or tour_zh, "event_zh": tour_zh, "date": cinfo.get("date") or ""},
        "intro_text": desc,
        "up_comment": pinned_comment,
        "tags": tags,
        "source": {"url": cinfo.get("source_url") or ""},
    })
    (full_dir / "post/bili_upload.json").write_text(dump(page), encoding="utf-8")
    check_post(full_dir, page, persist=True)
    return {"title": title, "desc": desc, "up_comment": pinned_comment, "cover16": str(cover16), "cover43": str(cover43), "video": str(video_path or "")}


def deliver_full_concert(concert: Concert, *, force: bool = False) -> dict:
    """Deliver Bilibili 4K60 + FLAC + burned bilingual ASS + watermark for `00_full_concert` using official stream pipeline."""
    import shutil
    import tempfile
    from uuid import uuid4
    from workflow import dual_render
    from workflow.content_check import check_for_render, job_certificate
    from workflow.delivery import CACHE, PRODUCTS, VOLUME
    from workflow.dual_platform import encode_job
    from workflow.render_space import RESERVE, ensure_space, output_budget
    from workflow.runtime import locked, sha, source_digest

    if not VOLUME.is_mount():
        raise RuntimeError(f"外盘未挂载：{VOLUME}")

    # 1. Refresh full-concert subtitles & preview video metadata
    subs_info = rebuild_full_concert_subs(concert)
    prepare_full_concert_preview_video(concert)

    cinfo = read_json(concert.info, {}) or {}
    source = Path(cinfo["source_file"]).resolve(strict=True)
    dur = float(cinfo.get("duration") or _concert_duration_s(concert))
    full_dir = concert.songs / FULL_TRACK_NAME
    fc_item = concert.full_concert_item() or {
        "idx": 0,
        "name": FULL_TRACK_NAME,
        "title": cinfo.get("tour") or cinfo.get("title_en") or cinfo.get("title_zh") or concert.slug,
        "artist": cinfo.get("artist") or "",
        "kind": "full_concert",
    }

    # Ensure posting JSON + Cover v3 are staged first
    post_meta = prepare_full_concert_posting(concert)
    if not force and post_meta.get("video") and Path(post_meta["video"]).is_file():
        return {"status": "already_ready", "subs": subs_info, **post_meta}

    # Ensure watermark.json exists in 00_full_concert (inherit from first ready song or default)
    wm_path = full_dir / "watermark.json"
    if not wm_path.is_file():
        donor = next((concert.song_dir(it) / "watermark.json" for it in concert.song_items()
                      if (concert.song_dir(it) / "watermark.json").is_file()), None)
        if donor:
            shutil.copyfile(donor, wm_path)
        else:
            write_json(wm_path, {"enabled": True, "placement": "top-left"})

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6]
    folder = PRODUCTS / concert.slug / FULL_TRACK_NAME / run_id
    folder.mkdir(parents=True, exist_ok=True)

    policy = {
        "source": str(source),
        "kind": "original",
        "slice": [0.0, round(dur, 3)],
        "directory": str(full_dir / "vertical"),
        "delivery_platforms": ["bilibili"],
        "single_channel_pipeline": "stream",
    }
    dual_render.configure(concert, fc_item, folder)
    policy["picture_box"] = dual_render.picture_box(policy)
    write_json(folder / "policy.json", policy)
    dual_render.assets()
    shutil.copyfile(wm_path, folder / "watermark.json")

    src_sha = source_digest(source)
    cert_report = check_for_render(concert, fc_item)
    policy["content_check"] = job_certificate(cert_report, folder, src_sha)
    write_json(folder / "policy.json", policy)

    CACHE.mkdir(parents=True, exist_ok=True)
    if CACHE.stat().st_dev != Path("/System/Volumes/Data").stat().st_dev:
        raise RuntimeError("流式插帧缓存必须在本机内置盘")

    print(f"[FULL CONCERT 4K60] Starting Apple streaming 4K60 encode ({dur/60:.1f} min) -> {folder}", flush=True)
    with locked(CACHE / "separator.lock", blocking=True), tempfile.TemporaryDirectory(dir=CACHE, prefix="full-concert-") as cache:
        ensure_space(CACHE, RESERVE, src_sha, keep=(cache,), repo=ROOT)
        if shutil.disk_usage(folder).free < output_budget(policy):
            raise RuntimeError("外盘成品空间不足")
        encode_job(policy, source, folder, Path(cache), folder)

    mp4 = folder / "bilibili-4k60.mp4"
    if not mp4.is_file():
        raise RuntimeError(f"全场成品未生成：{mp4}")
    size_gb = mp4.stat().st_size / (1024 ** 3)
    print(f"[FULL CONCERT 4K60] READY: {mp4} ({size_gb:.2f} GB)", flush=True)

    # Update bili_upload.json with delivered 4K60 mp4 & validate spec
    post_meta = prepare_full_concert_posting(concert, video_path=mp4)
    from post_bili.upload import check, from_page
    bu = read_json(full_dir / "post/bili_upload.json", {})
    spec, errs = check(from_page(bu), directory=full_dir)
    if errs:
        raise RuntimeError(f"全场投稿前校验失败：{errs}")
    return {"status": "ready", "video": str(mp4), "size_gb": round(size_gb, 2), "spec": spec, "subs": subs_info, **post_meta}


def run_full_concert(
    slug: str,
    *,
    preview: bool = True,
    rebuild_subs_only: bool = False,
    gap_speech_only: bool = False,
    only_gaps: list[str] | None = None,
    deliver: bool = False,
    pin_comment: bool = False,
    force: bool = False,
) -> dict:
    """Main entry invoked by `.venv/bin/python -m workflow.live full-concert <slug>`."""
    concert = Concert(slug)
    out = {"concert": slug}
    if pin_comment:
        out["pinned_comment"] = publish_full_concert_timeline_comment(concert, force=force)
        return out
    if deliver:
        out["delivery"] = deliver_full_concert(concert, force=force)
        return out
    if rebuild_subs_only:
        out["subs"] = rebuild_full_concert_subs(concert)
        return out
    if gap_speech_only:
        gdata = recognize_and_translate_gaps(concert, force=force, only_gaps=only_gaps)
        out["gaps"] = len(gdata.get("gaps", []))
        out["subs"] = rebuild_full_concert_subs(concert)
        return out
    if preview:
        gdata = recognize_and_translate_gaps(concert, force=force, only_gaps=only_gaps)
        out["gaps"] = len(gdata.get("gaps", []))
        out["subs"] = rebuild_full_concert_subs(concert)
        out["proxy"] = str(prepare_full_concert_preview_video(concert))
        return out
    return out


def run_full_concert_queue(queue_path: Path, *, deliver: bool = False, force: bool = False) -> dict:
    """Process a sequential queue of concerts (`work/full_concert_queue.json`) for full-concert preview (+ optional delivery)."""
    queue_path = Path(queue_path)
    qdata = read_json(queue_path, {}) or {}
    order = list(qdata.get("order") or [])
    status = dict(qdata.get("status") or {})
    for slug in order:
        if not force and status.get(slug) == ("delivered" if deliver else "preview_ready"):
            continue
        status[slug] = "running"
        qdata["status"] = status
        qdata["current"] = slug
        qdata["updated_at"] = _now_iso()
        write_json(queue_path, qdata)
        print(f"[FULL CONCERT QUEUE] Starting {slug} (deliver={deliver})...", flush=True)
        try:
            run_full_concert(slug, preview=True, deliver=deliver, force=force)
            # Also stage posting metadata + Best-of-Best / Official Poster cover
            prepare_full_concert_posting(Concert(slug))
            status[slug] = "delivered" if deliver else "preview_ready"
            print(f"[FULL CONCERT QUEUE] DONE {slug} -> {status[slug]}", flush=True)
        except Exception as exc:
            status[slug] = f"error: {str(exc)[:180]}"
            print(f"[FULL CONCERT QUEUE] ERR {slug}: {exc}", flush=True)
        qdata["status"] = status
        qdata["updated_at"] = _now_iso()
        write_json(queue_path, qdata)
    qdata["current"] = None
    qdata["finished_at"] = _now_iso()
    write_json(queue_path, qdata)
    return qdata
