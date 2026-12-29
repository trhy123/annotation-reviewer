import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np
import pandas as pd
from PySide6.QtWidgets import QApplication

from tracking.tracking_matcher import match_template, search_region, transformed_template
from tracking.tracking_engine import TrackingEngine
from tracking.tracking_models import TrackingBuffer, TrackingSettings
from tracking.tracking_worker import TrackingWorker
from core.reviewer_core import V5AnnotationSession
from ui.window import MainWindow


def pattern():
    rng = np.random.default_rng(43)
    return cv2.GaussianBlur(rng.integers(0, 256, (24, 32, 3), dtype=np.uint8), (3, 3), .8)


def scene(template, angle=0., scale=1., center=(90., 70.)):
    """Independent full-frame rendering, without matcher transform helpers."""
    h, w = template.shape[:2]
    a, b = np.cos(np.deg2rad(angle))*scale, np.sin(np.deg2rad(angle))*scale
    cx, cy = (w-1)/2, (h-1)/2
    x, y = center
    matrix = np.array([[a, b, x-.5-a*cx-b*cy], [-b, a, y-.5+b*cx-a*cy]])
    image = cv2.warpAffine(template, matrix, (180, 140)).astype(float)
    mask = cv2.warpAffine(np.ones((h, w), np.float32), matrix, (180, 140))
    return np.clip(image + 35*(1-mask[:, :, None]), 0, 255).astype(np.uint8)


class PoseMatcherTests(unittest.TestCase):
    def setUp(self):
        self.template = pattern()
        self.box = dict(x=90., y=70., w=32., h=24.)

    def test_disabled_pose_uses_original_matcher(self):
        with patch("tracking.tracking_matcher.match_pose", side_effect=AssertionError("pose bank should be off")):
            result = match_template(scene(self.template), self.template, (90, 70), TrackingSettings())
        self.assertGreater(result.best_score, .72)
        self.assertIsNone(result.width)

    def test_rotation_only(self):
        for angle in (-30, 30):
            with self.subTest(angle=angle):
                result = match_template(scene(self.template, angle), self.template, (90, 70), TrackingSettings(rotation_range=30))
                self.assertAlmostEqual(result.rotation, angle, delta=5)
                self.assertEqual(result.scale, 1.)
                self.assertGreater(result.best_score, .72)
                self.assertAlmostEqual(result.x, 90, delta=1)
                self.assertAlmostEqual(result.y, 70, delta=1)

    def test_scale_only(self):
        for scale in (.8, 1.2):
            with self.subTest(scale=scale):
                result = match_template(scene(self.template, scale=scale), self.template, (90, 70), TrackingSettings(scale_range=.2))
                self.assertAlmostEqual(result.scale, scale, delta=.06)
                self.assertEqual(result.rotation, 0.)
                self.assertGreater(result.best_score, .72)

    def test_single_template_pose_workers_preserve_the_match(self):
        from concurrent.futures import ThreadPoolExecutor
        image = scene(self.template, 30, 1.2)
        settings = TrackingSettings(rotation_range=30, scale_range=.2)
        serial = match_template(image, self.template, (90, 70), settings)
        with ThreadPoolExecutor(max_workers=4) as executor:
            parallel = match_template(image, self.template, (90, 70), settings, executor=executor)
        self.assertEqual((serial.x, serial.y, serial.rotation, serial.scale),
                         (parallel.x, parallel.y, parallel.rotation, parallel.scale))
        self.assertAlmostEqual(serial.best_score, parallel.best_score, places=6)
        self.assertAlmostEqual(serial.margin, parallel.margin, places=6)

    def test_shared_search_matches_independent_templates_with_and_without_pose(self):
        from concurrent.futures import ThreadPoolExecutor
        from tracking.tracking_matcher import features, match_templates

        image = scene(self.template)
        center = (90, 70)
        templates = (self.template, cv2.flip(self.template, 1), np.zeros_like(self.template))
        with ThreadPoolExecutor(max_workers=4) as executor:
            for rotation in (0, 30):
                settings = TrackingSettings(rotation_range=rotation, candidate_strategy='Multi-channel')
                expected = [match_template(image, sample, center, settings) for sample in templates]
                with patch('tracking.tracking_matcher.features', wraps=features) as extract:
                    actual = match_templates(image, templates, center, settings, executor=executor)
                self.assertEqual(sum(call.args[0].shape[:2] == (90, 90) for call in extract.call_args_list), 1)
                for want, got in zip(expected, actual):
                    if want is None:
                        self.assertIsNone(got)
                    else:
                        self.assertEqual((got.x, got.y, got.rotation, got.scale),
                                         (want.x, want.y, want.rotation, want.scale))
                        self.assertAlmostEqual(got.best_score, want.best_score, places=6)
                        self.assertAlmostEqual(got.second_score, want.second_score, places=6)

    def test_combined_rotation_and_scale(self):
        result = match_template(scene(self.template, 30, 1.2), self.template, (90, 70),
                                TrackingSettings(rotation_range=30, scale_range=.2))
        self.assertGreater(result.best_score, .8)
        self.assertGreater(result.margin, .1)
        self.assertAlmostEqual(result.rotation, 30, delta=5)
        self.assertAlmostEqual(result.scale, 1.2, delta=.06)
        self.assertEqual((result.width, result.height), (48, 45))

    def test_wide_range_and_intermediate_angle(self):
        result = match_template(scene(self.template, 75, 1.125), self.template, (90, 70),
                                TrackingSettings(rotation_range=180, scale_range=.5))
        self.assertAlmostEqual(result.rotation, 75, delta=5)
        self.assertAlmostEqual(result.scale, 1.125, delta=.06)
        self.assertGreater(result.best_score, .72)

    def test_same_target_pose_variants_do_not_destroy_margin(self):
        result = match_template(scene(self.template), self.template, (90, 70),
                                TrackingSettings(rotation_range=30, scale_range=.2))
        self.assertGreater(result.margin, .4)
        self.assertEqual((result.rotation, result.scale), (0., 1.))

    def test_two_rotated_targets_fail_margin(self):
        image = np.maximum(scene(self.template, 30, 1.2, (55, 70)), scene(self.template, 30, 1.2, (125, 70)))
        result = match_template(image, self.template, (90, 70),
                                TrackingSettings(rotation_range=30, scale_range=.2, search_width=180))
        self.assertGreater(result.best_score, .75)
        self.assertLess(result.margin, .06)

    def test_padding_mask_and_flat_evidence(self):
        target, mask = transformed_template(self.template, 30, 1.2)
        self.assertEqual(mask[0, 0], 0)
        self.assertEqual(mask[-1, -1], 0)
        self.assertGreater(np.count_nonzero(mask), 100)
        settings = TrackingSettings(rotation_range=30, scale_range=.2)
        self.assertIsNone(match_template(scene(self.template), np.zeros_like(self.template), (90, 70), settings))
        result = match_template(np.zeros((140, 180, 3), np.uint8), self.template, (90, 70), settings)
        self.assertTrue(np.isfinite([result.best_score, result.second_score, result.margin]).all())
        self.assertLess(result.best_score, settings.threshold)
        self.assertIsNone(match_template(np.zeros((8, 8, 3), np.uint8), self.template, (4, 4), settings))

    def test_pose_search_respects_visual_roi_instead_of_expanding_it(self):
        image = scene(self.template, scale=.8)
        self.assertIsNone(match_template(image, self.template, (90, 70),
                         TrackingSettings(scale_range=.2, search_width=16, search_height=16)))
        result = match_template(image, self.template, (90, 70),
                                TrackingSettings(scale_range=.2, search_width=28, search_height=22))
        self.assertIsNotNone(result)
        self.assertLessEqual(result.width, 28)
        self.assertLessEqual(result.height, 22)
        self.assertAlmostEqual(result.scale, .8, delta=.06)

    def test_rotated_search_ranks_only_footprints_inside_the_region(self):
        # The second identical target lies in the enclosing crop, outside the
        # rotated rectangle. It must not lower the accepted target's margin.
        center = (90., 70.)
        angle = 40.
        c, s = np.cos(np.deg2rad(angle)), np.sin(np.deg2rad(angle))
        expected = (center[0] - 32*c, center[1] + 32*s)
        outside = (center[0] + 14*c + 31*s, center[1] - 14*s + 31*c)
        image = np.maximum(scene(self.template, angle, center=expected),
                           scene(self.template, angle, center=outside))
        settings = TrackingSettings(
            rotation_range=40, search_rotation=angle, search_width=124, search_height=42,
            candidate_strategy="Multi-channel",
        )
        result = match_template(image, self.template, center, settings)
        self.assertGreater(result.best_score, .8)
        self.assertGreater(result.margin, .15)
        self.assertAlmostEqual(result.x, expected[0], delta=1.)
        self.assertAlmostEqual(result.y, expected[1], delta=1.)
        self.assertEqual(result.rotation, angle)

    def test_search_at_top_left_is_clipped_in_place(self):
        image = scene(self.template)
        crop, left, top = search_region(image, (4., 4.), 20, 12)
        self.assertEqual((left, top), (0, 0))
        np.testing.assert_array_equal(crop, image[:10, :14])
        self.assertIsNone(match_template(image, self.template, (90, 70),
                                         TrackingSettings(search_width=20, search_height=12)))

    def test_rotated_search_matches_visible_target_in_clipped_region(self):
        image = scene(self.template, -90, center=(13, 55))
        result = match_template(image, self.template, (8, 55), TrackingSettings(
            rotation_range=90, search_rotation=-90, search_width=95, search_height=40,
        ))
        self.assertGreater(result.best_score, .8)
        self.assertEqual((result.x, result.y, result.rotation), (13., 55., -90.))

    def test_evolution_stays_in_keyframe_coordinates_without_compounding_scale(self):
        settings = TrackingSettings(rotation_range=60, scale_range=.3, evolution=.35, tether=.1, threshold=.65)
        engine = TrackingEngine(scene(self.template), 1, self.box, settings)
        for frame, angle, scale in ((2, 20, 1.2), (3, 40, .9), (4, 40, .9)):
            box, result, stop = engine.step(scene(self.template, angle, scale), frame)
            self.assertIsNotNone(box)
            self.assertFalse(stop)
            self.assertEqual(engine.template.shape, self.template.shape)
            self.assertAlmostEqual(result.scale, scale, delta=.1)
            self.assertLess(box["w"], 52)
        self.assertLess(np.mean((engine.template.astype(float)-self.template)**2), 350)

    def test_rejection_keeps_pose_box_and_template_unchanged(self):
        settings = TrackingSettings(rotation_range=30, scale_range=.2, threshold=.9999)
        engine = TrackingEngine(scene(self.template), 1, self.box, settings)
        original, box = engine.template.copy(), dict(engine.box)
        accepted, result, stop = engine.step(scene(self.template, 30, 1.2), 2)
        self.assertIsNone(accepted)
        self.assertTrue(stop)
        self.assertEqual(engine.box, box)
        np.testing.assert_array_equal(engine.template, original)
        self.assertEqual(engine.predictor.frame, 1)

    def test_tether_and_new_keyframe_reset(self):
        settings = TrackingSettings(rotation_range=30, scale_range=.2, evolution=1., tether=1.)
        engine = TrackingEngine(scene(self.template), 1, self.box, settings)
        image = scene(self.template, 30, 1.2)
        box, result, _ = engine.step(image, 2)
        self.assertIsNotNone(box)
        np.testing.assert_array_equal(engine.template, engine.original)
        reset = TrackingEngine(image, 2, box, settings)
        _, result, _ = reset.step(image, 3)
        self.assertEqual((result.rotation, result.scale), (0., 1.))
        self.assertEqual(reset.template.shape[:2], (int(box["h"]), int(box["w"])))

    def test_pose_metadata_csv_and_undo_and_manual_correction(self):
        session = V5AnnotationSession()
        session.set_video_info("synthetic.avi", fps=25, total_frames=5, width=180, height=140)
        buffer = TrackingBuffer(session, 12345, "bee", "Auto")
        buffer.put(2, self.box, "template_track", match_rotation_deg=30., match_scale=1.2)
        session.add_command(buffer.command())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"pose.csv"
            session.working_df.to_csv(path, index=False)
            row = pd.read_csv(path).iloc[0]
        self.assertEqual(row["match_rotation_deg"], 30)
        self.assertEqual(row["match_scale"], 1.2)
        session.undo()
        self.assertTrue(session.working_df.empty)
        session.redo()
        corrected = TrackingBuffer(session, 12345, "bee", "Manual").put(2, self.box, "manual_point")
        self.assertTrue(np.isnan(corrected["match_scale"]))
        self.assertTrue(np.isnan(corrected["match_rotation_deg"]))


class PoseGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        ini = Path(directory.name) / "settings.ini"
        for module in ("app.config", "ui.window"):
            setting = patch(module + ".SETTINGS_INI_PATH", ini)
            setting.start()
            self.addCleanup(setting.stop)
        self.window = MainWindow()
        from tracking_test_support import accept_tracking_setup
        accept_tracking_setup(self)
        self.window._recovery_enabled = False
        self.ctrl = self.window.tracking_controller
        self.panel = self.ctrl.panel

    def tearDown(self):
        self.window.idle_layer_cache_check.blockSignals(True)
        self.window.idle_layer_cache_check.setChecked(False)
        self.ctrl.cancel()
        self.window.session.dirty = False
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()
        self.window.close()
        self.app.processEvents()

    def test_opt_in_ranges_are_not_clamped_to_score_range_and_changes_pause(self):
        self.assertEqual(self.window.tracking_settings().rotation_range, 0.)
        self.assertFalse(self.panel.rotation_search.isChecked())
        self.assertFalse(self.panel.scale_search.isChecked())
        self.assertEqual(self.window.tracking_settings().scale_range, 0.)
        self.ctrl.running = True
        self.panel.rotation_search.setChecked(True)
        self.assertFalse(self.ctrl.running)
        self.assertEqual(self.window.tracking_settings().rotation_range, 90.)
        self.assertEqual(int(self.window.settings.value("tracking/rotation_search")), 1)
        self.panel.rotation_range.setValue(180)
        self.ctrl.running = True
        self.panel.scale_search.setChecked(True)
        self.assertFalse(self.ctrl.running)
        self.assertEqual(int(self.window.settings.value("tracking/scale_search")), 1)
        self.panel.scale_range.setValue(75)
        settings = self.window.tracking_settings()
        self.assertEqual((settings.rotation_range, settings.scale_range), (180, .75))

    def test_decoded_video_worker_tracks_pose_without_mutating_accepted_engine(self):
        template = pattern()
        settings = TrackingSettings(rotation_range=30, scale_range=.2, threshold=.65)
        engine = TrackingEngine(scene(template), 1, dict(x=90., y=70., w=32., h=24.), settings)
        original = engine.template.copy()
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory)/"rotating.avi")
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 25, (180, 140))
            self.assertTrue(writer.isOpened())
            writer.write(scene(template))
            writer.write(scene(template, 30, 1.2))
            writer.release()
            worker = TrackingWorker()
            results = []
            worker.completed.connect(results.append)
            try:
                worker.submit(dict(action="match", path=path, frame=2, settings=settings, engine=engine))
                deadline = time.monotonic()+8
                while not results and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.005)
                self.assertTrue(results)
                self.assertNotIn("error", results[0])
                self.assertIsNotNone(results[0]["box"])
                self.assertAlmostEqual(results[0]["match"].rotation, 30, delta=5)
                self.assertEqual(engine.predictor.frame, 1)
                np.testing.assert_array_equal(engine.template, original)
            finally:
                worker.close()
                worker.thread.join(10)
                self.assertFalse(worker.thread.is_alive())
                # The reader and the shared background timestamp index have
                # independent lifetimes. Wait for both before removing the AVI.
                from media.video_timeline import get_video_timeline
                timeline = get_video_timeline(path)
                if timeline is not None:
                    timeline.future.result(timeout=10)

    def test_pose_auto_through_expanded_canvas_commits_metadata_and_undo(self):
        template = pattern()
        poses = [(0, 1), (15, 1.05), (30, 1.1), (-15, .9), (0, 1.2), (20, 1.1), (30, 1.2)]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"pose-expanded.avi"
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 25, (180, 140))
            self.assertTrue(writer.isOpened())
            for i, (angle, scale) in enumerate(poses):
                writer.write(scene(template, angle, scale, (80+i*2, 70)))
            writer.release()
            window, ctrl = self.window, self.ctrl
            window.render_mode_combo.setCurrentText("cpu_frames")
            window.settings.setValue("decoder/backend", "opencv")
            window.settings.setValue("display/overlay_preview_backend", "qt")
            def wait(predicate):
                deadline = time.monotonic()+12
                while not predicate() and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.005)
                self.assertTrue(predicate(), self.panel.status.text())
            try:
                window.load_video(path, auto_open_csv=False)
                wait(lambda: not window.video_index_pending())
                window.command_mode_tabs.setCurrentWidget(self.panel)
                window.camera_motion_by_frame = {frame: dict(active=True, dx=(frame-1)*3, dy=frame-1)
                                                 for frame in range(1, len(poses)+1)}
                for check in (window.camera_motion_enable_check, window.camera_canvas_expand_check):
                    check.blockSignals(True)
                    check.setChecked(True)
                    check.blockSignals(False)
                geometry = window.camera_canvas_geometry()
                self.assertGreater(geometry["width"], 180)
                self.panel.rotation_search.setChecked(True)
                self.panel.scale_search.setChecked(True)
                self.panel.threshold.setValue(.65)
                self.panel.margin.setValue(.04)
                ctrl.arm_keyframe()
                ctrl.set_keyframe(dict(x=80., y=70., w=32., h=24.))
                wait(lambda: ctrl.template_ready)
                ctrl.start_auto()
                wait(lambda: not ctrl.running)
                self.assertEqual(window.current_frame, len(poses), self.panel.status.text())
                self.assertEqual(len(ctrl.buffer.rows), len(poses))
                last = ctrl.buffer.rows[len(poses)]
                self.assertAlmostEqual(last["x"], 92, delta=1)
                self.assertAlmostEqual(last["match_rotation_deg"], 30, delta=5)
                self.assertAlmostEqual(last["match_scale"], 1.2, delta=.06)
                np.testing.assert_allclose(window.canvas.video_to_display_matrix, geometry["matrices"][len(poses)])
                self.assertTrue(ctrl.finish())
                self.assertEqual(len(window.session.commands), 1)
                self.assertEqual(window.session.frame_rows(len(poses)).iloc[0]["match_rotation_deg"], last["match_rotation_deg"])
                window.session.undo()
                self.assertTrue(window.session.working_df.empty)
                window.session.redo()
                self.assertEqual(len(window.session.working_df), len(poses))
            finally:
                ctrl.cancel()
                ctrl.shutdown()
                if ctrl.worker.thread:
                    ctrl.worker.thread.join(3)
                window.idle_layer_cache_check.blockSignals(True)
                window.idle_layer_cache_check.setChecked(False)
                window.session.dirty = False
                window.close()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
