from __future__ import annotations

"""Typed scale calibration shared by Annotation Reviewer and analysis code.

The module distinguishes five final metric model classes:
``uniform``, ``projective_1d``, ``local_field``, ``affine`` and
``homography``.  User-drawn calibration lines may exist without any length;
those lines can still participate in explicit real-angle constraints.  Image
angles are never treated as real-plane angles unless the user records such a
constraint.

Only entered metric information is used.  If the available constraints do not
fully identify an affine/projective metric, the calibration remains a 1-D or
local-field model rather than fabricating a 2-D transform.
"""

import copy
import json
import math
from typing import Any, Iterable, Sequence

import numpy as np

DISPLAY_DECIMALS = 3
MODEL_TYPES = ("uniform", "projective_1d", "local_field", "affine", "homography")
LINE_FIT_TYPES = ("uniform_1d", "projective_1d")
DEFAULT_SPACE = "source"
VALID_SPACES = {"source", "camera_canvas"}

# Numerical/model-selection tolerances.  These are intentionally strict enough
# that a user-entered scale variation is not silently collapsed to uniform.
UNIFORM_REL_TOL = 1.0e-4
RANK_REL_TOL = 1.0e-7
FIT_LENGTH_REL_TOL = 0.01
FIT_ANGLE_DEG_TOL = 0.5
HOMOGRAPHY_IMPROVEMENT_RATIO = 0.80
LM_MAX_ITER = 80
_INPUT_TO_SCALE = "input_to_scale_px"


class _DerivedCalibration(dict):
    """A normalized in-memory calibration. Serialized mappings are always validated."""


def _finite_float(value: Any, default: float = math.nan) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _trapezoid(y: Any, x: Any, *, axis: int = -1) -> Any:
    """NumPy 1.x/2.x compatible trapezoidal integration."""
    integrate = getattr(np, "trapezoid", None)
    if integrate is None:
        integrate = getattr(np, "trapz")
    return integrate(y, x=x, axis=axis)


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def _copy_jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value))


def _point(raw: Any) -> list[float] | None:
    try:
        x, y = raw[:2]
    except Exception:
        return None
    xf, yf = _finite_float(x), _finite_float(y)
    if not (math.isfinite(xf) and math.isfinite(yf)):
        return None
    return [float(xf), float(yf)]


def _straighten_line_points(points: Sequence[Sequence[float]]) -> list[list[float]]:
    """Project all intermediate control points onto the endpoint-defined straight line.

    A calibration line is semantically one physical straight ruler/radius.  Middle
    points are tick/control positions on that same line, never polyline vertices.
    Keeping them exactly collinear prevents one slightly misplaced middle click from
    creating artificial 2-D directions and falsely increasing affine/homography
    constraint rank.
    """
    pts = np.asarray(points, dtype=float)
    if pts.ndim != 2 or pts.shape[0] < 2 or pts.shape[1] < 2:
        return [[float(v[0]), float(v[1])] for v in points]
    a = pts[0, :2].copy()
    b = pts[-1, :2].copy()
    d = b - a
    denom = float(np.dot(d, d))
    if denom <= 1e-12:
        return [[float(v[0]), float(v[1])] for v in pts[:, :2]]
    if len(pts) == 2:
        return [[float(a[0]), float(a[1])], [float(b[0]), float(b[1])]]
    raw_t = np.asarray([float(np.dot(pt[:2] - a, d) / denom) for pt in pts], dtype=float)
    raw_t[0], raw_t[-1] = 0.0, 1.0
    # Preserve point order and keep every middle point strictly between its
    # neighbors.  Normal user edits are already ordered; this is primarily a
    # defensive cleanup for legacy/non-collinear saved data.
    eps = min(1e-5, 0.1 / max(2, len(pts)))
    t = raw_t.copy()
    for i in range(1, len(t) - 1):
        lo = t[i - 1] + eps
        hi = 1.0 - eps * (len(t) - 1 - i)
        t[i] = min(max(float(t[i]), lo), hi)
    for i in range(len(t) - 2, 0, -1):
        hi = t[i + 1] - eps
        lo = eps * i
        t[i] = min(max(float(t[i]), lo), hi)
    out = [a + float(tv) * d for tv in t]
    return [[float(v[0]), float(v[1])] for v in out]


def _normalize_length_records(raw: Any, point_count: int) -> list[dict[str, float | int]]:
    """Normalize sparse segment-length records.

    New canonical form is ``[{"segment": i, "cm": value}, ...]``.  Legacy
    dense ``segments_cm=[...]`` is accepted and converted.
    """
    max_seg = max(0, int(point_count) - 1)
    result: dict[int, float] = {}
    if raw is None:
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if isinstance(raw, (list, tuple)):
        # New sparse object form.
        if any(isinstance(item, dict) for item in raw):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                idx = int(_finite_float(item.get("segment"), -1))
                cm = _finite_float(item.get("cm"))
                if 0 <= idx < max_seg and math.isfinite(cm) and cm > 0:
                    result[idx] = float(cm)
        else:
            # Legacy dense list.
            for idx, value in enumerate(raw[:max_seg]):
                cm = _finite_float(value)
                if math.isfinite(cm) and cm > 0:
                    result[idx] = float(cm)
    return [{"segment": int(idx), "cm": float(result[idx])} for idx in sorted(result)]


def _length_map(line: dict[str, Any]) -> dict[int, float]:
    return {
        int(item["segment"]): float(item["cm"])
        for item in list(line.get("lengths_cm", []) or [])
        if isinstance(item, dict)
        and 0 <= int(_finite_float(item.get("segment"), -1)) < max(0, len(line.get("points", [])) - 1)
        and math.isfinite(_finite_float(item.get("cm")))
        and _finite_float(item.get("cm")) > 0
    }


def normalize_line(line: Any, *, fallback_id: str | None = None) -> dict[str, Any] | None:
    if not isinstance(line, dict):
        return None
    points = [p for p in (_point(raw) for raw in list(line.get("points", []) or [])) if p is not None]
    if len(points) < 2:
        return None
    points = _straighten_line_points(points)
    line_id = str(line.get("id", fallback_id or "") or fallback_id or "").strip()
    if not line_id:
        line_id = "L1"
    raw_lengths = line.get("lengths_cm")
    if raw_lengths is None:
        raw_lengths = line.get("segments_cm", line.get("segment_cm"))
    lengths = _normalize_length_records(raw_lengths, len(points))
    # Legacy total length: distribute only when every segment was implicitly
    # intended to be known.  New lines never use length_cm as a default.
    if not lengths and "length_cm" in line:
        total = _finite_float(line.get("length_cm"))
        if math.isfinite(total) and total > 0:
            pix = [
                math.hypot(points[i + 1][0] - points[i][0], points[i + 1][1] - points[i][1])
                for i in range(len(points) - 1)
            ]
            denom = sum(pix)
            if denom > 1e-12:
                lengths = [
                    {"segment": i, "cm": float(total * length / denom)}
                    for i, length in enumerate(pix)
                ]
    out: dict[str, Any] = {"id": line_id, "points": points}
    if lengths:
        out["lengths_cm"] = lengths
    for key in ("reference_frame", "placement_frame"):
        frame = line.get(key)
        if type(frame) is int and frame > 0:
            out[key] = frame
    return out


def normalize_constraint(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    kind = str(value.get("type", "") or "").strip().lower()
    if kind != "angle":
        return None
    line_a = str(value.get("line_a", "") or "").strip()
    line_b = str(value.get("line_b", "") or "").strip()
    deg = _finite_float(value.get("deg"))
    if not line_a or not line_b or line_a == line_b or not math.isfinite(deg) or not (0.0 < deg < 180.0):
        return None
    dir_a = 1 if int(_finite_float(value.get("dir_a"), 1)) >= 0 else -1
    dir_b = 1 if int(_finite_float(value.get("dir_b"), 1)) >= 0 else -1
    # Canonicalize the equivalent ray pair so the first line always uses its
    # stored positive direction.  Flipping both rays preserves the same angle.
    if dir_a < 0:
        dir_a = 1
        dir_b = -dir_b
    return {
        "type": "angle",
        "line_a": line_a,
        "dir_a": int(dir_a),
        "line_b": line_b,
        "dir_b": int(dir_b),
        "deg": float(deg),
    }


def normalize_lines(lines: Iterable[Any] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    used: set[str] = set()
    for idx, raw in enumerate(list(lines or []), start=1):
        line = normalize_line(raw, fallback_id=f"L{idx}")
        if line is None:
            continue
        base = str(line["id"])
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        line["id"] = candidate
        used.add(candidate)
        out.append(line)
    return out


def line_length_observations(lines: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    obs: list[dict[str, Any]] = []
    for line in lines:
        points = list(line.get("points", []) or [])
        for item in list(line.get("lengths_cm", []) or []):
            if not isinstance(item, dict):
                continue
            idx = int(_finite_float(item.get("segment"), -1))
            cm = _finite_float(item.get("cm"))
            if not (0 <= idx < len(points) - 1 and math.isfinite(cm) and cm > 0):
                continue
            p0 = np.asarray(points[idx], dtype=float)
            p1 = np.asarray(points[idx + 1], dtype=float)
            pix = float(np.linalg.norm(p1 - p0))
            if pix <= 1e-12:
                continue
            obs.append({
                "line_id": str(line["id"]),
                "segment": int(idx),
                "p0": p0,
                "p1": p1,
                "delta": p1 - p0,
                "pixel_length": pix,
                "cm": float(cm),
                "px_per_cm": float(pix / cm),
            })
    return obs


def line_direction(line: dict[str, Any], direction: int = 1) -> np.ndarray | None:
    points = np.asarray(line.get("points", []), dtype=float)
    if points.ndim != 2 or len(points) < 2:
        return None
    vec = points[-1] - points[0]
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-12:
        return None
    return vec / norm * (1.0 if int(direction) >= 0 else -1.0)


def _contiguous_known_runs(line: dict[str, Any]) -> list[tuple[int, int]]:
    """Return point-index runs [start,end] whose intervening segments are known."""
    n = len(line.get("points", []))
    if n < 2:
        return []
    known = set(_length_map(line))
    runs: list[tuple[int, int]] = []
    i = 0
    while i < n - 1:
        if i not in known:
            i += 1
            continue
        start = i
        while i < n - 1 and i in known:
            i += 1
        runs.append((start, i))
    return runs


def _fit_line_run(line: dict[str, Any], start_point: int, end_point: int) -> dict[str, Any] | None:
    points_all = np.asarray(line.get("points", []), dtype=float)
    lengths = _length_map(line)
    if not (0 <= start_point < end_point < len(points_all)):
        return None
    points = points_all[start_point : end_point + 1]
    seg_cm = [lengths[i] for i in range(start_point, end_point)]
    if not seg_cm or any(not math.isfinite(v) or v <= 0 for v in seg_cm):
        return None
    real_cm = np.concatenate([[0.0], np.cumsum(np.asarray(seg_cm, dtype=float))])
    direction = points[-1] - points[0]
    norm = float(np.linalg.norm(direction))
    if norm <= 1e-12 or real_cm[-1] <= 0:
        return None
    unit = direction / norm
    u = (points - points[0]) @ unit
    # Keep run orientation from point order.
    if u[-1] < u[0]:
        unit = -unit
        u = (points - points[0]) @ unit
    model = "uniform_1d"
    a = float((u[-1] - u[0]) / real_cm[-1])
    b = float(u[0])
    c = 0.0
    if len(points) >= 3:
        design = np.column_stack([real_cm, np.ones(len(real_cm)), -u * real_cm])
        try:
            coeff, _, rank, _ = np.linalg.lstsq(design, u, rcond=None)
            aa, bb, cc = [float(v) for v in coeff]
            denom = cc * real_cm + 1.0
            determinant = aa - bb * cc
            if int(rank) >= 3 and np.isfinite(coeff).all() and abs(determinant) > 1e-12 and np.all(np.abs(denom) > 1e-9):
                a, b, c = aa, bb, cc
                if abs(c) > 1e-10:
                    model = "projective_1d"
        except Exception:
            pass
    return {
        "type": model,
        "line_id": str(line["id"]),
        "start_point": int(start_point),
        "end_point": int(end_point),
        "origin_px": [float(points[0, 0]), float(points[0, 1])],
        "unit_px": [float(unit[0]), float(unit[1])],
        "coeff": [float(a), float(b), float(c)],
        "length_cm": float(real_cm[-1]),
        "point_indices": list(range(start_point, end_point + 1)),
    }


def line_metric_fits(line: dict[str, Any]) -> list[dict[str, Any]]:
    return [fit for run in _contiguous_known_runs(line) if (fit := _fit_line_run(line, *run)) is not None]


def fit_bar(bar: Any) -> dict[str, Any] | None:
    """Backward-compatible single-line fit used by existing render code.

    Returns the longest contiguous metric run.  Angle-only lines therefore
    return ``None`` here but are preserved by ``normalize_line``/serialization.
    """
    line = normalize_line(bar)
    if line is None:
        return None
    fits = line_metric_fits(line)
    if not fits:
        return None
    fit = max(fits, key=lambda f: int(f["end_point"]) - int(f["start_point"]))
    out = {**line, **fit}
    # Legacy dense ``segments_cm`` for old overlay code only when the chosen run
    # covers the whole line; canonical serialization never writes it.
    lm = _length_map(line)
    if len(lm) == len(line["points"]) - 1:
        out["segments_cm"] = [lm[i] for i in range(len(line["points"]) - 1)]
    scales = sample_bar_scales(out, 65)
    if scales.size:
        out["mean_px_per_cm"] = float(np.mean(scales))
        out["range_px_per_cm"] = [float(np.min(scales)), float(np.max(scales))]
    out["model"] = "projective_1d" if out["type"] == "projective_1d" else "linear_1d"
    return out


def bar_u_at_cm(fitted_bar: dict[str, Any], distance_cm: Any) -> float:
    a, b, c = [float(v) for v in fitted_bar.get("coeff", [math.nan] * 3)]
    r = _finite_float(distance_cm)
    denom = c * r + 1.0
    if not math.isfinite(r) or abs(denom) <= 1e-12:
        return math.nan
    return float((a * r + b) / denom)


def bar_cm_at_u(fitted_bar: dict[str, Any], u: Any) -> float:
    a, b, c = [float(v) for v in fitted_bar.get("coeff", [math.nan] * 3)]
    uf = _finite_float(u)
    denom = uf * c - a
    if not math.isfinite(uf) or abs(denom) <= 1e-12:
        return math.nan
    return float((b - uf) / denom)


def bar_scale_at_cm(fitted_bar: dict[str, Any], distance_cm: Any) -> float:
    a, b, c = [float(v) for v in fitted_bar.get("coeff", [math.nan] * 3)]
    r = _finite_float(distance_cm)
    denom = c * r + 1.0
    if not math.isfinite(r) or abs(denom) <= 1e-12:
        return math.nan
    value = abs((a - b * c) / (denom * denom))
    return float(value) if math.isfinite(value) and value > 0 else math.nan


def bar_point_at_cm(fitted_bar: dict[str, Any], distance_cm: Any) -> tuple[float, float] | None:
    u = bar_u_at_cm(fitted_bar, distance_cm)
    if not math.isfinite(u):
        return None
    ox, oy = [float(v) for v in fitted_bar["origin_px"]]
    ux, uy = [float(v) for v in fitted_bar["unit_px"]]
    return float(ox + ux * u), float(oy + uy * u)


def sample_bar_scales(fitted_bar: dict[str, Any], count: int = 65) -> np.ndarray:
    length = _finite_float(fitted_bar.get("length_cm"), 0.0)
    if length <= 0:
        return np.empty(0, dtype=float)
    values = np.asarray([
        bar_scale_at_cm(fitted_bar, r)
        for r in np.linspace(0.0, length, max(2, int(count)))
    ], dtype=float)
    return values[np.isfinite(values) & (values > 0)]


def bar_local_scale_at_pixel(fitted_bar: dict[str, Any], x: Any, y: Any, *, clamp: bool = True) -> float:
    xf, yf = _finite_float(x), _finite_float(y)
    if not (math.isfinite(xf) and math.isfinite(yf)):
        return math.nan
    ox, oy = [float(v) for v in fitted_bar["origin_px"]]
    ux, uy = [float(v) for v in fitted_bar["unit_px"]]
    u = (xf - ox) * ux + (yf - oy) * uy
    r = bar_cm_at_u(fitted_bar, u)
    if not math.isfinite(r):
        return math.nan
    if clamp:
        r = min(max(0.0, r), float(fitted_bar.get("length_cm", 0.0)))
    return bar_scale_at_cm(fitted_bar, r)


def _projective_1d_basis(cal: dict[str, Any]) -> dict[str, Any] | None:
    """Return the neutral 2-D extension used for a single gradient line.

    The entered line fully determines scale variation along itself.  The
    unobserved cross-line direction is extended as an equal-distance strip:
    for a mostly vertical ruler, equal-depth strips are horizontal (parallel
    to the UI/Axis X direction); for a mostly horizontal ruler they are
    vertical.  This deliberately avoids letting a tiny visual tilt of the
    ruler rotate the scale field diagonally across the whole image.
    """
    if not isinstance(cal, dict) or calibration_type(cal) != "projective_1d":
        return None
    fits = _metric_line_fits(cal)
    if not fits:
        return None
    projective = [fit for fit in fits if fit.get("type") == "projective_1d"]
    fit = max(projective or fits, key=lambda f: float(f.get("length_cm", 0.0)))
    u = np.asarray(fit.get("unit_px", [math.nan, math.nan]), dtype=float)
    if u.shape != (2,) or not np.isfinite(u).all() or float(np.linalg.norm(u)) <= 1e-12:
        return None
    u = u / float(np.linalg.norm(u))
    # Cross-strip direction is locked to the closest screen/Axis axis.  This
    # makes a near-vertical ruler produce horizontal metric rows rather than a
    # diagonally drifting field.
    if abs(float(u[1])) >= abs(float(u[0])):
        cross = np.asarray([1.0, 0.0], dtype=float)
        cross_is_x = True
    else:
        cross = np.asarray([0.0, 1.0], dtype=float)
        cross_is_x = False
    B = np.column_stack([u, cross])
    det = float(np.linalg.det(B))
    if abs(det) <= 1e-9:
        return None
    return {"fit": fit, "u": u, "cross": cross, "inv_basis": np.linalg.inv(B), "cross_is_x": cross_is_x}


def _projective_1d_explains_lengths(
    lines: Sequence[dict[str, Any]],
    lengths: Sequence[dict[str, Any]],
    *,
    coordinate_space: str,
) -> bool:
    """Whether the neutral extension of existing 1-D evidence explains all lengths."""
    candidate = _DerivedCalibration({
        "type": "projective_1d",
        "space": str(coordinate_space or DEFAULT_SPACE),
        "lines": list(lines),
    })
    if _projective_1d_basis(candidate) is None:
        return False
    for obs in lengths:
        points = np.asarray([obs["p0"], obs["p1"]], dtype=float)
        mapped = _projective_1d_pixel_to_metric(
            candidate,
            points[:, 0],
            points[:, 1],
            origin_px=(0.0, 0.0),
        )
        if mapped is None:
            return False
        metric = np.column_stack(mapped)
        predicted = float(np.linalg.norm(metric[1] - metric[0]))
        expected = float(obs["cm"])
        if not math.isfinite(predicted) or abs(predicted - expected) / max(expected, 1.0e-12) > FIT_LENGTH_REL_TOL:
            return False
    return True


def _projective_1d_qv(frame: dict[str, Any], x: Any, y: Any) -> tuple[np.ndarray, np.ndarray]:
    xx, yy = np.broadcast_arrays(np.asarray(x, dtype=float), np.asarray(y, dtype=float))
    origin = np.asarray(frame["fit"]["origin_px"], dtype=float)
    dx = xx - origin[0]
    dy = yy - origin[1]
    inv = np.asarray(frame["inv_basis"], dtype=float)
    q = inv[0, 0] * dx + inv[0, 1] * dy
    v = inv[1, 0] * dx + inv[1, 1] * dy
    return q, v


def _projective_1d_scale_for_q(frame: dict[str, Any], q: np.ndarray) -> np.ndarray:
    fit = frame["fit"]
    a, b, c = [float(v) for v in fit["coeff"]]
    den = q * c - a
    r = np.divide(b - q, den, out=np.full(q.shape, np.nan, dtype=float), where=np.abs(den) > 1e-12)
    r = np.clip(r, 0.0, float(fit["length_cm"]))
    den2 = c * r + 1.0
    scale = np.divide(abs(a - b * c), den2 * den2, out=np.full(r.shape, np.nan), where=np.abs(den2) > 1e-12)
    scale[~np.isfinite(scale) | (scale <= 0)] = np.nan
    return scale


def _projective_1d_pixel_to_metric(
    cal: dict[str, Any],
    x: Any,
    y: Any,
    *,
    origin_px: tuple[float, float],
) -> tuple[np.ndarray, np.ndarray] | None:
    frame = _projective_1d_basis(cal)
    if frame is None:
        return None
    q, v = _projective_1d_qv(frame, x, y)
    q0, v0 = _projective_1d_qv(frame, np.asarray(origin_px[0]), np.asarray(origin_px[1]))
    fit = frame["fit"]
    # Convert q (image coordinate along the ruler basis) to entered real cm.
    a, b, c = [float(z) for z in fit["coeff"]]
    def q_to_r(qv: np.ndarray) -> np.ndarray:
        den = qv * c - a
        return np.divide(b - qv, den, out=np.full(np.asarray(qv).shape, np.nan), where=np.abs(den) > 1e-12)
    r = q_to_r(q)
    r0 = q_to_r(np.asarray(q0))
    scale = _projective_1d_scale_for_q(frame, q)
    scale0 = _projective_1d_scale_for_q(frame, np.asarray(q0))
    cross_raw = np.divide(v, scale, out=np.full(np.broadcast(q, v).shape, np.nan), where=np.isfinite(scale) & (scale > 0))
    cross0 = np.divide(v0, scale0, out=np.full(np.broadcast(np.asarray(v0), np.asarray(scale0)).shape, np.nan), where=np.isfinite(scale0) & (scale0 > 0))
    cross_cm = cross_raw - cross0
    along_cm = r - r0
    if bool(frame["cross_is_x"]):
        return cross_cm, along_cm
    return along_cm, cross_cm


def _projective_1d_metric_to_pixel(
    cal: dict[str, Any],
    x_cm: Any,
    y_cm: Any,
    *,
    origin_px: tuple[float, float],
) -> tuple[np.ndarray, np.ndarray] | None:
    frame = _projective_1d_basis(cal)
    if frame is None:
        return None
    fit = frame["fit"]
    q0, v0 = _projective_1d_qv(frame, np.asarray(origin_px[0]), np.asarray(origin_px[1]))
    r0 = bar_cm_at_u(fit, float(np.asarray(q0)))
    scale0 = float(np.asarray(_projective_1d_scale_for_q(frame, np.asarray(q0))))
    if not math.isfinite(r0) or not math.isfinite(scale0) or scale0 <= 0:
        return None
    cross0 = float(np.asarray(v0)) / scale0
    xc, yc = np.broadcast_arrays(np.asarray(x_cm, dtype=float), np.asarray(y_cm, dtype=float))
    if bool(frame["cross_is_x"]):
        cross_cm, along_cm = xc, yc
    else:
        along_cm, cross_cm = xc, yc
    r = r0 + along_cm
    a, b, c = [float(z) for z in fit["coeff"]]
    den = c * r + 1.0
    q = np.divide(a * r + b, den, out=np.full(r.shape, np.nan), where=np.abs(den) > 1e-12)
    # Use the same bounded cross-scale as the forward mapping beyond the ruler.
    scale = _projective_1d_scale_for_q(frame, q)
    v = (cross_cm + cross0) * scale
    origin = np.asarray(fit["origin_px"], dtype=float)
    u = np.asarray(frame["u"], dtype=float)
    cross = np.asarray(frame["cross"], dtype=float)
    px = origin[0] + q * u[0] + v * cross[0]
    py = origin[1] + q * u[1] + v * cross[1]
    return px, py


def bar_perpendicular_distance_px(fitted_bar: dict[str, Any], x: float, y: float) -> float:
    pts = np.asarray(fitted_bar.get("points", []), dtype=float)
    if pts.ndim != 2 or len(pts) < 2:
        return math.inf
    p = np.array([float(x), float(y)], dtype=float)
    best = math.inf
    for a, b in zip(pts[:-1], pts[1:]):
        ab = b - a
        denom = float(np.dot(ab, ab))
        if denom <= 1e-12:
            d = float(np.linalg.norm(p - a))
        else:
            t = min(1.0, max(0.0, float(np.dot(p - a, ab) / denom)))
            d = float(np.linalg.norm(p - (a + t * ab)))
        best = min(best, d)
    return best


def _effectively_uniform(values: np.ndarray, rel_tol: float = UNIFORM_REL_TOL) -> bool:
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values) & (values > 0)]
    if values.size <= 1:
        return True
    mean = float(np.mean(values))
    return float(np.max(values) - np.min(values)) <= max(5e-4, abs(mean) * float(rel_tol))


def _line_lookup(lines: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(line["id"]): line for line in lines}


def _matrix_from_params(params: np.ndarray, model: str) -> np.ndarray:
    p = np.asarray(params, dtype=float)
    if model == "affine":
        if p.size != 3:
            raise ValueError("affine requires 3 metric parameters")
        a = math.exp(float(p[0]))
        b = float(p[1])
        c = math.exp(float(p[2]))
        return np.asarray([[a, b, 0.0], [0.0, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)
    if model == "homography":
        if p.size != 5:
            raise ValueError("homography requires 5 metric parameters")
        a = math.exp(float(p[0]))
        b = float(p[1])
        c = math.exp(float(p[2]))
        qx, qy = float(p[3]), float(p[4])
        return np.asarray([[a, b, 0.0], [0.0, c, 0.0], [qx, qy, 1.0]], dtype=float)
    raise ValueError(model)



def _params_from_matrix(H: np.ndarray, model: str) -> np.ndarray | None:
    """Recover the canonical optimizer parameters from a stored matrix."""
    h = np.asarray(H, dtype=float)
    if h.shape != (3, 3) or not np.isfinite(h).all():
        return None
    scale = float(h[2, 2])
    if abs(scale) <= 1e-15:
        return None
    h = h / scale
    a = float(h[0, 0])
    c = float(h[1, 1])
    if a <= 0 or c <= 0:
        return None
    base = [math.log(a), float(h[0, 1]), math.log(c)]
    if model == "affine":
        return np.asarray(base, dtype=float)
    if model == "homography":
        return np.asarray(base + [float(h[2, 0]), float(h[2, 1])], dtype=float)
    return None

def _apply_matrix(H: np.ndarray, points: np.ndarray) -> np.ndarray:
    pts = np.asarray(points, dtype=float)
    flat = pts.reshape(-1, 2)
    hom = np.column_stack([flat, np.ones(len(flat), dtype=float)])
    out = hom @ np.asarray(H, dtype=float).T
    denom = out[:, 2]
    xy = np.full((len(flat), 2), np.nan, dtype=float)
    good = np.isfinite(denom) & (np.abs(denom) > 1e-12)
    xy[good] = out[good, :2] / denom[good, None]
    return xy.reshape(pts.shape)


def _residual_vector(params: np.ndarray, model: str, lengths: list[dict[str, Any]], constraints: list[dict[str, Any]], lines: Sequence[dict[str, Any]]) -> np.ndarray:
    H = _matrix_from_params(params, model)
    residuals: list[float] = []
    # Normalize lengths by their stated size so one 100-cm segment does not
    # numerically dominate many 5-cm segments.
    for obs in lengths:
        mapped = _apply_matrix(H, np.vstack([obs["p0"], obs["p1"]]))
        if not np.isfinite(mapped).all():
            residuals.append(1e6)
            continue
        pred = float(np.linalg.norm(mapped[1] - mapped[0]))
        residuals.append((pred - float(obs["cm"])) / max(float(obs["cm"]), 1e-9))
    lookup = _line_lookup(lines)
    for con in constraints:
        if con.get("type") != "angle":
            continue
        la, lb = lookup.get(str(con.get("line_a"))), lookup.get(str(con.get("line_b")))
        if la is None or lb is None:
            continue
        da = line_direction(la, int(con.get("dir_a", 1)))
        db = line_direction(lb, int(con.get("dir_b", 1)))
        if da is None or db is None:
            continue
        # Transform local line directions using two nearby image points so the
        # projective Jacobian is naturally evaluated at each line midpoint.
        def mapped_dir(line: dict[str, Any], d: np.ndarray) -> np.ndarray | None:
            pts = np.asarray(line["points"], dtype=float)
            base = np.mean(pts, axis=0)
            mapped = _apply_matrix(H, np.vstack([base, base + d]))
            if not np.isfinite(mapped).all():
                return None
            v = mapped[1] - mapped[0]
            n = float(np.linalg.norm(v))
            return v / n if n > 1e-12 else None
        va, vb = mapped_dir(la, da), mapped_dir(lb, db)
        if va is None or vb is None:
            residuals.append(1e6)
            continue
        cosv = float(np.clip(np.dot(va, vb), -1.0, 1.0))
        pred_deg = math.degrees(math.acos(cosv))
        residuals.append((pred_deg - float(con["deg"])) / 45.0)
    return np.asarray(residuals, dtype=float)


def _finite_difference_jacobian(params: np.ndarray, model: str, lengths: list[dict[str, Any]], constraints: list[dict[str, Any]], lines: Sequence[dict[str, Any]]) -> np.ndarray:
    p = np.asarray(params, dtype=float)
    base = _residual_vector(p, model, lengths, constraints, lines)
    if base.size == 0:
        return np.empty((0, p.size), dtype=float)
    J = np.zeros((base.size, p.size), dtype=float)
    for j in range(p.size):
        step = 1e-6 * max(1.0, abs(float(p[j])))
        pp = p.copy(); pp[j] += step
        pm = p.copy(); pm[j] -= step
        rp = _residual_vector(pp, model, lengths, constraints, lines)
        rm = _residual_vector(pm, model, lengths, constraints, lines)
        J[:, j] = (rp - rm) / (2.0 * step)
    return J


def _rank_condition(J: np.ndarray, n_params: int) -> tuple[int, float, list[float]]:
    if J.size == 0 or J.shape[0] == 0:
        return 0, math.inf, []
    try:
        s = np.linalg.svd(J, compute_uv=False)
    except Exception:
        return 0, math.inf, []
    if s.size == 0 or not np.isfinite(s).any():
        return 0, math.inf, []
    top = float(np.nanmax(s))
    tol = max(np.finfo(float).eps * max(J.shape) * top, RANK_REL_TOL * top)
    rank = int(np.sum(s > tol))
    positive = s[s > tol]
    condition = float(positive[0] / positive[-1]) if positive.size >= 2 else (1.0 if positive.size == 1 else math.inf)
    return min(rank, int(n_params)), condition, [float(v) for v in s]


def _initial_affine_params(lengths: list[dict[str, Any]]) -> np.ndarray:
    scales = np.asarray([obs["px_per_cm"] for obs in lengths], dtype=float)
    s = float(np.nanmedian(scales)) if scales.size and np.isfinite(scales).any() else 1.0
    cm_per_px = 1.0 / max(s, 1e-9)
    return np.asarray([math.log(cm_per_px), 0.0, math.log(cm_per_px)], dtype=float)


def _lm_fit(model: str, lengths: list[dict[str, Any]], constraints: list[dict[str, Any]], lines: Sequence[dict[str, Any]], initial: np.ndarray) -> dict[str, Any]:
    p = np.asarray(initial, dtype=float).copy()
    lam = 1e-3
    r = _residual_vector(p, model, lengths, constraints, lines)
    best_cost = float(np.dot(r, r)) if r.size else math.inf
    for _ in range(LM_MAX_ITER):
        J = _finite_difference_jacobian(p, model, lengths, constraints, lines)
        if J.size == 0:
            break
        A = J.T @ J + lam * np.eye(len(p))
        g = J.T @ r
        try:
            step = np.linalg.solve(A, -g)
        except np.linalg.LinAlgError:
            break
        if float(np.linalg.norm(step)) < 1e-10:
            break
        trial = p + step
        tr = _residual_vector(trial, model, lengths, constraints, lines)
        cost = float(np.dot(tr, tr)) if tr.size else math.inf
        if math.isfinite(cost) and cost < best_cost:
            p, r, best_cost = trial, tr, cost
            lam = max(1e-9, lam * 0.35)
        else:
            lam = min(1e9, lam * 5.0)
    J = _finite_difference_jacobian(p, model, lengths, constraints, lines)
    rank, condition, singular = _rank_condition(J, len(p))
    H = _matrix_from_params(p, model)
    return {
        "params": p,
        "matrix": H,
        "residuals": r,
        "cost": best_cost,
        "rank": rank,
        "condition": condition,
        "singular_values": singular,
    }


def _constraint_fit_summary(H: np.ndarray, lengths: list[dict[str, Any]], constraints: list[dict[str, Any]], lines: Sequence[dict[str, Any]]) -> dict[str, Any]:
    length_errors: list[float] = []
    length_rel: list[float] = []
    for obs in lengths:
        mapped = _apply_matrix(H, np.vstack([obs["p0"], obs["p1"]]))
        if not np.isfinite(mapped).all():
            continue
        pred = float(np.linalg.norm(mapped[1] - mapped[0]))
        err = pred - float(obs["cm"])
        length_errors.append(err)
        length_rel.append(err / max(float(obs["cm"]), 1e-9))
    angle_errors: list[float] = []
    lookup = _line_lookup(lines)
    for con in constraints:
        la, lb = lookup.get(str(con.get("line_a"))), lookup.get(str(con.get("line_b")))
        if la is None or lb is None:
            continue
        da = line_direction(la, int(con.get("dir_a", 1))); db = line_direction(lb, int(con.get("dir_b", 1)))
        if da is None or db is None:
            continue
        def md(line: dict[str, Any], d: np.ndarray) -> np.ndarray | None:
            pts = np.asarray(line["points"], dtype=float); base = np.mean(pts, axis=0)
            mapped = _apply_matrix(H, np.vstack([base, base + d]))
            if not np.isfinite(mapped).all(): return None
            v = mapped[1] - mapped[0]; n = float(np.linalg.norm(v))
            return v / n if n > 1e-12 else None
        va, vb = md(la, da), md(lb, db)
        if va is None or vb is None: continue
        pred = math.degrees(math.acos(float(np.clip(np.dot(va, vb), -1.0, 1.0))))
        angle_errors.append(pred - float(con["deg"]))
    return {
        "fit_rms_cm": float(math.sqrt(np.mean(np.square(length_errors)))) if length_errors else math.nan,
        "max_abs_length_error_cm": float(np.max(np.abs(length_errors))) if length_errors else math.nan,
        "mean_abs_length_rel_error": float(np.mean(np.abs(length_rel))) if length_rel else math.nan,
        "angle_rms_deg": float(math.sqrt(np.mean(np.square(angle_errors)))) if angle_errors else math.nan,
        "max_abs_angle_error_deg": float(np.max(np.abs(angle_errors))) if angle_errors else math.nan,
    }



def _cross_validate_matrix_lengths(
    model: str,
    lengths: list[dict[str, Any]],
    constraints: list[dict[str, Any]],
    lines: Sequence[dict[str, Any]],
    full_params: np.ndarray,
) -> dict[str, float]:
    """Leave-one-length-out prediction error for a fully defined matrix model.

    This is UI/QC only.  It never changes the selected model or downstream
    scientific values.  A small cap keeps live Scale editing responsive.
    """
    required = 3 if model == "affine" else 5
    if len(lengths) <= required:
        return {}
    indices = list(range(len(lengths)))
    if len(indices) > 12:
        pick = np.linspace(0, len(indices) - 1, 12).round().astype(int)
        indices = sorted(set(int(v) for v in pick))
    errors_pct: list[float] = []
    for holdout in indices:
        train = [obs for i, obs in enumerate(lengths) if i != holdout]
        initial = np.asarray(full_params, dtype=float).copy()
        J0 = _finite_difference_jacobian(initial, model, train, constraints, lines)
        rank0, _condition0, _ = _rank_condition(J0, required)
        if rank0 < required:
            continue
        fit = _lm_fit(model, train, constraints, lines, initial)
        if fit is None or int(fit.get("rank", 0)) < required:
            continue
        obs = lengths[holdout]
        mapped = _apply_matrix(np.asarray(fit["matrix"], dtype=float), np.vstack([obs["p0"], obs["p1"]]))
        if not np.isfinite(mapped).all():
            continue
        predicted = float(np.linalg.norm(mapped[1] - mapped[0]))
        actual = float(obs["cm"])
        if actual > 0 and math.isfinite(predicted):
            errors_pct.append(abs(predicted - actual) / actual * 100.0)
    if not errors_pct:
        return {}
    return {
        "cv_length_error_pct": float(np.mean(errors_pct)),
        "cv_max_length_error_pct": float(np.max(errors_pct)),
        "cv_n_holdouts": int(len(errors_pct)),
    }

def _condition_label(condition: float, rank: int, required: int) -> str:
    if rank < required or not math.isfinite(condition):
        return "Degenerate"
    if condition <= 50:
        return "Good"
    if condition <= 500:
        return "Weak"
    if condition <= 5000:
        return "Poor"
    return "Degenerate"


def _line_fit_samples(lines: Sequence[dict[str, Any]]) -> np.ndarray:
    samples: list[np.ndarray] = []
    for line in lines:
        for fit in line_metric_fits(line):
            vals = sample_bar_scales(fit, 65)
            if vals.size:
                samples.append(vals)
        # Isolated known segments still contribute their constant local scale.
        for obs in line_length_observations([line]):
            samples.append(np.asarray([float(obs["px_per_cm"])], dtype=float))
    return np.concatenate(samples) if samples else np.empty(0, dtype=float)


def _matrix_jacobian_px_to_cm(H: np.ndarray, x: float, y: float) -> np.ndarray | None:
    h = np.asarray(H, dtype=float)
    den = h[2, 0] * x + h[2, 1] * y + h[2, 2]
    if not math.isfinite(float(den)) or abs(float(den)) <= 1e-12:
        return None
    nx = h[0, 0] * x + h[0, 1] * y + h[0, 2]
    ny = h[1, 0] * x + h[1, 1] * y + h[1, 2]
    d2 = den * den
    J = np.asarray([
        [(h[0, 0] * den - nx * h[2, 0]) / d2, (h[0, 1] * den - nx * h[2, 1]) / d2],
        [(h[1, 0] * den - ny * h[2, 0]) / d2, (h[1, 1] * den - ny * h[2, 1]) / d2],
    ], dtype=float)
    return J if np.isfinite(J).all() else None


def matrix_principal_px_per_cm(H: np.ndarray, x: float, y: float) -> tuple[float, float] | None:
    J = _matrix_jacobian_px_to_cm(H, float(x), float(y))
    if J is None:
        return None
    s = np.linalg.svd(J, compute_uv=False)  # cm / px
    if s.size < 2 or np.any(~np.isfinite(s)) or np.any(s <= 0):
        return None
    px_per_cm = 1.0 / s
    return float(np.min(px_per_cm)), float(np.max(px_per_cm))


def _supported_points(lines: Sequence[dict[str, Any]]) -> np.ndarray:
    pts = [p for line in lines for p in list(line.get("points", []) or [])]
    return np.asarray(pts, dtype=float) if pts else np.empty((0, 2), dtype=float)


def _matrix_scale_summary(H: np.ndarray, lines: Sequence[dict[str, Any]]) -> tuple[float, tuple[float, float]]:
    pts = _supported_points(lines)
    if pts.size == 0:
        pts = np.asarray([[0.0, 0.0]], dtype=float)
    # Sample the bounding box as well as exact control points.
    xmin, ymin = np.min(pts, axis=0); xmax, ymax = np.max(pts, axis=0)
    grid = np.asarray([[x, y] for x in np.linspace(xmin, xmax, 7) for y in np.linspace(ymin, ymax, 7)], dtype=float)
    samples = np.vstack([pts, grid])
    vals: list[float] = []
    for x, y in samples:
        pair = matrix_principal_px_per_cm(H, float(x), float(y))
        if pair:
            vals.extend(pair)
    arr = np.asarray(vals, dtype=float)
    arr = arr[np.isfinite(arr) & (arr > 0)]
    if not arr.size:
        return math.nan, (math.nan, math.nan)
    return float(np.mean(arr)), (float(np.min(arr)), float(np.max(arr)))


def _serialize_fit(fit: dict[str, Any]) -> dict[str, Any]:
    if fit.get("type") == "projective_1d":
        return {"type": "projective_1d", "coeff": [round(float(v), 12) for v in fit.get("coeff", [])]}
    scales = sample_bar_scales(fit, 3)
    scale = float(np.mean(scales)) if scales.size else math.nan
    return {"type": "uniform_1d", "scale_px_per_cm": round(scale, 12)} if math.isfinite(scale) and scale > 0 else {"type": "uniform_1d"}


def derive_calibration(
    bars: Iterable[Any] | None,
    fallback_scale_px_per_cm: Any = math.nan,
    *,
    coordinate_space: str = DEFAULT_SPACE,
    constraints: Iterable[Any] | None = None,
) -> float | dict[str, Any] | None:
    """Derive the simplest defensible metric model from entered information.

    ``bars`` is retained as a backward-compatible argument name; canonical
    serialized output uses ``lines``.
    """
    lines = normalize_lines(bars)
    valid_ids = {str(line["id"]) for line in lines}
    cons = [c for raw in list(constraints or []) if (c := normalize_constraint(raw)) is not None and c["line_a"] in valid_ids and c["line_b"] in valid_ids]
    fallback = _finite_float(fallback_scale_px_per_cm)
    lengths = line_length_observations(lines)

    # No metric length: preserve geometry/angle evidence if present, but there
    # is no absolute scale unless a fallback scalar already exists.
    if not lengths:
        if not lines and not cons:
            return float(fallback) if math.isfinite(fallback) and fallback > 0 else None
        out: dict[str, Any] = _DerivedCalibration({
            "type": "local_field",
            "space": str(coordinate_space or DEFAULT_SPACE),
            "lines": lines,
        })
        if cons:
            out["constraints"] = cons
        if math.isfinite(fallback) and fallback > 0:
            out["mean"] = float(fallback)
            out["range"] = [float(fallback), float(fallback)]
        out["diagnostics"] = calibration_diagnostics_from_parts(lines, cons, lengths, selected_type="local_field")
        return out

    px_scales = np.asarray([obs["px_per_cm"] for obs in lengths], dtype=float)
    mean_simple = float(np.mean(px_scales))

    # 1-D evidence summary.
    metric_lines = [line for line in lines if _length_map(line)]
    full_fits = [(line, line_metric_fits(line)) for line in metric_lines]
    any_projective_1d = any(any(fit.get("type") == "projective_1d" for fit in fits) for _, fits in full_fits)

    def fit_acceptable(fit: dict[str, Any] | None, required: int) -> bool:
        if fit is None or int(fit.get("rank", 0)) < required:
            return False
        # Conditioning is a review/QC diagnostic, not a reason to discard or
        # downgrade user-entered metric evidence.  The analysis treats entered
        # lengths/angles as authoritative.  Residuals are used only to decide
        # whether this mathematical model can actually satisfy those inputs.
        rel = _finite_float(fit.get("mean_abs_length_rel_error"), math.inf)
        ang = _finite_float(fit.get("max_abs_angle_error_deg"), 0.0)
        return rel <= FIT_LENGTH_REL_TOL and (not cons or ang <= FIT_ANGLE_DEG_TOL)

    selected_type: str
    matrix: np.ndarray | None = None
    selected_fit: dict[str, Any] | None = None

    # Uniform is allowed only when all length observations agree and all angle
    # constraints are already consistent with image angles under isotropic map.
    uniform_ok = _effectively_uniform(px_scales)
    if uniform_ok and cons:
        lookup = _line_lookup(lines)
        for con in cons:
            da = line_direction(lookup[con["line_a"]], con["dir_a"])
            db = line_direction(lookup[con["line_b"]], con["dir_b"])
            if da is None or db is None:
                uniform_ok = False; break
            image_deg = math.degrees(math.acos(float(np.clip(np.dot(da, db), -1.0, 1.0))))
            if abs(image_deg - float(con["deg"])) > FIT_ANGLE_DEG_TOL:
                uniform_ok = False; break

    projective_1d_ok = bool(
        any_projective_1d
        and not cons
        and _projective_1d_explains_lengths(lines, lengths, coordinate_space=coordinate_space)
    )

    aff_fit: dict[str, Any] | None = None
    hom_fit: dict[str, Any] | None = None
    aff_ok = False
    hom_ok = False
    if not ((uniform_ok and not any_projective_1d) or projective_1d_ok):
        # Expensive 2-D fitting is only needed when simpler models cannot
        # explain the entered evidence.
        aff_init = _initial_affine_params(lengths)
        aff_rank0, _, _ = _rank_condition(
            _finite_difference_jacobian(aff_init, "affine", lengths, cons, lines), 3
        )
        aff_fit = _lm_fit("affine", lengths, cons, lines, aff_init) if aff_rank0 >= 3 else None
        if aff_fit is not None:
            aff_fit.update(_constraint_fit_summary(aff_fit["matrix"], lengths, cons, lines))
        hom_init = np.concatenate([aff_fit["params"] if aff_fit is not None else aff_init, [0.0, 0.0]])
        hom_rank0, _, _ = _rank_condition(
            _finite_difference_jacobian(hom_init, "homography", lengths, cons, lines), 5
        )
        hom_fit = _lm_fit("homography", lengths, cons, lines, hom_init) if hom_rank0 >= 5 else None
        if hom_fit is not None:
            hom_fit.update(_constraint_fit_summary(hom_fit["matrix"], lengths, cons, lines))
        aff_ok = fit_acceptable(aff_fit, 3)
        hom_ok = fit_acceptable(hom_fit, 5)

    if uniform_ok and not any_projective_1d:
        selected_type = "uniform"
    elif projective_1d_ok:
        selected_type = "projective_1d"
    elif hom_ok and aff_ok:
        aff_rel = max(_finite_float(aff_fit.get("mean_abs_length_rel_error"), 0.0), 1e-12)
        hom_rel = max(_finite_float(hom_fit.get("mean_abs_length_rel_error"), 0.0), 0.0)
        # Keep affine unless projective terms materially improve the metric fit.
        if hom_rel < aff_rel * HOMOGRAPHY_IMPROVEMENT_RATIO and float(np.linalg.norm(hom_fit["params"][3:])) > 1e-10:
            selected_type, selected_fit, matrix = "homography", hom_fit, hom_fit["matrix"]
        else:
            selected_type, selected_fit, matrix = "affine", aff_fit, aff_fit["matrix"]
    elif hom_ok:
        selected_type, selected_fit, matrix = "homography", hom_fit, hom_fit["matrix"]
    elif aff_ok:
        selected_type, selected_fit, matrix = "affine", aff_fit, aff_fit["matrix"]
    elif len(metric_lines) == 1 and any_projective_1d:
        selected_type = "projective_1d"
    elif len(metric_lines) == 1 and _effectively_uniform(px_scales):
        selected_type = "uniform"
    else:
        selected_type = "local_field"

    # Preserve all original lines; add a compact derived fit only when the full
    # line has one contiguous metric run covering all of its points.
    lines_out: list[dict[str, Any]] = []
    for line in lines:
        item = copy.deepcopy(line)
        fits = line_metric_fits(line)
        full = next((f for f in fits if int(f["start_point"]) == 0 and int(f["end_point"]) == len(line["points"]) - 1), None)
        if full is not None:
            item["fit"] = _serialize_fit(full)
        lines_out.append(item)

    out: dict[str, Any] = _DerivedCalibration({
        "type": selected_type,
        "space": str(coordinate_space or DEFAULT_SPACE),
        "lines": lines_out,
    })
    if cons:
        out["constraints"] = cons
    if matrix is not None:
        mean, bounds = _matrix_scale_summary(matrix, lines)
        out["mean"] = float(mean)
        if math.isfinite(bounds[0]) and math.isfinite(bounds[1]) and not _effectively_uniform(np.asarray(bounds)):
            out["range"] = [float(bounds[0]), float(bounds[1])]
        out["matrix_px_to_cm"] = matrix.tolist()
    else:
        samples = _line_fit_samples(lines)
        if not samples.size:
            samples = px_scales
        mean = float(np.mean(samples)) if samples.size else mean_simple
        out["mean"] = mean
        lo, hi = float(np.min(samples)), float(np.max(samples))
        if not _effectively_uniform(np.asarray([lo, hi])):
            out["range"] = [lo, hi]
    out["diagnostics"] = calibration_diagnostics_from_parts(
        lines, cons, lengths, selected_type=selected_type,
        affine_fit=aff_fit, homography_fit=hom_fit,
    )
    if selected_type in {"affine", "homography"} and selected_fit is not None:
        out["diagnostics"].update(
            _cross_validate_matrix_lengths(
                selected_type, lengths, cons, lines, np.asarray(selected_fit["params"], dtype=float)
            )
        )
    return out


def calibration_diagnostics_from_parts(
    lines: Sequence[dict[str, Any]], constraints: Sequence[dict[str, Any]], lengths: Sequence[dict[str, Any]], *,
    selected_type: str,
    affine_fit: dict[str, Any] | None = None,
    homography_fit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if affine_fit is None and lengths:
        ai = _initial_affine_params(list(lengths))
        J = _finite_difference_jacobian(ai, "affine", list(lengths), list(constraints), lines)
        ar, ac, _ = _rank_condition(J, 3)
    else:
        ar = int(affine_fit.get("rank", 0)) if affine_fit else 0
        ac = float(affine_fit.get("condition", math.inf)) if affine_fit else math.inf
    if homography_fit is None and lengths:
        hi = np.concatenate([_initial_affine_params(list(lengths)), [0.0, 0.0]])
        J = _finite_difference_jacobian(hi, "homography", list(lengths), list(constraints), lines)
        hr, hc, _ = _rank_condition(J, 5)
    else:
        hr = int(homography_fit.get("rank", 0)) if homography_fit else 0
        hc = float(homography_fit.get("condition", math.inf)) if homography_fit else math.inf
    chosen = homography_fit if selected_type == "homography" else affine_fit if selected_type == "affine" else None
    condition = float(chosen.get("condition", math.inf)) if chosen else (ac if ar >= 3 else hc if hr >= 5 else math.inf)
    required = 5 if selected_type == "homography" else 3 if selected_type == "affine" else 0
    label = _condition_label(condition, required, required) if required else ("Good" if lengths else "—")
    out: dict[str, Any] = {
        "absolute_scale": bool(lengths),
        "line_count": int(len(lines)),
        "length_count": int(len(lengths)),
        "angle_count": int(len(constraints)),
        "affine_rank": int(ar),
        "affine_dof": 3,
        "homography_rank": int(hr),
        "homography_dof": 5,
        "condition": label,
    }
    if math.isfinite(condition):
        out["condition_number"] = float(condition)
    if chosen:
        for key in ("fit_rms_cm", "max_abs_length_error_cm", "mean_abs_length_rel_error", "angle_rms_deg", "max_abs_angle_error_deg"):
            value = _finite_float(chosen.get(key))
            if math.isfinite(value):
                out[key] = float(value)
    return out


def normalize_calibration(value: Any, fallback_scale_px_per_cm: Any = math.nan) -> float | dict[str, Any] | None:
    if isinstance(value, _DerivedCalibration):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            value = None
        else:
            try:
                value = json.loads(text)
            except Exception:
                numeric = _finite_float(text)
                value = numeric if math.isfinite(numeric) else None
    numeric = _finite_float(value)
    if math.isfinite(numeric) and numeric > 0:
        return float(numeric)
    if isinstance(value, dict):
        if _INPUT_TO_SCALE in value:
            source = dict(value)
            transform = source.pop(_INPUT_TO_SCALE)
            return rebase_calibration(normalize_calibration(source, fallback_scale_px_per_cm), transform)
        cal_type = str(value.get("type", "") or "").strip().lower()
        if cal_type == "scalar":
            cal_type = "uniform"
        raw_lines = value.get("lines", value.get("bars", []))
        lines = normalize_lines(raw_lines)
        valid_ids = {str(line["id"]) for line in lines}
        constraints = [
            c for raw in list(value.get("constraints", []) or [])
            if (c := normalize_constraint(raw)) is not None and c["line_a"] in valid_ids and c["line_b"] in valid_ids
        ]
        space = str(value.get("space", DEFAULT_SPACE) or DEFAULT_SPACE)
        if space not in VALID_SPACES:
            space = DEFAULT_SPACE
        # Preserve explicit matrix models as authoritative, while retaining all
        # raw lines/constraints used to create them.
        matrix = value.get("matrix_px_to_cm", value.get("matrix"))
        if cal_type in {"affine", "homography"} and matrix is not None:
            try:
                H = np.asarray(matrix, dtype=float).reshape(3, 3)
            except Exception:
                H = None
            if H is not None and np.isfinite(H).all() and abs(float(np.linalg.det(H))) > 1e-15:
                out: dict[str, Any] = _DerivedCalibration({
                    "type": cal_type,
                    "space": space,
                    "lines": lines,
                    "matrix_px_to_cm": H.tolist(),
                })
                if constraints:
                    out["constraints"] = constraints
                mean = _finite_float(value.get("mean"), _finite_float(fallback_scale_px_per_cm))
                bounds = value.get("range")
                if not (math.isfinite(mean) and mean > 0):
                    mean, auto_bounds = _matrix_scale_summary(H, lines)
                    bounds = auto_bounds
                if math.isfinite(mean) and mean > 0:
                    out["mean"] = float(mean)
                if isinstance(bounds, (list, tuple)) and len(bounds) >= 2:
                    lo, hi = _finite_float(bounds[0]), _finite_float(bounds[1])
                    if math.isfinite(lo) and math.isfinite(hi) and lo > 0 and hi > 0 and not _effectively_uniform(np.asarray([lo, hi])):
                        out["range"] = [min(lo, hi), max(lo, hi)]
                saved_diag = copy.deepcopy(value.get("diagnostics", {}))
                if saved_diag:
                    out["diagnostics"] = saved_diag
                else:
                    length_obs = line_length_observations(lines)
                    fit_obj = None
                    params = _params_from_matrix(H, cal_type)
                    if params is not None:
                        J = _finite_difference_jacobian(params, cal_type, length_obs, constraints, lines)
                        required = 3 if cal_type == "affine" else 5
                        rank, condition, singular = _rank_condition(J, required)
                        fit_obj = {
                            "params": params,
                            "matrix": H,
                            "rank": rank,
                            "condition": condition,
                            "singular_values": singular,
                        }
                        fit_obj.update(_constraint_fit_summary(H, length_obs, constraints, lines))
                    out["diagnostics"] = calibration_diagnostics_from_parts(
                        lines, constraints, length_obs, selected_type=cal_type,
                        affine_fit=fit_obj if cal_type == "affine" else None,
                        homography_fit=fit_obj if cal_type == "homography" else None,
                    )
                    if fit_obj is not None:
                        out["diagnostics"].update(
                            _cross_validate_matrix_lengths(cal_type, length_obs, constraints, lines, params)
                        )
                return out
            # Never reinterpret an explicitly stored, invalid matrix as another model.
            return None
        # Re-derive non-matrix types from raw evidence.  This makes old
        # line_scale/multi_line payloads transparently migrate to the new model.
        fallback = value.get("mean", fallback_scale_px_per_cm)
        derived = derive_calibration(lines, fallback, coordinate_space=space, constraints=constraints)
        if derived is not None:
            if isinstance(derived, dict) and cal_type in {"uniform", "projective_1d", "local_field"}:
                derived["type"] = cal_type
                derived.pop("matrix_px_to_cm", None)
                mean = _finite_float(value.get("mean"))
                if mean > 0:
                    derived["mean"] = mean
                if "range" in value:
                    derived["range"] = copy.deepcopy(value["range"])
            return derived
    fallback = _finite_float(fallback_scale_px_per_cm)
    return float(fallback) if math.isfinite(fallback) and fallback > 0 else None


def rebase_calibration(value: Any, input_to_scale_px: Any) -> dict[str, Any] | None:
    """Express a fixed calibration in another pixel space without refitting it."""
    cal = normalize_calibration(value)
    if cal is None:
        return None
    try:
        matrix = np.asarray(input_to_scale_px, dtype=float).reshape(3, 3)
        if not np.isfinite(matrix).all() or np.linalg.matrix_rank(matrix) != 3:
            return None
    except (TypeError, ValueError, np.linalg.LinAlgError):
        return None
    view = (_DerivedCalibration(cal) if isinstance(cal, dict)
            else _DerivedCalibration(type="uniform", mean=float(cal), lines=[], space=DEFAULT_SPACE))
    if _INPUT_TO_SCALE in view:
        matrix = np.asarray(view[_INPUT_TO_SCALE], dtype=float) @ matrix
    view[_INPUT_TO_SCALE] = matrix.tolist()
    return view


def _calibration_view_parts(cal):
    native = _DerivedCalibration(cal)
    matrix = np.asarray(native.pop(_INPUT_TO_SCALE), dtype=float)
    if native["type"] == "uniform" and not native.get("lines"):
        native = native["mean"]
    return native, matrix


def calibration_lines(value: Any) -> list[dict[str, Any]]:
    cal = normalize_calibration(value)
    if not isinstance(cal, dict):
        return []
    return [copy.deepcopy(line) for line in cal.get("lines", []) if isinstance(line, dict)]


def calibration_bars(value: Any) -> list[dict[str, Any]]:
    """Backward-compatible alias."""
    return calibration_lines(value)


def calibration_constraints(value: Any) -> list[dict[str, Any]]:
    cal = normalize_calibration(value)
    if not isinstance(cal, dict):
        return []
    return [copy.deepcopy(c) for c in cal.get("constraints", []) if isinstance(c, dict)]


def calibration_type(value: Any) -> str:
    cal = normalize_calibration(value)
    if isinstance(cal, (int, float)):
        return "uniform"
    if isinstance(cal, dict):
        return str(cal.get("type", "local_field") or "local_field")
    return "none"


def calibration_mean_scale(value: Any, fallback: Any = math.nan) -> float:
    cal = normalize_calibration(value, fallback)
    if isinstance(cal, (int, float)):
        return float(cal)
    if isinstance(cal, dict):
        mean = _finite_float(cal.get("mean"))
        if math.isfinite(mean) and mean > 0:
            return float(mean)
        raw = cal.get("range")
        if isinstance(raw, (list, tuple)) and len(raw) >= 2:
            lo, hi = _finite_float(raw[0]), _finite_float(raw[1])
            if math.isfinite(lo) and math.isfinite(hi) and lo > 0 and hi > 0:
                return float((lo + hi) / 2.0)
    fb = _finite_float(fallback)
    return float(fb) if math.isfinite(fb) and fb > 0 else math.nan


def calibration_range(value: Any, fallback: Any = math.nan) -> tuple[float, float] | None:
    cal = normalize_calibration(value, fallback)
    if isinstance(cal, (int, float)):
        return float(cal), float(cal)
    if isinstance(cal, dict):
        raw = cal.get("range")
        if isinstance(raw, (list, tuple)) and len(raw) >= 2:
            lo, hi = _finite_float(raw[0]), _finite_float(raw[1])
            if math.isfinite(lo) and math.isfinite(hi) and lo > 0 and hi > 0:
                return min(lo, hi), max(lo, hi)
        mean = _finite_float(cal.get("mean"))
        if math.isfinite(mean) and mean > 0:
            return mean, mean
    return None


def calibration_display_text(value: Any, *, decimals: int = DISPLAY_DECIMALS) -> str:
    cal = normalize_calibration(value)
    if cal is None:
        return ""
    if isinstance(cal, (int, float)):
        return f"{float(cal):.{decimals}f}".rstrip("0").rstrip(".")
    bounds = calibration_range(cal)
    if bounds is None:
        return ""
    lo, hi = bounds
    if _effectively_uniform(np.asarray([lo, hi])):
        return f"{(lo + hi) / 2.0:.{decimals}f}".rstrip("0").rstrip(".")
    return f"[{lo:.{decimals}f}, {hi:.{decimals}f}]"


def calibration_diagnostics(value: Any) -> dict[str, Any]:
    cal = normalize_calibration(value)
    if isinstance(cal, (int, float)):
        return {
            "absolute_scale": True,
            "line_count": 0,
            "length_count": 0,
            "angle_count": 0,
            "affine_rank": 0,
            "affine_dof": 3,
            "homography_rank": 0,
            "homography_dof": 5,
            "condition": "Good",
        }
    if not isinstance(cal, dict):
        return {
            "absolute_scale": False,
            "line_count": 0,
            "length_count": 0,
            "angle_count": 0,
            "affine_rank": 0,
            "affine_dof": 3,
            "homography_rank": 0,
            "homography_dof": 5,
            "condition": "—",
        }
    diag = cal.get("diagnostics")
    if isinstance(diag, dict):
        return copy.deepcopy(diag)
    lines = calibration_lines(cal); cons = calibration_constraints(cal); lengths = line_length_observations(lines)
    return calibration_diagnostics_from_parts(lines, cons, lengths, selected_type=calibration_type(cal))


def _same_projection_branch(matrix, points, origin):
    row = matrix[2]
    reference = np.asarray(origin, dtype=float) @ row[:2] + row[2]
    denominator = points @ row[:2] + row[2]
    return denominator * np.sign(reference) > 1e-9 * max(1., abs(reference))


def calibration_to_json_value(value: Any, fallback_scale_px_per_cm: Any = math.nan) -> float | dict[str, Any] | None:
    cal = normalize_calibration(value, fallback_scale_px_per_cm)
    if isinstance(cal, (int, float)):
        return round(float(cal), 12)
    if not isinstance(cal, dict):
        return None
    out: dict[str, Any] = {"type": calibration_type(cal)}
    mean = calibration_mean_scale(cal, math.nan)
    if math.isfinite(mean) and mean > 0:
        out["mean"] = round(float(mean), 12)
    bounds = calibration_range(cal)
    if bounds is not None and not _effectively_uniform(np.asarray(bounds)):
        out["range"] = [round(float(bounds[0]), 12), round(float(bounds[1]), 12)]
    space = str(cal.get("space", DEFAULT_SPACE) or DEFAULT_SPACE)
    if space != DEFAULT_SPACE:
        out["space"] = space
    lines_out: list[dict[str, Any]] = []
    for line in calibration_lines(cal):
        item: dict[str, Any] = {
            "id": str(line["id"]),
            "points": [[round(float(x), 6), round(float(y), 6)] for x, y in line["points"]],
        }
        for key in ("reference_frame", "placement_frame"):
            if key in line:
                item[key] = line[key]
        lengths = _normalize_length_records(line.get("lengths_cm"), len(line["points"]))
        if lengths:
            item["lengths_cm"] = [
                {"segment": int(v["segment"]), "cm": round(float(v["cm"]), 9)}
                for v in lengths
            ]
        fits = line_metric_fits(line)
        full = next((f for f in fits if int(f["start_point"]) == 0 and int(f["end_point"]) == len(line["points"]) - 1), None)
        if full is not None:
            item["fit"] = _serialize_fit(full)
        lines_out.append(item)
    if lines_out:
        out["lines"] = lines_out
    cons = calibration_constraints(cal)
    if cons:
        out["constraints"] = [
            {
                "type": "angle",
                "line_a": str(c["line_a"]),
                "dir_a": int(c["dir_a"]),
                "line_b": str(c["line_b"]),
                "dir_b": int(c["dir_b"]),
                "deg": round(float(c["deg"]), 9),
            }
            for c in cons
        ]
    matrix = cal.get("matrix_px_to_cm")
    if matrix is not None and calibration_type(cal) in {"affine", "homography"}:
        H = np.asarray(matrix, dtype=float).reshape(3, 3)
        out["matrix_px_to_cm"] = [[round(float(v), 15) for v in row] for row in H]
    if _INPUT_TO_SCALE in cal:
        out[_INPUT_TO_SCALE] = copy.deepcopy(cal[_INPUT_TO_SCALE])
    return out


def _metric_line_fits(cal: dict[str, Any]) -> list[dict[str, Any]]:
    fits: list[dict[str, Any]] = []
    for line in cal.get("lines", []) or []:
        fits.extend(line_metric_fits(line))
    return fits


def _fit_distance_to_run(fit: dict[str, Any], x: np.ndarray, y: np.ndarray) -> np.ndarray:
    ox, oy = [float(v) for v in fit["origin_px"]]
    ux, uy = [float(v) for v in fit["unit_px"]]
    # Clamp projection to the fitted run endpoints for distance weighting.
    u = (x - ox) * ux + (y - oy) * uy
    u0 = bar_u_at_cm(fit, 0.0); u1 = bar_u_at_cm(fit, float(fit["length_cm"]))
    lo, hi = min(u0, u1), max(u0, u1)
    uc = np.clip(u, lo, hi)
    qx = ox + uc * ux; qy = oy + uc * uy
    return np.hypot(x - qx, y - qy)


def _run_scale_array(fit: dict[str, Any], x: np.ndarray, y: np.ndarray) -> np.ndarray:
    ox, oy = [float(v) for v in fit["origin_px"]]
    ux, uy = [float(v) for v in fit["unit_px"]]
    a, b, c = [float(v) for v in fit["coeff"]]
    u = (x - ox) * ux + (y - oy) * uy
    den = u * c - a
    r = np.divide(b - u, den, out=np.full(np.broadcast(x, y).shape, np.nan), where=np.abs(den) > 1e-12)
    r = np.clip(r, 0.0, float(fit["length_cm"]))
    den2 = c * r + 1.0
    scale = np.divide(abs(a - b * c), den2 * den2, out=np.full(r.shape, np.nan), where=np.abs(den2) > 1e-12)
    scale[~np.isfinite(scale) | (scale <= 0)] = np.nan
    return scale


def calibration_local_scale_array(value: Any, x: Any, y: Any, fallback: Any = math.nan) -> np.ndarray:
    xx, yy = np.broadcast_arrays(np.asarray(x, dtype=float), np.asarray(y, dtype=float))
    cal = normalize_calibration(value, fallback)
    if isinstance(cal, (int, float)):
        return np.full(xx.shape, float(cal), dtype=float)
    if not isinstance(cal, dict):
        return np.full(xx.shape, np.nan, dtype=float)
    if _INPUT_TO_SCALE in cal:
        native, matrix = _calibration_view_parts(cal)
        p = np.column_stack((xx.ravel(), yy.ravel()))
        native_px = _apply_matrix(matrix, p)
        scales = calibration_local_scale_array(native, native_px[:, 0], native_px[:, 1], fallback)
        # Convert native px/cm to input px/cm using the Jacobian area ratio.
        den = p @ matrix[2, :2] + matrix[2, 2]
        with np.errstate(invalid='ignore', divide='ignore'):
            input_scale = scales * np.sqrt(np.abs(den ** 3 / np.linalg.det(matrix)))
        input_scale[~np.isfinite(native_px).all(axis=1)] = np.nan
        return input_scale.reshape(xx.shape)
    typ = calibration_type(cal)
    if typ == "projective_1d":
        frame = _projective_1d_basis(cal)
        if frame is not None:
            q, _v = _projective_1d_qv(frame, xx, yy)
            out = _projective_1d_scale_for_q(frame, q)
            mean = calibration_mean_scale(cal, fallback)
            out[~np.isfinite(out) | (out <= 0)] = mean
            return out
    if typ in {"affine", "homography"} and cal.get("matrix_px_to_cm") is not None:
        H = np.asarray(cal["matrix_px_to_cm"], dtype=float)
        out = np.full(xx.shape, np.nan, dtype=float)
        it = np.nditer([xx, yy, out], op_flags=[["readonly"], ["readonly"], ["writeonly"]])
        for xv, yv, ov in it:
            pair = matrix_principal_px_per_cm(H, float(xv), float(yv))
            ov[...] = math.sqrt(pair[0] * pair[1]) if pair else math.nan
        out = it.operands[2]
        mean = calibration_mean_scale(cal, fallback)
        out[~np.isfinite(out) | (out <= 0)] = mean
        return out
    fits = _metric_line_fits(cal)
    # Include isolated known segments as local uniform runs.
    for line in cal.get("lines", []) or []:
        known = _length_map(line); pts = line.get("points", [])
        covered = {int(f["start_point"]) for f in line_metric_fits(line)}
        for idx, cm in known.items():
            if idx in covered:
                continue
            p0, p1 = np.asarray(pts[idx], dtype=float), np.asarray(pts[idx + 1], dtype=float)
            vec = p1 - p0; pix = float(np.linalg.norm(vec))
            if pix <= 1e-12: continue
            unit = vec / pix
            fits.append({
                "type": "uniform_1d", "origin_px": p0.tolist(), "unit_px": unit.tolist(),
                "coeff": [pix / cm, 0.0, 0.0], "length_cm": cm,
            })
    if not fits:
        mean = calibration_mean_scale(cal, fallback)
        return np.full(xx.shape, mean, dtype=float)
    soft_px = 24.0
    weighted = np.zeros(xx.shape, dtype=float); weights = np.zeros(xx.shape, dtype=float)
    for fit in fits:
        scale = _run_scale_array(fit, xx, yy)
        distance = _fit_distance_to_run(fit, xx, yy)
        weight = 1.0 / (soft_px * soft_px + distance * distance)
        valid = np.isfinite(scale) & (scale > 0) & np.isfinite(weight)
        weighted[valid] += scale[valid] * weight[valid]
        weights[valid] += weight[valid]
    mean = calibration_mean_scale(cal, fallback)
    out = np.divide(weighted, weights, out=np.full(xx.shape, mean, dtype=float), where=weights > 0)
    out[~np.isfinite(out) | (out <= 0)] = mean
    return out


def calibration_local_scale(value: Any, x: Any, y: Any, fallback: Any = math.nan) -> float:
    arr = calibration_local_scale_array(value, np.asarray([_finite_float(x)]), np.asarray([_finite_float(y)]), fallback)
    return float(arr.reshape(-1)[0]) if arr.size else math.nan


def _integrate_axis(value: Any, start: float, end: float, fixed: float, *, horizontal: bool, samples: int = 48) -> float:
    if math.isclose(float(start), float(end), abs_tol=1e-12):
        return 0.0
    coords = np.linspace(float(start), float(end), max(8, int(samples)) + 1)
    if horizontal:
        sx = calibration_local_scale_array(value, coords, np.full(coords.shape, float(fixed)))
    else:
        sx = calibration_local_scale_array(value, np.full(coords.shape, float(fixed)), coords)
    inv = np.divide(1.0, sx, out=np.full_like(sx, np.nan), where=np.isfinite(sx) & (sx > 0))
    if not np.isfinite(inv).all():
        mean = calibration_mean_scale(value)
        return float((end - start) / mean) if math.isfinite(mean) and mean > 0 else math.nan
    return float(_trapezoid(inv, coords))


def pixel_to_metric(value: Any, x: Any, y: Any, *, origin_px: tuple[float, float] = (0.0, 0.0), samples: int = 48) -> tuple[float, float] | None:
    xf, yf = _finite_float(x), _finite_float(y)
    if not (math.isfinite(xf) and math.isfinite(yf)):
        return None
    cal = normalize_calibration(value)
    if cal is None:
        return None
    ox, oy = float(origin_px[0]), float(origin_px[1])
    if isinstance(cal, dict) and _INPUT_TO_SCALE in cal:
        point = pixels_to_metric(cal, np.array([[xf, yf]]), origin_px=(ox, oy), samples=samples)[0]
        return tuple(point) if np.isfinite(point).all() else None
    if isinstance(cal, (int, float)):
        return (float((xf - ox) / cal), float((yf - oy) / cal))
    typ = calibration_type(cal)
    if typ == "projective_1d":
        mapped = _projective_1d_pixel_to_metric(cal, np.asarray(xf), np.asarray(yf), origin_px=(ox, oy))
        if mapped is not None:
            mx, my = mapped
            xv = float(np.asarray(mx)); yv = float(np.asarray(my))
            return (xv, yv) if math.isfinite(xv) and math.isfinite(yv) else None
    if typ in {"affine", "homography"} and cal.get("matrix_px_to_cm") is not None:
        H = np.asarray(cal["matrix_px_to_cm"], dtype=float)
        mapped = _apply_matrix(H, np.asarray([[xf, yf], [ox, oy]], dtype=float))
        if not np.isfinite(mapped).all():
            return None
        d = mapped[0] - mapped[1]
        return float(d[0]), float(d[1])
    x_cm = _integrate_axis(cal, ox, xf, yf, horizontal=True, samples=samples)
    y_cm = _integrate_axis(cal, oy, yf, xf, horizontal=False, samples=samples)
    return (float(x_cm), float(y_cm)) if math.isfinite(x_cm) and math.isfinite(y_cm) else None


def pixels_to_metric(value: Any, xy: np.ndarray, *, origin_px: tuple[float, float] = (0.0, 0.0), samples: int = 32, chunk_size: int = 20000) -> np.ndarray:
    pts = np.asarray(xy, dtype=float)
    if pts.ndim != 2 or pts.shape[1] != 2:
        return np.empty((0, 2), dtype=float)
    cal = normalize_calibration(value)
    if isinstance(cal, (int, float)):
        return (pts - np.asarray(origin_px, dtype=float)) / float(cal)
    if not isinstance(cal, dict):
        return np.full(pts.shape, np.nan)
    if _INPUT_TO_SCALE in cal:
        native, matrix = _calibration_view_parts(cal)
        origin = _apply_matrix(matrix, np.asarray([origin_px]))[0]
        mapped = pixels_to_metric(native, _apply_matrix(matrix, pts), origin_px=tuple(origin), samples=samples,
                                  chunk_size=chunk_size)
        mapped[~_same_projection_branch(matrix, pts, origin_px)] = np.nan
        return mapped
    typ = calibration_type(cal)
    if typ == "projective_1d":
        mapped = _projective_1d_pixel_to_metric(cal, pts[:, 0], pts[:, 1], origin_px=origin_px)
        if mapped is not None:
            mx, my = mapped
            return np.column_stack([np.asarray(mx, dtype=float), np.asarray(my, dtype=float)])
    if typ in {"affine", "homography"} and cal.get("matrix_px_to_cm") is not None:
        H = np.asarray(cal["matrix_px_to_cm"], dtype=float)
        mapped = _apply_matrix(H, pts)
        origin = _apply_matrix(H, np.asarray([origin_px], dtype=float))[0]
        mapped = mapped - origin
        mapped[~_same_projection_branch(H, pts, origin_px)] = np.nan
        return mapped
    result = np.full(pts.shape, np.nan, dtype=float)
    ox, oy = float(origin_px[0]), float(origin_px[1])
    n = max(8, int(samples)); t = np.linspace(0.0, 1.0, n + 1)[None, :]
    for start in range(0, len(pts), max(1, int(chunk_size))):
        block = pts[start : start + max(1, int(chunk_size))]
        x = block[:, 0:1]; y = block[:, 1:2]
        xp = ox + (x - ox) * t; yf = np.broadcast_to(y, xp.shape)
        sx = calibration_local_scale_array(cal, xp, yf)
        invx = np.divide(1.0, sx, out=np.full_like(sx, np.nan), where=np.isfinite(sx) & (sx > 0))
        yp = oy + (y - oy) * t; xf = np.broadcast_to(x, yp.shape)
        sy = calibration_local_scale_array(cal, xf, yp)
        invy = np.divide(1.0, sy, out=np.full_like(sy, np.nan), where=np.isfinite(sy) & (sy > 0))
        result[start:start+len(block), 0] = _trapezoid(invx, xp, axis=1)
        result[start:start+len(block), 1] = _trapezoid(invy, yp, axis=1)
    return result


def metrics_to_pixel(
    value: Any,
    metric_xy: np.ndarray,
    *,
    origin_px: tuple[float, float] = (0.0, 0.0),
    iterations: int = 12,
) -> np.ndarray:
    """Batch inverse mapping used by grid rendering."""
    target = np.asarray(metric_xy, dtype=float)
    if target.ndim != 2 or target.shape[1] != 2:
        return np.empty((0, 2), dtype=float)
    cal = normalize_calibration(value)
    if cal is None:
        return np.full(target.shape, np.nan, dtype=float)
    origin = np.asarray(origin_px, dtype=float)
    if isinstance(cal, (int, float)):
        return origin + target * float(cal)
    if _INPUT_TO_SCALE in cal:
        native, matrix = _calibration_view_parts(cal)
        origin_native = _apply_matrix(matrix, origin.reshape(1, 2))[0]
        points = metrics_to_pixel(native, target, origin_px=tuple(origin_native), iterations=iterations)
        mapped = _apply_matrix(np.linalg.inv(matrix), points)
        mapped[~_same_projection_branch(matrix, mapped, origin)] = np.nan
        return mapped
    typ = calibration_type(cal)
    if typ == "projective_1d":
        mapped = _projective_1d_metric_to_pixel(
            cal, target[:, 0], target[:, 1], origin_px=(float(origin[0]), float(origin[1]))
        )
        if mapped is not None:
            return np.column_stack(mapped)
    if typ in {"affine", "homography"} and cal.get("matrix_px_to_cm") is not None:
        H = np.asarray(cal["matrix_px_to_cm"], dtype=float)
        try:
            inverse = np.linalg.inv(H)
        except np.linalg.LinAlgError:
            return np.full(target.shape, np.nan, dtype=float)
        metric_origin = _apply_matrix(H, origin.reshape(1, 2))[0]
        points = _apply_matrix(inverse, target + metric_origin)
        points[~_same_projection_branch(H, points, origin)] = np.nan
        return points

    mean = calibration_mean_scale(cal, 1.0)
    points = origin + target * mean
    for _ in range(max(4, int(iterations))):
        current = pixels_to_metric(cal, points, origin_px=(float(origin[0]), float(origin[1])), samples=16)
        error = target - current
        scale = calibration_local_scale_array(cal, points[:, 0], points[:, 1], mean)
        correction = error * scale[:, None]
        valid = np.isfinite(correction).all(axis=1)
        if not valid.any():
            break
        points[valid] += correction[valid]
        if float(np.nanmax(np.linalg.norm(correction[valid], axis=1))) < 1.0e-3:
            break
    points[~np.isfinite(points).all(axis=1)] = np.nan
    return points


def metric_to_pixel(value: Any, x_cm: Any, y_cm: Any, *, origin_px: tuple[float, float] = (0.0, 0.0), iterations: int = 36) -> tuple[float, float] | None:
    xc, yc = _finite_float(x_cm), _finite_float(y_cm)
    if not (math.isfinite(xc) and math.isfinite(yc)):
        return None
    mapped = metrics_to_pixel(
        value,
        np.asarray([[xc, yc]], dtype=float),
        origin_px=origin_px,
        iterations=max(4, min(20, int(iterations))),
    )
    if mapped.shape != (1, 2) or not np.isfinite(mapped[0]).all():
        return None
    return float(mapped[0, 0]), float(mapped[0, 1])


def axis_offset_cm(value: Any, origin_coord_px: float, target_coord_px: float, fixed_coord_px: float, *, horizontal: bool, samples: int = 64) -> float:
    cal = normalize_calibration(value)
    if isinstance(cal, dict) and calibration_type(cal) == "projective_1d":
        if horizontal:
            p0 = pixel_to_metric(cal, origin_coord_px, fixed_coord_px, origin_px=(origin_coord_px, fixed_coord_px))
            p1 = pixel_to_metric(cal, target_coord_px, fixed_coord_px, origin_px=(origin_coord_px, fixed_coord_px))
            return float(p1[0] - p0[0]) if p0 is not None and p1 is not None else math.nan
        p0 = pixel_to_metric(cal, fixed_coord_px, origin_coord_px, origin_px=(fixed_coord_px, origin_coord_px))
        p1 = pixel_to_metric(cal, fixed_coord_px, target_coord_px, origin_px=(fixed_coord_px, origin_coord_px))
        return float(p1[1] - p0[1]) if p0 is not None and p1 is not None else math.nan
    if isinstance(cal, dict) and calibration_type(cal) in {"affine", "homography"} and cal.get("matrix_px_to_cm") is not None:
        if horizontal:
            p0 = pixel_to_metric(cal, origin_coord_px, fixed_coord_px, origin_px=(origin_coord_px, fixed_coord_px))
            p1 = pixel_to_metric(cal, target_coord_px, fixed_coord_px, origin_px=(origin_coord_px, fixed_coord_px))
        else:
            p0 = pixel_to_metric(cal, fixed_coord_px, origin_coord_px, origin_px=(fixed_coord_px, origin_coord_px))
            p1 = pixel_to_metric(cal, fixed_coord_px, target_coord_px, origin_px=(fixed_coord_px, origin_coord_px))
        if p0 is None or p1 is None:
            return math.nan
        sign = 1.0 if float(target_coord_px) >= float(origin_coord_px) else -1.0
        return sign * math.hypot(float(p1[0]-p0[0]), float(p1[1]-p0[1]))
    return _integrate_axis(cal, float(origin_coord_px), float(target_coord_px), float(fixed_coord_px), horizontal=horizontal, samples=samples)


def axis_pixel_for_offset_cm(value: Any, origin_coord_px: float, target_cm: float, fixed_coord_px: float, lower_px: float, upper_px: float, *, horizontal: bool, iterations: int = 32) -> float:
    cal = normalize_calibration(value)
    if cal is None:
        return math.nan
    target = float(target_cm); origin = float(origin_coord_px)
    if abs(target) <= 1e-12:
        return origin
    lo_bound, hi_bound = sorted((float(lower_px), float(upper_px)))
    if target > 0: lo, hi = max(origin, lo_bound), hi_bound
    else: lo, hi = lo_bound, min(origin, hi_bound)
    if hi < lo: return math.nan
    flo = axis_offset_cm(cal, origin, lo, fixed_coord_px, horizontal=horizontal) - target
    fhi = axis_offset_cm(cal, origin, hi, fixed_coord_px, horizontal=horizontal) - target
    if not (math.isfinite(flo) and math.isfinite(fhi)) or flo*fhi > 0: return math.nan
    for _ in range(max(8, int(iterations))):
        mid = (lo+hi)/2
        fm = axis_offset_cm(cal, origin, mid, fixed_coord_px, horizontal=horizontal, samples=36) - target
        if not math.isfinite(fm): return math.nan
        if abs(fm) <= 1e-7: return float(mid)
        if flo*fm <= 0: hi, fhi = mid, fm
        else: lo, flo = mid, fm
    return float((lo+hi)/2)


def axis_ticks(calibration, origin: float, fixed: float, extent: float, step_cm: float, *,
               horizontal: bool, minimum: float = 0.) -> list[tuple[float, float]]:
    """Locate all visible ticks on one image axis, evaluating each trial in a batch."""
    scalar = isinstance(calibration, (int, float))
    if scalar:
        first_cm, last_cm = (minimum - origin) / calibration, (extent - origin) / calibration
    else:
        first_cm = axis_offset_cm(calibration, origin, minimum, fixed, horizontal=horizontal)
        last_cm = axis_offset_cm(calibration, origin, extent, fixed, horizontal=horizontal)
    if not (math.isfinite(first_cm) and math.isfinite(last_cm)):
        return []
    first = math.ceil(min(first_cm, last_cm) / step_cm)
    last = math.floor(max(first_cm, last_cm) / step_cm)
    # Near a projective horizon the metric extent can greatly exceed the image resolution.
    capacity = max(1, math.ceil(extent - minimum) + 1)
    stride = max(1, (last - first + capacity) // capacity)
    indices = range(-(-first // stride) * stride, last + 1, stride)
    sign = 1 if horizontal else -1
    if scalar:
        return [(origin + n * step_cm * calibration, sign * n * step_cm) for n in indices if n]

    targets = np.asarray([n * step_cm for n in indices if n], dtype=float)
    if not targets.size:
        return []
    # Match the single-tick solver's brackets, including when the origin is off screen.
    lo = np.where(targets > 0, max(minimum, origin), minimum)
    hi = np.where(targets < 0, min(extent, origin), extent)
    lo_cm = np.where(lo == origin, 0., first_cm)
    hi_cm = np.where(hi == origin, 0., last_cm)
    valid = (lo <= hi) & (targets >= np.minimum(lo_cm, hi_cm)) & (targets <= np.maximum(lo_cm, hi_cm))
    targets, lo, hi, lo_cm, hi_cm = (a[valid] for a in (targets, lo, hi, lo_cm, hi_cm))
    if not targets.size:
        return []
    axis = 0 if horizontal else 1
    origin_xy = (origin, fixed) if horizontal else (fixed, origin)
    matrix_model = calibration.get("matrix_px_to_cm") is not None
    points = np.full((len(targets), 2), float(fixed))
    for iteration in range(38):
        # Interpolation converges quickly on smooth rulers. Bisection bounds the
        # remaining error even on a steep local scale field.
        if iteration < 6:
            fraction = np.divide(targets - lo_cm, hi_cm - lo_cm, out=np.full_like(lo, .5), where=lo_cm != hi_cm)
            pos = lo + np.clip(fraction, 0., 1.) * (hi - lo)
        else:
            pos = (lo + hi) * .5
        points[:, axis] = pos
        metric = pixels_to_metric(calibration, points, origin_px=origin_xy, samples=36)
        distances = (np.copysign(np.hypot(metric[:, 0], metric[:, 1]), pos - origin)
                     if matrix_model else metric[:, axis])
        done = np.abs(distances - targets) <= 1e-7
        finite = np.isfinite(distances)
        if np.all(done | ~finite):
            break
        same_side = (distances < targets) == (lo_cm < targets)
        lo, lo_cm = np.where(done | same_side, pos, lo), np.where(done | same_side, distances, lo_cm)
        hi, hi_cm = np.where(done | ~same_side, pos, hi), np.where(done | ~same_side, distances, hi_cm)
        lo[~finite] = hi[~finite] = np.nan
    return [(float(p), float(sign * t)) for p, t in zip(pos[finite], targets[finite])]


def axis_distance_cm(value: Any, x: float, y: float, target_coord_px: float, *, horizontal: bool, samples: int = 36) -> float:
    d = axis_offset_cm(value, x if horizontal else y, target_coord_px, y if horizontal else x, horizontal=horizontal, samples=samples)
    return abs(float(d)) if math.isfinite(d) else math.nan


def frame_relative_bounds_cm(value: Any, x: float, y: float, frame_width_px: float, frame_height_px: float) -> tuple[float, float, float, float]:
    return (
        -axis_distance_cm(value, x, y, 0.0, horizontal=True),
        axis_distance_cm(value, x, y, frame_width_px, horizontal=True),
        -axis_distance_cm(value, x, y, 0.0, horizontal=False),
        axis_distance_cm(value, x, y, frame_height_px, horizontal=False),
    )


def local_size_cm(value: Any, x: Any, y: Any, width_px: Any, height_px: Any) -> tuple[float, float]:
    cal = normalize_calibration(value)
    if isinstance(cal, dict) and calibration_type(cal) in {"affine", "homography"} and cal.get("matrix_px_to_cm") is not None:
        H = np.asarray(cal["matrix_px_to_cm"], dtype=float)
        J = _matrix_jacobian_px_to_cm(H, _finite_float(x), _finite_float(y))
        if J is not None:
            vx = J @ np.asarray([_finite_float(width_px), 0.0]); vy = J @ np.asarray([0.0, _finite_float(height_px)])
            return float(np.linalg.norm(vx)), float(np.linalg.norm(vy))
    s = calibration_local_scale(cal, x, y)
    return (_finite_float(width_px)/s, _finite_float(height_px)/s) if math.isfinite(s) and s > 0 else (math.nan, math.nan)


def nice_tick_step_cm(px_per_cm: float, screen_scale: float = 1.0, target_px: float = 65.0) -> float:
    effective = max(1e-9, float(px_per_cm) * max(1e-9, float(screen_scale)))
    raw = max(1e-9, float(target_px) / effective)
    exponent = math.floor(math.log10(raw)); base = 10.0**exponent; fraction = raw/base
    nice = 1.0 if fraction <= 1 else 2.0 if fraction <= 2 else 5.0 if fraction <= 5 else 10.0
    return float(nice*base)


def grid_polylines(
    value: Any,
    width_px: float,
    height_px: float,
    *,
    origin_px: tuple[float, float] = (0.0, 0.0),
    grid_cm: float = 5.0,
    samples: int = 33,
    max_lines: int = 300,
    pixel_corners: np.ndarray | None = None,
) -> list[list[list[float]]]:
    """Return a metric grid in calibration pixel space.

    ``projective_1d`` is extended to a neutral 2-D preview/measurement plane:
    entered perspective variation is used only along the calibration line and
    the unobserved cross direction is treated as an equal-depth strip.  For a
    near-vertical ruler this keeps metric rows parallel to the Axis X direction
    while their pixel width changes with the entered scale gradient.  The grid
    therefore exposes the approximation rather than hiding the unconstrained
    dimension.
    """
    cal = normalize_calibration(value)
    step = _finite_float(grid_cm)
    if cal is None or not math.isfinite(step) or step <= 0:
        return []
    w, h = max(1.0, float(width_px)), max(1.0, float(height_px))
    ox, oy = float(origin_px[0]), float(origin_px[1])
    lines_out: list[list[list[float]]] = []

    if pixel_corners is None:
        pixel_corners = np.array([[0., 0.], [w, 0.], [w, h], [0., h]])
    pixel_corners = np.asarray(pixel_corners, dtype=float)
    if isinstance(cal, dict):
        view_matrix = np.asarray(cal.get(_INPUT_TO_SCALE, np.eye(3)), dtype=float)
        metric_matrix = np.asarray(cal.get("matrix_px_to_cm", np.eye(3)), dtype=float)
        if not all(_same_projection_branch(matrix, pixel_corners, (ox, oy)).all()
                   for matrix in (view_matrix, metric_matrix @ view_matrix)):
            return []
    # A non-uniform calibration can reach its extrema between two corners.
    t = np.linspace(0., 1., max(2, int(samples)))[:, None, None]
    boundary = pixel_corners + t * (np.roll(pixel_corners, -1, axis=0) - pixel_corners)
    corners = pixels_to_metric(cal, boundary.reshape(-1, 2), origin_px=(ox, oy))
    finite_rows = np.isfinite(corners).all(axis=1)
    if not finite_rows.any():
        return []
    valid = corners[finite_rows]
    xmin, ymin = np.min(valid, axis=0)
    xmax, ymax = np.max(valid, axis=0)
    # Bound the number of lines before allocating, including near a perspective vanishing line.
    span = float(xmax - xmin) + float(ymax - ymin)
    if not math.isfinite(span):
        return []
    ratio = span / max(1, max_lines - 2) / step
    if not math.isfinite(ratio):
        return []
    step *= max(1, math.ceil(ratio))
    xs = np.arange(math.ceil(xmin / step), math.floor(xmax / step) + 1, dtype=float) * step
    ys = np.arange(math.ceil(ymin / step), math.floor(ymax / step) + 1, dtype=float) * step

    n = 2 if isinstance(cal, (int, float)) else max(2, int(samples))
    metric_lines: list[np.ndarray] = []
    y_samples = np.linspace(ymin, ymax, n)
    x_samples = np.linspace(xmin, xmax, n)
    metric_lines.extend(np.column_stack([np.full(n, xv), y_samples]) for xv in xs)
    metric_lines.extend(np.column_stack([x_samples, np.full(n, yv)]) for yv in ys)
    if not metric_lines:
        return []
    mapped = metrics_to_pixel(cal, np.vstack(metric_lines), origin_px=(ox, oy))
    offset = 0
    for metric_line in metric_lines:
        block = mapped[offset:offset + len(metric_line)]
        offset += len(metric_line)
        valid = block[np.isfinite(block).all(axis=1)]
        if len(valid) >= 2:
            lines_out.append([[float(x), float(y)] for x, y in valid])
    return lines_out

# Backward compatibility for old caller constant; new lines intentionally have
# no default real length.
DEFAULT_BAR_CM = math.nan
