# Track implementation architecture

## GUI boundary

All Track widgets, layout, tooltips and visual interactions live in visualize_annotation_reviewer.py. _build_tracking_panel creates Auto / Templates / Match weights tabs with a shared ID, class, Assist, manual-size and one-line status header. Finish, Cancel and the unified Start/Run/Pause/Resume button sit alongside the subtabs. The public Trajectory page belongs to Edit between Swap and Scale. TrackingCanvasInteraction handles source-coordinate dragging, cross-page trajectory picking, and Alt+click manual takeover. Ctrl+click remains normal selection. tracking_ui.py is removed.

TrackingController coordinates the panel, pending buffer and asynchronous workers. Matcher, predictor, geometry and buffer modules are independent of widget layout. The controller remains Qt-aware for signals/timers and GUI-thread application of results; backend workers do not create widgets.

## Coordinates and rendering

Matching/template extraction always use decoded raw source frames. Canvas input uses the existing inverse display transform; expanded-canvas padding is rejected instead of clamped into false edge annotations. Boxes/handles use the existing forward transform including camera rotation/scale and user zoom. tracking_geometry.drag_box implements source-coordinate XYWH / XY / WH edits. Search boxes use offsets relative to prediction, accepted position or cursor; Fixed retains an absolute source-coordinate center.

The active Track ID is selected in existing display infrastructure. Pending/original points are merged by buffer token/version. TrackingCanvasInteraction caches vectorized Catmull–Rom geometry and batches quantized Display styles. Limited trails only prepare nearby frames. A transient FrameOverlayPacket uses the existing GlOverlayRenderer for draft boxes, diagonals and trails; Qt fallback builds QPainterPaths lazily. Search/template editing, curve handles and the 10 px hover ring are Qt interactive overlays. Both paths hide superseded base rows using hidden_track_ids, with the pending buffer version included in packet generation. The packet frame-cache key keeps its existing frame-field position. The source-to-widget transform remains live for camera motion/zoom. tracking_trails retains the legacy style path for wave rendering. Show trail mirrors Display's Trail before checkbox; its range/style applies to pending points. Original trails for the buffered ID are suppressed to avoid duplicates. After commit normal session overlays render it; Cancel restores selection.

## Session and worker boundaries

One pending row per frame/track avoids DataFrame/index/history rebuilds per click. Commit creates one tracking_session command with added, modified and removed row snapshots. Existing rows retain UID/binding provenance; new rows do not inherit unrelated metadata. Undo/redo use existing replay including video-only sessions with an empty base.

Track ID is an integer text field. Existing ID reuse requires confirmation; accepted same-frame rows replace old boxes and retain other frames. Refusal clears the field. Input remains exact within numeric storage limits rather than an arbitrary dropdown range.

The worker owns its decoder, performs small-ROI OpenCV matching and returns generation-tagged results. Only the GUI thread changes session/pending data. Release, leave, cancellation, timeline press, navigation and data replacement invalidate stale results. Run Auto/Pause is one checkable button. Navigation preserves pending data but requires explicit restart. Save/load/top-level tab changes finish the buffer before the existing action proceeds.

## Detection boundary and limitations

Detection remains a separate process (detection_worker.py); the GUI does not import Torch/YOLO. Its --roi-server mode loads one model for serial newline-delimited JSON requests. tracking/yolo_roi.py decodes source frames and chooses nearby detections of the requested class. tracking/yolo_client.py manages Qt IPC, startup/inference timeouts, cancellation, one running request and one latest waiting request. Manual fixed boxes and next-frame display precede submission; failure/no match retains them. Switching model/device/precision restarts this worker asynchronously.

The ROI mode is mutually exclusive with full-video detection, including batch launches. start_detection_process creates the normal process but defers its launch until the ROI process exits; pending jobs also block new ROI workers. This avoids loading an extra model alongside the existing detection pipeline without a broad rewrite of the batch scheduler. Models remain reusable across manual sessions. Source and packaged modes use the existing worker/runtime resolver; an older compiled worker must be rebuilt for the new argument.

Result acceptance checks session generation, buffer token, frame revision and active assist type. Frame revisions are monotonic counters, not Python object identities. Both worker queues drop superseded work. Accepted YOLO results carry position_source=yolo_assist and assist_confidence, schedule recovery and participate in the same tracking_session Undo/Redo command and CSV export. Changing a previously refined frame clears stale confidence metadata.

YOLO uses the requested Detection device, with auto resolving to CUDA when available and CPU otherwise (MPS is supported on compatible hosts). The ROI protocol reports the configured device and the model's actual device after inference. CUDA/FP16 inference has been exercised with the installed model on this host's RTX 5090. Template matching remains CPU/OpenCV work in TrackingWorker; accepted template boxes separately request the common asynchronous Assist service.

## Rotation and scale template search

TrackingSettings adds opt-in rotation_range (degrees) and scale_range (fraction). The existing translation matcher remains the exact default path. The pose matcher samples a bounded bank of keyframe-relative rotations/scales, with coarse spacing at most 10 degrees / 0.1 scale and half-step local refinement. At the maximum UI ranges the coarse bank has at most 37 × 17 entries plus at most eight local refinements. Broad ranges can be substantially slower and remain asynchronous.

Variants rotate/scale about the canonical pixel center. An eroded valid-support mask excludes transformed padding and interpolation/gradient boundaries. Masked normalized correlation supplies luminance/gradient candidates; final scoring uses the existing adjustable color, edge and motion terms. Nonfinite correlation values are suppressed. Runner-up scoring excludes nearby variants of the same spatial target across the whole bank, so Margin still measures ambiguity between locations.

Accepted results update an axis-aligned source-coordinate bounding box and record match_rotation_deg / match_scale. Evolution inverse-warps the source frame into canonical keyframe dimensions before blending and tethering; sizes and rotations do not compound over frames. Each keyframe owns its own reference; setting a different-frame keyframe adds a sample, and same-frame capture replaces that sample only. Rejected results do not update the template, box or predictor. A manual correction clears stale pose metadata.

The pose search does not modify display stabilization, Expanded motion canvas transforms or the CSV bounding-box schema. The displayed cyan box is the transformed template's axis-aligned extent. Angle metadata is relative to the raw-video keyframe, not an absolute camera-compensated body orientation. Long sessions remain buffered until Finish/Cancel or an existing commit boundary; decoding performance depends on codec.

## Multi-template execution and pacing

TrackingEngine owns a session-local list of template samples (source frame, canonical original/evolving images, recognition box and canonical mark offset). All samples share a search prediction. The winning location is accepted against score and spatial ambiguity across samples. Only the winning template evolves. The worker deep-copies accepted engine state before processing, so canceled results cannot evolve the bank. Pose-enabled banks use a persistent four-thread executor; cheap translation banks stay serial following local measurements. Constant search windows have zero correlation rather than numerical runner-up artifacts; candidate maps are rounded before suppression to stabilize float ties.

The controller submits at most one match, then holds an early result until playback_interval_sec has elapsed since the previous display. A 5 ms timer releases it; late results display immediately and never skip frames. The measured recent rate is reported separately. Pause/navigation invalidate both queued display results and worker generations.

Before decoding each next frame, Auto checks pending and original rows for this ID. Occupancy pauses without writing; explicit resume can authorize overwrite until pause, or the common checkbox bypasses the prompt. TrackingBuffer.command removes all old same-ID rows in an edited frame and writes one replacement while retaining UID/provenance from the first original row.

## Mark offsets and curve edits

Recognized feature coordinates and final annotation centers are separate. Each sample stores an XY offset in canonical coordinates. OpenCV's image-coordinate rotation/scale transforms that vector before output; prediction remains on the recognized feature. Quick correction inverts the offset to reset the feature predictor without recapturing templates. Manual/Auto/Guided all submit the final marked box to the same asynchronous Assist path.

trajectory_edit.py contains GUI-independent curve/hit geometry. CurvePreview snapshots existing rows and keeps frame-keyed anchors with independent incoming/outgoing handles. Cubic or piecewise-linear interpolation is parameterized by frame time; gaps remain gaps. Preview never mutates session or pending rows. Apply first commits any preexisting pending session, then creates a separate tracking_session command for curve positions, retaining sizes/classes and normalizing boundaries. Discard performs no data mutation. Undo/redo use normal session replay. All handles, preview drawing and pick/edit gestures remain in visualize_annotation_reviewer.py.

The buffer version invalidates geometry on writes and accepted asynchronous refinement. Picking uses source-to-screen geometry with screen-pixel tolerance and a temporal tie break at crossings. Alt+click cancels in-flight inference, enters the same continuous manual path, resets prediction/search around the correction, and retains templates. Auto resumes explicitly. Ordinary trajectory picking is public and has no required modifier. Active previews block save/commit until explicitly applied/discarded. Template banks and unapplied previews are not persisted across Finish/Cancel/restart; accepted annotation rows remain covered by normal recovery.

## Verification scope

Tests cover matching, asynchronous interruption, manual/auto buffer semantics, ID collisions, controls, visual resize, camera transforms, expanded-canvas padding, selected-ID trail settings and synthetic-video Expanded motion canvas workflows with CSV and undo/redo checks. Pose tests additionally cover rotation, scale, combined and wide-range search, padding masks, duplicate targets, canonical evolution, tether, keyframe reset, rejection and pose metadata. ROI tests cover class/seed selection, clipping, decoder/model reuse, actual QProcess IPC, latest-only scheduling, worker failures, full-detection handoff/cancel and refined CSV/recovery/undo. The installed YOLO model is additionally smoke-tested in the real external worker on CPU and CUDA/FP16 with synthetic video. Existing scale changes are preserved and checked separately. Qt offscreen/synthetic checks do not measure accuracy on actual insect video or replace mpv/OpenGL interaction tests.


## Lightweight local history and bounded refinement

TrackingBuffer stores per-frame before/after row dictionaries and deletion flags. Undo/redo restores only the touched frame and increments its revision, so stale Assist results cannot revive it. Assist amends the original action rather than appending another action. There is no full DataFrame copy or persistence per Track step. Continuous Change position journals only touched rows and manual coordinates; redraw/seek is deferred, and the original History is materialized on commit. Recovery persists effective annotations, not the transient local undo stack.

Assist results must contain the seed point (and the actual manual click when image-edge clipping moved the seed center), stay within half a seed dimension per axis, and remain at most twice the seed dimensions, with small-pixel allowances. Manual and Auto share this validation. Template enabled flags are independent of list selection and excluded samples never enter the matcher. UI percentages are divided by 100 at the controller boundary; Score and Margin use >= in both acceptance and live colors. The speed-cap suffix is shown only for an early result actually held by the display timer.

In addition to automated unit and synthetic-video checks, the unified revision was exercised using a native Windows OpenGL context and framebuffer. Draft-center pixels were verified in identity and rotated expanded transforms. This validates the rendering path, not accuracy on a particular insect video. Long-trail timings and UI captures accompany the local delivery report.
