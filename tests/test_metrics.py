import json
import os

import numpy as np
import pandas as pd
import pytest

from vlsi_viewer.metrics import build_design, load_or_build
from vlsi_viewer import schema


def test_hierarchy_nodes_and_roots(design):
    nodes = set(design.hier.index)
    assert nodes == {"TOP", "TOP/MACROA", "TOP/MACROA/UNIT1", "TOP/UNIT2"}
    assert design.roots == ["TOP"]


def test_depths_and_parents(design):
    h = design.hier
    assert h.loc["TOP", "depth"] == 1
    assert h.loc["TOP", "parent"] == ""
    assert h.loc["TOP/MACROA", "depth"] == 2
    assert h.loc["TOP/MACROA", "parent"] == "TOP"
    assert h.loc["TOP/MACROA/UNIT1", "parent"] == "TOP/MACROA"


def test_children_map(design):
    assert set(design.children["TOP"]) == {"TOP/MACROA", "TOP/UNIT2"}
    assert design.children["TOP/MACROA"] == ["TOP/MACROA/UNIT1"]
    assert design.children.get("TOP/MACROA/UNIT1") in ([], None)


def _mv(design, path, key):
    return design.metric_values().loc[path, key]


def test_std_metrics_unit1(design):
    # TOP/MACROA/UNIT1 has inv(1.0)+buf(2.0)+dff_x2(3.0)+dff_x1(4.0)
    assert _mv(design, "TOP/MACROA/UNIT1", "count") == 4
    assert _mv(design, "TOP/MACROA/UNIT1", "area") == pytest.approx(10.0)
    assert _mv(design, "TOP/MACROA/UNIT1", "ulvt_ratio") == pytest.approx(0.7)
    assert _mv(design, "TOP/MACROA/UNIT1", "mb_ratio") == pytest.approx(2 / 3)
    assert _mv(design, "TOP/MACROA/UNIT1", "d1d2_ratio") == pytest.approx(0.5)
    assert _mv(design, "TOP/MACROA/UNIT1", "bi_count") == 2
    assert _mv(design, "TOP/MACROA/UNIT1", "bi_area") == pytest.approx(3.0)


def test_flatten_top(design):
    # TOP aggregates all 5 counted leaves (excludes macro, physical-only, missing).
    assert _mv(design, "TOP", "count") == 5
    assert _mv(design, "TOP", "area") == pytest.approx(11.5)
    assert _mv(design, "TOP", "ulvt_ratio") == pytest.approx(7 / 11.5)
    assert _mv(design, "TOP", "mb_ratio") == pytest.approx(2 / 3)
    assert _mv(design, "TOP", "d1d2_ratio") == pytest.approx(0.4)
    assert _mv(design, "TOP", "bi_count") == 2
    assert _mv(design, "TOP", "bi_area") == pytest.approx(3.0)


def test_intermediate_flatten_macroa(design):
    # TOP/MACROA has no direct leaves; flatten equals its only child's aggregate.
    assert _mv(design, "TOP/MACROA", "count") == 4
    assert _mv(design, "TOP/MACROA", "area") == pytest.approx(10.0)


def test_division_by_zero_is_nan(design):
    # TOP/UNIT2 has no registers -> MB ratio undefined.
    assert pd.isna(_mv(design, "TOP/UNIT2", "mb_ratio"))


def test_macro_excluded_from_std(design):
    # SRAM is a macro and must not inflate std metrics.
    assert _mv(design, "TOP/UNIT2", "area") == pytest.approx(1.5)
    assert _mv(design, "TOP/UNIT2", "count") == 1


def test_macro_columns(design):
    mv = design.metric_values(include_macros=True)
    assert mv.loc["TOP", "macro_count"] == 1
    assert mv.loc["TOP", "macro_area"] == pytest.approx(100.0)
    assert mv.loc["TOP/UNIT2", "macro_count"] == 1
    assert mv.loc["TOP/MACROA", "macro_count"] == 0
    # std metric_values() excludes macro columns.
    assert "macro_count" not in design.metric_values().columns


def test_missing_cells_reported(design):
    assert design.missing_cells == ["UNKNOWN"]


def test_metric_registry_columns(design):
    assert [m.key for m in schema.STD_METRICS] == [
        "area", "count", "ulvt_ratio", "mb_ratio", "d1d2_ratio", "bits",
        "ckb_count", "icg_count", "pul_count", "bi_count", "bi_area",
        "dynamic_power", "leakage_power", "total_power",
        "comb_dynamic_power", "seq_dynamic_power", "clock_dynamic_power",
        "macro_dynamic_power", "bi_dynamic_power",
        "comb_leakage_power", "seq_leakage_power", "clock_leakage_power",
        "macro_leakage_power", "dyn_ratio", "lk_ratio", "total_ratio",
    ]
    assert [m.key for m in schema.MACRO_METRICS] == ["macro_count", "macro_area"]
    assert schema.POWER_METRIC_KEYS[-1] == "total_ratio"


def test_metric_groups_split_common_and_power():
    common = [m.key for m in schema.metrics_for(False, "common")]
    assert common == [
        "area", "count", "ulvt_ratio", "mb_ratio", "d1d2_ratio", "bits",
        "ckb_count", "icg_count", "pul_count", "bi_count", "bi_area",
    ]
    assert [m.key for m in schema.metrics_for(True, "common")] == \
        common + ["macro_count", "macro_area"]
    power = [m.key for m in schema.metrics_for(False, "power")]
    assert power == [
        "dynamic_power", "leakage_power", "total_power",
        "comb_dynamic_power", "seq_dynamic_power", "clock_dynamic_power",
        "macro_dynamic_power", "bi_dynamic_power",
        "comb_leakage_power", "seq_leakage_power", "clock_leakage_power",
        "macro_leakage_power", "dyn_ratio", "lk_ratio", "total_ratio",
    ]
    assert [m.key for m in schema.metrics_for(True, "power")] == power
    assert schema.POWER_METRIC_KEYS == tuple(power)
    assert all(m.group == "power" for m in schema.metrics_for(False, "power"))
    assert all(m.group == "common" for m in schema.metrics_for(True, "common"))
    with pytest.raises(ValueError):
        schema.metrics_for(False, "other")


def _power_design(tmp_path):
    cells = {
        "COMB": {"area": 1.0},
        "BUF": {"area": 1.0, "is_buffer": True},
        "DFF": {"area": 1.0, "is_register_cell": True, "register_bit_count": 1},
        "LATCH": {"area": 1.0, "is_pulse_latch": True},
        "CKBD": {"area": 1.0, "is_buffer": True, "is_clock_cell": True},
        "CKDFF": {"area": 1.0, "is_register_cell": True, "is_clock_cell": True},
        "MACRO": {"area": 100.0, "is_macro": True, "is_clock_cell": True},
        "TAP": {"area": 0.5},
    }
    inst = {"top_name": "TOP", "instances": {
        "u/comb": {"cell_name": "COMB", "dynamic_power": 4.0, "leakage_power": 1.0},
        "u/buf": {"cell_name": "BUF", "dynamic_power": 2.0, "leakage_power": 0.5},
        "s/dff": {"cell_name": "DFF", "dynamic_power": 8.0, "leakage_power": 2.0},
        "s/latch": {"cell_name": "LATCH", "dynamic_power": 16.0, "leakage_power": 4.0},
        "c/ckbd": {"cell_name": "CKBD", "dynamic_power": 32.0, "leakage_power": 8.0},
        "c/ckdff": {"cell_name": "CKDFF", "dynamic_power": 64.0, "leakage_power": 16.0},
        "m/macro": {"cell_name": "MACRO", "dynamic_power": 128.0, "leakage_power": 32.0},
        "tap": {"cell_name": "TAP", "is_physical_only": True,
                "dynamic_power": 1000.0, "leakage_power": 1000.0},
        "miss": {"cell_name": "UNKNOWN", "dynamic_power": 2000.0, "leakage_power": 2000.0},
    }}
    (tmp_path / "cell.json").write_text(json.dumps(cells))
    (tmp_path / "inst.json").write_text(json.dumps(inst))
    return build_design([str(tmp_path / "inst.json")], str(tmp_path / "cell.json"))


def test_power_split_is_an_exhaustive_class_partition(tmp_path):
    design = _power_design(tmp_path)
    mv = design.metric_values()
    top = mv.loc["TOP"]
    assert top["dynamic_power"] == pytest.approx(254.0)
    assert top["leakage_power"] == pytest.approx(63.5)
    assert top["total_power"] == pytest.approx(317.5)
    # comb = COMB(4) + BUF(2); seq = DFF(8) + LATCH(16); clock = CKBD(32) + CKDFF(64);
    # macro = MACRO(128); MACRO also carries is_clock_cell so macro wins, and CKDFF is
    # both register and clock so clock wins.
    assert top["comb_dynamic_power"] == pytest.approx(6.0)
    assert top["seq_dynamic_power"] == pytest.approx(24.0)
    assert top["clock_dynamic_power"] == pytest.approx(96.0)
    assert top["macro_dynamic_power"] == pytest.approx(128.0)
    assert top["comb_leakage_power"] == pytest.approx(1.5)
    assert top["seq_leakage_power"] == pytest.approx(6.0)
    assert top["clock_leakage_power"] == pytest.approx(24.0)
    assert top["macro_leakage_power"] == pytest.approx(32.0)
    dyn_buckets = sum(top[k] for k in (
        "comb_dynamic_power", "seq_dynamic_power", "clock_dynamic_power",
        "macro_dynamic_power"))
    lk_buckets = sum(top[k] for k in (
        "comb_leakage_power", "seq_leakage_power", "clock_leakage_power",
        "macro_leakage_power"))
    assert dyn_buckets == pytest.approx(top["dynamic_power"])
    assert lk_buckets == pytest.approx(top["leakage_power"])
    assert top["bi_dynamic_power"] == pytest.approx(2.0)
    assert mv.loc["TOP/u", "comb_dynamic_power"] == pytest.approx(6.0)
    assert mv.loc["TOP/s", "seq_dynamic_power"] == pytest.approx(24.0)
    assert mv.loc["TOP/s", "seq_leakage_power"] == pytest.approx(6.0)
    assert mv.loc["TOP/c", "clock_dynamic_power"] == pytest.approx(96.0)
    assert mv.loc["TOP/c", "clock_leakage_power"] == pytest.approx(24.0)
    assert mv.loc["TOP/m", "macro_dynamic_power"] == pytest.approx(128.0)
    assert mv.loc["TOP/m", "macro_leakage_power"] == pytest.approx(32.0)


def test_power_ratios_are_share_of_design_total(tmp_path):
    design = _power_design(tmp_path)
    mv = design.metric_values()
    top = mv.loc["TOP"]
    assert top["dyn_ratio"] == pytest.approx(1.0)
    assert top["lk_ratio"] == pytest.approx(1.0)
    assert top["total_ratio"] == pytest.approx(1.0)
    assert mv.loc["TOP/u", "dyn_ratio"] == pytest.approx(6.0 / 254.0)
    assert mv.loc["TOP/u", "lk_ratio"] == pytest.approx(1.5 / 63.5)
    assert mv.loc["TOP/u", "total_ratio"] == pytest.approx(7.5 / 317.5)


def test_power_ratios_multi_root_and_zero_denominator(tmp_path):
    import math

    cells = {"C": {"area": 1.0}}
    (tmp_path / "cell.json").write_text(json.dumps(cells))
    for name, dyn, lk in (("A", 3.0, 1.0), ("B", 1.0, 1.0)):
        (tmp_path / f"{name}.json").write_text(json.dumps({
            "top_name": name,
            "instances": {"x": {"cell_name": "C", "dynamic_power": dyn,
                                "leakage_power": lk}}}))
    design = build_design([str(tmp_path / "A.json"), str(tmp_path / "B.json")],
                          str(tmp_path / "cell.json"))
    mv = design.metric_values()
    assert mv.loc["A", "dyn_ratio"] == pytest.approx(0.75)
    assert mv.loc["B", "dyn_ratio"] == pytest.approx(0.25)
    assert mv.loc["A", "lk_ratio"] == pytest.approx(0.5)
    assert mv.loc["A", "total_ratio"] == pytest.approx(4.0 / 6.0)
    assert mv.loc["B", "total_ratio"] == pytest.approx(2.0 / 6.0)

    (tmp_path / "zero.json").write_text(json.dumps({
        "top_name": "Z", "instances": {"x": {"cell_name": "C"}}}))
    zero = build_design([str(tmp_path / "zero.json")], str(tmp_path / "cell.json"))
    zmv = zero.metric_values()
    assert zmv.loc["Z", "total_power"] == 0.0
    assert math.isnan(zmv.loc["Z", "dyn_ratio"])
    assert math.isnan(zmv.loc["Z", "lk_ratio"])
    assert math.isnan(zmv.loc["Z", "total_ratio"])


def test_power_metrics_include_macros_and_exclude_physical_only(tmp_path):
    """Power counts every logic instance; only physical-only and missing ones are left out.

    Count/Area also drop macros, but power must not: an SRAM is a real consumer.
    """
    cells = {
        "STD": {"area": 1.0},
        "MACRO": {"area": 100.0, "is_macro": True},
        "TAP": {"area": 0.5},
    }
    inst = {"top_name": "TOP", "instances": {
        "std": {"cell_name": "STD", "leakage_power": 1.0, "dynamic_power": 2.0},
        "blk/macro": {"cell_name": "MACRO", "leakage_power": 10.0, "dynamic_power": 20.0},
        "tap": {"cell_name": "TAP", "is_physical_only": True,
                "leakage_power": 100.0, "dynamic_power": 200.0},
        "miss": {"cell_name": "UNKNOWN", "leakage_power": 1000.0, "dynamic_power": 2000.0},
    }}
    (tmp_path / "cell.json").write_text(json.dumps(cells))
    (tmp_path / "inst.json").write_text(json.dumps(inst))
    design = build_design([str(tmp_path / "inst.json")], str(tmp_path / "cell.json"))

    assert design.has_power
    mv = design.metric_values()          # the std view still carries macro power
    assert mv.loc["TOP", "leakage_power"] == pytest.approx(11.0)
    assert mv.loc["TOP", "dynamic_power"] == pytest.approx(22.0)
    assert mv.loc["TOP/blk", "leakage_power"] == pytest.approx(10.0)
    assert mv.loc["TOP/blk", "dynamic_power"] == pytest.approx(20.0)


def test_bi_dynamic_power_counts_only_data_path_buffer_and_inverter_instances(tmp_path):
    """Data-path B/I power: clock cells are excluded, macros carry no B/I flag."""
    cells = {
        "BUF": {"area": 1.0, "is_buffer": True},
        "INV": {"area": 1.0, "is_inverter": True},
        "CKINV": {"area": 1.0, "is_inverter": True, "is_clock_cell": True},
        "NAND": {"area": 1.0},
        "MACRO": {"area": 100.0, "is_macro": True},
        "TAP": {"area": 0.5},
    }
    inst = {"top_name": "TOP", "instances": {
        "u/buf": {"cell_name": "BUF", "dynamic_power": 2.0},
        "u/inv": {"cell_name": "INV", "dynamic_power": 3.0},
        "u/ckinv": {"cell_name": "CKINV", "dynamic_power": 7.0},
        "u/nand": {"cell_name": "NAND", "dynamic_power": 10.0},
        "m/macro": {"cell_name": "MACRO", "dynamic_power": 100.0},
        "tap": {"cell_name": "TAP", "is_physical_only": True, "dynamic_power": 1000.0},
        "miss": {"cell_name": "UNKNOWN", "dynamic_power": 2000.0},
    }}
    (tmp_path / "cell.json").write_text(json.dumps(cells))
    (tmp_path / "inst.json").write_text(json.dumps(inst))
    design = build_design([str(tmp_path / "inst.json")], str(tmp_path / "cell.json"))

    mv = design.metric_values()
    assert mv.loc["TOP", "bi_dynamic_power"] == pytest.approx(5.0)
    assert mv.loc["TOP/u", "bi_dynamic_power"] == pytest.approx(5.0)
    assert mv.loc["TOP/m", "bi_dynamic_power"] == pytest.approx(0.0)
    # The clock buffer remains a B/I count and keeps its total dynamic power.
    assert mv.loc["TOP/u", "ckb_count"] == 1
    assert mv.loc["TOP", "bi_count"] == 3
    assert mv.loc["TOP", "dynamic_power"] == pytest.approx(122.0)


def test_power_keys_present_but_zero_still_count_as_read(tmp_path):
    """Presence is structural: a supplied 0.0 is data, not an absent attribute."""
    (tmp_path / "cell.json").write_text(json.dumps({"C": {"area": 1.0}}))
    (tmp_path / "inst.json").write_text(json.dumps({"top_name": "TOP", "instances": {
        "a": {"cell_name": "C", "leakage_power": 0.0, "dynamic_power": 0.0}}}))
    design = build_design([str(tmp_path / "inst.json")], str(tmp_path / "cell.json"))
    assert design.has_power
    assert design.metric_values().loc["TOP", "leakage_power"] == 0.0


def test_a_design_without_power_reports_no_power_data(design):
    assert not design.has_power


def test_load_blocks_keeps_power_presence_across_a_duplicate_merge():
    """combine_first drops DataFrame.attrs; the flag is OR-ed explicitly."""
    from vlsi_viewer.metrics import load_blocks

    earlier = {"top_name": "TOP", "instances": {"x": {"cell_name": "C"}}}
    later = {"top_name": "TOP", "instances": {
        "x": {"cell_name": "C", "leakage_power": 1.0}}}
    assert load_blocks([earlier, later]).attrs["has_power"]


def test_power_overrides_are_per_placement_and_sum_into_the_tree(tmp_path):
    """A flattened power record is placement data, not block data.

    TOP places SUB twice. The same SUB leaf carries 1.0 at the first placement and 3.0 at
    the second; the expanded tree keeps both and the TOP row sums them. A block-level value
    would instead be one number shared by both.
    """
    top = {"top_name": "TOP", "instances": {
        "b0": {"cell_name": "SUB"}, "b1": {"cell_name": "SUB"}},
        "power_overrides": {
            "TOP/b0/u": {"leakage_power": 1.0, "dynamic_power": 2.0},
            "TOP/b1/u": {"leakage_power": 3.0, "dynamic_power": 4.0}}}
    sub = {"top_name": "SUB", "instances": {
        "u": {"cell_name": "C"}, "v": {"cell_name": "C"}}}
    (tmp_path / "cell.json").write_text(json.dumps({"C": {"area": 1.0}}))
    (tmp_path / "top.json").write_text(json.dumps(top))
    (tmp_path / "sub.json").write_text(json.dumps(sub))

    design = build_design([str(tmp_path / "top.json"), str(tmp_path / "sub.json")],
                          str(tmp_path / "cell.json"))

    assert design.has_power
    mv = design.metric_values()
    # A block-instance row aggregates its leaves, so b0 and b1 carry their own value.
    assert mv.loc["TOP/b0", "leakage_power"] == pytest.approx(1.0)
    assert mv.loc["TOP/b1", "leakage_power"] == pytest.approx(3.0)
    assert mv.loc["TOP", "leakage_power"] == pytest.approx(4.0)
    assert mv.loc["TOP", "dynamic_power"] == pytest.approx(6.0)


def test_the_cache_preserves_power_presence(tmp_path):
    (tmp_path / "cell.json").write_text(json.dumps({"C": {"area": 1.0}}))
    (tmp_path / "inst.json").write_text(json.dumps({"top_name": "TOP", "instances": {
        "a": {"cell_name": "C", "leakage_power": 1.0}}}))
    cache = str(tmp_path / "cache")
    paths = [str(tmp_path / "inst.json")]
    cells = str(tmp_path / "cell.json")
    d1 = load_or_build(paths, cells, cache_dir=cache)
    d2 = load_or_build(paths, cells, cache_dir=cache)   # cache hit
    assert d1.has_power and d2.has_power


def test_new_metrics(tmp_path):
    import json

    cell = {
        "PULSE": {"area": 1.0, "is_pulse_latch": True},
        "CLKBUF": {"area": 1.0, "is_buffer": True, "is_clock_cell": True},
        "CLKINV": {"area": 1.0, "is_inverter": True, "is_clock_cell": True},
        "BUF": {"area": 1.0, "is_buffer": True},
        "ICG": {"area": 1.0, "is_integrated_clock_gating_cell": True},
        "AND": {"area": 1.0, "is_combinational_cell": True},
    }
    inst = {"top_name": "TOP", "instances": {
        "a/pulse": {"cell_name": "PULSE"},
        "b/clkbuf": {"cell_name": "CLKBUF"},
        "c/clkinv": {"cell_name": "CLKINV"},
        "d/buf": {"cell_name": "BUF"},
        "e/icg": {"cell_name": "ICG"},
        "f/and": {"cell_name": "AND"},
    }}
    (tmp_path / "cell_info.json").write_text(json.dumps(cell))
    (tmp_path / "instance_info.json").write_text(json.dumps(inst))
    design = build_design([str(tmp_path / "instance_info.json")], str(tmp_path / "cell_info.json"))
    mv = design.metric_values()
    assert mv.loc["TOP", "pul_count"] == 1
    assert mv.loc["TOP", "ckb_count"] == 2   # CLKBUF + CLKINV (BUF is not a clock cell)
    assert mv.loc["TOP", "icg_count"] == 1


def test_gradient_range_defaults_and_validation():
    assert schema.gradient_range("ulvt_ratio") == (0.0, 0.35)
    assert schema.gradient_range("mb_ratio") == (0.5, 0.9)
    assert schema.gradient_range("d1d2_ratio") == (0.55, 0.9)
    # compare-mode Δrel columns default to [-0.5, 0.5]
    assert schema.gradient_range("area_rel") == (-0.5, 0.5)
    assert schema.gradient_range("ulvt_ratio_rel") == (-0.5, 0.5)
    assert schema.gradient_range("unknown") == (0.0, 1.0)
    try:
        schema.set_gradient_range("ulvt_ratio", 0.1, 0.5)
        assert schema.gradient_range("ulvt_ratio") == (0.1, 0.5)
        # ranges may be negative now (diff deltas)
        schema.set_gradient_range("ulvt_ratio", -0.3, 0.4)
        assert schema.gradient_range("ulvt_ratio") == (-0.3, 0.4)
        with pytest.raises(ValueError):
            schema.set_gradient_range("ulvt_ratio", 0.8, 0.2)  # min > max
    finally:
        schema.set_gradient_range("ulvt_ratio", 0.0, 0.35)


def test_formatting():
    assert schema.format_metric("count", 12345) == "12,345"
    assert schema.format_metric("area", 12.5) == "12.50"
    assert schema.format_metric("power", 12.5) == "12.50"
    assert schema.format_metric("percent", 0.1234) == "12.34%"
    assert schema.format_metric("percent", float("nan")) == "—"
    assert schema.format_metric("count", None) == "—"
    assert schema.format_metric("power", None) == "—"
    assert schema.format_delta_abs("power", 1.5) == "+1.50"
    assert schema.format_delta_abs("power", -2.0) == "-2.00"


def test_diff_values():
    assert schema.diff_values("count", 100, 130) == (30, pytest.approx(0.3))
    d_abs, d_rel = schema.diff_values("percent", 0.10, 0.15)
    assert d_abs == pytest.approx(5.0)
    assert d_rel == pytest.approx(0.5)
    assert schema.diff_values("count", 0, 5) == (5, None)
    assert schema.diff_values("count", None, 5) == (None, None)


def test_pickle_round_trip(sample_dir, tmp_path):
    inst = os.path.join(sample_dir, "instance_info.json")
    cell = os.path.join(sample_dir, "cell_info.json")
    cache = str(tmp_path / "cache")

    d1 = load_or_build([inst], cell, cache_dir=cache)
    d2 = load_or_build([inst], cell, cache_dir=cache)  # cache hit
    assert sorted(d2.missing_cells) == sorted(d1.missing_cells)
    assert list(d2.hier.index) == list(d1.hier.index)
    assert d2.has_power == d1.has_power
    pd.testing.assert_frame_equal(d1.hier, d2.hier)
    # force rebuild bypasses cache
    d3 = load_or_build([inst], cell, cache_dir=cache, force=True)
    pd.testing.assert_frame_equal(d1.hier, d3.hier)


def test_bar_series():
    from vlsi_viewer.model import bar_series

    idx = pd.Index(["TOP", "TOP/A", "TOP/B"])
    counts = pd.Series([100.0, 40.0, 60.0], index=idx)
    bar = bar_series(counts, ["TOP"], "count")
    assert bar.loc["TOP"] == pytest.approx(1.0)
    assert bar.loc["TOP/A"] == pytest.approx(0.4)
    assert bar.loc["TOP/B"] == pytest.approx(0.6)

    pct = pd.Series([0.7, 0.2, 1.5], index=idx)
    bar_pct = bar_series(pct, ["TOP"], "percent")
    assert bar_pct.loc["TOP/A"] == pytest.approx(0.2)
    assert bar_pct.loc["TOP/B"] == pytest.approx(1.0)  # clipped

    zero = pd.Series([0.0, 0.0], index=pd.Index(["TOP", "TOP/A"]))
    bar_zero = bar_series(zero, ["TOP"], "area")
    assert pd.isna(bar_zero.loc["TOP"])


@pytest.mark.parametrize("where", ["cell", "instance"])
def test_physical_only_excluded_from_tree(tmp_path, where):
    """A subtree made only of physical-only cells does not appear in the tree.

    The hierarchy node set is built from counted leaves only (metrics._flatten), so
    filler contributes no node and no metric - while an ordinary copy of the same
    cell does.
    """
    def build(flag):
        fill = {"area": 1.0}
        if flag and where == "cell":
            fill["is_physical_only"] = True
        (tmp_path / f"cell_{flag}.json").write_text(json.dumps({
            "C1": {"area": 1.0, "is_inverter": True},
            "FILL": fill,
        }))
        inst = {"u1": {"cell_name": "C1"},
                "padzone/f1": {"cell_name": "FILL"}}
        if flag and where == "instance":
            inst["padzone/f1"]["is_physical_only"] = True
        (tmp_path / f"top_{flag}.json").write_text(json.dumps(
            {"top_name": "TOP", "instances": inst}))
        return build_design([str(tmp_path / f"top_{flag}.json")],
                            str(tmp_path / f"cell_{flag}.json"))

    plain, physical = build(False), build(True)
    assert "TOP/padzone" in plain.hier.index          # filler is a normal cell here
    assert plain.hier.loc["TOP/padzone", "count"] == 1
    assert "TOP/padzone" not in physical.hier.index   # flagged -> no node at all
    assert physical.hier.loc["TOP", "count"] == 1     # only C1 is counted


def _sample_data(sample_dir):
    """The fixture's JSON, already parsed - what the EDA flows hand the pipeline."""
    with open(os.path.join(sample_dir, "instance_info.json"), encoding="utf-8") as fh:
        inst = json.load(fh)
    with open(os.path.join(sample_dir, "cell_info.json"), encoding="utf-8") as fh:
        cells = json.load(fh)
    return inst, cells


def test_build_design_from_in_memory_data(sample_dir):
    """In-memory input (a converted DEF or netlist) must match the file-based build."""
    inst, cells = _sample_data(sample_dir)
    from_path = build_design([os.path.join(sample_dir, "instance_info.json")],
                             os.path.join(sample_dir, "cell_info.json"))
    from_data = build_design([inst], cells)
    pd.testing.assert_frame_equal(from_path.hier, from_data.hier)
    assert from_path.roots == from_data.roots


def test_load_or_build_skips_the_cache_for_in_memory_data(sample_dir, tmp_path):
    """There is no file to key a pickle on, so no cache is read or written."""
    inst, cells = _sample_data(sample_dir)
    cache = tmp_path / "cache"
    data = load_or_build([inst], cells, cache_dir=str(cache))
    assert list(data.hier.index)
    assert not cache.exists(), "in-memory input must not write a cache"

# -- repeated metric reads and shared loading ----------------------------------------

def _count_metric_computes(monkeypatch):
    from vlsi_viewer import metrics as metrics_mod

    calls = []
    original = metrics_mod.ig.compute_values

    def wrapped(compute, sums, design_totals=None):
        calls.append(compute)
        return original(compute, sums, design_totals)

    monkeypatch.setattr(metrics_mod.ig, "compute_values", wrapped)
    return calls


def test_metric_values_are_cached_per_include_macros(sample_dir, monkeypatch):
    inst = os.path.join(sample_dir, "instance_info.json")
    cell = os.path.join(sample_dir, "cell_info.json")
    design = build_design([inst], cell)
    calls = _count_metric_computes(monkeypatch)

    first = design.metric_values(False)
    n_std = len(schema.STD_METRICS)
    assert len(calls) == n_std
    again = design.metric_values(False)
    assert again is first or again.equals(first)
    assert len(calls) == n_std

    with_macros = design.metric_values(True)
    n_macro = len(schema.METRICS) - n_std
    assert len(calls) == n_std + n_macro
    design.metric_values(True)
    assert len(calls) == n_std + n_macro
    assert list(with_macros.columns) != list(first.columns)


def test_diff_table_reuses_cached_metric_values(sample_dir, monkeypatch):
    from vlsi_viewer.metrics import diff_table

    inst = os.path.join(sample_dir, "instance_info.json")
    cell = os.path.join(sample_dir, "cell_info.json")
    d1 = build_design([inst], cell)
    d2 = build_design([inst], cell)
    calls = _count_metric_computes(monkeypatch)

    diff_table(d1, d2, False)
    n = len(calls)
    assert n == 2 * len(schema.STD_METRICS)
    diff_table(d1, d2, False)
    assert len(calls) == n


def test_physical_and_design_share_one_input_load(tmp_path, monkeypatch):
    from vlsi_viewer import metrics as metrics_mod
    from vlsi_viewer.physical import build_physical

    (tmp_path / "cell.json").write_text(json.dumps({
        "C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    (tmp_path / "top.json").write_text(json.dumps({
        "top_name": "TOP",
        "boundary": [(0, 0), (20, 20)],
        "instances": {"c": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
    }))
    cell = str(tmp_path / "cell.json")
    top = str(tmp_path / "top.json")
    expected = metrics_mod.build_design([top], cell)

    calls = []
    orig_block = metrics_mod.load_block
    orig_cells = metrics_mod.load_cell_info
    monkeypatch.setattr(metrics_mod, "load_block",
                        lambda src: calls.append("block") or orig_block(src))
    monkeypatch.setattr(metrics_mod, "load_cell_info",
                        lambda src: calls.append("cell") or orig_cells(src))
    loaded = metrics_mod.load_inputs([top], cell)
    design = metrics_mod.build_design([top], cell, loaded=loaded)
    physical = build_physical([top], cell, grid_size=4.0, loaded=loaded)

    assert calls == ["block", "cell"]
    pd.testing.assert_frame_equal(design.hier, expected.hier)
    assert physical.top_name == "TOP"
    assert physical._geom.shape[0] == 1


def test_cache_without_instance_table_is_rebuilt(sample_dir, tmp_path):
    import pickle
    from vlsi_viewer.metrics import DesignData

    inst = os.path.join(sample_dir, "instance_info.json")
    cell = os.path.join(sample_dir, "cell_info.json")
    cache = tmp_path / "cache"
    d1 = load_or_build([inst], cell, cache_dir=str(cache))
    pkl = next(cache.glob("*.pkl"))
    # Simulate a pre-refactor pickle: same hierarchy, no compact instance table.
    legacy = DesignData(d1.hier, d1.missing_cells, d1.children,
                        d1.instance_paths, d1.cell_path, has_power=d1.has_power)
    with open(pkl, "wb") as fh:
        pickle.dump(legacy, fh)
    d2 = load_or_build([inst], cell, cache_dir=str(cache))
    assert d2.instances is not None
    pd.testing.assert_frame_equal(d1.metric_values(), d2.metric_values())
