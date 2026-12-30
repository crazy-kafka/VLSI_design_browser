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

    # An in-budget pan keeps vector detail visible (no raster/vector flash);
    # selection state is unchanged.
    view._view.translate(1.0, 1.0)
    assert view._detail_shown()
    assert not view._pix_item.isVisible()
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


def test_detail_lod_starts_at_mid_zoom_pixels_and_is_clickable(app, tmp_path):
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    # 2 um cells at 5 px/um -> 10 px/cell: mid-zoom, below the old 18 px gate.
    view._view.setRange(view._scene_rect_for((0, 0, 100, 100)), padding=0)
    view._finish_navigation()
    assert view._detail_shown()
    view._view.last_modifiers = Qt.NoModifier
    view._on_select_pos(view._view.mapFromScene(QPointF(1, 20 - 1)))
    assert view._instance_selection.indices.tolist() == [0]


def test_over_budget_transform_falls_back_to_raster_immediately(app, tmp_path):
    view = _view(tmp_path)
    view._detail_timer.stop()
    view._cells_item._max_cells = 2
    _zoom_to(view, (0, 0, 8, 8))            # a and b: at budget
    assert view._detail_shown()
    view._view.setRange(view._scene_rect_for((0, 0, 20, 20)), padding=0)
    assert not view._detail_shown()        # 3 cells now exceeds budget
    assert view._pix_item.isVisible()
    view._finish_navigation()
    assert not view._detail_shown()


def test_layers_menu_explains_physical_only_cells(app, tmp_path):
    view = _view(tmp_path)
    texts = [a.text() for a in view.layers_menu.actions()]
    assert any("Physical-only" in text and "Region" in text for text in texts)
    assert any("Fillers are dropped" in text for text in texts)


def test_hiding_macros_hides_highlighted_macro_overlays(app, tmp_path):
    from PyQt5.QtGui import QColor
    view = _view(tmp_path)
    view._detail_timer.stop()
    view.set_highlights([("TOP/m", QColor("#ff0000"))])
    assert view._highlight_macro_items
    assert all(item.isVisible() for item in view._highlight_macro_items)

    view.set_visible_classes({"standard"})
    assert view._highlight_macro_items
    assert not any(item.isVisible() for item in view._highlight_macro_items)

    # Editing the highlight while macros are hidden must not reveal the overlay.
    view.set_highlights([("TOP/m", QColor("#00ff00"))])
    assert view._highlight_macro_items
    assert not any(item.isVisible() for item in view._highlight_macro_items)

    view.set_visible_classes({"standard", "physical", "macro"})
    assert all(item.isVisible() for item in view._highlight_macro_items)


def test_stale_index_callback_is_ignored(app, tmp_path):
    from vlsi_viewer.instances import BoxIndex
    view = _view(tmp_path)
    view._detail_timer.stop()
    data = view._physical
    stale = object()
    view._detail_index_token = 7
    view._on_index_ready(6, stale)
    assert view._cells_item._index is not stale
    assert getattr(data, "_box_index", None) is not stale

    real = BoxIndex(data._geom, data.extent, data.grid_size)
    view._on_index_ready(7, real)
    assert view._cells_item._index is real
    assert data._box_index is real


def test_index_job_does_not_cache_a_result_after_token_invalidation(monkeypatch):
    import numpy as np
    from vlsi_viewer import instances as instances_mod
    from vlsi_viewer.model import _IndexJob

    class Signal:
        def __init__(self):
            self.calls = []

        def emit(self, *args):
            self.calls.append(args)

    class Owner:
        def __init__(self):
            self.current = True
            self.index_ready = Signal()

        def is_current(self, _token):
            return self.current

    class Physical:
        _geom = np.zeros((1, 4), dtype=np.float32)
        extent = (0.0, 0.0, 1.0, 1.0)
        grid_size = 1.0
        _box_index = None

    owner = Owner()
    physical = Physical()
    sentinel = object()

    def fake_box(*_args, **_kwargs):
        owner.current = False
        return sentinel

    monkeypatch.setattr(instances_mod, "BoxIndex", fake_box)
    _IndexJob(physical, 1, owner).run()
    assert physical._box_index is None
    assert owner.index_ready.calls == []


def test_hiding_a_layer_prunes_and_clears_stale_candidates(app, tmp_path):
    import numpy as np
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    seen = []
    view.instance_candidates_changed.connect(seen.append)
    view._candidates = np.array([0, 2], dtype=np.int32)
    view._candidate_total = 2

    view.set_visible_classes({"standard"})
    assert view._candidates.tolist() == [0]
    assert seen and seen[-1] is not None and seen[-1].tolist() == [0]

    seen.clear()
    view.set_visible_classes({"macro"})
    assert view._candidates.size == 0
    assert seen and seen[-1] is None


def test_hiding_a_layer_clears_stale_focus_and_located_selection(app, tmp_path):
    view = _view(tmp_path)
    view._detail_timer.stop()
    assert view.locate_instance_text("TOP/m") == 1
    assert view._instance_selection.indices.tolist() == [2]
    assert view._focus_item is not None
    view.set_visible_classes({"standard"})
    assert view._instance_selection.indices.size == 0
    assert view._focus_item is None


def test_hiding_a_layer_clears_focus_for_a_hidden_hierarchy(app, tmp_path):
    view = _view(tmp_path)
    view._detail_timer.stop()
    assert view.locate_path("TOP/m")
    assert view._focus_item is not None
    view.set_visible_classes({"standard"})
    assert view._focus_item is None

    view.set_visible_classes({"standard", "physical", "macro"})
    assert view.locate_path("TOP")
    view.set_visible_classes({"standard"})     # TOP still has visible cells
    assert view._focus_item is not None


def test_visibility_change_only_emits_selection_when_indices_change(app, tmp_path):
    view = _view(tmp_path)
    view.set_selection_mode("instances")
    view.select_instance_indices([0], "replace")
    emitted = []
    view.instance_selection_changed.connect(emitted.append)

    view.set_visible_classes({"standard"})     # macro hidden; std selected remains
    assert emitted == []
    view.set_visible_classes({"macro"})        # selected std is hidden
    assert len(emitted) == 1 and len(emitted[0]) == 0

    # Region mode never emits instance-selection updates for layer toggles.
    view.set_selection_mode("region")
    view._instance_selection.replace([0])
    emitted.clear()
    view.set_visible_classes({"standard"})
    assert emitted == []


def test_toggling_a_non_macro_layer_does_not_rebuild_highlight_macro_items(app, tmp_path):
    from PyQt5.QtGui import QColor
    view = _view(tmp_path)
    view._detail_timer.stop()
    view.set_highlights([("TOP/m", QColor("#ff0000"))])
    items = list(view._highlight_macro_items)
    assert items

    view.set_visible_classes({"standard", "physical"})
    assert view._highlight_macro_items == items
    assert not any(item.isVisible() for item in items)

    view.set_visible_classes({"standard", "physical", "macro"})
    assert view._highlight_macro_items == items
    assert all(item.isVisible() for item in items)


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


def test_inspector_breakdown_uses_codes_and_selected_class_arrays(app, tmp_path,
                                                                  monkeypatch):
    import numpy as np
    import vlsi_viewer.ui_instance as ui_instance
    from vlsi_viewer.instances import InstanceSelection
    from vlsi_viewer.ui_instance import InstanceInspector

    panel = InstanceInspector(_physical(tmp_path))

    def fail(*_args, **_kwargs):
        raise AssertionError("full class mask allocation was used")

    monkeypatch.setattr(ui_instance, "class_masks", fail, raising=False)
    parts, masters = panel._breakdown(
        InstanceSelection([0, 1, 2]).indices)
    assert parts == ["standard 2", "macro 1"]
    assert dict(masters) == {"C1": 2, "M1": 1}


def test_inspector_reports_truncated_rows_and_copy_button_state(app, tmp_path,
                                                               monkeypatch):
    import vlsi_viewer.ui_instance as ui_instance
    from vlsi_viewer.instances import InstanceSelection
    from vlsi_viewer.ui_instance import InstanceInspector

    monkeypatch.setattr(ui_instance, "_LIST_CAP", 1)
    panel = InstanceInspector(_physical(tmp_path))
    panel.show_selection(InstanceSelection([0, 1]))
    assert panel.table.model().rowCount() == 1
    assert "Showing first 1 of 2" in panel.details.text()
    assert not panel.copy_btn.isEnabled()
    panel.table.selectRow(0)
    assert panel.copy_btn.isEnabled()

    # A single selection needs no table row selected and can copy immediately.
    panel.show_selection(InstanceSelection([0]))
    assert panel.copy_btn.isEnabled()


def _prefix_physical(tmp_path):
    from vlsi_viewer.physical import build_physical
    cells = tmp_path / "prefix_cells.json"
    cells.write_text(json.dumps({
        "C1": {"area": 4, "size_x": 2, "size_y": 2},
        "M1": {"area": 16, "size_x": 4, "size_y": 4, "is_macro": True},
    }))
    top = tmp_path / "prefix_top.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [(0, 0), (20, 20)],
        "instances": {
            "grp/0": {"cell_name": "M1", "location_x": 0, "location_y": 0},
            "grp/1": {"cell_name": "M1", "location_x": 4, "location_y": 0},
            "grp/2": {"cell_name": "M1", "location_x": 8, "location_y": 0},
            "grp/9": {"cell_name": "C1", "location_x": 12, "location_y": 0},
        },
    }))
    return build_physical([str(top)], str(cells), grid_size=4.0)


def test_locate_instance_filters_hidden_matches_before_limit(app, tmp_path):
    from vlsi_viewer.ui_layout import LayoutView
    view = LayoutView(_prefix_physical(tmp_path))
    view.resize(500, 500)
    view.show()
    QApplication.processEvents()
    view._detail_timer.stop()
    view.set_visible_classes({"standard"})
    msgs = []
    view.status_message.connect(msgs.append)

    assert view.locate_instance_text("TOP/grp", limit=2) == 4
    assert view._instance_selection.indices.tolist() == [3]
    assert not any("hidden" in msg for msg in msgs)

    view.set_visible_classes(set())
    msgs.clear()
    assert view.locate_instance_text("TOP/grp", limit=2) == 0
    assert any("hidden" in msg for msg in msgs)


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
    from PyQt5.QtWidgets import QDialog
    dlg._locate_selected()
    assert emitted == [(table.item(0, 0).data(Qt.UserRole), "v1")]
    assert dlg.result() == QDialog.Accepted


def _label_view(tmp_path):
    import json
    from vlsi_viewer.physical import build_physical
    from vlsi_viewer.ui_layout import LayoutView

    cells = tmp_path / "label_cells.json"
    cells.write_text(json.dumps({"C1": {"area": 1, "size_x": 1, "size_y": 1}}))
    instances = {}
    for r in range(4):
        for c in range(4):
            instances[f"core_0/lsu/a_{r * 4 + c}"] = {
                "cell_name": "C1", "location_x": 20 + c * 7,
                "location_y": 20 + r * 7}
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


def test_module_label_widgets_are_reused_across_refreshes(app, tmp_path):
    from PyQt5.QtGui import QColor
    view = _label_view(tmp_path)
    view._fit()
    view._finish_navigation()
    view.set_highlights([
        ("TOP/core_0/lsu", QColor("#e6194b")),
        ("TOP/core_0/ifu", QColor("#4363d8")),
    ])
    overlay = view._label_overlay
    before = {path: label for path, label in zip(overlay.label_paths,
                                                  overlay.labels)}
    assert len(before) == 2

    # Pan/zoom refreshes the labels but must reuse the existing widgets.
    view._view.scale(1.05, 1.05)
    QApplication.processEvents()
    view._finish_navigation()
    after = {path: label for path, label in zip(overlay.label_paths,
                                                overlay.labels)}
    assert set(after) == set(before)
    assert all(after[path] is before[path] for path in before)
    assert all(not label.isHidden() for label in overlay.labels)

    # Dropping a highlight removes its widget; the survivor is still reused.
    view.set_highlights([("TOP/core_0/ifu", QColor("#4363d8"))])
    assert set(overlay.label_paths) == {"TOP/core_0/ifu"}
    survivor = overlay.labels[overlay.label_paths.index("TOP/core_0/ifu")]
    assert survivor is before["TOP/core_0/ifu"]


def test_label_geometry_cache_reuses_visible_class_scan(app, tmp_path,
                                                        monkeypatch):
    from PyQt5.QtGui import QColor
    view = _label_view(tmp_path)
    view._fit()
    view._finish_navigation()
    view.set_highlights([
        ("TOP/core_0/lsu", QColor("#e6194b")),
        ("TOP/core_0/ifu", QColor("#4363d8")),
    ])
    assert view._label_geom_cache

    def fail():
        raise AssertionError("label geometry rescanned cached visible layers")

    monkeypatch.setattr(view, "_visible_box_mask", fail)
    view._refresh_label_bboxes()
    assert set(view._label_bboxes) == {"TOP/core_0/lsu", "TOP/core_0/ifu"}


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
    view._view.setRange(QRectF(-50, -50, 200, 200), padding=0)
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
