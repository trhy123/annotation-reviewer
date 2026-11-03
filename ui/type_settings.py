"""Verification settings drafts and session-previewable event definitions."""
from app.i18n import tr
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableWidgetItem, QHeaderView, QAbstractItemView, QPushButton, QHBoxLayout, QVBoxLayout, QDialog, QLabel, QColorDialog, QMessageBox
from ui.widgets import QTableWidget
from core.type_catalog import EVENT_FIELDS,VERIFY_FIELDS,validate_catalog
from ui.help_text import help_message,set_help


class TypeSettingsTable(QTableWidget):
    def __init__(self,rows,group,parent=None):
        super().__init__(0,5,parent)
        self.group=group
        self.fields=('key',)+(VERIFY_FIELDS if group=='verify_types' else EVENT_FIELDS)
        self.setHorizontalHeaderLabels(['Internal field','Enabled','Question','Boutlist field','Sync'] if group=='verify_types'
            else ['Internal key','Enabled','Name','Color','Band'])
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.horizontalHeader().setStretchLastSection(False)
        self.setMinimumHeight(155)
        self.setMaximumHeight(230)
        self.reset_definitions(rows)
        for column,field in enumerate(self.fields):
            self.setColumnWidth(column,58 if field=='enabled' else 38 if field in ('sync','band') else 118 if field=='column' else 135)
        self.horizontalHeader().setSectionResizeMode(self.fields.index('question' if group=='verify_types' else 'name'),QHeaderView.ResizeMode.Stretch)
        self.clearSelection();self.setCurrentCell(-1,-1)
        set_help(self,help_message('types.'+group))
        self.cellDoubleClicked.connect(self.choose_color)
        self.itemChanged.connect(self.update_item_tip)

    def update_item_tip(self,item):
        if item.toolTip()!=item.text():
            item.setToolTip(tr(item.text()))
        if self.group=='verify_types' and item.column()==self.fields.index('column'):
            self.update_sync(item.row())

    def update_sync(self,row):
        item=self.item(row,self.fields.index('sync'))
        if item is None:
            return
        available=bool(self.item(row,self.fields.index('column')).text().strip())
        if not available:
            item.setCheckState(Qt.CheckState.Unchecked)
        item.setFlags(item.flags()|Qt.ItemFlag.ItemIsEnabled if available else item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
        item.setToolTip(help_message('types.sync'))

    def choose_color(self,row,column):
        if self.fields[column]!='color':
            return
        item=self.item(row,column)
        color=QColorDialog.getColor(QColor(item.text()),self,tr('Event color'))
        if color.isValid():
            item.setText(color.name())
            item.setForeground(color)

    def add_definition(self,row=None):
        if row is None:
            keys={self.item(i,0).text() for i in range(self.rowCount())}
            number=1
            while 'custom_'+str(number) in keys:
                number+=1
            row=dict(key='custom_'+str(number),enabled=True,sync=False,question='Review this item',column='',name='New event',color='#FF9628',band=1)
        blocked=self.blockSignals(True)
        index=self.rowCount();self.insertRow(index)
        for column,field in enumerate(self.fields):
            value=row[field];item=QTableWidgetItem('' if isinstance(value,bool) else str(value))
            if isinstance(value,bool):
                item.setFlags((item.flags()|Qt.ItemFlag.ItemIsUserCheckable)&~Qt.ItemFlag.ItemIsEditable)
                item.setCheckState(Qt.CheckState.Checked if value else Qt.CheckState.Unchecked)
            if field=='key':
                item.setData(Qt.ItemDataRole.UserRole,str(value))
            if field=='color':
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setForeground(QColor(str(value)))
            item.setToolTip(tr(item.text()))
            self.setItem(index,column,item)
        if self.group=='verify_types':
            self.update_sync(index)
        self.setCurrentCell(index,0)
        self.blockSignals(blocked)
        if not blocked:
            self.itemChanged.emit(self.item(index,0))

    def reset_definitions(self,rows):
        blocked=self.blockSignals(True)
        self.setRowCount(0)
        for row in rows:
            self.add_definition(row)
        self.blockSignals(blocked)

    def definitions(self):
        rows=[]
        for index in range(self.rowCount()):
            row={}
            for column,field in enumerate(self.fields):
                item=self.item(index,column)
                row[field]=item.checkState()==Qt.CheckState.Checked if field in ('enabled','sync') else item.text().strip()
            rows.append(row)
        return rows

    def delete_selected(self):
        for index in sorted({item.row() for item in self.selectedItems()},reverse=True):
            self.removeRow(index)

    def move_selected(self,direction):
        selected={item.row() for item in self.selectedItems()}
        if not selected:
            return
        rows=self.definitions()
        for index in sorted(selected,reverse=direction>0):
            other=index+direction
            if 0<=other<len(rows) and other not in selected:
                rows[index],rows[other]=rows[other],rows[index]
                selected.remove(index);selected.add(other)
        self.reset_definitions(rows)
        self.clearSelection()
        for index in sorted(selected):
            for column in range(self.columnCount()):
                self.item(index,column).setSelected(True)


def table_buttons(table,window):
    layout=QHBoxLayout()
    add=QPushButton(tr('Add'));add.clicked.connect(lambda:table.add_definition())
    delete=QPushButton(tr('Delete'));delete.clicked.connect(table.delete_selected)
    set_help(add,help_message('types.add'))
    set_help(delete,help_message('types.delete'))
    layout.addWidget(add)
    layout.addWidget(delete)
    layout.addStretch(1)
    table.itemChanged.connect(window.schedule_settings_dirty_state)
    table.model().rowsRemoved.connect(window.schedule_settings_dirty_state)
    table.model().rowsInserted.connect(window.schedule_settings_dirty_state)
    return layout


class EventTypesDialog(QDialog):
    def __init__(self,window):
        super().__init__(window,Qt.WindowType.Window)
        self.reviewer=window
        self.setWindowTitle(tr('Event types'));self.resize(760,310)
        layout=QVBoxLayout(self)
        self.table=window.event_types_table=TypeSettingsTable(window.event_types,'event_types')
        layout.addWidget(self.table)
        controls=table_buttons(self.table,window)
        up=QPushButton(tr('Up'));down=QPushButton(tr('Down'))
        up.clicked.connect(lambda:self.move(-1));down.clicked.connect(lambda:self.move(1))
        set_help(up,help_message('types.up'));set_help(down,help_message('types.down'))
        controls.insertWidget(2,up)
        controls.insertWidget(3,down)
        save=QPushButton(tr('Save settings'));save.clicked.connect(window.save_type_settings)
        close=QPushButton(tr('Close'));close.clicked.connect(self.accept)
        cancel=QPushButton(tr('Cancel'));cancel.clicked.connect(self.reject)
        set_help(close,help_message('types.close'));set_help(cancel,help_message('types.cancel'))
        controls.addWidget(save)
        controls.addWidget(close)
        controls.addWidget(cancel)
        layout.addLayout(controls)
        label=QLabel(help_message('types.event_types'));label.setWordWrap(True);layout.addWidget(label)
        self.table.itemChanged.connect(self.preview)
        self.table.model().rowsInserted.connect(self.preview)
        self.table.model().rowsRemoved.connect(self.preview)
        self.settings_saved()

    def settings_saved(self):
        self.original=[dict(row) for row in self.reviewer.event_types]

    def preview(self,*_args):
        try:
            rows=validate_catalog(self.table.definitions(),'event_types')
        except (ValueError,TypeError,AttributeError):
            return
        if rows!=self.reviewer.event_types:
            self.reviewer.event_types=rows
            self.reviewer.refresh_event_type_controls()
        self.reviewer.schedule_settings_dirty_state()

    def move(self,direction):
        self.table.move_selected(direction)
        self.preview()

    def accept(self):
        self.setFocus()
        try:
            validate_catalog(self.table.definitions(),'event_types')
        except (ValueError,TypeError) as exc:
            QMessageBox.warning(self,tr('Invalid type settings'),tr(str(exc)))
            return
        self.preview()
        super().accept()

    def reject(self):
        self.table.reset_definitions(self.original)
        self.reviewer.event_types=[dict(row) for row in self.original]
        self.reviewer.refresh_event_type_controls()
        self.reviewer.schedule_settings_dirty_state()
        super().reject()


def show_event_types(window):
    dialog=getattr(window,'event_types_dialog',None)
    if dialog is None:
        dialog=window.event_types_dialog=EventTypesDialog(window)
    if not dialog.isVisible():
        dialog.settings_saved()
    dialog.show();dialog.raise_();dialog.activateWindow()
