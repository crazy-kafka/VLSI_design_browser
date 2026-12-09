"""Measurement ruler overlay for the layout scene.

``RulerTool`` is a plain state machine. It receives scene-space points (microns,
already Y-flipped by :class:`~vlsi_viewer.ui_layout.LayoutView`) and owns the
graphics items of the draft and of every completed ruler. It has no signals:
the view feeds it clicks and mouse moves.
"""
import math

from PyQt5.QtCore import QLineF, QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QFont, QPainterPath, QPen
from PyQt5.QtWidgets import (
    QGraphicsEllipseItem, QGraphicsItem, QGraphicsLineItem, QGraphicsPathItem,
    QGraphicsScene, QGraphicsSimpleTextItem,
)

RULER_COLOR = QColor(0xFF, 0xD4, 0x00)   # the app's existing yellow overlay colour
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

    @property
    def active(self):
        return self._active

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

    def on_click(self, pt):
        if not self._active:
            return
        if self._anchor is None:
            self._anchor = QPointF(pt)
            self._draft = self._create_draft()
            self._update_draft(self._anchor)
            return
        self._update_draft(pt)
        self._completed.append(self._draft)
        self._draft = []
        self._anchor = None

    def on_move(self, pt):
        if not self._active or self._anchor is None:
            return
        self._update_draft(pt)

    def clear(self):
        """Remove the draft and every completed ruler; stay active."""
        self._cancel_draft()
        for group in self._completed:
            self._remove(group)
        self._completed = []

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
        pen = QPen(RULER_COLOR, 2)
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
        item.setBrush(RULER_COLOR)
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
