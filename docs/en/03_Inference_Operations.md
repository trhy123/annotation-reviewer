# 3 Model inference and batch jobs

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## 3.1 Purpose and Startup Checks

Inference uses a model to generate frame-by-frame candidates, then saves original detections or performs stable-identity postprocessing according to the selected mode. Before starting, check the video, model, classes, output directory, and device. **Template** matching in **Tracking** and this model inference are separate functions.

## 3.2 Controls

Inference has two subtabs:

- **Control**: **Output directory**, mode, **Settings**, **Batch**, **Choose raw**, Start/**Pause**/Stop, **Load**, progress, device, half, batch size, pipeline, wait time, Workers, and **Follow progress**.
- **Model**: Contains model information and YOLO parameters. Below Model are the model family, training size, and **Training info** button. Reading occurs in a separate process without inference. Only open trusted, supported models. Common choices include YOLO .pt files and compatible SLEAP .ckpt or .arpose files. Default builds exclude TensorRT. An .engine file requires a matching runtime.
- **Import a SLEAP model**. Under **Browse**, choose the parent folder of the two stages, open a stage’s `training_config.yaml` with **Choose inference model**, or choose **SLEAP checkpoints**. If the sibling folders `centroid` and `centered_instance` contain checkpoints with the same filename (for example `best.ckpt`), selecting either file picks up both stages. Otherwise choose the second file when prompted. Save to a new `.arpose` file. The worker checks the U-Net stages, skeletons and anchors, then selects the package automatically. Folder and YAML import prefer `best.ckpt`, otherwise each stage must have exactly one checkpoint. See [Video Ch. 5, Lesson 03 · 02:56](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=176s).

Metadata is reread after switching models. The reader process uses only CPU and does not occupy the CUDA device used for actual inference. Reading failures or timeouts exceeding 45 seconds show unavailable; hover to see the reason and reselect the model to retry. Older read results do not overwrite a new model selection.

**Monitor** on the right of the subtab bar opens a nonmodal performance monitor. The window stays on top without receiving keyboard focus, allowing simultaneous operation of the main interface. Pressing Monitor again or closing the monitor window pauses sampling; exiting the application stops the sampling thread.

The monitor distinguishes total system usage from this application's usage in System and Reviewer columns. Reviewer includes the main interface and its current background subprocesses, excluding other Reviewer instances. CPU, GPU, VRAM, GPU commit, RAM, and Committed appear in order; GPU utilization and video memory usage are displayed separately.

CPU defaults to Total, displaying aggregate utilization across all logical processors. Options also include **All CPUs** (separate physical processor packages), a single package, and **In use**. **In use** determines eligible processors from this application's process affinity; threads migrate among eligible processors rather than occupying a fixed CPU. CPU device selection affects the System column; Reviewer CPU always uses the entire machine's logical processing capacity as 100%, with `(total)` appended to application usage in per-device displays. Device categories and numbers appear only once in the left category column; System and Reviewer show values. RAM and Committed always show totals.

GPU selection supports all adapters, one adapter, and **In use**. **In use** prioritizes adapters actually used by this application, falling back to the current inference device when idle. Models, device counts, and identifiers are enumerated at runtime rather than relying on the current computer configuration. Windows adapter numbers are not guaranteed to match CUDA numbers; duplicate adapters created by RDP are filtered using native device identity and kernel counters. Driver numbers for same-model GPUs that cannot be uniquely matched are not guessed by name.

System RAM shows physical memory used/total, and Committed shows Windows committed memory/commit limit; Reviewer shows the total resident memory and private committed memory of its processes, respectively. Summed resident memory may count shared pages between processes more than once and cannot simply be subtracted from system physical memory. VRAM shows dedicated video memory usage. GPU commit is the Windows WDDM **Total Committed** allocation counter, which can be backed by dedicated or shared memory; it is not physical video memory usage and has no independent commit limit equivalent to physical video memory capacity.

CPU and memory update approximately once per second, and GPU approximately every two seconds. System metrics for uniquely identifiable NVIDIA GPUs are read through nvidia-smi; Windows GPU allocation and process metrics are read through WDDM performance counters. This application's GPU utilization aggregates its processes by engine and takes the busiest engine rather than simply adding multiple engines. Device rows use CPU, GPU, VRAM, and runtime device numbers as identifiers; interface separators distinguish metrics. Usage values with valid capacities or percentages use a green-to-yellow-to-red gradient. Because GPU commit has no independent fixed capacity limit, no usage percentage is fabricated from physical video memory capacity. Sampling occurs in the background, with driver-command timeouts. Metrics unsupported by tools, the system, or drivers show unavailable, which must not be interpreted as zero usage.

**Procedure:** Open Monitor before starting inference and record physical memory, committed memory, and video memory baselines. After starting a single task, observe their growth and GPU utilization before deciding whether to increase batch size or concurrency. Batch is the maximum number of frames per inference call; actual batches are also affected by **Batch wait**, decoding speed, and remaining frames. track_batch frame collection is also limited by **Batch wait**: when waiting expires, the collected partial batch is submitted. Thus, setting 4096 does not mean 4096 frames are input at once; the actual submitted count determines tensor and activation memory requirements for that call. Decoding speed, prefetch backlog, and the video tail all affect the actual count. Input dimensions generally undergo aspect-ratio-preserving resizing and stride alignment and are not necessarily an **Image size** square. Original video compression mainly affects decoding throughput and buffering; color conversion is distinct from model activation memory.

A successful first small batch does not guarantee that later batches will be equally small. **Video** memory exhaustion can occur independently of the system commit limit; available committed memory does not rule out display-driver timeouts or GPU faults.

Batch defaults to 32 in new configuration templates only as a starting point for trial runs, not a guarantee for every model and video memory capacity. Existing saved personal settings retain their original values. After switching models or increasing **Image size**, validate again from a smaller batch.

Mouse-wheel value changes are disabled in input fields; hovering over option labels shows English explanations, while hovering over input fields shows current contents. Interface settings are saved to the project's existing settings.ini. Parameters are not changed live for running tasks.

| Control | What to do and check |
| --- | --- |
| **Model details**, **Save as a single .arpose file…** | Check stages and inputs. For supported SLEAP combinations, save a single package and reopen it to verify stages and node names. |

## 3.3 Two Parameter Categories

### 3.3.1 Model Parameters and Rerunning Inference

- **Conf floor**: Upstream YOLO confidence threshold. Lowering it retains more candidates but may increase false detections and computation.
- **IoU**: Upstream YOLO NMS threshold, not the postprocessing matching IoU threshold.
- **Image size**: Inference size; use a multiple of 32.
- **Max detections**: Maximum upstream output count per frame. Verify that it is sufficient for dense scenes.
- **Augment**: Test-time augmentation, default False; support depends on the model and may be slower.
- **NMS**: Auto (None) preserves the model default; True uses ordinary NMS; False uses a native NMS-free detection head and requires model support. IoU is disabled in NMS-free mode. Older Ultralytics versions convert internally through end2end; their export-only nms parameter must not be treated as an inference switch.
- **Agnostic NMS**: Default False; means cross-class suppression in ordinary NMS and cross-class output selection in supported end-to-end detection heads.
- **rect=True** is fixed. When editing ends, **Image size** is rounded to the nearest multiple of 32, with ties rounded up; special models with larger strides may still receive further backend padding.
- Models, inference pipelines, and devices are also upstream settings.

**Training info** displays the weight save date, valid checkpoint epoch, last training-log epoch, readable cumulative duration, and training parameters. The checkpoint epoch may have been stripped; the training log may extend beyond the best weights, so these are distinguished. Duration is calculated from cumulative seconds fields in logs and omitted if unreadable; completed training time is not fabricated from the configured number of training epochs.

Changing these values does not modify an existing raw cache. Replay restores the upstream information recorded in the cache without calling YOLO. New parameters are written to new raw metadata.

### 3.3.2 Postprocess settings: Testing Directly with Raw Data

These parameters affect only custom stable **IDs**, recovery, position generation, and final cleanup, without rerunning YOLO. Detections discarded by upstream thresholds/NMS cannot be recovered from raw data.

## 3.4 Three Run Modes

| Mode | Purpose | **Output** |
| --- | --- | --- |
| **Raw only** | Completes expensive inference first and postpones postprocessing tuning | One SQLite project with raw data and metadata, but no final working rows yet |
| **Raw + Postprocess** | Runs inference while generating an initial postprocessed result | One SQLite project with raw, final, parameters, and provenance |
| Replay | Regenerates results using existing raw data | A new SQLite project containing copied raw data, recalculated final results, and parameters; the input file is read-only |

Both single-video and Batch tasks support all three modes. Batch tasks read settings when each actually starts; running tasks do not change parameters. Pausing/stopping commits completed cache frames; the unfinished tail is not a complete video.

Raw consists of detections already output by YOLO/tracker and saved before custom postprocessing; it is not unthresholded network tensors. **Manual points** and interpolated rows in working annotations cannot serve as raw data or restore candidates already discarded upstream.

**Selecting raw data:** Click **Choose raw**. If the currently open result contains embedded raw data, a prompt first asks whether to use it: **Yes** mounts raw data from the current result directly, **No** opens an external file dialog, and **Cancel** retains the original input. If the result has no embedded raw data, select an external cache or another result database with embedded raw data directly. Raw is displayed immediately after selection, without automatically computing postprocessing or replacing current working annotations. Raw IDs are italicized; the Raw / Preview suffix in **Current frame** reflects the actual source at the current frame.

When a cache is mounted, clicking **Choose raw** again exits Raw / postprocessing cache preview and returns to the formal review layer without deleting the cache. To replace the cache, exit and click again to select one. Parameter changes alone do not trigger replay; compute manually with **Center here** / Update / **Full replay** in **Postprocess settings**.

Parameter configuration and testing are in the separate **Postprocess settings** window. Before / After only prepares the range; **Center here** applies it and computes. Opening the window itself does not recompute. Completed intervals coexist with remaining Raw, and closing the window does not unload green range bands. Raw and results can both be explicitly edited; result changes are not written back to Raw by default. See [Postprocessing Tests](04_Inference_Postprocessing_Tests.md) for detailed **Apply to Raw**, **Reprocess range**, and **Save preview** workflows.

**Follow progress** follows detected frames. Boxes shown during inference are temporary results. During a run, the result database saves temporary postprocessed rows in batches; at completion, a transaction writes back data cleaned across the entire video. Use state in metadata to determine completeness. A rate of `0.45x` means approximately 0.45 seconds of video processed per second; paused time is excluded from active processing duration.

After inference completes, an empty review session may load results automatically; existing annotations still require confirmation. Load remains available for formal loading; previewing and preview edits do not mean current review data has been replaced.

## 3.5 Dual-Confidence Procedure

**Conf floor** in **Inference** is the low threshold for retaining candidate boxes; **Conf main** is the high threshold for normal matching and identity creation. With **Dual confidence** enabled in the **Postprocess settings** table, observations between the low and high thresholds only support confirmed identities; when disabled, **Conf main** is unavailable and processing uses the single **Conf floor** threshold.

Main detections complete all associations first, then low-confidence observations supplement identities that remain unmatched. The current implementation requires the same raw ID, matching class, reasonable distance and dimensions, and no clear competition from neighboring bees or duplicate detections. Low-confidence boxes do not create new IDs; they are real observations rather than interpolation and retain observed coordinates and original confidence. The diagnostic path shows `low_conf_support`. Filling short gaps remains controlled by **Gap recovery**; backfilling estimated positions is separately controlled by interpolation switches. See [Video Ch. 7, Lesson 12 · 19:36](https://www.youtube.com/watch?v=GOuwlBghwIk&t=1176s).

**Low Conf Max Seconds** limits how long an identity can continue using only low-confidence observations after the last main detection, defaulting to 1 second. Beyond this limit, low-confidence continuation stops rather than indefinitely retaining an old ID; a main detection resets the timer. This is a conservative trial starting point, not a validated optimal threshold. Existing **Low Conf Hints** are only reconnection scoring hints and cannot replace Dual confidence.

**Conf main** can be adjusted directly for replay. Lowering **Conf floor** can only use candidates already present in the raw cache; boxes discarded by YOLO or its tracker cannot be recovered through replay and require rerunning inference. Replay can reproduce the corresponding stream routing using the configuration saved in an existing cache. GUI editing sessions use these switch semantics: disabled means a single threshold; after **Apply**, `confidence_policy=dual_stream_v1` is saved. Existing sidecars and CSV are not rewritten, and the currently selected scene preset is not replaced.

## 3.6 Classes, Model Mapping, and IDs Groups

Class configuration is read at application startup. It can also be changed through **Edit** and Add / Remove in **Display** → Others → **Classes**, followed by Apply to save immediately and update class controls. Restart after editing settings.ini directly. Classes in saved projects are not automatically rewritten by configuration changes. Opening CSV / SQLite compares file classes and asks whether to add classes currently missing. See [Classes and Interface Language](20_Settings_and_Performance.md#2051-classes-language-and-interface). See [Video Ch. 4, Lesson 01 · 00:04](https://www.youtube.com/watch?v=e3ITx2qaUNQ&t=4s).

```ini
[classes]
0=class1
1=class2
2=class3
3=class4

[id_groups]
1=class1
2=class2, class3
3=class4
```

Each classes entry uses a nonnegative integer YOLO output class number as its key and an annotation class name as its value. Class names must be nonempty and unique; multiple is reserved for mixed interface states, and names must not contain commas, semicolons, or vertical bars. Manual **Change class**, Box additions, and Tracking initial-class lists use this configuration; new inference results and **YOLO ROI Assist** use the same numerical mapping rather than inferring classes from devices or filenames.

Numerical id_groups keys determine top-to-bottom group order. Each entry can list multiple configured classes separated by commas, without assigning a class repeatedly. In the example above, class2 and class3 share the second table. Ungrouped classes, other classes in external files, and mixed identities spanning multiple groups appear in the automatically generated Other section; original classes are not deleted.

Postprocessing replay uses the class mapping and species-role numbers recorded in the raw file to prevent the current INI from reinterpreting historical raw data. Species-specific postprocessing retains the scope defined by its presets; other class combinations should use General or disable the corresponding species rules. This configuration does not automatically convert species-specific algorithms into models for other species.

## 3.7 Single-Video Procedure

1. Select a model in **Inference**, inspect **Training info** and classes, and confirm **Conf floor**, **Conf main**, IoU, **Image size**, **Max detections**, Augment, and NMS. See [Video Ch. 4, Lesson 02 · 01:22](https://www.youtube.com/watch?v=e3ITx2qaUNQ&t=82s).
2. Select the device, half, batch size, pipeline, and output directory in **Control**.
3. First use a short video or trial run to check target scale, classes, candidate count, and actual device status.
4. Select **Raw only** or **Raw + Postprocess** and click **Start**; use **Pause** to suspend and Stop to terminate.
5. After completion, check results and sidecars. If review data already exists, load the result through the **Load** confirmation procedure.
6. When tuning postprocessing, replay the same raw input to isolate upstream changes; see the postprocessing test instructions.

Actual GPU use is determined by worker device detection and runtime information. half is limited by device, model, and runtime support; batch size and pipelines affect throughput and memory, and larger values are not guaranteed to be faster. **CPU Workers** are not multiple independent GPUs. Cache replay does not rerun the model; changing model parameters does not recalculate existing raw data.

![Fig 3-1](../figures/Fig_3-1_progress.png)\
*Fig 3-1 Check the output folder and progress on the control panel. The model has processed 17 of 432 frames.*

To restrict the detection area, see [Regions of interest (ROI)](12_ROI_Operations.md).

To select videos from a boutlist, reuse indexes or record output paths, see [Chapter 16](16_Boutlists_and_Review.md).

> **Example · Bumblebee poses in two arenas**

Use this preset for two vertically stacked arenas with one bumblebee per arena. These starting values were checked with a three-point **YOLO26l Pose** model on an RTX 5090. Try a short clip first.

1. **Open the video.** In **File**, select the source video. Check orientation, frame count and frame rate. In **Calibrate** → **ROI**, clear Enable for the first run so a saved region cannot hide a bee.
2. **Select the model.** In **Inference** → **Model**, browse to a trusted bumblebee Pose checkpoint. Confirm that the task is Pose. In **Keypoint setup**, check the roles `head`, `thorax` and `abdomen`. You can change their display names independently.
3. **Apply the preset.** Open **Inference** → **Control** → **Settings**. Select **Bumblebee (individual tracks)** to group by track ID or **Bumblebee (upper and lower circles)** to group by region. Click **Use reference**, then **Apply / Close**. The dropdown alone shows comparison values. Leave pose interpolation off for the first pass.

   The individual-track preset groups observations by class, track ID and direction axis for heading checks, candidate comparison and optional short-gap filling. Crossing the image midpoint preserves the group. Changing IDs starts a separate group. The two-circle preset assumes one animal per region. It uses inclusion regions when available and otherwise splits the frame into upper and lower halves. Grouping alone leaves IDs unchanged.
4. **Check the inputs.** Return to **Model** and set **Image size** to 1280, **Conf floor** to 0.25 and NMS to **Auto**. The preset uses 0.70 for postprocessing NMS. In **Control**, choose the output folder, `cuda`, half precision, a batch size of 8, `process_integrator`, 2 workers and **Raw + Postprocess**.
5. **Run and keep a baseline.** Click **Start**. Watch GPU and memory use in Monitor. When the job finishes, click **Load** if needed. Verify the video and annotation paths in **File**. Use `Ctrl+Shift+S` to save a separate SQLite project for review.
6. **Review poses.** In the **Pose** section of **Display**, show keypoints, skeleton and direction. Set the direction to `thorax` → `head` in the connections dialog. **Pause**, open Edit → Pose and click Next. Select an instance and a point. Enable Edit points to drag a point or click to place it. Use **Swap points** for reversed labels. Check the surrounding frames for actual rolls.
7. **Save and export.** Save with `Ctrl+S`. Reopen the reviewed database and verify a correction. To create a demonstration MP4, use Export on the File page and check the frame range and picture range.

For a missed bee, enter its ID and use **Edit** → **Pose** → **Add / copy**. Copy a nearby observation and adjust it, or choose **Empty pose**, draw the box and place the points. Save manual work before replaying raw candidates into a separate result.

## 3.8 Batch

In **Select bout**, select rows or leave all unselected to queue every video. **Build indexes** writes to a cache directory or beside each video and fills `pts_index_file`. **Batch inference** adds the videos to the queue and writes successful postprocessed results to `annotation_file`. Choose **Output beside video** to save the SQLite files directly beside the videos. See [Video Ch. 7, Lesson 10 · 13:44](https://www.youtube.com/watch?v=GOuwlBghwIk&t=824s).

**Path list** reads UTF-8 text with one path per line. Relative paths resolve against the list's folder. **Auto per video** first uses the bout's `roi_file`, then the open video's settings or, for other videos, a matching `.roi.json` or fingerprint history. Videos without a region use the full frame. An explicit file that cannot be matched fails that job. The batch table counts active included and excluded shapes. Hover to see the bout's ROI file. In **Select bout**, **Locate** reveals a selected cell's paths, separated by semicolons.

See [Regions of interest (ROI)](12_ROI_Operations.md) for per-video search, settings and candidate filtering.

Open **Batch** and use **Add videos** to add inputs; for Replay, select the corresponding raw caches. Set a common output directory or **Output beside video**, specify a concurrency limit or **Auto**, then click **Start processing**. Delay moves selected pending items to the queue tail, and **Pause**/Stop controls selected tasks; with nothing selected, operations apply to the corresponding entire queue. Each task reads settings when it actually starts; running tasks do not switch parameters live.

Auto treats Jobs as an upper limit. It starts one unmeasured job and waits for two batches and at least two seconds of progress before admitting another. Measured peak RAM and selected-device GPU memory receive a 25% allowance plus a system reserve; each subsequent model is warmed up separately. Resource probes run in the background. Missing GPU measurements keep jobs serial rather than using another GPU's free memory. GPU OOM halves inference Batch and retries the same frames in order; later batches and new Auto jobs use the reduced limit. Batch=1 or model-loading OOM is reported as a failure; admission control cannot recover a driver reset or guarantee memory against unrelated applications.

Concurrency adds video memory, memory, and disk requirements; validate with a few videos first. A failed task must not be treated as a complete inference result; check every task's status and output directory. Removal removes an item from the list and does not delete the original video.

| Control | What to do and check |
| --- | --- |
| **Add media**, **Remove selected tasks** | Start with two short clips and check the queue and destinations. Confirm the selected rows before removing tasks. Manage completed output files separately. |

## 3.9 Interpreting Results

Stable IDs are postprocessing association results; raw IDs are upstream tracking identities. Equal values do not guarantee that IDs in different trials refer to the same target. Distinguish observed positions, short-term holds, backfilled interpolation, and manual changes through source fields rather than box smoothness alone. Complete postprocessing parameters are saved in configuration snapshots for checking with identical input. See [Video Ch. 4, Lesson 26 · 48:18](https://www.youtube.com/watch?v=e3ITx2qaUNQ&t=2898s).

## 3.10 Control Parameters Explained

| Parameter | Purpose | Check After Adjustment |
| --- | --- | --- |
| Device | Selects the requested runtime device; auto is resolved by the backend | Actual detected device and video memory, beyond the selection text |
| half | Uses half-precision inference supported by the device/model | Correct output and improvement in video memory use and throughput |
| **Batch size** | Maximum frames processed by the model in one batch | Throughput, peak video memory, and per-frame wait |
| Pipeline | Selects the inference/integration pipeline | Whether the current mode supports the selected parallel parameters |
| **Batch** wait | Maximum wait in seconds for a partial batch; 0 waits for a full batch or video end | Small-batch latency and throughput |
| Workers | Number of parallel prediction workers in supported pipelines; process pipelines may load one model per worker | **Video** memory for multiple models and CPU contention |
| **Follow progress** | Makes the displayed image follow inference progress | Whether key intervals remain convenient to inspect |
| **Output** directory | Location of current inference results | Space, write permissions, and the actual newly created run directory |

The number of concurrent Batch tasks differs from Workers/**Batch size** within one task. Increasing both levels simultaneously may substantially increase video memory usage; “device usage is not full” should not be the sole justification.

## 3.11 Start, Pause, Stop, and Batch Selection

Start launches a task with the current settings; **Pause** suspends the active task while retaining its process and resources; Stop terminates the current run. Starting again after stopping generally creates a new run rather than unconditionally appending to the original cache tail. See [Video Ch. 7, Lesson 11 · 14:49](https://www.youtube.com/watch?v=GOuwlBghwIk&t=889s).

In the batch window, Start/**Pause**/Stop prioritizes selected items; without a selection, it applies to the entire queue. Start can move selected pending tasks toward the front, while Delay moves them toward the back. Removing a running item stops it first; removing a queue entry does not delete disk output.

> **Example · Retaining candidates while adjusting association**

1. Select a trusted model and configure **Conf floor**, NMS, and size in **Inference**.
2. Complete one inference run with **Raw only** and confirm cache coverage.
3. Load this cache with **Choose raw** and open **Settings**.
4. Keep upstream settings fixed and compare different **Conf main**, identity recovery, and position-generation switches.
5. Compare across Trials using the same original observations, then run **Full replay** when satisfied.
6. Check the complete video result before **Load**, proceed to manual review, and **Save as**.

> **Example · Numerical dual-threshold** **Conf floor**=0.10, **Conf main**=0.40, with **Dual confidence** enabled. A main observation at 0.70 can participate in normal association; a retained observation at 0.25 can only support an existing identity when constraints are met; an observation at 0.08 discarded upstream does not appear in the cache. Changing **Conf main** to 0.30 allows replay; recovering the 0.08 candidate requires lowering the upstream threshold and rerunning inference.

## 3.12 Acceptance Checks

Check video and cache identity, actual device, the upstream parameter snapshot, cache completeness, output location, and the distinction between raw/stable IDs. Spot-check dense targets, occlusions, rapid displacement, and class conflicts separately. Model detection confidence is not identity accuracy; longer stable IDs or smoother trajectories do not directly prove more accurate postprocessing.

## 3.13 Command-Line Inference

The `inference` subcommand launches InferenceWorker without opening the Reviewer window. See [startup commands](01_Basic_Operations.md#131-opening-videos-and-annotations-directly) for the platform-specific equivalent of `Reviewer`. Run `Reviewer inference --help` to list options. Older scripts can still use the `detect` alias.

```text
Reviewer inference --video "videos/example.mp4" --model "models/model.pt" --output-dir "results" --report "batch.json"
Reviewer inference --video "a.mp4" --video "b.mp4" --report "batch.json"
Reviewer inference --input-list "videos.txt" --device cpu --mode raw-only --report "batch.json"
```

The command reads the class mapping from the active `settings.ini`. When switching models, check each numeric class against its name and run one or two test images. Exit code `0` confirms completion. A mismatched class table can still label a correctly located animal as a different species. See [Video Ch. 7, Lesson 15 · 24:20](https://www.youtube.com/watch?v=GOuwlBghwIk&t=1460s).

![Fig 3-2](../figures/Fig_3-2_inference-class-order.png)\
*Fig 3-2 Check the detector class order. Here 0 means bee and 1 means hornet.*

`--video` can be repeated and combined with `--input-list`; duplicate paths are processed only once. The list is UTF-8 text with one unquoted video path per line; relative paths in the list resolve against the list directory, while relative paths in the command resolve against the invocation directory.

```text
videos/a.mp4
videos/b.mp4
```

| Parameter | Behavior When Omitted |
| --- | --- |
| `--model` | Uses inference/model_path in settings.ini or the application's default model path; if the file is absent, reports an error without starting inference |
| `--output-dir` | Uses the configured inference output directory; creates a separate run directory per video without overwriting existing results |
| `--preset` | Uses the inference preset and saved postprocessing settings; loads the specified preset when explicitly supplied |
| `--device` | Uses the saved device, or auto if unset |
| `--mode` | Defaults to raw-postprocess; raw-only is also available |
| `--preview-end` | Last frame to process, with 0 meaning the entire video; defaults to 0 |
| `--report` | Specifies the batch result JSON; always specifying it is recommended for compiled packages and automated calls |

YOLO thresholds, input size, batch, pipeline, decoding, and class mapping reuse the application configuration. All input videos, the model, preset, and Worker are validated before the first task begins; missing required inputs or valid defaults cause an error before inference. Multiple videos run sequentially; if one Worker fails, the error is recorded and remaining items continue. Process exit code 0 means all succeeded; 1 means validation or task failure. The report contains `ok`, each video's input/output directory/exit code, and errors, and is also written on validation failure. The command runs inference and leaves the reviewing interface untouched. For compiled packages without a console, inspect results in the report.
