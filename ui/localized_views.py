"""Translate display labels while preserving combo values and table column identities."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QStyledItemDelegate, QHeaderView, QStyleOptionHeader, QStyle
from app.i18n import tr


class ChoiceDelegate(QStyledItemDelegate):
    def initStyleOption(self,option,index):
        super().initStyleOption(option,index)
        option.text=self.parent().displayText(option.text)


class HeaderView(QHeaderView):
    def paintSection(self,painter,rect,index):
        option=QStyleOptionHeader()
        self.initStyleOption(option);self.initStyleOptionForIndex(option,index)
        option.rect=rect;option.text=tr(option.text)
        painter.save();self.style().drawControl(QStyle.ControlElement.CE_Header,option,painter,self);painter.restore()

    def sectionSizeFromContents(self,index):
        size=super().sectionSizeFromContents(index)
        text=str(self.model().headerData(index,self.orientation(),Qt.ItemDataRole.DisplayRole) or '')
        if self.orientation()==Qt.Orientation.Horizontal:
            size.setWidth(max(size.width(),self.fontMetrics().horizontalAdvance(tr(text))+20))
        return size
