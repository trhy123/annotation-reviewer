"""Configurable classes, bounded ID selection, ID renaming and review controls."""
from pathlib import Path
import tempfile
import unittest
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd
from PySide6.QtCore import Qt, QTimer, QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox, QDialog, QPushButton,QWidget,QLabel

from core.class_catalog import load_class_catalog
from core.reviewer_core import AnnotationSession, V5AnnotationSession, EditCommand
from core.annotation_store import load_annotations
import test_settings_roundtrip as settings_fixtures
import test_edit_interaction_followup as fixtures


CUSTOM = '[classes]\n2=ant\n5=wasp\n8=fly\n\n[id_groups]\n1=ant\n2=wasp, fly\n'


class ClassConfigurationTests(unittest.TestCase):
    def test_macos_bundle_gui_and_worker_share_external_settings_and_bundled_class_template(self):
        from core.class_catalog import class_settings_path
        with tempfile.TemporaryDirectory() as folder:
            suite=Path(folder).resolve();bundle=suite/'Reviewer.APP'
            resources=bundle/'Contents/Resources';resources.mkdir(parents=True)
            (bundle/'Contents/Info.plist').write_text('test',encoding='utf-8')
            (resources/'settings.macos.ini').write_text('[classes]\n6=ant\n',encoding='utf-8')
            worker=bundle/'Contents/Helpers/InferenceWorker.app/Contents/MacOS/InferenceWorker'
            worker.parent.mkdir(parents=True);(worker.parent.parent/'Info.plist').write_text('test',encoding='utf-8')
            home=suite/'home';user_ini=home/'Library/Application Support/AnnotationReviewer/settings.ini'
            user_ini.parent.mkdir(parents=True);user_ini.write_text('[classes]\n8=wasp\n',encoding='utf-8')
            for executable in (bundle/'Contents/MacOS/Reviewer',worker):
                with self.subTest(executable=executable),patch.object(sys,'platform','darwin'), \
                        patch.object(sys,'frozen',True,create=True),patch.object(sys,'executable',str(executable)), \
                        patch.object(Path,'home',return_value=home):
                    self.assertEqual(class_settings_path(),user_ini)
                    self.assertEqual(load_class_catalog()[0],{8:'wasp'})
                    sibling=suite/'settings.ini';sibling.write_text(CUSTOM,encoding='utf-8')
                    self.assertEqual(class_settings_path(),sibling)
                    self.assertEqual(load_class_catalog()[0],{2:'ant',5:'wasp',8:'fly'})
                    sibling.unlink()
                    self.assertEqual(load_class_catalog(suite/'missing.ini')[0],{6:'ant'})

    def test_numeric_mapping_group_order_and_multiple_classes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            path.write_text(CUSTOM,encoding='utf-8')
            names,groups = load_class_catalog(path)
        self.assertEqual(names,{2:'ant',5:'wasp',8:'fly'})
        self.assertEqual(groups,(('ant',('ant',)),('group_2',('wasp','fly'))))

    def test_qsettings_roundtrip_preserves_group_lists(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            values = QSettings(str(path),QSettings.IniFormat)
            for key,value in (('classes/0','目标一'),('classes/4','target two'),
                              ('id_groups/1',['目标一','target two'])):
                values.setValue(key,value)
            values.sync()
            self.assertEqual(load_class_catalog(path),({0:'目标一',4:'target two'},(('group_1',('目标一','target two')),)))

    def test_invalid_or_repeated_classes_do_not_silently_change_groups(self):
        for value in ('[classes]\n0=ant\n1=ant\n',
                      '[classes]\n-1=ant\n',
                      CUSTOM+'3=ant\n',
                      CUSTOM.replace('wasp, fly','unknown')):
            with self.subTest(value=value),tempfile.TemporaryDirectory() as folder:
                path = Path(folder)/'settings.ini'
                path.write_text(value,encoding='utf-8')
                with self.assertRaises(ValueError):
                    load_class_catalog(path)

    def test_bulk_set_id_has_same_incremental_replay_and_undo_scope(self):
        data = pd.DataFrame([dict(frame=f,track_id=tid,x=f,y=20,w=5,h=6,**{'class':'bee'})
                             for tid in (1,2,3) for f in (1,2,3)])
        command = EditCommand('set_id',dict(track_ids=[1,2],new_id=9,ranges=[(2,3)]))
        sessions = [AnnotationSession(),V5AnnotationSession()]
        for session in sessions:
            session.base_df = data.copy()
            session.rebuild()
            session.add_command(command)
        pd.testing.assert_frame_equal(sessions[0].working_df.set_index('_review_uid').sort_index(),
                                      sessions[1].working_df.set_index('_review_uid').sort_index())
        session = sessions[1]
        self.assertEqual(session.working_df.groupby('track_id').size().to_dict(),{1:1,2:1,3:3,9:4})
        session.undo()
        self.assertEqual(set(session.working_df.track_id),{1,2,3})
        session.redo()
        self.assertEqual(len(session.track_rows(9)),4)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'renamed.sqlite'
            session.save_edited_as(path)
            self.assertEqual(load_annotations(path)[0].groupby('track_id').size().to_dict(),{1:1,2:1,3:3,9:4})

    def test_engine_uses_configured_model_ids_instead_of_zero_and_one(self):
        from inference.inference_engine import BeeBehaviorAnalyzer
        analyzer = BeeBehaviorAnalyzer('',{},load_model=False,class_names={4:'hornet',7:'bee',10:'fish'})
        self.assertEqual((analyzer.bee_class_id,analyzer.hornet_class_id),(7,4))
        self.assertEqual([analyzer._class_label(i) for i in (4,7,10,99)],['hornet','bee','fish','99'])

    def test_roi_assist_uses_the_same_configured_mapping(self):
        from tracking.yolo_roi import refine_roi
        from test_tracking_yolo import fake_model
        model = fake_model([[20,20,30,30]],[0],[.9])
        box = dict(x=50,y=50,w=10,h=10)
        result = refine_roi(model,np.zeros((100,100,3),np.uint8),box,'drone',
                            device='cpu',class_names={'0':'drone'})
        self.assertEqual(model.predict.call_args.kwargs['classes'],[0])
        self.assertIsNotNone(result)


class ClassSelectionReviewTests(unittest.TestCase):
    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def test_class_editor_applies_mapping_and_rebuilds_shared_controls(self):
        from PySide6.QtWidgets import QTableWidgetItem, QMessageBox
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini';path.write_text(CUSTOM,encoding='utf-8')
            with settings_fixtures.SettingsRoundtripTests.window(self,path) as w:
                editor=w.class_catalog_editor
                self.assertEqual(editor.table.rowCount(),4)
                self.assertEqual(editor.table.item(1,1).text(),'wasp')
                editor.edit.click();editor.add.click()
                from PySide6.QtGui import QColor
                self.assertEqual(editor.table.cellWidget(3,1).property('classColor'),'#ffffff')
                with patch('ui.class_catalog.QColorDialog.getColor', return_value=QColor('#3456ab')):
                    editor.table.cellWidget(3,1).click()
                column=editor.table.columnCount()-1
                editor.table.setItem(0,column,QTableWidgetItem('11'))
                editor.table.setItem(1,column,QTableWidgetItem('gnat'))
                editor.edit.click()
                self.assertEqual(load_class_catalog(path)[0],{2:'ant',5:'wasp',8:'fly',11:'gnat'})
                self.assertEqual(w.id_class_groups[1][1],('wasp','fly'))
                self.assertEqual(w.settings.value('class_colors/wasp'),'#3456ab')
                self.assertEqual(w.current_overlay_style(playing=True).class_colors['wasp'],(52,86,171))
                self.assertIn('gnat',w.ids_tables)
                for combo in (w.class_combo,w.tracking_controller.panel.class_name):
                    self.assertEqual([combo.itemText(i) for i in range(combo.count())],['ant','wasp','fly','gnat'])
                editor.edit.click();editor.table.item(0,1).setText('2')
                with patch('ui.class_catalog.QMessageBox.warning') as invalid:editor.edit.click()
                invalid.assert_called_once();self.assertTrue(editor.edit.isChecked())
                self.assertEqual(load_class_catalog(path)[0],{2:'ant',5:'wasp',8:'fly',11:'gnat'})

    def test_csv_and_sqlite_classes_are_checked_once_after_reading(self):
        from core.annotation_store import ResultStore
        from PySide6.QtWidgets import QMessageBox
        for suffix,answer in (('.csv',QMessageBox.Yes),('.sqlite',QMessageBox.No)):
            with self.subTest(suffix=suffix),tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'settings.ini';path.write_text(CUSTOM,encoding='utf-8')
                source=Path(folder)/('data'+suffix)
                rows=pd.DataFrame([dict(frame=1,track_id=1,x=10,y=12,w=5,h=6,detected=1,confidence=.9,**{'class':'gnat'})])
                if suffix=='.csv':rows.to_csv(source,index=False)
                else:
                    with ResultStore(source) as store:store.save(rows)
                with settings_fixtures.SettingsRoundtripTests.window(self,path) as w:
                    with patch('ui.reviewer_controls.review_question',return_value=answer) as asked, \
                            patch('ui.operations.file.QMessageBox.critical') as failed:
                        w.load_annotation(source,metadata_override={},auto_open_video=False)
                    failed.assert_not_called();asked.assert_called_once()
                    self.assertEqual(list(w.session.working_df['class']),['gnat'])
                    self.assertEqual('gnat' in w.class_names,answer==QMessageBox.Yes)
                    if answer==QMessageBox.Yes:
                        with patch('ui.reviewer_controls.review_question') as asked:
                            w.load_annotation(source,metadata_override={},auto_open_video=False)
                        asked.assert_not_called()

    def ids(self,count=30):
        w = self.w
        w.session.base_df = pd.DataFrame([dict(frame=5,track_id=i,x=i,y=30,w=5,h=5,
             **{'class':'bee' if i%2 else 'hornet'}) for i in range(1,count+1)])
        w.session.rebuild()
        w.update_ids_table()
        return w.ids_tables['bee']

    def test_configured_capitalization_does_not_create_extra_class_options(self):
        w = self.w
        w.class_combo.clear()
        w.class_combo.addItems(['Bee', 'Hornet'])
        w.set_class_combo_value('bee')
        self.assertEqual(w.class_combo.currentText(), 'Bee')
        self.assertEqual(w.class_combo.count(), 2)
        w.session.working_df.loc[w.session.working_df.track_id.eq(1), 'class'] = 'BEE'
        self.assertEqual(w.class_combo_value_for_selection(), 'bee')

    def test_custom_groups_drive_tables_and_class_choices(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            path.write_text(CUSTOM,encoding='utf-8')
            with settings_fixtures.SettingsRoundtripTests.window(self,path) as w:
                self.assertEqual([w.class_combo.itemText(i) for i in range(w.class_combo.count())],['ant','wasp','fly'])
                w.session.base_df = pd.DataFrame([dict(frame=1,track_id=i,x=10,y=20,w=5,h=5,**{'class':name})
                    for i,name in enumerate(('ant','wasp','fly','unknown'),1)])
                w.session.rebuild()
                w.update_ids_table()
                self.assertEqual(list(w.ids_tables),['ant','group_2','other'])
                self.assertEqual([table.rowCount() for table in w.ids_tables.values()],[1,2,1])
                self.assertFalse(w.ids_other_group.isHidden())
                self.assertEqual(w.tracking_controller.panel.class_name.itemText(0),'ant')
                self.assertEqual(w.browse_history.window,w)

    def test_ctrl_and_shift_additions_seek_to_the_clicked_identity(self):
        w = self.w
        w.session.base_df = pd.DataFrame([dict(frame=frame,track_id=i,x=20,y=30,w=5,h=5,**{'class':'bee'})
                                         for i,frame in ((1,1),(2,15),(3,30))])
        w.session.rebuild()
        w.tabs.setCurrentWidget(w.ids_table_widget)
        w.show()
        self.app.processEvents()
        w.update_ids_table()
        table = w.ids_tables['bee']
        def click(row,mods=Qt.NoModifier):
            pos = table.visualItemRect(table.item(row,0)).center()
            with patch.object(w,'sync_video_to_frame') as seek:
                QTest.mouseClick(table.viewport(),Qt.LeftButton,mods,pos)
            return seek
        click(0).assert_called_with(1,update_panels=True)
        click(1,Qt.ControlModifier).assert_called_with(15,update_panels=True)
        self.assertEqual(w.selected_track_ids,{1,2})
        click(2,Qt.ShiftModifier).assert_called_with(30,update_panels=True)
        self.assertEqual(w.selected_track_ids,{1,2,3})

    def test_ctrl_a_only_selects_one_section(self):
        table = self.ids()
        w = self.w
        w.select_all_table(table)
        self.assertEqual(w.selected_track_ids,set(range(1,31,2)))
        self.assertEqual(w.ids_tables['hornet'].selectionModel().selectedRows(),[])

    def test_pending_selection_is_chunked_and_can_be_cancelled_without_editing(self):
        table = self.ids(2400)
        w = self.w
        w.selected_track_ids = {1}
        w.select_all_table(table)
        self.assertIsNotNone(w._ids_selection_task)
        self.assertEqual(w.selected_track_ids,{1})
        w.continue_ids_selection()
        self.assertEqual(w._ids_selection_task['done'],512)
        self.assertEqual(w.selected_track_ids,{1})
        w.keyPressEvent(type('Key',(),{'key':lambda _:Qt.Key_Escape,'modifiers':lambda _:Qt.NoModifier})())
        self.assertIsNone(w._ids_selection_task)
        self.assertEqual(w.selected_track_ids,{1})
        self.assertEqual([i.row() for i in table.selectionModel().selectedRows()],[0])
        self.assertEqual(w.session.commands,[])

    def test_completed_bulk_selection_and_later_selection_supersedes_pending(self):
        table = self.ids(2400)
        w = self.w
        w.select_all_table(table)
        while w._ids_selection_task is not None:
            w.continue_ids_selection()
        self.assertEqual(w.selected_track_ids,set(range(1,2401,2)))
        w.select_all_table(table)
        w._table_updating = True
        try:
            w.select_table_rows(table,[2])
        finally:
            w._table_updating = False
        w.ids_table_selection_changed(table)
        self.assertIsNone(w._ids_selection_task)
        self.assertEqual(w.selected_track_ids,{5})

    def test_escape_key_cancels_pending_selection_without_cancelling_tracking(self):
        table = self.ids(2400)
        w = self.w
        w.show()
        self.app.processEvents()
        w.selected_track_ids = {1}
        w._ids_selection_timer.setInterval(100)
        w.select_all_table(table)
        with patch.object(w.tracking_controller,'cancel') as cancel:
            QTest.keyClick(table,Qt.Key_Escape)
        self.assertIsNone(w._ids_selection_task)
        self.assertEqual(w.selected_track_ids,{1})
        cancel.assert_not_called()

    def test_view_change_invalidates_a_partially_collected_selection(self):
        table = self.ids(2400)
        w = self.w
        w.selected_track_ids = {1}
        w.select_all_table(table)
        w.continue_ids_selection()
        w._filter_revision += 1
        w.continue_ids_selection()
        self.assertIsNone(w._ids_selection_task)
        self.assertEqual(w.selected_track_ids,{1})

    def test_id_membership_is_read_once_instead_of_once_per_selected_identity(self):
        self.ids(2400)
        w = self.w
        w.id_edit.setText('1-2400')
        with patch.object(w,'all_track_ids',wraps=w.all_track_ids) as known:
            self.assertEqual(w.selected_or_field_ids(),set(range(1,2401)))
        self.assertEqual(known.call_count,1)

    def test_multiple_display_is_not_added_to_the_class_dropdown(self):
        self.ids(30)
        w = self.w
        w.selected_track_ids = {1,3}
        self.assertEqual(w.class_combo_value_for_selection(),'bee')
        with patch.object(pd.DataFrame,'drop_duplicates',side_effect=AssertionError('rescanned classes')):
            w.selected_track_ids = {1,2}
            self.assertEqual(w.class_combo_value_for_selection(),'multiple')
        w.set_class_combo_value('multiple')
        self.assertEqual(w.class_combo.currentText(),'multiple')
        self.assertEqual([w.class_combo.itemText(i) for i in range(w.class_combo.count())],list(w.class_names))
        self.assertTrue(w.class_combo.lineEdit().isReadOnly())

    def test_change_many_ids_is_one_command_and_only_actual_duplicates_warn(self):
        w = self.w
        w.session.base_df = pd.DataFrame([dict(frame=f,track_id=tid,x=10,y=20,w=5,h=5,**{'class':'bee'})
                                         for tid,f in ((1,1),(2,3),(3,9),(9,7))])
        w.session.rebuild()
        w.id_edit.setText('1,2')
        w.range_edit.setText('1-10')
        w.split_new_id_edit.setText('9')
        with patch.object(w,'ask_confirm_edit',return_value='apply'), \
             patch.object(w,'prepare_for_annotation_edit',return_value=True), \
             patch.object(w,'confirm_and_apply',return_value=True) as apply, \
             patch('ui.operations.edit.QMessageBox.question') as question, \
             patch('ui.operations.edit.QMessageBox.warning') as warning:
            w.command_change_id()
        warning.assert_not_called()
        question.assert_not_called()
        command = apply.call_args.args[0]
        self.assertEqual(command.params['track_ids'],[1,2])
        self.assertEqual(command.params['new_id'],9)
        w.session.add_command(command)
        self.assertEqual(w.session.track_rows(9).frame.tolist(),[1,3,7])
        self.assertEqual(len(w.session.track_rows(3)),1)
        w.session.undo()
        self.assertEqual(set(w.session.working_df.track_id),{1,2,3,9})

    def test_overlapping_sources_warn_even_when_target_is_new(self):
        from core.reviewer_core import EditCommand
        from PySide6.QtWidgets import QMessageBox
        w = self.w
        command = EditCommand('set_id', dict(track_ids=[1, 2], new_id=9, ranges=[(1, 10)]))
        with patch.object(w, 'confirm_merge_overlap', return_value=QMessageBox.StandardButton.Cancel) as question:
            self.assertIsNone(w.resolve_change_id_overlaps(command))
        question.assert_called_once()
        self.assertEqual(question.call_args.args, (1, 2, (1, 10)))

    def test_progress_hover_is_not_limited_by_trail_visibility_or_ranges(self):
        w = self.w
        w.pick_progress_check.setChecked(True)
        w.pick_all_check.setChecked(True)
        w.before_trail_range_edit.setText('2-3')
        w.after_trail_range_edit.setText('2-3')
        w.trail_before_check.setChecked(False)
        w.trail_after_check.setChecked(False)
        w.tracking_input.progress_hover(10)
        self.assertEqual(w.tracking_input.hover_point[1],10)
        self.assertEqual(len(w.tracking_input.pickable_trail_points(visible_only=True)),0)

    def test_review_dialog_has_only_review_items_and_space_confirms(self):
        w = self.w
        path = self.review_boutlist({row['key']: '' for row in w.verification_types})
        w.show()
        self.app.processEvents()
        w.command_mode_tabs.setCurrentWidget(w.tracking_controller.panel)
        errors = []
        class Inspect(QDialog):
            def exec(dialog):
                def inspect():
                    try:
                        fields=[child for child in dialog.findChildren(QWidget) if child.objectName().startswith('review_field_')]
                        self.assertEqual(len(fields),len([row for row in w.verification_types if row['enabled']]))
                        button = next(b for b in dialog.findChildren(QPushButton) if b.text() == 'Confirm review')
                        self.assertIs(dialog.focusWidget(),button)
                        # The offscreen platform does not activate native modal windows.
                        self.app.setActiveWindow(dialog)
                        self.assertTrue(button.hasFocus())
                        dialog.findChild(QWidget, 'review_field_reviewer').setText('WTY')
                        QTest.keyClick(button,Qt.Key_Space)
                    except BaseException as exc:
                        errors.append(exc)
                        dialog.reject()
                QTimer.singleShot(5,dialog,inspect)
                QTimer.singleShot(200,dialog,dialog.reject)
                return super().exec()
        commands = list(w.session.commands)
        dirty = w.session.dirty
        with patch('ui.operations.metadata.QDialog',Inspect), patch.object(w.tracking_controller,'start_auto') as auto:
            w.verify_review_btn.click()
        if errors:
            raise errors[0]
        self.assertEqual(w.read_mapped_boutlist(path).at[0,'reviewer'], 'WTY')
        self.assertEqual(w.session.commands, commands)
        self.assertEqual(w.session.dirty, dirty)
        auto.assert_not_called()
        self.assertEqual(errors,[])

    def review_boutlist(self, values):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'bouts.csv'
        pd.DataFrame([{'trial_id': '001', **values}]).to_csv(path, index=False)
        w = self.w
        w.selected_boutlist_path = path.resolve()
        w.selected_boutlist_row_index = 0
        w.selected_boutlist_row_snapshot = w.read_mapped_boutlist(path).iloc[0].to_dict()
        return path

    def test_review_question_switches_are_preferences_not_project_history(self):
        w = self.w
        points, commands = dict(w.session.working_info_points), list(w.session.commands)
        key=w.verification_types[0]['key']
        w.verify_types_table.item(0,1).setCheckState(Qt.Unchecked)
        self.assertEqual(w.display_settings_values()['verify_types/'+key+'/enabled'], 0)
        self.assertEqual(w.session.working_info_points, points)
        self.assertEqual(w.session.commands, commands)
        w.update_marker_table()
        self.assertEqual(w.verify_types_table.item(0,1).checkState(),Qt.Unchecked)

    def test_disabled_review_questions_are_absent_and_preserve_bout_values(self):
        w = self.w
        REVIEW_VERIFICATION_ITEMS=[(row['key'],row['question']) for row in w.verification_types]
        values={row['key']:'1' if row.get('kind')=='dropdown' else 'preserved' for row in w.verification_types}
        for enabled in (set(),{key for key,_ in REVIEW_VERIFICATION_ITEMS[:2]}):
            with self.subTest(enabled=enabled):
                path = self.review_boutlist(values)
                for row in w.verification_types:
                    row['enabled']=row['key'] in enabled
                count = len(w.session.commands)
                expected = [text for key, text in REVIEW_VERIFICATION_ITEMS if key in enabled]

                class Inspect(QDialog):
                    def exec(dialog):
                        labels=[label.accessibleName() for label in dialog.findChildren(QLabel) if label.accessibleName()]
                        self.assertEqual(labels,expected)
                        for key in enabled:
                            combo=dialog.findChild(QWidget,'review_field_'+key)
                            self.assertEqual(combo.currentData(),'1')
                            combo.setCurrentIndex(combo.findData('0'))
                        return QDialog.DialogCode.Accepted

                with patch('ui.operations.metadata.QDialog', Inspect):
                    self.assertTrue(w.show_review_verification_dialog())
                for key, _ in REVIEW_VERIFICATION_ITEMS:
                    self.assertEqual(w.read_mapped_boutlist(path).at[0,key], '0' if key in enabled else values[key])
                self.assertEqual(len(w.session.commands), count)

    def test_verify_preference_is_scoped_and_persisted(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            settings=QSettings(str(path),QSettings.Format.IniFormat)
            settings.setValue('review/verify_before_save','1')
            settings.setValue('review/ask_verified_capture_pair','1')
            settings.sync()
            with settings_fixtures.SettingsRoundtripTests.window(self,path) as w:
                key=w.verification_types[0]['key']
                w.verify_before_save_check.setChecked(False)
                w.verify_types_table.item(0,1).setCheckState(Qt.Unchecked)
                w.settings_scope_combo.setCurrentText('Playback')
                w.save_display_settings()
                self.assertEqual(str(w.settings.value('review/verify_before_save')),'1')
                self.assertEqual(str(w.settings.value('review/ask_verified_capture_pair')), '1')
                w.settings_scope_combo.setCurrentText('Boutlist fields')
                w.save_display_settings()
            with settings_fixtures.SettingsRoundtripTests.window(self,path) as w:
                self.assertFalse(w.verify_before_save_check.isChecked())
                self.assertEqual(w.verify_types_table.item(next(i for i in range(w.verify_types_table.rowCount()) if w.verify_types_table.item(i,0).text()==key),1).checkState(),Qt.Unchecked)
                self.assertTrue(w.verification_types[1]['enabled'])


if __name__ == '__main__':
    unittest.main()
