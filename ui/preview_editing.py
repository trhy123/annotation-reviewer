"""Route existing Edit controls to their selected preview source, not review data."""
from app.i18n import tr
import json
import math
import sqlite3
from pathlib import Path

import pandas as pd
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QFileDialog, QMessageBox
from core.reviewer_core import AnnotationSession, EditCommand, parse_frame_ranges, contiguous_ranges, ranges_to_text, display_track_id
from app.config import resolve_config_path, INFERENCE_RESULTS_DIR


def editor(window):
    if getattr(window, '_preview_native_edit', False):
        return None
    lab = getattr(getattr(window, 'inference_ui', None), 'lab', None)
    return PreviewEditing(lab) if lab is not None and lab.active() else None


class PreviewEditing:
    def __init__(self, lab):
        self.lab, self.window, self.source = lab, lab.main, lab.source

    def ranges(self):
        w = self.window
        if w.all_frames_check.isChecked():
            return [(1, self.lab.last)]
        return parse_frame_ranges(w.range_edit.text(), min_frame=1, max_frame=self.lab.last,
                                  default_start=w.current_frame, default_end=w.current_frame)

    def token(self):
        key = self.lab.focus_key
        if key:
            return None if key[0] in ('raw', 'untracked') else key[1]
        part = self.source.segment(self.window.current_frame)
        if part is None:
            raise ValueError('No loaded data at this frame.')
        return part[2]

    def frames(self, token, ranges):
        if token is None and self.lab.view == 'Changes':
            return sorted({f for lo,hi in ranges for f in range(max(1,lo),min(self.lab.last,hi)+1)})
        return sorted({f for a,b,owner in self.source.segments() if owner == token
                       for lo,hi in ranges for f in range(max(a,lo), min(b,hi)+1)})

    def refresh(self, message):
        self.lab.status = message
        self.window._preview_ids_key = self.window._preview_track_key = None
        self.lab.refresh()
        self.lab.changed.emit()

    def select_rectangle(self, box, *, subtract=False):
        w,lab = self.window,self.lab
        rows = self.source.all_rows() if w.choose_range_over_time_check.isChecked() else self.source.rows(w.current_frame)
        scope = getattr(w,'_box_select_scope',None) or {}
        left,right = box['x']-box['w']/2,box['x']+box['w']/2
        top,bottom = box['y']-box['h']/2,box['y']+box['h']/2
        mode = w.choose_range_mode_combo.currentData() or 'contained'
        selected = []
        for r in rows:
            if scope.get('ids') is not None and r['track_id'] not in scope['ids']:
                continue
            if scope.get('frames') and not any(a <= r['frame'] <= b for a,b in scope['frames']):
                continue
            x,y,rw,rh = (r[k] for k in ('x','y','w','h'))
            matches = (left <= x <= right and top <= y <= bottom) if mode == 'center' else (
                x-rw/2 >= left and x+rw/2 <= right and y-rh/2 >= top and y+rh/2 <= bottom) if mode == 'contained' else (
                x+rw/2 >= left and x-rw/2 <= right and y+rh/2 >= top and y-rh/2 <= bottom)
            if matches:
                selected.append(r)
        keys = lab.selected_keys if w.choose_range_add_check.isChecked() else set()
        if subtract:
            remaining = keys - {r['_preview_key'] for r in selected}
            if remaining == keys:
                return
            lab._selected_keys = remaining
            if not remaining:
                lab.clear_focus()
                for widget in (w.id_edit, w.range_edit, w.x_edit, w.y_edit, w.w_edit, w.h_edit):
                    with QSignalBlocker(widget):
                        widget.clear()
                return
            lab.focus_key = lab.focus_key if lab.focus_key in remaining else min(remaining, key=str)
            row = min(self.source.track_rows(lab.focus_key), key=lambda r: abs(r['frame']-w.current_frame), default=None)
            if row is not None:
                lab.focus(row, accumulate=True)
            return
        keys.update(r['_preview_key'] for r in selected)
        if selected:
            lab._selected_keys = keys
            lab.focus_key = selected[-1]['_preview_key']
            lab.focus(selected[-1],accumulate=True)
        elif not keys:
            lab.clear_focus()

    def validate_selection_source(self, token):
        if any((k[1] if k[0]=='post' else None) != token for k in self.lab.selected_keys):
            raise ValueError('Selection contains different Raw/result sources. Select one source before editing.')

    def native_command(self, method, **kwargs):
        """Reuse interpolation/swap planning with an isolated source session."""
        w = self.window
        saved = (w.session,w.selected_track_ids,w.active_track_id,w.active_uid)
        try:
            if self.lab._pending_parts is not None:
                self.lab.cancel()
                raise ValueError('Calculation cancelled. Select a Raw or completed-result box again before editing.')
            self.lab.cancel()
            token = self.token()
            self.validate_selection_source(token)
            frames = self.frames(token,[(1,self.lab.last)])
            if not frames:
                raise ValueError('No visible frames for this source.')
            before = {f:[] for f in frames}
            for r in self.source.bulk_rows(min(frames),max(frames),token):
                if r['frame'] in before:
                    before[r['frame']].append(r)
            names = () if method == 'command_merge' else ('swap_a','swap_b') if method == 'command_swap_rows' else ('anchor_a','anchor_b')
            for anchor in (getattr(w,name,None) for name in names):
                if anchor and anchor.get('_preview_key'):
                    key = anchor['_preview_key']
                    owner = key[1] if key[0]=='post' else None
                    if owner != token:
                        raise ValueError('Choose both endpoints from the same Raw/result source.')
            session = AnnotationSession()
            session.set_video_info(saved[0].video_path,fps=saved[0].fps,total_frames=self.lab.last,
                                   width=saved[0].width,height=saved[0].height)
            records = [r for rows in before.values() for r in rows]
            session.base_df = session.working_df = pd.DataFrame(records,columns=None if records else ['frame','track_id','class','x','y','w','h'])
            session.original_columns = list(session.working_df.columns)
            w.session = session
            w.selected_track_ids = set(w.parse_id_text(w.id_edit.text()))
            w.active_track_id = self.lab.focused_id()
            w.active_uid = None
            w._preview_native_edit = True
            getattr(w,method)(**kwargs)
            after = {f:session.working_df.loc[session.working_df.frame==f].to_dict('records') for f in frames}
            new_token,changed = self.source.edits.replace(token,after,method.replace('command_',''))
            target = int(w.merge_target_edit.text()) if method == 'command_merge' and changed else (
                w.anchor_a.get('track_id') if method == 'command_interpolate' and changed and w.anchor_a else None)
            if target is not None:
                identity = ('raw' if new_token is None else 'post',
                    str(self.lab.inference.raw_cache) if new_token is None else new_token,int(target))
                self.lab.focus_key = identity
                self.lab._selected_keys = {identity}
                w.id_edit.setText(str(target))
        except (OSError,ValueError,KeyError,sqlite3.Error) as exc:
            QMessageBox.warning(w,tr('Preview edit'),tr(str(exc)))
        finally:
            w.session,w.selected_track_ids,w.active_track_id,w.active_uid = saved
            w._preview_native_edit = False
            self.refresh('Preview edit finished; review annotations are unchanged.')

    def command(self, op, *, keys=None, all_frames=False, confirm=True, split=False):
        w = self.window
        try:
            if self.lab._pending_parts is not None:
                self.lab.cancel()
                raise ValueError('Calculation cancelled. Select a Raw or completed-result box again before editing.')
            self.lab.cancel()  # Never let a pre-edit, late result replace an edit.
            token = self.token()
            self.validate_selection_source(token)
            ranges = [(1,self.lab.last)] if all_frames else self.ranges()
            ids = sorted(w.parse_id_text(w.id_edit.text()))
            if not ids and self.lab.focus_key:
                ids = [self.lab.focused_id()]
            if not ids and op != 'add':
                raise ValueError('Select an ID or enter IDs from the same source.')
            if op == 'set_id':
                target = int(w.split_new_id_edit.text()) if w.split_new_id_edit.text().strip() else self.next_id(token)
                ids = [tid for tid in ids if tid != target]
                if not ids:
                    raise ValueError('New ID is the same as the current ID.')
                if split and not all_frames:
                    ranges = w.split_id_ranges(ranges, self.lab.last)
                if confirm:
                    decision = w.ask_confirm_edit(
                        tr('Change IDs {v0} to {v1} on {v2}.', v0=w.format_id_set(ids),
                           v1=display_track_id(target), v2=w.edit_scope_text(ranges, all_frames=all_frames)),
                        allow_all=not all_frames, allow_range=all_frames, default_yes=True, default_range=split)
                    if decision == 'all':
                        ranges = [(1, self.lab.last)]
                    elif decision == 'range':
                        w.use_range_scope()
                        ranges = self.ranges()
                        if split:
                            ranges = w.split_id_ranges(ranges, self.lab.last)
                    elif decision != 'apply':
                        return False
                confirm = False
            frames = self.frames(token, ranges)
            if not frames:
                raise ValueError('The edit range does not intersect this source.')
            before = {f:[] for f in frames}
            for row in self.source.bulk_rows(min(frames),max(frames),token):
                if row['frame'] in before:
                    before[row['frame']].append(row)
            rows = [r for group in before.values() for r in group]
            df = pd.DataFrame(rows, columns=None if rows else ['frame','track_id','class','x','y','w','h'])
            session = AnnotationSession()
            session.working_df = session.base_df = df
            session.total_frames = self.lab.last
            session.original_columns = list(df.columns)
            commands = []
            params = {'ranges': contiguous_ranges(frames)}
            if op in ('add','update_box'):
                box = w.box_values(['x','y','w','h']) if op == 'add' else w.change_box_values(keys or ['x','y','w','h'])
                if box is None:
                    raise ValueError('Enter numeric box coordinates.')
                if any(not math.isfinite(float(v)) for v in box.values()) or any(float(box[k]) <= 0 for k in ('w','h') if k in box):
                    raise ValueError('Box coordinates must be finite; width and height must be positive.')
                params['box'] = box
            if (op=='update_box' and 'pose_json' in df and
                    df.loc[df.track_id.isin(ids),'pose_json'].astype('string').str.startswith('{',na=False).any()):
                raise ValueError('Load the result before editing points.')
            if op == 'add':
                params.update(track_id=ids[0] if ids else self.next_id(token), **{'class':w.add_class_combo.currentText()})
                commands.append(EditCommand(op,params))
            else:
                if op == 'class':
                    params['class'] = w.class_combo.currentText()
                    if params['class'].lower() == 'multiple':
                        raise ValueError('Choose a single class.')
                if self.lab.focus_key and self.lab.focus_key[0] == 'untracked':
                    matches = df[(df.frame == self.lab.focus_key[2]) & (df.raw_det_index == self.lab.focus_key[3])]
                    params['uid'] = matches.iloc[0]['_review_uid'] if len(matches) else '__absent__'
                if op == 'set_id':
                    command = w.resolve_change_id_overlaps(EditCommand(op, dict(params, track_ids=ids, new_id=target)),
                                                             session=session)
                    if command is None:
                        return False
                    commands.append(command)
                else:
                    commands.extend(EditCommand(op, dict(params, track_id=tid)) for tid in ids)
            if confirm and QMessageBox.question(w,tr('Edit preview'),
                    tr('{v0}: {v1}\nFrames: {v2}\nApply this edit?', v0=(op), v1=('Raw cache' if token is None else 'postprocess result only'), v2=(ranges_to_text(contiguous_ranges(frames))))) != QMessageBox.StandardButton.Yes:
                return False
            for command in commands:
                df = session._apply_command(df,command)
            after = {f:df.loc[df.frame == f].to_dict('records') for f in frames}
            new_token, changed = self.source.edits.replace(token,after,op)
            if op == 'set_id' and commands:
                track = commands[-1].params.get('new_id', commands[-1].params.get('target_id'))
                self.lab.focus_key = ('raw' if new_token is None else 'post',
                    str(self.lab.inference.raw_cache) if new_token is None else new_token,int(track))
                w.id_edit.blockSignals(True)
                w.id_edit.setText(str(track))
                w.id_edit.blockSignals(False)
            self.refresh(f'Edited {len(changed)} frame(s). Raw changes require manual Reprocess range.')
            return True
        except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
            QMessageBox.warning(w,tr('Preview edit'),tr(str(exc)))
            return False

    def undo(self, redo=False):
        try:
            self.lab.cancel()
            self.source.edits.undo(redo)
            self.refresh('Redo preview edit' if redo else 'Undo preview edit')
        except (OSError, ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self.window,tr('Preview history'),tr(str(exc)))

    def next_id(self, token):
        table,column = ('raw_detections','raw_track_id') if token is None else ('preview_rows','track_id')
        return int(self.source.query(token,f'SELECT COALESCE(MAX({column}),0)+1 FROM {table}')[0][0])

    def save(self, path=None):
        """Normal annotation result, with mixed-source IDs explicitly namespaced."""
        from core.annotation_store import ResultStore
        from inference.raw_inference_cache import read_metadata
        from inference.preview_edits import dumps
        from uuid import uuid4
        try:
            if self.lab.active_id is not None:
                raise ValueError('Wait for calculation to finish, or Stop to save the previous completed result.')
            interactive = path is None
            if interactive:
                video = self.window.session.video_path
                folder = Path(video).parent if video else resolve_config_path(self.window.inference_output_edit.text(), INFERENCE_RESULTS_DIR)
                path, _ = QFileDialog.getSaveFileName(self.window,tr('Save preview as annotations'),
                    str(folder / 'preview-edited.sqlite'), tr('Annotation database (*.sqlite)'))
            if not path:
                return
            target = Path(path).resolve().with_suffix('.sqlite')
            protected = {Path(self.lab.inference.raw_cache).resolve(), *(Path(t).resolve() for t in self.source.readers)}
            if self.window.session.annotation_path:
                protected.add(Path(self.window.session.annotation_path).resolve())
            if target in protected:
                raise ValueError('Choose a new result file; do not overwrite Raw or the open review file.')
            if target.exists() and QMessageBox.question(self.window,tr('Replace saved preview'),
                    tr('Replace this existing result?\n{v0}', v0=(target))) != QMessageBox.StandardButton.Yes:
                return
            if target.suffix.lower() != '.sqlite':
                target = target.with_suffix('.sqlite')
            rows, identities, used = [], {}, set()
            displayed = self.source.all_rows(decorations=False)
            next_id = max([int(r['track_id']) for r in displayed] + [0]) + 1
            for r in displayed:
                r = dict(r)
                key = r['_preview_key']
                if key not in identities:
                    track = int(r['track_id'])
                    if track < 0 or track in used:
                        track,next_id = next_id,next_id+1
                    identities[key] = track
                    used.add(track)
                r['preview_original_id'] = r['track_id']
                r['preview_source'] = r.pop('Source')
                r['preview_run'] = r.pop('Run')
                r['track_id'] = identities[key]
                rows.append({k:v for k,v in r.items() if not k.startswith('_') and k not in ('x1','y1','x2','y2')})
            frame = pd.DataFrame(rows)
            if frame.empty:
                frame = pd.DataFrame(columns=['frame','track_id','class','x','y','w','h','detected','confidence'])
            metadata = dict(self.window.session.metadata)
            metadata.update(video=str(self.window.session.video_path), preview_segments=self.source.segments(),
                            preview_configs={t:r.result for t,r in self.source.readers.items()},
                            raw_dirty_frames=sorted(self.source.edits.dirty_frames), state='preview_saved')
            temp = target.with_name(target.stem + '.' + uuid4().hex + '.saving.sqlite')
            try:
                with ResultStore(temp,exclusive=True) as store:
                    history = [dict(op=label,frames=ranges_to_text(contiguous_ranges(sorted(after))),
                        details='Raw' if token is None else 'Postprocess',time='',ids='',seq=i+1)
                        for i,(token,before,after,label) in enumerate(self.source.edits.undo_stack)]
                    store.save(frame, metadata_values=metadata, history=history, raw_cache=self.lab.inference.raw_cache,
                               raw_metadata=read_metadata(self.lab.inference.raw_cache),kind='review')
                temp.replace(target)
            finally:
                if temp.exists():
                    temp.unlink()
            target.with_suffix('.postprocess.json').write_text(dumps(metadata),encoding='utf-8')
            self.lab.inference.result_path = target
            self.lab.inference.result_video = str(self.window.session.video_path)
            self.refresh(f'Saved preview annotations: {target.name}. Load result to review normally.')
            if interactive and self.window.selected_boutlist_row_snapshot:
                self.window.prompt_update_boutlist_fields({'annotation_file': str(target)},
                    reason=tr("The edited annotation database was saved. Use it as this bout's annotation_file?"))
            return target
        except (OSError, ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self.window,tr('Save preview'),tr(str(exc)))

    def apply_to_raw(self, confirm=True):
        """Apply manual result deltas only; stable-ID renumbering is not a Raw edit."""
        try:
            token = self.token()
            if token is None:
                raise ValueError('Select an edited postprocessed result first.')
            history = self.source.query(token,'SELECT before_json,after_json FROM preview_edit_history ORDER BY id')
            changes, touched = {}, set()
            for before_json, after_json in history:
                before, after = json.loads(before_json), json.loads(after_json)
                for f in after:
                    frame = int(f)
                    if not any(a <= frame <= b and t == token for a,b,t in self.source.parts):
                        continue
                    touched.add(frame)
                    old = {int(r.get('raw_det_index',-1)):r for r in before[f] if int(r.get('raw_det_index',-1)) >= 0}
                    new = {int(r.get('raw_det_index',-1)):r for r in after[f] if int(r.get('raw_det_index',-1)) >= 0}
                    for index in old.keys() | new.keys():
                        fields = ('x','y','w','h','class')
                        if index in old and index in new and all(old[index].get(k)==new[index].get(k) for k in fields):
                            continue
                        changes[(frame,index)] = new.get(index)
            additions = {(f,r['_manual_added_key']):r for f in touched for r in self.source.edits.frame_rows(token,f)
                         if r.get('_manual_added_key')}
            frames = {f:self.source.edits.frame_rows(None,f) for f in touched}
            removed_additions = sum(1 for f,rows in frames.items() for r in rows
                                    if r.get('origin_result') == token and (f,r.get('origin_uid')) not in additions)
            if not changes and not additions and not removed_additions:
                raise ValueError('No manual box/class edits, additions or deletions to apply.')
            if confirm and QMessageBox.question(self.window,tr('Apply to Raw'),
                    tr('Apply {v0} edits/deletions, {v1} added positions and {v2} removed additions to Raw?\nStable ID renumbering is not copied.', v0=(len(changes)), v1=(len(additions)), v2=(removed_additions))) != QMessageBox.StandardButton.Yes:
                return
            for (frame,index),r in changes.items():
                if r is None:
                    frames[frame] = [raw for raw in frames[frame] if raw['raw_det_index'] != index]
                else:
                    raw = next((raw for raw in frames[frame] if raw['raw_det_index'] == index), None)
                    if raw is None:
                        raise ValueError('The referenced Raw detection was deleted. Undo that edit or reprocess first.')
                    raw.update({k:r[k] for k in ('x','y','w','h','class')})
            next_id = int(self.source.query(None,'SELECT COALESCE(MAX(raw_track_id),0)+1 FROM raw_detections')[0][0])
            id_map = {}
            for (frame,uid),r in additions.items():
                existing = next((v for v in frames[frame] if v.get('origin_result') == token and v.get('origin_uid') == uid),None)
                if existing is not None:
                    id_map[r['track_id']] = existing['track_id']
            for frame,rows in frames.items():
                frames[frame] = [r for r in rows if r.get('origin_result') != token or (frame,r.get('origin_uid')) in additions]
            for (frame,uid),r in additions.items():
                raw = next((raw for raw in frames[frame] if raw.get('origin_result') == token and raw.get('origin_uid') == uid),None)
                if raw is None:
                    if r['track_id'] not in id_map:
                        id_map[r['track_id']],next_id = next_id,next_id+1
                    raw = dict(frame=frame,track_id=id_map[r['track_id']],raw_det_index=-1,confidence=100,
                               detected=0,source='manual_edit',origin_result=token,origin_uid=uid)
                    frames[frame].append(raw)
                raw.update({k:r[k] for k in ('x','y','w','h','class')})
            self.lab.cancel()
            self.source.edits.replace(None,frames,'Apply to Raw')
            self.refresh('Applied manual result edits to Raw. Reprocess range when ready.')
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self.window,tr('Apply to Raw'),tr(str(exc)))
