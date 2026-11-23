"""Versioned background queries; playback only projects the accepted UID set."""
from app.i18n import tr
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import numpy as np
import pandas as pd
from PySide6.QtCore import QObject, Signal, QTimer
from core.annotation_filter import filter_records, MOTION_FIELDS, rule_fields
from workers.filter_query import FilterQueryWorker
from ui.help_text import help_message


class FilterController(QObject):
    finished = Signal(int, object)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='annotation-filter')
        self.worker = FilterQueryWorker()
        self.generation = 0
        self.data_revision = 0
        self.closed = False
        self.future = None
        self.query = None
        self.result = None
        self.token = None
        self.records = None
        self.records_token = None
        self.matrices_token = None
        self.matrices = None
        self.finished.connect(self.accept)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.setInterval(120)
        self.refresh_timer.timeout.connect(self.reapply)

    def current_token(self):
        w = self.window
        calibration = w.current_committed_scale_calibration()
        alignment = w.current_manual_alignment()
        fps = float(w.session.fps or 0)
        fps = fps if np.isfinite(fps) and fps > 0 else 0.
        return (str(w.session.video_path), str(w.session.annotation_path), w.session.navigation_revision,
                w._annotation_revision, (alignment.frame_shift,alignment.dx_px,alignment.dy_px),self.data_revision,
                json.dumps(calibration, sort_keys=True, default=str), repr(w.camera_canvas_signature()),
                bool(w.camera_motion_enable_check.isChecked()), fps)

    def invalidate(self):
        self.generation += 1
        self.data_revision += 1
        self.result = None
        if self.query is None or not self.window.filter_enable.isChecked():
            return
        self.window.filter_result_changed()
        if self.query is not None and self.window.filter_enable.isChecked():
            self.refresh_timer.start()

    def reset_document(self):
        self.window.filter_enable.blockSignals(True)
        self.window.filter_enable.setChecked(False)
        self.window.filter_enable.blockSignals(False)
        self.clear()
        self.window.set_filter_status(help_message('filter.inactive'))
        self.records = None
        self.records_token = None
        self.matrices_token = None
        self.window.clear_filter_edit_scope()

    def clear(self):
        self.generation += 1
        self.refresh_timer.stop()
        if self.future:
            self.future.cancel()
        self.query = None
        self.result = None
        self.window.filter_result_changed()

    def reapply(self):
        if self.query is not None:
            self.apply(self.query)

    def query_records(self):
        token = self.current_token()
        if self.records_token != token:
            self.records = filter_records(self.window.session.working_df, self.window.filter_manual_records())
            self.records_token = token
        return self.records, token

    def apply(self, query):
        if self.closed:
            return
        self.refresh_timer.stop()
        self.generation += 1
        generation = self.generation
        if self.future:
            self.future.cancel()
        self.query = copy.deepcopy(query)
        self.result = None
        self.records, self.token = self.query_records()
        w = self.window
        self.window.filter_result_changed()
        self.window.set_filter_status(help_message('filter.running'))
        fields = rule_fields(query.get('rows', {})) | rule_fields(query.get('ids', {}))
        need_motion = bool(fields & (set(MOTION_FIELDS) | {'@max_speed', '@median_speed'}))
        calibration = w.current_committed_scale_calibration() if query.get('unit') == 'cm' else None
        if need_motion and calibration is not None:
            space = calibration.get('space', 'source')
            requested = 'camera_canvas' if query.get('coordinates') == 'Camera' else 'source'
            if space != requested:
                self.accept(generation, ValueError(help_message('filter.scale_space')))
                return
        need_camera = need_motion and query.get('coordinates') == 'Camera'
        if need_camera and (not w.camera_motion_enable_check.isChecked() or
                            not (w.camera_motion_keyframes or w.camera_motion_by_frame)):
            self.accept(generation, ValueError(help_message('filter.camera_required')))
            return
        records, token = self.records, self.token

        def dispatch(matrices):
            if self.closed or generation != self.generation:
                return
            self.future = self.executor.submit(self.worker.run, records, copy.deepcopy(query),
                                               token, token[-1], calibration, matrices)
            def done(future):
                if future.cancelled() or self.closed:
                    return
                try:
                    payload = future.result()
                except Exception as exc:
                    payload = exc
                self.finished.emit(generation, payload)
            self.future.add_done_callback(done)

        if not need_camera:
            dispatch(None)
        elif self.matrices_token == token:
            dispatch(self.matrices)
        else:
            frames = sorted(set(pd.to_numeric(records['frame'], errors='coerce').dropna().astype(int)))
            matrices = {}
            position = 0
            def collect():
                nonlocal position
                if self.closed or generation != self.generation:
                    return
                if self.current_token() != token:
                    self.invalidate()
                    return
                for frame in frames[position:position+128]:
                    matrices[frame] = np.array(w.camera_motion_matrix_for_frame(frame), copy=True)
                position += 128
                if position < len(frames):
                    QTimer.singleShot(0, collect)
                else:
                    self.matrices, self.matrices_token = matrices, token
                    dispatch(matrices)
            collect()

    def accept(self, generation, payload):
        if self.closed or generation != self.generation:
            return
        if self.current_token() != self.token:
            self.invalidate()
            return
        if isinstance(payload, Exception):
            self.window.set_filter_status(help_message('filter.failed', error=str(payload)))
        else:
            self.result = payload
            self.window.set_filter_status(help_message('filter.matches', rows=len(payload.records),
                total=payload.total, ids=len(payload.summary)))
        self.window.filter_result_changed()

    def close(self):
        self.closed = True
        self.generation += 1
        self.refresh_timer.stop()
        self.executor.shutdown(wait=False, cancel_futures=True)
