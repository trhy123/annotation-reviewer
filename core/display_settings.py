"""Display setting conversions shared by UI, preview and export."""

PROJECT_DISPLAY_STYLE_KEY = "display_styles"


def opacity_percent_to_qt_alpha(value: object) -> int:
    """Convert user-facing opacity percent (0..100) to Qt alpha (0..255)."""
    try:
        percent = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        percent = 80
    percent = max(0, min(100, percent))
    return int(round(percent * 255 / 100))


def legacy_qt_alpha_to_opacity_percent(value: object) -> int:
    """Migrate the old 0..255 grid alpha setting to percent.

    The former shipped default was alpha=120, which users often read as 120%.
    Treat that exact legacy default as the new recommended 80% opacity; preserve
    other customized alpha values by converting them proportionally.
    """
    try:
        alpha = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        alpha = 120
    alpha = max(0, min(255, alpha))
    if alpha == 120:
        return 80
    return int(round(alpha * 100 / 255))
