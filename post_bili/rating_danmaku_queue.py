"""Run rating danmaku after new Bilibili uploads can be played."""
import argparse
import fcntl
from pathlib import Path
import random
import shutil
import subprocess
import sys
import time

from post_bili.rating_danmaku import BVID, COMPLETE, MIN_START, MAX_START
from workflow.live.paths import ROOT, read_json, write_json


QUEUE = ROOT / "work/bili-rating-danmaku"
PROFILE = Path.home() / "Library/Application Support/adele-bili-rating"
CHROME = Path(__file__).with_name("rating_danmaku_chrome.js")
FINISHED = COMPLETE | {"existing_rating", "too_short", "other_rating"}


def enqueue(receipt):
    """Register only an acknowledged upload. Repeated handoffs keep its start and result."""
    bvid = receipt.get("bvid")
    aid = receipt.get("aid")
    if not BVID.fullmatch(bvid or "") and not (type(aid) is int and aid > 0):
        raise ValueError("评分弹幕任务缺少有效稿件号")
    bvid = bvid if BVID.fullmatch(bvid or "") else None
    av = f"av{aid}" if type(aid) is int and aid > 0 else None
    QUEUE.mkdir(parents=True, exist_ok=True)
    with (QUEUE / "queue.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for key in (bvid, av):
            if key and (QUEUE / f"{key}.json").exists():
                return QUEUE / f"{key}.json"
        job = QUEUE / f"{bvid or av}.json"
        write_json(job, {"bvid": bvid, "aid": aid, "start": random.randint(MIN_START, MAX_START),
                         "next_at": receipt.get("dtime") or 0})
    return job


def browser_command(mode, *args):
    node = shutil.which("node")
    if not node or not (CHROME.parent / "node_modules/playwright/package.json").is_file():
        raise RuntimeError("评分弹幕需要 Node.js 和 npm ci --prefix post_bili")
    return [node, CHROME, mode, PROFILE / "chrome", *args]


def wake():
    if not (PROFILE / "ready").is_file():
        print("评分弹幕已入队，等待专用 Chrome 登录（post_bili.rating_danmaku_queue --login）", flush=True)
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
        if (job.get("result") or {}).get("status") not in FINISHED:
            jobs.append((job["next_at"], path, job))
    return sorted(jobs)


def resolve_bvid(aid):
    # biliup uses its own login state. Only the returned archive identity is used here.
    from post_bili.edit_description import show
    archive = show(f"av{aid}")["archive"]
    bvid = archive.get("bvid") or ""
    if archive.get("aid") != aid or not BVID.fullmatch(bvid):
        raise ValueError("无法核对评分稿件的 BV 号")
    return bvid


def attempt(path, job, command, lock_fd):
    try:
        if not job["bvid"]:
            job["bvid"] = resolve_bvid(job["aid"])
            write_json(path, job)
        result = subprocess.run([*command, path], cwd=ROOT, timeout=110, pass_fds=(lock_fd,),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        code = result.returncode
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        code = 1
    # Chrome may have saved an intent before dying. Keep it for verify-only recovery.
    updated = read_json(path)
    phase = (updated.get("result") or {}).get("status")
    if phase in FINISHED:
        print(path.stem, phase, flush=True)
    elif code != 3:
        tries = updated.get("attempts", 0) + 1
        delay = min(30 * 2 ** min(tries - 1, 6), 1800)
        updated.update(attempts=tries, next_at=time.time() + delay)
        write_json(path, updated)
        print(path.stem, phase or "waiting_for_playback", "retry_in", delay, flush=True)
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
                print("评分弹幕需要重新登录专用 Chrome", flush=True)
                return
            if code == 4:
                write_json(cooldown, {"until": time.time() + 1800})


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
    parser.add_argument("--login", action="store_true", help="登录评分弹幕专用 Chrome 并续跑")
    args = parser.parse_args()
    QUEUE.mkdir(parents=True, exist_ok=True)
    if args.login:
        login()
    else:
        worker()


if __name__ == "__main__":
    main()
