# 16 Boutlists, review and synchronization

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## 16.1 Purpose and Scope of Each Row

A **Boutlist** is a standard CSV table in which each row organizes one bout for review: video, automatic annotations, manual trajectories, and alignment/analysis metadata. It facilitates opening bouts individually and writing back brief information; it does not store all frame-by-frame boxes or replace annotation SQLite files. See [Video Ch. 7, Lesson 01 · 00:03](https://www.youtube.com/watch?v=GOuwlBghwIk&t=3s).

Before a batch run, check the video, index and region paths of the selected rows. For model settings and progress see [Chapter 3](03_Inference_Operations.md).

One video may contain several analysis segments, but distinguish them with explicit bout_id values and ranges. Always verify the selected row before writing back; a video filename alone does not identify the intended row.

## 16.2 File Creation Procedure

1. Create a CSV with a UTF-8-capable spreadsheet tool or text editor, using the first row for column names.
2. Enter a bout identifier and an existing video path in each row; leave frame-by-frame annotation and manual file fields blank if unavailable. See [Video Ch. 7, Lesson 02 · 00:41](https://www.youtube.com/watch?v=GOuwlBghwIk&t=41s).
3. Enter known **Start**, **End**, **Capture**, and manual alignment information in the corresponding columns.
4. Use standard CSV quoting for text containing commas, quotes, or line breaks; do not split records manually at commas.
5. After saving, configure column mappings in **Display** → **Boutlist fields**, then use **Open Boutlist**.
6. Test one row and inspect synchronization results before organizing the remaining records in bulk.

> **Example**

```csv
bout_id,origin_video_file,annotation_file,analysis_start_frame,analysis_end_frame,capture_frame
trial01,E:/videos/clip01.MTS,E:/results/clip01_review.csv,100,1200,1185
trial02,E:/videos/clip02.MP4,,1,950,930
```

Absolute paths are easiest to verify directly. With relative paths, preserve the relationship between the **Boutlist** and related directories.

Relative paths are resolved first against the application directory; if unavailable there, they are searched relative to the **Boutlist** directory. The launching terminal's working directory is not used. When moving the application and data, preserve directory relationships and test by actually opening files; drive-letter paths from another computer are not portable paths.

## 16.3 Boutlist fields Mapping Settings

**Display** → **Boutlist fields** contains two editing buttons and enabled-item summaries. **Edit sync fields** opens a narrow, vertically scrolling table with **Internal field**, Enabled/Sync, **Boutlist field**, and Tip columns. Tip stores the project-specific explanation. **Edit review fields** opens a wider table for review questions and answer controls. **Verify review status before saving** stays in the main group. See [Video Ch. 7, Lesson 04 · 05:12](https://www.youtube.com/watch?v=GOuwlBghwIk&t=312s).

- Column names match exactly, including case; leading and trailing whitespace in input is removed.
- Uncheck Enabled/Sync or delete the row to stop reading and write-back. Disabling preserves its column name and Tip; existing CSV columns and values remain unchanged. An enabled row requires a column name; otherwise **Save settings** asks you to correct it.
- Two enabled fields cannot map to the same nonempty column name. Add/Delete changes the list; Up/Down moves the current row. New internal names must correspond to existing annotation metadata; naming a field does not calculate a new value.
- Each window has its own **Save settings** button: it saves and activates only that window's definitions, without applying or validating the other window's drafts. Closing either window discards its unsaved edits and restores its last saved definitions. The **Display** save bar with scope All or **Boutlist fields** saves both definition tables plus the outer controls. Sync rows are stored under `boutlist_sync/`; review definitions remain under `verify_types/`.
- Opening or writing back to **Boutlist** before saving continues to use the last saved mappings. Restoring saved values automatically clears the unsaved indicator.
- Changing a mapping does not directly rename or rewrite CSV columns.
- The **Open Boutlist** selection window displays original CSV column names and order, including unmapped custom columns; internal canonical fields are used only for reading and write-back and are not displayed as duplicates. `column_widths` in `setting.ini` controls column widths only, not column order.
- After changes, reopen the current **Boutlist** record to avoid reusing the row snapshot captured under the old mappings.
- When opening an annotation file directly, metadata lookup uses the selected **Boutlist**; if no record is selected, it uses the currently configured **Boutlist** path rather than the old startup default.

> **Example** If the video path, analysis start frame, and capture frame columns are named `Video`, `Start`, and `Capture`, enter these names in the fields for origin_video_file, analysis_start_frame, and capture_frame respectively. The application interprets them accordingly, displays the actual column names in the selection window, and updates only the newly mapped columns during write-back without adding old columns. Internal variable names and canonical field names in output annotation SQLite files remain unchanged.

## 16.4 Mappable Fields

### 16.4.1 Identifiers and Sources

| Item | Meaning |
| --- | --- |
| bout_id | Bout identifier; a stable, distinguishable value is recommended |
| trial_id | Experiment/trial identifier |
| phase | Phase information |
| origin_video_file | **Video file** |
| annotation_file | Automatic or reviewed annotation SQLite file. Existing lists can also use the legacy headers `detection_file` and `detection_csv`. |
| manual_track_file | **Manual** trajectory file |
| trk_file | Tracker project source |

### 16.4.2 Analysis Range and Subjects

| Item | Meaning |
| --- | --- |
| analysis_start_frame / analysis_end_frame | **Video** analysis range including both endpoints |
| capture_frame | Successful capture reference frame |
| nest_x_px / nest_y_px | **Hive** entrance pixel coordinate summary corresponding to **Hive** information in the application |
| hive_reference_frame | **Observation frame** of the **Hive** marker |
| scale_px_per_cm | Brief representative px/cm value |
| victim_id_at_capture / captor_id_at_capture | Verified identities of the captured honeybee and successful hornet |
| left_censored | Actual interaction onset precedes the available analysis images |
| verified_capture_pair | **Capture** participants' trajectories have been verified |
| verified_exposed_bees | Low-positioned and peripheral honeybees have been verified |
| verified_other_hornets | Other hornets and conspecific interference have been verified |
| review_notes | **Review** notes |
| camera_motion | Camera-related summary flag; does not replace complete anchor observations |

### 16.4.3 Manual Trajectory Alignment and Video Properties

| Item | Meaning |
| --- | --- |
| trk_capture_frame | Corresponding reference frame on the Tracker timeline |
| trk_align_first_frame / trk_align_last_frame | Tracker frame range used |
| trk_reverse | Whether manual annotations were made during reverse playback |
| trk_fps | **Frame** rate of the manually annotated video |
| frame_offset | Additional video frame offset |
| x_offset / y_offset | Position offset of manual points in the original image |
| fps | **Video** frame rate summary |
| resolution_width / resolution_height | Resolution fields |
| video_width / video_height | **Video** width and height fields |

A field's presence does not establish that it is populated and valid. **Frame** numbers and identities should be reasonable integers; use consistent, recognizable boolean representations, and accessible file paths. Do not treat Excel's automatic date conversions, scientific notation, or floating-point display as actual ID values.

## 16.5 Opening and Synchronization Procedure

| Control | What to do and check |
| --- | --- |
| **Update boutlist?** | Check the proposed row and field changes. Declining synchronization leaves the saved annotations intact. |

### 16.5.1 Reading

**Open Boutlist** → select a record → verify actual paths in **File** → check **Markers** and Match parameters → play key frames. Field mappings only associate column names; they do not correct incorrectly paired videos or frame numbers.

### 16.5.2 Writing Back

1. Modify and confirm the relevant information in **Markers** or Match.
2. Run **Sync to**, or inspect differences when prompted to write back.
3. In **Update Boutlist?**, scroll through the CSV path, row and changed columns. Choose **Update** or **Cancel**.
4. Reread the row afterward to verify it.

**Sync from** imports table contents into the corresponding metadata again. If the current session contains more accurate new values, decide whether replacement is appropriate first. Canceling write-back does not undo results already saved to annotation SQLite.

Disabled review checks, checks without **Boutlist** column mappings, and checks whose columns are absent from the actual **Boutlist** do not participate in write-back difference checks, and no columns are added automatically for them. Existing review states remain in result files.

When an annotation file opens, missing project metadata can take its initial values from the **Boutlist**. This covers **Markers**, **Scale**, **Events**, Camera anchors, and Match alignment. Initial values do not create unsaved edits. When both sources specify different values, choose a source in **Metadata conflict**. Using **Sync from** or choosing a different value in the conflict dialog is an edit and appears in **History**.

Read conflicts, **Sync from**, and **Sync to** share numeric comparison rules: ordinary floating-point values allow storage rounding differences (relative tolerance `1e-7`, absolute tolerance `5e-7`); floating-point values in JSON use relative `1e-7` and absolute `1e-12`, and JSON key order does not affect equality. **Frame** numbers, identities, and other integers still require exact equality; missing or disabled mappings do not clear existing values during synchronization. When precision differences are equivalent, original annotation precision is retained without an overwrite prompt or a **Boutlist** rewrite solely for that difference.

`scale_px_per_cm` represents only a fixed ratio or an approximate average summary of complete calibration. If annotations already contain calibration lines, a local field, or a matrix model, a simple **Boutlist** scale does not prompt replacement of complete calibration, and **Sync from** does not convert it to a fixed scale.

When **Boutlist** configures and supplies a valid complete `scale_calibration`, it can be compared with the full annotation calibration; choose a source only for actual differences, with the annotation retained by default. For a fixed single-value scale only, selecting a new ratio updates both the ratio and its corresponding single-value calibration.

For **Scale**, open **Display → Boutlist fields**. Enable **Sync** for `scale_px_per_cm` to publish the summary. **Enable** `scale_calibration` separately only when the CSV should store the complete ruler and model. The SQLite project keeps the complete geometry.

### 16.5.3 Window and Current Row Location

**Select bout** is an independent nonmodal window, selectable from the taskbar, with standard minimize, maximize, and close buttons. Keep the table open while playing, seeking, and checking annotations in the main window.

The open bout has a pale yellow background. Click a row number to select that row. Double-click a column name to sort.

Pressing **Open Boutlist** again activates the existing window; when the current bout can be identified reliably, its row is centered and selected automatically. Sorting the table changes neither source file row order nor current row identity.

The bottom buttons, from left to right, are **Edit**, ↶, ↷, **Browse**, and Open. Select a row and double-click or press Open to switch to the main window and open its bout. If the selected bout is already open, this only switches to the main window without reloading files. Outside editing mode, double-clicking a cell also opens its row.

After the **Boutlist** is first opened, file changes are monitored throughout the current application run; closing or hiding **Select bout** does not stop monitoring, and change colors persist when reopened. Cells synchronized from the main window use the system accent color; cells modified externally use a reddish-brown color. Refresh relocates the open bout by source row identity, retaining selection and highlighting; file sorting or changes to other rows do not change that identity. If the identity can no longer be determined uniquely, the application does not guess another row. External refresh is deferred during cell editing to avoid overwriting uncommitted input.

Opening a different annotation file from **File** detaches the last open row from the project. To use that row again, select it in **Select bout** and click **Open**. Automatic row matching uses the annotation path.

### 16.5.4 Cell Editing Procedure

1. Open **Select bout** and verify the **Boutlist** file and record being edited.
2. Press **Edit**. The button remains pressed and the table becomes editable.
3. Double-click a target cell and edit its text; **Browse** can also select file paths. Double-clicking during editing does not open the bout.
4. Click another cell, switch to the main window, or press Enter to commit the input. If content exactly matches the original text, no file is written and no undo record is added. Esc discards uncommitted editor input.
5. Check the modified cell. Cells differing from this file's editing baseline in the current run display text in the system accent color, retained even when selected.
6. Keep the window open for further checks. Press **Edit** again when finished to leave editing mode; active input is committed first.

Committing immediately writes back to the original **Boutlist**; neither the main window's **Save settings** nor saving annotation SQLite is required. Direct editing preserves raw input text without numeric formatting or column name conversion; text, leading zeros, and JSON text in other cells remain unchanged. A write failure or detected external conflict displays an error and creates no successful undo record.

**Browse** provides convenient, accurate path entry through visual file selection, supporting absolute and relative paths; relative paths are resolved first against the application directory, then against the **Boutlist** directory if unavailable there, using the same rules as opening a record. Selected files are written as paths relative to the application directory where possible, or as absolute paths across drives or when a relative path cannot be represented. A valid path in the current cell supplies the starting location; otherwise, the **Boutlist** directory is used. Clicking **Browse** first commits modified cell content under the normal cell-leaving rules. Canceling file selection does not update the cell, but also does not undo text changes committed before **Browse**. Selecting a path identical to the original text causes no additional file write or undo record. Existing write conflict checks still apply if an external change occurs during file selection.

> **Example** Change a row's review_notes from blank to `Capture pair checked`; after clicking the main window, the cell is saved and shown in the system accent color. Closing **Select bout** does not lose the change. Reopen it, enable Edit, and press ↶ to restore the blank value and write it back; returning to the baseline restores normal text color.

Editing metadata cells for the current bout updates only **Boutlist** and the current row location snapshot; it does not overwrite loaded **Markers**, alignment, or calibration in the main window. Use the corresponding **Sync from** to read new metadata. Open on the current row does not reload files.

### 16.5.5 Drag-Filling Cells

1. Enable **Edit** and click the source cell.
2. Move the pointer into the cell and hold the left mouse button on the handle displayed at its lower right.
3. Drag vertically along the same column or horizontally along the same row, checking the target cells covered by the preview outline.
4. Release and choose **Copy fill** or **Fill series**; no fill is performed without a selection. See [Video Ch. 7, Lesson 03 · 03:41](https://www.youtube.com/watch?v=GOuwlBghwIk&t=221s).
5. Check the filled content. The entire fill is saved immediately and can be undone with one ↶ or redone with one ↷.

**Copy fill** copies raw source text to target cells, including leading zeros, floating-point formatting, paths, and JSON strings. **Fill series** generates ordinary numeric sequences with a step of 1: values increase downward/rightward and decrease upward/leftward, preserving source leading-zero width and decimal places. Other text is copied without inferring dates, filename numbering, or formula patterns.

> **Example · increasing identifiers** Drag two cells down from `003` and choose **Fill series** to write `004` and `005`; dragging upward writes `002` and `001` in sequence. Filling two cells rightward from `1.50` produces `2.50` and `3.50`. Choose **Copy fill** to make every target `003`.

Filling currently uses one source cell along a row or column, leaving the source unchanged. Writes still use source file row identities after table sorting. If all targets already match, no file write or undo record is created; write failures or external file conflicts commit no partial fill and do not move the undo record. A successful fill writes the file once and creates one independent **Boutlist** undo record outside main-window History.

### 16.5.6 Independent Undo and File Conflicts

The bottom ↶/↷ buttons mean Undo/**Redo** respectively. They are enabled only when Edit is on and corresponding records exist; Ctrl + Z/Ctrl + Y follow the same rules. During text editing, shortcuts first act on the input text.

Each **Boutlist** file maintains separate lightweight cell records, retained when closing the window or switching bouts; switching **Boutlist** files uses that file's own records. Executable undo stacks are not restored after application exit. Committing a new change after undo clears that file's existing redo branch.

Disk contents are checked before writing to prevent overwriting other programs' changes using obsolete row numbers. External changes are automatically read while the window is idle; refresh is deferred during unfinished cell input. After a conflict prompt, finish current input and inspect refreshed content, or reopen **Select bout** to refresh explicitly. Reading external changes clears obsolete undo records. If undo/redo writes fail, records remain in place rather than skipping the failed operation.

## 16.6 Write Boundaries and Text Preservation

Write-back updates only corresponding mapped fields, leaving other columns and unmodified cell text unchanged; for example, updating **Capture** should not reformat identifier `001` or a custom column value `1.2300` throughout the table.

Complete `scale_calibration` JSON is always written to output annotation SQLite. **Boutlist fields** allows independent column names for `scale_px_per_cm` and `scale_calibration`, both of which can be enabled together. JSON columns for `info_points`, `info_events`, and `camera_anchor_keyframes` can also be enabled. In **Edit sync fields**, uncheck Enabled/Sync and save to stop reading and writing an item while retaining its column name and Tip. Default rows follow the **Boutlist**’s identity, video, analysis, location, source, alignment, and notes fields; saved custom ordering and mappings take precedence. If Markers JSON and separate scalar fields coexist, nonempty separate scalar fields take precedence. Loading annotation SQLite still uses the existing source-selection dialog for metadata conflicts.

Configure review fields through **Boutlist fields** → **Edit review fields**. Enabled shows the question in Verify. Sync requires a mapped **Boutlist** column. **Review** answers are stored in the corresponding **Boutlist** row. The window’s **Save settings** activates only review definitions; it does not save sync-field drafts or the outer before-saving switch.

**Events**, frame-by-frame positions, template images, and complete History are not stored individually in this table. When multiple people or instances edit the same CSV, avoid overwriting the same records and rely on pre-write difference checks.

## 16.7 Automatically Opening Corresponding Files

**Auto open corresponding file** in **Boutlist fields** controls bidirectional association: opening a video searches for corresponding annotations, and opening annotations searches for the corresponding video. **Video** lookup uses annotation source fields, source information in info_video, inference result sidecars, and saved **Boutlist** mappings; valid source paths take precedence. Without a valid path, it searches by source filename or a video name matching the annotation filename after removing the annotation result suffix.

Search is limited to the annotation directory, its parent, the project directory, and the last video directory; it does not scan the entire disk recursively. A single candidate opens automatically; multiple candidates prompt for selection, and cancellation does not switch videos. If none is found, the current state is retained with a status bar message. Automatically opening a video does not reopen annotations, preventing loops or replacement of newly loaded annotations.

When this option is off, opening annotations does not switch videos automatically. Appending annotations to the current review still requires sources from the same video and does not switch videos based on the appended file.

## 16.8 Typical Checks

- Wrong video opens: check mapped columns, current row, and paths before adjusting annotation coordinates.
- An item is not read: check for a blank mapping, spelling and case, column existence, and valid values.
- Write-back is unavailable immediately after changing mappings: reselect the **Boutlist** record to create a row snapshot under the new mappings.
- New columns appear after write-back: confirm that mappings use existing column names rather than similar alternatives.
- Precise spatial analysis is required: read full calibration from annotation SQLite rather than using only the **Boutlist** average scale.

## 16.9 Review queue and navigation

**Review queue** lists the intervals to check on the right of the window. Drag its edge to resize it, float the panel or close it. Choose **Open Review queue** from the menu beside **Open Boutlist**. See [Video Ch. 7, Lesson 05 · 06:12](https://www.youtube.com/watch?v=GOuwlBghwIk&t=372s).

The top table lists **Bout ID, Frames, Kind, Reason, Status, Phase, IDs, Annotation file, Video file**. The open entry is pale yellow, matching Select Bout. Single-click to select a row. Double-click to open it, seek to the start frame, select the relevant **IDs**, set **Range**, and clear **All IDs** / **All frames**. In a narrow window, scroll horizontally or hover over a cell to read its full contents. The details below the table describe the open entry. Drag the divider to resize the table and details.

Buttons, titles, column names, built-in statuses, and phases use the language selected in **Display** → Others → Language, which applies immediately without reopening the document; save Others or All to keep the choice for the next run. English is the default. User-entered kinds and reasons remain in their original language. CSV `status` continues to use the stable internal values `pending`, `normal`, and `corrected`, displayed in English as Pending, Normal, and Fixed, and in Chinese as “待核验”, “正常”, and “已修正”.

- **Prev / Next** opens the previous or next available entry. Double-click a row to open it directly.
- **Start / End**: Seeks to the current segment's start/end frame. Playback and frame stepping still use the original Reviewer controls.
- **Normal / Fixed / Pending** writes the open entry's status to the queue CSV and keeps the same entry and frame. Save any annotation edits before marking **Fixed**.
- Switching annotation files retains the normal save prompt; canceling the switch keeps the original entry selected in the table.

For queue CSV fields, startup arguments and Python calls see [Chapter 21](21_Python_API_and_MCP.md), Section 21.13.

![Fig 16-1](../figures/Fig_16-1_guide-queue-status.png)\
*Fig 16-1 The queue on the right records the review decision. Save the annotations before changing the status.*

## 16.10 Verify and Save Verification

The Verify button in **Display** → Others → **Save** and the dialog before Save / **Save as** record the current bout's manual review. **Not reviewed** stores an empty value; `1` means pass and `0` means needs attention. Both numeric values mean the item was checked. Text fields accept free input. A checkbox has only checked/unchecked states and cannot represent an unreviewed blank; use a dropdown when that distinction matters.

In the Verify dialog, **Confirm review** writes answers to the current **Boutlist** row immediately. The dialog shown before saving writes confirmed answers after the result is saved successfully. Editable fields require Sync and an existing mapped column. **Skip review** continues the save, and **Back** cancels it. The **Boutlist** row stores the answers. **Review queue** status is stored in the queue CSV. See [Video Ch. 4, Lesson 32 · 1:42:22](https://www.youtube.com/watch?v=e3ITx2qaUNQ&t=6142s).

The master **Verify review status before saving** switch in **Display** → **Boutlist fields** opens the dialog once per Save / **Save as**, including saving while closing a file. Turning it off preserves existing review data. The Verify button can still open the dialog.

The definition table below that switch contains settings, not the current bout's answers. Save the **Boutlist fields** or All settings scope to activate edits. User questions and choices are displayed as entered, independently of the interface language.

| Column | Entry and behavior |
| --- | --- |
| **Internal field** | A stable identifier starting with a letter, containing letters, digits, or underscores; unique and distinct from built-in **Markers** fields |
| Enabled | Include the field in the dialog; disabling it preserves its stored value and stops synchronization |
| Question | The question shown to the reviewer, exactly as entered |
| **Boutlist field** | An existing **Boutlist** column; leaving it blank disables Sync |
| Sync | Register this confirmed review after a successful annotation save; requires Enabled and an existing nonempty mapping |
| **Input type** | `dropdown`: choices plus an unreviewed blank; `text`: free input; `checkbox`: two states without a blank |
| Choices (a\|b\|c) | **Dropdown only.** Separate stored values with `\|`, such as `1\|0` or `pass\|fail`. Values are stored literally; this is neither JSON nor a value:label syntax. **Not reviewed** is added automatically; do not add an empty choice |
| Tip | The full review criteria, shown on hover and stored/displayed exactly as entered |
| **Choice labels** | Optional `\|`-separated labels aligned with Choices, such as stored `1\|0` and displayed `Pass\|Needs attention`. Blank shows the values. Counts must match and labels must be nonempty |
| **Blank label** | Text for the empty value, such as **Not reviewed**. Blank uses the standard interface translation |

Adding a review field or switching to dropdown fills empty Choices with `1|0`; edit them for other stored values. Choices must be nonempty, distinct, and free of empty segments; `1||0` is invalid. Saving an invalid draft reports an error and preserves the existing configuration. Switching to text or checkbox clears and disables Choices, **Choice labels**, and **Blank label**. Drag a header boundary to resize Question. The input-type combo displays its text once.

Deleting/disabling definitions does not clear existing result values. Renaming an internal field does not migrate old values. Unmapped or absent columns cannot be updated indirectly through **Markers** JSON.

### 16.10.1 Verification Recommendations

All three platform templates now provide these four fields, with concise Chinese questions and `1|0` QC choices:

| Field | Input | Meaning |
| --- | --- | --- |
| `response_qc_pass` | Dropdown: `1` pass, `0` needs attention, blank unreviewed | For stimulus trials, inspect the first 2 seconds after the stimulus segment begins, including trials for which the program counted zero (check them for missed responses). Check for missed/double counts and ensure each counted downward response belongs to one bee. For baseline trials, inspect the actual included baseline window and distinguish real downward movement from ID-switch artifacts |
| `spatial_qc_pass` | Dropdown: `1`, `0`, or blank | For stimulus trials, inspect the first 6 seconds, stopping at earlier contact or video end. For baseline trials, inspect the actual baseline window. **Box** counts and positions must support group depth, dispersion, and neighbor analysis. ID-label swaps alone do not prevent this spatial check from passing when box counts and positions are correct; this does not imply the response-identity check has passed |
| `reviewer` | Text, such as `WTY` | The actual reviewer's name or stable initials; the latest entry is remembered and must be changed when the reviewer changes |
| `review_date` | Text: `YYYY-MM-DD` | Defaults to today and can be edited to the actual review date |

Once either QC field is `1` or `0`, confirmation checks any enabled reviewer field is nonempty and any enabled date is a valid `YYYY-MM-DD`. Do not use `0` for an unreviewed item. A checkbox's unchecked state is an explicit negative value, not blank; keep the two QC fields as dropdowns when blank matters.

![Fig 16-2](../figures/Fig_16-2_guide-review-fields.png)\
*Fig 16-2 Check all four decisions, the reviewer and the date before confirming the review.*

## 16.11 Synchronization and Acceptance

**Sync: From / To** reads from or writes to the current **Boutlist** row. Configure mappings in **Display** → **Boutlist fields** → **Edit sync fields**. Use the marker’s **Internal field** as the mapping key. A coordinate column can contain the coordinates with their placement frame or a reference. **Hive** also supports the existing nest coordinate and placement-frame columns. The sync dialog lists missing mappings, missing columns, and invalid values. Other available values can still be synchronized. After saving, reopen the file and verify the markers and events.

Markers synchronization with **Boutlist** handles only mapped fields whose columns actually exist; absent columns do not clear current identities, verification, or Camera states. Differences in numeric storage precision are not treated as conflicts; a simple `scale_px_per_cm` summary does not replace existing complete Scale calibration. See [Scale](13_Scale_Operations.md) for editing and reviewing a complete calibration and [**Boutlist**](16_Boutlists_and_Review.md#165-opening-and-synchronization-procedure) for field and comparison rules.

Reopen the SQLite file to verify the annotations, check the same boutlist row for project progress, then inspect the queue decision. In this example a review field of 0 means pending. A blank means unchecked.

![Fig 16-3](../figures/Fig_16-3_guide-review-boutlist.png)\
*Fig 16-3 Reopen the current row in the boutlist to check its annotation path and synchronized fields.*
