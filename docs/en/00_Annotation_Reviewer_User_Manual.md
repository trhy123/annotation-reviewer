# Annotation Reviewer User Manual

# 0 Introduction

## 0.1 How to use this manual

[Download the latest version on SourceForge](https://annotation-reviewer.sourceforge.io/latest/) · [Video tutorial in English on YouTube](https://www.youtube.com/playlist?list=PLC6HEy3K8YdA)

Video links show the tutorial chapter, lesson and timestamp within the chapter. Follow a link to watch the relevant step. The tutorial follows a learning sequence. To find any of the 183 lessons by manual section, see the [video index](https://github.com/trhy123/annotation-reviewer/blob/main/docs/en/Video_Index.md).

Start with the files you have and the result you need. Use the table below or follow the [walkthrough in Appendix B](B_Review_Walkthrough.md).

![Fig 0-1](../figures/Fig_0-1_first-frame.png)\
*Fig 0-1 The playhead is on frame 15. The video is open on the left. The current-frame table at upper right is empty. Editing tools are below the table and the timeline runs across the bottom.*

**Bold** identifies interface controls. Arrows indicate a path through tabs or menus, such as **File → Clip**. Shortcuts, commands, filenames and field names appear in monospace.

| Starting point | Method | Chapters |
| --- | --- | --- |
| Video and a distinctive object | Mark positions manually or use automatic **Tracking** | 5–6 |
| A suitable detection or pose model | Run **Inference** to generate initial annotations | 3–4 |
| A few reliable positions with relatively smooth motion | Set endpoints with **Change position**, then **Interpolate** | 8–9 |
| A curved path that needs redrawing | Use **Trajectory → Draw** and check timing | 10 |
| External tracks or behavioral events | **Import** the data and align tracks or map events | 7, 15 |
| Distances or speeds | Define the plane, compensate for camera motion and verify distance and time scales | 13–14, 22 |

## 0.2 Guide by part

**Part I · Getting started**

- [1 · Opening, navigating and saving](01_Basic_Operations.md)
- [2 · Inspecting and selecting objects](02_Interface_and_Selection.md)

**Part II · Creating annotations**

- [3 · Model inference and batch jobs](03_Inference_Operations.md)
- [4 · Postprocessing and parameter tests](04_Inference_Postprocessing_Tests.md)
- [5 · Tracking and correcting tracks](05_Tracking_Operations.md)
- [6 · Template matching and tracking parameters](06_Tracking_Templates_and_Parameters.md)
- [7 · Importing and matching external data](07_Import_and_Match.md)

**Part III · Reviewing and recovering edits**

- [8 · Editing boxes, IDs and frame ranges](08_Edit_Operations.md)
- [9 · Editing poses and keypoints](09_Pose_Operations.md)
- [10 · Trajectory editing](10_Trajectory_Operations.md)
- [11 · Undo, history and recovery](11_Undo_and_Recovery.md)

**Part IV · Regions and calibration**

- [12 · Regions of interest (ROI)](12_ROI_Operations.md)
- [13 · Scale and spatial calibration](13_Scale_Operations.md)
- [14 · Camera motion compensation](14_Camera_Operations.md)

**Part V · Managing projects**

- [15 · Markers and events](15_Markers_and_Events_Operations.md)
- [16 · Boutlists, review and synchronization](16_Boutlists_and_Review.md)

**Part VI · Export and transfer**

- [17 · Exporting annotated videos](17_Annotated_Video_Export.md)
- [18 · Editing source videos and transferring annotations](18_Source_Video_Editing.md)
- [19 · Reproducible analysis and edit replay](19_Reproducible_Analysis_and_Replay.md)

**Part VII · Settings, interfaces and scientific analysis**

- [20 · Settings, performance and troubleshooting](20_Settings_and_Performance.md)
- [21 · Python API, MCP and AI assistance](21_Python_API_and_MCP.md)
- [22 · Output data and scientific analysis](22_Output_Data_Analysis_Guide.md)

**Appendices**

- [A · Glossary, shortcuts and data fields](A_Glossary_and_Shortcuts.md)
- [B · From video to verified edits](B_Review_Walkthrough.md)

## 0.3 Starting with a video

1. Open the video and verify the first and last images, resolution and frame count. If you already have annotations, check that they align with the video.
2. Choose how to obtain positions. Track an object manually or automatically, interpolate between marked frames, draw a path, run a model, or load existing results.
3. Inspect classes and positions in **Current frame**. Use **IDs** to locate gaps, duplicates and identity switches.
4. Correct errors with **Edit**, **Trajectory**, **Match**, or Tracking. Inspect the preview before confirming and committing.
5. For a moving camera, establish the reference with [Chapter 14](14_Camera_Operations.md), then calibrate lengths/angles using [Chapter 13](13_Scale_Operations.md). A fixed camera can use Scale directly.
6. Use [Chapter 15](15_Markers_and_Events_Operations.md) for reference markers and behavioral events. For batch review and synchronization see [Chapter 16](16_Boutlists_and_Review.md).
7. Check **History**, transitions at segment boundaries, and source fields, and save the results; reopen the file for spot checks.
8. Treat annotated video as a separate output. Verify display and encoding with a short clip before exporting the full video.
9. For analysis, verify timing, coordinates, identity, and missing observations in the saved annotations before computing and summarizing metrics. See the [Output Data Analysis Guide](22_Output_Data_Analysis_Guide.md).

## 0.4 Shared Conventions

- **Video** images are numbered from 1; ranges include both endpoints. `100-110` contains 11 frames.
- The original image origin is at the upper left, with X increasing to the right and Y downward; box x/y specify the center, and w/h specify dimensions.
- View zoom does not change original coordinates; Camera and Scale provide separate coordinate and measurement transformations.
- **Display**, candidates, preview, commit, and saving to disk are distinct states.
- Hover over labels for explanations and over input fields to view their current contents; buttons and checkboxes describe their actions.
- Percentage match scores, model confidence, geometric residuals, and position sources are different measures.
- Interpolation, smoothing, redistribution, and position holding rely on assumptions. Visually smooth results alone do not establish more accurate reconstruction of actual motion.
- Save original videos, inference outputs, and manually reviewed results separately. Recovery snapshots support recovery and do not replace formal results.

## 0.5 Troubleshooting by task

| Task | Main chapters |
| --- | --- |
| Find missed-detection segments or locate outliers | [2](02_Interface_and_Selection.md), [8](08_Edit_Operations.md), [10](10_Trajectory_Operations.md) |
| A stationary target reappears under a different ID | [8](08_Edit_Operations.md) |
| Two targets exchange **IDs** after crossing | [8](08_Edit_Operations.md), [7](07_Import_and_Match.md) |
| An entire segment has no boxes and requires manual or template-based trajectory completion | [5](05_Tracking_Operations.md), [8](08_Edit_Operations.md) |
| A curved trajectory has incorrect positions, jitter, or unreasonable speed allocation | [10](10_Trajectory_Operations.md) |
| Detection boxes remain present but identities change frequently | [3](03_Inference_Operations.md), [4](04_Inference_Postprocessing_Tests.md), [6](06_Tracking_Templates_and_Parameters.md) |
| **Camera** movement or image/annotation correspondence problems | [1](01_Basic_Operations.md), [14](14_Camera_Operations.md) |
| Pixel-to-centimeter conversion and perspective variation | [13](13_Scale_Operations.md) |
| **Events**, capture participants, and left truncation | [15](15_Markers_and_Events_Operations.md) |
| Unexpected exit, operating errors, or comparison of alternatives | [11](11_Undo_and_Recovery.md) |
| Quickly open multiple bouts and write back changes | [16](16_Boutlists_and_Review.md) |
| Playback, tracking, or export performance | [20](20_Settings_and_Performance.md) |
| **Export** a **Script** package, replay commands or saves, or verify results | [19](19_Reproducible_Analysis_and_Replay.md), [22](22_Output_Data_Analysis_Guide.md) |
| Use the assistant or an external MCP client to inspect the canvas and unsaved changes and operate Reviewer | [21](21_Python_API_and_MCP.md) |
| Preprocess trajectories, calculate motion and spatial metrics, or structure an analysis project | [22](22_Output_Data_Analysis_Guide.md) |
