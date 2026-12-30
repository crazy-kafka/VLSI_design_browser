"""Placed-instance metadata, spatial lookup and selection (pure NumPy).

The layout map keeps every leaf placement in path-sorted NumPy arrays. This
module turns one array index into an inspectable instance record, provides a
compact bucket index for viewport/point queries, and holds selection state
without importing Qt.
"""
from dataclasses import dataclass

import numpy as np

from .assembly import _MATRIX_ORIENT, _ORIENT_MATRIX

ORIENT_NAMES = tuple(_ORIENT_MATRIX)          # N, S, W, E, FN, FS, FW, FE
ORIENT_CODE = {name: i for i, name in enumerate(ORIENT_NAMES)}
ORIENT_UNKNOWN = 255

CLASS_STANDARD = "standard"
CLASS_PHYSICAL = "physical"
CLASS_MACRO = "macro"
CLASS_ORDER = (CLASS_STANDARD, CLASS_PHYSICAL, CLASS_MACRO)


def compose_orientation(outer, inner):
    """Effective orientation of an ``inner`` frame placed inside ``outer``."""
    (a, b), (c, d) = _ORIENT_MATRIX[outer]
    (e, f), (g, h) = _ORIENT_MATRIX[inner]
    product = ((a * e + b * g, a * f + b * h),
               (c * e + d * g, c * f + d * h))
    return _MATRIX_ORIENT[product]


@dataclass(frozen=True)
class PlacedInstance:
    index: int
    name: str
    path: str
    master: str
    cls: str
    bbox: tuple
    orient: object = None


def class_masks(physical):
    """Boolean masks for standard, physical-only and macro boxes (disjoint)."""
    macro = np.asarray(physical._is_macro, dtype=bool)
    physical_only = np.asarray(physical._is_phys_only, dtype=bool) & ~macro
    standard = ~(macro | physical_only)
    return {CLASS_STANDARD: standard, CLASS_PHYSICAL: physical_only,
            CLASS_MACRO: macro}


def visible_mask(physical, visible=None):
    """Mask of boxes whose class is in ``visible``; all classes when None."""
    n = len(physical._geom)
    if visible is None:
        return np.ones(n, dtype=bool)
    masks = class_masks(physical)
    out = np.zeros(n, dtype=bool)
    for key in visible:
        mask = masks.get(key)
        if mask is not None:
            out |= mask
    return out


def typical_cell_short_side(physical):
    """Median short side of standard cells (fallback physical-only), cached."""
    cached = getattr(physical, "_typical_short_side", None)
    if cached is not None:
        return cached
    masks = class_masks(physical)
    mask = masks[CLASS_STANDARD]
    if not mask.any():
        mask = masks[CLASS_PHYSICAL]
    idx = np.flatnonzero(mask)
    if idx.size == 0:
        physical._typical_short_side = 0.0
        return 0.0
    if idx.size > 200_000:
        idx = idx[:: max(1, idx.size // 200_000)]
    g = physical._geom[idx]
    w = np.abs(g[:, 2] - g[:, 0])
    h = np.abs(g[:, 3] - g[:, 1])
    short = np.minimum(w, h)
    short = short[short > 0]
    value = float(np.median(short)) if short.size else 0.0
    physical._typical_short_side = value
    return value


def placed_instance(physical, index):
    """Metadata for one placed box, read on demand from the compact arrays."""
    i = int(index)
    path = str(physical._leaf_paths[i])
    x0, y0, x1, y1 = (float(v) for v in physical._geom[i])
    codes = physical._cell_codes
    attrs = physical._cell_attrs
    master = ""
    if codes is not None and attrs is not None and "cell_name" in attrs:
        master = str(attrs["cell_name"][int(codes[i])])
    if physical._is_macro[i]:
        cls = CLASS_MACRO
    elif physical._is_phys_only[i]:
        cls = CLASS_PHYSICAL
    else:
        cls = CLASS_STANDARD
    orient = None
    orients = getattr(physical, "_orients", None)
    if orients is not None and int(orients[i]) < len(ORIENT_NAMES):
        orient = ORIENT_NAMES[int(orients[i])]
    return PlacedInstance(i, path.rsplit("/", 1)[-1], path, master, cls,
                          (x0, y0, x1, y1), orient)


def find_instances(physical, text, limit=256, mask=None):
    """Exact or prefix lookup over the path-sorted leaf paths.

    Returns ``(indices, total)``. An exact path wins; otherwise paths under
    ``text/`` are returned (up to ``limit``) together with their total count.
    A path may omit the top-level name. When ``mask`` is given, hidden entries
    are filtered before applying ``limit``; ``total`` still counts all matches.
    """
    raw = (text or "").strip().strip("/")
    if not raw:
        return np.empty(0, dtype=np.int32), 0
    mask_arr = None if mask is None else np.asarray(mask, dtype=bool)
    top = getattr(physical, "top_name", "") or ""
    candidates = [raw]
    if top and raw != top and not raw.startswith(top + "/"):
        candidates.append(f"{top}/{raw}")
    paths = physical._leaf_paths
    for text in candidates:
        lo = int(np.searchsorted(paths, text, side="left"))
        if lo < len(paths) and str(paths[lo]) == text:
            if mask_arr is not None and not bool(mask_arr[lo]):
                return np.empty(0, dtype=np.int32), 1
            return np.asarray([lo], dtype=np.int32), 1
        prefix = text + "/"
        lo = int(np.searchsorted(paths, prefix, side="left"))
        hi = int(np.searchsorted(paths, prefix + "\uffff", side="left"))
        total = max(0, hi - lo)
        if total:
            cap = max(0, int(limit))
            if mask_arr is None:
                count = min(total, cap)
                return np.arange(lo, lo + count, dtype=np.int32), total
            if cap == 0:
                return np.empty(0, dtype=np.int32), total
            out = []
            found = 0
            pos = lo
            while pos < hi and found < cap:
                stop = min(pos + 65536, hi)
                block = np.arange(pos, stop, dtype=np.int32)
                visible = block[mask_arr[block]]
                if visible.size:
                    take = visible[:cap - found]
                    out.append(take)
                    found += int(take.size)
                pos = stop
            idx = (np.concatenate(out) if out
                   else np.empty(0, dtype=np.int32))
            return idx, total
    return np.empty(0, dtype=np.int32), 0


class BoxIndex:
    """CSR bucket index over heat-grid-sized tiles.

    Each ordinary box is stored in every bucket its bounding box overlaps.
    Boxes spanning more than ``max_buckets`` buckets (macros) go to a small
    separate list and are tested directly, keeping the index compact.
    """

    def __init__(self, geom, extent, grid_size, max_buckets=16, chunk=500_000):
        self._geom = np.asarray(geom, dtype=np.float32)
        if self._geom.ndim != 2 or self._geom.shape[1] != 4:
            raise ValueError("geom must be an (N, 4) array")
        self._extent = tuple(float(v) for v in extent)
        self._grid = float(grid_size)
        x0, y0, x1, y1 = self._extent
        self._cols = max(1, int(np.ceil((x1 - x0) / self._grid)))
        self._rows = max(1, int(np.ceil((y1 - y0) / self._grid)))
        nb = self._rows * self._cols
        n = len(self._geom)

        counts = np.zeros(nb, dtype=np.int64)
        large = []
        for start in range(0, n, chunk):
            stop = min(start + chunk, n)
            c0, c1, r0, r1, live = self._spans(start, stop)
            if not live.any():
                continue
            idx = np.arange(start, stop, dtype=np.int64)[live]
            c0, c1, r0, r1 = c0[live], c1[live], r0[live], r1[live]
            spans = (c1 - c0 + 1) * (r1 - r0 + 1)
            small = spans <= max_buckets
            if (~small).any():
                large.append(idx[~small].astype(np.int32))
            if not small.any():
                continue
            ids = self._bucket_ids(c0[small], c1[small], r0[small], r1[small])
            counts += np.bincount(ids, minlength=nb)

        starts = np.empty(nb + 1, dtype=np.int64)
        starts[0] = 0
        np.cumsum(counts, out=starts[1:])
        items = np.empty(int(starts[-1]), dtype=np.int32)
        cursor = starts[:-1].copy()
        for start in range(0, n, chunk):
            stop = min(start + chunk, n)
            c0, c1, r0, r1, live = self._spans(start, stop)
            if not live.any():
                continue
            idx = np.arange(start, stop, dtype=np.int64)[live]
            c0, c1, r0, r1 = c0[live], c1[live], r0[live], r1[live]
            spans = (c1 - c0 + 1) * (r1 - r0 + 1)
            small = spans <= max_buckets
            if not small.any():
                continue
            ids = self._bucket_ids(c0[small], c1[small], r0[small], r1[small])
            owners = np.repeat(idx[small], spans[small])
            # Sort entries by bucket, then scatter each group into its CSR slice.
            order = np.argsort(ids, kind="stable")
            ids_sorted = ids[order]
            owners_sorted = owners[order]
            size = ids_sorted.size
            if size:
                first = np.empty(size, dtype=bool)
                first[0] = True
                first[1:] = ids_sorted[1:] != ids_sorted[:-1]
                group_first = np.maximum.accumulate(
                    np.where(first, np.arange(size, dtype=np.int64), 0))
                positions = (cursor[ids_sorted]
                             + np.arange(size, dtype=np.int64) - group_first)
                items[positions] = owners_sorted
                cursor += np.bincount(ids, minlength=nb)

        self._starts = starts
        self._items = items
        self._large = (np.concatenate(large) if large else
                       np.empty(0, dtype=np.int32))

    def _spans(self, start, stop):
        g = self._geom[start:stop]
        x0, y0, x1, y1 = self._extent
        bx0 = np.minimum(g[:, 0], g[:, 2])
        bx1 = np.maximum(g[:, 0], g[:, 2])
        by0 = np.minimum(g[:, 1], g[:, 3])
        by1 = np.maximum(g[:, 1], g[:, 3])
        bx0 = np.clip(bx0, x0, x1)
        bx1 = np.clip(bx1, x0, x1)
        by0 = np.clip(by0, y0, y1)
        by1 = np.clip(by1, y0, y1)
        live = (bx1 > bx0) & (by1 > by0)
        c0 = np.floor((bx0 - x0) / self._grid).astype(np.int64)
        c1 = np.floor((bx1 - x0) / self._grid).astype(np.int64)
        r0 = np.floor((by0 - y0) / self._grid).astype(np.int64)
        r1 = np.floor((by1 - y0) / self._grid).astype(np.int64)
        c0 = np.clip(c0, 0, self._cols - 1)
        c1 = np.clip(c1, 0, self._cols - 1)
        r0 = np.clip(r0, 0, self._rows - 1)
        r1 = np.clip(r1, 0, self._rows - 1)
        live &= (c1 >= c0) & (r1 >= r0)
        return c0, c1, r0, r1, live

    def _bucket_ids(self, c0, c1, r0, r1):
        span = (c1 - c0 + 1) * (r1 - r0 + 1)
        total = int(span.sum())
        if total == 0:
            return np.empty(0, dtype=np.int64)
        owners = np.repeat(np.arange(len(span), dtype=np.int64), span)
        first = np.cumsum(span) - span
        local = np.arange(total, dtype=np.int64) - np.repeat(first, span)
        width = np.repeat(c1 - c0 + 1, span)
        dr = local // width
        dc = local % width
        return ((np.repeat(r0, span) + dr) * self._cols
                + (np.repeat(c0, span) + dc))

    def point(self, x, y, mask=None):
        """Indices of boxes containing ``(x, y)`` (inclusive boundary)."""
        x0, y0, x1, y1 = self._extent
        if x < x0 or x > x1 or y < y0 or y > y1:
            return np.empty(0, dtype=np.int32)
        c = min(self._cols - 1, max(0, int((x - x0) // self._grid)))
        r = min(self._rows - 1, max(0, int((y - y0) // self._grid)))
        b = r * self._cols + c
        cand = self._items[self._starts[b]:self._starts[b + 1]]
        if self._large.size:
            cand = np.concatenate((cand, self._large))
        if cand.size == 0:
            return np.empty(0, dtype=np.int32)
        g = self._geom[cand]
        hit = ((g[:, 0] <= x) & (x <= g[:, 2])
               & (g[:, 1] <= y) & (y <= g[:, 3]))
        if mask is not None:
            hit &= np.asarray(mask, dtype=bool)[cand]
        return np.sort(cand[hit])

    def rect(self, x0, y0, x1, y1, mask=None):
        """Indices of boxes intersecting the rectangle (not only contained)."""
        rx0, rx1 = sorted((float(x0), float(x1)))
        ry0, ry1 = sorted((float(y0), float(y1)))
        ex0, ey0, ex1, ey1 = self._extent
        if rx1 < ex0 or rx0 > ex1 or ry1 < ey0 or ry0 > ey1:
            return np.empty(0, dtype=np.int32)
        rx0, rx1 = max(rx0, ex0), min(rx1, ex1)
        ry0, ry1 = max(ry0, ey0), min(ry1, ey1)
        c0 = min(self._cols - 1, max(0, int((rx0 - ex0) // self._grid)))
        c1 = min(self._cols - 1, max(0, int((rx1 - ex0) // self._grid)))
        r0 = min(self._rows - 1, max(0, int((ry0 - ey0) // self._grid)))
        r1 = min(self._rows - 1, max(0, int((ry1 - ey0) // self._grid)))
        n_buckets = (c1 - c0 + 1) * (r1 - r0 + 1)
        total_buckets = self._rows * self._cols
        if n_buckets > 4096 and n_buckets > total_buckets // 8:
            cand = np.arange(len(self._geom), dtype=np.int32)
        else:
            parts = []
            for r in range(r0, r1 + 1):
                base = r * self._cols
                for c in range(c0, c1 + 1):
                    b = base + c
                    lo, hi = self._starts[b], self._starts[b + 1]
                    if hi > lo:
                        parts.append(self._items[lo:hi])
            if self._large.size:
                parts.append(self._large)
            if not parts:
                return np.empty(0, dtype=np.int32)
            cand = np.unique(np.concatenate(parts))
        if cand.size == 0:
            return cand
        g = self._geom[cand]
        hit = ((g[:, 0] < rx1) & (g[:, 2] > rx0)
               & (g[:, 1] < ry1) & (g[:, 3] > ry0))
        if mask is not None:
            hit &= np.asarray(mask, dtype=bool)[cand]
        return np.sort(cand[hit])


class InstanceSelection:
    """Sorted unique box indices, independent from the tile region selection."""

    def __init__(self, indices=None):
        self._indices = np.empty(0, dtype=np.int32)
        if indices is not None:
            self.replace(indices)

    @property
    def indices(self):
        return self._indices

    def __len__(self):
        return int(self._indices.size)

    def _clean(self, indices):
        arr = np.asarray(indices)
        if arr.size == 0:
            return np.empty(0, dtype=np.int32)
        return np.unique(arr.astype(np.int32, copy=False))

    def replace(self, indices):
        self._indices = self._clean(indices)
        return self

    def add(self, indices):
        extra = self._clean(indices)
        if extra.size:
            self._indices = np.union1d(self._indices, extra).astype(np.int32)
        return self

    def remove(self, indices):
        extra = self._clean(indices)
        if extra.size:
            self._indices = np.setdiff1d(self._indices, extra,
                                         assume_unique=True).astype(np.int32)
        return self

    def toggle(self, indices):
        extra = self._clean(indices)
        if extra.size:
            self._indices = np.setxor1d(self._indices, extra,
                                        assume_unique=True).astype(np.int32)
        return self

    def clear(self):
        self._indices = np.empty(0, dtype=np.int32)
        return self

    def bbox(self, geom):
        if self._indices.size == 0:
            return None
        g = np.asarray(geom)[self._indices]
        return (float(g[:, 0].min()), float(g[:, 1].min()),
                float(g[:, 2].max()), float(g[:, 3].max()))

    def class_counts(self, physical):
        if self._indices.size == 0:
            return {}
        masks = class_masks(physical)
        return {key: int(np.count_nonzero(masks[key][self._indices]))
                for key in CLASS_ORDER
                if np.any(masks[key][self._indices])}
