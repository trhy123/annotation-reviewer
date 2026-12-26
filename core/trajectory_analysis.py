"""Shared gap, exclusion and timing rules for box and keypoint trajectories."""
from __future__ import annotations
import numpy as np
import pandas as pd

from core.annotation_geometry import analysis_keep_mask


def track_keys(df):
    return [key for key in ("sample_id", "track_id") if key in df]


def _flag(series):
    return series.astype(str).str.strip().str.lower().isin(("true", "1", "1.0", "yes"))


def hard_break_mask(df):
    """Rows that cannot enter a trajectory or be filled by interpolation."""
    blocked = pd.Series(False, index=df.index)
    if "analysis_keep" in df:
        blocked |= ~analysis_keep_mask(df)
    if "analysis_duplicate_flag" in df:
        blocked |= _flag(df.analysis_duplicate_flag)
    if "metric_status" in df:
        accepted = df.metric_status.isin(("valid", "valid_1d", "valid_pixel"))
        if "point_valid" in df:
            accepted |= df.metric_status.eq("extrapolated") & df.point_valid.fillna(False).astype(bool)
        blocked |= ~accepted
    if "camera_frame_status" in df:
        blocked |= df.camera_frame_status.isin(("unregistered", "camera_unregistered",
                                                "missing_saved_camera_solution", "invalid_saved_camera_solution"))
    if "track_id" in df:
        blocked |= df.track_id.isna()
    return blocked


def link_breaks(df):
    """Return explicit boundary flags on the incoming link of each sorted row."""
    blocked = pd.Series(False, index=df.index)
    if "repair_no_link_before" in df:
        blocked |= _flag(df.repair_no_link_before)
    if "repair_no_link_after" in df:
        blocked |= _flag(df.repair_no_link_after).shift(fill_value=False)
    for column in ("repair_segment_id", "class"):
        if column in df:
            value = df[column].astype("string")
            if column == "repair_segment_id":
                value = value.fillna("")
            blocked |= value.ne(value.shift()).fillna(False)
    return blocked


def point_values(df, columns=("x", "y")):
    xy = df[list(columns)].to_numpy(float, na_value=np.nan)
    time = df.get("analysis_time_s", df.get("time_s", pd.Series(np.nan, index=df.index)))
    t = time.to_numpy(float, na_value=np.nan)
    valid = np.isfinite(xy).all(axis=1) & ~hard_break_mask(df).to_numpy()
    if "point_valid" in df:
        valid &= df["point_valid"].fillna(False).to_numpy(bool)
    if "frame" in df:
        frame = df["frame"].to_numpy(float, na_value=np.nan)
        valid &= np.isfinite(frame) & (frame == np.floor(frame))
        valid &= ~df["frame"].duplicated(keep=False).to_numpy()
    return xy, t, valid


def assign_segments(df, *, max_gap_s=0.1):
    """Start a new segment after a missing frame, invalid point or time discontinuity."""
    out = df.copy()
    out["segment_id"] = -1
    next_id = 0
    for _, g in out.groupby(track_keys(out), sort=False):
        g = g.sort_values("frame", kind="stable")
        _, t, valid = point_values(g)
        dt = np.diff(t)
        df_frame = np.diff(g["frame"].to_numpy(float, na_value=np.nan))
        separated = ~valid[:-1] | (df_frame != 1) | link_breaks(g).to_numpy()[1:]
        if g.attrs.get("time_available", np.isfinite(t).any()):
            separated |= ~np.isfinite(dt) | (dt <= 0) | (dt > max_gap_s + 1e-12)
        cut = np.r_[True, separated] & valid
        ids = np.cumsum(cut) - 1 + next_id
        out.loc[g.index[valid], "segment_id"] = ids[valid]
        next_id += int(cut.sum())
    return out


def segment_groups(df):
    return df[df.segment_id >= 0].groupby([*track_keys(df), "segment_id"], sort=False)


def calculate_kinematics(df, *, coordinate_columns=("x", "y")):
    """Store each usable interval's duration, distance and speed at its ending row."""
    out = df.copy() if "segment_id" in df else assign_segments(df)
    for column in ("step_dt_s", "step_distance", "speed", "acceleration"):
        out[column] = np.nan
    for _, g in segment_groups(out):
        g = g.sort_values("frame", kind="stable")
        xy, t, valid = point_values(g, coordinate_columns)
        dt = np.diff(t)
        spatial = valid[:-1] & valid[1:] & (np.diff(g["frame"].to_numpy(float)) == 1)
        timed = spatial & np.isfinite(dt) & (dt > 0)
        ds = np.linalg.norm(np.diff(xy, axis=0), axis=1)
        speed = np.divide(ds, dt, out=np.full_like(ds, np.nan), where=timed)
        out.loc[g.index[1:][spatial], "step_distance"] = ds[spatial]
        out.loc[g.index[1:][timed], ["step_dt_s", "speed"]] = np.column_stack((dt[timed], speed[timed]))
        acc_ok = timed[1:] & timed[:-1]
        out.loc[g.index[2:][acc_ok], "acceleration"] = np.diff(speed)[acc_ok] / (
            (dt[1:][acc_ok] + dt[:-1][acc_ok]) / 2)
    return out
