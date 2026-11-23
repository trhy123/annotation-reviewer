import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import test_settings_roundtrip as fixtures


class ModelInfoAsyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.context=fixtures.SettingsRoundtripTests.window(self,self.root/'settings.ini')
        self.window=self.context.__enter__()
        self.addCleanup(self.context.__exit__,None,None,None)
        self.controller=self.window.inference_ui
        self.controller.model_info_timer.stop()
        self.script=self.root/'model_worker.py'
        self.script.write_text("import json,sys\nfrom pathlib import Path\np=Path(sys.argv[-1])\nprint(json.dumps(dict(event='model_info',family=p.stem,training_imgsz=640)),flush=True)\n",encoding='utf-8')
        self.window.inference_worker_command=lambda:(sys.executable,[str(self.script)])
        self.first,self.second=self.root/'first model.pt',self.root/'second model.pt'
        self.first.write_bytes(b'fixture')
        self.second.write_bytes(b'fixture')

    def request(self,path):
        self.window.inference_model_edit.setText(str(path))
        self.controller.model_info_timer.stop()
        self.controller.read_model_info()

    def wait_done(self):
        deadline=time.monotonic()+5
        while self.controller.model_info_process is not None and time.monotonic()<deadline:
            self.app.processEvents()
            QTest.qWait(5)
        self.app.processEvents()
        self.assertIsNone(self.controller.model_info_process)

    def test_switching_to_qt_forward_slash_path_replaces_reading_status(self):
        self.request(self.first)
        self.wait_done()
        self.assertEqual(self.controller.model_info['family'],self.first.stem)
        self.request(self.second.as_posix())
        self.wait_done()
        self.assertEqual(self.controller.model_info.get('family'),self.second.stem)
        self.assertNotIn('Reading',self.window.inference_model_info_label.text())
        self.assertTrue(self.window.inference_training_btn.isEnabled())

    def test_failed_start_and_missing_path_leave_no_running_request(self):
        self.window.inference_worker_command=lambda:(str(self.root/'missing-python.exe'),[])
        self.request(self.first)
        self.wait_done()
        self.assertEqual(self.window.inference_model_info_label.text(),'Model info unavailable')
        self.request(self.root/'missing-model.pt')
        self.assertIsNone(self.controller.model_info_process)
        self.assertFalse(self.window.inference_training_btn.isEnabled())
        self.request('')
        self.assertEqual(self.window.inference_model_info_label.toolTip(),'No model file is selected.')

    def test_missing_worker_configuration_is_reported_without_sticking(self):
        self.window.inference_worker_command=unittest.mock.Mock(side_effect=RuntimeError('Worker missing'))
        self.request(self.first)
        self.assertIsNone(self.controller.model_info_process)
        self.assertIn('Worker missing',self.window.inference_model_info_label.toolTip())

    def test_timeout_terminates_request_and_explains_failure(self):
        self.script.write_text('import time\ntime.sleep(60)\n',encoding='utf-8')
        with patch('ui.inference_controller.MODEL_INFO_TIMEOUT_MS',50):
            self.request(self.first)
            self.wait_done()
        self.assertEqual(self.window.inference_model_info_label.text(),'Model info unavailable')
        self.assertIn('timed out',self.window.inference_model_info_label.toolTip())

    def test_late_request_does_not_replace_new_model_and_metadata_is_cpu_only(self):
        original=os.environ.get('CUDA_VISIBLE_DEVICES')
        self.script.write_text("import json,sys,time\nfrom pathlib import Path\np=Path(sys.argv[-1])\ntime.sleep(.2 if p.stem.startswith('first') else 0)\nprint(json.dumps(dict(event='model_info',family=p.stem,training_imgsz=640)),flush=True)\n",encoding='utf-8')
        self.request(self.first)
        self.request(self.second)
        self.assertEqual(self.controller.model_info_process.processEnvironment().value('CUDA_VISIBLE_DEVICES'),'-1')
        self.wait_done()
        self.assertEqual(self.controller.model_info.get('family'),self.second.stem)
        self.assertEqual(os.environ.get('CUDA_VISIBLE_DEVICES'),original)


if __name__=='__main__':
    unittest.main()
