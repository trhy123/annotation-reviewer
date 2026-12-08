# 10 Camera Motion Compensation Operations

[Back to the manual index](00_Annotation_Reviewer_User_Manual.md)

## 10.1 Purpose, preparation and workflow

Camera registers fixed background locations across source pictures into a common reference space. It compensates translation, rotation, zoom or planar perspective; Scale converts pixels to centimetres ([Chapter 9](09_Scale_Operations.md)). A stationary camera may leave Camera disabled. Strong parallax, moving background objects or multiple depths cannot be fully compensated by one planar transform.

Workflow: verify video/annotation identity → enable Camera → choose static features → enter/track keyframes → automatic model review → check reference frame and ROI → choose canvas mode → inspect invalid frames → review Scale and Origin → save. Video timing/export options are in [Chapter 1](01_Basic_Operations.md#16-exporting-annotated-video).

## 10.2 Panel and manual keyframes

### 10.2.1 Controls

Open **Camera** on the command tab bar.

| Control | Actual purpose |
|---|---|
| Enable | Enable compensation; when off, Camera registration is not used |
| Anchor | Tri-state display of anchors/markers, not evidence |
| HUD / HUD scale | Camera status display and size |
| Set anchor | Select a slot; blank deselects |
| Lock | Lock canvas anchor editing and clear selection; selecting a slot unlocks; not a permanent per-anchor freeze |
| Add | Add current keyframe, possibly initialized from existing interpolated positions |
| Delete | Act on selected observation, column, anchor row or delta |
| Clear | Clear all Camera motion evidence |
| Number of anchors | 1–8 slots for physical features |
| Model | Auto or maximum allowed model complexity |
| Track | Enter template tracking for the selected anchor |
| Estimate | Prefill motion keys from adjacent-image displacement |
| Threshold | Pixel displacement threshold; click label to prune redundant low-motion samples |
| Review | Review region, uncertainty, disagreement and reference keyframe |

### 10.2.2 Establish a reference keyframe

1. Enable Camera, leave Model on Auto and select the anchor count. For pure translation one reliable feature can suffice; use more for validation when possible.
2. Seek to a clear frame showing the experimental background. Choose slot 1 in Set anchor and click a static feature such as a corner or tick intersection. Drag the selected point or use arrow keys to adjust. Avoid insects, moving objects, shadows and reflections.
3. Select slots 2, 3, etc. and place distinct static features across the research area. The table records the keyframe. New projects choose an initial reliable reference; adding earlier anchors should not silently replace the fixed reference.
4. Add can create a keyframe with interpolated initial values. Inspect and adjust these in the actual image before treating them as observed points; do not manufacture many apparently independent validation samples with Add.

### 10.2.3 More keys and connected observations

1. Seek to another frame and click the **same physical feature** in the same slot. Repeat for other visible slots; you may complete a track by slot or by keyframe.
2. Leave an occluded observation empty rather than substituting a similar feature. A newly visible feature must connect to the common reference via overlapping observations. Disconnected evidence cannot reliably establish a common coordinate system.
3. Use sparse keys for smooth motion where verified, denser observations near fast turns, zoom, shake or occlusion. Check intermediate frames. Ordinary interpolation between valid keys differs from recovery of isolated bad frames.

### 10.2.4 Table edits and deletion

Each column is a keyframe; each anchor has a position row and a displacement row relative to the preceding keyframe. Click a cell or column header to seek. Double-click a column header to change its frame number only if the observation really belongs to that frame. Double-click a position/delta cell to enter `x, y` in pixels. V2 is subpixel; historical V1 retains integer semantics.

| Selection before Delete | Effect |
|---|---|
| Position cell | Clear that anchor observation at that keyframe |
| Entire keyframe column | Delete that keyframe |
| Anchor position row header | Remove the slot across keys |
| Delta cells only | Reset selected displacement to zero, changing recorded positions rather than clearing observations |

Clear removes all motion evidence. Use History Undo/Redo for committed mistakes and keep historical files. Lock prevents accidental canvas editing, not every table/estimate/deletion action.

## 10.3 Automatic support: Track and Estimate

### 10.3.1 Track an individual background feature

1. Enable Camera, open video, select an existing Anchor in a clear frame and click Track.
2. Tracking opens Track Motion. Select a background template as described in [Chapter 8](08_Tracking_Instructions.md); verify template, search region and Mark offset so that the output point is the same feature.
3. Set direction, search and matching thresholds; use Run Auto or manual correction. Pause on mismatches, correct/reselect the template and Resume. Do not follow a moving insect with a background anchor.
4. Finish commits Camera tracking; Cancel discards pending tracking. Return to Camera to check keyframes, intermediate frames and coverage. Repeat for other slots.

### 10.3.2 Estimate whole-image translation

Estimate uses adjacent-image correlation to estimate translation and prefill keys according to Threshold. It is not independent tracking of multiple physical points: multiple generated slots do not establish rotation, zoom or perspective. It is suitable as an initial estimate for clear backgrounds and predominantly translational motion. Preserve the earlier data, inspect the estimate and add genuine distributed anchors when complex motion is present.

Threshold affects displacement estimation and redundant observations. Clicking its label requests confirmation before pruning low-motion samples. Preserve useful evidence near motion boundaries.

## 10.4 Model selection, automatic review and manual checks

| Model cap | Motion allowed | Theoretical minimum (prefer redundant observations) |
|---|---|---|
| Translation | Translation | 1 |
| Similarity | Translation, rotation, uniform zoom | 2 distinct points |
| Affine | Also shear and unequal axial scales | 3 noncollinear points |
| Perspective | Planar projective motion | 4 suitably distributed points |
| Auto | Compare candidates | Evidence-dependent |

The model combo specifies a maximum complexity, not a forced per-frame model. Simpler models remain eligible. Minimal point count is not validation; clustered, collinear, mismatched or unvalidated evidence can be unreliable. New projects use subpixel V2 with automatic review. Historical active revisions may retain V1; review an upgrade instead of overwriting saved results.

Review checks spatial distribution, fit/held-out error, observation uncertainty, ROI prediction disagreement, projection validity and continuity. Complexity requires meaningful improvement beyond noise. Many one-point keys must not negate reliable rotation observed at better-supported keys. Inspect the resolved model and status; hover Review for current-frame candidate details. Not every ambiguity necessarily opens a modal prompt; investigate Unresolved or background drift proactively.

### 10.4.1 Review settings

Click Review to open **Camera review settings**. Keep defaults unless the issue concerns coverage, uncertainty or the reference frame:

- Measurement rectangle left, top, right, bottom: actual research region in reference pixels; include relevant targets and fixed calibration references.
- Click uncertainty (px): anchor localization uncertainty; default 1 px.
- ROI disagreement (px): allowed candidate prediction disagreement inside the ROI; default 2 px.
- Geometry reference keyframe: common reference; select a key with reliable saved anchors.

Confirming settings recalculates geometry and records a revision. This is not a switch to disable automatic review. A reference-frame change requires review of original Scale and Marker observations; never transform registered observations again as if raw.

### 10.4.2 Ambiguity or outliers

Seek to the problem frame and adjacent keys. Verify the same physical features, correct mismatches, add spatial coverage or choose a research ROI justified by the experiment. Do not remove true camera motion as an outlier. Increase uncertainty only if localization evidence warrants it. If supported candidates disagree materially, keep a reliable saved revision or mark the frame unregistered rather than inventing a pose.

## 10.5 Display: Fixed video versus Fixed canvas

In Display → Camera canvas select one of the mutually exclusive modes:

- Fixed video: original video remains fixed in the viewer; Axis, Grid and fixed references follow camera motion. Useful for the original view.
- Fixed canvas: common expanded canvas stabilizes the experimental background; video moves within it. Useful for arena-relative motion.

The choice changes display, not metric coordinates, raw observations or physical scale. Grid coverage and measurement region are separate Scale settings. Zoom/crop affect the visible area and HUD sampling. At the beginning, middle and end check that the same background feature agrees with the ruler, grid and references; annotations must still follow their actual subjects.

## 10.6 Time, registration failure and recovery

Placement frame records the edit; Observation frame is each point's source picture; Camera keyframe holds anchor observations; Geometry reference frame defines the common space; PTS is presentation time. Example: ruler placed in frame 500, reference frame 100. Preserve the source pixels and PTS in frame 500 and register to the common reference. Re-register from originals after Camera edits. Use PTS for VFR, otherwise reliable FPS with its source recorded.

Ordinary interpolation between valid keys is distinct from recovery of bad frames. Re-estimate when supported, then recover a short internal invalid gap (initial limit two missing frames plus a real-time bound). Very short endpoints may use validated `bounded_hold`. If recovery fails, only affected frames use `source_fallback` or `unregistered`; later valid frames continue. Preserve statuses such as `observed`, `reestimated`, `interpolated_short_gap`. Unregistered frames retain raw pixels, not fabricated cm; continuous metrics cannot silently bridge the gap. Local field cannot fix a Camera registration failure.

An invalid expanded canvas is different from an invalid frame transform: canvas budget, bounds or display limitations may fail even for an individually valid pose. A singular matrix, projective horizon or disconnected reference can invalidate a frame. Prefer safe canvas/crop or frame-local source fallback and hide reference overlays that cannot be converted safely. Check status and export metadata. Investigate long invalid spans before changing tolerances; display fallback does not establish valid registration.

## 10.7 Save, historical revisions and final checks

1. Direct anchor, table and settings edits enter the working data and History; Track requires Finish. Save writes the file. For old geometry use Scale → Update/Geometry revision to inspect a candidate (Reviewed Camera if offered); use Save as to preserve the original.
2. Check beginning, middle and end, especially occlusion and rapid changes. Verify anchor identity, fixed reference and registration of Scale/Origin.
3. In both canvas modes check boxes, trails, Grid, Axis and HUD. Do not use unregistered frames as cm observations. Test a short export before full video. See [Chapter 1 video export](01_Basic_Operations.md#16-exporting-annotated-video) for Video timing, Speed, FPS, Sound, scan mode and audio; see [Chapter 16](16_Output_Data_Analysis_Guide.md) for coordinates and timing in analysis.
