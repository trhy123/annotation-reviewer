import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QPushButton, QMessageBox
import test_settings_roundtrip
from app.config import update_boutlist_cells_preserve_text


class SettingsScopeTests(unittest.TestCase):
    setUpClass = classmethod(test_settings_roundtrip.SettingsRoundtripTests.setUpClass.__func__)
    window = test_settings_roundtrip.SettingsRoundtripTests.window

    def test_display_save_tracks_disk_including_external_changes_and_project_styles(self):
        from core.display_settings import PROJECT_DISPLAY_STYLE_KEY
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            w.box_thickness_spin.setValue(3)
            w.after_start_alpha_spin.setValue(137)
            w.settings_scope_combo.setCurrentText('Box')
            w.save_display_settings_btn.click()
            self.assertEqual(w.unsaved_settings_groups, ['Trail after'])
            w.settings_scope_combo.setCurrentText('All')
            w.save_display_settings_btn.click()
            self.app.processEvents()
            self.assertEqual(w.unsaved_settings_groups, [])
            self.assertEqual(w.unsaved_settings_label.text(), '')
            disk = QSettings(w.settings.fileName(), QSettings.Format.IniFormat)
            disk.setValue('display/box_line', 5)
            disk.sync()
            w.refresh_settings_dirty_state()
            self.assertEqual(w.unsaved_settings_groups, ['Box'])
            self.assertEqual(w.box_thickness_spin.value(), 3)
            w.box_thickness_spin.setValue(5)
            w.refresh_settings_dirty_state()
            self.assertEqual(w.unsaved_settings_label.text(), '')
            w.session.metadata[PROJECT_DISPLAY_STYLE_KEY] = {'global': {'display/box_line': 6}}
            w.restore_project_display_styles()
            w.refresh_settings_dirty_state()
            self.assertEqual(w.unsaved_settings_groups, ['Box'])
            w.settings_scope_combo.setCurrentText('Box')
            w.reset_display_settings_btn.click()
            self.assertEqual(w.box_thickness_spin.value(), 5)
            self.assertEqual(w.unsaved_settings_label.text(), '')

    def test_hud_ok_updates_preview_but_only_save_settings_writes_defaults(self):
        from ui.hud_types import HudTypesDialog
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            def edit(dialog):
                dialog.table.item(0, 2).setText('Picture {frame}')
                dialog.add_item()
                dialog.accept()
                return dialog.result()
            w.settings.sync()
            before = dict((k, w.settings.value(k)) for k in w.settings.allKeys())
            with patch.object(HudTypesDialog, 'exec', edit), patch.object(w, 'show_frame') as refresh:
                w.hud_items_button.click()
                self.assertTrue(refresh.called)
                refresh.reset_mock()
                key = w.hud_definitions[-1]['key']
                w.hud_controls[key]['font'].setValue(37)
                self.assertTrue(refresh.called)
            self.assertEqual(w.hud_settings()['frame']['text'], 'Picture {frame}')
            self.assertEqual(w.hud_settings()[key]['font_size'], 37)
            self.assertEqual({k: w.settings.value(k) for k in w.settings.allKeys()}, before)
            w.save_display_settings(scope='HUD')
            w.hud_controls[key]['font'].setValue(38)
            self.app.processEvents()
            self.assertIn('HUD', w.unsaved_settings_groups)
            w.settings_scope_combo.setCurrentText('HUD')
            w.reset_display_settings_btn.click()
            self.assertEqual(w.hud_settings()[key]['font_size'], 37)

    def test_personal_defaults_survive_project_styles_and_scoped_reset(self):
        from core.display_settings import PROJECT_DISPLAY_STYLE_KEY as styles
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            w._recovery_enabled = False
            w.box_thickness_spin.setValue(3)
            w.save_display_settings(scope='Box')
            w.metric_grid_opacity_spin.setValue(33)
            w.session.annotation_path = Path(folder)/'test.sqlite'
            w.session.metadata[styles] = {'global': {'display/box_line': 5.}}
            w.restore_project_display_styles()
            w.session._saved_project_state = w.capture_project_state(frozen=True)
            self.app.processEvents()
            self.assertFalse(w.session.dirty)
            self.assertEqual(w.box_thickness_spin.value(), 5)
            self.assertEqual(w.metric_grid_opacity_spin.value(), 33)
            w.overlay_packet_prefetch_frames_spin.setValue(12)
            w.refresh_settings_dirty_state()
            self.assertFalse(w.session.dirty)
            w.box_thickness_spin.setValue(6)
            w.metric_grid_opacity_spin.setValue(44)
            w.refresh_settings_dirty_state()
            self.assertTrue(w.session.dirty)
            w.settings_scope_combo.setCurrentText('Box')
            w.reset_display_settings_btn.click()
            self.assertEqual(w.box_thickness_spin.value(), 3)
            self.assertEqual(w.metric_grid_opacity_spin.value(), 44)
            self.assertTrue(w.session.dirty)
            w.settings_scope_combo.setCurrentText('All')
            w.reset_display_settings_btn.click()
            self.app.processEvents()
            self.assertFalse(w.session.dirty)
            self.assertFalse(w.unsaved_settings_groups)
            w.box_thickness_spin.setValue(4)
            w.refresh_settings_dirty_state()
            self.assertTrue(w.session.dirty)
            w.set_widget_value_quietly(w.camera_motion_threshold_spin, 9)
            w.session.working_info_points['start_frame'] = 42
            w.reset_display_settings_btn.click()
            self.assertTrue(w.session.dirty)
            self.assertNotEqual(w.pending_project_changes()[3], 'Display styles changed')
            self.assertEqual(w.camera_motion_threshold(), 9)

    def test_time_units_and_live_language_save_and_reset_in_others_scope(self):
        from app.i18n import install
        install(self.app,'en')
        self.addCleanup(install,self.app,'en')
        with tempfile.TemporaryDirectory() as folder,self.window(Path(folder)/'settings.ini') as w:
            w.frame_units_combo.setCurrentIndex(1)
            w.reload_language_choices('en')
            w.language_combo.setCurrentIndex(w.language_combo.findData('zh_CN'));w.apply_ui_language()
            w.settings_scope_combo.setCurrentText('Others');w.save_display_settings()
            self.assertEqual(w.settings.value('ui/timeline_units'),'time')
            self.assertEqual(w.settings.value('ui/language'),'zh_CN')
            w.frame_units_combo.setCurrentIndex(0)
            w.language_combo.setCurrentIndex(0);w.apply_ui_language()
            self.assertEqual(w.swap_preview_btn.text(),'Preview')
            w.box_thickness_spin.setValue(6)
            w.reset_display_settings()
            self.assertEqual(w.frame_units_combo.currentData(),'time')
            self.assertTrue(w.frame_spin.time_mode)
            self.assertEqual(w.swap_preview_btn.text(),'预览')
            self.assertEqual(w.box_thickness_spin.value(),6)
            self.assertEqual(w.unsaved_settings_groups,['Box'])

    def test_reset_restores_only_saved_scope_and_does_not_write_settings(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            w.before_start_alpha_spin.setValue(137)
            w.before_trail_range_edit.setText('10-30')
            w.settings_scope_combo.setCurrentText('Trail before');w.save_display_settings()
            w.settings.sync();before=Path(w.settings.fileName()).read_bytes()
            w.before_start_alpha_spin.setValue(42);w.before_trail_range_edit.setText('bad range')
            w.after_start_alpha_spin.setValue(99)
            w.reset_display_settings_btn.click()
            self.assertEqual(w.before_start_alpha_spin.value(),137)
            self.assertEqual(w.before_trail_range_edit.text(),'10-30')
            self.assertEqual(w.after_start_alpha_spin.value(),99)
            self.assertEqual(w.unsaved_settings_groups,['Trail after'])
            w.settings.sync();self.assertEqual(Path(w.settings.fileName()).read_bytes(),before)
            w.settings_scope_combo.setCurrentText('All');w.reset_display_settings()
            self.assertEqual(w.unsaved_settings_groups,[])

    def test_reset_type_catalog_removes_unsaved_added_rows_and_keeps_other_drafts(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            before=w.verify_types_table.definitions()
            w.verify_types_table.add_definition()
            w.box_thickness_spin.setValue(6)
            w.settings_scope_combo.setCurrentText('Boutlist fields');w.reset_display_settings()
            self.assertEqual(w.verify_types_table.definitions(),before)
            self.assertEqual(w.box_thickness_spin.value(),6)
            self.assertEqual(w.unsaved_settings_groups,['Box'])

    def test_mapping_draft_not_used_until_its_scope_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            ini=Path(folder)/'settings.ini'
            with self.window(ini) as w:
                self.assertEqual(w.settings_scope_combo.currentText(),'All')
                self.assertFalse(any(b.text()=='Apply fields' for b in w.findChildren(QPushButton)))
                self.assertEqual(w.unsaved_settings_groups,[])
                table=w.boutlist_sync_table
                field=table.item(next(i for i in range(table.rowCount()) if table.item(i,0).text()=='capture_frame'),2)
                original=field.text()
                field.setText('Capture')
                w.box_thickness_spin.setValue(w.box_thickness_spin.value()+1)
                w.refresh_settings_dirty_state()
                self.assertEqual(set(w.unsaved_settings_groups),{'Box','Boutlist fields'})
                w.settings_scope_combo.setCurrentText('Box');w.save_display_settings()
                self.assertEqual(w._boutlist_field_mapping['capture_frame'],original)
                self.assertEqual(w.unsaved_settings_groups,['Boutlist fields'])
                self.assertNotEqual(QSettings(str(ini),QSettings.IniFormat).value('boutlist_sync/capture_frame/column'),'Capture')
                csv_path=Path(folder)/'b.csv';csv_path.write_text('capture_frame,Capture\n1,2\n')
                update_boutlist_cells_preserve_text(csv_path,0,{'capture_frame':3},field_mapping=w._boutlist_field_mapping)
                with csv_path.open(encoding='utf-8-sig') as fh: self.assertEqual(next(csv.DictReader(fh)),{'capture_frame':'3','Capture':'2'})
                w.settings_scope_combo.setCurrentText('Boutlist fields');w.save_display_settings()
                self.assertEqual(w.unsaved_settings_groups,[])
                update_boutlist_cells_preserve_text(csv_path,0,{'capture_frame':4},field_mapping=w._boutlist_field_mapping)
                with csv_path.open(encoding='utf-8-sig') as fh: self.assertEqual(next(csv.DictReader(fh)),{'capture_frame':'3','Capture':'4'})
            with self.window(ini) as w:
                self.assertEqual(w._boutlist_field_mapping['capture_frame'],'Capture')
                self.assertEqual(w.unsaved_settings_groups,[])

    def test_restore_values_clears_dirty_and_invalid_other_group_does_not_block(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            table=w.boutlist_sync_table
            field=table.item(next(i for i in range(table.rowCount()) if table.item(i,0).text()=='capture_frame'),2)
            old=field.text()
            field.setText('draft');w.refresh_settings_dirty_state()
            self.assertIn('Boutlist fields',w.unsaved_settings_groups)
            field.setText(old);w.refresh_settings_dirty_state()
            self.assertEqual(w.unsaved_settings_groups,[])
            field.setText(next(row['column'] for row in table.definitions() if row['key']=='trial_id'))
            w.axis_width_spin.setValue(w.axis_width_spin.value()+1)
            w.settings_scope_combo.setCurrentText('Axis')
            with patch.object(QMessageBox,'warning') as warning:
                w.save_display_settings();warning.assert_not_called()
                before=dict(w._boutlist_field_mapping)
                w.settings_scope_combo.setCurrentText('All');w.save_display_settings()
                warning.assert_called_once()
                self.assertEqual(w._boutlist_field_mapping,before)
            self.assertEqual(w.unsaved_settings_groups,['Boutlist fields'])

    def test_picking_changes_are_session_only_until_saved(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            before=w.settings.value('display/pick_trail')
            w.pick_trail_check.setChecked(not w.pick_trail_check.isChecked())
            w.settings.sync()
            self.assertEqual(w.settings.value('display/pick_trail'),before)
            w.settings_scope_combo.setCurrentText('Trajectory picking');w.save_display_settings()
            self.assertEqual(int(w.settings.value('display/pick_trail')),int(w.pick_trail_check.isChecked()))


class SettingsFileOrderTests(unittest.TestCase):
    def test_ai_records_keep_provider_order_across_writes(self):
        from app.settings import OrderedSettings, order_settings_ini
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.ini'
            settings = OrderedSettings(str(path), QSettings.IniFormat)
            keys = ['provider', 'openai_base', 'openai_key_' + 'b' * 64, 'openai_model',
                    'openai_effort', 'openai_language', 'openai_actions', 'openai_always',
                    'openai_images', 'openai_save_chat', 'ollama_model', 'codex_executable',
                    'codex_model', 'codex_reuse', 'codex_https_only', 'codex_models_' + 'a' * 64,
                    'ollama_native_base', 'ollama_native_model', 'vector_provider',
                    'vector_openai_compatible_base', 'vector_openai_compatible_key_' + 'c' * 64,
                    'vector_openai_compatible_model', 'vector_ollama_native_base', 'future_option']
            for key in reversed(keys):
                settings.setValue('ai/' + key, 'sample=' + key)
            settings.sync()

            def saved_keys():
                return [line.partition('=')[0] for line in path.read_text('utf-8-sig').splitlines() if '=' in line]

            self.assertEqual(saved_keys(), keys)
            settings.setValue('ai/provider', 'Codex')
            app.processEvents()
            self.assertEqual(saved_keys(), keys)
            settings.setValue('ai/provider', 'Ollama')
            settings.sync()
            self.assertEqual(saved_keys(), keys)
            before = path.read_bytes()
            order_settings_ini(path)
            self.assertEqual(before, path.read_bytes())
            reopened = QSettings(str(path), QSettings.IniFormat)
            for key in keys[1:]:
                self.assertEqual(reopened.value('ai/' + key), 'sample=' + key)

    def test_explicit_and_automatic_sync_keep_logical_lines_and_qt_values(self):
        from app.settings import OrderedSettings
        from PySide6.QtCore import QByteArray
        from PySide6.QtWidgets import QApplication
        app=QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            template=root/'template.ini'
            template.write_text('[ui]\nlanguage=en\ntheme=system\n\n[paths]\nvideo=\n',encoding='utf-8')
            with patch('app.config.platform_settings_template_path',return_value=template):
                settings=OrderedSettings(str(root/'settings.ini'),QSettings.IniFormat)
                settings.setValue('paths/video','E:/a,b/中文.mp4')
                settings.setValue('ui/theme','light')
                settings.setValue('ui/language','en')
                values={'custom/text':'a=b\n[not a section]\n@String',
                        'custom/list':['one,two','中文'], 'custom/bytes':QByteArray(b'a=b\x00\n[test]')}
                for key,value in values.items():settings.setValue(key,value)
                settings.sync()
                lines=(root/'settings.ini').read_text(encoding='utf-8-sig').splitlines()
                self.assertLess(lines.index('[ui]'),lines.index('[paths]'))
                self.assertLess(lines.index('language=en'),lines.index('theme=light'))
                before=[line.partition('=')[0] for line in lines if '=' in line]
                settings.setValue('ui/theme','dark');settings.sync()
                after=[line.partition('=')[0] for line in (root/'settings.ini').read_text(encoding='utf-8-sig').splitlines() if '=' in line]
                self.assertEqual(before,after)
                reopened=QSettings(settings.fileName(),QSettings.IniFormat)
                for key,value in values.items():self.assertEqual(reopened.value(key),value)
                settings.setValue('ui/theme','system')
                app.processEvents()
                lines=(root/'settings.ini').read_text(encoding='utf-8-sig').splitlines()
                self.assertLess(lines.index('language=en'),lines.index('theme=system'))
