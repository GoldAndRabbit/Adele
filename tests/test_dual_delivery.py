import tempfile,unittest,threading,json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from workflow import dual_render
from workflow.live.paths import Concert
from workflow.encoding import DEFAULT_ENCODER,ENCODERS

class DualDeliveryTest(unittest.TestCase):
 def test_song_configuration_and_trim_are_not_dark_horse_constants(self):
  c=Concert('grammys_2014')
  for name,duration in [('01_drunk_in_love',304),('02_royals',238.9)]:
   with tempfile.TemporaryDirectory() as folder:
    dual_render.configure(c,c.item(name),folder)
    self.assertEqual(dual_render.D.name,name)
    self.assertAlmostEqual(dual_render.START+dual_render.DURATION,duration,places=3)
    with patch.object(dual_render,'draw_portrait_header') as draw:
     dual_render.assets()
     self.assertEqual(draw.call_args.args[1],c.item(name)['title'])
     self.assertNotEqual(draw.call_args.kwargs['song_zh'],'黑马')
 def test_final_encoder_is_existing_apple_default(self):
  self.assertEqual(dual_render.DEFAULT_ENCODER,DEFAULT_ENCODER)
  self.assertIs(dual_render.ENCODERS,ENCODERS)
  self.assertEqual(ENCODERS[DEFAULT_ENCODER][1],'hevc_videotoolbox')

class ParallelDeliveryTest(unittest.TestCase):
 def test_both_encodes_start_together_and_remain_pending(self):
  from workflow.dual_platform import render_pair
  barrier=threading.Barrier(2);seen=[]
  def fake(kind,commit,timing_metadata):
   self.assertFalse(commit);seen.append(timing_metadata)
   barrier.wait(timeout=3)
   return Path(kind+'.pending.mp4')
  with patch('workflow.dual_platform.render.render',side_effect=fake):
   result=render_pair(platforms=['douyin','bilibili'])
  self.assertEqual([x[0] for x in result],['douyin','bilibili'])
  self.assertEqual(seen[0]['parallel_group'],seen[1]['parallel_group'])
 def test_parallel_timing_writes_preserve_both_results(self):
  with tempfile.TemporaryDirectory() as folder, patch.object(dual_render,'W',Path(folder),create=True):
   barrier=threading.Barrier(2)
   def write(i):
    barrier.wait(timeout=3);dual_render.timing(str(i),1)
   with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(write,[1,2]))
   self.assertEqual({r['stage'] for r in json.loads((Path(folder)/'timings.json').read_text())},{'1','2'})
 def test_failed_branch_prevents_pair_success(self):
  from workflow.dual_platform import render_pair
  def fake(kind,**kw):
   if kind=='landscape':raise RuntimeError('encode failed')
   return Path('portrait.pending.mp4')
  with patch('workflow.dual_platform.render.render',side_effect=fake):
   with self.assertRaises(RuntimeError):render_pair(platforms=['douyin','bilibili'])

 def test_default_only_encodes_bilibili(self):
  from workflow.dual_platform import render_pair
  with patch('workflow.dual_platform.render.render',return_value=Path('landscape.pending.mp4')) as encode:
   self.assertEqual(render_pair(),[('bilibili',Path('landscape.pending.mp4'))])
  encode.assert_called_once_with('landscape',commit=False)

if __name__=='__main__':unittest.main()


class LetterboxGeometryTest(unittest.TestCase):
 def test_picture_keeps_2054_strip_for_any_source(self):
  from workflow import dual_render
  kept,(w,h)=dual_render.landscape_geometry({'x':0,'y':.0556,'w':1,'h':.8889})
  self.assertEqual(kept,2054);self.assertGreaterEqual(w,3840);self.assertAlmostEqual(h,2054,delta=1)
  kept,(w,h)=dual_render.landscape_geometry(dual_render.FULL_BOX)
  self.assertEqual((kept,round(w),round(h)),(2054,3840,2160))


class LetterboxGuardTest(unittest.TestCase):
 def _clip(self,folder,vf):
  import subprocess
  out=Path(folder)/'c.mp4'
  subprocess.run(['/opt/homebrew/bin/ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=s=3840x2160:d=3:r=10','-vf',vf,'-pix_fmt','yuv420p',str(out)],check=True)
  return out
 def test_black_top_bar_is_rejected_and_full_picture_passes(self):
  from workflow.media import check_no_letterbox
  with tempfile.TemporaryDirectory() as folder:
   bar=self._clip(folder,'drawbox=x=0:y=0:w=3840:h=60:color=black:t=fill,drawbox=x=0:y=1980:w=3840:h=70:color=black:t=fill')
   with self.assertRaises(ValueError):check_no_letterbox(bar,3)
   check_no_letterbox(self._clip(folder,'null'),3)
