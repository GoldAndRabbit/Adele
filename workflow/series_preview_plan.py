"""Lightweight, zero-render edit_plan.json generator for series anthem rough previews.

Analyzes each club's anthem audio energy curve (via 1-second RMS from ffmpeg PCM)
to segment the track into musical sections (intro / verse / chorus / outro):
- intro / verse: slow-paced (6-10s/shot), prioritizing tifo, fans, calm culture/atmosphere
- chorus: punchy high-energy (3.5-8.0s/shot), prioritizing goal_closeup + celebration + fans + manager
  (preserving enough duration on goal clips so post-goal celebrations are never chopped off)
- outro: 5-9s/shot, prioritizing trophy lifts + fans + tifo finale

No video files are re-encoded or concatenated. The browser plays the plan directly
using a double-buffered A/B <video> sequencer synced to a single <audio> track.
"""
from __future__ import annotations

import json
import math
import re
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


def _extract_yt_id(url: str | None) -> str | None:
    if not url or "v=" not in url:
        return None
    return url.split("v=", 1)[1].split("&", 1)[0] or None


def _probe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1",
            str(path),
        ],
        text=True,
    ).strip()
    return max(0.0, float(out))


def extract_preview_audio(src: Path, dst: Path, trim_start: float = 0.0, force: bool = False) -> float:
    """Extract a tiny 128k AAC .m4a preview audio track for instant browser seeking."""
    if not dst.is_file() or force or dst.stat().st_size < 10_000:
        dst.parent.mkdir(parents=True, exist_ok=True)
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
        if trim_start > 0:
            cmd += ["-ss", f"{trim_start:.2f}"]
        cmd += [
            "-i", str(src),
            "-vn", "-ac", "2", "-ar", "44100",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            str(dst),
        ]
        subprocess.run(cmd, check=True)
    return _probe_duration(dst)


def compute_rms_curve(audio_path: Path, sr: int = 8000) -> list[float]:
    """Return normalized 0..1 1-second RMS energy values for an audio file."""
    raw = subprocess.check_output(
        [
            "ffmpeg", "-v", "error",
            "-i", str(audio_path),
            "-vn", "-ac", "1", "-ar", str(sr),
            "-f", "s16le", "-",
        ]
    )
    frame_bytes = sr * 2
    n_sec = max(1, len(raw) // frame_bytes)
    vals: list[float] = []
    for i in range(n_sec):
        chunk = raw[i * frame_bytes : (i + 1) * frame_bytes]
        if len(chunk) < 2:
            vals.append(0.0)
            continue
        samples = struct.unpack(f"<{len(chunk)//2}h", chunk)
        mean_sq = sum(s * s for s in samples) / len(samples)
        vals.append(math.sqrt(mean_sq))
    mx = max(vals) if vals else 1.0
    if mx <= 0:
        return [0.5] * n_sec
    return [round(v / mx, 3) for v in vals]


def estimate_bpm_and_bar(audio_path: Path) -> tuple[float, float]:
    """Estimate tempo (BPM) and 4/4 bar duration (seconds) via 50Hz RMS-flux autocorrelation.

    Validated against Bayern's official uncut anthem (predicted 117 cuts vs 119 actual).
    """
    if not audio_path.is_file():
        return (120.0, 2.0)
    sr = 8000
    hop_hz = 50
    hop = sr // hop_hz  # 160 samples = 20ms
    try:
        raw = subprocess.check_output(
            [
                "ffmpeg", "-v", "error",
                "-i", str(audio_path),
                "-vn", "-ac", "1", "-ar", str(sr),
                "-f", "s16le", "-",
            ]
        )
    except Exception:
        return (120.0, 2.0)
    n_samples = len(raw) // 2
    if n_samples < sr * 10:
        return (120.0, 2.0)
    samples = struct.unpack(f"<{n_samples}h", raw[: n_samples * 2])
    n_frames = n_samples // hop
    env = [0.0] * n_frames
    for i in range(n_frames):
        seg = samples[i * hop : (i + 1) * hop]
        env[i] = math.sqrt(sum(s * s for s in seg) / hop)
    flux = [max(0.0, env[i] - env[i - 1]) for i in range(1, n_frames)]
    mean_f = sum(flux) / len(flux)
    if mean_f <= 1e-6:
        return (120.0, 2.0)
    flux = [x - mean_f for x in flux]

    # Cap correlation window to first 120s (6000 frames) for speed (~30ms in pure Python)
    w = min(len(flux), 6000)
    # Candidate lags covering 68..152 BPM
    min_lag = max(12, int(round(hop_hz * 60.0 / 152.0)))
    max_lag = min(60, int(round(hop_hz * 60.0 / 68.0)))
    scores: dict[int, float] = {}
    for lag in range(min_lag, max_lag + 1):
        # Stride by 2 for 2x speedup with negligible accuracy loss
        s = 0.0
        for i in range(0, w - lag, 2):
            s += flux[i] * flux[i + lag]
        scores[lag] = s
    best_lag = max(scores, key=scores.get)
    bpm = round(hop_hz * 60.0 / best_lag, 1)
    bar_sec = round(240.0 / bpm, 2)
    return (bpm, bar_sec)


def _detect_single_clip_cuts(path: Path) -> list[float]:
    """Run fast low-res ffmpeg scene-change detection (debounced >= 1.0s)."""
    try:
        res = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-i", str(path),
                "-vf", "fps=10,scale=320:-2,select='gt(scene,0.34)',showinfo",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=25,
        )
    except Exception:
        return [0.0]
    raw_cuts = [round(float(m), 2) for m in re.findall(r"pts_time:([0-9.]+)", res.stderr)]
    cuts = [0.0]
    for c in sorted(raw_cuts):
        if c - cuts[-1] >= 1.0:
            cuts.append(c)
    return cuts


def load_or_detect_scene_cuts(club_dir: Path, active_clips: list[dict[str, Any]]) -> dict[str, list[float]]:
    """Load cached scene cuts from _scene_cuts.json, computing only missing/changed clips."""
    cache_path = club_dir / "_scene_cuts.json"
    cache: dict[str, Any] = {}
    if cache_path.is_file():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    to_scan: list[tuple[str, Path, list[int]]] = []
    result: dict[str, list[float]] = {}
    for c in active_clips:
        fn = c.get("file")
        if not fn:
            continue
        fp = club_dir / fn
        if not fp.is_file():
            result[fn] = [0.0]
            continue
        st = fp.stat()
        sig = [st.st_size, st.st_mtime_ns]
        entry = cache.get(fn)
        if isinstance(entry, dict) and entry.get("sig") == sig and isinstance(entry.get("cuts"), list):
            result[fn] = [float(x) for x in entry["cuts"]]
        else:
            to_scan.append((fn, fp, sig))

    if to_scan:
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = [(fn, sig, ex.submit(_detect_single_clip_cuts, fp)) for fn, fp, sig in to_scan]
            for fn, sig, fut in futs:
                cuts = fut.result()
                result[fn] = cuts
                cache[fn] = {"sig": sig, "cuts": cuts}
        try:
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(cache_path)
        except Exception:
            pass
    return result


_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫"


def _circled(n: int) -> str:
    return _CIRCLED[n - 1] if 1 <= n <= len(_CIRCLED) else f"({n})"


def _pick_forward_ins(
    cuts: list[float],
    clip_dur: float,
    base_in: float,
    count: int,
    target_d: float,
) -> list[float]:
    """Select `count` strictly forward, non-overlapping start times inside a clip.

    Snaps to real ffmpeg scene cuts whenever available so micro-cuts land on real
    camera angle changes rather than mid-motion jump cuts.
    """
    if count <= 1:
        return [round(max(0.0, min(base_in, max(0.0, clip_dur - 1.0))), 2)]
    min_tail = max(0.9, target_d * 0.65)
    max_in = max(base_in, clip_dur - min_tail)
    avail = max(0.0, max_in - base_in)
    if avail < 0.8:
        return [round(base_in, 2)]

    # Candidate real cuts strictly inside [base_in, max_in]
    cands = [round(base_in, 2)]
    for c in cuts:
        if c > base_in + 0.6 and c <= max_in:
            cands.append(round(c, 2))
    cands = sorted(set(cands))

    min_step = max(0.95, min(target_d * 0.82, avail / max(1, count - 1) * 0.85))
    chosen: list[float] = [cands[0]]
    if len(cands) >= count:
        # Spread selection across cands while keeping base_in first
        for k in range(1, count):
            ideal = base_in + avail * (k / (count - 1))
            valid = [x for x in cands if x >= chosen[-1] + min_step]
            if not valid:
                break
            best = min(valid, key=lambda x: abs(x - ideal))
            chosen.append(best)
    if len(chosen) < count:
        # Evenly sample remaining forward positions to cover full arc without repeating
        chosen = [round(base_in + avail * (k / max(1, count - 1)), 2) for k in range(count)]
    return chosen


def expand_bayern_microcuts(
    macro_segments: list[dict[str, Any]],
    active_clips: list[dict[str, Any]],
    sections: list[dict[str, Any]],
    bar_sec: float,
    total_dur: float,
    scene_cuts: dict[str, list[float]],
) -> list[dict[str, Any]]:
    """Expand macro chronological segments into Bayern-style 1-bar/sub-bar micro-cuts.

    Key rules ported from docs/design/bayern_anthem_style_study.md:
      - Inverted-U BPM pacing: intro 1.20x bar -> verse 0.96x -> chorus 0.74x -> outro 1.15x
      - 1 goal != 15s unbroken wide take; split into 3-6 forward angle micro-cuts (preserving buildup)
      - 1990s retro clips capped as punchy 1.2-2.0s flashes
      - Fresh crowd/TIFO/reaction cutaway flashes interleaved between consecutive goal arcs
        and long moments (never the same file back-to-back, never repeating an already-used window)
      - Outro TIFO burst: 4-6 distinct TIFO/fan/trophy micro-cuts before closing aerial
      - Optional 1.2s blackout beat before redemption after tears/injury/missed_penalty
    """
    if not macro_segments:
        return []

    by_file = {c["file"]: c for c in active_clips}
    used_ranges: dict[str, list[tuple[float, float]]] = {}

    def _overlaps(fn: str, st: float, en: float) -> bool:
        for a, b in used_ranges.get(fn, []):
            if st < b - 0.15 and en > a + 0.15:
                return True
        return False

    def _mark_used(fn: str, st: float, en: float) -> None:
        used_ranges.setdefault(fn, []).append((st, en))

    def _sec_at(t_s: float) -> dict[str, Any]:
        for s in sections:
            if float(s["start"]) <= t_s < float(s["end"]):
                return s
        return sections[-1]

    def _target_dur(t_s: float, role: str, is_retro: bool) -> float:
        kind = _sec_at(t_s).get("kind") or "verse"
        if role == "opening_aerial":
            return round(max(2.6, min(3.8, bar_sec * 1.45)), 2)
        if role == "closing_aerial":
            return round(max(3.0, min(4.2, bar_sec * 1.6)), 2)
        if role in ("opening_landmark", "mid_landmark"):
            return round(max(1.6, min(2.4, bar_sec * 0.95)), 2)
        if kind == "intro":
            d = max(1.7, min(2.35, bar_sec * 1.12))
        elif kind == "chorus":
            d = max(1.10, min(1.62, bar_sec * 0.72))
        elif kind == "outro":
            d = max(1.65, min(2.25, bar_sec * 1.08))
        else:
            d = max(1.35, min(1.88, bar_sec * 0.88))
        if is_retro:
            d = min(d, 2.0)
        return round(d, 2)

    # Fresh cutaway pool for TIFO / fans / landmark / walkout / reaction flashes
    reserved_aerials = {
        s["file"] for s in macro_segments if s.get("role") in ("opening_aerial", "closing_aerial")
    }
    _PERSONAL_KW = (
        "farewell", "gracias", "danke", "merci", "tribute", "goodbye", "告别", "致敬",
        "modric", "ancelotti", "vazquez", "kroos", "iniesta", "ferguson", "wenger", "klopp", "silva",
    )

    def _is_personal_clip(c: dict[str, Any]) -> bool:
        if c.get("personal_tifo") is True:
            return True
        if c.get("personal_tifo") is False:
            return False
        blob = f"{c.get('file','')} {c.get('desc','')} {c.get('event','')} {c.get('people','')}".lower()
        return any(kw in blob for kw in _PERSONAL_KW)

    tifo_files = [
        c["file"] for c in sorted(
            active_clips,
            key=lambda x: (-int(x.get("priority") or 0), x["file"]),
        )
        if c["file"] not in reserved_aerials and c.get("beat") == "tifo"
        and "aerial" not in c["file"].lower() and "航拍" not in (c.get("desc") or "")
    ]
    fan_files = [
        c["file"] for c in active_clips
        if c["file"] not in reserved_aerials and c.get("beat") in ("fans", "walkout")
    ]
    react_files = [
        c["file"] for c in active_clips
        if c["file"] not in reserved_aerials and c.get("beat") in ("celebration", "manager", "trophy")
    ]
    cutaway_order = {"tifo": tifo_files, "fans": fan_files, "react": react_files}
    cutaway_rr = {"tifo": 0, "fans": 0, "react": 0}

    def _take_fresh_cutaway(
        buckets: list[str],
        dur_s: float,
        avoid_file: str | None,
        role: str,
        unit_label: str,
    ) -> dict[str, Any] | None:
        for bkt in buckets:
            pool = cutaway_order.get(bkt) or []
            if not pool:
                continue
            start_i = cutaway_rr[bkt] % len(pool)
            for off in range(len(pool)):
                fn = pool[(start_i + off) % len(pool)]
                if fn == avoid_file:
                    continue
                clip = by_file.get(fn)
                if not clip:
                    continue
                if role == "opening_tifo" and _is_personal_clip(clip):
                    continue
                cd = float(clip.get("duration") or 0.0)
                if cd < dur_s + 0.3:
                    continue
                cuts = scene_cuts.get(fn) or [0.0]
                # Try real scene cuts first, then stepped offsets across clip
                cand_ins = list(cuts) + [round(cd * f, 2) for f in (0.18, 0.38, 0.58, 0.76)]
                picked = None
                for ins in cand_ins:
                    if ins + dur_s > cd - 0.15:
                        continue
                    if not _overlaps(fn, ins, ins + dur_s):
                        picked = round(ins, 2)
                        break
                if picked is not None:
                    cutaway_rr[bkt] = (start_i + off + 1) % len(pool)
                    _mark_used(fn, picked, picked + dur_s)
                    return {
                        "file": fn,
                        "beat": clip.get("beat") or bkt,
                        "role": role,
                        "unit_label": unit_label,
                        "era": clip.get("era"),
                        "year_label": clip.get("year_label") or "",
                        "date_ym": clip.get("date_ymd") or clip.get("date_ym") or "",
                        "date_ymd": clip.get("date_ymd") or "",
                        "match_name": clip.get("match_name") or "",
                        "minute": "",
                        "people": clip.get("people") or "",
                        "event": clip.get("event") or "",
                        "rate": 1.0,
                        "in": picked,
                        "dur": round(dur_s, 2),
                        "desc": clip.get("desc") or fn,
                    }
        return None

    # Reserve outro TIFO burst FIRST (before mid-section cutaways exhaust the TIFO/fan pool!)
    outro_burst_target = min(6, max(4, len(tifo_files) + min(2, len(fan_files)))) if (tifo_files or fan_files) else 0
    has_closer = bool(macro_segments and macro_segments[-1].get("role") == "closing_aerial")
    closer_seg = macro_segments[-1] if has_closer else None
    core_macros = macro_segments[:-1] if has_closer else list(macro_segments)

    closer_dur = _target_dur(total_dur - 1.0, "closing_aerial", False) if closer_seg else 0.0
    outro_burst: list[dict[str, Any]] = []
    burst_last: str | None = closer_seg["file"] if closer_seg else None
    for _ in range(outro_burst_target):
        bd = round(max(1.65, min(2.15, bar_sec * 0.96)), 2)
        cw = _take_fresh_cutaway(["tifo", "fans", "react"], bd, burst_last, "outro_tifo", "末尾·TIFO")
        if not cw:
            break
        if cw["beat"] in ("fans", "walkout"):
            cw["unit_label"] = "末尾·球迷"
        elif cw["beat"] == "trophy":
            cw["unit_label"] = "末尾·捧杯"
        elif cw["beat"] in ("celebration", "manager"):
            cw["unit_label"] = "末尾·欢庆"
        outro_burst.append(cw)
        burst_last = cw["file"]

    reserved_tail = closer_dur + sum(float(x["dur"]) for x in outro_burst)
    core_budget = max(30.0, total_dur - reserved_tail)

    raw_core_dur = sum(float(s.get("dur") or 0.0) for s in core_macros) or 1.0
    time_scale = core_budget / raw_core_dur

    expanded: list[dict[str, Any]] = []
    cur_t = 0.0
    last_file: str | None = None
    saw_tears_pending_redemption = False
    blackouts_inserted = 0

    for mi, seg in enumerate(core_macros):
        fn = seg["file"]
        role = str(seg.get("role") or "moment")
        beat = str(seg.get("beat") or "other")
        unit_label = str(seg.get("unit_label") or "")
        clip = by_file.get(fn) or {}
        cd = max(1.0, float(clip.get("duration") or seg.get("dur") or 4.0))
        base_in = float(seg.get("in") or 0.0)
        rate = float(seg.get("rate") or 1.0)
        era_val = seg.get("era")
        is_retro = bool(era_val and (int(era_val) < 200001 if int(era_val) < 10000000 else int(era_val) < 20000101))
        is_tears = ("落泪" in unit_label or "伤退" in unit_label or "失点" in unit_label or "点球不进" in unit_label or beat == "tears")

        # Signature Golden 3-Beat (1 per song): heartbreak/tears -> 1.2s dark blackout -> redemption goal/trophy
        if (
            saw_tears_pending_redemption
            and blackouts_inserted == 0
            and not is_tears
            and (role == "match_goal" or (role == "moment" and "捧杯" in unit_label))
        ):
            if cur_t + 1.2 < core_budget - 4.0:
                expanded.append({
                    "file": "",
                    "beat": "blackout",
                    "role": "blackout",
                    "unit_label": "暗场·蓄力",
                    "era": seg.get("era"),
                    "year_label": "",
                    "date_ym": "",
                    "date_ymd": "",
                    "match_name": "",
                    "minute": "",
                    "people": "",
                    "event": "静默蓄力 · 迎接救赎",
                    "rate": 1.0,
                    "in": 0.0,
                    "dur": 1.2,
                    "desc": "暗场静默蓄力 · 迎接救赎",
                })
                cur_t += 1.2
                last_file = None
                blackouts_inserted += 1
                saw_tears_pending_redemption = False

        alloc = max(1.2, float(seg.get("dur") or 2.0) * time_scale)
        td = _target_dur(cur_t, role, is_retro)

        # Keep opening aerial & retro clips compact; subdivide everything else to match Bayern bar density
        if role == "opening_aerial":
            n_cuts = 1
            cut_dur = min(td, max(2.4, alloc), cd / max(0.5, rate))
            ins_list = [round(base_in, 2)]
            rate_use = rate
        elif role in ("opening_landmark", "mid_landmark"):
            n_cuts = 1
            cut_dur = round(min(td, max(1.65, min(2.35, alloc)), cd), 2)
            ins_list = [round(min(base_in, max(0.0, cd - cut_dur)), 2)]
            rate_use = 1.0
        elif is_tears:
            # Keep heartbreak / tears / missed-penalty devastating & tight (1-2 punchy 1.4-2.1s close-ups)
            n_cuts = 1 if (alloc < 3.0 or cd < 3.6) else 2
            cut_dur = round(max(1.35, min(2.05, alloc / n_cuts)), 2)
            ins_list = _pick_forward_ins(scene_cuts.get(fn) or [0.0], cd, base_in, n_cuts, cut_dur)
            rate_use = 1.0
        elif is_retro:
            n_cuts = 1 if alloc < 3.4 else 2
            cut_dur = round(min(2.0, alloc / n_cuts), 2)
            ins_list = _pick_forward_ins(scene_cuts.get(fn) or [0.0], cd, base_in, n_cuts, cut_dur)
            rate_use = 1.0
        elif role in ("opening_tifo", "mid_tifo", "fans_intro", "fans_outro", "match_fans"):
            # Split long TIFO/fan slots into distinct quick cuts (switching across fresh TIFO/fan files!)
            n_cuts = max(1, min(4, int(round(alloc / td))))
            cut_dur = round(max(1.2, min(2.6, alloc / n_cuts)), 2)
            for k in range(n_cuts):
                if k == 0 and fn != last_file and not _overlaps(fn, base_in, base_in + cut_dur):
                    in_s = round(min(base_in, max(0.0, cd - cut_dur)), 2)
                    _mark_used(fn, in_s, in_s + cut_dur)
                    sub = dict(seg)
                    sub["in"] = in_s
                    sub["dur"] = cut_dur
                    sub["rate"] = 1.0
                    expanded.append(sub)
                    cur_t += cut_dur
                    last_file = fn
                else:
                    pref = ["tifo", "fans"] if "tifo" in role else ["fans", "tifo"]
                    lbl = "开场·TIFO" if role == "opening_tifo" else ("中段·TIFO" if role == "mid_tifo" else "闪切·球迷")
                    cw = _take_fresh_cutaway(pref, cut_dur, last_file, role, lbl)
                    if cw:
                        expanded.append(cw)
                        cur_t += cut_dur
                        last_file = cw["file"]
            continue
        else:
            # Goal or Moment: split into forward BPM-locked micro-cuts on real scene cuts
            # Cap goals to <= 4 micro-cuts so crown-jewel goals sit cleanly at ~30-35% of total shots,
            # leaving ~65-70% for atmosphere, city landmarks, TIFOs, fans, and iconic moments!
            max_cuts_cap = 4 if role == "match_goal" else 5
            max_by_clip = max(1, int(cd // max(0.95, td * 0.65)))
            n_cuts = max(1, min(max_cuts_cap, max_by_clip, int(round(alloc / td))))
            cut_dur = round(max(1.15, min(1.90, alloc / n_cuts)), 2)
            # If alloc is still much larger than n_cuts * 1.90, we'll pad with crisp TIFO/fan cutaways after
            ins_list = _pick_forward_ins(scene_cuts.get(fn) or [0.0], cd, base_in, n_cuts, cut_dur)
            rate_use = 1.0

        total_sub = len(ins_list)
        for k, in_s in enumerate(ins_list):
            if fn == last_file and k == 0 and total_sub == 1:
                cw = _take_fresh_cutaway(["fans", "tifo", "react"], round(min(1.5, td * 0.85), 2), fn, "flash_cutaway", "闪切·氛围")
                if cw:
                    expanded.append(cw)
                    cur_t += cw["dur"]
                    last_file = cw["file"]
            sub = dict(seg)
            sub["in"] = round(min(in_s, max(0.0, cd - 0.8)), 2)
            sub["dur"] = round(cut_dur, 2)
            sub["rate"] = rate_use
            if total_sub > 1:
                sub["unit_label"] = f"{unit_label} {_circled(k + 1)}/{total_sub}" if unit_label else f"{_circled(k + 1)}/{total_sub}"
            _mark_used(fn, sub["in"], sub["in"] + cut_dur)
            expanded.append(sub)
            cur_t += cut_dur
            last_file = fn

        # After a goal arc (or long moment), punctuate with 1 punchy crowd/TIFO cutaway if next is also a goal
        nxt_role = str(core_macros[mi + 1].get("role") or "") if mi + 1 < len(core_macros) else ""
        leftover = alloc - total_sub * cut_dur
        need_pop = (
            (role == "match_goal" and nxt_role == "match_goal" and not is_retro)
            or (role in ("match_goal", "moment") and leftover >= 1.25 and total_sub >= 3)
        )
        if need_pop and cur_t + 1.3 < core_budget - 2.0:
            pop_d = round(max(1.2, min(1.85, max(leftover, td * 0.85))), 2)
            cw = _take_fresh_cutaway(["fans", "tifo"], pop_d, last_file, "flash_cutaway", "闪切·球迷")
            if cw:
                if cw["beat"] == "tifo":
                    cw["unit_label"] = "闪切·TIFO"
                expanded.append(cw)
                cur_t += cw["dur"]
                last_file = cw["file"]

        if is_tears:
            saw_tears_pending_redemption = True
        elif role == "match_goal" and not is_retro:
            # Don't carry an early tear across multiple goals without firing
            pass

    # If core ran short of core_budget, sprinkle extra fresh TIFO/fan/reaction flashes at interior gaps
    # (never clumping all at the very end, and never letting fix_scale inflate shots above ~2.0s)
    guard = 0
    while cur_t < core_budget - 1.2 and guard < 36:
        guard += 1
        d_need = round(max(1.2, min(1.75, bar_sec * 0.85, core_budget - cur_t)), 2)
        # Pick an interior gap between two different-file macro segments (after intro)
        ins_pos = None
        if len(expanded) > 8:
            target_pos = int((guard * 0.61803398875 % 0.78 + 0.14) * len(expanded))
            for delta in range(0, len(expanded) // 2):
                for p in (target_pos + delta, target_pos - delta):
                    if 4 <= p < len(expanded) - 1:
                        pf = expanded[p - 1].get("file")
                        nf = expanded[p].get("file")
                        pr = expanded[p - 1].get("role")
                        nr = expanded[p].get("role")
                        if pr != "flash_cutaway" and nr != "flash_cutaway" and pf != nf:
                            ins_pos = p
                            break
                if ins_pos is not None:
                    break
        avoid = expanded[ins_pos - 1].get("file") if ins_pos is not None else last_file
        avoid2 = expanded[ins_pos].get("file") if ins_pos is not None else None
        cw = _take_fresh_cutaway(["tifo", "fans", "react"], d_need, avoid, "flash_cutaway", "闪切·氛围")
        if cw and avoid2 and cw["file"] == avoid2:
            cw = _take_fresh_cutaway(["fans", "tifo", "react"], d_need, avoid2, "flash_cutaway", "闪切·氛围")
        if not cw:
            break
        if cw["beat"] == "tifo":
            cw["unit_label"] = "闪切·TIFO"
        elif cw["beat"] in ("fans", "walkout"):
            cw["unit_label"] = "闪切·球迷"
        if ins_pos is not None:
            expanded.insert(ins_pos, cw)
        else:
            expanded.append(cw)
            last_file = cw["file"]
        cur_t += cw["dur"]

    # If still short (tiny clip pool like psg/man_utd), insert any unused whole-pool reaction/goal-angle clips
    # by splitting the longest single micro-cut forward into two tighter cuts when source duration allows
    if expanded and cur_t < core_budget - 1.5:
        for _ in range(40):
            if cur_t >= core_budget - 1.2:
                break
            best_i = None
            best_spare = 0.0
            for idx_e, it in enumerate(expanded):
                if it.get("role") in ("opening_aerial", "closing_aerial", "opening_landmark", "mid_landmark", "blackout"):
                    continue
                fn = it.get("file") or ""
                if fn not in by_file:
                    continue
                cd = float(by_file[fn].get("duration") or 0.0)
                cur_in = float(it.get("in") or 0.0)
                cur_d = float(it.get("dur") or 0.0)
                nxt_same_in = cd
                for j in range(idx_e + 1, len(expanded)):
                    if expanded[j].get("file") == fn:
                        nxt_same_in = float(expanded[j].get("in") or cd)
                        break
                spare = nxt_same_in - (cur_in + cur_d)
                if spare >= 1.35 and spare > best_spare:
                    best_spare = spare
                    best_i = idx_e
            if best_i is None:
                break
            it = expanded[best_i]
            new_d = round(min(1.65, best_spare - 0.1), 2)
            new_in = round(float(it["in"]) + float(it["dur"]) + 0.05, 2)
            clone = dict(it)
            clone["in"] = new_in
            clone["dur"] = new_d
            # Strip trailing counter badge so it reads cleanly
            clone["unit_label"] = re.sub(r"\s*[①-⑫\(\d\)]+/\d+$", "", str(it.get("unit_label") or "")) or "闪切·延续"
            expanded.insert(best_i + 1, clone)
            cur_t += new_d

    # Pad instrumental intro up to intro_end (e.g. PSG 31.8s, AC Milan 27.1s) with atmosphere/TIFO/fans
    # so goals/story moments start when vocals actually begin!
    intro_end_sec = float(sections[0].get("end") or 0.0) if sections else 0.0
    if intro_end_sec >= 14.0:
        first_story_i = next(
            (i for i, it in enumerate(expanded) if it.get("role") in ("match_goal", "moment", "blackout")),
            None,
        )
        if first_story_i is not None and first_story_i > 0:
            intro_so_far = sum(float(x.get("dur") or 0.0) for x in expanded[:first_story_i])
            pad_guard = 0
            while intro_so_far < intro_end_sec - 1.5 and pad_guard < 10:
                pad_guard += 1
                pd = round(max(1.7, min(2.4, intro_end_sec - intro_so_far)), 2)
                avoid_f = expanded[first_story_i - 1].get("file")
                cw = _take_fresh_cutaway(["tifo", "fans", "react"], pd, avoid_f, "opening_tifo", "开场·TIFO")
                if not cw:
                    break
                if cw["beat"] in ("fans", "walkout"):
                    cw["role"] = "fans_intro"
                    cw["unit_label"] = "开场·球迷"
                elif cw["beat"] not in ("tifo",):
                    cw["role"] = "fans_intro"
                    cw["unit_label"] = "开场·氛围"
                expanded.insert(first_story_i, cw)
                first_story_i += 1
                intro_so_far += pd
                cur_t += pd

    # Avoid identical file right between last core item and first outro_burst item
    if expanded and outro_burst and expanded[-1].get("file") == outro_burst[0].get("file") and len(outro_burst) >= 2:
        outro_burst[0], outro_burst[1] = outro_burst[1], outro_burst[0]

    # Scale durations proportionally so total matches total_dur cleanly without clipping or huge gaps
    final_items = expanded + outro_burst
    if closer_seg:
        c_copy = dict(closer_seg)
        c_copy["in"] = 0.0
        c_copy["dur"] = closer_dur
        final_items.append(c_copy)

    if not final_items:
        return macro_segments

    sum_d = sum(float(x["dur"]) for x in final_items) or 1.0
    fix_scale = total_dur / sum_d
    # Don't stretch individual blackout or closer past bounds
    t = 0.0
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(final_items):
        if idx == len(final_items) - 1:
            t_end = round(total_dur, 2)
        else:
            d0 = float(item["dur"])
            if item.get("beat") == "blackout":
                d1 = 1.2
            else:
                d1 = max(1.05, round(d0 * fix_scale, 2))
            t_end = round(min(total_dur, t + d1), 2)
        ad = round(t_end - t, 2)
        if ad < 0.7:
            continue
        sec = _sec_at(t)
        item["section"] = sec["id"]
        item["section_kind"] = sec["kind"]
        item["t_start"] = round(t, 2)
        item["t_end"] = t_end
        item["dur"] = ad
        # Clamp in so clip never runs past EOF
        fn = item.get("file") or ""
        if fn and fn in by_file:
            cd = float(by_file[fn].get("duration") or ad)
            rt = float(item.get("rate") or 1.0)
            max_in = max(0.0, cd - ad * rt - 0.1)
            if float(item.get("in") or 0.0) > max_in:
                item["in"] = round(max_in, 2)
        out.append(item)
        t = t_end
    return out


def _read_ass_vocal_bounds(club_dir: Path) -> tuple[float | None, float | None]:
    """Read (first_vocal_sec, last_vocal_end_sec) from lyrics_poetic.ass, skipping title card."""
    def _parse_ts(s: str) -> float:
        h, m, rest = s.split(":")
        return int(h) * 3600 + int(m) * 60 + float(rest)

    cand = club_dir / "lyrics_poetic.ass"
    if not cand.is_file() and club_dir.name == "arsenal":
        alt = Path(__file__).resolve().parents[1] / "concerts/singles/songs/the_angel_gunnertv/subs/lyrics_poetic.ass"
        if alt.is_file():
            cand = alt
    if not cand.is_file():
        return (None, None)
    starts: list[float] = []
    ends: list[float] = []
    try:
        for line in cand.read_text(encoding="utf-8").splitlines():
            if not line.startswith("Dialogue:"):
                continue
            parts = line.split(",", 9)
            if len(parts) < 10:
                continue
            if parts[3].strip() != "Default":
                continue
            text = parts[9].strip()
            st = _parse_ts(parts[1].strip())
            en = _parse_ts(parts[2].strip())
            if st < 0.5 and "《" in text:
                continue
            starts.append(st)
            ends.append(en)
    except Exception:
        return (None, None)
    if not starts:
        return (None, None)
    return (min(starts), max(ends))


def detect_musical_sections(
    rms: list[float],
    duration: float,
    first_vocal: float | None = None,
    last_vocal_end: float | None = None,
) -> list[dict[str, Any]]:
    """Build clean intro / verse / chorus / outro windows guided by smoothed RMS energy.

    Football anthems (120-270s) follow classic stadium-build arcs. Using smoothed 8-second
    RMS with hysteresis produces readable, non-jittery sections while staying grounded in
    the actual loudness lift of each song.
    """
    dur = max(10.0, round(duration, 1))
    n = len(rms)
    if n < 30:
        return [{"id": "all", "label": "全曲 · 氛围与高潮", "kind": "chorus", "start": 0.0, "end": dur}]

    # Smooth with a centered 9-second moving average
    win = 4
    smooth = []
    for i in range(n):
        lo, hi = max(0, i - win), min(n, i + win + 1)
        smooth.append(sum(rms[lo:hi]) / (hi - lo))

    # Anchor intro_end to real first vocal lyric line when ASS subtitles exist
    if first_vocal is not None and 0.5 <= first_vocal <= 65.0:
        intro_end = float(round(max(2.0, first_vocal - 0.3), 1))
    else:
        intro_end = float(min(18, max(10, round(dur * 0.09))))
    default_outro = max(intro_end + 30, dur - min(22, max(14, round(dur * 0.11))))
    if last_vocal_end is not None and dur - last_vocal_end >= 8.0 and last_vocal_end > intro_end + 30:
        outro_start = float(round(min(default_outro, last_vocal_end), 1))
    else:
        outro_start = float(default_outro)

    # Compute adaptive threshold inside the middle body
    body = smooth[int(intro_end) : int(outro_start)]
    body_sorted = sorted(body)
    lo_q = body_sorted[int(len(body_sorted) * 0.25)]
    hi_q = body_sorted[int(len(body_sorted) * 0.75)]
    spread = hi_q - lo_q

    sections: list[dict[str, Any]] = [
        {"id": "intro", "label": "前奏 · 氛围展开", "kind": "intro", "start": 0.0, "end": intro_end}
    ]

    body_len = outro_start - intro_end
    if spread < 0.10:
        # Very uniform loudness (e.g. continuous stadium chorus): use classic proportional arc
        if body_len >= 130:
            splits = [
                ("verse", 0.24),
                ("chorus", 0.28),
                ("verse", 0.18),
                ("chorus", 0.30),
            ]
        else:
            splits = [
                ("verse", 0.34),
                ("chorus", 0.36),
                ("verse", 0.12),
                ("chorus", 0.18),
            ]
        cur = intro_end
        v_i = c_i = 0
        for kind, frac in splits:
            nxt = round(min(outro_start, cur + body_len * frac), 1)
            if nxt - cur < 8:
                continue
            if kind == "verse":
                v_i += 1
                sections.append({"id": f"verse{v_i}", "label": f"主歌 {v_i} · 文化慢节奏", "kind": "verse", "start": cur, "end": nxt})
            else:
                c_i += 1
                sections.append({"id": f"chorus{c_i}", "label": f"副歌 {c_i} · 高燃近景", "kind": "chorus", "start": cur, "end": nxt})
            cur = nxt
    else:
        # Hysteresis segmentation on actual RMS energy
        thresh_hi = lo_q + spread * 0.52
        thresh_lo = lo_q + spread * 0.38
        labels: list[str] = []
        state = "verse"
        for s in body:
            if state == "verse" and s >= thresh_hi:
                state = "chorus"
            elif state == "chorus" and s <= thresh_lo:
                state = "verse"
            labels.append(state)

        # Collapse runs & merge micro-runs (< 14s) into neighbors
        runs: list[list[Any]] = []
        for idx, lb in enumerate(labels):
            if not runs or runs[-1][0] != lb:
                runs.append([lb, idx, idx + 1])
            else:
                runs[-1][2] = idx + 1
        merged: list[list[Any]] = []
        for r in runs:
            if merged and (r[2] - r[1]) < 14:
                merged[-1][2] = r[2]
            elif merged and merged[-1][0] == r[0]:
                merged[-1][2] = r[2]
            else:
                merged.append(r)
        if len(merged) >= 2 and (merged[0][2] - merged[0][1]) < 14:
            merged[1][1] = merged[0][1]
            merged.pop(0)
        # Ensure at least one verse and one chorus exist
        kinds_present = {r[0] for r in merged}
        if len(kinds_present) == 1:
            mid = len(body) // 2
            merged = [["verse", 0, mid], ["chorus", mid, len(body)]]

        v_i = c_i = 0
        for kind, s_off, e_off in merged:
            st = round(intro_end + s_off, 1)
            en = round(min(outro_start, intro_end + e_off), 1)
            if en - st < 4:
                continue
            if kind == "verse":
                v_i += 1
                sections.append({"id": f"verse{v_i}", "label": f"主歌 {v_i} · 文化慢节奏", "kind": "verse", "start": st, "end": en})
            else:
                c_i += 1
                sections.append({"id": f"chorus{c_i}", "label": f"副歌 {c_i} · 高燃近景", "kind": "chorus", "start": st, "end": en})

    # Snap last body end to outro_start
    if sections:
        sections[-1]["end"] = outro_start
    sections.append({"id": "outro", "label": "尾声 · 捧杯荣耀", "kind": "outro", "start": outro_start, "end": dur})
    return sections


def _pick_next(
    preferred_beats: list[str],
    fallback_beats: list[str],
    all_beats: list[str],
    by_beat: dict[str, list[dict[str, Any]]],
    use_count: dict[str, int],
    source_use_count: dict[str, int],
    last_file: str | None,
) -> dict[str, Any] | None:
    """Strictly pick an UNUSED clip first (preferred -> fallback -> any beat),
    balancing across distinct source videos so one base video never dominates.

    Only allows reusing a clip if every single active clip in the entire pool
    has already been used at least once.
    """
    # Pass 1: strictly unused clips (use_count == 0), preferring least-used source_vid
    for group in (preferred_beats, fallback_beats, all_beats):
        cands = []
        seen = set()
        for b in group:
            for c in by_beat.get(b, []):
                if use_count.get(c["file"], 0) == 0 and c["file"] not in seen:
                    cands.append(c)
                    seen.add(c["file"])
        if cands:
            cands.sort(key=lambda c: (
                group.index(c["beat"]) if c["beat"] in group else 99,
                -int(c.get("priority") or 0),
                source_use_count.get(str(c.get("source_vid") or ""), 0),
                c["file"],
            ))
            return cands[0]

    # Pass 2 (only when entire pool is exhausted): least-used, never back-to-back
    all_cands = [c for b in all_beats for c in by_beat.get(b, [])]
    if not all_cands:
        return None
    non_repeat = [c for c in all_cands if c["file"] != last_file]
    pool = non_repeat if non_repeat else all_cands
    pool.sort(key=lambda c: (use_count.get(c["file"], 0), source_use_count.get(str(c.get("source_vid") or ""), 0), c["file"]))
    return pool[0]


def generate_segments(
    active_clips: list[dict[str, Any]],
    sections: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Locked 3-part strictly-chronological alternating narrative formula:
      1. 开场: 球场慢镜航拍 (0.72x) + 开场·TIFO + 独立球迷氛围 (纯氛围素材，绝不借用 TIFO)
      2. 中间 (严格按 era 从早到晚单调递增，绝不倒退!):
         - 主线: 进球 (`比赛·进球`) 与 名场面 (`名场面`，含特定历史比赛的球迷画面) 按年代双指针归并，同年同月严格交替
         - 独立球迷过场 (`比赛·球迷`): 仅从纯 `fans` 氛围池取不重叠切片（绝不循环重复、绝不拿 TIFO 充数）
         - 中段·TIFO (`中段·TIFO`): 在偏前/中段节点穿插（每首至少 2 次 TIFO，曲长≥200s且池≥3条时 3 次）
      3. 末尾: 独立球迷氛围 + 球场慢镜航拍 (0.72x)
    """
    if not active_clips or not sections:
        return []
    total_dur = float(sections[-1]["end"])

    def section_at(sec_t: float) -> dict[str, Any]:
        for s in sections:
            if float(s["start"]) <= sec_t < float(s["end"]):
                return s
        return sections[-1]

    openers = sorted([c for c in active_clips if c.get("role") == "opening_aerial"], key=lambda c: c["file"])
    closers = sorted([c for c in active_clips if c.get("role") == "closing_aerial"], key=lambda c: c["file"])
    reserved: set[str] = set()

    opener = openers[0] if openers else None
    if opener:
        reserved.add(opener["file"])
    closer = next((c for c in closers if c["file"] not in reserved), None)
    if closer:
        reserved.add(closer["file"])

    # Dedicated TIFO pool (excluding opening/closing aerials; true TIFO/mosaic/pyro prioritized over secondary aerials)
    tifo_pool = sorted(
        [c for c in active_clips if c["file"] not in reserved and c.get("beat") == "tifo"],
        key=lambda c: (
            1 if ("aerial" in c["file"].lower() or "航拍" in (c.get("desc") or "")) else 0,
            -int(c.get("priority") or 0),
            0 if c.get("role") in ("tifo", "fans_intro") else 1,
            int(c.get("era") or 999999),
            c["file"],
        ),
    )

    # Separate walkout / tunnel clips from fans!
    walkout_pool = sorted(
        [
            c for c in active_clips
            if c["file"] not in reserved and c.get("beat") == "walkout" and c.get("role") != "history"
        ],
        key=lambda c: (-int(c.get("priority") or 0), c["file"]),
    )
    walkout_files = {c["file"] for c in walkout_pool}

    # Pure generic fans atmosphere pool ONLY (NEVER falls back to tifo_pool; NEVER steals match-specific history fans clips!)
    generic_fans_pool = sorted(
        [
            c for c in active_clips
            if c["file"] not in reserved and c["file"] not in walkout_files
            and c.get("beat") == "fans" and c.get("role") != "history"
        ],
        key=lambda c: (0 if c.get("role") == "fans_intro" else 1, c["file"]),
    )
    tifo_files = {c["file"] for c in tifo_pool}
    generic_fans_files = {c["file"] for c in generic_fans_pool}

    # Strictly non-overlapping, non-wrapping TIFO slicer
    # - >= 2 TIFO files: each file used at most 1 time
    # - == 1 TIFO file: at most 2 widely spaced non-overlapping slices to satisfy >= 2 TIFO target
    tifo_uses: dict[str, int] = {}
    tifo_cursor: dict[str, float] = {}
    last_tifo_file: str | None = None
    max_tifo_per_file = 1 if len(tifo_pool) >= 2 else 2

    def _is_personal_tifo(c: dict[str, Any]) -> bool:
        """True for individual farewell / tribute / memorial TIFOs (keep in middle timeline, NOT opening!)."""
        txt = f"{c.get('file', '')} {c.get('match_name', '')} {c.get('event', '')} {c.get('desc', '')}".lower()
        return any(k in txt for k in (
            "告别", "致敬", "悼念", "怀念", "力挺", "医护",
            "farewell", "merci", "danke", "infinit", "grazie", "forca_tito",
            "muller", "kaiser", "modric", "vazquez", "kroos", "henry", "shankly", "ferguson", "medics",
        ))

    def take_tifo(dur_s: float, prefer_newest: bool = False, exclude_personal: bool = False) -> tuple[dict[str, Any], float, float] | None:
        nonlocal last_tifo_file
        if not tifo_pool:
            return None
        pool = [c for c in tifo_pool if tifo_uses.get(c["file"], 0) < max_tifo_per_file]
        if exclude_personal:
            pool = [c for c in pool if not _is_personal_tifo(c)]
        cands = sorted(
            pool,
            key=lambda c: (
                tifo_uses.get(c["file"], 0),
                1 if c["file"] == last_tifo_file else 0,
                1 if ("aerial" in c["file"].lower() or "航拍" in (c.get("desc") or "")) else 0,
                -int(c.get("priority") or 0),
                -int(c.get("era") or 0) if prefer_newest else int(c.get("era") or 999999),
                tifo_pool.index(c),
            ),
        )
        for pick in cands:
            cd = max(1.5, float(pick.get("duration") or 5.0))
            uses = tifo_uses.get(pick["file"], 0)
            cur = tifo_cursor.get(pick["file"], 0.0)
            if uses == 1 and cd >= 12.0:
                # Jump to the second half of a single long TIFO clip for visual variety
                cur = max(cur, min(cd * 0.55, max(0.0, cd - dur_s)))
            if cd - cur < 2.8:
                continue
            in_s = round(cur, 2)
            actual = round(min(dur_s, cd - in_s), 2)
            tifo_cursor[pick["file"]] = round(in_s + actual + 1.5, 2)
            tifo_uses[pick["file"]] = uses + 1
            last_tifo_file = pick["file"]
            return pick, in_s, actual
        return None

    # Strictly non-overlapping, NEVER-wrapping generic fans slicer
    # - dur < 16s: at most 1 slice per file
    # - dur >= 16s: at most 2 widely spaced non-overlapping slices per file
    fan_uses: dict[str, int] = {}
    fan_cursor: dict[str, float] = {}
    last_fan_file: str | None = None

    def take_fan(dur_s: float) -> tuple[dict[str, Any], float, float] | None:
        nonlocal last_fan_file
        if not generic_fans_pool:
            return None
        cands = []
        for c in generic_fans_pool:
            cd = max(1.5, float(c.get("duration") or 5.0))
            cap = 2 if cd >= 16.0 else 1
            if fan_uses.get(c["file"], 0) >= cap:
                continue
            cur = fan_cursor.get(c["file"], 0.0)
            if cd - cur < 2.5:
                continue
            cands.append(c)
        if not cands:
            return None
        cands.sort(key=lambda c: (
            fan_uses.get(c["file"], 0),
            1 if c["file"] == last_fan_file else 0,
            c["file"],
        ))
        pick = cands[0]
        cd = max(1.5, float(pick.get("duration") or 5.0))
        uses = fan_uses.get(pick["file"], 0)
        cur = fan_cursor.get(pick["file"], 0.0)
        if uses == 1 and cd >= 16.0:
            cur = max(cur, min(cd * 0.55, max(0.0, cd - dur_s)))
        in_s = round(cur, 2)
        actual = round(min(dur_s, cd - in_s), 2)
        if actual < 2.2:
            return None
        fan_cursor[pick["file"]] = round(in_s + actual + 2.0, 2)
        fan_uses[pick["file"]] = uses + 1
        last_fan_file = pick["file"]
        return pick, in_s, actual

    def match_phase(c: dict[str, Any]) -> int:
        """Return 0..7 real-world in-match / event phase so same-YYYYMM clips always follow
        true chronological order: pre-match/tifo -> early/1st goal -> mid goal -> late/penalty
        -> winner -> manager/reaction -> full-time/crowd -> trophy lift.
        """
        beat = str(c.get("beat") or "")
        text = f"{c.get('file', '')} {c.get('event', '')} {c.get('desc', '')}".lower()
        # 1) Trophy lift / title celebration always comes LAST in a month
        if beat == "trophy" or any(k in text for k in ("trophy", "捧杯", "举杯", "高举欧冠", "高举奖杯", "高举英超", "大耳朵杯", "金杯", "颁奖", "夺冠庆典")):
            return 7
        # 2) Pre-match / walkout / TIFO
        if beat == "tifo" or any(k in text for k in ("tunnel", "walkout", "通道", "列队", "赛前", "入场")):
            return 0
        # 3) Goal clips (checked before celebration keywords because goal descs include '+庆祝')
        # When an exact numeric minute is known (not shootout), keep ALL in-play goals in phase=2
        # so parse_minute() sorts them strictly by true clock minute (e.g. 54' before 60' equalizer!).
        if beat in ("goal_closeup", "goal_team", "goal"):
            m_str = str(c.get("minute") or "").strip()
            if m_str:
                if "点球" in m_str:
                    return 4 if any(k in text for k in ("制胜", "绝杀", "winner", "winning")) else 3
                return 2
            if any(k in text for k in ("绝杀", "制胜", "winner", "winning", "一锤定音", "9248", "9320", "93:20")):
                return 4
            if any(k in text for k in ("首球", "首开", "开局", "第一脚", "第1", "fk1", "1st", "equalizer", "扳平", "绝平", "补时第1")):
                return 1
            if any(k in text for k in ("第三球", "第3", "3rd", "第四", "第五", "8th", "点球")):
                return 3
            return 2
        # 4) Penalty save (during shootout / extra time, before winning kick)
        if any(k in text for k in ("扑点", "点球大战")):
            return 3
        # 5) Full-time / post-match / pitch invasion / farewell
        if any(k in text for k in ("终场", "哨响", "_ft_", "ft.", "冲场", "赛后", "伏地痛哭", "勾肩搭背", "看台齐声", "致敬", "告别")):
            return 6
        # 6) Manager / mid-match celebration / reaction
        if beat == "manager" or any(k in text for k in ("怒吼", "挥拳", "替补席")):
            return 5
        if beat == "celebration":
            if any(k in text for k in ("夺冠", "champion", "冠军")):
                return 6
            return 5
        return 5

    def parse_minute(m: str | None) -> float:
        """Convert match minute string like \"90+3'\" or \"点球大战\" to sortable float."""
        s = str(m or "").strip()
        if not s:
            return 999.0
        if "点球" in s:
            return 130.0
        s = s.replace("'", "").replace("’", "")
        if "+" in s:
            parts = s.split("+", 1)
            try:
                return float(parts[0]) + float(parts[1]) * 0.1
            except ValueError:
                return 999.0
        try:
            return float(s)
        except ValueError:
            return 999.0

    def date_key(c: dict[str, Any]) -> int:
        """Return YYYYMMDD integer for strict day-level chronological ordering
        (keeps UCL 1st-leg and 2nd-leg matches cleanly separated!).
        """
        ymd = str(c.get("date_ymd") or "").strip().replace("-", "")
        if len(ymd) == 8 and ymd.isdigit():
            return int(ymd)
        e = int(c.get("era") or 999999)
        return e if e >= 10000000 else e * 100

    def story_sort_key(c: dict[str, Any]) -> tuple[int, int, float, str]:
        return (date_key(c), match_phase(c), parse_minute(c.get("minute")), c["file"])

    # Chronological match goals & iconic moments pools (including match-specific historical fans clips!)
    raw_goals = sorted(
        [
            c for c in active_clips
            if c["file"] not in reserved and c["file"] not in tifo_files and c["file"] not in generic_fans_files
            and c.get("beat") in ("goal_closeup", "goal_team", "goal")
        ],
        key=story_sort_key,
    )
    # Deduplicate same-goal clips (exact same (era, minute) when minute is a specific clock time,
    # NOT "点球大战" where multiple kicks share the label). Keep highest-priority / goal_closeup / longest clip.
    goals_pool: list[dict[str, Any]] = []
    seen_goal_keys: dict[tuple[int, str], int] = {}
    def _goal_rank(c: dict[str, Any]) -> tuple[int, int, float]:
        return (
            1 if c.get("beat") == "goal_closeup" else 0,
            int(c.get("priority") or 0),
            float(c.get("duration") or 0.0),
        )
    for g in raw_goals:
        gm = str(g.get("minute") or "").strip()
        if gm and "点球" not in gm:
            key = (date_key(g), gm)
            if key in seen_goal_keys:
                prev_idx = seen_goal_keys[key]
                if _goal_rank(g) > _goal_rank(goals_pool[prev_idx]):
                    goals_pool[prev_idx] = g
                continue
            seen_goal_keys[key] = len(goals_pool)
        goals_pool.append(g)
    # Cap goals per single match (date_key, match_name) to at most 2 so one match never dominates with 3+ consecutive goals
    by_match: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for g in goals_pool:
        mk_key = (date_key(g), str(g.get("match_name") or ""))
        by_match.setdefault(mk_key, []).append(g)
    capped_goals: list[dict[str, Any]] = []
    for mk_key, grp in by_match.items():
        if len(grp) <= 2:
            capped_goals.extend(grp)
        else:
            # Prefer winner / late drama (phase 4) and highest _goal_rank, then restore chronological order
            def _match_keep_score(c: dict[str, Any]) -> tuple[int, int, int, float]:
                return (1 if match_phase(c) == 4 else 0, *_goal_rank(c))
            top2 = sorted(grp, key=_match_keep_score, reverse=True)[:2]
            top2.sort(key=story_sort_key)
            capped_goals.extend(top2)
    goals_pool = sorted(capped_goals, key=story_sort_key)
    # 65-70% atmosphere/city/TIFO/moments vs 30-35% crown-jewel goals:
    # Keep only the top 7-8 highest-priority iconic goals per song (preserving >= 1 1990s cameo if available).
    max_goals = 8 if total_dur >= 195 else 7
    if len(goals_pool) > max_goals:
        retros = [g for g in goals_pool if date_key(g) < 20000101]
        modern = [g for g in goals_pool if date_key(g) >= 20000101]
        picked_goals: list[dict[str, Any]] = []
        if retros:
            picked_goals.append(max(retros, key=lambda c: (int(c.get("priority") or 0), *_goal_rank(c))))
        rem_slots = max_goals - len(picked_goals)
        modern_ranked = sorted(
            modern,
            key=lambda c: (int(c.get("priority") or 0), 1 if c.get("beat") == "goal_closeup" else 0, 1 if match_phase(c) == 4 else 0, float(c.get("duration") or 0.0)),
            reverse=True,
        )
        picked_goals.extend(modern_ranked[:rem_slots])
        goals_pool = sorted(picked_goals, key=story_sort_key)

    # Dedicated city landmark pools (opening 2-3 + middle 3-5; each file used at most ONCE!)
    open_landmarks = sorted(
        [c for c in active_clips if c["file"] not in reserved and c.get("beat") == "landmark" and c.get("role") == "opening_landmark"],
        key=lambda c: (-int(c.get("priority") or 0), c["file"]),
    )
    mid_landmarks_all = sorted(
        [c for c in active_clips if c["file"] not in reserved and c.get("beat") == "landmark" and c.get("role") != "opening_landmark"],
        key=lambda c: (-int(c.get("priority") or 0), c["file"]),
    )
    # Promote leftover opening_landmarks into mid_landmarks if we have > 3 opening landmarks
    selected_open_lm = open_landmarks[:3]
    selected_open_lm_files = {c["file"] for c in selected_open_lm}
    selected_mid_lm = (mid_landmarks_all + [c for c in open_landmarks[3:] if c["file"] not in selected_open_lm_files])[:5]
    landmark_files = {c["file"] for c in active_clips if c.get("beat") == "landmark"}

    raw_moments = sorted(
        [
            c for c in active_clips
            if c["file"] not in reserved and c["file"] not in tifo_files
            and c["file"] not in generic_fans_files and c["file"] not in walkout_files
            and c["file"] not in landmark_files
            and (
                c.get("beat") in ("manager", "celebration", "trophy", "tears")
                or (c.get("beat") in ("fans", "walkout") and c.get("role") == "history")
            )
        ],
        key=story_sort_key,
    )
    # Cap tears/injury/missed-penalty clips to <= 4 distinct high-impact moments per song
    # (picking a balanced mix of missed_penalty + injury + tears so heartbreak hits hard without dragging!)
    tears_cands = [c for c in raw_moments if c.get("beat") == "tears"]
    other_moments = [c for c in raw_moments if c.get("beat") != "tears"]
    if len(tears_cands) > 4:
        picked_tears: list[dict[str, Any]] = []
        used_t_files: set[str] = set()
        # Pick 1 missed_penalty, 1 injury, and 2 tears (preferring pre-2023 heartbreak before final redemption!)
        for mtype in ("missed_penalty", "injury", "tears", "tears"):
            cands = [
                c for c in tears_cands
                if c["file"] not in used_t_files
                and (str(c.get("moment_type") or "").lower() == mtype or (mtype == "tears" and not c.get("moment_type")))
            ]
            if not cands:
                cands = [c for c in tears_cands if c["file"] not in used_t_files]
            if not cands:
                break
            # Prefer earlier iconic heartbreak (before 2023) for first picks so redemption follows chronologically!
            cands.sort(key=lambda c: (-int(c.get("priority") or 0), 0 if date_key(c) < 20230101 else 1, date_key(c)))
            picked_tears.append(cands[0])
            used_t_files.add(cands[0]["file"])
        moments_pool = sorted(other_moments + picked_tears, key=story_sort_key)
    else:
        moments_pool = raw_moments

    slow_rate = 0.72
    open_aerial_dur = round(min(7.5 if total_dur >= 150 else 5.8, float(opener.get("duration") or 8) / slow_rate), 2) if opener else 0.0
    close_aerial_dur = round(min(9.0 if total_dur >= 150 else 7.0, float(closer.get("duration") or 8) / slow_rate), 2) if closer else 0.0
    open_tifo_dur = 4.0 if total_dur >= 150 else 3.6
    mid_tifo_dur = 4.2 if total_dur >= 150 else 3.8
    open_fan_dur = 4.2 if total_dur >= 150 else 3.6
    open_walkout_dur = 4.5 if total_dur >= 150 else 3.8
    close_fan_dur = 4.5 if total_dur >= 150 else 3.8

    # Reserve up to 3 DISTINCT club-wide opening TIFOs in the intro (strictly excluding personal farewell/tribute TIFOs!)
    open_tifos: list[tuple[dict[str, Any], float, float]] = []
    club_tifo_cnt = sum(1 for c in tifo_pool if not _is_personal_tifo(c))
    target_open_tifos = min(3, club_tifo_cnt)
    ot_dur = 3.5 if target_open_tifos >= 3 else open_tifo_dur
    for _ in range(target_open_tifos):
        ot = take_tifo(ot_dur, prefer_newest=True, exclude_personal=True)
        if ot:
            open_tifos.append(ot)
    # Target at least 8 total TIFOs per video whenever the club's TIFO pool allows (up to 6 mid-song TIFOs across distinct eras)
    mid_tifos: list[tuple[dict[str, Any], float, float]] = []
    target_mid = max(5, 8 - len(open_tifos)) if len(tifo_pool) >= 4 else (1 if len(open_tifos) < 2 else 3)
    for _ in range(target_mid):
        mt = take_tifo(mid_tifo_dur, prefer_newest=False, exclude_personal=False)
        if mt:
            mid_tifos.append(mt)

    # Reserve opening walkout (tunnel) clip if present
    open_walkout = None
    if walkout_pool:
        wc = walkout_pool[0]
        open_walkout = (wc, 0.0, round(min(open_walkout_dur, float(wc.get("duration") or open_walkout_dur)), 2))

    # Reserve opening & closing generic fans first (only if non-repeating pure fans clips exist)
    open_fan = take_fan(open_fan_dur)
    close_fan = take_fan(close_fan_dur)

    # Pre-collect all remaining non-repeating generic fan slices for middle match_fans cutaways
    fan_rhythm = [3.2, 3.8, 3.0, 4.0, 3.5, 3.2]
    mid_fan_slices: list[tuple[dict[str, Any], float, float]] = []
    while True:
        fc = take_fan(fan_rhythm[len(mid_fan_slices) % len(fan_rhythm)])
        if not fc:
            break
        mid_fan_slices.append(fc)

    bookend_dur = (
        open_aerial_dur
        + len(selected_open_lm) * 2.2
        + sum(ot[2] for ot in open_tifos)
        + (open_fan[2] if open_fan else 0.0)
        + (open_walkout[2] if open_walkout else 0.0)
        + (close_fan[2] if close_fan else 0.0)
        + close_aerial_dur
    )
    body_dur = max(12.0, total_dur - bookend_dur)

    # Strict 2-pointer chronological merge of goals_pool and moments_pool:
    # - (era, match_phase) is GUARANTEED monotonically non-decreasing (never goes backwards in year OR inside a match!)
    # - within the exact same (era, phase), alternate goal <-> moment
    rem_g = list(goals_pool)
    rem_m = list(moments_pool)
    story_seq: list[tuple[str, dict[str, Any]]] = []
    last_kind: str | None = None
    last_era: int | None = None
    last_moment_beat: str | None = None

    while rem_g or rem_m:
        if not rem_m:
            g = rem_g.pop(0)
            story_seq.append(("goal", g))
            last_kind = "goal"
            last_era = date_key(g)
            continue
        if not rem_g:
            m = rem_m.pop(0)
            story_seq.append(("moment", m))
            last_kind = "moment"
            last_era = date_key(m)
            last_moment_beat = m.get("beat")
            continue
        gk = (date_key(rem_g[0]), match_phase(rem_g[0]))
        mk = (date_key(rem_m[0]), match_phase(rem_m[0]))
        # When last item was a goal FROM THE EXACT SAME MATCH DAY and rem_m has a mid-match reaction (phase=5),
        # weave it in right now so goals alternate cleanly without mixing UCL 1st/2nd legs!
        if last_kind == "goal" and last_era == gk[0] and mk[0] == gk[0] and mk[1] == 5 and gk[1] <= 4:
            same_m = [idx for idx, x in enumerate(rem_m) if (date_key(x), match_phase(x)) == mk]
            pick_idx = next((idx for idx in same_m if rem_m[idx].get("beat") != last_moment_beat), same_m[0])
            m = rem_m.pop(pick_idx)
            story_seq.append(("moment", m))
            last_kind = "moment"
            last_era = mk[0]
            last_moment_beat = m.get("beat")
        elif gk < mk:
            g = rem_g.pop(0)
            story_seq.append(("goal", g))
            last_kind = "goal"
            last_era = gk[0]
        elif mk < gk:
            same_m = [idx for idx, x in enumerate(rem_m) if (date_key(x), match_phase(x)) == mk]
            pick_idx = next((idx for idx in same_m if rem_m[idx].get("beat") != last_moment_beat), same_m[0])
            m = rem_m.pop(pick_idx)
            story_seq.append(("moment", m))
            last_kind = "moment"
            last_era = mk[0]
            last_moment_beat = m.get("beat")
        else:
            if last_kind == "goal" and last_era == gk[0]:
                same_m = [idx for idx, x in enumerate(rem_m) if (date_key(x), match_phase(x)) == mk]
                pick_idx = next((idx for idx in same_m if rem_m[idx].get("beat") != last_moment_beat), same_m[0])
                m = rem_m.pop(pick_idx)
                story_seq.append(("moment", m))
                last_kind = "moment"
                last_era = mk[0]
                last_moment_beat = m.get("beat")
            else:
                g = rem_g.pop(0)
                story_seq.append(("goal", g))
                last_kind = "goal"
                last_era = gk[0]

    # Trim story_seq only if there are way more clips than fit (preserving strict chronological order!)
    fixed_mid_est = sum(mt[2] for mt in mid_tifos) + sum(mf[2] for mf in mid_fan_slices)
    max_story_items = max(6, int(round(max(24.0, body_dur - fixed_mid_est) / 5.2)))
    if len(story_seq) > max_story_items:
        def keep_score(item: tuple[str, dict[str, Any]], era_cnt: int) -> tuple[int, float, int]:
            kind, c = item
            b = str(c.get("beat") or "")
            # Protect singleton eras first so no decade/era disappears
            singleton = 1 if era_cnt <= 1 else 0
            base = 5.0 if b == "goal_closeup" else (4.4 if b in ("trophy", "manager") else (4.0 if b == "celebration" else 3.6))
            return (singleton, base + int(c.get("priority") or 0) * 0.5, -int(c.get("duration") or 0))

        while len(story_seq) > max_story_items:
            era_counts: dict[int, int] = {}
            for _, c in story_seq:
                e = int(c.get("era") or 999999)
                era_counts[e] = era_counts.get(e, 0) + 1
            drop_i = min(range(len(story_seq)), key=lambda idx: keep_score(story_seq[idx], era_counts[int(story_seq[idx][1].get("era") or 999999)]))
            story_seq.pop(drop_i)

    # Build middle body_items: [clip, in_s, target_dur, rate, role, unit_label, is_fixed]
    # Then insert mid_tifos and mid_fan_slices STRICTLY at their own chronological (era, phase) position
    # so EVERY segment in the entire middle body is 100% monotonically ordered (zero era jumps like 2008 -> 2013 -> 2008!).
    goal_rhythm = [7.5, 9.8, 6.2, 10.5, 7.8, 6.0, 9.0, 6.8, 8.5, 7.2]
    moment_rhythm = [4.5, 6.8, 3.6, 7.5, 5.0, 3.8, 6.2, 4.2, 5.8, 3.5]
    body_items: list[list[Any]] = []
    g_cnt = m_cnt = 0

    def moment_unit_label(c: dict[str, Any]) -> str:
        """Return an explanatory functional subtype label for 名场面 (e.g. 名场面：教练振臂)."""
        _MTYPE_MAP = {
            "missed_penalty": "名场面：点球不进落泪",
            "injury": "名场面：伤退落泪",
            "tears": "名场面：伤心落泪",
            "heartbreak": "名场面：失意落泪",
            "farewell": "名场面：告别落泪",
        }
        explicit = str(c.get("moment_type") or "").strip()
        if explicit:
            low = explicit.lower()
            if low in _MTYPE_MAP:
                return _MTYPE_MAP[low]
            return explicit if explicit.startswith("名场面") else f"名场面：{explicit}"
        beat = str(c.get("beat") or "")
        txt = f"{c.get('file', '')} {c.get('event', '')} {c.get('desc', '')}".lower()
        cat = str(c.get("category") or "").lower()
        # 1) Emotional heartbreak / injury / missed penalty
        if cat == "missed_penalty" or any(k in txt for k in ("点球不进", "罚丢", "失点", "踢飞点球", "滑倒")):
            return "名场面：点球不进落泪" if any(k in txt for k in ("哭", "泪", "泣", "tears", "cry")) else "名场面：点球不进"
        if cat == "injury" or any(k in txt for k in ("受伤", "伤退", "担架", "肩伤", "膝伤", "acl", "injury")):
            return "名场面：伤退落泪"
        if beat == "tears" or cat == "tears" or any(k in txt for k in ("痛哭", "落泪", "流泪", "泣不成声", "相拥落泪", "伤心", "tears", "crying")):
            return "名场面：伤心落泪"
        # 2) Trophy lift / medal / title celebration
        if beat == "trophy" or any(k in txt for k in ("trophy", "lift", "捧杯", "举杯", "高举欧冠", "高举奖杯", "高举英超", "大耳朵杯", "金杯", "颁奖", "夺冠庆典", "金牌")):
            return "名场面：捧杯加冕"
        # 3) Walkout / tunnel
        if beat == "walkout" or any(k in txt for k in ("tunnel", "walkout", "出场", "通道")):
            return "名场面：球员出场"
        # 4) Manager / coach
        if beat == "manager" or any(k in txt for k in ("穆里尼奥", "克洛普", "瓜迪奥拉", "安切洛蒂", "温格", "阿尔特塔", "弗格森", "恩里克", "图赫尔", "齐达内", "曼奇尼")):
            if any(k in txt for k in ("狂奔", "冲入")):
                return "名场面：教练狂奔"
            if any(k in txt for k in ("怒吼", "咆哮", "咆")):
                return "名场面：教练怒吼"
            if any(k in txt for k in ("拥抱", "相拥")):
                return "名场面：教练相拥"
            if any(k in txt for k in ("鼓掌", "致敬")):
                return "名场面：教练致敬"
            if any(k in txt for k in ("挥拳", "振臂", "双拳", "跃起", "跳跃", "欢呼", "狂喜")):
                return "名场面：教练振臂"
            if beat == "manager":
                return "名场面：教练反应"
        # 5) Goalkeeper / defense
        if any(k in txt for k in ("扑点", "飞身扑")):
            return "名场面：门将扑点"
        if any(k in txt for k in ("神扑", "扑救", "一防二", "门线", "解围", "防守")):
            return "名场面：防守神扑"
        # 6) Fans / historical crowd moment
        if beat == "fans" or any(k in txt for k in ("冲场", "勾肩搭背", "看台齐声", "挥舞围巾", "全场沸腾", "球迷")):
            return "名场面：球迷狂欢"
        # 7) Celebrations (specific -> team -> solo)
        if any(k in txt for k in ("晒", "10号球衣", "举起球衣")):
            return "名场面：晒球衣"
        if any(k in txt for k in ("雪茄",)):
            return "名场面：叼雪茄庆祝"
        if any(k in txt for k in ("名宿", "红毯", "巡游", "125周年", "致敬", "告别")):
            return "名场面：传奇致敬"
        if any(k in txt for k in ("慢镜", "回放")):
            return "名场面：慢镜回放"
        if any(k in txt for k in ("全队", "叠罗汉", "簇拥", "相拥", "队友", "围拢", "终场", "狂欢")):
            return "名场面：团体庆祝"
        if any(k in txt for k in ("滑跪", "siu", "双手指天", "怒吼", "狂奔", "张臂", "振臂", "庆祝")):
            return "名场面：个人庆祝"
        return "名场面：经典瞬间"

    for kind, c in story_seq:
        cd = max(3.0, float(c.get("duration") or 8))
        is_retro = date_key(c) < 20000101
        if kind == "goal":
            target = goal_rhythm[g_cnt % len(goal_rhythm)]
            if is_retro:
                target = min(target, 5.2)
            g_cnt += 1
            dur = round(min(cd, max(3.2 if is_retro else 4.2, target)), 2)
            in_s = round(min(4.0, (cd - dur) * 0.35), 2) if cd > dur + 4.0 else 0.0
            body_items.append([c, in_s, dur, 1.0, "match_goal", "比赛·进球", False])
        else:
            target = moment_rhythm[m_cnt % len(moment_rhythm)]
            if is_retro:
                target = min(target, 4.0)
            m_cnt += 1
            if c.get("beat") == "trophy":
                target = max(target, 4.8 if is_retro else 5.8)
            dur = round(min(cd, max(2.6 if is_retro else 3.2, target)), 2)
            body_items.append([c, 0.0, dur, 1.0, "moment", moment_unit_label(c), False])

    def insert_chronological(item: list[Any], phase_override: int | None = None) -> None:
        c = item[0]
        dk = date_key(c)
        ph = match_phase(c) if phase_override is None else phase_override
        ins_idx = len(body_items)
        for bi, existing in enumerate(body_items):
            ek = date_key(existing[0])
            ep = match_phase(existing[0])
            if (ek, ep) > (dk, ph):
                ins_idx = bi
                break
        body_items.insert(ins_idx, item)

    # Insert mid_tifos (sorted earliest-era first) at their true chronological era boundary (phase=0, opening that month's block)
    # Skip a second mid_tifo from the exact same era so two mid_tifos never sit back-to-back
    used_mid_tifo_eras: set[int] = set()
    for mt in sorted(mid_tifos, key=lambda x: (int(x[0].get("era") or 999999), x[0]["file"])):
        mt_era = int(mt[0].get("era") or 999999)
        if mt_era in used_mid_tifo_eras:
            continue
        used_mid_tifo_eras.add(mt_era)
        insert_chronological([mt[0], mt[1], mt[2], 1.0, "mid_tifo", "中段·TIFO", True], phase_override=0)

    # Insert generic match_fans slices: FIRST prioritize breaking up two consecutive match_goals of compatible era,
    # then insert any remaining at their chronological era (skipping back-to-back match_fans from the same era).
    used_mid_fan_eras: set[int] = set()
    for fc in sorted(mid_fan_slices, key=lambda x: (int(x[0].get("era") or 999999), x[0]["file"])):
        fc_era = int(fc[0].get("era") or 999999)
        placed = False
        # Try placing between two consecutive match_goals only if it stays strictly chronological (prev_era <= fc_era <= next_era)
        for bi in range(len(body_items) - 1):
            if body_items[bi][4] == "match_goal" and body_items[bi + 1][4] == "match_goal":
                e1 = int(body_items[bi][0].get("era") or 0)
                e2 = int(body_items[bi + 1][0].get("era") or 999999)
                if e1 <= fc_era <= e2:
                    body_items.insert(bi + 1, [fc[0], fc[1], fc[2], 1.0, "match_fans", "比赛·球迷", True])
                    used_mid_fan_eras.add(fc_era)
                    placed = True
                    break
        if placed:
            continue
        if fc_era in used_mid_fan_eras:
            continue
        used_mid_fan_eras.add(fc_era)
        insert_chronological([fc[0], fc[1], fc[2], 1.0, "match_fans", "比赛·球迷", True], phase_override=5)

    # Proportionally scale non-fixed story items to match body_dur cleanly
    fixed_sum = sum(x[2] for x in body_items if x[6])
    flex_items = [x for x in body_items if not x[6]]
    target_flex = max(8.0, body_dur - fixed_sum)
    if flex_items:
        for pass_idx in range(6):
            s = sum(x[2] for x in flex_items)
            if s <= 0 or abs(s - target_flex) < 0.4:
                break
            scale = target_flex / s
            for x in flex_items:
                if pass_idx >= 3 and scale > 1.0 and x[1] > 0.0:
                    # Reclaim trimmed early buildup when total pool is shorter than the song
                    x[1] = 0.0
                cd = max(2.0, float(x[0].get("duration") or 6.0) - x[1])
                is_retro = date_key(x[0]) < 20000101
                lo = (2.8 if is_retro else 3.5) if x[4] == "match_goal" else (2.4 if is_retro else 2.8)
                soft_hi = (6.2 if is_retro else 13.0) if x[4] == "match_goal" else (4.8 if is_retro else 9.5)
                hi = min(cd, soft_hi + 2.0) if (is_retro and pass_idx >= 3) else (cd if pass_idx >= 3 else min(cd, soft_hi))
                x[2] = max(lo, min(hi, x[2] * scale))
            s2 = sum(x[2] for x in flex_items)
            if abs(s2 - s) < 0.1 and pass_idx >= 3:
                break

    # Sprinkle 3-5 distinct city landmarks evenly across body_items as era/chapter transition breathers
    if selected_mid_lm and len(body_items) >= 4:
        n_lm = len(selected_mid_lm)
        for li, lmc in enumerate(selected_mid_lm):
            frac = (li + 1) / (n_lm + 1)
            pos = max(1, min(len(body_items) - 1, int(round(frac * len(body_items)))))
            # Prefer a boundary where date_key changes (don't split a same-match goal + celebration)
            best_pos = pos
            for delta in range(0, min(4, len(body_items))):
                for cand_p in (pos + delta, pos - delta):
                    if 1 <= cand_p < len(body_items):
                        d_prev = date_key(body_items[cand_p - 1][0])
                        d_next = date_key(body_items[cand_p][0])
                        if d_prev != d_next and body_items[cand_p - 1][4] != "mid_landmark" and body_items[cand_p][4] != "mid_landmark":
                            best_pos = cand_p
                            break
                if best_pos != pos or (1 <= pos < len(body_items) and date_key(body_items[pos - 1][0]) != date_key(body_items[pos][0])):
                    break
            lm_dur = round(min(2.3, float(lmc.get("duration") or 5.0)), 2)
            body_items.insert(best_pos, [lmc, 0.0, lm_dur, 1.0, "mid_landmark", "中段·地标", True])

    # Avoid back-to-back identical file right between trailing match_fans and close_fan
    if close_fan and body_items and body_items[-1][4] == "match_fans" and body_items[-1][0]["file"] == close_fan[0]["file"]:
        body_items.pop()

    # Assemble final: 开场 (航拍 + 城市地标×2-3 与 TIFO×2-3 + 球迷 交替 + 球员出场) -> 中间 (严格编年体 + 中段地标 + 进球↔名场面/球迷) -> 末尾 (球迷 + 航拍)
    all_items: list[list[Any]] = []
    if opener and open_aerial_dur > 0.5:
        all_items.append([opener, 0.0, open_aerial_dur, slow_rate, "opening_aerial", "开场·航拍", True])
    # Interleave opening_landmarks and opening_tifos smoothly (e.g. aerial -> lm#1 -> tifo#1 -> lm#2 -> fan -> tifo#2 -> lm#3 -> tifo#3)
    if len(selected_open_lm) >= 1:
        lm0 = selected_open_lm[0]
        all_items.append([lm0, 0.0, round(min(2.3, float(lm0.get("duration") or 5.0)), 2), 1.0, "opening_landmark", "开场·地标", True])
    if len(open_tifos) >= 1:
        ot = open_tifos[0]
        all_items.append([ot[0], ot[1], ot[2], 1.0, "opening_tifo", "开场·TIFO", True])
    if len(selected_open_lm) >= 2:
        lm1 = selected_open_lm[1]
        all_items.append([lm1, 0.0, round(min(2.2, float(lm1.get("duration") or 5.0)), 2), 1.0, "opening_landmark", "开场·地标", True])
    if open_fan:
        all_items.append([open_fan[0], open_fan[1], open_fan[2], 1.0, "fans_intro", "开场·球迷", True])
    if len(open_tifos) >= 2:
        ot = open_tifos[1]
        all_items.append([ot[0], ot[1], ot[2], 1.0, "opening_tifo", "开场·TIFO", True])
    for lmx in selected_open_lm[2:]:
        all_items.append([lmx, 0.0, round(min(2.2, float(lmx.get("duration") or 5.0)), 2), 1.0, "opening_landmark", "开场·地标", True])
    for ot in open_tifos[2:]:
        all_items.append([ot[0], ot[1], ot[2], 1.0, "opening_tifo", "开场·TIFO", True])
    if open_walkout:
        all_items.append([open_walkout[0], open_walkout[1], open_walkout[2], 1.0, "opening_walkout", "开场·出场", True])
    all_items.extend(body_items)
    if close_fan:
        all_items.append([close_fan[0], close_fan[1], close_fan[2], 1.0, "fans_outro", "末尾·球迷", True])
    if closer and close_aerial_dur > 0.5:
        all_items.append([closer, 0.0, close_aerial_dur, slow_rate, "closing_aerial", "末尾·航拍", True])

    segments: list[dict[str, Any]] = []
    t = 0.0
    for i, (clip, in_s, dur, rate, role, unit_label, _) in enumerate(all_items):
        if i == len(all_items) - 1:
            t_end = round(total_dur, 2)
        else:
            t_end = round(min(total_dur, t + dur), 2)
        actual_dur = round(t_end - t, 2)
        if actual_dur < 0.8:
            continue
        sec = section_at(t)
        segments.append({
            "file": clip["file"],
            "beat": clip.get("beat") or "other",
            "role": role,
            "unit_label": unit_label,
            "era": clip.get("era"),
            "year_label": clip.get("year_label") or "",
            "date_ym": clip.get("date_ymd") or clip.get("date_ym") or "",
            "date_ymd": clip.get("date_ymd") or "",
            "match_name": clip.get("match_name") or "",
            "minute": clip.get("minute") or "",
            "people": clip.get("people") or "",
            "event": clip.get("event") or "",
            "rate": rate,
            "section": sec["id"],
            "section_kind": sec["kind"],
            "in": round(in_s, 2),
            "dur": actual_dur,
            "t_start": round(t, 2),
            "t_end": t_end,
            "desc": clip.get("desc") or clip["file"],
        })
        t = t_end

    return segments


def build_club_edit_plan(club_dir: Path, audio_dur: float | None = None, rms: list[float] | None = None) -> dict[str, Any]:
    """Read clips_manifest.json (skipping excluded) and write edit_plan.json."""
    man_path = club_dir / "clips_manifest.json"
    man = json.loads(man_path.read_text(encoding="utf-8")) if man_path.is_file() else []
    active = [x for x in man if isinstance(x, dict) and x.get("file") and not x.get("excluded")]
    audio_path = club_dir / "anthem_audio.m4a"
    existing_path = club_dir / "edit_plan.json"
    existing = json.loads(existing_path.read_text(encoding="utf-8")) if existing_path.is_file() else {}

    if rms is None:
        if isinstance(existing.get("rms"), list) and existing["rms"]:
            rms = existing["rms"]
        elif audio_path.is_file():
            rms = compute_rms_curve(audio_path)
        else:
            rms = [0.5] * 120
    if audio_dur is None:
        if existing.get("audio_duration"):
            audio_dur = float(existing["audio_duration"])
        elif audio_path.is_file():
            audio_dur = _probe_duration(audio_path)
        else:
            audio_dur = float(len(rms))

    first_vocal, last_vocal_end = _read_ass_vocal_bounds(club_dir)
    sections = detect_musical_sections(rms, audio_dur, first_vocal=first_vocal, last_vocal_end=last_vocal_end)
    macro_segments = generate_segments(active, sections)
    bpm, bar_sec = estimate_bpm_and_bar(audio_path)
    scene_cuts = load_or_detect_scene_cuts(club_dir, active)
    segments = expand_bayern_microcuts(macro_segments, active, sections, bar_sec, audio_dur, scene_cuts)
    audio_inserts = existing.get("audio_inserts") if isinstance(existing.get("audio_inserts"), list) else []
    audio_tracks = existing.get("audio_tracks") if isinstance(existing.get("audio_tracks"), list) else []
    # Annotate segments that play inside a live-audio insert window
    for seg in segments:
        mid = (float(seg["t_start"]) + float(seg["t_end"])) / 2.0
        hit = next((ins for ins in audio_inserts if float(ins.get("start", 0)) <= mid < float(ins.get("end", 0))), None)
        seg["live_audio_label"] = str(hit.get("label") or "现场版") if hit else ""
    avg_shot = round(audio_dur / max(1, len(segments)), 2)
    plan = {
        "club": club_dir.name,
        "audio_file": "anthem_audio.m4a" if audio_path.is_file() else None,
        "audio_duration": round(audio_dur, 2),
        "bpm": bpm,
        "bar_sec": bar_sec,
        "avg_shot_sec": avg_shot,
        "pacing_mode": "bayern_microcut",
        "active_clip_pool": len(active),
        "audio_inserts": audio_inserts,
        "audio_tracks": audio_tracks,
        "rms": rms,
        "sections": sections,
        "segments": segments,
    }
    tmp = existing_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(existing_path)
    return plan


def build_all_from_registry(repo_root: Path, series_id: str = "european_football_anthems") -> list[dict[str, Any]]:
    reg_all = json.loads((repo_root / "posts/series/registry.json").read_text(encoding="utf-8"))
    cfg = next(s for s in reg_all["series"] if s["id"] == series_id)
    ext_root = Path(json.loads((repo_root / "external_storage.json").read_text(encoding="utf-8"))["root"])
    dl_base = ext_root / "concert-downloads"
    clips_root = dl_base / cfg["clips_folder"]
    cmap = cfg.get("track_clips_map") or {}
    src_data = json.loads((repo_root / cfg["sources_file"]).read_text(encoding="utf-8"))

    def find_vid(vid: str) -> Path | None:
        for name in cfg.get("download_folders") or []:
            d = dl_base / name
            if not d.is_dir():
                continue
            for f in d.iterdir():
                if f.is_file() and f"[{vid}]" in f.name and f.suffix in {".mkv", ".mp4", ".webm", ".m4a"}:
                    return f
        return None

    results = []
    for t in src_data.get("tracks") or []:
        if t.get("skip_remix"):
            continue
        slug = t.get("clips_slug") or cmap.get(t["id"])
        if not slug:
            continue
        cdir = clips_root / slug
        if not cdir.is_dir():
            continue
        cand: Path | None = None
        au = _extract_yt_id(t.get("audio_url"))
        if au:
            cand = find_vid(au)
        if not cand:
            for vu in t.get("video_urls") or []:
                vid = _extract_yt_id(vu)
                if vid:
                    cand = find_vid(vid)
                    if cand:
                        break
        if not cand and t.get("muxed_file") and Path(t["muxed_file"]).is_file():
            cand = Path(t["muxed_file"])
        if not cand and t.get("existing_local_source") and Path(t["existing_local_source"]).is_file():
            cand = Path(t["existing_local_source"])

        trim = float(t.get("suggested_trim_start") or 0.0)
        audio_dur = None
        if cand:
            audio_dur = extract_preview_audio(cand, cdir / "anthem_audio.m4a", trim_start=trim)
        plan = build_club_edit_plan(cdir, audio_dur=audio_dur)
        results.append({
            "club": slug,
            "audio_dur": plan["audio_duration"],
            "sections": len(plan["sections"]),
            "segments": len(plan["segments"]),
            "pool": plan["active_clip_pool"],
        })
    return results


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    for r in build_all_from_registry(root):
        print(f"{r['club']:15s} | audio={r['audio_dur']:5.1f}s | sections={r['sections']} | segments={r['segments']:2d} | pool={r['pool']}")
