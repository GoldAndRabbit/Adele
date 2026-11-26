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
    response = (session or requests).get('https://member.bilibili.com/x/vupre/web/archive/view',
                            params={'aid': aid}, cookies=bili_cookies(), headers=HEADERS, timeout=30)
    response.raise_for_status()
    result = response.json()
    if result.get('code') != 0:
        raise ValueError(f"稿件编辑信息查询失败 {result.get('code')} {result.get('message', '')}")
    return result['data']


def complete_body(editor_body, candidates):
    """Only use independently recorded full text, never a creator preview."""
    candidates = {body for body in candidates if isinstance(body, str) and body}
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


def sync(directory, backup, *, expected=None, retry_unconfirmed=False):
    directory, backup = Path(directory), Path(backup)
    receipt = current_receipt(directory)
    if not receipt:
        raise ValueError('缺少当前成品版本回执')
    page = read_json(directory / 'post/bili_upload.json')
    files = {'cover': Path(page['封面16:9']), 'cover43': Path(page['封面4:3'])}
    hashes = {key: hashlib.sha256(path.read_bytes()).hexdigest() for key,path in files.items()}
    if expected and (receipt['bvid'] != expected['bvid'] or receipt['aid'] != expected['aid']
                     or hashes != {'cover':expected['hashes']['16x9'], 'cover43':expected['hashes']['4x3']}):
        raise ValueError('回执或计划封面已变更')
    record_path = directory / 'post/cover_update.json'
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
    if any(bfs(archive.get(key)) != bfs(value) for key,value in desired.items()):
        if record.get('status') in ('submitting','accepted_pending_verification'):
            baseline = read_json(original)
            old = baseline['archive']
            unchanged = (archive.get('state') == old.get('state') == 0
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
        if result.get('code') != 0:
            record['status'] = 'rejected_before_acceptance'
            write_json(record_path, record)
            raise ValueError(f"封面更新失败 {result.get('code')} {result.get('message','')}")
        record['status'] = 'accepted_pending_verification'
        write_json(record_path, record)
    after = editor_view(receipt['aid'])
    assert after['archive']['title'] == archive['title'], '投稿标题发生变化'
    assert after['archive']['desc'] == body, '完整简介核验失败'
    assert [v['cid'] for v in after['videos']] == [v['cid'] for v in before['videos']], '视频发生变化'
    assert all(bfs(after['archive'].get(key)) == bfs(value) for key,value in desired.items()), '封面地址尚未更新'
    record.update(status='verified', description_sha256=hashlib.sha256(body.encode()).hexdigest(),
                  cover=after['archive']['cover'], cover43=after['archive']['cover43'])
    write_json(record_path, record)
    return record


ITEM_GAP = 90
GROUP_SIZE = 5
GROUP_REST = 300


def item_delay(results, verified):
    count = sum(row['status'] == 'verified' for row in results.values())
    return GROUP_REST if verified and count % GROUP_SIZE == 0 else ITEM_GAP


def sync_queue(queue, *, retry_unconfirmed=False):
    """Update existing submissions sequentially and persist the gap across restarts."""
    import time
    from workflow.runtime import locked
    from workflow.live.paths import CONCERTS
    from post_bili.edit_description import redacted_error
    folder = queue.parent
    state_path = folder / 'status.json'
    jobs = read_json(queue)
    with locked(folder / 'sync.lock'):
        state = read_json(state_path, {'results': {}, 'next_at': 0})
        if 'pacing_version' not in state:
            old_gap = 1800 if state.get('status') == 'cooldown' else 60
            delay = GROUP_REST if old_gap == 1800 else item_delay(state['results'], bool(state['results']))
            state['next_at'] = max(0, state['next_at'] - old_gap + delay)
            state['pacing_version'] = 1
            write_json(state_path, state)
        # Defer safe network retries to the end so one bad archive cannot stall the queue.
        from collections import deque
        remaining = deque(jobs)
        while remaining:
            job = remaining.popleft()
            slug, name = job['key'].split('/')
            if state['results'].get(job['key'], {}).get('status') == 'verified':
                continue
            while (delay := state['next_at'] - time.time()) > 0:
                time.sleep(min(60, delay))
            attempts = state['results'].get(job['key'], {}).get('attempts', 0) + 1
            transient = False
            retry_after = 0
            try:
                result = sync(CONCERTS/slug/'songs'/name, folder/'before', expected=job,
                              retry_unconfirmed=retry_unconfirmed)
                row = {'status':result['status'], 'bvid':job['bvid']}
            except (Exception, SystemExit) as exc:
                if isinstance(exc, requests.HTTPError) and exc.response is not None:
                    value = exc.response.headers.get('Retry-After', '')
                    if value.isdecimal():
                        retry_after = int(value)
                    elif value:
                        from email.utils import parsedate_to_datetime
                        try:
                            retry_after = max(0, parsedate_to_datetime(value).timestamp() - time.time())
                        except (TypeError, ValueError, OverflowError):
                            pass
                error = redacted_error(exc)
                transient = isinstance(exc, (requests.ConnectionError,requests.Timeout)) or any(
                    text in error for text in ('已提交，等候平台回读','封面地址尚未更新','缺少当前成品版本回执'))
                row = {'status':'needs_check', 'bvid':job['bvid'], 'error':error[:400]}
            row['attempts'] = attempts
            if transient and attempts < 3:
                remaining.append(job)
            state['results'][job['key']] = row
            state['next_at'] = time.time() + item_delay(state['results'], row['status'] == 'verified')
            state['status'] = 'running'
            error = row.get('error','')
            if any(code in error for code in ('风险','-101','未登录','412 Client Error')):
                state['status'] = 'platform_hold'
            elif any(code in error for code in ('429 Client Error','-702','频繁','频率')):
                state['status'] = 'cooldown'
                state['next_at'] = time.time() + max(GROUP_REST, retry_after)
                if attempts < 3:
                    remaining.appendleft(job)
            if state['status'] == 'cooldown' and attempts >= 3:
                state['status'] = 'platform_hold'
            write_json(state_path,state)
            print(job['key'],row['status'],error,flush=True)
            if state['status']=='platform_hold':
                break
        else:
            state['status'] = 'complete' if all(v['status']=='verified' for v in state['results'].values()) else 'needs_check'
            write_json(state_path,state)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('queue', type=Path)
    parser.add_argument('--retry-unconfirmed', action='store_true')
    args = parser.parse_args()
    sync_queue(args.queue, retry_unconfirmed=args.retry_unconfirmed)
