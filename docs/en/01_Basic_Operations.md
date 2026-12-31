# 1 Opening, navigating and saving

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## 1.1 Scope and Input Preparation

**Annotation** Reviewer is used to view videos and frame-by-frame annotations, correct identities, positions, and trajectories, and record segment events and spatial calibration. Videos, automatic annotation SQLite files, manual Tracker trajectories, and raw inference caches are separate sources; opening one does not mean that the others have been matched or aligned. See [Video Ch. 1, Lesson 01 · 00:38](https://www.youtube.com/watch?v=gR3ouEQCXrE&t=38s).

When preparing files, retain the original videos and annotation files. Use separate filenames for manually reviewed results. Check the actual loaded paths in **File** rather than identifying a segment solely by similar filenames in the window.

| Input | Purpose | Items to Check |
| --- | --- | --- |
| **Video** | Provides frame-by-frame images | Recording segment, resolution, first and last images, decoded frame count |
| **Annotation file** (SQLite / CSV) | Stores annotation information (boxes, classes, **IDs**, etc.), metadata, and edit records | **Frame** numbers, correspondence with the video, coordinate units |
| **Manual** trajectory (Tracker project .trk / converted CSV) | Provides manual identity and position references for **Match** | Whether the original video is reversed, manual trajectory frame rate, alignment frame |
| raw SQLite cache | Replays **Inference** postprocessing | Original video path, committed frame range, upstream inference parameters |
| **Boutlist** CSV | Organizes segments and metadata in batches | Field mapping, paths, record uniqueness |

**Where changes go**. Model output → load into the project → preview → apply or commit → save to SQLite. Cancelling a preview discards the draft. A committed change is visible in the current project. Saving makes it available after reopening. Optional **Boutlist** synchronization updates paths or fields in the list.

## 1.2 Starting the Application and Identifying Windows

### 1.2.1 Running from Source

Open a terminal in the project root and run `python -m app.launch` in a Python environment with the project dependencies installed. On Windows, use `start_annotation_reviewer.bat`; it changes to the project root and preferentially invokes `pythonw.exe` from PATH, falling back to `python.exe` if unavailable. Use `python` with a console when debugging startup errors.

The startup script sets the runtime cache path `PYTHONPYCACHEPREFIX`, which supports relative paths. The main process and Python Workers that inherit its environment write bytecode caches centrally to the current project's `PYTHONPYCACHEPREFIX`, currently `.pycache/` outside the directory. After moving the entire project and running the script from its new location, the cache is also generated relative to the new project location; existing `__pycache__` directories must still be deleted manually. To use the same policy when starting directly from a terminal, set this environment variable in the project root before running the application.

The source-build window title includes the process PID, for example `Annotation Reviewer GUI [12540]`, to distinguish multiple open instances. After loading a video or bout, the title also displays file/bout information; an asterisk indicates unsaved changes to the working data.

### 1.2.2 Running a Release Package

At startup, a separate process paints and reads back a small OpenGL image. If the graphics test fails or times out, the dialog offers a software canvas and software video decoding for this session. The next normal launch tests the graphics driver again. Startup failures are recorded in `annotation_reviewer_startup_error.log` in the application folder. The dialog shows the actual log path, including when the application folder is read-only.

Run the main application in the release package. Inference tasks are executed by a separate InferenceWorker; retain the dependency directories, presets, media runtime, and inference subprocess alongside the main executable. The `presets_inference/` directory in the release package root is the shared preset source for the GUI and Worker. See [Video Ch. 1, Lesson 02 · 08:01](https://www.youtube.com/watch?v=gR3ouEQCXrE&t=481s).

### 1.2.3 Configuration and inference presets

Source installations read `settings.ini` in the project root. Portable Windows and Linux installations use the directory containing the main executable. On macOS, the file beside the `.app` takes priority. Standalone installations use `~/Library/Application Support/AnnotationReviewer/`. The GUI and InferenceWorker share the same configuration location.

If `settings.ini` is unavailable, Reviewer starts with temporary platform defaults. Expand **Configuration warnings** to see the paths and causes. Temporary settings expire on exit. Back up and repair the affected file, then restart and check the classes and ID groups before editing.

Store inference presets in `presets_inference/`. Reviewer also reads `presets_detection/`. Use UTF-8 JSON with an optional BOM. Reviewer ignores Finder metadata such as `._*`, skips damaged presets and keeps the remaining presets available. If none can be loaded, it provides the built-in General preset. The warning leaves the main window available.

Coordinate, ID list and frame range inputs accept a full-width comma and convert it to a comma followed by a space. File paths and free text retain their original punctuation.

## 1.3 Opening Files

The last row of the **File** tab edits the current unit name, with its label taken from the **Boutlist** mapping (for example bout, trial, or Event). Apply or Enter changes the name with undo support; Sync uses the existing confirmation to update only that mapped name in **Boutlist**. When opening an annotation with a matching **Boutlist** row, resolve any difference in the names in the **Metadata conflict** dialog. Names retain leading zeros and long digit sequences as text.

For the main window layout, see *Fig 0-1* in the introduction.

### 1.3.1 Opening Videos and Annotations Directly

**Locate a file.** Click the path in a save confirmation. In the file panel, clip editor and replay window, click a read-only path or use `Ctrl` + click in an editable path field. Drag to select text.

1. Open a video using the Open menu at the bottom. You can also select a still image in the **Video** row under **File** to open it as a single-frame video. See [Video Ch. 1, Lesson 04 · 10:54](https://www.youtube.com/watch?v=gR3ouEQCXrE&t=654s).
2. Check the first frame, last frame, and current total frame count; monitor status messages while the index is being built.
3. Open the corresponding annotation SQLite file. If import processing options appear, check the source and import method before proceeding.
4. Check the paths of the video and each annotation source in **File**, and compare box positions with the image in **Current frame**.
5. Check image–annotation correspondence at least at the beginning, middle, and end.

`Auto open corresponding file` attempts to find corresponding files in the same folder and **Boutlist**, and prompts for a selection when multiple related files are found. In addition to confirming that the required file or file version is selected, check the source list and box colors/IDs when loading multiple sources.

File paths can also be appended directly to the startup command to open them in **normal mode**, without enabling the verification panel or using an automatically discovered `review_queue.csv`. All platforms use the same parameters; `Reviewer` below is a placeholder for the startup entry point and should be replaced according to the run mode:

| **Run** Mode | **Replace** `Reviewer` With |
| --- | --- |
| Source, all platforms | `python -m app.launch`, executed in the project root |
| Windows compiled package | `./AnnotationReviewer.exe` or the full executable path |
| Linux compiled package | `./AnnotationReviewer` or the full executable path |
| macOS compiled package | `./AnnotationReviewer.app/Contents/MacOS/AnnotationReviewer` or its full executable path |

```text
Reviewer "data/annotations.sqlite" "data/video.mp4"
Reviewer --annotation "data/annotations.sqlite" --video "data/video.mp4" --manual-track "data/manual.trk"
```

Annotations, video, and `.trk` files may appear in any order, and any one type may be supplied on its own. When both annotations and video are explicitly specified, they are used directly without requiring **Boutlist** or using it to locate or replace files. When only one file is supplied, the normal corresponding-file settings still determine whether a corresponding file is found automatically. Relative arguments are resolved against the working directory at invocation; quote paths containing spaces. The general Windows startup script `start_annotation_reviewer.bat` remains available and accepts exactly the same parameters.

Use `--manual-track` (alias `--trk`) for manual trajectories; the `.trk` and manual trajectory CSV / TXT / TSV formats available through the normal opening interface are supported. Manual trajectory CSV and annotation CSV share the same extension, so their roles must be specified explicitly using parameters. Opening follows the normal manual trajectory metadata confirmation dialog: check frame rate, reversal, alignment, and spatial settings rather than automatically assuming they match the video. `--raw-cache` mounts a raw inference SQLite file and uses its video matching checks; a raw cache is not treated as a manually reviewed result.

```text
Reviewer --video "data/video.mp4" --manual-track "data/manual.csv"
Reviewer --annotation "data/annotations.sqlite" --video "data/video.mp4" --raw-cache "data/raw.sqlite"
```

On macOS, the system `open` command can also be used with the same parameter names; absolute paths are recommended: `open -n "/path/AnnotationReviewer.app" --args --review-queue "/data/review_queue.csv"`.

| Control | What to do and check |
| --- | --- |
| **Import annotation database** | Open an existing annotation database. Check the video and frame count, then find a known ID. |

For tracks, poses and events from other applications, see [Importing and matching external data](07_Import_and_Match.md).

### 1.3.2 Opening from Boutlist

1. Configure column name mappings in **Display** → **Boutlist fields** first.
2. Click **Open Boutlist** and select a record.
3. Check the video, annotation file, and manual trajectory paths; unavailable sources may remain empty.
4. Check **Start**, **End**, **Capture**, manual trajectory alignment, and the scale summary.
5. If multiple candidate records refer to the same file, explicitly select the current bout; do not synchronize metadata from another row to the current segment.

If the metadata in the annotation file is inconsistent with that in the boutlist, a **Metadata conflict** window will pop up, where you can select a source and click **Preview** to apply its conflicting values to the working annotation. **Revert preview** restores the values changed by this window and keeps fields you edited separately afterward. **Confirm** applies the selected source and closes the window. Closing the window with × keeps the values currently in use.

See [Creating and Using **Boutlist**](16_Boutlists_and_Review.md) for field formats, example tables, and synchronization procedures.

### 1.3.3 Closing or Replacing Source Files

**File** → **Select** opens an annotation file. If annotations are already open, choose Append to add the new rows or Replace to open the selected document and its history. The source list selects which source Close removes from the current session. Close leaves the disk file intact. Closing a raw cache only detaches the cache association. Closing the video or using **Close** at the bottom, after handling unsaved-change prompts, clears this video's data, selected identities, input ranges, endpoints, events, templates, Camera anchors, staged drafts, and previews; parameter thresholds, rendering mode, and other application settings are retained. Before replacing a video or closing a session, finish uncommitted edits and handle the unsaved-result prompt.

Closing the session clears the canvas, frame counter, grid and coordinate markers. When opening an annotation, each saved display setting takes effect individually. Settings absent from the file retain their current values.

### 1.3.4 Video Indexing and Image Identity

Use **Open Annotation** to open a SQLite or CSV annotation file on its own. The canvas opens at the first annotated frame and supports navigation, box selection, editing, and saving. A thin frame boundary is shown when the file records the video resolution. Otherwise, the view fits the annotation coordinates and leaves the boundary blank. **Export** can draw the annotations on a black video background. Image-based **Tracking**, **Inference**, and video thumbnails require the source video.

The first opening scans decoded pictures in the background to build an exact frame index; progress appears in the lower-right corner. The percentage uses the estimated total until the scan finishes. The scan reads timestamps without retaining full-resolution pictures, uses hardware decoding when available, and falls back to software decoding. An unchanged video reuses its saved index on later openings.

Index caches live under `AnnotationReviewerGUI/pts/` in the system temporary directory. They contain PTS and keyframe lists, not video images. A reusable cache avoids a new scan and its progress indicator.

During indexing, the video frame rate supplies a provisional timeline. You can browse and edit. **Estimated frames** means the displayed number may change. Edits retain picture times or known ordinals for reconciliation in decoding order. If the decoder cannot identify a picture, seek again or wait. Exact export waits for the index.

Existing annotations keep their decoded ordinals. Choose **Wait and save**, **Save estimated copy**, or **Cancel**. The copy will not update automatically. Keep the original session open and save again after indexing. Switching documents cancels queued saves and **Boutlist** updates for the previous document.

Indexing uses the actual number of decodable images rather than treating the container packet count as the frame count. When timestamp-based seeking is unreliable, decoding starts from the beginning of the video and counts images. See [Undo and Recovery](11_Undo_and_Recovery.md#1151-saving-before-image-identity-verification-is-complete) for result verification and recovery procedures.

## 1.4 Seeking, Playback, and View Operations

| Operation | Effect | Impact on Annotations |
| --- | --- | --- |
| Enter a frame number and execute Goto | Seeks to the specified image number | Does not modify positions |
| Previous/next frame | Examines individual frames after pausing | Does not generate intermediate annotations |
| Alt + ← / → | Returns to the previous browsing position / restores the next browsing position | Does not modify annotations |
| Shift + ← / → | Seeks backward or forward by 5 seconds, stepping by round(5 × FPS) frames | Does not modify annotations |
| Mouse wheel / Shift + mouse wheel | Moves backward or forward by 1 / 10 frames per action, respectively | Wheel magnitude does not increase the step per action; rapid actions accumulate the target and cancel obsolete decoding |
| First/last buttons, `,` / `.` | With **IDs** selected, seeks to the first/last frame of their occurrence range; otherwise, seeks to the start/end of the video | Identical to clicking the first/last buttons at the bottom; does not change analysis Start/**End** |
| `[` / `]` | With an automatic ID selected, seeks to the start/end of a continuous segment; when already at that endpoint, can continue to the corresponding endpoint of an adjacent segment | Identical to the segment start/end buttons on the **Selected ID** page |
| Play/pause | Displays continuously or stops | Does not commit edits |
| Reverse, keyboard R | Enables/disables reverse playback | **Set** separately from **Tracking** Reverse |
| Loop | Loops at the effective playback range boundaries | Does not duplicate trajectories |
| **Speed** | Sets the playback rate and the **Auto Tracking** speed limit. **Set** export speed in the export dialog | The source frame rate and CSV frame numbers stay unchanged |
| Click or drag the progress bar | Seeks to the frame specified by the horizontal click position | Pauses ongoing **Auto Tracking** and retains points pending commitment |
| Click a band or symbol marker below the progress bar | Seeks to a frame in the visible range or the corresponding marker frame | May snap to nearby endpoints; distant blank areas do not change the frame |
| Ctrl + mouse wheel | Zooms around a point near the pointer | Does not change original-image coordinates |
| Middle-button drag | Pans the view; wheel-based frame stepping is disabled while the middle button is held | Does not translate annotation data |
| Zoom − / + / R | Zooms out, zooms in, resets the view | Changes only the view |

Hovering over the progress bar or trajectories can display seeking hints; hovering alone should not be taken as evidence that the frame has changed. Check the current frame number on the image. See [Video Ch. 1, Lesson 03 · 09:31](https://www.youtube.com/watch?v=gR3ouEQCXrE&t=571s).

**Seek preview** in **Display** → Others → Accessibility controls video thumbnail previews. Once the file and index are loaded, the application preloads up to 256 base images while idle and retains them for the current video. Moving the mouse along the progress bar immediately displays the nearest cached image; slow movement or a pause of approximately 90 ms supplies a more accurate frame. Previews contain no annotations, do not switch the main image, and do not change the current selection. Width px sets the display width, defaulting to 240 with an allowed range of 80–640; cached images never exceed 240×135 and are displayed proportionally. Approximate images can still be requested before indexing is complete. The preview is hidden when the mouse leaves, dragging ends, the video changes, or the main window loses its active state; when operating other windows such as **Select bout**, passing over the progress bar does not display a preview or activate the main window.

Hold Ctrl while moving over the progress bar to preview the visible image region after the player's current zoom and pan. Regional images are generated on demand and are not included in base-image preloading; after changing the view region, the cache for that region is used. Thumbnails whose image identity has been verified display `Frame N`; base samples and unverified images continue to show an approximate hint.

Reverse playback decodes forward in memory blocks and presents them in reverse order without generating a complete reversed video; entering reverse playback for the first time or seeking to an uncached position requires preparation of an image block. Both `cpu_frames` and `mpv_gl` support Reverse. `mpv_gl` retains the selected rendering mode and displays these decoded frames through the GPU. Consecutive normal wheel events accumulate their target over short intervals while retaining reusable decoding pipelines.

Free dragging of the progress bar must begin within the progress bar area; after pressing, dragging can continue outside that area. The marker area below the progress bar supports clicking only: the target is determined on press and seeking completes on release; dragging cannot begin in the blank area below. See [Progress **Bar**, Bands, and Hovering](02_Interface_and_Selection.md#25-progress-bar-bands-and-hovering) for the complete snapping rules.

![Fig 1-1](../figures/Fig_1-1_guide-zoom-position.png)\
*Fig 1-1 Point at the hornet near the lower left and use Ctrl with the wheel to zoom in there.*

### 1.4.1 Timestamp Gaps and Image Numbers

Inference and annotation use consecutive numbers in actual decoding order, with the first image numbered frame 1. A jump in container timestamps between adjacent images does not insert nonexistent annotation frames. For example, if adjacent image timestamps differ by 0.756 seconds, they still have adjacent numbers as long as the decoded images are consecutive. See [Video Ch. 7, Lesson 24 · 38:59](https://www.youtube.com/watch?v=GOuwlBghwIk&t=2339s).

The image index is built asynchronously. If a target image has not yet been confirmed during paused seeking, the confirmed image is retained to prevent old images from being paired with new annotations. `Frame mapping pending` means image identity still awaits verification; estimated time cannot replace formal image identity in the final save. Existing CSV files are not renumbered by guesswork merely because they are opened.

mpv_gl maps between the player's time origin and the image index. Container seconds, player seconds, and consecutive image numbers are different concepts; multiplying an arbitrary time value by FPS cannot directly infer another. If subsequent analysis uses frame difference/FPS, explicitly state that it uses consecutive-image time rather than acquisition duration including timestamp gaps.

### 1.4.2 Going Back and Forward Through Browsing Positions and Object Selections

**Browse** Back / **Browse** Forward returns to review positions rather than undoing or redoing annotation changes. The application maintains separate histories for frame positions and object selections; neither is written to the result database. See [Video Ch. 4, Lesson 08 · 10:45](https://www.youtube.com/watch?v=e3ITx2qaUNQ&t=645s).

| Operation | Shortcut | Effect |
| --- | --- | --- |
| Position back | Alt + ←, Backspace, mouse back button | Returns to the previous browsing position |
| Position forward | Alt + →, mouse forward button | Restores the next browsing position |
| Selection back | Ctrl + Alt + ←, Ctrl + Backspace, Ctrl + mouse back button | Restores the previous object selection and its frame number |
| Selection forward | Ctrl + Alt + →, Ctrl + mouse forward button | Restores the next object selection and its frame number |

Position history includes progress-bar seeking, frame-number entry, seeking from tables and trajectory points, and jumps to segment endpoints. A single drag records only its start and end positions; consecutive frame-stepping actions no more than 500 ms apart are merged into one entry. Playback, automatic tracking, and automatic next-frame operations do not add an entry for every frame. When going back after playback, the current playback position can become the return point for forward navigation.

Selection restoration applies to **IDs**, specific boxes, and manual trajectory selections, including the active object. Deleted rows or trajectory points are not restored, and data is not recreated. Restoration synchronizes the image, table highlighting, and progress-bar bands; browsing restoration pauses playback and automatic tracking while retaining uncommitted edits.

> **Example · Operation** After inspecting a target at frame 100, seek to frame 800 and then frame 1200. Press Backspace to return to frame 800, and again to return to frame 100; use the mouse forward button to move forward again. After returning to frame 800, seeking separately to frame 900 creates a new position branch; the previous forward branch to frame 1200 is no longer retained.

> **Example · Selection** Select ID 12 at frame 200, then ID 19 at frame 650. Ctrl + Alt + ← restores frame 200 and the selection of ID 12; it does not modify the annotations of either ID.

Each history retains up to 500 entries and is cleared when the application exits. Switching videos rebuilds both histories; reloading annotations for the same video rebuilds selection history. When an input editor has focus, Backspace retains its text-deletion behavior. Alt + left/right arrows accesses position browsing history; holding Ctrl as well accesses object selection history.

Main-window buttons, checkboxes, and noneditable drop-downs do not consume the space bar; clicking the video or an empty area of the main window returns keyboard focus to playback. Text fields and separate dialogs retain their own keyboard operations. X / C decreases/increases speed through the **Speed** presets, and Z switches between 1× and the most recent non-1× speed; speed memory lasts only for the current run. Class cycling uses Alt + C. Keyboard shortcut R controls Reverse (the R button in Zoom resets the view, while the O button in the shared area of the **Edit** tab opens the staging window). These seeking shortcuts do not intercept normal input in text fields or dialogs.

## 1.5 Saving Annotations and Exporting Data Tables

### 1.5.1 Committing Versus Saving

Finish in **Tracking**, Apply in **Trajectory**, and Apply in **Scale** commit the current operation to working data; they do not directly complete a SQLite save. History records committed operations; recovery snapshots support recovery after interruption and likewise do not replace formal output.

### 1.5.2 View unsaved changes

**History → Unsaved changes (n)** shows the pending rows from **History**. In **History**, a bold asterisk in the Time column marks these rows. One row can represent several edits or values, and the count includes the items in those rows. Values imported from **Boutlist** are pending until the annotation is saved. A recovery snapshot without a saved baseline can show a summary of recovered changes.

- Use **Undo** or **Redo** in the window to move one step in the same sequence as the main **History**. For an older edit, select its row and click **Undo to selection**. The confirmation lists the selected edit and any later steps that will also be undone.
- To restore only one item, select its row, choose the field, marker, event interval, or anchor at the specified frame in the list below the table, and click **Restore saved value**. The entry shows the saved → current value. When values depend on one another, the program indicates which related value also needs to be restored. These restorations change working data and enter History.
- Closing the window keeps the current edits. When the working annotation returns to its saved state, the title asterisk and the **File** tab’s **To be saved** marker clear.

### 1.5.3 Saving Procedure

1. Complete the current edit: use Finish/**Cancel** in **Tracking**, Apply/**Discard** in **Trajectory**, and Apply or cancel in **Scale**; end Continuous editing.
2. Check keyframes, both trajectory ends, identity transitions, and metadata.
3. For a full-project save, click **Save** (Ctrl + S) to write back to the current SQLite file using its existing filename. When formally saving an old CSV for the first time, select a SQLite destination; the default filename contains no date and time.
4. Use **Save as** (Ctrl + Shift + S) to retain an intermediate version or export a legacy format. The default filename has a `YYYYMMDD_HHMMSS` suffix. Choose SQLite result, Legacy CSV or Registered metric CSV. In Display → Others → Save, enable `Target only` to save final annotations within the analysis intervals defined in **Markers**. Either save command asks for a separate destination with this option enabled. A segment copy leaves the active project and its **Boutlist** entry in place. Clear the option to save the complete working annotations. This option is independent of the save verification switch.
5. When save verification is enabled, record the actual verification status of each item in the window; only questions enabled in **Display** → **Boutlist fields** are shown. Incomplete items may remain unchecked; do not falsely claim verification merely to save. After Confirm, wait for the background success message; Back cancels saving. See 22.8.2 for legacy CSV interchange and Chapter 22 for registered CSV analysis.
6. If prompted to write back to **Boutlist**, check the record and fields before choosing; this is separate from writing the annotation SQLite file.
7. Reopen the output and spot-check keyframes and metadata.

### 1.5.4 SQLite Output Scope and Contents

A full save outputs working annotations and their metadata. Output limited to **Start**–**End** includes both endpoints and preserves original video frame numbers; for example, output for 1000–1200 still starts at frame=1000. Working data outside the range is not removed from the session as a result.

With **Target only** selected, both **Save** and **Save as** ask for a separate SQLite file for segment output. The active project, unsaved edits and **Boutlist** link stay in place. Reopen the copy and check `reviewed_detections` for the saved range. Any included raw detections and audit history can cover frames outside that range.

For a 248-frame video with frames 1–112 marked as the target, enable **Target only** and click **Save**. Choose a new file. Its working annotations cover frames 1–112. To save all edits in the original project, return to it, clear **Target only** and click **Save**.

The data-area table is a viewing and selection interface. Save / **Save as** saves the current working annotations rather than exporting the currently highlighted table cells. The working table and original raw data are saved in separate tables; raw rows are not mixed into working annotations. A loaded project or the inference cache for the same current video is included in the SQLite annotation file at save time; explicitly **Load result** in **Inference** first when postprocessed results are required.

`info_points`, `info_events`, `scale_calibration`, and similar fields store analysis metadata. The complete Scale JSON is saved in the annotation file; **Boutlist** can write back both a short scale summary and the complete JSON according to field mappings. Do not retain only x/y while deleting identity and source fields and then treat the file as a complete reviewed project.

See [Output data and scientific analysis](22_Output_Data_Analysis_Guide.md) for incremental saves and CSV export, and [Boutlists, review and synchronization](16_Boutlists_and_Review.md) for the review queue.

## 1.6 Check Order for Common Problems

- **Boxes appear misaligned with the image:** First check image identity frame by frame, video–CSV pairing, and index status, then inspect the **Camera** coordinate transform; do not begin by translating all boxes globally.
- **No boxes after opening:** Check whether the current frame has data, the source is loaded, and display/class filtering and the experimental layer View are correct.
- **Frame numbers do not start at 1 after Save as:** Partial output preserves original video frame numbers; this is expected.
- **Export is slower than playback:** Export requires decoding, rendering, and encoding; the player's real-time behavior does not guarantee export speed. Check rendering and encoding configurations separately using a short segment.
