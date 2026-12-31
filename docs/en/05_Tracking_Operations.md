# 5 Tracking and correcting tracks

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## 5.1 Choosing a tracking method

Use **Tracking** to record positions for a particular **Track ID**. You can start with a video alone. If the appearance is stable, sample a template in a clear frame and extend the track automatically. After occlusion, verify identity before reusing the ID.

| Function | Input basis | **Output** | Applicable tasks |
| --- | --- | --- | --- |
| **Manual** marking | A manually specified position and box dimensions in the current frame | A single-frame box for the current ID | Filling missed detections, correcting occluded segments, and establishing sparse key positions |
| Automatic template tracking | One or more image templates, a search region, and scoring criteria | **Target** boxes and matching information accepted frame by frame | **Tracking** targets whose appearance remains distinguishable |
| `Mouse guided` | Image templates and a continuously moving mouse-controlled search center | **Target** boxes that pass the same scoring criteria | Fast-moving targets with unstable predictions but distinguishable appearances |
| `Assist` | An initial box generated manually or automatically, and a local image | A box refinement result subject to boundary constraints | Improving box dimensions and local center positions |
| `Edit → Trajectory` | An existing target trajectory and a selected frame interval | **Trajectory** coordinates committed after preview | Local curve correction, redrawing, smoothing, point redistribution, and overall transformation |
| **Camera** **Anchor** tracking | A selected background anchor and its image template | Frame-by-frame observations of a **Camera** anchor | Providing position observations for existing camera motion compensation |

**Tracking**, **Inference**, and Match serve different purposes: Inference detects targets in video and generates detection trajectories; Tracking supplements or corrects positions under a specified ID; Match handles alignment, matching, and binding between imported manual trajectories and detection trajectories. Tracking `Overwrite` does not merge **IDs** or combine trajectories with different identities.

For box and point tracking, follow the steps below. If a target leaves the search area, the template drifts or the score drops, note the affected frames and use [Chapter 6](06_Tracking_Templates_and_Parameters.md) to adjust settings.

## 5.2 Coordinates, Frame Numbers, and Data States

### 5.2.1 Coordinate Definitions

Annotations use pixel coordinates in the original video image: the coordinate origin is at the upper left, `x` increases to the right, and `y` increases downward. `x/y` represents the box center, and `w/h` represents the width and height of the axis-aligned box, all in original video pixels.

Display zoom, panning, **Camera compensation**, and **Fixed canvas** only change the mapping between displayed images and interaction coordinates. Mouse clicks are mapped back to original video coordinates before annotations are generated; automatic matching always reads the original video image. Blank areas of an expanded canvas without original video image content cannot be used to add marks or capture templates.

Object tracking stores the full box in source coordinates. During active tracking, you can click in the canvas outside the image or drag the center and handles across the image edge. Camera Anchor uses point positions within the source image.

An edge template samples only visible pixels. If a complete template match fails **Score** or **Margin**, automatic tracking can retry with part of the template near the predicted position and recover the full box from that match. The partial match still needs to pass **Score** and **Margin** and leaves the stored template intact. If too little texture remains visible, pause at the last reliable position or continue manually.

> **Example** The original video is 1920 px wide, and the display window scales the image to half size. A movement of 10 px on screen corresponds to approximately 20 px in the original video; `Offset X = 10` still means 10 px in the original video, rather than 10 px on screen.

### 5.2.2 Sequential Decoded Frame Numbers

`frame` starts at 1 and numbers actual decoded images consecutively in decoding order. Gaps in container timestamps do not cause virtual images to be inserted according to “timestamp difference × FPS”, or images to be duplicated to fill the gap.

Random seeking uses the video image index to locate a decoding starting point and verifies the decoded result. When timestamps cannot be used reliably, sequential decoding and counting from the beginning provide a fallback. The index may need to be built during the first seek; while waiting, the last confirmed image remains displayed, and an unconfirmed image is not used to represent the requested frame.

> **Example** If the timestamps of decoded images 1000 and 1001 differ by 0.8 s, they are still labeled `frame = 1000` and `frame = 1001`. Tracking operates between the two actual images without generating additional duplicate records.

Sequential frame numbers provide a consistent image reference for recognition, annotation, and seeking, but do not prove that no actual images were lost during recording. Durations calculated using the following formula rely on a time model based on sequential images and the nominal frame rate:

$$
\frac{\mathrm{frame}_2 - \mathrm{frame}_1}{\mathrm{FPS}}
$$

For analyses involving actual recording time, independently confirm whether timestamp gaps result solely from container issues. Loaded legacy CSV files retain their original frame numbers; the program neither guesses renumbering from gaps nor automatically verifies their coordinates. Before indexing is complete, new edits in the current session record the identity of the corresponding image; after indexing, the program maps these edits, templates, previews, and associated undo records to verified sequential frame numbers. If an image cannot be identified uniquely, edits are retained, final output is suspended, and `Frame mapping pending` is displayed.

### 5.2.3 Four Data States

| State | Meaning | Entered in formal **History** | Merged into the result data table |
| --- | --- | --- | --- |
| **Match** candidate | A position found by the current algorithm that may not pass the thresholds | No | No |
| Pending **Tracking** points | **Manual** marks, accepted automatic points, or pending deletions | Not yet committed as a complete segment command | The session must be committed before saving |
| **Trajectory** preview | A candidate trajectory produced by curve editing, fitting, or transformation | No | `Apply` or `Discard` is required first |
| Committed working data | **Edit** results for which `Finish` or `Apply` has been executed | Yes | Written when saved |

`Finish` commits changes to the current working data and History; it does not save them to disk. `Cancel` only discards an uncommitted session and cannot cancel changes already committed to History; use History Undo for committed changes.

On first entering a new manual or automatic Tracking session, the program displays the `Start tracking` dialog. Check or modify `Track ID`, `Class`, `Box W/H`, and `Assist`, then press `Start`; `New` to the right of the ID fills in a currently unused ID. If no identity is selected and no previous tracking identity is retained, the ID is initially blank in both the panel and the dialog; pressing Start with this field blank automatically assigns an unused ID when tracking begins. Overwrite and pause rules for existing IDs are displayed in the dialog; selecting an existing ID means continuing to correct that identity. Manual takeover, pausing, and resuming within the same session do not display this dialog again. **Cancel** creates no session, does not pause video playback, and does not commit other pending edits. Trajectory and Camera Anchor have their own entry procedures.

## 5.3 Interface and Controls

Tracking contains a shared top area and four tabs: `Track Motion`, `Templates`, `Weights`, and `Advanced`. The shared area remains visible when switching tabs; the shared buttons on the right are `Cancel`, `Finish`, and a state-dependent `Start / Run Auto / Pause / Resume` button. The main control area uses a consistent fixed height; Advanced content scrolls vertically instead of increasing the height of the entire panel to accommodate settings.

The initial values below are the values used when the controls or tracking controller are first created. Loaded software preferences, selected target boxes, previously adjusted regions, and the current session state may change the displayed values. Numeric inputs are edited as text; numeric fields and drop-down lists do not change in response to the mouse wheel.

### 5.3.1 Shared Top Area

| **Control** | Input or initial value | Behavior and purpose |
| --- | --- | --- |
| `Track ID` | Nonnegative integer | Specifies the target identity to add or correct; press Enter or `Use ID` after entry to validate |
| `Use ID` | Button | Validates the ID; continuing with an existing ID requires confirmation; does not add trajectory points by itself |
| `New` | Button | Fills in the largest numeric ID in the current working data plus 1; does not write a record by itself |
| `Class` | Initial class list comes from INI classes; a name can be entered | **Class** of points written in this session; when using **YOLO Assist**, it must agree with the configured model class mapping |
| `Assist` | `None` | `None / Edge / YOLO`; shared by manual and automatic marking |
| **Output** | `Fixed box` | **Fixed box**, **Previous box**, **One point**, **Multiple points**, **Pts + auto box** and **Reuse pts + box**. See 5.7 |
| `Box W/H` | 9 / 9 px; permitted range 1–65535 | Initial manual box width and height; may be filled automatically when an existing box is selected or **Auto** is taken over manually |
| `Auto next` | Selected | Advances one frame in the tracking direction after a manual point is completed; does not control frame-by-frame **Auto** execution |
| `Overwrite` | Cleared | Whether **Auto** may replace existing positions with the same ID without confirmation |
| Status line | Single line of text | Displays the current action, failure reason, and `Pending` count; hover to view the full content |
| `Cancel` | Available during a session | Discards the entire pending session and exits |
| `Finish` | Available during a session | Commits the entire session as one **History** edit and exits |
| State button | `Start`, etc. | Starts or pauses manual marking when no templates exist; runs or pauses **Auto** when templates exist |

## 5.4 Standard Operating Procedures

### 5.4.1 Procedure A: Create a New Automatic Trajectory

**Prerequisites:** A video is open, the current image has finished seeking, and a separate target trajectory needs to be added.

1. Open `Tracking → Track Motion`, click `New`, and check `Track ID` and `Class`.
2. Seek to a frame in which the target is clear, its identity can be confirmed, and background interference is limited.
3. Click `Add Template`, then click the recognized feature center. Alternatively, Alt + Shift + left-click directly in the video. See [Video Ch. 2, Lesson 02 · 04:22](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=262s).
4. Wait for the template status to become available. Check the captured content in `Templates`, then return to `Track Motion`.
5. Click `Template area` and adjust the cyan box to include features that can be recognized consistently. Avoid including excessive unrelated background.
6. Click `Search area` and adjust the yellow box to include likely target positions in the next frame, with room for the complete template.
7. If the final annotation position differs from the feature center, use `Mark offset` to set the target center.
8. For the first run, use `Search = Predict` and `Stop due to = Poor match`, retain the initial **Score** and **Margin** thresholds, and decide whether to enable Assist according to the target.
9. Click `Run Auto`. Check that the box covers the same individual while monitoring **Score**, **Margin**, Rate, and the status line.
10. **Pause** and inspect the current point, trajectory, and timeline coverage. Correct erroneous points through manual takeover or local retracking.
11. Click `Finish` to commit this tracking session as one History edit.
12. Save the annotation file using the program's saving controls and complete the checks in the saving procedure.

**Result:** A pending box is generated at the template source frame; subsequently, automatic points are generated only by matches satisfying all acceptance criteria. Passing through a frame does not automatically annotate it if recognition fails.

### 5.4.2 Procedure B: Extend an Existing ID

1. Seek to a frame with a reliable existing box for the ID, and select that box.
2. Check the ID, class, and manual box dimensions filled in automatically by Tracking.
3. You may press `Use ID` to check the identity beforehand; when starting the session, review the existing-ID rules in the `Start tracking` dialog and press `Start`.
4. Create a template from a reliable frame and adjust the search region.
5. Run toward the missing segment. Select `Reverse` when filling earlier video frames.
6. When an existing position with the same ID is encountered, retain it, pause for inspection, or allow overwriting according to the task.
7. Check the position, identity, and box dimensions at the join, then `Finish` and save.

**Result:** New points continue the same ID. Existing records remain unchanged except for frames explicitly edited in this session; no other ID is automatically renamed or merged.

### 5.4.3 Procedure C: Add a Segment Manually

1. Select an existing box to reuse its identity, or create an ID with `New`.
2. Select `Fixed box` and set `Box W/H`; select `Previous box` to reuse historical dimensions.
3. Check `Auto next` and `Reverse`. `Auto next` is usually enabled for frame-by-frame clicking and can be disabled when marking only a few keyframes.
4. With no templates, click `Start`, confirm the settings dialog, and enter continuous manual marking mode.
5. Click the target position in each frame. Confirm that the current frame is displayed before specifying the next point. See [Video Ch. 2, Lesson 01 · 00:50](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=50s).
6. Correct errors using Ctrl + Z, Delete in the current frame, or another click.
7. Right-click the image or click `Finish` to commit; Enter on the Tracking tab operates Start/**Pause**/Resume.

**Result:** Each click writes one position for the same ID in the current frame. **Manual points** do not automatically create new templates or connect unmarked intermediate frames.

### 5.4.4 Procedure D: Make a Temporary Correction During Other Work

1. Select the target box to correct and check the current frame and target identity.
2. Hold Alt and left-click the correct position in the video; if there is no session, confirm the settings dialog, after which the program processes this click. Pressing `Cancel` leaves this click unmarked.
3. To correct consecutive frames, keep holding Alt and click frame by frame with `Auto next`.
4. Release Alt.

**Result:** If no Tracking session existed before this operation, a continuous manual session is created while the main function tab stays in place. Releasing Alt retains the **Track ID** and pending points; the same identity continues without creating another session. An existing Auto session resumes or remains paused according to the manual takeover rules. Use Finish or right-click to commit everything when done; Enter on the **Tracking** tab operates Start/**Pause**/Resume, while Enter on other tabs retains its commit behavior. Use **Cancel** or Esc to discard the pending session.

## 5.5 Identity, Class, and Session Management

### 5.5.1 Track ID Confirmation Rules

`Track ID` accepts nonnegative decimal integers. Negative values, letters, and inputs containing decimal points are invalid IDs; the maximum is 9007199254740991. `001` and `1` represent the same numeric identity; display padding does not create a new identity.

Press Enter or click `Use ID` after entering a value to validate it. If this separate check finds an existing ID:

- Choose Yes to continue using that identity. Manual marking may replace positions in overlapping frames; Auto follows the Overwrite rules.
- Choose No to clear the `Track ID` field and enter another ID.

After identity selection is cleared, the last ID that was merely selected is not retained as the default tracking target. If no object tracking has been completed, **Track ID** returns to blank; otherwise, the most recently completed object ID may be retained. An ID explicitly entered or specified with New is retained, and an ongoing Tracking session does not change IDs when ordinary selection changes.

When starting a manual or automatic session, the `Start tracking` dialog jointly verifies the ID, class, and initial box settings. Selecting an existing ID displays the applicable rules; pressing `Start` means continuing with that identity, without a repeated Yes/No prompt. Pausing and resuming within the same session do not repeat verification.

This confirmation only establishes which identity to use; it does not unconditionally authorize Auto to overwrite all existing positions for that identity. Existing-ID confirmation and Auto overwrite confirmation are separate operations.

### 5.5.2 Selection Linkage and Class

Without an active session, selecting an existing box in the current frame fills in its ID, **Class**, and W/H. Once a session starts, ID and class controls are locked; clicking another object within the session does not automatically change the tracked identity to another ID.

`Class` accepts custom names; leading and trailing whitespace is removed and the name is converted to lowercase when written. The class applies to records written in this session; continuing to track the same ID does not automatically rewrite the class of all unedited frames for that ID.

> **Example** Existing data for ID 123 has class `hornet`. Selecting ID 123 on the correct box and extending it creates new points with `hornet`. If Class is manually changed for this session, only points written or replaced in this session use the new class; this operation does not change the class of the entire trajectory.

### 5.5.3 Session Boundaries

| Operation | Effect on the session |
| --- | --- |
| `Pause`, dragging the progress bar, or jumping frames | Pauses, retains pending points and templates, and invalidates old background requests |
| Switching the four **Tracking** tabs | Pauses and exits current template selection or manual clicking mode, retaining the session |
| Switching to the main `Edit` panel | Pauses and retains the session, allowing further use of shared trajectory tools |
| Returning to `Camera` during a **Camera** **Anchor** session | Pauses and retains the anchor session |
| Switching to another main panel that commits on leaving | Commits the session first; unresolved curve previews prevent commitment |
| Starting playback | Pauses tracking and retains the session, identity, templates, and pending points |
| Saving or performing another edit requiring commitment | Commits **Tracking** first; curve previews require `Apply / Discard` first |
| `Finish` | Commits the entire session, retains in-memory templates for the current video and target ID, and unlocks identity controls |
| `Cancel` | Discards the pending session, retains in-memory templates for the current video and target ID, and restores the pre-session selection |

Use `Finish` or `Cancel` explicitly when deciding whether to retain or discard a segment; do not rely on indirect panel-switching behavior. Recovery snapshots and normal SQLite saving are different mechanisms; waiting for a recovery snapshot does not replace saving results.

### 5.5.4 State Button

| Button text | Current meaning | Clicking again |
| --- | --- | --- |
| `Start` | No templates; manual marking has not started or is paused | Starts manual marking |
| `Pause` | **Manual** marking or **Auto** is running; the button is selected | Pauses the current operating mode |
| `Run Auto` | Templates are available and ready to run | Continues automatic matching from the current tracking starting point |
| `Resume` | Templates are available; **Auto** is waiting after a pause or manual intervention | Continues from the current corrected position |

Button text indicates the operating state, not whether data has been saved. Pending results remain present while paused.

Tracking session preparation, template sampling, weight calculation, frame-by-frame matching, Edge/YOLO Assist, and trajectory preview calculations share the loading progress bar at the lower right of the window; the corresponding indication ends when a task is canceled, fails, or is superseded. This bar indicates ongoing work, not confidence or a completion percentage. Tracking status text continues to display failure reasons and pending counts.

## 5.6 Manual Marking and Automatic Tracking Takeover

### 5.6.1 Output Box Dimensions

`Fixed box` uses **Box W/H** as the fixed reference width and height of the output box; these can be adjusted directly during manual marking or while **Auto** is running/paused. The next accepted result uses the latest values, and an uncommitted box in the current frame is updated immediately. When a new template is set, **Box W/H** is initialized from that template's dimensions; subsequent recognition results do not overwrite the input values. When Rotate is recognized, the output box uses the enclosing rectangle of this fixed reference size after rotation, without accumulating the previous rotated width and height. Scale can still be used for appearance matching but does not scale **Fixed box** output dimensions. Assist may correct position while retaining these fixed dimensions in this mode.

For manual points, `Previous box` uses the dimensions of the most recent box already passed in the tracking direction, falling back to **Box W/H** if none is found; Auto uses the dimensions of the matched template and pose. Adjusting output dimensions does not change template images or search regions; **Template** area/Search area remain independent settings.

### 5.6.2 Auto next and Direction

When `Auto next` is enabled, completing a manually specified position advances one frame in the direction determined by `Reverse`. When disabled, the current frame remains displayed for repeated correction; Finish or right-click only commits the session and cancels unaccepted tracking requests, without advancing an extra frame.

During a manual retry after a low-score failure, enabled **Auto next** requests the next frame whether the retry succeeds or fails, except at the video boundaries. If the retry still fails, the next frame remains paused; if that frame contains the same ID and overwriting has not been allowed, the corresponding conflict pause remains and overwrite confirmation is not bypassed.

After a manual point automatically advances the frame, if the displayed frame has no new point and is adjacent to the predictor state, Resume processes the current frame first to avoid skipping it.

### 5.6.3 Temporary Takeover with Alt

Alt must be combined with a left-click inside the video. Pressing Alt alone does not enter marking mode, switch function tabs, or generate a box following the cursor. See [Video Ch. 2, Lesson 11 · 27:27](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=1647s).

| State before takeover | Alt + left-click | Releasing Alt |
| --- | --- | --- |
| No **Tracking** session | Starts a continuous manual session and immediately corrects the clicked frame | Retains manual marking mode, identity, and pending points |
| Existing manual session | Corrects the current frame within the original session | Retains the original session without committing the segment |
| **Auto** running | Invalidates in-flight results and takes over manually, retaining templates and existing points | Resumes **Auto** if no unresolved failure exists; otherwise remains paused |
| **Auto** paused, including low-score pauses | Corrects within the original session and retries as applicable | Resumes after manual position verification passes in two consecutive frames; otherwise stays paused, or `Resume` can be pressed explicitly |
| **Camera** **Anchor** session | Pauses and prompts the use of `Correct` | Does not write the click as an object trajectory |
| Active **Trajectory** preview | Requires the preview to be resolved first | Object manual takeover is available only after `Apply / Discard` |

Manual takeover of running Auto prioritizes the current template box dimensions rather than shared **Box W/H** or adjacent old box dimensions; purely manual sessions still generate initial boxes according to Fixed box/Previous box settings. Manual correction updates the recognition center and motion prediction starting point, preventing continued movement along the previous incorrect prediction.

If **Auto next** decoding or a manual retry is still processing when Alt is released, resumption waits for that operation to finish. Losing window focus ends temporary takeover but does not automatically resume Auto. Dragging the progress bar, seeking frame by frame, and clicking Play only pause tracking; they do not invoke Finish or delete templates or pending points.

Once manual marking mode is active, holding Ctrl + Alt continuously specifies the target at the mouse position within the video and advances to the next frame, without individual clicks. The submission rate does not exceed the bottom Speed setting, and direction follows Reverse; releasing either key immediately pauses continuous specification while retaining the session. Pressing this combination before entering manual marking mode does not start adding points. Image clicks during manual marking, automatic tracking, and **Change position** Continuous do not trigger trajectory point selection or ordinary box selection.

**Manual** mode displays a green dashed box following the cursor, with dimensions determined by the current session's manual box rules; Auto takeover uses template dimensions. The pending box in the current frame is also green and dashed, with two diagonals of equal thickness identifying the center; changing frames does not leave the previous frame's pending box displayed.

Pressing Esc during temporary Alt takeover withdraws only changes made during that takeover; previously pending trajectories are retained. If there was no existing session, Esc discards this temporary session. In an ordinary, non-temporary session, Esc executes Cancel.

### 5.6.4 Manual Correction and Retry in a Failed Frame

On a low-score pause, the image displays the candidate template box and search box from that attempt. The candidate box indicates only the position attempted by the algorithm, not that recognition passed in that frame.

After a position is manually specified, the program records the manual point first, retains the template library, and retries the same frame. Verification uses the automatic prediction state retained before the click, without first resetting the prediction center to the clicked position; subsequent tracking still corrects its prediction starting point using the manual point. A retry candidate must satisfy:

1. **Score** reaches its threshold.
2. **Margin** reaches its threshold.
3. The horizontal difference between the final candidate center and manual center does not exceed `max(3 px, manual box width / 2)`.
4. The vertical difference does not exceed `max(3 px, manual box height / 2)`.

The manually specified position is retained regardless of whether verification passes. On success, candidate scores and recognition positions are recorded within the original manual operation's local undo step; no additional mark is created.

> **Example** For a 10 × 8 px manual box, the permitted center differences are 5 px horizontally and 4 px vertically. A candidate with a high score but a horizontal distance of 20 px is not accepted as the manually corrected target, preventing a jump to a neighboring individual after the target is clicked.

Auto resumes after these conditions pass in two consecutive frames along the current tracking direction; repeated clicks in the same frame do not accumulate, and frame jumps, low scores, or excessively distant candidates interrupt consecutive confirmation. **Manual** mode remains active after the first confirmation; **Auto next** advances according to its existing setting. If the second confirmation occurs during Alt takeover, resumption waits until Alt is released and any in-flight frame change is complete; **Mouse guided** still requires a guiding position. Explicitly pressing Resume continues the existing workflow for manually confirming candidates, without waiting for two verifications.

### 5.6.5 Manual Marking versus Adding Templates

An ordinary manual left-click or Alt + left-click only specifies a position and retains existing templates without adding an appearance sample. To adapt automatic matching to a new appearance, use `Add Template` or Alt + Shift + left-click.

> **Example · Filling a brief detection gap**

**Condition:** ID 123 is missing in frames 1000–1050, with the same hornet before and after the gap.

**Procedure:**

1. Select the reliable ID 123 box in frame 999 and confirm continued use of that ID.
2. Create a template from a clear feature and run forward into the missing segment.
3. If fast motion causes failure, correct with Alt + left-click and continue according to the key-release rules.
4. Without Overwrite enabled, approaching the existing position at frame 1051 causes a conflict pause.
5. Compare the end of the new segment with the existing frame 1051 position, confirm identity and continuity, then Finish.

**Effect:** Missing positions for the same ID are added while the reliable existing segment afterward is retained. Frames with failed matches and no manual marks remain empty.

> **Example · Building a track from known positions**

**Condition:** The target can be confirmed manually, but most frames are blurred and cannot be recognized automatically with consistency.

**Procedure:**

1. Create an identity with New and disable **Auto next**.
2. Specify reliable centers manually in frames 100, 110, and 120, then commit.
3. Select that ID and range 100–120 in **Edit** → **Trajectory**.
4. Select **Edit**, enable **Fill gaps**, and Preview.
5. If the actual route curves, add or drag anchors in intermediate frames and adjust handles.
6. Inspect the preview frame by frame, then Apply and save.

**Effect and principle:** Frame-by-frame in-between positions are generated between key positions, with added frames marked curve_fill. The result is a trajectory estimated from manual positions and curve constraints, not successful template recognition in every frame. The same objective can also be achieved by combining **Change position** and Interpolate in **Edit**; this procedure uses manual Tracking key positions and Trajectory gap filling.

> **Example · Recovering after tracking a nearby individual**

**Condition:** The same ID incorrectly follows another insect in frames 2000–2300.

**Procedure:**

1. **Pause** and return to frame 1999 or an earlier reliable position.
2. Verify identity manually and correct the starting point if necessary.
3. Delete unsuitable templates or add reliable templates.
4. If no old points in the erroneous segment should remain, first Delete 2000–2300; otherwise, enable Overwrite to replace them frame by frame.
5. Run again, inspect failed frames, and add manual points.
6. Finish after confirmation.

**Effect:** Overwriting replaces only newly accepted positions; deleting first prevents old erroneous records from remaining in frames where retracking fails. Operations can be undone individually before commitment or as a complete segment afterward.

## 5.7 Tracking a single point or a set of points

Named points of the same ID share one row and can form branching skeletons. Give different individuals distinct IDs. Set **Track ID** and class, then choose the output. Finish or cancel a session before switching between box and point tracking.

| **Output** | Behavior |
| --- | --- |
| **Fixed box** / **Previous box** | Follow the box rules in 5.6 |
| **One point** | Choose a node. A new row stores its position with zero width and height |
| **Multiple points** | Mark several nodes under one ID without requiring a box |
| **Pts + auto box** | Choose the tracked nodes and box nodes independently in **Nodes**. A box needs at least two distinct visible box points. Default padding on each side is 25% of the longer span, including any portion outside the image. Insufficient points leave a point-only result |
| **Reuse pts + box** | Pick a visible reference node on the preceding frame in the tracking direction. Place it on the current frame to translate selected points and the existing box |

1. Open **Nodes**. Check the keys from the current instance or model. For a new set enter comma-separated names in marking order and click **Apply**. Select a row to copy from an adjacent frame, mark a node missing or occluded, or change a lock. Click **Back**, click outside the table on the panel background or change tabs to return. See [Video Ch. 5, Lesson 04 · 04:56](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=296s).
2. Alt-click to mark a node. Multiple-point modes advance to the next unmarked node before **Auto next** advances the frame. Drag a point to correct it. Dragging beyond an edge keeps the actual coordinates. Locked points stay protected. A point-only row uses the median visible x and y. Independent model boxes remain intact.
3. For automatic tracking, mark the starting frame first. **Linked** shares motion estimates. **Separate** searches independently. **Model** uses pose weights loaded in **Inference → Model** with matching node names. Start tracking to associate the whole instance. Ambiguity or loss of all usable results pauses tracking. Enable **Pause on loss** to require all selected points.
   Within one tracking session and ID, each point has its own templates. Mark visible points and click **Add Template**, repeat on another frame for other points, then click **Start** on a frame with visible points. Adding a sample for the same point and frame replaces it. Points outside the image cannot seed templates. **Template** search uses the CPU. Model tracking follows the device set in **Inference**.
4. Inspect pending rows, click **Finish** and save. Use **Edit → Pose** for single-point edits or swaps. Point-only interpolation can fill missing rows without creating boxes. Existing detector boxes stay in place. New automatic boxes follow their selected nodes.

> **Example · Defining several points for one animal**

In Nodes, enter `body,left,right,tail`. Check all four in Track and only body and tail in **Use for box**. If these two nodes are 80 pixels apart horizontally, 25% padding adds 20 pixels on each side. The resulting box is 120 by 40 pixels. Antennae extending beyond it do not enlarge it. With only one usable box node, point observations can still be stored. The checkboxes control membership independently of names, labels and colors.

**Manual input**　Alt-click to place the current point. Multi-point modes advance to the next checked node awaiting input. Mark unavailable nodes missing or occluded. Leading missing states are pending until a valid position exists. Click a node again to deselect it and retain the ID. Drag to adjust one point. Check Overwrite before repeated placement, copying or automatic tracking. Tracking copies from the adjacent frame. **Edit** → **Pose** copies can skip empty frames. **Reuse pts + box** takes the preceding frame in the tracking direction. Select a shared reference and indicate its new position.

**Partial visibility**　If only body and tail are clear on frame 10, mark these and add templates. If the antennae become visible on frame 13, mark them and add templates again in the same ID session. Each point has its own templates. Start on a frame with at least one selected point inside the image. Try Linked for shared motion or Separate for independently moving parts. Model uses the inference device and selects one instance using common point positions, motion, edge lengths, confidence and box overlap when available. All points come from that instance. **Template** searches use the CPU.

**Review**　Allow partial results to keep tracking visible nodes through occlusions. Ambiguous identity or loss of usable observations still pauses tracking. Inspect the ID, point names, locks and direction on the last reliable frame. Correct points or collect templates as needed. **Review** the pending results, then Finish and Save. Finish or discard a session before switching between box and point engines.

If only the head and thorax are clear in frame 30, collect those two templates first. Advance one frame, confirm the same animal and ID, then sample the abdomen. Check each template’s source frame so an earlier position is not mistaken for a new observation.

![Fig 5-1](../figures/Fig_5-1_tracking-partial-nodes.png)\
*Fig 5-1 Record two clear points in frame 30 and leave the abdomen unset.*

## 5.8 Overwriting, Deletion, Undo, and Redo

### 5.8.1 Same Frame and Same ID

After a frame is edited manually or automatically, one final position for that ID remains in that frame. Repeated clicks update its position rather than adding multiple boxes for the ID. If the original data contains duplicate rows for the same ID, editing that frame consolidates them into the current position; starting a session does not globally deduplicate unedited frames.

Other IDs are not replaced. Overlap with another insect does not automatically merge identities. Undo can restore the original records in that frame, including pre-existing duplicate rows.

### 5.8.2 Two Levels of Overwrite Permission

With Overwrite cleared, Auto pauses before an existing point with the same ID in the processing direction, including both committed and session-pending points. Clicking **Run Auto**/Resume again asks whether overwriting is permitted for this continuous run. Choosing Yes allows the run to pass through existing positions; pausing ends this temporary permission. See [Video Ch. 2, Lesson 04 · 09:41](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=581s).

With Overwrite selected, Auto may recognize again and replace existing points directly without prompting for that conflict. Overwriting performs recognition again using the current templates and prediction; it does not jump to and reuse the original incorrect coordinates.

Direct manual specification is an explicit single-frame correction and is not subject to **Auto** overwrite confirmation. Overwrite neither reassigns IDs nor accepts low-scoring results.

> **Example** Frames 2000–2200 have switched to a neighboring honeybee. Return to a reliable position at frame 1999, correct the starting point manually and capture templates again if necessary, then enable Overwrite and retrack. Accepted new results replace old points frame by frame. If a new match is rejected in a frame, the old erroneous point is not automatically cleared; use **Delete** to remove an incorrect interval.

### 5.8.3 Single-Point Deletion

During an active Tracking session, press **Delete** with image focus to delete the current ID's position in the current frame. This can delete a pending point or a point that existed before the session; other frames and IDs remain unchanged. Pressing Delete in an empty frame does not create a deletion record.

When a text field has focus, Delete retains its text editing function. Delete in a Trajectory Edit preview removes selected control anchors, which differs from **Tracking** single-frame point deletion.

### 5.8.4 Range Deletion

1. Click `Delete` in `Track Motion`.
2. Enter frames or intervals in `Frames` in the `Delete track range` window, for example `100-140, 200, 260-275`. See [Video Ch. 2, Lesson 09 · 21:42](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=1302s).
3. Drag the video progress bar to check start and end positions while inspecting the deletion preview bands.
4. Click `Delete` in the window to confirm.
5. Inspect the result; use Ctrl + Z to undo this range deletion if necessary.
6. Commit it with the session's other point changes using `Finish`.

Ranges include both endpoints and are limited to valid video frames; a blank field uses the current frame. `140-100` is treated as 100–140, `-140` means the first frame through 140, and `200-` means 200 through the last frame. Separate multiple ranges with ASCII commas. Invalid ranges cannot be confirmed. The window is nonmodal and allows continued navigation. Closing it without confirmation performs no deletion; the entered Tracking session still requires Finish or **Cancel** as appropriate.

One range deletion is undone as one local operation. It deletes records for the current target, not video images or the template library; these frames can be recognized again later.

### 5.8.5 Undo Before and After Commitment

| Stage | Effect of Ctrl + Z / Ctrl + Y | Exclusions |
| --- | --- | --- |
| Uncommitted **Tracking** | Undoes/redoes point operations individually; range deletion is one step; automatic points are usually one step per frame | Does not undo template enabling/deletion or other library management, or restore all UI parameters |
| Temporary Alt takeover | **Point** operations remain in the local stack; Esc withdraws this takeover | Does not clear the pre-takeover session |
| **Trajectory** preview | Undoes/redoes a drag, redraw stroke, or preview modification | Not yet written to global **History** |
| After Finish | The whole **Tracking** session is one global **History** edit | No longer undoes that session frame by frame |
| After **Trajectory** **Apply** | The entire curve modification is one global **History** edit | Does not undo individual control handles |

Local undo records deltas for affected points instead of writing a complete History entry for every frame. Undoing a point operation pauses Auto and may seek to the affected frame; inspect the current starting point before continuing tracking.

`Pending` counts positions and deletions currently held for commitment in this session, not mouse clicks or undo steps. Repeated edits in the same frame add local operations but usually still count as only one pending position.

## 5.9 Image Marks, Trajectories, and Timeline

### 5.9.1 Current Frame Boxes and Candidate Boxes

An uncommitted annotation box in the current frame contains two crossing diagonals of the same color and thickness as its outline, forming `⊠`. Their intersection identifies the box center and distinguishes pending boxes from ordinary existing boxes.

Cyan **Template area** and yellow **Search area** support sampling, adjustment, and failure diagnosis. A candidate box displayed on a low score is not an accepted annotation box. After changing frames, rely on the current frame's state and pending box rather than inferring its result from the most recent score.

### 5.9.2 Show trail and Display

`Show trail` and `Display → Trail before` are two entry points for the same switch. The current **Track ID** remains selected, existing and pending points are displayed together, and Display settings determine frame range, All/Simple, line style, color, opacity, and width.

Trail before gradient trajectories show the portion before the current frame by frame number; Reverse does not automatically change this to the direction just traversed. Simple can display the entire available path. The pending Tracking trajectory layer uses Trail before configuration; use Simple to inspect the complete pending segment during reverse tracking. After commitment, Trail after configuration can also show the portion after the current frame.

Display colors, gradients, widths, and trajectory appearance processing do not change CSV coordinates. Only editing operations such as Trajectory Apply change data positions. Hiding a trail does not delete annotations.

### 5.9.3 Timeline Bands

| Band | Meaning | **Display** scope |
| --- | --- | --- |
| Yellow | Occurrence intervals of the selected ID | Uses the existing selected-ID display |
| Green | Pending positions added or replaced in this **Tracking** session | **Tracking** main panel, on the layer corresponding to Merge **Target** |
| Black | **Range** currently specified in the **Delete** window | **Tracking** main panel, on the layer corresponding to **Merge Source** |
| Red | Intersection of the deletion range with actual existing/pending points | Overlap layer of the **Tracking** deletion preview |
| Blue | **Frame** interval currently selected in **Trajectory** | `Edit → Trajectory`, on the layer corresponding to **Target** |
| Hover marker | **Frame** number of the trajectory point hovered in the image | Linked to trajectory hovering |

After Delete is confirmed, the range window closes and the black/red previews no longer indicate an operation awaiting confirmation. Green bands indicate pending results, not successful recognition in every traversed frame.

### 5.9.4 Shared Trajectory Point Picking

`Edit → Trajectory → Pick trail` is enabled by default and works across main panels; the corresponding trajectory must be visible.

Near a trajectory point, the cursor displays a ring 10 screen pixels in diameter using that ID's color, with adjacent `class ID (frame)` text such as `hornet 123 (2301)`. Text uses the trail color at the hovered position and follows Simple or gradient settings. The progress bar also marks that frame.

A click seeks only to the point corresponding to the current hover preview and belonging to a visible continuous trail, subject also to the Before/After or All time range under **Display** → **Trajectory picking**. Points outside the range with no hover preview, hidden points, and isolated points cannot be clicked. When multiple candidates lie within 12 logical pixels of the pointer, both hover and click prioritize the point closest in time to the current frame before comparing screen distance; to select another pass precisely, first move the progress bar near that time.

Holding Ctrl temporarily suppresses trajectory hover hints and picking to prevent unintended seeking to a trail frame; after Ctrl is released, suppression continues for 3 seconds before restoring the original settings. Pressing and releasing Ctrl again restarts the timer, without changing the **Pick trail** switch state.

Explicit box editing, scale control points, Camera **Anchor**, Tracking manual marking, and Trajectory previews have their own click purposes and are not overridden by ordinary **Pick trail**. Alt + left-click still marks manually, and Ctrl + left-click retains existing multiple-selection behavior.

## 5.10 Saving, Recovery, and Data Fields

### 5.10.1 Saving Procedure

1. **Pause** tracking and inspect the current frame, endpoints, and key turns.
2. Resolve all Trajectory previews with Apply or Discard. See [Video Ch. 7, Lesson 23 · 36:15](https://www.youtube.com/watch?v=GOuwlBghwIk&t=2175s).
3. Click Finish and confirm that no pending session remains.
4. Check this edit's interval and identity in **History**.
5. Use the program's save controls to write a CSV. Complete verification and path confirmation in the save dialog.
6. To verify the file, reopen the saved result and inspect endpoints, corrected failures, and overwritten segments.

**Pause** alone does not complete step 3; Finish alone does not complete step 5. The save controls can commit pending Tracking first, but do not replace an explicit decision on curve previews.

Recovery snapshots support recovery from unexpected interruptions and may contain copies of pending positions; they do not write every local operation to ordinary History in advance. Do not assume that a recovery or annotation file can reconstruct the image templates and all execution states from that moment.

### 5.10.2 Position Sources

| Position source marker | Meaning |
| --- | --- |
| `manual_point` | Position generated from a manually specified point |
| `manual_box` | **Box** determined manually through template sampling, template region, offset, or similar operations |
| `template_track` | **Template** match position accepted by ordinary **Auto** |
| `guided_track` | **Match** position accepted by **Mouse guided** |
| `edge_assist` | Refined position accepted by Edge |
| `yolo_assist` | Refined position accepted by YOLO |
| `curve_edit` | Existing position modified by trajectory editing, smoothing, redrawing, redistribution, or transformation |
| `curve_fill` | Previously missing frame position added by a curve tool |

The source identifies the final modification type, not a complete log of all processing steps. Multiple Trajectory modes write curve_edit; if analysis requires exact algorithms and parameters, retain separate processing records and pre-edit data. A successful retry after manual failure may also retain a manual source with match scores, so one field alone cannot reconstruct all interactions.

### 5.10.3 Matching and Assistance Fields

| Field | Meaning and units |
| --- | --- |
| `frame` | Actual sequential decoded frame number, starting at 1 |
| `track_id`, `class` | Numeric target identity and class |
| `x / y / w / h` | Final box center and dimensions in source image pixels |
| `best_score` | Best template match score, saved as a 0–1 value rather than the interface percentage string |
| `second_score` | **Score** at the competing spatial position |
| `margin` | best_score − second_score |
| `template_frame` | Source frame of the winning template |
| `recognition_x / recognition_y` | Recognized feature center before **Mark offset** |
| `match_rotation_deg` | Rotation relative to the template reference, in degrees |
| `match_scale` | **Scale** factor relative to the template reference; 1 means no scaling |
| `assist_confidence` | YOLO assistance detection confidence, distinct from template **Score** |

Fields are meaningful only when corresponding operations generate that information; manual overwriting clears matching data that no longer applies. Final x/y may include **Mark offset** and Assist adjustments, whereas recognition_x/y describes the recognition-stage position; differences do not necessarily indicate errors.

Other existing data fields are retained according to editing rules. For Tracking position sources, consult position_source and History first; original `detected` or `confidence` fields alone cannot establish which algorithm entirely produced the current position.

## 5.11 Acceptance Checklist and Shortcut Reference

### 5.11.1 Acceptance Checks for Each Tracking Segment

1. **Identity:** The start, end, occlusions, and individual crossings all belong to the same target; neighboring individuals have not been joined based solely on high scores.
2. **Position:** Final centers follow the prior convention; **Mark offset** is consistent across templates, and edge boxes have been checked.
3. **Frame coverage:** Actual timeline occurrence intervals match required coverage; traversed but rejected frames are not mistaken for existing points.
4. **Source:** **Manual points**, template matching, Assist, curve modifications, and filled frames can be distinguished at the corresponding level in the data.
5. **Curve processing:** Positions outside the edited interval remain correct; locked points, endpoints, missing frames, and local speed changes have been checked.
6. **Commitment:** No unresolved curve preview remains, and Tracking has been committed with Finish.
7. **Saving:** CSV has been written to the intended path, and important positions agree with the original video after reloading.

### 5.11.2 Shortcuts

| Operation | Effect | Conditions or distinctions |
| --- | --- | --- |
| Alt + left-click | Immediately marks the clicked frame manually | Only within valid video image content; releasing the key retains the session, and Finish commits it together |
| Alt + Shift + left-click | Immediately captures a template and switches to **Track Motion** | Does not automatically **Run** **Auto** |
| Alt / Alt + Shift alone | Does not start **Tracking** mode | Requires a click inside the video |
| Ctrl + left-click | Existing multiple selection | Not a **Tracking** manual marking shortcut |
| Holding the left button | Continuous **Mouse guided** guidance | Requires the mode enabled, templates available, and no other active image editing tool |
| Enter with image focus | Start/**Pause**/Resume on the **Tracking** tab; **Tracking** Finish on other tabs; **Apply** for a curve preview | A focused input field retains its own control meaning |
| Right-click the image | **Tracking** Finish | Does not replace **Apply** for an unresolved curve preview |
| Esc with image focus | **Cancel** for an ordinary session; **Discard** for a curve preview | During Alt takeover, withdraws only the current takeover |
| Ctrl + Z / Ctrl + Y | Local or global undo/redo | Determined by the presence of a pending session/preview |
| **Delete** with image focus | Deletes the current frame's **Tracking** point | Deletes selected control anchors in an **Edit** curve preview; edits text in text fields |
| Double-click a template list row | Selects that template and seeks to its source frame | Does not automatically enable use of only that template |
| Ctrl + mouse wheel in template preview | Image zoom | Does not change actual template pixel dimensions |
| Middle-button dragging in template preview | **Preview** panning | Does not change annotation coordinates |
| Double-click the template preview | Restores fit-to-window | Does not resample |
| Right-click the **Set** button | Selects the full frame range of the ID | Distinct from right-clicking the image to Finish |
