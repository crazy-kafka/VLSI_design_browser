"""Offscreen GUI tests for Layout map instance mode (issue #16)."""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtWidgets import QApplication


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _close_windows(app):
    yield
    for widget in list(QApplication.topLevelWidgets()):
        widget.close()
    app.processEvents()


def _physical(tmp_path):
    from vlsi_viewer.physical import build_physical
    cells = tmp_path / "cells.json"
    cells.write_text(json.dumps({
        "C1": {"area": 4, "size_x": 2, "size_y": 2},
        "M1": {"area": 16, "size_x": 4, "size_y": 4, "is_macro": True},
    }))
    top = tmp_path / "top.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [(0, 0), (20, 20)],
        "instances": {
            "a": {"cell_name": "C1", "location_x": 0, "location_y": 0,
                  "orient": "N"},
            "b": {"cell_name": "C1", "location_x": 4, "location_y": 4,
                  "orient": "FN"},
            "m": {"cell_name": "M1", "location_x": 10, "location_y": 10},
        },
    }))
    return build_physical([str(top)], str(cells), grid_size=4.0)


def _view(tmp_path):
    from vlsi_viewer.ui_layout import LayoutView
    view = LayoutView(_physical(tmp_path))
    view.resize(500, 500)
    view.show()
    QApplication.processEvents()
    return view


def _zoom_to(view, physical_rect):
    view._view.setRange(view._scene_rect_for(physical_rect), padding=0)
    view._finish_navigation()


def test_region_is_default_and_instance_mode_is_explicit(app, tmp_path):
    view = _view(tmp_path)
    assert view._mode == "region"
    assert view.region_btn.isChecked()
    assert not view.instance_btn.isChecked()
    view.set_selection_mode("instances")
    assert view._mode == "instances"
    assert view.instance_btn.isChecked() and not view.region_btn.isChecked()
    # Leaving the Layout map disables instance mode.
    view.set_kind("density")
    assert view._mode == "region"


def test_click_selects_only_a_resolved_cell_and_shift_ctrl_modify(app, tmp_path):
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    _zoom_to(view, (0, 0, 8, 8))
    assert view._detail_shown()

    def click(px, py, mods=Qt.NoModifier):
        view._view.last_modifiers = mods
        scene = QPointF(px, 20 - py)
        view._on_select_pos(view._view.mapFromScene(scene))

    click(1, 1)
    assert view._instance_selection.indices.tolist() == [0]
    click(5, 5, Qt.ShiftModifier)
    assert view._instance_selection.indices.tolist() == [0, 1]
    click(1, 1, Qt.ControlModifier)
    assert view._instance_selection.indices.tolist() == [1]


def test_unresolved_click_reports_candidates_instead_of_picking(app, tmp_path):
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    # Zoom out to a scale where individual cells are sub-pixel / not drawn.
    view._view.setRange(QRectF(-1000, -1000, 4000, 4000), padding=0)
    view._finish_navigation()
    assert not view._detail_shown()
    seen = []
    view.instance_candidates_changed.connect(seen.append)
    view._view.last_modifiers = Qt.NoModifier
    view._on_select_pos(view._view.mapFromScene(QPointF(1, 20 - 1)))
    assert len(view._instance_selection) == 0
    assert seen and seen[-1] is not None and len(seen[-1]) >= 1


def test_drag_selects_intersecting_cells_and_does_not_touch_region(app, tmp_path):
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    regions = []
    view.region_selected.connect(regions.append)
    # A drag that only partially crosses a and b; neither is fully contained.
    _zoom_to(view, (0, 0, 8, 8))
    p0 = view._view.mapFromScene(QPointF(1.5, 20 - 1.5))
    p1 = view._view.mapFromScene(QPointF(4.5, 20 - 0.5))
    from PyQt5.QtCore import QRect
    view._view.last_modifiers = Qt.NoModifier
    view._on_select_area(QRect(p0, p1).normalized())
    # The drag is on a zoomed plane, so map the logical scene corners instead:
    x0 = view._viewport_point_to_physical(p0)
    x1 = view._viewport_point_to_physical(p1)
    # a is intersected; b may not be at these physical coordinates. Directly test
    # a rectangle that intersects both by using the viewport rect of the physical box.
    view._on_select_area(QRect(
        view._view.mapFromScene(QPointF(1.5, 20 - 1.5)),
        view._view.mapFromScene(QPointF(5.5, 20 - 5.5))).normalized())
    assert view._instance_selection.indices.tolist() == [0, 1]
    assert regions == []
    # Region selection is still independent and available in Region mode.
    view.set_selection_mode("region")
    # A plain click clears the region (no 1x1-tile tree), while a multi-tile
    # drag selects the region.
    view._on_select_pos(view._view.mapFromScene(QPointF(1, 19)))
    assert regions[-1] is None
    r0 = view._view.mapFromScene(QPointF(0.5, 20 - 0.5))
    r1 = view._view.mapFromScene(QPointF(5.5, 20 - 5.5))
    view._on_select_area(QRect(r0, r1).normalized())
    assert regions[-1] is not None
    assert view._instance_selection.indices.tolist() == [0, 1]


def test_drag_shift_adds_and_ctrl_removes(app, tmp_path):
    from PyQt5.QtCore import QRect
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    _zoom_to(view, (0, 0, 8, 8))
    view._instance_selection.replace([0])
    view._view.last_modifiers = Qt.ShiftModifier
    view._on_select_area(QRect(
        view._view.mapFromScene(QPointF(4.5, 20 - 4.5)),
        view._view.mapFromScene(QPointF(6.5, 20 - 6.5))).normalized())
    assert view._instance_selection.indices.tolist() == [0, 1]
    view._view.last_modifiers = Qt.ControlModifier
    view._on_select_area(QRect(
        view._view.mapFromScene(QPointF(4.5, 20 - 4.5)),
        view._view.mapFromScene(QPointF(6.5, 20 - 6.5))).normalized())
    assert view._instance_selection.indices.tolist() == [0]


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


def test_selection_and_highlight_survive_zoom_and_navigation(app, tmp_path):
    from PyQt5.QtGui import QColor
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    view.select_instance_indices([0], "replace")
    view.set_highlights([("TOP/a", QColor("#ff0000"))])
    _zoom_to(view, (0, 0, 8, 8))
    assert view._detail_shown()
    assert not view._pix_item.isVisible()       # raster fully replaced by cells
    assert view._cells_item._selection.tolist() == [0]
    assert view._cells_item._highlight_layers
    assert not view._overlay_item.isVisible()

    # Navigating suspends vector detail; the raster returns as fallback and
    # the selection state is unchanged.
    view._view.translate(1.0, 1.0)
    assert not view._detail_shown()
    assert view._pix_item.isVisible()
    assert view._instance_selection.indices.tolist() == [0]
    view._finish_navigation()
    assert view._detail_shown()
    assert not view._pix_item.isVisible()
    assert view._cells_item._selection.tolist() == [0]

    # Zoom back out: the selection overlay is rebuilt for the overview, and
    # the selection is still the same instance.
    view._view.setRange(QRectF(-1000, -1000, 4000, 4000), padding=0)
    view._finish_navigation()
    assert not view._detail_shown()
    assert view._pix_item.isVisible()
    assert view._instance_selection.indices.tolist() == [0]
    assert _wait_until(app, lambda: view._selection_overlay_item.isVisible())


def test_hiding_a_layer_drops_hidden_instances_from_selection(app, tmp_path):
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    view.select_instance_indices([0, 1, 2], "replace")
    assert view._instance_selection.indices.tolist() == [0, 1, 2]
    # macro m is index 2 in path-sorted order (TOP/a, TOP/b, TOP/m)
    view.set_visible_classes({"standard"})
    assert view._instance_selection.indices.tolist() == [0, 1]


def test_hover_exposes_identity_when_cell_is_resolved(app, tmp_path):
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    _zoom_to(view, (0, 0, 8, 8))
    seen = []
    msgs = []
    view.instance_hovered.connect(seen.append)
    view.hover_changed.connect(msgs.append)
    view._on_hover(QPointF(1, 20 - 1))
    assert seen and seen[-1] is not None
    assert seen[-1].name == "a" and seen[-1].master == "C1"
    assert any("a (C1)" in m for m in msgs)
    tip = view._instance_tooltip(seen[-1])
    assert "TOP/a" in tip and "Master: C1" in tip and "BBox:" in tip


def test_layers_hide_from_hit_testing_and_locate_zooms_with_focus(app, tmp_path):
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    _zoom_to(view, (0, 0, 8, 8))
    view._view.last_modifiers = Qt.NoModifier
    view.set_visible_classes({"standard"})
    # macro is hidden: a click on the macro selects nothing
    view._view.last_modifiers = Qt.NoModifier
    view._on_select_pos(view._view.mapFromScene(QPointF(12, 20 - 12)))
    assert len(view._instance_selection) == 0
    # Locate a hierarchy -> zoom + focus outline; locate an exact leaf -> selected.
    assert view.locate_path("TOP")
    assert view._focus_item is not None
    assert view.locate_instance_text("TOP/b") == 1
    assert view._instance_selection.indices.tolist() == [1]
    assert view._focus_item is not None


def test_layers_menu_lists_classes_and_states_fillers_are_not_loaded(app, tmp_path):
    view = _view(tmp_path)
    actions = view._layer_actions
    assert set(actions) == {"standard", "physical", "macro"}
    texts = [a.text() for a in actions.values()]
    assert any("Standard cells (2)" in t for t in texts)
    assert any("Macros (1)" in t for t in texts)
    notes = [a for a in view.layers_menu.actions() if "Fillers" in a.text()]
    assert notes and not notes[0].isEnabled()
    # The controls live in the header, not over the map viewport.
    assert view.layers_btn not in view._view.children()
    actions["macro"].setChecked(False)
    assert "macro" not in view._visible_classes
    assert not view._macro_item.isVisible()
    view.set_visible_classes({"standard", "physical", "macro"})
    assert actions["macro"].isChecked()


def test_mainwindow_inspector_follows_selection_and_lookup(app, tmp_path):
    from vlsi_viewer.ui_main import MainWindow

    w = MainWindow(physical=_physical(tmp_path))
    w.show()
    app.processEvents()
    try:
        assert w._inspector.isHidden()
        w._layout.set_selection_mode("instances")
        assert not w._inspector.isHidden()
        w._layout.select_instance_indices([0], "replace")
        assert w._inspector.mode == "selection"
        assert w._inspector.summary.text() == "1 instance selected"
        assert "TOP/a" in w._inspector.details.text()
        assert "Master: C1" in w._inspector.details.text()

        # Candidate state is shown, not silently selected.
        w._layout._set_candidates([0, 1])
        w._on_instance_candidates_changed(w._layout._candidates)
        assert w._inspector.mode == "candidates"
        assert "ambiguous" in w._inspector.details.text()

        # Exact/prefix lookup selects the matching leaf and zooms to it.
        w._inspector.lookup.setText("TOP/b")
        w._inspector._locate()
        assert w._layout._instance_selection.indices.tolist() == [1]
        assert w._inspector.mode == "selection"

        # Row activation selects a single instance.
        w._on_instance_row_activated(0)
        assert w._layout._instance_selection.indices.tolist() == [0]
    finally:
        w.close()


def test_tree_menu_and_search_can_locate_a_hierarchy(app, design):
    from vlsi_viewer.model import view_for_single
    from vlsi_viewer.ui_search import SearchDialog
    from vlsi_viewer.ui_tree import HierarchyTree

    tree = HierarchyTree()
    paths = []
    tree.locate_requested.connect(paths.append)
    menu = tree._build_context_menu("TOP/MACROA")
    assert "Locate in Layout" not in [a.text() for a in menu.actions()]
    tree.set_locate_enabled(True)
    menu = tree._build_context_menu("TOP/MACROA")
    action = next(a for a in menu.actions() if a.text() == "Locate in Layout")
    action.trigger()
    assert paths == ["TOP/MACROA"]

    view = view_for_single(design)
    dlg = SearchDialog(view, None, "*", "wildcard", locate_enabled=True)
    table = dlg.tables["v1"]
    table.selectRow(0)
    emitted = []
    dlg.locate_requested.connect(lambda p, v: emitted.append((p, v)))
    dlg._locate_selected()
    assert emitted == [(table.item(0, 0).data(Qt.UserRole), "v1")]


def _label_view(tmp_path):
    import json
    from vlsi_viewer.physical import build_physical
    from vlsi_viewer.ui_layout import LayoutView

    cells = tmp_path / "label_cells.json"
    cells.write_text(json.dumps({"C1": {"area": 25, "size_x": 5, "size_y": 5}}))
    instances = {}
    for r in range(4):
        for c in range(4):
            instances[f"core_0/lsu/a_{r * 4 + c}"] = {
                "cell_name": "C1", "location_x": 20 + c * 5,
                "location_y": 20 + r * 5}
            instances[f"core_0/ifu/b_{r * 4 + c}"] = {
                "cell_name": "C1", "location_x": 100 + c * 12,
                "location_y": 100 + r * 12}
    instances["core_0/lsu/tiny"] = {
        "cell_name": "C1", "location_x": 190, "location_y": 190}
    top = tmp_path / "label_top.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [(0, 0), (200, 200)],
        "instances": instances}))
    data = build_physical([str(top)], str(cells), grid_size=10.0)
    view = LayoutView(data)
    view.resize(600, 600)
    view.show()
    QApplication.processEvents()
    return view


def test_module_labels_follow_size_toggle_and_detail_zoom(app, tmp_path):
    from PyQt5.QtGui import QColor
    view = _label_view(tmp_path)
    view._fit()
    view._finish_navigation()
    view.set_highlights([
        ("TOP/core_0/lsu", QColor("#e6194b")),
        ("TOP/core_0/ifu", QColor("#4363d8")),
    ])
    overlay = view._label_overlay
    assert set(overlay.label_paths) == {"TOP/core_0/lsu", "TOP/core_0/ifu"}
    texts = {label.text() for label in overlay.labels}
    assert texts == {"lsu", "ifu"}
    assert all(label.testAttribute(Qt.WA_TransparentForMouseEvents)
               for label in overlay.labels)
    assert view.labels_btn.isVisible()

    # Larger modules get larger labels; the uniform IFU module's label sits
    # at the module's centre of gravity rather than a corner.
    fonts = overlay.font_sizes
    assert fonts["TOP/core_0/lsu"] > fonts["TOP/core_0/ifu"]
    label = overlay.labels[overlay.label_paths.index("TOP/core_0/ifu")]
    scene_rect = view._scene_rect_for(view._label_bboxes["TOP/core_0/ifu"])
    bp0 = view._view.mapFromScene(scene_rect.topLeft())
    bp1 = view._view.mapFromScene(scene_rect.bottomRight())
    bbox = QRectF(bp0, bp1).normalized()
    center = label.geometry().center()
    assert abs(center.x() - bbox.center().x()) <= 4
    assert abs(center.y() - bbox.center().y()) <= 4

    # Toggle the overlay off and back on.
    view.labels_btn.setChecked(False)
    assert overlay.label_paths == []
    view.labels_btn.setChecked(True)
    assert set(overlay.label_paths) == {"TOP/core_0/lsu", "TOP/core_0/ifu"}

    # A module too small on screen gets no label.
    view.set_highlights([("TOP/core_0/lsu/tiny", QColor("#e6194b"))])
    assert overlay.label_paths == []
    view.set_highlights([
        ("TOP/core_0/lsu", QColor("#e6194b")),
        ("TOP/core_0/ifu", QColor("#4363d8")),
    ])

    # Zooming into cell detail hides labels; returning to overview restores them.
    view._view.setRange(view._scene_rect_for((20, 20, 60, 60)), padding=0)
    view._finish_navigation()
    assert view._detail_shown()
    assert overlay.label_paths == []
    view._fit()
    view._finish_navigation()
    assert set(overlay.label_paths) == {"TOP/core_0/lsu", "TOP/core_0/ifu"}


def test_group_highlights_do_not_get_module_labels(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.instance_groups import InstanceGroupDef
    view = _label_view(tmp_path)
    view._fit()
    view._finish_navigation()
    view.set_highlights([], [(InstanceGroupDef("all", ()), QColor("#e6194b"))])
    assert view._label_overlay.label_paths == []
    assert view._label_overlay.labels == []


def test_hard_macros_can_be_hovered_and_selected_in_overview(app, tmp_path):
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    # Zoom out to a rough view where no individual cells are drawn.
    view._view.setRange(QRectF(-20, -20, 80, 80), padding=0)
    view._finish_navigation()
    assert not view._detail_shown()

    hovered = []
    msgs = []
    view.instance_hovered.connect(hovered.append)
    view.hover_changed.connect(msgs.append)
    mac_scene = QPointF(12, 20 - 12)           # macro m: (10,10)-(14,14)
    view._on_hover(mac_scene)
    assert _wait_until(app, lambda: hovered and hovered[-1] is not None)
    assert hovered[-1].name == "m" and hovered[-1].cls == "macro"
    assert any("m (M1)" in m for m in msgs)

    view._view.last_modifiers = Qt.NoModifier
    view._on_select_pos(view._view.mapFromScene(mac_scene))
    assert view._instance_selection.indices.tolist() == [2]

    # A standard cell at the same rough scale is still ambiguous, not picked.
    view.clear_instance_selection()
    candidates = []
    view.instance_candidates_changed.connect(candidates.append)
    view._on_select_pos(view._view.mapFromScene(QPointF(1, 20 - 1)))
    assert len(view._instance_selection) == 0
    assert candidates and candidates[-1] is not None


def test_reapplying_same_group_highlight_does_not_render(app, tmp_path):
    from PyQt5.QtGui import QColor
    from vlsi_viewer.instance_groups import InstanceGroupDef
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    view.set_highlights([], [(InstanceGroupDef("all", ()), QColor("#e6194b"))])
    token = view._shadow_token
    started = []
    view.highlight_render_started.connect(lambda: started.append(1))
    # Recreated but equal group definition and colour: no rendering.
    view.set_highlights([], [(InstanceGroupDef("all", ()),
                              QColor("#e6194b"))])
    assert view._shadow_token == token
    assert started == []
