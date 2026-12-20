"""Lightweight, non-AI cinema poster image enhancement & automatic corner logo/watermark cleaner.

Designed to replace slow GPU/FIBO diffusion runs with a deterministic ~180ms CPU pipeline:
1. Broadcast/corner watermark & logo removal:
   - Exact template match for known broadcast bugs (`LIVE 7 HD` via `fibo_cover.locate_logo`) + Telea inpainting.
   - Heuristic corner graphic detector in top-right / bottom-left / bottom-right (catches `VEVO`, `Warner W`,
     `YouTube Originals`, `RIMAS`, `MTV`, `CBS`, `BBC`, etc. without touching faces): removes via safe minimal
     edge-zoom crop (<= 7.5%) when logo sits near margin, or smooth feathered Telea inpainting otherwise.
2. True-black anchoring & mild dehaze (eliminates milky/smoky concert fog without crushing shadows).
3. Face-priority radial key-light lift (subtle Hollywood poster dodge-and-burn spotlight on the performer's face/upper torso).
4. LAB-space luminance CLAHE micro-contrast (blended at natural 35-42% strength for crisp 3D depth without crunchy skin).
5. Skin-safe cinema vibrance + filmic S-curve + subtle shadow/highlight split-tone for rich poster color contrast.
6. Halo-free dual-radius unsharp mask masked away from flat dark shadows (razor-sharp eyes & hair, velvety skies).
"""
from pathlib import Path
import cv2
import numpy as np
from PIL import Image


def _remove_known_broadcast_logo(bgr):
    """Run existing `fibo_cover.locate_logo` template matcher (e.g. LIVE 7 HD) and cleanly inpaint if matched."""
    try:
        from workflow.fibo_cover import locate_logo
        mask, info = locate_logo(bgr)
        if mask is not None and info.get("matched"):
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
            dilated = cv2.dilate(mask, kernel, iterations=1)
            bgr = cv2.inpaint(bgr, dilated, 7, cv2.INPAINT_TELEA)
            return bgr, "live7_inpaint"
    except Exception:
        pass
    return bgr, None


def _corner_has_logo(bgr, corner_name, face_boxes=()):
    """Detect crisp graphic/text overlays isolated inside an outer corner (top_right, bottom_left, bottom_right).

    Returns `(detected: bool, mask_roi_bbox: (x1, y1, x2, y2) | None, near_edge: bool)`.
    Never flags a region that intersects any detected human face!
    """
    h, w = bgr.shape[:2]
    # Outer corner scan window: 18% wide x 13% tall
    cw, ch = int(w * 0.18), int(h * 0.13)
    if corner_name == "top_right":
        x1, y1, x2, y2 = w - cw, 0, w, ch
    elif corner_name == "bottom_left":
        x1, y1, x2, y2 = 0, h - ch, cw, h
    elif corner_name == "bottom_right":
        x1, y1, x2, y2 = w - cw, h - ch, w, h
    else:
        return False, None, False

    # Safety: never touch a corner overlapping a detected face
    for fx, fy, fw, fh in face_boxes:
        rx1, ry1, rx2, ry2 = fx * w, fy * h, (fx + fw) * w, (fy + fh) * h
        if max(x1, rx1) < min(x2, rx2) and max(y1, ry1) < min(y2, ry2):
            return False, None, False

    roi = bgr[y1:y2, x1:x2]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    # High-contrast crisp edges typical of vector logos/text (`YouTube Originals`, `VEVO`, `Warner W`, `MTV`)
    edges = cv2.Canny(gray, 90, 210)
    # Compare inner ring just outside this corner to avoid false positives on busy backgrounds (crowds/leaves/brick)
    pad_w, pad_h = int(w * 0.08), int(h * 0.06)
    if corner_name == "top_right":
        neighbor = bgr[0:ch, max(0, x1 - pad_w):x1]
    elif corner_name == "bottom_left":
        neighbor = bgr[y1:h, x2:min(w, x2 + pad_w)]
    else:
        neighbor = bgr[y1:h, max(0, x1 - pad_w):x1]
    n_edges = cv2.Canny(cv2.cvtColor(neighbor, cv2.COLOR_BGR2GRAY), 90, 210) if neighbor.size else edges

    # Connected crisp strokes inside the corner
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 5))
    closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel)
    num, labels, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)

    corner_edge_ratio = float((edges > 0).mean())
    neigh_edge_ratio = float((n_edges > 0).mean()) if n_edges.size else 0.0

    # A true isolated corner watermark has concentrated crisp graphic strokes while adjacent margin is cleaner
    if corner_edge_ratio < 0.012 or corner_edge_ratio > 0.28:
        return False, None, False
    if neigh_edge_ratio > corner_edge_ratio * 0.85 and neigh_edge_ratio > 0.035:
        return False, None, False

    # Find tight bounding box of the graphic cluster closest to the corner
    best_box = None
    best_area = 0
    for cid in range(1, num):
        bx, by, bw, bh, area = [int(v) for v in stats[cid]]
        if area < 120 or bw > cw * 0.92 or bh > ch * 0.85:
            continue
        # Must sit near the outer edge (not drifting into center scene)
        if corner_name == "bottom_right" and (bx + bw) < cw * 0.55:
            continue
        if corner_name == "bottom_left" and bx > cw * 0.45:
            continue
        if corner_name == "top_right" and (bx + bw) < cw * 0.55:
            continue
        if area > best_area:
            best_area = area
            best_box = (x1 + bx, y1 + by, x1 + bx + bw, y1 + by + bh)

    if best_box is None:
        return False, None, False

    # Check if the logo sits within the outer 8% edge (can be cleanly cropped away with 1.09x zoom!)
    bx1, by1, bx2, by2 = best_box
    near_edge = False
    if corner_name == "bottom_right" and by1 >= h * 0.89:
        near_edge = True
    elif corner_name == "bottom_left" and by1 >= h * 0.89:
        near_edge = True
    elif corner_name == "top_right" and by2 <= h * 0.11:
        near_edge = True
    return True, best_box, near_edge


def clean_watermarks_and_logos(bgr, face_boxes=()):
    """Automatically clean known broadcast bugs and isolated corner logos/watermarks.

    Note: Top-left corner is intentionally left alone because our official `朝阳Adele 4K 60 FPS`
    channel badge covers top-left cleanly.
    Returns `(cleaned_bgr, actions_list)`.
    """
    actions = []
    bgr, act = _remove_known_broadcast_logo(bgr)
    if act:
        actions.append(act)

    h, w = bgr.shape[:2]
    # Explicit signature detector: YouTube Music / YouTube Originals red play button in bottom-right corner
    br_y1, br_x1 = int(h * 0.80), int(w * 0.62)
    br_roi = bgr[br_y1:h, br_x1:w]
    if br_roi.size:
        b_c, g_c, r_c = br_roi[:, :, 0].astype(np.int16), br_roi[:, :, 1].astype(np.int16), br_roi[:, :, 2].astype(np.int16)
        red_mask = ((r_c > 145) & ((r_c - g_c) > 75) & ((r_c - b_c) > 75)).astype(np.uint8) * 255
        if int((red_mask > 0).sum()) >= 140:
            # Verify compact red play-button badge (not a big red dress/background)
            num_r, _, stats_r, _ = cv2.connectedComponentsWithStats(red_mask, connectivity=8)
            for cid in range(1, num_r):
                rx, ry, rw, rh, rarea = [int(v) for v in stats_r[cid]]
                if 140 <= rarea <= 6500 and 1.0 <= (rw / max(rh, 1)) <= 2.2:
                    min_face_y = min((f[1] for f in face_boxes), default=0.25)
                    if min_face_y >= 0.06:
                        zoom = 1.14
                        nh, nw = int(h / zoom), int(w / zoom)
                        y0 = max(0, int((h - nh) * 0.10))
                        x0 = 0
                        bgr = cv2.resize(bgr[y0:y0 + nh, x0:x0 + nw], (w, h), interpolation=cv2.INTER_LANCZOS4)
                        actions.append("crop_yt_red_badge")
                    else:
                        ymask = np.zeros((h, w), dtype=np.uint8)
                        cv2.rectangle(ymask, (br_x1 + max(0, rx - 8), br_y1 + max(0, ry - 8)),
                                      (w - 1, min(h - 1, br_y1 + ry + rh + 12)), 255, -1)
                        bgr = cv2.inpaint(bgr, ymask, 9, cv2.INPAINT_TELEA)
                        actions.append("inpaint_yt_red_badge")
                    break

    # Check bottom_left, bottom_right, top_right
    need_edge_crop = False
    inpaint_boxes = []
    for cname in ("bottom_left", "bottom_right", "top_right"):
        found, box, near_edge = _corner_has_logo(bgr, cname, face_boxes=face_boxes)
        if not found or box is None:
            continue
        # Verify safe headroom before choosing edge zoom crop
        min_face_y = min((f[1] for f in face_boxes), default=0.25)
        if near_edge and min_face_y >= 0.08:
            need_edge_crop = True
            actions.append(f"crop_{cname}")
        else:
            inpaint_boxes.append((cname, box))

    if need_edge_crop:
        # Gentle 1.09x crop anchored slightly high to preserve headroom while cleanly slicing outer 8.5% watermark edge
        nh, nw = int(h / 1.09), int(w / 1.09)
        x0 = (w - nw) // 2
        y0 = int((h - nh) * 0.30)
        bgr = cv2.resize(bgr[y0:y0 + nh, x0:x0 + nw], (w, h), interpolation=cv2.INTER_LANCZOS4)
    elif inpaint_boxes:
        mask = np.zeros((h, w), dtype=np.uint8)
        for cname, (bx1, by1, bx2, by2) in inpaint_boxes:
            pad = 10
            cv2.rectangle(mask, (max(0, bx1 - pad), max(0, by1 - pad)),
                          (min(w - 1, bx2 + pad), min(h - 1, by2 + pad)), 255, -1)
            actions.append(f"inpaint_{cname}")
        bgr = cv2.inpaint(bgr, mask, 7, cv2.INPAINT_TELEA)

    return bgr, actions


def _dehaze_and_black_anchor(bgr):
    """Eliminate milky grey shadow floor (`雾蒙蒙`) and expand tonal dynamic range cleanly."""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    L = lab[:, :, 0].astype(np.float32)
    p02, p98 = [float(v) for v in np.percentile(L, [2, 98])]
    # Only stretch when shadow floor is visibly lifted (foggy/milky) or range is compressed
    target_lo = min(p02, max(4.0, p02 * 0.35)) if p02 > 14.0 else p02
    target_hi = max(p98, min(246.0, p98 + (246.0 - p98) * 0.45)) if p98 < 228.0 else p98
    if (p98 - p02) > 25.0 and (target_lo < p02 - 1.5 or target_hi > p98 + 2.0):
        L_stretched = (L - p02) / (p98 - p02) * (target_hi - target_lo) + target_lo
        # Blend 70% stretched + 30% original to preserve natural mood without over-crushing
        L = np.clip(L * 0.30 + L_stretched * 0.70, 0, 255)
        lab[:, :, 0] = L.astype(np.uint8)
        return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
    return bgr


def _face_priority_relight(bgr, face_boxes=()):
    """Subtle Hollywood-poster radial key-light dodge on the performer's face/upper torso when underexposed."""
    if not face_boxes:
        return bgr
    h, w = bgr.shape[:2]
    fx, fy, fw, fh = face_boxes[0]
    x1, y1 = max(0, int(fx * w)), max(0, int(fy * h))
    x2, y2 = min(w, int((fx + fw) * w)), min(h, int((fy + fh) * h))
    if (x2 - x1) < 20 or (y2 - y1) < 20:
        return bgr

    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    L = lab[:, :, 0].astype(np.float32)
    face_luma = float(L[y1:y2, x1:x2].mean())
    if face_luma >= 132.0:
        return bgr

    # Smooth elliptical spotlight centered slightly below face center (face + upper shoulders)
    cx = (fx + fw * 0.5) * w
    cy = (fy + fh * 0.65) * h
    rx = max(w * 0.22, fw * w * 2.2)
    ry = max(h * 0.28, fh * h * 2.2)
    yy, xx = np.ogrid[:h, :w]
    dist2 = ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2
    mask = np.exp(-0.5 * dist2).astype(np.float32)

    # Adaptive lift strength: darker face gets up to +24% smooth lift, well-lit face gets ~+6%
    strength = float(np.clip((132.0 - face_luma) / 110.0, 0.08, 0.32))
    # Gamma lift weighted by radial mask (protects bright highlights from clipping!)
    norm_L = np.clip(L / 255.0, 1e-4, 1.0)
    lifted = np.power(norm_L, 1.0 - strength * 0.55) * 255.0
    L_out = np.clip(L * (1.0 - mask) + lifted * mask, 0, 255)
    lab[:, :, 0] = L_out.astype(np.uint8)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def _lab_micro_contrast(bgr, strength=0.38):
    """Apply gentle LAB-space CLAHE micro-contrast for crisp 3D poster pop while keeping skin smooth."""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    L = lab[:, :, 0]
    clahe = cv2.createCLAHE(clipLimit=1.9, tileGridSize=(8, 8))
    L_clahe = clahe.apply(L)
    lab[:, :, 0] = cv2.addWeighted(L, 1.0 - strength, L_clahe, strength, 0)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def _cinema_color_grade(bgr):
    """Filmic S-curve + skin-safe vibrance + subtle cool-shadow / warm-highlight split-toning."""
    # 1. Gentle S-curve LUT for crisp cinema punch
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    # Soft S-curve around midpoint 0.5 (amplitude 0.045: rich shadows, bright highlights, natural mids)
    s_curve = np.clip(x - 0.042 * np.sin(2.0 * np.pi * x), 0.0, 1.0)
    lut = (s_curve * 255.0).astype(np.uint8)
    bgr = cv2.LUT(bgr, lut)

    # 2. Skin-safe vibrance (boosts muted colors strongly, protects skin tones hue 5..24 & high-sat regions)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV).astype(np.float32)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    skin_guard = np.where((H >= 4) & (H <= 24), 0.45, 1.0)
    sat_room = np.clip(1.0 - S / 245.0, 0.0, 1.0)
    S_boost = S * (1.0 + 0.28 * sat_room * skin_guard)
    hsv[:, :, 1] = np.clip(S_boost, 0, 255)
    bgr = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    # 3. Subtle cinematic split-tone (whisper of cool deep teal in shadows, warm ivory highlights)
    f = bgr.astype(np.float32)
    luma = (0.114 * f[:, :, 0] + 0.587 * f[:, :, 1] + 0.299 * f[:, :, 2]) / 255.0
    shadow_w = np.clip((0.35 - luma) / 0.35, 0.0, 1.0)
    hi_w = np.clip((luma - 0.65) / 0.35, 0.0, 1.0)
    f[:, :, 0] = np.clip(f[:, :, 0] + shadow_w * 4.5 - hi_w * 2.0, 0, 255)  # Blue
    f[:, :, 1] = np.clip(f[:, :, 1] + shadow_w * 1.0 + hi_w * 1.5, 0, 255)  # Green
    f[:, :, 2] = np.clip(f[:, :, 2] - shadow_w * 2.5 + hi_w * 3.5, 0, 255)  # Red
    return f.astype(np.uint8)


def _selective_poster_sharpen(bgr):
    """Dual-radius halo-free unsharp mask on Luminance, masked away from dark noisy shadows."""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    L = lab[:, :, 0].astype(np.float32)
    blur_fine = cv2.GaussianBlur(L, (0, 0), 1.2)
    blur_mid = cv2.GaussianBlur(L, (0, 0), 2.8)
    detail_fine = L - blur_fine
    detail_mid = L - blur_mid
    # Suppress sharpening in very dark shadow noise (L < 22)
    noise_mask = np.clip((L - 18.0) / 30.0, 0.0, 1.0)
    L_sharp = np.clip(L + noise_mask * (detail_fine * 0.72 + detail_mid * 0.22), 0, 255)
    lab[:, :, 0] = L_sharp.astype(np.uint8)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def erase_corner_watermark(pil_img, corner, face_boxes=()):
    """Surgically remove a VLM-confirmed corner watermark (`top_right`, `bottom_left`, `bottom_right`, `bottom_bar`).

    Prefers lossless edge-zoom crop (1.11x) when headroom permits; falls back to feathered Telea inpainting.
    """
    if not corner or corner == "none":
        return pil_img, None
    bgr = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2BGR)
    h, w = bgr.shape[:2]
    min_face_y = min((f[1] for f in face_boxes), default=0.25)

    # Strategy A: Clean edge-safe zoom crop (0 inpainting blur, 100% real pixels!)
    if corner in ("bottom_left", "bottom_right", "bottom_bar") and min_face_y >= 0.06:
        zoom = 1.12
        nh, nw = int(h / zoom), int(w / zoom)
        y0 = max(0, int((h - nh) * 0.12))  # keep top headroom, slice bottom ~10.5% cleanly!
        x0 = (w - nw) // 2 if corner == "bottom_bar" else (w - nw if corner == "bottom_left" else 0)
        cropped = cv2.resize(bgr[y0:y0 + nh, x0:x0 + nw], (w, h), interpolation=cv2.INTER_LANCZOS4)
        return Image.fromarray(cv2.cvtColor(cropped, cv2.COLOR_BGR2RGB), mode="RGB"), f"crop_{corner}"
    if corner == "top_right" and min_face_y >= 0.12:
        zoom = 1.11
        nh, nw = int(h / zoom), int(w / zoom)
        y0 = h - nh  # slice top 10%
        x0 = 0       # slice right 10%
        cropped = cv2.resize(bgr[y0:y0 + nh, x0:x0 + nw], (w, h), interpolation=cv2.INTER_LANCZOS4)
        return Image.fromarray(cv2.cvtColor(cropped, cv2.COLOR_BGR2RGB), mode="RGB"), f"crop_{corner}"

    # Strategy B: Targeted Telea inpainting inside the corner box (when face is near edge)
    mask = np.zeros((h, w), dtype=np.uint8)
    if corner == "bottom_right":
        cv2.rectangle(mask, (int(w * 0.72), int(h * 0.86)), (w - 1, h - 1), 255, -1)
    elif corner == "bottom_left":
        cv2.rectangle(mask, (0, int(h * 0.85)), (int(w * 0.24), h - 1), 255, -1)
    elif corner == "top_right":
        cv2.rectangle(mask, (int(w * 0.66), 0), (w - 1, int(h * 0.15)), 255, -1)
    elif corner == "top_both":
        cv2.rectangle(mask, (0, 0), (int(w * 0.22), int(h * 0.15)), 255, -1)
        cv2.rectangle(mask, (int(w * 0.66), 0), (w - 1, int(h * 0.15)), 255, -1)
    elif corner == "bottom_bar":
        cv2.rectangle(mask, (int(w * 0.15), int(h * 0.88)), (int(w * 0.85), h - 1), 255, -1)
    # Protect any face region inside mask
    for fx, fy, fw, fh in face_boxes:
        cv2.rectangle(mask, (max(0, int(fx * w) - 10), max(0, int(fy * h) - 10)),
                      (min(w - 1, int((fx + fw) * w) + 10), min(h - 1, int((fy + fh) * h) + 10)), 0, -1)
    cleaned = cv2.inpaint(bgr, mask, 9, cv2.INPAINT_TELEA)
    return Image.fromarray(cv2.cvtColor(cleaned, cv2.COLOR_BGR2RGB), mode="RGB"), f"inpaint_{corner}"


def polish_poster_image(pil_img, face_boxes=(), clean_logos=True):
    """Full 6-stage lightweight non-AI poster polish pipeline (~180ms at 1920x1080).

    Returns `(polished_PIL_RGB, meta_dict)`.
    """
    bgr = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2BGR)
    logo_actions = []
    if clean_logos:
        bgr, logo_actions = clean_watermarks_and_logos(bgr, face_boxes=face_boxes)
    bgr = _dehaze_and_black_anchor(bgr)
    bgr = _face_priority_relight(bgr, face_boxes=face_boxes)
    bgr = _lab_micro_contrast(bgr, strength=0.38)
    bgr = _cinema_color_grade(bgr)
    bgr = _selective_poster_sharpen(bgr)
    out_pil = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), mode="RGB")
    return out_pil, {"logo_actions": logo_actions}
