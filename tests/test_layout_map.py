"""Standard-cell shadow rasterizer for the physical layout map (pure NumPy)."""
import numpy as np
import pytest

from vlsi_viewer.layout_map import (
    SHADOW_ARGB, build_shadow, rasterize_boxes, shadow_argb, shadow_grid,
)


def test_shadow_grid_oversamples_then_caps():
    assert shadow_grid((0, 0, 20, 20), 4.0) == (0.5, 40, 40)

    pixel, width, height = shadow_grid((0, 0, 20000, 15000), 3.0)
    assert pixel == pytest.approx(20000 / 2048)
    assert (width, height) == (2048, 1536)
    assert width <= 2048 and height <= 2048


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

    assert pixel == 0.5
    assert mask[0, 0] and mask[8, 8]
    assert not mask[20, 20]


def test_shadow_argb_packs_only_occupied_pixels():
    mask = np.zeros((2, 3), dtype=bool)
    mask[0, 1] = True
    argb = shadow_argb(mask)
    assert SHADOW_ARGB == 0xFFB39DDB
    assert argb.dtype == np.uint32
    assert argb[0, 1] == SHADOW_ARGB
    assert argb[0, 0] == 0
