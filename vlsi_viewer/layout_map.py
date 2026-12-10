"""Standard-cell silhouette rasterizer for the physical layout map.

Pure NumPy: no Qt here. ``build_physical`` builds the mask once, before the
window exists; ``LayoutView`` turns it into a QImage/QPixmap when the Layout
map is displayed.
"""
import numpy as np

SHADOW_OVERSAMPLE = 8
SHADOW_MAX_SIDE = 2048
SHADOW_RGB = (0xB3, 0x9D, 0xDB)   # ICC2-style lavender standard cells
SHADOW_ARGB = 0xFF000000 | (SHADOW_RGB[0] << 16) | (SHADOW_RGB[1] << 8) | SHADOW_RGB[2]


def shadow_grid(extent, grid_size, max_side=SHADOW_MAX_SIDE):
    """Return ``(pixel, width, height)``: 4x the heat grid, capped per side."""
    x0, y0, x1, y1 = extent
    ex, ey = x1 - x0, y1 - y0
    pixel = max(grid_size / SHADOW_OVERSAMPLE, max(ex, ey) / max_side)
    width = max(1, int(np.ceil(ex / pixel - 1e-9)))
    height = max(1, int(np.ceil(ey / pixel - 1e-9)))
    return float(pixel), width, height


def rasterize_boxes(boxes, extent, pixel, width, height, include=None, chunk=1 << 20):
    """Binary ``(height, width)`` occupancy; row 0 is physical y0 (bottom-up).

    A difference array accumulated with one ``bincount`` per corner makes this
    O(N) regardless of box size, which is what keeps the 13.7M-cell case
    affordable. ``include`` is applied per chunk, so no full non-macro copy of
    the box array is made.
    """
    x0, y0, x1, y1 = extent
    w1, h1 = width + 1, height + 1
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

        base0 = r0.astype(np.int64) * w1
        base1 = (r1.astype(np.int64) + 1) * w1
        acc += np.bincount(base0 + c0, minlength=acc.size)
        acc -= np.bincount(base0 + (c1 + 1), minlength=acc.size)
        acc -= np.bincount(base1 + c0, minlength=acc.size)
        acc += np.bincount(base1 + (c1 + 1), minlength=acc.size)

    diff = acc.reshape(h1, w1)
    np.cumsum(diff, axis=1, out=diff)
    np.cumsum(diff, axis=0, out=diff)
    return diff[:height, :width] > 0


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
