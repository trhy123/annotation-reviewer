# 17 Exporting annotated videos

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

Use **File → Export** to render overlays onto a video. To edit the source or transfer editable annotations, see [Editing source videos and transferring annotations](18_Source_Video_Editing.md).

## 17.1 Parameters

| Setting | Meaning |
| --- | --- |
| **Export Range** | Inclusive frame range; supports `1-2990`, `-2990`, and `1-` |
| **From Start to End** | Includes the analysis intervals in **Markers** and their endpoints, skipping the gaps between intervals. Unchecking restores the manual range |
| **Picture range** | **Left X** is the selection's left-edge horizontal coordinate and Top Y its top-edge vertical coordinate, both in pixels relative to the top-left corner of the complete output canvas; W/H is the selection width/height. Defaults to the full image; uses expanded-canvas coordinates when **Fixed canvas** is enabled |
| **Select area** | Draws and adjusts the export region on the main image; click again to finish. The dark masked area is excluded from output |
| FFmpeg / **Browse** | Specifies an FFmpeg executable with the required encoders |
| Encoder | **Video** encoder, such as libx264 or an available hardware encoder |
| Preset | **Speed** versus compression-efficiency tradeoff for the selected encoder |
| Quality | Enter a value for the selected encoder. CRF for libx264 and libx265 and CQ for NVENC accept decimals such as 18.5. QSV uses integers |
| **Video timing** | **Source timing** preserves decoded-picture timing; **Constant frame rate** (CFR) produces a uniform rate |
| **Speed** / **Output FPS** | Playback speed and output picture rate; see §17.3 |
| **Output scan** | Progressive (default) or **Keep source fields** |
| Audio | Include source audio for the selected intervals |
| **Normalize loudness** | **Apply** export-only loudness normalization, off by default |
| **Render workers** | CPU worker parallelism for exporting **Overlay**, not inference parallelism for **Inference** |

## 17.2 Export Procedure and Checks

See §17.3 for timing and speed; source timing is not a constant-frame-rate conversion.

With an annotation file alone, Export uses a black background and draws the selected boxes, trails, and HUD. It uses the stored resolution or the annotation canvas size, with the stored frame rate or 25 fps as the basis for Speed. **Frame** ranges and cropping are available.

1. Save working annotations and configure the boxes, **IDs**, trail, Axis, Scale/grid, and **Camera compensation** to display.
2. In **File**, click **Export** to open the nonmodal **Export settings** window. Check the time range, picture range and encoding. On **File**, use the wheel over a description below a field to scroll horizontally. Select text and press Ctrl+C to copy it. See [Video Ch. 7, Lesson 16 · 25:15](https://www.youtube.com/watch?v=GOuwlBghwIk&t=1515s).
3. For cropping, click **Select area** and drag on the image to create a selection; drag edge or corner handles to resize, or drag inside the selection to move it. Click **Select area** again to finish. The **File** page shows a selection preview, and a red band below the progress bar marks the export time range. After confirming **Export**, select an output file and view completion or failure information in the separate progress window.
4. Check output resolution, source-picture identity, PTS, duration, field order, audio, colors, trail direction, text and compensated canvas.
5. Export the complete range only after confirmation.

**Save** in **Export settings** remembers the encoding settings, speed and audio choice. The range and picture selection belong to this video. Save the annotation SQLite with **Compact save** unchecked or partly checked to restore them when reopening the project. Switching videos clears the selection. A specified output frame rate lasts for this video session. **Export** uses the current values once and leaves the saved defaults unchanged.

Export follows the **Overlay renderer** in **Display**. The picture range crops the composed canvas, then the HUD is laid out inside the crop. With **Fixed canvas**, set rotation and rectification before selecting the range. W smaller than H produces portrait output with square pixels. YUV 4:2:0 pads an odd width or height by one pixel on the right or bottom.

Open **File** to preview overlays in output pixels. Text, stroke widths and line patterns zoom with the picture. **HUD items** use the **Picture range** crop or the full picture if there is no crop. Finish selecting the crop, then drag a HUD item with the left mouse button to adjust its export position. Leaving File restores the review layout. Choose **Display → HUD → Reset export positions** to restore automatic placement by position and priority.

Canceling export does not undo annotation edits, but intermediate output from a canceled export must not be treated as a successful file. The video encoder and **Overlay** rendering backend operate separately: using a hardware encoder does not imply that boxes and trajectories are rendered by the GPU.

An export configured for NVENC tests hardware encoding before rendering. Windows tries D3D11 upload first. If NVENC cannot start, the export uses libx264 and the progress window shows the fallback.

| Control | What to do and check |
| --- | --- |
| **Export annotated video**, **Show in Explorer** | Wait for export to finish, locate the file and check the first and last pictures, overlays and audio. |

Export 45 frames first. Pause the result at the first and last frames to check the expected annotations, region boundaries and masks. Play the middle to check motion speed.

![Fig 17-1](../figures/Fig_17-1_guide-export-short.png)\
*Fig 17-1 Check scan mode, playback speed and the output area on a short export.*

Open the exported clip. Check the first and last frames, then check audio synchronization.

## 17.3 Timeline, speed, FPS and scan mode

**Choose the purpose first:** select **Source timing** to retain the original rhythm; select **Constant frame rate** (CFR) only when a uniform output picture rate is required. Speed takes priority over FPS.

- **Source timing** keeps the selected decoded pictures and their corresponding annotations. Within a range, the output PTS interval is the source interval divided by **Speed**, retaining VFR variations. Unselected gaps are omitted between ranges. **Output FPS** is a read-only reference derived from input picture rate and speed, not a requirement that each VFR segment have that rate.
- Editing Speed in the export window leaves preview speed unchanged. In CFR mode, setting **Output FPS** first adjusts speed. Set Speed first to keep it fixed when lowering FPS and sample whole pictures with their annotations. Settings that require synthesized frames are unavailable.
- **Normalize loudness** processes the combined track once after trimming, speed changes and concatenation, then restores the sample rate and aligns duration. Defaults are −24 LUFS, 7 LU range and −1 dBTP. Save remembers these values. Preview audio is unchanged. Measured loudness may differ from the single-pass target.
- **Audio** includes an available audio stream at the selected speed and intervals. Annotation-only export has no source audio, fields or source timestamps.

**50i does not mean 50 complete progressive pictures/s.** It has 50 interlaced fields per second, ordinarily 25 decoded pictures/s; 50p has 50 complete progressive pictures/s. Check the decoded picture rate on **File**, e.g. 25 fps (50i), not a nominal field rate in the container. Progressive (default) preserves the first field and reconstructs missing lines, producing one progressive picture for each decoded source picture with the same annotation ID. For a 25-picture/s 50i source, 1× produces 25p and 2× produces 50p (the same source samples played twice as fast, not interpolation or recovery of the second field). See [Video Ch. 7, Lesson 22 · 34:14](https://www.youtube.com/watch?v=GOuwlBghwIk&t=2054s).

**Keep source fields** requires compatible field order, encoder and crop. Current constraints include libx264, no expanded canvas, even crop top and crop height divisible by four. For an interlaced source identified in **File** → **Video**, **Export settings** checks these options before starting the job. Choose Progressive or adjust the encoder and crop if the check fails. The exporter checks the actual field order in the selected ranges.

**Verify:** first export a short section with movement, keyframes and audio if available. Check source-picture IDs against boxes, tracks and manual points, and inspect output timestamps, duration and `.timing.json`. Check VFR intervals, not just average FPS; separately test audio synchronization, the last picture duration and joining disjoint ranges. Historical annotation-only timebases may be unreliable; see [Chapter 22](22_Output_Data_Analysis_Guide.md). Preview speed is not the scientific timebase.
