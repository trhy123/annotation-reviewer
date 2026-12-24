"""Compact, modeless operation-draft panel owned by the main window."""
from PySide6.QtWidgets import QPushButton as _I18nNativeQPushButton
from app.i18n import tr
import copy
import json
import re
from PySide6.QtCore import QDateTime, QEvent, QObject, QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import QAbstractSpinBox, QDateTimeEdit, QGridLayout, QHBoxLayout, QInputDialog, QLineEdit, QTableWidgetItem, QMessageBox, QStyle, QWidget
from ui.widgets import QCheckBox, QDialog, QPushButton
from ui.widgets import QTableWidget
from core.operation_stash import OperationStash, operation_parts
from core.reviewer_core import safe_int, ranges_to_text, parse_frame_ranges
from media.video_timeline import get_video_timeline
from ui.widgets import QComboBox
from ui.help_text import help_message, set_help
from ui.tables import apply_configured_table_sort, ClipNoEllipsisDelegate


class OperationInputHistory(QObject):
    """Record completed operation inputs; playback and parameter changes never enter here."""
    def __init__(self, window):
        super().__init__(window)
        self.w=window;self.pending={};self.last={};self.before={};self.suspended=False
        common=dict(id=window.id_edit,range=window.range_edit,all_ids=window.all_ids_check,all_frames=window.all_frames_check)
        self.groups={'range':common,
            'merge':dict(common,target=window.merge_target_edit,source=window.merge_source_edit,interpolate=window.id_interpolate_between_check),
            'change_id':dict(common,new_id=window.split_new_id_edit),
            'position':dict(common,**{key:getattr(window,key+'_edit') for key in ('x','y','w','h')}),
            'class':dict(common,class_name=window.class_combo),
            'interpolate':dict(common,**{slot+'.'+key:edit for slot,fields in window.anchor_field_edits.items() for key,edit in fields.items()}),
            'swap':dict(common,mode=window.swap_mode_combo,**{slot+'.'+key:edit for slot,fields in window.swap_field_edits.items() for key,edit in fields.items()}),
            'trajectory':dict(common,start=window.trajectory_panel.curve_start,end=window.trajectory_panel.curve_end,whole=window.trajectory_panel.whole_curve),
            'tracking':dict(track_id=window.tracking_controller.panel.track_id,class_name=window.tracking_controller.panel.class_name),
            'match':dict(id=window.match_bind_ids_edit,range=window.match_bind_range_edit),
            'notes':{}}
        self.labels={'range':'Edit / Common','merge':'Edit / Merge ID','change_id':'Edit / Change ID',
            'position':'Edit / Change position','class':'Edit / Change class','interpolate':'Edit / Interpolate',
            'swap':'Edit / Swap','trajectory':'Edit / Trajectory','tracking':'Tracking','match':'Match / Binding','notes':'Markers / Notes'}
        self.fields={}
        # A shared field belongs to Common; the full common scope is also captured with each operation.
        for source,fields in self.groups.items():
            for field in fields.values():self.fields.setdefault(field,source)
        for field,source in self.fields.items():
            field.installEventFilter(self)
            if isinstance(field,QLineEdit):
                changed=field.textChanged if source=='merge' else field.textEdited
                changed.connect(lambda _text,source=source:self.queue(source))
            elif isinstance(field,QComboBox):
                field.activated.connect(lambda _index,source=source:self.queue(source))
                if field.isEditable():field.lineEdit().textEdited.connect(lambda _text,source=source:self.queue(source))
            else:field.clicked.connect(lambda _checked,source=source:self.queue(source))
        self.timer=QTimer(self);self.timer.setSingleShot(True);self.timer.setInterval(800)
        self.timer.timeout.connect(self.flush)
        buttons={
            'range':[window.clear_id_btn,window.edit_delete_btn,window.delete_btn,window.choose_range_btn],
            'merge':[window.id_pair_clear_btn,window.id_source_clear_btn,window.merge_source_label_btn,window.id_pair_select_btn,window.merge_btn],
            'change_id':[window.split_btn,window.change_id_btn],
            'position':[window.clear_xywh_btn,window.apply_change_btn,window.add_apply_btn],
            'class':[window.class_btn],
            'interpolate':[window.clear_interpolate_btn,window.use_a_btn,window.use_b_btn,window.interpolate_btn,window.interpolate_delete_btn],
            'swap':window.swap_tab_widget.findChildren(_I18nNativeQPushButton),
            'trajectory':[window.trajectory_panel.curve_from_current,window.trajectory_panel.curve_to_current,window.trajectory_panel.edit_curve,window.trajectory_panel.apply_curve],
            'tracking':[window.tracking_controller.panel.new_id,window.tracking_controller.panel.confirm_id,window.tracking_controller.panel.auto_start,window.tracking_controller.panel.finish],
            'match':[window.bind_frame_btn,window.reject_manual_btn,window.unbind_manual_btn,window.ignore_manual_btn]}
        for source,controls in buttons.items():
            for button in controls:
                button.pressed.connect(lambda source=source:self.capture(source))
                button.clicked.connect(lambda _checked=False,source=source:self.queue(source))

    def values(self,source):
        values={key:(field.text() if isinstance(field,QLineEdit) else field.currentText() if isinstance(field,QComboBox) else field.isChecked())
                for key,field in self.groups[source].items()}
        if source == 'notes':
            values['notes'] = self.w.session.working_info_points.get('review_notes') or ''
        if source=='swap':values['mid_anchors']=copy.deepcopy(self.w.identity_review.mid_anchors)
        if hasattr(self.w,'pose_panel') and 'pose_json' in self.w.session.working_df:
            fields = {'position':('geometry_mode','new_pose','template'),
                      'interpolate':('interp_mode','interp_keys','replace'),
                      'trajectory':('reference','curve_scope')}.get(source)
            if fields:
                values['pose'] = {k:copy.deepcopy(getattr(self.w.pose_panel,k)) for k in fields}
        if source=='interpolate' and 'pose' in values:
            values['pose']['endpoints'] = copy.deepcopy(self.w.pose_endpoints.drafts)
        if source == 'interpolate' and (scope := self.w.interpolation_range_draft()) is not None:
            values['selection_ranges'] = [list(pair) for pair in scope[1]]
            values['range'] = ranges_to_text(scope[1])
            values['all_frames'] = False
        return values

    def available(self):
        return not (self.suspended or self.w._closing or getattr(self.w,'_loading_depth',0)) and bool(self.w.session.video_path)

    def queue(self,source):
        if not self.available():return
        video=self.w.session.video_path
        previous=self.before.pop(source,None)
        if previous is not None:self.record(*previous)
        self.pending[(self.w.operation_stash.video_key(video),source)]=(video,self.values(source),int(self.w.current_frame))
        self.timer.start()

    def capture(self,source):
        if self.available():
            self.queue(source);self.flush()

    def flush(self):
        self.timer.stop();pending,self.pending=self.pending,{}
        for (_,source),(video,values,frame) in pending.items():
            self.record(video,source,values,frame)

    def record(self,video,source,values,frame):
        if not any(str(value).strip() for value in values.values() if not isinstance(value,bool)):return
        stash=self.w.operation_stash;key=(stash.video_key(video),source)
        if key not in self.last:
            previous=next((entry for entry in reversed(stash.entries(video)) if entry.get('record_type')=='automatic' and entry.get('source')==source),None)
            self.last[key]=previous.get('input_values') if previous else None
        if self.last[key]==values:return
        self.last[key]=dict(values)
        draft=self.draft(source,values,frame)
        draft['record_type']='automatic'
        stash.add(video,draft,get_video_timeline(video))
        dialog=getattr(self.w,'operation_stash_dialog',None)
        if dialog is not None and dialog.isVisible() and stash.video_key(video)==stash.video_key(self.w.session.video_path):dialog.refresh()

    def draft(self,source,values,frame):
        text=values.get('range','');ranges=[]
        try:ranges=parse_frame_ranges(text,min_frame=1,max_frame=self.w.session.total_frames) if text else []
        except ValueError:pass  # Preserve incomplete drafts without validation dialogs.
        id_text=values.get('id',values.get('track_id',''))
        if source=='merge':id_text=', '.join(filter(None,(values['target'],values['source'])))
        extra={}
        if source in ('interpolate','swap'):
            slots=('a','b') if source=='interpolate' else ('begin','end')
            fields={slot:{key.split('.',1)[1]:value for key,value in values.items() if key.startswith(slot+'.')} for slot in slots}
            points=[safe_int(part.get('frame'),None) for part in fields.values()]
            points=[point for point in points if point is not None and 1<=point<=self.w.session.total_frames]
            if points:ranges=[(min(points),max(points))];text=ranges_to_text(ranges)
            if source == 'interpolate' and values.get('selection_ranges'):
                ranges = values['selection_ranges']
                text = ranges_to_text(ranges)
                extra['interpolate_selection'] = True
            id_text=', '.join(dict.fromkeys(part.get('id',part.get('ids','')) for part in fields.values() if part.get('id',part.get('ids',''))))
            extra['anchors' if source=='interpolate' else 'swap']=fields
        elif source=='trajectory':
            points=[safe_int(values.get(key),None) for key in ('start','end')]
            if all(point is not None and 1<=point<=self.w.session.total_frames for point in points):
                ranges=[(min(points),max(points))];text=ranges_to_text(ranges)
        if not ranges and not text:ranges=[(frame,frame)];text=str(frame)
        return dict(source=source,source_label=self.labels[source],auto_name=True,
            input_values=values,id_text=id_text,range_text=text,ranges=ranges,all_ids=values.get('all_ids',False),
            all_frames=values.get('all_frames',False),last_frame=frame,
            auto_ids=sorted(self.w.parse_id_text(id_text)),manual_names=sorted(self.w.parse_manual_id_text(id_text)),**extra)

    def restore(self,entry):
        source=entry.get('source');values=entry.get('input_values')
        if source not in self.groups or values is None:return False
        self.capture(source);self.suspended=True
        try:
            pages={'merge':self.w.id_tab_widget,'change_id':self.w.id_tab_widget,'interpolate':self.w.interpolate_tab_widget,
                   'swap':self.w.swap_tab_widget,'trajectory':self.w.trajectory_panel,'notes':self.w.markers_tab_widget}
            if source in pages:
                self.w.command_mode_tabs.setCurrentWidget(self.w.edit_tab_widget);self.w.edit_tabs.setCurrentWidget(pages[source])
            elif source in ('position','class'):
                self.w.command_mode_tabs.setCurrentWidget(self.w.edit_tab_widget);self.w.edit_tabs.setCurrentIndex(0)
            elif source=='tracking':self.w.command_mode_tabs.setCurrentWidget(self.w.tracking_controller.panel)
            if values.get('pose') and hasattr(self.w,'pose_panel'):
                panel=self.w.pose_panel
                for key in ('geometry_mode','new_pose','template','interp_mode','interp_keys','replace','reference','curve_scope'):
                    if key in values['pose']:
                        setattr(panel,key,copy.deepcopy(values['pose'][key]))
                panel.sync_edit_labels()
            for key,value in values.items():
                field=self.groups[source].get(key)
                if field is None or key in ('all_ids','all_frames'):continue
                if isinstance(field,QLineEdit):field.setText(str(value))
                elif isinstance(field,QComboBox):field.setCurrentText(str(value))
                else:field.setChecked(bool(value))
            if 'id' in values and source!='match':self.w.id_text_edited()
            for key in ('all_ids','all_frames'):
                if key in values:self.w.set_widget_value_quietly(self.groups[source][key],values[key])
            if 'range' in values and source!='match':self.w.range_text_edited()
            if source == 'interpolate':
                self.w.restore_interpolation_range_draft(entry.get('ranges') if entry.get('interpolate_selection') else None)
                self.w.pose_endpoints.restore(values.get('pose',{}))
            if source=='swap':
                review=self.w.identity_review;review.mid_anchors=copy.deepcopy(values.get('mid_anchors',[]));review.invalidate()
                if review.dialog is not None:
                    with QSignalBlocker(review.anchor_table):
                        review.anchor_table.setRowCount(len(review.mid_anchors))
                        for row,anchor in enumerate(review.mid_anchors):
                            for column,key in enumerate(('frame','ids')):review.anchor_table.setItem(row,column,QTableWidgetItem(str(anchor.get(key,''))))
            if source=='tracking':self.w._tracking_selection_id=None
        finally:self.suspended=False
        self.w.update_slider_marks()
        return True

    def eventFilter(self,field,event):
        source=self.fields.get(field)
        if source is not None:
            if event.type()==QEvent.Type.FocusIn:
                self.w._stash_input_source=source
                if self.available():self.before[source]=(self.w.session.video_path,source,self.values(source),int(self.w.current_frame))
            elif event.type()==QEvent.Type.FocusOut:
                self.flush();self.before.pop(source,None)
        return False


class StashDelegate(ClipNoEllipsisDelegate):
    def initStyleOption(self,option,index):
        super().initStyleOption(option,index)
        option.state &= ~QStyle.StateFlag.State_HasFocus


class OperationStashDialog(QDialog):
    def __init__(self, window):
        super().__init__(window,Qt.WindowType.Tool)
        self.owner = window
        self.setWindowTitle(tr('Operation stash'))
        self.setModal(False)
        self.resize(760,360)
        layout = QGridLayout(self)
        layout.setContentsMargins(5,5,5,5)
        layout.setSpacing(4)
        self.point_buttons = []
        for column,(label,key,callback) in enumerate((('New','new',lambda:self.store('point')),
                ('Connect','connect',lambda:self.record_point(True)),('Add point','add_point',lambda:self.record_point(False)))):
            button = QPushButton(tr(label))
            set_help(button,help_message('stash.'+key))
            button.clicked.connect(callback)
            layout.addWidget(button,0,column)
            self.point_buttons.append(button)
        self.store_source = QComboBox()
        for text,key in (('Focused inputs','focus'),('Range','range'),('Endpoints','endpoints'),('Segment','segment'),
                         ('Interpolate','interpolate'),('Swap','swap'),('Trajectory','trajectory'),
                         ('Merge ID','merge'),('Change ID','change_id'),('Change position','position'),('Change class','class'),
                         ('Tracking','tracking'),('Match binding','match'),('Notes','notes')):
            self.store_source.addItem(text,key)
            self.store_source.setItemData(self.store_source.count()-1,help_message('stash.source'),Qt.ItemDataRole.ToolTipRole)
        set_help(self.store_source,help_message('stash.source'))
        layout.addWidget(self.store_source,0,3)
        self.store_btn = QPushButton(tr('Store'))
        set_help(self.store_btn,help_message('stash.store_selected'))
        self.store_btn.clicked.connect(lambda:self.store(self.store_source.currentData(),replace_selected=True))
        layout.addWidget(self.store_btn,0,4)
        self.append_btn = QPushButton(tr('Append'))
        set_help(self.append_btn,help_message('stash.append'))
        self.append_btn.clicked.connect(lambda:self.store(self.store_source.currentData(),append=True))
        layout.addWidget(self.append_btn,0,5)
        filters=QWidget();filter_row=QHBoxLayout(filters);filter_row.setContentsMargins(0,0,0,0)
        self.type_filter=QComboBox();self.type_filter.addItems(['All records','Manual','Automatic'])
        self.source_filter=QComboBox();self.source_filter.addItem('All sources','')
        self.text_filter=QLineEdit();self.text_filter.setPlaceholderText(tr('Find source, ID, range or time'))
        filter_row.addWidget(self.type_filter);filter_row.addWidget(self.source_filter);filter_row.addWidget(self.text_filter,1)
        layout.addWidget(filters,1,0,1,6)
        time_filters=QWidget();time_row=QHBoxLayout(time_filters);time_row.setContentsMargins(0,0,0,0)
        self.from_check=QCheckBox(tr('From'));self.to_check=QCheckBox(tr('To'))
        now=QDateTime.currentDateTime()
        self.from_time=QDateTimeEdit(now.date().startOfDay());self.to_time=QDateTimeEdit(now.addSecs(3600))
        for control in (self.from_time,self.to_time):
            control.setDisplayFormat('HH:mm:ss  yyyy-MM-dd');control.setCalendarPopup(False)
            control.setButtonSymbols(QAbstractSpinBox.NoButtons);control.setCurrentSection(QDateTimeEdit.HourSection)
        self.restore_inputs_btn=QPushButton(tr('Restore inputs'));self.restore_inputs_btn.clicked.connect(lambda:self.restore('Inputs'))
        time_row.addWidget(self.from_check);time_row.addWidget(self.from_time)
        time_row.addWidget(self.to_check);time_row.addWidget(self.to_time);time_row.addStretch(1);time_row.addWidget(self.restore_inputs_btn)
        layout.addWidget(time_filters,2,0,1,6)
        self.table = QTableWidget(0,5)
        self.table.setHorizontalHeaderLabels(['Source / name','Inputs','Range','Time','Type'])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked | QTableWidget.EditTrigger.EditKeyPressed)
        self.table.setColumnWidth(0,180)
        self.table.setColumnWidth(1,100)
        self.table.setColumnWidth(2,150)
        self.table.setColumnWidth(3,180);self.table.setColumnWidth(4,75)
        window.register_table_widget(self.table,'operation_stash')
        self.table._review_sort_section=3;self.table._review_sort_order=Qt.DescendingOrder
        self.table.horizontalHeader().setSortIndicator(3,Qt.DescendingOrder)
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
        layout.addWidget(self.table,3,0,1,6)
        for column,label in enumerate(('Start','End','Use range')):
            button = QPushButton(tr(label))
            set_help(button,help_message('stash.'+label.lower().replace(' ','_')))
            button.clicked.connect(lambda _checked=False,label=label:self.restore(label))
            layout.addWidget(button,4,column)
        self.destination = QComboBox()
        self.destination.addItems(['Focused outputs','Range','Interpolate','Swap','Trajectory','Merge ID',
                                   'Change ID','Change position','Change class','Tracking','Match binding','Notes','Delete','Choose range'])
        set_help(self.destination,help_message('stash.destination'))
        layout.addWidget(self.destination,4,3)
        send = QPushButton(tr('Send'))
        set_help(send,help_message('stash.send'))
        send.clicked.connect(lambda:self.restore('Send'))
        layout.addWidget(send,4,4)
        remove = QPushButton(tr('×'))
        remove.setFixedWidth(24)
        set_help(remove,help_message('stash.remove'))
        remove.clicked.connect(self.remove)
        layout.addWidget(remove,4,5)
        for control in (self.type_filter,self.source_filter):control.currentIndexChanged.connect(lambda:self.refresh())
        self.text_filter.textChanged.connect(lambda:self.refresh())
        for control in (self.from_check,self.to_check):control.toggled.connect(lambda:self.refresh())
        for control in (self.from_time,self.to_time):control.dateTimeChanged.connect(lambda:self.refresh())

    def entries(self):
        return self.owner.operation_stash.entries(self.owner.session.video_path)

    def selected(self):
        if getattr(self,'current_video',None) != self.owner.operation_stash.video_key(self.owner.session.video_path):
            return None
        item = self.table.item(self.table.currentRow(),0)
        key = item.data(Qt.ItemDataRole.UserRole) if item is not None and item.isSelected() else None
        return next((entry for entry in self.entries() if entry['key'] == key),None)

    def refresh(self, selected_key=None):
        selected = self.selected()
        selected_key = selected_key or (selected['key'] if selected else None)
        self.current_video = self.owner.operation_stash.video_key(self.owner.session.video_path)
        entries=self.entries()
        source=self.source_filter.currentData()
        with QSignalBlocker(self.source_filter):
            self.source_filter.clear();self.source_filter.addItem('All sources','')
            sources={entry.get('source','range'):entry.get('source_label',entry.get('source','Edit / Common')) for entry in entries}
            for key,label in sorted(sources.items(),key=lambda pair:pair[1]):self.source_filter.addItem(label,key)
            self.source_filter.setCurrentIndex(max(0,self.source_filter.findData(source)))
        source=self.source_filter.currentData();kind=self.type_filter.currentText().lower();text=self.text_filter.text().strip().casefold()
        def matches(entry):
            stamp=QDateTime.fromString(entry.get('created_at',''),Qt.ISODateWithMs)
            return ((not source or entry.get('source','range')==source) and
                (kind=='all records' or entry.get('record_type','manual')==kind) and
                (not text or text in ' '.join(str(entry.get(key,'')) for key in ('name','source_label','id_text','range_text','created_at')).casefold()) and
                (not self.from_check.isChecked() or stamp>=self.from_time.dateTime()) and
                (not self.to_check.isChecked() or stamp<=self.to_time.dateTime()))
        entries=[entry for entry in entries if matches(entry)]
        self.table.blockSignals(True)
        try:
            self.table.clearSelection();self.table.setCurrentCell(-1,-1)
            self.table.setRowCount(len(entries))
            for row,entry in enumerate(entries):
                stamp=QDateTime.fromString(entry.get('created_at',''),Qt.ISODateWithMs).toLocalTime().toString('yyyy-MM-dd HH:mm:ss.zzz')
                parts=operation_parts(entry)
                values = (entry['name'],' | '.join(part['text'] for part in parts),entry.get('range_text',''),stamp,entry.get('record_type','manual').title())
                for column,value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    item.setData(Qt.ItemDataRole.UserRole,entry['key'])
                    item.setToolTip(str(entry.get('invalid') or value))
                    if column==1:item.setToolTip(tr('\n'.join(f"{i+1}. {part['name']}: {part['text']}" for i,part in enumerate(parts))))
                    if column>=3 or entry.get('record_type')=='automatic':item.setFlags(item.flags() & ~Qt.ItemIsEditable)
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
        if entry is None or item.column()>=3 or entry.get('record_type')=='automatic':
            return
        field = ('name','id_text','range_text')[item.column()]
        previous = ' | '.join(part['text'] for part in operation_parts(entry)) if field=='id_text' else str(entry.get(field,''))
        if item.text() == previous:
            return
        if item.column() == 0:
            entry['name'] = item.text()
            entry['auto_name'] = False
            item.setToolTip(tr(item.text()))
            self.owner.operation_stash.touch(self.owner.session.video_path,entry)
            return
        candidate = copy.deepcopy(entry)
        try:
            text = item.text().strip()
            if item.column() == 1:
                old=operation_parts(entry)
                candidate['parts']=[dict(name=old[i]['name'] if i<len(old) else f'Part {i+1}',text=value.strip()) for i,value in enumerate(text.split('|'))]
                flattened=','.join(part['text'] for part in candidate['parts'])
                ids = self.owner.parse_id_text(flattened)
                names = set(self.owner.parse_manual_id_text(flattened))
                for token in flattened.replace(';',',').split(','):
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
            candidate.pop('input_values',None)
            timeline = get_video_timeline(self.owner.session.video_path)
            candidate['picture_refs'] = ({frame:timeline.reference(frame)
                for frame in {candidate.get('last_frame',candidate['ranges'][-1][1]),
                              *(point for interval in candidate['ranges'] for point in interval)}}
                if timeline and not candidate.get('all_frames') else {})
            candidate.pop('invalid',None)
        except ValueError as exc:
            with QSignalBlocker(self.table):
                item.setText(previous)
            QMessageBox.warning(self,tr('Invalid draft'),tr(str(exc)))
            return
        entry.clear()
        entry.update(candidate)
        self.owner.operation_stash.touch(self.owner.session.video_path,entry)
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
            history=w.operation_input_history
            if kind in ('tracking','match','notes'):
                draft=history.draft(kind,history.values(kind),int(w.current_frame))
                self.save_draft(draft,replace_selected,append);return
            ranges = (w.current_ranges(default_all=False) if kind in ('range','merge','change_id','position','class')
                      else [(int(w.current_frame),int(w.current_frame))])
            anchors = {key:{name:edit.text() for name,edit in values.items()} for key,values in w.anchor_field_edits.items()}
            swap = {key:{name:edit.text() for name,edit in values.items()} for key,values in w.swap_field_edits.items()}
            id_text = w.id_edit.text()
            interpolation_scope = None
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
                    interpolation_scope = w.interpolation_range_draft()
                    if interpolation_scope is not None:
                        ranges = interpolation_scope[1]
                    swap = {}
            else:
                anchors,swap = {},{}
            if kind == 'trajectory':
                bounds = w.trajectory_range()
                ranges = w.trajectory_common_ranges() or ([bounds] if bounds else [(w.current_frame,w.current_frame)])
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
            if interpolation_scope is not None:
                draft['interpolate_selection'] = True
            if draft['all_frames']:
                draft['last_frame'] = int(w.current_frame)
            if kind in ('merge','change_id') or w.edit_tabs.currentWidget() is w.id_tab_widget:
                draft['merge'] = dict(target=w.merge_target_edit.text(),source=w.merge_source_edit.text())
                draft['new_id'] = w.split_new_id_edit.text()
            if kind == 'position':
                draft['box'] = {name:getattr(w,name+'_edit').text() for name in ('x','y','w','h')}
            if kind == 'class':
                draft['class'] = w.class_combo.currentText()
            source=('swap' if swap else 'interpolate') if kind=='endpoints' else kind
            draft.update(source=source,source_label=history.labels.get(source,source.title()),record_type='manual')
            if source in history.groups:draft['input_values']=history.values(source)
            self.save_draft(draft,replace_selected,append)
        except ValueError as exc:
            QMessageBox.warning(self,tr('Cannot store operation'),tr(str(exc)))

    def save_draft(self,draft,replace_selected,append):
        w=self.owner;timeline=get_video_timeline(w.session.video_path)
        draft['parts']=operation_parts(draft);draft['id_text']=' | '.join(part['text'] for part in draft['parts'])
        entry=self.selected() if replace_selected or append else None
        if entry and entry.get('record_type')=='automatic':entry=None
        if entry and append:
            w.operation_stash.append(entry,draft,timeline=timeline)
            entry.pop('input_values',None)
            w.operation_stash.touch(w.session.video_path,entry)
        elif entry:
            draft.update(key=entry['key'],serial=entry.get('serial',0),created_at=entry.get('created_at',w.operation_stash.now()))
            if not entry.get('auto_name',True):draft.update(name=entry['name'],auto_name=False)
            else:draft['name']=f"{draft['source_label'].removeprefix('Edit / ')} #{draft['serial']:04d}"
            draft['picture_refs']=({frame:timeline.reference(frame) for frame in
                {draft['last_frame'],*(point for interval in draft['ranges'] for point in interval),
                 *(safe_int(fields.get('frame'),draft['last_frame']) for group in ('anchors','swap') for fields in draft.get(group,{}).values())}}
                if timeline and not draft['all_frames'] else {})
            entry.clear();entry.update(draft)
            w.operation_stash.touch(w.session.video_path,entry)
        else:entry=w.operation_stash.add(w.session.video_path,draft,timeline)
        self.refresh(entry['key'])

    def preview(self):
        entry = self.selected()
        for button in self.point_buttons[1:]:
            button.setEnabled(bool(entry and entry.get('record_type')!='automatic' and not entry.get('invalid')))
        self.restore_inputs_btn.setEnabled(bool(entry and not entry.get('invalid')))
        self.owner._stash_preview_ranges = list(entry.get('ranges',[])) if entry and not entry.get('invalid') else []
        self.owner.update_slider_marks()

    def record_point(self, connect):
        entry = self.selected()
        if entry is None:
            return
        try:
            self.owner.operation_stash.record_point(entry,self.owner.current_frame,connect=connect,
                timeline=get_video_timeline(self.owner.session.video_path))
            entry.pop('input_values',None)
            self.owner.operation_stash.touch(self.owner.session.video_path,entry)
            self.refresh(entry['key'])
        except ValueError as exc:
            QMessageBox.warning(self,tr('Cannot record point'),tr(str(exc)))

    def locate_row(self,row):
        if 0 <= row < self.table.rowCount():
            self.table.setCurrentCell(row,0)
            self.table.selectRow(row)
            self.restore('Start')

    def output_destination(self):
        text=self.destination.currentText()
        if text!='Focused outputs':return text
        return {'range':'Range','merge':'Merge ID','change_id':'Change ID','position':'Change position','class':'Change class',
            'interpolate':'Interpolate','swap':'Swap','trajectory':'Trajectory','tracking':'Tracking',
            'match':'Match binding','notes':'Notes'}.get(getattr(self.owner,'_stash_input_source','range'),'Range')

    def parts_for_destination(self,entry,destination):
        parts=operation_parts(entry)
        capacity=2 if destination in ('Merge ID','Change ID','Interpolate','Swap') else 1
        if len(parts)<=capacity:return parts
        filled=[(index,part) for index,part in enumerate(parts) if part['text'].strip()]
        if len({part['text'] for _,part in filled})<=1:return [filled[0][1] if filled else parts[0]]
        choices=[f"{index+1}. {part['name']}: {part['text'][:60]}"+('…' if len(part['text'])>60 else '') for index,part in enumerate(parts)]
        chosen,ok=QInputDialog.getItem(self,tr('Choose input part'),help_message('stash.choose_part',destination=destination),choices,0,False)
        return [parts[choices.index(chosen)]] if ok else None

    def restore_common(self,entry,text):
        w=self.owner;w.operation_input_history.capture('range')
        w.clear_filter_edit_scope();w.id_edit.setText(text);w.id_text_edited()
        w.set_widget_value_quietly(w.all_ids_check,entry.get('all_ids',False) and len(operation_parts(entry))==1)
        w.set_widget_value_quietly(w.all_frames_check,entry.get('all_frames',False))
        w.range_edit.setText(entry.get('range_text',''));w.range_text_edited()

    def restore(self,action):
        w,entry = self.owner,self.selected()
        if not entry:
            return
        if entry.get('invalid'):
            QMessageBox.warning(self,tr('Invalid draft'),tr(entry['invalid']))
            return
        if action=='Inputs':
            if not w.operation_input_history.restore(entry):self.restore('Use range')
            return
        ranges = entry.get('ranges',[])
        if not ranges:
            return
        if action in ('Start','End'):
            w.seek_frame(min(a for a,b in ranges) if action == 'Start' else max(b for a,b in ranges))
            return
        destination='Range' if action=='Use range' else self.output_destination()
        parts=self.parts_for_destination(entry,destination)
        if parts is None:return
        text=parts[0]['text']
        ids=set(w.parse_id_text(text));names=set(w.parse_manual_id_text(text))
        names.update(name for name in entry.get('manual_names',[]) if name in {token.strip() for token in text.replace(';',',').split(',')})
        if destination=='Range':self.restore_common(entry,text);return
        source={'Interpolate':'interpolate','Swap':'swap','Trajectory':'trajectory','Merge ID':'merge',
                'Change ID':'change_id','Change position':'position','Change class':'class','Tracking':'tracking',
                'Match binding':'match','Notes':'notes'}.get(destination,'range')
        w.operation_input_history.capture(source)
        if destination in ('Tracking','Match binding','Notes'):
            if destination=='Tracking':
                w.command_mode_tabs.setCurrentWidget(w.tracking_controller.panel)
                w.tracking_controller.panel.track_id.setText(text);w._tracking_selection_id=None
                name=entry.get('class',entry.get('input_values',{}).get('class_name'))
                if name:w.tracking_controller.panel.class_name.setCurrentText(name)
            elif destination=='Match binding':
                w.command_mode_tabs.setCurrentWidget(w.match_tab_widget)
                w.match_bind_ids_edit.setText(text);w.match_bind_range_edit.setText(entry.get('range_text',''))
            else:
                w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
                w.edit_tabs.setCurrentWidget(w.markers_tab_widget)
                w.edit_marker_text('review_notes', initial=text)
            return
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        if destination in ('Delete','Merge ID','Change position','Change class','Change ID','Choose range'):
            self.restore_common(entry,text)
            if destination in ('Merge ID','Change ID'):
                w.edit_tabs.setCurrentWidget(w.id_tab_widget)
                if destination == 'Merge ID':
                    ordered = list(dict.fromkeys(tid for token in text.replace(';',',').split(',')
                        for tid in sorted(w.parse_id_text(token))))
                    w.merge_target_edit.setText(parts[0]['text'] if len(parts)>1 else str(ordered[0]) if ordered else text)
                    w.merge_source_edit.setText(parts[1]['text'] if len(parts)>1 else ', '.join(map(str,ordered[1:])))
                    button = w.merge_btn
                else:
                    w.split_new_id_edit.setText(parts[1]['text'] if len(parts)>1 else entry.get('new_id',''))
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
                QMessageBox.warning(self,tr('Choose one target'),help_message('stash.one_target'))
                return
            w.active_uid = None
            w.selected_uids = w.selected_uids_for_frame(w.current_frame)
            w.hive_selected = False
            w.clear_filter_edit_scope()
            w.set_selection_id_edit_text()
            w.set_widget_value_quietly(w.all_frames_check,entry.get('all_frames',False))
            w.range_edit.setText(ranges_to_text(ranges))
            w.edit_tabs.setCurrentWidget(w.trajectory_panel)
            w.trajectory_panel.whole_curve.setChecked(False)
            w.trajectory_panel.curve_start.setValue(min(a for a,b in ranges))
            w.trajectory_panel.curve_end.setValue(max(b for a,b in ranges))
            w.update_sidebars()
            w.refresh_display()
            return
        fields = w.anchor_field_edits if destination == 'Interpolate' else w.swap_field_edits
        saved_fields = entry.get('anchors' if destination == 'Interpolate' else 'swap',{})
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget if destination == 'Interpolate' else w.swap_tab_widget)
        for index,(which,values) in enumerate(fields.items()):
            draft = copy.deepcopy(saved_fields.get(which,{}))
            if not str(draft.get('frame','')).strip():
                draft['frame'] = min(a for a,b in ranges) if index == 0 else max(b for a,b in ranges)
            value=parts[min(index,len(parts)-1)]['text']
            key='id' if destination=='Interpolate' else 'ids'
            if draft.get(key) and draft[key]!=value:
                for field in ('x','y','w','h','point_order'):draft.pop(field,None)
            draft[key]=value
            for name,edit in values.items():
                if destination=='Swap' and name in ('a','b'):continue
                edit.setText(str(draft.get(name,'')))
            if destination == 'Interpolate':
                setattr(w,'anchor_'+which,{'point_order':draft.get('point_order')})
        if destination == 'Interpolate':
            w.restore_interpolation_range_draft(ranges if entry.get('interpolate_selection') else None)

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
    def initialize_operation_inputs(self):
        self.operation_stash=OperationStash(self.recovery_store.directory/'operation_stash')
        self.operation_input_history=OperationInputHistory(self)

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
        self.operation_input_history.flush()
        dialog = getattr(self,'operation_stash_dialog',None)
        if dialog is None:
            dialog = OperationStashDialog(self)
            self.operation_stash_dialog = dialog
        dialog.refresh()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
