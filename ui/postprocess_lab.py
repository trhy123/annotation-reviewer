"""Interactive postprocess controller with source-scoped preview editing."""
from __future__ import annotations
from app.i18n import tr

import copy
import json
import sqlite3
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal, Qt
from ui.widgets import QLabel
from inference.preview_source import PreviewSource


def output_root(value):
    from app.config import resolve_config_path, INFERENCE_RESULTS_DIR
    path = resolve_config_path(value, INFERENCE_RESULTS_DIR)
    if path.suffix.lower() in {'.csv', '.sqlite', '.sqlite3', '.db'}:
        path = path.parent
    if path.name.lower() == 'csv':
        path = path.parent
    return path if path.name.lower() in ('postprocess_lab','inference.postprocess_lab') else path / 'postprocess_lab'


def centered_interval(frame, fps, last):
    size = max(1, round(float(fps) * 10))
    start = max(1, min(int(frame) - size // 2, int(last) - size + 1))
    return start, min(int(last), start + size - 1)


class ResultReader:
    def __init__(self, result):
        self.result = copy.deepcopy(result)
        self.path = Path(result['result_path']).resolve()

    def _query(self, sql, args):
        connection = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)
        try:
            return connection.execute(sql, args).fetchall()
        finally:
            connection.close()

    def rows(self, frame):
        rows = []
        for track, det, data in self._query(
                'SELECT track_id,det_index,data FROM preview_rows WHERE frame=? ORDER BY track_id,det_index', (int(frame),)):
            row = json.loads(data)
            if not all(key in row for key in ('x1', 'y1', 'x2', 'y2')) and all(key in row for key in ('x', 'y', 'w', 'h')):
                x, y, w, h = (float(row[key]) for key in ('x', 'y', 'w', 'h'))
                row.update(x1=x-w/2, y1=y-h/2, x2=x+w/2, y2=y+h/2)
            row.update(frame=int(frame), track_id=track, raw_det_index=row.get('raw_det_index', det),
                       _lab_det_index=det, _lab_preview=True,
                       _review_uid=f"lab:{self.result['request_id']}:{frame}:{track}:{det}")
            rows.append(row)
        recoveries = {int(track) for track, data in self._query(
            'SELECT track_id,data FROM postprocess_events WHERE frame=?', (int(frame),))
            if track is not None and json.loads(data).get('gap_frames', 0) > 0}
        for row in rows:
            row['_lab_marker'] = ' ~' if not row.get('detected', 1) else (' R' if row['track_id'] in recoveries else '')
        return rows

    def events(self, frame, track, det):
        if det is None or int(det) < 0:
            return []  # Synthetic/post-ignore rows have no upstream ordinal.
        return [json.loads(item[0]) for item in self._query(
            'SELECT data FROM postprocess_events WHERE frame=? AND ((track_id=? AND det_index IS NULL) OR det_index=?)',
            (int(frame), int(track), int(det)))]


class LabClient(QObject):
    event = Signal(dict)

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.process = None
        self.buffer = b''
        self.stderr = b''
        self.pending = []

    def send(self, command):
        if self.process is None:
            if command['op'] != 'run':
                return
            program, prefix = self.main.inference_worker_command()
            proc = QProcess(self)
            self.process = proc
            self.buffer = b''
            self.stderr = b''
            proc.readyReadStandardOutput.connect(self.read_stdout)
            proc.readyReadStandardError.connect(lambda: self.read_stderr(proc))
            proc.started.connect(self.flush)
            proc.errorOccurred.connect(lambda _: self.process_error(proc))
            proc.finished.connect(lambda *_: self.finished(proc))
            self.pending.append(command)
            proc.start(program, [*prefix, '--lab-serve'])
        elif self.process.state() == QProcess.ProcessState.Starting:
            self.pending.append(command)
        else:
            self.process.write((json.dumps(command, ensure_ascii=False) + '\n').encode('utf-8'))

    def flush(self):
        pending, self.pending = self.pending, []
        for command in pending:
            self.send(command)

    def read_stderr(self, proc):
        self.stderr = (self.stderr + bytes(proc.readAllStandardError()))[-4096:]

    def process_error(self, proc):
        self.event.emit({'event': 'error', 'error': proc.errorString()})
        if proc.state() == QProcess.ProcessState.NotRunning and proc is self.process:
            self.process = None
            self.pending.clear()
            proc.deleteLater()

    def read_stdout(self):
        self.buffer += bytes(self.process.readAllStandardOutput())
        while b'\n' in self.buffer:
            line, self.buffer = self.buffer.split(b'\n', 1)
            try:
                payload = json.loads(line)
                if isinstance(payload, dict):
                    self.event.emit(payload)
            except (ValueError, UnicodeError):
                continue

    def finished(self, proc):
        if proc is self.process:
            self.read_stdout()
            self.process = None
            self.pending.clear()
            detail = self.stderr.decode('utf-8', errors='replace').strip()
            self.event.emit({'event': 'error', 'error': 'Lab worker exited; update to restart. ' + detail})
        proc.deleteLater()

    def close(self):
        if self.process is not None:
            self.send({'op': 'close'})
            if not self.process.waitForFinished(500):
                self.process.kill()
                self.process.waitForFinished(500)


class PostprocessLabController(QObject):
    changed = Signal()

    def __init__(self, inference):
        super().__init__(inference)
        self.inference = inference
        self.main = inference.main
        settings = self.main.settings
        self.enabled = str(settings.value('inference/lab/enabled', 'false')).lower() in ('true', '1')
        self._loop = str(settings.value('playback/loop', 'false')).lower() in ('true', '1')
        self._loop_connected = False
        self._last_loop = None
        self.view = str(settings.value('inference/lab/view', 'B'))
        if self.view not in ('Raw', 'A', 'B', 'Mixed', 'Changes'):
            self.view = 'Mixed'
        self.start, self.end, self.last = 1, 1, 1
        self.metadata = {}
        self.a = self.b = None
        self.history = []
        self.trials = []
        self.before_seconds = float(settings.value('inference/lab/before_seconds', 30))
        self.after_seconds = float(settings.value('inference/lab/after_seconds', 30))
        self.anchor_frame = int(self.main.current_frame)
        self.focus_anchor = None
        self.focus_key = None
        self.source = PreviewSource(self)
        self._reprocess_queue = []
        self._reprocess_current = None
        self._pending_parts = None
        self.isolate_focus = False
        self._selection_ranges_key = None
        self._selection_ranges = []
        self.request_id = 0
        self.active_id = None
        self.request_video = None
        self.request_key = None
        self._preview_widgets = None
        self.hud = None
        self.processed_through = None
        self.compute_range = None
        self.stale = False
        self.status = tr('Select a raw cache. Local = approximate; Full = exact within cached scope.')
        self.client = LabClient(self.main)
        self.client.event.connect(self.handle_event)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(500)
        self.debounce.timeout.connect(self.update)

    def same_video(self, video):
        current = self.main.session.video_path
        return bool(current and video and Path(current).resolve() == Path(video).resolve())

    def active(self):
        return bool(self.enabled and self.inference.raw_cache and self.same_video(self.inference.raw_video))

    def cache_changed(self):
        self.cancel()
        self.source = PreviewSource(self)
        self.focus_key = None
        self._last_loop = None
        self._selection_ranges_key = None
        self.a = self.b = None
        self.history.clear()
        self.trials.clear()
        self.focus_anchor = None
        self.isolate_focus = False
        self.processed_through = None
        self.compute_range = None
        self.metadata = {}
        self.start = self.end = self.last = 1
        if self.inference.raw_cache:
            from ui.inference_controller import cache_metadata
            self.metadata = cache_metadata(self.inference.raw_cache)
            self.last = int(self.metadata['last_frame'])
            self.anchor_frame = int(self.main.current_frame)
            self.update_interval()
            self.view = 'Raw'
            self.enabled = True
            self.stale = False
            self.status = tr('Raw preview · cached frames 1–{v0}', v0=(self.last))
        else:
            self.enabled = False
            self.status = tr('Select a raw cache for this video.')
        self.refresh()
        self.changed.emit()

    def center(self):
        self.anchor_frame = int(self.main.current_frame)
        self.update_interval()
        self.update()
        self.changed.emit()

    def update_interval(self):
        fps = float(self.metadata.get('source_fps') or self.metadata.get('fps') or getattr(self.main.session, 'fps', 30) or 30)
        self.start = max(1, min(self.last, self.anchor_frame - round(self.before_seconds * fps)))
        self.end = max(self.start, min(self.last, self.anchor_frame + round(self.after_seconds * fps)))

    def preview_config(self):
        return copy.deepcopy(getattr(self.inference, 'draft_config', None) or self.inference.effective_config())

    def reprocess_ranges(self):
        from PySide6.QtWidgets import QMessageBox
        jobs = [(a,b,t) for a,b,t in self.source.parts if any(a <= f <= b for f in self.source.edits.dirty_frames)]
        if not jobs:
            self.status = tr('No directly edited Raw frames in loaded postprocess ranges.')
            self.changed.emit()
            return
        if any(self.source.readers[t].result.get('editable_copy') for _,_,t in jobs):
            if QMessageBox.question(self.main, tr('Reprocess edited results'),
                    tr('Reprocessing replaces manual result edits in these ranges. Save preview or Apply to Raw first if needed. Continue?')) != QMessageBox.StandardButton.Yes:
                return
        self.cancel()
        self._reprocess_queue = jobs
        self._next_reprocess()

    def _next_reprocess(self):
        if not self._reprocess_queue:
            return
        a,b,token = self._reprocess_queue.pop(0)
        self.start,self.end = a,b
        self.update('local', reprocess=(a,b,token))

    def keep_trial(self):
        if self.b is None or self.stale or self.active_id is not None:
            return
        self.trials.append(copy.deepcopy(self.b.result))
        self.trials = self.trials[-5:]
        self.changed.emit()

    def select_view(self, value):
        if value != self.view:
            self.focus_anchor = None
            self.focus_key = None
            self.isolate_focus = False
        self.view = value
        if value == 'Off':
            self.enabled = False
            self.cancel()
        else:
            self.set_option('enabled', True, persist=False)
        self.refresh()
        self.changed.emit()

    def selected_reader(self):
        if self.view.startswith('T'):
            index = int(self.view[1:])
            return ResultReader(self.trials[index]) if index < len(self.trials) else None
        return self.a if self.view == 'A' else self.b

    def loading_notice(self, text=''):
        progress=getattr(self.main,'set_background_progress',None)
        if progress is not None:progress('inference-preview',text or None)

    def set_option(self, name, value, persist=True):
        tracking = getattr(self.main, 'tracking_controller', None)
        if name == 'enabled' and value and (getattr(tracking, 'buffer', None) is not None
                                            or getattr(tracking, 'curve_preview', None) is not None):
            self.status = tr('Finish or cancel the active manual track edit before enabling the lab.')
            self.changed.emit()
            return
        setattr(self, name, value)
        if persist and name != 'loop':
            self.main.settings.setValue('inference/lab/' + name, value)
        if name == 'enabled' and not value:
            self.cancel()
        self.refresh()
        self.changed.emit()

    def config_changed(self):
        if self.active():
            signature = (str(self.inference.raw_cache), self.start, self.end,
                         json.dumps(self.preview_config(), sort_keys=True))
            if self.active_id is not None and getattr(self, '_running_signature', None) == signature:
                self.refresh()
                return
            self.stale = True
            self.cancel()
            self.status = tr('Settings changed. Click Center here / Update to calculate.')
            self.refresh()
            self.changed.emit()

    def cancel(self, *, keep_reprocess=False):
        self.restore_pending()
        if not keep_reprocess:
            self._reprocess_queue = []
            self._reprocess_current = None
        self.debounce.stop()
        self.loading_notice()
        if self.active_id is not None:
            self.client.send({'op': 'cancel', 'request_id': self.active_id})
            self.active_id = None
            self.stale = True
            self.status = tr('Cancelled; previous layer is stale.')
        self.changed.emit()

    def restore_pending(self):
        if self._pending_parts is not None:
            self.source.parts = self._pending_parts
            self._pending_parts = None
            if self.focus_key and self.focus_key[0] == 'post' and self.source.readers[self.focus_key[1]].result.get('provisional'):
                self.focus_key = self.focus_anchor = None
            self.source.invalidate()
            self.refresh()

    def update(self, mode='local', *, reprocess=None):
        if not self.active():
            self.status = tr('Enable the lab and select a raw cache for the current video.')
            self.changed.emit()
            return
        try:
            from ui.inference_controller import cache_metadata
            self.metadata = cache_metadata(self.inference.raw_cache)
            self.last = int(self.metadata['last_frame'])
            self.start = max(1, min(self.start, self.last))
            self.end = max(self.start, min(self.end, self.last))
            value = self.main.inference_output_edit.text().strip()
            if not value:
                raise ValueError('Choose an output directory first.')
            config = copy.deepcopy(self.source.readers[reprocess[2]].result['config']) if reprocess else self.preview_config()
            panel = getattr(self.main,'region_panel',None)
            roi = panel.for_video(self.main.session.video_path) if panel is not None else None
            from ui.pose_profiles import profiles_for
            profiles = profiles_for(self.main, self.metadata)
            cache = Path(self.inference.raw_cache)
            stamps = []
            for path in (cache, Path(str(cache) + '-wal'), Path(self.main.session.video_path)):
                stat = path.stat() if path.exists() else None
                stamps.append((stat.st_size, stat.st_mtime_ns) if stat else None)
            key = json.dumps([str(cache.resolve()), stamps, self.metadata.get('edit_revision',0), self.last,
                str(self.main.session.video_path), config, roi, profiles, mode,
                1 if mode == 'full' else self.start, self.last if mode == 'full' else self.end,
                str(output_root(value))], sort_keys=True)
            if self.active_id is not None and self.request_key == key:
                self.debounce.stop()
                return
            self.cancel(keep_reprocess=bool(reprocess))
            self._reprocess_current = reprocess
            for result in ([] if reprocess else self.history):
                if result.get('_request_key') == key and Path(result['result_path']).is_file():
                    self.b = ResultReader(result)
                    self.source.install(self.b)
                    self.view = 'Mixed'
                    self.focus_key = self.focus_anchor = None
                    self.isolate_focus = False
                    if result.get('result') or result.get('csv'):
                        self.inference.result_path = Path(result.get('result') or result['csv'])
                        self.inference.result_video = result['video']
                    self.stale = False
                    self.status = tr('Cached {v0} preview · frames {v1}–{v2}', v0=(mode), v1=(result['start']), v2=(result['end']))
                    self.refresh()
                    self.changed.emit()
                    return
            self.request_key = key
            self._running_signature = (str(self.inference.raw_cache), self.start, self.end,
                                       json.dumps(config, sort_keys=True)) if mode == 'local' else None
            self.request_id += 1
            self.active_id = self.request_id
            self.request_video = str(self.main.session.video_path)
            self.compute_range = (1, self.last) if mode == 'full' else (self.start, self.end)
            self.processed_through = None
            self.view = 'Changes' if self.view == 'Changes' else 'Mixed'
            self.stale = True
            self.status = tr('{v0} running; previous layer is stale.', v0=tr("Full exact" if mode == "full" else "Local approximate"))
            self.refresh()
            self.loading_notice('Updating preview…')
            self.client.send(dict(op='run', request_id=self.active_id,
                raw_cache=str(self.inference.raw_cache), config=config,
                inference_roi=roi, pose_profiles=profiles,
                start=1 if mode == 'full' else self.start, end=self.last if mode == 'full' else self.end,
                mode=mode, output_root=str(output_root(value)), video=self.request_video))
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.active_id = None
            self.loading_notice()
            self.status = tr('Error: {v0}; previous layer is stale.', v0=(exc))
        self.changed.emit()

    def handle_event(self, payload):
        if payload.get('event') == 'error' and payload.get('request_id') is None:
            payload = dict(payload, request_id=self.active_id)
        if 'request_id' not in payload and payload.get('event') != 'error':
            return
        if self.active_id is None or payload.get('request_id', self.active_id) != self.active_id:
            return
        if not self.same_video(self.request_video):
            self.cancel()
            return
        event = payload.get('event')
        if event in ('result', 'error', 'cancelled'):
            self.loading_notice()
            self.restore_pending()
        if event == 'result':
            if not self.same_video(payload.get('video')):
                self.status = tr('Result belongs to another video; previous layer is stale.')
                self.active_id = None
            else:
                try:
                    payload = dict(payload, _request_key=self.request_key)
                    reader = ResultReader(payload)
                    reader.rows(self.main.current_frame)  # Validate before replacing the prior layer.
                    self.b = reader
                    self.source.install(reader)
                    a,b = int(payload['start']),int(payload['end'])
                    self.source.edits.dirty_frames.difference_update(range(a,b+1))
                    for f in list(self.source.edits.baseline):
                        if a <= f <= b:
                            del self.source.edits.baseline[f]
                    self._reprocess_current = None
                    self.view = 'Mixed'
                    self.focus_key = self.focus_anchor = None
                    self.isolate_focus = False
                    self.history = [copy.deepcopy(payload), *self.history][:5]
                    self.active_id = None
                    self.stale = False
                    self.status = (tr('{v0} frames {v1}–{v2} · {v3} rows', v0=tr('Full exact' if payload['mode'] == 'full' else 'Local approximate'), v1=(payload['start']), v2=(payload['end']), v3=(payload.get('row_count', '?'))))
                    if payload.get('result') or payload.get('csv'):
                        self.inference.result_path = Path(payload.get('result') or payload['csv'])
                        self.inference.result_video = payload['video']
                    self.refresh()
                    if self._reprocess_queue:
                        QTimer.singleShot(0, self._next_reprocess)
                except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
                    self.active_id = None
                    self.status = tr('Invalid result: {v0}; previous layer is stale.', v0=(exc))
        elif event in ('error', 'cancelled'):
            self._reprocess_queue = []
            self._reprocess_current = None
            self.active_id = None
            self.stale = True
            self.status = tr('{v0}; previous layer is stale.', v0=(payload.get('error', event)))
            if hasattr(self.inference, 'set_status'):
                self.inference.set_status(self.status)
        elif event == 'progress':
            self.processed_through = int(payload.get('frame', 0))
            first = int(payload.get('compute_start', 1))
            percent = max(0, min(100, 100*(int(payload.get('frame', 0))-first+1)//max(1, int(payload.get('total', 1))-first+1)))
            self.loading_notice(f'Updating preview… {percent}%')
            self.status = tr('Processing {v0}/{v1}; previous layer is stale.', v0=(payload.get('frame', '')), v1=(payload.get('total', '')))
            if payload.get('preview_path') and payload.get('end',0) >= payload.get('start',1):
                if self._pending_parts is None:
                    self._pending_parts = list(self.source.parts)
                provisional = dict(payload,result_path=payload['preview_path'])
                self.source.install(ResultReader(provisional))
                self.refresh()
        self.sync_preview_ui()
        self.changed.emit()

    def pin(self):
        if self.b and self.same_video(self.b.result['video']):
            self.a = self.b
            self.changed.emit()

    def recall(self, index):
        if 0 <= index < len(self.history):
            result = self.history[index]
            if self.same_video(result['video']):
                self.inference.set_config(result['config'])
                self.cancel()
                self.b = ResultReader(result)
                self.source.install(self.b)
                self.view = 'Mixed'
                self.focus_key = self.focus_anchor = None
                self.isolate_focus = False
                self.stale = False
                self.status = tr('Recalled {v0} frames {v1}–{v2}', v0=(result['mode']), v1=(result['start']), v2=(result['end']))
                self.refresh()
                self.changed.emit()

    def rows(self, frame):
        if not self.active():
            return []
        try:
            rows = self.source.rows(frame)
            if self.isolate_focus and self.focus_anchor is not None:
                rows = [row for row in rows if row['_preview_key'] == self.focus_key]
            return rows
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.status = tr('Cannot read preview: {v0}', v0=(exc))
            if hasattr(self.inference, 'set_status'):
                self.inference.set_status(self.status)
            self.changed.emit()
            return []

    @property
    def selected_keys(self):
        if self.focus_key is None:
            return set()
        keys = getattr(self, '_selected_keys', set())
        return keys if self.focus_key in keys else {self.focus_key}

    def focus(self, row, *, accumulate=False):
        keys = self.selected_keys if accumulate else set()
        det = row.get('raw_det_index', row.get('_lab_det_index', -1))
        self.focus_anchor = (int(row.get('frame', self.main.current_frame)), det)
        self.focus_key = tuple(row['_preview_key']) if row.get('_preview_key') else None
        self._selected_keys = keys | {self.focus_key} if self.focus_key else set()
        self.status = self.summary(row).replace('\n', ' · ')
        if not hasattr(self.main, 'id_edit'):
            self.refresh()
            self.changed.emit()
            return
        from PySide6.QtCore import QSignalBlocker
        from core.reviewer_core import ranges_to_text
        widgets = [self.main.id_edit,self.main.range_edit,self.main.x_edit,self.main.y_edit,self.main.w_edit,self.main.h_edit]
        blockers = [QSignalBlocker(w) for w in widgets]
        self.main.id_edit.setText(', '.join(str(i) for i in sorted({k[-1] for k in self.selected_keys if k[0] != 'untracked'})) or str(row['track_id']))
        self.main.range_edit.setText(ranges_to_text(self.selected_ranges()))
        for key,widget in zip(('x','y','w','h'),widgets[2:]):
            widget.setText(format(float(row[key]),'.12g'))
        self.main.set_class_combo_value(str(row.get('class','')))
        del blockers
        self.refresh()
        self.changed.emit()

    def clear_focus(self):
        self.focus_anchor = None
        self.focus_key = None
        self.isolate_focus = False
        self.refresh()
        self.changed.emit()

    def isolate(self, row):
        if row is None:
            self.clear_focus()
        else:
            self.isolate_focus = True
            self.focus(row)

    def selected_ranges(self):
        key = (self.source.signature(), frozenset(self.selected_keys))
        if key != self._selection_ranges_key:
            frames = sorted({int(r['frame']) for identity in self.selected_keys for r in self.source.track_rows(identity)})
            ranges = []
            for frame in frames:
                if ranges and frame == ranges[-1][1] + 1:
                    ranges[-1][1] = frame
                else:
                    ranges.append([frame, frame])
            self._selection_ranges_key, self._selection_ranges = key, ranges
        return self._selection_ranges

    def loop_bounds(self, frame):
        if not self.active() or not self.loop:
            return None
        part = self.source.segment(frame)
        if part is None or (self.view != 'Raw' and part[2] is None):
            return None
        self._last_loop = part[:2]
        return part[:2]

    @property
    def loop(self):
        widget = getattr(self.main, 'loop_check', None)
        return widget.isChecked() if widget is not None else self._loop

    @loop.setter
    def loop(self, value):
        widget = getattr(self.main, 'loop_check', None)
        self._loop = bool(value)
        if widget is not None:
            if not self._loop_connected:
                widget.toggled.connect(self.loop_changed)
                self._loop_connected = True
            widget.setChecked(bool(value))
        else:
            self.main.settings.setValue('playback/loop', int(value))
            self.changed.emit()

    def loop_changed(self, checked):
        self.main.settings.setValue('playback/loop', int(checked))
        if checked and self.active() and self.loop_bounds(self.main.current_frame) is None:
            parts = [p[:2] for p in self.source.segments() if p[2] is not None]
            if parts:
                target = self._last_loop if self._last_loop in parts else min(parts, key=lambda p: min(abs(self.main.current_frame-p[0]), abs(self.main.current_frame-p[1])))
                self.main.sync_video_to_frame(target[0], update_panels=True)
            else:
                self.loop = False
        self.changed.emit()

    def navigated(self, frame):
        if self.active() and self.loop and self.loop_bounds(frame) is None:
            self.loop = False
            self.changed.emit()

    def timeline_bands(self):
        if not self.same_video(self.inference.raw_video):
            return []
        bands = []
        if self.active():
            bands.extend((a, b, (65, 135, 215), 9) for a, b, token in self.source.segments() if token is None)
        bands.extend((a, b, (40, 190, 80), 10) for a, b, _ in (self._pending_parts if self._pending_parts is not None else self.source.parts))
        from core.reviewer_core import contiguous_ranges
        bands.extend((a,b,(155,75,55),15) for a,b in contiguous_ranges(sorted(self.source.edits.dirty_frames)))
        if not self.active():
            return bands
        if self.active_id is not None and self.compute_range and self.processed_through is not None:
            start, end = self.compute_range
            end = min(end, self.processed_through)
            if end >= start:
                bands.append((start, end, (120, 220, 140), 21))
        try:
            bands.extend((start, end, (255, 225, 0), 3) for start, end in self.selected_ranges())
        except (OSError, ValueError, sqlite3.Error):
            pass
        return bands

    def focused_id(self):
        if self.focus_key is None:
            return None
        return self.focus_key[2] if self.focus_key[0] != 'untracked' else -(self.focus_key[3]+1)

    def jump_event(self, direction):
        reader = self.source.readers.get(self.focus_key[1]) if self.focus_key and self.focus_key[0] == 'post' else None
        track = self.focused_id()
        if reader is None or track is None or self.view == 'Raw':
            self.status = tr('Click an observed postprocessed box to focus a track first.')
        else:
            operator, order = ('>', 'ASC') if direction > 0 else ('<', 'DESC')
            frames = reader._query(
                f'SELECT frame FROM postprocess_events WHERE track_id=? AND frame{operator}? ORDER BY frame {order}',
                (int(track), int(self.main.current_frame)))
            frames = [r for r in frames if (part := self.source.segment(int(r[0]))) and part[2] == str(reader.path)]
            if frames:
                self.main.sync_video_to_frame(int(frames[0][0]))
            else:
                self.status = tr('No more events for this track in this result.')
        self.changed.emit()

    @staticmethod
    def summary(row):
        lines = [f"ID {row.get('track_id', '?')} · Raw {row.get('raw_track_id', '?')}",
                 'Observed' if row.get('detected', 1) else 'Added / estimated position',
                 f"Source: {row.get('source', 'raw')} · detection {row.get('raw_det_index', row.get('_lab_det_index', '?'))}"]
        lines.insert(0, f"{row.get('Source', 'Preview')} · Run {row.get('Run', '-')} · {row.get('_preview_mode', '')} {row.get('_preview_config', '')}")
        if row.get('events_layer'):
            lines.append('Candidate diagnostics: ' + row['events_layer'].replace('B', 'Current'))
        for event in row.get('events', [])[:2]:
            lines.append(str(event.get('rejection_reason') or event.get('route') or event.get('path') or event.get('reason') or event.get('kind', 'Event')))
        return '\n'.join(lines)

    def inspect(self, x, y):
        for row in reversed(self.rows(self.main.current_frame)):
            if all(k in row for k in ('x1', 'y1', 'x2', 'y2')):
                bounds = [float(row[k]) for k in ('x1', 'y1', 'x2', 'y2')]
            else:
                cx, cy, w, h = [float(row.get(k, 0)) for k in ('x', 'y', 'w', 'h')]
                bounds = [cx-w/2, cy-h/2, cx+w/2, cy+h/2]
            if bounds[0] <= x <= bounds[2] and bounds[1] <= y <= bounds[3]:
                result = dict(row)
                identity = row.get('_preview_key')
                reader = self.source.readers.get(identity[1]) if identity and identity[0] == 'post' else None
                if reader and self.same_video(reader.result['video']):
                    try:
                        det = row.get('_lab_det_index', row.get('raw_det_index', -1))
                        if self.view == 'Raw':
                            result['events'] = [json.loads(data) for (data,) in reader._query(
                                'SELECT data FROM postprocess_events WHERE frame=? AND det_index=?',
                                (int(self.main.current_frame), int(det)))] if det is not None and int(det) >= 0 else []
                        else:
                            result['events'] = reader.events(self.main.current_frame, row['track_id'], det)
                        if self.view == 'Raw':
                            result['events_config_hash'] = reader.result.get('config_hash')
                            result['events_layer'] = 'B (stale)' if self.stale else 'B'
                    except (ValueError, sqlite3.Error) as exc:
                        result['events_error'] = str(exc)
                return result
        return None

    def refresh(self):
        self.sync_preview_ui()
        # Render generations include view changes even though annotations did not change.
        if hasattr(self.main, 'overlay_packet_context_signature'):
            self.main.overlay_packet_context_signature = None
            self.main.overlay_packet_last_frame = None
        refresh = getattr(self.main, 'refresh_display', None)
        if refresh is not None:
            refresh()
            if hasattr(self.main, 'update_sidebars'):
                self.main.update_sidebars()
            return
        self.main.show_frame(self.main.current_frame, update_panels=True)

    def sync_preview_ui(self):
        """Label preview versus review tables without altering the annotation store."""
        active = self.active()
        loop_widget = getattr(self.main, 'loop_check', None)
        if loop_widget is not None and not self._loop_connected:
            loop_widget.toggled.connect(self.loop_changed)
            self._loop_connected = True
        reader = self.selected_reader() if self.view != 'Raw' else None
        selection_source = (active, self.source.signature() if active else None, self.focus_key)
        if getattr(self, '_hover_source', None) != selection_source:
            self._hover_source = selection_source
            if active and self.focus_key is None and hasattr(self.main,'id_edit'):
                from PySide6.QtCore import QSignalBlocker
                for name in ('id_edit','range_edit','x_edit','y_edit','w_edit','h_edit'):
                    widget = getattr(self.main,name)
                    blocker = QSignalBlocker(widget)
                    widget.clear()
                    del blocker
            interaction = getattr(self.main, 'tracking_input', None)
            if interaction is not None:
                interaction.set_hover(None)
        if hasattr(self.main, 'canvas'):
            self.main.canvas.setProperty('labPreview', active)
        tabs = getattr(self.main, 'tabs', None)
        if tabs is not None and active and self._preview_widgets is None:
            self._preview_widgets = [tabs.tabText(i) for i in range(tabs.count())]
        if active and self._preview_widgets is not None:
            for i, text in enumerate(self._preview_widgets):
                part = self.source.segment(self.main.current_frame)
                suffix = (' (Raw)' if part and part[2] is None else ' (Preview)') if text in tuple(tr(label) for label in ('Current frame', 'IDs', 'Selected ID', 'History')) else ' (Review)'
                tabs.setTabText(i, text if text == tr('Display') else text + tr(suffix))
                if text == tr('Manual traj'):
                    tabs.setTabEnabled(i, False)
                    tabs.setTabToolTip(i, tr('Manual trajectories belong to the review layer. Preview uses Raw/postprocessed detections.'))
        elif not active and self._preview_widgets is not None:
            for i, text in enumerate(self._preview_widgets):
                tabs.setTabText(i, tr(text))
                if text in (tr('Manual traj'), tr('History')):
                    tabs.setTabEnabled(i, True)
                    tabs.setTabToolTip(i, '')
            self._preview_widgets = None
        slider = getattr(self.main, 'slider', None)
        if slider is not None:
            slider.setProperty('labPreview', active)
            slider.setProperty('labBands', self.timeline_bands())
            slider.update()
        if self.hud is None and hasattr(self.main, 'loading_label'):
            self.hud = QLabel(self.main.loading_label.parentWidget())
            self.hud.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.hud.setStyleSheet('background: #18384d; color: white; padding: 4px;')
            self.hud.move(10, 66)
        if self.hud is not None:
            if active:
                frame = self.main.current_frame
                part = self.source.segment(frame)
                reader = self.source.readers.get(part[2]) if part else None
                label = (tr(self.view).upper() + ' · ' if self.view in ('Mixed','Changes') else '') + tr('POSTPROCESS' if reader else 'RAW · tracker IDs')
                if reader:
                    result = reader.result
                    if result.get('provisional'):
                        label += tr(' · Updating (before final cleanup)')
                    label += tr(' · Run {run} · {mode} · {hash}',run=result.get('request_id','?'),mode=result.get('mode',''),hash=str(result.get('config_hash',''))[:10])
                if self.status.startswith(tr('Cannot read preview:')):
                    label += tr(' · Read error — see Inference status')
                elif self.view == 'Raw' and not 1 <= frame <= self.last:
                    label += tr(' · Outside cached range')
                elif self.view not in ('Raw', 'Mixed', 'Changes') and reader is None:
                    label += ' · ' + (self.status if any(word in self.status.lower() for word in ('error','exited',tr('Error').lower(),tr('exited').lower()))
                                      else tr('No result — click Center here / Update'))
                elif reader and not reader.result['start'] <= frame <= reader.result['end']:
                    label += tr(' · Outside preview range')
                elif self.view != 'Raw' and self.stale:
                    label += tr(' · Previous result (stale)')
                if self.focus_anchor is not None:
                    label += tr(' · Selected ID {id}',id=self.focused_id())
                label += tr(' · SINGLE ONLY — double-click empty space to exit' if self.isolate_focus else ' · All boxes')
                self.hud.setText(tr(label))
                self.hud.adjustSize()
                self.hud.show()
                self.hud.raise_()
            else:
                self.hud.hide()

    def close(self):
        self.cancel()
        self.enabled = False
        self.sync_preview_ui()
        self.client.close()
