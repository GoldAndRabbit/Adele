"""Bind re-rendered songs to the archive they replace. Writes a plan only; nothing is sent to Bilibili.

    python -m post_bili.replace_targets <输出目录> <场次>/<歌曲目录> [<场次>/<歌曲目录> ...]

随后用 `python -m post_bili.replace_video <输出目录>/targets.json --submit --watch` 逐首替换。
可以在重出成品之前或之后运行：
- 成品还没重出（本地成品仍是旧回执对应的版本）：记下当前 products.json，`replace_video` 等它变化后才暂存；
- 成品已经重出：把新版本的身份写进计划，上传前和提交前都核对它没有再变。
旧回执原样备份在 `<输出目录>/receipt-backup/`。
"""
import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from post_bili.receipt import video_identity
from workflow.live.paths import Concert, read_json, write_json


def bind(directory, slug, name, out):
    directory, out = Path(directory), Path(out)
    receipt_path = directory / "post/publish.json"
    receipt = read_json(receipt_path, {})
    if not (receipt.get("bvid") and receipt.get("aid")):
        raise ValueError(f"{slug}/{name} 没有带稿件号的投稿回执，不能绑定替换目标")
    previous = receipt.get("video_identity") or {}
    try:
        current = video_identity(directory)
    except (ValueError, KeyError, OSError):
        current = None   # 成品正在制作，还没有可核对的 ready 版本
    rerendered = bool(current) and current.get("run_id") != previous.get("run_id")
    folder = out / slug / name
    folder.mkdir(parents=True, exist_ok=True)
    (out / "receipt-backup").mkdir(exist_ok=True)
    shutil.copy2(receipt_path, out / "receipt-backup" / f"{slug}__{name}.publish.json")
    target = {"concert": slug, "song": name, "title": name, "bvid": receipt["bvid"], "aid": receipt["aid"],
              "receipt": receipt, "previous_video_identity": previous}
    if rerendered:
        target["video_identity"] = current
    else:
        write_json(folder / "products__products.json", read_json(directory / "products/products.json", {}))
    return target


def build(out, items):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    targets, seen = [], set()
    for item in items:
        slug, _, name = item.partition("/")
        if not name:
            raise ValueError(f"{item} 应写成 <场次>/<歌曲目录>")
        concert = Concert(slug)
        directory = concert.song_dir(concert.item(name))
        if directory.resolve() in seen:
            raise ValueError(f"{item} 重复")
        seen.add(directory.resolve())
        targets.append(bind(directory, slug, name, out))
    if len({t["bvid"] for t in targets}) != len(targets):
        raise ValueError("多首歌指向同一个稿件")
    write_json(out / "targets.json", {"targets": targets})
    return targets


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path)
    parser.add_argument("songs", nargs="+")
    args = parser.parse_args()
    for t in build(args.out, args.songs):
        state = "已重出，绑定新版本" if "video_identity" in t else "等待重出"
        print(f"{t['concert']}/{t['song']}  {t['bvid']}  {state}")


if __name__ == "__main__":
    main()
