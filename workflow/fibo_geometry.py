"""Bound FIBO memory while preserving the reference's camera composition."""
import math


def output_size(aspect, *, max_width=1024, max_pixels=1024 * 576):
    if not math.isfinite(aspect) or aspect <= 0:
        raise ValueError('Invalid FIBO reference aspect ratio')
    for x, y in [(16, 9), (4, 3), (1, 1), (9, 16), (3, 4)]:
        if abs(aspect - x / y) < .002:
            w, h = x * 16, y * 16
            scale = min(max_width // w, int(math.sqrt(max_pixels / (w * h))))
            if scale >= 1:
                return w * scale, h * scale
    width = max(16, int(min(max_width, math.sqrt(max_pixels * aspect))) // 16 * 16)
    height = max(16, round(width / aspect / 16) * 16)
    while width * height > max_pixels:
        if width <= 16:
            raise ValueError('Reference aspect ratio exceeds the FIBO pixel budget')
        width -= 16
        height = max(16, round(width / aspect / 16) * 16)
    return width, height
