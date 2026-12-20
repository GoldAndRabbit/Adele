"""按名单逐首投稿已出 4K 成品的歌（没有合集的单曲）。节奏完全由 `upload.paced` 控制。

    python -m post_bili.post_list <场次> <名单文件> [--line bda2]

名单文件每行一个歌曲目录名。已有当前版本回执的跳过；一首失败后：
- 断连等 30 秒重试，最多 6 次，仍失败就停下，等人核对回执；
- 平台限频（137022）第一次就停下，不重试、不继续投后面的。三次实测都在连续投满约 51 首后被限，
  之后 30 多小时内的重试都被拒，重试没有意义，还可能拖长限频。恢复后由人决定从哪首接着投。
间隔（8–10 分钟，每第 6 次再多 5 分钟）在 `upload.submit` 里统一执行，这里不再另加等待。
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from post_bili.receipt import current_receipt
from workflow.live.paths import Concert

RETRY_DISCONNECT = (6, 30)     # 次数, 等待秒
OK, FAILED, RATE_LIMITED, ACCOUNT_BANNED = "ok", "failed", "rate_limited", "account_banned"


def _latest_publish_log_text(directory):
    logs = Path(directory) / "logs"
    latest = max(logs.glob("publish_*.log"), key=lambda p: p.stat().st_mtime, default=None) if logs.is_dir() else None
    return latest.read_text(errors="ignore") if latest else ""


def rate_limited(directory):
    return "137022" in _latest_publish_log_text(directory)


def account_banned(directory):
    text = _latest_publish_log_text(directory)
    return "137001" in text or "账号封禁中" in text


def post_one(directory, *, line=None, run=subprocess.run, sleep=time.sleep, log=print):
    """成功（含已有回执）返回 OK；账号封禁/平台限频立即停止不重试；断连重试用尽返回 FAILED。"""
    directory = Path(directory)
    disconnects = 0
    while True:
        if current_receipt(directory):
            return OK
        command = [sys.executable, str(ROOT / "post_bili/upload.py"), str(directory), "--submit"]
        if line:
            command += ["--line", line]
        if run(command, cwd=ROOT).returncode == 0 or current_receipt(directory):
            return OK
        if account_banned(directory):
            return ACCOUNT_BANNED
        if rate_limited(directory):
            return RATE_LIMITED
        disconnects += 1
        if disconnects >= RETRY_DISCONNECT[0]:
            return FAILED
        log(f"{directory.name} 上传失败，{RETRY_DISCONNECT[1]} 秒后重试（第 {disconnects} 次）")
        sleep(RETRY_DISCONNECT[1])


def post_list(slug, names, *, line=None, post=post_one, log=print):
    concert = Concert(slug)
    for name in names:
        directory = concert.song_dir(concert.item(name)).resolve()
        if current_receipt(directory):
            log(f"跳过已有回执 {name}")
            continue
        log(f"开始 {name}")
        outcome = post(directory, line=line)
        if outcome == ACCOUNT_BANNED:
            log(f"账号封禁（137001）{name}，立即熔断停止队列，不重试")
            return False
        if outcome == RATE_LIMITED:
            log(f"限频 {name}，停止队列，不重试；平台恢复后从这首接着投（已投的会自动跳过）")
            return False
        if outcome != OK:
            log(f"失败 {name}，停止队列，需核对回执")
            return False
        log(f"完成 {name}")
    log("队列结束")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("concert")
    parser.add_argument("names", type=Path)
    parser.add_argument("--line")
    args = parser.parse_args()
    names = [n.strip() for n in args.names.read_text().splitlines() if n.strip()]
    sys.exit(0 if post_list(args.concert, names, line=args.line, log=lambda s: print(time.strftime("%H:%M:%S"), s, flush=True)) else 1)


if __name__ == "__main__":
    main()
