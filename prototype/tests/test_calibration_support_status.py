import numpy as np

from prototype.calibrated_camera_geometry import CalibratedCameraGeometry


def geometry_without_alignment():
    """A geometry instance with no accepted alignment for any panel."""
    instance = object.__new__(CalibratedCameraGeometry)
    instance._current = {}
    return instance


def test_missing_alignment_is_not_reported_as_outside_the_calibrated_region():
    supported, status = geometry_without_alignment().point_support('left', [0.3, 0.4])
    assert supported is False
    assert status == 'alignment_unavailable'
    assert geometry_without_alignment().point_supported('left', [0.3, 0.4]) is False


def test_point_inside_and_outside_the_calibrated_hull_are_distinguished():
    instance = object.__new__(CalibratedCameraGeometry)
    anchor = {'record': {'projection_scope': 'local_marked_region',
                         'image_hull_normalized': [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]}}
    instance._current = {'left': (anchor, np.eye(3))}
    # Points are given in the 640x360 working frame the caller projects from.
    assert instance.point_support('left', [320., 180.]) == (True, 'supported')
    assert instance.point_support('left', [608., 342.]) == (False, 'outside_calibrated_region')
