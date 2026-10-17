from __future__ import annotations
from PySide6.QtWidgets import QSplitter, QTextEdit, QTableWidget, QAbstractScrollArea, QHeaderView, QVBoxLayout, QHBoxLayout, QWidget, QLabel, QPushButton, QSizePolicy, QStackedLayout
from PySide6.QtCore import Qt
from core.reviewer_core import safe_float
from typing import Any
import math
import pandas as pd


def set_info_text(widget: QTextEdit, text: str) -> None:
    if widget.toPlainText() != text:
        widget.setPlainText(text)


class InfoMixin:
    def metadata_summary(self) -> str:
        parts = []
        meta = self.session.metadata
        for label, key in [
            ("bout", "bout_id"),
            ("fps", "fps"),
            ("scale", "scale_px_per_cm"),
            ("capture", "capture_frame"),
            ("start", "analysis_start_frame"),
            ("end", "analysis_end_frame"),
            ("hive_x", "nest_x_px"),
            ("hive_y", "nest_y_px"),
        ]:
            value = meta.get(key, "")
            if str(value).strip() and str(value).strip().lower() != "nan":
                parts.append(f"{label}={value}")
        return "; ".join(parts)

    def update_selected_info(self) -> None:
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None and lab.active():
            track = lab.focused_id()
            row = next((r for r in lab.rows(self.current_frame) if r.get('_preview_key') == lab.focus_key), None)
            owner = lab.source.readers.get(lab.focus_key[1]) if lab.focus_key and lab.focus_key[0] == 'post' else None
            identity = f"Postprocess ID {track} · Run {owner.result.get('request_id', '?')}" if owner else f'Raw ID {track}'
            set_info_text(self.id_info, f'{lab.view} preview · edits target the selected source\n'
                          + (f'Selected: {identity}' if track is not None else 'Click a box to inspect; all boxes remain visible.'))
            set_info_text(self.row_detail, lab.summary(row) if row is not None else '')
            return
        if self.hive_selected:
            self.update_id_color_button()
            hx = self.session.working_hive_x_px
            hy = self.session.working_hive_y_px
            if hx is None or hy is None:
                set_info_text(self.id_info, "Hive: not specified\nClick Hive, then click the image to set it.")
            else:
                set_info_text(self.id_info, f"Hive point\nx_px: {hx:.1f}\ny_px: {hy:.1f}")
            set_info_text(self.row_detail, "")
            return
        if self.selected_manual_keys and not self.selected_track_ids:
            self.update_id_color_button()
            self.set_selection_id_edit_text()
            selected_points = []
            current_points = self.manual_points_by_frame.get(int(self.current_frame), [])
            current_by_key = {self.manual_point_key(point): point for point in current_points}
            first_class = ""
            field_point: dict[str, Any] | None = None
            for key in sorted(self.selected_manual_keys, key=lambda item: (str(item[0]), -1 if item[1] is None else int(item[1]), -1 if item[2] is None else int(item[2]))):
                point = current_by_key.get(key)
                if point is None:
                    selected_points.append(f"{key[0]} frame {key[1] if key[1] is not None else '-'}")
                    continue
                if field_point is None:
                    field_point = point
                if not first_class:
                    first_class = str(point.get("class", "")).strip()
                selected_points.append(
                    f"{key[0]} frame {key[1]} {point.get('class', '')} "
                    f"x={safe_float(point.get('x'), math.nan):.1f} y={safe_float(point.get('y'), math.nan):.1f}"
                )
            if field_point is None and self.selected_manual_keys:
                field_point = self.manual_point_from_key(sorted(self.selected_manual_keys, key=lambda item: (str(item[0]), -1 if item[1] is None else int(item[1]), -1 if item[2] is None else int(item[2])))[0])
            self.fill_fields_from_manual_point(field_point)
            set_info_text(self.id_info, f"Selected manual points: {len(self.selected_manual_keys)}\n\n" + "\n".join(selected_points[:24]))
            set_info_text(self.row_detail, "Manual trajectory point selection")
            return
        if not self.selected_track_ids:
            self.update_id_color_button()
            self.set_id_edit_text(set())
            set_info_text(self.id_info, "No selected ID.")
            set_info_text(self.row_detail, "")
            return
        self.set_selection_id_edit_text()
        count_key = (self.session.navigation_revision, frozenset(self.selected_track_ids))
        if getattr(self, '_selected_box_count_key', None) != count_key:
            self._selected_box_count = sum(len(self.session.track_index.get(tid, ())) for tid in self.selected_track_ids)
            self._selected_box_count_key = count_key
        box_count_text = f"Selected boxes: {self._selected_box_count}"
        total_frames = max(1, int(self.session.max_frame))
        summary_key = (self.session.navigation_revision, frozenset(self.selected_track_ids), total_frames,
                       self.session.working_analysis_start_frame, self.session.effective_analysis_end())
        if len(self.selected_track_ids) > 24:
            self._selected_info_summary_text = f"Selected IDs: {len(self.selected_track_ids)}"
            self._selected_info_summary_key = None
        elif getattr(self, '_selected_info_summary_key', None) != summary_key:
            summary_chunks = []
            for tid in sorted(self.selected_track_ids):
                summary = self.session.track_summary(tid)
                pct = float(summary["frame_count"]) / float(total_frames) * 100.0
                summary_chunks.append(
                    "\n".join(
                        [
                            f"ID: {summary['display_id']}    class: {summary['classes']}",
                            f"frames count: {summary['frame_count']}/{total_frames} ({pct:.1f}%)",
                            f"outside analysis window: {summary['crosses_analysis_window']}",
                            f"has gap: {summary['has_gap']}",
                            f"ranges: {summary['ranges_text']}",
                        ]
                    )
                )
            self._selected_info_summary_text = "\n\n".join(summary_chunks)
            self._selected_info_summary_key = summary_key
        manual_text = ""
        if self.selected_manual_keys:
            manual_text = f"\n\nSelected manual points: {len(self.selected_manual_keys)}\n" + ", ".join(self.selected_manual_names()[:16])
        set_info_text(self.id_info, box_count_text + ("\n\n" + self._selected_info_summary_text if self._selected_info_summary_text else "") + manual_text)
        row = self.current_active_row()
        if row is not None:
            set_info_text(self.row_detail, "\n".join(f"{col}: {row.get(col)}" for col in row.index if not str(col).startswith("_")))
            self.fill_fields_from_row(row)
            self.update_change_preview()
        else:
            set_info_text(self.row_detail, "")
        self.update_id_color_button()

    def _build_information_area(self):
        info_split = QSplitter(Qt.Orientation.Horizontal)
        self.id_info = QTextEdit()
        self.id_info.setReadOnly(True)
        self.row_detail = QTextEdit()
        self.row_detail.setReadOnly(True)
        info_split.addWidget(self.id_info)
        info_split.addWidget(self.row_detail)
        info_split.setStretchFactor(0, 1)
        info_split.setStretchFactor(1, 1)
        return info_split
