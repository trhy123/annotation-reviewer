from __future__ import annotations
from app.i18n import tr
from PySide6.QtWidgets import QInputDialog
from core.reviewer_core import EditCommand
from ui.browse_history import browse_selection
from PySide6.QtWidgets import QSplitter, QTextEdit, QAbstractScrollArea, QHeaderView, QVBoxLayout, QHBoxLayout, QWidget, QLabel, QPushButton, QSizePolicy, QStackedLayout
from ui.widgets import QTableWidget
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from ui.widgets import QTableWidget
from PySide6.QtWidgets import QTableWidgetItem
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import display_track_id
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_int
from typing import Any
from typing import Iterable
import pandas as pd
import numpy as np
import re
from itertools import islice
from ui.tables import table_column_is_fileish, value_looks_fileish, configure_table_headers, apply_configured_table_sort
from core.annotation_filter import interpolation_mask
from ui.help_text import help_message


class DataIdsMixin:
    def coordinate_range_text(self, values) -> str:
        values = np.asarray(values, dtype=float)
        values = values[np.isfinite(values)]
        return f'{values.min():g}, {values.max():g}' if len(values) else ''

    def compact_values_text(self, values: Iterable[Any], *, numeric_ranges: bool = False) -> str:
        clean = {str(value).strip() for value in values if not pd.isna(value)}
        clean = {text for text in clean if text and text.lower() not in {"nan", "none"}}
        if numeric_ranges:
            nums: set[int] = set()
            extra: set[str] = set()
            for text in clean:
                number = safe_int(text, None)
                if number is not None:
                    nums.add(int(number))
                else:
                    extra.add(text)
            if nums:
                numeric_text = ranges_to_text(contiguous_ranges(nums))
                return ", ".join(part for part in [numeric_text, ", ".join(sorted(extra))] if part)
        return ", ".join(sorted(clean, key=lambda x: (safe_int(x, 10**12), x)))

    def ids_class_bucket(self, class_text: str) -> str:
        parts = {part.strip().casefold() for part in re.split(r"[,;]+", str(class_text or "")) if part.strip()}
        for bucket, names in self.id_class_groups:
            if parts and parts <= {name.casefold() for name in names}:
                return bucket
        return "other"

    def populate_ids_section(self, table: QTableWidget, rows: list[dict[str, Any]], columns: list[str]) -> list[int]:
        table.setRowCount(len(rows))
        table.setColumnCount(len(columns))
        table.setHorizontalHeaderLabels(columns)
        for column, name in enumerate(columns):
            if name in ('x', 'y'):
                table.horizontalHeaderItem(column).setToolTip(help_message('ids.coordinate_range', axis=name))
            elif name == 'Label':
                table.horizontalHeaderItem(column).setToolTip(tr('Double-click a label to edit it.'))
        configure_table_headers(table)
        fileish = [table_column_is_fileish(col) for col in columns]
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        table._ids_items_by_track = {}
        for r, row in enumerate(rows):
            tid = safe_int(row.get("_track_id"), None)
            for c, col in enumerate(columns):
                item = QTableWidgetItem()
                if col in ('Frames', 'Interpolated frames'):
                    item.setData(Qt.ItemDataRole.DisplayRole, int(row.get(col, 0)))
                elif col == 'Label':
                    label = self.session.working_track_labels.get(tid, '')
                    item.setText(label.replace('\n', r'\n'))
                    item.setToolTip(label.replace(r'\n', '\n'))
                else:
                    item.setText(str(row.get(col,'')))
                if tid is not None:
                    item.setData(Qt.ItemDataRole.UserRole, int(tid))
                item.setTextAlignment(right if fileish[c] or value_looks_fileish(item.text()) else left)
                table.setItem(r, c, item)
                if c == 0 and tid is not None:
                    table._ids_items_by_track[int(tid)] = item
        apply_configured_table_sort(table)
        return self.select_ids_section(table)

    def select_ids_section(self, table):
        items = getattr(table, '_ids_items_by_track', {})
        selected_rows = sorted(items[tid].row() for tid in self.selected_track_ids if tid in items)
        current_rows = sorted(index.row() for index in table.selectionModel().selectedRows())
        if selected_rows != current_rows:
            self.select_table_rows(table, selected_rows)
        if len(selected_rows) == 1 and len(self.selected_track_ids) == 1:
            item = table.item(selected_rows[0], 0)
            if item is not None:
                table.scrollToItem(item, QTableWidget.ScrollHint.PositionAtCenter)
        return selected_rows

    def build_ids_summary(self, df, *, cancelled=None):
        tracks = pd.to_numeric(df["track_id"], errors="coerce")
        positions = np.flatnonzero(tracks.notna().to_numpy())
        valid_tracks = tracks.iloc[positions].astype(int)
        groups = valid_tracks.groupby(valid_tracks, sort=True).indices
        frame_values = pd.to_numeric(df["frame"], errors="coerce").to_numpy(dtype=float, na_value=np.nan)
        coordinates = {axis: pd.to_numeric(df[axis], errors='coerce').to_numpy(dtype=float, na_value=np.nan)
                       for axis in ('x', 'y') if axis in df}
        values = {col: df[col].to_numpy() for col in ('class', 'manual_track_name', 'manual_identity', 'raw_track_id') if col in df}
        interpolated = interpolation_mask(df).to_numpy(dtype=bool)
        bucket_rows: dict[str, list[dict[str, Any]]] = {bucket: [] for bucket in self.ids_tables}
        bucket_counts = {bucket:0 for bucket in self.ids_tables}
        for tid, indices in groups.items():
            if cancelled is not None and cancelled():
                raise InterruptedError('IDs summary cancelled.')
            indices = positions[indices]
            frames = frame_values[indices]
            valid_frames = np.isfinite(frames)
            frames = frames[valid_frames].astype(int).tolist()
            class_text = self.compact_values_text(pd.unique(values['class'][indices])) if 'class' in values else ''
            manual_values: list[Any] = []
            for manual_col in ["manual_track_name", "manual_identity"]:
                if manual_col in values:
                    manual_values.extend(pd.unique(values[manual_col][indices]))
            manual_text = self.compact_values_text(manual_values)
            raw_text = self.compact_values_text(pd.unique(values["raw_track_id"][indices]), numeric_ranges=True) if "raw_track_id" in values else ""
            row = {
                "_track_id": int(tid),
                "class": class_text,
                "ID(track_id)": display_track_id(int(tid)),
                "frame": ranges_to_text(contiguous_ranges(frames)),
                "Frames": len(set(frames)),
                "Interpolated frames": int(len(np.unique(frame_values[indices][valid_frames & interpolated[indices]]))),
                "manual_track_name": manual_text,
                "raw_track_id": raw_text,
                **{axis: self.coordinate_range_text(values[indices]) for axis, values in coordinates.items()},
            }
            bucket = self.ids_class_bucket(class_text)
            bucket_rows[bucket].append(row)
            bucket_counts[bucket] += len(indices)
        return bucket_rows, bucket_counts

    def cache_loaded_ids_summary(self, loaded):
        prepared = getattr(loaded, '_prepared_ids_summary', None)
        groups = tuple((key, tuple(names)) for key, names in self.id_class_groups)
        if (prepared is not None and not self.filter_result_ready()
                and getattr(loaded, '_prepared_ids_groups', groups) == groups):
            self._ids_summary_rows, self._ids_summary_bucket_counts = prepared
            self._ids_summary_key = (self.session.navigation_revision, getattr(self, '_filter_revision', 0))

    def update_ids_table(self) -> None:
        if not hasattr(self, "ids_tables"):
            return
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            self._ids_table_data_key = None
            self._ids_table_refresh_key = None
            from ui.preview_tables import update_ids
            update_ids(self, lab)
            return
        self._preview_ids_key = None
        data_key = (self.session.navigation_revision, getattr(self,'_filter_revision',0))
        key = (data_key, frozenset(self.selected_track_ids))
        if getattr(self, "_ids_table_refresh_key", None) == key:
            return
        self._table_updating = True
        if getattr(self, '_ids_table_data_key', None) == data_key:
            for table in self.ids_tables.values():
                self.select_ids_section(table)
            self._ids_table_refresh_key = key
            self._table_updating = False
            return
        df = self.session.working_df
        baseline_counts = {bucket:0 for bucket in self.ids_tables}
        if self.filter_result_ready():
            if getattr(self,'_ids_baseline_count_revision',None) != self.session.navigation_revision:
                classes = df['class'].to_numpy()
                tracks = df['track_id']
                for indices in tracks.groupby(tracks, sort=False).indices.values():
                    bucket = self.ids_class_bucket(self.compact_values_text(classes[indices]))
                    baseline_counts[bucket] += len(indices)
                self._ids_baseline_bucket_counts = baseline_counts
                self._ids_baseline_count_revision = self.session.navigation_revision
            else:
                baseline_counts = self._ids_baseline_bucket_counts
        if hasattr(self, 'filter_rows_for_view'):
            df = self.filter_rows_for_view(df)
        columns = ["class", "ID(track_id)", "x", "y", "frame", "Frames", "Interpolated frames", "manual_track_name", "raw_track_id", "Label"]
        if df.empty or "track_id" not in df.columns:
            for bucket,table in self.ids_tables.items():
                table._ids_items_by_track = {}
                table.setRowCount(0)
                table.setColumnCount(len(columns))
                table.setHorizontalHeaderLabels(columns)
                configure_table_headers(table)
                self.update_filter_table_header(table,baseline_counts[bucket],0)
            self.sync_ids_row_header_widths()
            if hasattr(self, "ids_other_group"):
                self.ids_other_group.setVisible(False)
            self._table_updating = False
            self._ids_table_refresh_key = key
            self._ids_table_data_key = data_key
            return
        summary_key = (self.session.navigation_revision,getattr(self,'_filter_revision',0))
        if getattr(self,'_ids_summary_key',None) != summary_key:
            bucket_rows, bucket_counts = self.build_ids_summary(df)
            self._ids_summary_rows = bucket_rows
            self._ids_summary_bucket_counts = bucket_counts
            self._ids_summary_key = summary_key
        else:
            bucket_rows = self._ids_summary_rows
        for bucket, table in self.ids_tables.items():
            self.populate_ids_section(table, bucket_rows.get(bucket, []), columns)
            self.update_filter_table_header(table,baseline_counts[bucket],self._ids_summary_bucket_counts[bucket])
        if hasattr(self, "ids_other_group"):
            self.ids_other_group.setVisible(bool(bucket_rows["other"]))
        self.sync_ids_row_header_widths()
        self._table_updating = False
        self._ids_table_refresh_key = key
        self._ids_table_data_key = data_key

    def edit_ids_table_label(self, row, column, table):
        if getattr(self, '_preview_ids_key', None) is not None or column != table.columnCount() - 1:
            return
        item = table.item(row, column)
        if item is None:
            return
        track_id = safe_int(item.data(Qt.ItemDataRole.UserRole), None)
        if track_id is None or track_id not in self.session.track_index or self.annotation_commit_busy():
            return
        session = self.session
        current = session.working_track_labels.get(track_id, '')
        label, accepted = QInputDialog.getText(
            self, tr('Track label'),
            tr('Label for ID {v0}', v0=display_track_id(track_id)) + '\n' +
            tr(r'Use \n for a line break, **bold** or *italic* for emphasis.'),
            text=current.replace('\n', r'\n'))
        if accepted and self.session is session:
            self.set_track_label(track_id, label)

    def set_track_label(self, track_id, label):
        label = str(label or '').strip()
        if len(label) > 64 or any(ord(char) < 32 or 127 <= ord(char) < 160 for char in label):
            self.statusBar().showMessage(tr('Use at most 64 characters. Enter \\n for a line break.'), 6000)
            return False
        before = self.session.working_track_labels.get(track_id, '')
        if label == before:
            return False
        return self.confirm_and_apply(
            EditCommand('set_track_label', {'track_id': track_id, 'label': label, 'previous_label': before}),
            confirm=False,
        )

    @browse_selection
    def ids_table_clicked(self, row_idx: int, _col_idx: int, table: QTableWidget | None = None) -> None:
        self.release_binding_table_field_source()
        self.release_id_input_user_ownership()
        source = table or self.sender()
        if not isinstance(source, QTableWidget):
            source = self.ids_table
        item = source.item(row_idx, 0)
        if item is None:
            return
        tid = safe_int(item.data(Qt.ItemDataRole.UserRole), None)
        if tid is None:
            return
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            from ui.preview_tables import focus_track
            identity = item.data(Qt.ItemDataRole.UserRole + 8)
            if identity is not None:
                focus_track(lab, tuple(identity))
            return
        if not item.isSelected():
            return
        task = getattr(self, '_ids_selection_task', None)
        if task is not None:
            task['clicked'] = int(tid)
            return
        self.jump_to_ids_row(int(tid))

    @browse_selection
    def jump_to_ids_row(self, tid, *, frame=None):
        self.active_track_id = int(tid)
        self.active_uid = None
        self.selected_uids = self.selected_uids_for_frame(self.current_frame)
        self.selection_indicator_prefer_manual = False
        self.hive_selected = False
        target_tid = int(self.active_track_id if self.active_track_id is not None else tid)
        frames = self.session.track_frames(target_tid, kept_only=False)
        target = self.current_frame if self.current_frame in frames else (self.nearest_frame_value(frames, self.current_frame) or self.current_frame)
        if frame is not None:target = int(frame)
        self.request_selection_indicator(int(target))
        self.sync_video_to_frame(int(target), update_panels=True)

    @browse_selection
    def ids_table_selection_changed(self, source, *, all_frames=False):
        if self._table_updating or getattr(source, '_review_sorting', False):
            return
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            return
        self.cancel_ids_selection(restore=False)
        mods = QApplication.keyboardModifiers()
        tables = [source]
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            tables = list(self.ids_tables.values())
        else:
            for table in self.ids_tables.values():
                if table is not source:
                    blocked = table.blockSignals(True)
                    table.clearSelection()
                    table.blockSignals(blocked)
        spans = [(table, part.top(), part.bottom()) for table in tables
                 for part in table.selectionModel().selection()]
        count = sum(last-first+1 for _,first,last in spans)
        rows = ((table,index) for table,first,last in spans for index in range(first,last+1))
        if count > 512:
            self._ids_selection_task = dict(source=source, rows=rows, ids=set(), total=count, done=0,
                revision=self.session.navigation_revision, all_frames=all_frames,
                views=self.ids_selection_view_signature(),
                before=self.browse_history.capture(selection=True))
            self._ids_cancel_shortcut.setEnabled(True)
            self.statusBar().showMessage(help_message('ids.selecting',done=0,total=count))
            self._ids_selection_timer.start()
            return
        ids = {safe_int(table.item(index,0).data(Qt.ItemDataRole.UserRole),None)
               for table,index in rows if table.item(index,0) is not None}
        ids.discard(None)
        self.apply_ids_selection(source, ids, all_frames=all_frames)

    def continue_ids_selection(self):
        task = self._ids_selection_task
        if task is None:
            return
        if task['revision'] != self.session.navigation_revision or task['views'] != self.ids_selection_view_signature():
            self.cancel_ids_selection()
            return
        batch = list(islice(task['rows'],512))
        for table,index in batch:
            item = table.item(index,0)
            tid = safe_int(item.data(Qt.ItemDataRole.UserRole),None) if item is not None else None
            if tid is not None:
                task['ids'].add(tid)
        task['done'] += len(batch)
        if len(batch) == 512:
            self.statusBar().showMessage(help_message('ids.selecting',done=task['done'],total=task['total']))
            self._ids_selection_timer.start()
            return
        self._ids_selection_task = None
        self._ids_cancel_shortcut.setEnabled(False)
        with self.browse_history.suspend():
            self.apply_ids_selection(task['source'],task['ids'],all_frames=task['all_frames'])
            if task.get('clicked') in task['ids']:
                self.jump_to_ids_row(task['clicked'])
        self.browse_history.selections.record(task['before'],self.browse_history.capture(selection=True))
        self.statusBar().showMessage(help_message('ids.selected', count=len(task['ids'])),3000)

    def ids_selection_view_signature(self):
        return (getattr(self,'_filter_revision',0),
                tuple((id(getattr(table,'_ids_items_by_track',None)),table.rowCount(),
                       getattr(table,'_review_sort_section',None),getattr(table,'_review_sort_order',None))
                      for table in self.ids_tables.values()))

    def cancel_ids_selection(self, *, restore=True):
        task = getattr(self,'_ids_selection_task',None)
        if task is None:
            return False
        self._ids_selection_timer.stop()
        self._ids_selection_task = None
        self._ids_cancel_shortcut.setEnabled(False)
        if restore:
            self._table_updating = True
            try:
                for table in self.ids_tables.values():
                    self.select_ids_section(table)
            finally:
                self._table_updating = False
            self.statusBar().showMessage(help_message('ids.selection_cancelled'),3000)
        return True

    @browse_selection
    def apply_ids_selection(self, source, ids, *, all_frames=False):
        self.release_binding_table_field_source()
        self.release_id_input_user_ownership()
        self.selected_manual_keys = set()
        self.selected_manual_whole_track_names = set()
        self.selected_track_ids = ids
        current = source.currentItem()
        tid = safe_int(current.data(Qt.ItemDataRole.UserRole), None) if current else None
        self.active_track_id = tid if tid in ids else next(iter(sorted(ids)), None)
        self.active_uid = None
        self.selected_uids = self.selected_uids_for_frame(self.current_frame)
        self.selection_indicator_prefer_manual = False
        self.hive_selected = False
        self.sync_range_after_id_selection()
        if all_frames:
            self.set_range_to_selected_all()
        self.show_frame(self.current_frame, update_panels=False)
        self.update_selected_info()
        self.update_slider_marks()

    def _build_ids_tab(self):
        self._ids_selection_task = None
        self._ids_selection_timer = QTimer(self)
        self._ids_selection_timer.setSingleShot(True)
        self._ids_selection_timer.timeout.connect(self.continue_ids_selection)
        self._ids_cancel_shortcut = QShortcut(QKeySequence('Esc'),self)
        self._ids_cancel_shortcut.setEnabled(False)
        self._ids_cancel_shortcut.activated.connect(self.cancel_ids_selection)
        self.ids_table_widget = QWidget()
        ids_layout = QVBoxLayout(self.ids_table_widget)
        ids_layout.setContentsMargins(4, 4, 4, 4)
        self.ids_splitter = QSplitter(Qt.Orientation.Vertical)
        self.rebuild_ids_class_tables()
        ids_layout.addWidget(self.ids_splitter)

    def rebuild_ids_class_tables(self):
        rebuilding=bool(getattr(self,'ids_tables',None))
        if rebuilding:self.cancel_ids_selection()
        while self.ids_splitter.count():
            group=self.ids_splitter.widget(0);group.setParent(None);group.deleteLater()
        self.ids_tables = {}
        for index,(bucket,names) in enumerate((*self.id_class_groups,('other',('Other',)))):
            group,table = self.create_ids_section(', '.join(names)+' IDs')
            self.ids_tables[bucket] = table
            if bucket.isidentifier():
                setattr(self,'ids_'+bucket+'_table',table)
                setattr(self,'ids_'+bucket+'_group',group)
            self.ids_splitter.addWidget(group)
            self.ids_splitter.setStretchFactor(index,1)
            if hasattr(self,'_registered_table_widgets'):self.register_table_widget(table,'ids_'+bucket)
        self.ids_table = next(iter(self.ids_tables.values()))
        self.ids_other_group.setVisible(False)
        for name in ('_ids_table_refresh_key','_ids_table_data_key','_ids_summary_key'):
            setattr(self,name,None)
        if rebuilding:self.update_ids_table()
