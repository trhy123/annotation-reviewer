from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from core.annotation_store import load_annotations, metadata as project_metadata, read_history

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QMessageBox,
    QTableWidgetSelectionRange,
)

from matching.manual_binding_model import (
    PERSISTED_MANUAL_ONLY_COLUMN,
    decode_reviewed_frame_ranges,
)
from core.reviewer_core import EditCommand
from media.video_pts_index import VideoPtsIndex
from workers.csv_save import CsvSaveWorker, expand_camera_motion_for_save
from ui.file_dialogs import ExportSettingsDialog
from ui.window import MainWindow
from media.mpv import PlaybackState
from ui.tables import TABLE_ROW_PAYLOAD_ROLE
from app.config import canonical_boutlist_value


class ReviewerInputStateTests(unittest.TestCase):
    def test_id_only_interpolation_fills_all_bounded_gaps_and_preserves_existing_rows(self):
        w=self.window
        for a_id,b_id,a_frame,b_frame in (('1','','',''),('','1','2',''),('1','001','','9')):
            with self.subTest(ids=(a_id,b_id),frames=(a_frame,b_frame)):
                w.session.base_df=pd.DataFrame([dict(frame=f,track_id=1,x=f*10,y=20,w=5,h=6,
                    analysis_keep=1,**{'class':'bee'}) for f in (2,5,9)])
                w.session.original_columns=list(w.session.base_df.columns);w.session.rebuild()
                for which,identity,frame in (('a',a_id,a_frame),('b',b_id,b_frame)):
                    for field in w.anchor_field_edits[which].values():
                        field.clear()
                    w.anchor_field_edits[which]['id'].setText(identity)
                    w.anchor_field_edits[which]['frame'].setText(frame)
                w.range_edit.setText('99')
                with patch.object(w,'after_model_changed'),patch('ui.reviewer_controls.review_question',return_value=QMessageBox.StandardButton.Yes):
                    w.command_interpolate()
                kept=w.session.working_df.loc[w.session.working_df.analysis_keep.eq(1)]
                self.assertEqual(sorted(kept.frame.astype(int)),list(range(2,10)))
                self.assertEqual(kept.loc[kept.frame.isin((2,5,9))].sort_values('frame').x.tolist(),[20,50,90])

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings_path = Path(directory.name) / 'settings.ini'
        settings = QSettings(str(settings_path), QSettings.Format.IniFormat)
        settings.setValue('recovery/enabled', '0')
        settings.setValue('paths/recovery_dir', str(Path(directory.name) / 'recovery'))
        settings.sync()
        with patch('ui.window.SETTINGS_INI_PATH', settings_path), patch('app.config.SETTINGS_INI_PATH', settings_path):
            self.window = MainWindow()
        self.window.session.working_df = pd.DataFrame(
            {"frame": [1, 2], "track_id": [1, 2]}
        )

    def tearDown(self) -> None:
        # Unit tests intentionally mutate session data. Never let the normal
        # save/recovery prompts turn headless teardown into a modal wait.
        self.window.remember_project_display_styles()
        self.window.session.dirty = False
        self.window.session.last_saved_path = None
        self.window._recovery_enabled = False
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()
        self.window.close()
        self.window.deleteLater()
        from PySide6.QtCore import QCoreApplication,QEvent
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_normalized_user_id_is_not_replaced_by_range_refresh(self) -> None:
        self.window.id_edit.setText("1")
        self.window.id_text_edited()
        self.window.normalize_id_edit_text()
        self.window.selected_track_ids = {2}

        original_update = self.window.update_selected_info
        self.window.update_selected_info = lambda: None
        try:
            self.window.range_edit.setText("10-20")
            self.window.range_text_edited()
        finally:
            self.window.update_selected_info = original_update
        self.window.set_selection_id_edit_text()

        self.assertEqual(self.window.parse_id_text(self.window.id_edit.text()), {1})
        self.assertTrue(self.window._id_input_user_owned)

    def test_all_frames_is_authoritative_over_range_text(self) -> None:
        self.window.session.working_df = pd.DataFrame(
            {"frame": [3, 20], "track_id": [9, 9], "class": ["bee", "bee"]}
        )
        self.window.range_edit.setText("7")
        self.window.all_frames_check.setChecked(True)
        # Even if stale/user-entered text remains, every Edit command receives
        # the complete session span while All frames is enabled.
        self.window.range_edit.setText("8-9")

        self.assertEqual(self.window.current_ranges(), [(3, 20)])
        self.assertEqual(self.window.current_ranges_quiet(), [(3, 20)])

    def test_all_frames_keeps_informative_selected_range_and_labels_scope(self) -> None:
        self.window.session.working_df = pd.DataFrame(
            {
                "frame": [3, 5, 20],
                "track_id": [9, 9, 10],
                "class": ["bee", "bee", "bee"],
            }
        )
        self.window.session.rebuild_indexes()
        self.window.selected_track_ids = {9, 10}

        self.window.set_range_to_selected_all()

        self.assertEqual(self.window.range_edit.text(), "3, 5, 20")
        self.assertEqual(self.window.current_ranges(), [(3, 20)])
        self.assertEqual(
            self.window.edit_scope_text([(3, 20)]),
            "All frame (3-20)",
        )

    def test_line_edits_and_combos_expose_current_content_as_tooltip(self) -> None:
        self.window.id_edit.setText("123, 456")
        self.window.class_combo.setCurrentText("hornet")

        self.assertEqual("123, 456", self.window.id_edit.toolTip())
        self.assertIn("All IDs", self.window.id_edit.property("helpText"))
        self.assertIn("hornet", self.window.class_combo.toolTip())

    def test_information_event_marks_history_dirty_without_rebuilding_hidden_table(self) -> None:
        command = EditCommand(
            "set_info_events",
            {"events": [{"type": "bee_slip", "start": 1, "end": 2}]},
        )
        self.window.tabs.setCurrentIndex(0)

        with patch.object(self.window, "update_history_table") as update_history:
            self.window.after_lightweight_metadata_changed("event", command)

        update_history.assert_not_called()
        self.assertTrue(self.window._history_table_dirty)

    def test_information_event_uses_incremental_metadata_commit(self) -> None:
        self.window.session.working_info_events = []

        with (
            patch.object(self.window, "prepare_for_annotation_edit", return_value=True),
            patch.object(self.window, "after_lightweight_metadata_changed") as after_lightweight,
            patch.object(self.window, "after_model_changed") as after_full,
        ):
            changed = self.window.commit_info_events(
                [{"type": "bee_slip", "start": 1, "end": 2}],
                note="Add event",
            )

        self.assertTrue(changed)
        self.assertTrue(self.window.session.last_incremental)
        self.assertEqual(
            self.window.session.working_info_events,
            [{"type": "bee_slip", "start": 1, "end": 2}],
        )
        after_lightweight.assert_called_once()
        after_full.assert_not_called()

    def test_merge_select_appends_multiple_sources_without_reordering(self) -> None:
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        self.window.edit_tabs.setCurrentWidget(self.window.id_tab_widget)
        self.window.merge_target_edit.setText("9")
        self.window.merge_source_edit.setText("3")
        self.window.selected_track_ids = {1, 2}
        self.window.active_track_id = 2

        self.window.start_id_pair_select()

        self.assertEqual(self.window.merge_target_edit.text(), "9")
        self.assertEqual(self.window.parse_id_text(self.window.merge_source_edit.text()), {1, 2, 3})
        self.window.clear_selection()
        self.assertEqual(self.window.parse_id_text(self.window.merge_source_edit.text()), {1, 2, 3})

    def test_history_row_selects_an_inclusive_undo_redo_span(self) -> None:
        self.window.manual_history_entries = [
            {
                "seq": index,
                "time": f"20260802_12000{index}",
                "op": "manual_edit",
                "ids": str(index),
                "frames": str(index),
                "details": f"edit {index}",
                "kind": "manual",
                "undone": False,
            }
            for index in range(1, 4)
        ]
        self.window.manual_undo_stack = [{"active_history_seqs": set(range(1, i))} for i in range(1, 4)]
        self.window.update_history_table()

        # Rows are newest first. Selecting the oldest active operation means
        # undoing every operation down to and including that row.
        self.window.history_table.selectRow(2)
        self.assertEqual(
            self.window.history_selected_step_count(redo=False),
            3,
        )

        for entry in self.window.manual_history_entries:
            entry["undone"] = True
        self.window.manual_undo_stack.clear()
        self.window.manual_redo_stack = [{"active_history_seqs": set(range(1, i + 1))} for i in (3, 2, 1)]
        self.window.update_history_table()

        # Redo runs chronologically. Reaching the newest selected row therefore
        # replays all three operations, including the selected one.
        self.window.history_table.selectRow(0)
        self.assertEqual(
            self.window.history_selected_step_count(redo=True),
            3,
        )

    def test_history_multi_selection_uses_bottom_for_undo_top_for_redo(self) -> None:
        self.window.manual_history_entries = [
            {
                "seq": index,
                "time": f"20260802_12100{index}",
                "op": "manual_edit",
                "ids": str(index),
                "frames": str(index),
                "details": f"edit {index}",
                "kind": "manual",
                "undone": False,
            }
            for index in range(1, 5)
        ]
        self.window.manual_undo_stack = [{"active_history_seqs": set(range(1, i))} for i in range(1, 5)]
        self.window.update_history_table()
        self.window.history_table.clearSelection()
        self.window.history_table.setRangeSelected(
            QTableWidgetSelectionRange(0, 0, 2, 5),
            True,
        )
        self.assertEqual(
            self.window.history_selected_step_count(redo=False),
            3,
        )

        for entry in self.window.manual_history_entries:
            entry["undone"] = True
        self.window.manual_undo_stack.clear()
        self.window.manual_redo_stack = [{"active_history_seqs": set(range(1, i + 1))} for i in (4, 3, 2, 1)]
        self.window.update_history_table()
        self.window.history_table.clearSelection()
        self.window.history_table.setRangeSelected(
            QTableWidgetSelectionRange(1, 0, 3, 5),
            True,
        )
        self.assertEqual(
            self.window.history_selected_step_count(redo=True),
            3,
        )

    def test_internal_binding_delta_is_hidden_from_history(self) -> None:
        self.window.session.commands.append(
            EditCommand(
                "binding_delta",
                {
                    "remove_uids": ["old:1"],
                    "add_rows": [
                        {
                            "frame": frame,
                            "_review_uid": f"new:{frame}",
                        }
                        for frame in range(100)
                    ],
                },
                note="internal binding dataframe payload",
            )
        )
        self.window.manual_history_entries = [
            {
                "seq": 1,
                "time": "20260802_122000",
                "op": "manual_bind",
                "ids": "bee-target, 001",
                "frames": "1-100",
                "details": "Confirmed one reviewed binding range.",
                "kind": "manual",
                "undone": False,
            }
        ]

        self.window.update_history_table()

        self.assertEqual(self.window.history_table.rowCount(), 1)
        self.assertEqual(self.window.history_table.item(0, 2).text(), "manual_bind")

    def test_binding_delta_summary_is_attached_to_semantic_history_event(self) -> None:
        before = pd.DataFrame(
            {
                "frame": [10],
                "track_id": [7],
                "_review_uid": ["old:10"],
            }
        )
        after = pd.DataFrame(
            {
                "frame": [10],
                "track_id": [9],
                "_review_uid": ["new:10"],
            }
        )
        remove_uids, add_rows = self.window.binding_delta_from_frames(
            before,
            after,
        )
        self.window._pending_binding_delta_details = [
            self.window.binding_delta_history_summary(
                before,
                remove_uids,
                add_rows,
            )
        ]
        self.window.add_history_event(
            "manual_bind",
            "Confirmed one reviewed range.",
            ids="bee-target, 007",
            frames="10",
        )

        self.window.update_history_table()

        self.assertEqual(self.window.history_table.rowCount(), 1)
        details = self.window.history_table.item(0, 5).text()
        self.assertIn("binding_delta: removed=1, added=1", details)
        self.assertIn("frames=10", details)

    def test_batch_binding_history_keeps_id_frame_order(self) -> None:
        ids, frames = self.window.binding_batch_history_fields(
            [
                {
                    "manual_track_name": "bee-target",
                    "auto_track_id": 419,
                    "frames": [2027, 2028],
                },
                {
                    "manual_track_name": "bee-target",
                    "auto_track_id": 444,
                    "frames": [2035],
                },
                {
                    "manual_track_name": "bee-target",
                    "auto_track_id": 472,
                    "frames": [2040, 2041],
                },
                {
                    "manual_track_name": "bee-target",
                    "auto_track_id": 476,
                    "frames": [2050],
                },
            ]
        )

        self.assertEqual(
            ids,
            "4 IDs: 419, 444, 472, 476; Manual: bee-target",
        )
        self.assertEqual(frames, "2027-2028; 2035; 2040-2041; 2050")

    def test_manual_control_history_context_uses_match_id_and_range(self) -> None:
        self.window.match_bind_ids_edit.setText("419, bee-target")
        self.window.match_bind_range_edit.setText("2027-2035")

        ids, frames = self.window.manual_control_history_context(
            self.window.match_bind_range_edit,
            "2040-2050",
        )
        self.assertEqual(ids, "419, bee-target")
        self.assertEqual(frames, "2040-2050")

        ids, frames = self.window.manual_control_history_context(
            self.window.match_bind_ids_edit,
            "444, bee-target",
        )
        self.assertEqual(ids, "444, bee-target")
        self.assertEqual(frames, "2027-2035")

    def test_binding_undo_snapshot_does_not_deep_copy_replay_commands(self) -> None:
        command = EditCommand(
            "binding_delta",
            {
                "remove_uids": ["old:1"],
                "add_rows": [
                    {"frame": frame, "_review_uid": f"new:{frame}"}
                    for frame in range(100)
                ],
            },
        )
        self.window.session.commands.append(command)

        snapshot = self.window.manual_state_snapshot(
            include_session_replay_state=True,
            binding_only=True,
        )

        self.assertEqual(snapshot["_snapshot_scope"], "binding")
        self.assertNotIn("manual_bundle", snapshot)
        self.assertNotIn("manual_points_by_frame", snapshot)
        self.assertIs(snapshot["session_commands"][0], command)

    def test_explicit_selection_can_replace_user_owned_id(self) -> None:
        self.window.id_edit.setText("1")
        self.window.id_text_edited()
        self.window.normalize_id_edit_text()
        self.window.selected_track_ids = {2}

        self.window.release_id_input_user_ownership()
        self.window.set_selection_id_edit_text()

        self.assertEqual(self.window.parse_id_text(self.window.id_edit.text()), {2})
        self.assertFalse(self.window._id_input_user_owned)

    def test_id_tab_uses_shared_range_and_separate_source_clear(self) -> None:
        self.assertFalse(hasattr(self.window, "id_scope_all_check"))
        self.assertEqual(self.window.id_source_clear_btn.text(), "Clear")
        self.assertEqual(self.window.id_pair_clear_btn.text(), "Clear all")
        self.window.merge_target_edit.setText("1")
        self.window.merge_source_edit.setText("2")

        self.window.clear_merge_source_field()

        self.assertEqual(self.window.merge_target_edit.text(), "1")
        self.assertEqual(self.window.merge_source_edit.text(), "")

    def test_next_frame_option_requires_continuous_editing(self) -> None:
        self.assertFalse(self.window.change_continuous_check.isChecked())
        self.assertFalse(self.window.change_next_frame_check.isEnabled())

        self.window.change_continuous_check.setChecked(True)
        self.assertTrue(self.window.change_next_frame_check.isEnabled())
        self.window.change_next_frame_check.setChecked(True)

        self.window.change_continuous_check.setChecked(False)
        self.assertFalse(self.window.change_next_frame_check.isEnabled())
        self.assertFalse(self.window.change_next_frame_check.isChecked())

    def test_continuous_change_accepts_range_tuples_in_staged_frames(self) -> None:
        command = EditCommand(
            "update_box",
            {"track_id": 7, "ranges": [(3, 4)], "box": {"x": 10}},
        )

        combined = self.window.combined_change_command(
            [command],
            manual_frames={(7, 9)},
        )

        self.assertEqual(combined.params["ranges"], [(3, 4), (7, 9)])

    def test_change_position_is_current_frame_only_with_all_frames(self) -> None:
        self.window.session.base_df = pd.DataFrame(
            {
                "frame": [1, 2],
                "track_id": [7, 7],
                "class": ["bee", "bee"],
                "x": [10.0, 20.0],
                "y": [11.0, 21.0],
                "w": [30.0, 30.0],
                "h": [40.0, 40.0],
                "analysis_keep": [1, 1],
            }
        )
        self.window.session.original_columns = list(
            self.window.session.base_df.columns
        )
        self.window.session.rebuild()
        self.window.current_frame = 1
        self.window.selected_track_ids = {7}
        self.window.active_track_id = 7
        self.window.id_edit.setText("7")
        self.window.range_edit.setText("1-2")
        self.window.all_frames_check.setChecked(True)
        self.window.change_continuous_check.setChecked(True)
        self.window.change_next_frame_check.setChecked(False)
        self.window.set_change_edit_active(True)
        self.window.change_mode_combo.setCurrentIndex(
            self.window.change_mode_combo.findData("xy")
        )
        self.window.x_edit.setText("100")
        self.window.y_edit.setText("101")

        with (
            patch.object(
                QMessageBox,
                "question",
                return_value=QMessageBox.StandardButton.Yes,
            ),
            patch.object(self.window, "show_frame"),
        ):
            changed = self.window.command_apply_change()

        self.assertTrue(changed)
        rows = self.window.session.working_df.sort_values("frame")
        self.assertEqual(rows["x"].tolist(), [100.0, 20.0])
        self.assertEqual(rows["y"].tolist(), [101.0, 21.0])
        self.assertEqual(
            self.window._continuous_change_commands[0].params["ranges"],
            [(1, 1)],
        )
        self.assertNotIn(
            "_all_frames_scope",
            self.window._continuous_change_commands[0].params,
        )

    def test_continuous_change_without_auto_next_stages_multiple_frames_with_local_refresh(self) -> None:
        self.window.session.base_df = pd.DataFrame(
            {
                "frame": [1, 2],
                "track_id": [7, 7],
                "class": ["bee", "bee"],
                "x": [10.0, 20.0],
                "y": [11.0, 21.0],
                "w": [30.0, 30.0],
                "h": [40.0, 40.0],
                "analysis_keep": [1, 1],
            }
        )
        self.window.session.original_columns = list(
            self.window.session.base_df.columns
        )
        self.window.session.rebuild()
        self.window.selected_track_ids = {7}
        self.window.active_track_id = 7
        self.window.id_edit.setText("7")
        self.window.change_continuous_check.setChecked(True)
        self.window.change_next_frame_check.setChecked(False)
        self.window.set_change_edit_active(True)
        self.window.change_mode_combo.setCurrentIndex(
            self.window.change_mode_combo.findData("xy")
        )
        # This is the retained packet key shape that previously tried to cast
        # cache_token (a tuple) to int while invalidating the staged frame.
        self.window.overlay_data_store.packet_cache.put(
            ("packet", 7, ("continuous", 1), 1, ("style",)),
            SimpleNamespace(cache_bytes=1),
        )
        revision_before = int(self.window._annotation_revision)

        with (
            patch.object(
                QMessageBox,
                "question",
                return_value=QMessageBox.StandardButton.Yes,
            ),
            patch.object(
                self.window,
                "show_frame",
                wraps=self.window.show_frame,
            ) as refresh,
            patch.object(self.window.overlay_data_store, "invalidate",wraps=self.window.overlay_data_store.invalidate) as invalidate,
        ):
            self.window.current_frame = 1
            self.window.x_edit.setText("100")
            self.window.y_edit.setText("101")
            self.assertTrue(self.window.submit_change_edit("right"))
            self.window.current_frame = 2
            self.window.x_edit.setText("200")
            self.window.y_edit.setText("201")
            self.assertTrue(self.window.submit_change_edit("right"))
            self.assertEqual(len(self.window.session.commands), 0)
            self.assertEqual(self.window._annotation_revision, revision_before)
            self.assertTrue(refresh.called)
            self.assertTrue(all(call.kwargs.get('update_panels') is False for call in refresh.call_args_list))
            self.assertTrue(all(call.args==('trail',) for call in invalidate.call_args_list))

        with patch.object(self.window, "after_model_changed"):
            self.window.finalize_continuous_change()

        rows = self.window.session.working_df.sort_values("frame")
        self.assertEqual(rows["x"].tolist(), [100.0, 200.0])
        self.assertEqual(rows["y"].tolist(), [101.0, 201.0])
        self.assertEqual(len(self.window.session.commands), 1)
        self.assertEqual(self.window.session.commands[0].op, "change_position")
        self.assertEqual(
            self.window.session.commands[0].params["ranges"],
            [(1, 2)],
        )
        self.assertNotIn("_all_frames_scope", self.window.session.commands[0].params)
        self.assertEqual(
            self.window.command_history_frames(self.window.session.commands[0]),
            "1-2",
        )

    def test_change_confirmation_checkbox_cycles_through_three_policies(self) -> None:
        check = self.window.change_confirm_check
        check.setCheckState(Qt.CheckState.Checked)
        self.assertTrue(self.window.edit_confirmation_required("change_position"))
        self.assertTrue(self.window.edit_confirmation_required("delete"))
        self.assertTrue(self.window.edit_confirmation_required("class"))

        check.nextCheckState()
        self.assertEqual(check.checkState(), Qt.CheckState.PartiallyChecked)
        self.assertFalse(self.window.edit_confirmation_required("change_position"))
        self.assertTrue(self.window.edit_confirmation_required("delete"))
        self.assertTrue(self.window.edit_confirmation_required("class"))

        check.nextCheckState()
        self.assertEqual(check.checkState(), Qt.CheckState.Unchecked)
        self.assertFalse(self.window.edit_confirmation_required("change_position"))
        self.assertFalse(self.window.edit_confirmation_required("delete"))
        self.assertFalse(self.window.edit_confirmation_required("class"))

        check.nextCheckState()
        self.assertEqual(check.checkState(), Qt.CheckState.Checked)

    def test_continuous_draw_preview_is_restored_for_visited_frame(self) -> None:
        self.window.change_continuous_check.setChecked(True)
        self.window.set_change_edit_active(True)
        self.window.change_mode_combo.setCurrentIndex(
            self.window.change_mode_combo.findData("draw_change")
        )
        self.window.current_frame = 3
        expected = {"x": 12.0, "y": 13.0, "w": 30.0, "h": 31.0}
        self.window._continuous_draw_preview_by_frame[3] = dict(expected)

        self.window.restore_continuous_draw_preview()

        self.assertEqual(self.window.pending_draw_box, expected)
        self.assertEqual(self.window.x_edit.text(), "12")
        self.assertEqual(self.window.y_edit.text(), "13")

    def test_continuous_draw_stages_and_restores_real_pending_box(self) -> None:
        self.window.session.base_df = pd.DataFrame(
            {
                "frame": [3],
                "track_id": [7],
                "class": ["bee"],
                "x": [10.0],
                "y": [11.0],
                "w": [30.0],
                "h": [40.0],
                "analysis_keep": [1],
            }
        )
        self.window.session.original_columns = list(
            self.window.session.base_df.columns
        )
        self.window.session.rebuild()
        self.window.current_frame = 3
        self.window.selected_track_ids = {7}
        self.window.active_track_id = 7
        self.window.id_edit.setText("7")
        self.window.change_continuous_check.setChecked(True)
        self.window.change_next_frame_check.setChecked(False)
        self.window.change_mode_combo.setCurrentIndex(
            self.window.change_mode_combo.findData("draw_change")
        )
        self.window.set_change_edit_active(True)
        expected = {"x": 12.0, "y": 13.0, "w": 30.0, "h": 31.0}
        self.window.pending_draw_context = "change"
        self.window.pending_draw_box = dict(expected)
        self.window._pending_draw_frame = 3
        self.window.set_box_fields_from_box(expected)

        with (
            patch.object(
                QMessageBox,
                "question",
                return_value=QMessageBox.StandardButton.Yes,
            ),
            patch.object(
                self.window,
                "show_frame",
                wraps=self.window.show_frame,
            ) as redraw,
        ):
            self.assertTrue(self.window.command_apply_change())
        self.assertTrue(redraw.called)
        self.assertTrue(all(call.kwargs.get('update_panels') is False for call in redraw.call_args_list))

        self.assertEqual(self.window._continuous_draw_preview_by_frame[3], expected)
        self.window.current_frame = 4
        self.window.restore_continuous_draw_preview()
        self.window.current_frame = 3
        self.window.restore_continuous_draw_preview()
        self.assertEqual(self.window.pending_draw_box, expected)
        self.assertEqual(self.window.x_edit.text(), "12")
        self.assertEqual(self.window.y_edit.text(), "13")

    def test_immediate_change_uses_change_position_history_op(self) -> None:
        self.window.session.base_df = pd.DataFrame(
            {
                "frame": [1],
                "track_id": [7],
                "class": ["bee"],
                "x": [10.0],
                "y": [11.0],
                "w": [30.0],
                "h": [40.0],
                "analysis_keep": [1],
            }
        )
        self.window.session.original_columns = list(
            self.window.session.base_df.columns
        )
        self.window.session.rebuild()
        self.window.current_frame = 1
        self.window.selected_track_ids = {7}
        self.window.active_track_id = 7
        self.window.id_edit.setText("7")
        self.window.change_continuous_check.setChecked(False)
        self.window.set_change_edit_active(True)
        self.window.x_edit.setText("20")
        self.window.y_edit.setText("21")

        with (
            patch.object(
                QMessageBox,
                "question",
                return_value=QMessageBox.StandardButton.Yes,
            ),
            patch.object(self.window, "after_model_changed"),
        ):
            self.assertTrue(self.window.command_apply_change())

        self.assertEqual(len(self.window.session.commands), 1)
        self.assertEqual(self.window.session.commands[0].op, "change_position")
        self.assertEqual(
            self.window.command_history_frames(self.window.session.commands[0]),
            "1",
        )

    def test_merge_interpolation_plan_orders_all_source_components(self) -> None:
        self.window.session.base_df = pd.DataFrame(
            {
                "frame": [1, 5, 10],
                "track_id": [1, 2, 3],
                "class": ["bee", "bee", "bee"],
                "x": [10.0, 50.0, 100.0],
                "y": [11.0, 51.0, 101.0],
                "w": [30.0, 30.0, 30.0],
                "h": [40.0, 40.0, 40.0],
                "analysis_keep": [1, 1, 1],
            }
        )
        self.window.session.original_columns = list(
            self.window.session.base_df.columns
        )
        self.window.session.rebuild()
        self.window.id_interpolate_between_check.setChecked(True)

        anchors, gaps = self.window.merge_interpolation_plan(1, [2, 3], [(5, 10)])

        self.assertEqual(gaps, [(2, 4), (6, 9)])
        self.assertEqual(
            [int(anchor["frame"]) for anchor in anchors],
            [1, 5, 5, 10],
        )

    def test_merge_interpolation_plan_skips_target_to_target_gap(self) -> None:
        self.window.session.base_df = pd.DataFrame(
            {
                "frame": [1, 5, 10],
                "track_id": [1, 1, 2],
                "class": ["bee", "bee", "bee"],
                "x": [10.0, 50.0, 100.0],
                "y": [11.0, 51.0, 101.0],
                "w": [30.0, 30.0, 30.0],
                "h": [40.0, 40.0, 40.0],
                "analysis_keep": [1, 1, 1],
            }
        )
        self.window.session.original_columns = list(
            self.window.session.base_df.columns
        )
        self.window.session.rebuild()
        self.window.id_interpolate_between_check.setChecked(True)

        anchors, gaps = self.window.merge_interpolation_plan(1, [2], [(1, 10)])

        self.assertEqual(gaps, [(6, 9)])
        self.assertEqual(
            [int(anchor["frame"]) for anchor in anchors],
            [5, 10],
        )

    def test_partial_merge_interpolates_outside_range_without_merging_outside_rows(self):
        w=self.window
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=f*10,y=20,w=5,h=6,
                                             analysis_keep=1,**{'class':'bee'}) for f,tid in ((1,1),(5,2),(10,3))])
        w.session.original_columns=list(w.session.base_df.columns)
        w.session.rebuild()
        w.merge_target_edit.setText('1');w.merge_source_edit.setText('2,3')
        w.all_frames_check.setChecked(False);w.range_edit.setText('5')
        w.id_interpolate_between_check.setChecked(True)
        with patch.object(w,'confirm_partial_merge',return_value='apply'),patch.object(w,'after_model_changed'):
            w.command_merge()
        frame=w.session.working_df
        kept=frame.loc[pd.to_numeric(frame.analysis_keep,errors='coerce').fillna(1).eq(1)]
        self.assertEqual(kept.loc[kept.track_id.eq(1)].frame.astype(int).sort_values().tolist(),list(range(1,6)))
        self.assertEqual(kept.loc[kept.frame.eq(10)].track_id.tolist(),[3])

    def test_merge_all_sources_interpolates_each_chronological_gap(self) -> None:
        self.window.session.base_df = pd.DataFrame(
            {
                "frame": [1, 5, 10],
                "track_id": [1, 2, 3],
                "class": ["bee", "bee", "bee"],
                "x": [10.0, 50.0, 100.0],
                "y": [11.0, 51.0, 101.0],
                "w": [30.0, 30.0, 30.0],
                "h": [40.0, 40.0, 40.0],
                "analysis_keep": [1, 1, 1],
            }
        )
        self.window.session.original_columns = list(
            self.window.session.base_df.columns
        )
        self.window.session.rebuild()
        self.window.merge_target_edit.setText("1")
        self.window.merge_source_edit.setText("2, 3")
        self.window.id_interpolate_between_check.setChecked(True)
        self.window.all_frames_check.setChecked(True)

        with (
            patch.object(self.window, "ask_confirm_edit", return_value="apply"),
            patch.object(self.window, "after_model_changed"),
        ):
            self.window.command_merge()

        kept = self.window.session.working_df[
            pd.to_numeric(
                self.window.session.working_df["analysis_keep"],
                errors="coerce",
            ).fillna(1).eq(1)
        ]
        target = kept[
            pd.to_numeric(kept["track_id"], errors="coerce").eq(1)
        ].sort_values("frame")
        self.assertEqual(target["frame"].astype(int).tolist(), list(range(1, 11)))
        self.assertEqual(
            sorted(
                pd.to_numeric(kept["track_id"], errors="coerce")
                .dropna()
                .astype(int)
                .unique()
                .tolist()
            ),
            [1],
        )

    def test_active_information_event_labels_are_stable_and_deduplicated(self) -> None:
        self.window.session.working_info_events = [
            {"type": "bee_slip", "start": 2, "end": 5},
            {"type": "loss_or_blur", "start": 4, "end": 8},
            {"type": "bee_slip", "start": 4, "end": 4},
        ]

        self.assertEqual(
            self.window.active_info_event_labels(4),
            ["bee slip", "loss or blur"],
        )
        self.assertEqual(self.window.active_info_event_labels(1), [])

    def test_information_events_are_compacted_in_frame_order(self) -> None:
        self.window.session.working_info_events = [
            {"type": "loss_or_blur", "start": 20, "end": 21},
            {"type": "bee_slip", "start": 2, "end": 5},
            {"type": "con_specific_interference", "start": 10, "end": 12},
        ]

        self.assertEqual(
            [event["start"] for event in self.window.compact_session_events()],
            [2, 10, 20],
        )

    def test_information_event_same_frame_end_releases_point(self) -> None:
        self.window.session.working_info_events = []
        for frame in (1, 2):
            self.window.current_frame = frame
            self.window.set_selected_info_event_boundary("start")
            self.window.set_selected_info_event_boundary("end")
            self.assertEqual(self.window.selected_info_event_columns(), [])
        self.assertEqual(
            [(e["start"], e["end"]) for e in self.window.normalized_info_events()],
            [(1, 1), (2, 2)],
        )

    def test_information_event_start_stays_selected_until_end_is_set(self) -> None:
        self.window.session.working_info_events = []
        self.window.current_frame = 1
        event_type = str(self.window.info_event_type_combo.currentData())

        self.window.set_selected_info_event_boundary("start")

        self.assertEqual(self.window.selected_info_event_columns(), [0])
        self.window.current_frame = 2
        self.window.update_info_event_focus(center=True)
        self.assertEqual(self.window.selected_info_event_columns(), [0])

        self.window.set_selected_info_event_boundary("end")

        self.assertEqual(self.window.selected_info_event_columns(), [])
        self.assertEqual(
            self.window.normalized_info_events(),
            [{"type": event_type, "start": 1, "end": 2}],
        )

    def test_events_click_toggles_selection_double_click_jumps_and_wheel_scrolls(self) -> None:
        from PySide6.QtCore import QPoint,QPointF
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtTest import QTest
        w=self.window
        w.session.working_info_events=[dict(type='bee_slip',start=frame,end=frame+2) for frame in range(2,80,4)]
        w.update_info_events_table()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.events_tab_widget)
        w.resize(1100,800);w.show();self.app.processEvents()
        table=w.info_events_table
        table.scrollToItem(table.item(0,1))
        point=table.visualItemRect(table.item(0,1)).center()
        with patch.object(w,'sync_video_to_frame') as seek:
            QTest.mouseClick(table.viewport(),Qt.LeftButton,Qt.NoModifier,point)
            self.assertEqual(w.selected_info_event_columns(),[1])
            self.assertEqual(w.slider.selected_event_ranges,{(6,8,'bee_slip')})
            QTest.mouseClick(table.viewport(),Qt.LeftButton,Qt.NoModifier,point)
            self.assertEqual(w.selected_info_event_columns(),[])
            self.assertEqual(w.slider.selected_event_ranges,set())
            seek.assert_not_called()
            w.current_frame=1
            QTest.mouseDClick(table.viewport(),Qt.LeftButton,Qt.NoModifier,point)
            seek.assert_called_once_with(6,update_panels=True)
            self.assertEqual(w.selected_info_event_columns(),[1])
        bar=table.horizontalScrollBar()
        self.assertEqual(table.horizontalScrollBarPolicy(),Qt.ScrollBarAlwaysOn)
        self.assertTrue(bar.isVisible())
        from PySide6.QtWidgets import QStyle
        self.assertFalse(bar.style().styleHint(QStyle.StyleHint.SH_ScrollBar_Transient,None,bar))
        self.assertLessEqual(table.viewport().geometry().bottom(),bar.parentWidget().geometry().top()+bar.geometry().top())
        bar.setValue(0)
        wheel=QWheelEvent(QPointF(30,30),QPointF(30,30),QPoint(),QPoint(0,-120),
            Qt.NoButton,Qt.NoModifier,Qt.NoScrollPhase,False)
        QApplication.sendEvent(table.viewport(),wheel)
        self.assertGreater(bar.value(),0)
        self.assertEqual(w.selected_info_event_columns(),[1])

    def test_event_history_records_changed_frames_and_types_only(self):
        w=self.window
        w.session.total_frames=200
        w.session.working_info_events=[dict(type='first',start=30,end=40),dict(type='unchanged',start=100,end=110)]
        w.event_types=[dict(key='first',name='Type A',enabled=True,color='#FF0000',band=1),
                       dict(key='second',name='Type B',enabled=True,color='#00FF00',band=1)]
        w.commit_info_events([dict(type='second',start=30,end=40),dict(type='unchanged',start=100,end=110)],
                             note='Change information event type')
        command=w.session.commands[-1]
        self.assertEqual(w.command_history_frames(command),'30-40')
        self.assertIn('Type A → Type B',w.command_history_details_text(command))
        self.assertNotIn('unchanged',w.command_history_details_text(command))
        w.commit_info_events([dict(type='unchanged',start=100,end=110)],note='Delete information event')
        command=w.session.commands[-1]
        self.assertEqual(w.command_history_frames(command),'30-40')
        self.assertIn('Delete event: Type B',w.command_history_details_text(command))
        self.assertEqual(w.history_entries_for_log()[-1]['frames'],'30-40')

    def test_event_selection_centers_freezes_and_clears_after_escape_header_or_delete(self):
        from PySide6.QtTest import QTest
        from PySide6.QtCore import QPoint, QEvent
        from PySide6.QtGui import QKeyEvent
        w=self.window
        w.session.working_info_events=[dict(type='bee_slip',start=f,end=f+1) for f in range(1,160,4)]
        w.update_info_events_table()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.events_tab_widget)
        w.resize(1100,800);w.show();self.app.processEvents()
        table=w.info_events_table;bar=table.horizontalScrollBar()
        w.select_info_event_columns([12])
        center=table.visualItemRect(table.item(0,12)).center().x()
        self.assertLess(abs(center-table.viewport().width()/2),3)
        from PySide6.QtGui import QPalette
        dark = self.app.palette().color(QPalette.ColorRole.Base).lightness() < 128
        self.assertIn('210, 184, 76' if dark else '255, 230, 0', table.styleSheet())
        selected=bar.value()
        for frame in (1,150,80):
            w.current_frame=frame;w.update_info_event_focus(center=True)
            self.assertEqual(bar.value(),selected)
        QTest.keyClick(table,Qt.Key_Escape)
        self.assertEqual(w.selected_info_event_columns(),[])
        w.select_info_event_columns([12])
        header=table.horizontalHeader()
        QTest.mouseClick(header.viewport(),Qt.LeftButton,Qt.NoModifier,
            QPoint(header.sectionViewportPosition(12)+header.sectionSize(12)//2,header.height()//2))
        self.assertEqual(w.selected_info_event_columns(),[])
        self.app.processEvents()
        w.select_info_event_columns([12])
        w.keyPressEvent(QKeyEvent(QEvent.KeyPress,Qt.Key_Escape,Qt.NoModifier))
        self.assertEqual(w.selected_info_event_columns(),[])
        w.select_info_event_columns([12])
        w.delete_selected_info_events()
        self.assertEqual(w.selected_info_event_columns(),[])
        self.assertEqual(w.slider.selected_event_ranges,set())
        self.assertEqual(table.columnCount(),39)

    def test_information_event_focus_does_not_recenter_on_every_frame(self) -> None:
        self.window.session.working_info_events = [
            {"type": "bee_slip", "start": frame, "end": frame + 1}
            for frame in range(1, 80, 4)
        ]
        self.window.info_events_table.resize(320, 90)
        self.window.update_info_events_table()
        self.window.current_frame = 41
        changes: list[int] = []
        self.window.info_events_table.horizontalScrollBar().valueChanged.connect(
            changes.append
        )

        self.window.update_info_event_focus(center=True, force_center=True)
        for _ in range(10):
            self.window.update_info_event_focus(center=True)

        self.assertLessEqual(len(changes), 1)

    def test_information_event_colors_and_pixel_scroll_mode(self) -> None:
        INFO_EVENT_COLORS={row['key']:tuple(bytes.fromhex(row['color'].lstrip('#'))) for row in self.window.event_types}
        self.window.session.working_info_events = [
            {"type": event_type, "start": index + 1, "end": index + 1}
            for index, event_type in enumerate(INFO_EVENT_COLORS)
        ]
        self.window.update_info_events_table()

        self.assertEqual(
            self.window.info_events_table.horizontalScrollMode(),
            QAbstractItemView.ScrollMode.ScrollPerPixel,
        )
        for event_type, rgb in INFO_EVENT_COLORS.items():
            index = self.window.info_event_type_combo.findData(event_type)
            self.assertGreaterEqual(index, 0)
            combo_color = self.window.info_event_type_combo.itemData(
                index,
                Qt.ItemDataRole.ForegroundRole,
            )
            self.assertEqual(combo_color.getRgb()[:3], rgb)
        for column in range(self.window.info_events_table.columnCount()):
            item = self.window.info_events_table.item(0, column)
            self.assertIsNotNone(item)
            event_type = self.window.normalized_info_events()[column]['type']
            self.assertEqual(
                item.foreground().color().getRgb()[:3],
                INFO_EVENT_COLORS[event_type],
            )

    def test_export_range_start_end_preserves_custom_text(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = QSettings(
                str(Path(temp_dir) / "export-test.ini"),
                QSettings.Format.IniFormat,
            )
            dialog = ExportSettingsDialog(
                settings,
                min_frame=1,
                max_frame=100,
                analysis_start=5,
                analysis_end=90,
                selection={"range_text": "10-20", "range_start_end": 0},
            )
            try:
                self.assertEqual(dialog.range_edit.text(), "10-20")
                self.assertTrue(dialog.range_edit.isEnabled())

                dialog.range_start_end_check.setChecked(True)
                self.assertEqual(dialog.range_edit.text(), "5-90")
                self.assertFalse(dialog.range_edit.isEnabled())
                self.assertEqual(dialog.values()["range_text"], "10-20")

                dialog.range_start_end_check.setChecked(False)
                self.assertEqual(dialog.range_edit.text(), "10-20")
                self.assertTrue(dialog.range_edit.isEnabled())
            finally:
                dialog.close()

    def test_manual_only_review_ranges_are_written_to_csv_state(self) -> None:
        self.window.manual_binding_model.manual_only_frames = {
            "bee-target": {2, 3, 4},
            "hornet": {8},
        }

        self.window.sync_persisted_manual_binding_state()

        self.assertIn(
            PERSISTED_MANUAL_ONLY_COLUMN,
            self.window.session.working_df.columns,
        )
        payload = self.window.session.working_df.iloc[0][
            PERSISTED_MANUAL_ONLY_COLUMN
        ]
        self.assertEqual(
            decode_reviewed_frame_ranges(payload),
            {"bee-target": {2, 3, 4}, "hornet": {8}},
        )

    def test_change_id_and_split_buttons(self) -> None:
        actions = []
        self.window.command_change_id_with_scope = lambda *, split: actions.append(split)
        self.window.change_id_btn.click()
        self.window.split_btn.click()
        self.assertEqual(actions, [False, True])
        self.assertEqual(self.window.change_id_btn.text(), "Change")
        self.assertEqual(self.window.split_btn.text(), "Split")

    def test_binding_requests_with_same_pair_are_coalesced(self) -> None:
        requests = self.window.coalesce_binding_action_requests(
            [
                {
                    "manual_track_name": "hornet",
                    "auto_track_id": 7,
                    "frames": (1, 2),
                },
                {
                    "manual_track_name": "hornet",
                    "auto_track_id": 7,
                    "frames": (3, 4),
                },
                {
                    "manual_track_name": "hornet",
                    "auto_track_id": 8,
                    "frames": (5,),
                },
            ]
        )

        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["frames"], (1, 2, 3, 4))
        self.assertEqual(requests[1]["frames"], (5,))

    def test_mixed_candidate_and_manual_only_rows_remain_independent(self) -> None:
        requests = self.window.coalesce_binding_action_requests(
            [
                {
                    "manual_track_name": "hornet",
                    "auto_track_id": 7,
                    "frames": (1, 2),
                },
                {
                    "manual_track_name": "hornet",
                    "auto_track_id": None,
                    "frames": (3,),
                },
                {
                    "manual_track_name": "hornet",
                    "auto_track_id": 8,
                    "frames": (4, 5),
                },
            ]
        )

        self.assertEqual(
            [
                (request["auto_track_id"], request["frames"])
                for request in requests
            ],
            [(7, (1, 2)), (None, (3,)), (8, (4, 5))],
        )

    def test_finalized_track_names_remain_available_without_visible_rows(self) -> None:
        self.window.manual_binding_model.finalized_tracks["hornet"] = "fingerprint"
        self.window.manual_binding_model.final_id_by_manual["hornet"] = 101

        self.assertIn("hornet", self.window.manual_track_names())

    def test_filtered_manual_row_query_does_not_poison_global_cache(self) -> None:
        def track(name: str, frame: int) -> pd.DataFrame:
            return pd.DataFrame(
                [
                    {
                        "manual_track_name": name,
                        "manual_track_role": "",
                        "manual_detection_class": "bee",
                        "manual_frame_in_video": frame,
                        "point_order": 1,
                        "x_px": 10.0,
                        "y_px": 20.0,
                        "manual_input_interpolated": 0,
                    }
                ]
            )

        self.window.manual_bundle = SimpleNamespace(
            tracks=[track("bee-a", 1), track("bee-b", 2)],
            alignment=SimpleNamespace(corrected_median_px=0.0, matched_points=0),
        )
        self.window._manual_rows_cache_key = None
        self.window._manual_rows_cache = pd.DataFrame()

        filtered = self.window.manual_track_rows("bee-a")
        all_rows = self.window.manual_track_rows()

        self.assertEqual(set(filtered["manual_track_name"]), {"bee-a"})
        self.assertEqual(set(all_rows["manual_track_name"]), {"bee-a", "bee-b"})

    def test_edit_scope_uses_only_id_and_range_fields(self) -> None:
        track = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_track_role": "",
                    "manual_detection_class": "bee",
                    "manual_frame_in_video": 10,
                    "point_order": 1,
                    "x_px": 10.0,
                    "y_px": 20.0,
                    "manual_input_interpolated": 0,
                }
            ]
        )
        self.window.manual_bundle = SimpleNamespace(
            tracks=[track],
            alignment=SimpleNamespace(corrected_median_px=0.0, matched_points=0),
        )
        self.window._manual_rows_cache_key = None
        self.window._manual_rows_cache = pd.DataFrame()
        self.window.selected_track_ids = {2}
        self.window.selected_manual_keys = {("bee-manual", 10, 1)}
        self.window.selected_manual_whole_track_names = {"bee-manual"}
        self.window.id_edit.setText("1")

        self.assertEqual(self.window.selected_or_field_ids(), {1})
        self.assertEqual(self.window.manual_selection_names_for_edit(), set())
        self.assertEqual(
            int(self.window.manual_track_edit_mask(track, [(10, 10)]).sum()),
            0,
        )

        self.window.id_edit.setText("bee-manual")
        self.assertEqual(self.window.selected_or_field_ids(), set())
        self.assertEqual(
            self.window.manual_selection_names_for_edit(),
            {"bee-manual"},
        )
        self.assertEqual(
            int(self.window.manual_track_edit_mask(track, [(10, 10)]).sum()),
            1,
        )

    def test_confirmed_binding_displays_committed_policy_and_requires_unbind(self) -> None:
        w = self.window
        segment = dict(manual_track_name="hornet", frames=[291], review_state="Confirmed",
                       position_source_policy="detected", transition_frames=3)
        w.manual_match_overrides[("hornet", 291)] = dict(position_source_policy="manual", transition_frames=2)
        with patch.object(w, "selected_binding_segments", return_value=[segment]):
            w.update_match_position_controls_from_binding_selection()
            self.assertFalse(w.match_position_source_combo.isEnabled())
            self.assertFalse(w.match_transition_frames_spin.isEnabled())
            self.assertEqual(w.match_position_source_combo.currentData(), "auto")
            self.assertEqual(w.match_transition_frames_spin.value(), 3)
            with patch.object(w, "push_manual_undo") as undo:
                w.apply_match_position_policy()
                undo.assert_not_called()
            segment["review_state"] = ""
            w.update_match_position_controls_from_binding_selection()
            self.assertTrue(w.match_position_source_combo.isEnabled())
            self.assertEqual(w.match_position_source_combo.currentData(), "manual")
            self.assertEqual(w.match_transition_frames_spin.value(), 2)

    def test_binding_manual_track_comes_from_finalize_combo(self) -> None:
        self.window.match_finalize_track_combo.blockSignals(True)
        self.window.match_finalize_track_combo.clear()
        self.window.match_finalize_track_combo.addItem("bee-manual")
        self.window.match_finalize_track_combo.setCurrentText("bee-manual")
        self.window.match_finalize_track_combo.blockSignals(False)
        self.window.match_bind_ids_edit.setText("1")
        self.window.match_bind_range_edit.setText("1-2")
        auto_id, manual_name, frames = self.window.match_binding_request()

        self.assertEqual(auto_id, 1)
        self.assertEqual(manual_name, "bee-manual")
        self.assertEqual(frames, [1, 2])

    def test_binding_actions_ignore_hidden_table_selection_after_field_edit(self) -> None:
        self.window.match_finalize_track_combo.blockSignals(True)
        self.window.match_finalize_track_combo.clear()
        self.window.match_finalize_track_combo.addItem("bee-manual")
        self.window.match_finalize_track_combo.setCurrentText("bee-manual")
        self.window.match_finalize_track_combo.blockSignals(False)
        self.window._selected_binding_segment_keys = {
            ("bee-manual", 1, 2, 1)
        }
        self.window.match_bind_ids_edit.setText("2")
        self.window.match_bind_range_edit.setText("2")

        requests = self.window.pending_binding_action_requests()

        self.assertEqual(
            requests,
            [
                {
                    "manual_track_name": "bee-manual",
                    "auto_track_id": 2,
                    "frames": (2,),
                }
            ],
        )

    def test_binding_field_keeps_explicit_id_missing_from_current_dataframe(self) -> None:
        self.window.match_finalize_track_combo.blockSignals(True)
        self.window.match_finalize_track_combo.clear()
        self.window.match_finalize_track_combo.addItem("bee-manual")
        self.window.match_finalize_track_combo.setCurrentText("bee-manual")
        self.window.match_finalize_track_combo.blockSignals(False)
        self.window.match_bind_ids_edit.setText("77")
        self.window.match_bind_range_edit.setText("1")

        requests = self.window.pending_binding_action_requests()

        self.assertEqual(requests[0]["auto_track_id"], 77)
        self.assertEqual(requests[0]["frames"], (1,))

    def test_multiple_involved_auto_ids_partition_visible_range_by_snapshot(self) -> None:
        self.window.match_finalize_track_combo.blockSignals(True)
        self.window.match_finalize_track_combo.clear()
        self.window.match_finalize_track_combo.addItem("bee-manual")
        self.window.match_finalize_track_combo.setCurrentText("bee-manual")
        self.window.match_finalize_track_combo.blockSignals(False)
        candidates = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "manual_x_aligned_px": 10.0,
                    "manual_y_aligned_px": 20.0,
                    "class": "bee",
                    "det_row_id": 0,
                    "detection_track_id": 1,
                    "match_status": "matched",
                },
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 2,
                    "manual_x_aligned_px": 10.0,
                    "manual_y_aligned_px": 20.0,
                    "class": "bee",
                    "det_row_id": 1,
                    "detection_track_id": 2,
                    "match_status": "matched",
                },
            ]
        )
        self.window.manual_binding_model.set_candidates(
            candidates,
            self.window.session.working_df,
        )
        self.window.match_bind_ids_edit.setText("1, 2")
        self.window.match_bind_range_edit.setText("1-2")

        requests = self.window.pending_binding_action_requests()

        self.assertEqual(
            [
                (request["auto_track_id"], request["frames"])
                for request in requests
            ],
            [(1, (1,)), (2, (2,))],
        )

    def test_candidate_range_enables_bind_reject_and_unbind(self) -> None:
        self.window.match_finalize_track_combo.blockSignals(True)
        self.window.match_finalize_track_combo.clear()
        self.window.match_finalize_track_combo.addItem("bee-manual")
        self.window.match_finalize_track_combo.setCurrentText("bee-manual")
        self.window.match_finalize_track_combo.blockSignals(False)
        candidates = pd.DataFrame(
            [
                {
                    "_candidate_uid": "candidate-1",
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "detection_track_id": 1,
                    "review_state": "Candidate",
                    "match_status": "matched",
                }
            ]
        )
        self.window.manual_binding_model.candidates = candidates
        self.window.manual_match_df = candidates.copy()
        self.window.match_bind_ids_edit.setText("1")
        self.window.match_bind_range_edit.setText("1")

        self.window.update_match_binding_action_state()
        self.assertFalse(self.window.bind_frame_btn.isEnabled())

        self.window.manual_bundle = SimpleNamespace(tracks=[], raw_df=pd.DataFrame())
        self.window.manual_match_enabled = True
        self.window.manual_match_preview_active = True
        self.window.update_match_binding_action_state()

        self.assertTrue(self.window.bind_frame_btn.isEnabled())
        self.assertTrue(self.window.reject_manual_btn.isEnabled())
        self.assertTrue(self.window.unbind_manual_btn.isEnabled())

    def test_manual_only_candidate_is_removed_from_match_preview_index(self) -> None:
        work = self.window.manual_binding_model.ensure_working_columns(
            pd.DataFrame(
                [
                    {
                        "frame": 1,
                        "track_id": 1,
                        "class": "bee",
                        "detected": 1,
                        "confidence": 0.9,
                        "x": 10.0,
                        "y": 20.0,
                        "w": 30.0,
                        "h": 40.0,
                    }
                ]
            )
        )
        self.window.session.working_df = work
        source_uid = str(work.iloc[0]["_review_uid"])
        candidates = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "detection_track_id": 1,
                    "source_uid": source_uid,
                    "review_state": "Candidate",
                    "match_status": "matched",
                }
            ]
        )
        self.window.manual_binding_model.set_candidates(candidates, work)
        self.window.manual_match_df = (
            self.window.manual_binding_model.candidates.copy()
        )

        preview_uids, _, _ = self.window.build_manual_match_preview_index()
        self.assertEqual(preview_uids, {source_uid})

        self.window.manual_binding_model.unbind(work, "bee-manual", [1])
        self.window.manual_match_df = (
            self.window.manual_binding_model.candidates.copy()
        )
        preview_uids, _, _ = self.window.build_manual_match_preview_index()

        self.assertEqual(preview_uids, set())
        state = self.window.manual_binding_model.view_snapshot.state(
            "bee-manual",
            1,
        )
        self.assertIsNotNone(state)
        self.assertEqual(state.mode, "manual_only")

    def test_match_toggle_off_preserves_binding_model_state(self) -> None:
        candidates = pd.DataFrame(
            [
                {
                    "_candidate_uid": "candidate-1",
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "detection_track_id": 1,
                    "review_state": "Candidate",
                    "match_status": "matched",
                }
            ]
        )
        self.window.manual_binding_model.candidates = candidates.copy()
        self.window.manual_match_df = candidates.copy()
        self.window.manual_match_enabled = True
        self.window.clear_manual_match_preview_index = lambda: None
        self.window.invalidate_manual_overlay_caches = lambda **_kwargs: None
        self.window.sync_manual_match_button_state = lambda: None
        self.window.update_manual_match_summary = lambda: None
        self.window.update_manual_tables = lambda: None
        self.window.update_slider_marks = lambda: None
        self.window.refresh_display = lambda: None
        self.window.schedule_recovery_snapshot = lambda *_args: None

        self.window.toggle_manual_match_run(False)

        self.assertFalse(self.window.manual_match_enabled)
        pd.testing.assert_frame_equal(
            self.window.manual_binding_model.candidates.reset_index(drop=True),
            candidates.reset_index(drop=True),
        )
        pd.testing.assert_frame_equal(
            self.window.manual_match_df.reset_index(drop=True),
            candidates.reset_index(drop=True),
        )

    def test_closing_csv_preserves_video_manual_track_and_bout_metadata(self) -> None:
        manual_bundle = SimpleNamespace(
            tracks=[],
            alignment=SimpleNamespace(corrected_median_px=0.0, matched_points=0),
        )
        self.window.manual_bundle = manual_bundle
        self.window.session.video_path = Path("video.mp4")
        self.window.session.annotation_path = Path("detections.csv")
        self.window.session.boutlist_path = Path("boutlist.csv")
        self.window.session.fps = 50.0
        self.window.session.total_frames = 500
        self.window.session.width = 1920
        self.window.session.height = 1080
        self.window.session.base_scale_px_per_cm = 22.0
        self.window.session.scale_px_per_cm = 23.0
        self.window.session.analysis_start_frame = 11
        self.window.session.analysis_end_frame = 490
        self.window.session.capture_frame = 470
        self.window.session.hive_x_px = 101.0
        self.window.session.hive_y_px = 202.0
        self.window.session.working_analysis_start_frame = 12
        self.window.session.working_analysis_end_frame = 489
        self.window.session.working_capture_frame = 469
        self.window.session.working_hive_x_px = 103.0
        self.window.session.working_hive_y_px = 204.0
        self.window.session.metadata["camera_mode"] = "translation"
        self.window.session.working_df = pd.DataFrame(
            {"frame": [1], "track_id": [1], "class": ["bee"]}
        )
        self.window.manual_match_df = pd.DataFrame(
            {"manual_track_name": ["bee-manual"], "manual_frame_aligned": [1]}
        )
        self.window.confirm_save_if_dirty = lambda _text: True
        self.window.stop_inference_process = lambda: None
        self.window.clear_selection = lambda: None
        self.window.update_manual_match_summary = lambda: None
        self.window.update_manual_tables = lambda: None
        self.window.refresh_bounds = lambda: None
        self.window.schedule_overlay_snapshot_rebuild = lambda *_args, **_kwargs: None
        self.window.show_frame = lambda *_args, **_kwargs: None
        self.window.update_window_title = lambda: None
        self.window.update_file_panel = lambda: None

        self.window.close_current_annotation()

        self.assertTrue(self.window.session.working_df.empty)
        self.assertEqual(self.window.session.video_path, Path("video.mp4"))
        self.assertEqual(self.window.session.boutlist_path, Path("boutlist.csv"))
        self.assertEqual(self.window.session.fps, 50.0)
        self.assertEqual(self.window.session.total_frames, 500)
        self.assertEqual(self.window.session.width, 1920)
        self.assertEqual(self.window.session.height, 1080)
        self.assertEqual(self.window.session.base_scale_px_per_cm, 22.0)
        self.assertEqual(self.window.session.scale_px_per_cm, 23.0)
        self.assertEqual(self.window.session.working_analysis_start_frame, 12)
        self.assertEqual(self.window.session.working_analysis_end_frame, 489)
        self.assertEqual(self.window.session.working_capture_frame, 469)
        self.assertEqual(self.window.session.working_hive_x_px, 103.0)
        self.assertEqual(self.window.session.working_hive_y_px, 204.0)
        self.assertEqual(self.window.session.metadata["camera_mode"], "translation")
        self.assertIs(self.window.manual_bundle, manual_bundle)
        self.assertTrue(self.window.manual_match_df.empty)
        self.assertFalse(self.window.manual_binding_model.view_snapshot.frames)

    def test_closing_manual_track_preserves_csv_annotations(self) -> None:
        annotations = pd.DataFrame(
            {"frame": [1, 2], "track_id": [1, 2], "class": ["bee", "hornet"]}
        )
        self.window.session.working_df = annotations.copy()
        self.window.session.annotation_path = Path("detections.csv")
        self.window.manual_bundle = SimpleNamespace(
            tracks=[],
            alignment=SimpleNamespace(corrected_median_px=0.0, matched_points=0),
        )
        self.window.manual_match_df = pd.DataFrame(
            {"manual_track_name": ["bee-manual"], "manual_frame_aligned": [1]}
        )
        self.window.clear_selection = lambda: None
        self.window.invalidate_manual_overlay_caches = lambda **_kwargs: None
        self.window.schedule_overlay_snapshot_rebuild = lambda *_args, **_kwargs: None
        self.window.refresh_display = lambda: None
        self.window.update_file_panel = lambda: None

        self.window.close_current_manual_track()

        pd.testing.assert_frame_equal(
            self.window.session.working_df.reset_index(drop=True),
            annotations.reset_index(drop=True),
        )
        self.assertEqual(self.window.session.annotation_path, Path("detections.csv"))
        self.assertIsNone(self.window.manual_bundle)
        self.assertTrue(self.window.manual_match_df.empty)
        self.assertFalse(self.window.manual_binding_model.view_snapshot.frames)

    def test_scale_editor_preserves_high_precision_decimal_text(self) -> None:
        from core.scale_calibration import calibration_mean_scale

        value = "50.123456789012"
        self.window.session.width, self.window.session.height = 640, 480
        self.window.show_calibration_page(self.window.scale_tab_widget)
        self.window.session.working_df = self.window.session.working_df.assign(x=20., y=30., w=8., h=8.)
        self.window.point_scale_edit.setText(value)

        self.assertTrue(self.window.point_scale_edit.hasAcceptableInput())
        self.assertAlmostEqual(float(self.window.point_scale_edit.text()), float(value), places=12)

        self.window.point_scale_edit.editingFinished.emit()

        self.assertEqual(self.window.point_scale_edit.text(), value)
        # Editing text alone is not a calibration commit: use the explicit Apply flow.
        self.window.begin_scale_edit()
        self.window.point_scale_edit.setText(value)
        self.window.scale_text_edited(value)
        self.window.scale_draft.request_now()
        self.assertTrue(self.window.apply_scale_edit())
        fields = self.window.current_marker_boutlist_fields()
        self.assertEqual(fields["scale_px_per_cm"], round(float(value), 6))
        self.assertAlmostEqual(calibration_mean_scale(fields["scale_calibration"]), float(value), places=12)
        self.assertAlmostEqual(self.window.session.scale_px_per_cm, float(value), places=12)

    def test_scale_editor_preserves_entered_precision_without_silent_rounding(self) -> None:
        self.window.point_scale_edit.setText("27.46750000000000")

        self.window.point_scale_edit.editingFinished.emit()

        self.assertEqual(float(self.window.point_scale_edit.text()), 27.4675)
        self.window.point_scale_edit.setText("27.40000000000000")
        self.window.point_scale_edit.editingFinished.emit()
        self.assertEqual(float(self.window.point_scale_edit.text()), 27.4)

    def test_zero_scale_updates_string_boutlist_without_dtype_assignment(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "boutlist.csv"
            path.write_text("bout_id,scale_px_per_cm\nexample,\n", encoding="utf-8-sig")
            self.window.configured_boutlist_path = lambda: path
            self.window.locate_current_boutlist_row = lambda _table, **_kwargs: 0
            with patch.object(self.window, 'confirm_boutlist_update', return_value=True):
                self.window.prompt_update_boutlist_fields(
                    {"scale_px_per_cm": 0.0},
                    reason="Scale test",
                )

            saved = path.read_text(encoding="utf-8-sig")
            self.assertIn("example,0", saved)
            self.assertEqual(self.window.session.metadata["scale_px_per_cm"], 0.0)

    def test_compact_session_metadata_is_stored_once_and_restored(self) -> None:
        source = pd.DataFrame(
            {
                "frame": [1, 2],
                "track_id": [1, 1],
                "class": ["bee", "bee"],
            }
        )
        self.window.session.working_df = source.copy()
        self.window.session.original_columns = list(source.columns)
        self.window.session.working_analysis_start_frame = 11
        self.window.session.working_analysis_end_frame = 91
        self.window.session.working_capture_frame = 37
        self.window.session.working_hive_x_px = 123.0
        self.window.session.working_hive_y_px = 456.0
        self.window.session.scale_px_per_cm = 50.123456789012
        self.window.session.working_info_points = {
            "victim_id_at_capture": 7,
            "captor_id_at_capture": 9,
            "verified_capture_pair": True,
            "review_notes": "checked",
        }
        self.window.session.working_info_events = [
            {"type": "bee_slip", "start": 20, "end": 22}
        ]

        self.window.sync_compact_session_metadata_for_save()

        saved = self.window.session.working_df
        self.assertEqual(saved.columns[-3:].tolist(), ["info_points", "info_events", "scale_calibration"])
        self.assertEqual(saved.loc[1, "info_points"], "")
        self.assertEqual(saved.loc[1, "info_events"], "")
        payload = json.loads(saved.loc[0, "info_points"])
        self.assertEqual(payload["analysis_start_frame"], 11)
        self.assertEqual(payload["analysis_end_frame"], 91)
        self.assertEqual(payload["capture_frame"], 37)
        self.assertEqual(payload["hive_x_px"], 123)
        self.assertEqual(payload["hive_y_px"], 456)
        self.assertAlmostEqual(payload["scale_px_per_cm"], 50.123456789012)
        self.assertEqual(payload["victim_id_at_capture"], 7)
        self.assertEqual(payload["captor_id_at_capture"], 9)
        self.assertNotIn("verified_capture_pair",payload)
        self.assertEqual(payload["review_notes"], "checked")
        self.assertEqual(
            json.loads(saved.loc[0, "info_events"]),
            [{"type": "bee_slip", "start": 20, "end": 22}],
        )
        restored = self.window.infer_unique_metadata_from_loaded_annotation()
        self.assertEqual(restored["analysis_start_frame"], 11)
        self.assertEqual(restored["analysis_end_frame"], 91)
        self.assertEqual(restored["capture_frame"], 37)
        self.assertEqual(restored["nest_x_px"], 123.0)
        self.assertEqual(restored["nest_y_px"], 456.0)
        self.assertAlmostEqual(restored["scale_px_per_cm"], 50.123456789012)
        self.assertEqual(restored["victim_id_at_capture"], 7)
        self.assertEqual(restored["captor_id_at_capture"], 9)
        self.assertNotIn("verified_capture_pair",restored)
        self.assertEqual(restored["review_notes"], "checked")
        self.assertEqual(
            restored["info_events"],
            [{"type": "bee_slip", "start": 20, "end": 22}],
        )

    def test_camera_keyframes_are_serialized_minimally_and_restored(self) -> None:
        source = pd.DataFrame(
            {
                "frame": [1, 1, 2, 3],
                "track_id": [1, 2, 1, 1],
                "class": ["bee", "bee", "bee", "bee"],
                "camera_motion_h00": [1.0, 1.0, 1.0, 1.0],
                "camera_anchor8_x": [999.0, 999.0, 999.0, 999.0],
            }
        )
        self.window.session.working_df = source.copy()
        self.window.session.base_df = source.copy()
        self.window.session.original_columns = list(source.columns)
        self.window.set_widget_value_quietly(self.window.camera_motion_enable_check, True)
        self.window.camera_anchor_count = 1
        # Frame 9 intentionally has no annotation row; compact metadata must
        # still retain that anchor keyframe.
        self.window.camera_motion_keyframes = {1: [(10, 20)], 3: [(14, 26)], 9: [(20, 32)]}
        self.window.refresh_display = lambda: None

        self.window.sync_camera_motion_columns_for_save()

        saved = self.window.session.working_df
        self.assertEqual(saved["camera_motion_dx"].tolist(), [0, 0, 2, 4])
        self.assertEqual(saved["camera_motion_dy"].tolist(), [0, 0, 3, 6])
        compact = json.loads(saved.loc[0, "camera_anchor_keyframes"])
        self.assertEqual(
            compact,
            {
                "enabled": True,
                "anchor_count": 1,
                "anchor_names": ["Anchor 1"],
                "model": "auto",
                "threshold": 1,
                "hud_scale": self.window.camera_motion_hud_scale(),
                "keyframes": {
                    "1": [[10, 20]],
                    "3": [[14, 26]],
                    "9": [[20, 32]],
                },
            },
        )
        self.assertEqual(saved.loc[1:, "camera_anchor_keyframes"].tolist(), ["", "", ""])
        self.assertNotIn("camera_motion_keyframe", saved.columns)
        self.assertNotIn("camera_anchor1_x", saved.columns)
        self.assertNotIn("camera_motion_h00", saved.columns)
        self.assertNotIn("camera_anchor8_x", saved.columns)

        self.window.camera_motion_keyframes = {}
        self.window.camera_motion_by_frame = {}
        self.window.set_widget_value_quietly(self.window.camera_motion_enable_check, False)
        self.window.load_camera_motion_from_working_df()

        self.assertTrue(self.window.camera_motion_enable_check.isChecked())
        self.assertEqual(
            self.window.camera_motion_keyframes,
            {1: [(10, 20)], 3: [(14, 26)], 9: [(20, 32)]},
        )
        self.assertEqual(self.window.camera_motion_table.columnCount(), 3)

    def test_camera_without_anchors_persists_settings_without_motion_rows(self) -> None:
        self.window.session.working_df = pd.DataFrame(
            {
                "frame": [1],
                "track_id": [1],
                "camera_motion_dx": [3],
                "camera_motion_keyframe": [1],
                "camera_anchor1_x": [10],
            }
        )
        self.window.session.base_df = self.window.session.working_df.copy()
        self.window.session.original_columns = list(self.window.session.working_df.columns)
        self.window.set_widget_value_quietly(self.window.camera_motion_enable_check, False)
        self.window.set_widget_value_quietly(self.window.camera_motion_threshold_spin, 3)
        self.window.set_widget_value_quietly(self.window.camera_motion_hud_scale_spin, 0.2)

        self.window.sync_camera_motion_columns_for_save()

        self.assertEqual(
            self.window.camera_csv_column_names(self.window.session.working_df),
            ["camera_anchor_keyframes"],
        )
        self.assertEqual(self.window.camera_csv_column_names(self.window.session.base_df), [])
        self.assertEqual(
            json.loads(
                self.window.session.working_df.loc[0, "camera_anchor_keyframes"]
            ),
            {"enabled": False, "anchor_count": 1, "anchor_names": ["Anchor 1"], "model": "auto",
             "threshold": 3, "hud_scale": 0.2, "keyframes": {}},
        )
        self.assertIn("camera_anchor_keyframes", self.window.session.original_columns)
        self.assertNotIn("camera_motion_dx", self.window.session.original_columns)
        self.assertNotIn("camera_motion_dy", self.window.session.original_columns)

    def test_save_worker_builds_export_only_columns_off_session_snapshot(self) -> None:
        source = pd.DataFrame(
            {
                "frame": [1, 1, 2],
                "track_id": [1, 2, 1],
                "camera_motion_dx": [99, 99, 99],
                "annotation_reviewer_metadata": ["legacy", "", ""],
            }
        )
        self.window.session.working_df = source.copy()
        self.window.session.original_columns = list(source.columns)
        snapshot = copy.copy(self.window.session)
        snapshot.working_df = source.copy(deep=True)
        snapshot.original_columns = list(source.columns)
        worker = CsvSaveWorker(
            snapshot,
            Path("unused.csv"),
            [],
            '{"capture_frame":2}',
            '[{"type":"bee_slip","start":1,"end":2}]',
            "50.123456789012",
            {
                "enabled": True,
                "motion_by_frame": {1: (0, 0), 2: (4, -3)},
                "keyframes_text": '{"enabled":true,"keyframes":{}}',
            },
        )

        worker.apply_export_only_columns()

        saved = snapshot.working_df
        self.assertEqual(saved["camera_motion_dx"].tolist(), [0, 0, 4])
        self.assertEqual(saved["camera_motion_dy"].tolist(), [0, 0, -3])
        self.assertEqual(saved.loc[0, "info_points"], '{"capture_frame":2}')
        self.assertEqual(saved.loc[1:, "info_points"].tolist(), ["", ""])
        self.assertEqual(saved.loc[0, "info_events"], '[{"type":"bee_slip","start":1,"end":2}]')
        self.assertNotIn("annotation_reviewer_metadata", saved.columns)
        self.assertNotIn("info_points", self.window.session.working_df.columns)
        self.assertEqual(self.window.session.working_df["camera_motion_dx"].tolist(), [99, 99, 99])

    def test_save_worker_expands_compact_camera_keyframes_off_gui_thread(self) -> None:
        source = pd.DataFrame({"frame": [1, 1, 2, 3], "track_id": [1, 2, 1, 1]})
        snapshot = copy.copy(self.window.session)
        snapshot.working_df = source.copy(deep=True)
        snapshot.original_columns = list(source.columns)
        worker = CsvSaveWorker(
            snapshot,
            Path("unused.csv"),
            [],
            "{}",
            "[]",
            "50.123456789012",
            {
                "enabled": True,
                "motion_by_frame": {},
                "anchor_count": 1,
                "keyframes": {1: [(10, 20)], 3: [(14, 24)]},
                "keyframes_text": '{"enabled":true}',
            },
        )

        worker.apply_export_only_columns()

        self.assertEqual(snapshot.working_df["camera_motion_dx"].tolist(), [0, 0, 2, 4])
        self.assertEqual(snapshot.working_df["camera_motion_dy"].tolist(), [0, 0, 2, 4])
        self.assertEqual(
            expand_camera_motion_for_save(
                [1, 2, 3],
                {1: [(10, 20)], 3: [(14, 24)]},
                1,
            ),
            {1: (0, 0), 2: (2, 2), 3: (4, 4)},
        )

    def test_save_worker_copies_shared_dataframe_before_export_transforms(self) -> None:
        source = pd.DataFrame(
            {
                "frame": [1, 2],
                "track_id": [1, 1],
                "camera_motion_dx": [91, 92],
            }
        )
        snapshot = copy.copy(self.window.session)
        snapshot.working_df = source
        snapshot.original_columns = list(source.columns)
        saved_results: list[object] = []
        snapshot_ready: list[bool] = []
        worker = CsvSaveWorker(
            snapshot,
            Path("unused.csv"),
            [],
            '{"capture_frame":2}',
            "[]",
            "50.123456789012",
            {
                "enabled": True,
                "motion_by_frame": {1: (0, 0), 2: (4, -3)},
                "keyframes_text": "",
            },
        )
        worker.snapshotReady.connect(lambda: snapshot_ready.append(True))
        worker.finished.connect(saved_results.append)

        with patch.object(
            snapshot,
            "save_edited_as",
            return_value=(Path("saved.sqlite"), Path("saved.log"), None),
        ) as save_mock:
            worker.run()

        self.assertEqual(snapshot_ready, [True])
        self.assertEqual(len(saved_results), 1)
        self.assertIsNot(snapshot.working_df, source)
        self.assertNotIn("annotation_reviewer_metadata", source.columns)
        self.assertEqual(source["camera_motion_dx"].tolist(), [91, 92])
        self.assertEqual(snapshot.working_df["camera_motion_dx"].tolist(), [0, 4])
        save_mock.assert_called_once_with(
            Path("unused.csv"),
            history_entries=[],
            copy_working=False,
            replace_existing=False,
        )

    def test_save_edited_as_writes_all_rows_and_compact_metadata(self) -> None:
        row_count = 10_001
        source = pd.DataFrame(
            {
                "frame": range(1, row_count + 1),
                "track_id": [1] * row_count,
                "class": ["bee"] * row_count,
            }
        )
        self.window.session.working_df = source
        self.window.session.original_columns = list(source.columns)
        self.window.session.annotation_path = Path("source.csv")

        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "saved.sqlite"
            self.window.session.save_edited_as(output)
            saved = load_annotations(output)[0]

        self.assertEqual(len(saved.index), row_count)
        self.assertTrue(set(source.columns).issubset(saved.columns))
        self.assertIn("info_video", saved)
        self.assertIn("info_points", saved)
        self.assertEqual(saved.iloc[-1]["frame"], row_count)

    def test_direct_save_drops_obsolete_metadata_and_never_writes_patch(self) -> None:
        source = pd.DataFrame(
            {
                "frame": [1],
                "track_id": [1],
                "class": ["bee"],
                "annotation_reviewer_metadata": ['{"capture_frame":1}'],
                "info_points": ['{"capture_frame":2}'],
            }
        )
        self.window.session.working_df = source
        self.window.session.original_columns = list(source.columns)
        self.window.session.annotation_path = Path("source.csv")
        self.window.session.working_capture_frame = 2

        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "saved.sqlite"
            annotation_path, _log_path, patch_path = self.window.session.save_edited_as(output)
            saved = load_annotations(annotation_path)[0]
            patch_files = list(Path(temp_dir).glob("boutlist_patch_*.csv"))

        self.assertIsNone(patch_path)
        self.assertEqual(patch_files, [])
        self.assertNotIn("annotation_reviewer_metadata", saved.columns)
        self.assertIn("info_points", saved.columns)

    def test_point_boutlist_fields_include_identity_defaults_and_integer_hive(self) -> None:
        self.window.session.working_hive_x_px = 123.4
        self.window.session.working_hive_y_px = 456.6
        self.window.session.working_info_points = {
            "captor_id_at_capture": 9,
        }

        fields = self.window.current_marker_boutlist_fields()

        self.assertEqual(fields["captor_id_at_capture"], 9)
        self.assertIsNone(fields["victim_id_at_capture"])
        self.assertNotIn("response_qc_pass",fields)
        self.assertEqual(fields["nest_x_px"], 123)
        self.assertEqual(fields["nest_y_px"], 457)
        self.assertEqual(fields["camera_motion"], 0)

    def test_camera_enable_toggle_is_dirty_logged_and_undoable_without_anchors(self) -> None:
        self.window.camera_motion_keyframes = {}
        self.window.session.dirty = False
        self.window.set_widget_value_quietly(
            self.window.camera_motion_enable_check,
            False,
        )
        self.window._camera_enable_committed_state = False

        self.window.camera_motion_enable_check.setChecked(True)

        self.assertTrue(self.window.session.dirty)
        self.assertTrue(self.window.camera_undo_stack)
        self.assertEqual(
            self.window.manual_history_entries[-1]["op"],
            "camera_control",
        )
        self.assertEqual(
            self.window.current_marker_boutlist_fields()["camera_motion"],
            1,
        )

        snapshot = self.window.camera_undo_stack.pop()
        self.window.restore_camera_state(snapshot)
        self.assertFalse(self.window.camera_motion_enable_check.isChecked())

    def test_camera_hud_labels_cover_before_between_and_after_keyframes(self) -> None:
        self.window.camera_anchor_count = 1
        self.window.camera_motion_keyframes = {
            10: [(10, 20)],
            20: [(20, 30)],
        }
        self.window.camera_motion_by_frame = {}
        self.window.invalidate_camera_motion_interpolator(invalidate_canvas=False)

        self.assertEqual(
            self.window.camera_motion_for_frame(5)["keyframe_label"],
            "Before Key 1",
        )
        self.assertEqual(
            self.window.camera_motion_for_frame(10)["keyframe_label"],
            "Key 1",
        )
        self.assertEqual(
            self.window.camera_motion_for_frame(15)["keyframe_label"],
            "Key 1 - 2",
        )
        self.assertEqual(
            self.window.camera_motion_for_frame(25)["keyframe_label"],
            "After Key 2",
        )

    def test_camera_enable_conflict_choice_is_persisted_even_if_ui_matches_choice(self) -> None:
        payload = {
            "enabled": False,
            "anchor_count": 1,
            "keyframes": {"1": [[10, 20]], "2": [[12, 22]]},
        }
        self.window.session.working_df = pd.DataFrame(
            {
                "frame": [1, 2],
                "track_id": [1, 1],
                "camera_anchor_keyframes": [
                    json.dumps(payload, separators=(",", ":")),
                    "",
                ],
            }
        )
        self.window.session.dirty = False
        self.window.set_widget_value_quietly(
            self.window.camera_motion_enable_check,
            True,
        )

        with patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.window.load_camera_motion_from_working_df(
                boutlist_camera_motion=1,
            )

        self.assertTrue(self.window.camera_motion_enable_check.isChecked())
        self.assertTrue(self.window.session.dirty)
        self.assertTrue(self.window.camera_undo_stack)
        self.assertFalse(
            self.window.camera_undo_stack[-1]["camera_controls"]["enabled"]
        )

    def test_bout_without_anchors_disables_inherited_enable_without_editing(self) -> None:
        payload = {
            "enabled": False,
            "anchor_count": 1,
            "keyframes": {},
        }
        self.window.session.working_df = pd.DataFrame(
            {
                "frame": [1],
                "track_id": [1],
                "camera_anchor_keyframes": [
                    json.dumps(payload, separators=(",", ":")),
                ],
            }
        )
        self.window.session.dirty = False
        self.window.set_widget_value_quietly(
            self.window.camera_motion_enable_check,
            True,
        )

        self.window.load_camera_motion_from_working_df(
            boutlist_camera_motion=0,
        )

        self.assertFalse(self.window.camera_motion_enable_check.isChecked())
        self.assertFalse(self.window.session.dirty)
        self.assertFalse(self.window.camera_undo_stack)

    def test_camera_enable_boutlist_field_is_compared_as_integer(self) -> None:
        self.assertEqual(
            self.window.current_marker_boutlist_fields()["camera_motion"],
            0,
        )
        self.assertEqual(
            canonical_boutlist_value("camera_motion", "0.0"),
            0,
        )

    def test_point_boutlist_sync_can_clear_identity_fields(self) -> None:
        self.window._boutlist_field_mapping.update(captor_id_at_capture="captor_id_at_capture", victim_id_at_capture="victim_id_at_capture")
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "boutlist.csv"
            path.write_text(
                "bout_id,captor_id_at_capture,victim_id_at_capture\nexample,9,7\n",
                encoding="utf-8-sig",
            )
            self.window.configured_boutlist_path = lambda: path
            self.window.locate_current_boutlist_row = lambda _table, **_kwargs: 0
            with patch.object(self.window, 'confirm_boutlist_update', return_value=True):
                self.window.prompt_update_boutlist_fields(
                    {
                        "captor_id_at_capture": None,
                        "victim_id_at_capture": None,
                    },
                    reason="Identity test",
                    include_empty=True,
                )

            saved = pd.read_csv(path, dtype=str, keep_default_na=False)

        self.assertEqual(saved.loc[0, "captor_id_at_capture"], "")
        self.assertEqual(saved.loc[0, "victim_id_at_capture"], "")

    def test_disabled_camera_retains_motion_and_persists_enable_state(self) -> None:
        source = pd.DataFrame({"frame": [1, 2], "track_id": [1, 1]})
        self.window.session.working_df = source.copy()
        self.window.session.base_df = source.copy()
        self.window.session.original_columns = list(source.columns)
        self.window.camera_anchor_count = 1
        self.window.camera_motion_keyframes = {1: [(10, 20)], 2: [(13, 24)]}
        self.window.set_widget_value_quietly(
            self.window.camera_motion_enable_check,
            False,
        )

        self.window.sync_camera_motion_columns_for_save()

        saved = self.window.session.working_df
        self.assertEqual(saved["camera_motion_dx"].tolist(), [0, 3])
        self.assertEqual(saved["camera_motion_dy"].tolist(), [0, 4])
        compact = json.loads(saved.loc[0, "camera_anchor_keyframes"])
        self.assertFalse(compact["enabled"])
        self.assertEqual(compact["anchor_count"], 1)
        self.assertEqual(compact["keyframes"], {"1": [[10, 20]], "2": [[13, 24]]})

        self.window.camera_motion_keyframes = {}
        self.window.camera_motion_by_frame = {}
        self.window.set_widget_value_quietly(
            self.window.camera_motion_enable_check,
            True,
        )
        self.window.load_camera_motion_from_working_df()
        self.assertFalse(self.window.camera_motion_enable_check.isChecked())
        self.assertEqual(
            self.window.camera_motion_keyframes,
            {1: [(10, 20)], 2: [(13, 24)]},
        )

    def test_saved_history_log_loads_as_readonly_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            annotation_path = Path(temp_dir) / "sample.csv"
            log_path = Path(temp_dir) / "sample_edit_log.txt"
            entry = {
                "time": "20260803_120000",
                "op": "manual_bind",
                "ids": "bee-target, 042",
                "frames": "10-20",
                "details": "Confirmed one saved binding.",
                "undone": False,
            }
            log_path.write_text(
                "source=sample.csv\n"
                "history_count=1\n"
                f"history_json={json.dumps(entry, separators=(',', ':'))}\n",
                encoding="utf-8",
            )

            self.window.load_prior_history_from_log(annotation_path)
            self.window.update_history_table()

            self.assertEqual(len(self.window.prior_history_entries), 1)
            payload = self.window.history_table.item(0, 0).data(TABLE_ROW_PAYLOAD_ROLE)
            self.assertTrue(payload["readonly"])
            self.assertEqual(payload["source"], "prior")
            self.assertEqual(self.window.history_table.item(0, 2).text(), "manual_bind")
            from PySide6.QtGui import QPalette
            from PySide6.QtWidgets import QStyleOptionViewItem
            table = self.window.history_table
            option = QStyleOptionViewItem()
            table.itemDelegate().initStyleOption(option, table.model().index(0, 2))
            self.assertEqual(option.palette.color(QPalette.ColorRole.HighlightedText),
                             table.item(0, 2).foreground().color())
            self.assertEqual(table.item(0, 2).foreground().color().getRgb()[:3], (145, 145, 145))
            self.assertFalse(self.window.history_undo_btn.isEnabled())
            self.assertFalse(self.window.history_redo_btn.isEnabled())

    def test_camera_translation_columns_load_without_anchor_metadata(self) -> None:
        self.window.session.working_df = pd.DataFrame(
            {
                "frame": [1, 2],
                "track_id": [1, 1],
                "camera_motion_dx": [0, 7],
                "camera_motion_dy": [0, -4],
                "camera_motion_keyframe": [0, 0],
            }
        )

        self.window.load_camera_motion_from_working_df()

        self.assertEqual(self.window.camera_motion_by_frame[2]["dx"], 7)
        self.assertEqual(self.window.camera_motion_by_frame[2]["dy"], -4)
        matrix = self.window.camera_motion_by_frame[2]["homography"]
        self.assertEqual(matrix[0][2], 7.0)
        self.assertEqual(matrix[1][2], -4.0)

    def test_first_camera_keyframe_starts_empty_and_accepts_points_in_order(self) -> None:
        self.window.set_widget_value_quietly(
            self.window.camera_motion_enable_check,
            True,
        )
        self.window.camera_motion_keyframes = {}
        self.window.camera_anchor_count = 2
        self.window.current_frame = 1
        self.window.refresh_display = lambda: None

        self.window.add_camera_motion_keyframe()
        self.assertEqual(self.window.camera_motion_keyframes, {1: []})

        self.window.selected_camera_anchor_index = 0
        self.window.set_camera_motion_anchor_at(10, 20)
        self.assertEqual(self.window.camera_motion_keyframes[1], [(10, 20)])

        self.window.selected_camera_anchor_index = 1
        self.window.set_camera_motion_anchor_at(30, 40)
        self.assertEqual(
            self.window.camera_motion_keyframes[1],
            [(10, 20), (30, 40)],
        )

    def test_compact_camera_keyframes_load_without_motion_columns(self) -> None:
        payload = {
            "enabled": False,
            "keyframes": {"1": [[10, 20]], "5": [[14, 24]]},
        }
        self.window.session.working_df = pd.DataFrame(
            {
                "frame": [1, 2],
                "track_id": [1, 1],
                "camera_anchor_keyframes": [
                    json.dumps(payload, separators=(",", ":")),
                    "",
                ],
            }
        )
        self.window.set_widget_value_quietly(
            self.window.camera_motion_enable_check,
            True,
        )

        self.window.load_camera_motion_from_working_df()

        self.assertFalse(self.window.camera_motion_enable_check.isChecked())
        self.assertEqual(
            self.window.camera_motion_keyframes,
            {1: [(10, 20)], 5: [(14, 24)]},
        )
        self.assertEqual(self.window.camera_motion_table.columnCount(), 2)

    def test_camera_table_click_jumps_without_changing_anchor_focus(self) -> None:
        self.window.camera_anchor_count = 2
        self.window.camera_motion_keyframes = {
            2: [(10, 20), (30, 40)],
            7: [(12, 22), (32, 42)],
        }
        self.window.selected_camera_anchor_index = 1
        jumped: list[int] = []
        self.window.sync_video_to_frame = (
            lambda frame, update_panels=True: jumped.append(int(frame))
        )
        self.window.update_camera_motion_table()

        self.window.camera_motion_table.setCurrentCell(1, 0)
        self.window.camera_motion_table_clicked(1, 0)

        self.assertEqual(self.window.selected_camera_anchor_index, 1)
        self.assertEqual(jumped, [2])
        selected_cells = {
            (index.row(), index.column())
            for index in self.window.camera_motion_table.selectedIndexes()
        }
        self.assertEqual(selected_cells, {(1, 0)})

    def test_camera_anchor_slot_can_be_cleared_without_renumbering(self) -> None:
        self.window.camera_anchor_count = 2
        self.window.camera_motion_keyframes = {
            2: [(10, 20), (30, 40)],
            7: [(12, 22), (32, 42)],
        }
        self.window.current_frame = 7
        self.window.refresh_display = lambda: None
        self.window.update_camera_motion_table()
        self.window.camera_motion_table.setCurrentCell(2, 1)

        self.assertTrue(self.window.delete_camera_table_selection())

        self.assertEqual(
            self.window.camera_motion_keyframes[7],
            [(12, 22), None],
        )
        self.assertEqual(self.window.camera_motion_keyframes[2][1], (30, 40))

    def test_camera_prune_and_bulk_actions_confirm_before_changing_data(self) -> None:
        w = self.window
        w.set_widget_value_quietly(w.camera_motion_enable_check, True)
        w.set_widget_value_quietly(w.camera_motion_threshold_spin, 3)
        w.session.set_video_info('camera-test.avi', fps=25, total_frames=8, width=180, height=140)
        original = {frame: [(10 if frame < 5 else 40, 20)] for frame in range(1, 9)}
        w.camera_motion_keyframes = original.copy()
        w.sync_camera_motion_controls()
        w.recompute_camera_motion_from_keyframes()
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No) as confirm:
            w.camera_motion_threshold_btn.click()
            w.camera_motion_clear_all_btn.click()
            w.camera_motion_table.setRangeSelected(QTableWidgetSelectionRange(0, 0, 1, 1), True)
            self.assertTrue(w.delete_camera_table_selection())
            with patch('ui.operations.camera.OrdinalVideoCapture') as open_video:
                w.camera_motion_auto_btn.click()
                open_video.assert_not_called()
            self.assertEqual(confirm.call_count, 4)
        self.assertEqual(w.camera_motion_keyframes, original)
        self.assertFalse(w.camera_undo_stack)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            w.camera_motion_threshold_btn.click()
        self.assertEqual(w.camera_motion_keyframes, {f: original[f] for f in (1, 4, 5, 8)})
        self.assertNotIn('session_working_df', w.camera_undo_stack[-1])
        self.assertTrue(w._undo_once())
        self.assertEqual(w.camera_motion_keyframes, original)
        w.camera_motion_for_frame(5)
        self.assertTrue(w.camera_motion_by_frame)
        table = w.camera_motion_table
        table.setRangeSelected(QTableWidgetSelectionRange(0, 0, table.rowCount()-1, table.columnCount()-1), True)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            self.assertTrue(w.delete_camera_table_selection())
        self.assertFalse(w.camera_motion_keyframes)
        self.assertFalse(w.camera_motion_by_frame)

    def test_sparse_camera_anchor_pruning_keeps_visibility_boundaries(self):
        from workers.csv_save import expand_camera_motion_for_save

        w = self.window
        w.refresh_display = lambda: None
        w.camera_anchor_count = 3
        w.camera_motion_model = "translation"
        w.set_widget_value_quietly(w.camera_motion_threshold_spin, 5)
        w.camera_motion_keyframes = {
            1: [(0, 0), (0, 20)],
            2: [(4, 0), (4, 20)],
            3: [(8, 0), (8, 20)],
            4: [(12, 0), None, (32, 20)],
            10: [(36, 0), None, (56, 20)],
        }
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            w.prune_camera_motion_anchors()
        self.assertEqual(w.camera_motion_keyframes[3][1], (8, 20))
        self.assertIsNone(w.interpolated_camera_anchor_slots(5)[1])
        self.assertEqual([record["label"] for record in w.camera_marker_for_frame(5)], ["Anchor 1", "Anchor 3"])
        self.assertEqual(w.camera_motion_matrix_for_frame(8)[:2, 2].tolist(), [28, 0])
        self.assertEqual(expand_camera_motion_for_save([8], w.camera_motion_keyframes, 3, mode="translation"),
                         {8: (28, 0)})

    def test_camera_named_rows_disable_delete_and_reload(self):
        w = self.window
        w.refresh_display = lambda: None
        w.set_widget_value_quietly(w.camera_motion_enable_check, True)
        w.camera_anchor_count = 4
        points = [(0, 0), (50, 0), (50, 50), (0, 50)]
        w.camera_motion_keyframes = {1: points.copy(), 10: [(x+6, y+3) for x, y in points]}
        w.sync_camera_motion_controls()
        w.update_camera_motion_table()
        self.assertEqual(w.camera_motion_table.horizontalHeaderItem(1).text(), "Key 2 [10] (4)")
        self.assertEqual(w.camera_motion_table.rowCount(), 8)
        table = w.camera_motion_table
        table.resize(280, 105)
        w.sync_video_to_frame = lambda *_args, **_kwargs: None
        bar = table.verticalScrollBar()
        bar.setValue(bar.maximum())
        scroll_y = bar.value()
        self.assertGreater(scroll_y, 0)
        w.camera_motion_table_clicked(6, 1)
        self.assertEqual(bar.value(), scroll_y)
        w.set_camera_anchor_count_from_ui("2")
        self.assertEqual(w.camera_motion_keyframes[1], points)
        self.assertFalse(w.camera_active_anchor_combo.model().item(3).isEnabled())
        self.assertFalse(bool(w.camera_motion_table.item(4, 0).flags() & Qt.ItemFlag.ItemIsEnabled))
        w.set_camera_anchor_count_from_ui("4")
        w.camera_motion_model_combo.setCurrentIndex(w.camera_motion_model_combo.findData("similarity"))
        for row in (0, 2, 4, 6):
            self.assertEqual(w.camera_motion_table.verticalHeaderItem(row).text(), f"Anchor {row // 2 + 1}")
        w.camera_motion_table_anchor_clicked(2)
        self.assertEqual(w.selected_camera_anchor_index, 1)
        self.assertEqual({item.row() for item in w.camera_motion_table.selectedItems()}, {2})
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            self.assertTrue(w.delete_camera_table_selection())
        self.assertEqual(w.camera_anchor_labels(), ["Anchor 1", "Anchor 3", "Anchor 4"])
        self.assertEqual(w.camera_motion_keyframes[1], [points[i] for i in (0, 2, 3)])
        w.set_camera_anchor_count_from_ui("2")
        exported = w.compact_camera_state()
        w.load_camera_motion_from_working_df(compact_override=exported, resolved_enable=True, use_legacy_motion=False)
        self.assertEqual(w.compact_camera_state(), exported)
        self.assertEqual(w.camera_motion_model_combo.currentData(), "similarity")
        self.assertEqual(w.camera_anchor_count, 2)

    def test_camera_delta_delete_resets_selected_delta_only(self) -> None:
        self.window.camera_anchor_count = 2
        self.window.camera_motion_keyframes = {
            2: [(10, 20), (30, 40)],
            7: [(12, 22), (35, 48)],
        }
        self.window.current_frame = 7
        self.window.refresh_display = lambda: None
        self.window.update_camera_motion_table()
        self.window.camera_motion_table.setCurrentCell(3, 1)

        self.assertTrue(self.window.delete_camera_table_selection())

        self.assertEqual(self.window.camera_motion_keyframes[7][0], (12, 22))
        self.assertEqual(self.window.camera_motion_keyframes[7][1], (30, 40))

    def test_binding_plan_interpolates_resolution_gap_as_one_request(self) -> None:
        manual_rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "source_frame": 10,
                    "point_order": 1,
                    "x": 10.0,
                    "y": 20.0,
                    "class": "bee",
                },
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 3,
                    "source_frame": 11,
                    "point_order": 2,
                    "x": 30.0,
                    "y": 40.0,
                    "class": "bee",
                },
            ]
        )
        self.window.manual_track_rows = lambda _name=None: manual_rows
        self.window.manual_metadata["trk_fps"] = 10.0
        self.window.session.fps = 25.0
        work = self.window.manual_binding_model.ensure_working_columns(
            pd.DataFrame(
                [
                    {
                        "frame": frame,
                        "track_id": 7,
                        "class": "bee",
                        "x": float(frame * 10),
                        "y": float(frame * 10 + 5),
                        "w": 20.0,
                        "h": 30.0,
                    }
                    for frame in (1, 2, 3)
                ]
            )
        )
        self.window.session.working_df = work
        candidates = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": frame,
                    "detection_track_id": 7,
                    "source_uid": str(
                        work.loc[
                            pd.to_numeric(work["frame"]).eq(frame),
                            "_review_uid",
                        ].iloc[0]
                    ),
                    "class": "bee",
                    "review_state": "Candidate",
                    "match_status": "matched",
                }
                for frame in (1, 2, 3)
            ]
        )
        self.window.manual_binding_model.set_candidates(candidates, work)

        prepared, failures = self.window.prepare_binding_action_requests(
            [
                {
                    "manual_track_name": "bee-manual",
                    "auto_track_id": 7,
                    "frames": (1, 2, 3),
                }
            ],
            "bind",
            work,
        )

        self.assertFalse(failures)
        self.assertEqual(prepared[0]["execution_frames"], (1, 2, 3))
        self.assertEqual(prepared[0]["atomic_candidate_frames"], (1, 2, 3))
        self.assertAlmostEqual(prepared[0]["manual_points"][2]["x"], 20.0)
        self.assertAlmostEqual(prepared[0]["manual_points"][2]["y"], 30.0)

    def test_candidate_unbind_confirms_continuous_resolution_gap(self) -> None:
        manual_rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "source_frame": 10,
                    "point_order": 1,
                    "x": 10.0,
                    "y": 20.0,
                    "class": "bee",
                },
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 3,
                    "source_frame": 11,
                    "point_order": 2,
                    "x": 30.0,
                    "y": 40.0,
                    "class": "bee",
                },
            ]
        )
        self.window.manual_track_rows = lambda _name=None: manual_rows
        self.window.manual_metadata["trk_fps"] = 10.0
        self.window.session.fps = 25.0
        work = self.window.manual_binding_model.ensure_working_columns(
            pd.DataFrame(
                [
                    {
                        "frame": frame,
                        "track_id": 7,
                        "class": "bee",
                        "x": float(frame * 10),
                        "y": float(frame * 10 + 5),
                        "w": 20.0,
                        "h": 30.0,
                    }
                    for frame in (1, 2, 3)
                ]
            )
        )
        candidates = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": frame,
                    "detection_track_id": 7,
                    "source_uid": str(
                        work.loc[
                            pd.to_numeric(work["frame"]).eq(frame),
                            "_review_uid",
                        ].iloc[0]
                    ),
                    "class": "bee",
                    "review_state": "Candidate",
                    "match_status": "matched",
                }
                for frame in (1, 2, 3)
            ]
        )
        self.window.manual_binding_model.set_candidates(candidates, work)

        prepared, failures = self.window.prepare_binding_action_requests(
            [
                {
                    "manual_track_name": "bee-manual",
                    "auto_track_id": 7,
                    "frames": (1, 2, 3),
                }
            ],
            "unbind",
            work,
        )
        result_work, succeeded, skipped = (
            self.window._apply_prepared_binding_state_request(
                "unbind", prepared[0], work
            )
        )

        self.assertFalse(failures)
        self.assertEqual(succeeded, (1, 2, 3))
        self.assertFalse(skipped)
        self.assertEqual(
            self.window.manual_binding_model.confirmed_frames(
                result_work, "bee-manual"
            ),
            {1, 2, 3},
        )
        final_rows = result_work.loc[
            result_work["_bind_manual_track"].astype(str).eq("bee-manual")
        ].sort_values("frame")
        self.assertEqual(final_rows["frame"].astype(int).tolist(), [1, 2, 3])
        self.assertAlmostEqual(float(final_rows.iloc[1]["x"]), 20.0)
        self.assertAlmostEqual(float(final_rows.iloc[1]["y"]), 30.0)

    def test_resolution_gap_without_candidate_uses_manual_interpolation(self) -> None:
        manual_rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "source_frame": 10,
                    "point_order": 1,
                    "x": 10.0,
                    "y": 20.0,
                    "class": "bee",
                },
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 3,
                    "source_frame": 11,
                    "point_order": 2,
                    "x": 30.0,
                    "y": 40.0,
                    "class": "bee",
                },
            ]
        )
        self.window.manual_track_rows = lambda _name=None: manual_rows
        work = self.window.manual_binding_model.ensure_working_columns(
            pd.DataFrame(
                {
                    "frame": [1, 3],
                    "track_id": [4, 4],
                    "class": ["bee", "bee"],
                    "x": [100.0, 120.0],
                    "y": [200.0, 220.0],
                    "w": [20.0, 20.0],
                    "h": [30.0, 30.0],
                }
            )
        )

        prepared, failures = self.window.prepare_binding_action_requests(
            [
                {
                    "manual_track_name": "bee-manual",
                    "auto_track_id": None,
                    "frames": (1, 2, 3),
                }
            ],
            "bind",
            work,
        )

        self.assertFalse(failures)
        self.assertEqual(prepared[0]["execution_frames"], (1, 2, 3))
        self.assertNotIn(2, prepared[0]["candidate_hints"])
        self.assertAlmostEqual(prepared[0]["manual_points"][2]["x"], 20.0)
        self.assertAlmostEqual(prepared[0]["manual_points"][2]["y"], 30.0)

    def test_true_gap_uses_complete_same_auto_id_bridge(self) -> None:
        manual_rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "source_frame": 10,
                    "point_order": 1,
                    "x": 10.0,
                    "y": 20.0,
                    "class": "bee",
                },
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 3,
                    "source_frame": 15,
                    "point_order": 2,
                    "x": 30.0,
                    "y": 40.0,
                    "class": "bee",
                },
            ]
        )
        self.window.manual_track_rows = lambda _name=None: manual_rows
        work = self.window.manual_binding_model.ensure_working_columns(
            pd.DataFrame(
                [
                    {
                        "frame": frame,
                        "track_id": 7,
                        "class": "bee",
                        "x": float(frame * 10),
                        "y": float(frame * 10 + 5),
                        "w": 20.0,
                        "h": 30.0,
                    }
                    for frame in (1, 2, 3)
                ]
            )
        )
        candidates = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": frame,
                    "detection_track_id": 7,
                    "source_uid": str(
                        work.loc[
                            pd.to_numeric(work["frame"]).eq(frame),
                            "_review_uid",
                        ].iloc[0]
                    ),
                    "class": "bee",
                    "review_state": "Candidate",
                    "match_status": "matched",
                }
                for frame in (1, 3)
            ]
        )
        self.window.manual_binding_model.set_candidates(candidates, work)

        prepared, failures = self.window.prepare_binding_action_requests(
            [
                {
                    "manual_track_name": "bee-manual",
                    "auto_track_id": 7,
                    "frames": (1, 2, 3),
                }
            ],
            "bind",
            work,
        )

        self.assertFalse(failures)
        self.assertEqual(prepared[0]["execution_frames"], (1, 2, 3))
        self.assertEqual(
            int(
                prepared[0]["candidate_hints"][2][
                    "_candidate_source_track_id"
                ]
            ),
            7,
        )
        self.assertEqual(prepared[0]["atomic_candidate_frames"], (1, 2, 3))

    def test_binding_plan_skips_unbridged_true_gap(self) -> None:
        manual_rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "source_frame": 10,
                    "point_order": 1,
                    "x": 10.0,
                    "y": 20.0,
                    "class": "bee",
                },
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 3,
                    "source_frame": 15,
                    "point_order": 2,
                    "x": 30.0,
                    "y": 40.0,
                    "class": "bee",
                },
            ]
        )
        self.window.manual_track_rows = lambda _name=None: manual_rows
        self.window.manual_metadata["trk_fps"] = 10.0
        self.window.session.fps = 25.0
        work = self.window.manual_binding_model.ensure_working_columns(
            pd.DataFrame(
                {
                    "frame": [1, 3],
                    "track_id": [1, 1],
                    "class": ["bee", "bee"],
                    "x": [10.0, 30.0],
                    "y": [20.0, 40.0],
                    "w": [20.0, 20.0],
                    "h": [30.0, 30.0],
                }
            )
        )

        prepared, failures = self.window.prepare_binding_action_requests(
            [
                {
                    "manual_track_name": "bee-manual",
                    "auto_track_id": None,
                    "frames": (1, 2, 3),
                }
            ],
            "bind",
            work,
        )

        self.assertFalse(failures)
        self.assertEqual(prepared[0]["execution_frames"], (1, 3))
        self.assertIn(2, prepared[0]["policy_skips"])
        self.assertIn("true GAP", prepared[0]["policy_skips"][2])

    def test_manual_only_table_row_does_not_require_candidate_geometry(self) -> None:
        manual_rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "source_frame": 1,
                    "point_order": 1,
                    "x": 12.0,
                    "y": 24.0,
                    "class": "bee",
                }
            ]
        )
        self.window.manual_track_rows = lambda _name=None: manual_rows
        work = self.window.manual_binding_model.ensure_working_columns(
            pd.DataFrame(
                {
                    "frame": [1],
                    "track_id": [7],
                    "class": ["bee"],
                    "x": [100.0],
                    "y": [200.0],
                    "w": [20.0],
                    "h": [30.0],
                }
            )
        )
        self.window.manual_binding_model.set_candidates(
            pd.DataFrame(
                [
                    {
                        "manual_track_name": "bee-manual",
                        "manual_frame_aligned": 1,
                        "detection_track_id": 7,
                        "source_uid": "missing-source",
                        "class": "bee",
                        "review_state": "Candidate",
                        "match_status": "matched",
                    }
                ]
            ),
            work,
        )

        request = self.window.binding_action_request_from_segment(
            {
                "manual_track_name": "bee-manual",
                "frames": [1],
                "mode": "manual_only",
                "review_state": "",
                "matched_auto_id": 7,
            }
        )
        prepared, failures = self.window.prepare_binding_action_requests(
            [request], "bind", work
        )

        self.assertFalse(failures)
        self.assertEqual(prepared[0]["auto_track_id"], None)
        self.assertEqual(prepared[0]["execution_frames"], (1,))
        self.assertEqual(prepared[0]["force_manual_only_frames"], (1,))
        self.assertFalse(prepared[0]["candidate_hints"])

    def test_confirmed_frame_with_new_auto_id_is_planned_as_rebind(self) -> None:
        manual_rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-manual",
                    "manual_frame_aligned": 1,
                    "source_frame": 1,
                    "point_order": 1,
                    "x": 12.0,
                    "y": 24.0,
                    "class": "bee",
                }
            ]
        )
        self.window.manual_track_rows = lambda _name=None: manual_rows
        work = self.window.manual_binding_model.ensure_working_columns(
            pd.DataFrame(
                [
                    {
                        "frame": 1,
                        "track_id": 1,
                        "class": "bee",
                        "x": 10.0,
                        "y": 20.0,
                        "w": 20.0,
                        "h": 30.0,
                    },
                    {
                        "frame": 1,
                        "track_id": 7,
                        "class": "bee",
                        "x": 100.0,
                        "y": 200.0,
                        "w": 20.0,
                        "h": 30.0,
                    },
                ]
            )
        )
        source_uid = str(
            work.loc[pd.to_numeric(work["track_id"]).eq(1), "_review_uid"].iloc[0]
        )
        self.window.manual_binding_model.set_candidates(
            pd.DataFrame(
                [
                    {
                        "manual_track_name": "bee-manual",
                        "manual_frame_aligned": 1,
                        "detection_track_id": 1,
                        "source_uid": source_uid,
                        "class": "bee",
                        "review_state": "Candidate",
                        "match_status": "matched",
                    }
                ]
            ),
            work,
        )
        bound = self.window.manual_binding_model.bind(
            work,
            "bee-manual",
            [1],
            manual_points={1: {"x": 12.0, "y": 24.0, "class": "bee"}},
        )

        prepared, failures = self.window.prepare_binding_action_requests(
            [
                {
                    "manual_track_name": "bee-manual",
                    "auto_track_id": 7,
                    "frames": (1,),
                }
            ],
            "bind",
            bound.working_df,
        )

        self.assertFalse(failures)
        self.assertEqual(prepared[0]["execution_frames"], (1,))
        self.assertEqual(prepared[0]["rebind_frames"], (1,))
        self.assertTrue(prepared[0]["replace_existing"])
        self.assertEqual(
            int(
                prepared[0]["candidate_hints"][1][
                    "_candidate_source_track_id"
                ]
            ),
            7,
        )

    def test_force_binding_table_refresh_bypasses_signature_cache(self) -> None:
        self.window.active_manual_track_name = "bee-manual"
        with patch.object(
            self.window,
            "binding_segments_from_match_df",
            return_value=[],
        ) as build_rows:
            self.window.update_manual_binding_table()
            self.window.update_manual_binding_table()
            self.window.update_manual_binding_table(force_rebuild=True)

        self.assertEqual(build_rows.call_count, 2)

    def test_correct_speed_mpv_update_uses_direct_commit_without_forcing_pause(self) -> None:
        pause_calls: list[bool] = []
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(
            set_paused=lambda paused: pause_calls.append(bool(paused))
        )
        self.window.timer.stop()
        self.window.set_playback_state(PlaybackState.PLAYING)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "playback_preserves_every_frame", return_value=False),
            patch.object(self.window, "mpv_gl_frame_from_time", return_value=2),
            patch.object(self.window, "commit_mpv_gl_live_frame") as commit_frame,
        ):
            self.window.handle_mpv_gl_frame_ready()

        self.assertEqual(pause_calls, [])
        commit_frame.assert_called_once_with(2, source="render-update")

    def test_correct_speed_health_repairs_orphaned_seek_resume_surface(self) -> None:
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(
            get_flag_property=lambda _name: True,
        )
        self.window.set_playback_state(PlaybackState.PLAYING)
        self.window.mpv_gl_resume_after_seek = True
        self.window.canvas.set_mpv_direct_render(False)
        self.window.canvas.set_exact_paused_video_active(True, request_update=False)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "playback_preserves_every_frame", return_value=False),
            patch.object(self.window, "native_set_paused") as set_paused,
        ):
            repaired = self.window.ensure_mpv_gl_correct_speed_video_surface(
                force=True
            )

        self.assertTrue(repaired)
        self.assertFalse(self.window.mpv_gl_resume_after_seek)
        self.assertTrue(self.window.canvas.mpv_direct_render)
        self.assertFalse(self.window.canvas.exact_paused_video_active)
        set_paused.assert_called_once_with(False)

    def test_no_drop_processing_time_consumes_the_frame_interval(self) -> None:
        self.window.current_frame = 3
        self.window.play_next_due_time = 100.0
        with (
            patch.object(self.window, "playback_preserves_every_frame", return_value=True),
            patch.object(self.window, "playback_interval_sec", return_value=0.04),
        ):
            self.window.schedule_next_playback_tick(completed_at=125.0)

        self.assertAlmostEqual(self.window.play_next_due_time, 125.0)

    def test_no_drop_fast_processing_keeps_the_requested_cadence(self) -> None:
        self.window.current_frame = 3
        self.window.play_next_due_time = 125.0
        with (
            patch.object(self.window, "playback_preserves_every_frame", return_value=True),
            patch.object(self.window, "playback_interval_sec", return_value=0.04),
        ):
            self.window.schedule_next_playback_tick(completed_at=125.01)

        self.assertAlmostEqual(self.window.play_next_due_time, 125.04)

    def test_deferred_mpv_commit_does_not_repaint_overlay_early(self) -> None:
        self.window.canvas.defer_mpv_repaint = True
        with patch.object(self.window.canvas, "update") as update:
            self.window.canvas.set_gl_overlay_expected_frame(7)

        self.assertEqual(self.window.canvas.gl_overlay_expected_frame, 7)
        update.assert_not_called()

    def test_adjacent_mpv_step_uses_exact_pts_seek(self) -> None:
        commands: list[tuple[str, ...]] = []
        self.window.session.total_frames = 10
        self.window.current_frame = 4
        self.window.canvas.overlay_frame_id = 4
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(
            command=lambda *args: commands.append(tuple(str(arg) for arg in args))
        )

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "native_seek_frame") as absolute_seek,
        ):
            self.window.begin_mpv_gl_seek(5, update_panels=False, step_seek=True)

        self.assertEqual(commands, [])
        absolute_seek.assert_called_once_with(5, delayed_retry=False)
        self.assertFalse(self.window.mpv_gl_pending_relative_step)
        self.window.clear_mpv_gl_pending_seek()

    def test_mpv_step_waits_until_exact_target_is_rendered(self) -> None:
        self.window.session.total_frames = 10
        self.window.current_frame = 4
        self.window.canvas.overlay_frame_id = 4
        self.window.canvas.mpv_ready_serial = 7
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(command=lambda *_args: None)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "native_seek_frame"),
            patch.object(self.window, "mpv_gl_frame_from_time", side_effect=[4, 5, 5]),
            patch.object(self.window, "mpv_gl_staged_frame", return_value=5),
            patch.object(self.window.canvas, "request_mpv_staging_render") as request_stage,
            patch.object(self.window, "finish_mpv_gl_pending_seek") as finish_seek,
        ):
            self.window.begin_mpv_gl_seek(5, update_panels=False, step_seek=True)
            self.assertFalse(self.window.mpv_gl_pending_relative_step)
            self.window.canvas.mpv_ready_serial = 8
            self.window.poll_mpv_gl_seek_completion()
            request_stage.assert_not_called()
            self.window.canvas.mpv_ready_serial = 9
            self.window.poll_mpv_gl_seek_completion()
            request_stage.assert_called_once()
            self.window.canvas.mpv_stage_render_serial += 1
            self.window.canvas.mpv_stage_render_token = self.window.mpv_gl_pending_stage_token
            self.window.poll_mpv_gl_seek_completion()

        finish_seek.assert_called_once_with(5)
        self.window.clear_mpv_gl_pending_seek()

    def test_playback_stage_uses_the_frame_assigned_to_its_fbo_token(self) -> None:
        self.window.session.total_frames = 10
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace()
        self.window.mpv_gl_live_stage_token = 17
        self.window.mpv_gl_live_stage_frame = 4
        self.window.set_playback_state(PlaybackState.PLAYING)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "mpv_gl_frame_from_time", return_value=5),
            patch.object(self.window, "commit_mpv_gl_frame", return_value=True) as commit_frame,
        ):
            self.window.handle_mpv_gl_frame_staged(3, 17)

        commit_frame.assert_called_once_with(
            4,
            update_panels=False,
            source="playback",
            staged_token=17,
        )

    def test_no_drop_mpv_playback_requests_exact_next_frame(self) -> None:
        self.window.session.total_frames = 10
        self.window.current_frame = 3
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace()
        self.window.play_next_due_time = 0.001
        self.window.set_playback_state(PlaybackState.PLAYING)

        with (
            patch.object(self.window, "playback_preserves_every_frame", return_value=True),
            patch.object(self.window, "native_playback_enabled", return_value=True),
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "request_exact_paused_frame") as request_exact,
        ):
            self.window.advance_playback()

        request_exact.assert_called_once_with(
            4,
            update_panels=False,
            step_seek=True,
            source="no-drop-playback",
            return_state=PlaybackState.PLAYING,
            sync_native=False,
        )

    def test_no_drop_next_decode_starts_before_current_frame_ui_preparation(self) -> None:
        w = self.window
        w.session.video_path = Path("video.mp4")
        w.session.total_frames = 10
        w.exact_paused_generation = 5
        w.exact_paused_pending_frame = 7
        w.exact_paused_update_panels = False
        w.exact_paused_return_state = PlaybackState.PLAYING
        order = []
        with (
            patch.object(w, "mpv_gl_playback_enabled", return_value=True),
            patch.object(w, "playback_preserves_every_frame", return_value=True),
            patch.object(w, "reverse_playback_active", return_value=False),
            patch.object(w.exact_paused_decoder, "prefetch",
                         side_effect=lambda *args: order.append(("decode", args))),
            patch.object(w, "show_frame", side_effect=lambda *args, **kwargs: order.append(("ui", args))),
            patch.object(w, "schedule_next_playback_tick"),
        ):
            w.handle_exact_paused_frame_ready(5, 7, np.zeros((8, 8, 3), np.uint8), "")
        self.assertEqual(order[0], ("decode", (Path("video.mp4"), 8)))
        self.assertEqual(order[1][0], "ui")
        w.timer.stop()

    def test_no_drop_waits_for_presentation_before_committing_the_next_frame(self) -> None:
        w = self.window
        w.session.total_frames = 10
        w.current_frame = 3
        w.play_next_due_time = .001
        w.canvas.last_painted_frame = 3
        w._last_presented_video_frame = 2
        w.mpv_available = True
        w.mpv_gl_renderer = SimpleNamespace()
        w.set_playback_state(PlaybackState.PLAYING)
        with (
            patch.object(w, "playback_preserves_every_frame", return_value=True),
            patch.object(w.canvas, "isVisible", return_value=True),
            patch.object(w.canvas, "isValid", return_value=True),
            patch.object(w, "windowHandle", return_value=SimpleNamespace(isExposed=lambda: True)),
            patch.object(w, "native_playback_enabled", return_value=True),
            patch.object(w, "mpv_gl_playback_enabled", return_value=True),
            patch.object(w, "playback_metrics_visible", return_value=False),
            patch.object(w, "request_exact_paused_frame") as request,
        ):
            w.advance_playback()
            request.assert_not_called()
            w.note_video_presented()
            w.advance_playback()
            self.assertEqual(request.call_args.args, (4,))

    def test_no_drop_exact_decode_keeps_playing_and_does_not_seek_mpv(self) -> None:
        self.window.session.video_path = Path("video.mp4")
        self.window.session.total_frames = 10
        self.window.set_playback_state(PlaybackState.PLAYING)

        with (
            patch.object(self.window, "clear_mpv_gl_pending_seek"),
            patch.object(self.window, "native_set_paused") as set_paused,
            patch.object(self.window, "native_seek_frame") as seek_frame,
            patch.object(self.window.exact_paused_decoder, "request") as request_decode,
            patch("PySide6.QtCore.QTimer.singleShot"),
        ):
            self.window.request_exact_paused_frame(
                4,
                update_panels=False,
                step_seek=True,
                source="no-drop-playback",
                return_state=PlaybackState.PLAYING,
                sync_native=False,
            )

        self.assertEqual(self.window.playback_state, PlaybackState.PLAYING)
        set_paused.assert_not_called()
        seek_frame.assert_not_called()
        request_decode.assert_called_once_with(
            self.window.exact_paused_generation,
            Path("video.mp4"),
            4,
        )

    def test_speed_mpv_eof_commits_the_real_final_frame(self) -> None:
        # EOF (not loop-boundary) behavior must not depend on saved UI settings.
        self.window.loop_check.setChecked(False)
        self.window.inference_ui.lab.enabled = False
        self.window.session.total_frames = 10
        self.window.session.fps = 25.0
        self.window.current_frame = 8
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(
            get_double_property=lambda _name: 9.0 / 25.0,
            get_flag_property=lambda _name: True,
        )
        self.window.play_next_due_time = 0.001
        self.window.set_playback_state(PlaybackState.PLAYING)

        with (
            patch.object(self.window, "playback_preserves_every_frame", return_value=False),
            patch.object(self.window, "native_playback_enabled", return_value=True),
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "calibrate_mpv_gl_live_frame"),
            patch.object(self.window, "native_set_paused"),
            patch.object(self.window, "stop_decode_worker"),
            patch.object(self.window, "request_exact_paused_frame") as request_exact,
        ):
            self.window.advance_playback()

        request_exact.assert_called_once_with(
            10,
            update_panels=True,
            step_seek=False,
            source="playback-eof",
            return_state=PlaybackState.EOF,
        )

    def test_paused_mpv_seek_waits_for_render_update_after_command(self) -> None:
        self.window.session.total_frames = 10
        self.window.current_frame = 3
        self.window.canvas.overlay_frame_id = 3
        self.window.canvas.mpv_ready_serial = 7
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(command=lambda *_args: None)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "native_seek_frame"),
            patch.object(self.window, "mpv_gl_frame_from_time", return_value=5),
            patch.object(self.window, "mpv_gl_staged_frame", return_value=5),
            patch.object(self.window.canvas, "request_mpv_staging_render") as request_stage,
            patch.object(self.window, "finish_mpv_gl_pending_seek") as finish_seek,
        ):
            self.window.begin_mpv_gl_seek(5, update_panels=True)
            self.window.poll_mpv_gl_seek_completion()
            finish_seek.assert_not_called()
            self.window.canvas.mpv_ready_serial = 8
            self.window.poll_mpv_gl_seek_completion()
            request_stage.assert_called_once()
            self.window.canvas.mpv_stage_render_serial += 1
            self.window.canvas.mpv_stage_render_token = self.window.mpv_gl_pending_stage_token
            self.window.poll_mpv_gl_seek_completion()

        finish_seek.assert_called_once_with(5)
        self.window.clear_mpv_gl_pending_seek()

    def test_paused_mpv_seek_rejects_staged_pixels_from_adjacent_frame(self) -> None:
        self.window.session.total_frames = 10
        self.window.current_frame = 3
        self.window.canvas.overlay_frame_id = 3
        self.window.canvas.mpv_ready_serial = 7
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(command=lambda *_args: None)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "native_seek_frame") as exact_seek,
            patch.object(self.window, "mpv_gl_frame_from_time", return_value=5),
            patch.object(self.window, "mpv_gl_staged_frame", return_value=4),
            patch.object(self.window.canvas, "request_mpv_staging_render"),
            patch.object(self.window, "finish_mpv_gl_pending_seek") as finish_seek,
        ):
            self.window.begin_mpv_gl_seek(5, update_panels=True)
            self.window.canvas.mpv_ready_serial = 8
            self.window.poll_mpv_gl_seek_completion()
            self.window.canvas.mpv_stage_render_serial += 1
            self.window.canvas.mpv_stage_render_token = self.window.mpv_gl_pending_stage_token
            self.window.poll_mpv_gl_seek_completion()

        finish_seek.assert_not_called()
        self.assertGreaterEqual(exact_seek.call_count, 2)
        self.assertEqual(self.window.mpv_gl_pending_frame, 5)
        self.window.clear_mpv_gl_pending_seek()

    def test_paused_late_mpv_update_cannot_advance_overlay(self) -> None:
        self.window.session.total_frames = 10
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(
            get_double_property=lambda _name: 0.2,
        )
        self.window.set_playback_state(PlaybackState.PAUSED)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "commit_mpv_gl_frame") as commit_frame,
        ):
            self.window.handle_mpv_gl_frame_ready()

        commit_frame.assert_not_called()

    def test_late_mpv_update_cannot_advance_overlay_during_warmup(self) -> None:
        w = self.window
        w.mpv_available = True
        w.mpv_gl_renderer = SimpleNamespace()
        w.set_playback_state(PlaybackState.PLAYING)
        w.mpv_gl_correct_speed_warmup_frame = 4
        with (
            patch.object(w, "mpv_gl_playback_enabled", return_value=True),
            patch.object(w, "playback_preserves_every_frame", return_value=False),
            patch.object(w, "mpv_gl_frame_from_time", return_value=3),
            patch.object(w, "commit_mpv_gl_live_frame") as commit,
        ):
            w.handle_mpv_gl_frame_ready()
            commit.assert_not_called()
            w.mpv_gl_correct_speed_warmup_frame = None
            w.handle_mpv_gl_frame_ready()
            commit.assert_called_once_with(3, source="render-update")

    def test_superseded_seek_retains_explicit_playing_return_state(self) -> None:
        self.window.session.total_frames = 10
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(command=lambda *_args: None)
        self.window.set_playback_state(PlaybackState.PLAYING)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "native_seek_frame"),
        ):
            self.window.begin_mpv_gl_seek(4, update_panels=False)
            self.window.begin_mpv_gl_seek(6, update_panels=False)

        self.assertEqual(self.window.mpv_gl_pending_return_state, PlaybackState.PLAYING)
        self.window.clear_mpv_gl_pending_seek()

    def test_native_seek_uses_exact_pts_index(self) -> None:
        video_path = Path(self.window.settings.fileName()).with_name("vfr-test.mp4")
        self.window.session.video_path = video_path
        self.window.session.total_frames = 4
        self.window.video_pts_index = VideoPtsIndex(
            str(video_path),
            (0.0, 0.04, 0.11, 0.15),
            25.0,
            True,
        )
        sought: list[float] = []
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(
            seek_pts=lambda seconds: sought.append(float(seconds)),
            get_double_property=lambda _name: float("nan"),
        )

        with (
            patch.object(self.window, "native_playback_enabled", return_value=True),
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
        ):
            self.window.native_seek_frame(3, delayed_retry=False)

        self.assertAlmostEqual(sought[0], 0.1108)

    def test_failed_seek_can_resume_correct_speed_playback_from_paused_state(self) -> None:
        self.window.session.total_frames = 10
        self.window.current_frame = 4
        self.window.mpv_gl_resume_after_seek = True
        self.window.set_playback_state(PlaybackState.PAUSED)
        self.window.timer.stop()

        with (
            patch.object(self.window, "playback_preserves_every_frame", return_value=False),
            patch.object(self.window, "start_mpv_gl_correct_speed_warmup") as start_warmup,
        ):
            self.window.resume_mpv_playback_after_seek()

        start_warmup.assert_called_once_with(4)

    def test_playback_interval_uses_variable_frame_duration(self) -> None:
        video_path = Path(self.window.settings.fileName()).with_name("vfr-test.mp4")
        self.window.session.video_path = video_path
        self.window.session.total_frames = 4
        self.window.current_frame = 2
        self.window.video_pts_index = VideoPtsIndex(
            str(video_path),
            (0.0, 0.04, 0.11, 0.15),
            25.0,
            True,
        )

        with patch.object(self.window, "playback_speed", return_value=1.0):
            self.assertAlmostEqual(self.window.playback_interval_sec(), 0.07)

    def test_playback_policy_reads_new_setting_without_legacy_ambiguity(self) -> None:
        self.window.settings.setValue("playback/frame_policy", "complete")
        self.window.set_widget_value_quietly(self.window.playback_no_drop_check, True)
        self.window.set_widget_value_quietly(self.window.playback_correct_speed_check, False)
        self.assertEqual(self.window.playback_frame_policy(), "complete")
        self.assertTrue(self.window.playback_preserves_every_frame())

        self.window.settings.setValue("playback/frame_policy", "speed")
        self.window.set_widget_value_quietly(self.window.playback_no_drop_check, False)
        self.window.set_widget_value_quietly(self.window.playback_correct_speed_check, True)
        self.assertEqual(self.window.playback_frame_policy(), "speed")
        self.assertFalse(self.window.playback_preserves_every_frame())

    def test_stale_gui_timer_does_not_define_playback_state(self) -> None:
        self.window.set_playback_state(PlaybackState.PAUSED)
        self.window.timer.start(1000)

        self.assertFalse(self.window.playback_is_running())
        with patch.object(self.window, "start_decode_worker") as start_decode:
            self.window.reset_playback_clock(2)

        start_decode.assert_not_called()
        self.window.timer.stop()

    def test_play_button_text_is_derived_from_durable_playback_state(self) -> None:
        self.window.set_playback_state(PlaybackState.PAUSED)
        self.assertEqual(self.window.play_btn.text(), "▷")

        self.window.set_playback_state(PlaybackState.PLAYING)
        self.assertEqual(self.window.play_btn.text(), "||")

        self.window.set_playback_state(PlaybackState.EOF)
        self.assertEqual(self.window.play_btn.text(), "▷")

    def test_timeline_seek_retains_playing_intent_until_exact_commit(self) -> None:
        self.window.session.total_frames = 10
        self.window.current_frame = 2
        self.window.mpv_available = True
        self.window.set_playback_state(PlaybackState.PLAYING)

        def begin_exact(frame: int, **kwargs) -> None:
            self.window.exact_paused_pending_frame = int(frame)
            self.window.exact_paused_return_state = kwargs["return_state"]
            self.window.set_playback_state(PlaybackState.SEEKING)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(
                self.window,
                "request_exact_paused_frame",
                side_effect=begin_exact,
            ) as request_exact,
            patch.object(self.window, "native_set_paused"),
        ):
            self.window.begin_timeline_seek()
            self.window.commit_timeline_seek(7)

        self.assertIsNone(self.window.timeline_seek_resume_intent)
        self.assertEqual(self.window.exact_paused_pending_frame, 7)
        self.assertEqual(
            self.window.exact_paused_return_state,
            PlaybackState.PLAYING,
        )
        self.assertEqual(self.window.play_btn.text(), "||")
        request_exact.assert_called_once()

    def test_timeline_exact_commit_resumes_correct_speed_warmup(self) -> None:
        self.window.session.total_frames = 10
        self.window.exact_paused_generation = 5
        self.window.exact_paused_pending_frame = 7
        self.window.exact_paused_update_panels = True
        self.window.exact_paused_return_state = PlaybackState.PLAYING
        self.window.mpv_gl_resume_after_seek = True
        frame = np.zeros((8, 8, 3), dtype=np.uint8)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "show_frame"),
            patch.object(
                self.window,
                "playback_preserves_every_frame",
                return_value=False,
            ),
            patch.object(
                self.window,
                "start_mpv_gl_correct_speed_warmup",
            ) as start_warmup,
        ):
            self.window.handle_exact_paused_frame_ready(5, 7, frame, "")

        self.assertEqual(self.window.playback_state, PlaybackState.PLAYING)
        self.assertFalse(self.window.mpv_gl_resume_after_seek)
        start_warmup.assert_called_once_with(7)

    def test_manual_step_pauses_even_when_playback_was_running(self) -> None:
        self.window.session.total_frames = 10
        self.window.current_frame = 3
        self.window.mpv_available = True
        self.window.set_playback_state(PlaybackState.PLAYING)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "native_playback_enabled", return_value=True),
            patch.object(self.window, "native_set_paused"),
            patch.object(self.window, "stop_decode_worker"),
            patch.object(self.window, "queue_mpv_gl_step") as queue_step,
        ):
            self.window.step_frame(1)

        self.assertEqual(self.window.playback_state, PlaybackState.PAUSED)
        self.assertEqual(self.window.play_btn.text(), "▷")
        queue_step.assert_called_once_with(1)

    def test_pausing_an_inflight_seek_prevents_late_native_resume(self) -> None:
        self.window.session.total_frames = 10
        self.window.current_frame = 3
        self.window.canvas.overlay_frame_id = 3
        self.window.mpv_available = True
        self.window.mpv_gl_renderer = SimpleNamespace(command=lambda *_args: None)
        self.window.set_playback_state(PlaybackState.PLAYING)

        with (
            patch.object(self.window, "mpv_gl_playback_enabled", return_value=True),
            patch.object(self.window, "native_seek_frame"),
            patch.object(self.window, "native_set_paused") as set_paused,
        ):
            self.window.begin_mpv_gl_seek(5, update_panels=False)
            self.window.mpv_gl_pending_return_state = PlaybackState.PAUSED
            self.window.mpv_gl_resume_after_seek = False
            with patch.object(self.window, "commit_mpv_gl_frame"):
                self.window.finish_mpv_gl_pending_seek(5)

        self.assertEqual(self.window.playback_state, PlaybackState.PAUSED)
        # Exact paused staging pauses the decoder before seeking. Finishing a
        # superseded request must not add a late resume command.
        set_paused.assert_called_once_with(True)

    def test_eof_playback_restarts_from_first_frame(self) -> None:
        self.window.session.annotation_path = Path('test_annotations.sqlite')
        self.window.session.total_frames = 10
        self.window.current_frame = 10
        self.window.set_playback_state(PlaybackState.EOF)

        with (
            patch.object(self.window, "native_playback_enabled", return_value=False),
            patch.object(self.window, "start_decode_worker"),
            patch.object(self.window, "show_frame") as show_frame,
        ):
            self.window.toggle_play()

        show_frame.assert_called_with(
            1,
            update_panels=True,
            sequential_skip=False,
        )
        self.assertTrue(all(call.args == (1,) for call in show_frame.call_args_list))
        self.assertEqual(self.window.playback_state, PlaybackState.PLAYING)
        self.window.timer.stop()
        self.window.set_playback_state(PlaybackState.PAUSED)

    def test_stale_binding_selection_callback_is_discarded_after_refresh(self) -> None:
        self.window._binding_context_generation = 7
        with patch.object(
            self.window,
            "manual_binding_selection_changed",
        ) as selection_changed:
            self.window.dispatch_manual_binding_selection_changed(6)
            selection_changed.assert_not_called()

            self.window.dispatch_manual_binding_selection_changed(7)
            selection_changed.assert_called_once_with()

    def test_unbind_confirms_unreviewed_manual_only_frame(self) -> None:
        work = self.window.manual_binding_model.ensure_working_columns(
            pd.DataFrame(
                {
                    "frame": [1],
                    "track_id": [7],
                    "class": ["bee"],
                    "x": [100.0],
                    "y": [200.0],
                    "w": [20.0],
                    "h": [30.0],
                }
            )
        )
        request = {
            "manual_track_name": "bee-manual",
            "auto_track_id": None,
            "frames": (1,),
            "execution_frames": (1,),
            "frame_modes": {1: "manual_only"},
            "manual_points": {
                1: {"x": 12.0, "y": 24.0, "class": "bee"}
            },
        }

        updated, succeeded, skipped = (
            self.window._apply_prepared_binding_state_request(
                "unbind", request, work
            )
        )

        self.assertEqual(succeeded, (1,))
        self.assertFalse(skipped)
        state = self.window.manual_binding_model.build_view_snapshot(
            updated, copy_working=False
        ).state("bee-manual", 1)
        self.assertIsNotNone(state)
        self.assertEqual(state.review_state, "Confirmed")
        self.assertEqual(state.mode, "manual_only")
        self.assertTrue(state.manual_only)

    def test_compact_binding_rows_merges_adjacent_manual_only_rows(self) -> None:
        rows = [
            {
                "manual_track_name": "bee-manual",
                "frames": [1],
                "frame_ranges": [(1, 1)],
                "review_state": "",
                "mode": "manual_only",
                "matched_auto_id": None,
                "matched_auto_id_class": "",
                "final_track_id": None,
                "position_source_policy": "detected",
                "transition_frames": 3,
                "bind_transaction_id": "",
                "kind": "data",
            },
            {
                "manual_track_name": "bee-manual",
                "frames": [2, 3],
                "frame_ranges": [(2, 3)],
                "review_state": "",
                "mode": "manual_only",
                "matched_auto_id": None,
                "matched_auto_id_class": "",
                "final_track_id": None,
                "position_source_policy": "detected",
                "transition_frames": 3,
                "bind_transaction_id": "",
                "kind": "resolution_gap",
            },
        ]

        compacted = self.window.compact_manual_binding_rows(rows)

        self.assertEqual(len(compacted), 1)
        self.assertEqual(compacted[0]["frame_ranges"], [(1, 3)])
        self.assertEqual(compacted[0]["frames"], [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
