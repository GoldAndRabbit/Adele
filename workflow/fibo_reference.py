"""Select a new song-local reference after a rejected FIBO composition."""
import io
from pathlib import Path
import shutil

from PIL import Image, ImageDraw
from workflow.fibo_library import sample
from workflow.llm import vision_json
from workflow.live.paths import ROOT, read_json, write_json


def reselect(concert, item, *, excluded_times=()):
    path = concert.dir/'fibo-cover-plan.json'
    plans = read_json(path, {})
    previous = plans.get(item['name'], {})
    if any(previous.get(k) for k in ('reference_lock', 'group_review', 'solo_review')):
        raise ValueError('Preserve the explicitly reviewed reference; manual repair required')
    # Twelve coarse frames can miss the lead between dance shots. Rejected
    # songs get the two-second source scan before another inference is spent.
    from workflow.fibo_dense_samples import refine
    refine(concert, item)
    base = ROOT/'work/fibo-batch'/concert.slug
    folder = base/'selection'/item['name']
    # Explicit replacement exclusions survive retries, even after the plan has
    # advanced to a rejected candidate and no longer points at the old release.
    excluded = list(excluded_times)
    if previous.get('source_time') is not None:
        excluded.append(previous['source_time'])
    defects = []
    for manifest in (base/item['name']).glob('*/attempt-*/cover-review/stage.json'):
        review = read_json(manifest.parent/'visual-review.json', {})
        if review.get('status') == 'rejected':
            excluded.append(read_json(manifest)['source_time'])
            defects.extend((review.get('result') or {}).get('defects') or [])
    from workflow.sources import ensure_selection
    start, end = ensure_selection(concert, item)["slice"]
    choices = [(i,Path(p),at) for i,(p,at) in enumerate(read_json(folder/'times.json'))
               if start <= at < end and not any(abs(at-t)<.05 for t in excluded)]
    if not choices:
        raise ValueError('No untried original reference remains')
    images = []
    for i,p,at in choices:
        with Image.open(p) as raster:
            raster = raster.convert('RGB');raster.thumbnail((960,540))
            stream = io.BytesIO();raster.save(stream,format='JPEG',quality=94)
        images.append((f'index={i}, source_time={at}',stream.getvalue()))
    criteria = (
        f'主艺人是{item.get("artist") or concert.load("info").get("artist")}，曲目{item["title"]}。'
        '选择主唱正面或自然侧脸、表情自然；主唱造型或演出动作突出时可选自然闭眼、话筒不挡双眼鼻子、双手姿态清楚的镜头。'
        '优先选择动作完整、重心自然、眼神与表情协调的瞬间；避开转身或甩头的过渡帧、尴尬半眨眼和失焦的凝视。'
        '优先考虑舞台构图、光色层次、服装轮廓和动作。主唱可辨的半身、全身和群舞队形都可优先；不同景别按缩略图表现比较。避免主唱无法辨认、表情失控、模糊及纯观众镜头。'
        '此曲先前的油画版本未通过，所以应选择能清楚表达真实背景和人物的新镜头，避免大片不明暗部。'
        '若先前问题涉及烟、话筒、道具或手指，优先选择这些细节不遮挡脸且易忠实还原的新原帧；'
        '可以选择双手本就不入画的清晰正面近景，两种横版裁切都要保留原帧显著的动作或道具。'
        + ('此前复核明确指出：' + '；'.join(dict.fromkeys(defects[-6:])) if defects else '') +
        '检查B站16:9和4:3裁切可保留主唱。')
    # Compare the entire shortlist before inspecting individual originals.
    # A passing frame in the first group can still be much weaker than a later one.
    sheets = []
    for offset in range(0, len(images), 8):
        group = images[offset:offset + 8]
        sheet = Image.new("RGB", (960, 154 * ((len(group) + 2) // 3)), "#191c24")
        draw = ImageDraw.Draw(sheet)
        for j, (_, data) in enumerate(group):
            with Image.open(io.BytesIO(data)) as frame:
                frame.thumbnail((318, 132))
                x, y = j % 3 * 320, j // 3 * 154
                sheet.paste(frame, (x, y))
                draw.text((x + 3, y + 133), str(choices[offset + j][0]), fill="white")
        stream = io.BytesIO()
        sheet.save(stream, format="JPEG", quality=92)
        ids = ', '.join(str(row[0]) for row in choices[offset:offset + len(group)])
        sheets.append((f"本张原片拼图编号，按从左到右、从上到下排列：{ids}", stream.getvalue()))
    ranking = vision_json('你负责为演唱会封面初筛原片候选，输出一个JSON对象。',
                          criteria + '比较所有拼图，选最多三个最佳候选。唯一输出格式为 {"ranked":[3,12,7]}，'
                          '数组填写按优先级排列的实际候选编号，示例数字不代表答案。没有合适帧时数组留空。'
                          '以缩略图看清主唱表情为准，侧脸遇到帽檐或伴舞遮住五官时淘汰。', sheets,
                          label='全曲封面候选比较')
    by_index = {row[0]: image for row, image in zip(choices, images)}
    ranked = ranking.get('ranked')
    if not isinstance(ranked, list):
        raise ValueError('No usable reference chosen: missing candidate ranking')
    indexes = [i for i in ranked if type(i) is int and i in by_index]
    finalists = list(dict.fromkeys(indexes))[:3]
    if not finalists:
        raise ValueError('No usable reference chosen: no valid candidate in ranking')
    result = vision_json('你负责复核演唱会封面的入围原片，最多选一帧，输出一个JSON对象。',
                         criteria + '输出 {"index":候选编号或null,"scene_note":"仅描述可见事实的英文短句",'
                         '"lead_x":主唱脸中心横坐标0至1,"reason":"选择理由"}；没有合适帧则index=null。',
                         [by_index[i] for i in finalists], label='封面入围原帧复核')
    if type(result.get('index')) is not int or result['index'] not in finalists:
        raise ValueError('No usable reference chosen: '+str(result.get('reason') or 'candidate not in finalists'))
    selected = next((row for row in choices if type(result.get('index')) is int and row[0]==result['index']),None)
    if not selected or not result.get('scene_note') or not isinstance(result.get('lead_x'),(float,int)):
        raise ValueError('No usable reference chosen: '+str(result.get('reason')))
    index,source,at = selected
    x = result['lead_x']
    if not 0<=x<=1:
        raise ValueError('Invalid lead position')
    directory = concert.song_dir(item)/'covers/ai'
    ref = directory/'references'/f'performance-{at:.3f}.jpg'
    ref.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,ref)
    policy = read_json(concert.dir/'vertical_source.json')['songs'][item['name']]
    spec = dict(previous,reference=str(ref.relative_to(directory)),original_reference=str(ref.relative_to(directory)),
                source_time=at,source=policy['source'],source_range=policy['slice'],scene_note=result['scene_note'],
                review_framing=dict(focus=[x,.34],portrait_focus=[x,.34],zoom=1,brand_scale=.7),
                selection_result=result)
    spec.pop('eye_review',None)
    spec['prompt_override']='Apply a delicate luminous oil-paint glaze to this exact photograph. '+result['scene_note']+' Keep the source anatomy immutable. Preserve exact facial proportions, smooth natural skin, eyelids, expression and visible hand shapes with very fine restrained brushwork. Preserve motion blur instead of inventing fingers or facial detail. Use broader oil brushwork only on clothing and stage surfaces. Preserve the original people, poses and stage objects at their exact positions, and the actual lighting and background. Leave empty, dark, hazy or blurred regions empty, dark, hazy or blurred. Do not invent people, musicians, instruments, faces or scenery. Remove all lettering and broadcast graphics. Full-bleed unlettered oil painting.'
    if concert.slug=='chappell_lolla_brasil_2026':spec['logo_boxes']=[[0,.015,.14,.23],[.69,.015,1,.15]]
    elif concert.slug=='gaga_coachella_2025':spec['logo_boxes']=[[0,.91,.3,1]]
    spec.pop('face_reference',None)
    from workflow.fibo_identity import add_identity_detail
    spec=add_identity_detail(concert,item,spec)
    from workflow.runtime import locked
    with locked(concert.dir/'.reference-plan.lock', blocking=True):
        # Other songs can finish vision selection while this request waits.
        # Merge against the latest plan instead of overwriting their entries.
        plans = read_json(path, {})
        plans[item['name']] = spec
        write_json(path,plans)
    write_json(folder/'reselection.json',dict(result,source_time=at,excluded=excluded))
    return spec
