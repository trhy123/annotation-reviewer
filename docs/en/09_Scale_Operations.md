# 9 Scale Calibration and Grid Operations

[Back to the manual index](00_Annotation_Reviewer_User_Manual.md)

This chapter explains how to enter ruler evidence, choose a calibration model, preview a candidate, diagnose a failed fit, configure the metric grid, and update a legacy calibration. The recommended workflow is: **enter ruler evidence → verify every segment length → choose or accept a model recommendation → preview on the main canvas → resolve diagnostics → apply → save the project**.

Keep three concepts separate: the calibration model, the measurement rectangle, and the grid display coverage. Do not enlarge the measurement rectangle merely to make the grid cover the screen. A model does not have to be Homography to be useful.

## 9.1 Choose a calibration method

| Evidence entered by the user | Recommended model | Coordinates provided |
|---|---|---|
| A global px/cm value explicitly declared to apply across the region | Uniform | 2-D centimetres under an isotropic-scale assumption |
| One ruler with two endpoints and one known length | Auto usually proposes Uniform; Ruler 1D is also available | Uniform provides 2-D coordinates; Ruler 1D provides only along-ruler coordinates |
| One ruler with at least three ticks and a known length for every interval | Auto fits first: Uniform if consistent with constant scale, Ruler-based 2D if a gradient is needed | 2-D coordinates with a stated isotropy or first-tick cross-axis assumption |
| Multiple parallel rulers with complete intervals | Auto fits a reference ruler and checks the other rulers against it | 2-D with the stated first-tick assumption when the lengths are compatible |
| Multiple rulers in different directions or independent angle constraints | Auto compares Uniform, Affine and Homography | The simplest 2-D model that satisfies the evidence and tolerances |
| A user explicitly requests a local scale field | Local field | Exploratory 2-D coordinates inside the field's valid domain |

Ruler 1D is a valid one-dimensional measurement, not a failed calibration. Ruler-based 2D adds a cross-axis assumption to a one-dimensional ruler. Local field is an explicitly selected model, not an automatic fallback when a plane fit fails.

## 9.2 Create a ruler

1. Open the video and seek to a frame where the ruler is clear, fixed in the scene, and unobstructed. Prefer a frame with a reliable Camera reference connection. The application records both the placement frame and each point's original observation frame.
2. Open **Edit → Scale** and click **Edit**. This starts a pending calibration-edit transaction; changes are not committed until applied.
3. For a known uniform scale, type the number in px/cm and click **Apply**. To calibrate against visible ticks, click **Add bar** to create a segment, then enter the interval lengths.
4. Drag the endpoints onto the first and last ticks. Right-click the line at each intermediate tick to insert a point. Click the selected point again to deselect it before entering lengths.
5. Left-click each segment. A small length editor appears beside it. Enter the real length of that interval in centimetres and press Enter or confirm. Every adjacent pair needs its own known length. Do not repeat the total ruler length for every segment.
For example, if a three-point ruler has adjacent interval lengths of 15 cm and 5 cm, enter 15 for the first interval and 5 for the second. The application fits the scale variation along those two intervals; it does not treat the whole ruler as one uniform 20 cm segment.
6. Zoom in and check that endpoints and intermediate points lie at the tick centres. Click a point to select it and drag it to adjust. Right-click a selected point to delete it. When deleting a middle point, the application combines the adjacent lengths only if both were known; otherwise the merged interval must be entered again.
7. A gradient ruler needs at least three points and two known intervals to estimate non-uniform scale along the ruler. With only two points, the evidence defines one interval and cannot establish a gradient.
8. Click **Add bar** again to add another ruler. Independent length and angle observations can support a 2-D fit. For parallel rulers, the longest ruler among those with the most measured ticks supplies the reference. Auto tests the other rulers against the result and identifies an interval that conflicts.

After adding a tick inside an already measured interval, enter the actual lengths of both new intervals. The earlier total alone gives no individual interval lengths.

To create a direction bar, click **Add bar**, place its endpoints, open its segment editor and select **Direction only**. Confirm with the check button. Select the relevant pair of bars and enter their known physical angle. Direction bars can contribute to that angle with the length box left blank. At least one separate measured length is needed for centimetre coordinates.

## 9.3 How Auto chooses a model

**Auto** means that the application chooses among models supported by the entered evidence. It does not mean “always choose the most complex model.”

- For one ruler, Auto checks every adjacent interval and fits the longitudinal observations first. A two-point ruler or a multi-tick ruler consistent with constant scale within the click uncertainty defaults to Uniform; a supported gradient defaults to Ruler-based 2D. Both default 2-D choices disclose their transverse-scale assumption.
- Missing interval lengths or inconsistent clicks leave Auto selected with no candidate. The main canvas keeps the active calibration. Correct the reported interval or point while the review stays open; it then recalculates. A manual transverse measurement or reversed along-ruler direction is not silently discarded.
- Multiple rulers in different directions allow Auto to compare Uniform, Affine and Homography. If Uniform already satisfies the error requirements and a more complex model does not provide a meaningful improvement beyond observation uncertainty, Uniform is preferred.
- If the evidence is insufficient or candidates disagree materially inside the measurement region, the application keeps the active calibration and reports the issue instead of applying an unresolvable model.
- Auto never silently falls back to Local field. Select Local field explicitly when it is intended.

If Auto proposes Ruler-based 2D for a single multi-tick ruler but you only need along-ruler data, choose **Ruler 1D**.

## 9.4 The Ruler-based 2D cross-axis assumption

A single ruler directly measures scale along its own direction. It does not independently measure the perpendicular scale. To make a single gradient ruler usable for 2-D coordinates and a full-plane grid, the application provides a clear default assumption: **at the first tick, the perpendicular scale equals the local along-ruler scale**.

To use the default:

1. Open **Ruler setup** and select **Ruler-based 2D**.
2. Keep **Equal cross scale at first tick** checked. The application fills the perpendicular direction, first-tick reference position and transverse px/cm automatically.
3. The diagnostics show the angle, transverse scale, reference point and assumption. Keeping the box checked accepts this assumption; it is not an independent transverse measurement.
4. If you have an independently measured transverse scale, uncheck the option and enter the measured angle, px/cm, reference point and evidence description.
5. Click **Recalculate**, inspect the candidate on the main canvas, and click **Apply selection** when satisfied.

The default assumption can be used for normal analysis, but the result retains the `conditional_plane` quality label. It is not a Homography and must not be described as an independently measured full-plane calibration.

## 9.5 Ruler errors and locating the problem

Ruler 1D and Ruler-based 2D both require a valid one-dimensional ruler fit first. A 2-D model cannot bypass an invalid ruler.

When diagnostics report excessive ruler residuals:

1. Read the ruler ID, point index, along-line residual, off-line residual and the 3-sigma limit.
2. Choose the point from the **Locate ruler/point** list. The application seeks to that point's observation frame and selects the point.
3. Check whether the point is centred on the physical tick, whether an adjacent interval length is wrong, whether the point was assigned to the wrong tick, and whether the points lie on the same ruler line.
4. Drag the point or correct the corresponding interval length. The application recalculates automatically; you can also click **Recalculate**.
5. Change Click uncertainty only if the actual manual placement uncertainty is genuinely larger. Do not loosen the tolerance merely to make a fit pass.

If the longitudinal fit fails, the transverse default may still be shown as a provisional estimate, but it cannot turn an invalid ruler into an applicable candidate. Correct the longitudinal observations first.

## 9.6 2-D model comparison and preview location

**2D compare** compares Uniform, Affine and Homography when rulers provide constraints in multiple directions. With one ruler, Auto uses the single-ruler workflow. You can also open that workflow with **Ruler setup**.

1. Click **2D compare** and choose Auto, Uniform, Affine or Homography at the top of the review window.
2. The application calculates candidates automatically. Changing the model, tolerances or measurement area triggers a new calculation; **Recalculate** is also available.
3. **A valid candidate is previewed on the main canvas, not inside the review window.** The Grid, Axis and ruler on the main canvas temporarily use the candidate.
4. The active and previewed models are always shown. Expand **Show advanced settings and diagnostics** to see individual length/angle residuals, rank, condition, held-out validation and model disagreement.
5. If no usable candidate exists, the main canvas continues to show the active model. Diagnostics explain why, and **Apply selection** remains disabled.
6. Click **Revert preview** to restore the active model. Only **Apply selection** commits a new geometry revision; previewing does not modify saved data.

If candidates disagree materially inside the ROI, do not force Homography merely because its training residual is smaller. Check the ruler points, entered lengths, angle constraints and measurement region, then decide whether more evidence is needed.

## 9.7 Measurement area and Grid coverage

Keep these three regions separate:

- **Measurement rectangle**: the region declared for the Scale model. It affects measurement support and analysis status.
- **Observation area**: the region covered by actual ruler points and constraints. It describes where direct calibration evidence exists.
- **Grid coverage**: a display-only setting. It controls where grid lines are drawn and does not change the measurement region or turn extrapolated coordinates into measured coordinates.

Expand **Show advanced settings and diagnostics**. In **Set measurement area**, choose manual entry, Current view, Video coverage, Expanded canvas, or Draw area. Numeric bounds are left, top, right and bottom in Scale reference pixels. Choose the range based on the actual research region and model assumptions, not just to make the grid fill the screen.

In **Display → Metric grid**:

1. Enable **Grid**.
2. Set **Grid coverage**:
   - **Entire canvas** draws across the current canvas, including black margins in a stabilized/expanded view;
   - **Measurement area** draws only inside the declared measurement rectangle;
   - **Observation area** draws only within the area covered by calibration evidence.
3. Set **Size (cm)** to the desired physical spacing, for example 5 cm.
4. Set **Opacity (%)** to around 80. 0% is transparent and 100% is opaque; 80 means 80% opacity, not Qt alpha=80. The former shipped default Qt alpha=120 migrates to 80% on first read; other legacy custom values are converted proportionally from 0–255 to 0–100.
5. Solid lines and a width around 1.5 display pixels are the clearest default. Dotted lines can be selected, but combining thin dotted lines with low opacity makes them much harder to see.

Ruler-based 2D can draw a continuous gradient grid throughout its mathematically valid projection branch. Each cell still represents the same physical centimetre spacing, but its pixel spacing can vary along the ruler. A grid drawn outside the observation area means the model can be evaluated there; it does not mean that region was independently measured. Local field stops at its mathematical valid domain. Ruler 1D does not support a 2-D grid.

## 9.8 Local field

Local field is an explicitly selected local-scale model, not an automatic fallback.

1. Click **Local field**.
2. Check ruler lengths, directions, anchors and fit diagnostics.
3. Expand **Show advanced settings and diagnostics** and use **Set measurement area** to choose the valid domain. The minimum x/y corner of the entered pixel bounds sets the integration reference.
4. Recalculate and inspect the Grid on the main canvas for continuity, folds or invalid regions.
5. Where the mapping is mathematically valid, Local field can provide 2-D centimetre coordinates and applicable 2-D metrics. Results retain `exploratory_local_field` or the relevant legacy quality label.
6. Points in folded, singular, non-finite or non-unique inverse regions cannot be used as valid metric coordinates. The quality label alone does not prohibit analysis.

## 9.9 Apply, undo and save

- **Apply selection** commits the candidate from the review window as one geometry History operation.
- **Edit → Apply** commits the current ruler-edit transaction. If a review window is open, use its Apply selection workflow first.
- **Cancel / Keep original** discards the candidate preview and leaves the active calibration unchanged.
- **Undo / Redo** reverses or restores committed ruler, model and reference-evidence changes.
- **Save** writes the project and geometry evidence to SQLite. For important model changes, use **Save as** to preserve the original project.

## 9.10 Updating a historical calibration and Geometry revision

**Update (Geometry revision)** is not the ordinary ruler-edit button. It is enabled when the application finds an older geometry version or evidence that needs review. It reviews the Camera/Scale algorithm version and evidence saved in a historical project and creates a comparable candidate revision.

1. Open the historical SQLite file. When manual review is needed, the non-modal **Geometry revision** window usually opens automatically. If you previously kept the old version, use **Update** in the Scale panel to reopen it. Equivalent historical uniform scales may be inherited in the session without another confirmation. The main canvas stays usable.
2. The window opens on the active geometry. Open the model list and choose **Auto** or **Ruler-based 2D**. The main canvas previews the Grid, Axis and ruler when the candidate is valid.
3. Compare measurement region, extrapolation region, trajectory-coordinate changes and affected record counts.
4. If evidence points need correction, click **Edit rulers** and modify them on the main canvas. The review window stays open and recalculates after edits.
5. Use **Revert preview** to return to the active model. **Keep original** or closing the window retains the old model.
6. Click **Apply selection** after confirming the candidate. Undo restores the previous revision. Use **Save as** to write a new SQLite file for comparison with the previous project.

Complete, valid saved Uniform, Affine, Homography and Local field models keep their existing mappings. A complete historical gradient ruler can yield a new 2-D candidate from its saved ticks, interval lengths and Camera reference. Keep the first-tick assumption selected and click **Apply selection** to confirm it, then use **Save as**. Supply any missing tick or interval measurement first. The analysis example uses the same assumption for older unmarked rulers and offers a saved-model policy for replay.

## 9.11 Troubleshooting

**Why does Auto propose Ruler-based 2D?** Only a complete ruler fit showing a scale gradient requires the default gradient plane. Constant-scale rulers normally use Uniform. Choose Ruler 1D if only along-ruler measurements are needed.

**Why is Apply selection disabled?** Choose a candidate from the model list first. If the diagnostics flag a missing interval 2, click **Edit rulers** and use **Locate ruler/point** to find the interval. You can also click the segment between ticks 2 and 3 and enter its real length. For a point residual, locate and adjust the point. Keep the window open for recalculation.

**Why does the Grid cover only part of the image?** Set Grid coverage to Entire canvas, then check the model's valid domain. For a historical gradient ruler, use Update to preview Ruler-based 2D. The calibration's measurement area stays in effect.

**Why does the Grid become faint below 80?** The control is now a percentage. 80 means 80% opacity. Below about 30%, dotted lines, thin widths and textured backgrounds can make the Grid difficult to see. Increase opacity or width, or choose solid lines.

**Does a Grid over black margins mean that area is calibrated?** No. Entire canvas controls drawing only. Evidence coverage and model quality still determine whether a coordinate is measured, extrapolated or invalid.
