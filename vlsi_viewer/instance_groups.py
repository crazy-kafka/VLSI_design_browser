"""Instance groups, metric definitions, config I/O and the metric engine.

A metric is a named output of an instance group (a population predicate) and one
of the builtin computation methods. Builtin Common/Power metrics and user-defined
custom metrics use the same definitions and the same code path.
"""
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional, Sequence

import numpy as np


# ---------------------------------------------------------------------------
# Attribute and computation catalogs
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AttrSpec:
    """One matchable attribute: name, JSON-level type, panel section."""
    name: str
    dtype: str          # "str" | "int" | "float" | "bool"
    section: str


@dataclass(frozen=True)
class ComputeSpec:
    """One computation method: display metadata and result kind."""
    name: str
    label: str
    kind: str           # "count" | "area" | "percent" | "power"
    gradient: Optional[str] = None
    gradient_key: Optional[str] = None
    needs_power: bool = False

    def __post_init__(self):
        if self.gradient_key is None:
            key = {
                "ULVT_ratio": "ulvt_ratio",
                "D1D2_ratio": "d1d2_ratio",
                "dynamic_ratio": "dyn_ratio",
                "leakage_ratio": "lk_ratio",
                "bit_count": "bits",
            }.get(self.name, self.name)
            object.__setattr__(self, "gradient_key", key)


def _catalog():
    out = {}

    def add(section, dtype, names):
        for name in names:
            out[name] = AttrSpec(name, dtype, section)

    add("Names", "str", ["instance_name", "cell_name"])
    add("Counts", "int", ["drive_size", "register_bit_count"])
    add("Measures", "float",
        ["area", "size_x", "size_y", "dynamic_power", "leakage_power"])
    add("Cell flags", "bool", [
        "is_combinational_cell", "is_pulse_latch", "is_register_cell",
        "is_SVT", "is_LVT", "is_ULVT", "is_sram", "is_macro",
        "is_buffer", "is_inverter", "is_clock_cell",
        "is_integrated_clock_gating_cell",
    ])
    return out


GROUP_ATTRS = _catalog()

COMPUTES = {
    spec.name: spec for spec in [
        ComputeSpec("area", "Area (sum)", "area"),
        ComputeSpec("count", "Count", "count"),
        ComputeSpec("ULVT_ratio", "ULVT ratio", "percent", "lower_better"),
        ComputeSpec("mb_ratio", "MB ratio", "percent", "higher_better"),
        ComputeSpec("D1D2_ratio", "D1D2 ratio", "percent", "higher_better"),
        ComputeSpec("bit_count", "Bit count", "count"),
        ComputeSpec("dynamic_power", "Dynamic power (sum)", "power", needs_power=True),
        ComputeSpec("leakage_power", "Leakage power (sum)", "power", needs_power=True),
        ComputeSpec("total_power", "Total power (sum)", "power", needs_power=True),
        ComputeSpec("dynamic_ratio", "Dynamic ratio", "percent", needs_power=True),
        ComputeSpec("leakage_ratio", "Leakage ratio", "percent", needs_power=True),
        ComputeSpec("total_ratio", "Total ratio", "percent", needs_power=True),
    ]
}

_INSTANCE_ATTRS = ("instance_name", "dynamic_power", "leakage_power")
_METRIC_GROUPS_BUILTIN = ("common", "power")
_METRIC_GROUPS_USER = ("custom",)
_SHOWS = ("always", "include_macros")


# ---------------------------------------------------------------------------
# Definitions
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class InstanceGroupDef:
    """A named population: OR-ed conditions, each an AND of attribute constraints."""
    name: str
    match: tuple = ()


@dataclass(frozen=True)
class MetricDef:
    """A named metric: one instance group + one computation."""
    name: str
    metric_group: str
    instance_group: str
    compute: str
    key: Optional[str] = None
    show: str = "always"

    @property
    def spec_key(self):
        if self.metric_group == "custom":
            return "custom:" + self.name
        return self.key or self.name


@dataclass(frozen=True)
class MetricConfig:
    """Definitions from one config file (builtin or user)."""
    instance_groups: tuple = ()
    metrics: tuple = ()

    def group(self, name: str) -> Optional[InstanceGroupDef]:
        for group in self.instance_groups:
            if group.name == name:
                return group
        return None

    def metrics_for_group(self, name: str) -> tuple:
        return tuple(m for m in self.metrics if m.instance_group == name)


def default_metric_name(group_name: str, compute: str) -> str:
    return f"{group_name}_{compute}"


# ---------------------------------------------------------------------------
# Config validation and I/O
# ---------------------------------------------------------------------------

def _clean_name(value, what):
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a non-empty string")
    name = value.strip()
    if not name:
        raise ValueError(f"{what} must be a non-empty string")
    return name


def _parse_constraint(attr: str, value):
    spec = GROUP_ATTRS[attr]
    if spec.dtype == "bool":
        if not isinstance(value, bool):
            raise ValueError(
                f"condition on {attr!r} must be a boolean true/false, got {value!r}")
        return value
    if spec.dtype == "str":
        if not isinstance(value, dict) or "regex" not in value:
            raise ValueError(
                f"condition on {attr!r} must be {{\"regex\": \"...\"}}")
        if set(value) - {"regex"}:
            raise ValueError(
                f"condition on {attr!r} has an unknown constraint key")
        pattern = value["regex"]
        if not isinstance(pattern, str):
            raise ValueError(f"regex for {attr!r} must be a string")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"invalid regex for {attr!r}: {exc}") from None
        return {"regex": pattern}
    # int / float min-max
    if not isinstance(value, dict):
        raise ValueError(
            f"condition on {attr!r} must be a min/max object, got {value!r}")
    unknown = set(value) - {"min", "max"}
    if unknown:
        raise ValueError(
            f"unknown bound {sorted(unknown)[0]!r} for {attr!r}")
    if not value:
        raise ValueError(f"condition on {attr!r} needs a min or max bound")
    out = {}
    for bound in ("min", "max"):
        if bound not in value:
            continue
        raw = value[bound]
        if spec.dtype == "int":
            if not isinstance(raw, int) or isinstance(raw, bool):
                raise ValueError(
                    f"{bound} for {attr!r} must be an integer, got {raw!r}")
            out[bound] = raw
        else:
            if not isinstance(raw, (int, float)) or isinstance(raw, bool):
                raise ValueError(
                    f"{bound} for {attr!r} must be a number, got {raw!r}")
            out[bound] = float(raw)
    if "min" in out and "max" in out and out["min"] > out["max"]:
        raise ValueError(f"min > max for {attr!r}")
    return out


def _parse_match(raw, group_name, user):
    if not isinstance(raw, list):
        raise ValueError(f"instance group {group_name!r} needs a 'match' list")
    if not raw:
        if user:
            raise ValueError(
                f"instance group {group_name!r} has an empty match list")
        return ()
    clauses = []
    for index, clause in enumerate(raw, start=1):
        if not isinstance(clause, dict):
            raise ValueError(
                f"condition {index} of {group_name!r} must be an object")
        if not clause:
            raise ValueError(
                f"empty condition {index} in instance group {group_name!r}")
        parsed = {}
        for attr, constraint in clause.items():
            if attr not in GROUP_ATTRS:
                raise ValueError(
                    f"unknown attribute {attr!r} in instance group {group_name!r}")
            parsed[attr] = _parse_constraint(attr, constraint)
        clauses.append(parsed)
    return tuple(clauses)


def parse_metric_config(data, user: bool = True) -> MetricConfig:
    """Validate a parsed JSON config and return frozen definitions.

    ``user=True`` accepts only custom metrics and non-empty match lists;
    ``user=False`` is the builtin reader (common/power metrics, required keys,
    empty match allowed for all-logic groups).
    """
    if not isinstance(data, dict):
        raise ValueError("metric config must be a JSON object")
    if "metrics" not in data or not isinstance(data["metrics"], list):
        raise ValueError("metric config needs a 'metrics' list")
    if "instance_group" not in data or not isinstance(data["instance_group"], list):
        raise ValueError("metric config needs an 'instance_group' list")

    groups = []
    seen_groups = {}
    for entry in data["instance_group"]:
        if not isinstance(entry, dict):
            raise ValueError("each instance_group entry must be an object")
        name = _clean_name(entry.get("name"), "instance group name")
        folded = name.casefold()
        if folded in seen_groups:
            raise ValueError(f"duplicate instance group name {name!r}")
        seen_groups[folded] = name
        if "match" not in entry:
            raise ValueError(f"instance group {name!r} needs a 'match' list")
        clauses = _parse_match(entry["match"], name, user)
        groups.append(InstanceGroupDef(name, clauses))

    group_names = {g.name for g in groups}
    metrics = []
    seen_metrics = {}
    seen_computations = set()
    for entry in data["metrics"]:
        if not isinstance(entry, dict):
            raise ValueError("each metrics entry must be an object")
        name = _clean_name(entry.get("name"), "metric name")
        folded = name.casefold()
        if folded in seen_metrics:
            raise ValueError(f"duplicate metric name {name!r}")
        seen_metrics[folded] = name
        metric_group = entry.get("metric_group")
        allowed = _METRIC_GROUPS_USER if user else _METRIC_GROUPS_BUILTIN
        if metric_group not in allowed:
            expected = "custom" if user else "common or power"
            raise ValueError(
                f"metric {name!r} has invalid metric_group {metric_group!r}; "
                f"expected {expected}")
        group_name = _clean_name(entry.get("instance_group"), "instance_group")
        if group_name not in group_names:
            raise ValueError(
                f"metric {name!r} references unknown instance group {group_name!r}")
        compute = entry.get("compute")
        if compute not in COMPUTES:
            raise ValueError(f"metric {name!r} has unknown compute {compute!r}")
        if (group_name, compute) in seen_computations:
            raise ValueError(
                f"duplicate computation {compute!r} for instance group {group_name!r}")
        seen_computations.add((group_name, compute))
        key = entry.get("key")
        if key is not None:
            key = _clean_name(key, "metric key")
        if not user and not key:
            raise ValueError(f"builtin metric {name!r} needs a non-empty 'key'")
        show = entry.get("show", "always")
        if show not in _SHOWS:
            raise ValueError(
                f"metric {name!r} has invalid show {show!r}; "
                f"expected 'always' or 'include_macros'")
        metrics.append(MetricDef(name, metric_group, group_name, compute,
                                 key=key, show=show))

    return MetricConfig(tuple(groups), tuple(metrics))


def _config_to_dict(config: MetricConfig, user: bool) -> dict:
    groups = []
    for group in config.instance_groups:
        groups.append({
            "name": group.name,
            "match": [_copy_constraint(c) for c in group.match],
        })
    metrics = []
    for metric in config.metrics:
        entry = {
            "name": metric.name,
            "metric_group": metric.metric_group,
            "instance_group": metric.instance_group,
            "compute": metric.compute,
        }
        if not user:
            if metric.key:
                entry["key"] = metric.key
            if metric.show != "always":
                entry["show"] = metric.show
        elif metric.show != "always":
            entry["show"] = metric.show
        metrics.append(entry)
    return {"metrics": metrics, "instance_group": groups}


def _copy_constraint(constraint):
    return {k: (dict(v) if isinstance(v, dict) else v)
            for k, v in constraint.items()}


def metric_config_text(config: MetricConfig, user: bool = True) -> str:
    return json.dumps(_config_to_dict(config, user), indent=2,
                      ensure_ascii=False) + "\n"


def load_metric_config(path, user: bool = True) -> MetricConfig:
    with open(path, "r", encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid metric config JSON: {exc}") from None
    return parse_metric_config(data, user=user)


def write_metric_config(path, config: MetricConfig, user: bool = True) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(metric_config_text(config, user=user))


def builtin_config_path() -> Path:
    return Path(__file__).with_name("builtin_metrics.json")


def load_builtin_config() -> MetricConfig:
    return load_metric_config(builtin_config_path(), user=False)


# ---------------------------------------------------------------------------
# Instance views and matching
# ---------------------------------------------------------------------------

@dataclass
class InstanceView:
    """Per-instance arrays plus a cell-code table shared by predicate matching.

    All arrays except ``cell_attrs`` values are indexed by instance (length N).
    ``cell_attrs[attr]`` is indexed by cell code (length C); ``cell_codes`` maps
    each instance onto it. ``valid`` selects the logic population (known,
    non-physical-only instances).
    """
    paths: np.ndarray
    cell_codes: np.ndarray
    cell_attrs: Mapping[str, np.ndarray]
    dynamic_power: np.ndarray
    leakage_power: np.ndarray
    valid: np.ndarray

    def __post_init__(self):
        self.paths = np.asarray(self.paths, dtype=object)
        self.cell_codes = np.asarray(self.cell_codes)
        self.dynamic_power = np.asarray(self.dynamic_power, dtype=np.float64)
        self.leakage_power = np.asarray(self.leakage_power, dtype=np.float64)
        self.valid = np.asarray(self.valid, dtype=bool)

    def select(self, indices) -> "InstanceView":
        return InstanceView(
            self.paths[indices], self.cell_codes[indices], self.cell_attrs,
            self.dynamic_power[indices], self.leakage_power[indices],
            self.valid[indices])


def _value_mask(values, spec: AttrSpec, constraint):
    if spec.dtype == "str":
        pattern = re.compile(constraint["regex"])
        return np.fromiter(
            (pattern.search(v) is not None if isinstance(v, str) else False
             for v in values),
            dtype=bool, count=len(values))
    arr = np.asarray(values)
    if spec.dtype == "bool":
        return arr.astype(bool, copy=False) == bool(constraint)
    out = np.ones(len(arr), dtype=bool)
    if spec.dtype == "int":
        if "min" in constraint:
            out &= arr >= constraint["min"]
        if "max" in constraint:
            out &= arr <= constraint["max"]
        return out
    # float: NaN compares false, so it never satisfies a bound
    if "min" in constraint:
        out &= arr.astype(np.float64) >= constraint["min"]
    if "max" in constraint:
        out &= arr.astype(np.float64) <= constraint["max"]
    return out


def _cell_mask(view: InstanceView, attr: str, spec: AttrSpec, constraint):
    cell_values = view.cell_attrs[attr]
    return _value_mask(cell_values, spec, constraint)


def match_mask(group: InstanceGroupDef, view: InstanceView) -> np.ndarray:
    """Boolean mask over ``view``: true for logic instances matching the group.

    An empty condition list matches every logic instance. Within a condition
    the attributes are AND-ed; conditions are OR-ed. Untouched attributes are
    simply absent from the condition.
    """
    valid = view.valid
    n = len(view.cell_codes)
    if not group.match:
        return valid.copy()
    out = np.zeros(n, dtype=bool)
    codes = view.cell_codes
    for clause in group.match:
        clause_mask = np.ones(n, dtype=bool)
        for attr, constraint in clause.items():
            spec = GROUP_ATTRS[attr]
            if attr == "instance_name":
                m = _value_mask(view.paths, spec, constraint)
            elif attr == "dynamic_power":
                m = _value_mask(view.dynamic_power, spec, constraint)
            elif attr == "leakage_power":
                m = _value_mask(view.leakage_power, spec, constraint)
            else:
                cell_mask = _cell_mask(view, attr, spec, constraint)
                m = np.zeros(n, dtype=bool)
                if len(cell_mask):
                    ok = (codes >= 0) & (codes < len(cell_mask))
                    m[ok] = cell_mask[codes[ok]]
            clause_mask &= m
            if not clause_mask.any():
                break
        out |= clause_mask
    return out & valid


# ---------------------------------------------------------------------------
# Sums and computations
# ---------------------------------------------------------------------------

_SUM_KEYS = ("count", "area", "ulvt_area", "reg_bits", "mb_bits",
             "d1d2_count", "dynamic_power", "leakage_power")


def sums_to_nodes(view: InstanceView, mask, node_index, n_nodes: int,
                  weights=None) -> dict:
    """Aggregate matched-instance contributions into ``n_nodes`` buckets.

    Counts stay unweighted; area, bits and power are multiplied by ``weights``
    when given (the region tree's overlap fractions). ``node_index`` maps each
    instance to its bucket.
    """
    mask = np.asarray(mask, dtype=bool)
    node_index = np.asarray(node_index)
    idx = np.flatnonzero(mask)
    dest = node_index[idx]
    n_nodes = int(n_nodes)
    empty = {key: np.zeros(n_nodes, dtype=np.float64) for key in _SUM_KEYS}
    if len(idx) == 0:
        empty["count"] = np.zeros(n_nodes, dtype=np.int64)
        empty["d1d2_count"] = np.zeros(n_nodes, dtype=np.int64)
        return empty

    if weights is None:
        w = np.ones(len(idx), dtype=np.float64)
    else:
        w = np.asarray(weights, dtype=np.float64)[idx]

    def acc(values):
        vals = np.asarray(values, dtype=np.float64)
        # Match the old pandas aggregation: NaN inputs contribute 0 (skipna).
        vals = np.where(np.isnan(vals), 0.0, vals)
        return np.bincount(dest, weights=vals * w,
                           minlength=n_nodes).astype(np.float64)

    codes = view.cell_codes[idx]
    attrs = view.cell_attrs
    area = attrs["area"][codes].astype(np.float64)
    is_ulvt = attrs["is_ULVT"][codes].astype(bool)
    is_reg = attrs["is_register_cell"][codes].astype(bool)
    bits_raw = attrs["register_bit_count"][codes].astype(np.float64)
    bits = np.where(is_reg, bits_raw, 0.0)
    mb = is_reg & (bits_raw > 1)
    drive = attrs["drive_size"][codes]

    counts = np.bincount(dest, minlength=n_nodes).astype(np.int64)
    d1d2 = np.bincount(dest[drive <= 2], minlength=n_nodes).astype(np.int64)
    return {
        "count": counts,
        "area": acc(area),
        "ulvt_area": acc(np.where(is_ulvt, area, 0.0)),
        "reg_bits": acc(bits),
        "mb_bits": acc(np.where(mb, bits_raw, 0.0)),
        "d1d2_count": d1d2,
        "dynamic_power": acc(view.dynamic_power[idx]),
        "leakage_power": acc(view.leakage_power[idx]),
    }


def group_node_sums(group: InstanceGroupDef, view: InstanceView, node_index,
                    n_nodes: int, weights=None) -> dict:
    mask = match_mask(group, view)
    return sums_to_nodes(view, mask, node_index, n_nodes, weights=weights)


def design_power_totals(view: InstanceView) -> dict:
    valid = np.asarray(view.valid, dtype=bool)
    dyn = float(np.nansum(view.dynamic_power[valid]))
    leak = float(np.nansum(view.leakage_power[valid]))
    return {"dynamic_power": dyn, "leakage_power": leak,
            "total_power": dyn + leak}


def _ratio(num, den):
    num = np.asarray(num, dtype=np.float64)
    den = np.asarray(den, dtype=np.float64)
    out = np.full(num.shape, np.nan, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        ok = (den != 0) & ~np.isnan(den)
        out[ok] = num[ok] / den[ok]
    return out


def _share(num, design_totals, key):
    num = np.asarray(num, dtype=np.float64)
    out = np.full(num.shape, np.nan, dtype=np.float64)
    if not design_totals:
        return out
    total = design_totals.get(key, np.nan)
    try:
        total = float(total)
    except (TypeError, ValueError):
        return out
    if not total or np.isnan(total):
        return out
    with np.errstate(divide="ignore", invalid="ignore"):
        out[:] = num / total
    return out


def compute_values(compute: str, sums: Mapping[str, np.ndarray],
                   design_totals=None) -> np.ndarray:
    """Evaluate one builtin computation method on node-bucket sums."""
    if compute not in COMPUTES:
        raise ValueError(f"unknown compute {compute!r}")
    if compute == "area":
        return np.asarray(sums["area"], dtype=np.float64)
    if compute == "count":
        return np.asarray(sums["count"], dtype=np.float64)
    if compute == "ULVT_ratio":
        return _ratio(sums["ulvt_area"], sums["area"])
    if compute == "mb_ratio":
        return _ratio(sums["mb_bits"], sums["reg_bits"])
    if compute == "D1D2_ratio":
        return _ratio(sums["d1d2_count"], sums["count"])
    if compute == "bit_count":
        return np.asarray(sums["reg_bits"], dtype=np.float64)
    if compute == "dynamic_power":
        return np.asarray(sums["dynamic_power"], dtype=np.float64)
    if compute == "leakage_power":
        return np.asarray(sums["leakage_power"], dtype=np.float64)
    if compute == "total_power":
        return (np.asarray(sums["dynamic_power"], dtype=np.float64)
                + np.asarray(sums["leakage_power"], dtype=np.float64))
    if compute == "dynamic_ratio":
        return _share(sums["dynamic_power"], design_totals, "dynamic_power")
    if compute == "leakage_ratio":
        return _share(sums["leakage_power"], design_totals, "leakage_power")
    if compute == "total_ratio":
        total = (np.asarray(sums["dynamic_power"], dtype=np.float64)
                 + np.asarray(sums["leakage_power"], dtype=np.float64))
        return _share(total, design_totals, "total_power")
    raise AssertionError(compute)
