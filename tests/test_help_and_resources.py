import ast
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QComboBox
from app.constants import application_title
from detection.detection_config import presets_directory, load_config, list_presets
from ui.window import MainWindow


class HelpResourceTests(unittest.TestCase):
    def test_source_pid_and_frozen_title(self):
        self.assertEqual(application_title(), f'Annotation Reviewer GUI [{os.getpid()}]')
        with patch.object(sys, 'frozen', True, create=True):
            self.assertEqual(application_title(), 'Annotation Reviewer GUI')

    def test_packaged_executables_share_presets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            executables = [root/'AnnotationReviewer.exe', root/'DetectionWorker'/'DetectionWorker.exe',
                           root/'AnnotationReviewer.app'/'Contents'/'MacOS'/'AnnotationReviewer']
            with patch.object(sys, 'frozen', True, create=True):
                for executable in executables:
                    with patch.object(sys, 'executable', str(executable)):
                        self.assertEqual(presets_directory(), root/'presets_detection')
        self.assertEqual(presets_directory().name, 'presets_detection')
        self.assertGreater(len(list_presets()), 0)
        for _, name, path, _ in list_presets():
            self.assertEqual(path.parent, presets_directory())
            self.assertEqual(load_config(name)['preset'], name)

    def test_help_labels_values_and_title_updates(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            with patch('ui.window.SETTINGS_INI_PATH', Path(folder)/'settings.ini'), patch('ui.window.ensure_settings_ini'):
                window = MainWindow()
            try:
                window.session.video_path = Path('sample.mp4')
                window.update_window_title()
                self.assertIn(f'[{os.getpid()}]', window.windowTitle())
                self.assertIn('sample', window.windowTitle())
                window.detect_main_conf.setValue(.37)
                self.assertEqual(window.detect_main_conf.toolTip(), window.detect_main_conf.text())
                labels = window.findChildren(QLabel)
                self.assertTrue(any(label.text() == 'Conf main:' and 'confidence' in label.toolTip().lower() for label in labels))
                self.assertTrue(any(label.text() == 'Evolution %:' and 'template' in label.toolTip() for label in labels))
                self.assertTrue(any(label.text() == 'frame:' and 'Endpoint' in label.toolTip() for label in labels))
                for field in window.findChildren(QLineEdit) + window.findChildren(QComboBox):
                    if not field.property('helpText'):
                        continue
                    expected = field.currentText() if isinstance(field, QComboBox) else field.text()
                    self.assertEqual(field.toolTip(), expected, field.objectName())
            finally:
                window.session.video_path = None
                window.close()

    def test_no_inline_explanatory_tooltip_literals(self):
        root = Path(__file__).resolve().parents[1]/'ui'
        stray = []
        for path in root.rglob('*.py'):
            if path.name == 'help_text.py':
                continue
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'setToolTip':
                    for value in node.args:
                        if isinstance(value, ast.Constant) and isinstance(value.value, str) and len(value.value.split()) > 2:
                            stray.append(f'{path.name}:{node.lineno}')
        self.assertEqual(stray, [])


if __name__ == '__main__':
    unittest.main()
