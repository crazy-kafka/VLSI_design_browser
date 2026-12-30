"""Main window: toolbar (search / threshold / macros); designs injected by the CLI."""
import logging

from PyQt5.QtCore import QSize, Qt, QTimer
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QAction, QActionGroup, QComboBox, QDockWidget, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QMenu, QShortcut, QSpinBox, QSplitter,
    QSizePolicy, QStackedWidget, QTabBar, QToolBar, QToolButton,
)

from . import config, icons, instance_groups as ig, schema
from .model import view_for_single
from .ui_compare import CompareWidget
from .ui_groups import GroupPanel
from .ui_highlight import HighlightPanel, canonical_path
from .ui_instance import InstanceInspector
from .ui_layout import LayoutView
from .ui_metal import CellDetailPanel, MetalPanel
from .ui_region import RegionPanel
from .ui_search import SearchDialog
from .ui_tree import HierarchyTree

logger = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    def shutdown_workers(self):
        density = getattr(self, "_density", None)
        if density is not None and hasattr(density.series, "shutdown"):
            density.series.shutdown()
        region = getattr(self, "_region_worker", None)
        if region is not None:
            region.shutdown()
        layout = getattr(self, "_layout", None)
        if layout is not None and hasattr(layout, "shutdown_workers"):
            layout.shutdown_workers()

    def closeEvent(self, event):
        self.shutdown_workers()
        super().closeEvent(event)

    def __init__(self, design1=None, design2=None, physical=None, metal=None,
                 threshold=config.DEFAULT_MIN_INST_COUNT, include_macros=False):
        """``metal`` is a :class:`~vlsi_viewer.metal.MetalData`, and its own mode.

        Metal mode shows no hierarchy: the tree, the compare view and the hierarchy toolbar
        are not built at all. That is not just tidiness - the tree drives the contour and
        the ``Density%`` column, neither of which means anything for a routing map, and a
        search box that filters a tree nobody can see is worse than no search box. It has a
        toolbar of its own, holding the map's value range and the map's ruler controls.

        Its central widget is three panes: the cell readout, the map, and the layer selection.
        The readout is on the opposite side from the selection because in one column the two
        tables fought over the same height, and the loser went behind a scrollbar.
        """
        super().__init__()
        self.resize(1400, 800)

        self._design1 = design1
        self._design2 = design2
        self._physical = physical
        self._metal = metal
        self.setWindowTitle(self._window_title())
        self._layout = None
        self._panel = None
        self._detail = None
        self._highlight_panel = None
        self._highlight_dock = None
        self.highlight_action = None
        self._group_panel = None
        self._group_dock = None
        self.groups_action = None
        self._hierarchy_highlights = {}
        self._group_highlight_mapping = {}
        self._density = None
        self._region_panel = None
        self._region_tree = None
        self._region = None
        self._region_include_macros = None
        self._region_worker = None
        self._region_token = 0
        self._inspector = None
        self._right_splitter = None
        self._escape = None
        self._hidden_metrics = set()
        self._metric_group = "common"
        self._custom_config = ig.MetricConfig()
        self._metric_group_enabled = {
            "common": True,
            "power": bool(
                (design1 is not None and getattr(design1, "has_power", False))
                or (design2 is not None and getattr(design2, "has_power", False))),
            "custom": False,
        }
        self.metric_group_button = None
        self.metric_group_menu = None
        self._metric_group_actions = {}
        self.metrics_button = None
        self.metrics_menu = None
        self._metrics_menu_include_macros = None

        self._stack = QStackedWidget()
        self._tree = HierarchyTree()
        self._compare = CompareWidget()
        self._stack.addWidget(self._tree)
        self._stack.addWidget(self._compare)

        if metal is not None:
            self._layout = LayoutView(metal, external_controls=True, selectable=False,
                                      defer_refresh=True)
            self._panel = MetalPanel(metal, self._layout)
            # The readout is its own pane on the other side of the map: in one column the
            # layer list and the cell detail competed for the same height, and whichever lost
            # went behind a scrollbar.
            self._detail = CellDetailPanel(metal, self._panel.current_kind)
            splitter = QSplitter()
            splitter.addWidget(self._detail)
            splitter.addWidget(self._layout)
            splitter.addWidget(self._panel)
            # 1:4:1, not 0:1:0. With the side panes at zero stretch they never give up a pixel:
            # the map absorbed the whole loss as the window narrowed, down to a 292 px sliver
            # against a 400 px layer list. A small share for each side pane makes them yield
            # proportionally, while the map keeps the largest share of everything left over.
            splitter.setStretchFactor(0, 1)
            splitter.setStretchFactor(1, 4)
            splitter.setStretchFactor(2, 1)
            # A pane is sized from its *hint* by default, and the layer table's hint grows with
            # the font - under a wide one it asked for 519 px and the map opened 200 px narrower
            # than it needed to be. These are the starting widths; the stretch above sets how
            # they move, and the divider overrides both.
            splitter.setSizes([300, 680, 400])
            splitter.setChildrenCollapsible(False)
            self.setCentralWidget(splitter)
            self._hover_label = QLabel("")
            self.statusBar().addPermanentWidget(self._hover_label)
            self._layout.hover_changed.connect(self._hover_label.setText)
            self._layout.cell_hovered.connect(self._detail.on_cell)
            self._panel.selection_changed.connect(self._detail.refresh)
        elif physical is not None:
            self._layout = LayoutView(physical)
            self._region_panel = RegionPanel()
            self._region_tree = self._region_panel.tree
            self._region_panel.node_clicked.connect(self._on_node_clicked)
            self._region_panel.sort_changed.connect(self._on_sort_changed)
            self._layout.region_selected.connect(self._on_region_selected)
            self._inspector = InstanceInspector(physical, self)
            self._inspector.locate_requested.connect(
                self._layout.locate_instance_text)
            self._inspector.clear_requested.connect(
                self._layout.clear_instance_selection)
            self._inspector.zoom_requested.connect(self._on_zoom_instances)
            self._inspector.row_activated.connect(self._on_instance_row_activated)
            self._layout.selection_mode_changed.connect(
                self._on_selection_mode_changed)
            self._layout.instance_selection_changed.connect(
                self._on_instance_selection_changed)
            self._layout.instance_candidates_changed.connect(
                self._on_instance_candidates_changed)

            left = QSplitter(Qt.Vertical)
            left.addWidget(self._stack)
            left.addWidget(self._region_panel)
            left.setStretchFactor(0, 3)
            left.setStretchFactor(1, 2)
            left.setSizes([480, 260])
            left.setChildrenCollapsible(False)

            right = QSplitter(Qt.Vertical)
            right.addWidget(self._layout)
            right.addWidget(self._inspector)
            right.setStretchFactor(0, 5)
            right.setStretchFactor(1, 2)
            right.setSizes([620, 0])
            right.setChildrenCollapsible(False)
            self._right_splitter = right

            splitter = QSplitter()
            splitter.addWidget(left)
            splitter.addWidget(right)
            splitter.setStretchFactor(0, 3)
            splitter.setStretchFactor(1, 4)
            self.setCentralWidget(splitter)
            self._hover_label = QLabel("")
            self.statusBar().addPermanentWidget(self._hover_label)
            self._layout.hover_changed.connect(self._hover_label.setText)
            self._layout.status_message.connect(self._on_physical_status)
            self._layout.highlight_render_started.connect(
                self._on_highlight_render_started)
            self._layout.highlight_render_finished.connect(
                self._on_highlight_render_finished)
            from .model import RegionWorker, density_column
            self._density = density_column(physical)
            self._density.series.ready.connect(self._on_density_ready)
            self._density.series.status.connect(self._on_density_status)
            self._region_worker = RegionWorker()
            self._region_worker.region_ready.connect(self._on_region_ready)

            self._highlight_panel = HighlightPanel(physical.top_name, self)
            self._highlight_dock = QDockWidget("Hierarchy Highlight", self)
            self._highlight_dock.setWidget(self._highlight_panel)
            self.addDockWidget(Qt.RightDockWidgetArea, self._highlight_dock)
            self._highlight_dock.hide()
            self._highlight_panel.changed.connect(self._on_highlights_changed)
            self._highlight_panel.groups_changed.connect(
                self._on_group_highlights_changed)
            self._tree.set_highlight_enabled(True)
            self._tree.highlight_requested.connect(self._on_highlight_requested)
            self._tree.dehighlight_requested.connect(self._on_dehighlight_requested)
            self._tree.set_locate_enabled(True)
            self._tree.locate_requested.connect(self._on_locate_requested)
        else:
            self.setCentralWidget(self._stack)

        if metal is None:
            self._group_panel = GroupPanel(self)
            self._group_dock = QDockWidget("Instance Groups", self)
            self._group_dock.setWidget(self._group_panel)
            self.addDockWidget(Qt.RightDockWidgetArea, self._group_dock)
            self._group_dock.hide()
            self._group_panel.set_power_available(self._power_data_available())
            self._group_panel.set_config(self._custom_config)
            self._group_panel.config_changed.connect(self._on_groups_changed)
            if self._highlight_dock is not None:
                self.tabifyDockWidget(self._group_dock, self._highlight_dock)

        if self._layout is not None:
            self._escape = QShortcut(QKeySequence(Qt.Key_Escape), self)
            self._escape.activated.connect(self._on_escape)

        self._tree.sort_changed.connect(self._on_sort_changed)
        self._tree.node_clicked.connect(self._on_node_clicked)
        for t in (self._compare.v1, self._compare.v2, self._compare.diff):
            t.sort_changed.connect(self._on_sort_changed)

        if metal is None:
            self._build_toolbar()
            self._set_initial_options(threshold, include_macros)
        else:
            self._build_metal_toolbar()

        if design2 is not None:
            self._compare.set_designs(design1, design2)
            self._stack.setCurrentWidget(self._compare)

        self._apply_settings()
        self._show_status()

    # -- toolbar -----------------------------------------------------------
    def _window_title(self):
        """Window title carrying the loaded design's top name(s)."""
        if self._metal is not None:
            top = getattr(self._metal, "top_name", "")
        elif self._physical is not None:
            top = getattr(self._physical, "top_name", "")
        else:
            def single(design):
                roots = list(getattr(design, "roots", []) or []) if design else []
                if not roots:
                    return ""
                return roots[0] if len(roots) == 1 else f"{roots[0]} +{len(roots) - 1}"
            top1 = single(self._design1)
            top2 = single(self._design2) if self._design2 is not None else ""
            if top1 and top2 and top1 != top2:
                top = f"{top1} ↔ {top2}"
            else:
                top = top1 or top2
        return f"VLSI Design Browser — {top}" if top else "VLSI Design Browser"

    def _tool_group(self):
        """A rounded capsule for a related group of toolbar controls."""
        frame = QFrame()
        frame.setObjectName("toolGroup")
        frame.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(4)
        return frame, layout

    def _build_toolbar(self):
        tb = QToolBar("Main")
        tb.setObjectName("main_toolbar")
        tb.setMovable(False)
        tb.setIconSize(QSize(16, 16))
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.addToolBar(tb)

        # Search and match mode.
        search_group, sl = self._tool_group()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search hierarchy…")
        self.search_edit.setToolTip("Search hierarchy (Ctrl+F)")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.addAction(icons.icon("search"), QLineEdit.LeadingPosition)
        self.search_edit.setFixedWidth(205)
        self.search_edit.returnPressed.connect(self._do_search)
        sl.addWidget(self.search_edit)

        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Exact", "Wildcard", "Regex"])
        for i, tip in enumerate([
                "Match the full hierarchy name",
                "Match with * and ? wildcards",
                "Match with a regular expression"]):
            self.mode_combo.setItemData(i, tip, Qt.ToolTipRole)
        self.mode_combo.setToolTip("Search matching mode")
        self.mode_combo.setFixedWidth(96)
        sl.addWidget(self.mode_combo)

        self.find_btn = QToolButton()
        self.find_btn.setText("Find")
        self.find_btn.setIcon(icons.icon("search"))
        self.find_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.find_btn.setToolTip("Find matching hierarchy (Enter)")
        self.find_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.find_btn.clicked.connect(self._do_search)
        sl.addWidget(self.find_btn)
        tb.addWidget(search_group)

        # Threshold and macro filter.
        filter_group, fl = self._tool_group()
        self.min_label = QLabel("Min inst.")
        self.min_label.setToolTip("Minimum instance count shown in the tree")
        fl.addWidget(self.min_label)
        self.min_spin = QSpinBox()
        self.min_spin.setRange(0, 10 ** 9)
        self.min_spin.setFixedWidth(80)
        self.min_spin.setAlignment(Qt.AlignRight)
        self.min_spin.setToolTip("Minimum instance count shown in the tree")
        if hasattr(self.min_spin, "setGroupSeparatorShown"):
            self.min_spin.setGroupSeparatorShown(True)
        self.min_spin.valueChanged.connect(self._apply_settings)
        fl.addWidget(self.min_spin)

        self.macro_check = QToolButton()
        self.macro_check.setCheckable(True)
        self.macro_check.setText("Include macros")
        self.macro_check.setIcon(icons.icon("macros"))
        self.macro_check.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.macro_check.setToolTip(
            "Show macro columns in Common metrics and include macros in analysis")
        self.macro_check.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.macro_check.toggled.connect(self._apply_settings)
        fl.addWidget(self.macro_check)
        tb.addWidget(filter_group)

        # Metric group selector and column visibility.
        metrics_group, ml = self._tool_group()
        self._build_metric_group_control(ml)
        # Compare mode has three differently shaped trees (V1/V2/Δ); the column
        # visibility menu is for the single-design tree.
        if self._design2 is None:
            self.metrics_button = QToolButton()
            self.metrics_button.setText("Columns")
            self.metrics_button.setIcon(icons.icon("columns"))
            self.metrics_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            self.metrics_button.setToolTip("Show or hide metric columns")
            self.metrics_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            self.metrics_button.setPopupMode(QToolButton.InstantPopup)
            self.metrics_menu = QMenu(self.metrics_button)
            self.metrics_button.setMenu(self.metrics_menu)
            ml.addWidget(self.metrics_button)
        tb.addWidget(metrics_group)

        # View tools (ruler + physical-mode docks).
        if (self._layout is not None or self._highlight_dock is not None
                or self._group_dock is not None):
            tb.addSeparator()
        if self._layout is not None:
            tools_group, tl = self._tool_group()
            tl.addWidget(self._layout.ruler_btn)
            tl.addWidget(self._layout.ruler_color_btn)
            tl.addWidget(self._layout.ruler_mode_combo)
            tb.addWidget(tools_group)

        if self._highlight_dock is not None:
            self.highlight_action = self._make_dock_action(
                self._highlight_dock, "Highlight")
            self.highlight_action.setIcon(icons.icon("highlight"))
            self.highlight_action.setToolTip(
                "Show or hide the Hierarchy Highlight panel")
            tb.addAction(self.highlight_action)

        if self._group_dock is not None:
            self.groups_action = self._make_dock_action(
                self._group_dock, "Groups")
            self.groups_action.setIcon(icons.icon("groups"))
            self.groups_action.setToolTip(
                "Show or hide the Instance Groups panel")
            tb.addAction(self.groups_action)

        self._find_shortcut = QShortcut(QKeySequence.Find, self)
        self._find_shortcut.activated.connect(self._focus_search)

    def _focus_search(self):
        """Ctrl+F: focus the hierarchy search box and select its text."""
        if getattr(self, "search_edit", None) is not None:
            self.search_edit.setFocus(Qt.ShortcutFocusReason)
            self.search_edit.selectAll()

    def _make_dock_action(self, dock, text):
        """Checkable toolbar action that raises an open tab before closing it.

        A plain QDockWidget.toggleViewAction hides an already-open dock even when
        it sits behind another tab in a tabified area; for these two docks the
        toolbar button should bring that tab to the front first.
        """
        action = QAction(text, self)
        action.setCheckable(True)
        action.setChecked(not dock.isHidden())
        action.triggered.connect(
            lambda _checked=False, d=dock, a=action: self._toggle_dock(d, a))
        dock.visibilityChanged.connect(
            lambda _visible, d=dock, a=action: self._sync_dock_action(d, a))
        return action

    def _is_dock_active(self, dock):
        for bar in self.findChildren(QTabBar):
            for i in range(bar.count()):
                if bar.tabText(i) == dock.windowTitle():
                    return bar.currentIndex() == i
        return not dock.isHidden()

    def _toggle_dock(self, dock, action):
        if dock.isHidden():
            dock.show()
            dock.raise_()
        elif self._is_dock_active(dock):
            dock.hide()
        else:
            dock.raise_()
        QTimer.singleShot(0, lambda: self._sync_dock_action(dock, action))

    def _sync_dock_action(self, dock, action):
        action.setChecked(not dock.isHidden())

    def _build_metric_group_control(self, tb):
        """Common/Power/Custom metric-group button."""
        self.metric_group_button = QToolButton()
        self.metric_group_button.setObjectName("metric_group_button")
        self.metric_group_button.setIcon(icons.icon("metrics"))
        self.metric_group_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.metric_group_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.metric_group_button.setPopupMode(QToolButton.InstantPopup)
        self.metric_group_menu = QMenu(self.metric_group_button)
        actions = QActionGroup(self)
        actions.setExclusive(True)
        for key, text in (("common", "Common metrics"),
                          ("power", "Power metrics"),
                          ("custom", "Custom metrics")):
            action = self.metric_group_menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(key == self._metric_group)
            action.triggered.connect(
                lambda checked=False, k=key: self._on_metric_group(k))
            actions.addAction(action)
            self._metric_group_actions[key] = action
        self.metric_group_button.setMenu(self.metric_group_menu)
        self._update_metric_group_button()
        tb.addWidget(self.metric_group_button)

    def _power_data_available(self):
        return bool(
            (self._design1 is not None and getattr(self._design1, "has_power", False))
            or (self._design2 is not None and getattr(self._design2, "has_power", False)))

    def _update_metric_group_control(self):
        """Enable each menu entry independently: Common always, Power/Custom if available."""
        power_enabled = self._power_data_available()
        custom_enabled = bool(self._custom_config.metrics)
        self._metric_group_enabled = {
            "common": True, "power": power_enabled, "custom": custom_enabled}
        for key, action in self._metric_group_actions.items():
            enabled = self._metric_group_enabled[key]
            action.setEnabled(enabled)
            if enabled:
                action.setToolTip("")
            else:
                action.setToolTip(
                    "No power data in this design" if key == "power"
                    else "No custom metrics defined")
        if self.metric_group_button is None:
            return
        if not power_enabled and not custom_enabled:
            self.metric_group_button.setEnabled(False)
            self.metric_group_button.setToolTip("No power data in this design")
        else:
            self.metric_group_button.setEnabled(True)
            self.metric_group_button.setToolTip(
                "Switch hierarchy tree metrics between common, power and custom metrics")

    def _update_metric_group_button(self):
        if self.metric_group_button is None:
            return
        self._update_metric_group_control()
        label = {"common": "Common", "power": "Power", "custom": "Custom"}.get(
            self._metric_group, "Common")
        self.metric_group_button.setText(f"Metrics: {label}")
        for key, action in self._metric_group_actions.items():
            action.setChecked(key == self._metric_group)

    def _on_metric_group(self, group: str):
        if group not in schema.METRIC_GROUPS:
            return
        if not self._metric_group_enabled.get(group, False):
            self._update_metric_group_button()
            return
        if group == self._metric_group:
            return
        self._metric_group = group
        self._update_metric_group_button()
        self._apply_settings()
        if self._region is not None and self._region_panel is not None:
            include_macros = self.macro_check.isChecked()
            self._region_include_macros = include_macros
            self._region_panel.show_region(
                self._region, include_macros, reset_expansion=False,
                group=self._metric_group, custom_config=self._custom_config)
        if self.metrics_menu is not None:
            self._rebuild_metrics_menu()

    def _on_groups_changed(self, config):
        """The Instance Groups panel emitted a validated whole config."""
        if (not self._power_data_available()
                and any(ig.COMPUTES[m.compute].needs_power for m in config.metrics)):
            self.statusBar().showMessage(
                "Power data is not provided; power metrics cannot be used")
            return
        had = bool(self._custom_config.metrics)
        self._custom_config = config
        has = bool(config.metrics)
        if not had and has and self._metric_group != "custom":
            self._metric_group = "custom"
        elif self._metric_group == "custom" and not has:
            self._metric_group = "common"
        self._update_metric_group_button()
        self._apply_settings()
        if self._region is not None and self._region_panel is not None:
            include_macros = self.macro_check.isChecked()
            self._region_include_macros = include_macros
            self._region_panel.show_region(
                self._region, include_macros, reset_expansion=False,
                group=self._metric_group, custom_config=self._custom_config)
        if self.metrics_menu is not None:
            self._rebuild_metrics_menu()
        if self._highlight_panel is not None and hasattr(
                self._highlight_panel, "set_group_defs"):
            self._highlight_panel.set_group_defs(config.instance_groups)
        counts = {}
        if (self._design1 is not None
                and getattr(self._design1, "instances", None) is not None):
            counts = {g.name: self._design1.group_match_count(g)
                      for g in config.instance_groups}
        self._group_panel.set_match_counts(counts)
        if has:
            self.statusBar().showMessage(
                f"Custom metrics: {len(config.metrics)} · "
                f"{len(config.instance_groups)} instance group(s)")
        else:
            self.statusBar().showMessage("Custom metrics cleared")

    def _build_metal_toolbar(self):
        """Metal mode's toolbar: the map's value range and ruler controls, no hierarchy.

        The widgets belong to `LayoutView` and `MetalPanel` - the view owns the ramp, the panel
        owns what the ramp is over - and neither places them; this is the only mode with a
        toolbar to put them in. They keep their names on those objects, so nothing that pokes
        at ``layer.min_spin`` has to care, and `window.min_spin` stays free for the hierarchy
        toolbar's instance-count threshold.
        """
        tb = QToolBar("Range")
        tb.setObjectName("metal_range_toolbar")
        tb.setMovable(False)
        tb.setIconSize(QSize(16, 16))
        # It is the only route to the ramp, so a right-click must not be able to hide it.
        tb.toggleViewAction().setVisible(False)
        self.addToolBar(tb)
        tb.addWidget(QLabel("Min:"))
        tb.addWidget(self._layout.min_spin)
        tb.addWidget(QLabel("Max:"))
        tb.addWidget(self._layout.max_spin)
        tb.addWidget(self._panel.auto_btn)
        tb.addWidget(self._layout.fit_btn)
        tb.addSeparator()
        tb.addWidget(self._layout.ruler_btn)
        tb.addWidget(self._layout.ruler_color_btn)
        tb.addWidget(self._layout.ruler_mode_combo)
        tb.addSeparator()
        # The peak, so the absolute scale is never in doubt while Auto has the ramp stretched.
        tb.addWidget(self._panel.peak_label)

    def _on_escape(self):
        """Escape clears the rulers when the tool is on, else the region selection."""
        if self._layout is None:
            return
        if self._layout.ruler_active:
            self._layout.clear_rulers()
        else:
            self._layout.clear_selection()

    def _set_initial_options(self, threshold, include_macros):
        self.min_spin.blockSignals(True)
        self.macro_check.blockSignals(True)
        self.min_spin.setValue(threshold)
        self.macro_check.setChecked(include_macros)
        self.min_spin.blockSignals(False)
        self.macro_check.blockSignals(False)

    # -- actions -----------------------------------------------------------
    def _apply_settings(self):
        # Metal mode has no toolbar to read a threshold or a macro toggle from, and no tree
        # to apply them to.
        if self._metal is not None:
            return
        threshold = self.min_spin.value()
        include_macros = self.macro_check.isChecked()
        if self._design2 is None:
            # set_view's rebuild applies the new threshold; rebuilding here too
            # would reconstruct every expanded row twice.
            self._tree.set_threshold(threshold, rebuild=False)
            if self._design1 is not None:
                view = view_for_single(self._design1, include_macros,
                                       self._metric_group, self._custom_config)
                if self._density is not None and self._metric_group == "common":
                    view.columns.append(self._density)  # shared cache across rebuilds
                self._tree.set_view(view)
        else:
            self._compare.configure(threshold, include_macros, self._metric_group,
                                    self._custom_config)

        if (self._region is not None
                and include_macros != self._region_include_macros):
            self._region_include_macros = include_macros
            self._region_panel.show_region(
                self._region, include_macros, reset_expansion=False,
                group=self._metric_group, custom_config=self._custom_config)

        if (self.metrics_menu is not None
                and include_macros != self._metrics_menu_include_macros):
            self._rebuild_metrics_menu()

    def _rebuild_metrics_menu(self):
        """Rebuild the Metrics menu for the active metric group and macro/density columns."""
        if self.metrics_menu is None:
            return
        include_macros = self.macro_check.isChecked()
        entries = [(m.key, m.label)
                   for m in schema.specs_for(include_macros, self._metric_group,
                                             self._custom_config)]
        if self._physical is not None and self._metric_group == "common":
            entries.append(("density", "Density%"))

        self.metrics_menu.clear()
        for key, label in entries:
            action = self.metrics_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(key not in self._hidden_metrics)
            action.triggered.connect(
                lambda checked, k=key: self._on_metric_toggled(k, checked))
        self._metrics_menu_include_macros = include_macros

    def _on_metric_toggled(self, key: str, checked: bool):
        hidden = not checked
        if hidden:
            self._hidden_metrics.add(key)
        else:
            self._hidden_metrics.discard(key)
        self._tree.set_metric_hidden(key, hidden)
        if self._region_tree is not None:
            self._region_tree.set_metric_hidden(key, hidden)

    def _on_sort_changed(self, msg: str):
        self.statusBar().showMessage(msg)

    def _on_node_clicked(self, path: str):
        """Clicking a hierarchy node toggles its contour in the layout view."""
        if getattr(self, "_layout", None) is not None:
            self._layout.toggle_contour(path)

    # -- hierarchy highlight ----------------------------------------------
    def _sync_highlight_mappings(self):
        """Mirror both mappings from the panel, so a combined clear updates once."""
        if self._highlight_panel is None:
            return
        self._hierarchy_highlights = dict(self._highlight_panel.highlights())
        self._group_highlight_mapping = dict(
            self._highlight_panel.group_highlights())

    def _on_highlights_changed(self, mapping):
        """The panel's committed hierarchy mapping drives the Layout map."""
        self._hierarchy_highlights = dict(mapping)
        self._sync_highlight_mappings()
        self._apply_highlights()

    def _on_group_highlights_changed(self, mapping):
        """The panel's checked instance groups drive the Layout map."""
        self._group_highlight_mapping = dict(mapping)
        self._sync_highlight_mappings()
        self._apply_highlights()

    def _highlight_group_items(self):
        defs = {g.name: g for g in self._custom_config.instance_groups}
        return [(defs[name], color)
                for name, color in self._group_highlight_mapping.items()
                if name in defs]

    def _set_highlight_status(self, text):
        self.statusBar().showMessage(text)
        if self._highlight_panel is not None:
            self._highlight_panel.set_status(text)

    def _highlight_summary(self):
        n_h = len(self._hierarchy_highlights)
        n_g = len(self._highlight_group_items())
        if not (n_h or n_g):
            return n_h, n_g, "Highlight cleared"
        parts = []
        if n_h:
            parts.append(f"{n_h} hierarch{'y' if n_h == 1 else 'ies'}")
        if n_g:
            parts.append(f"{n_g} group{'s' if n_g != 1 else ''}")
        text = "Highlight applied: " + " · ".join(parts)
        if self._layout is not None and self._layout._kind != "layout":
            text += " · shown on Layout map"
        return n_h, n_g, text

    def _on_highlight_render_started(self):
        n_h = len(self._hierarchy_highlights)
        n_g = len(self._highlight_group_items())
        self._set_highlight_status(
            "Rendering highlight…" if (n_h or n_g) else "Clearing highlight…")

    def _on_highlight_render_finished(self):
        self._set_highlight_status(self._highlight_summary()[2])

    def _apply_highlights(self):
        if self._layout is None:
            return
        self._layout.set_highlights(
            list(self._hierarchy_highlights.items()),
            self._highlight_group_items())

    def _on_highlight_requested(self, path: str):
        """Tree context menu: choose a colour, then add/update the panel row."""
        if self._highlight_panel is None or self._physical is None:
            return
        canonical = canonical_path(self._physical.top_name, path)
        if canonical is None:
            return
        panel = self._highlight_panel
        initial = panel.color_for(canonical)
        if initial is None:
            initial = panel.next_color()
        color = panel.pick_color(initial)
        if color is None or not color.isValid():
            return
        panel.highlight_path(canonical, color)
        self._highlight_dock.show()
        self._highlight_dock.raise_()

    def _on_dehighlight_requested(self, path: str):
        if self._highlight_panel is None or self._physical is None:
            return
        canonical = canonical_path(self._physical.top_name, path)
        if canonical is not None:
            self._highlight_panel.dehighlight_path(canonical)

    def _on_region_selected(self, selection):
        """A tile selection was made in the heat map (or cleared)."""
        if self._region_panel is None:
            return
        self._region_token += 1
        if selection is None:
            if self._region_worker is not None:
                self._region_worker.invalidate()
            self._region = None
            self._region_include_macros = None
            self._region_panel.clear()
            return
        if self._physical is None or self._design1 is None:
            return
        self._region = None
        self._region_worker.request(self._physical, self._design1, selection,
                                    self._region_token)

    def _on_region_ready(self, token, region):
        """A background region build finished; show it unless a newer one superseded it."""
        if token != self._region_token or self._region_panel is None:
            return
        include_macros = self.macro_check.isChecked()
        self._region = region
        self._region_include_macros = include_macros
        self._region_panel.show_region(region, include_macros,
                                       group=self._metric_group,
                                       custom_config=self._custom_config)

    def _on_density_ready(self, path: str, value: float):
        """A background density computation finished -> refresh that tree row."""
        self._tree.update_density(path, value)

    def _on_density_status(self, pending: int):
        """Report background density progress in the status bar."""
        if pending > 0:
            self.statusBar().showMessage(f"Computing density… ({pending} pending)")
        else:
            self.statusBar().showMessage("Physical mode · density up to date")

    def _on_physical_status(self, msg: str):
        self.statusBar().showMessage(msg)

    def _do_search(self):
        if self._design1 is None:
            return
        include_macros = self.macro_check.isChecked()
        v1 = view_for_single(self._design1, include_macros, self._metric_group,
                             self._custom_config)
        v2 = (view_for_single(self._design2, include_macros, self._metric_group,
                              self._custom_config)
              if self._design2 is not None else None)
        locate = self._physical is not None and self._design2 is None
        dlg = SearchDialog(v1, v2, self.search_edit.text().strip(),
                           self.mode_combo.currentText().lower(), self,
                           locate_enabled=locate)
        dlg.selected.connect(self._jump_to)
        if locate:
            dlg.locate_requested.connect(self._on_search_locate)
        dlg.exec_()

    def _jump_to(self, path: str, version: str):
        if self._design2 is None:
            self._tree.expand_to(path)
        else:
            tree = self._compare.v1 if version == "v1" else self._compare.v2
            self._compare.setCurrentWidget(tree)
            tree.expand_to(path)

    # -- instance inspector and layout locate -----------------------------
    def _on_selection_mode_changed(self, mode: str):
        if self._inspector is None:
            return
        if mode == "instances":
            was_hidden = not self._inspector.isVisible()
            if len(self._layout._instance_selection):
                self._inspector.show_selection(self._layout._instance_selection)
            else:
                self._inspector.show_idle()
            if was_hidden and self._right_splitter is not None:
                self._right_splitter.setSizes([520, 260])
        else:
            self._inspector.hide()

    def _on_instance_selection_changed(self, selection):
        if self._inspector is None or self._layout._mode != "instances":
            return
        if len(selection):
            self._inspector.show_selection(selection)
        else:
            self._inspector.show_idle()

    def _on_instance_candidates_changed(self, candidates):
        if self._inspector is None or self._layout._mode != "instances":
            return
        if candidates is not None:
            self._inspector.show_candidates(
                candidates, self._layout._candidate_total)
        elif len(self._layout._instance_selection):
            self._inspector.show_selection(self._layout._instance_selection)
        else:
            self._inspector.show_idle()

    def _on_zoom_instances(self, indices):
        if self._physical is None or indices is None or len(indices) == 0:
            return
        g = self._physical._geom[indices]
        bbox = (float(g[:, 0].min()), float(g[:, 1].min()),
                float(g[:, 2].max()), float(g[:, 3].max()))
        self._layout._set_focus_bbox(bbox)
        self._layout.zoom_to_bbox(bbox)

    def _on_instance_row_activated(self, idx: int):
        self._layout.set_selection_mode("instances")
        self._layout.select_instance_indices([idx], "replace")
        self._on_zoom_instances([idx])

    def _on_locate_requested(self, path: str):
        if self._layout is not None:
            self._layout.locate_path(path)

    def _on_search_locate(self, path: str, _version: str = "v1"):
        if self._layout is not None:
            self._tree.expand_to(path)
            self._layout.locate_path(path)

    def _show_status(self):
        if self._metal is not None:
            # The die size, because nothing else on screen says the grid is 620 um across and
            # a density map is read at a physical scale.
            x0, y0, x1, y1 = self._metal.extent
            self.statusBar().showMessage(
                f"Metal mode · {self._metal.rows}×{self._metal.cols} grid @ "
                f"{self._metal.grid_size:g} um · die {x1 - x0:g}×{y1 - y0:g} um · "
                f"{self._metal.stack_note} · top {self._metal.top_name}")
            return
        if self._physical is not None:
            self.statusBar().showMessage(
                f"Physical mode · {self._physical.rows}×{self._physical.cols} grid · "
                f"top {self._physical.top_name}")
            return
        if self._design1 is None:
            self.statusBar().showMessage("No data loaded.")
            return
        if self._design2 is not None:
            self.statusBar().showMessage(
                f"Comparing {len(self._design1.instance_paths)} vs "
                f"{len(self._design2.instance_paths)} blocks")
            return
        msg = (f"{len(self._design1.instance_paths)} block(s) · "
               f"{self._design1.hier.shape[0]} hierarchies")
        if self._design1.missing_cells:
            msg += f" · {len(self._design1.missing_cells)} missing cell(s)"
        self.statusBar().showMessage(msg)
