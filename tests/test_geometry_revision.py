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
