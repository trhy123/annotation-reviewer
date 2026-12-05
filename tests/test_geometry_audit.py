import unittest
from pathlib import Path
import tempfile
from unittest.mock import patch

import numpy as np
import pandas as pd

from core.annotation_geometry import registered_export_coordinates
from core.camera_geometry import (
    CAMERA_ENGINE_V2, expanded_motion_bounds, inverse_camera_matrices, projection_domain_mask,
    review_camera_models, saved_camera_motion, transform_points_homography,
)
from core.scale_calibration import (
    calibration_to_json_value, derive_calibration, fit_planar_calibration, fit_ruler_line, fixed_local_field, grid_polylines,
    metrics_to_pixel, normalize_calibration, pixels_to_metric, rebase_calibration, restricted_ruler_calibration,
)


class SavedCameraTests(unittest.TestCase):
    def test_model_cap_and_late_anchor_reference(self):
        payload = dict(enabled=True, model='translation', anchor_count=3, threshold=5,
                       keyframes={'1': [[0, 0], [40, 0]], '6': [[5, 0], [45, 0], [25, 20]],
                                  '11': [[10, 0], [50, 0], [30, 20]], '16': [None, None, [35, 20]]})
        matrices = saved_camera_motion(payload).matrices([1, 5, 6, 12, 16, 17])
        np.testing.assert_allclose(matrices[:, :2, 2], [[0, 0], [4, 0], [5, 0], [11, 0], [15, 0], [15, 0]])
        np.testing.assert_allclose(saved_camera_motion(dict(payload, enabled=False)).matrix(10), np.eye(3))

    def test_float_translation_keeps_stationary_points_stationary(self):
        frames = np.arange(1, 51)
        for velocity in (.13, .2, .33):
            payload = dict(enabled=True, geometry_engine_version=CAMERA_ENGINE_V2,
                           keyframes={'1': [[20., 12.]], '50': [[20. + 49 * velocity, 12.]]})
            positions = np.column_stack((48 + (frames - 1) * velocity, np.full(50, 10.)))
            stable = saved_camera_motion(payload).to_reference(frames, positions)
            np.testing.assert_allclose(stable, np.tile([48., 10.], (50, 1)), atol=1e-12)
            np.testing.assert_allclose(np.convolve(stable[:, 0], np.full(5, .2), mode='valid'), 48., atol=1e-12)

    def test_unconnected_evidence_and_horizon_are_invalid(self):
        payload = dict(enabled=True, geometry_engine_version=CAMERA_ENGINE_V2, anchor_count=2,
                       keyframes={'1': [[0, 0]], '3': [[1, 0]], '5': [None, [40, 0]], '10': [None, [50, 0]]})
        self.assertTrue(np.isnan(saved_camera_motion(payload).matrices([4, 5, 10])).all())
        self.assertTrue(np.isnan(inverse_camera_matrices([np.zeros((3, 3))], strict=True)).all())
        warp = [[1, 0, 0], [0, 1, 0], [-.02, 0, 1]]
        self.assertFalse(projection_domain_mask([warp], [[0, 0], [100, 0], [100, 80], [0, 80]])[0])
        with self.assertRaisesRegex(ValueError, 'horizon'):
            expanded_motion_bounds([warp], 100, 80, max_pixels=100000)
        with self.assertRaisesRegex(ValueError, 'pixel budget'):
            expanded_motion_bounds([np.diag([1000, 1000, 1])], 100, 80, max_pixels=100000)

    def test_camera_model_cap_and_far_field_disagreement(self):
        ref = np.array([[0., 0.], [30., 0.], [30., 30.], [0., 30.]])
        current = ref + np.array([.02, -.01]) * ref[:, 0:1]
        options = dict(roi=[[0., 0.], [1000., 0.], [1000., 500.], [0., 500.]],
                       observation_sigma_px=1., max_disagreement_px=2.)
        review = review_camera_models(ref, current, **options)
        self.assertEqual(review['status'], 'model_ambiguous')
        self.assertFalse(review['candidates']['perspective']['has_redundant_anchors'])
        self.assertEqual(set(review_camera_models(ref, current, mode='translation', **options)['candidates']), {'translation'})


class FixedCalibrationTests(unittest.TestCase):
    def test_nonmatrix_calibration_remains_in_its_saved_frame(self):
        cal = derive_calibration([dict(id='ruler', points=[[4, 10], [4, 210], [4, 350]],
                                       lengths_cm=[dict(segment=0, cm=15), dict(segment=1, cm=5)])])
        self.assertEqual(cal['type'], 'projective_1d')
        matrix = np.array([[1.25, .3, 12.], [.13, .85, 6.], [.0001, .0005, 1.]])
        points = np.array([[40, 15], [22, 40], [27, 198], [40, 390.]])
        origin = [12., 5.]
        native = transform_points_homography(points, matrix)
        native_origin = transform_points_homography([origin], matrix)[0]
        expected = pixels_to_metric(cal, native, origin_px=native_origin)
        for recalibrated in (rebase_calibration(cal, matrix),
                             normalize_calibration(calibration_to_json_value(rebase_calibration(cal, matrix)))):
            values = pixels_to_metric(recalibrated, points, origin_px=origin)
            np.testing.assert_allclose(values, expected, atol=1e-10)
            np.testing.assert_allclose(metrics_to_pixel(recalibrated, values, origin_px=origin), points, atol=1e-9)

    def test_persisted_runtime_marker_cannot_bypass_validation(self):
        raw = dict(type='homography', _runtime_derived=True, matrix_px_to_cm=np.zeros((3, 3)).tolist())
        self.assertIsNone(normalize_calibration(raw))
        horizon = dict(type='homography', matrix_px_to_cm=[[1, 0, 0], [0, 1, 0], [-.02, 0, 1]])
        self.assertEqual(grid_polylines(horizon, 100, 80), [])

    def test_registered_export_cancels_camera_motion_and_respects_hive_frame(self):
        rows = pd.DataFrame({'frame': [1, 2], 'x': [100., 140.], 'y': [80., 80.]})
        cal = dict(type='uniform', mean=20.)
        camera = dict(enabled=True, model='translation', keyframes={'1': [[40., 50.]], '2': [[80., 50.]]})
        metadata = dict(scale_calibration=cal, camera_anchor_keyframes=camera,
                        info_points=dict(hive_x_px=100., hive_y_px=40., hive_reference_frame=2))
        physical, basis = registered_export_coordinates(rows, metadata)
        np.testing.assert_allclose(physical, [[2., 2.], [2., 2.]])
        self.assertEqual(basis['space'], 'registered_hive')

    def test_restricted_ruler_stores_cross_assumption_and_explicit_axis(self):
        line = dict(id='r', points=[[20., 30.], [20., 180.], [20., 245.]],
                    lengths_cm=[dict(segment=0, cm=15.), dict(segment=1, cm=5.)])
        reverse = dict(line, points=line['points'][::-1],
                       lengths_cm=[dict(segment=0, cm=5.), dict(segment=1, cm=15.)])
        roi = [[0, 0], [200, 0], [200, 300], [0, 300]]
        options = dict(cross_direction_px=(1, 0), cross_scale_px_per_cm=10.,
                       cross_scale_reference_px=(20, 180), pixel_corners=roi)
        a, b = [restricted_ruler_calibration(fit_ruler_line(ruler, positive_direction_px=(0, 1)), **options)
                for ruler in (line, reverse)]
        points = np.array([[100., 50.], *line['points'], [90., 270.]])
        values = pixels_to_metric(a, points, origin_px=(20., 30.))
        np.testing.assert_allclose(values, pixels_to_metric(b, points, origin_px=(20., 30.)), atol=1e-10)
        np.testing.assert_allclose(values[1:4, 1], [0., 15., 20.], atol=1e-10)
        self.assertEqual(calibration_to_json_value(a)['cross_scale_px_per_cm'], 10.)
        weak = dict(line, points=[[20., 0.], [20., 110.], [20., 221.]],
                    lengths_cm=[dict(segment=0, cm=10.), dict(segment=1, cm=10.)])
        self.assertEqual(fit_ruler_line(weak, positive_direction_px=(0, 1))['type'], 'uniform_1d')

    def test_planar_fit_keeps_metric_distances_under_pixel_translation_and_resize(self):
        # A shear has three independent length observations without measured angles.
        truth = np.asarray([[.2, .07], [.0, .22]])
        lines = [dict(id=str(index), points=[[0, 0], point],
                      lengths_cm=[dict(segment=0, cm=float(np.linalg.norm(truth @ point)))])
                 for index, point in enumerate(([100, 0], [0, 100], [100, 100]))]
        roi = np.asarray([[0., 0.], [100., 0.], [100., 100.], [0., 100.]])
        transformed = [dict(line, points=(np.asarray(line['points']) * 2 + 10000).tolist()) for line in lines]
        for bars, corners in ((lines, roi), (transformed, 2 * roi + 10000)):
            result = fit_planar_calibration(bars, [], pixel_corners=corners)
            self.assertEqual(result['status'], 'constraints_compatible')
            actual = pixels_to_metric(result['calibration'], corners, origin_px=corners[0])
            np.testing.assert_allclose(np.linalg.norm(actual, axis=1), np.linalg.norm(roi @ truth.T, axis=1), atol=1e-9)

    def test_fixed_field_hive_change_preserves_distances_and_midpoint_weight(self):
        a = dict(id='a', points=[[0., 20.], [200., 20.]], lengths_cm=[dict(segment=0, cm=10.)])
        b = dict(id='b', points=[[50., 0.], [50., 200.]], lengths_cm=[dict(segment=0, cm=11.)])
        split = dict(a, points=[[0., 20.], [100., 20.], [200., 20.]],
                     lengths_cm=[dict(segment=0, cm=5.), dict(segment=1, cm=5.)])
        field = lambda line: fixed_local_field(dict(type='local_field', lines=[line, b]),
                                              anchor_px=(0., 0.), domain_px=(0., 0., 250., 250.))
        cal = field(a)
        points = np.array([[40., 35.], [45., 80.], [150., 160.]])
        first = pixels_to_metric(cal, points, origin_px=(10., 10.))
        second = pixels_to_metric(field(split), points, origin_px=(80., 50.))
        np.testing.assert_allclose(first - first[0], second - second[0], atol=1e-9)
        np.testing.assert_allclose(metrics_to_pixel(cal, first, origin_px=(10., 10.)), points, atol=2e-6)


class GeometryGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from PySide6.QtCore import QSettings
        from ui.window import MainWindow
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = Path(directory.name) / 'settings.ini'
        ini = QSettings(str(settings), QSettings.Format.IniFormat)
        ini.setValue('recovery/enabled', '0')
        ini.sync()
        with patch('ui.window.SETTINGS_INI_PATH', settings), patch('app.config.SETTINGS_INI_PATH', settings):
            self.window = MainWindow()
        self.window._recovery_enabled = False

    def tearDown(self):
        self.window.session.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_subpixel_camera_load_preview_and_snapshot_keep_fractional_keys(self):
        window = self.window
        payload = dict(enabled=True, model='translation', anchor_count=1, geometry_engine_version=CAMERA_ENGINE_V2,
                       keyframes={'1': [[20.17, 10.2]], '5': [[21.05, 10.2]]})
        window.load_camera_motion_from_working_df(compact_override=payload)
        self.assertTrue(window.camera_subpixel_check.isChecked())
        self.assertAlmostEqual(window.camera_motion_matrix_for_frame(3)[0, 2], .44)
        self.assertEqual(window.compact_camera_state()['keyframes'], payload['keyframes'])
        saved = window.camera_state_snapshot(include_session_df=False)
        window._camera_geometry_version = 'reviewer-integer-v1'
        window.restore_camera_state(saved)
        self.assertAlmostEqual(window.trail_camera_motion().matrix(3)[0, 2], .44)

    def test_scale_saved_clicks_are_reprojected_from_their_own_frames(self):
        window = self.window
        payload = dict(enabled=True, model='translation', anchor_count=1,
                       keyframes={'1': [[10., 10.]], '2': [[50., 10.]]})
        window.load_camera_motion_from_working_df(compact_override=payload)
        evidence = [dict(source_px=[0., 20.], frame=1), dict(source_px=[160., 20.], frame=2)]
        line = dict(id='r', points=[[0., 20.], [120., 20.]], reference_frame=1, raw_observations=evidence,
                    lengths_cm=[dict(segment=0, cm=6.)])
        window.session.scale_calibration = derive_calibration([line])
        self.assertAlmostEqual(window.compact_scale_calibration()['mean'], 20.)
        window.camera_motion_keyframes[2] = [(60, 10)]
        window.invalidate_camera_motion_interpolator()
        revised = window.compact_scale_calibration()
        self.assertEqual(revised['lines'][0]['raw_observations'], evidence)
        self.assertEqual(revised['lines'][0]['points'][1], [110., 20.])

    def test_gui_fixed_field_is_an_explicit_scale_revision(self):
        window = self.window
        window.session.width, window.session.height = 250, 250
        a = dict(id='a', points=[[0., 20.], [200., 20.]], lengths_cm=[dict(segment=0, cm=10.)])
        b = dict(id='b', points=[[50., 0.], [50., 200.]], lengths_cm=[dict(segment=0, cm=11.)])
        window.session.scale_calibration = derive_calibration([a, b])
        window.begin_scale_edit()
        self.assertNotIn('geometry_engine_version', window.scale_pending_calibration())
        window.review_fixed_scale_field()
        revised = calibration_to_json_value(window.scale_pending_calibration())
        self.assertEqual(revised['geometry_engine_version'], 'fixed-local-field-v2')
        self.assertEqual(normalize_calibration(revised)['field_domain_review'], 'sampled_no_fold')
        window.cancel_scale_edit()
        self.assertNotIn('geometry_engine_version', window.session.scale_calibration)
