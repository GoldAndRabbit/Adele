import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from post_bili import replace_video as rv
from workflow.live.paths import write_json, read_json


class ReplaceVideoTests(unittest.TestCase):
    def setUp(self):
        self.before={'archive':{'aid':123,'bvid':'BV_test','state':0,'title':'人工标题',
            'desc':'完整简介','cover':'https://i0.hdslb.com/bfs/archive/a.jpg',
            'cover43':'https://i0.hdslb.com/bfs/archive/b.jpg','tid':29,'tag':'音乐,现场'},
            'videos':[{'cid':11,'filename':'old','title':'原分P名','desc':''}],
            'in_season':True}
        self.target={'aid':123,'bvid':'BV_test','receipt':{'aid':123,'bvid':'BV_test'}}
        self.uploaded={'cid':22,'filename':'new'}

    def response(self,data,status=200):
        return SimpleNamespace(status_code=status,json=lambda:data)

    @patch.object(rv,'bili_cookies',return_value={'bili_jct':'test'})
    def test_replace_changes_exactly_one_media_part_and_preserves_copy(self,_):
        payload=rv.replacement_payload(self.before,self.target,'完整简介',self.uploaded)
        self.assertEqual(payload['aid'],123)
        self.assertEqual(payload['title'],'人工标题')
        self.assertEqual(payload['desc'],'完整简介')
        self.assertEqual(payload['videos'],[{'filename':'new','title':'原分P名','desc':''}])
        self.assertEqual(payload['cover43'],self.before['archive']['cover43'])

    @patch.object(rv,'bili_cookies',return_value={'bili_jct':'test'})
    def test_truncated_rich_description_is_rebuilt_from_full_verified_body(self,_):
        self.before['archive']['desc_v2']=[{'raw_text':'预览'}]
        p=rv.replacement_payload(self.before,self.target,'完整简介',self.uploaded)
        self.assertEqual(p['desc_v2'][0]['raw_text'],'完整简介')

    def test_wrong_archive_or_multipart_is_never_replaced(self):
        for wrong in ('bvid','multipart'):
            b=copy.deepcopy(self.before)
            if wrong=='bvid':b['archive']['bvid']='wrong'
            else:b['videos'].append(copy.deepcopy(b['videos'][0]))
            with self.assertRaises(ValueError):rv.validate_target(b,self.target)

    def test_other_metadata_changes_cannot_be_counted_as_verified(self):
        expected=rv.preservation(self.before,'完整简介');after=copy.deepcopy(self.before)
        after['archive']['title']='changed'
        with self.assertRaises(ValueError):rv.assert_preserved(after,expected)

    def test_platform_replacement_restriction_is_respected(self):
        self.before['replace_check']={'can_replace':False}
        with self.assertRaises(ValueError):rv.validate_target(self.before,self.target,for_edit=True)
        rv.validate_target(self.before,self.target)  # A read-back is still allowed.

    def test_http_risk_limit_stops_before_other_requests(self):
        with self.assertRaises(rv.PlatformCooldown):
            rv.checked_response(self.response({},412),'creator lookup')

    def test_uncertain_edit_is_only_read_back_never_sent_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);record={'status':'submitting','uploaded':self.uploaded}
            write_json(folder/'state.json',record);http=Mock()
            with patch.object(rv,'editor_view',return_value=self.before):
                result=rv.replace(folder,self.target,folder,http=http)
            self.assertEqual(result['status'],'submitting');http.post.assert_not_called()

    def test_local_media_version_change_prevents_submission(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);write_json(folder/'state.json',{'status':'uploaded','video_identity':{'run_id':'old'}})
            with patch.object(rv,'video_identity',return_value={'run_id':'new'}):
                with self.assertRaises(ValueError):rv.replace(folder,self.target,folder,http=Mock())

    @patch.object(rv,'bili_cookies',return_value={'bili_jct':'test'})
    def test_accepted_replacement_is_verified_then_rebound_to_original_bv(self,_):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);(folder/'post').mkdir();write_json(folder/'post/bili_upload.json',{'简介':'完整简介'})
            identity={'path':'new.mp4','run_id':'new','size':6,'mtime_ns':1}
            record={'status':'uploaded','video_identity':identity,'uploaded':self.uploaded,'duration':10}
            write_json(folder/'state.json',record);write_json(folder/'online-before.json',self.before)
            after=copy.deepcopy(self.before);after['videos'][0].update(self.uploaded,duration=10,is_4k=True)
            http=Mock();http.post.return_value=self.response({'code':0})
            http.get.return_value=self.response({'code':0,'data':{'desc':'完整简介','title':'人工标题',
                'pages':[{'cid':22,'duration':10}]}})
            with patch.object(rv,'video_identity',return_value=identity), \
                 patch.object(rv,'editor_view',side_effect=[self.before,after]), \
                 patch.object(rv,'public_description',return_value='完整简介'):
                result=rv.replace(folder,self.target,folder,http=http)
            self.assertEqual(result['status'],'verified');self.assertEqual(http.post.call_count,1)
            receipt=read_json(folder/'post/publish.json')
            self.assertEqual(receipt['bvid'],'BV_test');self.assertEqual(receipt['previous_cid'],11)
            self.assertEqual(receipt['video_identity'],identity)

    @patch.object(rv,'bili_cookies',return_value={'bili_jct':'test'})
    def test_public_old_cid_means_pending_not_success_and_no_receipt_overwrite(self,_):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);(folder/'post').mkdir();write_json(folder/'post/publish.json',{'old':'receipt'})
            after=copy.deepcopy(self.before);after['videos'][0].update(self.uploaded)
            after['replace_check']={'can_replace':False}  # Replacement under review.
            record={'status':'accepted_pending_verification','uploaded':self.uploaded,
                    'preserved':rv.preservation(self.before,'完整简介')}
            http=Mock();http.get.return_value=self.response({'code':0,'data':{'pages':[{'cid':11}]}})
            with patch.object(rv,'editor_view',return_value=after):
                result=rv.reconcile(folder,self.target,folder,record,http=http)
            self.assertEqual(result['status'],'accepted_pending_verification')
            self.assertEqual(read_json(folder/'post/publish.json'),{'old':'receipt'})
            http.post.assert_not_called()

    @patch.object(rv,'bili_cookies',return_value={'bili_jct':'test'})
    def test_public_new_cid_without_platform_4k_flag_remains_pending(self,_):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);after=copy.deepcopy(self.before)
            after['videos'][0].update(self.uploaded,is_4k=False)
            record={'status':'accepted_pending_verification','uploaded':self.uploaded,
                    'preserved':rv.preservation(self.before,'完整简介')}
            http=Mock();http.get.return_value=self.response({'code':0,'data':{'pages':[{'cid':22}]}})
            with patch.object(rv,'editor_view',return_value=after):
                result=rv.reconcile(folder,self.target,folder,record,http=http)
            self.assertEqual(result['status'],'accepted_pending_verification')
            self.assertFalse((folder/'post/publish.json').exists())

    @patch.object(rv,'bili_cookies',return_value={'bili_jct':'test'})
    def test_explicit_http_rejection_is_recorded_before_cooling_down(self,_):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);(folder/'post').mkdir();write_json(folder/'post/bili_upload.json',{'简介':'完整简介'})
            identity={'run_id':'new'};record={'status':'uploaded','video_identity':identity,
                'uploaded':self.uploaded,'duration':10}
            write_json(folder/'state.json',record);write_json(folder/'online-before.json',self.before)
            http=Mock();http.post.return_value=self.response({},412)
            with patch.object(rv,'video_identity',return_value=identity), \
                 patch.object(rv,'editor_view',return_value=self.before), \
                 patch.object(rv,'public_description',return_value='完整简介'):
                with self.assertRaises(rv.PlatformCooldown):rv.replace(folder,self.target,folder,http=http)
            state=read_json(folder/'state.json')
            self.assertEqual(state['status'],'rejected_before_acceptance')
            self.assertEqual(state['attempts'],1);self.assertEqual(http.post.call_count,1)
            self.assertFalse((folder/'post/publish.json').exists())

    @patch.object(rv,'bili_cookies',return_value={'bili_jct':'test'})
    def test_upos_upload_only_stages_sorted_chunks_without_archive_edit(self,_):
        with tempfile.TemporaryDirectory() as tmp:
            video=Path(tmp)/'video.mp4';video.write_bytes(b'abcdef');http=Mock()
            http.get.return_value=self.response({'auth':'private','endpoint':'//upos-cs.bilivideo.com',
                'upos_uri':'upos://bucket/new.mp4','biz_id':22,'chunk_size':2})
            http.post.side_effect=[self.response({'upload_id':'id'}),self.response({'OK':1})]
            http.put.return_value=self.response({})
            result=rv.stage_upload(video,lambda done,total:None,http=http)
            self.assertEqual(result,self.uploaded);self.assertEqual(http.put.call_count,3)
            merge=http.post.call_args.kwargs['json']
            self.assertEqual([x['partNumber'] for x in merge['parts']],[1,2,3])
            self.assertNotIn('auth',str(result))
            self.assertFalse(any('/web/edit' in str(c) for c in http.post.call_args_list))

    @patch.object(rv,'bili_cookies',return_value={'bili_jct':'test'})
    def test_unexpected_upload_host_is_rejected_before_sending_media(self,_):
        with tempfile.TemporaryDirectory() as tmp:
            video=Path(tmp)/'video.mp4';video.write_bytes(b'123');http=Mock()
            http.get.return_value=self.response({'auth':'private','endpoint':'//example.org',
                'upos_uri':'upos://bucket/file.mp4','biz_id':22,'chunk_size':2})
            with self.assertRaises(RuntimeError):rv.stage_upload(video,lambda *a:None,http=http)
            http.post.assert_not_called();http.put.assert_not_called()


if __name__=='__main__':unittest.main()


class ReplaceTargetsTests(unittest.TestCase):
    def setUp(self):
        from post_bili import replace_targets
        self.rt = replace_targets
        self.tmp = Path(tempfile.mkdtemp())
        self.song = self.tmp / "song"
        (self.song / "post").mkdir(parents=True)
        (self.song / "products").mkdir()
        self.out = self.tmp / "plan"
        write_json(self.song / "products/products.json", {"run_id": "new"})

    def receipt(self, run_id):
        write_json(self.song / "post/publish.json",
                   {"bvid": "BV1", "aid": 7, "video_identity": {"run_id": run_id}})

    def test_pending_render_snapshots_products_and_pins_nothing(self):
        self.receipt("new")
        with patch.object(self.rt, "video_identity", return_value={"run_id": "new"}):
            target = self.rt.bind(self.song, "show", "01_a", self.out)
        self.assertNotIn("video_identity", target)
        self.assertEqual(read_json(self.out / "show/01_a/products__products.json"), {"run_id": "new"})
        self.assertTrue((self.out / "receipt-backup/show__01_a.publish.json").is_file())

    def test_finished_render_pins_new_identity_without_waiting_snapshot(self):
        self.receipt("old")
        with patch.object(self.rt, "video_identity", return_value={"run_id": "new"}):
            target = self.rt.bind(self.song, "show", "01_a", self.out)
        self.assertEqual(target["video_identity"], {"run_id": "new"})
        self.assertFalse((self.out / "show/01_a/products__products.json").exists())

    def test_receipt_without_archive_id_is_refused(self):
        write_json(self.song / "post/publish.json", {"bvid": "BV1"})
        with self.assertRaises(ValueError):
            self.rt.bind(self.song, "show", "01_a", self.out)

    def test_working_folder_is_created_by_the_replacement_run(self):
        folder = self.tmp / "work" / "show" / "01_a"
        concert = SimpleNamespace(slug="show", song_dir=lambda item: self.song, item=lambda name: {})
        (self.tmp / "work").mkdir()
        write_json(self.tmp / "work/targets.json", {"targets": [{"concert": "show", "song": "01_a", "bvid": "BV1", "aid": 7}]})
        with patch.object(rv, "Concert", return_value=concert):
            rv.run(self.tmp / "work/targets.json")
        self.assertTrue(folder.is_dir())
