from __future__ import annotations
from app.i18n import tr

from collections.abc import Iterable
from typing import Any


# Deliberately excludes yellow because yellow is reserved for the selected-ID
# range underneath the binding preview bands.
BINDING_PALETTE_RGB: tuple[tuple[int, int, int], ...] = (
    (145, 70, 235),
    (20, 180, 235),
    (245, 90, 150),
    (35, 190, 125),
    (235, 105, 55),
    (85, 125, 245),
)


def intersection_of_frame_sets(frame_sets: Iterable[Iterable[int]]) -> set[int]:
    normalized = [set(int(frame) for frame in frames) for frames in frame_sets]
    if not normalized:
        return set()
    result = normalized[0]
    for frames in normalized[1:]:
        result &= frames
        if not result:
            break
    return result


def binding_color(index_key: Any, fallback_index: int = 0) -> tuple[int, int, int]:
    try:
        index = abs(int(index_key))
    except (TypeError, ValueError):
        index = int(fallback_index)
    return BINDING_PALETTE_RGB[index % len(BINDING_PALETTE_RGB)]


def actual_data_segment_position(
    segments: Iterable[dict[str, Any]],
    frame_id: int,
) -> tuple[int | None, int]:
    data_segments = [segment for segment in segments if str(segment.get("kind", "")) == "data"]
    if not data_segments:
        return None, 0
    frame = int(frame_id)
    for index, segment in enumerate(data_segments):
        if int(segment["start"]) <= frame <= int(segment["end"]):
            return index, len(data_segments)
    nearest_index = min(
        range(len(data_segments)),
        key=lambda idx: min(
            abs(frame - int(data_segments[idx]["start"])),
            abs(frame - int(data_segments[idx]["end"])),
        ),
    )
    return int(nearest_index), len(data_segments)
