import json
import time
from types import SimpleNamespace
import unittest
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from core.annotation_filter import apply_filter
from core.operation_stash import OperationStash
from ui.operations.filter import FilterValueCombo
from ui.tables import sort_table_rows
import test_filter_ui as filter_fixtures
import test_stash_and_trail_tools as stash_fixtures


class FilterRevisionTests(unittest.TestCase):
    setUpClass = filter_fixtures.FilterGuiTests.__dict__['setUpClass']
    setUp = filter_fixtures.FilterGuiTests.setUp
    condition = filter_fixtures.FilterGuiTests.condition
    wait_result = filter_fixtures.FilterGuiTests.wait_result
    apply = filter_fixtures.FilterGuiTests.apply

    def test_blank_numeric_and_empty_any_subgroup_do_not_hide_records(self):
        self.condition('frame','equals','')
        records,_ = self.w.filter_controller.query_records()
        empty_group = dict(mode='any',conditions=[dict(field='frame',operator='equals',value='')])
        query = dict(rows=dict(mode='any',conditions=[empty_group,
            dict(field='source',operator='equals',value='drop_interp')]))
        result = apply_filter(records,query,fps=25)
        self.assertEqual(len(result.records),2)
        self.assertEqual(len(self.apply().records),len(records))
        self.assertNotIn('Filter error',self.w.filter_status.text())

    def test_invalid_query_shows_original_table_and_disables_exact_edit_scope(self):
        w = self.w
        item = self.condition('frame','equals','bad number')
        w.apply_filter_query()
        end = time.monotonic()+3
        while 'Filter error' not in w.filter_status.text() and time.monotonic()<end:
            self.app.processEvents()
            QTest.qWait(5)
        self.assertIn('numeric value',w.filter_status.text())
        w.update_frame_table()
        self.assertEqual(w.frame_table.rowCount(),3)
        self.assertFalse(w.filter_use_btn.isEnabled())
        self.assertFalse(getattr(w.frame_table,'_filter_header_reduced',False))
        w.filter_rows_editor.tree.setCurrentItem(item)
        w.filter_rows_editor.remove()
        self.assertEqual(len(self.wait_result().records),21)
        self.assertNotIn('Filter error',w.filter_status.text())

    def test_disabled_old_second_bound_does_not_activate_an_empty_condition(self):
        item = self.condition('frame','between','','99')
        item.operator.setCurrentText('equals')
        self.assertFalse(item.value2.isEnabled())
        self.assertEqual(len(self.apply().records),21)
        self.assertNotIn('Filter error',self.w.filter_status.text())

    def test_value_is_editable_and_popup_preserves_custom_text_and_lists_unique_values(self):
        item = self.condition('source','equals','custom input')
        self.assertIsInstance(item.value,FilterValueCombo)
        self.assertTrue(item.value.isEditable())
        item.value.showPopup()
        self.assertEqual(item.value.text(),'custom input')
        self.assertEqual({item.value.itemText(i) for i in range(item.value.count())},{'detected','drop_interp'})
        item.value.hidePopup()
        item.value.setCurrentIndex(item.value.findText('drop_interp'))
        self.assertEqual(len(self.apply().records),2)

    def test_field_popup_is_wider_than_its_cell_for_long_field_names(self):
        w = self.w
        field = 'a_long_custom_field_name_that_needs_the_popup_to_be_wider'
        w.session.working_df[field] = 'value'
        w.refresh_filter_fields()
        item = self.condition(field,'equals','value')
        w.show()
        self.app.processEvents()
        item.field.showPopup()
        self.assertGreaterEqual(item.field.view().minimumWidth(),item.field.fontMetrics().horizontalAdvance(field)+36)
        item.field.hidePopup()

    def test_id_frame_count_suggestions_are_available_before_first_query(self):
        item = self.condition('@frames','>=','',ids=True)
        item.value.showPopup()
        self.assertEqual({item.value.itemText(i) for i in range(item.value.count())},{'10'})
        item.value.hidePopup()

    def test_find_selects_matching_visible_row_and_preserves_filter(self):
        w = self.w
        self.condition('source','equals','drop_interp')
        self.apply()
        w.tabs.setCurrentWidget(w.current_frame_splitter)
        w.update_frame_table()
        w.filter_find_edit.setText('drop_interp')
        w.filter_find_btn.click()
        self.assertEqual(w.selected_track_ids,{1})
        self.assertTrue(w.frame_table.selectionModel().selectedRows())
        self.assertTrue(w.filter_enable.isChecked())
        self.assertIn('Found row',w.statusBar().currentMessage())
        self.assertEqual(w.session.commands,[])

    def test_ids_find_cycles_across_matching_summary_rows(self):
        w = self.w
        w.filter_rules_tabs.setCurrentWidget(w.filter_ids_editor)
        w.filter_find_edit.setText('bee')
        w.filter_find_btn.click()
        first = w.active_track_id
        w.filter_find_btn.click()
        second = w.active_track_id
        self.assertNotEqual(first,second)
        w.filter_find_btn.click()
        self.assertEqual(w.active_track_id,first)

    def test_find_corner_fits_the_operation_panel(self):
        w = self.w
        w.command_mode_tabs.setCurrentWidget(w.filter_tab_widget)
        w.resize(1250,720)
        w.show()
        self.app.processEvents()
        for control in (w.filter_find_edit,w.filter_find_btn):
            right = control.mapTo(w.command_mode_tabs,QPoint(control.width(),0)).x()
            self.assertLessEqual(right,w.command_mode_tabs.width())
        self.assertGreaterEqual(w.filter_find_btn.width(),w.filter_find_btn.fontMetrics().horizontalAdvance('Find'))


class StashRevisionTests(unittest.TestCase):
    setUpClass = stash_fixtures.StashTrailGuiTests.__dict__['setUpClass']
    setUp = stash_fixtures.StashTrailGuiTests.setUp

    def dialog(self):
        self.w.open_operation_stash()
        dialog = self.w.operation_stash_dialog
        self.addCleanup(dialog.close)
        return dialog

    def test_new_connect_and_add_point_keep_editing_one_target(self):
        w,dialog = self.w,self.dialog()
        dialog.point_buttons[0].click()
        entry = dialog.selected()
        self.assertEqual(entry['ranges'],[(5,5)])
        w.current_frame = 8
        w.id_edit.setText('2')
        dialog.point_buttons[1].click()
        self.assertEqual(entry['ranges'],[(5,8)])
        self.assertEqual(entry['auto_ids'],[1])
        w.current_frame = 20
        dialog.point_buttons[2].click()
        self.assertEqual(entry['ranges'],[(5,8),(20,20)])
        w.current_frame = 23
        dialog.point_buttons[1].click()
        self.assertEqual(entry['ranges'],[(5,8),(20,23)])
        self.assertEqual(len(dialog.entries()),1)
        self.assertEqual(dialog.selected()['key'],entry['key'])
        self.assertEqual(w._stash_preview_ranges,entry['ranges'])
        self.assertEqual(w.session.commands,[])

    def test_point_recording_in_unannotated_frame_and_backwards_connection(self):
        w,dialog = self.w,self.dialog()
        w.current_frame = 40
        dialog.point_buttons[0].click()
        w.current_frame = 30
        dialog.point_buttons[1].click()
        self.assertEqual(dialog.selected()['ranges'],[(30,40)])
        self.assertEqual(dialog.selected()['last_frame'],30)
        dialog.locate_row(0)
        self.assertEqual(w.current_frame,30)

    def test_mouse_click_on_left_locator_seeks_to_the_draft(self):
        w,dialog = self.w,self.dialog()
        dialog.store('point')
        w.current_frame = 40
        self.app.processEvents()
        header = dialog.table.verticalHeader()
        point = QPoint(header.viewport().width()//2,header.sectionViewportPosition(0)+header.sectionSize(0)//2)
        QTest.mouseClick(header.viewport(),Qt.MouseButton.LeftButton,pos=point)
        self.assertEqual(w.current_frame,5)
        self.assertEqual(dialog.selected()['ranges'],[(5,5)])

    def test_store_source_replaces_selected_record_and_keeps_custom_name(self):
        w,dialog = self.w,self.dialog()
        dialog.store('point')
        key = dialog.selected()['key']
        dialog.table.item(0,0).setText('Review this gap')
        w.range_edit.setText('11-15')
        dialog.store_btn.click()
        self.assertEqual(len(dialog.entries()),1)
        self.assertEqual(dialog.selected()['key'],key)
        self.assertEqual(dialog.selected()['name'],'Review this gap')
        self.assertEqual(dialog.selected()['ranges'],[(11,15)])
        self.assertFalse(dialog.selected()['auto_name'])

    def test_sorting_does_not_redirect_edits_or_connect_to_another_record(self):
        w,dialog = self.w,self.dialog()
        dialog.store('point')
        first = dialog.selected()
        w.current_frame = 8
        dialog.store('point')
        second = dialog.selected()
        sort_table_rows(dialog.table,2,Qt.SortOrder.DescendingOrder)
        dialog.table.setCurrentCell(0,0)
        self.assertEqual(dialog.selected()['key'],second['key'])
        dialog.table.item(0,1).setText('2')
        w.current_frame = 10
        dialog.record_point(True)
        self.assertEqual(second['ranges'],[(8,10)])
        self.assertEqual(second['auto_ids'],[2])
        self.assertEqual(first['ranges'],[(5,5)])

    def test_yellow_selection_and_column_widths_roundtrip_through_ini(self):
        w,dialog = self.w,self.dialog()
        self.assertIn('rgb(255, 230, 0)',dialog.table.styleSheet())
        for column,width in enumerate((80,170,210)):
            dialog.table.setColumnWidth(column,width)
        expected=[dialog.table.columnWidth(column) for column in range(dialog.table.columnCount())]
        dialog.hide()
        self.assertEqual(json.loads(w.settings.value('tables/operation_stash/column_widths')),expected)
        dialog.table.setColumnWidth(0,90)
        w._pending_table_widths.pop('operation_stash',None)
        w.restore_table_column_widths(dialog.table)
        self.assertEqual(dialog.table.columnWidth(0),80)

    def test_last_point_picture_reference_is_reconciled_before_next_connection(self):
        stash = OperationStash()
        timeline = SimpleNamespace(reference=lambda frame:frame)
        entry = stash.add('v.mp4',dict(name='1 · 5',id_text='1',range_text='5',ranges=[(5,5)],last_frame=5),timeline)
        stash.record_point(entry,9,connect=True,timeline=timeline)
        stash.record_point(entry,7,timeline=timeline)
        self.assertIn(7,entry['picture_refs'])
        stash.reconcile('v.mp4',lambda ref:ref+10,100)
        self.assertEqual(entry['ranges'],[(15,19)])
        self.assertEqual(entry['last_frame'],17)
        stash.record_point(entry,12,connect=True)
        self.assertEqual(entry['ranges'],[(12,19)])


if __name__ == '__main__':
    unittest.main()
