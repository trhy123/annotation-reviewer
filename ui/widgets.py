from __future__ import annotations
from PySide6.QtCore import QSize
from PySide6.QtCore import Qt
from PySide6.QtCore import Signal
from PySide6.QtCore import Slot
from PySide6.QtGui import QDoubleValidator
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import QCheckBox
from PySide6.QtWidgets import QComboBox
from PySide6.QtWidgets import QLineEdit
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtWidgets import QTabWidget
from PySide6.QtWidgets import QWidget
from PySide6.QtWidgets import QStyledItemDelegate, QStyle, QStyleOptionComboBox, QStylePainter
from PySide6.QtWidgets import QTableWidget as _QtTableWidget, QTableView as _QtTableView
from app.i18n import tr
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
import math


_QtQLineEdit = QLineEdit
_QtQComboBox = QComboBox


class QLineEdit(_QtQLineEdit):
    """Single-line edit that exposes clipped content through its tooltip."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.textChanged.connect(self._sync_content_tooltip)
        self._sync_content_tooltip(self.text())

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        # Programmatic frame updates deliberately block textChanged signals.
        self._sync_content_tooltip(self.text())

    def setToolTip(self, text: str) -> None:
        self.setProperty("helpText", str(text))
        self._sync_content_tooltip(self.currentText() if hasattr(self, "currentText") else self.text())

    @Slot(str)
    def _sync_content_tooltip(self, text: str) -> None:
        super().setToolTip(str(text))


class QComboBox(_QtQComboBox):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from ui.localized_views import ChoiceDelegate
        self.setItemDelegate(ChoiceDelegate(self))
        from ui.help_text import combo_content_tips
        combo_content_tips(self)
        self.currentTextChanged.connect(self._sync_content_tooltip)
        self._sync_content_tooltip(self.currentText())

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
        self.setProperty("helpText", str(text))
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
        return f'{tr(value)} ({detail})' if detail else tr(value)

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

    def paintEvent(self, event):
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        option.currentText = self.displayText(option.currentText)
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)


class _LocalizedHeaders:
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        from ui.localized_views import HeaderView
        self.setHorizontalHeader(HeaderView(Qt.Orientation.Horizontal,self))
        self.setVerticalHeader(HeaderView(Qt.Orientation.Vertical,self))


class QTableWidget(_LocalizedHeaders,_QtTableWidget):
    pass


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
        self._base_min_width = 34
        self._auto_minimum_width = True
        self._preferred_width: int | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.textEdited.connect(self._text_edited)
        self.editingFinished.connect(self._normalize_text)

    def setRange(self, minimum: int, maximum: int) -> None:  # noqa: N802
        self._minimum = int(minimum)
        self._maximum = int(maximum)
        self.setValidator(QIntValidator(self._minimum, self._maximum, self))
        self.setValue(self._value)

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

    def value(self) -> int:
        parsed = safe_int(self.text(), None)
        if parsed is None:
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


class OptionalFrameEdit(SimpleIntEdit):
    """An unset trajectory endpoint stays empty after focus leaves the field."""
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
