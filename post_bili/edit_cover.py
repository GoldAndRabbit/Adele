"""Update both Bilibili cover ratios while preserving the full archive copy."""
import hashlib
from pathlib import Path

import requests

from post_bili.edit_description import public_description
from post_bili.receipt import current_receipt
from post_bili.upload import bili_cookies, upload_cover
from workflow.live.paths import read_json, write_json

HEADERS = {'User-Agent': 'Mozilla/5.0',
           'Referer': 'https://member.bilibili.com/platform/upload/video/frame'}


def editor_view(aid, session=None):
    import time
    last_err = None
    for attempt in range(3):
        try:
            response = (session or requests).get(
                'https://member.bilibili.com/x/vupre/web/archive/view',
                params={'aid': aid}, cookies=bili_cookies(), headers=HEADERS, timeout=30,
            )
            response.raise_for_status()
            result = response.json()
            if result.get('code') != 0:
                raise ValueError(f"稿件编辑信息查询失败 {result.get('code')} {result.get('message', '')}")
            return result['data']
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(2.5 * (attempt + 1))
                continue
            raise
    raise last_err


def complete_body(editor_body, candidates):
    """Only use independently recorded full text, never a creator preview (allows explicit empty desc `""`)."""
    candidates = {body for body in candidates if isinstance(body, str)}
    if editor_body in candidates:
        return editor_body
    matches = {body for body in candidates
               if len(editor_body) == 250 and len(body) > 250 and body.startswith(editor_body)}
    if len(matches) == 1:
        return matches.pop()
    raise ValueError('无法核对完整简介，保留当前线上资料')


def bfs(value):
    return (value or '').split('/bfs/')[-1]


def edit_payload(before, receipt, body):
    """Preserve current settings and both live cover ratios for metadata edits."""
    archive = before['archive']
    keys = ('aid', 'title', 'copyright', 'source', 'tid', 'dynamic', 'tag', 'interactive',
            'mission_id', 'topic_id', 'no_reprint', 'is_only_self', 'charging_pay',
            'dtime', 'upower_mode', 'upower_unit_price', 'member_first', 'cover', 'cover43')
    payload = {key:archive[key] for key in keys if key in archive}
    payload.update(desc=body, desc_format_id=9999,
                   desc_v2=[{'raw_text': body, 'type': 1, 'biz_id': ''}],
                   csrf=bili_cookies()['bili_jct'],
                   watermark={'state': before.get('watermark', {}).get('state', 0)},
                   subtitle={'open': 0, 'lan': before.get('subtitle', {}).get('lan', '')},
                   dolby=int(archive.get('is_dolby', receipt.get('dolby', 1))),
                   lossless_music=int(archive.get('lossless_music', receipt.get('lossless_music', 1))),
                   videos=[{key:v.get(key,'') for key in ('cid','filename','title','desc')}
                           for v in before['videos']])
    return payload


def sync(directory, backup, *, expected=None, retry_unconfirmed=False, title=None, allow_published_fallback=False, receipt=None, record_path=None):
    """Replace both covers; with `title`, change the title in the same single edit."""
    directory, backup = Path(directory), Path(backup)
    if title is not None and (not title.strip() or len(title) > 80):
        raise ValueError('标题必须为1–80字符')
    if receipt is None:
        receipt = current_receipt(directory)
        if not receipt and allow_published_fallback:
            pub = read_json(directory / 'post/publish.json', {}) or {}
            if pub.get('bvid') and pub.get('aid'):
                receipt = pub
    if not receipt:
        raise ValueError('缺少当前成品版本回执')
    page = read_json(directory / 'post/bili_upload.json')
    files = {'cover': Path(page['封面16:9']), 'cover43': Path(page['封面4:3'])}
    hashes = {key: hashlib.sha256(path.read_bytes()).hexdigest() for key,path in files.items()}
    if expected and (receipt['bvid'] != expected['bvid'] or receipt['aid'] != expected['aid']
                     or hashes != {'cover':expected['hashes']['16x9'], 'cover43':expected['hashes']['4x3']}):
        raise ValueError('回执或计划封面已变更')
    record_path = Path(record_path) if record_path is not None else (directory / 'post/cover_update.json')
    record = read_json(record_path, {})
    if record.get('source_sha256') != hashes or record.get('bvid') != receipt['bvid']:
        record = {'bvid': receipt['bvid'], 'source_sha256': hashes, 'uploaded': {}}
    before = editor_view(receipt['aid'])
    archive = before['archive']
    assert archive['bvid'] == receipt['bvid'] and archive['aid'] == receipt['aid']
    if archive.get('state') == -100:
        raise ValueError('线上稿件已删除')
    try:
        public = public_description(receipt['bvid'])
    except (requests.RequestException, ValueError):
        public = None
    body = complete_body(archive['desc'], [public, page['简介'], receipt.get('desc')])
    backup.mkdir(parents=True, exist_ok=True)
    original = backup / (receipt['bvid'] + '.json')
    if not original.exists():
        write_json(original, before)
    for key, file in files.items():
        if key not in record['uploaded']:
            record['uploaded'][key] = upload_cover(file)
            record['status'] = 'covers_uploaded'
            write_json(record_path, record)
    desired = record['uploaded']
    wanted_title = archive['title'] if title is None else title
    if (archive['title'] != wanted_title
            or any(bfs(archive.get(key)) != bfs(value) for key,value in desired.items())):
        if record.get('status') in ('submitting','accepted_pending_verification'):
            baseline = read_json(original)
            old = baseline['archive']
            unchanged = (archive.get('state') == old.get('state') == 0
                         and archive['title'] == old['title']
                         and all(bfs(archive.get(k)) == bfs(old.get(k)) for k in files)
                         and [v['cid'] for v in before['videos']] == [v['cid'] for v in baseline['videos']])
            if (not retry_unconfirmed or record['status'] != 'submitting'
                    or record.get('unconfirmed_retry') or not unchanged):
                raise ValueError('已提交，等候平台回读；暂缓重复编辑')
            record['unconfirmed_retry'] = True
        payload = edit_payload(before, receipt, body)
        cookies = bili_cookies()
        if 'subtitle' in before:
            payload['subtitle'] = before['subtitle']
        if archive.get('desc_v2') and archive['desc'] == body:
            payload['desc_v2'] = archive['desc_v2']
        payload.update(desired)
        payload['title'] = wanted_title
        record['status'] = 'submitting'
        write_json(record_path, record)
        response = requests.post('https://member.bilibili.com/x/vu/web/edit',
                                 params={'csrf':cookies['bili_jct']}, cookies=cookies,
                                 json=payload, headers=HEADERS, timeout=30)
        if response.status_code in (412,429):
            record['status'] = 'rejected_before_acceptance'
            write_json(record_path, record)
        response.raise_for_status()
        result = response.json()
        # Expired Bilibili activity (`21004`/`21028`): clear mission_id and retry once cleanly.
        if result.get('code') in (21004, 21028) and payload.get('mission_id'):
            payload['mission_id'] = 0
            payload.pop('topic_id', None)
            payload.pop('topic_detail', None)
            response = requests.post('https://member.bilibili.com/x/vu/web/edit',
                                     params={'csrf':cookies['bili_jct']}, cookies=cookies,
                                     json=payload, headers=HEADERS, timeout=30)
            response.raise_for_status()
            result = response.json()
        if result.get('code') != 0:
            record['status'] = 'rejected_before_acceptance'
            write_json(record_path, record)
            raise ValueError(f"封面更新失败 {result.get('code')} {result.get('message','')}")
        record['status'] = 'accepted_pending_verification'
        write_json(record_path, record)
    after = editor_view(receipt['aid'])
    assert after['archive']['title'] == wanted_title, '投稿标题回读不一致'
    assert after['archive']['desc'] == body, '完整简介核验失败'
    assert [v['cid'] for v in after['videos']] == [v['cid'] for v in before['videos']], '视频发生变化'
    assert all(bfs(after['archive'].get(key)) == bfs(value) for key,value in desired.items()), '封面地址尚未更新'
    record.update(status='verified', description_sha256=hashlib.sha256(body.encode()).hexdigest(),
                  cover=after['archive']['cover'], cover43=after['archive']['cover43'])
    write_json(record_path, record)
    return record


def sync_queue(queue, *, retry_unconfirmed=False):
    """Update existing submissions one at a time under the shared posting cadence.

    A job may carry `title`; it is then changed together with the covers in one edit.
    `title_only` jobs change just the title and leave the live covers untouched.
    """
    import time
    from workflow.runtime import locked
    from workflow.live.paths import CONCERTS
    from post_bili.edit_description import redacted_error
    from post_bili.upload import POSTING_RATE_LIMIT_EXIT, paced
    folder = queue.parent
    state_path = folder / 'status.json'
    jobs = read_json(queue)
    with locked(folder / 'sync.lock'):
        state = read_json(state_path, {'results': {}})
        state.pop('next_at', None)
        # Defer safe network retries to the end so one bad archive cannot stall the queue.
        from collections import deque
        remaining = deque(jobs)
        while remaining:
            job = remaining.popleft()
            slug, name = job['key'].split('/')
            if state['results'].get(job['key'], {}).get('status') == 'verified':
                continue
            attempts = state['results'].get(job['key'], {}).get('attempts', 0) + 1

            def attempt():
                try:
                    if job.get('title_only'):
                        from post_bili.edit_title import sync as sync_title
                        return sync_title(CONCERTS/slug/'songs'/name, job['title'], folder/'title-only')
                    return sync(CONCERTS/slug/'songs'/name, folder/'before', expected=job,
                                retry_unconfirmed=retry_unconfirmed, title=job.get('title'),
                                allow_published_fallback=bool(job.get('allow_published_fallback')))
                except requests.HTTPError as exc:
                    if exc.response is not None and exc.response.status_code in (412, 429):
                        raise SystemExit(POSTING_RATE_LIMIT_EXIT) from exc
                    raise

            transient = False
            try:
                result = paced(attempt)
                row = {'status':result['status'], 'bvid':job['bvid']}
            except SystemExit as exc:
                if exc.code == POSTING_RATE_LIMIT_EXIT:
                    state['status'] = 'cooldown'
                    write_json(state_path, state)
                    print('B 站限制频率或本地冷却中，已停止，未标记该稿件失败：', job['key'], flush=True)
                    return
                error = redacted_error(exc)
                row = {'status':'needs_check', 'bvid':job['bvid'], 'error':error[:400]}
            except Exception as exc:
                error = redacted_error(exc)
                transient = isinstance(exc, (requests.ConnectionError, requests.Timeout)) or any(
                    text in error for text in ('已提交，等候平台回读','封面地址尚未更新','缺少当前成品版本回执'))
                row = {'status':'needs_check', 'bvid':job['bvid'], 'error':error[:400]}
            row['attempts'] = attempts
            if transient and attempts < 3:
                remaining.append(job)
            state['results'][job['key']] = row
            state['status'] = 'running'
            error = row.get('error', '')
            if any(code in error for code in ('风险', '-101', '未登录')):
                state['status'] = 'platform_hold'
            write_json(state_path, state)
            print(job['key'], row['status'], error, flush=True)
            if state['status'] == 'platform_hold':
                break
        else:
            state['status'] = 'complete' if all(v['status']=='verified' for v in state['results'].values()) else 'needs_check'
            write_json(state_path, state)


def build_queue_from_list(slug, names_file, queue_path, *, include_title=False, allow_published_fallback=True):
    """Build a verified edit_cover queue JSON from current `post/bili_upload.json` + `post/publish.json`."""
    from workflow.live.paths import CONCERTS
    names = [ln.strip() for ln in Path(names_file).read_text(encoding='utf-8').splitlines() if ln.strip()]
    jobs = []
    for nm in names:
        d = CONCERTS / slug / 'songs' / nm
        pub = read_json(d / 'post/publish.json', {}) or {}
        rec = pub.get('bilibili') if isinstance(pub.get('bilibili'), dict) else pub
        bvid = rec.get('bvid')
        aid = rec.get('aid')
        bu = read_json(d / 'post/bili_upload.json', {}) or {}
        p16, p43 = Path(bu.get('封面16:9') or ''), Path(bu.get('封面4:3') or '')
        if not (bvid and aid and p16.is_file() and p43.is_file()):
            raise ValueError(f'缺少封面或发布回执: {slug}/{nm}')
        job = {
            'key': f'{slug}/{nm}',
            'bvid': bvid,
            'aid': int(aid),
            'allow_published_fallback': bool(allow_published_fallback),
            'hashes': {
                '16x9': hashlib.sha256(p16.read_bytes()).hexdigest(),
                '4x3': hashlib.sha256(p43.read_bytes()).hexdigest(),
            },
        }
        if include_title and bu.get('标题'):
            job['title'] = bu['标题']
        jobs.append(job)
    queue_path = Path(queue_path)
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(queue_path, jobs)
    return jobs


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('queue', type=Path)
    parser.add_argument('--retry-unconfirmed', action='store_true')
    parser.add_argument('--build-from-list', nargs=2, metavar=('SLUG', 'NAMES_FILE'),
                        help='先按曲目名单和当前本地封面生成 queue JSON 再执行同步')
    parser.add_argument('--include-title', action='store_true', help='与封面在同一次编辑中同步当前标题')
    args = parser.parse_args()
    if args.build_from_list:
        build_queue_from_list(args.build_from_list[0], args.build_from_list[1], args.queue,
                              include_title=args.include_title)
    sync_queue(args.queue, retry_unconfirmed=args.retry_unconfirmed)
