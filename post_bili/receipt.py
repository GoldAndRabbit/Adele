"""Bind publication receipts to the rendered video, independently of its title."""
import hashlib
from pathlib import Path

from workflow.live.paths import read_json, write_json

ROOT = Path(__file__).resolve().parents[1]


def resolved_video(value):
    path = Path(value)
    return (path if path.is_absolute() else ROOT / path).resolve()


def video_identity(song, video=None):
    song = Path(song)
    page = read_json(song / "post/bili_upload.json", {})
    path = resolved_video(video or page["视频文件"])
    manifest = read_json(song / "products/products.json", {})
    ready = [r for r in manifest.get("items", [])
             if r.get("platform") == "bilibili" and r.get("status") == "ready"]
    if ready:
        if len(ready) != 1 or (song / "products" / ready[0]["file"]).resolve() != path:
            raise ValueError(f"{song.name} 投稿文件与当前成品版本不一致")
    stat = path.stat()
    return {"path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            "run_id": manifest.get("run_id"),
            "sha256": ready[0].get("sha256") if ready else None}


def receipt_matches(song, receipt):
    if not receipt or not (receipt.get("bvid") or receipt.get("aid")):
        return False
    current = video_identity(song)
    recorded = receipt.get("video_identity")
    if recorded:
        return recorded == current
    # Older receipts can be migrated only when their actual video path matches.
    # A title-based recovery fabricated the path from today's page; it needs
    # independent creation-time evidence before it can be trusted.
    if receipt.get("recovered_from_platform") and not receipt.get("recovery_evidence"):
        return False
    return bool(receipt.get("video") and resolved_video(receipt["video"]) == Path(current["path"]))


def current_receipt(song):
    receipt = read_json(Path(song) / "post/publish.json", {})
    return receipt if receipt_matches(song, receipt) else None


def save_new_receipt(song, receipt):
    """Save an acknowledged submission, IMMEDIATELY join its Bilibili collection as Step #1,
    and then hand its identity to the interactive danmaku queue."""
    from post_bili.rating_danmaku_queue import enqueue, wake

    # Step 0: Persist the real Bilibili receipt first so it can never be lost.
    write_json(Path(song) / "post/publish.json", receipt)

    # Step 1 (mandatory first post-receipt step): Join Bilibili collection immediately!
    # (Skip during isolated unit tests with synthetic/non-workspace song paths.)
    try:
        song_res = Path(song).resolve()
        if receipt.get("aid") and not str(song_res).startswith(("/tmp", "/private/tmp", "/var/folders")):
            from post_bili.rebuild_collections import assign_receipt_to_collection
            assign_receipt_to_collection(song_res, receipt)
    except Exception as exc:
        print(f"即时加入合集异常（已入待补队）：{exc}", flush=True)

    # Step 2: Hand off to interactive danmaku / pinned comment queue.
    queued = False
    try:
        enqueue(receipt, song=song)
        queued = True
    except (OSError, ValueError):
        print("互动弹幕入队失败，投稿回执继续保存", flush=True)
    if queued:
        try:
            wake()
        except OSError:
            print("互动弹幕任务已保存，后台执行器启动失败", flush=True)


def archive_stale_receipt(song):
    path = Path(song) / "post/publish.json"
    if not path.exists() or current_receipt(song):
        return
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    history = path.parent / "publish-history"
    history.mkdir(exist_ok=True)
    target = history / f"stale-{digest}.json"
    if target.exists() and target.read_bytes() != path.read_bytes():
        raise ValueError("历史投稿回执备份冲突")
    path.replace(target)
