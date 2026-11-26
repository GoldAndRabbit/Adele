"""镜头锦标赛选帧：整首按镜头切分，本地量脸、睁眼、清晰度，镜头内精修，最后让看图模型做相对排名。

    .venv/bin/python -m workflow.cover_shot_pick <源视频> <开始秒> <结束秒> <输出目录> [--title 歌名 --artist 歌手]

1. 扫描：硬件解码每秒 1 帧（640 宽），颜色处理与封面取帧一致（cover_frame_filter）。
2. 切镜头：相邻帧 HSV 直方图相关 + 灰度差突变处切开；每个镜头只留一帧，同机位不挤占名额。
3. 本地打分（Apple Vision，免费）：主唱脸宽、睁眼、脸部清晰度（本首百分位）、脸部亮度、竖裁能否放下脸；
   闭眼直接淘汰。没有够大人脸的镜头单独排「舞台」组，最多 2 个进决赛。
4. 去重：代表帧画面相似（同机位回切）只留分高的；取 8 个镜头进决赛。
5. 精修：每个决赛镜头在代表帧前后 ±1.5 秒按 6 帧/秒细看，取睁眼 × 清晰度最好的一刻。
6. 排名：8 张决赛帧连同用户在封面池标记过的示例一起发给模型，要相对名次而不是绝对分；
   打乱顺序排两遍，名次相加（Borda），模型指出硬伤的帧排除。
"""
import argparse
import io
import json
import random
import re
import subprocess
import tempfile
import threading
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from workflow.cover_eye_review import inspect_eyes
from workflow.vertical_cover import cover_ffmpeg, cover_frame_filter

ROOT = Path(__file__).resolve().parent.parent
FINALISTS = 8
SCENE_SLOTS = 2
MIN_FACE = 0.045          # 主唱脸宽 / 画面宽（身份比对用）
# 召回分档：主唱脸高 / 画面高。全身档下限保证舞台造型里仍看得清脸（720p 下约 50 像素）
TIERS = (("closeup", .25, 1.01), ("half", .12, .25), ("full", .07, .12))
TIER_NAMES = tuple(t for t, *_ in TIERS)
TIER_QUOTA = {"closeup": 3, "half": 9, "full": 8}      # 合计 20：本地只淘汰明确不行的，剩下的一次全交给模型排
REFINE_SPAN = 1.5
REFINE_FPS = 6
EXAMPLES = [("olivia_acl_lclxvyamuce", 4), ("lorde_lolla_chile2026", 2)]

SYSTEM = "你是音乐视频平台的封面编辑，从演唱会原片截图里挑封面底图。"
PROMPT = """这些是 {artist}《{title}》现场同一首歌里不同镜头的候选截图（候选1……候选{n}）。{examples}
目标是做「封面海报」：缩成手机信息流里的小图也一眼抓人，像专业的演唱会 / 专辑海报。请把全部候选从最好到最差排序，按下面的海报美学判断。
【一、构图层次】
- 前景、主体、背景分得开，画面有纵深和层次；主体清楚地从背景里「跳」出来（靠明暗、色彩或虚实对比）
- 背景是干净、有设计感的舞台布景、灯光、LED 画面、烟雾、色块或道具，和人物形成一个整体；构图完整，人物和环境关系协调，有明确的视觉重心，留得出压字空间
- 杂乱、没有层次、背景喧宾夺主的画面（比如身后挤满看不清的人群、杂物、多个同样醒目的元素抢视线）说明构图不成立，排在后面。不用单独判断「是不是观众」，只看整张图像不像一张好海报
- 「本曲风格」（如果给了）是这首歌整段里均匀抽取的画面，体现这首歌的标志性舞台布景、主色调和氛围。能看出这套布景 / 色调的候选优先；只拍到黑场、灯墙、看不出本曲特色的排后面（除非整首歌都是这样）
【二、色彩】
- 色彩对比强、鲜明，有统一的主色调（互补色、强烈的单色光、黑场加高光都可以），有视觉冲击力；灰蒙蒙、颜色混杂、过暗、平淡的排后面
【三、人物识别度】
- 主唱一眼可辨，轮廓清楚，是画面的视觉焦点；伴舞、嘉宾、乐手不抢镜（合唱曲同框可以）
- 姿态自然舒展有型、重心稳：扭身回头、重心歪斜、四肢被拉开的过渡瞬间、弯腰低头、半蹲都不要
- 神态自然放松就好，不需要夸张，不要为了「有表情」而选：嘴大张、正在唱字 / 说话的中间态、眯眼皱眉、咧嘴露齿用力过猛、侧脸半张嘴的瞬间都排后面
- 双眼睁开、眼神自然：翻白眼、眼珠上翻、斜眼、眼神涣散、手挡眉眼的都不要；话筒不挡五官
【四、景别】
- 海报感来自完整的构图：脸占满画面、看不到布景的近景（尤其是头脸被裁掉一部分的侧脸）排在构图完整的半身 / 全身之后，除非整首歌只有近景能看
- 合唱 / 组合 / 多人同台：能把主要的人完整放进画面的优先
清晰不糊、不过暗；主唱在画面中部（横向大约 1/3 到 2/3 之间）不偏到一侧，同框的人不被画面边缘切掉；脸不在画面最底部。
候选里可能混有乐手、伴舞、观众或舞台大屏上的画面：画面主角不是 {artist} 本人（或本曲合唱嘉宾）的，排到最后并列入 reject。
另外把有明显硬伤的候选编号也列入 reject：闭眼、眼神怪异、脸被挡、糊、背影、主唱偏到一侧、
配角（伴舞、嘉宾）头脸被画面边缘切掉或低头趴伏等怪异姿态、姿态别扭难看、画面里有大字幕 / 歌词等文字。
输出 JSON：{{"ranking": [编号从好到差，全部列出], "reject": [编号], "reason": "第一名为什么最好，一句话"}}"""


def run_ffmpeg(src, start, length, fps, width, out_dir, strict=True):
    """抽帧到 out_dir/%05d.jpg。先硬件解码；部分 10-bit / HDR HEVC 硬解会丢帧，帧数不够就改软解重抽。
    strict=False（镜头内精修）时软解仍不够也用已抽到的帧：片尾附近的镜头本来就可能不足 3 秒。"""
    expected = int(length * fps * .9)
    filt = f"fps={fps}," + cover_frame_filter(Path(src), f"scale={width}:-2")
    for hw in (["-hwaccel", "videotoolbox"], []):
        for f in out_dir.glob("*.jpg"):
            f.unlink()
        out_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run([cover_ffmpeg(), "-nostdin", "-v", "fatal", *hw, "-ss", f"{start:.3f}", "-i", str(src),
                        "-t", f"{length:.3f}", "-an", "-vf", filt, "-q:v", "3", "-y", str(out_dir / "%05d.jpg")],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if len(list(out_dir.glob("*.jpg"))) >= expected:
            (out_dir / ".done").touch()
            return
    if strict or not any(out_dir.glob("*.jpg")):
        raise RuntimeError(f"抽帧不完整：{src} {start:.1f}+{length:.1f}s")
    (out_dir / ".done").touch()


def scan(src, start, end, out):
    frames = out / "scan"
    if not (frames / ".done").is_file():
        run_ffmpeg(src, start, end - start, 1, 640, frames)
    # fps=1 第 k 帧（从 1 起）对应 start + k - 1 秒附近
    return [(f, round(start + i, 3)) for i, f in enumerate(sorted(frames.glob("*.jpg")))]


_FACE = threading.local()


def face_models():
    """YuNet 检测 + SFace 特征（和 make_cover 用同一套模型）。OpenCV DNN 不能跨线程共用，每个线程各加载一份。"""
    if not hasattr(_FACE, "det"):
        models = ROOT / "models" / "yunet"
        _FACE.det = cv2.FaceDetectorYN.create(str(models / "face_detection_yunet_2023mar.onnx"), "", (640, 360), .7, .3, 50)
        _FACE.rec = cv2.FaceRecognizerSF.create(str(models / "face_recognition_sface_2021dec.onnx"), "")
    return _FACE.det, _FACE.rec


def brighten(bgr):
    """暗场提亮（gamma 0.5），只用于检测，不改原图。"""
    lut = np.array([((i / 255) ** .5) * 255 for i in range(256)], dtype=np.uint8)
    return cv2.LUT(bgr, lut)


def largest_face_feature(path):
    """整张图里最大那张脸的 SFace 特征（暗图先提亮）；没有脸返回 None。"""
    bgr = cv2.imread(str(path))
    if bgr is None:
        return None
    if bgr.shape[1] > 1280:
        bgr = cv2.resize(bgr, (1280, int(bgr.shape[0] * 1280 / bgr.shape[1])))
    det, rec = face_models()
    for img in (bgr, brighten(bgr)):
        det.setInputSize((img.shape[1], img.shape[0]))
        _, found = det.detect(img)
        if found is not None and len(found):
            f = max(found, key=lambda x: x[2] * x[3])
            feat = rec.feature(rec.alignCrop(img, f)).flatten()
            return feat / (np.linalg.norm(feat) + 1e-9)
    return None


def gaze_problem(face):
    """瞳孔位置判断眼神：眼珠上翻（平均纵向 ≥ 0.72）或斜到眼角（平均横向 ≤ 0.18 / ≥ 0.82）。眼睛太窄时不判。"""
    pupils = [p for p, a in ((face.get("left_pupil"), face.get("left_eye")), (face.get("right_pupil"), face.get("right_eye")))
              if p and a is not None and a >= .15]
    if not pupils:
        return None
    x = sum(p[0] for p in pupils) / len(pupils)
    y = sum(p[1] for p in pupils) / len(pupils)
    if y >= .72:
        return "眼珠上翻"
    if x <= .18 or x >= .82:
        return "斜眼"
    return None


def lead_check(path, ref_feats=()):
    """按身份认主唱（和本人参照最像的脸，没有参照时取最大的脸），再查构图和眼神。
    返回 {"ok": bool | None, "reasons": [...], "sim": 主唱和参照的相似度}；画面里没有脸时 ok=None（舞台镜头，交给排序）。"""
    bgr = cv2.imread(str(path))
    faces, seen, _ = detect_faces(path, bgr)
    faces = [f for f in faces if f["width"] >= .03]
    if not faces:
        return {"ok": None, "reasons": [], "sim": None}
    det, rec = face_models()
    h, w = seen.shape[:2]
    det.setInputSize((w, h))
    _, found = det.detect(seen)
    for f in faces:
        f["feat"] = None
        best = .2
        for y in (found if found is not None else []):
            x0, y0, fw, fh = [float(v) for v in y[:4]]
            ax0, ay0, ax1, ay1 = f["x"] * w, f["y"] * h, (f["x"] + f["width"]) * w, (f["y"] + f["height"]) * h
            ix = max(0, min(ax1, x0 + fw) - max(ax0, x0))
            iy = max(0, min(ay1, y0 + fh) - max(ay0, y0))
            iou = ix * iy / ((ax1 - ax0) * (ay1 - ay0) + fw * fh - ix * iy + 1e-9)
            if iou > best:
                feat = rec.feature(rec.alignCrop(seen, y)).flatten()
                f["feat"], best = feat / (np.linalg.norm(feat) + 1e-9), iou
    reasons = []
    lead, sim = faces[0], None
    if len(ref_feats):
        scored = [(max(float(f["feat"] @ g) for g in ref_feats), f) for f in faces if f["feat"] is not None]
        if scored:
            sim, cand = max(scored, key=lambda x: x[0])
            if sim >= .2:
                lead = cand
            elif faces[0]["feat"] is not None and faces[0]["height"] >= TIERS[-1][1]:
                reasons.append("主角不是本人")
    cx = lead["x"] + lead["width"] / 2
    # 多人同框（合唱 / 组合 / 带伴舞）：只要这一组人整体居中就算居中，不要求主唱本人站在正中
    group = [f for f in faces if f["width"] >= .6 * lead["width"]]
    if len(group) >= 2:
        left = min(f["x"] for f in group)
        right = max(f["x"] + f["width"] for f in group)
        group_ok = .3 <= (left + right) / 2 <= .7 and left > .02 and right < .98
    else:
        group_ok = False
    if not (.35 <= cx <= .65 or group_ok):
        reasons.append("主唱偏一侧")
    if lead["x"] < .01 or lead["x"] + lead["width"] > .99 or lead["y"] < .005 or lead["y"] + lead["height"] > .99:
        reasons.append("主唱脸被切")
    others = [f for f in faces if f is not lead]
    if any(f["width"] > 1.15 * lead["width"] for f in others):
        reasons.append("别人比主唱大")
    for f in [lead] + [f for f in others if f["width"] >= .75 * lead["width"]]:
        g = gaze_problem(f)
        if g:
            reasons.append(g + ("" if f is lead else "（同框的人）"))
    if any(f["width"] >= .6 * lead["width"] and (f["x"] < .01 or f["x"] + f["width"] > .99 or f["y"] + f["height"] > .99)
           for f in others):
        reasons.append("同框的人脸被切")
    if lead.get("check_closed"):
        reasons.append("闭眼")
    box = {k: lead[k] for k in ("x", "y", "width", "height")}
    return {"ok": not reasons, "reasons": reasons, "sim": sim, "lead": box}


EYE_PROMPT = """下面 {n} 张是演唱会画面里主唱脸部的放大图（脸{{k}}）。逐张判断眼神能不能用在封面上：
可以：双眼睁开，自然看向前方、镜头、观众或斜前方，神情自然。
不行：闭眼或半闭、翻白眼、眼珠上翻、斜到眼角、两眼方向不一致、眼神涣散呆滞、被手或话筒挡住眼睛、看不清眼睛。
输出 JSON：{{"items": [{{"id": 编号, "ok": true/false, "why": "一句话"}}]}}"""


def face_crop(path, box, size=384):
    """主唱脸外扩一倍的正方形放大图。"""
    im = Image.open(path).convert("RGB")
    w, h = im.size
    cx, cy = (box["x"] + box["width"] / 2) * w, (box["y"] + box["height"] / 2) * h
    half = max(box["width"] * w, box["height"] * h)
    crop = im.crop((int(cx - half), int(cy - half), int(cx + half), int(cy + half))).resize((size, size))
    b = io.BytesIO()
    crop.save(b, "JPEG", quality=90)
    return b.getvalue()


def eye_review(items, label="眼神复核"):
    """items: [(图片路径, 主唱框)]，一次调用判断每张的眼神；返回 [(ok, why)]。没框的（舞台镜头）直接算通过。"""
    from workflow.llm import vision_json
    idx = [k for k, (_, box) in enumerate(items) if box]
    out = [(True, "无人脸")] * len(items)
    if not idx:
        return out
    payload = [(f"脸{n + 1}", face_crop(items[k][0], items[k][1])) for n, k in enumerate(idx)]
    try:
        r = vision_json("你是严格的封面人像审核员。", EYE_PROMPT.format(n=len(idx)), payload, label=label)
    except RuntimeError as e:
        if "DataInspectionFailed" not in str(e):
            raise
        bad = set(blocked_images(payload, label))
        for n, k in enumerate(idx):
            if f"脸{n + 1}" in bad:
                out[k] = (False, "内容审核拦下，未能复核")
        rest = [k for n, k in enumerate(idx) if f"脸{n + 1}" not in bad]
        sub = eye_review([items[k] if k in rest else (None, None) for k in range(len(items))], label) if rest else out
        return [sub[k] if k in rest else out[k] for k in range(len(items))]
    got = {}
    for x in r.get("items") or []:
        n = int(re.sub(r"\D", "", str(x.get("id", ""))) or 0)
        if 1 <= n <= len(idx):
            got[idx[n - 1]] = (x.get("ok") is True, x.get("why", ""))
    for k in idx:
        out[k] = got.get(k, (False, "未返回判断"))
    return out


def lead_feature(bgr, lead):
    """在 YuNet 结果里找和 Apple Vision 主唱框重叠最多的脸，返回归一化的 SFace 特征；找不到返回 None。"""
    det, rec = face_models()
    h, w = bgr.shape[:2]
    det.setInputSize((w, h))
    _, found = det.detect(bgr)
    if found is None:
        return None
    lx0, ly0 = lead["x"] * w, lead["y"] * h
    lx1, ly1 = lx0 + lead["width"] * w, ly0 + lead["height"] * h
    best, best_iou = None, .2
    for f in found:
        x0, y0, fw, fh = [float(v) for v in f[:4]]
        ix = max(0, min(lx1, x0 + fw) - max(lx0, x0))
        iy = max(0, min(ly1, y0 + fh) - max(ly0, y0))
        inter = ix * iy
        iou = inter / ((lx1 - lx0) * (ly1 - ly0) + fw * fh - inter + 1e-9)
        if iou > best_iou:
            best, best_iou = f, iou
    if best is None:
        return None
    feat = rec.feature(rec.alignCrop(bgr, best)).flatten()
    return feat / (np.linalg.norm(feat) + 1e-9)


def detect_faces(path, bgr):
    try:
        faces = inspect_eyes(Path(path))
    except Exception:  # noqa: BLE001
        faces = []
    if faces or float(bgr.mean()) >= 70:
        return faces, bgr, False
    # 暗场：Apple Vision 常漏检，提亮后再看一次
    with tempfile.NamedTemporaryFile(suffix=".jpg") as tmp:
        lit = brighten(bgr)
        cv2.imwrite(tmp.name, lit)
        try:
            faces = inspect_eyes(Path(tmp.name))
        except Exception:  # noqa: BLE001
            faces = []
    return faces, lit, bool(faces)


def measure(path, identity=False):
    """一帧的本地指标：主唱脸（最大的脸）、睁眼、脸部清晰度和亮度、整帧色彩；identity=True 时附上主唱脸特征。"""
    bgr = cv2.imread(str(path))
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(bgr, (160, 90))
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1, 2], None, [8, 8, 8], [0, 180, 0, 256, 0, 256])
    cv2.normalize(hist, hist)
    row = {"hist": hist, "thumb": cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32),
           "frame_sharp": float(cv2.Laplacian(gray, cv2.CV_32F).var()),
           "color": float(np.mean(hsv[..., 1])), "faces": []}
    faces, seen, lit = detect_faces(path, bgr)
    row["faces"] = faces
    if not faces:
        return row
    lead = faces[0]
    x0, y0 = int(lead["x"] * w), int(lead["y"] * h)
    x1, y1 = int((lead["x"] + lead["width"]) * w), int((lead["y"] + lead["height"]) * h)
    roi = gray[max(0, y0):max(y0 + 1, y1), max(0, x0):max(x0 + 1, x1)]
    if roi.size < 16:
        return row
    roi = cv2.resize(roi, (128, max(8, int(128 * roi.shape[0] / max(1, roi.shape[1])))))
    eyes = [e for e in (lead["left_eye"], lead["right_eye"]) if e is not None]
    # 主唱脸下方 1.5 个脸高的躯干区域颜色，用来判断邻曲是不是同一套服装
    tx0, tx1 = max(0, x0 - (x1 - x0) // 2), min(w, x1 + (x1 - x0) // 2)
    ty0, ty1 = min(h - 1, y1 + (y1 - y0) // 4), min(h, y1 + int(1.5 * (y1 - y0)))
    torso = None
    if ty1 - ty0 > 4 and tx1 - tx0 > 4:
        th = cv2.calcHist([cv2.cvtColor(bgr[ty0:ty1, tx0:tx1], cv2.COLOR_BGR2HSV)], [0, 1], None, [12, 8], [0, 180, 0, 256])
        cv2.normalize(th, th)
        torso = th
    row.update(lead=lead, face_w=lead["width"], face_h=lead["height"], face_cx=lead["x"] + lead["width"] / 2,
               face_cy=lead["y"] + lead["height"] / 2,
               face_sharp=float(cv2.Laplacian(roi.astype(np.float32), cv2.CV_32F).var()),
               face_light=float(roi.mean()), eye=min(eyes) if eyes else None, lit=lit, torso=torso,
               closed=lead["check_closed"] or any(f["check_closed"] for f in faces[1:]
                                                  if f["width"] >= max(.6 * lead["width"], .09)),
               rival=max([f["width"] for f in faces[1:]] or [0]) / lead["width"],
               crowd=sum(1 for f in faces if f["width"] >= .5 * lead["width"]),
               group_cx=group_center(faces, lead),
               edge=lead["x"] < .01 or lead["x"] + lead["width"] > .99 or lead["y"] < .01)
    if identity and lead["height"] >= TIERS[-1][1]:
        row["feat"] = lead_feature(seen, lead)
        # 多人同框时最大的脸不一定是主唱：把差不多大的脸（最多 3 张）的特征都留着，认主唱时任何一张匹配就算
        row["feats"] = [f for f in (lead_feature(seen, x) for x in faces[:3] if x["width"] >= .6 * lead["width"])
                        if f is not None]
    return row


def group_center(faces, lead):
    """多人同框（≥ 2 张差不多大的脸）时整组脸的横向中心；单人返回 None。"""
    group = [f for f in faces if f["width"] >= .6 * lead["width"]]
    if len(group) < 2:
        return None
    left = min(f["x"] for f in group)
    right = max(f["x"] + f["width"] for f in group)
    return (left + right) / 2 if left > .02 and right < .98 else None


def centered(cx, group_cx):
    """主唱居中，或整组人居中（合唱 / 组合 / 带伴舞）。"""
    return .3 <= cx <= .7 or (group_cx is not None and .3 <= group_cx <= .7)


def identify(rows):
    """主唱身份：主唱脸特征贪心聚类（余弦 ≥ 0.4），权重 = 出现次数 × 平均脸宽；
    权重 ≥ 最大者 30% 且出现 ≥ 3 次的算演唱者（合唱可有多人）。只出现一两次的观众脸标 not_lead。
    没取到特征的帧（侧脸等）不判。返回演唱者中心特征列表。"""
    items = [r for r in rows if r.get("feat") is not None]
    clusters = []
    for r in items:
        for c in clusters:
            if float(r["feat"] @ c["center"]) >= .4:
                c["rows"].append(r)
                c["center"] = c["center"] + (r["feat"] - c["center"]) / len(c["rows"])
                c["center"] /= np.linalg.norm(c["center"]) + 1e-9
                break
        else:
            clusters.append({"rows": [r], "center": r["feat"].copy()})
    if not clusters:
        return []
    for c in clusters:
        c["w"] = len(c["rows"]) * float(np.mean([r["face_w"] for r in c["rows"]]))
    top = max(c["w"] for c in clusters)
    leads = [c for c in clusters if c["w"] >= .3 * top and len(c["rows"]) >= 3]
    if not leads:
        return []
    centers = [c["center"] for c in leads]
    for c in clusters:
        # 观众一般只闪过一两次；出现 3 次以上的多半是同台的人或灯光变化下的主唱，交给排序判断
        if all(c is not x for x in leads) and len(c["rows"]) <= 2:
            for r in c["rows"]:
                if (max(float(r["feat"] @ m) for m in centers) < .3
                        and all(max(float(f @ m) for m in centers) < .35 for f in r.get("feats", []))):
                    r["not_lead"] = True
    return [c["center"] for c in leads]


def percentile(values):
    order = np.argsort(np.argsort(values))
    return order / max(1, len(values) - 1)


def tier_of(r):
    h = r.get("face_h", 0)
    return next((name for name, lo, hi in TIERS if lo <= h < hi), "scene")


def score_rows(rows):
    """按档打分：近景 / 半身 / 全身各自在档内比清晰度、睁眼、亮度，脸大不再跨档占优；
    脸太小或没有脸的算舞台镜头（只在三档都不够时补位）。"""
    for r in rows:
        r["group"] = tier_of(r)
    for name in TIER_NAMES + ("scene",):
        group = [r for r in rows if r["group"] == name]
        if not group:
            continue
        if name == "scene":
            sharp = percentile([r["frame_sharp"] for r in group])
            color = percentile([r["color"] for r in group])
            for r, a, c in zip(group, sharp, color):
                r["score"] = .6 * a + .4 * c
            continue
        sharp = percentile([r["face_sharp"] for r in group])
        colorful = percentile([r["color"] for r in group])
        for r, a, col in zip(group, sharp, colorful):
            r["sharp_pct"] = float(a)
            if (r["closed"] or r["edge"] or not centered(r["face_cx"], r.get("group_cx")) or r["face_cy"] > .72
                    or r.get("not_lead") or r.get("crowd", 1) >= 4):
                r["score"] = None
                continue
            eye = min(1, (r["eye"] or 0) / .3)
            light = 1 if 45 <= r["face_light"] <= 225 else .5 if r["face_light"] >= 25 else .2
            # 海报感的两个软信号（只加分，不排除任何画面）：色彩鲜明（档内饱和度百分位）、
            # 主体和背景明暗对比（脸部亮度与整帧平均亮度之差，差得越大主体越「跳」出来）
            pop = min(1.0, abs(r["face_light"] - float(r["thumb"].mean())) / 80)
            r["score"] = (.35 * r["sharp_pct"] + .2 * eye + .15 * light + .15 * float(col) + .15 * pop
                          - (.15 if r["rival"] >= .9 and r.get("group_cx") is None else 0))


def shots(rows):
    """相邻帧直方图相关低于 0.6 或灰度平均差超过 28 处切开。"""
    out, cur = [], [rows[0]]
    for a, b in zip(rows, rows[1:]):
        corr = cv2.compareHist(a["hist"], b["hist"], cv2.HISTCMP_CORREL)
        diff = float(np.mean(np.abs(a["thumb"] - b["thumb"])))
        if corr < .6 or diff > 28:
            out.append(cur)
            cur = []
        cur.append(b)
    out.append(cur)
    return out


def finalists(rows, quota=None, scene_slots=0, min_people=3):
    """每个镜头留一帧，按档取名额（默认 近景 12 / 半身 10 / 全身 8）；某档不够时名额让给其他档。
    三档合计少于 min_people 个时才用舞台镜头补（最多 scene_slots，至少 3）。"""
    quota = quota or TIER_QUOTA
    best = []
    for shot in shots(rows):
        ok = [r for r in shot if r.get("score") is not None]
        if ok:
            pick = max(ok, key=lambda r: r["score"])
            best.append(dict(pick, shot_len=len(shot)))

    def similar(r, chosen):
        return any(cv2.compareHist(r["hist"], c["hist"], cv2.HISTCMP_CORREL) > .93 and abs(r["t"] - c["t"]) < 40
                   for c in chosen)

    chosen, spare = [], []
    for name in TIER_NAMES:
        taken = 0
        for r in sorted([r for r in best if r["group"] == name], key=lambda r: -r["score"]):
            if similar(r, chosen):
                continue
            if taken < quota.get(name, 0):
                chosen.append(r)
                taken += 1
            else:
                spare.append(r)
    total = sum(quota.values())
    for r in sorted(spare, key=lambda r: (r["group"] == "closeup", -r["score"])):
        if len(chosen) >= total:
            break
        chosen.append(r)
    if len(chosen) < min_people:
        scenes = sorted([r for r in best if r["group"] == "scene"], key=lambda r: -r["score"])
        chosen += scenes[:max(8, scene_slots)]
    return chosen


def refine(src, row, out, index=None):
    """代表帧前后 ±1.5 秒细看，取睁眼 × 清晰度最好的一刻。"""
    src = row.get("src") or src       # 邻曲补位的镜头可能来自另一个片源
    d = Path(row.get("out") or out) / f"refine_{row['t']:.1f}"
    if not (d / ".done").is_file():
        run_ffmpeg(src, max(0, row["t"] - REFINE_SPAN), 2 * REFINE_SPAN, REFINE_FPS, 1280, d, strict=False)
    t0 = max(0, row["t"] - REFINE_SPAN)
    cands = []
    for i, f in enumerate(sorted(d.glob("*.jpg"))):
        m = measure(f)
        m.update(file=f, t=round(t0 + i / REFINE_FPS, 3))
        cands.append(m)
    if not cands:
        return dict(row, refined=row["file"])
    if row["group"] in TIER_NAMES:
        ok = [m for m in cands if m.get("face_w", 0) >= .75 * row["face_w"] and not m.get("closed")
              and centered(m.get("face_cx", 0), m.get("group_cx"))]
        if ok:
            top = max(m["face_sharp"] for m in ok)
            ok = [m for m in ok if m["face_sharp"] >= .6 * top]
            best = max(ok, key=lambda m: (m["eye"] or 0) * (m["face_sharp"] / top) ** .5)
            return dict(row, t=best["t"], refined=best["file"], eye=best["eye"])
        return dict(row, refined=row["file"])
    best = max(cands, key=lambda m: m["frame_sharp"])
    return dict(row, t=best["t"], refined=best["file"])


def thumb_hist(path):
    small = cv2.resize(cv2.imread(str(path)), (160, 90))
    hist = cv2.calcHist([cv2.cvtColor(small, cv2.COLOR_BGR2HSV)], [0, 1, 2], None, [8, 8, 8], [0, 180, 0, 256, 0, 256])
    cv2.normalize(hist, hist)
    return hist, cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)


def refine_unique(src, chosen, out, n):
    """逐个精修，丢掉与已留镜头重复的：时间差 < 2 秒，或 20 秒内画面几乎一样（灯光变化被误切开的同一镜头）。"""
    kept = []
    for r in chosen:
        x = refine(src, r, out)
        x["rhist"], x["rthumb"] = thumb_hist(x["refined"])
        if any(abs(x["t"] - k["t"]) < 2 or (abs(x["t"] - k["t"]) < 20 and
               cv2.compareHist(x["rhist"], k["rhist"], cv2.HISTCMP_CORREL) > .9 and
               float(np.mean(np.abs(x["rthumb"] - k["rthumb"]))) < 14) for k in kept):
            continue
        kept.append(x)
        if len(kept) >= n:
            break
    return kept


MOMENT_SPAN = 4.0          # 镜头内找时刻：代表帧前后各看几秒（只取画面仍是同一机位的帧）
MOMENT_FPS = 4
MOMENTS_PER_SHOT = 6
STRIP_FONT = "/System/Library/Fonts/STHeiti Medium.ttc"
EXPR_PROMPT = """每张长条图是同一个镜头里不同时刻的截图，从左到右编号 1、2、3……（编号写在每格左上角）。
请为每个镜头选出最适合做演唱会封面的一格：最自然、最好看、不别扭的那一格。
- 选：神态自然放松（平静、自然微笑、自然看向前方或镜头）、姿态舒展稳定、脸和身体都清楚、动作不处在半途
- 不选：正唱字 / 说话中间的僵硬嘴型（半张不张、嘴唇拉伸、牙齿变形）、嘴大张、眯眼皱眉、用力过猛的表情、眨眼或半闭眼、表情空白呆滞、被话筒或手挡住五官
- 不选：扭身回头、重心歪斜、四肢被拉开的过渡动作、弯腰低头、半蹲这类难看的姿态
- 不要为了「有表情」而选；几格都差不多时，选脸最清楚、姿态最自然的那格
只能选该镜头条图里有的编号。
输出 JSON：{{"items": [{{"shot": 镜头序号, "frame": 编号, "why": "一句话"}}]}}"""


def shot_moments(src, row, out, k=MOMENTS_PER_SHOT, bounds=None):
    """整个镜头按 4 帧/秒细看，留下最多 k 个睁眼、清晰、构图合格的时刻（间隔 ≥ 0.75 秒）。
    返回 (时刻列表按时间排序, 代表帧所在的下标)。表情由 expression_pick 比，这里只做本地筛选。"""
    rep = measure(row["refined"])
    rep.update(file=row["refined"], t=row["t"], rep=True)
    if row.get("from") and not row.get("src"):
        return [rep], 0
    src = row.get("src") or src
    t0 = max(0.0, row["t"] - MOMENT_SPAN)
    d = Path(row.get("out") or out) / f"moments_{row['t']:.1f}"
    if not (d / ".done").is_file():
        run_ffmpeg(src, t0, 2 * MOMENT_SPAN, MOMENT_FPS, 960, d, strict=False)
    base_hist, base_thumb = thumb_hist(row["refined"])
    tier = row.get("group") in TIER_NAMES
    found = []
    for i, f in enumerate(sorted(d.glob("*.jpg"))):
        t = round(t0 + i / MOMENT_FPS, 3)
        if abs(t - row["t"]) < .4:
            continue                       # 代表帧附近已有
        if bounds and not bounds[0] <= t < bounds[1]:
            continue                       # 不越过这首歌的起止（正式封面流程要求参考帧在歌曲范围内）
        hist, thumb = thumb_hist(f)
        if (cv2.compareHist(hist, base_hist, cv2.HISTCMP_CORREL) < .75
                or float(np.mean(np.abs(thumb - base_thumb))) > 30):
            continue                       # 已经切到别的机位
        m = measure(f)
        m.update(file=f, t=t)
        if tier and (m.get("face_w", 0) < .7 * row.get("face_w", 0) or m.get("closed") or m.get("edge")
                     or not centered(m.get("face_cx", 0), m.get("group_cx"))):
            continue
        found.append(m)
    key = (lambda m: (m.get("eye") or .1) * m.get("face_sharp", 1)) if tier else (lambda m: m["frame_sharp"])
    chosen = [rep]
    for m in sorted(found, key=key, reverse=True):
        if len(chosen) >= k:
            break
        if all(abs(m["t"] - c["t"]) >= .75 for c in chosen):
            chosen.append(m)
    chosen.sort(key=lambda m: m["t"])
    return chosen, next(n for n, m in enumerate(chosen) if m.get("rep"))


def strip_image(moments, tile=240):
    """一个镜头的所有时刻拼成一条：有主唱脸的取脸部放大，没有就取整帧；每格左上角写编号。"""
    tiles = []
    for n, m in enumerate(moments, 1):
        im = Image.open(m["file"]).convert("RGB")
        box = m.get("lead")
        if box and m.get("group_cx") is None and m.get("face_h", 0) >= .25:     # 只有近景才裁脸；半身 / 全身看整帧，姿态才看得见
            w, h = im.size
            cx, cy = (box["x"] + box["width"] / 2) * w, (box["y"] + box["height"] / 2) * h
            half = max(box["width"] * w, box["height"] * h) * 1.3
            im = im.crop((int(cx - half), int(cy - half), int(cx + half), int(cy + half))).resize((tile, tile))
        else:
            im = ImageOps.fit(im, (int(tile * 16 / 9), tile))
        d = ImageDraw.Draw(im)
        d.text((8, 4), str(n), font=ImageFont.truetype(STRIP_FONT, 30), fill="#ffe14d", stroke_width=3, stroke_fill="black")
        tiles.append(im)
    out = Image.new("RGB", (sum(t.width for t in tiles) + 4 * (len(tiles) - 1), tile), "#000000")
    x = 0
    for t in tiles:
        out.paste(t, (x, 0))
        x += t.width + 4
    b = io.BytesIO()
    out.save(b, "JPEG", quality=88)
    return b.getvalue()


def expression_pick(shots, label="表情挑帧"):
    """shots: [(时刻列表, 代表帧下标)]；一次调用比较每个镜头里的各时刻，返回每个镜头选中的下标（失败时用代表帧）。"""
    from workflow.llm import vision_json
    default = [rep for _, rep in shots]
    todo = [k for k, (ms, _) in enumerate(shots) if len(ms) > 1]
    if not todo:
        return default
    payload = [(f"镜头{n + 1}（共{len(shots[k][0])}格）", strip_image(shots[k][0])) for n, k in enumerate(todo)]
    try:
        r = vision_json("你是演唱会封面编辑，专门挑人物表情。", EXPR_PROMPT, payload, label=label)
    except RuntimeError as e:
        if "DataInspectionFailed" not in str(e):
            raise
        return default
    picked = list(default)
    for x in r.get("items") or []:
        n = int(re.sub(r"\D", "", str(x.get("shot", ""))) or 0)
        f = int(re.sub(r"\D", "", str(x.get("frame", ""))) or 0)
        if 1 <= n <= len(todo) and 1 <= f <= len(shots[todo[n - 1]][0]):
            picked[todo[n - 1]] = f - 1
    return picked


def jpeg(path, box):
    im = ImageOps.contain(Image.open(path).convert("RGB"), box)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    return b.getvalue()


def examples():
    out = []
    for slug, n in EXAMPLES:
        d = ROOT / "concerts" / slug / "cover_pool"
        marked = json.loads((d / "marked.json").read_text()) if (d / "marked.json").is_file() else []
        out += [d / f for f in marked if (d / f).is_file()][:n]
    return out


def style_strip(scan_dir, n=8, tile=(320, 180)):
    """本曲风格图：整首歌的扫描帧里均匀取 n 帧拼成 4 列一张（含没有人脸的帧），让模型看到这首歌的布景、色调和氛围。"""
    files = sorted(Path(scan_dir).glob("*.jpg")) if Path(scan_dir).is_dir() else []
    if len(files) < 4:
        return None
    pick = [files[int((k + .5) * len(files) / n)] for k in range(min(n, len(files)))]
    cols = 4
    rows = (len(pick) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tile[0], rows * tile[1]), "#000000")
    for k, f in enumerate(pick):
        sheet.paste(ImageOps.fit(Image.open(f).convert("RGB"), tile), ((k % cols) * tile[0], (k // cols) * tile[1]))
    b = io.BytesIO()
    sheet.save(b, "JPEG", quality=85)
    return b.getvalue()


CLOSEUP_PENALTY = 4        # 排名结束后近景扣的分（两遍各 0–10 分，约等于每遍低 2 名）：近景看不出布景，不如构图完整的中景


def blocked_images(items, label):
    """内容审核会因为一张图拒掉整批：对半拆开单独发一句简单问题，找出被拦的那几张。items: [(标签, bytes)]。"""
    from workflow.llm import vision_json
    if not items:
        return []
    try:
        vision_json("你是图片检查员。", '这些图片能看清吗？输出 JSON {"ok": true}', items, label=f"{label} 审核排查")
        return []
    except Exception as e:  # noqa: BLE001
        if "DataInspectionFailed" not in str(e):
            raise
    if len(items) == 1:
        return [items[0][0]]
    half = len(items) // 2
    return blocked_images(items[:half], label) + blocked_images(items[half:], label)


def tournament(cands, title, artist, seed=0, identity=(), style=None):
    """两遍相对排名。内容审核拦下时把被拦的图（示例 / 本人参照 / 候选）找出来剔除后重排；
    被剔除的候选排在最后并记一次硬伤。"""
    from workflow.llm import vision_json
    refs = examples()
    identity = list(identity)
    try:
        return _tournament(cands, title, artist, seed, identity, refs, vision_json, style)
    except RuntimeError as e:
        if "DataInspectionFailed" not in str(e):
            raise
    items = [("本曲风格", style)] if style else []
    items += [(f"示例{k}", jpeg(p, (512, 288))) for k, p in enumerate(refs)]
    items += [(f"本人{k}", jpeg(p, (640, 360))) for k, p in enumerate(identity)]
    items += [(f"候选{k}", jpeg(c["refined"], (768, 432))) for k, c in enumerate(cands)]
    bad = set(blocked_images(items, f"镜头排名 {title}"))
    if "本曲风格" in bad:
        style = None
    refs = [p for k, p in enumerate(refs) if f"示例{k}" not in bad]
    identity = [p for k, p in enumerate(identity) if f"本人{k}" not in bad]
    keep = [k for k in range(len(cands)) if f"候选{k}" not in bad]
    if not keep:
        raise RuntimeError(f"{title}: 全部候选都被内容审核拦下")
    order, points, rejects, reasons = _tournament([cands[k] for k in keep], title, artist, seed, identity, refs, vision_json, style)
    order = [keep[k] for k in order] + [k for k in range(len(cands)) if k not in keep]
    points = {keep[k]: v for k, v in points.items()} | {k: 0.0 for k in range(len(cands)) if k not in keep}
    rejects = {keep[k]: v for k, v in rejects.items()} | {k: 2 for k in range(len(cands)) if k not in keep}
    reasons.append(f"内容审核拦下 {len(bad)} 张图，已剔除后重排")
    return order, points, rejects, reasons


def _tournament(cands, title, artist, seed, identity, refs, vision_json, style=None):
    note = (f"\n前面 {len(refs)} 张「示例」是这位编辑以前亲手选中的其他演唱会封面，体现他的审美偏好（不是本曲候选，不参与排序）。"
            if refs else "")
    if identity:
        note += (f"\n「本人」{len(identity)} 张是同一场演出里已确认的 {artist} 本人画面，用来辨认主唱长相和服装；"
                 "候选主角和本人不是同一个人的（乐手、伴舞、观众自拍等），排到最后并列入 reject。")
    if style:
        note += "\n「本曲风格」是这首歌整段里均匀抽取的 8 帧拼图（不是候选，不参与排序），用来看这首歌的标志性布景、主色调和氛围。"
    n = len(cands)
    points = {i: 0.0 for i in range(n)}
    rejects, reasons = {i: 0 for i in range(n)}, []
    rng = random.Random(seed)
    for rnd in range(2):
        order = list(range(n))
        rng.shuffle(order)
        payload = [("本曲风格", style)] if style else []
        payload += [(f"示例{k + 1}", jpeg(p, (512, 288))) for k, p in enumerate(refs)]
        payload += [(f"本人{k + 1}", jpeg(p, (640, 360))) for k, p in enumerate(identity)]
        payload += [(f"候选{k + 1}", jpeg(cands[i]["refined"], (768, 432))) for k, i in enumerate(order)]
        r = vision_json(SYSTEM, PROMPT.format(artist=artist, title=title, n=n, examples=note), payload,
                        label=f"镜头排名 {title} 第{rnd + 1}遍")
        ranking = [int(re.sub(r"\D", "", str(x)) or 0) for x in r.get("ranking") or []]
        ranking = [order[k - 1] for k in dict.fromkeys(ranking) if 1 <= k <= n]
        ranking += [i for i in order if i not in ranking]
        for pos, i in enumerate(ranking):
            points[i] += n - pos
        for x in r.get("reject") or []:
            k = int(re.sub(r"\D", "", str(x)) or 0)
            if 1 <= k <= n:
                rejects[order[k - 1]] += 1
        reasons.append(r.get("reason", ""))
    for i in range(n):
        if cands[i].get("group") == "closeup":
            points[i] -= CLOSEUP_PENALTY
    final = sorted(range(n), key=lambda i: (rejects[i] >= 2, -points[i], -cands[i]["score"]))
    return final, points, rejects, reasons


def pick(src, start, end, out, title, artist):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for f, t in scan(src, start, end, out):
        m = measure(f, identity=True)
        m.update(file=f, t=t)
        rows.append(m)
    identify(rows)
    score_rows(rows)
    group = shots(rows)
    chosen = finalists(rows)
    if not chosen:
        raise ValueError("没有可用镜头")
    refined = refine_unique(src, chosen, out, FINALISTS)
    order, points, rejects, reasons = tournament(refined, title, artist)
    keep = ("t", "group", "score", "face_w", "eye", "shot_len")
    result = {"strategy": "shot-tournament", "scanned": len(rows), "shots": len(group),
              "winner": {"t": refined[order[0]]["t"], "file": str(refined[order[0]]["refined"])},
              "reasons": reasons,
              "finalists": [dict({k: refined[i].get(k) for k in keep}, file=str(refined[i]["refined"]),
                                 points=points[i], rejects=rejects[i]) for i in order]}
    (out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, default=float))
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("start", type=float)
    ap.add_argument("end", type=float)
    ap.add_argument("out")
    ap.add_argument("--title", default="")
    ap.add_argument("--artist", default="")
    a = ap.parse_args()
    print(json.dumps(pick(a.source, a.start, a.end, a.out, a.title, a.artist)["winner"], ensure_ascii=False))
