import os, json, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import numpy as np
import pandas as pd
from core.annotation_store import load_annotations, metadata as project_metadata, read_history
from PySide6.QtWidgets import QApplication
from core.reviewer_core import V5AnnotationSession
from ui.window import MainWindow
from media.mpv import PlaybackState
from tracking.tracking_models import TrackingBuffer

class VideoMetadataTests(unittest.TestCase):
    def test_video_json_order_and_sparse_storage(self):
        s=V5AnnotationSession()
        s.set_video_info('sample.mp4',fps=25,total_frames=432,width=1920,height=1080)
        s.working_df=pd.DataFrame(dict(frame=[1,434],track_id=[1,1],info_points=['{}',''],info_video=['old','old']))
        s.original_columns=list(s.working_df)
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'saved.sqlite';s.save_edited_as(p)
            out=load_annotations(p)[0]
        self.assertIn('info_video',out);self.assertIn('info_points',out)
        video=json.loads(out.info_video.iloc[0])
        self.assertEqual(video['fps'],25.)
        self.assertEqual(video['total_frames'],432)
        self.assertEqual((video['width'],video['height']),(1920,1080))
        self.assertEqual(out.info_video.iloc[1],'')
        self.assertEqual(out.frame.tolist(),[1,434])
        self.assertEqual(s.working_df.info_video.iloc[0],'old')

    def test_verified_count_bounds_navigation_without_deleting_csv_rows(self):
        s=V5AnnotationSession();s.set_video_info('sample.mp4',fps=25,total_frames=432,width=100,height=100)
        s.working_df=pd.DataFrame(dict(frame=[434],track_id=[1]))
        self.assertEqual(s.max_frame,434)
        s.video_frame_count_verified=True
        self.assertEqual(s.max_frame,432)
        self.assertEqual(s.working_df.frame.tolist(),[434])
        s.set_video_info('another.mp4',fps=25,total_frames=600,width=100,height=100)
        self.assertFalse(s.video_frame_count_verified)

class TrajectoryControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.w=MainWindow();self.w._recovery_enabled=False
        self.w.session.set_video_info('sample.mp4',fps=25,total_frames=432,width=100,height=100)
        self.w.session.base_df=pd.DataFrame([dict(frame=f,track_id=1,x=f,y=20,w=5,h=5,**{'class':'bee'}) for f in range(1,11)])
        self.w.session.rebuild();self.w.active_track_id=1;self.w.selected_track_ids={1}
    def tearDown(self):
        self.w.tracking_controller.curve_preview=None
        self.w.tracking_controller.cancel();self.w.session.dirty=False
        self.w.recovery_timer.stop();self.w.recovery_debounce_timer.stop();self.w.close();self.app.processEvents()
    def test_unset_endpoint_set_go_and_all_frames(self):
        p=self.w.trajectory_panel
        self.assertEqual(p.curve_start.text(),'');self.assertEqual(p.curve_end.text(),'')
        p.curve_start._normalize_text();self.assertEqual(p.curve_start.text(),'')
        self.assertIsNone(self.w.trajectory_range())
        self.w.current_frame=8;p.curve_from_current.click()
        self.w.current_frame=2;p.curve_to_current.click()
        self.assertEqual(self.w.trajectory_range(),(2,8))
        p.pick_segment.click()
        with patch.object(self.w,'seek_frame') as seek:
            p.curve_from_current.click();seek.assert_called_once_with(8)
        self.w.all_frames_check.setChecked(True)
        self.assertEqual(self.w.trajectory_range(),(1,10))
        self.assertIs(p.pick_trail,self.w.pick_trail_check)
        self.assertFalse(p.isAncestorOf(p.pick_trail))
    def test_after_trail_remains_enabled_during_curve_session_and_after_apply(self):
        w=self.w;p=w.trajectory_panel;c=w.tracking_controller
        w.trail_before_check.setChecked(True);w.trail_after_check.setChecked(True)
        p.curve_start.setValue(1);p.curve_end.setValue(10)
        c.previous_selection=({1},1);c.session=w.session;c.buffer=TrackingBuffer(w.session,1,'bee','Curve')
        c.start_curve();self.assertIsNotNone(c.curve_preview)
        self.assertIn(1,w.trail_ids_for_mode('after'))
        self.assertNotIn(1,w.trail_ids_for_mode('before'))
        c.curve_preview.add_anchor(5)
        c.curve_preview.move(5,'point',(8,22))
        c.apply_curve()
        self.assertIn(1,w.trail_ids_for_mode('after'))
        self.assertTrue(w.current_trail_render_config().after.enabled)
        self.assertIn(1,w.current_trail_render_config().after.automatic_ids)
        self.assertIn(1,w.trail_ids_for_mode('before'))
    def test_failed_picture_navigation_retries_a_nearby_actual_frame(self):
        from unittest.mock import Mock
        from media.video_frame_reader import OrdinalVideoCapture
        w=self.w;w.session.video_frame_count_verified=True
        w.exact_paused_generation=7;w.exact_paused_pending_frame=10
        w.exact_paused_return_state=PlaybackState.PAUSED
        w._nearby_picture_origin=10;w._nearby_picture_failed=set()
        with patch.object(w,'cap',Mock(spec=OrdinalVideoCapture)),patch.object(w,'request_exact_paused_frame') as request:
            w.handle_exact_paused_frame_ready(7,10,None,'damaged frame')
        self.assertEqual(request.call_args.args[0],9)
        self.assertEqual(request.call_args.kwargs['source'],'nearby-picture')
        self.assertEqual(w.session.working_df.frame.tolist(),list(range(1,11)))

    def test_out_of_range_seek_requests_real_last_picture(self):
        w=self.w;w.session.video_frame_count_verified=True
        with patch.object(w.exact_paused_decoder,'request') as request,patch.object(w,'native_seek_frame'),patch.object(w,'native_set_paused'):
            w.request_exact_paused_frame(434,update_panels=True,step_seek=False,source='test')
        self.assertEqual(request.call_args.args[-1],432)
        self.assertEqual(w.exact_paused_pending_frame,432)
        w.cancel_exact_paused_request(clear_visible=False)

if __name__=='__main__':unittest.main()
