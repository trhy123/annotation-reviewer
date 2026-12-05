import unittest

import numpy as np

from core.camera_geometry import (
    CAMERA_ENGINE_V2, inverse_camera_matrices, projection_domain_mask,
    saved_camera_motion, transform_points_homography,
)
from core.scale_calibration import (
    calibration_to_json_value, derive_calibration, grid_polylines,
    metrics_to_pixel, normalize_calibration, pixels_to_metric, rebase_calibration,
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
