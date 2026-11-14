from __future__ import annotations
from app.i18n import tr
from ui.browse_history import browse_selection
from PySide6.QtCore import QEvent, QTimer
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QToolTip
from shiboken6 import isValid
from ui.match_helpers import binding_color
from ui.match_helpers import intersection_of_frame_sets
from core.reviewer_core import EditCommand
from core.reviewer_core import clean_id_text
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import bool_keep_mask
from core.reviewer_core import display_track_id
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from typing import Iterable
import math
import pandas as pd
import numpy as np
import time
from collections import Counter


class SelectionMixin:
    def set_id_edit_text(self, ids: set[int], *, force: bool = False) -> None:
        if not hasattr(self, "id_edit"):
            return
        if self._id_input_user_owned and not force:
            return
        self._id_text_guard = True
        self.id_edit.blockSignals(True)
        self.id_edit.setText(self.format_id_set(set(int(tid) for tid in ids)))
        self.id_edit.blockSignals(False)
        if hasattr(self, "all_ids_check"):
            all_ids = self.all_track_ids()
            self.all_ids_check.blockSignals(True)
            self.all_ids_check.setChecked(bool(ids) and bool(all_ids) and set(ids) == set(all_ids))
            self.all_ids_check.blockSignals(False)
        self._id_text_guard = False

        if hasattr(self,'tracking_controller') and hasattr(self,'trajectory_panel'):
            self.trajectory_id_changed()

    def id_text_edited(self) -> None:
        if getattr(self, "_id_text_guard", False):
            return
        self.clear_filter_edit_scope()
        self.release_binding_table_field_source()
        raw_text = self.id_edit.text()
        self._id_input_user_owned = True
        self._id_input_user_auto_ids = set(self.parse_id_text(raw_text))
        self._id_input_user_manual_names = set(self.parse_manual_id_text(raw_text))
        if hasattr(self, "all_ids_check") and self.all_ids_check.isChecked():
            ids = self.parse_id_text(raw_text)
            if ids != self.all_track_ids():
                self.all_ids_check.blockSignals(True)
                self.all_ids_check.setChecked(False)
                self.all_ids_check.blockSignals(False)

    @browse_selection
    def normalize_id_edit_text(self) -> None:
        if not hasattr(self, "id_edit") or getattr(self, "_id_text_guard", False):
            return
        raw_text = self.id_edit.text()
        ids = self.parse_id_text(raw_text)
        manual_names = set(self.parse_manual_id_text(raw_text)) & set(
            self.manual_track_names()
        )
        chunks: list[str] = []
        if ids:
            chunks.append(self.format_id_set(ids))
        chunks.extend(sorted(manual_names))
        normalized = ", ".join(chunks)
        self._id_text_guard = True
        self.id_edit.blockSignals(True)
        try:
            self.id_edit.setText(normalized)
        finally:
            self.id_edit.blockSignals(False)
            self._id_text_guard = False
        # editingFinished is only reached for direct user input here. Keep that
        # ownership after normalization so a later Range edit cannot replace
        # the ID field with the current programmatic selection.
        self._id_input_user_owned = True
        self._id_input_user_auto_ids = set(ids)
        self._id_input_user_manual_names = set(manual_names)

    @browse_selection
    def all_ids_changed(self, _state=None) -> None:
        if getattr(self, "_id_text_guard", False):
            return
        lab = getattr(getattr(self,'detection_ui',None),'lab',None)
        if lab is not None and lab.active():
            if not self.all_ids_check.isChecked():
                return
            rows = lab.source.rows(self.current_frame)
            if rows:
                lab._selected_keys = {r['key'] for r in lab.source.summaries()}
                lab.focus_key = rows[0]['_preview_key']
                lab.focus(rows[0],accumulate=True)
            return
        self.release_binding_table_field_source()
        if not hasattr(self, "all_ids_check") or not self.all_ids_check.isChecked():
            return
        ids = self.all_track_ids()
        if not ids:
            return
        self.selected_track_ids = set(ids)
        self.selected_uids = self.selected_uids_for_frame(self.current_frame)
        self.active_track_id = min(ids)
        self.active_uid = next(iter(sorted(self.selected_uids)), None) if self.selected_uids else None
        self.selection_indicator_prefer_manual = False
        self.hive_selected = False
        if hasattr(self, "hive_btn"):
            self.hive_btn.setChecked(False)
        self._id_input_user_owned = False
        self.set_id_edit_text(ids, force=True)
        self.set_range_to_selected_all()
        self.sync_video_to_frame(self.current_frame, update_panels=True)

    def selected_uids_for_frame(self, frame_id: int) -> set[str]:
        if not self.selected_track_ids:
            return set()
        rows = self.session.frame_rows(int(frame_id), drawable_only=True)
        if rows.empty or "_review_uid" not in rows:
            return set()
        tracks = pd.to_numeric(rows["track_id"], errors="coerce").round()
        return {str(uid) for uid in rows.loc[tracks.isin(self.selected_track_ids), "_review_uid"]
                if str(uid)}

    def selection_indicator_target_for_frame(self, frame_id: int | None = None) -> tuple[float, float] | None:
        frame = int(frame_id or self.current_frame)

        def manual_target() -> tuple[float, float] | None:
            if not self.selected_manual_keys:
                return None
            if self.active_manual_track_name and self.active_manual_frame is not None and int(self.active_manual_frame) == frame:
                preferred_active = [
                    key for key in self.selected_manual_keys
                    if str(key[0]) == str(self.active_manual_track_name) and key[1] == frame
                ]
                if preferred_active:
                    point = self.manual_point_from_key(
                        sorted(preferred_active, key=lambda item: -1 if item[2] is None else int(item[2]))[0]
                    )
                    if point is not None:
                        x = safe_float(point.get("x"), math.nan)
                        y = safe_float(point.get("y"), math.nan)
                        if math.isfinite(x) and math.isfinite(y):
                            return float(x), float(y)
            preferred = [key for key in self.selected_manual_keys if key[1] == frame]
            if preferred:
                point = self.manual_point_from_key(sorted(preferred, key=lambda item: (str(item[0]), -1 if item[1] is None else int(item[1]), -1 if item[2] is None else int(item[2])))[0])
                if point is not None:
                    x = safe_float(point.get("x"), math.nan)
                    y = safe_float(point.get("y"), math.nan)
                    if math.isfinite(x) and math.isfinite(y):
                        return float(x), float(y)
            return None

        def auto_target() -> tuple[float, float] | None:
            row = None
            if self.active_uid:
                candidate = self.session.row_by_uid(self.active_uid)
                if (candidate is not None and safe_int(candidate.get("frame"), None) == frame
                        and safe_int(candidate.get("analysis_keep"),1) == 1):
                    row = candidate
            if row is None and self.active_track_id is not None:
                row = self.row_for_track_frame(int(self.active_track_id), frame)
            if row is None:
                row = self.row_for_selected_tracks_frame(frame)
            if row is not None and safe_int(row.get("analysis_keep"),1) != 1:
                rows = self.session.frame_rows(frame,drawable_only=True)
                rows = rows[pd.to_numeric(rows['track_id'],errors='coerce').isin(self.selected_track_ids)]
                row = rows.iloc[0] if not rows.empty else None
            if row is None:
                return None
            x = safe_float(row.get("x"), math.nan)
            y = safe_float(row.get("y"), math.nan)
            return (float(x), float(y)) if math.isfinite(x) and math.isfinite(y) else None

        if self.selection_indicator_prefer_manual:
            return manual_target() or auto_target()
        return auto_target() or manual_target()

    def selection_indicator_target_for_manual_key(self, key: tuple[str, int | None, int | None]) -> tuple[float, float] | None:
        point = self.manual_point_from_key(key)
        if point is None:
            return None
        x = safe_float(point.get("x"), math.nan)
        y = safe_float(point.get("y"), math.nan)
        return (float(x), float(y)) if math.isfinite(x) and math.isfinite(y) else None

    def selection_indicator_target_for_uid(self, uid: str) -> tuple[float, float] | None:
        row = self.session.row_by_uid(str(uid))
        if row is None or safe_int(row.get("analysis_keep"),1) != 1:
            return None
        x = safe_float(row.get("x"), math.nan)
        y = safe_float(row.get("y"), math.nan)
        return (float(x), float(y)) if math.isfinite(x) and math.isfinite(y) else None

    def request_selection_indicator(self, frame_id: int | None = None, *, target: tuple[float, float] | None = None) -> None:
        if not hasattr(self, "selection_arrow_check") or not self.selection_arrow_check.isChecked():
            self.selection_indicator_target = None
            if hasattr(self, "canvas"):
                self.clear_selection_indicator()
            return
        target = target if target is not None else self.selection_indicator_target_for_frame(frame_id)
        self.selection_indicator_target = target
        self._selection_indicator_frame = int(frame_id or self.current_frame) if target is not None else None
        self.selection_indicator_started_at = time.monotonic() if target is not None else 0.0
        if hasattr(self, "canvas"):
            self.canvas.selection_arrow_always = bool(
                hasattr(self, "selection_arrow_always_check")
                and self.selection_arrow_check.isChecked()
                and self.selection_arrow_always_check.isChecked()
            )
            self.canvas.selection_arrow_visible_since = None
            self.canvas.selection_arrow_last_target = None
            if target is None:
                self.canvas.selection_arrow_target = None
                self.canvas.update()
                return
            self.canvas.selection_arrow_target = self.canvas.source_to_display_float(*target)
            self.canvas.selection_arrow_started_at = self.selection_indicator_started_at
            self.canvas.update()
        if target is not None:
            QTimer.singleShot(1100, self.canvas.update)

    def schedule_selection_indicator(self, frame_id: int | None = None, *, target: tuple[float, float] | None = None, delay_ms: int = 0) -> None:
        self._selection_indicator_generation += 1
        generation = self._selection_indicator_generation

        def apply_indicator() -> None:
            if (not isValid(self) or not isValid(self.canvas) or
                    generation != self._selection_indicator_generation):
                return
            self.request_selection_indicator(frame_id, target=target)

        QTimer.singleShot(max(0, int(delay_ms)), apply_indicator)

    def clear_selection_indicator(self) -> None:
        self.selection_indicator_target = None
        self.selection_indicator_started_at = 0.0
        self._selection_indicator_frame = None
        if hasattr(self, "canvas"):
            self.canvas.selection_arrow_target = None
            self.canvas.selection_arrow_started_at = 0.0
            self.canvas.selection_arrow_visible_since = None
            self.canvas.selection_arrow_last_target = None
            self.canvas.selection_arrow_always = False
            self.canvas.update()

    def manual_track_rows(self, track_name: str | None = None) -> pd.DataFrame:
        if self.manual_bundle is None:
            return pd.DataFrame()
        alignment = self.current_manual_alignment()
        cache_key = (
            id(self.manual_bundle),
            int(alignment.frame_shift),
            round(float(alignment.dx_px), 3),
            round(float(alignment.dy_px), 3),
        )
        if self._manual_rows_cache_key == cache_key and not self._manual_rows_cache.empty:
            rows = self._manual_rows_cache
            if track_name is not None and "manual_track_name" in rows.columns:
                rows = rows[rows["manual_track_name"].astype(str).eq(str(track_name))]
            return rows.copy()
        frames: list[dict[str, Any]] = []
        for track in self.manual_bundle.tracks:
            if track.empty:
                continue
            name = str(track["manual_track_name"].iloc[0])
            for _, row in track.iterrows():
                raw_frame = safe_int(row.get("manual_frame_in_video"), None)
                if raw_frame is None:
                    continue
                item = {
                        "manual_track_name": name,
                        "manual_track_role": str(row.get("manual_track_role", "")),
                        "class": str(row.get("manual_detection_class", "")),
                        "point_order": safe_int(row.get("point_order"), None),
                        "manual_frame_in_video": raw_frame,
                        "manual_frame_aligned": int(raw_frame) + int(alignment.frame_shift),
                        "x": safe_float(row.get("x_px"), math.nan) + float(alignment.dx_px),
                        "y": safe_float(row.get("y_px"), math.nan) + float(alignment.dy_px),
                        "interpolated": safe_int(row.get("manual_input_interpolated"), 0) or 0,
                    }
                for source_column in ["frame_reverse_abs", "tracker_frame", "source_frame"]:
                    if source_column in row.index:
                        item[source_column] = row.get(source_column)
                frames.append(item)
        all_rows = pd.DataFrame(frames).sort_values(["manual_track_name", "manual_frame_aligned", "point_order"], na_position="last") if frames else pd.DataFrame()
        self._manual_rows_cache_key = cache_key
        self._manual_rows_cache = all_rows.copy()
        if track_name is not None and not all_rows.empty:
            all_rows = all_rows[all_rows["manual_track_name"].astype(str).eq(str(track_name))]
        return all_rows.copy()

    def manual_point_key(self, point: dict[str, Any] | pd.Series) -> tuple[str, int | None, int | None]:
        getter = point.get
        name = str(getter("name", getter("manual_track_name", ""))).strip()
        frame = safe_int(getter("frame", getter("manual_frame_aligned", None)), None)
        point_order = safe_int(getter("point_order", None), None)
        return name, frame, point_order

    def selected_manual_names(self) -> list[str]:
        return sorted({str(name) for name, _frame, _order in self.selected_manual_keys if str(name).strip()})

    def manual_keys_for_names(self, names: set[str]) -> set[tuple[str, int | None, int | None]]:
        rows = self.manual_track_rows()
        if rows.empty or not names:
            return set()
        selected = rows[rows["manual_track_name"].astype(str).isin({str(name) for name in names})]
        return {self.manual_point_key(row) for _, row in selected.iterrows()}

    def selected_manual_frames(self) -> list[int]:
        return sorted({int(frame) for _name, frame, _order in self.selected_manual_keys if frame is not None})

    def full_frames_for_manual_name(self, track_name: str) -> set[int]:
        rows = self.manual_track_rows(str(track_name))
        if rows.empty:
            return set()
        return {
            int(frame)
            for frame in pd.to_numeric(rows.get("manual_frame_aligned"), errors="coerce").dropna().round().astype(int).tolist()
        }

    def _selected_auto_frame_data(self, *, kept_only: bool) -> tuple[frozenset[int], frozenset[int]]:
        key = (self.session.navigation_revision, tuple(sorted(self.selected_track_ids)))
        cache = getattr(self, '_selected_auto_frames_cache', {})
        entry = cache.get(kept_only)
        if entry is not None and entry[0] == key:
            return entry[1]
        counts={}
        by_id={}
        if self.session.working_df.empty:
            data = (frozenset(), frozenset())
        elif len(key[1]) > 24:
            df = self.session.working_df
            tracks = pd.to_numeric(df['track_id'], errors='coerce').round()
            selected = tracks.isin(key[1])
            if kept_only:
                selected &= bool_keep_mask(df)
            pairs = pd.DataFrame({'frame': pd.to_numeric(df.loc[selected, 'frame'], errors='coerce').round(),
                                  'track_id': tracks.loc[selected]}).dropna().drop_duplicates()
            counts = pairs.groupby('frame', sort=False).size()
            data = (frozenset(int(frame) for frame in counts.index),
                    frozenset(int(frame) for frame in counts.index[counts.eq(len(key[1]))]))
            if kept_only:
                counts=counts.to_dict()
                by_id={int(tid):tuple(contiguous_ranges(group['frame'])) for tid,group in pairs.groupby('track_id',sort=False)}
        else:
            frame_sets = [frozenset(self.session.track_frames(track_id, kept_only=kept_only))
                          for track_id in key[1]]
            if kept_only and len(frame_sets)>1:
                counts=Counter()
                for frames in frame_sets:counts.update(frames)
            if kept_only:
                by_id={tid:tuple(contiguous_ranges(frames)) for tid,frames in zip(key[1],frame_sets)}
            if len(frame_sets) == 1:
                data = (frame_sets[0], frame_sets[0])
            elif frame_sets:
                data = (frozenset().union(*frame_sets), frozenset(intersection_of_frame_sets(frame_sets)))
            else:
                data = (frozenset(), frozenset())
        cache[kept_only] = (key, data)
        self._selected_auto_frames_cache = cache
        if kept_only:
            self._selected_auto_counts_cache=(key,counts)
            self._selected_auto_ranges_by_id=(key,by_id)
        return data

    def selected_entity_frame_intersection(self) -> set[int]:
        auto_frames = self._selected_auto_frame_data(kept_only=False)[1]
        manual_names = self.selected_manual_names()
        if not manual_names:
            return set(auto_frames)
        # Manual alignment and staged edits have their own lifecycle. Reuse the
        # automatic intersection, but read the manual frames on every update.
        frame_sets = [auto_frames] if self.selected_track_ids else []
        for track_name in manual_names:
            frame_sets.append(self.full_frames_for_manual_name(track_name))
        return intersection_of_frame_sets(frame_sets)

    def matched_auto_ids_for_manual_names(self, names: set[str]) -> set[int]:
        if self.manual_match_df.empty or not names:
            return set()
        rows = self.manual_match_df[self.manual_match_df["manual_track_name"].astype(str).isin({str(name) for name in names})]
        if "match_status" in rows.columns:
            rows = rows[rows["match_status"].astype(str).str.lower().str.startswith("matched")]
        return {
            int(value)
            for value in pd.to_numeric(rows.get("detection_track_id"), errors="coerce").dropna().round().astype(int).tolist()
        }

    def matched_manual_names_for_auto_ids(self, auto_ids: set[int]) -> set[str]:
        if self.manual_match_df.empty or not auto_ids:
            return set()
        rows = self.manual_match_df[pd.to_numeric(self.manual_match_df.get("detection_track_id"), errors="coerce").isin({int(value) for value in auto_ids})]
        if "match_status" in rows.columns:
            rows = rows[rows["match_status"].astype(str).str.lower().str.startswith("matched")]
        return {str(value).strip() for value in rows.get("manual_track_name", pd.Series(dtype=str)).dropna().tolist() if str(value).strip()}

    def sync_match_counterpart_selection(self) -> None:
        if (
            self._match_selection_sync_guard
            or self._match_binding_pair_locked
            or self.manual_match_df.empty
            or (hasattr(self, "match_link_selection_check") and not self.match_link_selection_check.isChecked())
        ):
            return
        self._match_selection_sync_guard = True
        try:
            selected_auto = set(int(value) for value in self.selected_track_ids)
            selected_manual = set(self.selected_manual_names())
            if self.selection_indicator_prefer_manual:
                explicit_auto = selected_auto - set(self._match_linked_auto_ids)
                explicit_manual = selected_manual
            else:
                explicit_auto = selected_auto
                explicit_manual = selected_manual - set(self._match_linked_manual_names)
            self.selected_track_ids.difference_update(self._match_linked_auto_ids)
            if self._match_linked_manual_names:
                self.selected_manual_keys = {
                    key for key in self.selected_manual_keys if str(key[0]) not in self._match_linked_manual_names
                }
                self.selected_manual_whole_track_names.difference_update(self._match_linked_manual_names)
            self._match_linked_auto_ids.clear()
            self._match_linked_manual_names.clear()
            if explicit_manual:
                linked_auto = self.matched_auto_ids_for_manual_names(explicit_manual)
                self.selected_track_ids.update(linked_auto)
                self._match_linked_auto_ids = set(linked_auto - explicit_auto)
            if explicit_auto:
                linked_manual = self.matched_manual_names_for_auto_ids(explicit_auto)
                if linked_manual:
                    self.selected_manual_keys.update(self.manual_keys_for_names(linked_manual))
                    self.selected_manual_whole_track_names.update(linked_manual)
                    self._match_linked_manual_names = set(linked_manual - explicit_manual)
                    if not self.active_manual_track_name or self.active_manual_track_name not in linked_manual | explicit_manual:
                        self.active_manual_track_name = sorted(linked_manual)[0]
            self.selected_uids = self.selected_uids_for_frame(self.current_frame)
        finally:
            self._match_selection_sync_guard = False

    def match_link_selection_changed(self, enabled: bool) -> None:
        for name in (
            "edit_link_selection_check",
            "match_link_selection_check",
        ):
            widget = getattr(self, name, None)
            if widget is None or widget.isChecked() == bool(enabled):
                continue
            widget.blockSignals(True)
            widget.setChecked(bool(enabled))
            widget.blockSignals(False)
        if not enabled:
            self._match_selection_sync_guard = True
            try:
                self.selected_track_ids.difference_update(self._match_linked_auto_ids)
                if self._match_linked_manual_names:
                    self.selected_manual_keys = {
                        key for key in self.selected_manual_keys if str(key[0]) not in self._match_linked_manual_names
                    }
                    self.selected_manual_whole_track_names.difference_update(self._match_linked_manual_names)
                self._match_linked_auto_ids.clear()
                self._match_linked_manual_names.clear()
            finally:
                self._match_selection_sync_guard = False
        self.set_selection_id_edit_text()
        self.update_match_binding_fields_from_selection()
        self.update_slider_marks()
        self.refresh_display()

    def extend_manual_matches_over_auto_gaps(self, match_df: pd.DataFrame) -> pd.DataFrame:
        if match_df.empty or self.session.working_df.empty:
            return match_df
        out = match_df.copy()
        added: list[dict[str, Any]] = []
        for name, group in out.groupby("manual_track_name", dropna=False):
            explicit_frames = {
                int(value) for value in pd.to_numeric(group.get("manual_frame_aligned"), errors="coerce").dropna().round().astype(int).tolist()
            }
            matched = group[
                group.get("match_status", pd.Series(dtype=str)).astype(str).str.lower().str.startswith("matched")
                & pd.to_numeric(group.get("detection_track_id"), errors="coerce").notna()
            ].copy()
            if matched.empty:
                continue
            matched["_frame_i"] = pd.to_numeric(matched.get("manual_frame_aligned"), errors="coerce").round().astype("Int64")
            matched = matched.dropna(subset=["_frame_i"]).sort_values(["_frame_i", "point_order"], kind="mergesort")
            if matched.empty:
                continue
            anchors = [(int(row["_frame_i"]), row) for _, row in matched.iterrows()]
            minimum = int(self.session.min_frame or min(frame for frame, _row in anchors))
            maximum = int(self.session.max_frame or max(frame for frame, _row in anchors))
            for frame in range(minimum, maximum + 1):
                if frame in explicit_frames:
                    continue
                _anchor_frame, template_row = min(anchors, key=lambda item: (abs(int(item[0]) - frame), int(item[0])))
                auto_id = safe_int(template_row.get("detection_track_id"), None)
                if auto_id is None:
                    continue
                auto_row = self.row_for_track_frame(int(auto_id), int(frame))
                if auto_row is None:
                    continue
                manual_class = str(template_row.get("manual_detection_class", "")).strip().lower()
                auto_class = str(auto_row.get("class", "")).strip().lower()
                if manual_class in {"bee", "hornet"} and auto_class != manual_class:
                    continue
                candidate = dict(template_row.to_dict())
                candidate.update(
                    {
                        "manual_frame_aligned": int(frame),
                        "manual_frame_in_video": math.nan,
                        "manual_source_frame": math.nan,
                        "point_order": math.nan,
                        "manual_x_aligned_px": math.nan,
                        "manual_y_aligned_px": math.nan,
                        "det_row_id": safe_int(auto_row.name, None),
                        "matched_frame": int(frame),
                        "detection_frame": int(frame),
                        "detection_track_id": int(auto_id),
                        "detection_raw_track_id": auto_row.get("raw_track_id", math.nan),
                        "matched_confidence": auto_row.get("confidence", math.nan),
                        "matched_detection_class": auto_class,
                        "matched_x_px": safe_float(auto_row.get("x"), math.nan),
                        "matched_y_px": safe_float(auto_row.get("y"), math.nan),
                        "match_distance_px": 0.0,
                        "match_center_distance_px": 0.0,
                        "inside_auto_box": 1,
                        "candidate_count": 1,
                        "candidate_score": 0.0,
                        "match_status": "matched_auto_extension",
                    }
                )
                added.append(candidate)
        if added:
            out = pd.concat([out, pd.DataFrame(added)], ignore_index=True, sort=False)
            out = out.sort_values(["manual_track_name", "manual_frame_aligned", "point_order"], kind="mergesort", na_position="last").reset_index(drop=True)
        return out

    def update_match_binding_fields_from_selection(self) -> None:
        if not hasattr(self, "match_bind_ids_edit") or self._match_selection_sync_guard:
            return
        context = self._match_binding_field_context
        # A Binding-table selection owns these two fields until the user
        # explicitly selects/edits through another entry point.  Do not infer
        # ownership from transient table rows: navigation rebuilds the table
        # and Qt may briefly report a different/empty selection.
        if context is not None:
            self._match_binding_pair_locked = True
            self.set_match_binding_fields_exact(
                set(context.get("auto_ids", set())),
                set(context.get("manual_names", set())),
                set(context.get("frames", set())),
            )
            return
        if not self._match_binding_pair_locked:
            self._match_binding_field_context = None
        if self._binding_table_selection_active:
            return
        chunks: list[str] = []
        if self.selected_track_ids:
            chunks.append(self.format_id_set(set(int(value) for value in self.selected_track_ids)))
        chunks.extend(self.selected_manual_names())
        self.match_bind_ids_edit.blockSignals(True)
        self.match_bind_ids_edit.setText(", ".join(chunk for chunk in chunks if str(chunk).strip()))
        self.match_bind_ids_edit.blockSignals(False)
        self.set_match_binding_range_frames(self.selected_entity_frame_intersection())
        self.update_match_binding_action_state()

    def set_match_binding_fields_exact(self, auto_ids: set[int], manual_names: set[str], frames: set[int]) -> None:
        """Populate Match fields from Binding rows without Link-selection expansion."""
        if not hasattr(self, "match_bind_ids_edit"):
            return
        parts: list[str] = []
        if auto_ids:
            parts.append(self.format_id_set({int(value) for value in auto_ids}))
        parts.extend(sorted({str(name).strip() for name in manual_names if str(name).strip()}))
        self.match_bind_ids_edit.blockSignals(True)
        self.match_bind_ids_edit.setText(", ".join(part for part in parts if part))
        self.match_bind_ids_edit.blockSignals(False)
        self.set_match_binding_range_frames(frames)
        self.update_match_binding_action_state()

    def set_match_binding_range_frames(self, frames: Iterable[int]) -> None:
        key = tuple(sorted(int(frame) for frame in frames))
        entry = getattr(self, '_match_binding_range_text_cache', None)
        if entry is None or entry[0] != key:
            entry = (key, ranges_to_text(contiguous_ranges(key)) if key else "")
            self._match_binding_range_text_cache = entry
        if self.match_bind_range_edit.text() != entry[1]:
            self.match_bind_range_edit.blockSignals(True)
            self.match_bind_range_edit.setText(entry[1])
            self.match_bind_range_edit.blockSignals(False)

    def release_binding_table_field_source(self, *_args) -> None:
        """Let direct edits or another selection source take ownership after a Binding-row selection."""
        self._binding_context_generation += 1
        self._match_binding_pair_locked = False
        self._match_binding_field_context = None
        self._binding_table_action_requests = []
        self._binding_table_action_source_active = False
        self._binding_navigation_refresh_frame = None
        self._binding_navigation_snapshot = None

    def release_id_input_user_ownership(self) -> None:
        """Allow an explicit canvas/table selection to replace a typed ID."""
        self._id_input_user_owned = False

    def restore_match_binding_fields_from_context(self, expected_generation: int | None = None) -> None:
        """Reapply the exact Binding-row union after a panel or mpv seek refresh."""
        context = self._match_binding_field_context
        if context is None:
            return
        generation = safe_int(context.get("generation"), -1)
        if generation != self._binding_context_generation:
            return
        if expected_generation is not None and generation != int(expected_generation):
            return
        self._match_binding_pair_locked = True
        self.set_match_binding_fields_exact(
            set(context.get("auto_ids", set())),
            set(context.get("manual_names", set())),
            set(context.get("frames", set())),
        )

    def class_text_for_auto_id(self, track_id: Any) -> str:
        tid = safe_int(track_id, None)
        if tid is None or self.session.working_df.empty or "track_id" not in self.session.working_df.columns:
            return ""
        rows = self.session.working_df[pd.to_numeric(self.session.working_df.get("track_id"), errors="coerce").eq(int(tid))]
        if rows.empty or "class" not in rows.columns:
            return ""
        values = sorted({str(value).strip() for value in rows["class"].dropna().tolist() if str(value).strip()})
        return values[0] if len(values) == 1 else ", ".join(values)

    def binding_rgb_for_auto_id(self, auto_id: Any, index: int = 0) -> tuple[int, int, int]:
        base = binding_color(index, index)
        return tuple(int(round(channel * 0.62 + 255 * 0.38)) for channel in base)

    def binding_color_map(self, segments: list[dict[str, Any]]) -> dict[int, tuple[int, int, int]]:
        """Assign one stable, visibly distinct color to each automatic ID in table order."""
        result: dict[int, tuple[int, int, int]] = {}
        for segment in segments:
            auto_id = safe_int(segment.get("matched_auto_id"), None)
            if auto_id is not None and auto_id not in result:
                result[auto_id] = self.binding_rgb_for_auto_id(auto_id, len(result))
        return result

    def binding_slider_ranges(self) -> list[tuple[int, int, tuple[int, int, int], str]]:
        selected_names_all = set(self.selected_manual_names())
        explicit_names = selected_names_all - set(self._match_linked_manual_names)
        if len(explicit_names) > 1:
            return []
        selected_names: set[str] = set()
        if self.active_manual_track_name and (
            (hasattr(self, "manual_binding_bands_always_check") and self.manual_binding_bands_always_check.isChecked())
            or str(self.active_manual_track_name) in selected_names_all
        ):
            selected_names = {str(self.active_manual_track_name)}
        elif len(selected_names_all) == 1:
            selected_names = set(selected_names_all)
        if not selected_names:
            return []
        segments = self.binding_segments_from_match_df(selected_names)
        color_map = self.binding_color_map(segments)
        ranges: list[tuple[int, int, tuple[int, int, int], str]] = []
        previous_key: tuple[str, int | None] | None = None
        for idx, segment in enumerate(segments):
            auto_id = segment.get("matched_auto_id")
            review_state = str(segment.get("review_state", "")).strip()
            if review_state == "Candidate" and auto_id is not None:
                color = color_map[int(auto_id)]
                key = (review_state, int(auto_id))
            else:
                previous_key = None
                continue
            label = str(idx + 1) if previous_key != key else ""
            for start, end in segment.get("frame_ranges", []):
                ranges.append((int(start), int(end), color, label))
                label = ""
            previous_key = key
        return ranges

    def binding_review_slider_ranges(
        self,
    ) -> list[tuple[int, int, tuple[int, int, int]]]:
        selected_names_all = set(self.selected_manual_names())
        explicit_names = selected_names_all - set(self._match_linked_manual_names)
        if len(explicit_names) > 1:
            return []
        active_name = str(self.active_manual_track_name or "").strip()
        if not active_name:
            return []
        show_bands = bool(
            hasattr(self, "manual_binding_bands_always_check")
            and self.manual_binding_bands_always_check.isChecked()
        )
        if not show_bands and active_name not in selected_names_all:
            return []
        colors = {
            "Confirmed": (100, 255, 100),
            "Confirmed · Modified": (100, 180, 100),
            "Stale": (255, 100, 100),
            "Conflict": (255, 100, 100),
        }
        ranges: list[tuple[int, int, tuple[int, int, int]]] = []
        for segment in self.binding_segments_from_match_df({active_name}):
            color = colors.get(str(segment.get("review_state", "")).strip())
            if color is None:
                continue
            for start, end in segment.get("frame_ranges", []):
                ranges.append((int(start), int(end), color))
        merged: list[tuple[int, int, tuple[int, int, int]]] = []
        for start, end, color in sorted(ranges, key=lambda value: (value[0], value[1])):
            if (
                merged
                and merged[-1][2] == color
                and int(start) <= int(merged[-1][1]) + 1
            ):
                previous = merged[-1]
                merged[-1] = (
                    int(previous[0]),
                    max(int(previous[1]), int(end)),
                    color,
                )
            else:
                merged.append((int(start), int(end), color))
        return merged

    def nearest_frame_value(self, frames: Iterable[int], frame_id: int | None = None) -> int | None:
        values = sorted({safe_int(frame, None) for frame in frames})
        values = [int(frame) for frame in values if frame is not None]
        if not values:
            return None
        current = int(frame_id if frame_id is not None else self.current_frame)
        return min(values, key=lambda frame: (abs(int(frame) - current), int(frame)))

    def selected_manual_keys_cover_whole_tracks(self) -> bool:
        names = set(self.selected_manual_names())
        if not names:
            return False
        return bool(self.selected_manual_whole_track_names) and names.issubset(self.selected_manual_whole_track_names)

    def should_select_manual_table_row(self, row_key: tuple[str, int | None, int | None]) -> bool:
        if row_key not in self.selected_manual_keys:
            return False
        if self.selected_manual_keys_cover_whole_tracks():
            return row_key[1] is not None and int(row_key[1]) == int(self.current_frame)
        return True

    def set_manual_id_edit_text(self) -> None:
        self.set_selection_id_edit_text()

    def set_selection_id_edit_text(self, *, force: bool = False) -> None:
        if not hasattr(self, "id_edit"):
            return
        self.sync_match_counterpart_selection()
        names = self.selected_manual_names()
        if self._id_input_user_owned and not force:
            self.update_match_binding_fields_from_selection()
            return
        chunks: list[str] = []
        if self.selected_track_ids:
            chunks.append(self.format_id_set(set(int(tid) for tid in self.selected_track_ids)))
        chunks.extend(names)
        self._id_text_guard = True
        self.id_edit.blockSignals(True)
        self.id_edit.setText(", ".join(chunk for chunk in chunks if str(chunk).strip()))
        self.id_edit.blockSignals(False)
        if hasattr(self, "all_ids_check"):
            all_ids = self.all_track_ids()
            self.all_ids_check.blockSignals(True)
            self.all_ids_check.setChecked(bool(self.selected_track_ids) and not names and bool(all_ids) and set(self.selected_track_ids) == set(all_ids))
            self.all_ids_check.blockSignals(False)
        self._id_text_guard = False
        self._id_input_user_auto_ids = set(int(value) for value in self.selected_track_ids)
        self._id_input_user_manual_names = set(names)
        self.update_match_binding_fields_from_selection()
        if hasattr(self,'tracking_controller') and hasattr(self,'trajectory_panel'):
            self.trajectory_id_changed()

    def selected_selection_frames(self) -> list[int]:
        frames = set(self._selected_auto_frame_data(kept_only=True)[0])
        frames.update(self.selected_manual_frames())
        return sorted(frames)

    def set_range_to_selected_manual(self, *, preserve_all_frames: bool = False) -> None:
        frames = self.selected_manual_frames()
        if not frames or not hasattr(self, "range_edit"):
            return
        self._range_guard = True
        if hasattr(self, "all_frames_check") and not preserve_all_frames:
            self.all_frames_check.setChecked(False)
        self.range_edit.setText(ranges_to_text(contiguous_ranges(frames)))
        self._range_guard = False

    def manual_track_name_set(self) -> set[str]:
        rows = self.manual_track_rows()
        if rows.empty or "manual_track_name" not in rows.columns:
            return set()
        return {str(v).strip() for v in rows["manual_track_name"].dropna().tolist() if str(v).strip()}

    def parse_manual_id_text(self, text: str) -> set[str]:
        known = self.manual_track_name_set()
        if not known:
            return set()
        selected: set[str] = set()
        for raw in str(text or "").replace(";", ",").split(","):
            part = raw.strip()
            if not part:
                continue
            if part in known:
                selected.add(part)
        return selected

    def manual_point_from_key(self, key: tuple[str, int | None, int | None]) -> dict[str, Any] | None:
        name, frame, order = key
        if frame is None:
            return None
        for point in self.manual_points_by_frame.get(int(frame), []):
            point_key = self.manual_point_key(point)
            if point_key == key:
                return point
            if order is None and point_key[0] == name and point_key[1] == frame:
                return point
        return None

    def manual_track_id_for_point(self, point: dict[str, Any]) -> int:
        cls = str(point.get("class", "")).strip().lower()
        prefix = 900000 if cls == "hornet" else 800000
        idx = safe_int(point.get("track_index"), None)
        if idx is None:
            name = str(point.get("name", "")).strip()
            idx = abs(hash(name)) % 90000
        return int(prefix + int(idx))

    def default_manual_box_size(self, class_name: str) -> tuple[float, float]:
        cls = str(class_name or "").strip().lower()
        df = self.session.working_df
        if not df.empty and "class" in df.columns:
            subset = df[df["class"].astype(str).str.lower().eq(cls)].copy()
            w = pd.to_numeric(subset.get("w", pd.Series(dtype=float)), errors="coerce")
            h = pd.to_numeric(subset.get("h", pd.Series(dtype=float)), errors="coerce")
            w = w[w > 0].dropna()
            h = h[h > 0].dropna()
            if not w.empty and not h.empty:
                return float(w.median()), float(h.median())
        return (42.0, 52.0) if cls == "hornet" else (30.0, 40.0)

    def manual_selection_names_for_edit(self) -> set[str]:
        text = self.id_edit.text() if hasattr(self, "id_edit") else ""
        return {
            name
            for name in self.parse_manual_id_text(text)
            if str(name).strip()
        }

    def manual_aligned_frames_for_track(self, track: pd.DataFrame) -> pd.Series:
        alignment = self.current_manual_alignment()
        frames = pd.to_numeric(track.get("manual_frame_in_video", pd.Series(dtype=float)), errors="coerce")
        return frames + int(alignment.frame_shift)

    @browse_selection
    def select_manual_names(self, names: set[str]) -> bool:
        self.begin_loading("Selecting manual track...")
        rows = self.manual_track_rows()
        try:
            if rows.empty or not names:
                return False
            self.release_id_input_user_ownership()
            clean_names = {str(name) for name in names if str(name).strip()}
            selected = rows[rows["manual_track_name"].astype(str).isin(clean_names)]
            if selected.empty:
                return False
            self.selected_track_ids = set()
            self.selected_uids = set()
            self.active_track_id = None
            self.active_uid = None
            self.hive_selected = False
            self.selected_manual_keys = {self.manual_point_key(row) for _, row in selected.iterrows()}
            self.selected_manual_whole_track_names = set(clean_names)
            selected = selected.copy()
            selected["_frame_numeric"] = pd.to_numeric(selected["manual_frame_aligned"], errors="coerce")
            target = self.nearest_frame_value(selected["_frame_numeric"].dropna().astype(int).tolist(), self.current_frame)
            if target is None:
                first = selected.sort_values(["manual_frame_aligned", "manual_track_name", "point_order"], na_position="last").iloc[0]
            else:
                candidates = selected[selected["_frame_numeric"].eq(int(target))]
                first = (candidates if not candidates.empty else selected).sort_values(["manual_frame_aligned", "manual_track_name", "point_order"], na_position="last").iloc[0]
            self.active_manual_track_name = str(first.get("manual_track_name", ""))
            self.active_manual_frame = safe_int(first.get("manual_frame_aligned"), target or self.current_frame)
            self.selection_indicator_prefer_manual = True
            self.set_manual_id_edit_text()
            self.set_range_to_selected_manual()
            target = self.active_manual_frame or target or self.current_frame
            if hasattr(self, "track_table_widget"):
                self.tabs.setCurrentWidget(self.track_table_widget)
            self.sync_video_to_frame(int(target), update_panels=True)
            return True
        finally:
            self.end_loading()

    def hit_manual_point(self, x: int, y: int) -> dict[str, Any] | None:
        points = self.manual_points_by_frame.get(int(self.current_frame), [])
        if not points:
            return None
        scale = max(0.05, float(self.canvas.display_scale()))
        threshold = max(8.0, 13.0 / scale)
        best: tuple[float, dict[str, Any]] | None = None
        for point in points:
            px = safe_float(point.get("x"), math.nan)
            py = safe_float(point.get("y"), math.nan)
            if not math.isfinite(px) or not math.isfinite(py):
                continue
            dist = math.hypot(float(x) - px, float(y) - py)
            if dist <= threshold and (best is None or dist < best[0]):
                best = (dist, point)
        return best[1] if best is not None else None

    @browse_selection
    def select_manual_point(self, point: dict[str, Any], *, ctrl: bool = False) -> None:
        self.release_binding_table_field_source()
        self.release_id_input_user_ownership()
        key = self.manual_point_key(point)
        name = str(key[0] or "").strip()
        track_keys = self.manual_keys_for_names({name}) if name else {key}
        if not track_keys:
            track_keys = {key}
        old_keys = set(self.selected_manual_keys)
        added_selection = True
        if not ctrl:
            self.selected_track_ids = set()
            self.selected_uids = set()
            self.active_track_id = None
            self.active_uid = None
            self.selected_manual_keys = set(track_keys)
            self.selected_manual_whole_track_names = {name} if name else set()
        else:
            already_selected = bool(name and any(str(sel_name) == name for sel_name, _frame, _order in self.selected_manual_keys))
            if already_selected:
                self.selected_manual_keys = {item for item in self.selected_manual_keys if str(item[0]) != name}
                self.selected_manual_whole_track_names.discard(name)
                added_selection = False
            else:
                self.selected_manual_keys.update(track_keys)
                if name:
                    self.selected_manual_whole_track_names.add(name)
                added_selection = bool(set(track_keys) - old_keys)
        self.hive_selected = False
        self.active_manual_track_name = key[0] or None
        self.active_manual_frame = key[1] or self.current_frame
        self.selection_indicator_prefer_manual = True
        self.set_manual_id_edit_text()
        self.sync_range_after_id_selection()
        self.update_manual_frame_table()
        self.update_manual_binding_table()
        if added_selection:
            self.request_selection_indicator(self.current_frame, target=self.selection_indicator_target_for_manual_key(key))
        else:
            self.clear_selection_indicator()
        self.show_frame(self.current_frame, update_panels=True)

    @browse_selection
    def select_uid(self, uid: str, *, jump: bool = False) -> None:
        row = self.session.row_by_uid(str(uid))
        if row is None:
            return
        self.release_id_input_user_ownership()
        tid = safe_int(row.get("track_id"), None)
        frame = safe_int(row.get("frame"), self.current_frame) or self.current_frame
        self.selected_uids = {str(uid)}
        self.active_uid = str(uid)
        self.active_track_id = tid
        self.selected_track_ids = {int(tid)} if tid is not None else set()
        self.selection_indicator_prefer_manual = False
        if jump:
            self.tabs.setCurrentWidget(self.track_table_widget)
        self.sync_video_to_frame(int(frame), update_panels=True)

    @browse_selection
    def frame_table_selection_changed(self) -> None:
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None and lab.active():
            return
        if self._table_updating:
            return
        if self.frame_table.hasFocus():
            self.release_binding_table_field_source()
            self.release_id_input_user_ownership()
        old_uids = set(self.selected_uids)
        marker = self.consume_table_added_selection(self.frame_table)
        rows = self.selected_table_rows(self.frame_table)
        if not rows:
            self.clear_selection_indicator()
            return
        new_uids = {uid for uid, _, _ in rows}
        added_uids = new_uids - old_uids
        active_row = next((row for row in rows if marker and row[0] == marker.get("uid")), None)
        if active_row is None:
            active_row = next((row for row in reversed(rows) if row[0] in added_uids), rows[-1])
        self.selected_manual_keys = set()
        self.selected_manual_whole_track_names = set()
        self.selected_uids = new_uids
        self.selected_track_ids = {int(tid) for _, tid, _ in rows if tid is not None}
        self.active_uid, self.active_track_id, _ = active_row
        self.selection_indicator_prefer_manual = False
        self.hive_selected = False
        self.hive_btn.setChecked(False) if hasattr(self, "hive_btn") else None
        self.sync_range_after_id_selection()
        self.track_table_dirty = True
        self.show_frame(self.current_frame, update_panels=False)
        self.update_selected_info()
        self.update_slider_marks()
        if added_uids or marker:
            self.schedule_selection_indicator(self.current_frame, target=self.selection_indicator_target_for_uid(active_row[0]))
        else:
            self.clear_selection_indicator()

    @browse_selection
    def track_table_selection_changed(self) -> None:
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None and lab.active():
            return
        if self._table_updating:
            return
        if self.track_table.hasFocus():
            self.release_binding_table_field_source()
            self.release_id_input_user_ownership()
        old_uids = set(self.selected_uids)
        old_manual_keys = set(self.selected_manual_keys)
        marker = self.consume_table_added_selection(self.track_table)
        manual_rows = []
        for model_index in self.track_table.selectionModel().selectedRows():
            item = self.track_table.item(model_index.row(), 0)
            if item is not None and str(item.data(Qt.ItemDataRole.UserRole + 4) or "") == "manual":
                manual_rows.append(item)
        if manual_rows:
            keys: set[tuple[str, int | None, int | None]] = set()
            for item in manual_rows:
                name = str(item.data(Qt.ItemDataRole.UserRole) or "")
                frame = safe_int(item.data(Qt.ItemDataRole.UserRole + 2), None)
                point_order = safe_int(item.data(Qt.ItemDataRole.UserRole + 3), None)
                if name and frame is not None:
                    keys.add((name, int(frame), point_order))
            if keys:
                added_keys = keys - old_manual_keys
                active_item = manual_rows[-1]
                marker_key = marker.get("manual_key") if marker else None
                if marker_key in keys:
                    for item in manual_rows:
                        candidate = (
                            str(item.data(Qt.ItemDataRole.UserRole) or ""),
                            safe_int(item.data(Qt.ItemDataRole.UserRole + 2), None),
                            safe_int(item.data(Qt.ItemDataRole.UserRole + 3), None),
                        )
                        if candidate == marker_key:
                            active_item = item
                            break
                elif added_keys:
                    for item in reversed(manual_rows):
                        candidate = (
                            str(item.data(Qt.ItemDataRole.UserRole) or ""),
                            safe_int(item.data(Qt.ItemDataRole.UserRole + 2), None),
                            safe_int(item.data(Qt.ItemDataRole.UserRole + 3), None),
                        )
                        if candidate in added_keys:
                            active_item = item
                            break
                self.selected_track_ids = set()
                self.selected_uids = set()
                self.active_track_id = None
                self.active_uid = None
                self.selected_manual_keys = keys
                self.selected_manual_whole_track_names = set()
                self.active_manual_track_name = str(active_item.data(Qt.ItemDataRole.UserRole) or self.active_manual_track_name or "")
                self.active_manual_frame = safe_int(active_item.data(Qt.ItemDataRole.UserRole + 2), self.current_frame)
                self.selection_indicator_prefer_manual = True
                self.set_manual_id_edit_text()
                self.set_range_to_selected_manual()
                self.update_selected_info()
                self.update_slider_marks()
                if added_keys or marker_key in keys:
                    active_key = (
                        self.active_manual_track_name,
                        self.active_manual_frame,
                        safe_int(active_item.data(Qt.ItemDataRole.UserRole + 3), None),
                    )
                    self.schedule_selection_indicator(
                        self.active_manual_frame or self.current_frame,
                        target=self.selection_indicator_target_for_manual_key(active_key),
                    )
                else:
                    self.clear_selection_indicator()
                self.refresh_display()
            return
        rows = self.selected_table_rows(self.track_table)
        if not rows:
            self.clear_selection_indicator()
            return
        self.selected_manual_keys = set()
        new_uids = {uid for uid, _, _ in rows}
        added_uids = new_uids - old_uids
        active_row = next((row for row in rows if marker and row[0] == marker.get("uid")), None)
        if active_row is None:
            active_row = next((row for row in reversed(rows) if row[0] in added_uids), rows[-1])
        self.selected_uids = new_uids
        self.selected_track_ids = {int(tid) for _, tid, _ in rows if tid is not None}
        self.active_uid, self.active_track_id, frame = active_row
        self.selection_indicator_prefer_manual = False
        self.hive_selected = False
        selected_frames = sorted({int(f) for _, _, f in rows if f is not None})
        if self.all_frames_check.isChecked() and self.selected_track_ids:
            self.set_range_to_selected_all()
        elif selected_frames:
            self._range_guard = True
            self.all_frames_check.setChecked(False)
            self.range_edit.setText(ranges_to_text(contiguous_ranges(selected_frames)))
            self._range_guard = False
        if frame is not None:
            self.sync_video_to_frame(frame, update_panels=False)
            self.update_frame_table()
            self.update_selected_info()
            self.update_slider_marks()
        if added_uids or marker:
            self.schedule_selection_indicator(
                int(frame) if frame is not None else self.current_frame,
                target=self.selection_indicator_target_for_uid(active_row[0]),
            )
        else:
            self.clear_selection_indicator()

    def current_active_row(self) -> pd.Series | None:
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None and lab.active():
            rows = lab.source.rows(self.current_frame)
            return next((pd.Series(r) for r in rows if r['_preview_key'] == lab.focus_key), None)
        if self.active_track_id is not None:
            current = self.row_for_track_frame(self.active_track_id, self.current_frame)
            if current is not None:
                self.active_uid = str(current.get("_review_uid"))
                return current
        current = self.row_for_selected_tracks_frame(self.current_frame)
        if current is not None:
            self.active_track_id = int(current['track_id'])
            self.active_uid = str(current.get("_review_uid"))
            return current
        if self.selected_track_ids:
            return None
        if self.active_uid:
            row = self.session.row_by_uid(self.active_uid)
            if row is not None:
                return row
        if self.active_track_id is not None:
            rows = self.session.frame_rows(self.current_frame, drawable_only=False)
            rows = rows[pd.to_numeric(rows.get("track_id"), errors="coerce").eq(self.active_track_id)]
            if not rows.empty:
                self.active_uid = str(rows.iloc[0].get("_review_uid"))
                return rows.iloc[0]
            rows = self.session.track_rows(self.active_track_id)
            if not rows.empty:
                return rows.iloc[0]
        return None

    def _range_mask_for_series(self, frame_values: pd.Series, ranges: list[tuple[int, int]]) -> pd.Series:
        frames = pd.to_numeric(frame_values, errors="coerce")
        mask = pd.Series(False, index=frame_values.index)
        for start, end in ranges:
            a, b = sorted([int(start), int(end)])
            mask |= frames.between(a, b, inclusive="both").fillna(False)
        return mask

    def _clean_class_values(self, values: Iterable[Any]) -> list[str]:
        classes: list[str] = []
        for value in values:
            if pd.isna(value):
                continue
            text = str(value).strip()
            if text and text.lower() not in {"nan", "none"}:
                classes.append(text)
        return sorted(set(classes))

    def class_combo_value_for_selection(self, fallback: str = "") -> str:
        classes: set[str] = set()
        if self.selected_track_ids and not self.session.working_df.empty:
            key = self.session.navigation_revision
            selection_key = (key,frozenset(self.selected_track_ids))
            cached = getattr(self,'_selection_class_value_cache',None)
            if not self.selected_manual_keys and cached is not None and cached[0] == selection_key:
                return cached[1] or str(fallback or '').strip()
            entry = getattr(self, '_selection_auto_classes_cache', None)
            if entry is None or entry[0] != key:
                df = self.session.working_df
                values = {}
                for tid, name in df[['track_id','class']].dropna().drop_duplicates().itertuples(index=False, name=None):
                    if isinstance(tid,(float,np.floating)) and not float(tid).is_integer():
                        continue
                    tid = safe_int(tid, None)
                    text = str(name).strip().casefold()
                    if tid is not None and text and text.lower() not in {'nan','none'}:
                        previous = values.get(tid)
                        values[tid] = text if previous is None or previous == text else 'multiple'
                entry = (key, values)
                self._selection_auto_classes_cache = entry
            for tid in self.selected_track_ids:
                value = entry[1].get(tid)
                if value == 'multiple':
                    self._selection_class_value_cache = (selection_key,'multiple')
                    return 'multiple'
                if value:
                    classes.add(value)
                    if len(classes) > 1:
                        self._selection_class_value_cache = (selection_key,'multiple')
                        return 'multiple'
            if not self.selected_manual_keys:
                result = next(iter(classes),'')
                self._selection_class_value_cache = (selection_key,result)
                return result or str(fallback or '').strip()
        manual_names = set(self.selected_manual_names())
        if manual_names:
            rows = self.manual_track_rows()
            if not rows.empty:
                mask = rows["manual_track_name"].astype(str).isin(manual_names)
                for value in rows.loc[mask, 'class'] if 'class' in rows else ():
                    if pd.notna(value) and str(value).strip():
                        classes.add(str(value).strip().casefold())
                        if len(classes) > 1:
                            return 'multiple'
        unique = sorted(set(classes))
        if len(unique) > 1:
            return "multiple"
        if len(unique) == 1:
            return unique[0]
        return str(fallback or "").strip()

    def fill_fields_from_manual_point(self, point: dict[str, Any] | pd.Series | None) -> None:
        if point is None:
            for widget in [self.x_edit, self.y_edit, self.w_edit, self.h_edit]:
                widget.clear()
            self.set_class_combo_value(self.class_combo_value_for_selection(""))
            self.update_change_preview()
            return
        for col, widget in [("x", self.x_edit), ("y", self.y_edit)]:
            value = safe_float(point.get(col), math.nan)
            widget.setText(str(int(round(value))) if math.isfinite(value) else "")
        self.w_edit.clear()
        self.h_edit.clear()
        self.set_class_combo_value(self.class_combo_value_for_selection(str(point.get("class", "")).strip()))
        self.update_change_preview()

    def fill_fields_from_row(self, row: pd.Series) -> None:
        tid_text = clean_id_text(row.get("track_id"))
        if tid_text and not self.selected_track_ids:
            self.id_edit.setText(tid_text)
        for col, widget in [("x", self.x_edit), ("y", self.y_edit), ("w", self.w_edit), ("h", self.h_edit)]:
            value = safe_float(row.get(col), math.nan)
            if math.isfinite(value):
                widget.setText(str(int(round(value))))
            else:
                widget.clear()
        self.set_class_combo_value(self.class_combo_value_for_selection(str(row.get("class", "")).strip()))

    def set_class_combo_value(self, class_name: str) -> None:
        if not hasattr(self, "class_combo"):
            return
        text = str(class_name or "").strip()
        index = self.class_combo.findText(text, Qt.MatchFlag.MatchFixedString)
        self.class_combo.setCurrentIndex(index)
        self.class_combo.setEditText(self.class_combo.itemText(index) if index >= 0 else text)

    def update_mouse_coord(self, x: int, y: int) -> None:
        self.mouse_label.setText(tr('x_px: {v0}, y_px: {v1}', v0=(x), v1=(y)))
        if self.setting_hive and not getattr(self, '_hive_preview_fixed', False):
            self._hive_preview_cursor = (x, y)
            self.refresh_hive_axis_preview()

    def active_change_keys(self) -> list[str]:
        if hasattr(self, "change_xywh_check") and self.change_xywh_check.isChecked():
            return ["x", "y", "w", "h"]
        if hasattr(self, "change_xy_check") and self.change_xy_check.isChecked():
            return ["x", "y"]
        if hasattr(self, "change_wh_check") and self.change_wh_check.isChecked():
            return ["w", "h"]
        return []

    def select_box_rectangle(self, hit: dict[str, Any]) -> bool:
        anchor = self.current_active_row()
        if anchor is None:
            return False
        ax = safe_float(anchor.get("x"), math.nan)
        ay = safe_float(anchor.get("y"), math.nan)
        center = hit.get("center", (math.nan, math.nan))
        bx = safe_float(center[0] if isinstance(center, (tuple, list)) and len(center) >= 1 else math.nan, math.nan)
        by = safe_float(center[1] if isinstance(center, (tuple, list)) and len(center) >= 2 else math.nan, math.nan)
        if not all(math.isfinite(v) for v in [ax, ay, bx, by]):
            return False
        left, right = sorted([ax, bx])
        top, bottom = sorted([ay, by])
        rows = self.session.frame_rows(self.current_frame, drawable_only=True)
        if rows.empty:
            return False
        selected = rows[
            pd.to_numeric(rows.get("x"), errors="coerce").between(left, right, inclusive="both")
            & pd.to_numeric(rows.get("y"), errors="coerce").between(top, bottom, inclusive="both")
        ]
        if selected.empty:
            return False
        self.selected_track_ids = set(pd.to_numeric(selected.get("track_id"), errors="coerce").dropna().astype(int).tolist())
        self.selected_uids = set(str(uid) for uid in selected.get("_review_uid", pd.Series(dtype=str)).dropna().tolist())
        tid = safe_int(hit.get("track_id"), None)
        uid = str(hit.get("uid") or "")
        if tid is not None:
            self.active_track_id = tid
        if uid:
            self.active_uid = uid
        self.selected_manual_keys = set()
        self.selected_manual_whole_track_names = set()
        self.selection_indicator_prefer_manual = False
        return True

    def handle_preview_double_click(self, x: int, y: int) -> None:
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None and lab.active():
            lab.isolate(lab.inspect(x, y))

    @browse_selection
    def handle_canvas_click(self, x: int, y: int, ctrl: bool, shift: bool) -> None:
        if not self.require_video_index():
            return
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None and lab.active():
            row = lab.inspect(x, y)
            if row is not None:
                from PySide6.QtGui import QCursor
                lab.focus(row, accumulate=bool(ctrl or shift))
                QToolTip.showText(QCursor.pos(), lab.summary(row), self.canvas)
            return
        if self.picking_avoid_color:
            self.picking_avoid_color = False
            frame = self.read_video_frame(self.current_frame)
            if frame is not None and 0 <= int(y) < frame.shape[0] and 0 <= int(x) < frame.shape[1]:
                b, g, r = frame[int(y), int(x)].tolist()
                self.append_avoid_color((int(r), int(g), int(b)))
                self.statusBar().showMessage(tr('Added avoided color rgb({v0}, {v1}, {v2}).', v0=(int(r)), v1=(int(g)), v2=(int(b))))
            return
        if self.handle_scale_left_click(float(x), float(y), ctrl=bool(ctrl)):
            return
        if self.setting_axis_origin:
            self.axis_origin_reference_frame = int(self.current_frame)
            self.setting_axis_origin = False
            self.canvas.allow_outside_click = False
            hive = self.hive_point_in_reference()
            current_hive = (self.camera_canvas_transform_point(
                self.camera_reference_matrix(self.hive_reference_frame(), expanded=False), *hive)
                if hive is not None else None)
            if current_hive is not None and math.hypot(float(x) - current_hive[0], float(y) - current_hive[1]) <= 18:
                self.axis_origin_x_px, self.axis_origin_y_px = hive
                self.axis_origin_reference_frame = self.hive_reference_frame()
            else:
                self.axis_origin_x_px = float(x)
                self.axis_origin_y_px = float(y)
            self.commit_info_points({'axis_origin': dict(
                x=self.axis_origin_x_px, y=self.axis_origin_y_px, frame=self.axis_origin_reference_frame)},
                note='Set axis origin')
            self.update_axis_origin_label()
            self.refresh_display()
            return
        if self.setting_hive:
            self._hive_preview_fixed = True
            if not (0 <= x < self.session.width and 0 <= y < self.session.height):
                self._hive_point_draft = None
            else:
                point = (float(x), float(y))
                self._hive_point_draft = tuple(round(value) for value in point)
                self._hive_reference_frame_draft = int(self.current_frame)
            self.update_point_buttons()
            return
        if self.setting_camera_motion_anchor:
            self.set_camera_motion_anchor_at(float(x), float(y))
            return
        if (
            self.selected_camera_anchor_index is not None
            and hasattr(self, "camera_tab_widget")
            and hasattr(self, "command_mode_tabs")
            and self.command_mode_tabs.currentWidget() is self.camera_tab_widget
        ):
            self.set_camera_motion_anchor_at(float(x), float(y))
            return
        change_keys = self.active_change_keys()
        if change_keys and "x" in change_keys and "y" in change_keys:
            self.x_edit.setText(str(int(x)))
            self.y_edit.setText(str(int(y)))
            self.update_change_preview()
            # Flush paint requests before queued interpolation/trail work.
            QApplication.sendPostedEvents(None, QEvent.Type.UpdateRequest)
            self.statusBar().showMessage(tr("Box x/y captured. Press Apply to update the selected range."))
            return
        if (self.tracking_input.tracking_input_active() or
                self.change_continuous_check.isChecked() and self.apply_change_btn.isChecked()):
            return
        identity_key = getattr(self, 'setting_identity_point', None)
        if identity_key:
            hits = self.session.hit_test(self.current_frame, x, y)
            if hits:
                hit = hits[0]
                tid = safe_int(hit.get('track_id'), None)
                if tid is not None:
                    self._identity_point_draft = tid
                    self.selected_track_ids = {tid}
                    self.active_track_id = tid
                    self.selected_uids = {str(hit.get('uid'))}
                    self.active_uid = str(hit.get('uid'))
                    self.show_frame(self.current_frame, update_panels=True)
                    self.update_point_buttons()
            return
        manual_hit = self.hit_manual_point(x, y)
        if manual_hit is not None:
            self.select_manual_point(manual_hit, ctrl=ctrl)
            return
        hits = self.session.hit_test(self.current_frame, x, y)
        if not hits:
            if not ctrl:
                self.clear_selection()
                if self.selected_camera_anchor_index is not None:
                    self.clear_camera_anchor_selection(refresh=False)
            self.x_edit.setText(str(int(x)))
            self.y_edit.setText(str(int(y)))
            self.show_frame(self.current_frame, update_panels=True)
            return
        hit = hits[0]
        self.release_binding_table_field_source()
        self.release_id_input_user_ownership()
        tid = safe_int(hit.get("track_id"), None)
        uid = str(hit.get("uid"))
        if tid is None:
            return
        added_selection = True
        if self.id_pick_mode and self.id_edit_page_active():
            self.fill_id_pair_pick(int(tid), int(self.current_frame))
            target_id = safe_int(self.merge_target_edit.text(), None)
            source_text = self.merge_source_edit.text().strip() or "-"
            self.update_slider_marks()
            self.statusBar().showMessage(
                tr('ID Select: target={v0}, source={v1}.', v0=(display_track_id(target_id) if target_id is not None else '-'), v1=(source_text))
            )
            return
        if shift and self.active_track_id is not None:
            self.selected_manual_keys = set()
            self.selected_manual_whole_track_names = set()
            self.selection_indicator_prefer_manual = False
            if not self.select_box_rectangle(hit):
                self.selected_track_ids.add(tid)
                self.selected_uids.add(uid)
                self.active_track_id = tid
                self.active_uid = uid
        elif ctrl:
            if tid in self.selected_track_ids:
                self.selected_track_ids.remove(tid)
                self.selected_uids.discard(uid)
                added_selection = False
            else:
                self.selected_track_ids.add(tid)
                self.selected_uids.add(uid)
                self.active_track_id = tid
                self.active_uid = uid
                added_selection = True
            self.selection_indicator_prefer_manual = False
        else:
            self.selected_manual_keys = set()
            self.selected_manual_whole_track_names = set()
            self.hive_selected = False
            if hasattr(self, "hive_btn"):
                self.hive_btn.setChecked(False)
            self.selected_track_ids = {tid}
            self.selected_uids = {uid}
            self.active_track_id = tid
            self.active_uid = uid
            self.selection_indicator_prefer_manual = False
        self.sync_range_after_id_selection()
        if added_selection:
            self.request_selection_indicator(self.current_frame, target=self.selection_indicator_target_for_uid(uid))
        else:
            self.clear_selection_indicator()
        self.show_frame(self.current_frame, update_panels=True)

    @browse_selection
    def frame_table_clicked(self, row_idx: int, col_idx: int) -> None:
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None and lab.active():
            item = self.frame_table.item(row_idx, 0)
            uid = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            row = next((r for r in lab.rows(self.current_frame) if r.get('_review_uid') == uid), None)
            if row is not None:
                lab.focus(row,accumulate=bool(QApplication.keyboardModifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)))
            return
        self.release_binding_table_field_source()
        self.release_id_input_user_ownership()
        modifiers = QApplication.keyboardModifiers()
        if modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return
        if len(self.selected_table_rows(self.frame_table)) > 1:
            return
        item = self.frame_table.item(row_idx, 0)
        if item is None:
            return
        uid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        tid = safe_int(item.data(Qt.ItemDataRole.UserRole + 1), None)
        if uid and tid is not None:
            self.selected_manual_keys = set()
            self.selected_manual_whole_track_names = set()
            self.selected_track_ids = {tid}
            self.selected_uids = {uid}
            self.active_track_id = tid
            self.active_uid = uid
            self.hive_selected = False
            self.selection_indicator_prefer_manual = False
            self.sync_range_after_id_selection()
            self.request_selection_indicator(self.current_frame, target=self.selection_indicator_target_for_uid(uid))
            self.show_frame(self.current_frame, update_panels=True)

    @browse_selection
    def track_table_clicked(self, row_idx: int, col_idx: int) -> None:
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None and lab.active():
            item = self.track_table.item(row_idx, 0)
            if item is not None:
                frame = item.data(Qt.ItemDataRole.UserRole + 2)
                if frame is not None:
                    self.sync_video_to_frame(int(frame), update_panels=True)
                    selected = next((r for r in lab.source.rows(int(frame)) if r['_preview_key'] == lab.focus_key), None)
                    if selected is not None:
                        lab.focus(selected)
            return
        self.release_binding_table_field_source()
        self.release_id_input_user_ownership()
        modifiers = QApplication.keyboardModifiers()
        if modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return
        if len(self.selected_table_rows(self.track_table)) > 1:
            return
        item = self.track_table.item(row_idx, 0)
        if item and item.text().startswith("GAP"):
            return
        if item and str(item.data(Qt.ItemDataRole.UserRole + 4) or "") == "manual":
            name = str(item.data(Qt.ItemDataRole.UserRole) or "")
            frame = safe_int(item.data(Qt.ItemDataRole.UserRole + 2), self.current_frame) or self.current_frame
            point_order = safe_int(item.data(Qt.ItemDataRole.UserRole + 3), None)
            if name:
                self.selected_track_ids = set()
                self.selected_uids = set()
                self.active_track_id = None
                self.active_uid = None
                self.active_manual_track_name = name
                self.active_manual_frame = int(frame)
                self.selected_manual_keys = {(name, int(frame), point_order)}
                self.selected_manual_whole_track_names = set()
                self.selection_indicator_prefer_manual = True
                self.set_manual_id_edit_text()
                self.set_range_to_selected_manual()
                key = (name, int(frame), point_order)
                self.request_selection_indicator(int(frame), target=self.selection_indicator_target_for_manual_key(key))
                self.sync_video_to_frame(int(frame), update_panels=True)
            return
        uid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        tid = safe_int(item.data(Qt.ItemDataRole.UserRole + 1), None)
        frame = safe_int(item.data(Qt.ItemDataRole.UserRole + 2), self.current_frame) or self.current_frame
        if uid and tid is not None:
            self.selected_manual_keys = set()
            self.selected_manual_whole_track_names = set()
            self.active_uid = uid
            self.active_track_id = tid
            self.selected_track_ids = {tid}
            self.selected_uids = {uid}
            self.selection_indicator_prefer_manual = False
            self.sync_range_after_id_selection()
            self.request_selection_indicator(frame, target=self.selection_indicator_target_for_uid(uid))
            self.sync_video_to_frame(frame, update_panels=True)

    @browse_selection
    def clear_selection(self) -> None:
        self.release_binding_table_field_source()
        self._match_linked_auto_ids.clear()
        self._match_linked_manual_names.clear()
        self._selected_binding_segment_keys = set()
        if hasattr(self, "manual_binding_table"):
            self.manual_binding_table.clearSelection()
        self.selected_track_ids = set()
        self.selected_uids = set()
        self.selected_manual_keys = set()
        self.selected_manual_whole_track_names = set()
        self.active_track_id = None
        self.active_uid = None
        # Keep the Manual traj summary cursor on the last reviewed track while
        # clearing the actual annotation selection.
        self.selection_indicator_prefer_manual = False
        self.sync_tracking_selection()
        self.clear_selection_indicator()
        if hasattr(self, "id_edit"):
            self._id_input_user_owned = False
            self.set_id_edit_text(set(), force=True)
        if hasattr(self, "range_edit"):
            self.range_edit.clear()
        if hasattr(self, "match_bind_ids_edit"):
            self.match_bind_ids_edit.clear()
        if hasattr(self, "match_bind_range_edit"):
            self.match_bind_range_edit.clear()
        self.update_id_color_button()
        self.update_slider_marks()
        self.show_frame(self.current_frame, update_panels=True)

    def reset_range_to_current(self) -> None:
        self.clear_filter_edit_scope()
        self._local_box_selection = None
        self.set_range_to_current(preserve_all_frames=True)
        self.range_edit.setModified(False)
        self.update_selected_info()
        self.update_slider_marks()

    def set_range_to_selected_all(self) -> None:
        if not self.selected_track_ids and not self.selected_manual_keys:
            return
        frames = sorted(set(int(frame) for frame in self.selected_selection_frames()))
        if not frames:
            return
        self._range_guard = True
        # All frames controls command scope; Range remains an informative view
        # of the selected annotations' real occurrence ranges.
        self.range_edit.setText(ranges_to_text(contiguous_ranges(frames)))
        self.all_frames_check.setChecked(True)
        self._range_guard = False

    def sync_range_after_id_selection(self, *, preserve_all_frames: bool = False) -> None:
        self.sync_tracking_selection()
        self.set_selection_id_edit_text()
        if hasattr(self, "all_frames_check") and self.all_frames_check.isChecked() and (self.selected_track_ids or self.selected_manual_keys):
            self.set_range_to_selected_all()
        else:
            self.set_range_to_current(preserve_all_frames=preserve_all_frames)

    def set_range_to_current(self, *, preserve_all_frames: bool = False) -> None:
        self._range_guard = True
        if not preserve_all_frames:
            self.all_frames_check.setChecked(False)
        self.range_edit.setText(str(int(self.current_frame)))
        self._range_guard = False

    def range_text_edited(self) -> None:
        if self._range_guard:
            return
        self.range_edit.setModified(True)
        self.clear_filter_edit_scope()
        # The checkbox is authoritative.  Users may leave or paste any text in
        # Range while All frames is enabled; every Edit command still receives
        # the full session range until the checkbox is explicitly cleared.
        self.update_selected_info()

    def all_frames_changed(self) -> None:
        if self._range_guard:
            return
        if not self.range_edit.isModified():
            if not self.all_frames_check.isChecked():
                self.set_range_to_current(preserve_all_frames=True)
            elif self.selected_track_ids or self.selected_manual_keys:
                self.set_range_to_selected_all()
        self.update_selected_info()
