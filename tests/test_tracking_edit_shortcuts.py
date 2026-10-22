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
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.scale_tab_widget)
        w.scale_edit_active=True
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
        w.close_scale_angle_editor();w.scale_edit_active=False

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
        host=w.ensure_native_video_host();w.canvas_is_native_overlay=True
        with patch.object(host,'setFocus') as focus,patch('ui.input.QApplication.focusWidget',return_value=w.id_edit):
            w.focus_playback()
        w.canvas_is_native_overlay=False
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

    def test_wheel_is_clamped_and_alt_steps_five_in_canvas_and_native_video(self):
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
        with patch.object(w, 'step_frame') as step:
            w.handle_native_video_event(self.wheel(-720, Qt.AltModifier))
        step.assert_called_once_with(1)
        with patch.object(w,'step_frame') as step:
            w.handle_native_video_event(self.wheel(720,Qt.ShiftModifier))
        step.assert_called_once_with(-10)

    def test_horizontal_alt_wheel_is_not_lost(self):
        event=QWheelEvent(QPointF(10,10),QPointF(10,10),QPoint(),QPoint(120,0),Qt.NoButton,Qt.AltModifier,Qt.NoScrollPhase,False)
        spy=QSignalSpy(self.w.canvas.wheelFrame)
        self.w.canvas.wheelEvent(event)
        self.assertEqual(spy.at(0)[0],-1)
        with patch.object(self.w,'step_frame') as step:
            self.w.handle_native_video_event(event)
        step.assert_called_once_with(-1)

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
        with patch.object(self.w,'step_frame') as step:
            self.w.handle_native_video_event(press)
            for _ in range(24):
                self.w.handle_native_video_event(self.wheel(120))
            self.w.handle_native_video_event(release)
            self.w.handle_native_video_event(self.wheel(120,buttons=Qt.MiddleButton))
            step.assert_not_called()
            self.w.handle_native_video_event(self.wheel(-120))
            step.assert_called_once_with(1)

    def test_pixel_only_wheel_momentum_packets_reach_canvas_and_native_video(self):
        event=QWheelEvent(QPointF(10,10),QPointF(10,10),QPoint(0,-5),QPoint(),
                          Qt.NoButton,Qt.NoModifier,Qt.ScrollMomentum,False)
        spy=QSignalSpy(self.w.canvas.wheelFrame)
        self.w.canvas.wheelEvent(event)
        self.assertEqual(spy.count(),1);self.assertEqual(spy.at(0)[0],1)
        with patch.object(self.w,'step_frame') as step:
            self.w.handle_native_video_event(event)
        step.assert_called_once_with(1)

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
                  patch('ui.operations.file.QMessageBox.question', return_value=QMessageBox.Yes),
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
              patch('ui.operations.edit.QMessageBox.question', return_value=QMessageBox.Yes),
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
        with patch.object(w, 'confirm_merge_overlap', side_effect=[QMessageBox.Yes, QMessageBox.Cancel]):
            w.command_merge()
        self.assertEqual(len(w.session.commands), 0)
        w.merge_source_label_btn.click()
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
            box.button(QMessageBox.Yes).click()
        with patch.object(w, 'sync_video_to_frame'):
            QTimer.singleShot(0, choose)
            self.assertEqual(w.confirm_merge_overlap(2, 3, (4, 6)), QMessageBox.Yes)
        self.assertEqual(frames, [6])
