import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication,QMessageBox
from core.boutlist_fields import validate_mapping, canonical_columns
from core.reviewer_core import read_boutlist, EditCommand
from app.config import update_boutlist_cells_preserve_text
from ui.window import MainWindow


class BoutlistFieldTests(unittest.TestCase):
    def test_mapped_roundtrip_preserves_unrelated_text_and_scale_json(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'bouts.csv'
            path.write_text('Session,Video,Start,Keep\n001,clip.MTS,0002,1.2300\n',encoding='utf-8-sig')
            mapping=validate_mapping({'bout_id':'Session','origin_video_file':'Video','analysis_start_frame':'Start','trial_id':''})
            table=read_boutlist(path,field_mapping=mapping)
            self.assertEqual(table.iloc[0]['bout_id'],'001')
            self.assertEqual(table.iloc[0]['analysis_start_frame'],'0002')
            update_boutlist_cells_preserve_text(path,0,{'analysis_start_frame':23,'scale_calibration':'{"type":"local_field"}','scale_px_per_cm':20},field_mapping=mapping)
            with path.open(encoding='utf-8-sig',newline='') as f:row=next(csv.DictReader(f))
            self.assertEqual(row['Start'],'23');self.assertEqual(row['Session'],'001');self.assertEqual(row['Keep'],'1.2300')
            self.assertNotIn('analysis_start_frame',row);self.assertEqual(row['scale_calibration'],'{"type":"local_field"}')
            self.assertEqual(row['scale_px_per_cm'],'20')

    def test_sync_and_review_definitions_do_not_override_the_same_internal_field(self):
        from core.boutlist_fields import mapping_from_catalog
        sync=[dict(key='custom_review',enabled=True,column='Sync column')]
        review=[dict(key='custom_review',enabled=True,sync=True,column='Review column')]
        with self.assertRaises(ValueError):
            mapping_from_catalog(sync,review)
        sync[0]['enabled']=False
        self.assertEqual(mapping_from_catalog(sync,review)['custom_review'],'Review column')

    def test_empty_sync_catalog_stays_empty_and_does_not_enable_default_fields(self):
        from core.type_catalog import load_catalog
        from core.boutlist_fields import mapping_from_catalog
        with tempfile.TemporaryDirectory() as folder:
            settings=QSettings(str(Path(folder)/'settings.ini'),QSettings.IniFormat)
            settings.setValue('boutlist_sync/_configured',1)
            rows=load_catalog(settings,'boutlist_sync',settings)
            self.assertEqual(rows,[])
            self.assertTrue(all(not column for column in mapping_from_catalog(rows,[]).values()))

    def test_legacy_settings_enable_only_the_scale_summary_by_default(self):
        from core.boutlist_fields import mapping_from_catalog
        from core.type_catalog import load_catalog

        with tempfile.TemporaryDirectory() as folder:
            settings = QSettings(str(Path(folder) / 'settings.ini'), QSettings.IniFormat)
            def mapping():
                return mapping_from_catalog(load_catalog(settings, 'boutlist_sync', settings), [])

            self.assertEqual(mapping()['scale_px_per_cm'], 'scale_px_per_cm')
            self.assertEqual(mapping()['scale_calibration'], '')
            settings.setValue('boutlist_fields/scale_calibration', 'Reviewed ruler')
            self.assertEqual(mapping()['scale_calibration'], 'Reviewed ruler')

    def test_duplicate_columns_rejected_and_blank_disables(self):
        with self.assertRaises(ValueError):validate_mapping({'capture_frame':'Same','analysis_start_frame':'Same'})
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'b.csv';path.write_text('capture_frame,keep\n12,0001\n')
            mapping=validate_mapping({'capture_frame':''})
            self.assertNotIn('capture_frame',read_boutlist(path,field_mapping=mapping))
            update_boutlist_cells_preserve_text(path,0,{'capture_frame':22},field_mapping=mapping)
            self.assertIn('12,0001',path.read_text(encoding='utf-8-sig'))

    def test_settings_and_scale_output_boundary(self):
        app=QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            settings=Path(folder)/'settings.ini'
            with patch('ui.window.SETTINGS_INI_PATH',settings),patch('ui.window.ensure_settings_ini'):
                w=MainWindow()
            try:
                table=w.boutlist_sync_table
                table.item(next(i for i in range(table.rowCount()) if table.item(i,0).text()=='capture_frame'),2).setText('Capture')
                w.settings_scope_combo.setCurrentText('Boutlist fields')
                w.save_display_settings()
                self.assertEqual(QSettings(str(settings),QSettings.Format.IniFormat).value('boutlist_sync/capture_frame/column'),'Capture')
                self.assertIn('scale_calibration',w.current_marker_boutlist_fields())
                payload={'type':'uniform','px_per_cm':20}
                command=EditCommand('set_scale_calibration',{'scale_calibration':payload,'scale_px_per_cm':20})
                self.assertEqual(w.boutlist_fields_for_command(command),{'scale_px_per_cm':20,'scale_calibration':payload})
                self.assertEqual(command.params['scale_calibration'],payload)
                self.assertTrue(all(table.item(i,2).toolTip() == table.item(i,2).text() for i in range(table.rowCount())))
            finally:w.close()

if __name__=='__main__':unittest.main()
