"""Write a frozen full or sparse annotation snapshot on the save thread."""
import copy
import json
from threading import Lock

import pandas as pd
from PySide6.QtCore import Signal, Slot

from core.annotation_store import COMPACT_COLUMNS
from core.camera_geometry import CAMERA_ENGINE_V1, CAMERA_ENGINE_V2
from workers.csv_save import CsvSaveWorker, expand_camera_motion_for_save


class SaveCancelled(Exception):
    pass


class SaveGate:
    """Synchronize the last cancellation check with the start of writing."""

    def __init__(self):
        self._lock = Lock()
        self._cancelled = False
        self._writing = False

    def cancel(self):
        with self._lock:
            if self._writing:
                return False
            self._cancelled = True
            return True

    def check(self):
        with self._lock:
            if self._cancelled:
                raise SaveCancelled()

    def start_writing(self):
        with self._lock:
            if self._cancelled:
                raise SaveCancelled()
            self._writing = True


class AnnotationSaveWorker(CsvSaveWorker):
    """Ordinary saves touch only rows already frozen by prepare_save()."""

    stageChanged = Signal(str)
    cancelled = Signal()

    def __init__(self, *args, save_gate=None, prepare_snapshot=None, registered_csv=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.save_gate = save_gate if save_gate is not None else SaveGate()
        self.prepare_snapshot = prepare_snapshot
        self.registered_csv = registered_csv

    def report_stage(self, stage):
        if stage == 'write':
            self.save_gate.start_writing()
        self.stageChanged.emit(stage)

    @Slot()
    def run(self) -> None:
        try:
            self.save_gate.check()
            if self.prepare_snapshot is not None:
                self.session_snapshot = self.prepare_snapshot()
                self.prepare_snapshot = None
            snapshot = self.session_snapshot
            if self.frame_range is not None and getattr(snapshot, 'save_mode', 'full') == 'delta':
                raise ValueError('A segment save requires a full snapshot.')
            prepared = hasattr(snapshot, 'save_mode')
            if not prepared:
                snapshot.working_df = snapshot.working_df.copy(deep=True)
                if hasattr(snapshot, 'command_records'):
                    snapshot.command_records = copy.deepcopy(snapshot.command_records)
            self.snapshotReady.emit()
            self.save_gate.check()
            stored = dict(getattr(snapshot, 'store_metadata', {}))
            self.prepare_final_camera_solution()
            if getattr(snapshot, 'save_mode', 'full') == 'delta':
                out = snapshot.working_df.drop(columns=list(COMPACT_COLUMNS & set(snapshot.working_df.columns)))
                if self.camera_payload.get('enabled') and not out.empty:
                    geometry_version = self.camera_payload.get('geometry_engine_version', CAMERA_ENGINE_V1)
                    floating = geometry_version == CAMERA_ENGINE_V2
                    frames = pd.to_numeric(out['frame'], errors='coerce').round().astype('Int64')
                    motion = dict(self.camera_payload.get('motion_by_frame', {}))
                    if not motion:
                        motion = expand_camera_motion_for_save(
                            frames.dropna().astype(int), self.camera_payload.get('keyframes', {}),
                            int(self.camera_payload.get('anchor_count', 1)),
                            mode=self.camera_payload.get("model", "auto"), threshold=self.camera_payload.get("threshold", 1),
                            geometry_engine_version=geometry_version, review=self.camera_payload.get('review'),
                            geometry_reference_frame=self.camera_payload.get('geometry_reference_frame'),
                        )
                    for column, axis in (('camera_motion_dx', 0), ('camera_motion_dy', 1)):
                        offsets = frames.map({int(f): v[axis] for f, v in motion.items()})
                        out[column] = offsets.astype(float) if floating else offsets.fillna(0).astype(int)
                snapshot.working_df = out
                stored.update(
                    info_points=json.loads(self.compact_metadata_text or '{}'),
                    info_events=json.loads(self.info_events_text or '[]'),
                    scale_calibration=json.loads(self.scale_calibration_text) if self.scale_calibration_text else None,
                    camera_anchor_keyframes=json.loads(self.camera_payload.get('keyframes_text') or '{}'),
                )
            else:
                self.apply_export_only_columns()
                stored.update(snapshot.store_metadata)
            snapshot.store_metadata = stored
            if self.output_path.suffix.lower() == '.csv':
                result = snapshot.export_legacy_csv(self.output_path, progress=self.report_stage,
                                                    registered=self.registered_csv)
            else:
                result = snapshot.save_edited_as(self.output_path, history_entries=self.history_entries,
                                                copy_working=False, replace_existing=self.replace_existing,
                                                progress=self.report_stage)
            self.finished.emit(result)
        except SaveCancelled:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(self.output_path)+'\n\n'+str(exc))
