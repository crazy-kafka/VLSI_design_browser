"""Standard-cell silhouette rasterizer for the physical layout map.

Pure NumPy: no Qt here. ``build_physical`` builds the mask once, before the
window exists; ``LayoutView`` turns it into a QImage/QPixmap when the Layout
map is displayed.
"""
import numpy as np

SHADOW_OVERSAMPLE = 10
SHADOW_MAX_SIDE = 2048 * 8
SHADOW_RGB = (0xA0, 0xA8, 0xB0)   # cool grey standard cells
SHADOW_ARGB = 0xFF000000 | (SHADOW_RGB[0] << 16) | (SHADOW_RGB[1] << 8) | SHADOW_RGB[2]


SPARSE_MAX_BOXES = 12_000    # benchmark: 12k markers paint p95 ~14 ms
SPARSE_MARKER_PX = 3.0       # minimum device-space footprint of a sparse mark
SPARSE_MIN_GRID_PIXELS = 1_000_000  # tiny rasters are cheaper on the dense path
HIGHLIGHT_MAX_SIDE = 6144    # benchmark: ~67 MB dense grid, 4 cache entries


def shadow_grid(extent, grid_size, max_side=SHADOW_MAX_SIDE):
    """Return ``(pixel, width, height)``: 4x the heat grid, capped per side."""
    x0, y0, x1, y1 = extent
    ex, ey = x1 - x0, y1 - y0
    pixel = max(grid_size / SHADOW_OVERSAMPLE, max(ex, ey) / max_side)
    width = max(1, int(np.ceil(ex / pixel - 1e-9)))
    height = max(1, int(np.ceil(ey / pixel - 1e-9)))
    return float(pixel), width, height


def highlight_grid(extent, base_pixel, max_side=HIGHLIGHT_MAX_SIDE):
    """Return ``(pixel, width, height)`` for the bounded dense highlight grid."""
    x0, y0, x1, y1 = extent
    ex, ey = x1 - x0, y1 - y0
    pixel = max(float(base_pixel), max(ex, ey) / float(max_side))
    width = max(1, int(np.ceil(ex / pixel - 1e-9)))
    height = max(1, int(np.ceil(ey / pixel - 1e-9)))
    return float(pixel), width, height


def _rasterize_window(boxes, extent, pixel, width, height, col0, row0,
                      win_width, win_height, include=None, chunk=1 << 20,
                      select=None):
    """Occupancy restricted to a pixel window, using the global lattice indices.

    Box→pixel mapping uses the same float32 array arithmetic as the full
    rasterizer; only the accumulation is offset into the window. A range raster
    is therefore exactly the corresponding window of a full raster, including
    at float32 pixel boundaries. ``select`` restricts the raster to arbitrary
    box indices (the group-highlight path) instead of a contiguous range.
    """
    x0, y0, x1, y1 = extent
    w1, h1 = win_width + 1, win_height + 1
    acc = np.zeros(h1 * w1, dtype=np.int64)

    n = len(select) if select is not None else len(boxes)
    for start in range(0, n, chunk):
        if select is None:
            b = boxes[start:start + chunk]
            if include is not None:
                b = b[include[start:start + chunk]]
        else:
            sel = select[start:start + chunk]
            b = boxes[sel]
            if include is not None:
                b = b[include[sel]]
        if not len(b):
            continue

        bx0 = np.minimum(b[:, 0], b[:, 2])
        bx1 = np.maximum(b[:, 0], b[:, 2])
        by0 = np.minimum(b[:, 1], b[:, 3])
        by1 = np.maximum(b[:, 1], b[:, 3])
        bx0 = np.clip(bx0, x0, x1)
        bx1 = np.clip(bx1, x0, x1)
        by0 = np.clip(by0, y0, y1)
        by1 = np.clip(by1, y0, y1)
        live = (bx1 > bx0) & (by1 > by0)
        if not live.any():
            continue
        bx0, bx1, by0, by1 = bx0[live], bx1[live], by0[live], by1[live]

        c0 = np.floor((bx0 - x0) / pixel).astype(np.int32)
        c1 = np.ceil((bx1 - x0) / pixel - 1e-9).astype(np.int32) - 1
        r0 = np.floor((by0 - y0) / pixel).astype(np.int32)
        r1 = np.ceil((by1 - y0) / pixel - 1e-9).astype(np.int32) - 1
        c0 = np.clip(c0, 0, width - 1)
        c1 = np.clip(c1, 0, width - 1)
        r0 = np.clip(r0, 0, height - 1)
        r1 = np.clip(r1, 0, height - 1)
        live = (c1 >= c0) & (r1 >= r0)
        if not live.any():
            continue
        c0, c1, r0, r1 = c0[live], c1[live], r0[live], r1[live]

        # Keep only the part of each box inside the window, then offset it.
        c0 = np.maximum(c0, col0)
        c1 = np.minimum(c1, col0 + win_width - 1)
        r0 = np.maximum(r0, row0)
        r1 = np.minimum(r1, row0 + win_height - 1)
        live = (c1 >= c0) & (r1 >= r0)
        if not live.any():
            continue
        c0 = (c0[live] - col0).astype(np.int64)
        c1 = (c1[live] - col0).astype(np.int64)
        r0 = (r0[live] - row0).astype(np.int64)
        r1 = (r1[live] - row0).astype(np.int64)

        base0 = r0 * w1
        base1 = (r1 + 1) * w1
        acc += np.bincount(base0 + c0, minlength=acc.size)
        acc -= np.bincount(base0 + (c1 + 1), minlength=acc.size)
        acc -= np.bincount(base1 + c0, minlength=acc.size)
        acc += np.bincount(base1 + (c1 + 1), minlength=acc.size)

    diff = acc.reshape(h1, w1)
    np.cumsum(diff, axis=1, out=diff)
    np.cumsum(diff, axis=0, out=diff)
    return diff[:win_height, :win_width] > 0


def rasterize_boxes(boxes, extent, pixel, width, height, include=None, chunk=1 << 20):
    """Binary ``(height, width)`` occupancy; row 0 is physical y0 (bottom-up).

    A difference array accumulated with one ``bincount`` per corner makes this
    O(N) regardless of box size, which is what keeps the 13.7M-cell case
    affordable. ``include`` is applied per chunk, so no full non-macro copy of
    the box array is made.
    """
    return _rasterize_window(boxes, extent, pixel, width, height, 0, 0,
                             width, height, include=include, chunk=chunk)


def rasterize_box_range(boxes, include, lo, hi, extent, pixel, width, height,
                        chunk=1 << 20):
    """Occupancy of ``boxes[lo:hi]`` in its own pixel-aligned window.

    The window is the included boxes' clipped bounding box on the global pixel
    lattice, so the mask can be pasted into a full image at ``(row0, col0)``.
    Indices use the full rasterizer's float32 array arithmetic, so the result is
    exactly the corresponding window of a full raster. ``(None, 0, 0)`` when the
    range has nothing to draw inside ``extent``.
    """
    n = len(boxes)
    lo, hi = max(0, int(lo)), min(n, int(hi))
    if lo >= hi:
        return None, 0, 0
    keep = None if include is None else include[lo:hi]
    if keep is not None and not keep.any():
        return None, 0, 0

    x0, y0, x1, y1 = extent
    b = boxes[lo:hi]
    bx0 = np.minimum(b[:, 0], b[:, 2])
    bx1 = np.maximum(b[:, 0], b[:, 2])
    by0 = np.minimum(b[:, 1], b[:, 3])
    by1 = np.maximum(b[:, 1], b[:, 3])
    bx0 = np.maximum(bx0, x0)
    bx1 = np.minimum(bx1, x1)
    by0 = np.maximum(by0, y0)
    by1 = np.minimum(by1, y1)
    if keep is not None:
        bx0, bx1, by0, by1 = bx0[keep], bx1[keep], by0[keep], by1[keep]
    live = (bx1 > bx0) & (by1 > by0)
    if not live.any():
        return None, 0, 0
    bx0, bx1, by0, by1 = bx0[live], bx1[live], by0[live], by1[live]

    # The same expressions as _rasterize_window, on arrays: a scalar min here
    # would promote to float64 and floor differently at pixel boundaries.
    c0 = np.floor((bx0 - x0) / pixel).astype(np.int32)
    c1 = np.ceil((bx1 - x0) / pixel - 1e-9).astype(np.int32) - 1
    r0 = np.floor((by0 - y0) / pixel).astype(np.int32)
    r1 = np.ceil((by1 - y0) / pixel - 1e-9).astype(np.int32) - 1
    c0 = np.clip(c0, 0, width - 1)
    c1 = np.clip(c1, 0, width - 1)
    r0 = np.clip(r0, 0, height - 1)
    r1 = np.clip(r1, 0, height - 1)
    live = (c1 >= c0) & (r1 >= r0)
    if not live.any():
        return None, 0, 0
    c0, c1, r0, r1 = c0[live], c1[live], r0[live], r1[live]

    col0, col1 = int(c0.min()), int(c1.max())
    row0, row1 = int(r0.min()), int(r1.max())
    mask = _rasterize_window(
        boxes[lo:hi], extent, pixel, width, height, col0, row0,
        col1 - col0 + 1, row1 - row0 + 1, include=keep, chunk=chunk)
    return mask, row0, col0


def rasterize_box_indices(boxes, include, indices, extent, pixel, width, height,
                          chunk=1 << 20):
    """Occupancy of arbitrary ``indices`` in their own pixel-aligned window.

    Same contract as :func:`rasterize_box_range`; the window is the clipped
    bounding box of the selected, included boxes on the global pixel lattice.
    """
    idx = np.asarray(indices, dtype=np.intp).ravel()
    if idx.size == 0:
        return None, 0, 0
    if include is not None:
        idx = idx[np.asarray(include, dtype=bool)[idx]]
        if idx.size == 0:
            return None, 0, 0

    x0, y0, x1, y1 = extent
    min_c0 = min_r0 = None
    max_c1 = max_r1 = None
    for start in range(0, idx.size, chunk):
        b = boxes[idx[start:start + chunk]]
        bx0 = np.minimum(b[:, 0], b[:, 2])
        bx1 = np.maximum(b[:, 0], b[:, 2])
        by0 = np.minimum(b[:, 1], b[:, 3])
        by1 = np.maximum(b[:, 1], b[:, 3])
        bx0 = np.clip(bx0, x0, x1)
        bx1 = np.clip(bx1, x0, x1)
        by0 = np.clip(by0, y0, y1)
        by1 = np.clip(by1, y0, y1)
        live = (bx1 > bx0) & (by1 > by0)
        if not live.any():
            continue
        bx0, bx1, by0, by1 = bx0[live], bx1[live], by0[live], by1[live]
        c0 = np.floor((bx0 - x0) / pixel).astype(np.int32)
        c1 = np.ceil((bx1 - x0) / pixel - 1e-9).astype(np.int32) - 1
        r0 = np.floor((by0 - y0) / pixel).astype(np.int32)
        r1 = np.ceil((by1 - y0) / pixel - 1e-9).astype(np.int32) - 1
        c0 = np.clip(c0, 0, width - 1)
        c1 = np.clip(c1, 0, width - 1)
        r0 = np.clip(r0, 0, height - 1)
        r1 = np.clip(r1, 0, height - 1)
        live = (c1 >= c0) & (r1 >= r0)
        if not live.any():
            continue
        c0, c1, r0, r1 = c0[live], c1[live], r0[live], r1[live]
        lo_c, hi_c = int(c0.min()), int(c1.max())
        lo_r, hi_r = int(r0.min()), int(r1.max())
        min_c0 = lo_c if min_c0 is None else min(min_c0, lo_c)
        max_c1 = hi_c if max_c1 is None else max(max_c1, hi_c)
        min_r0 = lo_r if min_r0 is None else min(min_r0, lo_r)
        max_r1 = hi_r if max_r1 is None else max(max_r1, hi_r)
    if min_c0 is None:
        return None, 0, 0

    col0, row0 = min_c0, min_r0
    win_w, win_h = max_c1 - col0 + 1, max_r1 - row0 + 1
    mask = _rasterize_window(
        boxes, extent, pixel, width, height, col0, row0, win_w, win_h,
        include=None, chunk=chunk, select=idx)
    return mask, row0, col0


def composite_shadow(base_mask, boxes, include, extent, pixel, highlights,
                     chunk=1 << 20):
    """ARGB image of the base silhouette with ordered recolors.

    Highlight entries are either ``(lo, hi, argb)`` box ranges (hierarchy
    slices) or ``(selection, argb)`` arbitrary box selections — an integer
    index array or a boolean mask. Later entries win. A selection covering
    every box recolors the base silhouette directly.
    """
    out = shadow_argb(base_mask)
    if not highlights:
        return out
    height, width = base_mask.shape
    n = len(boxes)
    for layer in highlights:
        if len(layer) == 2:
            selection, argb = layer
            argb = np.uint32(argb)
            if isinstance(selection, slice):
                lo, hi = selection.start or 0, selection.stop if selection.stop is not None else n
            else:
                sel = np.asarray(selection)
                if sel.dtype == bool:
                    sel = np.flatnonzero(sel)
                else:
                    sel = sel.astype(np.intp, copy=False).ravel()
                if sel.size == 0:
                    continue
                if sel.size == n and (include is None or bool(np.all(include))):
                    out[base_mask] = argb
                    continue
                mask, row0, col0 = rasterize_box_indices(
                    boxes, include, sel, extent, pixel, width, height, chunk=chunk)
                if mask is None:
                    continue
                h, w = mask.shape
                out[row0:row0 + h, col0:col0 + w][mask] = argb
                continue
        else:
            lo, hi, argb = layer
            argb = np.uint32(argb)
        if int(lo) == 0 and int(hi) == n:
            out[base_mask] = argb
            continue
        mask, row0, col0 = rasterize_box_range(
            boxes, include, lo, hi, extent, pixel, width, height, chunk=chunk)
        if mask is None:
            continue
        h, w = mask.shape
        out[row0:row0 + h, col0:col0 + w][mask] = argb
    return out


def build_shadow(geom, is_macro, extent, grid_size):
    """Return ``(mask, pixel)`` for every non-macro placed box."""
    pixel, width, height = shadow_grid(extent, grid_size)
    mask = rasterize_boxes(geom, extent, pixel, width, height, include=~is_macro)
    return mask, pixel


def _layer_window(boxes, include, extent, pixel, width, height, layer):
    """Rasterized coverage window for one highlight layer.

    Returns ``(mask, row0, col0, argb)`` or ``None``. Keeping only the window
    avoids allocating a full-raster mask for every layer.
    """
    if len(layer) == 2:
        selection, argb = layer
        if isinstance(selection, slice):
            lo = selection.start or 0
            hi = selection.stop if selection.stop is not None else len(boxes)
            mask, row0, col0 = rasterize_box_range(
                boxes, include, lo, hi, extent, pixel, width, height)
        else:
            sel = np.asarray(selection)
            if sel.dtype == bool:
                sel = np.flatnonzero(sel)
            else:
                sel = sel.astype(np.intp, copy=False).ravel()
            if sel.size == 0:
                return None
            mask, row0, col0 = rasterize_box_indices(
                boxes, include, sel, extent, pixel, width, height)
    else:
        lo, hi, argb = layer
        mask, row0, col0 = rasterize_box_range(
            boxes, include, lo, hi, extent, pixel, width, height)
    if mask is None:
        return None
    return mask, row0, col0, np.uint32(argb)


def _pool2_max(ids):
    """Max-pool a layer-ID array by 2 (ceil-sized output)."""
    h, w = ids.shape
    ph, pw = h + (h & 1), w + (w & 1)
    if ph != h or pw != w:
        padded = np.zeros((ph, pw), dtype=ids.dtype)
        padded[:h, :w] = ids
        ids = padded
    return np.maximum(
        np.maximum(ids[0::2, 0::2], ids[1::2, 0::2]),
        np.maximum(ids[0::2, 1::2], ids[1::2, 1::2]))


def _pool2_coverage(cov, ids, ids_next):
    """Average only the winning layer's coverage; keep covered blocks non-zero."""
    h, w = ids.shape
    ph, pw = h + (h & 1), w + (w & 1)
    if ph != h or pw != w:
        ids_pad = np.zeros((ph, pw), dtype=ids.dtype)
        ids_pad[:h, :w] = ids
        cov_pad = np.zeros((ph, pw), dtype=cov.dtype)
        cov_pad[:h, :w] = cov
    else:
        ids_pad, cov_pad = ids, cov
    total = np.zeros(ids_next.shape, dtype=np.uint16)
    for ir in (0, 1):
        for ic in (0, 1):
            child_ids = ids_pad[ir::2, ic::2]
            child_cov = cov_pad[ir::2, ic::2]
            total += np.where(child_ids == ids_next,
                              child_cov, 0).astype(np.uint16)
    out = np.minimum(255, (total + 2) // 4).astype(np.uint8)
    out[(ids_next > 0) & (out == 0)] = 1
    return out


OVERLAY_ALPHA_FLOOR = 0.60       # any covered pixel is at least this opaque
OVERLAY_COVERAGE_GAMMA = 0.5     # opacity rises as sqrt(coverage)


def pack_coverage(ids, coverage, bits=None):
    """Pack a layer-ID map and its 0..255 coverage into one integer array."""
    if bits is None:
        bits = 8 if int(np.max(ids)) <= 255 else 16
    dtype = np.uint16 if bits == 8 else np.uint32
    return (np.asarray(ids).astype(dtype)
            | (np.asarray(coverage).astype(dtype) << bits))


def split_coverage(packed, bits=None):
    """Return ``(ids, coverage_0_255)`` from a packed overlay array."""
    packed = np.asarray(packed)
    if bits is None:
        bits = 16 if packed.dtype.itemsize >= 4 else 8
    mask = (1 << bits) - 1
    ids = (packed & mask).astype(np.uint16 if bits == 16 else np.uint8)
    cov = (packed >> bits).astype(np.uint8)
    return ids, cov


def coverage_to_argb(packed, palette, bits=None,
                     alpha_floor=OVERLAY_ALPHA_FLOOR,
                     gamma=OVERLAY_COVERAGE_GAMMA):
    """Colour a packed overlay with opacity derived from coverage."""
    ids, cov = split_coverage(packed, bits)
    lut = np.asarray(palette, dtype=np.uint32)
    rgb = lut[ids] & np.uint32(0x00FFFFFF)
    frac = cov.astype(np.float32) / 255.0
    alpha = np.maximum(np.float32(alpha_floor), np.power(frac, gamma))
    alpha = np.clip(alpha, 0.0, 1.0)
    rgb |= (np.rint(alpha * 255.0).astype(np.uint32) << 24)
    rgb[ids == 0] = 0
    return rgb


def _layer_selection_count(n, include, layer):
    if len(layer) == 2:
        selection = layer[0]
        if isinstance(selection, slice):
            lo = max(0, selection.start or 0)
            hi = min(n, selection.stop if selection.stop is not None else n)
            if hi <= lo:
                return 0
            if include is None:
                return hi - lo
            return int(np.count_nonzero(include[lo:hi]))
        sel = np.asarray(selection)
        if sel.dtype == bool:
            if include is None:
                return int(np.count_nonzero(sel))
            return int(np.count_nonzero(sel & include))
        sel = sel.astype(np.intp, copy=False).ravel()
        if sel.size == 0:
            return 0
        sel = sel[(sel >= 0) & (sel < n)]
        if include is None:
            return int(np.unique(sel).size)
        return int(np.count_nonzero(include[sel]))
    lo = max(0, int(layer[0]))
    hi = min(n, int(layer[1]))
    if hi <= lo:
        return 0
    if include is None:
        return hi - lo
    return int(np.count_nonzero(include[lo:hi]))


def _layer_indices(n, include, layer):
    argb = np.uint32(layer[1] if len(layer) == 2 else layer[2])
    if len(layer) == 2:
        selection = layer[0]
        if isinstance(selection, slice):
            lo = max(0, selection.start or 0)
            hi = min(n, selection.stop if selection.stop is not None else n)
            idx = np.arange(lo, hi, dtype=np.int32)
        else:
            sel = np.asarray(selection)
            if sel.dtype == bool:
                idx = np.flatnonzero(sel).astype(np.int32)
            else:
                sel = sel.astype(np.intp, copy=False).ravel()
                sel = sel[(sel >= 0) & (sel < n)]
                idx = np.unique(sel).astype(np.int32)
    else:
        lo = max(0, int(layer[0]))
        hi = min(n, int(layer[1]))
        idx = np.arange(lo, hi, dtype=np.int32)
    if include is not None and idx.size:
        idx = idx[include[idx]]
    return idx, argb


def build_sparse_highlights(boxes, include, layers, max_boxes=SPARSE_MAX_BOXES):
    """Compact ordered ``[(boxes, argb), ...]`` payload, or None if too dense.

    Later layers win overlapping boxes, matching the raster path. ``None`` tells
    the caller to use the coverage pyramid when the selection exceeds
    ``max_boxes``; an empty configuration returns ``[]``.
    """
    n = len(boxes)
    include_arr = None if include is None else np.asarray(include, dtype=bool)
    total = 0
    for layer in layers:
        total += _layer_selection_count(n, include_arr, layer)
        if total > int(max_boxes):
            return None
    if total == 0:
        return []
    parts = []
    lid_parts = []
    argbs = []
    for layer in layers:
        idx, argb = _layer_indices(n, include_arr, layer)
        if idx.size == 0:
            continue
        lid = len(argbs)
        argbs.append(argb)
        parts.append(idx)
        lid_parts.append(np.full(idx.size, lid, dtype=np.int32))
    if not parts:
        return []
    all_idx = np.concatenate(parts)
    all_lid = np.concatenate(lid_parts)
    order = np.lexsort((all_lid, all_idx))
    idx_sorted = all_idx[order]
    lid_sorted = all_lid[order]
    last = np.ones(idx_sorted.size, dtype=bool)
    last[:-1] = idx_sorted[1:] != idx_sorted[:-1]
    final_idx = idx_sorted[last]
    final_lid = lid_sorted[last]
    groups = []
    for lid, argb in enumerate(argbs):
        mask = final_lid == lid
        if mask.any():
            sub = np.ascontiguousarray(boxes[final_idx[mask]], dtype=np.float32)
            groups.append((sub, int(argb)))
    return groups


def build_highlight_coverage(boxes, include, extent, pixel, width, height,
                             layers, chunk=1 << 20):
    """Return ``(levels, palette)`` for ordered highlight layers.

    ``levels`` is ``[(level_pixel, packed), ...]``. Each pixel packs the
    highest-priority layer ID and that layer's highlighted coverage fraction
    in its block. Coarser levels average only the winning layer's coverage,
    so dense lower layers cannot saturate a sparse upper layer and an isolated
    mark keeps non-zero coverage. Only one 2-byte (or 4-byte fallback for >255
    layers) integer per pixel per level is retained.
    """
    id_bits = 8 if len(layers) <= 255 else 16
    id_dtype = np.uint8 if id_bits == 8 else np.uint16
    ids = np.zeros((int(height), int(width)), dtype=id_dtype)
    cov = np.zeros((int(height), int(width)), dtype=np.uint8)
    palette = [np.uint32(0)]
    has_any = False
    for layer in layers:
        window = _layer_window(
            boxes, include, extent, pixel, width, height, layer)
        if window is None:
            continue
        mask, row0, col0, argb = window
        if not mask.any():
            continue
        palette.append(argb)
        lid = len(palette) - 1
        h, w = mask.shape
        ids[row0:row0 + h, col0:col0 + w][mask] = lid
        cov[row0:row0 + h, col0:col0 + w][mask] = 255
        has_any = True
    if not has_any:
        return [], []
    levels = []
    level_pixel = float(pixel)
    while True:
        levels.append((level_pixel, pack_coverage(ids, cov, id_bits)))
        if max(ids.shape) <= 1:
            break
        ids_next = _pool2_max(ids)
        cov = _pool2_coverage(cov, ids, ids_next)
        ids = ids_next
        level_pixel *= 2.0
    return levels, np.asarray(palette, dtype=np.uint32)


def build_class_masks(geom, is_macro, is_phys_only, extent, grid_size):
    """Return ``({"standard": mask, "physical": mask}, pixel)``.

    Macros stay vector overlays. The two raster classes are disjoint, and their
    union is the existing non-macro shadow.
    """
    pixel, width, height = shadow_grid(extent, grid_size)
    macro = np.asarray(is_macro, dtype=bool)
    phys = np.asarray(is_phys_only, dtype=bool) & ~macro
    standard = rasterize_boxes(
        geom, extent, pixel, width, height, include=~macro & ~phys)
    physical = rasterize_boxes(
        geom, extent, pixel, width, height, include=phys)
    return {"standard": standard, "physical": physical}, pixel


def shadow_argb(mask):
    """Pack the mask into ARGB32 pixels; outside the silhouette stays transparent."""
    out = np.zeros(mask.shape, dtype=np.uint32)
    out[mask] = SHADOW_ARGB
    return out
