"""Draft-only identity review UI; edits use the existing undo/save command path."""
from PySide6.QtWidgets import QCheckBox as _I18nNativeQCheckBox
from PySide6.QtWidgets import QPushButton as _I18nNativeQPushButton
from app.i18n import tr
from concurrent.futures import ThreadPoolExecutor
import threading

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QSignalBlocker, QTimer, Signal, QItemSelection, QItemSelectionModel
from PySide6.QtGui import QColor, QPainterPath, QPen, QPolygonF, QPalette
from PySide6.QtWidgets import QAbstractItemView, QApplication, QFrame, QGridLayout, QHeaderView, QHBoxLayout, QSizePolicy, QTableWidgetItem, QStyle, QStyleOptionViewItem, QVBoxLayout, QWidget
from ui.widgets import QCheckBox, QDialog, QDialogButtonBox, QLabel, QPushButton, QTabWidget
from ui.widgets import QTableWidget
from PySide6.QtWidgets import QLineEdit as QtLineEdit

from core.identity_review import merge_fragment_candidates, duplicate_box_candidates, reference_fragment_candidates, position_identity_plan
from core.reviewer_core import EditCommand, bool_keep_mask, contiguous_ranges, display_track_id, ranges_to_text, safe_int
from ui.help_text import help_message, set_help
from ui.widgets import QComboBox, QLineEdit, SimpleFloatEdit, SimpleIntEdit
from ui.tables import ClipNoEllipsisDelegate, configure_table_headers, id_text_outline
from ui.match_helpers import binding_color


MERGE_CANDIDATE_ROLE = int(Qt.UserRole)+1
MERGE_BRANCH_ROLE = int(Qt.UserRole)+2
CANDIDATE_ID, CANDIDATE_USE, CANDIDATE_RANGE = 0, 1, 2


class CandidateDialog(QDialog):
    def keyPressEvent(self,event):
        from ui.input import text_editor
        if not text_editor(QApplication.focusWidget()) and self.parent().playback_shortcut(event):
            event.accept();return
        super().keyPressEvent(event)

    def focus_playback(self):
        window=self.parent();window.activateWindow();window.canvas.setFocus(Qt.OtherFocusReason)


class CandidateStatus(QLabel):
    def setText(self,text):
        super().setText(tr(text));self.setToolTip(tr(text))


def candidate_color(index):
    return QColor(*binding_color(index))


def candidate_key(item):
    key=item['id'],item['start'],item['end']
    return (*key,'duplicate',item['from_id']) if item.get('duplicate') else key


def candidate_colors(records):
    identities = {}
    return [candidate_color(index if item.get('duplicate') else identities.setdefault(item['id'],index))
            for index,item in enumerate(records)]


class CandidateIdDelegate(ClipNoEllipsisDelegate):
    def paint(self, painter, option, index):
        if index.column() == CANDIDATE_USE or (index.column() != CANDIDATE_ID and not index.data(MERGE_BRANCH_ROLE)):
            return super().paint(painter,option,index)
        foreground=index.data(Qt.ForegroundRole)
        if foreground is None:return super().paint(painter,option,index)
        opt=QStyleOptionViewItem(option);self.initStyleOption(opt,index)
        text=opt.text;opt.text=''
        painter.save();painter.setClipRect(opt.rect.adjusted(1,0,-1,0))
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem,opt,painter,opt.widget)
        color=foreground.color();painter.setFont(opt.font);painter.setPen(color)
        rect=opt.rect.adjusted(3,0,-2,0)
        background=(QColor(255,230,0) if opt.state & QStyle.State_Selected else
                    opt.backgroundBrush.color() if opt.backgroundBrush.style()!=Qt.NoBrush else opt.palette.color(QPalette.Base))
        outline=id_text_outline(color,background)
        if outline is not None:
            bounds=QStyle.alignedRect(opt.direction,opt.displayAlignment,opt.fontMetrics.size(Qt.TextSingleLine,text),rect)
            path=QPainterPath();path.addText(QPointF(bounds.left(),bounds.top()+opt.fontMetrics.ascent()),opt.font,text)
            painter.setPen(QPen(outline,.6));painter.setBrush(color);painter.drawPath(path)
        else:painter.drawText(rect,opt.displayAlignment,text)
        painter.restore()


class CandidateRowHeader(QHeaderView):
    def paintSection(self, painter, rect, section):
        if section!=self.parent().frame_row:
            return super().paintSection(painter,rect,section)
        painter.save();painter.fillRect(rect,QColor(255,230,0));painter.setPen(QColor(0,0,0))
        painter.drawText(rect,Qt.AlignCenter,str(self.model().headerData(section,Qt.Vertical) or ''))
        painter.restore()


class MergeCandidateTable(QTableWidget):
    draftsChanged = Signal()

    def __init__(self, id_rgb=lambda tid:(0,0,0)):
        super().__init__(0,9)
        self.id_rgb = id_rgb
        self.results = []
        self.ordered_results = []
        self.gap_row = self.last_frame = self.frame_row = None
        self.clicked_key = None
        self.sort_column,self.sort_descending = CANDIDATE_RANGE,False
        self.setHorizontalHeaderLabels(['ID','Use','Range','Frames','Gap','Distance','IoU','From ID','Batch'])
        configure_table_headers(self,enable_sort=False)
        self.setItemDelegate(CandidateIdDelegate(self))
        self.setVerticalHeader(CandidateRowHeader(Qt.Vertical,self))
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.horizontalHeader().setSectionResizeMode(CANDIDATE_RANGE,QHeaderView.Stretch)
        self.horizontalHeader().setSortIndicatorShown(True)
        self.horizontalHeader().setSortIndicator(CANDIDATE_RANGE,Qt.AscendingOrder)
        self.horizontalHeader().sectionDoubleClicked.connect(self.sort_candidates)
        self.setColumnWidth(0,70);self.setColumnWidth(1,32);self.setColumnWidth(2,190)
        self.setColumnWidth(3,65);self.setColumnWidth(4,55);self.setColumnWidth(5,85)
        self.setColumnWidth(6,55);self.setColumnWidth(7,75);self.setColumnWidth(8,55)
        self.verticalHeader().setMinimumSectionSize(2)

    def selected_keys(self):
        return {candidate_key(item) for index in self.selectionModel().selectedRows()
                if (item:=self.candidate(index.row())) is not None}

    def checked_keys(self):
        return {candidate_key(item) for row in range(self.rowCount())
                if (item:=self.candidate(row)) is not None and self.item(row,CANDIDATE_USE).checkState()==Qt.Checked}

    def set_candidates(self, found, *, checked=None, selected=()):
        current=self.candidate(self.currentRow())
        current_key=candidate_key(current) if current is not None else None
        blocked=self.blockSignals(True);self.setUpdatesEnabled(False)
        try:
            self.results=sorted(found,key=lambda item:(item['start'],item['end'],item['id']))
            fields=('id','use','range','frames','gap','distance','iou','from_id','batch')
            def sort_value(item):
                field=fields[self.sort_column]
                if field=='range':return item['start'],item['end'],item['id']
                if field=='frames':return item['end']-item['start']+1
                if field=='use':return candidate_key(item) in checked if checked is not None else not item.get('branch') and (item.get('reference') or not item.get('duplicate'))
                return item.get(field,1)
            ordered=sorted(self.results,key=sort_value,reverse=self.sort_descending)
            self.ordered_results=ordered
            colors={candidate_key(item):color.lighter(180) for item,color in zip(self.results,candidate_colors(self.results))}
            self.gap_row=self.last_frame=self.frame_row=None
            self.clearSpans();self.clearContents();self.setRowCount(len(ordered)+2 if ordered else 0)
            selection=QItemSelection()
            for row,record in enumerate(ordered,1):
                self.setRowHeight(row,self.verticalHeader().defaultSectionSize())
                self.setVerticalHeaderItem(row,QTableWidgetItem(str(row)))
                values=(display_track_id(record['id']),'',f"{record['start']}-{record['end']}",
                    str(record['end']-record['start']+1),'—' if record.get('duplicate') else str(record['gap']),f"{record['distance']:.3f}",
                    f"{record['iou']:.2f}" if 'iou' in record else '—',display_track_id(record['from_id']),str(record.get('batch',1)))
                key=candidate_key(record)
                for col,text in enumerate(values):
                    item=QTableWidgetItem(text);item.setData(Qt.UserRole,record['id'])
                    item.setBackground(colors[key]);self.setItem(row,col,item)
                    if record.get('reference'):item.setToolTip(help_message('operations.merge.candidates.reference'))
                    if record.get('branch') and col!=CANDIDATE_ID:
                        item.setForeground(QColor(190,30,30));item.setData(MERGE_BRANCH_ROLE,True)
                use=self.item(row,CANDIDATE_USE)
                use.setFlags(Qt.ItemIsUserCheckable|Qt.ItemIsEnabled|Qt.ItemIsSelectable)
                use.setCheckState(Qt.Checked if (key in checked if checked is not None else not record.get('branch') and (record.get('reference') or not record.get('duplicate'))) else Qt.Unchecked)
                item=self.item(row,CANDIDATE_ID);font=item.font();font.setBold(True);item.setFont(font)
                item.setForeground(QColor(*self.id_rgb(record['id'])))
                self.item(row,CANDIDATE_RANGE).setData(MERGE_CANDIDATE_ROLE,record)
                if key==current_key:self.setCurrentCell(row,CANDIDATE_RANGE,QItemSelectionModel.NoUpdate)
                if key in selected:selection.select(self.model().index(row,0),self.model().index(row,self.columnCount()-1))
            self.pad_edges()
            self.selectionModel().select(selection,QItemSelectionModel.ClearAndSelect)
        finally:
            self.setUpdatesEnabled(True);self.blockSignals(blocked)

    def sort_candidates(self, column):
        checked,selected,frame=self.checked_keys(),self.selected_keys(),self.last_frame
        self.sort_descending=not self.sort_descending if column==self.sort_column else False
        self.sort_column=column
        self.horizontalHeader().setSortIndicator(column,Qt.DescendingOrder if self.sort_descending else Qt.AscendingOrder)
        self.set_candidates(self.results,checked=checked,selected=selected)
        if frame is not None:self.follow_frame(frame)

    def pad_edges(self):
        if not self.results:return
        # Blank half-viewports make even the first and last result centerable.
        for row in (0,self.rowCount()-1):
            item=QTableWidgetItem();item.setFlags(Qt.NoItemFlags)
            self.setItem(row,0,item);self.setVerticalHeaderItem(row,QTableWidgetItem(''))
            if self.columnSpan(row,0)!=self.columnCount():self.setSpan(row,0,1,self.columnCount())
            self.setRowHeight(row,max(2,self.viewport().height()//2))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if self.results:self.pad_edges();self.center_current()

    def center_current(self,item=None):
        if item is None:
            row=self.frame_row if self.frame_row is not None else self.gap_row
            item=self.item(row,0) if row is not None else None
        if item is None:return
        # Use section pixels, rather than Qt's row-based PositionAtCenter estimate.
        target=self.verticalHeader().sectionPosition(item.row())+(self.rowHeight(item.row())-1)//2-self.viewport().rect().center().y()
        self.verticalScrollBar().setValue(target)

    def candidate(self,row):
        item=self.item(row,CANDIDATE_RANGE)
        return item.data(MERGE_CANDIDATE_ROLE) if item is not None else None

    def checked_ids(self):
        return {key[0] for key in self.checked_keys()}

    def follow_frame(self,frame):
        if frame==self.last_frame:return
        blocked=self.blockSignals(True)
        try:
            self.last_frame=int(frame)
            matches=[row for row,item in enumerate(self.ordered_results,1) if item['start']<=frame<=item['end']]
            matching_row=(min(matches,key=lambda row:(candidate_key(self.ordered_results[row-1])!=self.clicked_key,
                          self.ordered_results[row-1]['score'])) if matches else None)
            if matching_row is not None and self.gap_row is None and self.frame_row==matching_row:return
            self.frame_row=None
            if self.gap_row is not None:
                self.clearSpans();self.removeRow(self.gap_row);self.gap_row=None
            if not self.results:return
            if matches:
                self.frame_row=matching_row
            else:
                # Range ordering has a meaningful chronological insertion point.
                # In other sorts the line follows the nearest preceding result.
                preceding=[row for row,item in enumerate(self.ordered_results,1) if item['end']<frame]
                row=(max(preceding,key=lambda row:self.ordered_results[row-1]['end'])+1) if preceding else 1
                self.insertRow(row);self.setSpan(row,0,1,self.columnCount());self.setRowHeight(row,4)
                item=QTableWidgetItem();item.setFlags(Qt.NoItemFlags);item.setBackground(QColor(255,230,0))
                self.setItem(row,0,item);self.setVerticalHeaderItem(row,QTableWidgetItem(''));self.gap_row=row
            self.pad_edges();self.center_current();self.verticalHeader().viewport().update()
        finally:self.blockSignals(blocked)

    def set_selected_use(self,enabled):
        with QSignalBlocker(self):
            for index in self.selectionModel().selectedRows():
                if self.candidate(index.row()) is not None:
                    self.item(index.row(),CANDIDATE_USE).setCheckState(Qt.Checked if enabled else Qt.Unchecked)
        self.draftsChanged.emit()

    def remove_selected(self):
        removed=self.selected_keys()
        if not removed:return False
        checked,frame=self.checked_keys(),self.last_frame
        self.set_candidates([item for item in self.results if candidate_key(item) not in removed],checked=checked)
        if frame is not None:self.follow_frame(frame)
        self.draftsChanged.emit()
        return True



def build_swap_panel(w, layout):
    w.swap_field_edits = {key:{name:QLineEdit() for name in ('frame','a','b','ids')} for key in ('begin','end')}
    w.swap_mode_combo = QComboBox();w.swap_mode_combo.addItems(['Exchange','Position'])
    w.swap_preview_btn = QPushButton(tr('Preview'));w.swap_preview_btn.setCheckable(True)
    w.swap_btn = QPushButton(tr('Swap A ↔ B'))
    w.clear_swap_btn = QPushButton(tr('Clear'))
    set_help(w.clear_swap_btn,help_message('operations.swap.clear'))
    w.use_swap_a_btn = QPushButton(tr('Selected as Begin'))
    w.use_swap_b_btn = QPushButton(tr('Selected as End'))
    w.swap_anchors_btn = QPushButton(tr('Anchors'))
    w.swap_jump_buttons = {key:QPushButton(tr(text)) for key,text in (('begin','Swap Begin:'),('end','Swap End:'))}
    layout.addWidget(w.swap_mode_combo,0,0)
    layout.addWidget(w.swap_anchors_btn,0,1)
    layout.addWidget(QLabel(tr('frame')),0,2,alignment=Qt.AlignCenter)
    layout.addWidget(QLabel(tr('ID')),0,3,alignment=Qt.AlignCenter)
    layout.addWidget(w.swap_btn,0,4)
    layout.addWidget(w.swap_preview_btn,1,0)
    layout.addWidget(w.swap_jump_buttons['begin'],1,1,alignment=Qt.AlignRight)
    layout.addWidget(w.swap_field_edits['begin']['frame'],1,2)
    layout.addWidget(w.swap_field_edits['begin']['ids'],1,3)
    layout.addWidget(w.use_swap_a_btn,1,4)
    layout.addWidget(w.clear_swap_btn,2,0)
    layout.addWidget(w.swap_jump_buttons['end'],2,1,alignment=Qt.AlignRight)
    layout.addWidget(w.swap_field_edits['end']['frame'],2,2)
    layout.addWidget(w.swap_field_edits['end']['ids'],2,3)
    layout.addWidget(w.use_swap_b_btn,2,4)
    layout.setColumnStretch(2,1);layout.setColumnStretch(3,2)
    w.identity_review = IdentityReview(w)
    w.canvas.identity_review_paint = w.identity_review.paint
    w.merge_target_edit.textChanged.connect(lambda _text:w.canvas.update())
    w.merge_source_edit.textChanged.connect(lambda _text:w.canvas.update())
    w.merge_source_edit.textChanged.connect(w.identity_review.refresh_source_table)
    w.merge_source_edit.installEventFilter(w.identity_review)
    w.id_edit.installEventFilter(w.identity_review)
    w.range_edit.installEventFilter(w.identity_review)
    w.id_edit.textEdited.connect(w.identity_review.refresh_source_table)
    w.range_edit.textEdited.connect(w.identity_review.refresh_source_table)
    w.edit_tabs.currentChanged.connect(w.identity_review.mini_tab_changed)
    w.command_mode_tabs.currentChanged.connect(w.identity_review.mini_tab_changed)
    w.tabs.tabBar().tabBarClicked.connect(w.identity_review.mini_tab_changed)
    for which, fields in w.swap_field_edits.items():
        for name,edit in fields.items():
            edit.setAlignment(Qt.AlignCenter);edit.setMinimumWidth(35)
            edit.textChanged.connect(lambda _text,which=which,name=name:w.identity_review.fields_changed(which,name))
        fields['ids'].setMinimumWidth(75)
        fields['a'].hide();fields['b'].hide()
        set_help(w.swap_jump_buttons[which],help_message('operations.swap.goto'))
        w.swap_jump_buttons[which].clicked.connect(lambda _checked=False,which=which:w.navigate_edit_endpoint('swap',which))
    for button in (*w.anchor_jump_buttons.values(),*w.swap_jump_buttons.values(),w.merge_source_label_btn):
        button.setFlat(True);button.setAutoDefault(False);button.setCursor(Qt.PointingHandCursor)
        button.setStyleSheet('QPushButton { border: none; background: transparent; padding: 0px; text-align: left; }')
        button.setSizePolicy(QSizePolicy.Minimum,QSizePolicy.Fixed)
    w.use_swap_a_btn.clicked.connect(lambda:w.set_swap_anchor('begin'))
    w.use_swap_b_btn.clicked.connect(lambda:w.set_swap_anchor('end'))
    w.clear_swap_btn.clicked.connect(w.clear_swap_fields)
    w.swap_btn.clicked.connect(w.command_swap_rows)
    w.swap_preview_btn.toggled.connect(w.identity_review.preview)
    w.swap_mode_combo.currentTextChanged.connect(w.identity_review.invalidate)
    w.swap_anchors_btn.clicked.connect(w.identity_review.show_details)
    w.range_edit.textEdited.connect(w.identity_review.invalidate)
    w.all_frames_check.toggled.connect(w.identity_review.invalidate)
    w.identity_review.invalidate()


class IdentityReview(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.w = window
        self.plan = None
        self.mid_anchors = []
        self.dialog = self.merge_dialog = None
        self.source_popup = None
        self.merge_segments = []
        self.future = None
        self.stop = threading.Event()
        self.executor = None
        self.timer = QTimer(self);self.timer.setInterval(40);self.timer.timeout.connect(self.poll)
        window.destroyed.connect(self.shutdown)

    def shutdown(self):
        self.stop.set()
        if self.executor is not None:
            self.executor.shutdown(wait=False,cancel_futures=True)

    def calculate(self, work, done):
        self.stop.set()
        if self.future is not None:self.future.cancel()
        self.stop = threading.Event()
        if self.executor is None:self.executor = ThreadPoolExecutor(max_workers=1,thread_name_prefix='identity-review')
        self.document = self.w.session,self.w.session.navigation_revision
        self.done = done
        self.future = self.executor.submit(work,self.stop.is_set)
        self.timer.start()

    def poll(self):
        if self.future is None or not self.future.done():return
        future,self.future = self.future,None;self.timer.stop()
        if self.stop.is_set() or self.document != (self.w.session,self.w.session.navigation_revision):
            if self.merge_dialog is not None:
                self.merge_busy=False;self.merge_search_btn.setText(tr('Search'));self.merge_update_controls()
                self.merge_status.setText(tr('Search cancelled: the document changed. Search again from a current box.'))
            self.invalidate();return
        try:
            result = future.result()
        except Exception as exc:
            self.invalidate()
            self.w.statusBar().showMessage(tr(str(exc)),8000)
            if self.merge_dialog is not None:
                self.merge_busy=False;self.merge_search_btn.setText(tr('Search'));self.merge_update_controls()
                self.merge_status.setText(tr(str(exc)))
            return
        self.done(result)

    def invalidate(self, *_args, refresh=True):
        had_plan = self.plan is not None
        self.stop.set();self.plan = None
        w = self.w
        with QSignalBlocker(w.swap_preview_btn):w.swap_preview_btn.setChecked(False)
        w.swap_preview_btn.setText(tr('Preview'))
        w.swap_btn.setEnabled(w.swap_mode_combo.currentText() == 'Exchange')
        w.swap_anchors_btn.setEnabled(w.swap_mode_combo.currentText() == 'Position')
        if hasattr(w,'slider'):w.update_slider_marks()
        if had_plan and refresh:w.refresh_display()

    def fields_changed(self, which, name):
        fields = self.w.swap_field_edits[which]
        if name in ('a','b'):
            text = ', '.join(dict.fromkeys(e.text().strip() for key,e in fields.items() if key in ('a','b') and e.text().strip()))
            with QSignalBlocker(fields['ids']):fields['ids'].setText(text)
        elif name == 'ids':
            ids = sorted(self.w.parse_id_text(fields['ids'].text()))
            for index,key in enumerate(('a','b')):
                with QSignalBlocker(fields[key]):fields[key].setText(display_track_id(ids[index]) if index < len(ids) else '')
        self.invalidate()

    def reset(self):
        self.invalidate();self.mid_anchors.clear()
        self.hide_source_table()
        if self.dialog is not None:self.dialog.close();self.dialog.deleteLater();self.dialog = None
        if self.merge_dialog is not None:self.merge_dialog.close();self.merge_dialog.deleteLater();self.merge_dialog = None

    def connect_merge_table(self, table):
        table.installEventFilter(self)
        table.itemSelectionChanged.connect(lambda:self.select_merge_table(table))
        table.cellClicked.connect(lambda row,col:self.merge_row_clicked(table,row,col))

    def select_merge_table(self, table, *, all_frames=False):
        if self.source_popup is not None and table is self.source_table:
            values=[table.item(index.row(),0).data(Qt.UserRole) for index in table.selectionModel().selectedRows()]
            if self.mini_kind=='range':
                if values:
                    w=self.w
                    w._range_guard=True
                    try:
                        w.all_frames_check.setChecked(False);w.range_edit.setText(ranges_to_text(values))
                    finally:w._range_guard=False
                    w.range_text_edited();w.update_slider_marks()
                return
            if any(isinstance(value,str) for value in values):
                self.w.id_edit.setText(', '.join(display_track_id(value) if isinstance(value,int) else value for value in values))
                self.w.jump_select_id();return
        ids = {safe_int(table.item(index.row(),0).data(Qt.UserRole),None)
               for index in table.selectionModel().selectedRows() if table.item(index.row(),0) is not None}
        ids.discard(None)
        w=self.w
        if (ids==w.selected_track_ids and (w.active_track_id in ids or not ids and w.active_track_id is None)
                and not w.selected_manual_keys and not w.selected_manual_whole_track_names
                and not getattr(w,'_id_input_user_owned',False)
                and w.parse_id_text(w.id_edit.text())==ids
                and (not all_frames or w.all_frames_check.isChecked())):return
        self.w.apply_ids_selection(table,ids,all_frames=all_frames)

    def merge_row_clicked(self, table, row, col):
        item = table.item(row,col)
        if self.source_popup is not None and table is self.source_table and self.mini_kind=='range':
            if item is not None and item.isSelected():
                start,end=item.data(Qt.UserRole)
                self.w.sync_video_to_frame(max(start,min(end,self.w.current_frame)),update_panels=True)
            return
        tid = safe_int(item.data(Qt.UserRole),None) if item is not None and item.isSelected() else None
        if tid is None:return
        self.select_merge_table(table)
        candidate = table.candidate(row) if isinstance(table,MergeCandidateTable) else None
        frame = max(candidate['start'],min(candidate['end'],self.w.current_frame)) if candidate is not None else None
        self.w.jump_to_ids_row(tid,frame=frame)
        if candidate is not None:
            table.clicked_key=candidate_key(candidate)
            table.frame_row=row;table.center_current(table.item(row,CANDIDATE_RANGE))
            table.verticalHeader().viewport().update()
            self.merge_dialog.focus_playback()

    def eventFilter(self, obj, event):
        if self.source_popup is not None and obj is self.source_table.horizontalHeader().viewport():
            if event.type() == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
                self.hide_source_table()
                return True
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self._mini_drag = (event.globalPosition().toPoint(), self.source_popup.pos())
                return True
            if event.type() == QEvent.MouseMove and getattr(self, '_mini_drag', None):
                start, position = self._mini_drag
                delta = event.globalPosition().toPoint() - start
                if self._mini_pinned or delta.manhattanLength() >= QApplication.startDragDistance():
                    self._mini_pinned = True
                    self.source_popup.move(position + delta)
                return True
            if event.type() == QEvent.MouseButtonRelease:
                self._mini_drag = None
                return True
        if obj in (self.w.merge_source_edit,self.w.id_edit,self.w.range_edit) and event.type()==QEvent.MouseButtonDblClick:
            if self.source_popup is not None and self.source_popup.isVisible() and self.mini_edit is obj:
                self.hide_source_table()
            else:self.show_source_table(obj)
        if event.type()==QEvent.KeyPress and isinstance(obj,MergeCandidateTable):
            return True
        if event.type()==QEvent.KeyPress and isinstance(obj,QTableWidget):
            if event.key()==Qt.Key_Delete:
                if self.source_popup is not None and obj is self.source_table and self.mini_kind=='source':
                    removed={safe_int(obj.item(index.row(),0).data(Qt.UserRole),None) for index in obj.selectionModel().selectedRows()}
                    ids=self.w.parse_id_text(self.w.merge_source_edit.text())-removed
                    self.w.merge_source_edit.setText(', '.join(display_track_id(tid) for tid in sorted(ids)))
                    self.select_merge_table(obj)
                return True
            if event.key()==Qt.Key_A and event.modifiers() & Qt.ControlModifier:
                with QSignalBlocker(obj):obj.selectAll()
                self.select_merge_table(obj,all_frames=True);return True
            if event.key()==Qt.Key_Escape and self.source_popup is not None and obj is self.source_table:
                self.hide_source_table();return True
        return super().eventFilter(obj,event)

    def mini_tab_changed(self, *_args):
        if not getattr(self, '_mini_pinned', False):
            self.hide_source_table()

    def hide_source_table(self):
        self._mini_pinned = False
        self._mini_drag = None
        if self.source_popup is not None:
            self.source_popup.hide()
            with QSignalBlocker(self.source_table):
                self.source_table.clearSelection()
                self.source_table.setCurrentCell(-1, -1)
                self.source_table.source_ids = None

    def show_source_table(self, edit=None):
        w = self.w
        edit=edit or w.merge_source_edit
        if not edit.text().strip():return
        self._mini_pinned = False
        self._mini_drag = None
        self.mini_edit=edit
        self.mini_kind='range' if edit is w.range_edit else 'ids' if edit is w.id_edit else 'source'
        if self.source_popup is None:
            self.source_popup = QFrame(w,Qt.Tool|Qt.FramelessWindowHint)
            self.source_popup.setFrameShape(QFrame.StyledPanel)
            self.source_popup.setAttribute(Qt.WA_ShowWithoutActivating)
            layout = QVBoxLayout(self.source_popup);layout.setContentsMargins(2,2,2,2)
            table = self.source_table = QTableWidget(0,1)
            table.setHorizontalHeaderLabels(['ID']);configure_table_headers(table,enable_sort=False)
            table.setSelectionBehavior(QAbstractItemView.SelectRows);table.setSelectionMode(QAbstractItemView.ExtendedSelection)
            table.setEditTriggers(QAbstractItemView.NoEditTriggers)
            table.horizontalHeader().setStretchLastSection(True)
            table.horizontalHeader().viewport().installEventFilter(self)
            table.horizontalHeader().viewport().setCursor(Qt.SizeAllCursor)
            table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
            layout.addWidget(table);self.connect_merge_table(table)
        self.refresh_source_table()
        if not self.source_table.rowCount():return
        self.source_popup.resize(200 if self.mini_kind=='range' else 175,160)
        position=edit.mapToGlobal(QPoint(0,edit.height()+2))
        screen=w.screen().availableGeometry()
        position.setX(max(screen.left(),min(position.x(),screen.right()-self.source_popup.width())))
        if position.y()+self.source_popup.height()>screen.bottom():
            position.setY(edit.mapToGlobal(QPoint(0,-self.source_popup.height()-2)).y())
        self.source_popup.move(position);self.source_popup.show()

    def refresh_source_table(self, *_args):
        if self.source_popup is None:return
        w=self.w;text=self.mini_edit.text().strip()
        if self.mini_kind=='range':
            try:ids=w.session.make_ranges(text) if text else []
            except ValueError:ids=[]
        else:
            ids=sorted(w.parse_id_text(text))
            if self.mini_kind=='ids':ids.extend(sorted(w.parse_manual_id_text(text)))
        if not ids:self.hide_source_table()
        table = self.source_table
        signature=self.mini_kind,ids
        if getattr(table,'source_ids',None)==signature:return
        selected = {safe_int(table.item(index.row(),0).data(Qt.UserRole),None) for index in table.selectionModel().selectedRows()}
        with QSignalBlocker(table):
            table.clearContents();table.setRowCount(len(ids));table.source_ids=signature
            table.setHorizontalHeaderLabels(['Range' if self.mini_kind=='range' else 'ID'])
            for row,tid in enumerate(ids):
                label=ranges_to_text([tid]) if self.mini_kind=='range' else display_track_id(tid) if isinstance(tid,int) else tid
                item=QTableWidgetItem(label);item.setData(Qt.UserRole,tid);table.setItem(row,0,item)
                if tid in selected:item.setSelected(True)
            table.verticalHeader().setFixedWidth(max(22,table.fontMetrics().horizontalAdvance(str(len(ids)))+10))

    def update_candidate_bands(self, *, refresh=True):
        self.merge_segments = []
        ranges_by_id = {}
        seen = set()
        for item,color in zip(self.merge_table.results,candidate_colors(self.merge_table.results)):
            tid = item['id']
            if item.get('duplicate'):
                ranges = [(item['start'],item['end'])]
            else:
                if tid not in ranges_by_id:ranges_by_id[tid] = self.w.session.track_summary(tid)['ranges']
                ranges = ranges_by_id[tid]
            for start,end in ranges:
                key = (tid,start,end)
                if key in seen:continue
                seen.add(key)
                self.merge_segments.append((start,end,color.getRgb()[:3],display_track_id(tid),self.w.id_rgb(tid)))
        self._candidate_band_revision = self.w.session.navigation_revision
        self.merge_fill_btn.setEnabled(bool(self.merge_segments))
        if refresh:self.w.update_slider_marks()

    def candidate_segments(self):
        if self.merge_dialog is None or not self.merge_dialog.isVisible() or not self.w.id_edit_page_active():return []
        if getattr(self,'_candidate_band_revision',None) != self.w.session.navigation_revision:
            self.update_candidate_bands(refresh=False)
        return self.merge_segments

    def record_anchor(self, which):
        w = self.w
        fields = w.swap_field_edits[which]
        rows = w.current_swap_selection_rows()
        selected = list(dict.fromkeys(int(row['track_id']) for row in rows))
        if not selected:selected = sorted(w.selected_track_ids or w.selected_or_field_ids())
        ids = sorted(w.parse_id_text(fields['ids'].text()))
        ids = selected if len(selected)>1 else sorted(set(ids+selected))
        anchor = dict(frame=int(w.current_frame),ids=ids,id_a=ids[0] if ids else None,id_b=ids[1] if len(ids)>1 else None)
        if rows and rows[0].get('_preview_key'):anchor['_preview_key'] = rows[0]['_preview_key']
        setattr(w,'swap_a' if which == 'begin' else 'swap_b',anchor)
        w.write_swap_anchor_fields(which,anchor)
        begin,end = (safe_int(w.swap_field_edits[key]['frame'].text(),None) for key in ('begin','end'))
        if begin is not None and end is not None and begin != end:
            current = w.current_ranges_quiet()
            if w.swap_mode_combo.currentText() == 'Exchange' or not any(a != b for a,b in current):
                with QSignalBlocker(w.all_frames_check):w.all_frames_check.setChecked(False)
                w.range_edit.setText(('{v0}-{v1}').format(v0=min(begin,end), v1=max(begin,end)))

    def inputs(self):
        w = self.w
        frames, identities = [],[]
        for which in ('begin','end'):
            fields = w.swap_field_edits[which]
            text=fields['frame'].text().strip()
            frame=int(text) if text.isdigit() else None
            if text and (frame is None or frame<1):
                raise ValueError('Set valid Begin and End anchor frames.')
            frames.append(frame);identities.append(sorted(w.parse_id_text(fields['ids'].text())))
        mode = w.swap_mode_combo.currentText()
        if not identities[0]:identities[0]=identities[1] or sorted(w.selected_or_field_ids())
        if not identities[1]:identities[1]=identities[0]
        if len(identities[0]) < 2 or identities[0] != identities[1]:
            raise ValueError('Begin and End need the same two or more IDs.')
        available=sorted({int(frame) for tid in identities[0] for frame in w.session.track_frames(tid,kept_only=False)})
        if not available:
            raise ValueError('No annotations for these IDs in the requested range.')
        first=available[0] if frames[0] is None else frames[0]
        last=available[-1] if frames[1] is None else frames[1]
        if None not in frames:first,last=sorted((first,last))
        first,last=max(first,available[0]),min(last,available[-1])
        from core.reviewer_core import actual_frame_ranges
        actual,_count=actual_frame_ranges([(first,last)],available) if first<=last else ([],0)
        if not actual:
            raise ValueError('No annotations for these IDs in the requested range.')
        frames=list(actual[0])
        if mode == 'Position' and frames[0] == frames[1]:
            raise ValueError('Position needs different Begin and End anchor frames.')
        if mode == 'Exchange' and len(identities[0]) != 2:
            raise ValueError('Exchange uses exactly two IDs; Position supports multiple IDs.')
        anchors = list(frames)
        for anchor in self.mid_anchors if mode == 'Position' else []:
            frame = safe_int(anchor['frame'],None)
            if frame is None or not min(frames)<frame<max(frames) or sorted(w.parse_id_text(anchor['ids'])) != identities[0]:
                raise ValueError('Intermediate anchors need a frame between Begin/End and the same confirmed IDs.')
            anchors.append(frame)
        ranges = [(min(frames),max(frames))]
        if mode == 'Position' and not w.all_frames_check.isChecked():
            current = w.current_ranges_quiet()
            if any(a != b for a,b in current):ranges = current
        if mode == 'Position' and not any(max(a,min(frames)+1) <= min(b,max(frames)-1) for a,b in ranges):
            raise ValueError('Range must overlap the frames strictly between Begin and End.')
        return mode,identities[0],sorted(set(anchors)),ranges

    def preview(self, enabled):
        if not enabled:self.invalidate();return
        w = self.w
        from ui.preview_editing import editor
        if editor(w) is not None:
            self.invalidate();w.statusBar().showMessage(tr('Load result before using Swap preview. Exchange can still edit its selected preview source.'),7000);return
        try:
            mode,ids,anchors,ranges = self.inputs()
        except ValueError as exc:
            self.invalidate();w.statusBar().showMessage(tr(str(exc)),7000);return
        self.plan = None
        w.swap_btn.setEnabled(False);w.swap_preview_btn.setText(tr('Preview…'))
        rows = w.session.working_df
        rows = rows[rows['track_id'].isin(ids) & rows['frame'].between(anchors[0],anchors[-1])].copy()
        rows = rows[bool_keep_mask(rows)]
        if '_review_keep' in rows:rows = rows[rows['_review_keep'].fillna(False).astype(bool)]
        self.preview_inputs = mode,ids,anchors,ranges
        self.preview_revision = w.session.navigation_revision
        def work(cancelled):
            if mode == 'Position':return position_identity_plan(rows,ids,anchors,ranges,cancelled)
            updates,preview = {},{}
            for frame,part in rows.groupby('frame',sort=False):
                if cancelled():raise InterruptedError('Preview cancelled.')
                preview[int(frame)] = [dict(r,_identity_status='Changed',_identity_result=ids[1] if int(r['track_id']) == ids[0] else ids[0]) for r in part.to_dict('records')]
                updates.update({str(r['_review_uid']):r['_identity_result'] for r in preview[int(frame)]})
            return dict(updates=updates,preview=preview,changed_frames=sorted(preview),uncertain={})
        def done(plan):
            if not w.swap_preview_btn.isChecked():return
            self.plan = plan;w.swap_preview_btn.setText(tr('Preview'));w.swap_btn.setEnabled(bool(plan['updates']))
            w.statusBar().showMessage(tr('{v0} preview: {v1} changed frame(s), {v2} uncertain frame(s), skipped.', v0=(mode), v1=(len(plan['changed_frames'])), v2=(len(plan['uncertain']))),10000)
            self.refresh_details();w.update_slider_marks();w.refresh_display()
        self.calculate(work,done)

    def apply_position(self):
        w = self.w
        if self.plan is None or not w.swap_preview_btn.isChecked():
            w.statusBar().showMessage(tr('Preview Position corrections before applying.'),5000);return
        try:unchanged = self.preview_inputs == self.inputs()
        except ValueError:unchanged = False
        if self.preview_revision != w.session.navigation_revision or not unchanged:
            self.invalidate();w.statusBar().showMessage(tr('Inputs changed; preview again.'),5000);return
        grouped = {}
        for uid,tid in self.plan['updates'].items():grouped.setdefault(tid,[]).append(uid)
        children = [dict(op='set_id',params=dict(new_id=tid,target_uids=uids,ranges=self.preview_inputs[3])) for tid,uids in grouped.items()]
        if not children:return
        command = EditCommand('batch_edit',dict(commands=children),note=f"Position: {len(self.plan['updates'])} result identities; {len(self.plan['uncertain'])} uncertain frame(s) skipped")
        if w.confirm_and_apply(command):self.invalidate()

    def frame_items(self, frame):
        if self.plan is None:return []
        from ui.preview_editing import editor
        if self.preview_revision != self.w.session.navigation_revision or editor(self.w) is not None:
            self.invalidate(refresh=False);return []
        w = self.w
        if w.command_mode_tabs.currentWidget() is not w.edit_tab_widget or w.edit_tabs.currentWidget() is not w.swap_tab_widget:return []
        return self.plan['preview'].get(int(frame),[])

    def bands(self):
        if self.plan is None or self.w.edit_tabs.currentWidget() is not self.w.swap_tab_widget:return []
        return [(contiguous_ranges(self.plan['changed_frames']),(255,140,40),10),
                (contiguous_ranges(self.plan['uncertain']),(190,80,220),20)]

    def paint(self, painter):
        w = self.w;items = self.frame_items(w.current_frame)
        painter.save()
        from ui.preview_editing import editor
        if (w.command_mode_tabs.currentWidget() is w.edit_tab_widget and editor(w) is None
                and w.canvas.overlay_marker_mode == 'box' and w.canvas.overlay_box_thickness > 0):
            key = w.merge_target_edit.text(),w.merge_source_edit.text()
            if getattr(self,'merge_highlight_key',None) != key:
                self.merge_highlight_key = key
                self.merge_target = safe_int(key[0],None)
                self.merge_sources = w.parse_id_text(key[1])
            painter.setBrush(Qt.NoBrush)
            ids = self.merge_sources | ({self.merge_target} if self.merge_target is not None else set())
            ids -= set(w.tracking_hidden_ids(w.current_frame))
            boxes = []
            if ids:
                rows = w.session.frame_rows(w.current_frame,drawable_only=True)
                if not rows.empty:boxes = rows[rows['track_id'].isin(ids)].to_dict('records')
            for box in boxes:
                color = QColor(40,120,255) if int(box['track_id']) == self.merge_target else QColor(40,210,80)
                painter.setPen(QPen(color,2*max(3,w.canvas.overlay_box_thickness+2)))
                points=[]
                for dx,dy in ((-1,-1),(1,-1),(1,1),(-1,1)):
                    x,y = w.canvas.source_to_display_float(float(box['x']+dx*box['w']/2),float(box['y']+dy*box['h']/2))
                    points.append(w.canvas.video_to_widget_float(x,y))
                painter.drawPolygon(QPolygonF(points))
        for item in items:
            uncertain = item['_identity_status'] == 'Uncertain'
            color = QColor(190,80,220) if uncertain else QColor(255,140,40)
            old = display_track_id(item['track_id'])
            text = f'{old} ?' if uncertain else f"{old} -> {display_track_id(item['_identity_result'])}"
            x,y = w.canvas.source_to_display_float(float(item['x']-item['w']/2),float(item['y']-item['h']/2))
            pos = w.canvas.video_to_widget_float(x,y)
            rect = painter.fontMetrics().boundingRect(text).adjusted(-3,-2,3,2)
            rect.moveBottomLeft(pos)
            painter.fillRect(rect,QColor(0,0,0,215));painter.setPen(QPen(color))
            painter.drawText(rect,Qt.AlignCenter,text)
        painter.restore()

    def show_details(self):
        if self.dialog is not None:self.dialog.show();self.dialog.raise_();return
        w = self.w;dialog = self.dialog = QDialog(w);dialog.setWindowTitle(tr('Position anchors and preview'))
        dialog.resize(600,370);layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(tr('Begin/End and intermediate frames must have correct identities. Uncertain frames are skipped.')))
        tabs = QTabWidget();layout.addWidget(tabs)
        page = QWidget();pl = QVBoxLayout(page)
        table = self.anchor_table = QTableWidget(0,2);table.setHorizontalHeaderLabels(['Frame','Confirmed IDs'])
        table.horizontalHeader().setStretchLastSection(True);pl.addWidget(table)
        row = QHBoxLayout();add = QPushButton(tr('Add current frame'));remove = QPushButton(tr('Remove'))
        row.addWidget(add);row.addWidget(remove);pl.addLayout(row);tabs.addTab(page,tr('Intermediate anchors'))
        def changed():
            self.mid_anchors = [dict(frame=table.item(i,0).text() if table.item(i,0) else '',ids=table.item(i,1).text() if table.item(i,1) else '') for i in range(table.rowCount())]
            w.operation_input_history.queue('swap')
            self.invalidate()
        def add_current():
            index = table.rowCount();table.insertRow(index)
            table.setItem(index,0,QTableWidgetItem(str(w.current_frame)))
            table.setItem(index,1,QTableWidgetItem(w.swap_field_edits['begin']['ids'].text()))
        add.clicked.connect(add_current)
        remove.pressed.connect(lambda:w.operation_input_history.capture('swap'))
        remove.clicked.connect(lambda:(table.removeRow(table.currentRow()),changed()) if table.currentRow()>=0 else None)
        table.itemChanged.connect(changed)
        table.cellDoubleClicked.connect(lambda row,_col:w.seek_frame(safe_int(table.item(row,0).text(),w.current_frame)))
        for anchor in list(self.mid_anchors):
            with QSignalBlocker(table):
                index=table.rowCount();table.insertRow(index)
                table.setItem(index,0,QTableWidgetItem(str(anchor['frame'])));table.setItem(index,1,QTableWidgetItem(anchor['ids']))
        self.result_table = QTableWidget(0,3);self.result_table.setHorizontalHeaderLabels(['Frame','Status','Reason'])
        self.result_table.horizontalHeader().setStretchLastSection(True);tabs.addTab(self.result_table,tr('Preview details'))
        self.result_table.cellDoubleClicked.connect(lambda row,_col:w.seek_frame(int(self.result_table.item(row,0).data(Qt.UserRole))))
        close = QDialogButtonBox(QDialogButtonBox.Close);close.rejected.connect(dialog.close);layout.addWidget(close)
        self.refresh_details();dialog.show()

    def refresh_details(self):
        if self.dialog is None:return
        table = self.result_table;table.setRowCount(0)
        if self.plan is None:return
        entries=[(a,b,'Changed','') for a,b in contiguous_ranges(self.plan['changed_frames'])]
        reasons={}
        for frame,reason in self.plan['uncertain'].items():reasons.setdefault(reason,[]).append(frame)
        for reason,frames in reasons.items():entries.extend((a,b,'Uncertain',reason) for a,b in contiguous_ranges(frames))
        for a,b,status,reason in sorted(entries):
            row = table.rowCount();table.insertRow(row)
            for col,text in enumerate((str(a) if a==b else f'{a}-{b}',status,reason)):
                item=QTableWidgetItem(text);item.setFlags(item.flags() & ~Qt.ItemIsEditable);table.setItem(row,col,item)
            table.item(row,0).setData(Qt.UserRole,a)

    def show_merge(self):
        w = self.w
        from ui.preview_editing import editor
        if editor(w) is not None:
            w.statusBar().showMessage(tr('Load result before finding Merge fragment candidates.'),6000);return
        if self.merge_dialog is not None:self.merge_dialog.close();self.merge_dialog.deleteLater()
        self.merge_segments=[]
        flags=Qt.Tool|Qt.WindowCloseButtonHint
        dialog=self.merge_dialog=CandidateDialog(w,flags);dialog.setWindowTitle(tr('Merge fragment candidates'))
        dialog.setAttribute(Qt.WA_ShowWithoutActivating);dialog.setFocusPolicy(Qt.NoFocus)
        layout=QVBoxLayout(dialog);controls=QHBoxLayout();controls.setSpacing(5)
        mode=self.merge_mode=QComboBox();mode.addItems(['Continuity','Duplicates'])
        mode_label=QLabel(tr('Mode:'));mode_label.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        direction=self.merge_direction=QComboBox();direction.addItem('Forward','forward');direction.addItem('Backward','backward')
        direction.setCurrentText('Backward' if w.reverse_play_check.isChecked() else 'Forward')
        def sync_direction(reverse):direction.setCurrentText('Backward' if reverse else 'Forward')
        w.reverse_play_check.toggled.connect(sync_direction)
        dialog.finished.connect(lambda _result:w.reverse_play_check.toggled.disconnect(sync_direction))
        gap=self.merge_gap=SimpleIntEdit();gap.setRange(0,10000);gap.setValue(5);gap.setPreferredWidth(55)
        distance=self.merge_distance=SimpleFloatEdit();distance.setRange(0,1000);distance.setDecimals(3)
        distance.setValue(.4);distance.setPreferredWidth(90)
        overlap=self.merge_overlap=SimpleIntEdit();overlap.setRange(0,1000);overlap.setValue(5);overlap.setPreferredWidth(55)
        search=self.merge_search_btn=QPushButton(tr('Search'))
        direction_label=QLabel(tr('Direction:'));direction_label.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        gap_label=QLabel(tr('Max gap frames:'));gap_label.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        overlap_label=QLabel(tr('Overlap frames:'));overlap_label.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        distance_label=QLabel(tr('Distance (× diagonals):'));distance_label.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        area_label=QLabel(tr('Area W/H (× diagonal):'));area_label.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        area_w=self.merge_area_w=SimpleFloatEdit();area_h=self.merge_area_h=SimpleFloatEdit()
        for control in (area_w,area_h):
            control.setRange(.001,1000);control.setDecimals(3);control.setValue(1.2);control.setPreferredWidth(75)
            set_help(control,help_message('operations.merge.candidates.area'))
        iou_label=self.merge_iou_enabled=QCheckBox(tr('IoU ≥'));iou_label.setChecked(True)
        iou=self.merge_iou=SimpleFloatEdit();iou.setRange(0,1);iou.setDecimals(2);iou.setValue(.3);iou.setPreferredWidth(65)
        offset_label=QLabel(tr('x/y offset:'));offset_label.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        dx=self.merge_dx=SimpleIntEdit();dy=self.merge_dy=SimpleIntEdit()
        for control in (dx,dy):control.setRange(-100000,100000);control.setValue(0);control.setPreferredWidth(45)
        controls.addWidget(mode_label);controls.addWidget(mode,2)
        controls.addWidget(direction_label);controls.addWidget(direction,2)
        controls.addWidget(gap_label);controls.addWidget(gap,1)
        controls.addWidget(overlap_label);controls.addWidget(overlap,1)
        controls.addWidget(distance_label);controls.addWidget(distance,2)
        controls.addWidget(area_label);controls.addWidget(area_w,1);controls.addWidget(area_h,1)
        controls.addWidget(iou_label);controls.addWidget(iou,1)
        controls.addWidget(offset_label);controls.addWidget(dx,1);controls.addWidget(dy,1)
        layout.addLayout(controls)
        search_row=QHBoxLayout()
        same_class=self.merge_same_class=QCheckBox(tr('Same class'));same_class.setChecked(True)
        status=self.merge_status=CandidateStatus()
        status.setText(tr('Select a box at the current frame, then Search. Space: play/pause · R: reverse.'))
        status.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred);status.setMinimumWidth(0)
        search_row.addWidget(search);search_row.addWidget(status,1);search_row.addWidget(same_class,0,Qt.AlignRight)
        layout.addLayout(search_row)
        table=self.merge_table=MergeCandidateTable(w.id_rgb);layout.addWidget(table)
        self.connect_merge_table(table)
        for widget,key in ((direction,'direction'),(gap,'gap'),(distance,'distance'),(overlap,'allow_overlap')):
            set_help(widget,help_message('operations.merge.candidates.'+key))
        set_help(iou_label,help_message('operations.merge.candidates.iou'))
        set_help(dx,help_message('operations.merge.candidates.offset_x'));set_help(dy,help_message('operations.merge.candidates.offset_y'))
        note=QLabel(tr('Fills IDs only. At a branch, remove the other alternatives, then Continue. Merge still checks overlaps.'))
        note.setWordWrap(True);layout.addWidget(note)
        bottom=QHBoxLayout();use=self.merge_use_btn=QPushButton(tr('Use'));unuse=self.merge_unuse_btn=QPushButton(tr('Unuse'))
        remove=self.merge_remove_btn=QPushButton(tr('Remove'))
        select_rows=self.merge_select_rows_btn=QPushButton(tr('All rows'))
        set_help(select_rows,help_message('operations.merge.candidates.select_rows'))
        select_all=self.merge_select_all=QCheckBox(tr('Select all candidates'))
        resume=self.merge_continue_btn=QPushButton(tr('Continue'))
        matched_frames=self.merge_matched_frames_btn=QPushButton(tr('Use matched frames'))
        fill=self.merge_fill_btn=QPushButton(tr('Fill candidates'));close=QPushButton(tr('Close'))
        bottom.addWidget(use);bottom.addWidget(unuse);bottom.addWidget(remove);bottom.addWidget(select_rows);bottom.addWidget(select_all)
        bottom.addStretch();bottom.addWidget(resume);bottom.addWidget(matched_frames);bottom.addWidget(fill);bottom.addWidget(close);layout.addLayout(bottom)
        self.merge_busy=False;self.merge_batch=0
        candidate_ids=set()

        def sync_selection_check():
            with QSignalBlocker(select_all):select_all.setChecked(bool(candidate_ids) and candidate_ids<=w.selected_track_ids)

        def update_controls():
            selected=bool(table.selected_keys())
            use.setEnabled(selected and not self.merge_busy);unuse.setEnabled(selected and not self.merge_busy)
            remove.setEnabled(selected and not self.merge_busy);table.setEnabled(not self.merge_busy)
            duplicates=mode.currentText()=='Duplicates'
            search.setEnabled(not self.merge_busy);resume.setEnabled(any(not item.get('duplicate') and not item.get('reference') for item in table.results) and not self.merge_busy and not duplicates)
            fill.setEnabled(bool(table.checked_ids()) and not self.merge_busy)
            keys=table.selected_keys() or table.checked_keys()
            matched_frames.setEnabled(duplicates and any(item.get('duplicate') and not item.get('reference') and candidate_key(item) in keys for item in table.results) and not self.merge_busy)
            select_rows.setEnabled(bool(table.results) and not self.merge_busy)
            mode.setEnabled(not self.merge_busy)
            sync_selection_check()
            select_all.setEnabled(bool(candidate_ids) and not self.merge_busy)

        def changed():
            candidate_ids.clear();candidate_ids.update(item['id'] for item in table.results)
            self.update_candidate_bands();update_controls()

        def select_candidates(checked):
            ids={item['id'] for item in table.results}
            selected=ids if checked else (set(w.selected_track_ids)-ids)
            with QSignalBlocker(table):table.clearSelection()
            w.apply_ids_selection(table,selected)
            update_controls()

        def run(append=False):
            seed=None;checked=table.checked_keys();existing=list(table.results)
            duplicates=mode.currentText()=='Duplicates'
            if append and existing:
                continuity=[item for item in existing if not item.get('duplicate') and not item.get('reference')]
                if not continuity:return
                latest=max(item.get('batch',1) for item in continuity)
                branches=[item for item in continuity if item.get('batch',1)==latest and item.get('branch')]
                if len(branches)>1:
                    status.setText(tr('Choose one branch: remove the other red alternatives before Continue.'));return
                candidates=branches or [item for item in continuity if item.get('batch',1)==latest]
                record=(max(candidates,key=lambda item:item['end']) if direction.currentData()=='forward'
                        else min(candidates,key=lambda item:item['start']))
                frame=record['end'] if direction.currentData()=='forward' else record['start']
                rows=w.session.frame_rows(frame,drawable_only=True)
                rows=rows[rows['track_id'].eq(record['id'])]
                if not rows.empty:seed=rows.iloc[0].to_dict()
                if seed is None:
                    status.setText(tr('The continuation box is unavailable. Select a current box and Search again.'));return
                # Keeping one alternative is an explicit branch choice.
                if branches:
                    checked.add(candidate_key(record))
                    existing=[dict(item,branch=False) if candidate_key(item)==candidate_key(record) else item for item in existing]
            else:
                row=w.current_active_row()
                if row is None or safe_int(row.get('frame'),None)!=w.current_frame:
                    status.setText(tr('Select a box at the current frame before searching. Target does not set the search position.'));return
                seed=row.to_dict()
            self.merge_batch+=1;batch=self.merge_batch
            self.merge_busy=True;update_controls();search.setText(tr('Searching…'))
            frame=int(seed['frame']);way=direction.currentData()
            status.setText(tr('Searching… ID {v0} · frame {v1} · {v2} · batch {v3}', v0=(display_track_id(seed["track_id"])), v1=(frame), v2=(direction.currentText()), v3=(batch)))
            data=w.session.working_df
            columns=[name for name in ('frame','track_id','x','y','w','h','class','analysis_keep','_review_keep') if name in data]
            snapshot=data[columns].copy()
            frames,multiplier,allow=gap.value(),distance.value(),overlap.value()
            search_ranges=w.current_ranges_quiet(default_all=False) if duplicates else []

            def done(found):
                if self.merge_dialog is not dialog or not dialog.isVisible():return
                self.merge_busy=False;search.setText(tr('Search'))
                keys={candidate_key(item) for item in existing};added=[]
                for item in found:
                    if candidate_key(item) in keys:continue
                    item=dict(item,batch=batch);added.append(item);keys.add(candidate_key(item))
                    if not item.get('branch') and (item.get('reference') or not item.get('duplicate')):checked.add(candidate_key(item))
                table.set_candidates(existing+added,checked=checked,selected=table.selected_keys())
                table.follow_frame(w.current_frame);changed()
                branch_count=sum(bool(item.get('branch')) for item in added)
                other_added=sum(not item.get('reference') for item in added)
                message=(f'Found {other_added} candidate(s); {len(table.results)} total (including reference).' if other_added
                         else f'No other candidates found; reference shown. {len(table.results)} total.' if added
                         else f'No new candidates found; {len(table.results)} total.' if existing else 'No candidates found.')
                if branch_count:message+=f' Stopped at {branch_count} alternatives (red); Use is off until you choose.'
                message+=f' Batch {batch}.'
                status.setText(tr(message));w.statusBar().showMessage(tr(message),7000)

            if duplicates:
                minimum_iou=iou.value() if iou_label.isChecked() else None
                offset=(dx.value(),dy.value());limit_class=same_class.isChecked()
                area=(area_w.value(),area_h.value())
                status.setText(tr('Searching… duplicates of ID {v0} · Range {v1}', v0=(display_track_id(seed["track_id"])), v1=(ranges_to_text(search_ranges))))
                def work(cancelled):
                    found=duplicate_box_candidates(snapshot,seed,ranges=search_ranges,area=area,direction=way,
                        min_iou=minimum_iou,offset=offset,same_class=limit_class,cancelled=cancelled)
                    return found if append else reference_fragment_candidates(snapshot,seed,direction=way,ranges=search_ranges)+found
            else:
                def work(cancelled):
                    found=merge_fragment_candidates(snapshot,seed,direction=way,max_gap=frames,
                        distance=multiplier,overlap=allow,cancelled=cancelled)
                    return found if append else reference_fragment_candidates(snapshot,seed,direction=way,continuous=True)+found
            self.calculate(work,done)

        def fill_sources():
            ids=w.parse_id_text(w.merge_source_edit.text())|table.checked_ids()
            ids.discard(safe_int(w.merge_target_edit.text(),None))
            w.merge_source_edit.setText(', '.join(display_track_id(tid) for tid in sorted(ids)));w.update_slider_marks()

        def adopt_matched_frames():
            keys=table.selected_keys() or table.checked_keys()
            chosen=[item for item in table.results if candidate_key(item) in keys and item.get('duplicate') and not item.get('reference')]
            if not chosen:return
            roots={item['from_id'] for item in chosen}
            if len(roots)!=1:
                status.setText(tr('Select duplicate candidates of one reference ID before using matched frames.'));return
            root=roots.pop()
            source_ranges={};uids=set();frames=set()
            for item in chosen:
                source_ranges.setdefault(item['id'],[]).append((item['start'],item['end']))
                index=w.session.affected_index(EditCommand('delete',dict(track_id=item['id'],ranges=[(item['start'],item['end'])])))
                uids.update(w.session.working_df.loc[index,'_review_uid'].astype(str))
                frames.update(range(item['start'],item['end']+1))
            w.apply_ids_selection(table,set(source_ranges))
            with QSignalBlocker(w.all_frames_check):w.all_frames_check.setChecked(False)
            with QSignalBlocker(w.all_ids_check):w.all_ids_check.setChecked(False)
            ranges=contiguous_ranges(frames);w.range_edit.setText(ranges_to_text(ranges));w.range_text_edited()
            w.merge_target_edit.setText(str(root))
            w.merge_source_edit.setText(', '.join(display_track_id(tid) for tid in sorted(source_ranges)))
            w.id_interpolate_between_check.setChecked(False)
            w._local_box_selection=dict(revision=w.session.navigation_revision,ids=set(source_ranges),
                text=w.range_edit.text(),ranges=ranges,uids=uids,merge_target=root,merge_ranges=source_ranges)
            w.update_slider_marks()
            status.setText(tr('Matched frames selected for Delete / Merge. Source ranges stay separate; interpolation is off. Review before applying.'))

        def mode_changed():
            duplicates=mode.currentText()=='Duplicates'
            for widget in (gap,gap_label,overlap,overlap_label):widget.setVisible(not duplicates)
            for widget in (distance_label,distance):widget.setVisible(not duplicates)
            for widget in (area_label,area_w,area_h):widget.setVisible(duplicates)
            for widget in (iou_label,iou,offset_label,dx,dy,same_class,matched_frames):widget.setVisible(duplicates)
            iou.setEnabled(iou_label.isChecked());resume.setVisible(not duplicates)
            table.setColumnHidden(6,not duplicates and not any(item.get('duplicate') for item in table.results))
            note.setText(tr('Searches from the current frame in Direction, within Range / All frames. Reference rows are excluded from matched-frame cleanup.' if duplicates else
                         'Fills IDs only. At a branch, remove the other alternatives, then Continue. Merge still checks overlaps.'))
            changed()

        self.merge_update_controls=update_controls
        mode.currentTextChanged.connect(mode_changed);matched_frames.clicked.connect(adopt_matched_frames)
        iou_label.toggled.connect(iou.setEnabled)
        use.clicked.connect(lambda:table.set_selected_use(True));unuse.clicked.connect(lambda:table.set_selected_use(False))
        remove.clicked.connect(table.remove_selected);select_rows.clicked.connect(table.selectAll);select_all.toggled.connect(select_candidates)
        fill.clicked.connect(fill_sources);search.clicked.connect(lambda:run(False));resume.clicked.connect(lambda:run(True))
        close.clicked.connect(dialog.close);table.draftsChanged.connect(changed)
        table.itemChanged.connect(lambda _item:update_controls());table.itemSelectionChanged.connect(update_controls)
        follow=QTimer(dialog);follow.setInterval(80)
        def follow_frame():
            if dialog.isVisible():table.follow_frame(w.current_frame);sync_selection_check()
        follow.timeout.connect(follow_frame)
        dialog.finished.connect(follow.stop);follow.start()
        dialog.finished.connect(lambda _result:self.stop.set())
        dialog.finished.connect(lambda _result:w.update_slider_marks())
        for widget in dialog.findChildren(QWidget):
            widget.setFocusPolicy(Qt.StrongFocus if isinstance(widget,QtLineEdit) else Qt.NoFocus)
            if isinstance(widget,_I18nNativeQPushButton):
                widget.setAutoDefault(False);widget.clicked.connect(dialog.focus_playback)
            elif isinstance(widget,QComboBox):widget.activated.connect(dialog.focus_playback)
            elif isinstance(widget,_I18nNativeQCheckBox):widget.clicked.connect(dialog.focus_playback)
        mode_changed();update_controls()
        # The controls determine the width, rather than the table's default size hint.
        width=max(controls.sizeHint().width(),bottom.sizeHint().width())+layout.contentsMargins().left()+layout.contentsMargins().right()
        dialog.resize(width,390)
        w.focus_playback();dialog.show()
