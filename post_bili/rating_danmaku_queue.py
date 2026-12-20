"""Run interactive danmaku (rating, vote, follow guide) after Bilibili uploads can be played."""
import argparse
from datetime import datetime
import fcntl
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
import time

from post_bili.rating_danmaku import (
    BVID,
    COMPLETE,
    SHANGHAI,
    WIDGET_TERMINAL,
    build_interactive_spec,
    is_job_finished,
    latest_receipts,
)
from workflow.live.paths import CONCERTS, POSTS, ROOT, read_json, write_json


QUEUE = ROOT / "work/bili-rating-danmaku"
PROFILE = Path.home() / "Library/Application Support/adele-bili-rating"
CHROME = Path(__file__).with_name("rating_danmaku_chrome.js")
FINISHED = WIDGET_TERMINAL | {"partial_complete"}
INTER_JOB_DELAY = (60, 120)


def enqueue(receipt, *, song=None, artist=None, up_comment=None, generate_comment=False,
            include_comment_slot=False, upgrade=False):
    """Register an acknowledged upload. Repeated handoffs preserve existing start and results.

    When ``upgrade=True`` on an existing job, keep prior progress and attach missing
    vote/guide/comment specs so already-uploaded videos can receive newly added actions.
    """
    bvid = receipt.get("bvid")
    aid = receipt.get("aid")
    if not BVID.fullmatch(bvid or "") and not (type(aid) is int and aid > 0):
        raise ValueError("互动弹幕任务缺少有效稿件号")
    bvid = bvid if BVID.fullmatch(bvid or "") else None
    av = f"av{aid}" if type(aid) is int and aid > 0 else None
    spec = build_interactive_spec(song=song, receipt=receipt, artist=artist,
                                  up_comment=up_comment, generate_comment=generate_comment,
                                  include_comment_slot=include_comment_slot)
    QUEUE.mkdir(parents=True, exist_ok=True)
    with (QUEUE / "queue.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for key in (bvid, av):
            existing_path = QUEUE / f"{key}.json" if key else None
            if existing_path and existing_path.exists():
                if not upgrade:
                    return existing_path
                current = read_json(existing_path, {})
                changed = False
                if bvid and not current.get("bvid"):
                    current["bvid"] = bvid
                    changed = True
                if aid and not current.get("aid"):
                    current["aid"] = aid
                    changed = True
                for widget in ("vote", "guide", "comment"):
                    if widget in spec and widget not in current:
                        current[widget] = spec[widget]
                        changed = True
                if changed:
                    current["next_at"] = 0
                    write_json(existing_path, current)
                return existing_path
        job = QUEUE / f"{bvid or av}.json"
        write_json(job, {"bvid": bvid, "aid": aid, **spec, "next_at": receipt.get("dtime") or 0})
    return job


def enqueue_latest(count, *, posts=POSTS, concerts=CONCERTS, include_comment=True):
    """Enqueue/upgrade the latest `count` published videos missing vote, guide, or UP comment."""
    if count < 1:
        raise ValueError("批量入队数量必须为正整数")
    rows = latest_receipts(posts, None, concerts=concerts)
    selected = []
    for row in rows:
        if len(selected) >= count:
            break
        bvid = row["bvid"]
        existing = read_json(QUEUE / f"{bvid}.json", {})
        if "vote" in existing and "guide" in existing and (not include_comment or "comment" in existing):
            continue
        song_path = Path(row["song_dir"]) if row.get("song_dir") else None
        path = enqueue(row, song=song_path, generate_comment=include_comment, upgrade=True)
        job = read_json(path, {})
        selected.append({
            "bvid": bvid,
            "song": row.get("song", ""),
            "is_mv": bool((job.get("vote") or {}).get("is_mv")),
            "group": (job.get("vote") or {}).get("group"),
            "template_id": (job.get("vote") or {}).get("template_id"),
            "question": (job.get("vote") or {}).get("question"),
            "options": (job.get("vote") or {}).get("options"),
            "guide_start": (job.get("guide") or {}).get("start"),
            "has_comment": bool((job.get("comment") or {}).get("text")),
        })
    return selected


def parse_since_timestamp(value):
    """Accept YYYYMMDD or YYYY-MM-DD and return Asia/Shanghai midnight epoch seconds."""
    raw = str(value or "").strip().replace("-", "")
    if len(raw) != 8 or not raw.isdigit():
        raise ValueError(f"日期格式应为 YYYYMMDD 或 YYYY-MM-DD，收到：{value}")
    dt = datetime(int(raw[:4]), int(raw[4:6]), int(raw[6:8]), tzinfo=SHANGHAI)
    return dt.timestamp()


def fetch_online_archives(since=None):
    """Fetch currently live & public (state == 0) archives from Bilibili creator center."""
    import requests
    from post_bili.upload import bili_cookies

    cutoff = parse_since_timestamp(since) if since else 0
    sess = requests.Session()
    sess.cookies.update(bili_cookies())
    sess.headers.update({"User-Agent": "adele-workflow/1.0", "Referer": "https://member.bilibili.com/"})
    archives = []
    seen = set()
    pn = 1
    while True:
        resp = None
        for attempt_i in range(3):
            try:
                resp = sess.get(
                    "https://member.bilibili.com/x/web/archives",
                    params={"status": "pubed", "pn": pn, "ps": 50, "coop": 1, "interactive": 1},
                    timeout=20,
                ).json()
                break
            except Exception:
                if attempt_i == 2:
                    raise
                time.sleep(2 * (attempt_i + 1))
        if (resp or {}).get("code") != 0:
            raise RuntimeError(f"查询线上公开稿件失败: {resp}")
        data = resp["data"]
        arcs = data.get("arc_audits") or []
        for row in arcs:
            arc = row.get("Archive") or {}
            bvid = (arc.get("bvid") or "").strip()
            aid = arc.get("aid")
            ptime = arc.get("ptime") or arc.get("ctime") or 0
            if arc.get("state") != 0 or not BVID.fullmatch(bvid) or bvid in seen:
                continue
            if ptime < cutoff:
                continue
            seen.add(bvid)
            archives.append({
                "bvid": bvid,
                "aid": int(aid) if aid else None,
                "title": arc.get("title") or "",
                "ptime": int(ptime),
                "ctime": int(arc.get("ctime") or 0),
            })
        total = (data.get("page") or {}).get("count", 0)
        if len(arcs) < 50 or pn * 50 >= total:
            break
        pn += 1
    archives.sort(key=lambda item: (item["ptime"], item["bvid"]), reverse=True)
    return archives


def enqueue_since(since, *, posts=POSTS, concerts=CONCERTS, include_comment=True, online_archives=None):
    """Enqueue/upgrade all currently live public videos published on/after `since` (YYYYMMDD)."""
    archives = online_archives if online_archives is not None else fetch_online_archives(since)
    local_rows = latest_receipts(posts, None, concerts=concerts)
    local_by_bvid = {row["bvid"]: row for row in local_rows}
    stats = {
        "since": str(since),
        "total_online": len(archives),
        "queued_or_upgraded": 0,
        "already_ready": 0,
        "matched_local": 0,
        "mv": 0,
        "live": 0,
        "with_comment": 0,
        "groups": {},
        "sample": [],
    }
    for arc in archives:
        bvid = arc["bvid"]
        local = local_by_bvid.get(bvid)
        song_path = Path(local["song_dir"]) if local and local.get("song_dir") else None
        if song_path:
            stats["matched_local"] += 1
        existing = read_json(QUEUE / f"{bvid}.json", {})
        needs_comment = bool(include_comment and song_path)
        if "vote" in existing and "guide" in existing and (not needs_comment or "comment" in existing):
            stats["already_ready"] += 1
            continue
        receipt = {
            **(local or {}),
            "bvid": bvid,
            "aid": arc.get("aid") or (local or {}).get("aid"),
            "title": (local or {}).get("title") or arc.get("title") or "",
        }
        path = enqueue(receipt, song=song_path, include_comment_slot=needs_comment, upgrade=True)
        job = read_json(path, {})
        vote = job.get("vote") or {}
        stats["queued_or_upgraded"] += 1
        stats["mv" if vote.get("is_mv") else "live"] += 1
        if "comment" in job:
            stats["with_comment"] += 1
        grp = vote.get("group") or "unknown"
        stats["groups"][grp] = stats["groups"].get(grp, 0) + 1
        if len(stats["sample"]) < 8:
            stats["sample"].append({
                "bvid": bvid,
                "is_mv": bool(vote.get("is_mv")),
                "group": grp,
                "question": vote.get("question"),
                "options": vote.get("options"),
                "has_comment": "comment" in job,
            })
    return stats


def queue_status():
    """Summarize current unified and legacy jobs in QUEUE."""
    stats = {
        "unified_pending": 0,
        "unified_done": 0,
        "unified_mv": 0,
        "unified_live": 0,
        "comment_done": 0,
        "comment_pending": 0,
        "legacy_pending": 0,
        "legacy_done": 0,
        "groups": {},
    }
    if not QUEUE.is_dir():
        return stats
    for path in QUEUE.glob("*.json"):
        if not (BVID.fullmatch(path.stem) or path.stem.startswith("av") and path.stem[2:].isdigit()):
            continue
        job = read_json(path, {})
        finished = is_job_finished(job)
        if "vote" in job or "guide" in job or "comment" in job:
            stats["unified_done" if finished else "unified_pending"] += 1
            vote = job.get("vote") or {}
            stats["unified_mv" if vote.get("is_mv") else "unified_live"] += 1
            grp = vote.get("group") or "unknown"
            stats["groups"][grp] = stats["groups"].get(grp, 0) + 1
            if "comment" in job:
                c_st = ((job.get("result") or {}).get("comment") or {}).get("status")
                stats["comment_done" if c_st in WIDGET_TERMINAL else "comment_pending"] += 1
        else:
            stats["legacy_done" if finished else "legacy_pending"] += 1
    return stats


def browser_command(mode, *args):
    node = shutil.which("node")
    if not node or not (CHROME.parent / "node_modules/playwright/package.json").is_file():
        raise RuntimeError("互动弹幕需要 Node.js 和 npm ci --prefix post_bili")
    return [node, CHROME, mode, PROFILE / "chrome", *args]


def wake():
    if not (PROFILE / "ready").is_file():
        print("互动弹幕已入队，等待专用 Chrome 登录（post_bili.rating_danmaku_queue --login）", flush=True)
        return
    with (QUEUE / "queue.log").open("a") as log:
        subprocess.Popen([sys.executable, "-u", "-m", "post_bili.rating_danmaku_queue"],
                         cwd=ROOT, stdin=subprocess.DEVNULL,
                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


def pending_jobs():
    jobs = []
    for path in QUEUE.glob("*.json"):
        if not (BVID.fullmatch(path.stem) or path.stem.startswith("av") and path.stem[2:].isdigit()):
            continue
        job = read_json(path)
        if not is_job_finished(job):
            jobs.append((job["next_at"], path, job))
    return sorted(jobs)


def resolve_bvid(aid):
    # biliup uses its own login state. Only the returned archive identity is used here.
    from post_bili.edit_description import show
    archive = show(f"av{aid}")["archive"]
    bvid = archive.get("bvid") or ""
    if archive.get("aid") != aid or not BVID.fullmatch(bvid):
        raise ValueError("无法核对互动弹幕稿件的 BV 号")
    return bvid


def _resolve_target(target, song=None):
    """Accept a BV id (or URL containing one) or a song directory and return (receipt, song_path)."""
    song_path = Path(song).resolve() if song else None
    match = BVID.search(str(target))
    if match:
        bvid = match.group(0)
        receipt = {"bvid": bvid}
        if song_path and (song_path / "post/publish.json").is_file():
            receipt = {**read_json(song_path / "post/publish.json", {}), "bvid": bvid}
        elif not song_path:
            try:
                from post_bili.edit_description import show
                archive = show(bvid).get("archive") or {}
                receipt["aid"] = archive.get("aid")
                receipt["title"] = archive.get("title") or ""
                if archive.get("tag"):
                    receipt["tag"] = [t.strip() for t in str(archive["tag"]).split(",") if t.strip()]
            except Exception:
                pass
        return receipt, song_path
    candidate = Path(target)
    if not candidate.is_dir():
        for base in (ROOT, ROOT / "posts"):
            if (base / target).is_dir():
                candidate = base / target
                break
    if not candidate.is_dir():
        raise ValueError(f"无法识别目标：{target}（请传 BV 号或歌曲目录）")
    receipt = read_json(candidate / "post/publish.json")
    if not receipt or not (receipt.get("bvid") or receipt.get("aid")):
        raise ValueError(f"{candidate} 缺少有效投稿回执 post/publish.json")
    return receipt, candidate.resolve()


def attempt(path, job, command, lock_fd, *, verbose=False):
    err_note = ""
    try:
        if not job["bvid"]:
            job["bvid"] = resolve_bvid(job["aid"])
            write_json(path, job)
        comment = job.get("comment")
        if isinstance(comment, dict) and not comment.get("text") and comment.get("song_dir"):
            from workflow.make_meta import ensure_up_comment
            text = ensure_up_comment(comment["song_dir"])
            if text:
                comment["text"] = text
                write_json(path, job)
            else:
                result_obj = dict(job.get("result") or {})
                result_obj["comment"] = {"status": "comment_skipped", "text": "", "pinned": False}
                job["result"] = result_obj
                write_json(path, job)
        if is_job_finished(job):
            print(path.stem, (job.get("result") or {}).get("status"), flush=True)
            return 0
        if verbose:
            result = subprocess.run([*command, path], cwd=ROOT, timeout=150, pass_fds=(lock_fd,))
        else:
            result = subprocess.run([*command, path], cwd=ROOT, timeout=150, pass_fds=(lock_fd,),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            if result.returncode != 0 and result.stderr:
                err_note = result.stderr.strip().splitlines()[0][:180]
        code = result.returncode
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        code = 1
        err_note = str(exc)[:180]
    # Chrome may have saved an intent before dying. Keep it for verify-only recovery.
    updated = read_json(path)
    phase = (updated.get("result") or {}).get("status")
    if is_job_finished(updated):
        print(path.stem, phase, flush=True)
    elif code != 3:
        tries = updated.get("attempts", 0) + 1
        delay = min(30 * 2 ** min(tries - 1, 6), 1800)
        updated.update(attempts=tries, next_at=time.time() + delay)
        write_json(path, updated)
        suffix = f" ({err_note})" if err_note else ""
        print(path.stem, phase or "waiting_for_playback", "retry_in", delay, suffix, flush=True)
    return code


def worker():
    with (QUEUE / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if not (PROFILE / "ready").is_file():
            return
        command = browser_command("run")
        cooldown = QUEUE / "cooldown.json"
        while True:
            with (QUEUE / "queue.lock").open("a") as queue_lock:
                fcntl.flock(queue_lock, fcntl.LOCK_EX)
                jobs = pending_jobs()
                if not jobs:
                    # Release while producers are excluded so a new job can wake a worker.
                    fcntl.flock(lock, fcntl.LOCK_UN)
                    return
            next_at, path, job = jobs[0]
            delay = max(next_at, read_json(cooldown, {}).get("until", 0)) - time.time()
            if delay > 0:
                time.sleep(min(30, delay))
                continue
            code = attempt(path, job, command, lock.fileno())
            if code == 3:
                (PROFILE / "ready").unlink(missing_ok=True)
                print("互动弹幕需要重新登录专用 Chrome", flush=True)
                return
            if code == 4:
                write_json(cooldown, {"until": time.time() + 1800})
                continue
            gap = random.randint(*INTER_JOB_DELAY)
            time.sleep(gap)


def run_single(target, *, song=None, artist=None, up_comment=None, generate_comment=True):
    """Upgrade/enqueue one target and execute it synchronously once."""
    if not (PROFILE / "ready").is_file():
        raise SystemExit("专用 Chrome 尚未登录，请先运行 --login")
    receipt, song_path = _resolve_target(target, song=song)
    path = enqueue(receipt, song=song_path, artist=artist, up_comment=up_comment,
                   generate_comment=generate_comment, upgrade=True)
    command = browser_command("run")
    with (QUEUE / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("后台互动弹幕队列正在运行，请先停止后台进程或改用 --enqueue 入队")
        job = read_json(path)
        code = attempt(path, job, command, lock.fileno(), verbose=True)
    updated = read_json(path)
    print(json.dumps(updated, ensure_ascii=False, indent=2), flush=True)
    if code == 3:
        (PROFILE / "ready").unlink(missing_ok=True)
        raise SystemExit("互动弹幕需要重新登录专用 Chrome")
    if code == 4:
        raise SystemExit("遇到平台限流，请稍后再试")
    if code != 0:
        raise SystemExit(code)


def login():
    command = browser_command("login")
    PROFILE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (QUEUE / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("请在专用 Chrome 窗口登录 B 站创作中心。", flush=True)
        finished = subprocess.run(command, cwd=ROOT, pass_fds=(lock.fileno(),))
        if finished.returncode:
            raise SystemExit("专用 Chrome 登录尚未确认，可重新运行 --login")
        (PROFILE / "ready").touch()
    wake()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--login", action="store_true", help="登录互动弹幕专用 Chrome 并续跑")
    mode.add_argument("--enqueue", metavar="TARGET", help="将指定 BV 号或歌曲目录加入（或升级到）互动弹幕队列")
    mode.add_argument("--enqueue-latest", type=int, metavar="N", help="按最新投稿顺序将前 N 首尚未配置投票+互动引导的稿件加入队列并唤醒执行器")
    mode.add_argument("--enqueue-since", metavar="YYYYMMDD", help="按线上当前实际公开稿件筛选发布于该日期及之后的全部视频加入统一队列并唤醒执行器")
    mode.add_argument("--status", action="store_true", help="查看互动弹幕队列当前进度统计")
    mode.add_argument("--run", metavar="TARGET", help="立即对指定 BV 号或歌曲目录执行一次互动弹幕并回读")
    parser.add_argument("--song", help="可选：配合 BV 号指定本地歌曲目录以精确读取歌手昵称与 UP 主评论")
    parser.add_argument("--artist", help="可选：显式指定投票弹幕的歌手中文昵称/名称")
    parser.add_argument("--comment", help="可选：显式指定要发布并置顶的 UP 主评论文本")
    args = parser.parse_args()
    QUEUE.mkdir(parents=True, exist_ok=True)
    if args.login:
        login()
    elif args.status:
        print(json.dumps(queue_status(), ensure_ascii=False, indent=2), flush=True)
    elif args.enqueue_since:
        stats = enqueue_since(args.enqueue_since)
        print(
            f"线上公开稿件（≥ {stats['since']}）共 {stats['total_online']} 首："
            f"本次新增/升级 {stats['queued_or_upgraded']} 首（现场 {stats['live']} / MV {stats['mv']} / 含置顶评论 {stats['with_comment']}），"
            f"已就绪跳过 {stats['already_ready']} 首，匹配本地歌曲目录 {stats['matched_local']} 首",
            flush=True,
        )
        print(f"分组分布：{json.dumps(stats['groups'], ensure_ascii=False)}", flush=True)
        for item in stats["sample"]:
            kind = "MV" if item["is_mv"] else "Live"
            tag = "+置顶评" if item["has_comment"] else ""
            print(f"  {item['bvid']} [{kind}/{item['group']}{tag}] {item['question']} ({'/'.join(item['options'] or [])})", flush=True)
        wake()
    elif args.enqueue_latest is not None:
        selected = enqueue_latest(args.enqueue_latest)
        mv_count = sum(1 for item in selected if item["is_mv"])
        comment_count = sum(1 for item in selected if item["has_comment"])
        groups = {}
        for item in selected:
            groups[item["group"]] = groups.get(item["group"], 0) + 1
        print(f"已批量入队 {len(selected)} 首（现场 {len(selected) - mv_count} / MV {mv_count} / 含置顶评论 {comment_count}），分组分布：{json.dumps(groups, ensure_ascii=False)}", flush=True)
        for item in selected[:8]:
            kind = "MV" if item["is_mv"] else "Live"
            print(f"  {item['bvid']} [{kind}/{item['group']}] {item['question']} ({'/'.join(item['options'])})", flush=True)
        if len(selected) > 8:
            print(f"  ... 共 {len(selected)} 首", flush=True)
        wake()
    elif args.enqueue:
        receipt, song_path = _resolve_target(args.enqueue, song=args.song)
        path = enqueue(receipt, song=song_path, artist=args.artist, up_comment=args.comment,
                       generate_comment=bool(song_path and not args.comment), upgrade=True)
        print(f"已入队：{path}", flush=True)
        wake()
    elif args.run:
        run_single(args.run, song=args.song, artist=args.artist, up_comment=args.comment)
    else:
        worker()


if __name__ == "__main__":
    main()
