"""Reproducible lab replay, cold/warm benchmark and compatibility check."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import time
import types

import numpy as np
import pandas as pd

from inference.inference_config import load_config
from inference.postprocess_lab import ReplayService, packed, signature


def result_rows(result):
    with contextlib.closing(sqlite3.connect(result['result_path'])) as db:
        return [json.loads(row[0]) for row in db.execute('SELECT data FROM preview_rows')]


def benchmark(record, output, start, end, preset='baseline', repeats=5, compare=False):
    import inference.inference_engine as engine
    config = load_config(record['config']['preset'], record['config']) if preset == 'baseline' else load_config(preset)
    output = Path(output) / time.strftime('benchmark-%Y%m%d-%H%M%S')
    output.mkdir(parents=True, exist_ok=False)
    request = dict(request_id=1, raw_cache=record['raw_cache'], video=record['video'],
                   config=config, output_root=str(output), mode='local', start=start, end=end)
    service = ReplayService()
    runs = []
    report = dict(video=record['video'], raw_cache=record['raw_cache'], config=config,
                  start=start, end=end, repeats=repeats, machine=platform.platform(),
                  python=sys.version, runs=runs, compatibility=None)
    try:
        for index in range(repeats+1):
            result = service.run(dict(request, request_id=index+1))
            digest = signature(result_rows(result))
            result['rows_sha256'] = digest
            runs.append(result)
            print(packed(dict(run=index, elapsed_s=result['elapsed_s'], timings=result['timings'],
                              rows=result['row_count'], hits=result['feature_hits'], misses=result['feature_misses'])), flush=True)
        report['warm_p95_s'] = float(np.percentile([r['elapsed_s'] for r in runs[1:]], 95))
        report['identical_repeats'] = len({r['rows_sha256'] for r in runs}) == 1
        if compare:
            if start != 1:
                raise ValueError('Compatibility check requires --start 1 to reproduce full-prefix state.')
            source = subprocess.check_output(['git', '-c', f'safe.directory={Path(__file__).parent.as_posix()}',
                'show', '559dc2b:detection_engine.py'], cwd=Path(__file__).parent).decode('utf-8-sig')
            old = types.ModuleType('pre_lab_engine')
            old.__file__ = str(Path(engine.__file__).parent.parent / 'inference_engine.py')
            exec(compile(source, '559dc2b:detection_engine.py', 'exec'), old.__dict__)
            metadata = service.inputs.metadata
            options = {key: metadata[key] for key in ('decode_backend','ffmpeg_path','ffprobe_path',
                       'ffmpeg_hwaccel','ffmpeg_video_codec','ffmpeg_threads') if key in metadata}
            baseline = old.BeeBehaviorAnalyzer('', {}, load_model=False, postprocess_config=config)
            previous = {key: os.environ.get(key) for key in ('DETECTION_MOTION_MAX_DIM','DETECTION_REID')}
            os.environ['DETECTION_MOTION_MAX_DIM'] = str(metadata.get('motion_max_dim', 480))
            os.environ['DETECTION_REID'] = str(metadata.get('reid', '0'))
            try:
                began = time.perf_counter()
                with contextlib.redirect_stdout(io.StringIO()):
                    rows, _, _ = baseline.process_video(str(Path(metadata['video_path'])),
                        replay_cache=record['raw_cache'], preview_end=runs[0]['compute_end'], show_progress=False, **options)
                report['baseline_elapsed_s'] = time.perf_counter()-began
                expected = engine._csv_dataframe([r for r in rows if start <= r['frame'] <= end]).reset_index(drop=True)
                actual = pd.DataFrame(result_rows(runs[0]))[engine.CSV_COLUMN_ORDER].reset_index(drop=True)
                pd.testing.assert_frame_equal(expected, actual, check_dtype=False, check_exact=True)
                report['compatibility'] = 'exact canonical row equality against 559dc2b'
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
    finally:
        service.close()
        (output/'benchmark.json').write_text(packed(report), encoding='utf-8')
    print(packed(dict(report=str(output/'benchmark.json'), warm_p95_s=report.get('warm_p95_s'),
                      compatibility=report.get('compatibility'))), flush=True)
    return report


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--audit', required=True)
    parser.add_argument('--video-index', type=int, default=0, help='Zero-based index in audit records.')
    parser.add_argument('--start', type=int, default=1)
    parser.add_argument('--end', type=int, default=500)
    parser.add_argument('--preset', default='baseline')
    parser.add_argument('--repeat', type=int, default=5)
    parser.add_argument('--compare', action='store_true')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    record = json.loads(Path(args.audit).read_text(encoding='utf-8'))['records'][args.video_index]
    benchmark(record, args.output, args.start, args.end, args.preset, args.repeat, args.compare)
