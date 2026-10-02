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
    "left_censored",
    "verified_capture_pair",
    "verified_exposed_bees",
    "verified_other_hornets",
    "review_notes",
)


INFO_EVENT_TYPES = (
    "conspecific_interference",
    "noncaptor_engagement",
    "bee_slip",
    "loss_or_blur",
)


INFO_EVENT_COLORS = {
    "conspecific_interference": (255, 150, 40),
    "noncaptor_engagement": (120, 200, 255),
    "bee_slip": (40, 200, 90),
    "loss_or_blur": (235, 55, 55),
}


def application_title() -> str:
    """Stable source-instance identity on Windows, macOS and Linux."""
    import os
    import sys
    name = "Annotation Reviewer GUI"
    return name if getattr(sys, "frozen", False) else f"{name} [{os.getpid()}]"
