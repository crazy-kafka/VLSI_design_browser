"""Hierarchy construction, group-based metric evaluation, and persistence."""
import hashlib
import json
import logging
import os
import pickle
import time
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import config, schema
from . import instance_groups as ig
from .instance_groups import InstanceView
from .loader import load_block, load_cell_info

logger = logging.getLogger(__name__)

CACHE_VERSION = "6"  # bump to invalidate stale pickles when hierarchy/table changes


def _parent_of(path: str) -> str:
    i = path.rfind("/")
    return path[:i] if i != -1 else ""


def _depth_of(path: str) -> int:
    return path.count("/") + 1


def _join(prefix: str, rel: str) -> str:
    return f"{prefix}/{rel}" if prefix else rel


def _merge_blocks(earlier: pd.DataFrame, later: pd.DataFrame) -> pd.DataFrame:
    """Merge two same-top_name blocks; the earlier file wins on duplicate leaves."""
    if len(earlier) == 0:
        return later
    if len(later) == 0:
        return earlier
    a = earlier.set_index("leaf_instance_name")
    b = later.set_index("leaf_instance_name")
    merged = a.combine_first(b)  # a (earlier) takes precedence
    merged = merged.reset_index()
    # combine_first drops DataFrame.attrs; presence is OR-ed rather than "earlier wins".
    merged.attrs["has_power"] = (bool(earlier.attrs.get("has_power", False))
                                 or bool(later.attrs.get("has_power", False)))
    # Placement values merge like the leaves: earlier file wins per path and attribute.
    own = earlier.attrs.get("power_overrides") or {}
    other = later.attrs.get("power_overrides") or {}
    if own or other:
        overrides = {path: dict(attrs) for path, attrs in other.items()}
        for path, attrs in own.items():
            overrides.setdefault(path, {}).update(attrs)
        merged.attrs["power_overrides"] = overrides
    return merged


def _load_block_table(block_paths):
    """Read each block once -> ``{top_name: (instances_df, boundary)}``.

    Files sharing a ``top_name`` are merged; the earlier file takes precedence
    on duplicate leaf paths (A.1 absorbs A.2, which absorbs A.3).
    """
    blocks = {}
    for p in block_paths:
        name, df, boundary = load_block(p)
        if name in blocks:
            prev_df, prev_boundary = blocks[name]
            logger.warning("duplicate top_name '%s'; merging %s (earlier file wins)",
                           name, p if isinstance(p, str) else "<in-memory>")
            df = _merge_blocks(prev_df, df)
            boundary = prev_boundary if prev_boundary is not None else boundary
        blocks[name] = (df, boundary)
    return blocks


def load_inputs(block_paths, cell_path):
    """Load the blocks and the cell library once -> ``(blocks, cells)``.

    Shared by :func:`build_design` and ``build_physical`` so physical mode does not
    read and coerce the same inputs twice.
    """
    blocks = _load_block_table(block_paths)
    cells = load_cell_info(cell_path)
    return blocks, cells


def _blocks_to_instances(blocks) -> pd.DataFrame:
    """Expand a loaded block table into flat leaf instances with absolute paths."""
    frames = {name: df for name, (df, _boundary) in blocks.items()}
    names = set(frames)
    referenced = set()
    for df in frames.values():
        referenced.update(df["cell_name"].dropna().astype(str).unique())

    tops = [n for n in frames if n not in referenced]
    if not tops:
        logger.warning("no top-level block found (every top_name is referenced); "
                       "treating all blocks as top-level")
        tops = list(frames)

    logger.info("%d block(s) loaded; top-level: %s", len(frames), ", ".join(tops))

    parts = []
    visiting = []

    def expand(name, prefix):
        if name in visiting:
            logger.warning("cyclic block reference skipped: %s",
                           " -> ".join(visiting + [name]))
            return
        visiting.append(name)
        df = frames[name]
        is_ref = df["cell_name"].isin(names)
        leaf = df[~is_ref].copy()
        if prefix and len(leaf):
            leaf["leaf_instance_name"] = prefix + "/" + leaf["leaf_instance_name"]
        parts.append(leaf)
        for rel, cell in zip(df.loc[is_ref, "leaf_instance_name"], df.loc[is_ref, "cell_name"]):
            logger.info("expanding block '%s' under '%s'", cell, _join(prefix, rel))
            expand(cell, _join(prefix, rel))
        visiting.pop()

    for top in tops:
        expand(top, top)

    overrides = {}
    for df in frames.values():
        for path, attrs in (df.attrs.get("power_overrides") or {}).items():
            overrides[path] = dict(attrs)

    columns = ["leaf_instance_name"] + [s.name for s in schema.INSTANCE_ATTRS]
    merged = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=columns)
    # A flattened power record names one placement: apply it after expansion, where the
    # absolute leaf paths exist. Everything else keeps the value read off its block entry.
    if overrides and len(merged):
        placed_paths = merged["leaf_instance_name"]
        for attr in schema.PLACEMENT_ATTRS:
            mapping = {path: values[attr] for path, values in overrides.items()
                       if attr in values}
            if not mapping:
                continue
            placed = placed_paths.map(mapping)
            hit = placed.notna()
            merged.loc[hit, attr] = placed[hit]
    # concat only propagates attrs when every input agrees; OR them explicitly.
    merged.attrs["has_power"] = (any(bool(df.attrs.get("has_power", False))
                                     for df in frames.values())
                                 or bool(overrides))
    logger.info("merged %d leaf instance(s)", len(merged))
    return merged


def load_blocks(block_paths) -> pd.DataFrame:
    """Load every block and merge them into flat leaves with absolute paths.

    A leaf whose ``cell_name`` matches another block's ``top_name`` is a block
    instance: that block's leaves are nested at the leaf's absolute path.

    Files sharing a ``top_name`` are merged; the earlier file takes precedence
    on duplicate leaf paths (A.1 absorbs A.2, which absorbs A.3).
    """
    return _blocks_to_instances(_load_block_table(block_paths))


def _build_leaves(inst: pd.DataFrame, cells: pd.DataFrame) -> pd.DataFrame:
    """Join cell attributes onto instances and derive per-leaf fields."""
    # ``is_physical_only`` exists on both sides. Rename the cell-side copy before the
    # merge: pandas would otherwise suffix both to ``..._x`` / ``..._y`` and the
    # ``leaves["is_physical_only"]`` reads below would raise KeyError.
    cells = cells.rename(columns={"is_physical_only": "cell_is_physical_only"})
    leaves = inst.merge(cells, on="cell_name", how="left")

    # A cell is missing when its cell_name is absent OR not found in cell_info.
    # area is never NaN for a known cell (loader fills 0.0), so NaN == missing.
    leaves["is_missing"] = leaves["area"].isna()

    # Fill NaN cell attributes for missing cells so downstream boolean math is
    # clean; missing cells are excluded later via the is_missing flag.
    for spec in schema.CELL_ATTRS:
        leaves[spec.name] = leaves[spec.name].fillna(spec.default)

    # An instance is physical-only if either the instance or its library cell says so.
    leaves["is_physical_only"] = (
        leaves["is_physical_only"]
        | leaves["cell_is_physical_only"].fillna(False).astype(bool)
    )
    leaves = leaves.drop(columns=["cell_is_physical_only"])

    leaves["parent_path"] = leaves["leaf_instance_name"].str.rsplit("/", n=1).str[0]
    no_slash = ~leaves["leaf_instance_name"].str.contains("/", regex=False)
    leaves.loc[no_slash, "parent_path"] = ""

    return leaves


# ---------------------------------------------------------------------------
# Compact instance table and hierarchy structure
# ---------------------------------------------------------------------------

@dataclass
class InstanceTable:
    """Leaf-level arrays + node mapping for the generic metric engine.

    ``node_index`` maps every leaf to its immediate hierarchy node; the flattened
    hierarchy value is obtained by adding direct node sums up the parent chain.
    """
    view: InstanceView
    node_index: np.ndarray
    node_paths: pd.Index
    parent_index: np.ndarray
    depth: np.ndarray
    flatten_order: np.ndarray
    roots: list

    def flatten(self, values: np.ndarray) -> np.ndarray:
        out = np.array(values, copy=True)
        parent = self.parent_index
        for i in self.flatten_order:
            p = parent[i]
            if p >= 0:
                out[p] += out[i]
        return out


def _cell_group_arrays(cells: pd.DataFrame):
    """Cell-code indexed arrays for every matchable cell attribute."""
    if "cell_name" in cells.columns:
        names = cells["cell_name"].astype(str).to_numpy(dtype=object)
    else:
        names = cells.index.astype(str).to_numpy(dtype=object)
    attrs = {"cell_name": names}
    for spec in ig.GROUP_ATTRS.values():
        if spec.name in ("instance_name", "cell_name", "dynamic_power", "leakage_power"):
            continue
        col = cells[spec.name]
        if spec.dtype == "bool":
            attrs[spec.name] = col.to_numpy(dtype=bool)
        elif spec.dtype == "int":
            attrs[spec.name] = col.to_numpy(dtype=np.int64)
        else:
            attrs[spec.name] = col.to_numpy(dtype=np.float64)
    return names, attrs


def _build_hierarchy(leaves: pd.DataFrame):
    """Node table + count (standard cells) without the old raw metric columns."""
    missing = leaves["is_missing"].to_numpy(dtype=bool)
    phys = leaves["is_physical_only"].to_numpy(dtype=bool)
    macro = leaves["is_macro"].to_numpy(dtype=bool) if len(leaves) else np.zeros(0, bool)

    # Nodes exist where any hierarchy-visible leaf lives: known, and not
    # physical-only (macros were kept in the old node set too).
    contributing = (~missing & (~phys | macro))
    parents = leaves.loc[contributing, "parent_path"].astype(str)
    nodes = set(p for p in parents if p)
    frontier = set(nodes)
    while frontier:
        nxt = set()
        for p in frontier:
            par = _parent_of(p)
            if par and par not in nodes:
                nodes.add(par)
                nxt.add(par)
        frontier = nxt

    index = pd.Index(sorted(nodes))
    parent = pd.Series([_parent_of(p) for p in index], index=index, dtype=object)
    depth = pd.Series([_depth_of(p) for p in index], index=index, dtype=np.int64)
    parent_index = pd.Index(index).get_indexer(parent.to_numpy())
    parent_index = np.where(parent.to_numpy() == "", -1, parent_index).astype(np.int64)
    depth_arr = depth.to_numpy(dtype=np.int64)
    n_nodes = len(index)
    flatten_order = np.argsort(-depth_arr, kind="stable")

    std_mask = ~missing & ~phys & ~macro
    std_parents = leaves.loc[std_mask, "parent_path"].astype(str)
    node_pos = pd.Index(index).get_indexer(std_parents.to_numpy())
    node_index_std = node_pos
    direct = np.bincount(node_index_std[node_index_std >= 0],
                         minlength=n_nodes).astype(np.int64) if n_nodes else np.zeros(0, np.int64)
    counts = np.array(direct, copy=True)
    for i in flatten_order:
        p = parent_index[i]
        if p >= 0:
            counts[p] += counts[i]

    hier = pd.DataFrame({"parent": parent, "depth": depth, "count": counts})
    return index, parent_index, depth_arr, flatten_order, hier


def _build_instance_table(leaves: pd.DataFrame, cells: pd.DataFrame,
                          node_paths: pd.Index, parent_index: np.ndarray,
                          depth: np.ndarray, flatten_order: np.ndarray) -> InstanceTable:
    names, cell_attrs = _cell_group_arrays(cells)
    cell_index = pd.Index(names)
    codes = cell_index.get_indexer(leaves["cell_name"].astype(str).to_numpy())
    paths = leaves["leaf_instance_name"].astype(str).to_numpy(dtype=object)
    dyn = leaves["dynamic_power"].to_numpy(dtype=np.float64)
    leak = leaves["leakage_power"].to_numpy(dtype=np.float64)
    missing = leaves["is_missing"].to_numpy(dtype=bool)
    phys = leaves["is_physical_only"].to_numpy(dtype=bool)
    valid = ~(missing | phys)
    node_index = node_paths.get_indexer(
        leaves["parent_path"].astype(str).to_numpy()).astype(np.int64)
    roots = [node_paths[i] for i in np.flatnonzero(
        np.array([_parent_of(p) == "" for p in node_paths], dtype=bool))]
    view = InstanceView(paths, codes, cell_attrs, dyn, leak, valid)
    return InstanceTable(view, node_index, node_paths, parent_index, depth,
                         flatten_order, roots)


def _group_fingerprint(group: ig.InstanceGroupDef) -> str:
    return json.dumps(list(group.match), sort_keys=True, separators=(",", ":"))


class DesignData:
    """Preprocessed design data for one version."""

    def __init__(self, hier, missing_cells, children, instance_paths, cell_path,
                 has_power=False, table=None):
        self.hier = hier              # DataFrame indexed by path (parent, depth, count)
        self.missing_cells = missing_cells   # sorted list of unique cell_name str
        self.children = children      # dict: parent path -> sorted list of child paths
        self.instance_paths = instance_paths  # list of block file paths
        self.cell_path = cell_path
        self.has_power = bool(has_power)     # the input actually carried power data
        self.instances = table        # InstanceTable (compact leaf arrays + node mapping)
        self._metric_cache = {}
        self._group_sums_cache = {}
        self._value_cache = {}
        self._match_count_cache = {}
        self._design_totals = None

    def _reset_caches(self):
        self._metric_cache = {}
        self._group_sums_cache = {}
        self._value_cache = {}
        self._match_count_cache = {}
        self._design_totals = None

    @property
    def roots(self):
        return self.children.get("", [])

    def _totals(self):
        if self._design_totals is None:
            self._design_totals = ig.design_power_totals(self.instances.view)
        return self._design_totals

    def _flattened_group_sums(self, group: ig.InstanceGroupDef):
        fp = _group_fingerprint(group)
        cached = self._group_sums_cache.get(fp)
        if cached is not None:
            return cached
        table = self.instances
        if table is None:
            raise RuntimeError("DesignData has no instance table")
        direct = ig.group_node_sums(group, table.view, table.node_index,
                                    len(table.node_paths))
        cached = {key: table.flatten(values) for key, values in direct.items()}
        self._group_sums_cache[fp] = cached
        return cached

    def group_match_count(self, group: ig.InstanceGroupDef) -> int:
        """Number of logic instances matching ``group`` (cached by its predicate)."""
        fp = _group_fingerprint(group)
        cached = self._match_count_cache.get(fp)
        if cached is None:
            table = self.instances
            if table is None:
                raise RuntimeError("DesignData has no instance table")
            cached = int(ig.match_mask(group, table.view).sum())
            self._match_count_cache[fp] = cached
        return cached

    def metric_values_for(self, specs, config: ig.MetricConfig) -> pd.DataFrame:
        """Node-indexed metric columns for ``specs`` under ``config``.

        A group is matched at most once; all metrics referencing it reuse its
        flattened sums. Equal ``(compute, group)`` pairs reuse the value cache.
        """
        specs = list(specs)
        data = {}
        for spec in specs:
            group = config.group(spec.instance_group)
            if group is None:
                raise ValueError(
                    f"metric {spec.label!r} references unknown instance group "
                    f"{spec.instance_group!r}")
            fp = _group_fingerprint(group)
            vkey = (spec.compute, fp)
            values = self._value_cache.get(vkey)
            if values is None:
                sums = self._flattened_group_sums(group)
                values = ig.compute_values(spec.compute, sums, self._totals())
                self._value_cache[vkey] = values
            data[spec.key] = values
        index = self.instances.node_paths if self.instances is not None else self.hier.index
        return pd.DataFrame(data, index=index)

    def metric_values(self, include_macros: bool = False) -> pd.DataFrame:
        """Builtin metric table (compatibility wrapper over the generic engine).

        Cached per ``include_macros``: a threshold spin, macro toggle or Compare
        refresh reuses the table instead of recomputing every metric. Treat the
        result as read-only.
        """
        key = bool(include_macros)
        cached = self._metric_cache.get(key)
        if cached is None:
            specs = schema.METRICS if key else schema.STD_METRICS
            cached = self.metric_values_for(specs, schema.BUILTIN_CONFIG)
            self._metric_cache[key] = cached
        return cached


def _children_map(hier: pd.DataFrame):
    """Build {parent_path: [child_path, ...]} in lexicographic order."""
    return hier.index.to_series().groupby(hier["parent"]).apply(list).to_dict()


def _cells_for(cell_path, cell_cache):
    if cell_cache is None:
        return load_cell_info(cell_path)
    key = (("path", os.path.abspath(cell_path)) if isinstance(cell_path, str)
           else ("obj", id(cell_path)))
    cells = cell_cache.get(key)
    if cells is None:
        cells = load_cell_info(cell_path)
        cell_cache[key] = cells
    return cells


def build_design(block_paths, cell_path: str, loaded=None, cell_cache=None) -> DesignData:
    """Load all blocks, merge into one hierarchy, and build the preprocessed design.

    ``loaded`` is an already-loaded ``(blocks, cells)`` pair from :func:`load_inputs`;
    physical mode passes the same pair to ``build_physical``. ``cell_cache`` lets two
    designs in one run share the cell library table.
    """
    t0 = time.perf_counter()
    if loaded is None:
        loaded_blocks = _load_block_table(block_paths)
        inst = _blocks_to_instances(loaded_blocks)
        has_power = bool(inst.attrs.get("has_power", False))
        logger.info("tree: loaded %d leaf instance(s) (%.1fs)", len(inst),
                    time.perf_counter() - t0)
        t0 = time.perf_counter()
        cells = _cells_for(cell_path, cell_cache)
        logger.info("tree: loaded %d cell(s) from cell library (%.1fs)", len(cells),
                    time.perf_counter() - t0)
    else:
        loaded_blocks, cells = loaded
        inst = _blocks_to_instances(loaded_blocks)
        has_power = bool(inst.attrs.get("has_power", False))
        logger.info("tree: loaded %d leaf instance(s) from shared inputs (%.1fs)",
                    len(inst), time.perf_counter() - t0)
    t0 = time.perf_counter()
    leaves = _build_leaves(inst, cells)
    logger.info("tree: joined cell attributes -> %d leaf(s) (%.1fs)", len(leaves),
                time.perf_counter() - t0)
    t0 = time.perf_counter()
    node_paths, parent_index, depth, flatten_order, hier = _build_hierarchy(leaves)
    table = _build_instance_table(leaves, cells, node_paths, parent_index, depth,
                                  flatten_order)
    logger.info("tree: built %d hierarchy node(s) and %d leaf row(s) (%.1fs)",
                hier.shape[0], len(leaves), time.perf_counter() - t0)

    missing = sorted(
        leaves.loc[leaves["is_missing"], "cell_name"].dropna().astype(str).unique().tolist()
    )
    if missing:
        logger.warning("Found %d instance(s) with missing cell_info (%d unique cell_name); "
                       "excluded from all metrics.", int(leaves["is_missing"].sum()), len(missing))

    depth_max = int(hier["depth"].max()) if len(hier) else 0
    logger.info("built hierarchy: %d node(s), max depth %d, %d leaf instance(s)",
                hier.shape[0], depth_max, len(leaves))

    return DesignData(hier, missing, _children_map(hier), list(block_paths), cell_path,
                      has_power=has_power, table=table)


def _source_key(paths) -> str:
    """Fast change-detection key from cache version + path + mtime + size."""
    h = hashlib.sha256()
    h.update(CACHE_VERSION.encode("utf-8"))
    for p in paths:
        st = os.stat(p)
        h.update(os.path.abspath(p).encode("utf-8"))
        h.update(str(st.st_mtime_ns).encode("utf-8"))
        h.update(str(st.st_size).encode("utf-8"))
    return h.hexdigest()[:16]


def _cache_file(block_paths, cell_path: str, cache_dir: str) -> str:
    key = _source_key(list(block_paths) + [cell_path])
    return os.path.join(cache_dir, f"{key}.pkl")


def _cache_is_current(data) -> bool:
    return (hasattr(data, "instances") and data.instances is not None
            and hasattr(data, "hier")
            and {"parent", "depth", "count"}.issubset(data.hier.columns)
            and hasattr(data, "_reset_caches"))


def load_or_build(block_paths, cell_path,
                  cache_dir: str = None, force: bool = False,
                  cell_cache=None) -> DesignData:
    """Load from pickle cache when fresh, else build and persist.

    Blocks and the cell library are paths or already-parsed dicts. In-memory input skips
    the cache: its key is derived from ``os.stat`` and there is no file behind data the
    EDA flows converted by hand. Nothing is lost, because converting the DEF or netlist
    is not cached either - a run already re-parses it every time.
    """
    if isinstance(cell_path, dict) or any(isinstance(s, dict) for s in block_paths):
        logger.debug("in-memory input; pickle cache skipped")
        return build_design(block_paths, cell_path, cell_cache=cell_cache)
    if cache_dir is None:
        cache_dir = os.path.join(
            os.path.dirname(os.path.abspath(block_paths[0])), config.CACHE_DIR_NAME)
    cache_file = _cache_file(block_paths, cell_path, cache_dir)

    if not force and os.path.exists(cache_file):
        try:
            with open(cache_file, "rb") as f:
                data = pickle.load(f)
            if not _cache_is_current(data):
                logger.warning("cached data schema is stale; rebuilding")
            else:
                data._reset_caches()
                logger.info("pickle cache hit: %s", cache_file)
                return data
        except Exception as exc:  # corrupt/stale cache -> rebuild
            logger.warning("cache load failed (%s); rebuilding", exc)

    data = build_design(block_paths, cell_path, cell_cache=cell_cache)
    os.makedirs(cache_dir, exist_ok=True)
    data._reset_caches()
    with open(cache_file, "wb") as f:
        pickle.dump(data, f)
    logger.info("pickle cache written: %s", cache_file)
    return data


def diff_table(d1, d2, include_macros: bool = False, specs=None,
               custom_config=None) -> pd.DataFrame:
    """Return per-path diff columns ``{key}_abs`` and ``{key}_rel`` for two versions.

    Rows are the union of both hierarchies' paths. Values missing on either
    side become NaN (rendered as ``—``). ``specs`` defaults to the builtin
    registry; pass specs + their config for a custom metric group.
    """
    if specs is None:
        specs = schema.METRICS if include_macros else schema.STD_METRICS
        config = schema.BUILTIN_CONFIG
    else:
        specs = list(specs)
        config = custom_config if custom_config is not None else schema.BUILTIN_CONFIG
    a = d1.metric_values_for(specs, config)
    b = d2.metric_values_for(specs, config)
    paths = a.index.union(b.index)
    a = a.reindex(paths)
    b = b.reindex(paths)
    out = {}
    for m in specs:
        av = a[m.key].to_numpy(dtype="float64")
        bv = b[m.key].to_numpy(dtype="float64")
        with np.errstate(invalid="ignore", divide="ignore"):
            d = bv - av
            abs_v = d * 100.0 if m.kind == "percent" else d
            rel_v = np.where(av == 0, np.nan, d / av)
        out[f"{m.key}_abs"] = abs_v
        out[f"{m.key}_rel"] = rel_v
    return pd.DataFrame(out, index=paths)
