import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from tracking.tracking_models import TrackingBuffer
import test_settings_roundtrip


class TrailHoverCacheTests(unittest.TestCase):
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
            dict(frame=f, track_id=tid, x=f*15, y=tid*30, w=5, h=5, **{'class': 'bee'})
            for tid in (1, 2) for f in range(1, 11)
        ])
        w.session.rebuild()
        w.current_frame = 5
        w.active_track_id = 1
        w.selected_track_ids = {1}
        w.canvas.resize(900, 500)
        w.canvas.set_image(QImage(200, 100, QImage.Format.Format_RGB32))
        w.trail_before_check.setChecked(True)
        w.trail_after_check.setChecked(True)
        w.before_trail_simple_check.setChecked(False)
        w.after_trail_simple_check.setChecked(False)
        w.pick_trail_check.setChecked(True)
        w.pick_all_check.setChecked(True)

    def nearest(self, frame=4, track_id=1, x=None):
        pos = self.w.tracking_input.point(frame*15 if x is None else x, track_id*30)
        return self.w.tracking_input.nearest_trail_point(pos, modifiers=Qt.KeyboardModifier.NoModifier)

    def test_repeated_hover_reuses_visible_and_screen_points(self):
        interaction = self.w.tracking_input
        self.assertEqual(self.nearest()[:2], (1, 4))
        visible, screen = interaction.pick_visible_points, interaction.pick_screen_points
        rect = self.w.canvas._draw_rect
        self.assertEqual(self.nearest(6)[:2], (1, 6))
        self.assertIs(interaction.pick_visible_points, visible)
        self.assertIs(interaction.pick_screen_points, screen)
        self.assertIs(self.w.canvas._draw_rect, rect)
        self.assertIsNone(interaction.nearest_trail_point(QPoint(-100, -100), modifiers=Qt.KeyboardModifier.NoModifier))
        self.assertIsNone(interaction.nearest_trail_point(QPoint(0, 0), modifiers=Qt.KeyboardModifier.ControlModifier))

    def test_visible_points_follow_direction_frame_bounds_and_selection(self):
        w, interaction = self.w, self.w.tracking_input
        w.selected_track_ids.clear()
        w.persistent_before_trail_ids = {1}
        w.persistent_after_trail_ids = {2}
        first = interaction.pickable_trail_points()
        self.assertTrue(all(first[first[:, 0] == 1, 1] <= 5))
        w.persistent_before_trail_ids, w.persistent_after_trail_ids = {2}, {1}
        points = interaction.pickable_trail_points()
        self.assertTrue(all(points[points[:, 0] == 1, 1] >= 5))
        self.assertIsNot(points, first)
        w.current_frame = 7
        points = interaction.pickable_trail_points()
        self.assertTrue(all(points[points[:, 0] == 1, 1] >= 7))
        w.pick_all_check.setChecked(False)
        w.pick_before_edit.setValue(1)
        w.pick_after_edit.setValue(2)
        points = interaction.pickable_trail_points()
        self.assertEqual(set(points[:, 1]), {6, 7, 8, 9})
        w.trail_after_check.setChecked(False)
        self.assertEqual(set(interaction.pickable_trail_points()[:, 0]), {2})
        w.before_trail_simple_check.setChecked(True)
        self.assertEqual(set(interaction.pickable_trail_points()[:, 1]), {6, 7, 8, 9})
        w.pick_all_check.setChecked(True)
        self.assertEqual(len(interaction.pickable_trail_points()), 10)
        w.persistent_before_trail_ids.clear()
        self.assertEqual(len(interaction.pickable_trail_points()), 0)

    def test_annotation_and_tracking_edits_refresh_both_caches(self):
        w, interaction = self.w, self.w.tracking_input
        self.assertEqual(self.nearest()[:2], (1, 4))
        screen = interaction.pick_screen_points
        w.session.base_df.loc[(w.session.base_df.track_id == 1) & (w.session.base_df.frame == 4), 'x'] = 65
        w.session.rebuild()
        w._annotation_revision += 1
        self.assertEqual(self.nearest(x=65)[:2], (1, 4))
        self.assertIsNot(interaction.pick_screen_points, screen)
        ctrl = w.tracking_controller
        ctrl.buffer = TrackingBuffer(w.session, 1, 'bee', 'manual')
        try:
            self.assertEqual(self.nearest(x=65)[:2], (1, 4))
            screen = interaction.pick_screen_points
            ctrl.buffer.put(4, dict(x=70, y=30, w=5, h=5), 'manual_box')
            self.assertEqual(self.nearest(x=70)[:2], (1, 4))
            self.assertIsNot(interaction.pick_screen_points, screen)
        finally:
            ctrl.buffer = None

    def test_equal_distance_uses_current_frame_and_skips_nonfinite_points(self):
        w, interaction = self.w, self.w.tracking_input
        rows = w.session.base_df
        rows['x'] = rows['x'].astype(float)
        rows.loc[(rows.track_id == 1) & rows.frame.isin([4, 6]), 'x'] = 60
        rows.loc[(rows.track_id == 1) & (rows.frame == 7), 'x'] = np.inf
        w.session.rebuild()
        w._annotation_revision += 1
        w.current_frame = 4
        self.assertEqual(self.nearest(x=60)[:2], (1, 4))
        self.assertTrue(np.isfinite(interaction.pickable_trail_points()).all())
        w.current_frame = 6
        self.assertEqual(self.nearest(x=60)[:2], (1, 6))

    def test_projection_follows_viewport_image_and_camera_transform(self):
        canvas, interaction = self.w.canvas, self.w.tracking_input
        matrix = np.array([[1.05, .1, 20], [.05, 1., 5], [.0005, .0002, 1.]])
        operations = [
            lambda: canvas.zoom_at(1.2, QPoint(300, 200)),
            lambda: setattr(canvas, 'pan', canvas.pan + QPoint(20, -10)),
            lambda: canvas.resize(1000, 700),
            lambda: canvas.set_image(QImage(400, 200, QImage.Format.Format_RGB32)),
            lambda: canvas.set_video_dimensions(600, 300),
            lambda: canvas.set_frame_bgr(np.zeros((100, 200, 3), dtype=np.uint8), output_size=(400, 250), source_to_output=matrix),
            lambda: canvas.set_coordinate_transform(matrix),
            lambda: canvas.set_coordinate_transform(None),
            lambda: canvas.reset_view(),
        ]
        self.assertEqual(self.nearest()[:2], (1, 4))
        for operation in operations:
            with self.subTest(operation=operation):
                screen = interaction.pick_screen_points
                operation()
                self.assertEqual(self.nearest()[:2], (1, 4))
                self.assertIsNot(interaction.pick_screen_points, screen)
                points, transform = interaction.pick_visible_points, interaction.source_transform()
                homogeneous = np.column_stack((points[:, 2:4], np.ones(len(points)))) @ transform.T
                np.testing.assert_allclose(interaction.pick_screen_points, homogeneous[:, :2]/homogeneous[:, 2, None])
                rect = canvas._draw_rect
                canvas.video_to_widget_float(90, 30)
                self.assertIs(canvas._draw_rect, rect)
        canvas._image = None
        canvas._update_rects()
        self.assertTrue(canvas._draw_rect.isEmpty())
        canvas.set_video_dimensions(200, 100)
        self.assertEqual(self.nearest()[:2], (1, 4))


if __name__ == '__main__':
    unittest.main()
