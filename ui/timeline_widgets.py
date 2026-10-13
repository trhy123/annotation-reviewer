from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QSlider, QStyle, QStyleOptionSlider, QWidget

from core.reviewer_core import safe_int


@dataclass
class _Band:
    first: int
    last: int
    x1: float
    x2: float
    y: int
    color: QColor
    width: int
    label: str


@dataclass
class _Symbol:
    frame: int
    text: str
    origins: list[QPointF]
    font: QFont
    color: QColor
    bounds: QRectF
    lower_bounds: QRectF | None = None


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
        self.extra_bands = []
        self.analysis_start: int | None = None
        self.analysis_end: int | None = None
        self.capture_frame: int | None = None
        self.camera_keyframes: list[int] = []
        self._dragging = False
        self._mark_target = None
        self._axis = None
        self._axis_size = None
        self._band_key = self._symbol_key = self._marks_key = None
        self._bands = []
        self._symbols = []
        self._marks_pixmap = None
        self._painted_layout = None
        self.rangeChanged.connect(self.invalidate_axis)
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

    def set_extra_bands(self, bands) -> None:
        self.extra_bands = [(list(ranges), tuple(color), int(offset)) for ranges, color, offset in bands]
        self.update()

    def track_rect(self) -> QRect:
        return QRect(0, 0, self.width(), max(1, self.height() // 2))

    def track_option(self) -> QStyleOptionSlider:
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        option.rect = self.track_rect()
        option.subControls = QStyle.SubControl.SC_SliderGroove | QStyle.SubControl.SC_SliderHandle
        return option

    def invalidate_axis(self, *_args) -> None:
        self._axis = None

    def resizeEvent(self, event) -> None:  # noqa: N802
        self.invalidate_axis()
        super().resizeEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange, QEvent.Type.LayoutDirectionChange):
            self.invalidate_axis()
        super().changeEvent(event)

    def axis_bounds(self) -> tuple[int, int]:
        if self._axis is None or self._axis_size != self.size():
            option = self.track_option()
            centers = []
            for frame in (self.minimum(), self.maximum()):
                option.sliderPosition = option.sliderValue = frame
                handle = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, option,
                                                     QStyle.SubControl.SC_SliderHandle, self)
                centers.append(handle.center().x())
            self._axis = tuple(sorted(centers))
            self._axis_size = self.size()
        return self._axis

    def x_for_frame(self, frame: int) -> float:
        left, right = self.axis_bounds()
        ratio = (int(frame) - self.minimum()) / max(1, self.maximum() - self.minimum())
        return left + ratio * (right - left)

    def frame_for_x(self, x: float) -> int:
        left, right = self.axis_bounds()
        ratio = min(1.0, max(0.0, (x - left) / max(1, right - left)))
        return int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def band_layout(self) -> list[_Band]:
        key = (self.axis_bounds(), self.minimum(), self.maximum(), self.height(),
               *(tuple(ranges) for ranges in (self.id_ranges, self.binding_ranges, self.review_ranges,
                   self.target_ranges, self.source_ranges, self.overlap_ranges, self.match_auto_ranges,
                   self.match_manual_ranges, self.match_overlap_ranges, self.event_ranges)),
               tuple((tuple(ranges), rgb, offset) for ranges, rgb, offset in self.extra_bands))
        if key == self._band_key:
            return self._bands
        bands = []
        center = self.height() // 2
        minimum_frame, maximum_frame = self.minimum(), self.maximum()
        left, right = self.axis_bounds()
        scale = (right-left)/max(1, maximum_frame-minimum_frame)

        def add(ranges, rgb, offset, width=5, minimum=0):
            color = QColor(*rgb)
            for values in ranges:
                first, last = sorted((int(values[0]), int(values[1])))
                first, last = max(minimum_frame, first), min(maximum_frame, last)
                if first > last:
                    continue
                x1, x2 = left+(first-minimum_frame)*scale, left+(last-minimum_frame)*scale
                if x2-x1 < minimum:
                    mid = (x1+x2)/2
                    x1, x2 = mid-minimum, mid+minimum
                label = str(values[3]) if len(values) > 3 else ''
                bands.append(_Band(first, last, x1, x2, center+offset, color, width, label))

        add(self.id_ranges, (255, 225, 0), 3, width=4, minimum=3)
        for binding in self.binding_ranges:
            add([binding], binding[2], 3, minimum=4)
        for review in self.review_ranges:
            add([review], review[2], -1, width=4)
        add(self.target_ranges, (70, 140, 255), 10)
        add(self.source_ranges, (40, 210, 80), 15)
        add(self.overlap_ranges, (255, 40, 40), 20, minimum=5)
        add(self.match_auto_ranges, (150, 180, 220), 10)
        add(self.match_manual_ranges, (150, 220, 150), 15)
        add(self.match_overlap_ranges, (220, 180, 180), 20, minimum=5)
        event_styles = {
            'noncaptor_engagement': ((120, 200, 255), 10),
            'conspecific_interference': ((255, 150, 40), 15),
            'bee_slip': ((40, 200, 90), 10),
            'loss_or_blur': ((235, 55, 55), 15),
        }
        for event_type, (rgb, offset) in event_styles.items():
            add([event for event in self.event_ranges if event[2] == event_type], rgb, offset)
        for ranges, rgb, offset in self.extra_bands:
            add(ranges, rgb, offset, minimum=1)
        self._band_key, self._bands = key, bands
        return bands

    def symbol_layout(self) -> list[_Symbol]:
        key = (self.axis_bounds(), self.minimum(), self.maximum(), self.height(), self.font().toString(),
               self.analysis_start, self.analysis_end, self.capture_frame, tuple(self.camera_keyframes))
        if key == self._symbol_key:
            return self._symbols
        symbols = []
        center = self.height() // 2
        base_font = self.font()

        def add(frame, text, offsets, y, rgb, font=base_font, lower=False):
            if frame is None or not self.minimum() <= frame <= self.maximum():
                return
            x = self.x_for_frame(frame)
            origins = [QPointF(x+offset, y) for offset in offsets]
            metrics = QFontMetrics(font)
            glyph = QRectF(metrics.boundingRect(text))
            bounds = glyph.translated(origins[0])
            for origin in origins[1:]:
                bounds = bounds.united(glyph.translated(origin))
            lower_bounds = None
            if lower:
                lower_glyph = QRectF(metrics.tightBoundingRect(text))
                lower_bounds = lower_glyph.translated(origins[0].x(), center)
                for origin in origins[1:]:
                    lower_bounds = lower_bounds.united(lower_glyph.translated(origin.x(), center))
            symbols.append(_Symbol(frame, text, origins, font, QColor(*rgb), bounds, lower_bounds))

        add(self.analysis_start, '【', (-10, -9, -8), center-13, (0, 0, 0), lower=True)
        add(self.analysis_end, '】', (-3, -2, -1), center-13, (0, 0, 0), lower=True)
        add(self.capture_frame, '↑', (-2, -1), center, (255, 90, 0))
        camera_font = QFont(base_font)
        camera_font.setBold(True)
        camera_font.setPointSize(max(10, base_font.pointSize()+2))
        for frame in self.camera_keyframes:
            add(frame, '+', (-5,), center, (30, 130, 255), camera_font)
        self._symbol_key, self._symbols = key, symbols
        return symbols

    def mark_frame_at(self, pos) -> int | None:
        symbols = self.symbol_layout()
        for symbol in reversed(symbols):
            if symbol.bounds.adjusted(-2, -2, 2, 2).contains(pos):
                return symbol.frame
            if (symbol.lower_bounds is not None and not self.track_rect().contains(pos.toPoint())
                    and symbol.lower_bounds.adjusted(-2, -2, 2, 2).contains(pos)):
                return symbol.frame
        bands = self.band_layout()
        nearby = [(abs(pos.y()-band.y), i, band) for i, band in enumerate(bands)
                  if abs(pos.y()-band.y) <= 4]
        if nearby:
            distance = min(row[0] for row in nearby)
            nearby = [row for row in nearby if row[0] == distance]
            for _, _, band in reversed(nearby):
                if band.x1 <= pos.x() <= band.x2:
                    return max(band.first, min(band.last, self.frame_for_x(pos.x())))
        if self.track_rect().contains(pos.toPoint()):
            return None  # Empty upper track positions are free seeks, never snaps.
        snaps = []
        for _, i, band in nearby:
            for frame in (band.first, band.last):
                snaps.append((round(abs(pos.x()-self.x_for_frame(frame)), 6), abs(frame-self.value()), frame, -i))
        if not nearby:
            for i, symbol in enumerate(symbols):
                if symbol.bounds.top()-2 <= pos.y() <= symbol.bounds.bottom()+2:
                    snaps.append((round(abs(pos.x()-self.x_for_frame(symbol.frame)), 6),
                                  abs(symbol.frame-self.value()), symbol.frame, -i))
        if snaps:
            best = min(snaps)
            if best[0] <= 12:
                return best[2]
        lower_snaps = [(round(abs(pos.x()-self.x_for_frame(symbol.frame)), 6),
                        abs(symbol.frame-self.value()), symbol.frame, -i)
                       for i, symbol in enumerate(symbols) if symbol.lower_bounds is not None
                       and symbol.lower_bounds.top()-2 <= pos.y() <= symbol.lower_bounds.bottom()+2]
        if lower_snaps:
            best = min(lower_snaps)
            if best[0] <= 12:
                return best[2]
        return None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position()
        self._mark_target = self.mark_frame_at(pos)
        self._dragging = self._mark_target is None and self.track_rect().contains(pos.toPoint())
        if self._mark_target is not None or self._dragging:
            frame = self.frame_for_x(pos.x()) if self._dragging else self._mark_target
            self.seekStarted.emit()
            self.setValue(frame)
            self.seekRequested.emit(frame)
        event.accept()  # QSlider's default handler also seeks on lower whitespace.

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            if self._dragging:
                frame = self.frame_for_x(event.position().x())
                self.setValue(frame)
                self.seekRequested.emit(frame)
            event.accept()
            return
        self.frameHovered.emit(self.frame_for_x(event.position().x()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.hoverLeft.emit()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self._dragging or self._mark_target is not None:
                frame = self.frame_for_x(event.position().x()) if self._dragging else self._mark_target
                self._dragging = False
                self._mark_target = None
                self.setValue(frame)
                self.seekCommitted.emit(frame)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        option = self.track_option()
        painter.save()
        painter.setClipRect(option.rect)
        self.style().drawComplexControl(QStyle.ComplexControl.CC_Slider, option, painter, self)
        painter.restore()
        if self.maximum() <= self.minimum():
            return
        bands, symbols = self.band_layout(), self.symbol_layout()
        dpr = self.devicePixelRatioF()
        key = (id(bands), id(symbols), self.size(), self.font().toString(), dpr,
               self.minimum(), self.maximum())
        if key != self._marks_key:
            layer = QPixmap(math.ceil(self.width()*dpr), math.ceil(self.height()*dpr))
            layer.setDevicePixelRatio(dpr)
            layer.fill(Qt.GlobalColor.transparent)
            layer_painter = QPainter(layer)
            layer_painter.setFont(self.font())
            self.paint_marks(layer_painter, bands, symbols)
            layer_painter.end()
            self._marks_pixmap, self._marks_key = layer, key
            self._painted_layout = (bands, symbols)  # Keep identities valid until the next layer is built.
        painter.drawPixmap(0, 0, self._marks_pixmap)

    def paint_marks(self, painter, bands, symbols) -> None:
        span = max(1, self.maximum()-self.minimum())
        raw_major = max(1, span//5)
        magnitude = 10**int(math.floor(math.log10(raw_major)))
        major_step = min([1, 2, 5, 10], key=lambda m: abs(m*magnitude-raw_major))*magnitude
        minor_step = max(1, major_step//5)
        painter.setPen(QPen(QColor(190, 190, 190), 1))
        base_font = painter.font()
        major_font = QFont(base_font)
        major_font.setBold(True)
        start_tick = (self.minimum()//minor_step)*minor_step
        for frame in range(max(self.minimum(), start_tick), self.maximum()+1, minor_step):
            x = round(self.x_for_frame(frame))
            major = ((frame-self.minimum()) % major_step == 0) or frame in (self.minimum(), self.maximum())
            painter.drawLine(x, 2 if major else 8, x, 14)
            painter.setFont(major_font if major else base_font)
            painter.drawText(x-16, 23, str(frame))
        for symbol in symbols:
            painter.setFont(symbol.font)
            painter.setPen(QPen(symbol.color, 2))
            for origin in symbol.origins:
                painter.drawText(origin, symbol.text)
        binding_font = QFont(base_font)
        binding_font.setBold(False)
        binding_font.setPointSize(max(6, base_font.pointSize()-1))
        metrics = QFontMetrics(binding_font)
        label_right = -100000
        for band in bands:
            painter.setPen(QPen(band.color, band.width))
            painter.drawLine(QPointF(band.x1, band.y), QPointF(band.x2, band.y))
            if band.label:
                width = metrics.horizontalAdvance(band.label)
                left = (band.x1+band.x2-width)/2
                if left >= label_right+3:
                    painter.setFont(binding_font)
                    painter.setPen(QPen(QColor(0, 0, 0), 1))
                    painter.drawText(QPointF(left, self.height()//2-1), band.label)
                    label_right = left+width
