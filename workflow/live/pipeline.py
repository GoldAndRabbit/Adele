"""The standard project/song workflow and its sole batch coordinator."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
from pathlib import Path
import subprocess
import sys
import threading
import time

import psutil

from .paths import ROOT, Concert, read_json, write_json
from .stages import STAGES, perform
from workflow.delivery_config import products_ready, render_platforms, collection_platforms
from workflow.runtime import HostPool, locked, CACHE


def selected_stages(first="source", last="covers"):
    if first not in STAGES or last not in STAGES or STAGES.index(first) > STAGES.index(last):
        raise ValueError("工作流起止模块无效")
    return list(STAGES[STAGES.index(first):STAGES.index(last) + 1])


def wait_for_batch(batch):
    """Wait for a successful predecessor without claiming a Mac or dispatch lock."""
    batch = Path(batch).resolve()
    if not (batch / "queue.json").is_file():
        raise ValueError(f"前置批次缺少 queue.json：{batch}")
    print(f"等待前置批次全部完成：{batch}", flush=True)
    while True:
        # The predecessor writes its final result before releasing this lock.
        # A stopped/paused/failed batch must never count as completed.
        with locked(batch / "workflow.lock", blocking=True):
            result = read_json(batch / "workflow_result.json", {})
            if (result.get("status") == "ready" and not result.get("pending")
                    and not result.get("failures")):
                print("前置批次已全部完成，开始后续任务", flush=True)
                return
        time.sleep(30)


def start_peer_delivery(pool, concert, item, options, host, paused):
    """Claim an idle heavy slot for the independent confirmed video render."""
    remote = options.get("remote")
    if not remote or not options.get("confirmed") or paused.exists():
        return None
    peer = remote if host == "local" else "local"
    if peer == host or peer in existing_workers():
        return None
    slot = HostPool().slot(peer)
    try:
        slot.__enter__()
    except BlockingIOError:
        return None

    def render():
        started = time.monotonic()
        try:
            # The main stage already applied any requested trim before this fork.
            result = perform("delivery", concert, item, {**options, "start": None}, peer) or {}
            return {"host": peer, "elapsed_seconds": round(time.monotonic() - started, 3), **result}
        finally:
            slot.__exit__(None, None, None)

    try:
        return pool.submit(render)
    except BaseException:
        slot.__exit__(None, None, None)
        raise


def worker(task_path, host):
    """Subprocess boundary isolates render globals and model memory per song."""
    task_path = Path(task_path)
    task = read_json(task_path)
    concert = Concert(task["concert"])
    item = concert.item(task["song"])
    directory = concert.song_dir(item)
    state_path = task_path.parent / "result.json"
    record = {"concert": concert.slug, "song": item["name"], "host": host,
              "status": "running", "started_at": datetime.now().astimezone().isoformat(),
              "stages": {}, "task": str(task_path.resolve())}
    started = time.monotonic()
    with locked(directory / ".workflow-job.lock"), ThreadPoolExecutor(max_workers=1) as pool:
        peer_delivery = None
        try:
            if host != "local":
                from workflow.delivery import Remote
                remote = Remote(host, Path(task.get("options", {}).get("key") or
                                           "~/.ssh/adele_render_worker"), "connection-check")
                wait_limit = task.get("options", {}).get("remote_wait_seconds")
                if wait_limit is None:
                    wait_limit = 300
                wait_started = time.monotonic()
                # Wait briefly if the secondary Mac is rebooting, but never stall a batch forever.
                while True:
                    record["stage"] = "waiting_for_host"
                    write_json(state_path, record)
                    try:
                        remote.command("true", stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=15)
                        break
                    except subprocess.CalledProcessError as error:
                        if error.returncode != 255:
                            raise
                    except subprocess.TimeoutExpired:
                        pass
                    if wait_limit >= 0 and (time.monotonic() - wait_started) >= wait_limit:
                        raise RuntimeError(f"副机 {host} 超过 {int(wait_limit)} 秒无法连接，已释放任务避免阻塞批次")
                    print("等待副机 SSH 恢复：", host, flush=True)
                    if (task_path.parent.parent.parent / "PAUSED").exists():
                        record["status"] = "paused"
                        return record
                    time.sleep(30)
            for stage in task["stages"]:
                stage_start = time.monotonic()
                record["stage"] = stage
                write_json(state_path, record)
                print(record["started_at"], host, concert.slug, item["name"], stage, flush=True)
                options = task["options"]
                if stage == "covers" and "delivery" in task["stages"] and options.get("start") is None:
                    peer_delivery = start_peer_delivery(pool, concert, item, options, host,
                                                        task_path.parent.parent.parent / "PAUSED")
                    if peer_delivery is not None:
                        record["stage"] = "covers + delivery"
                        write_json(state_path, record)
                        print("双机并行：本机任务做封面，另一台制作成品", flush=True)
                if stage == "delivery" and peer_delivery is not None:
                    record["stages"][stage] = peer_delivery.result()
                    continue
                try:
                    result = perform(stage, concert, item, options, host) or {}
                except (ValueError, RuntimeError) as error:
                    recoverable = ("闭眼", "No usable reference chosen", "open-eyed source candidates")
                    if (stage != "covers" or not options.get("auto_review") or
                            not any(reason in str(error) for reason in recoverable) or
                            (task_path.parent.parent.parent / "PAUSED").exists()):
                        raise
                    print("封面自动恢复：重新选取本曲参考帧", str(error), flush=True)
                    from workflow.fibo_reference import reselect
                    reselect(concert, item)
                    result = perform(stage, concert, item, options, host) or {}
                if (stage == "covers" and options.get("auto_review") and
                        (result.get("cover") or {}).get("status") == "visual_rejected" and
                        not (task_path.parent.parent.parent / "PAUSED").exists()):
                    print("封面视觉退回，自动重选并重新复核", flush=True)
                    result = perform(stage, concert, item, {**options, "replace_covers": True}, host) or {}
                record["stages"][stage] = {"elapsed_seconds": round(time.monotonic() - stage_start, 3), **result}
                if result.get("status") == "waiting_for_review":
                    record["status"] = "waiting_for_review"
                    break
            else:
                record["status"] = ("waiting_for_review" if any(
                    row.get("status") == "needs_review" for row in record["stages"].values()) else "ready")
        except (Exception, SystemExit) as error:
            record.update(status="failed", error=str(error))
            from .lyrics import ReferenceProviderUnavailable
            if isinstance(error, ReferenceProviderUnavailable):
                record["reference_provider_unavailable"] = True
            raise
        finally:
            if peer_delivery is not None and "delivery" not in record["stages"]:
                try:
                    record["stages"]["delivery"] = peer_delivery.result()
                except Exception as error:
                    record["stages"]["delivery"] = {"status": "failed", "error": str(error)}
                    record.update(status="failed", error=record.get("error") or str(error))
            record["finished_at"] = datetime.now().astimezone().isoformat()
            record["elapsed_seconds"] = round(time.monotonic() - started, 3)
            write_json(state_path, record)
    return record


def existing_workers(*, lightweight=False):
    """Find executing standard workers so a restarted coordinator can drain them."""
    active = {}
    for process in psutil.process_iter(["cmdline"]):
        args = process.info["cmdline"] or []
        if "-m" not in args or "--host" not in args:
            continue
        index = args.index("-m")
        if args[index:index + 3] != ["-m", "workflow.live", "worker"]:
            continue
        try:
            task = read_json(Path(args[index + 3]), {})
        except (OSError, ValueError, IndexError):
            continue
        if bool(task.get('options', {}).get('relayout_covers')) != lightweight:
            continue
        try:
            if Path(process.cwd()).resolve() != ROOT.resolve():
                continue
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        host = args[args.index("--host") + 1]
        if host in active:
            raise RuntimeError(f"同一机器已有多个存活任务：{host}")
        active[host] = process
    return active


def execution_resources(options):
    """CPU-only cover typography must not reserve either Mac's GPU slot.

    Source extraction, ASR, FIBO inference and video delivery keep sharing the
    default heavy-task locks. Only the validated relayout-only mode is light.
    """
    if options.get('relayout_covers'):
        return ROOT / 'work/cover-layout-dispatch.lock', CACHE / 'cover-layout'
    return ROOT / 'work/render-dispatch.lock', None


def batch_tasks(config, batch, stages, options):
    """Read declarative jobs, including already-confirmed historical queues."""
    if not isinstance(config, dict):
        raise ValueError('批次缺少声明式 queue.json，请先完成批次计划')
    relayout = options.get('relayout_covers') or config.get('options', {}).get('relayout_covers')
    if relayout and (stages != ['covers'] or options.get('replace_covers')):
        raise ValueError('母图重排批次只允许 covers 模块，不能同时重新选帧生图')
    snapshot = read_json(batch / "priority_status.json", {})
    held = set(config.get("awaiting_user_review", []))
    blocked = config.get("blocked_jobs", {})
    projects = config.get("projects")
    if projects is None:
        slugs = list(dict.fromkeys([*config.get("concerts", []), *snapshot]))
        projects = [{"concert": slug, "songs": list(snapshot[slug]) if slug in snapshot else None}
                    for slug in slugs]
    jobs = []
    for project in projects:
        slug = project["concert"]
        if slug in held:
            continue
        concert = Concert(slug)
        names = project.get("songs")
        catalog = concert.song_items()
        by_name = {item["name"]: item for item in catalog}
        items = [(by_name[name] if name in by_name else concert.item(name)) for name in names] if names is not None else catalog
        for item in items:
            key = slug + "/" + item["name"]
            if key in blocked:
                continue
            if stages == ["subtitles", "preview"] and options.get("reuse_existing_subtitles"):
                from workflow.paths import render_subtitle
                directory = concert.song_dir(item)
                subtitle = render_subtitle(directory)
                if subtitle.is_file() and subtitle.stat().st_size and any(
                        path.is_file() and path.stat().st_size for path in
                        (directory / "vertical/original-selected.mp4", directory / "preview.mp4")):
                    continue
            # Rendering an accepted queue never rechecks subtitles, artwork or
            # copy. The only inventory is whether selected finished files exist.
            if (stages == ["delivery"] and not options.get('force')
                    and products_ready(concert.song_dir(item), options.get("platforms"))):
                snapshot.setdefault(slug, {})[item["name"]] = "delivered"
                continue
            jobs.append({"concert": slug, "song": item["name"], "stages": stages, "options": options})
    if options.get('retry_failed_first'):
        previous = read_json(batch / 'workflow_status.json', {})
        jobs.sort(key=lambda task: previous.get(task['concert'] + '/' + task['song'], {}).get('status') != 'failed')
    return jobs, snapshot


def write_collections(batch, config, snapshot):
    from workflow.bili_collection import storage_path
    groups = []
    for slug, songs in snapshot.items():
        concert = Concert(slug)
        metadata_path = storage_path(concert, slug)
        metadata = read_json(metadata_path, {})
        rows = []
        for name, status in songs.items():
            item = concert.item(name)
            directory = concert.song_dir(item)
            manifest = read_json(directory / "products/products.json", {})
            submission = read_json(directory / "delivery_bundle.json", {}).get("bilibili", {})
            ready = products_ready(directory, ["bilibili"])
            video = next((row for row in manifest.get("items", []) if row.get("platform") == "bilibili"
                          and row.get("status") == "ready"), {})
            rows.append({"name": name, "title": submission.get("合集显示名称") or item["title"],
                         "status": "ready" if ready else status if status != "delivered" else "available",
                         "input_video_path": str((directory / "products" / video["file"]).resolve()) if ready else None,
                         "run_id": manifest.get("run_id") if ready else None,
                         "files": [{**row, "path": str((directory / "products" / row["file"]).resolve())}
                                   for row in manifest.get("items", [])]})
        groups.append({"concert": slug, "platform": "bilibili", "tracks": rows,
                       "title": metadata.get("title"), "cover_path": metadata.get("cover_path"),
                       "metadata_path": str(metadata_path.resolve()),
                       "status": "ready" if rows and all(row["status"] == "ready" for row in rows) else "producing"})
    write_json(batch / "collections.json", {"platforms": list(collection_platforms()),
                                            "published": False, "collections": groups})


def run_batch(batch, stages, options, *, resume=False, refresh=None):
    batch = Path(batch).resolve()
    config = read_json(batch / "queue.json")
    if not isinstance(config, dict):
        raise ValueError("批次缺少声明式 queue.json")
    options = {**config.get("options", {}), **{k: v for k, v in options.items() if v is not None}}
    if options.get('relayout_covers'):
        if stages != ['covers'] or options.get('replace_covers'):
            raise ValueError('母图重排批次只允许 covers 模块，不能同时重新选帧生图')
        options['remote'] = ''  # CPU-only layout has its own single local slot.
    options["platforms"] = list(render_platforms(options.get("platforms") or config.get("render_platforms")))
    if "projects" not in config:
        # Old priority queues were explicitly accepted production selections.
        options["confirmed"] = True
    host = options.get("remote", config.get("remote"))
    options["remote"] = host
    hosts = ["local"] + ([host] if host else [])
    paused = batch / "PAUSED"
    if paused.exists() and not resume:
        return {"status": "paused", "completed": 0}
    status_file = batch / "workflow_status.json"
    mutex = threading.Lock()
    dispatch_lock, slot_cache = execution_resources(options)
    with locked(dispatch_lock, blocking=options.get("wait_for_dispatch", False)), locked(batch / "workflow.lock"):
        state = read_json(status_file, {})
        if resume:
            paused.unlink(missing_ok=True)
        (batch / "workflow.pid").write_text(str(__import__("os").getpid()))
        prefixes = [stage for stage in stages if stage in STAGES[:2]]
        prefix_failures = []
        if prefixes:
            projects = config.get("projects") or [{"concert": slug} for slug in config.get("concerts", [])]
            for project in projects:
                if project["concert"] in config.get("awaiting_user_review", []):
                    continue
                for stage in prefixes:
                    if paused.exists():
                        return {"status": "paused", "completed": 0}
                    key = project["concert"] + "/_project"
                    stage_start = time.monotonic()
                    state[key] = {"stage": stage, "status": "running", "host": "local",
                                  "started_at": datetime.now().astimezone().isoformat()}
                    write_json(status_file, state)
                    try:
                        with locked(HostPool().cache / "host-slots" / (hashlib.sha256(b"local").hexdigest()[:24] + ".lock")):
                            perform(stage, Concert(project["concert"]), None, options)
                        state[key]["status"] = "ready"
                    except (Exception, SystemExit) as error:
                        state[key].update(status="failed", error=str(error))
                        prefix_failures.append({"concert": project["concert"], "stage": stage, "error": str(error)})
                    finally:
                        state[key].update(elapsed_seconds=round(time.monotonic() - stage_start, 3),
                                          finished_at=datetime.now().astimezone().isoformat())
                        write_json(status_file, state)
                    if state[key]["status"] == "failed":
                        break
        stages = [stage for stage in stages if stage not in STAGES[:2]]
        if not stages:
            return {"status": "incomplete" if prefix_failures else "ready", "completed": 0, "failures": prefix_failures}
        if prefix_failures:
            config = {**config, "awaiting_user_review": [*config.get("awaiting_user_review", []),
                                                         *(row["concert"] for row in prefix_failures)]}
        jobs, snapshot = batch_tasks(config, batch, stages, options)
        current_queue = batch / "queue.json"
        version = current_queue.stat().st_mtime_ns
        discovery = []
        def discover():
            nonlocal version, discovery
            refresh()
            changed = current_queue.stat().st_mtime_ns
            if changed != version:
                discovery, _ = batch_tasks(read_json(current_queue), batch, stages, options)
                version = changed
            return discovery
        adopted = existing_workers(lightweight=bool(options.get('relayout_covers')))
        preferences = config.get("preferred_machine", {})

        reference_failures = set()

        def execute(task, host):
            old = adopted.pop(host, None)
            while old is not None:
                try:
                    if not old.is_running() or old.status() == psutil.STATUS_ZOMBIE:
                        break
                except psutil.NoSuchProcess:
                    break
                # The other Mac continues working while this worker is adopted.
                time.sleep(1)
            if paused.exists():
                return {"status": "paused"}
            key = task["concert"] + "/" + task["song"]
            folder = batch / "jobs" / hashlib.sha256(key.encode()).hexdigest()[:24]
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / "task.json"
            (folder / "result.json").unlink(missing_ok=True)
            write_json(path, task)
            started = datetime.now().astimezone().isoformat()
            with mutex:
                state[key] = {"status": "running", "host": host, "started_at": started,
                              "stages": stages, "log": str(folder / "worker.log")}
                write_json(status_file, state)
            args = [sys.executable, "-u", "-m", "workflow.live", "worker", str(path), "--host", host]
            with (folder / "worker.log").open("a", buffering=1) as log:
                result = subprocess.run(args, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            record = read_json(folder / "result.json", {})
            if result.returncode != 0:
                record.update(status="failed", error=record.get("error") or f"worker exit {result.returncode}")
            with mutex:
                state[key] = {**state[key], **record}
                if record.get("status") == "failed" and record.get("reference_provider_unavailable"):
                    reference_failures.add(key)
                    if len(reference_failures) >= 3:
                        write_json(paused, {"mode": "drain_current_only", "reason": "连续三首遇到歌词服务异常，停止新派工并排查",
                                            "jobs": sorted(reference_failures)})
                elif record.get("status") == "ready":
                    reference_failures.clear()
                if stages == ["delivery"]:
                    directory = Concert(task["concert"]).song_dir(Concert(task["concert"]).item(task["song"]))
                    snapshot.setdefault(task["concert"], {})[task["song"]] = (
                        "delivered" if products_ready(directory, options["platforms"]) else "available")
                    write_json(batch / "priority_status.json", snapshot)
                    write_collections(batch, config, snapshot)
                write_json(status_file, state)
            if record.get("status") == "failed":
                raise RuntimeError(record["error"])
            return record

        def eligible(task, host):
            preferred = preferences.get(task["concert"] + "/" + task["song"])
            if preferred and preferred != host:
                return False
            # A remote cover requires its installed FIBO runtime configuration.
            return not (host != "local" and "covers" in stages and not options.get("cover_remote_config"))

        pool_options = {'paused': paused.exists}
        if slot_cache is not None:
            pool_options['cache'] = slot_cache
        results, pending = HostPool(hosts, **pool_options).run(
            jobs, execute, eligible=eligible, refresh=discover if refresh else None,
            identity=lambda task: (task["concert"], task["song"]), retries=options.get("retry_failed", 0))
        write_json(batch / "priority_status.json", snapshot)
        if stages == ["delivery"]:
            write_collections(batch, config, snapshot)
        outcome = {"status": "paused" if paused.exists() else "incomplete" if pending or prefix_failures or any(
            row["status"] == "failed" or row.get("value", {}).get("status") == "waiting_for_review"
            for row in results) else "ready", "completed": sum(
                row["status"] == "ready" and row.get("value", {}).get("status") == "ready"
                for row in results), "pending": len(pending),
            "failures": prefix_failures + [row for row in results if row["status"] == "failed"]}
        if options.get('relayout_covers'):
            outcome['blocked'] = len(config.get('blocked_jobs', {}))
            outcome['scope_total'] = len(jobs) + outcome['blocked']
            if outcome['blocked'] and outcome['status'] == 'ready':
                outcome['status'] = 'incomplete'
        write_json(batch / "workflow_result.json", outcome)
        return outcome


def run_project(concert, stages, options):
    batch = concert.dir / "workflow"
    batch.mkdir(exist_ok=True)
    songs = options.get("songs")
    if (batch / "PAUSED").exists() and not options.get("resume"):
        return {"status": "paused", "completed": 0}
    # The song catalog may not exist until the split module has run.
    project = {"concert": concert.slug, "songs": songs}
    write_json(batch / "queue.json", {"projects": [project]})
    return run_batch(batch, stages, options, resume=options.get("resume", False))
