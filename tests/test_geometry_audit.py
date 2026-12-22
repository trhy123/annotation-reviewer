import unittest
from pathlib import Path
import tempfile
from unittest.mock import patch

import numpy as np
import pandas as pd

from core.annotation_geometry import registered_export_coordinates
from core.camera_geometry import (
    CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY, expanded_motion_bounds, inverse_camera_matrices, projection_domain_mask,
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
        self.assertEqual(review['status'], 'compatible_with_declared_noise')
        self.assertGreater(review['max_roi_disagreement_px'], options['max_disagreement_px'])
        self.assertEqual(review['eligible_roi_disagreement_px'], 0.)
        self.assertFalse(review['candidates']['perspective']['has_redundant_anchors'])
        self.assertEqual(set(review_camera_models(ref, current, mode='translation', **options)['candidates']), {'translation'})

    def test_saved_reviewed_auto_resists_one_outlier_and_uses_supported_rotation(self):
        from workers.csv_save import expand_camera_motion_for_save

        ref = np.array([[10., 10.], [90., 10.], [90., 90.], [10., 90.], [50., 50.], [30., 60.]])
        review = dict(policy='roi-reviewed-auto-v1', roi_px=[[0, 0], [100, 0], [100, 100], [0, 100]],
                      observation_sigma_px=.3, max_disagreement_px=1.)
        delta = [.35, 1.3]
        angle = np.array([[1.02, -.06], [.06, 1.02]])
        translated = ref + delta
        translated[-1] += [15, 10]
        for model, linear, points in (('translation', np.eye(2), translated),
                                      ('similarity', angle, ref @ angle.T + delta)):
            keyframes = {1: ref.tolist(), 3: points.tolist()}
            payload = dict(enabled=True, anchor_count=6, geometry_engine_version=CAMERA_ENGINE_V2,
                           model='auto', keyframes=keyframes, review=review)
            motion = saved_camera_motion(payload)
            self.assertEqual(motion.reviewed_model(), model)
            np.testing.assert_allclose(motion.matrix(2)[:2, :2], (linear + np.eye(2)) / 2, atol=1e-10)
            np.testing.assert_allclose(motion.matrix(3)[:2, 2], delta, atol=1e-10)
            expanded = expand_camera_motion_for_save([1, 2, 3], keyframes, 6,
                geometry_engine_version=CAMERA_ENGINE_V2, review=review)
            np.testing.assert_allclose(list(expanded.values()), motion.matrices([1, 2, 3])[:, :2, 2])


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
        lines = grid_polylines(horizon, 100, 80)
        self.assertTrue(lines)
        self.assertLess(np.vstack(lines)[:, 0].max(), 50.)
        self.assertTrue(any(20 < p[0][0] < 35 for p in lines))

    def test_registered_export_cancels_camera_motion_and_respects_hive_frame(self):
        rows = pd.DataFrame({'frame': [1, 2], 'x': [100., 140.], 'y': [80., 80.]})
        cal = dict(type='uniform', mean=20.)
        camera = dict(enabled=True, model='translation', keyframes={'1': [[40., 50.]], '2': [[80., 50.]]})
        from core.camera_solution import freeze_camera_solution
        camera = freeze_camera_solution(camera, 2)  # Explicit editor/save phase.
        metadata = dict(scale_calibration=cal, camera_anchor_keyframes=camera,
                        info_points=dict(hive_x_px=100., hive_y_px=40., hive_reference_frame=2))
        physical, basis = registered_export_coordinates(rows, metadata)
        np.testing.assert_allclose(physical, [[2., 2.], [2., 2.]])
        self.assertEqual(basis['space'], 'registered_origin')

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
            automatic = fit_planar_calibration(bars, [], pixel_corners=corners)
            self.assertEqual(automatic['status'], 'complex_model_needs_independent_validation')
            result = fit_planar_calibration(bars, [], pixel_corners=corners, requested='affine')
            self.assertEqual(result['status'], 'constraints_compatible')
            self.assertEqual(result['validation_level'], 'conditional_minimum_constraints')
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


class GridOutputTests(unittest.TestCase):
    def test_conditional_plane_grid_extends_beyond_measurement_without_changing_export(self):
        import pandas as pd
        from core.annotation_geometry import registered_annotation_rows
        from core.scale_calibration import fit_ruler_line, restricted_ruler_calibration

        roi = [[0, 0], [200, 0], [200, 200], [0, 200]]
        region = np.array([[-80, -30], [340, -30], [340, 300], [-80, 300]])
        line = dict(points=[[100., 10.], [100., 160.], [100., 205.]],
                    lengths_cm=[dict(segment=0, cm=15.), dict(segment=1, cm=5.)])
        ruler = fit_ruler_line(line, positive_direction_px=(0., 1.))
        fit = restricted_ruler_calibration(ruler, cross_direction_px=(1., 0.),
                                           cross_scale_px_per_cm=10., cross_scale_reference_px=(100., 10.),
                                           pixel_corners=roi)
        fit = dict(calibration_to_json_value(fit), scale_editor={'area': 'manual'})
        points = pd.DataFrame(dict(frame=[1, 1], x=[50., 280.], y=[40., 40.], track_id=[1, 2]))
        meta = dict(scale_calibration=fit, info_points=dict(axis_origin=dict(x=100., y=-80.)))
        _, before = registered_annotation_rows(points, meta)
        full = grid_polylines(fit, 420, 330, origin_px=(100., -80.), pixel_corners=region)
        self.assertLess(np.vstack(full)[:, 0].min(), -70.)
        self.assertGreater(np.vstack(full)[:, 0].max(), 330.)
        support = grid_polylines(fit, 420, 330, origin_px=(100., -80.), pixel_corners=region, scope='measurement')
        self.assertTrue(((np.vstack(support) >= -1e-7) & (np.vstack(support) <= 200. + 1e-7)).all())
        data, after = registered_annotation_rows(points, meta)
        self.assertEqual(before, after)
        self.assertEqual(list(data['metric_status']), ['valid', 'extrapolated'])
        self.assertEqual(after['markers']['origin']['position_cm'], [0., 0.])
        self.assertEqual(after['markers']['origin']['status'], 'extrapolated')

    def test_visible_grid_survives_cache_tile_crossing_the_calibration_horizon(self):
        from PySide6.QtCore import QRectF
        from rendering.metric_grid import MetricGridPathCache

        matrix = np.array([[.04, 0., 0.], [0., .04, 0.], [-.0048, 0., 1.]])
        calibration = dict(type='homography', matrix_px_to_cm=matrix.tolist())
        grid = dict(calibration=calibration, spacing=5., samples=33, origin=(0., 0.), signature='plane')
        cache = MetricGridPathCache()
        rect = QRectF(140, 30, 50, 80)
        path = cache.path(grid, rect, np.eye(3))
        self.assertFalse(path.isEmpty())
        self.assertEqual(cache.path(grid, rect, -np.eye(3)), path)
        for index in range(0, path.elementCount(), 2):
            ends = [path.elementAt(index), path.elementAt(index + 1)]
            px = np.array([(point.x, point.y) for point in ends])
            self.assertTrue(((px >= [140 - 1e-8, 30 - 1e-8]) & (px <= [190 + 1e-8, 110 + 1e-8])).all())
            cm = (px @ matrix[:2, :2].T) / (1 - .0048 * px[:, :1])
            axis = np.ptp(cm, axis=0).argmin()
            np.testing.assert_allclose(cm[:, axis] / 5., round(cm[0, axis] / 5.), atol=1e-10)
        partial = cache.path(grid, QRectF(140, 30, 90, 80), np.eye(3))
        self.assertFalse(partial.isEmpty())
        self.assertLess(partial.boundingRect().right(), 1 / .0048)

        from rendering.export_annotations import finish_export_frame

        grid.update(transform=np.eye(3), reference_to_motion=None,
                    style=dict(color=(255, 255, 255), alpha=255, width=2., style='solid', outline_width=0.))
        options = dict(metric_grid=grid, show_hud=False)
        picture = np.zeros((120, 240, 3), np.uint8)
        cropped = finish_export_frame(picture, 1, {}, {}, options, (140, 30, 50, 80), None)
        # At (156.25, 62.5) the plane has coordinates (25, 10) cm.
        self.assertGreater(int(cropped[31:35, 15:18].max()), 200)

    def test_fixed_field_grid_uses_the_saved_domain_inside_an_expanded_view(self):
        from PySide6.QtCore import QRectF
        from rendering.metric_grid import MetricGridPathCache

        bars = [dict(id='a', points=[[0., 20.], [200., 20.]], lengths_cm=[dict(segment=0, cm=10.)]),
                dict(id='b', points=[[50., 0.], [50., 200.]], lengths_cm=[dict(segment=0, cm=11.)])]
        field = fixed_local_field(dict(type='local_field', lines=bars),
                                  anchor_px=(0., 0.), domain_px=(0., 0., 250., 250.))
        grid = dict(calibration=field, spacing=5., samples=33, origin=(25., 25.), signature='field')
        path = MetricGridPathCache().path(grid, QRectF(-30, -30, 310, 310), np.eye(3))
        self.assertFalse(path.isEmpty())
        self.assertTrue(QRectF(0, 0, 250, 250).contains(path.boundingRect()))

        view = np.array([[1., .07, 15.], [-.04, 1., 17.], [.0003, 0., 1.]])
        region = np.array([[-120, -120], [460, -120], [460, 460], [-120, 460]])
        rebased = rebase_calibration(field, view)
        origin = transform_points_homography([grid['origin']], np.linalg.inv(view))[0]
        lines = grid_polylines(rebased, 580, 580, pixel_corners=region, origin_px=origin)
        self.assertGreaterEqual(len(lines), 4)
        mapped = transform_points_homography(np.vstack(lines), view)
        self.assertTrue(((mapped >= -1e-8) & (mapped <= 250 + 1e-8)).all())

    def test_invalid_expanded_camera_export_fails_before_warping(self):
        from rendering.reviewer_render import prepare_expanded_camera_canvas

        motions = [([[1, 0, 0], [0, 1, 0], [.02, 0, 1]], 'horizon'),
                   (np.diag([.0002, .0002, 1]), 'pixel budget'),
                   (np.zeros((3, 3)), 'invalid frame')]
        for matrix, message in motions:
            options = dict(expanded_camera_canvas=True, camera_motion_by_frame={1: dict(homography=matrix)})
            result = prepare_expanded_camera_canvas(options, 100, 80, 1)
            self.assertEqual(result['source_fallback_frames'], [] if message == 'pixel budget' else [1])
            if message == 'pixel budget':
                self.assertEqual((result['width'], result['height']), (100, 80))
        with self.assertRaisesRegex(ValueError, 'geometry is invalid'):
            prepare_expanded_camera_canvas(dict(expanded_camera_canvas=True, expanded_canvas_geometry=None), 100, 80, 1)

    def test_known_grid_coordinates_in_normal_stabilized_and_cropped_exports(self):
        from rendering.export_annotations import finish_export_frame

        plane = np.array([[.055, .009, -.4], [-.004, .06, .3], [.0015, -.0006, 1.]])
        origin = np.array([68., 52., 1.])
        placement = np.array([[1.02, .04, 7.], [-.06, 1., 12.], [.0006, .0002, 1.]])
        poses = [np.eye(3), np.array([[.99, -.08, 17.], [.06, 1.02, 10.], [.0008, -.0003, 1.]])]
        offset = np.array([[1., 0., 16.], [0., 1., 11.], [0., 0., 1.]])
        crop = (14, 13, 155, 119)
        style = dict(color=(255, 255, 255), alpha=255, width=2., style='solid', outline_width=0.)
        calibration = dict(type='homography', matrix_px_to_cm=plane.tolist())
        projected_origin = plane @ origin
        origin_cm = projected_origin[:2] / projected_origin[2]
        grid = dict(calibration=calibration, spacing=2., samples=33, origin=tuple(origin[:2]),
                    signature='known plane', style=style)

        def check_region(image, expected, delta, lit):
            reference = np.linalg.solve(plane, [*(origin_cm + delta), 1.])
            point = expected @ np.linalg.solve(placement, reference)
            x, y = np.rint(point[:2] / point[2] - crop[:2]).astype(int)
            self.assertTrue(2 <= x < crop[2] - 2 and 2 <= y < crop[3] - 2)
            brightness = int(image[y-1:y+2, x-1:x+2].max())
            if lit:
                self.assertGreater(brightness, 170)
            else:
                self.assertEqual(brightness, 0)

        for expanded in (False, True):
            stable = []
            grid.update(transform=offset @ np.linalg.inv(placement),
                        reference_to_motion=None if expanded else np.linalg.inv(placement))
            for frame, pose in enumerate(poses, 1):
                details = dict(camera_motion=dict(homography=pose.tolist()))
                image = finish_export_frame(np.zeros((148, 192, 3), np.uint8), frame, {}, details,
                                            dict(metric_grid=grid, show_hud=False), crop, None)
                for cm in ([2., 2.], [2., 2.45], [2.45, 2.], [0., 2.]):
                    check_region(image, offset if expanded else pose, cm, True)
                check_region(image, offset if expanded else pose, [1., 1.], False)
                stable.append(image)
            if expanded:
                np.testing.assert_array_equal(*stable)
            else:
                self.assertFalse(np.array_equal(*stable))

    def test_scalar_y_ticks_increase_upward_like_positive_y_marker(self):
        from PySide6.QtCore import QRectF
        from rendering.metric_grid import metric_axis_geometry

        _, ticks = metric_axis_geometry(5., (50., 50.), np.eye(3), QRectF(0, 0, 100, 100), lambda scale: 5., 2.)
        self.assertIn(((50., 25.), 5.), [(point, value) for _, point, value, horizontal in ticks if not horizontal])
        self.assertFalse(any(value == 0 for _, _, value, _ in ticks))


def wait_for_scale_result(window):
    from time import monotonic, sleep
    from PySide6.QtWidgets import QApplication

    window.scale_draft.request_now()
    deadline = monotonic() + 18.
    while monotonic() < deadline:
        QApplication.processEvents()
        if not window.scale_draft.pending:
            return window.scale_draft.result
        sleep(.01)
    raise AssertionError('Scale validation did not finish')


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
        self.project_folder = Path(directory.name)
        settings = Path(directory.name) / 'settings.ini'
        ini = QSettings(str(settings), QSettings.Format.IniFormat)
        ini.setValue('recovery/enabled', '0')
        ini.sync()
        with patch('ui.window.SETTINGS_INI_PATH', settings), patch('app.config.SETTINGS_INI_PATH', settings):
            self.window = MainWindow()
        self.window._recovery_enabled = False

    def tearDown(self):
        from PySide6.QtCore import QEvent
        from shiboken6 import isValid

        self.window.session.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertFalse(isValid(self.window))

    def test_auto_three_tick_review_defaults_to_an_explicit_transverse_assumption(self):
        w = self.window
        w.session.width, w.session.height = 320, 240
        w.begin_scale_edit()
        w.scale_pending_bars = [dict(id='L1', points=[[40., 25.], [40., 145.], [40., 195.]],
                                     lengths_cm=[dict(segment=0, cm=15.), dict(segment=1, cm=5.)],
                                     reference_frame=1)]
        count = len(w.session.commands)
        dialog = w.open_geometry_review('auto')
        self.assertEqual(dialog.model.currentData(), 'auto')
        self.assertEqual(dialog.solve_mode(), 'restricted')
        self.assertTrue(dialog.cross_axis_assumption.isChecked())
        self.assertFalse(dialog.form.isRowVisible(dialog.inputs['scale']))
        self.assertTrue(dialog.confirm_button.isEnabled(), dialog.diagnostics.toPlainText())
        self.assertEqual(dialog.preview['calibration']['cross_scale_assumption'], 'equal_at_first_tick')
        self.assertEqual(len(w.session.commands), count)
        self.app.processEvents()
        compact_height = dialog.height()
        self.assertLess(compact_height, 420)
        dialog.advanced.setChecked(True)
        self.app.processEvents()
        self.assertTrue(dialog.diagnostics.isVisible())
        self.assertGreater(dialog.height(), compact_height + 100)
        dialog.advanced.setChecked(False)
        self.app.processEvents()
        self.assertLessEqual(dialog.height(), compact_height + 12)
        dialog.cross_axis_assumption.setChecked(False)
        self.assertTrue(dialog.form.isRowVisible(dialog.inputs['scale']))
        dialog.select_model('ruler_1d')
        dialog.recalculate()
        self.assertEqual(dialog.preview['calibration']['type'], 'ruler_1d')
        dialog.reject()
        self.assertEqual(len(w.session.commands), count)

    def test_camera_revision_keeps_manual_scale_evidence_in_its_definition_frame(self):
        from core.camera_geometry import CAMERA_ENGINE_V2, camera_geometry_fingerprint
        from core.scale_calibration import ruler_line_calibration, restricted_ruler_calibration

        w = self.window
        camera = dict(enabled=True, model='translation', anchor_count=1, geometry_reference_frame=2,
                      geometry_engine_version=CAMERA_ENGINE_V2, keyframes={1: [[0., 0.]], 2: [[7., 3.]]})
        original = dict(id='L1', points=[[40., 25.], [40., 145.], [40., 195.]],
                        lengths_cm=[dict(segment=0, cm=15.), dict(segment=1, cm=5.)],
                        reference_frame=1, placement_frame=2,
                        raw_observations=[dict(frame=1, source_px=[40., 25.]),
                                          dict(frame=2, source_px=[47., 148.]),
                                          dict(frame=2, source_px=[47., 198.])])
        ruler = ruler_line_calibration(original, positive_direction_px=(0., 1.))
        roi = [[0., 0.], [320., 0.], [320., 240.], [0., 240.]]
        saved = restricted_ruler_calibration(ruler['ruler_fit'], cross_direction_px=(1., 0.),
            cross_scale_px_per_cm=12., cross_scale_reference_px=(160., 100.), pixel_corners=roi)
        saved['cross_scale_assumption'] = 'measured'
        w.session.scale_calibration = saved
        preview, ready = w.scale_for_camera_revision(saved, camera)
        self.assertTrue(ready)
        self.assertEqual(preview['measurement_roi_px'], roi)
        self.assertEqual(preview['cross_scale_reference_px'], [160., 100.])
        self.assertEqual(preview['cross_direction_px'], [1., 0.])
        self.assertEqual(preview['lines'][0]['reference_frame'], 1)
        np.testing.assert_allclose(preview['lines'][0]['points'], original['points'])
        self.assertEqual(preview['camera_geometry_fingerprint'], camera_geometry_fingerprint(camera))
        self.assertNotIn('camera_geometry_fingerprint', w.current_committed_scale_calibration())

        field = fixed_local_field(dict(type='local_field', lines=[original]), anchor_px=(10., 15.),
                                  domain_px=(0., 0., 320., 240.))
        candidate, ready = w.scale_for_camera_revision(field, camera)
        self.assertTrue(ready)
        self.assertEqual(candidate['field_anchor_px'], [10., 15.])
        self.assertEqual(candidate['field_domain_px'], [0., 0., 320., 240.])

    def test_auto_recalculates_missing_and_uniform_ruler_without_freezing_model(self):
        w = self.window
        w.session.width, w.session.height = 320, 240
        w.begin_scale_edit()
        line = dict(id='L1', points=[[20., 20.], [60., 20.], [100., 20.], [140., 20.]],
                    lengths_cm=[dict(segment=0, cm=4.), dict(segment=2, cm=4.)])
        w.scale_pending_bars = [line]
        dialog = w.open_geometry_review('auto')
        self.assertEqual(dialog.model.currentData(), 'auto')
        self.assertFalse(dialog.confirm_button.isEnabled())
        self.assertIsNone(dialog.preview)
        self.assertIn('2', dialog.diagnostics.toPlainText())
        item = next(i for i in range(dialog.locate.count()) if dialog.locate.itemData(i) == ('L1', 1, 'interval'))
        self.assertGreater(item, 0)
        with patch.object(w, 'open_scale_segment_editor') as editor:
            dialog.locate.setCurrentIndex(item)
            dialog.locate.activated.emit(item)
        self.assertEqual(editor.call_args.args[:2], (0, 1))
        line['lengths_cm'].append(dict(segment=1, cm=4.))
        dialog.recalculate()
        self.assertTrue(dialog.confirm_button.isEnabled(), dialog.diagnostics.toPlainText())
        self.assertEqual(dialog.preview['calibration']['type'], 'uniform')
        self.assertEqual(dialog.model.currentData(), 'auto')
        dialog.reject()

    def test_constrained_tick_stays_on_line_and_imported_off_line_evidence_is_locatable(self):
        w = self.window
        w.session.width, w.session.height = 320, 240
        w.begin_scale_edit()
        line = dict(id='L1', points=[[20., 20.], [70., 20.], [120., 20.]],
                    lengths_cm=[dict(segment=0, cm=5.), dict(segment=1, cm=5.)],
                    reference_frame=1, placement_frame=1)
        w.scale_pending_bars = [line]
        w.current_frame = 6
        w.set_scale_option('click_sigma_px', 1.)
        self.assertTrue(w.move_scale_point_to(0, 1, 70., 30., source_point=(70., 30.)))
        self.assertEqual(line['points'][1], [70., 20.])
        self.assertEqual(line['raw_click_points'][1], [70., 20.])
        self.assertEqual(line['raw_observations'][1]['source_px'], [70., 20.])
        self.assertEqual(line['raw_observations'][1]['frame'], 6)
        # Independent, previously recorded observations must still be reviewable.
        line['raw_click_points'][1] = [70., 30.]
        line['raw_observations'][1] = w.geometry_observation((70., 30.), 6)
        w.scale_evidence_changed()
        dialog = w.open_geometry_review('restricted')
        self.assertFalse(dialog.confirm_button.isEnabled())
        self.assertIn('L1', dialog.diagnostics.toPlainText())
        self.assertIn('10.000', dialog.diagnostics.toPlainText())
        self.assertIsNone(dialog.preview)
        with patch.object(w, 'sync_video_to_frame') as seek:
            point_choice = next(i for i in range(dialog.locate.count()) if dialog.locate.itemData(i) == ('L1', 1))
            dialog.locate.activated.emit(point_choice)
            seek.assert_called_with(6, update_panels=True)
        self.assertEqual(w.scale_selected_point, (0, 1))
        self.assertTrue(w.move_scale_point_to(0, 1, 70., 20., source_point=(70., 20.)))
        dialog.recalculate()
        self.assertTrue(dialog.confirm_button.isEnabled(), dialog.diagnostics.toPlainText())
        dialog.reject()

    def test_endpoint_reflow_keeps_middle_evidence_in_its_source_frame(self):
        w = self.window
        w.session.total_frames, w.session.width, w.session.height = 3, 320, 240
        w.load_camera_motion_from_working_df(compact_override=dict(
            enabled=True, model='translation', anchor_count=1, geometry_engine_version=CAMERA_ENGINE_V2,
            keyframes={'1': [[30., 30.]], '3': [[40.5, 35.25]]}))
        w.current_frame = 1
        w.begin_scale_edit()
        w.add_scale_bar()
        line = w.scale_pending_bars[0]
        mid = np.mean(line['points'], axis=0).tolist()
        line['points'].insert(1, mid)
        line['raw_observations'].insert(1, w.geometry_observation(mid))
        w.current_frame = 3
        x, y = line['points'][0]
        self.assertTrue(w.move_scale_point_to(0, 0, x, y + 1.))
        click = line['raw_observations'][1]
        self.assertEqual(click['frame'], 1)
        self.assertEqual(click['derived'], 'endpoint_move')
        np.testing.assert_allclose(click['source_px'], line['points'][1])
        registered, = w.scale_lines_at_reference([line], strict=True)
        np.testing.assert_allclose(registered['points'], line['points'])
        w.cancel_scale_edit()

    def test_calibrate_scale_has_six_full_width_rows_in_both_languages(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtTest import QTest
        from app import i18n
        from ui.widgets import CompactTextButton

        w = self.window
        w.show_calibration_page(w.scale_tab_widget)
        w.show()
        self.assertIs(w.command_mode_tabs.currentWidget(), w.calibrate_tab_widget)
        self.assertEqual(w.calibrate_tab_widget.count(), 3)
        self.assertIs(w.calibrate_tab_widget.widget(2), w.region_panel)
        self.addCleanup(i18n.install, self.app, 'en')
        from app.settings import apply_ui_theme
        self.addCleanup(apply_ui_theme, self.app, w.theme_combo.currentData())
        for theme in ('dark', 'light'):
            w.theme_combo.setCurrentIndex(w.theme_combo.findData(theme))
            for lang in ('en', 'zh_CN'):
                i18n.install(self.app, lang)
                for width in (400, 526, 789):
                    with self.subTest(theme=theme, lang=lang, width=width):
                        w.command_mode_tabs.setFixedWidth(width)
                        QTest.qWait(120)
                        page = w.scale_panel
                        self.assertEqual(page.body.count(), 6)
                        occupied, ratios = [], []
                        for index, widgets in enumerate(page.rows):
                            row = page.body.itemAt(index).layout()
                            areas = [widget.rect().translated(widget.mapTo(page.content, QPoint())) for widget in widgets]
                            self.assertEqual(areas[0].left(), row.geometry().left())
                            self.assertEqual(areas[-1].right(), row.geometry().right())
                            for area in areas:
                                self.assertTrue(page.content.rect().contains(area), (area, page.content.rect()))
                                self.assertFalse(any(other.intersects(area) for other in occupied))
                                occupied.append(area)
                            for widget in widgets:
                                if isinstance(widget, CompactTextButton):
                                    ratios.append((widget.width(), page.button_width(widget)))
                        self.assertEqual(page.horizontalScrollBar().isVisible(),
                                         page.content.minimumWidth() > page.viewport().width())
                        factor = max(actual / natural for actual, natural in ratios)
                        self.assertTrue(all(-1e-6 <= factor * natural - actual <= 1.01 for actual, natural in ratios))

    def test_open_legacy_grid_review_uses_saved_ruler_and_protects_original(self):
        from app.i18n import tr
        from core.annotation_store import ResultStore, metadata
        from PySide6.QtWidgets import QMessageBox

        w = self.window
        src = self.project_folder / 'legacy.sqlite'
        w.metric_grid_check.setChecked(True)
        rows = pd.DataFrame({'frame':[1], 'track_id':[1], 'x':[15.], 'y':[25.], 'w':[5.], 'h':[5.],
                             'class':['bee'], 'detected':[True], 'confidence':[95.]})
        lines = [dict(id='L1', points=[[20., 30.], [20., 180.], [20., 245.]],
                      reference_frame=1, placement_frame=1,
                      lengths_cm=[dict(segment=0, cm=15.), dict(segment=1, cm=5.)])]
        legacy = calibration_to_json_value(derive_calibration(lines))
        with ResultStore(src) as store:
            store.save(rows, metadata_values=dict(scale_calibration=legacy, info_video=dict(size=[200, 300])))
        original = src.read_bytes()
        with patch.object(QMessageBox, 'critical') as error:
            w.load_annotation(src, metadata_override={}, auto_open_video=False)
            error.assert_not_called()
        self.assertEqual(w.session.geometry_revision['status'], 'review')
        self.assertEqual(w.session.geometry_revision['candidate']['scale_calibration']['geometry_engine_version'],
                         'restricted-ruler-v2')
        w.show_geometry_revision()
        from PySide6.QtCore import Qt, QPoint
        dialog = w._geometry_review_dialog
        self.assertEqual(dialog.windowModality(), Qt.WindowModality.NonModal)
        original_payload = w.compact_scale_calibration()
        history = len(w.session.commands)
        dirty = w.session.dirty
        dialog.select_model('restricted')
        dialog.recalculate()
        self.assertEqual(w.canvas.metric_plane['calibration']['geometry_engine_version'], 'restricted-ruler-v2')
        self.assertEqual(w.compact_scale_calibration(), original_payload)
        self.assertEqual(len(w.session.commands), history)
        self.assertEqual(w.session.dirty, dirty)
        w.canvas.zoom_at(2., QPoint(20, 30))
        self.assertTrue(dialog.isVisible())
        dialog.reject()
        self.assertEqual(w.compact_scale_calibration(), original_payload)
        self.assertEqual(len(w.session.commands), history)
        w.show_geometry_revision()
        dialog = w._geometry_review_dialog
        dialog.select_model('restricted')
        dialog.recalculate()
        self.assertTrue(dialog.confirm_button.isEnabled())
        dialog.confirm_button.click()
        self.app.processEvents()
        self.assertEqual(len(w.session.commands), history + 1)
        self.assertEqual(w.compact_scale_calibration()['geometry_engine_version'], 'restricted-ruler-v2')
        with patch.object(w.session, 'rebuild', side_effect=AssertionError('Scale undo replayed the annotation history')):
            self.assertTrue(w._undo_once())
        self.assertEqual(w.compact_scale_calibration(), original_payload)
        self.assertFalse(w.session.geometry_revision['activated'])
        self.assertTrue(w._redo_once())
        self.assertTrue(w.session.geometry_revision['activated'])
        self.assertEqual(w.export_metric_grid()['calibration']['geometry_engine_version'], 'restricted-ruler-v2')
        self.assertTrue(src.samefile(w.session.geometry_revision_source))
        with self.assertRaisesRegex(ValueError, 'new file'):
            w.session.save_edited_as(src)
        revised = self.project_folder / 'reviewed.sqlite'
        w.session.save_edited_as(revised)
        self.assertEqual(src.read_bytes(), original)
        self.assertEqual(metadata(revised)['geometry_revision']['previous']['scale_calibration']['type'], 'projective_1d')
        w.load_annotation(revised, metadata_override={}, auto_open_video=False)
        self.assertEqual(w.export_metric_grid()['calibration']['geometry_engine_version'], 'restricted-ruler-v2')
        self.assertTrue(src.samefile(w.session.geometry_revision_source))

    def test_failed_planar_review_stays_open_and_preserves_the_active_scale(self):
        from PySide6.QtCore import Qt

        w = self.window
        w.session.width, w.session.height = 320, 240
        w.session.scale_calibration = 10.
        w.show()
        w.begin_scale_edit()
        w.scale_pending_bars = [dict(id='a', points=[[0., 30.], [120., 30.]], length_cm=12.)]
        dialog = w.open_geometry_review('auto')
        self.assertEqual(dialog.windowModality(), Qt.WindowModality.NonModal)
        dialog.select_model('affine')
        wait_for_scale_result(w)
        self.assertFalse(dialog.confirm_button.isEnabled())
        self.assertIsNone(dialog.preview)
        self.assertIn('a', dialog.diagnostics.toPlainText())
        self.assertFalse(w.apply_scale_edit())
        self.assertEqual(w.session.scale_calibration, 10.)
        w.scale_pending_bars.append(dict(id='b', points=[[10., 10.], [10., 110.]], length_cm=10.))
        dialog.select_model('auto')
        wait_for_scale_result(w)
        self.assertTrue(dialog.isVisible())
        self.assertTrue(dialog.confirm_button.isEnabled())
        before = len(w.session.commands)
        w._excluded_scale_ids.add('b')
        dialog.confirm_button.click()
        self.app.processEvents()
        self.assertEqual(len(w.session.commands), before)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.solve_mode(), 'uniform')
        dialog.reject()
        self.assertEqual(w.session.scale_calibration, 10.)

    def test_reviewed_camera_warps_the_preview_only_and_undo_restores_both_models(self):
        from core.annotation_store import ResultStore
        from PySide6.QtWidgets import QMessageBox

        w = self.window
        src = self.project_folder / 'camera.sqlite'
        rows = pd.DataFrame({'frame': [1, 2, 3], 'track_id': [1] * 3, 'class': ['bee'] * 3,
                             'x': [50., 50.5, 51.], 'y': [30.] * 3, 'w': [3.] * 3, 'h': [3.] * 3,
                             'detected': [1] * 3, 'confidence': [95.] * 3})
        camera = dict(enabled=True, model='translation', threshold=0, anchor_count=1,
                      keyframes={'1': [[20., 40.]], '3': [[21., 40.]]})
        with ResultStore(src) as store:
            store.save(rows, metadata_values=dict(scale_calibration=10., camera_anchor_keyframes=camera,
                info_video=dict(size=[200, 150], total_frames=3, fps=25)))
        with patch.object(QMessageBox, 'critical') as load_error:
            w.load_annotation(src, metadata_override={}, auto_open_video=False)
            load_error.assert_not_called()
        w.set_camera_canvas_mode('fixed_canvas', refresh=False)
        saved = w.compact_camera_state()
        history = len(w.session.commands)
        baseline = w.camera_motion_matrix_for_frame(2).copy()
        dialog = w.show_geometry_revision()
        self.assertEqual(dialog.model.findData('camera'), -1)
        self.assertFalse(dialog.camera_preview.isHidden())
        dialog.camera_preview.click()
        self.assertEqual(dialog.review_mode(), 'camera')
        dialog.recalculate()
        self.assertTrue(dialog.confirm_button.isEnabled(), dialog.diagnostics.toPlainText())
        w.show_frame(2)
        np.testing.assert_allclose(w.camera_motion_matrix_for_frame(2), baseline)
        self.assertEqual(w.compact_camera_state(), saved)
        self.assertEqual(len(w.session.commands), history)
        np.testing.assert_allclose(w.canvas.video_to_display_matrix[:2, 2],
                                   w._camera_canvas_cache['offset'] - np.array([.5, 0.]), atol=1e-9)
        dialog.reject()
        w.show_frame(2)
        np.testing.assert_allclose(w.canvas.video_to_display_matrix[:2, 2],
                                   w.camera_canvas_geometry(frame_id=2)['matrices'][2][:2, 2])
        dialog = w.show_geometry_revision()
        dialog.select_model('camera')
        dialog.recalculate()
        self.assertTrue(dialog.apply_choice())
        self.assertEqual(len(w.session.commands), history + 1)
        self.assertEqual(w.compact_camera_state()['review']['policy'], CAMERA_REVIEW_POLICY)
        self.assertTrue(w._undo_once())
        self.assertEqual(w.compact_camera_state(), saved)
        self.assertTrue(w._redo_once())
        self.assertEqual(w.compact_camera_state()['review']['policy'], CAMERA_REVIEW_POLICY)

    def test_camera_review_and_status_are_to_the_right_of_calibration_tabs(self):
        from PySide6.QtCore import QPoint, Qt
        from app import i18n
        w = self.window
        w.show_calibration_page(w.camera_tab_widget)
        w.command_mode_tabs.setFixedWidth(526)
        w.show()
        self.app.processEvents()
        button, label = w.camera_review_button, w.camera_motion_status_label
        tabs = w.calibrate_tab_widget
        self.assertIs(tabs.cornerWidget(Qt.Corner.TopRightCorner), w.camera_review_header)
        bar = tabs.tabBar()
        first = button.mapTo(tabs, button.rect().center())
        second = label.mapTo(tabs, label.rect().center())
        self.assertGreater(label.mapTo(tabs, QPoint()).x(), bar.geometry().right())
        self.assertTrue(bar.geometry().top() <= first.y() <= bar.geometry().bottom())
        self.assertLessEqual(abs(first.y() - second.y()), 1)
        self.assertFalse(button.text().endswith(('…','...')))
        self.assertLessEqual(button.width(), button.sizeHint().width() + 2)
        self.assertGreater(button.mapTo(tabs, QPoint()).x(), second.x())
        self.addCleanup(i18n.install, self.app, 'en')
        w.camera_motion_keyframes = {n: [(1., 2.)] * 6 for n in range(1234, 1433)}
        w.camera_anchor_count = 6
        for lang in ('en', 'zh_CN'):
            i18n.install(self.app, lang)
            with patch.object(w, 'camera_motion_model_name', return_value='perspective'):
                w.update_camera_motion_table()
            self.app.processEvents()
            self.assertIn('1234', label.text())
            self.assertIn(i18n.tr('Perspective'), label.text())
            self.assertIn(label.text(), label.toolTip())
        w.show_calibration_page(w.scale_tab_widget)
        self.assertFalse(w.camera_review_header.isVisible())

    def test_open_equivalent_legacy_scale_updates_display_without_a_button(self):
        from core.annotation_store import ResultStore
        from PySide6.QtWidgets import QMessageBox

        w = self.window
        src = self.project_folder / 'uniform.sqlite'
        rows = pd.DataFrame({'frame':[1], 'track_id':[1], 'class':['bee'], 'x':[20.], 'y':[20.],
                             'w':[5.], 'h':[5.], 'detected':[True], 'confidence':[95.]})
        with ResultStore(src) as store:
            store.save(rows, metadata_values=dict(scale_calibration=10., info_video=dict(size=[200, 300])))
        original = src.read_bytes()
        w.metric_grid_check.setChecked(True)
        with patch.object(w, 'show_geometry_revision') as prompt, patch.object(QMessageBox, 'critical') as load_error:
            w.load_annotation(src, metadata_override={}, auto_open_video=False)
            prompt.assert_not_called()
            load_error.assert_not_called()
        self.assertEqual(w.session.geometry_revision['status'], 'equivalent')
        self.assertTrue(w.session.geometry_revision['activated'])
        self.assertEqual(w.export_metric_grid()['calibration']['geometry_engine_version'], 'uniform-v2')
        self.assertTrue(w.session.is_geometry_revision_source(src))
        w.apply_geometry_revision()
        self.assertFalse(w.session.geometry_revision['activated'])
        with patch.object(w, 'video_index_pending', return_value=True), patch.object(
                w, 'defer_until_picture_index', return_value=True) as deferred:
            w.activate_equivalent_geometry()
            deferred.assert_called_once_with('activate_equivalent_geometry')
        self.assertFalse(w.session.geometry_revision['activated'])
        w.activate_equivalent_geometry()
        w.activate_equivalent_geometry()
        self.assertTrue(w.session.geometry_revision['activated'])
        self.assertEqual(src.read_bytes(), original)

    def test_subpixel_camera_load_preview_and_snapshot_keep_fractional_keys(self):
        window = self.window
        payload = dict(enabled=True, model='translation', anchor_count=1, geometry_engine_version=CAMERA_ENGINE_V2,
                       keyframes={'1': [[20.17, 10.2]], '5': [[21.05, 10.2]]})
        window.load_camera_motion_from_working_df(compact_override=payload)
        self.assertFalse(hasattr(window, 'camera_subpixel_check'))
        self.assertFalse(hasattr(window, 'camera_review_check'))
        self.assertAlmostEqual(window.camera_motion_matrix_for_frame(3)[0, 2], .44)
        self.assertEqual(window.compact_camera_state()['keyframes'], payload['keyframes'])
        saved = window.camera_state_snapshot(include_session_df=False)
        window._camera_geometry_version = 'reviewer-integer-v1'
        window.restore_camera_state(saved)
        self.assertAlmostEqual(window.trail_camera_motion().matrix(3)[0, 2], .44)

    def test_camera_table_edits_preserve_fractional_points_and_deltas(self):
        window = self.window
        window.session.width, window.session.height = 100, 100
        window.reset_project_camera_controls()
        window.load_camera_motion_from_working_df(compact_override=dict(
            enabled=True, model='translation', anchor_count=1, geometry_engine_version=CAMERA_ENGINE_V2,
            keyframes={'1': [[20.17, 10.2]], '5': [[21.05, 10.2]]}))
        window.update_camera_motion_table()
        table = window.camera_motion_table
        self.assertEqual(table.item(0, 1).text(), '21, 10')
        table.item(0, 1).setText('21.25, 10.75')
        np.testing.assert_allclose(window.camera_motion_keyframes[5][0], [21.05, 10.2])
        table.item(0, 1).setText('22, 10')
        np.testing.assert_allclose(window.camera_motion_keyframes[5][0], [22., 10.2])
        table.item(1, 1).setText('2, -1')
        np.testing.assert_allclose(window.camera_motion_keyframes[5][0], [22., 9.2])
        np.testing.assert_allclose(window.compact_camera_state()['keyframes']['5'][0], [22., 9.2])

    def test_new_project_review_is_used_by_canvas_and_roundtrips(self):
        window = self.window
        window.session.width, window.session.height = 100, 100
        window.reset_project_camera_controls()
        self.assertEqual(window.camera_geometry_version(), CAMERA_ENGINE_V2)
        window.set_widget_value_quietly(window.camera_motion_enable_check, True)
        window.camera_motion_keyframes = {1: [(20.1, 20.2)], 3: [(20.54, 20.38)]}
        window.recompute_camera_motion_from_keyframes(refresh=False)
        payload = window.compact_camera_state()
        self.assertEqual(payload['review']['policy'], CAMERA_REVIEW_POLICY)
        expected = saved_camera_motion(payload).matrix(2)
        np.testing.assert_allclose(window.camera_motion_matrix_for_frame(2), expected)
        np.testing.assert_allclose(expected[:2, 2], [.22, .09], atol=1e-12)
        window.load_camera_motion_from_working_df(compact_override=payload)
        np.testing.assert_allclose(window.camera_motion_matrix_for_frame(2), expected)
        window.load_camera_motion_from_working_df(compact_override=dict(enabled=True, keyframes=payload['keyframes']))
        self.assertNotIn('review', window.compact_camera_state())
        self.assertEqual(window.camera_geometry_version(), 'reviewer-integer-v1')

    def test_ruler_gui_applies_one_dimension_and_an_explicit_restricted_plane(self):
        from core.annotation_store import ResultStore
        from core.reviewer_core import V5AnnotationSession
        from core.scale_calibration import ruler_axis_positions

        window = self.window
        path = self.project_folder / 'scale.sqlite'
        rows = pd.DataFrame(dict(frame=[1], track_id=[1], x=[20.], y=[180.], w=[8.], h=[8.],
                                 detected=[1], confidence=[100.], **{'class': ['bee']}))
        with ResultStore(path) as store:
            store.save(rows, metadata_values={})
        window.session.load_annotation(path)
        window.begin_scale_edit()
        points = [[20., 30.], [20., 180.], [20., 245.]]
        window.scale_pending_bars = [dict(id='r', points=points, reference_frame=1,
            lengths_cm=[dict(segment=0, cm=15.), dict(segment=1, cm=5.)])]
        window.scale_model_combo.setCurrentIndex(window.scale_model_combo.findData('ruler_1d'))
        wait_for_scale_result(window)
        self.assertTrue(window.apply_scale_edit())
        ruler = window.session.scale_calibration
        self.assertEqual(ruler['geometry_engine_version'], 'ruler-line-v2')
        np.testing.assert_allclose(ruler_axis_positions(ruler, points), [0, 15, 20], atol=1e-9)
        self.assertFalse(np.isfinite(pixels_to_metric(ruler, np.array(points))).any())
        window.begin_scale_edit()
        settings = dict(mode=1, direction=0, sigma='1', angle='0', scale='10', reference='20,30',
                        basis='Synthetic assumption', roi='0,0,200,300')
        window.scale_model_combo.setCurrentIndex(window.scale_model_combo.findData('restricted'))
        window.review_scale_btn.click()
        dialog = window._geometry_review_dialog
        dialog.select_model('restricted')
        dialog.cross_axis_assumption.setChecked(False)
        for key in ('sigma', 'angle', 'scale', 'reference', 'basis', 'roi'):
            dialog.inputs[key].setText(settings[key])
        dialog.recalculate()
        self.assertTrue(dialog.confirm_button.isEnabled())
        self.assertTrue(window.apply_scale_edit())
        saved = self.project_folder / 'plane.sqlite'
        window.session.save_edited_as(saved)
        reopened = V5AnnotationSession()
        reopened.load_annotation(saved)
        plane = reopened.scale_calibration
        self.assertEqual(plane['geometry_engine_version'], 'restricted-ruler-v2')
        self.assertEqual(plane['cross_scale_basis'], 'Synthetic assumption')
        self.assertEqual(plane['cross_scale_assumption'], 'measured')
        dialog = window.open_geometry_review('restricted')
        self.assertFalse(dialog.cross_axis_assumption.isChecked())
        self.assertEqual(float(dialog.inputs['scale'].text()), 10.)
        self.assertEqual(dialog.inputs['basis'].text(), 'Synthetic assumption')
        dialog.reject()
        metric = pixels_to_metric(plane, np.array([*points, [500., 500.]]), origin_px=(20., 30.))
        np.testing.assert_allclose(metric[:3, 1], [0., 15., 20.], atol=1e-9)
        self.assertTrue(np.isnan(metric[3]).all())
        window.load_camera_motion_from_working_df(compact_override=dict(enabled=True, anchor_count=1,
            keyframes={'1': [[9., 7.]], '2': [[12., 7.]]}))
        # This ruler is tied to one immutable source picture. Camera changes
        # how other frames reach that picture, not its stored pixel-to-cm map.
        self.assertFalse(window.scale_revision_stale(plane))
        self.assertIsNotNone(window.scale_calibration_for_display(plane, 2))
        self.assertEqual(calibration_to_json_value(window.current_committed_scale_calibration())['matrix_px_to_cm'],
                         calibration_to_json_value(plane)['matrix_px_to_cm'])

    def test_scale_reference_uses_the_displayed_canvas_or_source_frame(self):
        window = self.window
        window.load_camera_motion_from_working_df(compact_override=dict(
            enabled=True, model='translation', anchor_count=1, geometry_engine_version=CAMERA_ENGINE_V2,
            keyframes={'1': [[20., 10.]], '2': [[25.5, 10.]], '3': [[31., 10.]]},
        ))
        canvas = dict(offset=(50., 10.), reference_to_canvas=np.array([[1.,0.,50.],[0.,1.,10.],[0.,0.,1.]]),
                      matrices={3: np.array([[1., 0., 39.], [0., 1., 10.], [0., 0., 1.]])})
        with patch.object(window, 'camera_canvas_geometry', return_value=canvas) as geometry:
            matrix = window.camera_reference_matrix(2, 3, expanded=True)
            geometry.assert_called_once_with(frame_id=3, include_inactive=True)
            np.testing.assert_allclose(matrix[:2, 2], [44.5, 10.])
        with patch.object(window, 'camera_canvas_geometry', return_value=None):
            matrix = window.camera_reference_matrix(2, 3, expanded=True)
            np.testing.assert_allclose(matrix[:2, 2], [5.5, 0.])

    def test_pin_bar_uses_actual_geometry_reference_and_preserves_raw_observations(self):
        w = self.window
        w.session.width, w.session.height, w.session.total_frames = 320, 240, 12
        w.load_camera_motion_from_working_df(compact_override=dict(enabled=True, model='translation',
            anchor_count=1, geometry_engine_version=CAMERA_ENGINE_V2,
            keyframes={'10': [[20., 20.]], '12': [[26., 24.]]}))
        w.current_frame = 12
        w.begin_scale_edit()
        evidence = [dict(frame=12, source_px=[50.,60.]),dict(frame=12,source_px=[100.,60.]),
                    dict(frame=12,source_px=[150.,60.])]
        w.scale_pending_bars = [dict(id='L1',points=[[50.,60.],[100.,60.],[150.,60.]],
            raw_click_points=[[50.,60.],[100.,61.],[150.,60.]], raw_observations=evidence,
            reference_frame=12, placement_frame=12,segments_cm=[5.,5.])]
        w.scale_pending_constraints = []
        w.scale_pending_space = 'source'
        with patch.object(w,'camera_expanded_canvas_enabled',return_value=True):
            self.assertTrue(w.can_pin_scale_bar())
            w.pin_scale_bar()
            bar=w.scale_pending_bars[0]
            self.assertEqual(bar['reference_frame'],10)
            np.testing.assert_allclose(bar['points'],[[44.,56.],[94.,56.],[144.,56.]])
            np.testing.assert_allclose(bar['raw_click_points'],[[44.,56.],[94.,57.],[144.,56.]])
            self.assertEqual(bar['raw_observations'],evidence)
        w.cancel_scale_edit()

    def test_disabling_camera_keeps_clicks_and_display_in_source_pixels(self):
        window = self.window
        window.load_camera_motion_from_working_df(compact_override=dict(enabled=True, model='translation',
            anchor_count=1, keyframes={'1': [[10., 10.]], '2': [[50., 10.]]}))
        window.camera_motion_enable_check.setChecked(False)
        np.testing.assert_allclose(window.camera_reference_matrix(1, 2, expanded=False), np.eye(3))

    def test_per_point_observations_survive_normalization(self):
        w = self.window
        w.session.width, w.session.height, w.session.fps = 400, 300, 25
        w.current_frame = 17
        w.begin_scale_edit()
        w.add_scale_bar()
        w.current_frame = 20
        w.move_scale_point_to(0, 0, 200, 70, source_point=(200.25, 70.5))
        from core.scale_calibration import normalize_line
        line = normalize_line(w.scale_pending_bars[0])
        self.assertEqual(line['created_frame'], 17)
        self.assertEqual(line['created_timestamp_us'], 640000)
        self.assertEqual(line['placement_frame'], 20)
        self.assertEqual(line['last_edited_frame'], 20)
        self.assertEqual([o['source_observation_frame'] for o in line['raw_observations']], [20, 17])
        self.assertEqual(line['raw_observations'][0]['source_observation_pts'], 760000)
        w.cancel_scale_edit()

    def test_scale_saved_clicks_are_reprojected_from_their_own_frames(self):
        window = self.window
        payload = dict(enabled=True, model='translation', anchor_count=1,
                       keyframes={'1': [[10., 10.]], '2': [[50., 10.]]})
        window.load_camera_motion_from_working_df(compact_override=payload)
        evidence = [dict(source_px=[0., 20.], frame=1), dict(source_px=[160., 20.], frame=2)]
        line = dict(id='r', points=[[0., 20.], [120., 20.]], reference_frame=1, raw_observations=evidence,
                    lengths_cm=[dict(segment=0, cm=6.)])
        legacy = derive_calibration([line])
        window.session.scale_calibration = legacy
        self.assertAlmostEqual(window.compact_scale_calibration()['mean'], 20.)
        window.camera_motion_keyframes[2] = [(60, 10)]
        window.invalidate_camera_motion_interpolator()
        revised = window.compact_scale_calibration()
        self.assertEqual(revised['lines'][0]['raw_observations'], evidence)
        self.assertEqual(revised['lines'][0]['points'][1], [120., 20.])
        from core.scale_calibration import ruler_line_calibration
        updated = ruler_line_calibration(line, positive_direction_px=[1, 0])
        updated['camera_geometry_fingerprint'] = 'prior'
        window.session.scale_calibration = updated
        self.assertEqual(window.compact_scale_calibration()['lines'][0]['points'][1], [120., 20.])
        self.assertTrue(window.scale_revision_stale(updated))
        revised, ready = window.scale_for_camera_revision(updated, window.compact_camera_state())
        self.assertTrue(ready)
        self.assertEqual(revised['lines'][0]['points'][1], [110., 20.])
        self.assertEqual(revised['camera_geometry_fingerprint'], window.scale_camera_fingerprint())

    def test_scale_model_entry_and_cancel_assumption(self):
        w = self.window
        w.session.width, w.session.height = 400, 300
        w.begin_scale_edit()
        line = dict(id='a', points=[[10., 10.], [110., 10.]], length_cm=10.)
        w.scale_pending_bars = [line]
        self.assertEqual(w.scale_model_combo.currentData(), 'auto')
        self.assertTrue(w.scale_edit_active)
        dialog = w.open_geometry_review('auto')
        self.assertEqual(dialog.model.currentData(), 'auto')
        self.assertEqual(dialog.solve_mode(), 'uniform')
        self.assertTrue(dialog.confirm_button.isEnabled())
        self.assertIn('both directions', dialog.diagnostics.toPlainText())
        dialog.reject()
        w.scale_model_combo.setCurrentIndex(w.scale_model_combo.findData('ruler_1d'))
        dialog = w.open_geometry_review()
        self.assertEqual(dialog.preview['calibration']['type'], 'ruler_1d')
        dialog.reject()
        w.scale_pending_bars += [dict(line, id='b', points=[[10., 10.], [10., 110.]]),
                                 dict(line, id='c', points=[[10., 10.], [70., 90.]])]
        w.scale_model_combo.setCurrentIndex(0)
        dialog = w.open_geometry_review()
        wait_for_scale_result(w)
        self.assertEqual(dialog.preview['calibration']['type'], 'uniform')
        dialog.reject()
        w.cancel_scale_edit()

    def test_gui_fixed_field_is_an_explicit_scale_revision(self):
        window = self.window
        window.session.width, window.session.height = 250, 250
        a = dict(id='a', points=[[0., 20.], [200., 20.]], lengths_cm=[dict(segment=0, cm=10.)])
        b = dict(id='b', points=[[50., 0.], [50., 200.]], lengths_cm=[dict(segment=0, cm=11.)])
        window.session.scale_calibration = derive_calibration([a, b])
        window.begin_scale_edit()
        self.assertNotIn('geometry_engine_version', window.scale_pending_calibration())
        window.open_geometry_review('local_field')
        wait_for_scale_result(window)
        revised = calibration_to_json_value(window.scale_pending_calibration())
        self.assertEqual(revised['geometry_engine_version'], 'fixed-local-field-v2')
        self.assertEqual(normalize_calibration(revised)['field_domain_review'], 'sampled_no_fold')
        window.cancel_scale_edit()
        self.assertNotIn('geometry_engine_version', window.session.scale_calibration)
