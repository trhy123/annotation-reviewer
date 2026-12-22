"""Selection, open-file identity and persistent Tracking regressions."""
from pathlib import Path
from unittest.mock import patch
import unittest
import numpy as np
import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QTableWidgetItem
from core.annotation_import import tag_loaded_sources, csv_append_command
from core.annotation_store import ResultStore
from ui.tables import apply_configured_table_sort
import test_edit_interaction_followup as fixtures
from tracking.tracking_engine import TrackingEngine
from tracking.tracking_models import TrackingSettings


class SelectionTrackingLifecycleTests(unittest.TestCase):
    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def ids(self, count=60):
        w = self.w
        w.session.base_df = pd.DataFrame([
            dict(frame=5, track_id=i, x=10+i, y=30, w=5, h=5, **{'class': 'bee' if i%2 else 'hornet'})
            for i in range(1, count+1)])
        w.session.rebuild()
        w.tabs.setCurrentWidget(w.ids_table_widget)
        w.show()
        self.app.processEvents()
        w.update_ids_table()
        return w.ids_bee_table

    def test_all_ids_is_authoritative_even_with_a_truncated_text_field(self):
        w = self.w
        self.ids()
        w.all_ids_check.setChecked(True)
        self.assertEqual(w.selected_track_ids, set(range(1, 61)))
        w.id_edit.setMaxLength(3)
        w.set_id_edit_text(w.selected_track_ids, force=True)
        self.assertTrue(w.all_ids_check.isChecked())
        self.assertEqual(w.selected_or_field_ids(), set(range(1, 61)))
        with patch.object(w, 'after_model_changed'), patch.object(w, 'show_frame'):
            w.change_confirm_check.setChecked(False)
            w.command_delete()
        self.assertTrue(w.session.working_df.empty)
        self.assertEqual(len(w.session.commands), 1)
        w.session.undo()
        self.assertEqual(set(w.session.working_df.track_id), set(range(1, 61)))

    def test_shift_uses_current_sorted_order_and_retains_native_anchor(self):
        w = self.w
        table = self.ids()
        table._review_sort_section = 1
        table._review_sort_order = Qt.SortOrder.DescendingOrder
        apply_configured_table_sort(table)
        table.setFocus()
        def click(row, modifiers=Qt.NoModifier):
            point = table.visualItemRect(table.item(row, 0)).center()
            with patch.object(w, 'sync_video_to_frame'):
                QTest.mouseClick(table.viewport(), Qt.LeftButton, modifiers, point)
        click(1)
        self.assertEqual(w.selected_track_ids, {57})
        click(4, Qt.ShiftModifier)
        self.assertEqual(w.selected_track_ids, {57, 55, 53, 51})
        self.assertEqual({i.row() for i in table.selectionModel().selectedRows()}, {1, 2, 3, 4})

    def test_ids_ctrl_a_selects_only_the_focused_class_section(self):
        w = self.w
        table = self.ids()
        table.setFocus()
        QTest.keyClick(table, Qt.Key_A, Qt.ControlModifier)
        self.assertEqual(w.selected_track_ids, set(range(1, 61, 2)))
        self.assertEqual(sum(len(t.selectionModel().selectedRows()) for t in w.ids_tables.values()), 30)
        self.assertTrue(w.all_frames_check.isChecked())
        self.assertEqual(w.current_ranges(), [(5, 5)])

    def test_sorted_programmatic_selection_centers_selected_item_and_multiselect_does_not(self):
        w = self.w
        table = self.ids()
        table._review_sort_section = 1
        table._review_sort_order = Qt.SortOrder.DescendingOrder
        w.selected_track_ids = {3}
        with patch.object(table, 'scrollToItem') as scroll:
            w.update_ids_table()
        self.assertEqual(scroll.call_args.args[0].data(Qt.UserRole), 3)
        self.assertEqual(table.currentItem().data(Qt.UserRole), 3)
        w.selected_track_ids = {3, 5}
        with patch.object(table, 'scrollToItem') as scroll:
            w.update_ids_table()
        scroll.assert_not_called()

    def test_selected_id_ctrl_a_survives_focus_refresh_and_shift_selects_from_current_frame(self):
        w = self.w
        w.tabs.setCurrentWidget(w.track_table_widget)
        w.show()
        w.update_track_table()
        table = w.track_table
        self.assertTrue(table.currentItem().isSelected())
        self.assertEqual(table.currentItem().data(Qt.UserRole+2), 5)
        table.setFocus()
        QTest.keyClick(table, Qt.Key_A, Qt.ControlModifier)
        self.assertEqual(len(w.selected_uids), 10)
        w.update_track_table()
        self.assertEqual(len([row for row in w.selected_table_rows(table) if row[0]]), 10)

    def test_current_frame_ctrl_a_selects_every_row_and_range(self):
        w = self.w
        w.tabs.setCurrentWidget(w.current_frame_splitter)
        w.show()
        w.update_frame_table()
        w.frame_table.setFocus()
        QTest.keyClick(w.frame_table, Qt.Key_A, Qt.ControlModifier)
        self.assertEqual(w.selected_track_ids, {1, 2})
        self.assertEqual(len(w.selected_uids), 2)

    def test_alt_c_shortcut_in_a_data_table_changes_class_instead_of_searching_text(self):
        w = self.w
        with patch.object(w, 'command_class') as change:
            QTest.keyClick(w.frame_table, Qt.Key_C,Qt.AltModifier)
        change.assert_called_once()

    def test_over_time_rectangle_can_select_a_large_number_of_ids(self):
        w = self.w
        w.session.base_df = pd.DataFrame([
            dict(frame=1+i%3, track_id=i, x=30, y=30, w=5, h=5, **{'class':'bee'})
            for i in range(1,1201)])
        w.session.rebuild()
        w.all_ids_check.setChecked(True)
        w.choose_range_over_time_check.setChecked(True)
        w.start_box_range_select()
        self.assertIsNone(w._box_select_scope['ids'])
        with patch.object(w, 'sync_video_to_frame'):
            w.select_boxes_in_video_rect(dict(x=50,y=50,w=100,h=100))
        self.assertEqual(w.selected_track_ids, set(range(1,1201)))
        self.assertEqual(len(w.selected_uids), 1200)
        self.assertEqual(w.current_ranges(), [(1,3)])

    def test_sort_does_not_emit_partial_selection_or_discard_all_ids(self):
        w = self.w
        self.ids()
        w.all_ids_check.setChecked(True)
        table = w.ids_bee_table
        with patch.object(w, 'ids_table_selection_changed') as changed:
            table._review_sort_section = 1
            table._review_sort_order = Qt.SortOrder.DescendingOrder
            apply_configured_table_sort(table)
        changed.assert_not_called()
        self.assertTrue(w.all_ids_check.isChecked())
        self.assertEqual(len(w.selected_track_ids), 60)

    def test_manual_summary_all_and_shift_selection_use_every_selected_name(self):
        w = self.w
        table = w.manual_summary_table
        table.setColumnCount(1)
        table.setRowCount(3)
        for i, name in enumerate(('bee-a', 'bee-b', 'bee-c')):
            item = QTableWidgetItem(name)
            item.setData(Qt.UserRole, name)
            table.setItem(i, 0, item)
        with (patch.object(w, 'manual_keys_for_names', side_effect=lambda names: {(n,5,0) for n in names}),
              patch.object(w, 'manual_track_names', return_value=['bee-a','bee-b','bee-c']),
              patch.object(w, 'update_manual_frame_table'), patch.object(w, 'update_manual_binding_table'),
              patch.object(w, 'sync_video_to_frame'), patch.object(w, 'sync_range_after_id_selection')):
            QTest.keyClick(table, Qt.Key_A, Qt.ControlModifier)
            self.assertEqual(w.selected_manual_whole_track_names, {'bee-a','bee-b','bee-c'})
            w.select_table_rows(table, [0, 1])
            w.manual_summary_clicked(1, 0)
            self.assertEqual(w.selected_manual_whole_track_names, {'bee-a','bee-b'})

    def test_current_open_project_replaces_historical_csv_labels_but_preserves_provenance(self):
        w = self.w
        w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
        path = Path(w.settings.fileName()).parent/'current.sqlite'
        rows = w.session.working_df.copy()
        rows['detected'] = 1
        rows['confidence'] = 90
        rows['source_annotation_path'] = ['old-a.csv', 'old-b.csv'] * (len(rows)//2)
        with ResultStore(path) as store:
            store.save(rows)
        w.session.load_annotation(path)
        tag_loaded_sources(w.session, path)
        w.inference_ui.raw_cache = path
        w.update_file_panel()
        self.assertEqual(w.file_annotation_stack.currentIndex(), 0)
        from app.config import resolve_config_path
        self.assertTrue(w.file_annotation_edit.text())
        self.assertEqual(resolve_config_path(w.file_annotation_edit.text(), Path.cwd()).resolve(), path.resolve())
        self.assertEqual(w.file_annotation_combo.count(), 1)
        other = path.parent/'append.csv'
        rows.iloc[:1].to_csv(other, index=False)
        command, _ = csv_append_command(other, w.session.working_df)
        w.session.add_command(command)
        w.update_file_panel()
        self.assertEqual(w.file_annotation_stack.currentIndex(), 1)
        self.assertEqual({w.file_annotation_combo.itemData(i) for i in range(w.file_annotation_combo.count())},
                         {str(path.resolve()), str(other.resolve())})
        self.assertIn('old-a.csv', w.session.working_df.source_annotation_path.tolist())

    def manual(self):
        w = self.w
        ctrl = w.tracking_controller
        ctrl.panel.auto_next.setChecked(False)
        with patch.object(w, 'confirm_tracking_id', return_value=3), patch.object(w, 'prepare_for_annotation_edit', return_value=True):
            ctrl.alt_point(50, 30)
        self.addCleanup(ctrl.cancel)
        ctrl.end_alt()
        return ctrl

    def test_alt_release_and_navigation_keep_manual_identity_until_finish(self):
        w = self.w
        w.tracking_controller.panel.track_id.setText('3')
        ctrl = self.manual()
        self.assertTrue(ctrl.manual_active)
        buffer = ctrl.buffer
        ctrl.navigation()
        w.current_frame = 6
        with patch.object(w, 'confirm_tracking_id', side_effect=AssertionError('must reuse session')):
            ctrl.alt_point(60, 30)
            ctrl.end_alt()
        self.assertIs(ctrl.buffer, buffer)
        self.assertEqual(ctrl.panel.track_id.text(), '3')
        self.assertEqual(buffer.track_id, 3)
        self.assertEqual(set(buffer.rows), {5, 6})
        self.assertEqual(len(w.session.commands), 0)
        ctrl.finish()
        self.assertIsNone(ctrl.buffer)
        self.assertEqual(len(w.session.commands), 1)

    def test_play_and_seek_pause_auto_without_clearing_templates_or_pending_rows(self):
        w = self.w
        ctrl = self.manual()
        engine = TrackingEngine(np.random.default_rng(2).integers(0,255,(100,200,3),dtype=np.uint8),
                                5, dict(x=50,y=30,w=9,h=9), TrackingSettings())
        ctrl.engine = engine
        ctrl.template_ready = True
        ctrl.running = True
        with patch.object(w, 'native_playback_enabled', return_value=False), patch.object(w, 'start_decode_worker'), patch.object(w, 'show_frame'):
            w.toggle_play()
        self.assertFalse(ctrl.running)
        self.assertIs(ctrl.engine, engine)
        self.assertTrue(ctrl.buffer.rows)
        w.timer.stop()
        with patch.object(w, 'show_frame'), patch.object(w, 'native_seek_frame'):
            w.step_frame(1)
        self.assertIs(ctrl.engine, engine)
        self.assertEqual(len(engine.templates), 1)

    def test_manual_mark_during_playback_pauses_without_committing_the_session(self):
        from media.mpv import PlaybackState
        w = self.w
        ctrl = self.manual()
        w.set_playback_state(PlaybackState.PLAYING)
        with patch.object(w, 'show_frame'), patch.object(w, 'stop_decode_worker'), patch.object(w, 'native_set_paused'):
            ctrl.manual_point(70, 35)
        self.assertFalse(w.playback_is_running())
        self.assertIsNotNone(ctrl.buffer)
        self.assertEqual(len(w.session.commands), 0)
        self.assertEqual(ctrl.buffer.rows[w.current_frame]['x'], 70)

    def test_pending_border_and_cursor_preview_use_green_dash_with_both_diagonals(self):
        ctrl = self.manual()
        ctrl.cursor = (80, 45)
        canvas = self.w.canvas
        canvas.gl_overlay_enabled = False
        pixmap = QPixmap(300, 160)
        painter = QPainter(pixmap)
        captured = []
        def box(painter, row, **kwargs):
            captured.append((dict(row), painter.pen().color().getRgb()[:3], painter.pen().style()))
        with patch.object(self.w.tracking_input, 'paint_box', side_effect=box), patch.object(painter, 'drawLine') as line:
            self.w.tracking_input.paint(painter)
        painter.end()
        self.assertEqual(len(captured), 2)
        self.assertEqual([data[1:] for data in captured], [((0,200,0), Qt.DashLine)]*2)
        self.assertEqual(captured[1][0]['x'], 80)
        self.assertEqual(line.call_count, 2)


if __name__ == '__main__':
    unittest.main()
