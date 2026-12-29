from __future__ import annotations


APP_ICON_FILENAME = "AnnotationReviewerIcon.ico"


APP_USER_MODEL_ID = "AnnotationReviewer.AnnotationReviewer"


OBSOLETE_REVIEWER_METADATA_COLUMN = "annotation_reviewer_metadata"


REVIEWER_METADATA_COLUMN = "info_points"


INFO_EVENTS_COLUMN = "info_events"


SCALE_CALIBRATION_COLUMN = "scale_calibration"


# Shared code fallbacks. Platform INI templates and existing user settings win.
PERFORMANCE_DEFAULTS = {
    "decoder/threads": 4,
    "inference/ffmpeg_threads": 4,
    "inference/predict_workers": 2,
    "inference/yolo_batch_size": 8,
    "playback/decode_queue_frames": 48,
    "playback/decode_buffer_frames": 64,
    "display/idle_layer_cache_mb": 128,
    "display/overlay_packet_cache_mib": 128,
}


REVIEWER_METADATA_KEYS = (
    "bout_id",
    "trial_id",
    "analysis_start_frame",
    "analysis_end_frame",
    "capture_frame",
    "trk_video_reference",
    "hive_x_px",
    "hive_y_px",
    "hive_reference_frame",
    "axis_origin",
    "markers",
    "marker_types",
    "marker_notes",
    "scale_px_per_cm",
    "victim_id_at_capture",
    "captor_id_at_capture",
    "review_notes",
)


def application_title() -> str:
    """Stable source-instance identity on Windows, macOS and Linux."""
    import os
    import sys
    name = "Annotation Reviewer GUI"
    return name if getattr(sys, "frozen", False) else f"{name} [{os.getpid()}]"
