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


class ContractTests(unittest.TestCase):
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
        meta['scale_calibration'] = scale.calibration_to_json_value(scale.ruler_line_calibration(line, positive_direction_px=[1, 0]))
        data, meta['metric_coordinate_contract'] = registered_annotation_rows(rows, meta)
        result = normalize_rows(rows.assign(**data), meta, 'test', Path('x'))
        np.testing.assert_allclose(result.ruler_s_cm, [1., 3., 4.])
        np.testing.assert_allclose(result.ruler_velocity_cm_s.iloc[1:], [40., 20.])
        self.assertTrue(result.x.isna().all())

    def test_pixel_only_and_fallback_keep_raw(self):
        from core.annotation_geometry import registered_annotation_rows
        camera = camera_data({1: [[0, 0]], 2: [], 3: [], 4: [], 5: [[5, 0]]})
        rows = pd.DataFrame(dict(frame=[1, 3, 5], x=[1, 4, 6], y=[2, 2, 2]))
        data, contract = registered_annotation_rows(rows, dict(camera_anchor_keyframes=camera))
        self.assertEqual(contract['coordinate_dimension'], 'pixel')
        np.testing.assert_allclose(data['registered_x_px'], [1, np.nan, 1])
        self.assertEqual(data['camera_frame_status'][1], 'source_fallback')
        self.assertEqual(rows.x.tolist(), [1, 4, 6])


class MigrationTests(unittest.TestCase):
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
        for chapter, keys in [('09', ['Ruler 1D', 'Ruler-based 2D', 'Local field', 'Geometry revision']),
                              ('10', ['Camera review settings', 'bounded_hold', 'source_fallback', 'PTS']),
                              ('11', ['${origin}', 'direction_px']),
                              ('16', ['metric_quality', 'registered_origin', 'cm_along_ruler', 'geometry_time_us'])]:
            for lang in ('en', 'zh'):
                text = next((root / 'docs' / lang).glob(chapter + '*.md')).read_text('utf8')
                for key in keys:
                    self.assertIn(key, text, (chapter, lang, key))
        translations = json.loads((root / 'translations/zh_CN.json').read_text('utf8'))[1]
        for label in ('Camera review settings', 'Geometry revision', 'Ruler 1D', 'Ruler-based 2D', 'Local field'):
            self.assertTrue(translations.get(label), label)
