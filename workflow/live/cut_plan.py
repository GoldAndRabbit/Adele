"""Apply a source-bound concert cut list."""
import math
from .paths import read_json, write_json


def apply_plan(concert, path):
    from pathlib import Path
    from workflow.runtime import locked
    plan = read_json(path)
    source = Path(concert.load('info')['source_file']).resolve(strict=True)
    if plan.get('source_file') != str(source) or plan.get('source_bytes') != source.stat().st_size:
        raise ValueError('切点表与外盘原片不一致')
    rows = plan['items']
    duration = concert.load('info')['duration']
    for row in rows:
        a, b = row['start'], row['end']
        if not all(isinstance(t, (int, float)) and math.isfinite(t) for t in (a, b)) or not 0 <= a < b <= duration:
            raise ValueError('无效的原片时间范围：' + row['name'])
    with locked(concert.dir / '.source-policy.lock', blocking=True):
        segments = read_json(concert.segments)
        policy_path = concert.dir / 'vertical_source.json'
        policies = read_json(policy_path, {'songs': {}})
        previous = {r['name']: r for r in segments['items']}
        if len(previous) != len(rows) or set(previous) != {r['name'] for r in rows}:
            raise ValueError('新旧歌单不同')
        for row in rows:
            selected = policies['songs'].get(row['name'], {})
            current = selected.get('source') or policies.get('source') or source
            if Path(current).resolve() != source:
                raise ValueError('曲目有独立片源：' + row['name'])
        # Snapshot once per plan content, so an interrupted application is replayable.
        import hashlib
        version = hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]
        backup = concert.dir / 'cut-revisions' / version
        backup.mkdir(parents=True, exist_ok=True)
        for filename, data in [('segments.json', segments), ('vertical_source.json', policies)]:
            if not (backup / filename).exists():
                write_json(backup / filename, data)
        for row in rows:
            name = row['name']
            span = [row['start'], row['end']]
            if row.get('transition_quotes'):
                previous[name]['transition_quotes'] = row['transition_quotes']
            else:
                previous[name].pop('transition_quotes', None)
            previous[name].update(start=span[0], end=span[1], manual=True, cut_revision=version)
            if name in policies['songs']:
                policies['songs'][name]['slice'] = span
            song_path = concert.song_dir({'name': name}) / 'song.json'
            song = read_json(song_path, {})
            if not (backup / (name + '.json')).exists():
                write_json(backup / (name + '.json'), song)
            song['slice'] = span
            write_json(song_path, song)
        gaps = []
        cursor = 0
        for row in [*sorted(rows, key=lambda r: r['start']), {'start': concert.load('info')['duration'], 'end': None}]:
            if row['start'] > cursor:
                gaps.append(dict(start=cursor, end=row['start'], interludes=[], talk=[]))
            cursor = row['end']
        segments.update(gaps=gaps, cut_revision=version)
        write_json(policy_path, policies)
        write_json(concert.segments, segments)
