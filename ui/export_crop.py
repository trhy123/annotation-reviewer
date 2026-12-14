"""Interactive output-canvas crop; independent of annotation editing."""
from PySide6.QtCore import QObject, QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget


class ExportCropController(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.active = False
        self.drag = None
        QApplication.instance().installEventFilter(self)

    def start(self, enabled):
        self.active = bool(enabled)
        self.drag = None
        if enabled:
            self.window.cancel_pending_modes()
            if self.window.playback_is_running():
                self.window.toggle_play()
        self.window.canvas.update()

    def bounds(self):
        width, height = self.window.export_canvas_size()
        return QRectF(0, 0, width, height)

    def rect(self):
        values = self.window.export_selection.get('frame_rect')
        return QRectF(*values) if values else self.bounds()

    def handles(self, rect):
        x, y, right, bottom, cx, cy = rect.left(), rect.top(), rect.right(), rect.bottom(), rect.center().x(), rect.center().y()
        return {'tl': (x, y), 't': (cx, y), 'tr': (right, y), 'r': (right, cy),
                'br': (right, bottom), 'b': (cx, bottom), 'bl': (x, bottom), 'l': (x, cy)}

    def visible(self):
        w = self.window
        return self.active or (w.command_mode_tabs.currentWidget() is w.file_tab_widget and
                               bool(w.export_selection.get('frame_rect')))

    def paint(self, painter):
        canvas = self.window.canvas
        if not self.visible() or canvas.picture_size is None:
            return
        rect = self.rect()
        outer = QRectF(canvas.video_to_widget_float(0, 0, output=True), canvas.video_to_widget_float(self.bounds().width(), self.bounds().height(), output=True))
        inner = QRectF(canvas.video_to_widget_float(rect.left(), rect.top(), output=True), canvas.video_to_widget_float(rect.right(), rect.bottom(), output=True))
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.OddEvenFill)
        path.addRect(outer)
        path.addRect(inner)
        painter.save()
        painter.fillPath(path, QColor(0, 0, 0, 145))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 80, 80), 1, Qt.PenStyle.DashLine))
        painter.drawRect(inner)
        if self.active:
            painter.setBrush(QColor(255, 80, 80))
            for x, y in self.handles(rect).values():
                point = canvas.video_to_widget_float(x, y, output=True)
                painter.drawRect(QRectF(point.x()-4, point.y()-4, 8, 8))
        painter.restore()

    def eventFilter(self, obj, event):
        w, canvas = self.window, self.window.canvas
        if not self.active:
            return False
        if not isinstance(obj, QWidget) or not (obj is w or w.isAncestorOf(obj)):
            return False
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            dialog = w.export_settings_dialog
            if dialog:
                dialog.crop_pick_btn.setChecked(False)
            return True
        if obj is not canvas or event.type() not in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
            return False
        if event.type() != QEvent.Type.MouseMove and event.button() != Qt.MouseButton.LeftButton:
            return False
        if event.type() == QEvent.Type.MouseMove and self.drag is None:
            return False
        pos = event.position().toPoint()
        x, y = canvas.widget_to_video_float(pos, allow_outside=True, output=True)
        bounds = self.bounds()
        point = QPointF(max(0, min(bounds.width(), x)), max(0, min(bounds.height(), y)))
        if event.type() == QEvent.Type.MouseButtonPress:
            rect = self.rect()
            handle = None
            for name, xy in self.handles(rect).items():
                target = canvas.video_to_widget_float(*xy, output=True)
                if abs(target.x()-pos.x()) <= 8 and abs(target.y()-pos.y()) <= 8:
                    handle = name
                    break
            if handle is None:
                handle = 'move' if rect.contains(point) and rect != bounds else 'draw'
            self.drag = (handle, point, rect)
        elif self.drag is not None:
            handle, start, rect = self.drag
            if handle == 'draw':
                result = QRectF(start, point).normalized()
            elif handle == 'move':
                dx = max(-rect.left(), min(bounds.right()-rect.right(), point.x()-start.x()))
                dy = max(-rect.top(), min(bounds.bottom()-rect.bottom(), point.y()-start.y()))
                result = rect.translated(dx, dy)
            else:
                result = QRectF(rect)
                if 'l' in handle: result.setLeft(point.x())
                if 'r' in handle: result.setRight(point.x())
                if 't' in handle: result.setTop(point.y())
                if 'b' in handle: result.setBottom(point.y())
                result = result.normalized()
            if result.width() >= 1 and result.height() >= 1:
                values = (round(result.x()), round(result.y()), max(1, round(result.width())), max(1, round(result.height())))
                w.export_settings_dialog.set_crop_rect(values)
            if event.type() == QEvent.Type.MouseButtonRelease:
                self.drag = None
        event.accept()
        return True
