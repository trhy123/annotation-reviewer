"""Persistent, cancellable raw replay. Never writes to videos or raw caches."""
from __future__ import annotations

from collections import OrderedDict
import contextlib
import hashlib
import io
import json
import math
import os
from pathlib import Path
import queue
import shutil
import sqlite3
import sys
import threading
import time
from uuid import uuid4
import zlib

import cv2
import numpy as np
import pandas as pd

from inference.inference_config import load_config
from inference.raw_inference_cache import RawCacheReader, read_replay_metadata
from media.video_frame_reader import OrdinalVideoCapture


def clean(value):
    if value is pd.NA:
        return None
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [clean(v) for v in value]
    if isinstance(value, np.generic):
        return clean(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def packed(value):
    return json.dumps(clean(value), ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def media_executable(recorded, name):
    from media.video_frame_reader import _media_executable
    requested = Path(recorded) if recorded else None
    if requested and requested.is_file():
        return str(requested.resolve())
    resolved = _media_executable(name) or shutil.which(name)
    if not resolved:
        raise ValueError(f'{name} is unavailable; configure the media runtime before replay.')
    return str(Path(resolved).resolve())


class FeatureCache:
    """Image-derived scalars and lossless ROIs; never association decisions."""
    VERSION = 3

    def __init__(self, path, namespace, images, motion_max_dim=480, limit_mib=2048):
        self.images = images
        self.max_dim = max(120, int(motion_max_dim))
        self.namespace = signature([namespace, self.VERSION, cv2.__version__, self.max_dim])
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.execute('CREATE TABLE IF NOT EXISTS features (namespace TEXT, frame INTEGER, kind TEXT, value TEXT, PRIMARY KEY(namespace,frame,kind))')
        self.db.execute('CREATE TABLE IF NOT EXISTS rois (namespace TEXT, frame INTEGER, region TEXT, bounds TEXT, pixels BLOB, PRIMARY KEY(namespace,frame,region))')
        page = self.db.execute('PRAGMA page_size').fetchone()[0]
        self.db.execute(f'PRAGMA max_page_count={max(16, int(limit_mib)*1024*1024//page)}')
        self.hits = self.misses = 0
        self.write_enabled = True

    def get(self, frame, kind, compute):
        row = self.db.execute('SELECT value FROM features WHERE namespace=? AND frame=? AND kind=?',
                              (self.namespace, frame, kind)).fetchone()
        if row:
            self.hits += 1
            return json.loads(row[0])
        self.misses += 1
        value = compute()
        self.store('INSERT OR REPLACE INTO features VALUES (?,?,?,?)',
                   (self.namespace, frame, kind, packed(value)))
        return value

    def store(self, sql, values):
        if self.write_enabled:
            try:
                self.db.execute(sql, values)
                if self.misses % 256 == 0:
                    self.db.commit()
            except sqlite3.OperationalError as exc:
                if 'full' not in str(exc).lower():
                    raise
                self.db.rollback()
                self.write_enabled = False  # Correct computation continues uncached.

    def roi(self, frame, x, y, w, h, expand):
        # Exact geometry and crop parameter key. No quantization or threshold
        # result is shared across configurations.
        region = packed([float(v) for v in (x, y, w, h, expand)])
        row = self.db.execute('SELECT bounds,pixels FROM rois WHERE namespace=? AND frame=? AND region=?',
                              (self.namespace, frame, region)).fetchone()
        if row:
            self.hits += 1
            bounds = tuple(json.loads(row[0]))
            roi = None if row[1] is None else np.frombuffer(zlib.decompress(row[1]), np.uint8).reshape(
                bounds[3]-bounds[1], bounds[2]-bounds[0], 3)
            return roi, bounds
        self.misses += 1
        image = self.images(frame)
        height, width = image.shape[:2]
        bounds = (max(0, int(x-w/2-expand)), max(0, int(y-h/2-expand)),
                  min(width, int(x+w/2+expand)), min(height, int(y+h/2+expand)))
        x1, y1, x2, y2 = bounds
        roi, blob = None, None
        if x2 > x1 and y2 > y1:
            roi = image[y1:y2, x1:x2].copy()
            blob = zlib.compress(roi.tobytes(), 1)
        self.store('INSERT OR REPLACE INTO rois VALUES (?,?,?,?,?)',
                   (self.namespace, frame, region, packed(bounds), blob))
        return roi, bounds

    def blur(self, frame, image):
        return self.get(frame, 'blur', lambda: float(cv2.Laplacian(
            cv2.cvtColor(self.images(frame) if image is None else image, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()))

    def motion(self, frame, image):
        def compute():
            result = dict(valid=False, dx=0.0, dy=0.0, mag=0.0)
            if frame <= 1:
                return result
            def gray(im):
                plane = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
                h, w = plane.shape
                scale = min(1.0, self.max_dim / max(w, h))
                if scale < 1:
                    plane = cv2.resize(plane, (max(1, round(w*scale)), max(1, round(h*scale))), interpolation=cv2.INTER_AREA)
                return cv2.GaussianBlur(plane, (5, 5), 0), scale
            previous, _ = gray(self.images(frame-1))
            current, scale = gray(self.images(frame) if image is None else image)
            try:
                (dx, dy), _ = cv2.phaseCorrelate(np.float32(previous), np.float32(current))
                inverse = 1.0 / max(1e-6, scale)
                dx, dy = float(dx)*inverse, float(dy)*inverse
                return dict(valid=True, dx=dx, dy=dy, mag=float(np.hypot(dx, dy)))
            except cv2.error:
                return result
        return self.get(frame, 'motion', compute)

    def flush(self):
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()


class ReplayInputs:
    def __init__(self, cache, cache_dir, *, video=None, frame_cache_mib=512):
        self.cache = Path(cache).resolve()
        reader = RawCacheReader(self.cache)
        self.original_metadata = dict(reader.metadata)
        self.metadata = dict(reader.metadata)
        original = Path(self.metadata['video_path'])
        target = Path(video).resolve() if video else original.resolve()
        if not original.is_file() or not target.is_file():
            reader.close()
            raise ValueError('The recorded source and selected video must both exist for identity verification.')
        fingerprint = self.metadata.get('video_fingerprint', {})
        original_stat = original.stat()
        if fingerprint and (original_stat.st_size != fingerprint['size'] or original_stat.st_mtime_ns != fingerprint['mtime_ns']):
            reader.close()
            raise ValueError('Source video changed since inference.')
        if target != original.resolve():
            if original.stat().st_size != target.stat().st_size or file_hash(original) != file_hash(target):
                reader.close()
                raise ValueError('Selected video is not byte-identical to the cached source.')
        stat = target.stat()
        self.video = target
        self.metadata['video_path'] = str(target)
        self.metadata['video_fingerprint'] = dict(size=stat.st_size, mtime_ns=stat.st_mtime_ns)
        self.payloads = {}
        self.edit_attributes = {}
        if reader.connection.execute("SELECT 1 FROM sqlite_master WHERE name='raw_edit_attributes'").fetchone():
            self.edit_attributes = {(int(f),int(d)):json.loads(data) for f,d,data in
                reader.connection.execute('SELECT frame,det_index,data FROM raw_edit_attributes')}
        try:
            for frame, payload in reader.frames():
                self.payloads[frame] = {
                    key: value if key == 'pose_json' else (None if value is None else np.asarray(value, dtype=np.int64 if key == 'id' else np.float32))
                    for key, value in payload.items()}
                self.payloads[frame]['xywh'] = self.payloads[frame]['xywh'].reshape((-1, 4))
        finally:
            reader.close()
        from inference.inference_engine import _auto_ffmpeg_codec, _auto_ffmpeg_hwaccel, _ffmpeg_hwaccel_args
        m = self.metadata
        ffmpeg = media_executable(m.get('ffmpeg_path'), 'ffmpeg')
        ffprobe = media_executable(m.get('ffprobe_path'), 'ffprobe')
        m.update(ffmpeg_path=ffmpeg, ffprobe_path=ffprobe)
        codec, source_codec = _auto_ffmpeg_codec(str(target), m.get('ffmpeg_video_codec', 'auto'),
                                                m.get('ffmpeg_hwaccel', 'none'), ffmpeg, ffprobe)
        hw = _auto_ffmpeg_hwaccel(m.get('ffmpeg_hwaccel', 'none'), source_codec)
        arguments = _ffmpeg_hwaccel_args(hw)
        if codec:
            arguments += ['-c:v', codec]
        self.reader = OrdinalVideoCapture(str(target), ffmpeg=ffmpeg, ffprobe=ffprobe,
            input_args=arguments, output_filter='hwdownload,format=nv12,format=bgr24,' if hw in ('cuda','d3d11va','qsv','vaapi') else '',
            prefer_ffmpeg=m.get('decode_backend') == 'ffmpeg')
        self.frames = OrderedDict()
        self.frame_bytes = 0
        self.limit_bytes = max(1, int(frame_cache_mib)) * 1024 * 1024
        self.features = FeatureCache(Path(cache_dir) / 'features.sqlite',
            [str(target), stat.st_size, stat.st_mtime_ns, m.get('decode_backend'), arguments,
             ffmpeg, Path(ffmpeg).stat().st_size, Path(ffmpeg).stat().st_mtime_ns, self.reader.output_filter],
            self.image, m.get('motion_max_dim', 480))

    def image(self, frame):
        if frame in self.frames:
            self.frames.move_to_end(frame)
            return self.frames[frame]
        image = self.reader.read_frame(frame)
        if image is None:
            raise ValueError(f'Source cannot decode raw frame {frame}.')
        if self.reader.prefer_ffmpeg and self.reader.process is None:
            raise ValueError('Recorded FFmpeg decoder could not verify this picture; refusing silent decoder substitution: '
                             + self.reader.fallback_reason)
        image.flags.writeable = False
        self.frames[frame] = image
        self.frame_bytes += image.nbytes
        # Transfer ownership rather than hiding an additional reader cache.
        self.reader.cache.clear()
        self.reader.cache_bytes = 0
        while self.frame_bytes > self.limit_bytes and len(self.frames) > 1:
            _, old = self.frames.popitem(last=False)
            self.frame_bytes -= old.nbytes
        return image

    def frames_with_images(self, start, end, cancelled):
        for frame in range(start, end+1):
            if cancelled():
                raise KeyboardInterrupt('Superseded preview')
            # Engine image operations are feature-cache hooks. Decode lazily
            # on a feature/ROI miss; a warm replay need not decode full frames.
            yield frame, None, self.payloads[frame]

    def close(self):
        # The engine finishes a run, not the persistent input session.
        self.features.flush()

    def dispose(self):
        self.features.close()
        self.reader.release()
        self.frames.clear()
        self.payloads.clear()


class ReplayService:
    def __init__(self):
        self.inputs = None
        self.input_key = None
        self.provenance = None
        self.progress_path = None

    def run(self, request, cancelled=lambda: False, progress=lambda _: None):
        from inference.inference_engine import BeeBehaviorAnalyzer, _csv_dataframe
        from inference.inference_worker import collect_provenance
        started = time.perf_counter()
        if self.provenance is None:
            self.provenance = collect_provenance(None)
        config = load_config(request['config']['preset'], request['config'])
        cache = Path(request['raw_cache']).resolve()
        root = Path(request['output_root']).resolve()
        root.mkdir(parents=True, exist_ok=True)
        _, metadata = read_replay_metadata(cache)
        if int(metadata['last_frame']) < 1:
            raise ValueError('No committed frames are available in this raw cache.')
        key = (str(cache), cache.stat().st_mtime_ns, metadata.get('edit_revision', 0), metadata['last_frame'], request.get('video'), str(root))
        if self.input_key != key:
            self.close()
            self.inputs = ReplayInputs(cache, root / 'cache', video=request.get('video'))
            self.input_key = key
        inputs = self.inputs
        inputs_ready = time.perf_counter()
        hits_before, misses_before = inputs.features.hits, inputs.features.misses
        fps = float(inputs.metadata.get('source_fps') or inputs.metadata['fps'])
        last = int(inputs.metadata['last_frame'])
        mode = request.get('mode', 'local')
        if mode not in ('local', 'full'):
            raise ValueError('Unknown replay scope')
        start = max(1, min(last, int(request.get('start', 1))))
        end = max(start, min(last, int(request.get('end', last))))
        if mode == 'full':
            start, end = 1, last
        memory = max(15.0, *(float(config['parameters'][k])+1 for k in (
            'DORMANT_STATIC_SECONDS', 'HORNET_IDENTITY_MEMORY_SECONDS', 'RETRIEVAL_WINDOW_SECONDS')))
        first = 1 if mode == 'full' else max(1, start-math.ceil(memory*fps))
        final = last if mode == 'full' else min(last, end+math.ceil(2*fps))
        run_dir = root / ('run-' + time.strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:10])
        if self.progress_path is not None:
            try:
                self.progress_path.unlink(missing_ok=True)
            except OSError:
                pass  # A reader may still be completing the preceding request.
        progress_path = root / 'cache' / ('progress-' + uuid4().hex + '.sqlite')
        progress_path.parent.mkdir(exist_ok=True)
        self.progress_path = progress_path
        progress_db = None
        last_progress = time.perf_counter()
        events = []
        def emit_progress(frame, total, rows, motion):
            nonlocal last_progress
            if start <= frame <= end:
                rows = [dict(r) for r in rows]
                for r in rows:
                    attrs = inputs.edit_attributes.get((int(frame),int(r.get('raw_det_index',-1))))
                    if attrs and not attrs.get('detected',1):
                        r.update(detected=0,source='manual_edit')
                progress_db.executemany('INSERT INTO preview_rows VALUES (?,?,?,?)',
                    [(int(frame),int(r['track_id']),r.get('raw_det_index',-1),packed(r)) for r in rows])
            if time.perf_counter()-last_progress >= 0.3 or frame == final:
                progress_db.commit()
                last_progress = time.perf_counter()
                progress(dict(frame=frame,total=final,compute_start=first,preview_path=str(progress_path),
                    start=start,end=min(frame,end),config=config,config_hash=signature(config),mode=mode,
                    video=str(inputs.video),provisional=True))
        # Existing opt-in upstream feature settings belong to the cache.
        old_reid = os.environ.get('INFERENCE_REID')
        os.environ['INFERENCE_REID'] = str(inputs.metadata.get('reid', '0'))
        analyzer = BeeBehaviorAnalyzer('', {}, load_model=False, postprocess_config=config,
            class_names=inputs.metadata.get('class_names'),
            bee_class_id=inputs.metadata.get('bee_class_id'), hornet_class_id=inputs.metadata.get('hornet_class_id'))
        try:
            analyzer.inference_roi = request.get('inference_roi') or metadata.get('inference_roi')
            from core.pose import validate_profiles
            analyzer.pose_profiles = validate_profiles(request.get('pose_profiles', metadata.get('pose_profiles') or {}))
            progress_db = sqlite3.connect(progress_path)
            progress_db.executescript('CREATE TABLE preview_rows(frame INTEGER,track_id INTEGER,det_index INTEGER,data TEXT);'
                'CREATE INDEX preview_frame ON preview_rows(frame);'
                'CREATE TABLE postprocess_events(frame INTEGER,track_id INTEGER,det_index INTEGER,data TEXT);')
            with contextlib.redirect_stdout(io.StringIO()):
                rows, details, info = analyzer.process_video(str(inputs.video), show_progress=False,
                    replay_source=inputs, replay_start=first, preview_end=final,
                    diagnostic_callback=events.append, stop_callback=cancelled, progress_callback=emit_progress)
        finally:
            if progress_db is not None:
                progress_db.close()
            if old_reid is None:
                os.environ.pop('INFERENCE_REID', None)
            else:
                os.environ['INFERENCE_REID'] = old_reid
        if cancelled():
            raise KeyboardInterrupt('Superseded preview')
        processed = time.perf_counter()
        # Same canonical rounding/order as the compatible annotation CSV. High
        # precision upstream geometry stays available in the provenance events.
        canonical = _csv_dataframe(rows, include_diagnostics=True)
        if 'raw_det_index' in canonical:
            canonical['raw_det_index'] = canonical['raw_det_index'].fillna(-1).astype(np.int64)
            if inputs.edit_attributes:
                for i,f,d in zip(canonical.index,canonical['frame'],canonical['raw_det_index']):
                    attrs = inputs.edit_attributes.get((int(f),int(d)))
                    if attrs and not attrs.get('detected',1):
                        canonical.at[i,'detected'] = 0
                        canonical.at[i,'source'] = 'manual_edit'
        selected = canonical.loc[canonical['frame'].between(start, end)].to_dict('records')
        run_dir.mkdir()
        path = run_dir / (inputs.video.stem + '.sqlite' if mode == 'full' else 'preview.sqlite')
        partial = path.with_name(path.stem + '.building.sqlite')
        result = dict(event='result', request_id=request['request_id'], result_path=str(path),
            csv=None, video=str(inputs.video), start=start, end=end, compute_start=first, compute_end=final,
            mode=mode, config_hash=signature(config), config=config, inference_roi=analyzer.inference_roi, pose_profiles=analyzer.pose_profiles, elapsed_s=0,
            row_count=len(selected), cache_state=inputs.metadata['state'], last_frame=last,
            total_frames=int(inputs.metadata['total_frames']), raw_cache=str(cache),
            raw_cache_metadata=inputs.original_metadata, provenance=self.provenance,
            feature_hits=inputs.features.hits-hits_before, feature_misses=inputs.features.misses-misses_before)
        if mode == 'full':
            from core.annotation_store import ResultStore
            result_path = path
            values = dict(state='complete' if metadata['state']=='complete' else 'cached_prefix',
                video=str(inputs.video), postprocess_config=config, inference_roi=analyzer.inference_roi, pose_profiles=analyzer.pose_profiles, provenance=collect_provenance(None),
                video_info=info, frame_numbering='decoded_order_1_based')
            with ResultStore(partial, exclusive=True) as store:
                store.save(canonical, metadata_values=values, raw_cache=cache,
                           raw_metadata=inputs.original_metadata, kind='postprocess', audit=False)
            result['result'] = str(result_path)
            result['csv'] = str(result_path)  # Protocol alias; never a CSV file.
        with contextlib.closing(sqlite3.connect(str(partial))) as db:
            db.executescript('CREATE TABLE preview_rows(frame INTEGER,track_id INTEGER,det_index INTEGER,data TEXT);'
                'CREATE INDEX preview_frame ON preview_rows(frame);'
                'CREATE TABLE postprocess_events(frame INTEGER,track_id INTEGER,det_index INTEGER,data TEXT);'
                'CREATE INDEX event_frame ON postprocess_events(frame,track_id);CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);')
            db.executemany('INSERT INTO preview_rows VALUES (?,?,?,?)',
                ((int(row['frame']), int(row['track_id']), row.get('raw_det_index', -1), packed(row)) for row in selected))
            db.executemany('INSERT INTO postprocess_events VALUES (?,?,?,?)',
                ((ev.get('frame'), ev.get('track_id'), ev.get('det_index'), packed(ev)) for ev in events))
            db.commit()
        if cancelled():
            partial.unlink()
            raise KeyboardInterrupt('Superseded preview')
        result['elapsed_s'] = time.perf_counter()-started
        result['timings'] = dict(inputs_s=inputs_ready-started, processing_s=processed-inputs_ready,
                                 output_s=time.perf_counter()-processed)
        result['decoder'] = dict(prefer_ffmpeg=inputs.reader.prefer_ffmpeg,
                                 fallback_reason=inputs.reader.fallback_reason)
        with contextlib.closing(sqlite3.connect(str(partial))) as db:
            db.execute('INSERT INTO meta VALUES (?,?)', ('result', packed(result)))
            db.commit()
        partial.rename(path)
        return result

    def close(self):
        if self.inputs is not None:
            self.inputs.dispose()
        self.inputs = None
        self.input_key = None


def serve():
    """One compute owner; stdin reader can cancel a running request immediately."""
    # Finish native-library initialization before accepting protocol requests.
    import inference.inference_engine as inference_engine  # noqa: F401
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    protocol_stdout = sys.stdout
    pending = queue.Queue()
    lock = threading.Lock()
    active = [None, threading.Event()]
    closing = threading.Event()
    def emit(payload):
        print(packed(payload), file=protocol_stdout, flush=True)
    emit(dict(event='ready'))
    def reader():
        try:
            for line in sys.stdin:
                try:
                    request = json.loads(line)
                    op = request.get('op')
                    with lock:
                        if op in ('run', 'close') or (op == 'cancel' and request.get('request_id') == active[0]):
                            active[1].set()
                        if op == 'run':
                            token = threading.Event()
                            active[:] = [request['request_id'], token]
                            pending.put((request, token))
                            emit(dict(event='queued', request_id=request['request_id']))
                        elif op == 'close':
                            break
                except (ValueError, KeyError, TypeError) as exc:
                    emit(dict(event='error', request_id=None, error=str(exc)))
        finally:
            closing.set()
            with lock:
                active[1].set()
            pending.put(None)
    threading.Thread(target=reader, daemon=True).start()
    service = ReplayService()
    try:
        while not closing.is_set():
            item = pending.get()
            if item is None:
                break
            request, token = item
            rid = request['request_id']
            if token.is_set():
                continue
            last_emit = [0.0]
            def progress(data):
                now = time.monotonic()
                if now-last_emit[0] >= .25:
                    emit(dict(event='progress', request_id=rid, **data))
                    last_emit[0] = now
            try:
                result = service.run(request, token.is_set, progress)
                if not token.is_set():
                    emit(result)
            except KeyboardInterrupt:
                emit(dict(event='cancelled', request_id=rid))
            except Exception as exc:
                emit(dict(event='error', request_id=rid, error=str(exc)))
    finally:
        service.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(serve())
