"""Decode EOF checks and resumable four-mechanism lab comparisons.

All output is new; reviewed annotations and inference caches remain read-only.
The comparison metrics are structural diagnostics, not identity accuracy.
"""
import argparse
import copy
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import contextlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from detection.detection_config import load_config
from detection.postprocess_lab import ReplayService, media_executable, packed
from detection.raw_detection_cache import read_metadata


def decode_eof(record):
    from detection.detection_engine import (_auto_ffmpeg_codec, _auto_ffmpeg_hwaccel,
        _ffmpeg_hwaccel_args, _ffmpeg_rawvideo_format_args, _hidden_subprocess_kwargs)
    started = time.perf_counter()
    metadata = read_metadata(record['raw_cache'])
    ffmpeg = media_executable(metadata.get('ffmpeg_path'), 'ffmpeg')
    ffprobe = media_executable(metadata.get('ffprobe_path'), 'ffprobe')
    requested_hw = metadata.get('ffmpeg_hwaccel', 'none')
    codec, source_codec = _auto_ffmpeg_codec(record['video'], metadata.get('ffmpeg_video_codec', 'auto'),
                                            requested_hw, ffmpeg, ffprobe)
    hw = _auto_ffmpeg_hwaccel(requested_hw, source_codec)
    command = [ffmpeg, '-hide_banner', '-loglevel', 'error', *_ffmpeg_hwaccel_args(hw)]
    if codec:
        command += ['-c:v', codec]
    command += ['-i', record['video'], '-map', '0:v:0', '-an', '-sn', '-dn',
                *_ffmpeg_rawvideo_format_args(hw), '-fps_mode', 'passthrough',
                '-progress', 'pipe:1', '-nostats', '-f', 'null', '-']
    process = subprocess.run(command, capture_output=True, timeout=900, **_hidden_subprocess_kwargs())
    frames = [int(line.split('=',1)[1]) for line in process.stdout.decode('utf-8', errors='replace').splitlines()
              if line.startswith('frame=')]
    actual = frames[-1] if frames else None
    return dict(video=record['video'], raw_cache=record['raw_cache'], nominal=metadata['total_frames'],
        cached=metadata['last_frame'], decoded_frames=actual, decoder_exit=process.returncode,
        cache_covers_decoded_eof=(process.returncode==0 and actual == metadata['last_frame']),
        missing_decoded_frames=max(0,actual-metadata['last_frame']) if actual is not None else None,
        stderr=process.stderr.decode('utf-8', errors='replace')[-4000:], elapsed_s=time.perf_counter()-started,
        command=command)


def mechanism_configs(baseline):
    original = load_config(overrides=baseline)
    strict = copy.deepcopy(original)
    strict['modules'].update(preserve_observed_boxes=True, conservative_assignment=True,
        position_hold=False, gap_interpolation=False, overlap_id_reuse=False,
        gap_recovery=False, general_relink=False, global_relink=False,
        drop_relink=False, dormant_static_relink=False, hornet_occlusion=False)
    configs = {'baseline': original, 'precision_no_recovery': strict}
    for label, switches in (
            ('precision_drop', dict(gap_recovery=True, drop_relink=True)),
            ('precision_static_occlusion', dict(gap_recovery=True, dormant_static_relink=True, hornet_occlusion=True))):
        config = copy.deepcopy(strict)
        config['modules'].update(switches)
        configs[label] = load_config(overrides=config)
    return configs


def diagnostics(result):
    with contextlib.closing(sqlite3.connect(result['result_path'])) as db:
        rows = [json.loads(r[0]) for r in db.execute('SELECT data FROM preview_rows')]
        events = [json.loads(r[0]) for r in db.execute('SELECT data FROM postprocess_events WHERE frame BETWEEN ? AND ?',
                                                      (result['start'], result['end']))]
    observed = [r for r in rows if r['detected']==1]
    unique = Counter((r['frame'],r.get('raw_det_index',-1)) for r in observed if r.get('raw_det_index',-1)>=0)
    stable = Counter((r['frame'],r['track_id']) for r in observed)
    return dict(observed_rows=len(observed), placeholder_rows=len(rows)-len(observed),
        repeated_observation_claims=sum(v-1 for v in unique.values() if v>1),
        repeated_stable_claims=sum(v-1 for v in stable.values() if v>1),
        association_routes=dict(Counter(e.get('route','unknown') for e in events)),
        gap_recoveries=sum(e.get('gap_frames',0)>0 for e in events),
        adjusted_observations=sum(e.get('coordinate_adjustment',0)>1e-6 for e in events),
        identity_accuracy=None)


def compare_clips(clips, root, split='tune'):
    service = ReplayService()
    try:
        for clip in clips:
            if clip['split'] != split:
                continue
            output = root / clip['clip_id']
            output.mkdir(parents=True, exist_ok=True)
            for name, config in mechanism_configs(clip['baseline_config']).items():
                summary = output / (name+'.json')
                if summary.exists():
                    print(packed(dict(clip=clip['clip_id'], variant=name, skipped_existing=True)), flush=True)
                    continue
                request = dict(request_id=clip['clip_id']+':'+name, raw_cache=clip['raw_cache'],
                    video=clip['video'], config=config, mode='local', start=clip['start'], end=clip['end'],
                    output_root=str(root / 'runs'))
                result = service.run(request)
                metrics = diagnostics(result)
                summary.write_text(packed(dict(clip=clip, result=result, diagnostics=metrics)), encoding='utf-8')
                print(packed(dict(clip=clip['clip_id'], variant=name, seconds=result['elapsed_s'], **metrics)), flush=True)
    finally:
        service.close()


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--audit', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--action', choices=['eof','ablation'], required=True)
    parser.add_argument('--split', choices=['tune','holdout'], default='tune')
    args = parser.parse_args()
    audit_path = Path(args.audit)
    root = Path(args.output)
    if args.action == 'eof':
        root = root / time.strftime('eof-%Y%m%d-%H%M%S')
        root.mkdir(parents=True, exist_ok=False)
        records = json.loads(audit_path.read_text(encoding='utf-8'))['records']
        results = []
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {executor.submit(decode_eof,r): r for r in records if r.get('state')!='complete' and 'error' not in r}
            for future in as_completed(futures):
                try:
                    result = future.result()
                except Exception as exc:
                    result = dict(video=futures[future]['video'], error=str(exc))
                results.append(result)
                (root/'eof.json').write_text(packed(results), encoding='utf-8')
                print(packed(result), flush=True)
    else:
        root.mkdir(parents=True, exist_ok=True)
        clips = json.loads(audit_path.with_name('clips.json').read_text(encoding='utf-8'))
        compare_clips(clips, root, args.split)
