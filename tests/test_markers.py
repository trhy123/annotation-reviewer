import unittest
import csv
from pathlib import Path
import tempfile
from unittest.mock import patch
from PySide6.QtCore import QEvent, QPointF, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox, QPushButton
from core.reviewer_core import EditCommand
from core.markers import HIVE_REFERENCE, marker_coordinate, marker_value
import test_edit_interaction_followup as fixtures



class MarkerTests(unittest.TestCase):
    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def select_marker(self, key):
        w = self.w
        w.edit_tabs.setCurrentWidget(w.markers_tab_widget)
        w.marker_table.setCurrentCell(0, w._marker_columns.index(key))
        return w

    @staticmethod
    def answer_marker_dialog(button, text=None):
        def respond():
            dialog = QApplication.activeModalWidget()
            if text is not None:
                dialog.findChild(QLineEdit).setText(text)
            next(widget for widget in dialog.findChildren(QPushButton)
                 if widget.text().replace('&', '') == button).click()

        QTimer.singleShot(0, respond)

    def test_axis_vector_has_its_own_frame_and_origin_can_move(self):
        w = self.select_marker('origin')
        origin = next(row for row in w.visible_markers() if row['key'] == 'origin')
        w.apply_marker_value(origin, dict(x=40, y=50, frame=1))
        self.assertEqual(w.marker_table.rowCount(), 3)
        self.assertEqual(w.marker_table.verticalHeaderItem(2).text(), 'Note')
        self.assertEqual(w.marker_table.item(2,w._marker_columns.index('origin')).text(),'Frame=1')
        col = w._marker_columns.index('x_positive')
        w.marker_table.setCurrentCell(0, col)
        w.marker_cell_clicked(0, col)
        self.assertFalse(w.canvas.marker_pick_active)
        w.marker_set_btn.click()
        w.accept_canvas_pick(10, 20)
        w.accept_canvas_pick(50, 60)
        self.assertEqual(marker_value(w.session, 'origin'), dict(x=40, y=50, frame=1))
        self.assertAlmostEqual(w.origin_canvas_angle(), -45.)
        w.apply_marker_value(origin, dict(x=60, y=80, frame=1))
        self.assertAlmostEqual(w.origin_canvas_angle(), -45.)
        self.assertIn('-45.00°', w.marker_table.item(0, w._marker_columns.index('x_positive')).text())
        self.assertIn('${x_positive}', w.marker_table.item(0, w._marker_columns.index('y_positive')).text())
        w.set_camera_canvas_mode('fixed_canvas', refresh=False)
        w.canvas_level_check.click()
        scene = w.metric_overlay_scene(10.)
        self.assertEqual(scene['origin'], (60, 80))
        import numpy as np
        np.testing.assert_allclose(scene['transform'], w.camera_reference_matrix(1))
        w.canvas_level_check.click()
        self.assertEqual(w.metric_overlay_scene(10.)['origin'], (60, 80))

    def test_independent_axis_must_be_orthogonal(self):
        w = self.select_marker('origin')
        w.set_marker_vector('y_positive', (20, 30), (30, 20))
        self.assertAlmostEqual(w.origin_canvas_angle(), -45.)
        with self.assertRaisesRegex(ValueError, '90°'):
            w.set_marker_vector('x_positive', (80, 10), (90, 10))
        self.assertIsNone(marker_value(w.session, 'x_positive'))
        w.set_marker_vector('x_positive', (80, 10), (90, 20))
        self.assertAlmostEqual(w.origin_canvas_angle(), -45.)

    def test_boutlist_axes_cannot_override_orthogonality(self):
        import pandas as pd
        w = self.select_marker('origin')
        w._boutlist_field_mapping.update(x_positive='x_positive', y_positive='y_positive')
        values, message = w.read_marker_boutlist_values(pd.Series({
            'x_positive': '10, 20 → 50, 20 (Frame=1)', 'y_positive': '10, 20 → 35, 40 (Frame=1)'}))
        self.assertFalse(values)
        self.assertIn('90°', message)

    def test_measurements_and_fields(self):
        from core.markers import parse_marker_value, marker_text, measure_geometry
        for kind, raw, result in [
            ('polyline','0,0; 3,4',(5,)), ('polygon','0,0;3,0;0,4',(12,6)),
            ('angle','2,0;0,0;0,2',(90,)), ('oriented_angle','2,0;0,0;0,2',(-90,)),
            ('oriented_angle','2,0;0,0;0,-2',(90,))]:
            v=parse_marker_value(kind,raw,4)
            self.assertEqual(measure_geometry(kind,v['points']),result)
            self.assertEqual(parse_marker_value(kind,marker_text(v),2),v)
        self.assertEqual(parse_marker_value('number','0',4),0)
        self.assertEqual(parse_marker_value('choice','A',4,style={'choices':['A','B']}),'A')
        self.assertEqual(parse_marker_value('timestamp','12:43:00',4),'12:43:00')
        for kind,raw in [('number','nan'),('angle','0,0;0,0;1,0'),('choice','Z'),('timestamp','44:30:11'),
                         ('polyline','0,0'),('polygon','0,0;3,0;0,0')]:
            with self.assertRaises(ValueError):
                parse_marker_value(kind,raw,4,style={'choices':['A','B']})

    def test_geometry_pick_and_scale(self):
        w=self.w
        w.session.scale_calibration=2.
        w.marker_types.append(dict(key='road', kind='polyline', enabled=True, name='Road', style={}))
        w.update_marker_table()
        self.select_marker('road')
        w.marker_set_btn.click()
        w.accept_canvas_pick(10,10)
        w.accept_canvas_pick(16,18)
        w.marker_set_btn.click()
        v=marker_value(w.session,'road')
        self.assertEqual(v['points'],[[10,10],[16,18]])
        item=w.marker_table.item(0,w._marker_columns.index('road'))
        self.assertIn('10.00 px', item.text())
        self.assertIn('5.00 cm', item.toolTip())

    def test_geometry_drag_preserves_other_vertices_and_allows_cancel(self):
        w = self.w
        for kind in ('polyline', 'polygon', 'angle', 'oriented_angle'):
            key = 'shape_' + kind
            w.marker_types.append(dict(key=key, kind=kind, enabled=True, name=key, style={}))
            w.update_marker_table()
            self.select_marker(key)
            w.marker_set_btn.click()
            for xy in [(10,10),(60,50),(70,10)]:
                w.accept_canvas_pick(*xy)
            if w.canvas_pick:
                w.marker_set_btn.click()
            w.marker_set_btn.click()
            self.assertEqual(len(w._vertices),3)
            with patch.object(w, 'marker_widget_point', side_effect=lambda p:QPointF(*p)), \
                 patch.object(w.canvas,'widget_to_video',return_value=(41,40)):
                for event, pos in [(QEvent.MouseButtonPress,(60,50)), (QEvent.MouseMove,(41,40)),
                                   (QEvent.MouseButtonRelease,(41,40))]:
                    mouse=QMouseEvent(event,QPointF(*pos),QPointF(*pos),Qt.LeftButton,Qt.LeftButton,Qt.NoModifier)
                    self.assertTrue(w.marker_arrow_event(mouse))
            self.assertEqual(w._vertices,[[10,10],[41,40],[70,10]])
            self.assertEqual(marker_value(w.session,key)['points'][1],[60,50])
            w.marker_set_btn.click()
            self.assertEqual(marker_value(w.session,key)['points'][1],[41,40])
            w.marker_set_btn.click()
            w._vertices[1][0] = 1
            w.end_canvas_pick()
            self.assertEqual(marker_value(w.session,key)['points'][1],[41,40])

    def test_id_link_checks_respect_ranges_and_keep_unstructured_notes(self):
        w = self.w
        w.session.working_info_points['marker_notes'] = {'nest':dict(frame=5,ids=[4])}
        w.session.working_info_events = [dict(type='flight',start=8,end=12,ids=[7],note='ID 4')]
        for op,p,expected in [('swap_range',dict(id_a=4,id_b=7,ranges=[(6,9)]),['flight']),
                              ('set_id',dict(track_id=4,new_id=2,ranges=[(4,8)]),['nest']),
                              ('batch_edit',dict(commands=[dict(op='merge',params=dict(
                                  source_id=4,target_id=7,ranges=[(1,10)]))]),['nest','flight'])]:
            self.assertEqual([r['key'] for r in w.linked_id_changes(EditCommand(op,p))],expected)
        self.assertEqual(w.session.working_info_events[0]['note'],'ID 4')

    def test_marker_note_and_timestamp_roundtrip(self):
        w = self.w
        w.session.base_df['detected'] = True
        w.session.base_df['confidence'] = 90.
        w.session.rebuild()
        w.marker_types.append(dict(key='clock', kind='timestamp', enabled=True, name='Clock', style={}))
        w.update_marker_table()
        self.select_marker('clock')
        from datetime import datetime
        start = datetime.now().astimezone().replace(microsecond=0)
        with patch.object(w, 'frame_elapsed_seconds',return_value=61.25):
            w.marker_set_btn.click()
            w.update_marker_table()
        stamp = datetime.fromisoformat(marker_value(w.session,'clock'))
        self.assertLessEqual(start, stamp)
        self.assertLessEqual(stamp, datetime.now().astimezone())
        col = w._marker_columns.index('clock')
        self.assertIn('01:01.250', w.marker_table.item(2,col).toolTip())
        def edit():
            dialog = QApplication.activeModalWidget()
            for field, value in zip(dialog.findChildren(QLineEdit), ('2','4,7','example')):
                field.setText(value)
            from PySide6.QtWidgets import QDialogButtonBox
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        QTimer.singleShot(0,edit)
        w.marker_cell_double_clicked(2,col)
        self.assertIn('ID=4,7',w.marker_table.item(2,col).text())
        with patch.object(w, 'sync_video_to_frame') as jump:
            w.marker_cell_clicked(2,col)
            jump.assert_called_once_with(2,update_panels=True)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.object(w.session, 'last_saved_path', None):
            path = Path(folder.name)/'notes.sqlite'
            w.session.save_edited_as(path)
            reopened=type(w.session)()
            reopened.load_annotation(path)
            self.assertEqual(reopened.working_info_points['marker_notes']['clock'],
                             dict(frame=2,ids=[4,7],text='example'))

    def test_custom_direction_style_and_pick(self):
        from core.markers import parse_marker_value, marker_text
        from ui.marker_types import MarkerStyleDialog

        w = self.select_marker('origin')
        style = MarkerStyleDialog('direction', {}, w)
        self.assertEqual(style.style_values, dict(start='none', end='arrow', size=14., outline=2.,
                                                  fill='#ffe600', border='#000000'))
        style.fields['start'].setCurrentIndex(style.fields['start'].findData('circle'))
        style.accept()
        self.assertEqual(style.style_values['start'], 'circle')
        w.marker_types.append(dict(key='ledge', kind='direction', enabled=True, name='Ledge', style=style.style_values))
        w.update_marker_table()
        col = w._marker_columns.index('ledge')
        w.marker_table.setCurrentCell(0, col)
        w.marker_cell_clicked(0, col)
        self.assertFalse(w.canvas.marker_pick_active)
        w.marker_set_btn.click()
        self.assertTrue(w.marker_set_btn.isChecked())
        w.accept_canvas_pick(125, 20)
        w.accept_canvas_pick(160, 25)
        self.assertFalse(w.marker_set_btn.isChecked())
        self.assertIsNone(w.origin_canvas_angle())
        value = marker_value(w.session, 'ledge')
        self.assertEqual(parse_marker_value('direction', marker_text(value), 5)['direction_px'], [160, 25])
        self.assertEqual(marker_text(value), f'125, 20 -- 160, 25 (Frame={w.current_frame})')
        self.assertIn('-8.13°', w.marker_table.item(0, col).text())

    def test_marker_table_and_save_options(self):
        w = self.w
        w.session.working_analysis_start_frame = 1438
        w.session.working_capture_frame = 12000
        w.session.working_hive_x_px, w.session.working_hive_y_px = 1348, 1119
        w.session.working_info_points.update(captor_id_at_capture=123, hive_reference_frame=32)
        w.update_marker_table()
        expected = dict(analysis_start_frame='1438', capture_frame='12000',
                        origin='1348, 1119 (Frame=32)', hive=HIVE_REFERENCE, captor_id_at_capture='123')
        for key, value in expected.items():
            column = w._marker_columns.index(key)
            self.assertEqual(w.marker_table.item(0, column).text(), value)
            self.assertTrue(w.marker_table.horizontalHeaderItem(column).toolTip())
        self.assertEqual(w.marker_table.item(0, w._marker_columns.index('hive')).toolTip(),
                         '1348, 1119 (Frame=32)')
        save_layout = w.compact_save_check.parentWidget().layout()
        save_row = save_layout.getItemPosition(save_layout.indexOf(w.compact_save_check))[0]
        for widget in (w.save_target_only_check, w.verify_review_btn):
            self.assertEqual(save_layout.getItemPosition(save_layout.indexOf(widget))[0], save_row)
        cache_row = save_layout.getItemPosition(save_layout.indexOf(w.idle_layer_cache_check))[0]
        self.assertEqual(save_row + 1, cache_row)
        w.save_target_only_check.setChecked(True)
        w.compact_save_check.setCheckState(Qt.CheckState.PartiallyChecked)
        w.reset_export_selection()
        self.assertTrue(w.save_target_only_check.isChecked())
        w.save_display_settings(scope='Others')
        self.assertEqual(int(w.settings.value('display/compact_save')), 1)
        self.assertTrue(w.setting_bool('display/save_target_only'))
        w.compact_save_check.setChecked(False)
        w.save_target_only_check.setChecked(False)
        w.load_display_settings_from_ini()
        self.assertEqual(w.compact_save_check.checkState(), Qt.CheckState.PartiallyChecked)
        self.assertTrue(w.save_target_only)

    def test_box_marker_commits_only_after_apply(self):
        w = self.select_marker('captor_id_at_capture')
        w.session.working_info_points['captor_id_at_capture'] = 2
        w.selected_track_ids.clear()
        w.marker_set_btn.click()
        self.assertTrue(w.marker_set_btn.isChecked())
        w.canvas.setFixedSize(400, 200)
        w.canvas._update_rects()
        point = w.canvas.video_to_widget_float(50, 20)
        event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(point), QPointF(w.canvas.mapToGlobal(point)),
                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(w.canvas, event)
        self.assertEqual(w.marker_table.currentItem().text(), '1')
        self.assertEqual(w._marker_draft, 1)
        self.assertEqual(marker_value(w.session, 'captor_id_at_capture'), 2)
        with patch.object(w, 'prompt_update_boutlist_fields') as sync:
            self.answer_marker_dialog('Yes')
            w.marker_set_btn.click()
        self.assertFalse(w.marker_set_btn.isChecked())
        self.assertEqual(marker_value(w.session, 'captor_id_at_capture'), 1)
        self.assertEqual(sync.call_args.args[0]['captor_id_at_capture'], 1)
        self.assertIsNone(w.picking_marker_key)
        w.marker_set_btn.click()
        w.handle_canvas_click(50, 20, False, False)
        self.assertEqual(w._marker_draft, 1)
        w.handle_canvas_click(0, 0, False, False)
        self.assertIsNone(w._marker_draft)
        self.assertTrue(w.marker_set_btn.isChecked())
        self.assertEqual(marker_value(w.session, 'captor_id_at_capture'), 1)
        self.answer_marker_dialog('Clear')
        w.marker_set_btn.click()
        self.assertIsNone(marker_value(w.session, 'captor_id_at_capture'))

    def test_numbered_boundaries_refresh_and_preserve_separate_intervals(self):
        from ui.marker_types import MarkerTypesDialog

        w = self.w
        w.session.total_frames = 12
        dialog = MarkerTypesDialog(w)
        self.assertFalse(dialog.isModal())
        dialog.add_analysis_range()
        dialog.accept()
        self.assertEqual(int(w.settings.value('marker_types/origin/order')), 3)
        self.assertFalse(w.settings.contains('marker_types/origin/kind'))
        w.session.add_command(EditCommand('set_window', {'start_frame': 2, 'end_frame': 4}))
        w.update_marker_table()
        for key, frame, symbol in (('analysis_start_frame_2', 8, '【2'), ('analysis_end_frame_2', 10, '2】')):
            self.select_marker(key)
            w.current_frame = frame
            self.answer_marker_dialog('Yes')
            w.marker_set_btn.click()
            column = w._marker_columns.index(key)
            self.assertEqual(w.marker_table.item(0, column).text(), str(frame))
            self.assertEqual(w.marker_table.item(1, column).text(), symbol)
            self.assertIn(frame, [value for value, _ in w.frame_hud_markers()])
        self.assertEqual(w.session.analysis_ranges(), [(2, 4), (8, 10)])
        w.current_frame = 11
        start = next(row for row in w.visible_markers() if row['key'] == 'analysis_start_frame_2')
        with self.assertRaisesRegex(ValueError, 'Start must not be after End'):
            w.apply_marker_value(start, 11)

    def test_retype_builtin_marker_and_configure_origin(self):
        from ui.marker_types import MarkerTypesDialog

        w = self.w
        self.assertEqual(w._marker_columns[3:7], ['origin', 'x_positive', 'y_positive', 'hive'])
        w.session.working_capture_frame = 4
        dialog = MarkerTypesDialog(w)
        table = dialog.table
        origin = 3
        kind_column = table.fields.index('kind')
        self.assertFalse(table.cellWidget(origin, kind_column).isEnabled())
        for field in ('key', 'name', 'style'):
            self.assertFalse(table.item(origin, table.fields.index(field)).flags() & Qt.ItemFlag.ItemIsEditable)
        table.item(origin, table.fields.index('tip')).setText('Coordinate reference')
        table.item(origin, table.fields.index('enabled')).setCheckState(Qt.CheckState.Unchecked)
        table.setCurrentCell(origin, 0)
        self.assertFalse(dialog.style_btn.isEnabled())
        table.move_selected(1, current_only=True)

        capture = next(i for i, row in enumerate(table.definitions()) if row['key'] == 'capture_frame')
        control = table.cellWidget(capture, kind_column)
        self.assertTrue(control.isEnabled())
        table.setCurrentCell(capture, 0)
        control.setCurrentIndex(control.findData('box_id'))
        self.assertTrue(dialog.style_btn.isEnabled())
        control.setCurrentIndex(control.findData('text'))
        self.assertFalse(dialog.style_btn.isEnabled())
        dialog.accept()
        self.assertNotIn('origin', w._marker_columns)
        self.assertEqual(int(w.settings.value('marker_types/origin/order')), 4)
        self.assertEqual(w.settings.value('marker_types/origin/tip'), 'Coordinate reference')
        self.assertEqual(int(w.settings.value('marker_types/origin/enabled')), 0)

        self.select_marker('capture_frame')
        column = w._marker_columns.index('capture_frame')
        self.assertEqual(w.marker_table.item(1, column).text(), '')
        self.assertEqual(w.marker_table.item(0, column).textAlignment(), Qt.AlignmentFlag.AlignCenter)
        self.answer_marker_dialog('OK', 'Capture note')
        w.marker_set_btn.click()
        self.assertEqual(w.marker_table.item(0, column).text(), 'Capture note')
        self.assertEqual(w.session.working_capture_frame, 4)
        self.answer_marker_dialog('Clear')
        w.edit_marker_text('capture_frame')
        self.assertEqual(w.marker_table.item(0, column).text(), '')
        self.assertNotIn(4, [frame for frame, _ in w.frame_hud_markers()])

        dialog.reload()
        table = dialog.table
        control = table.cellWidget(capture, kind_column)
        control.setCurrentIndex(control.findData('frame'))
        dialog.accept()
        self.assertEqual(w.marker_table.item(0, column).text(), '4')
        self.assertEqual(w.marker_table.item(1, column).text(), '↑')

    def test_origin_and_hive_reference_and_independent_value(self):
        w = self.select_marker('origin')
        w.set_selected_marker()
        w.handle_canvas_click(-20, 70, False, False)
        self.assertIsNone(marker_coordinate(w.session, 'origin'))
        self.answer_marker_dialog('Yes')
        w.set_selected_marker()
        origin = dict(x=-20, y=70, **w.geometry_observation((-20,70)))
        self.assertEqual(marker_coordinate(w.session, 'origin'), origin)
        self.assertEqual(marker_coordinate(w.session, 'hive'), origin)
        self.assertEqual(marker_value(w.session, 'hive'), HIVE_REFERENCE)
        hive = next(row for row in w.visible_markers() if row['key'] == 'hive')
        w.apply_marker_value(hive, dict(x=20, y=12, frame=1))
        self.assertEqual(marker_coordinate(w.session, 'origin'), origin)
        self.assertEqual(marker_coordinate(w.session, 'hive'), dict(x=20, y=12, frame=1))
        w.session.undo()
        self.assertEqual(marker_coordinate(w.session, 'hive'), origin)
        w.session.redo()
        self.assertEqual(marker_coordinate(w.session, 'hive'), dict(x=20, y=12, frame=1))

    def test_marker_pick_cancels_when_switching_tabs(self):
        w = self.select_marker('origin')
        w.set_selected_marker()
        w.handle_canvas_click(30, 20, False, False)
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget)
        self.assertIsNone(w.picking_marker_key)
        self.assertIsNone(w.canvas.axis_preview_point)
        self.assertIsNone(marker_coordinate(w.session, 'origin'))

    def test_origin_grid_follows_hover_pick_and_cancel_in_both_canvas_modes(self):
        import numpy as np
        from PySide6.QtCore import QSignalBlocker
        w = self.select_marker('origin')
        original = dict(x=31, y=22, frame=1)
        w.session.working_info_points['axis_origin'] = original.copy()
        w.session.scale_calibration = w.session.scale_px_per_cm = 10.
        w.camera_motion_keyframes = {1: [(10, 20)], 9: [(42, 36)]}
        w.camera_motion_enable_check.setChecked(True)
        w.metric_grid_size_spin.setValue(2.)
        w.metric_grid_check.setChecked(True)
        image = np.zeros((100, 200, 3), dtype=np.uint8)

        def check_intersection(expected):
            vertical, horizontal = [], []
            _, _, bounds, _ = w.canvas.metric_overlay_view()
            plane = w.canvas.metric_plane
            path = w.canvas._metric_grid_cache.path(plane, bounds, plane['transform'])
            for line in path.toSubpathPolygons():
                a, b = line[0], line[-1]
                if abs(a.x() - b.x()) < 1e-6:
                    vertical.append(a.x())
                if abs(a.y() - b.y()) < 1e-6:
                    horizontal.append(a.y())
            self.assertTrue(w.canvas.metric_grid_overlay_visible)
            self.assertTrue(any(abs(x - expected[0]) < 1e-6 for x in vertical))
            self.assertTrue(any(abs(y - expected[1]) < 1e-6 for y in horizontal))

        for expanded in (False, True):
            with QSignalBlocker(w.camera_canvas_expand_check):
                w.camera_canvas_expand_check.setChecked(expanded)
            w.show_frame(5, update_panels=False, frame_override=image)
            self.select_marker('origin')
            w.set_selected_marker()
            w.preview_marker_origin(57., 39.)
            w.update_marker_preview()
            self.assertEqual(w.canvas.axis_preview_point, w.canvas.source_to_display_float(57., 39.))
            check_intersection(w.canvas.axis_preview_point)
            w.metric_grid_check.setChecked(False)
            w.pick_marker(76., 52.)
            w.preview_marker_origin(98., 77.)
            self.assertFalse(w.canvas.metric_grid_overlay_visible)
            w.metric_grid_check.setChecked(True)
            self.assertEqual(w.canvas.axis_preview_point, w.canvas.source_to_display_float(76., 52.))
            check_intersection(w.canvas.axis_preview_point)
            w.show_frame(6, update_panels=False, frame_override=image)
            self.assertIsNone(w.canvas.axis_preview_point)
            check_intersection(w.canvas.axis_origin_point)
            grid = w.export_metric_grid()
            np.testing.assert_allclose(grid['transform'], w.canvas.metric_plane['transform'])
            self.assertEqual(grid['origin'], w.canvas.metric_plane['origin'])
            w.show_frame(5, update_panels=False, frame_override=image)
            check_intersection(w.canvas.axis_preview_point)
            w.clear_marker_draft()
            self.assertIsNone(w.canvas.axis_preview_point)
            self.assertEqual(marker_coordinate(w.session, 'origin'), original)
            check_intersection(w.canvas.axis_origin_point)

    def test_fixed_video_axes_and_grid_extend_outside_the_picture(self):
        import numpy as np
        from PySide6.QtCore import QSignalBlocker

        w = self.select_marker('origin')
        w.session.working_info_points['axis_origin'] = dict(x=80, y=-30, frame=1)
        w.session.scale_calibration = w.session.scale_px_per_cm = 10.
        w.camera_motion_keyframes = {1: [(20, 20)], 9: [(50, 30)]}
        w.camera_motion_enable_check.setChecked(True)
        w.metric_grid_check.setChecked(True)
        w.metric_grid_size_spin.setValue(2.)
        w.axis_check.setChecked(True)
        w.canvas.resize(400, 500)
        image = np.zeros((100, 200, 3), dtype=np.uint8)

        for expanded in (False, True):
            with QSignalBlocker(w.camera_canvas_expand_check):
                w.camera_canvas_expand_check.setChecked(expanded)
            origins = []
            for frame in (1, 9):
                w.show_frame(frame, update_panels=False, frame_override=image)
                origin, axes, _ = w.canvas.metric_axes_for_view()
                origins.append(origin)
                view, clip, bounds, _ = w.canvas.metric_overlay_view()
                vertical = axes[-1]
                np.testing.assert_allclose(vertical, (origin[0], bounds.top(), origin[0], bounds.bottom()))
                if not expanded:
                    self.assertEqual(len(axes), 2)
                    self.assertLess(vertical[1], 0)
                    self.assertGreater(vertical[3], 100)
                    self.assertLess(view.map(QPointF(*origin)).y(), w.canvas._draw_rect.top())
                    self.assertGreater(clip.height(), w.canvas._draw_rect.height())
                    plane = w.canvas.metric_plane
                    grid = w.canvas._metric_grid_cache.path(plane, bounds, plane['transform'])
                    self.assertLessEqual(grid.boundingRect().top(), bounds.top())
                    self.assertGreaterEqual(grid.boundingRect().bottom(), bounds.bottom())
            if expanded:
                np.testing.assert_allclose(origins[0], origins[1])
            else:
                np.testing.assert_allclose(np.subtract(origins[1], origins[0]), (30., 10.))

    def test_start_and_end_set_or_clear_only_the_named_boundary(self):
        for title, field in (('Start', 'start_frame'), ('End', 'end_frame')):
            w = self.select_marker('analysis_' + field)
            with patch.object(w, 'confirm_and_apply') as apply:
                self.answer_marker_dialog('Yes')
                w.set_selected_marker()
                w.session.add_command(EditCommand('set_window', {field: 1}))
                self.answer_marker_dialog('Clear')
                w.edit_marker_text('analysis_' + field)
            command, clear = [call.args[0] for call in apply.call_args_list]
            self.assertEqual(command.params, {field: w.current_frame})
            self.assertEqual(clear.params, {field: None})
            self.assertNotIn('End' if title == 'Start' else 'Start', w.session.preview_command(command))
            self.assertEqual(w.boutlist_fields_for_command(clear), {'analysis_' + field: None})

    def test_marker_styles_and_types_saved_using_the_existing_metadata_command(self):
        from ui.marker_types import MarkerStyleDialog, MarkerTypesDialog

        w = self.select_marker('captor_id_at_capture')
        style = MarkerStyleDialog('box_id', {}, w)
        style.fields['color'].setText('#c43589')
        style.fields['width'].setText('4')
        style.accept()
        self.assertEqual(style.style_values, dict(color='#c43589', width=4.0))
        types = MarkerTypesDialog(w)
        index = types.table.fields.index('style')
        row = w._marker_columns.index('captor_id_at_capture')
        types.table.item(row, index).setData(Qt.ItemDataRole.UserRole, style.style_values)
        types.accept()
        self.assertIn('marker_types/captor_id_at_capture/style', w.settings.allKeys())
        definition = next(row for row in w.visible_markers() if row['key'] == 'captor_id_at_capture')
        w.apply_marker_value(definition, 1)
        self.assertEqual(w.current_overlay_style(playing=False).box_styles, {1: ((196,53,137),4.0)})

    def test_custom_boutlist_marker_sync_uses_mapping_and_only_existing_columns(self):
        w = self.w
        w.marker_types.extend([
            dict(key='entry', enabled=True, name='Entry', kind='coordinate', style={}),
            dict(key='missing', enabled=True, name='Missing', kind='text', style={}),
        ])
        w._boutlist_field_mapping.update(entry='door', missing='absent')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'boutlist.csv'
            path.write_text('door,note\n"-5, 70 (Frame=3)",keep\n', encoding='utf-8')
            w.selected_boutlist_path = path
            with (patch('ui.operations.file.get_video_timeline', return_value=None),
                  patch.object(w, 'locate_or_choose_current_boutlist_row', return_value=0),
                  patch('ui.operations.metadata.QMessageBox.information') as missing,
                  patch('ui.operations.metadata.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes),
                  patch.object(w, 'confirm_boutlist_update', return_value=True)):
                w.sync_markers_from_boutlist()
                self.assertEqual(marker_coordinate(w.session, 'entry'), dict(x=-5, y=70, frame=3))
                self.assertIn('absent', missing.call_args.args[-1])
                row = next(row for row in w.marker_types if row['key'] == 'entry')
                w.apply_marker_value(row, HIVE_REFERENCE)
                w.sync_markers_to_boutlist()
            with path.open(encoding='utf-8-sig', newline='') as file:
                saved = next(csv.DictReader(file))
            self.assertEqual(saved, {'door': HIVE_REFERENCE, 'note': 'keep'})

    def test_partial_window_commands_keep_other_boundary_in_incremental_and_replay_paths(self):
        s = self.w.session
        s.analysis_start_frame, s.analysis_end_frame = 2, 10
        s.working_analysis_start_frame, s.working_analysis_end_frame = 2, 10
        s.add_command(EditCommand('set_window', {'start_frame': 4}))
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, 10))
        s.add_command(EditCommand('set_window', {'end_frame': None}))
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, None))
        s.undo()
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, 10))
        s.undo()
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (2, 10))
        s.redo()
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, 10))
        s.redo()
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, None))
        s.rebuild()
        self.assertEqual((s.working_analysis_start_frame, s.working_analysis_end_frame), (4, None))

    def test_clearing_point_commands_requests_boutlist_empty_value_sync(self):
        w = self.w
        for command in (EditCommand('set_window', {'end_frame': None}),
                        EditCommand('set_capture', {'capture_frame': None}),
                        EditCommand('set_hive', {'x': None, 'y': None})):
            with (patch.object(w, 'prepare_for_annotation_edit', return_value=True),
                  patch.object(w, 'after_model_changed'), patch.object(w, 'begin_processing'),
                  patch.object(w, 'end_processing'), patch.object(w, 'prompt_update_boutlist_fields') as sync):
                self.assertTrue(w.confirm_and_apply(command, confirm=False))
            self.assertTrue(sync.call_args.kwargs['include_empty'])
            self.assertTrue(all(value is None for value in sync.call_args.args[0].values()))

    def test_confirmed_boutlist_clear_writes_empty_cell_and_preserves_other_text(self):
        w = self.w
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'boutlist.csv'
            path.write_text('start_custom,end_custom,notes\n0007,0009,unchanged\n', encoding='utf-8')
            w._boutlist_field_mapping = dict(w._boutlist_field_mapping,
                analysis_start_frame='start_custom', analysis_end_frame='end_custom')
            w.selected_boutlist_path = path
            w.selected_boutlist_row_index = 0
            with (patch('ui.operations.file.get_video_timeline', return_value=None),
                  patch.object(w, 'locate_or_choose_current_boutlist_row', return_value=0),
                  patch.object(w, 'confirm_boutlist_update', return_value=True) as question):
                w.prompt_update_boutlist_fields({'analysis_start_frame': None}, reason='Clear Start', include_empty=True)
            question.assert_called_once()
            with path.open(encoding='utf-8-sig', newline='') as file:
                row = next(csv.DictReader(file))
            self.assertEqual(row, {'start_custom': '', 'end_custom': '0009', 'notes': 'unchanged'})
