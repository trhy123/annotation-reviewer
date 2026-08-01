# Annotation Reviewer architecture

## Process boundary

The release contains two independent PyInstaller `onedir` applications.

```text
AnnotationReviewer GUI
        │ command-line arguments, progress output and result files
        ▼
DetectionWorker
```

The GUI owns video review, annotation display/editing, manual-track matching, CSV operations and export orchestration. `DetectionWorker` owns PyTorch, Ultralytics YOLO, tracking, SciPy/scikit-image processing and accelerator selection.

This boundary keeps the GUI package smaller and isolates model-loading or accelerator failures from the interactive process.

## Video backends

### mpv_gl

`libmpv` decodes video and renders into the Qt OpenGL context. The annotation renderer draws OpenGL primitives over the retained video surface. Windows releases bundle a pinned generic x86-64 `mpv-dev` package and set `playback/libmpv_path` automatically.

### cpu_frames

Decoded frames are transferred into application memory. The decoder can be:

- external FFmpeg;
- OpenCV `VideoCapture` as a fallback.

This path can feed Qt/OpenCV raster display and export processing without requiring libmpv.

### mpv_native

The historical external `mpv.exe` window-embedding implementation remains legacy code only and is not exposed as a supported release mode.

## Annotation rendering

### OpenGL

The preferred preview path. Boxes, trails, text and other primitives are submitted to the OpenGL renderer. It does not require PyTorch CUDA.

### Qt/OpenCV CPU

The stable fallback. Overlay pixels and geometry are generated in CPU memory and displayed through Qt raster facilities.

### Legacy CUDA raster routines

Some source-level routines remain for historical compatibility, but the packaged GUI deliberately excludes PyTorch. They are not exposed as a supported mode. CUDA in the Windows CUDA release refers to the external DetectionWorker.

## Manual-track matching and binding

`ManualBindingModel` is the authoritative non-Qt state machine for manual-track
review:

- `working_df` contains formal annotations only, including materialized Final
  ID rows. Candidate and consumed-source rows are never appended to it.
- `candidates` contains diagnostic Match output. Match may refresh this table
  locally, but it does not edit formal annotations.
- `consumed_sources` contains exact snapshots of automatic rows removed by
  Bind, keyed by stable source UID and transaction ID.
- `transactions` records each Bind range, manual track, source UIDs, created
  Final UIDs, position policy and transition settings.
- `final_id_by_manual` keeps one stable Final ID for each manual track across
  multiple Bind operations.
- `rejected_source_uids` records rejected automatic candidates per manual
  track and frame so a local same-class rematch cannot immediately select the
  same source again.
- `finalized_tracks` and `modified_finalized_tracks` store independent
  per-manual-track review locks and fingerprints.

Bind materializes formal Final rows. Unbind removes every derived row carrying
the affected transaction provenance, including later additions or ID changes,
then restores the exact consumed source snapshots. Finalize only audits and
locks the binding structure. Recheck repeats the audit without reopening
structural controls; Reopen unlocks them while preserving transactions and
Final rows.

Candidate generation and human review are separate:

- a matched automatic source starts as `Candidate / candidate`;
- an unmatched manual frame has a blank review state and `manual_only` mode;
- Bind changes the exact requested frames to `Confirmed` and records a
  `final_detected`, `final_manual` or `final_mix` transaction;
- Reject records the current source UID and schedules a local same-class
  rematch;
- Ignore explicitly excludes manual frames;
- editing finalized rows changes the corresponding track to
  `Confirmed · Modified` until Recheck.

`BindingFrameState` and the revisioned, immutable `BindingViewSnapshot` are the
single read model for the Binding table, Finalize audit, action-button state,
Match overlay and timeline bands. Before publishing a snapshot,
`reconcile_working_state()` compares transactions with the actual Final rows in
`working_df`, removes missing UIDs and frames, and repairs effective ranges.
Views therefore cannot retain a transaction frame that has already been
deleted or unbound in the annotation table.

The timeline receives candidate bands and exact review bands separately. Both
are generated from the same snapshot and exact per-frame states, never inferred
from the first and last frame of neighboring segments.

Undo/redo stores annotation changes and binding-model state together. Recovery
stores `working_df`, candidates, consumed sources, transactions, stable
Final-ID mappings, ignored frames, rejected source UIDs and per-track Finalize
fingerprints. Legacy `Bound` states migrate to `Confirmed`. Exported CSV files
strip all `_bind_*` provenance columns and contain formal annotations only.

Manual Summary and Binding tables are rebuilt after explicit manual-track,
Match or Bind mutations and when the Manual tab is activated. Playback and
frame navigation update only the current-frame manual table and Binding
focus-row emphasis.

Binding display segments are version-cached by candidate, binding and
annotation revisions. The first build indexes candidates and transactions by
frame once; timeline, table and review-band refreshes reuse the same segments.
Any manual-overlay mutation clears this cache together with the related
overlay caches.

Closing CSV and closing Manual data are independent operations. Closing CSV
increments the annotation/overlay generations, clears automatic annotations,
Match/Final state and automatic layers, but preserves the video, loaded manual
track and video/bout metadata such as Start, End, Capture, Hive and scale.
Closing Manual data clears manual symbols, trails, candidates, transactions and
audit state while preserving the CSV annotations. Both paths explicitly clear
the active OpenGL packet so stale background results cannot remain visible.

## Detection devices

- Windows CUDA worker: CUDA when available, CPU fallback supported by the same PyTorch build.
- Windows CPU worker: CPU-only PyTorch package.
- Apple Silicon worker: MPS when supported, otherwise CPU.
- Intel macOS worker: legacy PyTorch 2.2.2 CPU stack.
- Linux worker: CPU in the current workflow.

Device probing is performed by `DetectionWorker --probe-device`; the GUI does not import PyTorch.

## Configuration

Platform templates live in the repository root:

```text
settings.windows.ini
settings.macos.ini
settings.linux.ini
```

The build copies one template as the active `settings.ini`. Runtime paths are resolved relative to the release root unless an absolute path is supplied.

Important external-path keys:

```text
detection/worker_path
detection/model_path
decoder/ffmpeg_path
decoder/ffprobe_path
playback/mpv_path
playback/libmpv_path
export/ffmpeg_path
```

## Packaging

The build implementation is in `packaging/build_release.py`. It:

1. creates separate clean Python 3.12 virtual environments for GUI and worker;
2. installs only the dependency set required by each process;
3. builds two PyInstaller `onedir` bundles;
4. combines them into one release suite;
5. downloads and extracts the pinned Windows mpv-dev package;
6. updates the active Windows `settings.ini` with the discovered libmpv path;
7. runs GUI and worker smoke tests with a 60-second timeout;
8. writes `BUILD_INFO.json` and optionally creates a ZIP.

The temporary `.build-envs/` and `build-output/` directories are disposable. GitHub Actions invokes the same build script used for local builds.
