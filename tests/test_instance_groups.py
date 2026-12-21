"""Tests for instance-group definitions, config I/O and metric computations."""
import json
import re

import numpy as np
import pytest

from vlsi_viewer import instance_groups as ig


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _cell_table():
    """Cell attribute arrays indexed by cell code."""
    names = ["BUF", "CLKBUF", "INV", "REG8", "REG1", "SRAM", "TAP"]
    bool_defaults = {
        "is_combinational_cell": [True, True, True, False, False, False, False],
        "is_pulse_latch": [False] * 7,
        "is_register_cell": [False, False, False, True, True, False, False],
        "is_SVT": [True, True, True, False, False, False, False],
        "is_LVT": [False] * 7,
        "is_ULVT": [False, False, True, True, True, False, False],
        "is_sram": [False] * 6 + [False],
        "is_macro": [False] * 5 + [True, False],
        "is_buffer": [True, True, False, False, False, False, False],
        "is_inverter": [False, False, True, False, False, False, False],
        "is_clock_cell": [False, True, False, False, False, False, False],
        "is_integrated_clock_gating_cell": [False] * 7,
    }
    attrs = {
        "cell_name": np.asarray(names, dtype=object),
        "area": np.asarray([1.0, 1.0, 2.0, 3.0, 2.0, 10.0, 0.5]),
        "size_x": np.asarray([1.0, 1.0, 2.0, 3.0, 2.0, 10.0, 0.5]),
        "size_y": np.asarray([1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]),
        "drive_size": np.asarray([2, 2, 1, 4, 1, 0, 0]),
        "register_bit_count": np.asarray([0, 0, 0, 8, 1, 0, 0]),
    }
    for key, values in bool_defaults.items():
        attrs[key] = np.asarray(values, dtype=bool)
    return attrs


def _view():
    """Seven leaves: five logic cells, one macro, one physical-only tap."""
    # paths, codes: BUF, CLKBUF, INV, REG8, REG1, SRAM, TAP
    paths = np.asarray([
        "TOP/u_buf", "TOP/c/u_clkbuf", "TOP/u_inv",
        "TOP/r/u_reg8", "TOP/r/u_reg1", "TOP/m/u_sram", "TOP/f/u_tap",
    ], dtype=object)
    codes = np.asarray([0, 1, 2, 3, 4, 5, 6], dtype=np.int32)
    dyn = np.asarray([10.0, 20.0, 30.0, 5.0, 1.0, 100.0, 999.0])
    leak = np.asarray([1.0, 2.0, 3.0, 0.5, 0.1, 10.0, 999.0])
    valid = np.asarray([True, True, True, True, True, True, False], dtype=bool)
    return ig.InstanceView(paths, codes, _cell_table(), dyn, leak, valid)


def _parse(groups, metrics, user=True):
    data = {"instance_group": groups, "metrics": metrics}
    return ig.parse_metric_config(data, user=user)


def _metric(name, group, compute, metric_group="custom", **extra):
    entry = {"name": name, "metric_group": metric_group,
             "instance_group": group, "compute": compute}
    entry.update(extra)
    return entry


def _group(name, match):
    return {"name": name, "match": match}


# ---------------------------------------------------------------------------
# Catalog and config
# ---------------------------------------------------------------------------

def test_attribute_and_compute_catalogs():
    assert list(ig.GROUP_ATTRS) == [
        "instance_name", "cell_name", "drive_size", "register_bit_count",
        "area", "size_x", "size_y", "dynamic_power", "leakage_power",
        "is_combinational_cell", "is_pulse_latch", "is_register_cell",
        "is_SVT", "is_LVT", "is_ULVT", "is_sram", "is_macro",
        "is_buffer", "is_inverter", "is_clock_cell",
        "is_integrated_clock_gating_cell",
    ]
    assert ig.GROUP_ATTRS["instance_name"].dtype == "str"
    assert ig.GROUP_ATTRS["drive_size"].dtype == "int"
    assert ig.GROUP_ATTRS["area"].dtype == "float"
    assert ig.GROUP_ATTRS["is_buffer"].dtype == "bool"
    assert list(ig.COMPUTES) == [
        "area", "count", "ULVT_ratio", "mb_ratio", "D1D2_ratio", "bit_count",
        "dynamic_power", "leakage_power", "total_power",
        "dynamic_ratio", "leakage_ratio", "total_ratio",
    ]
    assert ig.COMPUTES["ULVT_ratio"].kind == "percent"
    assert ig.COMPUTES["ULVT_ratio"].gradient == "lower_better"
    assert ig.COMPUTES["ULVT_ratio"].gradient_key == "ulvt_ratio"
    assert ig.COMPUTES["mb_ratio"].gradient == "higher_better"
    assert ig.COMPUTES["D1D2_ratio"].gradient == "higher_better"
    assert ig.COMPUTES["D1D2_ratio"].gradient_key == "d1d2_ratio"
    assert ig.COMPUTES["area"].kind == "area"
    assert ig.COMPUTES["count"].kind == "count"
    assert ig.COMPUTES["dynamic_power"].kind == "power"
    assert ig.COMPUTES["dynamic_ratio"].kind == "percent"
    assert {name for name, spec in ig.COMPUTES.items() if spec.needs_power} == {
        "dynamic_power", "leakage_power", "total_power",
        "dynamic_ratio", "leakage_ratio", "total_ratio",
    }


def test_parse_user_config_with_multi_metric_group():
    cfg = _parse(
        [_group("B/I", [{"is_buffer": True}, {"is_inverter": True}])],
        [_metric("B/I_dyn", "B/I", "dynamic_power"),
         _metric("B/I_area", "B/I", "area")],
    )
    assert len(cfg.instance_groups) == 1
    assert cfg.instance_groups[0].name == "B/I"
    assert cfg.instance_groups[0].match == ({"is_buffer": True}, {"is_inverter": True})
    assert [m.name for m in cfg.metrics] == ["B/I_dyn", "B/I_area"]
    assert [m.instance_group for m in cfg.metrics] == ["B/I", "B/I"]
    assert [m.spec_key for m in cfg.metrics] == ["custom:B/I_dyn", "custom:B/I_area"]
    assert cfg.group("B/I") is cfg.instance_groups[0]
    assert cfg.group("missing") is None


def test_default_metric_name():
    assert ig.default_metric_name("B/I", "dynamic_power") == "B/I_dynamic_power"
    assert ig.default_metric_name("Clock", "count") == "Clock_count"


def test_metric_config_text_round_trip(tmp_path):
    cfg = _parse(
        [_group("B/I", [{"is_buffer": True}, {"is_inverter": True}]),
         _group("Reg", [{"is_register_cell": True, "drive_size": {"min": 1, "max": 4}}])],
        [_metric("B/I_dyn", "B/I", "dynamic_power"),
         _metric("B/I_area", "B/I", "area"),
         _metric("Reg_bits", "Reg", "bit_count")],
    )
    text = ig.metric_config_text(cfg, user=True)
    data = json.loads(text)
    assert data == {
        "metrics": [
            {"name": "B/I_dyn", "metric_group": "custom",
             "instance_group": "B/I", "compute": "dynamic_power"},
            {"name": "B/I_area", "metric_group": "custom",
             "instance_group": "B/I", "compute": "area"},
            {"name": "Reg_bits", "metric_group": "custom",
             "instance_group": "Reg", "compute": "bit_count"},
        ],
        "instance_group": [
            {"name": "B/I", "match": [{"is_buffer": True}, {"is_inverter": True}]},
            {"name": "Reg", "match": [{"is_register_cell": True,
                                       "drive_size": {"min": 1, "max": 4}}]},
        ],
    }
    assert text.endswith("\n")
    path = tmp_path / "groups.json"
    ig.write_metric_config(path, cfg)
    loaded = ig.load_metric_config(path)
    assert loaded == cfg


def test_builtin_config_requires_keys_and_allows_empty_match():
    cfg = _parse(
        [_group("all_logic", []), _group("macros", [{"is_macro": True}])],
        [_metric("Dynamic", "all_logic", "dynamic_power",
                 metric_group="power", key="dynamic_power"),
         _metric("Macro Cnt", "macros", "count",
                 metric_group="common", key="macro_count", show="include_macros")],
        user=False,
    )
    assert cfg.metrics[0].key == "dynamic_power"
    assert cfg.metrics[0].spec_key == "dynamic_power"
    assert cfg.metrics[1].show == "include_macros"
    text = ig.metric_config_text(cfg, user=False)
    data = json.loads(text)
    assert data["metrics"][1]["key"] == "macro_count"
    assert data["metrics"][1]["show"] == "include_macros"
    assert "key" not in data["metrics"][0] or data["metrics"][0]["key"] == "dynamic_power"


@pytest.mark.parametrize("data, message", [
    ({}, "metrics"),
    ({"metrics": [], "instance_group": "x"}, "instance_group"),
    ({"metrics": [], "instance_group": [{"name": "", "match": []}]}, "name"),
    ({"metrics": [], "instance_group": [_group("A", [{"is_buffer": True}]),
                                        _group("a", [{"is_inverter": True}])]},
     "duplicate"),
    ({"metrics": [], "instance_group": [{"name": "A"}]}, "match"),
    ({"metrics": [], "instance_group": [_group("A", [{}])]}, "empty condition"),
    ({"metrics": [], "instance_group": [_group("A", [{"nope": True}])]}, "unknown attribute"),
    ({"metrics": [], "instance_group": [_group("A", [{"is_buffer": 1}])]}, "boolean"),
    ({"metrics": [], "instance_group": [_group("A", [{"area": True}])]}, "min/max"),
    ({"metrics": [], "instance_group": [_group("A", [{"area": {"min": 2, "max": 1}}])]}, "min"),
    ({"metrics": [], "instance_group": [_group("A", [{"area": {}}])]}, "bound"),
    ({"metrics": [], "instance_group": [_group("A", [{"drive_size": {"min": 1.5}}])]}, "integer"),
    ({"metrics": [], "instance_group": [_group("A", [{"cell_name": {"regex": "("}}])]}, "regex"),
    ({"metrics": [], "instance_group": [_group("A", [{"cell_name": {"regex": 3}}])]}, "regex"),
    ({"metrics": [_metric("m", "A", "area")], "instance_group": []}, "unknown instance group"),
    ({"metrics": [_metric("", "A", "area")], "instance_group": [_group("A", [{"is_buffer": True}])]}, "name"),
    ({"metrics": [_metric("m", "A", "nope")], "instance_group": [_group("A", [{"is_buffer": True}])]}, "compute"),
    ({"metrics": [_metric("m", "A", "area"), _metric("M", "A", "count")],
      "instance_group": [_group("A", [{"is_buffer": True}])]}, "duplicate"),
    ({"metrics": [_metric("m", "A", "area", metric_group="common")],
      "instance_group": [_group("A", [{"is_buffer": True}])]}, "metric_group"),
])
def test_invalid_configs_are_rejected(data, message):
    with pytest.raises(ValueError, match=message):
        ig.parse_metric_config(data, user=True)


def test_user_config_rejects_empty_match_builtin_config_rejects_bad_group_and_missing_key():
    with pytest.raises(ValueError, match="empty match"):
        _parse([_group("all", [])], [_metric("all_area", "all", "area")], user=True)
    with pytest.raises(ValueError, match="metric_group"):
        _parse([_group("std", [{"is_macro": False}])],
               [_metric("x", "std", "area", metric_group="custom")], user=False)
    with pytest.raises(ValueError, match="key"):
        _parse([_group("std", [{"is_macro": False}])],
               [_metric("Area", "std", "area", metric_group="common")], user=False)


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def test_or_conditions_and_and_inside_a_condition():
    view = _view()
    bi = ig.InstanceGroupDef("B/I", ({"is_buffer": True}, {"is_inverter": True}))
    assert list(np.flatnonzero(ig.match_mask(bi, view))) == [0, 1, 2]

    clkbuf = ig.InstanceGroupDef(
        "clkbuf", ({"is_buffer": True, "is_clock_cell": True},))
    assert list(np.flatnonzero(ig.match_mask(clkbuf, view))) == [1]

    datapath_bi = ig.InstanceGroupDef(
        "dp", ({"is_buffer": True, "is_clock_cell": False},
               {"is_inverter": True, "is_clock_cell": False}))
    assert list(np.flatnonzero(ig.match_mask(datapath_bi, view))) == [0, 2]


def test_untouched_attributes_are_ignored_and_absent_match_means_all_logic():
    view = _view()
    only_buffer = ig.InstanceGroupDef("buf", ({"is_buffer": True},))
    # drive_size / cell_name / area were never mentioned, so both buffers match.
    assert list(np.flatnonzero(ig.match_mask(only_buffer, view))) == [0, 1]

    all_logic = ig.InstanceGroupDef("all", ())
    assert list(np.flatnonzero(ig.match_mask(all_logic, view))) == [0, 1, 2, 3, 4, 5]


def test_numeric_bounds_and_regex_conditions():
    view = _view()
    small_drive = ig.InstanceGroupDef(
        "small", ({"drive_size": {"min": 1, "max": 2}},))
    assert list(np.flatnonzero(ig.match_mask(small_drive, view))) == [0, 1, 2, 4]

    big_area = ig.InstanceGroupDef("big", ({"area": {"min": 3.0}},))
    assert list(np.flatnonzero(ig.match_mask(big_area, view))) == [3, 5]

    reg_path = ig.InstanceGroupDef(
        "reg_path", ({"instance_name": {"regex": r"TOP/r/.*"}},))
    assert list(np.flatnonzero(ig.match_mask(reg_path, view))) == [3, 4]

    buf_cells = ig.InstanceGroupDef(
        "buf_cells", ({"cell_name": {"regex": r"BUF|CLKBUF"}},))
    assert list(np.flatnonzero(ig.match_mask(buf_cells, view))) == [0, 1]

    # Regex is searched (not whole-string anchored): ^ anchors still work.
    prefix = ig.InstanceGroupDef(
        "prefix", ({"instance_name": {"regex": "^TOP/u"}},))
    assert list(np.flatnonzero(ig.match_mask(prefix, view))) == [0, 2]
    contains = ig.InstanceGroupDef(
        "contains", ({"instance_name": {"regex": "reg8"}},))
    assert list(np.flatnonzero(ig.match_mask(contains, view))) == [3]


def test_cell_name_regex_search_matches_prefixed_library_names():
    names = np.asarray(["BUF_X1", "BUF_X4", "INV_X2", "CLKBUF_X1", "NAND_X1"],
                       dtype=object)
    view = ig.InstanceView(
        np.asarray(["TOP/" + n for n in names], dtype=object),
        np.asarray([0, 1, 2, 3, 4], dtype=np.int32),
        {"cell_name": names},
        np.zeros(5), np.zeros(5), np.ones(5, dtype=bool))
    group = ig.InstanceGroupDef("B/I", ({"cell_name": {"regex": "^BUF|^INV"}},))
    assert names[ig.match_mask(group, view)].tolist() == [
        "BUF_X1", "BUF_X4", "INV_X2"]
    exact = ig.InstanceGroupDef(
        "exact_buf_x1", ({"cell_name": {"regex": "^BUF_X1$"}},))
    assert names[ig.match_mask(exact, view)].tolist() == ["BUF_X1"]


# ---------------------------------------------------------------------------
# Sums and computations
# ---------------------------------------------------------------------------

def test_node_sums_for_group_and_all_computations():
    view = _view()
    # Node 0 = TOP (u_buf, u_inv, u_sram); node 1 = TOP/r (reg8, reg1) and clock via node 0's sibling?
    # Keep a simple explicit mapping: node 0 gets 0,2,5; node 1 gets 1,3,4.
    node_index = np.asarray([0, 1, 0, 1, 1, 0, 0], dtype=np.int32)

    bi = ig.InstanceGroupDef("B/I", ({"is_buffer": True}, {"is_inverter": True}))
    sums = ig.group_node_sums(bi, view, node_index, 2)
    # Node 0: BUF(area1, dyn10, leak1, drive2) + INV(area2, ULVT, dyn30, leak3, drive1)
    # Node 1: CLKBUF(area1, dyn20, leak2, drive2)
    assert sums["count"].tolist() == [2, 1]
    assert sums["area"].tolist() == pytest.approx([3.0, 1.0])
    assert sums["ulvt_area"].tolist() == pytest.approx([2.0, 0.0])
    assert sums["d1d2_count"].tolist() == [2, 1]
    assert sums["dynamic_power"].tolist() == pytest.approx([40.0, 20.0])
    assert sums["leakage_power"].tolist() == pytest.approx([4.0, 2.0])
    assert sums["reg_bits"].tolist() == [0.0, 0.0]
    assert sums["mb_bits"].tolist() == [0.0, 0.0]

    assert ig.compute_values("area", sums).tolist() == pytest.approx([3.0, 1.0])
    assert ig.compute_values("count", sums).tolist() == pytest.approx([2.0, 1.0])
    assert ig.compute_values("ULVT_ratio", sums).tolist() == pytest.approx([2 / 3, 0.0])
    assert np.isnan(ig.compute_values("mb_ratio", sums)).all()
    assert ig.compute_values("D1D2_ratio", sums).tolist() == pytest.approx([1.0, 1.0])
    assert ig.compute_values("bit_count", sums).tolist() == pytest.approx([0.0, 0.0])
    assert ig.compute_values("dynamic_power", sums).tolist() == pytest.approx([40.0, 20.0])
    assert ig.compute_values("leakage_power", sums).tolist() == pytest.approx([4.0, 2.0])
    assert ig.compute_values("total_power", sums).tolist() == pytest.approx([44.0, 22.0])

    # Register group: node 1 has REG8 (8 bits, drive 4, area 3) and REG1 (1 bit, drive 1, area 2).
    regs = ig.InstanceGroupDef("REG", ({"is_register_cell": True},))
    rsums = ig.group_node_sums(regs, view, node_index, 2)
    assert rsums["count"].tolist() == [0, 2]
    assert rsums["reg_bits"].tolist() == pytest.approx([0.0, 9.0])
    assert rsums["mb_bits"].tolist() == pytest.approx([0.0, 8.0])
    assert rsums["area"].tolist() == pytest.approx([0.0, 5.0])
    assert rsums["ulvt_area"].tolist() == pytest.approx([0.0, 5.0])
    assert rsums["d1d2_count"].tolist() == [0, 1]
    assert ig.compute_values("mb_ratio", rsums).tolist()[1] == pytest.approx(8 / 9)
    assert ig.compute_values("bit_count", rsums).tolist() == pytest.approx([0.0, 9.0])
    assert ig.compute_values("ULVT_ratio", rsums).tolist()[1] == pytest.approx(1.0)


def test_design_share_ratios_use_design_totals():
    view = _view()
    totals = ig.design_power_totals(view)
    # Logic only: BUF/CLKBUF/INV/REG8/REG1/SRAM; the physical-only tap is excluded.
    assert totals["dynamic_power"] == pytest.approx(166.0)
    assert totals["leakage_power"] == pytest.approx(16.6)
    assert totals["total_power"] == pytest.approx(182.6)

    node_index = np.asarray([0, 1, 0, 1, 1, 0, 0], dtype=np.int32)
    bi = ig.InstanceGroupDef("B/I", ({"is_buffer": True}, {"is_inverter": True}))
    sums = ig.group_node_sums(bi, view, node_index, 2)
    assert ig.compute_values("dynamic_ratio", sums, totals).tolist() == pytest.approx(
        [40.0 / 166.0, 20.0 / 166.0])
    assert ig.compute_values("leakage_ratio", sums, totals).tolist() == pytest.approx(
        [4.0 / 16.6, 2.0 / 16.6])
    assert ig.compute_values("total_ratio", sums, totals).tolist() == pytest.approx(
        [44.0 / 182.6, 22.0 / 182.6])


def test_zero_denominator_ratios_are_nan_and_weights_apply_to_continuous_sums():
    cell_attrs = {
        "cell_name": np.asarray(["Z"], dtype=object),
        "area": np.asarray([0.0]),
        "size_x": np.asarray([0.0]), "size_y": np.asarray([0.0]),
        "drive_size": np.asarray([0]), "register_bit_count": np.asarray([0]),
    }
    for attr, spec in ig.GROUP_ATTRS.items():
        if spec.dtype == "bool":
            cell_attrs[attr] = np.asarray([False])
    view = ig.InstanceView(
        np.asarray(["TOP/u"], dtype=object), np.asarray([0], dtype=np.int32),
        cell_attrs, np.asarray([2.0]), np.asarray([1.0]), np.asarray([True]))
    group = ig.InstanceGroupDef("zero", ({"is_buffer": False},))
    sums = ig.group_node_sums(group, view, np.asarray([0]), 1,
                              weights=np.asarray([0.5]))
    assert sums["count"].tolist() == [1]
    assert sums["area"].tolist() == pytest.approx([0.0])
    assert sums["dynamic_power"].tolist() == pytest.approx([1.0])
    totals = ig.design_power_totals(view)
    for name in ("ULVT_ratio", "mb_ratio"):
        assert np.isnan(ig.compute_values(name, sums, totals)).all(), name
    assert ig.compute_values("D1D2_ratio", sums, totals).tolist() == pytest.approx([1.0])
    assert ig.compute_values("dynamic_ratio", sums, totals).tolist() == pytest.approx([0.5])
    assert ig.compute_values("leakage_ratio", sums, totals).tolist() == pytest.approx([0.5])
    assert ig.compute_values("total_ratio", sums, totals).tolist() == pytest.approx([0.5])

    # A group matching nothing has zero denominators for count/area ratios.
    none = ig.InstanceGroupDef("none", ({"is_buffer": True},))
    empty = ig.group_node_sums(none, view, np.asarray([0]), 1)
    for name in ("ULVT_ratio", "mb_ratio", "D1D2_ratio"):
        assert np.isnan(ig.compute_values(name, empty, totals)).all(), name

    # No valid power in the design -> all design-share ratios are NaN.
    no_power = ig.InstanceView(
        view.paths, view.cell_codes, view.cell_attrs, view.dynamic_power,
        view.leakage_power, np.zeros(len(view.valid), dtype=bool))
    zero_totals = ig.design_power_totals(no_power)
    for name in ("dynamic_ratio", "leakage_ratio", "total_ratio"):
        assert np.isnan(ig.compute_values(name, sums, zero_totals)).all(), name


# ---------------------------------------------------------------------------
# Builtin config parity with the registry it replaces
# ---------------------------------------------------------------------------

def test_builtin_config_matches_current_registry():
    from vlsi_viewer import schema

    cfg = ig.load_builtin_config()
    specs = list(schema.METRICS)
    assert len(cfg.metrics) == len(specs) == 28
    for spec, metric in zip(specs, cfg.metrics):
        compute = ig.COMPUTES[metric.compute]
        assert metric.spec_key == spec.key
        assert metric.name == spec.label
        assert metric.metric_group == spec.group
        assert compute.kind == spec.kind
        assert compute.gradient == spec.gradient
        assert (metric.show == "include_macros") == spec.is_macro
    # Every metric references an existing builtin group.
    names = {g.name for g in cfg.instance_groups}
    assert all(m.instance_group in names for m in cfg.metrics)
    assert {m.metric_group for m in cfg.metrics} == {"common", "power"}


def test_builtin_file_is_rejected_as_user_config():
    data = json.loads(ig.builtin_config_path().read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="metric_group|empty match"):
        ig.parse_metric_config(data, user=True)


# ---------------------------------------------------------------------------
# Integration with DesignData / views
# ---------------------------------------------------------------------------

def _write_custom_design(tmp_path, tag="v1", inv_dyn=20.0):
    cell = tmp_path / f"cell_{tag}.json"
    cell.write_text(json.dumps({
        "BUF": {"area": 1, "size_x": 1, "size_y": 1, "is_buffer": True,
                "drive_size": 2},
        "INV": {"area": 2, "size_x": 1, "size_y": 2, "is_inverter": True,
                "is_ULVT": True, "drive_size": 4},
        "DFF": {"area": 3, "size_x": 2, "size_y": 2, "is_register_cell": True,
                "register_bit_count": 8, "drive_size": 1},
        "TAP": {"area": 0.5, "size_x": 1, "size_y": 1,
                "is_physical_only": True},
    }), encoding="utf-8")
    top = tmp_path / f"top_{tag}.json"
    top.write_text(json.dumps({
        "top_name": "TOP",
        "instances": {
            "u_buf": {"cell_name": "BUF", "dynamic_power": 10.0,
                      "leakage_power": 1.0},
            "sub/u_inv": {"cell_name": "INV", "dynamic_power": inv_dyn,
                          "leakage_power": 2.0},
            "sub/reg": {"cell_name": "DFF", "dynamic_power": 5.0,
                        "leakage_power": 0.5},
            "tap": {"cell_name": "TAP", "dynamic_power": 999.0},
        },
        "boundary": [[0, 0], [10, 10]],
    }), encoding="utf-8")
    return str(top), str(cell)


def _custom_cfg():
    return _parse(
        [_group("B/I", [{"is_buffer": True}, {"is_inverter": True}])],
        [_metric("B/I_dyn", "B/I", "dynamic_power"),
         _metric("B/I_area", "B/I", "area"),
         _metric("B/I_dyn_ratio", "B/I", "dynamic_ratio")],
    )


def test_custom_metrics_in_design_and_view_share_one_group_match(tmp_path, monkeypatch):
    from vlsi_viewer import metrics as metrics_mod, model, schema
    from vlsi_viewer.metrics import build_design

    top, cell = _write_custom_design(tmp_path)
    design = build_design([top], cell)
    cfg = _custom_cfg()
    specs = schema.specs_for(False, "custom", cfg)
    assert [s.key for s in specs] == [
        "custom:B/I_dyn", "custom:B/I_area", "custom:B/I_dyn_ratio"]
    assert [s.kind for s in specs] == ["power", "area", "percent"]

    calls = []
    original = metrics_mod.ig.group_node_sums

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(metrics_mod.ig, "group_node_sums", counted)
    table = design.metric_values_for(specs, cfg)
    assert len(calls) == 1  # three metrics, one group match
    assert table.loc["TOP", "custom:B/I_dyn"] == pytest.approx(30.0)
    assert table.loc["TOP/sub", "custom:B/I_dyn"] == pytest.approx(20.0)
    assert table.loc["TOP", "custom:B/I_area"] == pytest.approx(3.0)
    # Design total includes DFF: 10+20+5 = 35.
    assert table.loc["TOP", "custom:B/I_dyn_ratio"] == pytest.approx(30.0 / 35.0)

    view = model.view_for_single(design, group="custom", custom_config=cfg)
    assert [c.label for c in view.columns] == ["B/I_dyn", "B/I_area", "B/I_dyn_ratio"]
    by_label = {c.label: c for c in view.columns}
    assert by_label["B/I_dyn"].series.loc["TOP"] == pytest.approx(30.0)
    assert by_label["B/I_dyn"].key == "custom:B/I_dyn"
    assert by_label["B/I_dyn_ratio"].gradient is None

    # Same group on a changed config still matches once (group sums are cached).
    cfg2 = _parse(
        [_group("B/I", [{"is_buffer": True}, {"is_inverter": True}])],
        [_metric("B/I_cnt", "B/I", "count")],
    )
    specs2 = schema.specs_for(False, "custom", cfg2)
    table2 = design.metric_values_for(specs2, cfg2)
    assert len(calls) == 1
    assert table2.loc["TOP", "custom:B/I_cnt"] == 2


def test_custom_metrics_in_diff(tmp_path):
    from vlsi_viewer import schema
    from vlsi_viewer.metrics import build_design, diff_table

    top1, cell1 = _write_custom_design(tmp_path, "v1", inv_dyn=20.0)
    top2, cell2 = _write_custom_design(tmp_path, "v2", inv_dyn=30.0)
    d1 = build_design([top1], cell1)
    d2 = build_design([top2], cell2)
    cfg = _custom_cfg()
    specs = schema.specs_for(False, "custom", cfg)
    dt = diff_table(d1, d2, specs=specs, custom_config=cfg)
    # TOP B/I dynamic: 30 -> 40 (+10), relative +1/3.
    assert dt.loc["TOP", "custom:B/I_dyn_abs"] == pytest.approx(10.0)
    assert dt.loc["TOP", "custom:B/I_dyn_rel"] == pytest.approx(10.0 / 30.0)
    assert dt.loc["TOP", "custom:B/I_area_abs"] == pytest.approx(0.0)


def test_custom_specs_inherit_compute_metadata_and_gradient_ranges():
    from vlsi_viewer import schema

    cfg = _parse(
        [_group("std", [{"is_macro": False}])],
        [_metric("u_ratio", "std", "ULVT_ratio"),
         _metric("d_ratio", "std", "D1D2_ratio"),
         _metric("dyn", "std", "dynamic_ratio")],
    )
    specs = schema.specs_for(False, "custom", cfg)
    assert [(s.kind, s.gradient, s.range_key) for s in specs] == [
        ("percent", "lower_better", "ulvt_ratio"),
        ("percent", "higher_better", "d1d2_ratio"),
        ("percent", None, "dyn_ratio"),
    ]
    assert schema.gradient_range(specs[0].range_key) == (0.0, 0.35)
    assert schema.gradient_range(specs[1].range_key) == (0.55, 0.9)


def test_duplicate_computation_for_one_group_is_rejected():
    with pytest.raises(ValueError, match="duplicate computation"):
        _parse(
            [_group("A", [{"is_buffer": True}])],
            [_metric("A_area_1", "A", "area"),
             _metric("A_area_2", "A", "area")],
        )


def test_custom_alias_computations_use_builtin_gradient_range_keys():
    from vlsi_viewer import schema

    cfg = _parse(
        [_group("std", [{"is_macro": False}])],
        [_metric("share", "std", "dynamic_ratio"),
         _metric("bits_custom", "std", "bit_count")],
    )
    specs = schema.specs_for(False, "custom", cfg)
    assert specs[0].range_key == "dyn_ratio"
    assert specs[1].range_key == "bits"
    assert schema.gradient_range(specs[0].range_key + "_rel") == (-0.5, 0.5)
    assert schema.gradient_range(specs[1].range_key + "_rel") == (-0.5, 0.5)


def test_node_sums_skip_nan_power_like_design_totals():
    view = _view()
    view.dynamic_power[0] = np.nan
    totals = ig.design_power_totals(view)
    all_logic = ig.InstanceGroupDef("all", ())
    sums = ig.group_node_sums(
        all_logic, view, np.zeros(len(view.paths), dtype=np.int32), 1)
    assert sums["dynamic_power"][0] == pytest.approx(totals["dynamic_power"])
    assert np.isfinite(sums["dynamic_power"][0])


def test_power_bound_matching_matches_on_tree_region_and_physical(tmp_path):
    from vlsi_viewer import schema
    from vlsi_viewer.metrics import build_design
    from vlsi_viewer.physical import build_physical
    from vlsi_viewer.region import RegionData, RegionSelection

    cell = tmp_path / "pcell.json"
    cell.write_text(json.dumps({"C": {"area": 1, "size_x": 1, "size_y": 1}}))
    top = tmp_path / "ptop.json"
    top.write_text(json.dumps({
        "top_name": "TOP", "boundary": [[0, 0], [4, 4]],
        "instances": {"u": {"cell_name": "C", "location_x": 0, "location_y": 0,
                            "dynamic_power": 0.1}},
    }))
    paths = [str(top)]
    design = build_design(paths, str(cell))
    physical = build_physical(paths, str(cell), grid_size=2.0)
    region = RegionData(physical, design, RegionSelection(
        rect=(0, 0, 4, 4), col0=0, row0=0, col1=1, row1=1))
    cfg = _parse([_group("at_most_point_one", [
        {"dynamic_power": {"max": 0.1}}])],
        [_metric("cnt", "at_most_point_one", "count")])
    group = cfg.group("at_most_point_one")
    specs = schema.specs_for(False, "custom", cfg)

    tree = design.metric_values_for(specs, cfg)
    assert tree.loc["TOP", "custom:cnt"] == pytest.approx(1.0)
    assert region.values("TOP", specs, cfg)["custom:cnt"] == pytest.approx(1.0)
    assert physical.group_mask(group).tolist() == [True]
