import numpy as np
import pytest
from shapely.geometry import MultiPolygon, Polygon, box

from core import metric_footprint as mf
from core import scale_calibration as scale


def test_curved_boundary_converges_and_detects_interior_fold():
    image = box(0, 0, 20, 8)

    def forward(xy):
        return np.column_stack((xy[:, 0], xy[:, 1] * (1 + .02 * xy[:, 0] ** 2)))

    def inverse(xy):
        return np.column_stack((xy[:, 0], xy[:, 1] / (1 + .02 * xy[:, 0] ** 2)))

    exact = 8 * (20 + .02 * 20 ** 3 / 3.)
    coarse = mf.project_footprint(image, forward, inverse, tolerance_cm=.1)
    fine = mf.project_footprint(image, forward, inverse, tolerance_cm=.001)
    assert len(fine.exterior.coords) > len(coarse.exterior.coords)
    assert abs(fine.area - exact) < min(.1, abs(coarse.area - exact))

    def folds(xy):
        return np.column_stack((xy[:, 0], xy[:, 1] + 2 * np.sin(xy[:, 1])))

    with pytest.raises(mf.FootprintError, match='fold'):
        mf.project_footprint(image, folds, lambda xy: xy)


def test_voronoi_uses_nonconvex_multipart_and_counts_duplicates_once():
    shape = MultiPolygon([Polygon([(0, 0), (6, 0), (6, 4), (0, 4)],
                                  holes=[[(2, 1), (5, 1), (5, 3), (2, 3)]]),
                          box(8, 0, 12, 4)])
    sites = [[1, 2], [1, 2], [11, 2], [4, 2], [np.nan, 5], [6.5, 2]]
    cells = mf.clipped_voronoi(shape, sites)
    assert cells[0] is not None and cells[2] is not None
    assert all(cells[i] is None for i in (1, 3, 4, 5))
    assert cells[0].intersection(cells[2]).area == pytest.approx(0.)
    assert cells[0].area + cells[2].area == pytest.approx(shape.area)
    assert mf.signed_boundary_distances(shape, [[1, 2], [4, 2], [7, 2]]).tolist() == [1., -1., -1.]
    assert mf.decode_polygon(mf.encode_polygon(shape)).equals(shape)


def test_voronoi_rebuilds_invalid_engine_cells_from_the_same_sites(monkeypatch):
    from shapely.geometry import GeometryCollection

    footprint = box(0., 0., 10., 8.).difference(box(4., 2., 6., 6.))
    crossed = Polygon([(0., 0.), (6., 8.), (0., 8.), (6., 0.)])
    monkeypatch.setattr(mf.shapely, 'voronoi_polygons',
                        lambda *args, **kwargs: GeometryCollection([crossed, box(5., 0., 10., 8.)]))
    left, right = mf.clipped_voronoi(footprint, [(2., 4.), (8., 4.)])
    assert left.area == pytest.approx(36.)
    assert right.area == pytest.approx(36.)
    assert left.intersection(right).area == pytest.approx(0.)
    assert left.union(right).equals(footprint)


def test_scale_measurement_fov_is_distinct_from_visible_projection():
    source = [[0, 0], [200, 0], [200, 100], [0, 100]]
    uniform = mf.measurement_footprint(10., source, (20, 40))
    assert uniform.measured.area == pytest.approx(200.)
    assert uniform.measured.bounds == pytest.approx((-2., -4., 18., 6.))
    calibration = dict(type='homography', mean=10., matrix_px_to_cm=[
        [.1, 0, 0], [0, .1, 0], [.001, 0, 1]], measurement_roi_px=[
        [0, 0], [100, 0], [100, 100], [0, 100]])
    footprint = mf.measurement_footprint(calibration, source, (20, 40))
    assert footprint.measured.area == pytest.approx((10 + 10/1.1) * (10/1.1)/2)
    assert footprint.visible.area > footprint.measured.area
    assert footprint.status == 'partial_measurement_domain'


def test_legacy_single_ruler_real_mapping_has_curved_boundaries_and_closed_inverse():
    bar = dict(id='L1', points=[[40, 10], [41, 50], [42, 110]],
               lengths_cm=[dict(segment=0, cm=4), dict(segment=1, cm=8)])
    calibration = scale.derive_calibration([bar])
    assert calibration['type'] == 'projective_1d'
    source = [[0, 0], [140, 0], [140, 150], [0, 150]]
    result = mf.measurement_footprint(calibration, source, (40, 10))
    assert result.status == 'sampled_coordinate_chart'
    assert result.measured.area > 0 and len(result.measured.exterior.coords) > 16
    xy = np.array([[20., 50.], [90., 85.]])
    mapped = scale.pixels_to_metric(calibration, xy, origin_px=(40, 10), samples=28)
    np.testing.assert_allclose(mf.inverse_coordinates(calibration, mapped, (40, 10)), xy, atol=1.e-5)
