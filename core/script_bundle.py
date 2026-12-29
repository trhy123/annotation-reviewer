"""Build a portable analysis from an isolated snapshot. No GUI imports."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import math
import shutil
import tempfile

import numpy as np
import pandas as pd

from core.annotation_store import ResultStore, load_annotations
from core.boutlist_fields import annotation_metadata_with_points
from core.camera_solution import (analysis_camera_motion, editor_camera_frame_domain,
                                  freeze_camera_solution, normalize_camera_payload)
from core.markers import analysis_boundary, analysis_boundary_key
from core.reviewer_core import V5AnnotationSession, normalize_frame_ranges
from examples.analysis_example import reproduce
from examples.analysis_example.utils.backend import backend_provenance
from media.analysis_clock import analysis_window

DEFAULT_OUTPUTS = ('trajectories', 'summary', 'paths', 'events')
COLUMNS = ('frame', 'track_id', 'class', 'x', 'y', 'w', 'h', 'detected', 'confidence',
           'analysis_keep', 'analysis_duplicate_flag', 'repair_no_link_before', 'repair_no_link_after',
           'repair_segment_id', 'camera_motion_dx', 'camera_motion_dy', 'pose_json', 'pose_review')
META = ('inference_roi', 'pose_profiles', 'info_points', 'scale_calibration', 'scale_px_per_cm', 'camera_anchor_keyframes',
        'geometry_timeline', 'geometry_review_states', 'legacy_displacement_space', 'fps',
        'hive_x_px', 'hive_y_px', 'coordinate_format', 'frame_numbering', 'origin',
        'axis_origin', 'geometry_reference_frame', 'experiment_time', 'time_evidence')
TEMPLATE = Path(reproduce.__file__).resolve().parent


def _write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def _select(rows, config):
    mask = pd.Series(False, index=rows.index)
    for lo, hi in config['ranges']:
        mask |= rows.frame.between(lo, hi)
    if config['track_ids']:
        mask &= rows.track_id.astype(str).str.replace(r'^(-?\d+)\.0+$', r'\1', regex=True).isin(config['track_ids'])
    if config['classes']:
        mask &= rows['class'].isin(config['classes'])
    return rows.loc[mask]


def _metadata(meta, config):
    result = {k: meta[k] for k in META if meta.get(k) is not None}
    video = meta.get('info_video') or {}
    result['info_video'] = {k: video[k] for k in ('size', 'width', 'height', 'fps', 'frames', 'total_frames',
                            'geometry_timeline', 'frame_numbering') if k in video}
    points = meta.get('info_points') or {}
    result['info_points'] = {k: points[k] for k in ('markers', 'marker_types', 'marker_notes', 'hive_x_px', 'hive_y_px',
                             'axis_origin', 'hive_reference_frame', 'scale_px_per_cm', 'geometry_reference_frame') if k in points}
    # Keep the same disjoint intervals when the snapshot is opened again.
    info = result['info_points']
    markers = {k: v for k, v in (info.get('markers') or {}).items() if not analysis_boundary(k)}
    definitions = info.get('marker_types')
    if definitions is not None:
        definitions = [d for d in definitions if not analysis_boundary(d['key'])]
        info['marker_types'] = definitions
    for number, (start, end) in enumerate(config['ranges'], 1):
        for side, frame in [('start', start), ('end', end)]:
            key = analysis_boundary_key(side, number)
            if number == 1:
                result[key] = info[key] = frame
            else:
                markers[key] = frame
            if definitions is not None:
                definitions.append(dict(key=key, kind='frame', enabled=True, name=key))
    info['markers'] = markers
    result['info_events'] = []
    if 'events' in config['outputs']:
        for event in meta.get('info_events') or []:
            for a, b in config['ranges']:
                start, end = max(int(event['start']), a), min(int(event['end']), b)
                if start <= end:
                    item = dict(start=start, end=end, type=event['type'])
                    if event.get('ids'):
                        item['ids'] = list(event['ids'])
                    if event.get('event_kind') == 'interval':
                        item['event_kind'] = 'interval'
                    result['info_events'].append(item)
    result.update(has_reviewed=True, state='complete', raw_storage='omitted',
                  frame_numbering='decoded_order_1_based', coordinate_format='xywh_center_pixels')
    return result


def _history(path, history, config, check):
    """Compile data-only edits. Only selected coordinates ever enter the package."""
    from core.script_history import compile_history
    try:
        if config['mode'] == 'saves':
            from core.script_journal import compile_saves
            audit = compile_saves(history, config, check)
        else:
            audit = compile_history(history, config, _select, check)
    except InterruptedError:
        raise
    except Exception as exc:
        audit = dict(start={}, steps=[], unavailable=type(exc).__name__)
    audit['mode'] = config['mode']
    audit['command_format'] = 'annotation-box-delta/1'
    path.write_text(json.dumps(audit, ensure_ascii=False, allow_nan=False, separators=(',', ':')), encoding='utf-8')


@dataclass
class ScriptSnapshot:
    rows: pd.DataFrame
    metadata: dict
    ranges: list
    history: dict | None = None
    live_camera: tuple | None = None
    saved_source: tuple | None = None

    def export(self, destination, *, ranges=None, track_ids=(), classes=(), outputs=DEFAULT_OUTPUTS,
               mode='reviewed', interpolation='auto', include_extrapolated=False, reference=True,
               confirmed_fps=None, time_evidence='', inference=None, check=lambda: None):
        """Run on a worker with independent data. Destination must be new."""
        check()
        destination = Path(destination).expanduser().absolute()
        if destination.exists():
            raise FileExistsError(destination)
        if mode not in ('reviewed', 'history', 'saves'):
            raise ValueError('Unknown Script mode.')
        outputs = list(dict.fromkeys(outputs))
        if not outputs or set(outputs).difference(reproduce.OUTPUTS):
            raise ValueError('Select at least one supported output.')
        bounds = list(self.ranges if ranges is None else ranges)
        if not bounds or any(not (1 <= int(a) <= int(b)) or a != int(a) or b != int(b) for a, b in bounds):
            raise ValueError('Invalid frame ranges.')
        config = dict(schema=1, mode=mode, outputs=outputs, include_extrapolated=bool(include_extrapolated),
                      ranges=normalize_frame_ranges([(int(a), int(b)) for a,b in bounds]),
                      track_ids=sorted(set(map(str, track_ids))), classes=sorted(set(map(str, classes))))
        if mode == 'history':
            if interpolation not in ('auto', 'legacy', 'current'):
                raise ValueError('Unknown interpolation policy.')
            config['interpolation'] = interpolation
        rows = _select(self.rows, config).filter(items=COLUMNS).copy()
        if rows.empty:
            raise ValueError('No annotations in the selected scope.')
        meta = _metadata(self.metadata, config)
        proof = time_evidence.strip()
        if confirmed_fps is not None:
            if not proof or not math.isfinite(float(confirmed_fps)) or float(confirmed_fps) <= 0:
                raise ValueError('Confirm the original frame rate and provide timing evidence.')
            config['confirmed_fps'] = float(confirmed_fps)
        if proof:
            config['time_evidence'] = proof
        if meta.get('camera_anchor_keyframes'):
            camera = normalize_camera_payload(meta['camera_anchor_keyframes'])
            status = analysis_camera_motion(camera).solution_status
            config['camera_origin'] = status
            # Old databases stored observations only. Never silently replace a corrupt solution.
            if status == 'missing_saved_camera_solution' and any(
                    p is not None for slot in camera.get('keyframes', {}).values() for p in slot):
                total, verified = self.live_camera or (meta['info_video'].get('total_frames'), False)
                count, source = editor_camera_frame_domain(camera, total, meta, source_count_verified=verified,
                                                            frame_values=self.rows.frame.tolist())
                camera = freeze_camera_solution(camera, count, frame_count_source=source)
                config.update(camera_origin='reconstructed_from_anchors', camera_frame_source=source)
            elif status == 'invalid_saved_camera_solution':
                raise ValueError('Invalid saved Camera solution. Review and save Camera before export.')
            meta['camera_anchor_keyframes'] = camera
        backend = backend_provenance()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.ar-script-') as tmp:
            root = Path(tmp) / 'package'
            (root / 'inputs').mkdir(parents=True)
            (root / 'utils').mkdir()
            (root / 'LICENSES').mkdir()
            for name in ['reproduce.py', 'LICENSE', 'LICENSES/CC-BY-4.0.txt', 'THIRD_PARTY_NOTICES.md',
                         'utils/_release.json', *('utils/' + f for f in backend['files'])]:
                shutil.copyfile(TEMPLATE / name, root / name)
            requirements = (TEMPLATE / 'requirements.txt').read_text(encoding='utf-8').splitlines()
            (root / 'requirements.txt').write_text(''.join(s + '\n' for s in requirements if not s.startswith('pytest')), encoding='utf-8')
            _write(root / 'analysis_config.json', config)
            if inference:
                _write(root / 'inference_recipe.json', inference)
            with ResultStore(root / 'inputs/reviewed.sqlite', exclusive=True, finalize=True) as store:
                store.save(rows, metadata_values=meta, compact=True)
            check()
            if mode != 'reviewed':
                source = self.history if mode == 'history' else self.saved_source
                _history(root / 'inputs/history.json', source, config, check)
            (root / 'README.md').write_text(USAGE, encoding='utf-8')
            inputs = {p.relative_to(root).as_posix(): reproduce.digest(p) for p in sorted(root.rglob('*')) if p.is_file()}
            report, hashes = {}, {}
            if reference:
                ref = root / 'reference_results'
                report = reproduce.run(root, ref, check)
                hashes = {p.name: reproduce.digest(p) for p in sorted(ref.iterdir())}
            _write(root / 'manifest.json', dict(application='Annotation Reviewer', backend=backend['sha256'],
                   numpy=np.__version__, pandas=pd.__version__, inputs=inputs, reference=hashes))
            check()
            if destination.exists():
                raise FileExistsError(destination)
            if destination.suffix.lower() == '.zip':
                from zipfile import ZipFile, ZIP_DEFLATED
                archive = root.with_suffix('.zip')
                with ZipFile(archive, 'x', compression=ZIP_DEFLATED, compresslevel=1) as output:
                    for file in sorted(root.rglob('*')):
                        if file.is_file():
                            check()
                            with file.open('rb') as source, output.open(file.relative_to(root).as_posix(), 'w',
                                    force_zip64=file.stat().st_size >= 2**31) as target:
                                for block in iter(lambda: source.read(1024 * 1024), b''):
                                    check()
                                    target.write(block)
                check()
                root = archive
            if destination.exists():
                raise FileExistsError(destination)
            root.rename(destination)
        return report


def export_sqlite(source, destination, **options):
    """Headless API. Read a saved project without opening its source video."""
    include_history = options.get('mode') == 'history'
    rows, meta = load_annotations(Path(source), read_undo=include_history)
    if meta.get('has_reviewed') is False or rows.empty:
        raise ValueError('Open a reviewed annotation project first.')
    bounds = analysis_window(meta)
    session = V5AnnotationSession()
    session.metadata = annotation_metadata_with_points(dict(meta, **bounds))
    session.total_frames = int((meta.get('info_video') or {}).get('total_frames') or rows.frame.max())
    session._load_metadata_values()
    default = session.analysis_ranges() or [(1, session.total_frames)]
    archive = meta.get('_undo_state') or dict(prior_count=len(meta.get('_saved_history', [])))
    return ScriptSnapshot(rows, meta, default, archive,
                          saved_source=(Path(source), meta.get('save_revision', 0))).export(destination, **options)


USAGE = """# Annotation Reviewer Script

Open this folder with File > Script > Import and replay in Reviewer, or run the script below.
Only run scripts from trusted sources. Viewer import reads data without running package code.
Check quality.json for valid positions, time evidence, Camera origin and replay coverage.
Reference equality alone does not prove that positions or experimental time are valid.
If present, inference_recipe.json describes upstream settings and requires separate weights and video.

Use Python 3.11+ in a fresh environment. Open a terminal in this folder.

    python -m pip install -r requirements.txt
    python reproduce.py

With reference_results present, run python reproduce.py --verify to check input hashes
and compare regenerated files. Each run creates a new results folder.
Use the recorded NumPy and pandas versions in manifest.json for close comparisons.

The reviewed SQLite subset is authoritative. Source frames are one-based and ranges
are inclusive. IDs are grouped by class. Only consecutive valid points contribute
to path length. Speed uses verified experiment seconds. Blank values mean unavailable.
See quality.json for units, validity, skipped plots and any history audit.
Replay is optional. inputs/history.json stores ordered operations and exact box deltas.
Use python reproduce.py --apply-to START.sqlite with an exact matching initial state.
Only the exported scope is compared. Input databases are always read-only. In history mode, the exporter applies available editor commands
and saves ordered box changes. In saves mode it reverses the SQLite journal to a
consistent starting save and records forward changes.
Run python reproduce.py --save-step 2 to export the second save when present. Unsaved changes can
cause differences from the last save. The script never writes back to the project.

Reference verification and replay agreement are separate. In replay_report.json
check coverage, failed_steps, matches_reviewed and, for saves, matches_saved.
replay_differences.csv lists unmatched boxes on each side, including analysis_keep.
last_source_step is the last recorded change to that frame and ID, if known.
The comparison covers frame, class, ID, x/y/w/h and analysis_keep with multiplicity.
It cannot validate every editor operation, a missing history or a complete database.
Calibration and event settings use their final state. Changing output choices or
extrapolation in analysis_config.json requires a normal run without --verify.
Export a new package to change the scope or add omitted events.

Check marker labels, event types and calibration metadata before sharing.
Code is AGPL-3.0-only and instructions are CC BY 4.0. Data rights remain with their owners.
"""
