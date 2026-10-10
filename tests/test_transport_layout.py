from types import SimpleNamespace
from pathlib import Path
import unittest

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QSplitter, QVBoxLayout, QWidget
from ui.input import InputMixin
from ui.transport import TransportMixin


class Controls(InputMixin, QWidget, TransportMixin):
    def __init__(self):
        QWidget.__init__(self)
        noop = lambda *_args, **_kwargs: None
        self.settings = SimpleNamespace(value=lambda key, default: default)
        self.tracking_input = SimpleNamespace(progress_hover=noop, progress_leave=noop)
        self.canvas = SimpleNamespace(zoom_at=noop, reset_view=noop)
        for name in ('begin_timeline_seek', 'queue_seek_frame', 'commit_timeline_seek',
                     'seek_frame', 'close_current_bout', 'jump_edge', 'step_frame', 'toggle_play',
                     'reverse_playback_changed', 'playback_speed_changed', 'open_boutlist_dialog',
                     'open_video_dialog', 'open_csv_dialog', 'open_trk_dialog', 'save_current_annotations',
                     'save_edited_csv', 'sync_reverse_playback_state'):
            setattr(self, name, noop)
        self.panel = self._build_controls()


class TransportLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # Windows offscreen has no native font fallback; load the normal UI font.
        font_path = Path('C:/Windows/Fonts/segoeui.ttf')
        if font_path.is_file():
            font_id = QFontDatabase.addApplicationFont(str(font_path))
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                cls.app.setFont(QFont(families[0], 9))

    def setUp(self):
        self.controls = Controls()
        self.panel = self.controls.panel
        self.addCleanup(self.panel.close)
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.controls.deleteLater)
        self.roomy_width = 2 * max(self.panel.layout().itemAt(1).layout().itemAt(i).widget().minimumSizeHint().width() for i in (0, 2)) + 240
        self.panel.resize(self.roomy_width, 80)
        self.panel.show()
        self.app.processEvents()
        self.app.processEvents()

    def center(self):
        btn = self.controls.play_btn
        return btn.mapTo(self.panel, QPoint(btn.width() // 2, 0)).x()

    def test_six_digit_controls_fit_and_do_not_shift_transport(self):
        before = self.center()
        controls = self.controls
        controls.frame_spin.setRange(1, 999999)
        controls.frame_spin.setValue(999999)
        controls.frame_count_label.setText('/ 999999')
        self.app.processEvents()
        self.app.processEvents()
        self.assertGreaterEqual(controls.frame_spin.width(), controls.frame_spin.fontMetrics().horizontalAdvance('999999') + 18)
        self.assertGreaterEqual(controls.frame_count_label.width(), controls.frame_count_label.sizeHint().width())
        self.assertLessEqual(abs(self.center() - before), 1)
        self.assertLessEqual(abs(self.center() - self.panel.width() / 2), 1)

    def test_play_stays_centered_when_panel_resizes_with_room(self):
        for width in (self.roomy_width, self.roomy_width + 200, self.roomy_width + 400):
            self.panel.resize(width, 80)
            self.app.processEvents()
            self.app.processEvents()
            self.assertLessEqual(abs(self.center() - width / 2), 1)

    def test_compact_buttons_keep_full_labels(self):
        for btn in (self.controls.close_bout_btn, self.controls.save_current_btn, self.controls.save_btn):
            self.assertGreaterEqual(btn.width(), btn.fontMetrics().horizontalAdvance(btn.text()) + 16)
            self.assertEqual(btn.width(), max(45, btn.fontMetrics().horizontalAdvance(btn.text()) + 16))

    def test_narrow_layout_does_not_overlap_transport(self):
        self.panel.resize(1000, 80)
        self.app.processEvents()
        controls = self.controls
        buttons = [controls.frame_goto_btn, controls.first_btn, controls.prev_btn, controls.play_btn,
                   controls.next_btn, controls.last_btn, controls.loop_check]
        for left, right in zip(buttons, buttons[1:]):
            left_edge = left.mapTo(self.panel, QPoint(left.width(), 0)).x()
            right_edge = right.mapTo(self.panel, QPoint(0, 0)).x()
            self.assertLessEqual(left_edge, right_edge)

    def test_play_follows_video_center_when_side_panel_width_changes(self):
        controls = self.controls
        controls.sync_native_overlay_geometry = lambda: None
        host_layout = QVBoxLayout(controls)
        host_layout.setContentsMargins(0, 0, 0, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        controls.video_container = QWidget()
        controls.video_container.installEventFilter(controls)
        splitter.addWidget(controls.video_container)
        splitter.addWidget(QWidget())
        host_layout.addWidget(splitter, 1)
        host_layout.addWidget(self.panel)
        controls.resize(2100, 400)
        controls.show()
        self.addCleanup(controls.close)
        for video_width in (1300, 1500):
            splitter.setSizes([video_width, 2100 - video_width])
            for _ in range(4):
                self.app.processEvents()
            video = controls.video_container
            origin = self.panel.mapFromGlobal(video.mapToGlobal(QPoint(0, 0))).x()
            self.assertLessEqual(abs(self.center() - (origin + video.width() / 2)), 1)
        before = self.center()
        controls.frame_spin.setRange(1, 999999)
        controls.frame_spin.setValue(999999)
        controls.frame_count_label.setText('/ 999999')
        for _ in range(4):
            self.app.processEvents()
        self.assertLessEqual(abs(self.center() - before), 1)

    def test_delayed_reposition_ignores_destroyed_panel(self):
        from shiboken6 import delete
        other = Controls()
        delete(other.panel)
        other.position_play_button()
        delete(other)
