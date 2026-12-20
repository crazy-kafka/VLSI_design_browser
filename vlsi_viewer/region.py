"""Region selection: tile snapping and hierarchy metrics restricted to a rectangle.

This module is pure data (no Qt). :class:`RegionData` reads the path-sorted box
arrays built by :func:`vlsi_viewer.physical.build_physical`, keeps the boxes that
intersect the selected tile rectangle, and evaluates instance groups with the
shared metric engine using overlap-fraction weights.
"""
import json
from dataclasses import dataclass

import numpy as np

from . import instance_groups as ig, schema
from .instance_groups import InstanceView


@dataclass(frozen=True)
class RegionSelection:
    """A tile-aligned selection in physical coordinates."""

    rect: tuple          # (x0, y0, x1, y1)
    col0: int
    row0: int
    col1: int
    row1: int

    @property
    def tile_count(self) -> int:
        return (self.col1 - self.col0 + 1) * (self.row1 - self.row0 + 1)

    @property
    def width(self) -> float:
        return self.rect[2] - self.rect[0]

    @property
    def height(self) -> float:
        return self.rect[3] - self.rect[1]


def selection_from_points(px0, py0, px1, py1, extent, grid_size, rows, cols):
    """Snap the press/release points to whole tiles.

    The tile grid spans ``[x0, x0 + cols*g] x [y0, y0 + rows*g]`` and may overhang
    the die, just like the heat-map pixmap. Both endpoints are mapped with
    ``floor``; the inclusive range between them is clamped to the grid. A drag
    ending exactly on a tile boundary therefore includes the tile above/right of
    it. A click is the degenerate one-tile case. Returns ``None`` when the
    press/release box does not overlap the tile grid at all (a clear).
    """
    x0, y0 = extent[0], extent[1]
    gx1 = x0 + cols * grid_size
    gy1 = y0 + rows * grid_size
    bx0, bx1 = sorted((px0, px1))
    by0, by1 = sorted((py0, py1))

    if bx1 <= x0 or bx0 >= gx1 or by1 <= y0 or by0 >= gy1:
        return None

    c0 = max(0, min(cols - 1, int(np.floor((bx0 - x0) / grid_size))))
    c1 = max(0, min(cols - 1, int(np.floor((bx1 - x0) / grid_size))))
    r0 = max(0, min(rows - 1, int(np.floor((by0 - y0) / grid_size))))
    r1 = max(0, min(rows - 1, int(np.floor((by1 - y0) / grid_size))))

    rect = (x0 + c0 * grid_size, y0 + r0 * grid_size,
            x0 + (c1 + 1) * grid_size, y0 + (r1 + 1) * grid_size)
    return RegionSelection(rect, c0, r0, c1, r1)


def _fingerprint(group):
    return json.dumps(list(group.match), sort_keys=True, separators=(",", ":"))


class RegionData:
    """Boxes intersecting one tile-aligned selection, evaluated per hierarchy path.

    The selection mask and overlap fractions are computed once in the constructor
    (a vectorised O(N) scan). Per-path group sums and metric values are computed
    lazily and cached, because the second tree only visits the rows the user
    expands.
    """

    def __init__(self, physical, design, selection: RegionSelection):
        self._physical = physical
        self._design = design
        self.selection = selection
        self._geom = physical._geom
        if physical._cell_codes is None:
            raise RuntimeError("PhysicalData has no cell metadata; rebuild with build_physical")

        rx0, ry0, rx1, ry1 = selection.rect
        hit = ((self._geom[:, 0] < rx1) & (self._geom[:, 2] > rx0)
               & (self._geom[:, 1] < ry1) & (self._geom[:, 3] > ry0)
               & ~physical._is_phys_only)
        self._idx = np.flatnonzero(hit).astype(np.intp)
        self._frac = self._fractions(rx0, ry0, rx1, ry1)

        # One InstanceView over the selected boxes; a path query slices it.
        self._view = InstanceView(
            physical._leaf_paths[self._idx],
            physical._cell_codes[self._idx],
            physical._cell_attrs,
            physical._dyn[self._idx].astype(np.float64),
            physical._leak[self._idx].astype(np.float64),
            np.ones(self._idx.size, dtype=bool),
        )
        self._match_cache = {}
        self._path_sums_cache = {}
        self._value_cache = {}
        self._metric_cache = {}
        totals = getattr(design, "_totals", None)
        self._design_totals = totals() if callable(totals) else {
            "dynamic_power": float("nan"), "leakage_power": float("nan"),
            "total_power": float("nan")}

    @property
    def roots(self):
        return self._design.roots

    @property
    def children(self):
        return self._design.children

    @property
    def selected_count(self) -> int:
        """Selected instances, excluding physical-only ones."""
        return int(self._idx.size)

    @property
    def design_totals(self) -> dict:
        return dict(self._design_totals)

    def _fractions(self, rx0, ry0, rx1, ry1) -> np.ndarray:
        """Overlap area / box area for each selected box, in chunks."""
        out = np.empty(self._idx.size, dtype=np.float32)
        for start in range(0, self._idx.size, _CHUNK):
            stop = min(start + _CHUNK, self._idx.size)
            g = self._geom[self._idx[start:stop]]
            ix = np.maximum(0.0, np.minimum(g[:, 2], rx1) - np.maximum(g[:, 0], rx0))
            iy = np.maximum(0.0, np.minimum(g[:, 3], ry1) - np.maximum(g[:, 1], ry0))
            full = (g[:, 2] - g[:, 0]) * (g[:, 3] - g[:, 1])
            out[start:stop] = np.divide(
                ix * iy, full,
                out=np.zeros(full.shape, dtype=np.float64), where=full > 0)
        return out

    def _slice_positions(self, path: str):
        """Local (lo, hi) positions in the selected view for ``path``'s subtree."""
        sl = self._physical._slice_for(path)
        start, stop = sl.start, sl.stop
        lo = int(np.searchsorted(self._idx, start, side="left"))
        hi = int(np.searchsorted(self._idx, stop, side="left"))
        if lo >= hi:
            return None
        return lo, hi

    def any_selected(self, path: str) -> bool:
        """Whether ``path`` has at least one selected non-physical instance."""
        return self._slice_positions(path) is not None

    def count(self, path: str) -> int:
        """Selected standard-cell instances under ``path`` (tree filter count)."""
        pos = self._slice_positions(path)
        if pos is None:
            return 0
        lo, hi = pos
        macros = self._physical._is_macro[self._idx[lo:hi]]
        return int(np.count_nonzero(~macros))

    def _group_mask(self, group):
        fp = _fingerprint(group)
        mask = self._match_cache.get(fp)
        if mask is None:
            mask = ig.match_mask(group, self._view)
            self._match_cache[fp] = mask
        return fp, mask

    def _group_sums(self, path: str, group):
        pos = self._slice_positions(path)
        if pos is None:
            return None
        fp, full_mask = self._group_mask(group)
        cache = self._path_sums_cache.get(path)
        if cache is None:
            cache = {}
            self._path_sums_cache[path] = cache
        if fp in cache:
            return cache[fp]
        lo, hi = pos
        local_view = self._view.select(slice(lo, hi))
        zeros = np.zeros(hi - lo, dtype=np.int64)
        sums = ig.sums_to_nodes(local_view, full_mask[lo:hi], zeros, 1,
                                weights=self._frac[lo:hi])
        cache[fp] = sums
        return sums

    def value_for(self, path: str, spec, config: ig.MetricConfig):
        """One metric value for ``path`` or ``None`` when nothing is selected."""
        group = config.group(spec.instance_group)
        if group is None:
            raise ValueError(
                f"metric {spec.label!r} references unknown instance group "
                f"{spec.instance_group!r}")
        sums = self._group_sums(path, group)
        if sums is None:
            return None
        fp = _fingerprint(group)
        key = (path, spec.compute, fp)
        value = self._value_cache.get(key)
        if value is None:
            value = float(ig.compute_values(
                spec.compute, sums, self._design_totals)[0])
            self._value_cache[key] = value
        return value

    def values(self, path: str, specs, config: ig.MetricConfig) -> dict:
        if self._slice_positions(path) is None:
            return {}
        return {spec.key: self.value_for(path, spec, config) for spec in specs}

    def metric_values(self, path: str, specs=None, config=None) -> dict:
        """Metric values for ``path``, or ``{}`` when nothing is selected.

        With no arguments this returns every builtin metric (the old behavior);
        the region tree passes its active specs + config so custom metrics work.
        """
        if specs is None and config is None:
            if path not in self._metric_cache:
                self._metric_cache[path] = self.values(
                    path, schema.METRICS, schema.BUILTIN_CONFIG)
            return self._metric_cache[path]
        return self.values(path, specs or schema.METRICS,
                           config or schema.BUILTIN_CONFIG)

    def prefetch(self, paths) -> None:
        """Compute the default builtin metric values for ``paths``."""
        for path in paths:
            self.metric_values(path)

    def summary_text(self) -> str:
        s = self.selection
        return (f"{s.col1 - s.col0 + 1} × {s.row1 - s.row0 + 1} tiles · "
                f"{s.width:g} × {s.height:g} µm · {self.selected_count:,} inst")


_CHUNK = 2_000_000
