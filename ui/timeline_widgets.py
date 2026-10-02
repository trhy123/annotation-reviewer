from __future__ import annotations

import math
from collections.abc import Iterable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QSlider, QWidget

from core.reviewer_core import safe_int


class SeekSlider(QSlider):
    seekStarted = Signal()
    seekRequested = Signal(int)
    seekCommitted = Signal(int)
    frameHovered = Signal(int)
    hoverLeft = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.id_ranges: list[tuple[int, int]] = []
        self.target_ranges: list[tuple[int, int]] = []
        self.source_ranges: list[tuple[int, int]] = []
        self.overlap_ranges: list[tuple[int, int]] = []
        self.binding_ranges: list[tuple[int, int, tuple[int, int, int], str]] = []
        self.review_ranges: list[tuple[int, int, tuple[int, int, int]]] = []
        self.match_auto_ranges: list[tuple[int, int]] = []
        self.match_manual_ranges: list[tuple[int, int]] = []
        self.match_overlap_ranges: list[tuple[int, int]] = []
        self.event_ranges: list[tuple[int, int, str]] = []
        self.analysis_start: int | None = None
        self.analysis_end: int | None = None
        self.capture_frame: int | None = None
        self.camera_keyframes: list[int] = []
        self._dragging = False
        self.setMouseTracking(True)

    def set_marks(
        self,
        *,
        id_ranges: list[tuple[int, int]],
        analysis_start: int | None,
        analysis_end: int | None,
        capture_frame: int | None,
        target_ranges: list[tuple[int, int]] | None = None,
        source_ranges: list[tuple[int, int]] | None = None,
        overlap_ranges: list[tuple[int, int]] | None = None,
        camera_keyframes: Iterable[int] | None = None,
        binding_ranges: list[tuple[int, int, tuple[int, int, int], str]] | None = None,
        review_ranges: list[tuple[int, int, tuple[int, int, int]]] | None = None,
        match_auto_ranges: list[tuple[int, int]] | None = None,
        match_manual_ranges: list[tuple[int, int]] | None = None,
        match_overlap_ranges: list[tuple[int, int]] | None = None,
        event_ranges: list[tuple[int, int, str]] | None = None,
    ) -> None:
        self.id_ranges = list(id_ranges)
        self.target_ranges = list(target_ranges or [])
        self.source_ranges = list(source_ranges or [])
        self.overlap_ranges = list(overlap_ranges or [])
        self.binding_ranges = list(binding_ranges or [])
        self.review_ranges = list(review_ranges or [])
        self.match_auto_ranges = list(match_auto_ranges or [])
        self.match_manual_ranges = list(match_manual_ranges or [])
        self.match_overlap_ranges = list(match_overlap_ranges or [])
        self.event_ranges = list(event_ranges or [])
        self.analysis_start = analysis_start
        self.analysis_end = analysis_end
        self.capture_frame = capture_frame
        self.camera_keyframes = sorted({int(frame) for frame in (camera_keyframes or []) if safe_int(frame, None) is not None})
        self.update()

    def frame_for_x(self, x: int) -> int:
        ratio = min(1.0, max(0.0, (int(x) - 10) / max(1, self.width() - 20)))
        return int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self.seekStarted.emit()
            frame = self.frame_for_x(int(event.position().x()))
            self.setValue(frame)
            self.seekRequested.emit(frame)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            frame = self.frame_for_x(int(event.position().x()))
            self.setValue(frame)
            self.seekRequested.emit(frame)
            event.accept()
            return
        self.frameHovered.emit(self.frame_for_x(int(event.position().x())))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.hoverLeft.emit()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            frame = self.frame_for_x(int(event.position().x()))
            self.setValue(frame)
            self.seekCommitted.emit(frame)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self.maximum() <= self.minimum():
            return
        painter = QPainter(self)
        left = 10
        right = self.width() - 10
        center_y = self.height() // 2

        def x_for_frame(frame: int) -> int:
            ratio = (int(frame) - self.minimum()) / max(1, self.maximum() - self.minimum())
            return int(left + ratio * max(1, right - left))

        span = max(1, self.maximum() - self.minimum())
        raw_major = max(1, span // 5)
        magnitude = 10 ** int(math.floor(math.log10(raw_major))) if raw_major > 0 else 1
        major_step = min([1, 2, 5, 10], key=lambda m: abs(m * magnitude - raw_major)) * magnitude
        minor_step = max(1, major_step // 5)
        painter.setPen(QPen(QColor(190, 190, 190), 1))
        start_tick = (self.minimum() // minor_step) * minor_step
        base_font = painter.font()
        major_font = QFont(base_font)
        major_font.setBold(True)
        label_y = 23
        for frame in range(max(self.minimum(), start_tick), self.maximum() + 1, minor_step):
            x = x_for_frame(frame)
            is_major = ((frame - self.minimum()) % major_step == 0) or frame == self.minimum() or frame == self.maximum()
            top = 2 if is_major else 8
            painter.drawLine(x, top, x, 14)
            painter.setFont(major_font if is_major else base_font)
            painter.drawText(x - 16, label_y, str(int(frame)))
        painter.setFont(base_font)

        if self.analysis_start is not None:
            x = x_for_frame(self.analysis_start)
            painter.setPen(QPen(QColor(0, 0, 0), 2))
            painter.drawText(x - 10, center_y - 13, "【")
            painter.drawText(x - 9, center_y - 13, "【")
            painter.drawText(x - 8, center_y - 13, "【")
        if self.analysis_end is not None:
            x = x_for_frame(self.analysis_end)
            painter.setPen(QPen(QColor(0, 0, 0), 2))
            painter.drawText(x - 3, center_y - 13, "】")
            painter.drawText(x - 2, center_y - 13, "】")
            painter.drawText(x - 1, center_y - 13, "】")
        if self.capture_frame is not None:
            x = x_for_frame(self.capture_frame)
            painter.setPen(QPen(QColor(255, 90, 0), 2))
            painter.drawText(x - 2, center_y + 0, "↑")
            painter.drawText(x - 1, center_y + 0, "↑")
        if self.camera_keyframes:
            cam_font = QFont(base_font)
            cam_font.setBold(True)
            cam_font.setPointSize(max(10, int(base_font.pointSize()) + 2))
            painter.setFont(cam_font)
            painter.setPen(QPen(QColor(30, 130, 255), 2))
            for frame in self.camera_keyframes:
                x = x_for_frame(frame)
                painter.drawText(x - 5, center_y + 0, "+")
            painter.setFont(base_font)
        painter.setPen(QPen(QColor(255, 225, 0), 4))
        min_yellow_px = 3
        for start, end in self.id_ranges:
            x1 = x_for_frame(start)
            x2 = x_for_frame(end)
            if abs(x2 - x1) < min_yellow_px:
                mid = int((x1 + x2) / 2)
                x1, x2 = mid - min_yellow_px, mid + min_yellow_px
            painter.drawLine(x1, center_y + 3, x2, center_y + 3)
        min_binding_px = 4
        binding_font = QFont(base_font)
        binding_font.setBold(False)
        binding_font.setPointSize(max(6, int(base_font.pointSize()) - 1))
        binding_metrics = QFontMetrics(binding_font)
        last_binding_label_right = -100000
        for binding in self.binding_ranges:
            start, end, rgb = binding[:3]
            label = str(binding[3]) if len(binding) > 3 else ""
            x1 = x_for_frame(start)
            x2 = x_for_frame(end)
            if abs(x2 - x1) < min_binding_px:
                mid = int((x1 + x2) / 2)
                x1, x2 = mid - min_binding_px, mid + min_binding_px
            painter.setPen(QPen(QColor(int(rgb[0]), int(rgb[1]), int(rgb[2])), 5))
            painter.drawLine(x1, center_y + 3, x2, center_y + 3)
            if label:
                label_width = binding_metrics.horizontalAdvance(label)
                label_left = int((x1 + x2 - label_width) / 2)
                if label_left >= last_binding_label_right + 3:
                    painter.setFont(binding_font)
                    painter.setPen(QPen(QColor(0, 0, 0), 1))
                    painter.drawText(label_left, center_y - 1, label)
                    painter.setFont(base_font)
                    last_binding_label_right = label_left + label_width
        for start, end, rgb in self.review_ranges:
            x1 = x_for_frame(start)
            x2 = x_for_frame(end)
            painter.setPen(
                QPen(QColor(int(rgb[0]), int(rgb[1]), int(rgb[2])), 4)
            )
            painter.drawLine(x1, center_y - 1, x2, center_y - 1)
        painter.setPen(QPen(QColor(70, 140, 255), 5))  # Target ID
        for start, end in self.target_ranges:
            painter.drawLine(x_for_frame(start), center_y + 10, x_for_frame(end), center_y + 10)
        painter.setPen(QPen(QColor(40, 210, 80), 5))  # Source ID
        for start, end in self.source_ranges:
            painter.drawLine(x_for_frame(start), center_y + 15, x_for_frame(end), center_y + 15)
        painter.setPen(QPen(QColor(255, 40, 40), 5))  # Intersection
        min_red_px = 5
        for start, end in self.overlap_ranges:
            x1 = x_for_frame(start)
            x2 = x_for_frame(end)
            if abs(x2 - x1) < min_red_px:
                mid = int((x1 + x2) / 2)
                x1, x2 = mid - min_red_px, mid + min_red_px
            painter.drawLine(x1, center_y + 20, x2, center_y + 20)
        painter.setPen(QPen(QColor(150, 180, 220), 5))  # Matched auto IDs
        for start, end in self.match_auto_ranges:
            painter.drawLine(x_for_frame(start), center_y + 10, x_for_frame(end), center_y + 10)
        painter.setPen(QPen(QColor(150, 220, 150), 5))  # Matched manual IDs
        for start, end in self.match_manual_ranges:
            painter.drawLine(x_for_frame(start), center_y + 15, x_for_frame(end), center_y + 15)
        painter.setPen(QPen(QColor(220, 180, 180), 5))  # Intersection
        for start, end in self.match_overlap_ranges:
            x1 = x_for_frame(start)
            x2 = x_for_frame(end)
            if abs(x2 - x1) < min_red_px:
                mid = int((x1 + x2) / 2)
                x1, x2 = mid - min_red_px, mid + min_red_px
            painter.drawLine(x1, center_y + 20, x2, center_y + 20)
        event_styles = {
            "noncaptor_engagement": (QColor(120, 200, 255), center_y + 10),
            "conspecific_interference": (QColor(255, 150, 40), center_y + 15),
            "bee_slip": (QColor(40, 200, 90), center_y + 10),
            "loss_or_blur": (QColor(235, 55, 55), center_y + 15),
        }
        # Lower-priority ranges are painted first so overlapping higher-priority
        # events remain visible on the shared two-row timeline.
        for event_type in (
            "noncaptor_engagement",
            "conspecific_interference",
            "bee_slip",
            "loss_or_blur",
        ):
            color, y = event_styles[event_type]
            painter.setPen(QPen(color, 5))
            for start, end, candidate_type in self.event_ranges:
                if str(candidate_type) == event_type:
                    painter.drawLine(x_for_frame(start), y, x_for_frame(end), y)
