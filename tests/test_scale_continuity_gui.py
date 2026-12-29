"""Same registration, policy and display across Scale editing and review."""
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtWidgets import QToolButton
from core.annotation_store import ResultStore
from core.geometry_revision import inspect_revision
from test_annotation_store import rows
import test_geometry_audit as fixtures


class ScaleContinuityTests(unittest.TestCase):
    setUpClass = fixtures.GeometryGuiTests.__dict__['setUpClass']
    setUp = fixtures.GeometryGuiTests.setUp
    tearDown = fixtures.GeometryGuiTests.tearDown

    def start(self):
        w = self.window
        w.session.width, w.session.height, w.session.total_frames = 600, 440, 10
        w.show_calibration_page(w.scale_tab_widget)
        w.begin_scale_edit()
        w.add_scale_bar()
        w.scale_pending_bars[0]['length_cm'] = 11.
        w.scale_evidence_changed()
        return w

    def test_incomplete_draft_clears_old_grid_on_both_pages(self):
        w = self.start()
        w.metric_grid_opacity_spin.setValue(91)
        cal = w.scale_draft.request_now().calibration
        self.assertIsNotNone(cal)
        self.assertRegex(w.scale_need_label.styleSheet(), '#(188346|67d791)')
        w.set_scale_option('cross_axis_equal_first_tick', False)
        self.assertIsNone(w.canvas.metric_plane['calibration'])
        self.assertEqual(w.scale_draft.request_now().state, 'incomplete')
        self.assertIsNone(w.canvas.metric_plane['calibration'])
        w.show_calibration_page(w.camera_tab_widget)
        w.refresh_metric_grid_overlay()
        self.assertIsNone(w.canvas.metric_plane['calibration'])
        self.assertEqual(w.metric_grid_opacity_spin.value(), 91)
        w.cancel_scale_edit()
        self.assertIsNone(w.preview_geometry())

    def test_conflict_draws_current_trial_without_applying_it_and_identifies_failed_segment(self):
        from core.scale_calibration import fit_planar_calibration
        from ui.scale_fit import ScaleFitOutcome

        w = self.start()
        draft = w.scale_draft
        self.assertIsNotNone(draft.request_now().calibration)
        # Three rays, each with two measured intervals. A full-rank solution
        # can still leave one interval outside the propagated tolerance.
        lines = [dict(id=name, points=([900., 160.] + 22*np.outer(ticks, unit/np.linalg.norm(unit))).tolist(),
                      segments_cm=list(np.diff(ticks)))
                 for name, unit, ticks in (
                     ('L1', (-1, 1), [0., 30., 50.]),
                     ('L2', (1, 1), [0., 30., 45.]),
                     ('L8', (0, 1), [0., 25., 35.]))]
        options = dict(requested='homography', click_sigma_px=4.,
                       pixel_corners=[[0, 0], [1900, 0], [1900, 1200], [0, 1200]])
        # Mislabel L2's last interval. The largest residual is on L8.
        lines[1]['segments_cm'][1] = 20.
        fit = fit_planar_calibration(lines, [], **options)
        self.assertIsNone(fit['calibration'])
        from ui.scale_fit import evaluate_scale_draft
        from dataclasses import replace
        inputs = w.capture_scale_fit('homography', w.scale_draft_options, use_draft=True)
        bad = evaluate_scale_draft(replace(inputs, lines=tuple(lines), area=(0, 0, 1900, 1200)))
        self.assertEqual(bad.state, 'conflict')
        self.assertIsNone(bad.calibration)
        draft._publish(draft.generation, w.scale_draft_key(), bad, 0., False)
        self.assertFalse(w.preview_geometry()['ready'])
        np.testing.assert_allclose(w.canvas.metric_plane['calibration']['matrix_px_to_cm'],
                                   fit['candidates']['homography']['matrix_px_to_cm'])
        self.assertIsNone(w.current_committed_scale_calibration())
        self.assertIn('L8:P2', w.scale_need_label.text())
        from ui.scale_guidance import correction_rows
        rows = correction_rows(fit)
        self.assertTrue(any('L8:P2' in item[0] and 'cm' in item[0] for item in rows))
        self.assertFalse(w.apply_point_scale_btn.isEnabled())
        lines[1]['segments_cm'][1] = 15.
        fixed = fit_planar_calibration(lines, [], **options)
        self.assertIsNotNone(fixed['calibration'])
        good = ScaleFitOutcome(fixed['calibration'], fixed, 'conditional')
        draft.invalidate()
        draft._publish(draft.generation, w.scale_draft_key(), good, 0., False)
        self.assertIs(w.preview_geometry()['calibration'], fixed['calibration'])
        self.assertTrue(w.apply_point_scale_btn.isEnabled())
        w.camera_canvas_expand_check.click()
        self.assertTrue(w.canvas_rectify_check.isEnabled())
        w.canvas_rectify_check.click()
        self.assertIs(w.rectified_scale(), fixed['calibration'])

    def test_cumulative_editor_is_separate_from_interval_editor(self):
        w = self.start()
        bar = w.scale_pending_bars[0]
        bar.update(points=[[50., 50.], [200., 50.], [275., 50.]], lengths_cm=[])
        with patch.object(w, 'require_video_index', return_value=True):
            w.handle_scale_double_click(200., 50.)
        self.assertEqual(w.scale_segment_editor_target, (0, 1))
        w.scale_segment_length_edit.setText('0, 30, 45')
        w.commit_scale_segment_editor()
        self.assertEqual(w.scale_length_map(bar), {0: 30., 1: 15.})
        self.assertIsNone(w.scale_segment_editor)
        with patch.object(w, 'require_video_index', return_value=True):
            w.handle_scale_double_click(125., 50.)
        self.assertEqual(w.scale_segment_length_edit.text(), '30')

    def test_point_readings_set_tick_labels_and_survive_reopening(self):
        from core.scale_calibration import normalize_line
        w = self.start()
        bar = w.scale_pending_bars[0]
        bar.update(points=[[50., 50.], [200., 50.], [275., 50.]], lengths_cm=[])
        with patch.object(w, 'require_video_index', return_value=True):
            for text in ('50, 20, 5', '-2.5, 27.5, 42.5'):
                w.handle_scale_double_click(200., 50.)
                w.scale_segment_length_edit.setText(text)
                w.commit_scale_segment_editor()
                self.assertEqual(w.scale_length_map(bar), {0: 30., 1: 15.})
                self.assertIsNone(w.scale_interval_guide(bar))
                bar = w.scale_pending_bars[0] = normalize_line(bar)
                w.refresh_scale_bar_overlay()
                ticks = w.canvas.scale_bar_overlay[0]['ticks']
                labels = [tick['label'] for tick in ticks if tick['label']]
                for label in text.split(', '):
                    self.assertEqual(labels.count(label), 1, labels)
                w.handle_scale_double_click(200., 50.)
                self.assertEqual(w.scale_segment_length_edit.text(), text)
                w.close_scale_segment_editor()
            w.scale_draft.request_now()
            fixtures.wait_for_scale_result(w)
            self.assertTrue(w.apply_scale_edit())
            w.session.scale_calibration = w.compact_scale_calibration()
            w.begin_scale_edit()
            w.handle_scale_double_click(200., 50.)
            self.assertEqual(w.scale_segment_length_edit.text(), text)

    def test_reading_offset_only_survives_sqlite_save_and_reload(self):
        from PySide6.QtCore import Qt
        from test_incremental_save_ui import SaveButtonsTests

        w = self.start()
        bar = w.scale_pending_bars[0]
        bar['points'] = [[200., 30.], [200., 180.], [200., 380.]]
        w.write_scale_length_map(bar, {0: 15., 1: 20.})
        w.scale_evidence_changed()
        fixtures.wait_for_scale_result(w)
        self.assertTrue(w.apply_scale_edit())
        path = self.project_folder / 'readings.sqlite'
        with ResultStore(path) as store:
            store.save(rows(), metadata_values=dict(scale_calibration=w.compact_scale_calibration(),
                                                     info_video=dict(size=[600, 440], total_frames=3)))
        with patch.object(w, 'require_video_index', return_value=True), \
             patch.object(w, 'configured_boutlist_path', return_value=None), \
             patch.object(w, 'prompt_update_boutlist_fields'), \
             patch('ui.operations.file.QMessageBox.information'), \
             patch('ui.operations.file.QMessageBox.critical') as failed:
            w.verify_before_save_check.setChecked(False)
            w.load_annotation(path, auto_open_video=False)
            w.begin_scale_edit()
            w.handle_scale_double_click(200., 180.)
            self.assertEqual(w.scale_segment_length_edit.text(), '0, 15, 35')
            w.scale_segment_length_edit.setText('5, 20, 40')
            w.scale_segment_length_edit.returnPressed.emit()
            fixtures.wait_for_scale_result(w)
            self.assertTrue(w.apply_scale_edit())
            self.assertTrue(w.session.dirty)
            w.compact_save_check.setCheckState(Qt.CheckState.Checked)
            w.save_current_annotations()
            SaveButtonsTests.wait_for_save(self, w)
            failed.assert_not_called()
            w.load_annotation(path, auto_open_video=False)
            w.begin_scale_edit()
            self.assertEqual(w.scale_length_map(w.scale_pending_bars[0]), {0: 15., 1: 20.})
            ticks = w.canvas.scale_bar_overlay[0]['ticks']
            self.assertEqual({round(t['point'][1]): t['label'] for t in ticks
                              if round(t['point'][1]) in (30, 180, 380)}, {30: '5', 180: '20', 380: '40'})
            w.handle_scale_double_click(200., 180.)
            self.assertEqual(w.scale_segment_length_edit.text(), '5, 20, 40')

    def test_guide_menu_previews_a_bar_without_modifying_the_draft(self):
        from PySide6.QtWidgets import QMenu
        w = self.start()
        key = w.scale_draft_key()
        w.scale_guide_btn.click()
        menu = w.scale_guide_btn.findChild(QMenu)
        self.assertIsNotNone(menu)
        action = next(a for a in menu.actions() if 'suggested' in a.text())
        action.trigger()
        menu.close()
        self.assertEqual(w.scale_draft_key(), key)
        self.assertEqual(len(w.canvas.suggested_bar), 2)
        self.assertTrue(w.canvas.scale_bar_overlay_visible)
        w.show_suggested_bar(None)
        self.assertIsNone(w.canvas.suggested_bar)

    def test_step_burst_waits_for_pending_picture_and_drains_in_order(self):
        w = self.window
        w.session.total_frames = 100
        w.current_frame = 72
        w.exact_paused_pending_frame = 71
        w._exact_step_in_flight = True
        with patch.object(w, 'request_exact_paused_frame') as request:
            for _ in range(4):
                w.queue_mpv_gl_step(-1)
                w.flush_mpv_gl_step()
            request.assert_not_called()
            self.assertEqual(w.mpv_gl_queued_frame, 67)
            w.current_frame = 71
            w.exact_paused_pending_frame = None
            for frame in range(70, 66, -1):
                w.flush_mpv_gl_step()
                self.assertEqual(request.call_args.args[0], frame)
                w.current_frame = frame
            self.assertIsNone(w.mpv_gl_queued_frame)
        w.mpv_gl_step_timer.stop()

    def test_retained_paused_texture_tracks_switch_without_stepping(self):
        c = self.window.canvas
        c.set_native_video_mode(True)
        c.set_frame_bgr(np.zeros((40, 80, 3), np.uint8))
        c.set_exact_paused_video_active(True)
        transform = np.array([[0., -1., 40.], [1., 0., 0.], [0., 0., 1.]])
        for matrix, size in ((transform, (40, 80)), (None, (80, 40))):
            c.set_coordinate_transform(matrix)
            c.set_video_dimensions(*size)
            self.assertEqual(c.gl_video_output_size, size)
            np.testing.assert_equal(c.gl_video_source_to_output, matrix)
        c.set_native_video_mode(False)

    def test_suggested_bar_can_be_dismissed_dragged_and_undone(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        w = self.start()
        c = w.canvas
        c.set_video_dimensions(600, 440)
        def pos(x, y):
            return c.video_to_widget_float(x, y)
        pair = [(40., 40.), (180., 40.)]
        w.show_suggested_bar(pair)
        QTest.mouseClick(c, Qt.LeftButton, pos=pos(220, 360))
        self.assertIsNone(c.suggested_bar)
        self.assertEqual(len(w.scale_pending_bars), 1)
        w.show_suggested_bar([(100., 110.), (300., 110.)])
        QTest.mouseClick(c, Qt.LeftButton, pos=pos(300, 110))
        self.assertIsNone(c.suggested_bar)
        self.assertEqual(len(w.scale_pending_bars), 1)
        self.assertEqual(w.scale_selected_point, (0, 0))
        w.show_suggested_bar(pair)
        QTest.mouseClick(c, Qt.LeftButton, pos=pos(110, 40))
        self.assertEqual(len(w.scale_pending_bars), 2)
        self.assertFalse(w.scale_length_map(w.scale_pending_bars[-1]))
        w.undo_scale_draft()
        w.show_suggested_bar(pair)
        QTest.mousePress(c, Qt.LeftButton, pos=pos(110, 40))
        QTest.mouseMove(c, pos(110, 70))
        QTest.mouseRelease(c, Qt.LeftButton, pos=pos(110, 70))
        self.assertIsNone(c.suggested_bar)
        self.assertEqual(len(w.scale_pending_bars), 2)
        bar = w.scale_pending_bars[-1]
        np.testing.assert_allclose(bar['points'], [[40., 70.], [180., 70.]], atol=2)
        self.assertFalse(w.scale_length_map(bar))
        w.undo_scale_draft()
        self.assertEqual(len(w.scale_pending_bars), 1)
        w.show_suggested_bar(pair)
        QTest.mousePress(c, Qt.LeftButton, pos=pos(180, 40))
        QTest.mouseRelease(c, Qt.LeftButton, pos=pos(180, 80))
        np.testing.assert_allclose(w.scale_pending_bars[-1]['points'], [[40., 40.], [180., 80.]], atol=2)

    def test_close_points_prefer_selected_line_in_both_hit_paths(self):
        w = self.start()
        w.canvas.set_video_dimensions(600, 440)
        w.add_scale_bar()
        w.scale_pending_bars[1]['points'][0][0] += 1
        w.scale_selected_lines = [1]
        w.refresh_scale_bar_overlay()
        self.assertEqual(w.scale_hit_test(300., 110.)[1:3], (1, 0))
        pos = w.canvas.video_to_widget_float(300., 110.)
        self.assertEqual(w.canvas.hit_scale_point_marker(pos), (1, 0))

    def test_suggests_missing_directions_without_adding_evidence(self):
        from ui.scale_guidance import suggested_bars
        lines = [dict(id='L1', points=[[200., 10.], [200., 290.]], lengths_cm=[dict(segment=0, cm=14)])]
        suggestions = suggested_bars(lines, (400, 300))
        self.assertEqual(suggestions[0][0], 'horizontal')
        self.assertEqual(len(lines), 1)
        for name, pair in suggestions:
            self.assertTrue(np.all(np.array(pair) >= 0))
            self.assertTrue(np.all(np.array(pair) < (400, 300)))

    def test_local_field_margin_zoom_and_click(self):
        from PySide6.QtCore import QPoint
        from rendering.view_geometry import LocalView

        c = self.window.canvas
        c.set_video_dimensions(200, 100)
        c.resize(400, 200)
        c.local_view = LocalView({}, np.eye(3), np.eye(3), 1., np.full((100,200,2), np.nan, np.float32))
        anchor = QPoint(20, 20)
        original = c.widget_to_video_float(anchor, allow_outside=True, output=True)
        self.assertIsNone(c.widget_to_video(anchor, allow_outside=True))
        c.zoom_at(1.5, anchor)
        self.assertEqual(c.video_to_widget_float(*original, output=True), anchor)

    def test_review_identifies_auto_and_read_only_model(self):
        w = self.start()
        dialog = w.open_geometry_review()
        self.assertIsInstance(dialog.advanced, QToolButton)
        self.assertEqual(dialog.model.displayText('Auto'), 'Auto (Uniform)')
        dialog.advanced.click()
        self.assertTrue(dialog.advanced.isChecked())
        self.assertTrue(dialog.form.isRowVisible(dialog.inputs['roi']))
        dialog.reject()
        w.cancel_scale_edit()
        w.session.scale_calibration = 20.
        dialog = w.open_geometry_review()
        self.assertEqual(dialog.model.currentData(), 'uniform')
        self.assertFalse(dialog.confirm_button.isEnabled())
        self.assertFalse(dialog.advanced.isEnabled())
        dialog.reject()

    def enter_frame(self, w, number):
        from PySide6.QtTest import QTest
        from PySide6.QtCore import Qt
        field = w.scale_source_edits[2]
        self.assertTrue(field.isEnabled() and not field.isReadOnly())
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field, str(number))
        QTest.keyClick(field, Qt.Key_Return)
        self.assertTrue(w.scale_edit_active)

    def test_frame_enter_for_point_and_selected_bars_with_reference_only(self):
        w = self.start()
        w.add_scale_bar()
        a, b = w.scale_pending_bars
        a.pop('raw_observations')
        w.scale_selected_lines = [0]
        w.scale_selected_point = (0, 0)
        w.scale_evidence_changed()
        self.enter_frame(w, 4)
        self.assertEqual(a['raw_observations'][0]['frame'], 4)
        self.assertIsNone(a['raw_observations'][1])
        w.scale_selected_lines = [0, 1]
        w.refresh_scale_bar_overlay()
        self.enter_frame(w, 8)
        for bar in (a, b):
            self.assertEqual(bar['placement_frame'], 8)
            self.assertEqual({o['frame'] for o in bar['raw_observations']}, {8})
        self.assertEqual(w.scale_placement_frames(), (8,))

    def test_expanded_canvas_grows_with_registered_rows_but_manual_stays_fixed(self):
        import pandas as pd
        w = self.start()
        w.session.working_df = pd.DataFrame(dict(frame=[1, 1], x=[-75., 120.], y=[60., 480.]))
        w.scale_evidence_changed()
        result = w.scale_draft.request_now()
        self.assertEqual(result.area, (-75., 0., 600., 480.))
        w.session.scale_calibration = result.calibration
        w.session.working_df.loc[0, 'x'] = -89.
        w._annotation_revision += 1
        self.assertEqual(w.compact_scale_calibration()['measurement_roi_px'][0], [-89., 0.])
        w.scale_draft_options.update(area_policy='manual', roi='0,0,600,440')
        w.scale_evidence_changed()
        self.assertEqual(w.scale_draft.request_now().area, (0., 0., 600., 440.))

    def test_frame_enter_assigns_current_frame_to_unplaced_ratio(self):
        w = self.window
        w.session.width, w.session.height, w.session.total_frames = 600, 440, 10
        w.session.scale_calibration = 25.
        w.current_frame = 3
        w.show_calibration_page(w.scale_tab_widget)
        w.begin_scale_edit()
        self.enter_frame(w, 3)
        self.assertEqual(w.scale_draft.request_now().state, 'accepted')
        self.assertTrue(w.apply_scale_edit())
        self.assertEqual(w.compact_scale_calibration()['placement_frame'], 3)

    def test_frame_enter_for_declared_ratio(self):
        w = self.window
        w.session.width, w.session.height, w.session.total_frames = 600, 440, 10
        w.show_calibration_page(w.scale_tab_widget)
        w.begin_scale_edit()
        w.point_scale_edit.setText('25')
        w.scale_text_edited('25')
        self.enter_frame(w, 6)
        self.assertEqual(w.scale_placement_frames(), (6,))
        result = w.scale_draft.request_now()
        self.assertEqual(result.calibration['placement_frame'], 6)
        self.assertEqual(result.calibration['mean'], 25)
        self.assertTrue(w.undo_scale_draft())
        self.assertNotEqual(w.scale_source_edits[2].text(), '6')
        self.enter_frame(w, 7)
        self.assertEqual(w.scale_draft.request_now().state, 'accepted')
        self.assertTrue(w.apply_scale_edit())
        self.assertEqual(w.current_committed_scale_calibration()['placement_frame'], 7)
        self.assertEqual(w.scale_placement_frames(), (7,))
        from core.annotation_store import metadata
        from core.scale_calibration import load_saved_calibration
        path = self.project_folder / 'ratio.sqlite'
        with ResultStore(path) as store:
            store.save(rows(), metadata_values=dict(scale_calibration=w.compact_scale_calibration()))
        cal = load_saved_calibration(metadata(path)['scale_calibration'])
        self.assertEqual((cal['placement_frame'], cal['mean']), (7, 25.))
        w.begin_scale_edit()
        self.assertEqual(w.scale_source_edits[2].text(), '7')

    def test_frame_summary_and_bulk_reprojection_preserve_geometry(self):
        w = self.start()
        field = w.scale_source_edits[2]
        self.assertEqual(field.text(), '1')
        w.load_camera_motion_from_working_df(compact_override=dict(
            enabled=True, model='translation', keyframes={'1': [[30, 30]], '10': [[48, 30]]}))
        w.current_frame = 6
        w.add_scale_bar()
        w.scale_pending_bars[1]['length_cm'] = 11.
        w.scale_evidence_changed()
        w.scale_selected_lines = []
        w.refresh_scale_bar_overlay()
        self.assertEqual(field.placeholderText(), 'Multiple')
        before = [bar['points'] for bar in w.scale_pending_bars]
        self.assertEqual(before[1][0][0], before[0][0][0] - 10.)
        w.scale_draft.request_now()
        fixtures.wait_for_scale_result(w)
        self.assertEqual(w.scale_draft.result.area, (-22., -4., 604., 444.))
        self.assertAlmostEqual(w.scale_draft.result.calibration['mean'], 20.)
        field.setText('9')
        field.setModified(True)
        w.change_scale_source_observation()
        self.assertEqual(field.text(), '9')
        after = w.scale_lines_at_reference(w.scale_pending_bars, strict=True)
        for bar, points in zip(after, before):
            np.testing.assert_allclose(bar['points'], points)
            for obs, point in zip(bar['raw_observations'], points):
                self.assertEqual(obs['frame'], 9)
                self.assertAlmostEqual(obs['source_px'][0], point[0]+16.)
                self.assertIn('original_observation', obs)
        self.assertTrue(w.undo_scale_draft())
        self.assertEqual([bar['raw_observations'][0]['frame'] for bar in w.scale_pending_bars], [1, 6])
        w.scale_pending_bars[1]['raw_observations'][0]['source_px'][0] = 599.
        self.assertFalse(w.reframe_scale_selection(10))
        self.assertEqual([bar['raw_observations'][0]['frame'] for bar in w.scale_pending_bars], [1, 6])

    def test_review_and_draft_share_camera_coverage_and_padding(self):
        w = self.start()
        w.load_camera_motion_from_working_df(compact_override=dict(
            enabled=True, model='translation', keyframes={'1': [[30, 30]], '10': [[48, 30]]}))
        w.scale_draft.request_now()
        fixtures.wait_for_scale_result(w)
        expected = w.scale_draft.result.area
        self.assertEqual(w.scale_area_combo.currentData(), 'canvas')
        self.assertEqual(expected, (-22., -4., 604., 444.))
        self.assertTrue(w.apply_scale_edit())
        dialog = w.open_geometry_review('auto')
        self.assertEqual(dialog.extents.currentData(), 'canvas')
        self.assertEqual(dialog.preview['calibration']['measurement_roi_px'][0], [-22., -4.])
        dialog.select_extent(dialog.extents.findData('coverage'))
        dialog.recalculate()
        roi = dialog.preview['calibration']['measurement_roi_px']
        self.assertEqual(roi[0], [-18., 0.])
        self.assertEqual(roi[2], [600., 440.])
        dialog.reject()

    def test_load_before_show_opens_review_once_for_unconfirmed_scale(self):
        w = self.window
        src = self.project_folder / 'unconfirmed.sqlite'
        scale = dict(type='projective_1d', mean=10., lines=[dict(id='L1', reference_frame=1,
                     points=[[20., 30.], [20., 180.], [20., 245.]], segments_cm=[15., 5.])])
        with ResultStore(src) as store:
            store.save(rows(), metadata_values=dict(scale_calibration=scale, info_video=dict(size=[200, 300])))
        original = src.read_bytes()
        w.load_annotation(src, metadata_override={}, auto_open_video=False)
        w.show()
        self.app.processEvents()
        dialog = getattr(w, '_geometry_review_dialog', None)
        self.assertIsNotNone(dialog)
        self.assertEqual(dialog.windowTitle(), 'Review Scale')
        self.assertTrue(dialog.isVisible())
        dialog.reject()
        w.hide()
        w.show()
        self.app.processEvents()
        self.assertIsNone(w._geometry_review_dialog)
        self.assertEqual(src.read_bytes(), original)

    def test_matrix_only_review_keeps_coefficients_and_requires_domain(self):
        w = self.window
        w.session.width, w.session.height = 600, 440
        matrix = np.diag([.1, .12, 1.]).tolist()
        scale = dict(type='affine', matrix_px_to_cm=matrix)
        src = self.project_folder / 'matrix.sqlite'
        with ResultStore(src) as store:
            store.save(rows(), metadata_values=dict(scale_calibration=scale, info_video=dict(size=[600, 440])))
        w.load_annotation(src, metadata_override={}, auto_open_video=False)
        dialog = w.show_geometry_revision()
        self.assertEqual(dialog.model.currentData(), 'affine')
        self.assertEqual(dialog.extents.currentData(), 'canvas')
        self.assertEqual(dialog.preview['calibration']['matrix_px_to_cm'], matrix)
        self.assertEqual(dialog.preview['calibration']['measurement_roi_px'][2], [600., 440.])
        self.assertTrue(dialog.apply_choice())
        self.assertTrue(w.session.scale_calibration['fit_result_version'])
        self.assertEqual(w.session.scale_calibration['matrix_px_to_cm'], matrix)

    def test_local_field_requires_review_and_does_not_switch_model(self):
        w = self.window
        src = self.project_folder / 'field.sqlite'
        lines = [dict(id='A', points=[[10, 10], [210, 10]], length_cm=10., reference_frame=1),
                 dict(id='B', points=[[10, 10], [10, 210]], length_cm=11., reference_frame=1)]
        scale = dict(type='local_field', lines=lines, mean=19.)
        with ResultStore(src) as store:
            store.save(rows(), metadata_values=dict(scale_calibration=scale, info_video=dict(size=[600, 440])))
        original = src.read_bytes()
        w.load_annotation(src, metadata_override={}, auto_open_video=False)
        w.session.geometry_revision['camera_review_issues'] = ['unregistered_frame_1', 'camera_coordinates_changed']
        dialog = w.show_geometry_revision()
        self.assertIn('current Camera is retained', dialog.diagnostics.toPlainText())
        self.assertEqual(dialog.model.currentData(), 'local_field')
        self.assertEqual(dialog.extents.currentData(), 'canvas')
        self.assertEqual(dialog.preview['calibration']['field_domain_px'], [0., 0., 600., 440.])
        dialog.reject()
        self.assertEqual(src.read_bytes(), original)
        self.assertFalse(w.session.geometry_revision.get('activated'))

    def test_reprojection_never_turns_multiple_observations_into_single_frame_evidence(self):
        from core.scale_binding import fixed_source_scale_binding
        w = self.start()
        def camera(dx):
            return dict(enabled=True, model='translation', keyframes={'1': [[30, 30]], '10': [[30 + dx, 30]]})
        w.load_camera_motion_from_working_df(compact_override=camera(18))
        w.current_frame = 6
        w.add_scale_bar()
        w.scale_pending_bars[1]['length_cm'] = 11.
        self.assertTrue(w.reframe_scale_selection(1))
        w.scale_draft.request_now()
        fixtures.wait_for_scale_result(w)
        from core.scale_calibration import calibration_to_json_value, load_saved_calibration
        with ResultStore(self.project_folder / 'observations.sqlite') as store:
            store.save(rows(), metadata_values=dict(scale_calibration=calibration_to_json_value(w.scale_draft.result.calibration)))
        from core.annotation_store import metadata
        cal = load_saved_calibration(metadata(self.project_folder / 'observations.sqlite')['scale_calibration'])
        self.assertIsNone(fixed_source_scale_binding(cal))
        self.assertEqual(cal['lines'][1]['raw_observations'][0]['original_observation']['frame'], 6)
        w.scale_selected_point = (1, 0)
        w.refresh_scale_bar_overlay()
        self.assertIn('frame 6', w.scale_frame_caption.toolTip())
        projected, valid = w.scale_for_camera_revision(cal, camera(36))
        self.assertTrue(valid)
        np.testing.assert_allclose(projected['lines'][1]['points'][0], [280., 110.])
        w.load_camera_motion_from_working_df(compact_override=camera(36))
        updated = w.scale_lines_at_reference(w.scale_pending_bars, strict=True)
        np.testing.assert_allclose(updated[1]['points'][0], [280., 110.])
        self.assertEqual(updated[1]['raw_observations'][0]['original_observation']['frame'], 6)

    def test_select_bars_and_double_click_length(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QCheckBox
        w = self.start()
        w.show()
        self.app.processEvents()
        w.scale_pending_bars = [dict(id=f'L{i}', points=[[x, 30.], [x, 320.]], reference_frame=1)
                                for i, x in enumerate([60., 220., 410.], 1)]
        w.scale_selected_lines = []
        w.scale_evidence_changed()
        w.refresh_scale_bar_overlay()
        self.enterContext(patch.object(w.canvas, 'display_scale', return_value=1.))
        self.assertTrue(w.handle_scale_left_click(60., 150.))
        self.assertEqual(w.scale_selected_lines, [0])
        self.assertIsNone(w.scale_segment_editor)
        w.handle_scale_left_click(220., 150.)
        self.assertEqual(w.scale_angle_editor_pair, (0, 1))
        w.handle_scale_left_click(410., 150., ctrl=True)
        self.assertEqual(w.scale_selected_lines, [0, 1, 2])
        self.assertIsNone(w.scale_angle_editor)

        def choose():
            dialog = QApplication.activeModalWidget()
            dialog.findChildren(QCheckBox)[0].setChecked(False)
            dialog.accept()
        QTimer.singleShot(0, choose)
        w.select_scale_rulers()
        self.assertEqual(w.scale_angle_editor_pair, (1, 2))
        w.handle_scale_double_click(220., 150.)
        self.assertEqual(w.scale_segment_editor_target, (1, 0))
        self.assertIsNone(w.scale_angle_editor)
        self.assertNotIn('245,245,245', w.scale_segment_editor.styleSheet())

    def test_middle_click_and_fields_keep_registered_tick_on_line(self):
        w = self.start()
        bar = w.scale_pending_bars[0]
        w.scale_insert_middle_point(0, 0, (300., 220.), source_point=(307., 220.))
        self.assertEqual(bar['raw_observations'][1]['source_px'], [300., 220.])
        w.move_scale_point_to(0, 1, 321., 235., source_point=(321., 235.))
        self.assertEqual(bar['raw_observations'][1]['source_px'], [300., 235.])
        for edit, value in zip(w.scale_source_edits, ('320','241')):
            edit.setText(value)
            edit.setModified(True)
        w.change_scale_source_observation()
        self.assertEqual(bar['points'][1], [300., 241.])
        self.assertEqual(bar['raw_observations'][1]['source_px'], [300., 241.])
        self.assertEqual(w.scale_lines_at_reference([bar], strict=True)[0]['points'], bar['points'])

    def test_role_combo_switches_only_the_selected_bar(self):
        w = self.start()
        combo = w.scale_role_combo
        self.assertEqual(combo.currentData(), 'metric_ruler')
        for role in ('direction_only', 'metric_ruler'):
            combo.activated.emit(combo.findData(role))
            self.assertEqual(combo.currentData(), role)
            self.assertEqual(w.scale_pending_bars[0]['role'], role)

    def test_camera_table_fits_four_rows_with_scrollbar(self):
        from PySide6.QtTest import QTest
        w = self.window
        w.camera_motion_keyframes = {f: [(1, 2), (11, 12)] for f in range(1, 21)}
        w.update_camera_motion_table()
        w.resize(1400, 920)
        w.show()
        w.show_calibration_page(w.camera_tab_widget)
        QTest.qWait(120)
        table = w.camera_motion_table
        header = table.horizontalHeader()
        self.assertTrue(table.horizontalScrollBar().isVisible())
        self.assertGreaterEqual(header.height(), header.fontMetrics().height() + 6)
        self.assertGreaterEqual(table.rowHeight(0), table.fontMetrics().height() + 1)
        self.assertGreaterEqual(table.viewport().height(), 4 * table.rowHeight(0),
            (w.command_mode_tabs.height(), table.height(), header.height(), table.viewport().height(), table.rowHeight(0)))

    def test_camera_table_fits_large_font_and_restores_it_with_more_space(self):
        from PySide6.QtTest import QTest
        w = self.window
        table = w.camera_motion_table
        font = table.font()
        font.setPixelSize(21)
        for widget in (w.camera_tab_widget, table, table.horizontalHeader()):
            widget.setFont(font)
        w.camera_motion_keyframes = {f: [(1, 2), (11, 12)] for f in range(1, 21)}
        w.update_camera_motion_table()
        w.resize(1400, 920)
        w.show()
        w.show_calibration_page(w.camera_tab_widget)
        QTest.qWait(120)
        self.assertEqual(w.command_mode_tabs.height(), 250)
        self.assertTrue(table.horizontalScrollBar().isVisible())
        self.assertGreaterEqual(table.viewport().height(), 4 * table.rowHeight(0))
        self.assertGreaterEqual(table.rowHeight(0), table.fontMetrics().height() + 1)
        w.command_mode_tabs.setFixedHeight(380)
        QTest.qWait(60)
        self.assertEqual(table.font().pixelSize(), 21)
        self.assertGreaterEqual(table.viewport().height(), 4 * table.rowHeight(0))

    def test_full_rank_without_holdouts_is_informational_and_rectifies_squares(self):
        from core.scale_calibration import fit_planar_calibration, metrics_to_pixel, calibration_to_json_value
        from core.camera_geometry import transform_points_homography
        w = self.window
        w.session.width, w.session.height, w.session.total_frames = 600, 440, 10
        truth = np.array([[.2, .07], [.0, .22]])
        lines = [dict(id=f'L{i}', points=[[0, 0], point],
                      lengths_cm=[dict(segment=0, cm=float(np.linalg.norm(truth @ point)))])
                 for i, point in enumerate(([100, 0], [0, 100], [100, 100]), 1)]
        cal = fit_planar_calibration(lines, [], pixel_corners=[[0,0],[600,0],[600,440],[0,440]],
                                     requested='affine')['calibration']
        w.session.scale_calibration = calibration_to_json_value(cal)
        w.set_camera_canvas_mode('fixed_canvas', refresh=False)
        w.update_scale_status_labels()
        self.assertTrue(w.canvas_rectify_check.isEnabled())
        self.assertNotIn('L1', w.scale_need_label.text())
        self.assertRegex(w.scale_need_label.styleSheet(), '#(247cb5|82ccff)')
        ambiguous = w.solve_scale_review('auto', dict(w.default_scale_options(), click_sigma_px=4.))
        self.assertEqual(ambiguous.state, 'choice')
        automatic = w.solve_scale_review('auto', dict(w.default_scale_options(), click_sigma_px=1.))
        self.assertEqual(automatic.state, 'accepted')
        self.assertEqual(automatic.calibration['type'], 'affine')
        w.set_widget_value_quietly(w.canvas_rectify_check, True)
        matrix = w.camera_reference_matrix(1)
        xy = metrics_to_pixel(cal, np.array([[0.,0.],[1.,0.],[0.,1.]]), origin_px=(50., 50.))
        pts = transform_points_homography(xy, matrix)
        basis = pts[1:]-pts[0]
        self.assertAlmostEqual(np.linalg.norm(basis[0]), np.linalg.norm(basis[1]))
        self.assertAlmostEqual(np.dot(*basis), 0.)
        w.show_calibration_page(w.scale_tab_widget)
        w.begin_scale_edit()
        w.update_scale_status_labels()
        self.assertFalse(w.canvas.suggested_bar)
        self.assertEqual(len(w.scale_pending_bars), 3)
        self.assertNotIn('L1', w.scale_need_label.text())
        w.cancel_scale_edit()
        from core.scale_calibration import ruler_line_calibration
        w.session.scale_calibration = ruler_line_calibration(lines[0], positive_direction_px=(1., 0.))
        w.update_scale_status_labels()
        self.assertFalse(w.canvas_rectify_check.isEnabled())
        self.assertIsNone(w.rectified_scale())

    def test_minimal_homography_is_ready_with_neutral_advanced_note(self):
        from core.scale_calibration import fit_planar_calibration, calibration_to_json_value
        w = self.window
        w.session.width, w.session.height, w.session.total_frames = 600, 540, 10
        lines = [dict(id='L1', points=[[200, 100], [200, 400], [200, 500]], segments_cm=[30., 10.]),
                 dict(id='L2', points=[[200, 100], [300, 100], [400, 100]], segments_cm=[10., 10.])]
        angle = dict(type='angle', line_a='L1', line_b='L2', deg=90.)
        fit = fit_planar_calibration(lines, [angle], requested='homography',
                                     pixel_corners=[[0, 0], [600, 0], [600, 540], [0, 540]])
        w.session.scale_calibration = calibration_to_json_value(fit['calibration'])
        w.update_scale_status_labels()
        self.assertRegex(w.scale_need_label.styleSheet(), '#(247cb5|82ccff)')
        dialog = w.open_geometry_review('homography')
        self.assertTrue(dialog.confirm_button.isEnabled())
        self.assertRegex(dialog.status.styleSheet(), '#(247cb5|82ccff)')
        self.assertTrue(dialog.next_step.isHidden(), dialog.next_step.text())
        self.assertFalse(dialog.preview['conditional_reasons'])
        self.assertIn('Full rank.', dialog.diagnostics.toPlainText())
        self.assertIsNone(dialog.suggested_pair)
        dialog.select_model('affine')
        dialog.recalculate()
        self.assertEqual(w.scale_model_combo.currentData(), 'affine')
        self.assertEqual(w.current_display_scale_calibration()['type'], 'affine')
        dialog.reject()
        self.assertEqual(w.scale_model_combo.currentData(), 'homography')

    def test_fixed_canvas_uses_valid_scale_preview_until_cancel(self):
        w = self.start()
        initial = w.current_committed_scale_calibration()
        w.camera_canvas_expand_check.click()
        self.assertEqual(w.camera_canvas_mode(), 'fixed_canvas')
        result = w.scale_draft.request_now()
        self.assertIsNotNone(result.calibration)
        self.assertTrue(w.canvas_rectify_check.isEnabled())
        self.assertFalse(w.canvas_level_check.isEnabled())
        self.assertIn('+X', w.view_geometry_hint.text())
        w.canvas_rectify_check.click()
        self.assertIs(w.rectified_scale(), result.calibration)
        first = w.camera_canvas_geometry()
        w.metric_grid_check.setChecked(True)
        self.assertIs(w.export_metric_grid()['calibration'], result.calibration)
        w.scale_pending_bars[0]['length_cm'] = 12.
        w.scale_evidence_changed()
        updated = w.scale_draft.request_now()
        self.assertIs(w.rectified_scale(), updated.calibration)
        self.assertIsNot(first, w.camera_canvas_geometry())
        self.assertEqual(w.current_committed_scale_calibration(), initial)
        w.cancel_scale_edit()
        self.assertIsNone(w.rectified_scale())
        self.assertFalse(w.canvas_rectify_check.isEnabled())

    def test_source_registration_does_not_depend_on_display_rectification(self):
        w = self.start()
        scale = dict(w.scale_draft.request_now().calibration)
        scale.pop('camera_geometry_fingerprint', None)
        self.assertTrue(scale['lines'][0]['raw_observations'])
        w.cancel_scale_edit()
        w.session.scale_calibration = scale
        w.camera_motion_keyframes = {1: [(1, 2)], 10: [(1, 2)]}
        w.set_widget_value_quietly(w.camera_motion_enable_check, True)
        w.set_camera_canvas_mode('fixed_canvas', refresh=False)
        w.set_widget_value_quietly(w.canvas_rectify_check, True)
        self.assertFalse(w.scale_revision_stale(scale))
        np.testing.assert_allclose(w.camera_reference_matrix(1, 1, expanded=False), np.eye(3))

    def test_rotating_view_roundtrip_and_unmodified_source(self):
        w = self.start()
        w.cancel_scale_edit()
        w.set_camera_canvas_mode('fixed_canvas', refresh=False)
        w.camera_motion_enable_check.setChecked(False)
        w.canvas_angle_spin.setValue(30)
        w.canvas_rotate_check.setChecked(True)
        matrix = w.camera_canvas_matrix_for_frame(1)
        self.assertAlmostEqual(matrix[1, 0], .5)
        source = (123., 43.)
        mapped = w.source_point_to_camera_canvas(*source, frame_id=1)
        self.assertFalse(np.allclose(mapped, source))
        np.testing.assert_allclose(w.camera_canvas_point_to_source(*mapped, frame_id=1), source)
        np.testing.assert_allclose(w.camera_reference_matrix(1, expanded=False), np.eye(3))
        np.testing.assert_allclose(w.camera_reference_matrix(1), matrix)
        self.assertEqual(w.project_display_styles()['global']['display/canvas_angle'], 30)
        box = dict(x=150., y=120., w=100., h=40., track_id=1)
        projected = w.camera_canvas_transform_box(box, matrix)
        corners = np.array([[100,100], [200,100], [200,140], [100,140]])
        expected = corners @ matrix[:2,:2].T + matrix[:2,2]
        np.testing.assert_allclose(projected['projected_corners_px'], expected)
        self.assertNotIn('projected_corners_px', box)
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtGui import QImage, QPainter
        canvas = w.canvas
        canvas.overlay_items = [projected]
        canvas.overlay_marker_mode = 'box'
        canvas.overlay_box_thickness = 3
        canvas.overlay_geometry_rasterized = False
        image = QImage(800, 800, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        with patch.object(canvas, 'video_to_widget_float', lambda x,y: QPoint(round(x), round(y))), \
                patch.object(canvas, 'draw_box_text'), QPainter(image) as painter:
            canvas.draw_vector_boxes(painter)
            from PySide6.QtGui import QPolygonF
            from PySide6.QtCore import QPointF
            canvas.paint_box_outline(painter, canvas.item_rect(projected),
                QPolygonF([QPointF(*p) for p in expected]), padding=2)
        self.assertTrue(image.pixelColor(*np.rint(expected[0]).astype(int).tolist()).alpha())
        self.assertFalse(image.pixelColor(*np.rint(expected.min(axis=0)).astype(int).tolist()).alpha())
        w.canvas_rotate_check.setChecked(False)
        self.assertFalse(w.camera_expanded_canvas_enabled())

    def test_snap_keeps_frame_and_is_one_undo(self):
        w = self.start()
        raw = [[10., 10.], [60., 18.], [110., 10.]]
        bar = w.scale_pending_bars[0]
        bar.update(points=raw, raw_click_points=raw,
                   raw_observations=[w.geometry_observation(p, 1) for p in raw])
        w.scale_selected_point = (0, 1)
        w.scale_selected_lines = [0]
        w.scale_evidence_changed()
        w.refresh_scale_bar_overlay()
        w.update_snap_actions()
        self.assertTrue(w.snap_tick_action.isEnabled())
        self.assertTrue(w.canvas.scale_bar_overlay[0]['guide'])
        w.snap_ruler(True)
        self.assertEqual(bar['points'][1], [60., 10.])
        self.assertEqual(bar['raw_observations'][1]['frame'], 1)
        self.assertEqual(bar['raw_observations'][1]['before_alignment']['source_px'], raw[1])
        w.undo_scale_draft()
        self.assertEqual(w.scale_pending_bars[0]['points'], raw)
        w.snap_ruler(False)
        self.assertAlmostEqual(np.ptp(np.asarray(w.scale_pending_bars[0]['points'])[:, 1]), 0.)
        self.assertIsNone(w.ruler_guide(dict(points=raw[:2])))

    def test_direction_cells_pick_clear_and_level_origin(self):
        w = self.window
        self.assertFalse(hasattr(w, 'marker_direction_button'))
        w.session.width = w.session.height = 200
        w.session.working_info_points.update(markers={'origin': dict(x=20, y=15, frame=1),
                                                       'hive': dict(x=10, y=15, frame=1)})
        w.update_marker_table()
        col = w._marker_columns.index('x_positive')
        w.marker_table.setCurrentCell(0, col)
        w.marker_cell_clicked(0, col)
        self.assertFalse(w.canvas.marker_pick_active)
        w.marker_set_btn.click()
        self.assertTrue(w.canvas.marker_pick_active)
        self.assertTrue(w.canvas.pick_hint)
        w.handle_canvas_click(10., 15., False, False)
        w.handle_canvas_click(25., 30., False, False)
        self.assertEqual(w.session.working_info_points['markers']['x_positive']['direction_px'], [25, 30])
        self.assertFalse(w.canvas.marker_pick_active)
        w.apply_marker_value(w.visible_markers()[col], None)
        self.assertIsNone(w.origin_canvas_angle())
        w.set_marker_vector('x_positive', (20, 15), (20, 50))
        self.assertAlmostEqual(w.origin_canvas_angle(), -90.)
        with patch.object(w, 'camera_canvas_mode', return_value='fixed_canvas'):
            w.canvas_level_check.setChecked(True)
            self.assertAlmostEqual(w.canvas_rotation(), -90.)

    def test_rotate_and_align_can_switch_directly_or_both_be_off(self):
        w = self.window
        with patch.object(w, 'camera_canvas_mode', return_value='fixed_canvas'), \
                patch.object(w, 'origin_canvas_angle', return_value=30.):
            w.update_view_geometry_controls()
            rotate, level = w.canvas_rotate_check, w.canvas_level_check
            for choice in (rotate, level, rotate, rotate):
                choice.click()
                self.assertTrue(rotate.isEnabled() and level.isEnabled())
                self.assertFalse(rotate.isChecked() and level.isChecked())
            self.assertFalse(rotate.isChecked() or level.isChecked())

    def test_fixed_canvas_restores_manual_rotation_when_axis_is_missing(self):
        w = self.window
        w.set_camera_canvas_mode('fixed_canvas', refresh=False)
        w.canvas_angle_spin.setValue(15.)
        w.set_widget_value_quietly(w.canvas_rotate_check, True)
        w.set_widget_value_quietly(w.canvas_level_check, True)
        w.update_view_geometry_controls()
        self.assertFalse(w.canvas_level_check.isEnabled())
        self.assertTrue(w.canvas_angle_spin.isEnabled())
        self.assertEqual(w.canvas_rotation(), 15.)
        w.set_camera_canvas_mode('fixed_video', refresh=False)
        w.update_view_geometry_controls()
        self.assertFalse(w.canvas_angle_spin.isEnabled())
        self.assertFalse(w.canvas_rectify_check.isEnabled())
        self.assertEqual(w.canvas_rotation(), 0.)

    def test_direction_arrow_paints_and_drags_in_source_pixels(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtTest import QTest
        w = self.window
        w.session.width = w.session.height = 200
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.markers_tab_widget)
        w.session.working_info_points.update(markers={'origin': dict(x=20, y=15, frame=1)})
        w.update_marker_table()
        w.set_marker_vector('x_positive', (20, 15), (40, 15))
        with patch.object(w, 'marker_widget_point', side_effect=lambda xy: QPoint(*map(int, xy))), \
             patch.object(w.canvas, 'widget_to_video', return_value=(30, 55)):
            image = QImage(80, 80, QImage.Format.Format_ARGB32)
            image.fill(0)
            painter = QPainter(image)
            try:
                w.draw_marker_arrows(painter)
            finally:
                painter.end()
            self.assertGreater(image.pixelColor(35, 15).alpha(), 0)
            QTest.mousePress(w.canvas, Qt.LeftButton, pos=QPoint(40, 15))
            self.assertEqual(w.canvas_pick, ('direction', 'x_positive'))
            QTest.mouseRelease(w.canvas, Qt.LeftButton, pos=QPoint(30, 55))
            self.assertIsNone(w.canvas_pick)
            self.assertEqual(w.marker_endpoint('x_positive', 1), [30, 55])

    def test_event_note_pick_text_and_sqlite(self):
        from core.annotation_store import load_annotations
        w = self.window
        w.session.total_frames = 10
        event = dict(type='landing', start=1, end=4)
        self.assertTrue(w.commit_info_events([event], note='test'))
        self.assertEqual(w.info_events_table.rowCount(), 3)
        w.info_event_cell_clicked(2, 0)
        self.assertTrue(w.canvas.pick_hint)
        with patch.object(w.session, 'hit_test', return_value=[dict(track_id=42)]):
            w.handle_canvas_click(80., 45., False, False)
        self.assertEqual(w.normalized_info_events()[0]['ids'], [42])
        self.assertFalse(w.canvas.pick_hint)
        from PySide6.QtWidgets import QApplication, QLineEdit, QDialogButtonBox
        from PySide6.QtCore import QTimer
        def edit():
            dialog = QApplication.activeModalWidget()
            ids, text = dialog.findChildren(QLineEdit)
            ids.setText('42, 7, 42')
            text.setText('gq 备注')
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        QTimer.singleShot(0, edit)
        w.info_event_cell_double_clicked(2, 0)
        self.assertEqual(w.info_events_table.item(2,0).text(), 'gq 备注')
        path = self.project_folder/'events.sqlite'
        w.session.save_edited_as(path)
        saved = load_annotations(path)[1]['info_events'][0]
        self.assertEqual(saved['note'], 'gq 备注')
        self.assertEqual(saved['ids'], [42,7])
        from core.markers import annotation_links
        self.assertEqual(list(annotation_links(dict(info_events=[saved]),frame=2,track_id=7))[0]['key'],'landing')
        w.session.undo()
        self.assertEqual(w.normalized_info_events()[0]['ids'], [42])
        w.session.redo()
        self.assertEqual(w.normalized_info_events()[0]['ids'], [42,7])


def test_matrix_conversion_is_idempotent_and_does_not_refit():
    scale = dict(type='affine', matrix_px_to_cm=np.diag([.1, .12, 1.]).tolist(),
                 measurement_roi_px=[[0, 0], [600, 0], [600, 440], [0, 440]])
    with patch('core.geometry_revision.fit_planar_calibration', side_effect=AssertionError('refit')):
        report = inspect_revision(dict(scale_calibration=scale, info_video=dict(size=[600, 440])))
    assert report['status'] == 'equivalent'
    result = report['candidate']['scale_calibration']
    assert result['matrix_px_to_cm'] == scale['matrix_px_to_cm']
    assert result['fit_result_version']
    assert inspect_revision(report['candidate'])['status'] == 'current'
