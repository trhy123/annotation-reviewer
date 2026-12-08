from __future__ import annotations
from core.type_catalog import event_label
from rendering.trail_styles import segment_offsets, wave_points, shared_frame_bounds, trail_fade_distance
from rendering.class_counts import count_classes, details_class_counts, format_class_counts

import math
import os
import queue
import shutil
import subprocess
import threading
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

import cv2
from media.video_frame_reader import OrdinalVideoCapture
import numpy as np
import pandas as pd

from core.camera_geometry import expanded_motion_bounds, inverse_camera_matrices, projection_domain_mask
from core.reviewer_core import display_track_id, safe_float, safe_int
from core.scale_calibration import (
    axis_ticks,
    calibration_local_scale,
    calibration_mean_scale,
    normalize_calibration,
)
from rendering.gpu_overlay_engine import global_gpu_overlay_engine
from rendering.gl_overlay_renderer import axis_label_offset
from rendering.gl_export_renderer import (
    OffscreenFrameRequest,
    OffscreenGlCompositor,
)
from rendering.overlay_data_store import (
    FrameOverlayPacket,
    OverlayDataStore,
    OverlayStyle,
    TextInstance,
    deterministic_track_rgb,
)
from rendering.trail_overlay_store import TrailOverlayStore, TrailRenderConfig


PROJECT_DIR = Path(__file__).resolve().parent.parent

MANUAL_OVERLAY_LABELS = True
TRAIL_ALPHA_BUCKET_STEP = 16
_GPU_LAYER_CACHE_LIMIT_DEFAULT = safe_int(os.environ.get("ANNOTATION_REVIEWER_GPU_LAYER_CACHE_LIMIT", "32"), 32)
if _GPU_LAYER_CACHE_LIMIT_DEFAULT is None:
    _GPU_LAYER_CACHE_LIMIT_DEFAULT = 32
GPU_LAYER_TENSOR_CACHE_LIMIT = max(0, min(512, int(_GPU_LAYER_CACHE_LIMIT_DEFAULT)))
_GPU_LAYER_TENSOR_CACHE: "OrderedDict[tuple[Any, ...], tuple[Any, Any]]" = OrderedDict()
_GPU_LAYER_TENSOR_CACHE_LOCK = threading.Lock()


def set_trail_alpha_bucket_step(step: Any) -> None:
    """Set trail alpha quantization used by CPU/GPU layer renderers."""
    global TRAIL_ALPHA_BUCKET_STEP
    TRAIL_ALPHA_BUCKET_STEP = max(1, min(64, safe_int(step, 16) or 16))
    os.environ["ANNOTATION_REVIEWER_TRAIL_ALPHA_BUCKET_STEP"] = str(TRAIL_ALPHA_BUCKET_STEP)


def set_gpu_layer_tensor_cache_limit(limit: Any) -> None:
    """Limit cached CUDA overlay/mask tensors for pre-rasterized layers."""
    global GPU_LAYER_TENSOR_CACHE_LIMIT
    parsed = safe_int(limit, 32)
    if parsed is None:
        parsed = 32
    GPU_LAYER_TENSOR_CACHE_LIMIT = max(0, min(512, int(parsed)))
    if GPU_LAYER_TENSOR_CACHE_LIMIT <= 0:
        with _GPU_LAYER_TENSOR_CACHE_LOCK:
            _GPU_LAYER_TENSOR_CACHE.clear()
        return
    with _GPU_LAYER_TENSOR_CACHE_LOCK:
        while len(_GPU_LAYER_TENSOR_CACHE) > GPU_LAYER_TENSOR_CACHE_LIMIT:
            _GPU_LAYER_TENSOR_CACHE.popitem(last=False)


def _hidden_subprocess_kwargs() -> dict[str, Any]:
    if os.name != "nt":
        return {}
    kwargs: dict[str, Any] = {}
    creation_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if creation_flag:
        kwargs["creationflags"] = creation_flag
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        kwargs["startupinfo"] = startupinfo
    except Exception:
        pass
    return kwargs


def _configure_torch_cuda_runtime(torch_mod: Any) -> None:
    allow_tf32 = str(os.environ.get("ANNOTATION_REVIEWER_ALLOW_TF32", "1")).strip().lower() not in {"0", "false", "no", "off"}
    try:
        torch_mod.backends.cuda.matmul.allow_tf32 = allow_tf32
        torch_mod.backends.cudnn.allow_tf32 = allow_tf32
        if allow_tf32:
            torch_mod.backends.cudnn.benchmark = True
            torch_mod.set_float32_matmul_precision("high")
    except Exception:
        pass


def _text_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return str(value).strip()


def _compute_id_font(box_width: float) -> tuple[float, int]:
    sample = "0000"
    base_size = cv2.getTextSize(sample, cv2.FONT_HERSHEY_SIMPLEX, 1.0, 1)[0]
    base_w = max(1, int(base_size[0]))
    scale = max(0.35, float(box_width) / float(base_w))
    thickness = int(max(1, min(3, round(scale * 0.9))))
    return scale, thickness


def _put_text_alpha_outline(
    frame: np.ndarray,
    text: str,
    org: tuple[int, int],
    font: int,
    scale: float,
    fill_color: tuple[int, int, int],
    thickness: int,
    line_type: int = cv2.LINE_AA,
    outline_alpha: float = 0.40,
) -> None:
    if frame.size == 0 or not text:
        return

    outline_thickness = max(1, int(thickness) + 2)
    (text_width, text_height), baseline = cv2.getTextSize(
        text,
        font,
        float(scale),
        outline_thickness,
    )
    pad = outline_thickness + 2
    x0 = max(0, int(org[0]) - pad)
    y0 = max(0, int(org[1]) - int(text_height) - pad)
    x1 = min(int(frame.shape[1]), int(org[0]) + int(text_width) + pad)
    y1 = min(int(frame.shape[0]), int(org[1]) + int(baseline) + pad)
    if x1 <= x0 or y1 <= y0:
        return

    roi = frame[y0:y1, x0:x1]
    outline = roi.copy()
    local_org = (int(org[0]) - x0, int(org[1]) - y0)
    cv2.putText(
        outline,
        text,
        local_org,
        font,
        float(scale),
        (0, 0, 0),
        outline_thickness,
        line_type,
    )
    alpha = max(0.0, min(1.0, float(outline_alpha)))
    cv2.addWeighted(outline, alpha, roi, 1.0 - alpha, 0.0, roi)
    cv2.putText(
        roi,
        text,
        local_org,
        font,
        float(scale),
        fill_color,
        int(thickness),
        line_type,
    )


def _draw_scale_bar(frame: np.ndarray, video_info: dict[str, Any]) -> None:
    has_scale = bool(video_info.get("has_scale", False))
    scale_px_per_cm = float(video_info.get("scale", 0.0) or 0.0)
    y = frame.shape[0] - 100
    x = 45
    if not has_scale or scale_px_per_cm <= 0:
        cv2.putText(frame, "no scale", (x, y), cv2.FONT_HERSHEY_COMPLEX_SMALL, 1.0, (0, 0, 255), 1, cv2.LINE_AA)
        return
    bar_cm = 5
    bar_len_px = int(max(20, round(scale_px_per_cm * bar_cm)))
    x2 = min(frame.shape[1] - 20, x + bar_len_px)
    if x2 <= x + 5:
        cv2.putText(frame, "no scale", (x, y), cv2.FONT_HERSHEY_COMPLEX_SMALL, 1.0, (0, 0, 255), 1, cv2.LINE_AA)
        return
    cv2.line(frame, (x, y), (x2, y), (0, 0, 255), 2, cv2.LINE_AA)
    for cm in range(0, bar_cm + 1):
        tick_x = int(round(x + scale_px_per_cm * cm))
        if tick_x > x2:
            continue
        tick_h = 8 if cm in (0, bar_cm) else 5
        tick_thickness = 2 if cm in (0, bar_cm) else 1
        cv2.line(frame, (tick_x, y - tick_h), (tick_x, y + tick_h), (0, 0, 255), tick_thickness, cv2.LINE_AA)
    cv2.putText(frame, f"{bar_cm} cm", (x, y - 12), cv2.FONT_HERSHEY_COMPLEX_SMALL, 1.0, (0, 0, 255), 1, cv2.LINE_AA)


def _draw_grid(frame: np.ndarray, spacing: int) -> None:
    h, w = frame.shape[:2]
    overlay = frame.copy()
    spacing = max(1, int(spacing))
    for x in range(0, w, spacing):
        cv2.line(overlay, (x, 0), (x, h), (255, 255, 255), 1, cv2.LINE_AA)
    for y in range(0, h, spacing):
        cv2.line(overlay, (0, y), (w, y), (255, 255, 255), 1, cv2.LINE_AA)
    cv2.addWeighted(overlay, 0.3, frame, 0.7, 0, frame)
    bar_overlay = frame.copy()
    bar_thickness = 30
    cv2.rectangle(bar_overlay, (0, 0), (bar_thickness, h), (0, 0, 0), -1)
    cv2.rectangle(bar_overlay, (0, h - bar_thickness), (w, h), (0, 0, 0), -1)
    cv2.addWeighted(bar_overlay, 0.3, frame, 0.4, 0, frame)
    for x in range(0, w, spacing):
        txt = str(x)
        sz = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, 0.4, 1)[0]
        cv2.putText(frame, txt, (int(x - sz[0] / 2), h - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
    for y in range(0, h, spacing):
        txt = str(y)
        sz = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, 0.4, 1)[0]
        cv2.putText(frame, txt, (4, int(y + sz[1] / 2)), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)


def _draw_camera_motion_indicator(frame: np.ndarray, camera_motion: dict[str, Any], width: int, height: int) -> None:
    if not camera_motion or not bool(camera_motion.get("active", False)):
        return
    dx = safe_float(camera_motion.get("dx"), 0.0)
    dy = safe_float(camera_motion.get("dy"), 0.0)
    if not math.isfinite(dx) or not math.isfinite(dy) or math.hypot(dx, dy) <= 0:
        return
    scale = safe_float(camera_motion.get("scale"), 3.0)
    if not math.isfinite(scale) or scale <= 0:
        scale = 3.0
    mag = math.hypot(dx, dy)
    ux = dx / mag
    uy = dy / mag
    arrow_len = int(max(24, min(max(36, width // 10), round(18 + float(scale) * mag))))
    center_x = int(max(38, width - 76))
    center_y = int(max(38, height - 126))
    start = (int(round(center_x - ux * arrow_len * 0.45)), int(round(center_y - uy * arrow_len * 0.45)))
    end = (int(round(center_x + ux * arrow_len * 0.55)), int(round(center_y + uy * arrow_len * 0.55)))
    label_org = (int(center_x) - 32, int(center_y) - 19)
    cv2.putText(frame, "Cam", label_org, cv2.FONT_HERSHEY_COMPLEX_SMALL, 1.05, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(frame, "Cam", label_org, cv2.FONT_HERSHEY_COMPLEX_SMALL, 1.05, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.arrowedLine(frame, start, end, (0, 0, 0), 5, cv2.LINE_AA, tipLength=0.30)
    cv2.arrowedLine(frame, start, end, (255, 255, 255), 2, cv2.LINE_AA, tipLength=0.30)


def _draw_camera_markers(frame: np.ndarray, markers: list[dict[str, Any]]) -> None:
    if not markers:
        return
    for marker in markers:
        x = safe_float(marker.get("x"), math.nan)
        y = safe_float(marker.get("y"), math.nan)
        if not math.isfinite(x) or not math.isfinite(y):
            continue
        px = int(round(x))
        py = int(round(y))
        color_rgb = marker.get("color", (0, 255, 255))
        try:
            color_bgr = (int(color_rgb[2]), int(color_rgb[1]), int(color_rgb[0]))
        except Exception:
            color_bgr = (255, 255, 0)
        cv2.drawMarker(frame, (px, py), (0, 0, 0), markerType=cv2.MARKER_CROSS, markerSize=26, thickness=4, line_type=cv2.LINE_AA)
        cv2.drawMarker(frame, (px, py), color_bgr, markerType=cv2.MARKER_CROSS, markerSize=22, thickness=2, line_type=cv2.LINE_AA)
        label = str(marker.get("label", "Cam anchor")).strip()
        if label:
            _put_text_alpha_outline(frame, label[:24], (px + 10, max(14, py - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color_bgr, 1)


def _generate_color(track_id: int) -> tuple[int, int, int]:
    return deterministic_track_rgb(track_id)[::-1]


def _manual_bee_color(track_name: str) -> tuple[int, int, int]:
    text = str(track_name or "").lower()
    if "target" in text or "victim" in text:
        return (255, 255, 0)
    return (0, 255, 255)


def _manual_id_color_bgr(track_name: str, options: dict[str, Any]) -> tuple[int, int, int]:
    colors = options.get("manual_id_colors", {}) if isinstance(options, dict) else {}
    name = str(track_name or "").strip()
    if name and isinstance(colors, dict):
        value = colors.get(name)
        if isinstance(value, (tuple, list)) and len(value) >= 3:
            return (int(value[2]), int(value[1]), int(value[0]))
    seed = sum(ord(ch) for ch in name)
    rgb = _generate_color(800000 + int(seed or 0))
    return (int(rgb[2]), int(rgb[1]), int(rgb[0]))


def _manual_status_label(status: str) -> str:
    value = str(status or "").strip().lower()
    if not value:
        return ""
    if value == "matched":
        return "matched"
    if value == "manual_hornet":
        return "hornet"
    if value.startswith("matched_cross_class_"):
        return "class"
    if value.startswith("manual_fill"):
        return "fill"
    if value == "manual_interp_rescue":
        return "interp"
    if value == "manual_bad_match_replaced":
        return "replace"
    return value[:12]


def dataframe_to_frame_details(df: pd.DataFrame, frame_id: int | None = None, *, frame_ranges=None) -> dict[int, dict[str, Any]]:
    if df is None or df.empty:
        return {}
    work = df
    if frame_id is not None:
        work = work.loc[pd.to_numeric(work["frame"], errors="coerce").eq(int(frame_id))]
    elif frame_ranges is not None:
        frames = pd.to_numeric(work["frame"], errors="coerce").round()
        selected = np.zeros(len(work), dtype=bool)
        for first, last in frame_ranges:
            selected |= frames.between(first, last).to_numpy(dtype=bool, na_value=False)
        work = work.loc[selected]
    frame_details: dict[int, dict[str, Any]] = {}
    for values in work.itertuples(index=False, name=None):
        row = dict(zip(work.columns, values))
        fid = safe_int(row.get("frame"), None)
        if fid is None:
            continue
        details = frame_details.setdefault(
            int(fid),
            {
                "data": [],
                "ignored": [],
                "motion_arrows": [],
                "camera_motion": {"active": False, "dx": 0.0, "dy": 0.0},
                "class_counts": {},
                "matched_auto_row_ids": set(),
                "matched_auto_track_ids": set(),
            },
        )
        if "camera_motion_dx" in row or "camera_motion_dy" in row:
            dx = safe_float(row.get("camera_motion_dx"), 0.0)
            dy = safe_float(row.get("camera_motion_dy"), 0.0)
            details["camera_motion"] = {
                "active": math.hypot(dx, dy) > 0.0,
                "dx": dx,
                "dy": dy,
            }
        analysis_keep = safe_int(row.get("analysis_keep"), 1)
        if analysis_keep != 1:
            continue
        item = {
            "row_uid": _text_value(row.get("_review_uid")),
            "row_index": safe_int(row.get("_source_row_index"), -1) or -1,
            "frame": int(fid),
            "track_id": safe_int(row.get("track_id"), -1),
            "raw_track_id": safe_int(row.get("raw_track_id"), -1),
            "det_row_id": safe_int(row.get("det_row_id"), None),
            "class": _text_value(row.get("class")),
            "detected": safe_int(row.get("detected"), 0) or 0,
            "source": _text_value(row.get("source")) or "detect",
            "state": _text_value(row.get("state")) or "active",
            "confidence": safe_float(row.get("confidence"), math.nan),
            "is_first_frame": bool(safe_int(row.get("is_first_frame"), 0)),
            "is_last_frame": bool(safe_int(row.get("is_last_frame"), 0)),
            "area": safe_float(row.get("area"), math.nan),
            "review_large_area": safe_int(row.get("review_large_area"), 0) or 0,
            "review_class_conflict": safe_int(row.get("review_class_conflict"), 0) or 0,
            "review_duplicate_conflict": safe_int(row.get("review_duplicate_conflict"), 0) or 0,
            "manual_identity": _text_value(row.get("manual_identity")),
            "manual_track_role": _text_value(row.get("manual_track_role")),
            "manual_match_status": _text_value(row.get("manual_match_status")),
            "position_source": _text_value(row.get("position_source")),
            "analysis_keep": analysis_keep,
            "x": safe_float(row.get("x"), 0.0),
            "y": safe_float(row.get("y"), 0.0),
            "w": safe_float(row.get("w"), 0.0),
            "h": safe_float(row.get("h"), 0.0),
            "x1": round(safe_float(row.get("x1"), 0.0)),
            "y1": round(safe_float(row.get("y1"), 0.0)),
            "x2": round(safe_float(row.get("x2"), 0.0)),
            "y2": round(safe_float(row.get("y2"), 0.0)),
        }
        details["data"].append(item)

    for _, details in frame_details.items():
        details["class_counts"] = count_classes(details["data"])
    return frame_details


def render_annotated_frame(
    frame_bgr: np.ndarray,
    frame_id: int,
    frame_details: dict[int, dict[str, Any]],
    video_info: dict[str, Any],
    selected_uid: str | None = None,
    *,
    selected_uids: set[str] | None = None,
    use_grid: bool = True,
    grid_spacing: int = 50,
    area_threshold_mult: float = 2.5,
    show_confidence: bool = True,
    show_ids: bool = True,
    show_manual_overlay: bool = True,
    show_frame_text: bool = True,
    show_analysis_text: bool = True,
    show_scale: bool = True,
    show_motion_indicator: bool = True,
    show_counts: bool = True,
    id_color_map: dict[Any, Any] | None = None,
) -> np.ndarray:
    annotated_frame = frame_bgr.copy()
    selected_uid_set = set(selected_uids or set())
    if selected_uid:
        selected_uid_set.add(str(selected_uid))
    height, width = annotated_frame.shape[:2]
    total_frames = int(video_info.get("total_frames") or 1)
    details = frame_details.get(int(frame_id), {})
    camera_motion = details.get("camera_motion", {}) or {}

    if use_grid:
        _draw_grid(annotated_frame, int(grid_spacing))

    for link in details.get("motion_arrows", []):
        s = link.get("start", (0, 0))
        e = link.get("end", (0, 0))
        cv2.arrowedLine(
            annotated_frame,
            (int(s[0]), int(s[1])),
            (int(e[0]), int(e[1])),
            (255, 0, 0),
            int(link.get("thickness", 1)),
            cv2.LINE_AA,
        )

    for titem in details.get("ignored", []):
        tx, ty, tw, th = int(titem["x"]), int(titem["y"]), int(titem["w"]), int(titem["h"])
        tl = (int(tx - tw / 2), int(ty - th / 2))
        br = (int(tx + tw / 2), int(ty + th / 2))
        cv2.rectangle(annotated_frame, tl, br, (0, 128, 0), 1, cv2.LINE_AA)
        conf_txt = titem.get("confidence", np.nan)
        if conf_txt == conf_txt:
            cv2.putText(annotated_frame, f"{float(conf_txt):.2f}%", (tl[0], max(10, tl[1] - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 128, 0), 1, cv2.LINE_AA)

    frame_bee_areas = [
        float(d.get("area", 0.0))
        for d in details.get("data", [])
        if str(d.get("class", "")) == "bee" and int(d.get("detected", 0)) == 1
    ]
    med_bee_area = np.median(frame_bee_areas) if frame_bee_areas else 0.0
    red_thresh = med_bee_area * float(area_threshold_mult) if med_bee_area > 0 else 0.0

    for item in details.get("data", []):
        x, y, w, h = (round(safe_float(item.get(key), 0.0)) for key in ("x", "y", "w", "h"))
        stable_id = int(item.get("track_id", -1))
        confidence = item.get("confidence", np.nan)
        source_text = str(item.get("source", "")).strip().lower()
        position_source_text = str(item.get("position_source", "")).strip().lower()
        manual_identity_text = str(item.get("manual_identity", "")).strip()
        is_manual_merge_row = source_text == "manual_merge" and manual_identity_text != ""
        is_manual_only_position = is_manual_merge_row and position_source_text not in {"auto", "auto_interp"}
        detected_value = int(item.get("detected", 0))
        if is_manual_only_position:
            detected_value = 0
            confidence = np.nan
        is_last_frame = bool(item.get("is_last_frame", False))
        top_left = (int(x - w / 2), int(y - h / 2))
        bottom_right = (int(x + w / 2), int(y + h / 2))

        row_uid = str(item.get("row_uid", ""))
        if row_uid in selected_uid_set:
            overlay = annotated_frame.copy()
            cv2.rectangle(overlay, top_left, bottom_right, (0, 255, 255), -1, cv2.LINE_AA)
            cv2.addWeighted(overlay, 0.25, annotated_frame, 0.75, 0.0, annotated_frame)

        color = _generate_color(stable_id)
        if id_color_map:
            for key, value in id_color_map.items():
                if safe_int(key, None) == stable_id and isinstance(value, (tuple, list)) and len(value) >= 3:
                    color = (int(value[2]), int(value[1]), int(value[0]))
                    break
        if str(item.get("class", "")) == "hornet":
            box_color = (0, 255, 255)
            thickness = 1
        elif is_manual_merge_row:
            box_color = (0, 255, 0)
            thickness = 1
        else:
            box_color = (255, 0, 0) if detected_value == 0 else (0, 255, 0)
            thickness = 1
            is_large_alert = red_thresh > 0 and detected_value == 1 and float(item.get("area", 0.0)) > red_thresh
            if is_large_alert:
                cv2.rectangle(annotated_frame, top_left, bottom_right, (255, 0, 255), 3, cv2.LINE_AA)

        if (not is_manual_merge_row) and bool(item.get("is_first_frame", False)):
            cv2.rectangle(annotated_frame, top_left, bottom_right, (255, 255, 0), 2, cv2.LINE_AA)
        if (not is_manual_merge_row) and is_last_frame:
            cv2.rectangle(annotated_frame, top_left, bottom_right, (0, 0, 0), 3, cv2.LINE_AA)
        if row_uid in selected_uid_set:
            cv2.rectangle(annotated_frame, top_left, bottom_right, (0, 255, 255), 3, cv2.LINE_AA)
        cv2.rectangle(annotated_frame, top_left, bottom_right, box_color, thickness, cv2.LINE_AA)

        if show_confidence and detected_value == 1 and confidence == confidence:
            cv2.putText(
                annotated_frame,
                f"{float(confidence):.2f}%",
                (top_left[0], top_left[1] - 3),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.4,
                box_color,
                1,
                cv2.LINE_AA,
            )

        if show_ids:
            id_text = display_track_id(stable_id)
            font_scale, id_thickness = _compute_id_font(w)
            text_y = min(height - 5, bottom_right[1] + int(16 * font_scale))
            _put_text_alpha_outline(
                annotated_frame,
                id_text,
                (top_left[0], text_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                float(font_scale),
                color,
                int(id_thickness),
                cv2.LINE_AA,
            )

    final_manual_positions: dict[str, dict[str, Any]] = {}

    def _status_rank(status_text: str) -> int:
        text = str(status_text).strip().lower()
        if text.startswith("matched"):
            return 0
        if text == "manual_hornet":
            return 1
        if text in {"manual_interp_rescue", "manual_bad_match_replaced"}:
            return 2
        if text.startswith("manual_fill"):
            return 3
        return 4

    for item in details.get("data", []):
        if not show_manual_overlay:
            break
        manual_identity = str(item.get("manual_identity", "")).strip()
        if not manual_identity or int(item.get("analysis_keep", 1)) != 1:
            continue
        x_v = safe_int(item.get("x"), None)
        y_v = safe_int(item.get("y"), None)
        if x_v is None or y_v is None:
            continue
        candidate = {
            "x": int(x_v),
            "y": int(y_v),
            "class": str(item.get("class", "")),
            "status": str(item.get("manual_match_status", "")),
            "name": manual_identity,
            "matched": str(item.get("manual_match_status", "")).startswith("matched"),
            "_rank": _status_rank(item.get("manual_match_status", "")),
        }
        prev = final_manual_positions.get(manual_identity)
        if prev is None or int(candidate.get("_rank", 9)) < int(prev.get("_rank", 9)):
            final_manual_positions[manual_identity] = candidate

    for final_pos in sorted(final_manual_positions.values(), key=lambda item: 1 if str(item.get("class", "")) == "bee" else 0):
        pname = str(final_pos.get("name", ""))
        px = int(final_pos.get("x", 0))
        py = int(final_pos.get("y", 0))
        pcls = str(final_pos.get("class", ""))
        if pcls == "hornet":
            cv2.drawMarker(annotated_frame, (px, py), (0, 0, 0), markerType=cv2.MARKER_TILTED_CROSS, markerSize=16, thickness=8, line_type=cv2.LINE_AA)
            cv2.drawMarker(annotated_frame, (px, py), (255, 255, 255), markerType=cv2.MARKER_TILTED_CROSS, markerSize=14, thickness=6, line_type=cv2.LINE_AA)
            cv2.drawMarker(annotated_frame, (px, py), (0, 0, 255), markerType=cv2.MARKER_TILTED_CROSS, markerSize=12, thickness=2, line_type=cv2.LINE_AA)
        else:
            color = _manual_bee_color(pname)
            cv2.circle(annotated_frame, (px, py), 6, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.circle(annotated_frame, (px, py), 5, color, -1, cv2.LINE_AA)
            cv2.circle(annotated_frame, (px, py), 5, (80, 80, 80), 1, cv2.LINE_AA)

    for final_pos in final_manual_positions.values():
        pname = str(final_pos.get("name", ""))
        px = int(final_pos.get("x", 0))
        py = int(final_pos.get("y", 0))
        pstatus = str(final_pos.get("status", ""))
        pcls = str(final_pos.get("class", ""))
        if MANUAL_OVERLAY_LABELS:
            label = pname
            suffix = _manual_status_label(pstatus)
            if pcls == "hornet" and suffix == "hornet":
                suffix = ""
            if suffix:
                label = f"{label}:{suffix}" if label else suffix
            cv2.putText(annotated_frame, label[:34], (px + 9, max(12, py - 7)), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 0, 0), 2, cv2.LINE_AA)
            cv2.putText(annotated_frame, label[:34], (px + 9, max(12, py - 7)), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255) if pcls == "hornet" else (0, 255, 255), 1, cv2.LINE_AA)

    if show_manual_overlay:
        manual_points = details.get("manual_points", [])
    else:
        manual_points = []
    for point in manual_points:
        if int(point.get("raw_visible", 1)) != 1:
            continue
        raw_px = int(point.get("raw_x", point.get("x", 0)))
        raw_py = int(point.get("raw_y", point.get("y", 0)))
        pcls = str(point.get("class", ""))
        marker = cv2.MARKER_TILTED_CROSS if pcls == "hornet" else cv2.MARKER_CROSS
        cv2.drawMarker(annotated_frame, (raw_px, raw_py), (0, 0, 0), markerType=marker, markerSize=10, thickness=2, line_type=cv2.LINE_AA)
        cv2.drawMarker(annotated_frame, (raw_px, raw_py), (255, 255, 255), markerType=marker, markerSize=8, thickness=1, line_type=cv2.LINE_AA)

    offset_label = str(details.get("manual_offset_label", "")).strip()
    frame_label = f"Frame: {frame_id}/{total_frames}"
    if offset_label:
        frame_label = f"{frame_label} {offset_label}"
    if show_frame_text:
        event_labels = frame_marker_labels(frame_id, video_info)
        for event in video_info.get("info_events", []) or []:
            if not isinstance(event, dict):
                continue
            start = safe_int(event.get("start"), None)
            end = safe_int(event.get("end"), None)
            label = event_label(event,video_info)
            if start is None or end is None or not label:
                continue
            lo, hi = sorted((int(start), int(end)))
            if lo <= int(frame_id) <= hi and label not in event_labels:
                event_labels.append(label)
        if event_labels:
            _put_text_alpha_outline(
                annotated_frame,
                ", ".join(event_labels),
                (45, height - 98),
                cv2.FONT_HERSHEY_COMPLEX_SMALL,
                1.15,
                (255, 255, 255),
                2,
                cv2.LINE_AA,
                outline_alpha=0.75,
            )
        _put_text_alpha_outline(
            annotated_frame,
            frame_label,
            (45, height - 60),
            cv2.FONT_HERSHEY_COMPLEX_SMALL,
            1.7,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
            outline_alpha=0.75,
        )

    analysis_start_frame = safe_int(video_info.get("analysis_start_frame"), None)
    analysis_end_frame = safe_int(video_info.get("analysis_end_frame"), None)
    capture_frame = safe_int(video_info.get("capture_frame"), None)
    effective_end = analysis_end_frame if analysis_end_frame and analysis_end_frame > 0 else capture_frame
    analysis_label = ""
    if analysis_start_frame is not None and frame_id < int(analysis_start_frame):
        analysis_label = "Before analysis window"
    elif effective_end is not None and frame_id > int(effective_end):
        analysis_label = "After analysis window"
    if show_analysis_text and analysis_label:
        font = cv2.FONT_HERSHEY_COMPLEX_SMALL
        scale = 1.0
        thickness = 2
        text_size = cv2.getTextSize(analysis_label, font, scale, thickness)[0]
        x_mid = int(max(5, (width - text_size[0]) / 2))
        y_mid = height - 28
        cv2.putText(annotated_frame, analysis_label, (x_mid, y_mid), font, scale, (0, 0, 0), thickness + 2, cv2.LINE_AA)
        cv2.putText(annotated_frame, analysis_label, (x_mid, y_mid), font, scale, (255, 255, 255), thickness, cv2.LINE_AA)

    if show_scale:
        _draw_scale_bar(annotated_frame, video_info)
    if show_motion_indicator:
        _draw_camera_motion_indicator(annotated_frame, camera_motion, width, height)

    if show_counts:
        text = format_class_counts(details_class_counts(details), (video_info.get('hud') or {}).get('counts'))
        text_size = cv2.getTextSize(text, cv2.FONT_HERSHEY_COMPLEX_SMALL, 1.7, 2)[0]
        _put_text_alpha_outline(
            annotated_frame, text, (width - text_size[0] - 15, height - 66),
            cv2.FONT_HERSHEY_COMPLEX_SMALL, 1.7, (255, 255, 255), 2, cv2.LINE_AA,
            outline_alpha=0.75,
        )
    return annotated_frame


def track_color(track_id: Any) -> tuple[int, int, int]:
    return _generate_color(safe_int(track_id, -1))


def draw_trajectory_trails(
    frame_bgr: np.ndarray,
    df: pd.DataFrame,
    frame_id: int,
    track_ids: set[int],
    *,
    show_before: bool = False,
    show_after: bool = False,
    max_frame_distance: int = 120,
) -> np.ndarray:
    if df is None or df.empty or not track_ids or (not show_before and not show_after):
        return frame_bgr
    out = frame_bgr.copy()
    frame_numeric = pd.to_numeric(df.get("frame"), errors="coerce")
    track_numeric = pd.to_numeric(df.get("track_id"), errors="coerce")
    for tid in sorted(track_ids):
        rows = df[track_numeric.eq(int(tid))].copy()
        if rows.empty:
            continue
        rows["_frame_numeric"] = pd.to_numeric(rows["frame"], errors="coerce")
        rows = rows.sort_values("_frame_numeric")
        color = track_color(tid)
        points: list[tuple[int, int, int]] = []
        for _, row in rows.iterrows():
            f = safe_int(row.get("frame"), None)
            x = safe_int(row.get("x"), None)
            y = safe_int(row.get("y"), None)
            if f is None or x is None or y is None:
                continue
            if f < frame_id and not show_before:
                continue
            if f > frame_id and not show_after:
                continue
            if f == frame_id:
                continue
            dist = abs(int(f) - int(frame_id))
            if dist > max_frame_distance:
                continue
            points.append((int(f), int(x), int(y)))
        if not points:
            continue
        points = sorted(points, key=lambda item: item[0])
        for idx in range(1, len(points)):
            f1, x1, y1 = points[idx - 1]
            f2, x2, y2 = points[idx]
            if (f1 < frame_id and f2 < frame_id) or (f1 > frame_id and f2 > frame_id):
                dist = min(abs(f1 - frame_id), abs(f2 - frame_id))
                closeness = max(0.05, 1.0 - dist / float(max_frame_distance + 1))
                alpha = 0.04 + 0.72 * (closeness ** 1.5)
                thickness = 1 if closeness < 0.65 else 2
                overlay = out.copy()
                if f1 > frame_id and f2 > frame_id:
                    seg_len = max(1.0, math.hypot(x2 - x1, y2 - y1))
                    steps = max(2, int(seg_len // 12))
                    for step in range(0, steps + 1, 2):
                        t = step / float(steps)
                        px = int(round(x1 + (x2 - x1) * t))
                        py = int(round(y1 + (y2 - y1) * t))
                    cv2.circle(overlay, (px, py), thickness, color, -1, cv2.LINE_AA)
                else:
                    cv2.line(overlay, (x1, y1), (x2, y2), color, thickness, cv2.LINE_AA)
                cv2.addWeighted(overlay, alpha, out, 1.0 - alpha, 0.0, out)
        for f, x, y in points:
            dist = abs(f - frame_id)
            closeness = max(0.05, 1.0 - dist / float(max_frame_distance + 1))
            overlay = out.copy()
            cv2.circle(overlay, (x, y), 1 if closeness < 0.7 else 2, color, -1, cv2.LINE_AA)
            point_alpha = 0.05 + 0.60 * (closeness ** 1.5)
            cv2.addWeighted(overlay, point_alpha, out, 1.0 - point_alpha, 0.0, out)
    return out


def _rgb_to_bgr(color: Any, default: tuple[int, int, int] = (255, 255, 0)) -> tuple[int, int, int]:
    if isinstance(color, (tuple, list)) and len(color) >= 3:
        rgb = (int(color[0]), int(color[1]), int(color[2]))
    else:
        rgb = default
    return (rgb[2], rgb[1], rgb[0])


def _interpolate_rgb(start: tuple[int, int, int], end: tuple[int, int, int], ratio: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, float(ratio)))
    return tuple(int(round(int(start[i]) + (int(end[i]) - int(start[i])) * t)) for i in range(3))


def _rgb_with_hsv_offset(rgb: tuple[int, int, int], sat_delta: int, val_delta: int) -> tuple[int, int, int]:
    pixel = np.array([[[int(rgb[0]), int(rgb[1]), int(rgb[2])]]], dtype=np.uint8)
    hsv = cv2.cvtColor(pixel, cv2.COLOR_RGB2HSV).astype(np.int16)
    hsv[0, 0, 1] = max(0, min(255, int(hsv[0, 0, 1]) + int(sat_delta)))
    hsv[0, 0, 2] = max(0, min(255, int(hsv[0, 0, 2]) + int(val_delta)))
    out = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2RGB)[0, 0]
    return int(out[0]), int(out[1]), int(out[2])


def _configured_trail_rgb(tid: int, ratio: float, total_ids: int, mode_options: dict[str, Any], id_colors: dict[Any, Any] | None = None) -> tuple[int, int, int]:
    if not bool(mode_options.get("uniform_colors", False)):
        base_rgb: tuple[int, int, int] | None = None
        if id_colors and int(tid) in {safe_int(key, None) for key in id_colors.keys()}:
            for key, value in id_colors.items():
                if safe_int(key, None) == int(tid) and isinstance(value, (tuple, list)) and len(value) >= 3:
                    base_rgb = (int(value[0]), int(value[1]), int(value[2]))
                    break
        if base_rgb is None:
            bgr = track_color(tid)
            base_rgb = (int(bgr[2]), int(bgr[1]), int(bgr[0]))
        far_rgb = _rgb_with_hsv_offset(
            base_rgb,
            safe_int(mode_options.get("far_hsv_s"), 0) or 0,
            safe_int(mode_options.get("far_hsv_v"), 0) or 0,
        )
        return _interpolate_rgb(base_rgb, far_rgb, ratio)
    start = mode_options.get("start_color", (255, 255, 0))
    end = mode_options.get("end_color", (255, 255, 0))
    if not isinstance(start, (tuple, list)) or len(start) < 3:
        start = (255, 255, 0)
    if not isinstance(end, (tuple, list)) or len(end) < 3:
        end = start
    return _interpolate_rgb(tuple(int(start[i]) for i in range(3)), tuple(int(end[i]) for i in range(3)), ratio)


def _draw_cv_line_styled(image, p1, p2, color, thickness, style, *, offset=0., coverage_mask=None):
    for a, b, radius, circle in _styled_line_fragments(p1, p2, thickness, style, offset=offset):
        a, b = tuple(round(v) for v in a), tuple(round(v) for v in b)
        if circle:
            radius = max(1, round(radius))
            cv2.circle(image, a, radius, color, -1, cv2.LINE_AA)
            if coverage_mask is not None:
                cv2.circle(coverage_mask, a, radius, 255, -1, cv2.LINE_AA)
        else:
            cv2.line(image, a, b, color, thickness, cv2.LINE_AA)
            if coverage_mask is not None:
                cv2.line(coverage_mask, a, b, 255, thickness, cv2.LINE_AA)


def _styled_line_fragments(
    p1: tuple[int, int],
    p2: tuple[int, int],
    thickness: int,
    style: str,
    *, offset: float = 0.,
) -> list[tuple[tuple[float, float], tuple[float, float], float, bool]]:
    """Return solid line/circle fragments approximating the supported trail styles.

    The CPU renderer delegates the styling to OpenCV. The CUDA raster path needs
    explicit primitives, so this produces line capsules and dot circles while
    preserving the same high-level spacing choices as `_draw_cv_line_styled`.
    """
    style = str(style or "solid").lower()
    x1, y1 = float(p1[0]), float(p1[1])
    x2, y2 = float(p2[0]), float(p2[1])
    dx = x2 - x1
    dy = y2 - y1
    length = max(1e-9, math.hypot(dx, dy))
    fragments: list[tuple[tuple[float, float], tuple[float, float], float, bool]] = []
    if "wave" in style or "wavy" in style:
        points = wave_points((x1,y1),(x2,y2),thickness,offset)
        return [(tuple(a),tuple(b),max(.5,thickness/2),False) for a,b in zip(points[:-1],points[1:])]
    if "dot" in style:
        position = (-offset) % 16.
        while position <= length:
            point = (x1+dx*position/length,y1+dy*position/length)
            fragments.append((point,point,max(1.,float(thickness)),True))
            position += 16.
        return fragments
    if "dash" in style:
        position = -(offset % 24.)
        while position < length:
            start,end = max(0.,position),min(length,position+12.)
            if start < end:
                a = (x1+dx*start/length,y1+dy*start/length)
                b = (x1+dx*end/length,y1+dy*end/length)
                fragments.append((a,b,max(.5,float(thickness)/2),False))
            position += 24.
        return fragments
    fragments.append(((x1, y1), (x2, y2), max(0.5, float(thickness) / 2.0), False))
    return fragments


def _smooth_cv_points(points: list[tuple[int, int, int]]) -> list[tuple[float, float, float]]:
    points = sorted(points, key=lambda item: item[0])
    if len(points) < 3:
        return [(float(f), float(x), float(y)) for f, x, y in points]
    smoothed: list[tuple[float, float, float]] = []
    for idx in range(len(points) - 1):
        p0 = points[max(0, idx - 1)]
        p1 = points[idx]
        p2 = points[idx + 1]
        p3 = points[min(len(points) - 1, idx + 2)]
        steps = max(3, min(10, int(abs(p2[0] - p1[0]))))
        for step in range(steps):
            t = step / float(steps)
            t2 = t * t
            t3 = t2 * t
            f = float(p1[0]) + (float(p2[0]) - float(p1[0])) * t
            x = 0.5 * (2 * p1[1] + (-p0[1] + p2[1]) * t + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2 + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3)
            y = 0.5 * (2 * p1[2] + (-p0[2] + p2[2]) * t + (2 * p0[2] - 5 * p1[2] + 4 * p2[2] - p3[2]) * t2 + (-p0[2] + 3 * p1[2] - 3 * p2[2] + p3[2]) * t3)
            smoothed.append((f, x, y))
    smoothed.append((float(points[-1][0]), float(points[-1][1]), float(points[-1][2])))
    return smoothed


def _manual_trail_group_gap(points: list[tuple[int, int, int]]) -> int:
    """Infer the normal tracker sampling gap after fps remapping.

    Manual tracker data may legitimately land every 2/5/etc. video frames when
    tracker FPS differs from video FPS. Treat that regular spacing as
    contiguous for trails, while preserving true missing-data gaps.
    """
    ordered = sorted({int(point[0]) for point in points})
    if len(ordered) < 2:
        return 1
    diffs = [right - left for left, right in zip(ordered[:-1], ordered[1:]) if right > left]
    if not diffs:
        return 1
    normal_gap = float(np.median(np.asarray(diffs, dtype=np.float32)))
    if not math.isfinite(normal_gap) or normal_gap <= 1:
        return 1
    return max(1, int(math.ceil(normal_gap * 1.75)))


def _contiguous_frame_point_groups(points: list[tuple[int, int, int]], *, max_gap_frames: int = 1) -> list[list[tuple[int, int, int]]]:
    groups: list[list[tuple[int, int, int]]] = []
    current: list[tuple[int, int, int]] = []
    last_frame: int | None = None
    for frame, x, y in sorted(points, key=lambda item: item[0]):
        frame_i = int(frame)
        if last_frame is not None and frame_i - last_frame > max(1, int(max_gap_frames)) and current:
            groups.append(current)
            current = []
        current.append((frame_i, int(x), int(y)))
        last_frame = frame_i
    if current:
        groups.append(current)
    return groups


def _trail_segment_table_from_smoothed_groups(
    smoothed_groups: list[list[tuple[float, float, float]]],
) -> dict[str, np.ndarray]:
    """Flatten smoothed trail groups so per-frame filtering is vectorized."""
    f1: list[float] = []
    f2: list[float] = []
    x1: list[float] = []
    y1: list[float] = []
    x2: list[float] = []
    y2: list[float] = []
    for group in smoothed_groups:
        if len(group) < 2:
            continue
        for left, right in zip(group[:-1], group[1:]):
            f1.append(float(left[0]))
            x1.append(float(left[1]))
            y1.append(float(left[2]))
            f2.append(float(right[0]))
            x2.append(float(right[1]))
            y2.append(float(right[2]))
    f1_array = np.asarray(f1, dtype=np.float32)
    f2_array = np.asarray(f2, dtype=np.float32)
    return {
        "f1": f1_array,
        "f2": f2_array,
        "x1": np.asarray(x1, dtype=np.float32),
        "y1": np.asarray(y1, dtype=np.float32),
        "x2": np.asarray(x2, dtype=np.float32),
        "y2": np.asarray(y2, dtype=np.float32),
        "near_before": np.maximum(f1_array, f2_array),
        "near_after": np.minimum(f1_array, f2_array),
        "segment_min": np.minimum(f1_array, f2_array),
        "segment_max": np.maximum(f1_array, f2_array),
        "offsets": segment_offsets(np.column_stack((x1,y1,x2,y2))),
    }


def _append_dynamic_trails_from_segment_table(
    dynamic_trails: list[dict[str, Any]],
    table: dict[str, np.ndarray] | None,
    *,
    track_key: Any,
    frame_id: int,
    mode: str,
    mode_options: dict[str, Any],
    max_distance: int | None,
    first_frame: int | None,
    last_frame: int | None,
    color_fn: Callable[[float], tuple[int, int, int]],
) -> None:
    if not table:
        return
    f1 = table.get("f1")
    f2 = table.get("f2")
    if f1 is None or f2 is None or len(f1) == 0:
        return
    current = float(frame_id)
    seg_near = table.get("near_before" if mode == "before" else "near_after")
    if seg_near is None:
        seg_near = np.maximum(f1, f2) if mode == "before" else np.minimum(f1, f2)
    if mode == "before":
        lower = current - float(max_distance) if max_distance is not None and int(max_distance) > 0 else -np.inf
        left = int(np.searchsorted(seg_near, lower, side="left"))
        right = int(np.searchsorted(seg_near, current, side="right"))
    else:
        upper = current + float(max_distance) if max_distance is not None and int(max_distance) > 0 else np.inf
        left = int(np.searchsorted(seg_near, current, side="left"))
        right = int(np.searchsorted(seg_near, upper, side="right"))
    denom = trail_fade_distance(current, mode, (first_frame or current, last_frame or current),
                                max_distance if max_distance and max_distance > 0 else None,
                                mode_options.get('far_at'))
    if left >= right:
        return
    idxs = np.arange(left, right, dtype=np.intp)
    ranges = mode_options.get('frame_ranges', ())
    if ranges:
        visible = np.zeros(len(idxs), dtype=bool)
        for a,b in ranges:
            visible |= (np.minimum(f1[idxs], f2[idxs]) >= a) & (np.maximum(f1[idxs], f2[idxs]) <= b)
        idxs = idxs[visible]
        if not len(idxs):
            return
    selected_near = seg_near[idxs]
    ratios = np.clip(
        (current - selected_near) / denom if mode == "before" else (selected_near - current) / denom,
        0.0,
        1.0,
    )
    x1 = table.get("x1")
    y1 = table.get("y1")
    x2 = table.get("x2")
    y2 = table.get("y2")
    if x1 is None or y1 is None or x2 is None or y2 is None:
        return
    start_alpha = safe_float(mode_options.get("start_alpha", 150), 150.0)
    end_alpha = safe_float(mode_options.get("end_alpha", max(1.0, start_alpha / 4.0)), max(1.0, start_alpha / 4.0))
    start_width = safe_float(mode_options.get("start_width", 2), 2.0)
    end_width = safe_float(mode_options.get("end_width", 1), 1.0)
    alphas = np.rint(start_alpha + (end_alpha - start_alpha) * ratios).astype(np.int16)
    widths = np.asarray(start_width + (end_width - start_width) * ratios, dtype=np.float32)
    style = str(mode_options.get("style", "solid"))
    for local_pos, seg_idx in enumerate(idxs.tolist()):
        thickness = float(widths[local_pos])
        if thickness <= 0:
            continue
        dynamic_trails.append(
            {
                "track_id": track_key,
                "points": [(float(x1[seg_idx]), float(y1[seg_idx])), (float(x2[seg_idx]), float(y2[seg_idx]))],
                "alpha": max(1, int(alphas[local_pos])),
                "thickness": thickness,
                "color": color_fn(float(ratios[local_pos])),
                "style": style,
                "offset": float(table["offsets"][seg_idx]),
                "dotted": mode == "after",
            }
        )


def prepare_configured_trail_options(df: pd.DataFrame, options: dict[str, Any] | None) -> dict[str, Any] | None:
    if not options:
        return options
    prepared = dict(options)
    camera_motion = prepared.get('camera_motion')
    if "alpha_bucket_step" in prepared:
        set_trail_alpha_bucket_step(prepared.get("alpha_bucket_step"))
    before_ids_raw = prepared.get("before_ids", prepared.get("track_ids", set()))
    after_ids_raw = prepared.get("after_ids", prepared.get("track_ids", set()))
    raw_ids = set(before_ids_raw) | set(after_ids_raw)
    track_ids = {safe_int(tid, None) for tid in raw_ids}
    track_ids = {int(tid) for tid in track_ids if tid is not None}
    track_points: dict[int, list[tuple[int, int, int]]] = {}
    smoothed_points: dict[int, list[tuple[float, float, float]]] = {}
    track_smoothed_groups: dict[int, list[list[tuple[float, float, float]]]] = {}
    track_segment_tables: dict[int, dict[str, np.ndarray]] = {}
    manual_points: dict[str, list[tuple[int, int, int]]] = {}
    manual_smoothed_points: dict[str, list[list[tuple[float, float, float]]]] = {}
    manual_segment_tables: dict[str, dict[str, np.ndarray]] = {}
    span_values: list[int] = []
    if df is not None and not df.empty and track_ids:
        frame_numeric = pd.to_numeric(df.get("frame"), errors="coerce")
        track_numeric = pd.to_numeric(df.get("track_id"), errors="coerce")
        keep = pd.Series(True, index=df.index)
        if "analysis_keep" in df.columns:
            keep = pd.to_numeric(df["analysis_keep"], errors="coerce").fillna(1).astype(int).eq(1)
        for tid in sorted(track_ids):
            rows = df[keep & track_numeric.eq(int(tid))].copy()
            if rows.empty:
                continue
            rows["_frame_numeric"] = pd.to_numeric(rows["frame"], errors="coerce")
            rows = rows.sort_values("_frame_numeric")
            points: list[tuple[int, int, int]] = []
            for _, row in rows.iterrows():
                f = safe_int(row.get("frame"), None)
                x = safe_int(row.get("x"), None)
                y = safe_int(row.get("y"), None)
                if f is None or x is None or y is None:
                    continue
                points.append((int(f), int(x), int(y)))
                span_values.append(int(f))
            if points:
                if camera_motion is not None:
                    points = camera_motion.reference_points(points)
                track_points[int(tid)] = points
                smoothed_points[int(tid)] = _smooth_cv_points(points)
                smoothed_groups = [
                    _smooth_cv_points(group)
                    for group in _contiguous_frame_point_groups(points)
                    if len(group) >= 2
                ]
                track_smoothed_groups[int(tid)] = smoothed_groups
                track_segment_tables[int(tid)] = _trail_segment_table_from_smoothed_groups(smoothed_groups)
    for name, raw_points in dict(prepared.get("manual_trail_points", {}) or {}).items():
        points = []
        for entry in raw_points or []:
            if not isinstance(entry, (tuple, list)) or len(entry) < 3:
                continue
            f = safe_int(entry[0], None)
            x = safe_int(entry[1], None)
            y = safe_int(entry[2], None)
            if f is None or x is None or y is None:
                continue
            points.append((int(f), int(x), int(y)))
            span_values.append(int(f))
        if points:
            key = str(name)
            points = sorted(points, key=lambda item: item[0])
            if camera_motion is not None:
                points = camera_motion.reference_points(points)
            manual_points[key] = points
            manual_gap = _manual_trail_group_gap(points)
            manual_smoothed_points[key] = [
                _smooth_cv_points(group)
                for group in _contiguous_frame_point_groups(points, max_gap_frames=manual_gap)
                if group
            ]
            manual_segment_tables[key] = _trail_segment_table_from_smoothed_groups(manual_smoothed_points[key])
    prepared["_trail_cache"] = {
        "track_points": track_points,
        "smoothed_points": smoothed_points,
        "track_smoothed_groups": track_smoothed_groups,
        "track_segment_tables": track_segment_tables,
        "manual_points": manual_points,
        "manual_smoothed_points": manual_smoothed_points,
        "manual_segment_tables": manual_segment_tables,
        "span_values": span_values,
    }
    mode_bounds = {}
    for mode in ('before', 'after'):
        ranges = prepared.get(mode, {}).get('frame_ranges') or None
        ids = prepared.get(mode+'_ids', prepared.get('track_ids', ()))
        names = prepared.get('manual_'+mode+'_names', ())
        sources = [(table['f1'], table['f2'], ranges) for tables, keys in
                   ((track_segment_tables, ids), (manual_segment_tables, names))
                   for key in keys if (table := tables.get(key))]
        mode_bounds[mode] = shared_frame_bounds(sources)
    prepared['_trail_cache']['mode_bounds'] = mode_bounds
    return prepared


def _filter_trail_groups(groups, ranges):
    if not ranges:
        return groups
    return [[point for point in group if a <= float(point[0]) <= b]
            for group in groups for a,b in ranges]


def prepare_simple_trail_overlays(options: dict[str, Any] | None, width: int, height: int) -> dict[str, Any] | None:
    if not options or options.get('camera_motion') is not None:
        return options
    cache = options.get("_trail_cache") if isinstance(options, dict) else None
    if not cache:
        return options
    prepared = dict(options)
    simple_cache: dict[str, dict[str, Any]] = {}
    id_colors = prepared.get("id_colors", {})
    manual_colors = prepared.get("manual_colors", {}) or {}
    use_gpu_raster = bool(prepared.get("gpu_rasterize", False))
    render_workers = max(1, safe_int(prepared.get("render_workers"), 1) or 1)
    for mode in ["before", "after"]:
        mode_options = dict(prepared.get(mode, {}))
        if not bool(mode_options.get("simple", False)):
            continue
        enabled = bool(prepared.get(f"show_{mode}", False))
        if not enabled:
            continue
        mode_ids_raw = prepared.get(f"{mode}_ids", prepared.get("track_ids", set()))
        mode_ids = {safe_int(tid, None) for tid in mode_ids_raw}
        mode_ids = {int(tid) for tid in mode_ids if tid is not None}
        manual_names = {str(name) for name in (prepared.get(f"manual_{mode}_names", set()) or set())}
        if not mode_ids and not manual_names:
            continue
        simple_segments: list[dict[str, Any]] = []
        total_ids = len(mode_ids)
        thickness = max(1, int(round(safe_float(mode_options.get("start_width", 2), 2.0))))
        style = str(mode_options.get("style", "solid"))
        alpha_key = max(1, min(255, int(round(safe_float(mode_options.get("start_alpha", 150), 150.0)))))
        for tid in sorted(mode_ids):
            source_groups = [
                _smooth_cv_points(group)
                for group in _contiguous_frame_point_groups(cache.get("track_points", {}).get(int(tid), []))
                if len(group) >= 2
            ]
            if not source_groups:
                continue
            color = _configured_trail_rgb(tid, 0.0, total_ids, mode_options, id_colors)
            source_groups = _filter_trail_groups(source_groups, mode_options.get('frame_ranges', ()))
            for source_points in source_groups:
                if len(source_points) < 2:
                    continue
                simple_segments.append(
                    {
                        "track_id": tid,
                        "points": [(int(round(point[1])), int(round(point[2]))) for point in source_points],
                        "alpha": alpha_key,
                        "thickness": thickness,
                        "color": color,
                        "style": style,
                    }
                )
        for name in sorted(manual_names):
            source_groups = cache.get("manual_smoothed_points", {}).get(str(name), [])
            source_groups = _filter_trail_groups(source_groups, mode_options.get('frame_ranges', ()))
            if not source_groups:
                continue
            if bool(mode_options.get("uniform_colors", False)):
                color = mode_options.get("start_color", (255, 255, 0))
            else:
                color = manual_colors.get(str(name), (255, 255, 0))
            for source_points in source_groups:
                if len(source_points) < 2:
                    continue
                simple_segments.append(
                    {
                        "track_id": str(name),
                        "points": [(int(round(point[1])), int(round(point[2]))) for point in source_points],
                        "alpha": alpha_key,
                        "thickness": thickness,
                        "color": color,
                        "style": style,
                    }
                )
        if not simple_segments:
            continue
        layers = rasterize_vector_trails_to_layers(
            (int(height), int(width), 3),
            simple_segments,
            workers=render_workers,
            use_gpu_raster=use_gpu_raster,
        )
        if layers:
            simple_cache[mode] = {"layers": layers}
    prepared["_simple_trail_overlay_cache"] = simple_cache
    return prepared


def _cuda_blend_masked_overlay(frame: np.ndarray, overlay: np.ndarray, mask: np.ndarray, alpha: float) -> None:
    try:
        import torch
        _configure_torch_cuda_runtime(torch)
        if torch.cuda.is_available():
            device = torch.device("cuda:0")
            with torch.inference_mode():
                frame_t = torch.as_tensor(frame, device=device, dtype=torch.float32)
                overlay_t = torch.as_tensor(overlay, device=device, dtype=torch.float32)
                mask_alpha_t = torch.as_tensor(mask, device=device, dtype=torch.float32).div_(255.0).mul_(float(max(0.0, min(1.0, alpha))))
                out_t = overlay_t.mul(mask_alpha_t.unsqueeze(-1)).add(frame_t.mul(1.0 - mask_alpha_t.unsqueeze(-1)))
                frame[:] = out_t.clamp_(0, 255).to(torch.uint8).cpu().numpy()
                return
    except Exception:
        pass
    cuda = getattr(cv2, "cuda", None)
    cv2_error = ""
    if cuda is not None and hasattr(cv2, "cuda_GpuMat"):
        try:
            device_count = int(cuda.getCudaEnabledDeviceCount())
            if device_count > 0 and hasattr(cuda, "addWeighted"):
                gpu_frame = cv2.cuda_GpuMat()
                gpu_overlay = cv2.cuda_GpuMat()
                gpu_mask = cv2.cuda_GpuMat()
                gpu_frame.upload(frame)
                gpu_overlay.upload(overlay)
                gpu_mask.upload(mask)
                blended = cuda.addWeighted(gpu_overlay, float(alpha), gpu_frame, 1.0 - float(alpha), 0.0)
                blended.copyTo(gpu_frame, gpu_mask)
                frame[:] = gpu_frame.download()
                return
            cv2_error = f"OpenCV CUDA unavailable for blending: devices={device_count}, addWeighted={hasattr(cuda, 'addWeighted')}"
        except Exception as exc:
            cv2_error = f"OpenCV CUDA blending failed: {exc}"
    else:
        cv2_error = "OpenCV CUDA API is unavailable."

    try:
        import torch
    except Exception as exc:
        raise RuntimeError(f"GPU overlay requested, but neither OpenCV CUDA nor PyTorch CUDA is usable. {cv2_error}; torch import failed: {exc}") from exc
    try:
        _configure_torch_cuda_runtime(torch)
        if not torch.cuda.is_available():
            raise RuntimeError("torch.cuda.is_available() is false")
        device = torch.device("cuda:0")
        frame_t = torch.as_tensor(frame, device=device, dtype=torch.float32)
        overlay_t = torch.as_tensor(overlay, device=device, dtype=torch.float32)
        mask_alpha_t = torch.as_tensor(mask, device=device, dtype=torch.float32).div_(255.0).mul_(float(max(0.0, min(1.0, alpha))))
        out_t = overlay_t.mul(mask_alpha_t.unsqueeze(-1)).add(frame_t.mul(1.0 - mask_alpha_t.unsqueeze(-1)))
        frame[:] = out_t.clamp_(0, 255).to(torch.uint8).cpu().numpy()
    except Exception as exc:
        raise RuntimeError(f"GPU overlay blending failed. {cv2_error}; PyTorch CUDA failed: {exc}") from exc


def _torch_cuda_blend_layer_batch(frame: np.ndarray, entries: list[tuple[np.ndarray, np.ndarray, float]]) -> None:
    """Blend many overlay/mask layers with one base-frame upload and one download."""
    try:
        import torch
    except Exception as exc:
        raise RuntimeError(f"PyTorch import failed: {exc}") from exc
    _configure_torch_cuda_runtime(torch)
    if not torch.cuda.is_available():
        raise RuntimeError("torch.cuda.is_available() is false")
    valid_entries: list[tuple[np.ndarray, np.ndarray, float]] = []
    for overlay, mask, alpha in entries:
        if overlay is None or mask is None:
            continue
        if overlay.shape[:2] != frame.shape[:2] or mask.shape[:2] != frame.shape[:2]:
            continue
        alpha_clamped = float(max(0.0, min(1.0, alpha)))
        if alpha_clamped <= 0.0 or not np.any(mask):
            continue
        valid_entries.append((np.ascontiguousarray(overlay), np.ascontiguousarray(mask), alpha_clamped))
    if not valid_entries:
        return
    device = torch.device("cuda:0")

    def layer_cache_key(overlay_np: np.ndarray, mask_np: np.ndarray, alpha: float) -> tuple[Any, ...]:
        overlay_ptr = int(overlay_np.__array_interface__.get("data", (0,))[0])
        mask_ptr = int(mask_np.__array_interface__.get("data", (0,))[0])
        return (
            overlay_ptr,
            mask_ptr,
            tuple(overlay_np.shape),
            tuple(mask_np.shape),
            str(overlay_np.dtype),
            str(mask_np.dtype),
            int(round(float(alpha) * 255.0)),
        )

    def gpu_layer_tensors(overlay_np: np.ndarray, mask_np: np.ndarray, alpha: float) -> tuple[Any, Any]:
        if GPU_LAYER_TENSOR_CACHE_LIMIT <= 0:
            overlay_t = torch.from_numpy(overlay_np).to(device=device, dtype=torch.float32)
            mask_alpha_t = torch.from_numpy(mask_np).to(device=device, dtype=torch.float32).div_(255.0).mul_(alpha)
            return overlay_t, mask_alpha_t
        key = layer_cache_key(overlay_np, mask_np, alpha)
        with _GPU_LAYER_TENSOR_CACHE_LOCK:
            cached = _GPU_LAYER_TENSOR_CACHE.get(key)
            if cached is not None:
                _GPU_LAYER_TENSOR_CACHE.move_to_end(key)
                return cached
        overlay_t = torch.from_numpy(overlay_np).to(device=device, dtype=torch.float32)
        mask_alpha_t = torch.from_numpy(mask_np).to(device=device, dtype=torch.float32).div_(255.0).mul_(alpha)
        with _GPU_LAYER_TENSOR_CACHE_LOCK:
            cached = _GPU_LAYER_TENSOR_CACHE.get(key)
            if cached is not None:
                _GPU_LAYER_TENSOR_CACHE.move_to_end(key)
                return cached
            _GPU_LAYER_TENSOR_CACHE[key] = (overlay_t, mask_alpha_t)
            while len(_GPU_LAYER_TENSOR_CACHE) > GPU_LAYER_TENSOR_CACHE_LIMIT:
                _GPU_LAYER_TENSOR_CACHE.popitem(last=False)
        return overlay_t, mask_alpha_t

    try:
        with torch.inference_mode():
            frame_t = torch.from_numpy(np.ascontiguousarray(frame)).to(device=device, dtype=torch.float32)
            for overlay_np, mask_np, alpha in valid_entries:
                overlay_t, mask_alpha_t = gpu_layer_tensors(overlay_np, mask_np, alpha)
                frame_t = overlay_t.mul(mask_alpha_t.unsqueeze(-1)).add(frame_t.mul(1.0 - mask_alpha_t.unsqueeze(-1)))
            frame[:] = frame_t.clamp_(0, 255).to(dtype=torch.uint8).cpu().numpy()
    except Exception as exc:
        raise RuntimeError(f"batched PyTorch CUDA overlay blending failed: {exc}") from exc


def _blend_masked_overlay(frame: np.ndarray, overlay: np.ndarray, mask: np.ndarray, alpha: float, *, use_gpu: bool = False) -> None:
    if overlay.shape[:2] != frame.shape[:2] or mask.shape[:2] != frame.shape[:2]:
        return
    if use_gpu:
        _cuda_blend_masked_overlay(frame, overlay, mask, alpha)
        return
    alpha = float(max(0.0, min(1.0, alpha)))
    if alpha == 0.0:
        return
    x, y, width, height = cv2.boundingRect(mask)
    if width == 0 or height == 0:
        return
    region = np.s_[y:y + height, x:x + width]
    pixels, colors, coverage = frame[region], overlay[region], mask[region]
    # Narrow strokes often cross the entire canvas but touch few of its pixels.
    if cv2.countNonZero(coverage) * 4 < width * height:
        indexes = cv2.findNonZero(coverage).reshape(-1, 2)
        cols, rows = indexes.T
        weights = (coverage[rows, cols].astype(np.float32) / 255.0 * alpha)[:, None]
        blended = colors[rows, cols] * weights + pixels[rows, cols] * (1.0 - weights)
        pixels[rows, cols] = np.clip(blended, 0, 255).astype(np.uint8)
    else:
        weights = (coverage.astype(np.float32) / 255.0 * alpha)[..., None]
        pixels[:] = np.clip(colors * weights + pixels * (1.0 - weights), 0, 255).astype(np.uint8)


def _blend_gpu_layer_entries(frame: np.ndarray, entries: list[tuple[np.ndarray, np.ndarray, float]]) -> None:
    valid_entries: list[tuple[np.ndarray, np.ndarray, float]] = []
    for overlay, mask, alpha in entries:
        if overlay is None or mask is None:
            continue
        if overlay.shape[:2] != frame.shape[:2] or mask.shape[:2] != frame.shape[:2]:
            continue
        alpha_clamped = float(max(0.0, min(1.0, alpha)))
        if alpha_clamped <= 0.0 or not np.any(mask):
            continue
        valid_entries.append((overlay, mask, alpha_clamped))
    if not valid_entries:
        return
    try:
        _torch_cuda_blend_layer_batch(frame, valid_entries)
        return
    except RuntimeError as batch_exc:
        try:
            for overlay, mask, alpha in valid_entries:
                _cuda_blend_masked_overlay(frame, overlay, mask, alpha)
            return
        except RuntimeError as per_layer_exc:
            raise RuntimeError(
                f"GPU overlay requested, but batched and per-layer GPU blending both failed. "
                f"Batch error: {batch_exc}; per-layer error: {per_layer_exc}"
            ) from per_layer_exc


def _trail_layer(
    layers: dict[int, dict[str, np.ndarray]],
    frame_shape: tuple[int, ...],
    alpha: float,
) -> tuple[np.ndarray, np.ndarray, int]:
    alpha_key = int(round(max(0.0, min(1.0, float(alpha))) * 255.0))
    if alpha_key <= 0:
        alpha_key = 1
    step = max(1, int(TRAIL_ALPHA_BUCKET_STEP))
    alpha_key = max(1, min(255, int(round(alpha_key / float(step)) * step)))
    entry = layers.get(alpha_key)
    if entry is None:
        h, w = int(frame_shape[0]), int(frame_shape[1])
        entry = {
            "overlay": np.zeros((h, w, 3), dtype=np.uint8),
            "mask": np.zeros((h, w), dtype=np.uint8),
        }
        layers[alpha_key] = entry
    return entry["overlay"], entry["mask"], alpha_key


def _blend_trail_layers(frame: np.ndarray, layers: dict[int, dict[str, np.ndarray]], *, use_gpu: bool = False) -> None:
    if use_gpu:
        entries: list[tuple[np.ndarray, np.ndarray, float]] = []
        for alpha_key in sorted(layers):
            entry = layers[alpha_key]
            entries.append((entry["overlay"], entry["mask"], float(alpha_key) / 255.0))
        _blend_gpu_layer_entries(frame, entries)
        return
    for alpha_key in sorted(layers):
        entry = layers[alpha_key]
        _blend_masked_overlay(frame, entry["overlay"], entry["mask"], float(alpha_key) / 255.0, use_gpu=use_gpu)


def _rasterize_vector_trails_to_layer_dict(
    frame_shape: tuple[int, ...],
    trails: list[dict[str, Any]] | None,
) -> dict[int, dict[str, np.ndarray]]:
    if not trails:
        return {}
    layers: dict[int, dict[str, np.ndarray]] = {}
    pending = {}

    def flush_solid(alpha_key):
        color, thickness, lines = pending.pop(alpha_key)
        overlay, mask = layers[alpha_key]["overlay"], layers[alpha_key]["mask"]
        if not lines:
            return
        if len(lines) == 1:
            left, right = lines[0]
            cv2.line(overlay, left, right, color, thickness, cv2.LINE_AA)
            cv2.line(mask, left, right, 255, thickness, cv2.LINE_AA)
        else:
            contours = np.asarray(lines, dtype=np.int32)
            cv2.polylines(overlay, contours, False, color, thickness, cv2.LINE_AA)
            cv2.polylines(mask, contours, False, 255, thickness, cv2.LINE_AA)

    for segment in trails:
        points = segment.get("points", [])
        if not isinstance(points, (list, tuple)) or len(points) < 2:
            continue
        alpha_raw = safe_float(segment.get("alpha"), 120.0)
        alpha = max(0.0, min(1.0, alpha_raw / 255.0 if alpha_raw > 1.0 else alpha_raw))
        thickness = max(0, int(round(safe_float(segment.get("thickness"), 1.0))))
        if alpha <= 0 or thickness <= 0:
            continue
        style = str(segment.get("style") or ("dot" if bool(segment.get("dotted", False)) else "solid")).strip().lower()
        color = _rgb_to_bgr(segment.get("color", (255, 255, 0)))
        patterned = "wave" in style or "wavy" in style or "dash" in style or "dot" in style
        overlay, mask, alpha_key = _trail_layer(layers, frame_shape, alpha)
        if alpha_key in pending and (patterned or pending[alpha_key][:2] != (color, thickness)):
            flush_solid(alpha_key)
        lines = None if patterned else pending.setdefault(alpha_key, (color, thickness, []))[2]
        offset = float(segment.get("offset", 0))
        for left, right in zip(points[:-1], points[1:]):
            if not isinstance(left, (tuple, list)) or not isinstance(right, (tuple, list)) or len(left) < 2 or len(right) < 2:
                continue
            x1 = safe_float(left[0], math.nan)
            y1 = safe_float(left[1], math.nan)
            x2 = safe_float(right[0], math.nan)
            y2 = safe_float(right[1], math.nan)
            if not (math.isfinite(x1) and math.isfinite(y1) and math.isfinite(x2) and math.isfinite(y2)):
                continue
            a = (round(x1), round(y1))
            b = (round(x2), round(y2))
            if lines is not None:
                lines.append((a, b))
            else:
                _draw_cv_line_styled(overlay, a, b, color, thickness, style, offset=offset, coverage_mask=mask)
                offset += math.hypot(x2 - x1, y2 - y1)
    for alpha_key in tuple(pending):
        flush_solid(alpha_key)
    return layers


def _rasterize_vector_trails_to_layers_torch_cuda(
    frame_shape: tuple[int, ...],
    trails: list[dict[str, Any]] | None,
) -> list[tuple[np.ndarray, np.ndarray, float]]:
    if not trails:
        return []
    try:
        import torch
    except Exception as exc:
        raise RuntimeError(f"PyTorch is required for GPU trail rasterization: {exc}") from exc
    _configure_torch_cuda_runtime(torch)
    if not torch.cuda.is_available():
        raise RuntimeError("PyTorch CUDA is not available for GPU trail rasterization.")
    h = int(frame_shape[0])
    w = int(frame_shape[1])
    if h <= 0 or w <= 0:
        return []
    device = torch.device("cuda:0")
    layer_map: dict[int, dict[str, Any]] = {}
    with torch.inference_mode():
        for segment in trails:
            alpha_key = _trail_alpha_key_for_segment(segment)
            if alpha_key is None:
                continue
            points = segment.get("points", [])
            if not isinstance(points, (list, tuple)) or len(points) < 2:
                continue
            thickness = max(0, int(round(safe_float(segment.get("thickness"), 1.0))))
            if thickness <= 0:
                continue
            style = str(segment.get("style") or ("dot" if bool(segment.get("dotted", False)) else "solid")).strip().lower()
            color_bgr = _rgb_to_bgr(segment.get("color", (255, 255, 0)))
            layer = layer_map.get(alpha_key)
            if layer is None:
                layer = {
                    "overlay": torch.zeros((h, w, 3), device=device, dtype=torch.uint8),
                    "mask": torch.zeros((h, w), device=device, dtype=torch.uint8),
                }
                layer_map[alpha_key] = layer
            overlay_t = layer["overlay"]
            mask_t = layer["mask"]
            color_t = torch.tensor([int(color_bgr[0]), int(color_bgr[1]), int(color_bgr[2])], device=device, dtype=torch.uint8)
            offset = float(segment.get("offset",0))
            for left, right in zip(points[:-1], points[1:]):
                if not isinstance(left, (tuple, list)) or not isinstance(right, (tuple, list)) or len(left) < 2 or len(right) < 2:
                    continue
                x1 = safe_float(left[0], math.nan)
                y1 = safe_float(left[1], math.nan)
                x2 = safe_float(right[0], math.nan)
                y2 = safe_float(right[1], math.nan)
                if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
                    continue
                phase = offset
                offset += math.hypot(x2-x1,y2-y1)
                for a, b, radius, is_circle in _styled_line_fragments(
                    (int(round(x1)), int(round(y1))),
                    (int(round(x2)), int(round(y2))),
                    thickness,
                    style,
                    offset=phase,
                ):
                    ax, ay = float(a[0]), float(a[1])
                    bx, by = float(b[0]), float(b[1])
                    pad = max(2.0, float(radius) + 2.0)
                    x_min = max(0, int(math.floor(min(ax, bx) - pad)))
                    x_max = min(w - 1, int(math.ceil(max(ax, bx) + pad)))
                    y_min = max(0, int(math.floor(min(ay, by) - pad)))
                    y_max = min(h - 1, int(math.ceil(max(ay, by) + pad)))
                    if x_min > x_max or y_min > y_max:
                        continue
                    yy = torch.arange(y_min, y_max + 1, device=device, dtype=torch.float32).view(-1, 1)
                    xx = torch.arange(x_min, x_max + 1, device=device, dtype=torch.float32).view(1, -1)
                    if is_circle or (abs(ax - bx) < 1e-6 and abs(ay - by) < 1e-6):
                        dist = torch.sqrt((xx - ax).pow(2) + (yy - ay).pow(2))
                    else:
                        vx = bx - ax
                        vy = by - ay
                        denom = max(vx * vx + vy * vy, 1e-6)
                        proj = ((xx - ax) * vx + (yy - ay) * vy) / denom
                        proj = torch.clamp(proj, 0.0, 1.0)
                        cx = ax + proj * vx
                        cy = ay + proj * vy
                        dist = torch.sqrt((xx - cx).pow(2) + (yy - cy).pow(2))
                    coverage = torch.clamp(float(radius) + 0.75 - dist, 0.0, 1.0)
                    patch_mask = torch.round(coverage * 255.0).to(torch.uint8)
                    write = patch_mask > 0
                    if not bool(write.any()):
                        continue
                    mask_patch = mask_t[y_min : y_max + 1, x_min : x_max + 1]
                    overlay_patch = overlay_t[y_min : y_max + 1, x_min : x_max + 1]
                    mask_patch[write] = torch.maximum(mask_patch[write], patch_mask[write])
                    overlay_patch[write] = color_t
        torch.cuda.synchronize(device)
        return [
            (entry["overlay"].cpu().numpy(), entry["mask"].cpu().numpy(), float(alpha_key) / 255.0)
            for alpha_key, entry in sorted(layer_map.items())
        ]


def _torch_cuda_apply_vector_trails_to_frame(
    frame: np.ndarray,
    trails: list[dict[str, Any]] | None,
) -> None:
    """Rasterize and blend vector trails on CUDA with one frame upload/download.

    This is the hot path for dynamic preview/export trails. The older helper
    returns CPU overlay layers so static simple trails can be cached. Dynamic
    trails change every frame, so returning layers just forces an unnecessary
    GPU -> CPU -> GPU round trip.
    """
    if not trails:
        return
    try:
        import torch
    except Exception as exc:
        raise RuntimeError(f"PyTorch is required for direct GPU trail rendering: {exc}") from exc
    _configure_torch_cuda_runtime(torch)
    if not torch.cuda.is_available():
        raise RuntimeError("PyTorch CUDA is not available for direct GPU trail rendering.")
    h = int(frame.shape[0])
    w = int(frame.shape[1])
    if h <= 0 or w <= 0:
        return
    device = torch.device("cuda:0")
    layer_map: dict[int, dict[str, Any]] = {}
    try:
        with torch.inference_mode():
            for segment in trails:
                alpha_key = _trail_alpha_key_for_segment(segment)
                if alpha_key is None:
                    continue
                points = segment.get("points", [])
                if not isinstance(points, (list, tuple)) or len(points) < 2:
                    continue
                thickness = max(0, int(round(safe_float(segment.get("thickness"), 1.0))))
                if thickness <= 0:
                    continue
                style = str(segment.get("style") or ("dot" if bool(segment.get("dotted", False)) else "solid")).strip().lower()
                color_bgr = _rgb_to_bgr(segment.get("color", (255, 255, 0)))
                layer = layer_map.get(alpha_key)
                if layer is None:
                    layer = {
                        "overlay": torch.zeros((h, w, 3), device=device, dtype=torch.uint8),
                        "mask": torch.zeros((h, w), device=device, dtype=torch.uint8),
                    }
                    layer_map[alpha_key] = layer
                overlay_t = layer["overlay"]
                mask_t = layer["mask"]
                color_t = torch.tensor([int(color_bgr[0]), int(color_bgr[1]), int(color_bgr[2])], device=device, dtype=torch.uint8)
                offset = float(segment.get("offset",0))
                for left, right in zip(points[:-1], points[1:]):
                    if not isinstance(left, (tuple, list)) or not isinstance(right, (tuple, list)) or len(left) < 2 or len(right) < 2:
                        continue
                    x1 = safe_float(left[0], math.nan)
                    y1 = safe_float(left[1], math.nan)
                    x2 = safe_float(right[0], math.nan)
                    y2 = safe_float(right[1], math.nan)
                    if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
                        continue
                    phase = offset
                    offset += math.hypot(x2-x1,y2-y1)
                    for a, b, radius, is_circle in _styled_line_fragments(
                        (int(round(x1)), int(round(y1))),
                        (int(round(x2)), int(round(y2))),
                        thickness,
                        style,
                        offset=phase,
                    ):
                        ax, ay = float(a[0]), float(a[1])
                        bx, by = float(b[0]), float(b[1])
                        pad = max(2.0, float(radius) + 2.0)
                        x_min = max(0, int(math.floor(min(ax, bx) - pad)))
                        x_max = min(w - 1, int(math.ceil(max(ax, bx) + pad)))
                        y_min = max(0, int(math.floor(min(ay, by) - pad)))
                        y_max = min(h - 1, int(math.ceil(max(ay, by) + pad)))
                        if x_min > x_max or y_min > y_max:
                            continue
                        yy = torch.arange(y_min, y_max + 1, device=device, dtype=torch.float32).view(-1, 1)
                        xx = torch.arange(x_min, x_max + 1, device=device, dtype=torch.float32).view(1, -1)
                        if is_circle or (abs(ax - bx) < 1e-6 and abs(ay - by) < 1e-6):
                            dist = torch.sqrt((xx - ax).pow(2) + (yy - ay).pow(2))
                        else:
                            vx = bx - ax
                            vy = by - ay
                            denom = max(vx * vx + vy * vy, 1e-6)
                            proj = ((xx - ax) * vx + (yy - ay) * vy) / denom
                            proj = torch.clamp(proj, 0.0, 1.0)
                            cx = ax + proj * vx
                            cy = ay + proj * vy
                            dist = torch.sqrt((xx - cx).pow(2) + (yy - cy).pow(2))
                        coverage = torch.clamp(float(radius) + 0.75 - dist, 0.0, 1.0)
                        patch_mask = torch.round(coverage * 255.0).to(torch.uint8)
                        write = patch_mask > 0
                        if not bool(write.any()):
                            continue
                        mask_patch = mask_t[y_min : y_max + 1, x_min : x_max + 1]
                        overlay_patch = overlay_t[y_min : y_max + 1, x_min : x_max + 1]
                        mask_patch[write] = torch.maximum(mask_patch[write], patch_mask[write])
                        overlay_patch[write] = color_t

            if not layer_map:
                return
            frame_t = torch.from_numpy(np.ascontiguousarray(frame)).to(device=device, dtype=torch.float32)
            for alpha_key, entry in sorted(layer_map.items()):
                alpha = float(alpha_key) / 255.0
                if alpha <= 0.0:
                    continue
                mask_alpha_t = entry["mask"].to(dtype=torch.float32).div_(255.0).mul_(alpha)
                if not bool((mask_alpha_t > 0).any()):
                    continue
                overlay_f = entry["overlay"].to(dtype=torch.float32)
                frame_t = overlay_f.mul(mask_alpha_t.unsqueeze(-1)).add(frame_t.mul(1.0 - mask_alpha_t.unsqueeze(-1)))
            frame[:] = frame_t.clamp_(0, 255).to(dtype=torch.uint8).cpu().numpy()
            torch.cuda.synchronize(device)
    except Exception as exc:
        raise RuntimeError(f"direct PyTorch CUDA trail rendering failed: {exc}") from exc


def _trail_alpha_key_for_segment(segment: dict[str, Any]) -> int | None:
    alpha_raw = safe_float(segment.get("alpha"), 120.0)
    alpha = max(0.0, min(1.0, alpha_raw / 255.0 if alpha_raw > 1.0 else alpha_raw))
    if alpha <= 0:
        return None
    thickness = max(0, int(round(safe_float(segment.get("thickness"), 1.0))))
    if thickness <= 0:
        return None
    points = segment.get("points", [])
    if not isinstance(points, (list, tuple)) or len(points) < 2:
        return None
    alpha_value = max(0, min(255, int(round(alpha * 255))))
    step = max(1, int(TRAIL_ALPHA_BUCKET_STEP))
    bucketed = int(round(alpha_value / float(step)) * step)
    return max(1, min(255, bucketed))


def _merge_trail_layer_dicts(layer_dicts: list[dict[int, dict[str, np.ndarray]]]) -> dict[int, dict[str, np.ndarray]]:
    merged: dict[int, dict[str, np.ndarray]] = {}
    for layers in layer_dicts:
        for alpha_key, entry in layers.items():
            overlay = entry.get("overlay")
            mask = entry.get("mask")
            if overlay is None or mask is None:
                continue
            target = merged.get(alpha_key)
            if target is None:
                merged[alpha_key] = {"overlay": overlay.copy(), "mask": mask.copy()}
                continue
            write_mask = mask > 0
            if np.any(write_mask):
                target["overlay"][write_mask] = overlay[write_mask]
                target["mask"] = np.maximum(target["mask"], mask)
    return merged


def rasterize_vector_trails_to_layers(
    frame_shape: tuple[int, ...],
    trails: list[dict[str, Any]] | None,
    *,
    workers: int = 1,
    use_gpu_raster: bool = False,
) -> list[tuple[np.ndarray, np.ndarray, float]]:
    """Rasterize vector trail segments into reusable overlay/mask/alpha layers.

    This intentionally keeps line drawing separate from blending. Drawing long
    tracks is the expensive CPU part; once the layer is built, preview/export
    can reuse it and blend on GPU or CPU without rebuilding the geometry.
    """
    if not trails:
        return []
    if use_gpu_raster:
        return _rasterize_vector_trails_to_layers_torch_cuda(frame_shape, trails)
    worker_count = max(1, min(int(workers or 1), len(trails)))
    if worker_count <= 1 or len(trails) < 4:
        layers = _rasterize_vector_trails_to_layer_dict(frame_shape, trails)
    else:
        # Keep drawing order deterministic within each alpha layer. Arbitrary
        # chunking changes overlap order for semi-transparent trails; alpha-layer
        # groups let independent layers rasterize in parallel without changing
        # the final compositing model.
        alpha_groups: dict[int, list[dict[str, Any]]] = {}
        for segment in trails:
            alpha_key = _trail_alpha_key_for_segment(segment)
            if alpha_key is None:
                continue
            alpha_groups.setdefault(alpha_key, []).append(segment)
        groups = [group for _alpha, group in sorted(alpha_groups.items()) if group]
        if len(groups) <= 1:
            layers = _rasterize_vector_trails_to_layer_dict(frame_shape, trails)
        else:
            with ThreadPoolExecutor(max_workers=min(worker_count, len(groups)), thread_name_prefix="trail-raster") as executor:
                layers = _merge_trail_layer_dicts(list(executor.map(lambda group: _rasterize_vector_trails_to_layer_dict(frame_shape, group), groups)))
    return [
        (entry["overlay"], entry["mask"], float(alpha_key) / 255.0)
        for alpha_key, entry in sorted(layers.items())
    ]


def blend_overlay_layers_on_frame(
    frame_bgr: np.ndarray,
    layers: list[tuple[np.ndarray, np.ndarray, float]] | None,
    *,
    use_gpu: bool = False,
    copy: bool = False,
) -> np.ndarray:
    """Blend pre-rasterized overlay layers into a BGR frame."""
    out = frame_bgr.copy() if copy else frame_bgr
    if not layers:
        return out
    if use_gpu:
        _blend_gpu_layer_entries(out, list(layers))
        return out
    for overlay, mask, alpha in layers:
        _blend_masked_overlay(out, overlay, mask, alpha, use_gpu=False)
    return out


def _primitive_color_bgr(color: Any, default: tuple[int, int, int] = (255, 255, 0)) -> tuple[int, int, int]:
    if isinstance(color, np.ndarray):
        color = color.tolist()
    if isinstance(color, (tuple, list)) and len(color) >= 3:
        return tuple(max(0, min(255, int(round(float(color[i]))))) for i in range(3))  # type: ignore[return-value]
    return default


def _append_line_primitive(
    primitives: list[dict[str, Any]],
    p1: tuple[int, int],
    p2: tuple[int, int],
    color: tuple[int, int, int],
    thickness: int,
    *,
    alpha: float = 1.0,
) -> None:
    thickness = int(round(safe_float(thickness, 1)))
    if thickness <= 0:
        return
    primitives.append(
        {
            "type": "line",
            "p1": (int(p1[0]), int(p1[1])),
            "p2": (int(p2[0]), int(p2[1])),
            "color": _primitive_color_bgr(color),
            "thickness": thickness,
            "alpha": float(alpha),
        }
    )


def _append_rect_primitive(
    primitives: list[dict[str, Any]],
    left: int,
    top: int,
    right: int,
    bottom: int,
    color: tuple[int, int, int],
    thickness: int,
    *,
    alpha: float = 1.0,
) -> None:
    if thickness <= 0:
        return
    left_i, right_i = sorted((int(left), int(right)))
    top_i, bottom_i = sorted((int(top), int(bottom)))
    _append_line_primitive(primitives, (left_i, top_i), (right_i, top_i), color, thickness, alpha=alpha)
    _append_line_primitive(primitives, (right_i, top_i), (right_i, bottom_i), color, thickness, alpha=alpha)
    _append_line_primitive(primitives, (right_i, bottom_i), (left_i, bottom_i), color, thickness, alpha=alpha)
    _append_line_primitive(primitives, (left_i, bottom_i), (left_i, top_i), color, thickness, alpha=alpha)


def _append_circle_primitive(
    primitives: list[dict[str, Any]],
    center: tuple[int, int],
    radius: int,
    color: tuple[int, int, int],
    thickness: int,
    *,
    alpha: float = 1.0,
) -> None:
    radius = int(round(safe_float(radius, 0)))
    if radius <= 0:
        return
    primitives.append(
        {
            "type": "circle",
            "center": (int(center[0]), int(center[1])),
            "radius": radius,
            "color": _primitive_color_bgr(color),
            "thickness": int(thickness),
            "alpha": float(alpha),
        }
    )


def _append_marker_primitive(
    primitives: list[dict[str, Any]],
    center: tuple[int, int],
    color: tuple[int, int, int],
    *,
    marker: str = "cross",
    size: int = 12,
    thickness: int = 2,
    alpha: float = 1.0,
) -> None:
    size = max(1, int(round(safe_float(size, 12))))
    half = max(1, int(round(size / 2.0)))
    cx, cy = int(center[0]), int(center[1])
    if str(marker).lower() in {"tilted", "tilted_cross", "x"}:
        _append_line_primitive(primitives, (cx - half, cy - half), (cx + half, cy + half), color, thickness, alpha=alpha)
        _append_line_primitive(primitives, (cx - half, cy + half), (cx + half, cy - half), color, thickness, alpha=alpha)
    else:
        _append_line_primitive(primitives, (cx - half, cy), (cx + half, cy), color, thickness, alpha=alpha)
        _append_line_primitive(primitives, (cx, cy - half), (cx, cy + half), color, thickness, alpha=alpha)


def _torch_cuda_apply_overlay_primitives(frame: np.ndarray, primitives: list[dict[str, Any]]) -> None:
    if not primitives:
        return
    try:
        global_gpu_overlay_engine().draw_primitives_on_frame(frame, primitives)
        return
    except Exception:
        # Keep the older per-primitive CUDA path as a compatibility fallback for
        # torch versions without the newer scatter-heavy implementation.
        pass
    try:
        import torch
    except Exception as exc:
        raise RuntimeError(f"PyTorch is required for GPU primitive overlay: {exc}") from exc
    _configure_torch_cuda_runtime(torch)
    if not torch.cuda.is_available():
        raise RuntimeError("PyTorch CUDA is not available for GPU primitive overlay.")
    if frame.ndim != 3 or frame.shape[2] != 3:
        raise RuntimeError("GPU primitive overlay expects a BGR uint8 image.")
    h = int(frame.shape[0])
    w = int(frame.shape[1])
    if h <= 0 or w <= 0:
        return
    device = torch.device("cuda:0")
    with torch.inference_mode():
        frame_t = torch.from_numpy(np.ascontiguousarray(frame)).to(device=device, dtype=torch.float32)

        def blend_patch(x_min: int, x_max: int, y_min: int, y_max: int, coverage: Any, color: tuple[int, int, int], alpha: float) -> None:
            if x_min > x_max or y_min > y_max:
                return
            alpha_value = float(max(0.0, min(1.0, alpha)))
            if alpha_value <= 0.0:
                return
            patch_alpha = coverage.clamp_(0.0, 1.0).mul_(alpha_value)
            if not bool((patch_alpha > 0).any()):
                return
            color_t = torch.tensor([int(color[0]), int(color[1]), int(color[2])], device=device, dtype=torch.float32)
            patch = frame_t[y_min : y_max + 1, x_min : x_max + 1, :]
            patch.mul_(1.0 - patch_alpha.unsqueeze(-1)).add_(color_t.view(1, 1, 3).mul(patch_alpha.unsqueeze(-1)))

        for primitive in primitives:
            kind = str(primitive.get("type", "")).lower()
            color = _primitive_color_bgr(primitive.get("color"), default=(255, 255, 0))
            alpha = safe_float(primitive.get("alpha"), 1.0)
            if alpha > 1.0:
                alpha = alpha / 255.0
            if kind == "line":
                p1 = primitive.get("p1", (0, 0))
                p2 = primitive.get("p2", (0, 0))
                ax = safe_float(p1[0] if isinstance(p1, (tuple, list)) and len(p1) >= 2 else 0.0, 0.0)
                ay = safe_float(p1[1] if isinstance(p1, (tuple, list)) and len(p1) >= 2 else 0.0, 0.0)
                bx = safe_float(p2[0] if isinstance(p2, (tuple, list)) and len(p2) >= 2 else 0.0, 0.0)
                by = safe_float(p2[1] if isinstance(p2, (tuple, list)) and len(p2) >= 2 else 0.0, 0.0)
                thickness = max(1.0, safe_float(primitive.get("thickness"), 1.0))
                radius = max(0.5, thickness / 2.0)
                pad = radius + 2.0
                x_min = max(0, int(math.floor(min(ax, bx) - pad)))
                x_max = min(w - 1, int(math.ceil(max(ax, bx) + pad)))
                y_min = max(0, int(math.floor(min(ay, by) - pad)))
                y_max = min(h - 1, int(math.ceil(max(ay, by) + pad)))
                if x_min > x_max or y_min > y_max:
                    continue
                yy = torch.arange(y_min, y_max + 1, device=device, dtype=torch.float32).view(-1, 1)
                xx = torch.arange(x_min, x_max + 1, device=device, dtype=torch.float32).view(1, -1)
                vx = bx - ax
                vy = by - ay
                denom = max(vx * vx + vy * vy, 1.0e-6)
                proj = ((xx - ax) * vx + (yy - ay) * vy) / denom
                proj = torch.clamp(proj, 0.0, 1.0)
                cx = ax + proj * vx
                cy = ay + proj * vy
                dist = torch.sqrt((xx - cx).pow(2) + (yy - cy).pow(2))
                coverage = torch.clamp(radius + 0.75 - dist, 0.0, 1.0)
                blend_patch(x_min, x_max, y_min, y_max, coverage, color, alpha)
            elif kind == "circle":
                center = primitive.get("center", (0, 0))
                cx = safe_float(center[0] if isinstance(center, (tuple, list)) and len(center) >= 2 else 0.0, 0.0)
                cy = safe_float(center[1] if isinstance(center, (tuple, list)) and len(center) >= 2 else 0.0, 0.0)
                radius = max(0.5, safe_float(primitive.get("radius"), 1.0))
                thickness = int(round(safe_float(primitive.get("thickness"), -1.0)))
                if thickness < 0:
                    outer = radius
                    inner = -1.0
                else:
                    outer = radius + max(0.5, float(thickness) / 2.0)
                    inner = max(0.0, radius - max(0.5, float(thickness) / 2.0))
                pad = outer + 2.0
                x_min = max(0, int(math.floor(cx - pad)))
                x_max = min(w - 1, int(math.ceil(cx + pad)))
                y_min = max(0, int(math.floor(cy - pad)))
                y_max = min(h - 1, int(math.ceil(cy + pad)))
                if x_min > x_max or y_min > y_max:
                    continue
                yy = torch.arange(y_min, y_max + 1, device=device, dtype=torch.float32).view(-1, 1)
                xx = torch.arange(x_min, x_max + 1, device=device, dtype=torch.float32).view(1, -1)
                dist = torch.sqrt((xx - cx).pow(2) + (yy - cy).pow(2))
                outer_cov = torch.clamp(outer + 0.75 - dist, 0.0, 1.0)
                if inner > 0:
                    inner_cut = torch.clamp(inner + 0.75 - dist, 0.0, 1.0)
                    coverage = torch.clamp(outer_cov - inner_cut, 0.0, 1.0)
                else:
                    coverage = outer_cov
                blend_patch(x_min, x_max, y_min, y_max, coverage, color, alpha)
        frame[:] = frame_t.clamp_(0, 255).to(dtype=torch.uint8).cpu().numpy()


def apply_overlay_primitives_on_frame(
    frame_bgr: np.ndarray,
    primitives: list[dict[str, Any]] | None,
    *,
    use_gpu: bool = False,
) -> None:
    if not primitives:
        return
    if use_gpu:
        _torch_cuda_apply_overlay_primitives(frame_bgr, list(primitives))
        return
    for primitive in primitives:
        kind = str(primitive.get("type", "")).lower()
        color = _primitive_color_bgr(primitive.get("color"), default=(255, 255, 0))
        alpha = safe_float(primitive.get("alpha"), 1.0)
        if alpha > 1.0:
            alpha = alpha / 255.0
        if kind == "line":
            p1 = tuple(int(v) for v in primitive.get("p1", (0, 0))[:2])
            p2 = tuple(int(v) for v in primitive.get("p2", (0, 0))[:2])
            thickness = max(1, int(round(safe_float(primitive.get("thickness"), 1.0))))
            if alpha >= 0.999:
                cv2.line(frame_bgr, p1, p2, color, thickness, cv2.LINE_AA)
            else:
                overlay = frame_bgr.copy()
                cv2.line(overlay, p1, p2, color, thickness, cv2.LINE_AA)
                cv2.addWeighted(overlay, alpha, frame_bgr, 1.0 - alpha, 0.0, frame_bgr)
        elif kind == "circle":
            center = tuple(int(v) for v in primitive.get("center", (0, 0))[:2])
            radius = max(1, int(round(safe_float(primitive.get("radius"), 1.0))))
            thickness = int(round(safe_float(primitive.get("thickness"), -1.0)))
            if alpha >= 0.999:
                cv2.circle(frame_bgr, center, radius, color, thickness, cv2.LINE_AA)
            else:
                overlay = frame_bgr.copy()
                cv2.circle(overlay, center, radius, color, thickness, cv2.LINE_AA)
                cv2.addWeighted(overlay, alpha, frame_bgr, 1.0 - alpha, 0.0, frame_bgr)


def apply_overlay_primitives_on_frames_batch(
    frames_bgr: list[np.ndarray],
    primitives_by_frame: list[list[dict[str, Any]]],
    *,
    use_gpu: bool = False,
) -> list[np.ndarray]:
    if not frames_bgr or not any(primitives_by_frame):
        return frames_bgr
    if use_gpu:
        try:
            return global_gpu_overlay_engine().draw_primitives_on_frames(frames_bgr, primitives_by_frame)
        except Exception:
            pass
    for frame, primitives in zip(frames_bgr, primitives_by_frame):
        if primitives:
            apply_overlay_primitives_on_frame(frame, primitives, use_gpu=False)
    return frames_bgr


def draw_vector_trails_on_frame(
    frame_bgr: np.ndarray,
    trails: list[dict[str, Any]] | None,
    *,
    use_gpu: bool = False,
    copy: bool = False,
    workers: int = 1,
    use_gpu_raster: bool = False,
) -> np.ndarray:
    """Rasterize GUI vector-trail segments into the frame and blend by alpha layer.

    The GUI still owns hit-testing, labels, boxes, and interaction overlays. This
    helper moves the expensive trail compositing path out of QPainter so preview
    and export can share the same CPU/GPU blending behavior.
    """
    if use_gpu and use_gpu_raster:
        out = frame_bgr.copy() if copy else frame_bgr
        try:
            global_gpu_overlay_engine().draw_vector_trails_on_frame(out, trails or [])
        except Exception:
            _torch_cuda_apply_vector_trails_to_frame(out, trails)
        return out
    layers = rasterize_vector_trails_to_layers(frame_bgr.shape, trails, workers=workers, use_gpu_raster=use_gpu_raster)
    return blend_overlay_layers_on_frame(frame_bgr, layers, use_gpu=use_gpu, copy=copy)


def draw_vector_trails_on_frames_batch(
    frames_bgr: list[np.ndarray],
    trails_by_frame: list[list[dict[str, Any]]],
    *,
    use_gpu: bool = False,
    workers: int = 1,
    use_gpu_raster: bool = False,
) -> list[np.ndarray]:
    if not frames_bgr:
        return frames_bgr
    if not any(trails_by_frame):
        return frames_bgr
    if use_gpu and use_gpu_raster:
        try:
            return global_gpu_overlay_engine().draw_vector_trails_on_frames(frames_bgr, trails_by_frame)
        except Exception:
            # Fall through to the deterministic per-frame path; the caller is
            # still responsible for surfacing GPU fallback decisions.
            pass
    for frame, trails in zip(frames_bgr, trails_by_frame):
        if trails:
            draw_vector_trails_on_frame(
                frame,
                trails,
                use_gpu=use_gpu,
                copy=False,
                workers=workers,
                use_gpu_raster=use_gpu_raster,
            )
    return frames_bgr


def draw_configured_trajectory_trails(
    frame_bgr: np.ndarray,
    df: pd.DataFrame,
    frame_id: int,
    options: dict[str, Any] | None,
    *,
    return_dynamic_trails: bool = False,
) -> np.ndarray | tuple[np.ndarray, list[dict[str, Any]]]:
    if not options:
        return (frame_bgr, []) if return_dynamic_trails else frame_bgr
    if not options.get('_trail_cache'):
        options = prepare_configured_trail_options(df, options)
    before_options = dict(options.get("before", {}))
    after_options = dict(options.get("after", {}))
    before_ids_raw = options.get("before_ids", options.get("track_ids", set()))
    after_ids_raw = options.get("after_ids", options.get("track_ids", set()))
    before_ids = {safe_int(tid, None) for tid in before_ids_raw}
    after_ids = {safe_int(tid, None) for tid in after_ids_raw}
    before_ids = {int(tid) for tid in before_ids if tid is not None}
    after_ids = {int(tid) for tid in after_ids if tid is not None}
    track_ids = before_ids | after_ids
    before_manual_names = {str(name) for name in (options.get("manual_before_names", set()) or set())}
    after_manual_names = {str(name) for name in (options.get("manual_after_names", set()) or set())}
    manual_names_all = before_manual_names | after_manual_names
    show_before = bool(options.get("show_before", False))
    show_after = bool(options.get("show_after", False))
    cache = options.get("_trail_cache") if isinstance(options, dict) else None
    if (df is None or df.empty) and not cache:
        return (frame_bgr, []) if return_dynamic_trails else frame_bgr
    if (not track_ids and not manual_names_all) or (not show_before and not show_after):
        return (frame_bgr, []) if return_dynamic_trails else frame_bgr
    out = frame_bgr.copy()
    if cache:
        all_frame_values = [int(f) for f in cache.get("span_values", [])]
        for name in manual_names_all:
            for group in cache.get("manual_smoothed_points", {}).get(str(name), []):
                all_frame_values.extend(int(point[0]) for point in group)
        span_start = min(all_frame_values) if all_frame_values else int(frame_id)
        span_end = max(all_frame_values) if all_frame_values else int(frame_id)
        span_den = max(1, span_end - span_start)
        keep = None
        track_numeric = None
    else:
        frame_numeric = pd.to_numeric(df.get("frame"), errors="coerce")
        track_numeric = pd.to_numeric(df.get("track_id"), errors="coerce")
        keep = pd.Series(True, index=df.index)
        if "analysis_keep" in df.columns:
            keep = pd.to_numeric(df["analysis_keep"], errors="coerce").fillna(1).astype(int).eq(1)
        span_frames = frame_numeric[track_numeric.isin(list(track_ids)) & keep].dropna().astype(int)
        span_start = int(span_frames.min()) if not span_frames.empty else int(frame_id)
        span_end = int(span_frames.max()) if not span_frames.empty else int(frame_id)
        span_den = max(1, span_end - span_start)
        all_frame_values = span_frames.tolist()
    before_values = [int(f) for f in all_frame_values if int(f) < int(frame_id)]
    after_values = [int(f) for f in all_frame_values if int(f) > int(frame_id)]
    before_den = max(1.0, float(int(frame_id) - min(before_values))) if before_values else 1.0
    after_den = max(1.0, float(max(after_values) - int(frame_id))) if after_values else 1.0
    id_colors = options.get("id_colors", {})
    manual_colors = options.get("manual_colors", {}) or {}
    legacy_mode_options = {
        "uniform_colors": bool(options.get("uniform_colors", False)),
        "start_color": options.get("start_color", (255, 255, 0)),
        "end_color": options.get("end_color", (255, 255, 0)),
        "start_alpha": int(options.get("alpha", 150) or 150),
        "end_alpha": max(1, int(options.get("alpha", 150) or 150) // 4),
        "start_width": int(options.get("thickness", 2) or 2),
        "end_width": 1,
        "style": "solid",
    }
    simple_overlay_cache = options.get("_simple_trail_overlay_cache", {}) if isinstance(options, dict) else {}
    use_gpu_overlay = bool(options.get("gpu_overlay", False)) if isinstance(options, dict) else False
    simple_gpu_entries: list[tuple[np.ndarray, np.ndarray, float]] = []
    for mode, enabled in [("before", show_before), ("after", show_after)]:
        entry = simple_overlay_cache.get(mode) if enabled else None
        if entry:
            layers = entry.get("layers")
            if isinstance(layers, list):
                if use_gpu_overlay:
                    simple_gpu_entries.extend(layers)
                else:
                    blend_overlay_layers_on_frame(out, layers, use_gpu=False, copy=False)
                continue
            overlay = entry.get("overlay")
            mask = entry.get("mask")
            alpha = safe_float(entry.get("alpha"), 0.6)
            if overlay is None or mask is None:
                continue
            if use_gpu_overlay:
                simple_gpu_entries.append((overlay, mask, alpha))
            else:
                _blend_masked_overlay(out, overlay, mask, alpha, use_gpu=False)
    if simple_gpu_entries:
        _blend_gpu_layer_entries(out, simple_gpu_entries)
    dynamic_trails: list[dict[str, Any]] = []
    for mode, mode_ids, enabled, mode_options in [
        ("before", before_ids, show_before, before_options or legacy_mode_options),
        ("after", after_ids, show_after, after_options or {**legacy_mode_options, "style": "dot"}),
    ]:
        mode_manual_names = before_manual_names if mode == "before" else after_manual_names
        if not enabled or (not mode_ids and not mode_manual_names):
            continue
        if bool(mode_options.get("simple", False)) and mode in simple_overlay_cache:
            continue
        simple = bool(mode_options.get("simple", False))
        max_distance = safe_int(mode_options.get("max_frame_distance"), None)
        bounds = cache.get('mode_bounds', {}).get(mode) or (frame_id, frame_id)
        fade_distance = trail_fade_distance(frame_id, mode, bounds,
                                            max_distance if max_distance and max_distance > 0 else None,
                                            mode_options.get('far_at'))
        total_ids = len(mode_ids)
        for tid in sorted(mode_ids):
            if cache and not simple:
                cached_points = list(cache.get("track_points", {}).get(int(tid), []))
                table = cache.get("track_segment_tables", {}).get(int(tid))
                if cached_points and table:
                    _append_dynamic_trails_from_segment_table(
                        dynamic_trails,
                        table,
                        track_key=tid,
                        frame_id=int(frame_id),
                        mode=mode,
                        mode_options=mode_options,
                        max_distance=max_distance,
                        first_frame=bounds[0],
                        last_frame=bounds[1],
                        color_fn=lambda ratio, tid=tid, total_ids=total_ids, mode_options=mode_options: _configured_trail_rgb(
                            tid,
                            ratio,
                            total_ids,
                            mode_options,
                            id_colors,
                        ),
                    )
                    continue
            if cache:
                source_points = cache.get("smoothed_points", {}).get(int(tid), [])
            else:
                rows = df[keep & track_numeric.eq(int(tid))].copy()
                if rows.empty:
                    continue
                rows["_frame_numeric"] = pd.to_numeric(rows["frame"], errors="coerce")
                rows = rows.sort_values("_frame_numeric")
                points: list[tuple[int, int, int]] = []
                for _, row in rows.iterrows():
                    f = safe_int(row.get("frame"), None)
                    x = safe_int(row.get("x"), None)
                    y = safe_int(row.get("y"), None)
                    if f is None or x is None or y is None:
                        continue
                    points.append((int(f), int(x), int(y)))
                source_points = _smooth_cv_points(sorted(points, key=lambda item: item[0]))
            if simple:
                smooth_points = list(source_points)
            else:
                smooth_points = [
                    point
                    for point in source_points
                    if (
                        (point[0] <= frame_id and (max_distance is None or max_distance <= 0 or abs(int(point[0]) - int(frame_id)) <= int(max_distance)))
                        if mode == "before"
                        else (point[0] >= frame_id and (max_distance is None or max_distance <= 0 or abs(int(point[0]) - int(frame_id)) <= int(max_distance)))
                    )
                ]
            for left, right in zip(smooth_points[:-1], smooth_points[1:]):
                if simple:
                    ratio = 0.0
                elif bool(mode_options.get("gradient_colors", False)):
                    if mode == "before":
                        ratio = max(0.0, min(1.0, (float(frame_id) - max(float(left[0]), float(right[0]))) / fade_distance))
                    else:
                        ratio = max(0.0, min(1.0, (min(float(left[0]), float(right[0])) - float(frame_id)) / fade_distance))
                else:
                    ratio = max(0.0, min(1.0, ((left[0] + right[0]) / 2.0 - span_start) / float(span_den)))
                start_alpha = int(mode_options.get("start_alpha", 150) or 150)
                end_alpha = int(mode_options.get("end_alpha", max(1, start_alpha // 4)) or 1)
                start_width = safe_float(mode_options.get("start_width", 2), 2.0)
                end_width = safe_float(mode_options.get("end_width", 1), 1.0)
                alpha = max(0.02, min(1.0, (start_alpha + (end_alpha - start_alpha) * ratio) / 255.0))
                thickness_f = max(0.0, float(start_width) + (float(end_width) - float(start_width)) * ratio)
                if thickness_f <= 0:
                    continue
                thickness = max(1, int(round(thickness_f)))
                color = _configured_trail_rgb(tid, ratio, total_ids, mode_options, id_colors)
                dynamic_trails.append(
                    {
                        "track_id": tid,
                        "points": [(left[1], left[2]), (right[1], right[2])],
                        "alpha": int(round(alpha * 255.0)),
                        "thickness": thickness,
                        "color": color,
                        "style": str(mode_options.get("style", "solid")),
                        }
                    )
        for name in sorted(mode_manual_names):
            if cache and not simple:
                cached_points = list(cache.get("manual_points", {}).get(str(name), []))
                table = cache.get("manual_segment_tables", {}).get(str(name))
                if cached_points and table:
                    def manual_color_for_ratio(ratio: float, *, name: str = str(name), mode_options: dict[str, Any] = mode_options) -> tuple[int, int, int]:
                        if bool(mode_options.get("uniform_colors", False)):
                            return mode_options.get("start_color", (255, 255, 0))
                        base_rgb = manual_colors.get(name, (255, 255, 0))
                        if not isinstance(base_rgb, (tuple, list)) or len(base_rgb) < 3:
                            base_rgb = (255, 255, 0)
                        base_tuple = (int(base_rgb[0]), int(base_rgb[1]), int(base_rgb[2]))
                        far_rgb = _rgb_with_hsv_offset(
                            base_tuple,
                            safe_int(mode_options.get("far_hsv_s"), 0) or 0,
                            safe_int(mode_options.get("far_hsv_v"), 0) or 0,
                        )
                        return _interpolate_rgb(base_tuple, far_rgb, ratio)

                    _append_dynamic_trails_from_segment_table(
                        dynamic_trails,
                        table,
                        track_key=str(name),
                        frame_id=int(frame_id),
                        mode=mode,
                        mode_options=mode_options,
                        max_distance=max_distance,
                        first_frame=bounds[0],
                        last_frame=bounds[1],
                        color_fn=manual_color_for_ratio,
                    )
                    continue
            source_groups = cache.get("manual_smoothed_points", {}).get(str(name), []) if cache else []
            if simple:
                smooth_groups = [list(group) for group in source_groups]
            else:
                smooth_groups = []
                for source_points in source_groups:
                    smooth_points = [
                        point
                        for point in source_points
                        if (
                            (point[0] <= frame_id and (max_distance is None or max_distance <= 0 or abs(int(point[0]) - int(frame_id)) <= int(max_distance)))
                            if mode == "before"
                            else (point[0] >= frame_id and (max_distance is None or max_distance <= 0 or abs(int(point[0]) - int(frame_id)) <= int(max_distance)))
                        )
                    ]
                    if len(smooth_points) >= 2:
                        smooth_groups.append(smooth_points)
            for smooth_points in smooth_groups:
                for left, right in zip(smooth_points[:-1], smooth_points[1:]):
                    if simple:
                        ratio = 0.0
                    elif bool(mode_options.get("gradient_colors", False)):
                        if mode == "before":
                            ratio = max(0.0, min(1.0, (float(frame_id) - max(float(left[0]), float(right[0]))) / fade_distance))
                        else:
                            ratio = max(0.0, min(1.0, (min(float(left[0]), float(right[0])) - float(frame_id)) / fade_distance))
                    else:
                        ratio = max(0.0, min(1.0, ((left[0] + right[0]) / 2.0 - span_start) / float(span_den)))
                    start_alpha = int(mode_options.get("start_alpha", 150) or 150)
                    end_alpha = int(mode_options.get("end_alpha", max(1, start_alpha // 4)) or 1)
                    start_width = safe_float(mode_options.get("start_width", 2), 2.0)
                    end_width = safe_float(mode_options.get("end_width", 1), 1.0)
                    alpha = max(0.02, min(1.0, (start_alpha + (end_alpha - start_alpha) * ratio) / 255.0))
                    thickness_f = max(0.0, float(start_width) + (float(end_width) - float(start_width)) * ratio)
                    if thickness_f <= 0:
                        continue
                    thickness = max(1, int(round(thickness_f)))
                    if bool(mode_options.get("uniform_colors", False)):
                        color = mode_options.get("start_color", (255, 255, 0))
                    else:
                        base_rgb = manual_colors.get(str(name), (255, 255, 0))
                        if not isinstance(base_rgb, (tuple, list)) or len(base_rgb) < 3:
                            base_rgb = (255, 255, 0)
                        far_rgb = _rgb_with_hsv_offset(
                            (int(base_rgb[0]), int(base_rgb[1]), int(base_rgb[2])),
                            safe_int(mode_options.get("far_hsv_s"), 0) or 0,
                            safe_int(mode_options.get("far_hsv_v"), 0) or 0,
                        )
                        color = _interpolate_rgb((int(base_rgb[0]), int(base_rgb[1]), int(base_rgb[2])), far_rgb, ratio)
                    dynamic_trails.append(
                        {
                            "track_id": str(name),
                            "points": [(left[1], left[2]), (right[1], right[2])],
                            "alpha": int(round(alpha * 255.0)),
                            "thickness": thickness,
                            "color": color,
                            "style": str(mode_options.get("style", "solid")),
                        }
                    )
    if dynamic_trails:
        motion = options.get('camera_motion')
        if motion is not None:
            from core.camera_geometry import transform_trail_polylines

            dynamic_trails = transform_trail_polylines(dynamic_trails, motion.matrix(frame_id))
        if return_dynamic_trails:
            return out, dynamic_trails
        workers = max(1, safe_int(options.get("render_workers"), 1) or 1)
        draw_vector_trails_on_frame(
            out,
            dynamic_trails,
            use_gpu=use_gpu_overlay,
            copy=False,
            workers=workers,
            use_gpu_raster=bool(options.get("gpu_rasterize", False)),
        )
    return (out, []) if return_dynamic_trails else out


def _display_class_color_bgr(item: dict[str, Any]) -> tuple[int, int, int]:
    cls = str(item.get("class", "")).strip().lower()
    manual_status = str(item.get("manual_match_status", "")).strip().lower()
    binding_state = str(item.get("manual_binding_state", "")).strip().lower()
    if bool(
        (safe_int(item.get("merge_final_preview"), 0) == 1)
        or (safe_int(item.get("_bind_derived"), 0) == 1)
        or binding_state == "final"
        or manual_status == "matched_final"
    ):
        return (0, 220, 255) if cls == "hornet" else (80, 210, 35)
    detected = safe_int(item.get("detected"), 0) or 0
    source_text = str(item.get("source", "")).strip().lower()
    position_source = str(item.get("position_source", "")).strip().lower()
    manual_identity = str(item.get("manual_identity", "")).strip()
    if cls == "hornet":
        return (0, 220, 255)
    if "interp" in source_text or "interp" in position_source:
        return (255, 130, 70)
    if source_text == "manual_merge" and manual_identity and position_source not in {"auto", "auto_interp"}:
        return (255, 130, 70)
    if detected == 0:
        return (255, 130, 60)
    return (80, 210, 35)


def _display_id_color_bgr(track_id: Any, id_colors: dict[Any, Any] | None = None) -> tuple[int, int, int]:
    tid = safe_int(track_id, None)
    if tid is not None and id_colors:
        for key, value in id_colors.items():
            if safe_int(key, None) == tid and isinstance(value, (tuple, list)) and len(value) >= 3:
                return (int(value[2]), int(value[1]), int(value[0]))
    return track_color(track_id)


def _manual_match_for_display(item: dict[str, Any]) -> bool:
    status = str(item.get("manual_match_status", "")).strip().lower()
    return bool(
        (safe_int(item.get("_binding_candidate_preview"), 0) == 1)
        or status in {"manual_hornet", "matched_preview"}
    )


def _metric_axis_ticks_for_video(
    video_info: dict[str, Any],
    origin_x: float,
    origin_y: float,
    width_px: float,
    height_px: float,
    tick_min_spacing_px: float,
) -> tuple[float, list[tuple[float, float]], list[tuple[float, float]]]:
    """Return Scale-aware axis ticks without inventing 2-D calibration constraints."""
    fallback = safe_float(video_info.get("scale") or video_info.get("scale_px_per_cm"), math.nan)
    calibration = normalize_calibration(video_info.get("scale_calibration"), fallback)
    if calibration is None:
        return math.nan, [], []
    local = calibration_local_scale(calibration, origin_x, origin_y, fallback)
    if not math.isfinite(local) or local <= 0:
        local = calibration_mean_scale(calibration, fallback)
    if not math.isfinite(local) or local <= 0:
        return math.nan, [], []
    step_cm = 1.0
    for candidate in (0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000):
        if float(candidate) * local >= max(1.0, float(tick_min_spacing_px)):
            step_cm = float(candidate)
            break
    return (
        step_cm,
        axis_ticks(calibration, origin_x, origin_y, width_px, step_cm, horizontal=True),
        axis_ticks(calibration, origin_y, origin_x, height_px, step_cm, horizontal=False),
    )


def _draw_display_axes(frame: np.ndarray, video_info: dict[str, Any], options: dict[str, Any]) -> None:
    if not bool(options.get("show_axes", False)):
        return
    origin = options.get("axis_origin")
    if not origin or len(origin) < 2:
        hx = safe_float(video_info.get("hive_x_px"))
        hy = safe_float(video_info.get("hive_y_px"))
    else:
        hx = safe_float(origin[0])
        hy = safe_float(origin[1])
    if not (math.isfinite(hx) and math.isfinite(hy)):
        return
    h, w = frame.shape[:2]
    axis = dict(options.get("axis_settings", {}))
    width = max(0, int(round(safe_float(axis.get("width"), 3.0))))
    if width <= 0:
        return
    color = _rgb_to_bgr(axis.get("color", (255, 255, 255)), default=(255, 255, 255))
    alpha = max(0.0, min(1.0, safe_float(axis.get("alpha"), 220.0) / 255.0))
    outline = max(0, int(round(safe_float(axis.get("outline_width"), 1.0))))
    tick_len = max(0, int(round(safe_float(axis.get("tick_len"), 8.0))))
    tick_min_spacing = max(1.0, safe_float(axis.get("tick_min_spacing"), 55.0))
    label_size = max(1.0, safe_float(axis.get("label_font_size"), 10.0))
    label_scale = max(0.25, label_size / 22.0)
    label_color = _rgb_to_bgr(axis.get("label_color", (255, 255, 255)), default=(255, 255, 255))
    overlay = frame.copy()
    if outline > 0:
        cv2.line(overlay, (0, int(round(hy))), (w, int(round(hy))), (0, 0, 0), width + outline * 2, cv2.LINE_AA)
        cv2.line(overlay, (int(round(hx)), 0), (int(round(hx)), h), (0, 0, 0), width + outline * 2, cv2.LINE_AA)
    cv2.line(overlay, (0, int(round(hy))), (w, int(round(hy))), color, width, cv2.LINE_AA)
    cv2.line(overlay, (int(round(hx)), 0), (int(round(hx)), h), color, width, cv2.LINE_AA)
    cv2.addWeighted(overlay, alpha, frame, 1.0 - alpha, 0.0, frame)
    _put_text_alpha_outline(frame, "hive (0,0)" if bool(options.get("axis_origin_is_hive", False)) else "origin (0,0)", (int(hx) + 6, int(hy) - 6), cv2.FONT_HERSHEY_SIMPLEX, label_scale, label_color, 1)
    _step_cm, x_ticks, y_ticks = _metric_axis_ticks_for_video(
        video_info, hx, hy, w, h, tick_min_spacing
    )
    for x_px, value_cm in x_ticks:
        x = int(round(x_px))
        cv2.line(frame, (x, int(round(hy - tick_len))), (x, int(round(hy + tick_len))), color, max(1, width - 1), cv2.LINE_AA)
        text = f"{value_cm:g}"
        (text_w, text_h), _baseline = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, label_scale, 1)
        _put_text_alpha_outline(frame, text, (int(round(x - text_w / 2)), int(round(hy + tick_len + 4 + text_h))), cv2.FONT_HERSHEY_SIMPLEX, label_scale, label_color, 1)
    for y_px, value_cm in y_ticks:
        y = int(round(y_px))
        cv2.line(frame, (int(round(hx - tick_len)), y), (int(round(hx + tick_len)), y), color, max(1, width - 1), cv2.LINE_AA)
        text = f"{value_cm:g}"
        (_text_w, text_h), _baseline = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, label_scale, 1)
        _put_text_alpha_outline(frame, text, (int(round(hx + tick_len + 4)), int(round(y + text_h / 2))), cv2.FONT_HERSHEY_SIMPLEX, label_scale, label_color, 1)


def _draw_manual_points(frame: np.ndarray, frame_id: int, options: dict[str, Any]) -> None:
    points_by_frame = options.get("manual_points_by_frame") or {}
    points = points_by_frame.get(int(frame_id), points_by_frame.get(str(int(frame_id)), []))
    show_ids = bool(options.get("show_ids", True))
    for point in points or []:
        x = safe_int(point.get("x"), None)
        y = safe_int(point.get("y"), None)
        if x is None or y is None:
            continue
        cls = str(point.get("class", "")).strip().lower()
        name = str(point.get("name", "")).strip()
        color = _manual_id_color_bgr(name, options)
        if cls == "hornet":
            cv2.drawMarker(frame, (x, y), (0, 0, 0), markerType=cv2.MARKER_TILTED_CROSS, markerSize=15, thickness=6, line_type=cv2.LINE_AA)
            cv2.drawMarker(frame, (x, y), (255, 255, 255), markerType=cv2.MARKER_TILTED_CROSS, markerSize=13, thickness=4, line_type=cv2.LINE_AA)
            cv2.drawMarker(frame, (x, y), color, markerType=cv2.MARKER_TILTED_CROSS, markerSize=11, thickness=2, line_type=cv2.LINE_AA)
        else:
            cv2.drawMarker(frame, (x, y), (0, 0, 0), markerType=cv2.MARKER_CROSS, markerSize=13, thickness=3, line_type=cv2.LINE_AA)
            cv2.drawMarker(frame, (x, y), color, markerType=cv2.MARKER_CROSS, markerSize=11, thickness=2, line_type=cv2.LINE_AA)
        if name and show_ids:
            _put_text_alpha_outline(frame, name[:24], (x + 8, max(12, y - 7)), cv2.FONT_HERSHEY_SIMPLEX, 0.42, color, 1)


def frame_marker_labels(frame_id: int, video_info: dict[str, Any]) -> list[str]:
    """Timeline markers share the Events HUD in preview and export."""
    if 'frame_markers' in video_info:
        return [label for frame, label in video_info['frame_markers'] if int(frame) == int(frame_id)]
    return [label for label, key in (
        ('Start', 'analysis_start_frame'), ('End', 'analysis_end_frame'), ('Capture', 'capture_frame'))
        if safe_int(video_info.get(key), None) == int(frame_id) and int(frame_id) > 0]


def _draw_display_hud(frame: np.ndarray, frame_id: int, details: dict[str, Any], video_info: dict[str, Any]) -> None:
    h, w = frame.shape[:2]
    total = int(video_info.get("total_frames") or 1)
    event_labels = frame_marker_labels(frame_id, video_info)
    for event in video_info.get("info_events", []) or []:
        if not isinstance(event, dict):
            continue
        start = safe_int(event.get("start"), None)
        end = safe_int(event.get("end"), None)
        label = event_label(event,video_info)
        if start is None or end is None or not label:
            continue
        lo, hi = sorted((int(start), int(end)))
        if lo <= int(frame_id) <= hi and label not in event_labels:
            event_labels.append(label)
    if event_labels:
        _put_text_alpha_outline(
            frame,
            ", ".join(event_labels),
            (12, h - 78),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.72,
            (255, 255, 255),
            2,
            outline_alpha=0.75,
        )
    _put_text_alpha_outline(frame, f"Frame {int(frame_id)}/{total}", (12, h - 46), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, outline_alpha=0.75)
    scale_px_per_cm = safe_float(video_info.get("scale") or video_info.get("scale_px_per_cm"))
    if math.isfinite(scale_px_per_cm) and scale_px_per_cm > 0:
        target_px = 100.0
        cm_options = [0.5, 1, 2, 5, 10, 20, 50, 100]
        cm = min(cm_options, key=lambda value: abs(value * scale_px_per_cm - target_px))
        bar_px = max(8, int(round(cm * scale_px_per_cm)))
        y = h - 20
        x = 12
        cv2.line(frame, (x, y), (min(w - 12, x + bar_px), y), (0, 0, 0), 4, cv2.LINE_AA)
        cv2.line(frame, (x, y), (min(w - 12, x + bar_px), y), (255, 255, 255), 2, cv2.LINE_AA)
        _put_text_alpha_outline(frame, f"{cm:g} cm", (min(w - 70, x + bar_px + 8), y + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, outline_alpha=0.75)
    count_text = format_class_counts(details_class_counts(details), (video_info.get('hud') or {}).get('counts'))
    (tw, _th), _base = cv2.getTextSize(count_text, cv2.FONT_HERSHEY_SIMPLEX, 1.0, 2)
    camera_motion = details.get("camera_motion", {}) or {}
    key_label = str(camera_motion.get("keyframe_label", "") or "").strip()
    if key_label:
        (kw, _kh), _kb = cv2.getTextSize(key_label, cv2.FONT_HERSHEY_SIMPLEX, 1.0, 2)
        _put_text_alpha_outline(frame, key_label, (max(12, w - 12 - kw), h - 58), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, outline_alpha=0.75)
    _put_text_alpha_outline(frame, count_text, (max(12, w - 12 - tw), h - 22), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, outline_alpha=0.75)


def _augment_gl_export_packet(
    packet: FrameOverlayPacket,
    frame_id: int,
    details: dict[str, Any],
    video_info: dict[str, Any],
    display_options: dict[str, Any],
    output_size: tuple[int, int],
) -> FrameOverlayPacket:
    """Append source-space static geometry and screen-space HUD to one GL batch."""

    source_width = max(1, safe_int(video_info.get("width"), packet.image_size[0]) or packet.image_size[0])
    source_height = max(1, safe_int(video_info.get("height"), packet.image_size[1]) or packet.image_size[1])
    output_width = max(1, int(output_size[0]))
    output_height = max(1, int(output_size[1]))
    segments: list[tuple[float, float, float, float]] = []
    colors: list[tuple[int, int, int, int]] = []
    widths: list[float] = []
    styles: list[int] = []
    screen_space: list[int] = []
    text = list(packet.text)

    def add_segment(
        start: tuple[float, float],
        end: tuple[float, float],
        rgba: tuple[int, int, int, int],
        line_width: float,
        *,
        screen: bool = False,
        style: int = 0,
    ) -> None:
        segments.append((float(start[0]), float(start[1]), float(end[0]), float(end[1])))
        colors.append(tuple(max(0, min(255, int(value))) for value in rgba))
        widths.append(max(0.5, float(line_width)))
        styles.append(int(style))
        screen_space.append(1 if screen else 0)

    def add_text(
        anchor: tuple[float, float],
        value: str,
        rgba: tuple[int, int, int, int],
        size: float,
        *,
        screen: bool = False,
        weight: int = 600,
        outline_width: float = 1.5,
        offset: tuple[float, float] = (0.0, 0.0),
    ) -> None:
        if not str(value):
            return
        text.append(
            TextInstance(
                x=float(anchor[0]),
                y=float(anchor[1]),
                text=str(value),
                rgba=rgba,
                size=max(1.0, float(size)),
                weight=int(weight),
                outline_rgba=(0, 0, 0, 255),
                outline_width=max(0.0, float(outline_width)),
                screen_space=bool(screen),
                screen_offset_x=offset[0],
                screen_offset_y=offset[1],
            )
        )

    if bool(display_options.get("show_axes", False)):
        origin = display_options.get("axis_origin")
        if origin and len(origin) >= 2:
            origin_x = safe_float(origin[0], math.nan)
            origin_y = safe_float(origin[1], math.nan)
        else:
            origin_x = safe_float(video_info.get("hive_x_px"), math.nan)
            origin_y = safe_float(video_info.get("hive_y_px"), math.nan)
        if math.isfinite(origin_x) and math.isfinite(origin_y):
            axis = dict(display_options.get("axis_settings", {}))
            axis_width = max(0.0, safe_float(axis.get("width"), 3.0))
            axis_alpha = max(0, min(255, safe_int(axis.get("alpha"), 220) or 220))
            rgb = tuple(
                max(0, min(255, int(value)))
                for value in list(axis.get("color", (255, 255, 255)))[:3]
            )
            label_rgb = tuple(
                max(0, min(255, int(value)))
                for value in list(axis.get("label_color", (255, 255, 255)))[:3]
            )
            outline = max(0.0, safe_float(axis.get("outline_width"), 1.0))
            if outline > 0.0:
                add_segment((0.0, origin_y), (source_width, origin_y), (0, 0, 0, axis_alpha), axis_width + outline * 2.0)
                add_segment((origin_x, 0.0), (origin_x, source_height), (0, 0, 0, axis_alpha), axis_width + outline * 2.0)
            add_segment((0.0, origin_y), (source_width, origin_y), (*rgb, axis_alpha), max(0.5, axis_width))
            add_segment((origin_x, 0.0), (origin_x, source_height), (*rgb, axis_alpha), max(0.5, axis_width))
            label_size = max(6.0, safe_float(axis.get("label_font_size"), 10.0))
            add_text(
                (origin_x, origin_y),
                "hive (0,0)" if bool(display_options.get("axis_origin_is_hive", False)) else "origin (0,0)",
                (*label_rgb, 255),
                label_size,
                outline_width=max(1.0, safe_float(axis.get("label_outline_width"), 1.0)),
            )
            minimum = max(1.0, safe_float(axis.get("tick_min_spacing"), 55.0))
            tick_len = max(0.0, safe_float(axis.get("tick_len"), 8.0))
            _step_cm, x_ticks, y_ticks = _metric_axis_ticks_for_video(
                video_info, origin_x, origin_y, source_width, source_height, minimum
            )
            for x, value_cm in x_ticks:
                add_segment((x, origin_y - tick_len), (x, origin_y + tick_len), (*rgb, axis_alpha), max(1.0, axis_width - 1.0))
                add_text((x, origin_y), f"{value_cm:g}", (*label_rgb, 255), label_size,
                    weight=500, outline_width=1.0,
                    offset=axis_label_offset(f"{value_cm:g}", label_size, tick_len,
                        horizontal=True, pixel_font=True, outline_width=1.0))
            for y, value_cm in y_ticks:
                add_segment((origin_x - tick_len, y), (origin_x + tick_len, y), (*rgb, axis_alpha), max(1.0, axis_width - 1.0))
                add_text((origin_x, y), f"{value_cm:g}", (*label_rgb, 255), label_size,
                    weight=500, outline_width=1.0,
                    offset=axis_label_offset(f"{value_cm:g}", label_size, tick_len,
                        horizontal=False, pixel_font=True, outline_width=1.0))

    if bool(display_options.get("show_camera_markers", False)):
        markers_by_frame = display_options.get("camera_markers_by_frame", {}) or {}
        for marker in markers_by_frame.get(int(frame_id), markers_by_frame.get(str(int(frame_id)), [])) or ():
            x = safe_float(marker.get("x"), math.nan)
            y = safe_float(marker.get("y"), math.nan)
            if not (math.isfinite(x) and math.isfinite(y)):
                continue
            marker_rgb = tuple(
                max(0, min(255, int(value)))
                for value in list(marker.get("color", (0, 255, 255)))[:3]
            )
            for line_width, rgba, half in (
                (4.0, (0, 0, 0, 255), 13.0),
                (2.0, (*marker_rgb, 255), 11.0),
            ):
                add_segment((x - half, y), (x + half, y), rgba, line_width)
                add_segment((x, y - half), (x, y + half), rgba, line_width)
            add_text((x, y), str(marker.get("label", "Cam anchor"))[:24], (*marker_rgb, 255), 10.0)

    if bool(display_options.get("show_hud", True)):
        total = max(1, safe_int(video_info.get("total_frames"), 1) or 1)
        event_labels = frame_marker_labels(frame_id, video_info)
        for event in video_info.get("info_events", []) or []:
            if not isinstance(event, dict):
                continue
            start = safe_int(event.get("start"), None)
            end = safe_int(event.get("end"), None)
            label = event_label(event,video_info)
            if start is None or end is None or not label:
                continue
            lo, hi = sorted((int(start), int(end)))
            if lo <= int(frame_id) <= hi and label not in event_labels:
                event_labels.append(label)
        if event_labels:
            add_text(
                (12.0, output_height - 78.0),
                ", ".join(event_labels),
                (255, 255, 255, 255),
                15.0,
                screen=True,
                weight=600,
                outline_width=2.0,
            )
        add_text((12.0, output_height - 46.0), f"Frame {int(frame_id)}/{total}", (255, 255, 255, 255), 20.0, screen=True, weight=700, outline_width=2.0)
        scale_px = safe_float(video_info.get("scale") or video_info.get("scale_px_per_cm"), math.nan)
        if math.isfinite(scale_px) and scale_px > 0.0:
            cm_options = (0.5, 1, 2, 5, 10, 20, 50, 100)
            cm = min(cm_options, key=lambda value: abs(value * scale_px - 100.0))
            bar_px = max(8, min(output_width - 24, int(round(cm * scale_px))))
            bar_y = float(output_height - 20)
            add_segment((12.0, bar_y), (12.0 + bar_px, bar_y), (0, 0, 0, 255), 4.0, screen=True)
            add_segment((12.0, bar_y), (12.0 + bar_px, bar_y), (255, 255, 255, 255), 2.0, screen=True)
            add_text((20.0 + bar_px, bar_y + 5.0), f"{cm:g} cm", (255, 255, 255, 255), 18.0, screen=True, weight=700, outline_width=2.0)
        count_text = format_class_counts(details_class_counts(details), (display_options.get('hud') or {}).get('counts'))
        approximate_width = len(count_text) * 13.0
        add_text((max(12.0, output_width - 12.0 - approximate_width), output_height - 22.0), count_text, (255, 255, 255, 255), 20.0, screen=True, weight=700, outline_width=2.0)
        camera_motion = details.get("camera_motion", {}) or {}
        key_label = str(camera_motion.get("keyframe_label", "") or "").strip()
        if key_label:
            add_text((max(12.0, output_width - 12.0 - len(key_label) * 13.0), output_height - 58.0), key_label, (255, 255, 255, 255), 20.0, screen=True, weight=700, outline_width=2.0)

    camera_motion = details.get("camera_motion", {}) or {}
    if bool(display_options.get("show_camera_hud", False)) and bool(camera_motion.get("active", False)):
        dx = safe_float(camera_motion.get("dx"), 0.0)
        dy = safe_float(camera_motion.get("dy"), 0.0)
        magnitude = math.hypot(dx, dy)
        if math.isfinite(magnitude) and magnitude > 0.0:
            scale = safe_float(camera_motion.get("scale"), 3.0)
            if not math.isfinite(scale) or scale <= 0.0:
                scale = 3.0
            ux, uy = dx / magnitude, dy / magnitude
            arrow_len = max(24.0, min(max(36.0, output_width / 10.0), 18.0 + scale * magnitude))
            center = (max(38.0, output_width - 76.0), max(38.0, output_height - 126.0))
            start = (center[0] - ux * arrow_len * 0.45, center[1] - uy * arrow_len * 0.45)
            end = (center[0] + ux * arrow_len * 0.55, center[1] + uy * arrow_len * 0.55)
            normal = (-uy, ux)
            head = max(8.0, arrow_len * 0.24)
            wing_a = (end[0] - ux * head + normal[0] * head * 0.5, end[1] - uy * head + normal[1] * head * 0.5)
            wing_b = (end[0] - ux * head - normal[0] * head * 0.5, end[1] - uy * head - normal[1] * head * 0.5)
            for line_width, rgba in ((5.0, (0, 0, 0, 255)), (2.0, (255, 255, 255, 255))):
                add_segment(start, end, rgba, line_width, screen=True)
                add_segment(end, wing_a, rgba, line_width, screen=True)
                add_segment(end, wing_b, rgba, line_width, screen=True)
            add_text((center[0] - 32.0, center[1] - 19.0), "Cam", (255, 255, 255, 255), 18.0, screen=True, weight=700, outline_width=2.0)

    if not segments and len(text) == len(packet.text):
        return packet
    base_count = int(len(packet.trail_segments))
    old_screen = (
        np.ascontiguousarray(packet.trail_screen_space, dtype=np.uint8)
        if len(packet.trail_screen_space) == base_count
        else np.zeros((base_count,), dtype=np.uint8)
    )
    extra_segments = np.asarray(segments, dtype=np.float32).reshape((-1, 4))
    extra_colors = np.asarray(colors, dtype=np.uint8).reshape((-1, 4))
    extra_widths = np.asarray(widths, dtype=np.float32)
    extra_styles = np.asarray(styles, dtype=np.uint8)
    extra_screen = np.asarray(screen_space, dtype=np.uint8)
    new_segments = np.concatenate((packet.trail_segments, extra_segments), axis=0)
    new_colors = np.concatenate((packet.trail_colors, extra_colors), axis=0)
    new_widths = np.concatenate((packet.trail_widths, extra_widths), axis=0)
    new_styles = np.concatenate((packet.trail_styles, extra_styles), axis=0)
    new_screen = np.concatenate((old_screen, extra_screen), axis=0)
    old_offsets = packet.trail_offsets if len(packet.trail_offsets) == base_count else segment_offsets(packet.trail_segments)
    extra_offsets = np.zeros(len(extra_segments),np.float32)
    new_offsets = np.r_[old_offsets,extra_offsets]
    extra_bytes = sum(
        value.nbytes
        for value in (
            extra_segments,
            extra_colors,
            extra_widths,
            extra_styles,
            extra_screen,
            extra_offsets,
        )
    )
    return replace(
        packet,
        trail_segments=np.ascontiguousarray(new_segments),
        trail_colors=np.ascontiguousarray(new_colors),
        trail_widths=np.ascontiguousarray(new_widths),
        trail_styles=np.ascontiguousarray(new_styles),
        trail_offsets=np.ascontiguousarray(new_offsets,dtype=np.float32),
        trail_screen_space=np.ascontiguousarray(new_screen),
        text=tuple(text),
        cache_bytes=int(packet.cache_bytes + extra_bytes),
    )


def render_display_configured_frame(
    frame_bgr: np.ndarray,
    frame_id: int,
    details: dict[str, Any],
    video_info: dict[str, Any],
    display_options: dict[str, Any],
) -> np.ndarray:
    out = frame_bgr.copy()
    _draw_display_axes(out, video_info, display_options)
    use_gpu_primitives = bool(display_options.get("gpu_primitives", display_options.get("gpu_overlay", False)))
    defer_gpu_primitives = bool(display_options.get("_defer_gpu_primitives", False)) and use_gpu_primitives
    primitive_items: list[dict[str, Any]] = []
    text_items: list[tuple[str, tuple[int, int], float, tuple[int, int, int], int, float]] = []
    if use_gpu_primitives:
        points_by_frame = display_options.get("manual_points_by_frame") or {}
        manual_points = points_by_frame.get(int(frame_id), points_by_frame.get(str(int(frame_id)), []))
        manual_show_ids = bool(display_options.get("show_ids", True))
        for point in manual_points or []:
            x = safe_int(point.get("x"), None)
            y = safe_int(point.get("y"), None)
            if x is None or y is None:
                continue
            cls = str(point.get("class", "")).strip().lower()
            name = str(point.get("name", "")).strip()
            color = _manual_id_color_bgr(name, display_options)
            if cls == "hornet":
                _append_marker_primitive(primitive_items, (x, y), (0, 0, 0), marker="tilted_cross", size=15, thickness=6)
                _append_marker_primitive(primitive_items, (x, y), (255, 255, 255), marker="tilted_cross", size=13, thickness=4)
                _append_marker_primitive(primitive_items, (x, y), color, marker="tilted_cross", size=11, thickness=2)
            else:
                _append_marker_primitive(primitive_items, (x, y), (0, 0, 0), marker="cross", size=13, thickness=3)
                _append_marker_primitive(primitive_items, (x, y), color, marker="cross", size=11, thickness=2)
            if name and manual_show_ids:
                text_items.append((name[:24], (x + 8, max(12, y - 7)), 0.42, color, 1, 0.40))
    else:
        _draw_manual_points(out, frame_id, display_options)
    if bool(display_options.get("show_camera_markers", False)):
        markers_by_frame = display_options.get("camera_markers_by_frame", {}) or {}
        markers = markers_by_frame.get(int(frame_id), markers_by_frame.get(str(int(frame_id)), []))
        if use_gpu_primitives:
            for marker in markers or []:
                x = safe_float(marker.get("x"), math.nan)
                y = safe_float(marker.get("y"), math.nan)
                if not math.isfinite(x) or not math.isfinite(y):
                    continue
                px = int(round(x))
                py = int(round(y))
                color_bgr = _rgb_to_bgr(marker.get("color", (0, 255, 255)), default=(255, 255, 0))
                _append_marker_primitive(primitive_items, (px, py), (0, 0, 0), marker="cross", size=26, thickness=4)
                _append_marker_primitive(primitive_items, (px, py), color_bgr, marker="cross", size=22, thickness=2)
                label = str(marker.get("label", "Cam anchor")).strip()
                if label:
                    text_items.append((label[:24], (px + 10, max(14, py - 8)), 0.45, color_bgr, 1, 0.40))
        else:
            _draw_camera_markers(out, markers or [])
    id_colors = display_options.get("id_colors", {})
    marker_mode = str(display_options.get("marker_mode", "box")).lower()
    if marker_mode not in {"box", "point", "none"}:
        marker_mode = "box"
    show_ids = bool(display_options.get("show_ids", True))
    show_confidence = bool(display_options.get("show_confidence", False))
    box_thickness_f = safe_float(display_options.get("box_thickness"), 1.0)
    box_thickness = max(0, int(round(box_thickness_f)))
    point_size = max(0.5, safe_float(display_options.get("point_size"), 6.0))
    point_radius = max(1, int(round(point_size / 2.0)))
    point_fill = bool(display_options.get("point_fill", True))
    point_fill_use_id = bool(display_options.get("point_fill_use_id", True))
    point_fill_color = _rgb_to_bgr(display_options.get("point_fill_color", (255, 255, 0)), default=(0, 255, 255))
    point_alpha = max(0.0, min(1.0, safe_float(display_options.get("point_fill_alpha"), 150.0) / 255.0))
    id_font_size = max(1.0, safe_float(display_options.get("id_font_size"), 10.0))
    id_scale = max(0.25, id_font_size / 18.0)
    id_weight = max(1, int(round(safe_float(display_options.get("id_font_weight"), 500.0) / 500.0)))
    id_outline_width = max(1, int(round(safe_float(display_options.get("id_outline_width"), 1.0))))
    box_styles = display_options.get('marker_box_styles', {})
    for item in details.get("data", []):
        x = safe_float(item.get("x"))
        y = safe_float(item.get("y"))
        bw = safe_float(item.get("w"))
        bh = safe_float(item.get("h"))
        if not all(math.isfinite(v) for v in (x, y, bw, bh)):
            continue
        left = int(round(x - bw / 2.0))
        top = int(round(y - bh / 2.0))
        right = int(round(x + bw / 2.0))
        bottom = int(round(y + bh / 2.0))
        color = _display_class_color_bgr(item)
        id_color = _display_id_color_bgr(item.get("track_id"), id_colors)
        manual_matched = _manual_match_for_display(item)
        merge_original = bool((safe_int(item.get("merge_original_preview"), 0) == 1))
        merge_final = bool(
            (safe_int(item.get("merge_final_preview"), 0) == 1)
            or (safe_int(item.get("_bind_derived"), 0) == 1)
            or str(item.get("manual_binding_state", "")).strip().lower() == "final"
            or str(item.get("manual_match_status", "")).strip().lower() == "matched_final"
        )
        manual_matched = bool(manual_matched or merge_final)
        rgb, width = box_styles.get(safe_int(item.get('track_id'), None), (None, None))
        box_color = _rgb_to_bgr(rgb) if rgb is not None else color
        box_width = width if marker_mode == 'box' and width is not None else box_thickness_f
        item_box_thickness = max(1, int(round(box_width * (2.0 if manual_matched else 1.0)))) if box_width > 0 else 0
        item_point_radius = max(1, int(round(point_radius * (2.0 if merge_final else 1.0))))
        if marker_mode == "box":
            if merge_original:
                if use_gpu_primitives:
                    _append_rect_primitive(primitive_items, left, top, right, bottom, (0, 0, 0), max(1, box_thickness))
                else:
                    cv2.rectangle(out, (left, top), (right, bottom), (0, 0, 0), max(1, box_thickness), cv2.LINE_AA)
                if show_ids:
                    text_items.append(
                        (
                            display_track_id(item.get("track_id")),
                            (right + 2, min(out.shape[0] - 5, bottom + int(18 * id_scale))),
                            id_scale,
                            (0, 0, 0),
                            max(1, id_weight),
                            0.70 if id_outline_width else 0.0,
                        )
                    )
                continue
            if box_width > 0:
                if display_options.get('show_track_ends', True) and safe_int(item.get("is_first_frame"), 0):
                    if use_gpu_primitives:
                        _append_rect_primitive(primitive_items, left - 2, top - 2, right + 2, bottom + 2, (240, 240, 0), max(1, box_thickness))
                    else:
                        cv2.rectangle(out, (left - 2, top - 2), (right + 2, bottom + 2), (240, 240, 0), max(1, box_thickness), cv2.LINE_AA)
                if display_options.get('show_track_ends', True) and safe_int(item.get("is_last_frame"), 0):
                    if use_gpu_primitives:
                        _append_rect_primitive(primitive_items, left + 2, top + 2, right - 2, bottom - 2, (0, 0, 0), max(3, box_thickness + 2))
                    else:
                        cv2.rectangle(out, (left + 2, top + 2), (right - 2, bottom - 2), (0, 0, 0), max(3, box_thickness + 2), cv2.LINE_AA)
                if use_gpu_primitives:
                    _append_rect_primitive(primitive_items, left, top, right, bottom, box_color, item_box_thickness)
                else:
                    cv2.rectangle(out, (left, top), (right, bottom), box_color, item_box_thickness, cv2.LINE_AA)
                if manual_matched:
                    diagonal_color = color if merge_final else _manual_id_color_bgr(item.get("manual_identity"), display_options)
                    diagonal_thickness = (
                        item_box_thickness
                        if merge_final
                        else max(1, int(round(box_thickness_f * 2.0)))
                    )
                    if use_gpu_primitives:
                        _append_line_primitive(primitive_items, (left, top), (right, bottom), diagonal_color, diagonal_thickness)
                        _append_line_primitive(primitive_items, (left, bottom), (right, top), diagonal_color, diagonal_thickness)
                    else:
                        cv2.line(out, (left, top), (right, bottom), diagonal_color, diagonal_thickness, cv2.LINE_AA)
                        cv2.line(out, (left, bottom), (right, top), diagonal_color, diagonal_thickness, cv2.LINE_AA)
        elif marker_mode == "point":
            cx = int(round(x))
            cy = int(round(y))
            outline_thickness = max(0, box_thickness)
            if merge_original:
                if use_gpu_primitives:
                    _append_circle_primitive(primitive_items, (cx, cy), point_radius, (0, 0, 0), max(1, outline_thickness))
                else:
                    cv2.circle(out, (cx, cy), point_radius, (0, 0, 0), max(1, outline_thickness), cv2.LINE_AA)
                if show_ids:
                    text_items.append(
                        (
                            display_track_id(item.get("track_id")),
                            (right + 2, min(out.shape[0] - 5, bottom + int(18 * id_scale))),
                            id_scale,
                            (0, 0, 0),
                            max(1, id_weight),
                            0.70 if id_outline_width else 0.0,
                        )
                    )
                continue
            if manual_matched and not merge_final:
                matched_color = _manual_id_color_bgr(item.get("manual_identity"), display_options)
                if use_gpu_primitives:
                    _append_circle_primitive(primitive_items, (cx, cy), point_radius + max(4, outline_thickness + 2), matched_color, max(1, outline_thickness + 1))
                else:
                    cv2.circle(out, (cx, cy), point_radius + max(4, outline_thickness + 2), matched_color, max(1, outline_thickness + 1), cv2.LINE_AA)
            if point_fill:
                fill_bgr = id_color if point_fill_use_id else point_fill_color
                if use_gpu_primitives:
                    if str(item.get("class", "")).strip().lower() == "hornet":
                        _append_marker_primitive(primitive_items, (cx, cy), fill_bgr, marker="tilted_cross", size=item_point_radius * 2, thickness=max(1, item_point_radius // 2), alpha=point_alpha)
                    else:
                        _append_circle_primitive(primitive_items, (cx, cy), item_point_radius, fill_bgr, -1, alpha=point_alpha)
                else:
                    overlay = out.copy()
                    if str(item.get("class", "")).strip().lower() == "hornet":
                        cv2.drawMarker(overlay, (cx, cy), fill_bgr, markerType=cv2.MARKER_TILTED_CROSS, markerSize=item_point_radius * 2, thickness=max(1, item_point_radius // 2), line_type=cv2.LINE_AA)
                    else:
                        cv2.circle(overlay, (cx, cy), item_point_radius, fill_bgr, -1, cv2.LINE_AA)
                    cv2.addWeighted(overlay, point_alpha, out, 1.0 - point_alpha, 0.0, out)
            if outline_thickness > 0:
                if str(item.get("class", "")).strip().lower() == "hornet":
                    if use_gpu_primitives:
                        _append_marker_primitive(primitive_items, (cx, cy), color, marker="tilted_cross", size=item_point_radius * 2, thickness=max(1, item_box_thickness))
                    else:
                        cv2.drawMarker(out, (cx, cy), color, markerType=cv2.MARKER_TILTED_CROSS, markerSize=item_point_radius * 2, thickness=max(1, item_box_thickness), line_type=cv2.LINE_AA)
                else:
                    if use_gpu_primitives:
                        _append_circle_primitive(primitive_items, (cx, cy), item_point_radius, color, max(1, item_box_thickness))
                    else:
                        cv2.circle(out, (cx, cy), item_point_radius, color, max(1, item_box_thickness), cv2.LINE_AA)
        if show_confidence:
            conf = safe_float(item.get("confidence"))
            if math.isfinite(conf) and (safe_int(item.get("detected"), 0) or 0) == 1:
                text_items.append((f"{conf:.2f}%", (left, max(12, top - 3)), 0.45, color, 1, 0.40))
        if show_ids:
            text = display_track_id(item.get("track_id")) + str(item.get("_lab_marker", ""))
            text_items.append((text, (left, min(out.shape[0] - 5, bottom + int(18 * id_scale))), id_scale, id_color, max(1, id_weight), 0.70 if id_outline_width else 0.0))
    if defer_gpu_primitives:
        display_options["_deferred_render"] = True
        display_options["_deferred_primitive_items"] = primitive_items
        display_options["_deferred_text_items"] = text_items
        display_options["_deferred_show_hud"] = bool(display_options.get("show_hud", True))
        display_options["_deferred_show_camera_hud"] = bool(display_options.get("show_camera_hud", False))
        return out
    if primitive_items:
        apply_overlay_primitives_on_frame(out, primitive_items, use_gpu=use_gpu_primitives)
    draw_deferred_display_text_and_hud(out, frame_id, details, video_info, {
        "_deferred_text_items": text_items,
        "_deferred_show_hud": bool(display_options.get("show_hud", True)),
        "_deferred_show_camera_hud": bool(display_options.get("show_camera_hud", False)),
    })
    return out


def draw_deferred_display_text_and_hud(
    frame_bgr: np.ndarray,
    frame_id: int,
    details: dict[str, Any],
    video_info: dict[str, Any],
    deferred_options: dict[str, Any],
) -> np.ndarray:
    for text, org, scale, color, weight, outline_alpha in deferred_options.get("_deferred_text_items", []) or []:
        _put_text_alpha_outline(frame_bgr, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, weight, outline_alpha=outline_alpha)
    if bool(deferred_options.get("_deferred_show_hud", True)):
        _draw_display_hud(frame_bgr, frame_id, details, video_info)
    if bool(deferred_options.get("_deferred_show_camera_hud", False)):
        camera_motion = details.get("camera_motion", {}) or {}
        _draw_camera_motion_indicator(frame_bgr, camera_motion, frame_bgr.shape[1], frame_bgr.shape[0])
    return frame_bgr


def ffmpeg_quality_args(encoder_name: str, quality: int) -> list[str]:
    enc = str(encoder_name or "").strip().lower()
    qv = int(quality) if str(quality).strip() else 0
    if qv <= 0:
        return []
    if enc.endswith("_qsv"):
        return ["-global_quality", str(qv)]
    if enc in ("libx264", "libx265", "libaom-av1", "libsvtav1"):
        return ["-crf", str(qv)]
    if enc.endswith("_nvenc"):
        return ["-rc", "vbr", "-cq", str(qv), "-b:v", "0"]
    if enc.endswith("_amf"):
        return ["-quality", "quality", "-qp_i", str(qv), "-qp_p", str(qv)]
    return ["-crf", str(qv)]


def _probe_nvenc(ffmpeg: str, encoder: str, encoder_args: list[str], width: int, height: int, fps: float):
    # On some Windows drivers NVENC works with D3D11 frames even when
    # opening a CUDA context inside FFmpeg fails.
    candidates = [([], [])]
    if os.name == "nt":
        candidates.insert(0, (
            ["-init_hw_device", "d3d11va=nvenc:,vendor_id=0x10de", "-filter_hw_device", "nvenc"],
            ["format=nv12", "hwupload"],
        ))
    for device, filters in candidates:
        scale = f"scale={width + width % 2}:{height + height % 2}"
        format_args = [] if filters else ["-pix_fmt", "yuv420p"]
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", *device,
               "-f", "rawvideo", "-pixel_format", "bgr24", "-video_size", "2x2", "-framerate", str(fps),
               "-i", "-", "-frames:v", "1", "-c:v", encoder, *encoder_args,
               "-vf", ",".join([scale, *filters]),
               *format_args, "-f", "null", "-"]
        try:
            result = subprocess.run(cmd, input=bytes(2 * 2 * 3), stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=5, **_hidden_subprocess_kwargs())
            if result.returncode == 0:
                return device, filters
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def _camera_motion_matrix(motion: dict[str, Any] | None) -> np.ndarray:
    if not motion:
        return np.eye(3, dtype=float)
    if motion.get('camera_status') == 'missing_connected_reference':
        return np.full((3, 3), np.nan)
    raw_h = motion.get("homography")
    if raw_h is not None:
        try:
            matrix = np.asarray(raw_h, dtype=float).reshape(3, 3)
            if np.isfinite(matrix).all() and abs(float(matrix[2, 2])) > 1.0e-9:
                return matrix / float(matrix[2, 2])
        except (TypeError, ValueError):
            pass
        return np.full((3, 3), np.nan)
    if not bool(motion.get("active", False)):
        return np.eye(3, dtype=float)
    dx = safe_float(motion.get("dx"), 0.0)
    dy = safe_float(motion.get("dy"), 0.0)
    if not math.isfinite(dx):
        dx = 0.0
    if not math.isfinite(dy):
        dy = 0.0
    return np.array([[1.0, 0.0, float(dx)], [0.0, 1.0, float(dy)], [0.0, 0.0, 1.0]], dtype=float)


def prepare_expanded_camera_canvas(display_options: dict[str, Any] | None, width: int, height: int, total_frames: int) -> dict[str, Any] | None:
    if not display_options or not bool(display_options.get("expanded_camera_canvas", False)):
        return None
    if 'expanded_canvas_geometry' in display_options:
        geometry = display_options['expanded_canvas_geometry']
        if geometry is None:
            raise ValueError('Cannot export the expanded Camera canvas: its geometry is invalid.')
        return {**geometry, 'use_gpu': bool(display_options.get('gpu_canvas_warp', False))}
    camera_by_frame = display_options.get("camera_motion_by_frame", {}) or {}
    if not camera_by_frame:
        return None
    frames = range(1, int(total_frames) + 1)
    matrices = []
    for fid in frames:
        motion = camera_by_frame.get(fid, camera_by_frame.get(str(fid)))
        matrices.append(_camera_motion_matrix(motion if isinstance(motion, dict) else None))
    inverses = inverse_camera_matrices(matrices, strict=True)
    if np.allclose(inverses, np.eye(3), atol=1.0e-6):
        return None
    valid = projection_domain_mask(inverses, [[0, 0], [width, 0], [width, height], [0, height]])
    inverses[~valid] = np.eye(3)
    try:
        min_x, min_y, max_x, max_y = expanded_motion_bounds(
            inverses, width, height, max_pixels=max(64 * 1024 * 1024, width * height))
    except ValueError:
        min_x, min_y, max_x, max_y = 0, 0, width, height
    canvas_w, canvas_h = max_x - min_x, max_y - min_y
    if canvas_w % 2:
        canvas_w += 1
    if canvas_h % 2:
        canvas_h += 1
    offset = np.array([[1.0, 0.0, -float(min_x)], [0.0, 1.0, -float(min_y)], [0.0, 0.0, 1.0]], dtype=float)
    return {
        "width": canvas_w,
        "height": canvas_h,
        "source_fallback_frames": [frame for frame, ok in zip(frames, valid) if not ok],
        "matrices": dict(zip(frames, offset @ inverses)),
        "use_gpu": bool(display_options.get("gpu_canvas_warp", display_options.get("gpu_overlay", False))),
    }


def _torch_cuda_warp_perspective(frame: np.ndarray, matrix: np.ndarray, dsize: tuple[int, int]) -> np.ndarray:
    try:
        import torch
        import torch.nn.functional as F
    except Exception as exc:
        raise RuntimeError(f"PyTorch import failed: {exc}") from exc
    _configure_torch_cuda_runtime(torch)
    if not torch.cuda.is_available():
        raise RuntimeError("torch.cuda.is_available() is false")
    in_h, in_w = int(frame.shape[0]), int(frame.shape[1])
    out_w, out_h = int(dsize[0]), int(dsize[1])
    if in_h <= 0 or in_w <= 0 or out_h <= 0 or out_w <= 0:
        raise RuntimeError("invalid warpPerspective input/output dimensions")
    try:
        inv = np.linalg.inv(np.asarray(matrix, dtype=np.float64))
    except Exception as exc:
        raise RuntimeError(f"could not invert perspective matrix: {exc}") from exc
    device = torch.device("cuda:0")
    try:
        with torch.inference_mode():
            inv_t = torch.as_tensor(inv, dtype=torch.float32, device=device)
            ys, xs = torch.meshgrid(
                torch.arange(out_h, dtype=torch.float32, device=device),
                torch.arange(out_w, dtype=torch.float32, device=device),
                indexing="ij",
            )
            ones = torch.ones_like(xs)
            dst = torch.stack((xs.reshape(-1), ys.reshape(-1), ones.reshape(-1)), dim=0)
            src = inv_t @ dst
            denom = torch.where(src[2].abs() < 1.0e-6, torch.full_like(src[2], 1.0e-6), src[2])
            sx = src[0] / denom
            sy = src[1] / denom
            if in_w > 1:
                gx = sx / float(in_w - 1) * 2.0 - 1.0
            else:
                gx = sx * 0.0
            if in_h > 1:
                gy = sy / float(in_h - 1) * 2.0 - 1.0
            else:
                gy = sy * 0.0
            grid = torch.stack((gx, gy), dim=-1).view(1, out_h, out_w, 2)
            image = torch.from_numpy(np.ascontiguousarray(frame)).to(device=device, dtype=torch.float32)
            image = image.permute(2, 0, 1).unsqueeze(0)
            warped = F.grid_sample(image, grid, mode="bilinear", padding_mode="zeros", align_corners=True)
            return warped.squeeze(0).permute(1, 2, 0).clamp_(0, 255).to(dtype=torch.uint8).cpu().numpy()
    except Exception as exc:
        raise RuntimeError(f"PyTorch CUDA warpPerspective failed: {exc}") from exc


def _cuda_warp_perspective(frame: np.ndarray, matrix: np.ndarray, dsize: tuple[int, int]) -> np.ndarray:
    cuda = getattr(cv2, "cuda", None)
    cv2_error = ""
    if cuda is not None and hasattr(cv2, "cuda_GpuMat") and hasattr(cuda, "warpPerspective"):
        try:
            device_count = int(cuda.getCudaEnabledDeviceCount())
            if device_count > 0:
                gpu_frame = cv2.cuda_GpuMat()
                gpu_frame.upload(frame)
                warped = cuda.warpPerspective(
                    gpu_frame,
                    np.asarray(matrix, dtype=np.float32),
                    (int(dsize[0]), int(dsize[1])),
                    flags=cv2.INTER_LINEAR,
                    borderMode=cv2.BORDER_CONSTANT,
                    borderValue=(0, 0, 0),
                )
                return warped.download()
            cv2_error = "OpenCV CUDA warpPerspective has no CUDA device."
        except Exception as exc:
            cv2_error = f"OpenCV CUDA warpPerspective failed: {exc}"
    else:
        cv2_error = "OpenCV CUDA warpPerspective is unavailable."
    try:
        return _torch_cuda_warp_perspective(frame, matrix, dsize)
    except RuntimeError as exc:
        raise RuntimeError(f"GPU expanded camera canvas warp failed. {cv2_error}; {exc}") from exc


def warp_perspective_gpu(frame: np.ndarray, matrix: np.ndarray, dsize: tuple[int, int]) -> np.ndarray:
    """Warp a frame with the best available CUDA backend, raising on failure."""
    return _cuda_warp_perspective(frame, matrix, dsize)


def warp_perspective_gpu_batch(frames: list[np.ndarray], matrices: list[np.ndarray], dsize: tuple[int, int]) -> list[np.ndarray]:
    """Warp a same-size frame batch on CUDA for expanded camera canvas export."""
    return global_gpu_overlay_engine().warp_perspective_frames(frames, matrices, dsize)


def apply_expanded_camera_canvas(frame: np.ndarray, fid: int, canvas: dict[str, Any] | None) -> np.ndarray:
    if not canvas:
        return frame
    matrix = np.asarray(canvas.get("matrices", {}).get(int(fid), np.eye(3, dtype=float)), dtype=float)
    dsize = (int(canvas.get("width", frame.shape[1])), int(canvas.get("height", frame.shape[0])))
    if bool(canvas.get("use_gpu", False)):
        return _cuda_warp_perspective(frame, matrix, dsize)
    return cv2.warpPerspective(
        frame,
        matrix,
        dsize,
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(0, 0, 0),
    )


def export_annotated_video(
    video_path: str | Path | None,
    df: pd.DataFrame,
    video_info: dict[str, Any],
    output_path: str | Path,
    *,
    encoder: str = "libx264",
    quality: int = 26,
    preset: str | None = None,
    render_workers: int = 1,
    progress_callback: Callable[[int, int], None] | None = None,
    warning_callback: Callable[[str], None] | None = None,
    trail_options: dict[str, Any] | None = None,
    display_options: dict[str, Any] | None = None,
    ffmpeg_path: str | None = None,
    frame_ranges: list[tuple[int, int]] | None = None,
    playback_speed: float = 1.0,
    time_policy: str = 'legacy_cfr',
    cfr_fps: float | None = None,
    cfr_resample: bool = False,
    scan_mode: str = 'progressive',
    keep_audio: bool = False,
) -> Path:
    playback_speed = safe_float(playback_speed)
    if not math.isfinite(playback_speed) or playback_speed <= 0:
        raise ValueError("Export speed must be a positive finite number.")
    output_path = Path(output_path)
    ffmpeg_text = str(ffmpeg_path or "").strip()
    ffmpeg_exe = ffmpeg_text if ffmpeg_text else shutil.which("ffmpeg")
    if ffmpeg_exe and not Path(ffmpeg_exe).exists():
        ffmpeg_exe = shutil.which(ffmpeg_exe) or ffmpeg_exe
    if not ffmpeg_exe:
        raise RuntimeError("ffmpeg was not found on PATH.")
    fps = safe_float(video_info.get("fps"), 25.0)
    if fps <= 0:
        fps = 25.0
    cap = OrdinalVideoCapture(str(video_path), ffmpeg=ffmpeg_exe) if video_path is not None else None
    frame_pts = ()
    if cap is None:
        width, height = (int(video_info[key]) for key in ("width", "height"))
        total_frames = max(1, int(video_info.get("total_frames") or 1))
    else:
        if not cap.isOpened():
            cap.release()
            raise RuntimeError(f"Could not open video: {video_path}")
        width = int(video_info.get("width") or cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(video_info.get("height") or cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        stream_fps = safe_float(cap.get(cv2.CAP_PROP_FPS), 0.0)
        if stream_fps > 0:
            fps = stream_fps
        cap._index()
        if cap.index is not None:
            frame_pts = cap.index.pts
            total_frames = cap.index.frame_count
        else:
            total_frames = int(video_info.get("total_frames") or cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1)
    hud_video_info = dict(video_info, fps=fps, total_frames=total_frames, frame_pts=frame_pts)
    selected_ranges: list[tuple[int, int]] = []
    requested_ranges = frame_ranges if frame_ranges is not None else [(1, total_frames)]
    normalized_requested_ranges = sorted(
        (
            min(int(raw_start), int(raw_end)),
            max(int(raw_start), int(raw_end)),
        )
        for raw_start, raw_end in requested_ranges
    )
    for raw_start, raw_end in normalized_requested_ranges:
        start = max(1, min(total_frames, int(raw_start)))
        end = max(1, min(total_frames, int(raw_end)))
        if start > end:
            start, end = end, start
        if selected_ranges and start <= selected_ranges[-1][1] + 1:
            selected_ranges[-1] = (selected_ranges[-1][0], max(selected_ranges[-1][1], end))
        else:
            selected_ranges.append((start, end))
    if not selected_ranges:
        if cap is not None:
            cap.release()
        raise RuntimeError("The export frame range contains no source frames.")
    export_total_frames = sum(end - start + 1 for start, end in selected_ranges)
    export_fps = fps * playback_speed
    if len(frame_pts) > 1:
        # Some containers report the field or packet rate rather than the decoded picture rate.
        end_of_video = frame_pts[-1] + (frame_pts[-1] - frame_pts[-2])
        duration = math.fsum(
            (frame_pts[end] if end < len(frame_pts) else end_of_video) - frame_pts[start - 1]
            for start, end in selected_ranges
        )
        if math.isfinite(duration) and duration > 0:
            export_fps = (export_total_frames / duration) * playback_speed
    if not math.isfinite(export_fps) or export_fps <= 0:
        if cap is not None:
            cap.release()
        raise ValueError("The export speed does not yield a valid output frame rate.")
    from core.csv_snapshot import csv_sha256, publish_csv_pair
    from media.export_clock import TimestampedFrames, decoded_picture_rate, make_export_clock
    from tempfile import TemporaryDirectory
    clock = None
    if time_policy != 'legacy_cfr':
        try:
            if output_path.suffix.lower() not in ('.mp4', '.mov'):
                raise ValueError('Source timing and explicit CFR export require an MP4 or MOV file.')
            import av  # Check the timestamped feed before opening the renderer.
            clock = make_export_clock(ffmpeg_exe, video_path, selected_ranges, total_frames, mode=time_policy,
                                      fps=cfr_fps, speed=playback_speed, keep_audio=keep_audio,
                                      input_fps=decoded_picture_rate(frame_pts, fps),
                                      cfr_resample=cfr_resample, scan_mode=scan_mode)
            export_total_frames = len(clock.frames)
            export_fps = float(clock.rate)
        except Exception:
            if cap is not None:
                cap.release()
            raise
    elif keep_audio:
        if cap is not None:
            cap.release()
        raise ValueError('Choose Source timing to keep audio.')
    export_backend = str(
        (display_options or {}).get("overlay_export_backend", "Auto")
    ).strip().lower()
    qt_raster = export_backend == 'qt raster'
    retained_gl_export = export_backend in {"auto", "opengl", "qt raster"}
    final_options = dict(display_options or {})
    if final_options.get('metric_grid'):
        final_options['metric_grid'] = dict(final_options['metric_grid'])
    display_options = dict(final_options, show_hud=False, show_camera_hud=False)
    if final_options.get('metric_axes'):
        display_options['show_axes'] = False
    from PySide6.QtGui import QGuiApplication
    export_qt_app = QGuiApplication.instance() or QGuiApplication([])
    from rendering.export_annotations import crop_bounds, deinterlace_source_picture, finish_export_frame
    from rendering.qt_export_renderer import OffscreenQtCompositor
    prepared_trail_options = None
    if not retained_gl_export:
        if warning_callback and getattr((display_options or {}).get('_retained_trail_config'), 'shader', False):
            warning_callback('Export shader fallback: CPU export uses the existing trail renderer.')
        prepared_trail_options = prepare_configured_trail_options(df, trail_options)
        if prepared_trail_options:
            prepared_trail_options = dict(prepared_trail_options)
            prepared_trail_options["render_workers"] = max(1, int(render_workers or 1))
        prepared_trail_options = prepare_simple_trail_overlays(
            prepared_trail_options,
            width,
            height,
        )
    frame_details_all = (
        {}
        if retained_gl_export
        else dataframe_to_frame_details(df, frame_ranges=selected_ranges)
    )
    try:
        expanded_canvas = prepare_expanded_camera_canvas(display_options, width, height, total_frames)
        output_width = int(expanded_canvas.get("width", width)) if expanded_canvas else int(width)
        output_height = int(expanded_canvas.get("height", height)) if expanded_canvas else int(height)
        bounds = crop_bounds(final_options.get('frame_rect'), output_width, output_height)
        keep_fields = bool(clock and clock.scan_mode == 'source' and clock.scan_fields)
        if keep_fields and (expanded_canvas or encoder != 'libx264' or bounds[1] % 2 or bounds[3] % 4):
            raise ValueError('Keep source fields requires libx264, no expanded canvas, an even crop top, and a crop height divisible by four.')
    except ValueError:
        if cap is not None:
            cap.release()
        raise
    retained_overlay_store: OverlayDataStore | None = None
    retained_trail_store: TrailOverlayStore | None = None
    retained_overlay_style: OverlayStyle | None = None
    retained_trail_config: TrailRenderConfig | None = None
    retained_match_colors: dict[int, tuple[int, int, int, int]] = {}
    gl_compositor: OffscreenGlCompositor | None = None
    if retained_gl_export:
        try:
            options = dict(display_options or {})
            retained_overlay_style = options.get("_retained_overlay_style")
            if not isinstance(retained_overlay_style, OverlayStyle):
                retained_overlay_style = OverlayStyle(
                    marker_mode=str(options.get("marker_mode", "box")),
                    box_width=max(0.0, safe_float(options.get("box_thickness"), 1.0)),
                    point_size=max(0.5, safe_float(options.get("point_size"), 7.0)),
                    show_ids=bool(options.get("show_ids", True)),
                    show_confidence=bool(options.get("show_confidence", False)),
                    id_font_size=max(1.0, safe_float(options.get("id_font_size"), 12.0)),
                    id_font_weight=max(1, safe_int(options.get("id_font_weight"), 500) or 500),
                    id_outline_width=max(
                        0.0,
                        safe_float(options.get("id_outline_width"), 1.0),
                    ),
                    id_outline_rgba=(
                        *tuple(
                            int(value)
                            for value in options.get("id_outline_color", (0, 0, 0))[:3]
                        ),
                        255,
                    ),
                    id_colors=dict(options.get("id_colors", {})),
                    box_styles=options.get("marker_box_styles", {}),
                    show_track_ends=bool(options.get('show_track_ends', True)),
                    track_labels=options.get('track_labels', {}),
                    text_placements=options.get('text_placements', {}),
                )
            retained_trail_config = options.get("_retained_trail_config")
            if not isinstance(retained_trail_config, TrailRenderConfig):
                retained_trail_config = TrailRenderConfig()
            if qt_raster and retained_trail_config.shader:
                from dataclasses import replace
                retained_trail_config = replace(retained_trail_config, shader=False)
                if warning_callback and retained_trail_config.enabled:
                    warning_callback('Trail shader unavailable in Qt raster export; using raster trails.')
            if retained_trail_config.shader and warning_callback and any(spec.enabled and 'wav' in spec.line_style.lower()
                    for spec in (retained_trail_config.before,retained_trail_config.after)):
                warning_callback('Export shader fallback: wavy trails use the existing renderer.')
            retained_match_colors = {
                int(key): tuple(int(part) for part in list(value)[:4])
                for key, value in dict(
                    options.get("_retained_match_colors", {})
                ).items()
            }
            retained_overlay_store = OverlayDataStore(
                packet_cache_bytes=max(
                    16,
                    safe_int(options.get("overlay_packet_cache_mib"), 256) or 256,
                )
                * 1024
                * 1024
            )
            revision = 1
            retained_overlay_store.install_snapshot(
                OverlayDataStore.compile_dataframe(df, revision=revision),
                OverlayDataStore.compile_manual_points(
                    options.get("manual_points_by_frame") or {},
                    revision=revision,
                ),
            )
            retained_trail_store = TrailOverlayStore(
                cache_bytes=max(
                    32,
                    safe_int(options.get("overlay_packet_cache_mib"), 256) or 256,
                )
                * 1024
                * 1024
            )
            retained_trail_store.install_snapshot(
                TrailOverlayStore.compile_sources(
                    df,
                    options.get("manual_points_by_frame") or {},
                    revision=revision,
                    camera_motion=(trail_options or {}).get('camera_motion'),
                )
            )
            compositor_type = OffscreenQtCompositor if qt_raster else OffscreenGlCompositor
            gl_compositor = compositor_type((output_width, output_height))
        except Exception as exc:
            if gl_compositor is not None:
                try:
                    gl_compositor.close()
                except Exception:
                    pass
                gl_compositor = None
            if cap is not None:
                cap.release()
            raise RuntimeError(
                f"{'Qt raster' if qt_raster else 'OpenGL'} export initialization failed. No fallback was applied. "
                "Choose Export backend CPU to retry. "
                f"Details: {exc}"
            ) from exc
    encoder_args = []
    encoder_name = str(encoder)
    preset_text = str(preset or "").strip()
    if preset_text:
        encoder_args.extend(["-preset", preset_text])
    encoder_args.extend(ffmpeg_quality_args(encoder_name, int(quality)))
    if keep_fields:
        order = next(iter(clock.scan_fields.values()))
        encoder_args += ['-flags', '+ilme+ildct', '-x264-params', 'bff=1' if order else 'tff=1']
    device_args = []
    filters = ['pad=ceil(iw/2)*2:ceil(ih/2)*2'] if bounds[2] % 2 or bounds[3] % 2 else []
    pixel_format_args = ["-pix_fmt", "yuv420p"]
    if encoder_name.endswith("_nvenc"):
        nvenc = _probe_nvenc(ffmpeg_exe, encoder_name, encoder_args, bounds[2], bounds[3], export_fps)
        if nvenc is None:
            if warning_callback:
                warning_callback("NVENC unavailable. Export is using libx264.")
            encoder_name = "libx264"
            encoder_args = ["-preset", "veryfast", *ffmpeg_quality_args(encoder_name, int(quality))]
        else:
            device_args, hardware_filters = nvenc
            if hardware_filters:
                filters.extend(hardware_filters)
                pixel_format_args = []
    staging = TemporaryDirectory(dir=output_path.parent, prefix='.reviewer-export-')
    staged_video = Path(staging.name) / output_path.name
    timestamped_feed = clock is not None
    rate = str(clock.rate) if clock is not None else str(export_fps)
    feed = (['-f', 'nut'] if timestamped_feed else [
        '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{bounds[2]}x{bounds[3]}', '-framerate', rate])
    streams = clock.audio_args(video_path) if clock is not None else ['-an']
    timing = (['-fps_mode', 'passthrough', '-enc_time_base', '1:1000000', '-bf', '0'] if timestamped_feed else [])
    if clock is not None:
        timing += ['-video_track_timescale', '1000000']
    ffmpeg_cmd = [ffmpeg_exe, '-y', '-hide_banner', '-loglevel', 'error', *device_args,
                  *(['-copyts'] if timestamped_feed else []), *feed, '-i', '-', *streams,
                  '-c:v', encoder_name, '-threads', '0', *encoder_args, *timing,
                  *(['-vf', ','.join(filters)] if filters else []), *pixel_format_args, str(staged_video)]
    timestamped = None
    try:
        proc = subprocess.Popen(
            ffmpeg_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            **_hidden_subprocess_kwargs(),
        )
        if timestamped_feed:
            timestamped = TimestampedFrames(proc.stdin, bounds[2], bounds[3], clock.rate)
    except Exception:
        if 'proc' in locals():
            proc.kill()
            proc.communicate()
        staging.cleanup()
        if cap is not None:
            cap.release()
        if gl_compositor is not None:
            try:
                gl_compositor.close()
            except Exception:
                pass
        raise
    retained_packet_executor: ThreadPoolExecutor | None = None
    if gl_compositor is not None:
        requested_packet_workers = safe_int(
            (display_options or {}).get("overlay_packet_workers"),
            0,
        ) or 0
        # The retained packet builder shares Python text/layout and LRU state.
        # The v39 real-bout benchmark found one worker faster than 2-4 workers.
        automatic_packet_workers = 1
        packet_workers = (
            automatic_packet_workers
            if requested_packet_workers <= 0
            else max(1, min(32, int(requested_packet_workers)))
        )
        retained_packet_executor = ThreadPoolExecutor(
            max_workers=packet_workers,
            thread_name_prefix="overlay-export-packet",
        )
    output_pictures = {row[0] for row in clock.frames} if clock and clock.frame_mapping == 'drop_only' else None
    deinterlace_fields = clock.scan_fields if clock and clock.scan_mode == 'progressive' else {}

    def iter_export_source_frames():
        for start, end in selected_ranges:
            if cap is None:
                for frame_id in range(start, end + 1):
                    if output_pictures is None or frame_id in output_pictures:
                        yield frame_id, np.zeros((height, width, 3), dtype=np.uint8)
                continue
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(start) - 1)
            frame_id = int(start) - 1
            while frame_id < int(end):
                ret, frame = cap.read()
                if not ret:
                    raise RuntimeError(
                        f"Could not decode source frame {frame_id + 1} in export range {start}-{end}."
                    )
                frame_id += 1
                if output_pictures is not None and frame_id not in output_pictures:
                    continue
                if frame_id in deinterlace_fields:
                    frame = deinterlace_source_picture(frame, deinterlace_fields[frame_id])
                yield frame_id, frame

    frame_iter = iter_export_source_frames()
    written_frames = 0

    def export_details(fid: int) -> dict[str, Any]:
        if retained_overlay_store is not None:
            details = {
                "class_counts": retained_overlay_store.frame_class_counts(int(fid)),
            }
        else:
            details = dict(frame_details_all.get(int(fid), {}))
        if display_options:
            camera_by_frame = display_options.get("camera_motion_by_frame", {}) or {}
            camera_motion = camera_by_frame.get(int(fid), camera_by_frame.get(str(int(fid))))
            if isinstance(camera_motion, dict):
                details["camera_motion"] = dict(camera_motion)
        return details

    def retained_gl_request(
        fid: int,
        frame_bgr: np.ndarray,
    ) -> OffscreenFrameRequest:
        if (
            retained_overlay_store is None
            or retained_trail_store is None
            or retained_overlay_style is None
            or retained_trail_config is None
        ):
            raise RuntimeError("The retained OpenGL export stores are unavailable.")
        trail_geometry = (
            retained_trail_store.build_geometry(fid, retained_trail_config, (trail_options or {}).get('camera_motion'))
            if retained_trail_config.enabled
            else None
        )
        packet = retained_overlay_store.build_packet(
            fid,
            generation=fid,
            image_size=(width, height),
            style=retained_overlay_style,
            manual_points=None,
            trail_geometry=trail_geometry,
            matched_uid_colors=retained_match_colors,
        )
        source_to_output = (
            np.asarray(
                expanded_canvas.get("matrices", {}).get(
                    int(fid),
                    np.eye(3, dtype=float),
                ),
                dtype=np.float32,
            )
            if expanded_canvas
            else None
        )
        packet = _augment_gl_export_packet(
            packet,
            int(fid),
            export_details(int(fid)),
            video_info,
            dict(display_options or {}),
            (output_width, output_height),
        )
        return OffscreenFrameRequest(
            frame_id=int(fid),
            frame_bgr=frame_bgr,
            packet=packet,
            source_to_output=source_to_output,
        )

    def render_pre_expanded_frame(fid: int, trail_frame: np.ndarray, details: dict[str, Any]) -> np.ndarray:
        if not display_options:
            return trail_frame
        pre_options = dict(display_options)
        pre_options["show_hud"] = False
        pre_options["show_camera_hud"] = False
        pre_options["show_axes"] = False
        return render_display_configured_frame(trail_frame, fid, details, video_info, pre_options)

    def finish_expanded_frame(fid: int, rendered: np.ndarray, details: dict[str, Any]) -> np.ndarray:
        if display_options:
            if bool(display_options.get("show_axes", False)):
                _draw_display_axes(rendered, video_info, display_options)
            if bool(display_options.get("show_hud", True)):
                _draw_display_hud(rendered, fid, details, video_info)
            if bool(display_options.get("show_camera_hud", False)):
                _draw_camera_motion_indicator(rendered, details.get("camera_motion", {}) or {}, rendered.shape[1], rendered.shape[0])
        return rendered

    def final_render_export_frame(fid: int, trail_frame: np.ndarray) -> np.ndarray:
        details = export_details(fid)
        if display_options:
            if expanded_canvas:
                rendered = render_pre_expanded_frame(fid, trail_frame, details)
                rendered = apply_expanded_camera_canvas(rendered, fid, expanded_canvas)
                return finish_expanded_frame(fid, rendered, details)
            return render_display_configured_frame(trail_frame, fid, details, video_info, display_options)
        return render_annotated_frame(
            trail_frame,
            fid,
            details,
            video_info,
            id_color_map=(prepared_trail_options or {}).get("id_colors") if prepared_trail_options else None,
        )

    def render_display_stage(
        fid: int,
        trail_frame: np.ndarray,
        details: dict[str, Any],
        options: dict[str, Any],
    ) -> tuple[np.ndarray, list[dict[str, Any]], dict[str, Any]]:
        stage_options = dict(options)
        if bool(stage_options.get("gpu_primitives", stage_options.get("gpu_overlay", False))):
            stage_options["_defer_gpu_primitives"] = True
        rendered = render_display_configured_frame(trail_frame, fid, details, video_info, stage_options)
        primitives = list(stage_options.get("_deferred_primitive_items", []) or [])
        return rendered, primitives, stage_options

    camera_trails_on_canvas = bool(expanded_canvas and (prepared_trail_options or {}).get('camera_motion') is not None)

    def render_export_frame(fid: int, frame_bgr: np.ndarray) -> np.ndarray:
        if camera_trails_on_canvas:
            return render_export_batch([(fid, frame_bgr)])[0][1]
        trail_frame = draw_configured_trajectory_trails(frame_bgr, df, fid, prepared_trail_options)
        if isinstance(trail_frame, tuple):
            trail_frame = trail_frame[0]
        return final_render_export_frame(fid, trail_frame)

    def render_export_batch(batch: list[tuple[int, np.ndarray]]) -> list[tuple[int, np.ndarray]]:
        if not batch:
            return []
        if gl_compositor is not None:
            if retained_packet_executor is None:
                requests = [
                    retained_gl_request(int(fid), frame)
                    for fid, frame in batch
                ]
            else:
                requests = list(
                    retained_packet_executor.map(
                        lambda item: retained_gl_request(int(item[0]), item[1]),
                        batch,
                    )
                )
            rendered = gl_compositor.render_batch(requests)
            error = '' if qt_raster else gl_compositor.overlay_renderer.temporal_error
            if error and warning_callback and not getattr(gl_compositor,'_shader_warned',False):
                warning_callback('Export shader fallback: '+error)
                gl_compositor._shader_warned=True
            return [(int(fid), frame) for fid, frame in rendered]
        staged_frames: list[np.ndarray] = []
        staged_trails: list[list[dict[str, Any]]] = []
        staged_ids: list[int] = []
        for fid, frame_bgr in batch:
            if prepared_trail_options:
                trail_frame, dynamic_trails = draw_configured_trajectory_trails(
                    frame_bgr,
                    df,
                    fid,
                    prepared_trail_options,
                    return_dynamic_trails=True,
                )
                staged_frames.append(trail_frame)
                staged_trails.append(dynamic_trails)
            else:
                staged_frames.append(frame_bgr)
                staged_trails.append([])
            staged_ids.append(int(fid))
        if any(staged_trails) and not camera_trails_on_canvas:
            draw_vector_trails_on_frames_batch(
                staged_frames,
                staged_trails,
                use_gpu=bool((prepared_trail_options or {}).get("gpu_overlay", False)),
                workers=max(1, safe_int((prepared_trail_options or {}).get("render_workers"), 1) or 1),
                use_gpu_raster=bool((prepared_trail_options or {}).get("gpu_rasterize", False)),
            )
        if expanded_canvas and display_options:
            details_by_frame = [export_details(fid) for fid in staged_ids]
            pre_frames: list[np.ndarray] = []
            pre_primitives: list[list[dict[str, Any]]] = []
            pre_options_by_frame: list[dict[str, Any]] = []
            for fid, frame, details in zip(staged_ids, staged_frames, details_by_frame):
                pre_options = dict(display_options)
                pre_options["show_hud"] = False
                pre_options["show_camera_hud"] = False
                pre_options["show_axes"] = False
                rendered, primitives, stage_options = render_display_stage(fid, frame, details, pre_options)
                pre_frames.append(rendered)
                pre_primitives.append(primitives)
                pre_options_by_frame.append(stage_options)
            apply_overlay_primitives_on_frames_batch(
                pre_frames,
                pre_primitives,
                use_gpu=bool((display_options or {}).get("gpu_primitives", (display_options or {}).get("gpu_overlay", False))),
            )
            for frame, fid, details, stage_options in zip(pre_frames, staged_ids, details_by_frame, pre_options_by_frame):
                if bool(stage_options.get("_deferred_render", False)):
                    draw_deferred_display_text_and_hud(frame, fid, details, video_info, stage_options)
            matrices = [
                np.asarray(expanded_canvas.get("matrices", {}).get(int(fid), np.eye(3, dtype=float)), dtype=float)
                for fid in staged_ids
            ]
            dsize = (int(expanded_canvas.get("width", output_width)), int(expanded_canvas.get("height", output_height)))
            if bool(expanded_canvas.get("use_gpu", False)) and len(pre_frames) > 1:
                try:
                    warped_frames = warp_perspective_gpu_batch(pre_frames, matrices, dsize)
                except Exception:
                    warped_frames = [
                        apply_expanded_camera_canvas(frame, fid, expanded_canvas)
                        for fid, frame in zip(staged_ids, pre_frames)
                    ]
            else:
                warped_frames = [
                    apply_expanded_camera_canvas(frame, fid, expanded_canvas)
                    for fid, frame in zip(staged_ids, pre_frames)
                ]
            if camera_trails_on_canvas and any(staged_trails):
                from core.camera_geometry import transform_trail_polylines

                canvas_trails = [transform_trail_polylines(trails, matrix)
                                 for trails, matrix in zip(staged_trails, matrices)]
                draw_vector_trails_on_frames_batch(
                    warped_frames, canvas_trails,
                    use_gpu=bool(prepared_trail_options.get('gpu_overlay', False)),
                    workers=max(1, safe_int(prepared_trail_options.get('render_workers'), 1) or 1),
                    use_gpu_raster=bool(prepared_trail_options.get('gpu_rasterize', False)),
                )
            return [
                (fid, finish_expanded_frame(fid, frame, details))
                for fid, frame, details in zip(staged_ids, warped_frames, details_by_frame)
            ]
        if display_options:
            details_by_frame = [export_details(fid) for fid in staged_ids]
            rendered_frames: list[np.ndarray] = []
            primitives_by_frame: list[list[dict[str, Any]]] = []
            stage_options_by_frame: list[dict[str, Any]] = []
            for fid, frame, details in zip(staged_ids, staged_frames, details_by_frame):
                rendered, primitives, stage_options = render_display_stage(fid, frame, details, display_options)
                rendered_frames.append(rendered)
                primitives_by_frame.append(primitives)
                stage_options_by_frame.append(stage_options)
            apply_overlay_primitives_on_frames_batch(
                rendered_frames,
                primitives_by_frame,
                use_gpu=bool((display_options or {}).get("gpu_primitives", (display_options or {}).get("gpu_overlay", False))),
            )
            for frame, fid, details, stage_options in zip(rendered_frames, staged_ids, details_by_frame, stage_options_by_frame):
                if bool(stage_options.get("_deferred_render", False)):
                    draw_deferred_display_text_and_hud(frame, fid, details, video_info, stage_options)
            return list(zip(staged_ids, rendered_frames))
        return [(fid, final_render_export_frame(fid, frame)) for fid, frame in zip(staged_ids, staged_frames)]

    def write_frame(fid: int, annotated_frame: np.ndarray) -> None:
        nonlocal written_frames
        if proc.stdin is None:
            raise RuntimeError("ffmpeg stdin is not writable.")
        matrix = expanded_canvas.get('matrices', {}).get(int(fid)) if expanded_canvas else None
        detail = export_details(fid)
        if expanded_canvas and fid in expanded_canvas.get('source_fallback_frames', ()):
            detail = dict(detail, camera_motion=dict(detail.get('camera_motion') or {}, camera_status='source_fallback'))
        annotated_frame = finish_export_frame(annotated_frame, fid, hud_video_info, detail,
                                               final_options, bounds, matrix)
        try:
            if timestamped is None:
                proc.stdin.write(annotated_frame.tobytes())
            else:
                planned, _, pts, _ = clock.frames[written_frames]
                if planned != fid:
                    raise RuntimeError(f'Expected source frame {planned}, decoded {fid}.')
                timestamped.write(np.ascontiguousarray(annotated_frame), pts)
        except BrokenPipeError as exc:
            try:
                proc.stdin.close()
            except Exception:
                pass
            proc.stdin = None
            try:
                _stdout, stderr_bytes = proc.communicate(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                _stdout, stderr_bytes = proc.communicate()
            stderr = (stderr_bytes or b"").decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"FFmpeg stopped while writing source frame {fid} with encoder '{encoder_name}'. "
                f"{stderr or 'FFmpeg returned no diagnostic output.'}"
            ) from exc
        written_frames += 1
        if progress_callback:
            # Reserve 100% for pipe finalization and GL/context teardown. A
            # progress window showing 100% while ffmpeg is still flushing is
            # indistinguishable from an application hang.
            reported = int(written_frames)
            if int(export_total_frames) > 0 and reported >= int(export_total_frames):
                reported = max(0, int(export_total_frames) - 1)
            progress_callback(reported, export_total_frames)

    try:
        workers = max(1, int(render_workers or 1))
        gpu_export_path = bool(
            gl_compositor is not None
            or retained_gl_export
            or
            (prepared_trail_options or {}).get("gpu_overlay", False)
            or (display_options or {}).get("gpu_overlay", False)
            or (expanded_canvas and expanded_canvas.get("use_gpu", False))
        )
        export_batch_size = safe_int(
            (display_options or {}).get("overlay_export_batch")
            or os.environ.get("ANNOTATION_REVIEWER_EXPORT_BATCH"),
            16,
        )
        export_batch_size = max(1, min(256, int(export_batch_size or 16)))
        if gpu_export_path and (export_batch_size > 1 or gl_compositor is not None):
            decode_queue_size = safe_int(
                (display_options or {}).get("overlay_export_decode_queue")
                or os.environ.get("ANNOTATION_REVIEWER_EXPORT_DECODE_BATCH_QUEUE"),
                3,
            )
            decode_queue_size = max(1, min(8, int(decode_queue_size or 3)))
            batch_queue: "queue.Queue[list[tuple[int, np.ndarray]] | None]" = queue.Queue(maxsize=decode_queue_size)
            decode_errors: list[BaseException] = []
            decode_stop = threading.Event()

            def put_decoded_batch(batch_value: list[tuple[int, np.ndarray]] | None) -> None:
                while True:
                    try:
                        batch_queue.put(batch_value, timeout=0.05)
                        return
                    except queue.Full:
                        if decode_stop.is_set():
                            return

            def decode_batches() -> None:
                try:
                    while not decode_stop.is_set():
                        batch: list[tuple[int, np.ndarray]] = []
                        while len(batch) < export_batch_size and not decode_stop.is_set():
                            try:
                                fid, frame = next(frame_iter)
                            except StopIteration:
                                break
                            batch.append((fid, frame))
                        if batch:
                            put_decoded_batch(batch)
                        if len(batch) < export_batch_size:
                            break
                except BaseException as exc:
                    decode_errors.append(exc)
                finally:
                    put_decoded_batch(None)

            decoder = threading.Thread(target=decode_batches, name="annotation-export-decode", daemon=True)
            decoder.start()
            try:
                while True:
                    batch = batch_queue.get()
                    if batch is None:
                        break
                    for fid, annotated in render_export_batch(batch):
                        write_frame(fid, annotated)
                if decode_errors:
                    raise RuntimeError(f"export decode worker failed: {decode_errors[0]}") from decode_errors[0]
            finally:
                decode_stop.set()
                decoder.join(timeout=3.0)
        elif workers <= 1:
            for fid, frame in frame_iter:
                write_frame(fid, render_export_frame(fid, frame))
        else:
            pending_multiplier_default = 6 if gpu_export_path else 3
            pending_multiplier = safe_int(os.environ.get("ANNOTATION_REVIEWER_EXPORT_PENDING_MULTIPLIER"), pending_multiplier_default)
            pending_multiplier = max(2, min(16, int(pending_multiplier or pending_multiplier_default)))
            max_pending = max(2, workers * pending_multiplier)
            read_done = False
            pending: deque[tuple[int, Any]] = deque()
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="annotation-export") as executor:
                while pending or not read_done:
                    while not read_done and len(pending) < max_pending:
                        try:
                            fid, frame = next(frame_iter)
                        except StopIteration:
                            read_done = True
                            break
                        pending.append((fid, executor.submit(render_export_frame, fid, frame)))
                    if pending:
                        fid, future = pending.popleft()
                        write_frame(fid, future.result())
        if written_frames != export_total_frames:
            raise RuntimeError(f'Export wrote {written_frames} of {export_total_frames} source frames.')
        if timestamped is not None:
            timestamped.close()
        if proc.stdin is not None:
            proc.stdin.close()
            proc.stdin = None
        finalize_timeout = max(
            10.0,
            float(os.environ.get("ANNOTATION_REVIEWER_EXPORT_FINALIZE_TIMEOUT", "120")),
        )
        try:
            _stdout, stderr_bytes = proc.communicate(timeout=finalize_timeout)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            _stdout, stderr_bytes = proc.communicate()
            stderr = (stderr_bytes or b"").decode("utf-8", errors="replace")
            raise RuntimeError(
                f"ffmpeg did not finish within {finalize_timeout:.0f} seconds: {stderr}"
            ) from exc
        stderr = (stderr_bytes or b"").decode("utf-8", errors="replace")
        rc = int(proc.returncode or 0)
        if rc != 0:
            raise RuntimeError(f"ffmpeg failed with code {rc}: {stderr}")
        if retained_packet_executor is not None:
            retained_packet_executor.shutdown(wait=True, cancel_futures=True)
            retained_packet_executor = None
        if gl_compositor is not None:
            gl_compositor.close()
            gl_compositor = None
        if progress_callback:
            progress_callback(int(export_total_frames), int(export_total_frames))
        if clock is None:
            staged_video.replace(output_path)
        else:
            import json

            digest = csv_sha256(staged_video)
            staged_metadata = staged_video.with_suffix('.timing.json')
            details = dict(clock.metadata(), video_sha256=digest)
            staged_metadata.write_text(json.dumps(details, indent=2), encoding='utf-8')
            publish_csv_pair(output_path, output_path.with_suffix('.timing.json'), staged_video, staged_metadata, digest)
    finally:
        if cap is not None:
            cap.release()
        if retained_packet_executor is not None:
            retained_packet_executor.shutdown(wait=True, cancel_futures=True)
        if gl_compositor is not None:
            try:
                gl_compositor.close()
            except Exception:
                pass
        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            proc.kill()
            proc.wait()
        if timestamped is not None and timestamped.container is not None:
            try:
                timestamped.close()
            except (OSError, ValueError):
                pass
        staging.cleanup()
    return output_path
