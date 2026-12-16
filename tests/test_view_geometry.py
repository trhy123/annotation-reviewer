import numpy as np
from core.scale_calibration import fixed_local_field
from rendering.view_geometry import can_rectify, local_view, plane_matrix


def test_one_dimensional_scale_and_unreviewed_field_have_no_plane():
    assert not can_rectify(None)
    assert not can_rectify(dict(type='ruler_1d'))
    assert not can_rectify(dict(type='local_field', field_domain_review='fold'))
    assert can_rectify(20.0)
    assert np.allclose(plane_matrix(20.), np.eye(3))


def test_local_rectification_matches_metric_samples_and_inverse():
    from core.scale_calibration import pixels_to_metric
    line = dict(id='L1', points=[[20,20], [100,20], [160,20]], segments_cm=[10.,10.])
    cal = fixed_local_field(dict(type='local_field', lines=[line]), anchor_px=[0,0], domain_px=[0,0,240,180])
    assert can_rectify(cal)
    m = np.array([[1.,0.,8.],[0.,1.,7.],[0.,0.,1.]])
    view = local_view(cal, m, (260,200), 0.)
    points = np.array([[40.,40.],[110.,90.],[150.,120.]])
    mapped = np.array([view.forward(*(p+[8,7])) for p in points])
    metrics = pixels_to_metric(cal, points, origin_px=(0.,0.))
    assert np.allclose(np.diff(mapped, axis=0), np.diff(metrics, axis=0)*view.scale, atol=.1)
    for pair, target in zip(mapped, points):
        assert np.allclose(view.inverse(*pair), target+[8,7], atol=.35)
    frame = np.zeros((200,260,3), np.uint8)
    frame[94:101,115:122] = 255
    x,y = np.rint(mapped[1]).astype(int)
    assert view.warp(frame)[y,x,0] == 255
    from rendering.export_annotations import finish_export_frame
    exported = finish_export_frame(frame.copy(), 1, {}, {}, dict(local_view=view, show_hud=False),
                                   (x-5, y-5, 10, 10), m)
    assert exported.shape == (10, 10, 3)
    assert exported[5, 5, 0] == 255


def test_raster_lookup_tracks_surface_size_and_preserves_invalid_margin():
    import cv2
    from rendering.view_geometry import LocalView

    y, x = np.mgrid[:20, :30]
    lookup = np.dstack((x, y)).astype(np.float32)
    lookup[:2] = np.nan
    view = LocalView({}, np.eye(3), np.eye(3), 1., lookup)
    low, high = view.bounds((-5, -5), (45, 22))
    np.testing.assert_array_equal([low, high], [[0, 2], [29, 19]])
    source = np.arange(60 * 80, dtype=np.uint16).reshape(60, 80)
    for rect in ((2, 3, 60, 40), (2, 3, 60, 40), (5, 6, 30, 20)):
        left, top, width, height = rect
        expected = lookup * np.float32([width/30, height/20]) + np.float32([left, top])
        np.testing.assert_array_equal(view.warp(source, rect), cv2.remap(source, expected, None, cv2.INTER_LINEAR))
