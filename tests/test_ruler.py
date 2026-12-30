"""Ruler tool: state machine, geometry, overlays, and layout integration (offscreen)."""
import math
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt5.QtCore import QPointF, QRect, QRectF, Qt
from PyQt5.QtGui import QColor, QKeySequence, QPainterPath
from PyQt5.QtWidgets import (
    QApplication, QGraphicsEllipseItem, QGraphicsItem, QGraphicsLineItem,
    QGraphicsPathItem, QGraphicsScene, QGraphicsSimpleTextItem, QToolBar,
    QToolButton,
)

from vlsi_viewer.ruler import (
    RULER_COLOR, RulerTool, _euclidean_ticks, _fmt, _interior_multiples,
    _manhattan_ticks, _nice_step,
)
from vlsi_viewer.ui_layout import LayoutView


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _tool(mode="manhattan"):
    scene = QGraphicsScene()
    tool = RulerTool(scene)
    tool.set_active(True)
    tool.set_mode(mode)
    return tool, scene


def _finish(tool, a, b):
    tool.on_click(QPointF(*a))
    tool.on_move(QPointF(*b))
    tool.on_click(QPointF(*b))


def _items(tool):
    return [item for group in tool._completed for item in group]


def _main(group):
    return group[0]


def _ticks(group):
    return group[1]


def _labels(group):
    return [i for i in group if isinstance(i, QGraphicsSimpleTextItem)]


def _path_segments(path):
    """QPainterPath moveTo/lineTo pairs -> [((x1,y1), (x2,y2)), ...]."""
    out, start = [], None
    for i in range(path.elementCount()):
        e = path.elementAt(i)
        if e.type == QPainterPath.MoveToElement:
            start = (e.x, e.y)
        else:
            out.append((start, (e.x, e.y)))
            start = None
    return out


def _mid(segment):
    (x1, y1), (x2, y2) = segment
    return ((x1 + x2) / 2, (y1 + y2) / 2)


def _seg_len(segment):
    (x1, y1), (x2, y2) = segment
    return math.hypot(x2 - x1, y2 - y1)


def test_manhattan_click_move_click_draws_l_path_and_labels(app):
    tool, _scene = _tool()
    _finish(tool, (2, 17), (12, 12))

    assert len(tool._completed) == 1
    group = tool._completed[0]
    path_item = _main(group)
    assert isinstance(path_item, QGraphicsPathItem)
    assert isinstance(_ticks(group), QGraphicsPathItem)
    assert _ticks(group).path().elementCount() == 30

    path = path_item.path()
    points = [(path.elementAt(i).x, path.elementAt(i).y) for i in range(path.elementCount())]
    assert points == [(2.0, 17.0), (12.0, 17.0), (12.0, 12.0)]

    labels = _labels(group)
    assert {l.text() for l in labels} == \
        {"ΔX = 10.000", "ΔY = 5.000", "total = 15.000"}
    [total] = [l for l in labels if l.text().startswith("total = ")]
    assert total.pos() == QPointF(12, 12)
    assert tool._draft == [] and tool._anchor is None


def test_euclidean_draws_line_and_distance(app):
    tool, _scene = _tool("euclidean")
    _finish(tool, (0, 20), (3, 16))

    group = tool._completed[0]
    line = _main(group)
    assert isinstance(line, QGraphicsLineItem)
    assert (line.line().x1(), line.line().y1(),
            line.line().x2(), line.line().y2()) == (0.0, 20.0, 3.0, 16.0)
    assert isinstance(_ticks(group), QGraphicsPathItem)
    assert _ticks(group).path().elementCount() == 22
    [label] = _labels(group)
    assert label.text() == "d = 5.000"


def test_circle_draws_ellipse_radius_line_and_radius_ticks(app):
    tool, _scene = _tool("circle")
    _finish(tool, (2, 18), (5, 18))

    group = tool._completed[0]
    ellipse = _main(group)
    assert isinstance(ellipse, QGraphicsEllipseItem)
    r = ellipse.rect()
    assert (r.x(), r.y(), r.width(), r.height()) == (-1.0, 15.0, 6.0, 6.0)

    assert isinstance(_ticks(group), QGraphicsPathItem)
    assert _ticks(group).path().elementCount() == 32

    [radius] = [i for i in group if isinstance(i, QGraphicsLineItem)]
    assert (radius.line().x1(), radius.line().y1(),
            radius.line().x2(), radius.line().y2()) == (2.0, 18.0, 5.0, 18.0)

    [label] = _labels(group)
    assert label.text() == "r = 3.000"
    assert label.pos() == QPointF(3.5, 18.0)


def test_multiple_completed_rulers_persist(app):
    tool, scene = _tool()
    _finish(tool, (0, 0), (3, 4))
    _finish(tool, (10, 10), (13, 14))

    assert len(tool._completed) == 2
    items = _items(tool)
    assert len(items) == 10       # 2 x [main + ticks + three labels]
    assert all(item.scene() is scene for item in items)


def test_deactivating_clears_draft_and_completed(app):
    tool, _scene = _tool()
    _finish(tool, (0, 0), (3, 4))
    tool.on_click(QPointF(5, 5))          # start a second ruler
    items = _items(tool) + list(tool._draft)
    assert items

    tool.set_active(False)
    assert tool._draft == [] and tool._completed == []
    assert tool._anchor is None
    assert all(item.scene() is None for item in items)


def test_switching_mode_cancels_the_draft_but_keeps_finished_rulers(app):
    tool, _scene = _tool()
    _finish(tool, (0, 0), (3, 4))
    tool.on_click(QPointF(5, 5))          # draft under Manhattan
    draft = list(tool._draft)

    tool.set_mode("circle")
    assert tool._draft == [] and tool._anchor is None
    assert all(item.scene() is None for item in draft)
    assert len(tool._completed) == 1
    assert tool._mode == "circle"

    _finish(tool, (0, 0), (2, 0))
    assert any(isinstance(i, QGraphicsEllipseItem) for i in tool._completed[-1])


@pytest.mark.parametrize("mode,texts", [
    ("manhattan", {"ΔX = 0.000", "ΔY = 0.000", "total = 0.000"}),
    ("euclidean", {"d = 0.000"}),
    ("circle", {"r = 0.000"}),
])
def test_second_click_at_the_anchor_finishes_a_zero_ruler(app, mode, texts):
    tool, _scene = _tool(mode)
    _finish(tool, (5, 5), (5, 5))

    assert len(tool._completed) == 1
    group = tool._completed[0]
    assert _ticks(group).path().isEmpty()
    assert {l.text() for l in _labels(group)} == texts


@pytest.mark.parametrize("mode,main_type,n_labels", [
    ("manhattan", QGraphicsPathItem, 3),
    ("euclidean", QGraphicsLineItem, 1),
    ("circle", QGraphicsEllipseItem, 1),
])
def test_group_order_is_main_ticks_then_labels(app, mode, main_type, n_labels):
    tool, _scene = _tool(mode)
    _finish(tool, (2, 17), (12, 12))

    group = tool._completed[0]
    assert isinstance(group[0], main_type)
    assert isinstance(group[1], QGraphicsPathItem)
    assert len(_labels(group)) == n_labels
    assert all(isinstance(i, QGraphicsSimpleTextItem) for i in group[-n_labels:])
    if mode == "circle":
        assert any(isinstance(i, QGraphicsLineItem) for i in group)


def test_draft_labels_and_ticks_update_on_move(app):
    tool, _scene = _tool("euclidean")
    tool.on_click(QPointF(0, 0))
    [label] = _labels(tool._draft)
    assert label.text() == "d = 0.000"
    assert _ticks(tool._draft).path().isEmpty()

    tool.on_move(QPointF(0, 10))
    [label] = _labels(tool._draft)
    assert label.text() == "d = 10.000"
    assert _ticks(tool._draft).path().elementCount() == 22

    tool.on_move(QPointF(0, 7))
    [label] = _labels(tool._draft)
    assert label.text() == "d = 7.000"
    # 7 microns rounds to a 0.5 step: 13 interior ticks + 2 caps.
    assert _ticks(tool._draft).path().elementCount() == 30


def test_every_item_is_top_layer_yellow_and_mouse_transparent(app):
    tool, _scene = _tool()
    _finish(tool, (2, 17), (12, 12))

    for item in _items(tool):
        assert item.acceptedMouseButtons() == Qt.NoButton
        if isinstance(item, (QGraphicsLineItem, QGraphicsPathItem, QGraphicsEllipseItem)):
            assert item.zValue() == 40
            assert item.pen().color() == RULER_COLOR
            assert item.pen().isCosmetic()
        else:
            assert item.zValue() == 41
            assert item.brush().color() == RULER_COLOR
            assert item.flags() & QGraphicsItem.ItemIgnoresTransformations


@pytest.mark.parametrize("value,text", [
    (10, "10.000"),
    (5, "5.000"),
    (123, "123.000"),
    (0.1234, "0.123"),
    (0.01234, "0.012"),
    (1, "1.000"),
    (0.1, "0.100"),
    (0, "0.000"),
    (9.999, "9.999"),
    (99.99, "99.990"),
    (1234, "1234.000"),
    (9999, "9999.000"),
])
def test_fmt_is_three_decimal_places_without_a_unit(value, text):
    assert _fmt(value) == text


@pytest.mark.parametrize("length,step", [
    (0, 0.0),
    (-5, 0.0),
    (1, 0.1),
    (5, 0.5),
    (23, 2.0),
    (50, 5.0),
    (95, 10.0),
    (100, 10.0),
    (5000, 500.0),
    (0.05, 0.005),
])
def test_nice_step_is_1_2_5_times_a_power_of_ten(length, step):
    assert _nice_step(length) == pytest.approx(step)


@pytest.mark.parametrize("length", [0.13, 1, 5, 23, 99, 105, 620, 5000, 123456])
def test_nice_step_keeps_a_readable_tick_density(length):
    step = _nice_step(length)
    assert step > 0
    assert 6 <= length / step < 15 + 1e-9


def test_interior_multiples_stay_strictly_inside():
    assert _interior_multiples(10, 1) == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert _interior_multiples(10, 2) == [2, 4, 6, 8]
    assert _interior_multiples(10, 5) == [5]
    assert _interior_multiples(10, 10) == []
    assert _interior_multiples(0, 1) == ()
    assert _interior_multiples(10, 0) == ()


def test_manhattan_ticks_are_perpendicular_with_strong_end_caps():
    segments = _path_segments(_manhattan_ticks(2, 17, 12, 12))
    assert len(segments) == 15

    horizontal_leg_ticks = segments[:9]
    vertical_leg_ticks = segments[9:13]
    cap_a, cap_b = segments[13:]

    for seg in horizontal_leg_ticks:
        assert seg[0][0] == pytest.approx(seg[1][0])          # vertical tick
        assert _mid(seg)[1] == pytest.approx(17)
    assert [m for m, _y in (_mid(seg) for seg in horizontal_leg_ticks)] == \
        pytest.approx([3, 4, 5, 6, 7, 8, 9, 10, 11])

    for seg in vertical_leg_ticks:
        assert seg[0][1] == pytest.approx(seg[1][1])          # horizontal tick
        assert _mid(seg)[0] == pytest.approx(12)
    assert sorted(y for _x, y in (_mid(seg) for seg in vertical_leg_ticks)) == \
        pytest.approx([13, 14, 15, 16])

    assert _mid(cap_a) == pytest.approx((2, 17))
    assert cap_a[0][0] == pytest.approx(cap_a[1][0])          # perpendicular to dx
    assert _mid(cap_b) == pytest.approx((12, 12))
    assert cap_b[0][1] == pytest.approx(cap_b[1][1])          # perpendicular to dy
    assert _seg_len(cap_a) == pytest.approx(0.30)
    assert _seg_len(cap_b) == pytest.approx(0.30)
    assert _seg_len(horizontal_leg_ticks[0]) == pytest.approx(0.15)


@pytest.mark.parametrize("a,b", [((0, 0), (10, 0)), ((0, 0), (0, 10))])
def test_manhattan_single_axis_ticks(a, b):
    segments = _path_segments(_manhattan_ticks(*a, *b))
    assert len(segments) == 11
    for seg in segments[:-2]:
        if a[1] == b[1]:
            assert seg[0][0] == pytest.approx(seg[1][0])      # vertical ticks
        else:
            assert seg[0][1] == pytest.approx(seg[1][1])      # horizontal ticks
    assert _mid(segments[-2]) == pytest.approx(a)
    assert _mid(segments[-1]) == pytest.approx(b)


def test_euclidean_ticks_are_perpendicular_with_end_caps():
    segments = _path_segments(_euclidean_ticks(0, 20, 3, 16))
    assert len(segments) == 11
    ux, uy = 0.6, -0.8

    for seg in segments[:-2]:
        dx = seg[1][0] - seg[0][0]
        dy = seg[1][1] - seg[0][1]
        assert dx * ux + dy * uy == pytest.approx(0)          # perpendicular
        mx, my = _mid(seg)
        assert mx * uy - (my - 20) * ux == pytest.approx(0)   # centroid on AB

    assert _mid(segments[-2]) == pytest.approx((0, 20))
    assert _mid(segments[-1]) == pytest.approx((3, 16))
    assert _seg_len(segments[-2]) == pytest.approx(0.15)      # 0.30 * step 0.5
    assert _seg_len(segments[0]) == pytest.approx(0.075)      # 0.15 * step 0.5


def test_radius_line_ticks_are_perpendicular_and_on_the_radius():
    segments = _path_segments(_euclidean_ticks(2, 18, 5, 18))
    assert len(segments) == 16                 # 14 interior + 2 caps
    for seg in segments:
        assert seg[0][0] == pytest.approx(seg[1][0])          # vertical tick
        assert _mid(seg)[1] == pytest.approx(18)              # on the radius line
        assert 2 <= _mid(seg)[0] <= 5
    assert _seg_len(segments[0]) == pytest.approx(0.03)       # minor: 0.15 * step 0.2
    assert _seg_len(segments[-1]) == pytest.approx(0.06)      # cap: 0.30 * step 0.2


def test_zero_length_rulers_have_no_ticks():
    assert _manhattan_ticks(5, 5, 5, 5).isEmpty()
    assert _euclidean_ticks(5, 5, 5, 5).isEmpty()


# -- LayoutView integration -------------------------------------------------

def _tiny_physical(tmp_path):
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
    return build_physical([str(top)], str(cell), grid_size=4.0)


def _vp_for_scene(view, x, y):
    return view._view.mapFromScene(QPointF(x, y))


def test_ruler_button_activates_and_dropdown_selects_mode(app, tmp_path):
    view = LayoutView(_tiny_physical(tmp_path))
    assert isinstance(view.ruler_btn, QToolButton)
    assert view.ruler_btn.isCheckable()
    assert [view.ruler_mode_combo.itemText(i) for i in range(3)] == \
        ["Manhattan", "Euclidean", "Circle"]
    assert [view.ruler_mode_combo.itemData(i) for i in range(3)] == \
        ["manhattan", "euclidean", "circle"]

    view.ruler_btn.setChecked(True)
    assert view.ruler_active and view._ruler.active
    view.ruler_mode_combo.setCurrentIndex(2)
    assert view._ruler._mode == "circle"
    view.ruler_btn.setChecked(False)
    assert not view.ruler_active and not view._ruler.active


def test_k_shortcut_is_view_scoped_and_toggles_the_button(app, tmp_path):
    view = LayoutView(_tiny_physical(tmp_path))
    shortcut = view._ruler_key
    assert shortcut.parent() is view._view
    assert shortcut.context() == Qt.WidgetWithChildrenShortcut
    assert shortcut.key() == QKeySequence(Qt.Key_K)

    shortcut.activated.emit()
    assert view.ruler_btn.isChecked() and view.ruler_active
    shortcut.activated.emit()
    assert not view.ruler_btn.isChecked() and not view.ruler_active


def test_click_move_click_through_the_view_reaches_the_tool(app, tmp_path):
    view = LayoutView(_tiny_physical(tmp_path))
    view.resize(600, 400)
    view.show()
    app.processEvents()
    try:
        _click_move_click_through_the_view(app, view)
    finally:
        view.close()


def _click_move_click_through_the_view(app, view):
    view.ruler_btn.setChecked(True)
    view._view.sigSelectPos.emit(_vp_for_scene(view, 2, 17))
    view._view.sigSceneMouseMoved.emit(QPointF(12, 12))
    view._view.sigSelectPos.emit(_vp_for_scene(view, 12, 12))

    assert len(view._ruler._completed) == 1
    texts = [i.text() for i in view._ruler._completed[0]
             if isinstance(i, QGraphicsSimpleTextItem)]
    dx = next(t for t in texts if t.startswith("ΔX = "))
    dy = next(t for t in texts if t.startswith("ΔY = "))
    assert any(t.startswith("total = ") for t in texts)
    # The viewport round-trip quantizes to pixels; exact geometry is covered above.
    assert float(dx.split("= ")[1]) == pytest.approx(10.0, abs=1.0)
    assert float(dy.split("= ")[1]) == pytest.approx(5.0, abs=1.0)


def test_region_selection_is_suppressed_while_the_ruler_is_active(app, tmp_path):
    view = LayoutView(_tiny_physical(tmp_path))
    got = []
    view.region_selected.connect(got.append)
    p = _vp_for_scene(view, 1.5, 1.5)

    view.ruler_btn.setChecked(True)
    view._view.sigSelectPos.emit(p)
    view._on_select_dragged(QRect(p, p))
    assert got == []
    assert view._sel_item is None and view._rubber_item is None

    view.ruler_btn.setChecked(False)
    p0 = _vp_for_scene(view, 0.5, 19.5)
    p1 = _vp_for_scene(view, 5.5, 14.5)
    view._on_select_area(QRect(p0, p1).normalized())
    assert got and got[-1] is not None
    assert view._sel_item is not None


def test_rulers_survive_refresh_and_do_not_change_the_fit_rect(app, tmp_path):
    view = LayoutView(_tiny_physical(tmp_path))
    view.ruler_btn.setChecked(True)
    view._ruler.on_click(QPointF(30, 30))
    view._ruler.on_move(QPointF(40, 40))
    view._ruler.on_click(QPointF(40, 40))
    assert len(view._ruler._completed) == 1

    view.refresh()
    assert all(item.scene() is view._view.scene()
               for group in view._ruler._completed for item in group)
    assert view._view.boundingRect == QRectF(0, 0, 20, 20)
    view._fit()
    assert view._view.boundingRect == QRectF(0, 0, 20, 20)


def test_non_selectable_view_supports_the_ruler(app, tmp_path):
    view = LayoutView(_tiny_physical(tmp_path), external_controls=True, selectable=False)
    view.ruler_btn.setChecked(True)
    view._view.sigSelectPos.emit(_vp_for_scene(view, 2, 17))
    view._view.sigSelectPos.emit(_vp_for_scene(view, 12, 12))
    assert len(view._ruler._completed) == 1


def test_clear_rulers_leaves_the_mode_active(app, tmp_path):
    view = LayoutView(_tiny_physical(tmp_path))
    view.ruler_btn.setChecked(True)
    view._ruler.on_click(QPointF(0, 0))
    view._ruler.on_click(QPointF(3, 4))
    view.clear_rulers()

    assert view._ruler._completed == [] and view._ruler._draft == []
    assert view.ruler_active and view.ruler_btn.isChecked()


# -- MainWindow wiring ------------------------------------------------------

def test_physical_toolbar_has_the_ruler_controls(app, design, tmp_path):
    from vlsi_viewer.ui_main import MainWindow

    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    try:
        from PyQt5.QtWidgets import QToolBar
        capsule = w._layout.ruler_btn.parent()
        assert w._layout.ruler_mode_combo.parent() is capsule
        parent = capsule.parent()
        while parent is not None and not isinstance(parent, QToolBar):
            parent = parent.parent()
        assert isinstance(parent, QToolBar)
    finally:
        w.close()


def test_single_and_compare_toolbars_have_no_ruler_controls(app, design):
    from vlsi_viewer.ui_main import MainWindow

    for args in ((design,), (design, design)):
        w = MainWindow(*args, threshold=0)
        try:
            assert w._layout is None
            assert not any(b.text() == "Ruler" for b in w.findChildren(QToolButton))
        finally:
            w.close()


def test_escape_clears_rulers_but_keeps_ruler_mode_on(app, design, tmp_path):
    from vlsi_viewer.ui_main import MainWindow

    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    try:
        w._layout.ruler_btn.setChecked(True)
        w._layout._ruler.on_click(QPointF(0, 0))
        w._layout._ruler.on_click(QPointF(3, 4))
        assert len(w._layout._ruler._completed) == 1

        w._on_escape()
        assert w._layout._ruler._completed == []
        assert w._layout.ruler_active and w._layout.ruler_btn.isChecked()
    finally:
        w.close()


def test_escape_still_clears_a_region_when_the_ruler_is_off(app, design, tmp_path):
    from vlsi_viewer.ui_main import MainWindow

    w = MainWindow(design, physical=_tiny_physical(tmp_path))
    try:
        got = []
        w._layout.region_selected.connect(got.append)
        p0 = _vp_for_scene(w._layout, 0.5, 19.5)
        p1 = _vp_for_scene(w._layout, 5.5, 14.5)
        w._layout._on_select_area(QRect(p0, p1).normalized())
        assert w._layout._sel_item is not None

        w._on_escape()
        assert w._layout._sel_item is None
        assert got[-1] is None
    finally:
        w.close()


# -- Manhattan border snapping, ruler colour ---------------------------------

def _snap_tool(mode="manhattan"):
    tool, scene = _tool(mode)
    tool.set_snap_edges(
        [(10.0, 0.0, 20.0), (30.0, 0.0, 5.0)],
        [(20.0, 0.0, 10.0), (40.0, 10.0, 30.0)],
    )
    return tool, scene


def test_manhattan_snap_point_axes_corner_and_tolerance(app):
    tool, _scene = _snap_tool()
    pt, snapped = tool.snap_point(QPointF(9.5, 12.0), 1.0)
    assert snapped and (pt.x(), pt.y()) == (10.0, 12.0)        # vertical edge

    pt, snapped = tool.snap_point(QPointF(5.0, 19.3), 1.0)
    assert snapped and (pt.x(), pt.y()) == (5.0, 20.0)       # horizontal edge

    pt, snapped = tool.snap_point(QPointF(9.4, 19.4), 1.0)
    assert snapped and (pt.x(), pt.y()) == (10.0, 20.0)      # corner: both axes

    pt, snapped = tool.snap_point(QPointF(8.0, 17.0), 1.0)
    assert not snapped and (pt.x(), pt.y()) == (8.0, 17.0)
    # Outside the edge span even though the X distance is small.
    pt, snapped = tool.snap_point(QPointF(9.5, 30.0), 1.0)
    assert not snapped
    # Zero tolerance disables snapping.
    assert tool.snap_point(QPointF(9.5, 12.0), 0.0) == (QPointF(9.5, 12.0), False)


def test_snapping_is_limited_to_manhattan_mode(app):
    for mode in ("euclidean", "circle"):
        tool, _scene = _snap_tool(mode)
        pt, snapped = tool.snap_point(QPointF(9.5, 12.0), 1.0)
        assert not snapped and (pt.x(), pt.y()) == (9.5, 12.0)


def test_clicks_and_preview_use_snapped_points_and_marker(app):
    tool, _scene = _snap_tool()
    tool.on_click(QPointF(9.5, 5.0), 1.0)       # anchor snaps to x=10
    assert (tool._anchor.x(), tool._anchor.y()) == (10.0, 5.0)
    assert tool._snap_marker is not None and tool._snap_marker.isVisible()

    tool.on_move(QPointF(5.0, 19.5), 1.0)       # preview snaps to y=20
    assert tool._snap_marker.isVisible()
    [total] = [l for l in _labels(tool._draft) if l.text().startswith("total = ")]
    assert total.text() == "total = 20.000"
    path = tool._draft[0].path()
    verts = [(path.elementAt(i).x, path.elementAt(i).y)
             for i in range(path.elementCount())]
    assert verts == [(10.0, 5.0), (5.0, 5.0), (5.0, 20.0)]

    tool.on_click(QPointF(5.0, 19.5), 1.0)
    assert len(tool._completed) == 1
    assert not tool._snap_marker.isVisible()
    [label] = [l for l in _labels(tool._completed[0])
               if l.text().startswith("ΔY = ")]
    assert label.text() == "ΔY = 15.000"


def test_layout_snap_edges_include_die_and_subblock_and_scale_with_zoom(app, tmp_path):
    import json
    from vlsi_viewer.physical import build_physical

    cell = tmp_path / "cell_snap.json"
    cell.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    top = tmp_path / "top_snap.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [(0, 0), (20, 20)],
        "instances": {"u": {"cell_name": "SUB", "location_x": 10, "location_y": 10}},
    }))
    sub = tmp_path / "sub_snap.json"
    sub.write_text(json.dumps({
        "top_name": "SUB", "boundary": [(0, 0), (6, 6)],
        "instances": {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
    }))
    physical = build_physical([str(top), str(sub)], str(cell), grid_size=4.0)
    view = LayoutView(physical)
    view.resize(600, 400)
    view.show()
    app.processEvents()
    try:
        # Die edges x=0/20 and sub-block edges x=10/16 are all in the snap set.
        xs = {round(edge[0], 4) for edge in view._ruler._snap_vertical}
        assert {0.0, 10.0, 16.0, 20.0} <= xs
        assert view._ruler_snap_tolerance() > 0

        view.ruler_btn.setChecked(True)
        vp = view._view.mapFromScene(QPointF(10.2, 7.0))   # inside-sub near x=10
        view._view.sigSelectPos.emit(vp)
        anchor = view._ruler._anchor
        assert anchor.x() == pytest.approx(10.0, abs=1e-6)

        before = view._ruler_snap_tolerance()
        view._view.scale(2.0, 2.0)
        after = view._ruler_snap_tolerance()
        assert after == pytest.approx(before / 2.0)
    finally:
        view.close()


def test_ruler_set_color_recolours_existing_draft_and_labels(app):
    tool, _scene = _tool()
    _finish(tool, (0, 0), (3, 4))
    tool.on_click(QPointF(5, 5))
    tool.on_move(QPointF(7, 8))
    new = QColor("#00e5ff")
    assert tool.set_color(new) is True
    assert tool.color.name() == "#00e5ff"
    for item in _items(tool) + list(tool._draft):
        if isinstance(item, QGraphicsSimpleTextItem):
            assert item.brush().color() == new
        else:
            assert item.pen().color() == new
    tool.on_click(QPointF(7, 8))
    for item in tool._completed[-1]:
        if isinstance(item, QGraphicsSimpleTextItem):
            assert item.brush().color() == new
        else:
            assert item.pen().color() == new
    assert tool.set_color("#not-a-color") is False
    assert tool.color.name() == "#00e5ff"


def test_layout_color_button_picker_recolours_rulers(app, tmp_path):
    view = LayoutView(_tiny_physical(tmp_path))
    assert view.ruler_color.name() == "#ffd400"
    assert "Ruler colour" in view.ruler_color_btn.toolTip()
    view.ruler_btn.setChecked(True)
    view._ruler.on_click(QPointF(2, 17))
    view._ruler.on_click(QPointF(12, 12))

    view._ruler_color_picker = lambda initial: QColor("#ff4dd2")
    view.ruler_color_btn.click()
    assert view.ruler_color.name() == "#ff4dd2"
    assert "#ff4dd2" in view.ruler_color_btn.toolTip()
    for group in view._ruler._completed:
        for item in group:
            if isinstance(item, QGraphicsSimpleTextItem):
                assert item.brush().color().name() == "#ff4dd2"
            else:
                assert item.pen().color().name() == "#ff4dd2"
    assert view.set_ruler_color("#39d353") is True
    assert view.ruler_color.name() == "#39d353"
    assert view.set_ruler_color("nope") is False
    assert view.ruler_color.name() == "#39d353"
