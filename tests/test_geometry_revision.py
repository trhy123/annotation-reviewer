import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from core import scale_calibration as scale


class ScaleRevisionTests(unittest.TestCase):
    def test_outside_ruler_cluster_disagreement_survives_uniform_holdout(self):
        rng = np.random.default_rng(73)
        rulers = []
        for i in range(9):
            p0, p1 = rng.uniform(20., 190., (2, 2))
            points = np.array([p0, (p0 + p1) / 2, p1])
            mapped = .1 * points / (1. + points @ np.array([.00012, .00009]))[:, None]
            rulers.append(dict(id=f'L{i}', points=points.tolist(),
                               segments_cm=np.linalg.norm(np.diff(mapped, axis=0), axis=1).tolist()))
        result = scale.fit_planar_calibration(rulers, [], length_rel_tol=.025,
                                              pixel_corners=[[0, 0], [630, 0], [630, 500], [0, 500]])
        self.assertEqual(result['candidates']['uniform']['validation_status'], 'held_out')
        self.assertEqual(result['candidates']['homography']['cv_n_rulers'], 9)
        self.assertEqual(result['status'], 'model_ambiguous')
        self.assertIsNone(result['calibration'])

    def test_auto_accepts_uniform_with_independent_directions(self):
        bars = [dict(id=str(i), points=[[0., 0.], end], length_cm=length)
                for i, (end, length) in enumerate([([100., 0.], 10.), ([0., 100.], 10.),
                                                   ([60., 80.], 10.)])]
        roi = [[0, 0], [120, 0], [120, 120], [0, 120]]
        result = scale.fit_planar_calibration(bars, [], pixel_corners=roi)
        self.assertEqual(result['calibration']['type'], 'uniform')
        self.assertAlmostEqual(result['calibration']['mean'], 10.)
        self.assertEqual(result['candidates']['uniform']['cv_n_holdouts'], 3)
        self.assertIsNone(scale.fit_planar_calibration(bars[:1], [], pixel_corners=roi)['calibration'])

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

    def test_ruler_residual_identifies_the_specific_tick(self):
        line = dict(id='L1', points=[[0, 0], [50, 10], [100, 0]], segments_cm=[5, 5])
        with self.assertRaisesRegex(ValueError, r'L1 point 2: combined residual .* off-line .* accepted click-error limit'):
            scale.fit_ruler_line(line, positive_direction_px=[1, 0], click_sigma_px=.5)

    def test_auto_single_ruler_fits_complete_evidence_before_choosing(self):
        for segments, expected in [([4., 4., 4.], 'uniform'), ([4., 4., 6.], None)]:
            line = dict(id='L1', points=[[0., 0.], [40., 0.], [80., 0.], [120., 0.]], segments_cm=segments)
            if expected is None:
                # No globally consistent one-dimensional projective fit at low click uncertainty.
                with self.assertRaises(ValueError):
                    scale.ruler_line_calibration(line, positive_direction_px=[1, 0], click_sigma_px=.01)
                continue
            ruler = scale.ruler_line_calibration(line, positive_direction_px=[1, 0])
            self.assertEqual(scale.single_ruler_auto_mode(ruler), expected)
            self.assertEqual(scale.single_ruler_auto_mode(ruler, equal_cross_scale=False), 'restricted')
            self.assertEqual(scale.single_ruler_auto_mode(ruler, reverse_direction=True), 'restricted')
        incomplete = dict(id='L1', points=[[0, 0], [40, 0], [80, 0], [120, 0]],
                          lengths_cm=[dict(segment=0, cm=4), dict(segment=2, cm=4)])
        with self.assertRaises(scale.RulerIntervalError) as error:
            scale.fit_ruler_line(incomplete, positive_direction_px=[1, 0])
        self.assertEqual(error.exception.missing_segments, (1,))
        gradient = dict(id='L1', points=[[0, 0], [120, 0], [170, 0]], segments_cm=[15, 5])
        ruler = scale.ruler_line_calibration(gradient, positive_direction_px=[1, 0])
        self.assertEqual(scale.single_ruler_auto_mode(ruler), 'restricted')

    def test_grid_opacity_percent_migrates_legacy_alpha(self):
        from core.display_settings import legacy_qt_alpha_to_opacity_percent, opacity_percent_to_qt_alpha
        self.assertEqual(legacy_qt_alpha_to_opacity_percent(120), 80)
        self.assertEqual(legacy_qt_alpha_to_opacity_percent(0), 0)
        self.assertEqual(legacy_qt_alpha_to_opacity_percent(255), 100)
        self.assertEqual(opacity_percent_to_qt_alpha(80), 204)
        self.assertEqual(opacity_percent_to_qt_alpha(0), 0)
        self.assertEqual(opacity_percent_to_qt_alpha(100), 255)

    def test_default_cross_axis_estimate_uses_first_interval_when_fit_needs_correction(self):
        line = dict(id='L1', points=[[10, 10], [60, 18], [110, 10], [160, 10]], segments_cm=[5, 5, 7])
        preset = scale.ruler_cross_axis_preset(line, click_sigma_px=.5)
        self.assertTrue(preset['provisional'])
        self.assertAlmostEqual(preset['scale_px_per_cm'], 10.)
        self.assertAlmostEqual(preset['angle_deg'], -90.)
        self.assertEqual(preset['reference_px'], [10., 10.])

    def test_ruler_fit_reports_off_line_click_after_normalization(self):
        line = dict(id='L1', points=[[10, 10], [60, 18], [110, 10], [160, 10]], segments_cm=[5, 5, 5])
        with self.assertRaisesRegex(ValueError, r'L1 point 2: combined residual .* off-line .* accepted click-error limit'):
            scale.fit_ruler_line(line, positive_direction_px=[1, 0], click_sigma_px=.5)

    def test_raw_click_points_survive_repeated_line_normalization(self):
        original = [[10, 10], [60, 18], [110, 10], [160, 10]]
        normalized = scale.normalize_line(dict(id='L1', points=original, segments_cm=[5, 5, 5]))
        self.assertNotEqual(normalized['points'][1], original[1])
        self.assertEqual(normalized['raw_click_points'], original)
        again = scale.normalize_line(normalized)
        self.assertEqual(again['raw_click_points'], original)


    def test_all_planar_paths_report_the_original_tick_and_its_residual(self):
        rulers = [dict(id='L1', points=[[0, 0], [50, 0], [100, 0]],
                       raw_click_points=[[0, 0], [50, 30], [100, 0]], segments_cm=[5, 5]),
                  dict(id='L2', points=[[0, 0], [0, 100]], length_cm=10),
                  dict(id='L3', points=[[0, 0], [60, 80]], length_cm=10)]
        roi = [[0, 0], [120, 0], [120, 120], [0, 120]]
        for requested in ('auto', 'uniform', 'affine', 'homography'):
            with self.subTest(requested=requested):
                result = scale.fit_planar_calibration(rulers, [], pixel_corners=roi, requested=requested)
                self.assertIsNone(result['calibration'])
                error = result['ruler_observation_error']
                self.assertEqual((error['ruler_id'], error['point_index']), ('L1', 1))
                self.assertEqual((error['along_px'], error['off_line_px']), (0., 30.))
                self.assertGreater(error['limit_px'], 3.)
                self.assertLess(error['limit_px'], error['total_px'])
        rulers[0]['raw_click_points'][1][1] = 2.
        result = scale.fit_planar_calibration(rulers, [], pixel_corners=roi)
        self.assertEqual(result['calibration']['type'], 'uniform')
        self.assertEqual(result['raw_click_diagnostics'][0]['total_px'], 2.)

from core.camera_geometry import CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY, saved_camera_motion


def camera_data(keys, times=None):
    return dict(enabled=True, geometry_engine_version=CAMERA_ENGINE_V2, keyframes=keys,
                review=dict(policy=CAMERA_REVIEW_POLICY, roi_px=[[0, 0], [100, 0], [100, 100], [0, 100]],
                            observation_sigma_px=.3, max_disagreement_px=1.,
                            timeline=dict(pts_us=times or [], fps=30.)))




class CameraRevisionTests(unittest.TestCase):
    def test_sparse_majority_does_not_erase_rotation_at_supported_keys(self):
        from core.camera_geometry import transform_points_homography

        ref = np.array([[0., 0.], [100., 0.], [100., 100.], [0., 100.], [50., 75.]])
        c, s = np.cos(.2), np.sin(.2)
        rotated = ref @ [[c, s], [-s, c]]
        keys = {1: ref.tolist()}
        keys.update({i: [[i, 0], None, None, None, None] for i in (2, 3, 4, 7, 8, 9)})
        keys.update({i: (rotated + [i, 0]).tolist() for i in (5, 6)})
        camera = camera_data(keys)
        motion = saved_camera_motion(camera)
        for frame in (5, 6):
            np.testing.assert_allclose(transform_points_homography(ref, motion.matrix(frame)),
                                       rotated + [frame, 0], atol=1e-5)
            self.assertEqual(motion.frame_quality(frame)['status'], 'observed')
            self.assertEqual(motion.frame_quality(frame)['model'], 'similarity')
        self.assertEqual(motion.frame_quality(4)['assumption'], 'translation_only_one_anchor')
        historical = saved_camera_motion(dict(camera, review=dict(camera['review'], policy='roi-reviewed-auto-v2')))
        self.assertEqual(historical.frame_quality(5)['status'], 'interpolated_short_gap')

    def test_recovery_checks_direct_observations(self):
        ref = [[0., 0.], [100., 0.], [0., 100.]]
        keys = {1: ref, 2: [[1., 0.], [105., 12.], [80., 93.]], 3: ref}
        motion = saved_camera_motion(dict(camera_data(keys), model='translation'))
        self.assertEqual(motion.frame_quality(2)['reason'], 'conflicting_observations')
        self.assertTrue(np.isnan(motion.matrix(2)).all())
        self.assertEqual(motion.frame_quality(3)['status'], 'observed')

    def test_saved_reference_stays_fixed_when_earlier_key_is_inserted(self):
        from core.camera_geometry import camera_geometry_fingerprint

        keys = {10: [[20., 30.]], 20: [[60., 70.]]}
        camera = dict(camera_data(keys), geometry_reference_frame=10)
        expanded = dict(camera, keyframes={1: [[10., 20.]], **keys})
        first, after = map(saved_camera_motion, (camera, expanded))
        self.assertEqual(after.reference_frame, 10)
        np.testing.assert_allclose(first.matrix(20), after.matrix(20))
        np.testing.assert_allclose(after.matrix(10), np.eye(3))
        self.assertNotEqual(camera_geometry_fingerprint(expanded),
                            camera_geometry_fingerprint(dict(expanded, geometry_reference_frame=20)))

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


class ContractTests(unittest.TestCase):
    def test_auto_area_registers_observations_and_markers_without_changing_scale(self):
        from core.annotation_geometry import registered_annotation_rows
        from examples.analysis_example.utils.readers import normalize_rows
        from pathlib import Path
        scale = dict(type='uniform', mean=10., geometry_engine_version='uniform-v2',
                     scale_editor={'area': 'canvas'}, measurement_roi_px=[[0, 0], [30, 0], [30, 30], [0, 30]])
        meta = dict(scale_calibration=scale, info_points=dict(axis_origin=dict(x=-10., y=-5., frame=1)))
        points = pd.DataFrame(dict(frame=[1, 2], track_id=[1, 1], x=[15., 45.], y=[15., 15.]))
        values, contract = registered_annotation_rows(points, meta)
        self.assertEqual(values['metric_status'].tolist(), ['valid', 'valid'])
        self.assertEqual(contract['markers']['origin']['status'], 'valid')
        self.assertEqual(contract['scale']['roi_px'][0], [-10., -5.])
        self.assertEqual(scale['measurement_roi_px'][0], [0, 0])
        np.testing.assert_allclose(values['registered_x_cm'], [2.5, 5.5])
        meta['metric_coordinate_contract'] = contract
        self.assertTrue(normalize_rows(points.assign(**values), meta, 'test', Path('p.csv')).point_valid.all())

    def test_standalone_sqlite_auto_area_keeps_points_and_respects_custom_area(self):
        from examples.analysis_example.utils.demo_io import write_sqlite
        from examples.analysis_example.utils.readers import read_sqlite
        from pathlib import Path
        import tempfile
        rows = pd.DataFrame(dict(frame=[1, 2], track_id=1, x=[20., 45.], y=20.))
        meta = dict(info_video={'fps': 25, 'total_frames': 2}, info_points={'axis_origin': dict(x=0, y=0, frame=1)})
        with tempfile.TemporaryDirectory() as directory:
            for policy, expected in [('canvas', True), ('manual', False)]:
                path = Path(directory) / (policy + '.sqlite')
                scale = dict(type='uniform', mean=10., geometry_engine_version='uniform-v2', scale_editor=dict(area=policy),
                             measurement_roi_px=[[0, 0], [30, 0], [30, 30], [0, 30]])
                write_sqlite(path, rows, dict(meta, scale_calibration=scale))
                self.assertEqual(read_sqlite(path).point_valid.tolist(), [True, expected])

    def test_auto_area_stops_at_horizon_and_keeps_field_anchor(self):
        from core.scale_calibration import extend_measurement_domain, fixed_local_field
        scale = dict(type='homography', geometry_engine_version='plane-v2', mean=10.,
                     matrix_px_to_cm=[[.1, 0, 0], [0, .1, 0], [-.01, 0, 1]],
                     measurement_roi_px=[[0, 0], [30, 0], [30, 30], [0, 30]])
        grown = extend_measurement_domain(scale, [(110, 25), (50, 20), (np.nan, 0)])
        self.assertEqual(grown['measurement_roi_px'][2], [50., 30.])
        self.assertEqual(grown['matrix_px_to_cm'], scale['matrix_px_to_cm'])
        line = dict(points=[[0, 0], [0, 20]], length_cm=2)
        fixed = fixed_local_field(dict(type='local_field', lines=[line]), anchor_px=[2, 2], domain_px=[0, 0, 30, 30])
        grown = extend_measurement_domain(fixed, [(-5, 40)])
        self.assertEqual(grown['field_domain_px'], [-5, 0, 30, 40])
        self.assertEqual(grown['field_anchor_px'], [2, 2])
        self.assertEqual(grown['field_softening_px'], fixed['field_softening_px'])
        from unittest.mock import patch
        with patch('core.scale_calibration._field_jacobian', return_value=np.zeros((4, 2, 2))):
            self.assertIs(extend_measurement_domain(fixed, [(-5, 40)]), fixed)

    def test_reader_keeps_extrapolated_rows_and_requires_an_explicit_policy(self):
        from core.annotation_geometry import registered_annotation_rows
        from examples.analysis_example.utils.readers import normalize_rows
        from pathlib import Path

        meta = dict(scale_calibration=dict(type='uniform', mean=10., geometry_engine_version='uniform-v2',
                    scale_editor={'area': 'manual'}, measurement_roi_px=[[0, 0], [30, 0], [30, 30], [0, 30]]))
        points = pd.DataFrame(dict(frame=[1, 2], track_id=[1, 1], x=[15., 45.], y=[15., 15.]))
        values, meta['metric_coordinate_contract'] = registered_annotation_rows(points, meta)
        rows = points.assign(**values)
        default = normalize_rows(rows, meta, 'test', Path('positions.csv'))
        explicit = normalize_rows(rows, meta, 'test', Path('positions.csv'), include_extrapolated=True)
        self.assertEqual(default.point_valid.tolist(), [True, False])
        self.assertEqual(explicit.point_valid.tolist(), [True, True])
        self.assertEqual(default.x_raw.tolist(), [15., 45.])
        self.assertEqual(default.analysis_admission.tolist(), ['included', 'excluded_extrapolated'])
        self.assertEqual(explicit.analysis_admission.tolist(), ['included', 'included_extrapolated'])
        self.assertEqual(default.attrs['analysis_geometry_qc']['excluded_extrapolated'], 1)

    def test_origin_direction_rotates_registered_coordinates_and_markers_only(self):
        from core.annotation_geometry import registered_annotation_rows
        from core.camera_solution import freeze_camera_solution
        cam = freeze_camera_solution(dict(camera_data({1: [[0., 0.]], 2: [[10., 0.]]}), geometry_reference_frame=1), 2)
        rows = pd.DataFrame(dict(frame=[1, 2], x=[40., 30.], y=[20., 40.], track_id=[1, 1]))
        markers = dict(origin=dict(x=20., y=20., frame=1, direction_px=[30., 40.],
                                   direction_observation=dict(source_observation_frame=2)),
                       feed=dict(x=20., y=40., frame=1))
        values, contract = registered_annotation_rows(rows, dict(camera_anchor_keyframes=cam,
            scale_calibration=10., info_points=dict(markers=markers)))
        np.testing.assert_allclose(values['registered_x_cm'], [0., 2.], atol=1e-8)
        np.testing.assert_allclose(values['registered_y_cm'], [-2., 0.], atol=1e-8)
        np.testing.assert_allclose(values['registered_x_px'], [40., 20.])
        np.testing.assert_allclose(contract['markers']['feed']['position_cm'], [2., 0.])
        self.assertEqual(contract['markers']['origin']['direction_deg'], 0.)
        self.assertEqual(rows.x.tolist(), [40., 30.])

        for axis, end in [('x_positive', [70., 40.]), ('y_positive', [90., 20.])]:
            independent = {'origin': dict(x=20., y=20., frame=1),
                           axis: dict(kind='direction', x=70., y=20., frame=2, direction_px=end)}
            oriented, _ = registered_annotation_rows(rows, dict(camera_anchor_keyframes=cam,
                scale_calibration=10., info_points=dict(markers=independent)))
            np.testing.assert_allclose(oriented['registered_x_cm'], [0., 2.], atol=1e-8)
            np.testing.assert_allclose(oriented['registered_y_cm'], [2., 0.], atol=1e-8)

    def test_markers_with_separate_direction_observation_and_missing_reference(self):
        from core.annotation_geometry import registered_annotation_rows
        from core.camera_solution import freeze_camera_solution
        cam = freeze_camera_solution(dict(camera_data({1: [[0., 0.]], 2: [[10., 0.]]}), geometry_reference_frame=1), 2)
        points = pd.DataFrame(dict(frame=[1], x=[40.], y=[20.], track_id=[1]))
        markers = dict(origin=dict(x=0., y=0., frame=1), hive='${origin}',
                       feed=dict(x=30., y=20., frame=1, direction_px=[40., 40.],
                                 direction_observation=dict(source_observation_frame=2)),
                       missing=dict(x=2., y=3.), broken='${missing_id}')
        values, contract = registered_annotation_rows(points, dict(camera_anchor_keyframes=cam,
                                                          scale_calibration=10., info_points=dict(markers=markers)))
        self.assertEqual(values['metric_status'][0], 'valid')
        self.assertEqual(contract['markers']['feed']['direction_deg'], 90.)
        self.assertEqual(contract['markers']['missing']['status'], 'unregistered')
        self.assertEqual(contract['markers']['broken']['status'], 'unregistered')

    def test_pixel_analysis_origin_and_native_positions_are_distinct(self):
        import pandas as pd
        from core.annotation_geometry import registered_annotation_rows
        from examples.analysis_example.utils.readers import normalize_rows
        from pathlib import Path
        raw = pd.DataFrame(dict(frame=[1], track_id=[1], x=[35.], y=[57.]))
        meta = dict(info_points=dict(axis_origin=dict(x=30., y=50., frame=1)))
        columns, meta['metric_coordinate_contract'] = registered_annotation_rows(raw, meta)
        analyzed = normalize_rows(raw.assign(**columns), meta, 'test', Path('pixel.csv'))
        self.assertEqual(analyzed[['x','y']].values.tolist(), [[5.,7.]])
        self.assertEqual(analyzed[['registered_x_px','registered_y_px']].values.tolist(), [[35.,57.]])

    def test_ruler_steps_follow_individual_and_break_at_repair(self):
        from core.annotation_geometry import registered_annotation_rows
        from examples.analysis_example.utils.readers import normalize_rows
        from pathlib import Path
        rows = pd.DataFrame(dict(frame=[1,1,2,2,3], track_id=[1]*5,
            x=[10.,40.,20.,30.,90.], y=[0.]*5, repair_no_link_before=[0,0,0,0,1]))
        rows['class'] = ['bee','hornet','bee','hornet','bee']
        line = dict(points=[[0.,0.],[100.,0.]], length_cm=10.)
        ruler = scale.ruler_line_calibration(line, positive_direction_px=[1, 0])
        ruler['dimension_intent'] = '1d_only'
        meta = dict(scale_calibration=scale.calibration_to_json_value(ruler), fps=25)
        data, meta['metric_coordinate_contract'] = registered_annotation_rows(rows, meta)
        unverified = normalize_rows(rows.assign(**data), meta, 'test', Path('ruler.csv'))
        self.assertFalse(unverified.attrs['time_verified'])
        self.assertEqual(sorted(unverified.ruler_velocity_cm_s.dropna()), [-25., 25.])
        data, meta['metric_coordinate_contract'] = registered_annotation_rows(rows, meta, confirmed_cfr_fps=25, time_evidence='synthetic native cadence')
        result = normalize_rows(rows.assign(**data),meta,'test',Path('ruler.csv')).set_index(['class','frame'])
        self.assertAlmostEqual(result.loc[('bee',2),'ruler_velocity_cm_s'],25.)
        self.assertAlmostEqual(result.loc[('hornet',2),'ruler_velocity_cm_s'],-25.)
        self.assertTrue(np.isnan(result.loc[('bee',3),'ruler_displacement_cm']))

    def test_origin_markers_and_quality(self):
        from core.annotation_geometry import registered_annotation_rows
        from examples.analysis_example.utils.readers import normalize_rows
        from pathlib import Path
        rows = pd.DataFrame(dict(frame=[1, 2, 3], x=[20., 40., 50.], y=[10., 10., 10.], track_id=[1]*3))
        markers = dict(axis_origin=dict(x=10, y=10, frame=1), hive_x_px=25, hive_y_px=10, hive_reference_frame=1,
                       markers=dict(feed=dict(x=40, y=10, frame=1, direction_px=[40, 30]), other='${origin}'))
        meta = dict(info_points=markers, scale_calibration=10., fps=20)
        data, contract = registered_annotation_rows(rows, meta)
        self.assertEqual(contract['space'], 'registered_origin')
        np.testing.assert_allclose(data['registered_x_cm'], [1, 3, 4])
        self.assertEqual(contract['markers']['hive']['position_cm'], [1.5, 0.])
        self.assertEqual(contract['markers']['feed']['direction_deg'], 90)
        self.assertEqual(contract['markers']['other']['position_cm'], [0., 0.])
        self.assertIn('metric_quality', data)
        line = dict(points=[[0., 10.], [100., 10.]], length_cm=10.)
        ruler = scale.ruler_line_calibration(line, positive_direction_px=[1, 0])
        ruler['dimension_intent'] = '1d_only'
        meta['scale_calibration'] = scale.calibration_to_json_value(ruler)
        data, meta['metric_coordinate_contract'] = registered_annotation_rows(rows, meta, confirmed_cfr_fps=20, time_evidence='synthetic native cadence')
        result = normalize_rows(rows.assign(**data), meta, 'test', Path('x'))
        np.testing.assert_allclose(result.ruler_s_cm, [1., 3., 4.])
        np.testing.assert_allclose(result.ruler_velocity_cm_s.iloc[1:], [40., 20.])
        self.assertTrue(result.x.isna().all())

    def test_pixel_only_and_fallback_keep_raw(self):
        from core.annotation_geometry import registered_annotation_rows
        from core.camera_solution import freeze_camera_solution
        camera = freeze_camera_solution(camera_data({1: [[0, 0]], 2: [], 3: [], 4: [], 5: [[5, 0]]}), 5)
        rows = pd.DataFrame(dict(frame=[1, 3, 5], x=[1, 4, 6], y=[2, 2, 2]))
        data, contract = registered_annotation_rows(rows, dict(camera_anchor_keyframes=camera))
        self.assertEqual(contract['coordinate_dimension'], 'pixel')
        np.testing.assert_allclose(data['registered_x_px'], [1, np.nan, 1])
        self.assertEqual(data['camera_frame_status'][1], 'source_fallback')
        self.assertEqual(rows.x.tolist(), [1, 4, 6])

    def test_legacy_displacement_registers_markers_and_isolates_conflicting_frames(self):
        from core.annotation_geometry import registered_annotation_rows
        rows = pd.DataFrame(dict(frame=[1, 2, 2, 3, 4], x=[30., 30., 31., 30., 40.], y=20.,
                                 camera_motion_dx=[10., 5., 6., np.nan, 20.], camera_motion_dy=0.))
        columns, contract = registered_annotation_rows(rows, dict(
            legacy_displacement_space='reference_to_source_px', scale_calibration=10.,
            info_points=dict(axis_origin=dict(x=20., y=10., frame=1),
                             hive_x_px=35., hive_y_px=20., hive_reference_frame=4)))
        np.testing.assert_allclose(columns['registered_x_cm'], [1., np.nan, np.nan, np.nan, 1.])
        self.assertEqual(columns['camera_frame_status'].tolist(),
                         ['legacy_displacement', 'unregistered', 'unregistered', 'unregistered', 'legacy_displacement'])
        np.testing.assert_allclose(contract['markers']['hive']['position_cm'], [.5, 1.])
        self.assertIn('legacy_displacement_sha256', contract)


class MigrationTests(unittest.TestCase):
    def test_saved_uniform_bars_inherit_the_old_isotropic_scale(self):
        from core.geometry_revision import inspect_revision

        line = dict(id='L1', points=[[10., 10.], [110., 10.]], reference_frame=2, placement_frame=2,
                    lengths_cm=[dict(segment=0, cm=10.)])
        old = dict(type='uniform', mean=10., lines=[line])
        camera = dict(enabled=True, model='translation', keyframes={'1': [[0, 0]], '3': [[.8, 0]]})
        report = inspect_revision(dict(scale_calibration=old, camera_anchor_keyframes=camera,
                                       info_video=dict(size=[150, 100], fps=25, total_frames=3)))
        self.assertEqual(report['status'], 'equivalent')
        self.assertEqual(report['candidate']['camera_anchor_keyframes'], camera)
        converted = report['candidate']['scale_calibration']
        self.assertEqual(converted['uniform_basis'], 'inherited_legacy_uniform')
        self.assertEqual(converted['lines'], old['lines'])
        self.assertIn('camera_coordinates_changed', report['camera_review_issues'])
        pts = np.array([[0., 0.], [20., 80.], [140., 35.]])
        np.testing.assert_allclose(scale.pixels_to_metric(old, pts), scale.pixels_to_metric(converted, pts))
        variable = dict(old, type='projective_1d', lines=[dict(line, points=[[10,10], [60,10], [110,10]],
                       lengths_cm=[dict(segment=0, cm=3.), dict(segment=1, cm=7.)])])
        self.assertNotEqual(inspect_revision(dict(scale_calibration=variable, info_video=dict(size=[150, 100])))['status'], 'equivalent')

    def test_automatic_camera_upgrade_requires_two_valid_projection_domains(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from core.geometry_revision import inspect_revision

        legacy_pose = np.eye(3)
        legacy_pose[0, 2] = 5.
        old = SimpleNamespace(bounds=(1, 3), matrix=lambda frame: np.full((3, 3), np.nan) if frame == 1 else legacy_pose,
                              frame_quality=lambda frame: dict(status='legacy'))
        new = SimpleNamespace(bounds=(1, 3), matrix=lambda frame: np.eye(3), frame_quality=lambda frame: dict(status='observed'))
        camera = dict(enabled=True, model='translation', keyframes={'1': [[2., 3.]]})
        with patch('core.geometry_revision.saved_camera_motion', side_effect=[old, new]):
            report = inspect_revision(dict(camera_anchor_keyframes=camera, info_video=dict(size=[100, 80])))
        self.assertEqual(report['status'], 'legacy')
        self.assertIn('unregistered_frame_1', report['issues'])
        self.assertEqual(report['camera_comparison']['paired'], 2)
        self.assertEqual(report['max_camera_delta_px'], 5.)

    def test_uniform_revision_retains_unbounded_historical_measurement(self):
        from core.annotation_geometry import registered_annotation_rows
        from core.geometry_revision import inspect_revision

        meta = dict(scale_calibration=10., info_video=dict(size=[50, 50]))
        rows = pd.DataFrame(dict(frame=[1, 1], track_id=[1, 2], x=[1., 65.], y=[55., 2.]))
        report = inspect_revision(meta)
        old, _ = registered_annotation_rows(rows, meta)
        new, _ = registered_annotation_rows(rows, dict(meta, **report['candidate']))
        self.assertEqual(report['status'], 'equivalent')
        self.assertEqual(old['metric_status'].tolist(), new['metric_status'].tolist())
        np.testing.assert_allclose(old['registered_x_cm'], new['registered_x_cm'])

    def test_legacy_decisions(self):
        from core.geometry_revision import inspect_revision
        legacy = dict(scale_calibration=10., info_video=dict(width=100, height=80))
        decision = inspect_revision(legacy)
        self.assertEqual(decision['status'], 'equivalent')
        self.assertEqual(decision['previous']['scale_calibration'], 10.)
        self.assertEqual(decision['candidate']['scale_calibration']['geometry_engine_version'], 'uniform-v2')
        self.assertEqual(inspect_revision(decision['candidate'])['status'], 'current')
        for typ in ['projective_1d', 'affine', 'homography', 'local_field']:
            report = inspect_revision(dict(legacy, scale_calibration=dict(type=typ, mean=10.)))
            self.assertEqual(report['status'], 'legacy')
            self.assertIn('missing_scale_observations', report['issues'])

    def test_invalid_legacy_ruler_retains_original_and_review_diagnostic(self):
        from core.geometry_revision import inspect_revision
        points = [[10., 10.], [60., 20.], [110., 10.]]
        old = dict(type='projective_1d', mean=10., lines=[dict(id='L1', points=points,
                   segments_cm=[5., 5.], raw_observations=[dict(frame=1, source_px=p) for p in points])])
        meta = dict(scale_calibration=old, info_video=dict(size=[200, 120]))
        result = inspect_revision(meta)
        self.assertEqual(result['status'], 'legacy')
        self.assertIn('ruler_review_required', result['issues'])
        self.assertEqual(result['previous']['scale_calibration'], old)
        self.assertEqual(result['candidate']['scale_calibration'], old)

    def test_batch_revision_backups_and_retry(self):
        import json
        import sqlite3
        import tempfile
        from contextlib import closing
        from pathlib import Path
        from core.geometry_revision import migrate_copy
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'case.sqlite'
            dest = Path(temp) / 'revisions'
            with closing(sqlite3.connect(source)) as db:
                db.executescript("PRAGMA application_id=0x41524755; PRAGMA user_version=1; CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT); CREATE TABLE reviewed_detections(frame INTEGER,_row_order INTEGER)")
                db.executemany('INSERT INTO metadata VALUES (?,?)', [(k,json.dumps(v)) for k,v in dict(columns=['frame'],scale_calibration=10.,info_video=dict(size=[100,80])).items()])
                db.commit()
            original = source.read_bytes()
            self.assertEqual(migrate_copy(source, dest)['status'], 'equivalent')
            self.assertFalse(dest.exists())
            report = migrate_copy(source, dest, apply=True)
            revision = Path(report['revision'])
            with closing(sqlite3.connect(revision)) as db:
                saved = json.loads(db.execute("SELECT value FROM metadata WHERE key='scale_calibration'").fetchone()[0])
                self.assertTrue(json.loads(db.execute("SELECT value FROM metadata WHERE key='geometry_revision'").fetchone()[0])['activated'])
            self.assertEqual(saved['geometry_engine_version'], 'uniform-v2')
            self.assertEqual(migrate_copy(source, dest, apply=True)['revision'], str(revision))
            revision.unlink()  # simulate interruption after publishing the backup
            self.assertEqual(migrate_copy(source, dest, apply=True)['revision'], str(revision))
            self.assertEqual(source.read_bytes(), original)

    def test_camera_change_preserves_original(self):
        from core.geometry_revision import inspect_revision
        camera = dict(enabled=True, model='translation', keyframes={'1': [[0, 0]], '3': [[.8, 0]]})
        meta = dict(camera_anchor_keyframes=camera, info_video=dict(width=100, height=80, fps=30, total_frames=3))
        report = inspect_revision(meta)
        self.assertEqual(report['status'], 'review')
        self.assertGreater(report['max_camera_delta_px'], .1)
        self.assertNotIn('geometry_engine_version', camera)


class DocumentationTests(unittest.TestCase):
    def test_paired_geometry_topics(self):
        import json
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        for chapter, keys in [('09', ['Ruler 1D', 'Ruler-based 2D', 'Local field', 'Review Scale']),
                              ('10', ['Camera review settings', 'bounded_hold', 'source_fallback', 'PTS']),
                              ('11', ['${origin}', 'direction_px']),
                              ('17', ['metric_quality', 'registered_origin', 'cm_along_ruler', 'geometry_time_us'])]:
            for lang in ('en', 'zh'):
                text = next((root / 'docs' / lang).glob(chapter + '*.md')).read_text('utf8')
                for key in keys:
                    self.assertIn(key, text, (chapter, lang, key))
        translations = json.loads((root / 'translations/zh_CN.json').read_text('utf8'))[1]
        for label in ('Camera review settings', 'Review Scale', 'Ruler 1D', 'Ruler-based 2D', 'Local field',
                      'Review 2D fit', 'ROI model disagreement', 'Expanded Camera preview exceeds the pixel budget.'):
            self.assertTrue(translations.get(label), label)


class ViewportTests(unittest.TestCase):
    def test_hud_pan_zoom_and_ruler(self):
        from rendering.hud_renderer import viewport_scale_bar
        plane = dict(type='homography', matrix_px_to_cm=[[.1,0,0],[0,.1,0],[.001,0,1]], mean=10.)
        first = viewport_scale_bar(plane,(0,0,300,300),1.)
        second = viewport_scale_bar(plane,(350,0,650,300),1.)
        for start, end, cm in (first, second):
            physical = scale.pixels_to_metric(plane,np.array([start,end]))
            self.assertAlmostEqual(np.linalg.norm(physical[1]-physical[0]),cm,places=5)
        self.assertFalse(np.allclose(first[1]-first[0],second[1]-second[0]))
        ruler = scale.ruler_line_calibration(dict(points=[[20,20],[20,220]],length_cm=20),positive_direction_px=[0,1])
        start,end,cm = viewport_scale_bar(ruler,(0,0,100,230),2.)
        self.assertEqual(start[0],end[0])
        self.assertAlmostEqual(np.linalg.norm(end-start)/10,cm)
        self.assertIsNone(viewport_scale_bar(ruler,(30,0,120,230),1.))

    def test_adaptive_grid_detects_curves_and_holes(self):
        def project(p):
            result = np.column_stack([p[:,0], 50*np.sin(p[:,0]/100*np.pi)])
            result[(p[:,0]>45)&(p[:,0]<55)] = np.nan
            return result
        runs=scale.adaptive_grid_segments([np.array([[0.,0.],[100.,0.]])],project,.25)
        self.assertEqual(len(runs),2)
        for run in runs:
            r=np.asarray(run)
            self.assertGreater(len(r),2)
            self.assertTrue(np.all(r[:,0]<=45) or np.all(r[:,0]>=55))

    def test_metric_overlay_uses_camera_reference_for_implicit_origin(self):
        from types import SimpleNamespace
        from ui.operations.scale import OperationsScaleMixin

        def matrix(frame):
            motion = np.eye(3)
            motion[0, 2] = {1: np.nan, 7: 0, 8: 3}[frame]
            return motion

        def map_point(warp, x, y):
            return tuple((warp @ [x, y, 1.])[:2])

        window = SimpleNamespace(
            marker_reference_point=lambda key: None,
            axis_vector=lambda reference, calibration: None,
            camera_geometry_reference_frame=lambda: 7,
            camera_expanded_canvas_enabled=lambda: False,
            camera_enabled_for_display=lambda: True,
            camera_motion_matrix_for_frame=matrix,
            camera_reference_matrix=lambda start, end, **_: matrix(end) @ np.linalg.inv(matrix(start)),
            camera_canvas_transform_point=map_point,
            current_frame=8,
            scale_revision_stale=lambda calibration: False,
            metric_grid_size_spin=SimpleNamespace(value=lambda: 5.),
            metric_grid_scope_combo=SimpleNamespace(currentData=lambda: 'canvas'),
        )
        scene = OperationsScaleMixin.metric_overlay_scene(window, dict(type='uniform', mean=10.))
        self.assertEqual(scene['origin'], (0., 0.))
        self.assertEqual(map_point(scene['transform'], *scene['origin']), (3., 0.))
        window._display_geometry_review = {'calibration': dict(type='uniform', mean=10.)}
        source_scale = dict(type='uniform', mean=10., lines=[dict(reference_frame=8)])
        scene = OperationsScaleMixin.metric_overlay_scene(window, source_scale)
        self.assertEqual(scene['origin'], (3., 0.))
        self.assertEqual(map_point(scene['transform'], *scene['origin']), (3., 0.))
        scene = OperationsScaleMixin.metric_overlay_scene(window, source_scale, origin_override=(11., 5., 8))
        self.assertEqual(scene['origin'], (11., 5.))
        self.assertTrue(scene['has_origin'])
