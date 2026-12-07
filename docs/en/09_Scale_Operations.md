# 9 Scale Operations

[Return to the main index](00_Annotation_Reviewer_User_Manual.md)

## 9.1 Purpose and Measurement Prerequisites

Scale establishes a metric relationship between image pixels and real-world centimeters. A plane viewed approximately head-on can use a uniform px/cm value; oblique views, perspective variation, or spatially varying scale require multiple length segments and, where applicable, real-world angle constraints.

Origin defines the coordinate origin. Hive follows Origin by default and can be placed independently. Scale supplies the metric. Camera registers frames to a common background reference.

Calibration objects should lie in the same, or approximately the same, measurement plane as the target motion. Planar calibration cannot eliminate parallax when a target leaves the plane. Without known real-world lengths, drawn lines provide geometric directions only, not centimeter units.

## 9.2 Interface and States

Open **Edit → Scale** to see the calibration bars. The controls shown below are available after you click **Edit**.

![Windows Scale controls and full-canvas grid from the 15 cm + 5 cm example](../images/geometry-grid-en.png)

| Control | Behavior |
| --- | --- |
| Scale (px/cm) | Displays a summary outside editing mode: a single value for uniform scale or a range for variable scale |
| Edit / Apply | Starts a calibration transaction; clicking Apply again commits all changes as one History operation |
| Add bar | Adds a calibration bar within the transaction, without a default real-world length |
| Pin bar | Record the selected ruler as observed on the current picture. Use this when the visible ruler and the saved ruler differ in placement. |
| Exclude/restore | Temporarily remove a selected ruler and its linked angle constraints from the fit. The original evidence remains editable. |
| Model list | Use Auto to compare supported models, or request Uniform, Ruler 1D, Ruler-based 2D, Affine, Homography or Local field. |
| Ruler / 2D fit / Local field | Open the corresponding live review. The panel stays open while you edit evidence and compare models. |
| Revision | Compare the active geometry with alternatives using the saved observations. |
| Condition | Shows numerical conditioning; hover for fit and cross-validation diagnostics and each bar’s placement frame |
| Scale metric | Shows the active model, including the historical model when applicable |
| Next / Details | Next identifies the missing evidence. Details shows the input counts, absolute length and affine and homography constraint ranks. |

Results shown during editing are previews; Apply places them in the working data, and Save as writes them to disk. ESC cancels an uncommitted calibration transaction. Cancellation does not delete calibration saved before editing began.

## 9.3 Entering a Uniform Scale

1. Confirm that perspective differences across the measurement region are negligible.
2. Click Edit and enter a positive px/cm value in the Scale field.
3. Click Apply.
4. Enable Axis/Metric grid to check known distances, then save.

For example, if a known 5 cm length occupies 150 px in the image, the scale is 30 px/cm; a 60 px displacement corresponds to 2 cm. The input is px/cm, not cm/px. Entering a single value selects a uniform scale representation. Replacing existing variable calibration with an average value does not preserve its local corrections.

## 9.4 Editing Calibration Bars and Lengths

### 9.4.1 Creating and Positioning a Bar

1. Click Edit, then Add bar.
2. A new bar appears in the image without a real-world length.
3. Click an endpoint to select it, then specify its correct position; follow the canvas interaction prompts to move it onto a ruler or known marker.
4. Position the other endpoint in the same way. Zooming in helps with precise point placement.
5. Right-click a segment to add an intermediate point representing measurable subdivisions.

For example, create a bar at frame 17 and move only its left endpoint at frame 20. Its created_frame stays at 17, and placement_frame and last_edited_frame become 20. The left and right source_observation_frame values are 20 and 17. Each point retains its own PTS or labeled FPS-derived time and is registered to the saved ruler reference. Legacy bars without this evidence retain their saved coordinates.

Calibration bars use straight-line geometry. Intermediate points subdivide a line; do not treat a curved object contour as a single straight ruler. After moving endpoints, check that intermediate points and segments still correspond to the real markers.

### 9.4.2 Entering Lengths

Left-click a segment to open the on-canvas length field, enter its actual length in centimeters, and confirm with `√` or `Enter`. Only confirmed lengths participate in the metric solution.

When adding subsequent segments, the input field may suggest a length based on the current calibration. This is an estimate from the existing model, not new independent measurement evidence; verify it against the actual known length before confirming. Leaving the field blank and confirming removes the segment's length constraint while retaining its geometry.

### 9.4.3 Intermediate Points and Deletion

Right-click a segment to add a point; right-click a point to select it, then perform the corresponding deletion interaction again on the selected point to delete it. Check adjacent segment length definitions after deletion; do not assume that an existing length still refers to the same endpoints. When deleting or rebuilding a line, check which angle constraints become invalid.

## 9.5 Real-World Angle Constraints

Hold Ctrl and select two lines to open angle editing. The on-canvas display shows the image angle and a `Real` input; branch buttons select the corresponding angle orientation. Enter a real planar angle greater than 0 and less than 180 degrees, then confirm; leave the field blank to clear the angle constraint for this pair of lines.

**An image angle is not the real-world angle.** An obliquely viewed right angle may appear acute or obtuse; conversely, two approximately perpendicular image lines do not establish real-world perpendicularity. Enter 90° only when the actual geometry is known.

**Example: a rectangular calibration board.** If two sides are known to be perpendicular, represent each side as a line, record the actual side lengths, and add 90°. For two arbitrary wall scratches with an unknown real angle, leave the angle unconstrained.

## 9.6 Calibration models and evidence

### 9.6.1 Uniform

Enter a global px/cm value only when the measurement plane has a constant isotropic scale. That entry declares the assumption. With a single measured segment, **Apply** opens a preview of **Uniform**. Read the equal-scale assumption in the panel. Select **Ruler 1D** in the same list for along-line analysis, or close the panel to keep editing.

### 9.6.2 Ruler 1D and Ruler-based 2D

For a tilted ruler, enter each known interval. **Auto** fits a straight or projective longitudinal scale for three or more ticks. **Ruler 1D** also accepts two ticks. The result is valid along the observed interval within the click tolerance. To measure across the ruler, select **Ruler-based 2D** in the model list, then **Ruler** and supply the transverse direction, px/cm at a reference point, justification and measurement rectangle. Ruler-based 2D depends on this extra evidence. Keep the 1D result if the assumption is unjustified.

### 9.6.3 Local field

Select **Local field** explicitly for a spatially varying approximation. The **Local field** button opens its measurement rectangle. A fixed integration anchor keeps pairwise distances independent of Origin. Fold checks and inverse residuals limit the usable region. Evaluate distances on independent controls before interpreting area or angle.

### 9.6.4 Affine: Two-Dimensional Affine Metric

Sufficient independent length and angle constraints determine directional differences in the two-dimensional metric. An affine metric has 3 independent components; a constraint rank of 3 indicates that this information is sufficient. Multiple lengths in the same direction often provide similar, redundant information rather than automatically satisfying three independent constraints.

### 9.6.5 Homography: Two-Dimensional Planar Projective Metric

With sufficient information at different positions and orientations, a planar projective metric can be fitted to address position-dependent perspective variation. Metric determination uses 5 independent constraint directions; concentrated, nearly parallel, or excessively concurrent inputs may be poorly conditioned even when their number is sufficient.

Model selection favors the simpler model sufficient to explain the data. Constraint rank, numerical conditioning, and fit results jointly affect selection; L, T, cross, and rectangular line arrangements are not model types.

## 9.7 Rank, Condition, and Diagnostics

| Indicator | Correct interpretation |
| --- | --- |
| Abs | Whether an absolute length reference in centimeters is available |
| Affine r/3 | Independent constraint rank for the affine metric, not a line count |
| Homography r/5 | Independent constraint rank for the projective metric |
| Condition | Stability of the current constraint geometry; hover to see each bar’s actual placement frame |
| Fit RMS / Max residual | Fitting error for entered lengths or angles |
| CV length error | Held-out length validation when calculable; may be N/A without redundancy |

When the minimum constraints are fitted exactly, an RMS of zero does not imply error-free measurement. Add independent measured segments with good spatial coverage and different orientations to check extrapolation and errors. Do not repeatedly enter model-estimated suggested lengths to create apparent redundant validation.

Need prompts help select the next useful input, but cannot determine whether a real-world length or angle is actually known.

## 9.8 Single Values, Ranges, and Complete Output

`scale_px_per_cm` always provides a representative scale summary for quick reference. When a variable model displays `[min,max]`, this indicates local scale variation, not two directly enterable upper and lower bound settings.

The complete `scale_calibration` stores the calibration type, line points, known lengths, angle constraints, and corresponding model data for recovery and downstream measurement. The output annotation file retains the full JSON; Boutlist mappings for `scale_px_per_cm` and `scale_calibration` are enabled independently, allowing both the scale summary and complete JSON to be saved. Clear the corresponding column name to disable write-back for that item.

When opening a Boutlist or using Sync from, a simple `scale_px_per_cm` value cannot replace existing complete calibration, even if it differs from the current average summary; it does not prompt model replacement. Only a valid complete `scale_calibration` participates in source comparison for full calibration. A fixed single-value scale can still synchronize a new ratio; small serialization precision differences are treated as equivalent, retaining the annotation's original precision.

For variable calibration, dividing all pixel distances by the summary scale in subsequent analysis loses local and directional corrections. Confirm that the analysis program reads the complete model. The Scale tab only establishes and saves calibration; it cannot ensure that external analysis scripts use it automatically.

## 9.9 Full-canvas grid and historical revisions

In **Display → Metric grid**, enable **Grid** and select **Entire canvas** to extend the continuous 2D grid across the visible canvas, including black margins in stabilized video. Select **Measurement area** to see the region declared for analysis or **Observation area** to see the coverage of the calibration controls. A single ruler has a line of evidence, so the observation area may have no 2D grid. A local field stops at its validated mathematical boundary. Projective lines stop at invalid branches.

Grid spacing is in centimeters and may vary across the picture in pixels. Switching coverage or zooming leaves coordinates and quality flags unchanged. Extrapolated coordinates carry their own status. **Origin** defines the only axis and grid origin. An independent **Hive** leaves both anchored to Origin.

Opening a historical project checks the saved model. If the old scale is algebraically equivalent, the revised copy keeps the old ratio, domain and Camera. A change in perspective or in Camera opens **Geometry revision** for comparison. The original picture, ruler data and coordinates remain active while the panel is open. **Revert preview** returns to the active geometry and keeps the panel open. **Keep original** records the decision for this source. Open **Revision** any time to reconsider.

![Native Windows review panel with the transverse assumption and rectangle fields](../images/geometry-review-en.png)

Use the main timeline and zoom controls during review. The gold outline marks the proposed measurement rectangle. The **Set measurement area** list offers the current view, all video coverage, the expanded canvas and a rectangle you can draw on the picture. Numerical bounds are left, top, right and bottom in Scale reference pixels. Drawing projects the view back to Scale and uses the enclosing rectangle there. Choose the scientifically supported range. The **Entire canvas** display option already extends the grid beyond this rectangle wherever the mapping is continuous.

**Apply selection** commits a usable preview as one History operation. If your coordinates change, use **Save as** for a new SQLite. Reload the copy and check the model and revision history. Keep the source file for reproducing the previous results. **Revision → Original geometry** previews the saved original after a migration. **History** can also undo or redo the current session's change.

The scale HUD stays in its configured screen corner. Its line length and number adapt to the visible, measurable part of the image during zoom, pan and crop. With variable scale, treat the HUD as a local guide. Use an on-image segment or a registered measurement for a specific target location. Source-frame Camera fallback can hide the registered scale overlays.

## 9.10 Camera and Fixed canvas

Camera uses background anchors to map positions between frames. Fixed canvas places the transformed images on a common canvas so that the background stays stable. Scale then converts image distances to centimeters. Calibration bars, the coordinate origin, and target annotations therefore need to use the same Camera transformation.

On the normal image, bars, the origin, and the metric matrix follow the corresponding background. In Fixed canvas they remain fixed relative to the stabilized background. Switching views does not require recalibration or rewrite source coordinates and real lengths. Temporarily disabling Camera retains the calibration. If an older canvas-space calibration lacks the required transformation, restore the correct Camera state before editing it.

For a practical setup, choose fixed background anchors on the calibration plane, verify compensation, and then place bars and enter known lengths. Anchors can also be added after placing the bars. Check the beginning, middle, and end of the clip: each bar should stay on the same reference object. Verify scale against a known length not used for fitting; a stable background alone does not establish accurate centimeter measurements.

Bars may be placed at any frame, before or after adding anchors. Moving a bar endpoint or intermediate point and applying updates that bar’s actual placement frame. Browsing frames or applying without changes does not update it. The coordinate reference frame is stored separately, so bars can share a coordinate reference while retaining their individual placement frames.

Whether planar perspective changes can be compensated depends on anchor geometry and the Camera model. Different planes for calibration and targets, changes in target height, occlusion, and registration errors can still bias measurements. Fixing the canvas does not remove those errors. Recheck calibration coverage after substantial changes in viewpoint or zoom.

## 9.11 Typical Examples

### 9.11.1 A two-point ruler

Add a bar and move its endpoints to known marks. If 150 image pixels span 5 cm, enter **5** on the segment. Under **Auto**, click **Apply** to review the proposed 30 px/cm uniform scale. Confirm the equal-scale assumption before applying. If only along-line motion is supported, choose **Ruler 1D**, check the positive direction and apply. Use another known interval to check the result.

### 9.11.2 A three-tick ruler with intervals of 15 cm and 5 cm

1. Open the historical file and choose **Ruler 1D** in the revision panel. In a new file, add a bar, right-click its segment to insert the middle tick, and enter **15** and **5** on the two measured segments. Verify the tick order and positive direction. This result supports along-ruler analysis.
2. To compare a continuous 2D grid, choose **Ruler-based 2D** and **Use first-tick estimate**. It assumes the perpendicular scale equals the longitudinal scale at the first tick. The preview displays the angle from image right (clockwise positive), transverse px/cm, reference point and assumption. Replace the suggestion with measured evidence if available.
3. Use **Set measurement area** to place the gold rectangle around the research region. Recalculate. In the grid display settings choose **Entire canvas** and check from the start, middle and end. The two ruler intervals should still read **15 cm** and **5 cm**, with smoothly changing pixel spacing and straight grid lines within the valid branch.
4. Compare with **Active geometry**. Apply the model whose assumptions your analysis supports, save to a new SQLite, and reload. A straight grid alone establishes no additional physical evidence for the transverse scale.

### 9.11.3 Multiple directions and conflicting fits

Place measured rulers throughout the analysis area. Add known real angles where available. Open **2D fit**. Compare ranks, conditioning, measured and fitted lengths/angles, and held-out validation. An insufficient rank means the model needs independent constraints. A disagreement means plausible models predict different distances within the requested rectangle.

Use **Locate ruler** to jump to a ruler's placement frame. Correct its clicked points, lengths or angles in the main window. Select a ruler and click **Exclude/restore** to check its influence. The preview updates from the same included evidence that **Apply selection** uses. Review alternate tolerances only when you have a defensible estimate of click or length uncertainty. With a diagnostic preview, resolve the evidence or keep the current model. If the question allows a local approximation, explicitly choose **Local field**, choose the measurement rectangle and check its domain before applying.

![Windows 2D fit shows insufficient evidence while keeping Apply selection disabled](../images/geometry-fit-en.png)

### 9.11.4 An Incorrect Segment Length

Edit → click the segment → correct cm → confirm → check the model and other residuals → Apply. If the overall result is unreasonable, cancel the preview or undo it in History rather than overwriting all original inputs with a summary scale.

## 9.12 Acceptance and Saving Procedure

Verify the measurement plane, units, endpoint positions, intermediate segment lengths, and sources of real-world angles. Check that the model matches the available information and that diagnostics show no obvious degeneracy; test with lengths excluded from fitting. After Apply, use Save as, then reload to confirm that original line points, constraints, and the model remain editable. A Boutlist summary alone cannot reconstruct the full calibration.
