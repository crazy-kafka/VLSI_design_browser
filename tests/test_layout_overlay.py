"""Scale-aware highlight overlay helpers (pure NumPy)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest

from vlsi_viewer.layout_map import (
    build_highlight_coverage, coverage_to_argb, pack_coverage, split_coverage,
)


def _overlay(boxes, extent, pixel, width, height, layers, include=None):
    return build_highlight_coverage(boxes, include, extent, pixel, width, height,
                                    layers)


def _argb(levels, palette, index=0):
    return coverage_to_argb(levels[index][1], palette)


def test_pooling_does_not_bleed_dense_lower_coverage_into_sparse_upper():
    # A dense lower layer covers the whole raster; a one-cell upper layer
    # covers one source pixel. At the 2x level the upper layer wins the id but
    # must carry only 1/4 coverage, not the dense layer's full coverage.
    boxes = np.array([[0, 0, 4, 4], [0, 0, 1, 1]], dtype=np.float32)
    levels, palette = _overlay(
        boxes, (0, 0, 4, 4), 1.0, 4, 4,
        [(slice(0, 1), 0xFFFF0000), (np.array([1]), 0xFF0000FF)])
    ids, cov = split_coverage(levels[1][1])
    assert ids[0, 0] == 2
    assert 40 <= int(cov[0, 0]) <= 90
    assert ids[1, 1] == 1 and int(cov[1, 1]) == 255


def test_sparse_highlight_builder_resolves_final_priority_and_threshold():
    from vlsi_viewer.layout_map import build_sparse_highlights

    boxes = np.array([[0, 0, 1, 1], [2, 0, 3, 1],
                      [4, 0, 5, 1], [6, 0, 7, 1]], dtype=np.float32)
    include = np.array([True, True, True, False])
    layers = [(slice(0, 3), 0xFFFF0000),
              (np.array([1, 3]), 0xFF0000FF)]
    groups = build_sparse_highlights(boxes, include, layers, max_boxes=4)
    assert groups is not None
    assert [int(argb) for _boxes, argb in groups] == [0xFFFF0000, 0xFF0000FF]
    red_boxes, _red = groups[0]
    blue_boxes, _blue = groups[1]
    assert red_boxes[:, 0].tolist() == [0.0, 4.0]     # box 1 was overridden
    assert blue_boxes[:, 0].tolist() == [2.0]         # box 3 is hidden

    # Total selected occurrences exceed the cap -> caller must use dense path.
    assert build_sparse_highlights(boxes, include, layers, max_boxes=3) is None
    assert build_sparse_highlights(boxes, include, [], max_boxes=3) == []


def test_highlight_grid_caps_the_raster_long_side():
    from vlsi_viewer.layout_map import highlight_grid

    pixel, width, height = highlight_grid((0, 0, 2600, 1800), 0.3, max_side=4096)
    assert max(width, height) <= 4096
    assert width * pixel >= 2600 and height * pixel >= 1800
    assert pixel > 0.3
    exact, ew, eh = highlight_grid((0, 0, 2600, 1800), 0.3, max_side=20000)
    assert exact == 0.3 and ew == 8667 and eh == 6000


def test_overlay_keeps_an_isolated_mark_at_every_mip_level():
    # One 1x1 box on a 16x16 raster: one occupied source pixel must survive
    # max-pooling all the way down to the 1x1 level.
    boxes = np.array([[1, 1, 2, 2]], dtype=np.float32)
    levels, palette = _overlay(boxes, (0, 0, 16, 16), 1.0, 16, 16,
                               [(0, 1, 0xFFFF0000)])
    assert levels[0][0] == 1.0
    assert palette.tolist() == [0, 0xFFFF0000]
    for pixel, packed in levels:
        ids, cov = split_coverage(packed)
        assert np.any(ids > 0), f"mark lost at pixel={pixel}"
        assert np.all(cov[ids > 0] > 0), f"coverage lost at pixel={pixel}"
        argb = coverage_to_argb(packed, palette)
        assert np.any((argb & 0x00FFFFFF) == 0x00FF0000)
    assert levels[-1][1].shape == (1, 1)


def test_overlay_composites_layers_in_order_and_is_transparent_elsewhere():
    boxes = np.array([[0, 0, 4, 4], [2, 2, 6, 6]], dtype=np.float32)
    levels, palette = _overlay(boxes, (0, 0, 8, 8), 1.0, 8, 8,
                               [(0, 1, 0xFFFF0000), (1, 2, 0xFF0000FF)])
    ids, _cov = split_coverage(levels[0][1])
    image = _argb(levels, palette)
    assert ids[0, 0] == 1 and (image[0, 0] & 0xFFFFFF) == 0xFF0000
    assert ids[3, 3] == 2 and (image[3, 3] & 0xFFFFFF) == 0x0000FF
    assert ids[5, 5] == 2
    assert ids[7, 7] == 0 and image[7, 7] == 0


def test_overlay_is_borderless():
    boxes = np.array([[2, 2, 4, 4]], dtype=np.float32)
    levels, palette = _overlay(boxes, (0, 0, 8, 8), 1.0, 8, 8,
                               [(0, 1, 0xFF202020)])
    ids, _cov = split_coverage(levels[0][1])
    image = _argb(levels, palette)
    assert (image[2, 2] & 0xFFFFFF) == 0x202020
    # Highlighted tiles have no contrast halo/rim on their neighbours.
    assert ids[1, 2] == 0 and image[1, 2] == 0
    assert ids[2, 1] == 0 and image[2, 1] == 0
    assert image[0, 0] == 0


def test_overlay_averages_coverage_and_preserves_isolated_marks():
    # One source pixel on a 4x4 raster: the 2x2 pooled level must carry ~1/4
    # coverage rather than OR-ing to full coverage; deeper levels stay non-zero.
    boxes = np.array([[0, 0, 1, 1]], dtype=np.float32)
    levels, palette = _overlay(boxes, (0, 0, 4, 4), 1.0, 4, 4,
                               [(0, 1, 0xFFFF0000)])
    _ids0, cov0 = split_coverage(levels[0][1])
    _ids1, cov1 = split_coverage(levels[1][1])
    _ids_last, cov_last = split_coverage(levels[-1][1])
    assert cov0.max() == 255
    assert 40 <= int(cov1.max()) <= 90          # ~25 %, not saturated
    assert int(cov_last.max()) > 0              # an isolated mark never vanishes
    assert int(palette[1]) == 0xFFFF0000


def test_overlay_respects_include_and_empty_layers():
    boxes = np.array([[0, 0, 4, 4]], dtype=np.float32)
    include = np.array([False])
    levels, palette = _overlay(boxes, (0, 0, 8, 8), 1.0, 8, 8,
                               [(0, 1, 0xFFFF0000)], include=include)
    assert levels == [] and len(palette) == 0


def test_sparse_highlight_coverage_is_not_saturated_at_fit_scale():
    # 64x64 raster, 50% cell fill, 10% of cells highlighted: at a 2x pooled
    # display level only ~15-30% of pixels should be marked, not every pixel.
    boxes = np.array([[x, y, x + 1, y + 1]
                      for y in range(0, 64, 2) for x in range(0, 64, 2)],
                     dtype=np.float32)
    n = len(boxes)
    sel = np.arange(0, n, 10, dtype=np.int32)
    levels, palette = _overlay(boxes, (0, 0, 64, 64), 1.0, 64, 64,
                               [(sel, 0xFFFF0000)])
    ids, cov = split_coverage(levels[1][1])
    marked = ids > 0
    assert 0.05 < float(marked.mean()) < 0.40
    assert float(cov[marked].mean()) < 200       # sparse blocks are not solid
    image = coverage_to_argb(levels[1][1], palette)
    a = (image[marked] >> 24) & 0xFF
    assert a.size and int(a.min()) >= 150         # still visible (alpha floor)

    # A dense population still approaches full coverage.
    levels_dense, _ = _overlay(boxes, (0, 0, 64, 64), 1.0, 64, 64,
                               [(np.arange(n, dtype=np.int32), 0xFFFF0000)])
    ids_d, _cov_d = split_coverage(levels_dense[1][1])
    assert float((ids_d > 0).mean()) > 0.85


@pytest.fixture(scope="module")
def app():
    from PyQt5.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _close_windows(app):
    yield
    from PyQt5.QtWidgets import QApplication
    for widget in list(QApplication.topLevelWidgets()):
        widget.close()
    app.processEvents()


def _tiny_physical(tmp_path):
    import json
    from vlsi_viewer.physical import build_physical
    cell = tmp_path / "cell.json"
    cell.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    top = tmp_path / "top.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [(0, 0), (20, 20)],
        "instances": {
            "a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
            "b": {"cell_name": "C1", "location_x": 4, "location_y": 4},
        },
    }))
    return build_physical([str(top)], str(cell), grid_size=4.0)


def _render_marker_item(item, scene_side, image_side, scale):
    from PyQt5.QtCore import QRectF
    from PyQt5.QtGui import QImage, QPainter
    from PyQt5.QtWidgets import QGraphicsScene

    scene = QGraphicsScene()
    scene.setSceneRect(QRectF(0, 0, scene_side, scene_side))
    scene.addItem(item)
    item.show()
    item.update_level(scale, None)
    image = QImage(image_side, image_side, QImage.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    scene.render(painter, QRectF(0, 0, image_side, image_side),
                 QRectF(0, 0, scene_side, scene_side))
    painter.end()
    return image


def _red_pixels(image, x0, y0, x1, y1):
    out = []
    for y in range(max(0, y0), min(image.height(), y1 + 1)):
        for x in range(max(0, x0), min(image.width(), x1 + 1)):
            c = image.pixelColor(x, y)
            if c.alpha() == 255 and c.name() == "#ff0000":
                out.append((x, y))
    return out


def test_marker_overlay_draws_solid_device_space_marks_and_true_boxes(app):
    from vlsi_viewer.ui_layout_cells import MarkerOverlayItem

    boxes = np.array([[10, 10, 11, 11], [50, 50, 70, 70]], dtype=np.float32)
    item = MarkerOverlayItem((0, 0, 100, 100), marker_px=3.0)
    item.set_highlight_data([(boxes, 0xFFFF0000)])
    image = _render_marker_item(item, 100, 100, 1.0)
    tiny = _red_pixels(image, 5, 84, 15, 95)
    large = _red_pixels(image, 48, 28, 72, 52)
    assert 6 <= len(tiny) <= 16          # 3px marker, not a 1px dot
    assert len(large) >= 350             # true 20x20 box, not a marker
    # No rim/halo: every painted pixel is the exact full-opacity layer colour.
    painted = _red_pixels(image, 0, 0, 99, 99)
    assert len(painted) == len(tiny) + len(large)

    # Zooming in makes the tiny box draw at its true geometry (5x5 px).
    zoom_item = MarkerOverlayItem((0, 0, 100, 100), marker_px=3.0)
    zoom_item.set_highlight_data([(boxes, 0xFFFF0000)])
    zoomed = _render_marker_item(zoom_item, 100, 500, 5.0)
    tiny_zoomed = _red_pixels(zoomed, 45, 440, 60, 455)
    assert len(tiny_zoomed) == 25


def test_marker_overlay_draws_later_priority_layer_on_top(app):
    from vlsi_viewer.ui_layout_cells import MarkerOverlayItem

    lower = np.array([[40, 40, 60, 60]], dtype=np.float32)
    upper = np.array([[48, 48, 52, 52]], dtype=np.float32)
    item = MarkerOverlayItem((0, 0, 100, 100), marker_px=3.0)
    item.set_highlight_data([(lower, 0xFFFF0000), (upper, 0xFF0000FF)])
    image = _render_marker_item(item, 100, 100, 1.0)
    # Physical (50,50) -> scene (50,50); upper blue layer wins there.
    center = image.pixelColor(50, 50)
    assert center.alpha() == 255 and center.name() == "#0000ff"
    # Lower-only corner stays red.
    corner = image.pixelColor(41, 41)
    assert corner.alpha() == 255 and corner.name() == "#ff0000"


def test_mip_overlay_picks_the_level_closest_to_the_screen_scale(app):
    from vlsi_viewer.ui_layout_cells import MipOverlayItem
    item = MipOverlayItem((0, 0, 16, 16), target_px=2.5)
    ids = np.zeros((16, 16), dtype=np.uint8)
    cov = np.zeros((16, 16), dtype=np.uint8)
    packed = pack_coverage(ids, cov)
    item.set_highlight_data(
        [(1.0, packed), (2.0, packed[::2, ::2]), (4.0, packed[::4, ::4])],
        [0, 0xFFFF0000])
    item.update_level(1.0)
    assert item.level_pixel == 2.0
    item.update_level(3.0)
    assert item.level_pixel == 1.0
    item.update_level(0.5)
    assert item.level_pixel == 4.0


def test_mip_overlay_crops_a_large_level_to_the_visible_rect(app, monkeypatch):
    from vlsi_viewer import ui_layout_cells
    from vlsi_viewer.ui_layout_cells import MipOverlayItem

    monkeypatch.setattr(ui_layout_cells, "OVERLAY_MAX_FULL_PIXELS", 100)
    ids = np.zeros((100, 100), dtype=np.uint8)
    ids[20:40, 10:30] = 1
    cov = np.where(ids > 0, 255, 0).astype(np.uint8)
    item = MipOverlayItem((0, 0, 100, 100))
    item.set_highlight_data([(1.0, pack_coverage(ids, cov))],
                            [0, 0xFFFF0000])
    item.update_level(1.0, view_rect=(10, 20, 30, 40))
    assert item.pixmap().width() == 20 and item.pixmap().height() == 20
    assert item.pos().x() == 10 and item.pos().y() == 60   # scene y is flipped
    assert item.scale() == 1.0


def test_mip_overlay_uncropped_level_is_anchored_to_the_top_edge(app):
    from vlsi_viewer.ui_layout_cells import MipOverlayItem

    # Extent height 7 is padded to 8 at the 2x pooled level (4 rows * 2).
    ids = np.zeros((8, 7), dtype=np.uint8)
    cov = np.zeros((8, 7), dtype=np.uint8)
    packed0 = pack_coverage(ids, cov)
    packed1 = pack_coverage(ids[::2, ::2], cov[::2, ::2])
    item = MipOverlayItem((0, 0, 7, 7), target_px=1.0)
    item.set_highlight_data([(1.0, packed0), (2.0, packed1)],
                            [0, 0xFFFF0000])
    item.update_level(0.5)
    assert item.level_pixel == 2.0
    assert item.pixmap().height() * 2.0 > 7.0
    assert item.pos().x() == 0.0
    assert item.pos().y() == pytest.approx(7.0 - 4 * 2.0)


def test_mip_overlay_offscreen_large_level_hides_instead_of_converting(app, monkeypatch):
    from vlsi_viewer import ui_layout_cells
    from vlsi_viewer.ui_layout_cells import MipOverlayItem

    monkeypatch.setattr(ui_layout_cells, "OVERLAY_MAX_FULL_PIXELS", 100)

    def fail(*_args, **_kwargs):
        raise AssertionError("full-resolution conversion was attempted")

    monkeypatch.setattr(ui_layout_cells, "_image_from_argb", fail)
    ids = np.zeros((100, 100), dtype=np.uint8)
    ids[20:40, 10:30] = 1
    cov = np.where(ids > 0, 255, 0).astype(np.uint8)
    item = MipOverlayItem((0, 0, 100, 100))
    item.set_highlight_data([(1.0, pack_coverage(ids, cov))],
                            [0, 0xFFFF0000])
    item.update_level(1.0, view_rect=None)
    assert not item.isVisible()
    item.update_level(1.0, view_rect=(200, 200, 300, 300))
    assert not item.isVisible()
    assert item._pixmaps == {}


def test_base_layout_pixmap_uses_top_edge_anchor_for_padded_raster(app, tmp_path):
    import json
    from vlsi_viewer.physical import build_physical
    from vlsi_viewer.ui_layout import LayoutView

    cells = tmp_path / "cells_pad.json"
    cells.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    top = tmp_path / "top_pad.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [(0, 0), (20.3, 20.3)],
        "instances": {"a": {"cell_name": "C1", "location_x": 0,
                            "location_y": 0}},
    }))
    data = build_physical([str(top)], str(cells), grid_size=4.0)
    view = LayoutView(data)
    view._detail_timer.stop()
    view.refresh()
    pixmap = view._pix_item.pixmap()
    pixel = data._layout_pixel
    assert pixmap.height() * pixel > 20.3
    assert view._pix_item.pos().x() == 0.0
    assert view._pix_item.pos().y() == pytest.approx(20.3 - pixmap.height() * pixel)


def test_cell_detail_mid_tier_insets_cells_without_outline_pen(app, tmp_path):
    import json
    from PyQt5.QtCore import QRectF
    from PyQt5.QtGui import QImage, QPainter
    from PyQt5.QtWidgets import QGraphicsScene
    from vlsi_viewer.instances import BoxIndex
    from vlsi_viewer.physical import build_physical
    from vlsi_viewer.ui_layout_cells import CellDetailItem

    cells = tmp_path / "mid_cells.json"
    cells.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    top = tmp_path / "mid_top.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [(0, 0), (20, 20)],
        "instances": {
            "a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
            "b": {"cell_name": "C1", "location_x": 2, "location_y": 0},
        },
    }))
    data = build_physical([str(top)], str(cells), grid_size=4.0)
    index = BoxIndex(data._geom, data.extent, data.grid_size)
    item = CellDetailItem(data, index, max_cells=10)
    item.show()
    scene = QGraphicsScene()
    scene.setSceneRect(QRectF(0, 0, 20, 20))
    scene.addItem(item)
    # scale 5 px/um -> 2 um cells are 10 px: mid tier.
    image = QImage(100, 100, QImage.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    scene.render(painter, QRectF(0, 0, 100, 100), QRectF(0, 0, 20, 20))
    painter.end()
    # Adjacent cells share the boundary at scene x=2 -> image x=10; the inset
    # gap leaves that pixel transparent while both cell interiors are filled.
    assert image.pixelColor(5, 95).alpha() == 255
    assert image.pixelColor(15, 95).alpha() == 255
    assert image.pixelColor(10, 95).alpha() == 0


def test_cell_detail_integer_layer_selection_uses_sorted_lookup(app, tmp_path,
                                                                 monkeypatch):
    from vlsi_viewer import ui_layout_cells
    from vlsi_viewer.instances import BoxIndex
    from vlsi_viewer.ui_layout_cells import CellDetailItem

    data = _tiny_physical(tmp_path)
    index = BoxIndex(data._geom, data.extent, data.grid_size)
    item = CellDetailItem(data, index)

    def fail(*_args, **_kwargs):
        raise AssertionError("np.isin was used for an integer layer selection")

    monkeypatch.setattr(ui_layout_cells.np, "isin", fail)
    item.set_highlights([(np.array([1], dtype=np.int32), 0xFFFF0000)])
    colors = item._layer_colors(np.array([0, 1], dtype=np.int32))
    assert colors.tolist() == [0, 0xFFFF0000]


def test_cell_detail_paints_only_cells_in_the_rendered_rect(app, tmp_path):
    from PyQt5.QtCore import QRectF
    from PyQt5.QtGui import QImage, QPainter
    from PyQt5.QtWidgets import QGraphicsScene
    from vlsi_viewer.instances import BoxIndex, class_masks
    from vlsi_viewer.ui_layout_cells import CellDetailItem

    data = _tiny_physical(tmp_path)
    index = BoxIndex(data._geom, data.extent, data.grid_size)
    item = CellDetailItem(data, index, max_cells=10)
    item.show()
    scene = QGraphicsScene()
    scene.setSceneRect(QRectF(0, 0, 20, 20))
    scene.addItem(item)

    image = QImage(200, 200, QImage.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    scene.render(painter, QRectF(0, 0, 200, 200), QRectF(0, 0, 20, 20))
    painter.end()
    assert item.last_drawn == 2

    # At detail zoom a highlighted cell is drawn with its true box geometry,
    # as a flat fill with no white/contrast border.
    item.set_highlights([(0, 1, 0xFFFF0000)])
    image.fill(0)
    painter = QPainter(image)
    scene.render(painter, QRectF(0, 0, 200, 200), QRectF(0, 0, 20, 20))
    painter.end()
    names = [image.pixelColor(x, y).name()
             for y in range(image.height()) for x in range(image.width())]
    assert "#ff0000" in names
    assert "#ffffff" not in names and "#f2f2f2" not in names
    # A highlighted cell still gets its neutral instance outline.
    item.set_visible_mask(np.array([True, False]))
    image.fill(0)
    painter = QPainter(image)
    scene.render(painter, QRectF(0, 0, 200, 200), QRectF(0, 0, 20, 20))
    painter.end()
    edge_names = {image.pixelColor(x, y).name()
                  for y in range(image.height()) for x in range(image.width())
                  if image.pixelColor(x, y).alpha()}
    assert edge_names - {"#ff0000"}           # boundary pixels present
    assert "#ffffff" not in edge_names
    item.set_visible_mask(None)
    item.set_highlights([])

    # A source rect around only cell a (top-left in scene coords: y 18..20) draws one.
    image.fill(0)
    painter = QPainter(image)
    scene.render(painter, QRectF(0, 0, 30, 30), QRectF(0, 18, 3, 2))
    painter.end()
    assert item.last_drawn == 1

    # Hiding the standard class removes it from the paint set.
    item.set_visible_mask(~class_masks(data)["standard"])
    image.fill(0)
    painter = QPainter(image)
    scene.render(painter, QRectF(0, 0, 200, 200), QRectF(0, 0, 20, 20))
    painter.end()
    assert item.last_drawn == 0

    # Over budget: paint leaves the raster in place rather than drawing partially.
    item.set_visible_mask(None)
    item._max_cells = 1
    image.fill(0)
    painter = QPainter(image)
    scene.render(painter, QRectF(0, 0, 200, 200), QRectF(0, 0, 20, 20))
    painter.end()
    assert item.last_drawn == 0


def _large_sparse_physical(tmp_path):
    import json
    from vlsi_viewer.physical import build_physical
    cells = tmp_path / "cells_big.json"
    cells.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    top = tmp_path / "top_big.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [(0, 0), (2000, 2000)],
        "instances": {"a": {"cell_name": "C1", "location_x": 1000,
                            "location_y": 1000}},
    }))
    return build_physical([str(top)], str(cells), grid_size=40.0)


def test_a_single_highlight_is_visible_at_fit_scale(app, tmp_path):
    import time
    from PyQt5.QtGui import QColor
    from vlsi_viewer.ui_layout import LayoutView

    data = _large_sparse_physical(tmp_path)
    view = LayoutView(data)
    view._view.resize(400, 400)
    view._fit()
    view._detail_timer.stop()
    view._finish_navigation()
    assert not view._detail_shown()             # overview stays on the raster
    view.set_highlights([("TOP/a", QColor("#ff0000"))])

    def visible_mark():
        item = view._overlay_item
        if not item.isVisible():
            return False
        img = item.pixmap().toImage()
        for y in range(img.height()):
            for x in range(img.width()):
                c = img.pixelColor(x, y)
                if c.alpha() and c.name() == "#ff0000":
                    return True
        return False

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not visible_mark():
        app.processEvents()
        time.sleep(0.005)
    assert visible_mark()
    # The mark is a flat red overlay; no rim/halo colour is present.
    mark_img = view._overlay_item.pixmap().toImage()
    colours = {mark_img.pixelColor(x, y).name()
               for y in range(mark_img.height())
               for x in range(mark_img.width())
               if mark_img.pixelColor(x, y).alpha()}
    assert colours == {"#ff0000"}
    # The mark is an overlay; the cached base silhouette is untouched.
    assert view._shadow_pixmap().toImage().pixelColor(250, 250).name() != "#ff0000"


def _wait_until(app, predicate, timeout=3.0):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    app.processEvents()
    return bool(predicate())


def test_cached_highlight_after_heat_map_change_installs_without_worker(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.ui_layout import LayoutView

    data = _large_sparse_physical(tmp_path)
    view = LayoutView(data)
    view._view.resize(400, 400)
    view._fit()
    view._detail_timer.stop()
    view._finish_navigation()
    red = [("TOP/a", QColor("#ff0000"))]
    view.set_highlights(red)
    assert _wait_until(app, lambda: view._overlay_item.isVisible())
    view.set_highlights([])
    assert _wait_until(app, lambda: not view._overlay_item.isVisible())
    assert len(view._overlay_cache) >= 1

    calls = []
    original = view._overlay_worker.request

    def request(*args, **kwargs):
        calls.append(args[-1] if args else kwargs.get("token"))
        return original(*args, **kwargs)

    view._overlay_worker.request = request
    view.set_kind("density")
    view.set_highlights(red)
    calls.clear()
    view.set_kind("layout")
    view._finish_navigation()
    assert view._overlay_item.isVisible()
    assert calls == []


def test_clearing_a_highlight_on_a_heat_map_does_not_show_a_stale_overlay(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.ui_layout import LayoutView

    data = _large_sparse_physical(tmp_path)
    view = LayoutView(data)
    view._view.resize(400, 400)
    view._fit()
    view._detail_timer.stop()
    view._finish_navigation()
    assert not view._detail_shown()
    view.set_highlights([("TOP/a", QColor("#ff0000"))])
    assert _wait_until(app, lambda: view._overlay_item.isVisible())

    view.set_kind("density")
    view.set_highlights([])
    view.set_kind("layout")
    view._finish_navigation()
    assert not view._overlay_item.isVisible()
    assert not view._overlay_levels_present


def test_replacing_a_highlight_on_a_heat_map_renders_the_new_colour(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.ui_layout import LayoutView

    data = _large_sparse_physical(tmp_path)
    view = LayoutView(data)
    view._view.resize(400, 400)
    view._fit()
    view._detail_timer.stop()
    view._finish_navigation()
    assert not view._detail_shown()
    view.set_highlights([("TOP/a", QColor("#ff0000"))])
    assert _wait_until(app, lambda: view._overlay_item.isVisible())

    view.set_kind("density")
    view.set_highlights([("TOP/a", QColor("#0000ff"))])
    view.set_kind("layout")
    view._finish_navigation()
    assert _wait_until(
        app, lambda: view._overlay_item.isVisible()
        and any(int(c) & 0x00FFFFFF == 0x0000FF
                for c in view._overlay_item._palette))
    assert not any(int(c) & 0x00FFFFFF == 0xFF0000
                   for c in view._overlay_item._palette)


def test_sparse_highlight_routes_to_markers_and_reuses_cache(app, tmp_path,
                                                             monkeypatch):
    from PyQt5.QtGui import QColor
    from vlsi_viewer import layout_map
    from vlsi_viewer.ui_layout import LayoutView

    monkeypatch.setattr(layout_map, "SPARSE_MIN_GRID_PIXELS", 1000)
    monkeypatch.setattr(layout_map, "SPARSE_MAX_BOXES", 100)
    data = _large_sparse_physical(tmp_path)
    view = LayoutView(data)
    view._view.resize(400, 400)
    view._fit()
    view._detail_timer.stop()
    view._finish_navigation()
    red = [("TOP/a", QColor("#ff0000"))]
    view.set_highlights(red)
    assert _wait_until(app, lambda: view._marker_overlay_item.isVisible())
    assert not view._overlay_item.isVisible()
    groups = view._marker_overlay_item.groups
    assert len(groups) == 1
    boxes, argb = groups[0]
    assert int(argb) == 0xFFFF0000
    assert boxes[:, 0].tolist() == [1000.0]
    assert boxes[:, 1].tolist() == [1000.0]

    view.set_highlights([])
    assert _wait_until(app, lambda: not view._marker_overlay_item.isVisible())

    calls = []
    original = view._overlay_worker.request

    def request(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    view._overlay_worker.request = request
    view.set_highlights(red)
    assert calls == []
    assert view._marker_overlay_item.isVisible()
    payload = next(iter(view._overlay_cache.values()))
    assert payload[0] == "markers"


def test_sparse_selection_routes_to_markers(app, tmp_path, monkeypatch):
    from vlsi_viewer import layout_map
    from vlsi_viewer.ui_layout import LayoutView

    monkeypatch.setattr(layout_map, "SPARSE_MIN_GRID_PIXELS", 1000)
    monkeypatch.setattr(layout_map, "SPARSE_MAX_BOXES", 100)
    data = _large_sparse_physical(tmp_path)
    view = LayoutView(data)
    view._view.resize(400, 400)
    view._fit()
    view._detail_timer.stop()
    view._finish_navigation()
    view.set_selection_mode("instances")
    view.select_instance_indices([0], "replace")
    assert _wait_until(
        app, lambda: view._selection_marker_overlay_item.isVisible())
    assert not view._selection_overlay_item.isVisible()
    assert view._selection_marker_overlay_item.groups


def test_reenabling_same_highlight_reuses_cached_overlay(app, tmp_path):
    import time
    from PyQt5.QtGui import QColor
    from vlsi_viewer.ui_layout import LayoutView

    data = _large_sparse_physical(tmp_path)
    view = LayoutView(data)
    view._view.resize(400, 400)
    view._fit()
    view._detail_timer.stop()
    view._finish_navigation()
    calls = []
    original = view._overlay_worker.request

    def request(*args, **kwargs):
        calls.append(args[-1] if args else kwargs.get("token"))
        return original(*args, **kwargs)

    view._overlay_worker.request = request
    red = [("TOP/a", QColor("#ff0000"))]
    view.set_highlights(red)

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not view._overlay_item.isVisible():
        app.processEvents()
        time.sleep(0.005)
    assert view._overlay_item.isVisible()
    view.set_highlights([])
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and view._overlay_item.isVisible():
        app.processEvents()
        time.sleep(0.005)
    assert not view._overlay_item.isVisible()

    calls.clear()
    view.set_highlights(red)
    assert calls == []                         # cache hit, no worker render
    assert view._overlay_item.isVisible()
    assert len(view._overlay_cache) >= 1
