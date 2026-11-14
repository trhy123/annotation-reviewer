from __future__ import annotations
from app.i18n import tr
from matching.manual_track_matching import manual_points_by_frame
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from typing import Iterable
from media.video_timeline import get_video_timeline
from media.video_timeline import stamp_manual_rows
import math
import numpy as np
import pandas as pd
import time


class OperationsManual_EditMixin:
    def manual_track_edit_mask(self, track: pd.DataFrame, ranges: list[tuple[int, int]] | None = None) -> pd.Series:
        if track.empty:
            return pd.Series(False, index=track.index)
        name = str(track.get("manual_track_name", pd.Series([""])).iloc[0])
        frames = self.manual_aligned_frames_for_track(track)
        names = self.manual_selection_names_for_edit()
        mask = pd.Series(name in names, index=track.index)
        if ranges:
            range_mask = pd.Series(False, index=track.index)
            rounded = frames.round().astype("Int64")
            for start, end in ranges:
                a, b = sorted([int(start), int(end)])
                range_mask |= rounded.between(a, b, inclusive="both").fillna(False)
            mask &= range_mask
        return mask.fillna(False)

    def manual_selected_row_count(self, ranges: list[tuple[int, int]] | None = None) -> int:
        if self.manual_bundle is None:
            return 0
        total = 0
        for track in self.manual_bundle.tracks:
            total += int(self.manual_track_edit_mask(track, ranges).sum())
        return total

    def refresh_manual_points_for_frames(
        self,
        frames: Iterable[int],
    ) -> None:
        """Rebuild only changed manual-point frame buckets during staging."""
        if self.manual_bundle is None:
            return
        frame_set = {
            int(value)
            for value in frames
            if safe_int(value, None) is not None
        }
        if not frame_set:
            return
        alignment = self.current_manual_alignment()
        source_frames = {
            int(frame) - int(alignment.frame_shift)
            for frame in frame_set
        }
        changed_tracks: list[pd.DataFrame] = []
        for track in self.manual_bundle.tracks:
            if track.empty or "manual_frame_in_video" not in track.columns:
                continue
            raw_frames = pd.to_numeric(
                track["manual_frame_in_video"],
                errors="coerce",
            ).round().astype("Int64")
            subset = track.loc[raw_frames.isin(sorted(source_frames))]
            if not subset.empty:
                changed_tracks.append(subset)
        rebuilt = manual_points_by_frame(changed_tracks, alignment)
        for frame in frame_set:
            points = rebuilt.get(int(frame), [])
            if points:
                self.manual_points_by_frame[int(frame)] = points
            else:
                self.manual_points_by_frame.pop(int(frame), None)
        if hasattr(self, 'overlay_data_store'):
            self.overlay_data_store.invalidate(
                "manual",
                "selection",
                "trail",
                frame_ids=sorted(frame_set),
            )

    def rebuild_manual_track_views(
        self,
        message: str = "manual track edited",
        *,
        affected_manual_names: set[str] | None = None,
        affected_frames: set[int] | None = None,
    ) -> None:
        if self.manual_bundle is None:
            return
        self._annotation_revision += 1
        if hasattr(self,'filter_controller'):
            self.filter_controller.invalidate()
        self.manual_bundle.tracks = [track.reset_index(drop=True) for track in self.manual_bundle.tracks if not track.empty]
        self.manual_bundle.raw_df = pd.concat(self.manual_bundle.tracks, ignore_index=True) if self.manual_bundle.tracks else pd.DataFrame()
        self.manual_points_by_frame = manual_points_by_frame(self.manual_bundle.tracks, self.current_manual_alignment())
        has_binding_state = bool(
            not self.manual_binding_model.candidates.empty
            or any(
                transaction.effective
                for transaction in self.manual_binding_model.transactions.values()
            )
        )
        if has_binding_state:
            self.manual_binding_model.reconcile_working_state(
                self.session.working_df
            )
            names = {
                str(value).strip()
                for value in (affected_manual_names or set())
                if str(value).strip()
            }
            frames = {int(value) for value in (affected_frames or set())}
            if names and frames:
                self.manual_binding_model.mark_candidates_stale(
                    frames=frames,
                )
                self.manual_binding_model.build_view_snapshot(
                    self.session.working_df
                )
                self.schedule_local_manual_match(
                    frames=frames,
                    manual_track_names=names,
                )
            self.manual_match_df = self.manual_binding_model.candidates.copy()
            if self.manual_match_preview_active:
                self.rebuild_manual_match_preview_index(active=True)
                self.rebuild_consumed_source_preview_index()
        else:
            self.manual_match_df = pd.DataFrame()
            self.manual_summary_df = pd.DataFrame()
            self.clear_manual_match_preview_index()
            self._manual_match_source_revision = -1
        self.invalidate_manual_overlay_caches(refresh=False)
        self.update_manual_match_summary()
        self.sync_manual_match_button_state()
        self.update_manual_tables()
        self.update_slider_marks()
        self.refresh_display()
        self.statusBar().showMessage(tr(message))

    def apply_manual_delete(self, ranges: list[tuple[int, int]], *, names: set[str] | None = None) -> int:
        if self.manual_bundle is None:
            return 0
        changed = 0
        new_tracks: list[pd.DataFrame] = []
        snapshot_taken = False
        affected_names: set[str] = set()
        affected_frames: set[int] = set()
        for track in self.manual_bundle.tracks:
            self.processing_checkpoint()
            if names is None:
                mask = self.manual_track_edit_mask(track, ranges)
            else:
                frames = self.manual_aligned_frames_for_track(track)
                mask = pd.Series(False, index=track.index)
                for start, end in ranges:
                    mask |= frames.between(min(start, end), max(start, end))
                mask &= track['manual_track_name'].astype(str).isin(names)
            if mask.any() and not snapshot_taken:
                self.push_manual_undo()
                snapshot_taken = True
            if mask.any():
                affected_names.update(
                    str(value).strip()
                    for value in track.loc[
                        mask, "manual_track_name"
                    ].dropna().tolist()
                    if str(value).strip()
                )
                affected_frames.update(
                    int(value)
                    for value in self.manual_aligned_frames_for_track(track)
                    .loc[mask]
                    .dropna()
                    .round()
                    .astype(int)
                    .tolist()
                )
            changed += int(mask.sum())
            kept = track.loc[~mask].copy()
            if not kept.empty:
                new_tracks.append(kept.reset_index(drop=True))
        if changed:
            self.manual_bundle.tracks = new_tracks
            self.selected_manual_keys = set()
            self.rebuild_manual_track_views(
                f"manual delete: {changed} point(s)",
                affected_manual_names=affected_names,
                affected_frames=affected_frames,
            )
        return changed

    def apply_manual_class(self, ranges: list[tuple[int, int]], class_name: str) -> int:
        if self.manual_bundle is None:
            return 0
        cls = str(class_name or "").strip().lower() or "bee"
        changed = 0
        snapshot_taken = False
        affected_names: set[str] = set()
        affected_frames: set[int] = set()
        for idx, track in enumerate(self.manual_bundle.tracks):
            self.processing_checkpoint()
            mask = self.manual_track_edit_mask(track, ranges)
            if not mask.any():
                continue
            if not snapshot_taken:
                self.push_manual_undo()
                snapshot_taken = True
            affected_names.update(
                str(value).strip()
                for value in track.loc[
                    mask, "manual_track_name"
                ].dropna().tolist()
                if str(value).strip()
            )
            affected_frames.update(
                int(value)
                for value in self.manual_aligned_frames_for_track(track)
                .loc[mask]
                .dropna()
                .round()
                .astype(int)
                .tolist()
            )
            work = track.copy()
            work.loc[mask, "manual_detection_class"] = cls
            work.loc[mask, "manual_track_role"] = f"{cls}_manual"
            self.manual_bundle.tracks[idx] = work
            changed += int(mask.sum())
        if changed:
            self.rebuild_manual_track_views(
                f"manual class {cls}: {changed} point(s)",
                affected_manual_names=affected_names,
                affected_frames=affected_frames,
            )
        return changed

    def apply_manual_update_points(
        self,
        ranges: list[tuple[int, int]],
        values: dict[str, float],
        *,
        record_undo: bool = True,
        refresh: bool = True,
        affected_frames_out: set[int] | None = None,
    ) -> int:
        if self.manual_bundle is None:
            return 0
        alignment = self.current_manual_alignment()
        changed = 0
        snapshot_taken = False
        affected_names: set[str] = set()
        affected_frames: set[int] = set()
        for idx, track in enumerate(self.manual_bundle.tracks):
            self.processing_checkpoint()
            mask = self.manual_track_edit_mask(track, ranges)
            if not mask.any():
                continue
            changed_mask = pd.Series(False, index=track.index)
            for key in ("x", "y"):
                if key not in values or not math.isfinite(
                    safe_float(values.get(key), math.nan)
                ):
                    continue
                source_col = f"{key}_px"
                if source_col not in track.columns:
                    changed_mask |= mask
                    continue
                target_value = float(values[key]) - (
                    float(alignment.dx_px)
                    if key == "x"
                    else float(alignment.dy_px)
                )
                current_values = pd.to_numeric(
                    track[source_col], errors="coerce"
                )
                changed_mask |= mask & (
                    current_values.isna()
                    | ~np.isclose(
                        current_values.astype(float),
                        float(target_value),
                        rtol=0.0,
                        atol=1e-9,
                    )
                )
            mask &= changed_mask
            if not mask.any():
                continue
            if record_undo and not snapshot_taken:
                self.push_manual_undo()
                snapshot_taken = True
            affected_names.update(
                str(value).strip()
                for value in track.loc[
                    mask, "manual_track_name"
                ].dropna().tolist()
                if str(value).strip()
            )
            affected_frames.update(
                int(value)
                for value in self.manual_aligned_frames_for_track(track)
                .loc[mask]
                .dropna()
                .round()
                .astype(int)
                .tolist()
            )
            work = track.copy()
            if "x" in values and math.isfinite(safe_float(values.get("x"), math.nan)):
                work.loc[mask, "x_px"] = float(values["x"]) - float(alignment.dx_px)
            if "y" in values and math.isfinite(safe_float(values.get("y"), math.nan)):
                work.loc[mask, "y_px"] = float(values["y"]) - float(alignment.dy_px)
            self.manual_bundle.tracks[idx] = work
            changed += int(mask.sum())
        if affected_frames_out is not None:
            affected_frames_out.update(affected_frames)
        if changed and refresh:
            self.rebuild_manual_track_views(
                f"manual position update: {changed} point(s)",
                affected_manual_names=affected_names,
                affected_frames=affected_frames,
            )
        elif changed:
            # Continuous editing already changed the source rows. Rebuilding
            # raw_df and every manual point on each frame made one staged move
            # scale with the complete manual annotation file. The final commit
            # still performs the authoritative full rebuild once.
            self.refresh_manual_points_for_frames(affected_frames)
            self._manual_rows_cache_key = None
            self._manual_rows_cache = pd.DataFrame()
            self._vector_trails_frame_cache_key = None
            self._vector_trails_frame_cache = []
        return changed

    def apply_manual_add_points(self, track_name: str, ranges: list[tuple[int, int]], box: dict[str, float], class_name: str) -> int:
        if self.manual_bundle is None:
            return 0
        name = str(track_name).strip()
        if not name:
            return 0
        alignment = self.current_manual_alignment()
        cls = str(class_name or "").strip().lower() or "bee"
        frames = self.frames_from_ranges(ranges)
        if not frames:
            return 0
        self.push_manual_undo()
        target_idx = None
        for idx, track in enumerate(self.manual_bundle.tracks):
            self.processing_checkpoint()
            if not track.empty and str(track.get("manual_track_name", pd.Series([""])).iloc[0]) == name:
                target_idx = idx
                break
        if target_idx is None:
            track_index = max([safe_int(track.get("manual_track_index", pd.Series([0])).iloc[0], 0) or 0 for track in self.manual_bundle.tracks] or [0]) + 1
            base = pd.DataFrame()
        else:
            base = self.manual_bundle.tracks[target_idx].copy()
            track_index = safe_int(base.get("manual_track_index", pd.Series([0])).iloc[0], 0) or (target_idx + 1)
        next_order = safe_int(pd.to_numeric(base.get("point_order", pd.Series(dtype=float)), errors="coerce").dropna().max(), 0) or 0
        rows = []
        for offset, frame in enumerate(frames, start=1):
            rows.append(
                {
                    "track_index": int(track_index),
                    "manual_track_index": int(track_index),
                    "manual_track_name": name,
                    "manual_track_role": f"{cls}_manual",
                    "manual_detection_class": cls,
                    "point_order": int(next_order + offset),
                    "manual_frame_in_video": int(frame) - int(alignment.frame_shift),
                    "frame_reverse_abs": int(frame) - int(alignment.frame_shift),
                    "x_px": float(box["x"]) - float(alignment.dx_px),
                    "y_px": float(box["y"]) - float(alignment.dy_px),
                    "manual_input_interpolated": 0,
                }
            )
        stamp_manual_rows(rows, get_video_timeline(self.session.video_path), alignment.frame_shift)
        merged = pd.concat([base, pd.DataFrame(rows)], ignore_index=True).sort_values(["manual_frame_in_video", "point_order"], na_position="last").reset_index(drop=True)
        if target_idx is None:
            self.manual_bundle.tracks.append(merged)
        else:
            self.manual_bundle.tracks[target_idx] = merged
        self.rebuild_manual_track_views(
            f"manual add: {len(rows)} point(s) to {name}",
            affected_manual_names={name},
            affected_frames={int(frame) for frame in frames},
        )
        return len(rows)

    def apply_manual_rename(self, new_name: str, ranges: list[tuple[int, int]] | None = None) -> int:
        if self.manual_bundle is None:
            return 0
        new_name = str(new_name or "").strip()
        if not new_name:
            return 0
        changed = 0
        snapshot_taken = False
        affected_names: set[str] = {new_name}
        affected_frames: set[int] = set()
        for idx, track in enumerate(self.manual_bundle.tracks):
            self.processing_checkpoint()
            mask = self.manual_track_edit_mask(track, ranges)
            if not mask.any():
                continue
            if not snapshot_taken:
                self.push_manual_undo()
                snapshot_taken = True
            affected_names.update(
                str(value).strip()
                for value in track.loc[
                    mask, "manual_track_name"
                ].dropna().tolist()
                if str(value).strip()
            )
            affected_frames.update(
                int(value)
                for value in self.manual_aligned_frames_for_track(track)
                .loc[mask]
                .dropna()
                .round()
                .astype(int)
                .tolist()
            )
            work = track.copy()
            work.loc[mask, "manual_track_name"] = new_name
            self.manual_bundle.tracks[idx] = work
            changed += int(mask.sum())
        if changed:
            self.selected_manual_keys = set()
            self.rebuild_manual_track_views(
                f"manual rename: {new_name} ({changed} point(s))",
                affected_manual_names=affected_names,
                affected_frames=affected_frames,
            )
        return changed

    def ensure_selected_manual_points_as_rows(self) -> set[int]:
        if not self.selected_manual_keys or self.session.working_df.empty:
            return set()
        selected_frames_before_promote = self.selected_manual_frames()
        df = self.session.working_df
        required_cols = [
            "manual_track_name",
            "manual_identity",
            "manual_track_role",
            "manual_match_status",
            "manual_point_order",
            "manual_frame_aligned",
            "manual_x_aligned_px",
            "manual_y_aligned_px",
            "position_source",
            "source",
            "state",
            "detected",
            "confidence",
            "raw_track_id",
            "review_edit_status",
            "review_edit_time",
            "review_edit_op",
            "review_edit_note",
        ]
        for col in required_cols:
            if col not in df.columns:
                df[col] = pd.NA
        selected_ids: set[int] = set()
        selected_uids: set[str] = set()
        added_rows: list[dict[str, Any]] = []
        template = df.iloc[0].to_dict()
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        for key in sorted(self.selected_manual_keys, key=lambda item: (str(item[0]), -1 if item[1] is None else int(item[1]), -1 if item[2] is None else int(item[2]))):
            point = self.manual_point_from_key(key)
            if point is None:
                continue
            frame = safe_int(point.get("frame"), None)
            x = safe_float(point.get("x"), math.nan)
            y = safe_float(point.get("y"), math.nan)
            if frame is None or not math.isfinite(x) or not math.isfinite(y):
                continue
            name = str(point.get("name", "")).strip()
            point_order = safe_int(point.get("point_order"), None)
            cls = str(point.get("class", "")).strip().lower() or "bee"
            track_id = self.manual_track_id_for_point(point)
            selected_ids.add(int(track_id))
            mask = (
                df["manual_track_name"].astype(str).eq(name)
                & pd.to_numeric(df.get("manual_frame_aligned"), errors="coerce").round().astype("Int64").eq(int(frame)).fillna(False)
                & pd.to_numeric(df.get("manual_point_order"), errors="coerce").round().astype("Int64").eq(int(point_order) if point_order is not None else -999999).fillna(False)
            )
            if point_order is None:
                mask = (
                    df["manual_track_name"].astype(str).eq(name)
                    & pd.to_numeric(df.get("manual_frame_aligned"), errors="coerce").round().astype("Int64").eq(int(frame)).fillna(False)
                )
            existing = df[mask]
            if not existing.empty:
                uid = str(existing.iloc[0].get("_review_uid", ""))
                if uid:
                    selected_uids.add(uid)
                continue
            w, h = self.default_manual_box_size(cls)
            row = {col: template.get(col, pd.NA) for col in df.columns}
            uid = f"manual:{timestamp}:{name}:{frame}:{point_order if point_order is not None else 0}"
            row.update(
                {
                    "frame": int(frame),
                    "track_id": int(track_id),
                    "raw_track_id": pd.NA,
                    "class": cls if cls in {"bee", "hornet"} else "bee",
                    "detected": 0,
                    "confidence": np.nan,
                    "x": float(x),
                    "y": float(y),
                    "w": float(w),
                    "h": float(h),
                    "source": "manual_edit",
                    "state": "active",
                    "manual_track_name": name,
                    "manual_identity": name,
                    "manual_track_role": str(point.get("role", "")),
                    "manual_match_status": "manual_edit",
                    "manual_point_order": point_order,
                    "manual_frame_aligned": int(frame),
                    "manual_x_aligned_px": float(x),
                    "manual_y_aligned_px": float(y),
                    "position_source": "manual_edit",
                    "review_edit_status": "added",
                    "review_edit_time": timestamp,
                    "review_edit_op": "manual_edit",
                    "review_edit_note": "promoted from raw manual trajectory point",
                    "_review_uid": uid,
                }
            )
            selected_uids.add(uid)
            added_rows.append(row)
        if added_rows:
            self.session.working_df = pd.concat([self.session.working_df, pd.DataFrame(added_rows)], ignore_index=True)
            self.session.rebuild_indexes()
            changed_idx = pd.Index(range(len(self.session.working_df) - len(added_rows), len(self.session.working_df)))
            frames = {safe_int(row.get("frame"), 0) or 0 for row in added_rows}
            self.session._recompute_partial(affected_frames=frames, affected_tracks=selected_ids, changed_idx=changed_idx)
            self.session.dirty = True
        self.selected_track_ids = set(selected_ids)
        self.selected_uids = set(selected_uids)
        self.selected_manual_keys = set()
        if selected_ids:
            self.active_track_id = min(selected_ids)
        if selected_uids:
            self.active_uid = sorted(selected_uids)[0]
        self.set_id_edit_text(self.selected_track_ids)
        if selected_frames_before_promote:
            self._range_guard = True
            if hasattr(self, "all_frames_check"):
                self.all_frames_check.setChecked(False)
            self.range_edit.setText(ranges_to_text(contiguous_ranges(selected_frames_before_promote)))
            self._range_guard = False
        else:
            self.sync_range_after_id_selection()
        return selected_ids
