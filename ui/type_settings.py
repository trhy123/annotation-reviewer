"""Verification settings drafts and session-previewable event definitions."""
from app.i18n import bind_item_text, tr
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableWidgetItem, QHeaderView, QAbstractItemView, QHBoxLayout, QVBoxLayout, QColorDialog, QMessageBox
from ui.widgets import QPushButton, QDialog, QLabel
from ui.widgets import QTableWidget,QComboBox
from core.type_catalog import CATALOG_FIELDS,validate_catalog
from core.markers import LOCKED_MARKERS, MARKER_KINDS, analysis_boundary, default_marker_kind
from ui.marker_style_preview import MarkerStylePreviewDelegate, marker_label, show_marker_symbol
from ui.help_text import help_message,set_help


class TypeSettingsTable(QTableWidget):
    def __init__(self,rows,group,parent=None):
        super().__init__(0,1+len(CATALOG_FIELDS[group]),parent)
        self.group=group
        self.fields=('key',)+CATALOG_FIELDS[group]
        self.setHorizontalHeaderLabels(['Internal field','Enabled/Sync','Boutlist field','Tip'] if group=='boutlist_sync' else
            ['Internal field','Enabled','Question','Boutlist field','Sync','Input type','Choices (a|b|c)','Tip','Choice labels','Blank label'] if group=='verify_types'
            else ['Internal field','Enabled','Name','Input type','Tip','Style'] if group == 'marker_types'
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
        if group == 'marker_types':
            tips = ['Stable key used in coordinate references and Boutlist mapping.',
                    'Show the marker and its style in the video.',
                    'Display name. Leave blank to use the built-in label.',
                    'Frame, coordinate, direction, box ID or text.',
                    'Shown when hovering over the marker.',
                    'Double-click to edit the coordinate, direction or box style.']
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
        if group in ('event_types', 'marker_types'):
            self.horizontalHeader().setSectionResizeMode(self.fields.index('name'),QHeaderView.ResizeMode.Stretch)
        if group == 'marker_types':
            self.setItemDelegate(MarkerStylePreviewDelegate(self))
            self.setMinimumHeight(245)
            self.setMaximumHeight(380)
            self.cellDoubleClicked.connect(self.choose_marker_style)
            self.setColumnWidth(self.fields.index('style'), 95)
        self.clearSelection();self.setCurrentCell(-1,-1)
        set_help(self, tr('Choose fields and their Boutlist columns. Disabled or removed fields do not synchronize.') if group=='boutlist_sync' else help_message('types.'+group))
        self.cellDoubleClicked.connect(self.choose_color)
        self.itemChanged.connect(self.update_item_tip)
        if group == 'marker_types':
            self.itemChanged.connect(self.update_marker_key)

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

    def marker_style_kind(self, row):
        key = self.item(row, 0)
        combo = self.cellWidget(row, self.fields.index('kind'))
        if key is not None and key.text().strip() != 'origin' and combo is not None:
            kind = combo.currentData()
            if kind in ('coordinate', 'box_id', 'direction', 'number', 'choice'):
                return kind
        return None

    def choose_marker_style(self, row, column):
        if self.fields[column] != 'style':
            return
        kind = self.marker_style_kind(row)
        if kind is None:
            return
        from ui.marker_types import MarkerStyleDialog

        key = self.item(row, 0).text()
        item = self.item(row, column)
        if kind in ('number','choice'):
            from PySide6.QtWidgets import QInputDialog
            from core.markers import clean_marker_style
            old = item.data(Qt.ItemDataRole.UserRole) or {}
            if kind=='number':
                value,ok = QInputDialog.getText(self,tr('Number'),tr('Unit:'),text=old.get('unit',''))
                style = {'unit':value}
            else:
                value,ok = QInputDialog.getMultiLineText(self,tr('Choice'),tr('One choice per line:'),'\n'.join(old.get('choices',[])))
                style = {'choices':value.splitlines()}
            if ok:
                style = clean_marker_style(kind,style)
                item.setData(Qt.ItemDataRole.UserRole, style)
                show_marker_symbol(item,key,kind,style)
            return
        dialog = MarkerStyleDialog(kind, item.data(Qt.ItemDataRole.UserRole) or {}, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            item.setData(Qt.ItemDataRole.UserRole, dialog.style_values)
            show_marker_symbol(item, key, kind, dialog.style_values)
        dialog.deleteLater()

    def add_definition(self,row=None):
        if row is None:
            keys={self.item(i,0).text() for i in range(self.rowCount())}
            number=1
            while 'custom_'+str(number) in keys:
                number+=1
            if self.group == 'marker_types':
                row = dict(key='custom_'+str(number), enabled=True, name=tr('New marker'), kind='text', style={})
            else:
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
                if self.group == 'marker_types' and value in LOCKED_MARKERS:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if self.group == 'marker_types' and field == 'name' and default_marker_kind(row['key']):
                item.setText(str(value) or marker_label(row['key']))
                item.setData(Qt.ItemDataRole.UserRole, '' if not value else str(value))
            if field == 'style':
                item.setData(Qt.ItemDataRole.UserRole, value or {})
                show_marker_symbol(item, row['key'], row['kind'], value)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if field=='color':
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setForeground(QColor(str(value)))
            if self.group == 'marker_types' and row['key'] in LOCKED_MARKERS and field == 'name':
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            item.setToolTip(item.text())
            self.setItem(index,column,item)
            if (self.group == 'marker_types' and field == 'name' and not value
                    and default_marker_kind(row['key'])):
                bind_item_text(item, 'text', marker_label(row['key']))
            if field=='kind':
                item.setText('')  # The combo paints the value; do not paint it underneath too.
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                box=QComboBox()
                if self.group == 'marker_types':
                    for key, label in MARKER_KINDS.items():
                        box.addItem(tr(label), key)
                    box.setCurrentIndex(box.findData(value))
                    box.setEnabled(row['key'] not in LOCKED_MARKERS)
                    box.currentIndexChanged.connect(lambda _index, item=item: self.marker_input_type_changed(item))
                else:
                    box.addItems(['checkbox','text','dropdown'])
                    box.setCurrentText(value)
                    box.currentTextChanged.connect(lambda _text,item=item:self.input_type_changed(item))
                self.setCellWidget(index,column,box)
        if self.group=='verify_types':
            self.update_sync(index)
            self.update_options(index)
        self.setCurrentCell(index,0)
        self.blockSignals(blocked)
        if not blocked:
            self.itemChanged.emit(self.item(index,0))

    def update_marker_key(self, item):
        if item.column() != 0:
            return
        row = item.row()
        key = item.text().strip()
        combo = self.cellWidget(row, self.fields.index('kind'))
        style_item = self.item(row, self.fields.index('style'))
        show_marker_symbol(style_item, key, combo.currentData(), style_item.data(Qt.ItemDataRole.UserRole))

    def marker_input_type_changed(self, item):
        row = item.row()
        style = self.item(row, self.fields.index('style'))
        style.setData(Qt.ItemDataRole.UserRole, {})
        show_marker_symbol(style, self.item(row, 0).text(),
                           self.cellWidget(row, self.fields.index('kind')).currentData(), {})
        self.itemChanged.emit(item)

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
                if field == 'kind':
                    combo = self.cellWidget(index, column)
                    row[field] = combo.currentData() if self.group == 'marker_types' else combo.currentText()
                elif field == 'style':
                    row[field] = item.data(Qt.ItemDataRole.UserRole)
                elif field in ('enabled', 'sync'):
                    row[field] = item.checkState() == Qt.CheckState.Checked
                else:
                    row[field] = item.text().strip()
                    if self.group == 'marker_types' and field == 'name' and default_marker_kind(row['key']):
                        if row[field] == marker_label(row['key']) and not item.data(Qt.ItemDataRole.UserRole):
                            row[field] = ''
            rows.append(row)
        return rows

    def delete_selected(self):
        selected = {item.row() for item in self.selectedItems()}
        if self.group == 'marker_types':
            paired = {boundary[1] for index in selected
                      if (boundary := analysis_boundary(self.item(index, 0).text())) and boundary[1] > 1}
            selected.update(index for index in range(self.rowCount())
                            if (boundary := analysis_boundary(self.item(index, 0).text())) and boundary[1] in paired)
        for index in sorted(selected, reverse=True):
            if self.group != 'marker_types' or self.item(index, 0).text() not in LOCKED_MARKERS:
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


def table_buttons(table, window, *, move, track_dirty=True):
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
    if track_dirty:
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
        self.import_boris=QPushButton(tr('Import BORIS'))
        self.match_boris=QPushButton(tr('Match BORIS'))
        self.import_boris.clicked.connect(lambda:self.open_boris(False))
        self.match_boris.clicked.connect(lambda:self.open_boris(True))
        controls.addWidget(self.import_boris)
        controls.addWidget(self.match_boris)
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

    def open_boris(self,match):
        self.accept()
        if self.isVisible():
            return
        w=self.reviewer
        if match:
            from ui.boris_match import BorisMatchDialog
            w.boris_match_dialog=BorisMatchDialog(w)
            w.boris_match_dialog.open()
        else:
            w.pose_panel.open_import(boris=True)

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
    dialog.match_boris.setEnabled(bool(window.boris_events()))
    if not dialog.isVisible():
        dialog.settings_saved()
    dialog.show();dialog.raise_();dialog.activateWindow()
