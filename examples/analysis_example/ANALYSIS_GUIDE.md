# Using the analysis example in your project

[Quick start](README.md) · [中文](ANALYSIS_GUIDE_zh.md)

Follow the quick start to generate the fixtures. Chapter 17 of the Reviewer manual covers metric definitions, assumptions and statistical design. This guide covers integration with your own scripts.

## Read one sample

Python 3.11 or later, with `python -m pip install -r requirements.txt` in the example directory, is sufficient. Run this snippet from that directory.

```python
from pathlib import Path
from utils import load_trajectory
from utils.backend import backend_provenance

rows = load_trajectory(Path("inputs/demo_geometry.sqlite"))
print(backend_provenance()["sha256"])
print(rows.attrs["time_available"], rows.attrs["time_verified"])
print(rows[["frame", "track_id", "analysis_time_s"]].head())
```

- `utils/readers.py` reads SQLite, plain CSV or registered CSV with its matching metadata JSON. Use `load_trajectory(csv_path, metadata_path)` for the pair. Keep files from one save together. The reader applies saved Camera, Scale, Origin and reference points without fitting. Routine analysis needs no video.
- Inspect the coordinate contract before choosing columns and thresholds. Keep px, planar cm and distances along one ruler separate. Preserve quality flags and measurement-domain exclusions through filtering. The `demo_geometry.py` checks compare admissible points, distances, elapsed time and areas with independently specified values.
- Use `analysis_time_s` when `time_available` is true. `time_verified` records the supporting evidence. A positive saved FPS can supply original-speed timing by assumption. PTS describe playback and a saved experiment-time mapping accounts for speed changes. Without a usable clock keep spatial and frame-based results.

## Analyze a batch

Each row in `boutlist.csv` names a unique sample and an annotation path relative to the list. Use the optional metadata column for paired CSV. Frame limits are inclusive. Set per-file `confirmed_fps`, `frame_origin`, `time_evidence` and `fps_override_reason` only when applicable. Check the sample manifest for the actual clock and overrides.

```bash
python analyze_samples.py --manifest boutlist.csv --config analysis_config.json --workers 2
python aggregate_statistics.py
```

Use `--workers 1` for diagnosis. To summarize a particular run, pass `--run-dir` with its printed path. Inspect `statistics/status.json` for the requested and included samples. For an incomplete run use `--allow-partial` to explicitly summarize successes and report omissions. Compare `track_summaries.csv`, `sample_means.csv` and `descriptive_summary.csv` before selecting an independent unit for inference.

## Maintain a copy

Keep your entry points, configuration and study-specific metrics outside `utils/`. Copy that directory as a unit along with the dependency list. On update, replace the entire directory, install any changed requirements and rerun the synthetic checks. `utils/_release.json` records the API and module hashes. Record the returned fingerprint with each run. The standalone wheel is optional and is for clients importing `ar_analysis_geometry` directly.

## Named keypoints

Use `load_trajectory` for SQLite or CSV with its metadata. Replace the bumblebee node identifiers with the original names for your skeleton. The wheel exposes the analysis functions in `ar_analysis_geometry.core.pose_analysis`. For raw rows supply the complete metadata for that video with `pose_points(rows, metadata=meta)`.

```python
from utils.readers import load_trajectory
from utils.pose_analysis import (
    pose_points, pose_samples, pose_axis, pose_bones, pose_angle,
    pose_trajectory, pose_quality, read_pose_layouts,
)

rows = load_trajectory("review.sqlite")
points = pose_points(rows, min_score=0.5, include_interpolated=False)
heading = pose_axis(points, "thorax", "head", min_length=20)
track = pose_trajectory(points, "thorax", space="registered", max_gap_s=0.1)
bones = pose_bones(points)
bend = pose_angle(points, "head", "thorax", "abdomen")
quality = pose_quality(points)
```

- `name` is the original identifier. `role` and `label` are the assigned role and display name. Pass `by_role=True` to track a role. Original edges and the Reviewer default arrow are used unless you pass `layouts=read_pose_layouts("settings.ini")` to `pose_points`. With no endpoint arguments, `pose_axis(points)` returns only skeletons with a defined arrow.
- `valid` checks observation, visibility, score and interpolation policy. Unscored manual points are allowed. `point_valid` also checks analysis intervals, exclusions, camera registration and each node's measurement domain. Rejected observations remain available for review. Extrapolated points require `include_extrapolated=True`.
- Axes, bones and joint angles default to original pixels (`source`). Trajectories default to stabilized pixels (`registered`). Use `metric` for a saved 2D calibration in centimetres or `ruler` for a 1D along-ruler trajectory. Pixel directions increase counterclockwise from image right. Metric directions use the calibrated axes. Joint angles span 0–180° at the middle point. The example 20 px threshold suppresses headings for short axes while retaining their lengths. Reliability flags cannot detect every reversed orientation.
- For multiple videos use `pose_samples({"A": rows_a, "B": rows_b})`. Each sample is calibrated separately before combining by `sample_id`. Step distance, speed and scalar acceleration use the stated `coordinate_unit` and seconds. Tracks break at identity changes, missing or duplicate frames, invalid points, repair boundaries and time gaps. Nominal FPS alone does not establish speed or acceleration. Inspect `time_verified` before interpreting results.
