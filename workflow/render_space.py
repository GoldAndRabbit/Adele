"""Disk budget for a delivery worker, and the caches it may rebuild when space runs short.

Only caches this project creates and can recreate are cleaned, oldest first and only until the budget is met:
1. verified-source copies of the original on the worker (`render-worker/sources`);
2. orphaned `interpolate-*` work folders. The worker holds the exclusive separator lock while it checks, so any
   other such folder was left by an interrupted run;
3. the original-audio ASR cache (`content-review-audio`), documented as disposable and keyed to the original.
Models, originals, finished products and everything else are never touched.

Separately, `clean_git_leftovers` removes `tmp_pack_*` files that an interrupted `git gc / add` left in this
repository (almost 10 GiB on 2026-11-06). They are always safe to drop once nothing has had them open for a day.
"""
import fcntl
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

GIB = 1024 ** 3
RESERVE = 12 * GIB


def output_budget(policy):
    start, end = policy['slice']
    # Allow 64 Mbit/s per rendition, including audio and container overhead.
    return int((end - start) * 8_000_000 * len(policy['delivery_platforms']))


GIT_LEFTOVER_AGE = 24 * 3600


def clean_git_leftovers(repo, *, now=None, age=GIT_LEFTOVER_AGE):
    """Remove abandoned `tmp_pack_*` files from the repository's object store. Returns the bytes freed."""
    packs = Path(repo) / '.git/objects/pack'
    if not packs.is_dir():
        return 0
    now = time.time() if now is None else now
    freed = 0
    for path in packs.glob('tmp_pack_*'):
        if not path.is_file() or now - path.stat().st_mtime < age:
            continue
        opened = subprocess.run(['lsof', str(path)], capture_output=True, text=True).stdout.strip()
        if opened:   # a running git still holds it
            continue
        size = path.stat().st_size
        path.unlink()
        freed += size
    if freed:
        print(f'已清理仓库里中断的 git 打包残留 {freed/GIB:.2f} GiB', flush=True)
    return freed


def _free(cache):
    return shutil.disk_usage(cache).free


def _remove(path):
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _review_audio(cache):
    """Disposable decoded-original audio, as (oldest first) lists of the files that belong together."""
    root = cache / 'content-review-audio'
    if not root.is_dir():
        return []
    groups = []
    for audio in sorted(root.glob('*.flac'), key=lambda p: p.stat().st_mtime):
        if audio.name.endswith('.pending.flac'):
            continue
        key = audio.stem
        lock = root / (key + '.lock')
        handle = lock.open('a')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)   # someone is decoding or reading it: leave it
        except BlockingIOError:
            handle.close()
            continue
        groups.append((handle, [audio, root / (key + '.json'), lock]))
    return groups


def ensure_space(cache, required, protected, keep=(), repo=None):
    cache = Path(cache)
    if repo is not None and _free(cache) < required:
        clean_git_leftovers(repo)
    before = _free(cache)
    removed = []
    sources = cache / 'render-worker/sources'
    if before < required and sources.is_dir():
        candidates = [p for p in sources.iterdir() if re.fullmatch('[0-9a-f]{64}', p.name)
                      and p.name != protected and not p.is_symlink() and p.is_file()]
        for path in sorted(candidates, key=lambda p: p.stat().st_mtime):
            if _free(cache) >= required:
                break
            path.unlink()
            removed.append(path.name[:12])
    if _free(cache) < required:
        keep = {Path(k).resolve() for k in keep}
        orphans = [p for p in cache.glob('interpolate-*') if p.is_dir() and not p.is_symlink()
                   and p.resolve() not in keep]
        for path in sorted(orphans, key=lambda p: p.stat().st_mtime):
            if _free(cache) >= required:
                break
            _remove(path)
            removed.append(path.name)
    if _free(cache) < required:
        for handle, files in _review_audio(cache):
            try:
                if _free(cache) < required:
                    for path in files:
                        _remove(path)
                    removed.append(files[0].name)
            finally:
                handle.close()
    free = _free(cache)
    print(f'内置盘预检：需要 {required/GIB:.2f} GiB，可用 {free/GIB:.2f} GiB'
          + (f'；已清理可重建缓存 {len(removed)} 项' if removed else ''), flush=True)
    if free < required:
        raise RuntimeError(f'清理可重建缓存后仍缺 {(required-free)/GIB:.2f} GiB')


if __name__ == '__main__':
    ensure_space(Path.home()/'Library/Caches/adele', int(sys.argv[1]), sys.argv[2])
