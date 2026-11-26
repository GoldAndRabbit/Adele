"""Expand difficult songs to a two-second source scan before choosing a cover."""
import argparse
import math
from pathlib import Path
import re
import subprocess

import numpy as np

from workflow.vertical_cover import cover_frame_filter
from PIL import Image, ImageDraw
from workflow.cover_eye_review import inspect_eyes
from workflow.fibo_library import BASE, sample
from workflow.live.paths import Concert, read_json, write_json


def diverse_candidates(rows, limit=48):
    """Cover the whole performance, then fill with visually distinct compositions."""
    if not rows:
        return []
    rows = sorted(rows, key=lambda row: row['source_time'])
    features = []
    for row in rows:
        with Image.open(row['file']) as image:
            thumb = image.convert('RGB').resize((12, 8), Image.Resampling.BOX)
            features.append(np.asarray(thumb, dtype=np.float32).flatten() / 255)
    features = np.stack(features)
    chosen = []
    remaining = np.ones(len(rows), dtype=bool)
    distance = np.full(len(rows), np.inf)
    quality = np.array([min(max(r['score'], 0), 3) / 3 for r in rows])
    # Start with a representative of each time window. Face quality only
    # breaks close ties; profiles and full-stage shots remain eligible.
    for group in np.array_split(np.arange(len(rows)), min(12, limit, len(rows))):
        if not chosen:
            index = int(group[np.argmax(quality[group])])
        else:
            index = int(group[np.argmax(distance[group] + .015 * quality[group])])
        delta = np.mean(np.abs(features - features[index]), axis=1)
        if chosen and distance[index] < .035:
            continue
        chosen.append(index)
        remaining[index] = False
        distance = np.minimum(distance, delta)
    while len(chosen) < limit and remaining.any():
        index = int(np.argmax(np.where(remaining, distance + .015 * quality, -np.inf)))
        if distance[index] < .035:
            remaining[index] = False
            continue
        chosen.append(index)
        remaining[index] = False
        distance = np.minimum(distance, np.mean(np.abs(features - features[index]), axis=1))
    return [rows[i] for i in sorted(chosen)]


def refine(concert, item, *, step=2):
    sample(concert, item)
    folder = BASE/concert.slug/'selection'/item['name']
    dense = folder/('dense' if step == 2 else 'dense-fine');dense.mkdir(exist_ok=True)
    policy = read_json(concert.dir/'vertical_source.json')['songs'][item['name']]
    source = Path(policy['directory'])/'source.mp4'
    if not source.is_file():
        raise ValueError('Prepare the correct browser source before dense selection')
    marker = dict(source=str(source),mtime=source.stat().st_mtime_ns,slice=policy['slice'],step=step)
    filters = cover_frame_filter(source, "scale=1280:-2")
    marker["frame_filter"] = filters
    if read_json(dense/'source.json',{}) != marker:
        # showinfo retains each selected frame's real timestamp. It does not
        # infer timestamps from a rounded fps or from the JPEG sequence number.
        args=['ffmpeg','-nostdin','-hide_banner','-loglevel','info','-ss','2','-i',str(source),
              '-an','-vf',f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{step})',{filters},showinfo",
              '-fps_mode','vfr','-threads','2','-q:v','2','-y',str(dense/'frame-%04d.jpg')]
        result=subprocess.run(args,capture_output=True,text=True,check=True,timeout=600)
        (dense/'extract.log').write_text(result.stderr)
        times=[float(x) for x in re.findall(r'\bn:\s*\d+\s+pts:\s*[-\d]+\s+pts_time:([-\d.]+)',result.stderr)]
        files=sorted(dense.glob('frame-*.jpg'))[:len(times)]
        if len(files)!=len(times) or not times:
            raise ValueError('Dense source timestamps do not match extracted frames')
        rows=[]
        for p,t in zip(files,times):
            at=round(policy['slice'][0]+2+t,3)
            if not policy['slice'][0]<=at<policy['slice'][1]:continue
            faces=inspect_eyes(p)
            lead=faces[0] if faces else {}
            opened=not any(f['check_closed'] for f in faces)
            aperture=min(lead.get('left_eye') or 0,lead.get('right_eye') or 0)
            score=lead.get('width',0)*8+min(aperture,.4)+(1 if opened else -3)
            rows.append(dict(file=str(p),source_time=at,faces=faces,score=score))
        write_json(dense/'ranked.json',rows);write_json(dense/'source.json',marker)
    rows = read_json(dense/'ranked.json')
    selected = diverse_candidates(rows)
    if len(selected) < 3 and step == 2:
        return refine(concert, item, step=.5)
    if not selected:
        raise ValueError('Dense scan has too few clear, open-eyed source candidates')
    selected.sort(key=lambda r:r['source_time'])
    sheet=Image.new('RGB',(960,155*math.ceil(len(selected)/4)),'#191c24');draw=ImageDraw.Draw(sheet)
    for i,r in enumerate(selected):
        with Image.open(r['file']) as raster:
            raster.thumbnail((239,134));sheet.paste(raster,(i%4*240,i//4*155))
        draw.text((i%4*240+4,i//4*155+136),f"{i} {r['source_time']:.3f}",fill='white')
    sheet.save(folder/'frames.jpg',quality=95)
    write_json(folder/'times.json',[(r['file'],r['source_time']) for r in selected])
    return len(selected)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('concert');parser.add_argument('songs',nargs='+');args=parser.parse_args()
    c=Concert(args.concert)
    for name in args.songs:
        print('DENSE_SCAN',name,refine(c,c.item(name)),flush=True)
