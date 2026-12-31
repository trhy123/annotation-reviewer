# 15 Markers and events

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## 15.1 Purpose and Storage

Use **Edit → Markers** to record which frames a segment contributes to the analysis, the capture reference frame, the identities of key subjects, spatial reference points, and review notes. These records let another reviewer find the same frames, subjects, and positions and understand the scope and uncertainties of the analysis. Use **Events** for intervals of behavior or data quality issues such as conspecific interference or severe blur. The reviewer makes these judgments from the video. The application records and displays them and provides navigation.

Store a ruler origin once as a reference marker. An individual may enter an area several times. Record each entry as a point event or the time from entry to exit as an interval event. Both markers and events can refer to frames, IDs and notes.

SQLite and CSV annotation metadata use `info_points` for marker definitions, values, coordinate placement frames, and references. Event intervals use `info_events`, and full scale calibration uses `scale_calibration`. Marker values can be synchronized to **Boutlist** through field mappings. Sync → To leaves event intervals in the annotation file.

## 15.2 Set and Navigate Markers

Each column represents a marker. **Value** shows the record and **Symbol** shows its symbol or style. Click a header or Symbol cell to navigate to its frame or coordinate, select its box ID, or edit its text. Double-click a value to edit it directly. In the editor, click **Clear** to remove the value or confirm an empty entry. Use the wheel to scroll across the columns. Double-click any column divider to fit all columns to their contents.

| Type | **Set** action | **Manual** input |
| --- | --- | --- |
| **Frame** | Confirm the current frame | A positive frame number |
| Coordinate | Click a position in the video or expanded canvas, then click **Apply** | `x, y (Frame=n)`, `x, y, n`, or a coordinate reference. Omit the frame to use the current one |
| **Box ID** | Click an object box, then click **Apply** | An integer box ID |
| Text | Open the text editor | Free text |

Select a value cell, click **Set**, then pick the coordinate or box in the canvas. For a box ID, Set also accepts an already selected single ID as its initial candidate. **Apply** stays pressed and the table shows the candidate. Coordinates can lie outside the original video image. While placing **Origin**, the axes follow the pointer until you click a position. Click a blank area of the main window outside the canvas and Markers to empty the candidate. For a box ID, clicking the canvas where there is no box also empties it. Press Esc to cancel picking. In the **Frame** Set or Apply confirmation, choose **Yes** to use the candidate or **Clear** to remove the saved value. Committed changes and clears can be undone in **History**. When a mapped **Boutlist** value differs, the application asks whether to synchronize it. Declining keeps the change in the annotation.

Click the `【`, `】`, or `↑` timeline marker to navigate to an analysis boundary or **Capture**. On that frame, frame marker labels and any events on the same frame use the Events HUD style. Preview and demonstration export with HUD enabled use the same labels.

While **Edit → Markers** is active, the timeline shows Coordinate placement frames. Custom coordinates use their own symbols. Origin uses `十` in the interface text color. Origin has priority at a shared frame.

| Control | What to do and check |
| --- | --- |
| **Marker types**, **Edit marker** | Use the first to define available fields and the second to edit one record. Verify its value, IDs and linked frame. |

## 15.3 Marker Field Definitions

| Marker | **Internal field** | Definition |
| --- | --- | --- |
| **Start** | `analysis_start_frame` | First included frame of the analysis interval. Use the research criteria to mark the actual interaction onset if visible. If the interaction is already underway when the recording begins, record the first usable analysis frame and note that onset is left-censored. |
| **End** | `analysis_end_frame` | Last included frame of the analysis interval. Choose it for the analysis objective and check its relation to **Capture**. With the first **End** unset, the range may use **Capture** or, if **Capture** is empty, the end of the video. |
| **Capture** | `capture_frame` | First frame in the successful sequence when the capturing hornet makes actual contact with the honeybee and then restrains and removes it. **Review** the subsequent frames to distinguish this contact from unsuccessful approaches or earlier brief contact. **Match** can also use this frame for manual trajectory alignment. |
| **Origin** | `origin` | Coordinate origin for Axis, recorded in source-image pixels with its placement frame. Its position is editable with **Set** or manual input. Its definition is fixed and the axes indicate its location. |
| +X, +Y | `x_positive`, `y_positive` | Positive axis directions. The names, internal fields and input types are fixed. Styles are editable. |
| **Hive** | `hive` | Location of the hive entrance. **Set** its symbol in Types. |
| Captor | `captor_id_at_capture` | **Box ID** of the hornet that successfully makes the capture. Check its identity in frames around **Capture**, particularly where other hornets are nearby or **IDs** may have swapped. |
| Victim | `victim_id_at_capture` | **Box ID** of the honeybee captured at **Capture**. Follow the contact, restraint, and removal sequence to confirm the same individual. |
| Notes | `review_notes` | Facts that affect analysis or later review, such as an unobserved onset, uncertain identity after occlusion, a trajectory gap, or abnormal image quality. |

Origin sets the zero point for the axes. Targets, trajectories, the grid and reference markers share these coordinates.

Place a coordinate marker on a fixed feature. Enter `${origin}` as its value to follow the position and observation frame of Origin.

Click a **Direction** value cell to select it. Choose **Set**, then click the start and end on the same frame. The highlighted cell and lower-left hint show the current step. Esc cancels. Drag either endpoint or double-click the cell and enter `100, 200 -- 300, 200 (Frame=12)`. Clear the entry to remove it. The table shows the angle from start to end and the frame. Right is 0° and counterclockwise is positive. Stored values include the start `x, y`, endpoint `direction_px` and shared frame. Pixel y increases downward.

+X defaults to the right and +Y upward. Placing one axis derives the other at 90°. When both are set explicitly, +Y must be 90° counterclockwise from +X in the calibrated plane within 0.5°. Clear either axis to derive it automatically. Changing orientation rotates the axes about Origin. Moving Origin preserves the vectors. Analysis uses the original detection pixels.

With **Camera compensation** enabled, Origin and other reference markers are registered from their own source observations into the project's common **Camera** reference space. After Camera changes, re-register from the original observations; do not treat a reference marker as a new coordinate origin.

If the project uses the verification field `left_censored`, use false when the actual onset was fully observed and true when the interaction had already begun. Judge this from the video. The first detection, entry direction, and distance from the image edge do not establish onset. Assess whether the starting conditions qualify as an undisturbed baseline separately.

### 15.3.1 Fields, Intervals, and Styles

Use **Markers → Types** to add, remove, disable, reorder, or edit definitions. An internal field starts with a letter and can contain digits and underscores. References and **Boutlist** mappings use that key. Origin's internal field, name, input type, and style are fixed. Its order, Enabled setting, and Tip can be edited. Edit the **Origin** coordinate in the main table. The other markers use **Input type** to determine how Set and manual editing work. Retyping preserves old data and shows an empty cell when the stored value is incompatible with the new type. **Save settings** writes definitions to settings.ini. An opened annotation file uses its saved definitions. See [Video Ch. 6, Lesson 02 · 01:10](https://www.youtube.com/watch?v=Mm9TZ384VbA&t=70s).

**Add range** creates a numbered pair of **Frame** fields such as `analysis_start_frame_2` and `analysis_end_frame_2`. Enable both fields, keep their type as **Frame**, and set their values to include the interval. The unnumbered names form pair 1. Later pairs use a shared suffix `_N` with a decimal integer of at least 2 and no leading zero. The `start` or `end` part determines the fixed bracket. On the timeline, pair 2 displays `【2` and `2】`. There is no fixed limit on the number of pairs. Deleting one boundary removes both definitions. **Target only** and demonstration export's **From Start to End** include the union of the analysis intervals, including each endpoint and skipping gaps between intervals.

For a Coordinate or **Box ID** row with configurable style, click **Style** or double-click the **Style** cell. A coordinate symbol uses its configured outline color and a fixed width in the tables. The **Style** dialog's outline width applies in the canvas.

- **Coordinate** lets you set the symbol, size, fill color, outline color, and outline width. The default is a yellow triangle with a black outline.
- **Direction** offers start and end symbols, size, outline width and fill and outline colors. Defaults are an empty start, an arrowhead at the end, yellow fill (`#ffe600`) and a black (`#000000`) outline of width 2.0. Enable **Show +X/+Y** in **Display** → Axis to keep placed axis arrows visible outside Markers. It is off by default.
- **Box ID** lets you set the matching box's outline color and **Box line**. Blank fields inherit the class color and global width respectively. If several markers specify a style for the same ID, the first configured style in Types applies.

| Geometric shape | Recognized single characters |
| --- | --- |
| Triangles | `▲` `▼` `◀` `▶` or `^` `v` `<` `>` |
| Filled circle, square, diamond | `●` `■` `◆` or `o` `s` `D` |
| Open circle, square, diamond | `○` `□` `◇` |

You can also enter characters and short labels such as `+`, `×`, `★`, `H`, or `Hive`. Those are drawn with the system font, so the available glyphs depend on the font. The analysis boundaries and **Capture** have fixed timeline symbols `【`, `】`, and `↑`, which also appear in the style preview.

### 15.3.2 Set the origin, a reference marker and its direction

1. In **Edit → Markers**, set **Origin** at a stable point on the measurement plane. Enable **Axis** in **Display**. A point outside the measurement rectangle can still be (0, 0) on a valid projection branch.
2. In **Types**, add a coordinate marker for the left end of a platform. Place and confirm it in a clear frame. See [Video Ch. 6, Lesson 05 · 10:10](https://www.youtube.com/watch?v=Mm9TZ384VbA&t=610s).
3. Add a Direction field for the platform and pick from its left end (100, 200) to its right end (300, 200). This vector can serve as a bearing reference. Check `direction_status`. To orient the entire measurement system along the platform, place this vector in +X.
4. Move **Origin**, observe the change in global coordinates, then undo. Pairwise distances in one frame should stay constant under the same calibration.

### 15.3.3 Measurements and typed markers

Add a field in **Markers** → Types and choose a key, name and input type. Select its value cell and click **Set**. Each field stores one observation. Add separate fields for several measurements. Double-click the value cell to edit or clear it. See [Video Ch. 6, Lesson 03 · 04:46](https://www.youtube.com/watch?v=Mm9TZ384VbA&t=286s).

| Type | Input and result |
| --- | --- |
| Polyline | Click the start and end or drag the first segment. Click to append vertices. **Apply** or right-click to finish and read total length |
| Polygon | Place at least three non-collinear vertices in boundary order. **Apply** or right-click to close and read perimeter and area. Avoid self-intersections |
| Angle | Click A, B, C with B as the vertex. Alternatively drag from A to B and click C. The third point completes an angle between 0° and 180° |
| **Oriented angle** | Use the same points. The shortest turn from BA to BC is positive counterclockwise and negative clockwise. **Swap** A and C to reverse it |
| Number | Double-click **Style** to set a unit. Enter a finite number. The unit is descriptive |
| Choice | Double-click **Style** to enter one option per line. Choose a value from the list |
| Timestamp | **Set** records the local system date, time and UTC offset. Double-click Value to edit. Hover over a **Frame** value or a Note with a frame reference to see elapsed video time using the PTS index or an FPS estimate when unavailable. |

For an existing polyline, polygon or angle, click **Set** to return to its frame and drag vertices. Click empty space to append a vertex to a polyline or polygon. **Apply** or right-click to save, or press Esc to discard the draft.

The **Note** row shows the reference frame when available. Click it to jump there. Double-click to edit the frame, comma-separated IDs and note. Changing the note does not move the marker.

Direction uses two ordered endpoints and reports a heading relative to image right. Dragging also works. If A is right of B and C below B, Angle gives 90° and **Oriented angle** gives −90°. Measuring an angle leaves the axes unchanged.

Geometry appears on its source frame in **Markers**. Esc cancels a draft. Double-click the value to enter coordinates such as `10,10; 16,18 (Frame=5)`. The marker stores image vertices and a frame number. The table shows pixel measurements. Hover for coordinates and, with a valid committed planar calibration, measurements in cm or cm². Straight segments join mapped vertices. Sample long edges more densely when local scale varies. Angles use image coordinates.

## 15.4 Standard Procedure

1. **Correct key subjects' annotations.** **Review** the sequence, confirm the hornet and honeybee identities, and fix missing or duplicate boxes and ID switches before recording role IDs.
2. **Record the interval and Capture.** On each relevant frame, select **Start**, **Capture**, or **End**, click **Set**, and confirm. Determine **Capture** frame by frame, then set **End** to the last frame included in the analysis. For separate intervals, use **Add range** in Types and fill both boundaries of each numbered pair.
3. **Record subject IDs and spatial references.** At **Capture**, select Captor or Victim, click **Set**, select the correct box, click **Apply**, and confirm. Pick a frame with a recognizable background feature to place Origin.
4. **Verify the records.** Click the column headers to check navigation, subject identities, and positions. If the camera moves, check that the coordinate markers still align with the same background feature on distant frames. When further review is needed, check both key subjects' trajectories, missed boxes or drift for low, peripheral, or isolated honeybees, and the presence and behavior of other hornets.
5. **Document, synchronize, and save.** Enter any uncertainties in Notes. Use **Verify** in **Display** → Others → **Save** for configured review questions. Confirm the **Boutlist** row, use **Sync → To** as needed, and save the annotation file. See [Basic Operations](01_Basic_Operations.md) for save modes and export ranges.

For example, if a hornet is already exerting pressure at the start of the clip, use the first usable analysis frame for Start and record the unobserved onset in Notes or the configured left-censoring field. Set **Capture** at the actual contact that leads to the successful capture.

## 15.5 Event Types

### 15.5.1 Default Research Types

The platform settings template provides the following default types; actual types are determined by settings.ini and the Types configuration table.

| Display/storage type | **Annotation** criterion | Insufficient grounds for annotation |
| --- | --- | --- |
| conspecific_interference | The successful hornet interrupts honeybee-directed activity to chase, avoid, or drive away other hornets | Mere presence in the same frame |
| noncaptor_engagement | A hornet other than the captor actively approaches, hovers, moves back and forth, or exerts pressure on the honeybee group | Simply flying past without relevant activity |
| bee_slip | A honeybee suddenly moves downward, creating a new low-positioned/isolated opportunity | Detection box jitter alone |
| loss_or_blur | Severe motion blur, occlusion, or collapse of group detection makes the spatial point set clearly unreliable | A few minor missed detections |

bee_slip records event timing without requiring a persistent honeybee ID. Events do not automatically assign final research categories such as induced capture; derive such conclusions in subsequent analysis using objective trajectories.

### 15.5.2 Configuring Types

1. Click Types in **Edit** → **Events** to open the nonmodal type table.
2. Use **Add** to create a definition and Delete to remove selected definitions; Up/Down moves selected definitions to change dropdown order. **Internal key** is a stable storage identifier: it must begin with a letter, contain only letters, digits, and underscores, and be unique. See [Video Ch. 6, Lesson 01 · 00:03](https://www.youtube.com/watch?v=Mm9TZ384VbA&t=3s).
3. Enabled controls whether new events of this type can be added and whether its HUD/strip is displayed; Name controls its label in the dropdown, event table, and HUD. Tip is an editable, INI-backed description shown on type choices and event cells, exactly as entered. Double-click Color to choose a color; the table stores a hexadecimal `#RRGGBB` code applied to the event table and strip.
4. Band 0 hides this type's strip; 1, 2, and 3 use the three strip rows below the progress bar respectively. Hiding a strip does not delete events or disable HUD display. Priority controls overlap order: smaller integers draw on top, defaulting to the type's sequence number. Event strips use alpha 0.7.
5. Valid changes immediately preview names, colors, and strips. Close accepts changes for the current run without writing to INI; **Cancel** or the window × discards changes since opening and restores the previous display. To retain changes for later runs, click **Save settings**, or save with Event types/All selected in **Display**'s save scope; after a successful save, **Cancel** discards only subsequent unsaved changes.

Changing names and colors does not change stored event identifiers or frame intervals. Disabling or deleting type definitions does not delete existing events. Renaming **Internal key** does not migrate events under the old identifier; explicitly change their types in the event table. Existing events not configured on this computer are retained; type definitions in result files can supply display names and colors. Type configuration is an application setting outside annotation **History**; event interval changes still enter History.

> **Example** Create `camera_obstruction`, set Name to `Camera obstruction`, choose red, and set Band to 3. After saving **Event types**, select the type in the dropdown and record an interval. Changing Band to 0 and saving hides only the strip; clearing Enabled and saving hides both its HUD and strip, while existing intervals remain in the results.

## 15.6 Creating, Editing, and Deleting Events

### 15.6.1 Creating an Interval

1. Select a type in the event type dropdown and clear any existing event selection.
2. Navigate to the start frame and click **Start**; a new event is initially created with start=end and selected.
3. Navigate to the end frame and click **End**; the event becomes an interval including both endpoints, and selection is cleared afterward. See [Video Ch. 4, Lesson 33 · 1:45:20](https://www.youtube.com/watch?v=e3ITx2qaUNQ&t=6320s).
4. Double-click the event in the table to navigate to its interval; play around it to verify the boundaries.

With no event selected, clicking either Start or **End** creates a point event at the current frame. Single-frame events use start=end and share the interval structure, for example `{"type":"bee_slip","start":2301,"end":2301}`.

Conspecific interference, pressure from other hornets, and loss_or_blur intervals may overlap in time; overlap means that different facts coexist and should not be forced into one mutually exclusive category.

Click an event’s **Note** cell, then pick a box or coordinate marker in the image to append its ID or name. Double-click the cell to enter free text or clear it. Esc cancels picking. The event’s `note` field in `info_events` is independent of the review notes for the entire clip.

### 15.6.2 Editing an Existing Event

Click an event column to select it; clicking it again clears that selection without navigating. Ctrl/Shift support multiple selections. Change the type dropdown to update selected events, or navigate to a boundary frame and use Start/End. Use F2 to edit a table cell directly. With multiple events selected, boundary or type changes may affect all selected events; verify selection before proceeding. See [Video Ch. 6, Lesson 04 · 08:38](https://www.youtube.com/watch?v=Mm9TZ384VbA&t=518s).

Each event occupies one table column. Columns share a width; resizing any column resizes them all. events containing the current frame are bold. Selected cells have a yellow background and the selected event(s) are centered; moving the timeline does not recenter away from a selection. Esc or a click on a column/row header clears selection. Double-click to jump to the nearest frame within the interval. Selected events' timeline strips have a thin contrast outline. The horizontal scrollbar stays visible, and the mouse wheel scrolls horizontally. Type Priority determines strip layering. Delete removes selected event records, not trajectory boxes or the original video. Event edits record changed interval(s) in **History** → Frames and the new type or old → new type in Details; unchanged events are excluded from this summary.

**Points and intervals**　The Note prefix defaults to **Point** on one frame and Interval over multiple frames. Both endpoints are inclusive. Right-click Note to mark a single frame as an interval if a short state fell within that frame. Select **Point** event to clear the exception. Shorten a multi-frame interval before assigning Point. Matched BORIS states and paired endpoints retain interval semantics even on one frame.

**Linked IDs**　Click an event Note cell, then a box to link a unique ID or a coordinate marker to append its name. Double-click a marker or event Note to edit IDs (such as `3,7`) separately from the text. A marker can reference a frame. An event uses its existing interval. Hover over **Frame** to see elapsed time. F2 edits event text only. Legacy text stays unchanged. After a rename, swap or merge, check the status bar for references to review, particularly across edit boundaries.

## 15.7 Matching BORIS events, pairing points and splitting intervals

1. Open the video and any existing annotations and wait for indexing. Choose **Edit → Events → Event types → Import BORIS** or **File → Import**. Observation and conversion rows remain visible. BORIS enables observation and timing controls and disables SQLite conversion. See [Video Ch. 6, Lesson 07 · 12:28](https://www.youtube.com/watch?v=Mm9TZ384VbA&t=748s).
2. Check the observation. Only a unique filename match is preselected. Verify the observation ID, video content and duration, especially for moved or renamed media.
3. **Event time** subtracts the observation time offset and finds the nearest video timestamp. Choose **Frame index** only if every event has a reliable zero-based index for this exact video. Reviewer adds one. The preview counts source records that map to different frames under the two methods. Check known events. Importing again replaces the current reference.
4. Click **Import reference**. Read-only columns R1, R2 and so on show original behavior names. Double-click to jump to a start frame. Saving leaves these references out. Open **Event types → Match BORIS**. Choose enabled target types per row. Add any required types in **Event types** first.
5. Select rows with a wildcard such as `T*-1` or a regular expression such as `T\d+-1`. Both match the entire original name, case sensitively. In wildcards, `*` matches any length and `?` one character. Check the selected type and event counts, choose a target and click **Assign to selected rows**. Repeat for other groups. Assign **Skip** to remove a mapping.
6. To turn two point events into one interval, open **Paired points to interval**, choose an enabled target type and enter separate start and end patterns. Inspect subjects, modifiers, names, frame ranges and skipped points in the preview. Use **By type** to keep a state as one interval.
   - Match equal numbers with regular expressions `T(\d+)-1` and `T(\d+)-2` or wildcards `T*-1` and `T*-2`. Supply the same number of capture groups on both sides. Groups match in order. Each `*` or `?` counts as one capture.
   - With no captures, points pair in time order. Examples include `start` and `end`. If you verified that a project uses `2` to close numbered intervals, use the regular expressions `T\d+-1` and `2` without capturing the number.
   - Subjects and modifiers must match. Revise patterns that match the same name. Incomplete pairs and multiple starts for one end are skipped. Each valid pair produces one inclusive interval.
7. In **Interval ends to points**, filter BORIS states by wildcard (e.g. `freeze*`) or regular expression (e.g. `freeze|wait`). Choose both target types. The preview shows each original endpoint frame. Hover over a point to check its note. Each point keeps the subject, modifier and corresponding comment. Two transitions in one frame still produce two points. Existing BORIS point events are ignored.
8. Check the new event count. **Apply** commits only the active tab’s preview. Undo or redo the match as one edit. **Unload reference** leaves matched events intact. Only the native event type, frame range and optional note are saved. Repeat matches account for identical records and their multiplicity. **Review** any records edited after a match.

Point events occupy one frame. State events pair by subject, behavior code and modifier. Point events with start and stop names remain separate. Reference keys use `BORIS · behavior code`. Notes combine subject, modifier and comments. Use a single-video media observation. Check projects with multiple players or files, extra time mappings, unpaired states, out-of-range times or a known duration difference over 0.1 s before importing.

First extract trial numbers with `T(\d+)-1` and `T(\d+)-2`. Only 16 intervals match in this example. Inspect the remaining records. Here, each of the other 34 starts is followed by a `2` described as `end`, with no interleaving or duplicates.

![Fig 15-1](../figures/Fig_15-1_verified-pairs.png)\
*Fig 15-1 Pairing by trial number produces 16 intervals and skips 34 points. After verifying end code 2, the lower rule produces 50 intervals with no skipped points.*

Only after verifying the order, use `T\d+-1` and `T\d+-2|2` to pair in time order. Check all 50 intervals before applying. Commit only the final preview to avoid duplicating the first 16 intervals.

For review fields and saving to a boutlist, see [Boutlists, review and synchronization](16_Boutlists_and_Review.md).
