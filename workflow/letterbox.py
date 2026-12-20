# -*- coding: utf-8 -*-
"""画面上下 / 左右的黑边（宽银幕演唱会：4K 画面里实际内容只有 3840×1600，上下各 280 黑边）。

左上角 logo、歌曲中间的水印都要放在画面内容里，不放在黑边上。
结果是内容区域占整个画面的比例 {"x", "y", "w", "h"}（和分辨率无关：预览 720p、成品 4K 都能用），
缓存在歌曲目录的 content_box.json。

    .venv/bin/python workflow/letterbox.py posts/dualipa_mexico2025/11_electricity
"""

import json
import os
import shutil
import re
import subprocess
import sys
from pathlib import Path

FULL = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
SAMPLES = 6        # 歌曲里均匀取几段，每段 10 s
MIN_BAR = 0.02     # 黑边小于画面 2% 当作没有（压缩噪声、片源本身的细边）


def _media_tool(name):
    search = os.pathsep.join((os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin"))
    path = shutil.which(name, path=search)
    if not path:
        raise FileNotFoundError(f"找不到媒体工具 {name}")
    return path


def _duration(video):
    out = subprocess.run([_media_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
                         capture_output=True, text=True).stdout.strip()
    return float(out or 0)


# cropdetect 前先转成 8-bit 灰度：它对 10-bit HDR（yuv420p10le、PQ）的亮度阈值判断失灵，
# 温哥华 / 洛杉矶《The Eras Tour》电影原片上下各约 9.6% 的纯黑边被报成整幅 3840×2160，
# 同一段先转 8-bit 灰度后得到 3840×1744 偏移 208。8-bit 片源转灰度不改变结果。
CROP_FILTER = "fps=2,format=gray,cropdetect=limit=24:round=2:reset=0"
FULLFRAME_SHARE = 0.5   # 整首超过这个比例的检测结果是满屏，才认为这首本身没有黑边


def _stable_bar(values, *, tol=4):
    """Consistent bar thickness when >= half of segments agree within tol px; else min(values)."""
    if not values:
        return 0
    need = max(3, (len(values) + 1) // 2)
    best = None
    for v in sorted(set(values)):
        cluster = [x for x in values if abs(x - v) <= tol]
        if len(cluster) >= need:
            cand = (len(cluster), -v, sorted(cluster)[len(cluster) // 2])
            if best is None or cand > best:
                best = cand
    return best[2] if best is not None else min(values)


def detect(video, t0=None, t1=None, *, independent_edges=False):
    """ffmpeg cropdetect：每段取最后稳定的结果，几段取并集（某段画面暗，cropdetect 会多裁，取最大的内容区域）。
    t0 / t1：只看这一段（整场演唱会里的一首）。"""
    t0 = t0 or 0.0
    dur = (t1 if t1 is not None else _duration(video)) - t0
    raw_size = subprocess.run([_media_tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                               "-of", "csv=p=0", str(video)], capture_output=True, text=True).stdout
    size = next((ln.strip().split(",") for ln in raw_size.splitlines() if "," in ln), [])
    W, H = int(size[0]), int(size[1])
    segments = []
    for k in range(SAMPLES):
        t = t0 + dur * (k + 0.5) / SAMPLES
        err = subprocess.run([_media_tool("ffmpeg"), "-hide_banner", "-ss", f"{max(0, t - 5):.2f}", "-i", str(video), "-t", "10",
                              "-vf", CROP_FILTER, "-f", "null", "-"],
                             capture_output=True, text=True, check=True).stderr
        found = []
        for w, h, x, y in (tuple(map(int, g)) for g in re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", err)):
            if w > 0 and h > 0 and x + w <= W and y + h <= H:
                found.append((x, y, x + w, y + h))
        segments.append(found)
    # 片尾淡出 / 字卡会让某一段的最后几帧变成满屏（Heartless 最后一段 11 个结果是满屏、前 8 个是 y=60 的黑边），
    # 只取「最后一个结果」就把整首判成没有黑边。满屏只占少数时按淡入淡出处理；占多数才是这首真的没有黑边。
    results = [b for s in segments for b in s]
    barred = bool(results) and sum(b == (0, 0, W, H) for b in results) / len(results) < FULLFRAME_SHARE
    if barred:
        segments = [[b for b in s if b != (0, 0, W, H)] or s for s in segments]
    boxes = [s[-1] for s in segments if s]
    if not boxes:
        return dict(FULL)
    if independent_edges:
        x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
        left, right, top, bottom = [
            pixels / size if pixels >= 2 and len(boxes) >= 2 else 0.0
            for pixels, size in ((x0, W), (W - x1, W), (y0, H), (H - y1, H))
        ]
        return {"x": left, "y": top, "w": 1 - left - right, "h": 1 - top - bottom}
    # 很窄的边当作没有；上下 / 左右按对称处理（片源黑边都是居中的）。
    # 当多数片段稳定检出同一黑边时，少数片段里的片尾字幕/复古画中画/压缩抖动不应把黑边厚度拉小。
    if barred:
        top_px = min(_stable_bar([b[1] for b in boxes]), _stable_bar([H - b[3] for b in boxes]))
        side_px = min(_stable_bar([b[0] for b in boxes]), _stable_bar([W - b[2] for b in boxes]))
    else:
        x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
        top_px = min(y0, H - y1)
        side_px = min(x0, W - x1)
    top = top_px / H
    side = side_px / W
    top = top if top >= MIN_BAR else 0.0
    side = side if side >= MIN_BAR else 0.0
    return {"x": round(side, 4), "y": round(top, 4), "w": round(1 - 2 * side, 4), "h": round(1 - 2 * top, 4)}


def content_box(d):
    """歌曲目录的内容区域（有缓存读缓存）。视频用 preview.mp4，没有就 source.mp4；都没有当作没黑边。"""
    d = Path(d)
    f = d / "content_box.json"
    if f.exists():
        return json.loads(f.read_text())
    video = next((d / n for n in ("preview.mp4", "source.mp4") if (d / n).exists()), None)
    if video is None:
        return dict(FULL)
    box = detect(video)
    f.write_text(json.dumps(box) + "\n")
    return box


def logo_corner(d):
    """左上角固定 logo 放哪个角：演唱会的 concert.json 里 "logo_corner": "right" 时放画面内容的右上角
    （片源左上角已经有转播方 / 舞台的台标，要避开），默认 "left"。单曲在 post/<名>.json 里写 logo_corner。"""
    root = Path(__file__).resolve().parents[1]
    d = Path(d)
    own = d / "post" / f"{d.name}.json"   # 单曲：投稿信息里写 "logo_corner": "right"（BBC 现场左上角有台标）
    if own.exists() and json.loads(own.read_text()).get("logo_corner"):
        return json.loads(own.read_text())["logo_corner"]
    f = root / "concerts" / d.resolve().parent.name / "concert.json"
    return (json.loads(f.read_text()).get("logo_corner") if f.exists() else None) or "left"


if __name__ == "__main__":
    for p in sys.argv[1:]:
        (Path(p) / "content_box.json").unlink(missing_ok=True)
        print(p, content_box(p))
