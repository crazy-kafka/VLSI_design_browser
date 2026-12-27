"""Metal-density grids: per-layer routing utilisation.

The metric, in full, because it is the point of the feature.

**Keep-out expansion.** Each wire segment is expanded by half its own spacing rule on every
side. The reason is calibration: a minimum-width wire expanded by half the spacing covers
exactly ``W + S`` across, and ``W + S`` is the layer's track pitch, so the expanded area is
measured in *track-pitch area consumed* and ``1.0`` means every track is used. A wire routed
at ``2W2S`` expands to twice that, i.e. two track pitches, with no special case.

**Capacity is normalised by the actual pitch.** ``W + S == P`` holds for Nangate45 but not
for every library - sky130's met1 is 0.14 + 0.14 against a 0.34 pitch, and Nangate45's own
metal2 is 0.14 against 0.19. Where they differ, a fully-utilised layer's expanded area is only
``(W+S)/P`` of the cell, so dividing by the raw cell area would read 0.74 at *full*
utilisation. Capacity therefore carries the same factor:

    f_L    = (W_L + S_L) / P_L
    C_L(c) = routable_L(c) * f_L
    U_L(c) = clip(D_L(c) / C_L(c), 0, 1)

At full utilisation with a ``kW/kS`` rule the effective pitch is ``kP``, so the wire count is
``g/(kP)`` and ``D = g^2 (W+S)/P = C``: ``U = 1.0`` means full track utilisation for any rule
mix and any library. Fall back to ``f_L = 1`` when the LEF gives no pitch.

**Macros block what their LEF says they block.** A hard macro's ``OBS`` names the layers it
obstructs and the geometry on each, so that is what removes capacity - a macro that blocks
``metal2`` and ``metal4`` but not ``metal3`` is expressible, and so is one that blocks only
part of its own outline. Only the obstructions that cover a meaningful part of the macro
count (``OBS_MIN_FOOTPRINT_FRACTION``); a scattered pin-access bite is not a keep-out region.
A macro whose LEF declares no ``OBS`` cannot be judged from data at all, and falls back to
``macro_block_layers`` (default 4): the bottom N layers, over the whole outline. That fallback
is a guess, so it is reported when it engages. It counts from the bottom of the stack the *tech
LEF* declares, not of the part being measured, so ``--min-layer`` cannot move the guess onto a
layer the caller asked to keep.

**Groups are capacity-weighted.** Layers are parallel resources, so a group's utilisation is
``sum(D_L) / sum(C_L)`` - not a sum, which would drive every cell to 1.0, and not a plain
mean, because the members no longer share a capacity once macros block some of them.

**Signal and power are separable.** A power stripe is fixed and deliberate; merging it with
signal metal makes a region under a stripe read as a routing hotspot.
"""
from __future__ import annotations

import gc
import json
import logging
import os
import shutil
import time
from collections import OrderedDict
from typing import AnyStr, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import __version__, config, metal_db
from .assembly import Frame, HierarchyAssembler, find_single_top, placement_origin
from .parsers import Cancelled, parser_log
from .parsers.convert import cell_info_from_lef, instance_info_from_def
from .parsers.routing import (LAYER_COLUMNS, L_DEGENERATE, L_DIAGONALS, L_JOGS, L_POWER,
                              L_SHAPES, L_SIGNAL, L_UNUSABLE, L_VIAS, PER_PLACEMENT_COUNTERS,
                              POWER, SHAPE_COUNTERS, SIGNAL, RouteLayer, ShapeStream,
                              TechRouting, parse_def)
from .raster import Bins

logger = logging.getLogger(__name__)

# What a shape's scope can be, and what the view asks for.
SCOPE_SIGNAL = "signal"
SCOPE_POWER = "power"
SCOPE_ALL = "all"

SCOPES = (SCOPE_ALL, SCOPE_SIGNAL, SCOPE_POWER)

# How many composed heat grids to keep per scope. Each is a full float32 grid (16 MB at the
# 4M-bin cap); every layer/group the panel can show would be unbounded.
HEAT_CACHE_MAX = 4

# How much of a macro's own footprint its obstructions have to cover, together, before they
# count as blockage. A fraction rather than an absolute area, so it means the same thing on a
# 130 nm SRAM and a 7 nm one: the alternative drops a block area that a compiler wrote as
# tiles, and keeps pin-access bites that are not keep-outs.
OBS_MIN_FOOTPRINT_FRACTION = 0.10

# Gaps below this, between obstruction shapes on one layer, are closed before that judgement.
# A tessellated blockage separated by less than a track pitch is one region, not a field of
# islands: every routing layer of every PDK measured here has a pitch above 0.14 um.
OBS_CLOSE_UM = 0.1


class GcMonitor:
    """Time inside the collector, and collections per generation.

    Worth measuring rather than assuming, because the cost is invisible where it happens: a
    live set of millions of objects - one power net held whole, every component of a flat
    design - makes each gen-2 collection walk all of it, and the walk is attributed to
    whichever code happened to be allocating when it fired.
    """

    def __init__(self):
        self.seconds = 0.0
        self.counts = [0, 0, 0]
        self._started = None
        gc.callbacks.append(self)

    def __call__(self, phase, info):
        if phase == "start":
            self._started = time.perf_counter()
        else:
            self.seconds += time.perf_counter() - self._started
            self.counts[info["generation"]] += 1

    def close(self) -> None:
        gc.callbacks.remove(self)


def resident_mb():
    """(resident, peak) megabytes, or (None, None) where the OS will not say.

    /proc first, because the runs that matter are on Linux and it is where the request's
    memory limit bites; psutil only if it happens to be installed, since it is not a
    dependency.
    """
    try:
        with open("/proc/self/status") as handle:
            found = {line.split(":")[0]: line.split()[1] for line in handle
                     if line.startswith(("VmRSS", "VmHWM"))}
        return int(found["VmRSS"]) / 1024, int(found["VmHWM"]) / 1024
    except (OSError, KeyError, IndexError):
        pass
    try:
        import psutil
        info = psutil.Process().memory_info()
        return info.rss / 1e6, getattr(info, "peak_wset", info.rss) / 1e6
    except Exception:                                   # noqa: BLE001 - best effort only
        return None, None


class Stages:
    """Per-stage seconds, logged as each stage closes.

    A run used to have exactly one elapsed number - the parser's own "End DEF parsing in
    7005s" - which covers parsing, conversion and rasterisation together and so cannot say
    where the time went. One line per stage is what makes a real run diagnosable from its log
    alone, which is the only thing available when the design cannot be handed over.
    """

    def __init__(self):
        self.seconds: Dict[AnyStr, float] = {}
        self.gc = GcMonitor()
        self._name = "start"
        self._started = time.perf_counter()

    def mark(self, name: AnyStr, detail: AnyStr = "") -> None:
        """Close the open stage, report it, and open ``name``.

        ``detail`` describes the stage being *closed* - its elapsed time and what it
        produced belong on the same line - so a call reads "open this, and here is what the
        last one did".
        """
        now = time.perf_counter()
        elapsed = now - self._started
        self.seconds[self._name] = self.seconds.get(self._name, 0.0) + elapsed
        resident = resident_mb()[0]
        logger.info("metal: stage %-17s %9.2fs  %s%s", self._name, elapsed, detail,
                    "" if resident is None else f"  rss {resident:,.0f} MB")
        self._name, self._started = name, now

    def close(self) -> Dict[AnyStr, float]:
        self.mark("done")
        self.seconds.pop("done", None)
        self.gc.close()
        return self.seconds


class MetalData:
    """Per-layer routing utilisation, ready to render.

    Duck-types the parts of :class:`~vlsi_viewer.physical.PhysicalData` that
    :class:`~vlsi_viewer.ui_layout.LayoutView` uses - ``extent``, ``grid_size``, ``rows``,
    ``cols``, ``boundary_polys`` and ``heat(kind)`` - so the existing view drives it with no
    special casing. Unlike the physical grids it composes on demand, because a metal map has
    state (which layers, which scope) that a plain array lookup cannot carry.
    """

    def __init__(self, top_name, boundary_polys, grid_size, extent, rows, cols,
                 layers: Sequence[RouteLayer], capacity_base,
                 blocked: Dict[int, np.ndarray], macro_block_layers: int,
                 grids: Dict[Tuple[int, str], np.ndarray], warnings: List[AnyStr],
                 blockage: Dict = None, totals: Dict = None, stats: Dict = None,
                 filtered_layers: Sequence = (), layer_stats: Dict = None,
                 dbs: Sequence = (), reused: Sequence = (), replayed: Sequence = ()):
        self.top_name = top_name
        self.boundary_polys = boundary_polys
        self.grid_size = float(grid_size)
        self.extent = extent
        self.rows = int(rows)
        self.cols = int(cols)
        self.layers = list(layers)
        # The layers of the tech LEF's stack that the requested range left out. Kept so the
        # status bar can say the map is a *range* rather than a short stack, and so a caller
        # can tell the two apart without the tech object.
        self.filtered_layers = tuple(filtered_layers)
        self.macro_block_layers = int(macro_block_layers)
        self.warnings = list(warnings)
        # What came out of an intermediate db rather than out of a DEF read: the db files this
        # run was handed, and the blocks whose wiring none of them had to be re-parsed for. Both
        # are provenance - the summary prints them so a fast run cannot be mistaken for a slow one.
        self.dbs = list(dbs)
        self.reused = list(reused)
        # The same provenance, one step slower: a block whose *stored shapes* were rasterised here
        # because the grids in its db were drawn for a different design. Kept apart from `reused`
        # so a summary can say which of the two a fast run actually was.
        self.replayed = list(replayed)
        # How the blockage was decided - which macros declared OBS, which fell back to the
        # layer count. The readout reports it, because the two are not equally trustworthy.
        self.blockage = dict(blockage or {})
        # What the stream dropped and why: vias, jogs, unknown layers, degenerate shapes,
        # polygon edges. The warnings say it in prose; this is the same thing a caller can
        # read, for a summary line or a benchmark.
        self.totals = dict(totals or {})
        # What the input text was like, as opposed to what came out of it - forms, points,
        # statement sizes, the layer names it uses. See `DefParser.getStats`.
        self.stats = dict(stats or {})
        # The same counters as `totals`, split by layer: one row per measured layer plus the
        # shapes skipped by name. `totals` answers "how many"; this answers "on which layer",
        # which is the question a map answers and a log did not.
        self.layer_stats = layer_stats or {"rows": [], "filtered_by_layer": {},
                                           "via_points_by_layer": {}, "via_unattributed": 0}
        self._capacity_base = np.asarray(capacity_base, dtype=np.float64)
        self._grids = grids                    # (layer index, scope) -> inflated area
        self._scope = SCOPE_ALL
        self._cache: "OrderedDict[Tuple[str, str], np.ndarray]" = OrderedDict()
        # Routable area per layer, computed once. A macro can block a non-contiguous set of
        # layers - its OBS names them - so there is no "bottom layers" pair to switch between;
        # a layer with no entry keeps the whole die. Precomputed rather than derived in
        # `_routable`, which is called per layer by `heat` and per pixel by `cell_detail`.
        self._routable: Dict[int, np.ndarray] = {
            int(index): np.clip(self._capacity_base - area, 0.0, None)
            for index, area in blocked.items()}
        # Full-grid products reused by `heat`, `layer_util` and `cell_detail`; without these
        # every hover allocated one capacity grid per selected layer and the SCOPE_ALL sum.
        self._capacity_cache: Dict[int, np.ndarray] = {}
        self._consumed_cache: Dict[Tuple[int, str], Optional[np.ndarray]] = {}
        self._layer_util_cache: Dict[Tuple[str, int], float] = {}

    # -- geometry --------------------------------------------------------------------

    @property
    def routable_top(self) -> np.ndarray:
        """The die's own area per cell, before any macro takes a bite out of it."""
        return self._capacity_base

    @property
    def blocked_layers(self) -> List[int]:
        """Layer indices some macro blocks. Empty when no macro blocks anything."""
        return sorted(self._routable)

    @property
    def stack_note(self) -> str:
        """How to describe the measured stack: the range when it is one, else the count.

        Without the ends, `9 layers` reads as a short stack rather than a filtered one - and
        the number is the only place a user can check that the range they typed landed where
        they meant, short of counting rows in the panel.
        """
        total = len(self.layers) + len(self.filtered_layers)
        if not self.filtered_layers:
            return f"{total} layers"
        return (f"layers {self.layers[0].name}..{self.layers[-1].name} "
                f"({len(self.layers)} of {total})")

    @property
    def horizontal(self) -> List[RouteLayer]:
        return [layer for layer in self.layers if layer.is_horizontal]

    @property
    def vertical(self) -> List[RouteLayer]:
        return [layer for layer in self.layers if not layer.is_horizontal]

    @property
    def scope(self) -> str:
        return self._scope

    def set_scope(self, scope: AnyStr) -> None:
        if scope not in SCOPES:
            raise ValueError(f"unknown scope {scope!r}; expected one of {SCOPES}")
        if scope != self._scope:
            self._scope = scope
            self._cache.clear()

    def _routable_area(self, layer: RouteLayer) -> np.ndarray:
        """The layer's routable area per cell: the die, less whatever a macro blocks there."""
        return self._routable.get(int(layer.index), self._capacity_base)

    def capacity(self, layer: RouteLayer) -> np.ndarray:
        """Available routing resource per cell, in the same units as the consumed area."""
        index = int(layer.index)
        cached = self._capacity_cache.get(index)
        if cached is None:
            cached = self._routable_area(layer) * self.pitch_factor(layer)
            self._capacity_cache[index] = cached
        return cached

    @staticmethod
    def pitch_factor(layer: RouteLayer) -> float:
        """``(W + S) / P`` - the share of a cell that is usable metal-plus-spacing.

        1.0 when the layer's pitch is exactly its width plus its spacing, which is the usual
        case; below 1.0 the layer's tracks are further apart than their rules require, and
        without this the same wiring would read as less congested than it is.

        Public because the layer table reports it: the GUI has no business re-deriving the
        formula, or its tooltip would drift from the number the map is drawn from.
        """
        if layer.pitch <= 0:
            return 1.0
        return (layer.width + layer.spacing) / layer.pitch

    def _consumed(self, layer: RouteLayer, scope: AnyStr):
        """Inflated area consumed on one layer, or None if it carries nothing.

        None rather than a zeros grid, because a design has a grid only for the layers and
        scopes it actually uses and allocating the rest would cost more than the metric.
        """
        cache_key = (int(layer.index), scope)
        if cache_key in self._consumed_cache:
            return self._consumed_cache[cache_key]
        if scope == SCOPE_ALL:
            # Keyed by the scope *strings*, the same as `_GridSink.grids()` uses. Looking
            # these up with the routing module's integer SIGNAL/POWER constants silently
            # matched nothing, which left the default scope drawing an empty map.
            signal = self._grids.get((layer.index, SCOPE_SIGNAL))
            power = self._grids.get((layer.index, SCOPE_POWER))
            if signal is None:
                out = power
            elif power is None:
                out = signal
            else:
                out = signal + power
        else:
            key = (layer.index, SCOPE_SIGNAL if scope == SCOPE_SIGNAL else SCOPE_POWER)
            out = self._grids.get(key)
        self._consumed_cache[cache_key] = out
        return out

    def layer_util(self, layer: RouteLayer) -> float:
        """Mean utilisation of one layer, for the panel's per-layer readout."""
        cache_key = (self._scope, int(layer.index))
        if cache_key in self._layer_util_cache:
            return self._layer_util_cache[cache_key]
        consumed = self._consumed(layer, self._scope)
        if consumed is None:
            util = 0.0
        else:
            capacity = self.capacity(layer)
            live = capacity > 0
            if not live.any():
                util = 0.0
            else:
                util = float(np.clip(consumed[live] / capacity[live], 0.0, 1.0).mean())
        self._layer_util_cache[cache_key] = util
        return util

    # -- composition -----------------------------------------------------------------

    def kinds(self) -> List[Tuple[str, str]]:
        """``(kind, label)`` for the map selector, one entry per layer, bottom to top.

        The layer panel builds its own group kinds from the checkboxes; this is what the
        combo shows when nothing is grouped.
        """
        return [(self.layer_kind(layer),
                 f"{layer.name} {'H' if layer.is_horizontal else 'V'}")
                for layer in self.layers]

    @staticmethod
    def layer_kind(layer: RouteLayer) -> str:
        return f"L:{layer.name}"

    @staticmethod
    def group_kind(names: Sequence[AnyStr]) -> str:
        """A canonical group kind: sorted by name, so the cache key is stable."""
        return "G:" + ",".join(sorted(names))

    def layers_of(self, kind: AnyStr) -> List[RouteLayer]:
        """The layers a kind selects. An unknown layer name selects nothing, not everything."""
        if kind.startswith("L:"):
            name = kind[2:]
            return [layer for layer in self.layers if layer.name == name]
        if kind.startswith("G:"):
            names = set(kind[2:].split(","))
            return [layer for layer in self.layers if layer.name in names]
        raise ValueError(f"unsupported map kind {kind!r}")

    def heat(self, kind: AnyStr) -> np.ndarray:
        """The composed map for ``kind``, at the current scope.

        Never NaN: ``heatmap.grid_to_image`` has no NaN handling, and a NaN propagates into
        the colour lookup and paints garbage. A cell with no routable area - entirely under a
        macro, on a blocked layer - reads 0.0, which renders as "nothing routable here".
        """
        cache_key = (kind, self._scope)
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._cache.move_to_end(cache_key)
            return cached
        layers = self.layers_of(kind)
        consumed = np.zeros((self.rows, self.cols), dtype=np.float64)
        capacity = np.zeros((self.rows, self.cols), dtype=np.float64)
        for layer in layers:
            layer_consumed = self._consumed(layer, self._scope)
            if layer_consumed is not None:
                consumed += layer_consumed
            capacity += self.capacity(layer)
        with np.errstate(divide="ignore", invalid="ignore"):
            out = np.divide(consumed, capacity, out=np.zeros_like(consumed),
                            where=capacity > 0)
        out = np.clip(out, 0.0, 1.0).astype(np.float32)
        self._cache[cache_key] = out
        while len(self._cache) > HEAT_CACHE_MAX:
            self._cache.popitem(last=False)
        return out

    def max_util(self, kind: AnyStr) -> float:
        grid = self.heat(kind)
        return float(grid.max()) if grid.size else 0.0

    def mean_util(self, kind: AnyStr) -> float:
        """Mean over cells that have any capacity - the rest would dilute it.

        "Any capacity" is deliberately the same test the map uses. A cell a macro leaves a
        sliver of is a hot cell on the map - a small denominator and real metal on top of it -
        so excluding it here would make the summary disagree with the picture.
        """
        layers = self.layers_of(kind)
        if not layers:
            return 0.0
        routable = sum(self._routable_area(layer) > 0 for layer in layers) > 0
        grid = self.heat(kind)
        return float(grid[routable].mean()) if routable.any() else 0.0

    def cell_detail(self, ix: int, iy: int, kind: AnyStr) -> dict:
        """Everything behind one pixel, for the readout that makes the map checkable.

        Reports ``D``, ``C`` and ``U`` per selected layer plus the group's ``sum(D)/sum(C)``,
        so a user can confirm the colour they see is the arithmetic they expect rather than
        taking the ramp on trust.
        """
        if not (0 <= ix < self.cols and 0 <= iy < self.rows):
            raise IndexError(f"cell ({ix}, {iy}) is outside the {self.rows}x{self.cols} grid")
        per_layer = []
        total_d = total_c = 0.0
        for layer in self.layers_of(kind):
            consumed_grid = self._consumed(layer, self._scope)
            consumed = 0.0 if consumed_grid is None else float(consumed_grid[iy, ix])
            capacity = float(self.capacity(layer)[iy, ix])
            total_d += consumed
            total_c += capacity
            per_layer.append({
                "name": layer.name,
                "direction": "H" if layer.is_horizontal else "V",
                "consumed": consumed,
                "capacity": capacity,
                "util": (consumed / capacity) if capacity > 0 else 0.0,
                "pitch_factor": self.pitch_factor(layer),
            })
        return {
            "ix": ix, "iy": iy,
            "x": self.extent[0] + (ix + 0.5) * self.grid_size,
            "y": self.extent[1] + (iy + 0.5) * self.grid_size,
            "layers": per_layer,
            "consumed": total_d,
            "capacity": total_c,
            "util": min(1.0, total_d / total_c) if total_c > 0 else 0.0,
            "scope": self._scope,
            "macro_block_layers": self.macro_block_layers,
        }

    def __repr__(self):
        return (f"MetalData(top={self.top_name!r}, {self.rows}x{self.cols} @ "
                f"{self.grid_size:g}um, {len(self.layers)} layers)")


class _GridSink:
    """Collects the stream's shapes into one :class:`~vlsi_viewer.raster.Bins` per layer.

    One bin accumulator per (layer, scope) pair, created on first use: a design that puts no
    metal on a layer does not pay for its grid, and most designs use power on only the bottom
    few layers.
    """

    def __init__(self, extent, grid_size):
        self.extent = extent
        self.grid_size = grid_size
        self._bins: Dict[Tuple[int, int], Bins] = {}
        self.n_polygons = 0
        self.n_diagonals = 0

    def _bins_for(self, layer_index, scope) -> Bins:
        key = (layer_index, scope)
        bins = self._bins.get(key)
        if bins is None:
            bins = self._bins[key] = Bins(self.extent, self.grid_size)
        return bins

    def add_rects(self, layer_index, scope, x0, y0, x1, y1) -> None:
        self._bins_for(layer_index, scope).add_rects(x0, y0, x1, y1)

    def add_diagonal(self, layer_index, scope, x0, y0, x1, y1, half_width) -> None:
        self.n_diagonals += 1
        self._bins_for(layer_index, scope).add_segment(x0, y0, x1, y1, half_width)

    def add_polygon(self, layer_index, scope, ring) -> None:
        self.n_polygons += 1
        self._bins_for(layer_index, scope).add_polygon(ring)

    def add_grids(self, grids: Dict[Tuple[int, str], np.ndarray]) -> None:
        """Fold another sink's grids into this one; see `Bins.add_grid`."""
        for (layer_index, named_scope), grid in grids.items():
            scope = SIGNAL if named_scope == SCOPE_SIGNAL else POWER
            self._bins_for(layer_index, scope).add_grid(grid)

    def grids(self) -> Dict[Tuple[int, str], np.ndarray]:
        named = {}
        for (layer_index, scope), bins in self._bins.items():
            named[(layer_index, SCOPE_SIGNAL if scope == SIGNAL else SCOPE_POWER)] = \
                bins.grid()
        return named


# The summary, as the lines it is logged in. Each label names the keys it carries; `layers` is
# expanded to one line per layer rather than one line holding them all. The dict itself is still
# built as a whole, so a key added without a home here is caught rather than dropped: the tests
# read the summary back through this mapping and would come up short a field.
SUMMARY_SECTIONS = (
    ("run", ("design", "version", "grid", "grid_size_um", "die_um")),
    ("params", ("params",)),
    ("inputs", ("inputs",)),
    ("stages_s", ("stages_s",)),
    ("shapes", ("shapes",)),
    ("input_text", ("input_text",)),
    ("layers", ()),                    # expanded, one line each
    ("blockage", ("blockage",)),
    ("filtered_layers", ("filtered_layers", "layers_not_in_tech")),
    ("memory", ("rss_mb", "peak_rss_mb", "gc_s", "gc_counts")),
    ("warnings", ("warnings",)),
)


def _layer_summary_fields(stats: Dict, layer: RouteLayer, data: "MetalData") -> Dict:
    """One layer's per-shape numbers, for the summary's `layer <name>` line.

    The same numbers the table prints: counts from the stream's per-layer rows, area and
    utilisation read back from the built map, which is where the map gets them.
    """
    row = _layer_row(stats, layer)
    consumed = data._consumed(layer, SCOPE_ALL)
    return {"shapes": row[L_SHAPES],
            "vias": row[L_VIAS] + stats.get("via_points_by_layer", {}).get(layer.name, 0),
            "jogs": row[L_JOGS], "diagonals": row[L_DIAGONALS],
            "degenerate": row[L_DEGENERATE], "unusable": row[L_UNUSABLE],
            "signal": row[L_SIGNAL], "power": row[L_POWER],
            "area_um2": 0.0 if consumed is None else round(float(consumed.sum()), 3),
            "util": round(float(data.layer_util(layer)), 5)}


def _layer_row(stats: Dict, layer: RouteLayer) -> List[int]:
    """One layer's row of counts, zeroes when the layer carried nothing."""
    rows = stats.get("rows") or []
    return rows[layer.index] if layer.index < len(rows) else [0] * len(LAYER_COLUMNS)


def _log_layer_table(data: MetalData) -> None:
    """Report each measured layer's shapes, area and utilisation, and what was skipped.

    The describe lines are global: a run can say that 108 M vias were omitted and not which layer
    they were on, and a layer's utilisation was only ever readable off the map. This is the
    per-layer half of the same numbers - read back rather than recomputed, so the table and the map
    cannot disagree - and the skipped line answers the other half of what a layer range asks: how
    much of the design it left out, and where.
    """
    stats = data.layer_stats
    rows = [_layer_row(stats, layer) for layer in data.layers]
    if any(row[L_SHAPES] for row in rows):
        logger.info("metal: shapes per layer")
        logger.info("  %-6s %-10s %-4s %13s %12s %8s", "layer", "dir", "usable", "shapes",
                    "area um2", "util")
        for layer, row in zip(data.layers, rows):
            # A layer nothing was measured on has no grid at all, which is not the same as a
            # layer that measured zero - and is exactly the row a reader wants to see.
            consumed = data._consumed(layer, SCOPE_ALL)
            area = 0.0 if consumed is None else float(consumed.sum())
            logger.info("  %-6s %-10s %-4s %13s %12.1f %7.1f %%", layer.name,
                        layer.direction or "-", "yes" if layer.usable else "no",
                        f"{row[L_SHAPES]:,}", area, 100.0 * data.layer_util(layer))
        logger.info("  %-6s %11s %11s %11s %11s %11s", "layer", "vias", "jogs", "diagonals",
                    "signal", "power")
        for layer, row in zip(data.layers, rows):
            vias = row[L_VIAS] + stats.get("via_points_by_layer", {}).get(layer.name, 0)
            logger.info("  %-6s %11s %11s %11s %11s %11s", layer.name, f"{vias:,}",
                        f"{row[L_JOGS]:,}", f"{row[L_DIAGONALS]:,}", f"{row[L_SIGNAL]:,}",
                        f"{row[L_POWER]:,}")
    if stats.get("filtered_by_layer"):
        skipped = ", ".join(
            f"{name} {count / 1e6:.1f} M" for name, count in
            sorted(stats["filtered_by_layer"].items(), key=lambda item: -item[1]))
        logger.info("metal: skipped outside the layer range: %s", skipped)
    if stats.get("via_unattributed"):
        # Said out loud rather than dropped: these are vias whose form states no layer, and a
        # column that quietly omitted them would be worse than one that says it cannot place them.
        logger.info("metal: %s via point(s) could not be placed on a layer - their form names no "
                    "layer of its own", f"{stats['via_unattributed']:,}")


def _check_layer_totals(data: MetalData) -> None:
    """Compare the per-layer columns against the counters they are a split of, and say so.

    A run reported 2,730 more emitted shapes than its layers could hold, and nothing noticed: the
    table and the totals are printed from different places, and a divergence between them is a
    question about a screenshot until something looks. This looks, once per run, and names the
    difference - which is the only way a defect there can be settled from a log.

    A warning rather than an error: the map is still built from the same numbers either way, and a
    run that measured what it measured is worth having even if its table is short a few shapes.
    """
    stats = data.layer_stats
    rows = stats.get("rows") or []
    sums = {name: sum(row[index] for row in rows) for index, name in enumerate(LAYER_COLUMNS)}
    wrong = [(column, sums[column], data.totals.get(counter))
             for column, counter in (("shapes", "emitted"), ("jogs", "jogs"),
                                     ("diagonals", "diagonals"), ("degenerate", "degenerate"),
                                     ("unusable", "unusable"))
             if sums[column] != data.totals.get(counter)]
    placed = sums["vias"] + stats.get("via_unattributed", 0)
    if placed != data.totals.get("vias"):
        wrong.append(("vias+unattributed", placed, data.totals.get("vias")))
    if wrong:
        logger.warning(
            "metal: the per-layer counts do not add up to the totals (%s); the table and the "
            "summary are printed from the same counters, so this is a defect in the build rather "
            "than something the run did",
            ", ".join(f"{column} {got:,} vs {expected:,}" for column, got, expected in wrong))


def _log_summary(summary: Dict) -> None:
    """Log the run's evidence as one short line per section.

    This was a single record - the whole dict, sorted, on one line of about 4,000 characters.
    Every field was there and none of them could be found: a line that long among a run's
    progress is not something a reader searches, and the fields a log is *for* are the ones
    looked up by name.
    """
    for label, keys in SUMMARY_SECTIONS:
        if label == "layers":
            for layer in summary["layers"]:
                logger.info("metal-summary: %-15s %s", f"layer {layer['name']}",
                            json.dumps(layer, sort_keys=True, default=str))
            continue
        present = [key for key in keys if key in summary]
        if not present:
            continue
        payload = (summary[present[0]] if len(present) == 1
                   else {key: summary[key] for key in present})
        logger.info("metal-summary: %-15s %s", label,
                    json.dumps(payload, sort_keys=True, default=str))


def _new_text_stats() -> Dict:
    """One block's input characterisation, in the shape `fold_stats` accumulates into."""
    return {"forms": 0, "points": 0, "lines": 0, "statement_lines_max": 0,
            "statement_chars_max": 0, "points_max": 0, "rects": 0, "layers_used": set()}


def _text_from_header(stats: Dict) -> Dict:
    """A db's stored input characterisation, back in that shape."""
    text = _new_text_stats()
    for key in ("forms", "points", "lines", "rects", "statement_lines_max",
                "statement_chars_max", "points_max"):
        text[key] = stats.get(key, 0)
    text["layers_used"] = set(stats.get("layers_used", ()))
    return text


def _components_table(db: "metal_db.BlockDb"):
    """The block table a db stands in for: its remembered components, as a DataFrame.

    ``HierarchyAssembler`` reads ``cell_name``/``orient``/``location_x``/``location_y`` off
    ``blocks[name][0]`` and looks only for block names, and ``_macro_blockage`` looks only for
    macro names - so these rows answer both, and no other code learns that the block came from a
    db rather than from pass 1.
    """
    import pandas as pd

    rows = db.component_rows()
    return pd.DataFrame({"cell_name": [row[0] for row in rows],
                         "orient": [row[1] for row in rows],
                         "location_x": [row[2] for row in rows],
                         "location_y": [row[3] for row in rows]})


def _db_boundary(db: "metal_db.BlockDb"):
    """The block's own outline, which its DEF's boundary gave and its db kept."""
    stored = db.header["boundary"]
    return None if stored is None else [(float(x), float(y)) for x, y in stored]


def _sink_from_db(db: "metal_db.BlockDb", tech, extent, grid_size) -> "_GridSink":
    """A sink holding one db's grids, keyed back to the live stack's positions."""
    sink = _GridSink(extent, grid_size)
    index_of = {layer.name: layer.index for layer in tech.layers}
    expected = (int(db.header["rows"]), int(db.header["cols"]))
    for (layer_name, scope), grid in db.grids.items():
        index = index_of.get(layer_name)
        if index is None:
            raise ValueError(f"db names layer {layer_name!r}, which the tech LEF does not "
                             f"declare")
        grid = np.asarray(grid)
        if grid.shape != expected:
            # The header is the db's own account of its grid; an array that disagrees with it is
            # a truncated or hand-made file, and worth its own message rather than the
            # rasteriser's bare shape error.
            raise ValueError(f"db for {db.block!r} holds a {grid.shape} grid for layer "
                             f"{layer_name}, its header says {expected}")
        sink.add_grids({(index, scope): grid})
    return sink


def _part_prefix(def_path, dump_db):
    """Where a block's geometry parts go, or ``None`` when this run is not dumping."""
    if dump_db is None:
        return None
    return metal_db.db_path_for(def_path, dump_db) + ".part"


def _section_writer(def_path, dump_db, index):
    """This process's part of a block's geometry, or ``None`` when this run is not dumping."""
    prefix = _part_prefix(def_path, dump_db)
    return None if prefix is None else metal_db.SectionWriter(f"{prefix}{index}")


def _remove_parts(paths) -> None:
    """Delete the intermediate parts of a dump, best effort - the parent's job, as in `parallel`."""
    for path in paths:
        try:
            os.unlink(str(path))
        except FileNotFoundError:
            pass                    # a part that was never written is nothing to report
        except OSError as exc:      # pragma: no cover - best effort
            logger.warning("metal: could not remove the db part %s (%s)", path, exc)


def _remembered_components(table, cells):
    """The rows a db keeps: cells that are LEF macros, and cells the LEF does not have.

    A macro's rows are the blockage's input. A cell the LEF does not have is what a sub-block
    looks like when its own DEF is not part of the run, so those rows are what lets a parent's db
    place a sub-block later. Every other row is a standard cell, whose footprint the LEF already
    gives - keeping those would make a db as large as the DEF it exists to avoid reading.
    """
    columns = ["cell_name", "orient", "location_x", "location_y"]
    if cells is None:
        # No macro LEF: nothing can be told apart from anything, so the db remembers no
        # components rather than all three million of them.
        return table.iloc[0:0][columns]
    macros = set(cells.index[cells["is_macro"].astype(bool)])
    keep = table["cell_name"].isin(macros) | ~table["cell_name"].isin(cells.index)
    return table.loc[keep.to_numpy(), columns]


def _layer_rows_by_name(block_layers: Dict, tech) -> Dict:
    """One block's layer rows - positional in the live stack - keyed by layer name."""
    return {tech.layers[index].name: [int(v) for v in row]
            for index, row in enumerate(block_layers["rows"]) if index < len(tech.layers)}


def _rescaled(header: Dict, placements: int) -> Tuple[Dict, Dict]:
    """A db's counters and layer rows, moved from the placements it was dumped at to this run's.

    Two things in a db are counted *per placement* rather than per parse: ``emitted``, and the
    three row columns that count shapes - the stream scales those by its own frame count as it
    emits (`ShapeStream._emit`), so that its count matches what its sink was handed. A block
    dumped on its own was placed once and is being replayed into however many placements this
    design gives it, so those are the numbers that move. Everything else in the header was
    counted once per parse, and `fold_block` applies this run's placement count to it.
    """
    counters = dict(header["totals"])
    rows = {name: list(row) for name, row in header["layer_stats"]["rows"].items()}
    dumped_at = max(len(header.get("frames") or ()), 1)
    if placements != dumped_at:
        scale = placements / dumped_at
        counters["emitted"] = int(round(counters.get("emitted", 0) * scale))
        for row in rows.values():
            for index in (L_SHAPES, L_SIGNAL, L_POWER):
                row[index] = int(round(row[index] * scale))
    return counters, dict(header["layer_stats"], rows=rows)


def _layer_stats_in_position(stored: Dict, tech) -> Dict:
    """A db's layer rows, put back into the positions of the live tech LEF's stack."""
    return {"rows": [list(stored["rows"].get(layer.name, [0] * len(LAYER_COLUMNS)))
                     for layer in tech.layers],
            "filtered_by_layer": dict(stored["filtered_by_layer"]),
            "via_points_by_layer": dict(stored["via_points_by_layer"]),
            "via_unattributed": int(stored["via_unattributed"])}


def _db_grids_for(name, sink: "_GridSink", tech) -> Dict:
    """A parsed block's grids, keyed by layer *name* - the key a db is written and read by."""
    names = {layer.index: layer.name for layer in tech.layers}
    return {(names[index], scope): grid for (index, scope), grid in sink.grids().items()}


def build_metal(def_paths: Sequence[AnyStr], lef_paths: Sequence[AnyStr],
                tech_paths: Sequence[AnyStr], grid_size: float = None,
                macro_block_layers: int = None, min_segment=None,
                top: AnyStr = None, on_progress=None, cancel=None,
                jobs: int = 1, min_layer: int = None, max_layer: int = None,
                work_dir: AnyStr = None, db_paths: Sequence[AnyStr] = None,
                dump_db: AnyStr = None, def_parser: str = "python") -> MetalData:
    """Build the per-layer utilisation grids for a DEF hierarchy.

    The DEFs are read twice, deliberately. The first pass takes only the components and the
    boundary - which is all the parser reads by default, so it stops at ``END COMPONENTS``
    and costs little - and yields the block table. The second pass knows each block's global
    frame and can therefore stream its wiring straight into the accumulating grids without
    ever holding the geometry. Reading once would mean buffering every segment, which at 10^8
    segments is gigabytes.

    ``min_layer`` and ``max_layer`` restrict the measurement to a range of the tech LEF's
    routing layers - 1-based stack positions, the numbers the layer panel labels its rows
    with. A real design routes M2..B2 while its stack also holds M1 and the thick top metals,
    which measure nothing but add rows, grids and noise. Wiring on the excluded layers is
    counted as ``filtered`` rather than silently dropped, and the range is logged by *name*,
    because the numbers are only meaningful against the stack they were counted in.

    ``cancel`` is an optional callable consulted during the wiring pass; when it returns True
    the build stops and returns what it has measured, with a warning saying so. A chip-level
    build runs for hours, and the useful answer to "this input was wrong" is a partial map in
    seconds rather than a killed job. It may be called from another thread as well as this one -
    with ``jobs > 1`` the workers cannot hold the callable at all, so a watcher thread polls it
    and raises the flag they read - so it has to be safe to call from anywhere, as a
    `threading.Event`'s own `is_set` is.

    ``jobs`` above 1 runs the wiring pass across that many processes (see :mod:`parallel`). The
    default is 1, so the flow the tests pin is the one that runs unless a caller asks otherwise.

    ``db_paths`` are intermediate dbs (see :mod:`metal_db`): a block whose db matches this run is
    not parsed at all, and one whose DEF changed in place is re-parsed while the others are not.
    ``dump_db`` writes one db per DEF input into that directory, after the build has finished -
    never from a cancelled one, whose grids are a prefix rather than a measurement.

    ``def_parser`` selects the DEF parser backend: ``"python"`` (default, pure Python) or
    ``"c"`` (beta CPython C extension, built with ``deploy_def_c_ext.py``). It is passed to
    both DEF passes and to every ``--jobs`` worker process.
    """
    from .parsers.DEF.cparser import parser_class, validate_def_parser
    validate_def_parser(def_parser)
    parser_stats_before = None
    if def_parser == "c":
        parser_class("c")               # fail before reading anything if it is not built
        from .parsers.DEF import cparser as _cparser
        parser_stats_before = _cparser.get_stats()
    parser_log.log_parser_info(logger, "metal", def_parser)
    grid_size = config.DEFAULT_METAL_GRID_SIZE if grid_size is None else float(grid_size)
    if macro_block_layers is None:
        macro_block_layers = config.DEFAULT_MACRO_BLOCK_LAYERS
    if grid_size <= 0:
        raise ValueError("grid size must be > 0")

    def progress(message):
        if on_progress is not None:
            on_progress(message)

    stages = Stages()
    stages.mark("tech-lef")
    tech = TechRouting.read(tech_paths)
    if not tech.layers:
        raise ValueError("the tech LEF declares no TYPE ROUTING layers; there is nothing "
                         "to measure")
    if min_layer is not None or max_layer is not None:
        # `trimmed` rejects a range that does not fit, which is the only way an empty stack -
        # and with it a window that indexes its first map - could be reached from here.
        declared = tech
        tech = declared.trimmed(min_layer, max_layer)
        logger.info("metal: layers %s..%s (%d of %d), ignoring %s",
                    tech.layers[0].name, tech.layers[-1].name, len(tech.layers),
                    len(declared.layers),
                    ", ".join(layer.name for layer in declared.layers
                              if layer.name in tech.filtered_layers) or "none")

    warnings: List[AnyStr] = []
    # The dbs this run was handed, by the block each one covers. Loaded before pass 1, because a
    # block whose db is valid is not read at all - and every check that does not need the
    # hierarchy can be made here. The frames are the exception: they exist only once the walk
    # has run, so that one check happens at the block.
    dbs: Dict[AnyStr, metal_db.BlockDb] = {}
    db_files: Dict[AnyStr, AnyStr] = {}    # where each came from, for a dump's pass-through copy
    for db_path in list(db_paths or ()):
        try:
            db = metal_db.load(db_path)
        except Exception as exc:      # a truncated or foreign file is a reason, not a crash
            warnings.append(f"ignoring db {os.path.basename(str(db_path))}: {exc}")
            continue
        if db.block in dbs:
            warnings.append(f"two dbs name the block {db.block!r}; the later one is ignored")
            continue
        dbs[db.block] = db
        db_files[db.block] = db_path
    db_params = {"grid_size": grid_size, "min_layer": min_layer, "max_layer": max_layer,
                 "min_segment": min_segment, "macro_block_layers": macro_block_layers}
    tech_key = metal_db.set_key(tech_paths)
    lef_key = metal_db.set_key(lef_paths)
    measured_layers = [layer.name for layer in tech.layers]
    # Which dbs can answer for a block with no DEF read at all: the whole check except the frames
    # and the grid, which only exist once the walk has run and are made at the block instead.
    usable: Dict[AnyStr, metal_db.BlockDb] = {}
    # And which can supply the block's *shapes* when the grids will not do, which is a looser
    # question - the grid size, the macro LEFs and the blockage are all reapplied live by the run
    # that loads them, so they decide nothing about a section of shapes. A db that fails even this
    # one holds shapes this run does not want, and there is nothing to do with it but parse.
    shapeable: Dict[AnyStr, metal_db.BlockDb] = {}
    for block, db in dbs.items():
        strict = metal_db.mismatch(db, params=db_params, tech_key=tech_key, lef_key=lef_key,
                                   layers=measured_layers)
        if strict is None:
            usable[block] = db
        # The DEF the shapes came from, asked about through the path the db itself recorded: a db
        # whose DEF has changed since holds the wrong shapes, and that is settled here rather than
        # left to the block, so a changed DEF stays an ordinary re-parse instead of a warning.
        source = str(db.header.get("def", {}).get("path") or "")
        note = metal_db.source_note(source) if source and os.path.exists(source) else None
        if db.has_geometry and metal_db.mismatch(
                db, params=db_params, layers=measured_layers, tech_key=tech_key,
                param_keys=("min_segment",), def_note=note) is None:
            shapeable[block] = db
        elif strict is not None:
            logger.info("metal: db for %s not used: %s", block, strict)
    # Which DEF a db was written from: the only way to recognise, without parsing it, which block
    # a DEF defines.
    db_for_def = {os.path.abspath(str(db.header["def"]["path"])): db for db in dbs.values()}

    # Pass 1: block table, so every block's frame is known before any wiring is streamed.
    stages.mark("components")
    progress("reading block outlines")
    blocks: Dict[AnyStr, tuple] = {}
    path_of_block: Dict[AnyStr, AnyStr] = {}
    pending: Dict[AnyStr, metal_db.BlockDb] = {}   # to be reused, unless the frames disagree
    skipped: List[AnyStr] = []
    for path in def_paths:
        db = db_for_def.get(os.path.abspath(str(path)))
        if db is not None and usable.get(db.block) is db:
            reason = metal_db.mismatch(db, params=db_params, tech_key=tech_key, lef_key=lef_key,
                                       layers=measured_layers,
                                       def_note=metal_db.source_note(path))
            if reason is None:
                # No DEF read at all: the db carries the boundary, the components the hierarchy
                # and the blockage read, and the wiring itself.
                blocks[db.block] = (_components_table(db), _db_boundary(db))
                path_of_block[db.block] = path
                pending[db.block] = db
                skipped.append(db.block)
                continue
            logger.info("metal: db for %s not used: %s", db.block, reason)
        data = (instance_info_from_def(path, top, def_parser=def_parser)
                if def_parser != "python" else instance_info_from_def(path, top))
        from .loader import load_block
        name, instances, boundary = load_block(data)
        # `data` is the decoded DEF and `instances` the block it was turned into; only the
        # latter outlives this line, and holding both is holding a whole DEF twice.
        del data
        if name in blocks:
            logger.warning("two DEFs define a block named %r; the later one is ignored",
                           name)
            continue
        blocks[name] = (instances, boundary)
        path_of_block[name] = path
        if db is not None and shapeable.get(db.block) is db:
            # The DEF is read anyway - its db cannot serve this run's grids - but it can serve the
            # shapes, and a replay is the cheaper of the two. `parse_block` decides again with the
            # frames in hand, which is what tells the two apart; this only puts the choice there.
            pending[name] = db
    # Blocks a db covers whose DEF was not given at all. A DEF read in this run always wins over
    # a db for the same block name: it is the richer table, and it has just been read. Either
    # flavour stands for the block's existence - the grids to draw it, or the shapes to rasterise
    # here, in which case `parse_block` refuses the grids and replays.
    for block, db in dbs.items():
        if block in blocks or (block not in usable and block not in shapeable):
            continue
        blocks[block] = (_components_table(db), _db_boundary(db))
        pending[block] = db
    if not blocks:
        raise ValueError("no DEF was readable" + (", and no db covered a block" if dbs else ""))
    if skipped:
        logger.info("metal: %d block(s) read from a db with no DEF parsed: %s",
                    len(skipped), ", ".join(sorted(skipped)))

    root = top if (top in blocks) else find_single_top(blocks)
    stages.mark("cell-index", f"{len(blocks)} block(s), root {root!r}")
    # One parse of the macro LEF for the whole build: the cell table and the macros' OBS geometry
    # come out of it together. The blockage measurement used to parse the same library again for
    # the obstructions alone.
    cells, obstructions = _indexed_cells(lef_paths)
    assembler = HierarchyAssembler(blocks, cells)
    # Components the dbs remember that the LEF does not have: the cells that could be sub-blocks
    # of a design this run only has part of. Used to make the missing-cell warning say which of
    # its names are wiring rather than footprint.
    remembered_blocks = set()
    for db in dbs.values():
        for name in db.header["component_cells"]:
            if cells is None or name not in cells.index:
                remembered_blocks.add(name)

    boundary_points = blocks[root][1]
    if boundary_points is None:
        raise ValueError("metal mode requires a 'boundary' on the top-level block")
    xs = [point[0] for point in boundary_points]
    ys = [point[1] for point in boundary_points]
    extent = (min(xs), min(ys), max(xs), max(ys))
    cols = max(1, int(np.ceil((extent[2] - extent[0]) / grid_size)))
    rows = max(1, int(np.ceil((extent[3] - extent[1]) / grid_size)))

    # Capacity: the die's own area per cell, then the macro footprint removed from the
    # layers macros block. Both are the rasteriser's job - it already does exact per-bin
    # clipping, and reusing it keeps one definition of "area in this cell".
    stages.mark("capacity", f"{0 if cells is None else len(cells):,} cell(s) from "
                            f"{len(lef_paths)} LEF file(s)")
    progress("measuring capacity")
    die = Bins(extent, grid_size)
    die.add_polygon([(float(x), float(y)) for x, y in boundary_points])
    capacity_base = die.grid(dtype="float64")

    stages.mark("blockage", f"{rows} x {cols} grid @ {grid_size:g} um, die "
                            f"{extent[2] - extent[0]:.1f} x {extent[3] - extent[1]:.1f} um")
    # The fallback counts from the bottom of the stack the LEF declares, not from the bottom of
    # what is being measured: `--min-layer 2` must not move the guess onto a layer the caller
    # asked to keep. See `TechRouting.fallback_layers`.
    blocked, blockage = _macro_blockage(assembler, blocks, cells, obstructions, tech, extent,
                                        grid_size, root, macro_block_layers,
                                        tech.fallback_layers(macro_block_layers), warnings)

    if rows * cols > config.DEFAULT_METAL_MAX_BINS:
        warnings.append(
            f"the grid is {rows} x {cols} = {rows * cols:,} cells, above the "
            f"{config.DEFAULT_METAL_MAX_BINS:,} this is tuned for; expect roughly "
            f"{rows * cols * 4 / 1e6:.0f} MB per layer. A coarser --grid-size would fit "
            f"this design in about {np.sqrt(rows * cols / config.DEFAULT_METAL_MAX_BINS):.1f}x "
            f"less memory")

    # Pass 2: stream each block's wiring through its frame. Imported here rather than at module
    # scope because `parallel` takes `_GridSink` from this module, and a worker needs the same
    # sink the caller uses.
    from .parallel import (effective_workers, fold_stats, ignore_interrupts, input_size,
                           layer_stats_of, merge_layer_stats, new_layer_stats, parse_parallel)

    # `--jobs` is a cap: a pool costs a second or two of interpreter startup and a full scan of
    # the file per worker, so a small DEF is parsed in one process whatever the caller asked for.
    workers = effective_workers(def_paths, jobs)
    # Always reported, not only when the count is reduced: it is the number the cap was applied
    # to, and the only place a log says how big the DEF really is. The uncompressed size,
    # because that is the work - a `.gz`'s own size is its compressed one, and gzip's trailer is
    # modulo 2^32 (see `input_size`).
    logger.info("metal: %d MB of DEF (uncompressed); %d worker(s)%s",
                sum(input_size(path) for path in def_paths) / 1e6, workers,
                "" if workers == jobs else f" of {jobs} requested")
    jobs = workers

    stages.mark("routing", f"{len(blockage)} macro type(s) with obstruction data")
    sink = _GridSink(extent, grid_size)
    # From SHAPE_COUNTERS rather than typed out: a counter added to the stream has to appear
    # here and in the summary, and the way it goes missing is by being written down twice.
    totals = {name: 0 for name, _attribute in SHAPE_COUNTERS}
    # The same counters split by layer, summed over blocks the way `totals` is. Kept beside
    # `totals` rather than inside it: `SHAPE_COUNTERS` is what the tests' goldens compare against,
    # and a per-layer structure does not belong in a flat dict of scalars.
    layer_stats = new_layer_stats()
    # Summed over blocks: what the DEFs were like, as opposed to what came out of them.
    text_stats: Dict[AnyStr, object] = {"forms": 0, "points": 0, "lines": 0,
                                        "statement_lines_max": 0, "statement_chars_max": 0,
                                        "points_max": 0, "rects": 0, "layers_used": set()}

    def on_block(name, frame: Frame) -> None:
        """Collect a block's placements. The wiring is parsed once per block, below."""
        if name not in path_of_block and name not in pending:
            # A block we can see but have neither a DEF nor a db for: its wires cannot be
            # measured. Said once, because silently omitting a whole sub-block's routing is the
            # kind of thing nobody notices in a picture.
            warnings.append(f"block {name!r} is instantiated but no DEF or db defines it; its "
                            f"wiring is not counted")
            return
        placements.setdefault(name, []).append(frame)

    # What each block measured, as it measured it: unscaled by its placement count, because the
    # fold below applies that and a db stores what a parse produced. A dump is written from here.
    products: Dict[AnyStr, Dict] = {}
    reused: List[AnyStr] = []
    replayed: List[AnyStr] = []      # blocks whose shapes came from a db and were placed here
    parsed: List[AnyStr] = []        # blocks read from their DEF in this run - the ones a dump
    #                                  has the geometry for, since only a parse sees the shapes

    def reuse_geometry(name, db, frames, placements_here) -> None:
        """Place a db's stored shapes under this run's frames, then fold it like a parse.

        The shapes come back in the block's own coordinates and are rasterised here, against the
        live tech LEF and the live grid, which is why a section of them survives a changed macro
        LEF, a different grid size or a whole different design - and why the checks it needs are
        only the DEF it came from, `min_segment`, the measured layers and the tech LEF.
        """
        block_sink = _GridSink(extent, grid_size)
        stream = ShapeStream(tech, block_sink, frames=frames)
        stream.configure(db.header["db_unit"], {})
        scopes = {SCOPE_SIGNAL: SIGNAL, SCOPE_POWER: POWER}
        index = {layer.name: layer.index for layer in tech.layers}
        batches = 0
        for kind, layer_name, scope, packed in db.geometry():
            stream.add_batch(kind, index[layer_name], scopes[scope], packed)
            # One batch in memory at a time: a section is hundreds of megabytes, and this is the
            # bound a parse works under too.
            stream.flush()
            batches += 1
        counters, layers = _rescaled(db.header, placements_here)
        fold_block(name, block_sink, counters, _layer_stats_in_position(layers, tech),
                   _text_from_header(db.header["stats"]), placements_here)
        replayed.append(name)
        logger.info("metal: %s: %d shape(s) replayed from a db in %d batch(es), the DEF not read",
                    name, sum(db.header.get("geometry", {}).values()), batches)

    def fold_block(name, block_sink, counters, block_layers, block_text, placements_here) -> None:
        """Fold one block's measurements in, whether a parse or a db produced them."""
        # The wiring lands once per placement, so the counters that describe the *text* are
        # counted once per placement too, or the summary would disagree with the grids.
        # `emitted` is not among them: the stream counts that per placement already.
        for key, value in counters.items():
            totals[key] += value * (placements_here if key in PER_PLACEMENT_COUNTERS else 1)
        # Scaled here rather than in the workers: this is the level that knows how many times the
        # block is placed, and scaling twice would multiply the per-parse columns by K^2.
        merge_layer_stats(layer_stats, block_layers, placements_here)
        fold_stats(text_stats, block_text)
        text_stats["lines"] = text_stats.get("lines", 0) + block_text.get("lines", 0)
        sink.add_grids(block_sink.grids())
        products[name] = {"sink": block_sink, "counters": counters,
                          "layers": block_layers, "text": block_text}

    def reuse_block(name, db, placements_here) -> None:
        """Fold a block's stored measurements in, through the same fold a parse goes through."""
        fold_block(name, _sink_from_db(db, tech, extent, grid_size), db.header["totals"],
                   _layer_stats_in_position(db.header["layer_stats"], tech),
                   _text_from_header(db.header["stats"]), placements_here)
        reused.append(name)
        logger.info("metal: %s: %d shape(s) read from a db, the DEF not parsed",
                    name, db.header["totals"].get("emitted", 0))

    def write_dbs() -> List[AnyStr]:
        """One db per block this run *parsed*, written only from a build that finished.

        A block that came out of a db keeps the file it came from: it is already a db, its
        geometry is not in this process to rewrite, and writing the live grids over it would
        throw away shapes that the next design needs. A cancelled run writes nothing at all -
        its grids are a prefix of a measurement, and a db that loads fast and draws the wrong
        map is the one outcome worth refusing.
        """
        written = []
        for name in sorted(parsed):
            path = path_of_block[name]
            product = products[name]
            target = metal_db.db_path_for(path, dump_db)
            table = _remembered_components(blocks[name][0], cells)
            # Reported rather than capped: ~16 bytes a row, and a design that made it large ought
            # to say so rather than quietly lose the rows a later sub-block dump would need.
            logger.info("metal: %s: %d component row(s) remembered in its db (%d cell type(s))",
                        name, len(table), table["cell_name"].nunique())
            cell_names = sorted(set(table["cell_name"]))
            cells_code = {cell: index for index, cell in enumerate(cell_names)}
            orients_code = {orient: index for index, orient in
                            enumerate(metal_db.ORIENTATIONS)}
            components = np.array(
                [[cells_code[cell], orients_code[orient or "N"], x, y]
                 for cell, orient, x, y in zip(table["cell_name"], table["orient"],
                                               table["location_x"], table["location_y"])],
                dtype=np.float64).reshape(-1, 4)
            frames = [(frame.orient, frame.origin[0], frame.origin[1])
                      for frame in placements[name]]
            header = metal_db.header_for(
                block=name, top_name=root, rows=rows, cols=cols, extent=extent,
                grid_size=grid_size, params=db_params, def_note=metal_db.source_note(path),
                tech_key=tech_key, tech_count=len(tech_paths),
                lef_key=lef_key, lef_count=len(lef_paths),
                layers=measured_layers, boundary=blocks[name][1], frames=frames,
                component_cells=cell_names, totals=product["counters"],
                db_unit=product.get("db_unit"),
                layer_stats={"rows": _layer_rows_by_name(product["layers"], tech),
                             "filtered_by_layer": product["layers"]["filtered_by_layer"],
                             "via_points_by_layer": product["layers"]["via_points_by_layer"],
                             "via_unattributed": product["layers"]["via_unattributed"]},
                stats=product["text"])
            # The body is the block's own shapes, one part per worker: concatenating parts is all
            # the merge needs to be, because every accumulator downstream is a sum.
            prefix = _part_prefix(path, dump_db)
            parts = [f"{prefix}{index}" for index in range(jobs)]
            written.append(metal_db.write(
                target, header=header, grids=_db_grids_for(name, product["sink"], tech),
                components=components, parts=[part for part in parts if os.path.exists(part)]))
            _remove_parts(parts)
        # A block that came out of a db is copied through rather than re-derived: its db already
        # holds what this run would write - the shapes included, which are not in this process to
        # rewrite - and a dump directory quietly holding only *some* of the design's blocks is the
        # half-answer this whole feature exists to remove.
        for name in sorted(reused):
            source = db_files.get(name)
            path = path_of_block.get(name)
            target = None if path is None else metal_db.db_path_for(path, dump_db)
            if not source or not target or os.path.abspath(str(source)) == os.path.abspath(target):
                continue                  # nothing to copy, or already where it belongs
            directory = os.path.dirname(os.path.abspath(target))
            if directory:
                # A run whose every block was reused has written no part, so nothing has made the
                # directory yet - and a dump that fails here would fail after doing all its work.
                os.makedirs(directory, exist_ok=True)
            shutil.copyfile(str(source), target)
            written.append(target)
        return written

    def parse_block(name: AnyStr, frames: List) -> None:
        """Measure one block's wiring: read its DEF, or take it from a db."""
        db = pending.get(name)
        if db is not None:
            reason = metal_db.mismatch(db, params=db_params, tech_key=tech_key, lef_key=lef_key,
                                       layers=measured_layers,
                                       geometry=(rows, cols, extent),
                                       frames=[(frame.orient, frame.origin[0], frame.origin[1])
                                               for frame in frames])
            if reason is None:
                reuse_block(name, db, len(frames))
                return
            # The grids are bound to the frame and the grid they were rasterised on; the block's
            # own shapes are not. So a db that cannot serve the map here can still serve the
            # geometry here - which is what lets one dumped by a run that never knew this design
            # stand in for it. What is still checked is everything that decided *which shapes were
            # stored*: the DEF they came from, `min_segment`, the measured layer set and the tech
            # LEF whose widths and usability shaped them. The macro LEFs, the grid size and the die
            # are not, because they act on the live rasterisation - which is this run's.
            path = path_of_block.get(name)
            if db.has_geometry:
                stale = metal_db.mismatch(
                    db, params=db_params, layers=measured_layers, tech_key=tech_key,
                    param_keys=("min_segment",),
                    def_note=None if path is None else metal_db.source_note(path))
                if stale is None:
                    # Said out loud rather than left to the summary's `replayed`: the fast path
                    # was declined for a reason the user can act on, and a run that quietly
                    # re-rasterised a block would look like one that had simply been slow.
                    logger.info("metal: %s: its db's grids do not match this run (%s); replaying "
                                "its stored shapes", name, reason)
                    reuse_geometry(name, db, frames, len(frames))
                    return
                reason = f"{reason}; nor does its geometry ({stale})"
            if path is None:
                # Its db is the only copy of this block's wiring there is, and it describes a
                # different design than the one being drawn. Saying so beats drawing it wrong.
                warnings.append(f"block {name!r} comes from a db that does not match this run "
                                f"({reason}); its wiring is not counted")
                return
            warnings.append(f"block {name!r} was re-parsed: {reason}")
        path = path_of_block[name]
        progress(f"reading routing in {name}")
        placements_here = len(frames)
        block_sink = _GridSink(extent, grid_size)
        block_text = _new_text_stats()
        if jobs > 1:
            # Each worker reads the DEF itself and takes every `jobs`-th net statement; the
            # grids come back per layer and are summed here. See `parallel`.
            counters, _stats, note = parse_parallel(
                path, name, tech, frames, min_segment, extent, grid_size, block_sink, jobs,
                text_stats=block_text, cancel=cancel, pool=pool, work_dir=work_dir,
                geometry_prefix=_part_prefix(path, dump_db), def_parser=def_parser)
            workers = note.get("worker_seconds") or []
            if workers:
                slowest = max(range(len(workers)), key=workers.__getitem__)
                readers = note.get("worker_reader_seconds") or []
                parses = note.get("worker_parse_seconds") or []
                peaks = [value for value in (note.get("worker_peak_rss_mb") or [])
                         if value is not None]
                read_text = (f"{readers[slowest]:.2f}s"
                             if slowest < len(readers) else "n/a")
                parse_text = (f"{parses[slowest]:.2f}s"
                              if slowest < len(parses) else "n/a")
                peak_text = f"{max(peaks):.0f} MB" if peaks else "n/a"
                logger.info(
                    "metal: %s: parallel routing workers: slowest w%d %.2fs "
                    "(read %s, parse+stream %s), peak rss %s",
                    name, slowest, workers[slowest], read_text, parse_text, peak_text)
            # Folded before the stop is raised, and in that order: the counters and the grids
            # have to tell the same story, or the run reports having measured nothing on top of
            # the partial map it did measure.
            fold_block(name, block_sink, counters, note["layers"], block_text, placements_here)
            products[name]["db_unit"] = note.get("db_unit")
            parsed.append(name)
            if note.get("ndrs"):
                logger.info("%s: %d non-default rule(s)", name, note["ndrs"])
            if note.get("interrupted"):
                raise Cancelled(
                    f"interrupted; {note['stopped']} of {jobs} worker(s) stopped early")
            return
        # One part for one process: the pooled path above had each worker write its own, and the
        # parent's merge is the same concatenation either way.
        writer = _section_writer(path, dump_db, 0)
        stream = ShapeStream(tech, block_sink, frames=frames, min_segment=min_segment)
        if writer is not None:
            stream.on_batch = metal_db.batch_hook(tech, writer)
        # The components were read in pass 1; this pass wants the wiring, and re-building
        # three million DefComponents that nothing reads costs memory for nothing.
        failed = False
        try:
            routing = (parse_def(path, stream=stream, skip_components=True, cancel=cancel,
                                 def_parser=def_parser)
                       if def_parser != "python" else
                       parse_def(path, stream=stream, skip_components=True, cancel=cancel))
            stream.flush()
        except Cancelled:
            # Keep what was read: the geometry is already in this block's own sink, and with a
            # sink per block rather than one shared one, dropping it here would lose the
            # partially measured block the interrupt is supposed to preserve.
            stream.flush()
            sink.add_grids(block_sink.grids())
            raise
        except BaseException:
            failed = True
            raise
        finally:
            if writer is not None:
                writer.close()
                if failed:
                    _remove_parts([writer.path])
        stats = routing.stats
        for key in ("forms", "points", "lines", "rects", "statement_lines_max",
                    "statement_chars_max", "points_max"):
            block_text[key] = stats.get(key, 0)
        block_text["layers_used"] = set(stats.get("layers_used", ()))
        fold_block(name, block_sink,
                   {key: getattr(stream, attribute) for key, attribute in SHAPE_COUNTERS},
                   layer_stats_of(stream), block_text, placements_here)
        products[name]["db_unit"] = stream.db_unit
        parsed.append(name)
        if routing.ndrs:
            logger.info("%s: %d non-default rule(s)", name, len(routing.ndrs))

    placements: Dict[AnyStr, List] = {}
    progress("reading routing")
    # One pool for the whole build, not one per block: a hierarchy of several blocks would
    # otherwise pay for a set of interpreters each time.
    pool = None
    if jobs > 1:
        from concurrent.futures import ProcessPoolExecutor

        # `initializer` runs in each worker before any task: it takes ^C out of the workers'
        # hands, so the interrupt stays the parent's decision and the map survives it.
        pool = ProcessPoolExecutor(max_workers=jobs, initializer=ignore_interrupts)
    stopped_early = False
    try:
        # The walk stays per placement - `_macro_blockage` and `_boundary_polys` need one visit
        # per instance - and only the wiring pass defers, so that a block placed K times is
        # parsed once instead of K times.
        assembler.walk(root, on_block)
        for block_name, block_frames in placements.items():
            parse_block(block_name, block_frames)
    except Cancelled as stopped:
        stopped_early = True
        # Not a failure: the grids hold everything read up to the interrupt, and saying so is
        # what keeps a partial map from being mistaken for a complete one. It now lands where a
        # prefix of every block's wiring has been read, rather than a prefix of the blocks.
        warnings.append(f"stopped early on request ({stopped}); the map covers only the "
                        f"wiring that had been read")
        logger.warning("metal: %s", warnings[-1])
    finally:
        if pool is not None:
            pool.shutdown()
    if assembler.missing:
        missing = sorted(set(assembler.missing))
        # A component the LEF does not have may be a sub-block whose DEF - or whose db - is not
        # part of this run, which is exactly what the top of a hierarchy looks like on its own.
        # Naming it matters more than "no footprint": it is wiring this run cannot draw, and the
        # remedy is the DEF or the db the user already has somewhere.
        suspected = [name for name in missing if name in remembered_blocks]
        hint = (f"; {', '.join(suspected[:3])} of them could be a sub-block whose wiring this "
                f"run has no DEF or db for" if suspected else "")
        warnings.append(f"{len(missing)} cell type(s) are neither in the LEF nor a block, "
                        f"so they contribute no footprint: {', '.join(missing[:5])}"
                        + (" ..." if len(missing) > 5 else "") + hint)

    if not tech.usable:
        warnings.append("no routing layer in the tech LEF has a usable width")

    # Diagonals are a *class* of the emitted shapes, not another drop: the stream counts one
    # when it queues it and hands it to the sink at flush, so adding them here would double
    # them. They are reported separately because they rasterise through shapely.
    shapes = totals["emitted"] + sum(value for key, value in totals.items()
                                     if key not in ("emitted", "diagonals"))
    stages.mark("grids", f"{shapes:,} shape(s), {text_stats['points']:,} point(s)")

    # Metal where there is said to be no room. Either the DEF routes over a macro - which a
    # real design does not do on the layers that macro blocks - or the model is over-blocking.
    # Either way those cells' numbers mean nothing, and silently reporting them as congestion
    # would be the wrong answer.
    grids = sink.grids()
    stranded = _stranded_cells(capacity_base, blocked, grids)
    if stranded:
        warnings.append(
            f"{stranded} cell(s) carry signal wire on a layer a macro obstructs there, so "
            f"their utilisation is not a congestion reading")

    stage_seconds = stages.close()
    _describe(totals, warnings)

    # The run's evidence, one line per section: what was measured, how the time split, what the
    # input was like, and where the memory went. Its point is that the evidence can be carried
    # back without the design. The fields a synthetic benchmark has to be checked against -
    # statement sizes, points per form, the layer names - are the ones a DEF's own header does
    # not carry.
    resident, peak = resident_mb()
    # Dumped before the object that carries the warnings is built, so a run that could not dump
    # says so in the list the caller reads rather than only in the log.
    if dump_db is not None:
        if stopped_early:
            warnings.append("no db written: the build was stopped early, so its grids are a "
                            "prefix rather than a measurement")
            # Whatever geometry the interrupt left behind is a prefix too, and a part nobody
            # claims is worse than no part: clean them all up.
            for def_path in path_of_block.values():
                prefix = _part_prefix(def_path, dump_db)
                _remove_parts([f"{prefix}{index}" for index in range(jobs)])
        else:
            written = write_dbs()
            logger.info("metal: wrote %d db(s) to %s", len(written), dump_db)
    # Built before the summary is logged, and not only in the return: the summary's per-layer
    # lines report the same area and utilisation the map does, and the map is this object.
    built = MetalData(root, _boundary_polys(assembler, blocks, root), grid_size, extent, rows,
                      cols, tech.layers, capacity_base, blocked, macro_block_layers,
                      grids, warnings, blockage, totals, text_stats,
                      filtered_layers=tech.filtered_layers, layer_stats=layer_stats,
                      dbs=[os.path.basename(str(path)) for path in (db_paths or ())],
                      reused=reused, replayed=replayed)
    _log_layer_table(built)
    _check_layer_totals(built)
    if def_parser == "c":
        from .parsers.DEF import cparser as _cparser
        delta = parser_log.parser_stats_delta(parser_stats_before, _cparser.get_stats())
        parser_log.log_parser_outcome(logger, "metal", def_parser, delta,
                                      protocol=_cparser._PROTOCOL_VERSION)
    else:
        parser_log.log_parser_outcome(logger, "metal", def_parser)
    db_notes = [_file_note(path) for path in (db_paths or ())]
    _log_summary({
        "design": root,
        "version": __version__,
        "grid": [rows, cols],
        "grid_size_um": grid_size,
        "die_um": [round(extent[2] - extent[0], 3), round(extent[3] - extent[1], 3)],
        "params": {"min_segment": min_segment, "macro_block_layers": macro_block_layers,
                   "min_layer": min_layer, "max_layer": max_layer, "top": top},
        "inputs": {"defs": [_file_note(path) for path in def_paths],
                   "lefs": len(lef_paths),
                   "tech_lefs": [_file_note(path) for path in tech_paths],
                   # What a db spared this run: the files it was handed, and the blocks whose
                   # wiring came out of one instead of out of a DEF parse. `replayed` is the
                   # slower half - those blocks' shapes were rasterised here - and their size is
                   # what carrying shapes costs.
                   "dbs": [os.path.basename(note["path"]) for note in db_notes],
                   "db_mb": round(sum(note.get("mb", 0.0) for note in db_notes), 1),
                   "reused": list(reused), "replayed": list(replayed)},
        "stages_s": {name: round(seconds, 2) for name, seconds in stage_seconds.items()},
        "shapes": dict(totals, total=shapes),
        "input_text": dict(text_stats, layers_used=len(text_stats["layers_used"])),
        # The filtered names are subtracted: a layer the caller chose not to measure is not a
        # layer the LEF failed to declare, and saying so would be a false statement about
        # their own input.
        "layers_not_in_tech": sorted(set(text_stats["layers_used"]) -
                                     {layer.name for layer in tech.layers} -
                                     set(tech.filtered_layers)),
        "filtered_layers": sorted(tech.filtered_layers),
        "layers": [dict({"name": layer.name, "direction": layer.direction,
                         "width_um": layer.width, "pitch_um": layer.pitch,
                         "usable": layer.usable}, **_layer_summary_fields(layer_stats, layer,
                                                                         built))
                   for layer in tech.layers],
        "blockage": blockage,
        "gc_s": round(stages.gc.seconds, 2),
        "gc_counts": stages.gc.counts,
        "rss_mb": None if resident is None else round(resident),
        "peak_rss_mb": None if peak is None else round(peak),
        "warnings": warnings,
    })
    return built


def _file_note(path) -> Dict:
    """Path, bytes and mtime - enough to say which file a result came from."""
    try:
        info = os.stat(path)
        return {"path": str(path), "mb": round(info.st_size / 1e6, 1),
                "mtime": int(info.st_mtime)}
    except OSError:
        return {"path": str(path)}


def _indexed_cells(lef_paths):
    """The cell library keyed by cell name, and the macros' own OBS geometry.

    ``load_cell_info`` leaves a RangeIndex and keeps the name in a column, so it has to be
    re-keyed before it can be looked up by name. That re-keying lives in
    ``physical._load_blocks_and_cells`` rather than in the loader, which is easy to miss and
    fails silently: every lookup returns None, so macros simply vanish from the capacity.

    If no LEF is given the answer is ``(None, {})``, not an empty table: every instance would
    otherwise look like a cell the library does not know, and the build would warn about all of
    them.
    """
    if not lef_paths:
        return None, {}
    from .parsers.convert import cell_info_from_lef

    info, obstructions = cell_info_from_lef(lef_paths, with_obstructions=True)
    from .loader import load_cell_info
    return load_cell_info(info).set_index("cell_name"), obstructions


# The macros' own OBS geometry comes out of `_indexed_cells`, from the one `LefParser` walk that
# also builds the cell table: `cell_info_from_lef(with_obstructions=True)` carries it, where the
# blockage stage used to re-parse the whole library to get at it. The `LefParser` already reads
# obstructions while it walks, so nothing extra is parsed - and a library that fails to parse now
# fails at the cell-index stage rather than after it, which is the same failure one step earlier.


def _obs_blockage(rects, size, warnings, name) -> list:
    """The part of one layer's obstruction geometry worth calling a blockage.

    A macro's ``OBS`` often carries small shapes - pin-access bites, tie-off holes - beside
    the region that really is blocked. What matters is whether the obstructions *together*
    cover a meaningful part of the macro: a scatter of bites across a tenth of one percent of
    a 40 x 20 um SRAM is not a keep-out, while a tessellated block area, which can arrive as
    dozens of rectangles each smaller than the threshold, absolutely is. So the judgement is
    on the union, and the geometry rasterised is the rectangles it was built from.

    The union is closed by a small epsilon first. A blockage written as a field of tiles with
    sub-epsilon gaps between them is one region; at 0.1 um the gap is below the track pitch of
    every layer of every PDK this has seen, so it is a tessellation artifact rather than a
    routable channel.
    """
    footprint = float(size[0]) * float(size[1])
    if footprint <= 0 or not rects:
        return []
    from shapely.geometry import box
    from shapely.ops import unary_union

    outer = box(0.0, 0.0, float(size[0]), float(size[1]))
    shapes = [box(*rect) for rect in rects]
    try:
        merged = unary_union(shapes)
    except Exception:                                   # pragma: no cover - defensive
        try:
            merged = unary_union([shape.buffer(0) for shape in shapes])
        except Exception:
            # Rather than drop a real blockage because shapely would not read it, keep all of
            # it: over-blocking is the safe direction for a congestion reading.
            warnings.append(f"{name}: could not merge its obstruction geometry; every "
                            f"rectangle is counted")
            return list(rects)
    merged = merged.buffer(OBS_CLOSE_UM, join_style=2).buffer(-OBS_CLOSE_UM, join_style=2)
    merged = merged.intersection(outer)                 # a macro cannot block more than itself
    if merged.is_empty or merged.area < OBS_MIN_FOOTPRINT_FRACTION * footprint:
        return []
    return list(rects)


def _macro_blockage(assembler, blocks, cells, obstructions, tech, extent, grid_size, root,
                    macro_block_layers, fallback, warnings) -> Dict[int, np.ndarray]:
    """Blocked area per cell, per layer, in global coordinates.

    Two sources, deliberately distinguishable. A macro that declares ``OBS`` blocks what its
    obstructions cover, on the layers they name - which may be any set of layers, contiguous
    or not. A macro that declares none cannot be judged from data at all, so it falls back to
    ``macro_block_layers`` whole-die-footprint layers from the bottom, and says so. Those
    layers arrive resolved in ``fallback`` rather than being sliced here, because the count is
    a position in the tech LEF's whole stack rather than in the part being measured.

    The instance's own orientation is composed with its block's frame, and its placement
    point is the lower-left of the oriented bbox - the same rule block frames use - so the
    blockage lands where the cell's geometry actually is. That is the same transform the
    *wiring* goes through (`Frame.compose`, both of them), which is what matters here: an
    obstruction that does not sit exactly where the wires the DEF placed around it are is
    worse than no model at all.
    """
    if cells is None:
        return {}, {}
    macros = cells[(cells["size_x"] > 0) & (cells["size_y"] > 0)]
    macros = macros[macros["is_macro"]]
    if macros.empty:
        return {}, {}

    index_of = {layer.name: int(layer.index) for layer in tech.layers}
    usable = {layer.name for layer in tech.usable}
    unknown = {}
    ignored = {}
    no_obs = 0
    nothing_left = []

    # What each macro blocks, decided once per cell type rather than per placement.
    plan: Dict[AnyStr, Dict[int, list]] = {}
    for name in macros.index:
        declared = obstructions.get(name)
        if not declared:
            no_obs += 1
            continue
        size = (float(macros.at[name, "size_x"]), float(macros.at[name, "size_y"]))
        layers = {}
        for layer_name, rects in declared.items():
            if layer_name in tech.filtered_layers:
                # Outside the range being measured, so not a layer the LEF is missing.
                continue
            index = index_of.get(layer_name)
            if index is None or layer_name not in usable:
                unknown[layer_name] = unknown.get(layer_name, 0) + 1
                continue
            kept = _obs_blockage(rects, size, warnings, name)
            if kept:
                layers[index] = kept
            else:
                ignored[layer_name] = ignored.get(layer_name, 0) + 1
        # Recorded even when empty: a macro that declared obstructions and had them judged
        # negligible blocks nothing, which is a different answer from a macro that declared
        # none and has to be guessed at. Absent from `plan` must mean "no OBS at all".
        plan[name] = layers
        if not layers:
            nothing_left.append(name)

    # How the blockage was decided, for whoever has to judge the numbers. `logger.info`
    # rather than a user-facing warning: a macro with no OBS is not suspect *data*, it is the
    # case `--macro-block-layers` exists for, and the map is as good as that flag allows.
    summary = {"obs_cells": len(plan), "obs_layers": sorted({index for layers in plan.values()
                                                             for index in layers}),
               "fallback_cells": no_obs, "fallback_layers": macro_block_layers,
               "fallback_layer_names": [layer.name for layer in fallback],
               "ignored_cells": sorted(nothing_left), "ignored_layers": dict(ignored),
               "unknown_layers": dict(unknown)}
    if ignored:
        logger.info("metal: obstruction geometry on %d layer(s) was too small a part of its "
                    "macro to count as blockage: %s", len(ignored),
                    ", ".join(sorted(ignored)))
    # The fallback counts from the bottom of the stack the LEF declares, so a requested range
    # can leave it naming fewer layers than its depth - or none. Named, because a capacity
    # missing for a different reason than the flag's own text reads is worth knowing about.
    outside = ""
    if no_obs and len(fallback) != macro_block_layers:
        outside = (f" ({', '.join(layer.name for layer in fallback) or 'none'} inside the "
                   f"measured range)")
    logger.info("metal: blockage from %d macro(s) declaring OBS over %d layer(s); %d fall "
                "back to the bottom %d layer(s)%s; %d declare nothing significant",
                summary["obs_cells"], len(summary["obs_layers"]), no_obs, macro_block_layers,
                outside, len(nothing_left))
    if unknown:
        logger.info("metal: %d obstruction layer(s) are not in the tech LEF and are not "
                    "counted: %s", len(unknown), ", ".join(sorted(unknown)))

    bins: Dict[int, Bins] = {}
    if no_obs and fallback:
        for layer in fallback:
            bins[layer.index] = Bins(extent, grid_size)

    def bin_for(layer_index):
        if layer_index not in bins:
            bins[layer_index] = Bins(extent, grid_size)
        return bins[layer_index]

    def on_block(name, frame: Frame) -> None:
        import pandas as pd

        instances = assembler.instances(name)
        if instances is None or instances.empty:
            return
        rows = instances[instances["cell_name"].isin(macros.index)]
        if rows.empty:
            return
        x = rows["location_x"].to_numpy(dtype=np.float64)
        y = rows["location_y"].to_numpy(dtype=np.float64)
        kinds = rows["cell_name"].to_numpy()
        orientations = rows["orient"].fillna("N").astype(str).to_numpy()
        for cell_name in pd.unique(kinds):
            picked_cell = kinds == cell_name
            size = (float(macros.at[cell_name, "size_x"]),
                    float(macros.at[cell_name, "size_y"]))
            by_layer = plan.get(cell_name)
            for orientation in pd.unique(orientations[picked_cell]):
                picked = picked_cell & (orientations == orientation)
                # A macro-local point goes through the cell's orientation, then its placement,
                # then the block's frame:
                #     p_global = M_block (M_orient p + t_macro) + t_block
                # DEF puts the lower-left of the oriented bbox at the placement, so
                #     t_macro = loc - min(M_orient bbox) = loc + off.
                # The matrix mapping obstruction geometry is M_block M_orient, and the
                # translation is M_block (loc + off) + t_block. Subtle, and only visible on a
                # rotated cell: applying the *composed* matrix to the location as well would
                # put the obstruction where a second rotation of the placement says.
                (a, b), (c, d) = frame.compose(str(orientation), (0.0, 0.0)).matrix
                off_x, off_y = placement_origin(str(orientation), (0.0, 0.0),
                                                ((0.0, 0.0), size))
                tx, ty = frame.apply_points(x[picked] + off_x, y[picked] + off_y)
                if by_layer is None:
                    # Nothing declared, so nothing to trust: the cell's whole footprint, on
                    # the bottom `macro_block_layers` layers of the stack the LEF declares.
                    # Empty when the flag is off, or when the requested range sits above
                    # them, and then the cell blocks nothing at all.
                    for layer in fallback:
                        _emit(bin_for(layer.index), a, b, c, d, tx, ty,
                              0.0, 0.0, size[0], size[1])
                    continue
                for layer_index, rects in by_layer.items():
                    target = bin_for(layer_index)
                    for rect in rects:
                        _emit(target, a, b, c, d, tx, ty, *rect)

    assembler.walk(root, on_block)
    return ({index: blocked.grid(dtype="float32") for index, blocked in bins.items()},
            summary)


def _emit(bins, a, b, c, d, tx, ty, rx0, ry0, rx1, ry1) -> None:
    """Rasterise one macro-local rectangle across a whole group of placed instances.

    The four corners are the composed transform's four expressions, kept inline rather than
    going through ``Frame.apply_rect`` so that a *group* can be emitted in one call: an
    obstruction is a rectangle offset inside the macro, which the old extents-swap shortcut
    could not express at all, and doing it per instance would be one call per placement per
    rectangle per layer.
    """
    ax, ay = a * rx0 + b * ry0 + tx, c * rx0 + d * ry0 + ty
    bx, by = a * rx1 + b * ry1 + tx, c * rx1 + d * ry1 + ty
    bins.add_rects(np.minimum(ax, bx), np.minimum(ay, by),
                   np.maximum(ax, bx), np.maximum(ay, by))


def _stranded_cells(capacity_base, blocked, grids) -> int:
    """Cells where a layer a macro obstructs carries signal wire anyway.

    Wire drawn where the model says there is no room is real metal, so counting it is the
    honest thing and hiding it would defeat the purpose - but the ratio in those cells is not
    a congestion reading, so it is worth saying so. There is no `macro_block_layers` test
    here: obstruction-derived blocking is independent of that flag, which only governs the
    fallback for macros that declare nothing.

    Only *signal* metal counts. Power rails run straight through a macro - the macro's own
    power connects to them - so a followpin on M1 crossing an SRAM is ordinary, not stranded.
    """
    stranded = np.zeros(capacity_base.shape, dtype=bool)
    for (layer_index, scope), grid in grids.items():
        if scope != SCOPE_SIGNAL:
            continue
        area = blocked.get(int(layer_index))
        if area is None:
            continue
        no_room = np.clip(capacity_base - area, 0.0, None) <= 0
        if no_room.any():
            stranded |= (grid > 0) & no_room
    return int(stranded.sum())


def _boundary_polys(assembler, blocks, root):
    """Every block's outline, in **global** coordinates.

    A sub-block's boundary is written in its own frame, exactly as its wiring is, so it has
    to go through the same placement. Returning it raw - which this did - draws the outline
    at the origin instead of where the block sits, and a block placed many times shows one
    rectangle in the wrong corner. ``physical.py`` maps them the same way.
    """
    polygons = []

    def on_block(name, frame: Frame) -> None:
        # The walk visits every instance, including leaf cells that are not blocks and have
        # no DEF of their own - `_macro_area` gets away with indexing `instances` because it
        # has a LEF to look in, but `blocks` would raise here.
        entry = blocks.get(name)
        if entry is None or not entry[1]:
            return
        # Vertex by vertex, so a rectilinear outline stays rectilinear rather than collapsing
        # to its bounding box. The top block's frame is the identity, so this is a no-op for
        # the die itself.
        polygons.append((name, [(float(x), float(y)) for x, y in
                                (frame.apply_point(*point) for point in entry[1])]))

    assembler.walk(root, on_block)
    return polygons


def _describe(totals, warnings):
    """Turn the conversion counters into the one-line notes a user should see."""
    # Reported first, because it is the number the rest are relative to: without it a log
    # saying "147 M shapes dropped" leaves everything else in the run unaccounted for.
    if totals["emitted"]:
        logger.info("metal: %d shape(s) measured and handed to the rasteriser",
                    totals["emitted"])
    if totals["vias"]:
        logger.info("metal: %d via point(s) omitted (no wire area)", totals["vias"])
    if totals["jogs"]:
        logger.info("metal: %d non-preferred jog(s) shorter than a track pitch dropped",
                    totals["jogs"])
    if totals["virtual"]:
        # The class a real run's unexplained "45-degree shapes" turned out to belong to. A
        # `VIRTUAL` connection is non-physical metal-free graph, so it is measured as nothing -
        # and a design rule that forbids 45-degree routing says nothing about it.
        logger.info("metal: %d VIRTUAL connection(s) kept as connections (not metal, no area)",
                    totals["virtual"])
    if totals["diagonals"]:
        # Reported because they are the one shape class that does not rasterise as a
        # rectangle: each one goes through a shapely buffer and a per-bin intersection, which
        # is far slower per shape. Not "45 degrees" - any non-axis-aligned segment counts, and
        # a run whose number here is large should look at what wrote them: a design whose
        # 45-degree geometry is all on a layer it is not measuring reads zero, and so does one
        # whose diagonals were really `VIRTUAL` connections until the parser learned to tell
        # them apart.
        logger.info("metal: %d of the measured shape(s) are non-axis-aligned segments, which "
                    "rasterise through shapely rather than as rectangles",
                    totals["diagonals"])
    if totals["filtered"]:
        # `info`, not a warning: an out-of-range layer is a choice the caller made, while an
        # unknown one is data that surprised us. A trimmed build with a warning here would
        # also make `assert not data.warnings` meaningless for every caller that uses it.
        logger.info("metal: %d shape(s) on layers outside the requested range were skipped",
                    totals["filtered"])
    if totals["unknown"]:
        warnings.append(f"{totals['unknown']} shape(s) on layers the tech LEF does not "
                        f"define were skipped")
    if totals["unusable"]:
        warnings.append(f"{totals['unusable']} shape(s) on routing layers with no width "
                        f"rule were skipped")
    if totals["degenerate"]:
        warnings.append(f"{totals['degenerate']} shape(s) had no extent and were skipped")
