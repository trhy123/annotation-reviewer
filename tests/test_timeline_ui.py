import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import tempfile
import time
from threading import Event
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch, PropertyMock

import numpy as np
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtCore import QEvent, Qt, QPointF
from PySide6.QtGui import QImage

from ui.window import MainWindow
from media.mpv import PlaybackState
from media.video_pts_index import VideoPtsIndex
from media.video_timeline import begin_video_timeline, reconcile_session
from tracking.tracking_models import TrackingBuffer
from workers.seek_thumbnail import SeekThumbnailWorker


class TimelineGuiTests(unittest.TestCase):
    def test_hover_prefers_nearest_baseline_over_old_fine_images(self):
        c=self.window.seek_thumbnail
        sample=c.make_request(20);worker=c.worker;worker.document=c.document
        for frame,color in ((1,40),(50,180)):
            image=QImage(16,8,QImage.Format_RGB888);image.fill(color)
            worker.base_cache[(sample['epoch'],frame,sample['width'])]=image
        old=QImage(16,8,QImage.Format_RGB888);old.fill(100)
        worker.cache[(sample['epoch'],19,sample['width'])]=old
        with patch.object(worker,'submit'):
            c.hover(20);c.fine_timer.stop()
            self.assertEqual(c.caption.text(),'Near frame 1 (approximate)')
            first_token=c.token
            c.hover(48);c.fine_timer.stop()
            self.assertEqual(c.caption.text(),'Near frame 50 (approximate)')
            c.accept(dict(sample,token=first_token,frame=20,image=old,exact=True))
            self.assertEqual(c.caption.text(),'Near frame 50 (approximate)')

    def test_pointer_below_timeline_center_hides_preview_and_rejects_late_results(self):
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtCore import QEvent,QPoint
        w=self.window;c=w.seek_thumbnail
        with patch.object(c.worker,'submit'):
            c.hover(20);c.fine_timer.stop()
            request=c.current_request.copy()
            position=w.slider.mapToGlobal(QPoint(10,w.slider.height()//2+1))
            event=QMouseEvent(QEvent.Type.MouseMove,QPointF(0,0),QPointF(position),
                Qt.MouseButton.NoButton,Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(w,event)
            self.assertIsNone(c.frame)
            self.assertFalse(c.popup.isVisible())
            with patch.object(c.popup,'show') as show:
                c.accept(dict(request,image=QImage(16,8,QImage.Format_RGB888),exact=True))
                c.refresh_cached_preview(c.document)
                show.assert_not_called()

    def test_resource_fields_treat_blank_as_auto_and_normalize_invalid_pastes(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QFocusEvent
        for field,upper in ((self.window.decoder_index_workers_spin,8),(self.window.decoder_reverse_cache_spin,16384)):
            field.setValue(4);field.clear()
            self.assertEqual(field.value(),0)
            field.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
            self.assertEqual(field.text(),'0')
            field.setText(str(upper+999))
            field.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
            self.assertEqual(field.value(),upper);self.assertEqual(field.text(),str(upper))
        self.window.trajectory_panel.curve_start.clear()
        self.assertEqual(self.window.trajectory_panel.curve_start.text(),'')

    def test_unconfirmed_indicator_remains_visible_with_hud_disabled(self):
        from PySide6.QtGui import QPainter
        from app.i18n import install
        canvas=self.window.canvas
        canvas._image=QImage(100,100,QImage.Format_RGB888);canvas._image.fill(0)
        canvas.overlay_display_enabled=False;canvas.native_video_mode=False;canvas.hud_enabled=False
        output=QImage(600,300,QImage.Format_RGB888);output.fill(0)
        previous=getattr(self.app,'_reviewer_language','en')
        try:
            for language,text in (('en','Unconfirmed'),('zh_CN','未确认')):
                install(self.app,language)
                painter=QPainter(output)
                with patch('ui.video_canvas.QPainter',return_value=painter), \
                     patch.object(canvas,'render_gl_video',return_value=False), \
                     patch.object(canvas,'draw_outlined_text') as draw, \
                     patch.object(canvas,'render_gl_overlay') as overlay:
                    canvas.paintGL()
                self.assertEqual(draw.call_args.args[2],text)
                self.assertLess(draw.call_args.args[1].y(),50)
                overlay.assert_not_called()
        finally:install(self.app,previous)

    def test_correct_speed_does_not_cancel_an_unfinished_realtime_worker(self):
        from types import SimpleNamespace
        w=self.window
        w.playback_frame_policy_changed('speed',True);w.reverse_play_check.setChecked(False)
        w.current_frame=1;w.play_start_frame=1
        w.play_start_time=time.perf_counter()-.5;w.play_next_due_time=time.perf_counter()-.01
        w.decode_start_frame=1;w.decode_last_frame=0;w.decode_direction=1
        w.decode_queue.realtime=True;w.decode_queue.produced=False
        w.decode_thread=SimpleNamespace(is_alive=lambda:True,join=lambda **kwargs:None)
        w.playback_state=PlaybackState.PLAYING
        try:
            with patch.object(w,'playback_speed',return_value=4), \
                 patch.object(w,'native_playback_enabled',return_value=False), \
                 patch.object(w,'take_decoded_frame_at_or_before',return_value=None), \
                 patch.object(w,'start_decode_worker') as start:
                w.advance_playback()
                start.assert_not_called()
                self.assertGreater(w.decode_queue.latest_target,24)
        finally:w.decode_thread=None;w.playback_state=PlaybackState.PAUSED

    def test_accurate_request_upgrades_previously_cached_approximate_image(self):
        worker=SeekThumbnailWorker();worker.document=('upgrade',1)
        request=dict(document=worker.document,epoch=0,frame=5,width=16,height=8,accurate=True,expected_pts=.16)
        key=worker.cache_key(request);image=QImage(16,8,QImage.Format_RGB888)
        worker.cache[key]=image
        self.assertIsNone(worker.cached(request,include_base=False))
        worker.exact_cache.add(key)
        self.assertIs(worker.cached(request,include_base=False),image)
        worker.close()

    def test_stationary_hover_is_refined_when_the_picture_index_arrives(self):
        c=self.window.seek_thumbnail
        c.hover(20);c.fine_timer.stop()
        self.assertNotIn('expected_pts',c.current_request)
        self.future.set_result(self.index);self.book.activate()
        c.preload_when_idle()
        self.assertTrue(c.fine_timer.isActive())
        c.fine_timer.stop()
        with patch.object(c.worker,'submit') as submit:
            c.request()
            self.assertEqual(submit.call_args.args[0]['expected_pts'],self.index.raw_pts[19])

    def test_preview_width_validator_and_value_share_the_80_to_999_range(self):
        from PySide6.QtGui import QValidator
        field=self.window.seek_preview_width
        for text in ('80','240','999'):
            self.assertEqual(field.validator().validate(text,0)[0],QValidator.State.Acceptable)
            field.setValue(int(text));self.assertEqual(field.value(),int(text))
        field.setValue(1000);self.assertEqual(field.value(),999)
        self.assertNotEqual(field.validator().validate('1000',0)[0],QValidator.State.Acceptable)

    def test_finished_obsolete_thumbnail_remains_cached_without_replacing_latest_result(self):
        started=Event();release=Event();received=[]
        worker=SeekThumbnailWorker()
        request=dict(document=('reuse',1),path='preview.mp4',epoch=0,width=16,height=8,token=1,ffmpeg=None,seconds=0)
        def decode(request,serial):
            if request['frame']==1:
                started.set();release.wait(1)
            return QImage(16,8,QImage.Format_RGB888)
        worker.completed.connect(lambda result:received.append(result['frame']))
        try:
            with patch.object(worker,'decode',side_effect=decode):
                worker.submit(dict(request,frame=1));self.assertTrue(started.wait(.5))
                worker.submit(dict(request,frame=2));release.set()
                self.pump(lambda:received==[2])
                self.assertIsNotNone(worker.cached(dict(request,frame=1)))
        finally:
            release.set();worker.close()
            if worker.thread is not None:worker.thread.join(1)

    def test_fast_hover_immediately_uses_nearest_baseline_then_replaces_it(self):
        w=self.window;c=w.seek_thumbnail;worker=c.worker
        document=(str(self.path.resolve()),w.video_pts_generation)
        worker.document=document
        for frame,color in ((50,80),(60,160)):
            image=QImage(160,160,QImage.Format_RGB888);image.fill(color)
            worker.base_cache[(self.book.epoch,frame,c.make_request(frame)['width'])]=image
        with patch.object(worker,'submit'):
            c.hover(52);self.assertEqual(c.caption.text(),'Near frame 50 (approximate)')
            c.hover(59);self.assertEqual(c.caption.text(),'Near frame 60 (approximate)')
            c.hover(79);self.assertEqual(c.caption.text(),'Near frame 60 (approximate)')
            image=QImage(160,160,QImage.Format_RGB888)
            worker.cache[(self.book.epoch,79,c.make_request(79)['width'])]=image
            worker.cache_ready.emit(document)
            self.assertEqual(c.caption.text(),'Near frame 79 (approximate)')
        self.assertEqual(w.current_frame,60)

    def test_fast_hover_defers_fine_decode_until_the_latest_target(self):
        index=VideoPtsIndex(str(self.path),self.index.pts,25,True,self.index.raw_pts,(1,21,41))
        self.future.set_result(index)
        c=self.window.seek_thumbnail
        with patch.object(c.worker,'submit') as submit:
            c.hover(38);c.hover(42)
            submit.assert_not_called()
            c.request()
            submit.assert_called_once()
            request=submit.call_args.args[0]
            self.assertEqual(request['frame'],42)
            self.assertTrue(request['accurate'])
            self.assertAlmostEqual(request['seconds'],index.frame_to_pts(42))

    def test_other_window_focus_blocks_hover_and_late_thumbnail_callbacks(self):
        c=self.window.seek_thumbnail
        other=QWidget()
        try:
            c.hover(31)
            request=dict(c.current_request,image=QImage(16,8,QImage.Format_RGB888))
            with patch('ui.seek_thumbnail.QApplication.activeWindow',return_value=other), patch.object(c.popup,'show') as show:
                c.refresh_cached_preview(c.document)
                c.accept(request)
                c.hover(32)
                show.assert_not_called()
                self.assertIsNone(c.frame)
                self.assertFalse(c.popup.isVisible())
        finally:
            other.close()

    def test_idle_preload_spreads_256_pinned_requests_and_does_not_restart_them(self):
        w=self.window;c=w.seek_thumbnail
        pts=tuple(i/25 for i in range(1000))
        self.future.set_result(VideoPtsIndex(str(self.path),pts,25,True,pts,(1,)))
        self.book.active=True;w.slider.setMaximum(1000)
        with patch('ui.seek_thumbnail.resolve_ffmpeg_executable',return_value='ffmpeg'), \
             patch.object(c.worker,'set_baseline',wraps=c.worker.set_baseline) as setup, \
             patch.object(c.worker,'_start'), patch.object(c.worker,'allow_background') as allow:
            c.preload_when_idle()
            requests=setup.call_args.args[0]
            self.assertEqual(len(requests),256)
            self.assertEqual({1,1000},{requests[0]['frame'],requests[1]['frame']})
            self.assertTrue(all(r['width']<=240 and r['height']<=135 for r in requests))
            c.preload_when_idle();setup.assert_called_once()
            self.assertEqual([call.args[0] for call in allow.call_args_list],[True,True])
            with patch.object(w,'playback_is_running',return_value=True):
                c.preload_when_idle()
            allow.assert_called_with(False)

    def test_baseline_is_pinned_separately_from_fine_lru_and_existing_fine_is_promoted(self):
        worker=SeekThumbnailWorker();worker.CACHE_COUNT=2
        request=dict(document=('base',1),path='base.mp4',epoch=0,width=16,height=8,token=1,ffmpeg=None,seconds=0)
        received=[];worker.completed.connect(lambda result:received.append(result['frame']))
        try:
            with patch.object(worker,'decode',side_effect=lambda *args:QImage(16,8,QImage.Format_RGB888)):
                worker.submit(dict(request,frame=1));self.pump(lambda:received==[1])
                worker.set_baseline([dict(request,frame=f) for f in (1,2,3)])
                worker.allow_background(True);self.pump(lambda:len(worker.base_cache)==3)
                for frame in range(4,9):
                    worker.submit(dict(request,frame=frame,accurate=True))
                    self.pump(lambda:received[-1]==frame)
                self.assertEqual(len(worker.cache),2)
                self.assertEqual(len(worker.base_cache),3)
                self.assertIsNotNone(worker.cached(dict(request,frame=1)))
                self.assertFalse(worker.base_pending)
        finally:
            worker.close()
            if worker.thread is not None:worker.thread.join(1)

    def test_thumbnail_raw_rgb_output_needs_no_png_encoder_and_checks_length(self):
        worker=SeekThumbnailWorker()
        request=dict(path='preview.mp4',ffmpeg='ffmpeg',seconds=1,width=2,height=1)
        from types import SimpleNamespace
        process=SimpleNamespace(returncode=0,communicate=lambda timeout:(bytes((255,0,0,0,255,0)),b''))
        with patch('workers.seek_thumbnail.subprocess.Popen',return_value=process) as start:
            image=worker.decode(request,worker.serial)
        self.assertEqual(image.pixelColor(0,0).getRgb(),(255,0,0,255))
        self.assertEqual(image.pixelColor(1,0).getRgb(),(0,255,0,255))
        command=start.call_args.args[0]
        self.assertIn('rawvideo',command);self.assertNotIn('png',command)
        process.communicate=lambda timeout:(b'incomplete',b'Bad frame')
        with patch('workers.seek_thumbnail.subprocess.Popen',return_value=process), self.assertRaisesRegex(ValueError,'Bad frame'):
            worker.decode(request,worker.serial)
        worker.close()

    def test_precise_thumbnail_label_requires_verified_picture_identity(self):
        c=self.window.seek_thumbnail
        c.hover(31)
        request=dict(c.current_request,image=QImage(16,8,QImage.Format_RGB888))
        c.accept(dict(request,exact=True))
        self.assertEqual(c.caption.text(),'Frame 31')
        c.accept(dict(request,exact=False))
        self.assertIn('approximate',c.caption.text())

    def test_thumbnail_checks_decoded_pts_before_removing_approximate_label(self):
        from types import SimpleNamespace
        worker=SeekThumbnailWorker()
        request=dict(path='preview.mp4',ffmpeg='ffmpeg',seconds=.5,width=2,height=1,accurate=True,expected_pts=10.5)
        log=b'[Parsed_showinfo_2] config in time_base: 1/1000\n[Parsed_showinfo_2] n: 0 pts: 10500 pts_time:10.5\n'
        process=SimpleNamespace(returncode=0,communicate=lambda timeout:(bytes(6),log))
        with patch('workers.seek_thumbnail.subprocess.Popen',return_value=process) as start:
            worker.decode(request,worker.serial)
        self.assertTrue(request['exact'])
        self.assertIn('-copyts',start.call_args.args[0])
        process.communicate=lambda timeout:(bytes(6),log.replace(b'10500',b'10499'))
        with patch('workers.seek_thumbnail.subprocess.Popen',return_value=process):
            worker.decode(request,worker.serial)
        self.assertFalse(request['exact'])
        worker.close()

    def test_thumbnail_retries_by_ordinal_if_keyframe_seek_overshoots(self):
        from types import SimpleNamespace
        worker = SeekThumbnailWorker()
        self.addCleanup(worker.close)
        request = dict(path='preview.mts', ffmpeg='ffmpeg', seconds=.52, width=2, height=1,
                       accurate=True, expected_pts=1.54, exact_ordinal=27, seek_pts=1.45)
        overshoot = b'[showinfo] config in time_base: 1/1000\n[showinfo] n: 0 pts: 1680 pts_time:1.68\n'
        first = SimpleNamespace(returncode=0, communicate=lambda timeout: (bytes(6), overshoot))
        exact = SimpleNamespace(returncode=0, communicate=lambda timeout: (bytes((255, 0, 0) * 2), b''))
        with patch('workers.seek_thumbnail.subprocess.Popen', side_effect=[first, exact]) as start:
            image = worker.decode(request, worker.serial)
        seek, ordinal = [call.args[0] for call in start.call_args_list]
        self.assertEqual(seek[seek.index('-ss') + 1], '1.450000000')
        self.assertIn('-seek_timestamp', seek)
        self.assertIn('setpts=PTS+floor(', seek[seek.index('-vf')+1])
        self.assertNotIn('-ss', ordinal)
        self.assertIn('select=eq(n\\,26)', ordinal[ordinal.index('-vf') + 1])
        self.assertTrue(request['exact'])
        self.assertEqual(image.pixelColor(0, 0).red(), 255)

    def test_thumbnail_selects_picture_when_ffprobe_rounds_its_pts_up(self):
        import cv2
        from media.decoding import resolve_ffmpeg_executable
        ffmpeg = resolve_ffmpeg_executable('ffmpeg')
        if not ffmpeg:
            self.skipTest('FFmpeg is required for the timestamp rounding regression')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fractional.avi'
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 30, (32, 24))
            try:
                if not writer.isOpened():
                    self.skipTest('OpenCV MJPEG encoder is unavailable')
                for brightness in (20, 50, 100, 170, 220):
                    writer.write(np.full((24, 32, 3), brightness, np.uint8))
            finally:
                writer.release()
            # Frame 3 starts at 2/30 s, reported by ffprobe as 0.066667 s.
            request = dict(path=str(path), ffmpeg=ffmpeg, seconds=.066667, width=16,
                           height=12, accurate=True, expected_pts=.066667)
            worker = SeekThumbnailWorker()
            self.addCleanup(worker.close)
            image = worker.decode(request, worker.serial)
            self.assertTrue(request['exact'])
            self.assertAlmostEqual(image.pixelColor(8, 6).red(), 100, delta=4)

    def test_hover_does_not_rescan_all_picture_timestamps_on_every_move(self):
        self.future.set_result(self.index);self.book.active=True
        c=self.window.seek_thumbnail
        with patch.object(VideoPtsIndex,'seekable',new_callable=PropertyMock,return_value=True) as seekable:
            for frame in range(1,60):c.make_request(frame,local=False)
            seekable.assert_called_once()

    def test_ctrl_hover_uses_current_visible_crop_and_switches_at_same_frame(self):
        w=self.window;c=w.seek_thumbnail
        w.canvas.set_image(QImage(100,100,QImage.Format_RGB888))
        w.canvas.setFixedSize(100,100);w.canvas.zoom=2.;w.canvas.pan=QPointF(0,0)
        with patch.object(c.worker,'submit'), patch('ui.seek_thumbnail.QApplication.keyboardModifiers',return_value=Qt.KeyboardModifier.NoModifier):
            c.hover(31);token=c.token
            self.assertFalse(c.current_request.get('local'))
        with patch('ui.seek_thumbnail.QApplication.keyboardModifiers',return_value=Qt.KeyboardModifier.ControlModifier):
            c.hover(31)
            self.assertGreater(c.token,token)
            self.assertTrue(c.current_request['local'])
            self.assertEqual(c.current_request['crop'],(25,25,50,50))
            self.assertFalse(c.make_request(1,local=False).get('local'))

    def test_local_previews_keep_separate_view_keys_and_are_evicted_before_full_images(self):
        worker=SeekThumbnailWorker();worker.CACHE_COUNT=2
        received=[];worker.completed.connect(received.append)
        pixels=np.zeros((100,100,3),np.uint8);pixels[:,50:]=(0,255,0)
        request=dict(document=('local',1),epoch=0,width=32,height=32,frame=1,token=1,cached_image=pixels,cached_exact=True)
        try:
            for frame in (1,2):
                worker.submit(dict(request,frame=frame));self.pump(lambda:len(received)==frame)
            local=dict(request,local=True,crop=(50,25,50,50),quad=(50,25,100,25,100,75,50,75),frame=3)
            worker.submit(local);self.pump(lambda:len(received)==3)
            self.assertEqual(received[-1]['image'].pixelColor(16,16).getRgb(),(0,255,0,255))
            self.assertTrue(received[-1]['exact'])
            self.assertEqual(len(worker.cache),2);self.assertFalse(worker.local_cache)
            worker.CACHE_COUNT=8
            worker.submit(local);self.pump(lambda:len(received)==4)
            self.assertIsNotNone(worker.cached(local))
            self.assertIsNone(worker.cached(dict(local,crop=(0,25,50,50))))
            self.assertIsNone(worker.nearest_cached(dict(local,crop=(0,25,50,50))))
        finally:
            worker.close()
            if worker.thread is not None:worker.thread.join(1)

    def pump(self,predicate):
        deadline=time.monotonic()+3
        while not predicate() and time.monotonic()<deadline:
            self.app.processEvents();time.sleep(.005)
        self.assertTrue(predicate())

    def test_hover_thumbnail_reuses_decoded_cache_without_navigation_and_hides(self):
        w=self.window;controller=w.seek_thumbnail
        self.future.set_result(self.index);self.book.active=True
        w.seek_preview_width.setValue(160)
        w.frame_cache[31]=np.full((48,64,3),120,np.uint8)
        with patch.object(controller.worker,'decode',side_effect=AssertionError('cached frame was decoded again')):
            controller.hover(31)
            controller.request()
            self.pump(lambda:controller.picture.pixmap() is not None and not controller.picture.pixmap().isNull())
            self.assertEqual(controller.picture.pixmap().width(),160)
            self.assertEqual(controller.caption.text(),'Frame 31')
            self.assertEqual(w.current_frame,60)
            self.assertEqual(w.slider.value(),1)
            controller.hide()
            self.assertFalse(controller.popup.isVisible())

    def test_thumbnail_pending_index_and_stale_results_do_not_navigate(self):
        w=self.window;controller=w.seek_thumbnail
        with patch.object(controller.worker,'submit') as submit:
            controller.hover(31)
            controller.request()
            submit.assert_called_once()
            self.assertAlmostEqual(submit.call_args.args[0]['seconds'],1.2)
            self.assertIn('Loading',controller.picture.text())
        token=controller.token
        controller.hover(32)
        controller.accept(dict(token=token,frame=31,document=(str(self.path.resolve()),w.video_pts_generation)))
        self.assertNotIn('unavailable',controller.picture.text())
        self.assertEqual(w.current_frame,60)
        w.seek_preview_check.setChecked(False)
        controller.hover(35)
        self.assertFalse(controller.popup.isVisible())

    def test_thumbnail_worker_discards_superseded_decode_and_keeps_only_latest(self):
        started=Event();release=Event();calls=[];received=[]
        pixels=np.zeros((48,160,3),np.uint8).tobytes()
        class Process:
            returncode=None
            def __init__(self,command,**kwargs):
                self.seconds=float(command[command.index('-ss')+1]);calls.append(self.seconds)
                self.done=Event()
                if self.seconds==1:
                    started.set()
                else:
                    self.done.set()
            def poll(self): return self.returncode
            def kill(self):
                self.returncode=-9;self.done.set();release.set()
            def communicate(self,timeout=None):
                self.done.wait(2)
                if self.returncode is None:self.returncode=0
                return pixels,b''
        worker=SeekThumbnailWorker()
        worker.completed.connect(lambda result:received.append(result['frame']))
        request=dict(document=('queue',1),path='queue.mp4',epoch=0,width=160,height=48,token=1,ffmpeg=None,ffprobe=None)
        try:
            with patch('workers.seek_thumbnail.subprocess.Popen',Process):
                worker.submit(dict(request,frame=1,seconds=1.))
                self.assertTrue(started.wait(.5))
                worker.submit(dict(request,frame=2,seconds=2.));worker.submit(dict(request,frame=3,seconds=3.))
                self.assertTrue(release.wait(.5))
                self.pump(lambda:bool(received))
                self.assertEqual(calls[-1],3.);self.assertEqual(received,[3])
        finally:
            worker.close()
            if worker.thread is not None:worker.thread.join(1)

    def test_thumbnail_cache_has_bounded_image_bytes(self):
        worker=self.window.seek_thumbnail.worker
        received=[];worker.completed.connect(lambda result:received.append(result['frame']))
        request=dict(document=('cache',1),path='cache.mp4',epoch=0,width=640,token=1,
                     ffmpeg=None,ffprobe=None,cached_image=np.zeros((64,64,3),np.uint8))
        for frame in range(1,81):
            worker.submit(dict(request,frame=frame))
            self.pump(lambda:len(received)==frame)
        self.assertLessEqual(worker.cache_bytes,worker.CACHE_BYTES)
        self.assertLessEqual(len(worker.cache),worker.CACHE_COUNT)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name)/'gap.mkv'
        self.path.write_bytes(b'test')
        self.window = MainWindow()
        self.window.seek_thumbnail.background_timer.stop()
        active=patch.object(self.window,'isActiveWindow',return_value=True)
        active.start();self.addCleanup(active.stop)
        self.window._recovery_enabled = False
        self.window.session.set_video_info(self.path, fps=25, total_frames=79, width=100, height=100)
        self.window.slider.setMaximum(79)
        self.future = Future()
        self.book = begin_video_timeline(self.path, 25, self.future)
        self.book.remember(60, seconds=2.36)
        self.window.current_frame = 60
        self.window.frame_cache[60] = np.zeros((100, 100, 3), np.uint8)
        pts = tuple(i/25+(.76 if i >= 30 else 0) for i in range(60))
        self.index = VideoPtsIndex(str(self.path), pts, 25, True, pts, (1,))

    def tearDown(self):
        self.window.tracking_controller.cancel()
        self.window.session.dirty = False
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(self.window, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.folder.cleanup()

    def test_publication_keeps_pending_manual_points_and_local_undo(self):
        w = self.window
        b = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        b.put(60, dict(x=10,y=10,w=5,h=5), 'manual_point')
        b.put(60, dict(x=20,y=10,w=5,h=5), 'manual_point')
        w.tracking_controller.previous_selection = (set(), None)
        w.tracking_controller.buffer = b
        w.tracking_controller.session = w.session
        w.tracking_controller.manual_recovery_frame = 60
        self.future.set_result(self.index)
        w.reconcile_picture_timeline(self.book, self.index)
        self.assertTrue(self.book.active)
        self.assertEqual(w.current_frame, 41)
        self.assertIn(41, w.frame_cache)
        self.assertEqual(w.tracking_controller.buffer.undo(), 41)
        self.assertEqual(w.tracking_controller.buffer.rows[41]['x'], 10)
        self.assertIsNone(w.tracking_controller.manual_recovery_frame)

    def test_endpoint_drafts_follow_the_verified_picture_index(self):
        w = self.window
        for fields in (w.anchor_field_edits['a'], w.swap_field_edits['begin']):
            fields['frame'].setText('60')
        w.anchor_a = {'frame':60, 'track_id':1}
        w.swap_a = {'frame':60, 'id_a':1, 'id_b':2}
        w.reconcile_picture_timeline(self.book, self.index)
        self.assertEqual(w.anchor_field_edits['a']['frame'].text(), '41')
        self.assertEqual(w.swap_field_edits['begin']['frame'].text(), '41')
        self.assertEqual(w.anchor_a['frame'], 41)
        self.assertEqual(w.swap_a['frame'], 41)

    def test_unresolved_staged_state_does_not_partially_publish_history(self):
        from media.video_timeline import UnresolvedPicture
        w = self.window
        b = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        b.put(60, dict(x=10,y=10,w=5,h=5), 'manual_point')
        w.session.add_command(b.command())
        w.tracking_controller.blocked_frame = 59
        self.book.identities[59] = {'unresolved': 59}
        with self.assertRaises(UnresolvedPicture):
            w.reconcile_picture_timeline(self.book, self.index)
        self.assertEqual(w.session.working_df.frame.tolist(), [60])
        self.assertFalse(self.book.active)
        self.assertEqual(w.current_frame, 60)

    def test_detached_manual_history_uses_its_own_working_rows(self):
        w = self.window
        first = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        first.put(60, dict(x=10, y=10, w=5, h=5), 'manual_point')
        w.session.add_command(first.command())
        w.manual_undo_stack.append(w.manual_state_snapshot(include_session_replay_state=True))
        self.book.remember(20, ordinal=20)
        second = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        second.put(20, dict(x=20, y=10, w=5, h=5), 'manual_point')
        w.session.add_command(second.command())
        w.reconcile_picture_timeline(self.book, self.index)
        self.assertEqual(w.session.track_frames(1), [20, 41])
        w.restore_manual_state(w.manual_undo_stack[-1])
        self.assertEqual(w.session.track_frames(1), [41])

    def test_camera_only_history_never_gains_annotation_snapshot(self):
        w = self.window
        snapshot = w.camera_state_snapshot(include_session_df=False)
        self.assertNotIn('session_working_df', snapshot)
        w.camera_undo_stack.append(snapshot)
        point = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        point.put(60, dict(x=10, y=10, w=5, h=5), 'manual_point')
        w.session.add_command(point.command())
        w.reconcile_picture_timeline(self.book, self.index)
        mapped = w.camera_undo_stack[-1]
        self.assertNotIn('session_working_df', mapped)
        w.restore_camera_state(mapped)
        self.assertEqual(w.session.track_frames(1), [41])

    def test_pending_index_keeps_the_requested_playback_policy(self):
        w = self.window
        for active in (False, True):
            if active:
                self.book.activate()
            for policy, no_drop in (('speed', False), ('complete', True)):
                with self.subTest(active=active, policy=policy), \
                        patch.object(w, 'playback_frame_policy', return_value=policy):
                    self.assertEqual(w.playback_preserves_every_frame(), no_drop)

    def test_nominal_time_index_is_reused_and_refreshes_with_video_parameters(self):
        w = self.window
        w.video_pts_index = None
        w.session.total_frames = 266424
        with patch.object(VideoPtsIndex, 'fallback', wraps=VideoPtsIndex.fallback) as build:
            first = w.active_video_pts_index()
            for _ in range(20):
                self.assertIs(w.active_video_pts_index(), first)
                self.assertAlmostEqual(w.frame_to_video_pts(26), 1.)
                self.assertEqual(w.video_pts_to_frame(1.), 26)
            self.assertEqual(build.call_count, 1)
            w.session.fps = 50
            second = w.active_video_pts_index()
            self.assertIsNot(second, first)
            self.assertAlmostEqual(w.frame_to_video_pts(26), .5)
            w.session.total_frames = 100
            self.assertEqual(w.active_video_pts_index().frame_count, 100)
            w.session.video_path = Path('another.mp4')
            self.assertNotEqual(w.active_video_pts_index().video_path, second.video_path)
            self.assertEqual(build.call_count, 4)

    def test_pending_native_playback_records_the_picture_timestamp_for_edits(self):
        from types import SimpleNamespace
        w = self.window
        w.mpv_gl_renderer = SimpleNamespace(get_double_property=lambda name: 2.36)
        w.set_playback_state(PlaybackState.PLAYING)
        with patch.object(w, 'playback_frame_policy', return_value='speed'):
            frame = w.mpv_gl_frame_from_time()
        self.assertEqual(frame, 60)
        self.assertEqual(self.book.reference(frame), {'seconds': 2.36})
        point = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        point.put(frame, dict(x=20, y=10, w=5, h=5), 'manual_point')
        w.session.add_command(point.command())
        reconcile_session(w.session, self.book, self.index)
        self.assertEqual(w.session.track_frames(1), [41])

    def test_pending_cpu_correct_speed_selects_by_wall_clock_and_can_drop_frames(self):
        w = self.window
        w.current_frame = 1
        w.play_start_frame = 1
        w.play_start_time = 100.
        w.play_next_due_time = .001
        w.set_playback_state(PlaybackState.PLAYING)
        frame = np.zeros((8, 8, 3), np.uint8)
        with (
            patch.object(w, 'playback_frame_policy', return_value='speed'),
            patch.object(w, 'native_playback_enabled', return_value=False),
            patch.object(w, 'mpv_gl_playback_enabled', return_value=False),
            patch.object(w, 'playback_speed', return_value=1.),
            patch('ui.playback.time.perf_counter', return_value=101.),
            patch.object(w, 'take_decoded_frame_at_or_before', return_value=(26, frame)) as dropped,
            patch.object(w, 'take_decoded_frame') as no_drop,
            patch.object(w, 'show_frame') as display,
        ):
            w.advance_playback()
        dropped.assert_called_once_with(26)
        no_drop.assert_not_called()
        display.assert_called_once_with(26, update_panels=False)

    def test_cpu_correct_speed_warmup_advances_from_the_visible_first_frame(self):
        w = self.window
        w.current_frame = 1
        w.decode_start_frame = 1
        w.decode_queue.forward_warmup = True
        w.play_next_due_time = .001
        frame = np.zeros((8, 8, 3), np.uint8)
        w.decode_queue.put((1, frame))
        w.decode_queue.put((2, frame))
        w.set_playback_state(PlaybackState.PLAYING)
        with (
            patch.object(w, 'native_playback_enabled', return_value=False),
            patch.object(w, 'playback_frame_policy', return_value='speed'),
            patch.object(w, 'show_frame') as display,
        ):
            w.advance_playback()
        self.assertFalse(w.decode_queue.forward_warmup)
        display.assert_called_once_with(2, update_panels=False)

    def test_play_while_seek_pending_preserves_requested_target(self):
        w = self.window
        w.current_frame = 1
        w.set_playback_state(PlaybackState.SEEKING)
        w.exact_paused_pending_frame = 60
        w.exact_paused_return_state = PlaybackState.PAUSED
        with patch.object(w, 'finish_tracking', return_value=True), patch.object(w, 'start_decode_worker') as start:
            w.toggle_play()
        self.assertEqual(w.exact_paused_pending_frame, 60)
        self.assertEqual(w.exact_paused_return_state, PlaybackState.PLAYING)
        start.assert_not_called()

    def test_index_completion_preserves_play_during_a_native_seek(self):
        w = self.window
        w.mpv_gl_pending_frame = 60
        w.mpv_gl_pending_return_state = PlaybackState.PLAYING
        w.mpv_gl_resume_after_seek = True
        w.set_playback_state(PlaybackState.SEEKING)
        with (
            patch.object(w, 'native_playback_enabled', return_value=True),
            patch.object(w, 'playback_preserves_every_frame', return_value=False),
            patch.object(w, 'request_exact_paused_frame') as request,
            patch.object(w, 'show_frame'),
        ):
            w.reconcile_picture_timeline(self.book, self.index)
        self.assertIsNone(w.mpv_gl_pending_frame)
        self.assertTrue(w.mpv_gl_resume_after_seek)
        request.assert_called_once_with(41, update_panels=True, step_seek=False,
                                        source='index-ready', return_state=PlaybackState.PLAYING)

    def test_step_burst_accumulates_from_inflight_target_and_only_decodes_latest(self):
        w=self.window;w.exact_paused_pending_frame=61
        with patch.object(w.exact_paused_decoder,'cancel') as cancel, patch.object(w,'request_exact_paused_frame') as request:
            w.queue_mpv_gl_step(1)
            w.queue_mpv_gl_step(1)
            w.queue_mpv_gl_step(10)
            self.assertEqual(w.mpv_gl_queued_frame,73)
            self.assertEqual(w.exact_paused_pending_frame,61)
            cancel.assert_not_called()
            request.assert_not_called()
            w.mpv_gl_step_timer.stop();w.flush_mpv_gl_step()
            self.assertEqual(request.call_args.args[0],73)
            self.assertEqual(request.call_count,1)

    def test_identical_exact_target_does_not_restart_decoder(self):
        w=self.window;w.exact_paused_pending_frame=60;w.exact_paused_update_panels=False
        with patch.object(w.exact_paused_decoder,'request') as request:
            w.request_exact_paused_frame(60,update_panels=True,step_seek=False,source='ordinal-navigation',sync_native=False,return_state=PlaybackState.PLAYING)
            request.assert_not_called()
        self.assertTrue(w.exact_paused_update_panels)
        self.assertEqual(w.exact_paused_return_state,PlaybackState.PLAYING)

    def test_correct_speed_cpu_exact_result_preserves_wall_clock(self):
        w=self.window;w.exact_paused_generation=10;w.exact_paused_pending_frame=31
        w.exact_paused_return_state=PlaybackState.PLAYING
        with patch.object(w,'show_frame'), patch.object(w,'mpv_gl_playback_enabled',return_value=False), patch.object(w,'playback_preserves_every_frame',return_value=False), patch.object(w,'reset_playback_clock') as reset, patch.object(w,'schedule_next_playback_tick') as schedule:
            w.handle_exact_paused_frame_ready(10,31,np.zeros((8,8,3),np.uint8),'')
            reset.assert_not_called();schedule.assert_called_once()
        w.timer.stop();w.set_playback_state(PlaybackState.PAUSED)

    def test_play_during_paused_cpu_seek_starts_the_worker_at_the_confirmed_picture(self):
        w = self.window
        w.set_playback_state(PlaybackState.SEEKING)
        w.exact_paused_generation = 10
        w.exact_paused_pending_frame = 31
        w.toggle_play()
        with patch.object(w, 'mpv_gl_playback_enabled', return_value=False), patch.object(w, 'show_frame'), \
                patch.object(w, 'start_decode_worker') as start:
            w.handle_exact_paused_frame_ready(10, 31, np.zeros((8, 8, 3), np.uint8), '')
            start.assert_called_once_with(32)
            self.assertEqual(w.play_start_frame, 31)
        w.timer.stop(); w.set_playback_state(PlaybackState.PAUSED)

    def test_restarted_playback_worker_cannot_clear_the_old_cancellation(self):
        w=self.window;started=[Event(),Event()];release=Event();stops=[];outputs=[]
        def decode(path,start,maximum,stop,output,*options):
            stops.append(stop);outputs.append(output);started[len(stops)-1].set();release.wait(1)
        try:
            with patch.object(w,'decode_worker_loop',side_effect=decode):
                w.start_decode_worker(1);self.assertTrue(started[0].wait(.5))
                w.start_decode_worker(10);self.assertTrue(started[1].wait(.5))
                self.assertTrue(stops[0].is_set())
                self.assertIsNot(stops[0],stops[1])
                self.assertFalse(stops[1].is_set())
                outputs[0].put((1,np.zeros((8,8,3),np.uint8)))
                w.drain_decode_queue();self.assertFalse(w.decoded_frame_buffer)
                w.stop_decode_worker();self.assertTrue(stops[1].is_set())
        finally:
            release.set()

    def test_actual_playback_rate_counts_new_presented_frames_and_stops_when_hidden(self):
        w=self.window
        with patch.object(w,'playback_metrics_visible',return_value=True), patch('ui.playback.time.perf_counter',return_value=10):
            w.canvas.last_painted_frame=1;w.note_video_presented();w.note_video_presented()
            for frame in range(2,27):
                w.canvas.last_painted_frame=frame;w.note_video_presented()
        with patch.object(w,'playback_metrics_visible',return_value=True), patch('ui.playback.time.perf_counter',return_value=11):
            w.refresh_playback_rate()
        self.assertEqual(w.playback_rate_label.text(),'25.00 fps / 1.00×')
        with patch.object(w,'playback_metrics_visible',return_value=False):
            w.refresh_playback_rate()
        self.assertEqual(w.playback_rate_label.text(),'')
        self.assertFalse(w._playback_rate_started)

    def test_save_and_export_are_queued_without_stopping_editing(self):
        self.assertTrue(self.window.defer_until_picture_index('save_annotations_as'))
        self.assertTrue(self.window.defer_until_picture_index('save_annotations_as'))
        self.assertTrue(self.window.defer_until_picture_index('export_video'))
        self.assertEqual(self.window._pending_index_outputs, ['save_annotations_as', 'export_video'])
        self.book.activate()
        self.assertFalse(self.window.defer_until_picture_index('save_annotations_as'))


    def test_index_progress_allows_estimated_edits_but_waits_to_export(self):
        w = self.window
        w.video_pts_future = self.future
        w.video_pts_future_generation = w.video_pts_generation
        self.future.progress = {"stage": "scanning", "frames": 40}
        w.update_index_interface()
        self.assertTrue(w.edit_tab_widget.isEnabled())
        self.assertTrue(w.tracking_controller.panel.isEnabled())
        self.assertTrue(w.ids_table_widget.isEnabled())
        self.assertTrue(w.save_btn.isEnabled())
        self.assertTrue(w.require_video_index())
        self.assertIn("40", w.processing_label.text())
        self.assertEqual(w.processing_bar.maximum(), 100)
        self.assertEqual(w.processing_bar.value(), 50)
        self.assertFalse(w.export_btn.isEnabled())
        w.show_frame(60, frame_override=np.zeros((100,100,3),np.uint8))
        self.assertTrue(w.canvas.overlay_display_enabled)
        self.future.set_result(self.index)
        w.poll_video_pts_index()
        self.assertTrue(self.book.active)
        self.assertTrue(w.edit_tab_widget.isEnabled())
        self.assertTrue(w.tracking_controller.panel.isEnabled())
        self.assertTrue(w.save_btn.isEnabled())
        self.assertNotIn("video-index", w._processing_jobs)
        w.show_frame(41, frame_override=np.zeros((100,100,3),np.uint8))
        self.assertTrue(w.canvas.overlay_display_enabled)

    def test_index_failure_keeps_edits_blocked_and_exposes_retry(self):
        w = self.window
        w.video_pts_future = self.future
        w.video_pts_future_generation = w.video_pts_generation
        self.future.set_exception(RuntimeError("decoder unavailable"))
        w.poll_video_pts_index()
        self.assertFalse(w.edit_tab_widget.isEnabled())
        self.assertFalse(w.index_retry_btn.isHidden())
        self.assertIn("decoder unavailable", w.processing_label.toolTip())
        self.assertFalse(w.require_video_index())

    def test_missing_index_tool_reports_the_error_without_allowing_edits(self):
        w = self.window
        with patch("ui.playback.resolve_ffprobe_executable", return_value=None):
            w.start_video_pts_index_build(self.path)
        self.assertTrue(w.video_index_pending())
        self.assertFalse(w.edit_tab_widget.isEnabled())
        self.assertFalse(w.index_retry_btn.isHidden())
        self.assertIsNone(w.video_pts_future)
        self.assertFalse(w.video_pts_poll_timer.isActive())


    def test_verified_prefix_shows_annotations_and_hud_before_the_complete_index(self):
        w = self.window
        self.future.partial_raw_pts = list(self.index.raw_pts[:45])
        self.future.partial_valid = True
        self.book.remember(41, seconds=2.36)
        w.update_index_interface()
        self.assertTrue(w.edit_tab_widget.isEnabled())
        self.assertEqual(w.video_pts_to_frame(2.36), 41)
        self.assertAlmostEqual(w.frame_to_video_pts(41), 2.36)
        w.frame_cache[41] = np.zeros((100,100,3),np.uint8)
        w.current_frame = 41
        w.canvas.overlay_display_enabled = False
        w.video_pts_future = self.future
        w.poll_video_pts_index()
        self.assertTrue(w.canvas.overlay_display_enabled)
        self.book.remember(78)
        w.show_frame(78, frame_override=np.zeros((100,100,3),np.uint8))
        self.assertFalse(w.canvas.overlay_display_enabled)
        self.assertFalse(w.require_video_index())

    def test_monotone_timeline_mapping_reuses_timestamps_without_per_frame_objects(self):
        mapper = self.book.mapper(self.index)
        self.assertIs(mapper.times, self.index.raw_pts)
        self.assertEqual(mapper({"seconds": 2.36}), 41)



    def test_index_finishing_during_annotation_loading_restores_the_save_buttons(self):
        from PySide6.QtCore import QTimer
        from workers.document_load import DocumentLoadJob
        w = self.window
        w.video_pts_future = self.future
        w.video_pts_future_generation = w.video_pts_generation
        w.update_index_interface()
        self.assertTrue(w.save_btn.isEnabled())
        def complete():
            self.future.set_result(self.index)
            w.poll_video_pts_index()
        QTimer.singleShot(0, complete)
        w.wait_document_load(DocumentLoadJob(lambda cancelled:time.sleep(.05)),
            getattr(w,"_document_load_generation",0))
        self.assertTrue(self.book.active)
        self.assertTrue(w.save_btn.isEnabled())
        self.assertTrue(w.edit_tab_widget.isEnabled())



if __name__ == '__main__':
    unittest.main()
