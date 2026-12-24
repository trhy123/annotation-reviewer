from concurrent.futures import Future
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QComboBox, QMessageBox, QPushButton, QTableWidget

from core.annotation_store import ResultStore, metadata
from core.reviewer_core import EditCommand, V5AnnotationSession
from media.video_pts_index import VideoPtsIndex
from media.video_timeline import begin_video_timeline
from test_annotation_store import rows


class PendingChangesTests(unittest.TestCase):
    def test_redo_restores_materialized_marker_types_without_hiding_marker_edits(self):
        from ui.data.history import DataHistoryMixin
        types = [dict(key='ledge', kind='direction', name='Ledge')]
        for changed in (False, True):
            s = V5AnnotationSession()
            s.annotation_metadata = {}
            s.base_df = rows()
            s.rebuild()
            values = {'marker_types': types} if changed else {'review_notes': 'notes'}
            s.add_command(EditCommand('set_info_points', {'values': values}))
            state = dict(base_df=s.base_df, working_df=s.working_df, commands=list(s.commands),
                         redo_commands=[], session_fields=dict(info_points={},
                                                              working_info_points=dict(values)))
            s.working_info_points['marker_types'] = types
            DataHistoryMixin.restore_saved_undo_data(s, state, Path('saved.sqlite'),
                                                     opening_metadata={'marker_types': types})
            s.undo()
            self.assertEqual(s.working_info_points.get('marker_types'), None if changed else types)
            s.redo()
            self.assertEqual(s.working_info_points['marker_types'], types)

    def test_file_switch_boutlist_and_index_have_correct_saved_state(self):
        from test_settings_roundtrip import SettingsRoundtripTests
        SettingsRoundtripTests.setUpClass()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            a, b, video = root / "a.sqlite", root / "b.sqlite", root / "test.mp4"
            camera = dict(enabled=True, anchor_count=2, threshold=8, hud_scale=2,
                          keyframes={"1": [[12, 13], [24, 25]]})
            with ResultStore(a) as store:
                store.save(rows(), metadata_values={"camera_anchor_keyframes": camera, "trk_reverse": 1})
            with ResultStore(b) as store:
                store.save(rows())
            with SettingsRoundtripTests().window(root / "settings.ini") as w, \
                    patch.object(w, "show_frame"), patch.object(w, "schedule_overlay_snapshot_rebuild"), \
                    patch.object(w, "schedule_recovery_snapshot"), \
                    patch("ui.operations.file.QMessageBox.critical") as failed:
                w.load_annotation(a, metadata_override={}, auto_open_video=False)
                self.assertTrue(w.camera_motion_enable_check.isChecked())
                self.assertEqual(w.camera_motion_threshold(), 8)
                self.assertTrue(w.match_trk_reverse_check.isChecked())
                self.assertFalse(w.session.dirty)
                w.load_annotation(b, metadata_override={}, auto_open_video=False)
                self.assertFalse(w.camera_motion_enable_check.isChecked())
                self.assertEqual(w.camera_motion_threshold(), 1)
                self.assertEqual(w.camera_anchor_count, 1)
                self.assertFalse(w.camera_motion_keyframes)
                self.assertFalse(w.match_trk_reverse_check.isChecked())
                self.assertFalse(w.session.dirty)
                w.session.set_video_info(video, fps=25, total_frames=5, width=100, height=100)
                stamps = tuple(i / 25 for i in range(5))
                future = Future()
                begin_video_timeline(video, 25, future)
                w.video_pts_future = future
                w.video_pts_future_generation = w.video_pts_generation
                future.set_result(VideoPtsIndex(str(video), stamps, 25, True, stamps, (1,)))
                w.poll_video_pts_index()
                self.assertFalse(w.session.dirty)
                self.assertEqual(w.session._save_generation, w.session._saved_generation)
                self.assertEqual(w.history_table.rowCount(), 0)
                w.apply_confirmed_bout_metadata({"analysis_start_frame": "2", "trk_capture_frame": "12",
                                                 "camera_motion": "1"})
                failed.assert_not_called()
                self.assertTrue(w.session.dirty)
                self.assertTrue(w.windowTitle().endswith("*"))
                self.assertIn("Imported from Boutlist", w.command_history_details_text(w.session.commands[-1]))
                self.assertEqual({entry["op"] for entry in w.manual_history_entries}, {"camera_control", "match_metadata"})
                self.assertEqual(set(w.pending_project_changes()[2]),
                                 {"analysis_start_frame", "trk_capture_frame", "camera_motion"})
                for _ in range(3):
                    self.assertTrue(w._undo_once())
                self.assertFalse(w.session.dirty)
                self.assertFalse(w.windowTitle().endswith("*"))
                self.assertFalse(w.history_pending_btn.isEnabled())

    def test_pending_dialog_restore_and_undo_saved_annotation_edit(self):
        from test_settings_roundtrip import SettingsRoundtripTests
        SettingsRoundtripTests.setUpClass()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "sample.sqlite"
            with ResultStore(path) as store:
                store.save(rows())
            with SettingsRoundtripTests().window(root / "settings.ini") as w, \
                    patch.object(w, "show_frame"), patch.object(w, "schedule_overlay_snapshot_rebuild"), \
                    patch.object(w, "schedule_recovery_snapshot"), patch.object(w, "prompt_update_boutlist_fields"), \
                    patch("ui.operations.file.QMessageBox.information") as saved, \
                    patch("ui.operations.file.QMessageBox.critical") as failed:
                w.verify_before_save_check.setChecked(False)
                w.load_annotation(path, metadata_override={}, auto_open_video=False)
                failed.assert_not_called()
                w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
                self.assertTrue(w.commit_info_points({"review_notes": "changed"}, note="Test notes", sync=False))
                self.assertIn("To be saved", w.file_annotation_edit.text())
                w.history_pending_btn.click()
                dialog = w._pending_changes_dialog
                self.assertFalse(dialog.isModal())
                table = dialog.findChild(QTableWidget)
                self.assertEqual(table.item(0, 1).text(), "set_info_points")
                self.assertIn("review_notes: — → changed", table.item(0, 4).text())
                table.setCurrentCell(0, 0)
                restore = next(button for button in dialog.findChildren(QPushButton)
                               if button.text() == "Restore saved value")
                self.assertTrue(restore.isEnabled())
                restore.click()
                self.assertFalse(w.session.dirty)
                self.assertNotIn("To be saved", w.file_annotation_edit.text())
                self.assertEqual(table.rowCount(), 0)
                dialog.close()

                w.apply_confirmed_bout_metadata({"scale_px_per_cm": 12}, reason="Set scale")
                self.assertTrue(w.session.dirty)
                w.revert_pending_field("scale_calibration")
                self.assertFalse(w.session.dirty)
                self.assertIsNone(w.compact_scale_calibration())

                command = EditCommand("delete", {"track_id": 1, "ranges": [(2, 2)]})
                w.session.add_command(command)
                w.update_window_title()
                self.assertTrue(w.session.dirty)
                self.assertTrue(w._undo_once())
                self.assertFalse(w.session.dirty)
                self.assertTrue(w._redo_once())
                w.save_current_annotations()
                deadline = time.monotonic() + 10
                while (w.annotation_save_thread is not None or not saved.called) and time.monotonic() < deadline:
                    QTest.qWait(10)
                failed.assert_not_called()
                saved.assert_called_once()
                self.assertFalse(w.session.dirty)
                self.assertNotIn("review_notes", metadata(path)["info_points"])
                self.assertTrue(w._undo_once())
                self.assertTrue(w.session.dirty)
                self.assertEqual(len(w.pending_project_changes()[0]), 1)
                w.update_history_table()
                row = next(i for i, entry in enumerate(w._history_rows) if entry["op"] == "delete")
                self.assertTrue(w.history_table.item(row, 1).font().bold())
                self.assertTrue(w.history_table.item(row, 1).text().endswith("*"))
                self.assertTrue(w._redo_once())
                self.assertFalse(w.session.dirty)
                w.compact_save_check.setCheckState(Qt.CheckState.PartiallyChecked)
                w.load_annotation(path, metadata_override={}, auto_open_video=False)
                self.assertFalse(w.session.dirty)

    def test_event_note_changes_appear_in_the_restore_description(self):
        from ui.data.pending_changes import RestoreItem, event_differences
        before = dict(type='landing', start=1, end=3)
        after = dict(before, note='ID 8')
        change = RestoreItem('event', 'info_events', 'Event', before, after)
        self.assertIn('ID 8', change.description())
        self.assertTrue(list(event_differences([before], [after], [])))

    def test_restore_marker_event_and_anchor_independently(self):
        from test_settings_roundtrip import SettingsRoundtripTests
        SettingsRoundtripTests.setUpClass()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "sample.sqlite"
            state = {"camera_anchor_keyframes": {"enabled": True, "anchor_count": 2,
                                                 "keyframes": {"1": [[10, 10], [20, 20]]}},
                     "info_events": [{"type": "a", "start": 1, "end": 1}, {"type": "b", "start": 2, "end": 2}],
                     "info_points": {"markers": {"left": "first", "right": "second"}}}
            with ResultStore(path) as store:
                store.save(rows(), metadata_values=state)
            with SettingsRoundtripTests().window(root / "settings.ini") as w, \
                    patch.object(w, "show_frame"), patch.object(w, "schedule_overlay_snapshot_rebuild"), \
                    patch.object(w, "schedule_recovery_snapshot"), patch("ui.operations.file.QMessageBox.critical") as failed:
                w.load_annotation(path, metadata_override={}, auto_open_video=False)
                failed.assert_not_called()
                w.commit_info_points({"markers": {**w.marker_graph(), "left": "new left", "right": "new right"}},
                                     note="Edit markers", sync=False)
                w.commit_info_events([{"type": "moved", "start": 3, "end": 3}, {"type": "new", "start": 2, "end": 2}],
                                     edited_indices=(0, 1), note="Edit events")
                events = w.compact_session_events()
                events[1]["type"] = "changed again"
                w.commit_info_events(events, edited_indices=(1,), note="Edit event again")
                w.restore_project_fields({"camera_anchor_keyframes": {"1": [[11, 11], [22, 22]]}}, reason="Edit anchors")
                w.history_pending_btn.click()
                dialog = w._pending_changes_dialog
                table = dialog.findChild(QTableWidget)
                picker = dialog.findChild(QComboBox)
                restore = next(button for button in dialog.findChildren(QPushButton)
                               if button.text() == "Restore saved value")

                def restore_item(label):
                    for row in range(table.rowCount()):
                        table.setCurrentCell(row, 0)
                        for index in range(picker.count()):
                            if label in picker.itemText(index):
                                picker.setCurrentIndex(index)
                                restore.click()
                                return
                    self.fail(f"Missing pending entry: {label}")

                restore_item("left: ")
                self.assertEqual(w.marker_graph()["left"], "first")
                self.assertEqual(w.marker_graph()["right"], "new right")
                restore_item("changed again · 3–3")
                self.assertEqual(w.compact_session_events(), [{"type": "a", "start": 1, "end": 1},
                                                              {"type": "new", "start": 2, "end": 2}])
                restore_item("Frame 1 · Anchor 1")
                self.assertEqual(w.camera_motion_keyframes[1], [(10, 10), (22, 22)])
                self.assertTrue(w.session.dirty)
                restore_item("right: ")
                restore_item("new · 2–2")
                restore_item("Frame 1 · Anchor 2")
                self.assertFalse(w.session.dirty)
                self.assertEqual(table.rowCount(), 0)

    def test_pending_undo_to_selection_confirm_and_redo(self):
        from test_settings_roundtrip import SettingsRoundtripTests
        SettingsRoundtripTests.setUpClass()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "sample.sqlite"
            with ResultStore(path) as store:
                store.save(rows())
            with SettingsRoundtripTests().window(root / "settings.ini") as w, \
                    patch.object(w, "show_frame"), patch.object(w, "schedule_overlay_snapshot_rebuild"), \
                    patch.object(w, "schedule_recovery_snapshot"), patch("ui.operations.file.QMessageBox.critical") as failed:
                w.load_annotation(path, metadata_override={}, auto_open_video=False)
                failed.assert_not_called()
                w.session.add_command(EditCommand("delete", {"track_id": 1, "ranges": [(2, 2)]}))
                w.commit_info_points({"review_notes": "newer edit"}, note="Edit notes", sync=False)
                w.history_pending_btn.click()
                dialog = w._pending_changes_dialog
                buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
                table = dialog.findChild(QTableWidget)
                table.setCurrentCell(1, 0)
                self.assertEqual(table.item(1, 1).text(), "delete")
                with patch("ui.data.history.QMessageBox.question", return_value=QMessageBox.StandardButton.No) as question:
                    buttons["Undo to selection"].click()
                    self.assertIn("Undo 2 steps", question.call_args.args[2])
                    self.assertTrue(w.session.dirty)
                with patch("ui.data.history.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
                    buttons["Undo to selection"].click()
                self.assertFalse(w.session.dirty)
                self.assertEqual(table.rowCount(), 0)
                self.assertEqual(len(w.session.working_df), len(rows()))
                buttons["Redo"].click()
                self.assertEqual(table.item(0, 1).text(), "delete")
                buttons["Undo"].click()
                self.assertFalse(w.session.dirty)

    def test_save_clears_only_the_snapshot_written(self):
        from threading import Event
        from test_settings_roundtrip import SettingsRoundtripTests
        SettingsRoundtripTests.setUpClass()
        started, release = Event(), Event()
        save = V5AnnotationSession.save_edited_as

        def pause_write(snapshot, *args, **kwargs):
            started.set()
            release.wait(5)
            return save(snapshot, *args, **kwargs)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "sample.sqlite"
            with ResultStore(path) as store:
                store.save(rows())
            with SettingsRoundtripTests().window(root / "settings.ini") as w, \
                    patch.object(w, "show_frame"), patch.object(w, "schedule_overlay_snapshot_rebuild"), \
                    patch.object(w, "schedule_recovery_snapshot"), patch.object(w, "prompt_update_boutlist_fields"), \
                    patch.object(V5AnnotationSession, "save_edited_as", new=pause_write), \
                    patch("ui.operations.file.QMessageBox.information"), \
                    patch("ui.operations.file.QMessageBox.critical") as failed:
                w.verify_before_save_check.setChecked(False)
                w.load_annotation(path, metadata_override={}, auto_open_video=False)
                self.assertTrue(w.commit_info_points({"review_notes": "saved"}, note="Set notes", sync=False))
                try:
                    w.save_current_annotations()
                    deadline = time.monotonic() + 5
                    while (not started.is_set() or w.annotation_save_snapshot_pending) and time.monotonic() < deadline:
                        QTest.qWait(10)
                    self.assertTrue(started.is_set())
                    self.assertTrue(w.commit_info_points({"review_notes": "changed again"}, note="Set notes", sync=False))
                finally:
                    release.set()
                    deadline = time.monotonic() + 8
                    while w.annotation_save_thread is not None and time.monotonic() < deadline:
                        QTest.qWait(10)
                failed.assert_not_called()
                self.assertEqual(metadata(path)["info_points"]["review_notes"], "saved")
                self.assertEqual(w.pending_project_changes()[2]["review_notes"], ("saved", "changed again"))
                self.assertTrue(w.session.dirty)
                self.assertTrue(w._undo_once())
                self.assertFalse(w.session.dirty)
