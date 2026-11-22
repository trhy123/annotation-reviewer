"""Draft point picking; Hive can also be placed in the canvas outside the video."""
from app.i18n import tr
from PySide6.QtCore import QObject, QEvent, Qt
from PySide6.QtWidgets import QApplication, QWidget


class PointPickingFilter(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        w = self.window
        if getattr(w,'_active_document_load',None) is not None:
            return False
        if (event.type() != QEvent.Type.MouseButtonPress or
                event.button() != Qt.MouseButton.LeftButton or not isinstance(obj, QWidget) or
                not (obj is w or w.isAncestorOf(obj))):
            return False
        if not (w.setting_hive or getattr(w, 'setting_identity_point', None)):
            return False
        if obj in (w.hive_btn, w.captor_point_btn, w.victim_point_btn):
            return False
        canvas = w.canvas
        local = canvas.mapFromGlobal(event.globalPosition().toPoint())
        canvas._update_rects()
        if w.setting_hive:
            if obj is canvas or canvas.isAncestorOf(obj):
                return False
        elif canvas.rect().contains(local) and canvas._draw_rect.contains(local):
            return False
        if w.setting_hive:
            w._hive_point_draft = None
            w._hive_preview_fixed = True
        else:
            w._identity_point_draft = None
        w.update_point_buttons()
        return False
