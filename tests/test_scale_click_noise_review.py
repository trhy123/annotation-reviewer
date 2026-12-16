"""Independent scale-noise and model-choice regression tests (synthetic controls)."""
import copy
import json
import unittest

import numpy as np

from core import scale_calibration as scale


ROI = [[0., 0.], [2000., 0.], [2000., 1200.], [0., 1200.]]


def synthetic_plane(noisy_endpoint_px=0.):
    matrix = np.array([[.05, 0., -50.], [0., .05, -10.], [.00008, -.00004, 1.]])
    inverse = np.linalg.inv(matrix)
    specifications = [
        ('A', [[0, 0], [-30, 40]], 50.),
        ('B', [[0, 0], [27, 36]], 45.),
        ('C', [[-40, 0], [40, 0]], None),
        ('D', [[40, 0], [40, -10]], None),
        ('E', [[-40, 0], [-40, -10]], None),
        ('F', [[-50, 0], [-40, 0]], None),
        ('G', [[-45, 0], [-45, 40]], None),
        ('H', [[0, 0], [0, 35]], 35.),
    ]
    lines = []
    for name, points, length in specifications:
        pixels = scale._apply_matrix(inverse, np.asarray(points))
        if name == 'E':
            pixels[-1, 0] += noisy_endpoint_px
        line = dict(id=name, points=pixels.tolist())
        if length is not None:
            line['length_cm'] = length
        lines.append(line)
    angles = [dict(type='angle', line_a=a, line_b=b, deg=90.)
              for a, b in [('C', 'D'), ('C', 'E'), ('G', 'F')]]
    return lines, angles, matrix


class ScaleNoiseReviewTests(unittest.TestCase):
    def test_short_direction_bar_noise_allows_same_requested_homography(self):
        lines, angles, _ = synthetic_plane(4.)
        before = copy.deepcopy((lines, angles))
        result = scale.fit_planar_calibration(lines, angles, pixel_corners=ROI, requested='homography')
        self.assertEqual(result['status'], 'constraints_compatible')
        self.assertEqual(result['calibration']['type'], 'homography')
        report = result['candidates']['homography']
        self.assertGreater(report['max_abs_angle_error_deg'], .5)
        self.assertLessEqual(report['max_normalized_error'], 1.)
        self.assertEqual((lines, angles), before)
        self.assertIn('noise_tolerated_residual', result['review_reasons'])
        warning = [row for row in report['angle_residuals'] if row['severity'] == 'warning']
        self.assertTrue(warning)
        self.assertTrue(all(len(row['suspect_rulers']) == 2 for row in warning))
        self.assertTrue(all(row['limit_deg'] == max(.5, 3. * row['propagated_click_sigma_deg']) for row in warning))
        json.dumps(result, allow_nan=False)

    def test_click_sigma_does_not_multiply_stated_tolerance_floor(self):
        lines = [dict(id=str(i), points=[[0., 0.], endpoint], length_cm=length)
                 for i, (endpoint, length) in enumerate([([1000., 0.], 100.), ([0., 1000.], 100.),
                                                        ([600., 800.], 100.)])]
        result = scale.fit_planar_calibration(lines, [], pixel_corners=ROI, requested='uniform', click_sigma_px=.1)
        for row in result['candidates']['uniform']['length_residuals']:
            self.assertAlmostEqual(row['limit_cm'], 1.)
        self.assertEqual(result['calibration']['type'], 'uniform')

    def test_large_same_segment_length_conflict_cannot_pass_by_averaging(self):
        lines, angles, _ = synthetic_plane()
        contradiction = dict(lines[0], id='duplicate_wrong_length', length_cm=20.)
        result = scale.fit_planar_calibration(lines + [contradiction], angles,
                                              pixel_corners=ROI, requested='homography')
        self.assertIsNone(result['calibration'])
        report = result['candidates']['homography']
        self.assertIn('maximum_length_residual', report['rejection_reasons'])
        bad = [row for row in report['length_residuals'] if row['severity'] == 'error']
        self.assertTrue(bad)
        self.assertTrue({'A', 'duplicate_wrong_length'} & {row['line'] for row in bad})

    def test_degenerate_parallel_rulers_cannot_identify_homography(self):
        lines = [dict(id=str(i), points=[[i * 50., 0.], [i * 50. + 100., 0.]], length_cm=10.)
                 for i in range(8)]
        result = scale.fit_planar_calibration(lines, [], pixel_corners=ROI, requested='homography')
        self.assertIsNone(result['calibration'])
        self.assertIn('insufficient_rank', result['candidates']['homography']['rejection_reasons'])

    def test_known_homography_stays_homography_and_preserves_metric(self):
        lines, angles, truth = synthetic_plane()
        result = scale.fit_planar_calibration(lines, angles, pixel_corners=ROI, requested='homography')
        self.assertEqual(result['calibration']['type'], 'homography')
        predicted = np.asarray(result['calibration']['matrix_px_to_cm'])
        points = np.array([[700., 350.], [1100., 650.], [1350., 750.]])
        expected_metric = scale._apply_matrix(truth, points)
        actual_metric = scale._apply_matrix(predicted, points)
        # Distances are identifiable; translations and rotations are gauge choices.
        for i in range(2):
            self.assertAlmostEqual(np.linalg.norm(actual_metric[i + 1] - actual_metric[i]),
                                   np.linalg.norm(expected_metric[i + 1] - expected_metric[i]), places=7)

    def test_angle_noise_propagation_matches_finite_difference(self):
        matrix = np.array([[.05, .001, -10.], [0., .04, -5.], [.0001, -.00005, 1.]])
        lines = [dict(id='horizontal', points=[[200., 300.], [1200., 300.]], role='direction_only'),
                 dict(id='short', points=[[200., 300.], [200., 500.]], role='direction_only')]
        con = dict(type='angle', line_a='horizontal', line_b='short', dir_a=1, dir_b=1, deg=90.)
        analytic = scale._mapped_angle_click_sigma(matrix, con, {x['id']: x for x in lines}, 1.)
        derivatives = []
        for line in range(2):
            for endpoint in range(2):
                for axis in range(2):
                    plus, minus = copy.deepcopy(lines), copy.deepcopy(lines)
                    plus[line]['points'][endpoint][axis] += .001
                    minus[line]['points'][endpoint][axis] -= .001
                    p = scale._constraint_fit_summary(matrix, [], [con], plus)['angle_residuals'][0]['predicted_deg']
                    m = scale._constraint_fit_summary(matrix, [], [con], minus)['angle_residuals'][0]['predicted_deg']
                    derivatives.append((p - m) / .002)
        self.assertAlmostEqual(analytic, np.linalg.norm(derivatives), places=5)

    def test_single_high_error_interval_not_hidden_in_mean(self):
        lines = [dict(id=f'L{i}', points=[[i * 100., 0.], [i * 100. + 100., 0.]],
                      length_cm=10. if i else 11.) for i in range(20)]
        lines.append(dict(id='vertical', points=[[0., 0.], [0., 100.]], length_cm=10.))
        result = scale.fit_planar_calibration(lines, [], pixel_corners=ROI, requested='uniform')
        report = result['candidates']['uniform']
        self.assertLess(report['mean_abs_length_rel_error'], .01)
        self.assertIn('maximum_length_residual', report['rejection_reasons'])
        self.assertIsNone(result['calibration'])

    def test_homography_view_has_square_grid(self):
        from rendering.view_geometry import plane_matrix
        from core.camera_geometry import transform_points_homography
        lines, angles, _ = synthetic_plane(4.)
        cal = scale.fit_planar_calibration(lines, angles, pixel_corners=ROI, requested='homography')['calibration']
        square = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]])
        points = scale.metrics_to_pixel(cal, square, origin_px=(800., 400.))
        projected = transform_points_homography(points, plane_matrix(cal))
        np.testing.assert_allclose(projected - projected[0], square * scale.calibration_mean_scale(cal), atol=1e-8)

    def test_holdout_ids_survive_scale_storage(self):
        import json
        from ui.geometry_diagnostics import holdout_notices
        lines, angles, _ = synthetic_plane(4.)
        result = scale.fit_planar_calibration(lines, angles, pixel_corners=ROI, requested='homography')
        cal = result['calibration']
        selected = cal['diagnostics']['candidates']['homography']
        self.assertTrue(selected['cv_skipped_rulers'])
        selected.update(cv_uncertain_rulers=['L1', 'L2'], cv_invalid_holdouts=1, cv_invalid_rulers=['L4'])
        restored = scale.normalize_calibration(json.loads(json.dumps(scale.calibration_to_json_value(cal))))
        self.assertEqual(holdout_notices(cal), holdout_notices(restored))
        text = ' '.join(map(str, holdout_notices(restored)))
        for ruler in ['L1', 'L2', 'L4', *[s['ruler_id'] for s in selected['cv_skipped_rulers']]]:
            self.assertIn(ruler, text)

    def test_weak_distribution_is_distinct_from_too_few_constraints(self):
        from ui.geometry_diagnostics import holdout_notices
        cal = dict(diagnostics=dict(cv_skipped_rulers=[
            dict(ruler_id='L1', reason='weak_training_design'),
            dict(ruler_id='L3', reason='insufficient_training_constraints')]))
        messages = list(map(str, holdout_notices(cal)))
        self.assertEqual(len(messages), 2)
        self.assertIn('L1', messages[0])
        self.assertIn('L3', messages[1])

    def test_holdout_error_reports_parameter_uncertainty_separately(self):
        lines, angles, _ = synthetic_plane(4.)
        result = scale.fit_planar_calibration(lines, angles, pixel_corners=ROI, requested='homography')
        report = result['candidates']['homography']
        rows = report.get('cv_length_predictions', []) + report.get('cv_angle_predictions', [])
        self.assertTrue(rows)
        for row in rows:
            self.assertIn('model_prediction_sigma', row)
            self.assertIn('prediction_precise', row)
            self.assertGreaterEqual(row['predictive_limit'], 3. * row['observation_sigma'])
        if report['validation_status'] != 'held_out':
            self.assertTrue(result['validation_level'].startswith('conditional_'))


if __name__ == '__main__':
    unittest.main()
