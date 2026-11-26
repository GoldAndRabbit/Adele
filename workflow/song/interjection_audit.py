"""Audit/repair current subtitle exports without ASR, translation or video work."""
from collections import Counter
import copy
from datetime import datetime
import hashlib
from pathlib import Path
import re
import shutil

import pysubs2

from workflow.live.paths import ROOT, Concert, read_json, write_json
from workflow.runtime import locked
from workflow.translate_ass import INTERJ_ZH, is_interjection_line, strip_interjections
from workflow.song.song_translation_workflow import cleanup_interjection_units, build_outputs, _norm
from workflow.subtitle_spelling import display_english

OUTPUTS = ('lyrics.ass', 'lyrics_literal.ass', 'lyrics_poetic.ass')


def inventory():
    """Bounded production paths only; no frame caches or backup recursion."""
    targets = {}
    def add(directory, alias=None):
        directory = directory.resolve()
        if any(part in {'reports', 'backups', 'backup', 'experiments', 'exp'} or part.startswith('exp_v')
               or re.search(r'(^|[_-])(backup|backups|before)([_-]|$)', part)
               for part in directory.parts):
            return
        result = directory / 'subs/translation/result.json'
        files = [directory / 'subs' / name for name in OUTPUTS]
        files += [directory / name for name in ('lyrics.ass', 'subs.ass')]
        files = {str(p.resolve()): p for p in files if p.is_file()}
        if not result.is_file() and not files:
            return
        # Some old singles have a real alias directory but a symlinked subs/.
        # Count and repair their shared result once, using its actual owner.
        if result.is_file():
            directory = result.resolve().parents[2]
            files = {key: Path(key) for key in files}
        row = targets.setdefault(str(directory), {'directory': str(directory), 'aliases': [], 'ass': {}})
        row['ass'].update(files)
        if alias and alias not in row['aliases']:
            row['aliases'].append(alias)
    for path in (ROOT / 'concerts').glob('*/concert.json'):
        concert = Concert(path.parent.name)
        for item in concert.song_items():
            add(concert.song_dir(item), {'concert': concert.slug, 'song': item['name'],
                'title': item.get('title'), 'artist': item.get('artist'),
                'preview': f"http://127.0.0.1:8160/#/{concert.slug}/{item['name']}"})
    roots = [ROOT / 'posts']
    external = Path(read_json(ROOT / 'external_storage.json', {}).get('root') or '/nonexistent') / 'posts'
    if external.is_dir() and external.resolve() != roots[0].resolve():
        roots.append(external)
    for root in roots:
        for depth in ('*', '*/*'):
            for pattern in (f'{depth}/subs/translation/result.json',
                            *(f'{depth}/subs/{name}' for name in OUTPUTS),
                            f'{depth}/lyrics.ass', f'{depth}/subs.ass'):
                for path in root.glob(pattern):
                    add(path.parent.parent.parent if path.name == 'result.json' else
                        path.parent.parent if path.parent.name == 'subs' else path.parent)
    return list(targets.values())


def impact(directory):
    """Existing files/receipts are evidence, never rewritten or resubmitted."""
    manifest = read_json(directory / 'products/products.json', {})
    videos = [str((directory / 'products' / row['file']).resolve()) for row in manifest.get('items', [])
              if row.get('status') == 'ready' and row.get('file') and (directory / 'products' / row['file']).is_file()]
    page = read_json(directory / 'post/bili_upload.json', {})
    old_video = Path(page.get('视频文件') or '/nonexistent')
    if not old_video.is_absolute():
        old_video = ROOT / old_video
    if old_video.is_file():
        videos.append(str(old_video.resolve()))
    receipt = read_json(directory / 'post/publish.json', {})
    return {'existing_videos_need_rebuild': sorted(set(videos)),
            'recorded_bvid': receipt.get('bvid'), 'platform_status_checked': False}


def analyze(target):
    directory = Path(target['directory'])
    result = read_json(directory / 'subs/translation/result.json', {})
    units = result.get('units', []) if isinstance(result, dict) else []
    predicted = cleanup_interjection_units(directory, copy.deepcopy(units))
    changes, protected, review = [], [], []
    fixed = {_norm(k) for k in (read_json(directory / 'zh_fixed.json', {}) or {})}
    for old, new in zip(units, predicted):
        fields = {key: {'before': old.get(key), 'after': new.get(key)}
                  for key in ['type', 'v1', 'v2_final', 'v3_final'] if old.get(key) != new.get(key)}
        values = [old.get(key) for key in ['v1', 'v2_final', 'v3_final'] if isinstance(old.get(key), str)]
        pure = is_interjection_line(old.get('orig') or '')
        candidate = ((pure and any(values)) or any(INTERJ_ZH.search(z) for z in values)
                     or any(strip_interjections(old.get('orig') or '', z) != z for z in values))
        detail = {'i': old.get('i'), 'orig': old.get('orig'), 'type': old.get('type'),
                  'translations': {k: old.get(k) for k in ['v1', 'v2_final', 'v3_final']}}
        if fields:
            changes.append({**detail, 'kind': 'pure_vocalization' if pure else 'mixed_filler', 'changes': fields})
        elif candidate:
            if old.get('locked') or _norm(old.get('orig')) in fixed:
                protected.append({**detail, 'reason': 'manual_translation'})
            elif old.get('type') == '讲话':
                protected.append({**detail, 'reason': 'spoken_semantics'})
            else:
                review.append({**detail, 'reason': 'needs_context_not_safe_to_strip'})
    by_source = {}
    for unit in units:
        by_source.setdefault(_norm(display_english(unit.get('orig') or '')), []).append(unit)
    stale, ass_review, ass_errors = [], [], []
    for path in target['ass'].values():
        try:
            captions = pysubs2.load(str(path))
            for event in captions:
                lines = event.plaintext.splitlines()
                chinese = next((i for i, line in enumerate(lines) if re.search(r'[\u3400-\u9fff]', line)), None)
                if chinese is None or chinese == 0:
                    continue
                source, zh = ' '.join(lines[:chinese]).strip(), '\n'.join(lines[chinese:]).strip()
                if strip_interjections(source, zh) == zh:
                    continue
                matched = by_source.get(_norm(source), [])
                timed = [u for u in matched if abs(u.get('start', -1000) - event.start) <= 10]
                matched = timed or matched
                if matched and all(u.get('locked') or _norm(u.get('orig')) in fixed or u.get('type') == '讲话' for u in matched):
                    continue
                record = {'file': str(path), 'start_ms': event.start, 'orig': source, 'zh': zh}
                if matched and path.parent == directory / 'subs' and path.name in OUTPUTS:
                    stale.append(record)
                else:
                    ass_review.append({**record, 'reason': 'legacy_ass_or_unmapped_event'})
        except (OSError, ValueError, UnicodeError) as error:
            ass_errors.append({'file': str(path), 'error': str(error)})
    text_changes = any(key != 'type' for change in changes for key in change['changes'])
    return {'directory': str(directory), 'aliases': target['aliases'], 'unit_count': len(units),
            'has_result': bool(result), 'changes': changes, 'protected': protected, 'review': review,
            'stale_ass': stale, 'ass_review': ass_review, 'errors': ass_errors,
            'impact': impact(directory) if text_changes or stale else {}}


def repair(target, report_dir):
    directory = Path(target['directory'])
    with locked(directory / '.workflow-job.lock'):
        before = analyze(target)
        if not before['changes'] and not before['stale_ass']:
            return before
        out = directory / 'subs'
        source = out / 'translation/result.json'
        original = read_json(source)
        if not original or any('v1' not in u or 'v2_final' not in u for u in original['units']):
            raise ValueError('翻译结果未完成，不覆盖历史输出')
        expected = cleanup_interjection_units(directory, copy.deepcopy(original['units']))
        token = hashlib.sha256(str(directory).encode()).hexdigest()[:16]
        backup = report_dir / 'backups' / token
        backup.mkdir(parents=True, exist_ok=False)
        files = [source, *(out / name for name in OUTPUTS)]
        existed = {str(path): path.exists() for path in files}
        for path in files:
            if path.is_file():
                dest = backup / path.relative_to(out)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
        try:
            build_outputs(directory, out, interjections_only=True)
            actual = read_json(source)
            if actual['units'] != expected:
                raise ValueError('规则导出改变了计划之外的翻译字段')
            after = analyze(target)
            if after['changes'] or after['stale_ass']:
                raise ValueError('规则修正后仍有可确定的语气词残留')
        except Exception:
            for path in files:
                saved = backup / path.relative_to(out)
                if saved.is_file():
                    shutil.copy2(saved, path)
                elif not existed[str(path)]:
                    path.unlink(missing_ok=True)
            raise
        return {**before, 'repaired': True, 'backup': str(backup), 'remaining_review': after['review']}


def run(report_dir=None, *, apply=False):
    report_dir = Path(report_dir or ROOT / 'posts/subtitle_rule_audit' / datetime.now().strftime('%Y%m%d-%H%M%S'))
    report_dir.mkdir(parents=True, exist_ok=True)
    results = []
    targets = inventory()
    for target in targets:
        try:
            row = analyze(target)
            if apply and (row['changes'] or row['stale_ass']):
                row = repair(target, report_dir)
            results.append(row)
        except Exception as error:
            results.append({'directory': target['directory'], 'aliases': target['aliases'], 'error': str(error)})
    count = Counter()
    for row in results:
        count['directories_checked'] += 1
        count['songs_with_results'] += bool(row.get('has_result'))
        count['units_checked'] += row.get('unit_count', 0)
        count['affected_songs'] += bool(row.get('changes') or row.get('stale_ass'))
        count['repaired_songs'] += bool(row.get('repaired'))
        count['pure_lines'] += sum(x['kind'] == 'pure_vocalization' for x in row.get('changes', []))
        count['mixed_lines'] += sum(x['kind'] == 'mixed_filler' for x in row.get('changes', []))
        count['text_changed_lines'] += sum(any(k != 'type' for k in x['changes']) for x in row.get('changes', []))
        count['type_only_lines'] += sum(set(x['changes']) == {'type'} for x in row.get('changes', []))
        count['protected_lines'] += len(row.get('protected', []))
        count['review_lines'] += len(row.get('review', []))
        count['legacy_ass_review_events'] += len(row.get('ass_review', []))
        count['errors'] += bool(row.get('error') or row.get('errors'))
        count['affected_existing_video_songs'] += bool(row.get('impact', {}).get('existing_videos_need_rebuild'))
        count['affected_recorded_bvid_songs'] += bool(row.get('impact', {}).get('recorded_bvid'))
    report = {'reported_at': datetime.now().astimezone().isoformat(), 'applied': apply,
              'scope': 'current canonical song results and legacy primary ASS; backups and experiments excluded',
              'summary': dict(count), 'results': results}
    write_json(report_dir / 'report.json', report)
    return {'report': str(report_dir / 'report.json'), **dict(count)}
