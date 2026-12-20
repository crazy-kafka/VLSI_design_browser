"""Declarative schema: input attribute specs and the metric registry.

Builtin Common/Power metrics are definitions in ``builtin_metrics.json``:
each is an instance group (population predicate) plus one of the 12 computation
methods in :mod:`vlsi_viewer.instance_groups`. Custom metrics use the same
definitions supplied by the user. This module turns definitions into
:class:`MetricSpec` display specs and owns formatting.
"""
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from . import instance_groups as ig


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


@dataclass(frozen=True)
class MetricSpec:
    """One metric: identity, display metadata and its group + computation."""
    key: str
    label: str
    kind: str          # "count" | "area" | "percent" | "power"
    is_macro: bool = False
    group: str = "common"       # "common" | "power" | "custom"
    gradient: Optional[str] = None   # None | "lower_better" | "higher_better"
    compute: str = ""
    instance_group: str = ""
    range_key: Optional[str] = None  # key used for the gradient range

    def __post_init__(self):
        if self.range_key is None:
            object.__setattr__(self, "range_key", self.key)


def _spec_from_definition(metric: ig.MetricDef) -> MetricSpec:
    compute = ig.COMPUTES[metric.compute]
    range_key = compute.gradient_key if metric.metric_group == "custom" else metric.key
    return MetricSpec(
        key=metric.spec_key,
        label=metric.name,
        kind=compute.kind,
        is_macro=(metric.show == "include_macros"),
        group=metric.metric_group,
        gradient=compute.gradient,
        compute=metric.compute,
        instance_group=metric.instance_group,
        range_key=range_key,
    )


BUILTIN_CONFIG = ig.load_builtin_config()
METRICS = [_spec_from_definition(m) for m in BUILTIN_CONFIG.metrics]
STD_METRICS = [m for m in METRICS if not m.is_macro]
MACRO_METRICS = [m for m in METRICS if m.is_macro]
METRIC_GROUPS = ("common", "power", "custom")
POWER_METRIC_KEYS = tuple(m.key for m in METRICS if m.group == "power")


def specs_from_config(config: ig.MetricConfig, metric_group: Optional[str] = None):
    """Metric specs for a user config, in definition order."""
    metrics = config.metrics
    if metric_group is not None:
        metrics = [m for m in metrics if m.metric_group == metric_group]
    return [_spec_from_definition(m) for m in metrics]


def specs_for(include_macros: bool = False, metric_group: str = "common",
              custom_config=None):
    """Metric specs of one group, in registry/definition order.

    Builtin Common/Power specs come from ``builtin_metrics.json``; macro columns
    (``show == "include_macros"``) appear in Common only when
    ``include_macros``. ``custom`` specs come from ``custom_config`` and are
    never hidden by the macro toggle.
    """
    if metric_group not in METRIC_GROUPS:
        raise ValueError(
            f"unknown metric group {metric_group!r}; expected one of {METRIC_GROUPS}")
    if metric_group == "custom":
        if custom_config is None:
            return []
        return specs_from_config(custom_config, "custom")
    return [m for m in METRICS
            if m.group == metric_group and (include_macros or not m.is_macro)]


def metrics_for(include_macros: bool = False, group: str = "common"):
    """Builtin-only compatibility wrapper around :func:`specs_for`."""
    if group not in ("common", "power"):
        raise ValueError(
            f"unknown metric group {group!r}; expected one of {METRIC_GROUPS}")
    return specs_for(include_macros, group)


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
