import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workflow.cover_visual_review import CHECKS, accepted, needs_clarification, REVIEW_POLICY
from workflow.covers import reusable_stage, release_reviewed, run, repair_layout_stage
from workflow.live.paths import write_json
from workflow.reviewed_cover import digest


class DualCoverTests(unittest.TestCase):
    credit = {'version':'nickname-short-event-v1','artists':['A','B']}

    def setUp(self):
        self.host_cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.host_cache.cleanup)
        slots = patch('workflow.runtime.CACHE', Path(self.host_cache.name))
        slots.start()
        self.addCleanup(slots.stop)

    def test_explicit_replacement_reselects_without_removing_old_release(self):
        from types import SimpleNamespace
        from workflow.live.paths import read_json
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);song=root/'song';ai=song/'covers/ai';ai.mkdir(parents=True)
            write_json(ai/'masters.json',[{'file':'old.png','review_hash':'old'}])
            write_json(root/'queue.json',[{'slug':'show','name':'song'}])
            write_json(root/'fibo-cover-plan.json',{'song':{'source_time':10,'source_range':[0,20]}})
            stage=root/'stage';stage.mkdir();write_json(stage/'stage.json',{'slug':'show','name':'song','master':{'cover_copy':self.credit}})
            c=SimpleNamespace(slug='show',dir=root,item=lambda key:{'name':'song'},song_dir=lambda it:song,load=lambda key:{})
            def generate(*args,**kwargs):
                self.assertTrue(kwargs['replace_existing'])
                self.assertEqual(read_json(ai/'masters.json')[0]['file'],'old.png')
                return {'stage':str(stage)}
            write_json(song/'song.json',{'cover_copy':self.credit})
            with patch('workflow.covers.Concert',return_value=c), \
                 patch('workflow.covers.reviewed_revision',return_value=({'file':'old.png','review_hash':'old'},[])), \
                 patch('workflow.fibo_reference.reselect') as reselect, \
                 patch('workflow.covers.reusable_stage') as old_stage, \
                 patch('workflow.covers.generate_one',side_effect=generate) as render, \
                 patch('workflow.cover_visual_review.review',return_value={'status':'rejected','review_hash':digest(stage/'stage.json')}), \
                 patch('workflow.covers.publish') as publish:
                run(root/'queue.json',root/'model',auto_review=True,replace_existing=True)
            reselect.assert_called_once_with(c, {'name':'song'}, excluded_times=[10])
            render.assert_called_once();old_stage.assert_not_called();publish.assert_not_called()
            self.assertEqual(read_json(ai/'masters.json')[0]['file'],'old.png')
            self.assertEqual(read_json(root/'dual-cover-status.json')['show/song']['status'],'visual_rejected')

    def test_resume_verifies_existing_release_without_regenerating(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);song=root/'song';song.mkdir();stage=root/'stage';stage.mkdir()
            write_json(stage/'stage.json',{'slug':'show','name':'song','master':{'cover_copy':self.credit}})
            version=digest(stage/'stage.json')
            write_json(root/'queue.json',[{'slug':'show','name':'song'}])
            write_json(root/'visual-review.json',{'show/song':{'status':'approved','review_hash':version,'stage':str(stage)}})
            c=SimpleNamespace(slug='show',dir=root,item=lambda key:{'name':'song'},song_dir=lambda it:song,load=lambda key:{})
            write_json(song/'song.json',{'cover_copy':self.credit})
            with patch('workflow.covers.Concert',return_value=c), \
                 patch('workflow.covers.reviewed_revision',return_value=({'file':'master.png','review_hash':version,'cover_copy':self.credit},[])), \
                 patch('workflow.covers.release_reviewed',return_value=True) as verify, \
                 patch('workflow.covers.generate_one') as generate:
                run(root/'queue.json',root/'model')
            verify.assert_called_once();generate.assert_not_called()
            self.assertEqual(__import__('json').loads((root/'dual-cover-status.json').read_text())['show/song']['status'],'released_verified')

    def test_visual_review_requires_every_explicit_check(self):
        good = {'pass':True, 'checks':dict.fromkeys(CHECKS, True), 'defects':[]}
        self.assertTrue(accepted(good))
        for key in CHECKS:
            bad = {**good, 'checks':{**good['checks'], key:False}}
            self.assertFalse(accepted(bad))
        self.assertFalse(accepted({**good, 'pass':'true'}))
        self.assertFalse(accepted({**good, 'defects':['新增背景人脸']}))

    def test_contradictory_review_rechecks_the_same_art_without_regenerating(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);song=root/'song';song.mkdir();stage=root/'stage';stage.mkdir()
            write_json(stage/'stage.json', {'slug':'show','name':'song','source_time':10,'master':{'cover_copy':self.credit}})
            version=digest(stage/'stage.json')
            bad={'pass':True,'checks':{**dict.fromkeys(CHECKS,True),'no_source_lettering':False},'defects':[]}
            self.assertTrue(needs_clarification(bad)); self.assertFalse(accepted(bad))
            write_json(root/'queue.json',[{'slug':'show','name':'song'}])
            write_json(root/'visual-review.json',{'show/song':{'status':'rejected','review_hash':version,
                'stage':str(stage),'result':bad}})
            c=SimpleNamespace(slug='show',dir=root,item=lambda key:{'name':'song'},song_dir=lambda it:song,load=lambda key:{})
            write_json(root/'vertical_source.json', {'songs':{'song':{'slice':[0,20]}}})
            good={'status':'approved','review_hash':version,'stage':str(stage),'review_policy':REVIEW_POLICY,
                  'result':{'pass':True,'checks':dict.fromkeys(CHECKS,True),'defects':[]}}
            write_json(song/'song.json',{'cover_copy':self.credit})
            with patch('workflow.covers.Concert',return_value=c), \
                 patch('workflow.covers.reviewed_revision',return_value=None), \
                 patch('workflow.covers.reusable_stage',return_value=None), \
                 patch('workflow.covers.generate_one') as generate, \
                 patch('workflow.cover_visual_review.review',return_value=good) as review, \
                 patch('workflow.covers.release_reviewed',return_value=True):
                run(root/'queue.json',root/'model',auto_review=True,reselect_rejected=True)
            review.assert_called_once_with(stage);generate.assert_not_called()

    def test_rejected_stage_stays_rejected_after_global_record_advances(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp);stage = base/'show/song/version/attempt-001/cover-review'
            stage.mkdir(parents=True);(stage/'art.png').write_bytes(b'image')
            write_json(stage/'stage.json', {'name':'song'})
            write_json(stage/'visual-review.json', {'status':'rejected'})
            self.assertIsNone(reusable_stage(base, 'show', 'song', {}))
            write_json(stage/'visual-review.json', {'status':'approved'})
            self.assertEqual(reusable_stage(base, 'show', 'song', {}), stage)
            write_json(stage/'stage.json', {'name':'song', 'source_time':10520})
            self.assertIsNone(reusable_stage(base, 'show', 'song', {}, (4486, 4812)))
            self.assertEqual(reusable_stage(base, 'show', 'song', {}, (10503, 10811)), stage)

    def test_modified_revision_cannot_use_previous_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp);write_json(d/'stage.json', {'slug':'show','name':'song'})
            approved = {'show/song':{'status':'approved', 'review_hash':digest(d/'stage.json')}}
            write_json(d/'stage.json', {'slug':'show','name':'song','changed':True})
            with patch('workflow.covers.publish') as publish:
                self.assertFalse(release_reviewed(d,approved,'http://localhost'))
                publish.assert_not_called()

    def test_layout_only_rejection_reuses_mother_but_artwork_defects_do_not(self):
        from workflow.live.paths import read_json
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);d=base/'show/song/seed/attempt-001/cover-review';d.mkdir(parents=True)
            art=d/'art.png';art.write_bytes(b'unchanged mother')
            write_json(d/'stage.json',{'slug':'show','name':'song','raw':str(art),'input':str(art),
                'source_time':3,'master':{'label':'AI'},'framing':{'focus':[.5,.3]},'files':{str(art):digest(art)}})
            record={'status':'rejected','review_hash':digest(d/'stage.json'),
                    'result':{'checks':{**dict.fromkeys(CHECKS,True),'titles_and_brand_clear':False}}}
            write_json(d/'visual-review.json',record)
            def make_stage(request,folder):
                job=read_json(request);self.assertTrue(job['reuse_master_bytes']);self.assertTrue(job['framing']['single_line_title'])
                shutil.copyfile(job['art'],folder/'art.png');write_json(folder/'stage.json',job)
            with patch('workflow.reviewed_cover.stage',side_effect=make_stage) as stage:
                repaired=repair_layout_stage(base,'show','song')
                self.assertEqual((repaired/'art.png').read_bytes(),art.read_bytes())
                stage.assert_called_once()
            record['result']['checks']['same_people_and_objects']=False;write_json(d/'visual-review.json',record)
            self.assertIsNone(repair_layout_stage(base,'show','song'))
