"""Restore reviewed onsite speech from the original caption timeline."""

import shutil
import tempfile
from pathlib import Path

import pysubs2

from workflow.live.paths import read_json, write_json
from workflow.runtime import locked, sha
from workflow.song.song_translation_workflow import _norm, build_outputs


def load_plan(concert):
    plan = read_json(concert.dir / "workflow/speech-review-plan.json", {})
    if plan:
        if "captions_sha256" in plan:
            if sha(concert.captions) != plan["captions_sha256"]:
                raise ValueError("原片字幕与讲话复核记录不一致")
        else:
            from workflow.content_check import source_identity
            if source_identity(concert.load("info")["source_file"]) != plan.get("source_identity"):
                raise ValueError("原片与原音复核记录不一致")
    return plan.get("songs", {})


def revise(concert, item, review):
    directory = concert.song_dir(item)
    subs = directory / "subs"
    clip = (directory / "vertical/original-selected.mp4").resolve(strict=True)
    marker = read_json(clip.parent / "source.json")
    source = Path(concert.load("info")["source_file"]).resolve(strict=True)
    if Path(marker["source"]).resolve() != source or marker["slice"] != review["slice"]:
        raise ValueError("原片或预览切点已变化，需重新定位已复核的讲话")
    origin, limit = [round(t * 1000) for t in review["slice"]]
    evidence = review.get("audio_evidence")
    evidence_files = [evidence] if isinstance(evidence, str) else evidence or []
    if any(not (directory / path).is_file() for path in evidence_files):
        raise ValueError("缺少原音复核记录")
    lead = read_json(subs / "profile.json", {}).get("subtitle_lead_ms")
    if lead is None and evidence_files:
        lead = review["subtitle_lead_ms"]
    if lead is None:
        # Edge revisions from before the lead was written to the profile use
        # the fixed 800 ms lead in caption_revision.
        subtitle_source = read_json(directory / "subtitle_source.json", {})
        if subtitle_source.get("slice") != review["slice"] or subtitle_source.get("source") != marker["source"]:
            raise ValueError("现有字幕的提前量未知")
        lead = 800
    if not all(q.get("zh") for span in review["spans"] for q in span):
        raise ValueError("复核讲话缺少译文")
    groups = [[(max(0, q["start"] - origin - lead), min(limit - origin, q["end"] - origin - lead), q)
               for q in span] for span in review["spans"]]
    groups = [[cue for cue in group if cue[1] > cue[0]] for group in groups]
    windows = [(g[0][0], limit - origin if g[-1][2]["end"] == limit else g[-1][1])
               for g in groups if g]
    # A cue whose opening sliver falls before a cut belongs to the next clip.
    # Still mask the lyric or fragmented ASR currently occupying that sliver.
    cues = [(a, b, q) for group in groups for a, b, q in group
            if q["end"] != limit or q["end"] - q["start"] >= 450]
    replacements = review.get("replace_display_ms")
    trims = review.get("keep_until_ms", {})

    def revised(a, b):
        if replacements is not None:
            return any(abs(a - start) <= 10 for start in replacements) or any(
                abs(a - start) <= 10 and abs(b - end) <= 10 for start, end, _ in cues)
        return any(max(a, lo) < min(b, hi) and min(b, hi) - max(a, lo) >= (b - a) / 2
                   for lo, hi in windows)

    def trimmed_end(a, b):
        return min([b, *(end for start, end in trims.items() if abs(a - int(start)) <= 10)])

    result = read_json(subs / "translation/result.json")
    lines = read_json(subs / "lines.json")
    original = [u for u in result["units"] if revised(u["start"], u["end"])]
    fixed = {_norm(k): v for k, v in read_json(directory / "zh_fixed.json", {}).items()}
    locked_speech = {}
    for unit in original:
        key = _norm(unit["orig"])
        if unit.get("locked") or key in fixed:
            if unit["type"] != "讲话" or not any(_norm(q["text"]) == key for _, _, q in cues):
                raise ValueError("复核范围和不同内容的人工定稿重叠")
            locked_speech[key] = unit
    expected = {(a, b, q["text"], locked_speech.get(_norm(q["text"]), {}).get("v2_final") or q["zh"],
                 q.get("type", "讲话"))
                for a, b, q in cues}
    existing = {(u["start"], u["end"], u["orig"], u.get("v2_final"), u["type"]) for u in original
                if not u.get("dropped")}
    needs_trim = any(trimmed_end(u["start"], u["end"]) != u["end"] for u in result["units"])
    speech_count = sum(q.get("type", "讲话") == "讲话" for _, _, q in cues)
    if existing == expected and len(original) == len(expected) and not needs_trim:
        return {"status": "current", "speech_cues": speech_count, "lyric_cues": len(cues) - speech_count}

    units = [dict(u, end=trimmed_end(u["start"], u["end"]))
             for u in result["units"] if not revised(u["start"], u["end"])]
    remaining = [dict(r, end_ms=trimmed_end(r["start_ms"], r["end_ms"]))
                 for r in lines if not revised(r["start_ms"], r["end_ms"])]
    for a, b, cue in cues:
        text, zh = cue["text"], cue["zh"]
        unit = dict(v1=zh, v2=zh, v2_final=zh, v3=zh, v3_final=zh)
        unit.update(locked_speech.get(_norm(text), {}))
        kind = cue.get("type", "讲话")
        speech = kind == "讲话"
        verdict = "ok" if speech else "live"
        unit.update(start=a, end=b, orig=text, heard=text, type=kind, verdict=verdict, dropped=None)
        units.append(unit)
        audio_verified = bool(evidence_files)
        remaining.append(dict(start_ms=a, end_ms=b, text=text, genius="", qwen=text if audio_verified else "", lang="en",
                              speech=speech, verdict=verdict, removed=False, style="speech" if speech else "sing",
                              strategy=("原音与 ASR 确认：" if audio_verified else "原片字幕确认：") + kind))
    units.sort(key=lambda u: u["start"])
    index = {str(u["i"]): i for i, u in enumerate(units) if "i" in u}
    for key in ("notes", "final_notes"):
        if key in result:
            result[key] = {str(index[k]): v for k, v in result[key].items() if k in index}
    for i, unit in enumerate(units):
        unit["i"] = i
    result["units"] = units

    reports = directory / "reports"
    reports.mkdir(exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix="before-speech-revision-", dir=reports))
    shutil.copytree(subs, backup / "subs")
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        stage = Path(temporary)
        (stage / "translation").mkdir()
        write_json(stage / "lines.json", sorted(remaining, key=lambda r: r["start_ms"]))
        write_json(stage / "translation/result.json", result)
        for filename, speech in (("lyrics.srt", False), ("speech.srt", True)):
            path = subs / filename
            # Historical previews can have a complete calibrated translation
            # but no SRT. Keep the unaffected cues when exporting a revision.
            if not path.exists():
                rendered = pysubs2.SSAFile()
                rendered.events = [pysubs2.SSAEvent(start=u["start"], end=u["end"], text=u["orig"])
                                   for u in units if not u.get("dropped") and (u["type"] == "讲话") == speech]
                rendered.save(str(stage / filename))
                continue
            old = list(pysubs2.load(str(path), format_="srt"))
            rendered = pysubs2.SSAFile()
            rendered.events = [event for event in old if not revised(event.start, event.end)]
            for event in rendered:
                event.end = trimmed_end(event.start, event.end)
            rendered.events.extend(pysubs2.SSAEvent(start=a, end=b, text=q["text"]) for a, b, q in cues
                                   if (q.get("type", "讲话") == "讲话") == speech)
            rendered.events.sort(key=lambda event: event.start)
            rendered.save(str(stage / filename))

        build_outputs(directory, stage, interjections_only=True)
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                path.replace(subs / path.relative_to(stage))
    from workflow.timeline_anchor import export_song_anchor
    export_song_anchor(concert, item)
    return {"status": "updated", "speech_cues": speech_count, "lyric_cues": len(cues) - speech_count,
            "former_lyric_units": sum(u["type"] != "讲话" and not u.get("dropped") for u in original)}


def rebase_review(review, new_slice):
    """已复核的讲话按新切点平移。讲话的 start / end 是原片绝对时间，不用动；
    replace_display_ms / keep_until_ms 是相对切点起点的显示时间，随起点平移；落在新范围之外的丢掉。
    返回 (新记录, 丢掉的讲话句)。"""
    begin, end = new_slice
    shift = round((review["slice"][0] - begin) * 1000)
    length = round((end - begin) * 1000)
    out = dict(review, slice=[begin, end])
    if "replace_display_ms" in review:
        out["replace_display_ms"] = [t + shift for t in review["replace_display_ms"] if 0 <= t + shift < length]
    if "keep_until_ms" in review:
        out["keep_until_ms"] = {str(int(k) + shift): v + shift for k, v in review["keep_until_ms"].items()
                                if 0 <= int(k) + shift < length}
    inside = lambda q: q["end"] > begin * 1000 and q["start"] < end * 1000
    out["spans"] = [span for span in review["spans"] if any(inside(q) for q in span)]
    dropped = [q["text"] for span in review["spans"] if span not in out["spans"] for q in span]
    return out, dropped


def rebase_plan(concert, songs=None):
    """整场重新切分后：把讲话复核记录的切点换成各首现在的 slice。原记录备份一份。"""
    path = concert.dir / "workflow/speech-review-plan.json"
    plan = read_json(path, {})
    backup = path.with_name("speech-review-plan.before_resegment.json")
    if plan and not backup.exists():
        write_json(backup, plan)
    result = {}
    for name, review in plan.get("songs", {}).items():
        if songs and name not in songs:
            continue
        new = read_json(concert.song_dir({"name": name}) / "song.json", {}).get("slice")
        if not new or new == review["slice"]:
            continue
        plan["songs"][name], dropped = rebase_review(review, new)
        result[name] = {"slice": new, "dropped_speech": dropped}
    if result:
        write_json(path, plan)
    return result


def apply_reviewed(concert, item):
    review = load_plan(concert).get(item["name"])
    if review:
        return revise(concert, item, review)


def apply_concert(concert, *, songs=None):
    plan = load_plan(concert)
    if songs:
        missing = set(songs) - plan.keys()
        if missing:
            raise ValueError(f'缺少以下曲目的已复核字幕：{", ".join(sorted(missing))}')
        plan = {name: plan[name] for name in songs}
    result = {}
    for name, review in plan.items():
        item = concert.item(name)
        try:
            with locked(concert.song_dir(item) / ".workflow-job.lock"):
                result[name] = revise(concert, item, review)
        except (BlockingIOError, ValueError) as error:
            result[name] = {"status": "needs_review", "reason": str(error) or "歌曲正在运行"}
    return result
