"""Column/view abstractions bridging :class:`DesignData` to the Qt tree widgets."""
import fnmatch
import logging
import math
import re
from dataclasses import dataclass
from typing import Callable, List

import numpy as np
import pandas as pd
from PyQt5.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal

from . import schema
from .metrics import diff_table

logger = logging.getLogger(__name__)


@dataclass
class Column:
    """One display column: label, per-path values, formatter, optional bar ratios."""
    label: str
    series: pd.Series              # indexed by hierarchy path
    fmt: Callable[[object], str]
    bar: pd.Series = None          # indexed by path; 0..1 background bar fraction
    is_macro: bool = False         # true for macro count/area columns (amber bars)
    gradient: str = None           # None | "lower_better" | "higher_better"
    key: str = None                # metric key (column identity / hidden state)
    range_key: str = None          # gradient range key (defaults to key)


def bar_series(values: pd.Series, roots, kind: str) -> pd.Series:
    """0..1 background-bar fraction for a metric column.

    percent metrics use their own value; count/area metrics use
    value / top-level total (summed over roots).
    """
    if kind == "percent":
        return values.clip(0.0, 1.0)
    total = float(values.reindex(roots).sum(skipna=True))
    if not total or pd.isna(total):
        return pd.Series(float("nan"), index=values.index)
    with np.errstate(divide="ignore", invalid="ignore"):
        return (values / total).clip(0.0, 1.0)


def _column(spec, series, bar=None, fmt=None) -> Column:
    """Build one display column; shared by the main and region trees."""
    if fmt is None:
        fmt = (lambda v, k=spec.kind: schema.format_metric(k, v))
    return Column(spec.label, series, fmt, bar=bar, is_macro=spec.is_macro,
                  gradient=spec.gradient, key=spec.key,
                  range_key=getattr(spec, "range_key", None) or spec.key)


def _config_for(group, custom_config):
    if group == "custom":
        return custom_config
    return schema.BUILTIN_CONFIG


def metric_columns(design, include_macros: bool = False,
                   group: str = "common", custom_config=None) -> List[Column]:
    config = _config_for(group, custom_config)
    metrics = schema.specs_for(include_macros, group, config)
    if not metrics:
        return []
    mv = design.metric_values_for(metrics, config)
    cols = []
    for m in metrics:
        bar = None if m.gradient else bar_series(mv[m.key], design.roots, m.kind)
        cols.append(_column(m, mv[m.key], bar))
    return cols


def diff_columns(d1, d2, include_macros: bool = False,
                 group: str = "common", custom_config=None) -> List[Column]:
    config = _config_for(group, custom_config)
    metrics = schema.specs_for(include_macros, group, config)
    dt = diff_table(d1, d2, include_macros, specs=metrics, custom_config=config)
    cols = []
    for m in metrics:
        fmt_abs = (lambda v, k=m.kind: schema.format_delta_abs(k, v))
        fmt_rel = (lambda v: schema.format_delta_rel(v))
        # Δabs for percent metrics is in percentage points -> drop a trailing "%";
        # Δrel keeps it ("ΔULVT" vs "ΔULVT%"), and count/area get "ΔArea"/"ΔArea%".
        # A custom percent metric has no trailing "%" in its own label.
        has_pct = m.kind == "percent" and m.label.endswith("%")
        base = m.label[:-1] if has_pct else m.label
        rel_label = ("Δ" + m.label) if has_pct else ("Δ" + m.label + "%")
        range_key = getattr(m, "range_key", None) or m.key
        cols.append(Column("Δ" + base, dt[f"{m.key}_abs"], fmt_abs,
                           key=m.key + "_abs", range_key=range_key + "_abs"))
        gradient = m.gradient or "lower_better"
        cols.append(Column(rel_label, dt[f"{m.key}_rel"], fmt_rel,
                           gradient=gradient, key=m.key + "_rel",
                           range_key=range_key + "_rel"))
    return cols


@dataclass
class TreeView:
    """Everything a :class:`HierarchyTree` needs to render one dataset."""
    roots: List[str]
    children: dict          # parent path -> sorted child paths
    counts: pd.Series       # path -> instance count (threshold filtering)
    columns: List[Column]
    paths: List[str]        # all hierarchy paths (for search)


def _bounded_threads():
    """Bound background density CPU so it can't starve the GUI thread.

    Density is progressive (nice-to-have), so cap concurrency well below the
    core count; the exact-contour worker has its own single thread.
    """
    import os
    cpus = max(1, os.cpu_count() or 1)
    return max(1, min(cpus // 2, 4))


class _DensityJob(QRunnable):
    """Compute one hierarchy's density off the GUI thread, then deliver it."""

    def __init__(self, physical, path, owner):
        super().__init__()
        self._physical = physical
        self._path = path
        self._owner = owner

    def run(self):
        try:
            value = self._physical.density_for(self._path)
        except Exception:  # a bad path must not kill the thread pool
            value = float("nan")
        # Emitting from a worker thread is auto-queued to the main thread.
        self._owner.ready.emit(self._path, value)


class _LazyDensity(QObject):
    """Series-like mapping that computes density on a bounded background pool.

    ``get(path)`` returns the cached value, or ``default`` while the computation
    is in flight and emits ``ready(path, value)`` on the main thread when done.
    The pool is capped at ~half the cores so background density can't saturate
    the machine and starve the GUI thread. ``status`` reports the number of
    pending jobs.
    """

    ready = pyqtSignal(str, float)
    status = pyqtSignal(int)  # number of density jobs pending (0 = idle)

    def __init__(self, physical):
        super().__init__()
        self._physical = physical
        self._cache = {}
        self._pending = set()
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(_bounded_threads())
        self.ready.connect(self._record)

    def get(self, path, default=None):
        if not getattr(self._physical, "contour_enabled", True):
            return float("nan")        # none backend: no jobs, em-dash cells
        if path in self._cache:
            return self._cache[path]
        if path not in self._pending:
            self._pending.add(path)
            self.status.emit(len(self._pending))
            self._pool.start(_DensityJob(self._physical, path, self))
        return default

    def _record(self, path, value):
        self._cache[path] = value
        self._pending.discard(path)
        self.status.emit(len(self._pending))

    def shutdown(self):
        self._pool.clear()
        self._pool.waitForDone()
        self._pending.clear()


class _ContourJob(QRunnable):
    """Compute one hierarchy's contour loops off the GUI thread."""

    def __init__(self, physical, path, token, owner):
        super().__init__()
        self._physical = physical
        self._path = path
        self._token = token
        self._owner = owner

    def run(self):
        # A superseded request is already discarded by the GUI token check; skip
        # the geometry entirely so rapid clicks cannot queue stale unions.
        if not self._owner.is_current(self._token, self._path):
            return
        try:
            loops = self._physical.contour_for(self._path)
        except Exception:  # a bad path must not break the pool
            loops = []
        if not self._owner.is_current(self._token, self._path):
            return
        self._owner.contour_ready.emit(self._path, self._token, loops)


class ContourWorker(QObject):
    """Owns a single-threaded pool so the selected contour beats density work.

    ``request(path, token)`` queues an exact-contour computation; results arrive
    on ``contour_ready(path, token, loops)``. A caller-supplied token lets the
    receiver ignore stale results after a newer selection.
    """

    contour_ready = pyqtSignal(str, int, object)

    def __init__(self):
        super().__init__()
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(1)  # one exact contour at a time (priority)
        self._latest = None              # (token, path) of the newest request

    def request(self, physical, path, token):
        self._latest = (token, path)
        self._pool.start(_ContourJob(physical, path, token, self))

    def is_current(self, token, path) -> bool:
        return self._latest == (token, path)

    def invalidate(self):
        """Make every queued request stale (used when the contour is cleared)."""
        self._latest = None

    def shutdown(self):
        self._latest = None
        self._pool.clear()
        self._pool.waitForDone()


class _ShadowJob(QRunnable):
    """Composite the layout shadow (with highlights) off the GUI thread."""

    def __init__(self, physical, include, layers, token, owner):
        super().__init__()
        self._physical = physical
        self._include = include
        self._layers = layers
        self._token = token
        self._owner = owner

    def run(self):
        if not self._owner.is_current(self._token):
            return
        from .layout_map import composite_shadow, shadow_argb
        try:
            mask = self._physical._layout_mask
            if self._layers:
                argb = composite_shadow(
                    mask, self._physical._geom, self._include,
                    self._physical.extent, self._physical._layout_pixel,
                    self._layers)
            else:
                argb = shadow_argb(mask)
        except Exception:
            return
        if not self._owner.is_current(self._token):
            return
        height, width = mask.shape
        self._owner.shadow_ready.emit(self._token, width, height, argb)


class ShadowWorker(QObject):
    """Owns a single-threaded pool for the layout highlight composite.

    ``request(physical, include, layers, token)`` computes the ARGB image off the GUI thread;
    results arrive on ``shadow_ready(token, width, height, argb)`` and a newer token makes an
    older result stale, the same contract as :class:`ContourWorker`.
    """

    shadow_ready = pyqtSignal(int, int, int, object)

    def __init__(self):
        super().__init__()
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(1)
        self._latest = None

    def request(self, physical, include, layers, token):
        self._latest = token
        self._pool.start(_ShadowJob(physical, include, layers, token, self))

    def is_current(self, token) -> bool:
        return self._latest == token

    def invalidate(self):
        self._latest = None

    def shutdown(self):
        self._latest = None
        self._pool.clear()
        self._pool.waitForDone()


class _OverlayJob(QRunnable):
    """Build the pooled highlight overlay off the GUI thread."""

    def __init__(self, physical, include, layers, token, owner):
        super().__init__()
        self._physical = physical
        self._include = include
        self._layers = layers
        self._token = token
        self._owner = owner

    def run(self):
        if not self._owner.is_current(self._token):
            return
        from .layout_map import (
            SPARSE_MAX_BOXES, SPARSE_MIN_GRID_PIXELS, build_highlight_coverage,
            build_sparse_highlights, highlight_grid,
        )
        try:
            if self._layers:
                base_pixel = getattr(self._physical, "_layout_pixel", None)
                if base_pixel is None:
                    base_pixel = float(
                        getattr(self._physical, "grid_size", 1.0)) / 10.0
                pixel, width, height = highlight_grid(
                    self._physical.extent, base_pixel)
                sparse = None
                if width * height > SPARSE_MIN_GRID_PIXELS:
                    sparse = build_sparse_highlights(
                        self._physical._geom, self._include, self._layers,
                        max_boxes=SPARSE_MAX_BOXES)
                if sparse is not None:
                    payload = ("markers", sparse)
                else:
                    levels, palette = build_highlight_coverage(
                        self._physical._geom, self._include,
                        self._physical.extent, pixel, width, height,
                        self._layers)
                    payload = ("mip", levels, palette)
            else:
                payload = ("mip", [], [])
        except Exception:
            payload = ("mip", [], [])
        try:
            if not self._owner.is_current(self._token):
                return
            self._owner.overlay_ready.emit(self._token, payload)
        except RuntimeError:
            pass


class OverlayWorker(QObject):
    """Single-threaded builder for the scale-aware highlight overlay pyramid."""

    overlay_ready = pyqtSignal(int, object)

    def __init__(self):
        super().__init__()
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(1)
        self._latest = None

    def request(self, physical, include, layers, token):
        self._latest = token
        self._pool.start(_OverlayJob(physical, include, layers, token, self))

    def is_current(self, token) -> bool:
        return self._latest == token

    def invalidate(self):
        self._latest = None

    def shutdown(self):
        self._latest = None
        self._pool.clear()
        self._pool.waitForDone()


class _IndexJob(QRunnable):
    """Build the instance bucket index off the GUI thread."""

    def __init__(self, physical, token, owner):
        super().__init__()
        self._physical = physical
        self._token = token
        self._owner = owner

    def run(self):
        if not self._owner.is_current(self._token):
            return
        from .instances import BoxIndex
        try:
            index = BoxIndex(self._physical._geom, self._physical.extent,
                             self._physical.grid_size)
        except Exception:
            return
        try:
            if not self._owner.is_current(self._token):
                return
            self._owner.index_ready.emit(self._token, index)
        except RuntimeError:
            pass


class IndexWorker(QObject):
    """Single-threaded builder for the lazy instance spatial index."""

    index_ready = pyqtSignal(int, object)

    def __init__(self):
        super().__init__()
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(1)
        self._latest = None

    def request(self, physical, token):
        self._latest = token
        self._pool.start(_IndexJob(physical, token, self))

    def is_current(self, token) -> bool:
        return self._latest == token

    def invalidate(self):
        self._latest = None

    def shutdown(self):
        self._latest = None
        self._pool.clear()
        self._pool.waitForDone()


class _RegionJob(QRunnable):
    """Build a RegionData (box scan + partial-overlap fractions) off the GUI thread."""

    def __init__(self, physical, design, selection, token, owner):
        super().__init__()
        self._physical = physical
        self._design = design
        self._selection = selection
        self._token = token
        self._owner = owner

    def run(self):
        if not self._owner.is_current(self._token):
            return
        from .region import RegionData
        try:
            region = RegionData(self._physical, self._design, self._selection)
        except Exception:
            return
        if not self._owner.is_current(self._token):
            return
        self._owner.region_ready.emit(self._token, region)


class RegionWorker(QObject):
    """Single-threaded builder for map selections; stale results are dropped."""

    region_ready = pyqtSignal(int, object)

    def __init__(self):
        super().__init__()
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(1)
        self._latest = None

    def request(self, physical, design, selection, token):
        self._latest = token
        self._pool.start(_RegionJob(physical, design, selection, token, self))

    def is_current(self, token) -> bool:
        return self._latest == token

    def invalidate(self):
        self._latest = None

    def shutdown(self):
        self._latest = None
        self._pool.clear()
        self._pool.waitForDone()


def density_column(physical) -> Column:
    """Physical-only "Density%" column (higher-better, gradient range 20%-65%).

    Values are computed on a background thread per rendered hierarchy node (see
    _LazyDensity) so startup and expansions never block the GUI.
    """
    return Column(label="Density%", series=_LazyDensity(physical),
                  fmt=lambda v: schema.format_metric("percent", v),
                  gradient="higher_better", key="density")


def view_for_single(design, include_macros: bool = False,
                    group: str = "common", custom_config=None) -> TreeView:
    return TreeView(
        roots=design.roots,
        children=design.children,
        counts=design.hier["count"],
        columns=metric_columns(design, include_macros, group, custom_config),
        paths=list(design.hier.index),
    )


def _format_region_metric(kind: str, value) -> str:
    """Region formatter: apportioned bit counts may be fractional, so round them.

    Every other kind delegates to ``schema.format_metric``; changing global
    formatting would affect the main tree's integer-only metrics for no reason.
    """
    if kind == "count":
        try:
            f = float(value)
        except (TypeError, ValueError):
            return schema.format_metric(kind, value)
        if not (math.isnan(f) or math.isinf(f)):
            return f"{int(round(f)):,}"
    return schema.format_metric(kind, value)


class _RegionSeries:
    """Lazy ``Column.series`` backed by one RegionData."""

    def __init__(self, region, spec, config):
        self._region = region
        self._spec = spec
        self._config = config

    def get(self, path, default=None):
        values = self._region.values(path, (self._spec,), self._config)
        if not values:
            return default
        return values.get(self._spec.key, default)


class _RegionBar:
    """Bar ratio normalized by the selected region's root total."""

    def __init__(self, region, roots, spec, config):
        self._region = region
        self._roots = roots
        self._spec = spec
        self._config = config
        self._total = None

    def _region_total(self):
        if self._total is None:
            total = 0.0
            for root in self._roots:
                values = self._region.values(root, (self._spec,), self._config)
                if values:
                    total += float(values.get(self._spec.key, 0.0))
            self._total = total
        return self._total

    def get(self, path, default=None):
        values = self._region.values(path, (self._spec,), self._config)
        if not values:
            return default
        value = values.get(self._spec.key, None)
        if value is None:
            return default
        try:
            f = float(value)
        except (TypeError, ValueError):
            return default
        if math.isnan(f) or math.isinf(f):
            return default
        if self._spec.kind == "percent":
            return max(0.0, min(1.0, f))
        total = self._region_total()
        if not total or math.isnan(total):
            return default
        return max(0.0, min(1.0, f / total))


class _RegionChildren:
    """Lazy ``TreeView.children``: keep only branches with selected instances."""

    def __init__(self, region):
        self._region = region

    def get(self, parent, default=None):
        kids = self._region.children.get(parent, [])
        kept = [child for child in kids if self._region.any_selected(child)]
        self._region.prefetch(kept)
        return kept


class _RegionCounts:
    """Lazy ``TreeView.counts`` (the region tree is shown with threshold 0)."""

    def __init__(self, region):
        self._region = region

    def get(self, path, default=None):
        return self._region.count(path)


def region_columns(region, roots, include_macros: bool = False,
                   group: str = "common", custom_config=None) -> List[Column]:
    """Columns for the region tree, driven by the same specs as the main tree."""
    config = _config_for(group, custom_config)
    metrics = schema.specs_for(include_macros, group, config)
    cols = []
    for m in metrics:
        series = _RegionSeries(region, m, config)
        bar = (None if m.gradient
               else _RegionBar(region, roots, m, config))
        fmt = (lambda v, k=m.kind: _format_region_metric(k, v))
        cols.append(_column(m, series, bar, fmt))
    return cols


def view_for_region(region, include_macros: bool = False,
                    group: str = "common", custom_config=None) -> TreeView:
    """A TreeView restricted to branches with selected, non-physical instances."""
    roots = [root for root in region.roots if region.any_selected(root)]
    return TreeView(
        roots=roots,
        children=_RegionChildren(region),
        counts=_RegionCounts(region),
        columns=region_columns(region, roots, include_macros, group, custom_config),
        paths=[],
    )


def view_for_diff(d1, d2, include_macros: bool = False,
                  group: str = "common", custom_config=None) -> TreeView:
    return TreeView(
        roots=d1.roots,
        children=d1.children,
        counts=d1.hier["count"],
        columns=diff_columns(d1, d2, include_macros, group, custom_config),
        paths=list(d1.hier.index),
    )


def match_paths(paths, pattern: str, mode: str) -> List[str]:
    """Match hierarchy paths by exact / wildcard / regex (case-insensitive)."""
    if not pattern:
        return []
    if mode == "exact":
        pl = pattern.lower()
        return [p for p in paths if p.lower() == pl]
    if mode == "wildcard":
        pl = pattern.lower()
        return [p for p in paths if fnmatch.fnmatch(p.lower(), pl)]
    if mode == "regex":
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error:
            return []
        return [p for p in paths if rx.search(p)]
    return []
