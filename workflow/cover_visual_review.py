"""Compare a FIBO master and all four crops with the exact source before release."""
from datetime import datetime
import io
from pathlib import Path

from PIL import Image
from workflow.llm import vision_json
from workflow.live.package import compact_cover_title
from workflow.live.paths import Concert, read_json, write_json
from workflow.reviewed_cover import digest
from workflow.templates import relayout_cover_text

CHECKS = ('performer_identity', 'same_people_and_objects', 'natural_face_and_hands',
          'no_source_lettering', 'four_crops_keep_lead', 'titles_and_brand_clear')
REVIEW_POLICY = 'bili-source-pose-v11-measured-layout'


def accepted(result):
    """An omitted check or ambiguous response never grants release permission."""
    return (result.get('pass') is True and result.get('defects') == []
            and all(result.get('checks', {}).get(key) is True for key in CHECKS))


def needs_clarification(result):
    """Conflicting verdict/checks require another look, never auto-approval."""
    checks = result.get('checks', {})
    return ((result.get('pass') is True and not accepted(result))
            or (result.get('pass') is False and result.get('defects') == []
                and all(checks.get(key) is True for key in CHECKS)))


def review(directory):
    manifest = directory/'stage.json'
    version = digest(manifest)
    previous = read_json(directory/'visual-review.json', {})
    if (previous.get('review_hash') == version and previous.get('review_policy') == REVIEW_POLICY
            and not needs_clarification(previous.get('result', {}))):
        return previous
    staged = read_json(manifest)
    concert = Concert(staged['slug'])
    item = concert.item(staged['name'])
    copy = staged['master'].get('cover_copy')
    title_text = compact_cover_title(concert, item)
    subtitle_text = relayout_cover_text(copy) if copy else ''
    credit_bounds = []
    for variant in staged['variants']:
        placement = variant.get('credit_position') or {}
        if placement.get('ink_bottom_px') is not None:
            credit_bounds.append(f"{variant['ratio']} 版：字块含描边与投影下沿 y={placement['ink_bottom_px']} px，"
                                 f"底部安全区始于 y={placement['safe_bottom_px']} px")
    inputs = [('Original source, authoritative', Path(staged['raw'] or staged['input'])),
              ('Generated oil painting', directory/'art.png')]
    inputs += [(v['platform']+' '+v['ratio'], directory/(v['platform']+'-'+v['ratio']+'.jpg'))
               for v in staged['variants'] if v['platform']=='bili-ai']
    images = []
    for label, path in inputs:
        with Image.open(path) as image:
            image = image.convert('RGB');image.thumbnail((1600, 1600))
            stream = io.BytesIO();image.save(stream, format='JPEG', quality=94)
        images.append((label, stream.getvalue()))
    system = '你是演唱会封面的视觉质检员。基于原片逐项找有证据的交付问题；仅输出JSON。不能把正常油画笔触、舞台妆容、服装尖刺、道具或演唱表情误判成人体畸形。'
    context = ''
    source_kind = staged['master'].get('source_cover_kind')
    if source_kind == 'artwork':
        context = ('本条为纯音频或视觉版。原片里的正式静态画面是封面主体，画面中没有主唱镜头。'
                   '涉及主唱的检查项改按主体图案是否保留、是否增画原片没有的人物和文字、是否被裁掉或被新标题遮挡判定。'
                   '正式封面图案自带的文字或画内说明属于原片设计，保留这些文字，转播台标或平台播放界面仍不应出现。'
                   '原图本来是暗色背景时如实区分，不得把天然暗色判为人为底板。')
    elif source_kind == 'mv_scene':
        context = ('本条用已核实的官方MV叙事镜头，人物以该画面中的角色为准，不把演员误认成现场演唱者。'
                   '身份、姿态、画面保真与裁切检查继续按原帧中的主体和物件逐项核验。')
    prompt = (
        f'已由原片来源确认：这是{item.get("artist") or concert.load("info").get("artist")}演唱《{item["title"]}》的实际画面。'
        f'已确认排字第一行是「{title_text}」，第二行是「{subtitle_text}」。串烧简称、演出简称按这份定稿核对。'
        + context +
        '不要凭造型猜成另一个名人；身份项比较AI与原片是不是同一表演者，不推翻原片来源资料。'
        '原片是唯一事实依据。检查主唱、眼睛、双手、姿态、人数、乐器与舞台。'
        '特别检查暗处或模糊背景被画成原片没有的清晰人脸、乐手、伴舞或乐器；有一处就拒绝。'
        '不得新增眼镜；不得保留原片的转播文字或台标；我们后期添加的歌曲标题、演出说明、左上朝阳Adele及4K徽章应保留且完整。'
        '左上「朝阳Adele」是投稿账号标识，不是艺人姓名。核验表演者身份只比较画面中的人与原片人物。'
        '只检查所附B站横版。造型或动作突出、表情自然且与原帧一致时允许闭眼；AI把原片睁眼画成闭眼、眼部变形或尴尬半眨眼须指出。所有交付图均须看清主唱，文字不能遮眼口，不能有截断标题、裁掉主角或错误新增人物。'
        '署名字号独立于歌名；不能因为长歌名换行就机械要求文字全部下移。'
        '分别检查B站16:9与4:3最终图。歌名、署名、描边和可见阴影都要与主唱嘴唇、嘴边话筒留出可见空隙；即使只有一行字，贴住嘴唇或话筒也须退回。逐图检查文字是否遮挡本次演出的关键手势、动作；有证据的遮挡归入titles_and_brand_clear。'
        '画面最底部15%是播放量、弹幕和时长的安全区，标题、署名、描边及可见阴影均不得侵入。'
        + ('排版程序已按原分辨率量出文字边界：' + '；'.join(credit_bounds) +
           '。这一项以量得的像素位置为准，其他遮挡、文字内容及图像问题仍请逐图检查。' if credit_bounds else '') +
        '两种封面都须由原画满版铺满。画面因人为加底板或补边而在任一边缘出现纯色条带，归入titles_and_brand_clear失败。原画中的自然暗场可保留。'
        '无法靠安全下移解决的遮挡应退回调整取景或排版，不能继续把文字往底部推。'
        '这是油画风格封面，允许可见笔触、纹理、抽象小细节和色彩明暗变化，不要求照片级皮肤或牙齿。'
        '自然演唱时张嘴、舞台表情、长指甲、尖刺手套、骷髅道具属于原片事实，不能当作额外手指或怪物。'
        '仍须逐一比较头部角度、凝视方向、手腕位置、手掌朝向和指尖姿态。把伸展手指改成卷曲、把向外伸的手移到裙上、仰头改成正面，均为真实姿态错误，必须拒绝。'
        '原片被袖口、手套、道具或暗光遮挡的手部不能补成清晰裸手；不能以自然补全或风格化为理由通过这些改变。'
        '五官/双手项仅对有明确对比证据的结构性错误判false，例如多出眼睛、明显错位的鼻口、完全错误手势、原片没有的额外手指；不能只笼统说油画模糊/笔触夸张。'
        '文字可以覆盖服装和躯干；主唱眼睛、嘴巴及核心脸部不可遮挡。被裁掉的边缘伴舞或观众无需完整保留。'
        '拒绝时在每条defect中写清图名、具体位置、原片对应位置与实际差别；仅有猜测不能写成已证实缺陷。'
        'checks里每项均为true表示符合要求，false表示存在问题。特别是no_source_lettering=true表示母图没有残留原片文字或台标；'
        '不要因为原片本来没有文字就写false。总pass必须与各项检查和defects一致。'
        '返回 {"pass":布尔,"checks":{'+','.join('"'+k+'":布尔' for k in CHECKS)+'},'
        '"defects":[具体问题],"reason":"逐项核对结论"}。缺少证据或拿不准时pass=false。')
    result = vision_json(system, prompt, images, label='封面发布前复核')
    if needs_clarification(result):
        import json
        result = vision_json(system, prompt + '\n上一份结果内部矛盾，请重新逐图核对并返回一致的结果；'
            '不能因格式矛盾直接通过，也不用重画图片。上一结果：' + json.dumps(result, ensure_ascii=False),
            images, label='封面复核字段澄清')
    if digest(manifest) != version:
        raise ValueError('Cover changed during visual review')
    record = dict(status='approved' if accepted(result) else 'rejected', review_hash=version,
                  review_policy=REVIEW_POLICY,
                  reviewed_at=datetime.now().astimezone().isoformat(), stage=str(directory),
                  method='vision_model_source_and_four_crops', result=result)
    write_json(directory/'visual-review.json', record)
    return record
