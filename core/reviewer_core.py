from __future__ import annotations

import hashlib
import copy
import json
import math
import re
import time
import weakref
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

from core.display_settings import PROJECT_DISPLAY_STYLE_KEY
from core.scale_calibration import (
    calibration_mean_scale,
    calibration_to_json_value,
    normalize_calibration,
    pixels_to_metric,
)


PROJECT_DIR = Path(__file__).resolve().parent.parent
SCRIPT_DIR = PROJECT_DIR.parent.parent
DEFAULT_BOUTLIST_PATH = SCRIPT_DIR / "boutlist.csv"

REQUIRED_COLUMNS = ["frame", "track_id", "class", "detected", "confidence", "x", "y", "w", "h"]
REVIEW_COLUMNS = ["review_edit_status", "review_edit_time", "review_edit_op", "review_edit_note"]
INTERNAL_COLUMNS = [
    "_picture_refs",
    "_picture_serial",
    "_review_uid",
    "_source_row_index",
    "_bind_transaction_id",
    "_bind_manual_track",
    "_bind_source_uid",
    "_bind_source_track_id",
    "_bind_derived",
    "_bind_manual_only",
    "_bind_modified",
    "_bind_revision",
]
PERSISTED_BIND_STATE_COLUMNS = [
    "manual_binding_state",
    "manual_binding_finalized",
    "manual_binding_manual_only",
    "manual_binding_position_source",
    "manual_binding_source_track_id",
    "manual_track_name",
    "manual_match_status",
    "manual_binding_ignored_ranges",
    "manual_binding_manual_only_ranges",
]
OBSOLETE_BIND_SOURCE_COLUMNS = {
    "manual_binding_source_x",
    "manual_binding_source_y",
    "manual_binding_source_w",
    "manual_binding_source_h",
    "manual_binding_source_confidence",
    "manual_binding_source_detected",
}

def copy_scale_calibration(value: Any) -> Any:
    """Return an independent normalized calibration object for live session state.

    Derived diagnostics are intentionally retained in memory so UI refreshes do
    not repeatedly refit/CV an unchanged matrix model.  CSV/Boutlist writers
    still call ``calibration_to_json_value`` and therefore persist only the
    compact canonical fields.
    """
    return copy.deepcopy(normalize_calibration(value))


VIDEO_EXTENSIONS = {
    ".avi",
    ".mp4",
    ".mov",
    ".mkv",
    ".wmv",
    ".m4v",
    ".mts",
    ".m2ts",
    ".ts",
    ".mpg",
    ".mpeg",
    ".webm",
    ".flv",
    ".asf",
    ".3gp",
    ".vob",
}


def restore_persisted_binding_markers(df: pd.DataFrame) -> pd.DataFrame:
    """Restore private rendering hints from stable binding columns in a saved CSV."""
    out = df.copy()
    final_mask = pd.Series(False, index=out.index)
    if "manual_binding_state" in out.columns:
        final_mask |= (
            out["manual_binding_state"]
            .fillna("")
            .astype(str)
            .str.strip()
            .str.lower()
            .eq("final")
        )
    if "manual_match_status" in out.columns:
        final_mask |= (
            out["manual_match_status"]
            .fillna("")
            .astype(str)
            .str.strip()
            .str.lower()
            .eq("matched_final")
        )
    if not bool(final_mask.any()):
        return out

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
    out.loc[final_mask, "_bind_derived"] = True
    if "manual_track_name" in out.columns:
        out.loc[final_mask, "_bind_manual_track"] = (
            out.loc[final_mask, "manual_track_name"].fillna("").astype(str)
        )
    if "manual_binding_manual_only" in out.columns:
        manual_only = (
            pd.to_numeric(out["manual_binding_manual_only"], errors="coerce")
            .fillna(0)
            .astype(bool)
        )
        out.loc[final_mask, "_bind_manual_only"] = manual_only.loc[final_mask]
    if "manual_binding_source_track_id" in out.columns:
        source_track_ids = pd.to_numeric(
            out["manual_binding_source_track_id"],
            errors="coerce",
        )
        out.loc[final_mask, "_bind_source_track_id"] = source_track_ids.loc[
            final_mask
        ]

    # Private transaction columns are intentionally omitted from saved CSVs.
    # Recreate one stable transaction per manual-track/Final-ID pair so a
    # reopened result remains Confirmed and reuses its existing Final ID.
    transaction_ids = out["_bind_transaction_id"].fillna("").astype(str)
    missing_transaction = final_mask & transaction_ids.str.strip().eq("")
    if bool(missing_transaction.any()):
        track_values = out["_bind_manual_track"].fillna("").astype(str)
        final_ids = pd.to_numeric(
            out.get("track_id", pd.Series(np.nan, index=out.index)),
            errors="coerce",
        ).round().astype("Int64")
        grouped_keys: dict[tuple[str, int], list[Any]] = {}
        for index in out.index[missing_transaction]:
            manual_name = str(track_values.loc[index]).strip()
            final_id = final_ids.loc[index]
            if not manual_name or pd.isna(final_id):
                continue
            grouped_keys.setdefault((manual_name, int(final_id)), []).append(index)
        for (manual_name, final_id), indices in grouped_keys.items():
            digest = hashlib.sha1(
                f"{manual_name}\0{final_id}".encode("utf-8")
            ).hexdigest()[:20]
            out.loc[indices, "_bind_transaction_id"] = f"persisted:{digest}"
    return out


def safe_float(value: Any, default: float = math.nan) -> float:
    try:
        if value is None:
            return default
        if isinstance(value, str) and not value.strip():
            return default
        out = float(value)
        return out if math.isfinite(out) else default
    except Exception:
        return default


def safe_int(value: Any, default: int | None = None) -> int | None:
    value_f = safe_float(value, math.nan)
    if not math.isfinite(value_f):
        return default
    return int(round(value_f))


def clean_id_text(value: Any) -> str:
    value_i = safe_int(value, None)
    if value_i is None:
        return ""
    return str(int(value_i))


def display_track_id(value: Any) -> str:
    value_i = safe_int(value, None)
    if value_i is None:
        return str(value)
    if 0 <= value_i < 1_000_000:
        return f"{value_i:03d}"
    return str(value_i)


def timestamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def ensure_review_columns_text(df: pd.DataFrame) -> None:
    """Ensure audit columns can safely receive string edit markers.

    CSVs produced by a Match/Merge pass can contain these columns with only
    empty values. ``pandas.read_csv`` then infers ``float64`` and a later
    assignment such as ``"edited"`` raises instead of updating the row. Keep
    the existing values, but force an object-capable dtype before every edit.
    """
    for col in REVIEW_COLUMNS:
        if col not in df.columns:
            df[col] = pd.Series("", index=df.index, dtype="object")
        elif df[col].dtype != object:
            df[col] = df[col].astype("object")


def ensure_required_columns(df: pd.DataFrame) -> None:
    missing = [col for col in REQUIRED_COLUMNS if col not in df.columns]
    if missing:
        raise ValueError("Annotation file is missing required columns: " + ", ".join(missing))


def normalize_core_columns(df: pd.DataFrame) -> pd.DataFrame:
    from core.annotation_store import row_video_columns
    out = df.drop(columns=row_video_columns(df.columns)).copy()
    for col in ["frame", "track_id", "raw_track_id", "detected", "confidence", "x", "y", "w", "h", "x1", "y1", "x2", "y2", "area"]:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    if "class" in out.columns:
        out["class"] = out["class"].astype(str).str.strip().str.lower()
    if "state" in out.columns:
        out["state"] = out["state"].fillna("active").astype(str)
    if "analysis_keep" in out.columns:
        out["analysis_keep"] = pd.to_numeric(out["analysis_keep"], errors="coerce").fillna(1).astype(int)
    return out


def parse_frame_ranges(
    text: str,
    *,
    min_frame: int,
    max_frame: int,
    default_start: int | None = None,
    default_end: int | None = None,
) -> list[tuple[int, int]]:
    text = (text or "").strip()
    min_frame = int(min_frame)
    max_frame = max(int(max_frame), min_frame)
    if default_start is None:
        default_start = min_frame
    if default_end is None:
        default_end = max_frame
    if not text:
        return [(max(min_frame, int(default_start)), min(max_frame, int(default_end)))]

    ranges: list[tuple[int, int]] = []
    for raw_part in text.replace("，", ",").split(","):
        part = raw_part.strip()
        if not part:
            continue
        if re.fullmatch(r"-\d+\s*-\s*\d+", part):
            # Be forgiving when a normal range accidentally gets an extra
            # leading '-' from editing/pasting, e.g. "-9-3940".
            part = part[1:].strip()
        if re.fullmatch(r"\d+", part):
            start = end = int(part)
        else:
            match = re.fullmatch(r"(\d*)\s*-\s*(\d*)", part)
            if not match:
                raise ValueError(f"Invalid frame range segment: {part}")
            left, right = match.groups()
            start = int(left) if left else min_frame
            end = int(right) if right else max_frame
        if start > end:
            start, end = end, start
        start = max(min_frame, start)
        end = min(max_frame, end)
        if start <= end:
            ranges.append((start, end))
    if not ranges:
        raise ValueError("No valid frame range was parsed.")
    return ranges


def ranges_to_text(ranges: Iterable[tuple[int, int]]) -> str:
    parts: list[str] = []
    for start, end in ranges:
        start_i = int(start)
        end_i = int(end)
        parts.append(str(start_i) if start_i == end_i else f"{start_i}-{end_i}")
    return ", ".join(parts)


def normalize_frame_ranges(ranges: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping or adjacent inclusive intervals without expanding them."""
    merged: list[tuple[int, int]] = []
    for first, last in sorted(ranges):
        if merged and first <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(last, merged[-1][1]))
        else:
            merged.append((first, last))
    return merged


def actual_frame_ranges(ranges, frames):
    """Trim each requested interval to existing pictures, without expanding gaps."""
    frames=sorted({int(frame) for frame in frames})
    if not frames:
        return [],0
    ranges=normalize_frame_ranges(sorted((int(a),int(b))) for a,b in ranges) if ranges else [(frames[0],frames[-1])]
    trimmed=[];count=0
    for first,last in ranges:
        left,right=bisect_left(frames,first),bisect_right(frames,last)
        if left<right:
            trimmed.append((frames[left],frames[right-1]))
            count+=right-left
    return trimmed,count


def contiguous_ranges(values: Iterable[Any]) -> list[tuple[int, int]]:
    frames = sorted({int(v) for v in values if isinstance(v, (int, np.integer)) or safe_int(v, None) is not None})
    if not frames:
        return []
    ranges: list[tuple[int, int]] = []
    start = prev = frames[0]
    for frame in frames[1:]:
        if frame == prev + 1:
            prev = frame
            continue
        ranges.append((start, prev))
        start = prev = frame
    ranges.append((start, prev))
    return ranges


def mask_for_ranges(frame_series: pd.Series, ranges: Iterable[tuple[int, int]]) -> pd.Series:
    numeric = pd.to_numeric(frame_series, errors="coerce")
    mask = pd.Series(False, index=frame_series.index)
    for start, end in ranges:
        mask |= numeric.between(int(start), int(end), inclusive="both")
    return mask


def bool_keep_mask(df: pd.DataFrame) -> pd.Series:
    if "analysis_keep" not in df.columns:
        return pd.Series(True, index=df.index)
    keep = pd.to_numeric(df["analysis_keep"], errors="coerce").fillna(1).astype(int)
    return keep.eq(1)


def infer_bout_id_from_annotation(annotation_path: Path, df: pd.DataFrame | None = None) -> str:
    if df is not None:
        for column in ("bout_id", "trial_id"):
            if column in df.columns:
                values = df[column].dropna().astype(str).str.strip()
                values = values[values.ne("")]
                if not values.empty:
                    return values.iloc[0]
    from inference.inference_artifacts import RESULT_SUFFIX_PATTERN
    return re.split(RESULT_SUFFIX_PATTERN + r"(?:_|$)", annotation_path.stem, maxsplit=1, flags=re.IGNORECASE)[0]


def bout_identifier(row: Any) -> str:
    """Bout identifier in older and newer lists."""
    for column in ("bout_id", "trial_id"):
        value = str(row.get(column, "") or "").strip()
        if value and value.lower() != "nan":
            return value
    return ""


def bout_id_matches_filename(identifier: str, filename_id: str) -> bool:
    if not identifier or not filename_id:
        return False
    from inference.inference_artifacts import RESULT_SUFFIXES
    return filename_id == identifier or any(
        filename_id.startswith(identifier + separator)
        for separator in ("__", ".", *RESULT_SUFFIXES)
    )


def read_boutlist(path: Path = DEFAULT_BOUTLIST_PATH, *, field_mapping=None, raw_columns: bool = False) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    # BoutSelect is a literal view of boutlist.csv. Reading every cell as text
    # preserves integer spelling, leading zeroes, and original decimal places.
    df = pd.read_csv(
        path,
        encoding="utf-8-sig",
        dtype=str,
        keep_default_na=False,
        na_filter=False,
    )
    df.attrs['source_path'] = str(path.resolve())
    if raw_columns:
        return df
    unnamed = [col for col in df.columns if str(col).startswith("Unnamed")]
    if unnamed:
        df = df.drop(columns=unnamed)
    if field_mapping is not None:
        from core.boutlist_fields import canonical_columns
        df = canonical_columns(df, field_mapping)
    identifiers = [column for column in ("bout_id", "trial_id") if column in df.columns]
    if len(identifiers) > 1:
        values = df[identifiers].apply(lambda column: column.str.strip())
        first = values.replace("", pd.NA).bfill(axis=1).iloc[:, 0]
        conflicts = values.apply(lambda column: column.ne("") & column.ne(first))
        if conflicts.any(axis=None):
            raise ValueError("Conflicting bout_id and trial_id values in boutlist.")
    if field_mapping is None:
        from core.boutlist_fields import annotation_file_columns, canonical_annotation_columns
        df = canonical_annotation_columns(df, annotation_file_columns(df))
    df.attrs["source_path"] = str(path.resolve())
    return df


def find_bout_metadata(annotation_path: Path, df: pd.DataFrame | None = None, boutlist_path: Path = DEFAULT_BOUTLIST_PATH, *, field_mapping=None) -> dict[str, Any]:
    boutlist = read_boutlist(boutlist_path, field_mapping=field_mapping)
    if boutlist.empty:
        return {}
    annotation_name = annotation_path.name
    annotation_stem = annotation_path.stem
    source_name = annotation_name.replace("_manual_merged.csv", ".csv")
    source_stem = annotation_stem.replace("_manual_merged", "")
    bout_id = infer_bout_id_from_annotation(annotation_path, df)

    # Prefer an explicit annotation file to an inferred ID; never use row order
    # to resolve an ambiguous match.
    if "annotation_file" in boutlist.columns:
        names = boutlist["annotation_file"].astype(str).map(lambda value: Path(value).name)
        exact = boutlist[names.isin((annotation_name, source_name))]
        if len(exact) == 1:
            row = exact.iloc[0].to_dict()
            row["bout_id"] = bout_identifier(row)
            return {str(k): v for k, v in row.items()}
    candidates = boutlist[boutlist.apply(
        lambda row: bout_id_matches_filename(bout_identifier(row), bout_id), axis=1
    )]
    if len(candidates) != 1:
        return {}
    row = candidates.iloc[0].to_dict()
    row["bout_id"] = bout_identifier(row)
    return {str(k): v for k, v in row.items()}


@dataclass
class EditCommand:
    op: str
    params: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=timestamp)
    note: str = ""
    history_order: int = field(default=0, repr=False, compare=False)
    interpolation_rule: str | None = field(default='current', repr=False, compare=False)

    def describe(self) -> str:
        children = self.params.get('commands')
        if self.note and ('pose_json' in self.params or (
                self.op == 'change_position' and isinstance(children, list) and children
                and 'pose_json' in children[0].get('params', {}))):
            return f"{self.created_at} {self.op}: {self.note}"
        if 'filter_query' in self.params:
            query = json.dumps(self.params['filter_query'],ensure_ascii=False,default=str)
            summary = self.note or f"{len(self.params.get('target_uids',[]))} annotation row(s)"
            return f"{self.created_at} filter_{self.op}: {summary} Query: {query}"
        if self.op == "binding_delta" and self.params.get("import_source_csv"):
            return f"{self.created_at} {self.note}: {len(self.params.get('add_rows', []))} row(s)"
        if self.op == "tracking_session":
            count = len(self.params.get("added_rows", [])) + len(self.params.get("modified_rows", []))
            return f"{self.created_at} {self.note}: ID {self.params.get('track_id')}, {count} frame(s)"
        body = ", ".join(f"{key}={value}" for key, value in self.params.items())
        return f"{self.created_at} {self.op}: {body}".strip()


def dataframe_uid_delta(
    before: pd.DataFrame,
    after: pd.DataFrame,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Return UID removals and replacement rows needed to reach ``after``."""

    def indexed_rows(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty or "_review_uid" not in frame.columns:
            return frame.iloc[0:0].copy()
        work = frame.copy()
        work["_review_uid"] = work["_review_uid"].fillna("").astype(str)
        work = work.loc[work["_review_uid"].ne("")].drop_duplicates(
            subset=["_review_uid"],
            keep="last",
        )
        return work.set_index("_review_uid", drop=False)

    before_rows = indexed_rows(before)
    after_rows = indexed_rows(after)
    before_uids = set(before_rows.index.astype(str))
    after_uids = set(after_rows.index.astype(str))
    changed_uids: set[str] = set()
    shared_uids = sorted(before_uids & after_uids)
    if shared_uids:
        columns = sorted(set(before_rows.columns) | set(after_rows.columns))
        before_compare = before_rows.reindex(
            index=shared_uids,
            columns=columns,
        )
        after_compare = after_rows.reindex(
            index=shared_uids,
            columns=columns,
        )
        equal_values = before_compare.eq(after_compare)
        equal_values |= before_compare.isna() & after_compare.isna()
        changed_mask = ~equal_values.all(axis=1)
        changed_uids = set(changed_mask.index[changed_mask].astype(str))
    remove_uids = sorted((before_uids - after_uids) | changed_uids)
    add_uids = (after_uids - before_uids) | changed_uids
    add_rows = (
        after.loc[after["_review_uid"].astype(str).isin(add_uids)]
        .to_dict("records")
        if "_review_uid" in after.columns
        else []
    )
    return remove_uids, add_rows


class AnnotationSession:
    def __init__(self, boutlist_path: Path = DEFAULT_BOUTLIST_PATH):
        self.boutlist_path = Path(boutlist_path)
        self.video_path: Path | None = None
        self.annotation_path: Path | None = None
        self.last_saved_path: Path | None = None
        self.base_df = pd.DataFrame()
        self.working_df = pd.DataFrame()
        self.commands: list[EditCommand] = []
        self.redo_commands: list[EditCommand] = []
        self.metadata: dict[str, Any] = {}
        self.original_columns: list[str] = []
        self.total_frames = 1
        self.fps = 25.0
        self.width = 0
        self.height = 0
        self.base_scale_px_per_cm = 0.0
        self.scale_px_per_cm = 0.0
        self.base_scale_calibration: float | dict[str, Any] | None = None
        self.scale_calibration: float | dict[str, Any] | None = None
        self.analysis_start_frame: int | None = None
        self.analysis_end_frame: int | None = None
        self.capture_frame: int | None = None
        self.hive_x_px: int | None = None
        self.hive_y_px: int | None = None
        self.working_analysis_start_frame: int | None = None
        self.working_analysis_end_frame: int | None = None
        self.working_capture_frame: int | None = None
        self.working_hive_x_px: int | None = None
        self.working_hive_y_px: int | None = None
        self.info_points: dict[str, Any] = {}
        self.working_info_points: dict[str, Any] = {}
        self.info_events: list[dict[str, Any]] = []
        self.working_info_events: list[dict[str, Any]] = []
        self.base_track_labels: dict[int, str] = {}
        self.working_track_labels: dict[int, str] = {}
        self.dirty = False
        self._save_generation = 0
        self._saved_generation = 0
        self._dirty_uids: dict[str, int] = {}
        self._deleted_uids: dict[str, int] = {}
        self._full_save_generation = 0
        self._store_revision: int | None = None
        self._document_generation = 0
        self._saved_command_signature: tuple | None = None
        self._save_command_signatures: dict[int, tuple] = {}

    def __setstate__(self, state):
        if 'annotation_path' not in state:
            state['annotation_path'] = state.pop('csv_path', None)
        self.__dict__.update(state)
        self.__dict__.setdefault('base_track_labels', {})
        self.__dict__.setdefault('working_track_labels', {})

    def edit_checkpoint(self) -> None:
        check = getattr(self, '_edit_cancel_check', None)
        if check is not None:
            check()

    def _command_signature(self) -> tuple:
        persisted = getattr(self, "persisted_commands", None)
        records = getattr(self, "command_records", None)
        return (
            tuple(id(command) for command in self.commands),
            tuple(id(command) for command in self.redo_commands),
            id(persisted), len(persisted or []), id(records), len(records or []),
        )

    def invalidate_incremental_save(self) -> None:
        """Require a complete comparison after an untracked external mutation."""
        self._save_generation += 1
        self._full_save_generation = self._save_generation
        self.dirty = True

    def _record_dirty_index(self, index: Iterable[Any]) -> None:
        idx = pd.Index(index).intersection(self.working_df.index)
        if idx.empty:
            return
        if "_review_uid" not in self.working_df:
            self.invalidate_incremental_save()
            return
        self._save_generation += 1
        for n, uid in enumerate(self.working_df.loc[idx, "_review_uid"].dropna().astype(str)):
            if n % 512 == 0:
                self.edit_checkpoint()
            self._dirty_uids[uid] = self._save_generation
            self._deleted_uids.pop(uid, None)
        self.dirty = True

    def _uids_at(self, index: Iterable[Any]) -> set[str]:
        if "_review_uid" not in self.working_df:
            self.invalidate_incremental_save()
            return set()
        return set(self.working_df.loc[pd.Index(index), "_review_uid"].dropna().astype(str))

    def _record_deleted_uids(self, uids: Iterable[str]) -> None:
        uids = {str(uid) for uid in uids if str(uid)}
        if not uids:
            return
        self._save_generation += 1
        for n, uid in enumerate(uids):
            if n % 512 == 0:
                self.edit_checkpoint()
            self._deleted_uids[uid] = self._save_generation
            self._dirty_uids.pop(uid, None)
        self.dirty = True

    def mark_metadata_dirty(self) -> None:
        self._save_generation += 1
        self.dirty = True

    def _delta_available(self) -> bool:
        return (self._store_revision is not None and not self._full_save_generation
                and not getattr(self, '_source_provenance_needs_upgrade', False)
                and not self.metadata.get('export_frame_range') and hasattr(self, 'uid_index'))

    def resume_recovered_save(self) -> None:
        """Keep the row journal only while it describes the same on-disk revision."""
        source = self.last_saved_path or self.annotation_path
        self._recovery_source = source
        if source and not self.requires_separate_save(source):
            self.mark_metadata_dirty()
        else:
            self.invalidate_incremental_save()

    def requires_separate_save(self, path: str | Path) -> bool:
        import sqlite3
        from core.annotation_store import read_save_revision
        target = Path(path)
        if not (self.is_geometry_revision_source(target)
                or self._matches_source(target, getattr(self, '_recovery_source', None))):
            return False
        if (not self.last_saved_path or self.last_saved_path.resolve() != target.resolve()
                or not self._delta_available() or not target.is_file()
                or (getattr(self, '_prepared_save', False) and self.save_mode != 'delta')):
            return True
        try:
            # The destination picker runs on the GUI thread. A busy store is
            # not a verified incremental target. The writer rechecks in its transaction.
            return read_save_revision(target, timeout=0) != self._store_revision
        except (OSError, ValueError, sqlite3.Error):
            return True

    def prepare_save(
        self,
        output_path: str | Path,
        *,
        history_entries: list[dict[str, Any]] | None = None,
        force_full: bool = False,
        compact: bool = False,
        retain_commands: bool = True,
    ) -> tuple[AnnotationSession, int]:
        """Freeze changed rows for the current database or a new clone of it."""
        from core.annotation_store import SQLITE_SUFFIXES
        path = Path(output_path)
        if path.suffix.lower() not in SQLITE_SUFFIXES:
            path = path.with_suffix(".sqlite")
        current = self.last_saved_path
        same_store = bool(current and current.resolve() == path.resolve() and path.is_file())
        clone_store = bool(current and current.is_file() and current.resolve() != path.resolve() and not path.exists())
        delta = (same_store or clone_store) and not force_full and self._delta_available()
        snapshot = copy.copy(self)
        snapshot.compact_save = bool(compact)
        snapshot.save_mode = "delta" if delta else "full"
        snapshot._prepared_save = True
        snapshot._save_clone_source = current if delta and clone_store else None
        snapshot.expected_store_revision = self._store_revision if same_store or (delta and clone_store) else None
        snapshot.deleted_save_uids = tuple(self._deleted_uids) if delta else ()
        command_signature = self._command_signature()
        if compact:
            command_signature += ('compact',)
        elif not retain_commands:
            command_signature += ('summary-only',)
        self._save_command_signatures[self._save_generation] = command_signature
        snapshot._skip_saved_commands = delta and command_signature == self._saved_command_signature
        if delta:
            idx = [self.uid_index[uid] for uid in self._dirty_uids if uid in self.uid_index]
            snapshot.working_df = self.working_df.loc[idx].copy(deep=True)
        else:
            snapshot.working_df = self.working_df.copy(deep=True)
        # DataFrame deep=True does not isolate mutable values in object cells.
        for column, dtype in snapshot.working_df.dtypes.items():
            if dtype == object:
                snapshot.working_df[column] = snapshot.working_df[column].map(
                    lambda value: copy.deepcopy(value) if isinstance(value, (dict, list, set)) else value
                )
        for attr in ("metadata", "working_info_points", "working_info_events",
                     "working_track_labels", "scale_calibration", "persisted_history", "store_metadata"):
            if hasattr(self, attr):
                setattr(snapshot, attr, [] if compact and attr == 'persisted_history' else copy.deepcopy(getattr(self, attr)))
        if compact or not retain_commands:
            snapshot.commands = []
            snapshot.redo_commands = []
            snapshot.persisted_commands = []
            snapshot.command_records = []
            if compact:
                history_entries = []
        elif snapshot._skip_saved_commands:
            snapshot.commands = []
            snapshot.redo_commands = []
            snapshot.persisted_commands = []
            snapshot.command_records = None
            if history_entries is None:
                history_entries = list(getattr(self, "persisted_history", [])) + [
                    dict(time=c.created_at, op=c.op, ids='', frames='', details=c.describe(), undone=False)
                    for c in self.commands
                ]
        else:
            for attr in ("commands", "redo_commands", "persisted_commands", "command_records"):
                if hasattr(self, attr):
                    setattr(snapshot, attr, copy.deepcopy(getattr(self, attr)))
        snapshot._prepared_history = copy.deepcopy(history_entries)
        return snapshot, self._save_generation

    def mark_saved(self, token: int, db_revision: int, path: str | Path) -> None:
        """Keep edits made while the frozen save was running dirty."""
        self.last_saved_path = Path(path)
        self._source_provenance_needs_upgrade = False
        self._store_revision = int(db_revision)
        signature = self._save_command_signatures.get(token)
        if signature is not None:
            self._saved_command_signature = signature
        self._save_command_signatures = {generation: value for generation, value in self._save_command_signatures.items() if generation > token}
        self._saved_generation = max(self._saved_generation, token)
        self._dirty_uids = {uid: generation for uid, generation in self._dirty_uids.items() if generation > token}
        self._deleted_uids = {uid: generation for uid, generation in self._deleted_uids.items() if generation > token}
        if self._full_save_generation <= token:
            self._full_save_generation = 0
        self.dirty = self._save_generation > token or bool(self._dirty_uids or self._deleted_uids or self._full_save_generation)

    @property
    def min_frame(self) -> int:
        if self.working_df.empty:
            return 1
        value = safe_int(pd.to_numeric(self.working_df["frame"], errors="coerce").min(), 1)
        return max(1, int(value or 1))

    @property
    def max_frame(self) -> int:
        if getattr(self, "video_frame_count_verified", False) and self.total_frames > 0:
            return int(self.total_frames)
        candidates = [self.total_frames]
        if not self.working_df.empty:
            candidates.append(safe_int(pd.to_numeric(self.working_df["frame"], errors="coerce").max(), 1) or 1)
        candidates.append(self.metadata_frame_limit())
        return max(1, *(int(v) for v in candidates if v))

    def metadata_frame_limit(self) -> int:
        capture = int(self.working_capture_frame or 0)
        if self.video_path is not None:
            return capture
        from core.markers import extra_analysis_boundaries
        bounds = [1, capture, self.working_analysis_start_frame, self.working_analysis_end_frame]
        bounds.extend(value for _, first, last in extra_analysis_boundaries(self) for value in (first, last))
        bounds.extend(event['end'] for event in self.working_info_events)
        return max(int(value) for value in bounds if value)

    def effective_analysis_end(self) -> int | None:
        if self.working_analysis_end_frame and self.working_analysis_end_frame > 0:
            return self.working_analysis_end_frame
        if self.working_capture_frame and self.working_capture_frame > 0:
            return self.working_capture_frame
        return None

    def analysis_ranges(self) -> list[tuple[int, int]]:
        from core.markers import extra_analysis_boundaries, marker_definitions

        definitions = marker_definitions(self)
        visible = None if definitions is None else {
            row['key'] for row in definitions if row.get('enabled', True) and row['kind'] == 'frame'
        }
        start = self.working_analysis_start_frame if visible is None or 'analysis_start_frame' in visible else None
        end = self.working_analysis_end_frame if visible is None or 'analysis_end_frame' in visible else None
        ranges = [(first, last) for _, first, last in extra_analysis_boundaries(self, definitions)
                  if first is not None and last is not None and first <= last]
        if start is not None or end is not None or (
                not ranges and (visible is None or 'analysis_end_frame' in visible)):
            end = end or self.working_capture_frame or self.max_frame
            if (start or 1) <= end:
                ranges.append((start or 1, end))
        return normalize_frame_ranges(ranges)

    def load_annotation(self, annotation_path: str | Path, *, cancelled=None, read_command_archive: bool = True,
                 read_undo: bool = False) -> None:
        def checkpoint():
            if cancelled is not None and cancelled():
                raise InterruptedError('Annotation loading cancelled.')
        checkpoint()
        path = Path(annotation_path)
        from core.annotation_store import COMPACT_COLUMNS, SQLITE_SUFFIXES, load_annotations
        from core.boutlist_fields import (BOUTLIST_FIELDS, POINT_METADATA_COLUMNS,
                                         annotation_metadata_with_points, annotation_metadata_without_verification,
                                         nonstandard_point_fields,
                                         verification_field_names)
        stored_metadata = {}
        legacy_metadata = {}
        if path.suffix.lower() in SQLITE_SUFFIXES:
            df, stored_metadata = load_annotations(path, cancelled=cancelled, read_undo=read_undo)
            # Older event-only projects have no detection schema.
            if df.empty and not set(REQUIRED_COLUMNS).intersection(df) and stored_metadata.get('info_events'):
                df = df.reindex(columns=[*df.columns, *REQUIRED_COLUMNS])
        else:
            # An embedded fixed calibration is a JSON number, which CSV inference would convert before parsing.
            from core.csv_snapshot import read_csv_sidecar

            csv_types = dict.fromkeys(COMPACT_COLUMNS | {'bout_id', 'trial_id'}, 'string')
            with path.open('rb') as stream:
                sidecar_values = read_csv_sidecar(path, stream)
                df = pd.read_csv(stream, encoding="utf-8-sig", dtype=csv_types,
                                 converters={'track_label': str})
            if {'track_id', 'track_label'} <= set(df.columns):
                label_rows = df[['track_id', 'track_label']].drop_duplicates()
                track_labels = {}
                for raw_id, label in label_rows.itertuples(index=False, name=None):
                    track_id = safe_int(raw_id, None)
                    if track_id is None or not label.strip():
                        continue
                    if track_id in track_labels and track_labels[track_id] != label:
                        raise ValueError(f'Conflicting track_label values for ID {track_id}.')
                    track_labels[track_id] = label
                legacy_metadata['track_labels'] = track_labels
                df = df.drop(columns='track_label')
            if sidecar_values is not None:
                legacy_metadata.update(sidecar_values)
            for column in COMPACT_COLUMNS & set(df.columns):
                for text in df[column].dropna():
                    try:
                        payload = json.loads(text)
                    except (TypeError, ValueError):
                        continue
                    legacy_metadata[column] = payload
                    break
            video = legacy_metadata.get('info_video')
            snapshot_id = video.get('csv_snapshot_id') if isinstance(video, dict) else None
            if sidecar_values is not None and snapshot_id and snapshot_id != sidecar_values.get('csv_snapshot_id'):
                raise ValueError('CSV and metadata JSON belong to different exports.')
            if 'metric_contract_id' in df:
                from core.annotation_geometry import REGISTERED_COLUMNS

                # Registered output is a snapshot. Editing starts from its authoritative source-pixel rows.
                df = df.drop(columns=list(REGISTERED_COLUMNS), errors='ignore')
                legacy_metadata.pop('metric_coordinate_contract', None)
                if isinstance(video, dict):
                    video.pop('metric_coordinate_contract', None)
        self.loaded_undo_state = stored_metadata.pop('_undo_state', None)
        stored_history = stored_metadata.pop('_saved_history', None)
        checkpoint()
        ensure_required_columns(df)
        df = normalize_core_columns(df)
        valid_frames = df["frame"].notna()
        if not valid_frames.all():
            df = df.loc[valid_frames].copy()
        df["frame"] = pd.to_numeric(df["frame"], errors="coerce").round().astype(int)
        checkpoint()
        self.annotation_path = path
        self.last_saved_path = path if stored_metadata else None
        legacy_fields = nonstandard_point_fields(legacy_metadata) | nonstandard_point_fields(stored_metadata)
        if legacy_fields:
            df = df.drop(columns=list(POINT_METADATA_COLUMNS), errors='ignore')
        self.original_columns = list(df.columns)
        df = restore_persisted_binding_markers(df)
        df.reset_index(drop=True, inplace=True)
        self.base_df = df
        bout_metadata = find_bout_metadata(path, df, self.boutlist_path, field_mapping=getattr(self, "boutlist_field_mapping", None))
        fields = set(getattr(self, '_verification_fields', ())) | legacy_fields
        fields.update(set(getattr(self, 'boutlist_field_mapping', None) or ()) - set(BOUTLIST_FIELDS))
        for source in (legacy_metadata, stored_metadata):
            fields.update(verification_field_names(source.get('verify_types')))
        self._verification_fields = fields
        if self.loaded_undo_state is not None:
            from core.undo_archive import undo_state_without_verification
            self.loaded_undo_state = undo_state_without_verification(self.loaded_undo_state)
        self.annotation_metadata = annotation_metadata_without_verification({**legacy_metadata, **stored_metadata}, fields)
        self.metadata = annotation_metadata_without_verification(
            {key: value for key, value in bout_metadata.items() if key in BOUTLIST_FIELDS}, fields
        )
        self.metadata = annotation_metadata_with_points(self.metadata)
        saved_fields = annotation_metadata_with_points(self.annotation_metadata)
        if {'scale_calibration', 'scale_px_per_cm'} & saved_fields.keys():
            self.metadata.pop('scale_calibration', None)
            self.metadata.pop('scale_px_per_cm', None)
        self.metadata.update(saved_fields)
        video_info = self.metadata.get('info_video') or self.metadata.get('video_info') or {}
        if isinstance(video_info, dict):
            self.fps = safe_float(video_info.get('fps'), self.fps)
            self.total_frames = safe_int(video_info.get('total_frames', video_info.get('frames')), self.total_frames)
            size = video_info.get('size')
            if not isinstance(size, (tuple, list)) or len(size) != 2:
                size = [self.width, self.height]
            self.width = safe_int(video_info.get('width', size[0]), self.width)
            self.height = safe_int(video_info.get('height', size[1]), self.height)
        if self.video_path is None:
            self.width = self.width or safe_int(self.metadata.get('resolution_width', self.metadata.get('video_width')), 0)
            self.height = self.height or safe_int(self.metadata.get('resolution_height', self.metadata.get('video_height')), 0)
        self.__dict__.pop('_annotation_view_size', None)
        self.persisted_history = []
        self.persisted_commands = []
        if stored_metadata:
            from core.annotation_store import read_history
            self.persisted_history = read_history(path) if stored_history is None else stored_history
            if read_command_archive:
                from core.annotation_store import read_commands
                self.persisted_commands = read_commands(path)
        self._load_metadata_values()
        self.commands = []
        self.redo_commands = []
        checkpoint()
        self.rebuild()
        checkpoint()
        self._save_generation = self._saved_generation = 0
        self.__dict__.pop('_saved_project_state', None)
        self.__dict__.pop('_recovered_without_saved_state', None)
        self._dirty_uids = {}
        self._deleted_uids = {}
        self._full_save_generation = 0
        self._store_revision = None
        if path.suffix.lower() in SQLITE_SUFFIXES:
            self.last_saved_path = path
            # The revision must come from the same read snapshot as the rows.
            self._store_revision = int(stored_metadata.get("save_revision", 0))
        self.dirty = False
        self._saved_command_signature = self._command_signature() if read_command_archive else None
        self._save_command_signatures = {}
        self._document_generation = getattr(self, "_document_generation", 0) + 1

    def _load_metadata_values(self) -> None:
        from media.analysis_clock import analysis_window
        meta = self.metadata
        meta.update(analysis_window(meta))
        labels = meta.get('track_labels')
        self.base_track_labels = {
            track_id: label for key, label in labels.items()
            if (track_id := safe_int(key, None)) is not None and isinstance(label, str) and label
        } if isinstance(labels, dict) else {}
        self.working_track_labels = dict(self.base_track_labels)
        self.base_scale_px_per_cm = safe_float(meta.get("scale_px_per_cm"), 0.0)
        self.base_scale_calibration = normalize_calibration(
            meta.get("scale_calibration"),
            self.base_scale_px_per_cm,
        )
        resolved_scale = calibration_mean_scale(
            self.base_scale_calibration,
            self.base_scale_px_per_cm,
        )
        self.base_scale_px_per_cm = float(resolved_scale) if math.isfinite(resolved_scale) and resolved_scale > 0 else 0.0
        self.scale_px_per_cm = self.base_scale_px_per_cm
        self.scale_calibration = copy_scale_calibration(self.base_scale_calibration)
        self.analysis_start_frame = safe_int(meta.get("analysis_start_frame"), None)
        self.analysis_end_frame = safe_int(meta.get("analysis_end_frame"), None)
        if self.analysis_end_frame is not None and self.analysis_end_frame <= 0:
            self.analysis_end_frame = None
        self.capture_frame = safe_int(meta.get("capture_frame"), None)
        self.hive_x_px = safe_int(meta.get("nest_x_px"), None)
        self.hive_y_px = safe_int(meta.get("nest_y_px"), None)
        meta_fps = safe_float(meta.get("fps"), math.nan)
        if math.isfinite(meta_fps) and meta_fps > 0:
            self.fps = meta_fps
        self.working_analysis_start_frame = self.analysis_start_frame
        self.working_analysis_end_frame = self.analysis_end_frame
        self.working_capture_frame = self.capture_frame
        self.working_hive_x_px = self.hive_x_px
        self.working_hive_y_px = self.hive_y_px
        self.info_points = {}
        for key in ('bout_id', 'trial_id'):
            if key in meta:
                self.info_points[key] = str(meta.get(key) or '')
        for key in ('review_notes', 'trk_video_reference'):
            if meta.get(key) is not None:
                self.info_points[key] = meta[key]
        for key in ('victim_id_at_capture', 'captor_id_at_capture', 'hive_reference_frame'):
            number = safe_int(meta.get(key), None)
            if number is not None:
                self.info_points[key] = number
        for key, kind in (('axis_origin', dict), ('markers', dict), ('marker_types', list)):
            if isinstance(meta.get(key), kind):
                self.info_points[key] = meta[key].copy()
        self.working_info_points = dict(self.info_points)
        raw_events = meta.get("info_events", [])
        self.info_events = [
            {
                "type": str(event.get("type", "")).strip(),
                "start": int(safe_int(event.get("start"), 1) or 1),
                "end": int(safe_int(event.get("end"), 1) or 1),
                **({"note": str(event["note"])} if event.get("note") else {}),
                **({"event_kind": "interval"} if event.get("event_kind") == "interval" else {}),
                **({"boris": event["boris"]} if isinstance(event.get("boris"), dict) else {}),
            }
            for event in list(raw_events or [])
            if isinstance(event, dict) and str(event.get("type", "")).strip()
        ]
        self.working_info_events = [dict(event) for event in self.info_events]

    def set_video_info(self, video_path: str | Path, *, fps: float, total_frames: int, width: int, height: int) -> None:
        self.video_frame_count_verified = False
        self.video_duration_seconds = None
        self.video_path = Path(video_path)
        self.fps = float(fps) if fps and fps > 0 else self.fps
        self.total_frames = max(1, int(total_frames or 1))
        self.width = int(width or self.width or 0)
        self.height = int(height or self.height or 0)

    def annotation_view_size(self) -> tuple[int, int]:
        if self.width > 0 and self.height > 0:
            return int(self.width), int(self.height)
        if (size := getattr(self, '_annotation_view_size', None)) is None:
            # Fit a viewport to the boxes once. This is display geometry only.
            dimensions = []
            for axis, box_size, minimum in (('x', 'w', 320), ('y', 'h', 180)):
                if self.working_df.empty:
                    dimensions.append(minimum)
                    continue
                edge = self.working_df[axis] + self.working_df[box_size].fillna(0) / 2
                maximum = safe_float(edge[np.isfinite(edge)].max(), math.nan)
                dimensions.append(max(minimum, math.ceil(maximum + 16)) if math.isfinite(maximum) else minimum)
            size = self._annotation_view_size = tuple(dimensions)
        return size

    def annotation_markers(self) -> dict[str, Any]:
        from core.boutlist_fields import standard_points
        from core.markers import marker_coordinate

        points = standard_points(self.working_info_points)
        hive = marker_coordinate(self, 'hive') or {}
        origin = marker_coordinate(self, 'origin')
        points.update(
            analysis_start_frame=self.working_analysis_start_frame,
            analysis_end_frame=self.working_analysis_end_frame,
            capture_frame=self.working_capture_frame,
            hive_x_px=hive.get('x'), hive_y_px=hive.get('y'),
            hive_reference_frame=hive.get('frame'),
            scale_px_per_cm=self.scale_px_per_cm,
        )
        if origin is not None or 'markers' in points:
            points['axis_origin'] = origin
        return points

    def video_info(self) -> dict[str, Any]:
        from core.markers import marker_coordinate
        hive = marker_coordinate(self, 'hive') or {}
        return {
            "video_path": str(self.video_path) if self.video_path else "",
            "video_name": self.video_path.stem if self.video_path else "video",
            "fps": self.fps,
            "total_frames": self.total_frames,
            "width": self.width,
            "height": self.height,
            "scale": self.scale_px_per_cm,
            "scale_px_per_cm": self.scale_px_per_cm,
            "scale_calibration": copy_scale_calibration(self.scale_calibration),
            "has_scale": bool(self.scale_px_per_cm > 0),
            "analysis_start_frame": self.working_analysis_start_frame,
            "analysis_end_frame": self.working_analysis_end_frame,
            "capture_frame": self.working_capture_frame,
            "hive_x_px": hive.get("x"),
            "hive_y_px": hive.get("y"),
        }

    def rebuild(self) -> None:
        self.edit_checkpoint()
        self.invalidate_incremental_save()
        self.working_track_labels = dict(self.base_track_labels)
        if self.base_df.empty and not any(
            command.op in {"add", "change_position", "tracking_session"} for command in self.commands
        ):
            self.working_df = self.base_df.copy()
            self.working_analysis_start_frame = self.analysis_start_frame
            self.working_analysis_end_frame = self.analysis_end_frame
            self.working_capture_frame = self.capture_frame
            self.working_hive_x_px = self.hive_x_px
            self.working_hive_y_px = self.hive_y_px
            self.working_info_points = dict(self.info_points)
            self.working_info_events = [dict(event) for event in self.info_events]
            self.scale_px_per_cm = self.base_scale_px_per_cm
            self.scale_calibration = copy_scale_calibration(self.base_scale_calibration)
            for command in self.commands:
                if command.op in {
                    "set_window", "set_capture", "set_hive", "set_scale", "set_scale_calibration",
                    "set_info_points", "set_info_events", "set_track_label",
                }:
                    self._apply_command(self.working_df, command)
            self.dirty = bool(self.commands) or self._save_generation > self._saved_generation
            return
        df = self.base_df.copy().reset_index(drop=True)
        ensure_review_columns_text(df)
        if "_source_row_index" not in df.columns:
            df["_source_row_index"] = np.arange(len(df), dtype=int)
        else:
            source_index = pd.to_numeric(df["_source_row_index"], errors="coerce")
            missing_source = source_index.isna()
            source_index.loc[missing_source] = np.arange(len(df), dtype=int)[missing_source.to_numpy()]
            df["_source_row_index"] = source_index.astype(int)
        if "_review_uid" not in df.columns:
            df["_review_uid"] = ["orig:" + str(i) for i in range(len(df))]
        else:
            review_uid = df["_review_uid"].fillna("").astype(str)
            missing_uid = review_uid.str.strip().eq("")
            if missing_uid.any():
                fallback = pd.Series(["orig:" + str(i) for i in range(len(df))], index=df.index)
                review_uid.loc[missing_uid] = fallback.loc[missing_uid]
            df["_review_uid"] = review_uid
        self.working_analysis_start_frame = self.analysis_start_frame
        self.working_analysis_end_frame = self.analysis_end_frame
        self.working_capture_frame = self.capture_frame
        self.working_hive_x_px = self.hive_x_px
        self.working_hive_y_px = self.hive_y_px
        self.working_info_points = dict(self.info_points)
        self.working_info_events = [dict(event) for event in self.info_events]
        self.scale_px_per_cm = self.base_scale_px_per_cm
        self.scale_calibration = copy_scale_calibration(self.base_scale_calibration)
        for command in self.commands:
            self.edit_checkpoint()
            df = self._apply_command(df, command, in_place=True)
        self.working_df = self.recompute_derived(df).reset_index(drop=True)
        self.dirty = bool(self.commands) or self._save_generation > self._saved_generation

    def preview_command(self, command: EditCommand, translate=None) -> str:
        translate=translate or (lambda source,**values:source.format(**values))
        df = self.working_df
        if callable(getattr(self,'affected_index',None)):
            affected = self.affected_index(command)
            count = len(affected)
        else:
            affected = self._affected_mask(df, command)
            count = int(affected.sum()) if affected is not None else 0
        frames = []
        if affected is not None and count:
            frames = list(pd.to_numeric(df.loc[affected, "frame"], errors="coerce").dropna().astype(int).unique())
        actual_ranges,frame_count=actual_frame_ranges(command.params.get("ranges"),frames)
        frame_text = ranges_to_text(actual_ranges) if frames else "none"
        if command.op in {"delete","class","set_id","split"}:
            frame_text=translate('{v0} ({v1} frame(s))',v0=frame_text,v1=frame_count)
        if command.params.get("_all_frames_scope") and frame_text != "none":
            frame_text = translate('All frame ({v0})', v0=frame_text)
        if command.op == "set_window":
            changes = [f"{translate(name)}={command.params[key]}" if command.params[key] is not None else translate('clear {v0}', v0=translate(name))
                       for key, name in (("start_frame", "Start"), ("end_frame", "End")) if key in command.params]
            return translate("Analysis window: {changes}.",changes="; ".join(changes))
        if command.op == "set_capture":
            return translate('Set capture frame to {v0}.', v0=command.params.get('capture_frame'))
        if command.op == "set_hive":
            return translate('Set hive point to x={v0} y={v1}.', v0=command.params.get('x'), v1=command.params.get('y'))
        if command.op == "set_scale":
            return translate('Set scale to {v0:g} px/cm.', v0=safe_float(command.params.get('scale_px_per_cm'), 0.0))
        if command.op == "set_scale_calibration":
            scale = safe_float(command.params.get("scale_px_per_cm"), math.nan)
            kind = str(command.params.get("scale_type", "calibration") or "calibration")
            display = str(command.params.get("display", "") or "").strip()
            suffix = display if display else (translate('{v0:g} px/cm', v0=scale) if math.isfinite(scale) else kind)
            return translate('Scale calibration: {v0}.', v0=suffix)
        if command.op == "set_info_points":
            keys = ", ".join(sorted(str(key) for key in command.params.get("values", {})))
            return translate('Update information points: {v0}.', v0=keys or 'none')
        if command.op == "set_info_events":
            return translate('Update information events ({v0}).', v0=len(command.params.get('events', []) or []))
        if command.op == "interpolate":
            anchors = command.params.get("anchors", [])
            frames = [safe_int(a.get("frame"), None) for a in anchors]
            frames = [f for f in frames if f is not None]
            gap_ranges = command.params.get("gap_ranges", [])
            if gap_ranges:
                return translate('Interpolate ID {v0} across gaps {v1}.', v0=command.params.get('track_id'), v1=ranges_to_text(gap_ranges))
            return translate('Interpolate ID {v0} across frames {v1}-{v2}.', v0=command.params.get('track_id'), v1=min(frames) if frames else '?', v2=max(frames) if frames else '?')
        if command.op == "swap_range":
            ranges = command.params.get("ranges", [])
            id_a = command.params.get("id_a")
            id_b = command.params.get("id_b")
            scope = ranges_to_text(actual_ranges) if actual_ranges else 'none'
            if command.params.get("_all_frames_scope"):
                scope = translate('All frame ({v0})', v0=scope)
            return translate('Swap IDs {v0} and {v1} on frames {v2}; {v3} row(s) will change.', v0=id_a, v1=id_b, v2=scope, v3=count)
        if command.op == "add":
            ranges = command.params.get("ranges", [])
            new_count = sum((int(e) - int(s) + 1) for s, e in ranges)
            scope = ranges_to_text(ranges)
            if command.params.get("_all_frames_scope"):
                scope = translate('All frame ({v0})', v0=scope)
            return translate('Add {v0} row(s) on frames {v1}.', v0=new_count, v1=scope)
        return translate('{v0} will affect {v1} row(s), frames: {v2}.', v0=translate(command.op), v1=count, v2=translate(frame_text))

    def add_command(self, command: EditCommand) -> None:
        from media.video_timeline import capture_command_pictures
        capture_command_pictures(self, command)
        command.history_order = time.time_ns()
        self.commands.append(command)
        self.redo_commands = []
        self.rebuild()

    def undo(self) -> EditCommand | None:
        if not self.commands:
            return None
        command = self.commands.pop()
        self.redo_commands.append(command)
        self.rebuild()
        return command

    def redo(self) -> EditCommand | None:
        if not self.redo_commands:
            return None
        command = self.redo_commands.pop()
        self.commands.append(command)
        self.rebuild()
        return command

    def make_ranges(self, text: str, *, current_frame: int | None = None, default_all: bool = False) -> list[tuple[int, int]]:
        if default_all:
            default_start, default_end = self.min_frame, self.max_frame
        else:
            frame = int(current_frame or self.min_frame)
            default_start = default_end = frame
        return parse_frame_ranges(
            text,
            min_frame=self.min_frame,
            max_frame=self.max_frame,
            default_start=default_start,
            default_end=default_end,
        )

    def next_available_track_id(self) -> int:
        if self.working_df.empty or "track_id" not in self.working_df.columns:
            return 1
        values = pd.to_numeric(self.working_df["track_id"], errors="coerce").dropna()
        if values.empty:
            return 1
        return int(values.max()) + 1

    def frame_rows(self, frame_id: int, *, drawable_only: bool = False) -> pd.DataFrame:
        if self.working_df.empty:
            return pd.DataFrame()
        rows = self.working_df[pd.to_numeric(self.working_df["frame"], errors="coerce").astype("Int64").eq(int(frame_id))].copy()
        if drawable_only:
            rows = rows[bool_keep_mask(rows)].copy()
        return rows.sort_values(["track_id", "class", "x", "y"], na_position="last")

    def track_frames(self, track_id: Any, *, kept_only: bool = True) -> list[int]:
        if self.working_df.empty:
            return []
        tid = safe_int(track_id, None)
        if tid is None:
            return []
        mask = pd.to_numeric(self.working_df["track_id"], errors="coerce").eq(tid)
        if kept_only:
            mask &= bool_keep_mask(self.working_df)
        frames = pd.to_numeric(self.working_df.loc[mask, "frame"], errors="coerce").dropna().astype(int)
        return sorted(set(frames.tolist()))

    def track_rows(self, track_id: Any, *, kept_only: bool = False) -> pd.DataFrame:
        if self.working_df.empty:
            return pd.DataFrame()
        tid = safe_int(track_id, None)
        if tid is None:
            return pd.DataFrame()
        mask = pd.to_numeric(self.working_df["track_id"], errors="coerce").eq(tid)
        if kept_only:
            mask &= bool_keep_mask(self.working_df)
        rows = self.working_df.loc[mask].copy()
        return rows.sort_values(["frame", "x", "y"], na_position="last")

    def interpolation_gap_plan(
        self,
        track_id: Any,
        start_frame: int,
        end_frame: int,
    ) -> tuple[list[dict[str, float]], list[tuple[int, int]]]:
        """Return local endpoints for every bounded gap touched by a rough frame span."""
        rows = self.track_rows(track_id, kept_only=True)
        if rows.empty:
            return [], []

        geometry = ["x", "y", "w", "h"]
        work = rows.copy()
        work["_interp_frame"] = pd.to_numeric(work.get("frame"), errors="coerce")
        for column in geometry:
            work[f"_interp_{column}"] = pd.to_numeric(work.get(column), errors="coerce")
        required = ["_interp_frame"] + [f"_interp_{column}" for column in geometry]
        work = work.dropna(subset=required)
        if work.empty:
            return [], []

        work["_interp_frame"] = work["_interp_frame"].round().astype(int)
        work["_interp_detected"] = (
            pd.to_numeric(work["detected"], errors="coerce").fillna(0)
            if "detected" in work.columns
            else 0
        )
        work["_interp_confidence"] = (
            pd.to_numeric(work["confidence"], errors="coerce").fillna(-math.inf)
            if "confidence" in work.columns
            else -math.inf
        )
        work = work.sort_values(
            ["_interp_frame", "_interp_detected", "_interp_confidence"],
            ascending=[True, False, False],
            kind="mergesort",
        ).drop_duplicates("_interp_frame", keep="first")

        selected_start, selected_end = sorted((int(start_frame), int(end_frame)))
        endpoint_rows: dict[int, pd.Series] = {}
        gap_ranges: list[tuple[int, int]] = []
        previous: pd.Series | None = None
        for _, row in work.sort_values("_interp_frame", kind="mergesort").iterrows():
            if previous is not None:
                left_frame = int(previous["_interp_frame"])
                right_frame = int(row["_interp_frame"])
                if right_frame > left_frame + 1:
                    gap_start = left_frame + 1
                    gap_end = right_frame - 1
                    if gap_end >= selected_start and gap_start <= selected_end:
                        gap_ranges.append((gap_start, gap_end))
                        endpoint_rows[left_frame] = previous
                        endpoint_rows[right_frame] = row
            previous = row

        anchors = [
            {
                "frame": int(frame),
                **{
                    column: float(row[f"_interp_{column}"])
                    for column in geometry
                },
            }
            for frame, row in sorted(endpoint_rows.items())
        ]
        return anchors, gap_ranges

    def track_summary(self, track_id: Any) -> dict[str, Any]:
        frames = self.track_frames(track_id)
        tid = safe_int(track_id, None)
        rows = self.working_df[pd.to_numeric(self.working_df.get("track_id"), errors="coerce").eq(tid)].copy() if tid is not None else pd.DataFrame()
        classes = sorted(set(rows.get("class", pd.Series(dtype=str)).dropna().astype(str).tolist())) if not rows.empty else []
        ranges = contiguous_ranges(frames)
        analysis = self.analysis_ranges()
        crosses_window = bool(analysis and any(
            not any(start <= first <= last <= end for start, end in analysis) for first, last in ranges))
        return {
            "track_id": tid,
            "display_id": display_track_id(tid),
            "frame_count": len(frames),
            "ranges": ranges,
            "ranges_text": ranges_to_text(ranges),
            "classes": ", ".join(classes),
            "has_gap": len(ranges) > 1,
            "crosses_analysis_window": crosses_window,
        }

    def hit_test(self, frame_id: int, x_px: int, y_px: int) -> list[dict[str, Any]]:
        rows = self.frame_rows(frame_id, drawable_only=True)
        if rows.empty:
            return []
        hits: list[dict[str, Any]] = []
        for idx, row in rows.iterrows():
            x = safe_float(row.get("x"), math.nan)
            y = safe_float(row.get("y"), math.nan)
            w = safe_float(row.get("w"), math.nan)
            h = safe_float(row.get("h"), math.nan)
            if not all(math.isfinite(v) for v in [x, y, w, h]):
                continue
            left, right = x - w / 2.0, x + w / 2.0
            top, bottom = y - h / 2.0, y + h / 2.0
            if left <= x_px <= right and top <= y_px <= bottom:
                hits.append(
                    {
                        "index": int(idx),
                        "uid": str(row.get("_review_uid")),
                        "track_id": safe_int(row.get("track_id"), -1),
                        "area": float(w * h),
                        "center": (float(x), float(y)),
                    }
                )
        return sorted(hits, key=lambda item: (float(item["area"]), abs(item["center"][0] - x_px) + abs(item["center"][1] - y_px)))

    def row_by_uid(self, uid: str) -> pd.Series | None:
        if not uid or self.working_df.empty or "_review_uid" not in self.working_df.columns:
            return None
        rows = self.working_df[self.working_df["_review_uid"].astype(str).eq(str(uid))]
        if rows.empty:
            return None
        return rows.iloc[0]

    def neighbor_uid(self, selected_uid: str, direction: str, frame_id: int) -> str | None:
        selected = self.row_by_uid(selected_uid)
        if selected is None:
            return None
        sx = safe_float(selected.get("x"))
        sy = safe_float(selected.get("y"))
        candidates = self.frame_rows(frame_id, drawable_only=True)
        candidates = candidates[candidates["_review_uid"].astype(str).ne(str(selected_uid))]
        best_uid = None
        best_score = math.inf
        fallback_uid = None
        fallback_score = math.inf
        for _, row in candidates.iterrows():
            x = safe_float(row.get("x"))
            y = safe_float(row.get("y"))
            dx = x - sx
            dy = y - sy
            if direction == "left" and dx >= 0:
                continue
            if direction == "right" and dx <= 0:
                continue
            if direction == "up" and dy >= 0:
                continue
            if direction == "down" and dy <= 0:
                continue
            primary = abs(dx) if direction in {"left", "right"} else abs(dy)
            secondary = abs(dy) if direction in {"left", "right"} else abs(dx)
            distance = math.hypot(dx, dy)
            if distance < fallback_score:
                fallback_score = distance
                fallback_uid = str(row.get("_review_uid"))
            # Prefer boxes in a local cone around the requested direction,
            # otherwise fall back to the nearest item in that half-plane.
            if secondary > max(60.0, primary * 1.5):
                continue
            score = primary + secondary * 0.35
            if score < best_score:
                best_score = score
                best_uid = str(row.get("_review_uid"))
        return best_uid or fallback_uid

    def _affected_mask(self, df: pd.DataFrame, command: EditCommand) -> pd.Series | None:
        op = command.op
        params = command.params
        if op in {"delete", "class", "merge", "split", "set_id", "update_box", "swap_range"}:
            ranges = params.get("ranges") or [(self.min_frame, self.max_frame)]
            mask = mask_for_ranges(df["frame"], ranges)
            if op == "swap_range":
                id_a = safe_int(params.get("id_a"), None)
                id_b = safe_int(params.get("id_b"), None)
                if id_a is None or id_b is None:
                    return pd.Series(False, index=df.index)
                ids = pd.to_numeric(df["track_id"], errors="coerce")
                return mask & (ids.eq(id_a) | ids.eq(id_b))
            if op == "merge":
                source_id = safe_int(params.get("source_id"), None)
                if source_id is None:
                    return pd.Series(False, index=df.index)
                return mask & pd.to_numeric(df["track_id"], errors="coerce").eq(source_id)
            track_id = safe_int(params.get("track_id"), None)
            if track_id is not None:
                mask &= pd.to_numeric(df["track_id"], errors="coerce").eq(track_id)
            if 'track_ids' in params:
                mask &= pd.to_numeric(df["track_id"], errors="coerce").isin(params['track_ids'])
            uid = params.get("uid")
            if uid:
                mask &= df.get("_review_uid", pd.Series("", index=df.index)).astype(str).eq(str(uid))
            if 'target_uids' in params:
                mask &= df.get('_review_uid', pd.Series('',index=df.index)).astype(str).isin(params['target_uids'])
            return mask
        return None

    def _apply_command(self, df: pd.DataFrame, command: EditCommand, *, in_place: bool = False) -> pd.DataFrame:
        self.edit_checkpoint()
        op = command.op
        params = command.params
        out = df if in_place else df.copy()
        edit_time = command.created_at
        if op in {"batch_edit", "change_position"}:
            for child_data in list(params.get("commands", []) or []):
                if not isinstance(child_data, dict):
                    continue
                child = EditCommand(
                    str(child_data.get("op", "")),
                    dict(child_data.get("params", {}) or {}),
                    created_at=str(
                        child_data.get("created_at", edit_time)
                    ),
                    note=str(child_data.get("note", "") or ""),
                )
                if child.op:
                    out = self._apply_command(out, child, in_place=True)
            return out.reset_index(drop=True)
        if op == "tracking_session":
            if params.get("_picture_rebase"):
                # Pending edits target pictures, not the provisional row UID
                # displayed before the timeline was verified.
                rows = list(params.get("added_rows", [])) + list(params.get("modified_rows", []))
                frames = {int(r["frame"]) for r in rows + list(params.get("removed_rows", []))}
                if not out.empty:
                    mask = out["frame"].isin(frames) & out["track_id"].eq(params["track_id"])
                    originals = {int(r["frame"]): r for r in out.loc[mask].to_dict("records")}
                    out = out.loc[~mask].copy()
                else:
                    originals = {}
                unique = {}
                for row in sorted(rows, key=lambda r: r.get("_picture_serial", 0)):
                    row = dict(row)
                    row.pop("_picture_serial", None)
                    original = originals.get(int(row["frame"]))
                    if original:
                        row["_review_uid"] = original["_review_uid"]
                    unique[int(row["frame"])] = row
                if unique:
                    out = pd.concat([out, pd.DataFrame(unique.values())], ignore_index=True, sort=False)
                return out.reset_index(drop=True)
            remove_uids = {str(row["_review_uid"]) for row in params.get("removed_rows", [])}
            if remove_uids and "_review_uid" in out:
                out = out.loc[~out["_review_uid"].astype(str).isin(remove_uids)].copy()
            rows = list(params.get("added_rows", [])) + list(params.get("modified_rows", []))
            if rows:
                out = pd.concat([out, pd.DataFrame(rows)], ignore_index=True, sort=False)
            modified={str(row['_review_uid']) for row in params.get('modified_rows',[])}
            if modified and '_review_uid' in out:
                self._refresh_linear_neighbors(out,out.index[out['_review_uid'].astype(str).isin(modified)],command)
            return out.reset_index(drop=True)
        if op == "binding_delta":
            remove_uids = {
                str(value)
                for value in params.get("remove_uids", [])
                if str(value).strip()
            }
            if remove_uids and "_review_uid" in out.columns:
                out = out.loc[~out["_review_uid"].astype(str).isin(remove_uids)].copy()
            add_rows = list(params.get("add_rows", []) or [])
            if add_rows:
                out = pd.concat(
                    [out, pd.DataFrame(add_rows)],
                    ignore_index=True,
                    sort=False,
                )
            if "_review_uid" in out.columns:
                out = out.drop_duplicates(subset=["_review_uid"], keep="last")
            return out.reset_index(drop=True)
        if op == "delete":
            mask = self._affected_mask(out, command)
            return out.loc[~mask].copy() if mask is not None else out
        if op == "class":
            mask = self._affected_mask(out, command)
            if mask is not None and mask.any():
                new_class = str(params.get("class", "")).strip().lower()
                out.loc[mask, "class"] = new_class
                self._mark_rows(out, mask, edit_time, "class", command.note)
            return out
        if op == "merge":
            return self._apply_merge(out, command)
        if op == "split":
            mask = self._affected_mask(out, command)
            new_id = safe_int(params.get("new_id"), None)
            if new_id is None:
                values = pd.to_numeric(out["track_id"], errors="coerce").dropna()
                new_id = int(values.max()) + 1 if not values.empty else 1
            if mask is not None and mask.any():
                out.loc[mask, "track_id"] = int(new_id)
                self._mark_rows(out, mask, edit_time, "split", command.note)
            return out
        if op == "set_id":
            mask = self._affected_mask(out, command)
            new_id = safe_int(params.get("new_id"), None)
            if mask is not None and mask.any() and new_id is not None:
                out.loc[mask, "track_id"] = int(new_id)
                self._mark_rows(out, mask, edit_time, "set_id", command.note)
                if move := params.get('_track_label_move'):
                    self._move_track_label(*move)
                if params.get('remove_uids'):
                    out = out.loc[~out['_review_uid'].isin(params['remove_uids'])]
            return out
        if op == "swap_rows":
            uid_a = str(params.get("uid_a", ""))
            uid_b = str(params.get("uid_b", ""))
            if not uid_a or not uid_b or uid_a == uid_b or "_review_uid" not in out.columns:
                return out
            mask_a = out["_review_uid"].astype(str).eq(uid_a)
            mask_b = out["_review_uid"].astype(str).eq(uid_b)
            if mask_a.sum() != 1 or mask_b.sum() != 1:
                return out
            a_idx = out.index[mask_a][0]
            b_idx = out.index[mask_b][0]
            a_id = out.at[a_idx, "track_id"]
            b_id = out.at[b_idx, "track_id"]
            out.at[a_idx, "track_id"] = b_id
            out.at[b_idx, "track_id"] = a_id
            self._mark_rows(out, mask_a | mask_b, edit_time, "swap_rows", command.note)
            return out
        if op == "swap_range":
            mask = self._affected_mask(out, command)
            id_a = safe_int(params.get("id_a"), None)
            id_b = safe_int(params.get("id_b"), None)
            if mask is not None and mask.any() and id_a is not None and id_b is not None and id_a != id_b:
                track_values = pd.to_numeric(out.loc[mask, "track_id"], errors="coerce")
                mask_a = mask.copy()
                mask_b = mask.copy()
                mask_a.loc[mask] = track_values.eq(id_a).to_numpy()
                mask_b.loc[mask] = track_values.eq(id_b).to_numpy()
                out.loc[mask_a, "track_id"] = int(id_b)
                out.loc[mask_b, "track_id"] = int(id_a)
                self._mark_rows(out, mask, edit_time, "swap_range", command.note)
            return out
        if op == "update_box":
            mask = self._affected_mask(out, command)
            box = params.get("box", {})
            if mask is not None and mask.any():
                for col in ["x", "y", "w", "h"]:
                    if col in box and safe_float(box[col], math.nan) == safe_float(box[col], math.nan):
                        out.loc[mask, col] = float(box[col])
                from core.pose import apply_pose
                apply_pose(out, out.index[mask], params)
                self._mark_rows(out, mask, edit_time, "update_box", command.note)
                self._refresh_linear_neighbors(out,out.index[mask],command)
            return out
        if op == "add":
            return self._apply_add(out, command)
        if op == "interpolate":
            return self._apply_interpolate(out, command)
        if op == "set_window":
            if "start_frame" in params:
                self.working_analysis_start_frame = safe_int(params["start_frame"], None)
            if "end_frame" in params:
                self.working_analysis_end_frame = safe_int(params["end_frame"], None)
            if self.working_analysis_end_frame is not None and self.working_analysis_end_frame <= 0:
                self.working_analysis_end_frame = None
            return out
        if op == "set_capture":
            self.working_capture_frame = safe_int(params.get("capture_frame"), None)
            return out
        if op == "set_hive":
            from core.markers import marker_value

            values = self.working_info_points.get('markers')
            origin = marker_value(self, 'origin') if isinstance(values, dict) else None
            x = safe_float(params.get("x"), math.nan)
            y = safe_float(params.get("y"), math.nan)
            self.working_hive_x_px = int(round(x)) if math.isfinite(x) else None
            self.working_hive_y_px = int(round(y)) if math.isfinite(y) else None
            if math.isfinite(x) and math.isfinite(y):
                self.working_info_points['hive_reference_frame'] = safe_int(params.get('frame'), 1) or 1
            else:
                self.working_info_points.pop('hive_reference_frame', None)
            if isinstance(values, dict):
                hive = (dict(x=self.working_hive_x_px, y=self.working_hive_y_px,
                             frame=self.working_info_points['hive_reference_frame'])
                        if 'hive_reference_frame' in self.working_info_points else None)
                self.working_info_points['markers'] = {**values, 'origin': origin, 'hive': hive}
            else:
                self.working_info_points.pop('axis_origin', None)
            return out
        if op == "set_scale":
            scale = safe_float(params.get("scale_px_per_cm"), math.nan)
            if math.isfinite(scale) and scale > 0:
                self.scale_px_per_cm = float(scale)
                self.scale_calibration = float(scale)
            return out
        if op == "set_scale_calibration":
            if params.get("scale_calibration") is None and params.get("scale_px_per_cm", 0) is None:
                self.scale_px_per_cm = 0.0
                self.scale_calibration = None
                return out
            calibration = normalize_calibration(params.get("scale_calibration"), params.get("scale_px_per_cm"))
            scale = calibration_mean_scale(calibration, params.get("scale_px_per_cm"))
            if math.isfinite(scale) and scale > 0:
                self.scale_px_per_cm = float(scale)
                self.scale_calibration = copy_scale_calibration(calibration)
            return out
        if op == "set_info_points":
            values = dict(params.get("values", {}) or {})
            for key, value in values.items():
                key = str(key)
                if value is None or (isinstance(value, str) and not value.strip()):
                    self.working_info_points.pop(key, None)
                else:
                    self.working_info_points[key] = value
            return out
        if op == "set_track_label":
            track_id = int(params['track_id'])
            label = str(params.get('label', '')).strip()
            if label:
                self.working_track_labels[track_id] = label
            else:
                self.working_track_labels.pop(track_id, None)
            return out
        if op == "set_info_events":
            events: list[dict[str, Any]] = []
            for event in list(params.get("events", []) or []):
                if not isinstance(event, dict):
                    continue
                event_type = str(event.get("type", "")).strip()
                start = safe_int(event.get("start"), None)
                end = safe_int(event.get("end"), None)
                if not event_type or start is None or end is None:
                    continue
                if start > end:
                    start, end = end, start
                events.append({"type": event_type, "start": int(start), "end": int(end),
                               **({"note": str(event["note"])} if event.get("note") else {}),
                               **({"event_kind": "interval"} if event.get("event_kind") == "interval" else {}),
                               **({"boris": event["boris"]} if isinstance(event.get("boris"), dict) else {})})
            self.working_info_events = events
            return out
        return out

    def _move_track_label(self, source_id, target_id):
        label = self.working_track_labels.pop(source_id, None)
        if label is not None:
            self.working_track_labels[target_id] = label

    def _mark_rows(self, df: pd.DataFrame, mask: pd.Series, edit_time: str, op: str, note: str) -> None:
        ensure_review_columns_text(df)
        df.loc[mask, "review_edit_status"] = "edited"
        df.loc[mask, "review_edit_time"] = edit_time
        df.loc[mask, "review_edit_op"] = op
        df.loc[mask, "review_edit_note"] = note
        if "_bind_derived" in df.columns and "_bind_modified" in df.columns:
            derived = mask & df["_bind_derived"].fillna(False).astype(bool)
            if bool(derived.any()):
                df.loc[derived, "_bind_modified"] = True

    @staticmethod
    def _row_is_interpolated(row: pd.Series) -> bool:
        numeric_flags = [safe_int(row.get(key), 0) or 0 for key in ["interpolated", "is_interpolated"]]
        source = str(row.get("source", "")).strip().lower()
        state = str(row.get("state", "")).strip().lower()
        position_source = str(row.get("position_source", "")).strip().lower()
        return any(numeric_flags) or "interp" in source or "interp" in state or "interp" in position_source

    def _linear_edit_segments(self, df, index):
        """Only contiguous interpolated neighbors bounded by retained anchor rows."""
        if len(index)==0:return []
        pieces=[];edited=set(index)
        for tid in df.loc[index,'track_id'].dropna().unique():
            track_index=(self._index_for_track(tid) if df is getattr(self,'working_df',None)
                         and hasattr(self,'_index_for_track') else df.index[df.track_id.eq(tid)])
            rows=df.loc[track_index].sort_values('frame',kind='stable')
            frames=rows.frame.to_numpy(dtype=int)
            flags=np.zeros(len(rows),dtype=bool)
            for key in ('interpolated','is_interpolated'):
                if key in rows:flags|=pd.to_numeric(rows[key],errors='coerce').fillna(0).to_numpy()!=0
            for key in ('source','state','position_source','association_route'):
                if key in rows:flags|=rows[key].astype(str).str.contains('interp',case=False,regex=False).to_numpy()
            if 'review_edit_op' in rows:flags|=rows.review_edit_op.eq('interpolate').fillna(False).to_numpy(dtype=bool)
            chosen=np.array([idx in edited for idx in rows.index]);flags[chosen]=False
            boundaries=np.r_[0,np.flatnonzero(np.diff(frames)!=1)+1,len(rows)]
            for first,last in zip(boundaries[:-1],boundaries[1:]):
                anchors=np.flatnonzero(~flags[first:last])+first
                anchors=np.unique(np.r_[first,anchors,last-1])
                for left,right in zip(anchors[:-1],anchors[1:]):
                    if right>left+1 and (chosen[left] or chosen[right]):
                        pieces.append((rows.index[left],rows.index[right],rows.index[left+1:right]))
        return pieces

    def linear_edit_index(self, index):
        result=pd.Index(index)
        for _left,_right,inside in self._linear_edit_segments(self.working_df,index):result=result.union(inside)
        return result.union(self._dependent_poses(self.working_df,index))

    def _store_interpolated_pose(self, df, i, pose):
        from core.pose import encode, point_geometry
        for key, value in point_geometry(pose,self.width,self.height).items():
            df.at[i,key] = value
        df.at[i,'pose_json'] = encode(pose)

    def _dependent_poses(self, df, index, *, refresh=False):
        """Point-only gaps may lie on otherwise observed boxes."""
        if 'pose_json' not in df or not len(index):
            return df.index[:0]
        from core.pose import decode
        from core.pose_edit import update_interpolated_nodes
        touched = []
        for tid,group in df.loc[index].groupby('track_id'):
            ids = (self._index_for_track(tid) if df is getattr(self,'working_df',None)
                   and hasattr(self,'_index_for_track') else df.index[df.track_id.eq(tid)])
            rows = df.loc[ids,['frame','pose_json']]
            frames = set(group.frame)
            candidates = rows.pose_json.astype('string').str.contains('"anchors"',regex=False,na=False)
            if not candidates.any():
                continue
            lookup = dict(zip(rows.frame,rows.pose_json))
            for i,frame,value in rows.loc[candidates].itertuples(name=None):
                pose = decode(value)
                relevant = {k for n in pose.get('nodes',{}).values() if n.get('origin')=='interpolated'
                            and frames.intersection(n.get('anchors',())) for k in n['anchors']}
                if not relevant:
                    continue
                touched.append(i)
                if refresh:
                    anchors = {f:decode(lookup.get(f)) for f in relevant}
                    if update_interpolated_nodes(frame,pose,anchors):
                        self._store_interpolated_pose(df,i,pose)
        return pd.Index(touched,dtype=df.index.dtype)

    def _refresh_linear_neighbors(self, df, index, command, *, mark_review=True, pieces=None):
        point_changes = pd.Index(index)
        if command.params.get("pose_json"):
            point_changes = point_changes.union(self._dependent_poses(df,index,refresh=True))
        if command.params.get("points_only") or (command.params.get("pose_json") and not command.params.get("box")):
            return point_changes
        if pieces is None:
            pieces = self._linear_edit_segments(df, index)
        changed = point_changes
        ranges = command.params.get('curve_ranges')
        for key in ('interpolated','is_interpolated'):
            if key in df:df.loc[index,key]=0
        for key in ('source','position_source','association_route','state'):
            if key in df:
                mask=df.loc[index,key].astype(str).str.contains('interp',case=False,regex=False)
                df.loc[index[mask],key]='active' if key=='state' else 'manual_point'
        columns=['review_edit_status','review_edit_time','review_edit_op','review_edit_note']
        if mark_review:df.loc[index,columns]=['edited',command.created_at,command.op,command.note]
        elif 'review_edit_op' in df:
            previous=df.loc[index,'review_edit_op'].eq('interpolate')
            df.loc[index[previous],'review_edit_op']=''
        for left,right,inside in pieces:
            if ranges:
                inside = inside[mask_for_ranges(df.loc[inside, 'frame'], ranges).to_numpy()]
                if inside.empty:
                    continue
            ratio=(df.loc[inside,'frame'].to_numpy(dtype=float)-float(df.at[left,'frame']))/float(df.at[right,'frame']-df.at[left,'frame'])
            for key in ('x','y','w','h'):
                a,b=safe_float(df.at[left,key],math.nan),safe_float(df.at[right,key],math.nan)
                if math.isfinite(a) and math.isfinite(b):df.loc[inside,key]=a+(b-a)*ratio
            if 'pose_json' in df:
                from core.pose import decode
                from core.pose_edit import update_interpolated_nodes
                anchors = {int(df.at[i,'frame']):decode(df.at[i,'pose_json']) for i in (left,right)}
                for i in inside:
                    pose = decode(df.at[i,'pose_json'])
                    if update_interpolated_nodes(int(df.at[i,'frame']),pose,anchors):
                        self._store_interpolated_pose(df,i,pose)
            if mark_review:df.loc[inside,columns]=['edited',command.created_at,'interpolate',command.note]
            changed=changed.union(inside)
        return changed

    def _apply_merge(self, df: pd.DataFrame, command: EditCommand) -> pd.DataFrame:
        """Merge IDs with identical collision handling in live and replay paths."""
        out = df.copy()
        source_id = safe_int(command.params.get("source_id"), None)
        target_id = safe_int(command.params.get("target_id"), None)
        if source_id is None or target_id is None or source_id == target_id or out.empty:
            return out

        ranges = command.params.get("ranges") or [(self.min_frame, self.max_frame)]
        frame_values = pd.to_numeric(out.get("frame", pd.Series(index=out.index, dtype=float)), errors="coerce")
        range_mask = pd.Series(False, index=out.index)
        for start, end in ranges:
            start_i, end_i = sorted((int(start), int(end)))
            range_mask |= frame_values.between(start_i, end_i, inclusive="both")
        track_values = pd.to_numeric(out.get("track_id", pd.Series(index=out.index, dtype=float)), errors="coerce")
        source_idx = out.index[range_mask & track_values.eq(source_id)]
        target_idx = out.index[range_mask & track_values.eq(target_id)]
        if source_idx.empty and not command.params.get('interpolate_between'):
            return out

        source_frames = frame_values.loc[source_idx]
        target_frames = frame_values.loc[target_idx]
        drop_rows: set[Any] = set()
        common_frames = set(source_frames.dropna().round().astype(int)) & set(target_frames.dropna().round().astype(int))
        interpolate_anchors = list(command.params.get("interpolate_anchors") or [])
        interpolate_gap_ranges = list(
            command.params.get("interpolate_gap_ranges") or []
        )
        if (
            bool(command.params.get("interpolate_between", False))
            and len(interpolate_anchors) < 2
        ):
            interpolation_source_idx = out.index[track_values.eq(source_id)]
            interpolation_target_idx = out.index[track_values.eq(target_id)]
            source_frame_ids = sorted(
                set(frame_values.loc[interpolation_source_idx].dropna().round().astype(int).tolist())
            )
            target_frame_ids = sorted(
                set(frame_values.loc[interpolation_target_idx].dropna().round().astype(int).tolist())
            )
            endpoints: tuple[Any, int, Any, int] | None = None
            if target_frame_ids and source_frame_ids:
                if target_frame_ids[-1] < source_frame_ids[0]:
                    endpoints = (
                        interpolation_target_idx,
                        int(target_frame_ids[-1]),
                        interpolation_source_idx,
                        int(source_frame_ids[0]),
                    )
                elif source_frame_ids[-1] < target_frame_ids[0]:
                    endpoints = (
                        interpolation_source_idx,
                        int(source_frame_ids[-1]),
                        interpolation_target_idx,
                        int(target_frame_ids[0]),
                    )

            def endpoint_anchor(indices: Any, frame: int) -> dict[str, float] | None:
                candidates = out.loc[indices].copy()
                candidate_frames = pd.to_numeric(
                    candidates.get("frame"), errors="coerce"
                ).round()
                candidates = candidates.loc[candidate_frames.eq(int(frame))].copy()
                if candidates.empty:
                    return None
                candidates["_merge_interp"] = candidates.apply(
                    lambda row: int(self._row_is_interpolated(row)), axis=1
                )
                candidates["_merge_detected"] = pd.to_numeric(
                    candidates.get(
                        "detected", pd.Series(0, index=candidates.index)
                    ),
                    errors="coerce",
                ).fillna(0)
                candidates["_merge_confidence"] = pd.to_numeric(
                    candidates.get(
                        "confidence", pd.Series(-1, index=candidates.index)
                    ),
                    errors="coerce",
                ).fillna(-1)
                candidates = candidates.sort_values(
                    ["_merge_interp", "_merge_detected", "_merge_confidence"],
                    ascending=[True, False, False],
                    kind="stable",
                )
                row = candidates.iloc[0]
                anchor = {"frame": int(frame)}
                for column in ("x", "y", "w", "h"):
                    value = safe_float(row.get(column), math.nan)
                    if not math.isfinite(value):
                        return None
                    anchor[column] = float(value)
                return anchor

            if endpoints is not None:
                left_indices, left_frame, right_indices, right_frame = endpoints
                left_anchor = endpoint_anchor(left_indices, left_frame)
                right_anchor = endpoint_anchor(right_indices, right_frame)
                if (
                    left_anchor is not None
                    and right_anchor is not None
                    and int(right_frame) > int(left_frame) + 1
                ):
                    interpolate_anchors = [left_anchor, right_anchor]
                    interpolate_gap_ranges = [
                        (int(left_frame) + 1, int(right_frame) - 1)
                    ]
        for frame in common_frames:
            source_at_frame = source_frames.index[source_frames.round().eq(frame)]
            target_at_frame = target_frames.index[target_frames.round().eq(frame)]
            source_interp = {idx: self._row_is_interpolated(out.loc[idx]) for idx in source_at_frame}
            target_interp = {idx: self._row_is_interpolated(out.loc[idx]) for idx in target_at_frame}
            if any(not value for value in target_interp.values()):
                drop_rows.update(idx for idx, value in source_interp.items() if value)
            if any(not value for value in source_interp.values()):
                drop_rows.update(idx for idx, value in target_interp.items() if value)
        if drop_rows:
            out = out.drop(index=list(drop_rows)).copy()

        frame_values = pd.to_numeric(out.get("frame", pd.Series(index=out.index, dtype=float)), errors="coerce")
        range_mask = pd.Series(False, index=out.index)
        for start, end in ranges:
            start_i, end_i = sorted((int(start), int(end)))
            range_mask |= frame_values.between(start_i, end_i, inclusive="both")
        source_mask = range_mask & pd.to_numeric(out["track_id"], errors="coerce").eq(source_id)
        if source_mask.any():
            out.loc[source_mask, "track_id"] = int(target_id)
            self._mark_rows(out, source_mask, command.created_at, "merge", command.note)
        if len(interpolate_anchors) >= 2:
            interpolation_command = EditCommand(
                "interpolate",
                {
                    "track_id": int(target_id),
                    "anchors": interpolate_anchors,
                    "gap_ranges": list(interpolate_gap_ranges),
                    "override_existing": False,
                },
                created_at=command.created_at,
                note=command.note or "interpolate between merged IDs",
            )
            out = self._apply_interpolate(out, interpolation_command)
        return out

    @staticmethod
    def _clear_match_metadata(row: dict[str, Any]) -> None:
        exact_columns = {
            "auto_track_id",
            "auto_raw_track_id",
            "det_row_id",
            "detection_track_id",
            "detection_raw_track_id",
            "match_distance_px",
            "match_status",
            "merge_position_mode",
            "position_source_policy",
        }
        for column in list(row):
            lower = str(column).lower()
            if lower in exact_columns or lower.startswith("manual_") or lower.startswith("matched"):
                row[column] = 0 if lower in {"matched", "manual_input_interpolated"} else ""

    def _apply_add(self, df: pd.DataFrame, command: EditCommand) -> pd.DataFrame:
        params = command.params
        ranges = params.get("ranges") or [(self.min_frame, self.min_frame)]
        track_id = safe_int(params.get("track_id"), None)
        if track_id is None:
            values = pd.to_numeric(df["track_id"], errors="coerce").dropna()
            track_id = int(values.max()) + 1 if not values.empty else 1
        class_name = str(params.get("class", "bee")).strip().lower() or "bee"
        box = params.get("box", {})
        x = safe_float(box.get("x"), math.nan)
        y = safe_float(box.get("y"), math.nan)
        w = safe_float(box.get("w"), math.nan)
        h = safe_float(box.get("h"), math.nan)
        if not all(math.isfinite(v) for v in [x, y, w, h]):
            raise ValueError("Add command requires numeric x,y,w,h.")
        rows: list[dict[str, Any]] = []
        template = df.iloc[0].to_dict() if not df.empty else {col: "" for col in self.original_columns}
        # Never borrow another observation's keypoints or flags.
        for key in ("pose_json","pose_review"):
            if key in template:
                template[key] = ""
        if params.get("pose_json"):
            from core.pose import decode
            if not decode(params["pose_json"]) or len(ranges)!=1 or ranges[0][0]!=ranges[0][1]:
                raise ValueError("Choose one frame for a new pose.")
            template.update(pose_json=params["pose_json"],pose_review="manual")
        bind_template: dict[str, Any] = {}
        if not df.empty and "_bind_derived" in df.columns:
            same_id = pd.to_numeric(df.get("track_id"), errors="coerce").eq(int(track_id))
            bound_rows = df.loc[same_id & df["_bind_derived"].fillna(False).astype(bool)]
            if not bound_rows.empty:
                bind_template = {
                    column: bound_rows.iloc[-1].get(column)
                    for column in INTERNAL_COLUMNS
                    if column.startswith("_bind_") and column in bound_rows.columns
                }
        for start, end in ranges:
            for frame in range(int(start), int(end) + 1):
                row = dict(template)
                row.pop('_picture_refs', None)
                row.pop('_picture_serial', None)
                for col in self.original_columns + REVIEW_COLUMNS + INTERNAL_COLUMNS:
                    row.setdefault(col, "")
                row["frame"] = int(frame)
                row["track_id"] = int(track_id)
                if "raw_track_id" in row:
                    row["raw_track_id"] = -1
                row["raw_det_index"] = -1
                if "raw_frame" in row:
                    row["raw_frame"] = -1
                row["association_route"] = "manual"
                row["class"] = class_name
                row["detected"] = 0
                row["source"] = "manual_edit"
                row["state"] = "active"
                row["confidence"] = np.nan
                row["x"] = float(x)
                row["y"] = float(y)
                row["w"] = float(w)
                row["h"] = float(h)
                if "analysis_keep" in row:
                    row["analysis_keep"] = 1
                if "position_source" in row:
                    row["position_source"] = "manual_edit"
                row["review_edit_status"] = "added"
                row["review_edit_time"] = command.created_at
                row["review_edit_op"] = "add"
                row["review_edit_note"] = command.note
                row["_source_row_index"] = -1
                row["_review_uid"] = f"add:{command.created_at}:{frame}:{track_id}:{len(rows)}"
                if bind_template:
                    row.update(bind_template)
                    row["_bind_modified"] = True
                    row["_bind_manual_only"] = True
                rows.append(row)
        if not rows:
            return df
        return pd.concat([df, pd.DataFrame(rows)], ignore_index=True, sort=False)

    def _apply_interpolate(self, df: pd.DataFrame, command: EditCommand) -> pd.DataFrame:
        self.edit_checkpoint()
        params = command.params
        track_id = safe_int(params.get("track_id"), None)
        anchors_raw = params.get("anchors", [])
        override_existing = bool(params.get("override_existing", False))
        include_anchor_frames = bool(params.get("include_anchor_frames", False))
        gap_ranges = [
            tuple(sorted((int(start), int(end))))
            for start, end in params.get("gap_ranges", [])
        ]
        gap_ranges = normalize_frame_ranges(gap_ranges)
        gap_ends = [end for _, end in gap_ranges]
        if track_id is None or not anchors_raw:
            return df

        anchor_map: dict[int, dict[str, float]] = {}
        for anchor in anchors_raw:
            frame = safe_int(anchor.get("frame"), None)
            if frame is None:
                continue
            box = {col: safe_float(anchor.get(col), math.nan) for col in ["x", "y", "w", "h"]}
            if all(math.isfinite(v) for v in box.values()):
                anchor_map[int(frame)] = box
        if len(anchor_map) < 2:
            return df

        out = df.copy()
        # Interpolation routinely produces fractional pixel geometry.  CSVs
        # loaded from integer-only detections may keep these columns as int64,
        # which newer pandas versions refuse to update with floats.
        for column in ("x", "y", "w", "h", "x1", "y1", "x2", "y2", "area", "x_cm", "y_cm"):
            if column in out.columns and not pd.api.types.is_float_dtype(out[column].dtype):
                out[column] = pd.to_numeric(out[column], errors="coerce").astype(float)
        tid_mask = pd.to_numeric(out["track_id"], errors="coerce").eq(track_id)
        existing = out.loc[tid_mask].copy()
        # Build an index only for frames that interpolation can visit. Keep the
        # full track for the original template even when both anchors are new.
        frame_values = pd.to_numeric(existing["frame"], errors="coerce")
        span = existing.loc[frame_values.between(min(anchor_map), max(anchor_map))]

        points: dict[int, dict[str, float]] = dict(anchor_map)
        ordered_frames = sorted(points)
        if len(ordered_frames) < 2:
            return out

        template = existing.iloc[0].to_dict() if not existing.empty else (out.iloc[0].to_dict() if not out.empty else {col: "" for col in self.original_columns})
        added_rows: list[dict[str, Any]] = []
        span_frames = frame_values.loc[span.index].astype(int)
        existing_by_frame = span.groupby(span_frames, sort=False).groups
        kept_frames = set(span_frames.loc[bool_keep_mask(span)])
        changed_indexes = []

        from core.pose_edit import interpolate_nodes
        for key in ("pose_json","pose_review"):
            if key in template:
                template[key] = ""
        pose_mode = params.get("pose_mode","both")
        values = {}
        if pose_mode != "box" and "pose_json" in span and (not span.empty or params.get("pose_template")):
            from core.pose import decode
            active = span.loc[bool_keep_mask(span)]
            if params.get("pose_template") or any(decode(value) for value in active.pose_json):
                intervals = gap_ranges or [(ordered_frames[0]+1,ordered_frames[-1]-1)]
                intervals = [(max(a,ordered_frames[0]+1),min(b,ordered_frames[-1]-1)) for a,b in intervals]
                if params.get("pose_action") == "remove":
                    intervals = gap_ranges
                values = interpolate_nodes(active[["frame","pose_json"]].to_dict("records"), intervals,
                                           params.get("pose_keys"), override_existing,
                                           action=params.get("pose_action","fill"),
                                           endpoints=params.get("pose_endpoints",()), template=params.get("pose_template"))
                changed = active.loc[active.frame.isin(values)]
                if not changed.empty:
                    for i, frame in changed.frame.items():
                        self._store_interpolated_pose(out,i,decode(values[frame]))
                    out.loc[changed.index,"pose_review"] = "manual" if params.get("pose_action") else "interpolated"
                    self._mark_rows(out,out.index.isin(changed.index),command.created_at,'pose_interpolate',command.note)

        def requested_frames(first: int, stop: int):
            if pose_mode == "points":
                if params.get('create_point_rows'):
                    yield from (f for f in sorted(values) if first <= f < stop and f not in existing_by_frame)
                return
            if not gap_ranges:
                yield from range(first, stop)
                return
            for i in range(bisect_left(gap_ends, first), len(gap_ranges)):
                start, end = gap_ranges[i]
                if start >= stop:
                    break
                yield from range(max(first, start), min(stop, end + 1))

        for left, right in zip(ordered_frames[:-1], ordered_frames[1:]):
            if right <= left:
                continue
            left_box = points[left]
            right_box = points[right]
            first = left if include_anchor_frames else left + 1
            stop = right + 1 if include_anchor_frames else right
            for n, frame in enumerate(requested_frames(first, stop)):
                if n % 64 == 0:
                    self.edit_checkpoint()
                ratio = (frame - left) / float(right - left)
                box = {col: float(left_box[col] + (right_box[col] - left_box[col]) * ratio) for col in ["x", "y", "w", "h"]}
                idx = existing_by_frame.get(frame)
                if frame in values and (pose_mode == 'points' or (box['w']==box['h']==0)):
                    from core.pose import encode, point_geometry
                    pose = decode(values[frame])
                    if idx is None:
                        pose['box_source'] = 'none'
                    box.update(point_geometry(pose,self.width,self.height))
                    values[frame] = encode(pose)
                if idx is not None and len(idx):
                    if not override_existing:
                        if frame in kept_frames or getattr(self, "_replay_preserve_inactive", False):
                            continue
                        # A deleted row is a gap, not an existing annotation.
                        # Reuse one row/UID without reviving deleted duplicates.
                        idx = idx[:1]
                        if "pose_json" in out:
                            out.loc[idx,"pose_json"] = values.get(frame,"")
                            out.loc[idx,"pose_review"] = "interpolated" if frame in values else ""
                    for col, value in box.items():
                        out.loc[idx, col] = value
                    if "analysis_keep" in out.columns:
                        out.loc[idx, "analysis_keep"] = 1
                    if "detected" in out.columns:
                        out.loc[idx, "detected"] = 0
                    if "source" in out.columns:
                        out.loc[idx, "source"] = "manual_interp"
                    if "position_source" in out.columns:
                        out.loc[idx, "position_source"] = "manual_interp"
                    if "state" in out.columns:
                        out.loc[idx, "state"] = "active"
                    for column in list(out.columns):
                        lower = str(column).lower()
                        if lower.startswith("manual_") or lower.startswith("matched") or lower in {
                            "auto_track_id", "auto_raw_track_id", "det_row_id", "detection_track_id",
                            "detection_raw_track_id", "match_distance_px", "match_status",
                            "merge_position_mode", "position_source_policy",
                        }:
                            if lower in {"matched", "manual_input_interpolated"}:
                                clear_value: Any = 0
                            elif pd.api.types.is_numeric_dtype(out[column].dtype):
                                clear_value = np.nan
                            else:
                                clear_value = ""
                            out.loc[idx, column] = clear_value
                    for column in ["interpolated", "is_interpolated"]:
                        if column in out.columns:
                            out.loc[idx, column] = 1
                    changed_indexes.extend(idx)
                else:
                    row = dict(template)
                    if frame in values:
                        row.update(pose_json=values[frame],pose_review="interpolated")
                    for col in self.original_columns + REVIEW_COLUMNS + INTERNAL_COLUMNS:
                        row.setdefault(col, "")
                    row["frame"] = int(frame)
                    row["track_id"] = int(track_id)
                    self._clear_match_metadata(row)
                    if "raw_track_id" in row:
                        row["raw_track_id"] = -1
                    row["raw_det_index"] = -1
                    if "raw_frame" in row:
                        row["raw_frame"] = -1
                    row["association_route"] = "interpolated"
                    for col, value in box.items():
                        row[col] = value
                    row["detected"] = 0
                    row["source"] = "manual_interp"
                    row["state"] = "active"
                    row["confidence"] = np.nan
                    if "analysis_keep" in row:
                        row["analysis_keep"] = 1
                    if "position_source" in row:
                        row["position_source"] = "manual_interp"
                    for column in ["interpolated", "is_interpolated"]:
                        if column in row:
                            row[column] = 1
                    if "matched" in row:
                        row["matched"] = 0
                    row["review_edit_status"] = "added"
                    row["review_edit_time"] = command.created_at
                    row["review_edit_op"] = "interpolate"
                    row["review_edit_note"] = command.note
                    row["_source_row_index"] = -1
                    row["_review_uid"] = f"interp:{command.created_at}:{frame}:{track_id}:{len(added_rows)}"
                    if bool(row.get("_bind_derived", False)):
                        row["_bind_modified"] = True
                        row["_bind_manual_only"] = True
                    added_rows.append(row)
        if changed_indexes:
            mask = pd.Series(out.index.isin(changed_indexes),index=out.index)
            self._mark_rows(out,mask,command.created_at,"interpolate",command.note)
        if added_rows:
            if 'state' not in out:out['state'] = 'active'
            out = pd.concat([out, pd.DataFrame(added_rows)], ignore_index=True, sort=False)
        return out

    def recompute_derived(self, df: pd.DataFrame) -> pd.DataFrame:
        out = normalize_core_columns(df)
        for col in ["x", "y", "w", "h"]:
            out[col] = pd.to_numeric(out[col], errors="coerce")
        if "x1" in out.columns:
            out["x1"] = out["x"] - (out["w"] / 2.0)
        if "y1" in out.columns:
            out["y1"] = out["y"] - (out["h"] / 2.0)
        if "x2" in out.columns:
            out["x2"] = out["x"] + (out["w"] / 2.0)
        if "y2" in out.columns:
            out["y2"] = out["y"] + (out["h"] / 2.0)
        if "area" in out.columns:
            out["area"] = out["w"] * out["h"]
        if self.scale_px_per_cm > 0 and ("x_cm" in out.columns or "y_cm" in out.columns):
            xy = out[["x", "y"]].to_numpy(dtype=float)
            metric = pixels_to_metric(self.scale_calibration or self.scale_px_per_cm, xy)
            if "x_cm" in out.columns:
                out["x_cm"] = metric[:, 0]
            if "y_cm" in out.columns:
                out["y_cm"] = metric[:, 1]
        keep = bool_keep_mask(out)
        kept = out.loc[keep, ["frame", "track_id", "class"]]
        bee_counts = kept[kept["class"].eq("bee")].groupby("frame").size()
        hornet_counts = kept[kept["class"].eq("hornet")].groupby("frame").size()
        if "bee_count" in out.columns:
            out["bee_count"] = out["frame"].map(bee_counts).fillna(0).astype(int)
        if "hornet_count" in out.columns:
            out["hornet_count"] = out["frame"].map(hornet_counts).fillna(0).astype(int)
        if "is_first_frame" in out.columns:
            out["is_first_frame"] = 0
        if "is_last_frame" in out.columns:
            out["is_last_frame"] = 0
        if "track_id" in out.columns and not kept.empty:
            grouped = kept.groupby("track_id", dropna=False)["frame"]
            first_frames = grouped.transform("min")
            last_frames = grouped.transform("max")
            kept_index = kept.index
            if "is_first_frame" in out.columns:
                out.loc[kept_index, "is_first_frame"] = (kept["frame"].values == first_frames.values).astype(int)
            if "is_last_frame" in out.columns:
                out.loc[kept_index, "is_last_frame"] = (kept["frame"].values == last_frames.values).astype(int)
        sort_cols = [col for col in ["frame", "track_id", "class", "x", "y"] if col in out.columns]
        return out.sort_values(sort_cols, na_position="last").reset_index(drop=True)

    def save_edited(self, output_dir: str | Path | None = None) -> tuple[Path, Path | None, Path | None]:
        if self.annotation_path is None:
            raise RuntimeError("No annotation file has been loaded.")
        out_dir = Path(output_dir) if output_dir else self.annotation_path.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = timestamp()
        csv_out = out_dir / f"{self.annotation_path.stem}.sqlite"
        return self.save_edited_as(csv_out)

    def export_legacy_csv(self, csv_out: str | Path, *, progress=None, registered=False) -> tuple[Path, None, Path]:
        """Export rows and metadata without history or a change of working store."""
        import os
        from tempfile import NamedTemporaryFile
        from uuid import uuid4
        from core.annotation_geometry import REGISTERED_COLUMNS, registered_annotation_rows
        from core.annotation_store import COMPACT_COLUMNS, STORAGE_METADATA, packed, row_video_columns
        from core.boutlist_fields import ANNOTATION_FILE_COLUMNS, annotation_metadata_without_verification
        from core.csv_snapshot import csv_sha256, publish_csv_pair
        from media.video_timeline import has_picture_refs

        if getattr(self, 'save_mode', 'full') == 'delta':
            raise ValueError('CSV export requires a full annotation snapshot.')
        if any(has_picture_refs(c.params) for c in self.commands) or (
            '_picture_refs' in self.working_df and any(
                has_picture_refs({'_picture_refs': v}) for v in self.working_df['_picture_refs']
            )
        ):
            raise RuntimeError('Picture identities must be verified before CSV export.')
        csv_out = Path(csv_out)
        if csv_out.suffix.lower() != '.csv':
            raise ValueError('Legacy CSV export requires a .csv destination.')
        if self.is_geometry_revision_source(csv_out):
            raise ValueError('Choose a new file for the geometry revision.')
        if getattr(self, 'store_metadata', {}).get('export_frame_range') is not None and self.is_protected_segment_target(csv_out):
            raise ValueError('Save the selected ranges to a separate file.')
        excluded = set(INTERNAL_COLUMNS) | OBSOLETE_BIND_SOURCE_COLUMNS | {
            'camera_motion_active', 'import_source_csv', 'annotation_reviewer_metadata',
        } | set(REGISTERED_COLUMNS)
        export = self.working_df.drop(columns=[c for c in excluded if c in self.working_df] + row_video_columns(self.working_df.columns))
        if 'import_source_csv' in self.working_df:
            origins = self.working_df.get('source_annotation_path', pd.Series('', index=self.working_df.index)).fillna('').astype(str)
            export['source_annotation_path'] = origins.mask(origins.eq(''), self.working_df['import_source_csv'].fillna('').astype(str))
        # CSV is an interchange table, not an embedded raw database.
        values = {k: v for k, v in self.metadata.items() if k not in STORAGE_METADATA | COMPACT_COLUMNS | {
            'raw_cache', 'raw_storage', 'raw_source_id', 'raw_metadata', 'csv_sha256',
            'csv_snapshot_id', 'metric_coordinate_contract',
        }}
        self.update_saved_marker_metadata(values)
        values.pop('track_labels', None)
        values.pop(PROJECT_DISPLAY_STYLE_KEY, None)
        if registered:
            values.setdefault('info_video', self.video_info())
            values.setdefault('camera_anchor_keyframes', self.metadata.get('camera_anchor_keyframes') or {})
            if not values['camera_anchor_keyframes'] and 'camera_anchor_keyframes' in self.working_df:
                raw = self.working_df['camera_anchor_keyframes'].dropna().astype(str).str.strip()
                raw = raw[raw != '']
                if len(raw):
                    values['camera_anchor_keyframes'] = json.loads(raw.iloc[0])
            coordinates, contract = registered_annotation_rows(
                export, dict(values, save_revision=self.metadata.get('save_revision')),
            )
            for column, data in coordinates.items():
                export[column] = data
            values['metric_coordinate_contract'] = contract
        if self.working_track_labels and 'track_id' in export:
            export['track_label'] = export['track_id'].map(self.working_track_labels).fillna('')
        values = annotation_metadata_without_verification(values, self._annotation_verification_fields(values))
        for field in ANNOTATION_FILE_COLUMNS:
            values.pop(field, None)
        video = self.video_info()
        source_video = video['video_path'] or self.metadata.get('video') or self.metadata.get('origin_video_file') or self.metadata.get('info_video', {}).get('video_path', '')
        if source_video and not Path(source_video).is_absolute() and self.annotation_path:
            source_video = str((self.annotation_path.parent / source_video).resolve())
        video.update(video_path=source_video, frames=video['total_frames'],
                     size=[video['width'], video['height']],
                     duration_s=round(video['total_frames'] / video['fps'], 6) if video['fps'] else None)
        snapshot_id = uuid4().hex
        values['csv_snapshot_id'] = video['csv_snapshot_id'] = snapshot_id
        if values.get('geometry_timeline'):
            video['geometry_timeline'] = values['geometry_timeline']
        if 'metric_coordinate_contract' in values:
            video['metric_coordinate_contract'] = values['metric_coordinate_contract']
        values.update(info_video=video, video=source_video, origin_video_file=source_video,
                      format='annotation-reviewer-csv', frame_numbering='decoded_order_1_based',
                      confidence_scale='0..100', coordinate_format='xywh_center_pixels')
        for column in COMPACT_COLUMNS - {'annotation_reviewer_metadata'}:
            if column in values:
                export[column] = ''
                if not export.empty:
                    export.at[export.index[0], column] = packed(values[column])
        for column in export.select_dtypes(include='object'):
            export[column] = export[column].map(
                lambda value: packed(value) if isinstance(value, (dict, list, tuple)) else value
            )
        columns = list(dict.fromkeys(c for c in self.original_columns + list(export.columns) if c in export))
        if 'info_points' in columns:
            columns.remove('info_video')
            columns.insert(columns.index('info_points'), 'info_video')
        log_out = csv_out.with_name(f'{csv_out.stem}_edit_log.txt')
        metadata_out = csv_out.with_suffix('.metadata.json')
        if progress is not None:
            progress('write')
        csv_out.parent.mkdir(parents=True, exist_ok=True)
        temporary = []
        try:
            with NamedTemporaryFile(mode='w', encoding='utf-8-sig', newline='', delete=False,
                                    prefix=f'.{csv_out.name}.', suffix='.tmp', dir=csv_out.parent) as stream:
                temporary.append(Path(stream.name))
                export.to_csv(stream, index=False, columns=columns, chunksize=5000)
                stream.flush()
                os.fsync(stream.fileno())
            with NamedTemporaryFile(mode='w', encoding='utf-8', delete=False, prefix=f'.{metadata_out.name}.',
                                    suffix='.tmp', dir=csv_out.parent) as stream:
                temporary.append(Path(stream.name))
                values['csv_sha256'] = csv_sha256(temporary[0])
                stream.write(packed(values))
                stream.flush()
                os.fsync(stream.fileno())
            publish_csv_pair(csv_out, metadata_out, *temporary, values['csv_sha256'])
        finally:
            for path in temporary:
                path.unlink(missing_ok=True)
        if progress is not None:
            progress('finish')
        try:
            with log_out.open(encoding='utf-8-sig', errors='replace') as stream:
                legacy_log = all(stream.readline().startswith(prefix)
                                 for prefix in ('source_csv=', 'edited_csv=', 'history_count='))
            if legacy_log:
                log_out.unlink()
        except OSError:
            pass
        return csv_out, None, metadata_out

    def update_saved_marker_metadata(self, values):
        from app.constants import REVIEWER_METADATA_KEYS

        values.update(info_points=self.annotation_markers(), info_events=list(self.working_info_events),
                      scale_calibration=calibration_to_json_value(self.scale_calibration))
        values.update(getattr(self, 'store_metadata', {}))
        for key in ('csv_sha256', 'csv_snapshot_id', 'metric_coordinate_contract'):
            values.pop(key, None)
        if {'x_cm', 'y_cm'} & set(self.working_df.columns):
            # Incremental database edits can contain old and new source-derived rows.
            values['metric_coordinate_contract'] = dict(version=1, space='legacy_source_derived')
        if self.working_track_labels:
            values['track_labels'] = self.working_track_labels
        else:
            values.pop('track_labels', None)
        points = values['info_points']
        # Legacy readers can still use their existing top-level field names.
        for key in REVIEWER_METADATA_KEYS:
            if key in values and key not in ('markers', 'marker_types'):
                values[key] = points.get(key)
        for key in ('markers', 'marker_types'):
            values.pop(key, None)
        values.update({key: points[key] for key in ('bout_id', 'trial_id') if key in points})
        values.update(nest_x_px=points.get('hive_x_px'), nest_y_px=points.get('hive_y_px'))
        for key in ('analysis_start_frame', 'analysis_end_frame'):
            value = getattr(self, 'working_' + key)
            values[key] = value
            if value is not None:
                points[key] = value
            else:
                points.pop(key, None)

    def adopt_saved_camera_solution(self, snapshot, *, current_camera=None):
        """Reuse a successful save's final poses if its Anchor evidence is current.

        Save workers own a frozen copy. Publishing its result must not require a
        reopen, or overwrite a Camera edit made while that copy was being saved.
        Presentation-only fields are retained from the current camera payload.
        """
        from core.camera_geometry import camera_geometry_fingerprint
        from core.camera_solution import analysis_camera_motion, normalize_camera_payload

        saved = getattr(snapshot, '_saved_camera_payload', None)
        if not isinstance(saved, dict):
            return
        if current_camera is None:
            current_camera = getattr(self, 'store_metadata', {}).get(
                'camera_anchor_keyframes', self.metadata.get('camera_anchor_keyframes'))
            if current_camera is None and 'camera_anchor_keyframes' in self.working_df:
                entries = self.working_df['camera_anchor_keyframes'].dropna().astype(str).str.strip()
                entries = entries[entries != '']
                if len(entries):
                    current_camera = json.loads(entries.iloc[0])
        if not isinstance(current_camera, dict):
            return
        try:
            current_camera = normalize_camera_payload(current_camera)
            if camera_geometry_fingerprint(current_camera) != camera_geometry_fingerprint(saved):
                return
        except (ValueError, TypeError, KeyError):
            return
        status = analysis_camera_motion(saved).solution_status
        if status not in ('saved_camera_solution', 'camera_disabled', 'missing_saved_camera_solution'):
            return
        current = copy.deepcopy(current_camera)
        if status == 'saved_camera_solution':
            current['resolved_motion'] = copy.deepcopy(saved['resolved_motion'])
        else:
            current.pop('resolved_motion', None)
        self.metadata['camera_anchor_keyframes'] = current
        if 'camera_anchor_keyframes' in getattr(self, 'store_metadata', {}):
            self.store_metadata['camera_anchor_keyframes'] = copy.deepcopy(current)

    def _annotation_verification_fields(self, values):
        from core.boutlist_fields import nonstandard_point_fields, verification_field_names

        return (set(getattr(self, '_verification_fields', ())) | verification_field_names(values.get('verify_types'))
                | nonstandard_point_fields(values) | nonstandard_point_fields({'info_points': self.working_info_points}))

    def is_geometry_revision_source(self, path: str | Path) -> bool:
        revision = self.metadata.get('geometry_revision')
        source = revision.get('source') if isinstance(revision, dict) else None
        return self._matches_source(path, source)

    @staticmethod
    def _matches_source(path, source) -> bool:
        if not source:
            return False
        target, original = Path(path), Path(source)
        return (target.resolve() == original.resolve()
                or (target.is_file() and original.is_file() and target.samefile(original)))

    def is_protected_segment_target(self, path: str | Path) -> bool:
        """A partial export must not replace a loaded or fully saved project."""
        target = Path(path)
        resolved = target.resolve()
        return any(resolved == project.resolve()
                   or (target.is_file() and project.is_file() and target.samefile(project))
                   for project in (self.annotation_path, self.last_saved_path) if project is not None)

    def save_edited_as(
        self,
        csv_out: str | Path,
        *,
        history_entries: list[dict[str, Any]] | None = None,
        copy_working: bool = True,
        replace_existing: bool = False,
        progress=None,
    ) -> tuple[Path, Path | None, Path | None]:
        from core.annotation_store import SQLITE_SUFFIXES, empty_result_shell
        csv_out = Path(csv_out)
        if csv_out.suffix.lower() not in SQLITE_SUFFIXES:
            csv_out = csv_out.with_suffix(".sqlite")
        if self.requires_separate_save(csv_out):
            raise ValueError('Incremental save is unavailable for the source. Choose a new filename.')
        if getattr(self, 'store_metadata', {}).get('export_frame_range') is not None and self.is_protected_segment_target(csv_out):
            raise ValueError('Save the selected ranges to a separate file.')
        current_path = self.last_saved_path
        if current_path is None and self.annotation_path and self.annotation_path.suffix.lower() in SQLITE_SUFFIXES:
            current_path = self.annotation_path
        same_target = current_path is not None and current_path.resolve() == csv_out.resolve()
        target_exists = csv_out.exists()
        replace_shell = target_exists and not (same_target or replace_existing) and empty_result_shell(csv_out)
        if target_exists and not (same_target or replace_existing or replace_shell):
            raise ValueError("The target already exists and is not the current annotation project. Choose a new filename.")
        if not getattr(self, "_prepared_save", False):
            if copy_working:
                snapshot, token = self.prepare_save(csv_out, history_entries=history_entries)
            else:
                # Legacy workers already own a frozen table and may have
                # transformed rows without using the session's edit API.
                snapshot = copy.copy(self)
                snapshot._prepared_save = True
                snapshot.save_mode = "full"
                snapshot._prepared_history = history_entries
                snapshot.deleted_save_uids = ()
                target = Path(csv_out)
                same_store = bool(self.last_saved_path and self.last_saved_path.resolve() == target.resolve())
                snapshot.expected_store_revision = self._store_revision if same_store else None
                token = self._save_generation
                self._save_command_signatures[token] = self._command_signature()
            result = snapshot.save_edited_as(csv_out, copy_working=False, replace_existing=replace_existing, progress=progress)
            self.mark_saved(token, snapshot.saved_store_revision, result[0])
            self.adopt_saved_camera_solution(snapshot)
            return result
        if history_entries is None:
            history_entries = self._prepared_history
        from media.video_timeline import has_picture_refs
        if any(has_picture_refs(c.params) for c in self.commands):
            raise RuntimeError('Picture identities are still being verified. Final annotation output must wait for the frame index.')
        if '_picture_refs' in self.working_df and any(has_picture_refs({'_picture_refs': v}) for v in self.working_df['_picture_refs']):
            raise RuntimeError('Some annotation pictures have not been mapped to decoded frame numbers yet.')
        csv_out = Path(csv_out)
        from core.annotation_store import SQLITE_SUFFIXES, annotation_writer, resolve_raw_source
        if csv_out.suffix.lower() not in SQLITE_SUFFIXES: csv_out = csv_out.with_suffix('.sqlite')
        export = self.working_df
        if export.empty and not set(REQUIRED_COLUMNS).intersection(export):
            export = export.reindex(columns=[*export.columns, *REQUIRED_COLUMNS])
        if 'import_source_csv' in export:
            origins = export.get('source_annotation_path', pd.Series('', index=export.index)).fillna('').astype(str)
            export = export.assign(source_annotation_path=origins.mask(origins.eq(''), export['import_source_csv'].fillna('').astype(str)))
        excluded = set(INTERNAL_COLUMNS) - {'_review_uid'}
        excluded |= OBSOLETE_BIND_SOURCE_COLUMNS | {'camera_motion_active', 'import_source_csv', 'annotation_reviewer_metadata'}
        export = export.drop(columns=[c for c in excluded if c in export])
        video = self.video_info()
        source_video = video['video_path'] or self.metadata.get('video') or self.metadata.get('origin_video_file') or self.metadata.get('info_video', {}).get('video_path', '')
        if source_video and not Path(source_video).is_absolute() and self.annotation_path:
            source_video = str((self.annotation_path.parent / source_video).resolve())
        video['video_path'] = source_video
        from core.annotation_store import COMPACT_COLUMNS
        values = {k: v for k, v in self.metadata.items() if k not in COMPACT_COLUMNS | {'columns', 'json_columns', 'json_value_columns'}}
        self.update_saved_marker_metadata(values)
        from core.boutlist_fields import ANNOTATION_FILE_COLUMNS, annotation_metadata_without_verification, is_verification_log_entry, point_command_without_verification
        verification_fields = self._annotation_verification_fields(values)
        values = annotation_metadata_without_verification(values, verification_fields)
        # The open/save path is authoritative even when a project was copied.
        for field in ANNOTATION_FILE_COLUMNS:
            values.pop(field, None)
        remove_metadata = verification_fields | {'verify_types', 'markers', 'marker_types', 'track_labels', *ANNOTATION_FILE_COLUMNS}
        points = values['info_points']
        values.update(hive_x_px=points.get('hive_x_px'), hive_y_px=points.get('hive_y_px'))
        values.update(video=video['video_path'], origin_video_file=video['video_path'],
                      info_video=video, state='complete', format='annotation-reviewer',
                      has_reviewed=True,
                      frame_numbering='decoded_order_1_based', confidence_scale='0..100',
                      coordinate_format='xywh_center_pixels', source_annotation=str(self.annotation_path or ''))
        # This is an explicit editor save, unlike analysis/registered CSV reads.
        # Persist final Camera poses here as well as in GUI save workers so a
        # headless annotation edit has the same saved-result contract.
        from core.camera_solution import editor_camera_frame_domain, freeze_camera_solution, normalize_camera_payload
        camera = values.get('camera_anchor_keyframes', self.metadata.get('camera_anchor_keyframes'))
        if camera is None and 'camera_anchor_keyframes' in export:
            camera_values = export['camera_anchor_keyframes'].dropna().astype(str).str.strip()
            camera_values = camera_values[camera_values != '']
            if len(camera_values):
                camera = json.loads(camera_values.iloc[0])
        if isinstance(camera, dict):
            camera = normalize_camera_payload(camera)
            has_anchors = any(any(point is not None for point in points) for points in camera.get('keyframes', {}).values())
            if has_anchors or not camera.get('enabled', True):
                count, count_source = editor_camera_frame_domain(
                    camera, self.total_frames, values,
                    source_count_verified=bool(getattr(self, 'video_frame_count_verified', False)),
                    frame_values=pd.to_numeric(export['frame'], errors='coerce').dropna().tolist() if 'frame' in export else ())
                camera = freeze_camera_solution(camera, count, frame_count_source=count_source)
            values['camera_anchor_keyframes'] = camera
        entries = history_entries if history_entries is not None else list(getattr(self, 'persisted_history', [])) + [
            dict(time=c.created_at, op=c.op, ids='', frames='', details=c.describe(), undone=False)
            for c in self.commands]
        if self.save_mode == 'full' and 'import_source_csv' in self.working_df:
            sources = self.working_df['import_source_csv'].fillna('').astype(str)
            values['import_sources'] = {k: int(v) for k, v in sources.value_counts(sort=False).items() if k}
        commands = getattr(self, 'command_records', None)
        if commands is None and not getattr(self, '_skip_saved_commands', False):
            commands = list(getattr(self, 'persisted_commands', [])) + [
                dict(op=c.op, params=c.params, created_at=c.created_at, note=c.note, undone=undone)
                for undone, records in ((False, self.commands), (True, self.redo_commands)) for c in records]
        entries = [entry for entry in entries if not is_verification_log_entry(entry, verification_fields)]
        if commands:
            clean = []
            for command in commands:
                if command.get('op') == 'set_info_points':
                    params = point_command_without_verification(command.get('params', {}))
                    if params is None:
                        continue
                    command = {**command, 'params': params}
                clean.append(command)
            commands = clean
        from core.undo_archive import undo_state_without_verification
        undo_state = undo_state_without_verification(getattr(self, 'undo_state', None))
        source = getattr(self, 'last_saved_path', None) or self.annotation_path
        raw_cache = None if values.get('raw_storage') == 'omitted' else resolve_raw_source(
            values.get('raw_cache'), self.annotation_path or csv_out,
            project=source, expected=values.get('raw_metadata'))
        compact = bool(getattr(self, 'compact_save', False))
        from core.display_settings import PROJECT_DISPLAY_STYLE_KEY
        styles = values.get(PROJECT_DISPLAY_STYLE_KEY)
        if compact or styles == {}:
            values.pop(PROJECT_DISPLAY_STYLE_KEY, None)
            remove_metadata.add(PROJECT_DISPLAY_STYLE_KEY)
        if compact or isinstance(styles, dict) and 'camera/hud_scale' not in styles.get('global', {}):
            if isinstance(camera, dict) and 'hud_scale' in camera:
                values['camera_anchor_keyframes'] = {k: v for k, v in camera.items() if k != 'hud_scale'}
        if compact:
            if points.get('marker_types'):
                definitions = [{k: v for k, v in row.items() if k != 'style'} for row in points['marker_types']]
                values['info_points'] = dict(points, marker_types=definitions)
        with annotation_writer(csv_out, source=source if not replace_existing else None,
                               replace_existing=replace_existing and not same_target,
                               allow_existing=same_target or replace_shell or (replace_existing and target_exists),
                               require_empty=replace_shell, progress=progress) as store:
            clone_source = getattr(self, '_save_clone_source', None)
            if clone_source is not None and store.copied_source != Path(clone_source).resolve():
                from core.annotation_store import SaveRevisionConflict
                raise SaveRevisionConflict('The Save As destination appeared or the source could not be cloned. Choose a new filename and retry.')
            if self.save_mode == 'delta':
                store.save_delta(export, deleted_uids=self.deleted_save_uids,
                                 metadata_values=values, history=entries, commands=commands,
                                 expected_revision=self.expected_store_revision,
                                 raw_cache=raw_cache, raw_metadata=values.get('raw_metadata'),
                                 remove_metadata=remove_metadata, compact=compact,
                                 undo_state=undo_state, progress=progress)
            else:
                store.save(export, metadata_values=values, history=entries, commands=commands,
                           expected_revision=self.expected_store_revision,
                           raw_cache=raw_cache, raw_metadata=values.get('raw_metadata'), compact=compact,
                           remove_metadata=remove_metadata,
                           undo_state=undo_state, progress=progress)
            self.saved_store_revision = store.revision
        self._saved_camera_payload = copy.deepcopy(values.get('camera_anchor_keyframes'))
        self.last_saved_path = csv_out
        self.dirty = False
        return csv_out, None, None


# Consolidated optimized annotation sessions.
INCREMENTAL_OPS = {
    "batch_edit",
    "binding_delta",
    "delete",
    "class",
    "merge",
    "split",
    "set_id",
    "update_box",
    "swap_range",
    "add",
    "interpolate",
    "tracking_session",
    "set_window",
    "set_capture",
    "set_hive",
    "set_scale",
    "set_scale_calibration",
    "set_info_points",
    "set_info_events",
    "set_track_label",
}

_UNDO_METADATA_FIELDS = {
    'set_window': ('working_analysis_start_frame', 'working_analysis_end_frame'),
    'set_capture': ('working_capture_frame',),
    'set_hive': ('working_hive_x_px', 'working_hive_y_px', 'working_info_points'),
    'set_info_points': ('working_info_points',),
    'set_info_events': ('working_info_events',),
    'set_track_label': ('working_track_labels',),
}


@dataclass
class _AppendUndo:
    index: pd.Index
    dtypes: pd.Series
    uids: tuple[str, ...]


class IndexedAnnotationSession(AnnotationSession):
    """AnnotationSession variant optimized for interactive v4 edits.

    The v1-v3 session rebuilds the full command stack and recomputes all
    frame details after every edit. v4 keeps the CSV in memory, maintains
    lightweight frame/track/uid indices, and applies common narrow commands
    directly to ``working_df``. Structural or risky commands can still fall
    back to the original full rebuild path.
    """

    def __init__(self) -> None:
        super().__init__()
        self.frame_index: dict[int, pd.Index] = {}
        self.track_index: dict[int, pd.Index] = {}
        self.uid_index: dict[str, Any] = {}
        self.max_numeric_track_id = 0
        self.last_incremental = False
        self._navigation_index_revision = 0
        self._navigation_cache_revision = None
        self._navigation_queries = OrderedDict()

    def _apply_command(self, df, command, *, in_place=False):
        self.edit_checkpoint()
        children=command.params.get("commands") or []
        ids=set()
        if not df.empty and command.op in {"change_position","batch_edit"} and children:
            for child in children:
                op=child.get("op") if isinstance(child,dict) else None
                keys=("source_id","target_id") if op=="merge" else ("track_id",)
                params=child.get("params",{}) if isinstance(child,dict) else {}
                values=[safe_int(params.get(key),None) for key in keys]
                if op not in {"update_box","add","interpolate","delete","merge"} or any(v is None for v in values):
                    break
                ids.update(values)
            else:
                if df.index.is_unique and "_review_uid" in df and df["_review_uid"].is_unique:
                    # Whole affected tracks retain interpolation neighbors and
                    # binding metadata. Replaying each click/merge must not copy
                    # or scan the entire project again.
                    geometry_only=all(child["op"]=="update_box" for child in children)
                    removes_rows=any(child["op"] in {"delete","merge"} for child in children)
                    if not removes_rows or safe_int(df.iloc[0]["track_id"],None) not in ids:
                        out=df if in_place else df.copy()
                        ensure_review_columns_text(out)
                        mask=pd.to_numeric(out["track_id"],errors="coerce").isin(ids)
                        if not geometry_only and len(mask):
                            mask.iloc[0]=True  # Add's default row template.
                        local=out.loc[mask].copy()
                        state_added=False
                        for child in children:
                            had_state="state" in local
                            step=EditCommand(child["op"],dict(child["params"]),
                                created_at=child.get("created_at",command.created_at),note=child.get("note",""))
                            local=super()._apply_command(local,step,in_place=True)
                            if not had_state and "state" in local and step.op in {"interpolate","merge"}:
                                state_added=True
                        if geometry_only:
                            for column in local:
                                if not out.loc[local.index,column].equals(local[column]):
                                    out.loc[local.index,column]=local[column]
                            return out.reset_index(drop=True)
                        if local["_review_uid"].is_unique:
                            if state_added:
                                out["state"]="active"
                            positions=pd.Series(np.flatnonzero(mask.to_numpy()),index=out.loc[mask,"_review_uid"])
                            order=positions.reindex(local["_review_uid"]).to_numpy(dtype=float,copy=True)
                            new_rows=np.isnan(order)
                            order[new_rows]=len(out)+np.arange(new_rows.sum())
                            order=np.concatenate((np.flatnonzero(~mask.to_numpy()),order))
                            result=pd.concat([out.loc[~mask],local],ignore_index=True,sort=False)
                            return result.iloc[np.argsort(order,kind="stable")].reset_index(drop=True)
        return super()._apply_command(df,command,in_place=in_place)

    def __getstate__(self) -> dict:
        """Keep derived query results out of copies and recovery snapshots."""
        state = dict(self.__dict__)
        state.pop("_navigation_queries", None)
        state.pop("_navigation_cache_revision", None)
        state.pop("_navigation_dataframe_ref", None)
        state.pop("_navigation_dataframe_token", None)
        state.pop("_undo_patches", None)
        state.pop("_capture_undo_for", None)
        state.pop("_edit_runner", None)
        state.pop("_edit_cancel_check", None)
        return state

    def copy_for_recovery(self):
        # Navigation index maps are replaced wholesale on edits. Sharing them
        # and freezing table blocks avoids millions of copies on the GUI thread.
        memo = {id(index): index for index in (self.frame_index, self.track_index, self.uid_index)}
        if int(pd.__version__.split('.')[0]) >= 3 or pd.options.mode.copy_on_write is True:
            for frame in (self.base_df, self.working_df):
                memo[id(frame)] = frame.copy(deep=False)
        return copy.deepcopy(self, memo)

    @property
    def navigation_revision(self) -> tuple[object, int, int]:
        """Revision for frame, identity and class queries, not coordinate previews."""
        reference = getattr(self, "_navigation_dataframe_ref", None)
        if reference is None or reference() is not self.working_df:
            self._navigation_dataframe_ref = weakref.ref(self.working_df)
            self._navigation_dataframe_token = object()
        return (self._navigation_dataframe_token, self._save_generation,
                getattr(self, "_navigation_index_revision", 0))

    def _navigation_query_cache(self) -> OrderedDict:
        revision = self.navigation_revision
        if getattr(self, "_navigation_cache_revision", None) != revision:
            self._navigation_queries = OrderedDict()
            self._navigation_cache_revision = revision
        return self._navigation_queries

    def _store_navigation_query(self, key: tuple, value: Any) -> None:
        cache = self._navigation_query_cache()
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > 128:
            cache.popitem(last=False)

    def _dataframe_frame_bounds(self) -> tuple[int, int]:
        key = ("frame_bounds",)
        cache = self._navigation_query_cache()
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        bounds = (1, 1)
        if not self.working_df.empty:
            frames = pd.to_numeric(self.working_df["frame"], errors="coerce")
            minimum = safe_int(frames.min(), 1) or 1
            maximum = safe_int(frames.max(), 1) or 1
            bounds = (max(1, int(minimum)), int(maximum))
        self._store_navigation_query(key, bounds)
        return bounds

    @property
    def min_frame(self) -> int:
        return self._dataframe_frame_bounds()[0]

    @property
    def max_frame(self) -> int:
        if getattr(self, "video_frame_count_verified", False) and self.total_frames > 0:
            return int(self.total_frames)
        candidates = [self.total_frames, self._dataframe_frame_bounds()[1], self.metadata_frame_limit()]
        return max(1, *(int(value) for value in candidates if value))

    def rebuild(self) -> None:
        self.edit_checkpoint()
        super().rebuild()
        self.rebuild_indexes()
        self.last_incremental = False

    def invalidate_incremental_save(self) -> None:
        self.__dict__.pop('_undo_patches', None)
        super().invalidate_incremental_save()

    def rebuild_indexes(self, *, keep_undo: bool = False) -> None:
        self.edit_checkpoint()
        if not keep_undo:
            self.__dict__.pop('_undo_patches', None)
        self._navigation_index_revision = getattr(self, "_navigation_index_revision", 0) + 1
        self.frame_index = {}
        self.track_index = {}
        self.uid_index = {}
        self.max_numeric_track_id = 0
        df = self.working_df
        if df.empty:
            return
        if "frame" in df.columns:
            frames = pd.to_numeric(df["frame"], errors="coerce")
            valid = frames.notna()
            if valid.any():
                rounded = frames.loc[valid].round().astype(int)
                labels = rounded.index.to_numpy()
                grouped = rounded.groupby(rounded, sort=False).indices
                self.frame_index = {int(key): pd.Index(labels[value]) for key, value in grouped.items()}
        if "track_id" in df.columns:
            tracks = pd.to_numeric(df["track_id"], errors="coerce")
            valid = tracks.mod(1).eq(0)
            if valid.any():
                rounded = tracks.loc[valid].astype(int)
                labels = rounded.index.to_numpy()
                grouped = rounded.groupby(rounded, sort=False).indices
                self.track_index = {int(key): pd.Index(labels[value]) for key, value in grouped.items()}
                self.max_numeric_track_id = int(rounded.max()) if not rounded.empty else 0
        if "_review_uid" in df.columns:
            uids = df["_review_uid"].dropna().astype(str)
            uids = uids[uids.ne("")]
            self.uid_index = dict(zip(uids.to_numpy(), uids.index.to_numpy()))

    def _update_track_index(self, changed: pd.Index, tracks: set[int]) -> None:
        # Publish a replacement map since the edit worker shares the previous
        # indexes with the UI. Frame and row UID indexes did not change.
        if not self.working_df.index.is_monotonic_increasing:
            self.rebuild_indexes(keep_undo=True)
            return
        updated = self.track_index.copy()
        ids = pd.to_numeric(self.working_df.loc[changed, 'track_id'], errors='coerce')
        for track in tracks:
            rows = self._index_for_track(track).difference(changed).union(ids.index[ids.eq(track)])
            if rows.empty:
                updated.pop(track, None)
            else:
                updated[track] = rows.sort_values()
        self.track_index = updated
        self.max_numeric_track_id = max(updated, default=0)
        self._navigation_index_revision += 1

    def _index_for_frames(self, frames: Iterable[int]) -> pd.Index:
        chunks = [self.frame_index[int(frame)] for frame in frames if int(frame) in self.frame_index]
        if not chunks:
            return pd.Index([], dtype="int64")
        return pd.Index(np.concatenate([chunk.to_numpy() for chunk in chunks])).unique()

    def _index_for_ranges(self, ranges: Iterable[tuple[int, int]] | None) -> pd.Index:
        ranges = list(ranges or [(self.min_frame, self.max_frame)])
        chunks: list[np.ndarray] = []
        for start, end in ranges:
            start_i = int(start)
            end_i = int(end)
            if start_i > end_i:
                start_i, end_i = end_i, start_i
            for frame in range(max(self.min_frame, start_i), min(self.max_frame, end_i) + 1):
                idx = self.frame_index.get(int(frame))
                if idx is not None and len(idx):
                    chunks.append(idx.to_numpy())
        if not chunks:
            return pd.Index([], dtype="int64")
        return pd.Index(np.concatenate(chunks)).unique()

    def _index_for_track(self, track_id: Any) -> pd.Index:
        tid = safe_int(track_id, None)
        if tid is None:
            return pd.Index([], dtype="int64")
        return self.track_index.get(int(tid), pd.Index([], dtype="int64"))

    def affected_index(self, command: EditCommand) -> pd.Index:
        op = command.op
        params = command.params
        if op not in {"delete", "class", "merge", "split", "set_id", "update_box", "swap_range"}:
            return pd.Index([], dtype="int64")
        if 'target_uids' in params and op in {'delete','class','set_id','update_box'}:
            indexes = [self.uid_index[uid] for uid in params['target_uids'] if uid in self.uid_index]
            out = pd.Index(indexes).unique()
            if out.empty:
                return out
            subset = self.working_df.loc[out]
            mask = mask_for_ranges(subset['frame'],params.get('ranges') or [(self.min_frame,self.max_frame)])
            if safe_int(params.get('track_id'),None) is not None:
                mask &= pd.to_numeric(subset['track_id'],errors='coerce').eq(int(params['track_id']))
            if 'track_ids' in params:
                mask &= pd.to_numeric(subset['track_id'],errors='coerce').isin(params['track_ids'])
            if params.get('uid'):
                mask &= subset['_review_uid'].astype(str).eq(str(params['uid']))
            return out[mask.to_numpy()]
        if op == "swap_range":
            id_a = safe_int(params.get("id_a"), None)
            id_b = safe_int(params.get("id_b"), None)
            if id_a is None or id_b is None:
                return pd.Index([], dtype="int64")
            track_idx = self._index_for_track(id_a).union(self._index_for_track(id_b))
        elif op == "merge":
            track_idx = self._index_for_track(params.get("source_id"))
        elif 'track_ids' in params:
            chunks = [self._index_for_track(tid).to_numpy() for tid in params['track_ids']]
            track_idx = pd.Index(np.concatenate(chunks)).unique() if chunks else pd.Index([],dtype='int64')
        else:
            track_idx = self._index_for_track(params.get("track_id"))
        if track_idx.empty:return track_idx
        frames = self.working_df.loc[track_idx,'frame']
        out = track_idx[mask_for_ranges(frames,params.get('ranges') or [(self.min_frame,self.max_frame)]).to_numpy()].sort_values()
        uid = str(params.get("uid", "") or "")
        if uid:
            uid_idx = self.uid_index.get(uid)
            out = out.intersection(pd.Index([uid_idx])) if uid_idx is not None else pd.Index([], dtype="int64")
        return out

    def _frames_from_index(self, idx: pd.Index) -> set[int]:
        if idx.empty or self.working_df.empty or "frame" not in self.working_df.columns:
            return set()
        frames = pd.to_numeric(self.working_df.loc[idx, "frame"], errors="coerce").dropna().round().astype(int)
        return set(int(v) for v in frames.tolist())

    def _tracks_from_index(self, idx: pd.Index) -> set[int]:
        if idx.empty or self.working_df.empty or "track_id" not in self.working_df.columns:
            return set()
        tracks = pd.to_numeric(self.working_df.loc[idx, "track_id"], errors="coerce").dropna().round().astype(int)
        return set(int(v) for v in tracks.tolist())

    def _frames_from_ranges(self, ranges: Iterable[tuple[int, int]] | None) -> set[int]:
        frames: set[int] = set()
        for start, end in list(ranges or []):
            first,last=sorted((int(start),int(end)))
            start_i = max(self.min_frame, first)
            end_i = min(self.max_frame, last)
            frames.update(range(start_i, end_i + 1))
        return frames

    def _mark_index(self, idx: pd.Index, edit_time: str, op: str, note: str) -> None:
        if idx.empty:
            return
        ensure_review_columns_text(self.working_df)
        self.working_df.loc[idx, "review_edit_status"] = "edited"
        self.working_df.loc[idx, "review_edit_time"] = edit_time
        self.working_df.loc[idx, "review_edit_op"] = op
        self.working_df.loc[idx, "review_edit_note"] = note
        self._record_dirty_index(idx)

    def add_command(self, command: EditCommand) -> None:
        runner = getattr(self, '_edit_runner', None)
        if runner is not None:
            return runner('add_command', command)
        self.edit_checkpoint()
        from media.video_timeline import capture_command_pictures
        capture_command_pictures(self, command)
        previous_redo = list(self.redo_commands)
        command.history_order = time.time_ns()
        self.commands.append(command)
        self.redo_commands = []
        try:
            if self._apply_history_incremental(command):
                self.dirty = bool(self.commands)
                self.last_incremental = True
                return
            self.rebuild()
        except Exception:
            self.edit_checkpoint()
            # Incremental edits mutate working_df in place. Roll back a failed
            # command so the data, table and overlay cannot disagree.
            if self.commands and self.commands[-1] is command:
                self.commands.pop()
            else:
                for index in range(len(self.commands) - 1, -1, -1):
                    if self.commands[index] is command:
                        del self.commands[index]
                        break
            self.redo_commands = previous_redo
            self.rebuild()
            raise

    def _apply_history_incremental(self, command: EditCommand) -> bool:
        if command.op not in INCREMENTAL_OPS:
            return False
        self._capture_undo_for = command
        try:
            return self.apply_incremental(command)
        finally:
            self._capture_undo_for = None

    def _remember_undo_patch(self, command: EditCommand, before) -> None:
        patches = getattr(self, '_undo_patches', None)
        if patches is None:
            patches = self._undo_patches = OrderedDict()
        patches[id(command)] = (command, before)
        while len(patches) > 64 or sum(value.size for _, value in patches.values()
                                       if isinstance(value, pd.DataFrame)) > 500_000:
            patches.popitem(last=False)

    def _remember_undo_rows(self, command: EditCommand, index: pd.Index, columns=None) -> None:
        if getattr(self, '_capture_undo_for', None) is not command:
            return
        columns = self.working_df.columns if columns is None else self.working_df.columns.intersection(columns)
        if len(index) * len(columns) <= 100_000:
            self._remember_undo_patch(command, self.working_df.loc[index, columns].copy())

    def _geometry_undo_pieces(self, command: EditCommand, index: pd.Index):
        pieces = self._linear_edit_segments(self.working_df, index)
        if getattr(self, '_capture_undo_for', None) is command:
            touched = index.append([inside for _, _, inside in pieces]).unique()
            if command.params.get("pose_json"):
                touched = touched.union(self._dependent_poses(self.working_df,index))
            self._remember_undo_rows(command, touched)
        return pieces

    def _index_after_append(self, command, previous, *, appended_only=True):
        # concat renumbers even a sparse index. Restore its labels on undo so that
        # earlier row patches (e.g. deletion before gap filling) remain usable.
        count = len(self.working_df) - len(previous)
        capture = (appended_only and getattr(self, '_capture_undo_for', None) is command
                   and 0 < count <= 10000 and '_review_uid' in self.working_df)
        self.rebuild_indexes(keep_undo=capture)
        if capture:
            uids = tuple(self.working_df['_review_uid'].iloc[-count:])
            self._remember_undo_patch(command, _AppendUndo(previous.index, previous.dtypes, uids))

    def _restore_undo_patch(self, command: EditCommand) -> bool:
        patch = getattr(self, '_undo_patches', {}).pop(id(command), None)
        if patch is None or patch[0] is not command:
            return False
        before = patch[1]
        if isinstance(before, _AppendUndo):
            df = self.working_df
            n = len(before.index)
            if len(df) != n + len(before.uids) or tuple(df['_review_uid'].iloc[n:]) != before.uids:
                return False
            added = df.index[n:]
            frames, tracks = self._frames_from_index(added), self._tracks_from_index(added)
            restored = df.iloc[:n].loc[:, before.dtypes.index].copy()
            restored.index = before.index
            for column, dtype in before.dtypes.items():
                if restored[column].dtype != dtype:
                    restored[column] = restored[column].astype(dtype)
            self.working_df = restored
            self._record_deleted_uids(before.uids)
            self.rebuild_indexes(keep_undo=True)
            self._recompute_partial(affected_frames=frames, affected_tracks=tracks)
            return True
        if isinstance(before, dict):
            for name, value in before.items():
                setattr(self, name, value)
            if command.op in {'set_scale', 'set_scale_calibration'}:
                self._recompute_geometry(self.working_df.index)
            return True
        if before.empty:
            return True
        df = self.working_df
        index = before.index
        resolved_collision = command.op == 'set_id' and bool(command.params.get('remove_uids'))
        frame_counts = resolved_collision or command.op in {'delete', 'class', 'swap_range'}
        identity_only = command.op in {'split', 'set_id'} and not resolved_collision
        identity_edit = command.op in {'split', 'set_id', 'swap_range'}
        frames = set(before['frame'].astype(int)) if frame_counts else set()
        tracks = set(before['track_id'].dropna().round().astype(int)) if identity_edit or command.op == 'delete' else set()
        if resolved_collision:
            retained = before.loc[~before['_review_uid'].isin(command.params['remove_uids'])]
            removed = index.difference(retained.index)
            if (any(uid in self.uid_index for uid in before.loc[removed, '_review_uid'])
                    or not removed.intersection(df.index).empty
                    or not retained.index.isin(df.index).all()
                    or not df.loc[retained.index, '_review_uid'].equals(retained['_review_uid'])):
                return False
            tracks.update(self._tracks_from_index(retained.index))
            self.working_df = pd.concat([df.drop(index=retained.index), before]).sort_index()
            self.rebuild_indexes(keep_undo=True)
        elif command.op == 'delete':
            if (not df.index.is_monotonic_increasing or not df.index.intersection(index).empty
                    or any(uid in self.uid_index for uid in before['_review_uid'])):
                return False
            self.working_df = pd.concat([df, before]).sort_index()
            self.rebuild_indexes(keep_undo=True)
        else:
            if not index.isin(df.index).all() or not df.loc[index, '_review_uid'].equals(before['_review_uid']):
                return False
            if identity_edit:
                tracks.update(self._tracks_from_index(index))
            for column, values in before.items():
                if not df.loc[index, column].equals(values):
                    df.loc[index, column] = values
            extra = df.columns.difference(before.columns)
            if identity_only:
                extra = extra.intersection(REVIEW_COLUMNS)
            if len(extra):
                df.drop(columns=extra, inplace=True)
                super().invalidate_incremental_save()
            if identity_only:
                self._update_track_index(index, tracks)
            elif identity_edit:
                self.rebuild_indexes(keep_undo=True)
        self._record_dirty_index(index)
        self._recompute_partial(affected_frames=frames, affected_tracks=tracks)
        if move := command.params.get('_track_label_move'):
            old_id, new_id = move
            self._move_track_label(new_id, old_id)
        return True

    def commit_materialized_command(self, command: EditCommand) -> None:
        """Record a command whose result is already present in working_df.

        Continuous interactive edits use this to apply narrow updates while
        the user works, then add one replayable/undoable transaction without
        applying those updates a second time.
        """
        from media.video_timeline import capture_command_pictures
        capture_command_pictures(self, command)
        command.history_order = time.time_ns()
        self.commands.append(command)
        self.redo_commands = []
        self.dirty = bool(self.commands)
        self.last_incremental = True
        staged_position = command.op == "change_position" and all(
            child.get("op") == "update_box"
            for child in command.params.get("commands", [])
        )
        if not staged_position:
            self.invalidate_incremental_save()

    def stage_position_command(self, command: EditCommand) -> bool:
        """Apply one update_box without rebuilding derived columns.

        Continuous editing needs the source x/y/w/h values immediately for the
        next paint, but frame counts, track edges and derived geometry can be
        recomputed once when the batch is committed.
        """
        if command.op != "update_box":
            return False
        idx = self.affected_index(command)
        if idx.empty:
            return True
        box = command.params.get("box", {})
        changed = False
        for column in ("x", "y", "w", "h"):
            if column not in box:
                continue
            value = safe_float(box[column], math.nan)
            if not math.isfinite(value):
                continue
            self.working_df.loc[idx, column] = float(value)
            changed = True
        if command.params.get("pose_json"):
            from core.pose import apply_pose
            apply_pose(self.working_df,idx,command.params)
            changed=True
        if changed:
            idx=self._refresh_linear_neighbors(self.working_df,idx,command,mark_review=False)
            self.dirty = True
            self._record_dirty_index(idx)
        return True

    def stage_position_index(
        self,
        index: pd.Index,
        box: dict[str, Any],
        command: EditCommand | None = None,
    ) -> bool:
        """Apply a staged position update to an index resolved by the caller.

        The interactive editor already resolves the affected rows to prepare
        its status message. Reusing that index avoids a second range/track
        lookup for every Continuous edit.
        """
        idx = pd.Index(index).intersection(self.working_df.index)
        if idx.empty:
            return True
        changed = False
        for column in ("x", "y", "w", "h"):
            if column not in box:
                continue
            value = safe_float(box[column], math.nan)
            if not math.isfinite(value):
                continue
            self.working_df.loc[idx, column] = float(value)
            changed = True
        if command and command.params.get("pose_json"):
            from core.pose import apply_pose
            apply_pose(self.working_df,idx,command.params)
            changed=True
        if changed:
            idx=self._refresh_linear_neighbors(self.working_df,idx,command or EditCommand('update_box',{}),mark_review=False)
            self.dirty = True
            self._record_dirty_index(idx)
        return True

    def finalize_staged_position_commands(
        self,
        commands: Iterable[EditCommand],
    ) -> None:
        """Recompute all derived data touched by staged position edits once."""
        runner = getattr(self, '_edit_runner', None)
        if runner is not None:
            return runner('finalize_staged_position_commands', list(commands))
        affected_frames: set[int] = set()
        affected_tracks: set[int] = set()
        changed_idx = pd.Index([], dtype="int64")
        for command in commands:
            self.edit_checkpoint()
            if command.op != "update_box":
                continue
            idx = self.affected_index(command)
            if idx.empty:
                continue
            affected_frames.update(self._frames_from_index(idx))
            idx=self._refresh_linear_neighbors(self.working_df,idx,command)
            changed_idx = changed_idx.union(idx)
            affected_tracks.update(self._tracks_from_index(idx))
        if changed_idx.empty:
            return
        self._recompute_partial(
            affected_frames=affected_frames,
            affected_tracks=affected_tracks,
            changed_idx=changed_idx,
        )

    def move_history(self, count: int, *, redo: bool = False) -> list[EditCommand]:
        runner = getattr(self, '_edit_runner', None)
        if runner is not None:
            return runner('move_history', count, redo=redo)
        self.edit_checkpoint()
        source, target = (self.redo_commands, self.commands) if redo else (self.commands, self.redo_commands)
        moved = []
        rebuild = False
        try:
            for _ in range(min(count, len(source))):
                self.edit_checkpoint()
                command = source.pop()
                target.append(command)
                moved.append(command)
                if not rebuild:
                    try:
                        apply = self._apply_history_incremental if redo else self._restore_undo_patch
                        rebuild = not apply(command)
                    except (KeyError, TypeError, ValueError):
                        rebuild = True
            if rebuild:
                self.rebuild()
            elif moved:
                self.mark_metadata_dirty()
                self.last_incremental = True
        except Exception:
            self.edit_checkpoint()
            if moved:
                del target[-len(moved):]
                source.extend(reversed(moved))
                self.rebuild()
            raise
        return moved

    def undo(self) -> EditCommand | None:
        return next(iter(self.move_history(1)), None)

    def redo(self) -> EditCommand | None:
        return next(iter(self.move_history(1, redo=True)), None)

    def _apply_merge_batch_incremental(self, command: EditCommand) -> bool:
        """Resolve a UI Merge batch with one deletion/rename and one index rebuild."""
        data = list(command.params.get('commands',[]) or [])
        phases = {'delete':0,'merge':1,'interpolate':2}
        if not data or any(not isinstance(child,dict) or child.get('op') not in phases for child in data):return False
        if [phases[child['op']] for child in data] != sorted(phases[child['op']] for child in data):return False
        children = [EditCommand(child['op'],dict(child.get('params',{})),
                    created_at=child.get('created_at',command.created_at),note=child.get('note','')) for child in data]
        merges = [child for child in children if child.op=='merge']
        interpolations = [child for child in children if child.op=='interpolate']
        if not merges or len(interpolations)>1:return False
        target = safe_int(merges[0].params.get('target_id'),None)
        ranges = merges[0].params.get('ranges')
        sources = {safe_int(child.params.get('source_id'),None) for child in merges}
        if target is None or None in sources or target in sources:return False
        if any(child.params.get('target_id')!=target
               or child.params.get('interpolate_between') or child.params.get('interpolate_anchors')
               or child.created_at!=command.created_at or child.note!=merges[0].note for child in merges):return False
        if interpolations and safe_int(interpolations[0].params.get('track_id'),None)!=target:return False
        dropped = [self.affected_index(child).to_numpy() for child in children if child.op=='delete']
        drop_idx = pd.Index(np.concatenate(dropped)).unique() if dropped else pd.Index([],dtype='int64')
        common_ranges=all(child.params.get('ranges')==ranges for child in merges)
        if not common_ranges and any(child.params.get('ranges') is None for child in merges):return False
        if common_ranges:
            source_idx = self.affected_index(EditCommand('set_id',dict(track_ids=sorted(sources),ranges=ranges)))
        else:
            indices=[self.affected_index(EditCommand('set_id',dict(track_id=child.params['source_id'],ranges=child.params.get('ranges')))).to_numpy() for child in merges]
            source_idx=pd.Index(np.concatenate(indices)).unique()
            ranges=[interval for child in merges for interval in child.params.get('ranges',[])]
        source_idx = source_idx.difference(drop_idx)
        target_idx = self.affected_index(EditCommand('set_id',dict(track_id=target,ranges=ranges))).difference(drop_idx)
        involved = source_idx.union(target_idx)
        # Leave legacy automatic collision/interpolation policies on their original path.
        rows = self.working_df.loc[involved,['frame','track_id']]
        if rows.groupby('frame')['track_id'].nunique().gt(1).any():return False
        affected = involved.union(drop_idx)
        frames = self._frames_from_index(affected)
        tracks = self._tracks_from_index(affected) | sources | {target}
        if not drop_idx.empty:
            self._record_deleted_uids(self._uids_at(drop_idx))
            self.working_df = self.working_df.drop(index=drop_idx).copy()
        if not source_idx.empty:
            self.working_df.loc[source_idx,'track_id'] = target
            self._mark_index(source_idx,command.created_at,'merge',merges[0].note)
            if '_bind_derived' in self.working_df and '_bind_modified' in self.working_df:
                derived = self.working_df.loc[source_idx,'_bind_derived'].fillna(False).astype(bool)
                self.working_df.loc[source_idx[derived.to_numpy()],'_bind_modified'] = True
        self.rebuild_indexes()
        self._recompute_partial(affected_frames=frames,affected_tracks=tracks,changed_idx=source_idx)
        if interpolations:self.apply_incremental(interpolations[0])
        return True

    def apply_incremental(self, command: EditCommand) -> bool:
        self.edit_checkpoint()
        metadata_ops = {
            "set_window", "set_capture", "set_hive", "set_scale", "set_scale_calibration",
            "set_info_points", "set_info_events", "set_track_label",
        }
        if (
            self.working_df.empty
            and command.op not in {"add", "binding_delta", "tracking_session"}
            and command.op not in metadata_ops
        ):
            return False
        op = command.op
        params = command.params
        if op in _UNDO_METADATA_FIELDS and getattr(self, '_capture_undo_for', None) is command:
            self._remember_undo_patch(command, {name: copy.deepcopy(getattr(self, name))
                                               for name in _UNDO_METADATA_FIELDS[op]})
        if op == 'tracking_session':
            if self._update_tracking_rows(command):
                return True
            return self._apply_tracking_structure(command)
        if op == 'batch_edit':return self._apply_merge_batch_incremental(command)
        if op == "binding_delta":
            remove_uids = {
                str(value)
                for value in params.get("remove_uids", [])
                if str(value).strip()
            }
            removed = self.working_df.iloc[0:0].copy()
            if remove_uids and "_review_uid" in self.working_df.columns:
                remove_mask = self.working_df["_review_uid"].astype(str).isin(
                    remove_uids
                )
                removed = self.working_df.loc[remove_mask].copy()
                self._record_deleted_uids(removed["_review_uid"].astype(str))
                self.working_df = self.working_df.loc[~remove_mask].copy()

            add_rows = list(params.get("add_rows", []) or [])
            added = pd.DataFrame(add_rows)
            if not added.empty:
                self.working_df = pd.concat(
                    [self.working_df, added],
                    ignore_index=True,
                    sort=False,
                )
            if "_review_uid" in self.working_df.columns:
                self.working_df = self.working_df.drop_duplicates(
                    subset=["_review_uid"],
                    keep="last",
                )
            self.working_df = self.working_df.reset_index(drop=True)
            ensure_review_columns_text(self.working_df)

            affected_frames: set[int] = set()
            affected_tracks: set[int] = set()
            for frame in (removed, added):
                if frame.empty:
                    continue
                affected_frames.update(
                    int(value)
                    for value in pd.to_numeric(
                        frame.get("frame", pd.Series(dtype=float)),
                        errors="coerce",
                    ).dropna().round().astype(int).tolist()
                )
                affected_tracks.update(
                    int(value)
                    for value in pd.to_numeric(
                        frame.get("track_id", pd.Series(dtype=float)),
                        errors="coerce",
                    ).dropna().round().astype(int).tolist()
                )

            self.rebuild_indexes()
            added_uids = {
                str(value)
                for value in added.get(
                    "_review_uid",
                    pd.Series(dtype=str),
                ).dropna().astype(str).tolist()
                if str(value)
            }
            changed_idx = pd.Index(
                [
                    self.uid_index[uid]
                    for uid in added_uids
                    if uid in self.uid_index
                ]
            )
            self._recompute_partial(
                affected_frames=affected_frames,
                affected_tracks=affected_tracks,
                changed_idx=changed_idx,
            )
            return True
        if op == "set_window":
            self.mark_metadata_dirty()
            if "start_frame" in params:
                self.working_analysis_start_frame = safe_int(params["start_frame"], None)
            if "end_frame" in params:
                self.working_analysis_end_frame = safe_int(params["end_frame"], None)
            if self.working_analysis_end_frame is not None and self.working_analysis_end_frame <= 0:
                self.working_analysis_end_frame = None
            return True
        if op == "set_capture":
            self.mark_metadata_dirty()
            self.working_capture_frame = safe_int(params.get("capture_frame"), None)
            return True
        if op == "set_hive":
            self.mark_metadata_dirty()
            self._apply_command(self.working_df.iloc[:0], command, in_place=True)
            return True
        if op in {"set_scale", "set_scale_calibration"}:
            if getattr(self, '_capture_undo_for', None) is command:
                self._remember_undo_patch(command, dict(scale_px_per_cm=self.scale_px_per_cm,
                    scale_calibration=copy_scale_calibration(self.scale_calibration)))
            self.mark_metadata_dirty()
            self._apply_command(self.working_df.iloc[:0], command, in_place=True)
            self._recompute_geometry(self.working_df.index)
            return True
        if op in {"set_info_points", "set_info_events", "set_track_label"}:
            self.mark_metadata_dirty()
            self._apply_command(self.working_df.iloc[:0], command, in_place=True)
            return True
        if op == "add":
            return self._apply_add_incremental(command)
        if op == "interpolate":
            track_id = safe_int(params.get("track_id"), None)
            anchors = list(params.get("anchors") or [])
            anchor_frames = [safe_int(anchor.get("frame"), None) for anchor in anchors]
            anchor_frames = [int(frame) for frame in anchor_frames if frame is not None]
            if track_id is None or len(anchor_frames) < 2:
                return True
            first_frame = min(anchor_frames)
            last_frame = max(anchor_frames)
            ranges = [(int(a), int(b)) for a, b in params.get("gap_ranges", [])] or [(first_frame, last_frame)]
            affected_frames = {frame for a, b in ranges
                               for frame in range(max(first_frame, min(a, b)), min(last_frame, max(a, b)) + 1)}
            before_idx = self._index_for_track(track_id).intersection(
                self._index_for_frames(affected_frames)
            )
            previous_uids = self._uids_at(before_idx)
            previous = self.working_df
            self.working_df = self._apply_interpolate(previous, command).reset_index(drop=True)
            self._index_after_append(command, previous, appended_only=before_idx.empty)
            changed_idx = self._index_for_track(track_id).intersection(
                self._index_for_frames(affected_frames)
            )
            current_uids = self._uids_at(changed_idx)
            self._record_deleted_uids(previous_uids - current_uids)
            self._recompute_partial(
                affected_frames=affected_frames,
                affected_tracks={int(track_id)},
                changed_idx=changed_idx,
            )
            return True

        idx = self.affected_index(command)
        affected_frames = self._frames_from_index(idx)
        affected_tracks = self._tracks_from_index(idx)
        changed_idx = pd.Index(idx)
        drop_idx = pd.Index([], dtype='int64')
        if op == 'set_id' and params.get('remove_uids') and not idx.empty:
            drop_idx = pd.Index([self.uid_index[uid] for uid in params['remove_uids'] if uid in self.uid_index])
        if op in {'split', 'set_id'} and not params.get('remove_uids'):
            self._remember_undo_rows(command, idx, columns=('_review_uid', 'track_id', *REVIEW_COLUMNS))
        elif op in {'delete', 'class', 'set_id'}:
            self._remember_undo_rows(command, idx.union(drop_idx))

        if op == "delete":
            if idx.empty:
                return True
            self._record_deleted_uids(self._uids_at(idx))
            self.working_df = self.working_df.drop(index=idx).copy()
            self.rebuild_indexes(keep_undo=True)
            self._recompute_partial(affected_frames=affected_frames, affected_tracks=affected_tracks)
            return True
        if op == "class":
            if not idx.empty:
                self.working_df.loc[idx, "class"] = str(params.get("class", "")).strip().lower()
                self._mark_index(idx, command.created_at, "class", command.note)
                self._recompute_partial(affected_frames=affected_frames, changed_idx=changed_idx)
            return True
        if op == "update_box":
            if not idx.empty:
                if params.get('pose_json') and not {'pose_json','pose_review'} <= set(self.working_df.columns):
                    return False
                pieces = self._geometry_undo_pieces(command, idx)
                box = params.get("box", {})
                for col in ["x", "y", "w", "h"]:
                    if col in box:
                        value = safe_float(box[col], math.nan)
                        if math.isfinite(value):
                            self.working_df.loc[idx, col] = float(value)
                from core.pose import apply_pose
                apply_pose(self.working_df, idx, params)
                self._mark_index(idx, command.created_at, "update_box", command.note)
                changed_idx=self._refresh_linear_neighbors(self.working_df,idx,command,pieces=pieces)
                self._recompute_partial(affected_frames=affected_frames, affected_tracks=affected_tracks, changed_idx=changed_idx)
            return True
        if op == "merge":
            target_id = safe_int(params.get("target_id"), None)
            if target_id is not None and not idx.empty:
                source_id = safe_int(params.get("source_id"), None)
                target_idx = self._index_for_track(target_id).intersection(
                    self._index_for_ranges(params.get("ranges") or [(self.min_frame, self.max_frame)])
                )
                affected_frames.update(self._frames_from_index(target_idx))
                if source_id is not None:
                    affected_tracks.add(int(source_id))
                affected_tracks.add(int(target_id))
                previous_idx = self._index_for_track(target_id).union(
                    self._index_for_track(source_id)
                )
                previous_uids = self._uids_at(previous_idx)
                interpolate_anchors = list(params.get("interpolate_anchors") or [])
                anchor_frames = [
                    safe_int(anchor.get("frame"), None)
                    for anchor in interpolate_anchors
                    if isinstance(anchor, dict)
                ]
                anchor_frames = [int(frame) for frame in anchor_frames if frame is not None]
                if len(anchor_frames) >= 2:
                    affected_frames.update(range(min(anchor_frames), max(anchor_frames) + 1))
                self.working_df = self._apply_merge(self.working_df, command)
                self.rebuild_indexes()
                current_idx = self._index_for_track(target_id).union(
                    self._index_for_track(source_id)
                )
                current_uids = self._uids_at(current_idx)
                self._record_deleted_uids(previous_uids - current_uids)
                self._record_dirty_index(current_idx)
                changed_idx = self._index_for_track(target_id).intersection(
                    self._index_for_ranges(params.get("ranges") or [(self.min_frame, self.max_frame)])
                )
                self._recompute_partial(
                    affected_frames=affected_frames,
                    affected_tracks=affected_tracks,
                    changed_idx=changed_idx,
                )
            return True
        if op in {"split", "set_id"}:
            new_id = safe_int(params.get("new_id"), None)
            if new_id is not None and not idx.empty:
                if (op == 'set_id' and not params.get('_split_action') and len(affected_tracks) == 1
                        and new_id not in self.working_track_labels and self._index_for_track(new_id).empty):
                    old_id = next(iter(affected_tracks))
                    if old_id in self.working_track_labels and self._index_for_track(old_id).difference(idx).empty:
                        params['_track_label_move'] = (old_id, new_id)
                        self._move_track_label(old_id, new_id)
                affected_tracks.add(int(new_id))
                if not drop_idx.empty:
                    affected_tracks.update(self._tracks_from_index(drop_idx))
                    affected_frames.update(self._frames_from_index(drop_idx))
                    self._record_deleted_uids(self._uids_at(drop_idx))
                    self.working_df = self.working_df.drop(index=drop_idx)
                    idx = idx.difference(drop_idx)
                self.working_df.loc[idx, "track_id"] = int(new_id)
                self._mark_index(idx, command.created_at, op, command.note)
                if drop_idx.empty:
                    self._update_track_index(idx, affected_tracks)
                else:
                    self.rebuild_indexes(keep_undo=True)
                self._recompute_partial(
                    affected_frames=affected_frames if not drop_idx.empty else None,
                    affected_tracks=affected_tracks,
                )
            return True
        if op == "swap_range":
            id_a = safe_int(params.get("id_a"), None)
            id_b = safe_int(params.get("id_b"), None)
            if id_a is not None and id_b is not None and id_a != id_b and not idx.empty:
                tracks = pd.to_numeric(self.working_df.loc[idx, "track_id"], errors="coerce").round().astype("Int64")
                idx_a = pd.Index(tracks.index[tracks.eq(id_a).fillna(False)])
                idx_b = pd.Index(tracks.index[tracks.eq(id_b).fillna(False)])
                self.working_df.loc[idx_a, "track_id"] = int(id_b)
                self.working_df.loc[idx_b, "track_id"] = int(id_a)
                affected_tracks.update({int(id_a), int(id_b)})
                self._mark_index(idx, command.created_at, "swap_range", command.note)
                self.rebuild_indexes()
                self._recompute_partial(affected_frames=affected_frames, affected_tracks=affected_tracks, changed_idx=changed_idx)
            return True
        return False

    def _update_tracking_rows(self, command: EditCommand) -> bool:
        params = command.params
        if params.get('_picture_rebase') or params.get('added_rows'):
            return False
        modified = params.get('modified_rows', [])
        removed = params.get('removed_rows', [])
        if not modified or len(modified) != len(removed):
            return False
        uids = [str(row['_review_uid']) for row in modified]
        if len(set(uids)) != len(uids) or set(uids) != {str(row['_review_uid']) for row in removed}:
            return False
        if any(uid not in self.uid_index for uid in uids):
            return False
        idx = pd.Index([self.uid_index[uid] for uid in uids])
        df = self.working_df
        rows = pd.DataFrame(modified, index=idx)
        identity = ['frame', 'track_id', 'class']
        current = df.loc[idx]
        if (not np.array_equal(current[identity].to_numpy(), rows[identity].to_numpy())
                or not bool_keep_mask(current).equals(bool_keep_mask(rows))
                or not current.columns.isin(rows.columns).all()):
            return False
        pieces = self._geometry_undo_pieces(command, idx)
        for column, values in rows.items():
            if column not in df:
                df[column] = values.reindex(df.index)
            elif not current[column].equals(values):
                dtype = df[column].dtype
                # A small tracking patch can contain only nulls in a text column.
                # Preserve the original string dtype instead of promoting the whole column.
                if isinstance(dtype, pd.StringDtype) and values.isna().all():
                    values = values.astype(dtype)
                elif pd.api.types.is_integer_dtype(dtype) and pd.api.types.is_float_dtype(values.dtype):
                    df[column] = df[column].astype(float)
                elif dtype != values.dtype and not pd.api.types.is_object_dtype(dtype):
                    df[column] = df[column].astype(object)
                df.loc[idx, column] = values
        changed = self._refresh_linear_neighbors(df, idx, command, pieces=pieces)
        self._recompute_geometry(changed)
        return True

    def _apply_tracking_structure(self, command: EditCommand) -> bool:
        params = command.params
        if params.get('_picture_rebase') or self.working_df.empty:
            return False
        added = params.get('added_rows', [])
        modified = params.get('modified_rows', [])
        removed = params.get('removed_rows', [])
        affected = [*added, *modified, *removed]
        frames = {int(row['frame']) for row in affected}
        tracks = {int(row['track_id']) for row in affected}
        before = {str(row['_review_uid']) for row in removed}
        self.working_df = self._apply_command(self.working_df, command, in_place=True)
        self.rebuild_indexes()
        self._record_deleted_uids(before - self.uid_index.keys())
        # The position update can also move neighboring interpolated boxes.
        # Mark only the affected tracks rather than rewriting the project.
        changed_sets = [self._index_for_track(track) for track in tracks] if modified else [
            pd.Index([self.uid_index[str(row['_review_uid'])] for row in added])
        ]
        changed = pd.Index(np.concatenate([indices.to_numpy() for indices in changed_sets]))
        self._recompute_partial(affected_frames=frames, affected_tracks=tracks, changed_idx=changed)
        return True

    def _apply_add_incremental(self, command: EditCommand) -> bool:
        params = command.params
        ranges = params.get("ranges") or [(self.min_frame, self.min_frame)]
        track_id = safe_int(params.get("track_id"), None)
        if track_id is None:
            track_id = self.next_available_track_id()
        affected_tracks = {int(track_id)}
        previous = self.working_df
        self.working_df = self._apply_add(previous, command)
        self._index_after_append(command, previous)
        affected_frames = self._frames_from_ranges(ranges)
        changed_idx = self._index_for_track(track_id).intersection(self._index_for_frames(affected_frames))
        self._recompute_partial(affected_frames=affected_frames, affected_tracks=affected_tracks, changed_idx=changed_idx)
        return True

    def _recompute_partial(
        self,
        *,
        affected_frames: set[int] | None = None,
        affected_tracks: set[int] | None = None,
        changed_idx: pd.Index | None = None,
    ) -> None:
        df = self.working_df
        if df.empty:
            return
        affected_frames = set(affected_frames or set())
        affected_tracks = {int(t) for t in (affected_tracks or set()) if safe_int(t, None) is not None}
        changed_idx = pd.Index(changed_idx if changed_idx is not None else [])
        if not changed_idx.empty:
            present = changed_idx.intersection(df.index)
            if not present.empty:
                self._recompute_geometry(present)
        if affected_frames:
            self._recompute_frame_counts(affected_frames)
        for track_id in affected_tracks:
            self._recompute_track_edges(int(track_id))

    def _recompute_geometry(self, idx: pd.Index) -> None:
        self.edit_checkpoint()
        df = self.working_df
        self._record_dirty_index(idx)
        for column in ("x1", "y1", "x2", "y2", "area", "x_cm", "y_cm"):
            if column in df.columns and not pd.api.types.is_float_dtype(df[column].dtype):
                df[column] = pd.to_numeric(df[column], errors="coerce").astype(float)
        x = pd.to_numeric(df.loc[idx, "x"], errors="coerce") if "x" in df.columns else pd.Series(np.nan, index=idx)
        y = pd.to_numeric(df.loc[idx, "y"], errors="coerce") if "y" in df.columns else pd.Series(np.nan, index=idx)
        w = pd.to_numeric(df.loc[idx, "w"], errors="coerce") if "w" in df.columns else pd.Series(np.nan, index=idx)
        h = pd.to_numeric(df.loc[idx, "h"], errors="coerce") if "h" in df.columns else pd.Series(np.nan, index=idx)
        if "x1" in df.columns:
            df.loc[idx, "x1"] = x - w / 2.0
        if "y1" in df.columns:
            df.loc[idx, "y1"] = y - h / 2.0
        if "x2" in df.columns:
            df.loc[idx, "x2"] = x + w / 2.0
        if "y2" in df.columns:
            df.loc[idx, "y2"] = y + h / 2.0
        if "area" in df.columns:
            df.loc[idx, "area"] = w * h
        if "x_cm" in df.columns or "y_cm" in df.columns:
            # These historical columns are derived in source pixels. Registered
            # coordinates are generated by the versioned export/reader contract.
            metric = np.full((len(idx), 2), np.nan)
            if self.scale_px_per_cm > 0:
                xy = np.column_stack([x.to_numpy(dtype=float), y.to_numpy(dtype=float)])
                metric = pixels_to_metric(self.scale_calibration or self.scale_px_per_cm, xy)
            if "x_cm" in df.columns:
                df.loc[idx, "x_cm"] = metric[:, 0]
            if "y_cm" in df.columns:
                df.loc[idx, "y_cm"] = metric[:, 1]

    def _recompute_frame_counts(self, frames: set[int]) -> None:
        self.edit_checkpoint()
        df = self.working_df
        count_columns = ('bee_count', 'hornet_count')
        if not any(column in df for column in count_columns):
            return
        idx = self._index_for_frames(frames)
        if idx.empty:
            return
        columns = ['frame', 'class']
        if 'analysis_keep' in df:
            columns.append('analysis_keep')
        rows = df.loc[idx, columns]
        kept = rows.loc[bool_keep_mask(rows)]
        classes = kept['class'].astype(str).str.lower()
        changed = pd.Series(False, index=idx)
        for name, column in zip(('bee', 'hornet'), count_columns):
            if column not in df:
                continue
            counts = kept.loc[classes.eq(name), 'frame'].value_counts(sort=False)
            values = rows['frame'].map(counts).fillna(0).astype(int)
            differs = pd.to_numeric(df.loc[idx, column], errors='coerce').ne(values)
            df.loc[idx[differs], column] = values.loc[differs]
            changed |= differs
        self._record_dirty_index(changed.index[changed])

    def _recompute_track_edges(self, track_id: int) -> None:
        self.edit_checkpoint()
        df = self.working_df
        idx = self.track_index.get(int(track_id), pd.Index([], dtype="int64"))
        if idx.empty:
            return
        columns = [column for column in ("is_first_frame", "is_last_frame") if column in df]
        before = df.loc[idx, columns].copy()
        if "is_first_frame" in df.columns:
            df.loc[idx, "is_first_frame"] = 0
        if "is_last_frame" in df.columns:
            df.loc[idx, "is_last_frame"] = 0
        rows = df.loc[idx]
        keep = bool_keep_mask(rows)
        kept = rows.loc[keep]
        if kept.empty:
            self._record_dirty_index(before.index[before.ne(df.loc[idx, columns]).any(axis=1)])
            return
        frames = pd.to_numeric(kept["frame"], errors="coerce").dropna().round().astype(int)
        if frames.empty:
            self._record_dirty_index(before.index[before.ne(df.loc[idx, columns]).any(axis=1)])
            return
        first = int(frames.min())
        last = int(frames.max())
        kept_idx = kept.index
        kept_frames = pd.to_numeric(df.loc[kept_idx, "frame"], errors="coerce").round().astype("Int64")
        if "is_first_frame" in df.columns:
            df.loc[kept_idx[kept_frames.eq(first).fillna(False)], "is_first_frame"] = 1
        if "is_last_frame" in df.columns:
            df.loc[kept_idx[kept_frames.eq(last).fillna(False)], "is_last_frame"] = 1
        self._record_dirty_index(before.index[before.ne(df.loc[idx, columns]).any(axis=1)])

    def frame_rows(self, frame_id: int, *, drawable_only: bool = False) -> pd.DataFrame:
        idx = self.frame_index.get(int(frame_id), pd.Index([], dtype="int64"))
        if idx.empty:
            return pd.DataFrame()
        rows = self.working_df.loc[idx].copy()
        if drawable_only:
            rows = rows[bool_keep_mask(rows)].copy()
        sort_cols = [col for col in ["track_id", "class", "x", "y"] if col in rows.columns]
        return rows.sort_values(sort_cols, na_position="last") if sort_cols else rows

    def track_frames(self, track_id: Any, *, kept_only: bool = True) -> list[int]:
        tid = safe_int(track_id, None)
        key = ("frames", tid, kept_only)
        cache = self._navigation_query_cache()
        frames = cache.get(key)
        if frames is None:
            idx = self._index_for_track(tid)
            if idx.empty or "frame" not in self.working_df:
                frames = ()
            else:
                columns = ["frame"] + (["analysis_keep"] if kept_only and "analysis_keep" in self.working_df else [])
                rows = self.working_df.loc[idx, columns]
                if kept_only:
                    rows = rows.loc[bool_keep_mask(rows)]
                values = pd.to_numeric(rows["frame"], errors="coerce").dropna().round().astype(int)
                frames = tuple(sorted(set(int(v) for v in values.tolist())))
            self._store_navigation_query(key, frames)
        else:
            cache.move_to_end(key)
        return list(frames)

    def track_rows(self, track_id: Any, *, kept_only: bool = False) -> pd.DataFrame:
        idx = self._index_for_track(track_id)
        if idx.empty:
            return pd.DataFrame()
        rows = self.working_df.loc[idx].copy()
        if kept_only:
            rows = rows[bool_keep_mask(rows)].copy()
        sort_cols = [col for col in ["frame", "x", "y"] if col in rows.columns]
        return rows.sort_values(sort_cols, na_position="last") if sort_cols else rows

    def row_by_uid(self, uid: str) -> pd.Series | None:
        idx = self.uid_index.get(str(uid))
        if idx is None or idx not in self.working_df.index:
            return None
        return self.working_df.loc[idx]

    def next_available_track_id(self) -> int:
        return int(self.max_numeric_track_id) + 1 if self.max_numeric_track_id > 0 else super().next_available_track_id()

    def track_summary(self, track_id: Any) -> dict[str, Any]:
        tid = safe_int(track_id, None)
        analysis = tuple(self.analysis_ranges())
        key = ("summary", tid, analysis)
        cache = self._navigation_query_cache()
        summary = cache.get(key)
        if summary is not None:
            cache.move_to_end(key)
            return dict(summary, ranges=list(summary["ranges"]))
        frames = self.track_frames(track_id)
        idx = self._index_for_track(tid)
        classes = sorted(set(self.working_df.loc[idx, "class"].dropna().astype(str).tolist())) if not idx.empty and "class" in self.working_df else []
        ranges = contiguous_ranges(frames)
        crosses_window = bool(analysis and any(
            not any(start <= first <= last <= end for start, end in analysis) for first, last in ranges))
        summary = {
            "track_id": tid,
            "display_id": display_track_id(tid),
            "frame_count": len(frames),
            "ranges": tuple(ranges),
            "ranges_text": ranges_to_text(ranges),
            "classes": ", ".join(classes),
            "has_gap": len(ranges) > 1,
            "crosses_analysis_window": crosses_window,
        }
        self._store_navigation_query(key, summary)
        return dict(summary, ranges=list(ranges))


class V5AnnotationSession(IndexedAnnotationSession):
    """v5 edit semantics.

    `swap_range` swaps only identity fields (`track_id` and `class`) for the
    two IDs in the selected frame range. Other row-level data such as
    confidence, x/y/w/h, source, and audit fields remain attached to the row.
    """

    @staticmethod
    def _dominant_class(values: pd.Series) -> str | None:
        cleaned = values.dropna().astype(str).str.strip().str.lower()
        cleaned = cleaned[cleaned.ne("")]
        if cleaned.empty:
            return None
        return str(cleaned.mode().iloc[0])

    def _swap_range_ids_and_classes(self, df: pd.DataFrame, idx: pd.Index, command: EditCommand) -> pd.DataFrame:
        id_a = safe_int(command.params.get("id_a"), None)
        id_b = safe_int(command.params.get("id_b"), None)
        if id_a is None or id_b is None or id_a == id_b or idx.empty:
            return df
        out = df
        track_values = pd.to_numeric(out.loc[idx, "track_id"], errors="coerce")
        mask_a = pd.Series(False, index=out.index)
        mask_b = pd.Series(False, index=out.index)
        mask_a.loc[idx] = track_values.eq(id_a).to_numpy()
        mask_b.loc[idx] = track_values.eq(id_b).to_numpy()
        class_a = self._dominant_class(out.loc[mask_a, "class"]) if "class" in out.columns else None
        class_b = self._dominant_class(out.loc[mask_b, "class"]) if "class" in out.columns else None
        out.loc[mask_a, "track_id"] = int(id_b)
        out.loc[mask_b, "track_id"] = int(id_a)
        if "class" in out.columns:
            if class_b is not None:
                out.loc[mask_a, "class"] = class_b
            if class_a is not None:
                out.loc[mask_b, "class"] = class_a
        return out

    def preview_command(self, command: EditCommand, translate=None) -> str:
        text = super().preview_command(command,translate=translate)
        if command.op == "swap_range":
            return text.replace("Swap IDs", "Swap IDs/classes")
        return text

    def apply_incremental(self, command: EditCommand) -> bool:
        self.edit_checkpoint()
        if command.op != "swap_range":
            return super().apply_incremental(command)
        idx = self.affected_index(command)
        affected_frames = self._frames_from_index(idx)
        affected_tracks = self._tracks_from_index(idx)
        id_a = safe_int(command.params.get("id_a"), None)
        id_b = safe_int(command.params.get("id_b"), None)
        if id_a is not None:
            affected_tracks.add(int(id_a))
        if id_b is not None:
            affected_tracks.add(int(id_b))
        if not idx.empty:
            self._remember_undo_rows(command, idx)
            self._swap_range_ids_and_classes(self.working_df, idx, command)
            self._mark_index(idx, command.created_at, "swap_range", command.note)
            self.rebuild_indexes(keep_undo=True)
            self._recompute_partial(affected_frames=affected_frames, affected_tracks=affected_tracks, changed_idx=idx)
        return True

    def _apply_command(self, df: pd.DataFrame, command: EditCommand, *, in_place: bool = False) -> pd.DataFrame:
        self.edit_checkpoint()
        if command.op != "swap_range":
            return super()._apply_command(df, command, in_place=in_place)
        out = df if in_place else df.copy()
        mask = self._affected_mask(out, command)
        if mask is None or not mask.any():
            return out
        idx = pd.Index(out.index[mask])
        out = self._swap_range_ids_and_classes(out, idx, command)
        self._mark_rows(out, mask, command.created_at, "swap_range", command.note)
        return out
