"""Compact, modeless operation-draft panel owned by the main window."""
import copy
import json
import re
from PySide6.QtCore import QEvent, QSignalBlocker, Qt
from PySide6.QtWidgets import QDialog, QGridLayout, QPushButton, QTableWidget, QTableWidgetItem, QMessageBox, QStyle
from core.operation_stash import OperationStash
from core.reviewer_core import safe_int, ranges_to_text, parse_frame_ranges
from media.video_timeline import get_video_timeline
from ui.widgets import QComboBox
from ui.help_text import help_message, set_help
from ui.tables import apply_configured_table_sort, ClipNoEllipsisDelegate


class StashDelegate(ClipNoEllipsisDelegate):
    def initStyleOption(self,option,index):
        super().initStyleOption(option,index)
        option.state &= ~QStyle.StateFlag.State_HasFocus


class OperationStashDialog(QDialog):
    def __init__(self, window):
        super().__init__(window,Qt.WindowType.Tool)
        self.owner = window
        self.setWindowTitle('Operation stash')
        self.setModal(False)
        self.resize(490,245)
        layout = QGridLayout(self)
        layout.setContentsMargins(5,5,5,5)
        layout.setSpacing(4)
        self.point_buttons = []
        for column,(label,key,callback) in enumerate((('New','new',lambda:self.store('point')),
                ('Connect','connect',lambda:self.record_point(True)),('Add point','add_point',lambda:self.record_point(False)))):
            button = QPushButton(label)
            set_help(button,help_message('stash.'+key))
            button.clicked.connect(callback)
            layout.addWidget(button,0,column)
            self.point_buttons.append(button)
        self.store_source = QComboBox()
        for text,key in (('Focused inputs','focus'),('Range','range'),('Endpoints','endpoints'),('Segment','segment'),
                         ('Interpolate','interpolate'),('Swap','swap'),('Trajectory','trajectory'),
                         ('Merge ID','merge'),('Change ID','change_id'),('Change position','position'),('Change class','class')):
            self.store_source.addItem(text,key)
            self.store_source.setItemData(self.store_source.count()-1,help_message('stash.source'),Qt.ItemDataRole.ToolTipRole)
        set_help(self.store_source,help_message('stash.source'))
        layout.addWidget(self.store_source,0,3)
        self.store_btn = QPushButton('Store')
        set_help(self.store_btn,help_message('stash.store_selected'))
        self.store_btn.clicked.connect(lambda:self.store(self.store_source.currentData(),replace_selected=True))
        layout.addWidget(self.store_btn,0,4)
        self.append_btn = QPushButton('Append')
        set_help(self.append_btn,help_message('stash.append'))
        self.append_btn.clicked.connect(lambda:self.store(self.store_source.currentData(),append=True))
        layout.addWidget(self.append_btn,0,5)
        self.table = QTableWidget(0,3)
        self.table.setHorizontalHeaderLabels(['Name','Target','Range'])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked | QTableWidget.EditTrigger.EditKeyPressed)
        self.table.setColumnWidth(0,110)
        self.table.setColumnWidth(1,135)
        self.table.setColumnWidth(2,195)
        window.register_table_widget(self.table,'operation_stash')
        self.table.setItemDelegate(StashDelegate(self.table))
        header = self.table.verticalHeader()
        header.setVisible(True)
        header.setSectionsClickable(True)
        header.setFixedWidth(24)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setCursor(Qt.CursorShape.PointingHandCursor)
        header.sectionClicked.connect(self.locate_row)
        self.table.itemSelectionChanged.connect(self.preview)
        self.table.itemChanged.connect(self.edit_entry)
        self.table.installEventFilter(self)
        self.table.horizontalHeaderItem(1).setToolTip(help_message('stash.edit_target'))
        self.table.horizontalHeaderItem(2).setToolTip(help_message('stash.edit_range'))
        layout.addWidget(self.table,1,0,1,6)
        for column,label in enumerate(('Start','End','Use range')):
            button = QPushButton(label)
            set_help(button,help_message('stash.'+label.lower().replace(' ','_')))
            button.clicked.connect(lambda _checked=False,label=label:self.restore(label))
            layout.addWidget(button,2,column)
        self.destination = QComboBox()
        self.destination.addItems(['Interpolate','Swap','Trajectory','Delete','Merge ID',
                                   'Change position','Change class','Change ID','Choose range'])
        set_help(self.destination,help_message('stash.destination'))
        layout.addWidget(self.destination,2,3)
        send = QPushButton('Send')
        set_help(send,help_message('stash.send'))
        send.clicked.connect(lambda:self.restore('Send'))
        layout.addWidget(send,2,4)
        remove = QPushButton('×')
        remove.setFixedWidth(24)
        set_help(remove,help_message('stash.remove'))
        remove.clicked.connect(self.remove)
        layout.addWidget(remove,2,5)

    def entries(self):
        return self.owner.operation_stash.entries(self.owner.session.video_path)

    def selected(self):
        if getattr(self,'current_video',None) != self.owner.operation_stash.video_key(self.owner.session.video_path):
            return None
        item = self.table.item(self.table.currentRow(),0)
        key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return next((entry for entry in self.entries() if entry['key'] == key),None)

    def refresh(self, selected_key=None):
        selected = self.selected()
        selected_key = selected_key or (selected['key'] if selected else None)
        self.current_video = self.owner.operation_stash.video_key(self.owner.session.video_path)
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(self.entries()))
            for row,entry in enumerate(self.entries()):
                values = (entry['name'],entry.get('id_text',''),entry.get('range_text',''))
                for column,value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    item.setData(Qt.ItemDataRole.UserRole,entry['key'])
                    item.setToolTip(str(entry.get('invalid') or value))
                    self.table.setItem(row,column,item)
                locator = QTableWidgetItem('↗')
                locator.setToolTip(help_message('stash.locate'))
                self.table.setVerticalHeaderItem(row,locator)
            apply_configured_table_sort(self.table)
            for row in range(self.table.rowCount()):
                if self.table.item(row,0).data(Qt.ItemDataRole.UserRole) == selected_key:
                    self.table.setCurrentCell(row,0)
                    self.table.selectRow(row)
                    break
        finally:
            self.table.blockSignals(False)
        self.preview()

    def edit_entry(self,item):
        if (getattr(self,'current_video',None) != self.owner.operation_stash.video_key(self.owner.session.video_path)
                or not 0 <= item.row() < len(self.entries())):
            return
        key = self.table.item(item.row(),0).data(Qt.ItemDataRole.UserRole)
        entry = next((entry for entry in self.entries() if entry['key'] == key),None)
        if entry is None:
            return
        field = ('name','id_text','range_text')[item.column()]
        previous = str(entry.get(field,''))
        if item.text() == previous:
            return
        if item.column() == 0:
            entry['name'] = item.text()
            entry['auto_name'] = False
            item.setToolTip(item.text())
            return
        candidate = copy.deepcopy(entry)
        try:
            text = item.text().strip()
            if item.column() == 1:
                ids = self.owner.parse_id_text(text)
                names = set(self.owner.parse_manual_id_text(text))
                for token in text.replace(';',',').split(','):
                    token = token.strip()
                    if token and not re.fullmatch(r'\d+(?:\s*-\s*\d+)?',token):
                        names.add(token)
                candidate.update(id_text=text,auto_ids=sorted(ids),manual_names=sorted(names),all_ids=False)
            else:
                if not text:
                    raise ValueError(help_message('stash.invalid_range'))
                ranges = parse_frame_ranges(text,min_frame=1,max_frame=self.owner.session.total_frames)
                candidate.update(ranges=ranges,range_text=ranges_to_text(ranges),all_frames=False)
                candidate['last_frame'] = ranges[-1][1]
            candidate.update(anchors={},swap={},merge={},new_id='')
            timeline = get_video_timeline(self.owner.session.video_path)
            candidate['picture_refs'] = ({frame:timeline.reference(frame)
                for frame in {candidate.get('last_frame',candidate['ranges'][-1][1]),
                              *(point for interval in candidate['ranges'] for point in interval)}}
                if timeline and not candidate.get('all_frames') else {})
            candidate.pop('invalid',None)
        except ValueError as exc:
            with QSignalBlocker(self.table):
                item.setText(previous)
            QMessageBox.warning(self,'Invalid draft',str(exc))
            return
        entry.clear()
        entry.update(candidate)
        with QSignalBlocker(self.table):
            item.setText(str(entry[field]))
            item.setToolTip(str(entry[field]))
        self.preview()

    def eventFilter(self, watched, event):
        if (watched is self.table and event.type() == QEvent.Type.KeyPress and
                event.key() == Qt.Key.Key_Delete and
                self.table.state() != QTableWidget.State.EditingState):
            self.remove()
            return True
        return super().eventFilter(watched,event)

    def keyPressEvent(self,event):
        if event.key() == Qt.Key.Key_Delete and self.table.state() != QTableWidget.State.EditingState:
            self.remove()
            event.accept()
            return
        super().keyPressEvent(event)

    def store(self,kind,*,replace_selected=False,append=False):
        w = self.owner
        try:
            if kind == 'focus':
                kind = getattr(w,'_stash_input_source','range')
            ranges = (w.current_ranges(default_all=False) if kind in ('range','merge','change_id','position','class')
                      else [(int(w.current_frame),int(w.current_frame))])
            anchors = {key:{name:edit.text() for name,edit in values.items()} for key,values in w.anchor_field_edits.items()}
            swap = {key:{name:edit.text() for name,edit in values.items()} for key,values in w.swap_field_edits.items()}
            id_text = w.id_edit.text()
            if kind in ('endpoints','interpolate','swap'):
                source = swap if kind == 'swap' or kind == 'endpoints' and w.edit_tabs.currentWidget() is w.swap_tab_widget else anchors
                frames = [safe_int(values['frame'],None) for values in source.values()]
                if kind == 'endpoints' and any(frame is None or not 1 <= frame <= w.session.total_frames for frame in frames):
                    raise ValueError(help_message('stash.need_endpoints'))
                frames = [frame for frame in frames if frame is not None and 1 <= frame <= w.session.total_frames]
                ranges = [(min(frames),max(frames))] if frames else [(w.current_frame,w.current_frame)]
                if source is swap:
                    id_text = ', '.join(dict.fromkeys(value for fields in source.values() for key,value in fields.items() if key != 'frame' and value))
                    anchors = {}
                else:
                    ids = list(dict.fromkeys(value.get('id','') for value in anchors.values() if value.get('id')))
                    id_text = ', '.join(ids)
                    swap = {}
            else:
                anchors,swap = {},{}
            if kind == 'trajectory':
                bounds = w.trajectory_range()
                ranges = [bounds] if bounds else [(w.current_frame,w.current_frame)]
            if kind == 'merge':
                id_text = ', '.join(value for value in (w.merge_target_edit.text(),w.merge_source_edit.text()) if value.strip())
            if kind == 'segment':
                segments = w.active_track_segments() if w.active_track_id is not None else w.manual_segments()
                segment = next((item for item in segments if item['start'] <= w.current_frame <= item['end']),None)
                if segment is None:
                    raise ValueError(help_message('stash.need_segment'))
                ranges = [(int(segment['start']),int(segment['end']))]
                id_text = str(w.active_track_id) if w.active_track_id is not None else str(w.active_manual_track_name or '')
            if kind not in ('endpoints','interpolate','swap') and not w.all_ids_check.isChecked() and len(ranges) == 1:
                ids = w.parse_id_text(id_text)
                names = w.parse_manual_id_text(id_text)
                if len(ids) == 1 and not names:
                    tid = next(iter(ids))
                    for which,frame in zip(('a','b'),ranges[0]):
                        rows = w.session.frame_rows(frame,drawable_only=False)
                        if not rows.empty:
                            rows = rows[rows['track_id'].eq(tid)]
                        draft = dict(frame=str(frame),id=str(tid))
                        if len(rows) == 1:
                            draft.update({key:str(rows.iloc[0][key]) for key in ('x','y','w','h')})
                        anchors[which] = draft
                elif len(names) == 1 and not ids:
                    name = next(iter(names))
                    rows = w.manual_track_rows(name)
                    for which,frame in zip(('a','b'),ranges[0]):
                        point = rows[rows['manual_frame_aligned'].eq(frame)] if not rows.empty else rows
                        draft = dict(frame=str(frame),id=name)
                        if len(point) == 1:
                            draft.update({key:str(point.iloc[0][key]) for key in ('x','y')})
                            draft['point_order'] = safe_int(point.iloc[0].get('point_order'),None)
                        anchors[which] = draft
            if kind in ('endpoints','interpolate') and anchors:
                for which,draft in anchors.items():
                    old = getattr(w,'anchor_'+which,None) or {}
                    if (old.get('manual_track_name') == draft.get('id') and
                            safe_int(old.get('frame'),None) == safe_int(draft.get('frame'),None)):
                        draft['point_order'] = old.get('point_order')
            ids,names = set(w.parse_id_text(id_text)),set(w.parse_manual_id_text(id_text))
            if kind == 'segment' and w.active_track_id is None and w.active_manual_track_name:
                ids,names = set(),{str(w.active_manual_track_name)}
            text = ranges_to_text(ranges)
            draft = dict(name=(id_text.strip() or 'Range')+' · '+text,
                         id_text=id_text,range_text=text,ranges=ranges,
                         all_ids=w.all_ids_check.isChecked() if kind not in ('interpolate','swap','merge') else False,
                         all_frames=w.all_frames_check.isChecked() if kind in ('range','merge','change_id','position','class') else False,
                         anchors=anchors,swap=swap,auto_ids=sorted(ids),manual_names=sorted(names),auto_name=True,
                         last_frame=int(w.current_frame) if kind == 'point' else ranges[-1][1])
            if draft['all_frames']:
                draft['last_frame'] = int(w.current_frame)
            if kind in ('merge','change_id') or w.edit_tabs.currentWidget() is w.id_tab_widget:
                draft['merge'] = dict(target=w.merge_target_edit.text(),source=w.merge_source_edit.text())
                draft['new_id'] = w.split_new_id_edit.text()
            if kind == 'position':
                draft['box'] = {name:getattr(w,name+'_edit').text() for name in ('x','y','w','h')}
            if kind == 'class':
                draft['class'] = w.class_combo.currentText()
            entry = self.selected() if replace_selected or append else None
            if entry and append:
                w.operation_stash.append(entry,draft,timeline=get_video_timeline(w.session.video_path))
                self.refresh(entry['key'])
                return
            if entry:
                draft['key'] = entry['key']
                if not entry.get('auto_name',True):
                    draft.update(name=entry['name'],auto_name=False)
                timeline = get_video_timeline(w.session.video_path)
                draft['picture_refs'] = ({frame:timeline.reference(frame) for frame in
                    {draft['last_frame'], *(point for interval in ranges for point in interval),
                     *(safe_int(fields.get('frame'),draft['last_frame']) for group in (anchors,swap) for fields in group.values())}}
                    if timeline and not draft['all_frames'] else {})
                entry.clear()
                entry.update(draft)
            else:
                entry = w.operation_stash.add(w.session.video_path,draft,get_video_timeline(w.session.video_path))
            self.refresh(entry['key'])
        except ValueError as exc:
            QMessageBox.warning(self,'Cannot store operation',str(exc))

    def preview(self):
        entry = self.selected()
        for button in self.point_buttons[1:]:
            button.setEnabled(bool(entry and not entry.get('invalid')))
        self.owner._stash_preview_ranges = list(entry.get('ranges',[])) if entry and not entry.get('invalid') else []
        self.owner.update_slider_marks()

    def record_point(self, connect):
        entry = self.selected()
        if entry is None:
            return
        try:
            self.owner.operation_stash.record_point(entry,self.owner.current_frame,connect=connect,
                timeline=get_video_timeline(self.owner.session.video_path))
            self.refresh(entry['key'])
        except ValueError as exc:
            QMessageBox.warning(self,'Cannot record point',str(exc))

    def locate_row(self,row):
        if 0 <= row < self.table.rowCount():
            self.table.setCurrentCell(row,0)
            self.table.selectRow(row)
            self.restore('Start')

    def restore(self,action):
        w,entry = self.owner,self.selected()
        if not entry:
            return
        if entry.get('invalid'):
            QMessageBox.warning(self,'Invalid draft',entry['invalid'])
            return
        ranges = entry.get('ranges',[])
        if not ranges:
            return
        if action in ('Start','End'):
            w.seek_frame(min(a for a,b in ranges) if action == 'Start' else max(b for a,b in ranges))
            return
        ids = set(entry.get('auto_ids',[]))
        names = set(entry.get('manual_names',[]))
        if action == 'Use range':
            if hasattr(w,'clear_filter_edit_scope'):
                w.clear_filter_edit_scope()
            w.id_edit.setText(entry.get('id_text',''))
            w.id_text_edited()
            w.set_widget_value_quietly(w.all_ids_check,entry.get('all_ids',False))
            w.set_widget_value_quietly(w.all_frames_check,entry.get('all_frames',False))
            w.range_edit.setText(entry.get('range_text',''))
            w.range_text_edited()
            return
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        destination = self.destination.currentText()
        if destination in ('Delete','Merge ID','Change position','Change class','Change ID','Choose range'):
            self.restore('Use range')
            if destination in ('Merge ID','Change ID'):
                w.edit_tabs.setCurrentWidget(w.id_tab_widget)
                if destination == 'Merge ID':
                    merge = entry.get('merge',{})
                    ordered = list(dict.fromkeys(tid for token in entry.get('id_text','').replace(';',',').split(',')
                        for tid in sorted(w.parse_id_text(token))))
                    w.merge_target_edit.setText(merge.get('target',str(ordered[0]) if ordered else ''))
                    w.merge_source_edit.setText(merge.get('source',', '.join(map(str,ordered[1:]))))
                    button = w.merge_btn
                else:
                    w.split_new_id_edit.setText(entry.get('new_id',''))
                    button = w.split_btn
            else:
                w.edit_tabs.setCurrentIndex(0)
                button = {'Delete':w.delete_btn,'Change position':w.apply_change_btn,
                          'Change class':w.class_btn,'Choose range':w.choose_range_btn}[destination]
                if destination == 'Change position':
                    w.clear_box_value_fields()
                    for name,value in entry.get('box',{}).items():
                        getattr(w,name+'_edit').setText(value)
                elif destination == 'Change class' and entry.get('class'):
                    w.class_combo.setCurrentText(entry['class'])
            button.setFocus(Qt.FocusReason.OtherFocusReason)
            w.update_slider_marks()
            w.statusBar().showMessage(help_message('stash.sent',operation=destination),5000)
            return
        if destination == 'Trajectory':
            if len(ids) == 1 and not names:
                w.selected_track_ids = ids
                w.active_track_id = next(iter(ids))
                w.active_uid = None
                w.active_manual_track_name = None
                w.selected_manual_keys = set()
                w.selected_manual_whole_track_names = set()
            elif len(names) == 1 and not ids:
                w.selected_track_ids = set()
                w.active_track_id = None
                w.active_manual_track_name = next(iter(names))
                w.selected_manual_whole_track_names = names
                w.selected_manual_keys = w.manual_keys_for_names(names)
            else:
                QMessageBox.warning(self,'Choose one target',help_message('stash.one_target'))
                return
            w.active_uid = None
            w.selected_uids = w.selected_uids_for_frame(w.current_frame)
            w.hive_selected = False
            w.clear_filter_edit_scope()
            w.set_selection_id_edit_text()
            w.set_widget_value_quietly(w.all_frames_check,entry.get('all_frames',False))
            w.edit_tabs.setCurrentWidget(w.trajectory_panel)
            w.trajectory_panel.whole_curve.setChecked(False)
            w.trajectory_panel.curve_start.setValue(min(a for a,b in ranges))
            w.trajectory_panel.curve_end.setValue(max(b for a,b in ranges))
            w.update_sidebars()
            w.refresh_display()
            return
        fields = w.anchor_field_edits if destination == 'Interpolate' else w.swap_field_edits
        source = entry.get('anchors' if destination == 'Interpolate' else 'swap',{})
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget if destination == 'Interpolate' else w.swap_tab_widget)
        for index,(which,values) in enumerate(fields.items()):
            draft = copy.deepcopy(source.get(which,{}))
            if not source and not str(draft.get('frame','')).strip():
                draft['frame'] = min(a for a,b in ranges) if index == 0 else max(b for a,b in ranges)
                if destination == 'Interpolate':
                    text = entry.get('id_text','')
                    draft['id'] = text if ',' not in text else ''
                else:
                    ids = list(w.parse_id_text(entry.get('id_text','')))
                    draft.update(a=str(ids[0]) if ids else '',b=str(ids[1]) if len(ids)>1 else '')
            for name,edit in values.items():
                edit.setText(str(draft.get(name,'')))
            if destination == 'Interpolate':
                setattr(w,'anchor_'+which,{'point_order':draft.get('point_order')})

    def remove(self):
        entry = self.selected()
        if entry:
            self.owner.operation_stash.remove(self.owner.session.video_path,entry['key'])
            self.refresh()

    def hideEvent(self,event):
        self.owner.capture_table_column_widths(self.table)
        widths = self.owner.table_column_widths('operation_stash')
        self.owner.settings.setValue(self.owner.table_width_setting_key('operation_stash'),json.dumps(widths))
        self.owner.settings.sync()
        self.owner._stash_preview_ranges = []
        self.owner.update_slider_marks()
        super().hideEvent(event)


class OperationStashMixin:
    def remember_stash_source(self, _previous, widget):
        if not hasattr(self,'trajectory_panel'):
            return
        groups = [(key,list(fields.values())) for key,collection in
                  (('interpolate',self.anchor_field_edits),('swap',self.swap_field_edits))
                  for fields in collection.values()]
        groups += [('trajectory',[self.trajectory_panel]),
                   ('merge',[self.merge_target_edit,self.merge_source_edit]),
                   ('change_id',[self.split_new_id_edit]),
                   ('position',[self.x_edit,self.y_edit,self.w_edit,self.h_edit]),
                   ('class',[self.class_combo]),('range',[self.id_edit,self.range_edit])]
        for kind,inputs in groups:
            if any(widget is field or widget is not None and field.isAncestorOf(widget) for field in inputs):
                self._stash_input_source = kind
                return

    def refresh_operation_stash_video(self):
        dialog = getattr(self,'operation_stash_dialog',None)
        if dialog is not None and dialog.current_video != self.operation_stash.video_key(self.session.video_path):
            self._stash_preview_ranges = []
            dialog.refresh()

    def open_operation_stash(self):
        if not hasattr(self,'operation_stash'):
            self.operation_stash = OperationStash()
        dialog = getattr(self,'operation_stash_dialog',None)
        if dialog is None:
            dialog = OperationStashDialog(self)
            self.operation_stash_dialog = dialog
        dialog.refresh()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
