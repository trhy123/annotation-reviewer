"""Imperfect ruler acceptance must remain visible and actionable in both languages."""
import unittest
from unittest.mock import patch

import test_scale_source_binding_and_review_gui as fixtures


class ImperfectRulerReviewTests(unittest.TestCase):
    setUpClass = fixtures.ReviewGuiTests.__dict__['setUpClass']
    setUp = fixtures.ReviewGuiTests.setUp
    tearDown = fixtures.ReviewGuiTests.tearDown

    def ruler(self, bad_click=False):
        w = self.window
        w.session.width, w.session.height = 1200, 1100
        w.begin_scale_edit()
        w.set_scale_option("click_sigma_px", 1.)
        w.scale_pending_bars = [dict(id='R', reference_frame=1,
            points=[[100., 50.], [100., 378.], [150. if bad_click else 100., 704.], [100., 1008.]],
            lengths_cm=[dict(segment=i, cm=15.) for i in range(3)])]
        return w

    def test_conditional_ruler_is_applicable_and_warning_is_visible_without_advanced(self):
        w = self.ruler()
        dialog = w.open_geometry_review('restricted')
        self.assertTrue(dialog.confirm_button.isEnabled(), dialog.diagnostics.toPlainText())
        self.assertEqual(dialog.preview['calibration']['type'], 'homography')
        self.assertEqual(dialog.review_highlights['R'], 'warning')
        dialog.advanced.setChecked(False)
        self.assertTrue(dialog.diagnostics.isHidden())
        self.assertFalse(dialog.next_step.isHidden())
        self.assertIn('href=', dialog.next_step.text())
        self.assertIn('#e8a137', dialog.diagnostics.toHtml().lower())
        actions = [dialog.locate.itemData(i) for i in range(dialog.locate.count())]
        self.assertTrue(any(isinstance(a, tuple) and len(a) == 2 and a[0] == 'R' for a in actions))
        self.assertTrue(any(isinstance(a, tuple) and a[-1] == 'interval' for a in actions))
        dialog.reject()

    def test_accepted_residual_text_changes_language_without_refitting(self):
        from app.i18n import install
        w = self.ruler()
        dialog = w.open_geometry_review('restricted')
        self.assertIn('accepted click-error limit', dialog.diagnostics.toPlainText())
        with patch.object(dialog, 'recalculate') as solve:
            install(self.app, 'zh_CN')
            self.assertIn('点击误差容许值', dialog.diagnostics.toPlainText())
            self.assertIn('保留原始点击', dialog.diagnostics.toPlainText())
            self.assertNotIn('accepted click-error limit', dialog.diagnostics.toPlainText())
            solve.assert_not_called()
        dialog.reject()

    def test_single_bar_interval_warning_is_explained_before_and_after_apply(self):
        w = self.window
        w.session.width, w.session.height = 900, 900
        w.show_calibration_page(w.scale_tab_widget)
        w.begin_scale_edit()
        w.scale_pending_bars = [dict(id='L1', reference_frame=1,
            points=[[100., 0.], [100., 405.], [100., 700.]],
            lengths_cm=[dict(segment=0, cm=20.), dict(segment=1, cm=15.)])]
        w.scale_evidence_changed()
        result = w.scale_draft.request_now()
        self.assertEqual(result.state, 'accepted')
        self.assertIn('L1:P1–P2', w.scale_need_label.text())
        self.assertIn('href="interval/L1/0"', w.scale_need_label.text())
        w.scale_need_label.linkActivated.emit('interval/L1/0')
        self.assertEqual(w.scale_segment_editor_target, (0, 0))
        w.close_scale_segment_editor()
        w.scale_selected_lines = [0]
        w.refresh_scale_bar_overlay()
        self.assertEqual(w.canvas.scale_bar_overlay[0]['guide'][1], (100., 400.))
        self.assertEqual(w.scale_pending_bars[0]['points'][1], [100., 405.])
        self.assertTrue(w.apply_scale_edit())
        self.assertEqual(w.canvas.scale_bar_overlay[0]['review_severity'], 'warning')
        self.assertIn('L1:P1–P2', w.scale_need_label.text())
        self.assertIn('0.25 cm', w.scale_need_label.text())
        dialog = w.open_geometry_review()
        self.assertIn('within', dialog.diagnostics.toPlainText())
        self.assertTrue(dialog.diagnostics.isHidden())
        self.assertFalse(dialog.next_step.isHidden())
        self.assertIn('href="interval/L1/0"', dialog.next_step.text())
        dialog.next_step.linkActivated.emit('interval/L1/0')
        self.assertEqual(w.scale_segment_editor_target, (0, 0))
        dialog.reject()

    def test_explicit_three_tick_projection_does_not_flatten_to_uniform(self):
        from core.scale_calibration import fit_directional_scale, prepare_ruler_evidence
        line = dict(id='L1', points=[[100., 0.], [100., 405.], [100., 700.]],
                    lengths_cm=[dict(segment=0, cm=20.), dict(segment=1, cm=15.)])
        lines, measured = prepare_ruler_evidence([line], [])
        cal, model = fit_directional_scale(lines, measured, [], requested='restricted', click_sigma_px=4.,
            pixel_corners=[[0,0],[900,0],[900,900],[0,900]])
        self.assertEqual(model, 'restricted')
        self.assertEqual(cal['type'], 'homography')
        for row in cal['diagnostics']['length_residuals']:
            self.assertEqual(row['severity'], 'ok')
            self.assertAlmostEqual(row['error_cm'], 0., places=8)

    def test_large_wrong_click_remains_red_and_blocked(self):
        w = self.ruler(bad_click=True)
        dialog = w.open_geometry_review('restricted')
        self.assertFalse(dialog.confirm_button.isEnabled())
        self.assertEqual(dialog.review_highlights['R'], 'error')
        self.assertIn('accepted click-error limit', dialog.diagnostics.toPlainText())
        self.assertIn('#ef5350', dialog.diagnostics.toHtml().lower())
        dialog.reject()

    def test_missing_tick_is_red_and_locatable(self):
        from core.scale_calibration import RulerPointError
        w = self.ruler()
        with patch.object(w, 'capture_scale_fit', side_effect=RulerPointError('R', [1, 2])):
            dialog = w.open_geometry_review('restricted')
        self.assertFalse(dialog.confirm_button.isEnabled())
        self.assertEqual(dialog.review_highlights['R'], 'error')
        actions = [dialog.locate.itemData(i) for i in range(dialog.locate.count())]
        self.assertIn(('R', 1), actions)
        self.assertIn(('R', 2), actions)
        dialog.reject()

    def test_direction_bar_guide_uses_selected_ray_and_preserves_length(self):
        w = self.window
        w.session.width, w.session.height = 900, 900
        w.show_calibration_page(w.scale_tab_widget)
        w.begin_scale_edit()
        w.scale_model_combo.setCurrentIndex(w.scale_model_combo.findData('uniform'))
        w.scale_pending_bars = [
            dict(id='L', reference_frame=1, points=[[100., 100.], [700., 100.]],
                 lengths_cm=[dict(segment=0, cm=30.)]),
            dict(id='D', role='direction_only', reference_frame=1, points=[[100., 100.], [110., 700.]])]
        w.scale_pending_constraints = [dict(type='angle', line_a='L', line_b='D', dir_a=1, dir_b=1, deg=90.)]
        w.scale_evidence_changed()
        from test_geometry_audit import wait_for_scale_result
        wait_for_scale_result(w)
        w.scale_selected_lines = [1]
        w.refresh_scale_bar_overlay()
        bar = w.canvas.scale_bar_overlay[1]
        self.assertEqual(bar['review_severity'], 'warning')
        self.assertAlmostEqual(bar['guide'][1][0], 100.)
        self.assertAlmostEqual(bar['guide'][1][1], 100. + (600**2 + 10**2)**.5)
        self.assertEqual(w.scale_pending_bars[1]['points'][1], [110., 700.])
        w.scale_selected_lines = []
        w.refresh_scale_bar_overlay()
        self.assertTrue(all(b['angle_guide'] and b['guide'] for b in w.canvas.scale_bar_overlay))

    def test_metric_bar_angle_hint_uses_the_selected_homography(self):
        w = self.window
        lines = [dict(id='L3', points=[[0., 0.], [100., 0.]]),
                 dict(id='L5', points=[[0., 0.], [6., 100.]], role='metric_ruler')]
        pair = dict(type='angle', line_a='L3', line_b='L5', deg=90.)
        matrix = [[1., -.04, 0.], [0., 1., 0.], [0., .001, 1.]]
        diagnostics = dict(selected_model='homography', candidates=dict(homography=dict(
            angle_residuals=[dict(pair, expected_deg=90., severity='warning')])))
        cal = dict(type='homography', matrix_px_to_cm=matrix, mean=1.)
        guide = w.scale_constraint_guide(lines[1], lines, [pair], cal, diagnostics)
        self.assertAlmostEqual(guide[1][0]/guide[1][1], .04)
        self.assertEqual(lines[1]['points'][1], [6., 100.])

    def test_angle_conflict_shows_current_reference_plane_but_cannot_apply(self):
        from ui.scale_fit import evaluate_scale_draft
        from core.scale_calibration import RulerAngleConflict
        w = self.ruler()
        w.scale_pending_bars.append(dict(id='D', role='direction_only', reference_frame=1,
                                         points=[[100., 50.], [700., 50.]]))
        w.scale_pending_constraints = [dict(type='angle', line_a='R', line_b='D', deg=60.)]
        inputs = w.capture_scale_fit('restricted', w.scale_draft_options, use_draft=True)
        result = evaluate_scale_draft(inputs)
        self.assertIsInstance(result.error, RulerAngleConflict)
        self.assertIsNone(result.calibration)
        self.assertEqual(result.diagnostic_preview['primary_ruler_id'], 'R')
        self.assertEqual(result.diagnostic_preview['constraints'][0]['deg'], 60.)

    def test_directional_angle_conflict_highlights_both_bars_and_translates(self):
        from app.i18n import install
        from core.scale_calibration import RulerAngleConflict
        w = self.ruler()
        w.scale_pending_bars.append(dict(id='D', role='direction_only', reference_frame=1,
                                         points=[[100., 50.], [700., 50.]]))
        with patch.object(w, 'capture_scale_fit', side_effect=RulerAngleConflict('R', 'D', 90., 80., .5)):
            dialog = w.open_geometry_review('restricted')
        self.assertFalse(dialog.confirm_button.isEnabled())
        self.assertEqual(dialog.review_highlights, dict(R='error', D='error'))
        actions = [dialog.locate.itemData(i) for i in range(dialog.locate.count())]
        self.assertIn(('R', 'D', 'angle'), actions)
        with patch.object(dialog, 'recalculate') as solve:
            install(self.app, 'zh_CN')
            self.assertIn('检查两条方向棒', dialog.diagnostics.toPlainText())
            from ui.geometry_diagnostics import geometry_issue_text
            self.assertEqual(geometry_issue_text('some_rulers_not_independently_validated'), '部分标尺无法独立验证')
            solve.assert_not_called()
        dialog.reject()
