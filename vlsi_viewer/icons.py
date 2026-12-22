"""Small theme-coloured line icons drawn with QPainter (no external assets)."""
from functools import lru_cache

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

from . import theme


def _line(p, x1, y1, x2, y2):
    p.drawLine(QPointF(x1, y1), QPointF(x2, y2))


def _poly(p, *points):
    for a, b in zip(points, points[1:]):
        p.drawLine(QPointF(*a), QPointF(*b))


def _draw(name, p):
    if name == "search":
        p.drawEllipse(QRectF(2.5, 2.5, 7.3, 7.3))
        _line(p, 8.6, 8.6, 13.5, 13.5)
    elif name == "mode":
        _line(p, 2.5, 4.5, 13.5, 4.5)
        _line(p, 2.5, 8.0, 13.5, 8.0)
        _line(p, 2.5, 11.5, 13.5, 11.5)
        _line(p, 5.0, 2.8, 5.0, 6.2)
        _line(p, 10.5, 6.3, 10.5, 9.7)
        _line(p, 7.0, 9.8, 7.0, 13.2)
    elif name == "filter":
        _line(p, 2.5, 4.5, 13.5, 4.5)
        _line(p, 2.5, 8.0, 13.5, 8.0)
        _line(p, 2.5, 11.5, 13.5, 11.5)
        p.drawEllipse(QRectF(4.0, 3.0, 3.0, 3.0))
        p.drawEllipse(QRectF(9.0, 6.5, 3.0, 3.0))
        p.drawEllipse(QRectF(5.5, 10.0, 3.0, 3.0))
    elif name == "macros":
        p.drawRoundedRect(QRectF(3.0, 3.0, 10.0, 10.0), 1.5, 1.5)
        for a, b, c, d in ((5.0, 1.5, 5.0, 3.0), (8.0, 1.5, 8.0, 3.0),
                           (11.0, 1.5, 11.0, 3.0), (5.0, 13.0, 5.0, 14.5),
                           (8.0, 13.0, 8.0, 14.5), (11.0, 13.0, 11.0, 14.5),
                           (1.5, 5.0, 3.0, 5.0), (1.5, 8.0, 3.0, 8.0),
                           (1.5, 11.0, 3.0, 11.0), (13.0, 5.0, 14.5, 5.0),
                           (13.0, 8.0, 14.5, 8.0), (13.0, 11.0, 14.5, 11.0)):
            _line(p, a, b, c, d)
    elif name == "metrics":
        _line(p, 2.5, 13.0, 13.5, 13.0)
        _line(p, 4.5, 12.0, 4.5, 9.0)
        _line(p, 8.0, 12.0, 8.0, 4.0)
        _line(p, 11.5, 12.0, 11.5, 7.0)
    elif name == "columns":
        for x in (2.2, 6.2, 10.2):
            p.drawRoundedRect(QRectF(x, 2.5, 3.5, 11.0), 1.0, 1.0)
    elif name == "ruler":
        _poly(p, (2.5, 11.0), (11.0, 2.5), (13.5, 5.0), (5.0, 13.5), (2.5, 11.0))
        for x1, y1, x2, y2 in ((4.6, 9.5, 6.4, 11.3), (6.7, 7.4, 8.5, 9.2),
                               (8.8, 5.3, 10.6, 7.1)):
            _line(p, x1, y1, x2, y2)
    elif name == "highlight":
        _poly(p, (9.5, 2.5), (13.5, 6.5), (7.0, 13.0), (3.0, 13.0),
              (3.0, 9.0), (9.5, 2.5))
        _line(p, 8.4, 3.7, 12.3, 7.6)
    elif name == "groups":
        _poly(p, (8.0, 2.0), (14.0, 5.5), (8.0, 9.0), (2.0, 5.5), (8.0, 2.0))
        _poly(p, (2.0, 9.2), (8.0, 12.7), (14.0, 9.2))
    elif name == "map":
        p.drawRoundedRect(QRectF(2.0, 3.5, 12.0, 9.0), 1.0, 1.0)
        _line(p, 6.0, 3.5, 6.0, 12.5)
        _line(p, 10.0, 3.5, 10.0, 12.5)
    elif name == "fit":
        _poly(p, (2.0, 6.0), (2.0, 2.0), (6.0, 2.0))
        _poly(p, (10.0, 2.0), (14.0, 2.0), (14.0, 6.0))
        _poly(p, (14.0, 10.0), (14.0, 14.0), (10.0, 14.0))
        _poly(p, (6.0, 14.0), (2.0, 14.0), (2.0, 10.0))
    elif name == "add":
        _line(p, 8.0, 3.0, 8.0, 13.0)
        _line(p, 3.0, 8.0, 13.0, 8.0)
    elif name == "check":
        _poly(p, (3.0, 8.5), (6.5, 12.0), (13.0, 4.5))
    elif name == "close":
        _line(p, 4.0, 4.0, 12.0, 12.0)
        _line(p, 12.0, 4.0, 4.0, 12.0)
    elif name == "load":
        _line(p, 8.0, 2.0, 8.0, 10.0)
        _poly(p, (5.0, 7.0), (8.0, 10.0), (11.0, 7.0))
        _poly(p, (3.0, 12.0), (3.0, 14.0), (13.0, 14.0), (13.0, 12.0))
    elif name == "dump":
        _line(p, 8.0, 13.0, 8.0, 5.0)
        _poly(p, (5.0, 8.0), (8.0, 5.0), (11.0, 8.0))
        _poly(p, (3.0, 12.0), (3.0, 14.0), (13.0, 14.0), (13.0, 12.0))
    elif name == "chevron-down":
        _poly(p, (4.0, 6.0), (8.0, 10.0), (12.0, 6.0))
    elif name == "chevron-right":
        _poly(p, (6.0, 4.0), (10.0, 8.0), (6.0, 12.0))


def _pixmap(name, color, size):
    pixmap = QPixmap(int(size * 2), int(size * 2))
    pixmap.setDevicePixelRatio(2.0)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(color), 1.6)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    _draw(name, painter)
    painter.end()
    return pixmap


@lru_cache(maxsize=128)
def icon(name, color=None, size=16):
    """Return a cached QIcon with normal/active/checked/disabled states."""
    base = color or theme.TEXT
    out = QIcon()
    out.addPixmap(_pixmap(name, base, size), QIcon.Normal, QIcon.Off)
    out.addPixmap(_pixmap(name, theme.ACCENT_DARK, size), QIcon.Normal, QIcon.On)
    out.addPixmap(_pixmap(name, theme.ACCENT, size), QIcon.Active, QIcon.Off)
    out.addPixmap(_pixmap(name, theme.ACCENT_DARK, size), QIcon.Active, QIcon.On)
    out.addPixmap(_pixmap(name, theme.ACCENT_DARK, size), QIcon.Selected, QIcon.Off)
    out.addPixmap(_pixmap(name, theme.ACCENT_DARK, size), QIcon.Selected, QIcon.On)
    out.addPixmap(_pixmap(name, theme.DISABLED_TEXT, size), QIcon.Disabled, QIcon.Off)
    out.addPixmap(_pixmap(name, theme.DISABLED_TEXT, size), QIcon.Disabled, QIcon.On)
    return out
