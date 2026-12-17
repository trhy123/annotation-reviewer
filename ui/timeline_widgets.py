from __future__ import annotations
from app.i18n import tr

import math
from collections.abc import Iterable
from dataclasses import dataclass, replace

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap, QPalette
from PySide6.QtWidgets import QSlider, QStyle, QStyleOptionSlider, QWidget

from core.reviewer_core import safe_int
from media.video_timeline import format_video_time
from ui.tables import id_text_outline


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
    label_color: QColor | None = None
    highlighted: bool = False
    fragmented: bool = False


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
        self.id_coverage=[]
        self.id_segments=[]
        self.merge_id_segments=[]
        self.target_ranges: list[tuple[int, int]] = []
        self.source_ranges: list[tuple[int, int]] = []
        self.overlap_ranges: list[tuple[int, int]] = []
        self.merge_candidates = []
        self.binding_ranges: list[tuple[int, int, tuple[int, int, int], str]] = []
        self.review_ranges: list[tuple[int, int, tuple[int, int, int]]] = []
        self.match_auto_ranges: list[tuple[int, int]] = []
        self.match_manual_ranges: list[tuple[int, int]] = []
        self.match_overlap_ranges: list[tuple[int, int]] = []
        self.event_ranges: list[tuple[int, int, str]] = []
        self.extra_bands = []
        self.event_styles = {}
        self.selected_event_ranges = set()
        self.analysis_start: int | None = None
        self.analysis_end: int | None = None
        self.extra_analysis = ()
        self.capture_frame: int | None = None
        self.camera_keyframes: list[int] = []
        self.scale_frames = ()
        self.coordinate_marks = ()
        self.interpolation_anchors = []
        self.swap_anchors = []
        self._dragging = False
        self._mark_target = None
        self._hover_snap_frame = None
        self._axis = None
        self._time_axis = False
        self._time_hours = False
        self._time_for_frame = self._frame_for_time = None
        self._axis_size = None
        self._band_key = self._symbol_key = self._marks_key = None
        self._bands = []
        self._symbols = []
        self._snap_layout_refs = None
        self._snap_rows = {}
        self._marks_pixmap = None
        self._painted_layout = None
        self.rangeChanged.connect(self.invalidate_axis)
        self.setMouseTracking(True)

    def set_marks(
        self,
        *,
        id_ranges: list[tuple[int, int]],
        id_coverage: list[tuple[int,int,int]] | None = None,
        id_segments: list | None = None,
        merge_id_segments: list | None = None,
        analysis_start: int | None,
        analysis_end: int | None,
        capture_frame: int | None,
        extra_analysis=(),
        target_ranges: list[tuple[int, int]] | None = None,
        source_ranges: list[tuple[int, int]] | None = None,
        overlap_ranges: list[tuple[int, int]] | None = None,
        merge_candidates: list | None = None,
        camera_keyframes: Iterable[int] | None = None,
        scale_frames=(),
        coordinate_marks=(),
        binding_ranges: list[tuple[int, int, tuple[int, int, int], str]] | None = None,
        review_ranges: list[tuple[int, int, tuple[int, int, int]]] | None = None,
        match_auto_ranges: list[tuple[int, int]] | None = None,
        match_manual_ranges: list[tuple[int, int]] | None = None,
        match_overlap_ranges: list[tuple[int, int]] | None = None,
        event_ranges: list[tuple[int, int, str]] | None = None,
        interpolation_anchors: list[tuple[str, int]] | None = None,
        swap_anchors: list[tuple[int, str, str]] | None = None,
    ) -> None:
        self.id_ranges = list(id_ranges)
        self.id_coverage=list(id_coverage or [])
        self.id_segments=list(id_segments or [])
        self.merge_id_segments=list(merge_id_segments or [])
        self.target_ranges = list(target_ranges or [])
        self.source_ranges = list(source_ranges or [])
        self.overlap_ranges = list(overlap_ranges or [])
        self.merge_candidates = list(merge_candidates or [])
        self.binding_ranges = list(binding_ranges or [])
        self.review_ranges = list(review_ranges or [])
        self.match_auto_ranges = list(match_auto_ranges or [])
        self.match_manual_ranges = list(match_manual_ranges or [])
        self.match_overlap_ranges = list(match_overlap_ranges or [])
        self.event_ranges = list(event_ranges or [])
        self.interpolation_anchors = list(interpolation_anchors or [])
        self.swap_anchors = list(swap_anchors or [])
        self.analysis_start = analysis_start
        self.analysis_end = analysis_end
        self.extra_analysis = tuple(extra_analysis)
        self.capture_frame = capture_frame
        self.scale_frames = tuple(scale_frames)
        self.coordinate_marks = tuple(coordinate_marks)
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

    def set_time_axis(self, enabled, time_for_frame, frame_for_time, *, show_hours=False):
        self._time_axis = bool(enabled)
        self._time_hours = bool(show_hours)
        self._time_for_frame, self._frame_for_time = time_for_frame, frame_for_time
        self._marks_key = None
        self.update()

    def axis_ticks(self):
        first, last = self.minimum(), self.maximum()
        if last <= first:
            return []
        low = self._time_for_frame(first) if self._time_axis else first
        high = self._time_for_frame(last) if self._time_axis else last
        label = format_video_time(high, milliseconds=False, show_hours=self._time_hours) if self._time_axis else str(last)
        slots = max(1, (self.axis_bounds()[1]-self.axis_bounds()[0])//(self.fontMetrics().horizontalAdvance(label)+20))
        raw = max(1., (high-low)/slots)
        def nice_step(value):
            magnitude = 10**math.floor(math.log10(value))
            return next(n*magnitude for n in (1,2,5,10) if n*magnitude >= value)
        if self._time_axis:
            major = next((step for step in (1,2,5,10,15,30,60,120,300,600,900,1800,3600) if step >= raw),
                         3600*nice_step(max(1.,raw/3600)))
        else:
            major = nice_step(raw)
        minor = max(1, int(major)//5)
        ticks = []
        if not self._time_axis and first == 1:
            ticks.append((first, '1', True))
        for value in range(math.ceil(low/minor)*minor, math.floor(high)+1, minor):
            frame = self._frame_for_time(value) if self._time_axis else value
            is_major = value % major == 0
            text = (format_video_time(value, milliseconds=False, show_hours=self._time_hours)
                    if self._time_axis else str(value)) if is_major else ''
            if not ticks or frame != ticks[-1][0]:
                ticks.append((frame, text, is_major))
        return ticks

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.accept()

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

    def layout_band_spans(self, bands):
        """Keep frame cells fixed. Borrow room for a small gap only from its two neighbours."""
        left, right = self.axis_bounds()
        scale = (right-left) / max(1, self.maximum()-self.minimum())
        lanes = {}
        for band in bands:
            band.fragmented = False
            band.x1 = max(left, left+(band.first-self.minimum()-.5)*scale)
            band.x2 = min(right, left+(band.last-self.minimum()+.5)*scale)
            lanes.setdefault(band.y, []).append(band)
        for lane in lanes.values():
            lane.sort(key=lambda b: b.first)
            dense = 0
            for i, (a, b) in enumerate(zip(lane, lane[1:])):
                gap = b.x1-a.x2
                if 0 < gap < 2 and b.first > a.last+1:
                    inset = (2-gap)/2
                    if min(a.x2-a.x1, b.x2-b.x1) >= inset+1:
                        a.x2 -= inset
                        b.x1 += inset
                    elif max(a.x2-a.x1, b.x2-b.x1) < 2 and a.color == b.color and a.label == b.label:
                        dense += 1
                        if dense >= 2:
                            lane[i-1].fragmented = a.fragmented = b.fragmented = True
                        continue
                dense = 0

            # Label each nearby group of the same ID once, on its middle run.
            groups = []
            latest = {}
            for band in lane:
                if not band.label or band.label_color is None:
                    continue
                group = latest.get(band.label)
                if not group or band.x1-group[-1].x2 > 40:
                    latest[band.label] = group = []
                    groups.append(group)
                group.append(band)
            for group in groups:
                for i, band in enumerate(group):
                    if i != len(group)//2:
                        band.label = ''

    def selection_band_color(self, rgb):
        color=QColor(*rgb)
        brightness=(299*color.red()+587*color.green()+114*color.blue())/1000
        if self.palette().color(QPalette.Window).lightness()>=128 and brightness>200:
            return tuple(round(channel*200/brightness) for channel in rgb)
        if self.palette().color(QPalette.Window).lightness()<128 and brightness<105:
            ratio=(105-brightness)/(255-brightness)
            return tuple(round(channel+(255-channel)*ratio) for channel in rgb)
        return rgb

    def band_layout(self) -> list[_Band]:
        key = (self.axis_bounds(), self.minimum(), self.maximum(), self.height(),
               tuple(self.id_coverage), tuple(self.id_segments), tuple(self.merge_id_segments),
               self.palette().color(QPalette.Window).rgba(),
               *(tuple(ranges) for ranges in (self.id_ranges, self.binding_ranges, self.review_ranges,
                   self.target_ranges, self.source_ranges, self.overlap_ranges, self.match_auto_ranges,
                   self.match_manual_ranges, self.match_overlap_ranges, self.event_ranges)),
               tuple(self.merge_candidates),
               tuple((tuple(ranges), rgb, offset) for ranges, rgb, offset in self.extra_bands),
               tuple(self.event_styles.items()), tuple(sorted(self.selected_event_ranges)))
        if key == self._band_key:
            return self._bands
        bands = []
        center = self.height() // 2
        minimum_frame, maximum_frame = self.minimum(), self.maximum()
        left, right = self.axis_bounds()

        def add(ranges, rgb, offset, width=5, label_rgb=None, alpha=255, highlighted=False):
            color = QColor(*rgb)
            color.setAlpha(min(color.alpha(),alpha))
            for values in ranges:
                first, last = sorted((int(values[0]), int(values[1])))
                first, last = max(minimum_frame, first), min(maximum_frame, last)
                if first > last:
                    continue
                label = str(values[3]) if len(values) > 3 else ''
                bands.append(_Band(first, last, left, right, center+offset, color, width, label,
                                   QColor(*label_rgb) if label_rgb is not None else None, highlighted))

        lane_ends = [float('-inf')]*3
        for candidate in self.merge_candidates:
            lane = next((index for index,end in enumerate(lane_ends) if end<candidate[0]),2)
            lane_ends[lane] = candidate[1]
            add([candidate],candidate[2],10+lane*5,label_rgb=candidate[4])
        coverage=getattr(self,'id_coverage',())
        if self.id_segments:
            for first,last,rgb in self.id_segments:
                add([(first,last)],self.selection_band_color(rgb),3,width=4,alpha=153)
        elif coverage:
            for first,last,count in coverage:add([(first,last)],(255,225,0),3,width=4,alpha=round(255*(1-.4**count)))
        else:add(self.id_ranges, (255, 225, 0), 3, width=4,alpha=153)
        for binding in self.binding_ranges:
            add([binding], binding[2], 3)
        for review in self.review_ranges:
            add([review], review[2], -1, width=4)
        def merge_bands(alpha):
            if self.merge_id_segments:
                for segment in self.merge_id_segments:
                    add([segment],segment[2],10 if segment[2]==(70,140,255) else 15,alpha=alpha,label_rgb=segment[4])
            else:
                add(self.target_ranges, (70, 140, 255), 10,alpha=alpha)
                add(self.source_ranges, (40, 210, 80), 15,alpha=alpha)
            add(self.overlap_ranges, (255, 40, 40), 20,alpha=alpha)
        if not self.merge_candidates:
            merge_bands(255)
        add(self.match_auto_ranges, (150, 180, 220), 10)
        add(self.match_manual_ranges, (150, 220, 150), 15)
        add(self.match_overlap_ranges, (220, 180, 180), 20)
        for event_type, (rgb, offset) in self.event_styles.items():
            for event in self.event_ranges:
                if event[2] == event_type:
                    add([event],rgb,offset,alpha=179,highlighted=event in self.selected_event_ranges)
        for ranges, rgb, offset in self.extra_bands:
            add(ranges, rgb, offset)
        if self.merge_candidates:
            merge_bands(170)
        self.layout_band_spans(bands)
        self._band_key, self._bands = key, bands
        return bands

    def symbol_layout(self) -> list[_Symbol]:
        dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        key = (self.axis_bounds(), self.minimum(), self.maximum(), self.height(), self.font().toString(), dark,
               self.analysis_start, self.analysis_end, self.extra_analysis, self.capture_frame, tuple(self.camera_keyframes),
               self.scale_frames, self.coordinate_marks, tuple(self.interpolation_anchors), tuple(self.swap_anchors))
        if key == self._symbol_key:
            return self._symbols
        symbols = []
        center = self.height() // 2
        base_font = self.font()

        def add(frame, text, offsets, y, rgb, font=base_font, lower=False, tight=False):
            if frame is None or not self.minimum() <= frame <= self.maximum():
                return
            x = self.x_for_frame(frame)
            origins = [QPointF(x+offset, y) for offset in offsets]
            metrics = QFontMetrics(font)
            glyph = QRectF(metrics.tightBoundingRect(text) if tight else metrics.boundingRect(text))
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

        bracket_rgb = (255, 255, 255) if dark else (0, 0, 0)
        add(self.analysis_start, '【', (-10, -9, -8), center-13, bracket_rgb, lower=True)
        add(self.analysis_end, '】', (-3, -2, -1), center-13, bracket_rgb, lower=True)
        metrics = QFontMetrics(base_font)
        for number, start, end in self.extra_analysis:
            first = f'【{number}'
            last = f'{number}】'
            add(start, first, (-metrics.horizontalAdvance(first),), center-13, bracket_rgb, lower=True)
            add(end, last, (1,), center-13, bracket_rgb, lower=True)
        add(self.capture_frame, '↑', (-2, -1), center, (255, 90, 0))
        camera_font = QFont(base_font)
        camera_font.setBold(True)
        camera_font.setPointSize(max(10, base_font.pointSize()+2))
        def placement(frame, text, rgb, font=camera_font):
            glyph = QFontMetrics(font).tightBoundingRect(text)
            add(frame, text, (-glyph.center().x(),), center, rgb, font, tight=True)

        for frame in self.camera_keyframes:
            placement(frame, '+', (30, 130, 255))
        for frame in self.scale_frames:
            placement(frame, '|', (30, 130, 255))
        for frame, symbol, rgb in self.coordinate_marks:
            if symbol:
                placement(frame, symbol, self.selection_band_color(rgb))
            else:
                from ui.marker_style_preview import origin_symbol
                font = QFont(camera_font)
                font.setPointSize(camera_font.pointSize()+2)
                placement(frame, origin_symbol(font), bracket_rgb, font)
        for label, frame in self.interpolation_anchors:
            add(frame, label, (-QFontMetrics(base_font).horizontalAdvance(label)/2,), center, (70, 110, 210), tight=True)
        swap_font = QFont(base_font)
        swap_font.setPointSize(max(8, base_font.pointSize()-1))
        metrics = QFontMetrics(swap_font)
        line = max(10, metrics.height())
        for frame, first, second in self.swap_anchors:
            for index, label in enumerate((first or '—', second or '—')):
                add(frame, label, (-metrics.horizontalAdvance(label)/2,), center+(index*line),
                    (150, 75, 190), font=swap_font, tight=True)
        self._symbol_key, self._symbols = key, symbols
        return symbols

    def mark_frame_at(self, pos) -> int | None:
        if self.property('labPreview'):
            for first,last,color,offset in reversed(self.property('labBands') or []):
                if abs(pos.y()-(self.height()//2+offset)) <= 4 and self.x_for_frame(first)-3 <= pos.x() <= self.x_for_frame(last)+3:
                    return max(first,min(last,self.frame_for_x(pos.x())))
            return None
        symbols = self.symbol_layout()
        for symbol in reversed(symbols):
            if symbol.bounds.adjusted(-2, -2, 2, 2).contains(pos):
                return symbol.frame
            if (symbol.lower_bounds is not None and not self.track_rect().contains(pos.toPoint())
                    and symbol.lower_bounds.adjusted(-2, -2, 2, 2).contains(pos)):
                return symbol.frame
        bands = self.band_layout()
        nearby = [(abs(pos.y()-band.y), i, band) for i, band in enumerate(bands)
                  if abs(pos.y()-band.y) <= 8]
        if nearby:
            distance = min(row[0] for row in nearby)
            nearby = [row for row in nearby if row[0] == distance]
            for _, _, band in reversed(nearby):
                if band.x1 <= pos.x() <= band.x2:
                    return max(band.first, min(band.last, self.frame_for_x(pos.x())))
        if self.track_rect().contains(pos.toPoint()):
            return None  # Empty upper track positions are free seeks, never snaps.
        candidates = self.snap_candidates_at(pos.y(), bands, symbols, nearby)
        hits = [(round(abs(pos.x()-x), 6), abs(frame-self.value()), frame, layer)
                for frame, x, radius, layer in candidates if round(abs(pos.x()-x), 6) <= radius]
        return min(hits)[2] if hits else None

    def snap_candidates_at(self, y, bands, symbols, nearby):
        refs = self._snap_layout_refs
        if refs is None or refs[0] is not bands or refs[1] is not symbols:
            self._snap_layout_refs = (bands, symbols)
            self._snap_rows = {}
        if y in self._snap_rows:
            return self._snap_rows[y]
        snaps = []
        for _, i, band in nearby:
            for frame in (band.first, band.last):
                snaps.append((frame, band.y, -i))
        for i, symbol in enumerate(symbols):
            rect = symbol.lower_bounds if symbol.lower_bounds is not None else symbol.bounds
            if rect.top()-6 <= y <= rect.bottom()+6:
                snaps.append((symbol.frame, rect.center().y(), -len(bands)-i))
        candidates = []
        ordered = sorted({frame for frame, _, _ in snaps})
        xs = [self.x_for_frame(frame) for frame in ordered]
        radii = {}
        for index, frame in enumerate(ordered):
            adjacent = ([xs[index]-xs[index-1]] if index else [])
            if index+1 < len(xs):
                adjacent.append(xs[index+1]-xs[index])
            radii[frame] = min(48., max(12., min(adjacent)/2)) if adjacent else 48.
        for frame, _row, layer in snaps:
            x = self.x_for_frame(frame)
            candidates.append((frame, x, radii[frame], layer))
        self._snap_rows[y] = candidates
        return candidates

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.hoverLeft.emit()
        if event.button() != Qt.MouseButton.LeftButton:
            event.accept()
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
            self.hoverLeft.emit()
            if self._dragging:
                frame = self.frame_for_x(event.position().x())
                self.setValue(frame)
                self.seekRequested.emit(frame)
            event.accept()
            return
        if event.buttons() != Qt.MouseButton.NoButton:
            self.hoverLeft.emit()
            event.accept()
            return
        if event.position().y() > self.height() // 2:
            self._hover_snap_frame = None
            self.hoverLeft.emit()
            super().mouseMoveEvent(event)
            return
        snapped = self.mark_frame_at(event.position()) if not self.track_rect().contains(event.position().toPoint()) else None
        if snapped != self._hover_snap_frame:
            self._hover_snap_frame = snapped
        self.frameHovered.emit(snapped if snapped is not None else self.frame_for_x(event.position().x()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover_snap_frame is not None:
            self._hover_snap_frame = None
        self.hoverLeft.emit()
        super().leaveEvent(event)

    def event(self, event):
        if event.type()==QEvent.Type.ToolTip:return True
        return super().event(event)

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
        event.accept()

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
        lab=tuple(self.property('labBands') or [])
        preview=bool(self.property('labPreview'))
        dpr = self.devicePixelRatioF()
        key = (id(bands), id(symbols), self.size(), self.font().toString(), dpr,
               self.palette().color(QPalette.ColorRole.Window).rgba(),
               self.minimum(), self.maximum(),lab,preview,self._time_axis,self._time_hours,
               self._time_for_frame(self.maximum()) if self._time_axis else None)
        if key != self._marks_key:
            layer = QPixmap(math.ceil(self.width()*dpr), math.ceil(self.height()*dpr))
            layer.setDevicePixelRatio(dpr)
            layer.fill(Qt.GlobalColor.transparent)
            layer_painter = QPainter(layer)
            layer_painter.setFont(self.font())
            drawn=[] if preview else list(bands)
            for first,last,rgb,offset in lab:
                x1,x2=self.x_for_frame(first),self.x_for_frame(last)
                color=QColor(*rgb)
                if color.getRgb()[:3] in ((255,225,0),(255,230,0)):color.setAlpha(153)
                drawn.append(_Band(first,last,x1,x2,self.height()//2+offset,color,5,''))
            if lab:
                drawn=[replace(band) for band in drawn]
                self.layout_band_spans(drawn)
            self.paint_marks(layer_painter, drawn, [] if preview else symbols)
            layer_painter.end()
            self._marks_pixmap, self._marks_key = layer, key
            self._painted_layout = (bands, symbols)  # Keep identities valid until the next layer is built.
        painter.drawPixmap(0, 0, self._marks_pixmap)

    def paint_marks(self, painter, bands, symbols) -> None:
        for band in bands:
            x1, x2 = band.x1, band.x2
            if x2-x1 < 1:
                x1 = math.floor((x1+x2)/2)
                x2 = x1+1
            width = max(1, (band.width-1)//2) if band.fragmented else band.width
            painter.setPen(QPen(band.color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            offset = (band.width-width)/2
            for y in (band.y-offset, band.y+offset) if band.fragmented else (band.y,):
                painter.drawLine(QPointF(x1, y), QPointF(x2, y))
        outline=QColor("black" if self.palette().color(QPalette.ColorRole.Window).lightness()>128 else "white")
        painter.setPen(QPen(outline,1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for band in bands:
            if band.highlighted:
                painter.drawRect(QRectF(band.x1,band.y-band.width/2-1,
                                       band.x2-band.x1,band.width+2))
        painter.setPen(QPen(QColor(190, 190, 190), 1))
        base_font = painter.font()
        major_font = QFont(base_font)
        major_font.setBold(True)
        last_right = -math.inf
        for frame, text, major in self.axis_ticks():
            x = round(self.x_for_frame(frame))
            painter.drawLine(x, 2 if major else 8, x, 14)
            painter.setFont(major_font if major else base_font)
            if text:
                width = painter.fontMetrics().horizontalAdvance(text)
                left = max(0, min(self.width()-width, x-width/2))
                if left >= last_right+8:
                    painter.drawText(QPointF(left,23), text)
                    last_right = left+width
        binding_font = QFont(base_font)
        binding_font.setBold(False)
        binding_font.setPointSize(max(6, base_font.pointSize()-1))
        metrics = QFontMetrics(binding_font)
        labels=[]
        for band in reversed(bands):
            if band.label:
                width = metrics.horizontalAdvance(band.label)
                left = (band.x1+band.x2-width)/2
                origin=QPointF(left,band.y-4 if band.label_color is not None else self.height()//2-1)
                bounds=QRectF(left-2,origin.y()-metrics.ascent(),width+4,metrics.height())
                if not any(bounds.intersects(old[2]) for old in labels):labels.append((band,origin,bounds))
        for band,origin,_bounds in reversed(labels):
            painter.setFont(binding_font)
            if band.label_color is not None:
                path=QPainterPath();path.addText(origin,binding_font,band.label)
                outline=id_text_outline(band.label_color,self.palette().color(QPalette.Window))
                painter.setPen(QPen(outline,.6) if outline is not None else Qt.NoPen)
                painter.setBrush(band.label_color);painter.drawPath(path)
            else:
                painter.setPen(QPen(QColor(0,0,0),1));painter.drawText(origin,band.label)
        for symbol in symbols:
            painter.setFont(symbol.font)
            painter.setPen(QPen(symbol.color, 2))
            for origin in symbol.origins:painter.drawText(origin, symbol.text)
