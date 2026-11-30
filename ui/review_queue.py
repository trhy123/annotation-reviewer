"""Review queue dock and navigation through the normal document loaders."""
from app.i18n import tr, TranslatedText, bind_text, bind_item_text
from pathlib import Path
import csv

from core.boutlist_fields import annotation_file_columns
import os
import tempfile
from PySide6.QtCore import Qt, QTimer, QSignalBlocker
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QDockWidget, QWidget, QVBoxLayout, QHBoxLayout, QMessageBox, QSizePolicy, QTableWidgetItem, QAbstractItemView, QScrollArea, QSplitter, QStyle
from ui.tables import PreserveForegroundDelegate
from ui.widgets import QPushButton, QLabel
from ui.widgets import QTableWidget
from core.review_queue import read_queue, target_ids, STATUS_TEXT, PHASE_TEXT

DEFAULT_QUEUE_WIDTH = 250


def open_documents(window, annotation=None, video=None, *, manual_track=None, raw_cache=None, refresh=True):
    """Explicit file pairs bypass Boutlist lookup and preserve normal load/save prompts."""
    if not any(value is not None for value in (annotation,video,manual_track,raw_cache)):
        raise ValueError('Specify an annotation, video, manual track or raw cache file.')
    path=Path(annotation).expanduser().resolve() if annotation is not None else None
    video=Path(video).expanduser().resolve() if video else None
    manual_track=Path(manual_track).expanduser().resolve() if manual_track else None
    raw_cache=Path(raw_cache).expanduser().resolve() if raw_cache else None
    for file in (path,video,manual_track,raw_cache):
        if file is not None and not file.is_file():raise FileNotFoundError(file)
    if window.playback_is_running():window.toggle_play()
    if path is None and video is not None:
        if not window.confirm_save_if_dirty('opening another video'):return False
        window.load_video(video,refresh=refresh,replace_bout=True)
        if window.session.video_path is None or Path(window.session.video_path).resolve()!=video:
            raise RuntimeError('Video loading did not complete; location was not changed.')
    current=window.session.annotation_path
    if path is not None and (current is None or Path(current).resolve()!=path):
        if not window.confirm_save_if_dirty('opening another annotation file'):return False
        window.load_annotation(path,metadata_override={},preserve_manual=False,auto_open_video=False)
        if window.session.annotation_path is None or Path(window.session.annotation_path).resolve()!=path:
            raise RuntimeError('Annotation loading did not complete; location was not changed.')
        if not video:window.auto_open_annotation_video(path,{})
    elif path is not None and not window.finish_tracking():return False
    if video and (window.session.video_path is None or Path(window.session.video_path).resolve()!=video):
        window.load_video(video,refresh=refresh,auto_open_csv=path is None)
        if window.session.video_path is None or Path(window.session.video_path).resolve()!=video:
            raise RuntimeError('Video loading did not complete; location was not changed.')
    if raw_cache is not None and raw_cache != window.inference_ui.raw_cache:
        if window.inference_ui.mount_cache(raw_cache) is False:return False
    if manual_track is not None and manual_track != window.manual_track_path:
        window.open_manual_track_with_metadata_dialog(manual_track)
    return True


def resolve_target(row, boutlist=None, table=None):
    """Validate the source before opening it or committing a review."""
    source = Path(row['annotation_file']).resolve() if row.get('annotation_file') else None
    video = row.get('origin_video_file')
    index, snapshot = None, None
    if boutlist is not None:
        from app.config import resolve_boutlist_path
        from core.reviewer_core import bout_identifier

        bout_id = bout_identifier(row)
        if bout_id:
            matches = [index for index, entry in table.iterrows() if bout_identifier(entry) == bout_id]
        else:
            matches = [index for index, entry in table.iterrows()
                       if source and resolve_boutlist_path(entry.get('annotation_file'), boutlist) == source]
        if len(matches) != 1:
            raise ValueError(f"Review target {bout_id or source} matches {len(matches)} rows in {boutlist}.")
        index = int(matches[0])
        snapshot = table.loc[index].to_dict()
        expected = resolve_boutlist_path(snapshot.get('annotation_file'), boutlist)
        if source is not None and source != expected:
            raise ValueError(f"Annotation file mismatch for {bout_id or source}.\nQueue: {source}\nBoutlist: {expected}")
        source = expected
        video = resolve_boutlist_path(snapshot.get('origin_video_file'), boutlist) or video
    if source is None or not source.is_file():
        raise ValueError(f"Review annotation file is missing: {source or row.get('bout_id')}")
    return source, video, index, snapshot


def validate_active_review(window):
    """Recheck the currently opened file against the latest Boutlist."""
    target = getattr(window.session, 'review_queue_target', None)
    if target is None:
        return None
    row, boutlist = target
    try:
        table = window.read_mapped_boutlist(boutlist) if boutlist is not None else None
        source, _, _, _ = resolve_target(row, boutlist, table)
        if window.session.annotation_path is None or Path(window.session.annotation_path).resolve() != source:
            raise ValueError('The open annotation file no longer matches the review target.')
    except (OSError, ValueError) as exc:
        dock = getattr(window, 'external_review_queue', None)
        if dock is not None and dock.has_open_target():
            dock.disable_row(dock.index, str(exc))
        raise
    return source


def navigate_target(window, row, boutlist=None, *, resolved=None):
    """Load through Reviewer, then select the target IDs and its exact review range."""
    path = Path(boutlist).resolve() if boutlist else None
    if resolved is None:
        table = window.read_mapped_boutlist(path) if path is not None else None
        resolved = resolve_target(row, path, table)
    source, video, index, snapshot = resolved
    if not open_documents(window,source,video,
            manual_track=row.get('manual_track_file'),raw_cache=row.get('raw_cache'),refresh=False):return False
    if path is not None and (getattr(window, 'selected_boutlist_path', None) != path
            or getattr(window, 'selected_boutlist_row_index', None) != index
            or not hasattr(window.session, 'review_queue_saved_points')):
        window.session.review_queue_saved_points = {
            **window.current_marker_boutlist_fields(), **window.current_manual_boutlist_fields(),
        }
    window.session.review_queue_target = (dict(row), path)
    if path is not None:
        window.session.boutlist_path = path
    window.selected_boutlist_path = path
    window.selected_boutlist_row_index = index
    window.selected_boutlist_row_snapshot = snapshot
    window._bout_is_open = path is not None
    window._last_bout_selection = (path, index, snapshot)
    if window.boutlist_dialog is not None:
        window.boutlist_dialog.center_open_bout()
    window.update_file_panel()
    limit=max(1,window.session.total_frames,window.session.max_frame)
    frame=max(1,min(int(row['start_frame']),limit))
    end=max(frame,min(int(row['end_frame']),limit))
    ids=[tid for tid in target_ids(row) if tid in window.all_track_ids()]
    window.release_binding_table_field_source();window.release_id_input_user_ownership()
    window._local_box_selection=None
    with QSignalBlocker(window.all_ids_check):window.all_ids_check.setChecked(False)
    with QSignalBlocker(window.all_frames_check):window.all_frames_check.setChecked(False)
    window.selected_track_ids=set(ids);window.active_track_id=ids[0] if ids else None
    window.selected_uids=window.selected_uids_for_frame(frame)
    selected=window.session.frame_rows(frame,drawable_only=False)
    selected=selected[selected.track_id.eq(window.active_track_id)] if len(selected) else selected
    window.active_uid=str(selected.iloc[0]['_review_uid']) if len(selected) else None
    window.selected_manual_whole_track_names=set();window.selected_manual_keys=set()
    window.active_manual_track_name=None;window.active_manual_frame=None
    window.selection_indicator_prefer_manual=False;window.hive_selected=False
    window.set_selection_id_edit_text(force=True)
    window.range_edit.setText(str(frame) if frame==end else f'{frame}-{end}')
    window.range_text_edited()
    window.request_selection_indicator(frame);window.seek_frame(frame)
    window.update_slider_marks()
    return True


class ReviewQueueDelegate(PreserveForegroundDelegate):
    def __init__(self, dock):
        super().__init__(dock.table)
        self.dock = dock

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        dock = self.dock
        if index.row() == dock.index and dock.index not in dock.errors and dock.has_open_target():
            option.state &= ~QStyle.StateFlag.State_Selected
            option.backgroundBrush = QBrush(QColor(255, 230, 0, 48))


class ReviewQueue(QDockWidget):
    def __init__(self,window,path,index=0,*,target=None,boutlist=None):
        super().__init__(tr('Review queue'),window)
        bind_text(self,'windowTitle',tr('Review queue'),'setWindowTitle','windowTitle')
        self.setObjectName('externalReviewQueue');self.host=window;self.path=Path(path).resolve() if path is not None else None
        self.rows=read_queue(self.path) if self.path is not None else [target]
        self.boutlist=Path(boutlist).resolve() if boutlist else None
        self.index=max(0,min(index,len(self.rows)-1));self.busy=False
        self.errors = {}
        self.loaded_target = None
        self.setMinimumWidth(180)
        widget=QWidget();layout=QVBoxLayout(widget);layout.setContentsMargins(6,6,6,6);layout.setSpacing(4)
        self.table=QTableWidget(len(self.rows),9)
        self.table.setHorizontalHeaderLabels(['Bout ID','Frames','Kind','Reason','Status','Phase','IDs','Annotation file','Video file'])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False);self.table.setMinimumSize(0,90)
        self.table.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Expanding)
        for i,row in enumerate(self.rows):
            values=[row.get('trial_id') or row.get('bout_id',''),f"{row['start_frame']}–{row['end_frame']}",
                row.get('kind',''),row.get('reason',''),tr(STATUS_TEXT.get(row.get('status'),row.get('status','pending')),context='Review'),
                tr(PHASE_TEXT.get(row.get('phase'),row.get('phase',''))),', '.join(map(str,target_ids(row))),
                row.get('annotation_file',''),row.get('origin_video_file','')]
            for j,value in enumerate(values):
                item=QTableWidgetItem(str(value));item.setToolTip(str(value));self.table.setItem(i,j,item)
                if isinstance(value, TranslatedText):
                    bind_item_text(item,'text',value)
                    bind_item_text(item,'toolTip',value,'setToolTip','toolTip')
        for j,width in enumerate([125,95,110,260,75,65,90,300,300]):self.table.setColumnWidth(j,width)
        table = window.read_mapped_boutlist(self.boutlist) if self.boutlist is not None else None
        for i, row in enumerate(self.rows):
            try:
                resolve_target(row, self.boutlist, table)
            except (OSError, ValueError) as exc:
                self.disable_row(i, str(exc))
        self.table.setItemDelegate(ReviewQueueDelegate(self))
        self.table.cellDoubleClicked.connect(lambda row, _column: self.go(row) if row not in self.errors else None)
        self.label=QLabel();self.label.setWordWrap(True)
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.label.setAlignment(Qt.AlignmentFlag.AlignTop)
        info=QScrollArea();info.setWidgetResizable(True);info.setWidget(self.label);info.setMinimumSize(0,80)
        self.content_splitter=QSplitter(Qt.Orientation.Vertical)
        self.content_splitter.addWidget(self.table);self.content_splitter.addWidget(info)
        self.content_splitter.setSizes([320,180]);layout.addWidget(self.content_splitter,1)
        controls=QHBoxLayout();layout.addLayout(controls)
        controls.setSpacing(3)
        for text,callback in [('Prev',lambda:self.go(self.index-1)),('Start',lambda:self.go(self.index)),('End',self.seek_end),('Next',lambda:self.go(self.index+1))]:
            button=QPushButton(tr(text));button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setMinimumWidth(button.fontMetrics().horizontalAdvance(button.text())+14)
            button.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
            button.clicked.connect(callback);controls.addWidget(button)
        decisions=QHBoxLayout();layout.addLayout(decisions)
        decisions.setSpacing(3)
        for text,status in [('Normal','normal'),('Fixed','corrected'),('Pending','pending')]:
            button=QPushButton(tr(text,context='Review'));button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setMinimumWidth(button.fontMetrics().horizontalAdvance(button.text())+14)
            button.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda checked=False,s=status:self.mark(s));decisions.addWidget(button)
        self.setWidget(widget);window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea,self)
        window.resizeDocks([self],[DEFAULT_QUEUE_WIDTH],Qt.Orientation.Horizontal)
        self.initial_jump=QTimer(self);self.initial_jump.setSingleShot(True)
        self.initial_jump.timeout.connect(lambda:self.go(self.index));self.initial_jump.start(0)

    def has_open_target(self):
        return (self.loaded_target is not None
                and getattr(self.host.session, 'review_queue_target', None) is self.loaded_target)

    def select_current_row(self):
        blocked=self.table.blockSignals(True)
        if self.rows:
            self.table.setCurrentCell(self.index,0);self.table.selectRow(self.index)
        self.table.blockSignals(blocked)

    def disable_row(self, index, error):
        self.errors[index] = error
        for column in range(self.table.columnCount()):
            item = self.table.item(index, column)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
            item.setToolTip(error)
        status = self.table.item(index, 4)
        text = tr('Skipped')
        status.setText(text)
        bind_item_text(status, 'text', text)
        self.table.viewport().update()

    def seek_end(self):
        if self.rows and not self.busy and self.index not in self.errors and self.has_open_target():
            self.host.seek_frame(min(int(self.rows[self.index]['end_frame']),
                max(self.host.session.total_frames,self.host.session.max_frame)))

    def mark(self,status):
        if (not self.rows or self.busy or self.host.annotation_commit_busy()
                or self.index in self.errors or not self.has_open_target()):
            return
        try:
            validate_active_review(self.host)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self.host, tr('Cannot save review status'), tr(str(exc)))
            return
        if status=='corrected' and self.host.session.dirty:
            self.label.setText(tr('Save annotations in Reviewer before marking this item Fixed.'));return
        rows=[dict(row) for row in self.rows];rows[self.index]['status']=status
        if self.path is not None:
            temp=None
            try:
                with self.path.open(encoding='utf-8-sig', newline='') as source:
                    original_fields = csv.DictReader(source).fieldnames or []
                path_fields = annotation_file_columns(original_fields)
                fields = list(dict.fromkeys(original_fields + [key for row in rows for key in row]))
                if path_fields and 'annotation_file' not in path_fields:
                    fields = [key for key in fields if key != 'annotation_file']
                output_rows = ({**row, **dict.fromkeys(path_fields, row.get('annotation_file', ''))} for row in rows)
                with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8-sig',newline='',dir=self.path.parent,
                        prefix=self.path.name+'.',suffix='.tmp',delete=False) as stream:
                    temp=Path(stream.name)
                    writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerows(output_rows)
                os.replace(temp,self.path)
            except OSError as exc:
                QMessageBox.warning(self.host,tr('Cannot save review status'),tr(str(exc)));return
            finally:
                if temp is not None:temp.unlink(missing_ok=True)
        self.rows=rows
        self.table.item(self.index,4).setText(tr(STATUS_TEXT.get(status,status),context='Review'))
        self.table.item(self.index,4).setToolTip(tr(STATUS_TEXT.get(status,status),context='Review'))
        item = self.table.item(self.index,4)
        text = tr(STATUS_TEXT.get(status,status),context='Review')
        bind_item_text(item,'text',text)
        bind_item_text(item,'toolTip',text,'setToolTip','toolTip')
        self.update_details()
        self.select_current_row()

    def update_details(self):
        row = self.rows[self.index]
        ids = sorted(self.host.selected_track_ids)
        self.label.setText(tr('{v0}/{v1}  {v2}  {v3}\nFrames {v4}–{v5}\nIDs: {v6}\n{v7}\n{v8}\nStatus: {v9}', v0=(self.index+1), v1=(len(self.rows)), v2=(row.get('trial_id') or row.get('bout_id','')), v3=tr(PHASE_TEXT.get(row.get('phase'),row.get('phase',''))), v4=(row['start_frame']), v5=(row['end_frame']), v6=(', '.join(map(str,ids)) or tr('none')), v7=(row.get('kind','')), v8=(row.get('reason','')), v9=tr(STATUS_TEXT.get(row.get('status'),row.get('status','pending')),context='Review')) + tr('\nSession only; no queue CSV.' if self.path is None else ''))
        if self.errors:
            self.label.setText(self.label.text() + '\n\n' + tr('Skipped review rows: {v0}', v0=len(self.errors)))

    def go(self,index):
        if self.busy:return
        if self.host.annotation_commit_busy() or getattr(self.host, 'annotation_save_thread', None) is not None:
            if self.loaded_target is None:
                self.initial_jump.start(150)
            self.select_current_row()
            return
        self.initial_jump.stop()
        if not self.rows:self.label.setText(tr('No review items.'));return
        if len(self.errors) == len(self.rows):
            self.label.setText('\n\n'.join(dict.fromkeys(self.errors.values())))
            return
        direction = -1 if index < self.index else 1
        index = max(0, min(index, len(self.rows)-1))
        if index in self.errors:
            choices = range(index, -1, -1) if direction < 0 else range(index, len(self.rows))
            index = next((i for i in choices if i not in self.errors), self.index)
            if index in self.errors:
                index = next(i for i in range(len(self.rows)) if i not in self.errors)
        row=self.rows[index];window=self.host
        self.busy=True
        try:
            try:
                table = window.read_mapped_boutlist(self.boutlist) if self.boutlist is not None else None
                resolved = resolve_target(row, self.boutlist, table)
            except (OSError, ValueError) as exc:
                self.disable_row(index, str(exc))
                raise
            if not navigate_target(window,row,self.boutlist,resolved=resolved):return
            self.index=index
            self.loaded_target=window.session.review_queue_target
            self.update_details()
        except Exception as exc:
            QMessageBox.warning(window,tr('Review navigation failed'),tr(str(exc)))
        finally:
            self.busy=False
            self.select_current_row()
            self.table.viewport().update()


def open_review_queue(window,path,index=0,*,target=None,boutlist=None):
    """Public API: attach a queue to an existing MainWindow and navigate to index."""
    # Read first so an invalid replacement does not close a working queue.
    if path is not None:read_queue(path)
    elif target is None:raise ValueError('Specify a review queue or a review target.')
    previous=getattr(window,'external_review_queue',None)
    if previous is not None:
        previous.initial_jump.stop()
        window.removeDockWidget(previous);previous.deleteLater()
    window.external_review_queue=ReviewQueue(window,path,index,target=target,boutlist=boutlist)
    return window.external_review_queue
