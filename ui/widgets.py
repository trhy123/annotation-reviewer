from __future__ import annotations
from PySide6.QtCore import QSize, QRectF, QPointF
from PySide6.QtCore import Qt
from PySide6.QtCore import Signal
from PySide6.QtCore import Slot
from PySide6.QtCore import QRegularExpression
from PySide6.QtGui import QDoubleValidator
from PySide6.QtGui import QIntValidator
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import QCheckBox
from PySide6.QtWidgets import QComboBox
from PySide6.QtWidgets import QLineEdit
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtWidgets import QTabWidget
from PySide6.QtWidgets import QWidget
from PySide6.QtWidgets import QStyledItemDelegate, QStyle, QStyleOptionComboBox, QStyleOptionButton, QStylePainter
from PySide6.QtWidgets import QTableWidget as _QtTableWidget, QTableView as _QtTableView
from PySide6 import QtWidgets as _QtWidgets, QtGui as _QtGui
from app.i18n import tr, TranslatedText, display_text, bind_text, bind_item_text, bound_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
import math
import time
import weakref


_QtQLineEdit = QLineEdit
_QtQComboBox = QComboBox
_QtQTabWidget = QTabWidget


class _LocalizedWidget:
    _initial_text = None

    def __init__(self, *args, **kwargs):
        super().__init__(*(display_text(value) for value in args),
                         **{key:display_text(value) for key,value in kwargs.items()})
        value = next((value for value in args if isinstance(value, TranslatedText)),
                     next((value for value in kwargs.values() if isinstance(value, TranslatedText)), None))
        if value is not None and self._initial_text:
            setter, getter = self._initial_text
            bind_text(self, getter, value, setter, getter)

    def setText(self, text):
        super().setText(display_text(text))
        bind_text(self, 'text', text)

    def setWindowTitle(self, text):
        super().setWindowTitle(display_text(text))
        bind_text(self, 'windowTitle', text, 'setWindowTitle', 'windowTitle')

    def setTitle(self, text):
        super().setTitle(display_text(text))
        bind_text(self, 'title', text, 'setTitle', 'title')

    def setToolTip(self, text):
        super().setToolTip(display_text(text))
        bind_text(self, 'toolTip', text, 'setToolTip', 'toolTip')

    def setStatusTip(self, text):
        super().setStatusTip(display_text(text))
        bind_text(self, 'statusTip', text, 'setStatusTip', 'statusTip')


class QLabel(_LocalizedWidget, _QtWidgets.QLabel):
    _initial_text = ('setText', 'text')


class QPushButton(_LocalizedWidget, _QtWidgets.QPushButton):
    _initial_text = ('setText', 'text')


class PlaybackButton(QPushButton):
    """Keep the original label for controls and shortcuts, paint its transport glyph."""
    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        text = option.text
        symbol = next((s for s in ('|◀','▶|','|◁','▷|','▷','||','↻','<<','>>') if s in text), None)
        if not symbol:
            return super().paintEvent(event)
        label = text.replace(symbol, '').strip()
        option.text = ''
        painter = QStylePainter(self)
        painter.drawControl(QStyle.CE_PushButton, option)
        painter.setRenderHint(_QtGui.QPainter.Antialiasing)
        color = option.palette.buttonText().color()
        painter.setPen(_QtGui.QPen(color,1.5))
        size = min(self.height()*.53, 17 if symbol in ('▷','||') else 12)
        gap = 10 if symbol in ('<<', '>>') else 4
        extra = self.fontMetrics().horizontalAdvance(label)+gap if label else 0
        painter.translate(self.width()/2, self.height()/2+int(self.isDown()))
        first = symbol.startswith('|') or text.startswith('>>')
        if label:
            painter.drawText(QRectF((size-extra)/2 if first else -(size+extra)/2, -self.height()/2,
                                    extra,self.height()),Qt.AlignCenter,label)
            painter.translate(-extra/2 if first else extra/2,0)
        if symbol == '↻':
            r = min(self.width(), self.height()) * .20
            # The arrowhead fills the last 40 degrees of a clockwise 270-degree turn.
            painter.rotate(-45)
            painter.drawArc(QRectF(-r, -r, 2*r, 2*r), -90*16, -230*16)
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawPolygon(_QtGui.QPolygonF([QPointF(r, 0), QPointF(.42*r, -.54*r),
                                                 QPointF(1.14*r, -.78*r)]))
            return
        if symbol in ('<<', '>>'):
            if symbol == '<<':
                painter.scale(-1, 1)
            for x in (-size*.52, 0):
                painter.drawPolyline(_QtGui.QPolygonF([QPointF(x, -size*.36),
                                     QPointF(x+size*.43, 0), QPointF(x, size*.36)]))
            return
        if symbol=='||':
            for x in (-.32,.10):
                painter.fillRect(QRectF(x*size,-size/2,.22*size,size),color)
            return
        if first:
            painter.scale(-1,1)
        if len(symbol)>1:
            painter.drawLine(QPointF(.48*size,-size/2),QPointF(.48*size,size/2))
            painter.translate(-.13*size,0)
        if '◀' in symbol or '▶' in symbol:
            painter.setBrush(color)
        painter.drawPolygon(_QtGui.QPolygonF([QPointF(-.35*size,-.46*size),
                                             QPointF(.4*size,0),QPointF(-.35*size,.46*size)]))


class QRadioButton(_LocalizedWidget, _QtWidgets.QRadioButton):
    _initial_text = ('setText', 'text')

    def paintEvent(self, event):
        super().paintEvent(event)
        palette = self.palette()
        if not self.isChecked() or palette.color(_QtGui.QPalette.ColorRole.Window).lightness() >= 128:
            return
        # Keep the selection visible after native hover/focus animations end.
        option = QStyleOptionButton()
        self.initStyleOption(option)
        rect = self.style().subElementRect(QStyle.SubElement.SE_RadioButtonIndicator, option, self)
        accent = palette.color(_QtGui.QPalette.ColorGroup.Active, _QtGui.QPalette.ColorRole.Highlight)
        if accent.lightness() < 80:
            accent = _QtGui.QColor('#45baff')
        painter = _QtGui.QPainter(self)
        painter.setRenderHint(_QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent if self.isEnabled() else _QtGui.QColor('#79838a'))
        painter.drawEllipse(QRectF(rect))
        inset = rect.width() * .23
        painter.setBrush(palette.color(_QtGui.QPalette.ColorRole.Window))
        painter.drawEllipse(QRectF(rect).adjusted(inset, inset, -inset, -inset))


class CompactTextButton(QPushButton):
    """Size a panel action to its translated label while keeping the native height."""
    def sizeHint(self):
        hint = super().sizeHint()
        hint.setWidth(min(hint.width(), max(42, self.fontMetrics().horizontalAdvance(self.text()) + 20)))
        return hint


def paint_check_indicator(painter, rect, state, *, enabled):
    """Use the application accent, independent of table selection or window focus."""
    palette = _QtWidgets.QApplication.palette()
    dark = palette.color(_QtGui.QPalette.ColorRole.Window).lightness() < 128
    state = Qt.CheckState(state)
    unchecked = state == Qt.CheckState.Unchecked
    area = QRectF(rect).adjusted(0, 0, -0.5, -0.5)
    if area.isEmpty() or (not dark and (unchecked or not enabled)):
        return
    painter.save()
    painter.setRenderHint(_QtGui.QPainter.RenderHint.Antialiasing)
    if unchecked:
        painter.setBrush(_QtGui.QColor('#383838' if enabled else '#303030'))
        painter.setPen(_QtGui.QColor('#a0a0a0' if enabled else '#626262'))
        painter.drawRoundedRect(area.adjusted(.5, .5, -.5, -.5), 3, 3)
        painter.restore()
        return
    color = palette.color(_QtGui.QPalette.ColorGroup.Active, _QtGui.QPalette.ColorRole.Highlight)
    if not enabled:
        color = _QtGui.QColor('#56646f')
    elif dark and color.lightness() < 65:
        color = _QtGui.QColor('#167cc1')
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawRoundedRect(area, 3, 3)
    ink = Qt.GlobalColor.black if color.lightness() >= 190 else Qt.GlobalColor.white
    painter.setPen(_QtGui.QPen(ink, max(1.4, area.width()/10),
                             Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    def point(x, y):
        return QPointF(area.left()+area.width()*x, area.top()+area.height()*y)
    if Qt.CheckState(state) == Qt.CheckState.PartiallyChecked:
        painter.drawLine(point(.26,.5), point(.74,.5))
    else:
        painter.drawPolyline(_QtGui.QPolygonF([point(.24,.5),point(.43,.7),point(.77,.3)]))
    painter.restore()


class QCheckBox(_LocalizedWidget, _QtWidgets.QCheckBox):
    _initial_text = ('setText', 'text')

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_CheckBox, option)
        rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        paint_check_indicator(painter, rect, self.checkState(), enabled=self.isEnabled())


class QToolButton(_LocalizedWidget, _QtWidgets.QToolButton):
    pass


class QGroupBox(_LocalizedWidget, _QtWidgets.QGroupBox):
    _initial_text = ('setTitle', 'title')


class QAction(_LocalizedWidget, _QtGui.QAction):
    _initial_text = ('setText', 'text')


class QDialog(_LocalizedWidget, _QtWidgets.QDialog):
    pass


class _SavedPath(_QtWidgets.QPlainTextEdit):
    def __init__(self, path, parent):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setLineWrapMode(self.LineWrapMode.NoWrap)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.setPlainText(str(path))
        self.viewport().setCursor(Qt.PointingHandCursor)
        self.setStyleSheet('QPlainTextEdit {color:palette(link); text-decoration:underline;}')
        self.setFixedWidth(min(520, int(self.screen().availableGeometry().width() * .72)))
        self.setFixedHeight(self.fontMetrics().lineSpacing() + self.horizontalScrollBar().sizeHint().height()
                            + 2 * (self.frameWidth() + int(self.document().documentMargin())) + 4)

    def mouseReleaseEvent(self,event):
        super().mouseReleaseEvent(event)
        if event.button()==Qt.LeftButton and not self.textCursor().hasSelection():
            from ui.path_links import reveal
            reveal(self.toPlainText())

    def wheelEvent(self, event):
        bar = self.horizontalScrollBar()
        pixels, angle = event.pixelDelta(), event.angleDelta()
        delta = pixels.x() or pixels.y() or (angle.x() or angle.y()) / 120 * bar.singleStep() * 3
        bar.setValue(bar.value() - round(delta))
        event.accept()


class QMessageBox(_LocalizedWidget, _QtWidgets.QMessageBox):
    @staticmethod
    def information(parent, title, text, *args, paths=(), **kwargs):
        if not paths:
            return _QtWidgets.QMessageBox.information(parent, title, text, *args, **kwargs)
        box = QMessageBox(QMessageBox.Information, title, text, QMessageBox.Ok, parent)
        buttons = box.findChild(_QtWidgets.QDialogButtonBox)
        layout = box.layout()
        layout.removeWidget(buttons)
        for path in paths:
            layout.addWidget(_SavedPath(path, box), layout.rowCount(), 0, 1, -1)
        layout.addWidget(buttons, layout.rowCount(), 0, 1, -1)
        result = box.exec()
        box.deleteLater()
        return result

    def setInformativeText(self, text):
        super().setInformativeText(display_text(text))
        bind_text(self, 'informativeText', text, 'setInformativeText', 'informativeText')

    def setDetailedText(self, text):
        super().setDetailedText(display_text(text))
        bind_text(self, 'detailedText', text, 'setDetailedText', 'detailedText')

    def addButton(self, *args):
        button = super().addButton(*args)
        if args and isinstance(args[0], TranslatedText):
            bind_text(button, 'text', args[0])
        return button


class QDialogButtonBox(_LocalizedWidget, _QtWidgets.QDialogButtonBox):
    def addButton(self, *args):
        button = super().addButton(*args)
        if args and isinstance(args[0], TranslatedText):
            bind_text(button, 'text', args[0])
        return button


class QMenu(_LocalizedWidget, _QtWidgets.QMenu):
    _initial_text = ('setTitle', 'title')

    def addAction(self, *args, **kwargs):
        action = super().addAction(*args, **kwargs)
        text = next((value for value in args if isinstance(value, TranslatedText)), None)
        if action is not None and text is not None:
            bind_text(action, 'text', text)
        return action


class QStatusBar(_LocalizedWidget, _QtWidgets.QStatusBar):
    def showMessage(self, text, timeout=0):
        self._message_deadline = time.monotonic()+timeout/1000 if timeout else None
        super().showMessage(display_text(text), timeout)
        def apply(owner, value):
            remaining = round((owner._message_deadline-time.monotonic())*1000) if owner._message_deadline else 0
            if owner._message_deadline and remaining <= 0:
                _QtWidgets.QStatusBar.clearMessage(owner)
                return
            _QtWidgets.QStatusBar.showMessage(owner, value, remaining)
        bind_text(self, 'message', text, apply, 'currentMessage')


class QMainWindow(_LocalizedWidget, _QtWidgets.QMainWindow):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setStatusBar(QStatusBar(self))


class QTextEdit(_LocalizedWidget, _QtWidgets.QTextEdit):
    _initial_text = ('setText', 'toHtml')

    def setText(self, text):
        _QtWidgets.QTextEdit.setText(self,display_text(text))
        bind_text(self, 'content', text, 'setText', 'toHtml')

    def setHtml(self, text):
        super().setHtml(display_text(text))
        bind_text(self, 'content', text, 'setHtml', 'toHtml')

    def setPlainText(self, text):
        super().setPlainText(display_text(text))
        bind_text(self, 'content', text, 'setPlainText', 'toPlainText')

    def setPlaceholderText(self, text):
        super().setPlaceholderText(display_text(text))
        bind_text(self, 'placeholderText', text, 'setPlaceholderText', 'placeholderText')


class QPlainTextEdit(_LocalizedWidget, _QtWidgets.QPlainTextEdit):
    _initial_text = ('setPlainText', 'toPlainText')

    def setPlainText(self, text):
        super().setPlainText(display_text(text))
        bind_text(self, 'content', text, 'setPlainText', 'toPlainText')

    def setPlaceholderText(self, text):
        super().setPlaceholderText(display_text(text))
        bind_text(self, 'placeholderText', text, 'setPlaceholderText', 'placeholderText')


class QProgressDialog(_LocalizedWidget, _QtWidgets.QProgressDialog):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if args and isinstance(args[0], TranslatedText):
            bind_text(self, 'labelText', args[0], 'setLabelText', 'labelText')
        if len(args) > 1 and isinstance(args[1], TranslatedText):
            bind_text(self, 'cancelButtonText', args[1], 'setCancelButtonText', None)

    def setLabelText(self, text):
        super().setLabelText(display_text(text))
        bind_text(self, 'labelText', text, 'setLabelText', 'labelText')


class QTabWidget(_LocalizedWidget, _QtQTabWidget):
    def _bind_tab(self, index, text):
        page = self.widget(index)
        if page is None:
            return
        reference = weakref.ref(page)
        def get(owner):
            from shiboken6 import isValid
            page = reference()
            index = owner.indexOf(page) if page is not None and isValid(page) else -1
            return _QtQTabWidget.tabText(owner,index) if index >= 0 else None
        def apply(owner, value):
            from shiboken6 import isValid
            page = reference()
            index = owner.indexOf(page) if page is not None and isValid(page) else -1
            if index >= 0:
                _QtQTabWidget.setTabText(owner,index,value)
        bind_text(self, ('tab',id(page)), text, apply, get)

    def addTab(self, *args):
        index = super().addTab(*(display_text(value) for value in args))
        self._bind_tab(index, args[-1])
        return index

    def insertTab(self, *args):
        index = super().insertTab(*(display_text(value) for value in args))
        self._bind_tab(index, args[-1])
        return index

    def setTabText(self, index, text):
        super().setTabText(index,display_text(text))
        self._bind_tab(index,text)

    def tabText(self, index):
        source = bound_text(self, ('tab',id(self.widget(index))), None)
        return tr(source) if source is not None else super().tabText(index)


class QLineEdit(_QtQLineEdit):
    """Single-line edit that exposes clipped content through its tooltip."""

    def __init__(self, *args, comma_separated=False, **kwargs):
        super().__init__(*args, **kwargs)
        if comma_separated:
            # A partial last ID or frame range would silently change the edit scope.
            self.setMaxLength(2**31 - 1)
            self.textChanged.connect(self._normalize_commas)
            self._normalize_commas(self.text())
        self.textChanged.connect(self._sync_content_tooltip)
        self._sync_content_tooltip(self.text())

    def _normalize_commas(self, text):
        if "，" in text:
            import re
            pos = self.cursorPosition()
            self.setText(re.sub("， *", ", ", text))
            self.setCursorPosition(len(re.sub("， *", ", ", text[:pos])))

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        # Programmatic frame updates deliberately block textChanged signals.
        self._sync_content_tooltip(self.text())

    def setToolTip(self, text: str) -> None:
        self.setProperty("helpText", str(display_text(text)))
        bind_text(self,'helpText',text,lambda owner,value: owner.setProperty('helpText',value),lambda owner: owner.property('helpText'))
        self._sync_content_tooltip(self.currentText() if hasattr(self, "currentText") else self.text())

    def setPlaceholderText(self, text):
        super().setPlaceholderText(display_text(text))
        bind_text(self,'placeholderText',text,'setPlaceholderText','placeholderText')

    @Slot(str)
    def _sync_content_tooltip(self, text: str) -> None:
        super().setToolTip(str(text))


class QComboBox(_QtQComboBox):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from ui.localized_views import ChoiceDelegate
        from ui.help_text import combo_content_tips
        combo_content_tips(self)
        self.setItemDelegate(ChoiceDelegate(self))
        self.currentTextChanged.connect(self._sync_content_tooltip)
        self._sync_content_tooltip(self.currentText())

    def add_translated_item(self, text, data):
        index = self.count()
        self.addItem(display_text(text), data)
        bind_text(self, ('choice', index), text, lambda combo, value: combo.setItemText(index, value),
                  lambda combo: combo.itemText(index))

    def setCurrentText(self, text: str) -> None:  # noqa: N802
        super().setCurrentText(text)
        self._sync_content_tooltip(self.currentText())

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        super().setCurrentIndex(index)
        self._sync_content_tooltip(self.currentText())

    def setEditText(self, text: str) -> None:  # noqa: N802
        super().setEditText(text)
        self._sync_content_tooltip(self.currentText())

    def setToolTip(self, text: str) -> None:
        self.setProperty("helpText", str(display_text(text)))
        bind_text(self,'helpText',text,lambda owner,value: owner.setProperty('helpText',value),lambda owner: owner.property('helpText'))
        self._sync_content_tooltip(self.currentText() if hasattr(self, "currentText") else self.text())

    @Slot(str)
    def _sync_content_tooltip(self, text: str) -> None:
        super().setToolTip(self.displayText(str(text)))

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()

    def displayText(self,value):
        return value if self.property('translateChoices') is False else tr(value)

    def paintEvent(self,event):
        option=QStyleOptionComboBox();self.initStyleOption(option)
        option.currentText=self.displayText(option.currentText)
        painter=QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox,option)
        if self.property('clipCurrentText'):
            rect = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                               QStyle.SubControl.SC_ComboBoxEditField, self)
            painter.setClipRect(rect)
            painter.drawItemText(rect, int(Qt.AlignLeft | Qt.AlignVCenter), option.palette, self.isEnabled(),
                                 option.currentText, _QtGui.QPalette.ColorRole.ButtonText)
        else:
            painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel,option)

    def showPopup(self):
        width=max((self.fontMetrics().horizontalAdvance(self.displayText(self.itemText(i))) for i in range(self.count())),default=0)+48
        self.view().setMinimumWidth(min(max(self.width(),width),self.screen().availableGeometry().width()-20))
        super().showPopup()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in {
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
            Qt.Key.Key_PageUp,
            Qt.Key.Key_PageDown,
        } and not self.view().isVisible():
            event.ignore()
            return
        super().keyPressEvent(event)


class _ResolvedChoiceDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.text = self.parent().displayText(option.text)


class ResolvedComboBox(QComboBox):
    """Show runtime details without changing the setting or its signals."""
    def __init__(self, *args, **kwargs):
        self._resolutions = {}
        super().__init__(*args, **kwargs)
        self.setItemDelegate(_ResolvedChoiceDelegate(self))

    def displayText(self, value):
        detail = self._resolutions.get(value.lower(), '')
        return f'{tr(value)} ({tr(detail)})' if detail else tr(value)

    def setResolution(self, value, detail):
        key = value.lower()
        if self._resolutions.get(key) == detail:
            return
        self._resolutions[key] = detail
        for index in range(self.count()):
            if self.itemText(index).lower() == key:
                self.setItemData(index, self.displayText(self.itemText(index)), Qt.ItemDataRole.ToolTipRole)
        self._sync_content_tooltip(self.currentText())
        self.update()
        self.updateGeometry()
        # Resolve the popup viewport only while it is actually in use.
        if self.isVisible() and self.view().isVisible():
            self.view().viewport().update()

    def sizeHint(self):
        size = super().sizeHint()
        size.setWidth(max(size.width(), self.fontMetrics().horizontalAdvance(self.displayText(self.currentText())) + 30))
        return size

    def showPopup(self):
        width = max((self.fontMetrics().horizontalAdvance(self.displayText(self.itemText(i)))
                     for i in range(self.count())), default=0) + 48
        screen = self.screen().availableGeometry()
        self.view().setMinimumWidth(min(max(self.width(), width), screen.width() - 20))
        super().showPopup()
        popup = self.view().window()
        if popup.x() + popup.width() > screen.right() + 1:
            popup.move(max(screen.left(), screen.right() + 1 - popup.width()), popup.y())

    def _sync_content_tooltip(self, text):
        super()._sync_content_tooltip(self.displayText(text))


class _LocalizedHeaders:
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        from ui.localized_views import HeaderView
        self.setHorizontalHeader(HeaderView(Qt.Orientation.Horizontal,self))
        self.setVerticalHeader(HeaderView(Qt.Orientation.Vertical,self))


class QTableWidget(_LocalizedHeaders,_QtTableWidget):
    def setHorizontalHeaderLabels(self, labels):
        super().setHorizontalHeaderLabels([display_text(text) for text in labels])
        for column, text in enumerate(labels):
            bind_item_text(self.horizontalHeaderItem(column), 'text', text)

    def setVerticalHeaderLabels(self, labels):
        super().setVerticalHeaderLabels([display_text(text) for text in labels])
        for row, text in enumerate(labels):
            bind_item_text(self.verticalHeaderItem(row), 'text', text)


class QTableView(_LocalizedHeaders,_QtTableView):
    pass


class CyclicTriStateCheckBox(QCheckBox):
    """Tri-state checkbox with the requested cycle: Checked/PartiallyChecked/Unchecked."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setTristate(True)

    def nextCheckState(self) -> None:  # noqa: N802
        state = self.checkState()
        if state == Qt.CheckState.Checked:
            self.setCheckState(Qt.CheckState.PartiallyChecked)
        elif state == Qt.CheckState.PartiallyChecked:
            self.setCheckState(Qt.CheckState.Unchecked)
        else:
            self.setCheckState(Qt.CheckState.Checked)


class SimpleIntEdit(QLineEdit):
    valueChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._minimum = -2147483648
        self._maximum = 2147483647
        self._value = 0
        self._empty_value = None
        self._base_min_width = 34
        self._auto_minimum_width = True
        self._preferred_width: int | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.textEdited.connect(self._text_edited)
        self.editingFinished.connect(self._normalize_text)

    def setRange(self, minimum: int, maximum: int) -> None:  # noqa: N802
        self._minimum = int(minimum)
        self._maximum = int(maximum)
        self._set_validator()
        self.setValue(self._value)

    def _set_validator(self):
        validator = self.validator()
        if isinstance(validator, QIntValidator):
            validator.setRange(self._minimum, self._maximum)
        else:
            self.setValidator(QIntValidator(self._minimum, self._maximum, self))

    def setSpecialValueText(self, _text: str) -> None:  # noqa: N802
        return

    def setSingleStep(self, _step: int) -> None:  # noqa: N802
        return

    def setBaseMinimumWidth(self, width: int) -> None:  # noqa: N802
        self._base_min_width = max(1, int(width))
        self._update_minimum_width()

    def setAutoMinimumWidth(self, enabled: bool) -> None:  # noqa: N802
        self._auto_minimum_width = bool(enabled)
        self._update_minimum_width()

    def setPreferredWidth(self, width: int) -> None:  # noqa: N802
        self._preferred_width = max(1, int(width))
        self.updateGeometry()

    def sizeHint(self):  # noqa: N802
        hint = super().sizeHint()
        if self._preferred_width is not None:
            hint.setWidth(self._preferred_width)
        return hint

    def setEmptyValue(self, value: int) -> None:
        self._empty_value = int(value)

    def focusOutEvent(self, event) -> None:
        if self._empty_value is not None:
            self._normalize_text()
        super().focusOutEvent(event)

    def value(self) -> int:
        parsed = safe_int(self.text(), None)
        if parsed is None:
            if not self.text().strip() and self._empty_value is not None:
                self._value = self._clamp(self._empty_value)
            return int(self._value)
        self._value = self._clamp(parsed)
        return int(self._value)

    def setValue(self, value: int) -> None:  # noqa: N802
        new_value = self._clamp(value)
        changed = new_value != self._value
        self._value = new_value
        self.setText(str(new_value))
        self._update_minimum_width()
        if changed:
            self.valueChanged.emit(int(new_value))

    def _clamp(self, value: Any) -> int:
        parsed = safe_int(value, self._value)
        if parsed is None:
            parsed = self._minimum
        return max(self._minimum, min(self._maximum, int(parsed)))

    def _text_edited(self, text: str) -> None:
        parsed = safe_int(text, None)
        if parsed is None:
            return
        new_value = self._clamp(parsed)
        if new_value != self._value:
            self._value = new_value
            self.valueChanged.emit(int(new_value))

    def _normalize_text(self) -> None:
        self.setValue(self.value())

    def _update_minimum_width(self) -> None:
        if not self._auto_minimum_width:
            self.setMinimumWidth(0)
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            return
        width = max(self._base_min_width, self.fontMetrics().horizontalAdvance(str(self._value)) + 18)
        self.setMinimumWidth(width)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)


class FrameTimeEdit(SimpleIntEdit):
    """Display elapsed time while keeping the public value in integer frames."""
    def __init__(self, to_seconds, to_frame, show_hours, parent=None):
        self.time_mode = False
        self.to_seconds, self.to_frame, self.show_hours = to_seconds, to_frame, show_hours
        super().__init__(parent)

    def _set_validator(self):
        validator = self.validator()
        if self.time_mode:
            if not isinstance(validator, QRegularExpressionValidator):
                self.setValidator(QRegularExpressionValidator(
                    QRegularExpression(r'(?:\d+:)?\d+:[0-5]\d(?:\.\d{0,3})?'), self))
        else:
            super()._set_validator()

    def set_time_mode(self, enabled):
        value = self.value()
        self.time_mode = bool(enabled)
        self._set_validator()
        self.setValue(value)

    def value(self):
        if not self.time_mode:
            return super().value()
        if self.text() == getattr(self, '_formatted_time', None):
            return int(self._value)
        from media.video_timeline import parse_video_time
        try:
            self._value = self._clamp(self.to_frame(parse_video_time(self.text())))
        except ValueError:
            pass
        return int(self._value)

    def setValue(self, value):
        if not self.time_mode:
            return super().setValue(value)
        from media.video_timeline import format_video_time
        value = self._clamp(value)
        changed = value != self._value
        self._value = value
        self._formatted_time = format_video_time(self.to_seconds(value), show_hours=self.show_hours())
        self.setText(self._formatted_time)
        self._update_minimum_width()
        if changed:
            self.valueChanged.emit(value)

    def _text_edited(self, text):
        if not self.time_mode:
            return super()._text_edited(text)
        old = self._value
        value = self.value()
        if value != old:
            self.valueChanged.emit(value)

    def _update_minimum_width(self):
        super()._update_minimum_width()
        if self.time_mode:
            self.setMinimumWidth(max(self._base_min_width, self.fontMetrics().horizontalAdvance(self.text())+18))


class OptionalFrameEdit(SimpleIntEdit):
    """An unset trajectory endpoint stays empty after focus leaves the field."""
    def _update_minimum_width(self):
        if self._preferred_width is None:
            super()._update_minimum_width()
        else:
            self.setMinimumWidth(self._preferred_width)

    def value(self):
        return super().value() if self.text().strip() else 0

    def _normalize_text(self):
        if self.text().strip():
            super()._normalize_text()


class SimpleFloatEdit(QLineEdit):
    valueChanged = Signal(float)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._minimum = -1.0e12
        self._maximum = 1.0e12
        self._decimals = 1
        self._display_decimals: int | None = None
        self._value = 0.0
        self._base_min_width = 42
        self._auto_minimum_width = True
        self._preferred_width: int | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.textEdited.connect(self._text_edited)
        self.editingFinished.connect(self._normalize_text)
        self._update_validator()

    def setRange(self, minimum: float, maximum: float) -> None:  # noqa: N802
        self._minimum = float(minimum)
        self._maximum = float(maximum)
        self._update_validator()
        self.setValue(self._value)

    def setDecimals(self, decimals: int) -> None:  # noqa: N802
        self._decimals = max(0, int(decimals))
        self._update_validator()
        self.setValue(self._value)

    def setDisplayDecimals(self, decimals: int | None) -> None:  # noqa: N802
        """Set display precision without reducing accepted input precision."""
        self._display_decimals = None if decimals is None else max(0, int(decimals))
        self.setValue(self.value())

    def setSingleStep(self, _step: float) -> None:  # noqa: N802
        return

    def setSpecialValueText(self, _text: str) -> None:  # noqa: N802
        return

    def setBaseMinimumWidth(self, width: int) -> None:  # noqa: N802
        self._base_min_width = max(1, int(width))
        self._update_minimum_width()

    def setAutoMinimumWidth(self, enabled: bool) -> None:  # noqa: N802
        self._auto_minimum_width = bool(enabled)
        self._update_minimum_width()

    def setPreferredWidth(self, width: int) -> None:  # noqa: N802
        self._preferred_width = max(1, int(width))
        self.updateGeometry()

    def sizeHint(self):  # noqa: N802
        hint = super().sizeHint()
        if self._preferred_width is not None:
            hint.setWidth(self._preferred_width)
        return hint

    def value(self) -> float:
        parsed = safe_float(self.text(), math.nan)
        if not math.isfinite(parsed):
            return float(self._value)
        self._value = self._clamp(parsed)
        return float(self._value)

    def setValue(self, value: float) -> None:  # noqa: N802
        new_value = self._clamp(value)
        changed = not math.isclose(new_value, self._value, rel_tol=0.0, abs_tol=10 ** (-(self._decimals + 2)))
        self._value = new_value
        self.setText(self._format_value(new_value))
        self._update_minimum_width()
        if changed:
            self.valueChanged.emit(float(new_value))

    def _clamp(self, value: Any) -> float:
        parsed = safe_float(value, self._value)
        if not math.isfinite(parsed):
            parsed = self._minimum
        return max(self._minimum, min(self._maximum, float(parsed)))

    def _format_value(self, value: float) -> str:
        decimals = self._decimals if self._display_decimals is None else self._display_decimals
        if decimals <= 0:
            return str(int(round(value)))
        text = f"{float(value):.{decimals}f}"
        if self._display_decimals is not None:
            text = text.rstrip("0").rstrip(".")
        return text

    def _text_edited(self, text: str) -> None:
        parsed = safe_float(text, math.nan)
        if not math.isfinite(parsed):
            return
        new_value = self._clamp(parsed)
        if not math.isclose(new_value, self._value, rel_tol=0.0, abs_tol=10 ** (-(self._decimals + 2))):
            self._value = new_value
            self.valueChanged.emit(float(new_value))

    def _normalize_text(self) -> None:
        self.setValue(self.value())

    def _update_validator(self) -> None:
        validator = QDoubleValidator(self._minimum, self._maximum, self._decimals, self)
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        self.setValidator(validator)

    def _update_minimum_width(self) -> None:
        if not self._auto_minimum_width:
            self.setMinimumWidth(0)
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            return
        width = max(self._base_min_width, self.fontMetrics().horizontalAdvance(self.text() or self._format_value(self._value)) + 18)
        self.setMinimumWidth(width)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)


def configure_decoder_combo(widget: QComboBox) -> QComboBox:
    width = max(56, widget.sizeHint().width() // 2)
    widget.setMinimumWidth(width)
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return widget


class ContentSizedTabs(QTabWidget):
    """Keep new optional pages out of legacy pages' height calculations."""
    def __init__(self, *args):
        super().__init__(*args)
        self.optional_page = None
        self.currentChanged.connect(self.updateGeometry)

    def _hint(self, minimum=False):
        hint = super().minimumSizeHint() if minimum else super().sizeHint()
        pages = [self.widget(i) for i in range(self.count())]
        if not pages:
            return hint
        heights = {p: (p.minimumSizeHint() if minimum else p.sizeHint()).height() for p in pages}
        chrome = hint.height()-max(heights.values())
        chosen = [p for p in pages if p is not self.optional_page]
        return QSize(hint.width(), max(heights[p] for p in chosen)+chrome)

    def sizeHint(self):
        return self._hint()

    def minimumSizeHint(self):
        return self._hint(True)
