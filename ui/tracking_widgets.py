from __future__ import annotations
from PySide6.QtCore import QPointF
from PySide6.QtCore import QRectF
from PySide6.QtCore import QSizeF
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QLabel
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtWidgets import QWidget


class TemplatePreview(QLabel):
    def __init__(self):
        super().__init__('No template')
        self.zoom=1.
        self.pan=QPointF()
        self.drag_position=None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored)

    def setPixmap(self,pixmap):
        self.zoom=1.;self.pan=QPointF()
        super().setPixmap(pixmap)

    def paintEvent(self,event):
        pixmap=self.pixmap()
        if pixmap is None or pixmap.isNull():
            return super().paintEvent(event)
        painter=QPainter(self)
        scale=min(max(1,self.width()-8)/pixmap.width(),max(1,self.height()-8)/pixmap.height())*self.zoom
        size=QSizeF(pixmap.width()*scale,pixmap.height()*scale)
        center=QPointF(self.rect().center())+self.pan
        target=QRectF(center.x()-size.width()/2,center.y()-size.height()/2,size.width(),size.height())
        painter.drawPixmap(target,pixmap,QRectF(pixmap.rect()))

    def wheelEvent(self,event):
        if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.ignore();return
        old=self.zoom
        self.zoom=min(100.,max(.1,old*1.2**(event.angleDelta().y()/120)))
        anchor=event.position()-QPointF(self.rect().center())
        self.pan=anchor-(anchor-self.pan)*(self.zoom/old)
        self.update();event.accept()

    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.MiddleButton:
            self.drag_position=event.position();self.setCursor(Qt.CursorShape.ClosedHandCursor);event.accept()
        else:super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self.drag_position is not None:
            self.pan+=event.position()-self.drag_position;self.drag_position=event.position();self.update();event.accept()
        else:super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        if event.button()==Qt.MouseButton.MiddleButton:
            self.drag_position=None;self.unsetCursor();event.accept()
        else:super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self,event):
        self.zoom=1.;self.pan=QPointF();self.update();event.accept()


class TrackingActionBar(QWidget):
    def sizeHint(self):
        # QTabWidget sizes corner widgets from sizeHint, even when a translated
        # or state-dependent button label requires a larger minimum width.
        return super().sizeHint().expandedTo(self.minimumSize())
