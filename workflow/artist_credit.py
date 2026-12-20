"""Consistent list separators and canonical Chinese names for display artist credits."""
import re

# Canonical Chinese names enforced across single-artist and mixed-artist concerts
# so LLM stages never drift into alternate translations (e.g. OneRepublic -> 一体共和).
CANONICAL_ARTIST_ZH = {
    "onerepublic": "共和时代",
}


def artist_credit(names):
    return re.sub(r"\s*(?:[、，,&]|与)\s*", " & ", names).strip()


def canonical_artist_zh(english):
    key = " ".join(str(english or "").casefold().split())
    return CANONICAL_ARTIST_ZH.get(key)


def resolved_chinese_artist(directory, english, expected_artist, current=''):
    """Share the formal title-stage credit, preserving registered/manual names.

    The title artifact belongs to this song's declared performer. Never assign
    it to a different guest returned by a metadata model.
    """
    canonical = canonical_artist_zh(english)
    if canonical:
        return canonical
    if re.search(r'[\u3400-\u9fff]', current or ''):
        return current
    normalized = lambda value: ' '.join(str(value or '').casefold().split())
    if not english or normalized(english) != normalized(expected_artist):
        return current
    from workflow.live.paths import read_json
    from pathlib import Path
    translated = read_json(Path(directory) / 'title_translation.json', {}).get('artist_zh') or ''
    return translated if re.search(r'[\u3400-\u9fff]', translated) else current
