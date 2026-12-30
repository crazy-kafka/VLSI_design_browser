"""Selected Instance inspector for the Layout map (issue #16)."""
from collections import Counter

import numpy as np
from PyQt5.QtCore import QAbstractTableModel, QModelIndex, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QTableView, QVBoxLayout,
    QWidget,
)

from . import theme
from .instances import placed_instance

_LIST_CAP = 2000


class _InstanceModel(QAbstractTableModel):
    def __init__(self, physical, indices, parent=None):
        super().__init__(parent)
        self._physical = physical
        self._indices = np.asarray(indices, dtype=np.int32)[:_LIST_CAP]
        self._masters = None

    def _master_array(self):
        if self._masters is None:
            attrs = self._physical._cell_attrs
            codes = self._physical._cell_codes[self._indices]
            if attrs is not None and "cell_name" in attrs and codes.size:
                self._masters = [str(attrs["cell_name"][int(c)]) for c in codes]
            else:
                self._masters = [""] * len(self._indices)
        return self._masters

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else int(len(self._indices))

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 3

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self._indices):
            return None
        i = int(self._indices[index.row()])
        if role == Qt.DisplayRole:
            if index.column() == 0:
                return str(self._physical._leaf_paths[i]).rsplit("/", 1)[-1]
            if index.column() == 1:
                return self._master_array()[index.row()]
            if self._physical._is_macro[i]:
                return "macro"
            return "physical" if self._physical._is_phys_only[i] else "standard"
        if role == Qt.ToolTipRole:
            return str(self._physical._leaf_paths[i])
        if role == Qt.UserRole:
            return i
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole or orientation != Qt.Horizontal:
            return None
        return ("Instance", "Master", "Class")[section]

    def index_of_row(self, row):
        if 0 <= row < len(self._indices):
            return int(self._indices[row])
        return None


class InstanceInspector(QWidget):
    """Collapsible pane below the Layout map: selection details and lookup."""

    locate_requested = pyqtSignal(str)
    zoom_requested = pyqtSignal(object)
    clear_requested = pyqtSignal()
    row_activated = pyqtSignal(int)

    def __init__(self, physical, parent=None):
        super().__init__(parent)
        self._physical = physical
        self._indices = np.empty(0, dtype=np.int32)
        self._mode = "idle"

        title = QLabel("Instance Inspector")
        theme.set_role(title, "section")

        self.lookup = QLineEdit()
        self.lookup.setPlaceholderText("Locate instance path or prefix…")
        self.lookup.setClearButtonEnabled(True)
        self.lookup.returnPressed.connect(self._locate)
        locate_btn = QPushButton("Locate")
        locate_btn.clicked.connect(self._locate)
        lookup_row = QHBoxLayout()
        lookup_row.setSpacing(4)
        lookup_row.addWidget(self.lookup, 1)
        lookup_row.addWidget(locate_btn)

        self.summary = QLabel("Instance mode: click or drag on the Layout map.")
        self.summary.setWordWrap(True)
        theme.set_role(self.summary, "status")
        self.details = QLabel("")
        self.details.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.details.setWordWrap(True)

        self.table = QTableView()
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(self._activate)
        self.table.hide()

        self.zoom_btn = QPushButton("Zoom to selection")
        self.zoom_btn.clicked.connect(self._zoom)
        self.copy_btn = QPushButton("Copy path")
        self.copy_btn.clicked.connect(self._copy_path)
        self.clear_btn = QPushButton("Clear")
        theme.set_variant(self.clear_btn, "danger")
        self.clear_btn.clicked.connect(self.clear_requested.emit)
        buttons = QHBoxLayout()
        buttons.addWidget(self.zoom_btn)
        buttons.addWidget(self.copy_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.clear_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(4)
        root.addWidget(title)
        root.addLayout(lookup_row)
        root.addWidget(self.summary)
        root.addWidget(self.details)
        root.addWidget(self.table, 1)
        root.addLayout(buttons)

        self._set_buttons(enabled=False)
        self.hide()

    def _locate(self):
        text = self.lookup.text().strip()
        if text:
            self.locate_requested.emit(text)

    def _set_buttons(self, enabled):
        self.zoom_btn.setEnabled(enabled)
        self.clear_btn.setEnabled(enabled)
        self._sync_copy_button()

    def _sync_copy_button(self, *_args):
        if self._mode == "idle":
            self.copy_btn.setEnabled(False)
            return
        if self._indices.size == 1:
            self.copy_btn.setEnabled(True)
            return
        model = self.table.model()
        selection = self.table.selectionModel()
        self.copy_btn.setEnabled(
            bool(self._indices.size and isinstance(model, _InstanceModel)
                 and selection is not None and selection.selectedRows()))

    def _breakdown(self, indices):
        physical = self._physical
        indices = np.asarray(indices, dtype=np.int32)
        macro = np.asarray(physical._is_macro, dtype=bool)[indices]
        phys_only = (np.asarray(physical._is_phys_only, dtype=bool)[indices]
                     & ~macro)
        standard = ~(macro | phys_only)
        parts = []
        for label, mask in (("standard", standard),
                            ("physical", phys_only),
                            ("macro", macro)):
            n = int(np.count_nonzero(mask))
            if n:
                parts.append(f"{label} {n:,}")
        masters = Counter()
        attrs = physical._cell_attrs
        if attrs is not None and "cell_name" in attrs and len(indices):
            codes = physical._cell_codes[indices]
            uniq, counts = np.unique(codes, return_counts=True)
            order = np.argsort(counts)[::-1][:5]
            names = attrs["cell_name"]
            for k in order:
                masters[str(names[int(uniq[k])])] = int(counts[k])
        return parts, masters

    def show_selection(self, selection):
        indices = np.asarray(selection.indices, dtype=np.int32)
        if indices.size == 0:
            self.show_idle()
            return
        self._mode = "selection"
        self._indices = indices
        self.table.show()
        self.details.show()
        if indices.size == 1:
            info = placed_instance(self._physical, int(indices[0]))
            self.summary.setText("1 instance selected")
            self.details.setText(self._single_text(info))
            self.table.hide()
        else:
            parts, masters = self._breakdown(indices)
            self.summary.setText(f"{indices.size:,} instances selected")
            lines = []
            if parts:
                lines.append("Class: " + " · ".join(parts))
            g = self._physical._geom[indices]
            x0, y0 = float(g[:, 0].min()), float(g[:, 1].min())
            x1, y1 = float(g[:, 2].max()), float(g[:, 3].max())
            lines.append(f"BBox: ({x0:g}, {y0:g}) – ({x1:g}, {y1:g}) µm")
            if masters:
                lines.append("Masters: " + ", ".join(
                    f"{name} ×{n:,}" for name, n in masters.items()))
            if indices.size > _LIST_CAP:
                lines.append(
                    f"Showing first {_LIST_CAP:,} of {indices.size:,} instances.")
            self.details.setText("\n".join(lines))
            self._set_table(indices)
        self._set_buttons(True)
        self.zoom_btn.setText("Zoom to selection")
        self.show()

    def show_candidates(self, indices, total=None):
        indices = np.asarray(indices, dtype=np.int32)
        if indices.size == 0:
            self.show_idle()
            return
        self._mode = "candidates"
        self._indices = indices
        count = int(total if total is not None else indices.size)
        self.summary.setText(
            f"{count:,} instance{'' if count == 1 else 's'} here — "
            "zoom in to select precisely")
        details = ["The target is ambiguous at this zoom. Pick a candidate or zoom in."]
        shown = min(int(indices.size), _LIST_CAP)
        if count > shown:
            details.append(f"Showing first {shown:,} of {count:,} candidates.")
        self.details.setText("\n".join(details))
        self.details.show()
        self._set_table(indices)
        self.table.show()
        self._set_buttons(True)
        self.zoom_btn.setText("Zoom to candidates")
        self.show()

    def show_idle(self):
        self._mode = "idle"
        self._indices = np.empty(0, dtype=np.int32)
        self.summary.setText("Instance mode: click or drag on the Layout map.")
        self.details.setText("")
        self.table.hide()
        self.table.setModel(None)
        self._set_buttons(False)
        self.show()

    def _set_table(self, indices):
        model = _InstanceModel(self._physical, indices, self.table)
        self.table.setModel(model)
        self.table.selectionModel().selectionChanged.connect(
            self._sync_copy_button)
        self.table.resizeColumnsToContents()
        self._sync_copy_button()

    @staticmethod
    def _single_text(info):
        x0, y0, x1, y1 = info.bbox
        orient = info.orient or "—"
        return (f"Instance: {info.name}\n"
                f"Hierarchy: {info.path}\n"
                f"Master: {info.master}\n"
                f"Class: {info.cls}\n"
                f"Placement: ({x0:g}, {y0:g}) µm\n"
                f"BBox: ({x0:g}, {y0:g}) – ({x1:g}, {y1:g}) µm\n"
                f"Size: {x1 - x0:g} × {y1 - y0:g} µm\n"
                f"Orientation: {orient}")

    def _activate(self, index):
        model = self.table.model()
        if isinstance(model, _InstanceModel):
            idx = model.index_of_row(index.row())
            if idx is not None:
                self.row_activated.emit(idx)

    def _zoom(self):
        if self._indices.size:
            self.zoom_requested.emit(self._indices.copy())

    def _copy_path(self):
        from PyQt5.QtWidgets import QApplication
        if self._indices.size == 1:
            QApplication.clipboard().setText(
                str(self._physical._leaf_paths[int(self._indices[0])]))
        elif self._indices.size:
            selection = self.table.selectionModel()
            rows = (sorted({i.row() for i in selection.selectedRows()})
                    if selection is not None else [])
            model = self.table.model()
            paths = []
            if isinstance(model, _InstanceModel):
                for row in rows:
                    idx = model.index_of_row(row)
                    if idx is not None:
                        paths.append(str(self._physical._leaf_paths[idx]))
            if paths:
                QApplication.clipboard().setText("\n".join(paths))

    @property
    def mode(self):
        return self._mode
