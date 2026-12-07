# 10 Camera Operations

[Return to the main index](00_Annotation_Reviewer_User_Manual.md)

## 10.1 Purpose and Coordinates

Camera estimates relative background motion and maps the current image and its annotations to stabilized display coordinates using the same transformation. Fixed canvas enlarges that canvas to accommodate transformed images for continuous inspection of the background and targets.

Object boxes remain stored in source-image pixels for each frame. Canvas display, picking, and editing are mapped back to those coordinates before writing data. Filled regions outside the source image contain no additional video content; their screen coordinates are not source-image coordinates.

Hive/Axis and Scale record their placement frames and follow the corresponding background through the Camera transformation: they move with the background in normal view and stay fixed relative to it in the expanded canvas. See [9.9 Coordinate Origin and 9.10 Camera Motion](09_Scale_Operations.md#99-metric-grid-and-coordinate-origin) for setup and checks.

## 10.2 Manual Anchor Procedure

1. Select clear, persistently visible features on a stationary background; avoid honeybees, hornets, reflections, and moving objects.
2. Select the number of anchors and the active Anchor, use Add to create a keyframe at the reference frame, and position the corresponding background point.
3. Move to a frame where the background has shifted and set the new position of the same physical feature.
4. Enable Enable and inspect the HUD, Anchor markers, and table; play through the intervals between keyframes.
5. Use Lock to protect anchors when needed; Delete removes the selected keyframe, and Clear removes all keyframes. Check and confirm before proceeding.

A single valid anchor primarily constrains translation; more independent, well-distributed anchors can constrain richer transformations. Clustered, nearly collinear, or incorrectly tracked anchors make rotation/scale estimation unreliable. The HUD shows states before, between, and after keyframes; check that interpolation and boundary continuation match actual conditions.

Estimate uses the existing facilities to estimate motion. Verify its results against fixed background features; a target appearing stationary after compensation does not necessarily establish camera stabilization, as a moving object may have been selected as an anchor.

## 10.3 Automatic Camera Anchor Tracking

### 10.3.1 Purpose and Prerequisites

Camera Anchor tracking writes template recognition positions to the observation sequence of the selected Camera anchor for use by the existing camera motion model, image stabilization, and Fixed canvas. It does not generate an object Track ID or alter other individuals' annotations.

For camera motion estimation, choose a reliable feature on a stationary background as the template. Selecting a moving target introduces a target-following component into stabilization, so the compensation can no longer be interpreted as camera motion alone.

### 10.3.2 Operating Procedure

1. Select `Enable` on the Camera panel to enable Camera compensation.
2. Select the Anchor slot to track and check its position in the current frame.
3. Click `Track` to enter Tracking → Track Motion; the shared area displays `Target: Anchor N`.
4. In the template selection state that opens, click a background feature, or resample using Add Template / Alt + Shift + left-click.
5. If the existing Anchor position differs from the template center, inspect the automatically retained offset; correct it with Mark offset if necessary.
6. Adjust the template region, search region, threshold, and direction, then click Run Auto.
7. Inspect the original background feature, anchor position, and stabilized image together.
8. For manual correction, click `Correct` at the top, then click the correct Anchor position; use Resume to continue afterward.
9. Finish commits one Camera History change; Cancel restores the Camera state from before this session began.
10. Save anchor data according to the Camera saving procedure.

### 10.3.3 Differences from Object Tracking

- Track one named anchor at a time. Observations from multiple anchors can contribute to the same compensation fit.
- Identity is displayed as Anchor N; Class and Assist are not used as object detection parameters, and Assist is disabled.
- Some Camera slot management controls are locked during an active session to prevent changes to the target slot structure.
- Alt + left-click does not write object annotations; use Correct, or finish the Camera session before using object Tracking.
- Switch to Camera to inspect and use native anchor interactions; changes to the current anchor are handled by the same Camera session.
- Ctrl + Z/Y, Delete for the current point, and range deletion use session-local undo; deletion affects only observations for the corresponding frames in that slot.
- Finish/Cancel use Camera History and state recovery, preserving other slots and unmodified frames.
- Template matching still operates on the original video, preventing stabilized images from being reused as independent original observations.

Camera observations are recorded as integer source-image pixels when merged into the existing anchor structure; object Tracking x/y values can retain floating-point precision. The two use different storage systems.

Camera compensation and Scale metric calibration are separate steps. Anchor tracking supplies observations for inter-frame registration; background templates do not automatically determine centimeter scale or real planar geometry.


## 10.4 Saving and Modification Boundaries

Camera keyframes and toggles are session metadata. Disabling Enable retains anchor data for later reuse rather than clearing it. Finish in an automatic Anchor session creates one Camera history operation; Cancel restores the pre-session state. Saving CSV retains supported Camera metadata and motion information; after reloading, verify compensation direction and the reference image.

## 10.5 Camera Parameters and Anchor Table

| Control | Meaning |
| --- | --- |
| Enable | Applies camera compensation; disabling it does not clear existing keyframes |
| Anchor | Checked shows anchor points and timeline `+` marks on all pages. Half checked (default) shows points on all pages and `+` only in Camera. Unchecked hides the points and keeps `+` in Camera. Image points require Enable. |
| HUD / HUD scale | Enables camera information and adjusts its text size; uses the same toggle as Display → HUD → Camera |
| Threshold | Source-pixel threshold for HUD movement, Estimate keyframe sampling, and robust fitting. Click to confirm cleanup of redundant low-movement anchor samples. Default is 1 px. |
| Number of anchors | Enables the first specified number of anchors. The other anchors and observations are retained and dimmed. |
| Set anchor | Selects an anchor by name. Deleting an anchor leaves the other names intact. |
| Lock | Locks the corresponding anchor interaction state to prevent accidental changes |
| Add / Delete / Clear | Adds a keyframe at the current frame, deletes the table selection, or clears all motion records. |
| Estimate | Estimates camera displacement from video image changes; results still require inspection |
| Track | Tracks the current background anchor using a template, with a preview before committing |

The column header reads Key n (frame number) [observation count]. Clicking a cell or column header navigates to that frame and centers the column horizontally. Double-click a column header to change its frame number. The scroll wheel moves horizontally. Hold Alt to scroll vertically. Columns share a common width.

Click an anchor name on the left to select the entire row. Delete removes all observations of that anchor. Select a column to delete a keyframe, or an individual anchor cell to remove the point from that keyframe.

Anchors can have different observed ranges. Each is interpolated within its own first and last observations. A blank keyframe cell means no observation of that anchor was recorded at that keyframe. Cleaning small movements retains each anchor's endpoints.

## 10.6 Models and Anchor Layout

Choose the compensation mode independently of the number of anchors. Three suitable points can all contribute to a Translation, Similarity, or Affine fit.

| Mode | Minimum points | Effect |
| --- | --- | --- |
| Translation | 1 | Shifts the whole image using the mean displacement of the usable anchors. |
| Similarity | 2 | Fits translation, rotation, and uniform scaling while preserving angles and aspect ratio. Use separated points. |
| Affine | 3 | Also allows shear and unequal scaling along the axes while keeping parallel lines parallel. Use non-collinear points. |
| Perspective | 4 | Fits a planar homography and can compensate for keystone distortion as the viewpoint changes. Use well-distributed points on the same plane and avoid three collinear points in a four-point fit. |


Use fixed, well-spaced features in the same plane. Models with more degrees of freedom depend on more accurate and well-distributed observations. Inspect different parts of the frame when the video contains changes in depth, rolling shutter, or a moving background.

## 10.7 Fixed video and Fixed canvas

Choose a mode in Display → Camera canvas.

- **Fixed video** keeps the video in place in the viewer. Axes and grid follow the background and can extend into the visible area outside the picture.
- **Fixed canvas** transforms each frame onto an expanded canvas that accommodates camera displacement. The background, axes, and grid stay fixed, with background fill outside the original picture.

Both modes store object annotations in their original frame coordinates and use the same mapping for display and point selection. When using mpv_gl, switching to Fixed canvas prompts you to switch to cpu_frames so the video frames can be transformed onto the stable canvas.

The expanded canvas may have different dimensions from the original video. Check resolution and visible boundaries before export; black borders are not space actually captured by the camera. Zooming/panning the view changes only observation, whereas dragging anchors changes camera registration.

## 10.8 Differences Between Estimate and Track

Estimate rapidly generates candidate camera records from overall image displacement cues and can be affected by large foreground motion; Track follows specified background templates frame by frame and supports manual takeover at failures. Both require checking that fixed background features are stable; a straighter target trajectory is not an acceptance criterion.

## 10.9 Complete Example: Slight Handheld Camera Movement

1. Choose a clear fixed marker in the target motion plane and set the first anchor reference position.
2. First test whether translation compensation with one anchor is sufficient; add distributed anchors if rotation/scaling is actually present.
3. Run Track for the current slot, set appropriate template and search regions, and click Run Auto.
4. Pause and correct manually at occlusions or errors, then confirm before continuing.
5. After Finish, enable compensation and compare fixed background positions at the start, middle, and end.
6. Enable Fixed canvas if greater displacement must be accommodated.
7. After stabilization, check the coordinate space and applicable range of Scale calibration.
8. Save and reload to check Camera records, compensation direction, and canvas boundaries.

## 10.10 Acceptance and Limitations

At minimum, check background stability, agreement between target boxes and images, trajectory point selection positions, first and last keyframes, a short exported clip, and the Scale display. Camera adjusts coordinate registration only; it does not correct object identity errors or restore missing video images.


## 10.11 Reviewed models, time and recovery

New Camera revisions preserve fractional pixels. Auto always reviews the allowed model families. The selector sets a complexity ceiling. **Review**, on the status row, opens **Camera review settings** for the measurement rectangle, click uncertainty and allowable ROI disagreement. Use widely separated, stationary anchors. Verify a proposed rotation or perspective change on independent points. Keep common observations when replacing anchors.

At 30° of pure rotation the midpoint is 15° for equal time steps. VFR interpolation uses presentation time (PTS). When timing is unavailable, check the recorded time source. A ruler created at frame 500 and edited at 520 retains a separate observation time for each tick. Camera keys and the common reference frame serve different roles.

Inspect `observed`, `reestimated` and `interpolated` frames separately. Recovery of one or two failed intermediate frames requires compatible support within 150 ms. A stable endpoint may support one `bounded_hold` frame. On `source_fallback` inspect the original picture, add anchors and restart continuous measurements after registration resumes. Historical revisions keep their saved policy until revised.

### 10.11.1 Check supported motion during sparse tracking

For a lightly moving camera, start with fixed features at opposite sides of the measurement plane. Add independent, well-separated anchors where rotation or shape change is visible. Read the fitted model on the Camera status row. **Review** changes the bounds and uncertainty used in Auto. A more complex model needs a meaningful improvement on independent anchors. Frames with a single anchor support translation and leave other motion underconstrained. The model can still recover rotation supported at other keys.

Check a stationary feature excluded from fitting. Step through the frames in **Display → Camera canvas**, switching between **Fixed video** and **Fixed canvas**. The latter can expand the drawable area and require a renderer change. On a source fallback frame, the image and detections remain in source pixels. Other frames keep their own registration. The scientific projection within the measurement region can remain valid even when the whole picture exceeds the canvas pixel budget. Read both exported camera_frame_status and metric_status.

Camera records a stable common geometry reference. Changing it is a geometry revision. Review the Scale binding and compare ruler observations and markers before saving a new revision. Recovered poses use elapsed presentation time, and each placed point retains its own observation frame and timestamp.
