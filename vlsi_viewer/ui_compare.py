"""Two-version comparison: V1 / V2 / Diff tabs."""
from PyQt5.QtWidgets import QTabWidget

from .model import view_for_diff, view_for_single
from .ui_tree import HierarchyTree


class CompareWidget(QTabWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.v1 = HierarchyTree()
        self.v2 = HierarchyTree()
        self.diff = HierarchyTree()
        self.addTab(self.v1, "V1")
        self.addTab(self.v2, "V2")
        self.addTab(self.diff, "Diff")
        self._d1 = None
        self._d2 = None
        self._include_macros = False
        self._threshold = 0
        self._group = "common"
        self._custom_config = None
        for t in (self.v1, self.v2, self.diff):
            t.gradient_range_changed.connect(self._on_range_changed)

    def set_designs(self, d1, d2):
        self._d1 = d1
        self._d2 = d2
        self._refresh()

    def configure(self, threshold, include_macros, group=None, custom_config=None):
        self._threshold = threshold
        self._include_macros = include_macros
        if group is not None:
            self._group = group
        if custom_config is not None:
            self._custom_config = custom_config
        self._refresh()

    def set_metric_group(self, group):
        if group != self._group:
            self._group = group
            self._refresh()

    def set_include_macros(self, flag):
        self._include_macros = flag
        self._refresh()

    def set_threshold(self, n):
        self._threshold = n
        self._refresh()

    def _on_range_changed(self):
        # a gradient range changed in one tab -> re-render all three
        for t in (self.v1, self.v2, self.diff):
            t.rebuild()

    def _refresh(self):
        if self._d1 is None:
            return
        for t in (self.v1, self.v2, self.diff):
            t.set_threshold(self._threshold, rebuild=False)
        self.v1.set_view(view_for_single(self._d1, self._include_macros, self._group,
                                         self._custom_config))
        self.v2.set_view(view_for_single(self._d2, self._include_macros, self._group,
                                         self._custom_config))
        self.diff.set_view(view_for_diff(self._d1, self._d2, self._include_macros,
                                         self._group, self._custom_config))
