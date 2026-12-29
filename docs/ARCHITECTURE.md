# Annotation Reviewer: Development and Maintenance Guide

## 1. Reading Guide and Project Boundaries

This document is intended for maintainers and AI agents. It describes code responsibilities, data contracts, modification entry points, and validation methods. For user procedures, start with the [User Manual](en/00_Annotation_Reviewer_User_Manual.md); do not put development history, discussion replies, or unimplemented proposals in the formal manual.

This project is a Python/PySide6 desktop application. The interface supports English and Simplified Chinese, and user manuals are maintained in `docs/zh/` and `docs/en/`. Source paths below are relative to the project root. Source code is organized through package imports; legacy forwarding modules are not retained at the root. When changing import locations, update internal calls, process entry points, tests, and packaged resources together. Do not apply Python import-path replacement rules to CSV fields or settings.ini keys.

## 2. Startup, Processes, and Release Layout

### 2.1 Actual Entry Points

| Entry point | Responsibility |
| --- | --- |
| `python -m app.launch` | Calls `main()`, creates QApplication and MainWindow, and enters the Qt event loop |
| `start_annotation_reviewer.bat` | Changes to the project root and launches the module above, preferring pythonw on PATH |
| `ui/window.py::MainWindow` | Holds window state, assembles pages and controllers, and manages the lifecycle |
| `inference/inference_worker.py` | Independent inference process with device probing, cache/replay, and ROI service entry points |
| `packaging/build_release.py` | Builds the GUI and InferenceWorker from their actual entry points and assembles media resources and configuration |

`app/constants.py::application_title()` centralizes the base window title. Source instances are identified by `os.getpid()`; `ui/operations/file.py::update_window_title()` appends loaded-file and dirty-state information. Do not use window titles to determine data identity or operating mode.

`__init__.py` declares a regular Python package and may contain only a package description. Do not mistake it for a legacy entry-point remnant. Cross-process task entry points must be importable through stable package paths and must not depend on a main-window instance or dynamically executed source code.

### 2.2 Paths and Shared Resources

- The source configuration root is determined by application-directory resolution in `app/config.py`; `settings.ini` is the current settings file.
- Source presets are in the root `presets_inference/` directory. Algorithm defaults and the type schema are in `presets_inference/postprocess_schema.json`; the GUI and Worker share this external file, which is excluded from the preset menu.
- A release suite has only one root `presets_inference/` directory. `inference_config.presets_directory()` resolves the same suite root from GUI, InferenceWorker, or macOS application paths.
- The schema and user-editable presets are suite-root `presets_inference/` resources. Do not copy separate GUI and Worker presets back into their respective `_internal` directories.
- On Windows/Linux, the Worker is in the suite's `InferenceWorker/` directory; the macOS GUI may be in `.app/Contents/MacOS`. Test these layouts when changing paths.
- Model, media-tool, output, and cache paths use the existing configuration resolution. Moving a module must not make its directory the new global root.

## 3. Modification Entry Point Index

| Modification target | Read first | Related code |
| --- | --- | --- |
| Window assembly/shared state | `ui/window.py` | `app/launch.py`, `ui/widgets.py` |
| Review queue/external navigation | `app/review_launch.py` | `core/review_queue.py`, `ui/review_queue.py`; source and packaged versions share launch arguments, data validation, and normal loading procedures |
| Playback area/gestures | `ui/video_area.py`, `ui/video_canvas.py` | `ui/input.py`, `ui/selection.py` |
| Bottom playback controls | `ui/transport.py` | `ui/playback.py` |
| Frame numbers, seeking, progress bar, and bands | `ui/timeline.py`, `ui/timeline_widgets.py` | `media/video_timeline.py`, `media/video_pts_index.py` |
| Progress-bar video thumbnails | `ui/seek_thumbnail.py` | `workers/seek_thumbnail.py`; one latest request, a 64 MiB/512-image thumbnail cache, approximate low-resolution decoding and adjacent prefetch, reuse of main-decoder frames, and no control of main playback state |
| Cancelable file loading | `ui/operations/file.py::wait_document_load` | `workers/document_load.py`; independent background sessions, cancellation flags, and load generations prevent stale results from entering the current session |
| Upper-right information area | `ui/info.py` | `ui/operations/metadata.py` |
| Current frame/IDs/Selected ID | `ui/data/current_frame.py`, `ids.py`, `selected_id.py` | `ui/tables.py`, `ui/selection.py` |
| Manual traj/Binding tables | `ui/data/manual.py`, `binding.py` | `ui/operations/binding.py`, `binding_actions.py` |
| Box/ID/Swap/Interpolate | `ui/operations/edit.py`, `interpolate.py` | `core/reviewer_core.py` |
| Filter/derived motion metrics | `ui/operations/filter.py`, `ui/filter_controller.py` | `core/annotation_filter.py`, `workers/filter_query.py` |
| Operation staging | `ui/operations/stash.py` | `core/operation_stash.py`, `ui/timeline.py` |
| Tracking page and control | `ui/operations/tracking.py`, `ui/tracking_controller.py` | `tracking/` |
| Trajectory page | `ui/operations/trajectory.py` | `tracking/trajectory_edit.py`, `trajectory_worker.py` |
| Inference page/parameter window | `ui/operations/inference.py`, `ui/inference_controller.py`, `ui/inference_dialogs.py` | `inference/inference_config.py` |
| Postprocessing experiments | `ui/postprocess_lab.py` | `inference/postprocess_lab.py` and service/evaluation modules |
| Match alignment and review | `ui/operations/match.py`, `binding_actions.py` | `matching/manual_track_matching.py`, `manual_binding_model.py` |
| Camera | `ui/operations/camera.py` | `tracking/camera_tracking.py`, `ui/tracking_controller.py` |
| Scale | `ui/operations/scale.py` | `core/scale_calibration.py` |
| Marker editing and coordinate references | `ui/operations/markers.py`, `ui/marker_types.py` | `core/markers.py`, `rendering/marker_symbols.py` |
| Markers/Events/Boutlist synchronization | `ui/operations/metadata.py` | `app/config.py`, `core/boutlist_fields.py` |
| Boutlist column-name settings | `ui/data/boutlist_fields.py` | `core/reviewer_core.py::read_boutlist` |
| Display/Profiler | `ui/data/display.py`, `ui/operations/profiler.py` | `rendering/`, `app/settings.py` |
| History/recovery | `ui/data/history.py`, `ui/recovery.py` | `core/session_recovery.py` |
| Saving/export | `ui/operations/file.py`, `ui/file_dialogs.py`, `ui/export_window.py` | `workers/annotation_save.py`, `core/annotation_store.py`, `workers/video_export.py` |
| English hover text | `ui/help_text.py` | Content tooltips in `ui/widgets.py` and `ui/inference_controller.py` |

UI pages use the same MainWindow state through ordinary mixin methods; they are not independent windows. Check `self.*` dependencies and signal connections before moving methods. Do not duplicate Session, selection sets, or undo stacks to split code.

The main command area uses a native `QTabWidget` and `setFixedHeight` in `ui/window.py::_build_command_panel`. Its height is read only from `ui/command_panel_height`, with the default centralized in `app/config.py::DEFAULT_COMMAND_PANEL_HEIGHT`. Do not restore height calculations based on each page's sizeHint or add another maximum-height setting.

core/class_catalog.py reads the INI classes mapping from model numbers to class names and id_groups, the numerically ordered class groups. Specific classes are defined only in platform configuration templates. The UI builds ID subtables and class options dynamically; unknown/cross-group identities appear in Other. Inference and ROI Workers receive the same mapping; raw replay uses the mapping and species roles recorded in the source rather than reinterpreting saved raw data with the current INI. Presets still determine the applicability of species-specific postprocessing.

Ctrl+A in an ID table affects only the current subtable. Selections exceeding 512 rows are collected in GUI timer batches, without committing selection state until collection completes; Esc restores the original selection without canceling Tracking or editing. Changes to data, filtering, sorting, or table contents invalidate stale tasks. Obtain the known-ID set once for membership checks rather than copying it for every ID. Class display caches each ID's single/mixed status by data revision; expanded lists show configured items only, and multiple is an indicator rather than a class. Multi-source set_id uses track_ids and keeps the same scope in full replay and incremental indexing, avoiding repeated index rebuilds for each source.

Display's review/verify_before_save master toggle and verify_types/<field_name>/enabled are Boutlist fields INI preferences; there is no per-item Ask. Enabled definitions appear in Verify and must not modify project info_points or enter History. Each save performs verification once; closing reuses the same save flow if saving is required. Verify submits actual bout states only for enabled items and retains disabled items' values; when all are disabled, only Confirm/Back remain. Display → Others controls the save mode and range through display/compact_save and display/save_target_only. Confirm retains default focus in Verify review status; Tracking Space filtering must not consume keys in independent dialogs.

Tracking has four tabs: Track Motion, Templates, Weights, and Advanced. Use scrolling when space is insufficient rather than enlarging the main command area. `tracking/tracking_candidates.py` provides shared candidate generation and color descriptions for normal and pose templates; `tracking_engine.py` separates position acceptance from optional template-update thresholds. Changing candidate/color settings must invalidate old requests and weight-calibration evidence; calibration results from old features must not remain active.

Inference's Monitor entry is on the right of the Control/Model tab bar. `ui/performance_monitor.py` handles only the non-activating window and display; `workers/performance_monitor.py` samples psutil, Windows GetPerformanceInfo, and time-limited nvidia-smi in an independent QThread. workers/windows_telemetry.py identifies adapters through DXGI and provides GPU allocations and owning-process metrics through PDH/WDDM. Hardware names and counts are enumerated at runtime; do not guess mappings between identical GPUs from their names. System and Reviewer columns are separate, with Reviewer covering only the main process and its current children. CPU selection uses system topology and process affinity; GPU selection supports all GPUs, one GPU, or devices actually in use. Closing the window pauses sampling; Controller.close terminates the thread. Do not query GPUs synchronously in a GUI timer or display unsupported metrics as zero. The model-metadata QProcess is separate from formal Inference, validates selection by normalized Path, limits read duration, and disables CUDA only for the metadata process.

## 4. Dependency and Thread Boundaries

### 4.1 Dependency Direction

OperationsTrackingMixin.prompt_tracking_setup confirms identity, class, and initial box parameters before a new Tracking session. Cancel must return before pausing playback, committing Continuous, or creating a buffer. Takeover/resume within the same session does not repeat the prompt; Curve/Camera retain separate flows. TrackingController template_bank retains each target's templates only within the current Session/video and is not persistent; Finish/Cancel do not clear templates, explicitly removing all templates must also remove their cache, and changing video/Session clears the cache. Timeline reconciliation must atomically remap both active and cached engines to prevent old frame numbers when switching targets.

The Tracking deletion-range window creates a Delete buffer only when deletion is actually applied; deletion within an existing buffer preserves its original mode. Auto manual-takeover dimensions and the cursor preview share manual_box_size, preferring current template dimensions. Failure recovery matches from the pre-click engine snapshot and resumes only after two adjacent, reliable confirmations in the tracking direction near the manual point. Alt takeover waits for key release; candidates do not overwrite the manual position. Template/Search buttons remain clickable while running; entering region editing first pauses and ends manual point selection. Space dispatches to tracking/playback according to automatic running/paused or manual-marking state; Enter on Tracking performs Start/Pause/Resume. PlaybackFocusFilter in ui/input.py centralizes main-window keys and blank-area focus; page buttons, checkboxes, and dropdowns must not intercept them or affect independent dialogs.

Tracking ID may be blank; refresh_choices does not preallocate an ID. The setup dialog accepts blank input and allocates an unused ID after Start is confirmed; Cancel does not modify panel identity. search_offset is the source-image pixel offset of Search center minus Template center at the latest template sampling; manual corrections and recovery must not zero it. template_area_box supports linked-reference-box drawing and hit testing rather than replacing the actual matching box. Search dragging copies mutable engine position/weight state to avoid modifying an in-flight request; cancellation restores the original state and creates no annotation. At a low-score pause, ordinary left-click can specify a manual position; guided recovery must preserve the current frame already reached but not yet marked.

The Selected ID continuous-segment cache is keyed by Session, navigation_revision, active ID, and frame bounds. Navigation buttons reuse segment ranges rather than rebuilding all frame sets. Per-row Video/video_path/video_name fields are outside the annotation contract and are excluded from loading, table projection, and output, while project-level video-association metadata is retained. Duplicate columns in legacy SQLite working tables are removed and row digests rebuilt within the save transaction; schema cleanup must not be recorded as per-row manual edits.

UI calls core, matching, tracking, media, rendering, and workers. Background algorithms must not import MainWindow, page classes, or QWidget. Using QtCore signals does not make a background task part of the UI.

`workers/` contains SQLite saving, video export, matching, and decoding tasks. Inputs should be snapshots or task data, with outputs published through existing signals/queues; worker threads must not read changing widget values.

Model inference runs in the independent InferenceWorker. The GUI must not import torch/ultralytics directly to read model information or preview configuration. ROI Assist and full-video inference follow existing mutual-exclusion/queuing rules to avoid unintentionally loading multiple models on one device.

### 4.2 Inference Postprocessing Modules

`inference/inference_engine.py` retains model inference, decoding, video lifecycle, and result output. `inference/postprocess/` provides appearance, filtering, confidence, motion, identity, relink, occlusion, interpolation, and cleanup algorithm mixins by responsibility. They share one BeeBehaviorAnalyzer trajectory state, without independent copies or reverse imports of the engine. geometry supplies stateless box geometry calculations.

pipeline.py schedules stages through a per-frame FrameContext, and later stages consume earlier outputs. pipeline.frame/relink/finalize in `presets_inference/*.json` stores execution order, also written to effective configuration snapshots. Preserve dependency order for frame/finalize; relink can order recovery-strategy priorities. New stages require coordinated registration, dependency validation, presets, and tests. Configuration still controls parameters and feature toggles.

After algorithm changes, run lifecycle, dual-confidence, raw cache replay, postprocessing experiment, and historical-output comparison tests. Worker source hashes include postprocess source code. The GUI imports lightweight pipeline configuration validation only; opening the parameter window must not load a model.

### 4.3 Validity of Asynchronous Results

Tracking, exact seeking, postprocessing experiments, and similar tasks carry generation, frame, or session identities. After frame navigation, manual correction, video changes, or template/parameter changes, reject old results rather than allowing them to overwrite new state.

Cancellation usually requests cancellation and ignores late results; a returning button handler does not imply that underlying work has stopped immediately. Preserve existing cleanup order and process-exit handling when closing windows.

### 4.4 Shared operations and local access

Scope `AR_REVIEWER_DISCOVERY` by settings path. Use `QLockFile` and atomic replacement for the user profile. The adapter exposes cached tool definitions, reads the current session on every call and extends revisions with a session identifier to reject stale edits after restart. Isolate discovery files in tests. Explicit `offscreen` and `minimal` launches skip the desktop OpenGL probe. Use the native platform for GPU checks.

`ui/reviewer_bridge.py` serves a local user socket and `scripts/reviewer_mcp.py` adapts it to stdio. `ui/reviewer_ai.py` uses Qt network requests or child processes and the same tool registry. Store read-only, per-action approval or always-allow mode and image permission per provider. Stop on a project change and recheck revisions independently of playback position. Append-only box and gap edits validate the tail UIDs before undo restores the previous index and column types. A `reviewerLocalOnly` surface may appear in a capture, but generic controls cannot read or operate it. `reviewerPrivate` also masks the area or prevents window capture. Tutorials and MCP use the same `check_surface` policy to mask populated password fields. Reuse visible `control` verbs and native `canvas` handlers where possible. For structured parameters, validation or intermediate previews, register a typed method in `ReviewerAPI` and test readback, apply and undo.

`ui/reviewer_providers.py` handles HTTP routes, content, model lists and embeddings. `ui/reviewer_codex.py` owns the dock's stdio child. Query capabilities with `model/list` and send effort in `turn/start`. Persistent threads use a built-in provider so desktop clients can resume them. Closing, switching projects, cancellation and idle cleanup affect only the process owned by that dock. In-app threads disable external MCP servers. The external bridge checks access on each call and checks revisions on writes. Disabling access retires the token. Run `tests/test_reviewer_api.py` and `tests/test_reviewer_automation.py` with the isolated fixtures and local mock services.

In `settings.ini`, `_ai_key_order` in `app/settings.py` orders `[ai]` by the `PROVIDERS` and `EMBEDDINGS` menus. Keep the field order up to date when adding settings. Preserve the full key names for each endpoint’s credentials and model lists. Keep personal profiles out of all three platform templates.

Test `AssistantDock` with an isolated settings file and the offscreen platform. Verify the **AI** button immediately precedes **Open Boutlist**, check both docking and floating, and confirm that `discover` excludes the dock and its credentials even when floating. For conditional controls, initialise the project, draft, worker or preview state first. Exercise unavailable actions as rejection checks. A signal-blocked dispatch only verifies routing. Test actual changes separately on a copy, then undo and compare. The export backend mirrors the preview. Batch and queue controls are available for Auto and OpenGL.

`ReviewerAPI.tools` derives MCP schemas from the shared registry. Tests compare reads and actions by name. The in-process `snapshot` stays local. Set `reviewerChoices` only on reviewed workflow button boxes. Mark only reviewed workflow prompts with `reviewerPrompt`. Read a token with `window_info` and validate it and the selected label in `dialog_choice`. Keep permissions, passwords, native file pickers and generic confirmations private. Mask `reviewerPrivate` areas in window captures. For `image(layer="source")` check the decoded frame and use an explicit space when moving anchors. In headless tests isolate settings, drain save threads and deferred messages, close the window, then remove temporary files. Use `python -B -m pytest tests` to include function tests. Keep Git history and `docs/build` scripts available.

**Reuse rules for new features**

1. Put behaviour in the existing domain layer. The GUI, Python, MCP and the assistant share validation and commit paths. Route annotation writes through existing commands and undo. Check the data revision and any frame or selection the operation depends on. Explicitly targeted range edits can survive navigation.
2. Expose new user-facing state through `ReviewerAPI`. Extend an existing command where possible. Register independent operations in `_read` or `_actions`. Document typed arguments and nested structures, then align `_schema` and runtime checks. External writes require write access and a revision. Keep live objects, credentials and authorisation prompts private.
3. Give controls stable attribute names and dialog scopes. Reuse `reviewer_controls` for clicks, choices and tables. Accept domain arguments for complex edits so they work independently of screen position, focus and language. Specify the coordinate system.
4. Freeze long-running work on the GUI thread and perform it in a worker. Register `job_start` and call `job_end` on success, error and cancellation. Verify the output separately from launch.
5. Include new analysis inputs in the snapshot and document time evidence, coordinate system and missing values. Reuse the backend and versioned changes (currently `annotation-box-delta/1` for boxes). Check the starting state, coverage, final match and data validity for each new replay type. Import reads data without executing bundled code.
6. Before merging, test a temporary copy for success, invalid input without mutation, read-only rejection, undo, readback and relevant replay or background work. Set `QT_QPA_PLATFORM=offscreen` and run `python -B -m pytest tests/test_reviewer_api.py tests/test_reviewer_automation.py tests/test_reviewer_workflows.py tests/test_script_export.py`. Update the relevant sections of chapters 16 and 17 in both languages, translations and checksums. Keep transient development version numbers out of descriptive documentation.

Use `window.reviewer_api.capabilities()` to inspect in-process operations. Call `api.call` on the GUI thread. From a worker, use `api.submit` and wait for its Future off the GUI thread. Python and MCP use the registry in `ui/reviewer_api.py`. The method signatures determine the tool schemas. The `snapshot` object is available only to in-process Python and Script.

```python
api = window.reviewer_api
state = api.call("state")
page = api.call("annotations", start=10, end=20, limit=500, offset=0)
view = api.call("image")  # png bytes and separate requested/overlay frame numbers
project = api.call("project")
snapshot = api.call("snapshot", history=True)
api.call("seek", frame=15, allow_actions=True)
```

During a seek, the canvas may still show an earlier picture. Measure from the rows. A snapshot includes applied unsaved changes. Run `snapshot.export(new_folder, mode="history")` on a worker without Qt calls. See [chapter 21](en/21_Python_API_and_MCP.md) for external calls, controls and revision checks.

`scripts/reviewer_mcp.py` uses stdio with the client and a per-session local socket with the GUI. The GUI checks permission and runs handlers on its own thread. There is no TCP listener or arbitrary Python evaluator. Add new widget types in `ui/reviewer_controls.py` and register semantic operations in `ReviewerAPI`. Keep Qt out of exported scripts.

For saved results, run from the project root with the source environment

```python
from core.script_bundle import export_sqlite
export_sqlite("reviewed.sqlite", "new_folder", mode="history",
              ranges=[(10, 50)], track_ids=[1, 2],
              outputs=["trajectories", "paths", "summary", "distances"])
```

`core/script_bundle.py` writes isolated snapshots. For `mode="history"`, `core/script_history.py` groups rows by track, preserves row order and interpolation neighbours, and applies the editor to affected tracks. Global commands use the full table. The undo archive stores a rule outside the command constructor payload for compatibility. Set `interpolation="auto"`, `"legacy"` or `"current"` at export time.

For `mode="saves"`, `core/script_journal.py` checks the snapshot revision inside a read transaction and reconstructs the earliest consistent save by reversing row changes. It exports forward box deltas restricted on both sides of a change. No database paths, raw undo objects or row UIDs are needed for replay. `examples/analysis_example/reproduce.py` runs both during export and as a standalone script. Package the matching utils files and licence texts with the GUI. Preserve the saved geometry contract and avoid applying camera or scale twice. Run `python -m unittest discover -s tests -p test_script_export.py -v` after changes.

## 5. Data States and Transactions

### 5.1 Session Data

`core/reviewer_core.py` manages source annotations, working data, and EditCommand. Source rows, manual input, match candidates, final bound rows, and pending Tracking buffers are distinct layers. Display refresh must not implicitly write previews into the formal working table.

IDs and source UIDs serve different purposes: IDs identify objects, while source UIDs track consumption/restoration of specific source rows. Match unbinding, rebinding, and conflict decisions must not rely solely on numeric IDs.

### 5.2 Navigation History

`ui/browse_history.py` maintains separate transient histories for frame positions and object selections within the current video. Manual navigation uses `browse_navigation`, object selection uses `browse_selection`, playback display does not enter the stacks, and internal undo navigation uses `browse=False`. Restoration uses suppression guards to prevent duplicate entries. A progress-bar drag creates one entry, and continuous steps merge within 500 ms. Reconcile picture references after indexing; individual manual points retain image identity, while a complete manual trajectory stores its name only. Do not put navigation operations in Session.commands.

### 5.3 Three Undo Levels

1. TrackingBuffer, Trajectory, and Continuous use lightweight local history before commit.
2. Finish/Apply commits a group of changes as the corresponding EditCommand/History transaction.
3. Independent save tasks write disk SQLite/recovery snapshots.

Frame-by-frame tracking must not deep-copy the entire Session or write a full History snapshot for each step. Changes to replay/undo require tests for creation, overwriting, single-point deletion, range deletion, Redo, and cancellation.

Filter applies Rows conditions to individual records, then aggregates matched rows for IDs conditions. Rules permit only controlled operators and All/Any groups, without executing user expressions. Background work uses data snapshots; data/query generations validate results, and measurement caches do not change with playback frames. Continuous pending changes and local undo must also invalidate query snapshots; navigation_revision, used for identity/frame indexing, is insufficient by itself to detect coordinate changes.

Use matched rows freezes stable row UIDs and three-part manual-point identities; ordinary ID/Range must not expand the precise scope. Delete/Class are currently supported; other tools require releasing the scope. Automatic changes use one incremental command with target_uids. Core affected_index queries the UID index directly, then intersects frame/optional identity restrictions; full-replay masks use the same intersection. With mixed manual sources, the existing manual_state_snapshot and Session replay state form one undo. _manual_history_owner prevents duplicate internal commands in History while retaining command archival. Do not convert filter results into an ID×Range Cartesian product.

Operation Stash stores automatic operation input records and manual drafts per video in the recovery directory's `operation_stash/` subdirectory, making them available across launches without entering annotation edit History. Staging stores inputs only and does not replace annotation Recovery or formal results. Endpoints record PictureRef and are reconciled atomically after indexing; Use/Send restores inputs only. QDialog instances must not use window as an instance attribute that shadows QWidget.window(), on which the global input filter depends.

The stash table locates entries by stable draft keys; sorted display row numbers must not directly index backend entries. New creates a draft at the current frame; Connect/Add point modifies the selected draft and maintains last_frame and its picture reference. Column widths use tables/operation_stash/column_widths and are saved when the window is hidden. Filter ignores completely blank conditions and empty groups; without valid query results, display the original table and disable precise filtered editing rather than treating those rows as a valid match set.

### 5.4 Metadata Contracts

The opened or selected destination supplies the current annotation path. Saving removes self-referential annotation path metadata, including legacy keys. Per-row source_annotation_path preserves the source of imported rows. The Boutlist field is configured separately.

`info_points`, `info_events`, `scale_calibration`, Camera data, manual binding data, and position sources are file contracts rather than Python module names. Events share a start/end frame structure; point events use start=end.

`set_window` accepts start_frame or end_frame independently; an absent field retains the previous value, while explicit None clears it. Incremental execution, full replay, confirmation previews, and Boutlist mappings must preserve this meaning. Clearing point fields must include empty values in Boutlist synchronization rather than filtering out None and skipping an explicit user clear.

Complete Scale JSON is written to result-database metadata; Boutlist can map both the brief scale summary and complete JSON independently, updating only the user-confirmed current row. `core/boutlist_fields.py` maps canonical fields to actual column names. Reading and writing must use the same mappings; blank mappings disable items, and duplicate target columns are rejected.

### 5.5 Boutlist Editing

`ui/boutlist_dialog.py` provides nonmodal Select bout, while `core/boutlist_edit.py` provides raw-text cell transactions and independent per-file Undo/Redo. The main window owns the editor; closing the dialog or switching bouts does not destroy undo records, which are not persisted after application exit. Direct cell edits bypass canonical field mapping and annotation History. Successful in-application metadata write-back must notify the editor to refresh; content-version checks reject overwriting other external changes, and explicit refresh clears obsolete records. When changing shortcuts, check focus priority in the main window, independent dialog, and cell editor.

### 5.6 Display Settings Transactions

`display_settings_values()` collects UI drafts, and `display_settings_group()` defines the group of each persistent key. Save an effective-value snapshot at startup; restoring the same values clears the unsaved marker. Save settings writes only the selected scope and updates its snapshot after success. Replace `_boutlist_field_mapping` only after column-name settings are written successfully; data reads/writes must not read column-name input fields directly.

BoutSelect displays original column names, order, and cell text read by `BoutlistEditor`; opening bouts and synchronizing metadata separately use `read_boutlist()` and `canonical_columns()` to produce an internal view that consumes mapped columns without duplicate aliases. Do not use the internal view directly for display. Boutlist read conflicts and bidirectional synchronization use `boutlist_values_equal()`: integer identities/frame numbers compare exactly, floats allow serialization differences, and JSON compares recursively. Keep the file's own `annotation_metadata` separate from inferred Boutlist metadata; even empty SQLite files must retain file metadata for comparison. A simple ratio must not replace structured calibration; valid complete calibration can be selected as a whole, with ratio and calibration synchronized together.

### 5.7 Opening Associated Files

`core/annotation_links.py` resolves container-independent source dictionaries for automatic annotation→video association. `ui/operations/file.py::auto_open_annotation_video` reads current annotation/Boutlist sources and selects candidates. New storage formats should supply source dictionaries and reuse this entry point; parsers must not assume all SQLite files are reviewed annotations. Existing SQLite raw caches retain their dedicated preview entry point.

### 5.8 Saving Results

`annotation_writer()` writes directly to the destination. It creates new destinations exclusively and writes updates or confirmed replacements of existing databases in a SQLite transaction. The save worker stops accepting Esc before it first writes to the destination. `resolve_raw_source()` prefers embedded project raw data, then recorded paths and same-named files beside source annotations, verifying source identity. `OperationsFileMixin.prepare_save_raw_source()` provides locate-source/save-without-raw/cancel choices on the GUI thread. The choice enters only the frozen snapshot and updates the current session after success; Workers do not show dialogs. Annotation projects without raw data are valid. Explicit omission uses metadata.raw_storage=omitted, and raw-table/reference cleanup belongs to the same save transaction; GUI prechecks must not delete database contents. An uncommitted empty database without column metadata must produce a clear error rather than an empty SELECT or a supposedly valid empty annotation.

If a new save fails before committing, cleanup is limited to the file created exclusively by that operation. An existing database is never unlinked during save. Normal close uses `finalize_result()` to attempt checkpoint/DELETE journal mode, skipping busy or unwritable cases; never manually unlink results or active WAL/SHM files. If a saved project is missing before window closure, retain memory data and request save confirmation rather than exiting because dirty was previously false. SessionRecoveryStore deletion accepts snapshot files only; directory cleanup is limited to direct session subdirectories of sessions and must preserve SQLite and other non-recovery files. Never recursively delete the parent of an external manual snapshot.

`core/annotation_store.py` defines result databases with application_id and schema version; do not identify a result database as a raw cache solely from its `.sqlite` extension. `AnnotationSession.load_annotation()` retains its internal name and reads legacy CSV or reviewed_detections into the same DataFrame according to format. Neither this name nor session.csv_path determines disk format; recovery pickle and editing algorithms retain their existing contracts.

Each video has one result database containing frames/raw_detections, raw_metadata, reviewed_detections, raw_sources, metadata, events, history, history_commands, manual_edits, and save_transactions. raw_sources records provenance without creating external dependencies. When metadata raw_storage=embedded, loaders resolve raw_cache to the current database path; do not persist a dependency on the file's own name. Stable `_review_uid` values must persist rather than being recreated on every load. First-line compact JSON is promoted to disk metadata and reconstructed as same-named in-memory columns on load to reuse existing widgets and algorithms; empty working tables must also save metadata.

ResultStore uses single-writer WAL/FULL transactions. Ordinary Save freezes added/modified rows and deleted UIDs through Session UID change tracking. `save_delta()` reads and updates only those rows while committing metadata/events/history and insert/update/delete audits; success clears only changes for that save version, retaining edits made during background saving. Loaded rows and save_revision come from one read transaction, and saving rejects overwriting newer versions committed by other instances. Document-load generations prevent old save tasks from changing a new document's path. Schema, row, and audit changes roll back together; closing a write connection performs checkpoint. Annotation saves use finalize=True to attempt a nonblocking return to DELETE journal mode, retaining WAL if concurrent connections prevent it. Inference does not change modes by default; read-only connections must not ignore active WAL or manually delete active auxiliary files.

For Save as to a nonexistent new file, a trusted baseline is cloned with SQLite backup before applying the dirty-row transaction. prepare_save records _save_clone_source and the expected version, and ResultStore.copied_source confirms the actual source copied. Reject publication if the source version changes or a target appears first; do not write sparse snapshots into an empty or unrelated database. Raw data, audits, and command archives travel with the full database copy. Initial import, provenance-field upgrades, segment export, Undo/Redo rebuilds, whole-table Camera changes, and untracked external materialized changes fall back to full comparison. Unchanged command archives are not copied or encoded repeatedly; changed History payloads can still be large, so do not claim the entire save process scales strictly with dirty-row count. Reopened history_commands remain read-only. Existing content-addressed pickle recovery is retained, with full comparison on the first save after recovery.

Save/Ctrl+S writes back to current SQLite; first save from CSV requires selecting SQLite. Save as/Ctrl+Shift+S adds date/time to the default name and offers new SQLite or Legacy CSV; Save does not append time by default. CSV is compatibility export only: it neither switches the working database, clears dirty state, nor writes back Boutlist annotation_file. CSV includes public fields, first-line compact JSON, metadata.json, and read-only edit_log, without raw data, command archives, or row audits. With Target only active, both Save and Save as write the selected intervals to an independent destination. A segment export leaves the active full project, its dirty state and its Boutlist link in place. Segment frame numbers remain unchanged. Any included raw data and history can retain their original coverage. export_frame_range records the saved range. source_annotation_path retains per-row provenance, with a full first-save upgrade allowed for legacy databases. Manually added/interpolated rows do not inherit raw-row references from templates; binding alignment uses raw_frame to retain the original observation frame when the result frame changes. Projects with different raw_source_id values cannot be appended, preventing foreign raw ordinals from pointing into current raw data. Appended legacy CSV without verifiable raw identity retains legacy_raw_det_index/legacy_raw_frame diagnostics without current raw-row links. Additional column names must not differ only by case; saving explicitly rejects such names and preserves the original database.

InferenceWorker and batch entry points write raw and reviewed data through the same database connection; raw_metadata state describes the inference cache, while metadata state describes processing results. Commit each raw batch before working rows referencing it. On interruption, raw may be ahead of reviewed, but reviewed must not reference uncommitted raw data. Raw only uses the same project format and opens read-only raw preview when has_reviewed=false; normal reviewed loading must not switch to raw preview. Pause/interruption commits pending rows before publishing events, and final cleanup replaces corrected rows within one result transaction. raw_det_index and frame correspond to raw det_index; interpolation/manual additions do not fabricate raw source indices. The GUI freezes required rows through prepare_save, and AnnotationSaveWorker writes them in a background thread using the existing snapshotReady protocol. Command parameters containing DataFrames, arrays, integer keys, and tuples use JSON type encoding; pickle is prohibited as a SQLite loading protocol. history_commands archives parameters and undo states without reinjecting the current undo stack. Save as inherits raw and audit records through SQLite backup before synchronizing the working table; legacy independent raw imports copy only once, and transaction failure must not leave partial raw data. CSV remains compatible input/export; Boutlist and external manual trajectory formats are outside result-format migration. Inference launch configuration and control files reside in the system temporary directory, while result configuration is stored in database metadata.

GUI saves clear the legacy command archive. The three checkbox states select full save with Undo/Redo, ordinary save with summaries and audits, and compact save. Full saves write a versioned, compressed JSON replay state to `history_undo` in the same transaction as the result rows. Annotation snapshots store differences against the committed rows by stable UID. Session commands, manual trajectory and camera snapshots use the existing undo engine on reopen. Archives require the matching database revision. Unrecoverable summaries appear in gray.

## 6. Frame Identity and Timeline

### 6.1 Authoritative Numbering

Recognition and annotation use actual decoded image order, numbered consecutively from 1. Container PTS is not necessarily equivalent to `frame/FPS`. PTS gaps must not be expanded into nonexistent images.

`VideoPtsIndex` manages the image timestamp index; `VideoTimeline`, `PictureMapper`, and picture refs support identity verification for new edits while indexing is underway. Post-index reconciliation involves Session, undo/redo, Tracking buffers, templates, Trajectory, Camera, and manual input.

Do not guess how to reorder original CSV data when publishing an index. Only new edits with verifiable image identities use the existing mapping mechanism. Unresolvable identities block final output through existing states such as `UnresolvedPicture`, rather than substituting the nearest timestamp.

### 6.2 Playback and Exact Paused Seeking

Playback and exact paused seeking use different scheduling. Paused seeking must publish only after the image matches the target identity; do not update the Overlay frame number while continuing to display the old image.

mpv time-pos requires the correct time origin and image-index mapping. Any time-conversion change requires regression checks for PTS intervals, nonzero start times, forward/backward seeking, reverse playback, and reopening saved results.

In both presentation modes, `workers/playback_decode.py` decodes reverse blocks forward and delivers their pictures in descending order. After a seek, the first block targets about 0.75 seconds at the selected speed, subject to the memory budget. For example, 50 fps at 2× targets 75 pictures. The playback clock starts when the first buffered picture is presented. While that block is displayed, the worker prepares the preceding block. Later blocks are capped at 256 pictures and start at a keyframe within the block range when possible, avoiding repeated decoding of long GOPs.

A semaphore bounds the total of active, queued, and decoding blocks to three. All three share the `Reverse MiB` budget. With 0 (Auto), the limit is the smaller of 4 GiB and one eighth of available RAM after the system reserve. Playback samples memory pressure once a second and sizes upcoming blocks accordingly. When diagnosing stutter, check whether the ready queue repeatedly empties and whether measured decode throughput can sustain the requested playback rate. Additional buffering can absorb short interruptions when throughput is sufficient.

## 7. Coordinate Chain

| Space | Contents |
| --- | --- |
| Source | Original per-frame image coordinates; basic units for annotation centers and box dimensions |
| Camera/expanded canvas | Stabilized reference canvas produced by camera motion transforms |
| Widget/display | Screen coordinates after view zoom and pan |
| Metric | Centimeter measurements supplied by the Scale model |

Canvas picking must invert display mappings to reach the correct original-image position. Tracking template matching uses original images; stabilized images must not be treated as another uncompensated input and compensated twice.

Scale stores `source` or `camera_canvas` space and original constraints. Missing required Camera transforms must not silently change calibration space. Origin/Axis origins are separate from Scale measurement; representative scale_px_per_cm cannot replace complete variable calibration.

## 8. Cooperation Between Tracking, Trajectory, and Camera

### 8.1 Tracking

`tracking_models.py` defines settings and buffers, `tracking_matcher.py` performs template matching, `tracking_predictor.py` supplies search predictions, and `tracking_worker.py` manages tasks. The UI controller determines interaction, acceptance/rejection, pacing, and commit.

Multiple templates can be scored independently in parallel, but inter-frame prediction and template Evolution update sequentially. Only a winning, accepted template evolves; rejected results must not contaminate the original template, position predictor, or buffer. Tether references the original template, and pose search uses the original template as its reference rather than accumulating scale/angle frame by frame.

Mark offset is defined in template coordinates and transformed by the recognized pose into the final annotation position. Assist must keep the manually/automatically specified point inside an acceptable local box, protected by center and size limits. Late Assist results must pass both session and frame-version checks.

tracking_weights.py manages shared effective weights for Fixed/Calibrated/Adaptive. Match.components/evidence stores only existing matcher components, with at most 12 standard candidates and a fixed bound on pose-background evidence; do not accumulate additional evidence per frame. Candidate generation and the five scoring formulas remain unchanged, and automatic weights do not let color/edges generate new candidates. Motion does not learn from background differences. Calibrated computes at template sampling/explicit calibration; Adaptive updates at low frequency from trustworthy accepted results only. Worker copies and existing generation checks isolate late results. The UI retains separate fixed inputs and read-only effective percentages; do not feed automatic display values back into inputs.

### 8.2 Trajectory

Trajectory scope is selected through the Trajectory tab's A - B range, `<N>` mode, and the shared All frames checkbox. `<N>` mode restricts the editable window through CurvePreview.scope, while frames/original retain the complete source trajectory for the preview. Navigation materializes existing curve deformation and switches windows without committing History or automatically reapplying fitting parameters. Window-mode local undo stores full control state for cross-window undo, and Apply collects all pending coordinates across windows. Rendering and fitting use edit_frames/edit_positions rather than rebuilding the entire trajectory dictionary on every frame change. Camera expanded-canvas transforms must retain HUD and event information in caller video_info. Camera HUD and the Display HUD camera toggle are synchronized; saving either settings group saves both corresponding states.

The five Trajectory tools are Edit, Draw, Smooth, Redistribute, and Transform. Preview algorithms are separate from canvas controls. Results must preserve original frame order, and missing-frame filling requires explicit options. Redistributing points along a curve changes speed interpretation and is not merely a display effect.

Check preview generation again after background curve/smoothing calculations finish. Apply commits the entire segment once; Discard restores the pre-preview state. Handle dragging and parameter changes must not prematurely create multiple complete Session history entries.

### 8.3 Camera anchor

Camera anchor tracking reuses the template engine but targets an anchor slot rather than an object ID. Commit enters Camera state/History instead of ordinary object annotations. Preserve slot count, other existing slots, and out-of-range frames; do not mix Class, object Assist, or ordinary object Alt addition into anchor sessions.

### 8.4 Keypoints, event import and replay

- Point tracking uses `ui/point_tracking.py` and `tracking/pose_tracking.py`. Use the existing Tracking buffer and commit path. A point-only row stores the median of visible coordinates in x and y, with zero extents. Only a saved automatic box rule (`box_nodes`, `box_padding`) derives a box from points. Keep independent detector boxes intact. Use `core.pose.point_geometry` for edits, interpolation and trajectory previews.
- `core/boris.py` reads one media observation, pairs state transitions by subject, code and modifier, and checks timing. Never execute project code. Keep `boris_events()` local to the current video view. Display the original code and prefix internal keys with `BORIS · `. Map by type or call `point_pairs` to pair points by subject, modifier and captures. Produce the native type, frame range and optional note for one `commit_info_events` command. Keep source references out of the session, history and SQLite.
- Both startup replay (`app/review_launch.py`) and **File → Script** use `ui/script_replay.py`. Verify ZIP and directory input, step zero, playback and a project left open during preview. Use the separate tutorial runner for scripted GUI input.

## 9. Boundaries Between Inference and Match

### 9.1 Inference and Replay

Raw caches contain observations after upstream filtering, not original network tensors. Changes to Conf floor, NMS, the model, and similar settings require inference again to obtain previously unavailable candidates. Conf main and postprocessing modules can replay cached candidates.

Postprocessing experiments distinguish Current drafts, Reference copies, and Showing results. Do not present a newly calculating draft as the result currently displayed. Trial comparisons across alternatives use the same original observation anchor; equal stable IDs in different alternatives do not establish the same object.

#### Poses and shared ROI

- `core/pose.py` keeps `pose_json` in decoded pixels. Frame and candidate index pair raw attributes with boxes. Reviewed rows use extension columns. Existing detection files need no migration.
- `Inference → Model → Keypoint setup` saves roles and labels by model fingerprint in `[pose_profiles]` for future runs. `Display → Pose → Keypoint setup` changes the open project's `pose_profiles` metadata. Both preserve model keys and order. Replay the raw cache to recalculate checks after changing roles.
- `Edit → Pose` uses shared selection, `control`, `canvas`, single-instance `update_box`, undo and Script replay. Each edit targets one instance in the current frame. Swapping two points keeps the keys and skeleton. `[pose_styles]` uses roles, defaulting to the original names. `[pose_display]` stores visibility, arrow style and connections for each ordered set of keys and roles. Reuse `MarkerStyleDialog` for style editing. Preview and export share `rendering/pose_overlay.py`. Export takes a snapshot of display options and projects points before cropping.
- In `Display → Pose → Connections` add edges for any skeleton or choose an arrow from the first point to the second. The default uses `thorax` → `head` when available. Both bumblebee presets check those roles independently of the display arrow and use 0.7 NMS. Bumblebee (individual tracks) groups by track ID without requiring an ROI. Bumblebee (upper and lower circles) uses enabled inclusion regions or falls back to the upper and lower halves of the picture. Turns are flagged for review. Pose interpolation is opt-in. `POSE_GAP_MS` defaults to 100 ms of missing observations at the pipeline frame rate.
- Edit uses `core/pose_edit.py` for geometry and named point interpolation. Existing box, point, interpolation and trajectory commands preserve point provenance. Discover the shared option controls under `pose.options`.
- In `File → Import → Select`, check or override the detected reader. Tracker trajectories are read-only references. The first `000000.npz` block, a Pose CSV with named nodes or a single-video SLP creates a separate SQLite overlay. Open that database as an annotation to edit it. Import runs no model. Use Event types to match BORIS references.
- `inference/model_adapters.py` loads Ultralytics detection and pose checkpoints, ONNX, TensorRT and TorchScript exports with embedded metadata, and supported Torchvision Faster/Keypoint R-CNN state dictionaries. Use trusted files. TensorRT needs compatible GPU libraries. Optional source worker packages live in `.worker-packages/`, separate from media libraries.
- `inference/sleap_bridge.py` runs SLEAP-NN single-stack U-Net confidence maps with bilinear upsampling and no stem. Choose a single-instance or centroid model, or pair identically named `.ckpt` files in sibling `centroid` and `centered_instance` directories, each with `training_config.yaml`. Package the model from its details dialog to open one `.arpose` file without YAML or a separate SLEAP installation.
- Markers and Events have separate editors but share `edit_reference_note`, frame navigation and PTS tooltips. A marker uses `marker_notes[key]` for its frame. An event uses its existing `start/end` range. Both store `ids` separately from text. Query links with `core.markers.annotation_links(metadata, frame=…, track_id=…)`. ID edits flag overlapping links for review to avoid relabeling entire events across partial edits. Legacy notes remain text.
- `Calibrate → ROI` uses `annotation-reviewer.roi` v1. Start with the union of included shapes or the entire image, then subtract exclusions. With Snap enabled, cycle fitted edges and the original with Tab, accept with Enter, cancel with Esc or hold Alt on release to bypass. `RegionPanel.search_options()` supplies the same parameters to manual and batch search with five samples by default. `core.inference_roi.find_shapes()` filters by size, ranks and scales the candidates. `[roi]` and `[roi_search]` in `settings.ini` store defaults. A separate `roi-history.ini` beside it stores regions by video fingerprint. Show defaults to checked and is independent of filtering. Tracking and inference share ROI while manual edits, existing annotations and camera anchors stay unrestricted. Filter by box center, constrained box (`fit_box`) or any point role (`apply.filter=keypoint` with the role in `apply.keypoint`). Missing, occluded or low-confidence points (below 0.5) fall back to the box center. Local model assistance uses the same filter and input mask. Changing the input mask requires new inference. Candidate filters can replay a complete raw cache. Batch jobs can use history, sidecars, manifests, SQLite, the current template, per-video shape search or no ROI.

### 9.2 Match

Candidate computation and identity confirmation are separate. Binding-row frame snapshots are precise action inputs; Link selection must not expand table-row frame scopes. Handle low-frame-rate resolution gaps separately from actual GAPs.

Maintain Detected/Mix/Manual position policies independently of identity policies. Mix is an explicit position compromise, and Transition handles source changes rather than global optimal smoothing. Binding changes require regression checks for source-row consumption, unbinding restoration, class conflicts, same-frame uniqueness, and Finalize review blockers.

## 10. Overlay and Performance

`rendering/overlay_data_store.py`, `overlay_scheduler.py`, and `trail_overlay_store.py` manage drawing data and caches; Qt raster, retained OpenGL, and optional trail shaders are distinct paths. Export has independent composition/encoding tasks. GUI export always follows global Overlay renderer. rendering/qt_export_renderer.py consumes the same FrameOverlayPacket and uses QPainter without creating an OpenGL context. rendering/hud_renderer.py shares HUD appearance between preview and export, while rendering/export_annotations.py handles final cropping and HUD. ui/export_crop.py manages independent image selection, and ExportSettingsDialog in ui/file_dialogs.py is a nonmodal confirmation window. Video ranges and crops reside only in MainWindow.export_selection, not INI.

Default HUD font sizes and positions are centralized in rendering/hud_renderer.py::HUD_DEFAULTS. hud_layout arranges populated items by horizontal/vertical anchors and priority. Each UI type has independent color, font size, outline, and position through display/hud_<type>_<field>, with display/hud_<type> as the master toggle; do not restore a uniform global font size. Closing or canceling Export settings retains the current video's range inputs and File-page preview; only changing videos resets them.

Shaders calculate gradient appearance by image age; explain fallback when unavailable rather than silently changing trajectories. A small number of Tracking interaction boxes remain Qt-drawn. Avoid per-frame scans of all accumulated buffers, full DataFrame rebuilds, and unbounded caches.

Sidebar derived queries use `session.navigation_revision` to distinguish data generations, including working-table identity, save-change revision, and index-rebuild revision. Bounded trajectory frame-number, summary, and frame-bound caches do not enter Session copies or recovery files. Current-row coordinates are still read immediately; automatic Selected ID tables also inspect changes in the two Continuous local undo stacks, while frame changes update focus only. Paths that update display columns in place without incrementing data generations must clear table-content caches, as Compact metadata/Camera save synchronization does. Manual trajectories, Binding, and pending Tracking content follow their own update sources rather than Session generation alone. Trajectory picking caches must also distinguish before/after ownership, visible windows, and screen transforms; canvas rectangle caches depend on image/widget dimensions, zoom, and pan.

Scale's floating QFrame inputs use the playbackInputPopup property to retain focus and native keyboard behavior. PlaybackFocusFilter handles focus only on main-window mouse/key events and does not traverse drawing events.

Performance validation fixes the video, frame range, templates, displayed content, and speed limit. Separate initialization, decoding, matching, packet preparation, rendering, encoding, and disk-write costs. Offscreen tests do not establish that real GPU/driver paths are usable.

Session owns complete SQLite metadata; DataFrame.attrs carries only raw_source_id needed for import verification. pandas deep-copies attrs during column selection, slicing, and grouping; do not put complete project parameters or raw_metadata back there. Frame/ID indices use position arrays grouped by numeric columns, preserving actual working-table row labels, and are built only once during loading.

ID statistics and selection highlights are cached separately: selection changes update native selections only, and sorting locates existing items through row() without refilling cells. Data revisions, filtering, and leaving Inference preview recheck content caches. Top summaries for small multiselections reuse selection/data generations; more than 24 IDs display counts only. Large-selection frame unions/intersections use one grouped aggregation; current-object and arrow processing filters only the current frame without per-ID current-frame queries. Color mixing is determined as soon as the first different color is found.

Selected boxes counts sum track_index row counts for selected IDs and cache by navigation_revision and selection; do not fall back to current-frame counts. IDs x/y ranges use source-image centers of currently visible rows, ignoring nonfinite values and sharing the other statistics' content cache.

Origin axis_preview_point is transient canvas state, not Session or settings data. Before the first click it follows source-image mouse coordinates; fixed candidates follow existing Origin/Camera coordinate space. Qt and GL static Overlays share the preview origin. Preview is forced visible without changing the Axis toggle and is cleared when selection ends.

The File panel updates on activation. Inference counts come from reviewed_detections in the selected disk file, excluding raw data and pending working rows; the cache depends on modification times and sizes of the file and active WAL. Unsaved edits must not invalidate disk statistics. Camera loading selects the first motion record and first keyframe record per frame rather than building complete small tables frame by frame. Qt raster preview does not start unused OpenGL retained-layer compilation; prepare snapshots when switching back to OpenGL. Trail compilation groups arrays first, and Catmull-Rom sampling uses fixed-size batches while preserving sample counts, breaks, and frame order.

## 11. Type Configuration and Lightweight Previews

`core/type_catalog.py` defines Events/Verify validation, INI key expansion, and event-label parsing. Type defaults belong only in `[event_types]` and `[verify_types]` in the three platform INI templates; each internal identifier stores enabled/name/color/band/tip or enabled/question/column/sync/kind/options/tip/option_labels/empty_label respectively. `_configured` distinguishes unconfigured from an explicitly empty list. `ui/type_settings.py` supplies draft configuration tables. Grouped saving activates Verify definitions; Event types supports immediate valid previews, Close accepting the current configuration, and Cancel/× rolling back the current draft. Definition order keys preserve user order, and only Save settings persists changes. Deleting definitions must not delete result events or verification values. Event definitions travel with display/export packets, and result metadata retains definition summaries. Boutlist verification synchronization requires Enabled, Sync, a nonempty mapping, and an existing column simultaneously; info_points JSON must not bypass these conditions.

`ui/seek_thumbnail.py` quantizes hover positions to at most approximately 256 locations and merges nearby keyframe requests when indexing is ready. Independent low-resolution FFmpeg decoding in `workers/seek_thumbnail.py` outputs RGB24 raw pixels at known dimensions without a PNG encoder. Thumbnails may approximate keyframes, do not participate in picture identity, and do not enter the formal frame cache. Main requests take priority, stale decoding can be terminated, and idle work prefetches neighbors. The cache has dual 64 MiB/512-image limits. ExactPausedFrameDecoder handles formal paused positioning; the wheel accumulates targets from the pending seek frame, and new requests cancel old decoding/callbacks without reducing formal positioning accuracy.

Only completed thumbnail images for the same video, index version, and dimensions enter the bounded cache. Stale requests must not publish as the latest result, but their valid images can serve nearby previews. Nearby cached images still indicate approximate frame numbers and cannot change formal frame identity or navigation position.

## 12. UI Text, Tooltips, and Manual Maintenance

- Show the resolved value of Auto in parentheses in both the control and its list. Identify a pending result or required choice explicitly. Keep display text separate from stored choices during refresh and language changes.
- Group related commands in task order. Use names that identify their targets. Check spacing and overlap in both languages at supported display scales. Allow scrolling on narrow panels. Fixed command panels inherit the page background.
- Use a highlighted pressed state for toggles and disable unavailable actions. Prefer colour together with text or symbols for status thresholds.
- End each QLabel preceding an input or combo box with a colon. Align the first column left and the others right. Display and edit x and y as integer pixels and frame numbers as integers. Retain computational precision for transforms, tracking and unedited observations.
- Write manuals around user tasks, current controls, defaults, outcomes and limits. Omit change summaries, version comparisons and layout history. Verify the terminology in both languages against the UI. Keep compatibility identifiers in the persistence protocol.

General explanatory tooltips and dynamic message templates are centralized in `ui/help_text.py`; pages reference them through `help_message()` and `set_help()`. Preset-specific parameter descriptions remain in the `tips` dictionaries of `presets_inference/*.json`, read by `inference.inference_config.preset_tip()`. Missing, blank, invalid-type, or unreadable entries display `--` rather than built-in replacement explanations. Input-content tooltips may update directly inside widgets.

Rules: labels explain meaning; input fields/dropdowns show current contents only; buttons/checkboxes explain actions. Table parameter names explain parameters, while numeric cells show values. `bind_label_help()` binds existing adjacent widgets without changing layout; special layouts require explicit binding. Content tooltips for original statuses, exception details, and paths may reuse those contents rather than duplicate fixed explanations.

`app/i18n.py` retains a translation recipe for UI text created through `tr()`. The localized widgets in `ui/widgets.py` register weak bindings for captions, placeholders, and help; language changes refresh these bindings without rebuilding the window or document. Table items are resolved through their owning table because Qt may delete or replace them. Plain strings remain user content, and combo values and configuration keys remain canonical. History and render-worker serialization retain plain text snapshots. New text should use the shared translation entry point and named placeholders for dynamic values. Do not interchange UI labels, object IDs, and configuration keys as business-decision inputs. Do not introduce a full multilingual framework at this stage.

When adding settings, update semantic explanations, units/ranges, activation timing, storage locations, relevant manuals, and tests together. Manual files use 00–15 prefixes with chapter numbers and multilevel outlines internally; after deleting old files, update all links rather than retaining duplicate version entry points.

Run `python docs/build/build_manual.py --md-dir path/to/output` to merge both languages into dated Markdown files. Use `--docs` and `--output` for one language. Missing folders or chapters report an error without writing output. The script validates file/heading numbering and links, creates GitHub-style anchors from current complete titles, rewrites cross-file links, copies chapter-local assets, links external project resources to their actual files relative to the output instead of copying them into `_assets/_project`, and preserves code regions. Generated files are not editing sources.

## 13. Validation Matrix and Commands

### 13.1 Minimum Checks

Run from the project root in an environment with the required dependencies:

```text
python -m compileall -q app core ui workers media rendering matching tracking inference
python -m app.launch --smoke-test
python -m unittest discover -s tests -v
python inference/inference_worker.py --probe-device --device cpu
```

`--smoke-test` validates entry-point imports; it does not open a real video and complete every operation. Use `QT_QPA_PLATFORM=offscreen` in a headless environment, but do not claim that this validates OpenGL/mpv drivers.

Some historical comparison tests depend on reference commits in the current Git repository. Tests on a copied temporary source tree require read-only Git context or an explicit report that those tests cannot run. Real model/video regression requires suitable assets and explicit execution conditions; report skips rather than counting them as passes.

#### 13.1.1 Headless testing and font rendering

Choose the least expensive path for each check.

- **Offline data and replay.** Use `core.script_bundle.export_sqlite` or run `python reproduce.py --verify` in an exported package with reference results. No Qt window, video or screenshot is needed.
- **Controls and state.** From the source root run `python -B -m unittest discover -s tests -p "test_reviewer_*.py" -v`. The tests default to `offscreen` and use isolated settings and in-memory annotations. Assert against `state`, `annotations`, controls, history and permissions directly. Request a PNG only when testing image output. The official client round trip skips when the optional MCP SDK is unavailable. Install `mcp>=1.20,<2` in an isolated development environment to run it. GUI tests need the Qt event loop and do not require desktop captures or pointer movement.
- **Canvas and text.** On the tested Windows installation, Qt `offscreen` initially reported zero font families in `QFontDatabase.families()`. Letters, numbers and Chinese characters all appeared as boxes. A family name alone cannot supply missing glyphs. Set the platform in a fresh process and load fonts after creating `QApplication` but before constructing widgets. This example uses installed fonts only. On other systems substitute readable files and family names with appropriate language coverage.

```python
from pathlib import Path
import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
fonts = Path(os.environ["WINDIR"]) / "Fonts"
for filename in ("msyh.ttc", "arial.ttf", "consola.ttf"):
    if QFontDatabase.addApplicationFont(str(fonts / filename)) < 0:
        raise RuntimeError(filename)
app.setFont(QFont("Microsoft YaHei UI", 10))
assert all(QFontMetrics(app.font()).inFont(c) for c in "Frame8449蜜蜂")
```

Continue in the same process. For real projects use temporary settings and a database copy. Load annotations with `window.load_annotation(copy_path, metadata_override={}, auto_open_video=False)`. To verify an overlay against video, supply the matching decoded frame with `window.show_frame(frame_id, frame_override=bgr)`. Skip video for state and row checks. Do not save test edits to the working project.

```python
from PySide6.QtCore import Qt
from ui.window import MainWindow

window = MainWindow(raster_only=True)
window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
window.resize(1440, 925)
window.show()
app.processEvents()
api = window.reviewer_api
assert "script_btn" in api.call("controls")
assert "revision" in api.call("state")
window.close()
app.processEvents()
```

For pixel checks call `api.call("image")` before closing to obtain a canvas PNG, or call `grab()` on a specific panel. Check both frame and overlay frame. For asynchronous tasks process events until a condition holds or a deadline expires. To check native Windows font and widget metrics, run a separate process in a desktop session with `windows` as the platform, retain `WA_DontShowOnScreen` and use the system fonts. That path hides the window. Use `offscreen` for a desktop-free test. Neither raster path verifies OpenGL, mpv or GPU drivers.

### 13.2 Checks by Change Type

| Change | Required checks |
| --- | --- |
| Startup/resources | Source PID, GUI startup, Worker probe, Windows/Linux/macOS suite paths, and actual packaged smoke tests |
| Tooltip/UI | Label semantics, content tooltips after value changes, dynamic windows, no accidental wheel changes, and fixed height/width |
| Timeline/decoding | PTS gaps, nonzero time origins, agreement across stepping/dragging/playback, pending mapping, and saving |
| Tracking/Trajectory | Manual takeover, overwriting, single-point/range deletion, local Undo/Redo, cancel/commit, and late results |
| Match | Precise row ranges, source UID, class protection, binding/unbinding, review, and data replay |
| Scale/Camera | Original-image/stabilized-canvas transforms, constraint solving, save/reopen, History, and export |
| Boutlist/saving | Custom mappings, empty fields, duplicate columns, leading zeros/unmodified text, and full Scale output boundaries |
| Documentation | Links, numbering, control names, defaults, actual state transitions, and at least one complete operating example |

`tests/test_help_and_resources.py` covers project titles, shared preset paths, tooltip rules, and centralization constraints; `tests/test_module_boundaries.py` checks background import boundaries. Update relevant tests after behavior changes rather than removing assertions to conceal regressions.

## 14. macOS Portable Packaging, Diagnostics, and Signing

### 14.1 Directory Layout and Configuration Modes

The `.app` contains the GUI, Python/Qt dependencies, nested `InferenceWorker.app`, FFmpeg, FFprobe, and libmpv. Executables reside in `Contents/MacOS` and `Contents/Helpers`, shared libraries in `Contents/Frameworks`, and built-in templates, Schema, and licenses in `Contents/Resources`. No external runtime is required, and user configuration is not written inside the signed Bundle.

The portable ZIP also supplies `settings.ini`, `presets_inference/`, `models/`, `cache/`, and cleanup tools beside the `.app`. Two operating modes are supported:

| Usage | Configuration and relative-path base |
| --- | --- |
| Move the entire portable directory, with `settings.ini` beside the app | Prefer adjacent configuration; resolve models, presets, caches, and output relative to the portable directory |
| Move the `.app` alone, without adjacent `settings.ini` at the new location | Initialize configuration and editable presets in `~/Library/Application Support/AnnotationReviewer/` |

Adjacent configuration takes precedence over existing user-directory configuration. Explicit cache paths take precedence; otherwise, system mode uses `~/Library/Caches/AnnotationReviewer/`. Startup error logs go in the portable directory, or `~/Library/Logs/AnnotationReviewer/` in system mode. The application creates model or result destination directories only as needed and does not include model weights or research data.

If valid configuration is missing or unreadable, the GUI prompts to locate an INI before creating the main window, displays the target path, and copies the selected configuration there. Users may explicitly choose the current platform's default template or cancel startup instead. The GUI and nested InferenceWorker share the configuration directories above for class loading and fall back to `Contents/Resources/settings.macos.ini`, rather than searching `Contents/MacOS` or Windows templates for class definitions. See [Review queue startup options](en/21_Python_API_and_MCP.md#2113-review-queue-startup-options-and-python-calls) for file-opening and review arguments.

External editable presets are separate from the read-only Schema inside the Bundle. The GUI and nested Worker use the same mode regardless of launch working directory. Path tests cover moving the entire directory, moving only the `.app`, adjacent-configuration priority, Windows/Linux portable suites, and Nuitka standalone layouts; macOS Bundle path logic does not apply to other platforms.

A future installed version may place the `.app` in `/Applications` and use user directories; the current portable version introduces no installer or new installation policy.

### 14.2 Building and Acceptance

```bash
python packaging/build_release.py --target macos --arch arm64 --worker-flavor native --clean --archive
```

Signing, notarization, and dependency validation are centralized in `packaging/build_release.py`. After building, checks run from an unrelated working directory for actual GUI-module imports, Worker `device_probe` JSON, FFmpeg/FFprobe, and libmpv loading. Existing portable suites can also be checked without rebuilding:

```bash
python packaging/build_release.py --validate-suite "/path/AnnotationReviewer.app"
```

This check does not create the main window or replace desktop acceptance. `--smoke-test` checks the entry point only and does not establish GUI, video, or OpenGL availability. After downloading, test Finder launch, Gatekeeper, playback, frame-by-frame positioning, CPU/MPS inference, export, and saving on an actual Mac. Linux likewise requires actual Ubuntu 22.04/24.04 desktop acceptance; offscreen tests cannot replace it.

On an actual Mac, also check the system version, download quarantine attribute, and LaunchServices startup:

```bash
sw_vers
uname -m
spctl --assess --type execute -vv "/path/AnnotationReviewer.app"
xattr -p com.apple.quarantine "/path/AnnotationReviewer.app"
open -n "/path/AnnotationReviewer.app"
```

If an ad-hoc test build lacks Developer ID trust, Gatekeeper rejection is a signing-state issue and does not establish a media-code loading failure.

The main repository retains only public build and Release synchronization workflows. Source tests and full builds in the public build workflow are triggered manually rather than automatically on push. To test a particular PR version, select its branch and required platforms, keeping `publish_mode=none`.

### 14.3 Signing and Notarization

Default ad-hoc signing is for testing only and is not equivalent to an Apple-trusted Developer ID signature. Formal distribution requires a valid Apple Developer Program certificate and private key. Configure before building:

```bash
export AR_MACOS_SIGN_IDENTITY="Developer ID Application: YOUR ORGANIZATION (TEAMID)"
python packaging/build_release.py --target macos --arch arm64 --worker-flavor native --clean --archive
```

The build script completes all Bundle modifications before signing Mach-O files, nested Frameworks/Apps, and the outer App from the inside out. Formal notarization uses a local `notarytool` keychain profile rather than repository-stored credentials:

```bash
xcrun notarytool store-credentials "AR-NOTARY" \
  --apple-id "YOUR_APPLE_ID" --team-id "YOUR_TEAM_ID" --password "APP_SPECIFIC_PASSWORD"
python packaging/build_release.py \
  --notarize-app "/path/AnnotationReviewer.app" \
  --notary-profile "AR-NOTARY" \
  --notarized-archive "/path/AnnotationReviewer-notarized.zip"
```

The script requires Developer ID signing, staples and verifies the ticket after successful submission, then creates the ZIP. Do not commit certificates, private keys, or Apple tokens. Supported targets are macOS 13 or later.

### 14.4 Cleaning Portable Configuration and Caches

Preview first, then execute as needed:

```bash
bash cleanup_macos.command --app "./AnnotationReviewer.app"
bash cleanup_macos.command --app "./AnnotationReviewer.app" --apply --reset-portable
```

Actual deletion requires entering `DELETE`. The tool does not delete the `.app`, models, videos, or inference results; editable presets are retained by default and included in cleanup only with explicit `--with-presets`.

## 15. Change Discipline

Inspect the working tree and existing user changes before editing, and state the scope first. For file migrations, use explicit manifests and backups, verify internal references and packaged resources, then remove old files. Do not delete reference notes or data outside the project or synchronize remotes automatically.

Documentation follows current code and validated behavior. Old design notes may supply examples and principles, but unimplemented suggestions, old button names, and historical problem replies must not become descriptions of current functionality.
