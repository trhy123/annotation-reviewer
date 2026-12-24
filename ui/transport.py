from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import Qt
from ui.widgets import QAction
from ui.widgets import QCheckBox
from PySide6.QtWidgets import QFrame
from PySide6.QtWidgets import QHBoxLayout
from ui.widgets import QLabel
from ui.widgets import QMenu
from ui.widgets import PlaybackButton, QPushButton
from PySide6.QtWidgets import QSizePolicy
from ui.widgets import QToolButton
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from ui.timeline_widgets import SeekSlider
from ui.widgets import QComboBox, FrameTimeEdit
from media.video_timeline import format_video_time
from ui.help_text import help_message, set_help


class TransportMixin:
    def _build_controls(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 2, 8, 0)
        layout.setSpacing(1)
        self.slider = SeekSlider()
        self.slider.setRange(1, 1)
        self.slider.setMinimumHeight(50)
        self.slider.setMaximumHeight(54)
        self.slider.seekStarted.connect(self.begin_timeline_seek)
        self.slider.seekRequested.connect(self.queue_seek_frame)
        self.slider.seekCommitted.connect(self.commit_timeline_seek)
        self.slider.frameHovered.connect(self.tracking_input.progress_hover)
        self.slider.hoverLeft.connect(self.tracking_input.progress_leave)
        from ui.seek_thumbnail import SeekThumbnailController
        self.seek_thumbnail=SeekThumbnailController(self)
        self.slider.frameHovered.connect(self.seek_thumbnail.hover)
        self.slider.hoverLeft.connect(self.seek_thumbnail.hide)
        self.slider.seekRequested.connect(self.seek_thumbnail.hover)
        self.slider.seekCommitted.connect(lambda _frame:self.seek_thumbnail.hide())
        layout.addWidget(self.slider)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        left_panel = QWidget()
        left_row = QHBoxLayout(left_panel)
        left_row.setContentsMargins(0, 0, 0, 0)
        left_row.setSpacing(6)

        self.frame_spin = FrameTimeEdit(self.frame_elapsed_seconds, self.elapsed_seconds_to_frame,
            lambda: getattr(self, '_navigation_duration_seconds', 0) >= 3600)
        self.frame_spin.setRange(1, 1)
        self.frame_spin.setBaseMinimumWidth(42)
        def resize_frame_input(*_args):
            width = max(42, self.frame_spin.fontMetrics().horizontalAdvance(self.frame_spin.text()) + 18)
            self.frame_spin.setMinimumWidth(width)
            self.frame_spin.setPreferredWidth(width)
        self.frame_spin.textChanged.connect(resize_frame_input)
        resize_frame_input()
        self.frame_spin.editingFinished.connect(lambda: self.seek_frame(self.frame_spin.value()))
        self.frame_count_label = QLabel(tr("/ 1"))
        set_help(self.frame_count_label, help_message('transport.frame_count', v0=1))
        self.frame_count_label.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.frame_goto_btn = QPushButton(tr("Goto"))
        self.frame_goto_btn.setFixedWidth(45)
        self.frame_goto_btn.clicked.connect(lambda: self.seek_frame(self.frame_spin.value()))
        self.mouse_label = QLabel(tr("x_px: -, y_px: -"))
        self.mouse_label.setFixedWidth(135)
        self.mouse_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.close_bout_btn = QPushButton(tr("Close"))
        self.close_bout_btn.clicked.connect(self.close_current_bout)
        self.frame_units_combo = QComboBox()
        self.frame_units_combo.addItem('Frame:', 'frame')
        self.frame_units_combo.addItem('Time:', 'time')
        self.frame_units_combo.setCurrentIndex(max(0, self.frame_units_combo.findData(str(self.settings.value('ui/timeline_units', 'frame')))))
        self.frame_units_combo.currentIndexChanged.connect(self.update_navigation_units)
        self.frame_units_combo.currentIndexChanged.connect(lambda *_: self.schedule_settings_dirty_state())
        left_row.addWidget(self.frame_units_combo)
        left_row.addWidget(self.frame_spin)
        left_row.addWidget(self.frame_count_label)
        left_row.addWidget(self.frame_goto_btn)
        left_row.addStretch(1)
        self.update_navigation_units()
        row.addWidget(left_panel, 1)

        transport_panel = QWidget()
        transport = QHBoxLayout(transport_panel)
        transport.setContentsMargins(0, 0, 0, 0)
        transport.setSpacing(6)
        self.first_btn = PlaybackButton(tr("|◀"))
        self.prev_btn = QPushButton(tr("<"))
        self.play_btn = PlaybackButton(tr("▷"))
        self.next_btn = QPushButton(tr(">"))
        self.last_btn = PlaybackButton(tr("▶|"))
        self.first_btn.clicked.connect(lambda: self.jump_edge(first=True))
        self.last_btn.clicked.connect(lambda: self.jump_edge(first=False))
        self.prev_btn.clicked.connect(lambda: self.step_frame(-1))
        self.play_btn.clicked.connect(self.toggle_play)
        self.next_btn.clicked.connect(lambda: self.step_frame(1))
        self.play_btn.setFixedSize(50, 30)
        self.play_btn.setStyleSheet("border-radius: 25px; font-size: 24px; font-weight: 900; padding-bottom: 2px;")
        for btn in [self.first_btn, self.prev_btn, self.next_btn, self.last_btn]:
            btn.setFixedWidth(30)
        for btn in [self.first_btn, self.prev_btn, self.play_btn, self.next_btn, self.last_btn]:
            transport.addWidget(btn)
        row.addWidget(transport_panel)

        right_panel = QWidget()
        right_row = QHBoxLayout(right_panel)
        right_row.setContentsMargins(0, 0, 0, 0)
        right_row.setSpacing(6)
        self.loop_check = QCheckBox(tr("Loop"))
        self.loop_check.setChecked(str(self.settings.value("playback/loop", "1")).lower() not in {"0", "false", "no"})
        right_row.addWidget(self.loop_check)
        self.reverse_play_check = QCheckBox(tr("Reverse"))
        self.reverse_play_check.setChecked(str(self.settings.value("playback/reverse", "0")).lower() in {"1", "true", "yes"})
        self.reverse_play_check.stateChanged.connect(self.reverse_playback_changed)
        right_row.addWidget(self.reverse_play_check)
        self.speed_combo = QComboBox()
        self.speed_combo.setEditable(True)
        self.speed_combo.setFixedWidth(70)
        self.speed_combo.addItems(["0.1", "0.25", "0.5", "0.75", "1", "2", "3", "4"])
        self.speed_combo.setCurrentText(str(self.settings.value("playback/default_speed", "1")))
        self.speed_combo.currentTextChanged.connect(self.playback_speed_changed)
        right_row.addWidget(QLabel(tr("Speed:")))
        right_row.addWidget(self.speed_combo)

        self.zoom_out_btn = QPushButton(tr("-"))
        self.zoom_in_btn = QPushButton(tr("+"))
        self.zoom_reset_btn = QPushButton(tr("R"))
        self.zoom_out_btn.clicked.connect(lambda: self.canvas.zoom_at(1 / 1.2))
        self.zoom_in_btn.clicked.connect(lambda: self.canvas.zoom_at(1.2))
        self.zoom_reset_btn.clicked.connect(self.canvas.reset_view)
        for btn in [self.zoom_out_btn, self.zoom_in_btn, self.zoom_reset_btn]:
            btn.setFixedWidth(24)
        right_row.addWidget(QLabel(tr("Zoom:")))
        right_row.addWidget(self.zoom_out_btn)
        right_row.addWidget(self.zoom_in_btn)
        right_row.addWidget(self.zoom_reset_btn)
        right_row.addStretch(1)

        from ui.reviewer_ai import show_assistant
        self.ai_btn = QPushButton("AI")
        self.ai_btn.setProperty("reviewerLocalOnly", True)
        self.ai_btn.setFixedWidth(self.ai_btn.fontMetrics().horizontalAdvance("AI") + 14)
        self.ai_btn.clicked.connect(lambda: show_assistant(self))
        right_row.addWidget(self.ai_btn)

        self.open_files_btn = QToolButton()
        self.open_files_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.open_files_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.open_boutlist_action = QAction(tr("Open Boutlist"), self.open_files_btn)
        self.open_video_action = QAction(tr("Open Video"), self.open_files_btn)
        self.open_annotation_action = QAction(tr("Open Annotation"), self.open_files_btn)
        self.open_import_action = QAction(tr("Import annotations"), self.open_files_btn)
        self.open_boutlist_action.triggered.connect(self.open_boutlist_dialog)
        self.open_video_action.triggered.connect(self.open_video_dialog)
        self.open_annotation_action.triggered.connect(self.open_annotation_dialog)
        self.open_import_action.triggered.connect(self.open_import_dialog)
        self.open_review_queue_action = QAction(tr("Open Review queue"), self.open_files_btn)
        self.open_review_queue_action.triggered.connect(self.open_review_queue_dialog)
        open_menu = QMenu(self.open_files_btn)
        open_menu.addAction(self.open_video_action)
        open_menu.addAction(self.open_annotation_action)
        open_menu.addAction(self.open_import_action)
        open_menu.addAction(self.open_review_queue_action)
        self.open_files_btn.setMenu(open_menu)
        self.open_files_btn.setDefaultAction(self.open_boutlist_action)
        self.save_current_btn = QPushButton(tr("Save"))
        self.save_current_btn.clicked.connect(self.save_current_annotations)
        self.save_btn = QPushButton(tr("Save as"))
        self.save_btn.clicked.connect(self.save_annotations_as)
        for btn in (self.close_bout_btn, self.save_current_btn, self.save_btn):
            btn.setFixedWidth(max(45, btn.fontMetrics().horizontalAdvance(btn.text()) + 16))
        self.open_files_btn.setFixedHeight(self.save_btn.sizeHint().height())
        for btn in [self.open_files_btn, self.close_bout_btn, self.save_current_btn, self.save_btn]:
            right_row.addWidget(btn)
        row.addWidget(right_panel, 1)
        layout.addLayout(row)
        self._transport_panel = panel
        self._transport_row = row
        panel.installEventFilter(self)
        panel.setMaximumHeight(80)
        self.sync_reverse_playback_state()
        return panel

    def frame_elapsed_seconds(self, frame):
        return max(0., self.frame_to_video_pts(frame)-self.frame_to_video_pts(1))

    def elapsed_seconds_to_frame(self, seconds):
        return self.video_pts_to_frame(seconds+self.frame_to_video_pts(1), nearest=True)

    def update_navigation_units(self, *_args):
        total = max(1, self.slider.maximum())
        last = self.frame_elapsed_seconds(total)
        step = (last-self.frame_elapsed_seconds(total-1)) if total > 1 else 0.
        self._navigation_duration_seconds = (last+(step if step > 0 else 1/max(1.,float(self.session.fps or 25)))) if self.session.video_path or total > 1 else 0.
        time_mode = self.frame_units_combo.currentData() == 'time'
        self.frame_spin.set_time_mode(time_mode)
        count = format_video_time(self._navigation_duration_seconds, show_hours=self._navigation_duration_seconds >= 3600) if time_mode else str(total)
        self.frame_count_label.setText(tr('/ {v0}', v0=count))
        self.slider.set_time_axis(time_mode, self.frame_elapsed_seconds, self.elapsed_seconds_to_frame,
                                  show_hours=self._navigation_duration_seconds >= 3600)

    def separator(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        return line
