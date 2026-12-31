# 12 Regions of interest (ROI)

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## 12.1 How regions combine

Use **Calibrate → ROI** to define where inference and tracking may accept objects. The allowed area is the union of all inclusions minus all exclusions. With no inclusions, start with the entire frame. Existing annotations retain their positions and can still be edited outside the ROI.

| Control | Effect | Check |
| --- | --- | --- |
| **Enable** | Activates region rules | Check detections close to the boundary |
| **Show** | Controls the overlay | Inspect outlines and shading on another tab |
| **Mask input** | Changes pixels passed to the model | Compare the same edge object with the mask on and off |

## 12.2 Drawing and editing

Choose a **Shape**. Select **Exclude** first to remove a distracting area. Click **Draw ROI** and drag on the image for a rectangle or circle. For polygons, click each vertex and right-click to finish. Use the number in **Region** to locate a shape and check its boundary. See [Video Ch. 5, Lesson 13 · 18:40](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=1120s).

| Control | What to do and check |
| --- | --- |
| **Draw ROI**, **ROI search settings**, **Shape properties** | Draw a region or adjust the search first. Verify inclusion or exclusion, size and position, then inspect a boundary case in another frame. |
| **Input mask settings**, **Export ROI**, **Import ROI** | Preview input masking. Export and reimport the regions for the same video and verify outlines, exclusions and the mask. |
| **Remove shape**, **Clear ROI** | Remove one region by its number. Export reusable settings before clearing all regions. |

## 12.3 Finding contours and adjusting candidates

Set **Shape**, **Count** and **Scale** in **Calibrate → ROI**, then click **Find**. Scale applies only to new results about their centers or polygon centroids. Use 100% for the detected size, 90% to shrink lengths by 10%, or 110% to enlarge them by 10%. Static search uses a median background from five evenly spaced frames by default. Circles and rings use circle detection, with the inner radius set by the percentage control. Other shapes use contours. Check the outlines, particularly around concentric rims. Apply **Find per video** to selected batch jobs to find independent inclusion regions with the current settings. Insufficient matches fail that job. Use the boutlist or template for known boundaries. See [Video Ch. 5, Lesson 11 · 15:56](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=956s).

**Search settings** accepts 1 to 31 samples. Higher sensitivity admits weaker edges and can add false positives. Set limits in source pixels or as percentages of the shorter image dimension. Zero selects automatic limits. Use the outside diameter for circles and rings, long and short side lengths for rectangles, axis lengths for ellipses, and bounding dimensions for other outlines. Scale applies after filtering. Sort by fit, size in either direction, or proximity to the normalized centers of existing included shapes of the same type. Without a matching shape, proximity uses fit.

Find previews the result. Pick a numbered slot in the bottom row. Its outline is yellow and other slots are blue. Tab cycles alternatives. Enter appends the previewed set to the current regions. Esc discards the preview. Remove obsolete regions before replacing them. Batch jobs take the top requested number automatically. Reapply the settings to selected jobs after changes.

![Fig 12-1](../figures/Fig_12-1_guide-roi-circle-preview.png)\
*Fig 12-1 Compare the left, right and bottom of each candidate circle with the inner wall before accepting it.*

## 12.4 Moving regions and sampling

For a moving boundary, enable **Follow moving shapes** in the search settings and choose the outline in the first frame. **Auto** checks five evenly spaced positions including both ends, then recursively checks midpoints only where motion is significant or uncertain. **Motion** that returns to the original position between samples can go undetected. See [Video Ch. 5, Lesson 16 · 22:45](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=1365s).

Check whether the boundary itself changes position. Keep the region fixed when only the animal moves. Enable **Follow moving shapes** for a moving arena. If it can move and return between samples, use a shorter interval to catch brief shifts.

![Fig 12-2](../figures/Fig_12-2_roi-moving-search.png)\
*Fig 12-2 Background samples and the interval for checking boundary motion are separate settings.*

Sampling detects changes. Inspect intervening frames during motion as well. If the outline leaves the wall, check the two region keyframes bracketing that frame.

![Fig 12-3](../figures/Fig_12-3_moving-roi.png)\
*Fig 12-3 Frames 1 and 91 use the same crop. Use the fixed background to check how the circle follows the inner rim.*

## 12.5 Filtering, input masks and export

- **Show** off displays regions only on the **ROI** tab. Partial shows numbered outlines everywhere. Checked adds shading. **Enable** controls filtering independently.
- **Mask input** turns excluded pixels black before model inference. Changes require fresh inference. See [Video Ch. 5, Lesson 15 · 21:04](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=1264s).
- Filter by box center or a skeleton point. Missing, occluded and low-confidence points (below 0.5) fall back to the center. **Fit box** keeps automatic boxes centered inside the region, shrinking crossing boxes and clipping at the image edge. Raw predictions, keypoints and manual annotations stay unchanged.

**ROI check before export.** In **Calibrate** → **ROI**, clear **Show** to omit regions, use the middle state for numbered outlines or check it fully to include shading. With **Mask input**, the full state uses the input fill. **Enable** controls inference and tracking independently. Switch away from the **ROI** page to check the result without drawing guides.

![Fig 12-4](../figures/Fig_12-4_guide-roi-fill.png)\
*Fig 12-4 When changing the fill, inspect contrast between the mask and animals near the wall.*

## 12.6 Saving and reusing regions in a batch

Regions can be recalled by video fingerprint or exported to a separate `.roi.json` file. Check dimensions, region numbers and inclusion or exclusion rules. Verify each video when cameras or arenas differ. See [Model inference and batch jobs](03_Inference_Operations.md) for batch setup and errors. See [Video Ch. 5, Lesson 12 · 17:29](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=1049s).

For single-video and batch inference see [Chapter 3](03_Inference_Operations.md). For loading video and region files from a boutlist see [Chapter 16](16_Boutlists_and_Review.md).
