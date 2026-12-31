# 18 Editing source videos and transferring annotations

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## 18.1 Source files

Open a video and choose **File → Clip**. The current video supplies the source. Save any annotations you want to transfer, then choose a new output path. Video-only editing works without an annotation project. Existing destinations are protected.

## 18.2 Trim / Crop

1. **Area** above the preview controls pixels. **Time** below the timeline controls frames. Edit entry 1 first, use the plus button to add more, and select an entry by number. The minus button removes the active entry. Removing the last entry restores the whole picture or timeline. A full-size keep entry already includes any smaller keep entries.
2. Enter inclusive source frame numbers, use **Set start** and **Set end** at the playhead, or drag the pointers below the timeline. The editor merges green ranges and subtracts red ones, preserving source order without duplicating overlapping frames. Keeping 1–100 and 151–200 while removing 40–49 produces 140 frames. With removal ranges alone, the starting selection is the whole video. See [Video Ch. 7, Lesson 17 · 26:09](https://www.youtube.com/watch?v=GOuwlBghwIk&t=1569s).
3. Green rectangles keep pixels and red rectangles exclude them. Drag corners or side handles to resize, drag inside to move, or drag outside to redraw. Drag directly on the full picture for the first selection. Both this tool and **Export settings → Select area** snap within about seven screen pixels of a picture edge. Hold Alt to bypass snapping. X and Y start at the top left of the source in pixels. W and H specify size. **Full frame** resets only the active area.
4. The editor combines all keep areas, defaulting to the entire picture, then subtracts exclusions. A rectangular remainder gives an exact crop, such as after excluding a full-height strip. For holes or separate islands, the editor preserves spacing and paints hidden pixels black inside the bounding rectangle of the keep areas. The same selection applies to all retained frames. Check the output frame count, dimensions and mask status at the bottom.
5. Press Space to play or pause and R to reverse. Scroll to step through frames, Ctrl-scroll to zoom and middle-drag to pan. **Keyframe copy** works for one kept interval without a picture crop. Its first frame and the frame after its end must be keyframes, with end of file also allowed. Other edits use re-encoding.
6. Check **Include saved annotations** to write a new SQLite project. Removed frames lose their annotations. Retained frames are renumbered. An instance survives if its box intersects a visible area or a point remains visible. Coordinates shift with the new origin, including points outside a partially visible box. A mask alone preserves coordinates. Black pixels do not erase all associated metadata.

If a keyframe copy fails the frame count or timestamp check, clear **Keyframe copy** and retry. Keep the vertical origin and height even for interlaced footage.

![Fig 18-1](../figures/Fig_18-1_guide-crop-exclusions.png)\
*Fig 18-1 An internal exclusion creates a black hole inside the retained rectangle.*

## 18.3 Output files and frame mapping

The companion `.frames.json` stores input paths and fingerprints, segments, selections, dimensions and timing. The first entry of `old_frames` represents output frame 1. Its value is a one-based source frame number or `null` for an unconfirmed correspondence. Keep this file for auditing. Normal playback works without it. Verify any experimental timing warnings before calculating speed or duration.

> **Example · Combining inclusions and exclusions**

Keeping frames 1–20 and 16–30 and removing 11–15 produces one video containing 1–10 followed by 16–30. Two disjoint rectangles retain their positions in one picture, with black gaps. A single remaining rectangle is cropped to its edges.

Check frame numbers and coordinates separately. Use the frame map to find the source frame, then subtract the crop origin. A fully retained box centered at (140, 90) moves to (40, 60) for a crop starting at (100, 30). Black fill inside the crop leaves the origin unchanged.

![Fig 18-2](../figures/Fig_18-2_frame-map.png)\
*Fig 18-2 After removing source frames 11 through 15, output frames 10 and 11 map to source frames 10 and 16.*

## 18.4 Replace and frame alignment

1. Choose a replacement with the same dimensions. Both views share a single frame ruler. The orange upper half represents the source on the left. The teal lower half represents the target on the right. Lengths show frame counts and the offset sets their relative positions. Drag either half to seek in that video. This page saves aligned annotations to a new SQLite file. Both videos, the original database and the **Boutlist** remain unchanged. Trim and crop selections apply only on their own page.
2. **Link frames** starts enabled. To align manually, unlink the frames, select a distinctive source picture and move the target near its estimated match. Relink to adopt the difference between the two frame numbers. Alternatively, use **Find match**. **Frames before/after** defaults to 0 for the full file. Enter 150 to search the current target frame and up to 150 frames on each side. The progress bar counts checked frames. Press `Esc` or **Stop** to cancel. See [Video Ch. 7, Lesson 18 · 27:23](https://www.youtube.com/watch?v=GOuwlBghwIk&t=1643s).
3. Matching compares horizontal and vertical grayscale gradients at 128 × 96. The candidate with the lowest mean absolute difference sets the offset and relinks the views. **Frame offset** equals the target frame number minus the source frame number. If source 455 matches target 86995, offset 86540 maps source 1 to target 86541.
4. Inspect the beginning, middle and end side by side or in split overlay. Linking views affects pan and zoom only. Repeated scenes can look identical. Dropped or duplicated frames, resampling and spatial crops can invalidate a fixed correspondence. Save the source annotations first. Keep **Link frames** on and choose a new SQLite path with **Save as**. Only aligned frames inherit annotations. Other target frames stay empty. Reopen **Clip** if the source changed. Click the saved path to locate the file.

Source frame 241 matches replacement frame 86,781. Add 86,540 to the source frame number. Check that source frames 1 and 482 match target frames 86,541 and 87,022. Different offsets at the two ends suggest dropped frames or resampling.

![Fig 18-3](../figures/Fig_18-3_replace-pair-middle.png)\
*Fig 18-3 Align near the middle, then verify the offset at both ends.*
