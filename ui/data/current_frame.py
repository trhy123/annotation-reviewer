from __future__ import annotations
from app.i18n import tr
from PySide6.QtWidgets import QSplitter, QTextEdit, QAbstractScrollArea, QHeaderView, QVBoxLayout, QHBoxLayout, QWidget, QLabel, QPushButton, QSizePolicy, QStackedLayout
from ui.widgets import QTableWidget
from PySide6.QtCore import Qt


class DataCurrent_FrameMixin:
    def update_sidebars(self) -> None:
        current_tab = self.tabs.currentWidget() if hasattr(self, "tabs") else None
        if (
            hasattr(self, "current_frame_splitter")
            and current_tab is self.current_frame_splitter
        ):
            self.update_frame_table()
        if (
            hasattr(self, "ids_table_widget")
            and current_tab is self.ids_table_widget
        ):
            self.update_ids_table()
        self.track_table_dirty = True
        if current_tab is self.track_table_widget:
            self.update_track_table()
        if (
            hasattr(self, "manual_table_widget")
            and current_tab is self.manual_table_widget
        ):
            # Playback/navigation only changes the current-frame projection and
            # the Binding focus row. Summary and Binding contents are rebuilt by
            # explicit manual-track/match/bind mutations and on tab activation.
            self.update_manual_frame_table()
            self.update_manual_binding_focus_only(self.current_frame)
        if (
            not self.selected_track_ids
            and not self.hive_selected
            and hasattr(self, "range_edit")
            and not self.id_edit.text().strip()
            and self.range_should_follow_frame()
        ):
            self.set_range_to_current()
        self.update_selected_info()
        self.update_slider_marks()

    def info_events_page_active(self) -> bool:
        return bool(
            hasattr(self, "command_mode_tabs")
            and hasattr(self, "edit_tab_widget")
            and self.command_mode_tabs.currentWidget() is self.edit_tab_widget
            and hasattr(self, "edit_tabs")
            and hasattr(self, "events_tab_widget")
            and self.edit_tabs.currentWidget() is self.events_tab_widget
        )

    def id_edit_page_active(self) -> bool:
        """Return True only while both the Edit parent and ID child are visible."""
        return bool(
            hasattr(self, "command_mode_tabs")
            and hasattr(self, "edit_tab_widget")
            and self.command_mode_tabs.currentWidget() is self.edit_tab_widget
            and hasattr(self, "edit_tabs")
            and hasattr(self, "id_tab_widget")
            and self.edit_tabs.currentWidget() is self.id_tab_widget
        )

    def update_frame_table(self) -> None:
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            self._frame_table_data_key = None
            import pandas as pd
            rows = pd.DataFrame(lab.rows(self.current_frame), columns=[
                'Source', 'Run', 'frame', 'track_id', 'raw_track_id', 'class', 'confidence', 'x', 'y', 'w', 'h', 'detected', 'source', '_review_uid', '_preview_key'])
            self.populate_table(self.frame_table, rows, selected_by_track=False)
            from ui.preview_tables import style_rows
            # populate_table may sort rows; match stable row UIDs after sorting.
            records = {r['_review_uid']: r for r in rows.to_dict('records')}
            displayed = [records[self.frame_table.item(i, 0).data(Qt.ItemDataRole.UserRole)] for i in range(self.frame_table.rowCount())]
            style_rows(self.frame_table, displayed)
            self.select_table_rows(self.frame_table, [i for i, r in enumerate(displayed) if r['_preview_key'] in lab.selected_keys])
            blocked = self.manual_frame_table.blockSignals(True)
            self.manual_frame_table.setRowCount(0)
            self.manual_frame_table.blockSignals(blocked)
            self.update_filter_table_header(self.frame_table, len(rows), len(rows))
            return
        key=(self.session.navigation_revision,self.current_frame,getattr(self,'_filter_revision',0),
             len(self._continuous_steps),len(self._continuous_redo_steps),tuple(self.session.working_df.columns))
        if getattr(self,'_frame_table_data_key',None)==key:
            self._table_updating=True
            try:self.refresh_table_selection(self.frame_table,selected_by_track=True)
            finally:self._table_updating=False
            self.update_manual_frame_table()
            return
        rows = self.session.frame_rows(self.current_frame, drawable_only=False)
        original_count = len(rows)
        rows = self.filter_rows_for_view(rows)
        self.populate_table(self.frame_table, rows, selected_by_track=True)
        self.update_filter_table_header(self.frame_table,original_count,len(rows))
        self._frame_table_data_key=key
        self.update_manual_frame_table()

    def _build_current_frame_tab(self):
        self.frame_table = QTableWidget()
        self.frame_table.setAlternatingRowColors(True)
        self.frame_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.frame_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.frame_table.cellClicked.connect(self.frame_table_clicked)
        self.frame_table.setStyleSheet("QTableWidget::item:selected { background: rgb(255, 230, 0); color: black; }")
        self.frame_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.frame_table.horizontalHeader().setDefaultSectionSize(92)
        self.frame_table.setSizeAdjustPolicy(QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored)
        self.frame_table.itemSelectionChanged.connect(self.frame_table_selection_changed)
        self.frame_table.selectionModel().selectionChanged.connect(
            lambda selected, _deselected, table=self.frame_table: self.table_selection_delta_changed(table, selected)
        )
        self.manual_frame_table = QTableWidget()
        self.manual_frame_table.setAlternatingRowColors(True)
        self.manual_frame_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.manual_frame_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.manual_frame_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.manual_frame_table.cellClicked.connect(self.manual_frame_clicked)
        self.manual_frame_table.itemSelectionChanged.connect(self.manual_frame_selection_changed)
        self.manual_frame_table.selectionModel().selectionChanged.connect(
            lambda selected, _deselected, table=self.manual_frame_table: self.table_selection_delta_changed(table, selected)
        )
        self.manual_frame_table.setStyleSheet("QTableWidget::item:selected { background: rgb(255, 230, 0); color: black; }")
        self.manual_frame_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.manual_frame_table.horizontalHeader().setDefaultSectionSize(92)
        self.manual_frame_table.setSizeAdjustPolicy(QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored)
        self.manual_frame_table.setVisible(False)
        self.current_frame_splitter = QSplitter(Qt.Orientation.Vertical)
        self.current_frame_splitter.addWidget(self.frame_table)
        self.current_frame_splitter.addWidget(self.manual_frame_table)
        self.current_frame_splitter.setStretchFactor(0, 3)
        self.current_frame_splitter.setStretchFactor(1, 1)
        self.current_frame_splitter.setSizes([360, 120])
