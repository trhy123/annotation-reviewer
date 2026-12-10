"""Reproducible CPU-only synthetic timing, not a Windows/UI FPS benchmark.

Run from repository root:
    python tests/benchmark_trail_raster.py --counts 100 1500 6000 --repeats 5

No decoding, dictionary-to-ribbon conversion, Qt upload/paint, compositor BGR
blend or video export is included. No old OpenCV timing is inferred.
"""
from __future__ import annotations

import argparse
import datetime
import json
from pathlib import Path
import platform
import statistics
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rendering.trail_ribbon import RENDERER_SCHEMA, make_ribbon
from rendering.qt_trail_raster import rasterize_ribbons_roi, _workspace


def fixture(count, near_width, far_width):
    t = np.linspace(0., 1., count + 1)
    points = np.column_stack((80. + 1760. * t, 540. + 220. * np.sin(2. * np.pi * t)))
    widths = near_width + (far_width - near_width) * t
    rgba = np.tile([1., .55, 0., .5], (count + 1, 1))
    ages = 1. - t
    lengths = np.linalg.norm(np.diff(points, axis=0), axis=1)
    return make_ribbon(('synthetic', 'before'), np.column_stack((points[:-1], points[1:])),
        rgba[:-1], rgba[1:], np.column_stack((widths[:-1], widths[1:])),
        np.column_stack((ages[:-1], ages[1:])), np.r_[0., np.cumsum(lengths)[:-1]],
        np.zeros(count, np.uint8))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts', nargs='+', type=int, default=[100, 1500, 6000])
    parser.add_argument('--repeats', type=int, default=5)
    parser.add_argument('--near-width', type=float, default=8.)
    parser.add_argument('--far-width', type=float, default=2.)
    args = parser.parse_args()
    if args.repeats < 1 or min(args.counts) < 1:
        parser.error('Positive counts and repeats are required')
    report = dict(renderer_schema=RENDERER_SCHEMA,
        timestamp_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        platform=platform.platform(), python=platform.python_version(), numpy=np.__version__,
        output_size=[1920, 1080], near_width=args.near_width, far_width=args.far_width,
        requested_supersample=2, entity_count=1, alpha=.5,
        measurements='CPU ROI rasterization only; one warmup before each measurement group',
        excluded=['Qt painting/upload', 'decode', 'BGR composition', 'dictionary conversion', 'export encoding'],
        original_opencv_baseline_measured=False,
        original_opencv_baseline_note='Not available in the benchmark environment; do not infer speedup versus original application',
        cases=[])
    for count in args.counts:
        batches = [fixture(count, args.near_width, args.far_width)]
        rasterize_ribbons_roi(batches, (1920, 1080))
        elapsed = []
        for _ in range(args.repeats):
            start = time.perf_counter()
            layer = rasterize_ribbons_roi(batches, (1920, 1080))
            elapsed.append((time.perf_counter() - start) * 1000.)
        workspace = _workspace()
        report['cases'].append(dict(segments=count, elapsed_ms=elapsed,
            median_ms=statistics.median(elapsed), minimum_ms=min(elapsed), maximum_ms=max(elapsed),
            output_roi_bounds=list(layer.bounds), output_roi_bytes=layer.rgba.nbytes,
            reusable_workspace_bytes=sum(a.nbytes for a in (workspace.age, workspace.rgba, workspace.order)),
            memory_note='Array byte counts only, excluding temporary arrays and process overhead; not peak RSS'))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
