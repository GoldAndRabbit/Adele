"""Find omitted speech and suspect lyric matches using existing caption evidence."""

import re
from bisect import bisect_left
from pathlib import Path

import pysubs2
from rapidfuzz import fuzz

from .caption_boundaries import words
from .paths import read_json, write_json


def spoken_text(cue):
    text = re.sub(r"\[[^\]]+\]|\([^)]*(?:PLAYING|CHEERING|APPLAUSE)[^)]*\)", "", cue.plaintext, flags=re.I)
    return " ".join(text.split()).lstrip("- ").strip()


def sound_effect(cue):
    return re.search(r"\[(?:mouthing|audience|crowd)\]", cue.plaintext, re.I)


def similar(a, b):
    return fuzz.partial_ratio(a, b) if min(len(a), len(b)) >= 9 else 100 if a == b else 0


def overlap(a, b, start, end):
    return max(0, min(b, end) - max(a, start))


def lyric_references(directory):
    path = directory / "lyrics.txt"
    if not path.is_file():
        return []
    lines = [words(line) for line in path.read_text().splitlines() if not line.lstrip().startswith("[")]
    lines = [line for line in lines if line]
    return lines + [" ".join(lines[j:j + 3]) for j in range(len(lines) - 2)]


def audit(concert, *, marked_singing=False):
    native = list(pysubs2.load(str(concert.captions)))
    starts = [cue.start for cue in native]
    policies = read_json(concert.dir / "vertical_source.json")["songs"]
    findings = {}
    for item in concert.song_items():
        name = item["name"]
        directory = concert.song_dir(item)
        clip = (directory / "vertical/original-selected.mp4").resolve(strict=True)
        marker = read_json(clip.parent / "source.json")
        if marker["slice"] != policies[name]["slice"] or Path(marker["source"]).resolve() != Path(concert.load("info")["source_file"]).resolve():
            raise ValueError(f"{name} 的原片和预览切点不一致")
        origin, end = [round(x * 1000) for x in marker["slice"]]
        lead = read_json(directory / "subs/profile.json", {}).get("subtitle_lead_ms", 800)
        lines = read_json(directory / "subs/lines.json")
        units = [u for u in read_json(directory / "subs/translation/result.json")["units"] if not u.get("dropped")]
        references = [] if marked_singing else lyric_references(directory)
        first = max(0, bisect_left(starts, origin) - 1)
        for index in range(first, bisect_left(starts, end)):
            cue = native[index]
            if overlap(origin, end, cue.start, cue.end) < min(450, cue.end - cue.start) or "♪" in cue.text or sound_effect(cue):
                continue
            text = spoken_text(cue)
            candidate = words(text)
            if not candidate:
                continue
            a = max(0, cue.start - origin - lead)
            b = min(end - origin, cue.end - origin - lead)
            if b <= a:
                continue
            threshold = min(450, (b - a) * .45)
            current = [u for u in units if overlap(a, b, u["start"], u["end"]) >= threshold]
            spoken = [u for u in current if u["type"] == "讲话"]
            covered = sum(overlap(a, b, u["start"], u["end"]) for u in spoken)
            transcript = " ".join(words(u["orig"]) for u in spoken)
            if covered >= .7 * (b - a) and similar(transcript, candidate) >= 80:
                continue
            heard = [r["qwen"] for r in lines if r.get("qwen") and overlap(a, b, r["start_ms"], r["end_ms"]) >= threshold]
            sung = [u for u in current if u["type"] != "讲话"]
            if not marked_singing:
                matches_reference = any(len(ref) >= len(candidate) * .7 and fuzz.partial_ratio(candidate, ref) >= 86
                                        for ref in references)
                if matches_reference or any(similar(words(u["orig"]), candidate) >= 85 for u in sung):
                    continue
                if not heard and not sung:
                    continue
            findings.setdefault(name, []).append(dict(id=index + 1, start=cue.start, end=cue.end, text=text,
                preview_ms=a, asr=heard, displayed=[u["orig"] for u in current],
                kind="possible_lyric_collision" if sung else "possible_missing_speech"))
    return findings


def write_report(concert, *, marked_singing=False):
    result = audit(concert, marked_singing=marked_singing)
    path = concert.dir / "workflow/speech-audit-candidates.json"
    write_json(path, result)
    return {"songs_with_candidates": len(result), "candidate_cues": sum(map(len, result.values())), "report": str(path)}
