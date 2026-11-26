"""Read-only Experiment 5 inventory and candidate-event screening.

Flags are review candidates, not ground truth or accuracy scores. No source is
modified. Run with --output pointing to an independent postprocess_lab folder.
"""
import argparse
from collections import Counter, defaultdict
import contextlib
import csv

from core.boutlist_fields import annotation_file_value
import hashlib
import json
from pathlib import Path
import random
import sys
import time

import numpy as np
import pandas as pd

from inference.raw_inference_cache import _connect_read, _metadata
from core.annotation_store import is_result_database, load_annotations, metadata as project_metadata


def sha256(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as source:
        for chunk in iter(lambda: source.read(4*1024*1024), b''):
            value.update(chunk)
    return value.hexdigest()


def screen(csv_path, raw, last, fps):
    result = load_annotations(csv_path)[0] if is_result_database(csv_path) else pd.read_csv(csv_path)
    outside = int((result.frame > last).sum())
    result = result[result.frame.between(1, last)].copy()
    observed = result[result.detected.eq(1)].sort_values(['track_id', 'frame']).copy()
    events = []
    counts = {}

    def flag(name, table, mask, score):
        candidates = table.loc[mask, ['frame', 'track_id']].copy()
        candidates['score'] = score.loc[mask] if isinstance(score, pd.Series) else score
        counts[name] = len(candidates)
        for row in candidates.nlargest(100, 'score').itertuples(index=False):
            events.append(dict(kind=name, frame=int(row.frame), track_id=int(row.track_id), score=float(row.score)))

    # Integrate per-frame estimated camera motion so gaps use the full displacement.
    motion = result.groupby('frame')[['camera_motion_dx', 'camera_motion_dy']].first()
    motion = motion.reindex(range(1, last+1)).fillna(0).cumsum()
    observed['cx'] = observed.x - observed.frame.map(motion.camera_motion_dx)
    observed['cy'] = observed.y - observed.frame.map(motion.camera_motion_dy)
    grouped = observed.groupby('track_id', sort=False)
    dx, dy = grouped.cx.diff(), grouped.cy.diff()
    gap = grouped.frame.diff()
    size = np.sqrt((observed.w*observed.h).clip(lower=1))
    distance = np.hypot(dx, dy)/size
    flag('large_adjacent_displacement', observed, gap.eq(1) & distance.gt(1), distance)
    prior_x, prior_y = dx.groupby(observed.track_id).shift(), dy.groupby(observed.track_id).shift()
    cosine = (dx*prior_x+dy*prior_y)/(np.hypot(dx,dy)*np.hypot(prior_x,prior_y)).replace(0, np.nan)
    zigzag = gap.eq(1) & gap.groupby(observed.track_id).shift().eq(1) & distance.gt(.5) & cosine.lt(-.7)
    flag('back_and_forth', observed, zigzag, distance)
    flag('long_gap_identity', observed, gap.gt(.5*fps), gap/fps)
    flag('same_frame_stable_conflict', observed, observed.duplicated(['frame','track_id'], keep=False), 1.)
    valid_raw = observed.raw_track_id.ge(0)
    flag('same_frame_raw_identity_conflict', observed,
         valid_raw & observed.duplicated(['frame','raw_track_id'], keep=False), 1.)
    flag('identical_observed_geometry', observed,
         observed.duplicated(['frame','x','y','w','h'], keep=False), 1.)
    # Join only unique upstream tracker keys. Original CSV lacks det_index;
    # duplicated/missing keys cannot establish exact provenance.
    unique = raw[raw.raw_track_id.notna() & ~raw.duplicated(['frame','raw_track_id'], keep=False)]
    paired = observed.merge(unique, on=['frame','raw_track_id'], suffixes=('', '_raw'), how='inner')
    offset = np.hypot(paired.x-paired.x_raw, paired.y-paired.y_raw)
    flag('observed_center_shift_over_1px', paired, offset.gt(1), offset)
    counts['unpaired_observed_rows'] = len(observed)-len(paired)
    counts['placeholder_rows'] = int(result.detected.eq(0).sum())
    counts['observed_rows'] = len(observed)
    counts['csv_rows_outside_cache'] = outside
    return counts, events


def choose_clips(records, count=24, seed=42):
    """Seeded session-disjoint split, round-robin condition/FPS/density strata."""
    rng = random.Random(seed)
    eligible = [r for r in records if r.get('last_frame', 0) >= int(10*r.get('fps', 1)) and 'error' not in r]
    densities = sorted(r['density'] for r in eligible)
    if not eligible:
        return []
    midpoint = densities[len(densities)//2]
    strata = defaultdict(list)
    for record in eligible:
        key = (record['condition'], round(record['fps']), record['density'] > midpoint)
        strata[key].append(record)
    for values in strata.values():
        rng.shuffle(values)
    keys = sorted(strata)
    rng.shuffle(keys)
    sessions = {}
    chosen = []
    sizes = Counter()
    while any(strata.values()) and len(chosen) < count:
        for key in keys:
            if not strata[key] or len(chosen) >= count:
                continue
            record = strata[key].pop()
            session = record['session']
            split = sessions.get(session)
            if split is None:
                split = 'tune' if sizes['tune'] <= sizes['holdout'] else 'holdout'
            if sizes[split] >= count//2:
                continue
            sessions[session] = split
            sizes[split] += 1
            duration = round(record['fps']*10)
            anomaly = sizes[split] % 2 == 1
            candidates = [e for e in record['events'] if e['kind'] in ('back_and_forth', 'long_gap_identity', 'large_adjacent_displacement')]
            center = rng.choice(candidates)['frame'] if anomaly and candidates else rng.randint(1, record['last_frame'])
            start = max(1, min(center-duration//2, record['last_frame']-duration+1))
            chosen.append(dict(clip_id=f'clip-{len(chosen)+1:02d}', split=split,
                session=session, condition=record['condition'], fps=record['fps'], density=record['density'],
                selection='anomaly' if anomaly and candidates else 'seeded_normal',
                video=record['video'], raw_cache=record['raw_cache'], baseline_csv=record['csv'],
                baseline_config=record['config'], start=start, end=start+duration-1,
                review_state='unreviewed', identities=[]))
    return chosen


def audit(boutlist, output):
    started = time.perf_counter()
    initial_bout_hash = sha256(boutlist)
    with Path(boutlist).open(encoding='utf-8-sig', newline='') as source:
        source_rows = list(csv.DictReader(source))
    videos = defaultdict(list)
    for row in source_rows:
        if row.get('origin_video_file', '').strip():
            videos[str(Path(row['origin_video_file']).resolve())].append(row)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    records = []
    hashes = {}
    for number, (video, bout_rows) in enumerate(sorted(videos.items()), 1):
        record = dict(video=video, bout_rows=len(bout_rows))
        try:
            annotation_paths = {path for row in bout_rows if (path := annotation_file_value(row))}
            if len(annotation_paths) != 1:
                raise ValueError(f'Expected one reviewed result per video, found {len(annotation_paths)}')
            reviewed_path = Path(next(iter(annotation_paths)))
            if not reviewed_path.is_absolute():
                bases = (Path(boutlist).parent, Path(boutlist).parent/'annotation-reviewer-main')
                resolved = [(base/reviewed_path).resolve() for base in bases]
                existing = list(dict.fromkeys(path for path in resolved if path.is_file()))
                reviewed_path = existing[0] if len(existing)==1 else resolved[0]
            target = Path(video)
            # Reviewed CSVs may have been saved elsewhere and have no sidecar.
            # Baseline must use the raw cache's original generated companion.
            if is_result_database(reviewed_path) and project_metadata(reviewed_path).get('raw_storage') == 'embedded':
                raw_path = csv_path = reviewed_path
                sidecar = project_metadata(reviewed_path)
            else:
                cache_root = target.parent.parent / 'csv'
                candidates = list(cache_root.rglob(target.stem + '_*.raw.sqlite'))
                if len(candidates) != 1:
                    raise ValueError(f'Expected one original raw cache, found {len(candidates)}')
                raw_path = candidates[0]
                csv_path = raw_path.with_name(raw_path.name.removesuffix('.raw.sqlite')+'.sqlite')
                if not csv_path.is_file(): csv_path = csv_path.with_suffix('.csv')
                sidecar = project_metadata(csv_path) if is_result_database(csv_path) else json.loads(csv_path.with_suffix('.metadata.json').read_text(encoding='utf-8-sig'))
            with contextlib.closing(_connect_read(raw_path)) as db:
                metadata = _metadata(db)
                integrity = db.execute('PRAGMA quick_check').fetchone()[0]
                frame_count, first, last = db.execute('SELECT count(*),min(frame),max(frame) FROM frames').fetchone()
                raw = pd.read_sql_query('SELECT frame,det_index,raw_track_id,x,y,w,h FROM raw_detections', db)
            original = Path(metadata['video_path'])
            if not target.is_file() or not original.is_file():
                raise ValueError('Missing source/copy; content identity cannot be verified')
            for path in (target, original):
                if str(path) not in hashes:
                    hashes[str(path)] = sha256(path)
            identity = hashes[str(original)] == hashes[str(target)]
            fingerprint = metadata.get('video_fingerprint', {})
            original_stat = original.stat()
            original_unchanged = (not fingerprint or (original_stat.st_size == fingerprint['size']
                                  and original_stat.st_mtime_ns == fingerprint['mtime_ns']))
            if not identity or not original_unchanged:
                raise ValueError('Source identity/fingerprint mismatch')
            fps = float(metadata.get('source_fps') or metadata['fps'])
            counts, events = screen(csv_path, raw, last, fps)
            record.update(csv=str(csv_path), raw_cache=str(raw_path), config=sidecar['postprocess_config'],
                reviewed_csv=str(reviewed_path), reviewed_csv_exists=reviewed_path.is_file(),
                reviewed_csv_is_baseline=reviewed_path.resolve()==csv_path.resolve(),
                state=metadata['state'], first_frame=first, last_frame=last, frame_count=frame_count,
                nominal_total_frames=metadata['total_frames'], raw_rows=len(raw), fps=fps,
                density=len(raw)/frame_count, sqlite_integrity=integrity,
                continuous=first == 1 and last == frame_count, source_sha256=hashes[video],
                relocated=original.resolve()!=target.resolve(), source_identity_verified=identity,
                csv_sha256=sha256(csv_path), raw_sha256=sha256(raw_path),
                session=bout_rows[0]['colony']+':'+bout_rows[0]['session_id'],
                condition=bout_rows[0]['condition'], counts=counts, events=events,
                decoded_eof=None, verified_labels_are_identity_ground_truth=False)
        except Exception as exc:
            record['error'] = str(exc)
        records.append(record)
        print(json.dumps(dict(video_index=number, total=len(videos), error=record.get('error')), ensure_ascii=False), flush=True)
    result = dict(boutlist=str(boutlist), boutlist_sha256=initial_bout_hash,
        boutlist_changed_during_audit=initial_bout_hash != sha256(boutlist), seed=42,
        source_rows=len(source_rows), video_rows=sum(map(len,videos.values())), unique_videos=len(videos),
        elapsed_s=time.perf_counter()-started, records=records,
        limitations=['Screening flags are not confirmed errors.',
            'Original CSV has no detection ordinal; repeated upstream IDs cannot be attributed exactly.',
            'Actual decoded EOF and representative identity review are separate validation steps.'])
    (output/'audit.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    (output/'clips.json').write_text(json.dumps(choose_clips(records), ensure_ascii=False, indent=2), encoding='utf-8')
    return result


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--boutlist', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    destination = Path(args.output)
    if destination.name.lower() != 'inference.postprocess_lab' and 'inference.postprocess_lab' not in [p.name.lower() for p in destination.parents]:
        parser.error('Output must be in the independent postprocess_lab directory.')
    audit(args.boutlist, destination / time.strftime('audit-%Y%m%d-%H%M%S'))
