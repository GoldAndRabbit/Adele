import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from workflow.live.paths import Concert, read_json, write_json
from workflow.live import pipeline, stages
from workflow.cover_relayout import active_source, preserved_framing, run_one
from workflow.reviewed_cover import compose_crop, digest, publish
from workflow.templates import COVER_COPY_VERSION, COVER_CREDIT_LAYOUT_VERSION, COVER_SIZES, relayout_cover_text
from workflow.ai_cover import branded_cover


class CoverRelayoutTests(unittest.TestCase):
    def fixture(self, folder):
        root=Path(folder);c=Concert('show');c.dir=root;c.songs=root/'songs';c.songs.mkdir()
        item=dict(name='song',idx=1,title='Song',kind='song',artist='A')
        write_json(c.info,dict(artist='A',artist_zh='歌手',title='演出',title_short='演出'))
        write_json(c.setlist,dict(items=[item]));write_json(root/'vertical_source.json',
            dict(songs={'song':dict(slice=[0,10])}))
        ai=c.song_dir(item)/'covers/ai';ai.mkdir(parents=True)
        for name in ['master.png','reference.png','raw.png']:
            Image.new('RGB',(160,90),'#345678').save(ai/name)
        master=dict(file='master.png',model='Fibo-2.0-edit',label='AI',source_time=3,
                    reference='reference.png',original_reference='raw.png',artwork_method='full_ai')
        write_json(ai/'masters.json',[master]);variants=[]
        for (platform,ratio),size in COVER_SIZES.items():
            file=platform+'-'+ratio+'.png';Image.new('RGB',(16,9)).save(ai/file)
            variants.append(dict(master='master.png',platform=platform,ratio=ratio,file=file))
        write_json(ai/'variants.json',variants)
        _,_,source=active_source(c,item)
        copy=dict(version=COVER_COPY_VERSION,artists=['A','B'])
        spec=dict(source=source,copy=copy,framing=dict(focus=[.5,.34],zoom=1))
        plan=root/'plan.json';write_json(plan,dict(layout_version=COVER_CREDIT_LAYOUT_VERSION,jobs={'show/song':spec}))
        return c,item,ai,plan

    def test_structured_copy_keeps_at_most_two_names_and_short_event(self):
        self.assertEqual(relayout_cover_text(dict(artists=['A', 'B', 'C'], event_short='格莱美')), 'A&B&C 格莱美')
        self.assertEqual(relayout_cover_text(dict(artists=['The Weeknd', 'Ariana Grande'], event_short='MV')), '盆栽&A妹 MV')
        self.assertEqual(relayout_cover_text(dict(artists=['Rihanna', 'Drake', 'Kendrick Lamar', 'Future'], event_short='格莱美')), '日日&公鸭&喇嘛&未来小子 格莱美')
        self.assertEqual(relayout_cover_text(dict(artists=['A', 'B', 'C', 'D', 'E'], event_short='格莱美')), 'A&B&C等 格莱美')
        self.assertEqual(relayout_cover_text(dict(artists=['Taylor Swift'], manual_subtitle='')), '')
        self.assertEqual(relayout_cover_text(dict(artists=['Adele'],nickname='阿呆',event_short='帕拉迪姆现场')),
                         '阿呆 Adele 帕拉迪姆现场')
        self.assertEqual(relayout_cover_text(dict(artists=['Louis Dunford'],team='阿森纳')),
                         '阿森纳队歌 Louis Dunford')
        with self.assertRaises(ValueError):
            relayout_cover_text(dict(artists=['Adele'],nickname='阿呆',event_short='超过七个字符的演唱会'))

    def test_relayout_cannot_run_other_stages_or_generate_replacement(self):
        with self.assertRaisesRegex(ValueError, '先完成批次计划'):
            pipeline.batch_tasks(None,Path('/tmp'),['covers'],{})
        for stage,options in [(['source','covers'],{}),(['covers'],{'replace_covers':True})]:
            with self.assertRaises(ValueError):
                pipeline.batch_tasks({'options':{'relayout_covers':True}},Path('/tmp'),stage,options)
        with patch('workflow.cover_relayout.run_one',return_value={'status':'waiting_for_review'}) as relayout, \
                patch('workflow.live.stages.preview') as preview, patch('workflow.fibo_reference.reselect') as select:
            stages.covers(None,None,{'relayout_covers':True},'local')
            relayout.assert_called_once();preview.assert_not_called();select.assert_not_called()

    def test_exact_legacy_crop_window_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            c,item,ai,plan=self.fixture(tmp)
            master=read_json(ai/'masters.json')[0]
            write_json(ai/'framing.json',{'master.png':{'3x4':.2}})
            framing=preserved_framing(c,item,ai,master,{})
            portrait=framing['crop_boxes_by_ratio']['3x4']
            self.assertAlmostEqual(portrait[0],(160-67.5)*.2/160)
            self.assertAlmostEqual(portrait[2]-portrait[0],67.5/160)
            with Image.open(ai/'master.png') as im:
                self.assertEqual(compose_crop(im,(90,120),framing).size,(90,120))
            with self.assertRaises(ValueError):
                preserved_framing(c,item,ai,dict(master,review_hash='unknown'),{})

    def test_staging_preserves_ai_bytes_and_old_release_until_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            c,item,ai,plan=self.fixture(tmp);before=(ai/'masters.json').read_bytes();original=digest(ai/'master.png')
            (ai/'raw.png').unlink()
            def raster(*args,size,layout_review,**kw):
                layout_review.update(subtitle_font=110,offset_px=0)
                return Image.new('RGB',size,'#345678')
            with patch('workflow.reviewed_cover.Concert',return_value=c), \
                    patch('workflow.reviewed_cover.branded_cover',side_effect=raster), \
                    patch('workflow.cover_visual_review.review') as review, \
                    patch('workflow.fibo_concert.generate_one') as generate:
                result=run_one(c,item,{'cover_relayout_plan':str(plan)})
                self.assertEqual(result['status'],'waiting_for_review')
                self.assertEqual((ai/'masters.json').read_bytes(),before)
                folder=Path(result['stage']);self.assertEqual(digest(folder/'art.png'),original)
                staged=read_json(folder/'stage.json');self.assertEqual({(v['platform'],v['ratio']) for v in staged['variants']}, {('bili-ai','16x9'),('bili-ai','4x3')})
                self.assertIsNone(staged['raw'])
                self.assertTrue(all(v['credit_position']['subtitle_font']==110 for v in staged['variants']))
                review.assert_not_called();generate.assert_not_called()
                with patch('workflow.reviewed_cover.has_left_brand',return_value=True), \
                        patch('workflow.reviewed_cover.sync_cover_release') as sync:
                    publish(folder,digest(folder/'stage.json'));sync.assert_called_once()
                active=read_json(ai/'masters.json')[0]
                self.assertEqual(active['cover_copy']['artists'],['A','B'])
                self.assertEqual(digest(ai/active['file']),original)
                variant=next(v for v in read_json(ai/'variants.json') if v['master']==active['file'])
                (ai/variant['file']).write_bytes(b'human edit')
                with self.assertRaisesRegex(ValueError,'已被手工修改'):
                    run_one(c,item,{'cover_relayout_plan':str(plan)})
                self.assertEqual((ai/variant['file']).read_bytes(),b'human edit')

    def test_newer_manual_subtitle_wins_after_a_relayout(self):
        with tempfile.TemporaryDirectory() as tmp:
            c,item,ai,plan=self.fixture(tmp)
            master=read_json(ai/'masters.json')[0]
            master['cover_copy']=dict(artists=['A','B'],replaced_manual_subtitle='旧署名')
            write_json(ai/'masters.json',[master])
            with patch('workflow.ai_cover.make_cover.compose',side_effect=lambda frame,args:args.subtitle):
                write_json(c.song_dir(item)/'song.json',dict(cover_subtitle='旧署名'))
                self.assertEqual(branded_cover(c,item,Image.new('RGB',(16,9))),'A&B')
                write_json(c.song_dir(item)/'song.json',dict(cover_subtitle='人工新署名'))
                self.assertEqual(branded_cover(c,item,Image.new('RGB',(16,9))),'人工新署名')

    def test_new_song_uses_nickname_and_short_event_or_stops(self):
        from workflow.ai_cover import confirmed_cover_copy
        with tempfile.TemporaryDirectory() as tmp:
            c,item,_,_=self.fixture(tmp)
            labels=dict(en='Lady Gaga',zh='嘎嘎小姐',event='里约海滩')
            with patch('workflow.ai_cover.header_labels',return_value=labels):
                info=c.load('info');info['title_short']='里约海滩';write_json(c.info,info)
                copy=confirmed_cover_copy(c,item)
                self.assertEqual(relayout_cover_text(copy),'嘎嘎 Lady Gaga 里约海滩')
                info=c.load('info')
                info.pop('title_short')
                write_json(c.info,info)
                labels['event']='这是一段过长的演出名称'
                with self.assertRaisesRegex(ValueError,'简称'):
                    confirmed_cover_copy(c,item)

    def test_modified_master_is_not_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            c,item,ai,plan=self.fixture(tmp);Image.new('RGB',(160,90),'red').save(ai/'master.png')
            with self.assertRaisesRegex(ValueError,'已变化'):
                run_one(c,item,{'cover_relayout_plan':str(plan)})
