"""Semantic operations shared by local Python, the assistant and the MCP bridge."""
import copy
import math
from pathlib import Path

from core.reviewer_core import EditCommand


def inference_recipe(w):
    """Describe the current controls only. They cannot prove how a past run was made."""
    from app.config import DEFAULT_MODEL_PATH, resolve_config_path
    model = resolve_config_path(w.inference_model_edit.text(), DEFAULT_MODEL_PATH)
    return model, dict(origin='current_controls', model=model.name, sha256=None,
                       mode=w.inference_mode_combo.currentData(), classes=copy.deepcopy(w.model_class_names),
                       detector={key: getattr(w, 'inference_yolo_' + key).value()
                                 for key in ('conf', 'iou', 'imgsz', 'max_det')},
                       nms=w.inference_yolo_nms.currentData(), augment=w.inference_yolo_augment.isChecked(),
                       agnostic_nms=w.inference_yolo_agnostic_nms.isChecked(),
                       postprocess=w.inference_ui.effective_config())


def _source_point(w, frame, x, y):
    if (type(frame) is not int or w.playback_is_running() or frame != w.current_frame
            or not all(type(n) in (int, float) and math.isfinite(n) for n in (x, y))
            or not (0 <= x < w.session.width and 0 <= y < w.session.height)):
        raise ValueError('Use the current paused frame and a point inside the source image.')
    return float(x), float(y)


def frame_sheet(w, frames, crop, side):
    """Keep source frame numbering. Never seek or change selection in the editor."""
    import cv2
    import numpy as np
    from media.video_frame_reader import OrdinalVideoCapture
    if (not 1 <= len(frames) <= 12 or w.playback_is_running() or w.video_index_pending()
            or any(type(f) is not int or not 1 <= f <= w.session.max_frame for f in frames)):
        raise ValueError('Pause and choose 1 to 12 indexed source frames.')
    x, y, width, height = crop
    cols = math.ceil(math.sqrt(len(frames)))
    rows = math.ceil(len(frames) / cols)
    scale = min(1, (side or 2048) / max(cols*width, rows*height))
    tw, th = max(1, round(width*scale)), max(1, round(height*scale))
    result = np.zeros((rows*th, cols*tw, 3), np.uint8)
    reader = None
    try:
        for i, f in enumerate(frames):
            img = w.frame_cache.get(f)
            if img is None and w.session.video_path:
                if reader is None:
                    reader = OrdinalVideoCapture(w.session.video_path, seek_mode='accurate')
                img = reader.read_frame(f)
            if img is None or img.shape[:2] != (w.session.height, w.session.width):
                raise ValueError(f'Cannot verify source frame {f}.')
            j, k = divmod(i, cols)
            tile = result[j*th:(j+1)*th, k*tw:(k+1)*tw]
            cv2.resize(img[y:y+height, x:x+width], (tw, th), dst=tile, interpolation=cv2.INTER_AREA)
            if th >= 40 and tw >= 80:
                for color, stroke in [((0, 0, 0), 3), ((255, 255, 255), 1)]:
                    cv2.putText(tile, str(f), (4, 17), cv2.FONT_HERSHEY_SIMPLEX, .5, color, stroke)
    finally:
        if reader is not None:
            reader.release()
    return result, dict(frames=frames, columns=cols, rows=rows, order='row-major')


def job_start(w, kind, cancel, path=None):
    api = getattr(w, 'reviewer_api', None)
    if api is None:
        return {}
    api.job_serial += 1
    data = dict(job_id=api.job_serial, kind=kind, status='running')
    if path:
        data['file'] = Path(path).name
    api.tasks[api.job_serial] = (data, cancel)
    for idx in list(api.tasks)[:-64]:
        if api.tasks[idx][1] is None:
            del api.tasks[idx]
    return data


def job_end(w, data, status, message=None):
    if data:
        data.update(status=status)
        if message:
            data.update(message=str(message)[:500])
        w.reviewer_api.tasks[data['job_id']] = (data, None)


def inference_job_end(w, proc, code):
    job = getattr(proc, 'reviewer_job', None)
    if job:
        status = 'completed' if proc.property('worker_done') and not code else (
            'cancelled' if job.get('phase') == 'stopped' or job['status'] == 'cancel_requested' else 'failed')
        job_end(w, job, status)


class WorkflowActions:
    def _jobs(self, job_id: int = None):
        """Poll a job or list recent saves, exports, Script and inference tasks. Includes batch queue."""
        if job_id is not None:
            if job_id not in self.tasks:
                raise ValueError('Unknown or expired job.')
            return dict(self.tasks[job_id][0])
        dlg = self.parent().batch_dialog
        return dict(tasks=[dict(entry) for entry, _ in self.tasks.values()],
                    queue=[dict(index=i, status=row.get('status'), frame=row.get('frame'))
                           for i, row in enumerate(dlg.jobs) if not row.get('removed')] if dlg else [])

    def _cancel_job(self, job_id: int):
        """Request cooperative cancellation of a running job. Poll jobs for final status."""
        data = self._jobs(job_id)
        cancel = self.tasks[job_id][1]
        if cancel and data['status'] == 'running':
            cancel()
            if self.tasks[job_id][1]:
                self.tasks[job_id][0].update(status='cancel_requested')
        return self._jobs(job_id)

    def _events(self, kind: str, index: int = None, event_type: str = None, start: int = None,
                end: int = None, note: str = None, event_kind: str = None, ids: list[int] = None):
        """Add, update or delete a project event. Zero-based index, inclusive frames. Optional event_kind: auto, interval or point."""
        w = self.parent()
        rows = w.normalized_info_events()
        if kind == 'add':
            index = len(rows)
            rows.append({})
        elif kind not in ('update', 'delete') or type(index) is not int or not 0 <= index < len(rows):
            raise ValueError('Choose add or an existing event index for update/delete.')
        if kind == 'delete':
            rows.pop(index)
        else:
            row = dict(rows[index])
            row.update({k: v for k, v in dict(type=event_type, start=start, end=end, note=note).items()
                        if v is not None})
            if row.get('type') not in w.event_type_map() and not (
                    kind=='update' and rows[index].get('boris') and row.get('type')==rows[index]['type']):
                raise ValueError('Choose an event type: ' + ', '.join(w.event_type_map()))
            if (any(type(row.get(k)) is not int for k in ('start', 'end'))
                    or not 1 <= row['start'] <= row['end'] <= w.session.max_frame):
                raise ValueError('Invalid event interval.')
            if ids is not None:
                from core.markers import link_ids
                row['ids'] = link_ids(ids)
            if event_kind is not None:
                if event_kind not in ('auto','point','interval') or (event_kind=='point' and row['start']!=row['end']):
                    raise ValueError('Use auto, interval or a single-frame point.')
                if event_kind == 'interval':
                    row['event_kind'] = 'interval'
                else:
                    row.pop('event_kind',None)
            rows[index] = row
        ok = w.commit_info_events(rows, note=kind.capitalize() + ' information event',
                                  edited_indices=None if kind == 'delete' else [index])
        return dict(changed=bool(ok), events=w.normalized_info_events())

    def _camera(self, kind: str, frame: int, slot: int = None, x: float = None, y: float = None,
                new_frame: int = None):
        """anchor(slot,x,y) on paused source frame, move(new_frame) or delete a keyframe. Slots start at 0."""
        w = self.parent()
        if (not w.camera_motion_enable_check.isChecked() or w.tracking_controller.camera_anchor is not None
                or type(frame) is not int or not 1 <= frame <= w.session.max_frame):
            raise ValueError('Enable camera compensation, finish tracking and provide a valid frame.')
        if kind == 'anchor' and type(slot) is int and 0 <= slot < w.camera_anchor_count:
            point = _source_point(w, frame, x, y)
            w.select_camera_anchor(slot)
            w.set_camera_motion_anchor_at(*point)
        elif kind == 'move' and type(new_frame) is int:
            if not w.move_camera_keyframe(frame, new_frame):
                raise ValueError('Choose an existing keyframe and a free destination.')
        elif kind == 'delete' and frame in w._camera_table_frames:
            w.clear_camera_anchor_row_selection()
            w.camera_motion_table.clearSelection()
            w.camera_motion_table.selectColumn(w._camera_table_frames.index(frame))
            if not w.delete_camera_table_selection() or frame in w.camera_motion_keyframes:
                raise ValueError('Camera keyframe was not removed.')
        else:
            raise ValueError('Check camera operation, slot and keyframe.')
        return self._project('camera')

    def _scale(self, kind: str, bar: int = None, point: int = None, frame: int = None,
               x: float = None, y: float = None, length_cm: float = None):
        """begin, add, move/insert(frame,x,y), delete, length(length_cm), undo, redo, apply or cancel. Zero-based bar and point (segment for insert/length)."""
        w = self.parent()
        if kind == 'begin':
            w.begin_scale_edit()
        elif not w.scale_edit_active:
            raise ValueError('Begin a scale draft first.')
        elif kind == 'add':
            w.add_scale_bar()
        elif kind in ('undo', 'redo'):
            w.undo_scale_draft(redo=kind == 'redo')
        elif kind == 'cancel':
            w.cancel_scale_edit()
        elif kind == 'apply':
            if not w.apply_scale_edit():
                raise ValueError('Review the scale draft before applying.')
        else:
            if type(bar) is not int or not 0 <= bar < len(w.scale_pending_bars):
                raise ValueError('Invalid scale bar.')
            line = w.scale_pending_bars[bar]
            if type(point) is not int or not 0 <= point < len(line['points']) - int(kind in ('insert', 'length')):
                raise ValueError('Invalid point or segment.')
            if kind == 'length' and length_cm is not None and math.isfinite(length_cm) and length_cm > 0:
                lengths = w.scale_length_map(line)
                lengths[point] = float(length_cm)
                line['role'] = 'metric_ruler'
                w.write_scale_length_map(line, lengths)
                w.refresh_scale_segment_edit()
            elif kind == 'delete':
                w.scale_selected_point = (bar, point)
                if not w.scale_delete_selected_point():
                    raise ValueError('Cannot delete this point.')
            elif kind in ('move', 'insert'):
                src = _source_point(w, frame, x, y)
                pos = w.scale_space_point_from_source(*src, frame_id=frame)
                if pos is None or not (w.move_scale_point_to(bar, point, *pos, source_point=src) if kind == 'move'
                        else w.scale_insert_middle_point(bar, point, pos, source_point=src)):
                    raise ValueError('Check the scale point coordinates.')
            else:
                raise ValueError('Check scale operation or positive length.')
        return self._project('scale_draft' if w.scale_edit_active else 'scale')

    def _export_video(self, path: str):
        """Export MP4 using the current export options to a NEW absolute local path. Check jobs."""
        w = self.parent()
        dest = Path(path)
        if (not dest.is_absolute() or dest.drive.startswith(chr(92)*2) or dest.suffix.lower() != '.mp4'
                or not dest.parent.is_dir() or dest.exists() or dest.is_symlink()
                or w.video_index_pending() or w.export_worker is not None or w.session.working_df.empty):
            raise ValueError('Finish indexing/export and choose a new local MP4 file.')
        if w.export_settings_dialog is None:
            w.open_export_settings_dialog()
        start = self.job_serial
        w.accept_export_settings(destination=dest)
        return self._jobs(self.job_serial) if self.job_serial > start else dict(status='not_started')

    def _source_edit(self, kind: str, target: str = None, output: str = None,
                     source_frame: int = None, target_frame: int = None, search_frames: int = 0,
                     offset: int = None):
        """Open Clip or run match, align (SQLite only) or clip (current Trim/Crop rules). Absolute local paths only. Poll jobs and cancel_job."""
        from ui.clip_dialog import show_clip
        w = self.parent()
        if kind not in ('open','match','align','clip') or not w.session.video_path:
            raise ValueError('Open a video and choose open, match, align or clip.')
        dialog = show_clip(w)
        if dialog.busy or dialog.source!=Path(w.session.video_path):
            raise ValueError('Finish the current task or reopen Clip.')
        if kind=='open':
            return dict(open=True)
        paired = kind!='clip'
        dialog.tabs.setCurrentIndex(int(paired))
        if paired:
            video = Path(target) if target else dialog.other
            if not video or not video.is_absolute() or video.drive.startswith(chr(92)*2) or not video.is_file():
                raise ValueError('Choose a local target video.')
            if video!=dialog.other:
                dialog.set_other(video)
                if dialog.other!=video:
                    raise ValueError(dialog.status.text())
            dialog.sync.setChecked(False)
            for i,value in enumerate((source_frame,target_frame)):
                field = dialog.ranges[i][2]
                if value is not None:
                    if not 1<=value<=field.maximum():
                        raise ValueError('Frame outside video.')
                    field.setValue(value)
            if not 0<=search_frames<=dialog.radius.maximum():
                raise ValueError('Invalid number of search frames.')
            dialog.radius.setValue(search_frames)
        if kind=='match':
            dialog.find()
        else:
            if kind=='align':
                if offset is None or not dialog.shift.minimum()<=offset<=dialog.shift.maximum():
                    raise ValueError('Confirm a valid frame offset.')
                dialog.sync.setChecked(True)
                dialog.shift.setValue(offset)
            path = Path(output or '')
            if not path.is_absolute() or path.drive.startswith(chr(92)*2) or path.exists():
                raise ValueError('Choose a new local output.')
            dialog.output.setText(str(path))
            dialog.output.setModified(True)
            dialog.export()
        if not dialog.busy:
            raise ValueError(dialog.status.text())
        return dict(dialog.busy[2])

    def _build_indexes(self, videos: list):
        """Build PTS indexes beside a list of local videos through the index queue."""
        w = self.parent()
        paths = [Path(p) for p in videos]
        if not paths or any(not p.is_absolute() or p.drive.startswith(chr(92)*2) or not p.is_file() for p in paths):
            raise ValueError('Choose local video files.')
        w.open_video_indexes()
        d = w.video_index_dialog
        if d.running or any(row['status'] in ('pending','cancelled','error') for row in d.jobs):
            raise ValueError('Finish or clear the current index queue first.')
        d.beside.setChecked(True)
        d.add_paths(paths)
        d.start()
        return dict(d.task)

    def _inference(self, kind: str, videos: list = None):
        """single with current settings, queue(videos) in Batch, start/stop selected (all if no selection), pause or stop_single."""
        w = self.parent()
        start = self.job_serial
        if kind == 'single' and w.inference_start_btn.isEnabled() and (
                w.session.video_path or w.inference_mode_combo.currentData() == 'replay'):
            w.start_single_inference()
        elif kind == 'queue' and videos and len(videos) <= 1000 and all(
                Path(p).is_absolute() and not Path(p).drive.startswith(chr(92)*2)
                and Path(p).is_file() for p in videos):
            w.open_batch_inference_dialog()
            w.batch_dialog.add_video_paths(videos)
        elif kind == 'start' and w.batch_dialog:
            w.batch_dialog.start_batch()
        elif kind == 'stop' and w.batch_dialog:
            w.batch_dialog.stop_current()
        elif kind == 'pause' and w.inference_process:
            w.toggle_inference_pause()
        elif kind == 'stop_single' and w.inference_process:
            w.stop_inference_process()
        else:
            raise ValueError('Check video paths, inference settings and active tasks.')
        if kind == 'single':
            return self._jobs(self.job_serial) if self.job_serial > start else dict(status='not_started')
        return self._jobs()

    def _batch(self, operations: list):
        """Apply 1–128 independent edit_range operations as one undo step. Overlapping ID scopes require separate calls."""
        if not 1 <= len(operations) <= 128:
            raise ValueError('Choose 1–128 range edits.')
        scopes, commands = [], []
        for item in operations:
            cmd = self._range_command(**item)
            ids = {item['track_id']}
            if item['kind'] in ('set_id', 'swap'):
                ids.add(item['new_id'])
            start, end = item['start'], item['end']
            if any(ids & seen and start <= last and end >= first for seen, first, last in scopes):
                raise ValueError('Overlapping operations. Split into separate calls.')
            scopes.append((ids, start, end))
            commands.append(dict(op=cmd.op, params=cmd.params))
        expected = [self.expected_ids(item) for item in operations]
        if not self._apply_explicit(EditCommand('batch_edit', dict(commands=commands),
                                                note=f'{len(commands)} range edits')):
            return dict(applied=False)
        if getattr(self.parent(), '_active_edit_worker', None):
            return dict(status='running')
        return dict(applied=True, checks=[self.check_range(item, ids) for item, ids in zip(operations, expected)])

    def expected_ids(self, item):
        if item.get('kind') not in ('set_id', 'swap'):
            return None
        old, new = item['track_id'], item['new_id']
        rows = self.parent().session.working_df
        rows = rows.loc[rows.frame.between(item['start'], item['end']) & rows.track_id.isin([old, new])]
        mapping = {old: new, new: old if item['kind'] == 'swap' else new}
        return sorted((mapping[r.track_id], r.frame, r.x, r.y, r.w, r.h) for r in rows.itertuples())

    def check_row(self, item):
        kind = item.get('kind', 'update_box')
        if kind == 'add':
            return self.check_range(dict(item, start=item['frame'], end=item['frame']))
        row = self.parent().session.row_by_uid(item.get('uid'))
        if kind == 'delete':
            return dict(verified=row is None)
        if row is None:
            return dict(verified=False)
        if kind == 'class':
            return dict(verified=bool(row['class'] == item['label'].strip()))
        if kind == 'set_id':
            return dict(verified=bool(row.track_id == item['track_id']))
        return dict(verified=all(abs(row[k] - float(v)) <= 1e-5 for k, v in item['box'].items()))

    def check_range(self, item, expected=None):
        rows = self.parent().session.working_df
        rows = rows.loc[rows.frame.between(item['start'], item['end'])]
        selected = rows.loc[rows.track_id == item['track_id']]
        kind = item['kind']
        result = dict(track_id=item['track_id'], count=len(selected))
        if kind == 'delete':
            result['verified'] = selected.empty
        elif kind in ('set_id', 'swap'):
            both = rows.loc[rows.track_id.isin([item['track_id'], item['new_id']])]
            result['verified'] = expected == sorted((r.track_id, r.frame, r.x, r.y, r.w, r.h)
                                                    for r in both.itertuples())
        elif kind == 'interpolate':
            _, gaps = self.parent().session.interpolation_gap_plan(item['track_id'], item['start'], item['end'])
            result['verified'] = not selected.empty and not gaps
        elif kind == 'class':
            result['verified'] = not selected.empty and bool((selected['class'] == item['label']).all())
        elif kind in ('add', 'update_box'):
            result['verified'] = (not selected.empty and (kind != 'add' or
                (selected.frame.nunique() == item['end'] - item['start'] + 1 and
                 bool((selected['class'] == item['label']).all()))) and
                all(bool((selected[k] - float(v)).abs().le(1e-5).all()) for k, v in item['box'].items()))
        return result
