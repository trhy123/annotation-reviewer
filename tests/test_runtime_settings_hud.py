import json
from pathlib import Path
import tempfile
import unittest
import numpy as np
from unittest.mock import patch
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor
from app.settings import read_postprocess_settings, write_postprocess_settings, remove_transient_settings
import test_settings_roundtrip as fixtures


class RuntimeSettingsHudTests(unittest.TestCase):
    setUpClass = fixtures.SettingsRoundtripTests.__dict__['setUpClass']
    window = fixtures.SettingsRoundtripTests.window

    def test_camera_hud_alias_and_scoped_save_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            settings=QSettings(str(path),QSettings.IniFormat)
            settings.setValue('display/hud_camera',False)
            settings.setValue('camera/show_hud',True);settings.sync()
            with self.window(path) as w:
                self.assertFalse(w.hud_checks['camera'].isChecked())
                self.assertFalse(w.camera_motion_hud_check.isChecked())
                w.camera_motion_hud_check.setChecked(True)
                self.assertTrue(w.hud_checks['camera'].isChecked())
                w.hud_checks['camera'].setChecked(False)
                self.assertFalse(w.camera_motion_hud_check.isChecked())
                w.settings_scope_combo.setCurrentText('Camera canvas')
                w.save_display_settings()
                self.assertFalse(w.setting_bool('display/hud_camera',True))
                self.assertFalse(w.setting_bool('camera/show_hud',True))

    def test_expanded_camera_canvas_preserves_all_hud_styles_and_events(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.window(Path(folder)/'settings.ini') as w:
                w.session.set_video_info('sample.mp4',fps=25,total_frames=100,width=200,height=100)
                w.hud_checks['frame'].setChecked(False)
                info=dict(w.session.video_info(),hud=w.hud_settings(),active_events=['Capture'])
                geometry=dict(width=300,height=200,matrices={1:np.eye(3)})
                with patch.object(w,'camera_canvas_geometry',return_value=geometry):
                    result=w.transform_overlay_to_camera_canvas(None,1,[],[],[],None,video_info=info)
                self.assertEqual(result[5]['hud'],info['hud'])
                self.assertEqual(result[5]['active_events'],['Capture'])
                self.assertFalse(result[5]['hud']['frame']['enabled'])
                self.assertEqual((result[5]['width'],result[5]['height']),(300,200))
                self.assertEqual((info['width'],info['height']),(200,100))

    def test_postprocess_leaf_roundtrip_preserves_types_and_pipeline_order(self):
        config = {'preset': 'custom', 'modules': {'enabled': False},
                  'parameters': {'number': .15, 'bins': [8, 8], 'name': '中文, "path"'},
                  'pipeline': {'frame': ['prepare', 'publish']}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            s = QSettings(str(path), QSettings.IniFormat)
            s.setValue('detection/postprocess_config', json.dumps(config))
            self.assertEqual(read_postprocess_settings(s), config)
            write_postprocess_settings(s, config)
            s.sync()
            loaded = QSettings(str(path), QSettings.IniFormat)
            self.assertEqual(read_postprocess_settings(loaded), config)
            self.assertFalse(loaded.contains('detection/postprocess_config'))
            self.assertIn('postprocess/parameters/bins', [key.removeprefix('detection/') for key in loaded.allKeys()])
            # A GUI started before migration may still write the old key.
            newer = {**config, 'preset': 'latest choice'}
            loaded.setValue('detection/postprocess_config', json.dumps(newer))
            self.assertEqual(read_postprocess_settings(loaded), newer)

    def test_transient_values_removed_and_unrelated_preferences_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            s = QSettings(str(Path(folder)/'settings.ini'), QSettings.IniFormat)
            keys = ('detection/lab/interval_cache', 'detection/lab/start', 'detection/lab/end',
                    'export/range_text', 'export/range_start_end', 'save_csv/target_only')
            for key in keys:
                s.setValue(key, 'old video data')
            s.setValue('export/encoder', 'libx264')
            remove_transient_settings(s)
            self.assertFalse(any(s.contains(key) for key in keys))
            self.assertEqual(s.value('export/encoder'), 'libx264')

    def test_hud_scope_roundtrip_and_mapping_is_not_silently_reintroduced(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            with self.window(path) as w:
                expected_sizes={name:w.hud_settings()[name]['font_size'] for name in ('events','scale')}
                w.settings.remove('boutlist_fields/analysis_end_frame')
                w.hud_checks['counts'].setChecked(False)
                w.hud_controls['frame']['font'].setValue(19)
                w.hud_controls['frame']['outline'].setValue(1.5)
                w.hud_colors['frame'] = QColor(20, 150, 220)
                w.hud_controls['frame']['position'].setText('r, t, 4')
                w.settings_scope_combo.setCurrentText('HUD')
                w.save_display_settings()
                self.assertFalse(w.settings.contains('boutlist_fields/analysis_end_frame'))
                w.settings_scope_combo.setCurrentText('All')
                w.save_display_settings()
                self.assertFalse(w.settings.contains('boutlist_fields/analysis_end_frame'))
                w.boutlist_field_edits['analysis_end_frame'].clear()
                w.settings_scope_combo.setCurrentText('Boutlist fields')
                w.save_display_settings()
                self.assertEqual(w.settings.value('boutlist_fields/analysis_end_frame'), '')
            with self.window(path) as w:
                self.assertEqual(w.hud_settings()['frame']['font_size'], 19)
                self.assertEqual(w.hud_settings()['frame']['color'], (20, 150, 220))
                self.assertEqual(w.hud_settings()['frame']['outline_width'], 1.5)
                self.assertEqual(w.hud_settings()['frame']['position'], 'R, T, 4')
                self.assertEqual(w.hud_settings()['events']['font_size'], expected_sizes['events'])
                self.assertEqual(w.hud_settings()['scale']['font_size'], expected_sizes['scale'])
                self.assertFalse(w.settings.contains('display/hud_font_size'))
                self.assertFalse(w.hud_checks['counts'].isChecked())
                self.assertEqual(w.boutlist_field_edits['analysis_end_frame'].text(), '')
                self.assertFalse(w.save_target_only)
                self.assertIsNone(w.export_selection['frame_rect'])

    def test_invalid_hud_position_uses_default_and_invalid_edits_restore_last_valid_value(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            settings = QSettings(str(path), QSettings.IniFormat)
            settings.setValue('display/hud_frame_position', 'Z, B, 0')
            settings.sync()
            with self.window(path) as w:
                field = w.hud_controls['frame']['position']
                self.assertEqual(field.text(), 'L, B, 2')
                field.setText('C, M, 0')
                self.assertEqual(w.hud_settings()['frame']['position'], 'C, M, 0')
                field.setText('invalid')
                field.editingFinished.emit()
                self.assertEqual(field.text(), 'C, M, 0')
                self.assertEqual(field.toolTip(), 'C, M, 0')

    def test_hud_row_controls_do_not_overlap_or_exceed_the_group(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.window(Path(folder)/'settings.ini') as w:
                w.show()
                index = next(i for i in range(w.tabs.count()) if w.tabs.tabText(i) == 'Display')
                w.tabs.setCurrentIndex(index)
                w.tabs.widget(index).ensureWidgetVisible(w.hud_group)
                self.app.processEvents()
                layout = w.hud_group.layout()
                for row in range(5):
                    controls = [layout.itemAtPosition(row, column).widget() for column in range(8)]
                    for left, right in zip(controls, controls[1:]):
                        self.assertLess(left.geometry().right(), right.geometry().left())
                    self.assertLess(controls[-1].geometry().right(), w.hud_group.width())
                    for button in (controls[2], controls[5]):
                        self.assertGreaterEqual(button.width(), button.fontMetrics().horizontalAdvance(button.text())+4)
