"""Hierarchy highlight panel and its JSON config helpers."""
import json

from PyQt5.QtCore import QSize, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QPixmap
from PyQt5.QtWidgets import (
    QColorDialog, QFileDialog, QHBoxLayout, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

# Saturated colours that stay distinct on the grey cell silhouette; registered as the
# colour dialog's custom swatches, so the preset palette is one click away.
PRESET_COLORS = [
    "#e6194b", "#3cb44b", "#4363d8", "#f58231",
    "#911eb4", "#42d4f4", "#f032e6", "#bfef45",
    "#469990", "#9a6324", "#800000", "#808000",
    "#000075", "#e6beff", "#ffd8b1", "#aaffc3",
]


def canonical_path(top_name, text):
    """Absolute hierarchy path for ``text``, or None when it is empty.

    Accepts the path with or without the top-level block name and ignores extra
    slashes; matching stays exact and case-sensitive (``top/UNIT2`` is a child
    named ``top``, not the root).
    """
    if not isinstance(text, str):
        return None
    segments = [segment for segment in text.strip().split("/") if segment]
    if not segments:
        return None
    path = "/".join(segments)
    if path == top_name or path.startswith(top_name + "/"):
        return path
    return f"{top_name}/{path}"


def parse_highlight_config(data, top_name):
    """Validate a JSON highlight mapping and return ``{canonical path: QColor}``.

    Values may be ``#RGB``/``#RRGGBB`` hex or SVG colour names. Raises ValueError
    naming the offending entry; duplicate canonical paths resolve last-wins.
    """
    if not isinstance(data, dict):
        raise ValueError("highlight config must be a JSON object")
    out = {}
    for name, value in data.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("highlight config keys must be non-empty strings")
        if not isinstance(value, str):
            raise ValueError(f"color for {name!r} must be a string")
        color = QColor(value.strip())
        if not color.isValid():
            raise ValueError(f"invalid color {value!r} for {name!r}")
        color.setAlpha(255)
        path = canonical_path(top_name, name)
        if path is None:
            raise ValueError(f"invalid hierarchy name {name!r}")
        out[path] = color
    return out


def highlight_config_text(mapping):
    """Dump a highlight mapping as sorted, canonical JSON text."""
    data = {path: color.name() for path, color in sorted(mapping.items())}
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def read_highlight_config(path, top_name):
    with open(path, "r", encoding="utf-8") as fh:
        return parse_highlight_config(json.load(fh), top_name)


def write_highlight_config(path, mapping):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(highlight_config_text(mapping))


def _swatch_icon(color):
    pixmap = QPixmap(16, 16)
    pixmap.fill(color)
    return QIcon(pixmap)


class _Row:
    """One name + swatch + remove row in the panel."""

    def __init__(self, widget, line, swatch, remove, color):
        self.widget = widget
        self.line = line
        self.swatch = swatch
        self.remove = remove
        self.color = color


class HighlightPanel(QWidget):
    """Rows of hierarchy path + colour; emits the whole mapping on every commit.

    The panel is the single source of truth for the configured rows: callers
    apply ``changed`` to the layout view and never write rows back in response.
    Edits commit on Enter/focus-out, color accept, and row add/remove.
    """

    changed = pyqtSignal(dict)

    def __init__(self, top_name, parent=None):
        super().__init__(parent)
        self._top_name = top_name
        self._rows = []
        self._syncing = False
        self._color_picker = self._default_pick

        self._rows_host = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(4)
        self._rows_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._rows_host)

        add_btn = QPushButton("Add row")
        add_btn.clicked.connect(lambda: self.add_row())
        load_btn = QPushButton("Load JSON…")
        load_btn.clicked.connect(self._on_load)
        dump_btn = QPushButton("Dump JSON…")
        dump_btn.clicked.connect(self._on_dump)

        buttons = QHBoxLayout()
        buttons.addWidget(add_btn)
        buttons.addStretch(1)
        buttons.addWidget(load_btn)
        buttons.addWidget(dump_btn)

        root = QVBoxLayout(self)
        root.addWidget(scroll, 1)
        root.addLayout(buttons)

    # -- rows --------------------------------------------------------------
    def _new_row(self, path, color):
        color = QColor(color)
        color.setAlpha(255)
        line = QLineEdit(path)
        line.setPlaceholderText("e.g. core_0/ifu")
        line.editingFinished.connect(self._commit)

        swatch = QToolButton()
        swatch.setFixedSize(24, 24)
        swatch.setIconSize(QSize(16, 16))
        swatch.setIcon(_swatch_icon(color))
        swatch.setToolTip(color.name())

        remove = QToolButton()
        remove.setText("✕")
        remove.setToolTip("Remove this highlight")

        widget = QWidget()
        row_layout = QHBoxLayout(widget)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.addWidget(line, 1)
        row_layout.addWidget(swatch)
        row_layout.addWidget(remove)

        row = _Row(widget, line, swatch, remove, QColor(color))
        swatch.clicked.connect(lambda _checked=False, r=row: self._pick_row_color(r))
        remove.clicked.connect(lambda _checked=False, r=row: self.remove_row(r))
        self._rows.append(row)
        self._rows_layout.insertWidget(self._rows_layout.count() - 1, widget)
        return row

    def add_row(self, path="", color=None):
        """Add an empty row (or a preset row); adding alone does not emit."""
        if color is None:
            color = self.next_color()
        row = self._new_row(path, color)
        row.line.setFocus()
        return row

    def remove_row(self, row):
        if row not in self._rows:
            return
        self._drop_rows([row])
        self._commit()

    def _drop_rows(self, rows):
        for row in rows:
            self._rows.remove(row)
            row.widget.setParent(None)
            row.widget.deleteLater()

    def _clear_rows(self):
        self._drop_rows(list(self._rows))

    # -- color -------------------------------------------------------------
    def next_color(self):
        return QColor(PRESET_COLORS[len(self.highlights()) % len(PRESET_COLORS)])

    def pick_color(self, initial):
        return self._color_picker(QColor(initial))

    def _default_pick(self, initial):
        for index, name in enumerate(PRESET_COLORS):
            QColorDialog.setCustomColor(index, QColor(name))
        if not initial.isValid():
            initial = QColor(PRESET_COLORS[0])
        color = QColorDialog.getColor(initial, self, "Highlight color")
        return color if color.isValid() else None

    def _pick_row_color(self, row):
        color = self.pick_color(row.color)
        if color is None or not color.isValid():
            return
        color.setAlpha(255)
        row.color = QColor(color)
        row.swatch.setIcon(_swatch_icon(color))
        row.swatch.setToolTip(color.name())
        self._commit()

    # -- mapping -----------------------------------------------------------
    def highlights(self):
        out = {}
        for row in self._rows:
            path = canonical_path(self._top_name, row.line.text())
            if path is not None:
                out[path] = QColor(row.color)
        return out

    def color_for(self, path):
        wanted = canonical_path(self._top_name, path)
        if wanted is None:
            return None
        for row in reversed(self._rows):
            if canonical_path(self._top_name, row.line.text()) == wanted:
                return QColor(row.color)
        return None

    def set_highlights(self, mapping):
        """Replace every row programmatically without emitting."""
        self._syncing = True
        try:
            self._clear_rows()
            for path, color in mapping.items():
                canonical = canonical_path(self._top_name, path)
                if canonical is not None:
                    self._new_row(canonical, color)
        finally:
            self._syncing = False

    def highlight_path(self, path, color):
        """Set one path's colour, updating existing rows instead of duplicating."""
        canonical = canonical_path(self._top_name, path)
        color = QColor(color)
        if canonical is None or not color.isValid():
            return
        color.setAlpha(255)
        matched = [row for row in self._rows
                   if canonical_path(self._top_name, row.line.text()) == canonical]
        if matched:
            for row in matched:
                row.color = QColor(color)
                row.swatch.setIcon(_swatch_icon(color))
                row.swatch.setToolTip(color.name())
        else:
            self._new_row(canonical, color)
        self._commit()

    def dehighlight_path(self, path):
        canonical = canonical_path(self._top_name, path)
        if canonical is None:
            return False
        matched = [row for row in self._rows
                   if canonical_path(self._top_name, row.line.text()) == canonical]
        if not matched:
            return False
        self._drop_rows(matched)
        self._commit()
        return True

    # -- config files ------------------------------------------------------
    def load_from(self, path):
        mapping = read_highlight_config(path, self._top_name)   # parse before touching rows
        self.set_highlights(mapping)
        self._commit()
        return mapping

    def dump_to(self, path):
        write_highlight_config(path, self.highlights())

    def _on_load(self):
        path, _filter = QFileDialog.getOpenFileName(
            self, "Load highlight config", "", "JSON (*.json)")
        if not path:
            return
        try:
            self.load_from(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Load highlight config", str(exc))

    def _on_dump(self):
        path, _filter = QFileDialog.getSaveFileName(
            self, "Dump highlight config", "hierarchy_highlight.json", "JSON (*.json)")
        if not path:
            return
        try:
            self.dump_to(path)
        except OSError as exc:
            QMessageBox.warning(self, "Dump highlight config", str(exc))

    def _commit(self):
        if self._syncing:
            return
        self.changed.emit(self.highlights())
