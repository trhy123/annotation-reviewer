from __future__ import annotations
from dataclasses import dataclass
from dataclasses import field
from typing import Any


@dataclass(frozen=True)
class BindingFramePlan:
    """Frozen input used to execute one Binding action frame."""

    frame: int
    kind: str
    candidate_auto_id: int | None = None
    candidate_hint: dict[str, Any] | None = None
    manual_point: dict[str, Any] | None = None
    confirmed: bool = False
    ignored: bool = False
    skip_reason: str = ""


@dataclass
class BindingActionItemResult:
    request: dict[str, Any]
    status: str
    reason: str = ""
    succeeded_frames: tuple[int, ...] = ()
    skipped_frames: tuple[int, ...] = ()


@dataclass
class BindingActionResult:
    action: str
    items: list[BindingActionItemResult] = field(default_factory=list)
    cancelled: bool = False

    def count(self, status: str) -> int:
        return sum(item.status == status for item in self.items)
