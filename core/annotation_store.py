"""Single-file annotation projects with raw input, working rows and edit records."""
from __future__ import annotations
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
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
SOURCE_PATH = 'source_annotation_path'
SOURCE_DEFAULT = 'default_source_annotation_path'
STORAGE_METADATA = {'columns', 'json_columns', 'json_value_columns', 'save_revision', SOURCE_DEFAULT}


def row_video_columns(columns):
    return [col for col in columns if str(col).strip().casefold() in {'video', 'video_name', 'video_path'}]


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
    if not json_encoded and (type(value) is int or type(value) is str):
        return value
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


def _row_digest(row):
    """Hash already-normalized SQLite scalars with the existing canonical codec."""
    text = json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                      allow_nan=False, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def _with_source_path(row, default):
    if row is not None and default and SOURCE_PATH in row and row[SOURCE_PATH] is None:
        return {**row, SOURCE_PATH: default}
    return row


def _row_audit(before, after, loaded_source=None):
    """Keep whole inserts/deletes and only changed fields on updates."""
    if before is None or after is None:
        return before, after
    changed = {column for column in after if before.get(column) != after[column]}
    if loaded_source and before.get(SOURCE_PATH) in (None, '') and after.get(SOURCE_PATH) == loaded_source:
        changed.discard(SOURCE_PATH)
    if not changed:
        return None, None
    fields = [column for column in after if column in changed or column in ('frame', 'track_id')]
    return {column: before.get(column) for column in fields}, {column: after[column] for column in fields}


def quote(name):
    return '"' + str(name).replace('"', '""') + '"'


def legacy_json_cell(value):
    # Older mixed columns stored plain text alongside serialized objects.
    if isinstance(value, str):
        try: return json.loads(value)
        except ValueError: return value
    return value


def read_connection(path, *, timeout=30):
    """Read committed rows without checkpointing an existing WAL."""
    path = Path(path).resolve()
    uri = path.as_uri()
    try:
        has_wal_frames = path.with_name(path.name + '-wal').stat().st_size > 32
    except FileNotFoundError:
        has_wal_frames = False
    try:
        mode = 'ro' if has_wal_frames else 'rw'
        db = sqlite3.connect(uri + '?mode=' + mode, uri=True, timeout=timeout)
    except sqlite3.OperationalError:
        db = sqlite3.connect(uri + '?mode=ro', uri=True, timeout=timeout)
    try:
        db.execute('PRAGMA query_only=ON')
    except Exception:
        db.close()
        raise
    return db


@contextlib.contextmanager
def reader(path, *, timeout=30):
    db = read_connection(path, timeout=timeout)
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


def read_save_revision(path, *, timeout=30):
    with reader(path, timeout=timeout) as db:
        row = db.execute("SELECT value FROM metadata WHERE key='save_revision'").fetchone()
        return int(json.loads(row[0])) if row else 0


def annotation_file_summary(path, *, cancelled=None):
    """Count saved annotations without loading their geometry or raw detections."""
    if Path(path).suffix.lower() in SQLITE_SUFFIXES:
        with reader(path) as db:
            if cancelled is not None:
                db.set_progress_handler(lambda: int(cancelled()), 10000)
            row = db.execute('SELECT COUNT(DISTINCT frame),COUNT(*),COUNT(DISTINCT track_id),'
                             'COUNT(DISTINCT CASE WHEN LOWER(class)=\'bee\' THEN track_id END),'
                             'COUNT(DISTINCT CASE WHEN LOWER(class)=\'hornet\' THEN track_id END) '
                             'FROM reviewed_detections').fetchone()
        return dict(zip(('frames', 'rows', 'ids', 'bee_ids', 'hornet_ids'), row))
    df = pd.read_csv(path, encoding='utf-8-sig', usecols=['frame', 'track_id', 'class'])
    frames = pd.to_numeric(df['frame'], errors='coerce')
    tracks = pd.to_numeric(df['track_id'], errors='coerce')
    classes = df['class'].astype(str).str.lower()
    return dict(frames=int(frames.nunique()), rows=len(df), ids=int(tracks.nunique()),
                bee_ids=int(tracks[classes.eq('bee')].nunique()),
                hornet_ids=int(tracks[classes.eq('hornet')].nunique()))


class SaveRevisionConflict(ValueError):
    """The project changed after the caller's last committed snapshot."""


def read_history(path):
    with reader(path) as db:
        return _read_history_rows(db)


def _read_history_rows(db):
    return [json.loads(row[0]) for row in db.execute('SELECT entry_json FROM history ORDER BY position')]


def command_value(value, *, extra=None):
    """JSON codec for command payloads; never execute or unpickle file content."""
    def encode(item):
        return command_value(item, extra=extra)

    if isinstance(value, pd.DataFrame):
        if extra is not None and (encoded := extra(value)) is not None:
            return encoded
        return {'$type': 'dataframe', 'columns': encode(list(value.columns)),
                'index': encode(list(value.index)), 'data': encode(value.values.tolist()),
                'dtypes': [str(t) for t in value.dtypes]}
    if isinstance(value, pd.Series):
        return {'$type': 'series', 'name': encode(value.name), 'index': encode(list(value.index)),
                'data': encode(value.tolist()), 'dtype': str(value.dtype)}
    if isinstance(value, np.ndarray):
        return {'$type': 'array', 'dtype': str(value.dtype), 'data': encode(value.tolist())}
    if isinstance(value, np.generic): return encode(value.item())
    if value is pd.NA: return {'$type': 'na'}
    if value is pd.NaT: return {'$type': 'nat'}
    if isinstance(value, float) and not math.isfinite(value): return {'$type': 'float', 'value': str(value)}
    if isinstance(value, Path): return {'$type': 'path', 'value': str(value)}
    if isinstance(value, dict):
        if all(isinstance(k, str) for k in value) and '$type' not in value:
            return {k: encode(v) for k, v in value.items()}
        return {'$type': 'dict', 'items': [[encode(k), encode(v)] for k, v in value.items()]}
    if isinstance(value, (tuple, set, frozenset)):
        return {'$type': type(value).__name__, 'items': [encode(v) for v in value]}
    if isinstance(value, list): return [encode(v) for v in value]
    if value is None or isinstance(value, (str, bool, int, float)): return value
    if extra is not None and (encoded := extra(value)) is not None:
        return encoded
    raise TypeError(f'Unsupported command value: {type(value).__name__}')


def restore_command_value(value, *, extra=None):
    def decode(item):
        return restore_command_value(item, extra=extra)

    if isinstance(value, list): return [decode(v) for v in value]
    if not isinstance(value, dict): return value
    kind = value.get('$type')
    if kind == 'na': return pd.NA
    if kind == 'nat': return pd.NaT
    if kind == 'float': return float(value['value'])
    if kind == 'path': return Path(value['value'])
    if kind in ('tuple', 'set', 'frozenset'):
        return {'tuple': tuple, 'set': set, 'frozenset': frozenset}[kind](decode(value['items']))
    if kind == 'dict': return {decode(k): decode(v) for k, v in value['items']}
    if kind == 'array': return np.asarray(decode(value['data']), dtype=value['dtype'])
    if kind == 'dataframe':
        data = pd.DataFrame(decode(value['data']), columns=decode(value['columns']), index=decode(value['index']))
        return data.astype(dict(zip(data.columns, value['dtypes'])))
    if kind == 'series':
        return pd.Series(decode(value['data']), index=decode(value['index']),
                         name=decode(value['name']), dtype=value['dtype'])
    if kind and extra is not None and (decoded := extra(kind, value)) is not None:
        return decoded
    return {k: decode(v) for k, v in value.items()}


def read_commands(path):
    with reader(path) as db:
        if not db.execute("SELECT name FROM sqlite_master WHERE name='history_commands'").fetchone(): return []
        return [restore_command_value(json.loads(row[0])) for row in db.execute('SELECT command_json FROM history_commands ORDER BY position')]


def _read_reviewed_rows(db, columns, meta, *, cancelled=None):
    query = 'SELECT '+','.join(map(quote, columns))+' FROM reviewed_detections ORDER BY '+('frame,' if 'frame' in columns else '')+'_row_order'
    # Keep conversion of large SQLite result sets in bounded batches, also
    # when reading back the basis for a full cross-session Undo archive.
    chunks = []
    for chunk in pd.read_sql_query(query, db, chunksize=50_000):
        if cancelled is not None and cancelled():
            raise InterruptedError('Annotation loading cancelled.')
        chunks.append(chunk)
    df = pd.concat(chunks, ignore_index=True)
    for col in meta.get('json_columns', []):
        if col in df:
            if col in meta.get('json_value_columns', []):
                df[col] = df[col].map(lambda v: json.loads(v) if isinstance(v, str) else v)
            else:
                df[col] = df[col].map(legacy_json_cell)
    if SOURCE_PATH in df and (default := meta.get(SOURCE_DEFAULT)):
        df[SOURCE_PATH] = df[SOURCE_PATH].fillna(default)
    return df


def load_annotations(path, *, cancelled=None, read_undo=False):
    with reader(path) as db:
        if cancelled is not None:
            db.set_progress_handler(lambda:int(cancelled()),10000)
        meta = {k: json.loads(v) for k, v in db.execute('SELECT key,value FROM metadata')}
        meta.pop('_undo_state', None)
        meta.pop('_saved_history', None)
        cols = meta.get('columns', [])
        available = {row[1] for row in db.execute('PRAGMA table_info(reviewed_detections)')}
        if (not {'_review_uid','_row_hash','_row_order'} <= available or
                not isinstance(cols, list) or not cols or any(not isinstance(col, str) or col not in available for col in cols)):
            raise ValueError('This database contains no committed annotation table, or its column metadata is incomplete. Open a successfully saved result or a recovery snapshot. Raw-only projects must be opened with Choose raw.')
        video_columns = set(row_video_columns(cols))
        cols = [col for col in cols if col not in video_columns]
        for key in ('columns', 'json_columns', 'json_value_columns'):
            if key in meta:
                meta[key] = [col for col in meta[key] if col not in video_columns]
        df = _read_reviewed_rows(db, cols, meta, cancelled=cancelled)
        if read_undo:
            meta['_saved_history'] = _read_history_rows(db)
        if read_undo and db.execute("SELECT 1 FROM sqlite_master WHERE name='history_undo' AND type='table'").fetchone():
            from core.undo_archive import VERSION, decode_undo_state
            import zlib
            try:
                record = db.execute('SELECT payload FROM history_undo WHERE slot=1 AND revision=? AND version=?',
                                    (meta.get('save_revision'), VERSION)).fetchone()
                if record is not None and not (cancelled and cancelled()):
                    state = decode_undo_state(record[0], df)
                    if state['prior_count'] <= len(meta['_saved_history']):
                        meta['_undo_state'] = state
            except (ValueError, KeyError, TypeError, IndexError, OverflowError, AttributeError, RecursionError, zlib.error, sqlite3.Error):
                # Invalid archives never prevent the authoritative results from opening.
                pass
        for key in COMPACT_COLUMNS:
            if key in meta:
                df[key] = pd.Series('', index=df.index, dtype=object)
                if len(df): df.at[df.index[0], key] = packed(meta[key])
        events = [json.loads(v) for v, in db.execute('SELECT event_json FROM events ORDER BY position')]
        if events and 'info_events' not in meta:
            df['info_events'] = pd.Series('', index=df.index, dtype=object)
            if len(df): df.at[df.index[0], 'info_events'] = packed(events)
            meta['info_events'] = events
        source_id = meta.get('raw_source_id')
        if source_id:
            row = db.execute('SELECT source_json FROM raw_sources WHERE source_id=?', (source_id,)).fetchone()
            if row: meta['raw_metadata'] = json.loads(row[0])
        if meta.get('raw_storage') == 'embedded': meta['raw_cache'] = str(Path(path).resolve())
        # pandas deep-copies attrs even for a column/small slice. Full project
        # metadata belongs to the returned metadata/Session, not every view.
        df.attrs['annotation_metadata'] = {'raw_source_id': source_id}
        return df, meta


RESULT_TABLES = ('metadata', 'reviewed_detections', 'raw_sources', 'events', 'history',
                 'history_commands', 'history_undo', 'save_transactions', 'manual_edits')


def _empty_result_shell(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return bool(tables) and tables <= set(RESULT_TABLES) and all(
        db.execute('SELECT 1 FROM '+quote(table)+' LIMIT 1').fetchone() is None for table in tables)


def empty_result_shell(path):
    """Only an initialized, never-committed result with no stored data is replaceable."""
    try:
        with reader(path) as db:
            return _empty_result_shell(db)
    except (OSError, ValueError, sqlite3.Error):
        return False


def check_raw_identity(actual, expected):
    for key in ('created_at', 'video_fingerprint', 'provenance'):
        if key in (expected or {}) and actual.get(key) != expected[key]:
            raise ValueError('The raw inference source does not match this annotation project ('+key+').')


def has_embedded_raw(path):
    if not path or not is_result_database(path):
        return False
    with reader(path) as db:
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='raw_detections'").fetchone())


def resolve_raw_source(raw_path, annotation_path=None, *, project=None, expected=None):
    """Prefer embedded input; relocated caches must match stored provenance."""
    from inference.raw_inference_cache import read_metadata
    if has_embedded_raw(project):
        check_raw_identity(read_metadata(project), expected)
        return Path(project).resolve()
    if not raw_path:
        return None
    original = Path(os.path.expandvars(str(raw_path))).expanduser()
    base = Path(annotation_path).resolve().parent if annotation_path else Path.cwd()
    if not original.is_absolute():
        original = base/original
    candidates = list(dict.fromkeys((original, base/PureWindowsPath(str(raw_path)).name)))
    for candidate in candidates:
        if candidate.is_file():
            check_raw_identity(read_metadata(candidate), expected)
            return candidate.resolve()
    raise FileNotFoundError('The raw inference cache was moved or is unavailable. Locate it or choose Save without raw in the annotation save dialog. Checked: '+', '.join(map(str, candidates)))


@contextlib.contextmanager
def annotation_writer(path, *, source=None, replace_existing=False, allow_existing=True,
                      require_empty=False, progress=None):
    """Open the destination directly; overwrite existing results inside the save transaction."""
    target = Path(path).resolve()
    if progress is not None:
        progress('write')
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if not allow_existing:
            raise SaveRevisionConflict('The destination appeared during saving. Choose a new filename.') from None
        created = False
    else:
        os.close(descriptor)
        created = True
    store = None
    try:
        with ResultStore(target, source=source if created else None, finalize=True) as store:
            store.replace_existing = not created and replace_existing
            store.require_empty = not created and require_empty
            yield store
    except BaseException:
        if created and (store is None or not store.committed):
            try:
                target.unlink()
            except OSError:
                pass
        raise


def finalize_result(path):
    """Let SQLite's last connection clean up WAL files in the existing journal mode."""
    path = Path(path).resolve()
    if path.suffix.lower() not in SQLITE_SUFFIXES or not path.is_file():
        return False
    try:
        with contextlib.closing(sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=0)) as db:
            if db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
                return False
        return not any(path.with_name(path.name + suffix).exists() for suffix in ('-wal', '-shm'))
    except (OSError, sqlite3.Error):
        return False


class ResultStore:
    """Single writer; commits rows, metadata and audit records in one transaction."""
    def __init__(self, path, *, exclusive=False, source=None, finalize=False):
        self.path = Path(path).resolve()
        self.finalize = finalize
        self.copied_source = None
        self.committed = self.replace_existing = self.require_empty = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if exclusive:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
        existing = self.path.is_file() and self.path.stat().st_size > 0
        self.db = sqlite3.connect(str(self.path), timeout=30)
        try:
            self._initialize(existing, source)
        except BaseException:
            self.db.close()
            raise

    def _initialize(self, existing, source):
        if not existing and source and Path(source).resolve() != self.path and is_result_database(source):
            with reader(source) as original: original.backup(self.db)
            self.copied_source = Path(source).resolve()
            existing = True
        if existing:
            if self.db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
                self.db.close()
                raise ValueError('Refusing to overwrite a non-result database (including raw cache).')
            if self.db.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION:
                self.db.close()
                raise ValueError('Unsupported annotation database schema.')
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(reviewed_detections)')}
            if not {'_review_uid','_row_hash','_row_order'} <= columns:
                raise ValueError('The annotation table schema is incomplete. Open a valid result or recovery snapshot.')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('PRAGMA cache_size=-65536')
        self._create_schema()
        self.db.execute(f'PRAGMA application_id={APPLICATION_ID}')
        self.db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
        self.db.commit()

    def _create_schema(self):
        schema = '''
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS reviewed_detections(_review_uid TEXT PRIMARY KEY,
                _row_hash TEXT NOT NULL, _row_order INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS raw_sources(source_id TEXT PRIMARY KEY, path TEXT NOT NULL,
                absolute_path TEXT NOT NULL, source_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(position INTEGER PRIMARY KEY, event_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS history(position INTEGER PRIMARY KEY, entry_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS history_commands(position INTEGER PRIMARY KEY, command_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS history_undo(slot INTEGER PRIMARY KEY CHECK(slot=1),
                revision INTEGER NOT NULL, version INTEGER NOT NULL, payload BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS save_transactions(transaction_id TEXT PRIMARY KEY,
                saved_at REAL NOT NULL, kind TEXT NOT NULL, added INTEGER, modified INTEGER, deleted INTEGER);
            CREATE TABLE IF NOT EXISTS manual_edits(edit_id INTEGER PRIMARY KEY,
                transaction_id TEXT NOT NULL, row_uid TEXT NOT NULL, operation TEXT NOT NULL,
                before_json TEXT, after_json TEXT);
            CREATE INDEX IF NOT EXISTS reviewed_row_order ON reviewed_detections(_row_order);
        '''
        for statement in schema.split(';'):
            if statement.strip():
                self.db.execute(statement)

    def set_metadata(self, values):
        self.db.executemany('INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value<>excluded.value',
                            [(str(k), packed(v)) for k, v in values.items()])

    def raw_source(self, path, source_metadata=None):
        path = Path(path).resolve()
        from inference.raw_inference_cache import create_raw_tables, _connect_read, _metadata
        if path != self.path:
            if not self.db.execute("SELECT name FROM sqlite_master WHERE name='raw_detections'").fetchone():
                with contextlib.closing(_connect_read(path)) as source:
                    source.execute('BEGIN')
                    values = _metadata(source)
                    check_raw_identity(values, source_metadata)
                    create_raw_tables(self.db)
                    tables = ['frames', 'raw_detections']
                    if source.execute("SELECT 1 FROM sqlite_master WHERE name='raw_edit_attributes'").fetchone():
                        from inference.raw_inference_cache import create_attributes
                        create_attributes(self.db)
                        tables.append('raw_edit_attributes')
                    for table in tables:
                        cursor = source.execute(f'SELECT * FROM {table}')
                        insert = f'INSERT INTO {table} VALUES (' + ','.join('?' for _ in cursor.description) + ')'
                        while batch := cursor.fetchmany(2000): self.db.executemany(insert, batch)
                    self.db.executemany('INSERT INTO raw_metadata VALUES (?,?)', [(k, packed(v)) for k, v in values.items()])
            else:
                values = {k: json.loads(v) for k, v in self.db.execute('SELECT key,value FROM raw_metadata')}
                check_raw_identity(values, source_metadata)
        else:
            values = {k: json.loads(v) for k, v in self.db.execute('SELECT key,value FROM raw_metadata')}
            check_raw_identity(values, source_metadata)
        source_id = hashlib.sha256(packed([values.get('video_fingerprint'), values.get('provenance'), values.get('created_at')]).encode()).hexdigest()
        source_path = str(path)
        self.db.execute('INSERT INTO raw_sources VALUES (?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET path=excluded.path, absolute_path=excluded.absolute_path, source_json=excluded.source_json WHERE path<>excluded.path OR absolute_path<>excluded.absolute_path OR source_json<>excluded.source_json',
                        (source_id, source_path, str(path), packed(values)))
        self.set_metadata({'raw_source_id': source_id, 'raw_cache': None, 'raw_storage': 'embedded'})

    @property
    def revision(self):
        row = self.db.execute("SELECT value FROM metadata WHERE key='save_revision'").fetchone()
        return int(json.loads(row[0])) if row else 0

    def _save_raw(self, path, raw_metadata, values):
        if path:
            self.raw_source(path, raw_metadata)
        elif (values or {}).get('raw_storage') == 'omitted':
            for table in ('raw_edit_attributes', 'raw_detections', 'frames', 'raw_metadata'):
                self.db.execute('DROP TABLE IF EXISTS '+table)
            self.set_metadata(dict(raw_cache=None, raw_source_id=None, raw_metadata=None))

    def _check_revision(self, expected_revision):
        current = self.revision
        if expected_revision is not None and int(expected_revision) != current:
            raise SaveRevisionConflict(f'Annotation project changed since it was loaded (expected revision {expected_revision}, found {current}). Reopen it before saving.')
        return current

    def _prepare(self, frame, *, sparse=False, replace=True):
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
        data = data.drop(columns=list(COMPACT_COLUMNS & set(data.columns)) + row_video_columns(data.columns))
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
        removed_columns = row_video_columns(known)
        for col in removed_columns:
            self.db.execute('ALTER TABLE reviewed_detections DROP COLUMN '+quote(col))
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
            "SELECT key,value FROM metadata WHERE key IN ('columns','json_columns','json_value_columns',?)",
            (SOURCE_DEFAULT,))}
        stored_columns = [col for col in previous.get('columns', []) if col not in COMPACT_COLUMNS and col not in removed_columns] if sparse else []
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
        if (sparse and new_encodings) or removed_columns:
            # A one-time codec upgrade must not make unchanged rows appear as
            # manual edits during the next full Save As comparison.
            hash_columns = meta['columns']
            updates = []
            for values in self.db.execute('SELECT '+','.join(map(quote, hash_columns))+' FROM reviewed_detections'):
                row = dict(zip(hash_columns, values))
                digest = _row_digest({col: scalar(value) for col, value in row.items()})
                updates.append((digest, row['_review_uid']))
                if len(updates) == 2000:
                    self.db.executemany('UPDATE reviewed_detections SET _row_hash=? WHERE _review_uid=?', updates);updates.clear()
            if updates: self.db.executemany('UPDATE reviewed_detections SET _row_hash=? WHERE _review_uid=?', updates)
        meta['json_value_columns'] = list(meta['json_columns'])
        previous_source = default_source = previous.get(SOURCE_DEFAULT)
        if SOURCE_PATH in data:
            paths = data[SOURCE_PATH]
            if not default_source and not sparse and replace:
                counts = paths[paths.notna() & paths.ne('')].value_counts()
                if not counts.empty and counts.iloc[0] > 1 and isinstance(counts.index[0], str):
                    default_source = counts.index[0]
            if default_source:
                # NULL refers to the shared path. Explicit empty paths stay empty.
                paths = paths.astype(object).fillna('')
                data[SOURCE_PATH] = paths.mask(paths.eq(default_source), None)
        if default_source and SOURCE_PATH in meta['columns']:
            meta[SOURCE_DEFAULT] = default_source
        return data, columns, meta, previous_source

    def save(self, frame, *, metadata_values=None, history=None, commands=None, raw_cache=None,
             raw_metadata=None, kind='review', replace=True, audit=True, expected_revision=None, compact=False,
             undo_state=None, remove_metadata=(), progress=None):
        """Stage a snapshot, then write only changed persistent rows. Append is used for inference batches."""
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            revision = self._check_revision(expected_revision)
            if self.require_empty and not _empty_result_shell(self.db):
                raise SaveRevisionConflict('The destination changed during saving. Choose a new filename.')
            if self.replace_existing:
                tables = RESULT_TABLES
                if not raw_cache or Path(raw_cache).resolve() != self.path:
                    tables += ('raw_edit_attributes', 'raw_detections', 'frames', 'raw_metadata')
                for table in tables:
                    self.db.execute('DROP TABLE IF EXISTS '+quote(table))
                self._create_schema()
            data, cols, meta, previous_source = self._prepare(frame, replace=replace)
            self.db.execute('DROP TABLE IF EXISTS temp.incoming')
            self.db.execute('CREATE TEMP TABLE incoming AS SELECT * FROM reviewed_detections WHERE 0')
            order_start = 0 if replace else self.db.execute('SELECT COALESCE(MAX(_row_order)+1,0) FROM reviewed_detections').fetchone()[0]
            insert_cols = cols + ['_row_hash', '_row_order']
            sql = 'INSERT INTO incoming ('+','.join(map(quote, insert_cols))+') VALUES ('+','.join('?' for _ in insert_cols)+')'
            batch = []
            for i, row in enumerate(data.itertuples(index=False, name=None)):
                row = tuple(scalar(v, json_encoded=col in meta['json_value_columns']) for col, v in zip(cols, row))
                digest = _row_digest(dict(zip(cols, row)))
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
            if audit and not initial and not compact:
                select = ','.join(alias+'.'+quote(c) for alias in ('r', 'i') for c in cols)
                loaded_source = (metadata_values or {}).get('source_annotation') if kind == 'review' else None
                default_source = meta.get(SOURCE_DEFAULT)
                uid_index = cols.index('_review_uid')
                size = len(cols)
                for row in self.db.execute('SELECT '+select+' FROM reviewed_detections r LEFT JOIN incoming i USING(_review_uid) WHERE (i._review_uid IS NULL AND ?) OR i._row_hash<>r._row_hash', (int(replace),)):
                    before = _with_source_path(dict(zip(cols, row[:size])), previous_source)
                    after = None
                    if row[size+uid_index] is not None:
                        after = _with_source_path(dict(zip(cols, row[size:])), default_source)
                    old_fields, new_fields = _row_audit(before, after, loaded_source)
                    if old_fields is not None:
                        self.db.execute('INSERT INTO manual_edits(transaction_id,row_uid,operation,before_json,after_json) VALUES (?,?,?,?,?)',
                                        (transaction, row[uid_index], 'update' if new_fields is not None else 'delete',
                                         packed(old_fields), packed(new_fields) if new_fields is not None else None))
                for row in self.db.execute('SELECT '+','.join('i.'+quote(c) for c in cols)+' FROM incoming i LEFT JOIN reviewed_detections r USING(_review_uid) WHERE r._review_uid IS NULL'):
                    after = _with_source_path(dict(zip(cols, row)), default_source)
                    self.db.execute('INSERT INTO manual_edits(transaction_id,row_uid,operation,after_json) VALUES (?,?,?,?)', (transaction, after['_review_uid'], 'insert', packed(after)))
            if replace: self.db.execute('DELETE FROM reviewed_detections WHERE NOT EXISTS(SELECT 1 FROM incoming i WHERE i._review_uid=reviewed_detections._review_uid)')
            updates = ','.join(quote(c)+'=excluded.'+quote(c) for c in insert_cols if c != '_review_uid')
            self.db.execute('INSERT INTO reviewed_detections ('+','.join(map(quote, insert_cols))+') SELECT '+','.join(map(quote, insert_cols))+' FROM incoming WHERE 1 ON CONFLICT(_review_uid) DO UPDATE SET '+updates+' WHERE reviewed_detections._row_hash<>excluded._row_hash')
            for col in ('frame', 'track_id'):
                if col in cols: self.db.execute('CREATE INDEX IF NOT EXISTS reviewed_'+col+' ON reviewed_detections('+quote(col)+')')
            meta.update({k: v for k, v in (metadata_values or {}).items() if k not in STORAGE_METADATA})
            self.set_metadata(meta)
            self.db.executemany('DELETE FROM metadata WHERE key=?', ((key,) for key in set(remove_metadata) - meta.keys()))
            self._save_raw(raw_cache, raw_metadata, metadata_values)
            if 'info_events' in meta:
                self._list_table('events', 'event_json', meta['info_events'])
            if compact:
                self._clear_edit_history()
            else:
                if history is not None: self._list_table('history', 'entry_json', history)
                if commands is not None: self._list_table('history_commands', 'command_json', [command_value(c) for c in commands])
            self._save_undo_state(None if compact else undo_state, meta, revision,
                                  initial or self.db.total_changes > persistent_changes_before)
            if self.db.total_changes > persistent_changes_before or initial:
                self.set_metadata({'save_revision': revision+1})
                if not compact:
                    self.db.execute('INSERT INTO save_transactions VALUES (?,?,?,?,?,?)', (transaction, time.time(), kind, added, modified, deleted))
            self.db.execute('DROP TABLE incoming')
            if progress is not None:
                progress('commit')
        self.committed = True
        if progress is not None:
            progress('finish')
        if compact:
            self.db.execute('VACUUM')
        return dict(added=added, modified=modified, deleted=deleted)

    def save_delta(self, frame, *, deleted_uids=(), metadata_values=None, history=None, commands=None,
                   expected_revision=None, raw_cache=None, raw_metadata=None, kind='review',
                   undo_state=None, remove_metadata=(), compact=False, progress=None):
        """Commit only submitted UIDs; omitted rows and columns keep their values."""
        deleted_uids = list(dict.fromkeys(map(str, deleted_uids)))
        if any(not uid for uid in deleted_uids): raise ValueError('Deleted result rows require nonempty review UIDs.')
        counts = dict(added=0, modified=0, deleted=0)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            revision = self._check_revision(expected_revision)
            before_changes = self.db.total_changes
            data, input_columns, meta, _ = self._prepare(frame, sparse=True)
            columns = meta['columns']
            default_source = meta.get(SOURCE_DEFAULT)
            source_counts = None
            if SOURCE_PATH in columns:
                saved_counts = self.db.execute("SELECT value FROM metadata WHERE key='import_sources'").fetchone()
                source_counts = dict(json.loads(saved_counts[0])) if saved_counts else {}
                if not saved_counts:
                    for source, count in self.db.execute(
                        "SELECT source_annotation_path,COUNT(*) FROM reviewed_detections "
                        "WHERE source_annotation_path<>'' OR (source_annotation_path IS NULL AND ? IS NOT NULL) "
                        "GROUP BY source_annotation_path", (default_source,)
                    ):
                        key = str(source if source is not None else default_source)
                        source_counts[key] = source_counts.get(key, 0) + count
            def update_source_counts(before, after):
                if source_counts is None: return
                old_source = str((before or {}).get(SOURCE_PATH) or '')
                new_source = str((after or {}).get(SOURCE_PATH) or '')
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
                if before is None and default_source:
                    after[SOURCE_PATH] = ''
                after.update(supplied)
                digest = _row_digest({col: scalar(value) for col, value in after.items()})
                if before is not None:
                    previous_digest = _row_digest({col: scalar(value) for col, value in before.items()})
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
                before = _with_source_path(before, default_source)
                after = _with_source_path(after, default_source)
                update_source_counts(before, after)
                if not initial and not compact:
                    old_fields, new_fields = _row_audit(before, after)
                    if new_fields is not None:
                        self.db.execute('INSERT INTO manual_edits(transaction_id,row_uid,operation,before_json,after_json) VALUES (?,?,?,?,?)',
                                        (transaction, uid, operation, packed(old_fields) if old_fields is not None else None,
                                         packed(new_fields)))
            for uid in deleted_uids:
                old_values = self.db.execute(select, (uid,)).fetchone()
                if old_values is None: continue
                self.db.execute('DELETE FROM reviewed_detections WHERE _review_uid=?', (uid,))
                counts['deleted'] += 1
                before = _with_source_path(dict(zip(columns, old_values)), default_source)
                update_source_counts(before, None)
                if not initial and not compact:
                    self.db.execute('INSERT INTO manual_edits(transaction_id,row_uid,operation,before_json) VALUES (?,?,?,?)',
                                    (transaction, uid, 'delete', packed(before)))
            for col in ('frame', 'track_id'):
                if col in columns: self.db.execute('CREATE INDEX IF NOT EXISTS reviewed_'+col+' ON reviewed_detections('+quote(col)+')')
            meta.update({k: v for k, v in (metadata_values or {}).items() if k not in STORAGE_METADATA | {'import_sources'}})
            if source_counts is not None: meta['import_sources'] = source_counts
            self.set_metadata(meta)
            self.db.executemany('DELETE FROM metadata WHERE key=?', ((key,) for key in set(remove_metadata) - meta.keys()))
            self._save_raw(raw_cache, raw_metadata, metadata_values)
            if 'info_events' in meta: self._list_table('events', 'event_json', meta['info_events'])
            if compact:
                self._clear_edit_history()
            else:
                if history is not None: self._list_table('history', 'entry_json', history)
                if commands is not None: self._list_table('history_commands', 'command_json', [command_value(c) for c in commands])
            self._save_undo_state(None if compact else undo_state, meta, revision,
                                  initial or self.db.total_changes > before_changes)
            if self.db.total_changes > before_changes or initial:
                self.set_metadata({'save_revision': revision+1})
                if not compact:
                    self.db.execute('INSERT INTO save_transactions VALUES (?,?,?,?,?,?)',
                                    (transaction, time.time(), kind, counts['added'], counts['modified'], counts['deleted']))
            if progress is not None:
                progress('commit')
        self.committed = True
        if progress is not None:
            progress('finish')
        if compact:
            self.db.execute('VACUUM')
        return dict(counts, revision=self.revision)

    def _clear_edit_history(self):
        for table in ('history', 'history_commands', 'manual_edits', 'save_transactions'):
            self.db.execute('DELETE FROM '+table)

    def _save_undo_state(self, state, metadata, revision, changed):
        if state is None:
            self.db.execute('DELETE FROM history_undo')
            return
        from core.undo_archive import VERSION, encode_undo_state
        columns = [col for col in metadata['columns'] if not row_video_columns([col])]
        rows = _read_reviewed_rows(self.db, columns, metadata)
        payload = encode_undo_state(state, rows)
        self.db.execute('''INSERT INTO history_undo VALUES (1,?,?,?)
                           ON CONFLICT(slot) DO UPDATE SET revision=excluded.revision,
                               version=excluded.version, payload=excluded.payload
                           WHERE ? OR revision<>? OR version<>excluded.version OR payload<>excluded.payload''',
                        (revision+1, VERSION, payload, changed, revision))

    def _list_table(self, table, column, entries):
        self.db.executemany(f'INSERT INTO {table} VALUES (?,?) ON CONFLICT(position) DO UPDATE SET {column}=excluded.{column} WHERE {column}<>excluded.{column}',
                            [(i, packed(e)) for i, e in enumerate(entries)])
        self.db.execute(f'DELETE FROM {table} WHERE position>=?', (len(entries),))

    def close(self):
        try:
            if self.finalize:
                self.db.execute('PRAGMA busy_timeout=0')
            self.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            if self.finalize:
                try:
                    self.db.execute('PRAGMA journal_mode=DELETE')
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                        raise
        finally:
            self.db.close()

    def __enter__(self): return self
    def __exit__(self, *args): self.close()
