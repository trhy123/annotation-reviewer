# 22 Output data and scientific analysis

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

This chapter explains how to turn saved annotations into analysis results that can be checked and compared. Start with the question and unit of observation, then verify timing and coordinates. Resolve identity errors, gaps, and measurement noise before choosing metrics. The accompanying example uses synthetic trajectories and can serve as a starting point for an analysis project.

## 22.1 Define the question and unit of comparison

**From a box to a measurement.** Suppose frame 15 and ID 7 have `x=100, y=40, w=20, h=10`. Check **Current frame**, save the project and export CSV from the same state. Look up `frame=15` and `track_id=7` in both outputs. The center is `(100,40)` and the upper-left corner is `(90,35)`. A next center at `(103,44)` gives a displacement of 5 px. Check time, continuity and eligibility before deriving speed. For thorax motion, use that named point. These values illustrate the calculation.

A trajectory can describe activity, changes in movement state, use of space, or when individuals approach one another. Write down what you will compare, how you will align observations, which time window you will use, and what counts as adequate observation. For example, a more active group may move more often or move faster when active. Use time spent moving and speed while moving to distinguish these possibilities, and interpret both in light of observation coverage. See [Video Ch. 9, Lesson 03 · 03:16](https://www.youtube.com/watch?v=X7lOxtVTfMk&t=196s).

Decide whether the statistical unit is the animal, trial, enclosure, or another unit independently assigned to treatment. One annotation file can contain several **IDs**, and one animal can appear in several files or several tracks within a file. Record those relationships in a manifest and account for repeated observations of the same animal. Use positions and sliding windows to compute features, then determine sample size from the study design.

Keep the original records, reviewed annotations, analysis configuration, and outputs from each run. Validate the method on a small set of samples before running a batch. Record why observations are unavailable, excluded, or too short, so that incomplete data can be distinguished from an observed absence of behavior.

## 22.2 Verify inputs and analysis conventions

### 22.2.1 Data stored in annotation files

Use reviewed SQLite annotations when available. Manually tracked annotations and reviewed model outputs use the same structure. A row represents one annotation in one image. Use `frame` to locate the image and `track_id` to group positions. One image can contain multiple objects or duplicate rows for the same ID that require review. In analyses spanning multiple videos, assign each segment a sample identifier in the manifest. See [Data Fields](A_Glossary_and_Shortcuts.md#a3-data-fields) for field meanings and provenance. See [Video Ch. 7, Lesson 29 · 49:08](https://www.youtube.com/watch?v=GOuwlBghwIk&t=2948s).

| Data | Storage |
| --- | --- |
| SQLite annotation rows | Relational data in `reviewed_detections`. Core columns include `frame`, `track_id`, `class`, `x`, `y`, `w`, and `h`. The first coordinate pair is the box center and the second is its width and height, all in original-image pixels. Additional columns such as `x_cm` and `y_cm` depend on the saved project. |
| SQLite metadata | The `metadata(key, value)` table stores a key and a JSON value on each row. Decode the JSON before using the value. `columns` lists the saved columns, `json_columns` identifies columns containing JSON, and `json_value_columns` identifies entire columns encoded as JSON values. |
| SQLite events and history | Read `info_events` in metadata when present. **Events** are also stored in `events(position, event_json)` in `position` order. **History**, undo data, and raw detections can have separate storage. For trajectory analysis, read the saved results in `reviewed_detections`. |
| CSV trajectory columns | Comma-separated UTF-8 text with a header row and an optional BOM. **Box** and trajectory fields have the same meaning as in SQLite. Convert numeric values explicitly and handle empty cells as missing. |
| CSV metadata | The current exporter writes available items such as `info_video`, `info_points`, `info_events`, `scale_calibration`, and `camera_anchor_keyframes` as JSON cells in the first data row. It writes the complete metadata to the matching `<name>.metadata.json` file. The reader prefers valid embedded values when the same key occurs in both places. |

Inspect the SQLite schema with `PRAGMA table_info(reviewed_detections)`. The current annotation format uses `PRAGMA application_id` of `0x41524755` and `PRAGMA user_version` of `1`. Check that `metadata.columns` lists the required fields and that the project contains reviewed rows. `_review_uid` identifies individual records internally, and `_row_order` preserves the order within each frame. Reconstruct trajectories using the project identifier, `track_id`, and original `frame`.

Use `info_video` for dimensions and FPS, `info_points` for analysis windows and markers, `info_events` for events, and `scale_calibration` and `camera_anchor_keyframes` to review calibration and camera compensation. Use a CSV parser that handles commas and quoting, including quoted JSON. A CSV with only trajectory columns still supports pixel-based analysis. Obtain additional metadata from the companion file, video, or **Boutlist**. Keep companion files when archiving or sharing exports, including empty exports.

SQLite and CSV use one pipeline that reads final geometry results. **Click uncertainty**, least-squares fitting, model selection and Camera solving belong to Reviewer. **Apply selection** followed by Save/Save as stores final Scale parameters, diagnostics and per-picture Camera transforms. Analysis validates and applies those saved results; it does not solve again from rulers or anchors. Original observations remain available for later editing in the Reviewer.

Inspect `metric_coordinate_contract` for Scale and Camera fingerprints, reference frames, assumptions, domains and timing. Apply and save a complete calibration in Reviewer before computing centimetre metrics.

### 22.2.2 Read and analyze the data in Python

This Python standard-library example reads an annotation file and computes path length in pixels, observed duration, and mean speed for each trajectory. Choose a reviewed file and confirm the analysis window and timing. It uses box centers and accumulates intervals only between consecutive frames with valid positions at both ends. **Review** duplicate frame numbers before choosing a record to include. The example reads one file, so that file identifies the project. This introductory example is for raw pixels in a fixed-camera clip with verified original speed and constant frame rate. It respects explicit `analysis_keep` exclusions. For registered geometry, identity/repair constraints, or VFR, use the shared Reader in §22.5 instead of extending this minimal reader. See [Video Ch. 8, Lesson 20 · 30:58](https://www.youtube.com/watch?v=PBQZhfKY66g&t=1858s).

```python
import csv
import json
import math
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

TRACK_COLUMNS = ("frame", "track_id", "x", "y")
CSV_METADATA = (
    "info_video", "info_points", "info_events", "scale_calibration",
    "camera_anchor_keyframes", "annotation_reviewer_metadata",
    "manual_binding_ignored_ranges", "manual_binding_manual_only_ranges",
)


def read_annotations(filename):
    path = Path(filename)
    if path.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("BEGIN")
            if (db.execute("PRAGMA application_id").fetchone()[0] != 0x41524755
                    or db.execute("PRAGMA user_version").fetchone()[0] != 1):
                raise ValueError("Verify the annotation database type and version")
            metadata = {
                key: json.loads(value)
                for key, value in db.execute("SELECT key, value FROM metadata")
            }
            if (metadata.get("has_reviewed") is False
                    or not set(TRACK_COLUMNS).issubset(metadata.get("columns", []))):
                raise ValueError("Saved trajectory columns are missing")
            db.row_factory = sqlite3.Row
            columns = {r[1] for r in db.execute("PRAGMA table_info(reviewed_detections)")}
            keep = "analysis_keep" if "analysis_keep" in columns else "1 AS analysis_keep"
            query = f"""
                SELECT frame, track_id, x, y, {keep}
                FROM reviewed_detections
                ORDER BY frame, _row_order
            """
            rows = [dict(row) for row in db.execute(query)]
        return rows, metadata

    if path.suffix.lower() != ".csv":
        raise ValueError("Choose a SQLite or CSV annotation file")
    sidecar = path.with_suffix(".metadata.json")
    metadata = {}
    if sidecar.exists():
        metadata = json.loads(sidecar.read_text(encoding="utf-8-sig"))
        if not isinstance(metadata, dict):
            raise ValueError("CSV companion metadata must be a JSON object")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not set(TRACK_COLUMNS).issubset(reader.fieldnames or ()):
            raise ValueError("Trajectory columns are missing from the CSV")
        rows = list(reader)
    for key in CSV_METADATA:
        for row in rows:
            text = (row.get(key) or "").strip()
            if text:
                try:
                    metadata[key] = json.loads(text)
                except ValueError:
                    continue
                break
    return rows, metadata


def keep_observation(row):
    value = row.get("analysis_keep")
    if str(value).strip().lower() in ("false", "no"):
        return False
    try:
        return float(value) != 0.0
    except (TypeError, ValueError):
        return True


def summarize_motion(rows, confirmed_fps, first_frame, last_frame):
    if not math.isfinite(confirmed_fps) or confirmed_fps <= 0:
        raise ValueError("Verify the original speed and constant frame rate first")
    tracks = defaultdict(dict)
    for row in rows:
        frame = float(row["frame"])
        if not frame.is_integer() or frame < 1:
            raise ValueError("Frame numbers must be positive integers")
        frame = int(frame)
        if not first_frame <= frame <= last_frame:
            continue
        track_id = "" if row["track_id"] is None else str(row["track_id"]).strip()
        if not track_id:
            raise ValueError(f"Missing ID in frame {frame}")
        track = tracks[track_id]
        if frame in track:
            raise ValueError(f"Duplicate annotation for track {track_id} in frame {frame}")
        if not keep_observation(row):
            track[frame] = None
            continue
        try:
            point = (float(row["x"]), float(row["y"]))
        except (TypeError, ValueError):
            point = (math.nan, math.nan)
        track[frame] = point if all(map(math.isfinite, point)) else None

    for track_id, positions in tracks.items():
        points = sorted(positions.items())
        steps = [
            math.dist(a, b)
            for (f0, a), (f1, b) in zip(points, points[1:])
            if f1 == f0 + 1 and a is not None and b is not None
        ]
        elapsed = len(steps) / confirmed_fps
        distance = math.fsum(steps) if steps else None
        speed = distance / elapsed if steps else None
        yield track_id, elapsed, distance, speed


rows, metadata = read_annotations("inputs/demo_gap.sqlite")
# The synthetic sample has a verified 10 fps rate and a planned window of frames 1–12.
for result in summarize_motion(rows, confirmed_fps=10, first_frame=1, last_frame=12):
    print(result)
```

For track `1` in the example, the observed duration is 0.5 s, the path length is 20 px, and the mean speed is 40 px/s. Use `inputs/demo_pause.csv` to check the CSV reader. In your own program, take a candidate window from `info_points` and verify it against your records. For variable-frame-rate material, obtain time differences from the timestamps of the corresponding images. Preserve the original ID text when grouping. When combining sources, check whether forms such as `1` and `1.0` refer to the same identity. For a large file, select only the columns and frame range you need in SQL, or read batches. In a batched calculation, carry the previous frame, time, and position status for each track across batch boundaries.

### 22.2.3 Time and analysis windows

Read saved timing evidence first. Consult the video or synchronization record when evidence is missing or editing, speed changes or subsampling need review. See [Video Ch. 8, Lesson 17 · 26:42](https://www.youtube.com/watch?v=PBQZhfKY66g&t=1602s).

Record the planned observation window and valid observations separately. A sequence of $N$ positions has $N-1$ intervals between the first and last position. If the method includes the final frame's exposure, define the time supported by that frame consistently. Retain frame numbers and the original time basis. Derive relative times for plots or event alignment so the source frames remain easy to locate.

### 22.2.4 Coordinates and reference systems

Establish whether a position represents the box centre or a body landmark. Distinguish raw source pixels, Camera-registered pixels, Origin-relative pixels and centimetres. Camera may be disabled for a fixed camera; use fixed scene features to verify registration when it moves. See [Scale](13_Scale_Operations.md), [Camera](14_Camera_Operations.md) and [Markers](15_Markers_and_Events_Operations.md). Match axes, units, origins and measurement domains before comparing results.

#### 22.2.4.1 Read data and check the contract

Read SQLite through the shared backend. To exchange registered coordinates, select Registered metric CSV (*.csv) in **Save as** and retain the matching `.metadata.json`. The reader verifies the snapshot, contract ID and Camera, Scale and Marker evidence. The `registered_origin` coordinates are relative to Origin. Compare markers, axes, reference frames, domains and fingerprints before merging.

**Ruler-based 2D** calibrations can store a reference-image axis definition in `scale_calibration.plane_axes`, including its definition frame, pixel location and positive X tangent. The saved `matrix_px_to_cm` already incorporates that orientation. Registered CSV and the shared reader use this final matrix. **Match** the saved axes before combining X/Y, bearings or signed components. Origin still sets the zero point.

Raw x/y are source box centres. `registered_x_px/registered_y_px` are stable image positions; `origin_relative_x_px/origin_relative_y_px` use Origin as zero. Metric coordinates follow the same Camera→Scale→Origin chain. Model quality and mathematical validity are distinct.

#### 22.2.4.2 Saved calibration and analysis boundaries

Analysis uses saved parameters. Verify the domain and assumptions for Uniform, Affine, Homography and **Local field**. For one-dimensional analysis, select **Ruler 1D** and save the `1d_only` intent. If the calibration is unavailable, check and save it in Reviewer before analyzing that sample.

For longitudinal evidence, check ticks and measured lengths in **Review Scale**. If assuming equal transverse scale at the first tick, verify that assumption before choosing **Apply selection**. Supply missing ticks and actual interval lengths. Direction-only bars can omit lengths. Save the final 2-D parameters before analysis.

| Saved item | Analysis responsibility |
|---|---|
| `scale_calibration.fit_result_version`, model and final matrix/ruler coefficients/field parameters | Validate and directly evaluate the double-precision result; no least-squares call |
| Measurement **ROI**, transverse assumption, click uncertainty, fit residuals, holdouts and raw evidence | Interpret provenance, quality and domain; no new model selection |
| `camera_anchor_keyframes.resolved_motion` | Verify evidence binding, complete-solution hash and matrix-payload hash; index stored transforms and quality by source-picture number |
| Raw anchors and ruler clicks with frame/PTS provenance | Retain for later Reviewer edits; not analysis-time solver inputs |
| Exact source PTS and source identity | Determine playback intervals. Label the constant-rate assumption when only FPS is available |

An enabled Camera with a missing, corrupt or stale saved solution cannot silently become a newly fitted result or a valid identity transform. Those frames have no registered centimetres. Explicit Camera Off for a stationary source is a valid identity assumption.

Changing a Camera model does not necessarily invalidate **Scale**: when the calibration is explicitly defined in one fixed source picture, that picture's pixel-to-cm map is unchanged; Camera changes how other pictures are registered to it. Record the binding basis. Multi-picture or ambiguous evidence still needs re-registration and review. No invalid Camera frame becomes valid through this exception.

#### 22.2.4.3 Determine which metrics are supported

Check `coordinate_dimension`, `coordinate_unit`, `metric_status` and `metric_quality`:

| Dimension and unit | Data and supported metrics |
|---|---|
| `2d`, `cm` | `registered_x_cm/registered_y_cm`; distance, 2-D direction, area and Voronoi require the same valid 2-D contract |
| `1d`, `cm_along_ruler` | `registered_ruler_s_cm`, normalized by the reader to `ruler_s_cm`; along-ruler positions, signed displacement, absolute steps, speed, path length, reversals and interval duration; no 2-D area, bearing or transverse distance |
| `pixel` | Registered or raw pixels; declare the actual space and unit and do not pool with centimetres |

`ruler_datum` identifies whether the ruler zero is Origin's projection or the first tick. Group 1-D tracks by class and ID. A reversal compares two consecutive admitted along-ruler steps. `reversal_pairs` counts these opportunities; leave `reversals` missing when none exist, not zero. Mean speed is the sum of valid steps with reliable time divided by their total duration; leave it missing if there are no valid steps. `metric_status=valid` is valid within the declared domain; `extrapolated` is calculable outside that domain; do not treat `camera_unregistered`, `scale_invalid` or similar states as valid metric coordinates. `metric_quality`, e.g. `conditional_plane`, `exploratory_local_field`, describes assumptions/evidence, not a blanket exclusion rule.

#### 22.2.4.4 Compare strict and extrapolated analysis

The SQLite reader follows the saved area policy. **Expanded canvas** automatically includes registered annotations and reference points where the mapping remains valid, using the fitted parameters as saved. **Video coverage**, **Current view** and **Custom area** keep their selected bounds. Registration failures, projection singularities and folds in a **Local field** still limit the usable area. **Ruler 1D** provides along-ruler positions only. The default includes valid points in the effective domain. Set `include_extrapolated=True` to compare results with additional calculable points still marked `extrapolated`. Follow §22.5.1 to install the example and generate the samples. Run this code in the example directory.

~~~python
from pathlib import Path
from utils.readers import read_sqlite, read_csv

path = Path("inputs/demo_geometry.sqlite")
strict = read_sqlite(path)
expanded = read_sqlite(path, include_extrapolated=True)
for result in (strict, expanded):
    print(result.attrs.get("analysis_geometry_qc"))
    print(result.attrs.get("time_basis"), result.attrs.get("time_verified"))
    if "ruler_s_cm" in result:
        print(result[["frame", "ruler_s_cm", "ruler_distance_cm", "ruler_velocity_cm_s"]].head())
    else:
        print(result.loc[result.point_valid, ["frame", "track_id", "x", "y"]].head())
# Read CSV with its matching metadata JSON:
# read_csv(Path("inputs/demo_geometry.csv"))
~~~

Record original/effective fingerprints, assumption source, extrapolation counts and admission denominators. Inspect coordinate differences by project, interval and metric, not just means. Keep derived and source results in separate directories.

The public Reader respects explicit `analysis_keep=0/false` in both 2-D and 1-D records. It retains stored coordinates but labels the rows `excluded_analysis_keep`, excluding them from `point_valid` and the admitted denominator.

#### 22.2.4.5 Reference markers, FOV and time-dependent metrics

Targets and reference markers use the single Origin. `target_global - reference_global` gives a relative vector; its norm is distance. Bearing may use global +X or an optional reference direction, which does not establish another coordinate system. Project actual visible image boundaries through the same Camera, Scale and **Origin** mapping as tracks; report visible footprint and the part inside the measurement domain separately. **Local field** areas describe their fitted coordinate charts. If boundary, interior or inverse checks fail, mark affected footprint metrics missing. Use the same footprint for boundary distance and clipped Voronoi cells, including holes and disconnected components.

When the source video has a verified picture index, Save and **Save as** record the decoded-picture PTS or equivalent exact cadence and a source fingerprint even with Camera off. Use the saved clock in `geometry_time_us` and check `timeline.timestamp_source`. The reader reports conflicts between exact indexes or their source fingerprints. For a registered CSV, a verified clock can update timestamps independently of the coordinate definition. `fps_derived` is based on nominal FPS, not necessarily reliable real time: 50i fields/s are not decoded pictures/s, and average VFR rate does not replace PTS. Verify the source timebase before interpreting thresholds in physical seconds. Camera unregistered/source-fallback frames retain raw pixels but no registered centimetres. Split continuous distance and speed at invalid intervals; label any explicit interpolation. See §22.2.3 and §22.3 for windows and denominators.

Follow the timing checks in the analysis example below. Changing timing evidence does not refit **Camera motion**.

## 22.3 Preprocess and identify valid observations

### 22.3.1 Resolve identity errors and position jumps

Sort by sample, ID, and frame. Check for multiple positions in the same frame of a track, out-of-order times, invalid coordinates, large box jumps, and identity swaps where objects cross. **Review** the images before picking a duplicate record. Correct identity switches in the Reviewer before calculating displacements.

To flag a candidate isolated jump, check the steps into and out of the position as well as the connection between the flanking points. A point is worth reviewing if both steps imply unusually high speeds while the endpoints can be connected at a typical speed. Check fast motion and sharp turns against the images, neighboring trajectories, and localization precision. Keep the flagged reason and original position. Once exclusion is confirmed, mark the position missing and apply the gap rules.

### 22.3.2 Repair short gaps and split long interruptions

Set the maximum number of skipped frames, the maximum time between endpoints, and a plausibility criterion for the displacement. Choose thresholds using frame rate, target speed, and nearby behavior. At 25 fps, a single missing frame leaves about 0.08 s between endpoints. If the target can cross an entire region of interest in that time, verify region entries and proximity events even for a one-frame gap. See [Video Ch. 8, Lesson 21 · 32:48](https://www.youtube.com/watch?v=PBQZhfKY66g&t=1968s).

Interpolate only internal gaps with valid endpoints, continuous identity, and plausible motion. Linear interpolation approximates the path by connecting the endpoints. Record interpolated positions and any estimated times. Leave long interruptions, unobserved starts or ends, and uncertain identities missing. Treat observations on either side as separate continuous segments. Accumulate distance, classify states, and compute turns within those segments. Each valid segment can still contribute to the result.

### 22.3.3 Handle localization jitter according to the question

Estimate localization noise from manually verified stationary segments. Check the effect of smoothing on genuine fast movements. Distance and speed are sensitive to short-step jitter, so use a modest time window within continuous segments when appropriate. Exact turn and region crossing times can shift with smoothing. Check them against original and repaired positions. Choose the input version appropriate to each metric and record the version and parameters.

Keep original, repaired, and smoothed coordinates. Record duplicates, jumps, interpolated positions, segment counts, and valid durations per sample. Recompute key metrics across a reasonable range of gap, smoothing, and stationary thresholds. If small parameter changes affect the conclusions, report the sensitivity and revisit the relevant clips.

## 22.4 Choose metrics for the analysis question

Construct intervals between consecutive valid positions within each continuous segment. Define $\Delta t=t_1-t_0$, $\Delta x=x_1-x_0$, $\Delta y=y_1-y_0$, and $\Delta s=\sqrt{(\Delta x)^2+(\Delta y)^2}$. An eligible interval needs reliable positions, a continuous identity, a positive time difference, and compliance with the gap rules in 17.3. Index $i$ in each sum runs over the relevant eligible intervals. Observed duration is $T_{\mathrm{obs}}=\sum_i\Delta t_i$, and window coverage is $T_{\mathrm{obs}}/T_{\mathrm{window}}$. Compute the planned duration from the window boundaries. Ratios with zero denominators are missing. Preserve the distinction between measured zeros and unavailable values.

### 22.4.1 Activity and movement intensity

| Question | Metric and calculation |
| --- | --- |
| How far did it travel? | Path length $L=\sum_i\Delta s_i$. Longer observations usually accumulate more distance. Report both the planned window and observed duration. |
| How far did it move from the start? | Net displacement is the Euclidean distance between the first and last points of one continuous segment. A complete return trip can have a long path and little net displacement. |
| How fast was it on average? | Mean speed $L/T_{\mathrm{obs}}$ includes valid stationary intervals. Step speed is $v=\Delta s/\Delta t$. Weight by $\Delta t$ when intervals differ in duration. |
| How fast did it move while active? | Divide the distance accumulated in moving intervals by their total duration. Interpret it alongside the fraction of time spent moving in 22.4.2. |
| How quickly did speed change? | Divide the difference between neighboring interval speeds by the time between their midpoints. Choose a time scale for the question and report whether quantiles are weighted by interval count or duration. |

Speed peaks and acceleration are especially sensitive to noise, short intervals, and timing errors. Keep step speeds at the original scale and local averages over a wider time window when helpful. Spot-check peaks against reviewed footage.

For example, consider positions 0, 3, and 3 cm spaced one second apart. With both intervals valid, the path length is 3 cm and mean speed is 1.5 cm/s. If the first interval is moving and the second stationary, the moving fraction is 50% and speed while moving is 3 cm/s. If a long gap occurs, recompute from the valid continuous segments and report missing time. See [Video Ch. 9, Lesson 01 · 00:07](https://www.youtube.com/watch?v=X7lOxtVTfMk&t=7s).

The three lengths sum to 5 + 5 + 1 = 11 cm. The durations sum to 0.04 + 0.08 + 0.08 = 0.20 s. Mean speed is 55 cm/s. Frame 5 is valid in isolation but contributes neither distance nor time because both neighbors are excluded.

![Fig 22-1](../figures/Fig_22-1_guide-analysis-intervals.png)\
*Fig 22-1 Only three intervals contribute both distance and time in this synthetic track. Valid time totals 0.20 s.*

### 22.4.2 Stationarity, movement, and state transitions

For a question about staying in one place, define a candidate dwell as a minimum period during which positions stay within a radius of a center. Fix the center on confirmation and end the dwell once the target crosses the exit radius. A slightly larger exit radius reduces boundary chatter. A center that continually moves with the target can classify slow drift as a long dwell. If the question is about speed below a threshold, use a speed cutoff and minimum duration and explain how those criteria differ from spatial dwell.

Merge consecutive intervals of the same state into bouts. Choose durations, counts, or transition rates per observable time according to the question. Flag bouts observed only in part, such as an animal already stationary at the start, still moving at the end, or interrupted by a gap. Specify how these censored bouts enter comparisons of complete durations or longest bouts. Report the time left unclassified by the rule.

| Question | Metric and calculation |
| --- | --- |
| How much time was spent moving? | Time in each state is $\sum_i\Delta t_i$ for that state. Among classified intervals, the moving fraction is $T_{\mathrm{move}}/(T_{\mathrm{move}}+T_{\mathrm{rest}})$. Also report unclassified time. |
| How often did the state change? | Count supported transitions $N_{\mathrm{switch}}$ and divide by classifiable time. Include observed duration for a state already present at the start of a window, and record an onset only when entry into the state was observed. |
| How long did individual bouts last? | Sum $\Delta t$ within each bout. Report a distribution summary such as the median, and flag whether each endpoint was observed. Use consistent thresholds and missing-data rules across groups. |

### 22.4.3 Space use, entry, and dwell

Decide whether you want to measure where a target visited or where it spent its time. For a time distribution, divide time in each region by valid observation time and include stationary time in the region. When consecutive points straddle a boundary, approximate time on each side by movement along a straight line at constant speed. Use a spatial buffer for entry and exit or a minimum dwell duration to avoid repeated entries caused by jitter. Record an initial position inside a region as an initial state, and an appearance inside after a long gap as an entry of unknown timing. See [Video Ch. 9, Lesson 02 · 01:38](https://www.youtube.com/watch?v=X7lOxtVTfMk&t=98s).

| Question | Metric and calculation |
| --- | --- |
| How long did it stay in the region? | Let $q_i$ be the fraction of eligible interval $i$ spent in the region. Estimate $T_{\mathrm{zone}}=\sum_i q_i\Delta t_i$ and report the fraction $T_{\mathrm{zone}}/T_{\mathrm{obs}}$. Consider accessible area when comparing regions of different sizes. |
| How often did it enter? | Count confirmed outside-to-inside transitions. Mark continuity across a gap as unknown and report the initial state if observation starts inside. |
| How much space did it visit? | Count visited grid cells or their area. Divide visited area by accessible area for a proportion. **Point** visits depend on sampling density, and the area swept by a path depends on the estimated path and buffer radius. |
| How concentrated was space use? | Assign valid time to cells to obtain $p_k=T_k/\sum_j T_j$. Use a heat map for the distribution or summarize it as $H=-\sum_k p_k\ln(p_k)$ over cells with $p_k>0$. |

Use the same cell size, coordinate space, accessible area, and observation window for group comparisons of coverage, heat maps, or entropy. Distinguish unobserved areas from cells with short visits. Count a visited cell once for area coverage and add the duration of every visit for dwell time.

### 22.4.4 Direction, turning, and path shape

Displacement vectors estimate movement direction. Body orientation requires tracking body parts that establish an orientation. When displacement is comparable to localization error, successive angle measurements can vary widely. Use a minimum usable step length or sample each segment at fixed arc-length increments. Compute turning with circular differences. For example, the shortest turn from 179° to −179° is 2°. Document the axis orientation and signed-angle convention. See [Video Ch. 8, Lesson 18 · 28:06](https://www.youtube.com/watch?v=PBQZhfKY66g&t=1686s).

| Question | Metric and calculation |
| --- | --- |
| In which direction did it move? | Use $\theta=\operatorname{atan2}(\Delta y,\Delta x)$. The circular mean direction is $\operatorname{atan2}\bigl(\sum_i\sin\theta_i,\sum_i\cos\theta_i\bigr)$. The mean direction is poorly determined when the vector sum is near zero. |
| How strongly did it turn? | Wrap successive direction differences into a signed half-turn interval. For turning per unit distance, divide total absolute turn by the corresponding path length. Per-time measures can express angular speed. |
| How straight was the path? | Divide net displacement by path length over the same time or arc-length window. Alternatively, compare the dot products of direction vectors at a specified arc-length lag and report the number of usable pairs. |

Report the sampling or resampling scale for angles and path geometry. Leave these metrics missing for tracks without enough movement or usable positions. **Review** images near the largest shifts in angle, speed, or path shape.

### 22.4.5 Proximity and joint observation

Calculate distance between individuals when both have reliable positions at the same time and in the same coordinate system. Synchronize different sources and define an acceptable tolerance for time matching. Use time when both are visible for proximity fractions and rates. Retain that joint time and the pairing rule so that occlusions can be accounted for when comparing event counts. See [Video Ch. 8, Lesson 06 · 07:34](https://www.youtube.com/watch?v=PBQZhfKY66g&t=454s).

Define a proximity bout using a distance threshold and minimum duration. Base the distance on a verified physical scale or body size, and record the exit rule and treatment of short gaps. For body contact, verify the relevant body parts or review the images. When analyzing many pairs, retain shared individuals, groups, and trials and aggregate using units appropriate to the study design.

| Question | Metric and calculation |
| --- | --- |
| How far apart were the individuals? | Simultaneous distance is $d_{AB}=\sqrt{(x_A-x_B)^2+(y_A-y_B)^2}$. Summarize distances over jointly observed intervals, weighting by duration. For example, approximate an interval's distance by the mean of its endpoint distances. |
| How much time did they spend close together? | During joint observation time $T_{\mathrm{joint}}$, accumulate time satisfying the proximity definition as $T_{\mathrm{near}}$. Report $T_{\mathrm{near}}/T_{\mathrm{joint}}$ and specify how borderline intervals count toward the minimum-duration rule. |
| How often did they approach? | Divide confirmed proximity onsets by $T_{\mathrm{joint}}$. If they are already close when first observed together, record the initial state and the unknown onset. |

Here both animals must be visible at each endpoint and their separation must be at most 2 cm at both ends. The proportion is 2 / 4 = 50%. Leave it missing if shared time is zero.

![Fig 22-2](../figures/Fig_22-2_guide-analysis-pairs.png)\
*Fig 22-2 In this synthetic example, two of four jointly observed seconds meet the proximity rule.*

### 22.4.6 Event alignment and phase comparisons

To determine whether movement changes around an event, define the reference event and time origin, then set equal-duration windows or apply a predefined window rule to each trial. Align frames or intervals using [Markers and Events](15_Markers_and_Events_Operations.md). Keep the original frame numbers and calculate relative time on a common basis. When event windows overlap, specify whether one interval can contribute to more than one window. See [Video Ch. 8, Lesson 22 · 34:11](https://www.youtube.com/watch?v=PBQZhfKY66g&t=2051s).

A latency to first entry or first action requires a defined start condition and endpoint. If the event has yet to be seen at the end of a trial, record the time through which it was observed. Check whether coverage and missing data differ by phase. Summarize results within animal or trial first, then account for pairing and repeated measures in group comparisons.

| Question | Metric and calculation |
| --- | --- |
| How much did the measure change near the event? | Align observations with $t_{\mathrm{rel}}=t-t_{\mathrm{event}}$. Compute the same metric before and after the event and take the paired within-trial difference $\Delta M=M_{\mathrm{after}}-M_{\mathrm{before}}$. Keep both observed durations and apply the missing-data rule to windows with inadequate coverage. |
| How long until the first action? | Measure elapsed time from the reference start to the first confirmed action. If no event occurred by the end of observation, record the cutoff time and right censoring. If an event may have occurred during a gap, record timing uncertainty or interval censoring. |
| When did the response occur? | Use common relative-time bins. Compute metrics within each bin using the available observation time and report the number of valid trials or animals. Identify independent statistical units before aggregating repeated events. |

Take five frames on each side of light onset in a bumblebee trial. With onset assigned to the later window, five earlier positions give four steps and six later positions give five. Mean length rises from 5.183 to 12.574 pixels in the first excerpt. Without a reliable clock and scale, report pixels per step. The separate repeated-trial illustration uses simulated data. Average the trial changes within each animal before estimating the group mean and interval.

![Fig 22-3](../figures/Fig_22-3_guide-analysis-onset.png)\
*Fig 22-3 Onset belongs to the later window. Omit the crossing step. The longest step ends at frame 7393.*

![Fig 22-4](../figures/Fig_22-4_guide-analysis-repeats.png)\
*Fig 22-4 Each row pairs two synthetic trials for one animal. Six independent animals enter the estimate.*

## 22.5 Setting up an analysis project

### 22.5.1 Analysis scripts and input files

Download `AnnotationReviewer-analysis-example.zip` from the matching Reviewer release and open the extracted `analysis_example` directory. You can also use `examples/analysis_example` from that release's tag in the main repository. Keep the complete example, including `utils/`, together. Use Python 3.11 or later. [**Annotation** Reviewer releases](https://github.com/trhy123/annotation-reviewer/releases)

| Path | Purpose |
| --- | --- |
| `README.md`, `README_zh.md`, `ANALYSIS_GUIDE.md`, `ANALYSIS_GUIDE_zh.md` | Bilingual quick start and integration guide. |
| `requirements.txt` | Dependencies of the example scripts and regression tests. |
| `utils/backend.py`, `utils/_release.json` | **Load** adjacent modules and check API version and file hashes. |
| `utils/annotation_geometry.py`, `utils/analysis_clock.py` | **Apply** saved geometry and timing using adjacent **Scale**, **Camera**, marker and measurement-domain modules. |
| `boutlist.csv`, `analysis_config.json` | Input paths and frame windows, and unit-specific thresholds and resource limits. |
| `generate_demo.py`, `demo_geometry.py` | Generate synthetic inputs and check the geometry, timing, and measurements against known values. |
| `analyze_samples.py`, `aggregate_statistics.py` | Analyze a batch with one or more workers and summarize a completed run. |
| `run_all.bat`, `run_analysis.bat`, `run_statistics.bat` | Windows entry points for the full demo, analysis, and statistics. |
| `utils/`, `tests/` | Reusable reading and metrics utilities and the regression tests. |
| `inputs/`, `output/` | Directories created locally for synthetic inputs and run results. |

The example imports geometry, time and reader modules from `utils/` after installing the requirements. For a separate client that imports `ar_analysis_geometry` directly, install the matching optional wheel with `python -m pip install "path/to/downloaded-file.whl"` in that environment. See [Video Ch. 9, Lesson 04 · 04:49](https://www.youtube.com/watch?v=X7lOxtVTfMk&t=289s).

Run these commands in the example directory with your project's Python interpreter.

```bash
python -m pip install -r requirements.txt
python generate_demo.py
python demo_geometry.py
python analyze_samples.py --workers 1
python aggregate_statistics.py
python analyze_samples.py --workers 2
python aggregate_statistics.py
python -m pytest -q
```

Each analysis prints a new `output/run_*/` directory. Statistics uses the latest run under the default output directory. Pass the printed path with `--run-dir` to select a specific run. The Windows shortcuts `run_all.bat`, `run_analysis.bat` and `run_statistics.bat` use the same scripts after installation.

| Synthetic input | What to check |
| --- | --- |
| `demo_pause.csv` and its sidecar | A stop followed by movement. The source time column has explicit synthetic timing evidence. |
| `demo_gap.sqlite` | **Frame** 5 is repaired and labelled. The gap at frames 9–11 remains separate. |
| `demo_geometry.sqlite` | Saved affine **Scale**, translating/rotating/rescaling **Camera**, **Origin** and an independent beacon. Variable picture PTS take precedence over the nominal 50 FPS. Six of eight positions are admitted and contribute three steps, 11 cm in 0.20 s at 55 cm/s. |
| `demo_geometry.csv` and its sidecar | A registered export of the same geometry case. Check it with `python demo_geometry.py --input inputs/demo_geometry.csv`. Include only one representation of this case in a statistical run. |
| `demo_ruler.sqlite` | Explicit ruler-only coordinates give 3 cm travelled and one reversal. Assuming original speed at a constant 50 fps gives 0.04 s and 75 cm/s. `time_available=true`, `time_verified=false`. |

The geometry verifier also checks the independently specified beacon distances, full reference-frame image footprint (384 cm²) and its intersection with the measurement domain (168 cm²). The tests disable Scale and Camera fit entry points during readback and compare both file formats with the independent truth file. The generator builds synthetic annotations and a synthetic picture clock, so the exercise does not require a source video.

### 22.5.2 Reuse the reader and choose eligible metrics

Copy the entire `utils/` directory and install the dependencies in `requirements.txt`. Keep study-specific analysis and statistics outside this directory. Replace it as a unit on update, check for changed dependencies and record the module fingerprint for each run.

```python
from utils import assign_segments, calculate_kinematics, load_trajectory

points = load_trajectory("inputs/demo_geometry.sqlite")
contract = points.attrs["metadata"]["metric_coordinate_contract"]
print(contract["coordinate_dimension"], contract["coordinate_unit"])
print(points.attrs["time_basis"], points.attrs["time_available"], points.attrs["time_verified"])
print(points["analysis_admission"].value_counts())

# This is a 2-D example. Segmentation retains all source rows and their boundaries.
steps = calculate_kinematics(assign_segments(points, max_gap_s=0.15))
print(steps[["frame", "step_distance", "step_dt_s", "speed"]])
```

For an explicit ruler, use `ruler_s_cm` and the along-ruler step columns. For uncalibrated data use the declared pixel coordinates.

**From annotations to experimental time**

1. Inspect the playback clock under **File** → Time. The saved `geometry_timeline` reports one-based decoded order, `decoded_picture_count`, dimensions, provenance and the available sampled video fingerprint. SHA-256 covers file size and up to 64 KiB at three offsets. Moving the file does not change its identity. A rational `decoded_fps` is used only when it reproduces every decoded microsecond. Otherwise the clock keeps zero-based `pts_us`. Look for the first timestamp in `first_pts_s`, stream time base and rates in `stream.time_base`, `avg_frame_rate`, and `r_frame_rate` when available. An available `end_us` marks the edge after the last picture.
2. **Original speed** is the default. The non-modal Time dialog is optional. Playback uses saved PTS or decoded constant cadence first. With only a positive FPS, assume constant spacing at that rate. Constant cadence and recording speed are independent. Set a time factor for slow motion. An optional rate and its supporting notes are stored in `cfr_confirmation`. Routine analysis uses SQLite and the boutlist.
3. `experiment_time.mode` accepts `original`, `fixed`, `mapped` or `unknown`. Multiply playback elapsed time by `factor` for experimental elapsed time. For 100 fps acquisition played frame for frame at 25 fps, use 0.25. A per-picture mapping can use `{"experiment_us":[0,10000,30000],"source_frames":[1,2,4]}`. For a piecewise linear map use `{"knots":[[1,0],[51,500000],[101,1500000]]}`. Each knot gives the one-based picture number and experimental microseconds. Include both ends and interpolate by frame within each segment. Record `source_frames` after subsampling and `duration_preserved` for transcoding. Verify timing independently of those descriptors. To include the final picture, supply the mapped terminal edge `experiment_end_us` in microseconds, strictly after its start. **Playback CFR** describes file time. **Capture** is the acquisition rate. At 100 fps capture and 25 fps playback, one playback second represents 0.25 experiment seconds.
4. Use `playback_time_s` for playback. When `attrs["time_available"]` is true, compute durations and speed with `analysis_time_s`. Choosing Unknown or lacking a usable clock leaves spatial results available and seconds blank. `rate_verified` describes playback evidence and `time_verified` describes experimental timing evidence. Neither is required for calculation. Inspect `assumed_cfr`, `assumed_original` and `fps_differs` in `time_diagnostics`. External `time_s` or `timestamp_s` columns may include optional `time_evidence`.
5. Optionally supply `confirmed_fps,frame_origin,time_evidence,fps_override_reason` per manifest row. With any of these columns present, blank rows do not inherit batch clock settings. For documented original-speed CFR use `read_sqlite(path, assume_cfr=True, fps=25, frame_origin=1, time_evidence="Acquisition log confirms native 25 fps")`. An override reason is optional. Saved PTS take priority. Resolve conflicting fingerprints, dimensions, confirmed rates and frame numbering before analysis.
6. **Scale**, Camera and Origin checkboxes record optional reviews and fingerprints in `geometry_review_states`. Analysis accepts unchecked settings. **Review fields** still applies when saving. Missing observations do not count as rest. The inclusive window 1000–2500 has 1501 pictures and 1500 intervals.
7. Estimated copies carry `geometry_timeline.frame_mapping = provisional`. The reader reports `time_diagnostics.provisional_frames`. Use the reconciled file for final analyses.
8. A directed Origin sets `axes = origin_direction` and `origin_axis_rotation` in the 2D geometry contract. Coordinate components and bearings change with the axes. Source pixels and Euclidean distances stay unchanged.

**Review** `point_valid` and the admission counts before computing metrics. Explicit exclusions, unregistered or unsupported geometry and duplicate identities split links. The pixel gap repair uses available time, a frame bound and a duration bound. Registered rows need individually verified geometry and the example retains their gaps. Set thresholds for each coordinate unit in `analysis_config.json` under `by_unit`.

### 22.5.3 Run batches and trace results

Copy the example to a fresh directory for your data and keep the original inputs. In `boutlist.csv`, give each sample a unique `sample_id` and its `annotation_file` relative to the manifest, or use an absolute path. Optional `metadata_file` names its matching sidecar. `first_frame` and `last_frame` are inclusive source-picture numbers. Choose a different manifest, configuration or destination with `--manifest`, `--config` and `--output`. See [Video Ch. 8, Lesson 03 · 02:48](https://www.youtube.com/watch?v=PBQZhfKY66g&t=168s).

Select the exact run with `python aggregate_statistics.py --run-dir output/run_xxx`. Full summaries require all samples. Add `--allow-partial` to inspect successful samples in `statistics_partial/`. The CSV files carry a `partial` flag and `status.json` lists failures. Summaries group by dimension and unit, average tracks within each sample, then summarize samples. The study design determines independent individuals and treatment replicates.

Choose workers from measured peak memory and available cores. The example uses separate SQLite readers and output directories with one computation thread per worker. Compare one and two workers on a representative set before scaling up.

| **Output** | What to audit |
| --- | --- |
| `run_manifest.json` and `sample_manifest.json` | Input hashes, backend version and fingerprint, configuration, input and valid row counts, spatial/timed interval counts, and the saved geometry and timing evidence. |
| `processed_trajectory.csv` | Raw and used positions, exclusion/repair status, segment, analysis time and available steps. |
| `individual_summary.csv` | Metrics and denominators per track within each sample. |
| `quality_control.csv`, `movement_bouts.csv`, `zone_occupancy.csv` | Quality and movement reports for 2-D or pixel inputs. Zone durations require configured zones and available time. |
| `statistics/` | Track summaries, equal-weight sample means and descriptive metrics by dimension and unit. Check `__n_tracks`, `count`, `samples_total` and `samples_missing`. Blank numeric cells indicate missing values. |

Read source pixels, state, origin and score per point in `pose_json.nodes`. Look up the ordered node keys in `pose_profiles` to recover their `roles`. Default to the original keys. Labels and arrows are display preferences. Torchvision `logit` values are uncalibrated. Missing coordinates and unavailable scores are null. For a thorax-to-head heading use atan2(thorax y − head y, head x − thorax x) and exclude missing or foreshortened axes. Report sensitivity to excluding points with origin `interpolated` in freezing analyses. Keep `inference_roi` with the sampling criteria and distinguish derived SLP boxes from predicted detection boxes.

The example's `utils.pose_analysis.pose_points` applies saved camera compensation, scale and analysis intervals to each node. Use `point_valid` for admission and `metric_status` to identify extrapolation or registration failure. Use `pose_trajectory(points, "thorax", space="metric")` for planar centimetres or `space="registered"` for stabilized pixels. Use `pose_samples` to process each video's metadata independently. You can read custom links and arrows from the matching settings.ini. See ANALYSIS_GUIDE.md in the example.

Colors, symbols and outlines live in the local settings.ini. Solid white rings mark manual points and dashed rings mark interpolated ones. Read origin for analysis.

## 22.6 Validate and document the method

1. **Check trajectories by hand.** Verify formulas and boundary cases with straight motion, stationary positions, a return trip, missing frames, and a boundary crossing. After filling one internal missing frame in `demo_gap`, the observed duration is 0.7 s, the path length is 28 px, and mean speed is 40 px/s. An isolated position at the end helps locate the target and contributes no duration without an adjacent valid interval. See [Video Ch. 8, Lesson 05 · 06:00](https://www.youtube.com/watch?v=PBQZhfKY66g&t=360s).
2. **Verify with real clips.** Check that SQLite and CSV exports of the same annotations yield consistent frames, **IDs**, and coordinates. Include manual tracks, missing metadata, camera motion, and occlusions. **Review** clips near decision thresholds against the calculated classifications.
3. **Reproduce the results.** Record input versions and exclusions, the actual timing basis and coordinate space, valid observations, repair and smoothing rules, metric denominators, statistical units, and code version. Rerun a representative sample from its manifest and configuration and compare the main results.

With a verified experimental rate of 50 frames/s, the first two observations are 0.020 s apart. The center moved about 2.1593 px, yielding 107.97 px/s at frame 2. Leave speed blank at frame 1 because there is no earlier position. Check speed peaks against the source frames.

![Fig 22-5](../figures/Fig_22-5_analysis-speed-check.png)\
*Fig 22-5 Inspect the exported rows, path and speed plot together in an external viewer.*

## 22.7 Run and verify a script

### 22.7.1 Run the script and verify results from the command line

Open a reviewed annotation with two tracks visible together. In **File → Script**, enter their IDs in **Track IDs**, keep a range where both are present and select **Pairwise distances**. Keep reference results enabled and click **Export**. Copy the ZIP or the whole directory to the analysis computer. Extract a ZIP before running the command-line scripts. The original video, detector and desktop application are unnecessary. Inspect scripts from others before running them.

In a fresh Python 3.11 or later environment, open a terminal in the folder and run

```text
python -m pip install -r requirements.txt
python reproduce.py --verify
```

Each run writes a new `results` or numbered results folder. Verification checks the recorded input and reference hashes, then compares regenerated files. Numerical analysis tables allow relative and absolute tolerances of 1e-9 and 1e-10. Replay tables are checked exactly. When reference files are absent, run `python reproduce.py` without verification. The manifest lists the NumPy and pandas versions used. A successful check establishes reproducibility for this snapshot, without validating human judgements. See [Video Ch. 9, Lesson 06 · 08:09](https://www.youtube.com/watch?v=X7lOxtVTfMk&t=489s).

1. Read `quality.json` for units, valid positions, timing evidence and omitted plots. The trajectory table uses source frame numbers. Compare a simultaneous pair in `pairwise_distances.csv` with the two positions. Planar distance uses both axes. A one-dimensional ruler gives absolute separation along the ruler. Uncalibrated positions use pixels.
2. Paths and summary distances use consecutive valid observations of the same class and ID. Duplicate identities in one frame, excluded positions, missing frames and explicit breaks interrupt the path. Mean speed divides the total linked distance by the corresponding duration. Unverified time leaves duration and speed blank. **Event types** are clipped to each frame interval and apply to the whole scene.
3. In either replay mode, `inputs/history.json` holds the starting boxes and ordered changes within scope. The exporter applies editor commands or reconstructs saves. The standalone script applies the recorded changes. It uses the reviewed SQLite and final calibration for analysis, even when history is missing.
4. Read `replay_report.json` separately from the reference check. `coverage` describes the records available. Check `failed_steps`, `skip_reasons` and `prior_history`. A step outside the requested scope or with no visible change is not a failure. Camera settings, markers and events use final values. A compact save can remove both histories.
5. `matches_reviewed` compares frame, class, track ID, box centre, width, height and `analysis_keep`, including duplicate rows and without rounding coordinates. True means these fields agree. False means there are differences. Null means replay was unavailable. See `replayed_boxes.csv` and `replay_differences.csv`. The latter lists reviewed-only and replay-only values with counts. The last known step for the frame and ID is a clue, not necessarily the cause.

**Edit commands.** The command archive may contain summaries before the first replayable edit. The exporter keeps complete tracks for interpolation and follows ID changes across the selected scope. Automatic interpolation uses a stored rule if present. For unversioned commands it infers the legacy rule before 14 November 2026 and the current rule from that day onwards or if the date is unknown. Dates cannot identify a build reliably. Select a rule explicitly when needed. The report records the basis in `interpolation_rules`.

**Saved changes.** The exporter reconstructs the earliest consistent state by reversing the SQLite journal. The script then applies the changes forward. `matches_saved` checks the last save, which may differ from unsaved work. To inspect the second saved state when available, run

```sh
python reproduce.py --verify --save-step 2
```

Open `save_2.csv` in the new results folder. Save numbers start at one. A broken chain limits replay to a consistent suffix. Check `first_save`, `transactions` and `journal_gap`. A row hash may change without a stored field change. Differences between the number of changed hashes and logged updates appear in `update_count_differences`. Compare against an independent original or earlier save when available. A match alone cannot prove that every intermediate change was recorded.
To try different output choices, edit `analysis_config.json` in a copy and run without verification. Re-export to change the data subset or restore omitted events. Share the folder only after checking marker labels, event types, calibration, timing evidence and any earlier positions. **Source video** and model weights are excluded.

### 22.7.2 Inspect a package in the editor

1. Open **File → Script → Import and replay**, select the ZIP or the extracted folder containing `manifest.json` and click **Import**. Reviewer checks files and reads data without executing package code or replacing the open project. Run command-line scripts only from trusted packages.
2. A reviewed snapshot supports browsing saved frames. Both replay modes support play, pause, stepping in either direction and jumping to a step or frame. Left shows the state before a change and right shows the result. Orange and teal mark changes. Dashed boxes are excluded. **Focus changes** magnifies the same region on both sides. Adding video initially shows the full frame. Boxes and IDs appear in source coordinates, even without video. Choose **Source video** or keep a fingerprint-matched source open. Verify older packages without fingerprints manually. Toggle **Video** for the background. Choose **Side by side** or **Split overlay**. Drag the divider, middle-drag to pan, scroll to step through frames and Ctrl-scroll to zoom. Red timeline marks show step numbers or ranges for nearby steps. The center play button advances edits. Space plays or pauses frames. R toggles reverse. Jump by frame or step number. The source video and starting SQLite fields share a row. Check verification and step details below the controls. Uncheck **Link** for independent adjustments. **Reset alignment** restores the view. These changes only affect the comparison. Earlier commands may already be folded into the starting state. Check the reason and coverage for steps with no box changes.
3. For an independent check choose a **Starting file**. Its boxes must match the recorded starting state within the exported scope. Alternatively, run `python reproduce.py --apply-to "starting.sqlite"`. The script applies box changes and writes `replayed_boxes.csv` and a report while leaving the starting database intact. Clear this field to check the packaged starting state alone if the supplied file differs. Calibration and timing still come from the final snapshot.
4. **Review** `quality.json` for timing evidence and Camera origin. Compare `admission_counts` with `metric_status_counts`. A box excluded by its analysis flag may still have valid coordinates. When an older database has anchors alone, export reconstructs motion with the shared backend and records the source. **Review** invalid stored solutions before exporting. Supply a constant frame rate and evidence only when independently confirmed. Unverified time leaves speeds blank. A result with no admitted positions fails `--verify` even with matching files. Check excluded rows when coverage is partial.
5. Optionally include `inference_recipe.json` with current detection and postprocessing settings, model filename and SHA-256 when available. These settings cannot establish the configuration of an earlier run. Supply video and weights separately. Replay starts with saved boxes and does not run detection or training.

| Control | What to do and check |
| --- | --- |
| **Include current inference settings and model fingerprint**, **Include extrapolated positions** | Include settings and a fingerprint when documenting inference. Decide separately whether to include extrapolated positions, and record the choice to distinguish them from calibrated measurements. |

## 22.8 Database structure and CSV output

### 22.8.1 Result Databases and Incremental Saving

Each video uses one SQLite annotation file containing final working annotations, metadata, and operation records; original raw detections, when available, are embedded in the same file. Working annotations can be fully saved and edited without raw data, but Inference postprocessing cannot be rerun from them. When raw data is already embedded in the project, saving as or moving the result does not require an external raw cache, result JSON, or `_edit_log.txt`.

| Table | Saved Contents |
| --- | --- |
| `frames` / `raw_detections` | All raw frames in decoding order (including empty frames) and upstream detections, unaffected by manual changes |
| `raw_metadata` | Upstream model parameters, video fingerprint, classes, and raw completion status |
| `reviewed_detections` | Current frame-by-frame working annotations, source fields, and stable row UIDs; directly queryable through SQL |
| `raw_sources` | Source identifiers and source metadata for raw data inside the database, independent of external cache files |
| `manual_edits` | Before/after contents and transaction numbers for rows added, modified, or deleted at each save |
| `save_transactions` | **Save** time, transaction type, and counts of additions, deletions, and modifications |
| `events` | Ordered event records |
| `metadata` | **Video** information, **Markers**, complete **Scale**, **Camera**, parameters, and source information |
| `history` | Displayable operation history |
| `history_commands` | Legacy command archive, cleared by GUI saves |
| `history_undo` | Replay state for full saves, tied to the committed revision |

The in-memory DataFrame and edit/undo behavior remain unchanged. Save / **Save as** freezes the data required for this save and synchronizes the database transactionally in a background thread; edits not yet saved are not written prematurely to the formal result. The database does not generate an additional `_edit_log.txt` or result metadata sidecar. Temporary `-wal` and `-shm` files may exist during SQLite writes and are managed by SQLite; copying only the main file during writing does not provide a complete backup.

When saving ordinary edits to the current file again, only added/modified rows and deleted UIDs are frozen by stable UID; the complete working table is not deep-copied or staged. **Events**, metadata, operation history, and working rows are committed in one transaction and rolled back on failure. Edits made during saving remain unsaved. Initial conversion, saving as a new database, segment export, and some batch modifications/undo operations may still require full snapshots and comparison. If another instance has updated the file, overwriting its new version is refused.

During the process of saving, the status bar and lower-right progress indicator show each save stage: preparing, writing, committing the SQLite transaction, and finishing. Press **Esc** while preparing to cancel before the destination is touched. Once writing starts, it cannot be canceled. SQLite saves write directly to the selected database in a transaction. **Save as** can overwrite an existing database after confirmation. A failed transaction preserves previously committed annotations; normal **Save** also checks the saved revision to avoid overwriting another process’s changes.

**Save** updates the associated SQLite file when it supports incremental writes. Restoring a snapshot also checks the source file and revision. When a separate destination is necessary, the file picker prefers the source annotation folder. **Review fields** controls the checks before saving. The success message shows the output path. Open **Time** to inspect track coverage.

Saving prioritizes raw data already embedded in the project. If an associated raw file is unavailable, three choices appear before saving: **Locate raw...** specifies the original cache or a result database embedding the same raw data and checks the recorded source identity; **Save without raw** saves only working annotations, metadata, and operation history; **Cancel** cancels this save and retains unsaved edits. Canceling the file dialog after choosing to locate a file also cancels this save. Projects with no previous raw association save directly without repeated prompts; after explicitly discarding raw data and saving successfully, subsequent saves no longer require recovery of that external file.

The `.sqlite-wal` transaction log and `.sqlite-shm` shared index may appear during writing. After saving annotations, the application attempts to merge committed logs into the main database and return to ordinary journal mode; when no other connections are using the database, only the result file remains. WAL is retained when Inference or another connection is still using the database to support concurrent reads and writes. Do not manually delete these auxiliary files while they are in use.

On normal exit, the application also attempts this safe finalization for open result databases. Auxiliary files are retained when another instance is still using the database, the directory is not writable, or the database is unavailable; they are not forcibly deleted. Their presence does not mean the entire result is exclusively locked; ordinary journal mode also retains SQLite transactions and file locking.

If the result file is moved or deleted while open, the in-memory working annotations are not cleared. If the exit check finds the saved file missing, the current data is treated as requiring another save and a save prompt appears. Canceling exit allows continued work; the in-memory session is discarded only after explicitly choosing to abandon it and exit. When saving again, restore the source or save annotations only according to raw source availability.

Deleting a recovery snapshot deletes only the selected snapshot. Directory cleanup is allowed only for recovery session directories managed by the application; annotations, videos, and other files beside external manual snapshots are excluded from cleanup. A recovery directory containing SQLite or other non-recovery files is retained.

**Compact save** under **Display** → Others → **Save** cycles through three SQLite save modes.

| State | Saved data |
| --- | --- |
| Unchecked (default) | Complete result, concise log, row-level audit, and the Undo/**Redo** state for reopening the project. Reopening a valid undo archive selects this mode again. |
| Partly checked | Result, concise log, and row-level audit. Saved history appears in gray after reopening. |
| Checked | Current annotations and required metadata, including **Markers**, **Events**, **Scale**, **Camera** and saved manual trajectories. Omits display styles, export range and crop, including any previously saved settings in this file. |

All three modes retain the current in-memory Undo/**Redo** stack and follow the existing Raw choice. With **Target only**, the unchecked and partly checked states save the segment with logs and audits. CSV always uses compact export. Compact SQLite saving reclaims unused space in the selected database. Save the two defaults to settings.ini using the Others scope in **Display**.

Legacy CSV can be opened, appended, or used to replace a source. After importing, save as `.sqlite` to complete conversion; the original CSV is retained. Both Save and **Save as** can create a separate segment database. Segments retain their original frame numbers.

### 22.8.2 Legacy CSV Compatibility Export

Legacy CSV in **Save as** outputs a UTF-8 BOM frame-by-frame result table with annotation fields and required metadata. **Video** information and **Markers**, **Events**, **Scale**, and Camera JSON are written to the first row and to a same-name `.metadata.json` file. A CSV with annotation rows can be reopened from its embedded JSON alone. Keep the sidecar for an empty table. Range export includes both endpoints and preserves original frame numbers. See [Video Ch. 4, Lesson 34 · 1:51:54](https://www.youtube.com/watch?v=e3ITx2qaUNQ&t=6714s).

CSV is a compact interchange format for results. Use SQLite to keep raw detections, audit records, and cross-session Undo/Redo. Exporting preserves the current working file path and unsaved state. CSV reimport reads complex objects in unknown extra columns as JSON text, and type inference may change leading zeros or null values.

## 22.9 Asking an AI assistant to build an analysis program

Chapter 9 of the [English video tutorial](https://www.youtube.com/playlist?list=PLC6HEy3K8YdA) uses `LightStudy.zip` from the [release page](https://github.com/trhy123/annotation-reviewer/releases). Extract it and follow `README.md`. Use the two trajectory excerpts to check the metrics and the synthetic repeated trials to practice the statistical analysis.

Give the assistant a research question, a definition of the independent unit, the metrics, and one to three de-identified sample files. If you use a boutlist, include the relevant rows and group definitions. The application source code is unnecessary. With no real samples, the assistant can test the public example and report which checks still require your data. See [Video Ch. 9, Lesson 05 · 06:18](https://www.youtube.com/watch?v=X7lOxtVTfMk&t=378s).

**Example · Define the denominator**　Compare mean movement speed in the first 10 seconds after stimulation. Use the thorax position in centimeters. Sum distances between consecutive valid observations, exclude interpolated points and divide by observed time. Report coverage. Treat a trial with no valid time as missing. Average repeated trials within each individual before comparing groups.

**Copyable prompt**

> Local check. The first draft flagged every trial. After correcting ID types, all seven tests pass.

**Verify the output**　Recalculate a short track by hand, including excluded intervals and the denominator. Compare the number of independent units in each group with the experimental design.

![Fig 22-6](../figures/Fig_22-6_guide-analysis-delivery.png)\
*Fig 22-6 Simulated external chat. Locate the analysis, summary and test entry points in the proposed delivery.*

![Fig 22-7](../figures/Fig_22-7_verification.png)\
*Fig 22-7 All 14 trials were flagged on the first run. Reading IDs as text resolved the flags. All seven automated tests passed.*
