"""Select a new song-local reference after a rejected FIBO composition."""
import io
from pathlib import Path
import re
import shutil

from PIL import Image, ImageDraw
from workflow.cover_eye_review import inspect_eyes
from workflow.fibo_library import sample
from workflow.llm import vision_json
from workflow.live.paths import ROOT, read_json, write_json

KNOWN_GROUPS = {
    'bts', 'hkt48', 'blackpink', 'akb48', 'ske48', 'nmb48', 'ngt48', 'stu48',
    'nogizaka46', 'sakurazaka46', 'hinatazaka46', 'twice', 'newjeans',
    'stray kids', 'seventeen', 'exo', 'aespa', 'ive', 'le sserafim', 'itzy',
    'red velvet', "girls' generation", 'snsd', 'bigbang', 'txt', 'enhypen',
    'nct', 'nct 127', 'nct dream', 'katseye', '(g)i-dle', 'babymonster', 'illit',
    'imagine dragons', 'one direction', 'coldplay', 'maroon 5', 'queen',
    'linkin park', 'daft punk', 'mumford & sons', 'onerepublic', 'disturbed',
    'twenty one pilots', 'the beatles', 'abba', 'fleetwood mac',
    'red hot chili peppers', 'green day', 'radiohead', 'nirvana', 'metallica',
    'arctic monkeys', 'the chainsmokers', 'fifth harmony', 'little mix',
    'backstreet boys', 'nsync', "destiny's child", 'jonas brothers', 'paramore',
    'fall out boy', 'my chemical romance', 'blink-182', 'u2', 'oasis', 'blur',
    'muse', 'foo fighters', 'ac/dc', "guns n' roses", 'bon jovi', 'aerosmith',
    'the rolling stones', 'pink floyd', 'led zeppelin',
}
_COLLAB_RE = re.compile(r'[&×、]|\b(?:feat\.?|ft\.?|with)\b', re.I)
_GROUP_ZH_RE = re.compile(r'(?:组合|乐队|乐团|女团|男团|少年团|少女时代)$')


def resolved_performer(concert, item):
    """Resolve the actual performing artist credit for this specific track."""
    directory = concert.song_dir(item)
    settings = read_json(concert.dir / 'vertical_preview.json', {})
    draft_song = read_json(directory / 'post_draft.json', {}).get('song') or {}
    song = read_json(directory / 'song.json', {})
    info = concert.load('info')
    info = info if isinstance(info, dict) else {}
    raw_en = (settings.get('cover_artist_en', {}).get(item['name'])
              or draft_song.get('artist') or song.get('artist')
              or item.get('artist') or info.get('artist') or '')
    raw_zh = (settings.get('cover_artist_zh', {}).get(item['name'])
              or draft_song.get('artist_zh') or song.get('artist_zh')
              or info.get('artist_zh') or '')
    en = raw_en.strip() if isinstance(raw_en, str) else ''
    zh = raw_zh.strip() if isinstance(raw_zh, str) else ''
    return en, zh


def is_group_act(concert, item):
    """Adaptively detect group/band/collaboration tracks while keeping member solos solo."""
    directory = concert.song_dir(item)
    song = read_json(directory / 'song.json', {})
    if song.get('solo_artist'):
        return False
    if song.get('is_group') or song.get('group_performance') or song.get('guests') or item.get('guests'):
        return True
    en, zh = resolved_performer(concert, item)
    if en.casefold() in KNOWN_GROUPS:
        return True
    if _COLLAB_RE.search(en):
        return True
    if zh and _GROUP_ZH_RE.search(zh):
        return True
    return False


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
    group_act = is_group_act(concert, item)
    performer_en, _ = resolved_performer(concert, item)
    performer = performer_en or item.get("artist") or concert.load("info").get("artist")
    face_counts = {}
    if group_act:
        for i, p, _at in choices:
            try:
                faces = [f for f in inspect_eyes(p) if f.get('width', 0) >= 0.025]
            except Exception:
                faces = []
            face_counts[i] = len(faces)
        multi = [row for row in choices if face_counts.get(row[0], 0) >= 2]
        if len(multi) >= 6:
            choices = multi
        elif multi:
            single = [row for row in choices if face_counts.get(row[0], 0) < 2]
            choices = multi + single
    images = []
    for i,p,at in choices:
        with Image.open(p) as raster:
            raster = raster.convert('RGB');raster.thumbnail((960,540))
            stream = io.BytesIO();raster.save(stream,format='JPEG',quality=94)
        extra = f', detected_faces={face_counts[i]}' if i in face_counts else ''
        images.append((f'index={i}, source_time={at}{extra}',stream.getvalue()))
    if group_act:
        criteria = (
            f'主艺人是组合/多人演出：{performer}，曲目{item["title"]}。'
            '本曲属于组合或多人同台，封面必须优先集中在多名成员（至少 2 人，优先 3 人及以上核心成员清晰同框）的舞台队形、群舞、合唱或多人互动镜头中挑选；'
            '不要求拍全全部成员，但只要候选中存在清晰的多人同框帧，严禁选择单人特写或单人近景。'
            '仅当整支视频确实没有任何可用的多人同框镜头时，才可退回单人镜头并在 reason 中说明。'
            '优先考虑队形层次、人物表情自然、舞台构图、光色层次和服装轮廓；避开转身或甩头的过渡帧、严重模糊、背影和纯观众镜头。'
            '此曲若先前油画版本未通过，应选择能清楚表达真实背景和人物的新镜头，避免大片不明暗部。'
            + ('此前复核明确指出：' + '；'.join(dict.fromkeys(defects[-6:])) if defects else '') +
            '检查B站16:9和4:3裁切可保留核心多人主体。')
    else:
        criteria = (
            f'主艺人是{performer}，曲目{item["title"]}。'
            '选择主唱正面或自然侧脸、表情自然；主唱造型或演出动作突出时可选自然闭眼、话筒不挡双眼鼻子、双手姿态清楚的镜头。'
            '优先选择动作完整、重心自然、眼神与表情协调的瞬间；避开转身或甩头的过渡帧、尴尬半眨眼和失焦的凝视。'
            '优先考虑舞台构图、光色层次、服装轮廓和动作。主唱可辨的半身、全身和群舞队形都可优先；不同景别按缩略图表现比较。组合可用核心成员可辨的完整队形。避开过渡、严重模糊和纯观众镜头。'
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
                          criteria + '比较所有拼图，按优先级选最多六个不同的候选，兼顾不同镜头与景别。唯一输出格式为 {"ranked":[3,12,7]}，'
                          '数组填写按优先级排列的实际候选编号，示例数字不代表答案。没有合适帧时数组留空。'
                          '以缩略图看清主唱表情为准，侧脸遇到帽檐或伴舞遮住五官时淘汰。', sheets,
                          label='全曲封面候选比较')
    by_index = {row[0]: image for row, image in zip(choices, images)}
    ranked = ranking.get('ranked')
    if not isinstance(ranked, list):
        raise ValueError('No usable reference chosen: missing candidate ranking')
    indexes = [i for i in ranked if type(i) is int and i in by_index]
    finalists = list(dict.fromkeys(indexes))[:6]
    if not finalists:
        raise ValueError('No usable reference chosen: no valid candidate in ranking')
    for start in range(0, len(finalists), 3):
        group = finalists[start:start + 3]
        result = vision_json('你负责复核演唱会封面的入围原片，最多选一帧，输出一个JSON对象。',
                             criteria + '输出 {"index":候选编号或null,"scene_note":"仅描述可见事实的英文短句",'
                             '"lead_x":主唱脸或主要成员队形中心的横坐标0至1,"reason":"选择理由"}；没有合适帧则index=null。',
                             [by_index[i] for i in group], label='封面入围原帧复核')
        if type(result.get('index')) is int and result['index'] in group:
            break
    else:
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
                review_framing=dict(focus=[x,.34],portrait_focus=[x,.34],zoom=1,brand_scale=.7,
                                    repair_credit_layout=previous.get('review_framing', {}).get('repair_credit_layout', False)),
                selection_result=result)
    if group_act:
        spec['group_selection'] = True
    else:
        spec.pop('group_selection', None)
    spec.pop('eye_review',None)
    spec['prompt_override']='Apply a delicate luminous oil-paint glaze to this exact photograph. '+result['scene_note']+' Keep the source anatomy immutable. Preserve exact facial proportions, smooth natural skin, eyelids, expression and visible hand shapes with very fine restrained brushwork. Preserve motion blur instead of inventing fingers or facial detail. Use broader oil brushwork only on clothing and stage surfaces. Preserve the original people, poses and stage objects at their exact positions, and the actual lighting and background. Leave empty, dark, hazy or blurred regions empty, dark, hazy or blurred. Do not invent people, musicians, instruments, faces or scenery. Remove all lettering and broadcast graphics. Full-bleed unlettered oil painting.'
    if concert.slug=='chappell_lolla_brasil_2026':spec['logo_boxes']=[[0,.015,.14,.23],[.69,.015,1,.15]]
    elif concert.slug=='gaga_coachella_2025':spec['logo_boxes']=[[0,.91,.3,1]]
    source_logos = read_json(concert.song_dir(item)/'song.json', {}).get('cover_logo_boxes')
    if source_logos:
        spec['logo_boxes'] = source_logos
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
