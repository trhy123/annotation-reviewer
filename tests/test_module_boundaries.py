"""Module boundary and user-facing help regressions."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import subprocess
import sys
import unittest
from pathlib import Path
from PySide6.QtWidgets import QApplication, QWidget, QAbstractButton, QLineEdit, QComboBox, QAbstractSpinBox, QSlider
from ui.window import MainWindow
from ui.widgets import QLineEdit as ContentEdit, QComboBox as ContentCombo
from ui.file_dialogs import ExportSettingsDialog, ManualTrackMetadataDialog
from ui.help_text import DIALOG_HELP

class ModuleHelpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_workers_import_without_main_window_or_inference(self):
        code = "import sys; import workers.csv_save, workers.video_export, workers.matching, workers.decoding; assert 'ui.window' not in sys.modules; assert 'ultralytics' not in sys.modules; assert 'torch' not in sys.modules"
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_semantic_help_survives_content_changes(self):
        edit = ContentEdit();edit.setToolTip('Source-image width in pixels.');edit.setText('24')
        self.assertEqual(edit.toolTip(), '24');self.assertIn('width in pixels', edit.property('helpText'))
        edit.clear();self.assertEqual(edit.toolTip(), '')
        combo=ContentCombo();combo.setToolTip('Select a search strategy.');combo.addItems(['Predict','Follow']);combo.setCurrentIndex(1)
        self.assertEqual(combo.toolTip(),'Follow');self.assertIn('strategy',combo.property('helpText'))

    def test_named_page_controls_have_english_help(self):
        window=MainWindow()
        try:
            missing=[]
            for scope,owner in [('window',window),('tracking',window.tracking_controller.panel),('trajectory',window.trajectory_panel)]:
                for name,widget in vars(owner).items():
                    if not isinstance(widget,(QAbstractButton,QLineEdit,QComboBox,QAbstractSpinBox,QSlider)):continue
                    value=widget.currentText() if isinstance(widget,QComboBox) else widget.text() if hasattr(widget,'text') else ''
                    if isinstance(widget,QComboBox) and hasattr(widget,'displayText'):value=widget.displayText(value)
                    if isinstance(widget, (ContentEdit, ContentCombo)) and not widget.property('helpText'):
                        self.assertEqual(widget.toolTip(), value, scope+'.'+name)
                        continue
                    tip=str(widget.property('helpText') or widget.toolTip() or '')
                    if not tip or tip==value:missing.append(scope+'.'+name)
                    self.assertFalse(any('\u4e00'<=c<='\u9fff' for c in tip),scope+'.'+name)
            self.assertEqual(missing,[])
            for dialog in (ExportSettingsDialog(window.settings,window),ManualTrackMetadataDialog({},window)):
                for name in DIALOG_HELP[type(dialog).__name__]:self.assertTrue(getattr(dialog,name).property('helpText') or getattr(dialog,name).toolTip(),name)
                dialog.close()
            program,args=window.detection_worker_command()
            self.assertTrue(program);self.assertTrue(Path(args[0]).is_file())
            from app.launch import application_icon_path
            self.assertTrue(application_icon_path().is_file())
        finally:
            window.close()

if __name__=='__main__':unittest.main()
