import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import time
import unittest
from unittest.mock import patch,Mock

import numpy as np
from PySide6.QtCore import QEvent,Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication
from media.video_frame_reader import OrdinalVideoCapture
import test_tracking_interactive as fixtures


class PipelineUiTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:setattr(cls,'app',QApplication.instance() or QApplication([])))
    setUp=fixtures.TrackingInteractiveTests.setUp
    tearDown=fixtures.TrackingInteractiveTests.tearDown
    mouse=fixtures.TrackingInteractiveTests.mouse
    populate=fixtures.TrackingInteractiveTests.populate

    def release_alt(self):
        event=QKeyEvent(QEvent.Type.KeyRelease,Qt.Key.Key_Alt,Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(self.window,event)

    def pump(self,condition):
        deadline=time.monotonic()+10
        while not condition() and time.monotonic()<deadline:
            self.app.processEvents();time.sleep(.005)
        self.assertTrue(condition(),'background preview timed out')

    def test_new_alt_session_keeps_edit_tab_and_commits_on_release(self):
        self.ctrl.cancel()
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        count=len(self.window.session.commands)
        self.mouse(QEvent.Type.MouseButtonPress,60,55,Qt.KeyboardModifier.AltModifier)
        self.assertEqual(self.ctrl.buffer.rows[1]['x'],60)
        self.assertIs(self.window.command_mode_tabs.currentWidget(),self.window.edit_tab_widget)
        self.release_alt()
        self.assertIsNotNone(self.ctrl.buffer)
        self.assertTrue(self.ctrl.manual_active)
        self.assertEqual(len(self.window.session.commands),count)
        self.assertAlmostEqual(self.ctrl.buffer.rows[1]['x'],60)

    def test_existing_paused_alt_session_retains_template_and_pending_rows(self):
        count=len(self.ctrl.engine.templates)
        self.mouse(QEvent.Type.MouseButtonPress,65,50,Qt.KeyboardModifier.AltModifier)
        self.release_alt()
        self.assertFalse(self.ctrl.running)
        self.assertIsNotNone(self.ctrl.buffer)
        self.assertIn(1,self.ctrl.buffer.rows)
        self.assertEqual(len(self.ctrl.engine.templates),count)
        self.assertFalse(self.window.session.commands)

    def test_auto_takeover_resumes_only_after_release_and_pending_decode(self):
        self.ctrl.running=True
        with patch.object(self.ctrl.worker,'submit'):
            self.mouse(QEvent.Type.MouseButtonPress,66,55,Qt.KeyboardModifier.AltModifier)
        self.assertFalse(self.ctrl.running)
        self.ctrl.busy=True
        with patch.object(self.ctrl,'start_auto') as start:
            self.release_alt();start.assert_not_called()
            self.assertTrue(self.ctrl.alt_release_pending)
            self.ctrl.busy=False;self.ctrl.end_alt();start.assert_called_once()
        self.assertIsNotNone(self.ctrl.buffer)

    def test_escape_discards_only_temporary_points(self):
        self.ctrl.buffer.put(2,dict(x=25,y=30,w=9,h=9),'manual_box')
        self.mouse(QEvent.Type.MouseButtonPress,66,55,Qt.KeyboardModifier.AltModifier)
        self.app.sendEvent(self.window,QKeyEvent(QEvent.Type.KeyPress,Qt.Key.Key_Escape,Qt.KeyboardModifier.NoModifier))
        self.assertEqual(set(self.ctrl.buffer.rows),{2})
        self.assertIsNone(self.ctrl.alt_state)

    def test_alt_auto_next_advances_on_failure_before_release(self):
        self.panel.auto_next.setChecked(True)
        self.ctrl.failure=dict(frame=1,template=dict(self.ctrl.engine.box),search=self.ctrl.search_box())
        with patch.object(self.ctrl.worker,'submit') as submit:
            self.mouse(QEvent.Type.MouseButtonPress,66,55,Qt.KeyboardModifier.AltModifier)
        request=submit.call_args.args[0]
        self.assertEqual(request['advance_after'],2)
        self.release_alt()
        self.assertTrue(self.ctrl.alt_release_pending)

    def test_trail_off_does_not_build_growing_geometry_or_configuration(self):
        self.window.trail_before_check.setChecked(False)
        self.ctrl.buffer.put(1,dict(x=25,y=30,w=9,h=9),'manual_box')
        with patch.object(self.window,'current_trail_render_config',side_effect=AssertionError('disabled trail work')):
            packet=self.window.tracking_input.track_packet()
        self.assertFalse(packet.shader_trails)
        self.assertEqual(len(packet.trail_segments),6)

    def test_mode_order_and_performance_settings(self):
        tp=self.window.trajectory_panel
        self.assertEqual([tp.tool.itemText(i) for i in range(tp.tool.count())],['Edit','Draw','Smooth','Redistribute','Transform'])
        self.panel.match_workers.setValue(2);self.panel.prefetch.setChecked(False)
        settings=self.window.tracking_settings()
        self.assertEqual(settings.match_workers,2);self.assertFalse(settings.prefetch)
        self.panel.prefetch.setChecked(True);self.panel.match_workers.setValue(4)

    def test_draw_canvas_gesture_preview_undo_and_apply(self):
        self.populate()
        tp=self.window.trajectory_panel
        tp.curve_start.setValue(1);tp.curve_end.setValue(9)
        tp.tool.setCurrentText('Draw');self.ctrl.start_curve()
        preview=self.ctrl.curve_preview
        original=np.array(list(preview.positions().values()))
        self.mouse(QEvent.Type.MouseButtonPress,35,60)
        self.mouse(QEvent.Type.MouseMove,55,100)
        self.mouse(QEvent.Type.MouseButtonRelease,75,60)
        self.pump(lambda:not self.ctrl.curve_busy)
        self.assertGreater(preview.positions()[5][1],90)
        self.ctrl.undo_point()
        np.testing.assert_array_equal(np.array(list(preview.positions().values())),original)
        self.ctrl.undo_point(redo=True)
        count=len(self.window.session.commands)
        self.ctrl.apply_curve()
        self.assertEqual(len(self.window.session.commands),count+2)
        self.window.undo()
        self.assertAlmostEqual(self.window.session.frame_rows(5).iloc[0].y,60)

    def test_draw_control_tolerance_does_not_simplify_frame_positions(self):
        self.populate()
        tp=self.window.trajectory_panel
        tp.curve_start.setValue(1);tp.curve_end.setValue(9)
        tp.tool.setCurrentText('Draw');self.ctrl.start_curve()
        preview=self.ctrl.curve_preview
        tp.draw_tolerance.setValue(100)
        stroke=np.column_stack((np.linspace(35,75,101),60+6*np.sin(np.linspace(0,3*np.pi,101))))
        with patch.object(self.ctrl.curve_worker,'submit') as submit:
            self.ctrl.draw_curve(stroke)
        request=submit.call_args.args[0]
        from tracking.trajectory_edit import redraw_positions
        expected=redraw_positions(**request['settings'])
        self.ctrl.accept_curve(dict(request,xy=expected,fit_serial=self.ctrl.curve_worker.serial))
        np.testing.assert_allclose(list(preview.positions().values()),expected)
        self.assertGreater(np.ptp(expected[:,1]),5)

    def test_redistribute_live_preview_uses_original_baseline(self):
        for f in range(1,10):self.ctrl.buffer.put(f,dict(x=30+f*f,y=60,w=9,h=9),'manual_box')
        tp=self.window.trajectory_panel
        tp.curve_start.setValue(1);tp.curve_end.setValue(9)
        tp.tool.setCurrentText('Redistribute');tp.influence.setValue(100)
        self.window.active_track_id=1;self.window.id_edit.setText('1')
        tp.edit_curve.click()
        self.pump(lambda:self.ctrl.curve_preview is not None and not self.ctrl.curve_busy)
        preview=self.ctrl.curve_preview
        np.testing.assert_allclose(np.diff(np.array(list(preview.positions().values()))[:,0]),10)
        tp.influence.setValue(0)
        self.pump(lambda:not self.ctrl.curve_busy and not preview.changed_positions())
        self.assertFalse(preview.changed_positions())

    def test_qt_shader_fallback_is_visible(self):
        self.window.trail_shader_check.setChecked(True)
        with patch.object(self.window,'opengl_overlay_requested',return_value=False):
            self.window.trail_shader_changed()
        self.assertIn('fallback',self.window.trail_shader_status.text())

    def test_deferred_recovery_freezes_only_accepted_points(self):
        self.ctrl.buffer.put(1,dict(x=25,y=30,w=9,h=9),'manual_box')
        frozen=self.ctrl.recovery_session(deferred=True)
        self.ctrl.buffer.put(1,dict(x=125,y=30,w=9,h=9),'manual_box')
        self.ctrl.buffer.put(2,dict(x=130,y=30,w=9,h=9),'manual_box')
        restored=frozen.materialize()
        self.assertAlmostEqual(restored.frame_rows(1).iloc[0].x,25)
        self.assertTrue(restored.frame_rows(2).empty)
        self.assertFalse(self.window.session.commands)

    def test_cold_random_navigation_is_dispatched_off_the_ui_thread(self):
        self.window.cap=Mock(spec=OrdinalVideoCapture)
        self.window.cap.read.return_value=(False,None)
        with patch.object(self.window,'native_playback_enabled',return_value=False),patch.object(self.window,'request_exact_paused_frame') as request:
            self.window.show_frame(20)
        self.assertEqual(request.call_args.args[0],20)
        self.window.cap.read.assert_not_called()
        self.assertEqual(self.window.current_frame,1)

    def test_rapid_steps_accumulate_pending_target_without_synchronous_decode(self):
        w=self.window
        w.cap=Mock(spec=OrdinalVideoCapture)
        w.current_frame=1;w.last_cap_frame=0
        with patch.object(w,'native_playback_enabled',return_value=False),patch.object(w,'mpv_gl_playback_enabled',return_value=False),patch.object(w.exact_paused_decoder,'request') as request,patch.object(w,'native_seek_frame'):
            w.step_frame(1);w.step_frame(1);w.step_frame(10)
            # The step timer collects the burst before allowing one decode at a time.
            self.assertEqual(w.mpv_gl_queued_frame,13)
            self.assertTrue(w.mpv_gl_step_timer.isActive())
            request.assert_not_called()
            w.mpv_gl_step_timer.stop()
            w.flush_mpv_gl_step()
            self.assertEqual(w.exact_paused_pending_frame,11)
            self.assertEqual(w.mpv_gl_queued_frame,13)
            w.flush_mpv_gl_step()
            request.assert_called_once()
            w.handle_exact_paused_frame_ready(w.exact_paused_generation,11,np.zeros((140,180,3),np.uint8),'')
            self.assertEqual(w.current_frame,11)
            self.assertTrue(w.mpv_gl_step_timer.isActive())
            w.mpv_gl_step_timer.stop()
            w.flush_mpv_gl_step()
        self.assertEqual(w.exact_paused_pending_frame,13)
        self.assertEqual([call.args[2] for call in request.call_args_list],[11,13])
        w.cap.read.assert_not_called()

    def test_slow_verified_seek_does_not_fall_back_to_nominal_pts(self):
        self.window.cap=Mock(spec=OrdinalVideoCapture)
        self.window.cap.read.return_value=(False,None)
        timers=[]
        with patch('PySide6.QtCore.QTimer.singleShot',side_effect=lambda ms,callback:timers.append(callback)),patch.object(self.window.exact_paused_decoder,'request'),patch.object(self.window,'native_seek_frame'),patch.object(self.window,'begin_mpv_gl_seek') as fallback:
            self.window.request_exact_paused_frame(20,update_panels=True,step_seek=False,source='test')
            timers[-1]()
        fallback.assert_not_called()
        self.assertEqual(self.window.exact_paused_pending_frame,20)
        self.assertEqual(self.window.current_frame,1)

    def test_tracking_display_invalidates_late_ui_decode(self):
        generation=self.window.exact_paused_generation
        self.window.exact_paused_pending_frame=1
        image=np.zeros((140,180,3),np.uint8)
        self.ctrl.display(2,image)
        self.window.handle_exact_paused_frame_ready(generation,1,image,'')
        self.assertEqual(self.window.current_frame,2)
        self.assertIs(self.window.frame_cache[2],image)


if __name__=='__main__':unittest.main()
