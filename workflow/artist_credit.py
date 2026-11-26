"""Consistent list separators for display artist credits."""
import re


def artist_credit(names):
    return re.sub(r"\s*(?:[、，,&]|与)\s*", " & ", names).strip()


def resolved_chinese_artist(directory, english, expected_artist, current=''):
    """Share the formal title-stage credit, preserving registered/manual names.

    The title artifact belongs to this song's declared performer. Never assign
    it to a different guest returned by a metadata model.
    """
    if re.search(r'[\u3400-\u9fff]', current or ''):
        return current
    normalized = lambda value: ' '.join(str(value or '').casefold().split())
    if not english or normalized(english) != normalized(expected_artist):
        return current
    from workflow.live.paths import read_json
    from pathlib import Path
    translated = read_json(Path(directory) / 'title_translation.json', {}).get('artist_zh') or ''
    return translated if re.search(r'[\u3400-\u9fff]', translated) else current
