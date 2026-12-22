import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QTextEdit
from core.reviewer_core import EditCommand
from app.constants import REVIEWER_METADATA_COLUMN
from ui.info import set_info_text
from ui.tables import configure_table_headers
import test_settings_roundtrip as window_support


class SidebarRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        context = window_support.SettingsRoundtripTests.window(self, Path(folder.name)/"settings.ini")
        self.window = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        window = self.window
        window.session.base_df = pd.DataFrame([
            dict(frame=frame, track_id=track, **{"class": name}, detected=1,
                 confidence=95., x=float(frame), y=20., w=6., h=8.,
                 _review_uid=uid)
            for frame, track, name, uid in ((1, 1, "bee", "a"), (3, 1, "bee", "b"),
                                           (3, 1, "bee", "c"), (2, 2, "hornet", "d"))
        ])
        window.session.rebuild()
        window.session.total_frames = 5
        window.refresh_bounds()
        window.selected_track_ids = {1}
        window.active_track_id = 1
        window.current_frame = 1

    def items_at(self, frame):
        table = self.window.track_table
        return [table.item(row, 0) for row in range(table.rowCount())
                if table.item(row, 0) is not None and
                table.item(row, 0).data(Qt.ItemDataRole.UserRole + 2) == frame]

    def column(self, table, name):
        return next(col for col in range(table.columnCount())
                    if table.horizontalHeaderItem(col).text() == name)

    def test_equal_information_text_preserves_document_and_selection(self):
        widget = QTextEdit()
        set_info_text(widget, "unchanged information")
        cursor = widget.textCursor()
        cursor.setPosition(2)
        cursor.setPosition(8, cursor.MoveMode.KeepAnchor)
        widget.setTextCursor(cursor)
        revision = widget.document().revision()
        set_info_text(widget, "unchanged information")
        self.assertEqual(widget.document().revision(), revision)
        self.assertEqual(widget.textCursor().selectedText(), "change")
        widget.clear()
        set_info_text(widget, "unchanged information")
        self.assertEqual(widget.toPlainText(), "unchanged information")

    def test_information_reuses_summary_but_reads_live_row_values(self):
        window = self.window
        window.update_selected_info()
        revision = window.id_info.document().revision()
        window.update_selected_info()
        self.assertEqual(window.id_info.document().revision(), revision)
        index = window.session.uid_index["a"]
        window.session.working_df.at[index, "x"] = 99.
        window.update_selected_info()
        self.assertIn("x: 99.0", window.row_detail.toPlainText())
        self.assertEqual(window.x_edit.text(), "99")

    def test_ids_table_skips_unchanged_data_and_updates_selection_and_class(self):
        window = self.window
        window.update_ids_table()
        item = window.ids_tables["bee"].item(0, 0)
        with patch.object(window, "populate_ids_section", side_effect=AssertionError("rebuilt IDs")):
            window.current_frame = 3
            window.update_ids_table()
        self.assertIs(window.ids_tables["bee"].item(0, 0), item)
        window.selected_track_ids = {2}
        window.update_ids_table()
        selected = window.ids_tables["hornet"].selectionModel().selectedRows()
        self.assertEqual(len(selected), 1)
        window.session.add_command(EditCommand("class", {"track_id": 1, "ranges": [(1, 3)], "class": "hornet"}))
        window.update_ids_table()
        self.assertEqual(window.ids_tables["bee"].rowCount(), 0)
        self.assertEqual(window.ids_tables["hornet"].rowCount(), 2)
        window.session.undo()
        window.update_ids_table()
        self.assertEqual(window.ids_tables["bee"].rowCount(), 1)

    def test_all_ids_cache_returns_copy_and_invalidates_identity_edits(self):
        window = self.window
        self.assertEqual(window.all_track_ids(), {1, 2})
        with patch("ui.data.display.pd.to_numeric", side_effect=AssertionError("rescanned IDs")):
            window.all_track_ids().clear()
            self.assertEqual(window.all_track_ids(), {1, 2})
        window.session.add_command(EditCommand("set_id", {"track_id": 2, "new_id": 7, "ranges": [(2, 2)]}))
        self.assertEqual(window.all_track_ids(), {1, 7})

    def test_selected_table_keeps_items_and_updates_focus_gap_and_duplicates(self):
        window = self.window
        window.update_track_table()
        first = self.items_at(1)[0]
        self.assertTrue(first.font().bold())
        with patch.object(window.session, "track_rows", side_effect=AssertionError("rebuilt track table")):
            window.current_frame = 2
            window.update_track_table()
            self.assertFalse(first.font().bold())
            gap = next(item for item, seg in window._track_table_gap_items if seg["start"] == 2)
            self.assertTrue(gap.font().bold())
            self.assertEqual(gap.background().color().getRgb()[:3], (180, 0, 0))
            window.current_frame = 3
            window.update_track_table()
        self.assertIs(self.items_at(1)[0], first)
        self.assertFalse(gap.font().bold())
        self.assertEqual(gap.background().color().getRgb()[:3], (220, 30, 30))
        self.assertEqual(len(window.track_table.selectionModel().selectedRows()), 2)
        self.assertEqual({item.data(Qt.ItemDataRole.UserRole) for item in self.items_at(3)}, {"b", "c"})

    def test_selected_table_cache_handles_sorting_and_identity_switch(self):
        window = self.window
        window.update_track_table()
        table = window.track_table
        table.sortItems(self.column(table, "frame"), Qt.SortOrder.DescendingOrder)
        window.current_frame = 3
        window.update_track_table()
        selected = table.selectionModel().selectedRows()
        self.assertEqual({table.item(row.row(), 0).data(Qt.ItemDataRole.UserRole) for row in selected}, {"b", "c"})
        window.active_track_id = 2
        window.current_frame = 2
        window.update_track_table()
        self.assertEqual(self.items_at(2)[0].data(Qt.ItemDataRole.UserRole), "d")
        window.active_track_id = None
        window.active_manual_track_name = ""
        window.update_track_table()
        self.assertEqual(table.rowCount(), 0)
        window.active_track_id = 1
        window.update_track_table()
        self.assertEqual(len(self.items_at(3)), 2)

    def test_selected_table_rebuilds_after_commands_and_main_history_undo(self):
        window = self.window
        window.update_track_table()
        window.session.add_command(EditCommand("class", {"track_id": 1, "ranges": [(1, 3)], "class": "hornet"}))
        window.update_track_table()
        table = window.track_table
        self.assertEqual(table.item(self.items_at(1)[0].row(), self.column(table, "class")).text(), "hornet")
        window.session.undo()
        window.update_track_table()
        self.assertEqual(table.item(self.items_at(1)[0].row(), self.column(table, "class")).text(), "bee")

    def test_selected_table_refreshes_direct_continuous_undo_values(self):
        window = self.window
        window._continuous_steps.append({})
        window.update_track_table()
        window.session.working_df.at[window.session.uid_index["a"], "x"] = 42.
        window._continuous_redo_steps.append(window._continuous_steps.pop())
        window.update_track_table()
        table = window.track_table
        self.assertEqual(table.item(self.items_at(1)[0].row(), self.column(table, "x")).text(), "42.0")
        window._continuous_redo_steps.clear()

    def test_selected_table_refreshes_compact_metadata_after_saving(self):
        window = self.window
        window.sync_compact_session_metadata_for_save()
        window.sync_camera_motion_columns_for_save()
        window.update_track_table()
        window.session.working_hive_x_px = 42
        window.session.working_hive_y_px = 19
        window.sync_compact_session_metadata_for_save()
        window.update_track_table()
        table = window.track_table
        column = self.column(table, REVIEWER_METADATA_COLUMN)
        self.assertIn('"hive_x_px":42', table.item(self.items_at(1)[0].row(), column).text())
        self.assertIn('"hive_y_px":19', table.item(self.items_at(1)[0].row(), column).text())
        with patch.object(window, "camera_save_payload", return_value={"keyframes_text": "camera changed"}):
            window.sync_camera_motion_columns_for_save()
        window.update_track_table()
        self.assertEqual(table.item(self.items_at(1)[0].row(), self.column(table, "camera_anchor_keyframes")).text(), "camera changed")

    def test_populate_current_frame_preserves_values_roles_sort_and_selection(self):
        window = self.window
        frame = window.session.working_df[window.session.working_df["_review_uid"].isin(["a", "d"])].copy()
        frame["path"] = [r"..\folder\file.sqlite", ""]
        frame["nullable"] = [None, 3.5]
        window.active_uid = "a"
        window.frame_sort_section = list(col for col in frame.columns if not str(col).startswith("_")).index("frame")
        window.frame_sort_order = Qt.SortOrder.DescendingOrder
        window.populate_table(window.frame_table, frame, selected_by_track=True)
        table = window.frame_table
        for r in range(table.rowCount()):
            uid = table.item(r, 0).data(Qt.ItemDataRole.UserRole)
            row = frame[frame["_review_uid"].eq(uid)].iloc[0]
            for c in range(table.columnCount()):
                column = table.horizontalHeaderItem(c).text()
                self.assertEqual(table.item(r, c).text(), "" if pd.isna(row[column]) else str(row[column]))
                self.assertEqual(table.item(r, c).data(Qt.ItemDataRole.UserRole + 1), int(row["track_id"]))
                self.assertEqual(table.item(r, c).data(Qt.ItemDataRole.UserRole + 2), int(row["frame"]))
        self.assertEqual(table.item(0, 0).data(Qt.ItemDataRole.UserRole), "d")
        selected = table.selectionModel().selectedRows()
        self.assertEqual([table.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole) for idx in selected], ["a"])
        configure_table_headers(table)
        with patch.object(table, "setStyleSheet", side_effect=AssertionError("restyled table")):
            configure_table_headers(table)


if __name__ == "__main__":
    unittest.main()
