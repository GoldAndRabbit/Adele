"""Disk budget for a delivery worker and its verified-source cache."""
from pathlib import Path
import re
import shutil
import sys

GIB = 1024 ** 3
RESERVE = 12 * GIB


def output_budget(policy):
    start, end = policy['slice']
    # Allow 64 Mbit/s per rendition, including audio and container overhead.
    return int((end - start) * 8_000_000 * len(policy['delivery_platforms']))


def ensure_space(cache, required, protected):
    before = shutil.disk_usage(cache).free
    sources = cache / 'render-worker/sources'
    if before < required and sources.is_dir():
        candidates = [p for p in sources.iterdir() if re.fullmatch('[0-9a-f]{64}', p.name)
                      and p.name != protected and not p.is_symlink() and p.is_file()]
        for path in sorted(candidates, key=lambda p: p.stat().st_mtime):
            if shutil.disk_usage(cache).free >= required:
                break
            path.unlink()
    free = shutil.disk_usage(cache).free
    print(f'内置盘预检：需要 {required/GIB:.2f} GiB，可用 {free/GIB:.2f} GiB', flush=True)
    if free < required:
        raise RuntimeError(f'清理可重建源缓存后仍缺 {(required-free)/GIB:.2f} GiB')


if __name__ == '__main__':
    ensure_space(Path.home()/'Library/Caches/adele', int(sys.argv[1]), sys.argv[2])
