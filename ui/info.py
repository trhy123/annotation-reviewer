from __future__ import annotations
from app.i18n import tr
from PySide6.QtWidgets import QSplitter, QTableWidget, QAbstractScrollArea, QHeaderView, QVBoxLayout, QHBoxLayout, QWidget, QLabel, QPushButton, QSizePolicy, QStackedLayout
from ui.widgets import QTextEdit
from PySide6.QtCore import Qt
from core.reviewer_core import safe_float
from typing import Any
import math
import pandas as pd


def set_info_text(widget: QTextEdit, text: str) -> None:
    text=tr(text)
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
                parts.append(f"{tr(label)}={value}")
        return "; ".join(parts)

    def update_selected_info(self) -> None:
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            track = lab.focused_id()
            row = next((r for r in lab.rows(self.current_frame) if r.get('_preview_key') == lab.focus_key), None)
            owner = lab.source.readers.get(lab.focus_key[1]) if lab.focus_key and lab.focus_key[0] == 'post' else None
            identity = tr('Postprocess ID {v0} · Run {v1}', v0=(track), v1=(owner.result.get('request_id', '?'))) if owner else tr('Raw ID {v0}', v0=(track))
            set_info_text(self.id_info, tr('{v0} preview · edits target the selected source\n', v0=(lab.view))
                          + (tr('Selected: {v0}', v0=(identity)) if track is not None else 'Click a box to inspect; all boxes remain visible.'))
            set_info_text(self.row_detail, lab.summary(row) if row is not None else '')
            return
        if self.hive_selected:
            self.update_id_color_button()
            point = self.marker_reference_point('hive')
            if point is not None:
                x, y, frame = point
                set_info_text(self.id_info, tr('Hive\nx_px: {v0:.1f}\ny_px: {v1:.1f}\nFrame: {v2}', v0=x, v1=y, v2=frame))
            else:
                set_info_text(self.id_info, tr('Hive is not set.'))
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
                    selected_points.append(tr('{v0} frame {v1}', v0=(key[0]), v1=(key[1] if key[1] is not None else '-')))
                    continue
                if field_point is None:
                    field_point = point
                if not first_class:
                    first_class = str(point.get("class", "")).strip()
                selected_points.append(
                    tr('{v0} frame {v1} {v2} x={v3:.1f} y={v4:.1f}', v0=(key[0]), v1=(key[1]), v2=(point.get('class', '')), v3=(safe_float(point.get('x'), math.nan)), v4=(safe_float(point.get('y'), math.nan)))
                )
            if field_point is None and self.selected_manual_keys:
                field_point = self.manual_point_from_key(sorted(self.selected_manual_keys, key=lambda item: (str(item[0]), -1 if item[1] is None else int(item[1]), -1 if item[2] is None else int(item[2])))[0])
            self.fill_fields_from_manual_point(field_point)
            set_info_text(self.id_info, tr('Selected manual points: {v0}\n\n', v0=(len(self.selected_manual_keys))) + "\n".join(selected_points[:24]))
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
        box_count_text = tr('Selected boxes: {v0}', v0=(self._selected_box_count))
        total_frames = max(1, int(self.session.max_frame))
        summary_key = (self.session.navigation_revision, frozenset(self.selected_track_ids), total_frames,
                       tuple(self.session.analysis_ranges()))
        if len(self.selected_track_ids) > 24:
            self._selected_info_summary_text = tr('Selected IDs: {v0}', v0=(len(self.selected_track_ids)))
            self._selected_info_summary_key = None
        elif getattr(self, '_selected_info_summary_key', None) != summary_key:
            summary_chunks = []
            for tid in sorted(self.selected_track_ids):
                summary = self.session.track_summary(tid)
                pct = float(summary["frame_count"]) / float(total_frames) * 100.0
                summary_chunks.append(
                    "\n".join(
                        [
                            tr('ID: {v0}    class: {v1}', v0=(summary['display_id']), v1=(summary['classes'])),
                            *([tr('Label: {v0}', v0=label.replace(r'\n', '\n'))]
                              if (label := self.session.working_track_labels.get(tid)) else []),
                            tr('frames count: {v0}/{v1} ({v2:.1f}%)', v0=(summary['frame_count']), v1=(total_frames), v2=(pct)),
                            tr('outside analysis window: {v0}', v0=tr(summary['crosses_analysis_window'])),
                            tr('has gap: {v0}', v0=tr(summary['has_gap'])),
                            tr('ranges: {v0}', v0=(summary['ranges_text'])),
                        ]
                    )
                )
            self._selected_info_summary_text = "\n\n".join(summary_chunks)
            self._selected_info_summary_key = summary_key
        manual_text = ""
        if self.selected_manual_keys:
            manual_text = tr('\n\nSelected manual points: {v0}\n', v0=(len(self.selected_manual_keys))) + ", ".join(self.selected_manual_names()[:16])
        set_info_text(self.id_info, box_count_text + ("\n\n" + self._selected_info_summary_text if self._selected_info_summary_text else "") + manual_text)
        row = self.current_active_row()
        if row is not None:
            set_info_text(self.row_detail, "\n".join(f"{tr(col)}: {row.get(col)}" for col in row.index if not str(col).startswith("_")))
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
