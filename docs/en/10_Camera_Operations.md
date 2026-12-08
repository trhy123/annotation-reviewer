# 10 Camera Motion Compensation Operations

[Back to the manual index](00_Annotation_Reviewer_User_Manual.md)

Camera registers the same static background locations across video frames into one reference space. It handles motion between frames; it does not convert pixels to centimetres. Scale performs the pixel-to-metric conversion after Camera registration.

Recommended workflow: **enable Camera → place and track anchors → choose the maximum allowed model complexity → run Auto review → check the reference space and ROI → choose Fixed video or Fixed canvas → inspect invalid frames → export and verify**.

## 10.1 Camera controls

| Control | Purpose | Recommended use |
|---|---|---|
| Enable | Enable/disable Camera compensation | Enable it before using anchors to build a frame-to-frame reference space |
| Anchor | Show Anchor markers | Display only; does not change fitting |
| HUD | Show Camera status information | Inspect the model and motion state used for the current frame |
| HUD scale | Change Camera HUD size | Display only |
| Threshold | Prune low-motion anchors by displacement threshold | Prune only when those anchors do not carry useful motion evidence |
| Set anchor | Choose the Anchor slot being edited | Each slot represents one static background feature |
| Lock | Lock the selected Anchor | Prevent accidental changes by tracking or later operations |
| Add | Add an observation for the selected Anchor at the current frame | Repeat at other frames for the same physical background feature |
| Delete | Delete the selected keyframe observation | Does not delete the whole Anchor slot |
| Clear | Clear all Camera keyframes | Use only when all saved Camera evidence should be removed |
| Number of anchors | Set the number of Anchor slots | Match the number of stable background features available |
| Model | Set the maximum allowed model complexity | Auto compares models; other choices limit the maximum rather than forcing that model |
| Track | Track the current Anchor | Verify that it follows the same background feature |
| Estimate | Estimate and prefill Camera keyframes from the video | Review the result; automatic estimation is not manual confirmation |
| Review | Configure the Camera review ROI and tolerances | Review always runs; ordinary users cannot disable it |

## 10.2 Place Camera anchors

1. Open **Camera** on the main command tab bar and check **Enable**.
2. Set **Number of anchors**. Prefer clear, stable features distributed across the image: background texture, corners or fixed markers. Avoid insects, shadows, reflections, moving objects and easily occluded areas.
3. Choose a slot in **Set anchor**, for example Anchor 1.
4. Seek to a clear keyframe and click the background feature to record Anchor 1.
5. Seek to another frame, keep Anchor 1 selected, and click the same physical background feature. Do not substitute a similar-looking but different feature.
6. Repeat for the other anchors. Distribute them across the actual research region instead of clustering them in one corner.
7. Lock anchors that are easy to mis-track. After using **Track**, inspect the path frame by frame to ensure it follows the same background feature.
8. Review the keyframe table for observation ranges, positions and continuity. Use **Delete** for an incorrect observation; use **Clear** only when all Camera evidence should be removed.

A larger anchor count does not automatically mean a reliable model. Spatial distribution, shared observations, reference-space connectivity and coverage of the actual research ROI are equally important.

## 10.3 Auto model selection

The Camera model combo sets the **maximum allowed model complexity**:

- **Auto**: checks Translation, Similarity, Affine and Perspective, then chooses the simplest model that meets the requirements.
- **Translation**: translation only.
- **Similarity**: translation, rotation and uniform scale.
- **Affine**: also permits shear and different horizontal/vertical scales.
- **Perspective**: permits planar perspective changes.

An Affine limit still allows the reviewer to use Translation or Similarity on frames where the simpler model explains the observations.

Auto review always runs; there is no ordinary UI switch to disable it. Model selection considers more than fitting residuals:

1. Whether the anchors can identify the candidate model;
2. Anchor spatial distribution and coverage;
3. Outliers and held-out validation error;
4. Candidate prediction disagreement inside the actual Review ROI;
5. Forward/inverse projection, Jacobian and projective denominator validity;
6. Model and transform stability between adjacent keyframes.

A complex model must demonstrate a meaningful improvement over the simpler model beyond observation noise. If a simpler model meets the error requirement and the complex model's ROI prediction difference is below uncertainty, prefer the simpler model.

## 10.4 When human review is needed

Normally, the application fits and compares models automatically after anchors are entered. It does not require the user to inspect every frame. A human review prompt appears only when the algorithm cannot decide reliably and needs image or experimental information from the user.

Typical triggers:

- Two acceptable models predict materially different results inside the actual ROI;
- An Anchor may be an outlier, but the application cannot distinguish a tracking error from real camera motion;
- Anchor coverage is too concentrated to support a higher-order model;
- The model changes abruptly within a time interval without an explanation in the observations;
- A reference-space connection is missing;
- The actual research ROI needs to be narrowed or redefined.

When prompted:

1. Inspect the highlighted anchors, keyframes and time interval.
2. Check in the main image whether each point still refers to the same static background feature.
3. If it is a tracking error, correct or delete that observation. If it is real motion, keep the observation and rerun model comparison.
4. If needed, click **Review** and adjust Measurement rectangle, Click uncertainty, ROI disagreement and Geometry reference keyframe.
5. Recalculate and inspect candidate models and ROI disagreement. Do not relax tolerances merely to make the review pass.

## 10.5 Review settings

The **Review** button on the Camera status row opens **Camera review settings** for the review region and tolerances.

The **Review** button configures evidence and the review region. It is not a switch for disabling review.

- **Measurement rectangle**: the region the Camera model must support reliably. It should cover the actual insect activity region and any rulers/reference markers that must be registered.
- **Click uncertainty (px)**: uncertainty of manual or automatic Anchor observations. Set it according to the actual localization quality.
- **ROI disagreement (px)**: maximum candidate prediction disagreement allowed inside the ROI. A smaller value makes model selection more conservative.
- **Geometry reference keyframe**: the keyframe defining the project's Camera reference space. Choose a frame with reliable saved Anchor observations.

Changing Review settings creates a new Camera geometry revision and triggers recalculation. The reference frame must not silently change when an earlier Anchor is added later. If the reference frame is intentionally changed, rulers and fixed reference markers must be re-registered from their original observations.

## 10.6 Placement frame, observation frame and time

These time fields have different meanings and must not be mixed:

- **Placement frame**: the frame where the user performed the placement/edit operation;
- **Observation frame**: the frame where an individual Anchor, ruler point or fixed reference marker was actually observed;
- **PTS/time**: the video's presentation time; VFR video should use PTS;
- **Camera keyframe**: a frame containing Anchor observations;
- **Geometry reference frame**: the project's common Camera registration reference frame.

For example, if a ruler is placed at frame 500 while the project reference frame is frame 1, the application stores the original pixels and time for every point at frame 500, then uses the Camera transform from frame 500 to frame 1 to register it. After Camera changes, registration must be recomputed from the original observations; registered coordinates must not be transformed again as if they were raw points.

When PTS is available, interpolation and time ranges use PTS. Only when PTS is missing should time be derived from a reliable FPS, with the time source recorded. Do not use frame-number differences divided by average FPS for VFR video.

## 10.7 Fixed video and Fixed canvas

Choose a mode under **Display → Camera canvas**. The modes are mutually exclusive.

- **Fixed video**: the video remains fixed in the viewer while Axis, Grid and background references follow camera motion. Use this to inspect target motion in the original video view.
- **Fixed canvas**: a common expanded canvas is created so the background reference remains as stable as possible while video frames move within it. Use this to inspect motion relative to the fixed experimental scene.

Only one mode can be selected at a time. Switching modes changes the display/canvas strategy, not the physical Scale evidence. If an expanded canvas is invalid, the application may downgrade affected frames, but it must not silently change the user's saved mode preference.

## 10.8 Invalid Camera transforms and local recovery

An invalid transform should not automatically fail the entire video. Processing is frame-local:

1. Re-estimate the current frame. Exclude an outlier Anchor only when there is evidence for doing so.
2. If an invalid frame lies between two valid transforms and the gap is short, try model-parameterized interpolation. The initial default is at most two consecutive missing frames, also subject to a real-time gap limit.
3. Use bounded endpoint hold only for a very short beginning/end gap when the nearby transform is stable and validation passes.
4. If recovery still fails, use the source image and source coordinates for that frame only, marking it `source_fallback` or `unregistered`.
5. Later frames continue with their own valid observations or recovery. Trajectories and continuous speed/distance metrics are split at unregistered frames; they are not automatically bridged across the gap.

For a source-fallback frame, the image, boxes, manual points and any convertible overlays must share the same source-frame coordinate space. Reference-space trails that cannot be safely converted should be hidden with an explanation. Do not use Scale Local field to hide a Camera registration failure.

## 10.9 Invalid expanded canvas

An invalid expanded canvas is different from an invalid single-frame Camera transform.

- If only the global canvas exceeds its pixel budget while individual transforms remain valid, first try a normal-size stabilized canvas or crop mode.
- If only one or two frame transforms are invalid, build the canvas as far as possible from valid/recovered frames and include source-fallback frame rectangles in a safe display range.
- If a frame crosses a projective horizon, has a singular matrix or has no safe inverse, fall back only that frame. Do not replace the invalid matrix with identity and label the frame stabilized.
- A long invalid interval or a high fraction of bad frames should show the affected range and let the user continue with unregistered source frames or cancel export.

## 10.10 Before export

1. Check the beginning, middle and end of the video to ensure anchors still refer to the same background features.
2. Inspect frame statuses such as `observed`, `reestimated`, `interpolated_short_gap`, `bounded_hold`, `source_fallback` and `unregistered`.
3. Check Axis, Grid, boxes, trails and HUD alignment in both Fixed video and Fixed canvas modes.
4. If unregistered frames exist, decide whether source-fallback frames may remain in the export. They must not produce fabricated registered centimetre coordinates.
5. Verify frame count, time order, canvas bounds and Camera status metadata after export. A short clip test does not replace full-video validation.

**Source timing** preserves the order of decoded source pictures and scales their PTS intervals by **Speed**. At 2× speed, each interval is halved. Variable-rate sections keep their own relative cadence. Selected ranges are joined in order and audio follows the same speed. The `.timing.json` file maps output pictures to source frame numbers and PTS.

The File tab shows the decoded picture rate and scan type below Video. For example, `25 fps (50i)` indicates 25 interlaced pictures and 50 fields per second. **Progressive** reconstructs the missing lines from the first field before placing that picture's annotations. At 1×, the default **Progressive** setting converts that input to 25p. At 2×, 50p represents the same decoded pictures played twice as fast. **Keep source fields** retains 50i at 1× and supports libx264 export with consistent field order. An interlaced export requires Fixed video, an even crop top and a crop height divisible by four.

In **Constant frame rate**, the initial **Output FPS** is the input picture rate multiplied by the current **Speed**. Editing Output FPS first updates the main Speed control. After you set Speed in the export window, lowering FPS drops whole pictures with their annotations at the chosen speed. Requests that need new pictures are rejected. For uneven source timing with **Sound** enabled, use Source timing or choose a lower constant rate at a fixed speed that can be made from existing pictures.

**Keep source audio** mirrors **Display → Decoder → Sound**. Export uses the first audio stream and fills gaps outside that stream with silence.
