"""Physical mode: build the 2-D heat-map grids and the Layout map's cell silhouette.

Placement + orientation follow DEF semantics: each instance's ``location_x/y`` is
the lower-left corner of its (possibly rotated) bounding box, and ``orient`` is one
of N/S/W/E/FN/FS/FW/FE. Nested sub-block instances are composed through their
placement frame using :mod:`vlsi_viewer.coordinateProcess`.
"""
import contextlib
import json
import logging
import threading
import time
from collections import OrderedDict

import numpy as np

from . import config, instance_groups as ig, raster_contour, schema
from .assembly import (HierarchyAssembler, _ORIENT_MATRIX, boundary_bounds,
                       placement_origin)
from .coordinateProcess import CoordinateProcess, Orient
from .instances import ORIENT_CODE, ORIENT_UNKNOWN, compose_orientation
from .layout_map import build_class_masks

logger = logging.getLogger(__name__)


class _ContourEntry:
    """Lazily computed products for one ``(path, gap)`` pair."""

    __slots__ = ("rects", "loops", "area")

    def __init__(self):
        self.rects = None
        self.loops = None
        self.area = None


class PhysicalData:
    """Precomputed grids + geometry for one physical layout view.

    Leaf geometry is stored as compact numpy arrays sorted by hierarchy path, so
    a 10M-instance design stays in tens of MB instead of a list of Python tuples.
    Per-hierarchy access is a slice into the arrays (``_slice_for``), computed
    lazily; nothing is duplicated per ancestor path.
    """

    def __init__(self, top_name, boundary_polys, grid_size,
                 extent, rows, cols, density, leakage, dynamic, bi_dynamic, ulvt,
                 geom, is_ulvt, is_macro, is_phys_only, leak, dyn, leaf_paths,
                 contour_gap, contour_backend="pixel", contour_pixel=None,
                 contour_max_side=None, contour_grid=None):
        self.top_name = top_name
        self.boundary_polys = boundary_polys   # list of (name, [(x, y), ...]) in global coords
        self.grid_size = grid_size
        self.extent = extent                   # (x0, y0, x1, y1) grid bounds
        self.rows = rows
        self.cols = cols
        self.density = density                 # (rows, cols)
        self.leakage = leakage                 # (rows, cols)
        self.dynamic = dynamic                 # (rows, cols)
        self.bi_dynamic = bi_dynamic           # (rows, cols) BUF/INV share of dynamic
        self.ulvt = ulvt                       # (rows, cols) ULVT-cell density
        self._geom = geom                      # (N, 4) float32 [x0,y0,x1,y1], sorted by path
        self._is_ulvt = is_ulvt                # (N,) bool
        self._is_macro = is_macro              # (N,) bool
        # (N,) bool. These boxes exist only for the density grid, so every other
        # surface (contour, Density%, power maps) masks them out.
        self._is_phys_only = is_phys_only
        self._leak = leak                      # (N,) float64 (exact for matching)
        self._dyn = dyn                        # (N,) float64 (exact for matching)
        self._leaf_paths = leaf_paths          # (N,) object array, sorted lexicographically
        self.contour_gap = contour_gap
        self.contour_backend = contour_backend  # "pixel" | "exact" | "none"
        self.contour_max_side = contour_max_side
        if contour_backend == "pixel" and contour_grid is None:
            contour_grid = raster_contour.raster_grid(
                extent, contour_gap, grid_size, pixel=contour_pixel,
                max_side=contour_max_side)
        self._contour_grid = contour_grid       # (pixel, width, height, padded_extent)
        self.contour_pixel = contour_grid[0] if contour_grid is not None else None
        self._raster_slots = threading.BoundedSemaphore(config.DEFAULT_CONTOUR_RASTER_SLOTS)
        self._contour_cache = {}               # (path, gap) -> _ContourEntry
        self._contour_lock = threading.Lock()
        self._product_locks = {}               # (path, gap, product) -> Lock
        self._slice_cache = {}                 # path -> slice
        self._slice_cache_limit = 4096
        # Heavy products (merged rects, loop points) are bounded; areas are tiny
        # and stay cached even when their entry's heavy payload is evicted.
        self._heavy_order = OrderedDict()      # (path, gap) -> None, LRU
        self._heavy_rects = 0
        self._heavy_points = 0
        self._max_cached_rects = 500_000
        self._max_cached_points = 100_000
        # Same float32 expression density_for used to recompute per path.
        self._box_area = ((self._geom[:, 2] - self._geom[:, 0])
                          * (self._geom[:, 3] - self._geom[:, 1])).astype(np.float32)
        # Pin density is the one grid that is not built from the box arrays: it needs every
        # placement's frame and its cell's pin geometry, so ``build_physical`` computes it
        # alongside the others, before the window exists - and hands it over here. ``None`` for
        # a source with no pins at all (the json path), which is what keeps the map out of the
        # selector there.
        self._pins = None
        # Standard-cell silhouette for the Layout map, built by ``build_physical``
        # (like ``_pins``). Row 0 is physical y0; ``_layout_pixel`` is microns/px.
        self._layout_mask = None
        self._layout_pixel = None
        self._layout_class_masks = None
        self._orients = None                   # (N,) uint8, ORIENT_UNKNOWN if absent
        self._box_index = None                 # lazily built BoxIndex
        # Per-box cell code + a small per-cell attribute table, filled by
        # ``build_physical`` after construction (like ``_pins``). The region tree
        # needs them to reproduce the hierarchy metrics from the box slices.
        self._cell_codes = None
        self._cell_attrs = None
        # Instance-group matching over boxes (highlight): built lazily.
        self._group_view = None
        self._group_mask_cache = {}

    @property
    def has_pins(self) -> bool:
        """Whether this layout carries a pin-density grid."""
        return self._pins is not None

    @property
    def contour_enabled(self) -> bool:
        """False for the ``none`` backend: no density or contour computation."""
        return self.contour_backend != "none"

    @property
    def boxes(self):
        """Legacy accessor: reconstruct per-box tuples (for tests/consumers)."""
        n = len(self._geom)
        return [(float(self._geom[i, 0]), float(self._geom[i, 1]),
                 float(self._geom[i, 2]), float(self._geom[i, 3]),
                 float(self._leak[i]), float(self._dyn[i]),
                 bool(self._is_ulvt[i]), str(self._leaf_paths[i]),
                 bool(self._is_macro[i])) for i in range(n)]

    def heat(self, kind: str) -> np.ndarray:
        if kind == "pins" and self.has_pins:
            return self._pins
        return {"density": self.density, "leakage": self.leakage,
                "dynamic": self.dynamic, "bi_dynamic": self.bi_dynamic,
                "ulvt": self.ulvt}[kind]

    def _slice_for(self, path: str):
        """Slice of the sorted arrays covering ``path`` and its descendants."""
        cached = self._slice_cache.get(path)
        if cached is not None:
            return cached
        # Descendants start after the separator so siblings such as TOP/cpu-0 or
        # TOP/cpu.1 (characters sorting before '/') are excluded. An exact leaf path is
        # included explicitly if present.
        paths = self._leaf_paths
        left = int(np.searchsorted(paths, path, side="left"))
        if not (left < len(paths) and paths[left] == path):
            left = int(np.searchsorted(paths, path + "/", side="left"))
        right = int(np.searchsorted(paths, path + "/￿", side="left"))
        cached = slice(left, right)
        if len(self._slice_cache) < self._slice_cache_limit:
            self._slice_cache[path] = cached
        return cached

    def _boxes_for_slice(self, sl):
        """Filtered view/copy of one slice; physical-only boxes are dropped."""
        mask = self._is_phys_only[sl]
        boxes = self._geom[sl]
        return boxes[~mask] if mask.any() else boxes

    def boxes_for(self, path: str):
        """(k, 4) float32 box array for ``path`` and its descendants.

        Physical-only boxes are dropped here: they exist for the density grid alone, so
        they must not reach the contour or the Density% metric.
        """
        return np.array(self._boxes_for_slice(self._slice_for(path)), copy=True)

    def _group_instance_view(self):
        """Box-level InstanceView used by the shared instance-group matcher."""
        if self._group_view is None:
            if self._cell_codes is None or self._cell_attrs is None:
                raise RuntimeError(
                    "PhysicalData has no cell metadata; rebuild with build_physical")
            from .instance_groups import InstanceView
            self._group_view = InstanceView(
                self._leaf_paths, self._cell_codes, self._cell_attrs,
                self._dyn.astype(np.float64), self._leak.astype(np.float64),
                ~self._is_phys_only)
        return self._group_view

    def group_mask(self, group):
        """Boolean mask over boxes: members of ``group`` that are logic instances.

        Cached by the group's match predicate, so editing a group (or using a
        different group with the same match) never reuses a stale population.
        """
        key = json.dumps(list(group.match), sort_keys=True, separators=(",", ":"))
        cached = self._group_mask_cache.get(key)
        if cached is None:
            from .instance_groups import match_mask
            cached = match_mask(group, self._group_instance_view())
            self._group_mask_cache[key] = cached
        return cached

    @contextlib.contextmanager
    def _product_lock(self, key):
        """Per-product lock; only same-key work serializes, and it is released when done."""
        with self._contour_lock:
            entry = self._product_locks.get(key)
            if entry is None:
                entry = [threading.Lock(), 0]
                self._product_locks[key] = entry
            entry[1] += 1
        entry[0].acquire()
        try:
            yield
        finally:
            entry[0].release()
            with self._contour_lock:
                entry[1] -= 1
                if entry[1] == 0:
                    self._product_locks.pop(key, None)

    def _account_heavy(self, key, rects_delta=0, points_delta=0):
        """Track cached rectangles/points and evict the least-recently-used entry."""
        with self._contour_lock:
            self._heavy_order[key] = None
            self._heavy_order.move_to_end(key)
            self._heavy_rects += rects_delta
            self._heavy_points += points_delta
            while ((self._heavy_rects > self._max_cached_rects
                    or self._heavy_points > self._max_cached_points)
                   and len(self._heavy_order) > 1):
                old_key, _ = self._heavy_order.popitem(last=False)
                old = self._contour_cache.get(old_key)
                if old is None:
                    continue
                if old.rects is not None:
                    self._heavy_rects -= len(old.rects)
                    old.rects = None
                if old.loops is not None:
                    self._heavy_points -= sum(len(loop) for loop in old.loops)
                    old.loops = None

    def clear_contour_cache(self):
        """Drop all cached contours/areas and the heavy-payload accounting."""
        with self._contour_lock:
            self._contour_cache.clear()
            self._heavy_order.clear()
            self._heavy_rects = 0
            self._heavy_points = 0

    # -- pixel backend -----------------------------------------------------
    def _check_pixel_gap(self, gap):
        if gap != self.contour_gap:
            raise ValueError(
                f"pixel contour/density is fixed at gap {self.contour_gap}, got {gap}")

    def _pixel_mask(self, path: str, sl=None):
        """Rasterized gap-padded union for one path, on the density lattice."""
        if sl is None:
            sl = self._slice_for(path)
        pixel, width, height, padded_extent = self._contour_grid
        phys = self._is_phys_only[sl]
        include = None if not phys.any() else ~phys
        with self._raster_slots:
            return raster_contour.raster_union_mask(
                self._geom[sl], include, self.contour_gap, pixel,
                padded_extent, width, height)

    def _ensure_pixel_area(self, path: str, gap: float, sl=None) -> float:
        self._check_pixel_gap(gap)
        key = (path, gap)
        with self._product_lock((key, "pixel")):
            with self._contour_lock:
                entry = self._contour_cache.get(key)
                if entry is not None and entry.area is not None:
                    return entry.area
            mask, _row0, _col0 = self._pixel_mask(path, sl)
            pixel = self._contour_grid[0]
            area = 0.0 if mask is None else float(mask.sum()) * pixel * pixel
            with self._contour_lock:
                entry = self._contour_cache.setdefault(key, _ContourEntry())
                entry.area = area
            return area

    def _ensure_pixel_loops(self, path: str, gap: float):
        self._check_pixel_gap(gap)
        key = (path, gap)
        with self._product_lock((key, "pixel")):
            with self._contour_lock:
                entry = self._contour_cache.get(key)
                if entry is not None and entry.loops is not None:
                    if key in self._heavy_order:
                        self._heavy_order.move_to_end(key)
                    return entry.loops
            mask, row0, col0 = self._pixel_mask(path)
            pixel, _w, _h, padded_extent = self._contour_grid
            if mask is None:
                loops, area = [], 0.0
            else:
                area = float(mask.sum()) * pixel * pixel
                loops = raster_contour.mask_loops(
                    mask, padded_extent[0] + col0 * pixel,
                    padded_extent[1] + row0 * pixel, pixel)
            with self._contour_lock:
                entry = self._contour_cache.setdefault(key, _ContourEntry())
                entry.loops = loops
                if entry.area is None:
                    entry.area = area
            self._account_heavy(key, points_delta=sum(len(loop) for loop in loops))
            return loops

    def _ensure_rects(self, path: str, gap: float, sl=None):
        """Merged rectangles for one path, computed once across threads."""
        key = (path, gap)
        with self._product_lock((key, "rects")):
            with self._contour_lock:
                entry = self._contour_cache.get(key)
                if entry is not None and entry.rects is not None:
                    if key in self._heavy_order:
                        self._heavy_order.move_to_end(key)
                    return entry.rects
            if sl is None:
                sl = self._slice_for(path)
            boxes = self._boxes_for_slice(sl)
            t0 = time.perf_counter()
            from . import contour       # shapely is only needed by the exact backend
            rects = contour.merge_rects(boxes, gap)
            with self._contour_lock:
                entry = self._contour_cache.setdefault(key, _ContourEntry())
                entry.rects = rects
            self._account_heavy(key, rects_delta=len(rects))
            logger.info("contour: %s (gap %g, %d boxes) -> %d merged rect(s) (%.1fs)",
                        path, gap, len(boxes), len(rects), time.perf_counter() - t0)
            return rects

    def _ensure_area(self, path: str, gap: float, sl=None) -> float:
        if self.contour_backend == "none":
            return float("nan")
        if self.contour_backend == "pixel":
            return self._ensure_pixel_area(path, gap, sl)
        key = (path, gap)
        with self._product_lock((key, "area")):
            with self._contour_lock:
                entry = self._contour_cache.get(key)
                if entry is not None and entry.area is not None:
                    return entry.area
            rects = self._ensure_rects(path, gap, sl)
            t0 = time.perf_counter()
            from . import contour       # shapely is only needed by the exact backend
            area = contour.rect_union_area(rects)
            with self._contour_lock:
                entry = self._contour_cache.setdefault(key, _ContourEntry())
                entry.area = area
            logger.info("contour area: %s (gap %g, %d rect(s)) -> %.0f (%.1fs)",
                        path, gap, len(rects), area, time.perf_counter() - t0)
            return area

    def _ensure_loops(self, path: str, gap: float):
        if self.contour_backend == "none":
            return []
        if self.contour_backend == "pixel":
            return self._ensure_pixel_loops(path, gap)
        key = (path, gap)
        with self._product_lock((key, "loops")):
            with self._contour_lock:
                entry = self._contour_cache.get(key)
                if entry is not None and entry.loops is not None:
                    if key in self._heavy_order:
                        self._heavy_order.move_to_end(key)
                    return entry.loops
            rects = self._ensure_rects(path, gap)
            t0 = time.perf_counter()
            from . import contour       # shapely is only needed by the exact backend
            loops = contour.loops_from_rects(rects)
            with self._contour_lock:
                entry = self._contour_cache.setdefault(key, _ContourEntry())
                entry.loops = loops
            self._account_heavy(key, points_delta=sum(len(loop) for loop in loops))
            logger.info("contour: %s (gap %g) -> %d loop(s) (%.1fs)",
                        path, gap, len(loops), time.perf_counter() - t0)
            return loops

    def _contour(self, path: str, gap: float):
        """Cached contour loops for a path at a gap (thread-safe)."""
        return self._ensure_loops(path, gap)

    def _contour_area(self, path: str, gap: float) -> float:
        """Cached contour area for a path at a gap (thread-safe)."""
        return self._ensure_area(path, gap)

    def contour_for(self, path: str):
        """Closed contour loops for a hierarchy path (cached); [] when disabled."""
        if not self.contour_enabled:
            return []
        return self._contour(path, self.contour_gap)

    def density_for(self, path: str) -> float:
        """Hierarchy density = non_macro_area / (contour_area - macro_area).

        ``contour_area`` is the gap-padded spacing scope (``self.contour_gap``),
        so a hierarchy's internal spacing lowers its density. Returns NaN when
        undefined (no non-macro area or denominator <= 0).

        Physical-only boxes are ignored entirely, so filler area neither raises the
        numerator nor distorts the macro term. With the ``none`` backend it returns
        NaN without touching any geometry.
        """
        if not self.contour_enabled:
            return float("nan")
        sl = self._slice_for(path)
        area = self._ensure_area(path, self.contour_gap, sl)
        phys = self._is_phys_only[sl]
        box_area = self._box_area[sl]
        mac = float(box_area[self._is_macro[sl] & ~phys].sum())
        non = float(box_area[~self._is_macro[sl] & ~phys].sum())
        den = area - mac
        if not (den > 0 and non > 0):
            return float("nan")
        return min(1.0, non / den)


def _oriented_extent(orient: str, w: float, h: float):
    """Axis-aligned (width, height) of a cell given its orientation."""
    r = Orient.orient_map[orient]["R"]
    return (w, h) if (r // 90) % 2 == 0 else (h, w)


_PIN_ORIENTS = tuple(_ORIENT_MATRIX)   # the eight DEF orientations, in table order


def _pin_offsets(sizes_x, sizes_y):
    """``(8, C)`` offsets that move a macro-local pin point onto the placed bounding box.

    The columns are cell codes, so ``_pin_table``'s and this table are read with the same
    index.

    DEF puts the *lower-left corner of the placement bounding rectangle* at the instance's
    location, after any rotation or flip (LEF/DEF reference, COMPONENTS). A pin's coordinates
    are in the macro's own frame, whose lower-left is the origin, so a point has to be rotated
    and then shifted by the lower-left of its own oriented bounding box: the offset here is
    that corner, negated. It is zero for N/FW and non-zero for the rest - for W it is the
    macro's height - which is why a rotated cell's pins would otherwise land one macro extent
    away from the box the view draws for it.
    """
    n = len(sizes_x)
    offx = np.zeros((len(_PIN_ORIENTS), n), dtype=np.float64)
    offy = np.zeros((len(_PIN_ORIENTS), n), dtype=np.float64)
    for i, orient in enumerate(_PIN_ORIENTS):
        (a, b), (c, d) = _ORIENT_MATRIX[orient]
        xs = (np.zeros(n), a * sizes_x, b * sizes_y, a * sizes_x + b * sizes_y)
        ys = (np.zeros(n), c * sizes_x, d * sizes_y, c * sizes_x + d * sizes_y)
        offx[i] = -np.minimum.reduce(xs)
        offy[i] = -np.minimum.reduce(ys)
    return offx, offy


def _cell_attr_arrays(cells):
    """Cell attributes indexed by the same code as ``PhysicalData._cell_codes``.

    Carries every matchable group attribute (plus the legacy compact keys used by
    earlier region code) as small arrays, so a selected box can be evaluated by
    the shared instance-group matcher without retaining a leaf table.
    """
    reg_bits = np.where(cells["is_register_cell"].to_numpy(dtype=bool),
                        cells["register_bit_count"].to_numpy(dtype=np.float64), 0.0)
    out = {
        "area": cells["area"].to_numpy(dtype=np.float64),
        "reg_bits": reg_bits,
        "mb_bits": np.where(reg_bits > 1, reg_bits, 0.0),
        "drive_size": cells["drive_size"].to_numpy(dtype=np.int64),
        "is_bi": (cells["is_buffer"].to_numpy(dtype=bool)
                  | cells["is_inverter"].to_numpy(dtype=bool)),
        "is_pulse": cells["is_pulse_latch"].to_numpy(dtype=bool),
        "is_register": cells["is_register_cell"].to_numpy(dtype=bool),
        "is_clock": cells["is_clock_cell"].to_numpy(dtype=bool),
        "is_icg": cells["is_integrated_clock_gating_cell"].to_numpy(dtype=bool),
    }
    for spec in ig.GROUP_ATTRS.values():
        if spec.name in ("instance_name", "cell_name",
                         "dynamic_power", "leakage_power"):
            continue
        col = cells[spec.name]
        if spec.dtype == "bool":
            out[spec.name] = col.to_numpy(dtype=bool)
        elif spec.dtype == "int":
            out[spec.name] = col.to_numpy(dtype=np.int64)
        else:
            out[spec.name] = col.to_numpy(dtype=np.float64)
    out["cell_name"] = cells.index.to_numpy(dtype=object)
    return out


def _pin_table(cells, pins):
    """Flat pin-centre arrays, with slot 0 reserved for cells that have no pins.

    Returns ``(counts, starts, xs, ys)`` indexed by cell code, where code 0 means "not in the
    library" and codes 1..C are the rows of ``cells`` - so a cell declaring no pin at all (a
    filler, or one whose every pin is a rail) is simply a count of zero.
    """
    counts = np.zeros(len(cells) + 1, dtype=np.intp)
    xs, ys = [], []
    for code, name in enumerate(cells.index, start=1):
        points = pins.get(name)
        if not points:
            continue
        counts[code] = len(points)
        xs.extend(point[0] for point in points)
        ys.extend(point[1] for point in points)
    starts = np.concatenate(([0], np.cumsum(counts)))[:-1]
    return (counts, starts,
            np.asarray(xs, dtype=np.float64), np.asarray(ys, dtype=np.float64))


def _pin_density(blocks, top, cells, pins, extent, rows, cols, grid_size,
                 chunk_points=2_000_000):
    """One count per signal pin of every placed instance, binned into a ``(rows, cols)`` grid.

    Vectorised per block and orientation rather than per instance: the point count is
    ``sum over instances of pins(cell)``, which is tens of millions on a chip-level DEF, and a
    Python loop over that is the difference between seconds and minutes. The expansion is
    chunked so the temporaries stay bounded whatever that count turns out to be.
    """
    # Leading zeros give the offsets the same cell codes the pin table uses, where 0 is
    # "not in the library" and its count - and so these entries - is never read.
    offx, offy = _pin_offsets(np.concatenate(([0.0], cells["size_x"].to_numpy(dtype=np.float64))),
                              np.concatenate(([0.0], cells["size_y"].to_numpy(dtype=np.float64))))
    counts, starts, px, py = _pin_table(cells, pins)
    x0, y0 = extent[0], extent[1]
    grid = np.zeros((rows, cols), dtype="float64")
    total = 0

    def on_block(name, frame):
        nonlocal total, grid
        instances = blocks[name][0]
        if instances is None or instances.empty:
            return
        # +1, because 0 is the "not in the library" slot. A sub-block instance lands there
        # too, and contributes nothing: its own pins are counted when its block is visited.
        codes = cells.index.get_indexer(instances["cell_name"].to_numpy()) + 1
        # An absent orientation reads as '' or NaN, and DEF's default is north - the same
        # `or "N"` the box pass applies to each row.
        orient = np.asarray(instances["orient"].fillna("").astype(str))
        orient = np.where(orient == "", "N", orient)
        loc_x = instances["location_x"].to_numpy(dtype=np.float64)
        loc_y = instances["location_y"].to_numpy(dtype=np.float64)
        for index, orient_name in enumerate(_PIN_ORIENTS):
            picked = np.flatnonzero(orient == orient_name)
            if not picked.size:
                continue
            cnt = counts[codes[picked]]
            cells_picked = codes[picked]
            # Instance origin in global coordinates: the block's frame applied to the
            # placement point shifted by the cell's own pin offset.
            org_x, org_y = frame.apply_points(loc_x[picked] + offx[index][cells_picked],
                                              loc_y[picked] + offy[index][cells_picked])
            # ...and the composite matrix, which maps a macro-local pin point.
            (a, b), (c, d) = frame.compose(orient_name, (0.0, 0.0)).matrix
            chunk = max(1, chunk_points // max(1, int(cnt.max())))
            for lo in range(0, picked.size, chunk):
                part = cnt[lo:lo + chunk]
                n_pts = int(part.sum())
                if not n_pts:
                    continue
                inst = np.repeat(np.arange(part.size, dtype=np.intp), part)
                # where each pin sits inside its own cell's run of the pin table
                within = (np.arange(n_pts, dtype=np.intp)
                          - np.repeat(np.cumsum(part) - part, part))
                point = np.repeat(starts[cells_picked[lo:lo + chunk]], part) + within
                gx = a * px[point] + b * py[point] + org_x[lo:lo + chunk][inst]
                gy = c * px[point] + d * py[point] + org_y[lo:lo + chunk][inst]
                ix = ((gx - x0) // grid_size).astype(np.intp)
                iy = ((gy - y0) // grid_size).astype(np.intp)
                inside = (ix >= 0) & (ix < cols) & (iy >= 0) & (iy < rows)
                grid += np.bincount(iy[inside] * cols + ix[inside],
                                    minlength=rows * cols).reshape(rows, cols)
                total += int(inside.sum())
    HierarchyAssembler(blocks).walk(top, on_block)
    logger.info("physical: pin density %d pin point(s) on a %d x %d grid", total, rows, cols)
    return grid


def _load_blocks_and_cells(block_paths, cell_path, loaded=None):
    if loaded is None:
        from .metrics import load_inputs
        loaded = load_inputs(block_paths, cell_path)
    blocks, cell_table = loaded
    power_overrides = {}
    for df, _boundary in blocks.values():
        for path, attrs in (df.attrs.get("power_overrides") or {}).items():
            power_overrides[path] = dict(attrs)
    cells = cell_table.set_index("cell_name")
    return blocks, cells, power_overrides


def build_physical(block_paths, cell_path, grid_size: float = 3.0,
                   contour_gap: float = None, pins=None,
                   contour_backend=None, contour_pixel=None,
                   contour_max_side=None, loaded=None) -> PhysicalData:
    """Build heat-map grids for a single-top-block design.

    ``contour_gap`` is the proximity threshold (in physical units) for merging a
    hierarchy's instances into one contour loop; defaults to
    ``config.DEFAULT_CONTOUR_GAP_FACTOR * grid_size`` and must be >= 0.

    ``contour_backend`` selects Density%/contour computation: ``"pixel"`` (default,
    raster-derived), ``"exact"`` (merge+sweep/shapely), or ``"none"`` (disabled).
    ``contour_pixel``/``contour_max_side`` tune the pixel raster; the default
    resolution is ``grid_size * config.DEFAULT_CONTOUR_PIXEL_FACTOR``, coarsened so
    the padded die's long side fits the max side.

    ``pins`` is ``{cell_name: [(x, y), ...]}`` - each macro's signal-pin centres in its own
    microns, as ``convert.cell_info_from_lef(with_pins=True)`` returns them. It enables the
    pin-density map; without it (a source whose cells came from a ``cell_info.json``, which
    cannot carry pins) that map is not offered at all.

    ``loaded`` is an already-loaded ``(blocks, cells)`` pair from
    ``metrics.load_inputs``; physical mode passes the same pair it built the hierarchy from.

    Raises ``ValueError`` if there is not exactly one top-level block, if the top
    block has no ``boundary``, if a boundary is not rectilinear, or if the grid
    size / contour gap are invalid.
    """
    if grid_size <= 0:
        raise ValueError("grid size must be > 0")
    if contour_gap is None:
        contour_gap = config.DEFAULT_CONTOUR_GAP_FACTOR * grid_size
    if contour_gap < 0:
        raise ValueError("contour gap must be >= 0")
    backend = (config.DEFAULT_CONTOUR_BACKEND
               if contour_backend is None else contour_backend)
    if backend not in ("pixel", "exact", "none"):
        raise ValueError(f"invalid contour backend {backend!r}")
    if backend != "pixel":
        if contour_pixel is not None or contour_max_side is not None:
            logger.info("physical: contour pixel options ignored for %s backend", backend)
        contour_pixel = None
        contour_max_side = None
    blocks, cells, power_overrides = _load_blocks_and_cells(
        block_paths, cell_path, loaded=loaded)

    referenced = set()
    for df, _ in blocks.values():
        referenced.update(df["cell_name"].dropna().astype(str).unique())
    tops = [n for n in blocks if n not in referenced]
    if len(tops) != 1:
        raise ValueError(
            f"physical mode requires exactly one top-level block; found {len(tops)}"
            + (f": {', '.join(sorted(tops))}" if tops else " (none)"))

    top = tops[0]
    top_boundary = blocks[top][1]
    if top_boundary is None:
        raise ValueError("physical mode requires a 'boundary' on the top-level block")

    sizes = {name: (row["size_x"], row["size_y"])
             for name, row in cells.iterrows()}
    code_of = {name: i for i, name in enumerate(cells.index)}
    is_ulvt = {name: bool(row["is_ULVT"]) for name, row in cells.iterrows()}
    is_macro = {name: bool(row["is_macro"]) for name, row in cells.iterrows()}
    # Data-path B/I power: a clock-flagged buffer/inverter belongs to the clock tree.
    is_bi_cell = {name: bool((row["is_buffer"] or row["is_inverter"])
                             and not row["is_clock_cell"])
                  for name, row in cells.iterrows()}
    phys_only_cells = {name for name, row in cells.iterrows()
                       if bool(row["is_physical_only"])}

    chain = []        # outermost-first list of (orient, origin) container frames
    boundary_polys = []
    _xs0, _ys0, _xs1, _ys1 = [], [], [], []
    _leaks, _dyns, _ulvts, _macros, _phys_onlies, _paths = [], [], [], [], [], []
    _bis = []
    _codes = []
    _orients = []

    def _join(prefix, rel):
        return f"{prefix}/{rel}" if prefix else rel

    def global_pt(pt):
        # A leaf's point is in its innermost block's local frame; compose the
        # container frames innermost-first (reverse push order) to reach global.
        x, y = pt
        for orient, origin in reversed(chain):
            x, y = CoordinateProcess.dbTransform("to_global", (x, y), orient, origin)
        return x, y

    # Fast path: when every ancestor frame is orient N (pure translation), a
    # leaf's global box is just its local box translated by the accumulated
    # origins — no per-leaf transform or 4-corner min/max needed.
    tx, ty = 0.0, 0.0
    trans_only = True

    def walk(name, prefix, visiting, frame_orient="N"):
        nonlocal tx, ty, trans_only
        if name in visiting:
            raise ValueError(f"cyclic block reference in physical mode: {name}")
        visiting.add(name)
        df, boundary = blocks[name]
        if boundary:
            boundary_polys.append((name, [global_pt(p) for p in boundary]))
        for row in df.itertuples():
            cell = getattr(row, "cell_name")
            if cell in blocks:
                orient = getattr(row, "orient") or "N"
                cx, cy = placement_origin(
                    orient,
                    (float(getattr(row, "location_x")),
                     float(getattr(row, "location_y"))),
                    boundary_bounds(blocks[cell][1]))
                chain.append((orient, (cx, cy)))
                was_trans = trans_only
                if orient == "N":
                    tx += cx
                    ty += cy
                else:
                    trans_only = False
                walk(cell, _join(prefix, getattr(row, "leaf_instance_name")),
                     visiting, compose_orientation(frame_orient, orient))
                if orient == "N":
                    tx -= cx
                    ty -= cy
                trans_only = was_trans
                chain.pop()
                continue
            if cell not in sizes:
                continue  # missing cell -> no geometry
            raw_orient = getattr(row, "orient")
            orient = raw_orient or "N"
            if orient not in Orient.orient_map:
                raise ValueError(f"invalid orient {orient!r}")
            ex, ey = _oriented_extent(orient, *sizes[cell])
            lx, ly = float(getattr(row, "location_x")), float(getattr(row, "location_y"))
            if trans_only:
                _xs0.append(lx + tx); _ys0.append(ly + ty)
                _xs1.append(lx + tx + ex); _ys1.append(ly + ty + ey)
            else:
                g = [global_pt(c) for c in
                     ((lx, ly), (lx + ex, ly), (lx, ly + ey), (lx + ex, ly + ey))]
                xs = [c[0] for c in g]
                ys = [c[1] for c in g]
                _xs0.append(min(xs)); _ys0.append(min(ys))
                _xs1.append(max(xs)); _ys1.append(max(ys))
            leaf_path = _join(prefix, getattr(row, "leaf_instance_name"))
            override = power_overrides.get(leaf_path) or {}
            _leaks.append(float(override.get("leakage_power",
                                             getattr(row, "leakage_power"))))
            _dyns.append(float(override.get("dynamic_power",
                                            getattr(row, "dynamic_power"))))
            _ulvts.append(is_ulvt.get(cell, False))
            _macros.append(is_macro.get(cell, False))
            _bis.append(is_bi_cell.get(cell, False))
            # Physical-only boxes are kept: they are real area, so they belong in the
            # density map. Everything else derived from them is suppressed below.
            _phys_onlies.append(bool(getattr(row, "is_physical_only"))
                                or cell in phys_only_cells)
            _paths.append(leaf_path)
            _codes.append(code_of[cell])
            _orients.append(
                ORIENT_CODE[compose_orientation(frame_orient, orient)]
                if raw_orient or frame_orient != "N" else ORIENT_UNKNOWN)
        visiting.discard(name)

    # Every phase below announces itself before it runs: on a chip-level design the walk and the
    # pin grid are seconds each, and the window does not exist yet, so the log is the only thing
    # that can say what the run is doing.
    logger.info("physical: walking %d block(s) for instance geometry", len(blocks))
    t_walk = time.perf_counter()
    walk(top, top, set())
    n = len(_paths)
    logger.info("physical: walked %d leaf box(es) (%.1fs)",
                n, time.perf_counter() - t_walk)

    # Compact arrays, sorted by leaf path so each hierarchy's boxes are a slice.
    geom = np.column_stack([_xs0, _ys0, _xs1, _ys1]).astype(np.float32)
    leak = np.asarray(_leaks, dtype=np.float64)
    dyn = np.asarray(_dyns, dtype=np.float64)
    is_ulvt = np.asarray(_ulvts, dtype=bool)
    is_macro = np.asarray(_macros, dtype=bool)
    is_bi = np.asarray(_bis, dtype=bool)
    is_phys_only = np.asarray(_phys_onlies, dtype=bool)
    leaf_paths = np.asarray(_paths, dtype=object)
    order = np.argsort(leaf_paths, kind="stable")
    geom, leak, dyn = geom[order], leak[order], dyn[order]
    is_ulvt, is_macro = is_ulvt[order], is_macro[order]
    is_bi, is_phys_only = is_bi[order], is_phys_only[order]
    leaf_paths = leaf_paths[order]
    cell_codes = np.asarray(_codes, dtype=np.int32)[order]
    orients = np.asarray(_orients, dtype=np.uint8)[order]
    del _xs0, _ys0, _xs1, _ys1, _leaks, _dyns, _ulvts, _macros, _bis, _phys_onlies, _paths, _codes, _orients

    bx = [p[0] for p in top_boundary]
    by = [p[1] for p in top_boundary]
    extent = (min(bx), min(by), max(bx), max(by))
    x0, y0, x1, y1 = extent

    contour_grid = None
    if backend == "pixel":
        target = (contour_pixel if contour_pixel is not None
                  else grid_size * config.DEFAULT_CONTOUR_PIXEL_FACTOR)
        pixel, cw, ch, padded = raster_contour.raster_grid(
            extent, contour_gap, grid_size, pixel=contour_pixel,
            max_side=contour_max_side)
        contour_grid = (pixel, cw, ch, padded)
        logger.info(
            "physical: contour backend pixel, grid %dx%d px @ %.3g um/px "
            "(target %.3g%s)", cw, ch, pixel, target,
            ", capped" if pixel > target + 1e-12 else "")
        outside = ((geom[:, 0] < x0) | (geom[:, 1] < y0)
                   | (geom[:, 2] > x1) | (geom[:, 3] > y1))
        if outside.any():
            logger.warning(
                "physical: %d box(es) extend outside the die; pixel contour/density "
                "clips them", int(outside.sum()))
    else:
        logger.info("physical: contour backend %s (no raster)", backend)

    cols = max(1, int(np.ceil((x1 - x0) / grid_size)))
    rows = max(1, int(np.ceil((y1 - y0) / grid_size)))
    density = np.zeros((rows, cols), dtype="float64")
    leakage = np.zeros((rows, cols), dtype="float64")
    dynamic = np.zeros((rows, cols), dtype="float64")
    bi_dynamic = np.zeros((rows, cols), dtype="float64")
    ulvt = np.zeros((rows, cols), dtype="float64")
    gs = grid_size
    gs2 = gs * gs

    # --- vectorized rasterization ------------------------------------------
    # A box's contribution to its cell patch is separable (outer(oy, ox)/gs2),
    # so std cells (<= 2x2 patch) accumulate via bincount and macros via a
    # per-box outer-product update.
    logger.info("physical: computing density, leakage, dynamic, B/I dynamic and ULVT grids "
                "over %d box(es) on a %d x %d grid", n, rows, cols)
    bx0 = np.maximum(geom[:, 0], x0)
    by0 = np.maximum(geom[:, 1], y0)
    bx1 = np.minimum(geom[:, 2], x1)
    by1 = np.minimum(geom[:, 3], y1)
    keep = (bx1 > bx0) & (by1 > by0)
    bx0, by0, bx1, by1 = bx0[keep], by0[keep], bx1[keep], by1[keep]
    # Physical-only cells are area only: they must raise ``density`` (every kept box
    # contributes to it) but not the ULVT/leakage/dynamic/B-I dynamic grids.
    phys = is_phys_only[keep]
    ul = is_ulvt[keep] & ~phys
    lk = np.where(phys, 0.0, leak[keep])
    dynv = np.where(phys, 0.0, dyn[keep])
    bidyn = np.where(is_bi[keep], dynv, 0.0)
    box_area = (bx1 - bx0) * (by1 - by0)
    ix0 = np.maximum(0, np.minimum(cols - 1, ((bx0 - x0) // gs).astype(np.intp)))
    ix1 = np.maximum(0, np.minimum(cols - 1, ((bx1 - x0) // gs).astype(np.intp)))
    iy0 = np.maximum(0, np.minimum(rows - 1, ((by0 - y0) // gs).astype(np.intp)))
    iy1 = np.maximum(0, np.minimum(rows - 1, ((by1 - y0) // gs).astype(np.intp)))
    dx = ix1 - ix0
    ddy = iy1 - iy0

    def _acc(flat, ov, ba, lk_, dy_, bi_, ul_):
        """bincount-accumulate one group of (flat, overlap-area) pairs."""
        frac = ov / ba
        dens = ov / gs2
        density[...] += np.bincount(flat, weights=dens, minlength=rows * cols).reshape(rows, cols)
        ulvt[...] += np.bincount(flat, weights=np.where(ul_, dens, 0.0),
                                 minlength=rows * cols).reshape(rows, cols)
        leakage[...] += np.bincount(flat, weights=frac * lk_, minlength=rows * cols).reshape(rows, cols)
        dynamic[...] += np.bincount(flat, weights=frac * dy_, minlength=rows * cols).reshape(rows, cols)
        bi_dynamic[...] += np.bincount(flat, weights=frac * bi_,
                                       minlength=rows * cols).reshape(rows, cols)

    # 1x1 patch: box fully inside one cell
    m = (dx == 0) & (ddy == 0)
    if m.any():
        _acc(iy0[m] * cols + ix0[m], box_area[m], box_area[m], lk[m], dynv[m],
             bidyn[m], ul[m])

    # 1x2 patch: one column, two rows (crosses a horizontal grid line)
    m = (dx == 0) & (ddy == 1)
    if m.any():
        w = bx1[m] - bx0[m]
        oy0 = (y0 + (iy0[m] + 1) * gs) - by0[m]
        oy1 = by1[m] - (y0 + (iy0[m] + 1) * gs)
        flat = np.concatenate([iy0[m] * cols + ix0[m], (iy0[m] + 1) * cols + ix0[m]])
        ov = np.concatenate([w * oy0, w * oy1])
        ba = np.concatenate([box_area[m], box_area[m]])
        _acc(flat, ov, ba, np.concatenate([lk[m], lk[m]]),
             np.concatenate([dynv[m], dynv[m]]),
             np.concatenate([bidyn[m], bidyn[m]]), np.concatenate([ul[m], ul[m]]))

    # 2x1 patch: two columns, one row (crosses a vertical grid line)
    m = (dx == 1) & (ddy == 0)
    if m.any():
        h = by1[m] - by0[m]
        ox0 = (x0 + (ix0[m] + 1) * gs) - bx0[m]
        ox1 = bx1[m] - (x0 + (ix0[m] + 1) * gs)
        flat = np.concatenate([iy0[m] * cols + ix0[m], iy0[m] * cols + (ix0[m] + 1)])
        ov = np.concatenate([h * ox0, h * ox1])
        ba = np.concatenate([box_area[m], box_area[m]])
        _acc(flat, ov, ba, np.concatenate([lk[m], lk[m]]),
             np.concatenate([dynv[m], dynv[m]]),
             np.concatenate([bidyn[m], bidyn[m]]), np.concatenate([ul[m], ul[m]]))

    # 2x2 patch: crosses both a horizontal and a vertical grid line
    m = (dx == 1) & (ddy == 1)
    if m.any():
        ox0 = (x0 + (ix0[m] + 1) * gs) - bx0[m]
        ox1 = bx1[m] - (x0 + (ix0[m] + 1) * gs)
        oy0 = (y0 + (iy0[m] + 1) * gs) - by0[m]
        oy1 = by1[m] - (y0 + (iy0[m] + 1) * gs)
        f00 = iy0[m] * cols + ix0[m]
        f01 = iy0[m] * cols + (ix0[m] + 1)
        f10 = (iy0[m] + 1) * cols + ix0[m]
        f11 = (iy0[m] + 1) * cols + (ix0[m] + 1)
        flat = np.concatenate([f00, f01, f10, f11])
        ov = np.concatenate([oy0 * ox0, oy0 * ox1, oy1 * ox0, oy1 * ox1])
        ba = np.concatenate([box_area[m]] * 4)
        lk4 = np.concatenate([lk[m]] * 4)
        dy4 = np.concatenate([dynv[m]] * 4)
        bi4 = np.concatenate([bidyn[m]] * 4)
        ul4 = np.concatenate([ul[m]] * 4)
        _acc(flat, ov, ba, lk4, dy4, bi4, ul4)

    # Larger patches (macros): few, so a per-box outer-product update is fine.
    for i in np.flatnonzero(~((dx <= 1) & (ddy <= 1))):
        r0, r1, c0, c1 = int(iy0[i]), int(iy1[i]), int(ix0[i]), int(ix1[i])
        col_l = x0 + np.arange(c0, c1 + 1) * gs
        col_r = x0 + (np.arange(c0, c1 + 1) + 1) * gs
        ox = np.minimum(bx1[i], col_r) - np.maximum(bx0[i], col_l)
        row_b = y0 + np.arange(r0, r1 + 1) * gs
        row_t = y0 + (np.arange(r0, r1 + 1) + 1) * gs
        oy = np.minimum(by1[i], row_t) - np.maximum(by0[i], row_b)
        area = np.outer(oy, ox)               # the box's area inside each bin it covers
        patch = area / gs2                    # ... as a fraction of the bin, for density
        density[r0:r1 + 1, c0:c1 + 1] += patch
        if ul[i]:
            ulvt[r0:r1 + 1, c0:c1 + 1] += patch
        # The power is apportioned by *area* fraction, as a std cell's is below - not by the
        # density patch, which is a per-bin fraction and does not sum to one over the box. A
        # macro's leakage and dynamic came out divided by the grid area (4x low at the default
        # 2 um grid) until this was split out; `test_a_macro_apportions_its_power_like_a_std_cell`
        # is the regression test.
        frac = area / box_area[i]
        leakage[r0:r1 + 1, c0:c1 + 1] += frac * lk[i]
        dynamic[r0:r1 + 1, c0:c1 + 1] += frac * dynv[i]
        bi_dynamic[r0:r1 + 1, c0:c1 + 1] += frac * bidyn[i]

    # Density ratios are in [0, 1]. Clamp float round-off so fully-packed bins
    # land on exactly 1.0 (the heat map's top gradient stop, near-white) instead
    # of 1.0 +/- 1e-13.
    density = np.clip(density, 0.0, 1.0)
    density[density > 1.0 - 1e-9] = 1.0
    ulvt = np.clip(ulvt, 0.0, 1.0)
    ulvt[ulvt > 1.0 - 1e-9] = 1.0

    logger.info("physical: %d cell box(es), grid %d x %d, extent %s",
                n, rows, cols, extent)
    t0 = time.perf_counter()
    class_masks, layout_pixel = build_class_masks(
        geom, is_macro, is_phys_only, extent, grid_size)
    layout_mask = class_masks["standard"] | class_masks["physical"]
    logger.info("physical: layout shadow %d x %d px @ %.3g um/px, %d occupied px (%.2fs)",
                layout_mask.shape[1], layout_mask.shape[0], layout_pixel,
                int(layout_mask.sum()), time.perf_counter() - t0)
    data = PhysicalData(top, boundary_polys, grid_size,
                        extent, rows, cols, density, leakage, dynamic, bi_dynamic, ulvt,
                        geom, is_ulvt, is_macro, is_phys_only, leak, dyn,
                        leaf_paths, contour_gap, contour_backend=backend,
                        contour_pixel=contour_pixel,
                        contour_max_side=contour_max_side,
                        contour_grid=contour_grid)
    data._layout_mask = layout_mask
    data._layout_pixel = layout_pixel
    data._layout_class_masks = class_masks
    data._orients = orients
    data._cell_codes = cell_codes
    data._cell_attrs = _cell_attr_arrays(cells)
    if pins:
        # Built here with the other grids, and before the window exists: it needs every
        # placement's frame and its cell's pin geometry rather than the box arrays, but a
        # chip-level design costs seconds (0.25-0.34 us per pin point, ~3 s for 3.36M
        # instances) and building it on first use froze the window for that whole time when
        # the map was selected. The trade is the one the grids above already make: paid
        # up front, whether or not the map is ever opened.
        logger.info("physical: computing pin density for %d cell(s)", len(cells))
        t0 = time.perf_counter()
        data._pins = _pin_density(blocks, top, cells, pins, extent, rows, cols, grid_size)
        # The point count and the grid are already reported by `_pin_density`, so this adds only
        # what it cannot: how long the phase took, and how dense it came out.
        logger.info("physical: pin density computed in %.1fs (max %g pin(s) per grid cell)",
                    time.perf_counter() - t0, data._pins.max())
    return data
