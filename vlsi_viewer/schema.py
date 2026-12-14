"""Declarative schema: input attribute specs and the metric registry.

Adding a new input attribute or a new metric is a one-place change here:
- new attribute -> append one :class:`AttrSpec` to ``INSTANCE_ATTRS`` or ``CELL_ATTRS``.
- new metric     -> append one :class:`MetricSpec` to ``METRICS`` (its compute
  function reads raw aggregate columns produced by ``metrics.py``).
"""
from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class AttrSpec:
    """One input attribute: name, type, and the missing-value default."""
    name: str
    type: str          # "bool" | "int" | "float" | "str"
    default: object


# instance_info.json value fields (key = leaf_instance_name).
INSTANCE_ATTRS = [
    AttrSpec("cell_name", "str", None),  # join key; None => missing cell
    AttrSpec("dynamic_power", "float", 0.0),
    AttrSpec("leakage_power", "float", 0.0),
    AttrSpec("orient", "str", ""),
    AttrSpec("location_x", "float", 0.0),
    AttrSpec("location_y", "float", 0.0),
    AttrSpec("is_physical_only", "bool", False),
]

# Attributes that can differ between two placements of one block: switching activity is
# a property of where the block is used, not of the block. Everything else in
# INSTANCE_ATTRS describes the block definition and is shared by every placement, so a
# flattened fill of one of those is only safe when the block has a single placement.
PLACEMENT_ATTRS = ("leakage_power", "dynamic_power")

# cell_info.json value fields (key = cell_name).
CELL_ATTRS = [
    AttrSpec("area", "float", 0.0),
    AttrSpec("size_x", "float", 0.0),
    AttrSpec("size_y", "float", 0.0),
    AttrSpec("is_combinational_cell", "bool", False),
    AttrSpec("is_pulse_latch", "bool", False),
    AttrSpec("is_register_cell", "bool", False),
    AttrSpec("register_bit_count", "int", 0),
    AttrSpec("drive_size", "int", 0),
    AttrSpec("is_SVT", "bool", False),
    AttrSpec("is_LVT", "bool", False),
    AttrSpec("is_ULVT", "bool", False),
    AttrSpec("is_sram", "bool", False),
    AttrSpec("is_macro", "bool", False),
    AttrSpec("is_buffer", "bool", False),
    AttrSpec("is_inverter", "bool", False),
    AttrSpec("is_clock_cell", "bool", False),
    AttrSpec("is_integrated_clock_gating_cell", "bool", False),
    # Physical-only cells (FILL/TAP/DCAP/...) are real area but carry no logic: they
    # count in the density heat map only, and are excluded from the other maps, the
    # hierarchy tree, the contour and the Density% metric. Set here so a cell library
    # marks a cell once instead of every instance of it.
    AttrSpec("is_physical_only", "bool", False),
]


def _ratio(num: pd.Series, den: pd.Series) -> pd.Series:
    """Divide two series, mapping inf/NaN from 0/0 or x/0 to NaN."""
    with np.errstate(divide="ignore", invalid="ignore"):
        r = num / den
    return r.replace([np.inf, -np.inf], np.nan)


# Raw aggregate columns (produced by metrics._flatten) that metrics read from.
def _m_area(g):    return g["area"]
def _m_count(g):   return g["count"]
def _m_ulvt(g):    return _ratio(g["ulvt_area"], g["area"])
def _m_mb(g):      return _ratio(g["mb_bits"], g["reg_bits"])
def _m_d1d2(g):    return _ratio(g["d1d2_count"], g["count"])
def _m_bi_count(g): return g["bi_count"]
def _m_bi_area(g): return g["bi_area"]
def _m_bits(g):    return g["reg_bits"]
def _m_pul(g): return g["pul_count"]
def _m_ckb(g): return g["ckb_count"]
def _m_icg(g): return g["icg_count"]
def _m_leakage(g): return g["leakage_power"]
def _m_dynamic(g): return g["dynamic_power"]
def _m_bi_dynamic(g): return g["bi_dynamic_power"]
def _m_total_power(g): return g["dynamic_power"] + g["leakage_power"]
def _m_comb_dynamic(g): return g["comb_dynamic_power"]
def _m_seq_dynamic(g): return g["seq_dynamic_power"]
def _m_clock_dynamic(g): return g["clock_dynamic_power"]
def _m_macro_dynamic(g): return g["macro_dynamic_power"]
def _m_comb_leakage(g): return g["comb_leakage_power"]
def _m_seq_leakage(g): return g["seq_leakage_power"]
def _m_clock_leakage(g): return g["clock_leakage_power"]
def _m_macro_leakage(g): return g["macro_leakage_power"]


def _design_total(g, col: str) -> float:
    """The design-wide total used by the power ratios.

    Region frames are one row and carry the design totals in ``attrs["design_totals"]``;
    the hierarchy frame carries every node, so the top-level total is the sum over rows
    with ``parent == ""``.
    """
    totals = getattr(g, "attrs", {}).get("design_totals")
    if totals is not None:
        return float(totals.get(col, float("nan")))
    if "parent" in g.columns:
        roots = g[g["parent"] == ""]
        if col == "total_power":
            return float(roots["dynamic_power"].sum() + roots["leakage_power"].sum())
        return float(roots[col].sum())
    return float("nan")


def _ratio_to_design(g, col: str) -> pd.Series:
    """``g[col] / design total`` (share of design total; NaN when the total is 0)."""
    total = _design_total(g, col)
    if pd.isna(total):
        return pd.Series(float("nan"), index=g.index)
    numerator = (g["dynamic_power"] + g["leakage_power"]
                 if col == "total_power" else g[col])
    return _ratio(numerator, pd.Series(total, index=g.index))


def _m_dyn_ratio(g): return _ratio_to_design(g, "dynamic_power")
def _m_lk_ratio(g): return _ratio_to_design(g, "leakage_power")
def _m_total_ratio(g): return _ratio_to_design(g, "total_power")
def _m_macro_count(g): return g["macro_count"]
def _m_macro_area(g):  return g["macro_area"]


@dataclass(frozen=True)
class MetricSpec:
    """One metric: how it is identified, labelled, formatted, and computed."""
    key: str
    label: str
    kind: str          # "count" | "area" | "percent" | "power"
    is_macro: bool
    compute: Callable[[pd.DataFrame], pd.Series]
    gradient: str = None   # None | "lower_better" | "higher_better" (quality bar color)
    group: str = "common"  # "common" | "power" (which tree metric group it belongs to)


METRICS = [
    # Common metrics (standard cells, excluding macros and physical-only).
    MetricSpec("area", "Area", "area", False, _m_area),
    MetricSpec("count", "Count", "count", False, _m_count),
    MetricSpec("ulvt_ratio", "ULVT%", "percent", False, _m_ulvt, "lower_better"),
    MetricSpec("mb_ratio", "MB%", "percent", False, _m_mb, "higher_better"),
    MetricSpec("d1d2_ratio", "D1D2%", "percent", False, _m_d1d2, "higher_better"),
    MetricSpec("bits", "bit count", "count", False, _m_bits),
    MetricSpec("ckb_count", "CKB Cnt", "count", False, _m_ckb),
    MetricSpec("icg_count", "ICG Cnt", "count", False, _m_icg),
    MetricSpec("pul_count", "PUL Cnt", "count", False, _m_pul),
    MetricSpec("bi_count", "B/I Cnt", "count", False, _m_bi_count),
    MetricSpec("bi_area", "B/I Area", "area", False, _m_bi_area),
    MetricSpec("macro_count", "Macro Cnt", "count", True, _m_macro_count),
    MetricSpec("macro_area", "Macro Area", "area", True, _m_macro_area),
    # Power metrics (macros included; physical-only and missing instances excluded).
    MetricSpec("dynamic_power", "Dynamic", "power", False, _m_dynamic, group="power"),
    MetricSpec("leakage_power", "Leakage", "power", False, _m_leakage, group="power"),
    MetricSpec("total_power", "Total", "power", False, _m_total_power, group="power"),
    MetricSpec("comb_dynamic_power", "Comb Dyn", "power", False, _m_comb_dynamic,
               group="power"),
    MetricSpec("seq_dynamic_power", "Seq Dyn", "power", False, _m_seq_dynamic,
               group="power"),
    MetricSpec("clock_dynamic_power", "Clock Dyn", "power", False, _m_clock_dynamic,
               group="power"),
    MetricSpec("macro_dynamic_power", "Macro Dyn", "power", False, _m_macro_dynamic,
               group="power"),
    MetricSpec("bi_dynamic_power", "B/I Dyn", "power", False, _m_bi_dynamic,
               group="power"),
    MetricSpec("comb_leakage_power", "Comb Lk", "power", False, _m_comb_leakage,
               group="power"),
    MetricSpec("seq_leakage_power", "Seq Lk", "power", False, _m_seq_leakage,
               group="power"),
    MetricSpec("clock_leakage_power", "Clock Lk", "power", False, _m_clock_leakage,
               group="power"),
    MetricSpec("macro_leakage_power", "Macro Lk", "power", False, _m_macro_leakage,
               group="power"),
    MetricSpec("dyn_ratio", "Dyn Ratio", "percent", False, _m_dyn_ratio,
               group="power"),
    MetricSpec("lk_ratio", "Lk Ratio", "percent", False, _m_lk_ratio,
               group="power"),
    MetricSpec("total_ratio", "Total Ratio", "percent", False, _m_total_ratio,
               group="power"),
]

STD_METRICS = [m for m in METRICS if not m.is_macro]
MACRO_METRICS = [m for m in METRICS if m.is_macro]
METRIC_GROUPS = ("common", "power")
POWER_METRIC_KEYS = tuple(m.key for m in METRICS if m.group == "power")


def metrics_for(include_macros: bool = False, group: str = "common"):
    """Metric specs of one group, in registry order.

    Macro metrics (Macro Cnt / Macro Area) are in the common group and appear only when
    ``include_macros``; power metrics already include macros in their sums and are always
    listed in full.
    """
    if group not in METRIC_GROUPS:
        raise ValueError(f"unknown metric group {group!r}; expected one of {METRIC_GROUPS}")
    return [m for m in METRICS
            if m.group == group and (include_macros or not m.is_macro)]

# Mutable gradient ranges (defaults) keyed by metric key.
_GRADIENT_RANGES = {
    "ulvt_ratio": [0.0, 0.35],
    "mb_ratio": [0.50, 0.90],
    "d1d2_ratio": [0.55, 0.90],
    "density": [0.20, 0.65],   # physical-mode hierarchy density (higher better)
}
# default range for compare-mode relative-difference columns (ΔX%)
for _m in METRICS:
    _GRADIENT_RANGES.setdefault(_m.key + "_rel", [-0.5, 0.5])


def gradient_range(key: str):
    """Return the current (min, max) gradient range for a metric."""
    lo, hi = _GRADIENT_RANGES.get(key, (0.0, 1.0))
    return float(lo), float(hi)


def set_gradient_range(key: str, lo: float, hi: float):
    """Set a metric's gradient range; requires lo <= hi."""
    if lo > hi:
        raise ValueError("gradient range requires min <= max")
    _GRADIENT_RANGES[key] = [float(lo), float(hi)]


_METRIC_BY_KEY = {m.key: m for m in METRICS}


def metric_by_key(key: str) -> MetricSpec:
    return _METRIC_BY_KEY[key]


def format_metric(kind: str, value) -> str:
    """Render a metric scalar for display. NaN/inf/None -> em dash."""
    if value is None:
        return "—"
    try:
        if pd.isna(value) or np.isinf(value):
            return "—"
    except (TypeError, ValueError):
        pass
    if kind == "percent":
        return f"{value * 100:.2f}%"
    if kind in ("area", "power"):
        return f"{value:,.2f}"
    return f"{int(value):,}"


def diff_values(kind: str, v1, v2):
    """Return ``(delta_abs, delta_rel)`` for two versions of a metric.

    ``delta_abs`` is in native units, except percent metrics use percentage
    points. ``delta_rel`` is a fraction (None when v1 is zero or either side
    is undefined).
    """
    if v1 is None or v2 is None:
        return (None, None)
    try:
        if pd.isna(v1) or pd.isna(v2) or np.isinf(v1) or np.isinf(v2):
            return (None, None)
    except (TypeError, ValueError):
        pass
    d = v2 - v1
    d_abs = d * 100.0 if kind == "percent" else d
    if v1 == 0:
        return (d_abs, None)
    return (d_abs, (v2 - v1) / v1)


def format_delta_abs(kind: str, value) -> str:
    """Render a signed absolute delta (percent metrics -> percentage points)."""
    if value is None:
        return "—"
    try:
        if pd.isna(value) or np.isinf(value):
            return "—"
    except (TypeError, ValueError):
        pass
    if kind == "count":
        return f"{int(value):+,}"
    if kind in ("area", "power"):
        return f"{value:+,.2f}"
    return f"{value:+.2f}pt"


def format_delta_rel(value) -> str:
    """Render a signed relative delta as a percentage."""
    if value is None:
        return "—"
    try:
        if pd.isna(value) or np.isinf(value):
            return "—"
    except (TypeError, ValueError):
        pass
    return f"{value * 100:+.2f}%"
