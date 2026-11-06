import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from unittest.mock import patch
from types import SimpleNamespace
import unittest
from PySide6.QtCore import QPoint,Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication,QLineEdit,QTabWidget,QTableWidget
from app.config import DEFAULT_COMMAND_PANEL_HEIGHT
import test_filter_ui as filter_tests


class PanelStashFollowupTests(unittest.TestCase):
    setUpClass = filter_tests.FilterGuiTests.__dict__['setUpClass']
    setUp = filter_tests.FilterGuiTests.setUp
    condition = filter_tests.FilterGuiTests.condition
    wait_result = filter_tests.FilterGuiTests.wait_result
    apply = filter_tests.FilterGuiTests.apply
    manual = filter_tests.FilterGuiTests.manual

    def stash(self):
        w = self.w
        w.id_edit.setText('1')
        w.range_edit.setText('2-8')
        w.open_operation_stash()
        dialog = w.operation_stash_dialog
        dialog.store('range')
        self.addCleanup(dialog.close)
        return dialog

    def test_stash_restores_missing_target_without_blocking(self):
        dialog=self.stash()
        entry=dialog.selected()
        dialog.table.item(0,1).setText('987654')
        entry['anchors']={}
        with patch('ui.operations.stash.QMessageBox.warning') as warning:
            dialog.restore('Use range')
            self.assertEqual(self.w.id_edit.text(),'987654')
            dialog.destination.setCurrentText('Interpolate')
            dialog.restore('Send')
        warning.assert_not_called()
        self.assertTrue(any(fields['id'].text()=='987654' for fields in self.w.anchor_field_edits.values()))

    def assert_header(self,table,reduced):
        self.assertEqual(getattr(table,'_filter_header_reduced',False),reduced)
        self.assertEqual('rgb(0,175,0)' in table.horizontalHeader().styleSheet(),reduced)

    def test_height_uses_one_setting_and_remains_fixed_with_large_optional_page(self):
        w,tabs = self.w,self.w.command_mode_tabs
        self.assertIsInstance(tabs,QTabWidget)
        self.assertEqual(tabs.minimumHeight(),DEFAULT_COMMAND_PANEL_HEIGHT)
        self.assertEqual(tabs.maximumHeight(),tabs.minimumHeight())
        w.show()
        original = tabs.height()
        w.filter_rows_editor.tree.setMinimumHeight(800)
        for height in (720,1000):
            w.resize(1250,height)
            for index in range(tabs.count()):
                tabs.setCurrentIndex(index)
                self.app.processEvents()
                self.assertEqual(tabs.height(),original)
        panel = w.tracking_controller.panel
        tabs.setCurrentWidget(panel)
        panel.subtabs.setCurrentIndex(2)
        self.app.processEvents()
        page = panel.subtabs.currentWidget()
        for control in (*panel.weights,panel.background,panel.match_workers):
            bottom = control.mapTo(page,QPoint(0,control.height())).y()
            self.assertLessEqual(bottom,page.height())

    def test_matching_all_records_or_pending_query_does_not_color_headers(self):
        w = self.w
        self.apply()
        w.update_frame_table()
        w.update_ids_table()
        w.update_track_table()
        for table in (w.frame_table,w.track_table,*w.ids_tables.values()):
            self.assert_header(table,False)
        w.filter_controller.result = None
        w.update_frame_table()
        self.assert_header(w.frame_table,False)

    def test_reduction_colors_only_affected_tables_and_clear_restores_style(self):
        w = self.w
        w.session.base_df.loc[w.session.base_df.track_id.eq(2),'class'] = 'hornet'
        w.session.rebuild()
        self.condition('custom_note','not equals','bad')
        self.apply()
        w.update_frame_table()
        w.update_ids_table()
        self.assert_header(w.frame_table,True)
        self.assert_header(w.ids_tables['bee'],True)
        self.assert_header(w.ids_tables['hornet'],False)
        w.active_track_id = 2
        w.update_track_table()
        self.assert_header(w.track_table,False)
        w.active_track_id = 1
        w.update_track_table()
        self.assert_header(w.track_table,True)
        w.current_frame = 5
        w.update_frame_table()
        self.assert_header(w.frame_table,False)
        w.clear_filter_query()
        w.update_ids_table()
        w.update_track_table()
        self.assert_header(w.ids_tables['bee'],False)
        self.assert_header(w.track_table,False)

    def test_manual_current_and_selected_headers_use_their_own_projection(self):
        w = self.w
        self.manual()
        self.condition('custom_note','not equals','bad')
        self.apply()
        w.update_manual_frame_table()
        self.assert_header(w.manual_frame_table,True)
        w.active_track_id = None
        w.active_manual_track_name = 'M1'
        w.selected_manual_keys = w.manual_keys_for_names({'M1'})
        w.update_track_table()
        self.assert_header(w.track_table,True)
        w.current_frame = 3
        w.update_manual_frame_table()
        self.assert_header(w.manual_frame_table,False)

    def test_draft_id_and_range_are_editable_and_clear_stale_geometry(self):
        dialog = self.stash()
        entry = dialog.selected()
        self.assertTrue(entry['anchors'])
        for column in (1,2):
            self.assertTrue(dialog.table.item(0,column).flags() & Qt.ItemFlag.ItemIsEditable)
        dialog.table.item(0,1).setText('2')
        self.assertEqual(entry['auto_ids'],[2])
        self.assertFalse(entry['anchors'])
        timeline = SimpleNamespace(reference=lambda frame:('picture',frame))
        with patch('ui.operations.stash.get_video_timeline',return_value=timeline):
            dialog.table.item(0,2).setText('8-4, 10')
        self.assertEqual(entry['ranges'],[(4,8),(10,10)])
        self.assertEqual(dialog.table.item(0,2).text(),'4-8, 10')
        self.assertFalse(entry['all_frames'])
        self.assertEqual(self.w._stash_preview_ranges,entry['ranges'])
        self.assertEqual(set(entry['picture_refs']),{4,8,10})

    def test_invalid_draft_range_keeps_previous_value_and_targets_stay_explicit(self):
        dialog = self.stash()
        entry = dialog.selected()
        with patch('ui.operations.stash.QMessageBox.warning') as warning:
            dialog.table.item(0,2).setText('invalid range')
        warning.assert_called_once()
        self.assertEqual(entry['ranges'],[(2,8)])
        self.assertEqual(dialog.table.item(0,2).text(),'2-8')
        dialog.table.item(0,1).setText('Missing manual track')
        self.assertEqual(entry['manual_names'],['Missing manual track'])
        with patch('ui.operations.stash.QMessageBox.warning') as warning:
            dialog.restore('Use range')
        warning.assert_not_called()
        self.assertEqual(self.w.id_edit.text(),'Missing manual track')

    def test_delete_key_removes_draft_but_text_delete_only_edits_text(self):
        dialog = self.stash()
        dialog.table.setFocus()
        self.app.processEvents()
        QTest.keyClick(dialog.table,Qt.Key.Key_Delete)
        self.assertEqual(dialog.table.rowCount(),0)
        self.assertFalse(self.w.session.commands)
        dialog.store('range')
        dialog.table.setFocus()
        dialog.table.editItem(dialog.table.item(0,0))
        self.app.processEvents()
        self.assertEqual(dialog.table.state(),QTableWidget.State.EditingState)
        editor = QApplication.focusWidget()
        self.assertIsInstance(editor,QLineEdit)
        editor.setText('AB')
        editor.setCursorPosition(0)
        QTest.keyClick(editor,Qt.Key.Key_Delete)
        self.assertEqual(editor.text(),'B')
        self.assertEqual(dialog.table.rowCount(),1)
        QTest.keyClick(editor,Qt.Key.Key_Escape)

    def test_send_additional_tools_restores_parameters_without_executing(self):
        w,dialog = self.w,self.stash()
        dialog.table.item(0,1).setText('2,1')
        expected = {'Delete','Merge ID','Change position','Change class','Change ID','Choose range'}
        self.assertTrue(expected <= {dialog.destination.itemText(i) for i in range(dialog.destination.count())})
        for destination in sorted(expected):
            w.range_edit.setText('50-60')
            dialog.destination.setCurrentText(destination)
            dialog.restore('Send')
            self.assertEqual(w.range_edit.text(),'2-8')
            self.assertEqual(w.id_edit.text(),'2,1')
            self.assertFalse(w.session.commands)
        dialog.destination.setCurrentText('Merge ID')
        dialog.restore('Send')
        self.assertEqual(w.merge_target_edit.text(),'2')
        self.assertEqual(w.merge_source_edit.text(),'1')
        self.assertFalse(w.choose_range_btn.isChecked())

    def test_merge_fields_are_kept_when_stored_from_merge_inputs(self):
        w = self.w
        w.id_edit.setText('1')
        w.range_edit.setText('2-8')
        w.edit_tabs.setCurrentWidget(w.id_tab_widget)
        w.merge_target_edit.setText('2')
        w.merge_source_edit.setText('1')
        w.open_operation_stash()
        dialog = w.operation_stash_dialog
        self.addCleanup(dialog.close)
        w.remember_stash_source(None,w.merge_source_edit)
        dialog.store('focus')
        w.merge_target_edit.setText('1')
        w.merge_source_edit.setText('2')
        dialog.destination.setCurrentText('Merge ID')
        dialog.restore('Send')
        self.assertEqual(w.merge_target_edit.text(),'2')
        self.assertEqual(w.merge_source_edit.text(),'1')
        self.assertFalse(w.session.commands)

    def test_focused_input_stores_related_partial_group_and_append_keeps_ranges(self):
        w,dialog=self.w,self.stash()
        w.anchor_field_edits['a']['frame'].setText('3')
        w.anchor_field_edits['a']['id'].setText('1')
        w.anchor_field_edits['a']['x'].setText('42')
        w.anchor_field_edits['b']['frame'].clear()
        w.range_edit.setText('unfinished range')
        w.remember_stash_source(None,w.anchor_field_edits['a']['x'])
        dialog.store('focus')
        entry=dialog.selected()
        self.assertEqual(entry['anchors']['a']['x'],'42')
        self.assertEqual(entry['anchors']['b']['frame'],'')
        self.assertEqual(entry['ranges'],[(3,3)])
        w.range_edit.setText('8-10');w.id_edit.setText('2')
        w.remember_stash_source(None,w.range_edit)
        dialog.store('focus',append=True)
        self.assertEqual(entry['ranges'],[(3,3),(8,10)])
        self.assertEqual(entry['auto_ids'],[1,2])
        dialog.destination.setCurrentText('Interpolate');dialog.restore('Send')
        self.assertEqual(w.anchor_field_edits['a']['frame'].text(),'3')
        self.assertEqual(w.anchor_field_edits['b']['frame'].text(),'10')
        self.assertFalse(w.session.commands)

    def test_close_clears_document_projections_but_preserves_parameters(self):
        w,dialog=self.w,self.stash()
        w.session.set_video_info('close.mp4',fps=25,total_frames=100,width=200,height=100)
        w.camera_motion_keyframes={1:[(10,20)]}
        w.session.working_info_events=[dict(type='bee_slip',start=1,end=5)]
        w.merge_target_edit.setText('1');w.merge_source_edit.setText('2')
        w.anchor_field_edits['a']['frame'].setText('3')
        w.swap_field_edits['begin']['a'].setText('1')
        w.tracking_controller.panel.track_id.setText('1')
        w.tracking_controller.template_bank[('track',1)]=('old',None,None,None,None)
        w.trajectory_panel.whole_curve.setChecked(True)
        w.trajectory_panel.whole_curve.radius=200
        weights=[field.value() for field in w.tracking_controller.panel.weights]
        w.update_frame_table();w.update_ids_table();w.update_info_events_table()
        with patch.object(w,'confirm_save_if_dirty',return_value=True):
            w.close_current_bout()
        self.assertIsNone(w.session.video_path)
        for field in (w.id_edit,w.range_edit,w.merge_target_edit,w.merge_source_edit,
                      w.tracking_controller.panel.track_id,w.anchor_field_edits['a']['frame'],
                      w.swap_field_edits['begin']['a']):
            self.assertEqual(field.text(),'')
        for table in (w.frame_table,w.track_table,*w.ids_tables.values()):
            with self.subTest(table=table):
                self.assertEqual(table.rowCount(),0)
        self.assertEqual(w.info_events_table.columnCount(),0)
        self.assertFalse(w.camera_motion_keyframes)
        self.assertFalse(w.tracking_controller.template_bank)
        self.assertFalse(w.canvas.overlay_items)
        self.assertFalse(w.canvas.overlay_video_info)
        self.assertFalse(w.trajectory_panel.whole_curve.isChecked())
        self.assertEqual(w.trajectory_panel.whole_curve.radius,200)
        self.assertEqual([field.value() for field in w.tracking_controller.panel.weights],weights)
        self.assertFalse(w.slider.extra_bands)


if __name__ == '__main__':
    unittest.main()
