from __future__ import annotations
from PySide6.QtCore import QObject
from PySide6.QtCore import Signal
from PySide6.QtCore import Slot
from core.camera_geometry import INTEGER_CAMERA, FLOAT_CAMERA, camera_anchor_references, interpolate_available_camera_points, saved_camera_motion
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
    *, mode: str = "auto", threshold: float = 1.0, geometry_engine_version=INTEGER_CAMERA, review=None,
    geometry_reference_frame=None,
) -> dict[int, tuple[float, float]]:
    """Expand compact Camera anchors off the GUI thread for CSV export."""
    count = max(1, int(anchor_count))
    ordered_frames = sorted({int(frame) for frame in frames})
    if geometry_engine_version == FLOAT_CAMERA and keyframes:
        motion = saved_camera_motion(dict(keyframes=keyframes, anchor_count=count, model=mode,
                                          threshold=threshold, geometry_engine_version=geometry_engine_version,
                                          review=review, geometry_reference_frame=geometry_reference_frame))
        return dict(zip(ordered_frames, map(tuple, motion.matrices(ordered_frames)[:, :2, 2])))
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

    present = [(keys, points) for keys, points in samples if keys]
    if not present:
        return {}
    bounded = np.clip(ordered_frames, min(keys[0] for keys, _ in present), max(keys[-1] for keys, _ in present))
    refs = camera_anchor_references(present, mode, threshold)
    deltas = np.stack([interpolate_available_camera_points(bounded, keys, points) - ref
                       for ref, (keys, points) in zip(refs, present)], axis=1)
    offsets = np.nansum(deltas, axis=1) / np.maximum(np.isfinite(deltas[:, :, 0]).sum(axis=1)[:, None], 1)
    return dict(zip(ordered_frames, map(tuple, np.rint(offsets).astype(int).tolist())))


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
        frame_range: tuple[int, int] | tuple[tuple[int, int], ...] | None = None,
        replace_existing: bool = False,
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
        self.replace_existing = replace_existing

    def prepare_final_camera_solution(self) -> None:
        """Freeze final Camera matrices on the save thread, before metadata export."""
        if getattr(self, '_final_camera_solution_prepared', False):
            return
        import json
        from core.camera_solution import freeze_camera_solution, editor_camera_frame_domain, normalize_camera_payload

        text = self.camera_payload.get('keyframes_text')
        camera = json.loads(text) if text else {}
        if not camera and self.camera_payload.get('keyframes'):
            camera = {key: self.camera_payload[key] for key in (
                'keyframes', 'anchor_count', 'model', 'threshold', 'geometry_engine_version',
                'review', 'geometry_reference_frame') if key in self.camera_payload}
            camera['enabled'] = bool(self.camera_payload.get('camera_enabled', True))
        if camera:
            camera = normalize_camera_payload(camera)
            metadata = dict(getattr(self.session_snapshot, 'metadata', {}) or {})
            metadata.update(getattr(self.session_snapshot, 'store_metadata', {}) or {})
            rows = getattr(self.session_snapshot, 'working_df', None)
            frame_values = pd.to_numeric(rows['frame'], errors='coerce').dropna().tolist() if rows is not None and 'frame' in rows else []
            count, source = editor_camera_frame_domain(
                camera, getattr(self.session_snapshot, 'total_frames', 0), metadata,
                source_count_verified=bool(getattr(self.session_snapshot, 'video_frame_count_verified', False)),
                frame_values=frame_values)
            has_anchors = any(any(point is not None for point in points) for points in camera.get('keyframes', {}).values())
            if has_anchors or not camera.get('enabled', True):
                camera = freeze_camera_solution(camera, count, frame_count_source=source)
            # An enabled but unfinished Camera may be saved as editing evidence;
            # it has no valid final solution and analysis reports it unavailable.
            self.camera_payload['keyframes_text'] = json.dumps(camera, ensure_ascii=True, separators=(',', ':'), allow_nan=False)
        self._final_camera_solution_prepared = True

    def apply_export_only_columns(self) -> None:
        """Build large CSV-only columns on the save thread."""
        self.prepare_final_camera_solution()
        # MainWindow already froze this dataframe before starting the thread.
        # Do not make a second full copy before the export-only transforms.
        out = self.session_snapshot.working_df
        if self.frame_range is not None:
            ranges = self.frame_range if isinstance(self.frame_range[0], tuple) else (self.frame_range,)
            frames = pd.to_numeric(out["frame"], errors="coerce")
            mask = pd.Series(False, index=out.index)
            for start, end in ranges:
                if start > end:
                    raise ValueError("Start must not be after End.")
                mask |= frames.between(start, end)
            out = out.loc[mask].copy()
            if out.empty:
                raise ValueError("There are no annotations in the analysis ranges. Nothing was exported.")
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
        if camera_enabled and not out.empty:
            geometry_version = self.camera_payload.get('geometry_engine_version', INTEGER_CAMERA)
            floating = geometry_version == FLOAT_CAMERA
            precision = float if floating else int
            frames = pd.to_numeric(out.get("frame"), errors="coerce").round().astype("Int64")
            motion_by_frame = {
                int(frame): (precision(values[0]), precision(values[1]))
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
                        else (precision(point[0]), precision(point[1]))
                        for point in list(points)
                    ]
                    for frame, points in raw_keyframes.items()
                }
                motion_by_frame = expand_camera_motion_for_save(
                    frames.dropna().astype(int).unique().tolist(),
                    keyframes,
                    int(self.camera_payload.get("anchor_count", 1)),
                    mode=self.camera_payload.get("model", "auto"), threshold=self.camera_payload.get("threshold", 1),
                    geometry_engine_version=geometry_version, review=self.camera_payload.get('review'),
                    geometry_reference_frame=self.camera_payload.get('geometry_reference_frame'),
                )
            # Keep this vectorized.  Python lambdas here held the GIL once per
            # CSV row and could freeze the GUI even though save runs on a
            # QThread.
            dx_by_frame = {frame: values[0] for frame, values in motion_by_frame.items()}
            dy_by_frame = {frame: values[1] for frame, values in motion_by_frame.items()}
            for name, by_frame in (('camera_motion_dx', dx_by_frame), ('camera_motion_dy', dy_by_frame)):
                values = frames.map(by_frame)
                out[name] = values.astype(float) if floating else values.fillna(0).astype(int)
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
        if camera_enabled and not out.empty:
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
                replace_existing=self.replace_existing,
            )
            self.finished.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))
