"""Custom paint-only scene items for the Layout map.

Neither item creates per-cell Qt objects: ``MipOverlayItem`` draws a pooled
highlight pyramid, and ``CellDetailItem`` paints only the cells inside the
current viewport when the zoom makes individual cells readable.
"""
import numpy as np
from PyQt5.QtCore import QRectF, Qt
from PyQt5.QtGui import QBrush, QColor, QImage, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import QGraphicsItem, QGraphicsPixmapItem

from .instances import typical_cell_short_side
from .layout_map import SHADOW_RGB, SPARSE_MARKER_PX, coverage_to_argb

OVERLAY_TARGET_PX = 1.0          # one mip pixel ~ one screen pixel (no enlargement)
OVERLAY_MAX_FULL_PIXELS = 4_000_000  # convert a viewport crop above this size
DETAIL_MAX_CELLS = 12_000        # mid-tier budget: 12k cells p95 ~14 ms
DETAIL_MIN_PX = 8.0              # earlier cell-readable zoom (benchmark-selected)
DETAIL_CLOSE_PX = 18.0           # close tier restores crisp instance outlines


def _argb_to_qcolor(argb):
    argb = int(argb)
    return QColor((argb >> 16) & 0xFF, (argb >> 8) & 0xFF, argb & 0xFF)


def _in_sorted(values, cand):
    """Membership of ``cand`` in a sorted unique array without np.isin."""
    if values.size == 0:
        return np.zeros(cand.shape, dtype=bool)
    pos = np.searchsorted(values, cand)
    np.minimum(pos, values.size - 1, out=pos)
    return values[pos] == cand


def _image_from_argb(argb):
    height, width = argb.shape
    buf = np.ascontiguousarray(argb, dtype=np.uint32)
    img = QImage(buf.data, width, height, width * 4,
                 QImage.Format_ARGB32).mirrored(False, True)
    return QPixmap.fromImage(img)


class MipOverlayItem(QGraphicsPixmapItem):
    """Draw the pooled highlight image closest to the current screen scale."""

    def __init__(self, extent, z=4.0, target_px=OVERLAY_TARGET_PX, parent=None):
        super().__init__(parent)
        self._extent = tuple(float(v) for v in extent)
        self._target_px = float(target_px)
        self._levels = []          # [(level_pixel, id_array)]
        self._palette = np.zeros(1, dtype=np.uint32)
        self._pixmaps = {}         # crop key -> QPixmap
        self._level_index = None
        self._last_scale = 1.0
        self._last_view_rect = None
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setZValue(z)
        self.setTransformationMode(Qt.FastTransformation)
        self.setOffset(0, 0)
        self.hide()

    @property
    def level_index(self):
        return self._level_index

    @property
    def level_pixel(self):
        if self._level_index is None:
            return None
        return self._levels[self._level_index][0]

    def set_highlight_data(self, levels, palette):
        """Install ``[(level_pixel, ids)]`` and the palette; caller refreshes."""
        self._levels = [(float(pixel), ids) for pixel, ids in levels]
        self._palette = np.asarray(palette, dtype=np.uint32)
        self._pixmaps = {}
        self._level_index = None
        if not self._levels:
            self.clear_levels()

    def clear_levels(self):
        self._levels = []
        self._palette = np.zeros(1, dtype=np.uint32)
        self._pixmaps = {}
        self._level_index = None
        super().setPixmap(QPixmap())
        self.hide()

    def _pixmap_for(self, key, packed):
        """Convert/cache the coverage crop only when this view key is new."""
        pixmap = self._pixmaps.get(key)
        if pixmap is None:
            if len(self._pixmaps) >= 8:
                self._pixmaps.clear()
            pixmap = _image_from_argb(
                coverage_to_argb(packed, self._palette))
            self._pixmaps[key] = pixmap
        return pixmap

    def source_image(self):
        """The full-resolution overlay as a QImage (used by tests/inspection)."""
        if not self._levels:
            return QImage()
        argb = coverage_to_argb(self._levels[0][1], self._palette)
        return _image_from_argb(argb).toImage()

    def update_level(self, scale, view_rect=None):
        """Pick the level nearest the screen target; crop large levels to view."""
        self._last_scale = float(scale)
        self._last_view_rect = view_rect
        if not self._levels:
            return
        idx = min(range(len(self._levels)),
                  key=lambda i: abs(self._levels[i][0] * self._last_scale
                                    - self._target_px))
        ids = self._levels[idx][1]
        pixel = self._levels[idx][0]
        x0e, y0e, _x1e, y1e = self._extent
        height, width = ids.shape
        if ids.size > OVERLAY_MAX_FULL_PIXELS:
            if view_rect is None:
                self.hide()
                return
            rx0, ry0, rx1, ry1 = view_rect
            c0 = max(0, min(width, int(np.floor((rx0 - x0e) / pixel))))
            c1 = max(0, min(width, int(np.ceil((rx1 - x0e) / pixel))))
            r0 = max(0, min(height, int(np.floor((ry0 - y0e) / pixel))))
            r1 = max(0, min(height, int(np.ceil((ry1 - y0e) / pixel))))
            if c1 > c0 and r1 > r0:
                crop = ids[r0:r1, c0:c1]
                key = (idx, r0, r1, c0, c1)
                self.setPixmap(self._pixmap_for(key, crop))
                self.setPos(x0e + c0 * pixel, y1e - r1 * pixel)
                self.setScale(pixel)
                self._level_index = idx
                self.show()
                return
            self.hide()
            return
        key = (idx, None)
        self.setPixmap(self._pixmap_for(key, ids))
        self.setPos(x0e, y1e - height * pixel)
        self.setScale(pixel)
        self._level_index = idx
        self.show()


class MarkerOverlayItem(QGraphicsItem):
    """Paint sparse highlights as crisp device-space markers or true boxes."""

    def __init__(self, extent, marker_px=SPARSE_MARKER_PX, z=4.0, parent=None):
        super().__init__(parent)
        self._extent = tuple(float(v) for v in extent)
        self._marker_px = float(marker_px)
        self._groups = []          # [(boxes (N,4) float32, argb int)]
        self._scale = 1.0
        self._view_rect = None
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setZValue(z)
        self.hide()

    @property
    def groups(self):
        return list(self._groups)

    def boundingRect(self):
        x0, y0, x1, y1 = self._extent
        return QRectF(x0, y0, max(1e-9, x1 - x0), max(1e-9, y1 - y0))

    def set_highlight_data(self, groups):
        """Install ordered ``[(boxes, argb), ...]``; caller refreshes visibility."""
        out = []
        for boxes, argb in groups or ():
            arr = np.asarray(boxes, dtype=np.float32)
            if arr.ndim == 2 and arr.shape[1] == 4 and len(arr):
                out.append((arr, int(argb)))
        self._groups = out
        if not self._groups:
            self.clear_levels()
        else:
            self.update()

    def clear_levels(self):
        self._groups = []
        self._scale = 1.0
        self._view_rect = None
        self.hide()

    def update_level(self, scale, view_rect=None):
        self._scale = float(scale)
        self._view_rect = view_rect
        self.update()

    def _visible_physical_rect(self, painter):
        if self._view_rect is not None:
            return self._view_rect
        try:
            inv, ok = painter.worldTransform().inverted()
            rect = (inv.mapRect(QRectF(painter.viewport())) if ok
                    else QRectF())
        except Exception:
            rect = QRectF()
        x0, y0, x1, y1 = self._extent
        sx0 = max(x0, rect.left())
        sx1 = min(x1, rect.right())
        sy0 = max(y0, rect.top())
        sy1 = min(y1, rect.bottom())
        if sx1 <= sx0 or sy1 <= sy0:
            return None
        return sx0, y0 + y1 - sy1, sx1, y0 + y1 - sy0

    def paint(self, painter, option, widget=None):
        if not self._groups:
            return
        rect = self._visible_physical_rect(painter)
        if rect is None:
            return
        rx0, ry0, rx1, ry1 = rect
        scale = self._scale
        if scale <= 0:
            try:
                scale = abs(painter.worldTransform().m11())
            except Exception:
                scale = 1.0
        marker_scene = self._marker_px / max(float(scale), 1e-9)
        x0e, y0e, _x1e, y1e = self._extent
        topbase = y0e + y1e
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setPen(Qt.NoPen)
        for boxes, argb in self._groups:
            bx0 = np.minimum(boxes[:, 0], boxes[:, 2])
            bx1 = np.maximum(boxes[:, 0], boxes[:, 2])
            by0 = np.minimum(boxes[:, 1], boxes[:, 3])
            by1 = np.maximum(boxes[:, 1], boxes[:, 3])
            hit = ((bx1 > rx0) & (bx0 < rx1)
                   & (by1 > ry0) & (by0 < ry1))
            if not hit.any():
                continue
            x0s, x1s = bx0[hit], bx1[hit]
            y0s, y1s = by0[hit], by1[hit]
            w = np.maximum(x1s - x0s, marker_scene)
            h = np.maximum(y1s - y0s, marker_scene)
            cx = (x0s + x1s) * 0.5
            cy = (y0s + y1s) * 0.5
            sx = cx - w * 0.5
            sy = topbase - cy - h * 0.5
            rects = [QRectF(float(a), float(b), float(c), float(d))
                     for a, b, c, d in zip(sx, sy, w, h)]
            painter.setBrush(QBrush(_argb_to_qcolor(argb)))
            painter.drawRects(rects)
        painter.restore()


class CellDetailItem(QGraphicsItem):
    """Paint visible cells as batched rectangles at detail zoom."""

    def __init__(self, physical, index, max_cells=DETAIL_MAX_CELLS, z=2.0,
                 parent=None):
        super().__init__(parent)
        self._physical = physical
        self._index = index
        self._extent = tuple(float(v) for v in physical.extent)
        self._max_cells = int(max_cells)
        self._visible_mask = None
        self._highlight_layers = []
        self._selection = np.empty(0, dtype=np.int32)
        self._hovered = np.empty(0, dtype=np.int32)
        self._enabled = True
        self._last_drawn = 0
        self.setZValue(z)
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setFlag(QGraphicsItem.ItemUsesExtendedStyleOption, True)
        self.hide()

    @property
    def last_drawn(self):
        return self._last_drawn

    def boundingRect(self):
        x0, y0, x1, y1 = self._extent
        return QRectF(x0, y0, max(1e-9, x1 - x0), max(1e-9, y1 - y0))

    def set_enabled(self, enabled):
        self._enabled = bool(enabled)
        if not self._enabled:
            self._last_drawn = 0
            self.hide()

    def set_index(self, index):
        self._index = index

    def set_visible_mask(self, mask):
        self._visible_mask = mask

    def set_highlights(self, layers):
        self._highlight_layers = list(layers or [])

    def set_selection(self, indices):
        self._selection = np.asarray(
            [] if indices is None else indices, dtype=np.int32)

    def set_hovered(self, indices):
        self._hovered = np.asarray(
            [] if indices is None else indices, dtype=np.int32)

    def _visible_physical_rect(self, painter, option):
        try:
            inv, ok = painter.worldTransform().inverted()
            rect = (inv.mapRect(QRectF(painter.viewport())) if ok
                    else QRectF(option.rect))
        except Exception:
            rect = QRectF(option.rect)
        x0, y0, x1, y1 = self._extent
        sx0 = max(x0, rect.left())
        sx1 = min(x1, rect.right())
        sy0 = max(y0, rect.top())
        sy1 = min(y1, rect.bottom())
        if sx1 <= sx0 or sy1 <= sy0:
            return None
        return sx0, y0 + y1 - sy1, sx1, y0 + y1 - sy0

    def _layer_colors(self, cand):
        colors = np.zeros(len(cand), dtype=np.uint32)
        for layer in self._highlight_layers:
            if len(layer) == 2:
                selection, argb = layer
                if isinstance(selection, slice):
                    lo = selection.start or 0
                    hi = (selection.stop if selection.stop is not None
                          else len(self._physical._geom))
                    inside = (cand >= lo) & (cand < hi)
                else:
                    sel = np.asarray(selection)
                    if sel.dtype == bool:
                        inside = sel[cand]
                    else:
                        sel = np.unique(sel)
                        inside = _in_sorted(sel, cand)
            else:
                lo, hi, argb = layer
                inside = (cand >= int(lo)) & (cand < int(hi))
            colors[inside] = np.uint32(argb)
        return colors

    def _rects(self, geom, inset=0.0):
        """Convert an (n, 4) box array to scene QRectFs in one Python pass."""
        _dx0, dy0, _dx1, dy1 = self._extent
        topbase = dy0 + dy1
        x0s = geom[:, 0].tolist()
        y0s = geom[:, 1].tolist()
        x1s = geom[:, 2].tolist()
        y1s = geom[:, 3].tolist()
        if not inset:
            return [QRectF(x0, topbase - y1, x1 - x0, y1 - y0)
                    for x0, y0, x1, y1 in zip(x0s, y0s, x1s, y1s)]
        return [QRectF(x0 + inset, topbase - y1 + inset,
                       max(0.0, x1 - x0 - 2.0 * inset),
                       max(0.0, y1 - y0 - 2.0 * inset))
                for x0, y0, x1, y1 in zip(x0s, y0s, x1s, y1s)]

    def paint(self, painter, option, widget=None):
        self._last_drawn = 0
        if not self._enabled or self._index is None:
            return
        rect = self._visible_physical_rect(painter, option)
        if rect is None:
            return
        rx0, ry0, rx1, ry1 = rect
        cand = self._index.rect(rx0, ry0, rx1, ry1)
        if cand.size and self._visible_mask is not None:
            cand = cand[self._visible_mask[cand]]
        if cand.size == 0:
            return
        if cand.size > self._max_cells:
            # Budget fallback: leave the cached raster visible for this frame.
            return

        geom = self._physical._geom[cand]
        if self._highlight_layers:
            colors = self._layer_colors(cand)
        else:
            colors = None
        sel_mask = (_in_sorted(self._selection, cand)
                    if len(self._selection) else None)
        hov_mask = (_in_sorted(self._hovered, cand)
                    if len(self._hovered) else None)

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, False)
        edge = QColor(0x34, 0x3D, 0x46, 220)
        edge_pen = QPen(edge, 0)
        edge_pen.setCosmetic(True)
        scale = abs(painter.worldTransform().m11()) or 1.0
        short = typical_cell_short_side(self._physical)
        close = short <= 0 or short * scale >= DETAIL_CLOSE_PX
        inset = 0.0 if close else 0.5 / max(scale, 1e-9)
        fill_pen = edge_pen if close else Qt.NoPen
        if colors is None or not colors.any():
            painter.setPen(fill_pen)
            painter.setBrush(QBrush(QColor(*SHADOW_RGB)))
            painter.drawRects(self._rects(geom, inset))
        else:
            plain = colors == 0
            if plain.any():
                painter.setPen(fill_pen)
                painter.setBrush(QBrush(QColor(*SHADOW_RGB)))
                painter.drawRects(self._rects(geom[plain], inset))
            for argb in np.unique(colors[~plain]):
                color = _argb_to_qcolor(argb)
                # Mid tier separates via a 1 px inset gap; close tier keeps
                # the neutral instance outline (the overview stays rimless).
                painter.setPen(fill_pen)
                painter.setBrush(QBrush(color))
                painter.drawRects(self._rects(geom[colors == argb], inset))
        if sel_mask is not None and sel_mask.any():
            pen = QPen(QColor(0x00, 0xE5, 0xFF), 2)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRects(self._rects(geom[sel_mask]))
        if hov_mask is not None and hov_mask.any():
            pen = QPen(QColor(0xFF, 0xFF, 0xFF), 2)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRects(self._rects(geom[hov_mask]))
        painter.restore()
        self._last_drawn = int(cand.size)
