from __future__ import annotations
from ui.browse_history import browse_selection
from PySide6.QtWidgets import QSplitter, QTextEdit, QTableWidget, QAbstractScrollArea, QHeaderView, QVBoxLayout, QHBoxLayout, QWidget, QLabel, QPushButton, QSizePolicy, QStackedLayout
from PySide6.QtCore import Qt
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QTableWidget
from PySide6.QtWidgets import QTableWidgetItem
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import display_track_id
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_int
from typing import Any
from typing import Iterable
import pandas as pd
import re
from ui.tables import apply_table_item_alignment, configure_table_headers


class DataIdsMixin:
    def compact_values_text(self, values: Iterable[Any], *, numeric_ranges: bool = False) -> str:
        clean: list[str] = []
        nums: list[int] = []
        for value in values:
            if pd.isna(value):
                continue
            text = str(value).strip()
            if not text or text.lower() in {"nan", "none"}:
                continue
            if numeric_ranges:
                number = safe_int(text, None)
                if number is not None:
                    nums.append(int(number))
                    continue
            clean.append(text)
        if numeric_ranges and nums:
            numeric_text = ranges_to_text(contiguous_ranges(nums))
            extra = sorted(set(clean))
            return ", ".join([part for part in [numeric_text, ", ".join(extra)] if part])
        return ", ".join(sorted(set(clean), key=lambda x: (safe_int(x, 10**12), x)))

    def ids_class_bucket(self, class_text: str) -> str:
        parts = {part.strip().lower() for part in re.split(r"[,;/\s]+", str(class_text or "")) if part.strip()}
        if "hornet" in parts and "bee" not in parts:
            return "hornet"
        if "bee" in parts and "hornet" not in parts:
            return "bee"
        return "other"

    def populate_ids_section(self, table: QTableWidget, rows: list[dict[str, Any]], columns: list[str]) -> list[int]:
        table.setRowCount(len(rows))
        table.setColumnCount(len(columns))
        table.setHorizontalHeaderLabels(columns)
        configure_table_headers(table)
        selected_rows: list[int] = []
        for r, row in enumerate(rows):
            tid = safe_int(row.get("_track_id"), None)
            for c, col in enumerate(columns):
                item = QTableWidgetItem(str(row.get(col, "")))
                if tid is not None:
                    item.setData(Qt.ItemDataRole.UserRole, int(tid))
                apply_table_item_alignment(item, col)
                table.setItem(r, c, item)
            if tid is not None and int(tid) in self.selected_track_ids:
                selected_rows.append(r)
        self.select_table_rows(table, selected_rows)
        if selected_rows:
            item = table.item(selected_rows[0], 0)
            if item is not None:
                table.scrollToItem(item, QTableWidget.ScrollHint.PositionAtCenter)
        return selected_rows

    def update_ids_table(self) -> None:
        if not hasattr(self, "ids_tables"):
            return
        key = (self.session.navigation_revision, frozenset(self.selected_track_ids))
        if getattr(self, "_ids_table_refresh_key", None) == key:
            return
        self._table_updating = True
        df = self.session.working_df
        columns = ["class", "ID(track_id)", "frame", "manual_track_name", "raw_track_id"]
        if df.empty or "track_id" not in df.columns:
            for table in self.ids_tables.values():
                table.setRowCount(0)
                table.setColumnCount(len(columns))
                table.setHorizontalHeaderLabels(columns)
                configure_table_headers(table)
            if hasattr(self, "ids_other_group"):
                self.ids_other_group.setVisible(False)
            self._table_updating = False
            self._ids_table_refresh_key = key
            return
        work = df.copy()
        work["_track_sort"] = pd.to_numeric(work.get("track_id"), errors="coerce")
        work = work[work["_track_sort"].notna()].copy()
        work["_track_sort"] = work["_track_sort"].astype(int)
        groups = sorted(work.groupby("_track_sort", sort=True), key=lambda item: int(item[0]))
        bucket_rows: dict[str, list[dict[str, Any]]] = {"hornet": [], "bee": [], "other": []}
        for tid, group in groups:
            frames = pd.to_numeric(group.get("frame"), errors="coerce").dropna().astype(int).tolist()
            class_text = self.compact_values_text(group.get("class", pd.Series(dtype=str)).tolist())
            manual_values: list[Any] = []
            for manual_col in ["manual_track_name", "manual_identity"]:
                if manual_col in group.columns:
                    manual_values.extend(group.get(manual_col, pd.Series(dtype=str)).tolist())
            manual_text = self.compact_values_text(manual_values)
            raw_text = self.compact_values_text(group.get("raw_track_id", pd.Series(dtype=str)).tolist(), numeric_ranges=True) if "raw_track_id" in group.columns else ""
            row = {
                "_track_id": int(tid),
                "class": class_text,
                "ID(track_id)": display_track_id(int(tid)),
                "frame": ranges_to_text(contiguous_ranges(frames)),
                "manual_track_name": manual_text,
                "raw_track_id": raw_text,
            }
            bucket_rows[self.ids_class_bucket(class_text)].append(row)
        for bucket, table in self.ids_tables.items():
            self.populate_ids_section(table, bucket_rows.get(bucket, []), columns)
        if hasattr(self, "ids_other_group"):
            self.ids_other_group.setVisible(bool(bucket_rows["other"]))
        self._table_updating = False
        self._ids_table_refresh_key = key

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
        ctrl = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
        added_selection = True
        self.selected_manual_keys = set()
        self.selected_manual_whole_track_names = set()
        if ctrl:
            if int(tid) in self.selected_track_ids:
                self.selected_track_ids.remove(int(tid))
                added_selection = False
            else:
                self.selected_track_ids.add(int(tid))
                added_selection = True
            if not self.selected_track_ids:
                self.clear_selection()
                return
            self.active_track_id = int(tid) if added_selection else sorted(self.selected_track_ids)[0]
        else:
            self.selected_track_ids = {int(tid)}
            self.active_track_id = int(tid)
        self.active_uid = None
        self.selected_uids = self.selected_uids_for_frame(self.current_frame)
        self.selection_indicator_prefer_manual = False
        self.hive_selected = False
        if hasattr(self, "hive_btn"):
            self.hive_btn.setChecked(False)
        self.sync_range_after_id_selection()
        target_tid = int(self.active_track_id if self.active_track_id is not None else tid)
        frames = self.session.track_frames(target_tid, kept_only=False)
        target = self.current_frame if self.current_frame in frames else (self.nearest_frame_value(frames, self.current_frame) or self.current_frame)
        if added_selection:
            self.request_selection_indicator(int(target))
        else:
            self.clear_selection_indicator()
        self.sync_video_to_frame(int(target), update_panels=True)

    def _build_ids_tab(self):
        self.ids_table_widget = QWidget()
        ids_layout = QVBoxLayout(self.ids_table_widget)
        ids_layout.setContentsMargins(4, 4, 4, 4)
        self.ids_splitter = QSplitter(Qt.Orientation.Vertical)
        self.ids_hornet_group, self.ids_hornet_table = self.create_ids_section("Hornet IDs")
        self.ids_bee_group, self.ids_bee_table = self.create_ids_section("Bee IDs")
        self.ids_other_group, self.ids_other_table = self.create_ids_section("Other IDs")
        self.ids_tables = {
            "hornet": self.ids_hornet_table,
            "bee": self.ids_bee_table,
            "other": self.ids_other_table,
        }
        self.ids_table = self.ids_hornet_table
        for group in [self.ids_hornet_group, self.ids_bee_group, self.ids_other_group]:
            self.ids_splitter.addWidget(group)
        self.ids_splitter.setStretchFactor(0, 1)
        self.ids_splitter.setStretchFactor(1, 2)
        self.ids_splitter.setStretchFactor(2, 1)
        self.ids_other_group.setVisible(False)
        ids_layout.addWidget(self.ids_splitter)
