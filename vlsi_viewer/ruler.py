"""Measurement ruler overlay for the layout scene.

``RulerTool`` is a plain state machine. It receives scene-space points (microns,
already Y-flipped by :class:`~vlsi_viewer.ui_layout.LayoutView`) and owns the
graphics items of the draft and of every completed ruler. It has no signals:
the view feeds it clicks and mouse moves.
"""
import math

from PyQt5.QtCore import QLineF, QPointF, QRectF, Qt
from PyQt5.QtGui import QBrush, QColor, QFont, QPainterPath, QPen
from PyQt5.QtWidgets import (
    QGraphicsEllipseItem, QGraphicsItem, QGraphicsLineItem, QGraphicsPathItem,
    QGraphicsScene, QGraphicsSimpleTextItem,
)

RULER_COLOR = QColor(0xFF, 0xD4, 0x00)   # the app's existing yellow overlay colour
RULER_PRESET_COLORS = [
    "#ffd400", "#00e5ff", "#ff4dd2", "#ff8c1a",
    "#39d353", "#ffffff", "#4d8dff", "#ff4d4d",
]
SNAP_PIXELS = 8                          # screen-pixel snap radius for Manhattan rulers
_Z_RULER = 40                            # above selection (30)
_Z_LABEL = 41
MODES = (("manhattan", "Manhattan"), ("euclidean", "Euclidean"), ("circle", "Circle"))


def _fmt(value):
    """Three decimal places, fixed notation, no unit."""
    return f"{abs(value):.3f}"


def _nice_step(length, target=10):
    """Rounded 1-2-5 x 10**n step; 0 for a non-positive length."""
    if length <= 0:
        return 0.0
    raw = length / target
    base = 10.0 ** math.floor(math.log10(raw))
    frac = raw / base
    mult = 1.0 if frac < 1.5 else 2.0 if frac < 3.0 else 5.0 if frac < 7.0 else 10.0
    return mult * base


def _interior_multiples(length, step):
    """1*step, 2*step, ... strictly inside (0, length)."""
    if length <= 0 or step <= 0:
        return ()
    count = int(math.ceil(length / step - 1e-9)) - 1
    return [k * step for k in range(1, count + 1)]


_TICK_FRAC = 0.15   # minor tick full length, as a fraction of the nice step
_CAP_FRAC = 0.30    # end cap full length (2x the minor tick)


def _segments_path(segments):
    path = QPainterPath()
    for (x1, y1), (x2, y2) in segments:
        path.moveTo(x1, y1)
        path.lineTo(x2, y2)
    return path


def _manhattan_ticks(ax, ay, bx, by):
    """Ticks on both legs; stronger caps perpendicular to the first/last leg."""
    dx, dy = bx - ax, by - ay
    step = _nice_step(max(abs(dx), abs(dy)))
    if step <= 0:
        return QPainterPath()
    half_tick = _TICK_FRAC * step / 2
    half_cap = _CAP_FRAC * step / 2
    segments = []

    sx = 1.0 if dx >= 0 else -1.0
    for m in _interior_multiples(abs(dx), step):
        x = ax + sx * m
        segments.append(((x, ay - half_tick), (x, ay + half_tick)))

    sy = 1.0 if dy >= 0 else -1.0
    for m in _interior_multiples(abs(dy), step):
        y = ay + sy * m
        segments.append(((bx - half_tick, y), (bx + half_tick, y)))

    if abs(dx) > 0:
        segments.append(((ax, ay - half_cap), (ax, ay + half_cap)))
    elif abs(dy) > 0:
        segments.append(((ax - half_cap, ay), (ax + half_cap, ay)))
    if abs(dy) > 0:
        segments.append(((bx - half_cap, by), (bx + half_cap, by)))
    elif abs(dx) > 0:
        segments.append(((bx, by - half_cap), (bx, by + half_cap)))

    return _segments_path(segments)


def _euclidean_ticks(ax, ay, bx, by):
    length = QLineF(ax, ay, bx, by).length()
    step = _nice_step(length)
    if step <= 0:
        return QPainterPath()
    ux, uy = (bx - ax) / length, (by - ay) / length
    nx, ny = -uy, ux
    half_tick = _TICK_FRAC * step / 2
    half_cap = _CAP_FRAC * step / 2
    segments = []
    for m in _interior_multiples(length, step):
        cx, cy = ax + ux * m, ay + uy * m
        segments.append(((cx - nx * half_tick, cy - ny * half_tick),
                         (cx + nx * half_tick, cy + ny * half_tick)))
    segments.append(((ax - nx * half_cap, ay - ny * half_cap),
                     (ax + nx * half_cap, ay + ny * half_cap)))
    segments.append(((bx - nx * half_cap, by - ny * half_cap),
                     (bx + nx * half_cap, by + ny * half_cap)))
    return _segments_path(segments)


class RulerTool:
    """Click-move-click ruler: first click anchors, the second finalizes."""

    def __init__(self, scene: QGraphicsScene):
        self._scene = scene
        self._active = False
        self._mode = MODES[0][0]
        self._anchor = None
        self._draft = []
        self._completed = []   # one list of items per finished ruler
        self._color = QColor(RULER_COLOR)
        self._snap_vertical = ()     # scene-space edges: (x, y0, y1)
        self._snap_horizontal = ()   # scene-space edges: (y, x0, x1)
        self._snap_marker = None

    @property
    def active(self):
        return self._active

    @property
    def color(self):
        return QColor(self._color)

    def set_color(self, color):
        """Set the live ruler colour, recolouring completed rulers and the draft."""
        color = QColor(color)
        if not color.isValid():
            return False
        color.setAlpha(255)
        if color == self._color:
            return True
        self._color = color
        for group in self._completed:
            self._apply_color(group)
        if self._draft:
            self._apply_color(self._draft)
        if self._snap_marker is not None:
            pen = self._snap_marker.pen()
            pen.setColor(self._color)
            self._snap_marker.setPen(pen)
        return True

    def _apply_color(self, items):
        for item in items:
            if isinstance(item, QGraphicsSimpleTextItem):
                item.setBrush(self._color)
            else:
                pen = item.pen()
                pen.setColor(self._color)
                item.setPen(pen)

    def set_snap_edges(self, vertical, horizontal):
        """Set scene-space border edges used by Manhattan snapping."""
        self._snap_vertical = tuple(
            (float(x), min(float(y0), float(y1)), max(float(y0), float(y1)))
            for x, y0, y1 in vertical)
        self._snap_horizontal = tuple(
            (float(y), min(float(x0), float(x1)), max(float(x0), float(x1)))
            for y, x0, x1 in horizontal)

    def snap_point(self, pt, tolerance):
        """Snap a Manhattan point to nearby vertical/horizontal border edges.

        X and Y are handled independently; a corner within tolerance of both
        edges snaps both coordinates. Returns ``(QPointF, snapped)``.
        """
        pt = QPointF(pt)
        tol = float(tolerance)
        if (self._mode != "manhattan" or tol <= 0.0
                or (not self._snap_vertical and not self._snap_horizontal)):
            return QPointF(pt), False
        x, y = pt.x(), pt.y()
        snap_x, best_dx = None, None
        for ex, lo, hi in self._snap_vertical:
            if y < lo - tol or y > hi + tol:
                continue
            dx = abs(x - ex)
            if dx <= tol and (best_dx is None or dx < best_dx):
                snap_x, best_dx = ex, dx
        snap_y, best_dy = None, None
        for ey, lo, hi in self._snap_horizontal:
            if x < lo - tol or x > hi + tol:
                continue
            dy = abs(y - ey)
            if dy <= tol and (best_dy is None or dy < best_dy):
                snap_y, best_dy = ey, dy
        if snap_x is None and snap_y is None:
            return QPointF(pt), False
        return QPointF(snap_x if snap_x is not None else x,
                       snap_y if snap_y is not None else y), True

    def _ensure_snap_marker(self):
        if self._snap_marker is None:
            marker = QGraphicsEllipseItem(-5.0, -5.0, 10.0, 10.0)
            pen = QPen(self._color, 2)
            pen.setCosmetic(True)
            marker.setPen(pen)
            marker.setBrush(QBrush(Qt.NoBrush))
            marker.setFlag(QGraphicsItem.ItemIgnoresTransformations, True)
            marker.setZValue(_Z_LABEL + 1)
            marker.setAcceptedMouseButtons(Qt.NoButton)
            marker.setVisible(False)
            self._scene.addItem(marker)
            self._snap_marker = marker
        return self._snap_marker

    def _show_snap(self, pt, snapped):
        marker = self._ensure_snap_marker()
        if snapped and self._mode == "manhattan":
            marker.setPos(pt)
            marker.setVisible(True)
        else:
            marker.setVisible(False)

    def _hide_snap(self):
        if self._snap_marker is not None:
            self._snap_marker.setVisible(False)

    def set_active(self, active):
        if active == self._active:
            return
        self._active = active
        if not active:
            self.clear()

    def set_mode(self, mode):
        """Switch rulers; a draft under the old mode is discarded."""
        if mode == self._mode:
            return
        self._cancel_draft()
        self._mode = mode

    def on_click(self, pt, snap_tolerance=0.0):
        if not self._active:
            return
        pt = QPointF(pt)
        snapped = False
        if self._mode == "manhattan" and snap_tolerance > 0.0:
            pt, snapped = self.snap_point(pt, snap_tolerance)
        if self._anchor is None:
            self._anchor = pt
            self._draft = self._create_draft()
            self._update_draft(self._anchor)
            self._show_snap(self._anchor, snapped)
            return
        self._update_draft(pt)
        self._completed.append(self._draft)
        self._draft = []
        self._anchor = None
        self._hide_snap()

    def on_move(self, pt, snap_tolerance=0.0):
        if not self._active or self._anchor is None:
            return
        pt = QPointF(pt)
        snapped = False
        if self._mode == "manhattan" and snap_tolerance > 0.0:
            pt, snapped = self.snap_point(pt, snap_tolerance)
        self._update_draft(pt)
        self._show_snap(pt, snapped)

    def clear(self):
        """Remove the draft and every completed ruler; stay active."""
        self._cancel_draft()
        for group in self._completed:
            self._remove(group)
        self._completed = []
        self._hide_snap()

    # -- items ---------------------------------------------------------
    def _create_draft(self):
        ticks = QGraphicsPathItem()
        if self._mode == "manhattan":
            geom = QGraphicsPathItem()
            labels = [self._label(), self._label(), self._label()]
        elif self._mode == "euclidean":
            geom = QGraphicsLineItem()
            labels = [self._label()]
        else:
            geom = QGraphicsEllipseItem()
            labels = [self._label()]
        items = [self._geometry(geom), self._geometry(ticks)]
        if self._mode == "circle":
            items.append(self._geometry(QGraphicsLineItem()))   # radius line
        return items + labels

    def _update_draft(self, pt):
        ax, ay = self._anchor.x(), self._anchor.y()
        bx, by = pt.x(), pt.y()

        if self._mode == "manhattan":
            path, ticks, lx, ly, total = self._draft
            qpath = QPainterPath(QPointF(ax, ay))
            qpath.lineTo(bx, ay)
            qpath.lineTo(bx, by)
            path.setPath(qpath)
            ticks.setPath(_manhattan_ticks(ax, ay, bx, by))
            lx.setText(f"ΔX = {_fmt(abs(bx - ax))}")
            lx.setPos((ax + bx) / 2, ay)
            ly.setText(f"ΔY = {_fmt(abs(by - ay))}")
            ly.setPos(bx, (ay + by) / 2)
            total.setText(f"total = {_fmt(abs(bx - ax) + abs(by - ay))}")
            total.setPos(bx, by)
        elif self._mode == "euclidean":
            line, ticks, label = self._draft
            line.setLine(ax, ay, bx, by)
            ticks.setPath(_euclidean_ticks(ax, ay, bx, by))
            label.setText(f"d = {_fmt(QLineF(self._anchor, pt).length())}")
            label.setPos((ax + bx) / 2, (ay + by) / 2)
        else:
            ellipse, ticks, radius_line, label = self._draft
            r = QLineF(self._anchor, pt).length()
            ellipse.setRect(QRectF(ax - r, ay - r, 2 * r, 2 * r))
            radius_line.setLine(ax, ay, bx, by)
            ticks.setPath(_euclidean_ticks(ax, ay, bx, by))
            label.setText(f"r = {_fmt(r)}")
            label.setPos((ax + bx) / 2, (ay + by) / 2)

    def _geometry(self, item):
        pen = QPen(self._color, 2)
        pen.setCosmetic(True)
        item.setPen(pen)
        item.setZValue(_Z_RULER)
        item.setAcceptedMouseButtons(Qt.NoButton)
        self._scene.addItem(item)
        return item

    def _label(self, text=""):
        item = QGraphicsSimpleTextItem(text)
        font = QFont()
        font.setPointSize(9)
        font.setBold(True)
        item.setFont(font)
        item.setBrush(self._color)
        item.setFlag(QGraphicsItem.ItemIgnoresTransformations, True)
        item.setZValue(_Z_LABEL)
        item.setAcceptedMouseButtons(Qt.NoButton)
        self._scene.addItem(item)
        return item

    # -- helpers -------------------------------------------------------
    def _remove(self, items):
        for item in items:
            self._scene.removeItem(item)

    def _cancel_draft(self):
        if self._draft:
            self._remove(self._draft)
        self._draft = []
        self._anchor = None
        self._hide_snap()
