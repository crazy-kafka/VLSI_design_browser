"""Pixel raster helpers for hierarchy density and contour loops.

Pure NumPy/Python: the density/contour mask is built with the layout map's
rasterizer, and contour loops are traced directly from the mask. No shapely,
scipy, OpenCV or scikit-image dependency.
"""
import logging
import math

import numpy as np

from . import config
from .layout_map import rasterize_box_range

logger = logging.getLogger(__name__)

MAX_TRACE_EDGES = config.DEFAULT_CONTOUR_MAX_TRACE_EDGES


def raster_grid(extent, gap, grid_size, pixel=None, max_side=None):
    """Return ``(pixel, width, height, padded_extent)`` for density/contours.

    The extent is padded by ``gap/2`` and the nominal pixel is ``grid_size/2``
    (or an explicit ``pixel``), coarsened so the padded long side fits
    ``max_side``. Both the padding and the cap use the padded extent.
    """
    max_side = config.DEFAULT_CONTOUR_MAX_SIDE if max_side is None else max_side
    x0, y0, x1, y1 = (float(v) for v in extent)
    if not (x1 > x0 and y1 > y0):
        raise ValueError("extent must have positive width and height")
    if not math.isfinite(gap) or gap < 0:
        raise ValueError("gap must be finite and >= 0")
    if not math.isfinite(grid_size) or grid_size <= 0:
        raise ValueError("grid_size must be finite and > 0")
    if not math.isfinite(max_side) or max_side < 1:
        raise ValueError("max_side must be finite and >= 1")

    half = gap / 2.0
    padded = (x0 - half, y0 - half, x1 + half, y1 + half)
    span_x, span_y = padded[2] - padded[0], padded[3] - padded[1]
    target = (grid_size * config.DEFAULT_CONTOUR_PIXEL_FACTOR
              if pixel is None else float(pixel))
    if not math.isfinite(target) or target <= 0:
        raise ValueError("pixel must be finite and > 0")
    pixel = max(target, max(span_x, span_y) / float(max_side))
    width = max(1, int(math.ceil(span_x / pixel - 1e-9)))
    height = max(1, int(math.ceil(span_y / pixel - 1e-9)))
    return float(pixel), width, height, padded


def raster_union_mask(boxes, include, gap, pixel, padded_extent, width, height):
    """Rasterize the union of ``boxes`` padded by ``gap/2``.

    ``include`` is an optional aligned boolean mask. Returns
    ``(mask | None, row0, col0)``; the mask is the box slice's window on the
    padded global lattice, exactly as ``rasterize_box_range`` defines it.
    """
    boxes = np.asarray(boxes)
    if include is not None:
        include = np.asarray(include, dtype=bool)
        if include.shape[0] != len(boxes):
            raise ValueError("include must align with boxes")
        if not include.any():
            return None, 0, 0
        boxes = boxes[include]
    if len(boxes) == 0:
        return None, 0, 0

    padded = np.array(boxes, copy=True)      # preserve the caller's dtype
    half = gap / 2.0
    padded[:, 0] -= half
    padded[:, 1] -= half
    padded[:, 2] += half
    padded[:, 3] += half
    return rasterize_box_range(padded, None, 0, len(padded), padded_extent,
                               pixel, width, height)


def mask_loops(mask, origin_x, origin_y, pixel):
    """Closed physical-coordinate loops around the filled cells of ``mask``.

    ``origin_x/origin_y`` are the physical coordinates of local lattice vertex
    ``(0, 0)``; the caller folds the raster window offset into them. Outer rings
    are counter-clockwise and holes clockwise; the signed shoelace area of all
    loops equals ``mask.sum() * pixel**2``.
    """
    mask = np.asarray(mask, dtype=bool)
    if mask.ndim != 2 or not mask.any():
        return []
    height, width = mask.shape
    w1 = width + 1

    # Directed boundary sides, filled cell on the left. Direction codes:
    # E=0, N=1, W=2, S=3; the vertex key is r * (width + 1) + c.
    p = np.pad(mask, 1, constant_values=False)
    core = p[1:-1, 1:-1]
    below = core & ~p[:-2, 1:-1]
    right = core & ~p[1:-1, 2:]
    above = core & ~p[2:, 1:-1]
    left = core & ~p[1:-1, :-2]

    starts, dirs = [], []
    rows, cols = np.nonzero(below)           # (c, r) -> (c+1, r), E
    starts.append(rows.astype(np.int64) * w1 + cols)
    dirs.append(np.zeros(len(rows), dtype=np.int64))
    rows, cols = np.nonzero(right)           # (c+1, r) -> (c+1, r+1), N
    starts.append(rows.astype(np.int64) * w1 + (cols + 1))
    dirs.append(np.ones(len(rows), dtype=np.int64))
    rows, cols = np.nonzero(above)           # (c+1, r+1) -> (c, r+1), W
    starts.append((rows.astype(np.int64) + 1) * w1 + (cols + 1))
    dirs.append(np.full(len(rows), 2, dtype=np.int64))
    rows, cols = np.nonzero(left)            # (c, r+1) -> (c, r), S
    starts.append((rows.astype(np.int64) + 1) * w1 + cols)
    dirs.append(np.full(len(rows), 3, dtype=np.int64))

    sk = np.concatenate(starts)
    dirs = np.concatenate(dirs)
    edges = len(sk)
    if edges > MAX_TRACE_EDGES:
        logger.warning("raster contour: %d boundary edges exceeds cap %d; no loops",
                       edges, MAX_TRACE_EDGES)
        return []
    if edges == 0:
        return []

    # Every edge has exactly one successor. At a diagonal/saddle vertex the
    # left turn keeps components separate, matching shapely's separate loops.
    delta = np.array([1, w1, -1, -w1], dtype=np.int64)   # E, N, W, S
    ek = sk + delta[dirs]
    keys = sk * 4 + dirs
    order = np.argsort(keys, kind="stable")
    sorted_keys = keys[order]

    candidate = ek[:, None] * 4 + (dirs[:, None] + np.array([1, 0, 3, 2])) % 4
    flat = candidate.ravel()
    pos = np.searchsorted(sorted_keys, flat)
    pos = np.clip(pos, 0, len(sorted_keys) - 1)
    found = (sorted_keys[pos] == flat).reshape(edges, 4)
    edge_at = order[pos].reshape(edges, 4)

    nxt = np.full(edges, -1, dtype=np.int64)
    for k in range(4):
        take = (nxt < 0) & found[:, k]
        nxt[take] = edge_at[take, k]
    if (nxt < 0).any():
        logger.warning("raster contour: %d edge(s) with no successor",
                       int((nxt < 0).sum()))
        return []

    visited = np.zeros(edges, dtype=bool)
    loops = []
    for start in range(edges):
        if visited[start]:
            continue
        cycle = []
        cur = start
        while not visited[cur]:
            visited[cur] = True
            cycle.append(cur)
            cur = nxt[cur]
        if cur != start:
            continue                       # defensive: not a clean cycle
        idx = np.asarray(cycle, dtype=np.int64)
        cycle_dirs = dirs[idx]
        keep = cycle_dirs != np.roll(cycle_dirs, 1)
        kept = sk[idx][keep]
        if len(kept) == 0:
            continue
        cols = kept % w1
        rows = kept // w1
        pts = [(float(origin_x + int(c) * pixel),
                float(origin_y + int(r) * pixel)) for c, r in zip(cols, rows)]
        pts.append(pts[0])
        loops.append(pts)
    return loops
