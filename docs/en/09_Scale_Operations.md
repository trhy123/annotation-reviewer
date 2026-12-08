# 9 Scale Calibration and Grid Operations

[Back to the manual index](00_Annotation_Reviewer_User_Manual.md)

## 9.1 Before calibration: choose the coordinates you need

Scale converts pixels to centimetres and defines spatially varying scale. Camera registers frames into a common stationary reference space; Origin defines the single global zero. These functions are distinct. For a stationary camera, Scale can be set without Camera. For a moving camera, establish reliable background registration first ([Chapter 10](10_Camera_Operations.md)); if Camera is edited later, review the registration of saved Scale observations. Set Origin and other fixed references using [Markers, Chapter 11](11_Markers_and_Events_Operations.md).

Confirm the video/annotation pairing, visible tick centres, known physical lengths or angles, and the measurement plane. A planar calibration does not establish real three-dimensional distances for points at different depths.

| Task | Recommended route | Result |
|---|---|---|
| Known global px/cm | Enter a number | Uniform 2-D cm |
| One known interval | Two-point ruler, Auto | Default Uniform 2-D cm |
| Multi-tick ruler with changing along-ruler scale | Enter every adjacent length, Auto | Ruler-based 2D with a first-tick cross-axis assumption |
| Parallel rulers | Auto, reference ruler plus checks | Uniform or Ruler-based 2D |
| Independent lengths and physical angles | 2D compare, Auto | Compare Uniform, Affine and Homography |
| Only along-ruler measurements | Explicit Ruler 1D | One-dimensional cm |
| Explicitly desired local scale field | Local field | Exploratory 2-D cm within its valid domain |

Distinguish evidence editing, candidate preview and committed active geometry. **Apply selection commits the working data; Save or Save as writes it to disk.**

## 9.2 Scale panel and a new calibration

### 9.2.1 Controls

Open **Edit → Scale** on the command tab bar.

| Control | Purpose |
|---|---|
| px/cm | Global ratio or local scale range; a displayed range cannot be directly edited as one number |
| Edit / Apply | Start the transaction; numeric scales can be applied directly; ruler evidence normally opens review |
| Add bar | Create a ruler with no default physical length |
| Pin bar | In Fixed canvas, rebind an eligible single ruler to the Camera reference frame; does not supply length |
| Exclude/restore | Toggle selected rulers in the fit; preserve observations and omit affected angle constraints |
| Model list | Auto or a specific model; selection is not commitment |
| Ruler setup | Review a ruler or ruler-based plane |
| 2D compare | Compare general plane models |
| Local field | Explicit local field review, not an automatic fallback |
| Update (Geometry revision) | Review historical geometry and revisions, not ordinary ruler editing |
| Scale metric / Condition / Next / Details | Current model, conditioning, evidence suggestions and diagnostics; optional evidence for a more complex model does not mean the current model is invalid |

### 9.2.2 Known numeric scale

1. Click Edit and enter a positive px/cm value, e.g. `20`.
2. Click Apply. If bars and angle constraints already exist, confirm only if you intend to replace them with the numeric ratio.
3. Check physical grid spacing, set Origin, and save. The global numeric ratio declares equal scale on both axes; no ruler line is needed.

### 9.2.3 Two-point ruler with one known length

1. Seek to a clear frame with a fixed reference. Choose Edit → Scale → Edit, then Add bar.
2. Drag both endpoints to the physical ticks. Clicking a point selects it; clicking another position can move the selected point. Click the selected point again to deselect it.
3. Left-click the segment to open its floating editor. Enter its actual length in cm, e.g. 10; press Enter or the confirm button.
4. Leave Auto selected and click Apply to open review. A valid candidate appears on the main canvas.
5. Keep the default isotropic assumption, inspect the preview, click Apply selection, and Save/Save as.

A complete two-point ruler with one length is not a three-point ruler with missing evidence. Do not add unnecessary ticks just to obtain a more complex model.

### 9.2.4 Three or more ticks and a gradient ruler

1. Create the endpoints as above. Right-click the segment at each real intermediate tick to insert a point.
2. Deselect the point and left-click each interval. For adjacent lengths 15 cm and 5 cm, enter `15` and `5` separately, not the total 20 twice.
3. Zoom in and check the physical tick centres and lengths. At least three ticks and two complete intervals are needed to establish a gradient; a gradient is not implied merely by the point count.
4. Inserting a tick in an already measured segment requires both new interval lengths. To delete a point, right-click to select it and right-click again; deleting a middle tick combines lengths only when both were known.
5. Auto fits the longitudinal data. A constant scale within observation uncertainty selects Uniform; a supported gradient selects Ruler-based 2D. Review as in §9.5.

**Missing ticks or actual interval lengths must be supplied.** The transverse assumption cannot invent longitudinal lengths; a historical total alone does not identify all intervals.

## 9.3 Multiple rulers and direction/angle evidence

### 9.3.1 Parallel rulers

Repeat Add bar, placement and length entry. Auto chooses the ruler with the most ticks (then the longest span) as the reference and validates other parallel rulers. It can complete missing transverse evidence by the default assumption. Correct conflicting lengths or placements instead of arbitrarily ignoring a ruler.

### 9.3.2 Direction-only bars

A direction bar legitimately has no length. It supplies direction or an explicit physical-angle relation, not an absolute scale.

1. Add bar, place the endpoints, and open the segment editor.
2. Check Direction only and confirm. This applies to the entire bar, not to a missing interval of a metric ruler. To return to a metric ruler, uncheck it and supply all lengths.
3. Ctrl-click the two relevant lines. Enter their known physical angle in the floating editor. Use the ray-direction button (↔) if necessary to distinguish the angle from its supplement. Image angles are not necessarily physical angles.
4. Review and apply. At least one independent valid length or declared global scale is needed for cm coordinates. With only direction bars, retain pixels and direction evidence.

### 9.3.3 Independent plane constraints

Distribute differently oriented measured rulers across the research area and add known angles. Do not cluster evidence in one corner or assume an image right angle is a physical right angle. Open 2D compare → Auto. The application compares the identifiable models; add independent evidence or correct conflicts if none is supported. Do not force Homography merely to obtain a candidate.

## 9.4 Model selection and default assumptions

| Model | Meaning and limit |
|---|---|
| Uniform | Constant px/cm with declared isotropy; prefer if it meets the evidence |
| Ruler 1D | Explicit longitudinal measurement only; no 2-D area or plane grid |
| Ruler-based 2D | Longitudinal fit plus cross-axis assumption; a gradient uses a restricted projective map, not an independently measured arbitrary Homography |
| Affine | Independent evidence for anisotropic scales/shear, without position-dependent perspective scaling |
| Homography | Sufficient independent planar evidence for perspective; requires valid branch, ROI and numerical stability |
| Local field | Explicit local-scale mapping with its domain and quality label; not Auto fallback |

### 9.4.1 Auto

Auto remains selected and validates points, intervals and constraints. Complete directional evidence defaults to a cross-axis assumption; parallel rulers must also agree. Where independent 2-D constraints suffice, compare Uniform, Affine and Homography and prefer a simpler acceptable model unless complexity brings meaningful improvement. Failure leaves the active model in place and explains the issue.

### 9.4.2 When the transverse assumption is confirmed

A single ruler directly measures longitudinal distances. **Equal cross scale at first tick** means the local perpendicular px/cm at the first tick equals the local along-ruler px/cm there. It preserves longitudinal gradients; it does not make every part of the image have the same scale.

In Ruler setup or the Auto review keep the default checkbox. The application fills the direction, ratio and reference location. **Checking is a pending option; Apply selection confirms and commits it.** If independent transverse measurements exist, uncheck and enter the angle from image right, px/cm, reference x/y in Scale reference pixels, and evidence description. Retain saved measured values and an intentional reverse along-ruler direction. Explicit Ruler 1D is the choice for longitudinal-only data.

## 9.5 Review, preview, diagnose and commit

1. Click Apply, Ruler setup or 2D compare to open nonmodal review. It shows the active and previewed models. Choose Auto or a specific candidate.
2. Valid candidates preview on the **main canvas**, not inside the review window. Inspect Grid, Axis and ruler; seek, zoom and pan freely.
3. Ordinary use needs only the model and transverse assumption. Expand Show advanced settings and diagnostics for the measurement region, direction, click uncertainty, relative length error, angle error, ROI disagreement and fit diagnostics. General plane and directional review expose different relevant tolerances.
4. If no candidate is available, the active model remains visible and Apply selection is disabled. Read the ruler/interval/point ID, along/off-line residual, 3-sigma limit, length/angle residuals, rank and validation. Locate ruler/point seeks to the observation and selects the relevant evidence. Use Edit rulers to modify it.
5. Supply a missing real interval, correct an off-line tick, or verify conflicting lengths/angles against the experiment. Exclude/restore permits excluding a demonstrably unreliable selected ruler without deleting it. Do not loosen uncertainty or remove sound evidence just to pass a fit.
6. Changes recalculate; Recalculate also runs the review. Revert preview restores the active display. Apply selection commits as one History operation. Cancel/Keep original retains the active model and discards the candidate.
7. Save writes the current file; for substantial geometry changes use Save as to keep the previous file. Undo/Redo applies to committed changes and is not a substitute for preserving historical files.

## 9.6 Local field: explicit choice and valid domain

1. Enter complete evidence and select Local field. Expand advanced settings and choose the measurement rectangle; its minimum x/y corner defines the fixed integration reference.
2. Recalculate, check domain diagnostics and preview. A folded or invalid derivative domain cannot be applied as valid; correct evidence or choose a reliable domain.
3. Valid Local field results can support 2-D analyses under the chart definition. Keep `exploratory_local_field` or the historical quality label. Check the projected FOV for area metrics. This is not proof of a globally measured Euclidean plane.
4. Apply selection and save. Do not use Local field to conceal a failed plane fit.

## 9.7 Measurement area and Grid coverage

- **Measurement rectangle** declares the research area and affects valid/extrapolated status.
- **Observation area** describes coverage of the ruler observations.
- **Grid coverage** controls drawing only and does not change the coordinate contract.

Expand advanced settings; bounds are `left, top, right, bottom` in Scale reference pixels. Set measurement area offers Current view, Video coverage (bounding rectangle of registered video coverage), Expanded canvas or Draw area. These are shortcuts to declare a rectangle, not proofs of measurement accuracy. For historical data without an ROI, compatibility defaults to the reference image rectangle. Camera motion may reveal areas outside it; review the experimental region rather than silently enlarging it. Calculable values outside the region are extrapolated.

In Display → Metric grid enable Grid; set Grid coverage to Entire canvas, Measurement area or Observation area. Set Size (cm), e.g. 5; Width, e.g. 1.5; Opacity (%), e.g. 80; Style, Color and Outline as needed. Zero is fully transparent, 100 fully opaque. The old shipped alpha=120 default migrates to 80%; other custom values are converted proportionally, while old line width/style remain. Thin dotted lines can look faint at low opacity.

Entire canvas extends along the valid projection branch, including black margins. Equal physical spacing can have varying pixel spacing. Invalid branches or folds must interrupt the grid; Local field is limited by its valid domain and Ruler 1D supplies no 2-D grid. The scale HUD responds to visible content, zoom and crop; see [Chapter 14](14_Settings_and_Performance.md).

## 9.8 Historical geometry, analysis compatibility and revisions

Preserve the original SQLite, raw observations, physical lengths, saved model and previous analysis. Complete valid Uniform/Affine/Homography and explicitly defined 2-D Local field models are retained. A complete historical Projective 1D or an unmarked old Ruler 1D is completed using the default first-tick cross-axis assumption during new analysis. An implicit old Local field based only on parallel directional measurements without an explicit field definition is checked for the same compatibility. Complete or explicitly selected Fixed Local field models remain saved. If provenance or registration is not recoverable, retain the old result and report the limit. Missing longitudinal evidence must not be invented; direction bars remain legitimate.

1. Open the old SQLite. A pending nonmodal Geometry revision may open. Keep the active model if not ready; use Update to reopen later.
2. Choose Auto or Ruler-based 2D and inspect the main canvas. Active geometry restores the active display. Original geometry may be available for an activated revision. A separate Reviewed Camera candidate appears when available.
3. Compare coordinates, domain and usable records; edit evidence as in §9.5. New and old models can differ materially and are not automatically equivalent.
4. Apply selection when satisfied; Save as preserves the old project and analysis for replay.

The analysis reader defaults to `scale_mode='analysis_compatibility'` and can derive an effective model in memory without writing SQLite. Use `scale_mode='saved'` to replay the stored model. Extrapolated values are excluded from default analysis; admit them explicitly if appropriate and report the count. The old active GUI model and the default derived analysis model need not match until the new model is applied. Compare using the same policy and contract. See [Chapter 16](16_Output_Data_Analysis_Guide.md).

## 9.9 Final checks and troubleshooting

| Symptom | Action |
|---|---|
| Apply selection disabled; no new preview | Select a candidate; read diagnostics; correct missing ticks/intervals via Edit rulers and recalculate |
| Gradient grid still shows old segmented lines | Check active/preview labels; resolve the failed candidate before changing coverage |
| Grid only occupies part of the canvas | Check coverage, valid branch and model type; do not enlarge the scientific domain just to draw more lines |
| Scale stale after Camera edit | Review registration of original observations; add reliable background evidence if needed |
| Poor conditioning | Inspect evidence distribution, residuals and validation; do not claim unrestricted extrapolation |
| Hive seems to move the origin | Verify Origin and Hive references; Hive is not a second coordinate system |

Check stationary references at the beginning, middle and end, physical lengths, model assumptions, measurement ROI and active model. Save and reopen a sample; for research, verify the coordinate contract, time basis, model source, status and unit. A visually pleasing grid alone is not an accuracy test.
