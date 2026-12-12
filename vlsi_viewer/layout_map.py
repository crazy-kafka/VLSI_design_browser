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


def shadow_grid(extent, grid_size, max_side=SHADOW_MAX_SIDE):
    """Return ``(pixel, width, height)``: 4x the heat grid, capped per side."""
    x0, y0, x1, y1 = extent
    ex, ey = x1 - x0, y1 - y0
    pixel = max(grid_size / SHADOW_OVERSAMPLE, max(ex, ey) / max_side)
    width = max(1, int(np.ceil(ex / pixel - 1e-9)))
    height = max(1, int(np.ceil(ey / pixel - 1e-9)))
    return float(pixel), width, height


def _rasterize_window(boxes, extent, pixel, width, height, col0, row0,
                      win_width, win_height, include=None, chunk=1 << 20):
    """Occupancy restricted to a pixel window, using the global lattice indices.

    Box→pixel mapping uses the same float32 array arithmetic as the full
    rasterizer; only the accumulation is offset into the window. A range raster
    is therefore exactly the corresponding window of a full raster, including
    at float32 pixel boundaries.
    """
    x0, y0, x1, y1 = extent
    w1, h1 = win_width + 1, win_height + 1
    acc = np.zeros(h1 * w1, dtype=np.int64)

    n = len(boxes)
    for start in range(0, n, chunk):
        b = boxes[start:start + chunk]
        if include is not None:
            b = b[include[start:start + chunk]]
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


def composite_shadow(base_mask, boxes, include, extent, pixel, highlights,
                     chunk=1 << 20):
    """ARGB image of the base silhouette with ordered hierarchy recolors.

    ``highlights`` is an iterable of ``(lo, hi, argb)`` box slices; later
    entries win. A highlight covering every box recolors the base silhouette
    directly, so a top-level highlight costs no extra rasterization.
    """
    out = shadow_argb(base_mask)
    if not highlights:
        return out
    height, width = base_mask.shape
    n = len(boxes)
    for lo, hi, argb in highlights:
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


def shadow_argb(mask):
    """Pack the mask into ARGB32 pixels; outside the silhouette stays transparent."""
    out = np.zeros(mask.shape, dtype=np.uint32)
    out[mask] = SHADOW_ARGB
    return out
