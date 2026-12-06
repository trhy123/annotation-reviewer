import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from core import scale_calibration as scale


class ScaleRevisionTests(unittest.TestCase):
    def test_almost_parallel_controls(self):
        bars = []
        for i, angle in enumerate(np.deg2rad([0, .1, .2])):
            start = np.array([0, i * 100])
            end = start + 500 * np.array([np.cos(angle), np.sin(angle)])
            bars.append(dict(id=str(i), points=[start.tolist(), end.tolist()], length_cm=50 + .5 * (i == 2)))
        result = scale.fit_planar_calibration(bars, [], pixel_corners=[[0, 0], [500, 0], [500, 300], [0, 300]])
        self.assertIsNone(result['calibration'])
        self.assertIn('ill_conditioned', result['candidates']['affine']['rejection_reasons'])

    def test_fold_between_old_samples(self):
        line = dict(points=[[0, 0], [100, 0]], length_cm=10)
        def jacobian(cal, points):
            j = np.tile(np.eye(2), (len(points), 1, 1))
            j[np.linalg.norm(points - [62, 37], axis=1) < 16, 0, 0] = -1
            return j
        with patch.object(scale, '_field_jacobian', jacobian):
            field = scale.fixed_local_field(dict(type='local_field', lines=[line]),
                                            anchor_px=[0, 0], domain_px=[0, 0, 1000, 600])
            self.assertEqual(field['field_domain_review'], 'fold_or_invalid_derivative')
            self.assertTrue(np.isnan(scale.pixels_to_metric(field, np.array([[62, 37]]))).all())

    def test_off_line_click_is_not_silently_straightened(self):
        line = dict(points=[[0, 0], [50, 16], [100, 0]], segments_cm=[5, 5])
        with self.assertRaises(ValueError):
            scale.fit_ruler_line(line, positive_direction_px=[1, 0])


from core.camera_geometry import CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY, saved_camera_motion


def camera_data(keys, times=None):
    return dict(enabled=True, geometry_engine_version=CAMERA_ENGINE_V2, keyframes=keys,
                review=dict(policy=CAMERA_REVIEW_POLICY, roi_px=[[0, 0], [100, 0], [100, 100], [0, 100]],
                            observation_sigma_px=.3, max_disagreement_px=1.,
                            timeline=dict(pts_us=times or [], fps=30.)))


class CameraRevisionTests(unittest.TestCase):
    def test_rotation_with_vfr(self):
        ref = np.array([[0., 0.], [100., 0.], [100., 100.], [0., 100.], [50., 75.]])
        def rotation(degrees):
            c, s = np.cos(np.deg2rad(degrees)), np.sin(np.deg2rad(degrees))
            return np.array([[c, -s], [s, c]])
        keys = {1: ref.tolist(), 3: (ref @ rotation(30).T).tolist()}
        for times, angle in [([], 15), ([100, 20100, 80100], 7.5)]:
            motion = saved_camera_motion(camera_data(keys, times))
            np.testing.assert_allclose(motion.matrix(2)[:2, :2], rotation(angle), atol=1e-8)
            self.assertEqual(motion.frame_quality(2)['status'], 'interpolated')

    def test_frame_isolation_and_bounded_hold(self):
        for count in [1, 2, 3]:
            keys = {1: [[0, 0]], count+2: [[count+1, 0]], count+3: [[count+1, 0]]}
            keys.update({i: [None] for i in range(2, count+2)})
            motion = saved_camera_motion(camera_data(keys))
            for i in range(2, count+2):
                if count < 3:
                    self.assertEqual(motion.frame_quality(i)['status'], 'interpolated_short_gap')
                    self.assertAlmostEqual(motion.matrix(i)[0, 2], i-1)
                else:
                    self.assertTrue(np.isnan(motion.matrix(i)).all())
                    self.assertEqual(motion.frame_quality(i)['status'], 'source_fallback')
            self.assertEqual(motion.frame_quality(count+4)['status'], 'bounded_hold')
            self.assertTrue(np.isnan(motion.matrix(count+6)).all())
            self.assertAlmostEqual(motion.matrix(count+2)[0, 2], count+1)

    def test_time_limit_and_disconnect(self):
        motion = saved_camera_motion(camera_data({1: [[0, 0]], 2: [None], 3: [[1, 0]]}, [0, 100000, 500000]))
        self.assertTrue(np.isnan(motion.matrix(2)).all())
        motion = saved_camera_motion(camera_data({1: [[0, 0]], 5: [None, [50, 50]]}))
        self.assertTrue(np.isnan(motion.matrix(5)).all())
