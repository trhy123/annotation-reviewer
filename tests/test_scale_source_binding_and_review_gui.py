"""Source-picture invariance, localized diagnostics and persisted-result review."""
import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from core.camera_geometry import camera_geometry_fingerprint
from core.camera_solution import freeze_camera_solution
from core.scale_binding import fixed_source_scale_binding
from core.scale_calibration import calibration_to_json_value, normalize_calibration


def plane_and_camera():
    camera = dict(enabled=True, model='translation', keyframes={'1': [[0., 0.]], '10': [[9., 0.]]})
    plane = dict(type='homography', geometry_engine_version='plane-v2',
                 matrix_px_to_cm=np.diag([.1, .1, 1.]).tolist(),
                 measurement_roi_px=[[0, 0], [200, 0], [200, 200], [0, 200]],
                 lines=[dict(id='A', points=[[10., 10.], [110., 10.]], length_cm=10.,
                             reference_frame=10, placement_frame=10)],
                 camera_geometry_fingerprint=camera_geometry_fingerprint(camera))
    return calibration_to_json_value(normalize_calibration(plane)), camera


class FixedSourceBindingTests(unittest.TestCase):
    def test_model_change_preserves_the_same_source_picture_scale(self):
        from core.annotation_geometry import registered_annotation_rows
        plane, camera = plane_and_camera()
        old = copy.deepcopy(plane)
        rows = pd.DataFrame(dict(frame=[1, 10], x=[20., 29.], y=[25., 25.]))
        def mapped(payload):
            frozen = freeze_camera_solution(payload, 10)
            return registered_annotation_rows(rows, dict(scale_calibration=plane,
                camera_anchor_keyframes=frozen, info_video=dict(width=200, height=200, fps=25)))
        before, _ = mapped(camera)
        after, contract = mapped(dict(camera, model='affine'))
        np.testing.assert_allclose(before['registered_x_cm'], after['registered_x_cm'])
        self.assertEqual(after['metric_status'].tolist(), ['valid', 'valid'])
        self.assertEqual(contract['scale_camera_binding']['reference_frame'], 10)
        self.assertEqual(contract['scale_camera_binding']['evidence'], 'declared_source_placement')
        self.assertEqual(plane, old)

    def test_multiframe_or_incomplete_observations_are_not_exempted(self):
        plane, _ = plane_and_camera()
        for raw in ([None, None], [dict(frame=10, source_px=[10, 10]), dict(frame=9, source_px=[110, 10])],
                    [dict(frame=10, source_px=[10, 10])]):
            candidate = copy.deepcopy(plane)
            candidate['lines'][0]['raw_observations'] = raw
            self.assertIsNone(fixed_source_scale_binding(candidate))
        for change in ({'placement_frame': 9}, {'reference_frame': True}, {'placement_frame': True}):
            candidate = copy.deepcopy(plane)
            candidate['lines'][0].update(change)
            self.assertIsNone(fixed_source_scale_binding(candidate))
        self.assertIsNone(fixed_source_scale_binding(dict(plane, input_to_scale_px=np.eye(3).tolist())))

    def test_raw_observation_coordinates_must_match_and_camera_can_still_fail(self):
        from core.annotation_geometry import registered_annotation_rows
        plane, camera = plane_and_camera()
        plane['lines'][0]['raw_observations'] = [dict(frame=10, source_px=p) for p in plane['lines'][0]['points']]
        self.assertEqual(fixed_source_scale_binding(plane)['evidence'], 'raw_source_observations')
        plane['lines'][0]['raw_observations'][0]['source_px'] = [11, 10]
        self.assertIsNone(fixed_source_scale_binding(plane))
        # An exempt Scale cannot turn a missing Camera solution into centimetres.
        plane, camera = plane_and_camera()
        values, contract = registered_annotation_rows(pd.DataFrame(dict(frame=[1], x=[20], y=[25])),
             dict(scale_calibration=plane, camera_anchor_keyframes=camera, info_video=dict(fps=25)))
        self.assertTrue(np.isnan(values['registered_x_cm']).all())
        self.assertEqual(contract['camera_solution_status'], 'missing_saved_camera_solution')

    def test_complete_scale_revision_does_not_replace_camera(self):
        from core.geometry_revision import inspect_revision
        plane, camera = plane_and_camera()
        report = inspect_revision(dict(scale_calibration=plane, camera_anchor_keyframes=camera,
             info_video=dict(size=[200, 200], fps=25, total_frames=10)))
        self.assertEqual(report['candidate']['camera_anchor_keyframes'], camera)
        self.assertEqual(report['candidate']['scale_calibration'], plane)
        self.assertIn('camera_candidate', report)
        self.assertEqual(report['scale_review_status'], 'current')
        self.assertEqual(report['issues'], [])


class ReviewGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import test_geometry_audit as fixtures
        fixtures.GeometryGuiTests.setUp(self)

    def tearDown(self):
        from app.i18n import install
        import test_geometry_audit as fixtures
        install(self.app, 'en')
        fixtures.GeometryGuiTests.tearDown(self)

    def test_dynamic_diagnostics_change_language_without_recalculation(self):
        from app.i18n import install
        from ui.geometry_diagnostics import diagnostic_html, geometry_issue_text
        w = self.window
        w.session.width, w.session.height = 320, 240
        dialog = w.open_geometry_review('saved')
        install(self.app, 'en')
        dialog.diagnostics.setHtml(diagnostic_html([dict(text=geometry_issue_text('unregistered_frame_11'), severity='error')]))
        with patch.object(dialog, 'recalculate') as recalculate:
            install(self.app, 'zh_CN')
            text = dialog.diagnostics.toPlainText()
            self.assertIn('第 11 帧', text)
            self.assertIn('相机观测支持', text)
            self.assertIn('冲突', text)
            self.assertNotIn('unregistered_frame_', text)
            recalculate.assert_not_called()
            install(self.app, 'en')
            self.assertIn('Camera support', dialog.diagnostics.toPlainText())
        self.assertIn('#ef5350', dialog.diagnostics.toHtml().lower())
        dialog.reject()

    def test_manual_camera_cap_displays_the_actual_model_without_changing_selection(self):
        from PySide6.QtCore import QSignalBlocker
        from app.i18n import install
        w = self.window
        combo = w.camera_motion_model_combo
        with QSignalBlocker(combo), QSignalBlocker(w.camera_motion_enable_check):
            combo.setCurrentIndex(combo.findData('affine'))
            w.camera_motion_enable_check.setChecked(True)
        matrix = np.eye(3)
        matrix[0, 2] = 2.
        with patch.object(w, 'camera_motion_for_frame', return_value=dict(model='similarity', homography=matrix)), \
             patch.object(w, 'camera_review_options', return_value=None):
            w.update_camera_auto_model()
        self.assertEqual(combo.currentData(), 'affine')
        self.assertEqual(combo.currentText(), 'Affine')
        self.assertIn('Actual: Similarity', str(combo.displayText(combo.currentText())))
        install(self.app, 'zh_CN')
        self.assertIn('实际', str(combo.displayText(combo.currentText())))
        self.assertNotIn('Actual:', str(combo.displayText(combo.currentText())))

    def test_missing_interval_is_red_and_remains_locatable(self):
        w = self.window
        w.session.width, w.session.height = 320, 240
        w.begin_scale_edit()
        w.scale_pending_bars = [dict(id='A', points=[[20, 20], [60, 20], [100, 20]],
                                    lengths_cm=[dict(segment=0, cm=4.)], reference_frame=1)]
        dialog = w.open_geometry_review('auto')
        self.assertFalse(dialog.confirm_button.isEnabled())
        self.assertEqual(dialog.review_highlights['A'], 'error')
        self.assertIn('#ef5350', dialog.diagnostics.toHtml().lower())
        self.assertTrue(any(dialog.locate.itemData(i) == ('A', 1, 'interval') for i in range(dialog.locate.count())))
        self.assertEqual(w.canvas.scale_bar_overlay[0]['review_severity'], 'error')
        dialog.reject()

    def test_selected_model_residuals_have_angle_actions_without_wrong_blame(self):
        from test_scale_click_noise_review import synthetic_plane
        from test_geometry_audit import wait_for_scale_result
        w = self.window
        w.session.width, w.session.height = 2000, 1200
        w.begin_scale_edit()
        w.set_scale_option('click_sigma_px', 1.)
        lines, angles, _ = synthetic_plane(4.)
        w.scale_pending_bars, w.scale_pending_constraints = lines, angles
        dialog = w.open_geometry_review('homography')
        wait_for_scale_result(w)
        self.assertTrue(dialog.confirm_button.isEnabled(), dialog.diagnostics.toPlainText())
        self.assertEqual(dialog.preview['calibration']['type'], 'homography')
        self.assertIn('warning', dialog.review_highlights.values())
        self.assertNotIn('error', dialog.review_highlights.values())
        index = next(i for i in range(dialog.locate.count())
                     if isinstance(dialog.locate.itemData(i), tuple) and dialog.locate.itemData(i)[-1] == 'angle')
        with patch.object(w, 'open_scale_angle_editor') as editor:
            dialog.locate_ruler(index)
        self.assertTrue(editor.called)
        self.assertIn('does not prove', dialog.diagnostics.toPlainText())
        dialog.reject()

    def test_sqlite_commit_contains_final_homography_and_analysis_does_not_fit(self):
        from contextlib import ExitStack
        from core import scale_calibration as scale
        from core.annotation_store import ResultStore
        from core.reviewer_core import V5AnnotationSession
        from core.annotation_geometry import registered_annotation_rows
        from test_scale_click_noise_review import synthetic_plane
        from test_geometry_audit import wait_for_scale_result
        w = self.window
        path = self.project_folder / 'input.sqlite'
        rows = pd.DataFrame(dict(frame=[1], track_id=[1], x=[1100.], y=[650.], w=[5.], h=[5.],
                                 detected=[1], confidence=[100.], **{'class': ['bee']}))
        with ResultStore(path) as store:
            store.save(rows, metadata_values=dict(info_video=dict(width=2000, height=1200, fps=25, total_frames=1)))
        w.session.load_annotation(path)
        w.session.width, w.session.height = 2000, 1200
        w.begin_scale_edit()
        w.scale_pending_bars, w.scale_pending_constraints, _ = synthetic_plane(4.)
        dialog = w.open_geometry_review('homography')
        wait_for_scale_result(w)
        matrix = np.asarray(dialog.preview['calibration']['matrix_px_to_cm']).copy()
        from PySide6.QtWidgets import QMessageBox
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            self.assertTrue(dialog.apply_choice())
        origin = next(row for row in w.visible_markers() if row['key'] == 'origin')
        w.apply_marker_value(origin, dict(x=900, y=600, frame=1))
        w.set_marker_vector('x_positive', (1000, 620), (1180, 690))
        expected_axes = w.metric_overlay_scene(dialog.preview['calibration'])['axis_rotation']
        self.assertIsNotNone(expected_axes)
        from PySide6.QtCore import QRectF
        from rendering.metric_grid import metric_axis_geometry
        from core.camera_geometry import transform_points_homography
        w.set_camera_canvas_mode('fixed_canvas')
        cal = dialog.preview['calibration']
        # The direction observation is offset from Origin. Check actual tick attachment,
        # including perspective, before/after leveling and plane rectification.
        samples = []
        for rectify in (False, True):
            for level in (False, True):
                w.canvas_rectify_check.setChecked(rectify)
                w.canvas_level_check.setChecked(level)
                scene = w.metric_overlay_scene(cal)
                self.assertEqual(scene['origin'], (900, 600))
                transform = scene['transform']
                axes, ticks = metric_axis_geometry(cal, scene['origin'], transform, QRectF(0, 0, 2000, 1200),
                    lambda _: 1., 2., axis_rotation=scene['axis_rotation'])
                self.assertEqual(len(axes), 2)
                if level:
                    self.assertAlmostEqual(axes[0][1], axes[0][3], places=6)
                pt = next(pt for _, pt, cm, is_x in ticks if is_x and cm == 1.)
                samples.append(transform_points_homography([pt], np.linalg.inv(transform))[0])
        np.testing.assert_allclose(samples, np.tile(samples[0], (4, 1)), atol=1e-6)
        w.axis_vectors_check.setChecked(True)
        w.remember_project_display_styles()
        out = self.project_folder / 'fitted.sqlite'
        w.session.save_edited_as(out)
        with ExitStack() as stack:
            for name in ('fit_planar_calibration', 'fit_ruler_line', 'fit_directional_scale', '_lm_fit', '_fit_line_run'):
                stack.enter_context(patch.object(scale, name, side_effect=AssertionError('Analysis must not fit: ' + name)))
            reopened = V5AnnotationSession()
            reopened.load_annotation(out)
            payload = calibration_to_json_value(reopened.scale_calibration)
            self.assertEqual(payload['fit_result_version'], 'scale-fit-result-v1')
            np.testing.assert_array_equal(payload['matrix_px_to_cm'], matrix)
            result, contract = registered_annotation_rows(reopened.working_df, reopened.metadata)
            self.assertTrue(np.isfinite(result['registered_x_cm']).all())
            self.assertEqual(contract['scale_status'], 'available')
            np.testing.assert_allclose(contract['origin_axis_rotation'], expected_axes)
            from ui.data.display import PROJECT_DISPLAY_STYLE_KEY
            self.assertEqual(reopened.metadata[PROJECT_DISPLAY_STYLE_KEY]['global']['display/axis_vectors'], 1)
            vector = reopened.working_info_points['markers']['x_positive']
            self.assertEqual((vector['x'], vector['y'], vector['direction_px'], vector['frame']),
                             (1000, 620, [1180, 690], 1))
            json.dumps(payload, allow_nan=False)
