"""Transactional frame edits. Review annotations are never a write target here."""
import json
import math
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from inference.raw_inference_cache import metadata_table, read_metadata, preview_frame


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if hasattr(value, 'item'):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def dumps(value):
    return json.dumps(clean(value), ensure_ascii=False, sort_keys=True, allow_nan=False)


class PreviewEdits:
    def __init__(self, source):
        self.source = source
        self.undo_stack = []
        self.redo_stack = []
        self.dirty_frames = set()
        self.baseline = {}

    def frame_rows(self, token, frame):
        if token is None:
            return preview_frame(self.source.lab.inference.raw_cache, frame)
        return self.source.readers[token].rows(frame)

    def writable_result(self, token):
        """Copy on edit: trials and original replay artifacts remain reproducible."""
        reader = self.source.readers[token]
        if reader.result.get('editable_copy'):
            return token
        import copy
        from uuid import uuid4
        new = Path(token).with_name(Path(token).stem + '-edited-' + uuid4().hex[:8] + '.sqlite')
        src = sqlite3.connect(Path(token).as_uri() + '?mode=ro', uri=True)
        dst = sqlite3.connect(new)
        try:
            src.backup(dst)
        finally:
            src.close()
            dst.close()
        result = copy.deepcopy(reader.result)
        result.update(result_path=str(new), editable_copy=True, csv=None, result=None)
        edited = type(reader)(result)
        new_token = str(edited.path)
        self.source.readers[new_token] = edited
        if not any(owner == token for _,_,owner in self.source.parts):
            self.source.install(edited)
        self.source.parts = [(a,b,new_token if owner == token else owner) for a,b,owner in self.source.parts]
        lab = self.source.lab
        lab.b = edited
        lab.view = 'Mixed'
        if lab.focus_key and lab.focus_key[1] == token:
            lab.focus_key = (lab.focus_key[0], new_token, *lab.focus_key[2:])
        for name in ('anchor_a','anchor_b','swap_a','swap_b'):
            anchor = getattr(getattr(lab,'main',None),name,None)
            if anchor and anchor.get('_preview_key') and anchor['_preview_key'][1] == token:
                anchor['_preview_key'] = ('post',new_token,*anchor['_preview_key'][2:])
        return new_token

    @staticmethod
    def normalize(rows, raw, next_index=0):
        result = []
        used = set()
        manual_keys = set()
        next_index = max(next_index, max([int(r.get('raw_det_index') or 0) for r in rows] + [-1]) + 1)
        for row in rows:
            row = clean(dict(row))
            for key in ('x1', 'x2', 'y1', 'y2'):
                row.pop(key, None)  # Geometry is always derived from edited XYWH.
            if raw:
                index = row.get('raw_det_index')
                if index is None or int(index) < 0 or int(index) in used:
                    index, next_index = next_index, next_index + 1
                index = int(index)
                used.add(index)
                row['raw_det_index'] = index
                row['raw_track_id'] = int(row['track_id']) if int(row['track_id']) >= 0 else None
                if row.get('confidence') is None and row.get('source') in ('manual_edit','manual_interp'):
                    row['confidence'] = 100.0
            elif int(row.get('raw_det_index') if row.get('raw_det_index') is not None else -1) < 0 and row.get('review_edit_op') in ('add','interpolate'):
                from uuid import uuid4
                if not row.get('_manual_added_key') or row['_manual_added_key'] in manual_keys:
                    row['_manual_added_key'] = uuid4().hex
                manual_keys.add(row['_manual_added_key'])
            result.append(row)
        return result

    def replace(self, token, frames, label, *, record=True):
        raw = token is None
        before = {int(f): [] for f in frames}
        if not before:
            return token,set()
        for row in self.source.bulk_rows(min(before),max(before),token):
            if row['frame'] in before:
                before[row['frame']].append(row)
        # Never recycle a deleted observation ordinal: completed results still
        # refer to it. Retain a per-frame high-water mark across undo and restart.
        watermarks = {}
        if raw:
            with closing(sqlite3.connect(self.source.lab.inference.raw_cache)) as lookup:
                if lookup.execute("SELECT 1 FROM sqlite_master WHERE name='raw_edit_ordinals'").fetchone():
                    watermarks = dict(lookup.execute('SELECT frame,next_index FROM raw_edit_ordinals'))
        after = {int(f): self.normalize(rows, raw, max(watermarks.get(int(f),0),
                 max([int(r.get('raw_det_index',-1)) for r in before[int(f)]] + [-1])+1))
                 for f, rows in frames.items()}
        # Ignore presentation fields when deciding whether a frame actually changed.
        def content(rows):
            fields = ('frame','track_id','raw_det_index','class','confidence','x','y','w','h','detected','source','origin_result','origin_uid')
            return dumps([{k:r.get(k) for k in fields} for r in rows])
        changed = {f for f in after if content(before[f]) != content(after[f])}
        if not changed:
            return token, set()
        before, after = ({f: mapping[f] for f in changed} for mapping in (before, after))
        if raw:
            metadata = read_metadata(self.source.lab.inference.raw_cache)
            if metadata.get('state') in ('running', 'paused'):
                raise ValueError('Stop inference before editing its Raw cache.')
        elif record:
            token = self.writable_result(token)
        path = token or self.source.lab.inference.raw_cache
        db = sqlite3.connect(path, timeout=10)
        try:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS preview_edit_history(id INTEGER PRIMARY KEY, time REAL, label TEXT, before_json TEXT, after_json TEXT)')
                db.execute('INSERT INTO preview_edit_history(time,label,before_json,after_json) VALUES (?,?,?,?)',
                           (time.time(), label, dumps(before), dumps(after)))
                if raw:
                    names = metadata.get('class_names', {})
                    names = names if isinstance(names, dict) else dict(enumerate(names))
                    classes = {str(v): int(k) for k,v in names.items()}
                    db.execute('CREATE TABLE IF NOT EXISTS raw_edit_attributes(frame INTEGER,det_index INTEGER,data TEXT,PRIMARY KEY(frame,det_index))')
                    db.execute('CREATE TABLE IF NOT EXISTS raw_edit_ordinals(frame INTEGER PRIMARY KEY,next_index INTEGER)')
                    for frame, rows in after.items():
                        if not db.execute('SELECT 1 FROM frames WHERE frame=?', (frame,)).fetchone():
                            raise ValueError(f'Frame {frame} is outside the committed Raw cache.')
                        db.execute('DELETE FROM raw_detections WHERE frame=?', (frame,))
                        watermark = max(watermarks.get(frame,0), max([int(r.get('raw_det_index',-1)) for r in before[frame]+rows]+[-1])+1)
                        db.execute('INSERT OR REPLACE INTO raw_edit_ordinals VALUES (?,?)',(frame,watermark))
                        db.execute('DELETE FROM raw_edit_attributes WHERE frame=?', (frame,))
                        for r in rows:
                            cls = classes.get(str(r['class']))
                            if cls is None:
                                raise ValueError(f"Class {r['class']} has no upstream model class ID.")
                            db.execute('INSERT INTO raw_detections VALUES (?,?,?,?,?,?,?,?,?)', (frame, r['raw_det_index'],
                                r['raw_track_id'], cls, float(r.get('confidence') or 0)/100,
                                *(float(r[k]) for k in ('x','y','w','h'))))
                            db.execute('INSERT INTO raw_edit_attributes VALUES (?,?,?)', (frame, r['raw_det_index'],
                                dumps({k:r[k] for k in ('detected','source','origin_result','origin_uid','pose_json') if k in r})))
                        db.execute('UPDATE frames SET detection_count=?,has_track_ids=? WHERE frame=?',
                                   (len(rows), int(bool(rows) and all(r['raw_track_id'] is not None for r in rows)), frame))
                    table = metadata_table(db)
                    values = {'edit_revision': int(metadata.get('edit_revision',0))+1,
                              'detection_count': db.execute('SELECT COUNT(*) FROM raw_detections').fetchone()[0]}
                    db.executemany(f'INSERT OR REPLACE INTO {table} VALUES (?,?)', [(k,dumps(v)) for k,v in values.items()])
                else:
                    for frame, rows in after.items():
                        db.execute('DELETE FROM preview_rows WHERE frame=?', (frame,))
                        for index, r in enumerate(rows):
                            db.execute('INSERT INTO preview_rows VALUES (?,?,?,?)',
                                       (frame,int(r['track_id']),index,dumps(r)))
        finally:
            db.close()
        if raw:
            for f in changed:
                if any(a <= f <= b for a,b,_ in self.source.parts):
                    self.baseline.setdefault(f,content(before[f]))
                    if content(after[f]) == self.baseline[f]:
                        self.dirty_frames.discard(f)
                    else:
                        self.dirty_frames.add(f)
        if record:
            self.undo_stack.append((token,before,after,label))
            self.redo_stack.clear()
        self.source.invalidate()
        return token, changed

    def undo(self, redo=False):
        stack = self.redo_stack if redo else self.undo_stack
        if not stack:
            return False
        token,before,after,label = stack[-1]
        self.replace(token, after if redo else before, ('Redo ' if redo else 'Undo ') + label, record=False)
        stack.pop()
        (self.undo_stack if redo else self.redo_stack).append((token,before,after,label))
        return True
