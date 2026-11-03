from __future__ import annotations
from app.i18n import tr
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import display_track_id
from core.reviewer_core import safe_int
from typing import Any
import math
import numpy as np
import pandas as pd


class DataBindingMixin:
    def binding_segments_from_match_df(self, track_names: set[str] | None = None) -> list[dict[str, Any]]:
        """Build display segments from authoritative per-frame binding state."""
        snapshot = self.manual_binding_model.view_snapshot
        if (
            int(snapshot.candidate_revision)
            != int(self.manual_binding_model.candidate_revision)
            or int(snapshot.binding_revision)
            != int(self.manual_binding_model.binding_revision)
        ):
            self.manual_binding_model.reconcile_working_state(
                self.session.working_df
            )
            self._binding_segments_cache.clear()
        requested_names = (
            frozenset(str(name) for name in track_names)
            if track_names
            else None
        )
        cache_key = (
            requested_names,
            int(self.manual_binding_model.view_snapshot.revision),
            int(self.manual_binding_model.candidate_revision),
            int(self.manual_binding_model.binding_revision),
            int(self._annotation_revision),
            int(len(self.manual_binding_model.candidates)),
        )
        cached = self._binding_segments_cache.get(cache_key)
        if cached is not None:
            return cached
        match_df = (
            self.manual_binding_model.candidates.copy()
            if not self.manual_binding_model.candidates.empty
            else pd.DataFrame()
        )
        if match_df.empty:
            return []
        if track_names:
            wanted = {str(name) for name in track_names}
            match_df = match_df[
                match_df["manual_track_name"].astype(str).isin(wanted)
            ].copy()
            if match_df.empty:
                return []
        columns = [
            "manual_track_name",
            "manual_frame_aligned",
            "point_order",
            "match_status",
            "detection_track_id",
            "detection_frame",
            "match_distance_px",
            "matched_detection_class",
            "merge_position_mode",
            "position_source_policy",
            "transition_frames",
            "review_state",
            "bound_final_id",
            "bind_transaction_id",
        ]
        for column in columns:
            if column not in match_df.columns:
                match_df[column] = ""
        match_df["_manual_frame_i"] = (
            pd.to_numeric(match_df["manual_frame_aligned"], errors="coerce")
            .round()
            .astype("Int64")
        )
        match_df["_det_frame_i"] = (
            pd.to_numeric(match_df["detection_frame"], errors="coerce")
            .round()
            .astype("Int64")
        )
        match_df = match_df.dropna(subset=["_manual_frame_i"]).copy()
        if match_df.empty:
            return []
        match_df["_manual_frame_i"] = match_df["_manual_frame_i"].astype(int)
        match_df = match_df.sort_values(
            ["manual_track_name", "_manual_frame_i", "point_order"],
            kind="mergesort",
        )
        segments: list[dict[str, Any]] = []
        minimum = int(self.session.min_frame or 1)
        maximum = int(self.session.max_frame or minimum)
        names = sorted(
            {
                str(value)
                for value in match_df["manual_track_name"].dropna().tolist()
            }
        )
        state_priority = {
            "Confirmed · Modified": 7,
            "Confirmed": 6,
            "Conflict": 5,
            "Stale": 4,
            "Candidate": 3,
            "": 2,
            "Rejected": 1,
            "Ignored": 0,
        }
        binding_snapshot = self.manual_binding_model.view_snapshot

        for name in names:
            manual_rows = self.manual_track_rows(name)
            runs, resolution_ranges = self.manual_source_continuity_runs(manual_rows)
            actual_frames = {int(frame) for run in runs for frame in run}
            if not actual_frames:
                continue
            resolution_frames = {
                frame
                for start, end in resolution_ranges
                for frame in range(int(start), int(end) + 1)
            }
            first_actual, last_actual = min(actual_frames), max(actual_frames)
            run_ranges = [(min(run), max(run)) for run in runs if run]
            true_gap_frames: set[int] = set()
            for (_left_start, left_end), (right_start, _right_end) in zip(
                run_ranges, run_ranges[1:]
            ):
                true_gap_frames.update(range(int(left_end) + 1, int(right_start)))

            group = match_df[
                match_df["manual_track_name"].astype(str).eq(name)
            ].copy()
            rows_by_frame: dict[int, pd.Series] = {}
            for _, candidate_row in group.iterrows():
                frame = int(candidate_row["_manual_frame_i"])
                previous = rows_by_frame.get(frame)
                state = str(candidate_row.get("review_state", "")).strip()
                previous_state = (
                    str(previous.get("review_state", "")).strip()
                    if previous is not None
                    else ""
                )
                if (
                    previous is None
                    or state_priority.get(state, 2)
                    > state_priority.get(previous_state, 2)
                ):
                    rows_by_frame[frame] = candidate_row
            candidate_by_frame: dict[int, pd.Series] = {}
            match_priority = {
                "matched_manual_override": 0,
                "matched": 1,
                "manual_fill": 2,
                "manual_ignore": 3,
            }
            for frame, frame_rows in group.groupby("_manual_frame_i", sort=False):
                candidates = frame_rows.copy()
                rejected = self.manual_binding_model.rejected_for(name, int(frame))
                if rejected:
                    source_values = candidates.get(
                        "source_uid",
                        pd.Series("", index=candidates.index),
                    ).fillna("").astype(str)
                    candidate_values = candidates.get(
                        "_candidate_uid",
                        pd.Series("", index=candidates.index),
                    ).fillna("").astype(str)
                    candidates = candidates.loc[
                        ~source_values.isin(rejected)
                        & ~candidate_values.isin(rejected)
                    ].copy()
                review_values = candidates.get(
                    "review_state",
                    pd.Series("", index=candidates.index),
                ).fillna("").astype(str).str.lower()
                candidates = candidates.loc[
                    ~review_values.isin({"rejected", "ignored"})
                ].copy()
                if candidates.empty:
                    continue
                candidates["_binding_priority"] = candidates.get(
                    "match_status",
                    pd.Series("", index=candidates.index),
                ).astype(str).str.lower().map(match_priority).fillna(10)
                candidates["_binding_distance"] = pd.to_numeric(
                    candidates.get(
                        "candidate_score",
                        candidates.get(
                            "median_distance_px",
                            pd.Series(np.nan, index=candidates.index),
                        ),
                    ),
                    errors="coerce",
                ).fillna(float("inf"))
                candidate_by_frame[int(frame)] = candidates.sort_values(
                    ["_binding_priority", "_binding_distance"],
                    kind="mergesort",
                ).iloc[0]
            # Build executable Candidate snapshots once per manual track.
            # Calling binding_candidate_hints() for every visual segment made
            # low-FPS tracks with alternating data/resolution-gap rows approach
            # O(segment_count * candidate_count).
            candidate_hint_frames = {
                int(frame)
                for (snapshot_name, frame), state
                in binding_snapshot.frames.items()
                if str(snapshot_name) == str(name)
                and state.mode == "candidate"
                and state.candidate_auto_id is not None
            }
            track_candidate_hints = self.binding_candidate_hints(
                name,
                candidate_hint_frames,
            )

            def frame_kind(frame: int) -> str:
                if frame < first_actual:
                    return "before"
                if frame > last_actual:
                    return "after"
                if frame in resolution_frames:
                    return "resolution_gap"
                if frame in true_gap_frames or frame not in actual_frames:
                    return "gap"
                return "data"

            descriptors: list[dict[str, Any]] = []
            for frame in range(minimum, maximum + 1):
                selected = candidate_by_frame.get(frame)
                row = selected if selected is not None else rows_by_frame.get(frame)
                frame_state = binding_snapshot.state(name, frame)
                transaction = (
                    self.manual_binding_model.transactions.get(
                        frame_state.transaction_id
                    )
                    if frame_state is not None
                    and frame_state.transaction_id
                    else None
                )
                ignored = bool(frame_state is not None and frame_state.ignored)
                raw_review = (
                    str(row.get("review_state", "") or "").strip()
                    if row is not None
                    else ""
                )
                raw_status = (
                    str(row.get("match_status", "") or "").strip().lower()
                    if row is not None
                    else ""
                )
                auto_id = (
                    safe_int(row.get("detection_track_id"), None)
                    if row is not None
                    else None
                )
                position_source = (
                    str(row.get("position_source_policy", "detected") or "detected")
                    .strip()
                    .lower()
                    if row is not None
                    else "detected"
                )
                if position_source == "auto":
                    position_source = "detected"
                transition_frames = (
                    max(0, safe_int(row.get("transition_frames"), 3) or 0)
                    if row is not None
                    else 3
                )
                final_track_id: int | None = None
                transaction_id = ""

                if (
                    frame_state is not None
                    and frame_state.review_state.startswith("Confirmed")
                ):
                    review_state = frame_state.review_state
                    match_status = frame_state.match_status or "matched"
                    position_source = str(
                        frame_state.position_source or "detected"
                    ).lower()
                    if position_source == "auto":
                        position_source = "detected"
                    mode = frame_state.mode or (
                        "manual_only"
                        if frame_state.manual_only
                        else position_source
                    )
                    transition_frames = int(
                        transaction.transition_frames
                        if transaction is not None
                        else transition_frames
                    )
                    final_track_id = frame_state.final_track_id
                    transaction_id = frame_state.transaction_id
                    auto_id = frame_state.candidate_auto_id
                elif ignored:
                    review_state = "Ignored"
                    match_status = "manual_only"
                    mode = "manual_only"
                    auto_id = None
                    row = None
                elif (
                    frame_state is not None
                    and frame_state.review_state
                    in {"Candidate", "Stale", "Conflict"}
                    and frame_state.candidate_auto_id is not None
                ):
                    review_state = frame_state.review_state
                    match_status = (
                        review_state.lower()
                        if review_state in {"Stale", "Conflict"}
                        else "matched"
                    )
                    mode = "candidate"
                    auto_id = frame_state.candidate_auto_id
                elif frame_kind(frame) == "data":
                    review_state = ""
                    match_status = "manual_only"
                    mode = "manual_only"
                    auto_id = None
                    row = None
                else:
                    review_state = ""
                    match_status = ""
                    mode = ""
                    auto_id = None
                    row = None

                descriptors.append(
                    {
                        "frame": int(frame),
                        "kind": frame_kind(frame),
                        "row": row,
                        "match_status": match_status,
                        "review_state": review_state,
                        "mode": mode,
                        "auto_id": auto_id,
                        "position_source_policy": position_source,
                        "transition_frames": int(transition_frames),
                        "final_track_id": final_track_id,
                        "bind_transaction_id": transaction_id,
                    }
                )

            def descriptor_key(value: dict[str, Any]) -> tuple[Any, ...]:
                return (
                    value["kind"],
                    value["match_status"],
                    value["review_state"],
                    value["mode"],
                    value["auto_id"],
                    value["position_source_policy"],
                    value["transition_frames"],
                    value["final_track_id"],
                    value["bind_transaction_id"],
                )

            start = 0
            while start < len(descriptors):
                key = descriptor_key(descriptors[start])
                end = start + 1
                while (
                    end < len(descriptors)
                    and descriptor_key(descriptors[end]) == key
                ):
                    end += 1
                entries = descriptors[start:end]
                frames = [int(value["frame"]) for value in entries]
                real_rows = [
                    value["row"] for value in entries if value["row"] is not None
                ]
                first = entries[0]
                auto_id = safe_int(first["auto_id"], None)
                det_frames = [
                    safe_int(row.get("_det_frame_i"), None) for row in real_rows
                ]
                det_frames = [
                    int(value) for value in det_frames if value is not None
                ]
                classes = sorted(
                    {
                        str(row.get("matched_detection_class", "")).strip()
                        for row in real_rows
                        if str(row.get("matched_detection_class", "")).strip()
                    }
                )
                if auto_id is not None and not classes:
                    class_text = self.class_text_for_auto_id(auto_id)
                    classes = [class_text] if class_text else []
                distances = pd.to_numeric(
                    pd.Series(
                        [row.get("match_distance_px") for row in real_rows],
                        dtype=object,
                    ),
                    errors="coerce",
                ).dropna()
                merge_modes = sorted(
                    {
                        str(row.get("merge_position_mode", "")).strip()
                        for row in real_rows
                        if str(row.get("merge_position_mode", "")).strip()
                    }
                )
                candidate_hints: dict[int, dict[str, Any]] = {}
                if str(first["mode"]).strip().lower() == "candidate":
                    candidate_hints = {
                        int(frame): dict(hint)
                        for frame in frames
                        for hint in [track_candidate_hints.get(int(frame))]
                        if isinstance(hint, dict)
                        and (
                            auto_id is None
                            or safe_int(
                                hint.get(
                                    "_candidate_source_track_id",
                                    hint.get("detection_track_id"),
                                ),
                                None,
                            )
                            == int(auto_id)
                        )
                    }
                segments.append(
                    {
                        "manual_track_name": name,
                        "frames": frames,
                        "frame_ranges": [(frames[0], frames[-1])],
                        "match_status": first["match_status"],
                        "status": first["review_state"],
                        "review_state": first["review_state"],
                        "mode": first["mode"],
                        "matched_auto_ids": (
                            [auto_id] if auto_id is not None else []
                        ),
                        "matched_auto_id": auto_id,
                        "matched_auto_id_text": (
                            display_track_id(auto_id)
                            if auto_id is not None
                            else ""
                        ),
                        "matched_auto_id_class": (
                            classes[0] if len(classes) == 1 else ", ".join(classes)
                        ),
                        "auto_frames": (
                            contiguous_ranges(det_frames) if det_frames else []
                        ),
                        "median_distance_px": (
                            float(distances.median())
                            if not distances.empty and auto_id is not None
                            else math.nan
                        ),
                        "kind": first["kind"],
                        "merge_position_mode": ", ".join(merge_modes),
                        "position_source_policy": first[
                            "position_source_policy"
                        ],
                        "transition_frames": first["transition_frames"],
                        "final_track_id": first["final_track_id"],
                        "bind_transaction_id": first["bind_transaction_id"],
                        "candidate_hints": candidate_hints,
                    }
                )
                start = end

        result = sorted(
            segments,
            key=lambda segment: (
                str(segment.get("manual_track_name", "")),
                int(segment["frame_ranges"][0][0]),
            ),
        )
        self._binding_segments_cache[cache_key] = result
        return result
