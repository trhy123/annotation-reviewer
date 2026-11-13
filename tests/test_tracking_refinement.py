import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import copy,time,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import cv2
import numpy as np
import pandas as pd
from PySide6.QtCore import Qt,QEvent,QPoint,QPointF
from PySide6.QtGui import QWheelEvent,QKeyEvent,QPixmap,QImage,QMouseEvent
from PySide6.QtWidgets import QApplication
from tracking.tracking_models import TrackingBuffer
from tracking.tracking_matcher import Match
from tracking.trajectory_edit import transform_positions
from ui.window import MainWindow
from ui.tracking_widgets import TemplatePreview
import test_tracking_interactive as fixtures
from test_tracking_pose import scene,pattern


class RefinementTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:setattr(cls,'app',QApplication.instance() or QApplication([])))
    setUp=fixtures.TrackingInteractiveTests.setUp
    tearDown=fixtures.TrackingInteractiveTests.tearDown
    mouse=fixtures.TrackingInteractiveTests.mouse
    populate=fixtures.TrackingInteractiveTests.populate
    result=fixtures.TrackingInteractiveTests.result

    def pump(self,condition):
        deadline=time.monotonic()+10
        while not condition() and time.monotonic()<deadline:
            self.app.processEvents();time.sleep(.005)
        self.assertTrue(condition(),'background request timed out')

    def fail_auto(self):
        result=self.result(2)
        result.update(box=None,match=Match(94,71,.4,.35,.05),stop=True,search_box=dict(x=90,y=70,w=90,h=90))
        self.ctrl.running=True
        with patch.object(self.ctrl,'display',side_effect=lambda frame,image:setattr(self.window,'current_frame',frame)):
            self.ctrl.accept(result)
        self.assertFalse(self.ctrl.running)
        self.assertEqual(self.ctrl.failure['frame'],2)

    def test_trajectory_can_preview_and_commit_negative_coordinates(self):
        self.populate()
        tp = self.window.trajectory_panel
        tp.curve_start.setValue(1)
        tp.curve_end.setValue(9)
        self.ctrl.start_curve()
        preview = self.ctrl.curve_preview
        preview.move(1, 'point', (35, -20))
        self.window.tracking_input.update_curve_geometry()
        screen = self.window.tracking_input.point(35, -20)
        np.testing.assert_allclose(self.window.tracking_input.curve_screen_points[0, 1:],
                                   (screen.x(), screen.y()), atol=1)
        self.ctrl.apply_curve()
        self.assertAlmostEqual(self.window.session.frame_rows(1).iloc[0].y, -20)

    def test_template_selection_cancelled_by_manual_point_preserves_ready_bank(self):
        self.ctrl.arm_keyframe()
        self.assertFalse(self.ctrl.template_ready)
        self.ctrl.quick_correct(70,60)
        self.assertTrue(self.ctrl.template_ready)
        self.assertEqual(len(self.ctrl.engine.templates),1)
        with patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.start_auto()
        self.assertEqual(submit.call_args.args[0]['action'],'match')

    def test_failure_exposes_template_and_search_boxes_on_failed_frame(self):
        self.fail_auto()
        self.assertEqual(self.ctrl.template_box['x'],94)
        self.assertEqual(self.ctrl.search_box(),dict(x=90,y=70,w=90,h=90))
        image=QImage(720,560,QImage.Format.Format_RGB32)
        from PySide6.QtGui import QPainter
        painter=QPainter(image)
        try:
            with patch.object(self.window.tracking_input,'paint_box') as draw:
                self.window.tracking_input.paint(painter)
            self.assertEqual(draw.call_count,2)
        finally:painter.end()

    def test_plain_click_corrects_guided_low_score_or_missing_match_without_resuming(self):
        for missing in (False, True):
            self.ctrl.pause()
            self.ctrl.manual_active=False
            self.ctrl.last_display_time=0
            self.window.current_frame=1
            self.fail_auto()
            if missing:self.ctrl.failure['match']=None
            self.panel.guided.setChecked(True)
            with patch.object(self.ctrl.worker,'submit') as submit,patch.object(self.ctrl,'start_auto') as resume:
                self.mouse(QEvent.MouseButtonPress,70,60)
                self.mouse(QEvent.MouseButtonRelease,70,60)
            self.assertEqual((self.ctrl.buffer.rows[2]['x'],self.ctrl.buffer.rows[2]['y']),(70.,60.))
            self.assertIn('recovery',submit.call_args.args[0])
            self.assertTrue(self.ctrl.manual_active)
            self.assertFalse(self.ctrl.running)
            resume.assert_not_called()

    def test_guided_recovery_waits_for_hold_and_processes_unmarked_next_frame(self):
        self.fail_auto()
        self.panel.guided.setChecked(True)
        for frame in (2,3):
            self.window.current_frame=frame
            with patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.quick_correct(70,60)
            request=submit.call_args.args[0]
            result=dict(request,engine=copy.deepcopy(self.ctrl.engine),box=dict(x=70,y=60,w=32,h=24),
                match=Match(70,60,.95,.1,.85),stop=False,image=scene(pattern()))
            with patch.object(self.ctrl,'display'):self.ctrl.accept(result)
        self.assertFalse(self.ctrl.manual_active)
        self.assertFalse(self.ctrl.running)
        self.window.current_frame=4
        with patch.object(self.ctrl.worker,'submit') as submit:self.mouse(QEvent.MouseButtonPress,70,60)
        self.assertTrue(self.ctrl.running)
        self.assertEqual(submit.call_args.args[0]['frame'],4)
        self.mouse(QEvent.MouseButtonRelease,70,60)
        self.assertFalse(self.ctrl.running)

    def test_two_consecutive_manual_confirmations_resume_and_amend_each_step(self):
        self.fail_auto()
        self.panel.auto_next.setChecked(False)
        for frame in (2,3):
            self.window.current_frame=frame
            previous_frame=self.ctrl.engine.predictor.frame
            with patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.quick_correct(70,60)
            request=submit.call_args.args[0]
            self.assertEqual((request['action'],request['frame']),('match',frame))
            self.assertEqual(request['engine'].predictor.frame,previous_frame)
            steps=len(self.ctrl.buffer.undo_steps)
            engine=copy.deepcopy(request['engine']);engine.correct_position(71,61,frame)
            result=dict(request,engine=engine,box=dict(x=71,y=61,w=32,h=24),match=Match(71,61,.9,.1,.8),stop=False,image=scene(pattern()))
            with patch.object(self.ctrl,'display'),patch.object(self.ctrl,'tick') as tick:self.ctrl.accept(result)
            self.assertEqual(self.ctrl.running,frame==3)
            self.assertEqual(tick.call_count,int(frame==3))
            self.assertEqual(len(self.ctrl.buffer.undo_steps),steps)
            self.assertEqual(self.ctrl.buffer.rows[frame]['x'],70)
        self.assertFalse(self.ctrl.manual_active)
        self.assertIsNone(self.ctrl.failure)
        self.ctrl.buffer.undo();self.assertNotIn(3,self.ctrl.buffer.rows)

    def test_recovery_requires_directional_consecutive_frames_and_waits_for_alt_release(self):
        self.fail_auto()
        self.panel.reverse.setChecked(True)
        for frame in (8,8,6,5):
            self.window.current_frame=frame
            with patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.alt_point(70,60)
            request=submit.call_args.args[0]
            engine=copy.deepcopy(request['engine']);engine.correct_position(70,60,frame)
            result=dict(request,engine=engine,box=dict(x=70,y=60,w=32,h=24),
                match=Match(70,60,.95,.1,.85),stop=False,image=scene(pattern()))
            with patch.object(self.ctrl,'display'):self.ctrl.accept(result)
            self.assertFalse(self.ctrl.running)
            self.assertEqual(self.ctrl.alt_state['running'],frame==5)
        with patch.object(self.ctrl,'start_auto') as start:self.ctrl.end_alt()
        start.assert_called_once_with(from_keyboard=False)
        self.assertIsNone(self.ctrl.alt_state)

    def test_failed_or_distant_retry_keeps_manual_point_and_allows_second_click(self):
        self.fail_auto()
        for x,box,score in ((70,None,.3),(80,dict(x=140,y=100,w=9,h=9),.95)):
            with patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.quick_correct(x,60)
            request=submit.call_args.args[0]
            result=dict(request,engine=copy.deepcopy(self.ctrl.engine),box=box,match=Match(140,100,score,.1,score-.1),stop=box is None,image=scene(pattern()))
            with patch.object(self.ctrl,'display'):self.ctrl.accept(result)
            self.assertFalse(self.ctrl.running)
            self.assertEqual(self.ctrl.buffer.rows[2]['x'],x)
            self.assertEqual(self.ctrl.engine.box['x'],x)
            self.assertIsNotNone(self.ctrl.failure)

    def test_auto_next_advances_even_when_manual_retry_still_fails(self):
        self.fail_auto();self.panel.auto_next.setChecked(True)
        with patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.quick_correct(70,60)
        request=submit.call_args.args[0]
        result=dict(request,engine=copy.deepcopy(self.ctrl.engine),box=None,match=Match(70,60,.3,.2,.1),stop=True,image=scene(pattern()))
        with patch.object(self.ctrl,'display'),patch.object(self.ctrl.worker,'submit') as submit:
            self.ctrl.accept(result)
        decode=submit.call_args.args[0]
        self.assertEqual((decode['action'],decode['frame'],decode['resume_match']),('decode',3,False))
        self.assertEqual(self.ctrl.buffer.rows[2]['x'],70)
        with patch.object(self.ctrl,'display',side_effect=lambda f,image:setattr(self.window,'current_frame',f)):
            self.ctrl.accept(dict(decode,image=scene(pattern())))
        self.assertEqual(self.window.current_frame,3);self.assertFalse(self.ctrl.running)

    def test_auto_next_displays_next_frame_before_occupied_point_pause(self):
        self.fail_auto();self.panel.auto_next.setChecked(True)
        self.ctrl.manual_recovery_frame=1
        self.ctrl.buffer.put(3,dict(x=75,y=60,w=9,h=9),'manual_point')
        with patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.quick_correct(70,60)
        request=submit.call_args.args[0]
        result=dict(request,engine=copy.deepcopy(self.ctrl.engine),box=dict(x=70,y=60,w=9,h=9),match=Match(70,60,.95,.1,.85),stop=False,image=scene(pattern()))
        with patch.object(self.ctrl,'display'),patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.accept(result)
        decode=submit.call_args.args[0];self.assertTrue(decode['resume_match'])
        with patch.object(self.ctrl,'display',side_effect=lambda f,image:setattr(self.window,'current_frame',f)),patch.object(self.ctrl.worker,'submit') as submit:
            self.ctrl.accept(dict(decode,image=scene(pattern())))
        self.assertEqual(self.window.current_frame,3);self.assertEqual(self.ctrl.blocked_frame,3)
        self.assertFalse(self.ctrl.running);submit.assert_not_called()

    def test_auto_next_failure_respects_reverse_and_video_boundary(self):
        self.fail_auto();self.panel.reverse.setChecked(True);self.panel.auto_next.setChecked(True)
        with patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.quick_correct(70,60)
        self.assertEqual(submit.call_args.args[0]['advance_after'],1)
        self.window.current_frame=1
        with patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.quick_correct(70,60)
        self.assertIsNone(submit.call_args.args[0]['advance_after'])

    def test_pending_box_has_two_equal_width_diagonals_in_qt_and_gl(self):
        self.ctrl.quick_correct(70,60)
        from PySide6.QtGui import QPainter
        image=QImage(720,560,QImage.Format.Format_RGB32)
        painter=QPainter(image)
        try:
            with patch.object(painter,'drawLine') as lines:self.window.tracking_input.paint(painter)
            self.assertEqual(lines.call_count,2)
            a,b=lines.call_args_list
            self.assertEqual((a.args[0]+a.args[1])/2,(b.args[0]+b.args[1])/2)
        finally:painter.end()
        packet=self.window.tracking_input.track_packet()
        np.testing.assert_allclose(packet.trail_segments[-2],packet.rects[0])
        np.testing.assert_allclose(packet.trail_segments[-1],packet.rects[0][[0,3,2,1]])
        np.testing.assert_allclose(packet.trail_widths[-2:],packet.widths[0])

    def test_overwrite_reanchors_on_current_frame_not_future_bad_point(self):
        self.populate()
        self.ctrl.buffer.put(8,dict(x=150,y=100,w=9,h=9),'template_track')
        self.ctrl.engine.correct_position(150,100,8)
        self.ctrl.engine.template[:]=0
        self.window.current_frame=3;self.panel.overwrite.setChecked(True)
        with patch.object(self.ctrl.worker,'submit') as submit:self.ctrl.start_auto()
        request=submit.call_args.args[0]
        self.assertEqual(request['frame'],4)
        self.assertEqual(self.ctrl.engine.box['x'],45)
        self.assertEqual(self.ctrl.engine.predictor.frame,3)
        np.testing.assert_array_equal(self.ctrl.engine.template,self.ctrl.engine.original)

    def test_alt_click_from_another_page_marks_on_that_click(self):
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        self.mouse(QEvent.Type.MouseButtonPress,60,55,Qt.KeyboardModifier.AltModifier)
        self.assertEqual(self.ctrl.buffer.rows[1]['x'],60)
        self.assertIs(self.window.command_mode_tabs.currentWidget(),self.window.edit_tab_widget)
        self.assertTrue(self.ctrl.manual_active)

    def test_modifiers_and_click_outside_video_never_arm_or_switch(self):
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        event=QKeyEvent(QEvent.Type.KeyPress,Qt.Key.Key_Shift,Qt.KeyboardModifier.AltModifier)
        self.app.sendEvent(self.window.canvas,event)
        self.mouse(QEvent.Type.MouseButtonPress,-100,-100,Qt.KeyboardModifier.AltModifier|Qt.KeyboardModifier.ShiftModifier)
        self.assertFalse(self.ctrl.armed)
        self.assertIs(self.window.command_mode_tabs.currentWidget(),self.window.edit_tab_widget)

    def test_template_recapture_hides_old_qt_and_gl_draft_boxes(self):
        self.ctrl.quick_correct(70,60)
        self.ctrl.arm_keyframe()
        self.assertEqual(len(self.window.tracking_input.track_packet().rects),0)
        with patch.object(self.ctrl.worker,'submit'):
            self.ctrl.set_keyframe(dict(x=90,y=70,w=20,h=20))
        self.assertEqual(len(self.window.tracking_input.track_packet().rects),0)
        self.assertEqual(self.window.tracking_hidden_ids(1),(1,))

    def test_delete_range_is_nonmodal_and_one_local_undo(self):
        self.populate();self.window.show_tracking_delete_range()
        self.assertIsNone(QApplication.activeModalWidget())
        self.window._tracking_delete_edit.setText('3-6')
        bands=self.window.slider.extra_bands
        self.assertEqual(bands[0],([(1,9)],(40,210,80),10))
        self.assertEqual(bands[1],([(3,6)],(0,0,0),15))
        self.assertEqual(bands[2],([(3,6)],(255,40,40),20))
        self.window.current_frame=5;self.window.set_navigation_widgets_to_frame(5)
        self.window.apply_tracking_delete_range()
        self.assertEqual(set(self.ctrl.buffer.rows),{1,2,7,8,9})
        self.assertEqual(len(self.ctrl.buffer.undo_steps),10)
        self.ctrl.buffer.undo();self.assertEqual(set(self.ctrl.buffer.rows),set(range(1,10)))
        self.ctrl.buffer.undo(redo=True);self.assertNotIn(4,self.ctrl.buffer.rows)

    def test_delete_includes_committed_rows_and_does_not_block_retracking(self):
        self.populate();self.ctrl.finish()
        self.window._tracking_approved_id=(id(self.window.session),int(self.window._annotation_revision),1)
        self.ctrl.begin('Manual');self.ctrl.delete_ranges([(3,5)])
        self.assertEqual(self.ctrl.buffer.deleted,{3,4,5})
        self.ctrl.buffer.undo();self.assertFalse(self.ctrl.buffer.deleted)
        self.ctrl.buffer.undo(redo=True);self.ctrl.finish()
        self.assertEqual(set(self.window.session.track_frames(1)),{1,2,6,7,8,9})
        self.window.undo();self.assertEqual(set(self.window.session.track_frames(1)),set(range(1,10)))

    def test_tracking_selection_and_bands_survive_frames_without_committed_rows(self):
        self.populate();self.window.selected_track_ids.clear();self.window.active_track_id=None
        self.window.update_tracking_timeline()
        self.assertIn(1,self.window.selected_track_ids)
        self.assertEqual(self.window.slider.id_ranges,[(1,9)])
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        self.window.edit_tabs.setCurrentWidget(self.window.trajectory_panel)
        self.window.id_edit.setText('1')
        self.panel.curve_start.setValue(8);self.panel.curve_end.setValue(2)
        self.window.update_slider_marks()
        self.assertEqual(self.window.slider.extra_bands,[([(2,8)],(255,130,40),10)])
        self.window.edit_tabs.setCurrentIndex(0);self.window.update_slider_marks()
        self.assertEqual(self.window.slider.extra_bands,[])

    def test_tracking_band_seek_keeps_pending_points_and_pauses_auto(self):
        self.populate()
        self.window.refresh_bounds()
        slider=self.window.slider
        slider.resize(1020,52)
        before=copy.deepcopy(self.ctrl.buffer.rows)
        self.ctrl.running=True
        for kind,frame in ((QEvent.Type.MouseButtonPress,5),(QEvent.Type.MouseButtonRelease,9)):
            point=QPointF(slider.x_for_frame(frame),slider.height()//2+10)
            event=QMouseEvent(kind,point,point,Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton if kind==QEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier)
            self.app.sendEvent(slider,event)
        self.assertEqual(self.window.current_frame,5)
        self.assertEqual(self.ctrl.buffer.rows,before)
        self.assertFalse(self.ctrl.running)
        self.assertEqual([e.frame for e in self.window.browse_history.positions.entries],[1,5])

    def activate_trajectory(self,mode):
        self.populate()
        self.window.active_track_id=1;self.window.id_edit.setText('1')
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        self.window.edit_tabs.setCurrentWidget(self.window.trajectory_panel)
        self.panel.curve_start.setValue(9);self.panel.curve_end.setValue(1)
        self.window.trajectory_panel.tool.setCurrentText(mode)

    def test_from_to_buttons_use_current_frame_and_reverse_range_is_valid(self):
        self.populate();tp=self.window.trajectory_panel
        self.window.current_frame=8;tp.curve_from_current.click()
        self.window.current_frame=2;tp.curve_to_current.click()
        self.assertEqual((tp.curve_start.value(),tp.curve_end.value()),(8,2))
        self.ctrl.start_curve()
        self.assertEqual(self.ctrl.curve_preview.frames,list(range(2,9)))
        self.assertEqual(tp.curve_from_current.text(),'A:')
        self.assertEqual(tp.curve_to_current.text(),'B:')

    def test_smooth_parameters_update_only_after_explicit_preview(self):
        self.activate_trajectory('Smooth')
        tp=self.window.trajectory_panel;tp.corners.setChecked(False)
        self.assertIsNone(self.ctrl.curve_preview)
        self.assertFalse(self.window._trajectory_smooth_timer.isActive())
        tp.edit_curve.click()
        self.pump(lambda:self.ctrl.curve_preview is not None and not self.ctrl.curve_busy and hasattr(self.ctrl,'curve_fit_revision'))
        self.assertEqual(self.ctrl.curve_preview.frames,list(range(1,10)))
        before=self.ctrl.curve_preview.revision
        tp.smooth_window.setValue(5)
        self.pump(lambda:self.ctrl.curve_preview.revision>before and not self.ctrl.curve_busy)
        self.assertFalse(self.window.session.commands)

    def test_transform_live_changes_are_absolute_and_switch_to_smooth_is_safe(self):
        self.activate_trajectory('Transform');tp=self.window.trajectory_panel
        tp.translate_x.setValue(10)
        tp.edit_curve.click()
        self.pump(lambda:self.ctrl.curve_preview is not None and not self.ctrl.curve_busy and hasattr(self.ctrl,'transform_revision'))
        self.assertAlmostEqual(self.ctrl.curve_preview.positions()[1][0],45)
        revision=self.ctrl.curve_preview.revision;tp.translate_x.setValue(20)
        self.pump(lambda:self.ctrl.curve_preview.revision>revision and not self.ctrl.curve_busy)
        self.assertAlmostEqual(self.ctrl.curve_preview.positions()[1][0],55)
        revision=self.ctrl.curve_preview.revision;tp.tool.setCurrentText('Smooth')
        self.pump(lambda:self.ctrl.curve_preview.revision>revision and not self.ctrl.curve_busy)

    def test_transform_offset_scale_rotation_math_preserves_membership(self):
        xy=np.array([[10.,0.],[20.,0.],[30.,0.]])
        value=transform_positions(xy,offset=(3,4),center=(20,0),scale=2,rotation=90)
        np.testing.assert_allclose(value,[[23,24],[23,4],[23,-16]],atol=1e-9)

    def test_template_preview_zoom_and_middle_pan(self):
        preview=TemplatePreview();preview.resize(200,100);preview.setPixmap(QPixmap(40,20))
        wheel=QWheelEvent(QPointF(150,50),QPointF(150,50),QPoint(),QPoint(0,120),Qt.MouseButton.NoButton,Qt.KeyboardModifier.ControlModifier,Qt.ScrollPhase.NoScrollPhase,False)
        self.app.sendEvent(preview,wheel)
        self.assertAlmostEqual(preview.zoom,1.2);self.assertLess(preview.pan.x(),0)
        before=QPointF(preview.pan)
        def event(x,y):return SimpleNamespace(button=lambda:Qt.MouseButton.MiddleButton,position=lambda:QPointF(x,y),accept=lambda:None)
        preview.mousePressEvent(event(10,10));preview.mouseMoveEvent(event(30,35));preview.mouseReleaseEvent(event(30,35))
        self.assertEqual(preview.pan,before+QPointF(20,25))
        preview.mouseDoubleClickEvent(event(30,35));self.assertEqual(preview.zoom,1);self.assertEqual(preview.pan,QPointF())


class OverwriteVideoTests(unittest.TestCase):
    def setUp(self):
        from tracking_test_support import accept_tracking_setup
        accept_tracking_setup(self)

    setUpClass=classmethod(lambda cls:setattr(cls,'app',QApplication.instance() or QApplication([])))
    def test_real_video_overwrite_passes_old_wrong_frame_in_both_directions(self):
        with tempfile.TemporaryDirectory() as folder:
            video=Path(folder)/'moving.avi'
            writer=cv2.VideoWriter(str(video),cv2.VideoWriter_fourcc(*'MJPG'),25,(180,140))
            feature=np.random.default_rng(4).integers(0,255,(16,16,3),dtype=np.uint8)
            for i in range(12):
                image=np.full((140,180,3),30,np.uint8);image[50:66,40+2*i:56+2*i]=feature;writer.write(image)
            writer.release()
            w=MainWindow();w._recovery_enabled=False;ctrl=w.tracking_controller
            def pump(condition):
                end=time.monotonic()+12
                while not condition() and time.monotonic()<end:self.app.processEvents();time.sleep(.005)
                self.assertTrue(condition(),ctrl.panel.status.text())
            try:
                w.render_mode_combo.setCurrentText('cpu_frames');w.settings.setValue('decoder/backend','opencv')
                w.load_video(video,auto_open_csv=False)
                pump(lambda:not w.video_index_pending())
                self.assertTrue(ctrl.begin('Auto'));ctrl.set_keyframe(dict(x=48,y=58,w=16,h=16))
                pump(lambda:ctrl.template_ready)
                for f in range(2,13):ctrl.buffer.put(f,dict(x=48+(f-1)*2,y=58,w=16,h=16),'manual_point')
                ctrl.buffer.put(7,dict(x=140,y=100,w=16,h=16),'template_track')
                ctrl.engine.correct_position(140,100,7);w.current_frame=3;ctrl.panel.overwrite.setChecked(True)
                ctrl.start_auto();pump(lambda:not ctrl.running)
                self.assertEqual(w.current_frame,12);self.assertAlmostEqual(ctrl.buffer.rows[7]['x'],60,delta=1)
                ctrl.panel.reverse.setChecked(True)
                ctrl.buffer.put(5,dict(x=140,y=100,w=16,h=16),'template_track')
                w.current_frame=10;ctrl.start_auto();pump(lambda:not ctrl.running)
                self.assertEqual(w.current_frame,1);self.assertAlmostEqual(ctrl.buffer.rows[5]['x'],56,delta=1)
            finally:
                w.idle_layer_cache_check.blockSignals(True);w.idle_layer_cache_check.setChecked(False)
                ctrl.cancel();ctrl.shutdown();w.session.dirty=False;w.close();self.app.processEvents()
