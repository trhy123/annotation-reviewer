import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pandas as pd
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtWidgets import QGroupBox
import test_settings_roundtrip
from app.config import update_boutlist_cells_preserve_text, canonical_boutlist_value
from core.boutlist_fields import DEFAULT_MAPPING, validate_mapping
from core.reviewer_core import read_boutlist
from detection import detection_config as dc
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
            label=w.boutlist_field_labels['scale_calibration']
            field=w.boutlist_field_edits['scale_calibration']
            field.setText('  ')
            self.assertFalse(label.isEnabled());self.assertTrue(field.isEnabled())
            field.setText('Scale JSON')
            self.assertTrue(label.isEnabled())
            self.assertEqual(w.default_boutlist_edit.parentWidget().title(),'Boutlist fields')
            self.assertEqual(w.auto_open_video_check.parentWidget().title(),'Boutlist fields')
            self.assertNotIsInstance(w.save_display_settings_btn.parentWidget(),QGroupBox)
            self.assertEqual(w.boutlist_field_edits['bout_id'].text(), str(w.settings.value('boutlist_fields/bout_id', DEFAULT_MAPPING['bout_id'])))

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

    def test_external_schema_shared_by_frozen_gui_and_worker(self):
        root=(Path(tempfile.gettempdir())/'suite').resolve()
        for executable in (root/'AnnotationReviewer.exe',root/'DetectionWorker'/'DetectionWorker.exe',root/'AnnotationReviewer.app'/'Contents'/'MacOS'/'AnnotationReviewer'):
            with patch.object(dc.sys,'frozen',True,create=True),patch.object(dc.sys,'executable',str(executable)):
                self.assertEqual(dc.presets_directory(),root/'presets_detection')
        self.assertTrue((dc.presets_directory()/'postprocess_schema.json').exists())
        self.assertTrue(all(entry[2].name!='postprocess_schema.json' for entry in dc.list_presets()))
        for entry in dc.list_presets():
            self.assertTrue(dc.load_config(entry[0])['parameters'])
