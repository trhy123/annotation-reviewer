from __future__ import annotations
from app.i18n import tr
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QSizePolicy, QHeaderView, QAbstractScrollArea
from ui.widgets import PlaybackButton, QPushButton, QLabel
from ui.widgets import QTableWidget
from PySide6.QtCore import QItemSelection, QItemSelectionModel
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from ui.widgets import QTableWidget
from PySide6.QtWidgets import QTableWidgetItem
from ui.match_helpers import actual_data_segment_position
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import display_track_id
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
import math
import numpy as np
import pandas as pd
from ui.tables import TABLE_DUPLICATE_FRAME_ROLE, apply_table_item_alignment, configure_table_headers, apply_configured_table_sort


class DataSelected_IdMixin:
    def manual_segments(self) -> list[dict[str, Any]]:
        rows = self.manual_track_rows(self.active_manual_track_name)
        if rows.empty:
            return []
        runs, resolution_gaps = self.manual_source_continuity_runs(rows)
        runs = sorted((sorted(run) for run in runs if run), key=lambda run: (int(run[0]), int(run[-1])))
        frames = sorted({frame for run in runs for frame in run})
        min_frame = max(1, int(self.session.min_frame))
        max_frame = max(min_frame, int(self.session.max_frame))
        if not frames:
            return [{"kind": "gap", "start": min_frame, "end": max_frame}]
        segments: list[dict[str, Any]] = []
        cursor = min_frame
        seen_data = False
        for run in runs:
            start = max(min_frame, int(run[0]))
            end = min(max_frame, int(run[-1]))
            if start > max_frame or end < min_frame:
                continue
            if cursor < start:
                kind = "before" if not seen_data else "gap"
                segments.append({"kind": kind, "start": cursor, "end": start - 1})
            run_resolution_gaps = [gap for gap in resolution_gaps if start <= int(gap[0]) and int(gap[1]) <= end]
            segments.append({"kind": "data", "start": start, "end": end, "actual_frames": run, "resolution_gaps": run_resolution_gaps})
            seen_data = True
            cursor = end + 1
        if cursor <= max_frame:
            segments.append({"kind": "after", "start": cursor, "end": max_frame})
        return [segment for segment in segments if int(segment["start"]) <= int(segment["end"])]

    def manual_source_continuity_runs(self, rows: pd.DataFrame) -> tuple[list[list[int]], list[tuple[int, int]]]:
        if rows.empty:
            return [], []
        work = rows.copy()
        work["_aligned"] = pd.to_numeric(work.get("manual_frame_aligned"), errors="coerce")
        source_column = next(
            (column for column in ["frame_reverse_abs", "tracker_frame", "source_frame"] if column in work.columns and pd.to_numeric(work[column], errors="coerce").notna().any()),
            None,
        )
        work["_source"] = pd.to_numeric(work[source_column], errors="coerce") if source_column else pd.to_numeric(work.get("point_order"), errors="coerce")
        work = work.dropna(subset=["_aligned"]).sort_values(["point_order", "_aligned"], kind="mergesort")
        records = [(int(round(row["_aligned"])), safe_float(row.get("_source"), math.nan)) for _, row in work.iterrows()]
        if not records:
            return [], []
        trk_fps = safe_float(self.manual_metadata.get("trk_fps"), self.session.fps)
        video_fps = max(0.001, float(self.session.fps or 25.0))
        fallback_step = max(1, int(round(video_fps / trk_fps))) if math.isfinite(trk_fps) and trk_fps > 0 else 1
        fallback_limit = max(1, int(math.ceil(fallback_step * 1.5)))
        runs: list[list[int]] = [[records[0][0]]]
        resolution_gaps: list[tuple[int, int]] = []
        for (previous_frame, previous_source), (frame, source) in zip(records, records[1:]):
            aligned_gap = abs(int(frame) - int(previous_frame))
            if source_column and math.isfinite(previous_source) and math.isfinite(source):
                source_continuous = abs(float(source) - float(previous_source)) <= 1.01
            else:
                source_continuous = aligned_gap <= fallback_limit
            if source_continuous:
                runs[-1].append(int(frame))
                if aligned_gap > 1:
                    start, end = sorted((int(previous_frame), int(frame)))
                    resolution_gaps.append((start + 1, end - 1))
            else:
                runs.append([int(frame)])
        normalised_runs = sorted(
            [sorted(set(run)) for run in runs if run],
            key=lambda run: (int(run[0]), int(run[-1])),
        )
        return normalised_runs, sorted(set(resolution_gaps))

    def sampled_manual_ranges_text(self, rows_or_frames: Any) -> str:
        if isinstance(rows_or_frames, pd.DataFrame):
            runs, resolution_gaps = self.manual_source_continuity_runs(rows_or_frames)
            values = sorted({frame for run in runs for frame in run})
            groups = runs
        else:
            values = sorted({int(v) for v in (safe_int(frame, None) for frame in rows_or_frames) if v is not None})
            groups = []
        if not values:
            return ""
        if len(values) == 1:
            return str(values[0])
        if groups:
            parts: list[str] = []
            for group in groups:
                start, end = int(group[0]), int(group[-1])
                has_resolution_gap = any(
                    int(gap_start) <= end and int(gap_end) >= start
                    for gap_start, gap_end in resolution_gaps
                )
                text = f"{start}-{end}" if len(group) > 1 else str(start)
                parts.append(f"({text})" if has_resolution_gap else text)
            return ", ".join(parts)
        diffs = [b - a for a, b in zip(values[:-1], values[1:]) if b > a]
        if not diffs:
            return str(values[0])
        normal_gap = int(round(float(np.median(np.asarray(diffs, dtype=np.float32)))))
        if normal_gap <= 1:
            return ranges_to_text(contiguous_ranges(values))
        split_gap = max(normal_gap + 1, int(math.ceil(normal_gap * 1.75)))
        groups: list[list[int]] = []
        current = [values[0]]
        for prev, curr in zip(values[:-1], values[1:]):
            if curr - prev <= split_gap:
                current.append(curr)
            else:
                groups.append(current)
                current = [curr]
        groups.append(current)
        parts = []
        for group in groups:
            if len(group) <= 1:
                parts.append(f"({group[0]})")
            else:
                parts.append(f"({group[0]}-{group[-1]})")
        return ", ".join(parts)

    def segment_label_text(self, segment: dict[str, Any], *, gap_index: int | None = None, gap_total: int | None = None) -> str:
        start = int(segment["start"])
        end = int(segment["end"])
        count = max(0, end - start + 1)
        kind = str(segment.get("kind", "gap"))
        if kind == "before":
            return f"Before {start}-{end} ({count})"
        if kind == "after":
            return f"After {start}-{end} ({count})"
        if gap_index is not None and gap_total is not None and gap_total > 0:
            return f"GAP [{gap_index}/{gap_total}] {start}-{end} ({count})"
        return f"GAP {start}-{end} ({count})"

    def manual_segment_for_frame(self, frame: int) -> dict[str, Any] | None:
        for segment in self.manual_segments():
            if int(segment["start"]) <= int(frame) <= int(segment["end"]):
                return segment
        return None

    def jump_manual_segment_edge(self, *, first: bool) -> None:
        rows = list(getattr(self, "_manual_binding_rows", []))
        if not rows:
            return
        selected = self.selected_binding_segments()
        segment = selected[0] if selected else next(
            (
                row
                for row in rows
                if any(
                    int(start) <= int(self.current_frame) <= int(end)
                    for start, end in row.get("frame_ranges", [])
                )
            ),
            rows[0],
        )
        frames = sorted(
            {
                int(frame)
                for start, end in segment.get("frame_ranges", [])
                for frame in range(int(start), int(end) + 1)
            }
            or {
                int(frame)
                for frame in segment.get("frames", [])
            }
        )
        if not frames:
            return
        self.sync_video_to_frame(
            int(frames[0] if first else frames[-1]),
            update_panels=True,
        )

    def select_adjacent_manual_segment(self, delta: int) -> None:
        rows = list(getattr(self, "_manual_binding_rows", []))
        if not rows or not hasattr(self, "manual_binding_table"):
            return
        selected_rows = sorted(
            {
                index.row()
                for index in self.manual_binding_table.selectionModel().selectedRows()
            }
        )
        if selected_rows:
            index = selected_rows[-1] if int(delta) > 0 else selected_rows[0]
        else:
            index = next(
                (
                    row_index
                    for row_index, row in enumerate(rows)
                    if any(
                        int(start) <= int(self.current_frame) <= int(end)
                        for start, end in row.get("frame_ranges", [])
                    )
                ),
                0,
            )
        index = max(0, min(len(rows) - 1, index + int(delta)))
        self.manual_binding_table.clearSelection()
        self.select_table_rows(self.manual_binding_table, [index])
        segment = rows[index]
        frames = sorted(
            {
                int(frame)
                for start, end in segment.get("frame_ranges", [])
                for frame in range(int(start), int(end) + 1)
            }
            or {
                int(frame)
                for frame in segment.get("frames", [])
            }
        )
        if frames:
            target = self.nearest_frame_value(frames, self.current_frame)
            self.sync_video_to_frame(
                int(target if target is not None else frames[0]),
                update_panels=True,
            )

    def range_should_follow_frame(self) -> bool:
        if not hasattr(self, "range_edit") or self.all_frames_check.isChecked():
            return False
        text = self.range_edit.text().strip()
        return (not text) or ("," not in text and "-" not in text)

    def row_for_track_frame(self, track_id: int | None, frame_id: int | None) -> pd.Series | None:
        if track_id is None or frame_id is None:
            return None
        indexes = self.session.frame_index.get(int(frame_id))
        if indexes is None or indexes.empty:
            return None
        tracks = pd.to_numeric(self.session.working_df.loc[indexes, 'track_id'], errors='coerce')
        matched_indexes = indexes[tracks.eq(int(track_id)).to_numpy()]
        if len(matched_indexes) == 0:
            return None
        if len(matched_indexes) == 1:
            return self.session.working_df.loc[matched_indexes[0]].copy()
        rows = self.session.frame_rows(int(frame_id), drawable_only=False)
        if rows.empty:
            return None
        matched = rows[pd.to_numeric(rows.get("track_id"), errors="coerce").eq(int(track_id))]
        if matched.empty:
            return None
        return matched.iloc[0]

    def row_for_selected_tracks_frame(self, frame_id: int) -> pd.Series | None:
        if not self.selected_track_ids:
            return None
        indexes = self.session.frame_index.get(int(frame_id))
        if indexes is None or indexes.empty:
            return None
        tracks = pd.to_numeric(self.session.working_df.loc[indexes, 'track_id'], errors='coerce')
        selected = tracks[tracks.isin(self.selected_track_ids)]
        if selected.empty:
            return None
        first = selected[selected.eq(selected.min())]
        if len(first) == 1:
            return self.session.working_df.loc[first.index[0]].copy()
        return self.row_for_track_frame(int(first.iloc[0]), frame_id)

    def active_track_segments(self) -> list[dict[str, Any]]:
        if self.active_track_id is None:
            return []
        min_frame = max(1, int(self.session.min_frame))
        max_frame = max(min_frame, int(self.session.max_frame))
        key = (id(self.session), self.session.navigation_revision, self.active_track_id, min_frame, max_frame)
        cached = getattr(self, '_active_track_segments_cache', None)
        if cached is not None and cached[0] == key:
            return cached[1]
        ranges = self.session.track_summary(self.active_track_id)['ranges']
        if not ranges:
            segments = [{"kind": "gap", "start": min_frame, "end": max_frame}]
            self._active_track_segments_cache = (key, segments)
            return segments
        segments: list[dict[str, Any]] = []
        cursor = min_frame
        seen_data = False
        for start, end in ranges:
            start = max(min_frame, int(start))
            end = min(max_frame, int(end))
            if cursor < start:
                kind = "before" if not seen_data else "gap"
                segments.append({"kind": kind, "start": cursor, "end": start - 1})
            segments.append({"kind": "data", "start": start, "end": end})
            seen_data = True
            cursor = end + 1
        if cursor <= max_frame:
            segments.append({"kind": "after", "start": cursor, "end": max_frame})
        segments = [seg for seg in segments if int(seg["start"]) <= int(seg["end"])]
        self._active_track_segments_cache = (key, segments)
        return segments

    def segment_index_for_frame(self, frame_id: int | None = None) -> int | None:
        segments = self.active_track_segments()
        if not segments:
            return None
        frame = int(frame_id or self.current_frame)
        for idx, segment in enumerate(segments):
            if int(segment["start"]) <= frame <= int(segment["end"]):
                return idx
        distances = [min(abs(frame - int(seg["start"])), abs(frame - int(seg["end"]))) for seg in segments]
        return int(np.argmin(distances)) if distances else None

    def segment_index_for_segments(self, segments: list[dict[str, Any]], frame_id: int | None = None) -> int | None:
        if not segments:
            return None
        frame = int(frame_id or self.current_frame)
        for idx, segment in enumerate(segments):
            if int(segment["start"]) <= frame <= int(segment["end"]):
                return idx
        distances = [min(abs(frame - int(seg["start"])), abs(frame - int(seg["end"]))) for seg in segments]
        return int(np.argmin(distances)) if distances else None

    def update_segment_position_label(self, segments: list[dict[str, Any]] | None = None, index: int | None = None) -> None:
        if not hasattr(self, "segment_position_label"):
            return
        segments = list(segments or [])
        if not segments:
            self.segment_position_label.setText(tr("0/0"))
            self.segment_position_label.adjustSize()
            return
        data_index, data_total = actual_data_segment_position(segments, self.current_frame)
        if data_index is None or data_total <= 0:
            self.segment_position_label.setText(tr("0/0"))
            self.segment_position_label.adjustSize()
            return
        self.segment_position_label.setText(tr('{v0}/{v1}', v0=(data_index + 1), v1=(data_total)))
        self.segment_position_label.adjustSize()

    def navigable_gap_segments(self) -> list[dict[str, Any]]:
        segments = self.manual_segments() if self.active_track_id is None and self.active_manual_track_name else self.active_track_segments()
        cached = getattr(self, '_navigable_gaps_cache', None)
        if cached is not None and cached[0] is segments:
            return cached[1]
        gaps: list[dict[str, Any]] = []
        for segment in segments:
            kind = str(segment.get("kind", ""))
            if kind in {"before", "after", "gap"}:
                gaps.append(dict(segment))
            if kind == "data":
                for start, end in segment.get("resolution_gaps", []):
                    gaps.append({"kind": "resolution_gap", "start": int(start), "end": int(end)})
        gaps = sorted(gaps, key=lambda item: (int(item["start"]), int(item["end"])))
        self._navigable_gaps_cache = (segments, gaps)
        return gaps

    def update_gap_navigation_button(self) -> None:
        if hasattr(self, "next_gap_btn"):
            self.next_gap_btn.setEnabled(bool(self.navigable_gap_segments()))

    def jump_next_gap(self) -> None:
        gaps = self.navigable_gap_segments()
        if not gaps:
            return
        current = int(self.current_frame)
        target = next((int(item["start"]) for item in gaps if int(item["start"]) > current), int(gaps[0]["start"]))
        self.sync_video_to_frame(target, update_panels=True)

    def bold_table_row(self, table: QTableWidget, row_index: int | None) -> None:
        if row_index is None or row_index < 0 or row_index >= table.rowCount():
            return
        for col in range(table.columnCount()):
            item = table.item(row_index, col)
            if item is None:
                continue
            font = item.font()
            font.setBold(True)
            item.setFont(font)

    def select_table_rows(self, table: QTableWidget, row_indices: list[int]) -> None:
        model = table.model()
        selection = table.selectionModel()
        rows = sorted(set(int(idx) for idx in row_indices if 0 <= int(idx) < table.rowCount()))
        ranges = QItemSelection()
        for start, end in contiguous_ranges(rows):
            ranges.select(model.index(start, 0), model.index(end, max(0, table.columnCount()-1)))
        selection.select(ranges, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
        current = table.currentItem()
        if rows and (current is None or current.row() not in rows):
            table.setCurrentItem(table.item(rows[0], 0), QItemSelectionModel.SelectionFlag.NoUpdate)

    def update_track_table_manual(self) -> None:
        name = str(self.active_manual_track_name or "").strip()
        if hasattr(self, "track_current_id_label"):
            self.track_current_id_label.setText(tr('Manual: {v0}', v0=(name or '-')))
        rows = self.manual_track_rows(name) if name else pd.DataFrame()
        original_count = len(rows)
        rows = self.filter_rows_for_view(rows,manual=True)
        self.update_filter_table_header(self.track_table,original_count,len(rows))
        cols = ["manual_track_name", "class", "manual_frame_aligned", "x", "y", "point_order", "interpolated", "match_status", "matched_auto_id", "matched_auto_id_class", "distance_px"]
        decorated: list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]] = []
        match_df = self.manual_match_df.copy() if not self.manual_match_df.empty else pd.DataFrame()
        segments_for_label: list[dict[str, Any]] = []
        if not rows.empty:
            rows = rows.copy()
            rows["_frame_sort"] = pd.to_numeric(rows.get("manual_frame_aligned"), errors="coerce")
            rows = rows.sort_values(["_frame_sort", "manual_track_name", "point_order"], kind="mergesort", na_position="last")
            segments = self.manual_segments()
            segments_for_label = segments
            gap_total = sum(1 for segment in segments if str(segment.get("kind")) == "gap")
            gap_index = 0
            resolution_total = sum(len(segment.get("resolution_gaps", [])) for segment in segments if str(segment.get("kind")) == "data")
            resolution_index = 0
            for segment in segments:
                if segment["kind"] != "data":
                    if str(segment.get("kind")) == "gap":
                        gap_index += 1
                        label = self.segment_label_text(segment, gap_index=gap_index, gap_total=gap_total)
                    else:
                        label = self.segment_label_text(segment)
                    decorated.append((label, None, segment))
                    continue
                seg_rows = rows[rows["_frame_sort"].between(int(segment["start"]), int(segment["end"]), inclusive="both")]
                resolution_by_end = {
                    int(end): (int(start), int(end)) for start, end in segment.get("resolution_gaps", [])
                }
                for _, row in seg_rows.iterrows():
                    frame = safe_int(row.get("manual_frame_aligned"), None)
                    resolution_range = resolution_by_end.get(int(frame) - 1) if frame is not None else None
                    if resolution_range is not None:
                        resolution_index += 1
                        res_segment = {"kind": "resolution_gap", "start": resolution_range[0], "end": resolution_range[1]}
                        count = int(res_segment["end"] - res_segment["start"] + 1)
                        decorated.append((f"resolution gap [{resolution_index}/{resolution_total}] {res_segment['start']}-{res_segment['end']} ({count})", None, res_segment))
                    match = pd.DataFrame()
                    if frame is not None and not match_df.empty:
                        mask = match_df["manual_track_name"].astype(str).eq(name) & pd.to_numeric(match_df["manual_frame_aligned"], errors="coerce").round().astype("Int64").eq(int(frame)).fillna(False)
                        match = match_df[mask]
                    mrow = match.iloc[0] if not match.empty else {}
                    uid = (
                        str(mrow.get("source_uid", "")).strip()
                        if isinstance(mrow, pd.Series)
                        else ""
                    )
                    decorated.append(
                        (
                            "",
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
                            },
                            segment,
                        )
                    )
        self.track_table.setRowCount(len(decorated))
        self.track_table.setColumnCount(len(cols))
        self.track_table.setHorizontalHeaderLabels(cols)
        configure_table_headers(self.track_table)
        selected_rows: list[int] = []
        current_item: QTableWidgetItem | None = None
        focus_row: int | None = None
        self.track_table.clearSpans()
        for r, (gap_text, row, segment) in enumerate(decorated):
            if row is None:
                item = QTableWidgetItem(gap_text)
                in_gap = bool(segment and int(segment["start"]) <= self.current_frame <= int(segment["end"]))
                edge_segment = bool(segment and segment.get("kind") in {"before", "after"})
                resolution_gap = bool(segment and segment.get("kind") == "resolution_gap")
                if resolution_gap:
                    item.setBackground(QColor(150, 220, 150))
                    item.setForeground(QColor(0, 70, 0))
                elif edge_segment:
                    item.setBackground(QColor(30, 95, 180) if not in_gap else QColor(20, 70, 145))
                    item.setForeground(QColor(255, 255, 255))
                else:
                    item.setBackground(QColor(180, 0, 0) if in_gap else QColor(220, 30, 30))
                    item.setForeground(QColor(255, 255, 255))
                self.track_table.setItem(r, 0, item)
                if cols:
                    self.track_table.setSpan(r, 0, 1, len(cols))
                self.track_table.setRowHeight(r, 18)
                if in_gap and current_item is None:
                    current_item = item
                    focus_row = r
                continue
            row_key = self.manual_point_key({"name": row.get("manual_track_name", ""), "frame": row.get("manual_frame_aligned"), "point_order": row.get("point_order")})
            for c, col in enumerate(cols):
                item = QTableWidgetItem(str(row.get(col, "")))
                item.setData(Qt.ItemDataRole.UserRole, str(row.get("manual_track_name", "")))
                item.setData(Qt.ItemDataRole.UserRole + 1, None)
                item.setData(Qt.ItemDataRole.UserRole + 2, safe_int(row.get("manual_frame_aligned"), None))
                item.setData(Qt.ItemDataRole.UserRole + 3, safe_int(row.get("point_order"), None))
                item.setData(Qt.ItemDataRole.UserRole + 4, "manual")
                item.setData(Qt.ItemDataRole.UserRole + 5, str(row.get("_uid", "")))
                apply_table_item_alignment(item, col)
                self.track_table.setItem(r, c, item)
            if self.should_select_manual_table_row(row_key):
                selected_rows.append(r)
            if safe_int(row.get("manual_frame_aligned"), None) == int(self.current_frame) and current_item is None:
                current_item = self.track_table.item(r, 0)
                focus_row = r
        self.update_segment_position_label(segments_for_label, self.segment_index_for_segments(segments_for_label, self.current_frame))
        self.update_gap_navigation_button()
        self.bold_table_row(self.track_table, focus_row)
        self.select_table_rows(self.track_table, selected_rows)
        apply_configured_table_sort(self.track_table)
        if current_item is not None and len(selected_rows) <= 1:
            self.track_table.setCurrentItem(current_item, QItemSelectionModel.SelectionFlag.NoUpdate)
            self.track_table.scrollToItem(current_item, QTableWidget.ScrollHint.PositionAtCenter)

    def update_track_table_focus(self) -> None:
        # Table contents stay unchanged while browsing; only focus follows time.
        for item in self._track_table_focused_items:
            font = item.font()
            font.setBold(False)
            item.setFont(font)
        previous_gap = self._track_table_focused_gap
        if previous_gap is not None:
            item, segment = previous_gap
            edge = segment["kind"] in {"before", "after"}
            item.setBackground(QColor(30, 95, 180) if edge else QColor(220, 30, 30))
        self._track_table_focused_gap = None
        selected = self._track_table_frame_items.get(int(self.current_frame), [])
        current_item = selected[0] if selected else None
        if current_item is None:
            for item, segment in self._track_table_gap_items:
                if int(segment["start"]) <= self.current_frame <= int(segment["end"]):
                    edge = segment["kind"] in {"before", "after"}
                    item.setBackground(QColor(20, 70, 145) if edge else QColor(180, 0, 0))
                    self._track_table_focused_gap = (item, segment)
                    current_item = item
                    break
        if len(self.selected_uids) > 1:
            selection_rows = [r for r in range(self.track_table.rowCount())
                              if self.track_table.item(r, 0) is not None
                              and str(self.track_table.item(r, 0).data(Qt.ItemDataRole.UserRole) or '') in self.selected_uids]
        else:
            selection_rows = [item.row() for item in selected]
        self.select_table_rows(self.track_table, selection_rows)
        segments = self._track_table_segments
        self.update_segment_position_label(segments, self.segment_index_for_segments(segments, self.current_frame))
        if hasattr(self, "next_gap_btn"):
            self.next_gap_btn.setEnabled(bool(self._track_table_gap_items))
        self._track_table_focused_items = []
        if current_item is not None:
            self.bold_table_row(self.track_table, current_item.row())
            self._track_table_focused_items = [
                item for col in range(self.track_table.columnCount())
                if (item := self.track_table.item(current_item.row(), col)) is not None
            ]
            if len(selection_rows) <= 1 and len(self.selected_track_ids) <= 1:
                self.track_table.setCurrentItem(current_item, QItemSelectionModel.SelectionFlag.NoUpdate)
                self.track_table.scrollToItem(current_item, QTableWidget.ScrollHint.PositionAtCenter)

    def update_track_table(self) -> None:
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            from ui.preview_tables import update_track
            update_track(self, lab)
            return
        self._preview_track_key = None
        self.track_table_dirty = False
        self._table_updating = True
        key = (self.session.navigation_revision, self.active_track_id,
               self.session.min_frame, self.session.max_frame,
               len(self._continuous_steps), len(self._continuous_redo_steps),getattr(self,'_filter_revision',0))
        if self.active_track_id is not None and getattr(self, "_track_table_refresh_key", None) == key:
            self.update_track_table_focus()
            self._table_updating = False
            return
        self._track_table_refresh_key = None
        self._track_table_focused_items = []
        self._track_table_focused_gap = None
        self._track_table_frame_items = {}
        self._track_table_gap_items = []
        self.track_table.clearSelection()
        self.track_table.clearSpans()
        if self.active_track_id is None:
            if self.active_manual_track_name and self.selected_manual_keys:
                self.update_track_table_manual()
                self._table_updating = False
                return
            if hasattr(self, "track_current_id_label"):
                self.track_current_id_label.setText(tr("ID: -"))
            self.update_filter_table_header(self.track_table,0,0)
            self.update_segment_position_label([], None)
            self.update_gap_navigation_button()
            self.track_table.setRowCount(0)
            self.track_table.setColumnCount(0)
            self._table_updating = False
            return
        rows = self.session.track_rows(self.active_track_id, kept_only=False)
        if rows.empty:
            self.update_filter_table_header(self.track_table,0,0)
            if hasattr(self, "track_current_id_label"):
                self.track_current_id_label.setText(tr('ID: {v0}', v0=(display_track_id(self.active_track_id))))
            self.update_segment_position_label([], None)
            self.update_gap_navigation_button()
            self.track_table.setRowCount(0)
            self.track_table.setColumnCount(0)
            self._table_updating = False
            return
        original_count = len(rows)
        rows = self.filter_rows_for_view(rows)
        self.update_filter_table_header(self.track_table,original_count,len(rows))
        if hasattr(self, "track_current_id_label"):
            self.track_current_id_label.setText(tr('ID: {v0}', v0=(display_track_id(self.active_track_id))))
        from core.annotation_store import row_video_columns
        video_columns = set(row_video_columns(rows.columns))
        columns = [col for col in rows.columns if not str(col).startswith("_") and col not in video_columns]
        rows = rows.copy()
        rows["_frame_sort"] = pd.to_numeric(rows.get("frame"), errors="coerce")
        rows = rows.sort_values(["_frame_sort", "track_id"], kind="mergesort")
        duplicate_frames = {
            int(frame)
            for frame in rows.loc[
                rows["_frame_sort"].duplicated(keep=False) & rows["_frame_sort"].notna(),
                "_frame_sort",
            ]
            .round()
            .astype(int)
            .tolist()
        }
        decorated_rows: list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]] = []
        row_values = rows.to_dict("records")
        row_frames = rows["_frame_sort"].to_numpy(dtype=float)
        segments = self.active_track_segments()
        self._track_table_segments = segments
        gap_total = sum(1 for segment in segments if str(segment.get("kind")) == "gap")
        gap_index = 0
        for segment in segments:
            if segment["kind"] != "data":
                if str(segment.get("kind")) == "gap":
                    gap_index += 1
                    label = self.segment_label_text(segment, gap_index=gap_index, gap_total=gap_total)
                else:
                    label = self.segment_label_text(segment)
                decorated_rows.append((label, None, segment))
                continue
            start = int(np.searchsorted(row_frames, int(segment["start"]), side="left"))
            end = int(np.searchsorted(row_frames, int(segment["end"]), side="right"))
            for row in row_values[start:end]:
                decorated_rows.append(("", row, segment))
        self.track_table.setRowCount(len(decorated_rows))
        self.track_table.setColumnCount(len(columns))
        self.track_table.setHorizontalHeaderLabels(columns)
        configure_table_headers(self.track_table)
        for r, (gap_text, row, segment) in enumerate(decorated_rows):
            if row is None:
                item = QTableWidgetItem(gap_text)
                edge_segment = bool(segment and segment.get("kind") in {"before", "after"})
                if edge_segment:
                    item.setBackground(QColor(30, 95, 180))
                else:
                    item.setBackground(QColor(220, 30, 30))
                item.setForeground(QColor(255, 255, 255))
                self.track_table.setItem(r, 0, item)
                if columns:
                    self.track_table.setSpan(r, 0, 1, len(columns))
                self.track_table.setRowHeight(r, 18)
                self._track_table_gap_items.append((item, segment))
                continue
            uid=str(row.get('_review_uid'))
            tid=safe_int(row.get('track_id'),None)
            frame=safe_int(row.get('frame'),None)
            duplicate=frame in duplicate_frames
            for c, col in enumerate(columns):
                item = QTableWidgetItem("" if pd.isna(row.get(col)) else str(row.get(col)))
                item.setData(Qt.ItemDataRole.UserRole, uid)
                item.setData(Qt.ItemDataRole.UserRole + 1, tid)
                item.setData(Qt.ItemDataRole.UserRole + 2, frame)
                if duplicate:
                    item.setBackground(QColor(255, 220, 220))
                    item.setData(TABLE_DUPLICATE_FRAME_ROLE, True)
                apply_table_item_alignment(item, col)
                self.track_table.setItem(r, c, item)
            if frame is not None and columns:
                self._track_table_frame_items.setdefault(frame, []).append(self.track_table.item(r, 0))
        self._track_table_refresh_key = key
        apply_configured_table_sort(self.track_table)
        self.update_track_table_focus()
        self._table_updating = False

    def _build_selected_id_tab(self):
        self.track_table_widget = QWidget()
        track_layout = QVBoxLayout(self.track_table_widget)
        jump_row = QHBoxLayout()
        self.seg_first_btn = PlaybackButton(tr("|◁ Seg"))
        self.seg_last_btn = PlaybackButton(tr("Seg ▷|"))
        self.prev_segment_select_btn = PlaybackButton(tr("Select <<"))
        self.next_segment_select_btn = PlaybackButton(tr(">> Select"))
        self.seg_first_btn.clicked.connect(lambda: self.jump_segment_edge(first=True))
        self.seg_last_btn.clicked.connect(lambda: self.jump_segment_edge(first=False))
        self.prev_segment_select_btn.clicked.connect(lambda: self.select_adjacent_segment(-1))
        self.next_segment_select_btn.clicked.connect(lambda: self.select_adjacent_segment(1))
        self.segment_position_label = QLabel(tr("0/0"))
        self.segment_position_label.setMinimumWidth(0)
        self.segment_position_label.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.segment_position_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.next_gap_btn = PlaybackButton(tr(">>  GAP"))
        self.next_gap_btn.clicked.connect(self.jump_next_gap)
        self.track_current_id_label = QLabel(tr("ID: -"))
        self.track_current_id_label.setMinimumWidth(100)
        jump_row.addWidget(self.prev_segment_select_btn)
        jump_row.addWidget(self.seg_first_btn)
        jump_row.addWidget(self.segment_position_label)
        jump_row.addWidget(self.seg_last_btn)
        jump_row.addWidget(self.next_segment_select_btn)
        jump_row.addWidget(self.next_gap_btn)
        jump_row.addWidget(self.track_current_id_label)
        jump_row.addStretch(1)
        track_layout.addLayout(jump_row)
        self.track_table = QTableWidget()
        self.track_table.setAlternatingRowColors(True)
        self.track_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.track_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.track_table.cellClicked.connect(self.track_table_clicked)
        self.track_table.setStyleSheet("QTableWidget::item:selected { background: rgb(255, 230, 0); color: black; }")
        self.track_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.track_table.horizontalHeader().setDefaultSectionSize(92)
        self.track_table.setSizeAdjustPolicy(QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored)
        self.track_table.itemSelectionChanged.connect(self.track_table_selection_changed)
        self.track_table.selectionModel().selectionChanged.connect(
            lambda selected, _deselected, table=self.track_table: self.table_selection_delta_changed(table, selected)
        )
        track_layout.addWidget(self.track_table)
