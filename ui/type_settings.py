"""Verification settings drafts and session-previewable event definitions."""
from app.i18n import tr
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableWidgetItem, QHeaderView, QAbstractItemView, QHBoxLayout, QVBoxLayout, QColorDialog, QMessageBox
from ui.widgets import QPushButton, QDialog, QLabel
from ui.widgets import QTableWidget,QComboBox
from core.type_catalog import CATALOG_FIELDS,validate_catalog
from ui.help_text import help_message,set_help


class TypeSettingsTable(QTableWidget):
    def __init__(self,rows,group,parent=None):
        super().__init__(0,1+len(CATALOG_FIELDS[group]),parent)
        self.group=group
        self.fields=('key',)+CATALOG_FIELDS[group]
        self.setHorizontalHeaderLabels(['Internal field','Enabled/Sync','Boutlist field','Tip'] if group=='boutlist_sync' else
            ['Internal field','Enabled','Question','Boutlist field','Sync','Input type','Choices (a|b|c)','Tip','Choice labels','Blank label'] if group=='verify_types'
            else ['Internal key','Enabled','Name','Color','Band','Priority','Tip'])
        tips=(['Unique stored field name: letters, digits and underscores, starting with a letter.',
            'Include this field in the review dialog.', 'Question text shown exactly as entered.',
            'Existing Boutlist column to update.', 'Update the mapped Boutlist column after saving a confirmed review.',
            'Dropdown allows Not reviewed; text accepts free input; checkbox has checked and unchecked states without a blank state.',
            'Dropdown only: separate stored values with |, for example 1|0. Not reviewed is added automatically; text and checkbox ignore this column.',
            'Project-specific explanation shown on hover, exactly as entered.',
            'Optional display labels separated by |, one for each stored choice in the same order. Blank uses the stored values.',
            'Label for the empty dropdown value. Blank uses Not reviewed.']
            if group=='verify_types' else ['Unique stored event key.','Enable this event type.','Event name shown exactly as entered.','Event color in #RRGGBB format.','Band: 0 hides it; 1, 2 or 3 chooses a timeline row.','Smaller numbers draw on top. Blank uses the event type order.','Project-specific explanation shown on hover, exactly as entered.'])
        if group=='boutlist_sync':
            tips=['Internal annotation metadata field. Add or remove rows to choose which fields can synchronize.',
                  'Enable synchronization for this field. A Boutlist column is required.',
                  'Boutlist column name, used exactly as entered.',
                  'Project-specific explanation shown on hover, exactly as entered.']
        for column,tip in enumerate(tips):
            set_help(self.horizontalHeaderItem(column), tr(tip))
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.horizontalHeader().setStretchLastSection(False)
        self.setMinimumHeight(155)
        self.setMaximumHeight(230)
        self.reset_definitions(rows)
        for column,field in enumerate(self.fields):
            self.setColumnWidth(column,270 if field in ('question','tip') else 160 if field in ('options','option_labels') else 58 if field=='enabled' else 60 if field=='priority' else 38 if field in ('sync','band') else 118 if field=='column' else 135)
        if group=='event_types':
            self.horizontalHeader().setSectionResizeMode(self.fields.index('name'),QHeaderView.ResizeMode.Stretch)
        self.clearSelection();self.setCurrentCell(-1,-1)
        set_help(self, tr('Choose fields and their Boutlist columns. Disabled or removed fields do not synchronize.') if group=='boutlist_sync' else help_message('types.'+group))
        self.cellDoubleClicked.connect(self.choose_color)
        self.itemChanged.connect(self.update_item_tip)

    def update_item_tip(self,item):
        if item.toolTip()!=item.text():
            item.setToolTip(item.text())
        if 'column' in self.fields and item.column()==self.fields.index('column'):
            if self.group=='verify_types':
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
            row=dict(key='custom_'+str(number),enabled=self.group!='boutlist_sync',sync=False,question='Review this item',column='',kind='dropdown',options='1|0',name='New event',color='#FF9628',band=1)
        blocked=self.blockSignals(True)
        index=self.rowCount();self.insertRow(index)
        for column,field in enumerate(self.fields):
            value=row.get(field,"checkbox" if field=="kind" else index+1 if field=="priority" else "");item=QTableWidgetItem('' if isinstance(value,bool) else str(value))
            if isinstance(value,bool):
                item.setFlags((item.flags()|Qt.ItemFlag.ItemIsUserCheckable)&~Qt.ItemFlag.ItemIsEditable)
                item.setCheckState(Qt.CheckState.Checked if value else Qt.CheckState.Unchecked)
            if field=='key':
                item.setData(Qt.ItemDataRole.UserRole,str(value))
            if field=='color':
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setForeground(QColor(str(value)))
            item.setToolTip(item.text())
            self.setItem(index,column,item)
            if field=='kind':
                item.setText('')  # The combo paints the value; do not paint it underneath too.
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                box=QComboBox()
                box.addItems(['checkbox','text','dropdown'])
                box.setCurrentText(value)
                self.setCellWidget(index,column,box)
                box.currentTextChanged.connect(lambda _text,item=item:self.input_type_changed(item))
        if self.group=='verify_types':
            self.update_sync(index)
            self.update_options(index)
        self.setCurrentCell(index,0)
        self.blockSignals(blocked)
        if not blocked:
            self.itemChanged.emit(self.item(index,0))

    def update_options(self,row):
        dropdown=self.cellWidget(row,self.fields.index('kind')).currentText()=='dropdown'
        blocked=self.blockSignals(True)
        flags=Qt.ItemFlag.ItemIsEditable|Qt.ItemFlag.ItemIsEnabled
        for field in ('options','option_labels','empty_label'):
            item=self.item(row,self.fields.index(field))
            if not dropdown:item.setText('')
            item.setFlags(item.flags()|flags if dropdown else item.flags() & ~flags)
        self.blockSignals(blocked)

    def input_type_changed(self,item):
        self.update_options(item.row())
        if self.cellWidget(item.row(),self.fields.index('kind')).currentText()=='dropdown':
            options=self.item(item.row(),self.fields.index('options'))
            if not options.text().strip():options.setText('1|0')
        self.itemChanged.emit(item)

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
                row[field]=(self.cellWidget(index,column).currentText() if field=='kind' else
                    item.checkState()==Qt.CheckState.Checked if field in ('enabled','sync') else item.text().strip())
            rows.append(row)
        return rows

    def delete_selected(self):
        for index in sorted({item.row() for item in self.selectedItems()},reverse=True):
            self.removeRow(index)

    def move_selected(self, direction, *, current_only=False):
        current, column = self.currentRow(), self.currentColumn()
        selected = {current} if current_only else {item.row() for item in self.selectedItems()}
        selected.discard(-1)
        if not selected:
            return
        rows = self.definitions()
        moved = False
        for index in sorted(selected, reverse=direction > 0):
            other = index + direction
            if 0 <= other < len(rows) and other not in selected:
                rows[index], rows[other] = rows[other], rows[index]
                selected.remove(index)
                selected.add(other)
                if current == index:
                    current = other
                moved = True
        if not moved:
            return
        self.reset_definitions(rows)
        self.clearSelection()
        self.setCurrentCell(current, column, QItemSelectionModel.SelectionFlag.NoUpdate)
        for index in sorted(selected):
            for col in range(self.columnCount()):
                self.item(index, col).setSelected(True)
        self.itemChanged.emit(self.item(min(selected), 0))


def table_buttons(table, window, *, move):
    layout=QHBoxLayout()
    add=QPushButton(tr('Add'));add.clicked.connect(lambda:table.add_definition())
    delete=QPushButton(tr('Delete'));delete.clicked.connect(table.delete_selected)
    set_help(add,help_message('types.add'))
    set_help(delete,help_message('types.delete'))
    layout.addWidget(add)
    layout.addWidget(delete)
    up, down = QPushButton(tr('Up')), QPushButton(tr('Down'))
    up.clicked.connect(lambda: move(-1))
    down.clicked.connect(lambda: move(1))
    set_help(up, help_message('types.up'))
    set_help(down, help_message('types.down'))
    layout.addWidget(up)
    layout.addWidget(down)
    layout.addStretch(1)
    table.itemChanged.connect(window.schedule_settings_dirty_state)
    table.model().rowsRemoved.connect(window.schedule_settings_dirty_state)
    table.model().rowsInserted.connect(window.schedule_settings_dirty_state)
    return layout


class EventTypesDialog(QDialog):
    def __init__(self,window):
        super().__init__(window,Qt.WindowType.Window)
        self.reviewer=window
        self.setWindowTitle(tr('Event types'));self.resize(900,310)
        layout=QVBoxLayout(self)
        self.table=window.event_types_table=TypeSettingsTable(window.event_types,'event_types')
        layout.addWidget(self.table)
        controls = table_buttons(self.table, window, move=self.move)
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
        if self.table.signalsBlocked():
            return
        try:
            rows=validate_catalog(self.table.definitions(),'event_types')
        except (ValueError,TypeError,AttributeError):
            return
        if rows!=self.reviewer.event_types:
            self.reviewer.event_types=rows
            self.reviewer.refresh_event_type_controls()
        self.reviewer.schedule_settings_dirty_state()

    def move(self, direction):
        self.table.move_selected(direction)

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
