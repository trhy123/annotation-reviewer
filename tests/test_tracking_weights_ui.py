import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import numpy as np
from tracking.tracking_engine import TrackingEngine
import test_settings_roundtrip
from app.config import DEFAULT_COMMAND_PANEL_HEIGHT


class WeightGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tracking_test_support import accept_tracking_setup
        accept_tracking_setup(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        scope = test_settings_roundtrip.SettingsRoundtripTests.window(self,Path(folder.name)/'settings.ini')
        self.w = scope.__enter__()
        self.addCleanup(scope.__exit__,None,None,None)
        self.w._recovery_enabled = False
        self.w.session.set_video_info('weights.mp4',fps=25,total_frames=100,width=200,height=100)
        self.w.current_frame = 5
        self.w.canvas.set_image(QImage(200,100,QImage.Format.Format_RGB32))
        self.ctrl = self.w.tracking_controller
        self.panel = self.ctrl.panel

    def engine(self):
        self.ctrl.begin('Auto')
        image = np.full((100,200,3),90,np.uint8)
        image[42:58,52:68] = np.random.default_rng(123).integers(0,250,(16,16,3),dtype=np.uint8)
        self.ctrl.engine = TrackingEngine(image,5,dict(x=60,y=50,w=16,h=16),self.w.tracking_settings())
        self.ctrl.template_box = dict(self.ctrl.engine.box)
        self.w.update_tracking_controls()

    def test_command_panel_height_stays_fixed_across_pages_and_window_resizes(self):
        w = self.w
        self.assertEqual(w.operation_stash_btn.text(),'O')
        fixed_height = w.command_mode_tabs.height()
        self.assertEqual(fixed_height,DEFAULT_COMMAND_PANEL_HEIGHT)
        self.assertEqual(w.command_mode_tabs.minimumHeight(),fixed_height)
        self.assertEqual(w.command_mode_tabs.maximumHeight(),fixed_height)
        w.show()
        for height in (720,1000):
            w.resize(1250,height)
            for page in range(w.command_mode_tabs.count()):
                w.command_mode_tabs.setCurrentIndex(page)
                self.app.processEvents()
                self.assertEqual(w.command_mode_tabs.height(),fixed_height)
            w.command_mode_tabs.setCurrentWidget(self.panel)
            for page in range(self.panel.subtabs.count()):
                self.panel.subtabs.setCurrentIndex(page)
                self.app.processEvents()
                self.assertEqual(w.command_mode_tabs.height(),fixed_height)

    def test_calibrated_default_fixed_inputs_are_separate_and_persisted(self):
        self.assertEqual(self.panel.weight_mode.currentText(),'Calibrated')
        self.assertTrue(all(edit.isReadOnly() for edit in self.panel.weights))
        self.panel.weight_mode.setCurrentText('Fixed')
        self.panel.weights[0].setValue(60)
        priors = self.panel.fixed_weights
        self.assertEqual(priors[0],.6)
        self.panel.weight_mode.setCurrentText('Calibrated')
        self.engine()
        self.assertEqual(self.w.tracking_settings().weights,priors)
        self.panel.weight_mode.setCurrentText('Fixed')
        self.assertEqual(self.panel.weights[0].value(),60)
        self.assertIn('60.0',str(self.w.settings.value('tracking/fixed_weights')))
        self.assertEqual(self.w.settings.value('tracking/weight_mode'),'Fixed')

    def test_recalculation_requires_current_confirmed_position(self):
        self.engine()
        with patch.object(self.ctrl,'request') as request:
            self.w.current_frame = 6
            self.w.recalculate_tracking_weights()
            request.assert_not_called()
            self.w.current_frame = 5
            self.w.recalculate_tracking_weights()
            request.assert_called_once_with('weights',5)

    def test_background_draw_routes_without_annotation_and_esc_preserves_session(self):
        self.engine()
        marker = object()
        self.ctrl.buffer = marker
        try:
            with patch.object(self.ctrl,'status'),patch.object(self.ctrl,'pause'):
                self.panel.background.setChecked(True)
                self.assertEqual(self.w.pending_draw_context,'tracking_background')
                self.assertTrue(self.w.canvas.draw_mode)
                QTest.keyClick(self.w.canvas,Qt.Key.Key_Escape)
                self.assertFalse(self.panel.background.isChecked())
                self.assertFalse(self.w.canvas.draw_mode)
                self.assertIs(self.ctrl.buffer,marker)
                self.panel.background.setChecked(True)
                with patch.object(self.w,'recalculate_tracking_weights') as recalc:
                    self.w.handle_drawn_box(dict(x=155,y=50,w=30,h=40))
                recalc.assert_called_once()
                self.assertEqual(self.ctrl.background_box,dict(x=155,y=50,w=30,h=40))
                self.assertEqual(len(self.w.session.commands),0)
        finally:
            self.ctrl.buffer = None

    def test_overlap_does_not_replace_background_and_right_button_restores_auto(self):
        self.engine()
        with patch.object(self.w,'recalculate_tracking_weights'):
            self.w.set_tracking_background(dict(x=155,y=50,w=30,h=40))
            self.w.set_tracking_background(dict(x=60,y=50,w=30,h=40))
            self.assertEqual(self.ctrl.background_box['x'],155)
            self.w.clear_tracking_background()
            self.assertIsNone(self.ctrl.background_box)


if __name__ == '__main__':
    unittest.main()
