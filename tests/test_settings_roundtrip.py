import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QSettings, QSignalBlocker, Qt
from PySide6.QtWidgets import QApplication
from ui.help_text import set_help
from ui.widgets import QComboBox
from ui.window import MainWindow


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
                self.assertEqual(combo.itemData(1, Qt.ItemDataRole.ToolTipRole), 'Playback speed multiplier.')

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


if __name__ == '__main__':
    unittest.main()
