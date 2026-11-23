from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

from core.markers import FRAME_MARKERS, marker_input_kind, parse_marker_value, reference_key
from core.reviewer_core import safe_float, safe_int


DEFAULT_FPS = 25.0
DEFAULT_VIDEO_REFERENCE = '${capture_frame}'
TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "utf-16")
MANUAL_COARSE_MAX_FRAME_SHIFT = 12
MANUAL_FINE_MAX_FRAME_SHIFT = 12
MANUAL_MATCH_MIN_OVERLAP = 10
MANUAL_MATCH_SEARCH_SAMPLE_STRIDE = 5
MANUAL_MATCH_MAX_SAMPLE_POINTS = 800
MANUAL_INPUT_INTERP_MAX_GAP_FRAMES = 250
MANUAL_MATCH_CENTER_WEIGHT = 0.18
MANUAL_MATCH_INSIDE_BOX_BONUS = -0.25
MANUAL_MATCH_BOX_MARGIN_FACTOR = 0.35
MANUAL_MATCH_OFFSET_MIN_VECTOR_PX = 3.0
MANUAL_MATCH_OFFSET_MIN_IMPROVEMENT_PX = 4.0
MANUAL_HORNET_CROSS_CLASS_PENALTY = 0.12
MANUAL_BEE_CROSS_CLASS_PENALTY = 2.50


@dataclass
class ManualAlignment:
    frame_shift: int = 0
    dx_px: float = 0.0
    dy_px: float = 0.0
    corrected_median_px: float = math.nan
    matched_points: int = 0


@dataclass
class ManualTrackBundle:
    source_path: Path
    raw_df: pd.DataFrame
    tracks: list[pd.DataFrame]
    alignment: ManualAlignment
    match_df: pd.DataFrame
    summary_df: pd.DataFrame
    manual_points_by_frame: dict[int, list[dict[str, Any]]]


@dataclass
class ManualMergeResult:
    merged_df: pd.DataFrame
    match_df: pd.DataFrame
    summary_df: pd.DataFrame
    manual_points_by_frame: dict[int, list[dict[str, Any]]]
    alignment: ManualAlignment
    mode_label: str


def parse_bool_flag(value: object) -> bool:
    number=safe_float(value,math.nan)
    if math.isfinite(number):
        return bool(int(round(number)))
    text = str(value).strip().lower() if value is not None else ""
    return text in {"1", "true", "yes", "y", "reverse", "reversed"}


def read_text_lines_any_encoding(path: Path) -> list[str]:
    last_error: Exception | None = None
    for encoding in TEXT_ENCODINGS:
        try:
            return Path(path).read_text(encoding=encoding).splitlines()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
    raise RuntimeError(f"Failed to read {path} with supported encodings") from last_error


def count_separators(line: str) -> tuple[int, int]:
    return line.count(","), line.count("\t")


def normalize_track_name(name: str) -> str:
    text = str(name).strip().casefold()
    normalized = re.sub(r"[\W_]+", "", text, flags=re.UNICODE)
    return normalized if normalized else text


def xml_property_text(obj: ET.Element, name: str) -> str | None:
    for prop in obj.findall("./property"):
        if prop.get("name") == name:
            text = "".join(prop.itertext()).strip()
            return text if text else None
    return None


def parse_tracker_trk(trk_path: Path) -> dict[str, Any]:
    tree = ET.parse(trk_path)
    root = tree.getroot()
    out: dict[str, Any] = {
        "trk_path": str(trk_path),
        "width_px": safe_float(xml_property_text(root, "width")),
        "height_px": safe_float(xml_property_text(root, "height")),
        "center_x_px": safe_float(xml_property_text(root, "center_x")),
        "center_y_px": safe_float(xml_property_text(root, "center_y")),
        "video_framecount": math.nan,
        "video_native_framecount": math.nan,
        "frame_rate": math.nan,
        "clip_startframe": math.nan,
        "clip_stepcount": math.nan,
        "clip_stepsize": math.nan,
        "clip_lastframe": math.nan,
        "delta_t_ms": math.nan,
        "xorigin_px": math.nan,
        "yorigin_px": math.nan,
        "angle_deg": math.nan,
        "angle_rad": math.nan,
        "xscale_px_per_cm": math.nan,
        "yscale_px_per_cm": math.nan,
        "video_path": "",
        "point_tracks": {},
        "point_track_items": [],
    }
    video_clip_obj = root.find(".//object[@class='org.opensourcephysics.media.core.VideoClip']")
    if video_clip_obj is not None:
        out["video_framecount"] = safe_float(xml_property_text(video_clip_obj, "video_framecount"))
        out["clip_startframe"] = safe_float(xml_property_text(video_clip_obj, "startframe"))
        out["clip_stepcount"] = safe_float(xml_property_text(video_clip_obj, "stepcount"))
        out["clip_stepsize"] = safe_float(xml_property_text(video_clip_obj, "stepsize"))
    xuggle_obj = root.find(".//object[@class='org.opensourcephysics.media.xuggle.XuggleVideo']")
    if xuggle_obj is not None:
        out["video_path"] = str(xml_property_text(xuggle_obj, "path") or "")
        out["frame_rate"] = safe_float(xml_property_text(xuggle_obj, "frame_rate"))
        out["video_native_framecount"] = safe_float(xml_property_text(xuggle_obj, "frame_count"))
    stepper_obj = root.find(".//object[@class='org.opensourcephysics.media.core.StepperClipControl']")
    if stepper_obj is not None:
        out["delta_t_ms"] = safe_float(xml_property_text(stepper_obj, "delta_t"))
    coords_frame = root.find(".//object[@class='org.opensourcephysics.media.core.ImageCoordSystem$FrameData']")
    if coords_frame is not None:
        out["xorigin_px"] = safe_float(xml_property_text(coords_frame, "xorigin"))
        out["yorigin_px"] = safe_float(xml_property_text(coords_frame, "yorigin"))
        angle_deg = safe_float(xml_property_text(coords_frame, "angle"))
        out["angle_deg"] = angle_deg
        out["angle_rad"] = math.radians(angle_deg) if math.isfinite(angle_deg) else math.nan
        out["xscale_px_per_cm"] = safe_float(xml_property_text(coords_frame, "xscale"))
        out["yscale_px_per_cm"] = safe_float(xml_property_text(coords_frame, "yscale"))
    clip_startframe = safe_float(out.get("clip_startframe"))
    clip_stepcount = safe_float(out.get("clip_stepcount"))
    clip_stepsize = safe_float(out.get("clip_stepsize"))
    if math.isfinite(clip_startframe) and math.isfinite(clip_stepcount):
        if not math.isfinite(clip_stepsize) or clip_stepsize <= 0:
            clip_stepsize = 1.0
        out["clip_lastframe"] = float(clip_startframe + max(0.0, clip_stepcount - 1.0) * clip_stepsize)

    point_tracks: dict[str, pd.DataFrame] = {}
    point_track_items: list[dict[str, Any]] = []
    for point_mass in root.findall(".//object[@class='org.opensourcephysics.cabrillo.tracker.PointMass']"):
        track_name = str(xml_property_text(point_mass, "name") or "").strip()
        if not track_name:
            continue
        framedata_prop = next((prop for prop in point_mass.findall("./property") if prop.get("name") == "framedata"), None)
        if framedata_prop is None:
            continue
        rows: list[dict[str, Any]] = []
        for frame_prop in framedata_prop.findall("./property"):
            frame_name = str(frame_prop.get("name") or "").strip()
            if not re.fullmatch(r"\[\d+\]", frame_name):
                continue
            frame_abs = int(frame_name.strip("[]"))
            frame_obj = frame_prop.find("./object")
            if frame_obj is None:
                continue
            x_px = safe_float(xml_property_text(frame_obj, "x"))
            y_px = safe_float(xml_property_text(frame_obj, "y"))
            rows.append({"frame_reverse_abs": frame_abs, "x_px": x_px, "y_px": y_px})
        points_df = pd.DataFrame(rows).sort_values("frame_reverse_abs").reset_index(drop=True)
        normalized = normalize_track_name(track_name)
        point_tracks[normalized] = points_df
        point_track_items.append(
            {
                "track_index": len(point_track_items) + 1,
                "track_name": track_name,
                "normalized_track_name": normalized,
                "points_df": points_df,
            }
        )
    out["point_tracks"] = point_tracks
    out["point_track_items"] = point_track_items
    return out


def tracker_points_to_image_xy(points: pd.DataFrame, _trk_info: dict[str, Any] | None = None) -> tuple[pd.Series, pd.Series]:
    """Return raw image pixel coordinates from Tracker .trk point data."""
    xs = pd.to_numeric(points.get("x_px"), errors="coerce")
    ys = pd.to_numeric(points.get("y_px"), errors="coerce")
    return xs, ys


def tracker_world_xy_to_image_pixels(
    world_x: pd.Series,
    world_y: pd.Series,
    trk_info: dict[str, Any],
) -> tuple[pd.Series, pd.Series]:
    """Convert Tracker exported world coordinates back to image pixel coordinates."""
    wx = pd.to_numeric(world_x, errors="coerce")
    wy = pd.to_numeric(world_y, errors="coerce")
    angle = safe_float(trk_info.get("angle_rad"), math.nan)
    ox = safe_float(trk_info.get("xorigin_px"), math.nan)
    oy = safe_float(trk_info.get("yorigin_px"), math.nan)
    xscale = safe_float(trk_info.get("xscale_px_per_cm"), math.nan)
    yscale = safe_float(trk_info.get("yscale_px_per_cm"), math.nan)
    if not (
        math.isfinite(angle)
        and math.isfinite(ox)
        and math.isfinite(oy)
        and math.isfinite(xscale)
        and xscale > 0
        and math.isfinite(yscale)
        and yscale > 0
    ):
        return pd.Series(np.nan, index=wx.index), pd.Series(np.nan, index=wy.index)
    c = math.cos(float(angle))
    s = math.sin(float(angle))
    # Tracker export x/y are world coordinates. The project .trk stores point
    # positions in image pixels, so .trk-only imports must not use this transform.
    dx = c * wx.astype(float) * float(xscale) - s * wy.astype(float) * float(yscale)
    dy = -s * wx.astype(float) * float(xscale) - c * wy.astype(float) * float(yscale)
    return float(ox) + dx, float(oy) + dy


def tracker_path_suggests_reverse(manual_path: Path, trk_info: dict[str, Any] | None = None) -> bool:
    """Infer a reversed Tracker frame axis from filenames when no boutlist value exists."""
    candidates = [Path(manual_path).name, Path(manual_path).stem]
    if trk_info:
        video_path = str(trk_info.get("video_path", "") or "")
        if video_path:
            candidates.extend([Path(video_path).name, Path(video_path).stem])
    return any(re.search(r"(^|[_\-\s])reverse(d)?($|[_\-\s.])", str(text), flags=re.IGNORECASE) for text in candidates)


def track_role_guess(track_name: str) -> str:
    text = str(track_name or "").strip().lower()
    if "hornet" in text or "wasp" in text or re.search(r"(^|[^a-z])w([^a-z]|$)", text):
        return "hornet_manual"
    if "target" in text or "victim" in text:
        return "victim_bee_manual"
    return "bee_manual"


def base_col_name(col: object) -> str:
    return re.sub(r"\.\d+$", "", str(col).strip().lower())


def parse_tracker_export(filepath: Path) -> dict[str, Any]:
    lines = read_text_lines_any_encoding(filepath)
    if len(lines) < 2:
        raise ValueError(f"Tracker export is too short: {filepath}")
    comma_count = [count_separators(line)[0] for line in lines[:5]]
    tab_count = [count_separators(line)[1] for line in lines[:5]]
    if max(tab_count) > max(comma_count) and max(tab_count) > 5:
        sep = "\t"
    elif max(comma_count) > max(tab_count) and max(comma_count) > 5:
        sep = ","
    else:
        sep = None
    first_line = lines[0].strip()
    second_line = lines[1].strip() if len(lines) > 1 else ""
    is_multi_line = first_line.startswith("#multi:")
    is_id_line = any(keyword in first_line.lower() for keyword in ["bee", "hornet", "target"])
    is_header_line = first_line.lower().startswith("t") or "unnamed" in first_line.lower()
    is_id_line_2 = any(keyword in second_line.lower() for keyword in ["bee", "hornet", "target"]) if second_line else False
    if is_multi_line:
        header_row = 2
    elif is_id_line:
        header_row = 1
    elif is_header_line:
        header_row = 0
    else:
        header_row = 0
    if sep is None:
        try:
            df = pd.read_csv(StringIO("\n".join(lines)), sep=None, header=header_row, engine="python")
        except Exception:
            sep = "\t" if max(tab_count) >= max(comma_count) else ","
            df = pd.read_csv(StringIO("\n".join(lines)), sep=sep, header=header_row, engine="python")
        else:
            if len(df.columns) <= 1 and (max(tab_count) > 0 or max(comma_count) > 0):
                sep = "\t" if max(tab_count) >= max(comma_count) else ","
                df = pd.read_csv(StringIO("\n".join(lines)), sep=sep, header=header_row, engine="python")
            else:
                sep = "\t" if max(tab_count) >= max(comma_count) else ","
    else:
        df = pd.read_csv(filepath, sep=sep, header=header_row, engine="python")
    organism_id_row: list[str] | None = None
    if is_multi_line and len(lines) > 1:
        organism_id_row = [item.strip() for item in lines[1].split(sep)]
    elif is_id_line:
        organism_id_row = [item.strip() for item in lines[0].split(sep)]
    elif is_id_line_2:
        organism_id_row = [item.strip() for item in lines[1].split(sep)]
    return {"df": df, "separator": sep, "header_row": header_row, "organism_id_row": organism_id_row}


def detect_export_tracks(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    df = pd.DataFrame(parsed["df"])
    columns = df.columns.tolist()
    organism_id_row = parsed.get("organism_id_row")
    tracks: list[dict[str, Any]] = []
    for idx, col in enumerate(columns):
        if base_col_name(col) != "x":
            continue
        y_idx = None
        for j in range(idx + 1, min(idx + 4, len(columns))):
            if base_col_name(columns[j]) == "y":
                y_idx = j
                break
        if y_idx is None:
            continue
        next_x_idx = next((j for j in range(y_idx + 1, len(columns)) if base_col_name(columns[j]) == "x"), len(columns))
        step_col = None
        for j in range(y_idx + 1, next_x_idx):
            if base_col_name(columns[j]) == "step" and step_col is None:
                step_col = columns[j]
        track_name = ""
        if organism_id_row and idx < len(organism_id_row):
            track_name = str(organism_id_row[idx]).strip()
        if not track_name:
            track_name = f"track_{len(tracks) + 1:03d}"
        tracks.append(
            {
                "track_index": len(tracks) + 1,
                "track_name": track_name,
                "x_col": columns[idx],
                "y_col": columns[y_idx],
                "step_col": step_col,
            }
        )
    return tracks


def standardized_from_tracker_trk(path: Path, bout_id: str = "") -> tuple[pd.DataFrame, dict[str, Any]]:
    trk_info = parse_tracker_trk(path)
    frames: list[pd.DataFrame] = []
    tracker_width = safe_float(trk_info.get("width_px"))
    tracker_height = safe_float(trk_info.get("height_px"))
    for item in trk_info.get("point_track_items", []):
        points = pd.DataFrame(item.get("points_df", pd.DataFrame())).sort_values("frame_reverse_abs").reset_index(drop=True)
        if points.empty:
            continue
        fps = safe_float(trk_info.get("frame_rate"))
        clip_start = safe_float(trk_info.get("clip_startframe"))
        out = pd.DataFrame(index=points.index.copy())
        out["track_index"] = [int(item["track_index"])] * len(points)
        out["manual_track_name"] = [str(item["track_name"])] * len(points)
        out["manual_track_role"] = [track_role_guess(str(item["track_name"]))] * len(points)
        out["point_order"] = np.arange(1, len(points) + 1, dtype=int)
        out["step_export"] = pd.to_numeric(points["frame_reverse_abs"], errors="coerce")
        out["frame_reverse_abs"] = pd.to_numeric(points["frame_reverse_abs"], errors="coerce")
        image_x, image_y = tracker_points_to_image_xy(points, trk_info)
        out["x_px"] = image_x
        out["y_px"] = image_y
        out["tracker_width_px"] = tracker_width
        out["tracker_height_px"] = tracker_height
        out["tracker_origin_x_px"] = safe_float(trk_info.get("xorigin_px"))
        out["tracker_origin_y_px"] = safe_float(trk_info.get("yorigin_px"))
        out["tracker_angle_rad"] = safe_float(trk_info.get("angle_rad"))
        if math.isfinite(fps) and fps > 0:
            if math.isfinite(clip_start):
                out["time_s_export"] = (out["frame_reverse_abs"] - clip_start) / fps
            else:
                out["time_s_export"] = (out["point_order"] - 1) / fps
            first_frame = float(out["frame_reverse_abs"].dropna().iloc[0]) if out["frame_reverse_abs"].notna().any() else 0.0
            out["time_from_capture_s"] = -(out["frame_reverse_abs"] - first_frame) / fps
        frames.append(out)
    if not frames:
        raise ValueError(f"{path.name} contains no Tracker point-mass tracks")
    df = pd.concat(frames, ignore_index=True)
    if bout_id:
        df["bout_id"] = bout_id
    return df, trk_info


def standardized_from_tracker_export(path: Path, bout_id: str = "") -> tuple[pd.DataFrame, dict[str, Any]]:
    parsed = parse_tracker_export(path)
    tracks = detect_export_tracks(parsed)
    if not tracks:
        raise ValueError(f"{path.name} has no x/y trajectory columns")
    df = pd.DataFrame(parsed["df"])
    sibling_info = parse_tracker_trk(path.with_suffix(".trk")) if path.with_suffix(".trk").exists() else {}
    frames: list[pd.DataFrame] = []
    for track in tracks:
        x_series = pd.to_numeric(df[track["x_col"]], errors="coerce")
        y_series = pd.to_numeric(df[track["y_col"]], errors="coerce")
        valid = x_series.notna() & y_series.notna()
        if not valid.any():
            continue
        out = pd.DataFrame(index=range(int(valid.sum())))
        out["track_index"] = [int(track["track_index"])] * int(valid.sum())
        out["manual_track_name"] = [str(track["track_name"])] * int(valid.sum())
        out["manual_track_role"] = [track_role_guess(str(track["track_name"]))] * int(valid.sum())
        out["point_order"] = np.arange(1, int(valid.sum()) + 1, dtype=int)
        if track.get("step_col"):
            out["frame_reverse_abs"] = pd.to_numeric(df.loc[valid, track["step_col"]], errors="coerce").to_numpy()
        else:
            out["frame_reverse_abs"] = out["point_order"].to_numpy()
        point_xy = pd.DataFrame({"x_px": x_series[valid].to_numpy(dtype=float), "y_px": y_series[valid].to_numpy(dtype=float)})
        if sibling_info:
            image_x, image_y = tracker_world_xy_to_image_pixels(point_xy["x_px"], point_xy["y_px"], sibling_info)
            if image_x.notna().any() and image_y.notna().any():
                out["x_px"] = pd.to_numeric(image_x, errors="coerce").to_numpy(dtype=float)
                out["y_px"] = pd.to_numeric(image_y, errors="coerce").to_numpy(dtype=float)
            else:
                out["x_px"] = point_xy["x_px"].to_numpy(dtype=float)
                out["y_px"] = point_xy["y_px"].to_numpy(dtype=float)
        else:
            out["x_px"] = point_xy["x_px"].to_numpy(dtype=float)
            out["y_px"] = point_xy["y_px"].to_numpy(dtype=float)
        if sibling_info:
            out["tracker_width_px"] = safe_float(sibling_info.get("width_px"))
            out["tracker_height_px"] = safe_float(sibling_info.get("height_px"))
            out["tracker_origin_x_px"] = safe_float(sibling_info.get("xorigin_px"))
            out["tracker_origin_y_px"] = safe_float(sibling_info.get("yorigin_px"))
            out["tracker_angle_rad"] = safe_float(sibling_info.get("angle_rad"))
        frames.append(out)
    if not frames:
        raise ValueError(f"{path.name} has no valid x/y manual rows")
    out_df = pd.concat(frames, ignore_index=True)
    if bout_id:
        out_df["bout_id"] = bout_id
    return out_df, sibling_info


def first_finite_value(values: Iterable[Any]) -> float:
    for value in values:
        out = safe_float(value)
        if math.isfinite(out):
            return float(out)
    return math.nan


def numeric_series(values: Any) -> pd.Series:
    if values is None:
        return pd.Series(dtype=float)
    if isinstance(values, pd.DataFrame):
        if values.empty or len(values.columns) == 0:
            return pd.Series(dtype=float)
        values = values.iloc[:, 0]
    if isinstance(values, pd.Series):
        return pd.to_numeric(values, errors="coerce")
    if isinstance(values, np.ndarray):
        return pd.to_numeric(pd.Series(values.ravel()), errors="coerce")
    if isinstance(values, (list, tuple, set)):
        return pd.to_numeric(pd.Series(list(values)), errors="coerce")
    return pd.to_numeric(pd.Series([values]), errors="coerce")


def apply_tracker_coordinate_scale(raw_manual: pd.DataFrame, metadata: dict[str, Any] | pd.Series) -> pd.DataFrame:
    """Match convert_tracker_manual_tracks' resolution-restoration behavior for raw Tracker data."""
    if raw_manual.empty or not {"tracker_width_px", "tracker_height_px"}.issubset(raw_manual.columns):
        return raw_manual
    meta = metadata if isinstance(metadata, pd.Series) else pd.Series(dict(metadata or {}))
    tracker_width = first_finite_value(numeric_series(raw_manual.get("tracker_width_px")).dropna().tolist())
    tracker_height = first_finite_value(numeric_series(raw_manual.get("tracker_height_px")).dropna().tolist())
    target_width = first_finite_value(
        [
            meta.get("target_width"),
            meta.get("resolution_width"),
            meta.get("video_width"),
            meta.get("analysis_resolution_width"),
            meta.get("width_px"),
        ]
    )
    target_height = first_finite_value(
        [
            meta.get("target_height"),
            meta.get("resolution_height"),
            meta.get("video_height"),
            meta.get("analysis_resolution_height"),
            meta.get("height_px"),
        ]
    )
    if not (math.isfinite(tracker_width) and tracker_width > 0 and math.isfinite(target_width) and target_width > 0):
        return raw_manual
    if not (math.isfinite(tracker_height) and tracker_height > 0 and math.isfinite(target_height) and target_height > 0):
        return raw_manual
    scale_x = float(target_width) / float(tracker_width)
    scale_y = float(target_height) / float(tracker_height)
    if math.isclose(scale_x, 1.0, rel_tol=1e-9, abs_tol=1e-9) and math.isclose(scale_y, 1.0, rel_tol=1e-9, abs_tol=1e-9):
        return raw_manual
    out = raw_manual.copy()
    out["x_px"] = pd.to_numeric(out["x_px"], errors="coerce") * scale_x
    out["y_px"] = pd.to_numeric(out["y_px"], errors="coerce") * scale_y
    out["coord_scale_x_to_analysis"] = scale_x
    out["coord_scale_y_to_analysis"] = scale_y
    return out


def infer_manual_track_metadata(manual_path: Path, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    manual_path = Path(manual_path)
    defaults = dict(defaults or {})
    metadata: dict[str, Any] = {}
    trk_info: dict[str, Any] = {}
    raw_frames = pd.Series(dtype=float)
    if manual_path.suffix.lower() == ".trk":
        _, trk_info = standardized_from_tracker_trk(manual_path)
        for item in trk_info.get("point_track_items", []):
            points = pd.DataFrame(item.get("points_df", pd.DataFrame()))
            if "frame_reverse_abs" in points.columns:
                raw_frames = pd.concat([raw_frames, pd.to_numeric(points["frame_reverse_abs"], errors="coerce")], ignore_index=True)
    else:
        try:
            df = pd.read_csv(manual_path, encoding="utf-8-sig")
            if "frame_reverse_abs" in df.columns:
                raw_frames = pd.to_numeric(df["frame_reverse_abs"], errors="coerce")
            if raw_frames.dropna().empty and not {"manual_track_name", "x_px", "y_px"}.issubset(df.columns):
                df, trk_info = standardized_from_tracker_export(manual_path)
                raw_frames = pd.to_numeric(df.get("frame_reverse_abs", pd.Series(dtype=float)), errors="coerce")
        except Exception:
            df, trk_info = standardized_from_tracker_export(manual_path)
            raw_frames = pd.to_numeric(df.get("frame_reverse_abs", pd.Series(dtype=float)), errors="coerce")
    if trk_info:
        trk_fps = safe_float(trk_info.get("frame_rate"))
        if math.isfinite(trk_fps) and trk_fps > 0:
            metadata["trk_fps"] = trk_fps
            metadata.setdefault("fps", trk_fps)
        first = safe_float(trk_info.get("clip_startframe"))
        last = safe_float(trk_info.get("clip_lastframe"))
        if math.isfinite(first):
            metadata["trk_align_first_frame"] = int(round(first))
        if math.isfinite(last):
            metadata["trk_align_last_frame"] = int(round(last))
        scale = safe_float(trk_info.get("xscale_px_per_cm"))
        if not math.isfinite(scale) or scale <= 0:
            scale = safe_float(trk_info.get("yscale_px_per_cm"))
        if math.isfinite(scale) and scale > 0:
            metadata["scale_px_per_cm"] = scale
        hx = safe_float(trk_info.get("xorigin_px"))
        hy = safe_float(trk_info.get("yorigin_px"))
        if math.isfinite(hx):
            metadata["nest_x_px"] = hx
            metadata["hive_x_px"] = hx
        if math.isfinite(hy):
            metadata["nest_y_px"] = hy
            metadata["hive_y_px"] = hy
        width = safe_float(trk_info.get("width_px"))
        height = safe_float(trk_info.get("height_px"))
        if math.isfinite(width):
            metadata["resolution_width"] = width
        if math.isfinite(height):
            metadata["resolution_height"] = height
    raw_frames = pd.to_numeric(raw_frames, errors="coerce").dropna()
    if not raw_frames.empty:
        metadata["_trk_frame_min"] = int(round(float(raw_frames.min())))
        metadata["_trk_frame_max"] = int(round(float(raw_frames.max())))
        if "trk_align_first_frame" not in metadata:
            metadata["trk_align_first_frame"] = metadata["_trk_frame_min"]
        if "trk_align_last_frame" not in metadata:
            metadata["trk_align_last_frame"] = metadata["_trk_frame_max"]
        explicit_reverse = str(defaults.get("trk_reverse", "")).strip()
        reverse = parse_bool_flag(explicit_reverse) if explicit_reverse else tracker_path_suggests_reverse(manual_path, trk_info)
        if explicit_reverse == "":
            metadata["trk_reverse"] = int(reverse)
        metadata["trk_capture_frame"] = metadata["_trk_frame_min"] if reverse else metadata["_trk_frame_max"]
    return metadata


def load_manual_tracks_csv(manual_csv_path: Path, bout_id: str = "") -> pd.DataFrame:
    """Load the standardized manual-track CSV used by process_spatial_dynamics."""
    manual_csv_path = Path(manual_csv_path)
    if not manual_csv_path.exists():
        raise FileNotFoundError(f"manual track file not found: {manual_csv_path}")
    if manual_csv_path.suffix.lower() == ".trk":
        df, _trk_info = standardized_from_tracker_trk(manual_csv_path, bout_id=bout_id)
    else:
        try:
            df = pd.read_csv(manual_csv_path, encoding="utf-8-sig")
        except pd.errors.ParserError:
            df, _trk_info = standardized_from_tracker_export(manual_csv_path, bout_id=bout_id)
        except UnicodeDecodeError:
            df, _trk_info = standardized_from_tracker_export(manual_csv_path, bout_id=bout_id)
        if not {"manual_track_name", "manual_track_role", "point_order", "x_px", "y_px"}.issubset(df.columns):
            df, _trk_info = standardized_from_tracker_export(manual_csv_path, bout_id=bout_id)
    required_cols = ["manual_track_name", "manual_track_role", "point_order", "x_px", "y_px"]
    missing_cols = [col for col in required_cols if col not in df.columns]
    if missing_cols:
        raise ValueError(f"{manual_csv_path.name} missing required columns: {', '.join(missing_cols)}")
    numeric_cols = [
        "point_order",
        "frame_reverse_abs",
        "frame_forward_from_video_start",
        "frame_forward_from_analysis_video_start",
        "x_px",
        "y_px",
        "time_s_export",
        "time_from_capture_s",
    ]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df[df["manual_track_name"].astype(str).str.strip() != ""].copy()
    df = df[df["x_px"].notna() & df["y_px"].notna()].copy()
    if df.empty:
        raise ValueError(f"{manual_csv_path.name} has no valid x_px/y_px rows")
    df["manual_track_name"] = df["manual_track_name"].fillna("").astype(str)
    df["manual_track_role"] = df["manual_track_role"].fillna("").astype(str)
    df["manual_track_index"] = (
        pd.to_numeric(df.get("track_index", pd.Series(dtype=float)), errors="coerce")
        .fillna(df.groupby("manual_track_name").ngroup() + 1)
        .astype(int)
    )
    if bout_id:
        df["bout_id"] = bout_id
    return df.sort_values(["manual_track_name", "point_order"], na_position="last").reset_index(drop=True)


def manual_track_class(track_name: str, track_role: str) -> str:
    text = f"{track_name} {track_role}".strip().lower()
    if "hornet" in text or "wasp" in text or re.search(r"(^|[^a-z])w([^a-z]|$)", text):
        return "hornet"
    return "bee"


def normalize_video_reference(value):
    text = str(value or '').strip() or DEFAULT_VIDEO_REFERENCE
    return text if reference_key(text) else str(parse_marker_value('frame', text, 1))


def resolve_video_alignment_frame(metadata):
    reference = normalize_video_reference(metadata.get('trk_video_reference'))
    key = reference_key(reference)
    if key is None:
        return int(reference)
    if marker_input_kind(key, metadata.get('marker_types')) != 'frame':
        raise ValueError('The video reference must name a Frame marker.')
    value = metadata.get(key) if key in FRAME_MARKERS else (metadata.get('markers') or {}).get(key)
    if reference == DEFAULT_VIDEO_REFERENCE and not safe_float(value) > 0:
        return None
    frame = parse_marker_value('frame', value, 1)
    if frame is None and reference != DEFAULT_VIDEO_REFERENCE:
        raise ValueError('The referenced video frame is not set.')
    return frame


def resolve_manual_track_frames(
    track_df: pd.DataFrame,
    meta_row: dict[str, Any] | pd.Series,
    detection_start_frame: int,
    detection_fps: float = DEFAULT_FPS,
    capture_frame: float = math.nan,
) -> pd.Series:
    """Resolve Tracker/manual rows onto the forward detection-video frame axis."""
    meta = meta_row if isinstance(meta_row, pd.Series) else pd.Series(dict(meta_row or {}))
    point_order = pd.to_numeric(track_df["point_order"], errors="coerce")
    first_order = int(point_order.min()) if point_order.notna().any() else 1
    last_order = int(point_order.max()) if point_order.notna().any() else first_order

    trk_frame_values = pd.to_numeric(track_df.get("frame_reverse_abs", pd.Series(dtype=float)), errors="coerce")
    trk_fps = safe_float(meta.get("trk_fps"))
    if not math.isfinite(trk_fps) or trk_fps <= 0:
        trk_fps = safe_float(meta.get("fps"))
    if not math.isfinite(trk_fps) or trk_fps <= 0:
        trk_fps = float(detection_fps) if math.isfinite(detection_fps) and detection_fps > 0 else DEFAULT_FPS
    det_fps = float(detection_fps) if math.isfinite(detection_fps) and detection_fps > 0 else DEFAULT_FPS
    trk_reverse = parse_bool_flag(meta.get("trk_reverse"))
    trk_capture_frame = safe_float(meta.get("trk_capture_frame"))
    if not math.isfinite(trk_capture_frame) and trk_frame_values.notna().any():
        trk_capture_frame = float(trk_frame_values.min()) if trk_reverse else float(trk_frame_values.max())
    if trk_frame_values.notna().any() and math.isfinite(capture_frame) and math.isfinite(trk_capture_frame):
        sign = -1.0 if trk_reverse else 1.0
        frame_values = float(capture_frame) + sign * (trk_frame_values.astype(float) - float(trk_capture_frame)) * (det_fps / trk_fps)
    elif trk_frame_values.notna().any() and (
        (trk_reverse and math.isfinite(safe_float(meta.get("trk_align_last_frame"))))
        or ((not trk_reverse) and math.isfinite(safe_float(meta.get("trk_align_first_frame"))))
    ):
        trk_first = safe_float(meta.get("trk_align_first_frame"))
        trk_last = safe_float(meta.get("trk_align_last_frame"))
        if trk_reverse and math.isfinite(trk_last):
            frame_values = float(detection_start_frame) + (float(trk_last) - trk_frame_values.astype(float)) * (det_fps / trk_fps)
        elif (not trk_reverse) and math.isfinite(trk_first):
            frame_values = float(detection_start_frame) + (trk_frame_values.astype(float) - float(trk_first)) * (det_fps / trk_fps)
        else:
            frame_values = float(detection_start_frame) + (point_order.astype(float) - float(first_order))
    elif "frame_forward_from_analysis_video_start" in track_df.columns:
        analysis_frame_values = pd.to_numeric(track_df["frame_forward_from_analysis_video_start"], errors="coerce")
        if analysis_frame_values.notna().any():
            return analysis_frame_values.round().astype("Int64")
        frame_values = float(detection_start_frame) + (point_order.astype(float) - float(first_order))
    elif "frame_forward_from_video_start" in track_df.columns and pd.to_numeric(track_df["frame_forward_from_video_start"], errors="coerce").notna().any():
        frame_values = pd.to_numeric(track_df["frame_forward_from_video_start"], errors="coerce")
    else:
        frame_values = float(detection_start_frame) + (point_order.astype(float) - float(first_order))
    return frame_values.round().astype("Int64")


def interpolate_manual_track_rows(track_df: pd.DataFrame) -> pd.DataFrame:
    if track_df.empty or "manual_frame_in_video" not in track_df.columns:
        return track_df.copy()
    work = track_df.copy()
    work["manual_frame_in_video"] = pd.to_numeric(work["manual_frame_in_video"], errors="coerce")
    work = work[work["manual_frame_in_video"].notna()].sort_values(["manual_frame_in_video", "point_order"], na_position="last").reset_index(drop=True)
    if work.empty:
        return track_df.copy()
    if "manual_input_interpolated" not in work.columns:
        work["manual_input_interpolated"] = 0
    added: list[pd.Series] = []
    for idx in range(len(work) - 1):
        left = work.iloc[idx]
        right = work.iloc[idx + 1]
        left_frame = safe_int(left.get("manual_frame_in_video"))
        right_frame = safe_int(right.get("manual_frame_in_video"))
        if left_frame is None or right_frame is None:
            continue
        gap = int(right_frame - left_frame)
        if gap <= 1 or gap > MANUAL_INPUT_INTERP_MAX_GAP_FRAMES:
            continue
        left_x = safe_float(left.get("x_px"))
        left_y = safe_float(left.get("y_px"))
        right_x = safe_float(right.get("x_px"))
        right_y = safe_float(right.get("y_px"))
        if not all(math.isfinite(v) for v in (left_x, left_y, right_x, right_y)):
            continue
        left_order = safe_float(left.get("point_order"), float(idx))
        right_order = safe_float(right.get("point_order"), float(idx + 1))
        for frame in range(left_frame + 1, right_frame):
            t = float((frame - left_frame) / gap)
            row = left.copy()
            row["manual_frame_in_video"] = int(frame)
            row["point_order"] = float(left_order + (right_order - left_order) * t)
            row["x_px"] = float(left_x + (right_x - left_x) * t)
            row["y_px"] = float(left_y + (right_y - left_y) * t)
            row["manual_input_interpolated"] = 1
            added.append(row)
    if not added:
        return work.reset_index(drop=True)
    combined = pd.concat([work, pd.DataFrame(added)], ignore_index=True)
    combined["_manual_input_interpolated_rank"] = pd.to_numeric(combined.get("manual_input_interpolated", pd.Series(dtype=float)), errors="coerce").fillna(0)
    return (
        combined.sort_values(["manual_frame_in_video", "_manual_input_interpolated_rank", "point_order"], na_position="last")
        .drop_duplicates(subset=["manual_frame_in_video"], keep="first")
        .drop(columns=["_manual_input_interpolated_rank"])
        .sort_values(["manual_frame_in_video", "point_order"], na_position="last")
        .reset_index(drop=True)
    )


def manual_candidate_radius_px(scale_px_per_cm: float, class_name: str) -> float:
    radius_cm = 3.0 if class_name == "hornet" else 2.0
    return max(55.0 if class_name == "hornet" else 42.0, float(scale_px_per_cm or 0.0) * radius_cm)


def sample_manual_track_rows(track_df: pd.DataFrame) -> pd.DataFrame:
    if track_df.empty:
        return track_df.copy()
    sampled = track_df.iloc[:: max(1, int(MANUAL_MATCH_SEARCH_SAMPLE_STRIDE))].copy()
    if len(sampled) > MANUAL_MATCH_MAX_SAMPLE_POINTS:
        indices = np.linspace(0, len(sampled) - 1, MANUAL_MATCH_MAX_SAMPLE_POINTS, dtype=int)
        sampled = sampled.iloc[indices].copy()
    return sampled.reset_index(drop=True)


def box_candidate_distances(frame_block: dict[str, np.ndarray], mx: float, my: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    center_dist = np.hypot(frame_block["x_px"] - mx, frame_block["y_px"] - my)
    x1 = np.asarray(frame_block.get("x1_px", frame_block["x_px"] - frame_block["w_px"] / 2.0), dtype=float)
    y1 = np.asarray(frame_block.get("y1_px", frame_block["y_px"] - frame_block["h_px"] / 2.0), dtype=float)
    x2 = np.asarray(frame_block.get("x2_px", frame_block["x_px"] + frame_block["w_px"] / 2.0), dtype=float)
    y2 = np.asarray(frame_block.get("y2_px", frame_block["y_px"] + frame_block["h_px"] / 2.0), dtype=float)
    left = np.minimum(x1, x2)
    right = np.maximum(x1, x2)
    top = np.minimum(y1, y2)
    bottom = np.maximum(y1, y2)
    dx = np.maximum(np.maximum(left - mx, 0.0), mx - right)
    dy = np.maximum(np.maximum(top - my, 0.0), my - bottom)
    edge_dist = np.hypot(dx, dy)
    inside_box = (edge_dist <= 1e-9).astype(float)
    return edge_dist, center_dist, inside_box


def build_class_frame_lookup(df: pd.DataFrame, class_name: str, *, cancelled=None) -> dict[int, dict[str, np.ndarray]]:
    if df.empty or "class" not in df.columns:
        return {}
    subset = df[df["class"].astype(str).str.lower().eq(class_name)].copy().sort_values(["frame", "x", "y", "track_id"], na_position="last")
    frame_map: dict[int, dict[str, np.ndarray]] = {}
    if subset.empty:
        return frame_map

    def numeric_array(frame_df: pd.DataFrame, col: str, default: float = math.nan) -> np.ndarray:
        if col in frame_df.columns:
            return pd.to_numeric(frame_df[col], errors="coerce").to_numpy(dtype=float)
        return np.full(len(frame_df), float(default), dtype=float)

    for position, (frame, frame_df) in enumerate(subset.groupby("frame", dropna=False)):
        if position % 64 == 0 and cancelled and cancelled():
            from concurrent.futures import CancelledError
            raise CancelledError()
        frame_df = frame_df.reset_index(drop=True)
        frame_map[int(frame)] = {
            "frame": np.full(len(frame_df), int(frame), dtype=int),
            "det_row_id": numeric_array(frame_df, "_det_row_id"),
            "source_uid": (
                frame_df["_review_uid"].fillna("").astype(str).to_numpy(dtype=object)
                if "_review_uid" in frame_df.columns
                else np.full(len(frame_df), "", dtype=object)
            ),
            "track_id": numeric_array(frame_df, "track_id"),
            "raw_track_id": numeric_array(frame_df, "raw_track_id"),
            "confidence": numeric_array(frame_df, "confidence"),
            "x_px": numeric_array(frame_df, "x"),
            "y_px": numeric_array(frame_df, "y"),
            "w_px": numeric_array(frame_df, "w"),
            "h_px": numeric_array(frame_df, "h"),
            "x1_px": pd.to_numeric(frame_df.get("x1", frame_df["x"] - frame_df.get("w", 0) / 2.0), errors="coerce").to_numpy(dtype=float),
            "y1_px": pd.to_numeric(frame_df.get("y1", frame_df["y"] - frame_df.get("h", 0) / 2.0), errors="coerce").to_numpy(dtype=float),
            "x2_px": pd.to_numeric(frame_df.get("x2", frame_df["x"] + frame_df.get("w", 0) / 2.0), errors="coerce").to_numpy(dtype=float),
            "y2_px": pd.to_numeric(frame_df.get("y2", frame_df["y"] + frame_df.get("h", 0) / 2.0), errors="coerce").to_numpy(dtype=float),
            "duplicate_penalty": np.zeros(len(frame_df), dtype=float),
            "candidate_class": np.full(len(frame_df), class_name, dtype=object),
            "binding_manual_track": (
                frame_df["_bind_manual_track"].fillna("").astype(str).to_numpy(
                    dtype=object
                )
                if "_bind_manual_track" in frame_df.columns
                else np.full(len(frame_df), "", dtype=object)
            ),
        }
    return frame_map


def combine_frame_lookup_maps(primary: dict[int, dict[str, np.ndarray]], secondary: dict[int, dict[str, np.ndarray]], secondary_penalty: float) -> dict[int, dict[str, np.ndarray]]:
    combined: dict[int, dict[str, np.ndarray]] = {}
    keys = [
        "frame",
        "det_row_id",
        "source_uid",
        "track_id",
        "raw_track_id",
        "confidence",
        "x_px",
        "y_px",
        "w_px",
        "h_px",
        "x1_px",
        "y1_px",
        "x2_px",
        "y2_px",
        "duplicate_penalty",
        "candidate_class",
        "binding_manual_track",
    ]
    for frame in sorted(set(primary.keys()) | set(secondary.keys())):
        blocks = []
        penalties = []
        if frame in primary:
            blocks.append(primary[frame])
            penalties.append(0.0)
        if frame in secondary:
            blocks.append(secondary[frame])
            penalties.append(float(secondary_penalty))
        merged: dict[str, np.ndarray] = {}
        for key in keys:
            arrays = []
            for block, penalty in zip(blocks, penalties):
                if key == "duplicate_penalty":
                    arrays.append(np.asarray(block.get(key, np.array([], dtype=float)), dtype=float) + penalty)
                elif key in {
                    "candidate_class",
                    "source_uid",
                    "binding_manual_track",
                }:
                    default_text = "unknown" if key == "candidate_class" else ""
                    arrays.append(
                        np.asarray(
                            block.get(
                                key,
                                np.array(
                                    [default_text] * len(block.get("x_px", [])),
                                    dtype=object,
                                ),
                            ),
                            dtype=object,
                        )
                    )
                else:
                    arrays.append(np.asarray(block.get(key, np.array([], dtype=float))))
            merged[key] = np.concatenate(arrays) if arrays else np.array([])
        combined[int(frame)] = merged
    return combined


def nearest_distance_by_shift(track_df: pd.DataFrame, frame_map: dict[int, dict[str, np.ndarray]], frame_shift: int, radius_px: float) -> tuple[float, int]:
    distances: list[float] = []
    max_keep_dist = float(radius_px * 2.0)
    for _, row in sample_manual_track_rows(track_df).iterrows():
        frame = safe_int(row.get("manual_frame_in_video"))
        x_px = safe_float(row.get("x_px"))
        y_px = safe_float(row.get("y_px"))
        if frame is None or not math.isfinite(x_px) or not math.isfinite(y_px):
            continue
        frame_block = frame_map.get(int(frame) + int(frame_shift))
        if not frame_block:
            continue
        d, center, inside = box_candidate_distances(frame_block, x_px, y_px)
        if d.size == 0:
            continue
        score = d + MANUAL_MATCH_CENTER_WEIGHT * center + np.where(inside > 0.5, MANUAL_MATCH_INSIDE_BOX_BONUS, 0.0)
        best_dist = float(np.min(score))
        if best_dist <= max_keep_dist:
            distances.append(best_dist)
    if not distances:
        return math.inf, 0
    return float(np.median(distances)), int(len(distances))


def estimate_track_best_shift(track_df: pd.DataFrame, frame_map: dict[int, dict[str, np.ndarray]], radius_px: float, min_shift: int, max_shift: int) -> tuple[int, float, int]:
    best_shift = 0
    best_median = math.inf
    best_overlap = 0
    for shift in range(int(min_shift), int(max_shift) + 1):
        median_dist, overlap = nearest_distance_by_shift(track_df, frame_map, shift, radius_px)
        if overlap < MANUAL_MATCH_MIN_OVERLAP:
            continue
        if median_dist < best_median:
            best_shift = int(shift)
            best_median = float(median_dist)
            best_overlap = int(overlap)
    if not math.isfinite(best_median):
        return 0, math.inf, 0
    return best_shift, best_median, best_overlap


def weighted_median_shift(values: list[int], weights: list[int]) -> int:
    if not values or not weights:
        return 0
    order = np.argsort(np.asarray(values, dtype=float))
    sorted_values = np.asarray(values, dtype=int)[order]
    sorted_weights = np.asarray(weights, dtype=float)[order]
    cutoff = 0.5 * float(np.sum(sorted_weights))
    idx = int(np.searchsorted(np.cumsum(sorted_weights), cutoff, side="left"))
    return int(sorted_values[int(np.clip(idx, 0, len(sorted_values) - 1))])


def estimate_global_frame_shift(
    manual_tracks: list[pd.DataFrame],
    bee_frame_map: dict[int, dict[str, np.ndarray]],
    hornet_frame_map: dict[int, dict[str, np.ndarray]],
    scale_px_per_cm: float,
) -> tuple[int, int]:
    shift_votes: list[int] = []
    shift_weights: list[int] = []
    for track_df in manual_tracks:
        if track_df.empty:
            continue
        class_name = str(track_df["manual_detection_class"].iloc[0])
        frame_map = hornet_frame_map if class_name == "hornet" else bee_frame_map
        if not frame_map:
            continue
        radius_px = manual_candidate_radius_px(scale_px_per_cm, class_name)
        shift, _median_px, overlap = estimate_track_best_shift(
            track_df,
            frame_map,
            radius_px,
            -MANUAL_COARSE_MAX_FRAME_SHIFT,
            MANUAL_COARSE_MAX_FRAME_SHIFT,
        )
        if overlap >= MANUAL_MATCH_MIN_OVERLAP:
            shift_votes.append(int(shift))
            shift_weights.append(int(max(1, overlap)))
    if not shift_votes:
        return 0, 0
    return weighted_median_shift(shift_votes, shift_weights), int(sum(shift_weights))


def estimate_global_spatial_offset(
    manual_tracks: list[pd.DataFrame],
    bee_frame_map: dict[int, dict[str, np.ndarray]],
    hornet_frame_map: dict[int, dict[str, np.ndarray]],
    scale_px_per_cm: float,
    frame_shift: int,
) -> tuple[float, float, float, int]:
    offsets: list[tuple[float, float]] = []
    baseline: list[float] = []
    corrected: list[float] = []
    sampled_rows: list[tuple[pd.Series, dict[int, dict[str, np.ndarray]], float]] = []
    for track_df in manual_tracks:
        if track_df.empty:
            continue
        class_name = str(track_df["manual_detection_class"].iloc[0])
        frame_map = hornet_frame_map if class_name == "hornet" else bee_frame_map
        radius_px = manual_candidate_radius_px(scale_px_per_cm, class_name)
        for _, row in sample_manual_track_rows(track_df).iterrows():
            sampled_rows.append((row, frame_map, radius_px))
            frame = safe_int(row.get("manual_frame_in_video"))
            x_px = safe_float(row.get("x_px"))
            y_px = safe_float(row.get("y_px"))
            if frame is None or not math.isfinite(x_px) or not math.isfinite(y_px):
                continue
            block = frame_map.get(int(frame) + int(frame_shift))
            if not block:
                continue
            edge, center, inside = box_candidate_distances(block, x_px, y_px)
            if center.size == 0:
                continue
            score = edge + MANUAL_MATCH_CENTER_WEIGHT * center + np.where(inside > 0.5, MANUAL_MATCH_INSIDE_BOX_BONUS, 0.0)
            best = int(np.argmin(score))
            best_center = float(center[best])
            if best_center <= radius_px * 1.5:
                offsets.append((float(block["x_px"][best] - x_px), float(block["y_px"][best] - y_px)))
                baseline.append(best_center)
    if len(offsets) < MANUAL_MATCH_MIN_OVERLAP:
        return 0.0, 0.0, float(np.median(baseline)) if baseline else math.nan, len(offsets)
    dx_med = float(np.median([item[0] for item in offsets]))
    dy_med = float(np.median([item[1] for item in offsets]))
    if math.hypot(dx_med, dy_med) < MANUAL_MATCH_OFFSET_MIN_VECTOR_PX:
        return 0.0, 0.0, float(np.median(baseline)) if baseline else math.nan, len(offsets)
    for row, frame_map, _radius_px in sampled_rows:
        frame = safe_int(row.get("manual_frame_in_video"))
        x_px = safe_float(row.get("x_px")) + dx_med
        y_px = safe_float(row.get("y_px")) + dy_med
        if frame is None or not math.isfinite(x_px) or not math.isfinite(y_px):
            continue
        block = frame_map.get(int(frame) + int(frame_shift))
        if not block:
            continue
        d = np.hypot(block["x_px"] - x_px, block["y_px"] - y_px)
        if d.size:
            corrected.append(float(np.min(d)))
    if corrected and baseline and np.median(corrected) + MANUAL_MATCH_OFFSET_MIN_IMPROVEMENT_PX < np.median(baseline):
        return dx_med, dy_med, float(np.median(corrected)), len(offsets)
    return 0.0, 0.0, float(np.median(baseline)) if baseline else math.nan, len(offsets)


def optional_alignment_metadata_value(metadata: dict[str, Any] | None, key: str) -> float | None:
    """Return an explicitly supplied finite alignment value, including zero."""
    if not isinstance(metadata, dict) or key not in metadata:
        return None
    raw_value = metadata.get(key)
    if raw_value is None or not str(raw_value).strip():
        return None
    value = safe_float(raw_value, math.nan)
    return float(value) if math.isfinite(value) else None


def prepare_manual_tracks(
    manual_csv_path: Path,
    detection_df: pd.DataFrame,
    metadata: dict[str, Any],
    *,
    scale_px_per_cm: float,
    detection_fps: float,
    compute_match: bool = False,
) -> ManualTrackBundle:
    raw_manual = load_manual_tracks_csv(manual_csv_path, bout_id=str(metadata.get("bout_id", "")).strip())
    raw_manual = apply_tracker_coordinate_scale(raw_manual, metadata)
    raw_manual["manual_detection_class"] = [
        manual_track_class(str(name), str(role))
        for name, role in zip(raw_manual["manual_track_name"], raw_manual["manual_track_role"])
    ]
    detection_frames = numeric_series(detection_df.get("frame") if isinstance(detection_df, pd.DataFrame) else None).dropna()
    detection_start_frame = safe_int(detection_frames.min() if not detection_frames.empty else 1, 1) or 1
    video_reference = safe_float(resolve_video_alignment_frame(metadata))
    manual_meta = pd.Series(dict(metadata or {}))
    if not math.isfinite(safe_float(manual_meta.get("trk_capture_frame"))):
        all_trk_frames = pd.to_numeric(raw_manual.get("frame_reverse_abs", pd.Series(dtype=float)), errors="coerce").dropna()
        if not all_trk_frames.empty:
            trk_reverse = parse_bool_flag(manual_meta.get("trk_reverse"))
            manual_meta["trk_capture_frame"] = float(all_trk_frames.min() if trk_reverse else all_trk_frames.max())
    tracks: list[pd.DataFrame] = []
    for _, track_df in raw_manual.groupby("manual_track_name", dropna=False):
        track_copy = track_df.sort_values("point_order", na_position="last").copy().reset_index(drop=True)
        track_copy["manual_frame_in_video"] = resolve_manual_track_frames(
            track_copy,
            manual_meta,
            detection_start_frame,
            detection_fps=detection_fps,
            capture_frame=video_reference,
        )
        # Keep raw manual annotations sparse. Missing frames are real gaps and
        # must not be filled automatically during load/display.
        if "manual_input_interpolated" not in track_copy.columns:
            track_copy["manual_input_interpolated"] = 0
        tracks.append(track_copy)

    work = detection_df.copy().reset_index(drop=True) if isinstance(detection_df, pd.DataFrame) else pd.DataFrame()
    work["_det_row_id"] = np.arange(len(work), dtype=int)
    required_detection_cols = {"frame", "class", "x", "y", "w", "h", "track_id"}
    can_align_to_detection = required_detection_cols.issubset(set(work.columns)) and not work.empty
    if can_align_to_detection:
        bee_frame_map = build_class_frame_lookup(work, "bee")
        hornet_frame_map = build_class_frame_lookup(work, "hornet")
        fixed_frame = optional_alignment_metadata_value(metadata, "frame_offset")
        fixed_dx = optional_alignment_metadata_value(metadata, "x_offset")
        fixed_dy = optional_alignment_metadata_value(metadata, "y_offset")

        if fixed_frame is None:
            frame_shift, overlap = estimate_global_frame_shift(
                tracks,
                bee_frame_map,
                hornet_frame_map,
                scale_px_per_cm,
            )
        else:
            frame_shift, overlap = int(round(fixed_frame)), 0

        if fixed_dx is None or fixed_dy is None:
            estimated_dx, estimated_dy, corrected_median, matched_points = estimate_global_spatial_offset(
                tracks,
                bee_frame_map,
                hornet_frame_map,
                scale_px_per_cm,
                frame_shift,
            )
            dx_px = estimated_dx if fixed_dx is None else fixed_dx
            dy_px = estimated_dy if fixed_dy is None else fixed_dy
        else:
            # A fully specified alignment is authoritative. Avoid an expensive
            # nearest-box pass whose result would be discarded.
            dx_px, dy_px = fixed_dx, fixed_dy
            corrected_median, matched_points = math.nan, 0
    else:
        fixed_frame = optional_alignment_metadata_value(metadata, "frame_offset")
        fixed_dx = optional_alignment_metadata_value(metadata, "x_offset")
        fixed_dy = optional_alignment_metadata_value(metadata, "y_offset")
        frame_shift, overlap = int(round(fixed_frame or 0.0)), 0
        dx_px = float(fixed_dx or 0.0)
        dy_px = float(fixed_dy or 0.0)
        corrected_median, matched_points = math.nan, 0
    alignment = ManualAlignment(int(frame_shift), float(dx_px), float(dy_px), float(corrected_median), int(max(overlap, matched_points)))
    match_df = match_manual_tracks(work, tracks, alignment, scale_px_per_cm) if compute_match else pd.DataFrame()
    summary_df = summarize_manual_matches(match_df, scale_px_per_cm) if compute_match else pd.DataFrame()
    return ManualTrackBundle(
        source_path=Path(manual_csv_path),
        raw_df=raw_manual,
        tracks=tracks,
        alignment=alignment,
        match_df=match_df,
        summary_df=summary_df,
        manual_points_by_frame=manual_points_by_frame(tracks, alignment),
    )


def match_manual_tracks(
    detection_df: pd.DataFrame,
    manual_tracks: list[pd.DataFrame],
    alignment: ManualAlignment,
    scale_px_per_cm: float,
    *, cancelled=None,
) -> pd.DataFrame:
    if cancelled and cancelled():
        from concurrent.futures import CancelledError
        raise CancelledError()
    work = detection_df.copy().reset_index(drop=True)
    if "_det_row_id" not in work.columns:
        work["_det_row_id"] = np.arange(len(work), dtype=int)
    bee_frame_map = build_class_frame_lookup(work, "bee", cancelled=cancelled)
    hornet_frame_map = build_class_frame_lookup(work, "hornet", cancelled=cancelled)
    rows: list[dict[str, Any]] = []
    for track_df in manual_tracks:
        if track_df.empty:
            continue
        class_name = str(track_df["manual_detection_class"].iloc[0])
        manual_name = str(track_df["manual_track_name"].iloc[0])
        frame_map = hornet_frame_map if class_name == "hornet" else bee_frame_map
        radius_px = manual_candidate_radius_px(scale_px_per_cm, class_name)
        for position, (_, mrow) in enumerate(track_df.iterrows()):
            if position % 64 == 0 and cancelled and cancelled():
                from concurrent.futures import CancelledError
                raise CancelledError()
            raw_frame = safe_int(mrow.get("manual_frame_in_video"))
            if raw_frame is None:
                continue
            frame = int(raw_frame) + int(alignment.frame_shift)
            mx = safe_float(mrow.get("x_px")) + float(alignment.dx_px)
            my = safe_float(mrow.get("y_px")) + float(alignment.dy_px)
            chosen: dict[str, Any] | None = None
            block = frame_map.get(frame)
            if block:
                edge, center, inside = box_candidate_distances(block, mx, my)
                expanded_margin = np.maximum(4.0, MANUAL_MATCH_BOX_MARGIN_FACTOR * np.maximum(block["w_px"], block["h_px"]))
                candidate_mask = (edge <= np.minimum(radius_px, expanded_margin)) | (center <= radius_px * 1.5)
                binding_owner = np.asarray(
                    block.get(
                        "binding_manual_track",
                        np.full(len(edge), "", dtype=object),
                    ),
                    dtype=object,
                )
                owner_text = np.asarray(
                    [str(value or "").strip() for value in binding_owner],
                    dtype=object,
                )
                candidate_mask &= (owner_text == "") | (owner_text == manual_name)
                indices = np.flatnonzero(candidate_mask)
                if indices.size:
                    score = edge + MANUAL_MATCH_CENTER_WEIGHT * center + np.where(inside > 0.5, MANUAL_MATCH_INSIDE_BOX_BONUS, 0.0) + block["duplicate_penalty"]
                    score = score - np.where(
                        owner_text == manual_name,
                        max(1.0, float(radius_px) * 0.5),
                        0.0,
                    )
                    best_idx = int(indices[np.argmin(score[indices])])
                    chosen = {
                        "det_row_id": safe_int(block["det_row_id"][best_idx]),
                        "source_uid": str(block["source_uid"][best_idx]),
                        "track_id": safe_float(block["track_id"][best_idx]),
                        "raw_track_id": safe_float(block["raw_track_id"][best_idx]),
                        "confidence": safe_float(block["confidence"][best_idx]),
                        "frame": int(block["frame"][best_idx]),
                        "candidate_class": str(block["candidate_class"][best_idx]),
                        "x_px": safe_float(block["x_px"][best_idx]),
                        "y_px": safe_float(block["y_px"][best_idx]),
                        "match_distance_px": safe_float(edge[best_idx]),
                        "match_center_distance_px": safe_float(center[best_idx]),
                        "inside_auto_box": int(float(inside[best_idx]) > 0.5),
                        "candidate_count": int(indices.size),
                        "candidate_score": safe_float(score[best_idx]),
                        "matched": True,
                    }
            if chosen is None:
                chosen = {
                    "det_row_id": None,
                    "source_uid": "",
                    "track_id": math.nan,
                    "raw_track_id": math.nan,
                    "confidence": math.nan,
                    "frame": frame,
                    "candidate_class": "",
                    "x_px": math.nan,
                    "y_px": math.nan,
                    "match_distance_px": radius_px,
                    "match_center_distance_px": math.nan,
                    "inside_auto_box": 0,
                    "candidate_count": 0,
                    "candidate_score": radius_px,
                    "matched": False,
                }
            rows.append(
                {
                    "manual_track_name": str(mrow.get("manual_track_name", "")),
                    "manual_track_role": str(mrow.get("manual_track_role", "")),
                    "manual_detection_class": class_name,
                    "manual_track_index": safe_int(mrow.get("manual_track_index"), 0) or 0,
                    "point_order": safe_int(mrow.get("point_order"), None),
                    "manual_frame_in_video": raw_frame,
                    "manual_frame_aligned": frame,
                    "manual_source_frame": safe_float(mrow.get("frame_reverse_abs"), math.nan),
                    "manual_x_px": safe_float(mrow.get("x_px")),
                    "manual_y_px": safe_float(mrow.get("y_px")),
                    "manual_x_aligned_px": mx,
                    "manual_y_aligned_px": my,
                    "manual_input_interpolated": safe_int(mrow.get("manual_input_interpolated"), 0) or 0,
                    "det_row_id": chosen.get("det_row_id"),
                    "source_uid": chosen.get("source_uid", ""),
                    "matched_frame": safe_int(chosen.get("frame")),
                    "detection_track_id": chosen.get("track_id"),
                    "detection_raw_track_id": chosen.get("raw_track_id"),
                    "matched_confidence": chosen.get("confidence"),
                    "matched_detection_class": chosen.get("candidate_class"),
                    "matched_x_px": chosen.get("x_px"),
                    "matched_y_px": chosen.get("y_px"),
                    "match_distance_px": chosen.get("match_distance_px"),
                    "match_center_distance_px": chosen.get("match_center_distance_px"),
                    "inside_auto_box": chosen.get("inside_auto_box"),
                    "candidate_count": chosen.get("candidate_count"),
                    "candidate_score": chosen.get("candidate_score"),
                    "match_status": "matched" if bool(chosen.get("matched")) else "manual_fill",
                    "position_source_policy": "auto",
                    "transition_frames": 3,
                    "estimated_global_frame_shift": int(alignment.frame_shift),
                    "estimated_dx_px": float(alignment.dx_px),
                    "estimated_dy_px": float(alignment.dy_px),
                    "corrected_median_px": float(alignment.corrected_median_px),
                }
            )
    return resolve_match_collisions(pd.DataFrame(rows))


def resolve_match_collisions(match_df: pd.DataFrame) -> pd.DataFrame:
    if match_df.empty or "det_row_id" not in match_df.columns:
        return match_df.copy()
    out = match_df.copy()
    matched = out[out["match_status"].astype(str).eq("matched") & pd.to_numeric(out["det_row_id"], errors="coerce").notna()].copy()
    if matched.empty:
        return out
    matched["_rank_distance"] = pd.to_numeric(matched["match_distance_px"], errors="coerce").fillna(1e9)
    for (_frame, det_row_id), group in matched.groupby(["matched_frame", "det_row_id"], dropna=False):
        if len(group) <= 1:
            continue
        keep_idx = int(group.sort_values(["_rank_distance", "manual_track_index"], na_position="last").index[0])
        loser_idx = [int(idx) for idx in group.index if int(idx) != keep_idx]
        out.loc[loser_idx, "match_status"] = "manual_fill_due_to_auto_conflict"
        out.loc[loser_idx, "det_row_id"] = np.nan
        out.loc[loser_idx, "detection_track_id"] = np.nan
        out.loc[loser_idx, "matched_detection_class"] = ""
        out.loc[loser_idx, "matched_x_px"] = np.nan
        out.loc[loser_idx, "matched_y_px"] = np.nan
    return out.reset_index(drop=True)


def class_box_medians(df: pd.DataFrame, class_name: str) -> tuple[float, float]:
    subset = df[df["class"].astype(str).str.lower().eq(class_name)].copy()
    w = numeric_series(subset.get("w", pd.Series(dtype=float))).dropna()
    h = numeric_series(subset.get("h", pd.Series(dtype=float))).dropna()
    width = float(w.median()) if not w.empty else (42.0 if class_name == "hornet" else 30.0)
    height = float(h.median()) if not h.empty else (52.0 if class_name == "hornet" else 40.0)
    return width, height


def build_manual_detection_row(
    template_row: pd.Series,
    *,
    class_name: str,
    frame: int,
    track_id: int,
    x_px: float,
    y_px: float,
    w_px: float,
    h_px: float,
    manual_identity: str,
    manual_role: str,
    match_status: str,
    match_distance_px: float,
    auto_track_id: object = pd.NA,
    auto_raw_track_id: object = pd.NA,
    position_source: str = "manual_fill",
    confidence: object = np.nan,
    detected: int = 0,
) -> dict[str, Any]:
    row = template_row.to_dict()
    row.update(
        {
            "frame": int(frame),
            "track_id": int(track_id),
            "raw_track_id": pd.NA,
            "class": class_name,
            "detected": int(detected),
            "source": "manual_merge",
            "state": "active",
            "confidence": safe_float(confidence),
            "x": float(x_px),
            "y": float(y_px),
            "w": float(w_px),
            "h": float(h_px),
            "x1": float(x_px - w_px / 2.0),
            "y1": float(y_px - h_px / 2.0),
            "x2": float(x_px + w_px / 2.0),
            "y2": float(y_px + h_px / 2.0),
            "area": float(w_px * h_px),
            "manual_identity": manual_identity,
            "manual_track_name": manual_identity,
            "manual_track_role": manual_role,
            "manual_match_status": match_status,
            "manual_match_distance_px": match_distance_px,
            "auto_track_id": auto_track_id,
            "auto_raw_track_id": auto_raw_track_id,
            "position_source": position_source,
        }
    )
    for internal_col in ["_det_row_id", "_review_uid", "_source_row_index"]:
        row.pop(internal_col, None)
    return row


def apply_manual_merge(
    detection_df: pd.DataFrame,
    manual_tracks: list[pd.DataFrame],
    alignment: ManualAlignment,
    *,
    scale_px_per_cm: float,
    match_df_override: pd.DataFrame | None = None,
    use_manual_positions_for_matches: bool = False,
) -> ManualMergeResult:
    work = detection_df.copy().reset_index(drop=True)
    work["_det_row_id"] = np.arange(len(work), dtype=int)
    if "raw_track_id" not in work.columns:
        work["raw_track_id"] = pd.NA
    if "auto_track_id" not in work.columns:
        work["auto_track_id"] = pd.to_numeric(work.get("track_id", pd.Series(dtype=float)), errors="coerce")
    if "auto_raw_track_id" not in work.columns:
        work["auto_raw_track_id"] = pd.to_numeric(work.get("raw_track_id", pd.Series(dtype=float)), errors="coerce")
    for col, default in [
        ("position_source", "auto"),
        ("manual_identity", ""),
        ("manual_track_name", ""),
        ("manual_track_role", ""),
        ("manual_match_status", ""),
        ("manual_match_distance_px", np.nan),
    ]:
        if col not in work.columns:
            work[col] = default
    if match_df_override is not None and not match_df_override.empty:
        match_df = match_df_override.copy().reset_index(drop=True)
    else:
        match_df = match_manual_tracks(work, manual_tracks, alignment, scale_px_per_cm)
    if match_df.empty:
        return ManualMergeResult(work.drop(columns=["_det_row_id"]), match_df, pd.DataFrame(), manual_points_by_frame(manual_tracks, alignment), alignment, "manual merge: no matches")

    template_row = work.iloc[0].copy()
    bee_w, bee_h = class_box_medians(work, "bee")
    hornet_w, hornet_h = class_box_medians(work, "hornet")
    existing_ids = {
        int(value) for value in pd.to_numeric(work.get("track_id"), errors="coerce").dropna().round().astype(int).tolist()
    }
    next_track_id = max(existing_ids, default=0) + 1
    added: list[dict[str, Any]] = []
    consumed_det_rows: set[int] = set()

    for track_name, group in match_df.groupby("manual_track_name", dropna=False, sort=False):
        group = group.copy()
        group["_frame_i"] = pd.to_numeric(group.get("manual_frame_aligned"), errors="coerce").round().astype("Int64")
        group = group.dropna(subset=["_frame_i"]).sort_values(["_frame_i", "point_order"], kind="mergesort")
        group = group.drop_duplicates("_frame_i", keep="first")
        if group.empty:
            continue
        first = group.iloc[0]
        manual_class = str(first.get("manual_detection_class", "")).strip().lower()
        if manual_class not in {"bee", "hornet"}:
            manual_class = "bee"
        default_w, default_h = (hornet_w, hornet_h) if manual_class == "hornet" else (bee_w, bee_h)
        stable_id = int(next_track_id)
        next_track_id += 1

        records: list[dict[str, Any]] = []
        known_sizes: list[tuple[int, float, float]] = []
        for _, row in group.iterrows():
            status = str(row.get("match_status", "")).strip().lower()
            if status in {"manual_ignore", "ignored"}:
                continue
            frame = int(row["_frame_i"])
            mx = safe_float(row.get("manual_x_aligned_px"), math.nan)
            my = safe_float(row.get("manual_y_aligned_px"), math.nan)
            auto_row: pd.Series | None = None
            det_row_id = safe_int(row.get("det_row_id"), None)
            if status.startswith("matched") and det_row_id is not None:
                candidate = work[work["_det_row_id"].eq(int(det_row_id))]
                if not candidate.empty:
                    candidate_row = candidate.iloc[0]
                    candidate_class = str(candidate_row.get("class", "")).strip().lower()
                    if candidate_class == manual_class:
                        auto_row = candidate_row
            manual_available = math.isfinite(mx) and math.isfinite(my)
            if not manual_available and auto_row is None:
                continue
            mode = "manual"
            position_policy = str(row.get("position_source_policy", "auto")).strip().lower()
            if use_manual_positions_for_matches:
                position_policy = "manual"
            if position_policy not in {"auto", "mix", "manual"}:
                position_policy = "auto"
            transition_frames = max(0, safe_int(row.get("transition_frames"), 3) or 0)
            x_px, y_px = float(mx), float(my)
            w_px, h_px = float(default_w), float(default_h)
            if auto_row is not None:
                ax = safe_float(auto_row.get("x"), math.nan)
                ay = safe_float(auto_row.get("y"), math.nan)
                aw = safe_float(auto_row.get("w"), default_w)
                ah = safe_float(auto_row.get("h"), default_h)
                if math.isfinite(ax) and math.isfinite(ay):
                    if not manual_available:
                        x_px, y_px, mode = float(ax), float(ay), "auto"
                    else:
                        if position_policy == "manual":
                            x_px, y_px, mode = float(mx), float(my), "manual"
                        elif position_policy == "mix":
                            x_px, y_px, mode = (float(ax) + mx) / 2.0, (float(ay) + my) / 2.0, "combined"
                        else:
                            x_px, y_px, mode = float(ax), float(ay), "auto"
                    w_px, h_px = float(aw), float(ah)
                    known_sizes.append((frame, float(aw), float(ah)))
                    consumed_det_rows.add(int(det_row_id))
            records.append({"frame": frame, "x": x_px, "y": y_px, "w": w_px, "h": h_px, "mode": mode, "transition_frames": transition_frames, "row": row})

        if not records:
            continue
        if known_sizes:
            for record in records:
                if record["mode"] == "manual":
                    _size_frame, width, height = min(known_sizes, key=lambda value: abs(int(value[0]) - int(record["frame"])))
                    record["w"], record["h"] = float(width), float(height)

        # Smooth only source hand-offs; stable automatic runs retain detector precision.
        for index in range(1, len(records)):
            previous_family = "auto" if records[index - 1]["mode"] == "auto" else "manual"
            current_family = "auto" if records[index]["mode"] == "auto" else "manual"
            if previous_family == current_family:
                continue
            left = index - 1
            transition_frames = max(int(records[index - 1].get("transition_frames", 3)), int(records[index].get("transition_frames", 3)))
            if transition_frames <= 0:
                continue
            right = min(len(records) - 1, index + transition_frames)
            if right <= left:
                continue
            x0, y0 = records[left]["x"], records[left]["y"]
            x1, y1 = records[right]["x"], records[right]["y"]
            for blend_index in range(index, right):
                ratio = (blend_index - left) / float(right - left)
                records[blend_index]["x"] = (1.0 - ratio) * x0 + ratio * x1
                records[blend_index]["y"] = (1.0 - ratio) * y0 + ratio * y1
                records[blend_index]["mode"] = "transition"

        for record in records:
            row = record["row"]
            merged_row = build_manual_detection_row(
                template_row,
                class_name=manual_class,
                frame=int(record["frame"]),
                track_id=stable_id,
                x_px=float(record["x"]),
                y_px=float(record["y"]),
                w_px=float(record["w"]),
                h_px=float(record["h"]),
                manual_identity=str(track_name),
                manual_role=str(row.get("manual_track_role", "")),
                match_status="matched",
                match_distance_px=safe_float(row.get("match_distance_px")),
                auto_track_id=safe_float(row.get("detection_track_id")),
                auto_raw_track_id=safe_float(row.get("detection_raw_track_id")),
                position_source=f"matched_{record['mode']}",
                confidence=np.nan,
                detected=1,
            )
            merged_row["matched"] = 1
            merged_row["interpolated"] = 0
            merged_row["is_interpolated"] = 0
            merged_row["manual_point_order"] = row.get("point_order", np.nan)
            merged_row["manual_frame_aligned"] = int(record["frame"])
            merged_row["manual_x_aligned_px"] = float(record["x"])
            merged_row["manual_y_aligned_px"] = float(record["y"])
            added.append(merged_row)
            match_mask = (
                match_df["manual_track_name"].astype(str).eq(str(track_name))
                & pd.to_numeric(match_df.get("manual_frame_aligned"), errors="coerce").round().astype("Int64").eq(int(record["frame"])).fillna(False)
            )
            match_df.loc[match_mask, "merge_position_mode"] = str(record["mode"])
            match_df.loc[match_mask, "merged_track_id"] = int(stable_id)

    if consumed_det_rows:
        work = work[~work["_det_row_id"].isin(consumed_det_rows)].copy()
    if added:
        work = pd.concat([work, pd.DataFrame(added)], ignore_index=True)
    work = recompute_counts_and_geometry(work)
    work = work.drop(columns=[col for col in ["_det_row_id"] if col in work.columns])
    work = work.sort_values(["frame", "class", "track_id", "raw_track_id"], na_position="last").reset_index(drop=True)
    summary = summarize_manual_matches(match_df, scale_px_per_cm)
    mode = f"manual merge: shift={alignment.frame_shift}, dx={alignment.dx_px:.1f}, dy={alignment.dy_px:.1f}"
    return ManualMergeResult(work, match_df, summary, manual_points_by_frame(manual_tracks, alignment), alignment, mode)


def summarize_manual_matches(match_df: pd.DataFrame, scale_px_per_cm: float) -> pd.DataFrame:
    if match_df is None or match_df.empty:
        return pd.DataFrame()
    rows: list[dict[str, Any]] = []
    usable = {"matched", "matched_auto_extension", "manual_fill", "manual_fill_due_to_auto_conflict", "manual_hornet"}
    for track_name, group in match_df.groupby("manual_track_name", dropna=False):
        status = group["match_status"].astype(str)
        matched = status.str.lower().str.startswith("matched")
        usable_mask = status.isin(usable)
        dist = pd.to_numeric(group.get("match_distance_px", pd.Series(dtype=float)), errors="coerce")
        rows.append(
            {
                "manual_track_name": str(track_name),
                "manual_track_role": str(group["manual_track_role"].iloc[0]),
                "manual_detection_class": str(group["manual_detection_class"].iloc[0]),
                "manual_track_index": safe_int(group["manual_track_index"].iloc[0], 0),
                "n_rows": int(len(group)),
                "matched_rows": int(matched.sum()),
                "matched_rate": float(matched.mean()) if len(group) else math.nan,
                "usable_rate": float(usable_mask.mean()) if len(group) else math.nan,
                "median_distance_px": float(dist[matched].median()) if matched.any() else math.nan,
                "median_distance_cm": (float(dist[matched].median()) / scale_px_per_cm) if matched.any() and scale_px_per_cm > 0 else math.nan,
                "estimated_global_frame_shift": safe_float(group["estimated_global_frame_shift"].iloc[0]),
                "estimated_dx_px": safe_float(group["estimated_dx_px"].iloc[0]),
                "estimated_dy_px": safe_float(group["estimated_dy_px"].iloc[0]),
            }
        )
    return pd.DataFrame(rows).sort_values(["manual_detection_class", "manual_track_index", "manual_track_name"], na_position="last").reset_index(drop=True)


def recompute_counts_and_geometry(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in ["x", "y", "w", "h"]:
        out[col] = pd.to_numeric(out.get(col, pd.Series(dtype=float)), errors="coerce")
    out["x1"] = out["x"] - out["w"] / 2.0
    out["y1"] = out["y"] - out["h"] / 2.0
    out["x2"] = out["x"] + out["w"] / 2.0
    out["y2"] = out["y"] + out["h"] / 2.0
    out["area"] = out["w"] * out["h"]
    if "analysis_keep" not in out.columns:
        out["analysis_keep"] = 1
    kept = out[pd.to_numeric(out.get("analysis_keep", pd.Series(dtype=float)), errors="coerce").fillna(1).astype(int).eq(1)]
    bee_counts = kept[kept["class"].astype(str).str.lower().eq("bee")].groupby("frame").size()
    hornet_counts = kept[kept["class"].astype(str).str.lower().eq("hornet")].groupby("frame").size()
    out["bee_count"] = out["frame"].map(bee_counts).fillna(0).astype(int)
    out["hornet_count"] = out["frame"].map(hornet_counts).fillna(0).astype(int)
    out["is_first_frame"] = 0
    out["is_last_frame"] = 0
    if not kept.empty:
        grouped = kept.groupby("track_id", dropna=False)["frame"]
        first_frames = grouped.transform("min")
        last_frames = grouped.transform("max")
        out.loc[kept.index, "is_first_frame"] = (kept["frame"].values == first_frames.values).astype(int)
        out.loc[kept.index, "is_last_frame"] = (kept["frame"].values == last_frames.values).astype(int)
    return out


def manual_points_by_frame(manual_tracks: list[pd.DataFrame], alignment: ManualAlignment) -> dict[int, list[dict[str, Any]]]:
    by_frame: dict[int, list[dict[str, Any]]] = {}
    for track in manual_tracks:
        for _, row in track.iterrows():
            frame_raw = safe_int(row.get("manual_frame_in_video"))
            x = safe_float(row.get("x_px"))
            y = safe_float(row.get("y_px"))
            if frame_raw is None or not math.isfinite(x) or not math.isfinite(y):
                continue
            frame = int(frame_raw) + int(alignment.frame_shift)
            item = {
                "frame": frame,
                "raw_frame": int(frame_raw),
                "x": float(x + alignment.dx_px),
                "y": float(y + alignment.dy_px),
                "raw_x": float(x),
                "raw_y": float(y),
                "class": str(row.get("manual_detection_class", manual_track_class(str(row.get("manual_track_name", "")), str(row.get("manual_track_role", ""))))),
                "name": str(row.get("manual_track_name", "")),
                "role": str(row.get("manual_track_role", "")),
                "track_index": safe_int(row.get("manual_track_index"), 0) or 0,
                "point_order": safe_int(row.get("point_order"), None),
                "interpolated": safe_int(row.get("manual_input_interpolated"), 0) or 0,
            }
            by_frame.setdefault(int(frame), []).append(item)
    return by_frame
