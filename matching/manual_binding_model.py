from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import hashlib
import json
import math
from types import MappingProxyType
from typing import Any, Iterable
from uuid import uuid4

import numpy as np
import pandas as pd


INTERNAL_BIND_COLUMNS = {
    "_bind_transaction_id",
    "_bind_manual_track",
    "_bind_source_uid",
    "_bind_source_track_id",
    "_bind_derived",
    "_bind_manual_only",
    "_bind_modified",
    "_bind_revision",
}

CANDIDATE_SOURCE_COLUMNS = {
    "_candidate_source_frame": "frame",
    "_candidate_source_track_id": "track_id",
    "_candidate_source_class": "class",
    "_candidate_source_x": "x",
    "_candidate_source_y": "y",
    "_candidate_source_w": "w",
    "_candidate_source_h": "h",
    "_candidate_source_confidence": "confidence",
}

PUBLIC_BIND_COLUMNS = {
    "manual_binding_state",
    "manual_binding_finalized",
    "manual_binding_manual_only",
    "manual_binding_position_source",
    "manual_binding_source_track_id",
    "manual_track_name",
    "manual_match_status",
    "manual_binding_ignored_ranges",
    "manual_binding_manual_only_ranges",
}

PERSISTED_MANUAL_IGNORE_COLUMN = "manual_binding_ignored_ranges"
PERSISTED_MANUAL_ONLY_COLUMN = "manual_binding_manual_only_ranges"


def _safe_int(value: Any, default: int | None = None) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return int(round(number))


def _safe_float(value: Any, default: float = math.nan) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _safe_bool(value: Any, default: bool = False) -> bool:
    if value is None or value is pd.NA:
        return default
    try:
        if bool(pd.isna(value)):
            return default
    except (TypeError, ValueError):
        pass
    try:
        return bool(value)
    except (TypeError, ValueError):
        return default


def _normalise_class(value: Any) -> str:
    return str(value or "").strip().lower()


def _contiguous_ranges(frames: Iterable[int]) -> list[tuple[int, int]]:
    values = sorted({int(value) for value in frames})
    if not values:
        return []
    result: list[tuple[int, int]] = []
    start = previous = values[0]
    for value in values[1:]:
        if value != previous + 1:
            result.append((start, previous))
            start = value
        previous = value
    result.append((start, previous))
    return result


def encode_ignored_frame_ranges(
    ignored_frames: dict[str, Iterable[int]],
) -> str:
    """Encode ignored manual frames once per CSV instead of once per row."""
    payload: dict[str, list[list[int]]] = {}
    for name, frames in sorted(ignored_frames.items()):
        clean_name = str(name).strip()
        ranges = _contiguous_ranges(frames)
        if clean_name and ranges:
            payload[clean_name] = [
                [int(start), int(end)]
                for start, end in ranges
            ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) if payload else ""


def decode_ignored_frame_ranges(value: Any) -> dict[str, set[int]]:
    try:
        if value is None or bool(pd.isna(value)):
            return {}
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none"}:
        return {}
    try:
        payload = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    result: dict[str, set[int]] = {}
    for raw_name, raw_ranges in payload.items():
        name = str(raw_name).strip()
        if not name or not isinstance(raw_ranges, list):
            continue
        frames: set[int] = set()
        for raw_range in raw_ranges:
            if not isinstance(raw_range, (list, tuple)) or len(raw_range) != 2:
                continue
            start = _safe_int(raw_range[0], None)
            end = _safe_int(raw_range[1], None)
            if start is None or end is None:
                continue
            low, high = sorted((int(start), int(end)))
            frames.update(range(low, high + 1))
        if frames:
            result[name] = frames
    return result


# Both persisted review decisions use the same compact
# {manual-track: [[start, end], ...]} representation. Keep the historical
# helper names as aliases so older recovery snapshots continue to load.
encode_reviewed_frame_ranges = encode_ignored_frame_ranges
decode_reviewed_frame_ranges = decode_ignored_frame_ranges


def _frames_from_ranges(ranges: Iterable[tuple[int, int]]) -> list[int]:
    return [
        frame
        for start, end in ranges
        for frame in range(int(start), int(end) + 1)
    ]


def _new_uid(prefix: str) -> str:
    return f"{prefix}:{uuid4().hex}"


@dataclass
class BindTransaction:
    transaction_id: str
    manual_track_name: str
    frame_ranges: list[tuple[int, int]]
    final_track_id: int
    source_uids: list[str] = field(default_factory=list)
    created_uids: list[str] = field(default_factory=list)
    manual_only_uids: list[str] = field(default_factory=list)
    position_source: str = "detected"
    transition_frames: int = 3
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    revision: int = 0
    modified: bool = False
    effective: bool = True

    @property
    def frames(self) -> list[int]:
        return _frames_from_ranges(self.frame_ranges)


@dataclass
class BindingAuditIssue:
    code: str
    message: str
    manual_track_name: str = ""
    frame_ranges: list[tuple[int, int]] = field(default_factory=list)
    severity: str = "error"
    auto_track_id: int | None = None
    source_uid: str = ""


@dataclass
class BindResult:
    working_df: pd.DataFrame
    transaction: BindTransaction
    consumed_count: int
    created_count: int
    manual_only_count: int
    skipped_frames: list[int] = field(default_factory=list)


@dataclass
class UnbindResult:
    working_df: pd.DataFrame
    restored_count: int
    removed_count: int
    affected_transactions: list[str]
    modified_rows_removed: int = 0


@dataclass(frozen=True)
class BindingFrameState:
    """One authoritative manual-binding state for one video frame."""

    manual_track_name: str
    frame: int
    match_status: str = ""
    review_state: str = ""
    mode: str = ""
    candidate_auto_id: int | None = None
    final_track_id: int | None = None
    matched_class: str = ""
    transaction_id: str = ""
    source_uid: str = ""
    candidate_frame: int | None = None
    candidate_x: float = math.nan
    candidate_y: float = math.nan
    candidate_w: float = math.nan
    candidate_h: float = math.nan
    candidate_confidence: float = math.nan
    final_uid: str = ""
    position_source: str = ""
    distance_px: float = math.nan
    ignored: bool = False
    manual_only: bool = False
    modified: bool = False


@dataclass(frozen=True)
class BindingViewSnapshot:
    """Immutable view consumed by Binding UI, audit, timeline and overlays."""

    revision: int
    candidate_revision: int
    binding_revision: int
    frames: Any
    track_names: tuple[str, ...]

    def state(
        self,
        manual_track_name: str,
        frame: int,
    ) -> BindingFrameState | None:
        return self.frames.get((str(manual_track_name), int(frame)))

    def states_for_track(
        self,
        manual_track_name: str,
    ) -> tuple[BindingFrameState, ...]:
        name = str(manual_track_name)
        return tuple(
            state
            for (track_name, _frame), state in self.frames.items()
            if track_name == name
        )


class ManualBindingModel:
    """Authoritative candidate/bind/final-ID state independent of Qt widgets.

    ``working_df`` remains owned by the annotation session. This model owns only
    the states that must not be exported as annotations: candidates, consumed
    source snapshots and binding transactions.
    """

    STATE_VERSION = 6

    def __init__(self) -> None:
        self.candidates = pd.DataFrame()
        self.consumed_sources = pd.DataFrame()
        self.transactions: dict[str, BindTransaction] = {}
        self.final_id_by_manual: dict[str, int] = {}
        self.ignored_frames: dict[str, set[int]] = {}
        self.manual_only_frames: dict[str, set[int]] = {}
        self.rejected_source_uids: dict[str, dict[int, set[str]]] = {}
        self.rejected_auto_track_ids: dict[str, dict[int, set[int]]] = {}
        self.finalized_tracks: dict[str, str] = {}
        self.modified_finalized_tracks: set[str] = set()
        self.candidate_revision = 0
        self.binding_revision = 0
        self._view_revision = 0
        self._view_snapshot = BindingViewSnapshot(
            revision=0,
            candidate_revision=0,
            binding_revision=0,
            frames=MappingProxyType({}),
            track_names=(),
        )

    @property
    def review_locked(self) -> bool:
        """Compatibility view; locking is authoritative per manual track."""
        return bool(self.finalized_tracks)

    @property
    def finalized_modified(self) -> bool:
        return bool(self.modified_finalized_tracks)

    @property
    def finalized_fingerprint(self) -> str:
        if len(self.finalized_tracks) == 1:
            return next(iter(self.finalized_tracks.values()))
        return ""

    def is_track_finalized(self, manual_track_name: str) -> bool:
        return str(manual_track_name).strip() in self.finalized_tracks

    def is_track_modified(self, manual_track_name: str) -> bool:
        return str(manual_track_name).strip() in self.modified_finalized_tracks

    def _require_track_unlocked(self, manual_track_name: str) -> None:
        name = str(manual_track_name).strip()
        if self.is_track_finalized(name):
            raise RuntimeError(
                f"{name} is finalized. Reopen this manual track before changing bindings."
            )

    @staticmethod
    def _normalise_review_state(value: Any) -> str:
        text = str(value or "").strip()
        lowered = text.lower().replace("路", "·")
        if lowered in {"bound", "confirmed"}:
            return "Confirmed"
        if lowered in {
            "bound · modified",
            "bound modified",
            "confirmed · modified",
            "confirmed modified",
        }:
            return "Confirmed · Modified"
        if lowered in {"manual only", "manual_only"}:
            return ""
        if lowered == "candidate":
            return "Candidate"
        if lowered == "ignored":
            return "Ignored"
        if lowered == "stale":
            return "Stale"
        if lowered == "conflict":
            return "Conflict"
        return text

    def rejected_for(self, manual_track_name: str, frame: int) -> set[str]:
        return set(
            self.rejected_source_uids
            .get(str(manual_track_name).strip(), {})
            .get(int(frame), set())
        )

    def rejected_auto_ids_for(
        self,
        manual_track_name: str,
        frame: int,
    ) -> set[int]:
        return set(
            self.rejected_auto_track_ids
            .get(str(manual_track_name).strip(), {})
            .get(int(frame), set())
        )

    def clear(self) -> None:
        self.__init__()

    @staticmethod
    def ensure_working_columns(
        working_df: pd.DataFrame,
        *,
        copy_frame: bool = True,
    ) -> pd.DataFrame:
        out = working_df.copy() if copy_frame else working_df
        if "_review_uid" not in out.columns:
            out["_review_uid"] = [_new_uid("annotation") for _ in range(len(out))]
        else:
            missing = out["_review_uid"].isna() | out["_review_uid"].astype(str).str.strip().eq("")
            if bool(missing.any()):
                out.loc[missing, "_review_uid"] = [
                    _new_uid("annotation") for _ in range(int(missing.sum()))
                ]
        defaults: dict[str, Any] = {
            "_bind_transaction_id": "",
            "_bind_manual_track": "",
            "_bind_source_uid": "",
            "_bind_source_track_id": np.nan,
            "_bind_derived": False,
            "_bind_manual_only": False,
            "_bind_modified": False,
            "_bind_revision": 0,
        }
        for column, default in defaults.items():
            if column not in out.columns:
                out[column] = default
        persisted_final = pd.Series(False, index=out.index)
        if "manual_binding_state" in out.columns:
            persisted_final |= (
                out["manual_binding_state"]
                .fillna("")
                .astype(str)
                .str.strip()
                .str.lower()
                .eq("final")
            )
        if "manual_match_status" in out.columns:
            persisted_final |= (
                out["manual_match_status"]
                .fillna("")
                .astype(str)
                .str.strip()
                .str.lower()
                .eq("matched_final")
            )
        if bool(persisted_final.any()):
            out.loc[persisted_final, "_bind_derived"] = True
            if "manual_track_name" in out.columns:
                missing_track = (
                    out["_bind_manual_track"].fillna("").astype(str).str.strip().eq("")
                )
                restore_track = persisted_final & missing_track
                out.loc[restore_track, "_bind_manual_track"] = (
                    out.loc[restore_track, "manual_track_name"].fillna("").astype(str)
                )
            if "manual_binding_manual_only" in out.columns:
                manual_only = (
                    pd.to_numeric(
                        out["manual_binding_manual_only"], errors="coerce"
                    )
                    .fillna(0)
                    .astype(bool)
                )
                out.loc[persisted_final, "_bind_manual_only"] = manual_only.loc[
                    persisted_final
                ]
            if "manual_binding_source_track_id" in out.columns:
                restored_source_ids = pd.to_numeric(
                    out["manual_binding_source_track_id"],
                    errors="coerce",
                )
                out.loc[
                    persisted_final,
                    "_bind_source_track_id",
                ] = restored_source_ids.loc[persisted_final]
        return out

    @staticmethod
    def _candidate_identity_keys(frame: pd.DataFrame) -> pd.Series:
        names = frame.get(
            "manual_track_name",
            pd.Series("", index=frame.index),
        ).fillna("").astype(str)
        manual_frames = (
            pd.to_numeric(
                frame.get(
                    "manual_frame_aligned",
                    pd.Series(np.nan, index=frame.index),
                ),
                errors="coerce",
            )
            .round()
            .astype("Int64")
            .astype("string")
            .fillna("")
        )
        auto_ids = (
            pd.to_numeric(
                frame.get(
                    "detection_track_id",
                    pd.Series(np.nan, index=frame.index),
                ),
                errors="coerce",
            )
            .round()
            .astype("Int64")
            .astype("string")
            .fillna("")
        )
        return names + "\x1f" + manual_frames + "\x1f" + auto_ids

    @classmethod
    def _populate_candidate_source_columns(
        cls,
        candidates: pd.DataFrame,
        working_df: pd.DataFrame,
        previous_candidates: pd.DataFrame,
    ) -> pd.DataFrame:
        """Attach an immutable executable source snapshot to each Candidate.

        A source row UID is only an index into the current annotation table.
        Bind and Edit legitimately consume or replace that row, so a visible
        Candidate must also retain the source geometry and identity it showed
        when Match produced it.
        """
        out = candidates
        for target, source in CANDIDATE_SOURCE_COLUMNS.items():
            if target not in out.columns:
                if source == "class":
                    out[target] = ""
                else:
                    out[target] = np.nan

        source_uids = out.get(
            "source_uid",
            pd.Series("", index=out.index),
        ).fillna("").astype(str)
        work_uids = working_df.get(
            "_review_uid",
            pd.Series("", index=working_df.index),
        ).fillna("").astype(str)
        valid_work = work_uids.str.strip().ne("")
        if bool(valid_work.any()):
            uid_rows = working_df.loc[valid_work].copy()
            uid_rows["_candidate_lookup_uid"] = work_uids.loc[valid_work]
            uid_rows = uid_rows.drop_duplicates(
                subset=["_candidate_lookup_uid"],
                keep="last",
            ).set_index("_candidate_lookup_uid")
            for target, source in CANDIDATE_SOURCE_COLUMNS.items():
                if source not in uid_rows.columns:
                    continue
                mapped = source_uids.map(uid_rows[source])
                if source == "class":
                    current = out[target].fillna("").astype(str)
                    out[target] = current.where(
                        current.str.strip().ne(""),
                        mapped,
                    )
                else:
                    current = pd.to_numeric(out[target], errors="coerce")
                    out[target] = current.where(current.notna(), mapped)

        current_keys = cls._candidate_identity_keys(out)
        if not previous_candidates.empty:
            previous = previous_candidates.copy()
            previous_keys = cls._candidate_identity_keys(previous)
            for target, source in CANDIDATE_SOURCE_COLUMNS.items():
                if target not in previous.columns:
                    continue
                lookup = pd.Series(
                    previous[target].to_numpy(),
                    index=previous_keys.to_numpy(),
                )
                lookup = lookup.loc[~lookup.index.duplicated(keep="last")]
                mapped = current_keys.map(lookup)
                if source == "class":
                    current = out[target].fillna("").astype(str)
                    out[target] = current.where(
                        current.str.strip().ne(""),
                        mapped,
                    )
                else:
                    current = pd.to_numeric(out[target], errors="coerce")
                    out[target] = current.where(current.notna(), mapped)

        # Repair a missing UID from the still-present ID/frame pair. Prefer an
        # original automatic row over a Final row belonging to a transaction.
        work_tracks = pd.to_numeric(
            working_df.get("track_id"), errors="coerce"
        ).round().astype("Int64")
        work_frames = pd.to_numeric(
            working_df.get("frame"), errors="coerce"
        ).round().astype("Int64")
        valid_pair = work_tracks.notna() & work_frames.notna()
        if bool(valid_pair.any()):
            pair_rows = working_df.loc[valid_pair].copy()
            pair_rows["_candidate_pair_track"] = work_tracks.loc[valid_pair]
            pair_rows["_candidate_pair_frame"] = work_frames.loc[valid_pair]
            pair_rows["_candidate_pair_derived"] = (
                pair_rows.get(
                    "_bind_derived",
                    pd.Series(False, index=pair_rows.index),
                )
                .fillna(False)
                .astype(bool)
                .astype(int)
            )
            pair_rows = pair_rows.sort_values(
                "_candidate_pair_derived",
                kind="stable",
            ).drop_duplicates(
                subset=["_candidate_pair_track", "_candidate_pair_frame"],
                keep="first",
            )
            pair_keys = (
                pair_rows["_candidate_pair_track"].astype("Int64").astype(str)
                + "\x1f"
                + pair_rows["_candidate_pair_frame"].astype("Int64").astype(str)
            )
            candidate_track_ids = out.get(
                "detection_track_id",
                pd.Series(np.nan, index=out.index),
            )
            candidate_frames = out.get(
                "detection_frame",
                pd.Series(np.nan, index=out.index),
            )
            candidate_pair_keys = (
                pd.to_numeric(
                    candidate_track_ids, errors="coerce"
                )
                .round()
                .astype("Int64")
                .astype("string")
                .fillna("")
                + "\x1f"
                + pd.to_numeric(
                    candidate_frames, errors="coerce"
                )
                .round()
                .astype("Int64")
                .astype("string")
                .fillna("")
            )
            for target, source in CANDIDATE_SOURCE_COLUMNS.items():
                if source not in pair_rows.columns:
                    continue
                lookup = pd.Series(
                    pair_rows[source].to_numpy(),
                    index=pair_keys.to_numpy(),
                )
                mapped = candidate_pair_keys.map(lookup)
                if source == "class":
                    current = out[target].fillna("").astype(str)
                    out[target] = current.where(
                        current.str.strip().ne(""),
                        mapped,
                    )
                else:
                    current = pd.to_numeric(out[target], errors="coerce")
                    out[target] = current.where(current.notna(), mapped)

        direct_fallbacks = {
            "_candidate_source_frame": "detection_frame",
            "_candidate_source_track_id": "detection_track_id",
            "_candidate_source_class": "matched_detection_class",
            "_candidate_source_x": "matched_x_px",
            "_candidate_source_y": "matched_y_px",
            "_candidate_source_confidence": "matched_confidence",
        }
        for target, source in direct_fallbacks.items():
            if source not in out.columns:
                continue
            if target == "_candidate_source_class":
                current = out[target].fillna("").astype(str)
                out[target] = current.where(
                    current.str.strip().ne(""),
                    out[source],
                )
            else:
                current = pd.to_numeric(out[target], errors="coerce")
                out[target] = current.where(current.notna(), out[source])
        return out

    def set_candidates(
        self,
        match_df: pd.DataFrame,
        working_df: pd.DataFrame,
        *,
        snapshot_keys: Iterable[tuple[str, int]] | None = None,
    ) -> pd.DataFrame:
        work = self.ensure_working_columns(working_df)
        previous_candidates = self.candidates.copy()
        candidates = match_df.copy()
        if candidates.empty:
            self.candidates = candidates
            self.candidate_revision += 1
            self.build_view_snapshot(
                work,
                scope_keys=snapshot_keys,
                copy_working=False,
            )
            return candidates

        if "source_uid" not in candidates.columns:
            candidates["source_uid"] = ""
        if "detection_frame" not in candidates.columns:
            candidates["detection_frame"] = pd.to_numeric(
                candidates.get(
                    "matched_frame",
                    pd.Series(np.nan, index=candidates.index),
                ),
                errors="coerce",
            )
        elif "matched_frame" in candidates.columns:
            detection_frames = pd.to_numeric(
                candidates["detection_frame"],
                errors="coerce",
            )
            matched_frames = pd.to_numeric(
                candidates["matched_frame"],
                errors="coerce",
            )
            candidates["detection_frame"] = detection_frames.where(
                detection_frames.notna(),
                matched_frames,
            )
        source_uid = candidates["source_uid"].fillna("").astype(str)
        has_derived_rows = bool(
            work["_bind_derived"].fillna(False).astype(bool).any()
        )
        if "det_row_id" in candidates.columns and not has_derived_rows:
            positions = pd.to_numeric(candidates["det_row_id"], errors="coerce").round().astype("Int64")
            for index in candidates.index[source_uid.str.strip().eq("") & positions.notna()]:
                position = int(positions.loc[index])
                if 0 <= position < len(work):
                    candidates.at[index, "source_uid"] = str(work.iloc[position]["_review_uid"])

        candidates = self._populate_candidate_source_columns(
            candidates,
            work,
            previous_candidates,
        )

        if "_candidate_uid" not in candidates.columns:
            candidates["_candidate_uid"] = [_new_uid("candidate") for _ in range(len(candidates))]
        candidates["review_state"] = candidates.get(
            "review_state", pd.Series("", index=candidates.index)
        ).fillna("").map(self._normalise_review_state)
        candidates["bound_final_id"] = pd.to_numeric(
            candidates.get("bound_final_id", pd.Series(np.nan, index=candidates.index)),
            errors="coerce",
        )
        candidates["bind_transaction_id"] = candidates.get(
            "bind_transaction_id", pd.Series("", index=candidates.index)
        ).fillna("").astype(str)
        candidates["candidate_revision"] = self.candidate_revision + 1

        source_present = candidates["source_uid"].fillna("").astype(str).str.strip().ne("")
        matched_status = candidates.get(
            "match_status", pd.Series("", index=candidates.index)
        ).fillna("").astype(str).str.lower().isin(
            {"matched", "matched_manual_override", "matched_auto_extension"}
        )
        unresolved = candidates["review_state"].eq("")
        candidates.loc[
            unresolved & (source_present | matched_status), "review_state"
        ] = "Candidate"

        rejected_mask = pd.Series(False, index=candidates.index)
        aligned_for_reject = pd.to_numeric(
            candidates.get("manual_frame_aligned"), errors="coerce"
        ).round().astype("Int64")
        for manual_name, by_frame in self.rejected_source_uids.items():
            for frame, rejected_uids in by_frame.items():
                rejected_mask |= (
                    candidates["manual_track_name"].astype(str).eq(str(manual_name))
                    & aligned_for_reject.eq(int(frame))
                    & candidates["source_uid"].astype(str).isin(rejected_uids)
                )
        if bool(rejected_mask.any()):
            candidates.loc[rejected_mask, "review_state"] = "Rejected"
        rejected_auto_mask = pd.Series(False, index=candidates.index)
        candidate_auto_ids = pd.to_numeric(
            candidates.get(
                "detection_track_id",
                pd.Series(np.nan, index=candidates.index),
            ),
            errors="coerce",
        ).round().astype("Int64")
        for manual_name, by_frame in self.rejected_auto_track_ids.items():
            for frame, rejected_auto_ids in by_frame.items():
                rejected_auto_mask |= (
                    candidates["manual_track_name"].astype(str).eq(str(manual_name))
                    & aligned_for_reject.eq(int(frame))
                    & candidate_auto_ids.isin(sorted(rejected_auto_ids))
                )
        if bool(rejected_auto_mask.any()):
            candidates.loc[rejected_auto_mask, "review_state"] = "Rejected"

        consumed = set(
            self.consumed_sources.get("_review_uid", pd.Series(dtype=str))
            .fillna("")
            .astype(str)
            .tolist()
        )
        if consumed:
            mask = candidates["source_uid"].astype(str).isin(consumed)
            candidates.loc[mask, "review_state"] = "Confirmed"
        aligned_frames = pd.to_numeric(
            candidates.get("manual_frame_aligned"),
            errors="coerce",
        ).round().astype("Int64")
        for transaction in self.transactions.values():
            if not transaction.effective:
                continue
            mask = (
                candidates["manual_track_name"].astype(str).eq(
                    transaction.manual_track_name
                )
                & aligned_frames.isin(transaction.frames)
            )
            candidates.loc[mask, "review_state"] = (
                "Confirmed · Modified" if transaction.modified else "Confirmed"
            )
            candidates.loc[mask, "bound_final_id"] = transaction.final_track_id
            candidates.loc[mask, "bind_transaction_id"] = transaction.transaction_id

        # Final annotation rows are authoritative. A local rematch can replace
        # Candidate rows, but it must never downgrade a frame whose Final row
        # still exists in working_df.
        actual_final_keys: set[tuple[str, int]] = set()
        actual_final = work.loc[
            work["_bind_derived"].fillna(False).astype(bool)
        ].copy()
        if not actual_final.empty:
            actual_names = actual_final.get(
                "_bind_manual_track",
                pd.Series("", index=actual_final.index),
            ).fillna("").astype(str)
            if "manual_track_name" in actual_final.columns:
                public_names = actual_final["manual_track_name"].fillna("").astype(str)
                actual_names = actual_names.where(
                    actual_names.str.strip().ne(""),
                    public_names,
                )
            actual_frames = pd.to_numeric(
                actual_final.get("frame"), errors="coerce"
            ).round().astype("Int64")
            valid_actual = actual_names.str.strip().ne("") & actual_frames.notna()
            if bool(valid_actual.any()):
                actual_final_keys = {
                    (str(name), int(frame))
                    for name, frame in zip(
                        actual_names.loc[valid_actual].tolist(),
                        actual_frames.loc[valid_actual].tolist(),
                    )
                }
                actual_final = actual_final.loc[valid_actual].copy()
                actual_final["_candidate_actual_key"] = (
                    actual_names.loc[valid_actual]
                    + "\x1f"
                    + actual_frames.loc[valid_actual].astype("string")
                )
                actual_final = actual_final.drop_duplicates(
                    subset=["_candidate_actual_key"],
                    keep="last",
                ).set_index("_candidate_actual_key")
                candidate_actual_keys = (
                    candidates["manual_track_name"].fillna("").astype(str)
                    + "\x1f"
                    + aligned_frames.astype("string").fillna("")
                )
                actual_mask = candidate_actual_keys.isin(actual_final.index)
                if bool(actual_mask.any()):
                    modified_lookup = actual_final[
                        "_bind_modified"
                    ].fillna(False).astype(bool)
                    modified = candidate_actual_keys.map(modified_lookup).fillna(False)
                    candidates.loc[actual_mask, "review_state"] = "Confirmed"
                    candidates.loc[
                        actual_mask & modified,
                        "review_state",
                    ] = "Confirmed \u00b7 Modified"
                    candidates.loc[actual_mask, "bound_final_id"] = (
                        candidate_actual_keys.loc[actual_mask].map(
                            pd.to_numeric(
                                actual_final.get("track_id"),
                                errors="coerce",
                            )
                        )
                    )
                    candidates.loc[actual_mask, "bind_transaction_id"] = (
                        candidate_actual_keys.loc[actual_mask].map(
                            actual_final["_bind_transaction_id"]
                            .fillna("")
                            .astype(str)
                        )
                    )
                    actual_source_ids = pd.to_numeric(
                        actual_final.get(
                            "_bind_source_track_id",
                            pd.Series(np.nan, index=actual_final.index),
                        ),
                        errors="coerce",
                    )
                    source_id_values = candidate_actual_keys.loc[actual_mask].map(
                        actual_source_ids
                    )
                    has_source_id = source_id_values.notna()
                    if bool(has_source_id.any()):
                        target_indices = source_id_values.index[has_source_id]
                        candidates.loc[
                            target_indices,
                            "detection_track_id",
                        ] = source_id_values.loc[has_source_id].to_numpy()
        for manual_name, frames in self.ignored_frames.items():
            mask = (
                candidates.get("manual_track_name", pd.Series("", index=candidates.index))
                .astype(str)
                .eq(str(manual_name))
                & aligned_frames.isin(sorted(frames))
            )
            candidates.loc[mask, "review_state"] = "Ignored"
        for manual_name, frames in self.manual_only_frames.items():
            mask = (
                candidates.get("manual_track_name", pd.Series("", index=candidates.index))
                .astype(str)
                .eq(str(manual_name))
                & aligned_frames.isin(sorted(frames))
            )
            if actual_final_keys and bool(mask.any()):
                candidate_names_for_override = candidates.get(
                    "manual_track_name",
                    pd.Series("", index=candidates.index),
                ).fillna("").astype(str)
                mask &= pd.Series(
                    [
                        (str(name), int(frame)) not in actual_final_keys
                        if not pd.isna(frame)
                        else True
                        for name, frame in zip(
                            candidate_names_for_override.tolist(),
                            aligned_frames.tolist(),
                        )
                    ],
                    index=candidates.index,
                    dtype=bool,
                )
            if bool(mask.any()):
                self.candidates = candidates
                self._clear_candidate_binding(
                    mask,
                    review_state="",
                    match_status="manual_only",
                )
                candidates = self.candidates
        # Materialized Final rows are authoritative.  Remove stale manual-only
        # overrides in the same model commit so later candidate lookups cannot
        # hide or downgrade a confirmed frame.
        for manual_name, frame in actual_final_keys:
            override = self.manual_only_frames.get(manual_name)
            if override is None:
                continue
            override.discard(int(frame))
            if not override:
                self.manual_only_frames.pop(manual_name, None)
        self.candidates = candidates.reset_index(drop=True)
        self.candidate_revision += 1
        # Candidate replacement and the immutable view snapshot are one model
        # commit.  Leaving the previous snapshot installed makes every caller
        # briefly interpret valid candidates as one large manual-only range.
        self.build_view_snapshot(
            work,
            scope_keys=snapshot_keys,
            copy_working=False,
        )
        return self.candidates

    def replace_unbound_candidates(
        self,
        match_df: pd.DataFrame,
        working_df: pd.DataFrame,
        *,
        manual_track_names: Iterable[str],
        frames: Iterable[int],
    ) -> pd.DataFrame:
        """Atomically replace only unbound candidates in a local Match window."""
        names = {str(value).strip() for value in manual_track_names if str(value).strip()}
        frame_set = {int(value) for value in frames}
        if not names or not frame_set:
            return self.candidates

        current = self.candidates.copy()
        if current.empty:
            return self.set_candidates(match_df, working_df)

        current_frames = pd.to_numeric(
            current.get("manual_frame_aligned"),
            errors="coerce",
        ).round().astype("Int64")
        in_scope = (
            current.get("manual_track_name", pd.Series("", index=current.index))
            .astype(str)
            .isin(names)
            & current_frames.isin(sorted(frame_set))
        )
        bound_scope = (
            current.get("bind_transaction_id", pd.Series("", index=current.index))
            .fillna("")
            .astype(str)
            .str.strip()
            .ne("")
        )
        incoming = match_df.copy()
        if not incoming.empty:
            incoming_frames = pd.to_numeric(
                incoming.get("manual_frame_aligned"),
                errors="coerce",
            ).round().astype("Int64")
            incoming = incoming.loc[
                incoming.get(
                    "manual_track_name",
                    pd.Series("", index=incoming.index),
                ).astype(str).isin(names)
                & incoming_frames.isin(sorted(frame_set))
            ].copy()

            bound_by_manual = {
                (transaction.manual_track_name, frame)
                for transaction in self.transactions.values()
                if transaction.effective
                for frame in transaction.frames
            }
            if bound_by_manual and not incoming.empty:
                incoming_names = incoming.get(
                    "manual_track_name",
                    pd.Series("", index=incoming.index),
                ).astype(str).tolist()
                incoming_frames_list = pd.to_numeric(
                    incoming.get("manual_frame_aligned"),
                    errors="coerce",
                ).round().astype("Int64").tolist()
                keep_incoming = [
                    pd.notna(frame)
                    and (str(name), int(frame)) not in bound_by_manual
                    for name, frame in zip(incoming_names, incoming_frames_list)
                ]
                incoming = incoming.loc[keep_incoming].copy()

        # A local matcher can legitimately omit frames that have no raw manual
        # sample (resolution gaps and automatic extension tails).  Dropping the
        # existing candidate for every requested frame made the Binding view
        # temporarily collapse into one large manual-only segment.  Replace a
        # frame only when the worker actually returned a result for that
        # manual-track/frame key; otherwise retain the stale candidate until a
        # later local or full Match can supersede it.
        incoming_keys: set[tuple[str, int]] = set()
        if not incoming.empty:
            incoming_names = incoming.get(
                "manual_track_name",
                pd.Series("", index=incoming.index),
            ).fillna("").astype(str)
            incoming_frame_values = pd.to_numeric(
                incoming.get("manual_frame_aligned"),
                errors="coerce",
            ).round().astype("Int64")
            incoming_keys = {
                (str(name), int(frame))
                for name, frame in zip(
                    incoming_names.tolist(),
                    incoming_frame_values.tolist(),
                )
                if str(name).strip() and pd.notna(frame)
            }
        current_names = current.get(
            "manual_track_name",
            pd.Series("", index=current.index),
        ).fillna("").astype(str)
        replace_scope = pd.Series(False, index=current.index)
        if incoming_keys:
            replace_scope = pd.Series(
                [
                    bool(
                        in_scope.loc[index]
                        and (str(name), int(frame)) in incoming_keys
                    )
                    if pd.notna(frame)
                    else False
                    for index, name, frame in zip(
                        current.index,
                        current_names.tolist(),
                        current_frames.tolist(),
                    )
                ],
                index=current.index,
            )
        keep = current.loc[~replace_scope | bound_scope].copy()

        combined = pd.concat([keep, incoming], ignore_index=True, sort=False)
        return self.set_candidates(
            combined,
            working_df,
            snapshot_keys={
                (str(name), int(frame))
                for name in names
                for frame in frame_set
            },
        )

    def _all_reserved_ids(self, working_df: pd.DataFrame) -> set[int]:
        values: set[int] = set(self.final_id_by_manual.values())
        for frame in (working_df, self.consumed_sources):
            if frame.empty or "track_id" not in frame.columns:
                continue
            values.update(
                int(value)
                for value in pd.to_numeric(frame["track_id"], errors="coerce")
                .dropna()
                .round()
                .astype(int)
                .tolist()
            )
        return values

    def final_id_for_manual(self, manual_track_name: str, working_df: pd.DataFrame) -> int:
        manual_track_name = str(manual_track_name)
        existing = self.final_id_by_manual.get(manual_track_name)
        if existing is not None:
            return int(existing)
        reserved = self._all_reserved_ids(working_df)
        final_id = (max(reserved) + 1) if reserved else 1
        self.final_id_by_manual[manual_track_name] = int(final_id)
        return int(final_id)

    def candidate_rows(
        self,
        manual_track_name: str,
        frames: Iterable[int] | None = None,
    ) -> pd.DataFrame:
        if self.candidates.empty:
            return self.candidates.copy()
        mask = self.candidates["manual_track_name"].astype(str).eq(str(manual_track_name))
        if frames is not None:
            frame_set = {int(value) for value in frames}
            aligned = pd.to_numeric(
                self.candidates.get("manual_frame_aligned"), errors="coerce"
            ).round().astype("Int64")
            mask &= aligned.isin(sorted(frame_set))
        return self.candidates.loc[mask].copy()

    def candidate_segment_frames(
        self,
        manual_track_name: str,
        current_frame: int,
    ) -> list[int]:
        rows = self.candidate_rows(manual_track_name)
        if rows.empty:
            return []
        rows["_frame"] = pd.to_numeric(rows["manual_frame_aligned"], errors="coerce")
        rows = rows.dropna(subset=["_frame"]).sort_values("_frame")
        frames = rows["_frame"].round().astype(int).tolist()
        if not frames:
            return []
        unique = sorted(set(frames))
        deltas = [b - a for a, b in zip(unique, unique[1:]) if b > a]
        expected_step = max(1, int(round(float(np.median(deltas))))) if deltas else 1
        true_gap_threshold = max(expected_step + 1, int(math.ceil(expected_step * 1.75)))
        best_candidates = self._best_candidate_rows(
            manual_track_names={str(manual_track_name).strip()},
            frames=unique,
        )
        frame_identity: dict[int, tuple[int | None, str]] = {}
        for frame in unique:
            candidate = best_candidates.get(
                (str(manual_track_name).strip(), int(frame))
            )
            if candidate is None:
                frame_identity[frame] = (None, "missing")
                continue
            frame_identity[frame] = (
                _safe_int(candidate.get("detection_track_id"), None),
                str(candidate.get("review_state", "Candidate")).strip().lower(),
            )
        segments: list[list[int]] = []
        current: list[int] = [unique[0]]
        for previous, value in zip(unique, unique[1:]):
            previous_identity = frame_identity.get(previous, (None, "missing"))
            value_identity = frame_identity.get(value, (None, "missing"))
            identity_changed = (
                previous_identity[0] != value_identity[0]
                or previous_identity[1] in {"ignored", "conflict", "stale"}
                or value_identity[1] in {"ignored", "conflict", "stale"}
            )
            if value - previous > true_gap_threshold or identity_changed:
                segments.append(current)
                current = [value]
            else:
                current.append(value)
        segments.append(current)
        nearest = min(unique, key=lambda value: abs(value - int(current_frame)))
        return next((segment for segment in segments if nearest in segment), [])

    def transaction_at_frame(
        self,
        manual_track_name: str,
        frame: int,
    ) -> BindTransaction | None:
        for transaction in self.transactions.values():
            if (
                transaction.effective
                and transaction.manual_track_name == str(manual_track_name)
                and int(frame) in transaction.frames
            ):
                return transaction
        return None

    def _candidate_for_frame(self, manual_track_name: str, frame: int) -> pd.Series | None:
        return self._best_candidate_rows(
            manual_track_names={str(manual_track_name).strip()},
            frames={int(frame)},
        ).get((str(manual_track_name).strip(), int(frame)))

    def _best_candidate_rows(
        self,
        *,
        manual_track_names: Iterable[str] | None = None,
        frames: Iterable[int] | None = None,
    ) -> dict[tuple[str, int], pd.Series]:
        """Select one executable candidate per manual-track/frame in one pass.

        The previous implementation filtered and sorted the complete Candidate
        dataframe once for every displayed frame.  A long bout therefore made
        every Binding-table refresh approach quadratic complexity.  Keeping the
        selection rules here also ensures the table, overlay, audit and Bind
        command all resolve the same candidate.
        """
        if self.candidates.empty:
            return {}
        candidates = self.candidates
        names = candidates.get(
            "manual_track_name",
            pd.Series("", index=candidates.index),
        ).fillna("").astype(str).str.strip()
        aligned = pd.to_numeric(
            candidates.get("manual_frame_aligned"),
            errors="coerce",
        ).round().astype("Int64")
        valid = names.ne("") & aligned.notna()
        requested_names = (
            {
                str(value).strip()
                for value in manual_track_names
                if str(value).strip()
            }
            if manual_track_names is not None
            else set()
        )
        requested_frames = (
            {int(value) for value in frames}
            if frames is not None
            else set()
        )
        if requested_names:
            valid &= names.isin(sorted(requested_names))
        if requested_frames:
            valid &= aligned.isin(sorted(requested_frames))

        states = candidates.get(
            "review_state",
            pd.Series("", index=candidates.index),
        ).fillna("").astype(str).str.strip().str.lower()
        valid &= ~states.isin({"rejected", "ignored"})
        source_uids = candidates.get(
            "source_uid",
            pd.Series("", index=candidates.index),
        ).fillna("").astype(str)
        candidate_uids = candidates.get(
            "_candidate_uid",
            pd.Series("", index=candidates.index),
        ).fillna("").astype(str)
        auto_ids = pd.to_numeric(
            candidates.get(
                "detection_track_id",
                pd.Series(np.nan, index=candidates.index),
            ),
            errors="coerce",
        ).round().astype("Int64")

        # Manual-only and rejected decisions are sparse.  Checking these maps
        # once per row is linear and substantially cheaper than creating a new
        # dataframe slice for every frame.
        for index in candidates.index[valid]:
            name = str(names.at[index])
            frame_value = aligned.at[index]
            if pd.isna(frame_value):
                valid.at[index] = False
                continue
            frame = int(frame_value)
            if frame in self.manual_only_frames.get(name, set()):
                valid.at[index] = False
                continue
            rejected_uids = self.rejected_for(name, frame)
            if (
                str(source_uids.at[index]) in rejected_uids
                or str(candidate_uids.at[index]) in rejected_uids
            ):
                valid.at[index] = False
                continue
            rejected_auto_ids = self.rejected_auto_ids_for(name, frame)
            auto_id = auto_ids.at[index]
            if (
                rejected_auto_ids
                and not pd.isna(auto_id)
                and int(auto_id) in rejected_auto_ids
            ):
                valid.at[index] = False

        valid_indices = candidates.index[valid]
        if valid_indices.empty:
            return {}
        priority = {
            "matched_manual_override": 0,
            "matched": 1,
            "manual_fill": 2,
            "manual_ignore": 3,
        }
        match_status = candidates.get(
            "match_status",
            pd.Series("", index=candidates.index),
        ).fillna("").astype(str).str.lower()
        priority_values = match_status.map(priority).fillna(10)
        distance_values = pd.to_numeric(
            candidates.get(
                "candidate_score",
                candidates.get(
                    "median_distance_px",
                    pd.Series(np.nan, index=candidates.index),
                ),
            ),
            errors="coerce",
        ).fillna(float("inf"))
        rank = pd.DataFrame(
            {
                "_name": names.loc[valid_indices],
                "_frame": aligned.loc[valid_indices].astype(int),
                "_priority": priority_values.loc[valid_indices],
                "_distance": distance_values.loc[valid_indices],
                "_order": np.arange(len(valid_indices), dtype=np.int64),
            },
            index=valid_indices,
        )
        ranked = rank.sort_values(
            ["_name", "_frame", "_priority", "_distance", "_order"],
            kind="stable",
        )
        best = ranked.loc[
            ~ranked.duplicated(subset=["_name", "_frame"], keep="first")
        ]
        return {
            (str(row["_name"]), int(row["_frame"])): candidates.loc[index]
            for index, row in best.iterrows()
        }

    def _resolve_candidate_source(
        self,
        working_df: pd.DataFrame,
        candidate: pd.Series,
        *,
        manual_track_name: str,
        frame: int,
        source_track_id: int | None = None,
        uid_to_positions: dict[str, list[int]] | None = None,
        track_frame_positions: dict[tuple[int, int], list[int]] | None = None,
    ) -> tuple[pd.Series | None, str, bool]:
        """Resolve a candidate against the current dataframe.

        Candidate UIDs are stable only until an Edit command replaces a row.
        Prefer the exact UID, then repair it from the candidate's automatic ID
        and frame.  The repair keeps Binding state usable while a local rematch
        is still rebuilding candidates.
        """
        # ``bind`` already normalises the dataframe once. Re-normalising here
        # used to copy and scan the complete annotation table for every frame.
        work = working_df
        source_uid = str(candidate.get("source_uid", "") or "").strip()
        source: pd.Series | None = None
        if source_uid:
            if uid_to_positions is not None:
                positions = uid_to_positions.get(source_uid, [])
                exact = work.iloc[positions] if positions else work.iloc[0:0]
            else:
                uid_values = work["_review_uid"].fillna("").astype(str)
                exact = work.loc[uid_values.eq(source_uid)]
            if not exact.empty:
                source = exact.iloc[0]

        candidate_auto_id = (
            int(source_track_id)
            if source_track_id is not None
            else _safe_int(candidate.get("detection_track_id"), None)
        )
        if source is None and candidate_auto_id is not None:
            detection_frame = _safe_int(candidate.get("detection_frame"), None)
            frame_candidates = list(
                dict.fromkeys(
                    value
                    for value in (detection_frame, int(frame))
                    if value is not None
                )
            )
            if track_frame_positions is not None:
                positions = list(
                    dict.fromkeys(
                        position
                        for candidate_frame in frame_candidates
                        for position in track_frame_positions.get(
                            (int(candidate_auto_id), int(candidate_frame)),
                            [],
                        )
                    )
                )
                source_rows = (
                    work.iloc[positions].copy()
                    if positions
                    else work.iloc[0:0].copy()
                )
            else:
                track_values = pd.to_numeric(
                    work.get("track_id"), errors="coerce"
                ).round().astype("Int64")
                frame_values = pd.to_numeric(
                    work.get("frame"), errors="coerce"
                ).round().astype("Int64")
                source_rows = work.loc[
                    track_values.eq(int(candidate_auto_id))
                    & frame_values.isin(frame_candidates)
                ].copy()
            if not source_rows.empty:
                derived = source_rows["_bind_derived"].fillna(False).astype(bool)
                owners = source_rows["_bind_manual_track"].fillna("").astype(str)
                allowed = ~derived | owners.eq(str(manual_track_name))
                source_rows = source_rows.loc[allowed]
            if not source_rows.empty:
                source_rows["_source_frame_priority"] = (
                    pd.to_numeric(source_rows.get("frame"), errors="coerce")
                    .round()
                    .astype("Int64")
                    .ne(int(frame))
                    .astype(int)
                )
                source_rows["_source_derived_priority"] = (
                    source_rows["_bind_derived"].fillna(False).astype(bool).astype(int)
                )
                source = source_rows.sort_values(
                    ["_source_frame_priority", "_source_derived_priority"],
                    kind="mergesort",
                ).iloc[0].drop(
                    labels=[
                        "_source_frame_priority",
                        "_source_derived_priority",
                    ],
                    errors="ignore",
                )
                source_uid = str(source.get("_review_uid", "") or "").strip()
                candidate_uid = str(
                    candidate.get("_candidate_uid", "") or ""
                ).strip()
                if candidate_uid and not self.candidates.empty:
                    repair_mask = self.candidates["_candidate_uid"].astype(str).eq(
                        candidate_uid
                    )
                    self.candidates.loc[repair_mask, "source_uid"] = source_uid
                    self.candidates.loc[
                        repair_mask, "detection_track_id"
                    ] = int(candidate_auto_id)
                    self.candidates.loc[
                        repair_mask, "detection_frame"
                    ] = int(_safe_int(source.get("frame"), frame) or frame)
                    self.candidates.loc[
                        repair_mask, "matched_detection_class"
                    ] = str(source.get("class", "") or "")

        consumed_by_other = False
        if source is None and not self.consumed_sources.empty:
            consumed = self.consumed_sources
            consumed_uid = pd.Series(False, index=consumed.index)
            if source_uid:
                consumed_uid = consumed.get(
                    "_review_uid",
                    pd.Series("", index=consumed.index),
                ).fillna("").astype(str).eq(source_uid)
            # Candidate UIDs can become stale after an Edit command or after a
            # neighbouring Binding transaction consumes/recreates the source
            # row. If the exact UID no longer exists, repair the lookup from
            # the displayed automatic ID and frame instead of leaving a
            # visible Candidate that can no longer be bound.
            if not bool(consumed_uid.any()) and candidate_auto_id is not None:
                consumed_tracks = pd.to_numeric(
                    consumed.get(
                        "track_id",
                        pd.Series(np.nan, index=consumed.index),
                    ),
                    errors="coerce",
                ).round().astype("Int64")
                # ``frame`` is the source row's original detection frame.
                # A displayed Binding segment, however, addresses the aligned
                # frame recorded when that source was consumed.  After
                # alignment edits or resolution-gap extension these values
                # can differ, so use the consumed frame when it is available.
                consumed_frames = pd.to_numeric(
                    consumed.get(
                        "_consumed_frame",
                        consumed.get(
                            "frame",
                            pd.Series(np.nan, index=consumed.index),
                        ),
                    ),
                    errors="coerce",
                ).round().astype("Int64")
                original_frames = pd.to_numeric(
                    consumed.get(
                        "frame",
                        pd.Series(np.nan, index=consumed.index),
                    ),
                    errors="coerce",
                ).round().astype("Int64")
                consumed_uid = consumed_tracks.eq(int(candidate_auto_id))
                detection_frame = _safe_int(
                    candidate.get("detection_frame"),
                    None,
                )
                lookup_frames = {
                    int(value)
                    for value in (int(frame), detection_frame)
                    if value is not None
                }
                consumed_uid &= (
                    consumed_frames.isin(sorted(lookup_frames))
                    | original_frames.isin(sorted(lookup_frames))
                )
            consumed_owners = consumed.get(
                "_consumed_manual_track",
                pd.Series("", index=consumed.index),
            ).fillna("").astype(str)
            same_owner = consumed_uid & consumed_owners.eq(
                str(manual_track_name)
            )
            if bool(same_owner.any()):
                # A neighbouring confirmed range may already have consumed
                # this source row. It remains a valid source for the same
                # manual track, especially at manual-resolution gaps.
                source = consumed.loc[same_owner].iloc[-1].copy()
                source_uid = str(source.get("_review_uid", "") or "").strip()
            else:
                consumed_by_other = bool(
                    (
                        consumed_uid
                        & ~consumed_owners.eq(str(manual_track_name))
                    ).any()
                )
        return source, source_uid, consumed_by_other

    @staticmethod
    def _manual_xy(candidate: pd.Series) -> tuple[float, float]:
        return (
            _safe_float(candidate.get("manual_x_aligned_px")),
            _safe_float(candidate.get("manual_y_aligned_px")),
        )

    @staticmethod
    def _source_xy(source: pd.Series) -> tuple[float, float]:
        return _safe_float(source.get("x")), _safe_float(source.get("y"))

    @staticmethod
    def _class_matches(candidate: pd.Series, source: pd.Series) -> bool:
        manual_class = _normalise_class(candidate.get("class", candidate.get("manual_class", "")))
        source_class = _normalise_class(source.get("class", ""))
        return not manual_class or not source_class or manual_class == source_class

    def _choose_position(
        self,
        source: pd.Series,
        candidate: pd.Series,
        policy: str,
    ) -> tuple[float, float]:
        detected_x, detected_y = self._source_xy(source)
        manual_x, manual_y = self._manual_xy(candidate)
        policy = str(policy or "detected").strip().lower()
        if policy in {"auto", "detected"}:
            return detected_x, detected_y
        if policy == "manual":
            return manual_x, manual_y
        if all(math.isfinite(value) for value in (detected_x, detected_y, manual_x, manual_y)):
            return (detected_x + manual_x) / 2.0, (detected_y + manual_y) / 2.0
        return (
            detected_x if math.isfinite(detected_x) else manual_x,
            detected_y if math.isfinite(detected_y) else manual_y,
        )

    @staticmethod
    def _size_fallback(
        working_df: pd.DataFrame,
        final_track_id: int,
        frame: int,
        class_name: str,
        default_size: tuple[float, float],
    ) -> tuple[float, float]:
        final_mask = pd.to_numeric(working_df.get("track_id"), errors="coerce").eq(final_track_id)
        final_rows = working_df.loc[final_mask].copy()
        if not final_rows.empty:
            final_rows["_distance"] = (
                pd.to_numeric(final_rows["frame"], errors="coerce") - int(frame)
            ).abs()
            nearest = final_rows.sort_values("_distance").iloc[0]
            width = _safe_float(nearest.get("w"))
            height = _safe_float(nearest.get("h"))
            if width > 0 and height > 0:
                return width, height
        class_mask = working_df.get("class", pd.Series("", index=working_df.index)).astype(str).str.lower().eq(
            _normalise_class(class_name)
        )
        class_rows = working_df.loc[class_mask]
        if not class_rows.empty:
            width = pd.to_numeric(class_rows.get("w"), errors="coerce").dropna()
            height = pd.to_numeric(class_rows.get("h"), errors="coerce").dropna()
            if not width.empty and not height.empty:
                median_w = float(width.median())
                median_h = float(height.median())
                if median_w > 0 and median_h > 0:
                    return median_w, median_h
        return float(default_size[0]), float(default_size[1])

    @staticmethod
    def _smooth_position_transitions(
        rows: list[dict[str, Any]],
        transition_frames: int,
    ) -> None:
        count = max(0, int(transition_frames))
        if count <= 0 or len(rows) < 2:
            return
        ordered = sorted(rows, key=lambda row: int(row.get("frame", 0)))
        for index in range(1, len(ordered)):
            previous = ordered[index - 1]
            current = ordered[index]
            if int(current.get("frame", 0)) != int(previous.get("frame", 0)) + 1:
                continue
            previous_kind = str(previous.get("_bind_position_kind", ""))
            current_kind = str(current.get("_bind_position_kind", ""))
            if previous_kind == current_kind:
                continue
            if previous_kind == "detected":
                anchor_x = _safe_float(previous.get("x"))
                anchor_y = _safe_float(previous.get("y"))
                for offset in range(count):
                    target_index = index + offset
                    if target_index >= len(ordered):
                        break
                    target = ordered[target_index]
                    if (
                        int(target.get("frame", 0))
                        != int(current.get("frame", 0)) + offset
                        or str(target.get("_bind_position_kind", "")) != current_kind
                    ):
                        break
                    weight = float(offset + 1) / float(count + 1)
                    target_x = _safe_float(target.get("x"))
                    target_y = _safe_float(target.get("y"))
                    if all(math.isfinite(value) for value in (anchor_x, anchor_y, target_x, target_y)):
                        target["x"] = anchor_x + (target_x - anchor_x) * weight
                        target["y"] = anchor_y + (target_y - anchor_y) * weight
            elif current_kind == "detected":
                anchor_x = _safe_float(current.get("x"))
                anchor_y = _safe_float(current.get("y"))
                for offset in range(count):
                    target_index = index - 1 - offset
                    if target_index < 0:
                        break
                    target = ordered[target_index]
                    if (
                        int(target.get("frame", 0))
                        != int(previous.get("frame", 0)) - offset
                        or str(target.get("_bind_position_kind", "")) != previous_kind
                    ):
                        break
                    weight = float(offset + 1) / float(count + 1)
                    target_x = _safe_float(target.get("x"))
                    target_y = _safe_float(target.get("y"))
                    if all(math.isfinite(value) for value in (anchor_x, anchor_y, target_x, target_y)):
                        target["x"] = anchor_x + (target_x - anchor_x) * weight
                        target["y"] = anchor_y + (target_y - anchor_y) * weight

    @staticmethod
    def confirmed_frames(
        working_df: pd.DataFrame,
        manual_track_name: str,
        frames: Iterable[int] | None = None,
    ) -> set[int]:
        """Return Confirmed frames from the authoritative Final rows.

        The retained view snapshot is intentionally not used here.  A batch
        action can update ``working_df`` several times before rebuilding that
        snapshot, so command validation must inspect the annotation rows that
        will actually be committed.
        """
        if working_df.empty or "frame" not in working_df.columns:
            return set()
        name = str(manual_track_name).strip()
        if not name:
            return set()
        derived = working_df.get(
            "_bind_derived",
            pd.Series(False, index=working_df.index),
        ).fillna(False).astype(bool)
        owners = working_df.get(
            "_bind_manual_track",
            working_df.get(
                "manual_track_name",
                pd.Series("", index=working_df.index),
            ),
        ).fillna("").astype(str)
        mask = derived & owners.eq(name)
        if frames is not None:
            requested = {
                int(value)
                for value in frames
                if _safe_int(value) is not None
            }
            if not requested:
                return set()
            values = pd.to_numeric(
                working_df.get("frame"), errors="coerce"
            ).round().astype("Int64")
            mask &= values.isin(sorted(requested))
        return {
            int(value)
            for value in pd.to_numeric(
                working_df.loc[mask, "frame"], errors="coerce"
            ).dropna().round().astype(int).tolist()
        }

    def bind(
        self,
        working_df: pd.DataFrame,
        manual_track_name: str,
        frames: Iterable[int],
        *,
        position_source: str = "detected",
        transition_frames: int = 3,
        default_size: tuple[float, float] = (30.0, 30.0),
        source_track_id: int | None = None,
        manual_points: dict[int, dict[str, Any]] | None = None,
        manual_class: str | None = None,
        replace_existing: bool = False,
        candidate_hints: dict[int, dict[str, Any]] | None = None,
        atomic_candidate_frames: Iterable[int] | None = None,
        force_manual_only_frames: Iterable[int] | None = None,
        copy_working: bool = True,
        rebuild_snapshot: bool = True,
    ) -> BindResult:
        work = self.ensure_working_columns(
            working_df,
            copy_frame=bool(copy_working),
        )
        manual_track_name = str(manual_track_name).strip()
        self._require_track_unlocked(manual_track_name)
        requested_frames = sorted({int(value) for value in frames})
        if not manual_track_name or not requested_frames:
            raise ValueError("One manual track and at least one frame are required.")
        existing_final_id = self.final_id_by_manual.get(manual_track_name)
        if (
            replace_existing
            and not (
                source_track_id is not None
                and existing_final_id is not None
                and int(source_track_id) == int(existing_final_id)
            )
        ):
            has_existing = any(
                transaction.effective
                and transaction.manual_track_name == manual_track_name
                and bool(set(requested_frames).intersection(transaction.frames))
                for transaction in self.transactions.values()
            )
            if has_existing:
                work = self.unbind(
                    work,
                    manual_track_name,
                    requested_frames,
                    rebuild_snapshot=False,
                    copy_working=False,
                ).working_df

        work_frames = pd.to_numeric(work.get("frame"), errors="coerce").round().astype("Int64")
        final_track_id = self.final_id_for_manual(manual_track_name, work)
        track_values = pd.to_numeric(work.get("track_id"), errors="coerce").round().astype("Int64")
        uid_to_positions: dict[str, list[int]] = {}
        track_frame_positions: dict[tuple[int, int], list[int]] = {}
        uid_values = work["_review_uid"].fillna("").astype(str)
        for position, (uid, track_id, work_frame) in enumerate(
            zip(uid_values.tolist(), track_values.tolist(), work_frames.tolist())
        ):
            if str(uid).strip():
                uid_to_positions.setdefault(str(uid), []).append(int(position))
            if pd.isna(track_id) or pd.isna(work_frame):
                continue
            track_frame_positions.setdefault(
                (int(track_id), int(work_frame)),
                [],
            ).append(int(position))
        size_frames = np.empty(0, dtype=np.int64)
        size_widths = np.empty(0, dtype=np.float64)
        size_heights = np.empty(0, dtype=np.float64)
        final_size_mask = track_values.eq(int(final_track_id))
        if bool(final_size_mask.any()):
            final_size_rows = work.loc[final_size_mask]
            final_size_frame_values = pd.to_numeric(
                final_size_rows.get("frame"), errors="coerce"
            )
            final_size_width_values = pd.to_numeric(
                final_size_rows.get("w"), errors="coerce"
            )
            final_size_height_values = pd.to_numeric(
                final_size_rows.get("h"), errors="coerce"
            )
            valid_sizes = (
                final_size_frame_values.notna()
                & final_size_width_values.gt(0)
                & final_size_height_values.gt(0)
            )
            if bool(valid_sizes.any()):
                size_frames = (
                    final_size_frame_values.loc[valid_sizes]
                    .round()
                    .astype(np.int64)
                    .to_numpy()
                )
                size_widths = final_size_width_values.loc[
                    valid_sizes
                ].astype(float).to_numpy()
                size_heights = final_size_height_values.loc[
                    valid_sizes
                ].astype(float).to_numpy()
        class_size_medians: dict[str, tuple[float, float]] = {}
        work_classes = work.get(
            "class",
            pd.Series("", index=work.index),
        ).fillna("").astype(str).map(_normalise_class)
        work_widths = pd.to_numeric(work.get("w"), errors="coerce")
        work_heights = pd.to_numeric(work.get("h"), errors="coerce")
        for size_class in ("bee", "hornet"):
            class_size_mask = (
                work_classes.eq(size_class)
                & work_widths.gt(0)
                & work_heights.gt(0)
            )
            if bool(class_size_mask.any()):
                class_size_medians[size_class] = (
                    float(work_widths.loc[class_size_mask].median()),
                    float(work_heights.loc[class_size_mask].median()),
                )

        def cached_size_fallback(
            frame: int,
            class_name: str,
        ) -> tuple[float, float]:
            if size_frames.size:
                nearest_index = int(
                    np.argmin(np.abs(size_frames - int(frame)))
                )
                return (
                    float(size_widths[nearest_index]),
                    float(size_heights[nearest_index]),
                )
            return class_size_medians.get(
                _normalise_class(class_name),
                (float(default_size[0]), float(default_size[1])),
            )

        def candidate_snapshot_source(
            candidate: pd.Series,
            frame: int,
            *,
            explicit_hint: bool = False,
        ) -> pd.Series | None:
            """Recover a visible Candidate after its source row was replaced."""
            def candidate_number(
                primary_key: str,
                fallback_key: str,
                default: float = math.nan,
            ) -> float:
                primary = _safe_float(candidate.get(primary_key))
                if math.isfinite(primary):
                    return float(primary)
                return _safe_float(candidate.get(fallback_key), default)

            review_state = str(
                candidate.get("review_state", "") or ""
            ).strip().lower()
            match_status = str(
                candidate.get("match_status", "") or ""
            ).strip().lower()
            candidate_auto_id = _safe_int(
                candidate.get("_candidate_source_track_id"),
                _safe_int(candidate.get("detection_track_id"), source_track_id),
            )
            matched_x = candidate_number(
                "_candidate_source_x", "matched_x_px"
            )
            matched_y = candidate_number(
                "_candidate_source_y", "matched_y_px"
            )
            if (
                candidate_auto_id is None
                or (
                    not explicit_hint
                    and review_state
                    not in {"candidate", "stale", "conflict"}
                )
                or (
                    not match_status.startswith("matched")
                    and not str(candidate.get("source_uid", "") or "").strip()
                    and not explicit_hint
                )
                or not all(
                    math.isfinite(value)
                    for value in (matched_x, matched_y)
                )
            ):
                return None
            source_class = str(
                candidate.get("_candidate_source_class", "") or ""
            ).strip()
            class_name = _normalise_class(
                source_class
                or candidate.get(
                    "matched_detection_class",
                    candidate.get(
                        "class",
                        candidate.get("manual_class", ""),
                    ),
                )
            )
            width = candidate_number("_candidate_source_w", "matched_w_px")
            height = candidate_number("_candidate_source_h", "matched_h_px")
            if not (
                math.isfinite(width)
                and width > 0
                and math.isfinite(height)
                and height > 0
            ):
                width, height = cached_size_fallback(frame, class_name)
            detection_frame = _safe_int(
                candidate.get("_candidate_source_frame"),
                _safe_int(
                    candidate.get("detection_frame"),
                    _safe_int(candidate.get("matched_frame"), frame),
                ),
            )
            return pd.Series(
                {
                    "frame": int(detection_frame or frame),
                    "track_id": int(candidate_auto_id),
                    "raw_track_id": _safe_int(
                        candidate.get("detection_raw_track_id"),
                        -1,
                    ),
                    "class": class_name,
                    "x": float(matched_x),
                    "y": float(matched_y),
                    "w": float(width),
                    "h": float(height),
                    "confidence": _safe_float(
                        candidate_number(
                            "_candidate_source_confidence",
                            "matched_confidence",
                            1.0,
                        ),
                        1.0,
                    ),
                    "_review_uid": "",
                    "_bind_derived": False,
                    "_bind_manual_track": "",
                    "_candidate_snapshot_source": True,
                }
            )
        reused_final_mask = (
            bool(
                source_track_id is not None
                and int(source_track_id) == int(final_track_id)
            )
            & work["_bind_derived"].fillna(False).astype(bool)
            & work["_bind_manual_track"].fillna("").astype(str).eq(manual_track_name)
            & track_values.eq(int(final_track_id))
            & work_frames.isin(requested_frames)
        )
        reused_final_rows = work.loc[reused_final_mask].copy()
        if not reused_final_rows.empty:
            reused_final_rows = reused_final_rows.drop_duplicates(
                subset=["frame"],
                keep="last",
            )
        reused_final_frames = set(
            pd.to_numeric(
                reused_final_rows.get("frame"), errors="coerce"
            ).dropna().round().astype(int).tolist()
        )
        present_transaction_frames: dict[str, set[int]] = {}
        for transaction_id, transaction in self.transactions.items():
            mask = work["_bind_transaction_id"].fillna("").astype(str).eq(
                str(transaction_id)
            )
            present = set(work_frames.loc[mask].dropna().astype(int).tolist())
            present_transaction_frames[str(transaction_id)] = present
            if transaction.effective and not present:
                transaction.effective = False
                transaction.frame_ranges = []
        already_bound = {
            frame
            for transaction_id, transaction in self.transactions.items()
            if transaction.effective and transaction.manual_track_name == manual_track_name
            for frame in present_transaction_frames.get(str(transaction_id), set())
        }
        bind_frames = [
            frame
            for frame in requested_frames
            if frame not in already_bound or frame in reused_final_frames
        ]
        new_bind_frames = [
            frame for frame in bind_frames if frame not in reused_final_frames
        ]
        if not bind_frames:
            raise ValueError("All requested frames are already bound.")

        transaction_id = _new_uid("bind")
        source_uids: list[str] = []
        created_uids: list[str] = []
        manual_only_uids: list[str] = []
        consumed_rows: list[dict[str, Any]] = []
        created_rows: list[dict[str, Any]] = []
        skipped_frames: list[int] = []
        source_uid_once: set[str] = set()

        manual_points = {
            int(frame): dict(point)
            for frame, point in dict(manual_points or {}).items()
        }
        candidate_hints = {
            int(frame): dict(candidate)
            for frame, candidate in dict(candidate_hints or {}).items()
        }
        atomic_candidate_frame_set = {
            int(frame)
            for frame in (atomic_candidate_frames or ())
            if _safe_int(frame, None) is not None
        }
        force_manual_only_frame_set = {
            int(frame)
            for frame in (force_manual_only_frames or ())
            if _safe_int(frame, None) is not None
        }
        for frame in new_bind_frames:
            force_manual_only = int(frame) in force_manual_only_frame_set
            candidate_hint = (
                None if force_manual_only else candidate_hints.get(int(frame))
            )
            candidate_hint_supplied = candidate_hint is not None
            candidate = (
                pd.Series(candidate_hint)
                if candidate_hint is not None
                else (
                    None
                    if force_manual_only
                    else self._candidate_for_frame(manual_track_name, frame)
                )
            )
            manual_point = manual_points.get(int(frame), {})
            explicit_source: pd.Series | None = None
            if source_track_id is not None:
                positions = track_frame_positions.get(
                    (int(source_track_id), int(frame)),
                    [],
                )
                source_rows = (
                    work.iloc[positions]
                    if positions
                    else work.iloc[0:0]
                )
                if not source_rows.empty:
                    derived = source_rows["_bind_derived"].fillna(False).astype(bool)
                    owners = source_rows["_bind_manual_track"].fillna("").astype(str)
                    source_rows = source_rows.loc[
                        ~derived | owners.eq(str(manual_track_name))
                    ]
                if not source_rows.empty:
                    preferred = source_rows.loc[
                        ~source_rows["_bind_derived"].fillna(False).astype(bool)
                    ]
                    explicit_source = (
                        preferred.iloc[0] if not preferred.empty else source_rows.iloc[0]
                    )
            if candidate is None and (
                manual_point
                or explicit_source is not None
                or source_track_id is not None
            ):
                candidate = pd.Series(
                    {
                        "_candidate_uid": _new_uid("candidate"),
                        "manual_track_name": manual_track_name,
                        "manual_frame_aligned": int(frame),
                        "manual_x_aligned_px": manual_point.get("x", np.nan),
                        "manual_y_aligned_px": manual_point.get("y", np.nan),
                        "manual_class": manual_point.get("class", manual_class or ""),
                        "class": manual_point.get("class", manual_class or ""),
                        "source_uid": (
                            str(explicit_source.get("_review_uid", ""))
                            if explicit_source is not None
                            else ""
                        ),
                        "detection_track_id": (
                            int(source_track_id)
                            if source_track_id is not None
                            else np.nan
                        ),
                        "matched_detection_class": (
                            str(explicit_source.get("class", ""))
                            if explicit_source is not None
                            else ""
                        ),
                        "match_status": (
                            "matched_manual_override"
                            if explicit_source is not None
                            else "manual_fill"
                        ),
                        "review_state": (
                            "Candidate"
                            if source_track_id is not None
                            else ""
                        ),
                    }
                )
                self.candidates = pd.concat(
                    [self.candidates, candidate.to_frame().T],
                    ignore_index=True,
                    sort=False,
                )
            if candidate is None:
                skipped_frames.append(frame)
                continue
            if str(candidate.get("review_state", "")).lower() == "ignored":
                skipped_frames.append(frame)
                continue
            if manual_point:
                # The displayed Binding row remains executable even when an
                # Edit or an earlier Bind replaced its automatic source UID.
                # Keep the current manual geometry on the candidate so the
                # frame can fall back to a valid Manual-only Final row instead
                # of becoming an inexplicable "No bindable candidate" error.
                candidate = candidate.copy()
                candidate["manual_x_aligned_px"] = manual_point.get(
                    "x", candidate.get("manual_x_aligned_px", np.nan)
                )
                candidate["manual_y_aligned_px"] = manual_point.get(
                    "y", candidate.get("manual_y_aligned_px", np.nan)
                )
                candidate["manual_class"] = manual_point.get(
                    "class",
                    candidate.get("manual_class", manual_class or ""),
                )
                if not str(candidate.get("class", "") or "").strip():
                    candidate["class"] = candidate.get(
                        "manual_class", manual_class or ""
                    )
            if explicit_source is not None:
                candidate = candidate.copy()
                candidate["source_uid"] = str(explicit_source.get("_review_uid", ""))
                candidate["detection_track_id"] = int(source_track_id)
                candidate["matched_detection_class"] = str(
                    explicit_source.get("class", "")
                )
                candidate["match_status"] = "matched_manual_override"
                if manual_point:
                    candidate["manual_x_aligned_px"] = manual_point.get("x", np.nan)
                    candidate["manual_y_aligned_px"] = manual_point.get("y", np.nan)
                    candidate["manual_class"] = manual_point.get(
                        "class", manual_class or ""
                    )
                elif manual_class:
                    candidate["manual_class"] = manual_class
                    candidate["class"] = manual_class
            source, source_uid, consumed_by_other = self._resolve_candidate_source(
                work,
                candidate,
                manual_track_name=manual_track_name,
                frame=frame,
                source_track_id=source_track_id,
                uid_to_positions=uid_to_positions,
                track_frame_positions=track_frame_positions,
            )
            snapshot_source = candidate_snapshot_source(
                candidate,
                frame,
                explicit_hint=candidate_hint_supplied,
            )
            if source is None and snapshot_source is not None and (
                not consumed_by_other or candidate_hint_supplied
            ):
                # A Binding-table row is an explicit, immutable action input.
                # Its source UID may have been consumed or replaced by an
                # earlier action in the same batch, but the displayed
                # detection geometry remains executable.  Treating the row as
                # a stale pointer was the cause of visible Candidate rows that
                # repeatedly failed to Bind after Edit or multi-range Bind.
                source = snapshot_source
                source_uid = ""
                consumed_by_other = False
            if source is not None and not self._class_matches(candidate, source):
                self.candidates.loc[
                    self.candidates["_candidate_uid"].eq(candidate["_candidate_uid"]),
                    "review_state",
                ] = "Conflict"
                skipped_frames.append(frame)
                continue
            if consumed_by_other:
                self.candidates.loc[
                    self.candidates["_candidate_uid"].eq(candidate["_candidate_uid"]),
                    "review_state",
                ] = "Conflict"
                skipped_frames.append(frame)
                continue

            class_name = _normalise_class(candidate.get("class"))
            if class_name not in {"bee", "hornet"}:
                class_name = _normalise_class(candidate.get("manual_class"))
            if class_name not in {"bee", "hornet"} and source is not None:
                class_name = _normalise_class(source.get("class"))
            if class_name not in {"bee", "hornet"}:
                identity_hint = " ".join(
                    str(candidate.get(column, "") or "").strip().lower()
                    for column in ("manual_track_name", "role")
                )
                class_name = "hornet" if "hornet" in identity_hint else "bee"
            if source is not None:
                row = source.to_dict()
                if _safe_int(source.get("raw_det_index"), -1) >= 0:
                    row["raw_frame"] = _safe_int(source.get("raw_frame"),
                                                  _safe_int(source.get("frame"), frame))
                else:
                    row.pop("raw_frame", None)
                x, y = self._choose_position(source, candidate, position_source)
                row["x"] = x
                row["y"] = y
                if source_uid and source_uid not in source_uid_once:
                    snapshot = source.to_dict()
                    snapshot["_consumed_transaction_id"] = transaction_id
                    snapshot["_consumed_manual_track"] = manual_track_name
                    snapshot["_consumed_frame"] = frame
                    consumed_rows.append(snapshot)
                    source_uid_once.add(source_uid)
                    source_uids.append(source_uid)
                manual_only = False
                bound_source_track_id = _safe_int(
                    source.get("track_id"),
                    _safe_int(
                        candidate.get(
                            "_candidate_source_track_id",
                            candidate.get("detection_track_id"),
                        ),
                        source_track_id,
                    ),
                )
                position_kind = (
                    "manual"
                    if str(position_source).strip().lower() == "manual"
                    else (
                        "mix"
                        if str(position_source).strip().lower() not in {"auto", "detected"}
                        else "detected"
                    )
                )
            else:
                manual_x, manual_y = self._manual_xy(candidate)
                if not all(math.isfinite(value) for value in (manual_x, manual_y)):
                    skipped_frames.append(frame)
                    continue
                width, height = cached_size_fallback(frame, class_name)
                row = {
                    "frame": int(frame),
                    "track_id": int(final_track_id),
                    "raw_track_id": -1,
                    "class": class_name,
                    "x": manual_x,
                    "y": manual_y,
                    "w": width,
                    "h": height,
                    "confidence": 1.0,
                }
                manual_only = True
                bound_source_track_id = None
                position_kind = "manual"

            new_uid = _new_uid("final")
            row.update(
                {
                    "_review_uid": new_uid,
                    "frame": int(frame),
                    "track_id": int(final_track_id),
                    "class": class_name,
                    "matched": True,
                    "match_status": "matched",
                    "manual_binding_state": "final",
                    "manual_binding_finalized": 0,
                    "manual_binding_manual_only": int(bool(manual_only)),
                    "manual_binding_position_source": position_kind,
                    "manual_binding_source_track_id": (
                        int(bound_source_track_id)
                        if bound_source_track_id is not None
                        else np.nan
                    ),
                    "manual_track_name": manual_track_name,
                    "manual_match_status": "matched_final",
                    "_bind_transaction_id": transaction_id,
                    "_bind_manual_track": manual_track_name,
                    "_bind_source_uid": source_uid,
                    "_bind_source_track_id": (
                        int(bound_source_track_id)
                        if bound_source_track_id is not None
                        else np.nan
                    ),
                    "_bind_derived": True,
                    "_bind_manual_only": bool(manual_only),
                    "_bind_modified": False,
                    "_bind_revision": self.binding_revision + 1,
                    "_bind_position_kind": position_kind,
                }
            )
            created_rows.append(row)
            created_uids.append(new_uid)
            if manual_only:
                manual_only_uids.append(new_uid)
            candidate_mask = pd.Series(False, index=self.candidates.index)
            candidate_uid = str(candidate.get("_candidate_uid", "")).strip()
            if candidate_uid and "_candidate_uid" in self.candidates.columns:
                candidate_mask = self.candidates["_candidate_uid"].astype(str).eq(
                    candidate_uid
                )
            elif not self.candidates.empty:
                candidate_frames = pd.to_numeric(
                    self.candidates.get("manual_frame_aligned"),
                    errors="coerce",
                ).round().astype("Int64")
                candidate_mask = (
                    self.candidates.get(
                        "manual_track_name",
                        pd.Series("", index=self.candidates.index),
                    ).astype(str).eq(manual_track_name)
                    & candidate_frames.eq(int(frame))
                )
                candidate_auto_id = _safe_int(
                    candidate.get(
                        "_candidate_source_track_id",
                        candidate.get("detection_track_id"),
                    )
                )
                if candidate_auto_id is not None:
                    candidate_mask &= pd.to_numeric(
                        self.candidates.get("detection_track_id"),
                        errors="coerce",
                    ).round().astype("Int64").eq(candidate_auto_id)
            if bool(candidate_mask.any()):
                self.candidates.loc[candidate_mask, "review_state"] = "Confirmed"
                self.candidates.loc[candidate_mask, "bound_final_id"] = final_track_id
                self.candidates.loc[candidate_mask, "bind_transaction_id"] = transaction_id

        missing_atomic_frames = sorted(
            atomic_candidate_frame_set.intersection(skipped_frames)
        )
        if missing_atomic_frames:
            ranges = _contiguous_ranges(missing_atomic_frames)
            range_text = ", ".join(
                str(start) if start == end else f"{start}-{end}"
                for start, end in ranges
            )
            raise ValueError(
                "Candidate geometry is unavailable for the complete range: "
                + range_text
            )
        if not created_rows and not reused_final_frames:
            raise ValueError("No bindable candidate or manual point exists in the requested range.")

        self._smooth_position_transitions(created_rows, transition_frames)
        for row in created_rows:
            row.pop("_bind_position_kind", None)
        if source_uids:
            work = work.loc[~work["_review_uid"].astype(str).isin(source_uids)].copy()
        work = pd.concat([work, pd.DataFrame(created_rows)], ignore_index=True, sort=False)
        work = self.ensure_working_columns(work, copy_frame=False)
        if reused_final_frames:
            reused_mask = (
                work["_bind_derived"].fillna(False).astype(bool)
                & work["_bind_manual_track"].fillna("").astype(str).eq(
                    manual_track_name
                )
                & pd.to_numeric(
                    work.get("track_id"), errors="coerce"
                ).round().astype("Int64").eq(int(final_track_id))
                & pd.to_numeric(
                    work.get("frame"), errors="coerce"
                ).round().astype("Int64").isin(sorted(reused_final_frames))
            )
            duplicate_mask = reused_mask & work.duplicated(
                subset=["frame", "_bind_manual_track"],
                keep="last",
            )
            if bool(duplicate_mask.any()):
                work = work.loc[~duplicate_mask].copy()
                reused_mask = (
                    work["_bind_derived"].fillna(False).astype(bool)
                    & work["_bind_manual_track"].fillna("").astype(str).eq(
                        manual_track_name
                    )
                    & pd.to_numeric(
                        work.get("track_id"), errors="coerce"
                    ).round().astype("Int64").eq(int(final_track_id))
                    & pd.to_numeric(
                        work.get("frame"), errors="coerce"
                    ).round().astype("Int64").isin(sorted(reused_final_frames))
                )
            work.loc[reused_mask, "_bind_transaction_id"] = transaction_id
            work.loc[reused_mask, "_bind_revision"] = self.binding_revision + 1
            work.loc[reused_mask, "manual_binding_state"] = "final"
            work.loc[reused_mask, "manual_match_status"] = "matched_final"
            if source_track_id is not None:
                work.loc[
                    reused_mask,
                    "_bind_source_track_id",
                ] = int(source_track_id)
                work.loc[
                    reused_mask,
                    "manual_binding_source_track_id",
                ] = int(source_track_id)
            reused_uids = (
                work.loc[reused_mask, "_review_uid"]
                .fillna("")
                .astype(str)
                .tolist()
            )
            created_uids.extend(uid for uid in reused_uids if uid)
            reused_sources = (
                work.loc[reused_mask, "_bind_source_uid"]
                .fillna("")
                .astype(str)
                .tolist()
            )
            source_uids.extend(
                uid for uid in reused_sources if uid and uid not in source_uids
            )
            reused_manual_only = work.loc[
                reused_mask
                & work["_bind_manual_only"].fillna(False).astype(bool),
                "_review_uid",
            ].fillna("").astype(str).tolist()
            manual_only_uids.extend(
                uid for uid in reused_manual_only if uid
            )
            for previous in self.transactions.values():
                if previous.manual_track_name != manual_track_name:
                    continue
                remaining = sorted(
                    set(previous.frames) - reused_final_frames
                )
                previous.frame_ranges = _contiguous_ranges(remaining)
                previous.effective = bool(remaining)
            candidate_frames = pd.to_numeric(
                self.candidates.get("manual_frame_aligned"),
                errors="coerce",
            ).round().astype("Int64")
            candidate_mask = (
                self.candidates["manual_track_name"].astype(str).eq(
                    manual_track_name
                )
                & candidate_frames.isin(sorted(reused_final_frames))
            )
            self.candidates.loc[candidate_mask, "review_state"] = "Confirmed"
            self.candidates.loc[candidate_mask, "bound_final_id"] = final_track_id
            self.candidates.loc[
                candidate_mask, "bind_transaction_id"
            ] = transaction_id
        if consumed_rows:
            consumed_frame = pd.DataFrame(consumed_rows)
            self.consumed_sources = pd.concat(
                [self.consumed_sources, consumed_frame],
                ignore_index=True,
                sort=False,
            )

        effective_frames = sorted(
            {int(row["frame"]) for row in created_rows}
            | set(reused_final_frames)
        )
        transaction = BindTransaction(
            transaction_id=transaction_id,
            manual_track_name=manual_track_name,
            frame_ranges=_contiguous_ranges(effective_frames),
            final_track_id=final_track_id,
            source_uids=source_uids,
            created_uids=created_uids,
            manual_only_uids=manual_only_uids,
            position_source=str(position_source),
            transition_frames=max(0, int(transition_frames)),
            revision=self.binding_revision + 1,
        )
        self.transactions[transaction_id] = transaction
        manual_only_override = self.manual_only_frames.get(manual_track_name)
        if manual_only_override is not None:
            manual_only_override.difference_update(effective_frames)
            if not manual_only_override:
                self.manual_only_frames.pop(manual_track_name, None)
        self.binding_revision += 1
        if rebuild_snapshot:
            self.build_view_snapshot(
                work,
                scope_keys={
                    (manual_track_name, int(frame))
                    for frame in requested_frames
                },
                copy_working=False,
            )
        return BindResult(
            working_df=work,
            transaction=transaction,
            consumed_count=len(source_uids),
            created_count=len(created_rows) + len(reused_final_frames),
            manual_only_count=len(manual_only_uids),
            skipped_frames=skipped_frames,
        )

    def unbind(
        self,
        working_df: pd.DataFrame,
        manual_track_name: str,
        frames: Iterable[int],
        *,
        rebuild_snapshot: bool = True,
        restore_candidate: bool = False,
        copy_working: bool = True,
    ) -> UnbindResult:
        work = self.ensure_working_columns(
            working_df,
            copy_frame=copy_working,
        )
        self._require_track_unlocked(manual_track_name)
        frame_set = {int(value) for value in frames}
        if not frame_set:
            raise ValueError("At least one frame is required.")
        work_frames = pd.to_numeric(
            work.get("frame"),
            errors="coerce",
        ).round().astype("Int64")
        requested_frames = sorted(frame_set)
        requested_ranges = _contiguous_ranges(requested_frames)
        requested_mask = work_frames.isin(requested_frames)
        row_transaction_ids = {
            value
            for value in work.loc[
                requested_mask,
                "_bind_transaction_id",
            ].fillna("").astype(str).tolist()
            if value
        }

        def transaction_overlaps_request(transaction: BindTransaction) -> bool:
            if transaction.transaction_id in row_transaction_ids:
                return True
            return any(
                int(transaction_start) <= int(request_end)
                and int(request_start) <= int(transaction_end)
                for transaction_start, transaction_end in transaction.frame_ranges
                for request_start, request_end in requested_ranges
            )

        affected = [
            transaction
            for transaction in self.transactions.values()
            if transaction.effective
            and transaction.manual_track_name == str(manual_track_name)
            and transaction_overlaps_request(transaction)
        ]
        if not affected:
            if restore_candidate and not self.candidates.empty:
                candidate_frames = pd.to_numeric(
                    self.candidates.get("manual_frame_aligned"),
                    errors="coerce",
                ).round().astype("Int64")
                candidate_mask = (
                    self.candidates.get(
                        "manual_track_name",
                        pd.Series("", index=self.candidates.index),
                    ).astype(str).eq(str(manual_track_name))
                    & candidate_frames.isin(sorted(frame_set))
                )
                self._release_candidate_transaction(candidate_mask)
                manual_only = self.manual_only_frames.get(
                    str(manual_track_name)
                )
                if manual_only is not None:
                    manual_only.difference_update(frame_set)
                    if not manual_only:
                        self.manual_only_frames.pop(
                            str(manual_track_name), None
                        )
                self.candidate_revision += 1
            else:
                self.clear_candidate_to_manual_only(
                    manual_track_name, frame_set
                )
            if rebuild_snapshot:
                self.build_view_snapshot(
                    work,
                    scope_keys={
                        (str(manual_track_name), int(frame))
                        for frame in frame_set
                    },
                    copy_working=False,
                )
            return UnbindResult(work, 0, 0, [])

        restored_rows: list[dict[str, Any]] = []
        removed_count = 0
        modified_removed = 0
        affected_ids: list[str] = []
        unbound_frames: set[int] = set()
        unbound_manual_only_frames: set[int] = set()
        transaction_values = work["_bind_transaction_id"].fillna("").astype(str)
        existing_uids = set(work["_review_uid"].fillna("").astype(str))
        restored_source_uids: set[str] = set()
        restored_source_frames: set[tuple[str, int]] = set()
        replacement_source_ids: dict[tuple[str, int], int] = {}
        reserved_track_ids = self._all_reserved_ids(work)
        next_replacement_track_id = (max(reserved_track_ids) + 1) if reserved_track_ids else 1

        def replacement_track_id(transaction_id: str, source_track_id: int | None) -> int:
            nonlocal next_replacement_track_id
            key = (str(transaction_id), int(source_track_id or -1))
            existing = replacement_source_ids.get(key)
            if existing is not None:
                return int(existing)
            while next_replacement_track_id in reserved_track_ids:
                next_replacement_track_id += 1
            allocated = int(next_replacement_track_id)
            reserved_track_ids.add(allocated)
            replacement_source_ids[key] = allocated
            next_replacement_track_id += 1
            return allocated

        def restored_row_from_final(
            final_row: pd.Series,
            transaction_id: str,
            frame: int,
        ) -> dict[str, Any] | None:
            if _safe_bool(final_row.get("_bind_manual_only", False)):
                return None
            source_track_id = _safe_int(
                final_row.get("_bind_source_track_id"),
                _safe_int(final_row.get("manual_binding_source_track_id"), None),
            )
            restored = final_row.to_dict()
            if not all(
                math.isfinite(_safe_float(restored.get(column)))
                for column in ("x", "y", "w", "h")
            ):
                return None
            new_track_id = replacement_track_id(transaction_id, source_track_id)
            restored.update(
                {
                    "frame": int(frame),
                    "track_id": int(new_track_id),
                    "raw_track_id": int(new_track_id),
                    "matched": False,
                    "match_status": "",
                    "manual_binding_state": "",
                    "manual_binding_finalized": 0,
                    "manual_binding_manual_only": 0,
                    "manual_binding_position_source": "",
                    "manual_binding_source_track_id": np.nan,
                    "manual_track_name": "",
                    "manual_match_status": "",
                    "_review_uid": _new_uid("restored-source"),
                    "_bind_transaction_id": "",
                    "_bind_manual_track": "",
                    "_bind_source_uid": "",
                    "_bind_source_track_id": np.nan,
                    "_bind_derived": False,
                    "_bind_manual_only": False,
                    "_bind_modified": False,
                    "_bind_revision": self.binding_revision + 1,
                }
            )
            return restored

        for transaction in affected:
            transaction_mask = transaction_values.eq(transaction.transaction_id)
            frame_values = work_frames.reindex(work.index)
            current_transaction_frames = set(
                frame_values.loc[transaction_mask].dropna().astype(int).tolist()
            )
            all_transaction_frames = set(transaction.frames) | current_transaction_frames
            overlap = frame_set.intersection(all_transaction_frames)
            unbound_frames.update(int(frame) for frame in overlap)
            remove_mask = transaction_mask & frame_values.isin(sorted(overlap))
            removed_final_rows = work.loc[remove_mask].copy()
            unbound_manual_only_frames.update(
                int(value)
                for value in frame_values.loc[
                    remove_mask
                    & work["_bind_manual_only"].fillna(False).astype(bool)
                ].dropna().astype(int).tolist()
            )
            modified_removed += int(
                work.loc[remove_mask, "_bind_modified"].fillna(False).astype(bool).sum()
            )
            removed_count += int(remove_mask.sum())
            existing_uids.difference_update(
                work.loc[remove_mask, "_review_uid"].fillna("").astype(str)
            )
            work = work.loc[~remove_mask].copy()
            transaction_values = transaction_values.loc[~remove_mask]

            if not self.consumed_sources.empty:
                consumed_frame_values = pd.to_numeric(
                    self.consumed_sources.get("_consumed_frame", self.consumed_sources.get("frame")),
                    errors="coerce",
                ).round().astype("Int64")
                restore_mask = (
                    self.consumed_sources["_consumed_transaction_id"].astype(str).eq(
                        transaction.transaction_id
                    )
                    & consumed_frame_values.isin(sorted(overlap))
                )
                for _, source in self.consumed_sources.loc[restore_mask].iterrows():
                    restored = source.drop(
                        labels=[
                            "_consumed_transaction_id",
                            "_consumed_manual_track",
                            "_consumed_frame",
                        ],
                        errors="ignore",
                    ).to_dict()
                    restored_rows.append(restored)
                    restored_frame = _safe_int(restored.get("frame"), None)
                    if restored_frame is not None:
                        restored_source_frames.add(
                            (str(transaction.transaction_id), int(restored_frame))
                        )
                    restored_source_uids.add(
                        str(restored.get("_review_uid", ""))
                    )
                self.consumed_sources = self.consumed_sources.loc[~restore_mask].copy()

            # Saved CSVs intentionally omit the consumed automatic rows. After
            # reopening, release each detected Final row as a new editable
            # automatic trajectory using the Final geometry itself. A fresh ID
            # prevents collisions with both existing automatic and Final IDs.
            for _, final_row in removed_final_rows.iterrows():
                final_frame = _safe_int(final_row.get("frame"), None)
                if final_frame is None or (
                    str(transaction.transaction_id), int(final_frame)
                ) in restored_source_frames:
                    continue
                restored = restored_row_from_final(
                    final_row,
                    str(transaction.transaction_id),
                    int(final_frame),
                )
                if restored is not None:
                    restored_rows.append(restored)
                    restored_source_frames.add(
                        (str(transaction.transaction_id), int(final_frame))
                    )

            remaining = sorted(all_transaction_frames - overlap)
            transaction.frame_ranges = _contiguous_ranges(remaining)
            transaction.created_uids = [
                uid
                for uid in transaction.created_uids
                if uid in existing_uids
            ]
            transaction.manual_only_uids = [
                uid for uid in transaction.manual_only_uids if uid in set(transaction.created_uids)
            ]
            transaction.source_uids = [
                uid
                for uid in transaction.source_uids
                if uid not in restored_source_uids
            ]
            transaction.effective = bool(remaining)
            affected_ids.append(transaction.transaction_id)

        if restored_rows:
            unique_restored = [
                row for row in restored_rows if str(row.get("_review_uid", "")) not in existing_uids
            ]
            if unique_restored:
                work = pd.concat([work, pd.DataFrame(unique_restored)], ignore_index=True, sort=False)
        if unbound_frames and not self.candidates.empty:
            candidate_frames = pd.to_numeric(
                self.candidates.get("manual_frame_aligned"), errors="coerce"
            ).round().astype("Int64")
            candidate_mask = (
                self.candidates.get(
                    "manual_track_name",
                    pd.Series("", index=self.candidates.index),
                )
                .astype(str)
                .eq(str(manual_track_name))
                & candidate_frames.isin(sorted(unbound_frames))
            )
            if restore_candidate:
                detected_mask = candidate_mask & ~candidate_frames.isin(
                    sorted(unbound_manual_only_frames)
                )
                manual_mask = candidate_mask & candidate_frames.isin(
                    sorted(unbound_manual_only_frames)
                )
                self._release_candidate_transaction(detected_mask)
                self._clear_candidate_binding(
                    manual_mask,
                    review_state="",
                    match_status="manual_only",
                )
            else:
                self._clear_candidate_binding(
                    candidate_mask,
                    review_state="",
                    match_status="manual_only",
                )
            self.candidate_revision += 1
        if unbound_frames:
            if restore_candidate:
                manual_only = self.manual_only_frames.setdefault(
                    str(manual_track_name), set()
                )
                manual_only.difference_update(unbound_frames)
                manual_only.update(unbound_manual_only_frames)
                if not manual_only:
                    self.manual_only_frames.pop(
                        str(manual_track_name), None
                    )
            else:
                self.manual_only_frames.setdefault(
                    str(manual_track_name), set()
                ).update(int(frame) for frame in unbound_frames)
        self.binding_revision += 1
        # ``work`` already owns the result after the row filtering/concat
        # above.  Re-copying the complete annotation table here made a
        # single-frame unbind scale with the full bout a second time.
        work = self.ensure_working_columns(work, copy_frame=False)
        if rebuild_snapshot:
            self.build_view_snapshot(
                work,
                scope_keys={
                    (str(manual_track_name), int(frame))
                    for frame in frame_set
                },
                copy_working=False,
            )
        return UnbindResult(
            working_df=work,
            restored_count=len(restored_rows),
            removed_count=removed_count,
            affected_transactions=affected_ids,
            modified_rows_removed=modified_removed,
        )

    def clear_candidate_to_manual_only(
        self,
        manual_track_name: str,
        frames: Iterable[int],
    ) -> None:
        """Dismiss candidates without searching for a replacement."""
        name = str(manual_track_name).strip()
        self._require_track_unlocked(name)
        frame_set = {int(value) for value in frames}
        if not name or not frame_set:
            return
        self.manual_only_frames.setdefault(name, set()).update(frame_set)
        if not self.candidates.empty:
            aligned = pd.to_numeric(
                self.candidates.get("manual_frame_aligned"), errors="coerce"
            ).round().astype("Int64")
            mask = (
                self.candidates.get(
                    "manual_track_name",
                    pd.Series("", index=self.candidates.index),
                )
                .astype(str)
                .eq(name)
                & aligned.isin(sorted(frame_set))
            )
            self._clear_candidate_binding(
                mask,
                review_state="",
                match_status="manual_only",
            )
        self.candidate_revision += 1
        self.binding_revision += 1

    def ignore(self, manual_track_name: str, frames: Iterable[int]) -> None:
        self._require_track_unlocked(manual_track_name)
        frame_set = self.ignored_frames.setdefault(str(manual_track_name), set())
        frame_set.update(int(value) for value in frames)
        if not self.candidates.empty:
            aligned = pd.to_numeric(
                self.candidates.get("manual_frame_aligned"), errors="coerce"
            ).round().astype("Int64")
            mask = (
                self.candidates["manual_track_name"].astype(str).eq(str(manual_track_name))
                & aligned.isin(sorted(frame_set))
            )
            self._clear_candidate_binding(
                mask,
                review_state="Ignored",
                match_status="manual_ignore",
            )
            self.candidate_revision += 1
        self.binding_revision += 1

    def restore_ignored(
        self, manual_track_name: str, frames: Iterable[int]
    ) -> None:
        """Return ignored manual frames to an unreviewed manual-only state."""
        name = str(manual_track_name).strip()
        self._require_track_unlocked(name)
        requested = {int(value) for value in frames}
        if not name or not requested:
            raise ValueError("One manual track and at least one frame are required.")
        ignored = self.ignored_frames.get(name, set())
        restored = set(ignored).intersection(requested)
        if not restored:
            return
        ignored.difference_update(restored)
        if ignored:
            self.ignored_frames[name] = ignored
        else:
            self.ignored_frames.pop(name, None)
        if not self.candidates.empty:
            aligned = pd.to_numeric(
                self.candidates.get("manual_frame_aligned"), errors="coerce"
            ).round().astype("Int64")
            mask = (
                self.candidates["manual_track_name"].astype(str).eq(name)
                & aligned.isin(sorted(restored))
                & self.candidates.get(
                    "review_state", pd.Series("", index=self.candidates.index)
                ).fillna("").astype(str).str.strip().str.lower().eq("ignored")
            )
            self._clear_candidate_binding(
                mask,
                review_state="",
                match_status="manual_only",
            )
            self.candidate_revision += 1
        self.binding_revision += 1

    def _clear_candidate_binding(
        self,
        mask: pd.Series,
        *,
        review_state: str,
        match_status: str,
    ) -> None:
        """Remove the automatic-candidate relationship without removing manual rows."""
        if self.candidates.empty or not bool(mask.any()):
            return
        text_defaults = {
            "source_uid": "",
            "matched_detection_class": "",
            "bind_transaction_id": "",
            "merge_position_mode": "",
        }
        numeric_defaults = {
            "det_row_id": np.nan,
            "detection_track_id": np.nan,
            "detection_frame": np.nan,
            "match_distance_px": np.nan,
            "median_distance_px": np.nan,
            "candidate_score": np.nan,
            "bound_final_id": np.nan,
        }
        for column, value in text_defaults.items():
            if column in self.candidates.columns:
                self.candidates.loc[mask, column] = value
        for column, value in numeric_defaults.items():
            if column in self.candidates.columns:
                self.candidates.loc[mask, column] = value
        self.candidates.loc[mask, "review_state"] = str(review_state)
        self.candidates.loc[mask, "match_status"] = str(match_status)

    def invalidate_candidate_sources(
        self,
        *,
        source_uids: Iterable[str] = (),
        auto_track_ids: Iterable[int] = (),
        frames: Iterable[int] = (),
    ) -> tuple[set[str], set[int]]:
        """Invalidate unresolved candidates whose automatic source was edited.

        Confirmed transactions remain authoritative until an explicit Unbind or
        transaction edit. Candidate rows are cleared immediately so views cannot
        continue displaying a deleted automatic box while a local rematch runs.
        """
        if self.candidates.empty:
            return set(), set()
        uid_set = {
            str(value).strip()
            for value in source_uids
            if str(value).strip()
        }
        auto_id_set = {
            int(value)
            for value in auto_track_ids
            if _safe_int(value, None) is not None
        }
        frame_set = {
            int(value)
            for value in frames
            if _safe_int(value, None) is not None
        }
        if not uid_set and not auto_id_set:
            return set(), set()

        review = self.candidates.get(
            "review_state",
            pd.Series("", index=self.candidates.index),
        ).fillna("").astype(str).str.strip().str.lower()
        unresolved = review.isin({"", "candidate", "stale", "conflict", "rejected"})
        mask = pd.Series(False, index=self.candidates.index, dtype=bool)
        if uid_set:
            candidate_uids = self.candidates.get(
                "source_uid",
                pd.Series("", index=self.candidates.index),
            ).fillna("").astype(str)
            mask |= candidate_uids.isin(uid_set)
        if auto_id_set:
            candidate_auto_ids = pd.to_numeric(
                self.candidates.get(
                    "detection_track_id",
                    pd.Series(np.nan, index=self.candidates.index),
                ),
                errors="coerce",
            ).round().astype("Int64")
            auto_mask = candidate_auto_ids.isin(sorted(auto_id_set))
            if frame_set:
                aligned = pd.to_numeric(
                    self.candidates.get(
                        "manual_frame_aligned",
                        pd.Series(np.nan, index=self.candidates.index),
                    ),
                    errors="coerce",
                ).round().astype("Int64")
                detected = pd.to_numeric(
                    self.candidates.get(
                        "detection_frame",
                        pd.Series(np.nan, index=self.candidates.index),
                    ),
                    errors="coerce",
                ).round().astype("Int64")
                auto_mask &= (
                    aligned.isin(sorted(frame_set))
                    | detected.isin(sorted(frame_set))
                )
            mask |= auto_mask
        mask &= unresolved
        if not bool(mask.any()):
            return set(), set()

        names = {
            str(value).strip()
            for value in self.candidates.loc[mask, "manual_track_name"]
            .fillna("")
            .astype(str)
            .tolist()
            if str(value).strip()
        }
        aligned = pd.to_numeric(
            self.candidates.loc[mask, "manual_frame_aligned"],
            errors="coerce",
        ).dropna().round().astype(int)
        affected_frames = {int(value) for value in aligned.tolist()}
        self._clear_candidate_binding(
            mask,
            review_state="",
            match_status="manual_fill",
        )
        self.candidate_revision += 1
        return names, affected_frames

    def _release_candidate_transaction(self, mask: pd.Series) -> None:
        """Drop stale Final-transaction metadata without discarding a candidate.

        A missing/edited Final row can temporarily invalidate a transaction
        while the candidate itself is still valid.  Reconciliation must not
        turn that transient condition into a persistent manual-only decision.
        """
        if self.candidates.empty or not bool(mask.any()):
            return
        if "bind_transaction_id" in self.candidates.columns:
            self.candidates.loc[mask, "bind_transaction_id"] = ""
        if "bound_final_id" in self.candidates.columns:
            self.candidates.loc[mask, "bound_final_id"] = np.nan

        source_present = self.candidates.get(
            "source_uid",
            pd.Series("", index=self.candidates.index),
        ).fillna("").astype(str).str.strip().ne("")
        auto_present = pd.to_numeric(
            self.candidates.get(
                "detection_track_id",
                pd.Series(np.nan, index=self.candidates.index),
            ),
            errors="coerce",
        ).notna()
        matched_status = self.candidates.get(
            "match_status",
            pd.Series("", index=self.candidates.index),
        ).fillna("").astype(str).str.lower().isin(
            {"matched", "matched_manual_override", "matched_auto_extension"}
        )
        candidate_mask = mask & (source_present | auto_present | matched_status)
        manual_mask = mask & ~candidate_mask
        self.candidates.loc[candidate_mask, "review_state"] = "Candidate"
        if bool(manual_mask.any()):
            self.candidates.loc[manual_mask, "review_state"] = ""
            self.candidates.loc[manual_mask, "match_status"] = "manual_fill"

    def reject(
        self,
        manual_track_name: str,
        frames: Iterable[int],
        *,
        auto_track_id: int | None = None,
    ) -> pd.DataFrame:
        """Dismiss the current candidate and keep the range as Manual-only."""
        name = str(manual_track_name).strip()
        self._require_track_unlocked(name)
        frame_set = sorted({int(value) for value in frames})
        if not name or not frame_set:
            raise ValueError("One manual track and at least one frame are required.")
        if self.candidates.empty:
            self.clear_candidate_to_manual_only(name, frame_set)
            return self.candidates.copy()

        aligned = pd.to_numeric(
            self.candidates.get("manual_frame_aligned"), errors="coerce"
        ).round().astype("Int64")
        names = self.candidates.get(
            "manual_track_name", pd.Series("", index=self.candidates.index)
        ).astype(str)
        for frame in frame_set:
            frame_mask = names.eq(name) & aligned.eq(frame)
            selected_mask = frame_mask.copy()
            if auto_track_id is not None:
                candidate_auto_ids = pd.to_numeric(
                    self.candidates.get("detection_track_id"),
                    errors="coerce",
                ).round().astype("Int64")
                selected_mask &= candidate_auto_ids.eq(int(auto_track_id))
                self.rejected_auto_track_ids.setdefault(name, {}).setdefault(
                    frame,
                    set(),
                ).add(int(auto_track_id))
            else:
                candidate = self._candidate_for_frame(name, frame)
                if candidate is None:
                    continue
                source_uid = str(candidate.get("source_uid", "")).strip()
                candidate_uid = str(candidate.get("_candidate_uid", "")).strip()
                rejection_key = source_uid or candidate_uid
                if not rejection_key:
                    continue
                self.rejected_source_uids.setdefault(name, {}).setdefault(
                    frame, set()
                ).add(rejection_key)
                if source_uid:
                    selected_mask &= self.candidates["source_uid"].astype(str).eq(
                        source_uid
                    )
                else:
                    selected_mask &= self.candidates["_candidate_uid"].astype(str).eq(
                        candidate_uid
                    )
            if bool(selected_mask.any()):
                source_uids = (
                    self.candidates.loc[selected_mask, "source_uid"]
                    .fillna("")
                    .astype(str)
                )
                candidate_uids = (
                    self.candidates.loc[selected_mask, "_candidate_uid"]
                    .fillna("")
                    .astype(str)
                )
                rejection_keys = {
                    source_uid
                    if source_uid and source_uid.lower() != "nan"
                    else candidate_uid
                    for source_uid, candidate_uid in zip(
                        source_uids.tolist(),
                        candidate_uids.tolist(),
                    )
                    if (
                        source_uid
                        and source_uid.lower() != "nan"
                    )
                    or (
                        candidate_uid
                        and candidate_uid.lower() != "nan"
                    )
                }
                if rejection_keys:
                    self.rejected_source_uids.setdefault(name, {}).setdefault(
                        frame,
                        set(),
                    ).update(rejection_keys)
            self.candidates.loc[selected_mask, "review_state"] = "Rejected"
        # Reject is a terminal decision for the visible candidate. Do not
        # immediately expose a second candidate; the reviewed range becomes
        # Manual-only until the user explicitly runs Match again.
        self.clear_candidate_to_manual_only(name, frame_set)
        return self.candidates.copy()

    def mark_working_rows_modified(
        self,
        working_df: pd.DataFrame,
        *,
        uids: Iterable[str] = (),
        transaction_ids: Iterable[str] = (),
    ) -> pd.DataFrame:
        work = self.ensure_working_columns(working_df)
        mask = pd.Series(False, index=work.index)
        uid_set = {str(value) for value in uids}
        transaction_set = {str(value) for value in transaction_ids}
        if uid_set:
            mask |= work["_review_uid"].astype(str).isin(uid_set)
        if transaction_set:
            mask |= work["_bind_transaction_id"].astype(str).isin(transaction_set)
        bind_mask = mask & work["_bind_derived"].fillna(False).astype(bool)
        if bool(bind_mask.any()):
            work.loc[bind_mask, "_bind_modified"] = True
            for transaction_id in work.loc[bind_mask, "_bind_transaction_id"].astype(str).unique():
                transaction = self.transactions.get(transaction_id)
                if transaction is not None:
                    transaction.modified = True
                    if self.is_track_finalized(transaction.manual_track_name):
                        self.modified_finalized_tracks.add(
                            transaction.manual_track_name
                        )
        return work

    def synchronize_working_state(self, working_df: pd.DataFrame) -> None:
        """Compatibility wrapper for the authoritative reconciliation pass."""
        self.reconcile_working_state(working_df)

    def reconcile_working_state(
        self,
        working_df: pd.DataFrame,
    ) -> BindingViewSnapshot:
        """Reconcile transactions and candidates against the actual annotations.

        ``working_df`` is authoritative. A transaction cannot retain frames or
        Final UIDs that no longer exist in it. This method deliberately does not
        mutate annotation rows; it repairs the model/view state around them.
        """
        # Candidate state is stored separately. Only Final annotation rows
        # participate in reconciling transactions and rendering Binding state.
        final = (working_df["_bind_derived"].fillna(False).astype(bool)
                 if "_bind_derived" in working_df else pd.Series(False, index=working_df.index))
        for column, value in (("manual_binding_state", "final"), ("manual_match_status", "matched_final")):
            if column in working_df:
                final |= working_df[column].fillna("").astype(str).str.strip().str.lower().eq(value)
        work = self.ensure_working_columns(working_df.loc[final])
        changed = False
        derived = work["_bind_derived"].fillna(False).astype(bool)
        transaction_ids = work["_bind_transaction_id"].fillna("").astype(str)
        manual_names = work["_bind_manual_track"].fillna("").astype(str)
        frame_source = work.get(
            "frame",
            pd.Series(np.nan, index=work.index, dtype=float),
        )
        frames = pd.to_numeric(frame_source, errors="coerce").round().astype("Int64")
        uids = work["_review_uid"].fillna("").astype(str)

        # Persisted CSV/Recovery rows can outlive the in-memory transaction
        # dictionary. Reconstruct those transactions from the authoritative
        # Final rows before reconciling them, otherwise the UI can show
        # Confirmed rows while the audit reports an unknown transaction.
        persisted_transaction_ids = {
            str(value).strip()
            for value in transaction_ids.loc[derived].tolist()
            if str(value).strip()
        }
        for transaction_id in sorted(
            persisted_transaction_ids - set(self.transactions)
        ):
            current_mask = derived & transaction_ids.eq(transaction_id)
            current_names = [
                str(value).strip()
                for value in manual_names.loc[current_mask].tolist()
                if str(value).strip()
            ]
            if not current_names:
                continue
            manual_name = current_names[0]
            current_frames = sorted(
                {
                    int(value)
                    for value in frames.loc[current_mask].dropna().tolist()
                }
            )
            if not current_frames:
                continue
            current_rows = work.loc[current_mask]
            final_ids = (
                pd.to_numeric(current_rows.get("track_id"), errors="coerce")
                .dropna()
                .round()
                .astype(int)
                .tolist()
            )
            if not final_ids:
                continue
            source_uids = list(
                dict.fromkeys(
                    str(value).strip()
                    for value in current_rows.get(
                        "_bind_source_uid",
                        pd.Series("", index=current_rows.index),
                    ).fillna("").astype(str).tolist()
                    if str(value).strip()
                )
            )
            created_uids = [
                str(value).strip()
                for value in uids.loc[current_mask].tolist()
                if str(value).strip()
            ]
            manual_only_mask = (
                current_mask
                & work["_bind_manual_only"].fillna(False).astype(bool)
            )
            manual_only_uids = [
                str(value).strip()
                for value in uids.loc[manual_only_mask].tolist()
                if str(value).strip()
            ]
            source_values = (
                current_rows.get(
                    "manual_binding_position_source",
                    pd.Series("", index=current_rows.index),
                )
                .fillna("")
                .astype(str)
                .str.strip()
            )
            source_values = source_values.loc[source_values.ne("")]
            self.transactions[transaction_id] = BindTransaction(
                transaction_id=transaction_id,
                manual_track_name=manual_name,
                frame_ranges=_contiguous_ranges(current_frames),
                final_track_id=int(final_ids[0]),
                source_uids=source_uids,
                created_uids=created_uids,
                manual_only_uids=manual_only_uids,
                position_source=(
                    str(source_values.iloc[0])
                    if not source_values.empty
                    else (
                        "manual"
                        if len(manual_only_uids) == len(created_uids)
                        else "detected"
                    )
                ),
                modified=bool(
                    current_rows["_bind_modified"]
                    .fillna(False)
                    .astype(bool)
                    .any()
                ),
                effective=True,
            )
            self.final_id_by_manual.setdefault(manual_name, int(final_ids[0]))
            changed = True

        for transaction in self.transactions.values():
            current_mask = (
                derived
                & transaction_ids.eq(str(transaction.transaction_id))
                & manual_names.eq(str(transaction.manual_track_name))
            )
            current = work.loc[current_mask].copy()
            current_frames = sorted(
                {
                    int(value)
                    for value in frames.loc[current_mask].dropna().tolist()
                }
            )
            current_uids = [
                str(value)
                for value in uids.loc[current_mask].tolist()
                if str(value).strip()
            ]
            current_manual_only_uids = [
                str(value)
                for value in uids.loc[
                    current_mask
                    & work["_bind_manual_only"].fillna(False).astype(bool)
                ].tolist()
                if str(value).strip()
            ]
            current_source_uids = [
                str(value)
                for value in work.loc[
                    current_mask, "_bind_source_uid"
                ].fillna("").astype(str).tolist()
                if str(value).strip()
            ]

            new_ranges = _contiguous_ranges(current_frames)
            new_effective = bool(current_frames)
            if transaction.frame_ranges != new_ranges:
                transaction.frame_ranges = new_ranges
                changed = True
            if transaction.created_uids != current_uids:
                transaction.created_uids = current_uids
                changed = True
            if transaction.manual_only_uids != current_manual_only_uids:
                transaction.manual_only_uids = current_manual_only_uids
                changed = True
            valid_sources = list(dict.fromkeys(current_source_uids))
            if transaction.source_uids != valid_sources:
                transaction.source_uids = valid_sources
                changed = True
            if transaction.effective != new_effective:
                transaction.effective = new_effective
                changed = True
            modified = bool(
                not current.empty
                and current["_bind_modified"].fillna(False).astype(bool).any()
            )
            if transaction.modified != modified:
                transaction.modified = modified
                changed = True

        valid_transaction_ids = {
            transaction.transaction_id
            for transaction in self.transactions.values()
            if transaction.effective
        }
        if not self.candidates.empty:
            candidate_transactions = self.candidates.get(
                "bind_transaction_id",
                pd.Series("", index=self.candidates.index),
            ).fillna("").astype(str)
            stale_binding = (
                candidate_transactions.str.strip().ne("")
                & ~candidate_transactions.isin(valid_transaction_ids)
            )
            if bool(stale_binding.any()):
                self._release_candidate_transaction(stale_binding)
                changed = True

            aligned = pd.to_numeric(
                self.candidates.get("manual_frame_aligned"),
                errors="coerce",
            ).round().astype("Int64")
            candidate_names = self.candidates.get(
                "manual_track_name",
                pd.Series("", index=self.candidates.index),
            ).fillna("").astype(str)
            actual_transaction_frames = {
                (
                    str(transaction_id),
                    str(manual_name),
                    int(frame),
                )
                for transaction_id, manual_name, frame in zip(
                    transaction_ids.loc[derived].tolist(),
                    manual_names.loc[derived].tolist(),
                    frames.loc[derived].tolist(),
                )
                if str(transaction_id).strip()
                and str(manual_name).strip()
                and not pd.isna(frame)
            }
            bound_without_final = candidate_transactions.str.strip().ne("") & pd.Series(
                [
                    (
                        str(transaction_id),
                        str(manual_name),
                        int(frame),
                    )
                    not in actual_transaction_frames
                    if not pd.isna(frame)
                    else True
                    for transaction_id, manual_name, frame in zip(
                        candidate_transactions.tolist(),
                        candidate_names.tolist(),
                        aligned.tolist(),
                    )
                ],
                index=self.candidates.index,
                dtype=bool,
            )
            if bool(bound_without_final.any()):
                self._release_candidate_transaction(bound_without_final)
                changed = True
            for transaction in self.transactions.values():
                if not transaction.effective:
                    continue
                mask = (
                    candidate_names.eq(transaction.manual_track_name)
                    & aligned.isin(transaction.frames)
                )
                if not bool(mask.any()):
                    continue
                state = (
                    "Confirmed \u00b7 Modified"
                    if transaction.modified
                    else "Confirmed"
                )
                self.candidates.loc[mask, "review_state"] = state
                self.candidates.loc[
                    mask, "bound_final_id"
                ] = transaction.final_track_id
                self.candidates.loc[
                    mask, "bind_transaction_id"
                ] = transaction.transaction_id

        if changed:
            self.binding_revision += 1
        for manual_name, fingerprint in list(self.finalized_tracks.items()):
            current = self._final_rows_fingerprint(
                work, manual_track_name=manual_name
            )
            if current != fingerprint:
                self.modified_finalized_tracks.add(manual_name)
            else:
                self.modified_finalized_tracks.discard(manual_name)
        return self.build_view_snapshot(work, copy_working=False)

    @property
    def view_snapshot(self) -> BindingViewSnapshot:
        return self._view_snapshot

    def build_view_snapshot(
        self,
        working_df: pd.DataFrame,
        *,
        scope_keys: Iterable[tuple[str, int]] | None = None,
        copy_working: bool = True,
    ) -> BindingViewSnapshot:
        """Build one immutable per-frame state for every Binding consumer."""
        work = self.ensure_working_columns(
            working_df,
            copy_frame=bool(copy_working),
        )
        scoped = (
            {
                (str(name).strip(), int(frame))
                for name, frame in scope_keys
                if str(name).strip()
            }
            if scope_keys is not None
            else None
        )
        states: dict[tuple[str, int], BindingFrameState] = (
            dict(self._view_snapshot.frames)
            if scoped is not None
            else {}
        )
        if scoped is not None:
            for key in scoped:
                states.pop(key, None)

        candidate_names: set[str] = set()
        if not self.candidates.empty:
            raw_candidate_names = self.candidates.get(
                "manual_track_name",
                pd.Series("", index=self.candidates.index),
            ).fillna("").astype(str).str.strip()
            candidate_frames = pd.to_numeric(
                self.candidates.get("manual_frame_aligned"),
                errors="coerce",
            ).round().astype("Int64")
            valid_candidate_keys = {
                (str(name), int(frame))
                for name, frame in zip(
                    raw_candidate_names.tolist(),
                    candidate_frames.tolist(),
                )
                if str(name).strip() and not pd.isna(frame)
            }
            if scoped is not None:
                valid_candidate_keys.intersection_update(scoped)
            candidate_names = {name for name, _frame in valid_candidate_keys}
            best_candidates = self._best_candidate_rows(
                manual_track_names=candidate_names if scoped is not None else None,
                frames=(
                    {frame for _name, frame in valid_candidate_keys}
                    if scoped is not None
                    else None
                ),
            )
            for name, frame in sorted(valid_candidate_keys):
                candidate = best_candidates.get((name, frame))
                ignored = frame in self.ignored_frames.get(name, set())
                manual_only = frame in self.manual_only_frames.get(name, set())
                if ignored:
                    states[(name, frame)] = BindingFrameState(
                        manual_track_name=name,
                        frame=frame,
                        match_status="manual_ignore",
                        review_state="Ignored",
                        mode="manual_only",
                        ignored=True,
                        manual_only=True,
                    )
                    continue
                if candidate is None:
                    states[(name, frame)] = BindingFrameState(
                        manual_track_name=name,
                        frame=frame,
                        match_status="manual_only" if manual_only else "",
                        mode="manual_only" if manual_only else "",
                        manual_only=manual_only,
                    )
                    continue
                auto_id = _safe_int(candidate.get("detection_track_id"), None)
                review_state = self._normalise_review_state(
                    candidate.get("review_state", "")
                )
                match_status = str(
                    candidate.get("match_status", "") or ""
                ).strip()
                mode = (
                    "candidate"
                    if review_state in {"Candidate", "Stale", "Conflict"}
                    and auto_id is not None
                    else ("manual_only" if auto_id is None else "candidate")
                )
                states[(name, frame)] = BindingFrameState(
                    manual_track_name=name,
                    frame=frame,
                    match_status=match_status,
                    review_state=review_state,
                    mode=mode,
                    candidate_auto_id=auto_id,
                    matched_class=str(
                        candidate.get("matched_detection_class", "") or ""
                    ).strip(),
                    transaction_id=str(
                        candidate.get("bind_transaction_id", "") or ""
                    ).strip(),
                    source_uid=str(
                        candidate.get("source_uid", "") or ""
                    ).strip(),
                    position_source=str(
                        candidate.get("position_source_policy", "detected")
                        or "detected"
                    ).strip(),
                    distance_px=_safe_float(
                        candidate.get(
                            "match_distance_px",
                            candidate.get("median_distance_px", math.nan),
                        )
                    ),
                    candidate_frame=_safe_int(
                        candidate.get(
                            "_candidate_source_frame",
                            candidate.get(
                                "detection_frame",
                                candidate.get("matched_frame"),
                            ),
                        ),
                        frame,
                    ),
                    candidate_x=_safe_float(
                        candidate.get(
                            "_candidate_source_x",
                            candidate.get("matched_x_px"),
                        )
                    ),
                    candidate_y=_safe_float(
                        candidate.get(
                            "_candidate_source_y",
                            candidate.get("matched_y_px"),
                        )
                    ),
                    candidate_w=_safe_float(
                        candidate.get("_candidate_source_w")
                    ),
                    candidate_h=_safe_float(
                        candidate.get("_candidate_source_h")
                    ),
                    candidate_confidence=_safe_float(
                        candidate.get(
                            "_candidate_source_confidence",
                            candidate.get("matched_confidence"),
                        )
                    ),
                    manual_only=(auto_id is None),
                )

        derived = work["_bind_derived"].fillna(False).astype(bool)
        if scoped is not None and bool(derived.any()):
            scoped_names = {name for name, _frame in scoped}
            scoped_frames = {frame for _name, frame in scoped}
            work_frames = pd.to_numeric(
                work.get("frame"), errors="coerce"
            ).round().astype("Int64")
            work_names = work.get(
                "_bind_manual_track",
                pd.Series("", index=work.index),
            ).fillna("").astype(str).str.strip()
            if "manual_track_name" in work.columns:
                public_names = (
                    work["manual_track_name"].fillna("").astype(str).str.strip()
                )
                work_names = work_names.where(work_names.ne(""), public_names)
            # Reduce the usually large Final-row frame before copying it.  The
            # exact (name, frame) filter below is retained because this first
            # mask deliberately uses the faster Cartesian pre-filter.
            derived &= work_names.isin(scoped_names) & work_frames.isin(scoped_frames)
        derived_rows = work.loc[derived].copy()
        if not derived_rows.empty:
            derived_rows["_frame_i"] = pd.to_numeric(
                derived_rows.get("frame"), errors="coerce"
            ).round().astype("Int64")
            derived_rows = derived_rows.dropna(subset=["_frame_i"])
            if scoped is not None and not derived_rows.empty:
                derived_names = derived_rows.get(
                    "_bind_manual_track",
                    pd.Series("", index=derived_rows.index),
                ).fillna("").astype(str).str.strip()
                if "manual_track_name" in derived_rows.columns:
                    public_names = (
                        derived_rows["manual_track_name"]
                        .fillna("")
                        .astype(str)
                        .str.strip()
                    )
                    derived_names = derived_names.where(
                        derived_names.ne(""),
                        public_names,
                    )
                derived_rows = derived_rows.loc[
                    [
                        (str(name), int(frame)) in scoped
                        for name, frame in zip(
                            derived_names.tolist(),
                            derived_rows["_frame_i"].tolist(),
                        )
                    ]
                ].copy()
            for _, row in derived_rows.iterrows():
                name = str(row.get("_bind_manual_track", "") or "").strip()
                if not name:
                    name = str(row.get("manual_track_name", "") or "").strip()
                if not name:
                    continue
                frame = int(row["_frame_i"])
                transaction_id = str(
                    row.get("_bind_transaction_id", "") or ""
                ).strip()
                transaction = self.transactions.get(transaction_id)
                modified = _safe_bool(
                    row.get("_bind_modified", False)
                ) or bool(transaction is not None and transaction.modified)
                position_source = str(
                    (
                        transaction.position_source
                        if transaction is not None
                        else ""
                    )
                    or row.get("manual_binding_position_source", "")
                    or "detected"
                ).strip().lower()
                if position_source == "auto":
                    position_source = "detected"
                manual_only = _safe_bool(row.get("_bind_manual_only", False))
                actual_position_source = (
                    "manual"
                    if manual_only
                    else str(
                        row.get("manual_binding_position_source", "")
                        or position_source
                    ).strip().lower()
                )
                if actual_position_source == "auto":
                    actual_position_source = "detected"
                source_uid = str(row.get("_bind_source_uid", "") or "").strip()
                candidate_state = states.get((name, frame))
                # A formal Final row is authoritative.  The candidate table may
                # still contain the pre-bind suggestion, especially after a
                # direct rebind to another automatic ID.
                candidate_auto_id = _safe_int(
                    row.get("_bind_source_track_id"),
                    None,
                )
                if candidate_auto_id is None:
                    candidate_auto_id = _safe_int(
                        row.get("manual_binding_source_track_id"),
                        None,
                    )
                if candidate_auto_id is None and source_uid:
                    consumed = self.consumed_sources
                    if not consumed.empty and "_review_uid" in consumed.columns:
                        source_rows = consumed.loc[
                            consumed["_review_uid"].fillna("").astype(str).eq(
                                source_uid
                            )
                        ]
                        if not source_rows.empty:
                            candidate_auto_id = _safe_int(
                                source_rows.iloc[0].get("track_id"), None
                            )
                if candidate_auto_id is None and candidate_state is not None:
                    candidate_auto_id = candidate_state.candidate_auto_id
                review_state = (
                    "Confirmed \u00b7 Modified" if modified else "Confirmed"
                )
                states[(name, frame)] = BindingFrameState(
                    manual_track_name=name,
                    frame=frame,
                    match_status="matched",
                    review_state=review_state,
                    mode=(
                        "manual_only"
                        if manual_only
                        else (actual_position_source or "detected")
                    ),
                    candidate_auto_id=(
                        None if manual_only else candidate_auto_id
                    ),
                    final_track_id=_safe_int(row.get("track_id"), None),
                    matched_class=str(row.get("class", "") or "").strip(),
                    transaction_id=transaction_id,
                    source_uid=source_uid,
                    final_uid=str(row.get("_review_uid", "") or "").strip(),
                    position_source=position_source,
                    manual_only=manual_only,
                    modified=modified,
                )

        all_names = sorted(
            candidate_names
            | {
                transaction.manual_track_name
                for transaction in self.transactions.values()
                if transaction.effective
            }
            | {
                name
                for name, _frame in states
                if str(name).strip()
            }
        )
        self._view_revision += 1
        self._view_snapshot = BindingViewSnapshot(
            revision=self._view_revision,
            candidate_revision=int(self.candidate_revision),
            binding_revision=int(self.binding_revision),
            frames=MappingProxyType(dict(sorted(states.items()))),
            track_names=tuple(all_names),
        )
        return self._view_snapshot

    @staticmethod
    def _final_rows_fingerprint(
        working_df: pd.DataFrame,
        manual_track_name: str | None = None,
    ) -> str:
        """Return a deterministic digest of formal rows derived from bindings."""
        if working_df.empty or "_bind_derived" not in working_df.columns:
            return hashlib.sha256(b"").hexdigest()
        rows = working_df.loc[
            working_df["_bind_derived"].fillna(False).astype(bool)
        ].copy()
        if manual_track_name is not None:
            rows = rows.loc[
                rows.get(
                    "_bind_manual_track", pd.Series("", index=rows.index)
                ).astype(str).eq(str(manual_track_name))
            ].copy()
        if rows.empty:
            return hashlib.sha256(b"").hexdigest()
        columns = [
            column
            for column in (
                "_review_uid",
                "_bind_transaction_id",
                "_bind_manual_track",
                "_bind_source_uid",
                "frame",
                "track_id",
                "class",
                "x",
                "y",
                "w",
                "h",
                "confidence",
                "detected",
            )
            if column in rows.columns
        ]
        rows = rows[columns].fillna("<NA>").astype(str)
        sort_columns = [
            column
            for column in ("_bind_transaction_id", "frame", "_review_uid")
            if column in rows.columns
        ]
        if sort_columns:
            rows = rows.sort_values(sort_columns, kind="stable")
        payload = rows.to_csv(index=False, lineterminator="\n").encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def mark_candidates_stale(
        self,
        *,
        frames: Iterable[int] = (),
        source_uids: Iterable[str] = (),
    ) -> None:
        """Invalidate only unconfirmed candidates touched by a normal edit."""
        if self.candidates.empty:
            return
        eligible = self.candidates["review_state"].astype(str).isin(
            ["Candidate", "Stale", "Conflict"]
        )
        frame_set = {int(value) for value in frames}
        uid_set = {str(value) for value in source_uids if str(value).strip()}
        affected = pd.Series(False, index=self.candidates.index)
        if frame_set:
            aligned = pd.to_numeric(
                self.candidates.get("manual_frame_aligned"),
                errors="coerce",
            ).round().astype("Int64")
            detection = pd.to_numeric(
                self.candidates.get(
                    "detection_frame",
                    pd.Series(pd.NA, index=self.candidates.index),
                ),
                errors="coerce",
            ).round().astype("Int64")
            affected |= aligned.isin(sorted(frame_set)) | detection.isin(sorted(frame_set))
        if uid_set:
            affected |= self.candidates.get(
                "source_uid",
                pd.Series("", index=self.candidates.index),
            ).fillna("").astype(str).isin(uid_set)
        if not frame_set and not uid_set:
            affected[:] = True
        self.candidates.loc[eligible & affected, "review_state"] = "Stale"
        self.candidate_revision += 1

    def audit(
        self,
        working_df: pd.DataFrame,
        manual_track_name: str | None = None,
        *,
        required_frames: Iterable[int] | None = None,
    ) -> list[BindingAuditIssue]:
        snapshot = self.reconcile_working_state(working_df)
        work = self.ensure_working_columns(working_df)
        issues: list[BindingAuditIssue] = []
        required = (
            {int(value) for value in required_frames}
            if required_frames is not None
            else None
        )
        unresolved_groups: dict[tuple[str, str, int | None], list[int]] = {}
        manual_only_groups: dict[str, list[int]] = {}
        for state in snapshot.frames.values():
            name = str(state.manual_track_name).strip()
            frame = int(state.frame)
            if manual_track_name is not None and name != str(manual_track_name):
                continue
            if required is not None and frame not in required:
                continue
            review_state = str(state.review_state).strip()
            if review_state in {"Candidate", "Stale", "Conflict"}:
                unresolved_groups.setdefault(
                    (name, review_state, state.candidate_auto_id),
                    [],
                ).append(frame)
                continue
            if (
                not state.ignored
                and not review_state.startswith("Confirmed")
                and str(state.mode).strip() == "manual_only"
            ):
                manual_only_groups.setdefault(name, []).append(frame)

        for (name, review_state, auto_track_id), frames_for_group in sorted(
            unresolved_groups.items(),
            key=lambda value: (
                value[0][0],
                min(value[1]) if value[1] else 0,
                value[0][1],
                -1 if value[0][2] is None else int(value[0][2]),
            ),
        ):
            for frame_range in _contiguous_ranges(frames_for_group):
                start, end = frame_range
                count = int(end) - int(start) + 1
                auto_text = (
                    f" Auto ID {auto_track_id}."
                    if auto_track_id is not None
                    else ""
                )
                issues.append(
                    BindingAuditIssue(
                        code=review_state.lower(),
                        message=(
                            f"{count} {review_state.lower()} frame(s) remain."
                            f"{auto_text}"
                        ),
                        manual_track_name=name,
                        frame_ranges=[frame_range],
                        auto_track_id=auto_track_id,
                    )
                )

        for name, frames_for_group in sorted(manual_only_groups.items()):
            for frame_range in _contiguous_ranges(frames_for_group):
                start, end = frame_range
                count = int(end) - int(start) + 1
                issues.append(
                    BindingAuditIssue(
                        code="manual_only_unreviewed",
                        message=(
                            f"{count} Manual-only frame(s) must be bound "
                            "or ignored before Finalize."
                        ),
                        manual_track_name=name,
                        frame_ranges=[frame_range],
                    )
                )
        derived = work[work["_bind_derived"].fillna(False).astype(bool)]
        if manual_track_name is not None:
            derived = derived.loc[
                derived["_bind_manual_track"].astype(str).eq(
                    str(manual_track_name)
                )
            ]
        if not derived.empty:
            duplicate_mask = derived.duplicated(subset=["frame", "track_id"], keep=False)
            if bool(duplicate_mask.any()):
                duplicates = derived.loc[duplicate_mask]
                issues.append(
                    BindingAuditIssue(
                        code="duplicate_final_frame",
                        message=f"{len(duplicates)} Final ID rows duplicate a frame/ID pair.",
                        frame_ranges=_contiguous_ranges(
                            pd.to_numeric(duplicates["frame"], errors="coerce")
                            .dropna()
                            .round()
                            .astype(int)
                            .tolist()
                        ),
                    )
                )
            invalid_transaction = ~derived["_bind_transaction_id"].astype(str).isin(
                self.transactions.keys()
            )
            if bool(invalid_transaction.any()):
                issues.append(
                    BindingAuditIssue(
                        code="invalid_transaction",
                        message=f"{int(invalid_transaction.sum())} Final row(s) reference an unknown transaction.",
                    )
                )
        for manual_name, final_id in self.final_id_by_manual.items():
            if manual_track_name is not None and manual_name != str(manual_track_name):
                continue
            mask = pd.to_numeric(work.get("track_id"), errors="coerce").eq(int(final_id))
            names = set(work.loc[mask, "_bind_manual_track"].astype(str)) if bool(mask.any()) else set()
            if names - {"", manual_name}:
                issues.append(
                    BindingAuditIssue(
                        code="final_id_conflict",
                        message=f"Final ID {final_id} is shared by multiple manual tracks.",
                        manual_track_name=manual_name,
                    )
                )
        relevant_transactions = [
            transaction
            for transaction in self.transactions.values()
            if transaction.effective
            and (
                manual_track_name is None
                or transaction.manual_track_name == str(manual_track_name)
            )
        ]
        source_owners: dict[str, set[str]] = {}
        for transaction in relevant_transactions:
            for source_uid in transaction.source_uids:
                source_owners.setdefault(str(source_uid), set()).add(
                    transaction.manual_track_name
                )
        duplicate_sources = {
            uid: owners for uid, owners in source_owners.items() if len(owners) > 1
        }
        if duplicate_sources:
            issues.append(
                BindingAuditIssue(
                    code="source_reused",
                    message=(
                        f"{len(duplicate_sources)} consumed source row(s) are assigned "
                        "to more than one manual track."
                    ),
                )
            )

        consumed_uids = set(
            self.consumed_sources.get(
                "_review_uid",
                pd.Series(dtype=str),
            ).fillna("").astype(str)
        )
        consumed_transaction_ids = set(
            self.consumed_sources.get(
                "_consumed_transaction_id",
                pd.Series(dtype=str),
            ).fillna("").astype(str)
        )
        known_transaction_ids = set(self.transactions)
        unknown_consumed_transactions = {
            value
            for value in consumed_transaction_ids
            if value and value not in known_transaction_ids
        }
        if unknown_consumed_transactions:
            issues.append(
                BindingAuditIssue(
                    code="invalid_consumed_transaction",
                    message=(
                        f"{len(unknown_consumed_transactions)} consumed-source "
                        "transaction reference(s) are invalid."
                    ),
                )
            )

        work_uids = set(work["_review_uid"].fillna("").astype(str))
        for transaction in relevant_transactions:
            missing_sources = {
                str(uid)
                for uid in transaction.source_uids
                if str(uid) and str(uid) not in consumed_uids
            }
            if missing_sources:
                issues.append(
                    BindingAuditIssue(
                        code="missing_consumed_source",
                        message=(
                            f"Binding transaction {transaction.transaction_id} "
                            f"is missing {len(missing_sources)} consumed-source snapshot(s)."
                        ),
                        manual_track_name=transaction.manual_track_name,
                        frame_ranges=list(transaction.frame_ranges),
                        severity="warning",
                    )
                )
            transaction_rows = derived.loc[
                derived["_bind_transaction_id"].astype(str).eq(
                    transaction.transaction_id
                )
            ]
            actual_frames = set(
                pd.to_numeric(
                    transaction_rows.get("frame"),
                    errors="coerce",
                ).dropna().round().astype(int)
            )
            expected_frames = set(transaction.frames)
            missing_frames = sorted(expected_frames - actual_frames)
            if missing_frames and not transaction.modified:
                issues.append(
                    BindingAuditIssue(
                        code="missing_final_rows",
                        message=(
                            f"{len(missing_frames)} Final row(s) recorded by a "
                            "binding transaction are missing."
                        ),
                        manual_track_name=transaction.manual_track_name,
                        frame_ranges=_contiguous_ranges(missing_frames),
                    )
                )
            missing_created_uids = {
                str(uid)
                for uid in transaction.created_uids
                if str(uid) and str(uid) not in work_uids
            }
            if missing_created_uids and not transaction.modified:
                issues.append(
                    BindingAuditIssue(
                        code="missing_created_uid",
                        message=(
                            f"Binding transaction {transaction.transaction_id} "
                            f"references {len(missing_created_uids)} missing Final UID(s)."
                        ),
                        manual_track_name=transaction.manual_track_name,
                        frame_ranges=list(transaction.frame_ranges),
                    )
                )

        by_manual: dict[str, list[BindTransaction]] = {}
        for transaction in relevant_transactions:
            by_manual.setdefault(transaction.manual_track_name, []).append(transaction)
        for manual_name, transactions in by_manual.items():
            occupied: dict[int, str] = {}
            overlap: list[int] = []
            for transaction in transactions:
                for frame in transaction.frames:
                    if frame in occupied and occupied[frame] != transaction.transaction_id:
                        overlap.append(frame)
                    occupied[frame] = transaction.transaction_id
            if overlap:
                issues.append(
                    BindingAuditIssue(
                        code="binding_overlap",
                        message=f"{manual_name} has overlapping binding transactions.",
                        manual_track_name=manual_name,
                        frame_ranges=_contiguous_ranges(overlap),
                    )
                )

        ignored_in_final: list[int] = []
        for manual_name, ignored in self.ignored_frames.items():
            if manual_track_name is not None and manual_name != str(manual_track_name):
                continue
            if not ignored:
                continue
            ignored_mask = (
                work["_bind_derived"].fillna(False).astype(bool)
                & work["_bind_manual_track"].astype(str).eq(str(manual_name))
                & pd.to_numeric(work["frame"], errors="coerce")
                .round()
                .astype("Int64")
                .isin(sorted(ignored))
            )
            ignored_in_final.extend(
                pd.to_numeric(work.loc[ignored_mask, "frame"], errors="coerce")
                .dropna()
                .round()
                .astype(int)
                .tolist()
            )
        if ignored_in_final:
            issues.append(
                BindingAuditIssue(
                    code="ignored_final_rows",
                    message="Ignored manual frames are still present in Final IDs.",
                    frame_ranges=_contiguous_ranges(ignored_in_final),
                )
            )
        return issues

    def finalize(
        self,
        working_df: pd.DataFrame,
        manual_track_name: str,
        *,
        allow_warnings: bool = False,
        required_frames: Iterable[int] | None = None,
    ) -> list[BindingAuditIssue]:
        name = str(manual_track_name).strip()
        if not name:
            raise ValueError("A manual track is required for Finalize.")
        issues = self.audit(
            working_df,
            name,
            required_frames=required_frames,
        )
        errors = [issue for issue in issues if issue.severity == "error"]
        if errors:
            return issues
        self.finalized_tracks[name] = self._final_rows_fingerprint(
            self.ensure_working_columns(working_df),
            manual_track_name=name,
        )
        self.modified_finalized_tracks.discard(name)
        return issues

    def reopen(self, manual_track_name: str) -> None:
        name = str(manual_track_name).strip()
        self.finalized_tracks.pop(name, None)
        self.modified_finalized_tracks.discard(name)

    def to_state(self) -> dict[str, Any]:
        return {
            "version": self.STATE_VERSION,
            "candidates": self.candidates.copy(),
            "consumed_sources": self.consumed_sources.copy(),
            "transactions": {
                key: asdict(value) for key, value in self.transactions.items()
            },
            "final_id_by_manual": dict(self.final_id_by_manual),
            "ignored_frames": {
                key: sorted(value) for key, value in self.ignored_frames.items()
            },
            "manual_only_frames": {
                key: sorted(value) for key, value in self.manual_only_frames.items()
            },
            "rejected_source_uids": {
                name: {
                    int(frame): sorted(values)
                    for frame, values in by_frame.items()
                }
                for name, by_frame in self.rejected_source_uids.items()
            },
            "rejected_auto_track_ids": {
                name: {
                    int(frame): sorted(int(value) for value in values)
                    for frame, values in by_frame.items()
                }
                for name, by_frame in self.rejected_auto_track_ids.items()
            },
            "finalized_tracks": dict(self.finalized_tracks),
            "modified_finalized_tracks": sorted(self.modified_finalized_tracks),
            "candidate_revision": int(self.candidate_revision),
            "binding_revision": int(self.binding_revision),
        }

    @classmethod
    def from_state(cls, state: dict[str, Any] | None) -> "ManualBindingModel":
        model = cls()
        if not state:
            return model
        model.candidates = state.get("candidates", pd.DataFrame()).copy()
        model.consumed_sources = state.get("consumed_sources", pd.DataFrame()).copy()
        model.transactions = {
            str(key): BindTransaction(**value)
            for key, value in dict(state.get("transactions", {})).items()
        }
        model.final_id_by_manual = {
            str(key): int(value)
            for key, value in dict(state.get("final_id_by_manual", {})).items()
        }
        model.ignored_frames = {
            str(key): {int(frame) for frame in frames}
            for key, frames in dict(state.get("ignored_frames", {})).items()
        }
        model.manual_only_frames = {
            str(key): {int(frame) for frame in frames}
            for key, frames in dict(state.get("manual_only_frames", {})).items()
        }
        model.rejected_source_uids = {
            str(name): {
                int(frame): {str(value) for value in values}
                for frame, values in dict(by_frame).items()
            }
            for name, by_frame in dict(
                state.get("rejected_source_uids", {})
            ).items()
        }
        model.rejected_auto_track_ids = {
            str(name): {
                int(frame): {int(value) for value in values}
                for frame, values in dict(by_frame).items()
            }
            for name, by_frame in dict(
                state.get("rejected_auto_track_ids", {})
            ).items()
        }
        model.finalized_tracks = {
            str(name): str(fingerprint)
            for name, fingerprint in dict(
                state.get("finalized_tracks", {})
            ).items()
        }
        model.modified_finalized_tracks = {
            str(name)
            for name in state.get("modified_finalized_tracks", [])
        }
        if not model.finalized_tracks and bool(state.get("review_locked", False)):
            old_fingerprint = str(state.get("finalized_fingerprint", ""))
            for name in sorted(
                {
                    transaction.manual_track_name
                    for transaction in model.transactions.values()
                    if transaction.effective
                }
            ):
                model.finalized_tracks[name] = old_fingerprint
                if bool(state.get("finalized_modified", False)):
                    model.modified_finalized_tracks.add(name)
        if not model.candidates.empty and "review_state" in model.candidates.columns:
            model.candidates["review_state"] = (
                model.candidates["review_state"]
                .fillna("")
                .map(model._normalise_review_state)
            )
        model.candidate_revision = int(state.get("candidate_revision", 0))
        model.binding_revision = int(state.get("binding_revision", 0))
        return model
