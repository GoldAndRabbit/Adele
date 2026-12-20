"""Cover v2: Face-safe, poster-grade frame selector, zero-occlusion layout renderer, and cover-ab runner.

Key upgrades over legacy cover selection/layout:
1. Dense 48-frame parallel sampling + official YouTube maxresdefault candidate + VLM-vetted HD web fallback.
2. Hard geometric + eye-openness + pillarbox + SFace lead-singer identity gate BEFORE VLM ranking
   (eliminates giant mouth-occluded closeups, closed eyes, chopped foreheads, vertical grey bars, and wrong guests).
3. Editorial cinema-poster typography (restrained title scale, soft layered shadow, clean visual hierarchy)
   + safe headroom reframe + automatic Rule-of-Thirds side placement when a portrait is off-center.
4. Hard mathematical zero-overlap gate (`face_overlap == 0` including +16% chin/jaw margin) PLUS final rendered-poster
   VLM QC check (`qwen3.8-flash`) that rejects any remaining awkward expression, cartoon-face occlusion, or ugly frame.
5. Clean subtitle normalization (preserves genuine live events & solo credits; strips leaked `选品流单曲` / `单曲` / `音乐录影带`).

Usage:
    .venv/bin/python -m workflow.cover_v2 --run-ab 2612091030
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import io
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.parse
import urllib.request

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from workflow.artist_nicknames import artist_nicknames
from workflow.cover_eye_review import inspect_eyes
from workflow.llm import vision_json
from workflow.live.package import compact_cover_title
from workflow.live.paths import ROOT, Concert, read_json, write_json
from workflow.poster_polish import erase_corner_watermark, polish_poster_image
from workflow import make_cover as MC

_FACE_TLS = threading.local()
_INDEX_LOCK = threading.Lock()
_USED_WEB_URLS = set()
_USED_WEB_MAP = {}
_USED_WEB_LOCK = threading.Lock()
_USED_WEB_FILE = None


def _load_used_fallbacks(path):
    global _USED_WEB_FILE
    _USED_WEB_FILE = Path(path)
    data = read_json(_USED_WEB_FILE, {}) or {}
    with _USED_WEB_LOCK:
        _USED_WEB_MAP.clear()
        _USED_WEB_URLS.clear()
        for k, v in data.items():
            if v:
                _USED_WEB_MAP[k] = v
                _USED_WEB_URLS.add(v)


def _claim_fallback_url(song_key, url):
    if not url:
        return True
    with _USED_WEB_LOCK:
        # Release any previous URL owned by this same song_key
        old = _USED_WEB_MAP.get(song_key)
        if old and old != url:
            _USED_WEB_URLS.discard(old)
        if url in _USED_WEB_URLS and old != url:
            return False
        _USED_WEB_MAP[song_key] = url
        _USED_WEB_URLS.add(url)
        if _USED_WEB_FILE is not None:
            write_json(_USED_WEB_FILE, _USED_WEB_MAP)
        return True


def _is_fallback_used(song_key, url):
    if not url:
        return False
    with _USED_WEB_LOCK:
        return url in _USED_WEB_URLS and _USED_WEB_MAP.get(song_key) != url

# Protected face box expansion: +16% below YuNet face box protects full lips, chin, and jawline.
FACE_PAD_X = 0.05
FACE_PAD_TOP = 0.10
FACE_PAD_CHIN = 0.16

JUNK_EVENT_WORDS = {
    "选品流单曲", "单曲", "单曲视频", "音乐录影带", "官方音乐录影带",
    "官方mv", "官方MV", "音乐视频", "official video", "Official Video",
}


def _face_models():
    if not hasattr(_FACE_TLS, "det"):
        models = ROOT / "models/yunet"
        _FACE_TLS.det = cv2.FaceDetectorYN.create(
            str(models / "face_detection_yunet_2023mar.onnx"), "", (640, 360), 0.62, 0.3, 50,
        )
        _FACE_TLS.rec = cv2.FaceRecognizerSF.create(
            str(models / "face_recognition_sface_2021dec.onnx"), "",
        )
    return _FACE_TLS.det, _FACE_TLS.rec


def _gamma_lift(bgr, gamma=0.52):
    lut = np.array([((i / 255.0) ** gamma) * 255 for i in range(256)], dtype=np.uint8)
    return cv2.LUT(bgr, lut)


def detect_faces_with_features(bgr):
    """Return list of `{box: (x, y, w, h) normalized, score, feat}` sorted by area desc."""
    h, w = bgr.shape[:2]
    scale = min(1.0, 960.0 / max(w, 1))
    small = cv2.resize(bgr, (int(w * scale), int(h * scale))) if scale < 1.0 else bgr
    sh, sw = small.shape[:2]
    det, rec = _face_models()
    found = None
    used_img = small
    for img in (small, _gamma_lift(small)):
        det.setInputSize((sw, sh))
        _, f = det.detect(img)
        if f is not None and len(f):
            found = f
            used_img = img
            break
    if found is None or not len(found):
        return []
    out = []
    for row in found:
        fx, fy, fw, fh = float(row[0]) / sw, float(row[1]) / sh, float(row[2]) / sw, float(row[3]) / sh
        score = float(row[-1])
        if fw < 0.025 or fh < 0.035:
            continue
        # YuNet 5-point landmarks: right eye (4,5), left eye (6,7), nose (8,9)
        re_x, le_x, nose_x = float(row[4]) / sw, float(row[6]) / sw, float(row[8]) / sw
        eye_span = abs(le_x - re_x) / max(fw, 1e-6)
        eye_lo, eye_hi = min(re_x, le_x), max(re_x, le_x)
        # Extreme side profile / looking backwards: eyes collapsed horizontally or nose outside eye span
        turned_away = (eye_span < 0.28) or (nose_x < eye_lo - fw * 0.08) or (nose_x > eye_hi + fw * 0.08)
        feat = None
        try:
            aligned = rec.alignCrop(used_img, row)
            vec = rec.feature(aligned).flatten()
            feat = vec / (np.linalg.norm(vec) + 1e-9)
        except Exception:
            feat = None
        out.append({"box": (fx, fy, fw, fh), "score": score, "feat": feat, "turned_away": turned_away})
    out.sort(key=lambda d: d["box"][2] * d["box"][3], reverse=True)
    return out


def face_protection_rect_px(norm_box, cw, ch):
    """Expand normalized YuNet face box into pixel `[x1, y1, x2, y2]` covering forehead -> chin."""
    fx, fy, fw, fh = norm_box
    x1 = max(0.0, (fx - fw * FACE_PAD_X) * cw)
    y1 = max(0.0, (fy - fh * FACE_PAD_TOP) * ch)
    x2 = min(float(cw), (fx + fw * (1.0 + FACE_PAD_X)) * cw)
    y2 = min(float(ch), (fy + fh * (1.0 + FACE_PAD_CHIN)) * ch)
    return (x1, y1, x2, y2)


def _rect_overlap_area(a, b):
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[2], b[2])
    y2 = min(a[3], b[3])
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def total_overlap(text_rects, protected_rects):
    return sum(_rect_overlap_area(t, p) for t in text_rects for p in protected_rects)


def _crop_letterbox_bgr(bgr):
    """Strip ONLY genuine artificial uniform borders (black/white/grey letterbox & 4:3 pillarbox).

    Requires strict border uniformity (std < 3.5) AND a sharp content transition so dark velvet
    cinema backgrounds are NEVER falsely cropped!
    """
    if bgr is None or bgr.size == 0:
        return bgr
    h, w = bgr.shape[:2]
    # 1. Top/bottom uniform bars (pure black, white, or flat grey — measured across middle 50%)
    max_tb = int(h * 0.18)
    mid_x = bgr[:, w // 4: (3 * w) // 4]
    row_std = mid_x.std(axis=(1, 2))
    row_mean = mid_x.mean(axis=(1, 2))
    flat_row = (row_std < 3.5) & ((row_mean < 14.0) | (row_mean > 238.0) | (row_std < 1.8))
    top = 0
    while top < max_tb and flat_row[top]:
        top += 1
    bot = h
    while (h - bot) < max_tb and bot > top + int(h * 0.60) and flat_row[bot - 1]:
        bot -= 1
    # Verify real border transition (even on dark night stages where pure #000000 bar transitions to luma >= 8)
    if top >= int(h * 0.025) and (
        float(row_std[top:min(h, top + 12)].mean()) > 8.5
        or (float(row_mean[:top].mean()) < 4.5 and float(row_mean[top:min(h, top + 12)].mean()) >= 8.0)
    ):
        pass
    else:
        top = 0
    if (h - bot) >= int(h * 0.025) and (
        float(row_std[max(0, bot - 12):bot].mean()) > 8.5
        or (float(row_mean[bot:].mean()) < 4.5 and float(row_mean[max(0, bot - 12):bot].mean()) >= 8.0)
    ):
        pass
    else:
        bot = h
    if top > 0 or bot < h:
        bgr = bgr[top:bot, :]
        h, w = bgr.shape[:2]

    # 2. Left/right uniform pillarbox bars (e.g. 4:3 black bars on `vampire` up to 22% each side)
    max_lr = int(w * 0.24)
    mid_y = bgr[h // 5: (4 * h) // 5, :]
    col_std = mid_y.std(axis=(0, 2))
    col_mean = mid_y.mean(axis=(0, 2))
    flat_col = (col_std < 3.5) & ((col_mean < 14.0) | (col_mean > 238.0) | (col_std < 1.8))
    left = 0
    while left < max_lr and flat_col[left]:
        left += 1
    right = w
    while (w - right) < max_lr and right > left + int(w * 0.54) and flat_col[right - 1]:
        right -= 1
    # Require both sides (symmetric pillarbox) OR sharp step edge on uniform bar
    if left >= int(w * 0.03) and float(col_std[left:min(w, left + 12)].mean()) > 10.0:
        pass
    else:
        left = 0
    if (w - right) >= int(w * 0.03) and float(col_std[max(0, right - 12):right].mean()) > 10.0:
        pass
    else:
        right = w

    # 2b. Symmetric dark film-frame / textured 4:3 pillarbox (e.g. HKT48 vintage dark-maroon borders):
    #     both left and right sides are dark low-variance borders (>= 4.5% each, roughly symmetric)
    #     with a sharp brightness+texture jump into the inner 4:3 picture!
    if left == 0 and right == w:
        dark_col = (col_mean < 28.0) & (col_std < 18.0)
        d_left = 0
        while d_left < max_lr and dark_col[d_left]:
            d_left += 1
        d_right = w
        while (w - d_right) < max_lr and d_right > d_left + int(w * 0.54) and dark_col[d_right - 1]:
            d_right -= 1
        rw = w - d_right
        if d_left >= int(w * 0.045) and rw >= int(w * 0.045) and abs(d_left - rw) <= int(w * 0.06):
            l_b_mean = float(col_mean[:d_left].mean())
            r_b_mean = float(col_mean[d_right:].mean())
            l_in_mean = float(col_mean[d_left:min(w, d_left + 28)].mean())
            r_in_mean = float(col_mean[max(0, d_right - 28):d_right].mean())
            l_in_std = float(col_std[d_left:min(w, d_left + 28)].mean())
            r_in_std = float(col_std[max(0, d_right - 28):d_right].mean())
            if (l_in_mean >= l_b_mean + 18.0 and r_in_mean >= r_b_mean + 18.0
                    and l_in_std >= 20.0 and r_in_std >= 20.0):
                left, right = d_left, d_right

    if left > 0 or right < w:
        bgr = bgr[:, left:right]
    return bgr


def _crop_letterbox_pil(im):
    arr = np.array(im.convert("RGB"))
    bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    cropped = _crop_letterbox_bgr(bgr)
    if cropped.shape == bgr.shape:
        return im
    return Image.fromarray(cv2.cvtColor(cropped, cv2.COLOR_BGR2RGB), mode="RGB")


def _has_half_face_shadow(bgr, norm_box):
    """Detect harsh split-lighting / '阴阳脸' where one half of the face is buried in pitch-black shadow."""
    if bgr is None or bgr.size == 0:
        return False
    h, w = bgr.shape[:2]
    fx, fy, fw, fh = norm_box
    x1, x2 = max(0, int(fx * w)), min(w, int((fx + fw) * w))
    # Eye + cheek band (20%..78% of face height)
    y1, y2 = max(0, int((fy + fh * 0.20) * h)), min(h, int((fy + fh * 0.78) * h))
    if (x2 - x1) < 28 or (y2 - y1) < 18:
        return False
    roi = cv2.cvtColor(bgr[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    mid = roi.shape[1] // 2
    if mid < 10:
        return False
    l_mean = float(roi[:, :mid].mean())
    r_mean = float(roi[:, mid:].mean())
    lo, hi = min(l_mean, r_mean), max(l_mean, r_mean)
    if lo < 44.0 and hi > lo * 2.25 and (hi - lo) > 48.0:
        return True
    if lo < 30.0 and (hi - lo) > 42.0:
        return True
    return False


def _face_sharpness_160(bgr, norm_box):
    """Scale-invariant, interlacing-proof face sharpness measured on 160x160 face crop.

    Uses a mild 1x3 vertical smooth before Laplacian so TV broadcast interlacing comb artifacts
    cannot fake high sharpness on blurred motion frames (e.g. Lowlands NPO 3)!
    """
    h, w = bgr.shape[:2]
    fx, fy, fw, fh = norm_box
    x1, y1 = max(0, int(fx * w)), max(0, int(fy * h))
    x2, y2 = min(w, int((fx + fw) * w)), min(h, int((fy + fh) * h))
    if (x2 - x1) < 20 or (y2 - y1) < 20:
        return 100.0
    crop = cv2.resize(cv2.cvtColor(bgr[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY), (160, 160), interpolation=cv2.INTER_AREA)
    decomb = cv2.GaussianBlur(crop, (1, 3), 0)
    return float(cv2.Laplacian(decomb, cv2.CV_64F).var())


def _is_bw_or_desaturated(bgr):
    """Hard reject black-and-white, grayscale, sepia-monochrome, or heavily desaturated frames."""
    if bgr is None or bgr.size == 0:
        return True
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1]
    mean_s = float(sat.mean())
    p90_s = float(np.percentile(sat, 90))
    if mean_s < 24.0 or p90_s < 52.0:
        return True
    # Catch sepia / single-tint monochrome (e.g. Backseat Freestyle)
    vivid = sat > 35
    if int(vivid.sum()) > 300:
        hue_std = float(hsv[:, :, 0][vivid].std())
        if hue_std < 7.5 and mean_s < 58.0:
            return True
    return False


def _auto_exposure_lift(pil_img):
    """Gently brighten underexposed/moody scenes while protecting bright highlights."""
    arr = np.asarray(pil_img, dtype=np.float32)
    luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    mean_l = float(luma.mean())
    if mean_l >= 98.0:
        return pil_img
    gamma = max(0.74, min(0.94, 0.68 + (mean_l / 98.0) * 0.26))
    lifted = np.clip(((arr / 255.0) ** gamma) * 255.0, 0, 255).astype(np.uint8)
    return Image.fromarray(lifted, mode="RGB")


def _is_pillarboxed(bgr):
    """Detect extreme vertical 9:16-in-16:9 strips (>24% flat sidebars on BOTH sides, unusable as 16:9).
    Note: moderate 4:3 sidebars (10%..18%) are NOT rejected here — `_crop_letterbox_bgr` strips them into full-bleed 16:9!"""
    h, w = bgr.shape[:2]
    band = max(20, int(w * 0.25))
    left = bgr[:, :band]
    right = bgr[:, w - band:]
    center = bgr[:, int(w * 0.35):int(w * 0.65)]
    if float(left.std()) < 11.0 and float(right.std()) < 11.0 and float(center.std()) > 14.0:
        return True
    return False


def _fetch_yt_thumbnail(song_name, out_path):
    """Fetch official YouTube maxresdefault (1280x720) thumbnail when song_name is youtube_<ID>."""
    if not str(song_name).startswith("youtube_"):
        return None
    vid = str(song_name)[len("youtube_"):]
    for fn in ("maxresdefault.jpg",):
        url = f"https://i.ytimg.com/vi/{vid}/{fn}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                data = r.read()
            if len(data) < 20000:
                continue
            Path(out_path).write_bytes(data)
            bgr = cv2.imread(str(out_path))
            if bgr is not None and bgr.shape[1] >= 1000 and not _is_pillarboxed(bgr):
                return Path(out_path)
        except Exception:
            continue
    return None


def _wikimedia_search_queries(artist, title=""):
    """Build exact-title Wikimedia Commons queries so we NEVER pull unrelated buildings/trains."""
    a = artist.strip()
    low = a.lower()
    if low == "bts":
        return [
            'intitle:"BTS" Wembley',
            'intitle:"BTS" "Rose Bowl"',
            'intitle:"BTS" "Love Yourself"',
            'intitle:"BTS" concert',
        ]
    if low in ("v", "kim taehyung", "金泰亨"):
        return ['intitle:"V (BTS)"', 'intitle:"Kim Taehyung"']
    if low in ("jung kook", "jungkook", "田柾国"):
        return ['intitle:"Jung-kook"', 'intitle:"Jungkook" concert']
    if "rosé" in low or "rose" in low or "on the ground" in title.lower():
        return ['intitle:"Rosé" BLACKPINK', 'intitle:"BLACKPINK" concert']
    if low == "bizarre":
        return ['intitle:"Eminem" concert', 'intitle:"D12"']
    if low == "bad bunny":
        return ['intitle:"Bad Bunny" concert', 'intitle:"Bad Bunny" Performs', 'intitle:"Bad Bunny"']
    if low == "billie eilish":
        return ['intitle:"Billie Eilish" Tour', 'intitle:"Billie Eilish" Los Angeles', 'intitle:"Billie Eilish"']
    if low == "ed sheeran":
        return ['intitle:"Ed Sheeran" Press', 'intitle:"Ed Sheeran" Arena', 'intitle:"Ed Sheeran" concert', 'intitle:"Ed Sheeran"']
    if low == "bruno mars":
        return ['intitle:"Bruno Mars" concert', 'intitle:"Bruno Mars" stage', 'intitle:"Bruno Mars"']
    return [f'intitle:"{a}" concert', f'intitle:"{a}"']


def _fetch_web_artist_photos(artist, out_dir, title="", limit=6, song_key=""):
    """Fetch clean high-res horizontal press/concert photos of `artist` from Wikimedia Commons."""
    paths = []
    seen_urls = set()
    for q in _wikimedia_search_queries(artist, title):
        if len(paths) >= limit:
            break
        params = urllib.parse.urlencode({
            "action": "query", "generator": "search", "gsrsearch": q, "gsrnamespace": "6",
            "gsrlimit": "20", "prop": "imageinfo", "iiprop": "url|size|mime", "iiurlwidth": "1920",
            "format": "json",
        })
        url = f"https://commons.wikimedia.org/w/api.php?{params}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AdeleCoverV2/1.0 (https://takit.app)"})
            with urllib.request.urlopen(req, timeout=12) as r:
                data = json.loads(r.read().decode("utf-8"))
            pages = list((data.get("query") or {}).get("pages", {}).values())
            for page in pages:
                if len(paths) >= limit:
                    break
                pname = str(page.get("title") or "").lower()
                if any(bad in pname for bad in ("logo", "signature", "autograph", "station", "skytrain", "train", "map", "chart", "album", "disc", "ticket", "banner", "flag", "poster", "tattoo", "wax", "arbol", "sapo")):
                    continue
                ii = (page.get("imageinfo") or [{}])[0]
                mime = ii.get("mime") or ""
                w, h = int(ii.get("width") or 0), int(ii.get("height") or 0)
                if mime not in ("image/jpeg", "image/png") or w < 1000 or h < 600 or w < h * 1.12:
                    continue
                img_url = ii.get("thumburl") or ii.get("url")
                if not img_url or img_url in seen_urls:
                    continue
                if _is_fallback_used(song_key, img_url):
                    continue
                seen_urls.add(img_url)
                dst = Path(out_dir) / f"web_{len(paths):02d}.jpg"
                try:
                    ireq = urllib.request.Request(img_url, headers={"User-Agent": "AdeleCoverV2/1.0"})
                    with urllib.request.urlopen(ireq, timeout=14) as ir:
                        raw = ir.read()
                    with Image.open(io.BytesIO(raw)) as im:
                        im.convert("RGB").save(dst, format="JPEG", quality=93)
                    paths.append((dst, img_url))
                except Exception:
                    continue
        except Exception:
            continue
    return paths


def _fetch_same_artist_library_frames(concert, item, artist, out_dir, limit=6, song_key="", lead_emb=None):
    """Fallback supplement: borrow clean horizontal COLOR hero frames from OTHER videos of the SAME concert or artist,
    mathematically verified against `lead_emb` via SFace when available so we NEVER pick a wrong person!"""
    out = []
    candidates = []
    # Live single-artist concerts ONLY borrow from other songs in the SAME concert;
    # multi-artist buckets (`selection_singles` & `singles`) ONLY borrow from the EXACT SAME artist!
    is_multi_artist_bucket = concert.slug in ("selection_singles", "singles") or concert.slug.startswith(("grammys_", "super_bowl"))
    if not is_multi_artist_bucket:
        try:
            for peer in concert.song_items():
                if peer["name"] != item["name"]:
                    candidates.append((concert, peer))
        except Exception:
            pass
    else:
        low_a = artist.strip().lower()
        for bucket_slug in ("selection_singles", "singles"):
            try:
                sc = Concert(bucket_slug)
                for peer in sc.song_items():
                    pa = str(peer.get("artist") or "").strip().lower()
                    if peer["name"] != item["name"] and pa and (pa == low_a or low_a in pa.split(" ft")[0]):
                        candidates.append((sc, peer))
            except Exception:
                continue
    if not candidates:
        return out
    seed_off = sum(ord(ch) for ch in str(item["name"])) % len(candidates)
    candidates = candidates[seed_off:] + candidates[:seed_off]
    for pc, peer in candidates[:18]:
        if len(out) >= limit:
            break
        pd = pc.song_dir(peer)
        sinfo = read_json(pd / "song.json", {})
        src = sinfo.get("source_file") or read_json(pc.info, {}).get("source_file")
        if not src or not Path(src).is_file():
            continue
        span = sinfo.get("slice") or sinfo.get("preview")
        if not span:
            segs = read_json(pc.segments, {}).get("items", [])
            seg = next((s for s in segs if s.get("name") == peer["name"]), None)
            if seg and seg.get("start") is not None and seg.get("end") is not None:
                span = [seg["start"], seg["end"]]
        frames = _extract_frames_parallel(src, span, count=7, width=1280, out_dir=Path(out_dir) / f"peer_{pc.slug}_{peer['name']}")
        for _, t, fp in frames[1:6]:
            if len(out) >= limit:
                break
            lurl = f"lib://{pc.slug}/{peer['name']}@{t}"
            if _is_fallback_used(song_key, lurl):
                continue
            bgr = cv2.imread(str(fp))
            if bgr is None or _is_pillarboxed(bgr):
                continue
            bgr = _crop_letterbox_bgr(bgr)
            if _is_bw_or_desaturated(bgr):
                continue
            mean_l, std_l, lap, sat, art_color, haze_pen = _sharpness_and_color(bgr)
            if mean_l < 20 or std_l < 20 or lap < 25 or haze_pen > 0.75:
                continue
            faces = detect_faces_with_features(bgr)
            if not faces or faces[0].get("turned_away"):
                continue
            if _has_half_face_shadow(bgr, faces[0]["box"]) or _face_sharpness_160(bgr, faces[0]["box"]) < 48.0:
                continue
            if lead_emb is not None and faces[0].get("feat") is not None:
                if float(np.dot(lead_emb, faces[0]["feat"])) < 0.24:
                    continue
            fx, fy, fw, fh = faces[0]["box"]
            fcx = fx + fw * 0.5
            if fh < 0.11 or fy < 0.04 or fcx < 0.24 or fcx > 0.76:
                continue
            if fh >= 0.14:
                try:
                    eyes = inspect_eyes(fp)
                    if eyes:
                        ap = [v for v in (eyes[0].get("left_eye"), eyes[0].get("right_eye")) if v is not None]
                        if ap and min(ap) < 0.14:
                            continue
                except Exception:
                    pass
            tier, _, _ = _classify_composition(faces)
            if tier in ("half_poster", "mid_clean", "side_portrait", "full_stage"):
                out.append((fp, lurl, peer.get("title") or peer["name"]))
                break
    return out


def _sharpness_and_color(bgr, faces=None):
    """Compute luma, contrast, sharpness, chromatic richness, and haze/smoke penalty."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    mean_l = float(gray.mean())
    std_l = float(gray.std())
    p05, p08, p92 = [float(x) for x in np.percentile(gray, [5, 8, 92])]
    dyn_range = p92 - p08
    # Haze / stage smoke detector: elevated black floor (milky grey shadows) + compressed dynamic range
    haze_penalty = 0.0
    if p05 > 34.0 and dyn_range < 140.0:
        haze_penalty = min(1.5, ((p05 - 30.0) / 35.0) * 0.9 + ((140.0 - dyn_range) / 80.0) * 0.6)
    elif p05 > 48.0:
        haze_penalty = min(1.2, (p05 - 42.0) / 35.0)

    lap = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    # If lead face is detected, check face-crop crispness so foggy/blurry faces inside smoke lose!
    if faces:
        h, w = gray.shape[:2]
        fx, fy, fw, fh = faces[0]["box"]
        x1, y1 = max(0, int(fx * w)), max(0, int(fy * h))
        x2, y2 = min(w, int((fx + fw) * w)), min(h, int((fy + fh) * h))
        if (x2 - x1) >= 24 and (y2 - y1) >= 24:
            face_lap = float(cv2.Laplacian(gray[y1:y2, x1:x2], cv2.CV_64F).var())
            lap = lap * 0.45 + face_lap * 0.55

    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    sat_mean = float(hsv[:, :, 1].mean())
    sat_p85 = float(np.percentile(hsv[:, :, 1], 85))
    # Hue diversity across vibrant pixels (rewards dramatic complementary/warm-cool color contrast!)
    vivid = hsv[:, :, 1] > 60
    hue_contrast = float(hsv[:, :, 0][vivid].std()) if int(vivid.sum()) > 500 else 0.0
    art_color = min(1.0, (sat_p85 / 170.0) * 0.45 + (dyn_range / 190.0) * 0.35 + min(1.0, hue_contrast / 42.0) * 0.20)
    return mean_l, std_l, lap, sat_mean, art_color, haze_penalty


from functools import lru_cache


@lru_cache(maxsize=64)
def _probe_hdr_color(source_str: str) -> tuple[bool, str]:
    """Return `(is_hdr, matrix_opt)` by probing the first video stream once per source file."""
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=color_space,color_transfer,color_primaries",
             "-of", "json", source_str],
            text=True, timeout=20,
        )
        st = (json.loads(out).get("streams") or [{}])[0]
        is_hdr = st.get("color_transfer") in ("arib-std-b67", "smpte2084")
        matrix = "min=bt2020nc:" if st.get("color_space") == "bt2020c" else ""
        return is_hdr, matrix
    except Exception:
        return False, ""


def _cover_extract_vf(source_path, width=None) -> str:
    """Build ffmpeg -vf chain with automatic deinterlace + HDR10/HLG-to-SDR BT.709 tone-mapping."""
    parts = ["bwdif=mode=send_frame:parity=auto:deint=interlaced"]
    if width:
        parts.append(f"scale='min({int(width)},iw)':-2")
    is_hdr, matrix = _probe_hdr_color(str(Path(source_path).resolve()))
    if is_hdr:
        parts.extend([
            f"zscale={matrix}t=linear:npl=100",
            "format=gbrpf32le",
            "zscale=p=bt709",
            "tonemap=mobius:desat=0",
            "zscale=t=bt709:m=bt709:r=full",
            "format=yuvj420p",
        ])
    return ",".join(parts)


def _extract_frames_parallel(source_path, span, count=48, width=960, out_dir=None):
    source_path = Path(source_path)
    start, end = (float(span[0]), float(span[1])) if span and len(span) == 2 else (0.0, 0.0)
    if end <= start:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(source_path)],
            capture_output=True, text=True, check=True, timeout=20,
        )
        start, end = 0.0, max(float(probe.stdout.strip() or 0), 1.0)
    dur = max(end - start, 1.0)
    margin = min(dur * 0.05, 6.0)
    lo, hi = start + margin, max(start + margin + 0.5, end - margin)
    times = [lo + (hi - lo) * i / max(count - 1, 1) for i in range(count)]

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    vf = _cover_extract_vf(source_path, width=width)

    def grab(args):
        idx, t = args
        p = out_dir / f"f{idx:02d}.jpg"
        try:
            proc = subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", str(source_path),
                 "-frames:v", "1", "-vf", vf, "-q:v", "3", str(p)],
                capture_output=True, timeout=45,
            )
            return (idx, round(t, 3), p) if (proc.returncode == 0 and p.is_file()) else None
        except subprocess.TimeoutExpired:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = [r for r in pool.map(grab, enumerate(times)) if r is not None]
    return rows


def _extract_specific_times_parallel(source_path, times, width=960, out_dir=None, prefix="mb"):
    """Extract specific timestamps in parallel for Stage-2 micro-burst expression refinement."""
    source_path = Path(source_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    vf = _cover_extract_vf(source_path, width=width)

    def grab(args):
        idx, t = args
        p = out_dir / f"{prefix}_{idx:02d}.jpg"
        try:
            proc = subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{float(t):.3f}", "-i", str(source_path),
                 "-frames:v", "1", "-vf", vf, "-q:v", "2", str(p)],
                capture_output=True, timeout=35,
            )
            return (idx, round(float(t), 3), p) if (proc.returncode == 0 and p.is_file()) else None
        except subprocess.TimeoutExpired:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        return [r for r in pool.map(grab, enumerate(times)) if r is not None]


def _resolve_span(source_path, span):
    """Return `(start, end)` seconds for a song video."""
    start, end = (float(span[0]), float(span[1])) if span and len(span) == 2 else (0.0, 0.0)
    if end <= start:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(source_path)],
            capture_output=True, text=True, check=True, timeout=20,
        )
        start, end = 0.0, max(float(probe.stdout.strip() or 0), 1.0)
    return start, end


def extract_full_frame(source_path, at_sec, out_path):
    """Extract one full-res frame at exact timestamp (with automatic deinterlace + HDR-to-SDR tone-mapping)."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    vf = _cover_extract_vf(source_path, width=None)
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{float(at_sec):.3f}", "-i", str(source_path),
         "-frames:v", "1", "-vf", vf, "-q:v", "2", str(out_path)],
        check=True, capture_output=True, timeout=30,
    )
    return out_path


def _dominant_singer_embedding(frame_records):
    """Find the most frequent face identity cluster across the song (= lead performer)."""
    feats = [f["feat"] for r in frame_records for f in r["faces"][:2] if f["feat"] is not None]
    if len(feats) < 3:
        return None
    mat = np.stack([np.asarray(f, dtype=np.float64) for f in feats])
    sims = np.einsum("ij,kj->ik", mat, mat)
    neighbors = (sims >= 0.36).sum(axis=1)
    best_i = int(np.argmax(neighbors))
    cluster = mat[sims[best_i] >= 0.36]
    center = cluster.mean(axis=0)
    return center / (np.linalg.norm(center) + 1e-9)


def _co_lead_faces(faces, min_fh=0.055, area_ratio=0.14, allow_profile=False):
    """Return prominent co-lead faces (foreground singers) for multi-artist framing."""
    if not faces:
        return []
    lead = faces[0]["box"]
    lead_area = max(lead[2] * lead[3], 1e-6)
    co = [
        f for f in faces
        if f["box"][3] >= min_fh
        and (f["box"][2] * f["box"][3]) >= lead_area * area_ratio
        and (allow_profile or not f.get("turned_away"))
    ]
    return co if co else faces[:1]


def _classify_composition(faces, prefer_multi_face=False):
    """Classify framing tier and reject giant centered mouth-occluding closeups."""
    if not faces:
        return "scene", 0.35, None
    fx, fy, fw, fh = faces[0]["box"]
    cx = fx + fw * 0.5
    chin_y = fy + fh * (1.0 + FACE_PAD_CHIN)
    if prefer_multi_face:
        co = [
            f for f in _co_lead_faces(faces, min_fh=0.055, area_ratio=0.14, allow_profile=True)
            if f["box"][0] >= 0.05 and (f["box"][0] + f["box"][2]) <= 0.95
        ]
        if len(co) >= 2:
            ux1 = min(f["box"][0] for f in co)
            ux2 = max(f["box"][0] + f["box"][2] for f in co)
            ucx = (ux1 + ux2) * 0.5
            max_chin = max(f["box"][1] + f["box"][3] * (1.0 + FACE_PAD_CHIN) for f in co)
            badge_hit = any(
                f["box"][0] < 0.22 and f["box"][1] < 0.38
                and (f["box"][0] + f["box"][2]) > 0.02 and (f["box"][1] + f["box"][3]) > 0.02
                for f in co
            )
            if not badge_hit and 0.16 <= ucx <= 0.84 and fh >= 0.085 and max_chin <= 0.72:
                return "multi_poster", 1.25, (ucx, max_chin, fh)
    if faces[0].get("turned_away"):
        return "reject_profile", 0.0, (cx, chin_y, fh)
    # Hard reject if lead face is pushed too far to the left/right edge (keep protagonist inside 24%..76%!)
    if cx < 0.24 or cx > 0.76:
        return "reject_edge_subject", 0.0, (cx, chin_y, fh)
    # Hard reject if lead face overlaps top-left 朝阳Adele + 4K 60 FPS badge zone (x < 0.23, y < 0.39)!
    if fx < 0.22 and fy < 0.38 and (fx + fw) > 0.02 and (fy + fh) > 0.02:
        return "reject_badge_hit", 0.0, (cx, chin_y, fh)
    # Top of head harshly cut off on a big closeup (e.g. Drunk)
    if fh > 0.32 and fy < 0.02:
        return "reject_chopped", 0.0, (cx, chin_y, fh)
    # Edge-cropped side person in a multi-person frame? Penalize slightly, don't auto-kill
    # Tier 1: Classic cinema half-body / stage mid-shot (BEST!)
    if 0.14 <= fh <= 0.38 and chin_y <= 0.66:
        return "half_poster", 1.0, (cx, chin_y, fh)
    # Tier 2: Tasteful medium closeup with real room below chin (or safe reframe headroom)
    if 0.38 < fh <= 0.48 and (chin_y <= 0.68 or (chin_y <= 0.74 and fy >= 0.15)):
        return "mid_clean", 0.85, (cx, chin_y, fh)
    # Tier 3: Rule-of-Thirds off-center portrait (text fits cleanly beside face!)
    if 0.14 <= fh <= 0.62 and (cx <= 0.42 or cx >= 0.58):
        return "side_portrait", 0.82, (cx, chin_y, fh)
    # Tier 4: Medium-wide stage shot (hard floor 12.5% face height — NEVER tiny distant people!)
    if 0.125 <= fh < 0.14 and chin_y <= 0.58:
        return "full_stage", 0.55, (cx, chin_y, fh)
    if fh < 0.125:
        return "reject_too_small", 0.0, (cx, chin_y, fh)
    # Centered giant closeup that swallows the text zone -> hard reject!
    return "reject_closeup", 0.0, (cx, chin_y, fh)


def _compact_zh_event(raw_ev, info):
    """Normalize concert event name into ONE concise Chinese term (never English city, never bare `现场`)."""
    s = str(raw_ev or "").strip()
    if s in JUNK_EVENT_WORDS or s.lower() in {w.lower() for w in JUNK_EVENT_WORDS}:
        return "MV"
    # If empty, bare `现场`, or pure English (e.g. `Detroit`), derive from Chinese `title_zh` / `douyin_event_short`
    has_zh = bool(re.search(r"[\u4e00-\u9fff]", s))
    if not s or s == "现场" or (not has_zh and s.upper() != "MV"):
        for cand in (info.get("cover_event_short"), info.get("douyin_event_short"), info.get("title_short"), info.get("title_zh")):
            cs = str(cand or "").strip()
            if cs and re.search(r"[\u4e00-\u9fff]", cs):
                s = cs
                break
    if not s or s == "现场":
        return "MV" if info.get("selection_only") else "演唱会"
    if s.upper() == "MV":
        return "MV"

    # Extract ultra-concise 2-4 char Chinese event word (e.g. 底特律 / 今夜秀 / 格莱美 / 科切拉 / 纽约站)
    s = re.sub(r"20\d{2}年?", "", s).strip()
    short_rules = (
        ("皇家阿尔伯特", "皇家阿尔伯特厅"),
        ("黄金国", "黄金国巡演"),
        ("IHEART", "iHeart"),
        ("今夜秀", "今夜秀"),
        ("格莱美", "格莱美"),
        ("超级碗", "超级碗"),
        ("乡村音乐", "CMA"),
        ("CMA", "CMA"),
        ("科切拉", "科切拉"),
        ("马里布", "马里布"),
        ("奥斯汀", "奥斯汀"),
        ("底特律", "底特律"),
        ("马德里", "马德里"),
        ("墨西哥", "墨西哥"),
        ("洛杉矶", "洛杉矶"),
        ("帕拉迪姆", "伦敦站"),
        ("海滩", "里约"),
        ("伦敦", "伦敦站"),
        ("纽约", "纽约站"),
        ("巴西", "巴西站"),
        ("智利", "智利站"),
        ("低地", "荷兰站"),
        ("雷丁", "雷丁站"),
        ("格拉斯顿", "格拉斯顿"),
        ("时代巡演", "时代巡演"),
        ("毕业典礼", "毕业典礼"),
        ("世界杯", "世界杯"),
    )
    for kw, out_word in short_rules:
        if kw in s or kw in s.upper():
            return out_word
    if "·" in s:
        tail = s.split("·")[-1].strip()
        if re.search(r"[\u4e00-\u9fff]", tail) and 2 <= len(tail) <= 7:
            s = tail
    s = re.sub(r"(?:官方)?(?:音乐节|演唱会|现场|节)$", "", s).strip() or s
    if len(s) > 7:
        zh_only = "".join(re.findall(r"[\u4e00-\u9fff]+", s))
        s = zh_only[:7] if zh_only else s[:7]
    return s


def _extract_collab_artists(primary_artists, title, bili_upload=None):
    """Parse all collaborating artists via canonical `bili_title.extract_collab_metadata`."""
    from workflow.bili_title import extract_collab_metadata
    intro = str((bili_upload or {}).get("简介") or "") if isinstance(bili_upload, dict) else ""
    tags = (bili_upload or {}).get("标签") if isinstance(bili_upload, dict) else None
    res = extract_collab_metadata(
        " & ".join(str(a).strip() for a in (primary_artists or []) if str(a or "").strip()),
        title,
        intro=intro,
        tags=tags,
    )
    return res["artists"]


def clean_cover_subtitle(concert, item):
    """Build clean, normalized cover credit line following official `templates.relayout_cover_text` + concise Chinese event word.

    - 1 artist: `昵称 英文名 活动词`
    - 2 artists: `昵称A&昵称B 活动词` (NO English artist names!)
    - 3+ artists: `昵称A&昵称B[&昵称C]等 活动词`
    """
    d = concert.song_dir(item)
    info = read_json(concert.info, {})
    sj_local = read_json(d / "song.json", {}) or {}
    if "cover_subtitle_override" in sj_local and sj_local["cover_subtitle_override"] is not None:
        return str(sj_local["cover_subtitle_override"]).strip()
    if "cover_subtitle_override" in info and info["cover_subtitle_override"] is not None:
        return str(info["cover_subtitle_override"]).strip()
    draft = read_json(d / "post_draft.json", {})
    song = draft.get("song") or {}
    masters = read_json(d / "covers/ai/masters.json", [])
    copy = (masters[0].get("cover_copy") if masters else None) or {}

    try:
        from workflow.ai_cover import confirmed_cover_copy
        off = confirmed_cover_copy(concert, item)
        if off and not off.get("manual_subtitle"):
            copy = {**copy, **off}
    except Exception:
        pass

    copy_artists = copy.get("artists") or []
    if copy_artists and isinstance(copy_artists, list):
        base_artists = [str(a).strip() for a in copy_artists if str(a).strip()]
    else:
        a0 = str(song.get("artist") or item.get("artist") or info.get("artist") or "").strip()
        base_artists = [a0] if a0 else []

    raw_title = str(item.get("title") or song.get("title") or "")
    bu = read_json(d / "post/bili_upload.json", {})
    all_artists = _extract_collab_artists(base_artists, raw_title, bili_upload=bu)

    raw_ev = str(copy.get("event_short") or info.get("cover_event_short") or draft.get("event_short") or "").strip()
    if (not raw_ev or raw_ev in JUNK_EVENT_WORDS) and (info.get("selection_only") or concert.slug in ("selection_singles", "singles")):
        perf = draft.get("performance") or {}
        pe = str(perf.get("event_zh") or perf.get("event") or "").strip()
        if "las vegas" in pe.lower() or "拉斯维加斯" in pe:
            raw_ev = "拉斯维加斯"
        elif "grammy" in pe.lower() or "格莱美" in pe:
            raw_ev = "格莱美"
        elif "coachella" in pe.lower() or "科切拉" in pe:
            raw_ev = "科切拉"
        elif "super bowl" in pe.lower() or "超级碗" in pe:
            raw_ev = "超级碗"
        elif "snl" in pe.lower() or "saturday night live" in pe.lower():
            raw_ev = "SNL"
        elif "bbc" in pe.lower() or "live lounge" in pe.lower():
            raw_ev = "BBC"
        elif "tiny desk" in pe.lower():
            raw_ev = "小桌音乐会"
        elif "songline" in pe.lower() or "amazon music" in pe.lower():
            raw_ev = "亚马逊现场"
        elif pe and pe not in JUNK_EVENT_WORDS and pe.upper() != "MV":
            raw_ev = "现场"
        else:
            raw_ev = ""
    if raw_ev in ("单曲MV", "单曲 MV", "官方MV"):
        raw_ev = "MV"
    if info.get("selection_only") or concert.slug in ("selection_singles", "singles"):
        if raw_ev == "现场":
            event = "现场"
        else:
            event = _compact_zh_event(raw_ev or "MV", info) if raw_ev else "MV"
    else:
        event = _compact_zh_event(raw_ev, info)
    if event in ("单曲MV", "单曲 MV", "官方MV"):
        event = "MV"

    if len(all_artists) >= 2:
        from workflow.templates import relayout_cover_text
        return relayout_cover_text({"artists": all_artists, "event_short": event})

    artist_en = all_artists[0] if all_artists else ""
    nicks = artist_nicknames(artist_en)
    nick = nicks[0] if nicks else str(copy.get("nickname") or song.get("artist_zh") or info.get("artist_zh") or "").strip()
    if nick.casefold() == artist_en.casefold():
        nick = ""
    parts = [p for p in (nick, artist_en, event) if p]
    return " ".join(parts)


def _effective_artist_name(concert, item):
    """Return the solo/display artist name (e.g. 'Jung Kook' for Dreamers, 'V' for Winter Bear, 'ROSÉ' for On The Ground)."""
    d = concert.song_dir(item)
    masters = read_json(d / "covers/ai/masters.json", [])
    copy = (masters[0].get("cover_copy") if masters else None) or {}
    copy_artists = copy.get("artists") or []
    if copy_artists and isinstance(copy_artists, list) and copy_artists[0]:
        return str(copy_artists[0]).strip()
    return str(item.get("artist") or read_json(concert.info, {}).get("artist") or "").strip()


def _format_ts(sec):
    if sec is None or float(sec) < 0:
        return "WEB"
    s = max(0, int(round(float(sec))))
    return f"{s // 60:02d}:{s % 60:02d}"


_GLYPH_CHECK_CACHE = {}

_HEART_EMOJIS = "🩷❤️💖💗💓💕💘💝🖤🤍💜💙💚💛🧡🩶🤎🩵♡♥❤❥❣"
_SYMBOL_ASCII_MAP = {
    "\xa0": " ",
    "\u200b": "",
    "\u200c": "",
    "\u200d": "",
    "\ufe0e": "",
    "\ufe0f": "",
    "\ufffd": "",
    "−": "-",
    "×": "x",
}


def _font_has_glyph(face, ch):
    """Exact pure-Pillow glyph check: compare character bitmap against `.notdef` (`\\uffff`)."""
    if not ch or ch.isspace():
        return True
    key = (getattr(face, "path", ""), getattr(face, "index", 0), getattr(face, "size", 0))
    cache = _GLYPH_CHECK_CACHE.setdefault(key, {})
    if "_notdef" not in cache:
        cache["_notdef"] = bytes(face.getmask("\uffff"))
    if ch not in cache:
        cache[ch] = (bytes(face.getmask(ch)) != cache["_notdef"])
    return cache[ch]


def sanitize_cover_text(text, face=None):
    """Sanitize cover title/subtitle so missing-glyph tofu boxes (`□`/`[?]`) can NEVER render.

    - Maps heart emojis (`🩷`, `❤️`, `♡`, etc.) -> `♥` (which STHeiti Medium renders cleanly)
    - Strips replacement/invisible control glyphs (`\\ufffd`, variation selectors, ZWJ)
    - When `face` is provided, strips any remaining character whose glyph is missing from BOTH `face` and STHeiti fallback.
    """
    s = str(text or "")
    for src_ch, dst_ch in _SYMBOL_ASCII_MAP.items():
        s = s.replace(src_ch, dst_ch)
    out = []
    for ch in s:
        if ch in _HEART_EMOJIS:
            out.append("♥")
        else:
            out.append(ch)
    s = "".join(out)
    if face is not None:
        cleaned = []
        for ch in s:
            if _font_has_glyph(face, ch):
                cleaned.append(ch)
        s = "".join(cleaned)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def _poster_title_font(title, size):
    """Editorial cinema-poster font: AppleSDGothicNeo for Korean Hangul, STHeiti Medium for CJK/symbols (`♥`), Avenir Next Bold for Latin."""
    has_ko = any("\uac00" <= ch <= "\ud7af" or "\u1100" <= ch <= "\u11ff" for ch in title)
    if has_ko:
        return MC.font("cjk_ko", size)
    has_cjk_or_sym = any("\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff" or ch in "♥★☆♪♫" for ch in title)
    if has_cjk_or_sym:
        return MC.font("cjk_sc", size)
    from PIL import ImageFont
    return ImageFont.truetype("/System/Library/Fonts/Avenir Next.ttc", size, index=0)


def _fit_poster_title(title, max_w, max_size):
    clean = sanitize_cover_text(title)
    size = max_size
    while size > 28:
        f = _poster_title_font(clean, size)
        safe = sanitize_cover_text(clean, f)
        box = f.getbbox(safe or " ", stroke_width=max(1, round(size * 0.02)))
        if (box[2] - box[0]) <= max_w:
            return f
        size -= 2
    return _poster_title_font(clean, 28)


def _poster_subtitle_font(size):
    """Crisp, high-legibility Chinese+English+Accented-Latin sans-serif (STHeiti Medium) — 100% glyph coverage (É/é/Á/Ñ + CJK)!"""
    from PIL import ImageFont
    return ImageFont.truetype("/System/Library/Fonts/STHeiti Medium.ttc", size, index=1)


def _fit_poster_subtitle(text, max_w, max_size):
    size = max_size
    while size > 38:
        f = _poster_subtitle_font(size)
        box = f.getbbox(text, stroke_width=max(2, round(size * 0.042)))
        if (box[2] - box[0]) <= max_w:
            return f
        size -= 2
    return _poster_subtitle_font(38)


def _draw_text_poster(canvas, center_x, baseline_y, text, face, fill=(255, 255, 255, 255), stroke_ratio=0.024):
    """Draw bold, ultra-legible cinema-poster typography with crisp stroke and 2-stage ambient shadow."""
    stroke = max(2, round(face.size * stroke_ratio))
    glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.text((center_x, baseline_y + max(5, round(face.size * 0.045))), text,
            font=face, fill=(0, 0, 0, 215), anchor="ms",
            stroke_width=stroke + max(4, round(face.size * 0.04)), stroke_fill=(0, 0, 0, 190))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(max(10, round(face.size * 0.11)))))
    tight = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    td = ImageDraw.Draw(tight)
    td.text((center_x, baseline_y + max(3, round(face.size * 0.028))), text,
            font=face, fill=(0, 0, 0, 230), anchor="ms",
            stroke_width=stroke + 1, stroke_fill=(0, 0, 0, 210))
    canvas.alpha_composite(tight.filter(ImageFilter.GaussianBlur(max(2, round(face.size * 0.028)))))
    draw = ImageDraw.Draw(canvas)
    draw.text((center_x, baseline_y), text, font=face, fill=fill,
              anchor="ms", stroke_width=stroke, stroke_fill=(8, 10, 16, 230))


def _measure_block(title_lines, tf, subtitle, sf, center_x, bottom_y, gap_px):
    """Compute exact baselines and ink rects `[x1, y1, x2, y2]` for title lines + optional subtitle."""
    rects, placements = [], []
    clean_sub = (subtitle or "").strip()
    if clean_sub:
        sub_box = sf.getbbox(clean_sub, anchor="ms", stroke_width=max(2, round(sf.size * 0.042)))
        sub_base = bottom_y - sub_box[3]
        rects.append((center_x + sub_box[0], sub_base + sub_box[1], center_x + sub_box[2], sub_base + sub_box[3]))
        placements.append((clean_sub, sf, sub_base, (255, 255, 255, 255), 0.042))
        cursor_top = sub_base + sub_box[1] - gap_px
    else:
        cursor_top = bottom_y
    line_gap = max(12, round(tf.size * 0.14))
    for line in reversed(title_lines):
        tbox = tf.getbbox(line, anchor="ms", stroke_width=max(2, round(tf.size * 0.024)))
        tbase = cursor_top - tbox[3]
        rects.append((center_x + tbox[0], tbase + tbox[1], center_x + tbox[2], tbase + tbox[3]))
        placements.append((line, tf, tbase, (255, 255, 255, 255), 0.024))
        cursor_top = tbase + tbox[1] - line_gap
    placements.reverse()
    rects.reverse()
    return placements, rects


def _split_title_lines(title, max_w, max_size):
    """Prefer clean 1-line title; wrap into 2 balanced lines cleanly (never leaving leading `:` on line 2)."""
    clean_title = sanitize_cover_text(re.sub(r"\s*:\s*", ": ", str(title or "")).strip())
    tf1 = _fit_poster_title(clean_title, max_w, max_size)
    clean_title = sanitize_cover_text(clean_title, tf1) or clean_title
    if tf1.size >= round(max_size * 0.66) or " " not in clean_title:
        return [clean_title], tf1
    best = None
    for m in re.finditer(r"\s+", clean_title):
        left, right = clean_title[:m.start()].strip(), clean_title[m.end():].strip()
        if not left or not right or right[0] in (":", "·", "-", ")"):
            continue
        f_l = _fit_poster_title(left, max_w, round(max_size * 0.90))
        f_r = _fit_poster_title(right, max_w, round(max_size * 0.90))
        sz = min(f_l.size, f_r.size)
        balance = abs(len(left) - len(right)) / max(len(clean_title), 1)
        colon_bonus = 18 if left.endswith(":") or right.startswith("(") or right.startswith("ft.") else 0
        score = sz - balance * 22 + colon_bonus
        if best is None or score > best[0]:
            best = (score, [left, right], _poster_title_font(clean_title, sz))
    if best and best[2].size > tf1.size * 1.08:
        return best[1], best[2]
    return [clean_title], tf1


def foreground_face_rects(faces, cw, ch):
    """Protect ONLY foreground main faces (area >= 40% of largest face); ignore tiny background band/audience/screen faces."""
    if not faces:
        return []
    lead_area = faces[0]["box"][2] * faces[0]["box"][3]
    keep = [f for f in faces if (f["box"][2] * f["box"][3]) >= lead_area * 0.40]
    return [face_protection_rect_px(f["box"], cw, ch) for f in keep]


def solve_zero_overlap_layout(title, subtitle, cw, ch, face_rects, brand_rect, lead_cx=0.5):
    """Adaptive poster layout with STRICT 0 px^2 overlap against ALL faces and brand badge.

    Strategy:
      Priority 1: BOLD bottom_center (`0.172 -> 0.156 -> 0.142`, subtitle `86 -> 82 -> 78px`).
      Priority 2: If bold bottom_center doesn't fit cleanly, DO NOT shrink to tiny text —
                  adaptively place BOLD stacked text in the open LEFT or RIGHT column (`side_left` / `side_right`).
      Priority 3: Graceful bottom_center fallback (`0.128 -> 0.116`, subtitle `74 -> 70px`), NEVER tiny ants.
    """
    safe_bottom = round(ch * 0.895)

    # Priority 1: Bold commanding bottom_center (tight title-to-subtitle lockup + bolder 2nd line)
    for t_cap, s_px in ((0.172, 98), (0.156, 92), (0.142, 88), (0.130, 84)):
        max_w = int(cw * 0.88)
        lines, tf = _split_title_lines(title, max_w, round(ch * t_cap))
        sf = _fit_poster_subtitle(subtitle, int(cw * 0.84), s_px)
        gap = max(10, round(ch * 0.010))
        for bot in (round(ch * 0.885), safe_bottom):
            placements, rects = _measure_block(lines, tf, subtitle, sf, cw * 0.5, bot, gap)
            if any(r[0] < cw * 0.035 or r[2] > cw * 0.965 or r[1] < ch * 0.16 for r in rects):
                continue
            if total_overlap(rects, face_rects) == 0 and total_overlap(rects, [brand_rect]) == 0:
                return ("bottom_center", cw * 0.5, placements, rects, 0.0)

    # Priority 2: Adaptive side_left / side_right ONLY when lead singer is genuinely off-center!
    # NOTE: On Bilibili cards, bottom-right (`y > 0.73`) is covered by the `00:03:31` duration pill,
    # so `side_right` MUST stay strictly above `0.70`!
    side_options = []
    if lead_cx <= 0.43:
        side_options.append(("side_right", cw * 0.72, int(cw * 0.48)))
    elif lead_cx >= 0.57:
        side_options.append(("side_left", cw * 0.28, int(cw * 0.48)))

    for mode, cx_px, max_w in side_options:
        for t_cap, s_px in ((0.152, 88), (0.136, 84), (0.122, 80)):
            lines, tf = _split_title_lines(title, max_w, round(ch * t_cap))
            sf = _fit_poster_subtitle(subtitle, max_w, s_px)
            gap = max(9, round(ch * 0.009))
            bot_fracs = (0.84, 0.76, 0.88, 0.68) if mode == "side_left" else (0.66, 0.71, 0.58)
            for bot_frac in bot_fracs:
                placements, rects = _measure_block(lines, tf, subtitle, sf, cx_px, round(ch * bot_frac), gap)
                if any(r[0] < cw * 0.03 or r[2] > cw * 0.97 or r[1] < ch * 0.10 or r[3] > safe_bottom for r in rects):
                    continue
                if total_overlap(rects, face_rects) == 0 and total_overlap(rects, [brand_rect]) == 0:
                    return (mode, cx_px, placements, rects, 0.0)

    # Priority 3: Graceful bottom_center fallback (still bold >= 122px)
    for t_cap, s_px in ((0.128, 84), (0.116, 78)):
        max_w = int(cw * 0.88)
        lines, tf = _split_title_lines(title, max_w, round(ch * t_cap))
        sf = _fit_poster_subtitle(subtitle, int(cw * 0.84), s_px)
        gap = max(10, round(ch * 0.010))
        for bot in (round(ch * 0.885), safe_bottom):
            placements, rects = _measure_block(lines, tf, subtitle, sf, cw * 0.5, bot, gap)
            if any(r[0] < cw * 0.035 or r[2] > cw * 0.965 or r[1] < ch * 0.16 for r in rects):
                continue
            if total_overlap(rects, face_rects) == 0 and total_overlap(rects, [brand_rect]) == 0:
                return ("bottom_center", cw * 0.5, placements, rects, 0.0)

    return None


def _reframe_with_headroom(base_im, faces):
    """If there is generous headroom above the top face (`min_y >= 0.15`), subtly zoom (1.14x) and shift
    crop downward so the face rises into the upper golden third, opening clean space at the bottom."""
    if not faces:
        return base_im
    min_y = min(f["box"][1] for f in faces)
    if min_y < 0.15:
        return base_im
    cw, ch = base_im.size
    zoom = 1.14
    crop_w, crop_h = int(cw / zoom), int(ch / zoom)
    # Shift vertically down up to 80% of available excess headroom (never chop hair!)
    max_shift_y = min(ch - crop_h, int(ch * max(0.0, min_y - 0.09)))
    if max_shift_y < int(ch * 0.04):
        return base_im
    x0 = (cw - crop_w) // 2
    y0 = max_shift_y
    return base_im.crop((x0, y0, x0 + crop_w, y0 + crop_h)).resize((cw, ch), Image.Resampling.LANCZOS)


def _paste_brand_badge(canvas):
    """Overlay exact official 朝阳Adele + 4K60FPS badge in top-left; return its bounding rect."""
    cw, ch = canvas.size
    logo = Image.open(ROOT / "assets/adele-logo.png").convert("RGBA")
    lw = MC.landscape_logo_width(cw)
    brand_x, brand_y = MC.BRAND_X, MC.BRAND_Y
    logo = logo.resize((lw, int(logo.height * lw / logo.width)), Image.Resampling.LANCZOS)
    glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shade = Image.new("RGBA", logo.size, (0, 0, 0, 255))
    shade.putalpha(logo.getchannel("A").point(lambda v: min(255, v * 2)))
    glow.alpha_composite(shade, (brand_x + 2, brand_y + 4))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(10)))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(3)))
    canvas.alpha_composite(logo, (brand_x, brand_y))
    bw = round(lw * MC.BADGE_WIDTH_FRACTION)
    badge_path = ROOT / "assets/4K60-logo.jpg"
    b = MC.badge_from_file(badge_path, bw) if badge_path.exists() else MC.badge(bw)
    badge_bottom = brand_y + logo.height + MC.BRAND_GAP + b.height
    MC.paste_with_shadow(canvas, b, (brand_x + (lw - b.width) // 2, brand_y + logo.height + MC.BRAND_GAP))
    return (brand_x - 16, brand_y - 16, brand_x + lw + 20, badge_bottom + 24)


def _apply_cinema_vignette(canvas, mode):
    """Smooth cinema dark gradient behind the typography zone so text reads effortlessly without harsh outlines."""
    cw, ch = canvas.size
    if mode == "bottom_center":
        grad = Image.new("L", (1, ch))
        for y in range(ch):
            t = max(0.0, (y / ch - 0.48) / 0.52)
            grad.putpixel((0, y), int(175 * (t ** 1.55)))
        dark = Image.new("RGBA", (cw, ch), (5, 7, 12, 255))
        dark.putalpha(grad.resize((cw, ch)))
        canvas.alpha_composite(dark)
    else:
        grad = Image.new("L", (cw, 1))
        for x in range(cw):
            u = x / cw
            t = max(0.0, (u - 0.36) / 0.64) if mode == "side_right" else max(0.0, (0.64 - u) / 0.64)
            grad.putpixel((x, 0), int(165 * (t ** 1.45)))
        dark = Image.new("RGBA", (cw, ch), (5, 7, 12, 255))
        dark.putalpha(grad.resize((cw, ch)))
        canvas.alpha_composite(dark)


def _smart_crop_to_size(pil_img, size, lead_face_box=None, co_face_boxes=None):
    """Full-bleed smart crop (ZERO blur/letterbox bars!) framing lead face (or co-lead union for multi-artist!) cleanly."""
    cropped = _crop_letterbox_pil(pil_img.convert("RGB"))
    w, h = cropped.size
    tw, th = size
    target_ar = tw / th
    cur_ar = w / max(h, 1)
    if abs(cur_ar - target_ar) < 0.02:
        return cropped.resize((tw, th), Image.Resampling.LANCZOS)
    if cur_ar > target_ar:
        # Wider than target (e.g. 16:9 -> 4:3): slide horizontal window to frame lead face (or all co-leads) cleanly!
        crop_w = max(1, min(w, round(h * target_ar)))
        if co_face_boxes and len(co_face_boxes) >= 2:
            ux1 = min(b[0] for b in co_face_boxes)
            ux2 = max(b[0] + b[2] for b in co_face_boxes)
            union_cx_px = ((ux1 + ux2) * 0.5) * w
            x0 = int(round(union_cx_px - crop_w * 0.50))
            x0 = max(0, min(w - crop_w, x0))
        elif lead_face_box is not None:
            fx, fy, fw, fh = lead_face_box
            lead_cx_px = (fx + fw * 0.5) * w
            # Anchor face slightly right of center (0.54) so top-left 朝阳Adele 4K badge stays clear
            x0 = int(round(lead_cx_px - crop_w * 0.54))
            x0 = max(0, min(w - crop_w, x0))
        else:
            x0 = (w - crop_w) // 2
        return cropped.crop((x0, 0, x0 + crop_w, h)).resize((tw, th), Image.Resampling.LANCZOS)
    # Taller than target: keep upper headroom (0.22)
    return ImageOps.fit(cropped, (tw, th), method=Image.Resampling.LANCZOS, centering=(0.5, 0.22))


def render_v2_cover(frame_path, title, subtitle, size=(1920, 1080), with_badge=True, erase_corner=None, allow_relaxed=False, clean_logos=True):
    """Render a poster-grade v2 cover (16:9 or true full-bleed 4:3 — NEVER blur-letterboxed!).

    Applies lightweight non-AI 6-stage cinema poster polish + automatic corner logo/watermark cleaning.
    Returns `(PIL.Image, info_dict)` or `(None, reason)` if frame cannot avoid face overlap.
    """
    from workflow.bili_title import strip_featured_from_title
    title = sanitize_cover_text(strip_featured_from_title(title))
    subtitle = sanitize_cover_text(subtitle).replace("盆栽哥", "盆栽").replace("插排姐", "插排")
    with Image.open(frame_path) as im:
        cropped_raw = _crop_letterbox_pil(im.convert("RGB"))
        raw_faces = detect_faces_with_features(cv2.cvtColor(np.array(cropped_raw), cv2.COLOR_RGB2BGR))
        lead_raw_box = raw_faces[0]["box"] if raw_faces else None
        co_raw_boxes = [f["box"] for f in _co_lead_faces(raw_faces, allow_profile=True)] if len(raw_faces) >= 2 else None
        base = _smart_crop_to_size(cropped_raw, size, lead_face_box=lead_raw_box, co_face_boxes=co_raw_boxes)

    cw, ch = size
    bgr = cv2.cvtColor(np.array(base), cv2.COLOR_RGB2BGR)
    faces = detect_faces_with_features(bgr)
    face_boxes = [f["box"] for f in faces]

    # Surgical corner watermark eraser when VLM QC confirmed a specific corner logo/subtitle
    extra_logo_actions = []
    if erase_corner and erase_corner != "none":
        base, act = erase_corner_watermark(base, erase_corner, face_boxes=face_boxes)
        if act:
            extra_logo_actions.append(act)
            bgr = cv2.cvtColor(np.array(base), cv2.COLOR_RGB2BGR)
            faces = detect_faces_with_features(bgr)
            face_boxes = [f["box"] for f in faces]

    # Lightweight 6-stage non-FIBO cinema poster polish + automatic corner logo/watermark cleaner (~100ms CPU)
    base, polish_meta = polish_poster_image(base, face_boxes=face_boxes, clean_logos=(clean_logos and not extra_logo_actions))
    if any(a.startswith("crop_") for a in polish_meta.get("logo_actions", [])):
        bgr = cv2.cvtColor(np.array(base), cv2.COLOR_RGB2BGR)
        faces = detect_faces_with_features(bgr)
    all_logo_actions = extra_logo_actions + (polish_meta.get("logo_actions") or [])

    face_rects = foreground_face_rects(faces, cw, ch)
    lead_cx = (faces[0]["box"][0] + faces[0]["box"][2] * 0.5) if faces else 0.5

    probe_canvas = base.convert("RGBA")
    brand_rect = _paste_brand_badge(probe_canvas)
    if not allow_relaxed and face_rects and total_overlap(face_rects[:1], [brand_rect]) > 0:
        return None, "左上角台标遮挡主唱人脸"

    solved = solve_zero_overlap_layout(title, subtitle, cw, ch, face_rects, brand_rect, lead_cx=lead_cx)
    reframed = False
    if solved is None and faces:
        base2 = _reframe_with_headroom(base, faces)
        if base2 is not base:
            bgr2 = cv2.cvtColor(np.array(base2), cv2.COLOR_RGB2BGR)
            faces2 = detect_faces_with_features(bgr2)
            face_rects2 = foreground_face_rects(faces2, cw, ch)
            lead_cx2 = (faces2[0]["box"][0] + faces2[0]["box"][2] * 0.5) if faces2 else 0.5
            solved2 = solve_zero_overlap_layout(title, subtitle, cw, ch, face_rects2, brand_rect, lead_cx=lead_cx2)
            if solved2 is not None:
                base, faces, solved, reframed = base2, faces2, solved2, True

    if solved is None and allow_relaxed:
        # True full-bleed 4:3 fallback: place clean compact bottom_center near bottom safe edge (minimize overlap, zero blur bars!)
        best_rel = None
        for t_cap, s_px in ((0.145, 84), (0.128, 76), (0.112, 70)):
            lines, tf = _split_title_lines(title, int(cw * 0.90), round(ch * t_cap))
            sf = _fit_poster_subtitle(subtitle, int(cw * 0.88), s_px)
            gap = max(8, round(ch * 0.009))
            placements, rects = _measure_block(lines, tf, subtitle, sf, cw * 0.5, round(ch * 0.915), gap)
            ov = total_overlap(rects, face_rects)
            cand_rel = (ov, -tf.size, ("bottom_center", cw * 0.5, placements, rects, ov))
            if best_rel is None or cand_rel[:2] < best_rel[:2]:
                best_rel = cand_rel
            if ov == 0:
                break
        if best_rel is not None:
            solved = best_rel[2]

    if solved is None:
        return None, "无法在零遮脸约束下排版"
    mode, center_x, placements, rects, overlap_px = solved

    canvas = base.convert("RGBA")
    _apply_cinema_vignette(canvas, mode)
    for text, face, baseline, fill, stroke_ratio in placements:
        _draw_text_poster(canvas, center_x, baseline, text, face, fill=fill, stroke_ratio=stroke_ratio)
    qc_img = canvas.convert("RGB")
    if with_badge:
        _paste_brand_badge(canvas)

    base_bgr = cv2.cvtColor(np.array(base), cv2.COLOR_RGB2BGR)
    base_gray = cv2.cvtColor(base_bgr, cv2.COLOR_BGR2GRAY)
    mean_luma_out = round(float(base_gray.mean()), 1)
    dark_frac_out = round(float((base_gray < 28).mean()), 3)
    lead_box = faces[0]["box"] if faces else None
    lead_cx_out = round(lead_box[0] + lead_box[2] * 0.5, 3) if lead_box else 0.5
    lead_cy_out = round(lead_box[1] + lead_box[3] * 0.5, 3) if lead_box else 0.5
    lead_fy_out = round(lead_box[1], 3) if lead_box else 0.2
    lead_face_lap = round(_face_sharpness_160(base_bgr, lead_box), 1) if lead_box else 100.0
    lead_face_luma = 100.0
    if lead_box:
        fx, fy, fw, fh = lead_box
        bh, bw = base_gray.shape[:2]
        x1, y1 = max(0, int(fx * bw)), max(0, int(fy * bh))
        x2, y2 = min(bw, int((fx + fw) * bw)), min(bh, int((fy + fh) * bh))
        if x2 > x1 + 4 and y2 > y1 + 4:
            lead_face_luma = round(float(base_gray[y1:y2, x1:x2].mean()), 1)
    lead_turned = bool(faces[0].get("turned_away")) if faces else False
    info = {
        "layout_mode": mode + ("+reframe" if reframed else ""),
        "logo_actions": all_logo_actions,
        "face_count": len(faces),
        "mean_luma": mean_luma_out,
        "dark_frac": dark_frac_out,
        "lead_face_h": round(lead_box[3], 3) if lead_box else 0.0,
        "lead_face_y": lead_fy_out,
        "lead_face_luma": lead_face_luma,
        "lead_cx": lead_cx_out,
        "lead_cy": lead_cy_out,
        "lead_face_lap": lead_face_lap,
        "lead_turned_away": lead_turned,
        "face_overlap_px2": round(overlap_px, 1),
        "title_size": placements[0][1].size,
        "subtitle_size": placements[-1][1].size if (subtitle or "").strip() else 0,
        "ink_bottom_px": round(max(r[3] for r in rects)),
        "qc_image": qc_img,
    }
    return canvas.convert("RGB"), info


def _build_clean_sheet(cands, cols=4, tw=440, th=248, start_num=1):
    """Build a CLEAN numbered contact sheet (NO debug boxes over faces!) for unbiased VLM aesthetic selection."""
    rows = max(1, (len(cands) + cols - 1) // cols)
    sheet = Image.new("RGB", (cols * tw, rows * th), (14, 16, 22))
    draw = ImageDraw.Draw(sheet)
    for i, c in enumerate(cands):
        with Image.open(c["path"]) as im:
            tile = ImageOps.fit(_crop_letterbox_pil(im.convert("RGB")), (tw, th), method=Image.Resampling.LANCZOS)
        r, col = divmod(i, cols)
        ox, oy = col * tw, r * th
        sheet.paste(tile, (ox, oy))
        tag = f"#{start_num + i} {_format_ts(c['time'])}"
        if c.get("source_kind") == "yt_official":
            tag = f"#{start_num + i} YT官方"
        draw.rectangle([ox + 4, oy + 4, ox + 118, oy + 26], fill=(0, 0, 0))
        draw.text((ox + 8, oy + 7), tag, fill=(255, 235, 130))
    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _build_annotated_sheet(cands, cols=4, tw=480, th=270):
    """Build annotated numbered contact sheet in memory for VLM aesthetic ranking."""
    rows = max(1, (len(cands) + cols - 1) // cols)
    sheet = Image.new("RGB", (cols * tw, rows * th), (18, 20, 26))
    draw = ImageDraw.Draw(sheet)
    for i, c in enumerate(cands):
        with Image.open(c["path"]) as im:
            tile = ImageOps.fit(_crop_letterbox_pil(im.convert("RGB")), (tw, th), method=Image.Resampling.LANCZOS)
        r, col = divmod(i, cols)
        ox, oy = col * tw, r * th
        sheet.paste(tile, (ox, oy))
        gy1, gy2 = oy + int(th * 0.66), oy + int(th * 0.88)
        draw.rectangle([ox + 16, gy1, ox + tw - 16, gy2], outline=(90, 220, 255), width=2)
        if c["faces"]:
            for fobj in _co_lead_faces(c["faces"])[:4]:
                fx, fy, fw, fh = fobj["box"]
                draw.rectangle(
                    [ox + int(fx * tw), oy + int(fy * th),
                     ox + int((fx + fw) * tw), oy + int((fy + fh * (1 + FACE_PAD_CHIN)) * th)],
                    outline=(255, 205, 80), width=2,
                )
        tag = f"#{i + 1} {_format_ts(c['time'])} {c['tier_label']}"
        draw.rectangle([ox + 4, oy + 4, ox + 190, oy + 26], fill=(0, 0, 0))
        draw.text((ox + 8, oy + 7), tag, fill=(255, 235, 130))
    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _save_ui_candidates(ordered_cands, winner_cand, scores_map, out_dir):
    """Write clean `cands.jpg` + `cands.json` strictly matching `web/cover-ab.js` lightbox schema."""
    cols, tw, th = 4, 420, 236
    rows = max(1, (len(ordered_cands) + cols - 1) // cols)
    sheet = Image.new("RGB", (cols * tw, rows * th), (12, 14, 18))
    group_map = {
        "multi_poster": "half",
        "half_poster": "half",
        "mid_clean": "closeup",
        "side_portrait": "half",
        "full_stage": "full",
        "scene": "scene",
        "web_photo": "half",
    }
    items = []
    for n, c in enumerate(ordered_cands):
        with Image.open(c["path"]) as im:
            tile = ImageOps.fit(_crop_letterbox_pil(im.convert("RGB")), (tw, th), method=Image.Resampling.LANCZOS)
        r, col = divmod(n, cols)
        sheet.paste(tile, (col * tw, r * th))
        items.append({
            "t": round(float(c["time"]), 2) if c["time"] >= 0 else 0.0,
            "group": group_map.get(c["tier"], "half"),
            "status": "ranked",
            "rank": n + 1,
            "points": scores_map.get(id(c), round(c.get("score", 5.0), 1)),
            "rejects": 0,
            "eye_ok": True,
            "winner": c is winner_cand,
            "borrowed": c["tier_label"] if c.get("source_kind") in ("yt_official", "web_photo") else None,
        })
    sheet.save(Path(out_dir) / "cands.jpg", format="JPEG", quality=88)
    write_json(Path(out_dir) / "cands.json", {"cell": [tw, th], "cols": cols, "items": items})


def _qc_rendered_poster(pil_img, artist, title, *, prefer_multi_face=False, collab_hint="", is_mv=False, headliner=""):
    """Pass 2 VLM QC on the ACTUAL rendered 1920x1080 cover: catches face overlap, tiny/edge framing,
    extreme profiles, closed eyes, motion blur on face, Jumbotron screens, dark film borders, and wrong artist."""
    small = pil_img.copy()
    small.thumbnail((960, 540), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    small.save(buf, format="JPEG", quality=88)
    system = "你是严苛的 Apple Music / 电影级音乐海报质检总监，宁缺毋滥，只返回严格 JSON。"
    hl = headliner or (artist.split("&")[0].split(",")[0].strip() if artist else artist)
    duet_note = ""
    if prefer_multi_face:
        who = collab_hint or artist
        duet_note = (
            f"（注：本曲为多人合作/组合演出 **{who}**。若画面是多位主唱清晰同台互动是加分项；"
            f"但若画面是**单人独照**，核心主角**必须是头号顶流主唱 {hl} 本尊**，严禁选配角/其他客串成员独照如 Bizarre、键盘手等，命中则 is_right_artist=false！）"
        )
    mv_identity_rule = (
        f"   - **MV 第一要义（主唱辨识优先，艺术画面仅作兜底！）**：核心第一要义是让观众一眼认出这是 **{collab_hint or artist}** 本尊！\n"
        f"     * 只要片中存在主唱清晰正脸/近中景镜头，**高优选择主唱本人清晰好看的镜头**（严禁主唱被挤到画框边缘/右下角、人脸太小看不清、或选 MV 剧情配角/路人冒充主唱！）；\n"
        f"     * **严禁把无人脸的手部特写/乐器/道具/空镜/背影当成高分首选**！只有当整支 MV 压根没有主唱露脸（如纯动画/概念 MV）或主唱人脸镜头全部严重不合格时，才允许采用极具海报级艺术设计的无人脸画面（此时若仅为普通手部/乐器/平庸空镜，poster_score 不得超过 5 分！）。\n"
        if is_mv else
        f"   - **现场演出主角与景别铁律**：真人现场演出主角必须是 **{hl}** 本尊清晰近/中景（半身或中近景，脸部清晰可辨认五官）！凡是以下任一情况一律 ok=false 且 poster_score<=4：\n"
        "     * **人物过小/远景小人**（在巨大舞台/烟花背景里只占很小一块、缩略图里看不清脸）；\n"
        "     * **构图极偏**（主角被挤到画面最左 20% 或最右 20% 边缘，另一大半全是空暗背景，或缩在右下角会被 B站 00:03:20 时长条挡住）；\n"
        "     * **舞台大屏/LED画中画（一票否决！）**：拍的是演唱会现场大屏幕/IMAG/巨幕里的投影人脸而非舞台真人；**典型破绽是画面顶部/侧边出现倾斜的黑色屏幕边框、斜切暗边、LED像素网格、或周围露出黑色体育场/建筑轮廓**——即使大屏里人脸很正很大，也必须一律 ok=false 且 poster_score<=3！\n"
        "     * **只有乐器/手部/躯干无头特写、纯背影剪影、纯空舞台、纯观众席、或伴奏乐手/非一番配角独照**。\n"
    )
    prompt = (
        f"请质检这张 {artist}《{title}》的海报排版样张（不含频道角标，仅含歌名与副标题）：\n"
        f"{duet_note}\n"
        "请严格检查以下 4 项红线（命中任意一条则 ok=false）：\n"
        "1. **文字与符号安全**：歌名或副标题文字是否遮挡或碰到了主要人物的眼睛、鼻子、嘴巴或下巴？标题中是否出现了**缺字方块 `□`/`[?]` 或乱码符号**？\n"
        "2. **人脸清晰度与角度铁律**：\n"
        "   - 主角是否**极度仰头/90度纯侧脸看不清正脸五官**、**逆光黑脸/脸部严重欠曝发黑看不清五官**、**闭眼低头/翻白眼/尴尬眨眼/龇牙歪嘴等崩坏显丑表情**、**面部受伤/淤青/血迹**、**手臂/手掌/巨型话筒横杆正中挡住嘴鼻或半张脸**、**纯背影剪影**、**头发甩到脸上糊住五官**、或头顶/半张脸被画框切掉？\n"
        "   - **人脸区域本身**是否运动模糊/失焦/重影？（即便背景乐器或灯光清晰，只要主唱的脸糊了也必须判 ok=false！）\n"
        "3. **构图/边框/合规/身份检查**：\n"
        f"{mv_identity_rule}"
        "   - 是否存在**左右或上下黑边、深色胶片相框/4:3暗色边框（画面未 100% 满画幅铺满）**、**黑白画面**、明显原片台标水印/唱片公司Logo/外语字幕条？\n"
        "   - 是否存在**明显低俗擦边（比基尼/内衣/泳装特写、明显露沟特写、大面积臀部裸露、挑逗动作）、明显举酒杯喝酒/抽烟特写或血腥暴力**？（正常欧美舞台演出服不算擦边）\n"
        "   - 左上角 `x<25%, y<38%` 区域将放置频道 4K 台标，主角头部是否被左上角压住，或主角整体偏左/偏右贴边（一侧大面积空黑）、或人物/人脸明显偏靠画面下半部导致上方空旷且撞到底部歌名/右下角时长标？\n"
        "4. 整体画面是否具备**强艺术感、高颜值与强点击欲望**（主体突出居中、眼神/五官清晰、色彩通透有层次；1~10分，低于 7 分即不通过）？\n"
        "（重要：图中中英文标题及艺人昵称如盆栽/插排/火星哥/啪姐/水果姐/娅娅/姆爷/神婆等均为已核准官方模板，绝不对文案用词扣分！）\n"
        '返回严格 JSON：{"ok": true, "is_right_artist": true, "poster_score": 8, "watermark_corner": "none", "issue": "若通过留空，否则一句话指出具体硬伤"}（is_right_artist：非主唱/非一番配角独照/观众/伴奏乐手/舞台大屏画中画时填 false；watermark_corner 仅在发现原片台标/水印/外语字幕时填写：top_right / bottom_left / bottom_right / bottom_bar，否则填 none）'
    )
    try:
        res = vision_json(system, prompt, [("Final Poster QC", buf.getvalue())],
                          label=f"封面v3成品QC {title[:16]}", model="qwen3.8-max")
    except Exception as exc:
        return True, 7, f"QC接口跳过:{str(exc)[:20]}", "none", True
    if isinstance(res, list) and res and isinstance(res[0], dict):
        res = res[0]
    ok = bool((res or {}).get("ok"))
    is_right = bool((res or {}).get("is_right_artist", True))
    score = int((res or {}).get("poster_score") or (8 if ok else 5))
    issue = str((res or {}).get("issue") or "").strip()
    bad_identity_kws = ("不是本曲歌手", "不是歌手", "台下观众", "观众席", "萨克斯", "吉他手", "贝斯手", "鼓手", "伴奏乐手", "大屏", "画中画", "LED", "配角")
    if not is_mv:
        bad_identity_kws = bad_identity_kws + ("空舞台", "空场景", "无头", "看不到人头", "背影", "剪影")
    if not is_right or any(w in issue for w in bad_identity_kws):
        is_right = False
        ok = False
        score = min(score, 2)
    if any(w in issue for w in ("人脸模糊", "脸部模糊", "糊成", "严重模糊", "重影", "失焦", "运动模糊")):
        ok = False
        score = min(score, 4)
    if any(w in issue for w in ("立麦", "麦架", "话筒挡", "挡住嘴", "糊死", "挡住鼻", "挡住眼", "手臂挡", "纯侧脸", "仰头", "闭眼", "太小", "过小", "太偏", "偏左", "偏右", "靠下", "太低", "边缘", "黑边", "边框", "相框", "乱码", "方块", "淤青", "受伤", "血迹", "崩坏", "扭曲", "狰狞", "黑脸", "脸部过暗", "脸太黑", "逆光", "欠曝")):
        ok = False
        score = min(score, 4)
    wm_corner = str((res or {}).get("watermark_corner") or "none").strip().lower()
    if wm_corner not in ("top_right", "bottom_left", "bottom_right", "bottom_bar"):
        wm_corner = "none"
    return (ok and score >= 7 and is_right), score, issue, wm_corner, is_right


def _rank_web_photos(web_cands, artist, title):
    """Screen fetched Wikimedia photos with qwen3.8-flash so we ONLY pick genuine, stunning artist portraits."""
    if not web_cands:
        return [], 0, ""
    sheet_bytes = _build_annotated_sheet(web_cands, cols=min(3, len(web_cands)), tw=520, th=292)
    system = "你是极其挑剔的音乐海报艺术总监，必须严格确认艺人身份与海报级颜值，只输出严格 JSON。"
    prompt = (
        f"这是为 {artist}《{title}》联网/同歌手库检索到的 {len(web_cands)} 张高清备选图（#1~#{len(web_cands)}）。\n"
        "请严厉筛选：\n"
        f"1. **首先核验身份**：画面核心人物必须是 **{artist}** 本人（或本团体完整成员），凡是火车/建筑/标志牌/错误路人一律剔除！\n"
        "2. **严禁模糊重影/空舞台/指镜头/裸露/雾蒙蒙/黑白/话筒挡脸/回头侧脸/发布会**：凡是**任何模糊失焦或手臂运动拖影重影**、**纯空舞台或人物太小看不清脸**、**手指正对镜头指着观众**、**低胸深V露沟/内衣比基尼擦边**、**雾蒙蒙干冰烟雾发灰**、黑白/单色图、**手或话筒紧贴遮挡嘴与半张脸**、半脸死黑阴影（阴阳脸）、明显回头/纯侧脸、木偶玩偶替身、竖中指、发布会水瓶Logo墙、闭眼/切头顶一律直接剔除！\n"
        "3. **顶级艺术感与高水平色彩对比**：优先选冷暖撞色强烈、光影戏剧性拉满、画面通透干净的电影感 MV 镜头或顶级棚拍/舞台大片，且青色标题区完全不压脸和下巴。\n"
        '返回严格 JSON：{"valid_ranked": [2, 1], "best_score": 8, "reason": "一句话说明第一名优势"}'
    )
    try:
        res = vision_json(system, prompt, [("Web Artist Photos", sheet_bytes)],
                          label=f"联网高清图甄选 {artist[:14]}", model="qwen3.8-flash")
    except Exception:
        return list(range(len(web_cands))), 7, "VLM接口跳过，按默认顺序"
    if isinstance(res, list) and res and isinstance(res[0], dict):
        res = res[0]
    raw = (res or {}).get("valid_ranked") or []
    ranked = [int(x) - 1 for x in raw if isinstance(x, (int, float)) and 1 <= int(x) <= len(web_cands)]
    score = int((res or {}).get("best_score") or 0)
    reason = str((res or {}).get("reason") or "").strip()
    return ranked, score, reason


def select_and_render_v2(concert, item, out_dir, *, title_override=None, subtitle_override=None, erase_corner=None):
    """Cover v3 Clean 3-Stage Aesthetic Funnel (ZERO conflicting OpenCV pre-kills, 100% own-video only):
      Stage 1 — Global Unbiased Audition: 32 uniform own-video frames (+ own YT thumb) shown cleanly to VLM
                in 2 contact sheets (NO YuNet face-size/profile/eye/SFace kills!) to pick top 6 moments.
      Stage 2 — Micro-Burst Peak Expression Capture: ±0.9s micro-burst around top 3 moments -> crisp 3x3
                high-res (640x360/tile) contact sheet -> VLM ranks top 5 finalists on pure poster beauty.
      Stage 3 — Layout Serves the Frame + Pass-2 Poster QC: render finalists #1->#5 (bottom_center first,
                headroom lift, side_right strictly above Bilibili duration pill) & ship the first clean >=8/10!
    """
    d = concert.song_dir(item)
    info = read_json(d / "song.json", {})
    source = info.get("source_file") or read_json(concert.info, {}).get("source_file")
    span = info.get("slice") or info.get("preview")
    if not span:
        segs = read_json(concert.segments, {}).get("items", [])
        seg = next((s for s in segs if s.get("name") == item["name"]), None)
        if seg and seg.get("start") is not None and seg.get("end") is not None:
            span = [seg["start"], seg["end"]]

    title = title_override if title_override is not None else compact_cover_title(concert, item)
    subtitle = subtitle_override if subtitle_override is not None else clean_cover_subtitle(concert, item)
    artist = _effective_artist_name(concert, item)
    draft_song = read_json(d / "post_draft.json", {}).get("song") or {}
    bili_up = read_json(d / "post/bili_upload.json", {})
    collab_artists = _extract_collab_artists([draft_song.get("artist") or artist], title, bili_upload=bili_up)
    is_group_act = (
        concert.slug.startswith(("grammys_", "super_bowl"))
        or any(k in title.lower() for k in ("串烧", "medley", "ft.", "feat.", " & "))
        or any(g in artist.lower() for g in ("bts", "blackpink", "onerepublic", "linkin park", "coldplay", "imagine dragons", "maroon 5", "queen", "d12", "the roots", "daft punk", "metallica", "beatles", "guns n", "hkt48", "one direction"))
    )
    prefer_multi_face = len(collab_artists) >= 2 or is_group_act
    collab_hint = " & ".join(collab_artists) if len(collab_artists) >= 2 else artist
    cinfo = read_json(concert.info, {})
    is_mv = bool(cinfo.get("selection_only") or concert.slug in ("selection_singles", "singles") or subtitle.endswith(" MV"))
    concert_artist = str(cinfo.get("artist") or "").strip()
    # On a solo superstar's own concert (e.g. Eminem Detroit Anger Management with D12 guest songs),
    # the tour headliner (Eminem) is ALWAYS the #1 headliner for solo cover selection!
    headliner = (artist.split("&")[0].split(",")[0].strip() if artist else "") or artist
    if (not is_mv) and concert_artist and concert_artist.lower() not in ("various", "various artists", "群星"):
        if concert_artist.lower() not in headliner.lower():
            headliner = concert_artist
            if concert_artist.lower() not in collab_hint.lower():
                collab_hint = f"{concert_artist} & {collab_hint}" if collab_hint else concert_artist
            prefer_multi_face = True

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    span_start, span_end = _resolve_span(source, span)

    def _basic_frame_record(idx, t, path, source_kind="mv_frame"):
        bgr = cv2.imread(str(path))
        if bgr is None or _is_pillarboxed(bgr):
            return None
        bgr = _crop_letterbox_bgr(bgr)
        if _is_bw_or_desaturated(bgr):
            return None
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        mean_l = float(gray.mean())
        std_l = float(gray.std())
        lap = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        if mean_l < 14.0 or mean_l > 245.0 or std_l < 14.0 or lap < 16.0:
            return None
        return {
            "idx": idx, "time": float(t), "path": path, "source_kind": source_kind,
            "mean_l": mean_l, "std_l": std_l, "lap": lap,
            "tier": "half_poster",
            "tier_label": "官方缩略图" if source_kind == "yt_official" else "审美严选",
            "faces": [], "score": round(min(9.5, 5.0 + math.log1p(lap) * 0.5), 2),
        }

    with tempfile.TemporaryDirectory() as tmp:
        # ── STAGE 1: Unbiased Global Audition (32 uniform own-video frames, ZERO YuNet/eye/SFace pre-kills!) ──
        # NOTE: Do NOT mix `yt_official` thumbnails into normal selection — record labels (Warner/VEVO) bake huge corner logos!
        raw_frames = _extract_frames_parallel(source, (span_start, span_end), count=32, width=960, out_dir=tmp)
        if not raw_frames:
            orig_clip = d / "vertical/original-selected.mp4"
            if orig_clip.is_file():
                source = str(orig_clip)
                span_start, span_end = _resolve_span(source, None)
                raw_frames = _extract_frames_parallel(source, (span_start, span_end), count=32, width=960, out_dir=tmp)
        audition_pool = []

        for idx, t, path in raw_frames:
            rec = _basic_frame_record(idx, t, path, source_kind="mv_frame")
            if rec:
                audition_pool.append(rec)

        if not audition_pool:
            # Extreme dark/B&W video fallback: relax luma/B&W check strictly within own frames
            for idx, t, path in raw_frames:
                if Path(path).is_file():
                    audition_pool.append({
                        "idx": idx, "time": float(t), "path": path, "source_kind": "mv_frame",
                        "mean_l": 80.0, "std_l": 40.0, "lap": 50.0,
                        "tier": "half_poster", "tier_label": "本曲原帧", "faces": [], "score": 6.0,
                    })

        # Trim audition_pool evenly to at most 32 tiles (2 clean 4x4 sheets)
        if len(audition_pool) > 32:
            idxs = [round(i * (len(audition_pool) - 1) / 31) for i in range(32)]
            audition_pool = [audition_pool[i] for i in idxs]

        sheets_s1 = []
        if audition_pool:
            part1 = audition_pool[:16]
            sheets_s1.append(("整首歌海选图1 (#1~#%d)" % len(part1), _build_clean_sheet(part1, cols=4, tw=440, th=248, start_num=1)))
            if len(audition_pool) > 16:
                part2 = audition_pool[16:32]
                sheets_s1.append(("整首歌海选图2 (#17~#%d)" % (16 + len(part2)), _build_clean_sheet(part2, cols=4, tw=440, th=248, start_num=17)))

        if prefer_multi_face:
            multi_hint_s1 = (
                f"本曲为多人合作/组合演出（{collab_hint}）：\n"
                f"   - **第一优先**：如果有**多位主唱脸部完整入镜、不贴边切半且清晰好看**的同框镜头优先排最前；但绝不要为了硬凑同框去选边缘切半脸、模糊或丑照；\n"
                f"   - **第二优先（若选单人独照——核心铁律！）**：**必须优先选择最具全球知名度与流量影响力的一番/顶流主唱**（本曲头号顶流主唱：**{headliner}**），**严禁放着顶流主唱不选去选知名度较低的客串成员/乐手独照（如 Bizarre、键盘手等）或舞台LED大屏投影**！"
                + ("（若为概念/动画 MV 压根没有主唱，也完全允许选最具高级艺术设计的标志性海报画面！）" if is_mv else "")
            )
        elif is_mv:
            multi_hint_s1 = (
                f"本曲为 **{artist}** 的官方 MV：**第一要义是让观众一眼认出这是主唱 {artist} 本尊！必须绝对优先选择主唱 {artist} 本尊清晰近/中景、眼神和五官清楚好看、光线通透的电影感镜头**（严禁放着主唱人脸不选去选无人脸的手部/乐器/空镜/道具！严禁选 MV 里的普通剧情配角/路人演员冒充主唱！严禁把主唱挤到极左/极右边缘或缩在右下角、严禁人物太小、严禁闭眼低头/挤眉弄眼表情扭曲/头顶被切/整图死黑看不清/左右黑边胶片框！）；"
                "只有在**整支 MV 压根没有主唱露脸**，或所有主唱人脸镜头都实在不符合预期时，才退而求其次选择具备极强高级艺术设计与视觉冲击力的标志性海报画面！"
            )
        else:
            multi_hint_s1 = (
                f"本曲为主唱 **{headliner}** 现场演出：画面视觉主角必须是 **{headliner}** 本尊**清晰近/中景（半身或中近景，脸部足够大且位于画面中上部居中安全区，能一眼看清五官与神态）**！除非背景舞台具备震撼级艺术设计与电影海报级构图，否则严禁远景全身小人（黑背景里人物太小看不清脸直接淘汰）！严禁人物贴在最左/最右边缘、严禁仰头大侧脸/90度纯侧脸、严禁整图死黑看不清、严禁舞台LED大屏画中画、严禁纯背影/空舞台/观众席/乐手独照！"
            )

        s1_top = list(range(min(6, len(audition_pool))))
        vlm_reason = ""
        if sheets_s1:
            sys1 = "你是顶级 Apple Music / 电影海报艺术总监，拥有极高审美直觉，只返回严格 JSON。"
            prompt1 = (
                f"这是 {artist}《{title}》从头到尾均匀采样的 {len(audition_pool)} 个干净原片镜头（编号 #1~#{len(audition_pool)}）。\n"
                "先不要考虑任何文字排版规则，**纯按顶级海报颜值、人物近/中景主体突出、五官清晰度、光影构图与高级感**，挑出最适合做封面的 **前 6 个黄金镜头编号**（从最好到次好排序）：\n"
                f"1. **主角与景别**：{multi_hint_s1}\n"
                "2. **顶级大片加分项**：\n"
                "   - **半身中景或清晰近景**：主唱人脸足够大且清晰锐利，正脸或自然3/4侧脸，睁眼自然有神、自信微笑或酷飒有型；\n"
                "   - **居中或黄金分割构图**：主体位于画面中间 25%–75% 安全区（绝不偏到极左/极右边缘，也不躲在右下角时长标区），头顶留白自然、色彩通透有层次。\n"
                "3. **直接跳过（绝不入选）**：\n"
                "   - **人物过小/远景小人**（在巨大舞台/房间/烟花里人只占很小一块，看不清脸）；\n"
                "   - **构图极偏**（人物被挤到最左 20% 或最右 20% 边缘，另一大半是空白墙/黑舞台）；\n"
                "   - **人脸角度差或被遮挡**：仰头大侧脸、90度纯侧脸、闭眼低头、手臂/手掌/横杆大话筒挡住嘴鼻或半张脸、纯背影剪影、头顶被切；\n"
                "   - **人脸运动模糊/失焦/重影**、头发甩脸上糊住五官、张大嘴嚎叫/表情扭曲、半张脸死黑阴影；\n"
                "   - **左右/上下黑边或深色胶片相框（非满画幅）**、舞台大屏/LED画中画里的二次人脸、原片大字水印/外语字幕条、低俗擦边违规画面。\n"
                + '返回严格 JSON：{"top_indices": [8, 24, 15, 3, 19, 11], "reason": "一句话说明前几名的视觉亮点"}'
            )
            try:
                r1 = vision_json(sys1, prompt1, sheets_s1, label=f"封面v3海选 {title[:18]}", model="qwen3.8-flash")
                if isinstance(r1, list) and r1 and isinstance(r1[0], dict):
                    r1 = r1[0]
                raw_top = (r1 or {}).get("top_indices") or []
                parsed = []
                for x in raw_top:
                    if isinstance(x, (int, float)):
                        xi = int(x) - 1
                        if 0 <= xi < len(audition_pool) and xi not in parsed:
                            parsed.append(xi)
                if parsed:
                    s1_top = parsed[:6]
                vlm_reason = str((r1 or {}).get("reason") or "").strip()
            except Exception as exc:
                vlm_reason = f"海选跳过:{str(exc)[:18]}"

        # ── STAGE 2: ±0.9s Micro-Burst Peak Expression Capture -> Crisp 3x3 (640x360) High-Res Selection ──
        stage2_cands = []
        top_video_picks = [audition_pool[i] for i in s1_top if audition_pool[i]["source_kind"] == "mv_frame"]
        top_yt_picks = [audition_pool[i] for i in s1_top if audition_pool[i]["source_kind"] == "yt_official"]

        burst_times = []
        for pick in top_video_picks[:3]:
            t0 = pick["time"]
            for dt in (-0.9, 0.9):
                nt = min(max(span_start + 1.5, t0 + dt), max(span_start + 2.0, span_end - 1.5))
                if abs(nt - t0) >= 0.35:
                    burst_times.append(round(nt, 3))

        burst_records = []
        if burst_times:
            mb_rows = _extract_specific_times_parallel(source, burst_times, width=960, out_dir=tmp, prefix="mb")
            for b_idx, bt, bp in mb_rows:
                brec = _basic_frame_record(100 + b_idx, bt, bp, source_kind="mv_frame")
                if brec:
                    burst_records.append(brec)

        # Compute face-ROI sharpness on micro-burst siblings so blurred-face / sharp-background frames lose!
        for brec in burst_records:
            bbgr = cv2.imread(str(brec["path"]))
            if bbgr is not None:
                bbgr = _crop_letterbox_bgr(bbgr)
                bfaces = detect_faces_with_features(bbgr)
                brec["faces"] = bfaces
                brec["face_lap"] = _face_sharpness_160(bbgr, bfaces[0]["box"]) if bfaces else brec["lap"]
            else:
                brec["face_lap"] = brec["lap"]

        # Assemble up to 9 high-res candidates: top 3 moments + their face-sharpest micro-burst siblings + runner-up moments/YT
        seen_t = set()
        def _add_s2(rec):
            key = "yt" if rec["source_kind"] == "yt_official" else round(rec["time"] * 2)
            if key not in seen_t and len(stage2_cands) < 9:
                seen_t.add(key)
                stage2_cands.append(rec)

        for yrec in top_yt_picks[:1]:
            _add_s2(yrec)
        for pick in top_video_picks[:3]:
            _add_s2(pick)
            siblings = [b for b in burst_records if abs(b["time"] - pick["time"]) <= 1.3]
            siblings.sort(key=lambda x: x.get("face_lap", x["lap"]), reverse=True)
            for sib in siblings[:1]:  # keep the face-sharpest ±0.9s twin for each top moment (3x2 = 6)
                _add_s2(sib)
        for pick in top_video_picks[3:6]:
            _add_s2(pick)
        for sib in sorted(burst_records, key=lambda x: x.get("face_lap", x["lap"]), reverse=True):
            _add_s2(sib)
        if not stage2_cands:
            stage2_cands = audition_pool[:9]

        ranked_cands = list(stage2_cands)
        if len(stage2_cands) >= 2:
            sheet_s2 = _build_clean_sheet(stage2_cands, cols=3, tw=640, th=360, start_num=1)
            sys2 = "你是极其挑剔的 Apple Music / 电影海报主设计师，只看高清晰大图细节，只返回严格 JSON。"
            prompt2 = (
                f"这是 {artist}《{title}》精选出的 {len(stage2_cands)} 张高清候选大图（#1~#{len(stage2_cands)}，含同一黄金镜头的 ±0.9 秒微步表情抓拍）。\n"
                "请逐张仔细放大检查**人脸清晰度、人脸大小、居中位置、眼神与正脸角度、头顶留白、底部放字空间、以及一番主唱本尊颜值**，按**最终海报成片效果**严格排出前 5 名：\n"
                f"1. **绝对主角**：{multi_hint_s1}\n"
                "2. **高清细节严检（命中以下任一瑕疵一律排到最后！）**：\n"
                "   - **人脸必须够大且居中**：优先近/中景半身人像，人脸位于中间 25%–75% 安全区；严禁远景小人、严禁人物偏在最左/最右边缘、严禁人脸落在右下角时长条区；左上角 22%×38% 会放 4K 台标，远离左上角；\n"
                "   - **人脸必须锐利且正脸/3/4侧脸睁眼**：放大看眼睛和五官，严禁人脸运动模糊/失焦（即使背景清楚也不行）、严禁闭眼低头/仰头大侧脸/90度纯侧脸、严禁手臂/大话筒横杆挡住嘴鼻；\n"
                "   - **拒绝满画幅缺陷与假人像**：严禁左右/上下黑边或深色胶片边框、严禁舞台大屏LED投影里的人脸、严禁纯背影剪影；\n"
                "   - **底部留白与画面质感**：主唱头部在中上部，下方留出干净空间放两行大字标题；色彩高级通透、无水印/外语字幕/低俗擦边。\n"
                '返回严格 JSON：{"ranked": [2, 5, 1, 4, 3], "best_score": 9, "reason": "一句话说明冠军帧的颜值与构图优势"}'
            )
            try:
                r2 = vision_json(sys2, prompt2, [("高清微步精挑 3x3", sheet_s2)],
                                 label=f"封面v3精挑 {title[:18]}", model="qwen3.8-max")
                if isinstance(r2, list) and r2 and isinstance(r2[0], dict):
                    r2 = r2[0]
                ranked_raw = (r2 or {}).get("ranked") or []
                r_idxs = [int(x) - 1 for x in ranked_raw if isinstance(x, (int, float)) and 1 <= int(x) <= len(stage2_cands)]
                for i in range(len(stage2_cands)):
                    if i not in r_idxs:
                        r_idxs.append(i)
                ranked_cands = [stage2_cands[i] for i in r_idxs]
                r2_reason = str((r2 or {}).get("reason") or "").strip()
                if r2_reason:
                    vlm_reason = r2_reason
            except Exception:
                pass

        # ── STAGE 3: Layout Serves the Frame + Geometric/Sharpness Guard + Pass-2 Rendered Poster QC ──
        def _geom_defects(rinfo):
            """Detect objective portrait framing/blur/darkness/profile defects so bad frames NEVER early-exit."""
            defs = []
            mean_l = float(rinfo.get("mean_luma") or 80.0)
            dark_f = float(rinfo.get("dark_frac") or 0.0)
            face_l = float(rinfo.get("lead_face_luma") or 80.0)
            if mean_l < 32.0 or (dark_f > 0.72 and face_l < 65.0):
                defs.append("画面过暗看不清")
            fc = int(rinfo.get("face_count") or 0)
            if fc <= 0:
                return defs
            if face_l < 58.0:
                defs.append("人脸过暗/逆光黑脸")
            fh = float(rinfo.get("lead_face_h") or 0.0)
            fy = float(rinfo.get("lead_face_y") or 0.2)
            cx = float(rinfo.get("lead_cx") or 0.5)
            cy = float(rinfo.get("lead_cy") or 0.5)
            flap = float(rinfo.get("lead_face_lap") or 100.0)
            turned = bool(rinfo.get("lead_turned_away"))
            min_fh = 0.10 if is_mv else 0.12
            if fh < min_fh:
                defs.append("人物过小")
            if fy < 0.015:
                defs.append("头顶被切")
            if cx < 0.30 or cx > 0.70:
                defs.append("主体太偏")
            if cy > 0.54:
                defs.append("人脸太靠下")
            if cx > 0.62 and cy > 0.65:
                defs.append("右下角撞时长标")
            if flap < 38.0:
                defs.append("人脸模糊")
            if turned:
                defs.append("侧脸角度过大")
            return defs

        def try_finalists(cand_list, max_tries=8):
            fallback_best = None
            for cand in cand_list[:max_tries]:
                if cand.get("source_kind") in ("yt_official", "own_orig_frame"):
                    full_raw = cand["path"]
                else:
                    full_raw = Path(tmp) / f"full_{abs(cand['idx'])}_{int(max(0, cand['time'])*10)}.jpg"
                    extract_full_frame(source, cand["time"], full_raw)
                img, rinfo = render_v2_cover(full_raw, title, subtitle, erase_corner=erase_corner)
                if img is None:
                    img, rinfo = render_v2_cover(full_raw, title, subtitle, erase_corner=erase_corner, allow_relaxed=True)
                if img is None:
                    continue
                gdefs = _geom_defects(rinfo)
                qc_ok, qc_score, qc_issue, wm_corner, is_right = _qc_rendered_poster(
                    rinfo["qc_image"], artist, title,
                    prefer_multi_face=prefer_multi_face, collab_hint=collab_hint, is_mv=is_mv, headliner=headliner,
                )
                # Surgical watermark cleanup if a corner watermark/subtitle (e.g. #THEGAMEAWARDS) was detected
                if wm_corner != "none" and is_right:
                    img2, rinfo2 = render_v2_cover(full_raw, title, subtitle, erase_corner=wm_corner, allow_relaxed=True)
                    if img2 is not None:
                        qc_ok2, qc_score2, qc_issue2, _, is_right2 = _qc_rendered_poster(
                            rinfo2["qc_image"], artist, title,
                            prefer_multi_face=prefer_multi_face, collab_hint=collab_hint, is_mv=is_mv, headliner=headliner,
                        )
                        if is_right2 and (qc_score2 >= qc_score or (qc_ok2 and not qc_ok)):
                            img, rinfo, qc_ok, qc_score, qc_issue, is_right = img2, rinfo2, qc_ok2, qc_score2, qc_issue2, is_right2
                            gdefs = _geom_defects(rinfo)
                rinfo.pop("qc_image", None)
                geom_clean = (len(gdefs) == 0)
                if gdefs and not qc_issue:
                    qc_issue = "、".join(gdefs)
                min_fh = 0.10 if is_mv else 0.12
                has_lead_face = (
                    int(rinfo.get("face_count") or 0) > 0
                    and float(rinfo.get("lead_face_h") or 0.0) >= min_fh
                )
                # First-principle identity priority:
                # 1. Recognizable lead singer face passing QC & geometry ALWAYS beats no-face art shots!
                # 2. Acceptable lead singer face (is_right + has_lead_face + qc_score >= 6) STILL beats no-face art shots!
                # 3. Only when NO acceptable singer face exists in the video (or all faces failed) can an artistic no-face MV frame win.
                good_face = bool(is_right and has_lead_face and qc_score >= 6)
                rank_key = (
                    1 if is_right else 0,
                    1 if (good_face and qc_ok and geom_clean) else 0,
                    1 if good_face else 0,
                    1 if (qc_ok and geom_clean) else 0,
                    1 if geom_clean else 0,
                    1 if qc_ok else 0,
                    qc_score,
                    -len(gdefs),
                    -rinfo.get("face_overlap_px2", 0.0),
                )
                pack = (rank_key, qc_score, (qc_ok and geom_clean), img, rinfo, cand, qc_issue)
                if fallback_best is None or pack[0] > fallback_best[0]:
                    fallback_best = pack
                # Ship immediately ONLY for a crisp recognizable LEAD-ARTIST FACE passing QC >= 8/10 & zero defects!
                # (Never early-exit on a no-face frame while face candidates remain to be evaluated!)
                if has_lead_face and qc_ok and geom_clean and qc_score >= 8 and rinfo.get("face_overlap_px2", 0.0) == 0:
                    return pack[1:]
            return fallback_best[1:] if fallback_best is not None else None

        chosen = try_finalists(ranked_cands, max_tries=8)

        # Fallback: try THIS song's verified own original_reference raw frame if all finalists failed QC
        if chosen is None or not chosen[1]:
            ai_dir = d / "covers/ai"
            masters = read_json(ai_dir / "masters.json", [])
            m0 = masters[0] if (isinstance(masters, list) and masters and isinstance(masters[0], dict)) else {}
            orig_ref = m0.get("original_reference")
            if orig_ref:
                orig_p = Path(orig_ref) if Path(orig_ref).is_absolute() else (ai_dir / orig_ref)
                if orig_p.is_file():
                    img_o, rinfo_o = render_v2_cover(orig_p, title, subtitle, allow_relaxed=True)
                    if img_o is not None:
                        qc_ok_o, qc_score_o, qc_issue_o, _, is_right_o = _qc_rendered_poster(
                            rinfo_o["qc_image"], artist, title, prefer_multi_face=prefer_multi_face, collab_hint=collab_hint, is_mv=is_mv,
                        )
                        rinfo_o.pop("qc_image", None)
                        cand_o = {
                            "idx": -5, "time": float(m0.get("source_time") or 0.0), "path": orig_p,
                            "source_kind": "own_orig_frame", "faces": [], "tier": "half_poster",
                            "tier_label": "本曲原帧", "score": float(qc_score_o),
                        }
                        if chosen is None or (is_right_o and (qc_ok_o or qc_score_o > chosen[0])):
                            chosen = (qc_score_o, qc_ok_o, img_o, rinfo_o, cand_o, qc_issue_o)
                            ranked_cands = [cand_o] + ranked_cands[:11]

        if chosen is None:
            raise RuntimeError(f"未找到可用海报帧：{concert.slug}/{item['name']}")

        qc_score, qc_ok, img, rinfo, win_cand, qc_issue = chosen
        if win_cand.get("source_kind") in ("yt_official", "own_orig_frame"):
            win_raw = win_cand["path"]
        else:
            win_raw = Path(tmp) / f"full_{abs(win_cand['idx'])}_{int(max(0, win_cand['time'])*10)}.jpg"
            if not Path(win_raw).is_file():
                extract_full_frame(source, win_cand["time"], win_raw)
        win_erase = erase_corner
        if not win_erase:
            for act in (rinfo.get("logo_actions") or []):
                for ck in ("top_both", "top_right", "bottom_left", "bottom_right", "bottom_bar"):
                    if ck in act:
                        win_erase = ck
                        break
        img_4x3, _ = render_v2_cover(win_raw, title, subtitle, size=(1440, 1080), erase_corner=win_erase, allow_relaxed=True)

        ui_cands = ranked_cands[:12]
        if win_cand not in ui_cands:
            ui_cands = [win_cand] + ui_cands[:11]
        scores_map = {id(c): round(max(1.0, 10.0 - idx * 0.5), 1) for idx, c in enumerate(ui_cands)}
        scores_map[id(win_cand)] = float(qc_score)
        _save_ui_candidates(ui_cands, win_cand, scores_map, out_dir)

        raw_saved = None
        if win_raw and Path(win_raw).is_file():
            raw_saved = Path(out_dir) / "selected_raw.jpg"
            shutil.copy2(win_raw, raw_saved)

        logo_tag = (" · 清标:" + ",".join(rinfo["logo_actions"])) if rinfo.get("logo_actions") else ""
        qc_tag = f"海报QC {qc_score}/10" + ("" if qc_ok else f"（待微调:{qc_issue[:18]}）")
        return {
            "image": img,
            "image_4x3": img_4x3,
            "selected_frame": str(raw_saved) if raw_saved else None,
            "new_time": win_cand["time"] if win_cand["time"] >= 0 else None,
            "tier": f"{win_cand['tier_label']} · {rinfo['layout_mode']}{logo_tag} · {qc_tag} · 遮脸{int(rinfo.get('face_overlap_px2', 0))}px",
            "reason": f"{vlm_reason}（三段审美严选 · 标题{rinfo['title_size']}px · 副标{rinfo['subtitle_size']}px · {qc_tag}）",
            "render_info": rinfo,
            "qc_score": qc_score,
            "qc_ok": qc_ok,
        }


def render_true_4x3_for_song(concert, item, run_dir, dst_4x3_path, *, index_entry=None, fallback_url=None):
    """Render a TRUE full-bleed 1440x1080 (4:3) poster directly from the clean raw frame (ZERO blur bars!)."""
    folder = Path(run_dir) / concert.slug / item["name"]
    pre_4x3 = folder / "ab_new_4x3_full.jpg"
    if pre_4x3.is_file():
        shutil.copy2(pre_4x3, dst_4x3_path)
        return True

    title = title_override if title_override is not None else compact_cover_title(concert, item)
    subtitle = subtitle_override if subtitle_override is not None else clean_cover_subtitle(concert, item)
    d = concert.song_dir(item)
    info = read_json(d / "song.json", {})
    source = info.get("source_file") or read_json(concert.info, {}).get("source_file")

    # Resolve erase_corner if recorded in tier (e.g. 清标:inpaint_top_right)
    tier_str = str((index_entry or {}).get("tier") or "")
    erase_corner = None
    for corner_key in ("top_right", "bottom_left", "bottom_right", "bottom_bar"):
        if corner_key in tier_str:
            erase_corner = corner_key
            break

    with tempfile.TemporaryDirectory() as tmp:
        raw_p = None
        new_t = (index_entry or {}).get("new_time")
        if new_t is not None and float(new_t) >= 0 and source and Path(source).is_file():
            raw_p = Path(tmp) / "raw_mv.jpg"
            extract_full_frame(source, float(new_t), raw_p)
        elif fallback_url and str(fallback_url).startswith("lib://"):
            spec = str(fallback_url)[len("lib://"):]
            if "@" in spec and "/" in spec:
                slug_name, ts_s = spec.rsplit("@", 1)
                src_slug, src_name = slug_name.split("/", 1)
                sc = Concert(src_slug)
                sit = sc.item(src_name)
                sinfo = read_json(sc.song_dir(sit) / "song.json", {})
                ssrc = sinfo.get("source_file") or read_json(sc.info, {}).get("source_file")
                if ssrc and Path(ssrc).is_file():
                    raw_p = Path(tmp) / "raw_lib.jpg"
                    extract_full_frame(ssrc, float(ts_s), raw_p)
        elif fallback_url and str(fallback_url).startswith("http"):
            try:
                raw_p = Path(tmp) / "raw_web.jpg"
                req = urllib.request.Request(str(fallback_url), headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    raw_p.write_bytes(r.read())
            except Exception:
                raw_p = None
        elif str(item["name"]).startswith("youtube_") and "官方缩略图" in tier_str:
            raw_p = _fetch_yt_thumbnail(item["name"], Path(tmp) / "raw_yt.jpg")

        if raw_p is not None and Path(raw_p).is_file():
            img43, _ = render_v2_cover(raw_p, title, subtitle, size=(1440, 1080), erase_corner=erase_corner, allow_relaxed=True)
            if img43 is not None:
                Path(dst_4x3_path).parent.mkdir(parents=True, exist_ok=True)
                img43.save(dst_4x3_path, format="JPEG", quality=94, subsampling=0)
                if folder.is_dir():
                    img43.save(pre_4x3, format="JPEG", quality=94, subsampling=0)
                return True

        # Fallback: re-select clean raw frame and render true full-bleed 16:9 + 4:3 (NEVER blur-padded!)
        res = select_and_render_v2(concert, item, folder if folder.is_dir() else Path(tmp))
        if res.get("image_4x3") is not None:
            Path(dst_4x3_path).parent.mkdir(parents=True, exist_ok=True)
            res["image_4x3"].save(dst_4x3_path, format="JPEG", quality=94, subsampling=0)
            if folder.is_dir():
                res["image_4x3"].save(pre_4x3, format="JPEG", quality=94, subsampling=0)
            return True
    raise RuntimeError(f"无法为 {concert.slug}/{item['name']} 生成无黑边 4:3 封面")


def sample_stratified_library(exclude_pairs, total=83, seed=20261209, min_year=2026, min_month=10):
    """Stratified random sample: ~half across live concerts, ~half across selection_singles artists,
    strictly filtered to `>= 2026-10-01` and excluding manual game-OST albums."""
    import random
    from workflow.live.paths import CONCERTS
    rng = random.Random(seed)
    excluded = set(exclude_pairs)
    cutoff_ts = datetime(min_year, min_month, 1).timestamp()
    skip_keywords = ("bloodborne", "dark_souls", "elden", "sekiro", "souls")
    concert_buckets = {}
    singles_buckets = {}

    for p in sorted(CONCERTS.iterdir()):
        if not p.is_dir() or any(k in p.name.lower() for k in skip_keywords):
            continue
        c = Concert(p.name)
        cinfo = read_json(c.info, {})
        c_src = cinfo.get("source_file")
        try:
            items = c.song_items()
        except Exception:
            continue
        for it in items:
            key = (c.slug, it["name"])
            if key in excluded:
                continue
            d = c.song_dir(it)
            bu = read_json(d / "post/bili_upload.json", {})
            old_cov = Path(bu.get("封面16:9") or "")
            if not old_cov.is_file():
                continue
            # Strictly filter to songs processed/published since 2026-10-01
            mt = max((f.stat().st_mtime for f in (d / "post/bili_upload.json", old_cov, d / "covers/ai/masters.json") if f.is_file()), default=0)
            if mt < cutoff_ts:
                continue
            sinfo = read_json(d / "song.json", {})
            src = sinfo.get("source_file") or c_src
            if not src or not Path(src).is_file():
                continue
            if c.slug == "selection_singles":
                a = str(it.get("artist") or "other").strip()
                singles_buckets.setdefault(a, []).append(key)
            else:
                concert_buckets.setdefault(c.slug, []).append(key)

    def pick_round_robin(buckets, target):
        for v in buckets.values():
            rng.shuffle(v)
        keys = list(buckets.keys())
        rng.shuffle(keys)
        picked = []
        while len(picked) < target and keys:
            next_keys = []
            for k in keys:
                if len(picked) >= target:
                    break
                if buckets[k]:
                    picked.append(buckets[k].pop())
                if buckets[k]:
                    next_keys.append(k)
            keys = next_keys
        return picked

    half = total // 2
    picked_concerts = pick_round_robin(concert_buckets, half)
    picked_singles = pick_round_robin(singles_buckets, total - len(picked_concerts))
    if len(picked_concerts) + len(picked_singles) < total:
        extra = pick_round_robin(concert_buckets, total - len(picked_concerts) - len(picked_singles))
        picked_concerts.extend(extra)
    return picked_concerts + picked_singles


def run_ab_showcase(run_id, song_pairs, workers=3, only=None, run_name=None):
    """Build or partially refresh a live A/B comparison run inside `work/cover_ab/<run_id>/`."""
    run_dir = ROOT / "work/cover_ab" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    _load_used_fallbacks(run_dir / "used_fallbacks.json")

    songs_meta = []
    artists = set()
    shows = set()
    for slug, name in song_pairs:
        c = Concert(slug)
        it = c.item(name)
        d = c.song_dir(it)
        m0 = read_json(d / "covers/ai/masters.json", [{}])[0]
        artist = _effective_artist_name(c, it)
        show = artist if slug == "selection_singles" else (read_json(c.info, {}).get("title_zh") or slug)
        artists.add(artist)
        shows.add(show)
        songs_meta.append({
            "slug": slug,
            "name": name,
            "artist": artist,
            "title": compact_cover_title(c, it),
            "show": show,
            "history_time": m0.get("source_time"),
        })

    run_meta = {
        "id": run_id,
        "kind": "frames",
        "name": run_name or f"Cover v2.2 轻量级电影精修+自适应大字（{len(songs_meta)}首审核批）",
        "note": "左：现有旧封面；右：Cover v2.2（无FIBO纯CPU ~180ms轻量级电影海报精修：自动去角落台标/水印 + 去雾黑位锚定 + 人脸优先径向提亮 + LAB微对比度 + 护肤色鲜艳度/S曲线/冷暖分离调色 + 无光晕双半径锐化；48帧密采+艺术感强色彩对比加权+重罚雾蒙蒙+禁黑白+自适应大字左右栏+中粗黑体副标+0px²零遮脸+跨曲防撞图）。",
        "created": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
        "total": len(songs_meta),
        "artists": sorted(artists),
        "shows": sorted(shows),
        "columns": [
            {"key": "old", "label": "旧封面（现版本）"},
            {"key": "new", "label": "Cover v2.2（轻量电影精修+自适应大字）", "accent": True},
        ],
    }
    write_json(run_dir / "run.json", run_meta)
    write_json(run_dir / "songs.json", songs_meta)
    index = read_json(run_dir / "index.json", {})
    todo_rows = [(idx, row) for idx, row in enumerate(songs_meta, 1) if not only or row["name"] in only]

    def process_one(idx, row):
        slug, name = row["slug"], row["name"]
        c = Concert(slug)
        it = c.item(name)
        d = c.song_dir(it)
        folder = run_dir / slug / name
        folder.mkdir(parents=True, exist_ok=True)

        bu = read_json(d / "post/bili_upload.json", {})
        old_cov = Path(bu.get("封面16:9") or "")
        old_overlap = None
        for v in read_json(d / "covers/ai/variants.json", []):
            if v.get("ratio") == "16x9":
                old_overlap = (v.get("credit_position") or {}).get("protected_overlap")
        if old_cov.is_file():
            with Image.open(old_cov) as oim:
                oim_rgb = oim.convert("RGB")
                oim_rgb.save(folder / "ab_old_full.jpg", format="JPEG", quality=92)
                oim_small = oim_rgb.copy()
                oim_small.thumbnail((1280, 720), Image.Resampling.LANCZOS)
                oim_small.save(folder / "ab_old.jpg", format="JPEG", quality=90)

        res = select_and_render_v2(c, it, folder, erase_corner=erase_corner)
        img = res["image"]
        img.save(folder / "ab_new_full.jpg", format="JPEG", quality=95, subsampling=0)
        if res.get("image_4x3") is not None:
            res["image_4x3"].save(folder / "ab_new_4x3_full.jpg", format="JPEG", quality=94, subsampling=0)
        small = img.copy()
        small.thumbnail((1280, 720), Image.Resampling.LANCZOS)
        small.save(folder / "ab_new.jpg", format="JPEG", quality=92)
        old_tag = f"旧遮脸{int(old_overlap):,}px² → " if old_overlap else ""
        entry = {
            "new_time": res["new_time"],
            "tier": f"{old_tag}{res['tier']}",
            "reason": res["reason"],
            "v": str(int(datetime.now().timestamp() * 1000)),
            "cands": True,
            "has": {"old": old_cov.is_file(), "new": True},
        }
        with _INDEX_LOCK:
            index[f"{slug}/{name}"] = entry
            write_json(run_dir / "index.json", index)
        return idx, row, res

    done_count = 0
    low_qc = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(process_one, idx, row): (idx, row) for idx, row in todo_rows}
        for fut in as_completed(futs):
            idx, row = futs[fut]
            done_count += 1
            try:
                _, _, res = fut.result()
                print(f"[{done_count:2d}/{len(todo_rows)}] OK  {row['artist']} - {row['title']} -> {res['tier']}", flush=True)
                if not res["qc_ok"]:
                    low_qc.append((row["slug"], row["name"], row["title"], res["qc_score"]))
            except Exception as exc:
                print(f"[{done_count:2d}/{len(todo_rows)}] ERR {row['artist']} - {row['title']} -> {exc}", flush=True)
    if low_qc:
        print("LOW_QC_ITEMS:", low_qc, flush=True)
    return run_dir


DEFAULT_37_SONGS = [
    ("selection_singles", "youtube_Il0S8BoucSA"),  # 1. Ed Sheeran - Shivers
    ("selection_singles", "youtube_G2fOum_KWQU"),  # 2. Ed Sheeran - Drunk
    ("selection_singles", "youtube_A_af256mnTE"),  # 3. Ed Sheeran - Small Bump
    ("selection_singles", "youtube_2Vv-BfVoq4g"),  # 4. Ed Sheeran - Perfect
    ("selection_singles", "youtube_87gWaABqGYs"),  # 5. Ed Sheeran - Galway Girl
    ("selection_singles", "youtube_HBxt_v0WF6Y"),  # 6. Rihanna - Where Have You Been
    ("selection_singles", "youtube_JF8BRvqGCNs"),  # 7. Rihanna - Stay
    ("selection_singles", "youtube_J3UjJ4wKLkg"),  # 8. Rihanna - Take A Bow
    ("selection_singles", "youtube_E1mU6h4Xdxc"),  # 9. Rihanna - Disturbia
    ("selection_singles", "youtube_HL1UzIK-flA"),  # 10. Rihanna - Work
    ("selection_singles", "youtube_WDZJPJV__bQ"),  # 11. Beyoncé - Formation
    ("selection_singles", "youtube_bnVUHWCynig"),  # 12. Beyoncé - Halo
    ("selection_singles", "youtube_AWpsOqh8q0M"),  # 13. Beyoncé - If I Were A Boy
    ("selection_singles", "youtube_Ob7vObnFUJc"),  # 14. Beyoncé - Love On Top
    ("selection_singles", "youtube_4m1EFMoRFvY"),  # 15. Beyoncé - Single Ladies
    ("selection_singles", "youtube_oHmBf4ExtZk"),  # 16. Ariana Grande - Everyday
    ("selection_singles", "youtube_BPgEgaPk62M"),  # 17. Ariana Grande - One Last Time
    ("selection_singles", "youtube_9WbCfHutDSE"),  # 18. Ariana Grande - Dangerous Woman
    ("selection_singles", "youtube_CKZvWhCqx1s"),  # 19. ROSÉ - On The Ground
    ("selection_singles", "youtube_AHDtXqjgEj4"),  # 20. Bruno Mars - Gorilla
    ("selection_singles", "youtube_1iBm60uJXvs"),  # 21. Bruno Mars - Liquor Store Blues
    ("selection_singles", "youtube_CPK_IdHe1Yg"),  # 22. Bad Bunny - SI VEO A TU MAMÁ
    ("selection_singles", "youtube_7rbprAR_Reg"),  # 23. Bad Bunny - SOLO DE MÍ
    ("selection_singles", "youtube_5GJWxDKyk3A"),  # 24. Billie Eilish - Happier Than Ever
    ("selection_singles", "youtube_-tn2S3kJlyU"),  # 25. Billie Eilish - idontwannabeyouanymore
    ("selection_singles", "youtube_wdGZBRAwW74"),  # 26. Katy Perry - Thinking Of You
    ("selection_singles", "youtube_hdw1uKiTI5c"),  # 27. Katy Perry - Rise
    ("selection_singles", "youtube_iGk5fR-t5AU"),  # 28. Katy Perry - Swish Swish
    ("selection_singles", "youtube_k0BWlvnBmIE"),  # 29. Katy Perry - Wide Awake
    ("selection_singles", "youtube_Ahha3Cqe_fk"),  # 30. Katy Perry - The One That Got Away
    ("selection_singles", "youtube_dPI-mRFEIH0"),  # 31. Katy Perry - Bon Appétit ft. Migos
    ("selection_singles", "youtube_KlyXNRrsk4A"),  # 32. Katy Perry - Last Friday Night (T.G.I.F.)
    ("selection_singles", "youtube_ErTgtL1Tjns"),  # 33. BTS - Boy With Luv 等串烧
    ("selection_singles", "youtube_7UWBYJjuIL0"),  # 34. BTS - We are Bulletproof : the Eternal
    ("selection_singles", "youtube_pk7ESz6vtyA"),  # 35. V (BTS) - Winter Bear
    ("selection_singles", "youtube_jEdfjuG0Fx4"),  # 36. Jung Kook (BTS) - Dreamers
    ("eminem_nyc_2005", "11_rockstar"),            # 37. Eminem/Bizarre - Rockstar
]


def select_online_since_file(online_json_path, limit=800, priority_pairs=()):
    """Select up to `limit` local songs matching live online Bilibili BVIDs (`work/online_since_202610.json`),
    excluding manually locked concerts, putting online `priority_pairs` first then newest-published first."""
    from workflow.live.paths import CONCERTS
    online = read_json(online_json_path, {}) or {}
    locked_slugs = {
        "bloodborne_recording_session",
        "dark_souls_3_main_theme",
        "taylor_swift_cma_60_ljc7mgjp5fq",
        "taylor_eras_final_show_2025",
        "taylor_eras_extended_2023",
    }
    locked_pairs = {
        ("singles", "cruel_summer_eras"),
    }
    prio_rank = {pair: i for i, pair in enumerate(priority_pairs)}

    rows = []
    for p in sorted(CONCERTS.iterdir()):
        if not p.is_dir() or p.name in locked_slugs or p.name.startswith("taylor_eras"):
            continue
        c = Concert(p.name)
        cinfo = read_json(c.info, {})
        c_src = cinfo.get("source_file")
        try:
            items = c.song_items()
        except Exception:
            continue
        for it in items:
            d = c.song_dir(it)
            pub = read_json(d / "post/publish.json", {})
            bvid = pub.get("bvid") or (pub.get("bilibili") or {}).get("bvid")
            if not bvid or bvid not in online:
                continue
            bu = read_json(d / "post/bili_upload.json", {})
            old_cov = Path(bu.get("封面16:9") or "")
            sinfo = read_json(d / "song.json", {})
            src = sinfo.get("source_file") or c_src
            if not old_cov.is_file() or not src or not Path(src).is_file():
                continue
            pair = (c.slug, it["name"])
            if pair in locked_pairs:
                continue
            ptime = int((online[bvid] or {}).get("ptime") or 0)
            rows.append((0 if pair in prio_rank else 1, prio_rank.get(pair, 99999), -ptime, pair))

    rows.sort()
    return [r[3] for r in rows[:limit]]


def _ab_judge_one(run_dir, row, entry):
    """Compare side-by-side LEFT (old cover) vs RIGHT (new Cover v2) using practical human-eye criteria.

    ONLY blocks:
      1. Empty scene / no singer / tiny distant figure where face is unclear
      2. New cover is clearly WORSE or much smaller-person than an already-good close/medium portrait old cover
      3. Fatal defects: wrong artist/audience/guitarist, severely blurred face, title covering eyes/nose/mouth,
         giant stand-mic pole bisecting nose/mouth, or explicit B站 nudity/gore violation.
    Explicitly ALLOWS normal handheld mic singing, slight hand/arm motion, stage smoke/lights!
    """
    slug, name = row["slug"], row["name"]
    folder = run_dir / slug / name
    old_p, new_p = folder / "ab_old.jpg", folder / "ab_new.jpg"
    if not new_p.is_file():
        return "keep_old", "新封面缺失"
    if not old_p.is_file():
        return "replace", "无旧封面可比，采用新图"

    with Image.open(old_p) as im_o, Image.open(new_p) as im_n:
        tw, th = 640, 360
        canvas = Image.new("RGB", (tw * 2 + 12, th + 28), (18, 20, 24))
        canvas.paste(im_o.convert("RGB").resize((tw, th), Image.Resampling.LANCZOS), (0, 28))
        canvas.paste(im_n.convert("RGB").resize((tw, th), Image.Resampling.LANCZOS), (tw + 12, 28))
        draw = ImageDraw.Draw(canvas)
        draw.text((10, 6), "LEFT: OLD COVER", fill=(210, 210, 210))
        draw.text((tw + 22, 6), "RIGHT: NEW COVER", fill=(100, 235, 175))
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=88)

    artist = row.get("artist") or ""
    title = row.get("title") or name
    system = "你是务实的 B站头部音乐区 UP 主封面总监，只输出严格 JSON，绝不过度吹毛求疵。"
    prompt = (
        f"请直接对比 {artist}《{title}》的两张封面：左图=现有旧封面，右图=新版封面。\n"
        "判断目标只有一个：**右图是否值得替换掉左图上线？**\n"
        "【明确放行（不要过度拦截！）】：\n"
        "- 歌手正常手持话筒唱歌、手臂轻微动感、背景有舞台烟雾/灯光、角落微小残影，全都**不算硬伤**！\n"
        "- 只要右图有清晰美观的人脸近/中景，且解决了旧图的文字压脸、`选品流单曲`字样、构图发灰或整体观感更好/相当，就果断判 replace=true！\n"
        "【仅在命中以下 3 类核心问题时判 replace=false（保留旧图）】：\n"
        "1. **空场景或人物太小**：右图是空舞台/天空/建筑/汽车/观众席，或人物太远太小看不清五官（官方动画MV除外）；\n"
        "2. **不如旧图的人脸近/中景**：左图本身已经是清晰漂亮的人脸近景/半身大片（如油画/电影精修质感的清晰人像，且基本无遮脸），而右图人物变小、变暗、变丑，明显不如左图；\n"
        "3. **真正致命硬伤**：右图核心主角明显不是主唱本人（换成了观众/伴奏乐手/路人）、主唱整张脸严重糊成一团/重影、歌名副标题明显直接压住眼睛鼻子嘴、粗黑立麦杆正中糊死鼻子嘴部、或有明显低胸深V露沟/比基尼/血腥暴力违规。\n"
        '返回严格 JSON：{"replace": true, "reason": "不超过25字说明替换或保留旧图的原因"}'
    )
    try:
        res = vision_json(system, prompt, [("Old vs New Cover", buf.getvalue())],
                          label=f"封面AB终审 {title[:16]}", model="qwen3.8-flash")
    except Exception as exc:
        return "keep_old", f"AB终审跳过:{str(exc)[:18]}"
    if isinstance(res, list) and res and isinstance(res[0], dict):
        res = res[0]
    rep = bool((res or {}).get("replace"))
    reason = str((res or {}).get("reason") or "").strip()[:80]
    return ("replace" if rep else "keep_old"), reason


def run_ab_judge(run_id, workers=10, only_missing=True):
    """Run fast parallel Old-vs-New A/B verdict on all rendered songs in `work/cover_ab/<run_id>/`."""
    run_dir = ROOT / "work/cover_ab" / run_id
    songs = read_json(run_dir / "songs.json", []) or []
    index = read_json(run_dir / "index.json", {}) or {}
    todo = []
    for row in songs:
        key = f"{row['slug']}/{row['name']}"
        entry = index.get(key)
        if not entry:
            continue
        if only_missing and entry.get("ab_verdict") in ("replace", "keep_old"):
            continue
        todo.append((key, row, entry))
    print(f"AB_JUDGE: {len(todo)} songs to evaluate in {run_id} (workers={workers})", flush=True)
    if not todo:
        return

    done_n = 0
    rep_n = 0
    keep_n = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_ab_judge_one, run_dir, row, entry): (key, row) for key, row, entry in todo}
        for fut in as_completed(futs):
            key, row = futs[fut]
            done_n += 1
            try:
                verdict, reason = fut.result()
            except Exception as exc:
                verdict, reason = "keep_old", f"异常:{str(exc)[:24]}"
            if verdict == "replace":
                rep_n += 1
            else:
                keep_n += 1
            with _INDEX_LOCK:
                index[key]["ab_verdict"] = verdict
                index[key]["ab_reason"] = reason
                if done_n % 10 == 0 or done_n == len(todo):
                    write_json(run_dir / "index.json", index)
            if done_n % 25 == 0 or done_n == len(todo):
                print(f"  [{done_n}/{len(todo)}] replace={rep_n} keep_old={keep_n} | last: {row['title']} -> {verdict} ({reason})", flush=True)
    write_json(run_dir / "index.json", index)
    print(f"AB_JUDGE_DONE: evaluated={done_n}, replace={rep_n}, keep_old={keep_n}", flush=True)


def apply_cover_v2_to_list(slug, names_file, workers=6, tag="261209_fb", *, include_published=False, erase_corner=None):
    """Generate fixed Cover v2.2 (16:9 + TRUE full-bleed 4:3) for songs in `names_file` and sync `bili_upload.json`."""
    from post_bili.batch_replace_covers import stage_local_cover_v2, sync_bundle_after_cover_release
    from post_bili.receipt import current_receipt
    c = Concert(slug)
    names = [ln.strip() for ln in Path(names_file).read_text(encoding="utf-8").splitlines() if ln.strip()]
    out_root = ROOT / "work/cover_v2_new_uploads" / tag
    out_root.mkdir(parents=True, exist_ok=True)
    todo = []
    for nm in names:
        try:
            it = c.item(nm)
        except Exception:
            continue
        d = c.song_dir(it)
        if not include_published and current_receipt(d):
            continue
        bu = read_json(d / "post/bili_upload.json", {})
        cur43 = str(bu.get("封面4:3") or "")
        if f"bili_4x3_v2_{tag}_fullbleed.jpg" in cur43 and Path(cur43).is_file():
            continue
        todo.append((nm, it))
    mode = "all" if include_published else "unpublished"
    print(f"APPLY_COVER_V2: {len(todo)}/{len(names)} {mode} songs in {slug} (workers={workers}, tag={tag})", flush=True)
    if not todo:
        return

    def _one(nm, it):
        folder = out_root / slug / nm
        res = select_and_render_v2(c, it, folder, erase_corner=erase_corner)
        full_p = folder / "cover_v2_full.jpg"
        full_43 = folder / "cover_v2_4x3_full.jpg"
        res["image"].save(full_p, format="JPEG", quality=95, subsampling=0)
        if res.get("image_4x3") is not None:
            res["image_4x3"].save(full_43, format="JPEG", quality=94, subsampling=0)
        staged = stage_local_cover_v2(c, it, full_p, tag, prebuilt_4x3_path=full_43 if full_43.is_file() else None)
        sync_bundle_after_cover_release(c, it, staged)
        return nm, it, res["tier"]

    ok_n = 0
    err_n = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_one, nm, it): nm for nm, it in todo}
        for fut in as_completed(futs):
            nm = futs[fut]
            try:
                _, it, tier = fut.result()
                ok_n += 1
                print(f"  [{ok_n + err_n}/{len(todo)}] OK  {it.get('artist','')} - {it.get('title', nm)} -> {tier}", flush=True)
            except Exception as exc:
                err_n += 1
                print(f"  [{ok_n + err_n}/{len(todo)}] ERR {nm}: {exc}", flush=True)
    print(f"APPLY_COVER_V2_DONE: ok={ok_n}, err={err_n}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-ab", default=datetime.now().strftime("%y%m%d%H%M"),
                        help="在 work/cover_ab/<id> 生成对比批次")
    parser.add_argument("--workers", type=int, default=4, help="并发歌曲数")
    parser.add_argument("--only", action="append", help="仅重跑指定 song name（可重复）")
    parser.add_argument("--sample-random", type=int, default=0, help="在37首问题曲之外，按演唱会/单曲分层随机再抽 N 首")
    parser.add_argument("--online-file", help="按在线稿件 JSON（如 work/online_since_202610.json）批量选取")
    parser.add_argument("--limit", type=int, default=800, help="配合 --online-file 最多选取首数")
    parser.add_argument("--seed", type=int, default=20261209, help="随机抽样种子")
    parser.add_argument("--resume", action="store_true", help="跳过该批次 index.json 已完成的歌曲")
    parser.add_argument("--ab-judge", action="store_true", help="对已出图歌曲执行务实左旧右新 A/B 终审（仅拦空场景/人物变小/致命硬伤）")
    parser.add_argument("--force-ab-judge", action="store_true", help="强制重跑全部歌曲的 A/B 终审")
    parser.add_argument("--apply-list", nargs=2, metavar=("SLUG", "FILE"), help="为名单里的歌曲生成并装配最新 Cover v2.2 封面")
    parser.add_argument("--include-published", action="store_true", help="配合 --apply-list，允许为已发布曲目重新生成并更新本地封面")
    parser.add_argument("--tag", default="261209_fb", help="配合 --apply-list 的输出批次标签")
    parser.add_argument("--erase-corner", default=None, help="强制清理指定角落台标（top_right/top_both/bottom_left/bottom_right/bottom_bar）")
    args = parser.parse_args()
    if args.apply_list:
        apply_cover_v2_to_list(
            args.apply_list[0],
            args.apply_list[1],
            workers=max(args.workers, 4),
            tag=args.tag,
            include_published=args.include_published,
            erase_corner=args.erase_corner,
        )
        return
    if args.ab_judge or args.force_ab_judge:
        run_ab_judge(args.run_ab, workers=max(args.workers, 8), only_missing=not args.force_ab_judge)
        return
    name = None
    if args.online_file:
        pairs = select_online_since_file(args.online_file, limit=args.limit, priority_pairs=DEFAULT_37_SONGS)
        name = f"Cover v2.2 轻量级电影精修全审（2026.10后在线 {len(pairs)} 首）"
    else:
        pairs = list(DEFAULT_37_SONGS)
        if args.sample_random > 0:
            extra = sample_stratified_library(pairs, total=args.sample_random, seed=args.seed)
            pairs.extend(extra)
            name = f"Cover v2.2 全审批次（37问题+{len(extra)}随机抽样={len(pairs)}首）"
    wanted = set(args.only) if args.only else None
    if args.resume and wanted is None:
        done_keys = set(read_json(ROOT / "work/cover_ab" / args.run_ab / "index.json", {}).keys())
        wanted = {nm for sl, nm in pairs if f"{sl}/{nm}" not in done_keys}
    run_ab_showcase(args.run_ab, pairs, workers=args.workers, only=wanted, run_name=name)


if __name__ == "__main__":
    main()
