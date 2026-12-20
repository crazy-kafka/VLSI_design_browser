"""Standard-cell shadow rasterizer for the physical layout map (pure NumPy)."""
import math

import numpy as np
import pytest

from vlsi_viewer.layout_map import (
    SHADOW_ARGB, SHADOW_MAX_SIDE, SHADOW_OVERSAMPLE, build_shadow, composite_shadow,
    rasterize_box_indices, rasterize_box_range, rasterize_boxes, shadow_argb,
    shadow_grid,
)


def test_shadow_grid_oversamples_then_caps():
    pixel, width, height = shadow_grid((0, 0, 20, 20), 4.0)
    assert pixel == pytest.approx(4.0 / SHADOW_OVERSAMPLE)
    assert width == math.ceil(20 / pixel - 1e-9)
    assert height == math.ceil(20 / pixel - 1e-9)

    pixel, width, height = shadow_grid((0, 0, 20000, 15000), 3.0)
    assert pixel == pytest.approx(max(3.0 / SHADOW_OVERSAMPLE, 20000 / SHADOW_MAX_SIDE))
    assert width == math.ceil(20000 / pixel - 1e-9)
    assert height == math.ceil(15000 / pixel - 1e-9)
    assert max(width, height) == SHADOW_MAX_SIDE


def test_shadow_grid_respects_an_explicit_cap():
    pixel, width, height = shadow_grid((0, 0, 20, 20), 4.0, max_side=10)
    assert pixel == pytest.approx(2.0)
    assert (width, height) == (10, 10)


def test_rasterizer_marks_cells_and_overlaps_once():
    box = np.array([[0, 0, 2, 2]], dtype=np.float32)
    mask = rasterize_boxes(box, (0, 0, 20, 20), 1.0, 20, 20)
    assert mask.sum() == 4
    assert mask[0, 0] and mask[1, 1]

    duplicate = np.repeat(box, 2, axis=0)
    assert rasterize_boxes(duplicate, (0, 0, 20, 20), 1.0, 20, 20).sum() == 4


def test_rasterizer_clips_outside_and_drops_degenerate():
    boxes = np.array([
        [-5, -5, 1, 1],       # clipped to one pixel
        [30, 30, 40, 40],     # fully outside
        [5, 5, 5, 8],         # zero width
        [8, 8, 4, 4],         # reversed but valid
    ], dtype=np.float32)
    mask = rasterize_boxes(boxes, (0, 0, 20, 20), 1.0, 20, 20)
    assert mask.sum() == 1 + 16
    assert mask[0, 0]
    assert mask[4, 4] and mask[7, 7]
    assert not mask[8, 8]
    assert not mask[12, 12]


def test_rasterizer_rows_are_physical_bottom_up():
    box = np.array([[8, 8, 10, 10]], dtype=np.float32)
    mask = rasterize_boxes(box, (0, 0, 20, 20), 1.0, 20, 20)
    assert mask[8, 8] and mask[9, 9]
    assert not mask[0, 0]


def test_rasterizer_honours_the_include_mask_across_chunks():
    boxes = np.array([[0, 0, 2, 2], [4, 4, 6, 6]], dtype=np.float32)
    mask = rasterize_boxes(boxes, (0, 0, 20, 20), 1.0, 20, 20,
                           include=np.array([True, False]), chunk=1)
    assert mask[0, 0] and not mask[4, 4]


def test_build_shadow_excludes_macros_but_keeps_other_boxes():
    geom = np.array([
        [0, 0, 2, 2],        # standard cell
        [4, 4, 5, 5],        # physical-only tap (caller passes every non-macro box)
        [10, 10, 14, 14],    # hard macro
    ], dtype=np.float32)
    is_macro = np.array([False, False, True])
    mask, pixel = build_shadow(geom, is_macro, (0, 0, 20, 20), 4.0)
    expected_pixel, width, height = shadow_grid((0, 0, 20, 20), 4.0)

    assert pixel == expected_pixel
    assert mask.shape == (height, width)

    def at(x, y):
        return bool(mask[int(y / pixel), int(x / pixel)])

    assert at(1, 1)          # standard cell
    assert at(4.5, 4.5)      # physical-only tap
    assert not at(11, 11)    # hard macro is excluded from the shadow


def test_shadow_argb_packs_only_occupied_pixels():
    mask = np.zeros((2, 3), dtype=bool)
    mask[0, 1] = True
    argb = shadow_argb(mask)
    assert SHADOW_ARGB == 0xFFA0A8B0
    assert argb.dtype == np.uint32
    assert argb[0, 1] == SHADOW_ARGB
    assert argb[0, 0] == 0


def test_rasterize_box_range_matches_the_full_raster_window():
    boxes = np.array([[2, 2, 6, 6], [8, 8, 10, 10]], dtype=np.float32)
    extent = (0, 0, 20, 20)
    full = rasterize_boxes(boxes, extent, 1.0, 20, 20)

    mask, row0, col0 = rasterize_box_range(
        boxes, None, 1, 2, extent, 1.0, 20, 20)
    assert (row0, col0) == (8, 8)
    np.testing.assert_array_equal(mask, full[8:10, 8:10])

    include = np.array([True, False])
    mask, row0, col0 = rasterize_box_range(
        boxes, include, 0, 2, extent, 1.0, 20, 20, chunk=1)
    assert (row0, col0) == (2, 2)
    np.testing.assert_array_equal(mask, full[2:6, 2:6])


def test_rasterize_box_range_matches_the_full_raster_on_a_float32_boundary():
    """The window origin must use the same float32 index math as the full raster."""
    extent = (0.0, 0.0, 20.0, 20.0)
    pixel = 0.3
    width = height = math.ceil(20 / pixel - 1e-9)
    boxes = np.array([[15.0, 15.0, 15.3, 15.3]], dtype=np.float32)
    full = rasterize_boxes(boxes, extent, pixel, width, height)

    mask, row0, col0 = rasterize_box_range(
        boxes, None, 0, 1, extent, pixel, width, height)
    np.testing.assert_array_equal(
        mask, full[row0:row0 + mask.shape[0], col0:col0 + mask.shape[1]])


def test_rasterize_box_range_clips_the_window_to_the_die_edge():
    """A ceil-sized window can overhang the extent; boxes beyond the die must not paint."""
    extent = (0.0, 0.0, 10.3, 10.3)
    pixel = 0.4
    width = height = math.ceil(10.3 / pixel - 1e-9)
    boxes = np.array([
        [8.0, 0.0, 12.0, 1.0],       # reaches the last pixel column
        [0.0, 1.5, 2.0, 2.0],        # reaches the last pixel rows
        [10.35, 1.5, 12.0, 2.0],     # outside the die, inside the ceil overhang
        [4.0, 4.0, 5.0, 5.0],
    ], dtype=np.float32)
    full = rasterize_boxes(boxes, extent, pixel, width, height)

    mask, row0, col0 = rasterize_box_range(
        boxes, None, 0, 3, extent, pixel, width, height)
    np.testing.assert_array_equal(
        mask, full[row0:row0 + mask.shape[0], col0:col0 + mask.shape[1]])

    red = 0xFFFF0000
    out = composite_shadow(full, boxes, None, extent, pixel, [(0, 3, red)])
    assert not np.any((out == red) & ~full)


def test_rasterize_box_range_returns_none_when_nothing_to_draw():
    boxes = np.array([[0, 0, 2, 2], [4, 4, 6, 6]], dtype=np.float32)
    extent = (0, 0, 20, 20)
    assert rasterize_box_range(boxes, None, 2, 2, extent, 1.0, 20, 20) == (None, 0, 0)
    assert rasterize_box_range(
        boxes, np.array([False, False]), 0, 2, extent, 1.0, 20, 20) == (None, 0, 0)
    outside = np.array([[50, 50, 60, 60]], dtype=np.float32)
    assert rasterize_box_range(
        outside, None, 0, 1, extent, 1.0, 20, 20) == (None, 0, 0)


def test_composite_shadow_applies_layers_in_order_over_the_base():
    boxes = np.array([[0, 0, 2, 2], [1, 1, 3, 3], [3, 3, 4, 4]], dtype=np.float32)
    extent = (0, 0, 4, 4)
    base = rasterize_boxes(boxes, extent, 1.0, 4, 4)
    red, green = 0xFFFF0000, 0xFF00FF00

    out = composite_shadow(base, boxes, None, extent, 1.0,
                           [(0, 1, red), (1, 2, green)])
    assert out.shape == (4, 4) and out.dtype == np.uint32
    assert out[0, 0] == red
    assert out[1, 1] == green       # later layer wins on overlap
    assert out[2, 2] == green
    assert out[3, 3] == SHADOW_ARGB  # base silhouette outside every layer

    np.testing.assert_array_equal(
        composite_shadow(base, boxes, None, extent, 1.0, []),
        shadow_argb(base))


def test_composite_shadow_full_range_fast_path_recolors_the_base():
    boxes = np.array([[0, 0, 2, 2], [3, 3, 4, 4]], dtype=np.float32)
    extent = (0, 0, 4, 4)
    base = rasterize_boxes(boxes, extent, 1.0, 4, 4)
    red = 0xFFFF0000

    out = composite_shadow(base, boxes, None, extent, 1.0, [(0, len(boxes), red)])
    assert out[0, 0] == red and out[3, 3] == red
    assert out[0, 3] == 0           # outside the silhouette stays transparent


def test_composite_shadow_handles_empty_inputs():
    empty = np.zeros((3, 3), dtype=bool)
    no_boxes = np.zeros((0, 4), dtype=np.float32)
    extent = (0, 0, 3, 3)
    assert not composite_shadow(empty, no_boxes, None, extent, 1.0, []).any()
    assert not composite_shadow(
        empty, no_boxes, None, extent, 1.0, [(0, 0, 0xFFFF0000)]).any()


def test_rasterize_box_indices_matches_the_selected_full_raster():
    boxes = np.array([
        [0, 0, 2, 2], [4, 0, 6, 2], [0, 4, 2, 6], [4, 4, 6, 6],
    ], dtype=np.float32)
    extent = (0.0, 0.0, 10.0, 10.0)
    pixel, w, h = shadow_grid(extent, 2.0)
    idx = np.array([0, 2])
    mask, row0, col0 = rasterize_box_indices(
        boxes, None, idx, extent, pixel, w, h)
    want = rasterize_boxes(boxes[idx], extent, pixel, w, h)
    ys, xs = np.nonzero(want)
    assert row0 == int(ys.min()) and col0 == int(xs.min())
    assert mask.shape == (int(ys.max() - ys.min() + 1),
                          int(xs.max() - xs.min() + 1))
    assert np.array_equal(mask, want[row0:row0 + mask.shape[0],
                                     col0:col0 + mask.shape[1]])


def test_rasterize_box_indices_respects_include_and_empty_selections():
    boxes = np.array([[0, 0, 2, 2], [4, 4, 6, 6]], dtype=np.float32)
    extent = (0.0, 0.0, 10.0, 10.0)
    pixel, w, h = shadow_grid(extent, 2.0)
    assert rasterize_box_indices(
        boxes, None, [], extent, pixel, w, h) == (None, 0, 0)
    include = np.array([False, True])
    assert rasterize_box_indices(
        boxes, include, [0], extent, pixel, w, h) == (None, 0, 0)


def test_composite_shadow_accepts_index_and_boolean_selections_in_order():
    boxes = np.array([
        [0, 0, 2, 2], [2, 0, 4, 2], [0, 2, 2, 4], [2, 2, 4, 4],
    ], dtype=np.float32)
    extent = (0.0, 0.0, 4.0, 4.0)
    pixel, w, h = shadow_grid(extent, 1.0)
    base = rasterize_boxes(boxes, extent, pixel, w, h)
    red, blue = 0xFFFF0000, 0xFF0000FF
    out = composite_shadow(
        base, boxes, None, extent, pixel,
        [(np.array([0, 2]), red), (np.array([False, False, True, True]), blue)])
    # Probe a pixel inside the bottom-left box (row 0 is bottom-up).
    def at(x, y):
        row = int(y / pixel)
        col = int(x / pixel)
        return int(out[row, col])
    assert at(1, 1) == red       # selected by indices, not by the later mask
    assert at(3, 1) == SHADOW_ARGB
    assert at(1, 3) == blue      # selected by both; later selection wins
    assert at(3, 3) == blue
    # Empty selection is a no-op.
    same = composite_shadow(base, boxes, None, extent, pixel,
                            [(np.array([], dtype=np.intp), red)])
    assert np.array_equal(same, shadow_argb(base))
