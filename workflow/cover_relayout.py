"""Plan/reflow existing covers. Dispatch belongs exclusively to live.pipeline."""
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from PIL import Image

from workflow.live.paths import CONCERTS, ROOT, Concert, read_json, write_json
from workflow.posting_cover import active_cover_set
from workflow.reviewed_cover import digest, stage
from workflow.templates import (COVER_COPY_VERSION, COVER_CREDIT_LAYOUT_VERSION,
                                BILI_COVER_SIZES as COVER_SIZES, relayout_cover_text)
from workflow.runtime import locked


def active_source(concert, item):
    ai = concert.song_dir(item)/'covers/ai'
    files = active_cover_set(concert.song_dir(item))
    if not files:
        raise ValueError('缺少完整四版现有封面')
    variants = read_json(ai/'variants.json', [])
    master_file = next(v['master'] for v in variants if v['platform']=='bili-ai'
                       and v['ratio']=='16x9' and (ai/v['file']).resolve()==files['bili-ai','16x9'])
    masters = read_json(ai/'masters.json', [])
    master = next(m for m in masters if m['file']==master_file)
    if masters[0]['file'] != master_file:
        raise ValueError('首选母图尚无完整四版，保留正在进行的人工修订')
    if not (ai/master_file).is_file():
        raise ValueError('AI母图缺失')
    if master.get('artwork_method') != 'source_with_ai' and (master.get('postprocess') or (
            'fibo' not in str(master.get('model', '')).lower() and master.get('artwork_method') != 'full_ai')):
        raise ValueError('现有母图尚未确认是完整AI母图')
    if master.get('source_time') is None:
        raise ValueError('母图缺少原片时间码')
    reference = ai/master.get('reference','__missing__')
    if not reference.is_file():
        raise ValueError('缺少原生图参考')
    provenance = {'reference_sha256': digest(reference)}
    framing = ai/'framing.json'
    provenance['framing_sha256'] = digest(framing) if framing.exists() else None
    song = read_json(concert.song_dir(item)/'song.json', {})
    provenance['manual_copy'] = {k:song.get(k) for k in ('cover_title','cover_subtitle','cover_artist')}
    provenance['exports'] = {platform+'-'+ratio:digest(path) for (platform,ratio),path in files.items()}
    return ai, master, dict(master=master_file, sha256=digest(ai/master_file),
                            review_hash=master.get('review_hash'), **provenance)


def stage_index(only=None):
    result = {}
    if only is not None:
        for slug, name in only:
            directory = Concert(slug).song_dir({'name': name})
            for folder, pattern in ((ROOT/'work/fibo-batch'/slug/name, '*/attempt-*/cover-*/stage.json'),
                                    (directory/'workflow/covers', '**/stage.json')):
                for path in folder.glob(pattern):
                    result[digest(path)] = path
        return result
    patterns = ('work/*/*/stage/stage.json',
                'work/fibo-batch/*/*/*/attempt-*/cover-*/stage.json',
                'posts/*/*/workflow/covers/**/stage.json')
    for pattern in patterns:
        for path in ROOT.glob(pattern):
            result[digest(path)] = path
    return result


def preserved_framing(concert, item, ai, master, index):
    """Reuse reviewed crop geometry, or translate the legacy ImageOps.fit windows."""
    if master.get('review_hash'):
        path = index.get(master['review_hash'])
        if not path:
            raise ValueError('找不到当前审核版本的取景记录，不能猜测裁切')
        record = read_json(path)
        if record['master']['file'] != master['file']:
            raise ValueError('取景记录与母图不一致')
        return record['framing']
    old = read_json(ai/'framing.json', {}).get(master['file'], {})
    framing = dict(focus=[.5,.34], zoom=1, crop_boxes_by_ratio={})
    with Image.open(ai/master['file']) as image:
        w,h = image.size
    outer = old.get('crop_box', [0,0,1,1])
    for ratio in ('16x9','4x3','3x4'):
        portrait = old.get('reviewed_portrait') if ratio=='3x4' else None
        if portrait:
            framing.update(portrait)
            continue
        rw,rh = map(int,ratio.split('x'));aspect=rw/rh
        left,top,right,bottom = outer
        bw,bh = (right-left)*w,(bottom-top)*h
        cw,ch = min(bw,bh*aspect),min(bh,bw/aspect)
        x,y = left*w+(bw-cw)*old.get(ratio,.5),top*h+(bh-ch)*.5
        framing['crop_boxes_by_ratio'][ratio] = [x/w,y/h,(x+cw)/w,(y+ch)/h]
    return framing


def structured_copy(row):
    copy = dict(version=COVER_COPY_VERSION, artists=row['names'], nickname=row.get('nickname',''),
                event_short=row.get('event_short') or '',
                event_in_title='超级碗' in row['title'] or '超级碗' in row.get('event',''))
    if row.get('status')=='队歌文案单列':
        copy['team']='拜仁' if row['name'].startswith('bayern_') else '阿森纳'
    text=relayout_cover_text(copy)
    if text != row['proposed_subtitle']:
        raise ValueError('结构化文案与盘点候选不一致')
    return copy


def prepare(batch, inventory, *, only_inventory=False):
    """Produce data only; preserve an existing run's immutable task plan."""
    batch=Path(batch).resolve()
    if (batch/'queue.json').exists():
        raise ValueError('批次已存在，请续跑或使用新的批次目录')
    rows=read_json(inventory)
    if not isinstance(rows,list):
        raise ValueError('需要逐曲文案盘点JSON列表')
    copy_rows={(r['slug'],r['name']):r for r in rows}
    index=stage_index(copy_rows if only_inventory else None);seen=set();jobs={};blocked=[];all_rows=[]
    slugs = ({slug for slug, _ in copy_rows} if only_inventory else
             {path.parent.name for path in CONCERTS.glob('*/concert.json')})
    for slug in sorted(slugs):
        c=Concert(slug)
        if c.load('info').get('selection_only'):continue
        for item in c.song_items():
            if item.get('review_hidden'):continue
            row=copy_rows.get((c.slug,item['name']))
            if only_inventory and row is None:
                continue
            physical=str(c.song_dir(item).resolve())
            if physical in seen:continue
            seen.add(physical);key=c.slug+'/'+item['name']
            entry=dict(concert=c.slug,song=item['name'],title=item.get('display_title') or item['title'])
            try:
                if not row or row.get('status')!='可先试排':
                    raise ValueError((row or {}).get('status','新增曲目缺少文案盘点'))
                copy=structured_copy(row);ai,master,source=active_source(c,item)
                copy['replaced_manual_subtitle'] = source['manual_copy']['cover_subtitle']
                framing=preserved_framing(c,item,ai,master,index)
                jobs[key]=dict(source=source,copy=copy,framing=framing)
                entry.update(status='ready_to_stage',subtitle=relayout_cover_text(copy))
            except (ValueError,KeyError,StopIteration,OSError) as error:
                entry.update(status='blocked',reason=str(error));blocked.append(entry)
            all_rows.append(entry)
    projects=defaultdict(list)
    for key in jobs:
        slug,name=key.split('/',1);projects[slug].append(name)
    batch.mkdir(parents=True,exist_ok=True)
    plan=batch/'cover-relayout.json'
    write_json(plan,dict(layout_version=COVER_CREDIT_LAYOUT_VERSION,jobs=jobs))
    write_json(batch/'queue.json',dict(projects=[dict(concert=s,songs=n) for s,n in projects.items()],
        options=dict(relayout_covers=True,cover_relayout_plan=str(plan),remote=''),
        blocked_jobs={r['concert']+'/'+r['song']:r['reason'] for r in blocked}))
    summary=dict(total=len(all_rows),ready=len(jobs),blocked=len(blocked),
                 formats_per_video=len(COVER_SIZES),total_images=len(all_rows)*len(COVER_SIZES),ready_images=len(jobs)*len(COVER_SIZES),
                 blocked_reasons=dict(Counter(r['reason'] for r in blocked)),
                 mode='reuse_ai_master_relayout_only',batch=str(batch))
    write_json(batch/'inventory.json',all_rows);write_json(batch/'summary.json',summary)
    return summary


def finish_stage(concert,item,folder,options):
    from workflow.covers import release_reviewed
    key=concert.slug+'/'+item['name'];manifest=folder/'stage.json';staged=read_json(manifest)
    if any(digest(Path(p))!=sha for p,sha in staged['files'].items()):
        raise ValueError('试排文件已改变，原审核不可复用')
    approval = read_json(folder/'credit-review.json', {})
    if approval.get('method') == 'locked_master_crop_and_credit_template':
        approval = {}  # Historical geometry-only checks cannot attest to lip clearance.
    if options.get('auto_review'):
        from workflow.templates import cover_credit_font_size
        spec = read_json(Path(options['cover_relayout_plan']))['jobs'][key]
        if (digest(folder/'art.png') != spec['source']['sha256']
                or staged['framing'] != spec['framing'] or staged['master'].get('cover_copy') != spec['copy']):
            raise ValueError('试排与锁定母图、取景或署名不一致')
        variants = staged['variants']
        if len(variants) != len(COVER_SIZES) or {(v['platform'], v['ratio']) for v in variants} != set(COVER_SIZES):
            raise ValueError('缺少锁定的四种输出')
        for variant in variants:
            size = COVER_SIZES[variant['platform'], variant['ratio']]
            position = variant['credit_position']
            target = cover_credit_font_size(*size)
            if (tuple(variant['dimensions']) != tuple(size) or
                    position.get('target_subtitle_font') != target or
                    not 0 < position.get('subtitle_font', 0) <= target):
                raise ValueError('署名字号或画布尺寸不符合封面规范')
        from workflow.cover_visual_review import review
        approval = review(folder)
        write_json(folder/'credit-review.json', approval)
    if release_reviewed(folder,{key:approval},options.get('url') or 'http://127.0.0.1:8160'):
        return dict(status='ready',mode='relayout',stage=str(folder))
    return dict(status='waiting_for_review',mode='relayout',stage=str(folder),
                reason=approval.get('status','awaiting_visual_review'))


def update_active_credit(concert, item, credit, options, *, already_locked=False):
    """Restage an existing release with its approved artwork and framing."""
    ai, master, source = active_source(concert, item)
    roots = [ROOT/'work/fibo-batch'/concert.slug/item['name'],
             concert.song_dir(item)/'workflow/covers']
    index = {digest(p): p for root in roots for p in root.rglob('stage.json')}
    if master.get('review_hash') and master['review_hash'] not in index:
        index = stage_index()
    framing = preserved_framing(concert, item, ai, master, index)
    spec = dict(source=source, copy=credit, framing=framing)
    folder = concert.song_dir(item)/'workflow/covers'
    folder.mkdir(parents=True, exist_ok=True)
    token = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:20]
    path = folder / ('credit-plan-' + token + '.json')
    write_json(path, dict(layout_version=COVER_CREDIT_LAYOUT_VERSION,
                          jobs={concert.slug+'/'+item['name']: spec}))
    return run_one(concert, item, {**options, 'cover_relayout_plan': str(path)}, already_locked=already_locked)


def run_one(concert,item,options, *, already_locked=False):
    """One covers-stage task, already under the standard worker's HostPool slot."""
    plan_path=Path(options['cover_relayout_plan']);plan=read_json(plan_path)
    if plan['layout_version'] != COVER_CREDIT_LAYOUT_VERSION:
        raise ValueError('排版规则已变，请建立新批次重新试排')
    key=concert.slug+'/'+item['name'];spec=plan['jobs'][key]
    if spec['copy'].get('version') != COVER_COPY_VERSION:
        raise ValueError('文案规则版本已变，请建立新批次')
    relayout_cover_text(spec['copy'])
    token=hashlib.sha256(json.dumps(spec,sort_keys=True,ensure_ascii=False).encode()+
                         (COVER_CREDIT_LAYOUT_VERSION+'-bili').encode()).hexdigest()[:20]
    folder=concert.song_dir(item)/'workflow/covers/relayout'/token
    ai=concert.song_dir(item)/'covers/ai'
    from contextlib import nullcontext
    with nullcontext() if already_locked else locked(ai/'.generation.lock'):
        current=read_json(ai/'masters.json',[])
        current=current[0] if current else {}
        manifest=folder/'stage.json'
        if manifest.exists() and current.get('review_hash')==digest(manifest):
            staged=read_json(manifest)
            files=active_cover_set(concert.song_dir(item))
            song=read_json(concert.song_dir(item)/'song.json',{})
            manual={k:song.get(k) for k in ('cover_title','cover_subtitle','cover_artist')}
            if (manual!=spec['source']['manual_copy'] or digest(ai/current['file'])!=spec['source']['sha256']
                    or any(digest(path)!=staged['files'].get(str((folder/(platform+'-'+ratio+'.jpg')).resolve()))
                           for (platform,ratio),path in files.items() if (platform,ratio) in COVER_SIZES) or not set(COVER_SIZES)<=files.keys()):
                raise ValueError('已发布封面或文案已被手工修改，不能用旧批次覆盖')
            return dict(finish_stage(concert,item,folder,options),reused=True)
        _,master,source=active_source(concert,item)
        expected_source = {k:v for k,v in spec['source'].items()
                           if k not in ('original_file','original_frame_sha256')}
        if source != expected_source:
            raise ValueError('母图或活动封面已变化，保留现有封面并要求重新盘点')
        if not manifest.exists():
            folder.mkdir(parents=True,exist_ok=True)
            reference=ai/master.get('reference','__missing__')
            if not reference.is_file():raise ValueError('原生图参考缺失，不能用成品代替')
            request=dict(slug=concert.slug,name=item['name'],mode='relayout',art=str(ai/master['file']),
                input=str(reference),credit_only=True,source_time=master['source_time'],
                metadata=master,framing=spec['framing'],copy=spec['copy'],reuse_master_bytes=True,
                expected_active_review_hash=source['review_hash'])
            write_json(folder/'request.json',request);stage(folder/'request.json',folder)
        return finish_stage(concert,item,folder,options)
