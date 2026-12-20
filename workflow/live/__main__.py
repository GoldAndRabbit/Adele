"""One workflow: source, split, subtitles, posting, preview, covers, delivery.

See docs/workflow.md for project setup, local/dual-Mac runs and pause/resume.
"""
import argparse
import json
import os
from pathlib import Path
from .paths import ROOT, Concert, read_json, write_json
from .pipeline import run_batch, run_project, selected_stages, wait_for_batch, worker
from .stages import STAGES


def create(args):
    if not args.slug or not all(c.isalnum() or c in "_-" for c in args.slug):
        raise ValueError("项目名只能包含字母、数字、下划线和连字符")
    concert = Concert(args.slug)
    concert.dir.mkdir(parents=True, exist_ok=True)
    info = read_json(concert.info, {})
    if args.source:
        from .ingest import resolve_source
        info["source_file"] = str(resolve_source(args.source).resolve())
    fields = {"slug": args.slug, "input_kind": args.kind, "source_url": args.url,
              "artist": args.artist, "artist_zh": args.artist_zh,
              "date": args.date, "city": args.city, "venue": args.venue,
              "tour": args.tour, "title": args.title, "title_zh": args.title,
              "title_en": args.title_en, "song_title": args.song_title,
              "setlist_url": args.setlist_url, "broadcast": args.broadcast}
    info.update({key: value for key, value in fields.items() if value is not None})
    if args.start is not None or args.end is not None:
        if args.end is None or args.end <= (args.start or 0):
            raise ValueError("截取范围需要有效的 --start / --end 秒数")
        info["source_slice"] = [args.start or 0, args.end]
    if args.title_box:
        info["title_box"] = [int(value) for value in args.title_box.split(",")]
    write_json(concert.info, info)
    print(concert.info)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="workflow.live", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("audit-caption-boundaries", help="用原片字幕复核现有精校预览的跨歌边界")
    audit.add_argument("slug")
    audit.add_argument("--cut-plan", required=True)
    speech_audit = commands.add_parser("audit-speech", help="用现有字幕与 ASR 筛查讲话错配和遗漏")
    speech_audit.add_argument("slug")
    speech_audit.add_argument("--marked-singing", action="store_true", help="仅在原片用音符标记唱段时启用")
    subtitle_style = commands.add_parser("refresh-subtitle-style", help="用现有字幕重导出显示样式")
    subtitle_style.add_argument("slug")
    posting_sync = commands.add_parser("refresh-posting", help="登记署名或标题模板变了之后，统一整场的歌手中文名并刷新投稿标题；制作中的歌跳过")
    posting_sync.add_argument("slug")
    posting_sync.add_argument("--songs", nargs="+", help="仅处理指定的工作流曲目目录名")
    speech = commands.add_parser("revise-speech", help="按已复核的现场原话或唱句更新字幕")
    speech.add_argument("slug")
    speech.add_argument("--songs", nargs="+", help="仅更新指定的工作流曲目目录名")
    speech.add_argument("--rebase", action="store_true", help="整场重新切分后，先把复核记录的切点换成各首现在的 slice")
    new = commands.add_parser("new", help="登记演唱会或单曲输入")
    new.add_argument("slug")
    source = new.add_mutually_exclusive_group(required=True)
    source.add_argument("--source", help="本地原片或视频目录")
    source.add_argument("--url", help="视频链接")
    new.add_argument("--kind", choices=["concert", "single"], default="concert")
    for name in ("artist", "artist-zh", "date", "city", "venue", "tour", "title", "title-en", "song-title", "setlist-url", "broadcast", "title-box"):
        new.add_argument("--" + name)
    new.add_argument("--start", type=float)
    new.add_argument("--end", type=float)
    run = commands.add_parser("run", help="运行标准模块；默认到封面，不自动做成品或投稿")
    run.add_argument("slug", nargs="?")
    run.add_argument("--batch", type=Path)
    run.add_argument("--wait-for-dispatch", action="store_true", help="独立批次等待调度槽位，前批个别曲目失败仍可接续")
    run.add_argument("--after-batch", type=Path, help="等待指定批次全部成功完成后再启动，不占用机器槽位")
    run.add_argument("--from", dest="first", choices=STAGES, default="source")
    run.add_argument("--to", choices=STAGES, default="covers")
    run.add_argument("--cut-plan", help="split 使用指定的原片切点表")
    run.add_argument("--songs", help="目录名或序号，逗号分隔")
    run.add_argument('--start', type=float, help='在已精校范围内裁剪：原片起点秒数')
    run.add_argument('--end', type=float, help='在已精校范围内裁剪：原片终点秒数')
    run.add_argument("--platforms", nargs="+", choices=["bilibili", "douyin"])
    machines = run.add_mutually_exclusive_group()
    machines.add_argument("--remote", help="SSH 用户@地址；默认读取第二台 Mac 配置")
    machines.add_argument("--local", action="store_true")
    for name in ("key", "model", "cover-remote-config", "browser", "proxy", "url"):
        run.add_argument("--" + name)
    for name in ("auto-review", "replace-covers", "relayout-covers", "confirmed", "force"):
        run.add_argument("--" + name, action="store_true", default=None)
    run.add_argument('--cover-relayout-plan', help='复用AI母图重排的锁定文案与取景计划')
    run.add_argument("--resume", action="store_true", help="清除暂停，接续未完成任务")
    run.add_argument("--dry-run", action="store_true", help="只显示模块与任务，不处理素材")
    relayout = commands.add_parser('plan-cover-relayout', help='盘点现有母图，建立仅重排封面的声明式批次')
    relayout.add_argument('--batch', type=Path, required=True)
    relayout.add_argument('--copy-inventory', type=Path, required=True)
    relayout.add_argument('--only-inventory', action='store_true', help='只盘点提交的曲目名单')
    selection = commands.add_parser("selection", help="已下载选品单曲按YouTube ID去重，获取精校字幕并准备预览")
    selection.add_argument("--batch", type=Path, default=ROOT / "posts/selection_subtitles")
    selection.add_argument("--remote")
    selection.add_argument("--local", action="store_true")
    selection.add_argument("--key")
    selection.add_argument("--resume", action="store_true")
    selection.add_argument("--dry-run", action="store_true")
    pause = commands.add_parser("pause", help="当前歌曲收尾，停止后续派工")
    pause.add_argument("batch", type=Path)
    status = commands.add_parser("status", help="读取项目或批次状态")
    status.add_argument("path")
    audit = commands.add_parser('audit-subtitles', help='检查全库语气词输出；仅按规则重导出字幕，不运行模型或编码')
    audit.add_argument('--apply', action='store_true', help='备份后修正可以确定的规则遗漏')
    audit.add_argument('--report-dir', type=Path)
    serve = commands.add_parser("serve", help="本地审稿页")
    serve.add_argument("--port", type=int, default=8160)
    full_c = commands.add_parser("full-concert", help="生成或增量刷新完整全篇演唱会预览版（与单曲共享离线时间锚点 + 曲外讲话全量识别）")
    full_c.add_argument("slug", nargs="?")
    full_c.add_argument("--queue", type=Path, help="顺序执行多场完整全场预览/交付队列 JSON（如 work/full_concert_queue.json）")
    full_c.add_argument("--preview", action="store_true", help="完整生成曲外讲话 + 全场双语 ASS + 外盘 1080p 浏览器预览代理（默认行为）")
    full_c.add_argument("--rebuild-subs", action="store_true", help="仅按最新单曲锚点与曲外讲话秒级重拼全场字幕与章节")
    full_c.add_argument("--gap-speech", action="store_true", help="仅识别/翻译歌曲之外的讲话与独白并重拼全场字幕")
    full_c.add_argument("--gaps", help="配合 --gap-speech 仅重跑指定空档编号，逗号分隔（如 0,4,7 或 gap_04）")
    full_c.add_argument("--deliver", action="store_true", help="将完整全场打包为 B站 4K60 + FLAC + Cover v3 成品并写入 post/bili_upload.json")
    full_c.add_argument("--pin-comment", action="store_true", help="将完整全场的可点击跳转歌单时间轴发送至评论区第一条并置顶")
    full_c.add_argument("--force", action="store_true", help="强制重跑未锁定的空档讲话识别与翻译或重压全场成品")
    internal = commands.add_parser("worker", help="内部单曲执行器，由统一调度器调用")
    internal.add_argument("task", type=Path)
    internal.add_argument("--host", required=True)
    args = parser.parse_args(argv)
    if args.command == "new":
        create(args)
    elif args.command == "worker":
        worker(args.task, args.host)
    elif args.command == "selection":
        from workflow.selection_subtitles import prepare_batch, refresh_downloads
        from workflow.runtime import awake
        batch, counts = prepare_batch(batch=args.batch, persist=not args.dry_run)
        print(json.dumps(counts, ensure_ascii=False), flush=True)
        if not args.dry_run:
            from workflow.delivery_config import resolve_remote
            defaults = read_json(ROOT / "delivery_defaults.json", {}).get("worker", {})
            key = args.key or defaults.get("key")
            remote = resolve_remote(args.remote, local=args.local, defaults=defaults, key=key, probe=True)
            options = {"remote": remote,
                       "remote_wait_seconds": defaults.get("remote_wait_seconds", 300),
                       "key": key, "reuse_existing_subtitles": True,
                       "retry_failed": 1, "retry_failed_first": True}
            with awake():
                result = run_batch(batch, ["subtitles", "preview"], options, resume=args.resume,
                                   refresh=lambda: refresh_downloads(batch))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if result["status"] == "incomplete":
                raise SystemExit(1)
    elif args.command == "pause":
        if not args.batch.is_dir():
            parser.error("批次目录不存在")
        write_json(args.batch / "PAUSED", {"mode": "drain_current_only"})
        print("当前歌曲收尾后暂停")
    elif args.command == "serve":
        os.execv(str(ROOT / ".venv/bin/uvicorn"), ["uvicorn", "server.app:app", "--port", str(args.port), "--app-dir", str(ROOT)])
    elif args.command == 'audit-subtitles':
        from workflow.song.interjection_audit import run
        print(json.dumps(run(args.report_dir, apply=args.apply), ensure_ascii=False, indent=2))
    elif args.command == 'plan-cover-relayout':
        from workflow.cover_relayout import prepare
        print(json.dumps(prepare(args.batch,args.copy_inventory,only_inventory=args.only_inventory),ensure_ascii=False,indent=2))
    elif args.command == "audit-speech":
        from .speech_audit import write_report
        print(json.dumps(write_report(Concert(args.slug), marked_singing=args.marked_singing), ensure_ascii=False))
    elif args.command == "refresh-subtitle-style":
        from .subtitle_style import refresh
        print(json.dumps(refresh(Concert(args.slug)), ensure_ascii=False, indent=2))
    elif args.command == "refresh-posting":
        from .posting_sync import refresh
        result = refresh(Concert(args.slug), songs=args.songs)
        counts = {}
        for row in result.values():
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        print(json.dumps({"summary": counts, "songs": {k: v for k, v in result.items() if v["status"] != "ok" or v.get("changes")}},
                         ensure_ascii=False, indent=2))
    elif args.command == "revise-speech":
        from .speech_revision import apply_concert, rebase_plan
        concert = Concert(args.slug)
        if args.rebase:
            print(json.dumps(rebase_plan(concert, songs=args.songs), ensure_ascii=False, indent=2))
        print(json.dumps(apply_concert(concert, songs=args.songs), ensure_ascii=False, indent=2))
    elif args.command == "audit-caption-boundaries":
        from .caption_boundaries import audit
        audit(Concert(args.slug), args.cut_plan)
    elif args.command == "full-concert":
        from workflow.full_concert import run_full_concert, run_full_concert_queue
        if args.queue:
            res = run_full_concert_queue(args.queue, deliver=bool(args.deliver), force=bool(args.force))
        else:
            if not args.slug:
                parser.error("full-concert 需要指定场次 slug 或 --queue")
            only_gaps = [g.strip() for g in args.gaps.split(",") if g.strip()] if args.gaps else None
            res = run_full_concert(
                args.slug,
                preview=(args.preview or (not args.rebuild_subs and not args.gap_speech and not args.deliver and not args.pin_comment)),
                rebuild_subs_only=bool(args.rebuild_subs),
                gap_speech_only=bool(args.gap_speech),
                only_gaps=only_gaps,
                deliver=bool(args.deliver),
                pin_comment=bool(args.pin_comment),
                force=bool(args.force),
            )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "status":
        path = Path(args.path)
        if not path.is_dir():
            path = Concert(args.path).dir / "workflow"
        print(json.dumps(read_json(path / "workflow_status.json", {}), ensure_ascii=False, indent=2))
    else:
        if bool(args.slug) == bool(args.batch):
            parser.error("指定项目名或 --batch，两者不能同时指定")
        target_batch = args.batch or Concert(args.slug).dir / "workflow"
        if args.after_batch and args.after_batch.resolve() == target_batch.resolve():
            parser.error("前置批次不能是本任务自身")
        stages = selected_stages(args.first, args.to)
        if args.cut_plan:
            if "split" not in stages or args.songs:
                parser.error("--cut-plan 需要从整场 split 阶段开始")
            stages = [stage for stage in stages if stage not in ("posting", "covers")]
        if (args.start is None) != (args.end is None) or (args.start is not None and
                (args.start < 0 or args.end <= args.start)):
            parser.error('裁剪需要有效且同时给出的 --start / --end')
        if args.start is not None and (args.batch or
                len(args.songs.split(',') if args.songs else Concert(args.slug).song_items()) != 1):
            parser.error('裁剪必须指定单个项目的一首歌，不能应用到整批任务')
        from workflow.delivery_config import resolve_remote
        defaults = read_json(ROOT / "delivery_defaults.json", {}).get("worker", {})
        options = {key: value for key, value in vars(args).items()
                   if key not in {"command", "slug", "batch", "after_batch", "first", "to", "dry_run", "local"}}
        batch_remote = read_json(args.batch / "queue.json", {}).get("remote") if args.batch else None
        key = args.key or defaults.get("key", "~/.ssh/adele_render_worker")
        options["key"] = key
        options["remote"] = resolve_remote(args.remote, batch_remote, local=args.local, defaults=defaults,
                                           key=key, probe=not args.dry_run)
        options["remote_wait_seconds"] = defaults.get("remote_wait_seconds", 300)
        options["model"] = args.model or defaults.get("model")
        options["cover_remote_config"] = (args.cover_remote_config or defaults.get("cover_remote_config")) if options["remote"] else args.cover_remote_config
        options["songs"] = args.songs.split(",") if args.songs else None
        options["wait_for_dispatch"] = bool(args.after_batch or args.wait_for_dispatch)
        if args.dry_run:
            from .pipeline import batch_tasks
            if args.batch:
                jobs, _ = batch_tasks(read_json(args.batch / "queue.json"), args.batch, stages, options)
            else:
                concert = Concert(args.slug)
                jobs = [{"concert": concert.slug, "song": item["name"]} for item in concert.song_items()]
            print(json.dumps({"stages": stages, "options": options, "jobs": jobs}, ensure_ascii=False, indent=2))
            return
        from workflow.runtime import awake
        if args.after_batch:
            wait_for_batch(args.after_batch)
        with awake():
            result = (run_batch(args.batch, stages, options, resume=args.resume) if args.batch
                      else run_project(Concert(args.slug), stages, options))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] == "incomplete":
            raise SystemExit(1)


if __name__ == "__main__":
    main()
