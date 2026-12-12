"""Pure raster helpers and boundary tracer for pixel-based density/contour."""
import math

import numpy as np
import pytest

from vlsi_viewer import raster_contour as rc
from vlsi_viewer.layout_map import rasterize_boxes


def test_raster_grid_defaults_to_half_a_grid_cell():
    pixel, width, height, ext = rc.raster_grid((0, 0, 20, 20), gap=6.0, grid_size=4.0)
    assert pixel == pytest.approx(2.0)
    assert ext == (-3.0, -3.0, 23.0, 23.0)
    assert (width, height) == (13, 13)


def test_raster_grid_caps_the_padded_long_side():
    pixel, width, height, ext = rc.raster_grid(
        (0, 0, 2600, 1800), gap=4.56, grid_size=2.28, max_side=100)
    assert ext == pytest.approx((-2.28, -2.28, 2602.28, 1802.28))
    assert pixel == pytest.approx(2604.56 / 100)
    assert width == 100
    assert height == math.ceil(1804.56 / pixel - 1e-9)
    assert max(width, height) == 100


def test_raster_grid_explicit_pixel_is_still_capped():
    pixel, width, height, _ext = rc.raster_grid(
        (0, 0, 2600, 1800), gap=4.56, grid_size=2.28, pixel=1.14, max_side=100)
    assert pixel == pytest.approx(2604.56 / 100)


def test_raster_grid_rejects_bad_input():
    with pytest.raises(ValueError):
        rc.raster_grid((0, 0, 0, 10), gap=0.0, grid_size=2.0)
    with pytest.raises(ValueError):
        rc.raster_grid((0, 0, 10, 10), gap=-1.0, grid_size=2.0)
    with pytest.raises(ValueError):
        rc.raster_grid((0, 0, 10, 10), gap=0.0, grid_size=2.0, pixel=0.0)
    with pytest.raises(ValueError):
        rc.raster_grid((0, 0, 10, 10), gap=0.0, grid_size=2.0, max_side=0)


def test_raster_union_mask_matches_a_full_raster_on_the_padded_extent():
    boxes = np.array([[2, 2, 4, 4], [10, 10, 11, 11]], dtype=np.float32)
    pixel, width, height, ext = rc.raster_grid((0, 0, 20, 20), gap=2.0, grid_size=4.0)
    mask, row0, col0 = rc.raster_union_mask(
        boxes, None, 2.0, pixel, ext, width, height)

    padded = boxes.astype(np.float64, copy=True)
    padded[:, :2] -= 1.0
    padded[:, 2:] += 1.0
    full = rasterize_boxes(padded, ext, pixel, width, height)
    np.testing.assert_array_equal(
        mask, full[row0:row0 + mask.shape[0], col0:col0 + mask.shape[1]])


def test_raster_union_mask_honours_include_and_empty():
    boxes = np.array([[2, 2, 4, 4], [10, 10, 11, 11]], dtype=np.float32)
    pixel, width, height, ext = rc.raster_grid((0, 0, 20, 20), gap=0.0, grid_size=1.0)
    only_first, _r, _c = rc.raster_union_mask(
        boxes, np.array([True, False]), 0.0, pixel, ext, width, height)
    both, _r, _c = rc.raster_union_mask(boxes, None, 0.0, pixel, ext, width, height)
    assert only_first.sum() < both.sum()
    assert rc.raster_union_mask(
        boxes, np.array([False, False]), 0.0, pixel, ext, width, height) == (None, 0, 0)
    assert rc.raster_union_mask(
        np.zeros((0, 4), dtype=np.float32), None, 0.0, pixel, ext, width, height) == (None, 0, 0)


def _area(loops):
    total = 0.0
    for loop in loops:
        s = 0.0
        for i in range(len(loop) - 1):
            (x0, y0), (x1, y1) = loop[i], loop[i + 1]
            s += x0 * y1 - x1 * y0
        total += s / 2.0
    return total


def test_mask_loops_single_pixel_is_closed_and_maps_offsets():
    mask = np.zeros((3, 3), dtype=bool)
    mask[1, 1] = True
    loops = rc.mask_loops(mask, 10.0, 20.0, 0.5)
    assert len(loops) == 1
    loop = loops[0]
    assert loop[0] == loop[-1]
    assert set(loop) == {(10.5, 20.5), (11.0, 20.5), (11.0, 21.0), (10.5, 21.0)}


def test_mask_loops_rectangle_is_collinear_simplified():
    mask = np.zeros((4, 6), dtype=bool)
    mask[1:3, 2:5] = True
    loops = rc.mask_loops(mask, 0.0, 0.0, 1.0)
    assert len(loops) == 1
    assert len(loops[0]) == 5          # 4 corners + closure
    assert _area(loops) == pytest.approx(6.0)


def test_mask_loops_disjoint_and_diagonal_are_separate():
    disjoint = np.zeros((3, 6), dtype=bool)
    disjoint[1, 1] = True
    disjoint[1, 4] = True
    assert len(rc.mask_loops(disjoint, 0.0, 0.0, 1.0)) == 2

    for first in ((0, 0), (0, 1)):
        diagonal = np.zeros((2, 2), dtype=bool)
        diagonal[first[1], first[0]] = True
        diagonal[1 - first[1], 1 - first[0]] = True
        loops = rc.mask_loops(diagonal, 0.0, 0.0, 1.0)
        assert len(loops) == 2
        assert _area(loops) == pytest.approx(2.0)


def test_mask_loops_donut_has_outer_and_hole():
    mask = np.ones((5, 5), dtype=bool)
    mask[1:4, 1:4] = False
    loops = rc.mask_loops(mask, 0.0, 0.0, 1.0)
    assert len(loops) == 2
    assert _area(loops) == pytest.approx(16.0)


def test_mask_loops_empty_and_border_pixel():
    assert rc.mask_loops(np.zeros((4, 4), dtype=bool), 0.0, 0.0, 1.0) == []
    mask = np.zeros((2, 2), dtype=bool)
    mask[0, 1] = True
    loops = rc.mask_loops(mask, 0.0, 0.0, 1.0)
    assert len(loops) == 1 and loops[0][0] == loops[0][-1]


def test_mask_loops_signed_area_equals_mask_area_on_random_masks():
    rng = np.random.default_rng(7)
    for _ in range(10):
        mask = rng.random((20, 20)) < 0.35
        loops = rc.mask_loops(mask, 0.0, 0.0, 1.0)
        assert _area(loops) == pytest.approx(float(mask.sum()))


def test_mask_loops_trace_cap_returns_empty(monkeypatch):
    mask = np.ones((4, 4), dtype=bool)
    monkeypatch.setattr(rc, "MAX_TRACE_EDGES", 1)
    assert rc.mask_loops(mask, 0.0, 0.0, 1.0) == []
