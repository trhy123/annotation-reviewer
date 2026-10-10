"""Interactive postprocess controller; result databases are always read-only."""
from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal


def output_root(value):
    path = Path(value)
    if path.suffix.lower() in {'.csv', '.sqlite', '.sqlite3', '.db'}:
        path = path.parent
    if path.name.lower() == 'csv':
        path = path.parent
    return path if path.name.lower() == 'detection.postprocess_lab' else path / 'detection.postprocess_lab'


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
        self.pending = []

    def send(self, command):
        if self.process is None:
            if command['op'] != 'run':
                return
            program, prefix = self.main.detection_worker_command()
            proc = QProcess(self)
            self.process = proc
            self.buffer = b''
            proc.readyReadStandardOutput.connect(self.read_stdout)
            proc.readyReadStandardError.connect(lambda: proc.readAllStandardError())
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
            self.event.emit({'event': 'error', 'error': 'Lab worker exited; update to restart.'})
        proc.deleteLater()

    def close(self):
        if self.process is not None:
            self.send({'op': 'close'})
            if not self.process.waitForFinished(500):
                self.process.kill()
                self.process.waitForFinished(500)


class PostprocessLabController(QObject):
    changed = Signal()

    def __init__(self, detection):
        super().__init__(detection)
        self.detection = detection
        self.main = detection.main
        settings = self.main.settings
        self.enabled = str(settings.value('detection/lab/enabled', 'false')).lower() in ('true', '1')
        self.loop = str(settings.value('detection/lab/loop', 'false')).lower() in ('true', '1')
        self.view = str(settings.value('detection/lab/view', 'B'))
        if self.view not in ('Raw', 'A', 'B'):
            self.view = 'B'
        self.start, self.end, self.last = 1, 1, 1
        self.metadata = {}
        self.a = self.b = None
        self.history = []
        self.trials = []
        self.before_seconds = float(settings.value('detection/lab/before_seconds', 30))
        self.after_seconds = float(settings.value('detection/lab/after_seconds', 30))
        self.anchor_frame = int(self.main.current_frame)
        self.focus_anchor = None
        self.request_id = 0
        self.active_id = None
        self.request_video = None
        self.stale = False
        self.status = 'Select a raw cache. Local = approximate; Full = exact within cached scope.'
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
        return bool(self.enabled and self.detection.raw_cache and self.same_video(self.detection.raw_video))

    def cache_changed(self):
        self.cancel()
        self.a = self.b = None
        self.history.clear()
        self.trials.clear()
        self.focus_anchor = None
        self.metadata = {}
        if self.detection.raw_cache:
            from ui.detection_controller import cache_metadata
            self.metadata = cache_metadata(self.detection.raw_cache)
            self.last = int(self.metadata['last_frame'])
            self.start, self.end = centered_interval(self.main.current_frame,
                self.metadata.get('source_fps') or self.metadata.get('fps') or
                getattr(self.main.session, 'fps', 30) or 30, self.last)
            settings = self.main.settings
            if settings.value('detection/lab/interval_cache', '') == str(self.detection.raw_cache):
                self.start = max(1, min(int(settings.value('detection/lab/start', self.start)), self.last))
                self.end = max(self.start, min(int(settings.value('detection/lab/end', self.end)), self.last))
            self.save_interval()
            self.config_changed()
        self.changed.emit()

    def center(self):
        self.anchor_frame = int(self.main.current_frame)
        self.update_interval()
        self.save_interval()
        self.config_changed()
        self.changed.emit()

    def update_interval(self):
        fps = float(self.metadata.get('source_fps') or self.metadata.get('fps') or getattr(self.main.session, 'fps', 30) or 30)
        self.start = max(1, min(self.last, self.anchor_frame - round(self.before_seconds * fps)))
        self.end = max(self.start, min(self.last, self.anchor_frame + round(self.after_seconds * fps)))

    def preview_config(self):
        return copy.deepcopy(getattr(self.detection, 'draft_config', None) or self.detection.effective_config())

    def keep_trial(self):
        if self.b is None or self.stale or self.active_id is not None:
            return
        self.trials.append(copy.deepcopy(self.b.result))
        self.trials = self.trials[-5:]
        self.changed.emit()

    def select_view(self, value):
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
        if getattr(self.main, '_loading_depth', 0) or not hasattr(self.main, 'loading_label'):
            return
        label = self.main.loading_label
        if text:
            label.setText(text)
            self.main.update_loading_label_geometry()
            label.show()
            label.raise_()
        elif label.text().startswith('Updating preview'):
            label.hide()

    def save_interval(self):
        settings = self.main.settings
        settings.setValue('detection/lab/interval_cache', str(self.detection.raw_cache or ''))
        settings.setValue('detection/lab/start', self.start)
        settings.setValue('detection/lab/end', self.end)

    def set_option(self, name, value, persist=True):
        tracking = getattr(self.main, 'tracking_controller', None)
        if name == 'enabled' and value and (getattr(tracking, 'buffer', None) is not None
                                            or getattr(tracking, 'curve_preview', None) is not None):
            self.status = 'Finish or cancel the active manual track edit before enabling the read-only lab.'
            self.changed.emit()
            return
        setattr(self, name, value)
        if persist:
            self.main.settings.setValue('detection/lab/' + name, value)
        if name == 'enabled' and not value:
            self.cancel()
        elif name == 'enabled' and value:
            self.config_changed()
        self.refresh()
        self.changed.emit()

    def config_changed(self):
        if self.active():
            self.stale = True
            self.cancel()
            self.status = 'Settings changed; previous layer is stale.'
            self.debounce.start()
            self.changed.emit()

    def cancel(self):
        self.debounce.stop()
        self.loading_notice()
        if self.active_id is not None:
            self.client.send({'op': 'cancel', 'request_id': self.active_id})
            self.active_id = None
            self.stale = True
            self.status = 'Cancelled; previous layer is stale.'
        self.changed.emit()

    def update(self, mode='local'):
        if not self.active():
            self.status = 'Enable the lab and select a raw cache for the current video.'
            self.changed.emit()
            return
        self.cancel()
        try:
            from ui.detection_controller import cache_metadata
            self.metadata = cache_metadata(self.detection.raw_cache)
            self.last = int(self.metadata['last_frame'])
            self.start = max(1, min(self.start, self.last))
            self.end = max(self.start, min(self.end, self.last))
            value = self.main.detect_output_edit.text().strip()
            if not value:
                raise ValueError('Choose an output directory first.')
            self.request_id += 1
            self.active_id = self.request_id
            self.request_video = str(self.main.session.video_path)
            self.stale = True
            self.status = f'{"Full exact" if mode == "full" else "Local approximate"} running; previous layer is stale.'
            self.loading_notice('Updating preview…')
            self.client.send(dict(op='run', request_id=self.active_id,
                raw_cache=str(self.detection.raw_cache), config=self.preview_config(),
                start=1 if mode == 'full' else self.start, end=self.last if mode == 'full' else self.end,
                mode=mode, output_root=str(output_root(value)), video=self.request_video))
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.active_id = None
            self.loading_notice()
            self.status = f'Error: {exc}; previous layer is stale.'
        self.changed.emit()

    def handle_event(self, payload):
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
        if event == 'result':
            if not self.same_video(payload.get('video')):
                self.status = 'Result belongs to another video; previous layer is stale.'
                self.active_id = None
            else:
                try:
                    reader = ResultReader(payload)
                    reader.rows(self.main.current_frame)  # Validate before replacing the prior layer.
                    self.b = reader
                    self.history = [copy.deepcopy(payload), *self.history][:5]
                    self.view = 'B'
                    self.main.settings.setValue('detection/lab/view', 'B')
                    self.active_id = None
                    self.stale = False
                    self.status = (f"{'Full exact' if payload['mode'] == 'full' else 'Local approximate'} "
                                   f"frames {payload['start']}–{payload['end']} · {payload.get('row_count', '?')} rows")
                    if payload.get('result') or payload.get('csv'):
                        self.detection.result_path = Path(payload.get('result') or payload['csv'])
                        self.detection.result_video = payload['video']
                    self.refresh()
                except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
                    self.active_id = None
                    self.status = f'Invalid result: {exc}; previous layer is stale.'
        elif event in ('error', 'cancelled'):
            self.active_id = None
            self.stale = True
            self.status = f"{payload.get('error', event)}; previous layer is stale."
        elif event == 'progress':
            first = int(payload.get('compute_start', 1))
            percent = max(0, min(100, 100*(int(payload.get('frame', 0))-first+1)//max(1, int(payload.get('total', 1))-first+1)))
            self.loading_notice(f'Updating preview… {percent}%')
            self.status = f"Processing {payload.get('frame', '')}/{payload.get('total', '')}; previous layer is stale."
        self.changed.emit()

    def pin(self):
        if self.b and self.same_video(self.b.result['video']):
            self.a = self.b
            self.changed.emit()

    def recall(self, index):
        if 0 <= index < len(self.history):
            result = self.history[index]
            if self.same_video(result['video']):
                self.detection.set_config(result['config'])
                self.cancel()
                self.b = ResultReader(result)
                self.view = 'B'
                self.stale = False
                self.status = f"Recalled {result['mode']} frames {result['start']}–{result['end']}"
                self.refresh()
                self.changed.emit()

    def rows(self, frame):
        if not self.active():
            return []
        try:
            if self.view == 'Raw':
                from detection.raw_detection_cache import preview_frame
                rows = preview_frame(self.detection.raw_cache, frame)
            else:
                reader = self.selected_reader()
                rows = reader.rows(frame) if reader and self.same_video(reader.result['video']) else []
            if self.focus_anchor is not None:
                track = self.focused_id()
                rows = [row for row in rows if row['track_id'] == track]
            return rows
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.status = f'Cannot read preview: {exc}'
            self.changed.emit()
            return []

    def focus(self, row):
        det = row.get('raw_det_index', row.get('_lab_det_index', -1))
        self.focus_anchor = (int(self.main.current_frame), int(det)) if det is not None and int(det) >= 0 else None
        self.status = self.summary(row).replace('\n', ' · ')
        self.refresh()
        self.changed.emit()

    def clear_focus(self):
        self.focus_anchor = None
        self.refresh()
        self.changed.emit()

    def focused_id(self):
        if self.focus_anchor is None:
            return None
        frame, det = self.focus_anchor
        reader = self.selected_reader()
        if self.view == 'Raw':
            from detection.raw_detection_cache import preview_frame
            rows = preview_frame(self.detection.raw_cache, frame)
        else:
            rows = reader.rows(frame) if reader else []
        return next((row['track_id'] for row in rows if row.get('raw_det_index', row.get('_lab_det_index')) == det), None)

    def jump_event(self, direction):
        reader = self.selected_reader()
        track = self.focused_id()
        if reader is None or track is None or self.view == 'Raw':
            self.status = 'Click an observed postprocessed box to focus a track first.'
        else:
            operator, order = ('>', 'ASC') if direction > 0 else ('<', 'DESC')
            frames = reader._query(
                f'SELECT frame FROM postprocess_events WHERE track_id=? AND frame{operator}? ORDER BY frame {order} LIMIT 1',
                (int(track), int(self.main.current_frame)))
            if frames:
                self.main.sync_video_to_frame(int(frames[0][0]))
            else:
                self.status = 'No more events for this track in this result.'
        self.changed.emit()

    @staticmethod
    def summary(row):
        lines = [f"ID {row.get('track_id', '?')} · Raw {row.get('raw_track_id', '?')}",
                 'Observed' if row.get('detected', 1) else 'Estimated position (not an observation)',
                 f"Source: {row.get('source', 'raw')} · detection {row.get('raw_det_index', row.get('_lab_det_index', '?'))}"]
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
                reader = self.selected_reader()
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
        # Render generations include view changes even though annotations did not change.
        if hasattr(self.main, 'overlay_packet_context_signature'):
            self.main.overlay_packet_context_signature = None
            self.main.overlay_packet_last_frame = None
        refresh = getattr(self.main, 'refresh_display', None)
        if refresh is not None:
            refresh()
            return
        self.main.show_frame(self.main.current_frame, update_panels=True)

    def close(self):
        self.cancel()
        self.client.close()
