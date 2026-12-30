"""Headless (offscreen) smoke tests for the Qt frontend."""
import math
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt5 import QtCore
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

from vlsi_viewer import schema, theme
from vlsi_viewer.model import match_paths, view_for_diff, view_for_single
from vlsi_viewer.ui_main import MainWindow
from vlsi_viewer.ui_search import SearchDialog
from vlsi_viewer.ui_tree import BAR_COLOR_ROLE, BAR_ROLE, HierarchyTree


def _tiny_physical(tmp_path, pins=None, **kwargs):
    import json
    from vlsi_viewer.physical import build_physical
    cell = tmp_path / "cell.json"
    cell.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    top = tmp_path / "top.json"
    top.write_text(json.dumps({
        "top_name": "TOP",
        "boundary": [(0, 0), (20, 20)],
        "instances": {"c": {"cell_name": "C1", "location_x": 0, "location_y": 0,
                            "leakage_power": 1.0, "dynamic_power": 2.0}},
    }))
    return build_physical([str(top)], str(cell), grid_size=4.0, pins=pins, **kwargs)


def _tiny_physical_macro(tmp_path):
    import json
    from vlsi_viewer.physical import build_physical
    cell = tmp_path / "cell_macro.json"
    cell.write_text(json.dumps({
        "C1": {"area": 4, "size_x": 2, "size_y": 2},
        "M1": {"area": 16, "size_x": 4, "size_y": 4, "is_macro": True},
    }))
    top = tmp_path / "top_macro.json"
    top.write_text(json.dumps({
        "top_name": "TOP",
        "boundary": [(0, 0), (20, 20)],
        "instances": {
            "c": {"cell_name": "C1", "location_x": 0, "location_y": 0,
                  "leakage_power": 1.0, "dynamic_power": 2.0},
            "m": {"cell_name": "M1", "location_x": 10, "location_y": 10},
        },
    }))
    return build_physical([str(top)], str(cell), grid_size=4.0)


def _tiny_physical_offset(tmp_path):
    import json
    from vlsi_viewer.physical import build_physical
    cell = tmp_path / "cell_offset.json"
    cell.write_text(json.dumps({
        "C1": {"area": 4, "size_x": 2, "size_y": 2},
        "M1": {"area": 16, "size_x": 4, "size_y": 4, "is_macro": True},
    }))
    top = tmp_path / "top_offset.json"
    top.write_text(json.dumps({
        "top_name": "TOP",
        "boundary": [(100, 100), (120, 120)],
        "instances": {
            "c": {"cell_name": "C1", "location_x": 100, "location_y": 100,
                  "leakage_power": 1.0, "dynamic_power": 2.0},
            "m": {"cell_name": "M1", "location_x": 110, "location_y": 110},
        },
    }))
    return build_physical([str(top)], str(cell), grid_size=2.0)


def _tiny_physical_nested(tmp_path):
    """TOP/u/a, TOP/u/b under a sub-block, plus TOP/s directly under the top."""
    import json
    from vlsi_viewer.physical import build_physical
    cell = tmp_path / "cell_nested.json"
    cell.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    unit = tmp_path / "unit.json"
    unit.write_text(json.dumps({
        "top_name": "UNIT",
        "boundary": [(0, 0), (10, 10)],
        "instances": {
            "a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
            "b": {"cell_name": "C1", "location_x": 2, "location_y": 0},
        },
    }))
    top = tmp_path / "top_nested.json"
    top.write_text(json.dumps({
        "top_name": "TOP",
        "boundary": [(0, 0), (20, 20)],
        "instances": {
            "u": {"cell_name": "UNIT", "location_x": 0, "location_y": 0},
            "s": {"cell_name": "C1", "location_x": 10, "location_y": 0},
        },
    }))
    return build_physical([str(top), str(unit)], str(cell), grid_size=4.0)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_tree_constructs(app, design):
    view = view_for_single(design)
    tree = HierarchyTree()
    tree.set_view(view)

    assert tree.columnCount() == 12  # Hierarchy + 11 common metrics
    assert tree.topLevelItemCount() == 1

    top = tree.topLevelItem(0)
    assert top.data(0, Qt.UserRole) == "TOP"
    assert top.childCount() == 2   # root expanded one level

    kids = {top.child(i).data(0, Qt.UserRole): top.child(i) for i in range(top.childCount())}
    assert set(kids) == {"TOP/MACROA", "TOP/UNIT2"}
    # children are collapsed, showing only a placeholder (expand arrow)
    assert kids["TOP/MACROA"].childCount() == 1
    assert kids["TOP/MACROA"].child(0).data(0, Qt.UserRole) is None
    assert kids["TOP/UNIT2"].childCount() == 0


def test_include_macros_adds_columns(app, design):
    view = view_for_single(design, include_macros=True)
    tree = HierarchyTree()
    tree.set_view(view)
    assert tree.columnCount() == 14  # Hierarchy + 11 common + 2 macro


def test_threshold_filters_children(app, design):
    view = view_for_single(design)
    tree = HierarchyTree()
    tree.set_threshold(100)
    tree.set_view(view)
    assert tree.topLevelItemCount() == 1       # root always shown
    assert tree.topLevelItem(0).childCount() == 0  # all children < 100 hidden


def test_expand_to(app, design):
    tree = HierarchyTree()
    tree.set_view(view_for_single(design))
    tree.expand_to("TOP/MACROA/UNIT1")
    assert tree.currentItem().data(0, Qt.UserRole) == "TOP/MACROA/UNIT1"


def test_match_paths(design):
    view = view_for_single(design)
    assert match_paths(view.paths, "TOP/MACROA/UNIT1", "exact") == ["TOP/MACROA/UNIT1"]
    assert match_paths(view.paths, "*unit1*", "wildcard") == ["TOP/MACROA/UNIT1"]
    assert match_paths(view.paths, "MACROA/UNIT", "regex") == ["TOP/MACROA/UNIT1"]
    assert match_paths(view.paths, "*", "wildcard") == sorted(view.paths)


def test_search_dialog(app, design):
    view = view_for_single(design)
    dlg = SearchDialog(view, None, "*unit1*", "wildcard")
    table = dlg.tables["v1"]
    assert table.rowCount() == 1
    assert table.item(0, 0).text() == "TOP/MACROA/UNIT1"


def test_search_dialog_compare(app, design):
    v1 = view_for_single(design)
    v2 = view_for_single(design, include_macros=True)
    dlg = SearchDialog(v1, v2, "*unit1*", "wildcard")
    assert dlg.tables["v1"].rowCount() == 1
    assert dlg.tables["v2"].rowCount() == 1
    # v2 table has macro columns (11 common + 2 macro)
    assert dlg.tables["v2"].columnCount() == 1 + 13
    assert dlg.tables["v1"].columnCount() == 1 + 11


def _sortable_view():
    """A view whose column sorts differently by value than by text.

    30,000 / 1,000 / 200 formatted with thousands separators read "1,000" < "200" < "30,000" as
    text, which is the mistake the search table has to avoid; the fourth path has no value at all.
    """
    import pandas as pd

    from vlsi_viewer.model import Column, TreeView

    paths = ["TOP/a", "TOP/b", "TOP/c", "TOP/d"]
    values = pd.Series([30_000.0, 1_000.0, 200.0, float("nan")], index=paths)
    return TreeView(roots=["TOP"], children={}, counts=pd.Series(1.0, index=paths),
                    columns=[Column("Area", values, lambda v: "—" if v != v else f"{v:,.2f}")],
                    paths=paths)


def test_the_search_table_sorts_by_value_not_by_text(app):
    """Clicking a header must order by the number, and open in path order like it always did.

    The value is formatted by the time it reaches the cell, so the raw one travels in
    ``Qt.UserRole`` for the comparison - and a missing value sorts first, which is the rule the
    hierarchy tree already applies to the same case.
    """
    dlg = SearchDialog(_sortable_view(), None, "TOP/*", "wildcard")
    table = dlg.tables["v1"]
    assert table.isSortingEnabled()
    assert [table.item(r, 0).text() for r in range(4)] == ["TOP/a", "TOP/b", "TOP/c", "TOP/d"]

    table.sortItems(1, Qt.AscendingOrder)
    assert [table.item(r, 0).text() for r in range(4)] == ["TOP/d", "TOP/c", "TOP/b", "TOP/a"]
    table.sortItems(1, Qt.DescendingOrder)
    assert [table.item(r, 0).text() for r in range(4)] == ["TOP/a", "TOP/b", "TOP/c", "TOP/d"]


def test_a_sorted_row_jumps_to_the_path_it_shows(app):
    """The regression: the jump used to be `matches[row]`, which is only the row while unsorted.

    Sorting the smallest first puts a different hierarchy on row 0, and a double-click there has
    to follow what is on screen.
    """
    dlg = SearchDialog(_sortable_view(), None, "TOP/*", "wildcard")
    jumps = []
    dlg.selected.connect(lambda path, version: jumps.append(path))
    table = dlg.tables["v1"]
    table.sortItems(1, Qt.AscendingOrder)

    table.cellDoubleClicked.emit(0, 1)
    table.cellDoubleClicked.emit(3, 1)
    assert jumps == ["TOP/d", "TOP/a"]          # the rows as shown, not matches[0] and matches[3]


def test_jump_to_switches_compare_tab(app, design):
    w = MainWindow(design, design, threshold=0)
    assert w._compare.currentIndex() == 0  # V1 tab
    w._jump_to("TOP/MACROA/UNIT1", "v2")
    assert w._compare.currentIndex() == 1  # switched to V2
    assert w._compare.v2.currentItem().data(0, Qt.UserRole) == "TOP/MACROA/UNIT1"


def test_gradient_range_sync_between_tabs(app, design):
    from vlsi_viewer import schema
    try:
        w = MainWindow(design, design, threshold=0)
        schema.set_gradient_range("ulvt_ratio", 0.0, 1.0)
        w._compare.v1.gradient_range_changed.emit()  # simulate edit on V1
        # V2 tab's ULVT bar now reflects the widened range (raw value 7/11.5)
        top_v2 = w._compare.v2.topLevelItem(0)
        assert top_v2.data(3, BAR_ROLE) == pytest.approx(7 / 11.5)
    finally:
        schema.set_gradient_range("ulvt_ratio", 0.0, 0.35)


def test_layout_view_builds(app, tmp_path):
    from vlsi_viewer.genericView import GenericGraphicsView
    from vlsi_viewer.ui_layout import LayoutView
    pd_ = _tiny_physical(tmp_path)
    view = LayoutView(pd_)
    assert isinstance(view._view, GenericGraphicsView)
    assert view._kind == "layout"
    assert len(view._view.scene().items()) >= 2  # pixmap + boundary outline
    assert len(view._boundary_items) == 1
    assert view._pix_item.pixmap() is not None and not view._pix_item.pixmap().isNull()


def test_map_selector_puts_density_above_power_and_pins_with_density(app, tmp_path):
    """Layout first, then density maps, then power; pin density joins the density maps."""
    from vlsi_viewer.ui_layout import HEAT_TYPES, LayoutView

    keys = ["density", "ulvt", "leakage", "dynamic", "bi_dynamic"]
    assert [key for key, _label in HEAT_TYPES] == keys
    plain = LayoutView(_tiny_physical(tmp_path))
    assert [key for key, _label in plain._kinds] == ["layout"] + keys
    assert plain.type_combo.count() == len(keys) + 1
    assert plain.type_combo.itemText(0) == "Layout"
    assert plain.type_combo.itemText(5) == "B/I dynamic power"

    pinned = LayoutView(_tiny_physical(tmp_path, pins={"C1": [(1.0, 1.0)]}))
    assert [key for key, _label in pinned._kinds] == [
        "layout", "density", "ulvt", "pins", "leakage", "dynamic", "bi_dynamic"]
    assert pinned.type_combo.itemText(3) == "Pin density"
    # The count map must not put the source on the fixed [0, 1] ramp metal's metric uses:
    # that flag is what `physical.kinds()` would have flipped, for every map at once.
    assert pinned._fixed_ratio is False
    pinned.set_kind("pins")
    assert pinned._fixed_ratio is False
    assert pinned._kind == "pins"
    # selecting it renders: a count map autoscales to its own maximum
    assert not pinned._pix_item.pixmap().isNull()
    assert pinned._hi >= 1.0
    # The B/I map renders too, and is not fixed-ratio.
    pinned.set_kind("bi_dynamic")
    assert pinned._kind == "bi_dynamic"
    assert pinned._fixed_ratio is False
    assert not pinned._pix_item.pixmap().isNull()


def test_layout_is_default_and_first_in_the_selector(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    assert view._kind == "layout"
    assert view.type_combo.currentIndex() == 0
    assert view.type_combo.itemText(0) == "Layout"


def test_layout_hides_the_legend_and_range_controls(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    view.resize(900, 500)
    view.show()
    app.processEvents()
    try:
        for widget in (view._legend, view.min_label, view.min_spin,
                       view.max_label, view.max_spin):
            assert not widget.isVisible()

        view.set_kind("density")
        app.processEvents()
        for widget in (view._legend, view.min_label, view.min_spin,
                       view.max_label, view.max_spin):
            assert widget.isVisible()

        view.set_kind("layout")
        app.processEvents()
        assert not view._legend.isVisible()
    finally:
        view.close()


def test_layout_shadow_pixels_and_mirroring(app, tmp_path):
    from vlsi_viewer.layout_map import shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical(tmp_path)                # one 2x2 cell at (0,0)
    _pixel, width, height = shadow_grid(pd_.extent, pd_.grid_size)
    view = LayoutView(pd_)
    image = view._pix_item.pixmap().toImage()
    assert (image.width(), image.height()) == (width, height)
    # The 2x2 cell sits at physical (0,0)-(2,2); the image is mirrored for display.
    assert image.pixelColor(2, height - 3).alpha() == 255
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(width - 1, height - 1).alpha() == 0


def test_layout_macro_path_is_one_vector_item(app, tmp_path):
    from PyQt5.QtCore import QPointF
    from PyQt5.QtWidgets import QGraphicsPathItem
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical_macro(tmp_path))
    item = view._macro_item
    assert isinstance(item, QGraphicsPathItem)
    assert item.zValue() == 5
    assert item.acceptedMouseButtons() == Qt.NoButton
    assert item.brush().color().name() == "#66cdaa"
    assert item.pen().color().name() == "#c8f7e8"
    assert item.isVisible()
    # macro (10,10)-(14,14) physical -> scene (10,6)-(14,10)
    assert item.path().contains(QPointF(12, 8))
    assert not item.path().contains(QPointF(1, 19))   # the std cell is not a macro

    view.set_kind("density")
    assert not item.isVisible()
    view.set_kind("layout")
    assert item.isVisible()


def test_layout_pixmap_and_macros_follow_a_nonzero_origin(app, tmp_path):
    from PyQt5.QtCore import QPointF, QRectF
    from vlsi_viewer.layout_map import shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical_offset(tmp_path)
    _pixel, width, height = shadow_grid(pd_.extent, pd_.grid_size)
    view = LayoutView(pd_)
    # physical units per pixel here, so an offset-based placement would land at (50, 50)
    assert view._pix_item.sceneBoundingRect() == QRectF(100, 100, 20, 20)
    assert view._view.boundingRect == QRectF(100, 100, 20, 20)
    # macro (110,110)-(114,114) physical -> scene (110,106)-(114,110)
    assert view._macro_item.path().contains(QPointF(112, 108))
    image = view._pix_item.pixmap().toImage()
    assert (image.width(), image.height()) == (width, height)
    assert image.pixelColor(0, height - 1).alpha() == 255

    # The heat maps share the placement rule; they must stay on the die too.
    view.set_kind("density")
    assert view._pix_item.sceneBoundingRect() == QRectF(100, 100, 20, 20)


def test_layout_pixmap_uses_bounding_rect_hit_testing(app, tmp_path):
    from PyQt5.QtWidgets import QGraphicsPixmapItem
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    assert view._pix_item.shapeMode() == QGraphicsPixmapItem.BoundingRectShape


def test_view_mouse_events_do_not_dispatch_to_scene_items(app):
    from PyQt5.QtCore import QEvent, QRectF
    from PyQt5.QtWidgets import QGraphicsRectItem
    from vlsi_viewer.genericView import GenericGraphicsView

    view = GenericGraphicsView()
    view.updateBoundingRect(QRectF(0, 0, 100, 100))
    view.fit()
    hits = []

    class Item(QGraphicsRectItem):
        def mousePressEvent(self, ev):
            hits.append("press")
            super().mousePressEvent(ev)

        def mouseMoveEvent(self, ev):
            hits.append("move")
            super().mouseMoveEvent(ev)

    item = Item(0, 0, 100, 100)
    item.setFlag(QGraphicsRectItem.ItemIsSelectable, True)
    view.scene().addItem(item)

    view.mousePressEvent(_mouse(QEvent.MouseButtonPress, 10, 10,
                                Qt.LeftButton, Qt.LeftButton))
    view.mouseMoveEvent(_mouse(QEvent.MouseMove, 50, 50,
                               Qt.NoButton, Qt.LeftButton))
    view.mouseReleaseEvent(_mouse(QEvent.MouseButtonRelease, 50, 50,
                                  Qt.LeftButton, Qt.NoButton))
    assert hits == []
    assert not item.isSelected()


def test_layout_scene_has_no_per_cell_items(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView

    one = LayoutView(_tiny_physical(tmp_path))
    two = _tiny_layout(tmp_path)                  # two cells, same die
    assert len(one._view.scene().items()) == len(two._view.scene().items())


def test_layout_shadow_pixmap_is_cached(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    assert view._shadow_pixmap() is view._shadow_pixmap()
    view.refresh()
    assert view._shadow_pixmap() is view._shadow_pixmap()


def test_layout_highlight_recolors_cells_and_clears(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.layout_map import SHADOW_RGB, shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical(tmp_path)
    _pixel, width, height = shadow_grid(pd_.extent, pd_.grid_size)
    view = LayoutView(pd_)
    view._detail_timer.stop()
    base = view._shadow_pixmap()

    view.set_highlights([("TOP/c", QColor("#ff0000"))])
    assert _wait_until(app, lambda: _overlay_has_colour(view, "#ff0000"))
    # The base silhouette stays untouched; highlights are a separate overlay.
    assert view._shadow_pixmap() is base
    image = view._pix_item.pixmap().toImage()
    assert image.pixelColor(2, height - 3).name() == QColor(*SHADOW_RGB).name()

    view.set_highlights([])
    assert _wait_until(app, lambda: not view._overlay_item.isVisible())


def test_layout_highlight_macro_overlay_and_map_visibility(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical_macro(tmp_path))
    baseline = view._macro_item
    view.set_highlights([("TOP/m", QColor("#0000ff"))])
    assert len(view._highlight_macro_items) == 1
    item = view._highlight_macro_items[0]
    assert item.brush().color().name() == "#0000ff"
    assert 5 < item.zValue() < 10
    assert item.acceptedMouseButtons() == Qt.NoButton
    assert item.isVisible()
    assert baseline.brush().color().name() == "#66cdaa" and baseline.zValue() == 5

    view.set_kind("density")
    assert not item.isVisible()
    view.set_kind("layout")
    assert item.isVisible()

    view.set_highlights([])
    assert view._highlight_macro_items == []


def test_layout_highlight_root_recolors_cells_and_macros(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.layout_map import shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical_macro(tmp_path)
    _pixel, _width, height = shadow_grid(pd_.extent, pd_.grid_size)
    view = LayoutView(pd_)
    view._detail_timer.stop()
    view.set_highlights([("TOP", QColor("#ff0000"))])

    assert _wait_until(app, lambda: _overlay_has_colour(view, "#ff0000"))
    assert len(view._highlight_macro_items) == 1
    assert view._highlight_macro_items[0].brush().color().name() == "#ff0000"


def test_layout_highlight_nested_uses_the_deeper_color(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.layout_map import shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical_nested(tmp_path)
    pixel, _width, height = shadow_grid(pd_.extent, pd_.grid_size)
    view = LayoutView(pd_)
    view._detail_timer.stop()
    # Insertion order says TOP last; depth order must still let TOP/u win inside it.
    view.set_highlights([("TOP/u", QColor("blue")), ("TOP", QColor("red"))])

    assert _wait_until(app, lambda: _overlay_has_colour(view, "#0000ff")
                       and _overlay_has_colour(view, "#ff0000"))


def test_layout_highlight_short_circuits_an_equal_config(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    view._detail_timer.stop()
    token = view._shadow_token
    view.set_highlights([("TOP/c", QColor("red"))])
    changed = view._shadow_token
    assert changed != token
    view.set_highlights([("TOP/c", QColor("red"))])
    assert view._shadow_token == changed


def test_layout_highlight_unknown_paths_are_noops(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.layout_map import SHADOW_RGB, shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical(tmp_path)
    _pixel, _width, height = shadow_grid(pd_.extent, pd_.grid_size)
    view = LayoutView(pd_)
    view._detail_timer.stop()
    view.set_highlights([("no/such/path", QColor("red")), ("", QColor("blue"))])

    assert _wait_until(app, lambda: not view._overlay_pending)
    assert not view._overlay_item.isVisible()
    image = view._pix_item.pixmap().toImage()
    assert image.pixelColor(2, height - 3).name() == QColor(*SHADOW_RGB).name()
    assert view._highlight_macro_items == []


def test_layout_highlight_adds_no_per_cell_items(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical_macro(tmp_path))
    before = len(view._view.scene().items())
    view.set_highlights([("TOP", QColor("red"))])
    assert len(view._view.scene().items()) == before + 1  # one macro overlay only


def test_layout_fit_rect_is_the_die(app, tmp_path):
    from PyQt5.QtCore import QRectF
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    assert view._view.boundingRect == QRectF(0, 0, 20, 20)
    view.refresh()
    view._fit()
    assert view._view.boundingRect == QRectF(0, 0, 20, 20)


def test_tree_click_without_physical_does_not_raise(app, design):
    """In default (non-physical) mode, clicking a tree node is a no-op."""
    w = MainWindow(design)
    assert w._layout is None
    w._on_node_clicked("TOP/MACROA/UNIT1")   # must not raise AttributeError


def _pump_events(app, ms=400):
    from PyQt5.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


def _wait_until(app, predicate, timeout=3.0):
    """Pump the event loop until ``predicate()`` is true (background workers deliver)."""
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    app.processEvents()
    return bool(predicate())


def _overlay_has_colour(view, name):
    """True when the visible highlight overlay contains a pixel of ``name``."""
    item = view._overlay_item
    if not item.isVisible():
        return False
    img = item.pixmap().toImage()
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if c.alpha() and c.name() == name:
                return True
    return False


def _overlay_source_colour(view, x, y, pixel, height):
    """Colour of the full-resolution overlay at physical (x, y), or None."""
    item = view._overlay_item
    if not item._levels:
        return None
    img = item.source_image()
    c = img.pixelColor(int(x / pixel), height - 1 - int(y / pixel))
    return c.name() if c.alpha() else None


def _tiny_layout(tmp_path):
    import json as _json
    from vlsi_viewer.physical import build_physical
    from vlsi_viewer.ui_layout import LayoutView
    cell = tmp_path / "cell.json"
    cell.write_text(_json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    top = tmp_path / "top.json"
    top.write_text(_json.dumps({
        "top_name": "TOP",
        "boundary": [(0, 0), (20, 20)],
        "instances": {
            "a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
            "b": {"cell_name": "C1", "location_x": 2, "location_y": 0},
        },
    }))
    return LayoutView(build_physical([str(top)], str(cell), grid_size=4.0))


def test_layout_contour_toggle(app, tmp_path):
    view = _tiny_layout(tmp_path)
    view.set_kind("density")
    assert view._contour_path is None
    view.toggle_contour("TOP")           # show (async: selected immediately)
    assert view._contour_path == "TOP"
    assert view._contour_items == []     # not computed synchronously
    _pump_events(app)                     # let the background worker deliver
    assert len(view._contour_items) >= 1
    assert view._contour_items[0].zValue() == 20   # above boundary outlines
    view.toggle_contour("TOP")           # click again -> clears immediately
    assert view._contour_path is None
    assert view._contour_items == []


def test_none_backend_disables_density_jobs_and_contour(app, tmp_path):
    from vlsi_viewer.model import density_column
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical(tmp_path, contour_backend="none")
    series = density_column(pd_).series
    assert math.isnan(series.get("TOP"))
    assert series._pending == set() and series._cache == {}

    view = LayoutView(pd_)
    view.set_kind("density")
    msgs = []
    view.status_message.connect(msgs.append)
    view.toggle_contour("TOP")
    assert view._contour_path is None
    assert view._contour_items == []
    assert msgs and "disabled" in msgs[-1]


def test_stale_contour_job_is_skipped_before_compute(app):
    """A queued job that already lost the race must not run the geometry."""
    from vlsi_viewer.model import ContourWorker, _ContourJob

    class FakePhysical:
        def __init__(self):
            self.calls = []

        def contour_for(self, path):
            self.calls.append(path)
            return []

    worker = ContourWorker()
    ready = []
    worker.contour_ready.connect(lambda *args: ready.append(args))
    physical = FakePhysical()

    worker._latest = (2, "B")
    _ContourJob(physical, "A", 1, worker).run()
    assert physical.calls == [] and ready == []

    worker._latest = (1, "A")
    _ContourJob(physical, "A", 1, worker).run()
    assert physical.calls == ["A"] and ready == [("A", 1, [])]


def test_clearing_the_contour_invalidates_pending_work(app, tmp_path):
    view = _tiny_layout(tmp_path)
    view.set_kind("density")
    view.toggle_contour("TOP")
    assert view._contour_worker._latest is not None
    view.toggle_contour("TOP")          # same path -> clear
    assert view._contour_worker._latest is None


def test_contour_stale_token_ignored(app, tmp_path):
    """A stale background result must not overwrite a newer selection."""
    view = _tiny_layout(tmp_path)
    view.set_kind("density")
    loop = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0)]
    view.toggle_contour("TOP")            # token 1
    view.toggle_contour("TOP/a")          # token 2, supersedes
    assert view._contour_path == "TOP/a"
    view._on_contour_ready("TOP", 1, [loop])     # stale -> ignored
    assert view._contour_items == []
    view._on_contour_ready("TOP/a", 2, [loop])   # current -> drawn
    assert len(view._contour_items) == 1


def test_layout_legend_overlay(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView
    pd_ = _tiny_physical(tmp_path)
    view = LayoutView(pd_)
    # legend is a fixed child of the graphics view (not a scene item)
    assert view._legend is not None
    assert view._legend.parent() is view._view
    # the Layout map has no numeric ramp; a heat map brings the legend back
    assert view._legend.isHidden()
    view.set_kind("density")
    assert not view._legend.isHidden()
    # set_range stores the range (drives the 0/25/50/75/100% tick values)
    view._legend.set_range(0.2, 0.8)
    assert view._legend._lo == 0.2
    assert view._legend._hi == 0.8


def test_layout_range_kept_across_map_switch(app, tmp_path):
    """A user-edited Min/Max survives switching map type away and back."""
    from vlsi_viewer.ui_layout import LayoutView
    view = LayoutView(_tiny_physical(tmp_path))
    view.set_kind("density")
    view.min_spin.setValue(0.25)
    view.max_spin.setValue(0.75)
    assert (view._lo, view._hi) == (0.25, 0.75)

    view.set_kind("leakage")                     # unrelated auto-ranging map
    assert view._kind == "leakage"
    view.set_kind("layout")                      # non-numeric map in between
    view.set_kind("density")                     # back to density

    assert view._kind == "density"
    assert (view.min_spin.value(), view.max_spin.value()) == (0.25, 0.75)
    assert (view._lo, view._hi) == (0.25, 0.75)
    assert (view._legend._lo, view._legend._hi) == (0.25, 0.75)


def test_the_range_spin_boxes_are_visible(app, tmp_path):
    """The controls row ends in a stretch, so an `Ignored` width policy leaves 0 px for these.

    Measured: `Preferred` with `setMaximumWidth(96)` lays them out 96 px wide, `Ignored` lays
    them out at nothing - and the suite could not see it, because setting a value works fine at
    zero width. Only a shown window tells the two apart.
    """
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    view.set_kind("density")
    view.resize(900, 500)
    view.show()
    app.processEvents()
    assert view.min_spin.width() > 0
    assert view.max_spin.width() > 0
    view.close()


def test_layout_first_visit_to_map_autotanges(app, tmp_path):
    """A map type never visited before still derives its range from the data."""
    from vlsi_viewer.ui_layout import LayoutView
    pd_ = _tiny_physical(tmp_path)
    view = LayoutView(pd_)
    view.set_kind("leakage")                     # not visited yet

    assert view._kind == "leakage"
    assert view._lo == 0.0
    assert view._hi == pytest.approx(float(pd_.heat("leakage").max()))


def test_mainwindow_physical(app, design, tmp_path):
    pd_ = _tiny_physical(tmp_path)
    w = MainWindow(design, physical=pd_)
    assert hasattr(w, "_layout")
    assert w.statusBar().currentMessage().startswith("Physical mode")
    # hierarchy tree is populated beside the layout
    assert w._tree.topLevelItemCount() == 1
    assert w._tree.topLevelItem(0).data(0, Qt.UserRole) == "TOP"
    # hover readout label is pinned in the status bar
    assert w._hover_label is not None


def test_physical_window_has_a_hidden_highlight_dock_and_action(app, design, tmp_path):
    from PyQt5.QtWidgets import QToolBar

    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    try:
        assert w._highlight_panel is not None and w._highlight_dock is not None
        assert w._highlight_dock.isHidden()
        assert w._tree._highlight_enabled is True
        assert w._region_tree._highlight_enabled is False

        toolbar = w.findChildren(QToolBar)[0]
        action = next(a for a in toolbar.actions() if a.text() == "Highlight")
        action.trigger()
        assert not w._highlight_dock.isHidden()
        action.trigger()
        assert w._highlight_dock.isHidden()
    finally:
        w.close()


def test_tree_highlight_updates_panel_and_layout(app, design, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.layout_map import SHADOW_RGB, shadow_grid

    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    w.show()
    app.processEvents()
    try:
        w._layout._detail_timer.stop()
        w._highlight_panel._color_picker = lambda initial: QColor("#ff0000")
        w._tree.highlight_requested.emit("TOP/c")
        app.processEvents()

        assert w._highlight_panel.highlights()["TOP/c"].name() == "#ff0000"
        assert not w._highlight_dock.isHidden()
        assert _wait_until(app, lambda: _overlay_has_colour(
            w._layout, "#ff0000"))

        # A panel edit is applied through the same one-way changed -> layout path.
        w._highlight_panel.highlight_path("TOP/c", QColor("blue"))
        assert _wait_until(app, lambda: _overlay_has_colour(
            w._layout, "#0000ff"))

        w._tree.dehighlight_requested.emit("TOP/c")
        app.processEvents()
        assert w._highlight_panel.highlights() == {}
        assert _wait_until(app, lambda: not w._layout._overlay_item.isVisible())
    finally:
        w.close()


def test_tree_highlight_with_a_cancelled_picker_is_a_noop(app, design, tmp_path):
    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    try:
        w._highlight_panel._color_picker = lambda initial: None
        w._tree.highlight_requested.emit("TOP/c")
        assert w._highlight_panel.highlights() == {}
        assert w._highlight_dock.isHidden()
    finally:
        w.close()


def test_design_only_window_has_no_highlight_ui(app, design):
    from PyQt5.QtWidgets import QToolBar

    w = MainWindow(design)
    try:
        assert w._highlight_panel is None and w._highlight_dock is None
        labels = [a.text() for tb in w.findChildren(QToolBar) for a in tb.actions()]
        assert "Highlight" not in labels
    finally:
        w.close()


def test_the_last_column_is_fully_visible(app, design, tmp_path):
    """Density% is the last column in physical mode, and it must not be the one that pays.

    Qt's default for a tree view stretches the last section, and with that on Qt never shrinks it:
    the column stayed at the width it was created with while the other twelve shared the rest, so
    the header overflowed the pane by exactly that difference and the column's right edge - where
    the value's tail is, the bar cells being right-aligned - sat behind the scrollbar. The pane
    looks like it has room because the overflow went to the *other* stretch columns.
    """
    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    try:
        w.resize(1920, 900)
        w.show()
        _pump_events(app)
        w.centralWidget().setSizes([1130, 790])      # the pane width the report came from
        _pump_events(app)

        tree, header = w._tree, w._tree.header()
        last = tree.columnCount() - 1
        assert tree.topLevelItem(0).text(last).endswith("%")     # the column under test is there
        assert tree.horizontalScrollBar().maximum() == 0
        assert header.sectionPosition(last) + header.sectionSize(last) <= tree.viewport().width()
    finally:
        w.close()


def test_layout_hover_reports_coords_and_grid(app, tmp_path):
    from PyQt5.QtCore import QPointF
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical(tmp_path)      # extent (0,0,20,20), grid 4 -> 5x5
    view = LayoutView(pd_)
    msgs = []
    view.hover_changed.connect(msgs.append)
    # scene point for physical (2, 2): y flipped -> scene (2, 20-2) = (2, 18)
    view._on_hover(QPointF(2.0, 18.0))
    assert _wait_until(app, lambda: msgs)
    assert "x=2.00" in msgs[-1]
    assert "y=2.00" in msgs[-1]
    assert "density" not in msgs[-1]           # Layout map: coordinates only

    view.set_kind("density")
    view._on_hover(QPointF(2.0, 18.0))
    assert _wait_until(app, lambda: "density[0,0] = 0.250" in msgs[-1])
    assert "density[0,0] = 0.250" in msgs[-1]  # 2x2 cell fills 1/4 of the bin
    # out-of-die hover reports coordinates only
    view._on_hover(QPointF(50.0, 50.0))
    assert _wait_until(app, lambda: "x=50.00" in msgs[-1])
    assert "x=50.00" in msgs[-1] and "density" not in msgs[-1]


def _mouse(kind, x, y, button, buttons):
    from PyQt5.QtCore import QPointF
    from PyQt5.QtGui import QMouseEvent
    return QMouseEvent(kind, QPointF(x, y), button, buttons, Qt.NoModifier)


def test_left_drag_emits_select_area_not_a_click(app):
    """The release rect must be press->release, not release->release.

    The old code derived both corners from the release position, so `sigSelectArea` could
    never fire and every drag looked like a click at the press point.
    """
    from vlsi_viewer.genericView import GenericGraphicsView

    view = GenericGraphicsView()
    areas, positions, drags = [], [], []
    view.sigSelectArea.connect(areas.append)
    view.sigSelectPos.connect(positions.append)
    view.sigSelectDragged.connect(drags.append)

    from PyQt5.QtCore import QEvent
    view.mousePressEvent(_mouse(QEvent.MouseButtonPress, 10, 10,
                                Qt.LeftButton, Qt.LeftButton))
    view.mouseMoveEvent(_mouse(QEvent.MouseMove, 50, 50,
                               Qt.NoButton, Qt.LeftButton))
    view.mouseReleaseEvent(_mouse(QEvent.MouseButtonRelease, 50, 50,
                                  Qt.LeftButton, Qt.NoButton))

    assert drags == areas == [QtCore.QRect(QtCore.QPoint(10, 10),
                                            QtCore.QPoint(50, 50))]
    assert positions == []


def test_left_click_emits_select_pos(app):
    from vlsi_viewer.genericView import GenericGraphicsView

    view = GenericGraphicsView()
    areas, positions = [], []
    view.sigSelectArea.connect(areas.append)
    view.sigSelectPos.connect(positions.append)

    from PyQt5.QtCore import QEvent
    view.mousePressEvent(_mouse(QEvent.MouseButtonPress, 10, 10,
                                Qt.LeftButton, Qt.LeftButton))
    view.mouseReleaseEvent(_mouse(QEvent.MouseButtonRelease, 11, 11,
                                  Qt.LeftButton, Qt.NoButton))

    assert areas == []
    assert positions == [QtCore.QPoint(10, 10)]


def test_middle_drag_does_not_emit_selection(app):
    from vlsi_viewer.genericView import GenericGraphicsView

    view = GenericGraphicsView()
    drags = []
    view.sigSelectDragged.connect(drags.append)

    from PyQt5.QtCore import QEvent
    view.mousePressEvent(_mouse(QEvent.MouseButtonPress, 10, 10,
                                Qt.MiddleButton, Qt.MiddleButton))
    view.mouseMoveEvent(_mouse(QEvent.MouseMove, 50, 50,
                               Qt.NoButton, Qt.MiddleButton))

    assert drags == []


def test_arrow_keys_pan_the_view(app):
    from PyQt5.QtCore import QEvent, QRectF
    from PyQt5.QtGui import QKeyEvent
    from vlsi_viewer.genericView import GenericGraphicsView

    view = GenericGraphicsView()
    view.updateBoundingRect(QRectF(0, 0, 100, 100))
    view.fit()

    def send(key):
        before = QRectF(view.range)
        view.keyPressEvent(QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))
        return before, QRectF(view.range)

    before, after = send(Qt.Key_Right)
    assert after.left() == pytest.approx(before.left() + before.width() * 0.1)
    before, after = send(Qt.Key_Left)
    assert after.left() == pytest.approx(before.left() - before.width() * 0.1)
    before, after = send(Qt.Key_Up)
    assert after.top() == pytest.approx(before.top() - before.height() * 0.1)
    before, after = send(Qt.Key_Down)
    assert after.top() == pytest.approx(before.top() + before.height() * 0.1)


def test_right_drag_zooms_to_the_dragged_box_and_shows_it(app):
    from PyQt5.QtCore import QEvent, QPoint, QRectF
    from vlsi_viewer.genericView import GenericGraphicsView

    view = GenericGraphicsView()
    view.updateBoundingRect(QRectF(0, 0, 100, 100))
    view.fit()

    expected = QRectF(view.mapToScene(QPoint(100, 100)),
                      view.mapToScene(QPoint(200, 200))).normalized()
    view.mousePressEvent(_mouse(QEvent.MouseButtonPress, 100, 100,
                                Qt.RightButton, Qt.RightButton))
    assert view.zoomBoxItem is not None and not view.zoomBoxItem.isVisible()
    view.mouseMoveEvent(_mouse(QEvent.MouseMove, 200, 200,
                               Qt.NoButton, Qt.RightButton))
    assert view.zoomBoxItem is not None and view.zoomBoxItem.isVisible()
    shown = view.zoomBoxItem.rect()
    assert shown.left() == pytest.approx(expected.left())
    assert shown.top() == pytest.approx(expected.top())
    assert shown.width() == pytest.approx(expected.width())
    assert shown.height() == pytest.approx(expected.height())

    view.mouseReleaseEvent(_mouse(QEvent.MouseButtonRelease, 200, 200,
                                  Qt.RightButton, Qt.NoButton))
    assert view.zoomBoxItem is None
    assert view.range.left() == pytest.approx(expected.left())
    assert view.range.top() == pytest.approx(expected.top())
    assert view.range.width() == pytest.approx(expected.width())
    assert view.range.height() == pytest.approx(expected.height())
    assert view.range.width() < 100 and view.range.height() < 100

    unchanged = QRectF(view.range)
    view.mousePressEvent(_mouse(QEvent.MouseButtonPress, 150, 150,
                                Qt.RightButton, Qt.RightButton))
    view.mouseReleaseEvent(_mouse(QEvent.MouseButtonRelease, 151, 151,
                                  Qt.RightButton, Qt.NoButton))
    assert view.range == unchanged
    assert view.zoomBoxItem is None


def _vp_for_physical(view, px, py):
    """Viewport point for a physical coordinate in a LayoutView."""
    from PyQt5.QtCore import QPointF
    _x0, y0, _x1, y1 = view._physical.extent
    return view._view.mapFromScene(QPointF(px, y0 + y1 - py))


def test_layout_drag_emits_a_snapped_selection(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))   # extent 20x20, grid 4 -> 5x5
    got = []
    view.region_selected.connect(got.append)

    p0 = _vp_for_physical(view, 0.5, 0.5)
    p1 = _vp_for_physical(view, 5.5, 5.5)
    view._on_select_dragged(QtCore.QRect(p0, p1).normalized())
    assert got == []                       # preview only, no region yet
    assert view._rubber_item is not None

    view._on_select_area(QtCore.QRect(p0, p1).normalized())
    assert view._rubber_item is None
    assert len(got) == 1
    sel = got[0]
    assert sel.rect == (0.0, 0.0, 8.0, 8.0)
    assert (sel.col0, sel.row0, sel.col1, sel.row1) == (0, 0, 1, 1)
    assert view._sel_item is not None
    assert view._sel_item.zValue() == 30
    assert view._sel_item.acceptedMouseButtons() == Qt.NoButton


def test_layout_click_and_single_tile_drag_clear_region(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    got = []
    view.region_selected.connect(got.append)

    # A single click never creates a 1x1-tile region; it clears instead.
    view._on_select_pos(_vp_for_physical(view, 1.5, 1.5))
    assert got == [None]
    assert view._sel_item is None

    # A drag wholly inside one tile is not a meaningful region either.
    p0 = _vp_for_physical(view, 0.5, 0.5)
    p1 = _vp_for_physical(view, 3.5, 3.5)
    view._on_select_area(QtCore.QRect(p0, p1).normalized())
    assert got[-1] is None
    assert view._sel_item is None

    # A multi-tile drag creates the region; a later click clears it.
    q1 = _vp_for_physical(view, 5.5, 5.5)
    view._on_select_area(QtCore.QRect(p0, q1).normalized())
    assert got[-1] is not None and view._sel_item is not None
    view._on_select_pos(_vp_for_physical(view, 1.5, 1.5))
    assert got[-1] is None and view._sel_item is None


def test_layout_clear_selection_emits_none(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    got = []
    view.region_selected.connect(got.append)
    p0 = _vp_for_physical(view, 0.5, 0.5)
    p1 = _vp_for_physical(view, 5.5, 5.5)
    view._on_select_area(QtCore.QRect(p0, p1).normalized())
    view.clear_selection()
    assert got[-1] is None
    assert view._sel_item is None and view._rubber_item is None


def test_layout_selection_disabled_when_not_selectable(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path), selectable=False)
    got = []
    view.region_selected.connect(got.append)
    p = _vp_for_physical(view, 1.5, 1.5)
    view._on_select_pos(p)
    view._on_select_area(QtCore.QRect(p, p))
    assert got == []
    assert view._sel_item is None


def test_clear_view_restores_an_empty_single_column_tree(app, design):
    tree = HierarchyTree()
    tree.set_view(view_for_single(design))
    assert tree.topLevelItemCount() == 1
    tree.clear_view()
    assert tree.topLevelItemCount() == 0
    assert tree.columnCount() == 1
    assert tree.headerItem().text(0) == "Hierarchy"


def test_reset_first_population_expands_the_root_again(app, design):
    tree = HierarchyTree()
    tree.set_view(view_for_single(design))
    tree.topLevelItem(0).setExpanded(False)
    tree.set_view(view_for_single(design))       # preserves the collapsed root
    assert not tree.topLevelItem(0).isExpanded()
    tree.reset_first_population()
    tree.set_view(view_for_single(design))       # first population again
    assert tree.topLevelItem(0).isExpanded()


def test_copy_full_name_handles_the_root(app):
    assert HierarchyTree._full_name("TOP") == "TOP"
    assert HierarchyTree._full_name("TOP/MACROA") == "MACROA"


def _region_fixture(tmp_path):
    """A nested design/physical pair with a selection covering only TOP/u1."""
    import json
    from vlsi_viewer.metrics import build_design
    from vlsi_viewer.physical import build_physical
    from vlsi_viewer.region import RegionData, selection_from_points

    cell = tmp_path / "rcell.json"
    cell.write_text(json.dumps({
        "C1": {"area": 4, "size_x": 2, "size_y": 2,
               "is_inverter": True, "drive_size": 1},
    }))
    top = tmp_path / "rtop.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [[0, 0], [8, 8]],
        "instances": {
            "u1": {"cell_name": "SUB", "location_x": 0, "location_y": 0},
            "u2": {"cell_name": "SUB", "location_x": 4, "location_y": 0},
        },
    }))
    sub = tmp_path / "rsub.json"
    sub.write_text(json.dumps({
        "top_name": "SUB", "boundary": [[0, 0], [4, 4]],
        "instances": {
            "a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
            "b": {"cell_name": "C1", "location_x": 1, "location_y": 0},
        },
    }))
    paths = [str(top), str(sub)]
    design = build_design(paths, str(cell))
    physical = build_physical(paths, str(cell), grid_size=4.0)
    selection = selection_from_points(0, 0, 3, 3, physical.extent, 4.0,
                                      physical.rows, physical.cols)
    return design, physical, RegionData(physical, design, selection)


def _powered_design(tmp_path):
    """A one-cell design whose input explicitly carries power keys."""
    import json
    from vlsi_viewer.metrics import build_design

    cell = tmp_path / "power_cell.json"
    cell.write_text(json.dumps({"C": {"area": 1.0}}))
    block = {"top_name": "TOP", "instances": {
        "a": {"cell_name": "C", "leakage_power": 0.5, "dynamic_power": 1.5}}}
    return build_design([block], str(cell))


def test_region_panel_shows_and_clears(app, tmp_path):
    from vlsi_viewer.ui_region import RegionPanel

    _design, _physical, region = _region_fixture(tmp_path)
    panel = RegionPanel()
    assert panel.isHidden()                 # nothing selected yet
    assert "Drag" in panel.summary.text()
    panel.show_region(region, include_macros=False)
    assert not panel.isHidden()
    assert panel.tree.topLevelItemCount() == 1
    assert "tiles" in panel.summary.text()
    panel.clear()
    assert panel.isHidden()
    assert panel.tree.topLevelItemCount() == 0
    assert "Drag" in panel.summary.text()


def test_mainwindow_region_tree_wiring(app, tmp_path):
    design, physical, region = _region_fixture(tmp_path)
    w = MainWindow(design, physical=physical)
    try:
        assert w._region_panel is not None
        assert w._region_tree is w._region_panel.tree
        assert w._region_panel.isHidden()   # nothing selected at start
        assert "Drag" in w._region_panel.summary.text()

        w._on_region_selected(region.selection)
        assert _wait_until(app, lambda: w._region is not None
                           and w._region_tree.topLevelItemCount() == 1)
        assert w._region is not None
        assert not w._region_panel.isHidden()
        assert w._region_tree.topLevelItemCount() == 1

        # The main tree's Min threshold must not filter or rebuild the region tree.
        w.min_spin.setValue(100000)
        assert w._region_tree.topLevelItemCount() == 1

        # Include macros adds the two macro columns to both trees.
        before = w._region_tree.columnCount()
        w.macro_check.setChecked(True)
        assert w._region_tree.columnCount() == before + 2

        # A region-tree node click uses the same contour toggle as the main tree
        # (contours live on heat maps, not the Layout map).
        w._layout.set_kind("density")
        w._region_tree.node_clicked.emit("TOP")
        assert w._layout._contour_path == "TOP"

        w._layout.clear_selection()
        assert w._region is None
        assert w._region_tree.topLevelItemCount() == 0
        assert w._region_panel.isHidden()
    finally:
        w.close()


def test_threshold_change_rebuilds_the_tree_once(app, design, tmp_path):
    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    try:
        calls = []
        original = w._tree.rebuild

        def counted():
            calls.append(1)
            return original()

        w._tree.rebuild = counted
        w.min_spin.setValue(0)
        assert len(calls) == 1
    finally:
        w.close()


def test_macro_toggle_rebuilds_the_tree_once(app, design, tmp_path):
    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    try:
        calls = []
        original = w._tree.rebuild

        def counted():
            calls.append(1)
            return original()

        w._tree.rebuild = counted
        w.macro_check.setChecked(True)
        assert len(calls) == 1
    finally:
        w.close()


def _action(menu, label):
    return next(action for action in menu.actions() if action.text() == label)


def test_metrics_menu_hides_and_shows_a_column(app, design):
    w = MainWindow(design)
    try:
        labels = [action.text() for action in w.metrics_menu.actions()]
        assert "Area" in labels and "Count" in labels
        action = _action(w.metrics_menu, "Area")
        assert action.isCheckable() and action.isChecked()

        action.trigger()
        assert not action.isChecked()
        column = w._tree.column_index("area")
        assert column is not None and w._tree.isColumnHidden(column)

        action.trigger()
        assert action.isChecked()
        assert not w._tree.isColumnHidden(column)
    finally:
        w.close()


def test_hidden_metric_survives_a_rebuild(app, design):
    w = MainWindow(design)
    try:
        _action(w.metrics_menu, "Area").trigger()
        column = w._tree.column_index("area")
        assert w._tree.isColumnHidden(column)
        w.min_spin.setValue(0)
        assert w._tree.isColumnHidden(column)
    finally:
        w.close()


def test_metrics_menu_follows_include_macros(app, design):
    w = MainWindow(design)
    try:
        labels = [action.text() for action in w.metrics_menu.actions()]
        assert "Macro Cnt" not in labels
        w.macro_check.setChecked(True)
        labels = [action.text() for action in w.metrics_menu.actions()]
        assert "Macro Cnt" in labels and "Macro Area" in labels
    finally:
        w.close()


def test_metrics_menu_offers_density_in_physical_mode(app, design, tmp_path):
    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    try:
        labels = [action.text() for action in w.metrics_menu.actions()]
        assert "Density%" in labels
        _action(w.metrics_menu, "Density%").trigger()
        column = w._tree.column_index("density")
        assert column is not None and w._tree.isColumnHidden(column)
    finally:
        w.close()


def test_region_tree_follows_hidden_metrics(app, tmp_path):
    design, physical, region = _region_fixture(tmp_path)
    w = MainWindow(design, physical=physical)
    try:
        _action(w.metrics_menu, "Area").trigger()
        w._on_region_selected(region.selection)
        assert _wait_until(app, lambda: w._region is not None)
        column = w._region_tree.column_index("area")
        assert column is not None and w._region_tree.isColumnHidden(column)
    finally:
        w.close()


def test_metric_switch_is_disabled_when_no_power_was_read(app, design):
    w = MainWindow(design)
    try:
        assert not design.has_power
        assert w.metric_group_button is not None
        assert not w.metric_group_button.isEnabled()
        assert "No power" in w.metric_group_button.toolTip()
        assert w._metric_group == "common"
        assert w.metric_group_button.text() == "Metrics: Common"
        # Common group carries no power columns; switching is rejected.
        for key in schema.POWER_METRIC_KEYS:
            assert w._tree.column_index(key) is None
        labels = [action.text() for action in w.metrics_menu.actions()]
        assert "Leakage" not in labels and "Dynamic" not in labels
        w._on_metric_group("power")
        assert w._metric_group == "common"
    finally:
        w.close()


def test_metric_group_switch_rebuilds_tree_and_menu(app, tmp_path):
    powered = _powered_design(tmp_path)
    w = MainWindow(powered)
    try:
        assert powered.has_power
        assert w.metric_group_button.isEnabled()
        assert w._metric_group == "common"
        for m in schema.metrics_for(False, "common"):
            assert w._tree.column_index(m.key) is not None
        for m in schema.metrics_for(False, "power"):
            assert w._tree.column_index(m.key) is None

        w._on_metric_group("power")
        assert w._metric_group == "power"
        assert w.metric_group_button.text() == "Metrics: Power"
        for m in schema.metrics_for(False, "power"):
            column = w._tree.column_index(m.key)
            assert column is not None and not w._tree.isColumnHidden(column)
        for m in schema.metrics_for(False, "common"):
            assert w._tree.column_index(m.key) is None
        labels = [action.text() for action in w.metrics_menu.actions()]
        assert labels == [m.label for m in schema.metrics_for(False, "power")]

        # Hidden columns are keyed, so a hidden choice survives a switch round-trip.
        _action(w.metrics_menu, "Total").trigger()
        assert w._tree.isColumnHidden(w._tree.column_index("total_power"))
        w._on_metric_group("common")
        w._on_metric_group("power")
        column = w._tree.column_index("total_power")
        assert column is not None and w._tree.isColumnHidden(column)
        _action(w.metrics_menu, "Total").trigger()
        assert not w._tree.isColumnHidden(w._tree.column_index("total_power"))
    finally:
        w.close()


def test_include_macros_adds_columns_only_to_common_group(app, design):
    common = view_for_single(design, include_macros=True, group="common")
    assert [c.label for c in common.columns] == \
        [m.label for m in schema.metrics_for(True, "common")]
    assert common.columns[-2].label == "Macro Cnt"
    power = view_for_single(design, include_macros=True, group="power")
    assert [c.label for c in power.columns] == \
        [m.label for m in schema.metrics_for(False, "power")]


def test_region_columns_follow_the_active_group(app, tmp_path):
    design, physical, region = _region_fixture(tmp_path)
    w = MainWindow(design, physical=physical)
    try:
        w._on_region_selected(region.selection)
        assert _wait_until(app, lambda: w._region is not None)
        assert not design.has_power
        for m in schema.metrics_for(False, "common"):
            assert w._region_tree.column_index(m.key) is not None
        for key in schema.POWER_METRIC_KEYS:
            assert w._region_tree.column_index(key) is None
    finally:
        w.close()


def _powered_physical(tmp_path):
    import json
    from vlsi_viewer.metrics import build_design
    from vlsi_viewer.physical import build_physical

    cell = tmp_path / "pcell.json"
    cell.write_text(json.dumps({
        "C1": {"area": 4, "size_x": 2, "size_y": 2},
        "DFF": {"area": 3, "size_x": 2, "size_y": 2, "is_register_cell": True},
    }))
    top = tmp_path / "ptop.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [(0, 0), (20, 20)],
        "instances": {
            "a": {"cell_name": "C1", "location_x": 0, "location_y": 0,
                  "dynamic_power": 2.0, "leakage_power": 1.0},
            "b": {"cell_name": "DFF", "location_x": 4, "location_y": 0,
                  "dynamic_power": 4.0, "leakage_power": 3.0},
        },
    }))
    paths = [str(top)]
    return (build_design(paths, str(cell)),
            build_physical(paths, str(cell), grid_size=4.0))


def test_physical_group_switch_updates_region_tree_and_density_only_in_common(app, tmp_path):
    from vlsi_viewer.region import RegionSelection

    design, physical = _powered_physical(tmp_path)
    w = MainWindow(design, physical=physical)
    try:
        assert w.metric_group_button.isEnabled()
        full = RegionSelection(rect=(-1.0, -1.0, 21.0, 21.0),
                               col0=0, row0=0, col1=4, row1=4)
        w._on_region_selected(full)
        assert _wait_until(app, lambda: w._region is not None
                           and w._region_tree.topLevelItemCount() == 1)
        assert w._tree.column_index("density") == w._tree.columnCount() - 1
        assert "Density%" in [a.text() for a in w.metrics_menu.actions()]
        assert w._region_tree.column_index("total_power") is None

        w._on_metric_group("power")
        assert w._tree.column_index("density") is None
        assert "Density%" not in [a.text() for a in w.metrics_menu.actions()]
        assert w._tree.column_index("total_power") is not None
        for m in schema.metrics_for(False, "power"):
            assert w._region_tree.column_index(m.key) is not None
        w._on_metric_group("common")
        assert w._region_tree.column_index("total_power") is None
        assert w._region_tree.column_index("area") is not None
        assert w._tree.column_index("density") == w._tree.columnCount() - 1
    finally:
        w.close()


def test_sort_column_resets_on_metric_group_switch(app, tmp_path):
    powered = _powered_design(tmp_path)
    w = MainWindow(powered)
    try:
        w._on_metric_group("power")
        w._tree._on_header_clicked(3)
        assert w._tree._sort_column == 3
        w._on_metric_group("common")
        assert w._tree._sort_column == 1
        assert w._tree._sort_order == Qt.DescendingOrder
        assert w._tree.header().sortIndicatorSection() == 1
    finally:
        w.close()


def test_metric_group_switch_updates_compare_trees(app, design, tmp_path):
    powered = _powered_design(tmp_path)
    w = MainWindow(powered, design, threshold=0)
    try:
        assert w.metric_group_button.isEnabled()
        assert w._compare.v1.column_index("total_power") is None
        for key in schema.POWER_METRIC_KEYS:
            assert w._compare.diff.column_index(key + "_abs") is None

        w._on_metric_group("power")
        for tree in (w._compare.v1, w._compare.v2):
            for m in schema.metrics_for(False, "power"):
                assert tree.column_index(m.key) is not None
            for m in schema.metrics_for(False, "common"):
                assert tree.column_index(m.key) is None
        for key in schema.POWER_METRIC_KEYS:
            assert w._compare.diff.column_index(key + "_abs") is not None
            assert w._compare.diff.column_index(key + "_rel") is not None
        assert w._compare.diff.column_index("area_abs") is None

        w._on_metric_group("common")
        assert w._compare.diff.column_index("area_abs") is not None
        assert w._compare.diff.column_index("total_power_abs") is None
    finally:
        w.close()


def test_power_group_supports_search_threshold_and_macros(app, tmp_path):
    powered = _powered_design(tmp_path)
    w = MainWindow(powered)
    try:
        w._on_metric_group("power")
        view = view_for_single(powered, False, "power")
        dlg = SearchDialog(view, None, "TOP", "wildcard")
        assert dlg.tables["v1"].columnCount() == 1 + len(schema.metrics_for(False, "power"))

        w.min_spin.setValue(0)
        assert w._metric_group == "power"
        assert w._tree.column_index("total_power") is not None
        w.macro_check.setChecked(True)
        assert w._tree.column_index("total_power") is not None
        labels = [action.text() for action in w.metrics_menu.actions()]
        assert "Total" in labels and "Macro Cnt" not in labels
    finally:
        w.close()


def test_compare_metric_switch_is_disabled_without_power_on_either_side(app, design):
    w = MainWindow(design, design, threshold=0)
    try:
        assert w.metric_group_button is not None
        assert not w.metric_group_button.isEnabled()
        assert w.metric_group_button.text() == "Metrics: Common"
        for tree in (w._compare.v1, w._compare.v2):
            for key in schema.POWER_METRIC_KEYS:
                assert tree.column_index(key) is None
        w._on_metric_group("power")
        assert w._metric_group == "common"
    finally:
        w.close()


def test_compare_mode_has_no_metrics_menu(app, design):
    w = MainWindow(design, design, threshold=0)
    try:
        assert w.metrics_button is None and w.metrics_menu is None
    finally:
        w.close()


def test_mainwindow_tree_only_has_no_region_panel(app, design):
    w = MainWindow(design)
    try:
        assert w._region_panel is None
    finally:
        w.close()


def test_diff_view(app, design):
    view = view_for_diff(design, design)
    assert len(view.columns) == 22  # 11 common metrics x {abs, rel}
    # Δrel columns carry a gradient; Δabs columns do not
    rel_col = view.columns[1]    # ΔArea% (index 1 = first rel after ΔArea at 0)
    assert rel_col.gradient == "lower_better"
    assert rel_col.key == "area_rel"
    # MB/D1D2 Δrel are higher-better
    mb_rel = view.columns[7]     # area,count,ulvt,mb,d1d2,bits,ckb,icg,pul,bi,bi
    assert mb_rel.label == "ΔMB%"
    assert mb_rel.gradient == "higher_better"
    tree = HierarchyTree()
    tree.set_view(view)
    # diff against itself -> area delta is 0
    top = tree.topLevelItem(0)
    assert top.text(1) == "+0.00"  # ΔArea formatted signed


def test_mainwindow_preloaded(app, design):
    w = MainWindow(design)
    assert w._stack.currentWidget() is w._tree
    assert w._tree.topLevelItemCount() == 1
    assert w._tree.topLevelItem(0).data(0, Qt.UserRole) == "TOP"
    assert w.statusBar().currentMessage().startswith("1 block(s)")


def test_mainwindow_compare(app, design):
    w = MainWindow(design, design, threshold=0)
    assert w._stack.currentWidget() is w._compare
    assert w._compare.v1.topLevelItemCount() == 1
    assert w._compare.diff.topLevelItemCount() == 1
    assert w._compare.diff.columnCount() == 23  # Hierarchy + 22 common diff columns


def test_deep_hierarchy_expand_arrow(app, tmp_path):
    import json
    from vlsi_viewer.metrics import build_design

    inst = {"top_name": "TOP",
            "instances": {"A/B/C/l1": {"cell_name": "C1"},
                          "A/B/C/l2": {"cell_name": "C1"}}}
    cell = {"C1": {"area": 1.0}}
    (tmp_path / "instance_info.json").write_text(json.dumps(inst))
    (tmp_path / "cell_info.json").write_text(json.dumps(cell))
    design = build_design([str(tmp_path / "instance_info.json")], str(tmp_path / "cell_info.json"))

    tree = HierarchyTree()
    tree.set_view(view_for_single(design))

    top = tree.topLevelItem(0)   # TOP (expanded)
    a = top.child(0)             # TOP/A (level 2, collapsed -> placeholder arrow)
    assert a.childCount() == 1
    assert a.child(0).data(0, Qt.UserRole) is None

    tree.expand_to("TOP/A/B/C")
    assert tree.currentItem().data(0, Qt.UserRole) == "TOP/A/B/C"


def test_toggle_macros_preserves_expansion(app, design):
    tree = HierarchyTree()
    tree.set_view(view_for_single(design))
    top = tree.topLevelItem(0)
    # collapse both first-level children -> only TOP remains expanded
    for i in range(top.childCount()):
        top.child(i).setExpanded(False)
    assert tree._expanded_paths() == ["TOP"]

    tree.set_view(view_for_single(design, include_macros=True))
    assert tree._expanded_paths() == ["TOP"]       # expansion preserved
    assert tree.columnCount() == 14                # 11 common + 2 macro columns
    assert tree.topLevelItem(0).childCount() == 2


def test_bar_ratios_stored(app, design):
    tree = HierarchyTree()
    tree.set_view(view_for_single(design))
    top = tree.topLevelItem(0)
    assert top.data(0, BAR_ROLE) is None                # hierarchy column: no bar
    assert top.data(2, BAR_ROLE) == pytest.approx(1.0)  # Count = 5/5
    assert top.data(1, BAR_ROLE) == pytest.approx(1.0)  # Area = 11.5/11.5
    assert top.data(3, BAR_ROLE) == pytest.approx(1.0)  # ULVT% 0.6087 clamps to range [0, 0.35]
    macroa = top.child(0)  # TOP/MACROA
    assert macroa.data(2, BAR_ROLE) == pytest.approx(0.8)   # Count = 4/5


def test_quality_color():
    red = theme.quality_color(0.0)
    green = theme.quality_color(1.0)
    assert red.red() > red.green()        # red channel dominates at "bad"
    assert green.green() > green.red()    # green channel dominates at "good"


def test_gradient_bar_color(app, design):
    tree = HierarchyTree()
    tree.set_view(view_for_single(design))
    top = tree.topLevelItem(0)
    count_color = top.data(2, BAR_COLOR_ROLE)   # Count -> fixed teal
    ulvt_color = top.data(3, BAR_COLOR_ROLE)    # ULVT% -> quality gradient
    assert count_color == theme.BAR_COLOR
    assert ulvt_color is not None and ulvt_color != theme.BAR_COLOR


def test_tree_opens_sorted_by_area_desc(app, tmp_path):
    """The first population sorts by Area descending, not by hierarchy path."""
    import json
    from vlsi_viewer.metrics import build_design

    inst = {"top_name": "TOP",
            "instances": {"A_small/x": {"cell_name": "S1"},
                          "Z_big/y": {"cell_name": "B1"}}}
    cell = {"S1": {"area": 1.0}, "B1": {"area": 4.0}}
    (tmp_path / "instance_info.json").write_text(json.dumps(inst))
    (tmp_path / "cell_info.json").write_text(json.dumps(cell))
    design = build_design([str(tmp_path / "instance_info.json")],
                          str(tmp_path / "cell_info.json"))

    tree = HierarchyTree()
    tree.set_view(view_for_single(design))

    top = tree.topLevelItem(0)
    # lexicographic order would put A_small first; the area sort puts the bigger one first
    assert [top.child(i).data(0, Qt.UserRole) for i in range(top.childCount())] == [
        "TOP/Z_big", "TOP/A_small"]
    assert tree._sort_column == 1 and tree._sort_order == Qt.DescendingOrder
    assert tree.header().sortIndicatorSection() == 1
    assert tree.header().sortIndicatorOrder() == Qt.DescendingOrder


def test_sort_records_and_signals(app, design):
    tree = HierarchyTree()
    tree.set_view(view_for_single(design))
    msgs = []
    tree.sort_changed.connect(msgs.append)
    tree._on_header_clicked(2)  # Count column
    assert tree._sort_active
    assert tree._sort_column == 2
    assert msgs and "Count" in msgs[-1]
    tree.expand_to("TOP/MACROA/UNIT1")  # auto-sort on expand does not crash


def test_copy_to_clipboard(app, design):
    tree = HierarchyTree()
    tree.set_view(view_for_single(design))
    tree._copy("TOP/MACROA")
    assert QApplication.clipboard().text() == "TOP/MACROA"


def test_gradient_fill_scaled_to_range(app, design):
    from vlsi_viewer import schema
    try:
        tree = HierarchyTree()
        tree.set_view(view_for_single(design))
        top = tree.topLevelItem(0)
        # TOP ULVT = 7/11.5 ≈ 0.6087; default range [0, 0.35] -> clamped to 1.0
        assert top.data(3, BAR_ROLE) == pytest.approx(1.0)
        schema.set_gradient_range("ulvt_ratio", 0.0, 1.0)
        tree.rebuild()
        top = tree.topLevelItem(0)
        assert top.data(3, BAR_ROLE) == pytest.approx(7 / 11.5)
    finally:
        schema.set_gradient_range("ulvt_ratio", 0.0, 0.35)

# -- physical hot-path work is cached/deferred ---------------------------------------

def test_boundaries_are_built_once(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    items = list(view._boundary_items)
    assert len(items) == 1
    assert items[0].acceptedMouseButtons() == Qt.NoButton
    view.set_kind("density")
    view.set_range(0.0, 0.5)
    view.set_kind("layout")
    view.refresh()
    assert view._boundary_items == items
    assert all(item.scene() is view._view.scene() for item in items)


def test_heat_pixmaps_are_cached_by_kind_and_range(app, tmp_path, monkeypatch):
    from vlsi_viewer import ui_layout

    calls = []
    original = ui_layout.grid_to_image

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(ui_layout, "grid_to_image", counted)
    view = ui_layout.LayoutView(_tiny_physical(tmp_path))
    view.set_kind("density")
    calls.clear()
    view.set_range(0.0, 0.5)
    assert len(calls) == 1
    view.set_range(0.0, 0.5)
    assert len(calls) == 1
    view.set_range(0.0, 1.0)
    assert len(calls) == 2
    view.set_range(0.0, 0.5)
    assert len(calls) == 2                     # cached, not re-rendered


def test_hover_coalesces_coordinates_and_skips_the_same_cell(app, tmp_path):
    from PyQt5.QtCore import QPointF
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    cells, msgs = [], []
    view.cell_hovered.connect(lambda ix, iy: cells.append((ix, iy)))
    view.hover_changed.connect(msgs.append)
    view._on_hover(QPointF(2.0, 18.0))
    assert _wait_until(app, lambda: msgs)
    assert cells == [(0, 0)]

    view._on_hover(QPointF(2.1, 18.0))
    view._on_hover(QPointF(2.2, 18.0))
    assert cells == [(0, 0)]                   # same grid cell: not re-emitted
    assert _wait_until(app, lambda: "x=2.20" in msgs[-1])
    assert not any("x=2.10" in message for message in msgs)

    view._on_hover(QPointF(50.0, 50.0))
    assert _wait_until(app, lambda: cells and cells[-1] == (-1, -1))
    assert "x=50.00" in msgs[-1]


def test_contour_loops_are_drawn_as_one_item(app, tmp_path):
    import json
    from vlsi_viewer.physical import build_physical
    from vlsi_viewer.ui_layout import LayoutView

    cell = tmp_path / "cell.json"
    cell.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    top = tmp_path / "top.json"
    top.write_text(json.dumps({
        "top_name": "TOP",
        "boundary": [(0, 0), (20, 20)],
        "instances": {
            "a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
            "b": {"cell_name": "C1", "location_x": 15, "location_y": 15},
        },
    }))
    view = LayoutView(build_physical([str(top)], str(cell), grid_size=4.0))
    view.set_kind("density")
    view.toggle_contour("TOP")
    _pump_events(app)
    assert len(view._contour_items) == 1
    from PyQt5.QtWidgets import QGraphicsPathItem
    assert isinstance(view._contour_items[0], QGraphicsPathItem)
    assert view._contour_items[0].zValue() == 20
    view.toggle_contour("TOP")
    assert view._contour_items == []


def test_highlight_update_runs_off_the_gui_thread(app, tmp_path, monkeypatch):
    from PyQt5.QtCore import QThread
    from PyQt5.QtGui import QColor
    from vlsi_viewer import layout_map
    from vlsi_viewer.layout_map import shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical(tmp_path)
    _pixel, _width, height = shadow_grid(pd_.extent, pd_.grid_size)
    view = LayoutView(pd_)
    view._detail_timer.stop()
    calls = []
    original = layout_map.build_highlight_coverage

    def wrapped(*args, **kwargs):
        calls.append(QThread.currentThread() is app.thread())
        return original(*args, **kwargs)

    monkeypatch.setattr(layout_map, "build_highlight_coverage", wrapped)
    view.set_highlights([("TOP/c", QColor("#ff0000"))])
    assert _wait_until(app, lambda: _overlay_has_colour(view, "#ff0000"))
    assert calls == [False]


def test_highlight_update_keeps_the_previous_pixmap_until_ready(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.layout_map import SHADOW_RGB, shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical(tmp_path)
    _pixel, _width, height = shadow_grid(pd_.extent, pd_.grid_size)
    view = LayoutView(pd_)
    view._detail_timer.stop()
    view.set_highlights([("TOP/c", QColor("#ff0000"))])
    # The worker has not delivered yet: the base map stays up, no stale overlay.
    assert view._pix_item.pixmap().toImage().pixelColor(2, height - 3).name() == \
        QColor(*SHADOW_RGB).name()
    assert not view._overlay_item.isVisible()
    assert _wait_until(app, lambda: _overlay_has_colour(view, "#ff0000"))


def test_shadow_stale_token_is_ignored(app, tmp_path):
    import numpy as np
    from PyQt5.QtGui import QColor
    from vlsi_viewer.layout_map import shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical(tmp_path)
    _pixel, width, height = shadow_grid(pd_.extent, pd_.grid_size)
    view = LayoutView(pd_)
    view._detail_timer.stop()
    view.set_highlights([("TOP/c", QColor("#0000ff"))])
    stale = np.full((height, width), 1, dtype=np.uint8)
    view._on_overlay_ready(view._shadow_token - 1,
                           ([(1.0, stale)], np.array([0, 0xFFFF0000],
                                                     dtype=np.uint32)))
    assert _wait_until(app, lambda: _overlay_has_colour(view, "#0000ff"))
    assert not _overlay_has_colour(view, "#ff0000")


def test_highlights_skip_macro_items_while_a_heat_map_is_shown(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical_macro(tmp_path))
    view.set_kind("density")
    calls = []
    original = view._path_for_boxes

    def counted(boxes):
        calls.append(1)
        return original(boxes)

    view._path_for_boxes = counted
    view.set_highlights([("TOP/m", QColor("#0000ff"))])
    assert calls == []
    assert view._highlight_macro_items == []
    view.set_kind("layout")
    assert calls and len(view._highlight_macro_items) == 1
    assert view._highlight_macro_items[0].isVisible()


def test_region_build_runs_off_the_gui_thread_and_stale_is_ignored(app, tmp_path, monkeypatch):
    from PyQt5.QtCore import QThread
    from vlsi_viewer import region as region_mod

    design, physical, region = _region_fixture(tmp_path)
    threads = []
    original = region_mod.RegionData

    def wrapped(*args, **kwargs):
        threads.append(QThread.currentThread() is app.thread())
        return original(*args, **kwargs)

    monkeypatch.setattr(region_mod, "RegionData", wrapped)
    w = MainWindow(design, physical=physical)
    try:
        w._on_region_selected(region.selection)
        assert _wait_until(app, lambda: w._region is not None)
        assert threads == [False]

        w._on_region_selected(region.selection)
        stale_token = w._region_token - 1
        w._on_region_ready(stale_token, region)
        assert w._region is None
        assert _wait_until(app, lambda: w._region is not None)
        assert w._region_tree.topLevelItemCount() == 1
    finally:
        w.close()

def test_middle_drag_emits_one_range_change_per_move(app):
    from PyQt5.QtCore import QEvent, QRectF
    from vlsi_viewer.genericView import GenericGraphicsView

    view = GenericGraphicsView()
    view.range = QRectF(0, 0, 100, 100)
    view.updateMatrix()
    events = []
    view.sigDeviceRangeChanged.connect(lambda *args: events.append(1))
    view.mouseMoveEvent(_mouse(QEvent.MouseMove, 20, 20, Qt.NoButton, Qt.MiddleButton))
    assert len(events) == 1


def test_resize_updates_the_matrix_once(app, monkeypatch):
    from vlsi_viewer.genericView import GenericGraphicsView

    view = GenericGraphicsView()
    calls = []
    original = view.updateMatrix

    def counted():
        calls.append(1)
        return original()

    monkeypatch.setattr(view, "updateMatrix", counted)
    view.resizeEvent(None)
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Instance groups / custom metric group
# ---------------------------------------------------------------------------

def _custom_group_design(tmp_path):
    import json
    from vlsi_viewer.metrics import build_design

    cell = tmp_path / "cg_cell.json"
    cell.write_text(json.dumps({
        "BUF": {"area": 1, "size_x": 1, "size_y": 1, "is_buffer": True},
        "INV": {"area": 2, "size_x": 1, "size_y": 2, "is_inverter": True},
        "DFF": {"area": 3, "size_x": 2, "size_y": 2, "is_register_cell": True,
                "register_bit_count": 8},
    }))
    top = tmp_path / "cg_top.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [[0, 0], [10, 10]],
        "instances": {
            "u_buf": {"cell_name": "BUF", "dynamic_power": 10.0,
                      "leakage_power": 1.0},
            "sub/u_inv": {"cell_name": "INV", "dynamic_power": 20.0,
                          "leakage_power": 2.0},
            "sub/reg": {"cell_name": "DFF", "dynamic_power": 5.0,
                        "leakage_power": 0.5},
        },
    }))
    return build_design([str(top)], str(cell))


def _custom_config():
    from vlsi_viewer import instance_groups as ig
    return ig.parse_metric_config({
        "metrics": [
            {"name": "B/I_dyn", "metric_group": "custom",
             "instance_group": "B/I", "compute": "dynamic_power"},
            {"name": "B/I_area", "metric_group": "custom",
             "instance_group": "B/I", "compute": "area"},
        ],
        "instance_group": [
            {"name": "B/I", "match": [
                {"is_buffer": True}, {"is_inverter": True}]},
        ],
    })


def _edit_bi_group(panel):
    panel.name_edit.setText("B/I")
    card = panel.condition_cards[0]
    card.bool_checks["is_buffer"].setCheckState(Qt.Checked)
    panel.add_condition()
    panel.condition_cards[1].bool_checks["is_inverter"].setCheckState(Qt.Checked)
    panel.compute_checks["dynamic_power"].setChecked(True)
    panel.compute_names["dynamic_power"].setText("B/I_dyn")
    panel.compute_checks["area"].setChecked(True)


def test_group_panel_builds_config_from_conditions_and_computations(app):
    from vlsi_viewer.ui_groups import GroupPanel
    panel = GroupPanel()
    emitted = []
    panel.config_changed.connect(emitted.append)

    _edit_bi_group(panel)
    assert panel.compute_names["area"].text() == "B/I_area"
    assert panel.apply() is True
    assert panel.error_label.text() == ""
    assert len(emitted) == 1
    cfg = emitted[0]
    assert [g.name for g in cfg.instance_groups] == ["B/I"]
    assert cfg.group("B/I").match == (
        {"is_buffer": True}, {"is_inverter": True})
    assert [m.name for m in cfg.metrics] == ["B/I_area", "B/I_dyn"]
    assert all(m.instance_group == "B/I" and m.metric_group == "custom"
               for m in cfg.metrics)
    assert panel.group_list.count() == 1

    # Explicit False is kept; Any / blank attributes are omitted.
    panel.new_group()
    panel.name_edit.setText("DP")
    card = panel.condition_cards[0]
    card.bool_checks["is_buffer"].setCheckState(Qt.Checked)
    card.bool_checks["is_clock_cell"].setCheckState(Qt.Unchecked)
    card.text_edits["cell_name"].setText("^BUF")
    card.min_edits["drive_size"].setText("1")
    card.max_edits["drive_size"].setText("4")
    panel.compute_checks["count"].setChecked(True)
    assert panel.apply() is True
    cfg = panel.config()
    assert cfg.group("DP").match == ({
        "is_buffer": True, "is_clock_cell": False,
        "cell_name": {"regex": "^BUF"}, "drive_size": {"min": 1, "max": 4},
    },)


def test_group_panel_validates_before_emitting(app):
    from vlsi_viewer.ui_groups import GroupPanel
    panel = GroupPanel()
    emitted = []
    panel.config_changed.connect(emitted.append)

    panel.name_edit.setText("X")
    assert panel.apply() is False
    assert "no filled attribute" in panel.error_label.text()

    panel.condition_cards[0].bool_checks["is_buffer"].setCheckState(Qt.Checked)
    assert panel.apply() is False
    assert "computation" in panel.error_label.text()

    panel.compute_checks["count"].setChecked(True)
    assert panel.apply() is True
    assert len(emitted) == 1

    # Duplicate group name (case-insensitive).
    panel.new_group()
    panel.name_edit.setText("x")
    panel.condition_cards[0].bool_checks["is_buffer"].setCheckState(Qt.Checked)
    panel.compute_checks["count"].setChecked(True)
    assert panel.apply() is False
    assert "duplicate instance group" in panel.error_label.text()

    # Duplicate metric name across groups.
    panel.name_edit.setText("Y")
    panel.compute_names["count"].setText("X_count")
    assert panel.apply() is False
    assert "duplicate metric name" in panel.error_label.text()
    panel.compute_names["count"].setText("Y_count")

    # Invalid regex.
    panel.new_group()
    panel.name_edit.setText("Z")
    panel.condition_cards[0].text_edits["cell_name"].setText("(")
    panel.compute_checks["count"].setChecked(True)
    assert panel.apply() is False
    assert "invalid regex" in panel.error_label.text()

    # Invalid numeric bounds.
    panel.condition_cards[0].text_edits["cell_name"].clear()
    panel.condition_cards[0].min_edits["drive_size"].setText("5")
    panel.condition_cards[0].max_edits["drive_size"].setText("2")
    assert panel.apply() is False
    assert "min > max" in panel.error_label.text()

    # Nothing invalid was emitted after the first valid config.
    assert len(emitted) == 1


def test_group_panel_load_dump_delete_and_atomic_load(app, tmp_path):
    import json
    from vlsi_viewer.ui_groups import GroupPanel

    panel = GroupPanel()
    panel.set_config(_custom_config())
    out = tmp_path / "groups.json"
    panel.dump_to(out)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert set(data) == {"metrics", "instance_group"}
    assert set(data["metrics"][0]) == {
        "name", "metric_group", "instance_group", "compute"}

    other = GroupPanel()
    emitted = []
    other.config_changed.connect(emitted.append)
    loaded = other.load_from(out)
    assert loaded == panel.config()
    assert len(emitted) == 1

    # Invalid load leaves the applied config untouched.
    bad = tmp_path / "bad.json"
    bad.write_text('{"metrics": [], "instance_group": [{"name": "A", '
                   '"match": [{"nope": true}]}]}', encoding="utf-8")
    before = other.config()
    with pytest.raises(ValueError, match="unknown attribute"):
        other.load_from(bad)
    assert other.config() == before

    assert other.delete_group() is True
    assert other.config().instance_groups == ()
    assert other.config().metrics == ()
    assert len(emitted) == 2


def test_mainwindow_custom_metric_group_end_to_end(app, tmp_path):
    design = _custom_group_design(tmp_path)
    w = MainWindow(design)
    try:
        assert w._group_panel is not None and w._group_dock is not None
        assert w.groups_action.text() == "Groups"
        assert w._group_dock.isHidden()
        assert w._metric_group == "common"

        panel = w._group_panel
        _edit_bi_group(panel)
        assert panel.apply() is True

        # First custom metric switches the metric group to Custom.
        assert w._metric_group == "custom"
        assert w.metric_group_button.text() == "Metrics: Custom"
        assert w.metric_group_button.isEnabled()
        assert w._metric_group_actions["custom"].isEnabled()
        assert "No custom metrics" not in w._metric_group_actions["custom"].toolTip()
        col_dyn = w._tree.column_index("custom:B/I_dyn")
        col_area = w._tree.column_index("custom:B/I_area")
        assert col_dyn is not None and col_area is not None
        assert w._tree.column_index("area") is None
        view = w._tree._view
        assert [c.label for c in view.columns] == ["B/I_area", "B/I_dyn"]
        by_key = {c.key: c for c in view.columns}
        assert by_key["custom:B/I_dyn"].series.loc["TOP"] == pytest.approx(30.0)
        assert by_key["custom:B/I_area"].series.loc["TOP"] == pytest.approx(3.0)
        labels = [a.text() for a in w.metrics_menu.actions()]
        assert labels == ["B/I_area", "B/I_dyn"]

        # Include macros does not hide custom columns.
        w.macro_check.setChecked(True)
        assert w._tree.column_index("custom:B/I_dyn") is not None

        # Hidden-column state survives group switches.
        _action(w.metrics_menu, "B/I_dyn").trigger()
        assert w._tree.isColumnHidden(w._tree.column_index("custom:B/I_dyn"))
        w._on_metric_group("common")
        assert w._metric_group == "common"
        assert w._tree.column_index("custom:B/I_dyn") is None
        w._on_metric_group("custom")
        assert w._tree.isColumnHidden(w._tree.column_index("custom:B/I_dyn"))

        # Deleting the last custom group falls back to Common.
        assert panel.delete_group() is True
        assert w._metric_group == "common"
        assert w.metric_group_button.text() == "Metrics: Common"
        assert not w._metric_group_actions["custom"].isEnabled()
        assert w._tree.column_index("area") is not None
        w._on_metric_group("custom")  # rejected while disabled
        assert w._metric_group == "common"
    finally:
        w.close()


def test_custom_group_without_power_enables_switch_and_disables_when_removed(app, tmp_path):
    design, physical, _region = _region_fixture(tmp_path)
    assert not design.has_power
    w = MainWindow(design, physical=physical)
    try:
        assert not w.metric_group_button.isEnabled()
        assert "No power" in w.metric_group_button.toolTip()
        from vlsi_viewer import instance_groups as ig
        cfg = ig.parse_metric_config({
            "metrics": [
                {"name": "INV_area", "metric_group": "custom",
                 "instance_group": "INV", "compute": "area"},
                {"name": "INV_cnt", "metric_group": "custom",
                 "instance_group": "INV", "compute": "count"},
            ],
            "instance_group": [{"name": "INV", "match": [{"is_inverter": True}]}],
        })
        w._group_panel.set_config(cfg)
        w._on_groups_changed(cfg)
        assert w._metric_group == "custom"
        assert w.metric_group_button.isEnabled()
        assert w._metric_group_actions["custom"].isEnabled()
        assert not w._metric_group_actions["power"].isEnabled()
        w._group_panel.delete_group()
        assert w._metric_group == "common"
        assert not w.metric_group_button.isEnabled()
        assert "No power" in w.metric_group_button.toolTip()
    finally:
        w.close()


def test_custom_metrics_follow_region_and_compare(app, tmp_path):
    from vlsi_viewer import instance_groups as ig

    design, physical, region = _region_fixture(tmp_path)
    cfg = ig.parse_metric_config({
        "metrics": [
            {"name": "INV_area", "metric_group": "custom",
             "instance_group": "INV", "compute": "area"},
            {"name": "INV_cnt", "metric_group": "custom",
             "instance_group": "INV", "compute": "count"},
        ],
        "instance_group": [{"name": "INV", "match": [{"is_inverter": True}]}],
    })
    w = MainWindow(design, physical=physical)
    try:
        w._on_groups_changed(cfg)
        assert w._metric_group == "custom"
        w._on_region_selected(region.selection)
        assert _wait_until(app, lambda: w._region is not None)
        col_area = w._region_tree.column_index("custom:INV_area")
        col_cnt = w._region_tree.column_index("custom:INV_cnt")
        assert col_area is not None and col_cnt is not None
        cols = {c.key: c for c in w._region_tree._view.columns}
        assert cols["custom:INV_area"].series.get("TOP") == pytest.approx(8.0)
        assert cols["custom:INV_cnt"].series.get("TOP") == pytest.approx(2.0)
    finally:
        w.close()

    cw = MainWindow(design, design)
    try:
        cw._on_groups_changed(cfg)
        assert cw._metric_group == "custom"
        for tree in (cw._compare.v1, cw._compare.v2):
            labels = [c.label for c in tree._view.columns]
            assert labels == ["INV_area", "INV_cnt"]
        diff_labels = [c.label for c in cw._compare.diff._view.columns]
        assert "ΔINV_area" in diff_labels and "ΔINV_area%" in diff_labels
    finally:
        cw.close()


# ---------------------------------------------------------------------------
# Instance-group highlights in the Layout map
# ---------------------------------------------------------------------------

def _group_highlight_fixture(tmp_path):
    import json
    from vlsi_viewer import instance_groups as ig
    from vlsi_viewer.metrics import build_design
    from vlsi_viewer.physical import build_physical

    cell = tmp_path / "gh_cell.json"
    cell.write_text(json.dumps({
        "BUF": {"area": 4, "size_x": 2, "size_y": 2, "is_buffer": True},
        "NAND": {"area": 4, "size_x": 2, "size_y": 2},
        "INV": {"area": 4, "size_x": 2, "size_y": 2, "is_inverter": True},
        "M1": {"area": 16, "size_x": 4, "size_y": 4, "is_macro": True},
        "TAP": {"area": 1, "size_x": 1, "size_y": 1, "is_physical_only": True},
    }))
    top = tmp_path / "gh_top.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [[0, 0], [20, 20]],
        "instances": {
            "buf": {"cell_name": "BUF", "location_x": 0, "location_y": 0,
                    "dynamic_power": 2.0},
            "nand": {"cell_name": "NAND", "location_x": 4, "location_y": 0,
                     "dynamic_power": 3.0},
            "inv": {"cell_name": "INV", "location_x": 8, "location_y": 0,
                    "dynamic_power": 4.0},
            "m": {"cell_name": "M1", "location_x": 14, "location_y": 14},
            "tap": {"cell_name": "TAP", "location_x": 12, "location_y": 0},
        },
    }))
    paths = [str(top)]
    design = build_design(paths, str(cell))
    physical = build_physical(paths, str(cell), grid_size=4.0)
    groups = [
        ig.InstanceGroupDef("B/I", ({"is_buffer": True}, {"is_inverter": True})),
        ig.InstanceGroupDef("Macro", ({"is_macro": True},)),
        ig.InstanceGroupDef("All", ()),
    ]
    return design, physical, groups


def test_layout_group_highlight_recolors_matching_cells_and_macros(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.layout_map import SHADOW_RGB, shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    _design, physical, groups = _group_highlight_fixture(tmp_path)
    bi, macro, all_logic = groups
    pixel, width, height = shadow_grid(physical.extent, physical.grid_size)
    view = LayoutView(physical)
    view._detail_timer.stop()
    base = view._shadow_pixmap()

    def at(x, y):
        return _overlay_source_colour(view, x, y, pixel, height)

    view.set_highlights([], [(bi, QColor("#ff0000")), (macro, QColor("#0000ff"))])
    assert _wait_until(app, lambda: at(1, 1) == "#ff0000")
    assert at(5, 1) is None                    # NAND stays unhighlighted
    assert at(9, 1) == "#ff0000"               # INV
    assert view._shadow_pixmap() is base
    assert len(view._highlight_macro_items) == 1
    assert view._highlight_macro_items[0].brush().color().name() == "#0000ff"

    # Later checked group wins: All (logic only) paints over B/I and macros.
    view.set_highlights([], [(bi, QColor("#ff0000")),
                             (all_logic, QColor("#00ff00"))])
    assert _wait_until(app, lambda: at(5, 1) == "#00ff00")
    assert at(1, 1) == "#00ff00"
    # Physical-only TAP is outside the logic population: not highlighted.
    assert at(12.5, 0.5) not in ("#ff0000", "#00ff00")
    assert view._highlight_macro_items[0].brush().color().name() == "#00ff00"

    view.set_highlights([], [])
    assert _wait_until(app, lambda: not view._overlay_item.isVisible())
    assert view._highlight_macro_items == []


def test_mainwindow_group_highlight_follows_panel_and_group_edits(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer import instance_groups as ig
    from vlsi_viewer.layout_map import SHADOW_RGB, shadow_grid

    design, physical, _groups = _group_highlight_fixture(tmp_path)
    cfg = ig.parse_metric_config({
        "metrics": [
            {"name": "BI_area", "metric_group": "custom",
             "instance_group": "B/I", "compute": "area"},
            {"name": "Macro_cnt", "metric_group": "custom",
             "instance_group": "Macro", "compute": "count"},
        ],
        "instance_group": [
            {"name": "B/I", "match": [
                {"is_buffer": True}, {"is_inverter": True}]},
            {"name": "Macro", "match": [{"is_macro": True}]},
        ],
    })
    w = MainWindow(design, physical=physical)
    try:
        w._layout._detail_timer.stop()
        w._group_panel.set_config(cfg)
        w._on_groups_changed(cfg)
        hp = w._highlight_panel
        assert [r.check.text() for r in hp._group_rows] == ["B/I", "Macro"]
        pixel, width, height = shadow_grid(physical.extent, physical.grid_size)

        def at(x, y):
            return _overlay_source_colour(w._layout, x, y, pixel, height)

        hp._group_rows[0].check.setChecked(True)
        assert [g.name for g, _c in w._layout._group_highlights] == ["B/I"]
        assert _wait_until(
            app, lambda: at(1, 1) == hp._group_rows[0].color.name())

        hp._group_rows[1].check.setChecked(True)
        assert [g.name for g, _c in w._layout._group_highlights] == ["B/I", "Macro"]
        assert len(w._layout._highlight_macro_items) == 1

        # Deleting the B/I group removes its row and its highlight; Macro stays.
        assert w._group_panel.delete_group() is True
        assert [g.name for g, _c in w._layout._group_highlights] == ["Macro"]
        assert [r.check.text() for r in hp._group_rows] == ["Macro"]
        assert _wait_until(app, lambda: at(1, 1) is None)
    finally:
        w.close()


def test_group_panel_default_names_follow_group_rename(app):
    from vlsi_viewer.ui_groups import GroupPanel

    panel = GroupPanel()
    panel.name_edit.setText("B/I")
    panel.condition_cards[0].bool_checks["is_buffer"].setCheckState(Qt.Checked)
    panel.compute_checks["dynamic_power"].setChecked(True)
    auto = panel.compute_names["dynamic_power"]
    assert auto.text() == "B/I_dynamic_power"
    panel.name_edit.setText("Buffers")
    assert auto.text() == "Buffers_dynamic_power"

    # A customized name is kept when the group is renamed.
    panel.compute_checks["area"].setChecked(True)
    area = panel.compute_names["area"]
    area.setText("MyArea")
    area.textEdited.emit("MyArea")  # user edit marks it customized
    panel.name_edit.setText("Buf")
    assert auto.text() == "Buf_dynamic_power"
    assert area.text() == "MyArea"
    assert panel.apply() is True
    assert {m.name for m in panel.config().metrics} == {
        "Buf_dynamic_power", "MyArea"}


def test_custom_percent_metric_compare_labels_and_gradient_range(app, tmp_path):
    from vlsi_viewer import instance_groups as ig, schema
    from vlsi_viewer.model import diff_columns

    design = _custom_group_design(tmp_path)
    cfg = ig.parse_metric_config({
        "metrics": [
            {"name": "INV_share", "metric_group": "custom",
             "instance_group": "B/I", "compute": "dynamic_ratio"},
        ],
        "instance_group": [
            {"name": "B/I", "match": [{"is_buffer": True}, {"is_inverter": True}]},
        ],
    })
    cols = diff_columns(design, design, group="custom", custom_config=cfg)
    assert [c.label for c in cols] == ["ΔINV_share", "ΔINV_share%"]
    assert cols[1].range_key == "dyn_ratio_rel"
    assert schema.gradient_range(cols[1].range_key) == (-0.5, 0.5)
    # Builtin percent labels keep their existing ΔULVT / ΔULVT% form.
    builtin = diff_columns(design, design, group="common")
    labels = [c.label for c in builtin]
    assert "ΔULVT" in labels and "ΔULVT%" in labels


# ---------------------------------------------------------------------------
# UI follow-ups: contour guard, highlight status, dock tabs
# ---------------------------------------------------------------------------

def test_contour_is_disabled_on_layout_and_hidden_on_kind_switch(app, tmp_path):
    view = _tiny_layout(tmp_path)
    msgs = []
    view.status_message.connect(msgs.append)

    view.toggle_contour("TOP")
    assert view._contour_path is None and view._contour_items == []
    assert "Layout map" in msgs[-1]

    view.set_kind("density")
    view.toggle_contour("TOP")
    _pump_events(app)
    assert len(view._contour_items) >= 1
    assert all(item.isVisible() for item in view._contour_items)

    view.set_kind("layout")
    assert all(not item.isVisible() for item in view._contour_items)
    before = len(view._contour_items)
    view.toggle_contour("TOP/u")          # ignored on Layout
    assert view._contour_path == "TOP"
    assert len(view._contour_items) == before
    assert "Layout map" in msgs[-1]

    view.set_kind("density")
    assert all(item.isVisible() for item in view._contour_items)
    view.toggle_contour("TOP")            # same path -> clears
    assert view._contour_path is None and view._contour_items == []


def test_highlight_render_signals_report_pending_then_done(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.layout_map import SHADOW_RGB, shadow_grid
    from vlsi_viewer.ui_layout import LayoutView

    pd_ = _tiny_physical(tmp_path)
    _pixel, _width, height = shadow_grid(pd_.extent, pd_.grid_size)
    view = LayoutView(pd_)
    view._detail_timer.stop()
    started, finished = [], []
    view.highlight_render_started.connect(lambda: started.append(1))
    view.highlight_render_finished.connect(lambda: finished.append(1))

    view.set_highlights([("TOP/c", QColor("#ff0000"))])
    assert len(started) == 1 and finished == []
    # Base stays up and no overlay is shown until the worker delivers.
    assert view._pix_item.pixmap().toImage().pixelColor(2, height - 3).name() == \
        QColor(*SHADOW_RGB).name()
    assert _wait_until(app, lambda: _overlay_has_colour(view, "#ff0000"))
    assert len(finished) == 1

    view.set_highlights([])
    assert len(started) == 2 and len(finished) == 1
    assert _wait_until(app, lambda: len(finished) == 2)
    assert not view._overlay_item.isVisible()

    # On a heat map no overlay render is needed: started and finished both arrive now.
    view.set_kind("density")
    view.set_highlights([("TOP/c", QColor("#0000ff"))])
    assert len(started) == 3 and len(finished) == 3


def test_mainwindow_highlight_status_and_dehighlight_all(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer import instance_groups as ig

    design, physical, _region = _region_fixture(tmp_path)
    cfg = ig.parse_metric_config({
        "metrics": [{"name": "INV_area", "metric_group": "custom",
                     "instance_group": "INV", "compute": "area"}],
        "instance_group": [{"name": "INV", "match": [{"is_inverter": True}]}],
    })
    w = MainWindow(design, physical=physical)
    try:
        w._group_panel.set_config(cfg)
        w._on_groups_changed(cfg)
        hp = w._highlight_panel
        hp._group_rows[0].check.setChecked(True)
        assert w.statusBar().currentMessage() == "Rendering highlight…"
        assert hp.status_label.text() == "Rendering highlight…"
        assert _wait_until(app, lambda: w.statusBar().currentMessage()
                           == "Highlight applied: 1 group")
        assert hp.status_label.text() == "Highlight applied: 1 group"

        hp.highlight_path("TOP", QColor("red"))
        assert w.statusBar().currentMessage() == "Rendering highlight…"
        assert _wait_until(app, lambda: "1 hierarchy" in w.statusBar().currentMessage()
                           and "1 group" in w.statusBar().currentMessage())
        assert w.statusBar().currentMessage().startswith("Highlight applied: ")

        assert hp.dehighlight_all() is True
        assert w.statusBar().currentMessage() == "Clearing highlight…"
        assert _wait_until(app, lambda: w.statusBar().currentMessage()
                           == "Highlight cleared")
        assert hp.status_label.text() == "Highlight cleared"
        assert w._layout._highlights == [] and w._layout._group_highlights == []
    finally:
        w.close()


def test_toolbar_dock_buttons_raise_open_tabs_and_toggle_active(app, tmp_path):
    from PyQt5.QtWidgets import QTabBar, QToolBar

    design, physical, _region = _region_fixture(tmp_path)
    w = MainWindow(design, physical=physical)
    w.show()
    app.processEvents()
    try:
        toolbar = w.findChildren(QToolBar)[0]
        groups = next(a for a in toolbar.actions() if a.text() == "Groups")
        hilite = next(a for a in toolbar.actions() if a.text() == "Highlight")

        def active_tab():
            for bar in w.findChildren(QTabBar):
                titles = [bar.tabText(i) for i in range(bar.count())]
                if "Instance Groups" in titles or "Hierarchy Highlight" in titles:
                    return titles[bar.currentIndex()] if bar.count() else None
            return None

        groups.trigger()
        app.processEvents()
        assert not w._group_dock.isHidden() and active_tab() == "Instance Groups"

        hilite.trigger()
        app.processEvents()
        assert not w._highlight_dock.isHidden()
        assert active_tab() == "Hierarchy Highlight"

        # Clicking Groups while it is an open background tab raises it, not closes it.
        groups.trigger()
        app.processEvents()
        assert not w._group_dock.isHidden()
        assert active_tab() == "Instance Groups"

        # Clicking the active dock's button still closes it.
        groups.trigger()
        app.processEvents()
        assert w._group_dock.isHidden()
        assert active_tab() == "Hierarchy Highlight"
    finally:
        w.close()


# ---------------------------------------------------------------------------
# GroupPanel follow-ups: folding, match counts, power availability
# ---------------------------------------------------------------------------

POWER_COMPUTES = (
    "dynamic_power", "leakage_power", "total_power",
    "dynamic_ratio", "leakage_ratio", "total_ratio",
)


def test_condition_card_can_be_collapsed_without_losing_constraints(app):
    from vlsi_viewer.ui_groups import GroupPanel

    panel = GroupPanel()
    panel.show()
    app.processEvents()
    panel.name_edit.setText("G")
    card = panel.condition_cards[0]
    assert not card.is_collapsed() and not card.body.isHidden()
    card.bool_checks["is_buffer"].setCheckState(Qt.Checked)
    card.text_edits["cell_name"].setText("^BUF")
    card.collapse_btn.click()
    assert card.is_collapsed() and card.body.isHidden()
    assert "Expand" in card.collapse_btn.toolTip()

    panel.add_condition()
    panel.condition_cards[1].bool_checks["is_inverter"].setCheckState(Qt.Checked)
    panel.condition_cards[1].set_collapsed(True)
    panel.compute_checks["count"].setChecked(True)
    assert panel.apply() is True
    assert panel.config().group("G").match == (
        {"cell_name": {"regex": "^BUF"}, "is_buffer": True},
        {"is_inverter": True},
    )
    # Reloaded cards start expanded; Remove still works on a collapsed card.
    assert all(not c.is_collapsed() for c in panel.condition_cards)
    panel.condition_cards[0].set_collapsed(True)
    panel.condition_cards[0].remove_btn.click()
    assert len(panel.condition_cards) == 1


def test_group_panel_shows_match_counts_without_reloading_editor(app):
    from vlsi_viewer.ui_groups import GroupPanel

    panel = GroupPanel()
    panel.set_config(_custom_config())
    assert panel.match_label.text() == "Matches: —"
    panel.set_match_counts({"B/I": 31900})
    assert "31,900 matched" in panel.group_list.item(0).text()
    assert panel.match_label.text() == "Matches: 31,900 instances"

    # Counts arrive without touching an in-progress editor value.
    panel.name_edit.setText("draft edit")
    panel.set_match_counts({"B/I": 1234})
    assert panel.name_edit.text() == "draft edit"
    assert panel.match_label.text() == "Matches: 1,234 instances"
    assert "1,234 matched" in panel.group_list.item(0).text()

    panel.new_group()
    assert panel.match_label.text() == "Matches: apply to count"


def test_group_match_count_in_mainwindow_and_zero_matches(app, tmp_path):
    design = _custom_group_design(tmp_path)
    w = MainWindow(design)
    try:
        panel = w._group_panel
        _edit_bi_group(panel)
        assert panel.apply() is True
        assert panel.match_label.text() == "Matches: 2 instances"
        assert "2 matched" in panel.group_list.item(0).text()

        # Remove the inverter condition -> only u_buf matches.
        panel.condition_cards[1].remove_btn.click()
        # is_buffer is still true in condition 1; Remove button is text based.
        assert len(panel.condition_cards) == 1
        assert panel.apply() is True
        assert panel.match_label.text() == "Matches: 1 instances"
        assert "1 matched" in panel.group_list.item(0).text()

        panel.new_group()
        panel.name_edit.setText("None")
        panel.condition_cards[0].text_edits["cell_name"].setText("^NOPE$")
        panel.compute_checks["count"].setChecked(True)
        assert panel.apply() is True
        assert panel.match_label.text() == "Matches: 0 instances"
        assert "0 matched" in panel.group_list.item(1).text()
    finally:
        w.close()


def test_group_panel_disables_power_computations_without_power(app, tmp_path):
    import json
    from vlsi_viewer import instance_groups as ig
    from vlsi_viewer.ui_groups import GroupPanel

    panel = GroupPanel()
    panel.set_power_available(False)
    for compute in POWER_COMPUTES:
        chk = panel.compute_checks[compute]
        assert not chk.isEnabled()
        assert "No power data" in chk.toolTip()
    for compute in set(ig.COMPUTES) - set(POWER_COMPUTES):
        assert panel.compute_checks[compute].isEnabled()

    cfg = ig.parse_metric_config({
        "metrics": [{"name": "INV_area", "metric_group": "custom",
                     "instance_group": "INV", "compute": "area"}],
        "instance_group": [{"name": "INV", "match": [{"is_inverter": True}]}],
    })
    panel.set_config(cfg)
    power_file = tmp_path / "power.json"
    power_file.write_text(json.dumps({
        "metrics": [{"name": "INV_dyn", "metric_group": "custom",
                     "instance_group": "INV", "compute": "dynamic_power"}],
        "instance_group": [{"name": "INV", "match": [{"is_inverter": True}]}],
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="power"):
        panel.load_from(power_file)
    assert panel.config() == cfg

    panel.set_power_available(True)
    for compute in POWER_COMPUTES:
        assert panel.compute_checks[compute].isEnabled()
        assert panel.compute_checks[compute].toolTip() == ""


def test_mainwindow_power_computations_follow_design_power_data(app, tmp_path):
    from vlsi_viewer import instance_groups as ig

    design, physical, _region = _region_fixture(tmp_path)
    assert not design.has_power
    w = MainWindow(design, physical=physical)
    try:
        for compute in POWER_COMPUTES:
            assert not w._group_panel.compute_checks[compute].isEnabled()
            assert "No power data" in w._group_panel.compute_checks[compute].toolTip()
        assert w._group_panel.compute_checks["area"].isEnabled()
        cfg = ig.parse_metric_config({
            "metrics": [{"name": "INV_dyn", "metric_group": "custom",
                         "instance_group": "INV", "compute": "dynamic_power"}],
            "instance_group": [{"name": "INV", "match": [{"is_inverter": True}]}],
        })
        # Even a direct config cannot sneak a power metric past the window guard.
        w._on_groups_changed(cfg)
        assert w._custom_config.metrics == ()
        assert "Power data" in w.statusBar().currentMessage()
    finally:
        w.close()

    powered = _custom_group_design(tmp_path)
    w2 = MainWindow(powered)
    try:
        for compute in ig.COMPUTES:
            assert w2._group_panel.compute_checks[compute].isEnabled()
    finally:
        w2.close()


# ---------------------------------------------------------------------------
# GUI controls & command bar enhancement
# ---------------------------------------------------------------------------

def test_window_title_shows_top_names(app, design, tmp_path):
    from types import SimpleNamespace
    from vlsi_viewer.metrics import build_design

    w = MainWindow(design)
    try:
        assert w.windowTitle() == "VLSI Design Browser — TOP"
    finally:
        w.close()

    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    try:
        assert w.windowTitle() == "VLSI Design Browser — TOP"
    finally:
        w.close()

    w = MainWindow()
    try:
        assert w.windowTitle() == "VLSI Design Browser"
    finally:
        w.close()

    other = build_design(
        [{"top_name": "OTHER", "instances": {"x": {"cell_name": "C"}}}],
        {"C": {"area": 1.0}})
    w = MainWindow(design, other)
    try:
        assert w.windowTitle() == "VLSI Design Browser — TOP ↔ OTHER"
    finally:
        w.close()
    w = MainWindow(design, design)
    try:
        assert w.windowTitle() == "VLSI Design Browser — TOP"
    finally:
        w.close()

    stub = MainWindow.__new__(MainWindow)
    stub._metal = SimpleNamespace(top_name="DIE")
    stub._physical = stub._design1 = stub._design2 = None
    assert stub._window_title() == "VLSI Design Browser — DIE"
    stub._metal = None
    stub._design1 = SimpleNamespace(roots=["A", "B"])
    assert stub._window_title() == "VLSI Design Browser — A +1"


def test_toolbar_search_and_control_affordances(app, design):
    from PyQt5.QtGui import QKeySequence
    from PyQt5.QtWidgets import QFrame, QToolBar, QToolButton

    w = MainWindow(design)
    w.show()
    w.activateWindow()
    app.processEvents()
    try:
        assert w.search_edit.isClearButtonEnabled()
        assert w.search_edit.toolTip() == "Search hierarchy (Ctrl+F)"
        assert w._find_shortcut.key() == QKeySequence.Find
        w.search_edit.setText("UNIT")
        w._focus_search()
        app.processEvents()
        assert w.search_edit.text() == "UNIT"
        assert w.search_edit.focusPolicy() != Qt.NoFocus
        assert w.mode_combo.toolTip() == "Search matching mode"
        assert not w.find_btn.icon().isNull()

        assert isinstance(w.macro_check, QToolButton)
        assert w.macro_check.isCheckable()
        assert not w.macro_check.icon().isNull()
        assert "macro" in w.macro_check.toolTip().lower()
        assert w.min_label.text() == "Min inst."
        assert "Minimum" in w.min_spin.toolTip()

        assert w.metrics_button.text() == "Columns"
        assert "column" in w.metrics_button.toolTip().lower()
        assert not w.metrics_button.icon().isNull()
        assert w.metric_group_button.text() == "Metrics: Common"
        assert not w.metric_group_button.icon().isNull()

        toolbar = w.findChildren(QToolBar)[0]
        assert toolbar.objectName() == "main_toolbar"
        assert toolbar.toolButtonStyle() == Qt.ToolButtonTextBesideIcon
        groups = w.findChildren(QFrame, "toolGroup")
        assert len(groups) >= 3
    finally:
        w.close()


def test_map_header_and_ruler_mode_state(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView

    view = LayoutView(_tiny_physical(tmp_path))
    assert view._map_header is not None
    assert view._map_header.objectName() == "mapHeader"
    assert not view.fit_btn.icon().isNull()
    assert view.type_combo.toolTip()
    assert not view.ruler_mode_combo.isEnabled()
    assert "Enable Ruler" in view.ruler_mode_combo.toolTip()
    view.ruler_btn.click()
    app.processEvents()
    assert view.ruler_mode_combo.isEnabled()
    assert view.ruler_mode_combo.toolTip() == "Ruler mode"
    view.ruler_btn.click()
    app.processEvents()
    assert not view.ruler_mode_combo.isEnabled()


def test_dock_buttons_use_style_variants_and_icons(app):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.ui_groups import GroupPanel
    from vlsi_viewer.ui_highlight import HighlightPanel

    gp = GroupPanel()
    assert gp.apply_btn.property("variant") == "primary"
    assert gp.delete_btn.property("variant") == "danger"
    assert gp.revert_btn.property("variant") == "quiet"
    for btn in (gp.new_btn, gp.delete_btn, gp.add_condition_btn,
                gp.apply_btn, gp.load_btn, gp.dump_btn):
        assert not btn.icon().isNull()
    assert gp.match_label.property("role") == "status"

    hp = HighlightPanel("TOP")
    assert hp.dehighlight_btn.property("variant") == "danger"
    assert hp.status_label.property("role") == "status"
    hp.highlight_path("TOP/UNIT2", QColor("#ff0000"))
    row = hp._rows[0]
    assert not row.remove.icon().isNull()
    assert row.remove.text() == ""


def test_reenabling_same_group_highlight_is_immediate_and_updates_status(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer import instance_groups as ig

    design, physical, _region = _region_fixture(tmp_path)
    cfg = ig.parse_metric_config({
        "metrics": [{"name": "INV_area", "metric_group": "custom",
                     "instance_group": "INV", "compute": "area"}],
        "instance_group": [{"name": "INV", "match": [{"is_inverter": True}]}],
    })
    w = MainWindow(design, physical=physical)
    try:
        w._group_panel.set_config(cfg)
        w._on_groups_changed(cfg)
        hp = w._highlight_panel
        row = hp._group_rows[0]
        row.check.setChecked(True)
        assert _wait_until(app, lambda: w.statusBar().currentMessage()
                           == "Highlight applied: 1 group")
        calls = []
        original = w._layout._overlay_worker.request

        def request(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)

        w._layout._overlay_worker.request = request
        row.check.setChecked(False)
        assert _wait_until(app, lambda: w.statusBar().currentMessage()
                           == "Highlight cleared")
        calls.clear()
        row.check.setChecked(True)
        assert calls == []                     # cached config, no rendering
        assert w.statusBar().currentMessage() == "Highlight applied: 1 group"
        assert hp.status_label.text() == "Highlight applied: 1 group"
    finally:
        w.close()
