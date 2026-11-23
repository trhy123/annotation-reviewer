"""Prepare an undoable import without replacing an existing review session."""
from pathlib import Path
from uuid import uuid4

import pandas as pd

from core.reviewer_core import AnnotationSession, EditCommand


def tag_loaded_sources(session, path):
    """File controls refer to this open file, independently of saved provenance."""
    session._source_provenance_needs_upgrade = 'source_annotation_path' not in session.working_df
    for data in (session.base_df, session.working_df):
        sources = data.get("import_source_csv", pd.Series("", index=data.index, dtype=str)).fillna("").astype(str)
        origins = data.get("source_annotation_path", pd.Series("", index=data.index, dtype=str)).fillna("").astype(str)
        sources = sources.mask(sources.eq(""), origins)
        data["source_annotation_path"] = origins.mask(origins.eq(""), sources)
        data["import_source_csv"] = str(Path(path).resolve())


def source_mask(data, source):
    return data.get("import_source_csv", pd.Series("", index=data.index, dtype=str)).fillna("").astype(str).eq(source)


def source_entries(data):
    values = data.get("import_source_csv", pd.Series("", index=data.index, dtype=str)).fillna("").astype(str)
    return [(source, int(count)) for source, count in values.value_counts(sort=False).items()]


def remove_source_command(data, source):
    rows = data.loc[source_mask(data, source)]
    return EditCommand("binding_delta", {"remove_uids": rows["_review_uid"].astype(str).tolist(),
                                        "add_rows": [], "import_source_csv": source or "Unsaved annotations"},
                       note=f"Close source: {Path(source).name if source else 'Unsaved annotations'}")


def csv_append_command(path, existing, *, raw_source_id=None):
    incoming = AnnotationSession()
    incoming.load_annotation(path)
    incoming_raw_source = incoming.metadata.get("raw_source_id")
    existing_metadata = existing.attrs.get("annotation_metadata", {})
    current_raw_source = raw_source_id or existing_metadata.get("raw_source_id")
    if incoming_raw_source:
        if incoming_raw_source != current_raw_source:
            raise ValueError("This database uses a different raw detection source. "
                             "Open each database separately; appending would lose its raw provenance.")
    rows = incoming.working_df.copy()
    if rows.empty:
        raise ValueError("The selected file contains no annotations.")
    if current_raw_source and not incoming_raw_source and "raw_det_index" in rows:
        linked = pd.to_numeric(rows["raw_det_index"], errors="coerce").ge(0)
        if linked.any():
            rows["legacy_raw_det_index"] = rows["raw_det_index"]
            if "raw_frame" in rows:
                rows["legacy_raw_frame"] = rows["raw_frame"]
            rows.loc[linked, "raw_det_index"] = -1
            rows.loc[linked, "raw_frame"] = -1
    used = set(pd.to_numeric(existing.get("track_id", pd.Series(dtype=float)), errors="coerce").dropna().astype(int))
    ids = sorted(set(pd.to_numeric(rows["track_id"], errors="raise").astype(int)))
    next_id = max({0, *used, *ids}) + 1
    remap = {}
    for track_id in ids:
        if track_id in used:
            remap[track_id] = next_id
            next_id += 1
        else:
            remap[track_id] = track_id
    rows["import_source_csv"] = str(Path(path).resolve())
    rows["import_source_track_id"] = rows["track_id"]
    rows["track_id"] = rows["track_id"].astype(int).map(remap)
    prefix = uuid4().hex
    rows["_review_uid"] = [f"import:{prefix}:{i}" for i in range(len(rows))]
    return EditCommand("binding_delta", {"remove_uids": [], "add_rows": rows.to_dict("records"),
                                        "import_source_csv": str(Path(path).resolve())},
                       note=f"Append annotations: {Path(path).name}"), remap
