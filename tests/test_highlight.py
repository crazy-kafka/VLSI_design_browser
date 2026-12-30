"""Hierarchy highlight panel, config helpers, and tree context-menu tests."""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QApplication

from vlsi_viewer.ui_highlight import (
    PRESET_COLORS, HighlightPanel, canonical_path, highlight_config_text,
    parse_highlight_config, parse_highlight_document, read_highlight_config,
    read_highlight_document, write_highlight_config, write_highlight_document,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_canonical_path_accepts_with_or_without_the_top():
    assert canonical_path("TOP", "TOP/MACROA/UNIT1") == "TOP/MACROA/UNIT1"
    assert canonical_path("TOP", "MACROA/UNIT1") == "TOP/MACROA/UNIT1"
    assert canonical_path("TOP", "/TOP//UNIT2/") == "TOP/UNIT2"
    assert canonical_path("TOP", "TOP") == "TOP"
    assert canonical_path("TOP", "   ") is None
    # exact and case-sensitive: a lower-case top is treated as a child name
    assert canonical_path("TOP", "top/UNIT2") == "TOP/top/UNIT2"


def test_parse_highlight_config_accepts_hex_and_color_names():
    mapping = parse_highlight_config(
        {"UNIT2": "red", "MACROA/UNIT1": "#ff0000"}, "TOP")
    assert set(mapping) == {"TOP/UNIT2", "TOP/MACROA/UNIT1"}
    assert mapping["TOP/UNIT2"].name() == "#ff0000"
    assert mapping["TOP/UNIT2"].alpha() == 255


@pytest.mark.parametrize("data", [
    [],
    {"": "red"},
    {"UNIT2": 5},
    {"UNIT2": "not-a-color"},
])
def test_parse_highlight_config_rejects_bad_input(data):
    with pytest.raises(ValueError):
        parse_highlight_config(data, "TOP")


def test_duplicate_canonical_paths_last_wins():
    mapping = parse_highlight_config(
        {"UNIT2": "red", "TOP/UNIT2": "blue"}, "TOP")
    assert mapping["TOP/UNIT2"].name() == "#0000ff"


def test_config_text_is_canonical_sorted_and_round_trips(tmp_path):
    mapping = {"TOP/UNIT2": QColor("#00ff00"), "TOP/MACROA": QColor("red")}
    text = highlight_config_text(mapping)
    assert text.endswith("\n")
    data = json.loads(text)
    assert list(data) == sorted(data)
    assert data["TOP/UNIT2"] == "#00ff00"

    path = tmp_path / "hl.json"
    write_highlight_config(path, mapping)
    back = read_highlight_config(path, "TOP")
    assert back["TOP/MACROA"].name() == "#ff0000"


def test_panel_add_row_commits_on_editing_finished(app):
    panel = HighlightPanel("TOP")
    emitted = []
    panel.changed.connect(emitted.append)

    row = panel.add_row()
    assert emitted == []            # an empty row is not a highlight

    row.line.setText("UNIT2")
    row.line.editingFinished.emit()
    assert len(emitted) == 1
    assert set(emitted[-1]) == {"TOP/UNIT2"}
    assert emitted[-1]["TOP/UNIT2"].name() == PRESET_COLORS[0]


def test_panel_highlight_path_updates_an_existing_row_and_emits_once(app):
    panel = HighlightPanel("TOP")
    emitted = []
    panel.changed.connect(emitted.append)

    panel.highlight_path("UNIT2", QColor("red"))
    panel.highlight_path("TOP/UNIT2", QColor("blue"))
    assert len(panel._rows) == 1
    assert panel.highlights()["TOP/UNIT2"].name() == "#0000ff"
    assert len(emitted) == 2


def test_panel_dehighlight_removes_rows_and_emits_only_when_changed(app):
    panel = HighlightPanel("TOP")
    panel.highlight_path("UNIT2", QColor("red"))
    emitted = []
    panel.changed.connect(emitted.append)

    assert panel.dehighlight_path("TOP/UNIT2") is True
    assert panel.highlights() == {}
    assert len(emitted) == 1
    assert panel.dehighlight_path("TOP/UNIT2") is False
    assert len(emitted) == 1


def test_panel_set_highlights_is_silent(app):
    panel = HighlightPanel("TOP")
    emitted = []
    panel.changed.connect(emitted.append)

    panel.set_highlights({"TOP/UNIT2": QColor("red")})
    assert panel.highlights()["TOP/UNIT2"].name() == "#ff0000"
    assert emitted == []


def test_panel_pick_color_updates_the_swatch_and_emits_once(app):
    panel = HighlightPanel("TOP")
    row = panel.add_row("UNIT2", QColor("red"))
    panel._color_picker = lambda initial: QColor("lime")
    emitted = []
    panel.changed.connect(emitted.append)

    panel._pick_row_color(row)
    assert panel.highlights()["TOP/UNIT2"].name() == "#00ff00"
    assert row.swatch.toolTip() == "#00ff00"
    assert len(emitted) == 1


def test_panel_remove_row_emits_once(app):
    panel = HighlightPanel("TOP")
    row = panel.add_row("UNIT2", QColor("red"))
    emitted = []
    panel.changed.connect(emitted.append)

    panel.remove_row(row)
    assert panel.highlights() == {}
    assert len(emitted) == 1


def test_panel_dump_and_load_round_trip(app, tmp_path):
    panel = HighlightPanel("TOP")
    panel.highlight_path("UNIT2", QColor("red"))
    path = tmp_path / "hl.json"
    panel.dump_to(path)
    assert json.loads(path.read_text()) == {"TOP/UNIT2": "#ff0000"}

    other = HighlightPanel("TOP")
    other.load_from(path)
    assert other.highlights()["TOP/UNIT2"].name() == "#ff0000"


def test_panel_load_invalid_leaves_rows_unchanged(app, tmp_path):
    panel = HighlightPanel("TOP")
    panel.highlight_path("UNIT2", QColor("red"))
    path = tmp_path / "bad.json"
    path.write_text("{not json")

    with pytest.raises(ValueError):
        panel.load_from(path)
    assert panel.highlights()["TOP/UNIT2"].name() == "#ff0000"


def test_panel_duplicate_rows_last_wins(app):
    panel = HighlightPanel("TOP")
    panel.add_row("UNIT2", QColor("red"))
    panel.add_row("TOP/UNIT2", QColor("blue"))
    assert len(panel._rows) == 2
    assert panel.highlights()["TOP/UNIT2"].name() == "#0000ff"


def _tree(design):
    from vlsi_viewer.model import view_for_single
    from vlsi_viewer.ui_tree import HierarchyTree

    tree = HierarchyTree()
    tree.set_view(view_for_single(design))
    return tree


def test_tree_highlight_actions_are_opt_in(app, design):
    tree = _tree(design)
    labels = [action.text() for action in tree._build_context_menu("TOP/UNIT2").actions()]
    assert "Copy full name" in labels and "Copy base name" in labels
    assert "Highlight…" not in labels and "Dehighlight" not in labels

    tree.set_highlight_enabled(True)
    labels = [action.text() for action in tree._build_context_menu("TOP/UNIT2").actions()]
    assert "Highlight…" in labels and "Dehighlight" in labels


def test_tree_highlight_actions_emit_the_full_path(app, design):
    tree = _tree(design)
    tree.set_highlight_enabled(True)
    highlighted, dehighlighted = [], []
    tree.highlight_requested.connect(highlighted.append)
    tree.dehighlight_requested.connect(dehighlighted.append)

    menu = tree._build_context_menu("TOP/UNIT2")
    next(a for a in menu.actions() if a.text() == "Highlight…").trigger()
    next(a for a in menu.actions() if a.text() == "Dehighlight").trigger()
    assert highlighted == ["TOP/UNIT2"]
    assert dehighlighted == ["TOP/UNIT2"]


def test_tree_copy_full_name_uses_the_display_name(app, design):
    tree = _tree(design)
    tree.set_highlight_enabled(True)
    menu = tree._build_context_menu("TOP/MACROA/UNIT1")
    next(a for a in menu.actions() if a.text() == "Copy full name").trigger()
    assert QApplication.clipboard().text() == "MACROA/UNIT1"


# ---------------------------------------------------------------------------
# Instance-group highlights
# ---------------------------------------------------------------------------

def _groups():
    from vlsi_viewer import instance_groups as ig
    return [
        ig.InstanceGroupDef("B/I", ({"is_buffer": True}, {"is_inverter": True})),
        ig.InstanceGroupDef("Macro", ({"is_macro": True},)),
    ]


def test_highlight_document_parses_legacy_and_nested_forms():
    legacy = {"UNIT2": "red"}
    hier, groups = parse_highlight_document(legacy, "TOP")
    assert set(hier) == {"TOP/UNIT2"} and groups == {}

    data = {
        "hierarchies": {"UNIT2": "#ff0000"},
        "instance_groups": {"B/I": "#00ff00"},
    }
    hier, groups = parse_highlight_document(data, "TOP")
    assert hier["TOP/UNIT2"].name() == "#ff0000"
    assert groups["B/I"].name() == "#00ff00"
    assert groups["B/I"].alpha() == 255

    with pytest.raises(ValueError):
        parse_highlight_document({"instance_groups": {"B/I": "nope"}}, "TOP")
    with pytest.raises(ValueError):
        parse_highlight_document({"other": {}}, "TOP")


def test_highlight_document_round_trip_and_legacy_flat_when_no_groups(tmp_path):
    mapping = {"TOP/UNIT2": QColor("red")}
    groups = {"B/I": QColor("#00ff00")}
    text = highlight_config_text(mapping, groups)
    data = json.loads(text)
    assert data == {
        "hierarchies": {"TOP/UNIT2": "#ff0000"},
        "instance_groups": {"B/I": "#00ff00"},
    }
    path = tmp_path / "hl_groups.json"
    write_highlight_document(path, mapping, groups)
    got_h, got_g = read_highlight_document(path, "TOP")
    assert got_h["TOP/UNIT2"].name() == "#ff0000"
    assert got_g["B/I"].name() == "#00ff00"

    # Without group highlights the legacy flat object is kept.
    assert json.loads(highlight_config_text(mapping)) == {"TOP/UNIT2": "#ff0000"}


def test_panel_group_rows_emit_checked_groups_and_preserve_state(app):
    panel = HighlightPanel("TOP")
    panel.set_group_defs(_groups())
    rows = panel._group_rows
    assert [r.check.text() for r in rows] == ["B/I", "Macro"]
    assert all(not r.check.isChecked() for r in rows)
    assert panel.group_highlights() == {}

    emitted = []
    panel.groups_changed.connect(emitted.append)
    rows[0].check.setChecked(True)
    assert list(emitted[-1]) == ["B/I"]
    assert emitted[-1]["B/I"].name() == PRESET_COLORS[0]

    # set_group_highlights is silent and only touches known group names.
    panel.set_group_highlights({"Macro": QColor("blue"), "Unknown": QColor("red")})
    assert list(panel.group_highlights()) == ["Macro"]
    assert panel.group_highlights()["Macro"].name() == "#0000ff"

    # Sync with changed definitions preserves checked/colour for surviving names.
    definitions = _groups()
    panel.set_group_defs([definitions[1],
                          definitions[0]])
    assert [r.check.text() for r in panel._group_rows] == ["Macro", "B/I"]
    assert panel.group_highlights()["Macro"].name() == "#0000ff"
    assert panel._group_rows[0].check.isChecked()

    # Removing a checked group drops it from the emitted map.
    panel.set_group_defs([definitions[0]])
    assert list(panel.group_highlights()) == []
    assert emitted[-1] == {}


def test_panel_dumps_and_loads_group_highlights(app, tmp_path):
    panel = HighlightPanel("TOP")
    panel.highlight_path("UNIT2", QColor("red"))
    panel.set_group_defs(_groups())
    panel._group_rows[0].check.setChecked(True)
    path = tmp_path / "hl.json"
    panel.dump_to(path)
    data = json.loads(path.read_text())
    assert data["hierarchies"] == {"TOP/UNIT2": "#ff0000"}
    assert data["instance_groups"] == {"B/I": panel._group_rows[0].color.name()}

    other = HighlightPanel("TOP")
    other.set_group_defs(_groups())
    other.load_from(path)
    assert other.highlights()["TOP/UNIT2"].name() == "#ff0000"
    assert list(other.group_highlights()) == ["B/I"]
    assert other.group_highlights()["B/I"].name() == data["instance_groups"]["B/I"]

    # Unknown group names in the file are ignored.
    unknown = tmp_path / "unknown.json"
    unknown.write_text(json.dumps({
        "hierarchies": {}, "instance_groups": {"Nope": "#0000ff"}}))
    third = HighlightPanel("TOP")
    third.set_group_defs(_groups())
    third.load_from(unknown)
    assert third.group_highlights() == {}


def test_panel_dehighlight_all_clears_rows_and_unchecks_groups(app):
    panel = HighlightPanel("TOP")
    panel.highlight_path("UNIT2", QColor("red"))
    panel.set_group_defs(_groups())
    panel._group_rows[0].check.setChecked(True)
    colour = panel._group_rows[0].color.name()

    changed, groups = [], []
    panel.changed.connect(changed.append)
    panel.groups_changed.connect(groups.append)
    assert panel.dehighlight_all() is True
    assert panel.highlights() == {}
    assert panel.group_highlights() == {}
    assert [r.check.text() for r in panel._group_rows] == ["B/I", "Macro"]
    assert all(not r.check.isChecked() for r in panel._group_rows)
    assert panel._group_rows[0].color.name() == colour
    assert changed == [{}] and groups == [{}]

    # Nothing highlighted now -> no-op, no duplicate emission.
    assert panel.dehighlight_all() is False
    assert len(changed) == 1 and len(groups) == 1


def test_panel_checked_group_predicate_edit_emits_with_same_name_and_colour(app):
    from vlsi_viewer import instance_groups as ig

    panel = HighlightPanel("TOP")
    definitions = _groups()
    panel.set_group_defs(definitions)
    panel._group_rows[0].check.setChecked(True)
    emitted = []
    panel.groups_changed.connect(emitted.append)

    changed = ig.InstanceGroupDef("B/I", ({"is_buffer": True},))
    panel.set_group_defs([changed, definitions[1]])
    assert len(emitted) == 1
    assert list(emitted[-1]) == ["B/I"]


def test_panel_silent_setters_keep_dedupe_baseline_for_later_edits(app):
    panel = HighlightPanel("TOP")
    emitted = []
    panel.changed.connect(emitted.append)
    panel.highlight_path("UNIT2", QColor("red"))
    assert len(emitted) == 1
    panel.set_highlights({})
    assert len(emitted) == 1                # silent setter
    panel.highlight_path("UNIT2", QColor("red"))
    assert len(emitted) == 2

    panel.set_group_defs(_groups())
    panel._group_rows[0].check.setChecked(True)
    groups = []
    panel.groups_changed.connect(groups.append)
    panel.set_group_highlights({})
    assert panel._group_rows[0].check.isChecked() is False
    panel._group_rows[0].check.setChecked(True)
    assert len(groups) >= 1                 # emitted even though same as pre-setter


def test_panel_load_from_still_emits_changed_mappings(app, tmp_path):
    panel = HighlightPanel("TOP")
    panel.set_group_defs(_groups())
    path = tmp_path / "load_signals.json"
    path.write_text(json.dumps({
        "hierarchies": {"UNIT2": "#ff0000"},
        "instance_groups": {"B/I": "#00ff00"},
    }))
    changed, groups = [], []
    panel.changed.connect(changed.append)
    panel.groups_changed.connect(groups.append)
    panel.load_from(path)
    assert changed and "TOP/UNIT2" in changed[-1]
    assert groups and "B/I" in groups[-1]


def test_panel_pick_row_color_same_colour_is_a_noop(app):
    panel = HighlightPanel("TOP")
    row = panel.add_row("UNIT2", QColor("red"))
    emitted = []
    panel.changed.connect(emitted.append)
    panel._color_picker = lambda initial: QColor("red")
    panel._pick_row_color(row)
    assert emitted == []


def test_panel_status_label_tracks_highlight_progress(app):
    panel = HighlightPanel("TOP")
    assert panel.status_label.text() == ""
    panel.set_status("Rendering highlight…")
    assert panel.status_label.text() == "Rendering highlight…"
    panel.set_status("")
    assert panel.status_label.text() == ""


def test_panel_scroll_boxes_have_visible_boundaries(app):
    from vlsi_viewer import theme

    panel = HighlightPanel("TOP")
    for scroll in (panel._rows_scroll, panel._group_scroll):
        assert scroll.objectName() == "panelBox"
    css = theme._stylesheet()
    assert "QScrollArea#panelBox" in css
    assert "border: 1px solid" in css
    assert panel._rows_host.objectName() == "panelHost"
    assert panel._group_host.objectName() == "panelHost"


def test_panel_same_group_color_and_reapply_do_not_emit_again(app):
    panel = HighlightPanel("TOP")
    panel.set_group_defs(_groups())
    emitted = []
    panel.groups_changed.connect(emitted.append)
    row = panel._group_rows[0]

    row.check.setChecked(True)
    assert len(emitted) == 1
    # Re-committing or re-defining unchanged groups is a no-op.
    panel._commit_groups()
    panel.set_group_defs(_groups())
    assert len(emitted) == 1
    row = panel._group_rows[0]           # set_group_defs rebuilt the rows
    # Picking the same colour through the swatch button is a no-op too.
    panel._color_picker = lambda initial: QColor(initial)
    panel._pick_group_color(row)
    assert len(emitted) == 1
    # A real colour change still emits once.
    panel._color_picker = lambda initial: QColor("#00ff00")
    panel._pick_group_color(row)
    assert len(emitted) == 2
    assert emitted[-1][row.group.name].name() == "#00ff00"
