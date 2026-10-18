import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from contextlib import contextmanager
from pathlib import Path
import tempfile
import json
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QSettings, QSignalBlocker, Qt
from PySide6.QtWidgets import QApplication
from ui.help_text import set_help
from ui.widgets import QComboBox
from ui.window import MainWindow
from app.config import DEFAULT_COMMAND_PANEL_HEIGHT


class SettingsRoundtripTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @contextmanager
    def window(self, path):
        with patch('ui.window.SETTINGS_INI_PATH', path), patch('app.config.SETTINGS_INI_PATH', path):
            window = MainWindow()
            try:
                yield window
            finally:
                window.session.dirty = False
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

    def test_help_preserves_editable_text_and_emits_no_value_change(self):
        for editable, value in ((True, '1'), (True, '1.25'), (True, ''), (False, '1')):
            combo = QComboBox()
            combo.setEditable(editable)
            combo.addItems(['0.1', '1', '2'])
            combo.setCurrentText(value)
            before_index = combo.currentIndex()
            changes = []
            combo.currentTextChanged.connect(changes.append)
            set_help(combo, 'Playback speed multiplier.')
            self.assertEqual(combo.currentText(), value)
            self.assertEqual(combo.currentIndex(), before_index)
            self.assertEqual(combo.toolTip(), value)
            self.assertEqual(changes, [])
            if not editable:
                self.assertIsNone(combo.itemData(1, Qt.ItemDataRole.ToolTipRole))

    def test_ids_column_widths_link_all_custom_groups_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            path.write_text('[classes]\n0=ant\n1=wasp\n2=fly\n[id_groups]\n1=ant\n2=wasp, fly\n',encoding='utf-8')
            settings=QSettings(str(path),QSettings.Format.IniFormat)
            initial=[75,66,85,86,90,65,68,120,130]
            settings.setValue('tables/ids/column_widths',json.dumps(initial));settings.sync()
            with self.window(path) as window:
                window.update_ids_table();self.app.processEvents()
                self.assertEqual(list(window.ids_tables),['ant','group_2','other'])
                tables=list(window.ids_tables.values())
                for table in tables:
                    self.assertEqual([table.columnWidth(i) for i in range(9)],initial)
                for index,source in enumerate(tables):
                    source.setColumnWidth(2,150+index*20)
                    self.assertEqual([table.columnWidth(2) for table in tables],[150+index*20]*3)
                self.assertEqual(json.loads(window.settings.value('tables/ids/column_widths')),initial)
                expected=[tables[0].columnWidth(i) for i in range(9)]
                window.save_display_settings()
                keys=[key for key in window.settings.allKeys() if key.startswith('tables/ids') and key.endswith('/column_widths')]
                self.assertEqual(keys,['tables/ids/column_widths'])
                self.assertEqual(json.loads(window.settings.value(keys[0])),expected)
            with self.window(path) as window:
                window.update_ids_table();self.app.processEvents()
                for table in window.ids_tables.values():
                    self.assertEqual([table.columnWidth(i) for i in range(9)],expected)

    def test_ids_legacy_width_keys_migrate_once_and_keep_shared_setting_precedence(self):
        for common in (None,[80,81,82,83,84,85,86,87,88]):
            with self.subTest(common=common),tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'settings.ini'
                path.write_text('[classes]\n0=ant\n1=wasp\n[id_groups]\n1=ant\n2=wasp\n',encoding='utf-8')
                settings=QSettings(str(path),QSettings.Format.IniFormat)
                legacy=[73,71,81,83,95,51,49,110,120]
                for key,value in (('ids_ant',legacy),('ids_wasp',[100]*9),('ids_other',[110]*9)):
                    settings.setValue('tables/'+key+'/column_widths',json.dumps(value))
                if common is not None: settings.setValue('tables/ids/column_widths',json.dumps(common))
                settings.sync()
                with self.window(path) as window:
                    window.update_ids_table();self.app.processEvents()
                    for table in window.ids_tables.values():
                        self.assertEqual([table.columnWidth(i) for i in range(9)],common or legacy)
                    self.assertFalse(any(key.startswith('tables/ids_') and key.endswith('/column_widths') for key in window.settings.allKeys()))

    def test_ids_shorter_empty_table_does_not_truncate_shared_widths(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            with self.window(path) as window:
                window.update_ids_table();self.app.processEvents()
                source=next(iter(window.ids_tables.values()))
                source.setColumnWidth(8,173)
                window._table_updating=True
                try: source.setColumnCount(5)
                finally: window._table_updating=False
                window.capture_table_column_widths(source)
                self.assertEqual(window.table_column_widths('ids')[8],173)

    def test_ids_row_number_headers_share_largest_natural_width_and_shrink(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.window(Path(folder)/'settings.ini') as window:
                window.show();window.tabs.setCurrentWidget(window.ids_table_widget)
                tables=list(window.ids_tables.values())
                for table,count in zip(tables,(1,4321,3)):
                    table.setRowCount(count)
                self.app.processEvents()
                expected=max(table.verticalHeader().sizeHint().width() for table in tables)
                self.assertEqual([table.verticalHeader().width() for table in tables],[expected]*len(tables))
                tables[1].setRowCount(2)
                self.app.processEvents()
                smaller=max(table.verticalHeader().sizeHint().width() for table in tables)
                self.assertLess(smaller,expected)
                self.assertEqual([table.verticalHeader().width() for table in tables],[smaller]*len(tables))

    def test_missing_settings_start_at_one_and_existing_values_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            with self.window(path) as window:
                self.assertEqual(window.playback_speed(), 1.0)
                self.assertEqual(window.settings.value('playback/default_speed'), '1')
            for value in ('0.1', '0.75', '1', '1.25', '2'):
                settings = QSettings(str(path), QSettings.Format.IniFormat)
                settings.setValue('playback/default_speed', value)
                settings.setValue('custom/preserved', 'unchanged')
                settings.sync()
                with self.window(path) as window:
                    self.assertEqual(window.speed_combo.currentText(), value)
                    self.assertEqual(window.playback_speed(), float(value))
                    self.assertEqual(window.settings.value('custom/preserved'), 'unchanged')

    def test_save_reload_preserves_playback_and_display_choices(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            with self.window(path) as window:
                window.speed_combo.setCurrentText('1.25')
                window.loop_check.setChecked(False)
                # Persist the setting without asking the offscreen backend to switch renderers.
                with QSignalBlocker(window.reverse_play_check):
                    window.reverse_play_check.setChecked(True)
                window.box_thickness_spin.setValue(3)
                window.id_font_size_spin.setValue(17)
                window.save_display_settings()
            settings = QSettings(str(path), QSettings.Format.IniFormat)
            self.assertEqual(str(settings.value('playback/default_speed')), '1.25')
            with self.window(path) as window:
                self.assertEqual(window.speed_combo.currentText(), '1.25')
                self.assertFalse(window.loop_check.isChecked())
                self.assertTrue(window.reverse_play_check.isChecked())
                self.assertEqual(window.box_thickness_spin.value(), 3)
                self.assertEqual(window.id_font_size_spin.value(), 17)
                window.save_display_settings()
            settings.sync()
            self.assertEqual(str(settings.value('playback/default_speed')), '1.25')

    def test_each_platform_template_defaults_to_one(self):
        root = Path(__file__).resolve().parents[1]
        for platform in ('windows', 'macos', 'linux'):
            settings = QSettings(str(root/f'settings.{platform}.ini'), QSettings.Format.IniFormat)
            self.assertEqual(str(settings.value('playback/default_speed')), '1')
            self.assertEqual(int(settings.value('ui/command_panel_height')), DEFAULT_COMMAND_PANEL_HEIGHT)
            self.assertFalse(settings.contains('ui/command_panel_max_height'))

    def test_command_panel_has_one_fixed_height_setting_and_preserves_it_on_save(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            settings = QSettings(str(path),QSettings.Format.IniFormat)
            settings.setValue('ui/command_panel_max_height','999')
            settings.setValue('ui/command_panel_height','340')
            settings.sync()
            with self.window(path) as window:
                self.assertEqual(window.command_mode_tabs.minimumHeight(),340)
                self.assertEqual(window.command_mode_tabs.maximumHeight(),340)
                window.save_display_settings()
            settings.sync()
            self.assertFalse(settings.contains('ui/command_panel_max_height'))
            self.assertEqual(int(settings.value('ui/command_panel_height')),340)
            with self.window(path) as window:
                self.assertEqual(window.command_mode_tabs.minimumHeight(),340)
                self.assertEqual(window.command_mode_tabs.maximumHeight(),340)

    def test_command_panel_missing_or_invalid_height_falls_back_to_250(self):
        self.assertEqual(DEFAULT_COMMAND_PANEL_HEIGHT,250)
        for value in (None, '', 'bad', 'NaN', 'inf', '250.5', '0', '-1', '99999999999999999999'):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as folder:
                path = Path(folder)/'settings.ini'
                if value is not None:
                    settings = QSettings(str(path),QSettings.Format.IniFormat)
                    settings.setValue('ui/command_panel_height',value)
                    settings.sync()
                with self.window(path) as window:
                    tabs = window.command_mode_tabs
                    window.show()
                    self.app.processEvents()
                    self.assertEqual((tabs.height(),tabs.minimumHeight(),tabs.maximumHeight()),(250,250,250))


if __name__ == '__main__':
    unittest.main()
