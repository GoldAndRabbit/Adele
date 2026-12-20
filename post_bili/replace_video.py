"""Stage finished media and replace the video of an explicitly bound BV.

Uses the same UPOS protocol as biliup v1.2.11 (uploader/line/upos.rs).
Unlike `biliup append`, this keeps a single part and never creates an archive.
An accepted or uncertain edit is only reconciled, never blindly submitted again.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
from datetime import datetime
import math
import subprocess
from pathlib import Path
import time
import threading
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from post_bili.edit_cover import HEADERS, bfs, complete_body, edit_payload, editor_view
from post_bili.edit_description import public_description, redacted_error
from post_bili.receipt import video_identity
from post_bili.upload import bili_cookies, check_spec, paced, upload_cover
from workflow.delivery_config import products_ready
from workflow.live.paths import Concert, read_json, write_json
from workflow.runtime import locked


def now():
    return datetime.now(ZoneInfo('Asia/Shanghai')).isoformat()


class PlatformCooldown(RuntimeError):
    pass


def checked_response(response, operation):
    if response.status_code in (412,429):
        raise PlatformCooldown(f'{operation}: HTTP {response.status_code}')
    if not 200 <= response.status_code < 300:
        raise RuntimeError(f'{operation}: HTTP {response.status_code}')
    return response.json()


def stage_upload(video, progress, *, http=requests):
    """Upload bytes only; credentials and UPOS auth stay in memory."""
    video=Path(video);size=video.stat().st_size
    bucket=checked_response(http.get('https://member.bilibili.com/preupload',
        params={'probe_version':20221109,'upcdn':'bda2','zone':'cs',
                'name':video.name,'r':'upos','profile':'ugcupos/bup','ssl':0,
                'version':'2.14.0','build':2140000,'size':size},
        cookies=bili_cookies(),headers=HEADERS,timeout=60),'申请视频上传')
    if not all(bucket.get(k) for k in ('auth','endpoint','upos_uri','biz_id','chunk_size')):
        if bucket.get('code') in (601,-702):raise PlatformCooldown('平台要求降低上传频率')
        raise RuntimeError(f"上传申请未成功，code={bucket.get('code')}")
    endpoint=bucket['endpoint']
    url=('https:'+endpoint if endpoint.startswith('//') else endpoint.rstrip('/'))+'/'+bucket['upos_uri'].removeprefix('upos://')
    parsed=urlsplit(url)
    if parsed.scheme!='https' or not any((parsed.hostname or '').endswith('.'+d)
        for d in ('bilibili.com','bilivideo.com','biliapi.net')):
        raise RuntimeError('上传节点不是B站HTTPS域名')
    headers={'X-Upos-Auth':bucket['auth'],'User-Agent':HEADERS['User-Agent']}
    initial=checked_response(http.post(url,params={'uploads':'','output':'json'},
        headers=headers,timeout=60),'初始化分块')
    upload_id=initial.get('upload_id')
    if not upload_id:raise RuntimeError('没有取得分块上传ID')
    chunk_size=int(bucket['chunk_size']);count=math.ceil(size/chunk_size);parts=[]
    if not 0<chunk_size<=64*1024**2:raise ValueError('上传分块大小无效')
    local=threading.local()
    def part(i):
        start=i*chunk_size
        with video.open('rb') as source:
            source.seek(start);chunk=source.read(chunk_size)
        params={'uploadId':upload_id,'chunks':count,'total':size,'chunk':i,
                'size':len(chunk),'partNumber':i+1,'start':start,'end':start+len(chunk)}
        if not hasattr(local,'http'):local.http=requests.Session() if http is requests else http
        # PUT of the same numbered chunk is idempotent; no edit is retried.
        for attempt in range(3):
            try:
                response=local.http.put(url,params=params,headers=headers,data=chunk,timeout=120)
                if response.status_code in (412,429):raise PlatformCooldown(f'上传节点限流: HTTP {response.status_code}')
                if not 200 <= response.status_code < 300:raise RuntimeError(f'上传分块: HTTP {response.status_code}')
                return {'partNumber':i+1,'eTag':'etag'},len(chunk)
            except PlatformCooldown:
                raise
            except (requests.RequestException,RuntimeError):
                if attempt==2:raise
                time.sleep(2*(attempt+1))
    done=0
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures=[pool.submit(part,i) for i in range(count)]
        try:
            for future in as_completed(futures):
                uploaded,length=future.result();parts.append(uploaded);done+=length;progress(done,size)
        except BaseException:
            for future in futures:future.cancel()
            raise
    parts.sort(key=lambda p:p['partNumber'])
    merged=checked_response(http.post(url,params={'name':video.name,'uploadId':upload_id,
        'biz_id':bucket['biz_id'],'output':'json','profile':'ugcupos/bup'},headers=headers,
        json={'parts':parts},timeout=60),'合并上传')
    if merged.get('OK')!=1:raise RuntimeError('上传合并未成功，保留本地成品')
    return {'filename':Path(bucket['upos_uri']).stem,'cid':int(bucket['biz_id'])}


def validate_target(before,target,*,for_edit=False):
    archive=before['archive']
    if archive['aid']!=target['aid'] or archive['bvid']!=target['bvid']:
        raise ValueError('线上稿件与明确绑定的目标不符')
    if archive.get('state')==-100:raise ValueError('目标稿件已删除')
    if for_edit and before.get('replace_check',{}).get('can_replace') is False:
        raise ValueError('平台当前不允许此稿件替换视频')
    if len(before['videos'])!=1:raise ValueError('只允许已绑定的单P稿件，禁止推测替换多P')


def same_media(before,uploaded):
    videos=before.get('videos',[])
    return len(videos)==1 and videos[0].get('filename')==uploaded['filename']


def preservation(before,body):
    a=before['archive']
    return {'title':a['title'],'desc':body,'cover':bfs(a.get('cover')),
            'cover43':bfs(a.get('cover43')),'tid':a['tid'],'tag':a['tag'],
            'in_season':before.get('in_season')}


def assert_preserved(after,expected):
    actual=preservation(after,after['archive']['desc'])
    # The creator endpoint sometimes truncates description previews to 250.
    if len(actual['desc'])==250 and expected['desc'].startswith(actual['desc']):
        actual['desc']=expected['desc']
    if actual!=expected:raise ValueError('回读资料与编辑前不同，需核查，禁止重复提交')


def replacement_payload(before,target,body,uploaded,*,uploaded_covers=None):
    validate_target(before,target,for_edit=True)
    payload=edit_payload(before,target['receipt'],body)
    if 'replacement_title' in target:
        title = target['replacement_title']
        if not isinstance(title, str) or not title.strip() or len(title) > 80:
            raise ValueError('新版投稿标题须为1至80字符')
        payload['title'] = title
    if uploaded_covers:
        if uploaded_covers.get('cover'):
            payload['cover'] = uploaded_covers['cover']
        if uploaded_covers.get('cover43'):
            payload['cover43'] = uploaded_covers['cover43']
    if (before['archive'].get('desc_v2') and
        ''.join(p.get('raw_text','') for p in before['archive']['desc_v2'])==body):
        payload['desc_v2']=before['archive']['desc_v2']
        payload['desc_format_id']=before['archive'].get('desc_format_id',9999)
    old=before['videos'][0]
    # Match biliup's Video payload: the platform resolves the registered UPOS
    # filename to its CID. Do not mix an old part CID with the new upload.
    payload['videos']=[{'filename':uploaded['filename'],
                        'title':old.get('title',''),'desc':old.get('desc','')}]
    return payload


def reconcile(directory,target,folder,record,*,http=requests):
    after=editor_view(target['aid'],session=http);validate_target(after,target)
    if not same_media(after,record['uploaded']):
        return record
    assert_preserved(after,record['preserved'])
    public=http.get('https://api.bilibili.com/x/web-interface/view',params={'bvid':target['bvid']},
                    cookies=bili_cookies(),headers=HEADERS,timeout=30)
    result=checked_response(public,'公开稿件回读')
    if result.get('code') in (-702,601):
        raise PlatformCooldown('公开稿件回读限流，暂停30分钟')
    data=result.get('data',{});pages=data.get('pages',[])
    if (result.get('code')!=0 or len(pages)!=1 or
            pages[0].get('cid')!=after['videos'][0]['cid'] or
            after['videos'][0].get('is_4k') is not True):
        record.update(status='accepted_pending_verification',editor_cid=after['videos'][0]['cid'])
    else:
        if data.get('desc')!=record['preserved']['desc']:
            raise ValueError('公开稿件完整简介尚未核验一致')
        if data.get('title')!=record['preserved']['title']:
            raise ValueError('公开稿件标题尚未核验一致')
        if abs(float(pages[0].get('duration',0))-record['duration'])>2:
            raise ValueError('线上视频时长与新版成品不一致')
        record.update(status='verified',verified_at=now(),cid=pages[0]['cid'],is_4k=True)
        receipt=copy.deepcopy(target['receipt']);receipt.update(
            video=record['video_identity']['path'],video_identity=record['video_identity'],
            replaced_at=now(),replacement_log=str((folder/'state.json').resolve()),
            previous_video_identity=target.get('previous_video_identity'),
            previous_cid=record['previous_cid'],cid=pages[0]['cid'],
            desc=record['preserved']['desc'],title=record['preserved']['title'])
        if record.get('cover_files'):
            receipt['cover'] = record['cover_files']['cover']
            receipt['cover43'] = record['cover_files']['cover43']
        # Keep the original BV/aid and original submission history.
        write_json(Path(directory)/'post/publish.json',receipt)
    write_json(folder/'online-after.json',after);write_json(folder/'state.json',record)
    return record


def replace(directory,target,folder,*,http=requests,with_covers=False):
    directory,folder=Path(directory),Path(folder);record=read_json(folder/'state.json')
    if record['status'] in ('submitting','accepted_pending_verification','verified'):
        return reconcile(directory,target,folder,record,http=http)
    if record['status'] not in ('uploaded','rejected_before_acceptance'):
        raise ValueError('替换前没有已完成的视频上传')
    if record.get('attempts',0)>=3:raise ValueError('替换提交已达3次，保留断点，不继续重试')
    if video_identity(directory)!=record['video_identity']:
        raise ValueError('暂存上传后本地成片版本已改变')
    before=editor_view(target['aid'],session=http);validate_target(before,target,for_edit=True)
    old_cid=target.get('previous_cid')
    if old_cid is None:
        baseline=read_json(folder/'online-before.json')
        old_cid=baseline['videos'][0]['cid']
    if before['videos'][0]['cid']!=old_cid:raise ValueError('线上视频已有其他修改，保留现状')
    page=read_json(directory/'post/bili_upload.json',{})
    if 'replacement_desc' in target:
        body=str(target['replacement_desc'])
    else:
        body=complete_body(before['archive']['desc'],[page.get('简介'),target['receipt'].get('desc'),public_description(target['bvid'])])
    uploaded_covers=None
    if with_covers or target.get('with_covers'):
        c16, c43 = Path(page.get('封面16:9') or ''), Path(page.get('封面4:3') or '')
        if not (c16.is_file() and c43.is_file()):
            raise ValueError('缺少本地新版16:9或4:3封面，禁止合并替换')
        uploaded_covers = dict(record.get('uploaded_covers') or {})
        cover_files = {'cover': str(c16), 'cover43': str(c43)}
        if record.get('cover_files') != cover_files:
            uploaded_covers = {}
        for key, path in (('cover', c16), ('cover43', c43)):
            if key not in uploaded_covers:
                uploaded_covers[key] = upload_cover(path)
        record['cover_files'] = cover_files
        record['uploaded_covers'] = uploaded_covers
    write_json(folder/'online-before-edit.json',before)
    record.update(status='submitting',submit_started_at=now(),previous_cid=old_cid,
                  preserved=preservation(before,body),attempts=record.get('attempts',0)+1)
    payload=replacement_payload(before,target,body,record['uploaded'],uploaded_covers=uploaded_covers)
    if 'replacement_title' in target:
        record['preserved']['title'] = payload['title']
    if uploaded_covers:
        record['preserved']['cover'] = bfs(uploaded_covers['cover'])
        record['preserved']['cover43'] = bfs(uploaded_covers['cover43'])
    write_json(folder/'state.json',record)
    response=http.post('https://member.bilibili.com/x/vu/web/edit',
        params={'csrf':bili_cookies()['bili_jct']},cookies=bili_cookies(),json=payload,
        headers=HEADERS,timeout=60)
    if response.status_code in (412,429):
        record.update(status='rejected_before_acceptance',http_status=response.status_code)
        write_json(folder/'state.json',record)
    result=checked_response(response,'替换视频提交')
    if result.get('code')!=0:
        record.update(status='rejected_before_acceptance',error_code=result.get('code'));write_json(folder/'state.json',record)
        if result.get('code') in (-702,601):raise PlatformCooldown('替换请求限流，暂停30分钟')
        raise RuntimeError(f"替换请求未接受，code={result.get('code')}")
    record.update(status='accepted_pending_verification',accepted_at=now(),response=result)
    write_json(folder/'state.json',record)
    return reconcile(directory,target,folder,record,http=http)


def run(targets_file,*,submit=False,watch=False,with_covers=False):
    targets_file=Path(targets_file);config=read_json(targets_file);base=targets_file.parent
    statefile=base/'replacement_status.json';targets=config['targets']
    if len({t['bvid'] for t in targets})!=len(targets):raise ValueError('目标BV重复')
    jobs=[]
    for target in targets:
        concert=Concert(target.get('concert') or config['concert'])
        directory=concert.song_dir(concert.item(target['song']))
        folder=base/concert.slug/target['song'] if 'concert' in target else base/target['song']
        folder.mkdir(parents=True,exist_ok=True)
        jobs.append((target,directory,folder))
    if len({directory.resolve() for _,directory,_ in jobs}) != len(jobs):
        raise ValueError('替换计划重复引用同一成片')
    if not submit:
        return {'targets':len(targets),'action':'stage current 4K media, then replace bound BV after all renders finish'}
    with locked(base/'replacement.lock'):
        while True:
            rows=[]
            for target,d,folder in jobs:
                p=folder/'state.json';record=read_json(p,{})
                if record.get('status')=='uploading':
                    # No archive edit is possible in this phase. A fresh CLI
                    # invocation may safely restage interrupted private bytes.
                    history=folder/'upload-attempts';history.mkdir(exist_ok=True)
                    write_json(history/(str(time.time_ns())+'.json'),record);record={}
                if not record:
                    manifest=read_json(d/'products/products.json',{})
                    previous=read_json(folder/'products__products.json',{})
                    if not products_ready(d,['bilibili']) or manifest.get('run_id')==previous.get('run_id'):
                        rows.append({'song':target['song'],'status':'waiting_for_render'});continue
                    video=next(v for v in manifest['items'] if v['platform']=='bilibili')
                    path=(d/'products'/video['file']).resolve();identity=video_identity(d,path)
                    if 'video_identity' in target and identity!=target['video_identity']:
                        raise ValueError(f"{target['song']} 已不再是指定的成片版本")
                    if 'expected_duration' in target:
                        probe = subprocess.check_output([
                            'ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                            '-of', 'csv=p=0', str(path)], text=True)
                        actual = float(probe.strip())
                        if not math.isfinite(actual) or abs(actual - target['expected_duration']) > .25:
                            raise ValueError(f"{target['song']} 新4K实测时长与修订切点不符")
                    _,errors=check_spec(path)
                    if errors:raise ValueError('; '.join(errors))
                    before=read_json(folder/'online-preflight.json') or editor_view(target['aid'])
                    validate_target(before,target,for_edit=True)
                    if target.get('previous_cid') is not None and before['videos'][0]['cid']!=target['previous_cid']:
                        raise ValueError('线上视频与预检绑定的原CID不同，禁止覆盖其他修改')
                    write_json(folder/'online-before.json',before)
                    record={'song':target['song'],'bvid':target['bvid'],'aid':target['aid'],
                            'video_identity':identity,'duration':video['duration'],'status':'uploading','started_at':now()}
                    write_json(p,record)
                    last=[0]
                    def progress(done,total):
                        if time.monotonic()-last[0]>30 or done==total:
                            print(target['song'],'暂存上传',round(done/total*100,1),'%',flush=True);last[0]=time.monotonic()
                    record['uploaded']=stage_upload(path,progress)
                    if video_identity(d,path)!=identity:
                        raise ValueError('上传期间成品发生变化，禁止替换线上视频')
                    record.update(status='uploaded',uploaded_at=now());write_json(p,record)
                    print(target['song'],'已暂存新版4K，等待全场制作完成',flush=True)
                if record['status']=='uploading':raise RuntimeError('上传中断；需明确恢复，未发送线上编辑')
                rows.append({'song':target['song'],'status':record['status']})
            write_json(statefile,{'updated_at':now(),'phase':'staging','songs':rows})
            if all(r['status']!='waiting_for_render' for r in rows):break
            for slug in {t.get('concert') or config['concert'] for t in targets}:
                production_batch = Path(config['production_batch']) if config.get('production_batch') else Concert(slug).dir/'workflow'
                result=read_json(production_batch/'workflow_result.json',{})
                if result.get('status')=='incomplete':raise RuntimeError('制作队列有失败项，暂存已保留，未批量替换线上')
            if not watch:return {'status':'waiting_for_render','songs':rows}
            time.sleep(30)
        while True:
            rows=[]
            edit_ready={'uploaded','rejected_before_acceptance'}
            # Submit untouched edits first, so a stalled read-back can't hold up
            # the rest of the batch. Already accepted edits can only be read back.
            ordered=sorted(jobs,key=lambda job: read_json(job[2]/'state.json')['status'] not in edit_ready)
            for target,d,folder in ordered:
                record=read_json(folder/'state.json')
                issue=None
                if record['status']!='verified':
                    editing=record['status'] in edit_ready
                    try:
                        record=paced(lambda: replace(d,target,folder,with_covers=with_covers)) if editing else replace(d,target,folder,with_covers=with_covers)
                        print(target['song'],target['bvid'],record['status'],flush=True)
                    except (requests.ConnectionError,requests.Timeout) as error:
                        if not watch or isinstance(error,requests.exceptions.SSLError):
                            raise
                        # If the edit request had started, the on-disk intent
                        # makes the next pass a read-back only.
                        record=read_json(folder/'state.json')
                        issue=redacted_error(error)
                        print(target['song'],'连接中断，保留状态',record['status'],issue,flush=True)
                    time.sleep(5)
                row={'song':target['song'],'bvid':target['bvid'],'status':record['status'],'cid':record.get('cid')}
                if issue:
                    row['error']=issue
                rows.append(row)
            done=all(r['status']=='verified' for r in rows)
            write_json(statefile,{'updated_at':now(),'phase':'complete' if done else 'verifying','songs':rows})
            if done or not watch:return {'status':'complete' if done else 'pending_verification','songs':rows}
            time.sleep(60)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('targets',type=Path)
    parser.add_argument('--submit',action='store_true');parser.add_argument('--watch',action='store_true')
    parser.add_argument('--with-covers',action='store_true',help='在同一次视频替换编辑中一并更新本地16:9和4:3封面')
    args=parser.parse_args()
    if not args.submit:
        print(run(args.targets,with_covers=args.with_covers),flush=True)
        return
    cooldown_path=args.targets.parent/'cooldown.json'
    while True:
        cooldown=read_json(cooldown_path,{})
        while time.time()<cooldown.get('until',0):
            time.sleep(min(30,cooldown['until']-time.time()))
        try:
            print(run(args.targets,submit=args.submit,watch=args.watch,with_covers=args.with_covers),flush=True);break
        except Exception as error:
            limited=isinstance(error,PlatformCooldown) or (isinstance(error,requests.HTTPError)
                and error.response is not None and error.response.status_code in (412,429)) or (
                isinstance(error,ValueError) and str(error).startswith(
                    ('稿件编辑信息查询失败 -702','公开简介查询失败 -702')))
            if args.watch and limited:
                until=time.time()+1800
                write_json(cooldown_path,{'until':until,'started_at':now(),'reason':redacted_error(error)})
                print('平台请求已停止，冷却30分钟；仅明确未接受的提交可在冷却后接续。',flush=True)
                continue
            if args.watch and isinstance(error, (requests.ConnectionError, requests.Timeout)):
                print('网络中断，60秒后从已有回执继续；已发送的编辑只回读。', flush=True)
                time.sleep(60)
                continue
            raise SystemExit(redacted_error(error)) from None


if __name__=='__main__':main()
