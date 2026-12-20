# -*- coding: utf-8 -*-
"""文本归一化：比较歌词文字和识别结果时，统一转成平假名读音（汉字/假名写法不同也能对上）。"""

import re
import unicodedata

import pykakasi

_kks = pykakasi.kakasi()
_HANGUL_SPLIT = re.compile(r"([가-힣]+)")


def norm_char(c):
    c = unicodedata.normalize("NFKC", c).lower()
    if "ァ" <= c <= "ヶ":  # 片假名 -> 平假名
        c = chr(ord(c) - 0x60)
    return c if (c.isalnum() or "぀" <= c <= "ヿ") else ""


def reading(text):
    """文本 -> 归一化的平假名读音串（英文保留小写字母和数字，韩文原样保留不经 pykakasi）。"""
    parts = []
    for seg in _HANGUL_SPLIT.split(text):
        if not seg:
            continue
        if "가" <= seg[0] <= "힣":
            parts.append(seg)
        else:
            parts.append("".join(item["hira"] or item["orig"] for item in _kks.convert(seg)))
    return "".join(norm_char(c) for c in "".join(parts))
