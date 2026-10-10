"""Single-file annotation projects with raw input, working rows and edit records."""
from __future__ import annotations
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import time
import uuid
import numpy as np
import pandas as pd

APPLICATION_ID = 0x41524755
SCHEMA_VERSION = 1
SQLITE_SUFFIXES = {'.sqlite', '.sqlite3', '.db'}
COMPACT_COLUMNS = {'info_video', 'info_points', 'info_events', 'scale_calibration',
                   'camera_anchor_keyframes', 'annotation_reviewer_metadata',
                   'manual_binding_ignored_ranges', 'manual_binding_manual_only_ranges'}
STORAGE_METADATA = {'columns', 'json_columns', 'json_value_columns', 'save_revision'}


def json_value(value):
    if isinstance(value, dict): return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)): return [json_value(v) for v in value]
    if isinstance(value, np.generic): value = value.item()
    if value is None or value is pd.NA or value is pd.NaT: return None
    if isinstance(value, float) and not math.isfinite(value): return None
    return value


def packed(value):
    return json.dumps(json_value(value), ensure_ascii=False, separators=(',', ':'), allow_nan=False, default=str)


def scalar(value, *, json_encoded=False):
    if isinstance(value, np.generic): value = value.item()
    if value is None or value is pd.NA or value is pd.NaT: return None
    if isinstance(value, float):
        if not math.isfinite(value): return None
    if json_encoded: return packed(value)
    if isinstance(value, float):
        if value.is_integer(): return int(value)
    if isinstance(value, bool): return int(value)
    if isinstance(value, (dict, list, tuple)): return packed(value)
    return value


def quote(name):
    return '"' + str(name).replace('"', '""') + '"'


def legacy_json_cell(value):
    # Older mixed columns stored plain text alongside serialized objects.
    if isinstance(value, str):
        try: return json.loads(value)
        except ValueError: return value
    return value


@contextlib.contextmanager
def reader(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=30)
    try:
        db.execute('BEGIN')
        if db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
            raise ValueError('Not an Annotation Reviewer result database. Raw caches use Choose raw.')
        if db.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION:
            raise ValueError('Unsupported annotation database schema.')
        yield db
    finally:
        db.close()


def is_result_database(path):
    if Path(path).suffix.lower() not in SQLITE_SUFFIXES or not Path(path).is_file(): return False
    try:
        with reader(path): return True
    except (ValueError, sqlite3.Error): return False


def metadata(path):
    with reader(path) as db:
        values = {key: json.loads(value) for key, value in db.execute('SELECT key,value FROM metadata')}
        if values.get('raw_storage') == 'embedded': values['raw_cache'] = str(Path(path).resolve())
        return values


def read_save_revision(path):
    with reader(path) as db:
        row = db.execute("SELECT value FROM metadata WHERE key='save_revision'").fetchone()
        return int(json.loads(row[0])) if row else 0


class SaveRevisionConflict(ValueError):
    """The project changed after the caller's last committed snapshot."""


def read_history(path):
    with reader(path) as db:
        return [json.loads(row[0]) for row in db.execute('SELECT entry_json FROM history ORDER BY position')]


def command_value(value):
    """JSON codec for command payloads; never execute or unpickle file content."""
    if isinstance(value, pd.DataFrame):
        return {'$type': 'dataframe', 'columns': command_value(list(value.columns)),
                'index': command_value(list(value.index)), 'data': command_value(value.values.tolist()),
                'dtypes': [str(t) for t in value.dtypes]}
    if isinstance(value, pd.Series):
        return {'$type': 'series', 'name': command_value(value.name), 'index': command_value(list(value.index)),
                'data': command_value(value.tolist()), 'dtype': str(value.dtype)}
    if isinstance(value, np.ndarray):
        return {'$type': 'array', 'dtype': str(value.dtype), 'data': command_value(value.tolist())}
    if isinstance(value, np.generic): return command_value(value.item())
    if value is pd.NA: return {'$type': 'na'}
    if value is pd.NaT: return {'$type': 'nat'}
    if isinstance(value, float) and not math.isfinite(value): return {'$type': 'float', 'value': str(value)}
    if isinstance(value, Path): return {'$type': 'path', 'value': str(value)}
    if isinstance(value, dict):
        if all(isinstance(k, str) for k in value) and '$type' not in value:
            return {k: command_value(v) for k, v in value.items()}
        return {'$type': 'dict', 'items': [[command_value(k), command_value(v)] for k, v in value.items()]}
    if isinstance(value, (tuple, set, frozenset)):
        return {'$type': type(value).__name__, 'items': [command_value(v) for v in value]}
    if isinstance(value, list): return [command_value(v) for v in value]
    if value is None or isinstance(value, (str, bool, int, float)): return value
    raise TypeError(f'Unsupported command value: {type(value).__name__}')


def restore_command_value(value):
    if isinstance(value, list): return [restore_command_value(v) for v in value]
    if not isinstance(value, dict): return value
    kind = value.get('$type')
    if kind == 'na': return pd.NA
    if kind == 'nat': return pd.NaT
    if kind == 'float': return float(value['value'])
    if kind == 'path': return Path(value['value'])
    if kind in ('tuple', 'set', 'frozenset'):
        return {'tuple': tuple, 'set': set, 'frozenset': frozenset}[kind](restore_command_value(value['items']))
    if kind == 'dict': return {restore_command_value(k): restore_command_value(v) for k, v in value['items']}
    if kind == 'array': return np.asarray(restore_command_value(value['data']), dtype=value['dtype'])
    if kind == 'dataframe':
        data = pd.DataFrame(restore_command_value(value['data']), columns=restore_command_value(value['columns']),
                            index=restore_command_value(value['index']))
        return data.astype(dict(zip(data.columns, value['dtypes'])))
    if kind == 'series':
        return pd.Series(restore_command_value(value['data']), index=restore_command_value(value['index']),
                         name=restore_command_value(value['name']), dtype=value['dtype'])
    return {k: restore_command_value(v) for k, v in value.items()}


def read_commands(path):
    with reader(path) as db:
        if not db.execute("SELECT name FROM sqlite_master WHERE name='history_commands'").fetchone(): return []
        return [restore_command_value(json.loads(row[0])) for row in db.execute('SELECT command_json FROM history_commands ORDER BY position')]


def load_annotations(path):
    with reader(path) as db:
        meta = {k: json.loads(v) for k, v in db.execute('SELECT key,value FROM metadata')}
        cols = meta.get('columns', [])
        df = pd.read_sql_query('SELECT '+','.join(map(quote, cols))+' FROM reviewed_detections ORDER BY '+('frame,' if 'frame' in cols else '')+'_row_order', db)
        for col in meta.get('json_columns', []):
            if col in df:
                if col in meta.get('json_value_columns', []):
                    df[col] = df[col].map(lambda v: json.loads(v) if isinstance(v, str) else v)
                else:
                    df[col] = df[col].map(legacy_json_cell)
        for key in COMPACT_COLUMNS:
            if key in meta:
                df[key] = pd.Series('', index=df.index, dtype=object)
                if len(df): df.at[df.index[0], key] = packed(meta[key])
        events = [json.loads(v) for v, in db.execute('SELECT event_json FROM events ORDER BY position')]
        if 'info_events' not in meta:
            df['info_events'] = pd.Series('', index=df.index, dtype=object)
            if len(df): df.at[df.index[0], 'info_events'] = packed(events)
        source_id = meta.get('raw_source_id')
        if source_id:
            row = db.execute('SELECT source_json FROM raw_sources WHERE source_id=?', (source_id,)).fetchone()
            if row: meta['raw_metadata'] = json.loads(row[0])
        if meta.get('raw_storage') == 'embedded': meta['raw_cache'] = str(Path(path).resolve())
        df.attrs['annotation_metadata'] = meta
        return df, meta


class ResultStore:
    """Single writer; commits rows, metadata and audit records in one transaction."""
    def __init__(self, path, *, exclusive=False, source=None):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if exclusive:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
        existing = self.path.is_file() and self.path.stat().st_size > 0
        self.db = sqlite3.connect(str(self.path), timeout=30)
        if not existing and source and Path(source).resolve() != self.path and is_result_database(source):
            with reader(source) as original: original.backup(self.db)
            existing = True
        if existing:
            if self.db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
                self.db.close()
                raise ValueError('Refusing to overwrite a non-result database (including raw cache).')
            if self.db.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION:
                self.db.close()
                raise ValueError('Unsupported annotation database schema.')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS reviewed_detections(_review_uid TEXT PRIMARY KEY,
                _row_hash TEXT NOT NULL, _row_order INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS raw_sources(source_id TEXT PRIMARY KEY, path TEXT NOT NULL,
                absolute_path TEXT NOT NULL, source_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(position INTEGER PRIMARY KEY, event_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS history(position INTEGER PRIMARY KEY, entry_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS history_commands(position INTEGER PRIMARY KEY, command_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS save_transactions(transaction_id TEXT PRIMARY KEY,
                saved_at REAL NOT NULL, kind TEXT NOT NULL, added INTEGER, modified INTEGER, deleted INTEGER);
            CREATE TABLE IF NOT EXISTS manual_edits(edit_id INTEGER PRIMARY KEY,
                transaction_id TEXT NOT NULL, row_uid TEXT NOT NULL, operation TEXT NOT NULL,
                before_json TEXT, after_json TEXT);
            CREATE INDEX IF NOT EXISTS reviewed_row_order ON reviewed_detections(_row_order);
        ''')
        self.db.execute(f'PRAGMA application_id={APPLICATION_ID}')
        self.db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
        self.db.commit()

    def set_metadata(self, values):
        self.db.executemany('INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value<>excluded.value',
                            [(str(k), packed(v)) for k, v in values.items()])

    def raw_source(self, path, source_metadata=None):
        path = Path(path).resolve()
        from detection.raw_detection_cache import create_raw_tables, _connect_read, _metadata
        if path != self.path:
            if not self.db.execute("SELECT name FROM sqlite_master WHERE name='raw_detections'").fetchone():
                with contextlib.closing(_connect_read(path)) as source:
                    source.execute('BEGIN')
                    values = _metadata(source)
                    create_raw_tables(self.db)
                    for table in ('frames', 'raw_detections'):
                        cursor = source.execute(f'SELECT * FROM {table}')
                        insert = f'INSERT INTO {table} VALUES (' + ','.join('?' for _ in cursor.description) + ')'
                        while batch := cursor.fetchmany(2000): self.db.executemany(insert, batch)
                    self.db.executemany('INSERT INTO raw_metadata VALUES (?,?)', [(k, packed(v)) for k, v in values.items()])
            else:
                values = {k: json.loads(v) for k, v in self.db.execute('SELECT key,value FROM raw_metadata')}
                if source_metadata and values.get('created_at') != source_metadata.get('created_at'):
                    raise ValueError('Refusing to replace the raw input of an existing annotation project.')
        else:
            values = {k: json.loads(v) for k, v in self.db.execute('SELECT key,value FROM raw_metadata')}
        source_id = hashlib.sha256(packed([values.get('video_fingerprint'), values.get('provenance'), values.get('created_at')]).encode()).hexdigest()
        source_path = str(path)
        self.db.execute('INSERT INTO raw_sources VALUES (?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET path=excluded.path, absolute_path=excluded.absolute_path, source_json=excluded.source_json WHERE path<>excluded.path OR absolute_path<>excluded.absolute_path OR source_json<>excluded.source_json',
                        (source_id, source_path, str(path), packed(values)))
        self.set_metadata({'raw_source_id': source_id, 'raw_cache': None, 'raw_storage': 'embedded'})

    @property
    def revision(self):
        row = self.db.execute("SELECT value FROM metadata WHERE key='save_revision'").fetchone()
        return int(json.loads(row[0])) if row else 0

    def _check_revision(self, expected_revision):
        current = self.revision
        if expected_revision is not None and int(expected_revision) != current:
            raise SaveRevisionConflict(f'Annotation project changed since it was loaded (expected revision {expected_revision}, found {current}). Reopen it before saving.')
        return current

    def _prepare(self, frame, *, sparse=False):
        data = frame.copy(deep=False)
        meta = {}
        for col in COMPACT_COLUMNS & set(data.columns):
            for v in data[col].dropna():
                if isinstance(v, (dict, list)):
                    meta[col] = v;break
                if str(v).strip():
                    try: meta[col] = json.loads(str(v))
                    except ValueError: meta[col] = str(v)
                    break
        data = data.drop(columns=list(COMPACT_COLUMNS & set(data.columns)))
        if '_review_uid' not in data:
            if sparse and len(data): raise ValueError('Sparse result rows require review UIDs.')
            if 'frame' in data:
                occurrences = data.groupby('frame', sort=False).cumcount()
                uids = ['det:'+str(f)+':'+str(i) for f, i in zip(data['frame'], occurrences)]
            else: uids = ['row:'+str(i) for i in range(len(data))]
            data = data.assign(_review_uid=uids)
        uids = data['_review_uid'].fillna('').astype(str)
        if uids.eq('').any() or uids.duplicated().any(): raise ValueError('Result rows must have unique nonempty review UIDs.')
        data = data.assign(_review_uid=uids)
        columns = list(map(str, data.columns))
        folded = [column.casefold() for column in columns]
        if len(folded) != len(set(folded)) or {'_row_hash', '_row_order'} & set(folded):
            raise ValueError('SQLite result column names must be unique ignoring case and cannot use _row_hash or _row_order. Rename conflicting input columns first.')
        known = {r[1] for r in self.db.execute('PRAGMA table_info(reviewed_detections)')}
        for col in columns:
            if col not in known:
                integer_columns = {'frame', 'track_id', 'raw_track_id', 'raw_det_index', 'raw_frame', 'detected',
                                   'bee_count', 'hornet_count', 'is_first_frame', 'is_last_frame',
                                   'review_large_area', 'review_class_conflict', 'review_duplicate_conflict'}
                real_columns = {'confidence', 'x', 'y', 'w', 'h', 'x1', 'y1', 'x2', 'y2', 'area',
                                'x_cm', 'y_cm', 'camera_motion_dx', 'camera_motion_dy'}
                typ = 'INTEGER' if col in integer_columns or pd.api.types.is_integer_dtype(data[col]) else 'REAL' if col in real_columns or pd.api.types.is_numeric_dtype(data[col]) else ''
                self.db.execute('ALTER TABLE reviewed_detections ADD COLUMN '+quote(col)+' '+typ)
        previous = {key: json.loads(value) for key, value in self.db.execute(
            "SELECT key,value FROM metadata WHERE key IN ('columns','json_columns','json_value_columns')")}
        stored_columns = [col for col in previous.get('columns', []) if col not in COMPACT_COLUMNS] if sparse else []
        meta['columns'] = stored_columns + [col for col in columns if col not in stored_columns]
        old_json = set(previous.get('json_columns', []))
        encoded = set(previous.get('json_value_columns', []))
        meta['json_columns'] = [col for col in meta['columns'] if col in old_json or
                                (col in data and data[col].dtype == object and any(isinstance(v, (dict, list, tuple)) for v in data[col].dropna()))]
        # Once a column contains objects, encode every non-null cell, including
        # text such as "null" or "[4]". Convert earlier append batches once.
        new_encodings = set(meta['json_columns']) - encoded
        for col in new_encodings:
            updates = []
            for uid, value in self.db.execute('SELECT _review_uid,'+quote(col)+' FROM reviewed_detections'):
                if col in old_json: value = legacy_json_cell(value)
                updates.append((None if value is None else packed(value), uid))
            if updates:
                self.db.executemany('UPDATE reviewed_detections SET '+quote(col)+"=?,_row_hash='' WHERE _review_uid=?", updates)
        if sparse and new_encodings:
            # A one-time codec upgrade must not make unchanged rows appear as
            # manual edits during the next full Save As comparison.
            hash_columns = meta['columns']
            updates = []
            for values in self.db.execute('SELECT '+','.join(map(quote, hash_columns))+' FROM reviewed_detections'):
                row = dict(zip(hash_columns, values))
                digest = hashlib.sha256(packed(dict(sorted((col, scalar(value)) for col, value in row.items()))).encode()).hexdigest()
                updates.append((digest, row['_review_uid']))
                if len(updates) == 2000:
                    self.db.executemany('UPDATE reviewed_detections SET _row_hash=? WHERE _review_uid=?', updates);updates.clear()
            if updates: self.db.executemany('UPDATE reviewed_detections SET _row_hash=? WHERE _review_uid=?', updates)
        meta['json_value_columns'] = list(meta['json_columns'])
        return data, columns, meta

    def save(self, frame, *, metadata_values=None, history=None, commands=None, raw_cache=None,
             raw_metadata=None, kind='review', replace=True, audit=True, expected_revision=None):
        """Stage a snapshot, then write only changed persistent rows. Append is used for inference batches."""
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            revision = self._check_revision(expected_revision)
            data, cols, meta = self._prepare(frame)
            self.db.execute('DROP TABLE IF EXISTS temp.incoming')
            self.db.execute('CREATE TEMP TABLE incoming AS SELECT * FROM reviewed_detections WHERE 0')
            order_start = 0 if replace else self.db.execute('SELECT COALESCE(MAX(_row_order)+1,0) FROM reviewed_detections').fetchone()[0]
            insert_cols = cols + ['_row_hash', '_row_order']
            sql = 'INSERT INTO incoming ('+','.join(map(quote, insert_cols))+') VALUES ('+','.join('?' for _ in insert_cols)+')'
            batch = []
            for i, row in enumerate(data.itertuples(index=False, name=None)):
                row = tuple(scalar(v, json_encoded=col in meta['json_value_columns']) for col, v in zip(cols, row))
                digest = hashlib.sha256(packed(dict(sorted(zip(cols, row)))).encode()).hexdigest()
                batch.append(row + (digest, order_start+i))
                if len(batch) == 2000:
                    self.db.executemany(sql, batch);batch.clear();time.sleep(0.001)
            if batch: self.db.executemany(sql, batch)
            self.db.execute('CREATE UNIQUE INDEX temp.incoming_uid ON incoming(_review_uid)')
            added = self.db.execute('SELECT COUNT(*) FROM incoming i LEFT JOIN reviewed_detections r USING(_review_uid) WHERE r._review_uid IS NULL').fetchone()[0]
            modified = self.db.execute('SELECT COUNT(*) FROM incoming i JOIN reviewed_detections r USING(_review_uid) WHERE i._row_hash<>r._row_hash').fetchone()[0]
            deleted = self.db.execute('SELECT COUNT(*) FROM reviewed_detections r WHERE NOT EXISTS(SELECT 1 FROM incoming i WHERE i._review_uid=r._review_uid)').fetchone()[0] if replace else 0
            persistent_changes_before = self.db.total_changes
            transaction = uuid.uuid4().hex
            initial = self.db.execute('SELECT COUNT(*) FROM save_transactions').fetchone()[0] == 0
            if audit and not initial:
                select = ','.join('r.'+quote(c) for c in cols)
                for row in self.db.execute('SELECT '+select+' FROM reviewed_detections r LEFT JOIN incoming i USING(_review_uid) WHERE (i._review_uid IS NULL AND ?) OR i._row_hash<>r._row_hash', (int(replace),)):
                    before = dict(zip(cols, row));uid = before['_review_uid']
                    after = self.db.execute('SELECT '+','.join(map(quote, cols))+' FROM incoming WHERE _review_uid=?', (uid,)).fetchone()
                    self.db.execute('INSERT INTO manual_edits(transaction_id,row_uid,operation,before_json,after_json) VALUES (?,?,?,?,?)',
                                    (transaction, uid, 'update' if after else 'delete', packed(before), packed(dict(zip(cols, after))) if after else None))
                for row in self.db.execute('SELECT '+','.join('i.'+quote(c) for c in cols)+' FROM incoming i LEFT JOIN reviewed_detections r USING(_review_uid) WHERE r._review_uid IS NULL'):
                    after = dict(zip(cols, row))
                    self.db.execute('INSERT INTO manual_edits(transaction_id,row_uid,operation,after_json) VALUES (?,?,?,?)', (transaction, after['_review_uid'], 'insert', packed(after)))
            if replace: self.db.execute('DELETE FROM reviewed_detections WHERE NOT EXISTS(SELECT 1 FROM incoming i WHERE i._review_uid=reviewed_detections._review_uid)')
            updates = ','.join(quote(c)+'=excluded.'+quote(c) for c in insert_cols if c != '_review_uid')
            self.db.execute('INSERT INTO reviewed_detections ('+','.join(map(quote, insert_cols))+') SELECT '+','.join(map(quote, insert_cols))+' FROM incoming WHERE 1 ON CONFLICT(_review_uid) DO UPDATE SET '+updates+' WHERE reviewed_detections._row_hash<>excluded._row_hash')
            for col in ('frame', 'track_id'):
                if col in cols: self.db.execute('CREATE INDEX IF NOT EXISTS reviewed_'+col+' ON reviewed_detections('+quote(col)+')')
            meta.update({k: v for k, v in (metadata_values or {}).items() if k not in STORAGE_METADATA})
            self.set_metadata(meta)
            if raw_cache: self.raw_source(raw_cache, raw_metadata)
            if 'info_events' in meta:
                self._list_table('events', 'event_json', meta['info_events'])
            if history is not None: self._list_table('history', 'entry_json', history)
            if commands is not None: self._list_table('history_commands', 'command_json', [command_value(c) for c in commands])
            if self.db.total_changes > persistent_changes_before or initial:
                self.set_metadata({'save_revision': revision+1})
                self.db.execute('INSERT INTO save_transactions VALUES (?,?,?,?,?,?)', (transaction, time.time(), kind, added, modified, deleted))
            self.db.execute('DROP TABLE incoming')
        return dict(added=added, modified=modified, deleted=deleted)

    def save_delta(self, frame, *, deleted_uids=(), metadata_values=None, history=None, commands=None,
                   expected_revision=None, raw_cache=None, raw_metadata=None, kind='review'):
        """Commit only submitted UIDs; omitted rows and columns keep their values."""
        deleted_uids = list(dict.fromkeys(map(str, deleted_uids)))
        if any(not uid for uid in deleted_uids): raise ValueError('Deleted result rows require nonempty review UIDs.')
        counts = dict(added=0, modified=0, deleted=0)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            revision = self._check_revision(expected_revision)
            before_changes = self.db.total_changes
            data, input_columns, meta = self._prepare(frame, sparse=True)
            columns = meta['columns']
            source_counts = None
            if 'source_annotation_path' in columns:
                saved_counts = self.db.execute("SELECT value FROM metadata WHERE key='import_sources'").fetchone()
                source_counts = dict(json.loads(saved_counts[0])) if saved_counts else {
                    str(source): count for source, count in self.db.execute(
                        "SELECT source_annotation_path,COUNT(*) FROM reviewed_detections "
                        "WHERE source_annotation_path IS NOT NULL AND source_annotation_path<>'' GROUP BY source_annotation_path")
                }
            def update_source_counts(before, after):
                if source_counts is None: return
                old_source = str((before or {}).get('source_annotation_path') or '')
                new_source = str((after or {}).get('source_annotation_path') or '')
                if old_source == new_source: return
                for source, amount in ((old_source, -1), (new_source, 1)):
                    if source:
                        source_counts[source] = source_counts.get(source, 0) + amount
                        if source_counts[source] <= 0: source_counts.pop(source)
            if set(data['_review_uid']) & set(deleted_uids):
                raise ValueError('A result UID cannot be both updated and deleted.')
            transaction = uuid.uuid4().hex
            select = 'SELECT '+','.join(map(quote, columns))+' FROM reviewed_detections WHERE _review_uid=?'
            initial = not self.db.execute('SELECT 1 FROM save_transactions LIMIT 1').fetchone()
            next_order = None
            for values in data.itertuples(index=False, name=None):
                supplied = {col: scalar(value, json_encoded=col in meta['json_value_columns'])
                            for col, value in zip(input_columns, values)}
                uid = supplied['_review_uid']
                old_values = self.db.execute(select, (uid,)).fetchone()
                before = dict(zip(columns, old_values)) if old_values is not None else None
                after = dict(before) if before is not None else dict.fromkeys(columns)
                after.update(supplied)
                digest = hashlib.sha256(packed(dict(sorted((col, scalar(value)) for col, value in after.items()))).encode()).hexdigest()
                if before is not None:
                    previous_digest = hashlib.sha256(packed(dict(sorted((col, scalar(value)) for col, value in before.items()))).encode()).hexdigest()
                    if previous_digest == digest: continue
                    assignments = ','.join(quote(col)+'=?' for col in columns if col != '_review_uid')
                    self.db.execute('UPDATE reviewed_detections SET '+assignments+',_row_hash=? WHERE _review_uid=?',
                                    tuple(after[col] for col in columns if col != '_review_uid')+(digest, uid))
                    counts['modified'] += 1
                    operation = 'update'
                else:
                    if next_order is None:
                        next_order = self.db.execute('SELECT COALESCE(MAX(_row_order)+1,0) FROM reviewed_detections').fetchone()[0]
                    insert_columns = columns + ['_row_hash', '_row_order']
                    self.db.execute('INSERT INTO reviewed_detections ('+','.join(map(quote, insert_columns))+') VALUES ('+','.join('?' for _ in insert_columns)+')',
                                    tuple(after[col] for col in columns)+(digest, next_order))
                    next_order += 1
                    counts['added'] += 1
                    operation = 'insert'
                update_source_counts(before, after)
                if not initial:
                    self.db.execute('INSERT INTO manual_edits(transaction_id,row_uid,operation,before_json,after_json) VALUES (?,?,?,?,?)',
                                    (transaction, uid, operation, packed(before) if before is not None else None, packed(after)))
            for uid in deleted_uids:
                old_values = self.db.execute(select, (uid,)).fetchone()
                if old_values is None: continue
                self.db.execute('DELETE FROM reviewed_detections WHERE _review_uid=?', (uid,))
                counts['deleted'] += 1
                update_source_counts(dict(zip(columns, old_values)), None)
                if not initial:
                    self.db.execute('INSERT INTO manual_edits(transaction_id,row_uid,operation,before_json) VALUES (?,?,?,?)',
                                    (transaction, uid, 'delete', packed(dict(zip(columns, old_values)))))
            for col in ('frame', 'track_id'):
                if col in columns: self.db.execute('CREATE INDEX IF NOT EXISTS reviewed_'+col+' ON reviewed_detections('+quote(col)+')')
            meta.update({k: v for k, v in (metadata_values or {}).items() if k not in STORAGE_METADATA | {'import_sources'}})
            if source_counts is not None: meta['import_sources'] = source_counts
            self.set_metadata(meta)
            if raw_cache: self.raw_source(raw_cache, raw_metadata)
            if 'info_events' in meta: self._list_table('events', 'event_json', meta['info_events'])
            if history is not None: self._list_table('history', 'entry_json', history)
            if commands is not None: self._list_table('history_commands', 'command_json', [command_value(c) for c in commands])
            if self.db.total_changes > before_changes or initial:
                self.set_metadata({'save_revision': revision+1})
                self.db.execute('INSERT INTO save_transactions VALUES (?,?,?,?,?,?)',
                                (transaction, time.time(), kind, counts['added'], counts['modified'], counts['deleted']))
        return dict(counts, revision=self.revision)

    def _list_table(self, table, column, entries):
        self.db.executemany(f'INSERT INTO {table} VALUES (?,?) ON CONFLICT(position) DO UPDATE SET {column}=excluded.{column} WHERE {column}<>excluded.{column}',
                            [(i, packed(e)) for i, e in enumerate(entries)])
        self.db.execute(f'DELETE FROM {table} WHERE position>=?', (len(entries),))

    def close(self):
        try: self.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        finally: self.db.close()

    def __enter__(self): return self
    def __exit__(self, *args): self.close()
