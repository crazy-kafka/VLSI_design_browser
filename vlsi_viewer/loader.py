"""Load ``instance_info.json`` blocks and ``cell_info.json`` into typed DataFrames.

``instance_info.json`` (new format)::

    {"top_name": "block_A", "instances": {"rel/path/leaf": {attrs...}}}

Leaf paths are relative to ``top_name``. Missing attributes are filled with
defaults and coerced per the attribute schema in :mod:`vlsi_viewer.schema`.
A block may also carry ``power_overrides`` - ``{absolute path: {power attrs}}`` - for
placements of a reused block that differ; the readers apply it after expansion.
"""
import json
import logging

import pandas as pd

from . import schema

logger = logging.getLogger(__name__)

_DTYPE = {"bool": "bool", "int": "int64", "float": "float64", "str": "object"}


def _coerce(value, attr_type):
    if attr_type == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("true", "1", "yes")
        return bool(value)
    if attr_type == "int":
        return int(value)
    if attr_type == "float":
        return float(value)
    return str(value)


def _apply_spec(attrs, spec):
    """Return ``spec``'s value from the ``attrs`` dict, defaulted + coerced."""
    if not isinstance(attrs, dict) or attrs.get(spec.name) is None:
        return spec.default
    return _coerce(attrs[spec.name], spec.type)


def _instance_columns(instances):
    """Build the instance columns directly -> ``(columns, has_power)``.

    The per-row form called `_apply_spec` (and therefore `_coerce`) once per instance per
    attribute and then let pandas transpose the row dicts. Here each column is built once,
    skipping both the row dicts and the helper call for values already of the attribute's
    type; values of any other type still go through `_coerce`, so the accepted inputs and
    results are the same. ``has_power`` follows the raw values, where absence is still
    distinguishable from a supplied 0.0.
    """
    keys = set()
    for attrs in instances.values():
        if isinstance(attrs, dict):
            keys.update(attrs)
    columns = {"leaf_instance_name": list(instances)}
    attrs_values = instances.values()
    has_power = False
    for spec in schema.INSTANCE_ATTRS:
        name = spec.name
        if name not in keys:
            continue                     # filled from the scalar default by the caller
        default = spec.default
        kind = spec.type
        track_power = name in ("leakage_power", "dynamic_power")
        values = []
        append = values.append
        if kind == "float":
            for attrs in attrs_values:
                if isinstance(attrs, dict):
                    value = attrs.get(name)
                    if value is not None:
                        if track_power:
                            has_power = True
                        append(value if type(value) is float else _coerce(value, "float"))
                        continue
                append(default)
        elif kind == "bool":
            for attrs in attrs_values:
                if isinstance(attrs, dict):
                    value = attrs.get(name)
                    if value is not None:
                        append(value if type(value) is bool else _coerce(value, "bool"))
                        continue
                append(default)
        elif kind == "int":
            for attrs in attrs_values:
                if isinstance(attrs, dict):
                    value = attrs.get(name)
                    if value is not None:
                        append(value if type(value) is int else _coerce(value, "int"))
                        continue
                append(default)
        else:
            for attrs in attrs_values:
                if isinstance(attrs, dict):
                    value = attrs.get(name)
                    if value is not None:
                        append(value if type(value) is str else _coerce(value, "str"))
                        continue
                append(default)
        columns[name] = values
    return columns, has_power


def _cast(df, specs):
    for spec in specs:
        if spec.name in df.columns:
            df[spec.name] = df[spec.name].astype(_DTYPE[spec.type])
    return df


def _parse_boundary(raw):
    """Validate a block boundary -> list of (x, y) points, or None.

    Two points are expanded to a 4-point rectangle. Otherwise the points must
    form a rectilinear polygon (axis-aligned edges, non-degenerate).
    """
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        raise ValueError("boundary must be a list of 2 or more (x, y) points")
    pts = []
    for p in raw:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ValueError(f"invalid boundary point: {p!r}")
        pts.append((float(p[0]), float(p[1])))

    if len(pts) == 2:
        # two opposite corners -> axis-aligned rectangle
        (x0, y0), (x1, y1) = pts
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    if pts[0] == pts[-1]:
        pts = pts[:-1]  # strip an explicit closing duplicate
    if len(pts) < 4:
        raise ValueError("boundary polygon must have at least 4 distinct points")

    for i in range(len(pts)):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % len(pts)]
        if ax != bx and ay != by:
            raise ValueError("boundary must be a rectilinear polygon (axis-aligned edges)")

    area = 0.0
    for i in range(len(pts)):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % len(pts)]
        area += ax * by - bx * ay
    if abs(area) < 1e-9:
        raise ValueError("boundary polygon is degenerate (zero area)")
    return pts


def load_block(source):
    """Load one instance_info.json block -> ``(top_name, instances, boundary)``.

    ``source`` is a path or an already-parsed dict. The EDA flows convert LEF/DEF/
    Verilog in memory and pass the dict straight in, so no JSON has to be written to
    disk to get a design loaded.
    """
    if isinstance(source, dict):
        return _block_from_data(source, "<in-memory>")
    with open(source, "r", encoding="utf-8") as f:
        return _block_from_data(json.load(f), source)


def _block_from_data(data, label):
    """The body of :func:`load_block`, over already-decoded data."""
    top_name = str(data.get("top_name", ""))
    instances = data.get("instances", {})
    if not isinstance(instances, dict):
        raise ValueError(f"'instances' must be a dict in {label}")

    columns, has_power = _instance_columns(instances)

    # Placement values written by the power fill (or authored in the file): power attrs for
    # one placement of a block, keyed by the absolute hierarchy path. Normalize to floats
    # here so both readers can apply them without a second validation.
    raw_overrides = data.get("power_overrides") or {}
    if not isinstance(raw_overrides, dict):
        raise ValueError(f"'power_overrides' must be a dict in {label}")
    power_overrides = {}
    for path, attrs in raw_overrides.items():
        if not isinstance(attrs, dict):
            raise ValueError(f"'power_overrides' values must be dicts in {label}")
        values = {spec.name: _coerce(attrs[spec.name], spec.type)
                  for spec in schema.INSTANCE_ATTRS
                  if spec.name in schema.PLACEMENT_ATTRS and spec.name in attrs}
        if values:
            power_overrides[str(path)] = values
    has_power = has_power or bool(power_overrides)

    names = ["leaf_instance_name"] + [s.name for s in schema.INSTANCE_ATTRS]
    if instances:
        df = pd.DataFrame(columns)
        for spec in schema.INSTANCE_ATTRS:
            if spec.name not in columns:
                df[spec.name] = spec.default
        df = df[names]
    else:
        df = pd.DataFrame(columns=names)
    _cast(df, schema.INSTANCE_ATTRS)
    df.attrs["has_power"] = has_power
    df.attrs["power_overrides"] = power_overrides
    boundary = _parse_boundary(data.get("boundary"))
    logger.info("Loaded block '%s' with %d instance(s) from %s", top_name, len(df), label)
    return top_name, df, boundary


def load_cell_info(source) -> pd.DataFrame:
    """Load the cell library; ``source`` is a path or an already-parsed dict."""
    if isinstance(source, dict):
        data = source
        label = "<in-memory>"
    else:
        with open(source, "r", encoding="utf-8") as f:
            data = json.load(f)
        label = source
    records = []
    for cell_name, attrs in data.items():
        row = {"cell_name": cell_name}
        for spec in schema.CELL_ATTRS:
            row[spec.name] = _apply_spec(attrs, spec)
        records.append(row)
    df = pd.DataFrame(records, columns=["cell_name"] + [s.name for s in schema.CELL_ATTRS])
    _cast(df, schema.CELL_ATTRS)
    logger.info("Loaded %d cell(s) from %s", len(df), label)
    return df
