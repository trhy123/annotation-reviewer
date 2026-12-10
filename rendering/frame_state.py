from __future__ import annotations
from dataclasses import dataclass
from rendering.overlay_data_store import FrameOverlayPacket


@dataclass(frozen=True)
class CompositeFrameState:
    """One immutable paused mpv video/Overlay presentation state."""

    frame_id: int
    stage_token: int
    overlay_packet: FrameOverlayPacket | None
    overlay_generation: int
    draw_geometry: bool = True
    draw_trails: bool = True
    draw_text: bool = True
    presentation_epoch: int = 0
    seek_generation: int = 0

    @property
    def key(self) -> tuple[int, int, int, int]:
        """Identity of the request, separate from a packet's data generation."""
        return (self.presentation_epoch, self.frame_id, self.stage_token, self.seek_generation)
