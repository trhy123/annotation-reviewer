from __future__ import annotations
from app.i18n import tr
from ui.browse_history import browse_selection
from ui.help_text import help_message, set_help
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication
from ui.widgets import QCheckBox
from PySide6.QtWidgets import QHBoxLayout
from PySide6.QtWidgets import QHeaderView
from ui.widgets import PlaybackButton, QPushButton
from PySide6.QtWidgets import QSplitter
from ui.widgets import QTableWidget
from PySide6.QtWidgets import QTableWidgetItem
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import display_track_id
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from typing import Iterable
import math
import pandas as pd
from ui.tables import TABLE_ROW_PAYLOAD_ROLE, apply_table_item_alignment, configure_table_headers, apply_configured_table_sort


class DataManualMixin:
    def _build_manual_traj_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 4, 4, 4)
        splitter = QSplitter(Qt.Orientation.Vertical)
        self.manual_traj_splitter = splitter

        self.manual_summary_table = QTableWidget()
        self.manual_summary_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.manual_summary_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.manual_summary_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.manual_summary_table.cellClicked.connect(self.manual_summary_clicked)
        self.manual_summary_table.setMinimumHeight(90)
        splitter.addWidget(self.manual_summary_table)

        detail_widget = QWidget()
        detail_layout = QVBoxLayout(detail_widget)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        detail_layout.setSpacing(4)
        jump_row = QHBoxLayout()
        self.manual_seg_first_btn = PlaybackButton(tr("|◁"))
        self.manual_seg_last_btn = PlaybackButton(tr("▷|"))
        self.manual_prev_segment_select_btn = PlaybackButton(tr("<<"))
        self.manual_next_segment_select_btn = PlaybackButton(tr(">>"))
        self.manual_seg_first_btn.setFixedWidth(32)
        self.manual_seg_last_btn.setFixedWidth(32)
        self.manual_prev_segment_select_btn.setFixedWidth(32)
        self.manual_next_segment_select_btn.setFixedWidth(32)
        self.manual_seg_first_btn.clicked.connect(lambda: self.jump_manual_segment_edge(first=True))
        self.manual_seg_last_btn.clicked.connect(lambda: self.jump_manual_segment_edge(first=False))
        self.manual_prev_segment_select_btn.clicked.connect(lambda: self.select_adjacent_manual_segment(-1))
        self.manual_next_segment_select_btn.clicked.connect(lambda: self.select_adjacent_manual_segment(1))
        for btn in [self.manual_prev_segment_select_btn, self.manual_seg_first_btn, self.manual_seg_last_btn, self.manual_next_segment_select_btn]:
            jump_row.addWidget(btn)
        self.manual_binding_refresh_btn = PlaybackButton(tr("↻"))
        self.manual_binding_refresh_btn.setFixedWidth(28)
        set_help(self.manual_binding_refresh_btn, help_message('data.manual.manual_binding_refresh_btn'))
        self.manual_binding_refresh_btn.clicked.connect(
            self.refresh_manual_binding_table_now
        )
        jump_row.addWidget(self.manual_binding_refresh_btn)
        self.manual_binding_compact_check = QCheckBox(tr("Compact bindings"))
        self.manual_binding_compact_check.setChecked(True)
        set_help(self.manual_binding_compact_check, help_message('data.manual.manual_binding_compact_check'))
        self.manual_binding_compact_check.toggled.connect(
            self.update_manual_binding_table
        )
        jump_row.addWidget(self.manual_binding_compact_check)
        self.manual_binding_bands_always_check = QCheckBox(tr("Retention binding bands"))
        self.manual_binding_bands_always_check.setChecked(False)
        #self.manual_binding_bands_always_check.setMinimumWidth(200)
        self.manual_binding_bands_always_check.toggled.connect(self.update_slider_marks)
        jump_row.addWidget(self.manual_binding_bands_always_check)
        self.manual_show_matches_check = QCheckBox(tr("Show matched sources"))
        self.manual_show_matches_check.setChecked(True)
        self.manual_show_matches_check.toggled.connect(
            self.toggle_manual_match_diagnostics
        )
        jump_row.addWidget(self.manual_show_matches_check)
        jump_row.addStretch(1)
        detail_layout.addLayout(jump_row)

        self.manual_binding_table = QTableWidget()
        self.manual_binding_table.setAlternatingRowColors(True)
        self.manual_binding_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.manual_binding_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.manual_binding_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.manual_binding_table.itemSelectionChanged.connect(self.schedule_manual_binding_selection_changed)
        self.manual_binding_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.manual_binding_table.horizontalHeader().setDefaultSectionSize(110)
        detail_layout.addWidget(self.manual_binding_table, 1)
        splitter.addWidget(detail_widget)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([180, 420])
        layout.addWidget(splitter, 1)
        return widget

    def update_manual_tables(self) -> None:
        if not hasattr(self, "manual_summary_table"):
            return
        previous_table_guard = self._table_updating
        self._table_updating = True
        self.manual_summary_table.setUpdatesEnabled(False)
        try:
            rows = self.manual_track_rows()
            summary_cols = ["manual_track_name", "role", "class", "ranges", "raw_points", "interp_points", "matched_rate", "matched_auto_ids", "median_distance"]
            summaries: list[dict[str, Any]] = []
            if not rows.empty:
                for name, group in rows.groupby("manual_track_name", dropna=False):
                    frames = sorted(pd.to_numeric(group["manual_frame_aligned"], errors="coerce").dropna().astype(int).tolist())
                    match_group = self.manual_match_df[self.manual_match_df.get("manual_track_name", pd.Series(dtype=str)).astype(str).eq(str(name))] if not self.manual_match_df.empty else pd.DataFrame()
                    matched_mask = match_group.get("match_status", pd.Series(dtype=str)).astype(str).str.lower().str.startswith("matched") if not match_group.empty else pd.Series(dtype=bool)
                    auto_ids = []
                    if not match_group.empty:
                        auto_ids = sorted(set(str(display_track_id(v)) for v in pd.to_numeric(match_group.loc[matched_mask, "detection_track_id"], errors="coerce").dropna().astype(int).tolist()))
                    dist = pd.to_numeric(match_group.loc[matched_mask, "match_distance_px"], errors="coerce").dropna() if not match_group.empty and matched_mask.any() else pd.Series(dtype=float)
                    summaries.append(
                        {
                            "manual_track_name": str(name),
                            "role": str(group["manual_track_role"].iloc[0]),
                            "class": str(group["class"].iloc[0]),
                            "ranges": self.sampled_manual_ranges_text(group),
                            "raw_points": int((pd.to_numeric(group["interpolated"], errors="coerce").fillna(0).astype(int) == 0).sum()),
                            "interp_points": int((pd.to_numeric(group["interpolated"], errors="coerce").fillna(0).astype(int) != 0).sum()),
                            "matched_rate": f"{float(matched_mask.mean()) * 100.0:.1f}%" if len(match_group) else "",
                            "matched_auto_ids": ", ".join(auto_ids),
                            "median_distance": f"{float(dist.median()):.2f}" if not dist.empty else "",
                        }
                    )
            self.manual_summary_table.setRowCount(len(summaries))
            self.manual_summary_table.setColumnCount(len(summary_cols))
            self.manual_summary_table.setHorizontalHeaderLabels(summary_cols)
            configure_table_headers(self.manual_summary_table)
            for r, row in enumerate(summaries):
                if self.active_manual_track_name is None:
                    self.active_manual_track_name = str(row["manual_track_name"])
                for c, col in enumerate(summary_cols):
                    item = QTableWidgetItem(str(row.get(col, "")))
                    item.setData(Qt.ItemDataRole.UserRole, str(row.get("manual_track_name", "")))
                    apply_table_item_alignment(item, col)
                    self.manual_summary_table.setItem(r, c, item)
            apply_configured_table_sort(self.manual_summary_table)
            if summaries:
                names = set(self.selected_manual_names()) or {str(self.active_manual_track_name)}
                selected_rows = [r for r in range(self.manual_summary_table.rowCount())
                                 if str(self.manual_summary_table.item(r, 0).data(Qt.UserRole)) in names]
                self.select_table_rows(self.manual_summary_table, selected_rows)
        finally:
            self.manual_summary_table.setUpdatesEnabled(True)
        self.update_manual_frame_table()
        self.update_manual_binding_table()
        self._table_updating = previous_table_guard

    def update_manual_frame_table(self) -> None:
        if not hasattr(self, "manual_frame_table"):
            return
        previous_table_guard = self._table_updating
        self._table_updating = True
        self.manual_frame_table.setUpdatesEnabled(False)
        try:
            self.manual_frame_table.setVisible(self.manual_bundle is not None)
            rows = self.manual_track_rows()
            if not rows.empty:
                rows = rows[pd.to_numeric(rows.get("manual_frame_aligned"), errors="coerce").round().astype("Int64").eq(int(self.current_frame)).fillna(False)]
            original_count = len(rows)
            rows = self.filter_rows_for_view(rows,manual=True)
            cols = ["manual_track_name", "class", "manual_frame_aligned", "x", "y", "point_order", "interpolated", "match_status", "matched_auto_id", "matched_auto_id_class", "distance_px"]
            decorated: list[dict[str, Any]] = []
            if not rows.empty:
                match_df = self.manual_match_df.copy() if not self.manual_match_df.empty else pd.DataFrame()
                for _, row in rows.iterrows():
                    name = str(row.get("manual_track_name", ""))
                    frame = safe_int(row.get("manual_frame_aligned"), None)
                    match = pd.DataFrame()
                    if frame is not None and not match_df.empty:
                        mask = match_df["manual_track_name"].astype(str).eq(str(name)) & pd.to_numeric(match_df["manual_frame_aligned"], errors="coerce").round().astype("Int64").eq(int(frame)).fillna(False)
                        match = match_df[mask]
                    mrow = match.iloc[0] if not match.empty else {}
                    uid = (
                        str(mrow.get("source_uid", "")).strip()
                        if isinstance(mrow, pd.Series)
                        else ""
                    )
                    decorated.append(
                        {
                            "manual_track_name": name,
                            "class": str(row.get("class", "")),
                            "manual_frame_aligned": int(frame or 0),
                            "x": f"{safe_float(row.get('x'), math.nan):.1f}",
                            "y": f"{safe_float(row.get('y'), math.nan):.1f}",
                            "point_order": row.get("point_order", ""),
                            "interpolated": row.get("interpolated", ""),
                            "match_status": str(mrow.get("match_status", "")) if isinstance(mrow, pd.Series) else "",
                            "matched_auto_id": display_track_id(mrow.get("detection_track_id")) if isinstance(mrow, pd.Series) and pd.notna(mrow.get("detection_track_id")) else "",
                            "matched_auto_id_class": str(mrow.get("matched_detection_class", "")) if isinstance(mrow, pd.Series) and str(mrow.get("matched_detection_class", "")).strip() else (self.class_text_for_auto_id(mrow.get("detection_track_id")) if isinstance(mrow, pd.Series) else ""),
                            "distance_px": f"{safe_float(mrow.get('match_distance_px'), math.nan):.2f}" if isinstance(mrow, pd.Series) and math.isfinite(safe_float(mrow.get("match_distance_px"), math.nan)) else "",
                            "_uid": uid,
                        }
                    )
            self.manual_frame_table.setRowCount(len(decorated))
            self.manual_frame_table.setColumnCount(len(cols))
            self.manual_frame_table.setHorizontalHeaderLabels(cols)
            self.update_filter_table_header(self.manual_frame_table,original_count,len(rows))
            configure_table_headers(self.manual_frame_table)
            selected_rows: list[int] = []
            current_item: QTableWidgetItem | None = None
            for r, row in enumerate(decorated):
                row_key = self.manual_point_key({"name": row.get("manual_track_name", ""), "frame": row.get("manual_frame_aligned"), "point_order": row.get("point_order")})
                for c, col in enumerate(cols):
                    item = QTableWidgetItem(str(row.get(col, "")))
                    item.setData(Qt.ItemDataRole.UserRole, str(row.get("manual_track_name", "")))
                    item.setData(Qt.ItemDataRole.UserRole + 1, safe_int(row.get("manual_frame_aligned"), None))
                    item.setData(Qt.ItemDataRole.UserRole + 2, str(row.get("_uid", "")))
                    item.setData(Qt.ItemDataRole.UserRole + 3, safe_int(row.get("point_order"), None))
                    apply_table_item_alignment(item, col)
                    self.manual_frame_table.setItem(r, c, item)
                if self.should_select_manual_table_row(row_key):
                    selected_rows.append(r)
                if safe_int(row.get("manual_frame_aligned"), None) == int(self.current_frame) and current_item is None:
                    current_item = self.manual_frame_table.item(r, 0)
            selected_items = [self.manual_frame_table.item(r, 0) for r in selected_rows]
            apply_configured_table_sort(self.manual_frame_table)
            selected_rows = [item.row() for item in selected_items if item is not None]
            self.manual_frame_table.clearSelection()
            if selected_rows:
                self.select_table_rows(self.manual_frame_table, selected_rows)
                items = self.manual_frame_table.selectedItems()
                item = items[0] if items else None
                if item is not None and len(selected_rows) == 1:
                    self.manual_frame_table.scrollToItem(item, QTableWidget.ScrollHint.PositionAtCenter)
            elif current_item is not None:
                self.manual_frame_table.scrollToItem(current_item, QTableWidget.ScrollHint.PositionAtCenter)
        finally:
            self.manual_frame_table.setUpdatesEnabled(True)
            self._table_updating = previous_table_guard

    @staticmethod
    def compact_manual_binding_rows(
        rows: Iterable[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Merge only semantically identical, directly adjacent display rows."""
        compacted: list[dict[str, Any]] = []
        identity_fields = (
            "manual_track_name",
            "review_state",
            "mode",
            "matched_auto_id_class",
            "final_track_id",
            "position_source_policy",
            "transition_frames",
        )
        for source in rows:
            row = dict(source)
            ranges = [
                (int(start), int(end))
                for start, end in row.get("frame_ranges", [])
            ]
            if not ranges:
                frames = sorted(
                    {
                        int(value)
                        for value in row.get("frames", [])
                        if safe_int(value, None) is not None
                    }
                )
                ranges = contiguous_ranges(frames)
            row["frame_ranges"] = ranges
            row["frames"] = sorted(
                {
                    int(value)
                    for start, end in ranges
                    for value in range(int(start), int(end) + 1)
                }
            )
            auto_id = safe_int(row.get("matched_auto_id"), None)
            previous = compacted[-1] if compacted else None
            previous_auto_id = (
                safe_int(previous.get("matched_auto_id"), None)
                if previous is not None
                else None
            )
            previous_ranges = (
                previous.get("frame_ranges", [])
                if previous is not None
                else []
            )
            adjacent = bool(
                previous_ranges
                and ranges
                and int(previous_ranges[-1][1]) + 1 == int(ranges[0][0])
            )
            same_group = bool(
                previous is not None
                and (
                    (
                        auto_id is not None
                        and previous_auto_id is not None
                        and int(auto_id) == int(previous_auto_id)
                    )
                    or (
                        str(previous.get("mode", "")).strip().lower()
                        == "manual_only"
                        and str(row.get("mode", "")).strip().lower()
                        == "manual_only"
                    )
                )
            )
            same_identity = bool(
                previous is not None
                and same_group
                and all(
                    str(previous.get(field, ""))
                    == str(row.get(field, ""))
                    for field in identity_fields
                )
            )
            if not (adjacent and same_identity):
                compacted.append(row)
                continue
            previous["frame_ranges"] = [
                (
                    int(previous_ranges[0][0]),
                    int(ranges[-1][1]),
                )
            ]
            previous["frames"] = sorted(
                set(previous.get("frames", ()))
                | set(row.get("frames", ()))
            )
            previous["auto_frames"] = contiguous_ranges(
                {
                    int(value)
                    for start, end in (
                        list(previous.get("auto_frames", ()))
                        + list(row.get("auto_frames", ()))
                    )
                    for value in range(int(start), int(end) + 1)
                }
            )
            previous_hints = dict(previous.get("candidate_hints", {}))
            previous_hints.update(dict(row.get("candidate_hints", {})))
            previous["candidate_hints"] = previous_hints
            kinds = set(previous.get("_compacted_kinds", ()))
            kinds.add(str(previous.get("kind", "data")))
            kinds.add(str(row.get("kind", "data")))
            previous["_compacted_kinds"] = tuple(sorted(kinds))
            if len(kinds) > 1:
                previous["kind"] = "data"
            if str(previous.get("bind_transaction_id", "")) != str(
                row.get("bind_transaction_id", "")
            ):
                previous["bind_transaction_id"] = ""
        return compacted

    def update_manual_binding_table(self, *, force_rebuild: bool = False) -> None:
        if not hasattr(self, "manual_binding_table"):
            return
        active_name = str(self.active_manual_track_name or "").strip()
        table_signature = (
            active_name,
            int(self.manual_binding_model.binding_revision),
            int(self.manual_binding_model.candidate_revision),
            int(self._annotation_revision),
            int(self._manual_match_source_revision),
            bool(
                hasattr(self, "manual_binding_compact_check")
                and self.manual_binding_compact_check.isChecked()
            ),
        )
        if (
            not force_rebuild
            and getattr(self, "_manual_binding_table_signature", None)
            == table_signature
        ):
            self.update_manual_binding_focus_only(self.current_frame)
            self.update_match_position_controls_from_binding_selection()
            return
        previous_table_guard = self._table_updating
        self._table_updating = True
        self.manual_binding_table.setUpdatesEnabled(False)
        try:
            cols = [
                "manual_track_name",
                "frames",
                "review_state",
                "mode",
                "matched_auto_id",
                "matched_auto_id_class",
                "final_track_id",
                "auto_frames",
                "median_distance_px",
                "position_source_policy",
                "transition_frames",
                "bind_transaction_id",
            ]
            table_rows = self.binding_segments_from_match_df({active_name}) if active_name else []
            if (
                hasattr(self, "manual_binding_compact_check")
                and self.manual_binding_compact_check.isChecked()
            ):
                table_rows = self.compact_manual_binding_rows(table_rows)
            self._manual_binding_rows = list(table_rows)
            self._manual_binding_row_by_frame = {
                int(frame): int(row_index)
                for row_index, row in enumerate(table_rows)
                for frame in row.get("frames", [])
                if safe_int(frame, None) is not None
            }
            gap_rows = [row for row in table_rows if str(row.get("kind", "")).lower() == "gap"]
            resolution_rows = [row for row in table_rows if str(row.get("kind", "")).lower() == "resolution_gap"]
            gap_order = {id(row): index + 1 for index, row in enumerate(gap_rows)}
            resolution_order = {id(row): index + 1 for index, row in enumerate(resolution_rows)}
            color_map = self.binding_color_map(table_rows)
            self.manual_binding_table.setRowCount(len(table_rows))
            self.manual_binding_table.setColumnCount(len(cols))
            self.manual_binding_table.setHorizontalHeaderLabels(cols)
            configure_table_headers(self.manual_binding_table)
            focus_row: int | None = None
            nearest_distance: int | None = None
            for r, row in enumerate(table_rows):
                auto_id = row.get("matched_auto_id")
                review_state = str(row.get("review_state", "")).strip()
                if review_state == "Confirmed":
                    rgb = (100, 255, 100)
                elif review_state == "Confirmed · Modified":
                    rgb = (100, 180, 100)
                elif review_state == "Ignored":
                    rgb = (205, 205, 205)
                elif review_state == "Stale":
                    rgb = (255, 205, 120)
                elif review_state == "Conflict":
                    rgb = (255, 145, 145)
                elif review_state == "Candidate":
                    rgb = color_map.get(int(auto_id)) if auto_id is not None else None
                else:
                    rgb = None
                header = QTableWidgetItem(str(r + 1))
                header.setData(TABLE_ROW_PAYLOAD_ROLE, row)
                if rgb is not None:
                    header.setBackground(QColor(int(rgb[0]), int(rgb[1]), int(rgb[2])))
                self.manual_binding_table.setVerticalHeaderItem(r, header)
                for c, col in enumerate(cols):
                    value = row.get(col, "")
                    if col == "frames":
                        ranges = row.get("frame_ranges", [])
                        start, end = ranges[0] if ranges else (None, None)
                        count = int(end - start + 1) if start is not None and end is not None else 0
                        value = f"{start}-{end} ({count})" if start != end else f"{start} (1)"
                    elif col == "manual_track_name":
                        name_text = str(row.get("manual_track_name", ""))
                        kind = str(row.get("kind", "data")).lower()
                        if kind == "gap":
                            value = f"{name_text} <GAP [{gap_order.get(id(row), 0)}/{len(gap_rows)}]>"
                        elif kind == "resolution_gap":
                            value = f"{name_text} <resolution gap [{resolution_order.get(id(row), 0)}/{len(resolution_rows)}]>"
                        elif kind == "before":
                            value = f"{name_text} <Before>"
                        elif kind == "after":
                            value = f"{name_text} <After>"
                        else:
                            value = name_text
                    elif col == "auto_frames":
                        value = ranges_to_text(row.get("auto_frames", []))
                    elif col == "matched_auto_id":
                        value = row.get("matched_auto_id_text", "")
                    elif col == "final_track_id":
                        final_id = safe_int(row.get("final_track_id"), None)
                        value = display_track_id(final_id) if final_id is not None else ""
                    elif col == "review_state":
                        if review_state in {"Confirmed", "Confirmed · Modified"}:
                            value = "Confirmed"
                        elif review_state == "Ignored":
                            value = "Ignored"
                        else:
                            value = ""
                    elif col == "bind_transaction_id":
                        value = str(row.get("bind_transaction_id", "")).split(":", 1)[-1][:12]
                    elif col == "median_distance_px":
                        raw = safe_float(row.get("median_distance_px"), math.nan)
                        value = f"{raw:.2f}" if math.isfinite(raw) else ""
                    item = QTableWidgetItem(str(value))
                    frames = row.get("frames", [])
                    frame_ranges = row.get("frame_ranges", [])
                    item.setData(Qt.ItemDataRole.UserRole, str(row.get("manual_track_name", "")))
                    item.setData(Qt.ItemDataRole.UserRole + 1, int(min(frames)) if frames else None)
                    item.setData(Qt.ItemDataRole.UserRole + 2, int(max(frames)) if frames else None)
                    item.setData(Qt.ItemDataRole.UserRole + 3, safe_int(row.get("matched_auto_id"), None))
                    item.setData(Qt.ItemDataRole.UserRole + 4, ranges_to_text(frame_ranges))
                    item.setData(TABLE_ROW_PAYLOAD_ROLE, row)
                    if rgb is not None:
                        item.setBackground(QColor(int(rgb[0]), int(rgb[1]), int(rgb[2])))
                    apply_table_item_alignment(item, col)
                    self.manual_binding_table.setItem(r, c, item)
                frames = [int(value) for value in row.get("frames", [])]
                if frames and min(frames) <= int(self.current_frame) <= max(frames):
                    focus_row = r
            if focus_row is not None:
                self.bold_table_row(self.manual_binding_table, focus_row)
                focus_item = self.manual_binding_table.item(focus_row, 0)
                if focus_item is not None:
                    self.manual_binding_table.scrollToItem(focus_item, QTableWidget.ScrollHint.PositionAtCenter)
            self._manual_binding_focus_row = focus_row
            self.manual_binding_table.clearSelection()
            selected_keys = set(getattr(self, "_selected_binding_segment_keys", set()))
            restore_rows: list[int] = []
            for row_index, row in enumerate(table_rows):
                start, end = row.get("frame_ranges", [(None, None)])[0]
                key = (
                    str(row.get("manual_track_name", "")),
                    safe_int(start, None),
                    safe_int(end, None),
                    safe_int(row.get("matched_auto_id"), None),
                )
                if key in selected_keys:
                    restore_rows.append(row_index)
            if restore_rows:
                self.select_table_rows(self.manual_binding_table, restore_rows)
                restored_requests = self.coalesce_binding_action_requests(
                    [
                        request
                        for row_index in restore_rows
                        if (
                            request := self.binding_action_request_from_segment(
                                table_rows[row_index]
                            )
                        )
                        is not None
                    ]
                )
                self._binding_table_action_requests = restored_requests
                self._binding_table_action_source_active = bool(
                    restored_requests
                )
            elif bool(
                getattr(self, "_binding_table_action_source_active", False)
            ):
                self._binding_table_action_requests = []
                self._binding_table_action_source_active = False
            self._manual_binding_table_signature = table_signature
        finally:
            self.manual_binding_table.setUpdatesEnabled(True)
            self._table_updating = previous_table_guard
        self.update_match_position_controls_from_binding_selection()

    @browse_selection
    def manual_summary_clicked(self, row_idx: int, col_idx: int) -> None:
        started_loading = int(getattr(self, "_loading_depth", 0)) == 0
        if started_loading:
            self.begin_loading("Selecting manual track...")
            QApplication.processEvents()
        try:
            self._manual_summary_clicked_impl(row_idx, col_idx)
        finally:
            if started_loading:
                self.end_loading()

    def _manual_summary_clicked_impl(self, row_idx: int, _col_idx: int) -> None:
        item = self.manual_summary_table.item(row_idx, 0)
        if item is None:
            return
        self.release_binding_table_field_source()
        self.release_id_input_user_ownership()
        self.active_manual_track_name = str(item.data(Qt.ItemDataRole.UserRole) or item.text())
        names = {str(self.manual_summary_table.item(index.row(), 0).data(Qt.UserRole) or '')
                 for index in self.manual_summary_table.selectionModel().selectedRows()}
        names.discard('')
        names = names or {self.active_manual_track_name}
        self.sync_finalize_track_combo(self.active_manual_track_name)
        self.selected_track_ids = set()
        self.selected_uids = set()
        self.active_track_id = None
        self.active_uid = None
        self.selected_manual_keys = self.manual_keys_for_names(names)
        self.selected_manual_whole_track_names = names
        frames = self.selected_manual_frames()
        if hasattr(self, "match_bind_range_edit") and frames:
            self.match_bind_range_edit.setText(ranges_to_text(contiguous_ranges(frames)))
        self.active_manual_frame = self.current_frame if self.current_frame in frames else (self.nearest_frame_value(frames, self.current_frame) or self.current_frame)
        self.selection_indicator_prefer_manual = True
        self.set_manual_id_edit_text()
        self.sync_range_after_id_selection()
        active_key = (self.active_manual_track_name, self.active_manual_frame, None)
        self.request_selection_indicator(
            self.active_manual_frame or self.current_frame,
            target=self.selection_indicator_target_for_manual_key(active_key),
        )
        self.update_manual_frame_table()
        self.update_manual_binding_table()
        self.update_slider_marks()
        self.sync_manual_match_button_state()
        if frames:
            self.sync_video_to_frame(int(self.active_manual_frame or frames[0]), update_panels=True)

    def update_manual_binding_focus_only(self, frame: int) -> None:
        """Move the current-frame emphasis without rebuilding or reselecting Binding rows."""
        if not hasattr(self, "manual_binding_table"):
            return
        focus_row = getattr(self, "_manual_binding_row_by_frame", {}).get(
            int(frame)
        )
        previous_row = getattr(self, "_manual_binding_focus_row", None)
        if focus_row == previous_row:
            return
        for row_index, is_focus in (
            (previous_row, False),
            (focus_row, True),
        ):
            if row_index is None:
                continue
            if not 0 <= int(row_index) < self.manual_binding_table.rowCount():
                continue
            for column in range(self.manual_binding_table.columnCount()):
                item = self.manual_binding_table.item(int(row_index), column)
                if item is None:
                    continue
                font = item.font()
                font.setBold(bool(is_focus))
                item.setFont(font)
        self._manual_binding_focus_row = focus_row
        self.manual_binding_table.viewport().update()

    def refresh_sidebars_after_binding_navigation(self, snapshot: dict[str, Any] | None = None) -> None:
        """Refresh frame panels without allowing their restored selection to overwrite Binding fields."""
        if snapshot is not None and safe_int(snapshot.get("generation"), -1) != self._binding_context_generation:
            return
        previous_active = self._binding_table_selection_active
        previous_locked = self._match_binding_pair_locked
        previous_sync_guard = self._match_selection_sync_guard
        blocked_tables = [
            table
            for table in (getattr(self, "frame_table", None), getattr(self, "manual_frame_table", None))
            if table is not None
        ]
        previous_signal_states = [(table, table.blockSignals(True)) for table in blocked_tables]
        self._binding_table_selection_active = True
        self._match_binding_pair_locked = True
        self._match_selection_sync_guard = True
        try:
            self.update_frame_table()
            if hasattr(self, "ids_table_widget") and self.tabs.currentWidget() is self.ids_table_widget:
                self.update_ids_table()
            self.track_table_dirty = True
            if self.tabs.currentWidget() is self.track_table_widget:
                self.update_track_table()
            self.update_selected_info()
            self.update_slider_marks()
            self.update_manual_binding_focus_only(self.current_frame)
            if snapshot is not None:
                self.set_match_binding_fields_exact(
                    set(snapshot.get("auto_ids", set())),
                    set(snapshot.get("manual_names", set())),
                    set(snapshot.get("frames", set())),
                )
        finally:
            for table, was_blocked in previous_signal_states:
                table.blockSignals(was_blocked)
            self._match_selection_sync_guard = previous_sync_guard
            self._match_binding_pair_locked = previous_locked
            self._binding_table_selection_active = previous_active

    def schedule_manual_binding_selection_changed(self) -> None:
        """Coalesce the many Qt row-selection signals from one Ctrl/Shift selection gesture."""
        if self._table_updating or self._binding_table_selection_active or self._binding_selection_change_scheduled:
            return
        self._binding_selection_change_scheduled = True
        generation = int(self._binding_context_generation)
        QTimer.singleShot(
            0,
            lambda generation=generation: self.dispatch_manual_binding_selection_changed(
                generation
            ),
        )

    def dispatch_manual_binding_selection_changed(self, generation: int | None = None) -> None:
        self._binding_selection_change_scheduled = False
        if (
            generation is not None
            and int(generation) != int(self._binding_context_generation)
        ):
            return
        if self._table_updating or self._binding_table_selection_active:
            return
        self.manual_binding_selection_changed()

    @browse_selection
    def manual_binding_selection_changed(self) -> None:
        if (
            self._table_updating
            or self._binding_table_selection_active
            or not hasattr(self, "manual_binding_table")
        ):
            return
        if self.manual_binding_table.hasFocus():
            self.release_id_input_user_ownership()
        selected_indices = sorted({index.row() for index in self.manual_binding_table.selectionModel().selectedRows()})
        if not selected_indices:
            self._binding_context_generation += 1
            self._selected_binding_segment_keys = set()
            self._match_binding_field_context = None
            self._binding_table_action_requests = []
            self._binding_table_action_source_active = False
            self._match_binding_pair_locked = False
            self._binding_navigation_refresh_frame = None
            self._binding_navigation_snapshot = None
            self.set_match_binding_fields_exact(set(), set(), set())
            self.update_match_position_controls_from_binding_selection()
            return
        selected_segments = [
            segment
            for index in selected_indices
            if (segment := self.binding_segment_for_table_row(index)) is not None
        ]
        if not selected_segments:
            return
        self._binding_table_action_requests = self.coalesce_binding_action_requests(
            [
                request
                for segment in selected_segments
                if (
                    request := self.binding_action_request_from_segment(segment)
                )
                is not None
            ]
        )
        self._binding_table_action_source_active = bool(
            self._binding_table_action_requests
        )
        names = {str(segment.get("manual_track_name", "")).strip() for segment in selected_segments if str(segment.get("manual_track_name", "")).strip()}
        inactive_modes = {
            "manual_only",
            "manual_ignore",
            "resolution_gap",
            "gap",
            "before",
            "after",
        }
        auto_ids: set[int] = set()
        display_auto_ids: set[int] = set()
        for segment in selected_segments:
            final_id = safe_int(segment.get("final_track_id"), None)
            mode = str(segment.get("mode", "")).strip().lower()
            review_state = str(segment.get("review_state", "")).strip().lower()
            auto_id = safe_int(segment.get("matched_auto_id"), None)
            if review_state == "ignored":
                continue
            if review_state.startswith("confirmed") and final_id is not None:
                if auto_id is not None:
                    auto_ids.add(int(auto_id))
                display_auto_ids.add(int(final_id))
                continue
            if mode in inactive_modes:
                continue
            if auto_id is not None:
                auto_ids.add(int(auto_id))
            if auto_id is not None:
                display_auto_ids.add(int(auto_id))
        selected_frames: set[int] = set()
        selected_keys: set[tuple[str, int | None, int | None, int | None]] = set()
        for segment in selected_segments:
            ranges = segment.get("frame_ranges", [])
            row_frames: set[int] = set()
            for start, end in ranges:
                row_frames.update(range(int(start), int(end) + 1))
            if not row_frames:
                row_frames.update(
                    int(frame)
                    for frame in segment.get("frames", [])
                    if safe_int(frame, None) is not None
                )
            selected_frames.update(row_frames)
            first_range = ranges[0] if ranges else (None, None)
            selected_keys.add((
                str(segment.get("manual_track_name", "")),
                safe_int(first_range[0], None),
                safe_int(first_range[1], None),
                safe_int(segment.get("matched_auto_id"), None),
            ))
        self._selected_binding_segment_keys = selected_keys
        self._binding_context_generation += 1
        generation = int(self._binding_context_generation)
        self._binding_table_selection_active = True
        self._match_binding_pair_locked = True
        self._match_binding_field_context = None
        snapshot = {
            "generation": generation,
            "auto_ids": set(auto_ids),
            "manual_names": set(names),
            "frames": set(selected_frames),
            "row_keys": {
                (
                    str(segment.get("manual_track_name", "")),
                    tuple(
                        sorted(
                            int(frame)
                            for frame in segment.get("frames", [])
                            if safe_int(frame, None) is not None
                        )
                    ),
                    safe_int(segment.get("matched_auto_id"), None),
                )
                for segment in selected_segments
            },
        }
        self._binding_navigation_snapshot = snapshot
        self._match_binding_field_context = snapshot
        try:
            current_index = self.manual_binding_table.selectionModel().currentIndex()
            current_row = current_index.row() if current_index.isValid() else selected_indices[-1]
            if current_row not in selected_indices:
                current_row = selected_indices[-1]
            clicked_segment = self.binding_segment_for_table_row(current_row)
            if clicked_segment is None:
                clicked_segment = selected_segments[-1]
            clicked_frames: set[int] = set()
            for start, end in clicked_segment.get("frame_ranges", []):
                clicked_frames.update(range(int(start), int(end) + 1))
            if not clicked_frames:
                clicked_frames.update(
                    int(frame)
                    for frame in clicked_segment.get("frames", [])
                    if safe_int(frame, None) is not None
                )
            target_frame = self.nearest_frame_value(clicked_frames or selected_frames, self.current_frame) or self.current_frame

            if names:
                self.active_manual_track_name = str(clicked_segment.get("manual_track_name", sorted(names)[0]))
            manual_rows = self.manual_track_rows()
            if not manual_rows.empty and names:
                frame_values = pd.to_numeric(manual_rows.get("manual_frame_aligned"), errors="coerce").round().astype("Int64")
                mask = manual_rows["manual_track_name"].astype(str).isin(names) & frame_values.isin(selected_frames)
                selected_manual_rows = manual_rows[mask]
                self.selected_manual_keys = {self.manual_point_key(row) for _, row in selected_manual_rows.iterrows()}
            else:
                self.selected_manual_keys = set()
            for name in names - set(self.selected_manual_names()):
                self.selected_manual_keys.add((name, min(selected_frames) if selected_frames else int(target_frame), None))
            self.selected_manual_whole_track_names = set()
            self.active_manual_frame = int(target_frame)
            self.selected_track_ids = set(display_auto_ids)
            self.active_track_id = min(display_auto_ids) if display_auto_ids else None
            self.active_uid = None
            self.selected_uids = set()
            if self.active_track_id is not None:
                auto = self.row_for_track_frame(int(self.active_track_id), int(target_frame))
                self.active_uid = str(auto.get("_review_uid")) if auto is not None else None
                self.selected_uids = {self.active_uid} if self.active_uid else set()
            self._match_linked_auto_ids.clear()
            self._match_linked_manual_names.clear()

            self._match_selection_sync_guard = True
            try:
                self.set_selection_id_edit_text()
            finally:
                self._match_selection_sync_guard = False
            self.set_match_binding_fields_exact(auto_ids, names, selected_frames)
            self.update_match_position_controls_from_binding_selection()
            scroll_item = self.manual_binding_table.item(current_row, 0)
            if scroll_item is not None:
                self.manual_binding_table.scrollToItem(scroll_item, QTableWidget.ScrollHint.PositionAtCenter)

            mpv_pending = self.mpv_gl_playback_enabled() and self.mpv_available
            self._binding_navigation_refresh_frame = int(target_frame) if mpv_pending else None
            self.sync_video_to_frame(int(target_frame), update_panels=False)
            if not mpv_pending:
                self.refresh_sidebars_after_binding_navigation(snapshot)
                self._binding_navigation_snapshot = None
            self.set_match_binding_fields_exact(auto_ids, names, selected_frames)
        finally:
            self._binding_table_selection_active = False
            self._match_binding_pair_locked = True
            self._match_binding_field_context = snapshot
        # Run once after the current Qt selection event has fully unwound. This
        # defeats late generic-selection notifications from the navigation
        # refresh without polling or changing any other selection entry point.
        QTimer.singleShot(0, lambda value=generation: self.restore_match_binding_fields_from_context(value))

    @browse_selection
    def manual_frame_clicked(self, row_idx: int, col_idx: int) -> None:
        self.release_binding_table_field_source()
        self.release_id_input_user_ownership()
        modifiers = QApplication.keyboardModifiers()
        if modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return
        if len(self.manual_frame_table.selectionModel().selectedRows()) > 1:
            return
        item = self.manual_frame_table.item(row_idx, 0)
        if item is None:
            return
        self.active_manual_track_name = str(item.data(Qt.ItemDataRole.UserRole) or self.active_manual_track_name or "")
        frame = safe_int(item.data(Qt.ItemDataRole.UserRole + 1), None)
        uid = str(item.data(Qt.ItemDataRole.UserRole + 2) or "")
        point_order = safe_int(item.data(Qt.ItemDataRole.UserRole + 3), None)
        if frame is not None:
            self.active_manual_frame = int(frame)
            self.selected_track_ids = set()
            self.selected_uids = set()
            self.active_track_id = None
            self.active_uid = None
            self.selected_manual_keys = {(self.active_manual_track_name, int(frame), point_order)}
            self.selected_manual_whole_track_names = set()
            self.selection_indicator_prefer_manual = True
            self.set_manual_id_edit_text()
            self.set_range_to_selected_manual()
            key = (self.active_manual_track_name, int(frame), point_order)
            self.request_selection_indicator(int(frame), target=self.selection_indicator_target_for_manual_key(key))
            self.sync_video_to_frame(int(frame), update_panels=True)
        header = self.manual_frame_table.horizontalHeaderItem(col_idx)
        if header is not None and header.text() == "matched_auto_id" and uid:
            self.select_uid(uid, jump=True)

    @browse_selection
    def manual_frame_selection_changed(self) -> None:
        if self._table_updating or not hasattr(self, "manual_frame_table"):
            return
        if self.manual_frame_table.hasFocus():
            self.release_binding_table_field_source()
            self.release_id_input_user_ownership()
        old_keys = set(self.selected_manual_keys)
        marker = self.consume_table_added_selection(self.manual_frame_table)
        rows = self.manual_frame_table.selectionModel().selectedRows()
        if not rows:
            self.clear_selection_indicator()
            return
        keys: set[tuple[str, int | None, int | None]] = set()
        for model_index in rows:
            item = self.manual_frame_table.item(model_index.row(), 0)
            if item is None:
                continue
            name = str(item.data(Qt.ItemDataRole.UserRole) or self.active_manual_track_name or "")
            frame = safe_int(item.data(Qt.ItemDataRole.UserRole + 1), None)
            point_order = safe_int(item.data(Qt.ItemDataRole.UserRole + 3), None)
            if name and frame is not None:
                keys.add((name, int(frame), point_order))
        if not keys:
            self.clear_selection_indicator()
            return
        added_keys = keys - old_keys
        active_index = rows[-1]
        marker_key = marker.get("manual_key") if marker else None
        if marker_key in keys:
            for model_index in rows:
                item = self.manual_frame_table.item(model_index.row(), 0)
                if item is None:
                    continue
                candidate = (
                    str(item.data(Qt.ItemDataRole.UserRole) or self.active_manual_track_name or ""),
                    safe_int(item.data(Qt.ItemDataRole.UserRole + 1), None),
                    safe_int(item.data(Qt.ItemDataRole.UserRole + 3), None),
                )
                if candidate == marker_key:
                    active_index = model_index
                    break
        elif added_keys:
            for model_index in reversed(rows):
                item = self.manual_frame_table.item(model_index.row(), 0)
                if item is None:
                    continue
                candidate = (
                    str(item.data(Qt.ItemDataRole.UserRole) or self.active_manual_track_name or ""),
                    safe_int(item.data(Qt.ItemDataRole.UserRole + 1), None),
                    safe_int(item.data(Qt.ItemDataRole.UserRole + 3), None),
                )
                if candidate in added_keys:
                    active_index = model_index
                    break
        self.selected_track_ids = set()
        self.selected_uids = set()
        self.active_track_id = None
        self.active_uid = None
        self.selected_manual_keys = keys
        self.selected_manual_whole_track_names = set()
        last_item = self.manual_frame_table.item(active_index.row(), 0)
        active_key: tuple[str, int | None, int | None] | None = None
        if last_item is not None:
            self.active_manual_track_name = str(last_item.data(Qt.ItemDataRole.UserRole) or self.active_manual_track_name or "")
            self.active_manual_frame = safe_int(last_item.data(Qt.ItemDataRole.UserRole + 1), self.current_frame)
            active_key = (
                self.active_manual_track_name,
                self.active_manual_frame,
                safe_int(last_item.data(Qt.ItemDataRole.UserRole + 3), None),
            )
        self.selection_indicator_prefer_manual = True
        self.set_manual_id_edit_text()
        self.set_range_to_selected_manual()
        self.update_selected_info()
        if added_keys or marker_key in keys:
            self.schedule_selection_indicator(
                self.active_manual_frame or self.current_frame,
                target=self.selection_indicator_target_for_manual_key(active_key) if active_key is not None else None,
            )
        else:
            self.clear_selection_indicator()
        self.refresh_display()
