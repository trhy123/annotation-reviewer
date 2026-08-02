from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
import unittest

import pandas as pd

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QTableWidgetSelectionRange

from manual_binding_model import (
    PERSISTED_MANUAL_ONLY_COLUMN,
    decode_reviewed_frame_ranges,
)
from reviewer_core import EditCommand
from visualize_annotation_reviewer import MainWindow


class ReviewerInputStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.window = MainWindow()
        self.window.session.working_df = pd.DataFrame(
            {"frame": [1, 2], "track_id": [1, 2]}
        )

    def tearDown(self) -> None:
        self.window.close()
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

    def test_change_id_and_change_range_use_distinct_scopes(self) -> None:
        scopes: list[bool] = []
        self.window.command_change_id_with_scope = (
            lambda *, all_frames: scopes.append(bool(all_frames))
        )

        self.window.command_change_id()
        self.window.command_split()

        self.assertEqual(scopes, [True, False])
        self.assertEqual(self.window.change_id_btn.text(), "Change entire")
        self.assertEqual(self.window.split_btn.text(), "Change range")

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
        self.window.session.csv_path = Path("detections.csv")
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
        self.window.stop_detection_process = lambda: None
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
        self.window.session.csv_path = Path("detections.csv")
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
        self.assertEqual(self.window.session.csv_path, Path("detections.csv"))
        self.assertIsNone(self.window.manual_bundle)
        self.assertTrue(self.window.manual_match_df.empty)
        self.assertFalse(self.window.manual_binding_model.view_snapshot.frames)


if __name__ == "__main__":
    unittest.main()
