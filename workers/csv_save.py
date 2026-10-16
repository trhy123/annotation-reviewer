from __future__ import annotations
from PySide6.QtCore import QObject
from PySide6.QtCore import Signal
from PySide6.QtCore import Slot
from bisect import bisect_right
from pathlib import Path
from core.reviewer_core import V5AnnotationSession
from typing import Any
from typing import Iterable
import numpy as np
import pandas as pd
import time
from app.constants import INFO_EVENTS_COLUMN, OBSOLETE_REVIEWER_METADATA_COLUMN, REVIEWER_METADATA_COLUMN, SCALE_CALIBRATION_COLUMN


def expand_camera_motion_for_save(
    frames: Iterable[int],
    keyframes: dict[int, list[tuple[int, int] | None]],
    anchor_count: int,
) -> dict[int, tuple[int, int]]:
    """Expand compact Camera anchors off the GUI thread for CSV export."""
    count = max(1, int(anchor_count))
    samples: list[tuple[list[int], list[tuple[int, int]]]] = []
    for slot in range(count):
        slot_frames: list[int] = []
        slot_points: list[tuple[int, int]] = []
        for frame, points in sorted(keyframes.items()):
            point = points[slot] if slot < len(points) else None
            if point is None:
                continue
            slot_frames.append(int(frame))
            slot_points.append((int(point[0]), int(point[1])))
        samples.append((slot_frames, slot_points))

    def slots_at(frame: int) -> list[tuple[int, int] | None]:
        result: list[tuple[int, int] | None] = []
        for slot_frames, slot_points in samples:
            if not slot_frames:
                result.append(None)
                continue
            position = bisect_right(slot_frames, int(frame))
            if position <= 0:
                result.append(slot_points[0])
            elif position >= len(slot_frames):
                result.append(slot_points[-1])
            else:
                left_frame, right_frame = (
                    slot_frames[position - 1],
                    slot_frames[position],
                )
                left_point, right_point = (
                    slot_points[position - 1],
                    slot_points[position],
                )
                ratio = (int(frame) - left_frame) / float(
                    max(1, right_frame - left_frame)
                )
                result.append(
                    (
                        int(round(left_point[0] + (right_point[0] - left_point[0]) * ratio)),
                        int(round(left_point[1] + (right_point[1] - left_point[1]) * ratio)),
                    )
                )
        return result

    if not keyframes:
        return {}
    reference = [point for point in slots_at(min(keyframes)) if point is not None]
    if not reference:
        return {}
    reference_array = np.asarray(reference, dtype=np.float64)
    motion: dict[int, tuple[int, int]] = {}
    for frame in sorted({int(value) for value in frames}):
        current = [point for point in slots_at(frame) if point is not None]
        pair_count = min(len(current), len(reference))
        if pair_count <= 0:
            motion[int(frame)] = (0, 0)
            continue
        delta = np.mean(
            np.asarray(current[:pair_count], dtype=np.float64)
            - reference_array[:pair_count],
            axis=0,
        )
        motion[int(frame)] = (
            int(round(float(delta[0]))),
            int(round(float(delta[1]))),
        )
    return motion


class CsvSaveWorker(QObject):
    """Write an immutable session snapshot without blocking the GUI thread."""

    snapshotReady = Signal()
    finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        session_snapshot: V5AnnotationSession,
        output_path: Path,
        history_entries: list[dict[str, Any]],
        compact_metadata_text: str,
        info_events_text: str,
        scale_calibration_text: str,
        camera_payload: dict[str, Any],
        frame_range: tuple[int, int] | None = None,
        allow_segment_overwrite: bool = False,
    ):
        super().__init__()
        self.session_snapshot = session_snapshot
        self.output_path = Path(output_path)
        self.history_entries = [dict(entry) for entry in history_entries]
        self.compact_metadata_text = str(compact_metadata_text)
        self.info_events_text = str(info_events_text)
        self.scale_calibration_text = str(scale_calibration_text)
        self.camera_payload = dict(camera_payload)
        self.frame_range = frame_range
        self.allow_segment_overwrite = allow_segment_overwrite

    def apply_export_only_columns(self) -> None:
        """Build large CSV-only columns on the save thread."""
        # MainWindow already froze this dataframe before starting the thread.
        # Do not make a second full copy before the export-only transforms.
        out = self.session_snapshot.working_df
        if self.frame_range is not None:
            protected_paths = (self.session_snapshot.csv_path,
                               getattr(self.session_snapshot, 'last_saved_path', None))
            if not self.allow_segment_overwrite and any(path and self.output_path.resolve() == Path(path).resolve() for path in protected_paths):
                raise ValueError("Choose a separate result database for a segment export; full review files cannot be overwritten.")
            start, end = self.frame_range
            if start > end:
                raise ValueError("Start must not be after End.")
            frames = pd.to_numeric(out["frame"], errors="coerce")
            out = out.loc[frames.between(start, end)].copy()
            if out.empty:
                raise ValueError("There are no annotations between Start and End. Nothing was exported.")
        # The compact info_points payload fully replaces the old metadata
        # column.  Drop it even when it was present in the source CSV.
        if OBSOLETE_REVIEWER_METADATA_COLUMN in out.columns:
            out = out.drop(columns=[OBSOLETE_REVIEWER_METADATA_COLUMN])
        if REVIEWER_METADATA_COLUMN not in out.columns:
            out[REVIEWER_METADATA_COLUMN] = pd.Series("", index=out.index, dtype=object)
        else:
            out[REVIEWER_METADATA_COLUMN] = out[REVIEWER_METADATA_COLUMN].astype(object)
            out.loc[:, REVIEWER_METADATA_COLUMN] = ""
        if len(out.index) > 0:
            out.at[out.index[0], REVIEWER_METADATA_COLUMN] = self.compact_metadata_text
        if INFO_EVENTS_COLUMN not in out.columns:
            out[INFO_EVENTS_COLUMN] = pd.Series("", index=out.index, dtype=object)
        else:
            out[INFO_EVENTS_COLUMN] = out[INFO_EVENTS_COLUMN].astype(object)
            out.loc[:, INFO_EVENTS_COLUMN] = ""
        if len(out.index) > 0:
            out.at[out.index[0], INFO_EVENTS_COLUMN] = self.info_events_text
        if SCALE_CALIBRATION_COLUMN not in out.columns:
            out[SCALE_CALIBRATION_COLUMN] = pd.Series("", index=out.index, dtype=object)
        else:
            out[SCALE_CALIBRATION_COLUMN] = out[SCALE_CALIBRATION_COLUMN].astype(object)
            out.loc[:, SCALE_CALIBRATION_COLUMN] = ""
        if len(out.index) > 0 and self.scale_calibration_text:
            out.at[out.index[0], SCALE_CALIBRATION_COLUMN] = self.scale_calibration_text

        camera_columns = [
            str(col)
            for col in out.columns
            if str(col).startswith("camera_motion_")
            or str(col).startswith("camera_anchor")
        ]
        if camera_columns:
            out = out.drop(columns=camera_columns)
        camera_enabled = bool(self.camera_payload.get("enabled", False))
        keyframes_text = str(self.camera_payload.get("keyframes_text", ""))
        if camera_enabled:
            frames = pd.to_numeric(out.get("frame"), errors="coerce").round().astype("Int64")
            motion_by_frame = {
                int(frame): (int(values[0]), int(values[1]))
                for frame, values in dict(
                    self.camera_payload.get("motion_by_frame", {})
                ).items()
            }
            if not motion_by_frame:
                raw_keyframes = dict(self.camera_payload.get("keyframes", {}))
                keyframes = {
                    int(frame): [
                        None
                        if point is None
                        else (int(point[0]), int(point[1]))
                        for point in list(points)
                    ]
                    for frame, points in raw_keyframes.items()
                }
                motion_by_frame = expand_camera_motion_for_save(
                    frames.dropna().astype(int).unique().tolist(),
                    keyframes,
                    int(self.camera_payload.get("anchor_count", 1)),
                )
            # Keep this vectorized.  Python lambdas here held the GIL once per
            # CSV row and could freeze the GUI even though save runs on a
            # QThread.
            dx_by_frame = {frame: values[0] for frame, values in motion_by_frame.items()}
            dy_by_frame = {frame: values[1] for frame, values in motion_by_frame.items()}
            out["camera_motion_dx"] = frames.map(dx_by_frame).fillna(0).astype(int)
            out["camera_motion_dy"] = frames.map(dy_by_frame).fillna(0).astype(int)
        # The compact JSON also owns the Enable state.  Persist it even when
        # there are no anchors, without manufacturing per-frame motion data.
        if keyframes_text:
            out["camera_anchor_keyframes"] = ""
            if len(out.index) > 0:
                out.at[out.index[0], "camera_anchor_keyframes"] = keyframes_text

        original_columns = [
            str(col)
            for col in self.session_snapshot.original_columns
            if str(col) not in {
                REVIEWER_METADATA_COLUMN,
                INFO_EVENTS_COLUMN,
                SCALE_CALIBRATION_COLUMN,
                OBSOLETE_REVIEWER_METADATA_COLUMN,
            }
            and not str(col).startswith("camera_motion_")
            and not str(col).startswith("camera_anchor")
        ]
        original_columns.append(REVIEWER_METADATA_COLUMN)
        original_columns.append(INFO_EVENTS_COLUMN)
        if camera_enabled:
            original_columns.extend(["camera_motion_dx", "camera_motion_dy"])
        original_columns.append(SCALE_CALIBRATION_COLUMN)
        if keyframes_text:
            original_columns.append("camera_anchor_keyframes")
        self.session_snapshot.original_columns = list(dict.fromkeys(original_columns))
        self.session_snapshot.working_df = out
        import json
        self.session_snapshot.store_metadata = dict(
            export_frame_range=list(self.frame_range) if self.frame_range is not None else None,
            info_points=json.loads(self.compact_metadata_text or '{}'),
            info_events=json.loads(self.info_events_text or '[]'),
            scale_calibration=json.loads(self.scale_calibration_text) if self.scale_calibration_text else None,
            camera_anchor_keyframes=json.loads(self.camera_payload.get('keyframes_text') or '{}'))

    @Slot()
    def run(self) -> None:
        try:
            # The GUI hands this worker a stable reference while annotation
            # controls are briefly locked.  The expensive dataframe copy must
            # happen here rather than freezing the Qt event loop.
            self.session_snapshot.working_df = (
                self.session_snapshot.working_df.copy(deep=True)
            )
            if hasattr(self.session_snapshot, 'command_records'):
                import copy
                self.session_snapshot.command_records = copy.deepcopy(self.session_snapshot.command_records)
            self.snapshotReady.emit()
            # Let the GUI consume snapshotReady before pandas/CSV work starts
            # another long GIL-heavy section.
            time.sleep(0.02)
            self.apply_export_only_columns()
            result = self.session_snapshot.save_edited_as(
                self.output_path,
                history_entries=self.history_entries,
                copy_working=False,
            )
            self.finished.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))
