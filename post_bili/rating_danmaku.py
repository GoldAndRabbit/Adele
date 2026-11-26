"""Freeze the latest Bilibili song receipts and track rating-danmaku readbacks."""
import argparse
from datetime import datetime
import fcntl
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import random
import re
from secrets import token_urlsafe
import sys
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from workflow.live.paths import POSTS, read_json, write_json


TITLE = "艺术氛围设计"
MIN_START = 15
MAX_START = 45
BVID = re.compile(r"BV[0-9A-Za-z]{10}")
COMPLETE = {"verified", "already_present"}
RETRYABLE = {"not_playable", "too_short", "existing_rating", "other_rating"}
PENDING = "pending_verification"
SHANGHAI = ZoneInfo("Asia/Shanghai")


def now():
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def latest_receipts(posts, count):
    paths = list(posts.glob("*/post/publish.json"))
    paths.extend(posts.glob("*/*/post/publish.json"))
    records = {}
    for path in paths:
        receipt = read_json(path, {})
        bvid = receipt.get("bvid") or ""
        submitted = receipt.get("submitted_at")
        if not BVID.fullmatch(bvid) or not submitted:
            continue
        date = datetime.fromisoformat(submitted)
        if date.tzinfo is None:
            date = date.replace(tzinfo=SHANGHAI)
        row = {
            "bvid": bvid,
            "title": receipt.get("title", ""),
            "submitted_at": date.astimezone(SHANGHAI).isoformat(),
            "song": str(path.parent.parent.relative_to(posts)),
        }
        if bvid not in records or row["submitted_at"] < records[bvid]["submitted_at"]:
            records[bvid] = row
    ordered = sorted(records.values(), key=lambda row: (row["submitted_at"], row["bvid"]), reverse=True)
    if len(ordered) < count:
        raise ValueError(f"歌曲投稿回执只有 {len(ordered)} 条，无法生成 {count} 首计划")
    return ordered[:count]


def create_plan(posts, count):
    rows = latest_receipts(posts, count)
    for row in rows:
        row["start"] = random.randint(MIN_START, MAX_START)
    return {"created_at": now(), "title": TITLE, "type": "heart", "records": rows, "results": {}}


def record_results(plan, results):
    candidates = {row["bvid"]: row for row in plan["records"]}
    for result in results:
        bvid = result["bvid"]
        if bvid not in candidates:
            raise ValueError(f"{bvid} 不在本次计划中")
        status = result["status"]
        if status not in COMPLETE | RETRYABLE | {PENDING}:
            raise ValueError(f"{bvid} 的处理状态未知")
        if status in COMPLETE | {PENDING} and not (
                type(result.get("start")) is int and MIN_START <= result["start"] <= MAX_START
                and result.get("type") == "heart" and result.get("title") == TITLE
                and str(result.get("cid", "")).isdigit()):
            raise ValueError(f"{bvid} 缺少稿件分 P、起点或爱心样式记录")
        previous = plan["results"].get(bvid, {})
        if previous.get("status") in COMPLETE | {PENDING} and status not in COMPLETE:
            continue
        if previous.get("status") == PENDING and any(result[key] != previous[key] for key in ("cid", "start")):
            raise ValueError(f"{bvid} 的回读结果与待核验提交不一致")
        if previous.get("status") not in COMPLETE:
            plan["results"][bvid] = {**result, "checked_at": now()}


def serve_progress(path):
    """Move queue rows and checkpoints between cua_repl and the local plan."""
    if not path.is_file():
        raise FileNotFoundError(path)
    endpoint = "/" + token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, ack=None):
            plan = read_json(path)
            queue = [{"bvid": row["bvid"], "start": row["start"],
                      "result": plan["results"].get(row["bvid"])}
                     for row in plan["records"]]
            body = (
                '<!doctype html><meta charset="utf-8"><title>B 站评分弹幕进度</title>'
                '<form method="post"><label for="result">本次回读结果</label>'
                '<textarea id="result" name="result" required></textarea>'
                '<button type="submit">记录结果</button></form>'
                '<pre id="ack">' + escape(json.dumps(ack, ensure_ascii=False)) + '</pre>'
                '<details><summary>批次</summary><pre id="queue">'
                + escape(json.dumps(queue, ensure_ascii=False)) + '</pre></details>'
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; form-action 'self'")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == endpoint:
                self.respond()
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != endpoint or self.headers.get("Origin") != origin:
                self.send_error(403)
                return
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 8192:
                    raise ValueError("结果大小不符合预期")
                result = json.loads(parse_qs(self.rfile.read(size).decode())["result"][0])
                with path.with_suffix(".lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    plan = read_json(path)
                    record_results(plan, [result])
                    write_json(path, plan)
                    ack = plan["results"][result["bvid"]]
            except (KeyError, TypeError, ValueError):
                self.send_error(400)
                return
            self.respond(ack)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        print(origin + endpoint, flush=True)
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    plan_parser = commands.add_parser("plan")
    plan_parser.add_argument("--count", type=int, default=380)
    next_parser = commands.add_parser("next")
    next_parser.add_argument("--limit", type=int, default=10)
    mode = next_parser.add_mutually_exclusive_group()
    mode.add_argument("--retry", action="store_true")
    mode.add_argument("--verify-only", action="store_true")
    commands.add_parser("record", help="Read a JSON array of browser results from stdin")
    commands.add_parser("serve", help="Connect the local progress file to cua_repl")
    args = parser.parse_args()
    if getattr(args, "count", 1) < 1 or getattr(args, "limit", 1) < 1:
        parser.error("数量必须为正整数")
    if args.command == "plan":
        args.plan.parent.mkdir(parents=True, exist_ok=True)
    if args.command == "serve":
        serve_progress(args.plan)
        return
    with args.plan.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        plan = read_json(args.plan)
        if args.command == "plan":
            if plan is None:
                plan = create_plan(POSTS, args.count)
                write_json(args.plan, plan)
            elif len(plan["records"]) != args.count:
                parser.error("现有计划数量不同")
            print(len(plan["records"]))
        elif plan is None:
            parser.error("指定的计划不存在")
        elif args.command == "record":
            record_results(plan, json.load(sys.stdin))
            write_json(args.plan, plan)
        else:
            results = plan["results"]
            if args.verify_only:
                rows = [result for result in results.values() if result["status"] == PENDING]
            else:
                rows = [row for row in plan["records"] if row["bvid"] not in results]
                if args.retry:
                    rows.extend(row for row in plan["records"]
                                if results.get(row["bvid"], {}).get("status") in RETRYABLE)
            print(json.dumps(rows[:args.limit], ensure_ascii=False))


if __name__ == "__main__":
    main()
