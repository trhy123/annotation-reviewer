import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pandas as pd
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGroupBox
import test_settings_roundtrip
from app.config import update_boutlist_cells_preserve_text, canonical_boutlist_value
from core.boutlist_fields import DEFAULT_MAPPING, validate_mapping
from core.reviewer_core import read_boutlist
from ui.operations.metadata import OperationsMetadataMixin


class DisplayBoutlistTests(unittest.TestCase):
    setUpClass = classmethod(test_settings_roundtrip.SettingsRoundtripTests.setUpClass.__func__)
    window = test_settings_roundtrip.SettingsRoundtripTests.window
    def test_label_states_and_group_ownership(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            for preset in ('Uniform speed','Constant acceleration','Ease in/out','Curvature-aware'):
                w.trajectory_panel.redistribute_preset.setCurrentText(preset)
                w.redistribute_preset_changed()
                expected = preset in ('Ease in/out','Curvature-aware')
                self.assertEqual(w.trajectory_panel.endpoints.isEnabled(), expected)
                self.assertEqual(w.trajectory_panel.redistribute_endpoints_label.isEnabled(), expected)
            self.assertEqual(DEFAULT_MAPPING['hive_reference_frame'],'')
            table=w.boutlist_sync_table
            field=lambda key:table.item(next(i for i in range(table.rowCount()) if table.item(i,0).text()==key),2)
            self.assertEqual(field('hive_reference_frame').text(),'')
            self.assertTrue(bool(table.item(field('hive_reference_frame').row(),1).flags() & Qt.ItemIsEnabled))
            self.assertEqual(canonical_boutlist_value('hive_reference_frame','12.0'),12)
            self.assertEqual(OperationsMetadataMixin.essential_metadata_from_mapping(
                {'info_points':{'hive_reference_frame':12}})['hive_reference_frame'],12)
            scale=field('scale_calibration')
            scale.setText('  ')
            self.assertTrue(bool(table.item(scale.row(),1).flags() & Qt.ItemIsEnabled))
            self.assertTrue(bool(scale.flags() & Qt.ItemIsEnabled))
            scale.setText('Scale JSON')
            self.assertTrue(bool(table.item(scale.row(),1).flags() & Qt.ItemIsEnabled))
            self.assertEqual(w.default_boutlist_edit.parentWidget().title(),'Boutlist fields')
            self.assertEqual(w.auto_open_video_check.parentWidget().title(),'Boutlist fields')
            self.assertNotIsInstance(w.save_display_settings_btn.parentWidget(),QGroupBox)
            self.assertEqual(field('bout_id').text(), str(w.settings.value('boutlist_sync/bout_id/column')))

    def test_field_dialogs_save_independently_and_sync_rows_can_be_added_removed_or_reordered(self):
        from core.type_catalog import load_catalog
        from PySide6.QtWidgets import QPushButton
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            with self.window(path) as w:
                table=w.boutlist_sync_table
                self.assertIs(table.parentWidget(),w.sync_fields_dialog)
                self.assertIs(w.verify_types_table.parentWidget(),w.review_fields_dialog)
                self.assertIsNot(w.verify_before_save_check.parentWidget(),w.review_fields_dialog)
                for dialog in (w.sync_fields_dialog,w.review_fields_dialog):
                    self.assertEqual({b.text() for b in dialog.findChildren(QPushButton)},
                                     {'Add','Delete','Up','Down','Save settings'})
                table.add_definition(dict(key='extra_note',enabled=True,column='Extra note'))
                table.move_selected(-1,current_only=True)
                order=[row['key'] for row in table.definitions()]
                question=w.verify_types_table.item(0,2)
                previous=question.text()
                question.setText('Unrelated question draft')
                w.default_boutlist_edit.setText(str(Path(folder)/'unsaved.csv'))
                w.refresh_settings_dirty_state()
                self.assertTrue(w.sync_fields_dialog.save_btn.isEnabled())
                self.assertTrue(w.review_fields_dialog.save_btn.isEnabled())
                w.sync_fields_dialog.save_btn.click()
                self.assertEqual(w._boutlist_field_mapping['extra_note'],'Extra note')
                self.assertEqual(w.verification_types[0]['question'],previous)
                self.assertFalse(w.sync_fields_dialog.save_btn.isEnabled())
                self.assertTrue(w.review_fields_dialog.save_btn.isEnabled())
                self.assertNotEqual(w.settings.value('paths/default_boutlist'),w.default_boutlist_edit.text())
                self.assertEqual([row['key'] for row in load_catalog(w.settings,'boutlist_sync',w.settings)],order)
                row=next(i for i in range(table.rowCount()) if table.item(i,0).text()=='fps')
                table.removeRow(row)
                w.refresh_settings_dirty_state();w.sync_fields_dialog.save_btn.click()
                self.assertEqual(w._boutlist_field_mapping['fps'],'')
                w.session.metadata['extra_note']='From annotation metadata'
                self.assertEqual(w.current_point_boutlist_fields()['extra_note'],'From annotation metadata')
                w.review_fields_dialog.save_btn.click()
                self.assertEqual(w.verification_types[0]['question'],'Unrelated question draft')
            with self.window(path) as w:
                self.assertNotIn('fps',[row['key'] for row in w.boutlist_sync_table.definitions()])
                self.assertEqual(w._boutlist_field_mapping['fps'],'')
                self.assertEqual(w._boutlist_field_mapping['extra_note'],'Extra note')
                self.assertEqual(w.verification_types[0]['question'],'Unrelated question draft')

    def test_field_close_discards_unsaved_edits_and_sync_switch_preserves_inputs(self):
        from PySide6.QtTest import QTest
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            before=Path(w.settings.fileName()).read_bytes()
            for dialog,table in ((w.sync_fields_dialog,w.boutlist_sync_table),(w.review_fields_dialog,w.verify_types_table)):
                original=table.definitions()
                dialog.show();self.app.processEvents()
                table.item(0,2).setText('unsaved change')
                table.add_definition()
                dialog.close();self.app.processEvents()
                self.assertEqual(table.definitions(),original)
                self.assertFalse(dialog.save_btn.isEnabled())
                self.assertEqual(Path(w.settings.fileName()).read_bytes(),before)
            table=w.boutlist_sync_table
            row=next(i for i in range(table.rowCount()) if table.item(i,0).text()=='capture_frame')
            column,tip=table.item(row,2).text(),table.item(row,3).text()
            table.item(row,1).setCheckState(Qt.Unchecked)
            w.save_display_settings(scope='Boutlist sync fields')
            self.assertEqual(w._boutlist_field_mapping['capture_frame'],'')
            self.assertEqual((table.item(row,2).text(),table.item(row,3).text()),(column,tip))
            self.assertEqual(w.settings.value('boutlist_sync/capture_frame/column'),column)
            self.assertEqual(w.settings.value('boutlist_sync/capture_frame/tip'),tip)
            table.item(row,1).setCheckState(Qt.Checked)
            table.item(row,2).setText('')
            with patch('ui.data.display.QMessageBox.warning') as warning:
                w.save_display_settings(scope='Boutlist sync fields')
                warning.assert_called_once()
            w.sync_fields_dialog.done(0)
            self.assertEqual(table.item(row,2).text(),column)
            self.assertEqual(table.item(row,1).checkState(),Qt.Unchecked)

    def test_display_order_spacing_and_theme_controls(self):
        from PySide6.QtWidgets import QGroupBox,QLabel
        from PySide6.QtGui import QPalette
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            with self.window(path) as w:
                tab=w.default_boutlist_edit.parentWidget().parentWidget()
                layout=tab.layout()
                groups=[layout.itemAt(i).widget().title() for i in range(layout.count())
                    if isinstance(layout.itemAt(i).widget(),QGroupBox)]
                subset=['Trajectory picking','Axis','Metric grid','Camera canvas','HUD']
                self.assertEqual(groups[groups.index('Trajectory picking'):groups.index('HUD')+1],subset)
                group=w.default_boutlist_edit.parentWidget()
                grid=group.layout()
                self.assertEqual(grid.getItemPosition(grid.indexOf(w.verify_before_save_check))[0],
                                 grid.getItemPosition(grid.indexOf(w.edit_review_fields_btn))[0])
                self.assertFalse(w.sync_fields_summary.wordWrap())
                self.assertLessEqual(grid.verticalSpacing(),5)
                others=w.theme_combo.parentWidget().layout()
                self.assertLess(others.getItemPosition(others.indexOf(w.class_catalog_editor))[0],
                    next(others.getItemPosition(others.indexOf(label))[0] for label in w.theme_combo.parentWidget().findChildren(QLabel) if label.text()=='UI size:'))
                self.assertEqual(w.theme_combo.currentData(),'system')
                saved=path.read_bytes()
                for mode,dark in (('dark',True),('light',False)):
                    w.theme_combo.setCurrentIndex(w.theme_combo.findData(mode))
                    self.app.processEvents()
                    self.assertEqual(self.app.palette().color(QPalette.Window).lightness()<128,dark)
                self.assertEqual(path.read_bytes(),saved)
                w.save_display_settings(scope='Others')
                self.assertEqual(w.settings.value('ui/theme'),'light')
            with self.window(path) as w:
                self.assertEqual(w.theme_combo.currentData(),'light')
                w.theme_combo.setCurrentIndex(w.theme_combo.findData('system'))

    def test_independent_field_save_ignores_invalid_draft_in_the_other_window(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            sync,review=w.boutlist_sync_table,w.verify_types_table
            question=review.item(0,2)
            question.setText('')
            row=next(i for i in range(sync.rowCount()) if sync.item(i,0).text()=='capture_frame')
            sync.item(row,2).setText('New capture column')
            with patch('ui.data.display.QMessageBox.warning') as warning:
                w.save_display_settings(scope='Boutlist sync fields')
                warning.assert_not_called()
            self.assertEqual(w._boutlist_field_mapping['capture_frame'],'New capture column')
            question.setText('Valid review question')
            sync.item(row,0).setText('invalid field key')
            with patch('ui.data.display.QMessageBox.warning') as warning:
                w.save_display_settings(scope='Review fields')
                warning.assert_not_called()
            self.assertEqual(w.verification_types[0]['question'],'Valid review question')

    def test_boutlist_uses_original_column_names_across_languages(self):
        from app.i18n import install, tr
        from ui.boutlist_dialog import BoutSelectDialog

        previous_language = getattr(self.app, '_reviewer_language', 'en')
        install(self.app, 'zh_CN')
        dialog = BoutSelectDialog(pd.DataFrame({'frame': [1], 'Notes': ['']}))
        try:
            self.assertNotEqual(tr('frame'), 'frame')
            for language in ('zh_CN', 'en', 'zh_CN'):
                install(self.app, language)
                dialog.populate()
                headers = [dialog.table.horizontalHeaderItem(i).text() for i in range(2)]
                self.assertEqual(headers, ['frame', 'Notes'])
        finally:
            dialog.close()
            dialog.deleteLater()
            install(self.app, previous_language)

    def test_json_columns_roundtrip_and_disable(self):
        payloads={'scale_calibration':{'type':'uniform','px_per_cm':20}, 'info_points':{'capture_frame':12},
                  'info_events':[{'type':'capture','start':12,'end':13}],
                  'camera_anchor_keyframes':{'enabled':True,'anchor_count':1,'keyframes':{'1':[[5,6]]}}}
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'b.csv';path.write_text('trial_id,keep\n001,0002\n')
            mapping=validate_mapping({key:'JSON '+key for key in payloads})
            update_boutlist_cells_preserve_text(path,0,payloads,field_mapping=mapping)
            row=read_boutlist(path,field_mapping=mapping).iloc[0].to_dict()
            for key,value in payloads.items():
                self.assertEqual(json.loads(row[key]),value)
                self.assertEqual(canonical_boutlist_value(key,row[key]),value)
            parsed=OperationsMetadataMixin.essential_metadata_from_mapping(row)
            self.assertEqual(parsed['capture_frame'],12)
            self.assertEqual(parsed['info_events'],payloads['info_events'])
            self.assertEqual(parsed['camera_anchor_keyframes'],payloads['camera_anchor_keyframes'])
            before=path.read_bytes()
            disabled=validate_mapping({key:'' for key in payloads})
            update_boutlist_cells_preserve_text(path,0,payloads,field_mapping=disabled)
            self.assertEqual(path.read_bytes(),before)

    def test_camera_json_restores_anchors_without_changing_source_rows(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            source = pd.DataFrame({'frame':[1,2], 'track_id':[1,1]})
            w.session.working_df = source.copy()
            payload = {'enabled':False,'anchor_count':1,'keyframes':{'1':[[5,6]],'2':[[7,8]]}}
            w.load_camera_motion_from_working_df(compact_override=payload)
            self.assertEqual(w.camera_motion_keyframes,{1:[(5,6)],2:[(7,8)]})
            pd.testing.assert_frame_equal(w.session.working_df,source)
