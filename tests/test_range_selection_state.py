import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from unittest.mock import patch

import pandas as pd
from PySide6.QtWidgets import QApplication
from ui.window import MainWindow


class RangeSelectionStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.w = MainWindow()
        self.w._recovery_enabled = False
        self.w.session.set_video_info('range-test.mp4', fps=25, total_frames=20, width=100, height=100)
        self.w.session.base_df = pd.DataFrame([
            dict(frame=5, track_id=1, x=20, y=20, w=5, h=5, **{'class': 'bee'})])
        self.w.session.rebuild()
        self.w.current_frame = 5
        self.w.manual_points_by_frame = {5: [dict(name='manual', frame=5, point_order=0, x=70, y=70)]}

    def tearDown(self):
        self.w.session.dirty = False
        self.w.recovery_timer.stop()
        self.w.recovery_debounce_timer.stop()
        self.w.close()
        self.app.processEvents()

    def test_selection_keeps_all_frames_for_auto_manual_and_empty_matches(self):
        for checked in (True, False):
            for center in (20, 70, 95):
                with self.subTest(checked=checked, center=center), \
                     patch.object(self.w, 'show_frame'), \
                     patch.object(self.w, 'request_selection_indicator'):
                    self.w.set_widget_value_quietly(self.w.all_frames_check, checked)
                    self.w.start_box_range_select()
                    self.w.select_boxes_in_video_rect(dict(x=center, y=center, w=10, h=10))
                    self.w.exit_box_range_select()
                    self.assertEqual(self.w.all_frames_check.isChecked(), checked)

    def test_cancel_and_button_exit_keep_all_frames(self):
        for checked in (True, False):
            for cancel in ('button', 'right', 'escape'):
                with self.subTest(checked=checked, cancel=cancel):
                    self.w.set_widget_value_quietly(self.w.all_frames_check, checked)
                    self.w.start_box_range_select()
                    if cancel == 'button':
                        self.w.choose_range_btn.setChecked(False)
                        self.w.start_box_range_select()
                    elif cancel == 'right':
                        self.w.apply_current_pending_operation()
                    else:
                        self.w.cancel_pending_modes()
                    self.assertEqual(self.w.all_frames_check.isChecked(), checked)

    def test_turning_off_all_frames_replaces_automatic_range_and_keeps_typed_range(self):
        from PySide6.QtTest import QTest
        w = self.w
        w.selected_track_ids = {1}
        w.all_frames_check.setChecked(True)
        w.current_frame = 8
        w.all_frames_check.setChecked(False)
        self.assertEqual(w.range_edit.text(), '8')
        w.range_edit.selectAll()
        QTest.keyClicks(w.range_edit, '6-9')
        self.assertTrue(w.range_edit.isModified())
        w.all_frames_check.setChecked(True)
        w.current_frame = 10
        w.all_frames_check.setChecked(False)
        self.assertEqual(w.range_edit.text(), '6-9')


if __name__ == '__main__':
    unittest.main()
