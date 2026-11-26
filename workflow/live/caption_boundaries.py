"""Compare finished preview captions with embedded captions on the concert clock."""
import re
from bisect import bisect_left
from pathlib import Path

import pysubs2
from rapidfuzz import fuzz

from workflow.paths import render_subtitle
from .paths import read_json, write_json


def words(text):
    return ' '.join(re.findall(r"[^\W_]+", re.sub(r'\[[^\]]*\]', '', text.casefold()).replace("’", "").replace("'", "")))


def audit(concert, plan_path):
    plan = read_json(plan_path)
    source = Path(concert.load('info')['source_file']).resolve(strict=True)
    if source != Path(plan['source_file']).resolve() or source.stat().st_size != plan['source_bytes']:
        raise ValueError('切点表与原片不一致')
    rows = sorted(plan['items'], key=lambda row: row['start'])
    if {r['name'] for r in rows} != {r['name'] for r in concert.song_items()}:
        raise ValueError('切点表与完整歌单不一致')
    native = sorted(pysubs2.load(str(concert.captions)), key=lambda cue: cue.start)
    starts = [cue.start for cue in native]
    result = []
    for index, row in enumerate(rows):
        directory = concert.song_dir(row)
        marker = (directory / 'vertical/original-selected.mp4').resolve().parent / 'source.json'
        origin, end = read_json(marker)['slice']
        neighbors = rows[max(index-1, 0):index] + rows[index+1:index+2]
        flags = []
        for cue in pysubs2.load(str(render_subtitle(directory))):
            if cue.style not in ('Default', 'Speech') or cue.plaintext.startswith('《'):
                continue
            display = cue.plaintext.splitlines()[0]
            for other in neighbors:
                lo = max(origin*1000 + cue.start + 800, other['start']*1000)
                hi = min(end*1000, origin*1000 + cue.end + 800, other['end']*1000)
                if hi-lo < 1000:
                    continue
                for ref in native[max(0,bisect_left(starts,lo)-3):bisect_left(starts,hi)]:
                    if min(hi, ref.end)-max(lo, ref.start) >= 800 and words(ref.plaintext):
                        flags.append(dict(preview_ms=cue.start, adjacent=other['name'], original_ms=ref.start,
                                          display=display, native=ref.plaintext,
                                          similarity=round(fuzz.ratio(words(display), words(ref.plaintext)))))
        result.append(dict(song=row['name'], source_start_s=row['start'], source_end_s=row['end'],
                           duration_s=round(row['end']-row['start'],3), preview_duration_s=round(end-origin,3),
                           current_preview_slice=[origin,end], flags=flags))
    output = concert.dir/'workflow'/'caption_boundary_audit.json'
    write_json(output, result)
    print(f"{concert.slug}：{len(rows)} 首，{sum(bool(r['flags']) for r in result)} 首预览跨界；{output}")
    return result
