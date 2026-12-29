"""Interactive output-canvas crop; independent of annotation editing."""
from PySide6.QtCore import QObject, QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget


def crop_handles(rect):
    x,y,right,bottom,cx,cy = rect.left(),rect.top(),rect.right(),rect.bottom(),rect.center().x(),rect.center().y()
    return {'tl':(x,y),'t':(cx,y),'tr':(right,y),'r':(right,cy),
            'br':(right,bottom),'b':(cx,bottom),'bl':(x,bottom),'l':(x,cy)}


def begin_crop(point, rect, bounds, scale):
    tolerance = 8/max(scale,.001)
    for handle,(x,y) in crop_handles(rect).items():
        if abs(x-point.x())<=tolerance and abs(y-point.y())<=tolerance:
            return handle,point,rect
    return ('move' if rect.contains(point) and rect!=bounds else 'draw'),point,rect


def drag_crop(drag, point, bounds, scale, snap=True):
    handle,start,rect = drag
    tolerance = 7/max(scale,.001) if snap else 0
    def limit(value,maximum):
        if value<=tolerance or value>=maximum-tolerance:
            return 0 if value<maximum/2 else maximum
        return value
    if handle=='move':
        delta = point-start
        result = rect.translated(delta)
        result.moveLeft(limit(result.left(),bounds.width()-rect.width()))
        result.moveTop(limit(result.top(),bounds.height()-rect.height()))
    else:
        def snapped(pos):
            return QPointF(limit(pos.x(),bounds.width()),limit(pos.y(),bounds.height()))
        pos = snapped(point)
        if handle=='draw':
            result = QRectF(snapped(start),pos).normalized()
        else:
            result = QRectF(rect)
            if 'l' in handle: result.setLeft(pos.x())
            if 'r' in handle: result.setRight(pos.x())
            if 't' in handle: result.setTop(pos.y())
            if 'b' in handle: result.setBottom(pos.y())
            result = result.normalized()
    if result.width()>=1 and result.height()>=1:
        x,y = round(result.x()),round(result.y())
        return x,y,round(result.right())-x,round(result.bottom())-y


class ExportCropController(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.hud_drag = None
        self.hud_rects = {}
        self.active = False
        self.drag = None
        QApplication.instance().installEventFilter(self)

    def start(self, enabled):
        self.hud_drag = None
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

    def preview(self):
        w = self.window
        return self.active or (getattr(w, 'file_tab_widget', None) is not None and
                               w.command_mode_tabs.currentWidget() is w.file_tab_widget)

    def output_rect(self):
        canvas = self.window.canvas
        full = QRectF(0, 0, *canvas.picture_size)
        rect = self.window.export_selection.get('frame_rect')
        return QRectF(*rect) if rect and full.contains(QRectF(*rect)) else full

    def draw_hud(self, painter, counts):
        import numpy as np
        from core.scale_calibration import rebase_calibration
        from rendering.hud_renderer import draw_hud

        w, canvas = self.window, self.window.canvas
        rect = self.output_rect()
        x, y, width, height = map(int, rect.getRect())
        info = dict(canvas.overlay_video_info, scale_picture_size=(width, height))
        info.pop('scale_viewport', None)
        info.pop('scale_hud_memory', None)
        if info.get('camera_frame_status') in ('source_fallback', 'unregistered', 'review_unresolved'):
            info.update(scale=None, scale_px_per_cm=None, scale_calibration=None)
        elif canvas.local_view is not None:
            info.update(scale_calibration=canvas.local_view.scale, scale_px_per_cm=canvas.local_view.scale,
                        scale=canvas.local_view.scale)
            info.pop('scale_content', None)
        elif x or y:
            cal = info.get('scale_calibration')
            if cal is not None:
                info['scale_calibration'] = rebase_calibration(cal, [[1, 0, x], [0, 1, y], [0, 0, 1]])
            if info.get('scale_content') is not None:
                info['scale_content'] = np.asarray(info['scale_content']) - (x, y)
        painter.save()
        try:
            scale = canvas.display_scale()
            painter.translate(canvas._draw_rect.topLeft())
            painter.scale(scale, scale)
            painter.translate(x, y)
            painter.setClipRect(QRectF(0, 0, width, height), Qt.IntersectClip)
            painter.setRenderHint(painter.RenderHint.Antialiasing)
            blocks = draw_hud(painter, width, height, canvas.overlay_frame_id, canvas.overlay_total_frames,
                              info, counts, canvas.overlay_camera_motion, settings=w.hud_settings(export=True))
            self.hud_rects = {b['name']: b['rect'].translated(x, y) for b in blocks if b['name'] != 'registration'}
        finally:
            painter.restore()

    def drag_hud(self, event):
        canvas = self.window.canvas
        kind = event.type()
        if canvas.picture_size is None or not self.preview():
            self.hud_drag = None
            return False
        if kind != QEvent.MouseMove and event.button() != Qt.LeftButton:
            return False
        point = QPointF(*canvas.widget_to_video_float(event.position(), allow_outside=True, output=True))
        bounds = self.output_rect()
        if kind == QEvent.MouseButtonPress:
            self.hud_drag = None
            if bounds.contains(point):
                for key, rect in reversed(self.hud_rects.items()):
                    if rect.contains(point):
                        self.hud_drag = key, point, rect
                        break
            return self.hud_drag is not None
        if self.hud_drag is None:
            return False
        key, start, rect = self.hud_drag
        delta = rect.topLeft() + point - start - bounds.topLeft()
        if point != start or kind == QEvent.MouseMove:
            self.window.export_hud_positions[key] = [
                max(0., min(delta.x(), bounds.width()-rect.width()))/bounds.width(),
                max(0., min(delta.y(), bounds.height()-rect.height()))/bounds.height()]
            canvas.update()
        if kind == QEvent.MouseButtonRelease:
            self.hud_drag = None
            self.window.remember_project_display_styles()
        return True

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
        painter.setPen(QPen(QColor('#39e0a0'), 1, Qt.PenStyle.DashLine))
        painter.drawRect(inner)
        if self.active:
            painter.setBrush(QColor('#39e0a0'))
            for x, y in crop_handles(rect).values():
                point = canvas.video_to_widget_float(x, y, output=True)
                painter.drawRect(QRectF(point.x()-4, point.y()-4, 8, 8))
        painter.restore()

    def eventFilter(self, obj, event):
        w, canvas = self.window, self.window.canvas
        if not self.active:
            if obj is canvas and (event.type() == QEvent.MouseButtonPress or
                                  self.hud_drag and event.type() in (QEvent.MouseMove, QEvent.MouseButtonRelease)):
                return self.drag_hud(event)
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
            self.drag = begin_crop(point,self.rect(),bounds,canvas.display_scale())
        elif self.drag is not None:
            values = drag_crop(self.drag,point,bounds,canvas.display_scale(),not event.modifiers() & Qt.AltModifier)
            if values:
                w.export_settings_dialog.set_crop_rect(values)
            if event.type() == QEvent.Type.MouseButtonRelease:
                self.drag = None
        event.accept()
        return True
