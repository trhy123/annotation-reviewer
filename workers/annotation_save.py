"""Write a frozen full or sparse annotation snapshot on the save thread."""
import copy
import json

import pandas as pd
from PySide6.QtCore import Slot

from core.annotation_store import COMPACT_COLUMNS
from workers.csv_save import CsvSaveWorker, expand_camera_motion_for_save


class AnnotationSaveWorker(CsvSaveWorker):
    """Ordinary saves touch only rows already frozen by prepare_save()."""

    @Slot()
    def run(self) -> None:
        try:
            snapshot = self.session_snapshot
            if self.frame_range is not None and getattr(snapshot, 'save_mode', 'full') == 'delta':
                raise ValueError('A segment save requires a full snapshot.')
            prepared = hasattr(snapshot, 'save_mode')
            if not prepared:
                snapshot.working_df = snapshot.working_df.copy(deep=True)
                if hasattr(snapshot, 'command_records'):
                    snapshot.command_records = copy.deepcopy(snapshot.command_records)
            self.snapshotReady.emit()
            stored = dict(getattr(snapshot, 'store_metadata', {}))
            if getattr(snapshot, 'save_mode', 'full') == 'delta':
                out = snapshot.working_df.drop(columns=list(COMPACT_COLUMNS & set(snapshot.working_df.columns)))
                if self.camera_payload.get('enabled') and not out.empty:
                    frames = pd.to_numeric(out['frame'], errors='coerce').round().astype('Int64')
                    motion = dict(self.camera_payload.get('motion_by_frame', {}))
                    if not motion:
                        motion = expand_camera_motion_for_save(
                            frames.dropna().astype(int), self.camera_payload.get('keyframes', {}),
                            int(self.camera_payload.get('anchor_count', 1)),
                        )
                    for column, axis in (('camera_motion_dx', 0), ('camera_motion_dy', 1)):
                        out[column] = frames.map({int(f): int(v[axis]) for f, v in motion.items()}).fillna(0).astype(int)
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
                result = snapshot.export_legacy_csv(self.output_path, history_entries=self.history_entries)
            else:
                result = snapshot.save_edited_as(self.output_path, history_entries=self.history_entries,
                                                copy_working=False, replace_existing=self.replace_existing)
            self.finished.emit(result)
        except Exception as exc:
            self.failed.emit(str(self.output_path)+'\n\n'+str(exc))
