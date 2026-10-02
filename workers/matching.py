from __future__ import annotations
from PySide6.QtCore import QObject
from PySide6.QtCore import Signal
from PySide6.QtCore import Slot
from concurrent.futures import ProcessPoolExecutor
from matching.manual_track_matching import ManualAlignment
from matching.manual_track_matching import ManualTrackBundle
from matching.manual_track_matching import manual_points_by_frame
from matching.manual_track_matching import match_manual_tracks
from matching.manual_track_matching import prepare_manual_tracks
from pathlib import Path
from typing import Any
import pandas as pd


def _prepare_manual_tracks_in_process(args: tuple[Any, ...]) -> ManualTrackBundle:
    path, detection_df, metadata, scale_px_per_cm, detection_fps = args
    return prepare_manual_tracks(
        Path(path),
        detection_df,
        dict(metadata or {}),
        scale_px_per_cm=float(scale_px_per_cm or 0.0),
        detection_fps=float(detection_fps or 25.0),
    )


def _attach_match_source_uids(
    detection_df: pd.DataFrame,
    match_df: pd.DataFrame,
) -> pd.DataFrame:
    """Resolve temporary detector row numbers to stable annotation UIDs."""
    out = match_df.copy()
    if out.empty:
        return out
    out["source_uid"] = out.get(
        "source_uid",
        pd.Series("", index=out.index),
    ).fillna("").astype(str)
    if "_review_uid" not in detection_df.columns or "det_row_id" not in out.columns:
        return out
    source_uids = detection_df["_review_uid"].fillna("").astype(str).reset_index(drop=True)
    positions = pd.to_numeric(out["det_row_id"], errors="coerce").round().astype("Int64")
    unresolved = out["source_uid"].str.strip().eq("") & positions.notna()
    for index in out.index[unresolved]:
        position = int(positions.loc[index])
        if 0 <= position < len(source_uids):
            out.at[index, "source_uid"] = source_uids.iloc[position]
    return out


def _match_manual_tracks_in_process(args: tuple[Any, ...]) -> tuple[ManualTrackBundle, pd.DataFrame, dict[int, pd.DataFrame]]:
    path, detection_df, metadata, scale_px_per_cm, detection_fps, alignment, bundle = args
    if bundle is None:
        bundle = prepare_manual_tracks(
            Path(path),
            detection_df,
            dict(metadata or {}),
            scale_px_per_cm=float(scale_px_per_cm or 0.0),
            detection_fps=float(detection_fps or 25.0),
        )
    match_df = match_manual_tracks(detection_df, bundle.tracks, alignment, float(scale_px_per_cm or 0.0))
    match_df = _attach_match_source_uids(detection_df, match_df)
    points = manual_points_by_frame(bundle.tracks, alignment)
    return bundle, match_df, points


def _match_manual_tracks_window(
    detection_df: pd.DataFrame,
    manual_tracks: list[pd.DataFrame],
    alignment: ManualAlignment,
    scale_px_per_cm: float,
    manual_track_names: set[str],
    frames: set[int],
) -> pd.DataFrame:
    if not manual_track_names or not frames:
        return pd.DataFrame()
    selected_tracks: list[pd.DataFrame] = []
    for track in manual_tracks:
        if track.empty:
            continue
        names = track.get(
            "manual_track_name",
            pd.Series("", index=track.index),
        ).astype(str)
        raw_frames = pd.to_numeric(
            track.get("manual_frame_in_video"),
            errors="coerce",
        ).round().astype("Int64")
        mask = names.isin(manual_track_names) & (raw_frames + int(alignment.frame_shift)).isin(
            sorted(frames)
        )
        if bool(mask.any()):
            selected_tracks.append(track.loc[mask].copy())
    if not selected_tracks:
        return pd.DataFrame()
    detection_frames = pd.to_numeric(
        detection_df.get("frame"),
        errors="coerce",
    ).round().astype("Int64")
    detection_subset = detection_df.loc[detection_frames.isin(sorted(frames))].copy()
    result = match_manual_tracks(
        detection_subset,
        selected_tracks,
        alignment,
        float(scale_px_per_cm or 0.0),
    )
    return _attach_match_source_uids(detection_subset, result)


class ManualPrepareWorker(QObject):
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, path: Path, detection_df: pd.DataFrame, metadata: dict[str, Any], scale_px_per_cm: float, detection_fps: float):
        super().__init__()
        self.path = Path(path)
        self.detection_df = detection_df.copy()
        self.metadata = dict(metadata)
        self.scale_px_per_cm = float(scale_px_per_cm or 0.0)
        self.detection_fps = float(detection_fps or 25.0)

    @Slot()
    def run(self) -> None:
        try:
            with ProcessPoolExecutor(max_workers=1) as executor:
                bundle = executor.submit(
                    _prepare_manual_tracks_in_process,
                    (self.path, self.detection_df, self.metadata, self.scale_px_per_cm, self.detection_fps),
                ).result()
            self.finished.emit(bundle)
        except Exception as exc:
            self.failed.emit(str(exc))


class ManualMatchWorker(QObject):
    finished = Signal(object, object, object)
    failed = Signal(str)

    def __init__(
        self,
        path: Path,
        detection_df: pd.DataFrame,
        metadata: dict[str, Any],
        scale_px_per_cm: float,
        detection_fps: float,
        alignment: ManualAlignment,
        bundle: ManualTrackBundle | None = None,
    ):
        super().__init__()
        self.path = Path(path)
        self.detection_df = detection_df.copy()
        self.metadata = dict(metadata)
        self.scale_px_per_cm = float(scale_px_per_cm or 0.0)
        self.detection_fps = float(detection_fps or 25.0)
        self.alignment = alignment
        self.bundle = bundle

    @Slot()
    def run(self) -> None:
        try:
            with ProcessPoolExecutor(max_workers=1) as executor:
                bundle, match_df, points = executor.submit(
                    _match_manual_tracks_in_process,
                    (self.path, self.detection_df, self.metadata, self.scale_px_per_cm, self.detection_fps, self.alignment, self.bundle),
                ).result()
            self.finished.emit(bundle, match_df, points)
        except Exception as exc:
            self.failed.emit(str(exc))


class ManualLocalMatchWorker(QObject):
    finished = Signal(int, object, object, object)
    failed = Signal(int, str)

    def __init__(
        self,
        generation: int,
        detection_df: pd.DataFrame,
        manual_tracks: list[pd.DataFrame],
        alignment: ManualAlignment,
        scale_px_per_cm: float,
        manual_track_names: set[str],
        frames: set[int],
    ):
        super().__init__()
        self.generation = int(generation)
        self.detection_df = detection_df.copy()
        self.manual_tracks = [track.copy() for track in manual_tracks]
        self.alignment = alignment
        self.scale_px_per_cm = float(scale_px_per_cm or 0.0)
        self.manual_track_names = set(manual_track_names)
        self.frames = set(int(value) for value in frames)

    @Slot()
    def run(self) -> None:
        try:
            result = _match_manual_tracks_window(
                self.detection_df,
                self.manual_tracks,
                self.alignment,
                self.scale_px_per_cm,
                self.manual_track_names,
                self.frames,
            )
            self.finished.emit(
                self.generation,
                result,
                set(self.manual_track_names),
                set(self.frames),
            )
        except Exception as exc:
            self.failed.emit(self.generation, str(exc))
