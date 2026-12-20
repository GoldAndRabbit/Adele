"""Shared dual-platform compositor; encoding uses the existing song render preset."""
from pathlib import Path
import json,subprocess as sp,time,fcntl
import pysubs2
from PIL import Image,ImageDraw,ImageFont
from workflow.live.paths import write_json
from workflow.vertical_workflow import subtitle
from workflow.portrait_header import draw_portrait_header,STYLE,PINGFANG
from workflow.portrait_browser import preview_data
from workflow.encoding import DEFAULT_ENCODER, ENCODERS
from workflow.translate_ass import no_period
from workflow.subtitle_presentation import style_ass, trim_caption_punctuation
R=Path(__file__).resolve().parents[1]
def configure(concert, item, output):
 global W,C,D,START,DURATION,ITEM,MASTER_DIR
 C=concert;ITEM=item;D=C.song_dir(item);W=Path(output);MASTER_DIR=W
 policy=json.loads((C.dir/'vertical_source.json').read_text())['songs'][item['name']]
 START=0;DURATION=policy['slice'][1]-policy['slice'][0]
FF=['/opt/homebrew/bin/ffmpeg','-nostdin','-hide_banner','-loglevel','warning','-y'];FONT='/System/Library/Fonts/Supplemental/Arial Rounded Bold.ttf'
FULL_BOX={'x':0.0,'y':0.0,'w':1.0,'h':1.0}
def picture_box(policy):
 """Fractions of the padded 16:9 frame occupied by real picture (no letterbox bars).

 The decoder fits any source into 1920x1080 with pad, so a 2:1 concert gets bars; sources
 that already carry baked-in bars are measured with cropdetect over the selected slice."""
 from workflow.letterbox import detect
 src=policy['source'];t0,t1=policy['slice']
 raw_probe=sp.run(['/opt/homebrew/bin/ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=width,height,sample_aspect_ratio','-of','csv=p=0',src],capture_output=True,text=True,check=True).stdout
 probe=next((ln.strip().split(',') for ln in raw_probe.splitlines() if ',' in ln),[])
 w0,h0=int(probe[0]),int(probe[1])
 try:
  a,b=probe[2].split(':');sar=float(a)/float(b) if float(b) and float(a) else 1.0
 except Exception:sar=1.0
 box=detect(src,t0,t1)
 dw=w0*sar;fit=min(1920/dw,1080/h0);pw,ph=dw*fit,h0*fit
 ox,oy=(1920-pw)/2,(1080-ph)/2
 out={'x':(ox+pw*box['x'])/1920,'y':(oy+ph*box['y'])/1080,'w':pw*box['w']/1920,'h':ph*box['h']/1080}
 for lo,size in (('x','w'),('y','h')):
  if out[lo]<.005 and out[size]>.99:out[lo],out[size]=0.0,1.0
 return {k:round(v,4) for k,v in out.items()}
def picture():
 """Picture box recorded in the job's policy.json; a missing record means a full 16:9 frame."""
 try:return {**FULL_BOX,**json.loads((W/'policy.json').read_text()).get('picture_box',{})}
 except (OSError,ValueError):return dict(FULL_BOX)
def landscape_geometry(box):
 """Picture is always 3840x2054 with a 106px caption strip below, like 16:9 sources.

 Returns (kept height, rendered picture (w,h) after cover-scaling the box, kept size);
 wider-than-16:9 sources lose their side edges instead of shrinking the picture."""
 bw,bh=1920*box['w'],1080*box['h'];k=max(3840/bw,2054/bh)
 return 2054,(bw*k,bh*k)
def save(p,v):
 write_json(p,v)
def timing(stage,seconds,**kw):
 p=W/'timings.json'
 with (W/'timings.lock').open('a') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  v=json.loads(p.read_text()) if p.exists() else [];v.append({'stage':stage,'seconds':seconds,**kw});save(p,v)
def assets():
 t=time.monotonic();out=pysubs2.SSAFile();src=pysubs2.load(str(subtitle(D)))
 style_ass(src, trim_trailing=trim_caption_punctuation(D))
 data=preview_data(C,ITEM,D);labels=data['header_text']
 speech_bgr=bytes.fromhex(data['style']['speech_color'][1:])[::-1].hex().upper()
 speech_override=r'{\c&H'+speech_bgr+'&}'
 image=Image.new('RGBA',(1080,1920));draw_portrait_header(image,labels['song'],labels['en'],'',labels['event'],True,song_zh=labels['song_zh']);image.save(W/'header.png')
 for kind,width,height,fade in [('portrait',1080,608,56),('landscape',3840,landscape_geometry(picture())[0],44)]:
  mask=Image.new('L',(width,height),255);draw=ImageDraw.Draw(mask)
  for y in range(height-fade,height):draw.line((0,y,width,y),fill=round(255*(height-1-y)/fade))
  mask.save(W/f'{kind}-mask.png')
 for kind in ['portrait','landscape']:
  out=pysubs2.SSAFile();out.info.update(PlayResX=str(1080 if kind=='portrait' else 3840),PlayResY=str(1920 if kind=='portrait' else 2160),WrapStyle='2',ScaledBorderAndShadow='yes')
  note=data['style']['annotation']
  scale=1 if kind=='portrait' else 2
  # Landscape captions hang from the picture's bottom edge: English is the picture's last line, Chinese sits right under it.
  ph=2054
  specs={'EN':(36,8,1344),'ZH':(72,8,1272)} if kind=='portrait' else {'EN':(120,2,2160-ph+48),'ZH':(120,8,ph-44)}
  specs['Note']=(note[kind+'_size']*scale,8,(656 if kind=='portrait' else 0)+note['top_inset']*scale)
  note_color=pysubs2.Color(*bytes.fromhex(note['color'][1:]))
  for key,(size,align,y) in specs.items():
   out.styles[key]=pysubs2.SSAStyle(fontname=STYLE['english_font'] if key=='EN' else STYLE['chinese_font'],fontsize=size,alignment=align,marginl=72,marginr=72,marginv=y,primarycolor=note_color if key=='Note' else pysubs2.Color(255,255,255),outlinecolor=pysubs2.Color(0,0,0),outline=size*note['outline_ratio'] if key=='Note' else (4 if kind=='portrait' else 6),shadow=0)
  for e in src:
   if e.is_comment or e.end<=START*1000:continue
   rows=e.plaintext.splitlines()
   if not rows or rows[0].startswith('《'):continue
   speech_color=speech_override if e.style=='Speech' else ''
   if e.style=='Speech':
    rows=[no_period(rows[0]),no_period(' '.join(rows[1:]).strip(' ♪♫♬🎵🎶'))]
   if e.style=='Note':texts=[('Note',' '.join(rows))]
   else:texts=[('EN',rows[0]),('ZH',' '.join(rows[1:]).strip(' ♪♫♬🎵🎶'))]
   if kind=='portrait' and e.style!='Note':
    en=rows[0];zh=' '.join(rows[1:]).strip(' ♪♫♬🎵🎶')
    text=(r'{\q0\fn'+STYLE['chinese_font']+r'\fs72}'+zh+r'\N' if zh else '')+r'{\fn'+STYLE['english_font']+r'\fs36}'+en
    out.events.append(pysubs2.SSAEvent(start=max(0,e.start-round(START*1000)),end=e.end-round(START*1000),style='ZH',text=speech_color+text))
    continue
   for key,text in texts:
    if not text:continue
    size=specs[key][0];size_override=''
    if kind=='landscape' and key!='Note':
     font=ImageFont.truetype(FONT if key=='EN' else str(PINGFANG),size)
     measured=font.getlength(text)/(1.157 if key=='EN' else 1.4)
     fitted=min(size,size*3696/max(1,measured));size_override=r'{\fs'+str(round(fitted,2))+'}'
    # Match preview's larger Chinese followed by smaller English, allowing long Chinese to wrap.
    if kind=='portrait' and key=='ZH':
     text=r'{\q0}'+text
    out.events.append(pysubs2.SSAEvent(start=max(0,e.start-round(START*1000)),end=e.end-round(START*1000),style=key,text=speech_color+size_override+text))
  out.save(str(W/f'{kind}.ass'))
 timing('prepare_titles_subtitles_masks',time.monotonic()-t)
def graph(kind):
 # The main video frame stays proportional; all overlays are added after interpolation.
 if kind=='portrait':
  g='[0:v]split=3[c][u][l];[c]scale=1080:608:flags=lanczos,format=rgb24[c0];[c0][2:v]alphamerge[cs];'
  g+='[u]crop=iw:ih/2:0:0,scale=270:240:force_original_aspect_ratio=increase,crop=270:240,gblur=sigma=12,scale=1080:960[ub];'
  g+='[l]crop=iw:ih*.3:0:ih-oh,scale=270:240:force_original_aspect_ratio=increase,crop=270:240,gblur=sigma=28,scale=1080:960[lb];'
  g+='[ub][lb]vstack[bg];[bg][cs]overlay=0:656:shortest=1[bgc];[bgc][1:v]overlay=0:0:shortest=1[base];'
  x,y,vw,vh=0,656,1080,608;ww=vw
 else:
  box=picture();ph,(rw,rh)=landscape_geometry(box);top=ph-44
  trim='' if box==FULL_BOX else f"crop=trunc(iw*{box['w']}/2)*2:trunc(ih*{box['h']}/2)*2:trunc(iw*{box['x']}/2)*2:trunc(ih*{box['y']}/2)*2,"
  g=f'[0:v]{trim}split=3[c][bg][edge];[c]scale=3840:{ph}:force_original_aspect_ratio=increase:flags=lanczos,crop=3840:{ph},format=rgb24[c0];[c0][2:v]alphamerge[cs];'
  g+='[bg]scale=384:216,gblur=sigma=12,scale=3840:2160[bg0];'
  g+=f'[edge]crop=iw:ih*.035:0:ih-oh-26,scale=480:20,gblur=sigma=8,scale=3840:{2160-top}[edge0];'
  g+=f'[bg0][edge0]overlay=0:{top}:shortest=1[bg1];[bg1][cs]overlay=0:0:shortest=1[base];'
  x,y,vw,vh=-(rw-3840)/2,-(rh-ph)/2,rw,rh;ww=rw
 plan=json.loads((D/'watermark.json').read_text());items=[i for i in plan['items'] if i['t']+i['dur']>START]
 if items:
  g+='[3:v]split='+str(len(items))+''.join(f'[logo{i}]' for i in range(len(items)))+';'
  last='base'
  for i,item in enumerate(items):
   st=item['t']-START;end=st+item['dur'];fade=item['fade'];width=round(ww*plan['width'])
   g+=f"[logo{i}]scale={width}:-1,format=rgba,colorchannelmixer=aa={plan['opacity']},fade=t=in:st={st}:d={fade}:alpha=1,fade=t=out:st={end-fade}:d={fade}:alpha=1[wm{i}];"
   g+=f"[{last}][wm{i}]overlay=x={x+vw*item['x']}:y={y+vh*item['y']}:shortest=1:enable='between(t,{st},{end})'[marked{i}];";last=f'marked{i}'
 else:last='base'
 g+=f"[{last}]ass=filename='{W/kind}.ass':fontsdir='{PINGFANG.parent}',format=yuv420p,setsar=1[out]"
 return g

def render(kind,sample=False,commit=True,timing_metadata=None):
 if not sample:
  from workflow.content_check import require_job
  require_job(json.loads((W/'policy.json').read_text()),W)
 t=time.monotonic();name='bilibili-4k60' if kind=='landscape' else 'douyin-1080p60';dest=W/(name+('-sample' if sample else '')+'.mp4');pending=dest.with_suffix('.pending.mp4')
 inputs=['-ss',str(START),'-i',str(MASTER_DIR/('native50.mkv' if sample else 'master60.mkv')),'-loop','1','-framerate','60','-i',str(W/'header.png'),'-loop','1','-framerate','60','-i',str(W/f'{kind}-mask.png'),'-loop','1','-framerate','60','-i',str(R/'assets/adele-logo.png')]
 cmd=encode_command(kind,inputs,'0:a:0',pending,3 if sample else DURATION)
 with (W/f'{name}.log').open('w') as log:sp.run(cmd,stdout=log,stderr=log,check=True)
 if commit:pending.replace(dest)
 seconds=time.monotonic()-t;timing(name+('_sample' if sample else '_render_encode'),seconds,output=str(dest),duration=3 if sample else DURATION,**(timing_metadata or {}))
 print('READY',kind,seconds,flush=True)
 return dest if commit else pending

def encode_command(kind,inputs,audio_map,pending,duration):
 """One compositor/encoder preset for file-backed and streaming video inputs.

 inputs 0–3 are video, title image, mask and watermark in both paths. Streaming
 delivery attaches its separately decoded audio as input 4.
 """
 name='bilibili-4k60' if kind=='landscape' else 'douyin-1080p60'
 audio_args = (['-c:a', 'flac', '-ar', '48000', '-sample_fmt', 's32', '-bits_per_raw_sample', '24']
               if kind == 'landscape' else ['-c:a', 'aac', '-ac', '2', '-ar', '48000', '-b:a', '320k'])
 enc = list(ENCODERS[DEFAULT_ENCODER])
 # For long full-concert renders (>30 min) on Bilibili, cap HEVC bitrate so 4K60 + FLAC stays safely under Bilibili's 16 GB upload limit (~14.2 GB target).
 if kind == 'landscape' and duration and float(duration) > 1800 and '-b:v' in enc:
  v_mbps = max(10, min(35, int((14.2 * 8192.0 / float(duration)) - 2.0)))
  max_mbps = min(50, int(round(v_mbps * 1.25)))
  buf_mbps = min(70, v_mbps * 2)
  bi = enc.index('-b:v'); enc[bi + 1] = f'{v_mbps}M'
  if '-maxrate' in enc: mi = enc.index('-maxrate'); enc[mi + 1] = f'{max_mbps}M'
  if '-bufsize' in enc: bufi = enc.index('-bufsize'); enc[bufi + 1] = f'{buf_mbps}M'
 return FF+inputs+['-filter_complex_threads','4','-filter_complex',graph(kind),'-map','[out]','-map',audio_map,'-t',str(duration),'-r','60','-fps_mode','cfr',*enc,'-pix_fmt','yuv420p','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709','-color_range','tv',*audio_args,'-movflags','+faststart','-progress',str(W/f'{name}.progress'),str(pending)]
