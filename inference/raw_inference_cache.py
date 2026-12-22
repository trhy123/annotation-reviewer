"""Transactional upstream detections, standalone or inside an annotation project.

Frames (including empty frames) and their ordered detections commit together.
Only committed frames are visible to a concurrent replay reader. A hard kill can
lose the current batch, never leave half of a committed frame.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import time

SCHEMA_VERSION = 1


def metadata_table(connection):
    return 'raw_metadata' if connection.execute(
        "SELECT name FROM sqlite_master WHERE name='raw_metadata'").fetchone() else 'metadata'


def create_attributes(connection):
    connection.execute('CREATE TABLE IF NOT EXISTS raw_edit_attributes(frame INTEGER,det_index INTEGER,data TEXT,PRIMARY KEY(frame,det_index))')


def create_raw_tables(connection, table='raw_metadata'):
    for sql in (
        f'CREATE TABLE IF NOT EXISTS {table}(key TEXT PRIMARY KEY, value TEXT NOT NULL)',
        'CREATE TABLE IF NOT EXISTS frames(frame INTEGER PRIMARY KEY, has_track_ids INTEGER NOT NULL, detection_count INTEGER NOT NULL)',
        'CREATE TABLE IF NOT EXISTS raw_detections(frame INTEGER NOT NULL, det_index INTEGER NOT NULL, raw_track_id INTEGER, class_id INTEGER NOT NULL, confidence REAL NOT NULL, x REAL NOT NULL, y REAL NOT NULL, w REAL NOT NULL, h REAL NOT NULL, PRIMARY KEY(frame,det_index), FOREIGN KEY(frame) REFERENCES frames(frame))',
    ):
        connection.execute(sql)


def _connect_read(path):
    path = Path(path).resolve()
    # Finished, checkpointed caches never acquire a writer again (creation is
    # exclusive). Immutable reads avoid creating WAL/SHM files beside inputs on
    # read-only drives. Never ignore an existing WAL or a live/paused writer.
    connection = None
    if not Path(str(path) + '-wal').exists():
        probe = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=10)
        try:
            table = metadata_table(probe)
            row = probe.execute(f"SELECT value FROM {table} WHERE key='state'").fetchone()
            terminal = row and json.loads(row[0]) in ('complete', 'incomplete', 'interrupted', 'stopped')
            # Projects remain editable after inference; only exclusive raw-only
            # legacy caches are immutable.
            if table == 'metadata' and terminal and not Path(str(path) + '-wal').exists():
                connection = probe
        except sqlite3.DatabaseError:
            pass
        finally:
            if connection is None:
                probe.close()
    if connection is None:
        from core.annotation_store import read_connection
        connection = read_connection(path, timeout=10)
    try:
        if connection.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise ValueError("Not a supported upstream raw inference cache (CSV cannot be replayed).")
        if not connection.execute("SELECT name FROM sqlite_master WHERE name='raw_detections'").fetchone():
            raise ValueError('This annotation database contains no upstream raw detections.')
    except Exception:
        connection.close()
        raise
    return connection


def _metadata(connection):
    return {key: json.loads(value) for key, value in connection.execute(f'SELECT key,value FROM {metadata_table(connection)}')}


def read_metadata(path):
    connection = _connect_read(path)
    try:
        return _metadata(connection)
    finally:
        connection.close()


def _replay_metadata(connection, raw):
    if metadata_table(connection) != 'raw_metadata':
        return raw
    rows = connection.execute("SELECT key,value FROM metadata WHERE key IN ('pose_profiles','inference_roi')")
    return dict(raw, **{key: json.loads(value) for key, value in rows if value != 'null'})


def read_replay_metadata(path):
    """Read original model settings and current project overrides from the same snapshot."""
    connection = _connect_read(path)
    try:
        connection.execute('BEGIN')
        raw = _metadata(connection)
        return raw, _replay_metadata(connection, raw)
    finally:
        connection.close()


def preview_frame(path, frame):
    """Read one committed frame without loading the complete cache or running YOLO."""
    connection = _connect_read(path)
    try:
        names = _metadata(connection).get("class_names", {})
        rows = connection.execute(
            "SELECT det_index,raw_track_id,class_id,confidence,x,y,w,h "
            "FROM raw_detections WHERE frame=? ORDER BY det_index", (int(frame),)).fetchall()
        result = []
        for index, track_id, cls, confidence, x, y, w, h in rows:
            name = (names.get(str(cls), names.get(cls, str(cls))) if isinstance(names, dict)
                    else names[cls] if 0 <= cls < len(names) else str(cls))
            result.append({"frame": int(frame), "track_id": track_id if track_id is not None else -(index + 1),
                           "raw_track_id": track_id, "class": name, "confidence": confidence * 100,
                           "x": x, "y": y, "w": w, "h": h,
                           "x1": x - w / 2, "y1": y - h / 2, "x2": x + w / 2, "y2": y + h / 2,
                           "detected": 1, "source": "raw", "raw_det_index": int(index),
                           "_review_uid": f"raw:{frame}:{index}"})
        if connection.execute("SELECT 1 FROM sqlite_master WHERE name='raw_edit_attributes'").fetchone():
            attrs = {i: json.loads(data) for i,data in connection.execute(
                'SELECT det_index,data FROM raw_edit_attributes WHERE frame=?', (int(frame),))}
            for row in result:
                row.update(attrs.get(row['raw_det_index'], {}))
        return result
    finally:
        connection.close()


class RawCacheWriter:
    def __init__(self, path, metadata=None, commit_frames=32, *, connection=None):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.owns_connection = connection is None
        self.metadata_table = 'metadata' if self.owns_connection else 'raw_metadata'
        if self.owns_connection:
            descriptor = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
            connection = sqlite3.connect(str(self.path), timeout=10)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
        self.connection = connection
        if connection.execute("SELECT name FROM sqlite_master WHERE name='raw_detections'").fetchone():
            raise ValueError('Refusing to overwrite upstream raw detections.')
        create_raw_tables(connection, self.metadata_table)
        self.connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self.commit_frames = max(1, int(commit_frames))
        self.pending_frames = 0
        self.last_commit = time.monotonic()
        self.metadata = dict(metadata or {})
        self.metadata.update(schema_version=SCHEMA_VERSION, state="running", complete=False,
                             first_frame=0, last_frame=0, frame_count=0, detection_count=0,
                             coordinate_format="xywh_center_pixels", confidence_scale="0..1",
                             cache_boundary="upstream model.track/predict before custom_nms",
                             created_at=time.time())
        self.flush()

    def update_metadata(self, values):
        self.metadata.update(values)

    def add_frame(self, frame_id, payload):
        frame_id = int(frame_id)
        if frame_id <= int(self.metadata["last_frame"]):
            raise ValueError("Raw cache frames must be appended in increasing order.")
        boxes = payload["xywh"]
        ids = payload.get("id")
        classes, confidence = payload["cls"], payload["conf"]
        count = len(boxes)
        if len(classes) != count or len(confidence) != count or (ids is not None and len(ids) != count):
            raise ValueError("Inconsistent upstream detection arrays.")
        poses = payload.get('pose_json')
        if poses is not None and len(poses) != count:
            raise ValueError('Inconsistent raw keypoints.')
        records = [(frame_id, i, None if ids is None else int(ids[i]), int(classes[i]),
                    float(confidence[i]), *(float(v) for v in box)) for i, box in enumerate(boxes)]
        with_frame = self.connection
        with_frame.execute("INSERT INTO frames VALUES (?,?,?)", (frame_id, int(ids is not None), count))
        with_frame.executemany("INSERT INTO raw_detections VALUES (?,?,?,?,?,?,?,?,?)", records)
        if poses is not None:
            if not self.metadata.get('pose_schema_version'):
                create_attributes(with_frame)
                self.metadata['pose_schema_version'] = 1
            with_frame.executemany('INSERT INTO raw_edit_attributes VALUES (?,?,?)',
                [(frame_id,i,json.dumps({'pose_json':data},ensure_ascii=False)) for i,data in enumerate(poses) if data])
        if not self.metadata["first_frame"]:
            self.metadata["first_frame"] = frame_id
        self.metadata["last_frame"] = frame_id
        self.metadata["frame_count"] += 1
        self.metadata["detection_count"] += count
        self.pending_frames += 1
        if self.pending_frames >= self.commit_frames or time.monotonic() - self.last_commit >= 1.0:
            self.flush()

    def flush(self, state=None):
        if self.connection is None:
            return
        if state is not None:
            self.metadata["state"] = state
            self.metadata["complete"] = state == "complete"
        self.metadata["updated_at"] = time.time()
        self.connection.executemany(f"INSERT OR REPLACE INTO {self.metadata_table} VALUES (?,?)",
                                    [(k, json.dumps(v, ensure_ascii=False, allow_nan=False))
                                     for k, v in self.metadata.items()])
        self.connection.commit()
        self.pending_frames = 0
        self.last_commit = time.monotonic()

    def finish(self, state="complete"):
        if state == "complete":
            total = int(self.metadata.get("total_frames", 0))
            contiguous = self.metadata["first_frame"] == 1 and self.metadata["frame_count"] == self.metadata["last_frame"]
            if not contiguous or (total > 0 and self.metadata["last_frame"] < total):
                state = "incomplete"
        self.flush(state)

    def close(self):
        if self.connection is not None:
            if self.metadata["state"] in ("running", "paused"):
                self.flush("interrupted")
            else:
                self.flush()
            if self.owns_connection:
                self.connection.close()
            self.connection = None


class RawCacheReader:
    """One stable read snapshot, also safe while an inference writer is paused."""
    def __init__(self, path):
        self.connection = _connect_read(path)
        self.connection.execute("BEGIN")
        self.metadata = _metadata(self.connection)
        self.replay_metadata = _replay_metadata(self.connection, self.metadata)
        self.has_attributes = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='raw_edit_attributes'").fetchone()
        if int(self.metadata.get("first_frame", 0)) != 1:
            self.close()
            raise ValueError("Replay requires a committed cache starting at frame 1.")

    def frames(self, end_frame=0):
        end = int(self.metadata["last_frame"])
        if int(end_frame) > 0:
            end = min(end, int(end_frame))
        expected = 1
        for frame, has_ids, count in self.connection.execute(
                "SELECT frame,has_track_ids,detection_count FROM frames WHERE frame<=? ORDER BY frame", (end,)):
            if frame != expected:
                raise ValueError(f"Raw cache is missing frame {expected}; cannot replay through a hole.")
            rows = self.connection.execute(
                "SELECT raw_track_id,class_id,confidence,x,y,w,h,det_index FROM raw_detections WHERE frame=? ORDER BY det_index",
                (frame,)).fetchall()
            if len(rows) != count:
                raise ValueError(f"Raw cache detection count mismatch at frame {frame}.")
            payload = {"id": [r[0] for r in rows] if has_ids else None,
                          "cls": [r[1] for r in rows], "conf": [r[2] for r in rows],
                       "xywh": [list(r[3:7]) for r in rows]}
            if [r[7] for r in rows] != list(range(len(rows))):
                payload['det_index'] = [r[7] for r in rows]
            if self.has_attributes:
                attrs = {i: json.loads(s).get('pose_json') for i,s in self.connection.execute(
                    'SELECT det_index,data FROM raw_edit_attributes WHERE frame=?',(frame,))}
                if any(attrs.values()):
                    payload['pose_json'] = [attrs.get(r[7]) for r in rows]
            yield frame, payload
            expected += 1
        if expected != end + 1:
            raise ValueError("Raw cache ends before its recorded last frame.")

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None
