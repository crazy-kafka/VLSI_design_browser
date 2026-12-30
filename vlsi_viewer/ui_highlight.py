"""Hierarchy highlight panel and its JSON config helpers."""
import json

from PyQt5.QtCore import QSize, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QPixmap
from PyQt5.QtWidgets import (
    QCheckBox, QColorDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from . import icons, theme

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


def _parse_group_colors(data):
    if not isinstance(data, dict):
        raise ValueError("instance_groups must be a JSON object")
    out = {}
    for name, value in data.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("instance group highlight names must be non-empty strings")
        if not isinstance(value, str):
            raise ValueError(f"color for {name!r} must be a string")
        color = QColor(value.strip())
        if not color.isValid():
            raise ValueError(f"invalid color {value!r} for {name!r}")
        color.setAlpha(255)
        out[name.strip()] = color
    return out


def parse_highlight_document(data, top_name):
    """Parse either the legacy flat map or the hierarchies + instance_groups form."""
    if not isinstance(data, dict):
        raise ValueError("highlight config must be a JSON object")
    nested = any(key in data and isinstance(data[key], dict)
                 for key in ("hierarchies", "instance_groups"))
    if not nested:
        return parse_highlight_config(data, top_name), {}
    unknown = set(data) - {"hierarchies", "instance_groups"}
    if unknown:
        raise ValueError(f"unknown highlight config key {sorted(unknown)[0]!r}")
    hier = parse_highlight_config(data.get("hierarchies") or {}, top_name)
    groups = _parse_group_colors(data.get("instance_groups") or {})
    return hier, groups


def highlight_config_text(mapping, group_mapping=None):
    """Dump a highlight mapping as sorted, canonical JSON text.

    Without group highlights this is the legacy flat ``{path: color}`` object;
    with them it is ``{"hierarchies": ..., "instance_groups": ...}``.
    """
    if not group_mapping:
        data = {path: color.name() for path, color in sorted(mapping.items())}
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    data = {
        "hierarchies": {path: color.name()
                        for path, color in sorted(mapping.items())},
        "instance_groups": {name: color.name()
                            for name, color in sorted(group_mapping.items())},
    }
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def read_highlight_document(path, top_name):
    with open(path, "r", encoding="utf-8") as fh:
        return parse_highlight_document(json.load(fh), top_name)


def read_highlight_config(path, top_name):
    return read_highlight_document(path, top_name)[0]


def write_highlight_config(path, mapping, group_mapping=None):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(highlight_config_text(mapping, group_mapping))


def write_highlight_document(path, mapping, group_mapping=None):
    write_highlight_config(path, mapping, group_mapping)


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


class _GroupRow:
    """One instance-group highlight row: checkbox + swatch + colour."""

    def __init__(self, widget, check, swatch, color, group):
        self.widget = widget
        self.check = check
        self.swatch = swatch
        self.color = color
        self.group = group


class HighlightPanel(QWidget):
    """Rows of hierarchy path + colour; emits the whole mapping on every commit.

    The panel is the single source of truth for the configured rows: callers
    apply ``changed`` to the layout view and never write rows back in response.
    Edits commit on Enter/focus-out, color accept, and row add/remove.
    """

    changed = pyqtSignal(dict)
    groups_changed = pyqtSignal(dict)

    def __init__(self, top_name, parent=None):
        super().__init__(parent)
        self._top_name = top_name
        self._rows = []
        self._syncing = False
        self._group_defs = []
        self._group_rows = []
        self._group_syncing = False
        self._color_picker = self._default_pick
        self._last_emitted_key = None
        self._last_groups_key = None

        self._rows_host = QWidget()
        self._rows_host.setObjectName("panelHost")
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(6, 6, 6, 6)
        self._rows_layout.setSpacing(4)
        self._rows_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setObjectName("panelBox")
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._rows_host)
        self._rows_scroll = scroll

        add_btn = QPushButton("Add row")
        add_btn.setIcon(icons.icon("add"))
        add_btn.clicked.connect(lambda: self.add_row())
        self.dehighlight_btn = QPushButton("Dehighlight All")
        self.dehighlight_btn.setIcon(icons.icon("close"))
        theme.set_variant(self.dehighlight_btn, "danger")
        self.dehighlight_btn.clicked.connect(self.dehighlight_all)
        load_btn = QPushButton("Load JSON…")
        load_btn.setIcon(icons.icon("load"))
        load_btn.clicked.connect(self._on_load)
        dump_btn = QPushButton("Dump JSON…")
        dump_btn.setIcon(icons.icon("dump"))
        dump_btn.clicked.connect(self._on_dump)

        buttons = QHBoxLayout()
        buttons.addWidget(add_btn)
        buttons.addWidget(self.dehighlight_btn)
        buttons.addStretch(1)
        buttons.addWidget(load_btn)
        buttons.addWidget(dump_btn)

        self._group_host = QWidget()
        self._group_host.setObjectName("panelHost")
        self._group_layout = QVBoxLayout(self._group_host)
        self._group_layout.setContentsMargins(6, 6, 6, 6)
        self._group_layout.setSpacing(4)
        self._group_layout.addStretch(1)
        group_scroll = QScrollArea()
        group_scroll.setObjectName("panelBox")
        group_scroll.setWidgetResizable(True)
        group_scroll.setWidget(self._group_host)
        group_scroll.setMaximumHeight(126)
        self._group_scroll = group_scroll

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        theme.set_role(self.status_label, "status")

        paths_header = QLabel("Hierarchy paths")
        theme.set_role(paths_header, "section")
        groups_header = QLabel("Instance groups")
        theme.set_role(groups_header, "section")

        root = QVBoxLayout(self)
        root.addWidget(paths_header)
        root.addWidget(scroll, 1)
        root.addWidget(groups_header)
        root.addWidget(group_scroll)
        root.addWidget(self.status_label)
        root.addLayout(buttons)

    # -- rows --------------------------------------------------------------
    def _new_row(self, path, color):
        color = QColor(color)
        color.setAlpha(255)
        line = QLineEdit(path)
        line.setPlaceholderText("e.g. core_0/ifu")
        line.editingFinished.connect(self._commit)

        swatch = QToolButton()
        swatch.setFixedSize(26, 26)
        swatch.setIconSize(QSize(16, 16))
        swatch.setIcon(_swatch_icon(color))
        swatch.setToolTip(color.name())

        remove = QToolButton()
        remove.setIcon(icons.icon("close"))
        remove.setFixedSize(26, 26)
        remove.setToolTip("Remove this highlight")

        widget = QWidget()
        row_layout = QHBoxLayout(widget)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(4)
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
        color = QColor(color)
        color.setAlpha(255)
        if color.rgba() == row.color.rgba():
            return                    # same colour: no highlight change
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
        self._last_emitted_key = self._highlight_key(self.highlights())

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

    def dehighlight_all(self):
        """Clear hierarchy rows and uncheck every group; keep defined group rows."""
        had_any = bool(self.highlights() or self.group_highlights())
        if not had_any:
            return False
        self._syncing = True
        try:
            self._clear_rows()
        finally:
            self._syncing = False
        self._group_syncing = True
        try:
            for row in self._group_rows:
                row.check.setChecked(False)
        finally:
            self._group_syncing = False
        self._commit()
        self._commit_groups()
        return True

    def set_status(self, text):
        """Show or clear a compact highlight progress status in the dock."""
        self.status_label.setText(text or "")

    # -- instance groups ---------------------------------------------------
    def _clear_group_rows(self):
        for row in self._group_rows:
            self._group_layout.removeWidget(row.widget)
            row.widget.setParent(None)
            row.widget.deleteLater()
        self._group_rows = []

    def _new_group_row(self, group, checked, color):
        color = QColor(color)
        color.setAlpha(255)
        check = QCheckBox(group.name)
        check.setChecked(bool(checked))

        swatch = QToolButton()
        swatch.setFixedSize(26, 26)
        swatch.setIconSize(QSize(16, 16))
        swatch.setIcon(_swatch_icon(color))
        swatch.setToolTip(color.name())

        widget = QWidget()
        row_layout = QHBoxLayout(widget)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(4)
        row_layout.addWidget(check, 1)
        row_layout.addWidget(swatch)
        row = _GroupRow(widget, check, swatch, QColor(color), group)
        check.toggled.connect(lambda _checked=False: self._commit_groups())
        swatch.clicked.connect(
            lambda _checked=False, r=row: self._pick_group_color(r))
        self._group_rows.append(row)
        self._group_layout.insertWidget(self._group_layout.count() - 1, widget)
        return row

    def set_group_defs(self, groups):
        """Sync rows with applied instance groups; preserves checked/colour state."""
        groups = list(groups)
        previous = {row.group.name: row for row in self._group_rows}
        self._group_syncing = True
        try:
            self._clear_group_rows()
            for index, group in enumerate(groups):
                old = previous.get(group.name)
                color = (QColor(old.color) if old is not None
                         else QColor(PRESET_COLORS[index % len(PRESET_COLORS)]))
                checked = old.check.isChecked() if old is not None else False
                self._new_group_row(group, checked, color)
            self._group_defs = groups
        finally:
            self._group_syncing = False
        self._commit_groups()

    def group_highlights(self):
        out = {}
        for row in self._group_rows:
            if row.check.isChecked():
                out[row.group.name] = QColor(row.color)
        return out

    def set_group_highlights(self, mapping):
        """Programmatically check/colour known groups without emitting."""
        self._group_syncing = True
        try:
            for row in self._group_rows:
                if row.group.name in mapping:
                    row.check.setChecked(True)
                    color = QColor(mapping[row.group.name])
                    color.setAlpha(255)
                    row.color = color
                    row.swatch.setIcon(_swatch_icon(color))
                    row.swatch.setToolTip(color.name())
                else:
                    row.check.setChecked(False)
        finally:
            self._group_syncing = False
        self._last_groups_key = self._groups_key(self.group_highlights())

    def _pick_group_color(self, row):
        color = self.pick_color(row.color)
        if color is None or not color.isValid():
            return
        color = QColor(color)
        color.setAlpha(255)
        if color.rgba() == row.color.rgba():
            return                    # same colour: no highlight change
        row.color = color
        row.swatch.setIcon(_swatch_icon(color))
        row.swatch.setToolTip(color.name())
        self._commit_groups()

    def _groups_key(self, mapping):
        matches = {
            row.group.name: json.dumps(
                list(row.group.match), sort_keys=True, separators=(",", ":"))
            for row in self._group_rows
        }
        return tuple((name, matches.get(name, ""), QColor(color).rgba())
                     for name, color in mapping.items())

    def _commit_groups(self):
        if self._group_syncing:
            return
        mapping = self.group_highlights()
        key = self._groups_key(mapping)
        if key == self._last_groups_key:
            return
        self._last_groups_key = key
        self.groups_changed.emit(mapping)

    # -- config files ------------------------------------------------------
    def load_from(self, path):
        mapping, groups = read_highlight_document(path, self._top_name)
        previous_highlights = self._last_emitted_key
        previous_groups = self._last_groups_key
        self.set_highlights(mapping)
        self.set_group_highlights(groups)
        # The silent setters updated the dedupe baseline; restore the previous one
        # so loading still announces mappings that actually changed.
        self._last_emitted_key = previous_highlights
        self._last_groups_key = previous_groups
        self._commit()
        self._commit_groups()
        return mapping

    def dump_to(self, path):
        groups = self.group_highlights()
        if groups:
            write_highlight_document(path, self.highlights(), groups)
        else:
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

    def _highlight_key(self, mapping):
        return tuple(sorted((str(path), QColor(color).rgba())
                            for path, color in mapping.items()))

    def _commit(self):
        if self._syncing:
            return
        mapping = self.highlights()
        key = self._highlight_key(mapping)
        if key == self._last_emitted_key:
            return
        self._last_emitted_key = key
        self.changed.emit(mapping)
