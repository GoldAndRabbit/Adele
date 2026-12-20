#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
封面候选：从视频里挑清晰的画面，统一打上 朝阳Adele logo + 4K/60FPS 徽章 + 标题 + 副标题（+ 右上角额外 logo），
输出多张候选封面和一张对比总图。

python workflow/make_cover.py --name sobaniirune --title "そばにいるね" \
    --subtitle "青山テルマ feat. SoulJa · 中日字幕"
# 已选好时间点:   --at 65.2 --at 130
# 右上角加队徽:   --extra-logo assets/crests/fc_bayern.png（和左边 logo + 4K 徽章严格等高、上下沿对齐）
产物: posts/<name>/post/cover/cover_XX.jpg（16:9，1920x1080）、cover_XX_4x3.jpg（4:3，1440x1080）、
      candidates.jpg / candidates_4x3.jpg（编号总图）
"""

import argparse
import json
import math
import re
import subprocess
import threading
from functools import lru_cache
import regex
from pathlib import Path

import numpy as np
if __package__:
    from .templates import COVER_CREDIT_SAFE_BOTTOM, COVER_CREDIT_SHIFTS, cover_credit_font_size
else:
    from templates import COVER_CREDIT_SAFE_BOTTOM, COVER_CREDIT_SHIFTS, cover_credit_font_size
from PIL import Image, ImageDraw, ImageFilter, ImageFont

if __package__:
    from .cover_brand import BRAND_X, BRAND_Y, BRAND_GAP, BADGE_WIDTH_FRACTION, landscape_logo_width, portrait_logo_width
else:
    from cover_brand import BRAND_X, BRAND_Y, BRAND_GAP, BADGE_WIDTH_FRACTION, landscape_logo_width, portrait_logo_width

ROOT = Path(__file__).resolve().parent.parent
W, H = 1920, 1080
TEXT_Y = 0.82  # 副标题基线最低位置（占画面高度），所有景别统一；文字块矮时在徽章底边 ~ 这条线之间居中。B 站底部约 16% 会盖播放量/时长，不要超过 0.84

FONTS = {
    "cjk_sc": ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
    "cjk_ko": ("/System/Library/Fonts/AppleSDGothicNeo.ttc", 16),            # Apple SD Gothic Neo Heavy
    "sans": ("/System/Library/Fonts/Avenir Next.ttc", 8),                    # Avenir Next Heavy
    "gill": ("/System/Library/Fonts/Supplemental/GillSans.ttc", 1),          # Gill Sans Bold（Bzrp 那种）
    "serif": ("/System/Library/Fonts/Supplemental/Georgia Bold.ttf", 0),     # 衬线（Man of the Year 那种）
    "cjk": ("/System/Library/Fonts/ヒラギノ角ゴシック W8.ttc", 0),            # 默认标题字体（中日英通用）
    "sub": ("/System/Library/Fonts/Supplemental/Songti.ttc", 0),             # 宋体 Black，副标题
    "sub_bold": ("/System/Library/Fonts/Supplemental/Songti.ttc", 1),         # 宋体 Bold，补 Black 缺字
    "badge": ("/System/Library/Fonts/Avenir Next.ttc", 8),
}
CJK_RE = re.compile(r"[぀-ヿ㐀-鿿]")


def font(key, size):
    path, idx = FONTS[key]
    return ImageFont.truetype(path, size, index=idx)


def cover_title_font_key(text, preferred="cjk"):
    if regex.search(r"\p{Script=Hangul}", text):
        return "cjk_ko"
    if preferred == "cjk":
        probe = font("cjk", 64)
        missing = bytes(probe.getmask(chr(0x10FFFF)))
        runs = (cluster for cluster in regex.findall(r"\X", text) if not _EMOJI.search(cluster))
        if any(not char.isspace() and bytes(probe.getmask(char)) == missing for run in runs for char in run):
            return "cjk_sc"
    return preferred


# ---------------------------------------------------------------- 选帧

def duration(video):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(video)], capture_output=True, text=True, check=True)
    return float(json.loads(out.stdout)["format"]["duration"])


CROP_BOTTOM = 0.0  # 先裁掉画面底部这一比例（去掉搬运视频烧进去的字幕），再放大补满（会放大画面、人脸下移）
MASK_BOTTOM = 0.0  # 不裁切，把底部这一比例的条带模糊+压暗（盖住烧录字幕，保持原构图，人脸更靠上）
CONTENT = None     # 宽银幕片源上下的黑边：取帧时先裁到画面内容里居中的 16:9（ffmpeg crop 滤镜，main 里按 letterbox 检测）


def _pre():
    """取帧前的裁切滤镜（带结尾逗号）：先去黑边，再裁底部烧录字幕。"""
    parts = ([CONTENT] if CONTENT else []) + ([f"crop=iw:ih*{1 - CROP_BOTTOM:.3f}:0:0"] if CROP_BOTTOM > 0 else [])
    return "".join(x + "," for x in parts)


def content_crop(video, t0=None, t1=None):
    """画面有黑边时返回裁切滤镜：内容区域里居中的 16:9（宽银幕裁左右、竖屏 / 4:3 裁上下），封面铺满不留黑边；没有黑边返回 None。"""
    from letterbox import detect
    box = detect(video, t0, t1)
    if box["h"] >= 0.999 and box["w"] >= 0.999:
        return None
    vw, vh = video_size_raw(video)
    cx, cy, cw, ch = box["x"] * vw, box["y"] * vh, box["w"] * vw, box["h"] * vh
    w, h = min(cw, ch * W / H), min(ch, cw * H / W)
    x, y = cx + (cw - w) / 2, cy + (ch - h) / 2
    ev = lambda v: int(v) // 2 * 2
    return f"crop={ev(w)}:{ev(h)}:{ev(x)}:{ev(y)}"


def mask_bottom(img, frac):
    """底部条带重度模糊并压暗，上沿羽化过渡。"""
    if frac <= 0:
        return img
    w, h = img.size
    top = int(h * (1 - frac))
    feather = int(h * 0.06)
    blurred = img.filter(ImageFilter.GaussianBlur(28))
    blurred = Image.blend(blurred, Image.new("RGB", img.size, (0, 0, 0)), 0.55)
    mask = Image.new("L", img.size, 0)
    md = ImageDraw.Draw(mask)
    for y in range(max(0, top - feather), h):
        md.line([(0, y), (w, y)], fill=255 if y >= top else int(255 * (y - (top - feather)) / feather))
    return Image.composite(blurred, img, mask)


def grab(video, t):
    pre = _pre()
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
         "-vf", f"{pre}scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True).stdout
    return mask_bottom(Image.frombytes("RGB", (W, H), raw), MASK_BOTTOM)


def has_burned_sub(video, t):
    """画面底部中间有没有烧录字幕（搬运视频常见的黑底白字条）：同时有较多纯白和纯黑像素。"""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                          "-vf", f"{CONTENT + ',' if CONTENT else ''}scale=640:360", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True, check=True).stdout
    g = np.frombuffer(raw, np.uint8).reshape(360, 640)
    band = g[int(360 * 0.88):int(360 * 0.97), int(640 * 0.10):int(640 * 0.90)].astype(int)
    # 字幕底框：连续若干列大部分像素接近纯黑；框里有白字。短句的小框也要能认出来
    long_line = (band > 215).mean() > 0.01 and (band < 25).mean() > 0.15
    dark_cols = (band < 30).mean(axis=0) > 0.35
    best, run = 0, 0
    for d in dark_cols:
        run = run + 1 if d else 0
        best = max(best, run)
    short_line = best > band.shape[1] * 0.04 and (band > 200).mean() > 0.003
    return long_line or short_line


def clean_time(video, t, span=2.0, step=0.25):
    """在 t 前后 span 秒内找离 t 最近、底部没有烧录字幕的时刻（两句歌词之间的空档）。"""
    offsets = sorted(np.arange(-span, span + 1e-6, step), key=abs)
    for d in offsets:
        if t + d >= 0 and not has_burned_sub(video, t + d):
            if abs(d) > 1e-6:
                print(f"  {t:.1f}s 有烧录字幕，改用 {t + d:.2f}s")
            return round(t + d, 2)
    print(f"  {t:.1f}s 前后 {span}s 内都有字幕，保留原时间点（可配合 --mask-bottom）")
    return t


INPAINT_SUBS = False  # 只把烧录字幕的黑底白字框抹掉（OpenCV inpaint），画面其他地方不动
INPAINT_CORNERS = False  # 转播两角的歌名 / 台标：只修补文字笔画（inpaint_corners）；有推广横幅的帧挑帧时跳过
STATIC_MASK = None       # 固定台标的位置（static_logo_mask，--inpaint-static）：取帧后先修补掉
PROMO_MASK = 0.17  # 已经选上的帧有推广横幅（--regrab 时）：退回整条模糊压暗


def inpaint_subs(img):
    """抹掉底部居中的烧录字幕：按“纯白、低饱和、横向连成一行”的文字定位，外扩一圈盖住黑底框，
    再用周围画面修补（OpenCV inpaint）。背景本来就暗时黑框和背景连成一片，所以按文字找而不是按黑框找。"""
    import cv2

    arr = np.asarray(img.convert("RGB"))
    h, w = arr.shape[:2]
    y0, y1 = int(h * 0.88), int(h * 0.985)
    hsv = cv2.cvtColor(arr[y0:y1], cv2.COLOR_RGB2HSV)
    text = ((hsv[..., 2] > 200) & (hsv[..., 1] < 60)).astype(np.uint8) * 255
    text = cv2.dilate(text, np.ones((9, 45), np.uint8))  # 把一行字连成一块
    n, _, stats, _ = cv2.connectedComponentsWithStats(text)
    boxes = []
    for i in range(1, n):
        x, y, bw, bh, _ = stats[i]
        cx = x + bw / 2
        if bw > w * 0.08 and h * 0.025 < bh < h * 0.11 and w * 0.2 < cx < w * 0.8:
            boxes.append((x, y + y0, bw, bh))
    if not boxes:
        return img
    mask = np.zeros((h, w), np.uint8)
    pad = int(h * 0.026)
    for x, y, bw, bh in boxes:
        mask[max(0, y - pad):min(h, y + bh + pad), max(0, x - pad):min(w, x + bw + pad)] = 255
    out = cv2.inpaint(arr, mask, 11, cv2.INPAINT_TELEA)
    print(f"  抹掉烧录字幕 {len(boxes)} 处")
    return Image.fromarray(out)


def has_promo(img):
    """转播左下角的推广横幅（二维码 + 彩色底框）：看二维码那一小块——大半纯白、又夹着黑色码点。这种修补不了，挑帧时跳过。
    （按整片亮色判断会把纯红背景、亮色舞台地面误判成横幅）"""
    import cv2
    arr = np.asarray(img.convert("RGB"))
    h, w = arr.shape[:2]
    hsv = cv2.cvtColor(arr[int(h * 0.835):int(h * 0.92), int(w * 0.05):int(w * 0.115)], cv2.COLOR_RGB2HSV)
    white = ((hsv[..., 2] > 200) & (hsv[..., 1] < 60)).mean()
    return white > 0.3 and (hsv[..., 2] < 60).mean() > 0.08


def inpaint_corners(img):
    """抹掉转播左下角的歌名 / LIVE FROM MADRID 和右下角的台标：只修补白色文字笔画（外扩几像素），
    不像 mask_bottom 那样整条模糊压暗（纯色背景上压暗的一条很显眼）。"""
    import cv2
    arr = np.asarray(img.convert("RGB"))
    h, w = arr.shape[:2]
    y0, y1 = int(h * 0.86), int(h * 0.985)
    hsv = cv2.cvtColor(arr[y0:y1], cv2.COLOR_RGB2HSV)
    text = ((hsv[..., 2] > 190) & (hsv[..., 1] < 70)).astype(np.uint8)
    text[:, int(w * 0.30):int(w * 0.78)] = 0   # 只管两角
    mask = np.zeros((h, w), np.uint8)
    k = max(3, int(h * 0.008)) | 1
    mask[y0:y1] = cv2.dilate(text * 255, np.ones((k, k), np.uint8), iterations=2)
    if not mask.any():
        return img
    return Image.fromarray(cv2.inpaint(arr, mask, int(h * 0.012), cv2.INPAINT_TELEA))


def static_logo_mask(video, n=48):
    """频道台标（FC BAYERN.TV、FCB.tv 这类）在整个视频里位置固定、颜色不变，画面却一直在变：
    均匀抽 n 帧，各帧几乎一样（标准差小）又偏亮、偏灰白的像素是实心台标；半透明的台标像素会跟着画面变，
    但文字轮廓的边缘每帧都在同一处（≥ 60% 的帧是边缘），边缘附近偏亮的像素也算。只看画面四个角（上下各 22%、左右各 32%）。
    返回原始分辨率的 0/255 掩码（台标整块的外框），没有就 None。"""
    import cv2
    import tempfile
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
                               capture_output=True, text=True).stdout.strip() or 0)
    if dur <= 0:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"fps={n / dur:.5f}", "-frames:v", str(n),
                        str(Path(tmp) / "%03d.png")], check=True)
        frames = [cv2.imread(str(f)) for f in sorted(Path(tmp).glob("*.png"))]
    if len(frames) < 8:
        return None
    stack = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32) for f in frames])
    sat = np.median(np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2HSV)[..., 1] for f in frames]), axis=0)
    std, med = stack.std(axis=0), np.median(stack, axis=0)
    solid = (std < 18) & (med > 130) & (sat < 70)   # 实心白字：各帧几乎不变
    # 半透明的台标压在变化的画面上，像素会跟着变，但文字轮廓的边缘每帧都在同一个地方
    edges = np.mean([cv2.Canny(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), 40, 120) > 0 for f in frames], axis=0)
    ring = cv2.dilate((edges > 0.6).astype(np.uint8), np.ones((5, 5), np.uint8))
    m = (solid | ((ring > 0) & (med > 90) & (sat < 90))).astype(np.uint8)
    h, w = m.shape
    corner = np.zeros_like(m)
    for ys in (slice(0, int(h * 0.22)), slice(int(h * 0.78), h)):
        for xs in (slice(0, int(w * 0.32)), slice(int(w * 0.68), w)):
            corner[ys, xs] = 1
    m = cv2.morphologyEx(m * corner, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))   # 去掉零星噪点
    if m.sum() < h * w * 0.0003:
        return None
    # 只修笔画会留残字（台标在几种样式间切换、笔画只检测到边缘：智利 Lollapalooza 的 BANCO DE CHILE STAGE）：
    # 相邻笔画连成一块，整块的外框（四周再留 1.5%）都修补掉
    k = max(3, int(h * 0.03)) | 1
    blobs = cv2.dilate(m, np.ones((k, k), np.uint8))
    n_lab, lab, stats, _ = cv2.connectedComponentsWithStats(blobs)
    out, pad = np.zeros_like(m), int(h * 0.015)
    for i in range(1, n_lab):
        x, y, bw, bh, area = stats[i]
        if m[lab == i].sum() < h * w * 0.0001:   # 零星的一小块，不是台标
            continue
        out[max(0, y - pad):y + bh + pad, max(0, x - pad):x + bw + pad] = 255
    return out if out.any() else None


def grab_hd(video, t, work, box=None):
    """高清取帧：按原始分辨率截帧（含 crop-bottom）→ 不够 1080 行才 Real-ESRGAN x4 → Lanczos 缩到封面尺寸并居中裁切。
    1080p 素材裁掉底部字幕后只剩 ~930 行，直接拉伸会糊。本来就够 1080 行的只做一次轻量锐化：
    x4 放大到 8K 再缩回 1080 每帧 ~26 s，效果只相当于去噪 + 锐化。
    box = 重新取景的裁切框（reframe_box，占片源的比例），在修补角标之后裁。"""
    pre = _pre().rstrip(",") or "null"
    tmp = work / "_grab.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                    "-vf", pre, str(tmp)], check=True)
    img = Image.open(tmp).convert("RGB")
    tmp.unlink()
    if INPAINT_SUBS:
        img = inpaint_subs(img)
    if STATIC_MASK is not None and STATIC_MASK.shape[:2] == (img.height, img.width):
        import cv2
        img = Image.fromarray(cv2.inpaint(np.asarray(img), STATIC_MASK, max(3, int(img.height * 0.012)), cv2.INPAINT_TELEA))
    mask = MASK_BOTTOM
    if INPAINT_CORNERS:
        if has_promo(img):
            mask = max(mask, PROMO_MASK)
        else:
            img = inpaint_corners(img)
    if box:
        l, t_, bw, bh = box
        img = img.crop((round(l * img.width), round(t_ * img.height), round((l + bw) * img.width), round((t_ + bh) * img.height)))
    sharpen = img.height >= H
    if not sharpen:
        img = upscale(img, work, force=True)
    scale = max(W / img.width, H / img.height)
    img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    x, y = (img.width - W) // 2, (img.height - H) // 2
    img = img.crop((x, y, x + W, y + H))
    if sharpen:
        img = img.filter(ImageFilter.UnsharpMask(radius=1.5, percent=60, threshold=2))
    return mask_bottom(img, mask)


# ---------------------------------------------------------------- 按正脸挑帧

YUNET = ROOT / "models" / "yunet" / "face_detection_yunet_2023mar.onnx"
# 脸部清晰度 = 960 宽画面上脸部的拉普拉斯方差 × 脸高占比（大脸皮肤平滑、方差天然低，乘上脸高才和小脸可比）；
# < 本景别第 75 百分位 × BLUR_REL，或 < BLUR_FLOOR，算糊（Lose Yourself：糊的 3.9~5.5，清楚的 6~17；候选里糊的多，p75 只有 ~8）
BLUR_REL, BLUR_RELAX, BLUR_FLOOR = 0.7, 0.55, 3.0  # 先只用 >= 0.7 × p75 的；不够再放宽到 0.55 × p75（再低 Lose Yourself 178s 那种糊的就回来了）
SHOTS = [  # (类别, 中文名, 脸高/画面高 下限, 上限)；标题高度各景别统一（以前按景别抬高，半身 / 全身会压到左上的 4K 徽章）
    ("closeup", "正脸特写", 0.22, 1.00),
    ("half", "正脸半身", 0.09, 0.22),
    ("full", "正脸全身", 0.035, 0.09),
]


SFACE = ROOT / "models" / "yunet" / "face_recognition_sface_2021dec.onnx"


def frontality(f):
    """按五点关键点判断朝向：2 = 正脸（两眼基本水平、鼻子在两眼中间），1 = 接近正脸（3/4 侧脸），0 = 侧脸/歪头。"""
    rex, rey, lex, ley, nx, ny = f[4:10]
    eye_d = abs(lex - rex)
    if eye_d < 1:
        return 0
    tilt, mid = abs(ley - rey) / eye_d, (nx - min(rex, lex)) / eye_d
    if tilt < 0.15 and 0.3 < mid < 0.7:
        return 2
    return 1 if tilt < 0.3 and -0.8 < mid < 1.8 else 0


def frontal_faces(det, img, level=2):
    """YuNet 检测，留下朝向 >= level 的脸（见 frontality）。返回 (脸列表, 检测到的人脸总数, BGR 图)。"""
    a = np.asarray(img.convert("RGB"))[:, :, ::-1].copy()
    det.setInputSize((a.shape[1], a.shape[0]))
    _, faces = det.detect(a)
    faces = faces if faces is not None else []
    out = []
    for f in faces:
        if f[14] >= 0.8 and frontality(f) >= level:
            out.append(f)
    return out, len(faces), a


def pick_faces(video, per=4, step=1.0, gap=6.0, max_faces=4, t0=None, t1=None, band=None, src=None, meta=None):
    want = per if isinstance(per, dict) else {k: per for k, *_ in SHOTS}   # 每个景别各几张
    """1) 每 step 秒取一帧，YuNet 找正脸，SFace 提取人脸特征；
    2) 按特征聚类：出现得多、脸又大的那几个人是演唱者（观众一般只闪过一两次），可以有多个（组合/合唱）；
    3) 只保留演唱者的正脸、且画面里人脸不超过 max_faces 张（排除观众大全景）的帧，
       按脸高/画面高分成 特写 / 半身 / 全身，每类挑 per 张（打分 = 置信度 × 脸部清晰度 × 居中，时间间隔 >= gap）；
    4) 正脸不够时依次用 接近正脸（3/4 侧脸）的演唱者帧、和演唱者相似的结构候选补位（老电视节目常常几乎没有纯正脸）。
    band = 排字后标题块的上下沿（占画面高，text_band）、src = 片源 (宽, 高)：打分时按（重新取景后）眼睛的位置
    乘 band_factor，眼睛会被标题盖住的帧往后排。meta 给一个 dict 时，填入每个时间点主唱脸的 (眼睛x, 眼睛y, 脸高, 人脸数)。"""
    import cv2
    det = cv2.FaceDetectorYN.create(str(YUNET), "", (960, 540), 0.8, 0.3, 50)
    rec = cv2.FaceRecognizerSF.create(str(SFACE), "")
    d = duration(video)
    faces_all = []  # (t, ratio, conf, sharp, center, feature, n_faces)
    for t in np.arange(t0 if t0 is not None else 1.0, (t1 if t1 is not None else d) - 1.0, step):
        img = grab(video, float(t))
        if INPAINT_CORNERS and has_promo(img):   # 推广横幅挡在左下角，修补不了
            continue
        img = img.resize((960, 540))
        fr, n, bgr = frontal_faces(det, img, level=1)
        g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        for f in fr:
            x, y, w, h = [float(v) for v in f[:4]]
            y0, y1, x0, x1 = int(max(0, y)), int(min(540, y + h)), int(max(0, x)), int(min(960, x + w))
            roi = g[y0:y1, x0:x1]
            if roi.size < 100:
                continue
            if float(roi.mean()) < 45:  # 脸部太暗（观众席、背光），不当封面
                continue
            sharp = float(cv2.Laplacian(roi, cv2.CV_32F).var())
            feat = rec.feature(rec.alignCrop(bgr, f)).flatten()
            feat = feat / (np.linalg.norm(feat) + 1e-9)
            faces_all.append((float(t), h / 540, float(f[14]), sharp, 1 - abs((x + w / 2) / 960 - 0.5), feat, n,
                              (y + h / 2) / 540, frontality(f),
                              (float(f[4]) + float(f[6])) / 2 / 960, (float(f[5]) + float(f[7])) / 2 / 540))
    if not faces_all:
        return {k: [] for k, *_ in SHOTS}

    # 聚类（贪心，余弦 >= 0.4 算同一个人），权重 = 出现次数 × 平均脸大小
    clusters = []
    for i, fa in enumerate(faces_all):
        for c in clusters:
            if float(fa[5] @ c["center"]) >= 0.4:
                c["idx"].append(i)
                c["center"] = c["center"] + (fa[5] - c["center"]) / len(c["idx"])
                c["center"] /= np.linalg.norm(c["center"]) + 1e-9
                break
        else:
            clusters.append({"idx": [i], "center": fa[5].copy()})
    for c in clusters:
        c["w"] = len(c["idx"]) * float(np.mean([faces_all[i][1] for i in c["idx"]]))
    clusters.sort(key=lambda c: -c["w"])
    top = clusters[0]["w"]
    performers = [c for c in clusters if c["w"] >= 0.3 * top and len(c["idx"]) >= 3]
    keep = {i for c in performers for i in c["idx"]}
    print(f"  正脸 {sum(fa[8] == 2 for fa in faces_all)} 个 + 接近正脸 {sum(fa[8] == 1 for fa in faces_all)} 个，聚成 {len(clusters)} 人，判定演唱者 {len(performers)} 人"
          f"（出现 {[len(c['idx']) for c in performers]} 次）")

    # 候选 (档位, 分数, 时间)：档位 3 = 正脸，2 = 接近正脸，1 = 结构补位；先按档位再按分数挑
    cands = {k: [] for k, *_ in SHOTS}

    def place(i):
        """眼睛位置分：重新取景后眼睛落在标题块上方 1.0，盖在字里 0.25，在字下面 0.5（没给 band 就不算）。"""
        if not band:
            return 1.0
        t, ratio, *_, n, _, _, ex, ey = faces_all[i]
        return band_factor(eye_after(reframe_box(src, ex, ey, ratio, n, band), ey), band)

    for i, (t, ratio, conf, sharp, center, _, n, cy, fl, *_) in enumerate(faces_all):
        for k, _, lo, hi in SHOTS:
            if not want[k] or not lo <= ratio < hi:
                continue
            if k == "full":
                # 全身镜头脸太小，人脸识别不可靠：要求脸在画面上半部分（舞台）、画面里人脸不超过 3 张
                if cy > 0.55 or n > 3:
                    continue
            elif i not in keep or n > max_faces:  # 特写/半身：必须是识别出的演唱者
                continue
            cands[k].append((fl + 1, conf * np.log1p(sharp) * center * place(i), t, sharp * ratio))
    # 某一类识别确认的帧不够 per 张：放宽补位（脸在上半部分、人脸不超过 3 张、和某位演唱者有一定相似度，挡掉观众）
    # 和演唱者每一张确认过的大正脸逐张比（比聚类中心稳：中心会被侧脸带偏；全身镜头的小脸特征不可靠，不当参照）
    refs = np.array([faces_all[i][5] for i in keep if faces_all[i][8] == 2 and faces_all[i][1] >= 0.09]).reshape(-1, 128)
    for k, _, lo, hi in SHOTS:
        if k == "full" or not want[k] or len({c[2] for c in cands[k]}) >= want[k]:
            continue
        have = {c[2] for c in cands[k]}
        for i, (t, ratio, conf, sharp, center, feat, n, cy, fl, *_) in enumerate(faces_all):
            like = float((refs @ feat).max()) if len(refs) else 0.0
            if lo <= ratio < hi and t not in have and cy <= 0.6 and n <= 3 and like >= 0.35:
                cands[k].append((1, conf * np.log1p(sharp) * center * place(i), t, sharp * ratio))
    # 去掉糊的（动态模糊 / 失焦）：见 BLUR_REL。清晰度和片源关系很大（4K 转播特写比 2009 年的 Lose Yourself 高好几倍），
    # 只能按本首、本景别相对比。先只用清楚的挑；不够再放宽到 BLUR_RELAX 补（真糊的仍然进不来）
    def choose(k, n):
        if not n or not cands[k]:
            return [], 0, 0
        p75 = float(np.percentile([c[3] for c in cands[k]], 75))
        strict, relaxed = max(BLUR_FLOOR, BLUR_REL * p75), max(BLUR_FLOOR, BLUR_RELAX * p75)
        chosen = []
        for thr in (strict, relaxed):
            pool = sorted((c for c in cands[k] if c[3] >= thr), reverse=True)
            # 间隔 gap 秒挑；凑不够就把间隔减半再挑（同一个镜头里也能挑出不太一样的两张）；已选的保留
            for g in (gap, gap / 2, gap / 4):
                for _, _, t, _ in pool:
                    if len(chosen) == n:
                        break
                    if all(abs(t - c) >= g for c in chosen):
                        chosen.append(t)
            if len(chosen) == n:
                break
        return chosen, len({c[2] for c in cands[k] if c[3] < thr}), thr

    # 特写 + 半身一共要 sum(want) 张：一类不够，差额让另一类多挑（La fuerte 转播几乎没有特写，就多给半身）
    res = {k: choose(k, want[k]) for k, *_ in SHOTS}
    for k, *_ in SHOTS:
        if not want[k]:
            continue
        spare = sum(max(0, want[o] - len(res[o][0])) for o, *_ in SHOTS if o != k and want[o])
        if spare and len(res[k][0]) == want[k]:
            res[k] = choose(k, want[k] + spare)
    picked = {}
    for k, *_ in SHOTS:
        if not want[k]:
            picked[k] = []
            continue
        chosen, blurry, thr = res[k]
        if blurry:
            print(f"  {k}: 去掉糊的 {blurry} 帧（脸部清晰度 < {thr:.1f}）")
        picked[k] = sorted(chosen)
        tier = {t: max(c[0] for c in cands[k] if c[2] == t) for t in chosen}
        print(f"  {k}: 候选 {len(cands[k])} 帧，选 {len(chosen)} 张 "
              + str([f"{x:.0f}s{'' if tier[x] == 3 else '(近正脸)' if tier[x] == 2 else '(补位)'}" for x in picked[k]]))
    if meta is not None:   # 每个选中时间点：最大那张脸（演唱者）的眼睛位置、脸高、人脸数
        for k, ts in picked.items():
            for t in ts:
                fa = max((x for x in faces_all if x[0] == t), key=lambda x: x[1])
                meta[t] = (fa[9], fa[10], fa[1], fa[6])
    total, need = sum(len(v) for v in picked.values()), sum(want.values())
    if total < need:
        print(f"  ⚠ 一共只找到 {total} 张可靠的演唱者画面（要 {need} 张，宁缺毋滥），需要的话用 --at 手动补")
    return picked


# ---------------------------------------------------------------- 选帧精修（方案见 docs/design/cover_ranking.md）
# pick_faces 每 1 秒看一帧、只认正脸和清晰度，不知道眼睛睁没睁、字会不会盖住脸。精修在它挑出的「候选池」上做：
#   1) 补挑睁眼帧：每个时间点前后 ±REFINE_SPAN 秒按 10 帧/秒细看，取脸部最清楚的一帧（避开拖影、眨眼的过渡帧）；
#   2) 无损重新取景：片源高于 1080p 时放大（最多 REFRAME_MAX 倍、裁完不少于 1080 行），把眼睛放到标题块上方；
#   3) Qwen 初筛：候选底图按编号发给模型，看睁眼 / 表情 / 挡脸 / 吸引力，和清晰度、字的位置合起来挑最终的几张。

POOL = 1.6          # 候选池是最终张数的几倍
REFINE_SPAN = 0.4   # 补挑睁眼帧：前后各看几秒
SUB_MIN = 0.09      # 副标题字号保底：画布高的 9%（1080 高约 97px），再小手机上看不清
REFRAME_MAX = 1.5   # 重新取景最多放大几倍（4K 片源也不放太大，留一点现场感）
SCREEN_BATCH = 18   # Qwen 初筛一次发几张


def video_size_raw(video):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "json", str(video)], capture_output=True, text=True, check=True)
    s = json.loads(out.stdout)["streams"][0]
    return int(s["width"]), int(s["height"])


def video_size(video):
    """取帧用的片源尺寸（去黑边、裁底部之后）。"""
    w, h = video_size_raw(video)
    if CONTENT:
        w, h = (int(v) for v in CONTENT[5:].split(":")[:2])
    return w, int(h * (1 - CROP_BOTTOM))


def text_band(a):
    """排字后标题 + 副标题块的上下沿（占画面高）：在纯黑画布上排一次字，找徽章以下的白色笔画。"""
    c = np.asarray(compose(Image.new("RGB", (W, H)), a))
    rows = np.where((c[int(H * 0.30):].min(axis=2) >= 250).any(axis=1))[0]
    if not len(rows):
        return None
    return (int(H * 0.30) + rows[0]) / H, (int(H * 0.30) + rows[-1]) / H


def band_factor(e, band):
    """眼睛位置（占画面高）→ 分数：在标题块上方 1.0，被字盖住 0.25，在字下面（B 站底部遮挡区附近）0.5。"""
    if not band:
        return 1.0
    top, bot = band
    return 1.0 if e <= top - 0.02 else 0.25 if e < bot + 0.02 else 0.5


def reframe_box(src, ex, ey, fh, n, band):
    """无损重新取景的裁切框 (左, 上, 宽, 高)，都是占片源的比例；不需要 / 做不了返回 None。
    只在单人画面、片源高于 1080p、而且眼睛会被字盖住或脸太小时才放大：放大倍数 ≤ REFRAME_MAX、≤ 片源高 / 1080
    （裁完不用超分），脸高放大后不超过 60%；眼睛放到标题块上沿往上一点。"""
    if not src or not band or n > 1:
        return None
    zmax = min(REFRAME_MAX, src[1] / H)
    if zmax < 1.05 or (ey < band[0] - 0.02 and fh >= 0.15):
        return None
    z = min(zmax, max(1.0, 0.6 / max(fh, 1e-3)))
    if z < 1.05:
        return None
    b = 1 / z
    target = min(0.26, band[0] - 0.06)
    return (float(np.clip(ex - b / 2, 0, 1 - b)), float(np.clip(ey - target * b, 0, 1 - b)), b, b)


def eye_after(box, ey):
    return ey if not box else (ey - box[1]) / box[3]


def _crop_filter(box):
    pre = _pre()
    if box:
        pre += f"crop=iw*{box[2]:.4f}:ih*{box[3]:.4f}:iw*{box[0]:.4f}:ih*{box[1]:.4f},"
    return pre


def grab_box(video, t, box, size=(960, 540)):
    """低清取一帧（按裁切框），给 Qwen 初筛看。"""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                          "-vf", f"{_crop_filter(box)}scale={size[0]}:{size[1]}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    return Image.frombytes("RGB", size, raw)


def refine_moment(video, t, det, span=REFINE_SPAN, fps=10, keep=5, band=None, src=None):
    """t 前后 ±span 秒按 fps 细看主唱的脸（最大的那张），返回几个备选：清晰度（拉普拉斯方差 × 脸高）不低于最清楚那帧
    0.6 倍的帧里，按时间均匀取 keep 个。每个 = {t, m: (眼睛x, 眼睛y, 脸高, 人脸数), sharp, face: 脸部小图}。
    最清楚的一帧不一定睁眼（唱歌常闭眼），挑哪个交给 pick_open_eyes。一帧都没找到脸返回 []。
    给了 band / src 时先只留眼睛位置最好（band_factor 最高）的帧：推镜头时差 0.1 秒眼睛就可能落进标题里。"""
    import cv2
    t0 = max(0.0, t - span)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t0:.3f}", "-t", f"{2 * span + 0.05:.3f}", "-i", str(video),
                          "-vf", f"{_crop_filter(None)}fps={fps},scale=960:540", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    det.setInputSize((960, 540))
    found = []
    for i in range(len(raw) // (960 * 540 * 3)):
        rgb = np.frombuffer(raw, np.uint8, 960 * 540 * 3, i * 960 * 540 * 3).reshape(540, 960, 3)
        a = rgb[:, :, ::-1].copy()
        _, faces = det.detect(a)
        faces = [f for f in (faces if faces is not None else []) if f[14] >= 0.8 and frontality(f) >= 1]
        if not faces:
            continue
        f = max(faces, key=lambda f: f[3])
        x, y, w, h = (int(v) for v in f[:4])
        roi = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)[max(0, y): min(540, y + h), max(0, x): min(960, x + w)]
        if roi.size < 100:
            continue
        m = int(0.15 * h)   # 脸部小图：上下左右各多留 15%，看得到眉眼
        face = Image.fromarray(rgb[max(0, y - m): min(540, y + h + m), max(0, x - m): min(960, x + w + m)]).resize((160, 160))
        found.append({"t": round(t0 + i / fps, 2), "sharp": float(cv2.Laplacian(roi.astype(np.float32), cv2.CV_32F).var()) * h / 540,
                      "m": ((float(f[4]) + float(f[6])) / 2 / 960, (float(f[5]) + float(f[7])) / 2 / 540, h / 540, len(faces)),
                      "face": face})
    if not found:
        return []
    for x in found:
        ex, ey, fh, n = x["m"]
        x["place"] = band_factor(eye_after(reframe_box(src, ex, ey, fh, n, band), ey), band)
    best_place = max(x["place"] for x in found)
    found = [x for x in found if x["place"] == best_place]
    top = max(x["sharp"] for x in found)
    ok = [x for x in found if x["sharp"] >= 0.6 * top]
    idx = np.linspace(0, len(ok) - 1, min(keep, len(ok))).round().astype(int)
    return [ok[i] for i in dict.fromkeys(idx)]


EYES_SYSTEM = "你在挑封面截图。只按图里看得到的判断，输出 JSON。"
EYES_PROMPT = """上面 {n} 张图，每张是同一个人在不到 1 秒内连续几帧的脸部特写，从左到右依次是第 1、2、3……格（图前面的文字是编号和格数）。
每张图里选出眼睛睁得最开、表情最自然好看的一格；所有格都闭眼或看不清眼睛就选 0。输出 JSON：
{{"items": [{{"id": "图前面的编号", "best": 格号（整数，0 表示都闭眼）}}]}}"""


def pick_open_eyes(options):
    """options = [[备选, ...], ...]（每个候选时间点一组 refine_moment 的结果）→ 每组选中的下标。
    每组的脸部小图拼成一条，一次请求问 Qwen 哪一格眼睛睁得最开；整组都闭眼时返回 None，由调用方跳过这组。"""
    import io
    from llm import vision_json
    best = [max(range(len(o)), key=lambda i: o[i]["sharp"]) for o in options]
    multi = [j for j, o in enumerate(options) if len(o) > 1]
    for s in range(0, len(multi), 24):
        batch = multi[s: s + 24]
        payload = []
        for n, j in enumerate(batch, 1):
            strip = Image.new("RGB", (160 * len(options[j]), 160))
            for i, x in enumerate(options[j]):
                strip.paste(x["face"], (160 * i, 0))
            b = io.BytesIO()
            strip.save(b, "JPEG", quality=88)
            payload.append((f"图{n}（{len(options[j])} 格）", b.getvalue()))
        try:
            res = vision_json(EYES_SYSTEM, EYES_PROMPT.format(n=len(batch)), payload, label=f"挑睁眼帧 {s // 24 + 1}")
        except Exception as e:  # noqa: BLE001
            print(f"  挑睁眼帧失败（{e}），用最清楚的那帧")
            continue
        for x in res.get("items") or []:
            k, g = str(x.get("id", "")).replace("图", "").strip(), x.get("best")
            if k.isdigit() and 1 <= int(k) <= len(batch) and isinstance(g, int) and 0 <= g <= len(options[batch[int(k) - 1]]):
                best[batch[int(k) - 1]] = g - 1 if g else None
    return best


SCREEN_SYSTEM = ("你是 YouTube 和 B 站音乐频道的封面编辑，从现场演出截图里挑做封面的底图。观众在手机信息流里只看到很小的缩略图："
                 "要一眼认出歌手、脸清楚、眼睛睁开、表情有感染力。只按图里看得到的评判，不要编造。输出 JSON。")
SCREEN_PROMPT = """上面 {n} 张是同一首歌现场演出的截图（还没排标题字），编号见每张图前面的文字。逐张判断，输出 JSON：
{{"items": [{{"id": "图前面的编号", "eyes": "主唱的眼睛：open / half / closed / unseen",
  "expression": 表情和演唱状态的感染力 1~10, "blocked": 主唱的脸是否被话筒、手、头发、别人挡住一半左右或更多（true / false）,
  "appeal": 作为封面底图的吸引力 1~10（主唱清楚、有表情、光线好看、有现场氛围）}}]}}
注意：唱歌时张嘴是正常的；闭眼、半闭眼、眼神涣散、表情扭曲、模糊、脸太暗都要扣分。"""
EYES = {"open": 1.0, "half": 0.55, "closed": 0.25, "unseen": 0.45}
WHO = None   # --who：主角是谁（合作演出时只要主角，如 Stan 摇滚名人堂版只要 Eminem、不要 Ed Sheeran）；初筛判定主体不是他的直接去掉


def screen_frames(imgs):
    """Qwen 初筛：imgs = [(key, PIL 图)] → {key: {eyes, expression, blocked, appeal}}；接口失败的批次没有结果。"""
    import io
    from llm import vision_json
    out = {}
    for s in range(0, len(imgs), SCREEN_BATCH):
        batch = imgs[s: s + SCREEN_BATCH]
        payload = []
        for i, (_, im) in enumerate(batch, 1):
            b = io.BytesIO()
            im.save(b, "JPEG", quality=85)
            payload.append((f"图{i}", b.getvalue()))
        try:
            prompt = SCREEN_PROMPT.format(n=len(batch)) + (f"\n主唱是 {WHO}。每张再多输出一项 \"main\"：画面主体是不是这个人"
                                                          "（true / false；画面主体是合作嘉宾、乐手的算 false）。" if WHO else "")
            res = vision_json(SCREEN_SYSTEM, prompt, payload, label=f"封面初筛 {s // SCREEN_BATCH + 1}")
        except Exception as e:  # noqa: BLE001 接口挂了就只按清晰度和位置挑
            print(f"  封面初筛失败（{e}），这一批只按清晰度和字的位置挑")
            continue
        for x in res.get("items") or []:
            k = str(x.get("id", "")).replace("图", "").strip()
            if k.isdigit() and 1 <= int(k) <= len(batch):
                out[batch[int(k) - 1][0]] = x
    return out


SCENE_SYSTEM = "你是音乐和体育视频的封面编辑，负责从视频截图里挑最有气势、最有画面感的一张做封面。"
SCENE_KINDS = {   # --scene 选哪种画面
    "fans": ("球迷氛围", "下面 {n} 张截图（图1、图2……）来自一首球队队歌的视频。按「适合做封面」给每张打 0~10 分。"
             "最想要的是球迷氛围：看台上的大型 TIFO 拼图、成片的旗帜和围巾、烟火、一起高唱的人群、整座球场的全景、夺冠庆祝；"
             "画面要清楚、有气势、色彩鲜明。人脸特写、单个人物采访、字幕或台标占画面主体、模糊、转场、黑屏都打低分。"),
    "stage": ("舞台效果", "下面 {n} 张截图（图1、图2……）来自一场演唱会 / 音乐录影带。按「适合做封面」给每张打 0~10 分。"
              "这一组不要普通的人脸特写，要有画面感的舞台和造型：大场面的灯光和光束、烟火 / 喷火 / 彩带、舞美布景和大屏、"
              "逆光剪影、有造型感的动作和姿态、舞者阵型、歌手和整个舞台一起入画的全景、和观众的互动；"
              "画面要清楚、有冲击力、色彩或光影鲜明，歌手（如果在画面里）不能被挡、不能糊。"
              "普通近景大头照、空舞台、观众后脑勺、字幕或台标占主体、模糊、转场、黑屏都打低分。"),
}
SCENE_JSON = '输出 JSON：{{"items": [{{"id": "图1", "score": 8, "why": "一句话"}}]}}'


def pick_scenes(video, n, step=1.0, gap=5.0, t0=None, t1=None, max_screen=72, kind="fans"):
    """球迷氛围选帧（队歌这类视频不从人脸出发）：每 step 秒抽一帧，去掉模糊 / 太暗 / 几乎重复的，
    剩下的（最多 max_screen 张，按时间均匀取最清楚的）交给 Qwen 按「看台、TIFO、旗帜、烟火、人群、球场全景」打分，
    取分最高、彼此隔开 gap 秒的 n 张。返回 [(t, 分, 理由)]。"""
    import io
    import tempfile
    from llm import vision_json
    lo, hi = t0 or 0.0, t1 or duration(video)
    if t1 is None and hi - lo > 60:
        hi -= 20   # YouTube 视频最后十几秒常是片尾推荐 / 订阅按钮
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{lo:.2f}", "-to", f"{hi:.2f}", "-i", str(video),
                        "-vf", f"{_pre()}fps={1 / step},scale=480:270", str(Path(tmp) / "%05d.jpg")], check=True)
        frames = [(lo + i * step, Image.open(f).convert("RGB")) for i, f in enumerate(sorted(Path(tmp).glob("*.jpg")))]
    frames = [(t, im) for t, im in frames if lo + 1.0 <= t <= hi - 1.0]
    scored, prev = [], None
    for t, im in frames:
        g = np.asarray(im.convert("L"), dtype=np.float32)
        if prev is not None and np.abs(g - prev).mean() < 4:   # 和上一帧几乎一样（同一个静止镜头）
            prev = g
            continue
        prev = g
        scored.append((score(im), t, im))
    if not scored:
        return []
    cut = np.percentile([x[0] for x in scored], 30)   # 最糊、最暗的 30% 不要
    good = [x for x in scored if x[0] >= cut]
    if len(good) > max_screen:   # 按时间分段，每段留最清楚的一张
        good = sorted(good, key=lambda x: x[1])
        edges = np.linspace(0, len(good), max_screen + 1).astype(int)
        good = [max(good[i:j], key=lambda x: x[0]) for i, j in zip(edges, edges[1:]) if j > i]
    res = {}
    for s0 in range(0, len(good), SCREEN_BATCH):
        batch = good[s0:s0 + SCREEN_BATCH]
        payload = []
        for i, (_, _, im) in enumerate(batch, 1):
            b = io.BytesIO()
            im.save(b, "JPEG", quality=85)
            payload.append((f"图{i}", b.getvalue()))
        try:
            who = (f"\n主角是 {WHO}。画面里要能清楚看到他、且他是画面主体；没有他、或主体是嘉宾 / 乐手 / 伴舞的打低分。"
                   if WHO else "")   # 戴头套这类认不出脸的主角（Marshmello）：不走人脸，按画面挑他
            r = vision_json(SCENE_SYSTEM, (SCENE_KINDS[kind][1] + SCENE_JSON).format(n=len(batch)) + who, payload,
                            label=f"{SCENE_KINDS[kind][0]}选帧 {s0 // SCREEN_BATCH + 1}")
        except Exception as e:  # noqa: BLE001
            print(f"  氛围选帧这一批失败（{e}），按清晰度算")
            continue
        for x in r.get("items") or []:
            k = str(x.get("id", "")).replace("图", "").strip()
            if k.isdigit() and 1 <= int(k) <= len(batch):
                res[batch[int(k) - 1][1]] = (float(x.get("score") or 0), x.get("why") or "")
    sharps = sorted(x[0] for x in good)
    ranked = sorted(good, key=lambda x: -(res.get(x[1], (5, ""))[0] + 2 * np.searchsorted(sharps, x[0]) / len(sharps)))
    chosen = []
    for sc, t, thumb in ranked:
        if len(chosen) >= n or any(abs(t - c[0]) < gap for c in chosen):
            continue
        t2 = same_shot(video, t, thumb)   # 打分的缩略图和真正取的帧要是同一个镜头（差零点几秒可能跨过镜头切换）
        if t2 is not None:
            chosen.append((t2, *res.get(t, (0.0, "（没打上分，按清晰度）"))))
    return sorted(chosen)


def same_shot(video, t, thumb, tol=18.0):
    """在 t 前后一秒内找和缩略图最像的一帧（灰度平均差 < tol），找不到返回 None。"""
    ref = np.asarray(thumb.convert("L").resize((240, 135)), dtype=np.float32)
    best = None
    for dt in (0.0, -0.25, 0.25, -0.5, 0.5, -1.0, 1.0):
        g = np.asarray(grab(video, max(0.0, t + dt)).convert("L").resize((240, 135)), dtype=np.float32)
        d = float(np.abs(g - ref).mean())
        if d < tol:
            return t + dt
        best = d if best is None else min(best, d)
    print(f"  {t:.1f}s 附近取不到和打分时同一个镜头（差 {best:.0f}），不要这张")
    return None


def select_final(pool, want, gap=2.5):
    """pool = {景别: [{t, box, sharp, place, vlm}]} → {景别: [(t, box)]}。
    分数 = (0.5 吸引力 + 0.2 表情 + 0.3 清晰度百分位) × 睁眼系数 × 挡脸系数 × 字的位置；同一景别里隔开 gap 秒。"""
    out = {}
    for k, xs in pool.items():
        sharps = sorted(x["sharp"] for x in xs)
        for x in xs:
            pct = np.searchsorted(sharps, x["sharp"], side="right") / max(1, len(sharps))
            v = x.get("vlm")
            if v:
                s = (0.5 * float(v.get("appeal") or 5) + 0.2 * float(v.get("expression") or 5)) / 10 + 0.3 * pct
                s *= EYES.get(v.get("eyes"), 0.6) * (0.6 if v.get("blocked") in (True, "true") else 1.0)
            else:
                s = 0.4 + 0.6 * pct
            x["final"] = s * x["place"]
        xs = [x for x in xs if (x.get("vlm") or {}).get("eyes") not in ("closed", "half")
              and (x.get("vlm") or {}).get("blocked") not in (True, "true")]
        chosen = []
        for g in (gap, 0.0):
            for x in sorted(xs, key=lambda x: -x["final"]):
                if len(chosen) < want.get(k, 0) and x not in chosen and all(abs(x["t"] - c["t"]) >= g for c in chosen):
                    chosen.append(x)
        out[k] = sorted(chosen, key=lambda x: x["t"])
        if xs:
            print(f"  {k}: 精修后从 {len(xs)} 张里留 {len(chosen)} 张 "
                  + str([f"{x['t']:.1f}s{'(放大)' if x['box'] else ''}{'' if not x.get('vlm') else ' ' + str(x['vlm'].get('eyes'))}"
                         for x in out[k]]))
    return out


def score(img):
    """清晰度（拉普拉斯方差）为主，太暗/太亮扣分。"""
    g = np.asarray(img.convert("L").resize((480, 270)), dtype=np.float32)
    lap = g[1:-1, 1:-1] * 4 - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    sharp = lap.var()
    mean = g.mean()
    penalty = 1.0 if 50 < mean < 210 else 0.4
    return sharp * penalty


def pick_frames(video, n, samples=48, t0=None, t1=None):
    lo, hi = t0 or 0.0, t1 or duration(video)
    d = hi - lo
    times = np.linspace(lo + d * 0.08, lo + d * 0.95, samples)
    scored = []
    for t in times:
        img = grab(video, t)
        scored.append((score(img), t, img))
        print(f"  {t:7.1f}s  score={scored[-1][0]:.0f}", flush=True)
    scored.sort(key=lambda x: -x[0])
    gap = d / (n * 1.5)
    chosen = []
    for s, t, img in scored:
        if all(abs(t - c[0]) > gap for c in chosen):
            chosen.append((t, img))
        if len(chosen) == n:
            break
    return sorted(chosen, key=lambda x: x[0])


# ---------------------------------------------------------------- 外部图片（专辑封面等）

def trim_bars(img, tol=25):
    """去掉左右/上下纯色边条（YouTube 音频视频常见的 pillarbox）。"""
    a = np.asarray(img.convert("RGB")).astype(int)
    edge = np.concatenate([a[:, :4].reshape(-1, 3), a[:, -4:].reshape(-1, 3)])
    if edge.std(axis=0).max() > 12:  # 两边不是纯色，不当作边条
        return img
    diff = np.abs(a - edge.mean(axis=0)).max(axis=2) > tol
    cols = np.where(diff.mean(axis=0) > 0.05)[0]
    rows = np.where(diff.mean(axis=1) > 0.05)[0]
    return img.crop((cols.min(), rows.min(), cols.max() + 1, rows.max() + 1))


def upscale(img, work, force=False):
    """分辨率不够时用 Real-ESRGAN x4 放大，比直接拉伸清楚。"""
    exe, models = ROOT / "bin" / "realesrgan-ncnn-vulkan", ROOT / "models" / "realesrgan"
    if (img.height >= H and not force) or not exe.exists() or not (models / "realesrgan-x4plus.bin").exists():
        if force:
            print("  未找到 realesrgan-ncnn-vulkan / models/realesrgan-x4plus，跳过高清化")
        return img
    src, dst = work / "_sr_in.png", work / "_sr_out.png"
    img.save(src)
    subprocess.run([str(exe), "-i", str(src), "-o", str(dst), "-m", str(models),
                    "-n", "realesrgan-x4plus", "-s", "4"], check=True, capture_output=True)
    out = Image.open(dst).convert("RGB")
    src.unlink(); dst.unlink()
    return out


def backdrop_column(strip):
    """把边缘一条像素压成 1px 宽的“背景色”竖条。"""
    col = np.asarray(strip.convert("RGB").resize((1, strip.height), Image.BOX), dtype=np.float32)[:, 0]
    bright = col.mean(axis=1)
    sat = col.max(axis=1) - col.min(axis=1)
    # 以上部 30% 的亮度为基准，比它暗 20 以上的都算人物/阴影，过渡行不会被当成背景
    ref = np.median(bright[: max(1, len(col) * 3 // 10)])
    is_bg = (bright > max(120, ref - 20)) & (sat < 45)
    if not is_bg.any():
        return Image.fromarray(col[:, None].astype(np.uint8)).filter(ImageFilter.GaussianBlur(6))
    last = col[np.argmax(is_bg)].copy()
    fill_from = None
    for y in range(len(col)):
        if is_bg[y]:
            last = col[y].copy()
            fill_from = None
        else:
            fill_from = y if fill_from is None else fill_from
            k = (y - fill_from) / len(col)
            col[y] = last * (1 - 0.35 * k)  # 往下慢慢变暗，接上封面底部的压暗渐变
    img = Image.fromarray(col[:, None].clip(0, 255).astype(np.uint8))
    return img.resize((1, len(col))).filter(ImageFilter.GaussianBlur(40))


def fill_169(img, mode):
    """把任意比例的图放进 16:9：主体完整居中，两侧用 extend（边缘颜色延伸）或 blur（模糊放大底图）补齐。"""
    if abs(img.width / img.height - W / H) < 0.01:
        return img.resize((W, H), Image.LANCZOS)
    if mode == "crop":
        return img.resize((W, int(img.height * W / img.width)), Image.LANCZOS).crop(
            (0, 0, W, H)) if img.width / img.height < W / H else \
            img.resize((int(img.width * H / img.height), H), Image.LANCZOS).crop((0, 0, W, H))
    fg = img.resize((int(img.width * H / img.height), H), Image.LANCZOS)
    x0 = (W - fg.width) // 2
    if mode == "blur":
        bg = img.resize((W, int(img.height * W / img.width)), Image.LANCZOS)
        bg = bg.crop((0, (bg.height - H) // 2, W, (bg.height - H) // 2 + H)).filter(ImageFilter.GaussianBlur(40))
        bg = Image.blend(bg, Image.new("RGB", (W, H), (0, 0, 0)), 0.25)
    else:
        # 两侧只延伸“背景”颜色：边缘像素是人物（暗/有颜色）的行，沿用上方最近的背景色并逐渐加深，
        # 避免把衣服横向拉成一大片黑带
        left = backdrop_column(fg.crop((0, 0, 8, H))).resize((x0 + 90, H))
        right = backdrop_column(fg.crop((fg.width - 8, 0, fg.width, H))).resize((W - x0 - fg.width + 90, H))
        bg = Image.new("RGB", (W, H))
        bg.paste(left, (0, 0))
        bg.paste(right, (x0 + fg.width - 90, 0))
    out = bg.copy()
    mask = Image.new("L", fg.size, 255)
    feather = 90 if mode == "extend" else 24
    md = ImageDraw.Draw(mask)
    for i in range(feather):
        v = int(255 * i / feather)
        md.line([(i, 0), (i, H)], fill=v)
        md.line([(fg.width - 1 - i, 0), (fg.width - 1 - i, H)], fill=v)
    out.paste(fg, (x0, 0), mask)
    return out


def load_image(path, mode, work):
    img = trim_bars(Image.open(path).convert("RGB"))
    print(f"  {Path(path).name}: 去边后 {img.width}x{img.height}")
    return fill_169(upscale(img, work), mode)


# ---------------------------------------------------------------- 绘制

_EMOJI = regex.compile(r"\p{Emoji_Presentation}|\ufe0f|\u20e3")


@lru_cache(maxsize=256)
def songti_missing_chars(text):
    black, bold = font("sub", 48), font("sub_bold", 48)
    missing_black = bytes(black.getmask(chr(0x10FFFF)))
    missing_bold = bytes(bold.getmask(chr(0x10FFFF)))
    return {char for char in set(text) if not char.isspace()
            and bytes(black.getmask(char)) == missing_black and bytes(bold.getmask(char)) != missing_bold}


def cover_font_runs(text, face):
    if (face.path, face.index) != FONTS["sub"]:
        return []
    missing = songti_missing_chars(text)
    if not missing:
        return []
    fallback = font("sub_bold", face.size)
    runs = []
    for cluster in regex.findall(r"\X", text):
        current = fallback if any(char in missing for char in cluster) else face
        if runs and runs[-1][1] is current:
            runs[-1] = (runs[-1][0] + cluster, current)
        else:
            runs.append((cluster, current))
    return runs


def cover_text_box(text, face, anchor="ms"):
    runs = cover_font_runs(text, face)
    if not runs:
        return face.getbbox(text, anchor=anchor)
    offset = -sum(fnt.getlength(value) for value, fnt in runs) / 2 if anchor == "ms" else 0
    boxes = []
    for value, fnt in runs:
        left, top, right, bottom = fnt.getbbox(value, anchor="ls")
        boxes.append((offset + left, top, offset + right, bottom))
        offset += fnt.getlength(value)
    return (math.floor(min(box[0] for box in boxes)), min(box[1] for box in boxes),
            math.ceil(max(box[2] for box in boxes)), max(box[3] for box in boxes))


@lru_cache(maxsize=128)
def color_symbol(cluster):
    face = ImageFont.truetype("/System/Library/Fonts/Apple Color Emoji.ttc", 160)
    tile = Image.new("RGBA", (256, 192))
    ImageDraw.Draw(tile).text((0, 0), cluster, font=face, anchor="lt", embedded_color=True)
    return tile.crop(tile.getbbox())


def symbol_runs(text, fnt):
    runs = []
    for cluster in regex.findall(r"\X", text):
        if _EMOJI.search(cluster):
            tile = color_symbol(cluster)
            height = max(1, round(fnt.size * .81))
            width = max(1, round(tile.width * height / tile.height))
            runs.append((tile, width))
        elif runs and isinstance(runs[-1][0], str):
            merged = runs[-1][0] + cluster
            runs[-1] = (merged, fnt.getlength(merged))
        else:
            runs.append((cluster, fnt.getlength(cluster)))
    return runs


def draw_text(canvas, xy, text, fnt, fill=(255, 255, 255), stroke=0.06, anchor="ms"):
    """白字 + 深色描边 + 柔和投影。"""
    if _EMOJI.search(text) and anchor == "ms":
        runs = symbol_runs(text, fnt)
        left = xy[0] - sum(width for _, width in runs) / 2
        for value, width in runs:
            if isinstance(value, str):
                draw_text(canvas, (left, xy[1]), value, fnt, fill, stroke, "ls")
            else:
                height = max(1, round(fnt.size * .81))
                canvas.alpha_composite(value.resize((int(width), height), Image.Resampling.LANCZOS),
                                       (round(left), round(xy[1] - height)))
            left += width
        return
    sw = max(2, int(fnt.size * stroke))
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    ink = ImageDraw.Draw(canvas)
    runs = cover_font_runs(text, fnt)
    x, baseline = xy
    if runs and anchor == "ms":
        x -= sum(face.getlength(value) for value, face in runs) / 2
    anchor = "ls" if runs else anchor
    placements = []
    for value, face in runs or [(text, fnt)]:
        shadow_draw.text((x + sw, baseline + sw * 1.5), value, font=face, fill=(0, 0, 0, 200),
                         anchor=anchor, stroke_width=sw, stroke_fill=(0, 0, 0, 200))
        placements.append((x, value, face))
        x += face.getlength(value)
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(sw * 1.2)))
    for x, value, face in placements:
        ink.text((x, baseline), value, font=face, fill=fill, anchor=anchor, stroke_width=sw, stroke_fill=(20, 20, 24))


def ink_width(text, fnt, tracking=0):
    if _EMOJI.search(text):
        return sum(w for _, w in symbol_runs(text, fnt)) + tracking * max(0, len(text)-1)
    w = cover_text_box(text, fnt, anchor="ls")
    return (w[2] - w[0]) + tracking * max(0, len(text) - 1)


def fit_width(text, key, target_w, max_size):
    """二分找最大字号，使文字墨迹宽度不超过 target_w，且字号不超过 max_size。"""
    lo, hi = 20, max_size
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if ink_width(text, font(key, mid)) <= target_w:
            lo = mid
        else:
            hi = mid - 1
    return font(key, lo)


def compact_credit_layout(title, subtitle, title_key, width, height, bottom_fraction=None,
                          *, faces=(), protected_boxes=(), requested_offset=None, review=None,
                          single_line_title=False, title_height_limit=.22, safe_margin_px=0):
    """Fit by visible ink and anchor the credit block above the bottom safe margin."""
    edge = min(width, height)
    target = int(width * .89)
    limit = round(edge * title_height_limit)
    lines = [title]
    tf = fit_width(title, title_key, target, limit)
    words = re.findall(r"[\w]+(?:[.’'\-][\w]+)*", title)
    short_phrase = len(words) <= 3 and not re.search(r"[\u3400-\u9fff]", title)
    if not single_line_title and not short_phrase and tf.size < edge * .14:
        # Prefer a break between medley titles when it gives a balanced result.
        splits = list(re.finditer(r"\s+/\s+|\s+|(?<=[\u3400-\u9fff])(?=[\u3400-\u9fff])", title))
        probe = font(title_key, 64)
        best = None
        for split in splits:
            left, right = title[:split.start()].strip(), title[split.end():].strip()
            if not left or not right or left.endswith("/") or right.startswith("/"):
                continue
            widths = [ink_width(line, probe) for line in (left, right)]
            score = max(widths) * (.90 if "/" in split.group() else 1)
            if best is None or score < best[0]:
                best = score, [left, right]
        song_parts = title.split(" / ")
        if len(song_parts) == 2 and all(song_parts):
            widest = max(ink_width(line, probe) for line in song_parts)
            if widest <= target * 64 / max(tf.size * 1.15, edge * .065):
                best = widest, song_parts
        if best:
            candidates = best[1]
            if " (" in title:
                lead, rest = title.split(" (", 1)
                candidates = [lead, "(" + rest]
            cap = min(limit, int(height * .125))
            pair_font = min((fit_width(line, title_key, target, cap) for line in candidates),
                            key=lambda f: f.size)
            if pair_font.size > tf.size * 1.15:
                lines, tf = candidates, pair_font

    # Reserve the platform overlay area beneath the final line of visible ink.
    bottom = round(height * (bottom_fraction if bottom_fraction is not None else (.83 if width < height else .80)))
    placements = []
    ink = [tf.getbbox(line, anchor="ms") for line in lines]
    if subtitle:
        sf = fit_width(subtitle, "sub", target, cover_credit_font_size(width, height))
        box = cover_text_box(subtitle, sf)
        placements.append((subtitle, sf, bottom - box[3], .045, 0))
        bottom -= box[3] - box[1] + round(edge * .020)
    for line, box in reversed(list(zip(lines, ink))):
        placements.append((line, tf, bottom - box[3], .035, 0))
        bottom -= box[3] - box[1] + round(tf.size * .16)
    placements = list(reversed(placements))
    return position_credit_block(placements, width, height, len(lines), faces=faces,
                                 protected_boxes=protected_boxes, requested_offset=requested_offset,
                                 review=review, safe_margin_px=safe_margin_px)


def position_credit_block(placements, width, height, title_lines, *, faces=(),
                          protected_boxes=(), requested_offset=None, review=None, safe_margin_px=0):
    """Shift only to improve protected-area clearance; reserve the bottom 15%."""
    def bounds(entry):
        text, face, baseline, stroke, tracking = entry
        left, top, right, bottom = cover_text_box(text, face)
        # Outline, shadow displacement and three blur radii; keep this whole
        # visible envelope out of the platform's lower overlay area.
        pad = math.ceil(max(2, int(face.size * stroke)) * 6.1)
        return width/2+left-pad, baseline+top-pad, width/2+right+pad, baseline+bottom+pad

    boxes = [bounds(entry) for entry in placements]
    protected = [tuple(float(value) for value in box)
                 for box in (*faces, *protected_boxes)]  # Pixel x,y,w,h; JSON-safe numbers.
    def overlap(offset):
        return sum(max(0, min(right, x+w)-max(left, x)) *
                   max(0, min(bottom+offset, y+h)-max(top+offset, y))
                   for left, top, right, bottom in boxes for x, y, w, h in protected)

    safe_bottom = round(height * COVER_CREDIT_SAFE_BOTTOM)
    limit = safe_bottom - safe_margin_px
    correction = min(0, limit - max(box[3] for box in boxes))
    available = max(0, limit-max(box[3] for box in boxes)-correction)
    scale = height / 1080
    cap = round(max(COVER_CREDIT_SHIFTS) * scale)
    offset = correction
    reason = "safe_bottom_clamped" if correction else "default"
    if requested_offset is not None:
        if not math.isfinite(requested_offset) or requested_offset < 0:
            raise ValueError("Cover credit offset must be a non-negative finite pixel value")
        proposed = correction + min(round(requested_offset * scale), cap, available)
        if overlap(proposed) <= overlap(correction):
            offset, reason = proposed, "reviewed_offset"
        else:
            reason = "offset_would_worsen_occlusion"
    elif (title_lines > 1 or protected_boxes) and overlap(correction) > 0:
        candidates = sorted({correction, *(correction + min(round(step*scale), available)
                                          for step in COVER_CREDIT_SHIFTS)})
        offset = min(candidates, key=lambda candidate: (overlap(candidate), candidate))
        if offset > correction:
            reason = "multiline_occlusion_improved"
    if review is not None:
        review.update(title_lines=title_lines, subtitle_font=placements[-1][1].size,
                      target_subtitle_font=cover_credit_font_size(width, height),
                      offset_px=offset, requested_offset_1080=requested_offset, reason=reason,
                      safe_bottom_px=safe_bottom,
                      ink_bottom_px=math.ceil(max(box[3] for box in boxes)+offset),
                      ink_rects=[[left, top+offset, right, bottom+offset] for left,top,right,bottom in boxes],
                      protected_overlap=overlap(offset),
                      needs_visual_review=(overlap(offset) > 0 or
                          placements[-1][1].size < cover_credit_font_size(width, height)))
    return [(text, face, baseline+offset, stroke, tracking)
            for text, face, baseline, stroke, tracking in placements]


def repair_credit_layout(title, subtitle, title_key, width, height, *, faces=(), protected_boxes=(),
                         brand_box=None, review=None, preferred_bottom=None):
    """Try smaller title and alternate vertical positions without shrinking the credit line."""
    best = None
    # 自动避让只允许在画面下半区微调，禁止把标题推到顶部撞台标或贴顶边；
    # 仅显式传入 preferred_bottom（如静态专辑封面避开原字）时才尝试顶部位置。
    bottoms = (.78, .82, .73, .68, .61)
    if preferred_bottom is not None:
        bottoms = (preferred_bottom, *bottoms)
    for title_limit in (.17, .14, .11, .09):
        for bottom in bottoms:
            measured = {}
            rows = compact_credit_layout(title, subtitle, title_key, width, height, bottom,
                faces=faces, protected_boxes=protected_boxes, review=measured, single_line_title=True,
                title_height_limit=title_limit, safe_margin_px=round(height*.015))
            if bottom == preferred_bottom and any(box[1] < 0 for box in measured['ink_rects']):
                continue
            obscured_brand = 0
            if brand_box:
                x,y,w,h = brand_box
                obscured_brand = sum(max(0,min(right,x+w)-max(left,x)) * max(0,min(low,y+h)-max(top,y))
                                     for left,top,right,low in measured['ink_rects'])
            score = (obscured_brand, measured['protected_overlap'], -rows[0][1].size, abs(bottom-.78))
            if best is None or score < best[0]:
                best = (score, rows, measured)
            if score[:2] == (0,0) and title_limit == .17:
                if review is not None:
                    review.update(measured)
                return rows
    if review is not None:
        review.update(best[2])
    return best[1]


def draw_text_tracked(canvas, cx, y, text, fnt, tracking, stroke):
    """按字距逐字绘制（白字 + 深色描边 + 投影），整体以 cx 水平居中、y 为基线。"""
    if tracking <= 0:
        draw_text(canvas, (cx, y), text, fnt, stroke=stroke)
        return
    # Draw the complete line on a small layer so letter spacing costs a single shadow blur.
    chars = [(char, face) for value, face in cover_font_runs(text, fnt) or [(text, fnt)] for char in value]
    advances = [face.getlength(char) + tracking for char, face in chars]
    left = chars[0][1].getbbox(chars[0][0], anchor="ls")[0]
    right = sum(advances[:-1]) + chars[-1][1].getbbox(chars[-1][0], anchor="ls")[2]
    _, top, _, bottom = cover_text_box(text, fnt, anchor="ls")
    sw = max(2, int(fnt.size * stroke))
    pad = sw * 7
    layer = Image.new("RGBA", (math.ceil(right - left) + 2*pad, bottom - top + 2*pad))
    draw = ImageDraw.Draw(layer)
    x = pad - left
    for (char, face), advance in zip(chars, advances):
        draw.text((x, pad - top), char, font=face, anchor="ls", fill="white",
                  stroke_width=sw, stroke_fill=(20, 20, 24))
        x += advance
    shadow = Image.new("RGBA", layer.size)
    shadow.putalpha(layer.getchannel("A").point(lambda a: a * 200 // 255).filter(ImageFilter.GaussianBlur(sw * 1.2)))
    origin = (round(cx - layer.width / 2), round(y + top - pad))
    canvas.alpha_composite(shadow, (origin[0] + sw, origin[1] + round(sw * 1.5)))
    canvas.alpha_composite(layer, origin)


def fit(text, key, start, max_w):
    size = start
    while size > 30:
        f = font(key, size)
        if f.getbbox(text, anchor="ls")[2] <= max_w:
            return f
        size -= 4
    return font(key, size)


def badge(width):
    """金色 4K / 60FPS 徽章。"""
    h = int(width * 0.66)
    img = Image.new("RGBA", (width, h), (0, 0, 0, 0))
    grad = Image.new("RGBA", (width, h))
    top, bot = np.array([255, 226, 120]), np.array([226, 160, 20])
    for y in range(h):
        c = tuple(int(v) for v in top + (bot - top) * y / h) + (255,)
        ImageDraw.Draw(grad).line([(0, y), (width, y)], fill=c)
    mask = Image.new("L", (width, h), 0)
    r = int(width * 0.12)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, width - 1, h - 1], r, fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, width - 1, h - 1], r, outline=(40, 30, 10), width=max(3, width // 45))
    d.text((width / 2, h * 0.62), "4K", font=font("badge", int(h * 0.62)), fill=(15, 15, 15), anchor="ms")
    d.text((width / 2, h * 0.9), "60FPS", font=font("badge", int(h * 0.2)), fill=(15, 15, 15), anchor="ms")
    return img


def badge_from_file(path, width):
    """用现成的 4K60 徽章图：缩放、圆角（原图是直角、无透明通道的 jpg）。"""
    src = Image.open(path).convert("RGBA")
    h = int(src.height * width / src.width)
    img = src.resize((width, h), Image.LANCZOS)
    r = int(width * 0.08)
    mask = Image.new("L", (width, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, width - 1, h - 1], r, fill=255)
    img.putalpha(mask)
    return img


def paste_with_shadow(canvas, img, xy, blur=8, offset=(3, 5), alpha=150):
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sh = Image.new("RGBA", img.size, (0, 0, 0, alpha))
    sh.putalpha(img.getchannel("A").point(lambda v: v * alpha // 255))
    shadow.alpha_composite(sh, (xy[0] + offset[0], xy[1] + offset[1]))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(blur)))
    canvas.alpha_composite(img, xy)


def crop_ratio(img, ratio):
    """从 16:9 底图裁出指定宽高比（4:3 封面用）。裁切窗口放在细节最多的位置（人脸/主体通常最清晰），
    而不是固定居中，避免把偏在一侧的人物裁掉半张脸。"""
    x, w = crop_window(img, ratio)
    return img.crop((x, 0, x + w, img.height))


_face_detectors = threading.local()


def detect_cover_faces(image, width):
    import cv2
    height = round(width * image.height / image.width)
    detector = getattr(_face_detectors, "detector", None)
    if detector is None:
        detector = cv2.FaceDetectorYN.create(str(YUNET), "", (width, height), .75, .3, 50)
        _face_detectors.detector = detector
    detector.setInputSize((width, height))
    small = np.asarray(image.convert("RGB").resize((width, height)))
    _, faces = detector.detect(small[:, :, ::-1].copy())
    return faces


def crop_window(img, ratio):
    """crop_ratio 的裁切窗口 (左边 x, 宽)；封面排序（workflow/live/cover_rank.py）按它判断 4:3 有没有裁到脸。
    画面里有清楚的脸就以最大的那张脸为中心；没有再按画面细节找。"""
    w = int(img.height * ratio)
    sw, sh = 960, round(960 * img.height / img.width)
    faces = detect_cover_faces(img, sw)
    faces = [f for f in (faces if faces is not None else []) if f[14] >= 0.8 and f[3] / sh >= 0.05]
    if faces:
        f = max(faces, key=lambda f: f[3])
        cx = (float(f[0]) + float(f[2]) / 2) * img.width / sw
        return int(min(max(cx - w / 2, 0), img.width - w)), w
    g = np.asarray(img.convert("L").resize((img.width // 4, img.height // 4)), dtype=np.float32)
    lap = np.abs(g[1:-1, 1:-1] * 4 - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:])
    col = np.pad(lap[: lap.shape[0] * 2 // 3].sum(axis=0), (1, 1))  # 只看上 2/3，下方会被标题盖住
    win = w // 4
    sums = np.convolve(col, np.ones(win), mode="valid")
    center = (img.width - w) // 2
    # 偏好居中：细节差不多时不乱跑
    bias = 1 - 0.15 * np.abs(np.arange(len(sums)) * 4 - center) / max(center, 1)
    x = int(np.argmax(sums * bias)) * 4
    return min(max(x, 0), img.width - w), w


def cover_subtitle(text, artist_zh=None, event=None):
    """中文艺名和场次名可选；场次放在字幕语言标签之前。"""
    text = (text or "").strip()
    if artist_zh and artist_zh not in text:
        text = f"{artist_zh} {text}".strip()
    if event and event not in text:
        match = re.search(r"\s*[·・]\s*(中[^·・]*字幕)$", text)
        text = f"{text[:match.start()]} · {event} · {match[1]}" if match else " · ".join(x for x in (text, event) if x)
    return re.sub(r"\s*[·・]\s*", "·", text)


def default_cover_event(a):
    """Use known performance metadata; official music videos are labelled MV."""
    name = getattr(a, "name", "")
    if "_mv" in name:
        return "MV"
    for path in [ROOT / "posts" / name / "post" / f"{name}.json",
                 ROOT / "posts" / name / "post_draft.json"]:
        if path.exists():
            perf = json.loads(path.read_text()).get("performance") or {}
            return perf.get("event_zh") or perf.get("event") or perf.get("event_en")
    return None


def layout_faces(image):
    """Return face rectangles in the final crop's pixel coordinates."""
    sw = min(640, image.width)
    sh = round(sw * image.height / image.width)
    faces = detect_cover_faces(image, sw)
    if faces is None:
        return []
    return faces[:, :4] * np.array(
        [image.width / sw, image.height / sh, image.width / sw, image.height / sh])


def compose(frame, a):
    """按画布实际尺寸排版：logo/徽章按高度定大小，标题按当前宽度自适应，16:9 和 4:3 共用。"""
    # 全小写来源标题统一单词首字母大写，保留已有缩写和人工大小写。
    if a.title.islower() and not _EMOJI.search(a.title):
        a.title = re.sub(r"(^|[\s/\-])([a-z])", lambda m: m[1] + m[2].upper(), a.title)
    cw, ch = frame.size
    # Some sources have a clipped broadcaster mark along the very top.
    settings = ROOT / "posts" / a.name / "cover_source.json"
    if settings.is_file():
        trim = float(json.loads(settings.read_text()).get("trim_top", 0))
        if 0 < trim < .15:
            top = round(ch * trim)
            side = round(cw * trim / 2)
            frame = frame.crop((side, top, cw - side, ch)).resize((cw, ch), Image.LANCZOS)
    title_key = cover_title_font_key(a.title, a.title_font or "cjk")

    faces = layout_faces(frame)
    shoulder = len(faces) > 0 or a.sub_fit == "natural"
    if shoulder:
        # Reserve the full title's ink height and outline above its baseline.
        title_font = fit_width(a.title, title_key, int(cw * min(.89, a.title_width)), int(ch * .23))
        title_top = ch * .79 + title_font.getbbox(a.title, anchor="ms")[1] - title_font.size * .07
        chin = max((y + h for _, y, _, h in faces), default=0)
        scale = min(1., (title_top - ch * .025) / max(1, chin))
        if scale < 1 and not getattr(a, 'preserve_artwork', False):
            photo = frame.resize((max(1, round(cw * scale)), max(1, round(ch * scale))), Image.LANCZOS)
            background = frame.filter(ImageFilter.GaussianBlur(ch * .035)).point(lambda v: round(v * .28))
            background.paste(photo, ((cw - photo.width) // 2, 0))
            frame = background
        frame = frame.convert("RGB").point([round(255 * (v / 255) ** .88) for v in range(256)] * 3)
    canvas = frame.convert("RGBA")
    cw, ch = canvas.size

    # 下半部分压暗，保证白字可读
    grad = Image.new("L", (1, ch))
    for y in range(ch):
        opacity = 28 if getattr(a, 'preserve_artwork', False) else (98 if shoulder else 170)
        grad.putpixel((0, y), int(opacity * max(0, (y / ch - 0.4) / 0.6) ** 1.4))
    dark = Image.new("RGBA", (cw, ch), (0, 0, 0, 255))
    dark.putalpha(grad.resize((cw, ch)))
    canvas.alpha_composite(dark)

    # 左上: 朝阳Adele logo + 4K 徽章
    logo = Image.open(ROOT / a.logo).convert("RGBA")
    lw = portrait_logo_width(cw) if cw < ch else landscape_logo_width(cw)
    brand_x = BRAND_X
    logo = logo.resize((lw, int(logo.height * lw / logo.width)), Image.LANCZOS)
    # 白色 logo 在浅色画面上会消失，垫一层模糊的深色投影
    glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shade = Image.new("RGBA", logo.size, (0, 0, 0, 255))
    shade.putalpha(logo.getchannel("A").point(lambda v: min(255, v * 2)))
    glow.alpha_composite(shade, (brand_x + 2, BRAND_Y + 4))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(10)))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(3)))
    canvas.alpha_composite(logo, (brand_x, BRAND_Y))
    bw = round(lw * BADGE_WIDTH_FRACTION)
    badge_path = ROOT / a.badge
    b = badge_from_file(badge_path, bw) if badge_path.exists() else badge(bw)
    badge_bottom = BRAND_Y + logo.height + BRAND_GAP + b.height
    paste_with_shadow(canvas, b, (brand_x + (lw - b.width) // 2, BRAND_Y + logo.height + BRAND_GAP))

    # 右上: 额外 logo（队徽等）：和左边「logo + 4K 徽章」这一整块严格等高——上沿对齐 logo 看得见的上沿、
    # 下沿对齐徽章看得见的下沿（透明留边不算）；右边距和左边 logo 看得见的左边距一样
    lb = logo.getchannel("A").getbbox() or (0, 0, logo.width, logo.height)
    bb = b.getchannel("A").getbbox() or (0, 0, b.width, b.height)
    top, bottom = BRAND_Y + lb[1], BRAND_Y + logo.height + BRAND_GAP + bb[3]
    x = cw - (60 + lb[0])
    for p in a.extra_logo or []:
        ex = Image.open(p).convert("RGBA")
        ex = ex.crop(ex.getchannel("A").getbbox() or (0, 0, ex.width, ex.height))   # 去掉透明留边
        eh = bottom - top
        ex = ex.resize((round(ex.width * eh / ex.height), eh), Image.LANCZOS)
        x -= ex.width
        paste_with_shadow(canvas, ex, (x, top))
        x -= 20

    # 标题 + 副标题，整体底边在安全线以上
    # 标题撑满到接近左右边缘（默认 94% 画布宽），字号再受高度上限约束
    sub_y = int(ch * (a.text_y - a.text_lift))
    subtitle = (a.subtitle if getattr(a, "exact_subtitle", False) else
                cover_subtitle(a.subtitle, getattr(a, "artist_zh", None), getattr(a, "event", None) or default_cover_event(a)))

    compact = getattr(a, "compact_credits", False)
    if compact:
        a.credit_layout_review = {}
        boxes = faces if getattr(a, "preserve_artwork", False) else layout_faces(frame)
        protected = getattr(a, "credit_protected_boxes", ())
        center_offset = float(getattr(a, 'credit_center_offset', 0))
        if not math.isfinite(center_offset) or abs(center_offset) > cw*.08:
            raise ValueError('封面文字横向位移不得超过画布宽度的 8%')
        def translated(rect):
            x, y, w, h = rect
            return x-center_offset, y, w, h
        boxes = [translated(rect) for rect in boxes]
        protected = tuple(translated(rect) for rect in protected)
        if getattr(a, "repair_credit_layout", False):
            brand = translated((brand_x - 12, BRAND_Y - 12, lw + 24, badge_bottom - BRAND_Y + 24))
            placements = repair_credit_layout(a.title, subtitle, title_key, cw, ch,
                faces=boxes, protected_boxes=(*protected, brand), brand_box=brand, review=a.credit_layout_review,
                preferred_bottom=getattr(a, "credit_bottom_fraction", None))
        else:
            placements = compact_credit_layout(a.title, subtitle, title_key, cw, ch,
                getattr(a, "credit_bottom_fraction", None), faces=boxes, protected_boxes=protected,
                requested_offset=getattr(a, "credit_offset_px", None), review=a.credit_layout_review,
                single_line_title=getattr(a, 'single_line_title', False))
        if center_offset:
            a.credit_layout_review['ink_rects'] = [[left+center_offset, top, right+center_offset, bottom]
                for left, top, right, bottom in a.credit_layout_review['ink_rects']]
            if any(left < 0 or right > cw for left, _, right, _ in a.credit_layout_review['ink_rects']):
                raise ValueError('封面文字横移后超出画布')
        for line, face, baseline, stroke, tracking in placements:
            draw_text_tracked(canvas, cw / 2 + center_offset, baseline, line, face, tracking, stroke)
        return canvas.convert("RGB")
    title_stroke = .06
    if getattr(a, 'preserve_artwork', False) and len(a.title) > 35:
        import textwrap
        lines = textwrap.wrap(a.title, width=30, break_long_words=False)
        tf = min((fit_width(line, title_key, int(cw * .89), int(ch * .11)) for line in lines), key=lambda f: f.size)
        for index, line in enumerate(lines):
            baseline = ch * .81 - (len(lines) - 1 - index) * tf.size * 1.25
            draw_text(canvas, (cw / 2, baseline), line, tf, stroke=title_stroke)
        if subtitle:
            sf = fit_width(subtitle, 'sub', int(cw * .90), int(ch * .06))
            draw_text(canvas, (cw / 2, ch * .91), subtitle, sf, stroke=.06)
        return canvas.convert('RGB')

    if shoulder:
        tf = title_font
        title_y = int(ch * .79)
        draw_text(canvas, (cw / 2, title_y), a.title, tf, stroke=title_stroke)
        if subtitle:
            sf = fit_width(subtitle, "sub", int(cw * .90), int(ch * .065))
            subtitle_y = title_y + tf.getbbox(a.title, anchor="ms")[3] - cover_text_box(subtitle, sf)[1] + int(ch * .014)
            subtitle_y = max(int(ch * .865), subtitle_y)
            draw_text_tracked(canvas, cw / 2, subtitle_y, subtitle, sf, 0, .08)
        return canvas.convert("RGB")

    def layout(max_size):
        tf = fit_width(a.title, title_key, int(cw * a.title_width), max_size)
        title_w = ink_width(a.title, tf)
        if not subtitle:
            return tf, None, 0.0, sub_y
        if a.sub_fit == "natural":
            # 居中、只按正常字距调整字号；85% 是宽度上限，不把短文案补字距拉满。
            sub_w = int(title_w * 0.85)
            sf = fit_width(subtitle, "sub", sub_w, tf.size)
            tracking = 0.0
            if sf.size < ch * 0.10:
                # 超短标题（TQG）：字号顶到高度上限也不宽，副标题按 85% 算会小得看不清；字号保底画布高的 10%
                # （和长标题的副标题一样大），宽度最多到画布宽的 85%，可以比标题宽
                sf, tracking = fit_width(subtitle, "sub", int(cw * 0.90), int(ch * 0.10)), 0.0
        else:
            # 副标题和标题左右对齐：先按标题宽度定字号；字号太大就封顶，用字距把宽度拉到和标题一样
            sf = fit_width(subtitle, "sub", title_w, int(tf.size * 0.68))
            tracking = max(0.0, (title_w - ink_width(subtitle, sf)) / max(1, len(subtitle) - 1))
            if sf.size < ch * SUB_MIN:
                # 短标题（Stan、Ribs）配长副标题：按标题宽度排，副标题小得看不清（用户 2026-10-24）；
                # 字号保底，宽度放开到画布的 85%，可以比标题宽
                sf, tracking = fit_width(subtitle, "sub", int(cw * 0.90), int(ch * SUB_MIN)), 0.0
        # 标题基线：默认在副标题上方 1.12 个字号；标题有下伸笔画（Liability 的 y、Girl 的 g）时，
        # 按「副标题字顶 + 描边」和「标题下伸 + 描边」实际算，再留一点空，免得压到第二行
        sub_top = -cover_text_box(subtitle, sf, anchor="ls")[1] + max(2, int(sf.size * 0.08))
        title_desc = max(0, tf.getbbox(a.title, anchor="ls")[3]) + max(2, int(tf.size * 0.06))
        return tf, sf, tracking, min(sub_y - int(sf.size * 1.12), sub_y - sub_top - title_desc - int(ch * 0.012))

    # 标题撑满宽度，必然横跨左上角的 logo + 4K 徽章：字顶不能高过徽章底边，太高就缩小字号（底边位置不变）
    top_limit = badge_bottom + int(ch * 0.03)
    max_size = int(ch * 0.30)
    while True:
        tf, sf, tracking, title_y = layout(max_size)
        top = title_y + tf.getbbox(a.title, anchor="ms")[1]
        if top >= top_limit or max_size <= 40:
            break
        max_size = int(max_size * 0.95)
    # 整块文字在「徽章底边 ~ text_y」之间垂直居中：短标题字大、本来就撑满；长标题（BZRP Music Sessions #53）字小、
    # 块矮，底边对齐的话会沉在最下面，往上挪到中间
    shift = max(0, (top - top_limit) // 2)
    draw_text(canvas, (cw / 2, title_y - shift), a.title, tf)
    if sf:
        draw_text_tracked(canvas, cw / 2, sub_y - shift, subtitle, sf, tracking, 0.08)
    return canvas.convert("RGB")


def contact_sheet(covers, cols=3):
    th = 360
    tw = int(th * covers[0].width / covers[0].height)
    rows = (len(covers) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw + (cols + 1) * 16, rows * th + (rows + 1) * 16), (24, 24, 28))
    d = ImageDraw.Draw(sheet)
    for i, c in enumerate(covers):
        x = 16 + (i % cols) * (tw + 16)
        y = 16 + (i // cols) * (th + 16)
        sheet.paste(c.resize((tw, th), Image.LANCZOS), (x, y))
        d.rounded_rectangle([x + 8, y + th - 52, x + 60, y + th - 8], 8, fill=(0, 0, 0))
        d.text((x + 34, y + th - 30), str(i + 1), font=font("badge", 32), fill=(255, 210, 60), anchor="mm")
    return sheet


def build_parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", required=True)
    p.add_argument("--preserve-artwork", action="store_true", help="AI 母图保持铺满，不缩图补暗底，减轻文字区遮罩")
    p.add_argument("--title", required=True, help="大标题，一般是歌名")
    p.add_argument("--subtitle", help="副标题，如 'Lorde · 中英字幕'")
    p.add_argument("--artist-zh", help="可选中文艺名，补在副标题前，如 埃米纳姆")
    p.add_argument("--event", help="覆盖自动识别的演唱会 / 节目名；MV 默认标注 MV，放在字幕语言之前")
    p.add_argument("--video", help="取帧的视频，默认 posts/<name>/source.mp4（原始 4K）")
    p.add_argument("--scene", choices=list(SCENE_KINDS), default="fans",
                   help="--select scene 时挑哪种画面：fans 球迷氛围（看台、TIFO、旗帜、球场全景，队歌用）；"
                        "stage 舞台效果（灯光、烟火、舞美、剪影、造型，演唱会 / MV 用）")
    p.add_argument("--select", choices=["faces", "scene", "sharp"], default="faces",
                   help="faces（默认）：正脸特写/半身/全身各 --per 张；scene：球迷氛围（看台、TIFO、旗帜、球场全景，队歌用）挑 --n 张；"
                        "sharp：按清晰度挑 --n 张（旧）")
    p.add_argument("--per", type=int, default=4, help="faces 模式每个景别几张")
    p.add_argument("--closeup-min", type=float, default=0.22,
                   help="特写的脸高下限（占画面高），默认 0.22；演唱会转播大特写少，可降到 0.14（半身的上限跟着变）")
    p.add_argument("--no-refine", dest="refine", action="store_false",
                   help="faces 模式不做选帧精修（补挑睁眼帧、重新取景、Qwen 初筛），只用 pick_faces 的结果")
    p.add_argument("--no-screen", dest="screen", action="store_false", help="选帧精修不调 Qwen 初筛（只按清晰度和字的位置挑）")
    p.add_argument("--per-shot", help="faces 模式按景别指定张数，如 closeup=6,half=3,full=3（覆盖 --per）")
    p.add_argument("--n", type=int, default=6, help="scene / sharp 模式候选数量")
    p.add_argument("--at", type=float, action="append", help="指定取帧时间（秒），可多次")
    p.add_argument("--image", action="append", help="用外部图片（专辑封面等）代替视频帧，可多次")
    p.add_argument("--start", type=float, help="只在视频的这一段里挑帧（秒），整场演唱会按单曲取封面用")
    p.add_argument("--end", type=float)
    p.add_argument("--fill", action="append", choices=["extend", "blur", "crop"],
                   help="非 16:9 图片的补齐方式，可多次（每种出一张），默认 extend + blur")
    p.add_argument("--out-dir", help="输出目录，默认 posts/<name>/post/cover")
    p.add_argument("--text-lift", type=float, default=0.0,
                   help="文字整体上移（占画面高度），各景别的默认高度都减去它；底部有遮挡 / 压暗条时用")
    p.add_argument("--text-y", type=float, default=TEXT_Y,
                   help=f"副标题基线占画面高度的比例，越小越靠上（默认 {TEXT_Y}）")
    p.add_argument("--no-sr", dest="sr", action="store_false",
                   help="不做 Real-ESRGAN 高清化（默认对选中的帧做 x4 超分再缩到封面尺寸）")
    p.add_argument("--inpaint-static", action="store_true",
                   help="视频里位置固定的频道台标（四个角，半透明的也行）：自动找出来，取帧后修补掉")
    p.add_argument("--inpaint-corners", action="store_true",
                   help="转播画面两角的歌名 / 台标：只修补文字笔画，不整条压暗；有推广横幅的帧不选")
    p.add_argument("--regrab", action="store_true",
                   help="不重新挑帧：按 out-dir 里已有 frame_*_<秒>s.jpg 的时间点重新高清取帧（底部处理换了时用），再排版")
    p.add_argument("--inpaint-subs", action="store_true",
                   help="画面有烧录字幕时，只把字幕框用周围画面修补掉，保持选定的帧和构图（推荐）")
    p.add_argument("--avoid-subs", action="store_true",
                   help="画面有烧录字幕时，在每个时间点前后 2s 内找没字幕的那一帧（两句之间的空档），不用遮挡（推荐）")
    p.add_argument("--mask-bottom", type=float, default=0.0,
                   help="不裁切，把底部这一比例（如 0.14）模糊压暗来盖住烧录字幕；保持原构图，标题更容易放高（推荐）")
    p.add_argument("--keep-bars", action="store_true",
                   help="保留画面的黑边（默认：宽银幕片源上下有黑边时，取帧先裁到画面内容里居中的 16:9，封面铺满）")
    p.add_argument("--crop-bottom", type=float, default=0.0,
                   help="取帧时先裁掉底部这一比例（如 0.14），用于画面里烧了字幕的搬运视频")
    p.add_argument("--title-width", type=float, default=0.94,
                   help="标题占画布宽度的上限（默认 0.94，接近左右边缘）")
    p.add_argument("--title-font", choices=["sans", "gill", "serif", "cjk"])
    p.add_argument("--sub-fit", choices=["stretch", "natural"], default="natural",
                   help="副标题：natural（默认）正常字距居中；stretch 拉开字距和标题等宽")
    p.add_argument("--recompose", action="store_true",
                   help="只重排文字：用 out-dir 里已有的高清帧（frame_*.jpg）重新生成封面，不重新挑帧、不重新高清化")
    p.add_argument("--extra-logo", action="append", help="右上角额外 logo（png，如 assets/crests/fc_bayern.png），和左上 logo + 4K 徽章等高对齐，可多次")
    p.add_argument("--who", help="主角是谁（外貌描述），初筛时画面主体不是他的排到最后，如 \"Eminem（戴黑色兜帽的白人说唱歌手，不是弹吉他的红发 Ed Sheeran）\"")
    p.add_argument("--logo", default="assets/adele-logo.png")
    p.add_argument("--badge", default="assets/4K60-logo.jpg", help="4K60 徽章图，不存在时用代码画的徽章")
    return p


def compose_pair(frame, argv):
    """一帧排成 16:9 和 4:3 两张封面（排版参数同命令行，如 ["--name", n, "--title", t, "--subtitle", s]）。
    整场封面池（workflow/live/cover_pool.py）给某首歌用池里的帧时调。"""
    a = build_parser().parse_args([str(x) for x in argv])
    return compose(frame, a), compose(crop_ratio(frame, 4 / 3), a)


def main():
    a = build_parser().parse_args()

    video = Path(a.video) if a.video else ROOT / "posts" / a.name / "source.mp4"
    a.fill = a.fill or ["extend", "blur"]
    globals()["CROP_BOTTOM"] = a.crop_bottom
    globals()["WHO"] = a.who
    if not a.keep_bars and not a.image and not a.recompose:
        globals()["CONTENT"] = content_crop(video, a.start, a.end)
        if CONTENT:
            print(f"画面有黑边：取帧先裁到画面内容 {CONTENT}", flush=True)
    globals()["MASK_BOTTOM"] = a.mask_bottom
    globals()["INPAINT_SUBS"] = a.inpaint_subs
    globals()["INPAINT_CORNERS"] = a.inpaint_corners
    if a.inpaint_static:
        # 台标位置每次都要扫整个视频（整场演唱会约 2 分钟）：存在视频旁边，同一个视频再挑封面直接用
        cache = video.resolve().parent / f".{video.resolve().stem}_static_logo_mask.png"
        if cache.exists():
            import cv2
            globals()["STATIC_MASK"] = cv2.imread(str(cache), cv2.IMREAD_GRAYSCALE)
        else:
            globals()["STATIC_MASK"] = static_logo_mask(video)
            if STATIC_MASK is not None:
                import cv2
                cv2.imwrite(str(cache), STATIC_MASK)
        print("固定台标：" + ("找到了，取帧后修补掉" if STATIC_MASK is not None else "没找到"), flush=True)
    out = Path(a.out_dir) if a.out_dir else ROOT / "posts" / a.name / "post" / "cover"
    out.mkdir(parents=True, exist_ok=True)

    if a.regrab:
        for f in sorted(out.glob("frame_*.jpg")):
            m = re.match(r"frame_(?:(closeup|half|full)_)?(\d\d)_([\d.]+)s\.jpg$", f.name)
            if not m:
                continue
            k, t = m[1] or "cover", float(m[3])
            img = grab_hd(video, t, out) if a.sr else grab(video, t)
            img.save(f, quality=95)
            compose(img, a).save(out / f"{k}_{m[2]}.jpg", quality=95)
            compose(crop_ratio(img, 4 / 3), a).save(out / f"{k}_{m[2]}_4x3.jpg", quality=95)
            print(f"{k}_{m[2]}.jpg + 4x3  <- {t:.1f}s（重新取帧）", flush=True)
        return

    if a.recompose:
        groups = {}
        for f in sorted(out.glob("frame_*.jpg")):
            m = re.match(r"frame_(?:(closeup|half|full|scene|pool)_)?(\d\d)_", f.name)
            if not m:
                continue
            k = m[1] or "cover"
            img = Image.open(f).convert("RGB")
            c, c43 = compose(img, a), compose(crop_ratio(img, 4 / 3), a)
            c.save(out / f"{k}_{m[2]}.jpg", quality=95)
            c43.save(out / f"{k}_{m[2]}_4x3.jpg", quality=95)
            groups.setdefault(k, []).append((c, c43))
            print(f"{k}_{m[2]}.jpg + 4x3  <- {f.name}")
        for k, pairs in groups.items():
            stem = "candidates" if k == "cover" else f"candidates_{k}"
            contact_sheet([c for c, _ in pairs], cols=4).save(out / f"{stem}.jpg", quality=92)
            contact_sheet([c for _, c in pairs], cols=4).save(out / f"{stem}_4x3.jpg", quality=92)
        return

    if not a.image and not a.at and a.select == "scene":
        # 球迷氛围（队歌）：Qwen 按看台 / TIFO / 旗帜 / 烟火 / 人群 / 球场全景挑 --n 张
        for f in [*out.glob("scene_*.jpg"), *out.glob("frame_scene_*.jpg")]:
            f.unlink()
        row, row43 = [], []
        label = SCENE_KINDS[a.scene][0]
        for i, (t, sc, why) in enumerate(pick_scenes(video, a.n, t0=a.start, t1=a.end, kind=a.scene), 1):
            img = grab_hd(video, t, out) if a.sr else grab(video, t)
            c, c43 = compose(img, a), compose(crop_ratio(img, 4 / 3), a)
            c.save(out / f"scene_{i:02d}.jpg", quality=95)
            c43.save(out / f"scene_{i:02d}_4x3.jpg", quality=95)
            img.save(out / f"frame_scene_{i:02d}_{t:.1f}s.jpg", quality=95)
            row.append(c)
            row43.append(c43)
            print(f"scene_{i:02d}.jpg + 4x3  <- {t:.1f}s（{label} {sc:.0f} 分：{why}）")
        if row:
            contact_sheet(row, cols=4).save(out / "candidates_scene.jpg", quality=92)
            contact_sheet(row43, cols=4).save(out / "candidates_scene_4x3.jpg", quality=92)
        print(f"候选总图: {out}/candidates_scene(.jpg / _4x3.jpg)")
        return

    if not a.image and not a.at and a.select == "faces":
        # 默认：正脸特写 / 正脸半身 / 正脸全身 各 per 张，每类单独一张候选总图
        if a.closeup_min != 0.22:   # 特写 / 半身的分界
            SHOTS[0] = (*SHOTS[0][:2], a.closeup_min, SHOTS[0][3])
            SHOTS[1] = (*SHOTS[1][:3], a.closeup_min)
        per = {k: a.per for k, *_ in SHOTS}
        for kv in (a.per_shot or "").split(","):
            if "=" in kv:
                k, v = kv.split("=")
                per[k.strip()] = int(v)
        if a.refine:   # 选帧精修：多挑一池 → 补挑睁眼帧 → 重新取景 → Qwen 初筛 → 留 per 张（见「选帧精修」）
            import cv2
            band, src, meta = text_band(a), video_size(video), {}
            print(f"  标题块 {band[0]:.2f}~{band[1]:.2f}（占画面高），片源 {src[0]}x{src[1]}" if band else "  没有标题块")
            picked = pick_faces(video, {k: math.ceil(v * POOL) if v else 0 for k, v in per.items()},
                                t0=a.start, t1=a.end, band=band, src=src, meta=meta)
            det = cv2.FaceDetectorYN.create(str(YUNET), "", (960, 540), 0.8, 0.3, 50)
            pool, opts = {}, {}
            for k, ts in picked.items():
                opts[k] = [refine_moment(video, t, det, band=band, src=src) or [{"t": t, "m": meta[t], "sharp": 0.0}] for t in ts]
            flat = [(k, i) for k in opts for i in range(len(opts[k]))]
            sel = pick_open_eyes([opts[k][i] for k, i in flat]) if a.screen else \
                [max(range(len(opts[k][i])), key=lambda j: opts[k][i][j]["sharp"]) for k, i in flat]
            for (k, i), j in zip(flat, sel):
                if j is None:
                    continue
                x = opts[k][i][j]
                ex, ey, fh, n = x["m"]
                box = reframe_box(src, ex, ey, fh, n, band)
                pool.setdefault(k, []).append({"t": x["t"], "box": box, "sharp": x["sharp"],
                                               "place": band_factor(eye_after(box, ey), band)})
            if a.screen:
                keys = [(k, i) for k, xs in pool.items() for i in range(len(xs))]
                res = screen_frames([(f"{k}:{i}", grab_box(video, pool[k][i]["t"], pool[k][i]["box"])) for k, i in keys])
                for k, i in keys:
                    pool[k][i]["vlm"] = res.get(f"{k}:{i}")
                if WHO:   # 画面主体不是主角（Stan 摇滚名人堂版的 Ed Sheeran 特写）：直接去掉，不拿来凑张数
                    for k in pool:
                        drop = [x for x in pool[k] if (x.get("vlm") or {}).get("main") is False]
                        pool[k] = [x for x in pool[k] if x not in drop]
                        if drop:
                            print(f"  {k}: 去掉 {len(drop)} 张主体不是主角的 {[round(x['t']) for x in drop]}")
            final = select_final(pool, per)
            (out / "pick.json").write_text(json.dumps({"band": band, "src": src, "pool": pool}, ensure_ascii=False, indent=1))
        else:
            final = {k: [{"t": t, "box": None} for t in ts] for k, ts in pick_faces(video, per, t0=a.start, t1=a.end).items()}
        for k, *_ in SHOTS:  # 清掉上一轮的同类产物，免得张数变少时残留旧图
            for f in [*out.glob(f"{k}_*.jpg"), *out.glob(f"frame_{k}_*.jpg")]:
                f.unlink()
        _sheets, _sheets43 = [], []
        for k, label, *_ in SHOTS:
            row, row43 = [], []
            for i, x in enumerate(final.get(k, []), 1):
                t2 = clean_time(video, x["t"]) if a.avoid_subs else x["t"]
                img = grab_hd(video, t2, out, x["box"]) if a.sr else grab(video, t2)
                c, c43 = compose(img, a), compose(crop_ratio(img, 4 / 3), a)
                c.save(out / f"{k}_{i:02d}.jpg", quality=95)
                c43.save(out / f"{k}_{i:02d}_4x3.jpg", quality=95)
                img.save(out / f"frame_{k}_{i:02d}_{t2:.1f}s.jpg", quality=95)
                row.append(c)
                row43.append(c43)
                print(f"{k}_{i:02d}.jpg + 4x3  <- {t2:.1f}s（{label}）")
            if row:
                contact_sheet(row, cols=4).save(out / f"candidates_{k}.jpg", quality=92)
                contact_sheet(row43, cols=4).save(out / f"candidates_{k}_4x3.jpg", quality=92)
        print(f"候选总图: {out}/candidates_closeup|half|full(.jpg / _4x3.jpg)")
        return

    if a.image:
        frames = [(f"{Path(pth).stem}_{m}", load_image(pth, m, out)) for pth in a.image for m in a.fill]
    else:
        times = a.at if a.at else [t for t, _ in pick_frames(video, a.n, t0=a.start, t1=a.end)]
        if a.avoid_subs:
            times = [clean_time(video, t) for t in times]
        if a.sr:
            print(f"Real-ESRGAN 高清化 {len(times)} 帧 ...")
            frames = [(f"{t:.1f}s", grab_hd(video, t, out)) for t in times]
        else:
            frames = [(f"{t:.1f}s", grab(video, t)) for t in times]
    # B 站投稿要两种封面：16:9（1920x1080）和 4:3（1440x1080），4:3 单独排版而不是从 16:9 成品裁
    covers, covers43 = [], []
    for i, (label, img) in enumerate(frames, 1):
        c = compose(img, a)
        c43 = compose(crop_ratio(img, 4 / 3), a)
        c.save(out / f"cover_{i:02d}.jpg", quality=95)
        c43.save(out / f"cover_{i:02d}_4x3.jpg", quality=95)
        img.save(out / f"frame_{i:02d}_{label}.jpg", quality=95)
        covers.append(c)
        covers43.append(c43)
        print(f"cover_{i:02d}.jpg + cover_{i:02d}_4x3.jpg  <- {label}")
    contact_sheet(covers).save(out / "candidates.jpg", quality=92)
    contact_sheet(covers43).save(out / "candidates_4x3.jpg", quality=92)
    print(f"候选总图: {out / 'candidates.jpg'}，{out / 'candidates_4x3.jpg'}")


if __name__ == "__main__":
    main()
