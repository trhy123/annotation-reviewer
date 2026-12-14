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

    def test_draft_visible_on_camera_and_incomplete_keeps_grid_style(self):
        w = self.start()
        w.metric_grid_opacity_spin.setValue(91)
        cal = w.scale_draft.request_now().calibration
        self.assertIsNotNone(cal)
        w.set_scale_option('cross_axis_equal_first_tick', False)
        self.assertEqual(w.scale_draft.request_now().state, 'incomplete')
        self.assertEqual(w.canvas.metric_plane['style'], w.metric_grid_style())
        w.show_calibration_page(w.camera_tab_widget)
        w.refresh_metric_grid_overlay()
        self.assertIs(w.canvas.metric_plane['calibration'], cal)
        self.assertEqual(w.canvas.metric_plane['style'], w.metric_grid_style())
        w.cancel_scale_edit()
        self.assertIsNone(w.preview_geometry())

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

    def test_applied_scale_reopens_with_holdout_ids_and_rectifies_metric_squares(self):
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
        self.assertIn('L1', w.scale_need_label.text())
        w.set_widget_value_quietly(w.canvas_rectify_check, True)
        matrix = w.camera_reference_matrix(1)
        xy = metrics_to_pixel(cal, np.array([[0.,0.],[1.,0.],[0.,1.]]), origin_px=(50., 50.))
        pts = transform_points_homography(xy, matrix)
        basis = pts[1:]-pts[0]
        self.assertAlmostEqual(np.linalg.norm(basis[0]), np.linalg.norm(basis[1]))
        self.assertAlmostEqual(np.dot(*basis), 0.)
        w.begin_scale_edit()
        w.update_scale_status_labels()
        self.assertIn('L1', w.scale_need_label.text())
        w.cancel_scale_edit()
        from core.scale_calibration import ruler_line_calibration
        w.session.scale_calibration = ruler_line_calibration(lines[0], positive_direction_px=(1., 0.))
        w.update_scale_status_labels()
        self.assertFalse(w.canvas_rectify_check.isEnabled())
        self.assertIsNone(w.rectified_scale())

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
        col = w._marker_columns.index('hive')
        w.marker_table.setCurrentCell(2, col)
        w.marker_cell_clicked(2, col)
        self.assertTrue(w.canvas.marker_pick_active)
        self.assertTrue(w.canvas.pick_hint)
        w.handle_canvas_click(25., 30., False, False)
        self.assertEqual(w.session.working_info_points['markers']['hive']['direction_px'], [25, 30])
        self.assertFalse(w.canvas.marker_pick_active)
        with patch('PySide6.QtWidgets.QInputDialog.getText', return_value=('', True)):
            w.edit_marker_direction('hive')
        self.assertNotIn('direction_px', w.session.working_info_points['markers']['hive'])
        w.set_marker_direction('origin', (20, 50))
        self.assertAlmostEqual(w.origin_canvas_angle(), -90.)
        with patch.object(w, 'camera_canvas_mode', return_value='fixed_canvas'):
            w.canvas_level_check.setChecked(True)
            self.assertAlmostEqual(w.canvas_rotation(), -90.)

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
        w.set_marker_direction('origin', (40, 15))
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
            self.assertEqual(w.canvas_pick, ('direction', 'origin'))
            QTest.mouseRelease(w.canvas, Qt.LeftButton, pos=QPoint(30, 55))
            self.assertIsNone(w.canvas_pick)
            self.assertEqual(w.marker_endpoint('origin', 1), [30, 55])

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
        self.assertEqual(w.normalized_info_events()[0]['note'], 'ID 42')
        self.assertFalse(w.canvas.pick_hint)
        with patch('PySide6.QtWidgets.QInputDialog.getText', return_value=('gq 备注', True)):
            w.info_event_cell_double_clicked(2, 0)
        self.assertEqual(w.info_events_table.item(2,0).text(), 'gq 备注')
        path = self.project_folder/'events.sqlite'
        w.session.save_edited_as(path)
        self.assertEqual(load_annotations(path)[1]['info_events'][0]['note'], 'gq 备注')
        w.session.undo()
        self.assertEqual(w.normalized_info_events()[0]['note'], 'ID 42')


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
