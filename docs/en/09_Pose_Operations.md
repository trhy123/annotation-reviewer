# 9 Editing poses and keypoints

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## 9.1 Identifying instances and points

Each row represents an instance in one frame. The ID links the individual across frames. Point names identify its landmarks, including those in two-point, chain and branching skeletons. Check the ID in **Current frame** before choosing a landmark in **Edit → Pose**. See [Video Ch. 5, Lesson 01 · 00:04](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=4s).

![Fig 9-1](../figures/Fig_9-1_pose.png)\
*Fig 9-1 Two bees in one frame. Check the ID in the top right table and select a point in the lower right panel.*

**Read the overlay**　The large yellow ring marks selection. A small solid white ring marks manual input and a dashed ring marks interpolation. Confidence uses the stored per-node score. Placing, moving or swapping points clears their old scores. Other nodes can retain their scores. Changing an ID, toggling a lock or editing only a detection box leaves point scores intact. A blank score does not mean zero. Hover over the node selector for source, state and coordinates.

Point names, connections and directions describe the skeleton. For model output, check node order under **Inference → Model → Keypoint setup**. See Section 5.7 for tracking several points. For shared box, ID and scope rules see [Chapter 8](08_Edit_Operations.md).

## 9.2 Creating instances and copying points

**Create a pose from scratch**　**Pause** the video and open **Edit** → **Box**. Enter one ID or clear the selection for an available ID. Open the **Auto** list beside **Change position** and choose **Add / copy pose**. The list returns to the previous transform. **Edit** → **Pose** → **Add / copy** opens the same dialog. See [Video Ch. 5, Lesson 24 · 41:27](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=2487s).

1. Check the ID and frame and select **Empty pose**. Choose existing node names or enter unique comma-separated names such as `base,left_tip,right_tip,tail`. The order controls placement. Configure skeleton edges separately in the display style.
2. If this instance has no row on the frame, draw a box and click **Apply**. Canceling the drawing discards the pending node set. An existing plain box accepts an empty set directly.
3. In **Pose**, click each position in order. Use Missing or Occluded for unavailable points. Sequential entry ends after the last node. Use **Tracking** for point-only records.
4. For corrections, enable **Edit**. With **Move all** off, drag one point. Turn it on for a rigid translation. Coordinates outside the picture are retained. To replace an absent point, select its name and click the desired location. Check both names before a swap. A lock on either node prevents the swap.

**Copy across frames**　Choose **Copy previous**, **Copy next** or **Copy frame** in **Add / copy**. Previous and next search for the nearest pose record of the same ID. Check the translucent source preview or specify a frame. If either reference point is unavailable, alignment uses the box centers. Missing only protects manual absences, occlusions and locked nodes. Use **Selected point** or **Replace unlocked points** for replacement. The source and target must have the same set of node names. Undo copying separately from later adjustments.

## 9.3 Selecting, moving and swapping points

**Target and reference**　**Pause** and click a visible point on an **Edit** page to select the instance and node. Click the same point again to clear the node and retain the ID. Moving more than three widget pixels counts as a drag. Finish drawing, sequential placement, marker picking or a trajectory preview first. In **Box** or **Pose**, click inside the box away from a node to select the whole instance.

| **Target** | Effect |
| --- | --- |
| Both | Move points and box together, using the box center or a named point as Reference |
| **Point only** | Correct the named node. An existing detection box stays fixed. An automatic box follows its chosen nodes |
| **Box only** | **Edit** box geometry and keep all node coordinates |

**Change position**　With Both, Auto and Move translate the nodes by the change in box center. Auto skips node updates for size-only inputs. **Scale with box** also scales each offset from the center by the width and height ratios. Increasing width from 100 to 150 moves a point 20 pixels right of center to 30 pixels right of center. Scaling requires a positive initial width and height. Unlock fixed nodes or choose **Box only**. Selecting a transform for a plain detection does not add points. See [Video Ch. 5, Lesson 09 · 13:54](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=834s).

| Gesture | Expected change | If it fails |
| --- | --- | --- |
| Click the same point twice | **Select** the point, then keep just the ID | Click an empty part of the box to confirm the instance |
| In **Pose**, enable **Edit** and clear **Move all** | Drag one point | Check its name, lock and visibility |
| **Enable** **Move all** | Translate the group | **Undo** and check locked points |
| **Set** A and B in **Interpolate** and select points | Only eligible points in the chosen span change | Expand the endpoint table and compare names and coordinates |

**Swap two points** Swap two mislabeled points within an instance. Check adjacent frames so that a genuine turn is preserved.

## 9.4 Interpolating points

A and B share a header. Use **Target** for Box and pose, **Box only**, All keypoints or Selected keypoints. Missing only uses the nearest valid observations of each named point independently, including frames with complete boxes and partial poses. Point-only modes preserve existing detector boxes and can insert a point-only row in a gap. **Review** the counts before replacement. Manual A/B edits use the requested interval independently of automatic postprocessing duration limits.

**Interpolate between** defaults to off in pose projects. When enabled, eligible gaps after an ID merge also use named point interpolation. **Review** the counts of manual and locked points before choosing which instance to keep. See [Video Ch. 5, Lesson 10 · 14:50](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=890s).

For endpoint and overwrite rules see [Editing boxes, IDs and frame ranges](08_Edit_Operations.md). For tracking several points with templates see [Tracking and correcting tracks](05_Tracking_Operations.md).

To correct only the head in frame 4, use frames 3 and 5 as endpoints. Select **Points only**, expand the node table and check only `head`. Use **Replace** to overwrite an existing coordinate. Verify that the frame 4 box, thorax and abdomen have not moved.

![Fig 9-2](../figures/Fig_9-2_interpolate-one-node.png)\
*Fig 9-2 Check both endpoints and the selected node before interpolating.*

## 9.5 Locating and checking pose flags

Open **Edit → Pose** to see two bands below the timeline, aligned with Events. The first shows missing points, short axes and abrupt turns. The second shows multiple candidates, reselections and interpolation. Use the swatches in the list to identify flags. Selecting one type filters the bands and previous/next jumps together. Switching tabs hides these bands. See [Video Ch. 5, Lesson 21 · 31:37](https://www.youtube.com/watch?v=fH5uPhBIKCo&t=1897s).

**Missing point** is a review flag from inference postprocessing. With `pose_checks` enabled, **Previous / Next** shows the number of matching frames before and after the current frame. **All pose flags** counts each frame once. Navigation finds detected instances with an unavailable node or a score below `POSE_MIN_SCORE`. A completely undetected instance has no row to flag. Hover over a node name to inspect its state and score. A row can carry both multiple-candidate and missing-point flags. SLP import and manual tracking alone do not run these checks.

Compare frames on either side of a flag. Occlusion and turning can change the apparent direction. Only correct names or positions when the landmark is identifiable. Leave unobservable points missing.

Check identity continuity even when the pose flag count is zero. In this 300-frame clip every frame contains two animals. The lower bumblebee receives a new ID in each of frames 245–251. In **IDs**, find the single-frame tracks and step through frames 244–252 to check whether they belong to the same animal. See Chapter 8 for selection across time and merging.

![Fig 9-3](../figures/Fig_9-3_pose-id-spans.png)\
*Fig 9-3 Identify single-frame tracks by their spans and counts, then inspect them in the video.*
