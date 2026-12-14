from __future__ import annotations

import math

import numpy as np

from core.scale_calibration import (
    axis_offset_cm,
    axis_pixel_for_offset_cm,
    axis_ticks,
    calibration_constraints,
    calibration_diagnostics,
    calibration_display_text,
    calibration_lines,
    calibration_to_json_value,
    calibration_type,
    derive_calibration,
    metrics_to_pixel,
    normalize_calibration,
    pixel_to_metric,
    pixels_to_metric,
)


def test_scalar_backward_compatibility() -> None:
    cal = normalize_calibration(25.986)
    assert cal == 25.986
    assert calibration_type(cal) == "uniform"
    assert calibration_display_text(cal) == "25.986"
    assert calibration_to_json_value(cal) == 25.986


def test_session_scale_copy_keeps_final_calibration_without_refitting(monkeypatch):
    from core.reviewer_core import copy_scale_calibration

    lines = [
        {"id": "L1", "points": [[25, 15], [25, 105], [25, 185]],
         "lengths_cm": [{"segment": 0, "cm": 10}, {"segment": 1, "cm": 10}]},
        {"id": "L2", "points": [[35, 45], [142, 86]], "length_cm": 17},
    ]
    fit = derive_calibration(lines)
    assert fit["type"] == "local_field"
    expected = calibration_to_json_value(fit)

    def never_refit(*args, **kwargs):
        raise AssertionError("Committed session Scale must be reused")

    monkeypatch.setattr("core.scale_calibration.derive_calibration", never_refit)
    independent = copy_scale_calibration(fit)
    assert calibration_to_json_value(independent) == expected
    independent["lines"][0]["points"][0][0] += 1
    assert independent["lines"] != fit["lines"]


def test_batch_ticks_match_independent_single_tick_inversion():
    line = {"id": "L1", "points": [[25, 15], [25, 105], [25, 185]],
            "lengths_cm": [{"segment": 0, "cm": 10}, {"segment": 1, "cm": 10}]}
    models = [
        10., derive_calibration([line]),
        derive_calibration([line, {"id": "L2", "points": [[35, 45], [142, 86]], "length_cm": 17}]),
        normalize_calibration({"type": "affine", "matrix": [[.12, .01, -3], [-.02, .09, 1], [0, 0, 1]]}),
        normalize_calibration({"type": "homography", "matrix": [[.1, .02, -3], [.01, .1, 0], [.001, -.0002, 1]]}),
    ]
    assert {calibration_type(m) for m in models} == {"uniform", "projective_1d", "local_field", "affine", "homography"}
    for model in models:
        for horizontal in (True, False):
            for origin in (-14., 73., 212.):
                fixed, extent, step = 65., 200., 2.
                bounds = [axis_offset_cm(model, origin, edge, fixed, horizontal=horizontal) for edge in (0., extent)]
                expected = []
                for n in range(math.ceil(min(bounds) / step), math.floor(max(bounds) / step) + 1):
                    if n:
                        px = axis_pixel_for_offset_cm(model, origin, n * step, fixed, 0., extent, horizontal=horizontal)
                        if math.isfinite(px):
                            expected.append((px, (n if horizontal else -n) * step))
                actual = axis_ticks(model, origin, fixed, extent, step, horizontal=horizontal)
                np.testing.assert_allclose(actual, expected, rtol=0, atol=2e-5)


def test_two_point_line_is_uniform_and_preserves_sparse_geometry() -> None:
    cal = derive_calibration(
        [
            {
                "id": "L1",
                "points": [[100.0, 100.0], [100.0, 900.0]],
                "lengths_cm": [{"segment": 0, "cm": 40.0}],
            }
        ]
    )
    assert isinstance(cal, dict)
    assert cal["type"] == "uniform"
    assert math.isclose(cal["mean"], 20.0, rel_tol=1e-12)
    payload = calibration_to_json_value(cal)
    assert payload["type"] == "uniform"
    assert payload["lines"][0]["id"] == "L1"
    assert payload["lines"][0]["lengths_cm"] == [{"segment": 0, "cm": 40.0}]


def test_angle_only_line_is_preserved_without_fake_length() -> None:
    cal = derive_calibration(
        [
            {"id": "L1", "points": [[0.0, 0.0], [100.0, 0.0]]},
            {
                "id": "L2",
                "points": [[0.0, 0.0], [0.0, 100.0]],
                "lengths_cm": [{"segment": 0, "cm": 10.0}],
            },
        ],
        10.0,
        constraints=[{"type": "angle", "line_a": "L1", "dir_a": 1, "line_b": "L2", "dir_b": 1, "deg": 90.0}],
    )
    payload = calibration_to_json_value(cal)
    assert len(payload["lines"]) == 2
    assert "lengths_cm" not in payload["lines"][0]
    assert payload["constraints"][0]["type"] == "angle"
    assert calibration_constraints(payload)[0]["deg"] == 90.0


def test_gradient_line_uses_projective_1d_and_all_points() -> None:
    # Equal real 20-cm intervals occupy progressively longer image intervals.
    cal = derive_calibration(
        [
            {
                "id": "L1",
                "points": [[100.0, 100.0], [100.0, 500.0], [100.0, 980.0], [100.0, 1560.0]],
                "lengths_cm": [
                    {"segment": 0, "cm": 20.0},
                    {"segment": 1, "cm": 20.0},
                    {"segment": 2, "cm": 20.0},
                ],
            }
        ]
    )
    assert isinstance(cal, dict)
    assert cal["type"] == "projective_1d"
    line = calibration_lines(cal)[0]
    assert line["fit"]["type"] == "projective_1d"
    assert len(line["fit"]["coeff"]) == 3
    assert calibration_display_text(cal).startswith("[")


def test_three_independent_length_directions_can_define_affine_without_angle() -> None:
    # Image is A*[cm] with A=diag(10,20) plus shear in x; three independent
    # directions determine the affine metric without an explicit real angle.
    lines = [
        {"id": "Lx", "points": [[0.0, 0.0], [100.0, 0.0]], "lengths_cm": [{"segment": 0, "cm": 10.0}]},
        {"id": "Ly", "points": [[0.0, 0.0], [20.0, 200.0]], "lengths_cm": [{"segment": 0, "cm": 10.0}]},
        {"id": "Ld", "points": [[0.0, 0.0], [120.0, 200.0]], "lengths_cm": [{"segment": 0, "cm": math.sqrt(200.0)}]},
    ]
    cal = derive_calibration(lines)
    assert isinstance(cal, dict)
    assert cal["type"] == "affine"
    diag = calibration_diagnostics(cal)
    assert diag["affine_rank"] == 3
    # Stored mapping is canonical up to metric-plane rotation/translation; distances are exact.
    p0 = pixel_to_metric(cal, 0.0, 0.0)
    px = pixel_to_metric(cal, 100.0, 0.0)
    assert p0 is not None and px is not None
    assert math.isclose(math.dist(p0, px), 10.0, rel_tol=1e-4, abs_tol=1e-4)


def test_two_direction_multiline_does_not_invent_real_angle() -> None:
    cal = derive_calibration(
        [
            {"id": "L1", "points": [[100.0, 100.0], [600.0, 100.0]], "lengths_cm": [{"segment": 0, "cm": 20.0}]},
            {"id": "L2", "points": [[300.0, 150.0], [480.0, 700.0]], "lengths_cm": [{"segment": 0, "cm": 20.0}]},
        ]
    )
    assert isinstance(cal, dict)
    assert cal["type"] == "local_field"
    assert "matrix_px_to_cm" not in cal
    diag = calibration_diagnostics(cal)
    assert diag["affine_rank"] < 3


def test_legacy_bars_segments_cm_migrate_to_new_lines_format() -> None:
    legacy = {
        "type": "multi_line",
        "mean": 20.0,
        "bars": [
            {"points": [[0, 0], [200, 0]], "segments_cm": [10.0]},
            {"points": [[0, 20], [200, 20]], "segments_cm": [10.0]},
        ],
    }
    cal = normalize_calibration(legacy)
    payload = calibration_to_json_value(cal)
    assert "bars" not in payload
    assert len(payload.get("lines", [])) == 2
    assert payload["lines"][0]["lengths_cm"] == [{"segment": 0, "cm": 10.0}]
    assert payload["type"] in {"uniform", "local_field", "affine", "homography"}


def test_multiline_lengths_can_define_homography_without_explicit_angles() -> None:
    H = np.asarray(
        [[0.10, 0.015, 0.0], [0.0, 0.085, 0.0], [0.00045, -0.00035, 1.0]],
        dtype=float,
    )

    def map_point(p):
        v = H @ np.asarray([p[0], p[1], 1.0], dtype=float)
        return v[:2] / v[2]

    segments = [
        ((50, 50), (550, 70)),
        ((80, 180), (100, 750)),
        ((200, 100), (700, 650)),
        ((500, 120), (250, 700)),
        ((50, 650), (720, 620)),
        ((350, 50), (500, 780)),
        ((100, 350), (760, 220)),
        ((250, 250), (600, 400)),
    ]
    lines = []
    for i, (a, b) in enumerate(segments, start=1):
        cm = float(np.linalg.norm(map_point(b) - map_point(a)))
        lines.append(
            {
                "id": f"L{i}",
                "points": [list(a), list(b)],
                "lengths_cm": [{"segment": 0, "cm": cm}],
            }
        )
    cal = derive_calibration(lines)
    assert isinstance(cal, dict)
    assert cal["type"] == "homography"
    assert "matrix_px_to_cm" in cal
    assert calibration_diagnostics(cal)["homography_rank"] == 5


def test_middle_points_are_forced_collinear_and_do_not_create_fake_2d_rank() -> None:
    cal = derive_calibration(
        [
            {
                "id": "L1",
                "points": [[100.0, 100.0], [135.0, 180.0], [70.0, 250.0], [100.0, 340.0]],
                "lengths_cm": [
                    {"segment": 0, "cm": 8.0},
                    {"segment": 1, "cm": 10.0},
                    {"segment": 2, "cm": 12.0},
                ],
            }
        ]
    )
    assert isinstance(cal, dict)
    pts = np.asarray(calibration_lines(cal)[0]["points"], dtype=float)
    a, b = pts[0], pts[-1]
    d = b - a
    cross = (pts[:, 0] - a[0]) * d[1] - (pts[:, 1] - a[1]) * d[0]
    assert np.allclose(cross, 0.0, atol=1e-9)
    diag = calibration_diagnostics(cal)
    assert diag["affine_rank"] < 3
    assert cal["type"] == "projective_1d"


def test_projective_1d_extends_to_full_equal_depth_metric_grid() -> None:
    from core.scale_calibration import grid_polylines, metric_to_pixel, pixels_to_metric

    cal = derive_calibration(
        [
            {
                "id": "L1",
                "points": [[500.0, 100.0], [500.0, 190.0], [500.0, 270.0], [500.0, 340.0]],
                "lengths_cm": [
                    {"segment": 0, "cm": 10.0},
                    {"segment": 1, "cm": 10.0},
                    {"segment": 2, "cm": 10.0},
                ],
            }
        ]
    )
    assert cal["type"] == "projective_1d"
    origin = (500.0, 100.0)
    pts = np.asarray([[500.0, 100.0], [650.0, 100.0], [500.0, 340.0], [650.0, 340.0]], dtype=float)
    metric = pixels_to_metric(cal, pts, origin_px=origin)
    roundtrip = np.asarray([metric_to_pixel(cal, x, y, origin_px=origin) for x, y in metric], dtype=float)
    assert np.allclose(roundtrip, pts, atol=1e-6)
    # Same 150 pixel horizontal width represents more cm where px/cm is smaller.
    assert metric[3, 0] > metric[1, 0]

    outside_ruler = np.array([[100., -200.], [800., 620.]])
    metric = pixels_to_metric(cal, outside_ruler, origin_px=origin)
    np.testing.assert_allclose(metrics_to_pixel(cal, metric, origin_px=origin), outside_ruler, atol=1e-6)

    grid = grid_polylines(cal, 1000.0, 600.0, origin_px=origin, grid_cm=5.0, samples=7)
    horizontal = [np.asarray(line, dtype=float) for line in grid if np.ptp(np.asarray(line)[:, 1]) < 1e-7]
    assert horizontal, "projective_1d should show full 2-D preview rows"
    # Near-vertical ruler -> horizontal metric rows remain parallel to Axis X.
    assert all(np.ptp(row[:, 1]) < 1e-7 for row in horizontal)


def test_tilted_single_gradient_line_does_not_tilt_equal_depth_rows() -> None:
    from core.scale_calibration import grid_polylines, axis_pixel_for_offset_cm

    # A deliberately slightly tilted ruler with shrinking pixels per 10 cm.
    # The tilt itself must not rotate equal-depth strips across the whole frame.
    u = np.asarray([-0.06, np.sqrt(1.0 - 0.06**2)], dtype=float)
    base = np.asarray([520.0, 100.0], dtype=float)
    cumulative_px = [0.0, 90.0, 170.0, 240.0]
    points = [(base + d * u).tolist() for d in cumulative_px]
    cal = derive_calibration([
        {
            "id": "L1",
            "points": points,
            "lengths_cm": [
                {"segment": 0, "cm": 10.0},
                {"segment": 1, "cm": 10.0},
                {"segment": 2, "cm": 10.0},
            ],
        }
    ])
    assert isinstance(cal, dict) and cal["type"] == "projective_1d"
    origin = (500.0, 100.0)
    grid = grid_polylines(cal, 1000.0, 600.0, origin_px=origin, grid_cm=5.0, samples=9)
    horizontal = [np.asarray(line, dtype=float) for line in grid if np.ptp(np.asarray(line)[:, 1]) < 1e-6]
    assert horizontal, "a slightly tilted near-vertical ruler must still yield horizontal equal-depth rows"
    # Axis 5-cm ticks must be nonuniform in pixels for a gradient ruler.
    ys = [axis_pixel_for_offset_cm(cal, origin[1], cm, origin[0], 0.0, 600.0, horizontal=False) for cm in (5, 10, 15, 20)]
    diffs = np.diff(np.asarray(ys, dtype=float))
    assert np.isfinite(diffs).all()
    assert np.ptp(diffs) > 0.1


def test_compatible_second_bar_keeps_simplest_projective_model() -> None:
    first = {
        "id": "L1",
        "points": [[500.0, 100.0], [500.0, 190.0], [500.0, 270.0], [500.0, 340.0]],
        "lengths_cm": [
            {"segment": 0, "cm": 10.0},
            {"segment": 1, "cm": 10.0},
            {"segment": 2, "cm": 10.0},
        ],
    }
    base = derive_calibration([first])
    sample = np.asarray([[300.0, 220.0], [700.0, 220.0]], dtype=float)
    metric = pixels_to_metric(base, sample, origin_px=(0.0, 0.0))
    expected_cm = float(np.linalg.norm(metric[1] - metric[0]))
    second = {
        "id": "L2",
        "points": sample.tolist(),
        "lengths_cm": [{"segment": 0, "cm": expected_cm}],
    }

    combined = derive_calibration([first, second])

    assert isinstance(combined, dict)
    assert combined["type"] == "projective_1d"
    assert len(calibration_lines(combined)) == 2


def test_numpy_2_trapezoid_path_does_not_access_removed_trapz(monkeypatch) -> None:
    from core.scale_calibration import pixels_to_metric

    cal = derive_calibration(
        [
            {"id": "L1", "points": [[0.0, 0.0], [200.0, 0.0]], "lengths_cm": [{"segment": 0, "cm": 10.0}]},
            {"id": "L2", "points": [[0.0, 30.0], [120.0, 230.0]], "lengths_cm": [{"segment": 0, "cm": 12.0}]},
        ]
    )
    assert isinstance(cal, dict) and cal["type"] == "local_field"
    monkeypatch.delattr(np, "trapz", raising=False)

    mapped = pixels_to_metric(cal, np.asarray([[50.0, 60.0], [120.0, 180.0]]))

    assert np.isfinite(mapped).all()


def test_runtime_derived_calibration_is_not_refitted_by_accessors(monkeypatch) -> None:
    import core.scale_calibration as module

    cal = derive_calibration(
        [{"id": "L1", "points": [[0.0, 0.0], [200.0, 0.0]], "lengths_cm": [{"segment": 0, "cm": 10.0}]}]
    )
    assert isinstance(cal, dict)

    def unexpected_refit(*_args, **_kwargs):
        raise AssertionError("runtime calibration was refitted")

    monkeypatch.setattr(module, "derive_calibration", unexpected_refit)
    assert module.calibration_type(cal) == "uniform"
    payload = module.calibration_to_json_value(cal)
    assert payload["type"] == "uniform"
    assert "_runtime_derived" not in payload


def test_local_field_batch_inverse_round_trip() -> None:
    cal = derive_calibration(
        [
            {"id": "L1", "points": [[100.0, 80.0], [100.0, 280.0]], "lengths_cm": [{"segment": 0, "cm": 10.0}]},
            {"id": "L2", "points": [[450.0, 100.0], [520.0, 330.0]], "lengths_cm": [{"segment": 0, "cm": 16.0}]},
        ]
    )
    assert isinstance(cal, dict) and cal["type"] == "local_field"
    pixels = np.asarray([[140.0, 120.0], [300.0, 210.0], [470.0, 270.0]], dtype=float)
    metric = pixels_to_metric(cal, pixels, origin_px=(250.0, 180.0), samples=32)
    restored = metrics_to_pixel(cal, metric, origin_px=(250.0, 180.0), iterations=16)

    assert np.isfinite(restored).all()
    assert np.max(np.linalg.norm(restored - pixels, axis=1)) < 0.5


def test_longitudinal_grid_has_only_transverse_lines_at_real_tick_positions():
    from core.scale_calibration import grid_polylines, ruler_line_calibration
    bar = dict(id='A', points=[[50., 0.], [50., 60.], [50., 100.]],
               lengths_cm=[dict(segment=0, cm=5.), dict(segment=1, cm=5.)])
    cal = ruler_line_calibration(bar, positive_direction_px=[0., 1.])
    lines = np.asarray(grid_polylines(cal, 100, 100, grid_cm=5.))
    np.testing.assert_allclose(lines[:, :, 1], [[0., 0.], [60., 60.], [100., 100.]], atol=1e-8)
    np.testing.assert_allclose(np.ptp(lines[:, :, 0], axis=1), 100.)
