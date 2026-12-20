"""Rebase a refined preview on an approved source interval, keeping its translations."""
import shutil
from pathlib import Path

from workflow.live.paths import read_json, write_json
from workflow.song.reslice import trim_rows
from workflow.song.song_translation_workflow import build_outputs
from workflow.preview import enable_browser


def revise(concert, item, revision):
    directory = concert.song_dir(item)
    subs = directory / 'subs'
    old, new = revision['old'], revision['new']
    selected = read_json(concert.dir/'vertical_source.json')['songs'][item['name']]
    if selected['slice'] != new:
        raise ValueError('切点与当前原片选择不一致')
    root = directory/'reports'/('caption_revision_' + '_'.join(str(round(t*1000)) for t in old+new))
    root.mkdir(parents=True, exist_ok=True)
    done = root/'ready.json'
    if done.exists():
        return
    backup = root/'original'
    if not backup.exists():
        clip = (directory/'vertical/original-selected.mp4').resolve()
        if read_json(clip.parent/'source.json')['slice'] != old:
            raise ValueError('原有预览的时间基准不一致')
        temp = root/'original.pending'
        shutil.rmtree(temp, ignore_errors=True)
        shutil.copytree(subs, temp)
        temp.rename(backup)
    stage = root/'revised'
    stage.mkdir(exist_ok=True)
    (stage/'translation').mkdir(exist_ok=True)
    begin, end = [round((t-old[0])*1000) for t in new]
    offset = round(new[0]*1000)
    lead_ms = int(read_json(backup/'profile.json',{}).get('subtitle_lead_ms') if read_json(backup/'profile.json',{}).get('subtitle_lead_ms') is not None else 200)
    cues = [(max(0,c['start']-offset-lead_ms),min(end-begin,c['end']-offset-lead_ms),c) for c in revision['cues']]
    cues = [(a,b,c) for a,b,c in cues if b>a]
    def keep(a,b):
        return all(min(b,y)-max(a,x) < 0.5*(b-a) for x,y,_ in cues)
    result = read_json(backup/'translation/result.json')
    units = [u for u in trim_rows(result['units'],begin,end) if keep(u['start'],u['end'])]
    lines = [r for r in trim_rows(read_json(backup/'lines.json'),begin,end,'start_ms','end_ms') if keep(r['start_ms'],r['end_ms'])]
    for a,b,c in cues:
        zh = c['zh']
        units.append(dict(i=None,start=a,end=b,orig=c['text'],type='讲话' if c['speech'] else '歌词',
                          v1=zh,v2=zh,v2_final=zh,v3=zh,v3_final=zh))
        lines.append(dict(start_ms=a,end_ms=b,text=c['text'],lang='en',speech=c['speech'],verdict='calib',strategy='原片内嵌字幕'))
    units.sort(key=lambda u:u['start'])
    index = {str(u['i']):i for i,u in enumerate(units) if u['i'] is not None}
    for key in ('notes','final_notes'):
        if key in result:
            result[key] = {str(index[k]):v for k,v in result[key].items() if k in index}
    for i,u in enumerate(units):
        u['i']=i
    result['units']=units
    write_json(stage/'translation/result.json',result)
    write_json(stage/'lines.json',sorted(lines,key=lambda r:r['start_ms']))
    crowd = read_json(backup/'crowd.json')
    if crowd:
        crowd['segments']=trim_rows(crowd['segments'],begin/1000,end/1000,'s','e')
        write_json(stage/'crowd.json',crowd)
    build_outputs(directory,stage,interjections_only=True)
    enable_browser(concert,item)
    for file in stage.rglob('*'):
        if file.is_file():
            target = subs/file.relative_to(stage)
            pending = target.with_suffix(target.suffix+'.pending')
            shutil.copy2(file,pending)
            pending.replace(target)
    write_json(directory/'subtitle_source.json',dict(source=selected['source'],slice=new))
    write_json(done,dict(slice=new,units=len(units)))
