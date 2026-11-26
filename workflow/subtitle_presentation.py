"""Display-only rules shared by subtitle exports, review and final rendering."""

import re
import unicodedata

from workflow.live.paths import read_json


def trim_caption_punctuation(directory):
    return bool(read_json(directory.parent.parent / "concert.json", {}).get("subtitle_trim_trailing_punctuation"))


def strip_caption_end(text):
    end = len(text)
    while end and (text[end - 1].isspace() or unicodedata.category(text[end - 1]).startswith("P")):
        end -= 1
    return text[:end]


_SEPARATORS = r"[,，、。.!！?？…:：;；—]"
_CHINESE_TAG = r"(?:(?:你们?)(?:知道(?:吗|吧|的)?|懂(?:吗|吧)?)|懂吧)"
_YOU_KNOW = r"you\s+know"
_STANDALONE = re.compile(rf"^{_YOU_KNOW}[\s.,!?…]*$", re.I)
_LEADING = re.compile(rf"""^\s*["“']?{_YOU_KNOW}(?:\s*[,—]|\s+what\?\s+)""", re.I)
_EMBEDDED = re.compile(rf"[,—]\s*{_YOU_KNOW}(?:\s*[,—?!]|[.\s]*$)", re.I)
_HESITANT_LEAD = re.compile(rf"^{_YOU_KNOW}\s+.+,\s*(?:uh|um)\b", re.I)
_LEAD_ZH = re.compile(rf"""^(["“']?){_CHINESE_TAG}(?:\s*{_SEPARATORS}+\s*|$)""")
_EMBEDDED_ZH = re.compile(rf"({_SEPARATORS})\s*{_CHINESE_TAG}(?:\s*{_SEPARATORS}+\s*|$)")
_ASS_TAIL = re.compile(r"(?:\{[^{}]*\}\s*)+$")


def speech_translation(original, translated):
    """Omit the filler; keep semantic uses like 'Do you know the lyrics?'."""
    english = original.strip()
    if _STANDALONE.fullmatch(english):
        return ""
    if _LEADING.match(english) or _HESITANT_LEAD.match(english):
        translated = _LEAD_ZH.sub(r"\1", translated, count=1)
        if _HESITANT_LEAD.match(english):
            translated = re.sub(r"^你知道(?=我|我们|这)", "", translated, count=1)
    if _EMBEDDED.search(english):
        translated = _EMBEDDED_ZH.sub(lambda match: match[1] if translated[match.end():].strip() else "", translated)
    return translated


def style_ass(subtitles, *, trim_trailing=False):
    """Update visible caption text while preserving styles, timestamps and title cards."""
    updated = 0
    for event in subtitles:
        if event.is_comment or event.style not in ("Default", "Speech") or (
            event.start == 0 and event.plaintext.startswith("《")
        ):
            continue
        lines = event.text.replace(r"\n", r"\N").split(r"\N")
        original = event.plaintext.split("\n", 1)[0]
        translated = speech_translation(original, lines[1]) if event.style == "Speech" and len(lines) > 1 else None
        if not trim_trailing and (translated is None or translated == lines[1]):
            continue
        if translated is not None:
            lines[1] = translated
        if trim_trailing:
            lines = [strip_caption_end(line[:tail.start()]) + tail[0] if (tail := _ASS_TAIL.search(line))
                     else strip_caption_end(line) for line in lines]
        text = r"\N".join(line for line in lines if line.strip())
        if text != event.text:
            event.text = text
            updated += 1
    return updated
