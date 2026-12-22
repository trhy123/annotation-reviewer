"""Filter conditions and explicit, stable-record edit scope."""
from app.i18n import tr
import copy
import pandas as pd
from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QTreeWidget, QTreeWidgetItem, QHeaderView, QMessageBox, QSizePolicy
from ui.widgets import QLabel, QPushButton, QCheckBox, QTabWidget, QDialog, QDialogButtonBox
from core.annotation_filter import MOTION_FIELDS, STAT_FIELDS, OPERATORS, manual_filter_uid, normalized_rules, apply_filter
from core.reviewer_core import EditCommand, contiguous_ranges
from ui.widgets import QComboBox, QLineEdit
from ui.help_text import help_message, set_help, FILTER_FIELD_HELP


class FilterFindBar(QWidget):
    def sizeHint(self):
        return super().sizeHint().expandedTo(self.minimumSizeHint()).expandedTo(self.minimumSize())


class WideFilterCombo(QComboBox):
    def showPopup(self):
        width = max([self.width(), *(self.fontMetrics().horizontalAdvance(self.itemText(i))+36 for i in range(self.count()))])
        self.view().setMinimumWidth(min(width, self.screen().availableGeometry().width()-20))
        super().showPopup()


class FilterValueCombo(WideFilterCombo):
    def __init__(self, values):
        super().__init__()
        self.values = values
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer().setFilterMode(Qt.MatchFlag.MatchContains)

    def text(self):
        return self.currentText()

    def setText(self, text):
        self.setEditText(str(text))

    def showPopup(self):
        text = self.currentText()
        position = self.lineEdit().cursorPosition()
        with QSignalBlocker(self):
            self.clear()
            self.addItems(self.values())
            self.setEditText(text)
        self.lineEdit().setCursorPosition(position)
        super().showPopup()


class ConditionEditor(QWidget):
    changed = Signal()

    def __init__(self, *, statistics=False, values=None):
        super().__init__()
        self.statistics = statistics
        self.values = values or (lambda _field: [])
        self.fields = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        row = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems(['All', 'Any'])
        set_help(self.mode, help_message('filter.group'))
        label = QLabel(tr('Match:'))
        set_help(label, help_message('filter.group'))
        row.addWidget(label)
        row.addWidget(self.mode)
        for text, callback, key in [('+ Condition', self.add_condition, 'condition'),
                                    ('+ Group', self.add_group, 'add_group'), ('×', self.remove, 'remove')]:
            button = QPushButton(tr(text))
            set_help(button, help_message('filter.'+key))
            button.clicked.connect(callback)
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels([tr(text) for text in ['Use', 'Field / group', 'Operator', 'Value', 'To']])
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(0,QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setIndentation(12)
        self.tree.setMinimumHeight(65)
        set_help(self.tree, help_message('filter.rules'))
        layout.addWidget(self.tree)

    def all_items(self, parent=None):
        parent = parent or self.tree.invisibleRootItem()
        for index in range(parent.childCount()):
            item = parent.child(index)
            yield item
            yield from self.all_items(item)

    def refresh_fields(self, columns):
        self.fields = (dict(STAT_FIELDS) if self.statistics else
            {**{column: str(column) for column in columns if not str(column).startswith('_')},
             '@record_type': 'Record type', **MOTION_FIELDS})
        for item in self.all_items():
            if not item.is_group:
                current = item.field.currentData()
                with QSignalBlocker(item.field):
                    item.field.clear()
                    for field, label in self.fields.items():
                        item.field.addItem(label, field)
                    if current is not None and item.field.findData(current) < 0:
                        item.field.addItem('Unavailable: '+str(current), current)
                    if current is not None:
                        item.field.setCurrentIndex(item.field.findData(current))
                self.field_help(item.field)

    @staticmethod
    def field_help(combo):
        for index in range(combo.count()):
            field = combo.itemData(index)
            text = FILTER_FIELD_HELP.get(field) or help_message('filter.data_field',column=str(field))
            combo.setItemData(index,text,Qt.ItemDataRole.ToolTipRole)

    def parent_for_new(self):
        item = self.tree.currentItem()
        return item if item is not None and item.is_group else item.parent() if item else None

    def add_condition(self):
        item = QTreeWidgetItem(self.parent_for_new() or self.tree)
        item.is_group = False
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, Qt.CheckState.Checked)
        item.field, item.operator = WideFilterCombo(), QComboBox()
        item.value, item.value2 = FilterValueCombo(lambda:self.values(item.field.currentData())), QLineEdit()
        for field, label in self.fields.items():
            item.field.addItem(label, field)
        item.operator.addItems(OPERATORS)
        for column, widget, key in [(1,item.field,'field'), (2,item.operator,'operator'),
                                    (3,item.value,'value'), (4,item.value2,'value2')]:
            self.tree.setItemWidget(item, column, widget)
            set_help(widget, help_message('filter.'+key))
        def options():
            op = item.operator.currentText()
            item.value.setEnabled(op not in ('is missing','is not missing','is true','is false'))
            item.value2.setEnabled(op in ('between','outside'))
        item.operator.currentTextChanged.connect(options)
        for signal in (item.field.currentIndexChanged, item.operator.currentTextChanged,
                       item.value.currentTextChanged, item.value2.textChanged):
            signal.connect(lambda *_args:self.changed.emit())
        self.field_help(item.field)
        options()
        self.tree.setCurrentItem(item)
        self.tree.expandAll()
        return item

    def add_group(self):
        item = QTreeWidgetItem(self.parent_for_new() or self.tree)
        item.is_group = True
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, Qt.CheckState.Checked)
        item.setText(1, tr('Group'))
        item.mode = QComboBox()
        item.mode.addItems(['All','Any'])
        self.tree.setItemWidget(item,2,item.mode)
        set_help(item.mode, help_message('filter.group'))
        self.tree.setCurrentItem(item)
        self.tree.expandAll()
        return item

    def remove(self):
        item = self.tree.currentItem()
        if item:
            parent = item.parent() or self.tree.invisibleRootItem()
            parent.takeChild(parent.indexOfChild(item))
            self.changed.emit()

    def query(self, parent=None):
        node = parent or self.tree.invisibleRootItem()
        result = {'mode': (parent.mode if parent else self.mode).currentText().lower(), 'conditions': []}
        for index in range(node.childCount()):
            item = node.child(index)
            value = (self.query(item) if item.is_group else
                     {'field': item.field.currentData(), 'operator': item.operator.currentText(),
                      'value': item.value.text(), 'value2': item.value2.text()})
            value['enabled'] = item.checkState(0) == Qt.CheckState.Checked
            result['conditions'].append(value)
        return normalized_rules(result)


class OperationsFilterMixin:
    def _build_filter_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4,2,2,0)
        layout.setSpacing(3)
        top = QHBoxLayout()
        self.filter_enable = QCheckBox(tr('Enable filter'))
        self.filter_source = QComboBox()
        self.filter_source.addItems(['Annotations','Manual points','Both'])
        self.filter_source.setCurrentText('Both')
        self.filter_scope = QComboBox()
        self.filter_scope.addItems(['All records','Current frame','Selected IDs'])
        self.filter_kept = QCheckBox(tr('Kept only'))
        for widget, key in [(self.filter_enable,'enable'),(self.filter_source,'source'),
                            (self.filter_scope,'scope'),(self.filter_kept,'kept')]:
            set_help(widget, help_message('filter.'+key))
            top.addWidget(widget)
        layout.addLayout(top)
        self.filter_rules_tabs = QTabWidget()
        self.filter_rows_editor = ConditionEditor(values=self.filter_values_for_field)
        self.filter_ids_editor = ConditionEditor(statistics=True,values=lambda field:self.filter_values_for_field(field,statistics=True))
        for editor in (self.filter_rows_editor,self.filter_ids_editor):
            editor.changed.connect(self.filter_rules_changed)
        self.filter_rules_tabs.addTab(self.filter_rows_editor,tr('Rows'))
        self.filter_rules_tabs.addTab(self.filter_ids_editor,tr('IDs'))
        find_bar = FilterFindBar()
        find_layout = QHBoxLayout(find_bar)
        find_layout.setContentsMargins(0,0,0,0)
        find_layout.setSpacing(3)
        self.filter_find_edit = QLineEdit()
        self.filter_find_edit.setPlaceholderText(tr('Find in table'))
        self.filter_find_edit.setMinimumWidth(180)
        self.filter_find_edit.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Fixed)
        self.filter_find_btn = QPushButton(tr('Find'))
        set_help(self.filter_find_btn,help_message('filter.find'))
        find_layout.addWidget(self.filter_find_edit,1)
        find_layout.addWidget(self.filter_find_btn)
        find_bar.setMinimumWidth(self.filter_find_edit.minimumWidth() +
                                 self.filter_find_btn.sizeHint().width() + find_layout.spacing())
        self.filter_rules_tabs.setCornerWidget(find_bar,Qt.Corner.TopRightCorner)
        self.filter_find_btn.clicked.connect(self.find_filter_table_row)
        self.filter_find_edit.returnPressed.connect(self.find_filter_table_row)
        layout.addWidget(self.filter_rules_tabs,1)
        row = QHBoxLayout()
        self.filter_apply_btn = QPushButton(tr('Apply'))
        self.filter_clear_btn = QPushButton(tr('Clear'))
        self.filter_use_btn = QPushButton(tr('Use matched rows'))
        self.filter_use_btn.setCheckable(True)
        self.filter_select_btn = QPushButton(tr('Select IDs'))
        self.filter_metrics_btn = QPushButton(tr('Metrics…'))
        for widget,key,callback in [(self.filter_apply_btn,'apply',self.apply_filter_query),
            (self.filter_clear_btn,'clear',self.clear_filter_query),
            (self.filter_use_btn,'use',self.use_filter_rows),
            (self.filter_select_btn,'select',self.select_filter_ids),
            (self.filter_metrics_btn,'metrics',self.show_filter_metrics)]:
            set_help(widget,help_message('filter.'+key))
            widget.clicked.connect(callback)
            row.addWidget(widget)
        layout.addLayout(row)
        self.filter_status = QLabel(help_message('filter.inactive'))
        self.filter_status.setToolTip(tr(self.filter_status.text()))
        self.filter_status.setWordWrap(False)
        self.filter_status.setMinimumWidth(0)
        self.filter_status.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        layout.addWidget(self.filter_status)
        self.filter_metric_options = dict(window=1,unit='px',coordinates='Source',include_interpolated=True)
        self.filter_edit_rows = None
        self.filter_edit_query = None
        self._filter_revision = 0
        self.filter_enable.toggled.connect(self.filter_enabled_changed)
        self.refresh_filter_fields()
        return panel

    def set_filter_status(self, text):
        self.filter_status.setText(tr(text))
        self.filter_status.setToolTip(tr(text))
        if hasattr(self,'filter_tab_widget'):
            self.command_mode_tabs.setTabToolTip(self.command_mode_tabs.indexOf(self.filter_tab_widget),text)

    def filter_values_for_field(self, field, *, statistics=False):
        controller = getattr(self,'filter_controller',None)
        if controller is None:
            return []
        records,token = controller.query_records()
        result = controller.result if self.filter_enable.isChecked() else None
        data = result.summary if statistics and result is not None else result.records if result is not None else records
        if statistics and result is None:
            if getattr(self,'_filter_value_summary_token',None) != token:
                self._filter_value_summary = apply_filter(records,{},fps=self.session.fps).summary
                self._filter_value_summary_token = token
            data = self._filter_value_summary
        if field not in data:
            return []
        key = (token,controller.generation if result is not None else None,field,statistics)
        if getattr(self,'_filter_values_key',None) != key:
            self._filter_values = sorted(data[field].dropna().astype(str).drop_duplicates().tolist(),key=str.casefold)
            self._filter_values_key = key
        return self._filter_values

    def filter_rules_changed(self):
        controller = getattr(self,'filter_controller',None)
        if controller is not None and controller.query is not None and self.filter_enable.isChecked():
            if not self.filter_rows_editor.query()['conditions'] and not self.filter_ids_editor.query()['conditions']:
                self.apply_filter_query()

    def find_filter_table_row(self):
        text = self.filter_find_edit.text().strip()
        if not text:
            return
        if self.filter_rules_tabs.currentWidget() is self.filter_ids_editor:
            self.tabs.setCurrentWidget(self.ids_table_widget)
            self.update_ids_table()
            tables = list(self.ids_tables.values())
        elif self.tabs.currentWidget() is self.track_table_widget:
            self.update_track_table()
            tables = [self.track_table]
        else:
            self.tabs.setCurrentWidget(self.current_frame_splitter)
            self.update_frame_table()
            tables = [self.frame_table,self.manual_frame_table]
        key = (text.casefold(),tuple((id(table),table.rowCount()) for table in tables),
               self._filter_revision,self.session.navigation_revision,
               self.current_frame if self.tabs.currentWidget() is self.current_frame_splitter else None)
        hits = [(table,row) for table in tables for row in sorted({item.row() for item in table.findItems(text,Qt.MatchFlag.MatchContains)})]
        if not hits:
            self.statusBar().showMessage(help_message('filter.find_none',text=text),5000)
            return
        previous = getattr(self,'_filter_find_position',-1) if getattr(self,'_filter_find_key',None) == key else -1
        position = (previous+1)%len(hits)
        self._filter_find_key,self._filter_find_position = key,position
        table,row = hits[position]
        table.setCurrentCell(row,0)
        table.selectRow(row)
        table.cellClicked.emit(row,0)
        if row < table.rowCount():
            table.scrollToItem(table.item(row,0),table.ScrollHint.PositionAtCenter)
        self.statusBar().showMessage(help_message('filter.find_hit',index=position+1,total=len(hits)),5000)

    def refresh_filter_fields(self):
        columns = list(self.session.working_df.columns)
        if getattr(self, 'manual_bundle', None) is not None:
            for track in self.manual_bundle.tracks:
                if not track.empty and 'manual_frame_in_video' in track:
                    columns.extend(track.columns)
                    columns.extend(('manual_frame_aligned', 'x', 'y', 'class', 'interpolated'))
        self.filter_rows_editor.refresh_fields(list(dict.fromkeys(columns)))
        self.filter_ids_editor.refresh_fields([])

    def filter_manual_records(self):
        if self.manual_bundle is None:
            return pd.DataFrame()
        alignment = self.current_manual_alignment()
        batches = []
        for track in self.manual_bundle.tracks:
            if track.empty or 'manual_frame_in_video' not in track:
                continue
            data = track.copy()
            data['manual_frame_aligned'] = pd.to_numeric(data['manual_frame_in_video'],errors='coerce')+alignment.frame_shift
            data = data[data['manual_frame_aligned'].notna()]
            for field,offset in (('x',alignment.dx_px),('y',alignment.dy_px)):
                data[field] = pd.to_numeric(data.get(field+'_px'),errors='coerce')+offset
            data['class'] = data.get('manual_detection_class','')
            data['interpolated'] = data.get('manual_input_interpolated',0)
            batches.append(data)
        return pd.concat(batches,ignore_index=True,sort=False) if batches else pd.DataFrame()

    def apply_filter_query(self):
        query = dict(source=self.filter_source.currentText(), kept_only=self.filter_kept.isChecked(),
                     rows=self.filter_rows_editor.query(), ids=self.filter_ids_editor.query(),
                     **self.filter_metric_options)
        scope = self.filter_scope.currentText()
        if scope == 'Current frame':
            query['frame'] = int(self.current_frame)
        elif scope == 'Selected IDs':
            query['identities'] = ['ID '+str(tid) for tid in sorted(self.selected_track_ids)]
            query['identities'] += ['Manual '+name for name in sorted(self.manual_selection_names_for_edit())]
        self.filter_enable.blockSignals(True)
        self.filter_enable.setChecked(True)
        self.filter_enable.blockSignals(False)
        self.clear_filter_edit_scope()
        self.filter_controller.apply(query)

    def clear_filter_query(self):
        self.filter_enable.blockSignals(True)
        self.filter_enable.setChecked(False)
        self.filter_enable.blockSignals(False)
        self.clear_filter_edit_scope()
        self.filter_controller.clear()
        self.set_filter_status(help_message('filter.inactive'))

    def filter_enabled_changed(self, checked):
        if not hasattr(self,'filter_controller'):
            return
        if checked:
            if self.filter_controller.query is not None:
                self.filter_controller.reapply()
            else:
                self.apply_filter_query()
        else:
            self.clear_filter_edit_scope()
            self.set_filter_status(help_message('filter.inactive'))
            self.filter_result_changed()

    def filter_result_changed(self):
        self._filter_revision += 1
        self._ids_table_refresh_key = None
        self._track_table_refresh_key = None
        self.track_table_dirty = True
        controller = getattr(self,'filter_controller',None)
        ready = bool(controller and controller.result is not None and self.filter_enable.isChecked())
        self.filter_use_btn.setEnabled(ready or self.filter_edit_rows is not None)
        self.filter_select_btn.setEnabled(ready)
        if hasattr(self,'tabs'):
            index = self.command_mode_tabs.indexOf(self.filter_tab_widget)
            self.command_mode_tabs.setTabText(index,tr('Filter*' if self.filter_enable.isChecked() and controller and controller.query is not None else 'Filter'))
            self.command_mode_tabs.setTabToolTip(index,self.filter_status.text())
            self.update_sidebars()

    def filter_rows_for_view(self, rows, *, manual=False):
        controller = getattr(self,'filter_controller',None)
        if not controller or not self.filter_enable.isChecked() or controller.query is None:
            return rows
        if controller.result is None:
            return rows
        result = controller.result
        if manual:
            keys = pd.Series([manual_filter_uid(row.get('manual_track_name',''),row.get('manual_frame_aligned'),row.get('point_order'))
                for row in rows.to_dict('records')],index=rows.index,dtype=str)
        else:
            keys = rows.get('_review_uid',pd.Series('',index=rows.index,dtype=str)).astype(str)
        accepted = result.manual_uids if manual else result.automatic_uids
        output = rows.loc[keys.map(accepted.__contains__).astype(bool)].copy()
        if not manual and len(result.automatic_metrics.columns):
            metrics = result.automatic_metrics.reindex(output['_review_uid'].astype(str))
            for column in metrics:
                output[column] = metrics[column].to_numpy()
        return output

    def filter_result_ready(self):
        controller = getattr(self,'filter_controller',None)
        return bool(controller and self.filter_enable.isChecked() and
                    controller.query is not None and controller.result is not None)

    def update_filter_table_header(self, table, original_count, filtered_count):
        reduced = self.filter_result_ready() and filtered_count < original_count
        if getattr(table,'_filter_header_reduced',False) == reduced:
            return
        header = table.horizontalHeader()
        if not hasattr(table,'_filter_header_original_style'):
            table._filter_header_original_style = header.styleSheet()
        style = table._filter_header_original_style
        if reduced:
            style += '\nQHeaderView::section { color: rgb(0,175,0); }'
        header.setStyleSheet(style)
        table._filter_header_reduced = reduced

    def use_filter_rows(self, checked):
        if not checked:
            self.clear_filter_edit_scope()
            return
        result = self.filter_controller.result
        if result is None or result.records.empty:
            self.clear_filter_edit_scope()
            return
        self.filter_edit_rows = result.records.copy()
        self.filter_edit_query = copy.deepcopy(self.filter_controller.query)
        self.filter_use_btn.setText(tr('Use matched rows (') + tr(str(len(result.records))) + tr(')'))
        self._filter_scope_notice = help_message('filter.exact_scope',count=len(result.records))
        self.operation_label.setText(tr(self._filter_scope_notice))
        self.operation_label.setToolTip(tr(self._filter_scope_notice))

    def clear_filter_edit_scope(self):
        self.filter_edit_rows = None
        self.filter_edit_query = None
        if (hasattr(self,'operation_label') and self.operation_label.text() == getattr(self,'_filter_scope_notice',None)):
            text = help_message('filter.normal_scope')
            self.operation_label.setText(tr(text))
            self.operation_label.setToolTip(tr(text))
        self._filter_scope_notice = None
        if hasattr(self,'filter_use_btn'):
            self.filter_use_btn.blockSignals(True)
            self.filter_use_btn.setChecked(False)
            self.filter_use_btn.setText(tr('Use matched rows'))
            self.filter_use_btn.blockSignals(False)

    def select_filter_ids(self):
        result = self.filter_controller.result
        if result is None:
            return
        self.clear_filter_edit_scope()
        rows = result.records
        auto = rows[rows['@record_type'].eq('annotation')]
        manual = rows[rows['@record_type'].eq('manual')]
        self.selected_track_ids = set(pd.to_numeric(auto.get('track_id',pd.Series(dtype=float)),errors='coerce').dropna().astype(int))
        self.active_track_id = min(self.selected_track_ids) if self.selected_track_ids else None
        self.active_uid = None
        self.selected_manual_whole_track_names = set(manual.get('manual_track_name',pd.Series(dtype=str)).astype(str))
        self.selected_manual_keys = {self.manual_point_key({'name':row['manual_track_name'],'frame':row['manual_frame_aligned'],
            'point_order':row.get('point_order')}) for row in manual.to_dict('records')}
        self.active_manual_track_name = next(iter(sorted(self.selected_manual_whole_track_names)),None)
        self.set_selection_id_edit_text()
        self.selected_uids = self.selected_uids_for_frame(self.current_frame)
        self.update_sidebars()
        self.refresh_display()

    def filter_edit_guard(self):
        if getattr(self,'filter_edit_rows',None) is None:
            return False
        self.statusBar().showMessage(help_message('filter.unsupported'),6000)
        return True

    def apply_filter_edit(self, operation, *, class_name=None):
        """Delete/class only: stable automatic UIDs and manual point keys, never an ID×Range product."""
        frozen = self.filter_edit_rows
        if frozen is None:
            return False
        lab = getattr(getattr(self,'inference_ui',None),'lab',None)
        if lab is not None and lab.active():
            self.statusBar().showMessage(tr('Lab preview is read-only. Disable lab or Load result to review.'),4000)
            return True
        auto_uids = set(frozen.loc[frozen['@record_type'].eq('annotation'),'_filter_uid'])
        manual_uids = set(frozen.loc[frozen['@record_type'].eq('manual'),'_filter_uid'])
        automatic = self.session.working_df[self.session.working_df['_review_uid'].astype(str).isin(auto_uids)]
        selected = []
        if self.manual_bundle is not None:
            for track in self.manual_bundle.tracks:
                frames = self.manual_aligned_frames_for_track(track)
                keys = [manual_filter_uid(row.get('manual_track_name',''),frames.loc[index],row.get('point_order'))
                        for index,row in track.iterrows()]
                selected.append(pd.Series(keys,index=track.index).isin(manual_uids))
        manual_count = sum(int(mask.sum()) for mask in selected)
        if automatic.empty and not manual_count:
            self.statusBar().showMessage(help_message('filter.no_targets'),5000)
            return True
        preview = help_message('filter.confirm',operation=operation,rows=len(automatic),manual=manual_count)
        if self.edit_confirmation_required(operation):
            if self.ask_confirm_edit(preview) != 'apply':
                return True
        if not self.prepare_for_annotation_edit(exact_filter=True):
            return True
        frames = set(automatic['frame'].astype(int))
        names = set()
        for track,mask in zip(self.manual_bundle.tracks if self.manual_bundle else [],selected):
            frames.update(self.manual_aligned_frames_for_track(track).loc[mask].dropna().astype(int))
            names.update(track.loc[mask,'manual_track_name'].astype(str))
        params = dict(target_uids=automatic['_review_uid'].astype(str).tolist(),
            source_uids=automatic['_review_uid'].astype(str).tolist(),
            track_ids=sorted(set(automatic['track_id'].astype(int))),ranges=contiguous_ranges(frames),
            filter_query=copy.deepcopy(self.filter_edit_query),manual_target_uids=sorted(manual_uids),
            manual_track_names=sorted(names),_manual_history_owner=bool(manual_count))
        if operation == 'class':
            params['class'] = class_name
        command = EditCommand(operation,params,note=preview)
        self.mark_command_scope(command)
        rollback = None
        if manual_count:
            self.push_manual_undo(include_session_replay_state=True)
            rollback = self.manual_undo_stack[-1]
        self.begin_processing()
        try:
            self.session.add_command(command)
            if manual_count:
                tracks = []
                for track,mask in zip(self.manual_bundle.tracks,selected):
                    work = track.loc[~mask].copy() if operation == 'delete' else track.copy()
                    if operation == 'class':
                        work.loc[mask,'manual_detection_class'] = class_name
                        work.loc[mask,'manual_track_role'] = str(class_name)+'_manual'
                    if not work.empty:
                        tracks.append(work.reset_index(drop=True))
                self.manual_bundle.tracks = tracks
                self.rebuild_manual_track_views(preview)
                self.session.dirty = True
                self.add_history_event('filter_'+operation,command.describe(),kind='manual')
            self.after_model_changed(preview,command=command)
        except Exception as exc:
            if rollback is not None:
                self.manual_undo_stack.pop()
                self.restore_manual_state(rollback)
            QMessageBox.critical(self,tr('Edit failed'),tr(str(exc)))
        finally:
            self.end_processing()
        return True

    def show_filter_metrics(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Motion measurements'))
        layout = QGridLayout(dialog)
        window = QLineEdit(str(self.filter_metric_options['window']))
        unit,coordinates = QComboBox(),QComboBox()
        unit.addItems(['px','cm'])
        coordinates.addItems(['Source','Camera'])
        unit.setCurrentText(self.filter_metric_options['unit'])
        coordinates.setCurrentText(self.filter_metric_options['coordinates'])
        include = QCheckBox(tr('Include interpolated points'))
        include.setChecked(self.filter_metric_options['include_interpolated'])
        for row,(text,widget,key) in enumerate([('Window (frames):',window,'window'),('Unit:',unit,'unit'),
                                               ('Coordinates:',coordinates,'coordinates')]):
            label = QLabel(tr(text))
            set_help(label,help_message('filter.'+key))
            set_help(widget,help_message('filter.'+key))
            layout.addWidget(label,row,0)
            layout.addWidget(widget,row,1)
        set_help(include,help_message('filter.include'))
        layout.addWidget(include,3,0,1,2)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.setProperty("reviewerChoices", True)
        def accept():
            try:
                value = int(window.text().strip())
            except ValueError:
                value = None
            if value is None or not 1 <= value <= 1001:
                QMessageBox.warning(dialog,tr('Invalid window'),help_message('filter.invalid_window'))
                return
            self.filter_metric_options = dict(window=value,unit=unit.currentText(),coordinates=coordinates.currentText(),
                                               include_interpolated=include.isChecked())
            dialog.accept()
            self.apply_filter_query()
        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons,4,0,1,2)
        dialog.exec()
