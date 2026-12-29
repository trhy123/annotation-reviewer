from __future__ import annotations
from app.i18n import tr
from PySide6.QtWidgets import QMessageBox
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import display_track_id
from core.reviewer_core import parse_frame_ranges
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from typing import Iterable
import math
import numpy as np
import pandas as pd
from matching.action_models import BindingActionItemResult, BindingActionResult, BindingFramePlan


class OperationsBinding_ActionsMixin:
    def binding_action_request_from_segment(
        self,
        segment: dict[str, Any],
    ) -> dict[str, Any] | None:
        name = str(segment.get("manual_track_name", "")).strip()
        if not name:
            return None
        frames = {
            int(value)
            for value in segment.get("frames", [])
            if safe_int(value, None) is not None
        }
        if not frames:
            frames = {
                int(frame)
                for start, end in segment.get("frame_ranges", [])
                for frame in range(int(start), int(end) + 1)
            }
        if not frames:
            return None
        segment_mode = str(segment.get("mode", "") or "").strip().lower()
        segment_review_state = str(
            segment.get("review_state", "") or ""
        ).strip()
        candidate_hints: dict[int, dict[str, Any]] = {}
        segment_hints = segment.get("candidate_hints", {})
        if segment_mode == "candidate" and isinstance(segment_hints, dict):
            candidate_hints.update(
                {
                    int(frame): dict(hint)
                    for frame, hint in segment_hints.items()
                    if safe_int(frame, None) is not None
                    and isinstance(hint, dict)
                }
            )
        for frame in frames:
            if segment_mode != "candidate":
                break
            if int(frame) in candidate_hints:
                continue
            state = self.manual_binding_model.view_snapshot.state(name, int(frame))
            if (
                state is None
                or state.mode != "candidate"
                or state.candidate_auto_id is None
            ):
                continue
            candidate_hints[int(frame)] = {
                "manual_track_name": name,
                "manual_frame_aligned": int(frame),
                "source_uid": str(state.source_uid or ""),
                "detection_track_id": int(state.candidate_auto_id),
                "detection_frame": int(state.candidate_frame or frame),
                "matched_detection_class": str(state.matched_class or ""),
                "matched_x_px": float(state.candidate_x),
                "matched_y_px": float(state.candidate_y),
                "matched_confidence": float(state.candidate_confidence),
                "_candidate_source_frame": int(state.candidate_frame or frame),
                "_candidate_source_track_id": int(state.candidate_auto_id),
                "_candidate_source_class": str(state.matched_class or ""),
                "_candidate_source_x": float(state.candidate_x),
                "_candidate_source_y": float(state.candidate_y),
                "_candidate_source_w": float(state.candidate_w),
                "_candidate_source_h": float(state.candidate_h),
                "_candidate_source_confidence": float(
                    state.candidate_confidence
                ),
                "review_state": str(state.review_state or "Candidate"),
                "match_status": str(state.match_status or "matched"),
                "position_source_policy": str(
                    state.position_source or "detected"
                ),
            }
        # A segment row is an immutable action input. Normalise every hint
        # from the authoritative frame snapshot because the backing Candidate
        # dataframe row may have been cleared by a neighbouring Unbind/Bind.
        snapshot = self.manual_binding_model.view_snapshot
        for frame in frames:
            if segment_mode != "candidate":
                break
            state = snapshot.state(name, int(frame))
            state_auto_id = (
                safe_int(state.candidate_auto_id, None)
                if state is not None
                else None
            )
            if (
                state is None
                or state.mode != "candidate"
                or state_auto_id is None
            ):
                continue
            hint = dict(candidate_hints.get(int(frame), {}))
            def finite_state_value(value: Any, fallback_key: str) -> float:
                numeric = safe_float(value, math.nan)
                if math.isfinite(numeric):
                    return float(numeric)
                return safe_float(hint.get(fallback_key), math.nan)

            hint.update(
                {
                    "manual_track_name": name,
                    "manual_frame_aligned": int(frame),
                    "source_uid": str(state.source_uid or ""),
                    "detection_track_id": int(state_auto_id),
                    "detection_frame": int(state.candidate_frame or frame),
                    "matched_detection_class": str(state.matched_class or ""),
                    "matched_x_px": finite_state_value(
                        state.candidate_x, "matched_x_px"
                    ),
                    "matched_y_px": finite_state_value(
                        state.candidate_y, "matched_y_px"
                    ),
                    "matched_confidence": finite_state_value(
                        state.candidate_confidence, "matched_confidence"
                    ),
                    "_candidate_source_frame": int(
                        state.candidate_frame or frame
                    ),
                    "_candidate_source_track_id": int(state_auto_id),
                    "_candidate_source_class": str(
                        state.matched_class or ""
                    ),
                    "_candidate_source_x": finite_state_value(
                        state.candidate_x, "_candidate_source_x"
                    ),
                    "_candidate_source_y": finite_state_value(
                        state.candidate_y, "_candidate_source_y"
                    ),
                    "_candidate_source_w": finite_state_value(
                        state.candidate_w, "_candidate_source_w"
                    ),
                    "_candidate_source_h": finite_state_value(
                        state.candidate_h, "_candidate_source_h"
                    ),
                    "_candidate_source_confidence": finite_state_value(
                        state.candidate_confidence,
                        "_candidate_source_confidence",
                    ),
                    "review_state": str(
                        state.review_state or "Candidate"
                    ),
                    "match_status": str(
                        state.match_status or "matched"
                    ),
                    "position_source_policy": str(
                        state.position_source or "detected"
                    ),
                }
            )
            candidate_hints[int(frame)] = hint
        return {
            "manual_track_name": name,
            "auto_track_id": (
                None
                if segment_mode == "manual_only"
                else safe_int(segment.get("matched_auto_id"), None)
            ),
            "frames": tuple(sorted(frames)),
            "candidate_hints": candidate_hints,
            "frame_modes": {
                int(frame): segment_mode for frame in frames
            },
            "frame_review_states": {
                int(frame): segment_review_state for frame in frames
            },
        }

    def binding_candidate_hints(
        self,
        manual_track_name: str,
        frames: Iterable[int],
        auto_track_id: int | None = None,
    ) -> dict[int, dict[str, Any]]:
        """Snapshot exact candidate rows for one Binding action.

        Candidate/source UIDs can be replaced by a preceding Bind or Edit.
        Keeping the complete candidate row (not only its UID) gives the model
        the detection frame and aligned manual position needed to repair that
        identity against the current working dataframe.
        """
        name = str(manual_track_name).strip()
        frame_set = {
            int(value)
            for value in frames
            if safe_int(value, None) is not None
        }
        if not name or not frame_set:
            return {}
        rows = self.manual_binding_model.candidate_rows(name, frame_set)
        if rows.empty:
            rows = pd.DataFrame()
        if not rows.empty and auto_track_id is not None:
            auto_values = pd.to_numeric(
                rows.get("detection_track_id"),
                errors="coerce",
            ).round().astype("Int64")
            rows = rows.loc[auto_values.eq(int(auto_track_id))].copy()
        hints: dict[int, dict[str, Any]] = {}
        if not rows.empty:
            rows["_binding_frame"] = (
                pd.to_numeric(
                    rows.get("manual_frame_aligned"),
                    errors="coerce",
                )
                .round()
                .astype("Int64")
            )
            rows["_binding_priority"] = (
                rows.get(
                    "match_status",
                    pd.Series("", index=rows.index),
                )
                .fillna("")
                .astype(str)
                .str.lower()
                .map(
                    {
                        "matched_manual_override": 0,
                        "matched": 1,
                        "matched_auto_extension": 2,
                        "manual_fill": 3,
                    }
                )
                .fillna(10)
            )
            rows["_binding_distance"] = pd.to_numeric(
                rows.get(
                    "candidate_score",
                    rows.get(
                        "median_distance_px",
                        pd.Series(np.nan, index=rows.index),
                    ),
                ),
                errors="coerce",
            ).fillna(float("inf"))
            rows = rows.sort_values(
                [
                    "_binding_frame",
                    "_binding_priority",
                    "_binding_distance",
                ],
                kind="mergesort",
            )
            for _, row in rows.iterrows():
                frame = safe_int(row.get("_binding_frame"), None)
                if frame is None or int(frame) in hints:
                    continue
                hint = row.drop(
                    labels=[
                        "_binding_frame",
                        "_binding_priority",
                        "_binding_distance",
                    ],
                    errors="ignore",
                ).to_dict()
                hints[int(frame)] = hint
        snapshot = self.manual_binding_model.view_snapshot
        for frame in frame_set:
            state = snapshot.state(name, int(frame))
            state_auto_id = (
                safe_int(state.candidate_auto_id, None)
                if state is not None
                else None
            )
            if (
                state is None
                or state.mode != "candidate"
                or state_auto_id is None
                or (
                    auto_track_id is not None
                    and int(state_auto_id) != int(auto_track_id)
                )
            ):
                continue
            hint = dict(hints.get(int(frame), {}))
            def finite_state_value(value: Any, fallback_key: str) -> float:
                numeric = safe_float(value, math.nan)
                if math.isfinite(numeric):
                    return float(numeric)
                return safe_float(hint.get(fallback_key), math.nan)

            hint.update({
                "manual_track_name": name,
                "manual_frame_aligned": int(frame),
                "source_uid": str(state.source_uid or ""),
                "detection_track_id": int(state_auto_id),
                "detection_frame": int(state.candidate_frame or frame),
                "matched_detection_class": str(state.matched_class or ""),
                "matched_x_px": finite_state_value(
                    state.candidate_x, "matched_x_px"
                ),
                "matched_y_px": finite_state_value(
                    state.candidate_y, "matched_y_px"
                ),
                "matched_confidence": finite_state_value(
                    state.candidate_confidence, "matched_confidence"
                ),
                "_candidate_source_frame": int(state.candidate_frame or frame),
                "_candidate_source_track_id": int(state_auto_id),
                "_candidate_source_class": str(state.matched_class or ""),
                "_candidate_source_x": finite_state_value(
                    state.candidate_x, "_candidate_source_x"
                ),
                "_candidate_source_y": finite_state_value(
                    state.candidate_y, "_candidate_source_y"
                ),
                "_candidate_source_w": finite_state_value(
                    state.candidate_w, "_candidate_source_w"
                ),
                "_candidate_source_h": finite_state_value(
                    state.candidate_h, "_candidate_source_h"
                ),
                "_candidate_source_confidence": finite_state_value(
                    state.candidate_confidence,
                    "_candidate_source_confidence",
                ),
                "review_state": str(state.review_state or "Candidate"),
                "match_status": str(state.match_status or "matched"),
                "position_source_policy": str(
                    state.position_source or "detected"
                ),
            })
            hints[int(frame)] = hint
        return hints

    def pending_binding_action_requests(self) -> list[dict[str, Any]]:
        override = getattr(self, "_binding_action_requests_override", None)
        if override is not None:
            return self.coalesce_binding_action_requests(
                [dict(value) for value in override]
            )
        if bool(getattr(self, "_binding_table_action_source_active", False)):
            return self.coalesce_binding_action_requests(
                [
                    dict(value)
                    for value in getattr(
                        self,
                        "_binding_table_action_requests",
                        [],
                    )
                ]
            )
        return self.binding_action_requests_from_fields()

    def binding_action_requests_from_fields(self) -> list[dict[str, Any]]:
        """Build Binding actions only from the visible involved fields.

        Binding-table selection is allowed to populate these fields, but it is
        never a second hidden input once the user edits them.
        """
        if not hasattr(self, "match_bind_ids_edit"):
            return []
        track_name = self.current_manual_binding_track_name()
        if not track_name:
            return []
        frame = int(self.active_manual_frame or self.current_frame)
        range_text = (
            self.match_bind_range_edit.text().strip()
            if hasattr(self, "match_bind_range_edit")
            else ""
        )
        if range_text:
            try:
                ranges = parse_frame_ranges(
                    range_text,
                    min_frame=int(self.session.min_frame or 1),
                    max_frame=int(self.session.max_frame or max(1, frame)),
                    default_start=frame,
                    default_end=frame,
                )
            except ValueError:
                return []
            frames = sorted(
                {
                    int(value)
                    for start, end in ranges
                    for value in range(int(start), int(end) + 1)
                }
            )
        else:
            frames = [frame]
        if not frames:
            return []

        # The involved field is the authoritative operation input. Do not
        # silently discard an ID merely because an adjacent Bind consumed its
        # current rows or an Edit is still rebuilding the local candidate
        # snapshot. ManualBindingModel performs the frame/class validation.
        auto_ids = sorted(
            self.parse_id_text(self.match_bind_ids_edit.text().strip())
        )
        if len(auto_ids) <= 1:
            auto_id = int(auto_ids[0]) if auto_ids else None
            request = {
                "manual_track_name": track_name,
                "auto_track_id": auto_id,
                "frames": tuple(frames),
            }
            hints = self.binding_candidate_hints(
                track_name,
                frames,
                auto_id,
            )
            if hints:
                request["candidate_hints"] = hints
            return [request]

        # Multiple table rows may populate multiple automatic IDs and a union
        # of ranges. Partition that visible range using the authoritative
        # per-frame candidate state instead of consulting table selection.
        allowed = {int(value) for value in auto_ids}
        grouped: dict[int | None, set[int]] = {}
        for requested_frame in frames:
            state = self.manual_binding_model.view_snapshot.state(
                track_name,
                int(requested_frame),
            )
            candidate_id = (
                safe_int(state.candidate_auto_id, None)
                if state is not None
                else None
            )
            key = int(candidate_id) if candidate_id in allowed else None
            grouped.setdefault(key, set()).add(int(requested_frame))
        return self.coalesce_binding_action_requests(
            [
                {
                    "manual_track_name": track_name,
                    "auto_track_id": auto_id,
                    "frames": tuple(sorted(grouped_frames)),
                    "candidate_hints": self.binding_candidate_hints(
                        track_name,
                        grouped_frames,
                        auto_id,
                    ),
                }
                for auto_id, grouped_frames in grouped.items()
                if grouped_frames
            ]
        )

    @staticmethod
    def coalesce_binding_action_requests(
        requests: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Combine table rows that perform the same operation into one model call."""
        grouped: dict[tuple[str, int | None], set[int]] = {}
        grouped_hints: dict[
            tuple[str, int | None],
            dict[int, dict[str, Any]],
        ] = {}
        grouped_modes: dict[tuple[str, int | None], dict[int, str]] = {}
        grouped_review_states: dict[
            tuple[str, int | None], dict[int, str]
        ] = {}
        order: list[tuple[str, int | None]] = []
        for request in requests:
            name = str(request.get("manual_track_name", "")).strip()
            auto_id = safe_int(request.get("auto_track_id"), None)
            if not name:
                continue
            key = (name, auto_id)
            if key not in grouped:
                grouped[key] = set()
                grouped_hints[key] = {}
                grouped_modes[key] = {}
                grouped_review_states[key] = {}
                order.append(key)
            grouped[key].update(
                int(value)
                for value in request.get("frames", ())
                if safe_int(value, None) is not None
            )
            hints = request.get("candidate_hints", {})
            if isinstance(hints, dict):
                grouped_hints[key].update(
                    {
                        int(frame): dict(hint)
                        for frame, hint in hints.items()
                        if safe_int(frame, None) is not None
                        and isinstance(hint, dict)
                    }
                )
            modes = request.get("frame_modes", {})
            if isinstance(modes, dict):
                grouped_modes[key].update(
                    {
                        int(frame): str(mode or "").strip().lower()
                        for frame, mode in modes.items()
                        if safe_int(frame, None) is not None
                    }
                )
            review_states = request.get("frame_review_states", {})
            if isinstance(review_states, dict):
                grouped_review_states[key].update(
                    {
                        int(frame): str(state or "").strip()
                        for frame, state in review_states.items()
                        if safe_int(frame, None) is not None
                    }
                )
        return [
            {
                "manual_track_name": name,
                "auto_track_id": auto_id,
                "frames": tuple(sorted(grouped[(name, auto_id)])),
                "candidate_hints": grouped_hints[(name, auto_id)],
                "frame_modes": grouped_modes[(name, auto_id)],
                "frame_review_states": grouped_review_states[(name, auto_id)],
            }
            for name, auto_id in order
            if grouped[(name, auto_id)]
        ]

    @staticmethod
    def _binding_candidate_hint_is_usable(hint: dict[str, Any] | None) -> bool:
        if not isinstance(hint, dict):
            return False
        auto_id = safe_int(
            hint.get(
                "_candidate_source_track_id",
                hint.get("detection_track_id"),
            ),
            None,
        )
        x = safe_float(
            hint.get("_candidate_source_x", hint.get("matched_x_px")),
            math.nan,
        )
        y = safe_float(
            hint.get("_candidate_source_y", hint.get("matched_y_px")),
            math.nan,
        )
        return auto_id is not None and math.isfinite(x) and math.isfinite(y)

    @staticmethod
    def _binding_hint_from_working_row(
        manual_track_name: str,
        frame: int,
        row: dict[str, Any],
    ) -> dict[str, Any]:
        auto_id = safe_int(row.get("track_id"), None)
        return {
            "manual_track_name": str(manual_track_name),
            "manual_frame_aligned": int(frame),
            "source_uid": str(row.get("_review_uid", "") or ""),
            "detection_track_id": auto_id,
            "detection_frame": int(frame),
            "matched_detection_class": str(row.get("class", "") or ""),
            "matched_x_px": safe_float(row.get("x"), math.nan),
            "matched_y_px": safe_float(row.get("y"), math.nan),
            "matched_w_px": safe_float(row.get("w"), math.nan),
            "matched_h_px": safe_float(row.get("h"), math.nan),
            "matched_confidence": safe_float(row.get("confidence"), 1.0),
            "_candidate_source_frame": int(frame),
            "_candidate_source_track_id": auto_id,
            "_candidate_source_class": str(row.get("class", "") or ""),
            "_candidate_source_x": safe_float(row.get("x"), math.nan),
            "_candidate_source_y": safe_float(row.get("y"), math.nan),
            "_candidate_source_w": safe_float(row.get("w"), math.nan),
            "_candidate_source_h": safe_float(row.get("h"), math.nan),
            "_candidate_source_confidence": safe_float(
                row.get("confidence"), 1.0
            ),
            "review_state": "Candidate",
            "match_status": "matched_auto_extension",
            "position_source_policy": "detected",
        }

    def prepare_binding_action_requests(
        self,
        requests: list[dict[str, Any]],
        action: str,
        working_df: pd.DataFrame,
    ) -> tuple[list[dict[str, Any]], list[BindingActionItemResult]]:
        """Freeze UI segments into executable per-frame plans before mutation."""
        snapshot = self.manual_binding_model.view_snapshot
        confirmed_by_track: dict[str, set[int]] = {}
        manual_contexts: dict[str, dict[str, Any]] = {}
        working_track_cache: dict[int, dict[int, dict[str, Any]]] = {}
        work_frames = pd.to_numeric(
            working_df.get("frame"), errors="coerce"
        ).round().astype("Int64")
        work_tracks = pd.to_numeric(
            working_df.get("track_id"), errors="coerce"
        ).round().astype("Int64")
        confirmed_source_by_key: dict[tuple[str, int], int | None] = {}
        if not working_df.empty:
            derived_values = working_df.get(
                "_bind_derived",
                pd.Series(False, index=working_df.index),
            ).fillna(False).astype(bool)
            owner_values = working_df.get(
                "_bind_manual_track",
                pd.Series("", index=working_df.index),
            ).fillna("").astype(str)
            source_values = pd.to_numeric(
                working_df.get(
                    "_bind_source_track_id",
                    working_df.get(
                        "manual_binding_source_track_id",
                        pd.Series(np.nan, index=working_df.index),
                    ),
                ),
                errors="coerce",
            )
            for index in working_df.index[
                derived_values & owner_values.str.strip().ne("")
            ]:
                frame = safe_int(work_frames.loc[index], None)
                if frame is None:
                    continue
                source_id = safe_int(source_values.loc[index], None)
                confirmed_source_by_key[
                    (str(owner_values.loc[index]).strip(), int(frame))
                ] = source_id

        def rows_for_auto(auto_id: int) -> dict[int, dict[str, Any]]:
            auto_id = int(auto_id)
            cached = working_track_cache.get(auto_id)
            if cached is not None:
                return cached
            mask = work_tracks.eq(auto_id) & work_frames.notna()
            frame_rows: dict[int, dict[str, Any]] = {}
            for index in working_df.index[mask]:
                row = working_df.loc[index].to_dict()
                frame = int(work_frames.loc[index])
                previous = frame_rows.get(frame)
                row_derived = bool(row.get("_bind_derived", False))
                previous_derived = (
                    bool(previous.get("_bind_derived", False))
                    if previous is not None
                    else True
                )
                if previous is None or (previous_derived and not row_derived):
                    frame_rows[frame] = row
            working_track_cache[auto_id] = frame_rows
            return frame_rows

        def manual_context(name: str) -> dict[str, Any]:
            cached = manual_contexts.get(name)
            if cached is not None:
                return cached
            rows = self.manual_track_rows(name)
            actual_points: dict[int, dict[str, Any]] = {}
            if not rows.empty:
                for _, point in rows.iterrows():
                    frame = safe_int(point.get("manual_frame_aligned"), None)
                    if frame is None:
                        continue
                    actual_points[int(frame)] = {
                        "x": safe_float(point.get("x"), math.nan),
                        "y": safe_float(point.get("y"), math.nan),
                        "class": str(point.get("class", "") or ""),
                    }
            runs, resolution_ranges = self.manual_source_continuity_runs(rows)
            run_ranges = [
                (int(min(run)), int(max(run)), tuple(sorted(set(run))))
                for run in runs
                if run
            ]
            true_gap_ranges = [
                (int(left_end) + 1, int(right_start) - 1)
                for (_left_start, left_end, _left),
                    (right_start, _right_end, _right)
                in zip(run_ranges, run_ranges[1:])
                if int(left_end) + 1 <= int(right_start) - 1
            ]
            actual_frames = set(actual_points)
            first_actual = min(actual_frames) if actual_frames else None
            last_actual = max(actual_frames) if actual_frames else None
            known_auto = sorted(
                (
                    int(frame),
                    int(state.candidate_auto_id),
                    str(state.matched_class or ""),
                )
                for (track_name, frame), state in snapshot.frames.items()
                if str(track_name) == name
                and state.candidate_auto_id is not None
                and not state.ignored
            )
            cached = {
                "rows": rows,
                "actual_points": actual_points,
                "actual_frames": actual_frames,
                "run_ranges": run_ranges,
                "resolution_ranges": [
                    (int(start), int(end))
                    for start, end in resolution_ranges
                ],
                "true_gap_ranges": true_gap_ranges,
                "first_actual": first_actual,
                "last_actual": last_actual,
                "known_auto": known_auto,
            }
            manual_contexts[name] = cached
            return cached

        def range_containing(
            frame: int,
            ranges: Iterable[tuple[int, int]],
        ) -> tuple[int, int] | None:
            return next(
                (
                    (int(start), int(end))
                    for start, end in ranges
                    if int(start) <= int(frame) <= int(end)
                ),
                None,
            )

        def frame_kind(context: dict[str, Any], frame: int) -> str:
            first_actual = context["first_actual"]
            last_actual = context["last_actual"]
            if first_actual is None or last_actual is None:
                return "gap"
            if frame < first_actual:
                return "before"
            if frame > last_actual:
                return "after"
            if frame in context["actual_frames"]:
                return "data"
            if range_containing(frame, context["resolution_ranges"]):
                return "resolution_gap"
            return "gap"

        def interpolated_manual_point(
            context: dict[str, Any],
            frame: int,
        ) -> dict[str, Any] | None:
            for start, end, actual in context["run_ranges"]:
                if not (start <= int(frame) <= end):
                    continue
                left = [value for value in actual if int(value) < int(frame)]
                right = [value for value in actual if int(value) > int(frame)]
                if not left or not right:
                    return None
                left_frame = int(left[-1])
                right_frame = int(right[0])
                left_point = context["actual_points"].get(left_frame, {})
                right_point = context["actual_points"].get(right_frame, {})
                if right_frame <= left_frame:
                    return None
                weight = (int(frame) - left_frame) / (
                    right_frame - left_frame
                )
                result: dict[str, Any] = {
                    "class": str(
                        left_point.get("class")
                        or right_point.get("class")
                        or ""
                    )
                }
                for axis in ("x", "y"):
                    left_value = safe_float(left_point.get(axis), math.nan)
                    right_value = safe_float(right_point.get(axis), math.nan)
                    if math.isfinite(left_value) and math.isfinite(right_value):
                        result[axis] = left_value + (
                            right_value - left_value
                        ) * weight
                    elif math.isfinite(left_value):
                        result[axis] = left_value
                    elif math.isfinite(right_value):
                        result[axis] = right_value
                    else:
                        return None
                return result
            return None

        def surrounding_auto_id(
            context: dict[str, Any],
            start: int,
            end: int,
        ) -> int | None:
            left = [item for item in context["known_auto"] if item[0] < start]
            right = [item for item in context["known_auto"] if item[0] > end]
            if not left or not right:
                return None
            left_frame, left_id, left_class = left[-1]
            right_frame, right_id, right_class = right[0]
            del left_frame, right_frame
            if left_id != right_id:
                return None
            if left_class and right_class and left_class != right_class:
                return None
            return int(left_id)

        prepared: list[dict[str, Any]] = []
        failures: list[BindingActionItemResult] = []
        for source_request in requests:
            request = dict(source_request)
            name = str(request.get("manual_track_name", "")).strip()
            frames = tuple(
                sorted(
                    {
                        int(value)
                        for value in request.get("frames", ())
                        if safe_int(value, None) is not None
                    }
                )
            )
            if not name or not frames:
                failures.append(
                    BindingActionItemResult(
                        request=request,
                        status="failed",
                        reason="One manual track and at least one frame are required.",
                    )
                )
                continue
            context = manual_context(name)
            confirmed = confirmed_by_track.setdefault(
                name,
                self.manual_binding_model.confirmed_frames(
                    working_df, name
                ),
            )
            hints = {
                int(frame): dict(hint)
                for frame, hint in dict(
                    request.get("candidate_hints", {})
                ).items()
                if safe_int(frame, None) is not None
                and isinstance(hint, dict)
            }
            hints.update(
                {
                    int(frame): dict(hint)
                    for frame, hint in self.binding_candidate_hints(
                        name,
                        frames,
                        safe_int(request.get("auto_track_id"), None),
                    ).items()
                    if int(frame) not in hints
                }
            )
            frame_modes = {
                int(frame): str(mode or "").strip().lower()
                for frame, mode in dict(
                    request.get("frame_modes", {})
                ).items()
                if safe_int(frame, None) is not None
            }
            for frame, mode in frame_modes.items():
                if mode == "manual_only":
                    hints.pop(int(frame), None)

            # Gap bridging is decided for the whole gap, never frame by frame.
            for gap_kind, gap_ranges in (
                ("resolution_gap", context["resolution_ranges"]),
                ("gap", context["true_gap_ranges"]),
            ):
                for gap_start, gap_end in gap_ranges:
                    selected_gap = [
                        frame
                        for frame in frames
                        if gap_start <= frame <= gap_end
                        and frame not in hints
                    ]
                    if not selected_gap:
                        continue
                    bridge_id = surrounding_auto_id(
                        context, gap_start, gap_end
                    )
                    bridge_rows = (
                        rows_for_auto(bridge_id)
                        if bridge_id is not None
                        else {}
                    )
                    complete_bridge = bool(
                        bridge_id is not None
                        and all(
                            frame in bridge_rows
                            for frame in range(gap_start, gap_end + 1)
                        )
                    )
                    if complete_bridge:
                        for frame in selected_gap:
                            hints[int(frame)] = self._binding_hint_from_working_row(
                                name,
                                int(frame),
                                bridge_rows[int(frame)],
                            )

            plans: list[BindingFramePlan] = []
            atomic_candidate_frames: set[int] = set()
            force_manual_only_frames: set[int] = set()
            rebind_frames: set[int] = set()
            manual_points: dict[int, dict[str, Any]] = {}
            policy_skips: dict[int, str] = {}
            plan_error = ""
            requested_auto_id = safe_int(request.get("auto_track_id"), None)
            for frame in frames:
                kind = frame_kind(context, int(frame))
                state = snapshot.state(name, int(frame))
                is_confirmed = int(frame) in confirmed
                ignored = bool(state is not None and state.ignored)
                requested_mode = frame_modes.get(int(frame), "")
                hint = dict(hints.get(int(frame), {})) or None
                candidate_id = (
                    safe_int(
                        hint.get(
                            "_candidate_source_track_id",
                            hint.get("detection_track_id"),
                        ),
                        None,
                    )
                    if hint is not None
                    else None
                )
                if candidate_id is None:
                    candidate_id = (
                        safe_int(state.candidate_auto_id, None)
                        if state is not None
                        else requested_auto_id
                    )
                current_source_id = confirmed_source_by_key.get(
                    (name, int(frame))
                )
                rebind_requested = bool(
                    is_confirmed
                    and requested_auto_id is not None
                    and requested_auto_id != current_source_id
                )
                if requested_mode == "manual_only" and not is_confirmed:
                    candidate_id = None
                    hint = None
                    candidate_expected = False
                    force_manual_only_frames.add(int(frame))
                else:
                    candidate_expected = bool(
                        rebind_requested
                        or (
                            not is_confirmed
                            and (
                                requested_auto_id is not None
                                or requested_mode == "candidate"
                                or (
                                    state is not None
                                    and state.mode == "candidate"
                                    and state.candidate_auto_id is not None
                                )
                            )
                        )
                    )
                if rebind_requested:
                    candidate_id = requested_auto_id
                    hint = None
                    rebind_frames.add(int(frame))
                if (
                    action == "bind"
                    and candidate_expected
                    and not self._binding_candidate_hint_is_usable(hint)
                ):
                    recovery_id = candidate_id or requested_auto_id
                    recovery_row = (
                        rows_for_auto(recovery_id).get(int(frame))
                        if recovery_id is not None
                        else None
                    )
                    if recovery_row is not None:
                        hint = self._binding_hint_from_working_row(
                            name, int(frame), recovery_row
                        )
                        hints[int(frame)] = hint
                if (
                    action == "bind"
                    and candidate_expected
                    and not self._binding_candidate_hint_is_usable(hint)
                ):
                    plan_error = (
                        "Candidate geometry is unavailable for the complete "
                        f"range at frame {frame}."
                    )
                    break

                point = context["actual_points"].get(int(frame))
                if point is None and kind == "resolution_gap":
                    point = interpolated_manual_point(context, int(frame))
                if point is not None:
                    manual_points[int(frame)] = dict(point)

                skip_reason = ""
                if action == "bind":
                    if is_confirmed and not rebind_requested:
                        skip_reason = "already Confirmed"
                    elif candidate_expected or self._binding_candidate_hint_is_usable(hint):
                        atomic_candidate_frames.add(int(frame))
                    elif kind == "resolution_gap" and point is None:
                        skip_reason = "resolution gap has no safe bridge or interpolation"
                    elif kind == "gap":
                        skip_reason = "true GAP has no continuous automatic-ID evidence"
                    elif kind in {"before", "after"}:
                        skip_reason = f"{kind} has no candidate and is not extrapolated"
                    elif kind == "data" and point is None:
                        skip_reason = "manual point geometry is unavailable"
                if skip_reason:
                    policy_skips[int(frame)] = skip_reason
                plans.append(
                    BindingFramePlan(
                        frame=int(frame),
                        kind=kind,
                        candidate_auto_id=candidate_id,
                        candidate_hint=hint,
                        manual_point=(dict(point) if point is not None else None),
                        confirmed=is_confirmed,
                        ignored=ignored,
                        skip_reason=skip_reason,
                    )
                )
            if plan_error:
                failures.append(
                    BindingActionItemResult(
                        request=request,
                        status="failed",
                        reason=plan_error,
                    )
                )
                continue
            executable_frames = tuple(
                plan.frame
                for plan in plans
                if not plan.skip_reason
            )
            request.update(
                {
                    "frames": frames,
                    "execution_frames": executable_frames,
                    "candidate_hints": {
                        int(frame): dict(hint)
                        for frame, hint in hints.items()
                        if int(frame) in executable_frames
                    },
                    "manual_points": {
                        int(frame): dict(point)
                        for frame, point in manual_points.items()
                        if int(frame) in executable_frames
                    },
                    "atomic_candidate_frames": tuple(
                        sorted(
                            atomic_candidate_frames.intersection(
                                executable_frames
                            )
                        )
                    ),
                    "force_manual_only_frames": tuple(
                        sorted(
                            force_manual_only_frames.intersection(
                                executable_frames
                            )
                        )
                    ),
                    "rebind_frames": tuple(
                        sorted(rebind_frames.intersection(executable_frames))
                    ),
                    "replace_existing": bool(rebind_frames),
                    "frame_plan": tuple(plans),
                    "policy_skips": policy_skips,
                }
            )
            prepared.append(request)
        return prepared, failures

    def show_binding_action_result(
        self,
        result: BindingActionResult,
    ) -> None:
        if result.cancelled:
            return
        details = [
            f"Succeeded: {result.count('succeeded')}",
            f"Skipped: {result.count('skipped')}",
            f"Failed: {result.count('failed')}",
        ]
        for item in result.items[:20]:
            if item.status == "succeeded" and not item.skipped_frames:
                continue
            request = item.request
            frames = item.succeeded_frames or tuple(
                int(value)
                for value in request.get("frames", ())
                if safe_int(value, None) is not None
            )
            auto_id = safe_int(request.get("auto_track_id"), None)
            target = (
                display_track_id(auto_id)
                if auto_id is not None
                else "Manual-only"
            )
            text = (
                f"{item.status.title()}: "
                f"{request.get('manual_track_name', '')} -> {target}, "
                f"{ranges_to_text(contiguous_ranges(frames)) or '-'}"
            )
            if item.skipped_frames:
                text += "; skipped " + ranges_to_text(
                    contiguous_ranges(item.skipped_frames)
                )
            if item.reason:
                text += f": {item.reason}"
            details.append(text)
        if len(result.items) > 20:
            details.append("...")
        QMessageBox.information(
            self,
            tr("Binding action result"),
            tr("\n".join(details)),
        )

    def apply_binding_action_request_fields(
        self,
        request: dict[str, Any],
    ) -> None:
        name = str(request.get("manual_track_name", "")).strip()
        auto_id = safe_int(request.get("auto_track_id"), None)
        frames = {
            int(value)
            for value in request.get("frames", ())
            if safe_int(value, None) is not None
        }
        if name and hasattr(self, "match_finalize_track_combo"):
            combo = self.match_finalize_track_combo
            combo.blockSignals(True)
            try:
                if combo.findText(name) < 0:
                    combo.addItem(name)
                combo.setCurrentText(name)
            finally:
                combo.blockSignals(False)
        self.set_match_binding_fields_exact(
            {int(auto_id)} if auto_id is not None else set(),
            {name} if name else set(),
            frames,
        )

    def confirm_binding_action_batch(
        self,
        action_label: str,
        requests: list[dict[str, Any]],
    ) -> bool:
        lines = []
        for request in requests:
            name = str(request.get("manual_track_name", "")).strip()
            auto_id = safe_int(request.get("auto_track_id"), None)
            frames = sorted(
                int(value)
                for value in request.get("frames", ())
                if safe_int(value, None) is not None
            )
            target = (
                f"automatic ID {display_track_id(auto_id)}"
                if auto_id is not None
                else "Manual-only"
            )
            lines.append(
                f"{name} -> {target}, frames {ranges_to_text(contiguous_ranges(frames))}"
            )
        answer = QMessageBox.question(
            self,
            tr('Confirm {v0}', v0=(action_label)),
            (
                tr('Apply {v0} to {v1} selected row(s)?\n\n', v0=(action_label), v1=(len(requests))) + tr("\n".join(lines[:20])) + tr("\n..." if len(lines) > 20 else "")
            ),
        )
        return answer == QMessageBox.StandardButton.Yes

    @staticmethod
    def _has_confirmed_binding(segments) -> bool:
        return any(str(segment.get("review_state", "")).startswith("Confirmed") for segment in segments)

    def update_match_position_controls_from_binding_selection(self) -> None:
        if not hasattr(self, "match_position_source_combo"):
            return
        segments = self.selected_binding_segments()
        confirmed = self._has_confirmed_binding(segments)
        enabled = bool(segments) and not confirmed
        for widget in [self.match_position_source_combo, self.match_transition_frames_spin]:
            widget.setEnabled(enabled)
        if not segments:
            return
        policies: set[str] = set()
        transitions: set[int] = set()
        for segment in segments:
            for frame in segment.get("frames", []):
                override = {} if confirmed else self.manual_match_overrides.get((str(segment.get("manual_track_name", "")), int(frame)), {})
                policies.add(str(override.get("position_source_policy", segment.get("position_source_policy", "auto"))).strip().lower() or "auto")
                transitions.add(max(0, safe_int(override.get("transition_frames", segment.get("transition_frames", 3)), 3) or 0))
        policy = next(iter(policies)) if len(policies) == 1 else "auto"
        self._updating_match_position_controls = True
        try:
            index = self.match_position_source_combo.findData(policy)
            self.match_position_source_combo.setCurrentIndex(-1 if confirmed and len(policies) > 1 else max(0, index))
            if len(transitions) == 1:
                self.match_transition_frames_spin.setValue(next(iter(transitions)))
            elif confirmed:
                self.match_transition_frames_spin.clear()
        finally:
            self._updating_match_position_controls = False

    def apply_match_position_policy(self) -> None:
        if self._updating_match_position_controls:
            return
        segments = self.selected_binding_segments()
        if not segments or self._has_confirmed_binding(segments):
            return
        policy = str(self.match_position_source_combo.currentData() or "auto").strip().lower()
        transition_frames = max(0, int(self.match_transition_frames_spin.value()))
        changes: list[tuple[tuple[str, int], dict[str, Any]]] = []
        for segment in segments:
            name = str(segment.get("manual_track_name", "")).strip()
            for frame in segment.get("frames", []):
                key = (name, int(frame))
                previous = dict(self.manual_match_overrides.get(key, {}))
                if (
                    str(previous.get("position_source_policy", segment.get("position_source_policy", "auto"))).strip().lower() == policy
                    and max(0, safe_int(previous.get("transition_frames", segment.get("transition_frames", 3)), 3) or 0) == transition_frames
                ):
                    continue
                updated = dict(previous)
                updated["position_source_policy"] = policy
                updated["transition_frames"] = transition_frames
                changes.append((key, updated))
        if not changes:
            return
        self.push_manual_undo()
        affected_frames: set[int] = set()
        involved_ids: set[str] = set()
        for segment in segments:
            name = str(segment.get("manual_track_name", "")).strip()
            if name:
                involved_ids.add(name)
            auto_id = safe_int(segment.get("matched_auto_id"), None)
            if auto_id is not None:
                involved_ids.add(display_track_id(auto_id))
        for key, override in changes:
            self.manual_match_overrides[key] = override
            affected_frames.add(int(key[1]))
        self.manual_match_df = self.apply_manual_match_overrides(self.manual_match_df)
        self.add_history_event(
            "manual_position_policy",
            f"Set position source={policy}, transition={transition_frames} frame(s)",
            ids=", ".join(sorted(involved_ids)),
            frames=ranges_to_text(contiguous_ranges(sorted(affected_frames))),
        )
        self.update_manual_tables()
        self.refresh_display()
