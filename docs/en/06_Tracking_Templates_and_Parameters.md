# 6 Template matching and tracking parameters

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## 6.1 Choosing which settings to adjust

Start with the workflow in Chapter 5. If an object leaves the search area, review motion prediction and search extent. If a correct candidate is rejected, inspect its score and margin. If a neighbor is accepted, check whether the template distinguishes the two objects.

### 6.1.1 Track Motion

| **Control** | Input or initial value | Behavior and purpose |
| --- | --- | --- |
| `Add Template` | Toggle button | Samples an existing current or recent box, or enters click-to-sample mode |
| `Template area` | Visual editing button | Moves or resizes the cyan template box in XYWH form; samples the template again from the current frame when dragging ends |
| `Search area` | Visual editing button | Adjusts the yellow search region and its center offset; does not change the template image |
| `Mark offset` | **Point** selection button | Specifies the final annotation center offset relative to the recognized feature center |
| `Search` | `Predict` | `Predict / Follow / Fixed / Cursor` |
| `Reverse` | Cleared | Tracks toward lower frame numbers when selected; switching pauses **Auto** |
| `Mouse guided` | Cleared | Linked to `Cursor` search; hold the left mouse button to provide the search center, and release to pause |
| `Rate` | Updated after running | Recent actual frame advance rate expressed as a multiple of normal playback speed; hover to view decoding waits and matching time |
| `Score` and adjacent `≥%` | Threshold 72%; range 0–100 | Most recent best match score and its minimum acceptance value |
| `Margin` and adjacent `≥%` | Threshold 6%; range 0–100 | **Score** difference between the best and competing positions, and its minimum acceptance value |
| `Stop due to` | `Poor match` | `Poor match / No match / Never`; determines whether to pause after a match is rejected |
| `Show trail` | Follows **Display** settings | Synchronized with `Display → Trail before`; does not create a separate set of trajectory display settings |
| `Evolution %` | 5; range 0–100 | Proportion of the new appearance blended into the winning template after an accepted match |
| `Tether %` | 10; range 0–100 | Proportion of the original template blended back in after template evolution |
| `Delete` | Button | Opens a nonmodal frame-range deletion window |

### 6.1.2 Templates

| **Control** | Behavior |
| --- | --- |
| **Template** list checkboxes | Determine whether each template participates in matching; disabled templates incur no template matching computation |
| **Template** list row | Displays a thumbnail, source frame `F…`, width, and height; click to view the original template preview |
| **Template** list double-click | Selects the template as the current template and jumps to its source frame |
| `Remove selected` | Deletes one or more selected templates; retains existing annotation points |
| `Use selected only` | Enables only the selected templates and disables all others |
| `Enable all` | Enables the entire template library |
| Image preview | Ctrl + mouse wheel zooms around the cursor; middle-button dragging pans; double-click restores fit-to-window |

Templates are retained in memory separately for each current video data session and target ID. Pausing, changing frames, manual corrections, `Finish`, saving, and canceling pending annotations do not automatically delete templates; returning to the same ID within the same data session allows their continued use. Different IDs and Camera Anchor do not share templates. Use `Remove selected` to remove templates, or clear their checkboxes to disable them temporarily. This in-memory library is not retained after switching videos, creating a new data session, or closing the program; saving an annotation file does not save template images.

### 6.1.3 Weights

| **Control** | Initial value and range | Purpose |
| --- | --- | --- |
| `Luma %` | 35; 0–100 | Weight of normalized correlation of luminance patterns |
| `Gradient %` | 30; 0–100 | Weight of correlation of gradient magnitude patterns |
| `Color %` | 15; 0–100 | Weight of color similarity between the template and candidate region; the comparison method is determined by Color in Advanced |
| `Edge %` | 15; 0–100 | Weight of edge overlap |
| `Motion %` | 5; 0–100 | Prior weight favoring candidate positions near the current search center |
| `Weights` | Calibrated by default | Fixed uses fixed input proportions; Calibrated retains calibrated weights; Adaptive updates slowly using only reliable matches |
| `Recalculate` | Enabled when templates exist and the target can be confirmed in the current frame | Pauses and recalibrates shared weights without rewriting accepted points |
| `Background` | Automatic surrounding background by default | Click and drag a background/interference region in the image; right-click this button to clear that region and restore automatic background |
| `Rotate ±°` | Disabled with a default range value of 90; permitted range 0–180° | Searches positive and negative rotations relative to the template reference appearance; ±180° covers all orientations |
| `Scale ±%` | Disabled with a default range value of 20; permitted range 0–75% | Searches reduced and enlarged sizes relative to the template reference dimensions |
| `Offset X / Offset Y` | 0 / 0 px; permitted range −65535–65535 | **Mark offset** of the active template, expressed in that template's reference coordinates |
| `Decode ahead` | Enabled by default; preference can be saved | Decodes the next frame in advance, overlapping decoding with matching of the current frame |
| `Match workers` | 4 by default; permitted range 1–16; preference can be saved | Number of CPU worker threads evaluating independent templates in parallel; 1 is serial execution |

The initial template box is 19 × 19 px, and the initial search box is 90 × 90 px; both are primarily adjusted in the image. These are separate parameters from manual `Box W/H`.

### 6.1.4 When Parameters Take Effect

| Change type | Effect |
| --- | --- |
| **Manual** W/H, **Auto next** | Applies to subsequent manual points and their frame advancement; does not rewrite all previous points |
| **Score**, **Margin**, **Evolution**, **Tether**, **Stop**, matching weights | Used by subsequent matching requests; changing values does not reevaluate accepted points |
| Search, **Mouse guided**, Reverse, Rotate/Scale toggles and ranges | Pauses on modification; inspect before running again |
| Template/Search visual regions | Resamples the template region; the search region changes only search configuration; clicking while running pauses before adjustment, then Resume continues |
| Offset X/Y, **Mark offset** | Pauses and updates the active template offset; updates the current frame box when conditions permit |
| **Template** enabling or deletion | Pauses and changes the set of templates participating in subsequent matching |
| **Show trail**, display style | Changes only the display without recalculating matches or rewriting positions |

An in-progress matching request retains the parameters in effect when it was issued. Some numeric changes do not automatically interrupt a request that has already started; for strict comparisons between settings, **Pause** first, then adjust and run. Score/Margin colors may immediately reevaluate the latest displayed values against new thresholds, but this does not withdraw previously accepted records.

### 6.1.5 Advanced

| **Control** | Default and range | Behavior |
| --- | --- | --- |
| Candidates | Combined | Combined proposes candidates using the existing average luminance/gradient response; Multi-channel allows enabled appearance channels to propose candidates separately, then removes duplicate positions near the same spatial peak |
| Budget | 12; permitted range 1–128 | Maximum spatial candidates per template and search pose; increasing it requires evaluation of more candidates, with rotation/scaling further increasing the cost |
| Color | Mean | Mean compares average BGR; **HSV histogram** compares coarse hue/saturation distributions, still using the original Color weight |
| **Guard template updates** | Disabled by default | Separates position acceptance from template learning; when disabled, templates continue to update after every accepted result |
| **Score** ≥% | 85; permitted range 0–100 | Learning score threshold under **Guard template updates**; does not replace the position acceptance threshold in **Track Motion** |
| **Margin** ≥% | 10; permitted range 0–100 | Learning competition margin threshold under **Guard template updates**, expressed in percentage points |
| **Reliable matches** | 3; permitted range 1–100 | Permits an update after the same template wins the specified number of consecutive reliable matches; does not delay recording accepted positions |
| **Preview** every | 1; permitted range 1–999 frames | Refreshes the picture every N tracked frames; try 4. Matching, template updates and results still process every frame. Pauses, failures, completion and manual actions refresh immediately; releasing **Mouse guided** shows the latest processed frame |

**Preview every** takes effect while running and is saved as `tracking/preview_stride`; it does not pause Auto or change matching parameters. Manual navigation retains the requested target frame. Changing other Advanced parameters pauses Auto, invalidates old in-flight results, and retains templates and pending points. Changing the candidate strategy, budget, or color method rebuilds the basis for weight calibration; recalibration is requested automatically when the current frame agrees with the confirmed target position. Otherwise, use Recalculate or **Add Template** at a reliable target position. Changing numeric thresholds does not rewrite previously accepted points. Parameter preferences are saved under `tracking/` keys in `settings.ini`.

**Comparison procedure:** Keep the video interval, templates, and position acceptance thresholds fixed. Use Combined/12/Mean as the baseline, then compare Multi-channel/24. Record incorrect targets, pauses, and actual recognition rate to establish the benefit of additional candidates; then compare **HSV histogram** separately. Color distributions may help distinguish targets from backgrounds with similar average colors, but small templates or changing appearances may also introduce noise; higher scores alone do not establish better performance.

> **Example · Template protection** The position acceptance thresholds are **Score** 72% and **Margin** 6%, the learning thresholds are 85% and 10%, and **Reliable matches**=3. A position with **Score** 80% and **Margin** 8% can be recorded while the template appearance remains unchanged; Evolution/Tether runs only after the same template reaches the learning thresholds three consecutive times. The count restarts after a result below the learning thresholds, a failed match, a manual correction, or a change in the winning template. Status messages distinguish **Update allowed**, **Collecting evidence**, **Update held**, and other states; hover to read the rules.

## 6.2 Template Creation and Library Management

### 6.2.1 Template Creation Actions

When continuing an existing ID, `Add Template` or the first `Run Auto` can sample an existing box. The current frame takes priority, followed by the nearest box within the previous six frames in the tracking direction. Reverse tracking therefore looks toward higher frame numbers for its source. Sampling takes the pixels, center, and size from the source frame and leaves the existing annotation intact. A farther box or a box ahead in the tracking direction supplies default width and height for a manual center click.

In click-to-sample mode, `Add Template` captures the template on the next click and creates a pending `manual_box`. Releasing the mouse after editing `Template area` also samples the current frame and updates its pending box.

Alt + Shift + left-click performs the same sampling in the video and switches to `Tracking → Track Motion`. Pressing Alt + Shift alone or clicking outside the video does not enter template selection. After creation, `Run Auto` must be clicked manually; the key combination does not start continuous recognition by itself.

There is no fixed prerequisite template count: one valid template is sufficient to run. Templates from different frames are added to the library; resampling the same frame replaces that source frame's template rather than retaining multiple templates from one frame.

### 6.2.2 Sampling Principles

A template should contain distinguishable target texture or contours that remain consistent across subsequent frames. A template that is too small may lack information distinguishing different positions; one that is too large may introduce substantial changing background into the similarity calculation. See [Video Ch. 2, Lesson 10 · 24:08](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=1448s).

| Image condition | Sampling approach | Expected effect |
| --- | --- | --- |
| Stable head or thorax texture on the target | Sample that feature and set **Mark offset** if necessary | Separates the recognized feature from the final annotation center |
| Significant lighting change | **Add** a template under the new lighting | Competes using the new appearance without relying on frame-by-frame evolution of old samples |
| Background changes substantially with position | Reduce the background proportion and add representative samples | Reduces the likelihood of background texture dominating scores |
| Occlusion or severe blur | Sample clear frames and correct occluded segments manually | Avoids treating an occluder as the target's new appearance |
| Nearly uniform-color region | Enlarge to include structured features or choose another position | Adds localization information |

Templates with extremely low luminance variation lack useful localization evidence and may be stored in the library without producing valid match candidates. The presence of a template does not mean it is suitable for the current frame.

### 6.2.3 Multiple-Template Selection

Each enabled template evaluates candidates independently, and the program selects the best match among available results. Templates are not first averaged into a single image, nor must every template pass simultaneously.

Multiple templates matching the same spatial position do not automatically count as multiple competing targets; high-scoring results at different positions can reduce **Margin**. Adding templates covers different appearances but also increases computation and opportunities for false candidates.

> **Example** **Template** A scores highly for a target in bright conditions, while template B scores highly in dark conditions. B can win when the target enters a dark region, while A retains its sample; there is no need to change the “current ID” manually. If A simultaneously obtains a score on another insect close to B's score, **Margin** may be insufficient and cause a pause; inspect the templates or reduce the search region.

### 6.2.4 Preview, Enabling, and Deletion

Clicking a list row changes only the preview; it does not restrict use to that template and does not necessarily change the active template. The preview shows the original captured image rather than the evolved image after each **Evolution** step.

To operate on a template's source position and offset, double-click its list row: the program pauses, selects that template, and seeks to its source frame. To restrict matching to that template, also use the list checkboxes or `Use selected only`.

**Template** checkboxes, enable operations, and deletion operations pause **Auto**. Auto cannot run with all templates disabled; at least one must be enabled. Deleting all templates retains existing annotations, and the state button returns to the `Start` used for manual mode.

Disabling is appropriate for temporarily excluding samples from old lighting or poses; deletion is appropriate for samples no longer needed. Inspect the preview before deleting. Local Ctrl + Z applies to point operations and is not an undo mechanism for template library management.

> **Example · Management** The library contains F100, F500, and F900. Select only F500 and press **Use selected only** to use F500 alone in subsequent matching; press **Enable all** to restore all three. **Remove selected** removes the selected sample from the library without deleting the position record in frame 500. Confirm that a row is selected before using **Use selected only**; with no selection, it disables all templates.

![Fig 6-1](../figures/Fig_6-1_guide-template-active.png)\
*Fig 6-1 Only the second template is active. The first remains available in the library.*

### 6.2.5 Template Lifecycle

Templates are retained in memory separately for each target ID within the current video data session. Pausing, ordinary navigation, manual takeover, switching Tracking tabs, `Finish`, `Cancel`, and other actions ending a tracking session do not automatically clear the library; selecting the same ID again within that data session restores its templates. Changing videos, creating a new data session, or closing the application discards this cache; use `Remove selected` to delete templates explicitly.

An ordinary annotation SQLite file saves positions and related score fields, but not template images or the template library capable of continued evolution. After reopening results, capture templates again before automatic tracking.

> **Example · Multiple templates under changing light**

**Condition:** The same target moves from bright light into shadow, and the old template's **Score** declines continuously.

**Procedure:** Add a new template in a shadowed frame with an unambiguous identity, retaining the bright-condition template for a return to light. Observe whether they generate competition at different positions; disable the bright sample when no longer needed. Check that both samples' Mark offsets point to the same anatomical position.

**Effect:** Different templates win for the same ID according to appearance. Adding templates neither increases the number of positions per frame nor removes all identity ambiguity.

## 6.3 Template Region, Search Region, and Search Modes

### 6.3.1 Meaning of the Two Regions

| Region | Color | Definition | Effect of changes |
| --- | --- | --- | --- |
| `Template area` | Cyan | Image region describing the target appearance | Recaptures the current frame image and affects the reference dimensions of automatic output boxes |
| `Search area` | Yellow | Local region in which the template may be sought in this frame | Changes searchable positions and computation without modifying the template image |

Drag inside either box to move it, or drag a handle to resize it. Use `Template area` and `Search area` to position the two boxes in either order. The offset comes from the centers you set. If you position the search region first and sample on the same frame, that search region is used. Editing the template samples the image again. Outside adjustment mode, both regions move together with the tracked or guided position. The search region and its center offset rotate with the template, keeping the configured search width and height.

The candidate must fit the actual search outline. Where the search region crosses the image edge, it is clipped in place. Partial template matching at the edge uses the visible portion. A small region can miss the target, and a large region takes more time to search.

> **Example** A target may move 20 px horizontally in one frame, and the template is 19 px wide. A search box only 20 px wide cannot provide a center movement range of 20 px on either side; the template's own width must also be included.

### 6.3.2 Search Center

| Search mode | Center basis | Applicable conditions | Boundary behavior |
| --- | --- | --- | --- |
| `Predict` | Constant-velocity Kalman prediction from accepted positions | Movement has some continuity | Sharp turns, stops, or prolonged rejection may cause deviation; enlarge the search region or reposition manually |
| `Follow` | Most recently accepted recognition position | Small movements with unstable speed | Does not extrapolate velocity; the target must remain within the region centered on the old position |
| `Fixed` | Fixed absolute center | Fixed activity region or nearly stationary target | Does not automatically follow a target leaving the region |
| `Cursor` | Mouse position in the video | The operator knows the target region | Linked to **Mouse guided**; hold the left mouse button to guide |

Predict, Follow, and Cursor obtain a reference center and apply the configured search offset. Fixed uses an absolute center. The overlays show the current picture's pose, and prediction for the next frame is used when matching that frame. Manual correction, resuming, and reverse continuation retain the offset. After a search region edit, Resume uses the new region.

**Motion** prediction uses the recognized feature center. With **Mark offset** set, the final annotation center may differ; manual specification gives the final target position, and the program derives the recognition center from the offset.

### 6.3.3 Mouse guided Procedure

1. Create a usable template.
2. Enable `Mouse guided`; Search changes to `Cursor`. See [Video Ch. 2, Lesson 05 · 14:57](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=897s).
3. Exit explicit editing tools such as **Template area**, **Search area**, or **Mark offset**.
4. Place the cursor near the target and hold the left mouse button.
5. Move the cursor as the image changes, keeping the target inside the yellow search region.
6. Release the left button or move outside the video to pause tracking immediately; hold it again to continue.

During normal **Mouse guided** execution, the mouse only guides the search region; each mouse position is not directly used as an annotation center, and **Score** and **Margin** still determine acceptance. After a pause caused by a low score or no candidate, an ordinary left-click directly specifies a manual position without Alt; explicit region editing tools still take priority for box dragging. After manual corrections pass verification in two consecutive frames, tracking waits for the left button to be held again for guidance and pauses on release; an unmarked frame already reached by **Auto next** is processed first. Resume or Space with the pointer inside the video also returns to automatic guidance. Alt + left-click remains available for explicit manual takeover.

Disabling **Mouse guided** changes Cursor search back to Predict; explicitly choosing Cursor in Search also enables **Mouse guided**. Clicking **Run Auto** without holding the left button displays a prompt waiting for mouse guidance.

### 6.3.4 Reverse Tracking

With `Reverse` selected, tracking runs from the current frame toward frame 1. Changing direction pauses and invalidates in-flight results while retaining templates and pending points. **Auto next**, **Previous box**, and existing-point conflict checks use the same direction. See [Video Ch. 2, Lesson 14 · 36:13](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=2173s).

> **Example** The target is clear in frame 600, while frames 500–599 are unannotated. Create a template at frame 600, select Reverse, and fill backward to frame 500. Tracking stops automatically at frame 1; Finish is still required to commit. Rate displays a positive speed multiplier, not a negative value for reverse direction.

## 6.4 Match Scores and Stop Conditions

### 6.4.1 Score Components

The program first proposes a limited number of spatial candidates according to the Advanced Candidates strategy, then calculates the following five features and combines them using Weights. Combined uses the average luminance and gradient response; Multi-channel cycles through enabled luminance, gradient, coarse average-color filtering, and edge responses, suppressing nearby duplicate peaks across channels. Color histograms are used for detailed candidate scoring; coarse color candidate filtering still uses average color. The highest-scoring position is the best candidate.

| Feature | Principle | Typical effect of changing its weight |
| --- | --- | --- |
| **Luma** | Normalized correlation of grayscale patterns; negative correlation is treated as 0 | A higher weight emphasizes alignment of light and dark texture |
| Gradient | Normalized correlation of gradient magnitude patterns | A higher weight emphasizes texture changes and intensity structures near contours |
| Color | Mean compares average BGR differences; **HSV histogram** compares normalized hue/saturation distributions, using 1 minus the Bhattacharyya distance as similarity | Histograms may distinguish different distributions with similar average colors; similar color does not establish the same individual |
| Edge | Compares the intersection and union of edge pixels | A higher weight emphasizes edge overlap; blur may weaken this feature |
| **Motion** | Gives a higher prior value to candidates nearer the current search center | Helps suppress distant competing positions; an incorrect prediction may also favor an incorrect region |

In Fixed mode, the five inputs are normalized as relative weights and need not sum to exactly 100. A feature set to 0 does not contribute to the final weighted score; setting all features to 0 removes the basis for valid scoring and should be avoided. Calibrated/Adaptive displays the current effective percentages, while fixed input proportions are retained separately. Combined always proposes candidates using luminance and gradient; disabled appearance channels in Multi-channel provide no additional candidates. Both strategies are limited by Budget and do not calculate all five detailed features at every position in the search region. **Motion** remains a positional prior; local optical flow is not currently calculated.

> **Example · Weight** Increasing Gradient and decreasing Color may favor candidates with similar contour structure but slightly changed overall color; increasing Color may reduce the influence of background candidates with different average colors, while nearby insects of the same color may still compete. Increasing **Motion** favors positions near the search center and may be detrimental when the target turns sharply away from the predicted center. Compare one weight at a time on the same frame; increasing a particular weight does not guarantee higher accuracy in all images.

**Score** is the program's weighted matching metric, not the probability that the target identity is correct, and not YOLO confidence. The same value may have different reliability with different templates, search regions, or weights.

### 6.4.2 Margin Definition

Let the best candidate score be `S₁` and the competing score at another spatial position be `S₂`:

$$
\mathrm{Margin} = S_1 - S_2
$$

Nearby pixels belonging to the same response peak, or different templates or poses at the same position, are not directly counted as another target in the competing score. **Margin** indicates whether the best position is clearly better than other positions.

Although displayed as a percentage, **Margin** is the difference between two scores. For example, 85% − 81% = 4 percentage points; a **Margin** threshold of 6% means a difference of at least 0.06, not the difference divided by 85%. See [Video Ch. 2, Lesson 13 · 32:42](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=1962s).

### 6.4.3 Acceptance Criteria and Colors

A matched position must satisfy both:

`Score ≥ Score threshold` and `Margin ≥ Margin threshold`.

Equality passes the threshold. **Score** and **Margin** are displayed in green or red according to their respective criteria.

| Best score | Competing score | **Margin** | Result at thresholds 72% / 6% | Reason |
| --- | --- | --- | --- | --- |
| 85% | 74% | 11% | Accept | Both criteria pass |
| 85% | 81% | 4% | Reject | High appearance score, but considerable ambiguity between different positions |
| 68% | 40% | 28% | Reject | Relatively distinctive position, but insufficient appearance similarity |
| 72% | 66% | 6% | Accept | Both criteria exactly reach their thresholds |

Displayed values describe the most recent matching attempt. Jumping to another frame after pausing, ordinary manual marking, or adjusting only the display does not automatically rescore the current frame; retained green values do not mean recognition has passed again in the current frame.

### 6.4.4 Stop due to

| **Stop** policy | **Pause** condition | Are automatic points written when acceptance criteria fail? |
| --- | --- | --- |
| `Poor match` | No candidate, or either **Score** or **Margin** is below threshold | No |
| `No match` | No candidate, or the best **Score** is no greater than 20% | No; scores above 20% but below acceptance thresholds allow attempts in subsequent frames |
| `Never` | Does not pause for ordinary match rejection | No; attempts continue in subsequent frames |

The stop policy only determines whether execution continues after rejection; it does not change acceptance criteria. `Never` does not write every frame's highest-scoring position, nor does it continue past the end of the video, decoding errors, or existing-point conflicts.

> **Example** With **Score** threshold 72% and **Margin** threshold 6%, a frame yields **Score** 65% and **Margin** 10%. **Poor match** pauses; **No match** and Never may try the next frame, but no automatic annotation is added in this frame.

Two nearby animals can both score well. Check the margin over the runner-up and return to the last reliable frame. Use the target texture for the new template and include its next position in the search area. Review the first frames after separation.

![Fig 6-2](../figures/Fig_6-2_tracking-margin.png)\
*Fig 6-2 The two scores differ by 5.2 percentage points at frame 10. After correcting the template, check which bee the box follows in frame 29.*

### 6.4.5 Threshold Adjustment Order

For repeated rejections, check identity, the displayed frame, template content, search coverage, and candidate positions in that order before deciding to adjust thresholds. Simply lowering thresholds may admit incorrect targets.

- Low **Score**, high **Margin**: check appearance changes, template dimensions, or blur first.
- High **Score**, low **Margin**: check similar targets, background texture, an overly large search region, or obsolete templates first.
- Both low: reposition manually and inspect templates first.
- High **Score** and **Margin** with the wrong target: image similarity is insufficient to confirm identity; add manual constraints or choose another recognition feature.

### 6.4.6 Fixed, Calibrated, and Adaptive

| Mode | Weight source | Subsequent changes |
| --- | --- | --- |
| Fixed | Five relative proportions entered by the user | Changes only when the user modifies inputs |
| Calibrated | A shared weight set calibrated from existing target and background component scores when templates are set | Remains fixed during tracking; may be aggregated again after adding templates, recalibration, or changing the enabled template set |
| Adaptive | Starts from the same shared calibration | Updates slowly and infrequently using reliable matches only; freezes on low scores or manual takeover |

Calibrated is the default. To modify baseline proportions or disable a channel, switch to Fixed, adjust inputs, then select the desired mode. Returning to Fixed restores retained input proportions instead of repeatedly using automatic results as the next input. Mode and fixed proportions are saved in settings.ini; templates, background regions, and online weight state belong to the current tracking session.

Calibration compares **Luma**, Gradient, Color, and Edge component scores at the known correct template center against available background candidates. Each channel's discriminative power is estimated from its target component score minus background component score, weighted using a nonnegative floor and fixed baseline proportions, then normalized. Explicitly zeroed appearance channels remain disabled; when several channels are enabled, a single channel is prevented from occupying an excessive proportion. Valid statistics from multiple enabled templates are robustly aggregated into one set of appearance weights, without immediately switching proportions whenever the winning template changes.

**Motion** is a search-center prior rather than an image difference between template and background; shared calibration modes limit it to a weak independent proportion, usually no more than 10%. If all appearance channels are disabled, valid appearance calibration is impossible; restore at least one reliable appearance cue first.

This function only determines which weights to use. The existing luminance/gradient candidate generation, Color mean difference, Edge overlap, and **Motion** distance scoring methods remain the same; it does not make Color/Edge search independently outside structural candidates. **Limited evidence** in the calibration status means evidence is insufficient and the previous usable weights are retained; it does not establish that those proportions are optimal.

### 6.4.7 Background Selection and Recalibration Procedure

1. Set a template in a frame where the target can be confirmed, and inspect the five effective percentages and calibration status.
2. No additional selection is needed when automatic surrounding background is sufficient. For specific neighboring interference, click Background and drag a region containing the interference but not the target.
3. The region must accommodate at least the template; an undersized background region cannot provide a complete comparison window, so the program falls back to available surrounding background evidence.
4. Recalibrate when the current target position is confirmed; if you have jumped to another unlocalized frame, correct manually or set a template again before pressing Recalculate.
5. Esc or right-clicking the canvas cancels an unfinished background selection without committing the tracking session. Right-click the Background button to clear the selected background region.
6. Inspect candidate positions, **Score**, and **Margin** over the same segment before continuing Auto; calibration itself does not correct existing trajectory points.

Background saves region coordinates and reads that region in the calibration frame; it does not continuously update in every tracked frame. Later Recalculate operations or new templates read the image at those coordinates again in the corresponding calibration frame; it is neither a permanently frozen background screenshot nor a full-scene background model. Reliable-match updates in Adaptive remain independent of frame-by-frame sampling of that region.

The background rectangle uses original video coordinates and is displayed through the existing coordinate mapping under **Camera** stabilization and **Fixed canvas**. It provides weight evidence only: it is not an annotation box, does not constrain actual search positions, and does not change **Search area**. Background comparison uses luminance, gradient, color, and edge responses from a complete template window, not just average color samples. Even for uniform backgrounds, region width and height must each be at least those of the participating templates; when template dimensions differ, the region must accommodate the largest template. A compact representative region is sufficient and need not cover the whole image; undersized regions fall back to surrounding background evidence. Fixed mode retains manual weights without redistributing them from this region.

> **Example** The target and a wooden board have similar average colors but distinct texture and edges. Calibration may reduce the relative Color proportion and increase distinguishing structural cues; if a neighboring insect is also structurally very similar, **Margin** may remain insufficient. Reduce the search region or reposition manually rather than treating weight adjustment as an identity guarantee.

### 6.4.8 Adaptive Reliability Criteria and Freezing

Adaptive observes only positions that already pass acceptance criteria with additional Score/Margin headroom. Large jumps away from the predicted center, failures, and near-threshold results are not used for learning. After manual correction, reliable observations are accumulated again with an initial freeze over several observations, preventing old predictions or incorrect candidates from immediately determining new weights.

Weights update every 20 reliable observations, blending target weights into existing weights by only 5%, effective from subsequent matches. This update rate is independent of **Evolution** and **Tether**: those two control template image evolution and pullback toward the original template, respectively, and do not replace the weight learning rate. Canceled, expired, or unaccepted Worker results do not change the accepted online state.

The status line distinguishes calibration, evidence collection, completed updates, and freeze reasons. Compare modes using actual target positions, switches to other targets, and manual intervention counts; an increase in **Score** does not imply more accurate tracking.

## 6.5 Template Evolution and Original Template Constraints

### 6.5.1 Evolution and Tether

Each template contains its original sampled image and an evolved image used for subsequent matching. Only the winning template changes when the position is accepted and appearance updates are permitted; other templates do not change with that frame. Rejected candidates do not evolve templates. With **Guard template updates** disabled, every accepted position permits an update; when enabled, learning thresholds and consecutive reliability counts must also pass, as detailed in 6.1.5.

Let `T₀` be the original template, `T` the evolved template used for this match, `P` the image at the accepted position, `E = Evolution / 100`, and `H = Tether / 100`:

$$
\begin{aligned}
\text{Evolve first:}\quad T' &= (1-E) \times T + E \times P \\
\text{Then constrain:}\quad T_{\mathrm{next}} &= (1-H) \times T' + H \times T_0
\end{aligned}
$$

Images are blended pixel by pixel, with rounding for integer images. When rotation or scaling is enabled, the accepted image is first inverse-transformed to the template reference coordinates, then blended.

| Setting | Behavior | Interpretation |
| --- | --- | --- |
| **Evolution** = 0, **Tether** = 0 | Evolved image remains unchanged | Entirely fixed appearance |
| **Evolution** = 0, **Tether** > 0 | No new matched image is introduced; existing evolved results gradually return to the original image | Does not freeze a previously evolved template |
| Higher **Evolution** | Absorbs new appearances faster | Follows changes but also absorbs a single error more readily |
| Higher **Tether** | Retains stronger influence from the original template | Suppresses drift but may hinder adaptation to substantial lighting changes |
| **Tether** = 100 | Restores the original template after each update | Subsequent matching uses the original appearance |
| **Evolution** = 100, **Tether** = 0 | Replaces the evolved template with the latest accepted image | Responds quickly to continuous change and is sensitive to incorrect acceptance |

> **Example** With **Evolution** = 5% and **Tether** = 10%, the update contains approximately 85.5% old evolved template, 4.5% current matched image, and 10% original template. The 5% does not mean averaging previous and current frame positions, and is not trajectory coordinate smoothing strength.

### 6.5.2 Evolution and Multiple Templates

**Evolution** can adapt to gradual luminance changes; add representative templates for substantially new poses, occlusion relationships, or backgrounds. The library holds independent appearance samples, and **Tether** constrains each toward its own original image without mixing different templates. See [Video Ch. 2, Lesson 03 · 05:58](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=358s).

When returning to a reliable position along the original tracking direction and running again, the program can restore the library's original appearances and rebuild the prediction starting point from the current reliable point, avoiding reuse of the evolved state beyond an erroneous segment. This does not restore deleted templates or replace overwriting/deleting incorrect annotations.

## 6.6 Rotation, Scaling, and Mark Offset

### 6.6.1 Rotate and Scale

Enabling `Rotate ±°` searches positive and negative rotations relative to the template reference appearance; enabling `Scale ±%` searches scales relative to the template reference dimensions. They can be enabled separately or together.

> **Example** Rotate ±30° and Scale ±20% search approximately −30° to +30° and 0.8 to 1.2 times the reference appearance. The next frame still searches relative to that template reference, rather than multiplying 1.2 cumulatively frame by frame.

The algorithm uses coarse-to-fine discrete pose candidates: coarse angular spacing is no more than approximately 10°, and coarse scale spacing no more than approximately 0.1, followed by refinement near the best pose. Output angles and scales are template matching approximations, not precise continuous pose measurements.

Invalid padding created by transformation is excluded from scoring. Pose candidates too large for the search box are skipped. Larger ranges and more simultaneously enabled variations increase computation.

Changing toggles or ranges pauses Auto. Adjust **Search area** before continuing. Replacing or creating a template redefines that sample's angular zero and reference dimensions.

### 6.6.2 Output Boxes and Pose

Annotations still use axis-aligned `x/y/w/h`. A rotated template is represented by its axis-aligned enclosing box, so the box may be wider than the target itself; this does not mean a rotated rectangle is saved. The corresponding match angle and scale are recorded separately as `match_rotation_deg` and `match_scale`.

Positive angles indicate counterclockwise appearance changes in the original image. This value is relative to the template, not an absolute body orientation after stabilization, and does not remove effects of actual deformation, occlusion, or camera projection.

### 6.6.3 Meaning of Mark offset

Recognition and annotation centers may differ. A template can cover a clear feature such as the head or a textured patch, while the final position lies at the body center or another agreed point.

Procedure:

1. Complete template sampling or accept a match in the current frame.
2. Click `Mark offset`. See [Video Ch. 2, Lesson 08 · 19:40](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=1180s).
3. Click the desired final recorded target center in the video.
4. Inspect the final box position, then run Auto.

If the displayed frame is not the frame sampled or recognized by the engine, the program requires a template to be set in that frame first, rather than calculating an offset from an unrelated old recognition position.

Offset X/Y can also be entered in Weights. Values apply to the active template; double-click the desired sample in Templates before modification if needed. Each template stores its own offset; changing one does not automatically rewrite all templates.

### 6.6.4 Offset Transformation

Let the template reference offset be `(dx, dy)`, recognized scale `s`, angle `θ`, and recognition center `(xr, yr)`. With the original image y-axis pointing downward:

$$
\begin{aligned}
\Delta x &= s \times (\cos\theta \times \mathrm{dx} + \sin\theta \times \mathrm{dy}) \\
\Delta y &= s \times (-\sin\theta \times \mathrm{dx} + \cos\theta \times \mathrm{dy}) \\
\text{Annotation center} &= (\mathrm{xr} + \Delta x,\; \mathrm{yr} + \Delta y)
\end{aligned}
$$

> **Example** The recognized feature center is `(100, 80)`, and the final body center is 12 px below it, giving offset `(0, 12)`. With no rotation and scale 1, the recorded position is approximately `(100, 92)`; at scale 1.2, the offset becomes 14.4 px; after 90° counterclockwise rotation, this reference downward offset points toward the right of the original image.

Changing an offset affects subsequent results from that template; when the engine position agrees with the current frame, it also updates the current pending box. It does not translate the entire generated trajectory. Use **Trajectory** Transform for whole-segment translation.

The offset changes the box center without independently defining final box dimensions. The initial Auto box still comes from the matched template's enclosing extent; use suitable template dimensions, Assist, or other box editing operations for a closer body fit.

> **Example · Locating the body center with a head template**

**Procedure:** **Capture** a head-feature template and click the body center with **Mark offset**; enable moderate Rotate/Scale ranges when pose changes require them. Assist refines using the offset box. Recheck the sample offset when adding a template from another frame.

**Effect:** Image matching uses the head while final x/y represents the agreed body position. The offset transforms with estimated pose, but a fixed offset vector cannot fully express body deformation or movement relative to the head.

## 6.7 Box Refinement with Assist

### 6.7.1 Shared Behavior

Assist is available for manual marks and accepted automatic marks. A position immediately creates an initial box, then refinement is attempted in the background; if refinement fails, the initial box is retained rather than deleting the point. See [Video Ch. 2, Lesson 06 · 16:10](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=970s).

All refinement results must pass local boundary checks:

- Keep the initially specified position inside the box; for a manual click at an image edge, also check the actual clicked position.
- Limit horizontal center displacement to `max(2 px, initial width / 2)` and vertical displacement to `max(2 px, initial height / 2)`.
- Limit width to `max(8 px, initial width × 2)` and height to `max(8 px, initial height × 2)`.
- Require valid coordinates and positive dimensions. A box crossing the image edge keeps the original tracking result.

> **Example** For an initial 10 × 8 px box, the permitted size limits are 20 × 16 px and the axis-wise center displacement limits are 5 px and 4 px. A nearby 60 × 40 px region detected by the model does not replace the initial box.

### 6.7.2 None

No image refinement is performed; the initial manual or template-matched box is retained. This suits tasks with fixed box definitions, blurred targets, or strict requirements on marking extent.

### 6.7.3 Edge

Analyzes similarly colored areas near the initial center and uses edge barriers to find a connected region containing the center, generating a candidate box from its bounds. The initial box is retained if the region is too small, too large, unreliable, or fails shared boundary checks. See [Video Ch. 2, Lesson 12 · 30:23](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=1823s).

Edge does not recognize semantic classes such as `bee` or `hornet`. Results may be rejected when target and background colors are similar, texture is broken, or edges are blurred; retaining the original box does not require repeated clicks.

### 6.7.4 YOLO

Uses the model, Device, Half, and other settings configured in **Inference** to perform inference on a local ROI through the external InferenceWorker. The model is loaded on demand and reused; full-video Inference does not need to be completed first.

Procedure:

1. Before starting a Tracking session, select a valid model and execution device in **Inference**.
2. Confirm that the target class agrees with the model class name; name comparison is case-insensitive.
3. Return to **Tracking** and set `Assist` to `YOLO`.
4. Mark manually or run Auto. Observe the initial box and subsequent refinement result.
5. If status messages report a missing model, missing class, device error, or inference failure, correct the configuration; the existing initial box is retained.

Local candidates are first restricted to the same class; among candidates containing the initial point, those with nearer centers are preferred. The final result must still pass shared boundary checks. ROI inference uses its own local configuration; do not assume that every full-video Inference parameter applies individually to Assist. The template matching **Score** threshold also does not control YOLO confidence.

YOLO supports devices available in the runtime; auto selects an available device in the inference environment and can use a GPU when CUDA is available. Half precision applies only on supported devices. Automatic template tracking itself still uses CPU/OpenCV; enabling GPU **YOLO Assist** does not turn template matching into a GPU algorithm.

### 6.7.5 Asynchrony and Result Validity

Refinement does not wait for the next user click and does not guarantee YOLO processing of every rapidly generated point. The queue retains one in-flight request and the latest waiting request; older waiting work may be replaced to prevent accumulating latency.

After remarking the same frame, pausing, navigating, changing Assist, Finish, or **Cancel**, invalid results cannot overwrite new positions or ended sessions. Accepted refinements are merged into the original point operation's local undo record without adding a separate point operation.

ROI assistance is temporarily unavailable during full-video **Inference**, but manual initial boxes can still be recorded; the assistance model can be prepared again after full-video inference ends. After changing the model, device, or precision, the next assistance request prepares a worker using the new configuration.

The external standalone InferenceWorker must support the **ROI** service interface. If an older standalone worker does not, the status line reports the issue and retains the initial box; this does not imply failure of the original manual mark.

## 6.8 Execution Speed and Rendering Settings

### 6.8.1 Speed and Rate

The bottom `Speed` control limits the actual displayed frame advancement rate of Auto and **Mouse guided**. For a nominal 25 FPS video, Speed = 1 advances at up to approximately 25 frames per second; Speed = 2 raises the limit to approximately 50 frames per second.

Rate displays a speed multiplier from actual frame progress over approximately the last 2 s and the nominal FPS. Text such as `0.99x (limit 1x)` is appended only when results actually wait for rate limiting; no limit is shown if recognition itself remains below the cap. Short-term Rate near startup, pauses, or seeking does not represent steady throughput.

When recognition is slower than the cap, execution continues frame by frame rather than skipping images to meet the playback multiplier. Frames with failed matches are still attempted if the stop policy permits continuation, but generate no valid automatic points.

### 6.8.2 Decode ahead and Match workers

**Decode ahead** decodes the next image while matching the current frame. It does not accept future results early or let template evolution bypass frame order. After a pause or manual correction, stale decoded images and matching results are invalidated.

**Match workers** evaluates multiple enabled templates in parallel. Independent template scoring can run concurrently, but predictor updates, winning template evolution, and frame-by-frame writing must follow tracking order. With only one template, increasing this value does not independently track multiple adjacent frames simultaneously.

For performance comparisons, use the same video segment, templates, search region, and pose settings, and test 1, 2, 4, or other worker counts separately. When Rate already reaches the **Speed** cap, the interface multiplier does not directly reveal additional computing capacity; also inspect `Decode wait` and `match` timings in the Rate hover information.

### 6.8.3 Performance Adjustment Order

1. Check whether Speed is already limiting execution.
2. Disable obsolete or irrelevant templates.
3. Reduce the search region while retaining sufficient motion coverage.
4. Enable rotation or scale searches only for actual appearance changes, and limit their ranges.
5. Compare actual timings with **Decode ahead** and **Match workers**. See [Video Ch. 2, Lesson 07 · 17:50](https://www.youtube.com/watch?v=TPZbQ-ElHCE&t=1070s).
6. Use suitable Trail before/after frame windows for long trajectories; enable the OpenGL gradient shader when needed.
7. Distinguish template matching, **YOLO Assist**, decoding, and rendering costs rather than judging bottlenecks solely by total CPU usage.

Reverse tracking usually requires more random seeking and may be slower than forward sequential decoding. Initial video indexing may also temporarily increase seek waits.

### 6.8.4 Overlay renderer and Gradient shader

Entry point: `Display → Overlay renderer → Gradient shader`.

A shader is a rendering program executed on a graphics device. Here it calculates gradient color, opacity, and line width from the temporal relationship between trajectory points and the current frame; it does not recognize targets.

| Rendering condition | Behavior |
| --- | --- |
| OpenGL with **Gradient shader** enabled and available | Playback, pending **Tracking** trails, and OpenGL video export share the gradient rendering path |
| **Gradient shader** disabled | Uses the existing trajectory rendering path |
| **Qt raster** | Uses Qt rendering without executing this OpenGL shader |
| wave line style | Supported directly by the OpenGL shader and by Qt/CPU paths; does not change trajectory coordinates |
| Shader compilation or configuration unavailable | Displays the fallback reason and continues with an existing rendering path |

Small sets of interactive elements such as Template/Search boxes, control handles, curve previews, and hover rings retain Qt rendering. **Annotation** boxes and trajectories use the existing Qt/OpenGL annotation backend. Enabling **Gradient shader** does not require CUDA or enable GPU template matching.

Trajectory color, opacity, and width during playback and export depend on the same display configuration. Preview backends are **Auto**, OpenGL, and **Qt raster**; export backends are **Auto**, OpenGL, and CPU. OpenGL export can use the shader, while CPU export does not. Exported trajectory graphics do not change the original annotation SQLite file.

Fallback after **Gradient shader** failure differs from handling an unavailable overall OpenGL annotation backend. The former can return to existing OpenGL rendering; the latter follows the **Overlay renderer** backend fallback procedure and may request confirmation to use **Qt raster**.

## 6.9 Status Messages and Corrective Actions

| Status message or symptom | Meaning | Corrective action |
| --- | --- | --- |
| `Open a video first.` | No valid video dimensions or path | Open a video and wait for the image to become available |
| `Enter a non-negative integer Track ID.` | ID is not a valid nonnegative integer | Check blanks, signs, decimals, or text; use **Use ID** again |
| `Class cannot be empty` | Session class is blank | Enter a class before starting |
| `Enable at least one template in Templates.` | All library templates are disabled | **Enable** required samples and return to running |
| `Set a template first.` | Session or template state required for automatic execution is not ready | Check the current target ID and its available templates; start a session and sample a template if needed, rather than assuming Finish/**Cancel** cleared the templates |
| `No match` | No usable image candidate | Inspect template texture, search region, boundaries, and pose ranges |
| Red **Score**, green **Margin** | Appearance score failed | Check template suitability for the current image instead of only enlarging the search region |
| Green **Score**, red **Margin** | Another position has a similarly high score | Inspect similar individuals, search region, and template library |
| `Candidate is outside the manual box.` | Retry result is too far from the manual correction | Retain the manual point and inspect templates and search center; do not treat a high score as identity confirmation |
| `Frame … already has this ID.` | An existing position is encountered in the automatic direction | Inspect the point and retain it, confirm overwriting for this run, enable Overwrite, or delete a range |
| `Navigation paused tracking; pending rows retained.` | Navigation paused execution without losing data | Check the current frame, then Resume or Finish |
| `Hold left mouse button near the target.` | Cursor/**Mouse guided** is waiting for guidance | Hold the left button near the target on the canvas or switch to another Search mode |
| `Start/End of video. Finish to commit.` | A video boundary has been reached | Inspect and Finish; the CSV has not been saved automatically |
| `Apply or discard the curve preview…` | A curve preview is unresolved | **Apply** or **Discard** before saving or switching to an operation requiring commitment |
| `Select a range containing at least two existing positions.` | Selected segment is insufficient to define a trajectory | Expand to include two existing points or add endpoints manually |
| `Enable Camera compensation…` | Stabilized-coordinate processing was requested but compensation is disabled | Configure **Camera** or clear Stabilized |
| Shader fallback text | Current rendering path or device conditions do not support the shader | Read status and hover reasons; continue with the fallback path or adjust **Overlay renderer** |
| Assist leaves the box unchanged | No valid refinement, or the result expired/failed boundary constraints | Inspect the initial box first; adjust Assist configuration only if needed |
| Low Rate without limit | Recognition, decoding, or display is below the **Speed** cap | Compare in the performance adjustment order instead of increasing **Speed** further |
| No template list after reopening | CSV did not save the image template library | **Capture** templates again in clear frames; existing annotations remain usable |

See [Trajectory editing](10_Trajectory_Operations.md) to reshape a committed track, or [Editing boxes, IDs and frame ranges](08_Edit_Operations.md) to correct its ID.
