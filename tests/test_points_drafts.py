import unittest
import csv
from pathlib import Path
import tempfile
from unittest.mock import patch
from PySide6.QtCore import QEvent, QPointF, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QMessageBox
from core.reviewer_core import EditCommand
import test_edit_interaction_followup as fixtures


class PointsDraftTests(unittest.TestCase):
    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def test_points_values_have_content_tips_and_segment_option_is_in_points(self):
        w = self.w
        w.session.working_analysis_start_frame = 1438
        w.session.working_analysis_end_frame = 16438
        w.session.working_capture_frame = 12000
        w.session.working_hive_x_px, w.session.working_hive_y_px = 1348, 1119
        w.session.working_info_points.update(captor_id_at_capture=123, victim_id_at_capture=456)
        w.update_point_buttons()
        expected = dict(set_start_btn='1438', set_end_btn='16438', capture_btn='12000',
                        hive_btn='1348, 1119', captor_point_btn='123', victim_point_btn='456')
        for name, value in expected.items():
            button = getattr(w, name)
            self.assertEqual(button.text(), value)
            self.assertEqual(button.toolTip(), value)
            self.assertTrue(w.point_value_labels[name].toolTip())
            self.assertFalse(button.maximumWidth() == button.minimumWidth())
        layout = w.points_tab_widget.layout()
        self.assertEqual(layout.getItemPosition(layout.indexOf(w.compact_save_check)), (2, 0, 1, 2))
        self.assertEqual(layout.getItemPosition(layout.indexOf(w.save_target_only_check)), (2, 2, 1, 2))
        self.assertEqual(layout.getItemPosition(layout.indexOf(w.info_event_verify_btn)), (2, 4, 1, 2))
        self.assertEqual(w.compact_save_check.text(),'Compact save')
        self.assertEqual(w.save_target_only_check.text(),'Target seg only')
        self.assertEqual(w.sync_points_to_boutlist_btn.text(), 'Sync to Boutlist')
        self.assertEqual(w.sync_points_from_boutlist_btn.text(), 'Sync from Boutlist')
        self.assertEqual(layout.getItemPosition(layout.indexOf(w.review_notes_edit)), (2, 7, 1, 3))
        for button, label in ((w.sync_points_to_boutlist_btn, w.point_value_labels['capture_btn']),
                              (w.sync_points_from_boutlist_btn, w.point_value_labels['hive_btn'])):
            self.assertEqual(layout.getItemPosition(layout.indexOf(button))[1],
                             layout.getItemPosition(layout.indexOf(label))[1])
        for check in (w.goto_point_check, w.set_point_check):
            self.assertTrue(layout.itemAt(layout.indexOf(check)).alignment() & Qt.AlignRight)
        w.save_target_only_check.setChecked(True)
        self.assertTrue(w.save_target_only)
        self.assertNotIn('save_csv/target_only', w.display_settings_values())
        w.reset_export_selection()
        self.assertFalse(w.save_target_only_check.isChecked())

    def test_hive_symbol_click_does_not_enter_editing_in_either_point_mode(self):
        w = self.w
        w.session.working_hive_x_px, w.session.working_hive_y_px = 70, 50
        for mode in (w.goto_point_check, w.set_point_check):
            mode.setChecked(True)
            with patch.object(w, 'handle_hive_button') as edit, patch.object(w, 'show_frame'):
                w.handle_canvas_click(70, 50, False, False)
            edit.assert_not_called()
            self.assertFalse(w.setting_hive)

    def mode(self):
        w = self.w
        w.set_point_check.setChecked(True)
        return w

    def outside(self):
        w = self.w
        global_pos = w.mapToGlobal(w.rect().topLeft())
        event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(0, 0), QPointF(global_pos),
                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.assertFalse(w.point_picking_filter.eventFilter(w, event))

    def test_captor_and_victim_select_clear_and_apply_only_on_second_button_click(self):
        w = self.mode()
        for key, button in (('captor_id_at_capture', w.captor_point_btn),
                            ('victim_id_at_capture', w.victim_point_btn)):
            w.session.working_info_points[key] = 2
            button.click()
            self.assertTrue(button.isChecked())
            with patch.object(w, 'show_frame'):
                w.handle_canvas_click(50, 20, False, False)
            self.assertEqual(w._identity_point_draft, 1)
            self.assertEqual(w.session.working_info_points[key], 2)
            self.outside()
            self.assertIsNone(w._identity_point_draft)
            w.set_selection_id_edit_text()
            self.assertIsNone(w._identity_point_draft, 'Refresh must not restore a cleared draft')
            with (patch.object(w, 'prepare_for_annotation_edit', return_value=True), patch.object(w, 'after_model_changed'),
                  patch.object(w, 'prompt_update_boutlist_fields') as sync):
                button.click()
            self.assertIsNone(sync.call_args.args[0][key])
            self.assertTrue(sync.call_args.kwargs['include_empty'])
            self.assertIsNone(w.session.working_info_points.get(key))
            self.assertIsNone(w.setting_identity_point)
            self.assertFalse(button.isChecked())
            self.assertEqual(w.session.commands[-1].op, 'set_info_points')

    def test_hive_inside_image_stages_position_outside_clears_and_second_click_commits(self):
        w = self.mode()
        w.session.working_hive_x_px, w.session.working_hive_y_px = 10, 10
        w.hive_btn.click()
        w.handle_canvas_click(60, 30, False, False)
        self.assertEqual(w._hive_point_draft, (60, 30))
        self.assertEqual(w.session.working_hive_x_px, 10)
        self.outside()
        with (patch.object(w, 'prepare_for_annotation_edit', return_value=True),
              patch.object(w, 'after_model_changed'), patch.object(w, 'prompt_update_boutlist_fields')):
            w.hive_btn.click()
        self.assertIsNone(w.session.working_hive_x_px)
        self.assertIsNone(w.session.working_hive_y_px)
        self.assertEqual(w.session.commands[-1].op, 'set_hive')
        self.assertFalse(w.setting_hive)

    def test_confirm_edit_clear_button_applies_the_clear_command(self):
        w = self.mode()
        command = EditCommand('set_capture', {'capture_frame': 5})
        clear = EditCommand('set_capture', {'capture_frame': None})
        def click_clear():
            box = QApplication.activeModalWidget()
            self.assertIsInstance(box, QMessageBox)
            next(button for button in box.buttons() if button.text() == 'Clear').click()
        QTimer.singleShot(0, click_clear)
        with patch.object(w, 'confirm_and_apply', return_value=True) as apply:
            self.assertTrue(w.confirm_point_edit(command, clear))
        apply.assert_called_once_with(clear, confirm=False)

    def test_switching_to_goto_cancels_drafts_and_mode_buttons(self):
        w = self.mode()
        w.hive_btn.click()
        w.goto_point_check.setChecked(True)
        self.assertFalse(w.setting_hive)
        self.assertFalse(w.hive_btn.isChecked())
        w.set_point_check.setChecked(True)
        w.captor_point_btn.click()
        w.goto_point_check.setChecked(True)
        self.assertIsNone(w.setting_identity_point)
        self.assertFalse(w.captor_point_btn.isChecked())

    def test_start_and_end_only_submit_the_named_boundary(self):
        w = self.mode()
        for name, key in (('start', 'start_frame'), ('end', 'end_frame')):
            with patch.object(w, 'confirm_point_edit') as confirm:
                w.handle_named_point(name)
            command, clear = confirm.call_args.args
            self.assertEqual(command.params, {key: w.current_frame})
            self.assertEqual(clear.params, {key: None})
            preview = w.session.preview_command(command)
            self.assertNotIn('End' if name == 'start' else 'Start', preview)
            fields = w.boutlist_fields_for_command(clear)
            self.assertEqual(fields, {'analysis_'+key: None})

    def test_partial_window_commands_keep_other_boundary_in_incremental_and_replay_paths(self):
        s = self.w.session
        s.analysis_start_frame, s.analysis_end_frame = 2, 10
        s.working_analysis_start_frame, s.working_analysis_end_frame = 2, 10
        s.add_command(EditCommand('set_window', {'start_frame': 4}))
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, 10))
        s.add_command(EditCommand('set_window', {'end_frame': None}))
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, None))
        s.undo()
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, 10))
        s.undo()
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (2, 10))
        s.redo()
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, 10))
        s.redo()
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, None))
        s.rebuild()
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, None))

    def test_clearing_point_commands_requests_boutlist_empty_value_sync(self):
        w = self.w
        for command in (EditCommand('set_window', {'end_frame': None}),
                        EditCommand('set_capture', {'capture_frame': None}),
                        EditCommand('set_hive', {'x': None, 'y': None})):
            with (patch.object(w, 'prepare_for_annotation_edit', return_value=True),
                  patch.object(w, 'after_model_changed'), patch.object(w, 'begin_processing'),
                  patch.object(w, 'end_processing'), patch.object(w, 'prompt_update_boutlist_fields') as sync):
                self.assertTrue(w.confirm_and_apply(command, confirm=False))
            self.assertTrue(sync.call_args.kwargs['include_empty'])
            self.assertTrue(all(value is None for value in sync.call_args.args[0].values()))

    def test_confirmed_boutlist_clear_writes_empty_cell_and_preserves_other_text(self):
        w = self.w
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'boutlist.csv'
            path.write_text('start_custom,end_custom,notes\n0007,0009,unchanged\n', encoding='utf-8')
            w._boutlist_field_mapping = dict(w._boutlist_field_mapping,
                analysis_start_frame='start_custom', analysis_end_frame='end_custom')
            w.selected_boutlist_path = path
            w.selected_boutlist_row_index = 0
            with (patch('ui.operations.file.get_video_timeline', return_value=None),
                  patch.object(w, 'locate_or_choose_current_boutlist_row', return_value=0),
                  patch('ui.operations.file.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes) as question):
                w.prompt_update_boutlist_fields({'analysis_start_frame': None}, reason='Clear Start', include_empty=True)
            question.assert_called_once()
            with path.open(encoding='utf-8-sig', newline='') as file:
                row = next(csv.DictReader(file))
            self.assertEqual(row, {'start_custom': '', 'end_custom': '0009', 'notes': 'unchanged'})
