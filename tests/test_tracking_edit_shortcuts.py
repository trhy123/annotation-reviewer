import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from PySide6.QtCore import QEvent, QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from core.boutlist_edit import BoutlistEditor
from tracking.tracking_engine import TrackingEngine
from tracking.tracking_matcher import Match
from tracking.tracking_models import TrackingSettings
import test_edit_interaction_followup as fixtures


class TrackingEditShortcutTests(unittest.TestCase):
    def test_reverse_keeps_native_view_properties_synchronized_without_publishing_native_frames(self):
        from types import SimpleNamespace
        w=self.w;properties={}
        w.set_widget_value_quietly(w.render_mode_combo,'mpv_gl')
        w.mpv_available=True;w.mpv_gl_renderer=SimpleNamespace(set_double_property=lambda name,value:properties.update({name:value}))
        try:
            w.set_widget_value_quietly(w.reverse_play_check,True)
            w.canvas.zoom=2.;w.canvas.pan=QPoint(30,-12)
            with patch.object(w.canvas,'request_mpv_direct_render_once') as publish:
                w.sync_player_view_to_canvas();publish.assert_not_called()
                self.assertAlmostEqual(properties['video-zoom'],1.)
                w.canvas.mpv_source_size = (600,400)
                self.assertEqual(w.canvas_view_values_for_mpv(), (0.,0.,0.))
                w.canvas.mpv_source_size = None
                before=(w.canvas.zoom,QPoint(w.canvas.pan))
                w.set_widget_value_quietly(w.reverse_play_check,False)
                with patch.object(w,'native_set_paused'):
                    w.reverse_playback_changed(0)
                publish.assert_called_once()
                self.assertEqual((w.canvas.zoom,w.canvas.pan),before)
                expected=w.canvas_view_values_for_mpv()
                self.assertEqual(tuple(properties[key] for key in ('video-zoom','video-pan-x','video-pan-y')),expected)
        finally:w.mpv_gl_renderer=None;w.mpv_available=False

    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def manual(self):
        w = self.w
        ctrl = w.tracking_controller
        w.command_mode_tabs.setCurrentWidget(ctrl.panel)
        ctrl.panel.auto_next.setChecked(False)
        with patch.object(w, 'confirm_tracking_id', return_value=3), patch.object(w, 'prepare_for_annotation_edit', return_value=True):
            ctrl.start_manual()
        self.addCleanup(ctrl.cancel)
        return ctrl

    def auto(self):
        ctrl = self.manual()
        ctrl.engine = TrackingEngine(np.random.default_rng(9).integers(0, 255, (100, 200, 3), dtype=np.uint8),
            1, dict(x=40, y=30, w=9, h=9), TrackingSettings())
        ctrl.manual_active = False
        ctrl.buffer.mode = 'Auto'
        ctrl.template_ready = True
        ctrl.auto_paused = True
        return ctrl

    def key(self, key, modifiers=Qt.NoModifier, kind=QEvent.KeyPress):
        return QKeyEvent(kind, key, modifiers)

    def test_scale_floating_editors_retain_selected_text_and_native_button_space(self):
        from PySide6.QtWidgets import QPushButton
        w=self.w;w.show();QTest.qWait(5)
        w.show_calibration_page(w.scale_tab_widget)
        w.begin_scale_edit()
        w.scale_pending_bars=[dict(id='a',points=[[10,10],[80,10]],lengths_cm=[10.]),
                              dict(id='b',points=[[10,10],[10,80]],lengths_cm=[10.])]
        w.scale_pending_constraints=[dict(type='angle',line_a='a',line_b='b',deg=90,dir_a=1,dir_b=1)]
        w.open_scale_segment_editor(0,0,40,10)
        self.app.processEvents();edit=w.scale_segment_length_edit
        self.assertEqual(edit.text(),'10')
        self.assertTrue(edit.hasFocus());self.assertEqual(edit.selectedText(),edit.text())
        w.focus_playback();self.assertTrue(edit.hasFocus())
        w.close_scale_segment_editor()
        w.scale_selected_lines=[0,1]
        w.open_scale_angle_editor(0,1)
        self.app.processEvents();edit=w.scale_angle_edit
        self.assertTrue(edit.hasFocus());self.assertEqual(edit.selectedText(),edit.text())
        branch=next(b for b in w.scale_angle_editor.findChildren(QPushButton) if b.text()=='↔')
        before=w.scale_angle_branch;branch.setFocus()
        with patch.object(w,'toggle_play') as play:
            QTest.keyClick(branch,Qt.Key_Space)
        self.assertNotEqual(w.scale_angle_branch,before);play.assert_not_called()
        w.close_scale_angle_editor();w.cancel_scale_edit()

    def test_speed_keys_boundaries_custom_speed_and_unit_toggle(self):
        w=self.w;w.canvas.setFocus()
        w.speed_combo.setCurrentText('1')
        QTest.keyClick(w.canvas,Qt.Key_C);self.assertEqual(w.playback_speed(),2.)
        QTest.keyClick(w.canvas,Qt.Key_Z);self.assertEqual(w.playback_speed(),1.)
        QTest.keyClick(w.canvas,Qt.Key_Z);self.assertEqual(w.playback_speed(),2.)
        QTest.keyClick(w.canvas,Qt.Key_X);self.assertEqual(w.playback_speed(),1.)
        w.speed_combo.setCurrentText('1.5');QTest.keyClick(w.canvas,Qt.Key_C)
        self.assertEqual(w.playback_speed(),2.)
        w.speed_combo.setCurrentText('4');QTest.keyClick(w.canvas,Qt.Key_C)
        self.assertEqual(w.playback_speed(),4.)
        w.speed_combo.setCurrentText('0.1');QTest.keyClick(w.canvas,Qt.Key_X)
        self.assertEqual(w.playback_speed(),.1)

    def test_main_checkbox_and_blank_focus_preserve_playback_text_and_dialogs(self):
        from PySide6.QtWidgets import QCheckBox,QDialog,QPushButton,QVBoxLayout,QLineEdit
        w=self.w;w.show();QTest.qWait(5)
        w.id_edit.setFocus();QTest.mouseClick(w._transport_panel,Qt.LeftButton,pos=QPoint(2,2))
        self.assertTrue(w.canvas.hasFocus())
        before=w.all_frames_check.isChecked()
        with patch.object(w,'toggle_play') as play:
            QTest.keyClick(w.all_frames_check,Qt.Key_Space)
        play.assert_called_once();self.assertEqual(w.all_frames_check.isChecked(),before)
        w.id_edit.setText('');w.id_edit.setFocus()
        with patch.object(w,'toggle_play') as play,patch.object(w,'step_playback_speed') as speed:
            QTest.keyClicks(w.id_edit,'xcz ')
        play.assert_not_called();speed.assert_not_called();self.assertEqual(w.id_edit.text(),'xcz ')
        dialog=QDialog(w);layout=QVBoxLayout(dialog);button=QPushButton('Confirm');layout.addWidget(button)
        clicked=QSignalSpy(button.clicked);dialog.show();button.setFocus();QTest.keyClick(button,Qt.Key_Space)
        self.assertEqual(clicked.count(),1);dialog.close()
        with patch.object(w.canvas,'setFocus') as focus,patch('ui.input.QApplication.focusWidget',return_value=w.id_edit):
            w.focus_playback()
        focus.assert_called_once()

    def wheel(self, delta, modifiers=Qt.NoModifier, buttons=Qt.NoButton):
        return QWheelEvent(QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, delta),
                           buttons, modifiers, Qt.NoScrollPhase, False)

    def test_removed_shortcuts_and_c_cycle_current_class_choices(self):
        w = self.w
        w.class_combo.addItem('ant')
        w.class_combo.setCurrentText('bee')
        with patch.object(w, 'move_selection') as move, patch.object(w, 'command_class') as change, patch.object(w, 'step_frame') as step:
            for key in (Qt.Key_D, Qt.Key_F):
                w.keyPressEvent(self.key(key, Qt.ControlModifier))
            for key in (Qt.Key_H, Qt.Key_B):
                w.keyPressEvent(self.key(key))
            move.assert_not_called()
            change.assert_not_called()
            step.assert_not_called()
            for expected in ('hornet', 'ant', 'bee'):
                w.keyPressEvent(self.key(Qt.Key_C,Qt.AltModifier))
                self.assertEqual(w.class_combo.currentText(), expected)
            self.assertEqual(change.call_count, 3)
            w.keyPressEvent(self.key(Qt.Key_D))
            step.assert_called_once_with(-1)

    def test_wheel_is_clamped_and_shift_steps_ten_in_canvas(self):
        w = self.w
        spy = QSignalSpy(w.canvas.wheelFrame)
        for delta, modifiers in ((720, Qt.NoModifier), (-720, Qt.NoModifier), (720, Qt.AltModifier), (-720, Qt.AltModifier),
                                 (720,Qt.ShiftModifier),(-720,Qt.ShiftModifier)):
            w.canvas.wheelEvent(self.wheel(delta, modifiers))
        self.assertEqual([spy.at(i)[0] for i in range(spy.count())], [-1, 1, -1, 1,-10,10])
        with patch.object(w.canvas, 'zoom_at') as zoom:
            w.canvas.wheelEvent(self.wheel(120, Qt.ControlModifier))
        zoom.assert_called_once()
        self.assertEqual(spy.count(), 6)

    def test_horizontal_alt_wheel_is_not_lost(self):
        event=QWheelEvent(QPointF(10,10),QPointF(10,10),QPoint(),QPoint(120,0),Qt.NoButton,Qt.AltModifier,Qt.NoScrollPhase,False)
        spy=QSignalSpy(self.w.canvas.wheelFrame)
        self.w.canvas.wheelEvent(event)
        self.assertEqual(spy.at(0)[0],-1)

    def test_middle_drag_consumes_mouse_and_wheel_events_without_seeking(self):
        canvas=self.w.canvas
        frame_spy=QSignalSpy(canvas.wheelFrame)
        view_spy=QSignalSpy(canvas.viewChanged)
        start=QPointF(20,20);end=QPointF(35,28)
        press=QMouseEvent(QEvent.MouseButtonPress,start,start,Qt.MiddleButton,Qt.MiddleButton,Qt.NoModifier)
        press.ignore();canvas.mousePressEvent(press)
        move=QMouseEvent(QEvent.MouseMove,end,end,Qt.NoButton,Qt.MiddleButton,Qt.NoModifier)
        move.ignore();canvas.mouseMoveEvent(move)
        for _ in range(24):
            canvas.wheelEvent(self.wheel(120))
        release=QMouseEvent(QEvent.MouseButtonRelease,end,end,Qt.MiddleButton,Qt.NoButton,Qt.NoModifier)
        release.ignore();canvas.mouseReleaseEvent(release)
        self.assertTrue(press.isAccepted());self.assertTrue(move.isAccepted());self.assertTrue(release.isAccepted())
        self.assertEqual(view_spy.count(),1);self.assertEqual(canvas.pan,QPoint(15,8))
        canvas.wheelEvent(self.wheel(120,buttons=Qt.MiddleButton))
        self.assertEqual(frame_spy.count(),0)
        canvas.wheelEvent(self.wheel(-120))
        self.assertEqual(frame_spy.at(0)[0],1)

    def test_pixel_only_wheel_momentum_packets_reach_canvas(self):
        event=QWheelEvent(QPointF(10,10),QPointF(10,10),QPoint(0,-5),QPoint(),
                          Qt.NoButton,Qt.NoModifier,Qt.ScrollMomentum,False)
        spy=QSignalSpy(self.w.canvas.wheelFrame)
        self.w.canvas.wheelEvent(event)
        self.assertEqual(spy.count(),1);self.assertEqual(spy.at(0)[0],1)

    def test_timeline_non_left_mouse_buttons_never_reach_native_slider_actions(self):
        from PySide6.QtWidgets import QSlider
        slider=self.w.slider
        slider.resize(1000,52);slider.setRange(1,100);slider.setValue(80)
        point=QPointF(10,5)
        hover=QSignalSpy(slider.frameHovered)
        with (patch.object(QSlider,'mousePressEvent') as native_press,
              patch.object(QSlider,'mouseMoveEvent') as native_move,
              patch.object(QSlider,'mouseReleaseEvent') as native_release):
            for button in (Qt.MiddleButton,Qt.RightButton):
                press=QMouseEvent(QEvent.MouseButtonPress,point,point,button,button,Qt.NoModifier)
                move=QMouseEvent(QEvent.MouseMove,point,point,Qt.NoButton,button,Qt.NoModifier)
                release=QMouseEvent(QEvent.MouseButtonRelease,point,point,button,Qt.NoButton,Qt.NoModifier)
                slider.mousePressEvent(press);slider.mouseMoveEvent(move);slider.mouseReleaseEvent(release)
            native_press.assert_not_called();native_move.assert_not_called();native_release.assert_not_called()
        self.assertEqual(hover.count(),0)
        self.assertEqual(slider.value(),80)

    def test_space_in_manual_mode_plays_and_enter_operates_tracking(self):
        ctrl=self.manual();w=self.w
        with patch.object(w,'toggle_play') as play, patch.object(ctrl,'start_auto') as start:
            QTest.keyClick(w.canvas,Qt.Key_Space)
            play.assert_called_once();start.assert_not_called()
            QTest.keyClick(w.canvas,Qt.Key_Return)
            start.assert_called_once_with(from_keyboard=True)
        self.assertTrue(ctrl.manual_active)

    def test_guided_space_uses_cursor_and_stays_running_on_plain_mouse_release(self):
        ctrl = self.auto()
        ctrl.panel.guided.setChecked(True)
        ctrl.cursor = (60, 40)
        with patch.object(ctrl, 'tick'), patch('ui.tracking_interaction.QApplication.focusWidget', return_value=None):
            QTest.keyClick(self.w.canvas,Qt.Key_Space)
            self.assertTrue(ctrl.running)
            self.assertTrue(ctrl.guided_keyboard)
            pos = self.w.tracking_input.point(60, 40)
            event = QMouseEvent(QEvent.MouseButtonRelease, QPointF(pos), QPointF(pos), Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
            self.w.tracking_input.eventFilter(self.w.canvas, event)
            self.assertTrue(ctrl.running)
            QTest.keyClick(self.w.canvas,Qt.Key_Space)
            self.assertFalse(ctrl.running)

    def test_space_on_tracking_controls_plays_until_session_then_controls_tracking(self):
        w, ctrl = self.w, self.w.tracking_controller
        w.command_mode_tabs.setCurrentWidget(ctrl.panel)
        controls = (ctrl.panel.auto_start, ctrl.panel.auto_next, ctrl.panel.search_mode)
        for control in controls:
            control.setFocus()
            with patch.object(w, 'toggle_play') as play, patch.object(ctrl, 'start_auto') as start:
                QTest.keyClick(control, Qt.Key_Space)
            play.assert_called_once()
            start.assert_not_called()
        self.auto()
        for control in controls:
            control.setFocus()
            before = ctrl.panel.auto_next.isChecked()
            with patch.object(w, 'toggle_play') as play, patch.object(ctrl, 'start_auto') as start:
                QTest.keyClick(control, Qt.Key_Space)
            start.assert_called_once_with(from_keyboard=True)
            play.assert_not_called()
            self.assertEqual(ctrl.panel.auto_next.isChecked(), before)

    def test_resume_confirms_low_score_candidate_without_adding_a_template(self):
        ctrl = self.auto()
        match = Match(60, 40, .4, .3, .1, template_frame=1)
        ctrl.failure = dict(frame=5, template=dict(x=60, y=40, w=9, h=9), match=match)
        with patch.object(ctrl, 'tick'), patch.object(ctrl, 'submit_assist'):
            ctrl.start_auto()
        self.assertEqual((ctrl.buffer.rows[5]['x'], ctrl.buffer.rows[5]['y']), (60, 40))
        self.assertEqual(ctrl.buffer.rows[5]['best_score'], .4)
        self.assertIsNone(ctrl.failure)
        self.assertEqual(ctrl.engine.predictor.frame, 5)
        self.assertEqual(len(ctrl.engine.templates), 1)
        self.assertTrue(ctrl.running)
        ctrl.pause()
        ctrl.failure = dict(frame=6, template=dict(x=60, y=40, w=9, h=9), match=None)
        self.w.current_frame = 6
        self.assertFalse(ctrl.confirm_candidate())
        self.assertNotIn(6, ctrl.buffer.rows)

    def test_rapid_manual_requires_prior_manual_mode_and_paces_each_new_frame(self):
        ctrl = self.w.tracking_controller
        self.assertFalse(ctrl.start_rapid_manual())
        ctrl = self.manual()
        required = Qt.ControlModifier | Qt.AltModifier
        now = [10.]
        with (patch('ui.tracking_controller.QApplication.keyboardModifiers', return_value=required),
              patch('ui.tracking_controller.time.perf_counter', side_effect=lambda: now[0]),
              patch('ui.tracking_controller.QCursor.pos', return_value=self.w.canvas.mapToGlobal(self.w.canvas.rect().center())),
              patch.object(self.w.tracking_input, 'source_point', return_value=(60, 40)),
              patch.object(ctrl, 'request') as request, patch.object(ctrl, 'submit_assist')):
            self.assertTrue(ctrl.start_rapid_manual())
            self.assertEqual(set(ctrl.buffer.rows), {5})
            request.assert_called_once_with('decode', 6)
            self.w.current_frame = 6
            now[0] = 10.01
            ctrl.rapid_tick()
            self.assertNotIn(6, ctrl.buffer.rows)
            now[0] = 10.05
            ctrl.rapid_tick()
            self.assertEqual(set(ctrl.buffer.rows), {5, 6})
            self.w.tracking_input.eventFilter(self.w.canvas, self.key(Qt.Key_Control, Qt.AltModifier, QEvent.KeyRelease))
            self.assertFalse(ctrl.rapid_manual)
            self.assertFalse(ctrl.rapid_timer.isActive())
            self.assertTrue(ctrl.manual_active)
            self.assertEqual(len(self.w.session.commands), 0)

    def test_rapid_manual_uses_reverse_and_never_auto_resumes_or_finishes_on_alt_release(self):
        ctrl = self.manual()
        self.w.set_widget_value_quietly(ctrl.panel.reverse, True)
        ctrl.alt_state = dict(new=True, running=True, manual=False, steps=0, engine=None, overwrite=False)
        with (patch('ui.tracking_controller.QApplication.keyboardModifiers', return_value=Qt.ControlModifier | Qt.AltModifier),
              patch('ui.tracking_controller.QCursor.pos', return_value=self.w.canvas.mapToGlobal(self.w.canvas.rect().center())),
              patch.object(self.w.tracking_input, 'source_point', return_value=(60, 40)),
              patch.object(ctrl, 'request') as request, patch.object(ctrl, 'submit_assist')):
            ctrl.start_rapid_manual()
            request.assert_called_once_with('decode', 4)
            ctrl.stop_rapid_manual()
            ctrl.end_alt()
        self.assertIsNotNone(ctrl.buffer)
        self.assertFalse(ctrl.running)
        self.assertTrue(ctrl.manual_active)

    def test_tracking_and_continuous_clicks_do_not_hit_test_boxes_or_pick_trails(self):
        ctrl = self.manual()
        with patch.object(self.w.session, 'hit_test') as hit:
            self.w.handle_canvas_click(50, 20, True, False)
        hit.assert_not_called()
        self.assertIsNone(self.w.tracking_input.nearest_trail_point(QPoint(20, 20)))
        ctrl.cancel()
        self.w.change_continuous_check.setChecked(True)
        self.w.apply_change_btn.setChecked(True)
        with patch.object(self.w, 'active_change_keys', return_value=['w', 'h']), patch.object(self.w.session, 'hit_test') as hit:
            self.w.handle_canvas_click(50, 20, False, False)
        hit.assert_not_called()

    def test_reverse_reuses_selected_renderer_without_switch_prompts(self):
        w = self.w
        w.set_widget_value_quietly(w.render_mode_combo, 'cpu_frames')
        w.set_widget_value_quietly(w.reverse_play_check, False)
        w.set_widget_value_quietly(w.camera_canvas_expand_check, False)
        with patch.object(w, 'refresh_display'), patch('ui.playback.QMessageBox.question') as question:
            w.reverse_playback_changed(0)
            w.camera_canvas_expand_changed()
            question.assert_not_called()
            w.set_widget_value_quietly(w.render_mode_combo, 'mpv_gl')
            w.set_widget_value_quietly(w.reverse_play_check, True)
            w.reverse_playback_changed(0)
            self.assertTrue(w.reverse_playback_active())
            self.assertFalse(w.native_playback_enabled())
            self.assertEqual(w.render_mode(), 'mpv_gl')
            w.set_widget_value_quietly(w.reverse_play_check, False)
            w.reverse_playback_changed(0)
            self.assertTrue(w.native_playback_enabled())
            question.assert_not_called()

    def test_cpu_correct_speed_keeps_seek_target_until_first_picture(self):
        from types import SimpleNamespace
        from media.mpv import PlaybackState

        w = self.w
        w.session.total_frames = 200
        w.session.fps = 25
        w.current_frame = w.play_start_frame = 100
        w.set_widget_value_quietly(w.render_mode_combo, 'cpu_frames')
        w.set_widget_value_quietly(w.playback_correct_speed_check, True)
        w.set_widget_value_quietly(w.playback_no_drop_check, False)
        w.set_playback_state(PlaybackState.PLAYING)
        w.decode_queue.forward_warmup = True
        w.decode_start_frame = 101
        w.play_start_time = w.play_next_due_time = 1.0
        with (patch.object(w, 'decode_thread', SimpleNamespace(is_alive=lambda: True)),
              patch.object(w, 'take_decoded_frame_at_or_before', return_value=None) as take,
              patch.object(w, 'show_frame') as show,
              patch('ui.playback.time.perf_counter', return_value=10.0)):
            w.advance_playback()
            take.assert_called_once_with(101)
            self.assertEqual(w.decode_queue.latest_target, 101)
            show.assert_not_called()
            self.assertEqual(w.play_start_time, 1.0)
            take.return_value = (101, np.zeros((10, 20, 3), np.uint8))
            w.advance_playback()
            show.assert_called_once_with(101, update_panels=False)
            self.assertEqual(w.play_start_frame, 101)
            self.assertEqual(w.play_start_time, 10.0)
            self.assertFalse(w.decode_queue.forward_warmup)

    def test_reverse_correct_speed_starts_clock_at_first_prepared_frame_once(self):
        from types import SimpleNamespace
        from media.mpv import PlaybackState
        w=self.w
        w.session.total_frames=200;w.session.fps=50;w.current_frame=100
        w.set_widget_value_quietly(w.render_mode_combo,'cpu_frames')
        w.set_widget_value_quietly(w.reverse_play_check,True)
        w.set_widget_value_quietly(w.playback_no_drop_check,False)
        w.set_widget_value_quietly(w.playback_correct_speed_check,True)
        w.set_playback_state(PlaybackState.PLAYING)
        w.reverse_playback_warmup=True;w.decode_start_frame=99;w.decode_last_frame=99;w.decode_direction=-1
        w.play_start_time=1.;w.play_start_frame=100;w.play_next_due_time=1.
        with patch.object(w,'decode_thread',SimpleNamespace(is_alive=lambda:True)), \
                patch.object(w,'show_frame'),patch('ui.playback.time.perf_counter',return_value=10.), \
                patch.object(w,'take_decoded_frame_at_or_before',return_value=None) as take:
            w.advance_playback()
            take.assert_called_once_with(99,direction=-1)
            self.assertEqual(w.play_start_time,1.)
            take.return_value=(99,np.zeros((10,20,3),np.uint8));take.reset_mock()
            w.advance_playback()
            self.assertFalse(w.reverse_playback_warmup)
            self.assertEqual(w.play_start_frame,99)
            self.assertEqual(w.play_start_time,10.)
            w.current_frame=99;w.play_next_due_time=10.
            take.return_value=None;take.reset_mock()
            with patch('ui.playback.time.perf_counter',return_value=10.1):w.advance_playback()
            self.assertLessEqual(take.call_args.args[0],95)
            self.assertEqual(w.play_start_time,10.)

    def test_reverse_clock_just_past_each_pts_displays_each_due_frame(self):
        from media.mpv import PlaybackState
        from media.video_pts_index import VideoPtsIndex
        w = self.w
        w.session.video_path = Path('reverse-clock.mp4')
        w.session.total_frames = 5
        w.video_pts_index = VideoPtsIndex(str(w.session.video_path), (0., .04, .11, .15, .22), 25., True)
        w.set_widget_value_quietly(w.render_mode_combo, 'cpu_frames')
        w.set_widget_value_quietly(w.reverse_play_check, True)
        w.set_widget_value_quietly(w.playback_no_drop_check, False)
        w.set_widget_value_quietly(w.speed_combo, '1')
        w.set_playback_state(PlaybackState.PLAYING)
        w.current_frame = w.play_start_frame = 5
        w.play_start_time = w.play_next_due_time = 10.
        w.reverse_playback_warmup = False
        image = np.zeros((10, 20, 3), np.uint8)
        def present(frame, **kwargs):
            w.current_frame = frame
        with patch.object(w, 'show_frame', side_effect=present), \
                patch.object(w, 'take_decoded_frame_at_or_before', side_effect=lambda frame, **kw: (frame, image)):
            for now, expected in ((10.072, 4), (10.112, 3), (10.145, 3), (10.182, 2), (10.222, 1)):
                with patch('ui.playback.time.perf_counter', return_value=now):
                    w.advance_playback()
                self.assertEqual(w.current_frame, expected)

    def test_cpu_correct_speed_holds_timestamp_gaps_and_uses_pts_deadlines(self):
        from media.mpv import PlaybackState
        from media.video_pts_index import VideoPtsIndex
        w=self.w
        w.session.video_path=Path('clock-test.mp4');w.session.total_frames=200;w.session.fps=50
        w.video_pts_index=VideoPtsIndex(str(w.session.video_path),tuple(i*.02+(1 if i>=100 else 0) for i in range(200)),50,True)
        w.set_widget_value_quietly(w.render_mode_combo,'cpu_frames')
        w.set_widget_value_quietly(w.playback_no_drop_check,False)
        w.set_widget_value_quietly(w.playback_correct_speed_check,True)
        w.set_playback_state(PlaybackState.PLAYING)
        w.current_frame=100;w.play_start_frame=100;w.play_start_time=10.;w.play_next_due_time=10.
        with patch('ui.playback.time.perf_counter',return_value=10.4),patch.object(w,'take_decoded_frame_at_or_before') as take:
            w.advance_playback()
        take.assert_not_called()
        self.assertEqual(w.current_frame,100)
        self.assertAlmostEqual(w.play_next_due_time,11.02)

    def test_cpu_correct_speed_catches_up_after_slow_ticks_and_rebases_speed_changes(self):
        from media.mpv import PlaybackState
        from media.video_pts_index import VideoPtsIndex
        w=self.w
        w.session.video_path=Path('clock-test.mp4');w.session.total_frames=1000;w.session.fps=50
        w.video_pts_index=VideoPtsIndex.fallback(w.session.video_path,nominal_fps=50,frame_count=1000)
        w.set_widget_value_quietly(w.render_mode_combo,'cpu_frames')
        w.set_widget_value_quietly(w.playback_no_drop_check,False)
        w.set_widget_value_quietly(w.playback_correct_speed_check,True)
        w.set_playback_state(PlaybackState.PLAYING)
        for reverse in (False,True):
            w.set_widget_value_quietly(w.reverse_play_check,reverse)
            w.current_frame=w.play_start_frame=500;w.play_start_time=10.;w.play_next_due_time=10.
            w.reverse_playback_warmup=False
            direction=-1 if reverse else 1
            def present(frame,**kwargs):w.current_frame=frame
            with patch.object(w,'show_frame',side_effect=present),patch.object(w,'take_decoded_frame_at_or_before',side_effect=lambda frame,**kwargs:(frame,np.zeros((10,20,3),np.uint8))):
                for elapsed in (.1,.5,1.):
                    with patch('ui.playback.time.perf_counter',return_value=10.+elapsed):w.advance_playback()
                    self.assertEqual(w.current_frame,500+direction*round(elapsed*50))
            with patch('ui.playback.time.perf_counter',return_value=20.),patch.object(w,'start_decode_worker') as restart:
                w.speed_combo.setCurrentText('2')
            restart.assert_not_called()
            self.assertEqual(w.play_start_time,20.)
            self.assertEqual(w.play_start_frame,w.current_frame)
            w.set_widget_value_quietly(w.speed_combo,'1')

    def test_final_picture_and_loop_boundary_in_both_directions(self):
        from media.mpv import PlaybackState
        from media.video_pts_index import VideoPtsIndex
        w=self.w
        w.session.video_path=Path('edge-test.mp4');w.session.total_frames=50;w.session.fps=25
        w.video_pts_index=VideoPtsIndex.fallback(w.session.video_path,nominal_fps=25,frame_count=50)
        w.set_widget_value_quietly(w.render_mode_combo,'cpu_frames')
        w.set_widget_value_quietly(w.playback_no_drop_check,False)
        w.set_widget_value_quietly(w.playback_correct_speed_check,True)
        for reverse in (False,True):
            for loop in (False,True):
                w.set_widget_value_quietly(w.reverse_play_check,reverse)
                w.set_widget_value_quietly(w.loop_check,loop)
                w.set_playback_state(PlaybackState.PLAYING)
                w.current_frame=w.play_start_frame=2 if reverse else 49
                w.play_start_time=10.;w.play_next_due_time=10.;w.reverse_playback_warmup=False
                def present(frame,**kwargs):w.current_frame=frame
                with patch.object(w,'show_frame',side_effect=present),patch.object(w,'start_decode_worker'),patch.object(w,'take_decoded_frame_at_or_before',side_effect=lambda frame,**kwargs:(frame,np.zeros((10,20,3),np.uint8))):
                    with patch('ui.playback.time.perf_counter',return_value=10.041):w.advance_playback()
                    self.assertEqual(w.current_frame,1 if reverse else 50)
                    self.assertEqual(w.playback_state,PlaybackState.PLAYING)
                    with patch('ui.playback.time.perf_counter',return_value=10.081):w.advance_playback()
                    self.assertEqual(w.playback_state,PlaybackState.PLAYING if loop else PlaybackState.EOF)
                    self.assertEqual(w.current_frame,(50 if reverse else 1) if loop else (1 if reverse else 50))

    def test_class_and_delete_apply_all_use_one_confirmation_and_preserve_range_fields(self):
        w = self.w
        w.id_edit.setText('1')
        w.range_edit.setText('5')
        w.all_frames_check.setChecked(False)
        w.change_confirm_check.setCheckState(Qt.Checked)
        w.class_combo.setCurrentText('hornet')
        with (patch.object(w, 'confirm_partial_merge', return_value='all') as confirm,
              patch('ui.operations.edit.QMessageBox.question') as extra,
              patch.object(w, 'prepare_for_annotation_edit', return_value=True),
              patch.object(w, 'after_model_changed'), patch.object(w, 'prompt_update_boutlist_fields')):
            w.command_class()
        confirm.assert_called_once()
        extra.assert_not_called()
        rows = w.session.working_df
        self.assertTrue(rows.loc[rows.track_id.eq(1), 'class'].eq('hornet').all())
        self.assertTrue(rows.loc[rows.track_id.eq(2), 'class'].eq('bee').all())
        with (patch.object(w, 'confirm_partial_merge', return_value='all') as confirm,
              patch('ui.operations.edit.QMessageBox.question') as extra,
              patch.object(w, 'prepare_for_annotation_edit', return_value=True),
              patch.object(w, 'after_model_changed'), patch.object(w, 'show_frame')):
            w.command_delete()
        confirm.assert_called_once()
        extra.assert_not_called()
        self.assertFalse(w.session.track_frames(1, kept_only=True))
        self.assertFalse(w.all_frames_check.isChecked())
        self.assertEqual(w.range_edit.text(), '5')

    def test_disabled_confirmation_does_not_widen_class_or_delete_scope(self):
        w = self.w
        w.id_edit.setText('1'); w.range_edit.setText('5')
        w.all_frames_check.setChecked(False)
        w.change_confirm_check.setCheckState(Qt.Unchecked)
        w.class_combo.setCurrentText('hornet')
        with (patch.object(w, 'confirm_partial_merge') as confirm, patch('ui.operations.edit.QMessageBox.question') as question,
              patch.object(w, 'prepare_for_annotation_edit', return_value=True), patch.object(w, 'after_model_changed'),
              patch.object(w, 'prompt_update_boutlist_fields'), patch.object(w, 'show_frame')):
            w.command_class()
            w.command_delete()
        confirm.assert_not_called(); question.assert_not_called()
        self.assertEqual(set(w.session.track_frames(1, kept_only=True)), set(range(1, 11))-{5})

    def test_external_boutlist_edits_reload_and_update_only_requested_fields(self):
        w = self.w
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'bouts.csv'
            path.write_text('bout_id,analysis_start_frame,notes\ncurrent,0007,old\n', encoding='utf-8')
            editor = BoutlistEditor(path)
            w._boutlist_editors[editor.path] = editor
            w.selected_boutlist_path = path
            path.write_text('bout_id,analysis_start_frame,notes\nother,0001,keep\ncurrent,0007,external\n', encoding='utf-8')
            with (patch('ui.operations.file.get_video_timeline', return_value=None),
                  patch.object(w, 'locate_or_choose_current_boutlist_row', side_effect=lambda table: table.index[table.bout_id.eq('current')][0]),
                  patch.object(w, 'confirm_boutlist_update', return_value=True),
                  patch('ui.operations.file.QMessageBox.warning') as failed):
                w.prompt_update_boutlist_fields({'analysis_start_frame': 9}, reason='Update Start')
            failed.assert_not_called()
            with path.open(encoding='utf-8-sig', newline='') as file:
                rows = list(csv.DictReader(file))
            self.assertEqual(rows[0], dict(bout_id='other', analysis_start_frame='0001', notes='keep'))
            self.assertEqual(rows[1], dict(bout_id='current', analysis_start_frame='9', notes='external'))
            self.assertEqual(editor.value(1, 'notes'), 'external')

    def merge_rows(self):
        w = self.w
        w.session.base_df = pd.DataFrame([dict(frame=f, track_id=tid, x=tid*100+f, y=20, w=5, h=5, **{'class': 'bee'})
            for tid, frames in ((1, (1, 2)), (2, (2, 3, 5)), (3, (3, 5, 6))) for f in frames])
        w.session.base_df['analysis_keep'] = 1
        w.session.rebuild()
        w.merge_target_edit.setText('1'); w.merge_source_edit.setText('2, 3')
        w.id_interpolate_between_check.setChecked(False)
        w.all_frames_check.setChecked(True)
        return w

    def test_merge_checks_source_source_overlap_and_keeps_each_selected_segment(self):
        w = self.merge_rows()
        with (patch.object(w, 'confirm_merge_overlap', side_effect=[QMessageBox.Yes, QMessageBox.No, QMessageBox.Yes]) as choose,
              patch.object(w,'ask_confirm_edit',return_value='apply'),
              patch.object(w, 'prepare_for_annotation_edit', return_value=True), patch.object(w, 'after_model_changed')):
            w.command_merge()
        self.assertEqual([call.args for call in choose.call_args_list], [(1, 2, (2, 2)), (2, 3, (3, 3)), (2, 3, (5, 5))])
        kept = w.session.working_df[w.session.working_df.analysis_keep.eq(1)]
        self.assertEqual(kept.groupby('frame').size().max(), 1)
        self.assertEqual(dict(zip(kept.frame, kept.x)), {1: 101, 2: 102, 3: 303, 5: 205, 6: 306})
        self.assertEqual(len(w.session.commands), 1)
        w.session.undo()
        self.assertEqual(len(w.session.working_df[w.session.working_df.analysis_keep.eq(1)]), 8)
        w.session.redo()
        self.assertEqual(len(w.session.working_df[w.session.working_df.analysis_keep.eq(1)]), 5)

    def test_merge_cancel_preserves_all_rows_and_source_conflicts_have_red_bands(self):
        w = self.merge_rows()
        self.assertEqual(w._merge_slider_ranges(1, [2, 3])[2], [(2, 3), (5, 5)])
        with patch.object(w,'ask_confirm_edit',return_value='apply'),patch.object(w, 'confirm_merge_overlap', side_effect=[QMessageBox.Yes, QMessageBox.Cancel]):
            w.command_merge()
        self.assertEqual(len(w.session.commands), 0)
        w.merge_source_label_btn.click()
        self.assertEqual((w.merge_target_edit.text(), w.merge_source_edit.text()), ('1', '2, 3'))
        w.merge_label_btn.click()
        self.assertEqual((w.merge_target_edit.text(), w.merge_source_edit.text()), ('2, 3', '1'))
        self.assertTrue(w.merge_source_label_btn.isFlat())

    def test_overlap_dialog_is_nonmodal_and_processes_timeline_events(self):
        w = self.w
        frames = []
        w.slider.seekRequested.connect(frames.append)
        def choose():
            box = w._merge_overlap_dialog
            self.assertEqual(box.windowModality(), Qt.NonModal)
            self.assertTrue(box.testAttribute(Qt.WA_ShowWithoutActivating))
            w.slider.seekRequested.emit(6)
            box.keep_first_btn.click()
        with patch.object(w, 'sync_video_to_frame'):
            QTimer.singleShot(0, choose)
            self.assertEqual(w.confirm_merge_overlap(2, 3, (4, 6)), QMessageBox.Yes)
        self.assertEqual(frames, [6])

    def test_merge_all_scope_is_confirmed_before_conflicts_and_never_repeats_them(self):
        w=self.merge_rows();w.all_frames_check.setChecked(False);w.range_edit.setText('5')
        events=[]
        def scope(_preview):events.append('scope');return 'all'
        def choose(*args,**kwargs):events.append((args,kwargs));return QMessageBox.Yes
        with patch.object(w,'confirm_partial_merge',side_effect=scope) as confirm, \
             patch.object(w,'confirm_merge_overlap',side_effect=choose), \
             patch.object(w,'ask_confirm_edit') as extra,patch.object(w,'after_model_changed'):
            w.command_merge()
        confirm.assert_called_once();extra.assert_not_called()
        self.assertEqual(events[0],'scope')
        self.assertEqual(len(events),4)
        self.assertEqual([item[1]['index'] for item in events[1:]],[1,2,3])
        self.assertEqual([item[1]['total'] for item in events[1:]],[3,3,3])
        self.assertEqual(len(w.session.commands),1)
        self.assertEqual(w.range_edit.text(),'5');self.assertFalse(w.all_frames_check.isChecked())

    def test_three_way_merge_can_keep_a_source_without_reasking_a_deleted_id(self):
        w=self.w
        w.session.base_df=pd.DataFrame([dict(frame=5,track_id=tid,x=tid*10,y=20,w=5,h=5,**{'class':'bee'}) for tid in (1,2,9)])
        w.session.rebuild();w.merge_target_edit.setText('9');w.merge_source_edit.setText('1,2')
        w.id_interpolate_between_check.setChecked(False);w.all_frames_check.setChecked(True)
        with patch.object(w,'ask_confirm_edit',return_value='apply'), \
             patch.object(w,'confirm_merge_overlap',side_effect=[QMessageBox.No,QMessageBox.No]) as choose, \
             patch.object(w,'after_model_changed'):
            w.command_merge()
        self.assertEqual([call.args for call in choose.call_args_list],[(9,1,(5,5)),(1,2,(5,5))])
        kept=w.session.frame_rows(5,drawable_only=True)
        self.assertEqual(kept[['track_id','x']].values.tolist(),[[9,20]])
        self.assertEqual(len(w.session.commands),1)
        w.session.undo();self.assertEqual(len(w.session.frame_rows(5,drawable_only=True)),3)

    def test_overlap_skip_preserves_the_interval_and_continues_other_conflicts(self):
        w=self.merge_rows()
        before=w.session.working_df.copy(deep=True)
        with patch.object(w,'ask_confirm_edit',return_value='apply'), \
             patch.object(w,'confirm_merge_overlap',side_effect=[QMessageBox.Ignore,QMessageBox.No,QMessageBox.Yes]), \
             patch.object(w,'after_model_changed'):
            w.command_merge()
        kept=w.session.working_df[w.session.working_df.analysis_keep.eq(1)]
        self.assertEqual(set(kept[kept.frame.eq(2)].track_id),{1,2})
        self.assertEqual(kept[kept.frame.ne(2)].groupby('frame').size().max(),1)
        self.assertEqual(set(kept[kept.frame.ne(2)].track_id),{1})
        self.assertIn('skipped 2',w.session.commands[-1].note)
        w.session.undo();pd.testing.assert_frame_equal(w.session.working_df,before)
        w.session.redo();self.assertEqual(set(w.session.frame_rows(2,drawable_only=True).track_id),{1,2})

    def test_skip_discards_prior_choices_in_the_same_three_way_interval(self):
        w=self.w
        w.session.base_df=pd.DataFrame([dict(frame=5,track_id=tid,x=tid*10,y=20,w=5,h=5,analysis_keep=1,**{'class':'bee'}) for tid in (1,2,3)])
        w.session.rebuild();w.merge_target_edit.setText('1');w.merge_source_edit.setText('2,3')
        w.id_interpolate_between_check.setChecked(False);w.all_frames_check.setChecked(True)
        before=w.session.working_df.copy(deep=True)
        with patch.object(w,'ask_confirm_edit',return_value='apply'), \
             patch.object(w,'confirm_merge_overlap',side_effect=[QMessageBox.Yes,QMessageBox.Ignore]), \
             patch.object(w,'after_model_changed'):
            w.command_merge()
        pd.testing.assert_frame_equal(w.session.working_df,before);self.assertFalse(w.session.commands)

    def test_overlap_skip_button_and_close_skip_but_cancel_aborts(self):
        from PySide6.QtWidgets import QPushButton
        w=self.w
        for choice,expected in (('Skip range',QMessageBox.Ignore),('close',QMessageBox.Ignore),('Cancel merge',QMessageBox.Cancel)):
            def choose(choice=choice):
                box=w._merge_overlap_dialog
                if choice=='close':box.close()
                else:next(button for button in box.findChildren(QPushButton) if button.text()==choice).click()
            QTimer.singleShot(0,choose)
            self.assertEqual(w.confirm_merge_overlap(2,3,(4,6)),expected)

    def test_overlap_goto_stays_open_and_buttons_identify_the_actual_ids(self):
        from PySide6.QtWidgets import QLabel,QPushButton
        w=self.w;w.range_edit.setText('2-8');errors=[]
        def inspect():
            box=w._merge_overlap_dialog
            try:
                buttons={button.text():button for button in box.findChildren(QPushButton)}
                self.assertEqual(set(buttons),{'Goto range','Keep ID 002','Keep ID 003','Skip range','Cancel merge'})
                self.assertTrue(any('2 / 4' in label.text() for label in box.findChildren(QLabel)))
                buttons['Goto range'].click();self.assertTrue(box.isVisible())
                self.assertEqual(w.range_edit.text(),'2-8')
                buttons['Keep ID 003'].click()
            except BaseException as exc:errors.append(exc);box.reject()
        with patch.object(w,'seek_frame') as seek:
            QTimer.singleShot(0,inspect)
            answer=w.confirm_merge_overlap(2,3,(4,6),index=2,total=4)
        if errors:raise errors[0]
        self.assertEqual(answer,QMessageBox.No);seek.assert_called_once_with(4)
