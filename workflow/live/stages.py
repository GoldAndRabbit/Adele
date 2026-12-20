"""Seven standard modules. These functions never start their own song queue."""
from argparse import Namespace
from pathlib import Path
import subprocess
import sys

from .paths import ROOT, VENV_PY, read_json, write_json
from workflow.sources import ensure_selection

STAGES = ("source", "split", "subtitles", "posting", "preview", "covers", "delivery")


def source(concert, options):
    from .ingest import stage_ingest
    info = read_json(concert.info)
    if info.get("source_url") and not Path(info.get("source_file") or "").is_file():
        from workflow.download import stage_download
        folder = concert.dir / "download"
        folder.mkdir(exist_ok=True)
        args = Namespace(url=info["source_url"], proxy=options.get("proxy"),
                         cookies_from_browser=options.get("browser"), cookies=options.get("cookies"),
                         no_source_subs=False)
        stage_download(args, folder)
        info["source_file"] = str((folder / "source.mp4").resolve())
        write_json(concert.info, info)
    stage_ingest(concert, Namespace(force=options.get("force", False)))


def split(concert, options):
    from . import setlist, lyrics, segment
    args = Namespace(force=options.get("force", False), songs=options.get("songs"))
    info = read_json(concert.info)
    if info.get("input_kind") == "single":
        from .paths import slugify
        title = info.get("song_title")
        if not title:
            raise ValueError("单曲必须登记原文歌名 --song-title")
        if not concert.setlist.is_file():
            item = {"idx": 1, "name": "01_" + slugify(title), "title": title,
                    "artist": info["artist"], "kind": "song", "current_batch": True, "parts": [title], "notes": ""}
            write_json(concert.setlist, {"source": "single", "items": [item]})
        lyrics.stage_lyrics(concert, args)
        if not concert.segments.is_file():
            span = info.get("source_slice") or [0, info["duration"]]
            write_json(concert.segments, {"items": [dict(item, start=span[0], end=span[1],
                          confidence=1.0) for item in concert.song_items()], "gaps": []})
    else:
        if options.get("cut_plan"):
            from .cut_plan import apply_plan
            apply_plan(concert, options["cut_plan"])
            return
        setlist.stage_setlist(concert, args)
        lyrics.stage_lyrics(concert, args)
        # Existing confirmed segmentation is reusable; don't reload a full-show
        # separator just because a later preparation module is being resumed.
        if not concert.segments.is_file() or args.force:
            segment.stage_segment(concert, args)
    for item in concert.song_items():
        directory = concert.song_dir(item)
        segment_row = next((row for row in read_json(concert.segments)["items"]
                            if row["name"] == item["name"]), None)
        if segment_row and segment_row.get("start") is not None:
            song = read_json(directory / "song.json", {})
            song.setdefault("slice", [segment_row["start"], segment_row["end"]])
            write_json(directory / "song.json", song)
            ensure_selection(concert, item)


def subtitles(concert, item, options, host):
    """Reuse a matching subtitle result, otherwise process this one song only."""
    from workflow.preparation import prepare_audio, remote_subtitles
    from workflow.song.run import run_song
    from workflow.paths import render_subtitle
    directory = concert.song_dir(item)
    if options.get("reuse_existing_subtitles") and render_subtitle(directory).is_file() and render_subtitle(directory).stat().st_size:
        return {"status": "reused"}
    policy = ensure_selection(concert, item)
    identity = {"source": policy["source"], "slice": policy["slice"]}
    unchanged = read_json(directory / "audio_source.json") == identity
    if not options.get("force") and unchanged and render_subtitle(directory).is_file():
        return
    if not (directory / "lyrics.txt").is_file():
        from .lyrics import ReferenceProviderUnavailable, stage_lyrics
        errors = stage_lyrics(concert, Namespace(songs=[item["name"]], force=False))
        if not (directory / "lyrics.txt").is_file():
            detail = "; ".join(row["error"] for row in (errors or []))
            failure = ReferenceProviderUnavailable if any(row.get("provider_unavailable") for row in (errors or [])) else ValueError
            raise failure("未获取到参考歌词：" + (detail or "歌词文件未生成"))
    from workflow import compliance
    if compliance.audit_before_subtitles_enabled():
        compliance.check_pre(concert, item)
        eff = compliance.effective_compliance(directory)
        if eff["effective_level"] == "block":
            print(f"合规前置拦截 {concert.slug}/{item['name']}：{eff.get('summary')}", flush=True)
            preview_mp4 = directory / "preview.mp4"
            if not preview_mp4.is_file():
                info = read_json(directory / "song.json", {})
                src = info.get("source_file") or read_json(concert.info, {}).get("source_file")
                sl = info.get("slice")
                if src and Path(src).is_file() and sl and len(sl) == 2 and float(sl[1]) > float(sl[0]):
                    try:
                        subprocess.run(
                            ["ffmpeg", "-y", "-nostdin", "-v", "error",
                             "-ss", f"{float(sl[0]):.3f}", "-i", str(src),
                             "-t", f"{float(sl[1]) - float(sl[0]):.3f}",
                             "-c", "copy", "-movflags", "+faststart", str(preview_mp4)],
                            check=True, capture_output=True, timeout=60,
                        )
                    except Exception:
                        pass
            return {"status": "waiting_for_review", "compliance": eff}
    if host != "local":
        remote_subtitles(concert, item, host=host, key=options.get("key"), force=options.get("force", False))
    else:
        prepare_audio(concert, item, host=host, key=options.get("key"),
                      force=options.get("force", False))
        run_song(concert.slug, item["name"])
    from .speech_revision import apply_reviewed
    apply_reviewed(concert, item)
    from workflow.timeline_anchor import export_song_anchor
    export_song_anchor(concert, item)


def posting(concert, item, options, host):
    from .package import draft_meta, validate_presentation
    from workflow.delivery_bundle import write_bundle
    from workflow.song.title_translation import resolved
    directory = concert.song_dir(item)
    if not resolved(directory):
        # The translation module owns its cache and manual title overrides.
        subprocess.run([str(VENV_PY), '-m', 'workflow.song.title_translation', str(directory)], cwd=ROOT, check=True)
    policy = ensure_selection(concert, item)
    draft_meta(concert, item, dict(start=policy["slice"][0], end=policy["slice"][1]),
               Namespace(force=options.get("force", False)))
    validate_presentation(concert, item)
    bundle = write_bundle(concert, item)
    from workflow.templates import posting_issues
    issues = posting_issues(bundle["bilibili"])
    if issues:
        # Preserve manual wording and continue preparing previews/covers; mark
        # the final copy for review instead of reporting the draft as ready.
        return {"status": "needs_review", "issues": issues}


def preview(concert, item, options, host):
    if options.get("revise_preview_edges"):
        from .caption_revision import revise
        changes = read_json(concert.dir / "workflow/preview_edge_copy.json")
        if item["name"] in changes:
            revise(concert, item, changes[item["name"]])
        return
    from workflow.preview import enable_browser
    if options.get("reuse_existing_subtitles"):
        from workflow.paths import render_subtitle
        directory = concert.song_dir(item)
        captions = render_subtitle(directory)
        if captions.is_file() and captions.stat().st_size and any(
                path.is_file() and path.stat().st_size for path in
                (directory / "vertical/original-selected.mp4", directory / "preview.mp4")):
            return {"status": "reused"}
    ensure_selection(concert, item)
    enable_browser(concert, item)


def covers(concert, item, options, host):
    if options.get('relayout_covers'):
        from workflow.cover_relayout import run_one
        return run_one(concert, item, options)
    from workflow import covers as cover_stage
    from workflow.ai_cover import confirmed_cover_copy, reviewed_revision
    from workflow.fibo_reference import reselect
    directory = concert.song_dir(item)
    credit = confirmed_cover_copy(concert, item)
    active = reviewed_revision(directory / "covers/ai")
    policy = ensure_selection(concert, item)
    plan = read_json(concert.dir / "fibo-cover-plan.json", {}).get(item["name"], {})
    at = plan.get("source_time")
    from workflow.reviewed_cover import cover_source_policy
    start, end = cover_source_policy(concert, item)["slice"]
    outside = at is not None and not start <= at < end
    if active and not outside and not options.get("replace_covers"):
        if active[0].get("cover_copy") != credit:
            from workflow.cover_relayout import update_active_credit
            return update_active_credit(concert, item, credit, options)
        if options.get("resume"):
            posting = read_json(directory / "post/bili_upload.json", {})
            paths = {row["ratio"]: (directory / "covers/ai" / row["file"]).resolve()
                     for row in active[1]}
            if all(posting.get(field) and Path(posting[field]).is_file()
                   and Path(posting[field]).samefile(paths[ratio])
                   for field, ratio in (("封面16:9", "16x9"), ("封面4:3", "4x3"))):
                return {"status": "reused"}
        from workflow.delivery_bundle import sync_cover_release
        sync_cover_release(concert, item)
        return
    model = options.get("model")
    if not model:
        raise ValueError("生成新封面需要 --model；已有发布封面直接复用")
    ensure_selection(concert, item)
    preview(concert, item, options, host)
    if outside or not plan:
        reselect(concert, item)
    folder = directory / "workflow/covers"
    if options.get("replace_covers") and active:
        # Scope retries to the release being replaced, so an earlier approval
        # cannot satisfy a new request to pick a different frame.
        folder = folder / "replacements" / active[0]["review_hash"]
    folder.mkdir(parents=True, exist_ok=True)
    queue = folder / "queue.json"
    write_json(queue, [{"slug": concert.slug, "name": item["name"]}])
    cover_stage.run(queue, Path(model), remote_config=options.get("cover_remote_config"),
                    url=options.get("url", "http://127.0.0.1:8160"),
                    auto_review=options.get("auto_review", False),
                    reselect_rejected=True,
                    replace_existing=outside or options.get("replace_covers", False), executor_host=host)
    status = read_json(folder / "dual-cover-status.json", {})[concert.slug + "/" + item["name"]]
    if status["status"] == "needs_repair":
        raise RuntimeError(status.get("error") or "封面生成失败")
    if status["status"] not in {"released", "released_verified"}:
        return {"status": "waiting_for_review", "cover": status}


def delivery(concert, item, options, host):
    from workflow.delivery_config import products_ready
    from workflow.delivery_bundle import write_bundle
    from workflow import delivery as producer
    from datetime import datetime
    from uuid import uuid4
    if not options.get("confirmed"):
        from . import review
        entry = review.load(concert).get("songs", {}).get(item["name"], {})
        if review.effective(concert, item, entry) != "approved":
            return {"status": "waiting_for_review"}
    # An explicit rebuild must reach the producer's full input fingerprint.
    # Existence alone cannot tell whether subtitles changed. The producer still
    # reuses an identical fingerprint, including after a coordinator restart.
    if not options.get('force') and products_ready(concert.song_dir(item), options.get("platforms")):
        write_bundle(concert, item)
        return {"status": "reused"}
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6]
    remote = (producer.Remote(host, Path(options.get("key") or "~/.ssh/adele_render_worker"), run_id)
              if host != "local" else None)
    producer.run(concert, remote, run_id, [item["name"]], platforms=options.get("platforms"))


def perform(stage, concert, item, options, host="local"):
    # Legacy alignment helpers use imports relative to workflow/. Keep the path
    # setup at the standard worker boundary instead of in dated batch scripts.
    sys.path.insert(0, str(ROOT / "workflow"))
    if item is not None and options.get('start') is not None:
        from workflow.song.reslice import trim_song
        trim_song(concert, item, options['start'], options['end'])
    if stage not in STAGES:
        raise ValueError(f"未知工作流模块 {stage}")
    function = globals()[stage]
    if stage in STAGES[:2]:
        return function(concert, options)
    return function(concert, item, options, host)
