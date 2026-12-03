from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from core.annotation_store import ResultStore, load_annotations
from core.reviewer_core import EditCommand, V5AnnotationSession
from rendering.overlay_data_store import deterministic_track_rgb
from rendering.reviewer_render import track_color
from test_annotation_store import rows
import test_settings_roundtrip as window_support
from ui.window import MainWindow


class AnnotationOnlyTests(unittest.TestCase):
    def test_first_change_position_displays_and_replays(self):
        window_support.SettingsRoundtripTests.setUpClass()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'empty.sqlite'
            with ResultStore(project) as store:
                store.save(rows().iloc[:0], metadata_values={
                    'info_video': {'width': 320, 'height': 180, 'total_frames': 30},
                })
            with patch('test_settings_roundtrip.MainWindow', side_effect=lambda: MainWindow(raster_only=True)), \
                    window_support.SettingsRoundtripTests().window(root / 'settings.ini') as window, \
                    patch.object(window, 'schedule_recovery_snapshot'), \
                    patch.object(window, 'edit_confirmation_required', return_value=False), \
                    patch('ui.operations.edit.QMessageBox.critical') as failed:
                window.load_annotation(project, metadata_override={}, auto_open_video=False)
                window.change_continuous_check.setChecked(False)
                window.id_edit.setText('0')
                window.set_box_fields_from_box(dict(x=80, y=40, w=20, h=16))
                self.assertTrue(window.command_update_box(['x', 'y', 'w', 'h']))
                failed.assert_not_called()
                self.assertEqual(window.session.track_frames(0), [1])
                self.assertEqual(window.frame_table.rowCount(), 1)
                self.assertEqual([item['track_id'] for item in window.canvas.overlay_items], [0])
                window.tabs.setCurrentWidget(window.ids_table_widget)
                self.assertTrue(any(0 in table._ids_items_by_track for table in window.ids_tables.values()))
                window.tabs.setCurrentWidget(window.track_table_widget)
                self.assertEqual(window.active_track_id, 0)
                selected_row, = window._track_table_frame_items[1]
                self.assertEqual(selected_row.data(Qt.ItemDataRole.UserRole + 1), 0)
                window.session.undo()
                self.assertTrue(window.session.working_df.empty)
                window.session.redo()
                self.assertEqual(window.session.track_frames(0), [1])

    def test_track_zero_uses_same_color_in_renderers(self):
        self.assertEqual(track_color(0)[::-1], deterministic_track_rgb(0))
        self.assertEqual(track_color(-1)[::-1], deterministic_track_rgb(-1))

    def test_first_change_position_from_video_only(self):
        window_support.SettingsRoundtripTests.setUpClass()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            video = root / 'empty.avi'
            writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 25, (160, 120))
            self.assertTrue(writer.isOpened())
            try:
                for _ in range(8):
                    writer.write(np.zeros((120, 160, 3), np.uint8))
            finally:
                writer.release()
            for entered_id, expected_id in (('', 1), ('0', 0)):
                for continuous in (False, True):
                    with self.subTest(entered_id=entered_id, continuous=continuous), \
                            patch('test_settings_roundtrip.MainWindow', side_effect=lambda: MainWindow(raster_only=True)), \
                            patch.object(MainWindow, 'schedule_recovery_snapshot'), \
                            window_support.SettingsRoundtripTests().window(root / 'settings.ini') as window:
                        window.load_video(video, auto_open_csv=False)
                        deadline = time.monotonic() + 8
                        while (window.video_index_pending() or window.exact_paused_pending_frame is not None
                               or 1 not in window.frame_cache) and time.monotonic() < deadline:
                            QTest.qWait(10)
                        self.assertFalse(window.video_index_pending())
                        self.assertIsNone(window.session.annotation_path)
                        self.assertTrue(window.session.working_df.empty)
                        window.tabs.setCurrentWidget(window.current_frame_splitter)
                        window.change_continuous_check.setChecked(continuous)
                        window.change_mode_combo.setCurrentIndex(window.change_mode_combo.findData('xywh'))
                        window.id_edit.setText(entered_id)
                        window.apply_change_btn.click()
                        window.set_box_fields_from_box(dict(x=80, y=40, w=20, h=16))
                        window.apply_change_btn.click()

                        self.assertEqual(window.session.track_frames(expected_id), [1])
                        self.assertEqual(window.frame_table.rowCount(), 1)
                        self.assertEqual([item['track_id'] for item in window.canvas.overlay_items], [expected_id])
                        window.tabs.setCurrentWidget(window.ids_table_widget)
                        self.assertTrue(any(expected_id in table._ids_items_by_track for table in window.ids_tables.values()))
                        window.tabs.setCurrentWidget(window.track_table_widget)
                        self.assertEqual(window.active_track_id, expected_id)
                        selected_row, = window._track_table_frame_items[1]
                        self.assertEqual(selected_row.data(Qt.ItemDataRole.UserRole + 1), expected_id)

    def test_first_change_position_without_an_annotation_file(self):
        session = V5AnnotationSession()
        session.set_video_info('video.mp4', fps=25, total_frames=30, width=320, height=180)
        session.add_command(EditCommand('change_position', {'commands': [{
            'op': 'add',
            'params': {'track_id': 1, 'ranges': [(5, 5)], 'box': dict(x=80, y=40, w=20, h=16)},
        }]}))
        self.assertEqual(session.track_frames(1), [5])

    def test_open_pick_edit_and_save_without_video(self):
        window_support.SettingsRoundtripTests.setUpClass()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'boxes.sqlite'
            unknown = root / 'legacy.csv'
            boxes = rows()
            boxes['frame'] += 9
            with ResultStore(project) as store:
                store.save(boxes, metadata_values={'info_video': {'width': 320, 'height': 180, 'total_frames': 30}})
            boxes.to_csv(unknown, index=False)
            with patch('test_settings_roundtrip.MainWindow', side_effect=lambda: MainWindow(raster_only=True)), \
                    window_support.SettingsRoundtripTests().window(root / 'settings.ini') as window, \
                    patch.object(window, 'schedule_recovery_snapshot'), \
                    patch.object(window, 'prompt_update_boutlist_fields'), \
                    patch('ui.operations.file.QMessageBox.critical') as failed, \
                    patch('ui.operations.file.QMessageBox.information') as saved:
                window.verify_before_save_check.setChecked(False)
                window.show()
                window.load_annotation(project, metadata_override={}, auto_open_video=False)
                failed.assert_not_called()
                self.assertIsNone(window.session.video_path)
                self.assertIsNone(window.canvas._image)
                self.assertEqual(window.canvas.annotation_source_size, (320, 180))
                self.assertEqual(window.current_frame, 10)
                self.assertEqual(window.canvas.overlay_frame_id, 10)
                pos = window.canvas.video_to_widget_float(11, 20)
                QTest.mouseClick(window.canvas, Qt.MouseButton.LeftButton, pos=pos)
                self.assertEqual(window.active_track_id, 1)
                window.seek_frame(11)
                self.assertEqual(window.canvas.overlay_frame_id, 11)
                command = EditCommand('update_box', {'track_id': 1, 'ranges': [(11, 11)], 'box': {'x': 75}})
                self.assertTrue(window.confirm_and_apply(command, confirm=False))
                window.save_current_annotations()
                deadline = time.monotonic() + 12
                while not saved.called and time.monotonic() < deadline:
                    QTest.qWait(10)
                failed.assert_not_called()
                saved.assert_called_once()
                result, meta = load_annotations(project)
                self.assertEqual(result.loc[result['frame'].eq(11), 'x'].iloc[0], 75)
                self.assertEqual(meta['info_video']['width'], 320)
                self.assertEqual(meta['info_video']['height'], 180)

                window.load_annotation(unknown, metadata_override={}, auto_open_video=False)
                failed.assert_not_called()
                self.assertEqual(window.current_frame, 10)
                self.assertEqual(window.canvas.overlay_frame_id, 10)
                self.assertIsNone(window.canvas.annotation_source_size)
                self.assertIsNotNone(window.canvas.picture_size)
                self.assertEqual((window.session.width, window.session.height), (0, 0))
                window.close_current_annotation()
                self.assertIsNone(window.canvas.picture_size)
