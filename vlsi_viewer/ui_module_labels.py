"""Mouse-transparent short-name pills over highlighted Layout-map modules."""
from PyQt5.QtCore import QRect, QRectF, Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QLabel, QWidget


class ModuleLabelOverlay(QWidget):
    """Places one scaled label near each visible module's centre of gravity.

    ``entries`` are ``(path, text, QColor, viewport_bbox, anchor, font_px)`` in
    viewport pixels. Labels are sized from ``font_px``; if the pill does not fit
    inside the clipped module bbox the font steps down before the label is
    omitted. Collisions try small offsets around the centroid, then omit.
    Smaller/deeper modules are placed first so nested highlights keep their tags.
    """

    PAD = 4
    GAP = 4
    MIN_FONT = 9

    def __init__(self, viewport):
        super().__init__(viewport)
        self._viewport = viewport
        self._labels = []
        self._paths = []
        self._font_sizes = []
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.hide()

    @property
    def label_paths(self):
        return list(self._paths)

    @property
    def labels(self):
        return list(self._labels)

    @property
    def font_sizes(self):
        return dict(zip(self._paths, self._font_sizes))

    def clear_labels(self):
        for label in self._labels:
            label.hide()
            label.deleteLater()
        self._labels = []
        self._paths = []
        self._font_sizes = []
        self.hide()

    def set_entries(self, entries):
        self.clear_labels()
        if not entries:
            return
        self.setGeometry(self._viewport.rect())
        viewport_rect = QRectF(self.rect())
        placed = []
        ordered = sorted(entries, key=lambda item: (
            item[3].width() * item[3].height(), -item[0].count("/")))
        for path, text, color, bbox, anchor, font_px in ordered:
            if not text or bbox is None:
                continue
            clipped = bbox.intersected(viewport_rect)
            if clipped.width() <= 0 or clipped.height() <= 0:
                continue
            chosen = None
            for size in range(max(self.MIN_FONT, int(font_px)),
                              self.MIN_FONT - 1, -1):
                label = self._make_label(text, color, size)
                hint = label.sizeHint()
                if (clipped.width() >= hint.width() + 2 * self.PAD
                        and clipped.height() >= hint.height() + 2 * self.PAD):
                    chosen = (label, size, hint)
                    break
                label.deleteLater()
            if chosen is None:
                continue
            label, size, hint = chosen
            rect = self._place(clipped, hint, anchor, placed)
            if rect is None:
                label.deleteLater()
                continue
            label.setGeometry(rect)
            label.show()
            placed.append(rect)
            self._labels.append(label)
            self._paths.append(path)
            self._font_sizes.append(size)
        if self._labels:
            self.show()
            self.raise_()
        else:
            self.hide()

    def _make_label(self, text, color, font_px):
        label = QLabel(text, self)
        font = QFont(label.font())
        font.setPixelSize(int(font_px))
        label.setFont(font)
        label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        accent = color.name() if hasattr(color, "name") else str(color)
        pad_y = max(1, round(font_px * 0.18))
        pad_x = max(3, round(font_px * 0.40))
        accent_w = max(2, round(font_px * 0.20))
        radius = max(2, round(font_px * 0.18))
        label.setStyleSheet(
            "QLabel {"
            " color: #f2f4f7;"
            " background-color: rgba(10, 14, 20, 215);"
            f" border-left: {accent_w}px solid {accent};"
            f" border-radius: {radius}px;"
            f" padding: {pad_y}px {pad_x}px {pad_y}px {max(2, pad_x - 1)}px;"
            "}")
        label.adjustSize()
        return label

    @staticmethod
    def _clamp(value, lo, hi):
        if hi < lo:
            return lo
        return max(lo, min(hi, value))

    def _place(self, bbox, hint, anchor, placed):
        w, h = hint.width(), hint.height()
        pad = self.PAD
        min_x = bbox.left() + pad
        max_x = bbox.right() - w + 1 - pad
        min_y = bbox.top() + pad
        max_y = bbox.bottom() - h + 1 - pad
        if max_x < min_x or max_y < min_y:
            return None
        if anchor is None:
            ax, ay = bbox.center().x(), bbox.center().y()
        else:
            ax, ay = anchor.x(), anchor.y()
        base_x = self._clamp(ax - w / 2.0, min_x, max_x)
        base_y = self._clamp(ay - h / 2.0, min_y, max_y)
        dx = max(8.0, min(36.0, bbox.width() * 0.22))
        dy = max(8.0, min(28.0, bbox.height() * 0.22))
        offsets = [(0, 0), (0, -dy), (0, dy), (-dx, 0), (dx, 0),
                   (-dx, -dy), (dx, -dy), (-dx, dy), (dx, dy)]
        seen = set()
        for ox, oy in offsets:
            x = int(round(self._clamp(base_x + ox, min_x, max_x)))
            y = int(round(self._clamp(base_y + oy, min_y, max_y)))
            if (x, y) in seen:
                continue
            seen.add((x, y))
            rect = QRect(x, y, w, h)
            if any(rect.intersects(other.adjusted(-self.GAP, -self.GAP,
                                                   self.GAP, self.GAP))
                   for other in placed):
                continue
            return rect
        return None
