"""Standard FIBO cover stage; scheduling uses the common HostPool.

Both consumers claim from the same list and may cross concert boundaries.
Inference and visual approval are distinct states: generation never approves
itself. A release is bound to the exact reviewed stage hash and is immediately
exported to both posting records by reviewed_cover.publish().
"""
from datetime import datetime
import fcntl
from pathlib import Path
import threading
import time
import subprocess

from workflow.ai_cover import reviewed_revision
from workflow.fibo_concert import generate_one
from workflow.live.paths import Concert, ROOT, read_json, write_json
from workflow.reviewed_cover import digest, publish, verify_release
from workflow.runtime import HostPool


def matches_interval(manifest, interval):
    if interval is None:
        return True
    at = read_json(manifest, {}).get('source_time')
    return isinstance(at, (int, float)) and interval[0] <= at < interval[1]


def reusable_stage(base, slug, name, reviews, interval=None):
    rejected = {r['review_hash'] for r in reviews.values() if r.get('status') == 'rejected'}
    candidates = sorted([*(base/slug/name).glob('*/attempt-*/cover-review/stage.json'),
                         *(base/slug/name).glob('*/attempt-*/cover-layout-*/stage.json')],
                        key=lambda p:p.stat().st_mtime, reverse=True)
    return next((p.parent for p in candidates
                 if (p.parent/'art.png').is_file() and matches_interval(p, interval) and digest(p) not in rejected
                 and not read_json(p, {}).get('framing', {}).get('photo_above_caption')
                 and read_json(p.parent/'visual-review.json', {}).get('status') != 'rejected'), None)


def repair_layout_stage(base, slug, name, interval=None):
    """Reuse a verified good mother when only typography failed review.

    This bounded single-line alternative changes neither source nor framing.
    It still requires a fresh visual approval bound to the new four exports.
    """
    from workflow.cover_visual_review import CHECKS
    from workflow.reviewed_cover import stage
    from workflow.templates import COVER_CREDIT_LAYOUT_VERSION
    root = base/slug/name
    candidates = sorted([*root.glob('*/attempt-*/cover-review/stage.json'),
                         *root.glob('*/attempt-*/cover-layout-*/stage.json')],
                        key=lambda p:p.stat().st_mtime, reverse=True)
    for manifest in candidates:
        if not matches_interval(manifest, interval):
            continue
        directory=manifest.parent;record=read_json(directory/'visual-review.json',{})
        checks=record.get('result',{}).get('checks',{})
        if (record.get('status')!='rejected' or record.get('review_hash')!=digest(manifest)
                or checks.get('titles_and_brand_clear') is not False
                or not all(checks.get(k) is True for k in CHECKS if k!='titles_and_brand_clear')):
            continue
        original=read_json(manifest)
        if original.get('framing',{}).get('repair_credit_layout') and any(
                v.get('credit_layout') == COVER_CREDIT_LAYOUT_VERSION
                and v.get('credit_position',{}).get('ink_rects') for v in original.get('variants',[])):
            continue
        if not original.get('files') or any(not Path(p).is_file() or digest(Path(p))!=sha
                for p,sha in original['files'].items()):
            continue
        repaired=directory.parent/f'cover-layout-brand-clear-{digest(manifest)[:12]}-{COVER_CREDIT_LAYOUT_VERSION}'
        if (repaired/'visual-review.json').exists() and read_json(repaired/'visual-review.json',{}).get('status')=='rejected':
            continue
        if not (repaired/'stage.json').exists():
            repaired.mkdir(parents=True,exist_ok=True)
            mode = 'relayout' if original['master'].get('artwork_method') in {'source_with_ai','source_only'} else 'oil'
            request=dict(slug=slug,name=name,mode=mode,raw=original['raw'],input=original['input'],
                art=str(directory/'art.png'),source_time=original['source_time'],metadata=original['master'],
                framing={**original['framing'],'single_line_title':True,'repair_credit_layout':True},reuse_master_bytes=True,
                **({k: original[k] for k in ('expected_active_review_hash',) if k in original}))
            if original['master'].get('cover_copy') is not None:
                request['copy']=original['master']['cover_copy']
            write_json(repaired/'request.json',request);stage(repaired/'request.json',repaired)
        return repaired
    return None


def release_reviewed(directory, reviews, url):
    s = read_json(directory/'stage.json')
    key = s['slug']+'/'+s['name']
    approved = reviews.get(key, {})
    if (approved.get('status') not in {'approved', 'synced_verified'}
            or approved.get('review_hash') != digest(directory/'stage.json')):
        return False
    publish(directory, approved['review_hash'])
    # Album snapshots have a short cache. Retry verification, never inference.
    for attempt in range(4):
        try:
            verify_release(directory, s['slug'], url)
            return True
        except (OSError, ValueError):
            if attempt == 3:
                raise
            time.sleep(5)


def run(queue, model, remote_config=None, url='http://127.0.0.1:8160', auto_review=False, remote_ready=None,
        reselect_rejected=False, replace_existing=False, executor_host=None):
    directory = queue.parent
    rows = read_json(queue)
    state_file = directory/'dual-cover-status.json'
    mutex = threading.Lock()
    status = read_json(state_file, {})

    def update(key, **values):
        with mutex:
            status[key] = dict(status.get(key, {}), **values,
                               updated_at=datetime.now().astimezone().isoformat())
            write_json(state_file, status)
        print(key, values, flush=True)

    def consume(row, host):
        worker = remote_config if host not in ('local', 'primary') else None
        while worker and remote_ready and not remote_ready.exists():
            if (directory/'PAUSED').exists():
                return
            time.sleep(5)
        if (directory/'PAUSED').exists():
            return
        c = Concert(row['slug']);item = c.item(row['name'])
        key = c.slug+'/'+item['name']
        # Song locks also exclude a second coordinator using this workflow.
        slot = c.song_dir(item)/'covers/ai/.generation.lock'
        slot.parent.mkdir(parents=True, exist_ok=True)
        with slot.open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                update(key, status='owned_by_another_worker')
                return
            try:
                active = reviewed_revision(slot.parent)
                # Explicit replacement keeps the old release visible until
                # the new source, AI artwork and four crops pass review.
                completed = (status.get(key, {}).get('status') == 'released_verified'
                             and active and status[key].get('review_hash') == active[0]['review_hash'])
                from workflow.ai_cover import confirmed_cover_copy
                expected_credit = confirmed_cover_copy(c, item)
                if active and (not replace_existing or completed) and active[0].get("cover_copy") != expected_credit:
                    from workflow.cover_relayout import update_active_credit
                    result = update_active_credit(c, item, expected_credit, dict(auto_review=auto_review, url=url), already_locked=True)
                    update(key, status="released_verified" if result["status"]=="ready" else "awaiting_visual_review")
                    return
                if active and (not replace_existing or completed):
                    record=read_json(directory/'visual-review.json',{}).get(key,{})
                    if record.get('stage') and record.get('review_hash')==active[0]['review_hash']:
                        existing=Path(record['stage']);receipt=read_json(existing/'verified.json',{})
                        if receipt.get('master')!=active[0]['file'] or receipt.get('review_hash')!=active[0]['review_hash']:
                            update(key,status='verifying_existing_release',host=host)
                            if not release_reviewed(existing,{key:record},url):
                                raise ValueError('Existing cover has no approval bound to its page verification')
                        update(key,status='released_verified')
                    else:
                        update(key,status='released')
                    return
                reviews = read_json(directory/'visual-review.json', {})
                from workflow.reviewed_cover import cover_source_policy
                interval = cover_source_policy(c, item)['slice']
                spec = read_json(c.dir/'fibo-cover-plan.json', {}).get(item['name'], {})
                pinned_source = spec.get('source_cover_kind') in {'artwork', 'mv_scene'}
                previous_stage = reviews.get(key, {}).get('stage')
                if previous_stage and not matches_interval(Path(previous_stage)/'stage.json', interval):
                    reviews.pop(key)
                if pinned_source:
                    staged = None
                elif replace_existing:
                    # Resume this request's staged revision only. Historical
                    # approved art must not satisfy a request to reselect.
                    record = reviews.get(key, {})
                    candidate = Path(record['stage']) if record.get('stage') else None
                    staged = (candidate if candidate and record.get('status') == 'approved'
                              and (candidate/'stage.json').is_file()
                              and record.get('review_hash') == digest(candidate/'stage.json') else None)
                else:
                    staged = reusable_stage(ROOT/'work/fibo-batch', c.slug, item['name'], reviews, interval)
                # A rejected painting may invent anatomy or stage props. Reuse the
                # reviewed source geometry and the painting's palette, then request
                # a fresh review of both final crops before publishing anything.
                record = reviews.get(key, {})
                if not staged and auto_review and not pinned_source and record.get('status') == 'rejected' and record.get('stage'):
                    previous = Path(record['stage'])
                    manifest = read_json(previous/'stage.json', {})
                    checks = record.get('result', {}).get('checks', {})
                    if (manifest and record.get('review_hash') == digest(previous/'stage.json')
                            and manifest['master'].get('artwork_method') == 'full_ai'
                            and any(checks.get(k) is False for k in ('same_people_and_objects', 'natural_face_and_hands'))):
                        from workflow.reviewed_cover import stage
                        repairing_active = active and active[0].get('review_hash') == record['review_hash']
                        repaired = previous.parent/('cover-layout-faithful-brand-clear-' + record['review_hash'][:12])
                        if repairing_active:
                            repaired = repaired.with_name(repaired.name + '-released')
                        repaired.mkdir(exist_ok=True)
                        request = dict(slug=c.slug, name=item['name'], raw=manifest['raw'],
                                input=manifest['input'], palette=str(previous/'art.png'),
                            metadata={'model': manifest['master'].get('model') or '原帧保真调色'},
                            source_time=manifest['source_time'], copy=expected_credit,
                            framing={**manifest['framing'], 'single_line_title':True, 'repair_credit_layout':True},
                            **({k: manifest[k] for k in ('expected_active_review_hash',) if k in manifest}))
                        if repairing_active:
                            request['expected_active_review_hash'] = record['review_hash']
                        if not (repaired/'stage.json').exists():
                            write_json(repaired/'request.json', request)
                            stage(repaired/'request.json', repaired)
                        if read_json(repaired/'visual-review.json', {}).get('status') != 'rejected':
                            staged = repaired
                if not staged and auto_review and not replace_existing and not pinned_source:
                    staged = repair_layout_stage(ROOT/'work/fibo-batch', c.slug, item['name'], interval)
                    if staged:
                        update(key,status='repairing_layout_only',host=host,stage=str(staged))
                # An internally contradictory vision response does not mean the
                # artwork is wrong. Recheck that exact hash before repainting.
                from workflow.cover_visual_review import needs_clarification, REVIEW_POLICY
                record = reviews.get(key, {})
                candidate = Path(record['stage']) if record.get('stage') else None
                if (not staged and auto_review and not pinned_source and candidate and (candidate/'stage.json').is_file()
                        and record.get('review_hash') == digest(candidate/'stage.json')
                        and needs_clarification(record.get('result', {}))):
                    staged = candidate
                if not staged:
                    plan = read_json(c.dir/'fibo-cover-plan.json', {})
                    if replace_existing and 'replacement_source_time' not in status.get(key, {}):
                        update(key, replacement_source_time=plan.get(item['name'], {}).get('source_time'))
                    if not plan.get(item['name'], {}).get('reference_lock') and (replace_existing or (reselect_rejected and (item['name'] not in plan
                            or reviews.get(key, {}).get('status') == 'rejected'
                            or status.get(key, {}).get('status') == 'needs_repair'))):
                        from workflow.fibo_reference import reselect
                        update(key, status='selecting_reference', host=host)
                        original = status.get(key, {}).get('replacement_source_time')
                        reselect(c, item, excluded_times=[original] if original is not None else [])
                        plan = read_json(c.dir/'fibo-cover-plan.json', {})
                    if item['name'] not in plan:
                        update(key, status='awaiting_reference', host=host)
                        return
                    update(key, status='generating', host=host, started_at=datetime.now().astimezone().isoformat())
                    result = generate_one(c, item, plan[item['name']], ROOT/'work/fibo-batch'/c.slug,
                                          model, worker=worker, replace_existing=replace_existing)
                    staged = Path(result['stage'])
                # Reused, unpublished artwork may predate the approved credit.
                # Restage the same image and framing before binding a new review.
                from workflow.ai_cover import confirmed_cover_copy
                from workflow.reviewed_cover import stage
                from workflow.templates import relayout_cover_text
                import hashlib
                import json
                credit = confirmed_cover_copy(c, item)
                manifest = read_json(staged/'stage.json')
                # Older repair stages put a filename (or null) in the revision-hash
                # field. Restage only when this request pins the active revision.
                if (active and directory.parent.name == 'replacements'
                        and directory.name == active[0]['review_hash']
                        and manifest.get('expected_active') == active[0]['file']
                        and 'expected_active_review_hash' in manifest
                        and manifest['expected_active_review_hash'] in (None, active[0]['file'])):
                    request = read_json(staged/'request.json')
                    request['expected_active_review_hash'] = directory.name
                    revised = staged.parent / ('cover-layout-revision-' + digest(staged/'stage.json')[:12])
                    revised.mkdir(exist_ok=True)
                    write_json(revised/'request.json', request)
                    stage(revised/'request.json', revised)
                    staged = revised
                    manifest = read_json(staged/'stage.json')
                from workflow.templates import BILI_COVER_SIZES
                old_formats = {(v['platform'],v['ratio']) for v in manifest.get('variants', [])}
                if credit and (manifest['master'].get('cover_copy') != credit or
                               (old_formats and old_formats != set(BILI_COVER_SIZES))):
                    relayout_cover_text(credit)
                    token = hashlib.sha256(json.dumps(credit, sort_keys=True).encode()).hexdigest()[:12]
                    revised = staged.parent / ('cover-layout-' + digest(staged/'stage.json')[:12] + '-bili-' + token)
                    if not (revised/'stage.json').is_file():
                        revised.mkdir(parents=True, exist_ok=True)
                        mode = 'relayout' if manifest['master'].get('artwork_method') in {'source_with_ai','source_only'} else 'oil'
                        request = dict(slug=c.slug, name=item['name'], mode=mode,
                                       raw=manifest['raw'], input=manifest['input'], art=str(staged/'art.png'),
                                       source_time=manifest['source_time'], metadata=manifest['master'],
                                       framing=manifest['framing'], reuse_master_bytes=True, copy=credit,
                                       **({k: manifest[k] for k in ('expected_active_review_hash',) if k in manifest}))
                        write_json(revised/'request.json', request)
                        stage(revised/'request.json', revised)
                    staged = revised
                if auto_review and (reviews.get(key, {}).get('review_hash') != digest(staged/'stage.json')
                        or reviews.get(key, {}).get('review_policy') != REVIEW_POLICY
                        or needs_clarification(reviews.get(key, {}).get('result', {}))):
                    from workflow.cover_visual_review import review
                    update(key, status='visual_review', host=host, stage=str(staged))
                    try:
                        record = review(staged)
                    except RuntimeError as exc:
                        if 'DataInspectionFailed' not in str(exc):
                            raise
                        from workflow.fibo_reference import reselect
                        spec = reselect(c, item, excluded_times=[manifest['source_time']])
                        result = generate_one(c, item, spec, ROOT/'work/fibo-batch'/c.slug,
                                              model, worker=worker, replace_existing=True)
                        staged = Path(result['stage'])
                        update(key, status='visual_review', host=host, stage=str(staged))
                        record = review(staged)
                    with (directory/'.visual-review.lock').open('a') as review_lock:
                        fcntl.flock(review_lock, fcntl.LOCK_EX)
                        reviews = read_json(directory/'visual-review.json', {})
                        reviews[key] = record
                        write_json(directory/'visual-review.json', reviews)
                released = release_reviewed(staged, reviews, url)
                outcome = ('released_verified' if released else
                           'visual_rejected' if reviews.get(key, {}).get('status') == 'rejected'
                           else 'awaiting_visual_review')
                update(key, status=outcome,
                       host=host, stage=str(staged), review_hash=digest(staged/'stage.json'))
            except Exception as exc:
                update(key, status='needs_repair', host=host, error=str(exc))
                # Stop a broken remote runtime after its first failure. The
                # primary keeps draining; do not load another model there.
                if worker and isinstance(exc, subprocess.SubprocessError):
                    return

    with (directory/'dual-cover.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if executor_host is not None:
            # The standard workflow already owns this machine's slot.
            for row in rows:
                consume(row, executor_host)
        else:
            hosts = ['local'] + ([read_json(remote_config)['host']] if remote_config else [])
            HostPool(hosts, paused=lambda: (directory/'PAUSED').exists()).run(rows, consume)
