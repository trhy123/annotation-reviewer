"""Read-only, partitioned preview data; IDs are scoped to their source/run."""
import json
import sqlite3
from collections import OrderedDict
from pathlib import Path


class PreviewSource:
    def __init__(self, lab):
        self.lab = lab
        self.parts = []
        self.readers = {}
        self.revision = 0
        self._summary = {}
        self._tracks = {}
        self._frames = OrderedDict()
        from detection.preview_edits import PreviewEdits
        self.edits = PreviewEdits(self)

    def invalidate(self):
        self.revision += 1
        self._summary.clear()
        self._tracks.clear()
        self._frames.clear()

    def install(self, reader):
        start, end = int(reader.result['start']), int(reader.result['end'])
        token = str(reader.path)
        parts = []
        for a, b, old in self.parts:
            if b < start or a > end:
                parts.append((a, b, old))
            else:
                if a < start:
                    parts.append((a, start-1, old))
                if b > end:
                    parts.append((end+1, b, old))
        parts.append((start, end, token))
        self.parts = []
        for a, b, owner in sorted(parts):
            if self.parts and self.parts[-1][2] == owner and self.parts[-1][1]+1 == a:
                self.parts[-1] = (self.parts[-1][0], b, owner)
            else:
                self.parts.append((a, b, owner))
        self.readers[token] = reader
        self.revision += 1
        self._summary.clear()
        self._tracks.clear()
        self._frames.clear()

    def segments(self):
        lab = self.lab
        if lab.view == 'Off':
            return []
        if lab.view == 'Raw':
            return [(1, lab.last, None)]
        if lab.view not in ('Mixed', 'Changes'):
            reader = lab.selected_reader()
            if reader is None:
                return []
            self.readers[str(reader.path)] = reader
            return [(reader.result['start'], reader.result['end'], str(reader.path))]
        parts, cursor = [], 1
        for a, b, token in self.parts:
            if cursor < a:
                parts.append((cursor, a-1, None))
            parts.append((a, b, token))
            cursor = b+1
        if cursor <= lab.last:
            parts.append((cursor, lab.last, None))
        return parts

    def signature(self):
        return (str(self.lab.detection.raw_cache), self.revision, self.lab.view, tuple(self.segments()))

    def segment(self, frame):
        return next((part for part in self.segments() if part[0] <= frame <= part[1]), None)

    def decorate(self, row, token):
        row = dict(row)
        track = row['track_id']
        raw = token is None
        owner = str(self.lab.detection.raw_cache) if raw else token
        identity = ('raw' if raw else 'post', owner, int(track))
        if raw and row.get('raw_track_id') is None:
            identity = ('untracked', owner, int(row['frame']), int(row['raw_det_index']))
        row['_preview_key'] = identity
        row['Source'] = 'Raw' if raw else 'Postprocess'
        result = self.readers[token].result if token else {}
        row['Run'] = str(result.get('request_id', ''))
        row['_preview_config'] = result.get('config_hash', '')
        row['_preview_mode'] = result.get('mode', '')
        row['_review_uid'] = repr((identity, int(row['frame']), row.get('_lab_det_index', row.get('raw_det_index'))))
        return row

    def rows(self, frame):
        key = (self.signature(), int(frame))
        if key in self._frames:
            self._frames.move_to_end(key)
            return [dict(row) for row in self._frames[key]]
        part = self.segment(frame)
        if part is None:
            return []
        token = part[2]
        if token is None:
            from detection.raw_detection_cache import preview_frame
            rows = preview_frame(self.lab.detection.raw_cache, frame)
        else:
            rows = self.readers[token].rows(frame)
        rows = [self.decorate(row, token) for row in rows]
        if self.lab.view == 'Changes' and token is not None:
            from detection.raw_detection_cache import preview_frame
            rows = self.compare(rows, [self.decorate(r,None) for r in preview_frame(self.lab.detection.raw_cache,frame)])
        self._frames[key] = rows
        if len(self._frames) > 32:
            self._frames.popitem(last=False)
        return [dict(row) for row in rows]

    @staticmethod
    def compare(processed, raw):
        originals = {int(r['raw_det_index']): r for r in raw}
        used = set()
        result = []
        for row in processed:
            row = dict(row)
            index = int(row.get('raw_det_index',-1))
            original = originals.get(index) if row.get('detected',1) else None
            if original is not None:
                used.add(index)
                same = str(row.get('class')) == str(original.get('class')) and all(
                    abs(float(row[k])-float(original[k])) <= 1e-4 for k in ('x','y','w','h'))
                if same:
                    row['_preview_dim'] = True
            result.append(row)
        for index,row in originals.items():
            if index not in used:
                result.append(dict(row,_preview_discarded=True,_raw_id_label=True))
        return result

    def bulk_rows(self, start, end, token):
        if token is None:
            rows = []
            for f,det,tid,cls,conf,x,y,w,h in self.query(None,
                    'SELECT frame,det_index,raw_track_id,class_id,confidence,x,y,w,h FROM raw_detections WHERE frame BETWEEN ? AND ? ORDER BY frame,det_index',(start,end)):
                rows.append(self.decorate(dict(frame=f,track_id=tid if tid is not None else -(det+1),raw_track_id=tid,
                    raw_det_index=det,**{'class':self.class_name(cls)},confidence=conf*100,x=x,y=y,w=w,h=h,detected=1,source='raw'),None))
            if self.query(None,"SELECT 1 FROM sqlite_master WHERE name='raw_edit_attributes'"):
                attrs = {(f,d):json.loads(data) for f,d,data in self.query(None,
                    'SELECT frame,det_index,data FROM raw_edit_attributes WHERE frame BETWEEN ? AND ?',(start,end))}
                for r in rows:
                    r.update(attrs.get((r['frame'],r['raw_det_index']),{}))
            return rows
        rows = []
        for f,tid,det,data in self.query(token,'SELECT frame,track_id,det_index,data FROM preview_rows WHERE frame BETWEEN ? AND ? ORDER BY frame,track_id,det_index',(start,end)):
            row = json.loads(data)
            row.update(frame=f,track_id=tid,_lab_det_index=det,raw_det_index=row.get('raw_det_index',det))
            rows.append(self.decorate(row,token))
        return rows

    def all_rows(self, *, decorations=True):
        from collections import defaultdict
        result = []
        for a,b,token in self.segments():
            rows = self.bulk_rows(a,b,token)
            if decorations and self.lab.view == 'Changes' and token is not None:
                processed, raw = defaultdict(list),defaultdict(list)
                for r in rows:
                    processed[r['frame']].append(r)
                for r in self.bulk_rows(a,b,None):
                    raw[r['frame']].append(r)
                rows = [r for f in range(a,b+1) for r in self.compare(processed[f],raw[f])]
            result.extend(rows)
        return result

    def class_name(self, cls):
        names = self.lab.metadata.get('class_names', {})
        return names.get(str(cls), names.get(cls, str(cls))) if isinstance(names, dict) else names[cls] if 0 <= cls < len(names) else str(cls)

    def query(self, token, sql, args=()):
        path = Path(token or self.lab.detection.raw_cache).resolve()
        db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def summaries(self):
        signature = self.signature()
        if signature in self._summary:
            return self._summary[signature]
        grouped = {}
        if self.lab.view == 'Changes':
            for r in self.all_rows():
                if r['_preview_key'][0] == 'untracked':
                    continue
                item = grouped.setdefault(r['_preview_key'],dict(key=r['_preview_key'],track=r['track_id'],classes=set(),
                    start=r['frame'],end=r['frame'],count=0,Source=r['Source'],Run=r['Run']))
                item['classes'].add(r['class'])
                item['start'],item['end'] = min(item['start'],r['frame']),max(item['end'],r['frame'])
                item['count'] += 1
                for axis in ('x', 'y'):
                    value = r.get(axis)
                    if value is not None:
                        item[axis+'_min'] = min(item.get(axis+'_min', value), value)
                        item[axis+'_max'] = max(item.get(axis+'_max', value), value)
            self._summary = {signature:list(grouped.values())}
            return self._summary[signature]
        for start, end, token in self.segments():
            raw = token is None
            sql = ('SELECT raw_track_id,class_id,MIN(frame),MAX(frame),COUNT(DISTINCT frame),MIN(x),MAX(x),MIN(y),MAX(y) FROM raw_detections WHERE frame BETWEEN ? AND ? AND raw_track_id IS NOT NULL GROUP BY raw_track_id,class_id' if raw else
                   "SELECT track_id,json_extract(data,'$.class'),MIN(frame),MAX(frame),COUNT(DISTINCT frame),MIN(json_extract(data,'$.x')),MAX(json_extract(data,'$.x')),MIN(json_extract(data,'$.y')),MAX(json_extract(data,'$.y')) FROM preview_rows WHERE frame BETWEEN ? AND ? GROUP BY track_id,json_extract(data,'$.class')")
            for track, cls, a, b, count, x_min, x_max, y_min, y_max in self.query(token, sql, (start, end)):
                key = ('raw' if raw else 'post', str(self.lab.detection.raw_cache) if raw else token, int(track))
                item = grouped.setdefault(key, dict(key=key, track=int(track), classes=set(), start=a, end=b, count=0,
                    Source='Raw' if raw else 'Postprocess', Run='' if raw else str(self.readers[token].result.get('request_id', ''))))
                item['classes'].add(str(self.class_name(cls) if raw else cls))
                item['start'], item['end'] = min(a, item['start']), max(b, item['end'])
                item['count'] += count
                for field, value in zip(('x_min', 'x_max', 'y_min', 'y_max'), (x_min, x_max, y_min, y_max)):
                    previous = item.get(field)
                    if value is not None:
                        item[field] = value if previous is None else (min(previous, value) if field.endswith('_min') else max(previous, value))
        self._summary = {signature: list(grouped.values())}
        return self._summary[signature]

    def track_rows(self, identity):
        if identity is None:
            return []
        identity = tuple(identity)
        cache_key = (self.signature(), identity)
        if cache_key in self._tracks:
            return self._tracks[cache_key]
        if self.lab.view == 'Changes':
            rows = [r for r in self.all_rows() if r['_preview_key'] == identity]
            self._tracks = {cache_key:rows}
            return rows
        if identity[0] == 'untracked':
            return [r for r in self.rows(identity[2]) if r['_preview_key'] == identity]
        raw = identity[0] == 'raw'
        token = None if raw else identity[1]
        track = identity[2]
        rows = []
        for start, end, owner in self.segments():
            if owner != token:
                continue
            if raw:
                for f, det, cls, conf, x, y, w, h in self.query(None,
                        'SELECT frame,det_index,class_id,confidence,x,y,w,h FROM raw_detections WHERE raw_track_id=? AND frame BETWEEN ? AND ? ORDER BY frame', (track, start, end)):
                    rows.append(self.decorate(dict(frame=f, track_id=track, raw_track_id=track, raw_det_index=det,
                        **{'class': self.class_name(cls)}, confidence=conf*100, x=x, y=y, w=w, h=h, detected=1, source='raw'), None))
            else:
                for f, det, data in self.query(token, 'SELECT frame,det_index,data FROM preview_rows WHERE track_id=? AND frame BETWEEN ? AND ? ORDER BY frame', (track, start, end)):
                    row = json.loads(data)
                    row.update(frame=f, track_id=track, _lab_det_index=det, raw_det_index=row.get('raw_det_index', det))
                    rows.append(self.decorate(row, token))
        rows.sort(key=lambda r: r['frame'])
        if raw and rows and self.query(None,"SELECT 1 FROM sqlite_master WHERE name='raw_edit_attributes'"):
            attrs = {(f,d):json.loads(data) for f,d,data in self.query(None,
                'SELECT frame,det_index,data FROM raw_edit_attributes WHERE frame BETWEEN ? AND ?',
                (rows[0]['frame'],rows[-1]['frame']))}
            for r in rows:
                r.update(attrs.get((r['frame'],r['raw_det_index']),{}))
        self._tracks = {cache_key: rows}
        return rows
