import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import pandas as pd
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog
from ui.widgets import QComboBox
import test_settings_roundtrip


class EditInteractionFollowupTests(unittest.TestCase):
    def test_position_auto_next_uses_reverse_and_final_submit_stays_put(self):
        w=self.w
        w.change_continuous_check.setChecked(True);w.change_next_frame_check.setChecked(True)
        with patch.object(w,'command_apply_change',return_value=True), \
                patch.object(w,'change_edit_has_input',return_value=True), \
                patch.object(w,'step_continuous_change_frame') as step, \
                patch.object(w,'finalize_continuous_change'),patch.object(w,'set_change_edit_active'):
            w.submit_change_edit('apply');w.submit_change_edit('enter')
            step.assert_not_called()
            w.submit_change_edit('right');step.assert_called_once()
        w.set_widget_value_quietly(w.reverse_play_check,True)
        with patch.object(w,'sync_video_to_frame') as seek,patch.object(w,'schedule_continuous_change_fields'):
            w.step_continuous_change_frame()
        seek.assert_called_once_with(4,update_panels=False)
        with patch.object(w,'submit_change_edit',return_value=True) as submit:
            w.apply_change_btn.setChecked(True)
            w.apply_current_pending_operation()
        submit.assert_called_once_with('enter')

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        scope = test_settings_roundtrip.SettingsRoundtripTests.window(self, Path(folder.name)/'settings.ini')
        self.w = scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        w = self.w
        w._recovery_enabled = False
        w.session.set_video_info('sample.mp4', fps=25, total_frames=100, width=200, height=100)
        w.session.base_df = pd.DataFrame([
            dict(frame=f, track_id=tid, x=f*10, y=tid*20, w=5, h=5, **{'class': 'bee'})
            for tid in (1, 2) for f in range(1, 11)])
        w.session.rebuild()
        w.current_frame = 5
        w.active_track_id = 1
        w.selected_track_ids = {1}
        w.canvas.set_image(QImage(200, 100, QImage.Format.Format_RGB32))

    def test_partial_interpolation_capture_keeps_frame_without_selection(self):
        w = self.w
        w.selected_track_ids.clear()
        w.active_track_id = None
        with patch.object(w, 'current_active_row', return_value=None), \
             patch.object(w, 'current_active_manual_point', return_value=None), \
             patch('ui.operations.interpolate.QMessageBox.warning') as warning:
            w.use_a_btn.click()
        self.assertEqual(w.anchor_field_edits['a']['frame'].text(), '5')
        self.assertEqual(w.anchor_field_edits['a']['id'].text(), '')
        warning.assert_not_called()

    def test_partial_capture_does_not_reuse_geometry_from_another_frame(self):
        w = self.w
        fields = w.anchor_field_edits['a']
        fields['frame'].setText('1')
        fields['x'].setText('99')
        with patch.object(w, 'current_active_row', return_value=None), \
             patch.object(w, 'current_active_manual_point', return_value=None):
            w.use_a_btn.click()
        self.assertEqual(fields['id'].text(), '001')
        self.assertEqual(fields['frame'].text(), '5')
        self.assertEqual(fields['x'].text(), '')

    def test_swap_accepts_zero_one_then_two_ids(self):
        w = self.w
        with patch.object(w, 'current_swap_selection_rows', return_value=[]), \
             patch('ui.operations.interpolate.QMessageBox.warning') as warning:
            w.selected_track_ids.clear()
            w.active_track_id = None
            w.use_swap_a_btn.click()
            self.assertEqual(w.swap_field_edits['begin']['frame'].text(), '5')
            w.selected_track_ids = {1}
            w.use_swap_a_btn.click()
            self.assertEqual(w.swap_field_edits['begin']['a'].text(), '001')
            self.assertEqual(w.swap_field_edits['begin']['b'].text(), '')
            w.selected_track_ids = {2}
            w.use_swap_a_btn.click()
            self.assertEqual(w.swap_field_edits['begin']['b'].text(), '002')
        warning.assert_not_called()

    def delete_interval(self, *, include=False, target=None, accept=True):
        w = self.w
        class ConfirmDialog(QDialog):
            def exec(dialog):
                dialog.findChild(QCheckBox).setChecked(include)
                if target is not None:
                    dialog.findChild(QComboBox).setEditText(target)
                return QDialog.DialogCode.Accepted if accept else QDialog.DialogCode.Rejected
        def apply(command, **kwargs):
            w.session.add_command(command)
            return True
        with patch('ui.operations.interpolate.QDialog', ConfirmDialog), \
             patch.object(w, 'confirm_and_apply', side_effect=apply) as applied:
            w.command_delete_interpolation_interval()
        return applied

    def endpoints(self, a=3, b=7, id_a='1', id_b='1'):
        for which, frame, tid in (('a', a, id_a), ('b', b, id_b)):
            fields = self.w.anchor_field_edits[which]
            fields['frame'].setText(str(frame))
            fields['id'].setText(tid)

    def test_endpoint_delete_preserves_common_scope_and_other_id(self):
        w = self.w
        self.endpoints(a=7, b=3)
        w.id_edit.setText('2')
        w.range_edit.setText('1-100')
        w.set_widget_value_quietly(w.all_frames_check, True)
        applied = self.delete_interval()
        command = applied.call_args.args[0]
        self.assertEqual(command.params, {'track_id': 1, 'ranges': [(4, 6)]})
        self.assertEqual(w.session.track_rows(1).frame.tolist(), [1, 2, 3, 7, 8, 9, 10])
        self.assertEqual(len(w.session.track_rows(2)), 10)
        self.assertEqual(len(w.session.commands), 1)
        self.assertEqual(w.id_edit.text(), '2')
        self.assertEqual(w.range_edit.text(), '1-100')
        self.assertTrue(w.all_frames_check.isChecked())
        w.session.undo()
        self.assertEqual(len(w.session.track_rows(1)), 10)

    def test_endpoint_delete_explicit_target_and_include_endpoints(self):
        self.endpoints(id_a='1', id_b='2')
        applied = self.delete_interval(include=True, target='2')
        self.assertEqual(applied.call_args.args[0].params, {'track_id': 2, 'ranges': [(3, 7)]})
        self.assertEqual(len(self.w.session.track_rows(1)), 10)

    def test_cancel_delete_and_empty_interior_leave_data_unchanged(self):
        self.endpoints()
        self.delete_interval(accept=False).assert_not_called()
        self.endpoints(a=3, b=4)
        self.delete_interval().assert_not_called()
        self.assertEqual(len(self.w.session.commands), 0)

    def test_partial_anchors_show_only_on_interpolate_page(self):
        w = self.w
        self.endpoints()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget)
        w.update_slider_marks()
        self.assertEqual(w.slider.interpolation_anchors, [('A', 3), ('B', 7)])
        w.edit_tabs.setCurrentIndex(0)
        self.assertEqual(w.slider.interpolation_anchors, [])

    def test_continuous_right_click_ignores_visible_page_and_camera_selection(self):
        w = self.w
        w.change_continuous_check.setChecked(True)
        w.apply_change_btn.setChecked(True)
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget)
        w.command_mode_tabs.setCurrentWidget(w.camera_tab_widget)
        w.selected_camera_anchor_index = 0
        with patch.object(w, 'submit_change_edit', return_value=True) as submit, \
             patch.object(w, 'add_camera_motion_keyframe') as camera:
            w.handle_canvas_confirm_requested()
        submit.assert_called_once_with('right')
        camera.assert_not_called()

    def test_goto_hive_symbol_does_not_intercept_canvas_selection(self):
        w = self.w
        w.goto_point_check.setChecked(True)
        w.session.working_hive_x_px = 50
        w.session.working_hive_y_px = 20
        with patch.object(w, 'handle_hive_button') as hive, \
             patch.object(w, 'show_frame'), patch.object(w, 'request_selection_indicator'):
            w.handle_canvas_click(50, 20, False, False)
        hive.assert_not_called()
        self.assertEqual(w.active_track_id, 1)

    def test_continuous_right_click_reaches_canvas_with_pending_tracking(self):
        from tracking.tracking_models import TrackingBuffer
        w = self.w
        w.change_continuous_check.setChecked(True)
        w.apply_change_btn.setChecked(True)
        ctrl = w.tracking_controller
        ctrl.buffer = TrackingBuffer(w.session,1,'bee','manual')
        event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(20,20), QPointF(20,20),
                           Qt.MouseButton.RightButton, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier)
        try:
            with patch.object(w,'submit_change_edit',return_value=True) as submit, patch.object(ctrl,'finish') as finish:
                QApplication.sendEvent(w.canvas,event)
            submit.assert_called_once_with('right')
            finish.assert_not_called()
        finally:
            ctrl.buffer = None

    def test_manual_interval_delete_uses_named_target_not_current_selection(self):
        w = self.w
        w.manual_bundle = SimpleNamespace(tracks=[pd.DataFrame([
            dict(manual_track_name=name,frame=f,x_px=20,y_px=20) for f in range(1,6)])
            for name in ('target','other')])
        w.selected_manual_keys = {('other',3,0)}
        with patch.object(w,'manual_aligned_frames_for_track',side_effect=lambda track: track['frame']), \
             patch.object(w,'push_manual_undo') as undo, patch.object(w,'rebuild_manual_track_views'):
            self.assertEqual(w.apply_manual_delete([(2,4)],names={'target'}),3)
        undo.assert_called_once()
        self.assertEqual(w.manual_bundle.tracks[0].frame.tolist(),[1,5])
        self.assertEqual(w.manual_bundle.tracks[1].frame.tolist(),[1,2,3,4,5])

    def test_ctrl_release_delays_trail_picking_and_second_press_restarts_wait(self):
        w = self.w
        w.trail_before_check.setChecked(True)
        w.before_trail_simple_check.setChecked(True)
        w.pick_trail_check.setChecked(True)
        w.pick_all_check.setChecked(True)
        interaction = w.tracking_input
        pos = interaction.point(40, 20)
        self.assertIsNotNone(interaction.nearest_trail_point(pos, modifiers=Qt.KeyboardModifier.NoModifier))
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            interaction.eventFilter(w.canvas, QKeyEvent(kind, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier))
        self.assertTrue(interaction.pick_resume_timer.isActive())
        self.assertEqual(interaction.pick_resume_timer.interval(), 3000)
        self.assertIsNone(interaction.nearest_trail_point(pos, modifiers=Qt.KeyboardModifier.NoModifier))
        interaction.eventFilter(w.canvas, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier))
        self.assertFalse(interaction.pick_resume_timer.isActive())
        interaction.eventFilter(w.canvas, QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier))
        self.assertTrue(interaction.pick_resume_timer.isActive())
        interaction.pick_resume_timer.stop()
        self.assertIsNotNone(interaction.nearest_trail_point(pos, modifiers=Qt.KeyboardModifier.NoModifier))
        self.assertTrue(w.pick_trail_check.isChecked())

    def test_continuous_add_updates_yellow_and_green_bands_immediately(self):
        w = self.w
        w.change_continuous_check.setChecked(True)
        w.apply_change_btn.setChecked(True)
        w.id_edit.setText('1')
        w.range_edit.setText('20')
        w.current_frame = 20
        w.set_widget_value_quietly(w.all_frames_check, False)
        for widget, value in ((w.x_edit, 40), (w.y_edit, 50), (w.w_edit, 9), (w.h_edit, 11)):
            widget.setText(str(value))
        with patch.object(w, 'edit_confirmation_required', return_value=False), \
             patch.object(w, 'update_change_preview'), patch.object(w, 'restore_continuous_draw_preview'):
            self.assertTrue(w.command_update_box(['x','y','w','h']))
        self.assertIn((20, 20), w.slider.id_ranges)
        self.assertEqual(w.slider.extra_bands, [([(20, 20)], (40,210,80), 10)])
        with patch.object(w, 'seek_frame'):
            self.assertTrue(w.undo_continuous_step())
            self.assertNotIn((20, 20), w.slider.id_ranges)
            self.assertEqual(w.slider.extra_bands, [])
            self.assertTrue(w.undo_continuous_step(redo=True))
        self.assertIn((20, 20), w.slider.id_ranges)
        self.assertEqual(w.slider.extra_bands[0][0], [(20, 20)])


if __name__ == '__main__':
    unittest.main()
