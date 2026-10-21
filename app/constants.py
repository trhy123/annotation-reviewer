from __future__ import annotations


APP_ICON_FILENAME = "AnnotationReviewerIcon.ico"


APP_USER_MODEL_ID = "AnnotationReviewer.AnnotationReviewer"


OBSOLETE_REVIEWER_METADATA_COLUMN = "annotation_reviewer_metadata"


REVIEWER_METADATA_COLUMN = "info_points"


INFO_EVENTS_COLUMN = "info_events"


SCALE_CALIBRATION_COLUMN = "scale_calibration"


REVIEWER_METADATA_KEYS = (
    "analysis_start_frame",
    "analysis_end_frame",
    "capture_frame",
    "hive_x_px",
    "hive_y_px",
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
