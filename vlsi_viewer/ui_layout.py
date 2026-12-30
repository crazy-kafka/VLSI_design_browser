"""Layout view: 2-D heat map + boundary outlines, driven by GenericGraphicsView."""
import json
import math
from collections import OrderedDict

import numpy as np

from PyQt5.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import (
    QBrush, QColor, QIcon, QImage, QKeySequence, QPainter, QPainterPath, QPen,
    QPixmap, QPolygonF,
)
from PyQt5.QtWidgets import (
    QAction, QColorDialog, QComboBox, QDoubleSpinBox, QFrame, QGraphicsPathItem,
    QGraphicsPixmapItem, QGraphicsPolygonItem, QGraphicsRectItem, QHBoxLayout,
    QLabel, QMenu, QPushButton, QShortcut, QSizePolicy, QToolButton, QToolTip,
    QVBoxLayout, QWidget,
)

from . import icons, theme
from .genericView import GenericGraphicsView
from .module_labels import module_labels
from .ui_module_labels import ModuleLabelOverlay
from .heatmap import grid_to_image, thermal_color
from .instances import (
    CLASS_MACRO, CLASS_ORDER, CLASS_PHYSICAL, CLASS_STANDARD, BoxIndex,
    InstanceSelection, class_masks, find_instances, placed_instance,
    typical_cell_short_side, visible_mask,
)
from .layout_map import shadow_argb
from .physical import PhysicalData
from .region import selection_from_points
from .ruler import MODES, RULER_PRESET_COLORS, SNAP_PIXELS, RulerTool
from .ui_layout_cells import (
    DETAIL_MIN_PX, CellDetailItem, MarkerOverlayItem, MipOverlayItem,
)

# The Layout map is first and default in physical mode; the numeric heat maps follow.
LAYOUT_TYPE = ("layout", "Layout")
DENSITY_TYPES = [("density", "Cell density"), ("ulvt", "ULVT density")]
POWER_TYPES = [("leakage", "Leakage power"), ("dynamic", "Dynamic power"),
               ("bi_dynamic", "B/I dynamic power")]
HEAT_TYPES = DENSITY_TYPES + POWER_TYPES

# Magenta is deliberately outside the navy/blue/cyan/green/yellow/red thermal ramp,
# so the selection boundary stays readable over every tile colour.
_SELECTION_COLOR = QColor(0xFF, 0x2D, 0xE0)
_SELECTION_FILL = QColor(0xFF, 0x2D, 0xE0, 35)
_INSTANCE_COLOR = QColor(0x00, 0xE5, 0xFF)
_INSTANCE_ARGB = 0xFF00E5FF
_CANDIDATE_LIMIT = 256
_LABEL_MIN_BOX_W = 64
_LABEL_MIN_BOX_H = 24
_LABEL_MAX_CHARS = 28
_LABEL_MAX_FONT = 28
_OVERLAY_CACHE_ENTRIES = 4
_OVERLAY_CACHE_BYTES = 300 * 1024 * 1024

# Rendered heat-map pixmaps kept per (kind, lo, hi): spin-box ticks and kind switches reuse
# them instead of re-running the LUT and image conversion.
_HEAT_PIXMAP_CACHE_MAX = 4
_HOVER_TEXT_INTERVAL_MS = 30


def _kinds_for(physical):
    """The map selector's entries for a physical source.

    Layout comes first; the numeric density maps follow, then power maps. Pin density
    joins the density group when the source has pin geometry. A source with no pin
    geometry (the json path, whose cells come from a ``cell_info.json``) does not offer
    pin density at all.
    """
    kinds = [LAYOUT_TYPE] + list(DENSITY_TYPES)
    if getattr(physical, "has_pins", False):
        kinds.append(("pins", "Pin density"))
    return kinds + POWER_TYPES


class LayoutView(QWidget):
    """Right-hand panel: GenericGraphicsView layout/heat map + controls + legend.

    Scene coordinates are physical (x right, y up): map images are flipped
    vertically and boundary vertices are mapped ``(x, y) -> (x, y0 + y1 - y)``.
    """

    hover_changed = pyqtSignal(str)
    status_message = pyqtSignal(str)  # transient status (e.g. "computing contour")
    highlight_render_started = pyqtSignal()
    highlight_render_finished = pyqtSignal()
    cell_hovered = pyqtSignal(int, int)   # grid cell under the cursor, or (-1, -1)
    region_selected = pyqtSignal(object)  # RegionSelection, or None when cleared
    selection_mode_changed = pyqtSignal(str)          # "region" | "instances"
    instance_selection_changed = pyqtSignal(object)   # InstanceSelection
    instance_hovered = pyqtSignal(object)             # PlacedInstance or None
    instance_candidates_changed = pyqtSignal(object)  # ndarray or None

    def __init__(self, physical: PhysicalData, parent=None, external_controls=False,
                 selectable=True, defer_refresh=False):
        """``physical`` is any render source, not just :class:`PhysicalData`.

        It must expose ``extent``, ``grid_size``, ``rows``, ``cols``, ``boundary_polys`` and
        ``heat(kind)``. A physical source also supplies ``_geom``/``_is_macro`` plus the
        precomputed ``_layout_mask``/``_layout_pixel`` used by the Layout map. A source may
        also expose ``kinds()`` to supply its own map list - which is how metal mode replaces
        the combo entirely - and ``contour_for`` if it has contours at all. Duck-typing
        rather than a base class because the two grids have almost nothing else in common.

        ``external_controls`` leaves the controls row unparented so a side panel can adopt
        the min/max and Fit widgets; the attributes stay here either way, so nothing that
        pokes at ``layer.min_spin`` has to care.

        ``defer_refresh`` skips the constructor render/fit so a side panel can select the
        real map first and the view draws it once instead of drawing a default and then
        replacing it.
        """
        super().__init__(parent)
        self._physical = physical
        self._external_controls = external_controls
        self._kinds = physical.kinds() if hasattr(physical, "kinds") else _kinds_for(physical)
        self._contour_enabled = hasattr(physical, "contour_for")
        # A source whose values are ratios gets a fixed [0, 1] ramp: the whole point of the
        # metal metric is that 1.0 means every track consumed, so autoscaling to the data
        # would throw away the calibration.
        self._fixed_ratio = hasattr(physical, "kinds")
        self._kind = self._kinds[0][0]
        self._lo = 0.0
        self._hi = 1.0
        self._ranges = {}  # kind -> (lo, hi) the user last saw for that heat map
        self._last_scene_pt = None
        self._hover_last_cell = None
        self._hover_pending_text = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(_HOVER_TEXT_INTERVAL_MS)
        self._hover_timer.timeout.connect(self._flush_hover)

        self._build_controls()
        self._selectable = selectable
        self._sel_item = None
        self._rubber_item = None
        self._view = GenericGraphicsView(self)
        self._view.enableFitKet(Qt.Key_F)
        self._ruler = RulerTool(self._view.scene())
        self._ruler.set_snap_edges(*self._ruler_snap_edges())
        self._build_ruler_controls()

        self._view.sigSceneMouseMoved.connect(self._on_hover)
        self._view.sigSceneMouseMoved.connect(self._on_ruler_move)
        self._view.sigSelectPos.connect(self._on_ruler_click)
        if selectable:
            self._view.sigSelectDragged.connect(self._on_select_dragged)
            self._view.sigSelectArea.connect(self._on_select_area)
            self._view.sigSelectPos.connect(self._on_select_pos)
        # View-scoped so typing "k" in the search box or tree keeps working.
        self._ruler_key = QShortcut(QKeySequence(Qt.Key_K), self._view)
        self._ruler_key.setContext(Qt.WidgetWithChildrenShortcut)
        self._ruler_key.setAutoRepeat(False)
        self._ruler_key.activated.connect(self.ruler_btn.toggle)
        scene = self._view.scene()
        self._pix_item = QGraphicsPixmapItem()
        # The mask pixmap is up to ~90M pixels on a real design; the default
        # MaskShape hit-test walks its alpha mask on every mouse event.
        self._pix_item.setShapeMode(QGraphicsPixmapItem.BoundingRectShape)
        scene.addItem(self._pix_item)
        self._shadow_pixmap_cache = None
        self._shadow_key = None
        self._shadow_token = 0
        self._highlight_status_active = False
        self._heat_pixmap_cache = OrderedDict()
        self._overlay_cache = OrderedDict()   # config key -> (levels, palette)
        self._overlay_cache_bytes = 0
        self._pending_overlay_key = None
        self._highlights = []            # [(path, QColor)], depth-sorted
        self._group_highlights = []      # [(InstanceGroupDef, QColor)], list order
        self._highlight_macro_items = []
        self._macro_items_key = None
        self._non_macro_mask = (
            ~physical._is_macro if hasattr(physical, "_is_macro") else None)
        self._boxes = (self._non_macro_mask is not None
                       and hasattr(physical, "_geom")
                       and not self._fixed_ratio)
        self._visible_classes = set(CLASS_ORDER)
        self._visible_mask_cache = None
        self._visible_mask_key = None
        self._overlay_levels_present = False
        self._overlay_mode = None
        self._marker_overlay_present = False
        self._overlay_installed_key = None
        self._overlay_pending = False
        self._detail_suspended = False
        self._detail_index_token = 0
        self._macro_item = None if self._fixed_ratio else self._build_macro_item()
        self._boundary_items = []
        self._build_boundaries()
        self._contour_items = []
        self._contour_path = None
        self._contour_token = 0
        from .model import ContourWorker, IndexWorker, OverlayWorker
        self._contour_worker = ContourWorker()
        self._contour_worker.contour_ready.connect(self._on_contour_ready)
        self._overlay_worker = OverlayWorker()
        self._overlay_worker.overlay_ready.connect(self._on_overlay_ready)
        self._index_worker = IndexWorker()
        self._index_worker.index_ready.connect(self._on_index_ready)
        self._overlay_item = MipOverlayItem(physical.extent, z=4.0)
        scene.addItem(self._overlay_item)
        self._marker_overlay_item = MarkerOverlayItem(physical.extent, z=4.0)
        scene.addItem(self._marker_overlay_item)
        self._mode = "region"
        self._instance_selection = InstanceSelection()
        self._candidates = np.empty(0, dtype=np.int32)
        self._candidate_total = 0
        self._selection_token = 0
        self._selection_levels_present = False
        self._selection_overlay_mode = None
        self._selection_marker_present = False
        self._selection_overlay_worker = OverlayWorker()
        self._selection_overlay_worker.overlay_ready.connect(
            self._on_selection_overlay_ready)
        self._selection_overlay_item = MipOverlayItem(physical.extent, z=28.0)
        scene.addItem(self._selection_overlay_item)
        self._selection_marker_overlay_item = MarkerOverlayItem(
            physical.extent, z=28.0)
        scene.addItem(self._selection_marker_overlay_item)
        self._focus_item = None
        self._focus_path = None
        self._focus_indices = None
        self._selection_macro_item = None
        self._labels_enabled = True
        self._label_bboxes = {}            # highlight path -> physical bbox
        self._label_centroids = {}         # highlight path -> area centroid
        self._label_geom_cache = {}        # (path, visible classes) -> geometry
        self._label_overlay = ModuleLabelOverlay(self._view.viewport())
        self._hover_idx = None
        self._hover_tip_key = None
        self._cells_item = None
        self._detail_timer = QTimer(self)
        self._detail_timer.setSingleShot(True)
        self._detail_timer.setInterval(80)
        self._detail_timer.timeout.connect(self._finish_navigation)
        self._view.sigDeviceTransformChanged.connect(self._on_transform_changed)
        if self._boxes:
            self._ensure_instance_index()
            self._cells_item = CellDetailItem(
                physical, getattr(physical, "_box_index", None), z=2.0)
            self._cells_item.set_visible_mask(
                visible_mask(physical, self._visible_classes))
            scene.addItem(self._cells_item)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self._map_header = None
        if not external_controls:
            self._map_header = QFrame()
            self._map_header.setObjectName("mapHeader")
            header_layout = QHBoxLayout(self._map_header)
            header_layout.setContentsMargins(8, 4, 8, 4)
            header_layout.setSpacing(6)
            header_layout.addLayout(self._controls_row)
            root.addWidget(self._map_header)
        root.addWidget(self._view, 1)

        self._build_legend()
        self._update_layout_controls()
        self._autoset_range()
        self._needs_initial_fit = bool(defer_refresh)
        if not defer_refresh:
            self.refresh()
            self._fit()

    # -- controls ----------------------------------------------------------
    def _build_controls(self):
        # With ``external_controls`` the widgets below are placed by someone else - the metal
        # toolbar adopts the ramp's - so they are gathered into a throwaway layout instead of
        # the row this view would otherwise show. A widget left listed in a layout that is
        # never installed is a trap: adding that row to a layout later would pull the widgets
        # straight back out of the toolbar, which then silently has no Min/Max at all.
        self._controls_row = QHBoxLayout()
        self._controls_row.setContentsMargins(0, 0, 0, 0)
        self._controls_row.setSpacing(6)
        row = self._controls_row if not self._external_controls else QHBoxLayout()
        map_icon = QLabel()
        map_icon.setPixmap(icons.icon("map").pixmap(16, 16))
        row.addWidget(map_icon)
        row.addWidget(QLabel("Map"))
        self.type_combo = QComboBox()
        for _key, label in self._kinds:
            self.type_combo.addItem(label)
        self.type_combo.setFixedWidth(160)
        self.type_combo.setToolTip("Select the map or heat-map layer")
        self.type_combo.currentIndexChanged.connect(self._on_type)
        row.addWidget(self.type_combo)

        self.region_btn = QToolButton()
        self.region_btn.setText("Region")
        self.region_btn.setCheckable(True)
        self.region_btn.setChecked(True)
        self.region_btn.setToolTip("Drag/click to select tile-aligned regions (metrics)")
        self.region_btn.clicked.connect(lambda: self.set_selection_mode("region"))
        self.instance_btn = QToolButton()
        self.instance_btn.setText("Instances")
        self.instance_btn.setCheckable(True)
        self.instance_btn.setToolTip(
            "Click/drag on the Layout map to select individual cells")
        self.instance_btn.clicked.connect(lambda: self.set_selection_mode("instances"))
        if not self._external_controls:
            row.addWidget(QLabel("Select"))
            row.addWidget(self.region_btn)
            row.addWidget(self.instance_btn)

        self.layers_btn = QToolButton()
        self.layers_btn.setText("Layers")
        self.layers_btn.setPopupMode(QToolButton.InstantPopup)
        self.layers_btn.setToolTip("Show or hide Layout-map cell classes")
        self.layers_menu = QMenu(self.layers_btn)
        self._layer_actions = {}
        self._syncing_layer_actions = False
        has_boxes = (not self._fixed_ratio and hasattr(self._physical, "_geom")
                     and hasattr(self._physical, "_is_macro")
                     and hasattr(self._physical, "_is_phys_only"))
        if has_boxes:
            masks = class_masks(self._physical)
            for key, label in ((CLASS_STANDARD, "Standard cells"),
                               (CLASS_PHYSICAL, "Physical-only"),
                               (CLASS_MACRO, "Macros")):
                count = int(np.count_nonzero(masks[key]))
                action = QAction(f"{label} ({count:,})", self.layers_menu)
                action.setCheckable(True)
                action.setChecked(True)
                action.toggled.connect(self._on_layer_action)
                self.layers_menu.addAction(action)
                self._layer_actions[key] = action
            self.layers_menu.addSeparator()
            note = self.layers_menu.addAction(
                "Fillers are dropped at import (not loaded).")
            note.setEnabled(False)
            note = self.layers_menu.addAction(
                "Physical-only cells stay in Layout and Cell density; "
                "excluded from Region metrics.")
            note.setEnabled(False)
        self.layers_btn.setMenu(self.layers_menu)
        self.labels_btn = QToolButton()
        self.labels_btn.setText("Labels")
        self.labels_btn.setCheckable(True)
        self.labels_btn.setChecked(True)
        self.labels_btn.setToolTip(
            "Show short names over highlighted modules (overview only)")
        self.labels_btn.toggled.connect(self.set_labels_enabled)
        if not self._external_controls:
            row.addWidget(self.layers_btn)
            row.addWidget(self.labels_btn)

        self.min_label = QLabel("Min", self)
        self.min_label.setToolTip("Lower value of the heat-map colour range")
        row.addWidget(self.min_label)
        self.min_spin = QDoubleSpinBox()
        self.min_spin.setDecimals(3)
        self.min_spin.setRange(0.0, 1e12)
        self.min_spin.valueChanged.connect(self._apply_range)
        row.addWidget(self.min_spin)
        self.max_label = QLabel("Max", self)
        self.max_label.setToolTip("Upper value of the heat-map colour range")
        row.addWidget(self.max_label)
        self.max_spin = QDoubleSpinBox()
        self.max_spin.setDecimals(3)
        self.max_spin.setRange(1e-6, 1e12)
        self.max_spin.valueChanged.connect(self._apply_range)
        row.addWidget(self.max_spin)
        for box in (self.min_spin, self.max_spin):
            self._constrain(box)

        row.addStretch(1)
        self.fit_btn = QPushButton("Fit")
        self.fit_btn.setIcon(icons.icon("fit"))
        self.fit_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.fit_btn.setToolTip("Fit the die to the view (F)")
        self.fit_btn.clicked.connect(self._fit)
        row.addWidget(self.fit_btn)

    @staticmethod
    def _constrain(box):
        """Stop a spin box claiming the width of its widest possible value.

        A QDoubleSpinBox sizes itself for the longest string its range can produce, and the
        range here reaches 1e12 so the physical mode's power values fit. That is a 331 px hint
        for a box that shows three digits, and a hint is not free: it becomes the panel's
        minimum width, so the window could not shrink below ~1342 px, and a layout that hands
        a widget its size hint (a QSplitter does) reserved 942 px for a 230 px panel and left
        the difference as dead space.

        `setMaximumWidth` alone is the whole fix: both a QBoxLayout and a QToolBar bound the
        slot they give a widget by its maximum, so 96 px is what the layout reserves and the
        331 px hint never reaches the window's minimum. Do **not** add
        ``QSizePolicy.Ignored`` as well - it makes ``QWidgetItem::sizeHint()`` return zero
        width, and every row these boxes sit in ends with ``addStretch(1)``, which then takes
        the entire row and leaves the boxes 0 px wide and invisible.
        """
        box.setMaximumWidth(96)

    # -- ruler controls ----------------------------------------------------
    def _build_ruler_controls(self):
        """Widgets the toolbar adopts; owned here so K and the tool stay in sync."""
        self.ruler_btn = QToolButton()
        self.ruler_btn.setText("Ruler")
        self.ruler_btn.setIcon(icons.icon("ruler"))
        self.ruler_btn.setCheckable(True)
        self.ruler_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.ruler_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.ruler_btn.setToolTip(
            "Measure on the map (K): click anchor, move, click to finish")
        self.ruler_btn.toggled.connect(self._on_ruler_toggled)

        self.ruler_mode_combo = QComboBox()
        for key, label in MODES:
            self.ruler_mode_combo.addItem(label, key)
        self.ruler_mode_combo.setFixedWidth(104)
        self.ruler_mode_combo.setEnabled(False)
        self.ruler_mode_combo.setToolTip("Enable Ruler to choose a mode")
        self.ruler_mode_combo.currentIndexChanged.connect(self._on_ruler_mode)

        self._ruler_color_picker = self._pick_ruler_color
        self.ruler_color_btn = QToolButton()
        self.ruler_color_btn.setFixedSize(30, 30)
        self.ruler_color_btn.setIconSize(QSize(16, 16))
        self.ruler_color_btn.setIcon(self._ruler_swatch(self._ruler.color))
        self.ruler_color_btn.setToolTip(
            f"Ruler colour: {self._ruler.color.name()}")
        self.ruler_color_btn.setAccessibleName("Ruler colour")
        self.ruler_color_btn.clicked.connect(self._choose_ruler_color)

    @staticmethod
    def _ruler_swatch(color):
        pixmap = QPixmap(32, 32)
        pixmap.setDevicePixelRatio(2.0)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setBrush(QBrush(QColor(color)))
        painter.setPen(QPen(QColor(theme.HAIRLINE), 1.2))
        painter.drawRoundedRect(QRectF(1.5, 1.5, 13.0, 13.0), 3.0, 3.0)
        painter.end()
        return QIcon(pixmap)

    def _pick_ruler_color(self, initial):
        for index, name in enumerate(RULER_PRESET_COLORS):
            QColorDialog.setCustomColor(index, QColor(name))
        color = QColorDialog.getColor(QColor(initial), self, "Ruler colour")
        return color if color.isValid() else None

    def _choose_ruler_color(self):
        color = self._ruler_color_picker(self._ruler.color)
        if color is not None and QColor(color).isValid():
            self.set_ruler_color(color)

    @property
    def ruler_color(self):
        return self._ruler.color

    def set_ruler_color(self, color):
        color = QColor(color)
        if not color.isValid():
            return False
        color.setAlpha(255)
        self._ruler.set_color(color)
        self.ruler_color_btn.setIcon(self._ruler_swatch(color))
        self.ruler_color_btn.setToolTip(f"Ruler colour: {color.name()}")
        return True

    def _ruler_snap_edges(self):
        """Die and sub-block border edges in scene coordinates for Manhattan snap."""
        vertical, horizontal = [], []
        for _name, pts in getattr(self._physical, "boundary_polys", []) or []:
            scene_pts = [self._flip_y(x, y) for (x, y) in pts]
            count = len(scene_pts)
            if count < 2:
                continue
            for i, a in enumerate(scene_pts):
                b = scene_pts[(i + 1) % count]
                dx, dy = b.x() - a.x(), b.y() - a.y()
                if abs(dx) <= 1e-9 and abs(dy) > 1e-9:
                    vertical.append((a.x(), min(a.y(), b.y()), max(a.y(), b.y())))
                elif abs(dy) <= 1e-9 and abs(dx) > 1e-9:
                    horizontal.append((a.y(), min(a.x(), b.x()), max(a.x(), b.x())))
        return vertical, horizontal

    def _ruler_snap_tolerance(self):
        transform = self._view.transform()
        scale = max(abs(transform.m11()), abs(transform.m22()))
        return SNAP_PIXELS / scale if scale > 1e-12 else 0.0

    def _on_ruler_toggled(self, active):
        self._remove_rubber()
        self._ruler.set_active(active)
        self.ruler_mode_combo.setEnabled(bool(active))
        self.ruler_mode_combo.setToolTip(
            "Ruler mode" if active else "Enable Ruler to choose a mode")

    def _on_ruler_mode(self, _index):
        self._ruler.set_mode(self.ruler_mode_combo.currentData())

    def _on_ruler_move(self, scene_pt):
        self._ruler.on_move(scene_pt, self._ruler_snap_tolerance())

    def _on_ruler_click(self, viewport_pt):
        if self._ruler.active:
            self._ruler.on_click(self._view.mapToScene(viewport_pt),
                                 self._ruler_snap_tolerance())

    @property
    def ruler_active(self):
        return self._ruler.active

    def clear_rulers(self):
        self._ruler.clear()

    # -- fixed overlay legend ---------------------------------------------
    def _build_legend(self):
        """Create the vertical thermal legend pinned to the view's top-right."""
        self._legend = LegendWidget(self._view)
        self._view.installEventFilter(self)
        self._position_legend()

    def _position_legend(self):
        m = 8
        self._legend.move(self._view.width() - self._legend.width() - m, m)

    def eventFilter(self, obj, ev):
        if obj is self._view and ev.type() == QEvent.Resize:
            self._position_legend()
            if hasattr(self, "_label_overlay"):
                self._refresh_labels()
        return super().eventFilter(obj, ev)

    # -- rendering ---------------------------------------------------------
    def _on_type(self, idx):
        self.set_kind(self._kinds[idx][0])

    def set_kind(self, kind):
        """Select a map by key, keeping the per-map range the user left behind.

        Public because the metal panel drives the map from its layer checkboxes rather than
        from the combo, and both routes have to go through the same range bookkeeping or the
        min/max would reset depending on how the map was chosen.
        """
        was_layout = self._kind == "layout"
        if self._kind != "layout":
            self._ranges[self._kind] = (self._lo, self._hi)  # remember where we came from
        if kind != "layout" and self._mode == "instances":
            self.set_selection_mode("region")
        self._kind = kind
        if kind != "layout":
            saved = self._ranges.get(kind)
            if saved is None:
                self._autoset_range()   # first visit to this map: derive from the data
            else:
                self._set_range(*saved)  # revisit: restore what the user left behind
        self._update_layout_controls()
        self.refresh()
        if kind == "layout" and not was_layout:
            self._sync_highlight_overlay()
        if self._last_scene_pt is not None:
            self._on_hover(self._last_scene_pt)

    def _apply_range(self):
        if self._kind == "layout":
            return
        self._lo = self.min_spin.value()
        self._hi = max(self.max_spin.value(), self._lo + 1e-9)
        self._legend.set_range(self._lo, self._hi)
        self.refresh()

    def set_range(self, lo, hi):
        """Set the ramp explicitly, the way the metal panel's Auto button does.

        Public counterpart of ``_set_range``: same push into the spin boxes and legend, plus
        the repaint, so a caller outside this class cannot land in a half-updated state.
        """
        if self._kind == "layout":
            return
        self._set_range(lo, hi)
        self.refresh()

    def _set_range(self, lo, hi):
        """Push a range into the spin boxes and legend without re-entering _apply_range."""
        self.min_spin.blockSignals(True)
        self.max_spin.blockSignals(True)
        self.min_spin.setValue(lo)
        self.max_spin.setValue(hi)
        self.min_spin.blockSignals(False)
        self.max_spin.blockSignals(False)
        self._lo, self._hi = lo, hi
        self._legend.set_range(lo, hi)

    def _autoset_range(self):
        if self._kind == "layout":
            return                  # no numeric heat map to range
        if self._fixed_ratio:
            # A ratio map is read against the top of its ramp, not against its own maximum.
            self._set_range(0.0, 1.0)
            return
        arr = self._physical.heat(self._kind)
        hi = float(arr.max()) if arr.size else 1.0
        lo = 0.0
        if self._kind not in ("density", "ulvt"):
            hi = max(hi, 1e-6)
        self._set_range(lo, hi if hi > 0 else 1.0)

    def _on_hover(self, scene_pt):
        """Emit the physical coordinates + heat value for the hovered scene pt.

        Crossing into a new grid cell emits immediately (the cell readout depends on it);
        movement within the same cell only coalesces the coordinate text on a short timer.
        """
        self._last_scene_pt = scene_pt
        x0, y0, x1, y1 = self._physical.extent
        px = scene_pt.x()
        py = y0 + y1 - scene_pt.y()          # invert _flip_y
        g = self._physical.grid_size
        ix = int((px - x0) // g)
        iy = int((py - y0) // g)
        if 0 <= ix < self._physical.cols and 0 <= iy < self._physical.rows:
            if self._kind == "layout":
                text = f"x={px:.2f}  y={py:.2f}"
                suffix = self._update_instance_hover(px, py, scene_pt)
                if suffix:
                    text += "   " + suffix
            else:
                val = self._physical.heat(self._kind)[iy, ix]
                text = f"x={px:.2f}  y={py:.2f}   {self._kind}[{iy},{ix}] = {val:.3f}"
                if self._kind != "layout":
                    self._clear_instance_hover()
        else:
            ix, iy = -1, -1
            text = f"x={px:.2f}  y={py:.2f}"
            self._clear_instance_hover()
        cell = (ix, iy)
        if cell != self._hover_last_cell:
            self._hover_last_cell = cell
            self._hover_timer.stop()
            self._hover_pending_text = None
            self.hover_changed.emit(text)
            self.cell_hovered.emit(ix, iy)
        else:
            self._hover_pending_text = text
            if not self._hover_timer.isActive():
                self._hover_timer.start()

    def _clear_instance_hover(self):
        if self._hover_idx is None and self._hover_tip_key is None:
            return
        self._hover_idx = None
        self._hover_tip_key = None
        if self._cells_item is not None:
            self._cells_item.set_hovered([])
            if self._cells_item.isVisible():
                self._cells_item.update()
        if self._view.isVisible():
            QToolTip.hideText()
        self.instance_hovered.emit(None)

    def _update_instance_hover(self, px, py, scene_pt):
        if not self._boxes or self._kind != "layout":
            self._clear_instance_hover()
            return ""
        index = self._instance_index()
        if index is None:
            self._clear_instance_hover()
            return ""
        x0, y0, x1, y1 = self._physical.extent
        if px < x0 or px > x1 or py < y0 or py > y1:
            self._clear_instance_hover()
            return ""
        cand = index.point(px, py, mask=self._visible_box_mask())
        if cand.size == 0:
            self._clear_instance_hover()
            return ""
        is_macro = self._physical._is_macro
        macros = cand[is_macro[cand]]
        if macros.size:
            if macros.size == 1:
                return self._emit_hover_instance(int(macros[0]), scene_pt)
            count = int(macros.size)
            key = ("macros", tuple(int(v) for v in macros[:8]), count)
            if key != self._hover_tip_key:
                self._hover_tip_key = key
                self._hover_idx = None
                if self._cells_item is not None:
                    self._cells_item.set_hovered([])
                    self._cells_item.update()
                if self._view.isVisible():
                    vp = self._view.mapFromScene(scene_pt)
                    QToolTip.showText(
                        self._view.viewport().mapToGlobal(vp),
                        f"{count} overlapping macros", self._view)
                self.instance_hovered.emit(None)
            return f"{count} macros overlapping"
        cand = cand[~is_macro[cand]]
        if cand.size == 0:
            self._clear_instance_hover()
            return ""
        if self._detail_shown() and cand.size == 1:
            return self._emit_hover_instance(int(cand[0]), scene_pt)
        count = int(cand.size)
        key = ("many", tuple(int(v) for v in cand[:8]), count)
        if key != self._hover_tip_key:
            self._hover_tip_key = key
            self._hover_idx = None
            if self._cells_item is not None:
                self._cells_item.set_hovered(
                    cand[:8] if self._detail_shown() else [])
                self._cells_item.update()
            if self._view.isVisible():
                msg = (f"{count} overlapping instances" if self._detail_shown()
                       else f"{count} instance{'' if count == 1 else 's'} here — zoom in")
                vp = self._view.mapFromScene(scene_pt)
                QToolTip.showText(
                    self._view.viewport().mapToGlobal(vp), msg, self._view)
            self.instance_hovered.emit(None)
        return (f"{count} overlapping" if self._detail_shown()
                else f"{count} inst — zoom in")

    def _emit_hover_instance(self, idx, scene_pt):
        info = placed_instance(self._physical, idx)
        key = ("one", idx)
        if key != self._hover_tip_key:
            self._hover_tip_key = key
            self._hover_idx = idx
            if self._cells_item is not None:
                self._cells_item.set_hovered([idx])
                self._cells_item.update()
            tip = self._instance_tooltip(info)
            if self._view.isVisible():
                vp = self._view.mapFromScene(scene_pt)
                QToolTip.showText(
                    self._view.viewport().mapToGlobal(vp), tip, self._view)
            self.instance_hovered.emit(info)
        return f"{info.name} ({info.master})"

    def _instance_tooltip(self, info):
        orient = info.orient or "—"
        x0, y0, x1, y1 = info.bbox
        return (f"{info.name}\n{info.path}\nMaster: {info.master} · Class: {info.cls}\n"
                f"Placement: ({x0:g}, {y0:g}) µm\n"
                f"BBox: ({x0:g}, {y0:g}) – ({x1:g}, {y1:g}) µm\n"
                f"Orient: {orient}")

    def _flush_hover(self):
        text = self._hover_pending_text
        self._hover_pending_text = None
        if text is not None:
            self.hover_changed.emit(text)

    # -- layout map --------------------------------------------------------
    def _path_for_boxes(self, boxes):
        """Scene-space path for a box array, or None when nothing survives clipping."""
        if not boxes.size:
            return None
        x0, y0, x1, y1 = self._physical.extent
        path = QPainterPath()
        path.setFillRule(Qt.WindingFill)
        for bx0, by0, bx1, by1 in boxes:
            bx0 = max(float(bx0), x0)
            bx1 = min(float(bx1), x1)
            by0 = max(float(by0), y0)
            by1 = min(float(by1), y1)
            if bx1 <= bx0 or by1 <= by0:
                continue
            path.addRect(QRectF(bx0, y0 + y1 - by1, bx1 - bx0, by1 - by0))
        return None if path.isEmpty() else path

    def _build_macro_item(self):
        """One vector item for every hard macro; None when the source has none."""
        boxes = self._physical._geom[self._physical._is_macro]
        path = self._path_for_boxes(boxes)
        if path is None:
            return None
        item = QGraphicsPathItem(path)
        item.setBrush(QBrush(QColor(0x66, 0xCD, 0xAA, 235)))
        pen = QPen(QColor(0xC8, 0xF7, 0xE8), 0)
        pen.setCosmetic(True)
        item.setPen(pen)
        item.setZValue(5)
        item.setAcceptedMouseButtons(Qt.NoButton)
        self._view.scene().addItem(item)
        return item

    def set_highlights(self, highlights, group_highlights=()):
        """Colour hierarchies and instance groups in the Layout map.

        ``highlights`` are ``(path, QColor)`` hierarchies, deeper paths painted
        last so a nested highlight wins. ``group_highlights`` are
        ``(InstanceGroupDef, QColor)`` pairs painted after the hierarchy
        highlights in list order (later wins). An equal configuration is a
        no-op.
        """
        new = [(str(path), QColor(color)) for path, color in highlights]
        new.sort(key=lambda item: item[0].count("/"))
        new_groups = [(group, QColor(color)) for group, color in group_highlights]
        key = (
            tuple((path, color.rgba()) for path, color in new),
            tuple((group.name,
                   json.dumps(list(group.match), sort_keys=True,
                              separators=(",", ":")),
                   color.rgba())
                  for group, color in new_groups),
        )
        if key == getattr(self, "_highlight_config_key", None):
            return
        self._highlight_config_key = key
        self._highlights = new
        self._group_highlights = new_groups
        self._reapply_highlights()

    def _overlay_config_key(self):
        return (getattr(self, "_highlight_config_key", None),
                frozenset(self._visible_classes))

    @staticmethod
    def _unpack_overlay_payload(payload):
        if payload and isinstance(payload[0], str):
            kind = payload[0]
            if kind == "markers":
                return "markers", list(payload[1] or []), None
            return "mip", list(payload[1] or []), payload[2]
        levels, palette = payload if payload else ([], [])
        return "mip", levels, palette

    @classmethod
    def _overlay_payload_bytes(cls, payload):
        kind, data, palette = cls._unpack_overlay_payload(payload)
        if kind == "markers":
            return sum(int(np.asarray(boxes).nbytes) for boxes, _argb in data)
        return (sum(ids.nbytes for _pixel, ids in data)
                + int(getattr(palette, "nbytes", 0)))

    def _remember_overlay(self, key, payload):
        old = self._overlay_cache.pop(key, None)
        if old is not None:
            self._overlay_cache_bytes -= self._overlay_payload_bytes(old)
        size = self._overlay_payload_bytes(payload)
        self._overlay_cache[key] = payload
        self._overlay_cache_bytes += size
        while (len(self._overlay_cache) > _OVERLAY_CACHE_ENTRIES
               or (self._overlay_cache_bytes > _OVERLAY_CACHE_BYTES
                   and len(self._overlay_cache) > 1)):
            _old_key, old_payload = self._overlay_cache.popitem(last=False)
            self._overlay_cache_bytes -= self._overlay_payload_bytes(old_payload)

    def _reapply_highlights(self, sync_detail=True):
        """Rebuild highlight overlays after a highlight or layer-visibility change."""
        self._shadow_token += 1
        self._overlay_pending = False
        self._pending_overlay_key = None
        self._highlight_status_active = True
        self.highlight_render_started.emit()
        if sync_detail:
            self._sync_detail_layers()
        self._refresh_label_bboxes()
        self._refresh_labels()
        if self._kind == "layout":
            self._ensure_highlight_macro_items()
            self._sync_highlight_overlay()
        else:
            self._clear_highlight_macro_items()
            self._macro_items_key = None
            self._clear_highlight_overlay()
            self._finish_highlight_render()

    def _clear_highlight_overlay(self):
        self._overlay_item.clear_levels()
        self._marker_overlay_item.clear_levels()
        self._overlay_levels_present = False
        self._overlay_mode = None
        self._marker_overlay_present = False
        self._overlay_installed_key = None
        self._overlay_pending = False
        self._pending_overlay_key = None

    def _sync_highlight_overlay(self):
        """Install or request the overlay for the current highlight config."""
        key = self._overlay_config_key()
        if not (self._highlights or self._group_highlights):
            if (self._overlay_levels_present
                    or self._overlay_installed_key is not None):
                if self._kind == "layout" and self._boxes:
                    # Keep the old overlay up until the worker returns an empty
                    # level, so the existing pending/done status is preserved.
                    self._request_overlay()
                    return
                self._clear_highlight_overlay()
                self._refresh_overlay_visibility()
            self._finish_highlight_render()
            return
        if self._overlay_installed_key == key:
            self._finish_highlight_render()
            return
        if self._overlay_pending and self._pending_overlay_key == key:
            return
        cached = self._overlay_cache.get(key)
        if cached is not None:
            # Re-enabling a previously rendered configuration is immediate:
            # no worker request and no visible "Rendering highlight…" state.
            self._overlay_cache.move_to_end(key)
            self._overlay_pending = False
            self._pending_overlay_key = key
            self._on_overlay_ready(self._shadow_token, cached)
            return
        self._request_overlay()

    def _highlight_include(self):
        if self._non_macro_mask is None:
            return None
        if not self._boxes:
            return self._non_macro_mask
        return self._non_macro_mask & visible_mask(
            self._physical, self._visible_classes)

    def _request_overlay(self):
        if not self._boxes or self._non_macro_mask is None:
            self._finish_highlight_render()
            return
        self._overlay_pending = True
        self._pending_overlay_key = self._overlay_config_key()
        self._overlay_worker.request(
            self._physical, self._highlight_include(),
            self._highlight_layers(), self._shadow_token)

    def _clear_highlight_macro_items(self):
        scene = self._view.scene()
        for item in self._highlight_macro_items:
            scene.removeItem(item)
        self._highlight_macro_items = []

    def _ensure_highlight_macro_items(self):
        """One overlay per highlighted hierarchy/group that contains hard macros.

        Built only while the Layout map is shown; a highlight edited over a heat map
        waits until the map is switched back. Group selections append after the
        hierarchy overlays so the same ordering as the standard-cell layers holds.
        """
        key = (
            tuple((path, color.rgb()) for path, color in self._highlights),
            tuple((group.name,
                   json.dumps(list(group.match), sort_keys=True, separators=(",", ":")),
                   color.rgb())
                  for group, color in self._group_highlights),
        )
        if key == self._macro_items_key:
            return
        self._macro_items_key = key
        self._clear_highlight_macro_items()
        if self._non_macro_mask is None:
            return
        scene = self._view.scene()

        def add_overlay(boxes, color):
            path_geom = self._path_for_boxes(boxes)
            if path_geom is None:
                return
            item = QGraphicsPathItem(path_geom)
            brush = QColor(color)
            brush.setAlpha(235)
            item.setBrush(QBrush(brush))
            pen = QPen(QColor(color).lighter(140), 0)
            pen.setCosmetic(True)
            item.setPen(pen)
            item.setZValue(min(6.0 + 0.1 * len(self._highlight_macro_items), 9.9))
            item.setAcceptedMouseButtons(Qt.NoButton)
            item.setVisible(self._kind == "layout"
                            and CLASS_MACRO in self._visible_classes)
            scene.addItem(item)
            self._highlight_macro_items.append(item)

        for path, color in self._highlights:
            sl = self._physical._slice_for(path)
            add_overlay(self._physical._geom[sl][self._physical._is_macro[sl]], color)
        for group, color in self._group_highlights:
            mask = self._physical.group_mask(group) & self._physical._is_macro
            if mask.any():
                add_overlay(self._physical._geom[mask], color)

    def _highlight_layers(self):
        layers = []
        for path, color in self._highlights:
            sl = self._physical._slice_for(path)
            layers.append((sl.start, sl.stop, int(color.rgb()) | 0xFF000000))
        for group, color in self._group_highlights:
            mask = self._physical.group_mask(group)
            if mask.any():
                layers.append((mask, int(color.rgb()) | 0xFF000000))
        return layers

    def _base_mask(self):
        """Visible-class occupancy mask for the base silhouette."""
        masks = getattr(self._physical, "_layout_class_masks", None)
        if masks and self._boxes:
            visible = self._visible_classes
            if CLASS_STANDARD not in visible and CLASS_PHYSICAL not in visible:
                return np.zeros_like(self._physical._layout_mask)
            if CLASS_STANDARD in visible and CLASS_PHYSICAL in visible:
                return masks["standard"] | masks["physical"]
            key = "standard" if CLASS_STANDARD in visible else "physical"
            return masks[key]
        return self._physical._layout_mask

    def _shadow_pixmap(self):
        """Synchronous base silhouette pixmap for the visible layers (cached)."""
        key = frozenset(c for c in self._visible_classes
                        if c in (CLASS_STANDARD, CLASS_PHYSICAL))
        if self._shadow_pixmap_cache is not None and self._shadow_key == key:
            return self._shadow_pixmap_cache
        mask = self._base_mask()
        argb = shadow_argb(mask)
        height, width = mask.shape
        img = QImage(argb.data, width, height, width * 4,
                     QImage.Format_ARGB32).mirrored(False, True)
        pixmap = QPixmap.fromImage(img)
        self._shadow_pixmap_cache = pixmap
        self._shadow_key = key
        return pixmap

    def _layout_pixmap(self):
        return self._shadow_pixmap()

    def _request_shadow(self):
        """Compatibility wrapper: request the overlay for the current highlights."""
        self._request_overlay()

    def _finish_highlight_render(self):
        self._overlay_pending = False
        if self._highlight_status_active:
            self._highlight_status_active = False
            self.highlight_render_finished.emit()

    def _on_overlay_ready(self, token, payload):
        """Install the pooled overlay unless a newer highlight superseded it."""
        if token != self._shadow_token:
            return
        key = self._pending_overlay_key
        kind, data, palette = self._unpack_overlay_payload(payload)
        if kind == "markers":
            groups = data
            if groups and self._overlay_pending and key is not None:
                self._remember_overlay(key, payload)
            self._overlay_item.clear_levels()
            self._overlay_levels_present = False
            if groups:
                self._marker_overlay_item.set_highlight_data(groups)
                self._overlay_mode = "markers"
                self._marker_overlay_present = True
            else:
                self._marker_overlay_item.clear_levels()
                self._overlay_mode = None
                self._marker_overlay_present = False
        else:
            levels = data
            if levels and self._overlay_pending and key is not None:
                self._remember_overlay(key, payload)
            self._marker_overlay_item.clear_levels()
            self._marker_overlay_present = False
            if levels:
                self._overlay_item.set_highlight_data(levels, palette)
                self._overlay_mode = "mip"
                self._overlay_levels_present = True
            else:
                self._overlay_item.clear_levels()
                self._overlay_mode = None
                self._overlay_levels_present = False
        self._overlay_installed_key = key
        self._overlay_pending = False
        self._pending_overlay_key = None
        self._refresh_overlay_visibility()
        self._finish_highlight_render()

    def _viewport_physical_rect(self):
        view_rect = self._view.mapToScene(
            self._view.viewport().rect()).boundingRect()
        x0, y0, x1, y1 = self._physical.extent
        rx0 = max(x0, view_rect.left())
        rx1 = min(x1, view_rect.right())
        ry0 = max(y0, y0 + y1 - view_rect.bottom())
        ry1 = min(y1, y0 + y1 - view_rect.top())
        if rx1 <= rx0 or ry1 <= ry0:
            return None
        return rx0, ry0, rx1, ry1

    def _refresh_overlay_visibility(self):
        on_layout = self._kind == "layout"
        detail = self._detail_shown()
        scale = self._current_scale()
        view_rect = self._viewport_physical_rect()
        show_mip = (on_layout and not detail
                    and self._overlay_mode == "mip"
                    and self._overlay_levels_present)
        show_marks = (on_layout and not detail
                      and self._overlay_mode == "markers"
                      and self._marker_overlay_present)
        if show_mip:
            self._overlay_item.update_level(scale, view_rect)
            self._overlay_item.show()
        else:
            self._overlay_item.hide()
        if show_marks:
            self._marker_overlay_item.update_level(scale, view_rect)
            self._marker_overlay_item.show()
        else:
            self._marker_overlay_item.hide()
        show_sel_mip = (on_layout and self._mode == "instances" and not detail
                        and self._selection_overlay_mode == "mip"
                        and self._selection_levels_present)
        show_sel_marks = (on_layout and self._mode == "instances" and not detail
                          and self._selection_overlay_mode == "markers"
                          and self._selection_marker_present)
        if show_sel_mip:
            self._selection_overlay_item.update_level(scale, view_rect)
            self._selection_overlay_item.show()
        else:
            self._selection_overlay_item.hide()
        if show_sel_marks:
            self._selection_marker_overlay_item.update_level(scale, view_rect)
            self._selection_marker_overlay_item.show()
        else:
            self._selection_marker_overlay_item.hide()

    def _current_scale(self):
        try:
            return abs(self._view.transform().m11())
        except Exception:
            return 1.0

    def _detail_allowed(self):
        if not self._boxes or self._kind != "layout" or self._cells_item is None:
            return False
        index = self._cells_item._index
        if index is None:
            return False
        short = typical_cell_short_side(self._physical)
        if short <= 0 or short * self._current_scale() < DETAIL_MIN_PX:
            return False
        # Budget fallback: leave the overview/overlay on screen when the
        # viewport would need more individually drawn cells than the benchmark
        # allows for one frame. Include a small margin so the exact paint
        # viewport can never exceed the budget checked here.
        rect = self._viewport_physical_rect()
        if rect is None:
            return False
        rx0, ry0, rx1, ry1 = rect
        margin = 2.0 / max(self._current_scale(), 1e-9)
        cand = index.rect(rx0 - margin, ry0 - margin, rx1 + margin, ry1 + margin,
                          mask=self._visible_box_mask())
        return int(cand.size) <= self._cells_item._max_cells

    def _detail_shown(self):
        return (self._cells_item is not None and self._cells_item.isVisible()
                and not self._detail_suspended)

    def _sync_base_visibility(self):
        # In detail mode the vector cells replace the raster completely; the
        # raster is still the overview/navigation fallback (and the numeric
        # heat-map image).
        if self._kind == "layout" and self._detail_shown():
            self._pix_item.hide()
        else:
            self._pix_item.show()

    def _update_detail_visibility(self):
        if self._cells_item is None:
            return
        allowed = self._detail_allowed() and not self._detail_suspended
        self._cells_item.set_enabled(allowed and self._kind == "layout")
        if allowed and self._kind == "layout":
            self._cells_item.show()
        else:
            self._cells_item.hide()
        self._sync_base_visibility()
        self._refresh_overlay_visibility()
        self._refresh_labels()

    def _sync_detail_layers(self):
        if self._cells_item is None:
            return
        if self._boxes:
            self._cells_item.set_visible_mask(
                visible_mask(self._physical, self._visible_classes))
            self._cells_item.set_highlights(self._highlight_layers())
        if self._cells_item.isVisible():
            self._cells_item.update()

    def set_labels_enabled(self, enabled):
        enabled = bool(enabled)
        if hasattr(self, "labels_btn"):
            self.labels_btn.blockSignals(True)
            self.labels_btn.setChecked(enabled)
            self.labels_btn.blockSignals(False)
        if self._labels_enabled == enabled:
            return
        self._labels_enabled = enabled
        self._refresh_labels()

    def _refresh_label_bboxes(self):
        """Cache each highlighted hierarchy's visible bbox and area centroid."""
        self._label_bboxes = {}
        self._label_centroids = {}
        active = {path for path, _color in self._highlights}
        cache = self._label_geom_cache
        for key in [key for key in cache if key[0] not in active]:
            cache.pop(key, None)
        if not self._boxes or not self._highlights:
            return
        vis_key = frozenset(self._visible_classes)
        vis = None
        for path, _color in self._highlights:
            key = (path, vis_key)
            if key in cache:
                geom = cache[key]
            else:
                if vis is None:
                    vis = self._visible_box_mask()
                sl = self._physical._slice_for(path)
                mask = vis[sl]
                geom = None
                if mask.any():
                    g = self._physical._geom[sl][mask]
                    if len(g):
                        x0, y0 = g[:, 0], g[:, 1]
                        x1, y1 = g[:, 2], g[:, 3]
                        bbox = (float(x0.min()), float(y0.min()),
                                float(x1.max()), float(y1.max()))
                        area = (x1 - x0) * (y1 - y0)
                        total = float(area.sum())
                        if total > 0:
                            cx = float(((x0 + x1) * 0.5 * area).sum() / total)
                            cy = float(((y0 + y1) * 0.5 * area).sum() / total)
                        else:
                            cx = float(((x0 + x1) * 0.5).mean())
                            cy = float(((y0 + y1) * 0.5).mean())
                        geom = (bbox, (cx, cy))
                cache[key] = geom
            if geom is not None:
                self._label_bboxes[path] = geom[0]
                self._label_centroids[path] = geom[1]

    def _refresh_labels(self):
        overlay = getattr(self, "_label_overlay", None)
        if overlay is None:
            return
        if (self._kind != "layout" or not self._labels_enabled
                or not self._boxes or not self._highlights
                or self._detail_shown() or self._detail_suspended):
            overlay.clear_labels()
            return
        viewport = QRectF(self._view.viewport().rect())
        candidates = {}
        budgets = {}
        for path, color in self._highlights:
            bbox = self._label_bboxes.get(path)
            centroid = self._label_centroids.get(path)
            if bbox is None or centroid is None:
                continue
            scene_rect = self._scene_rect_for(bbox)
            p0 = self._view.mapFromScene(scene_rect.topLeft())
            p1 = self._view.mapFromScene(scene_rect.bottomRight())
            clipped = QRectF(p0, p1).normalized().intersected(viewport)
            if (clipped.width() < _LABEL_MIN_BOX_W
                    or clipped.height() < _LABEL_MIN_BOX_H):
                continue
            _x0, y0, _x1, y1 = self._physical.extent
            anchor = QPointF(self._view.mapFromScene(
                QPointF(centroid[0], y0 + y1 - centroid[1])))
            # Label size follows the module's visible scale.
            font_px = int(round(math.sqrt(clipped.width() * clipped.height())
                                / 14.0))
            font_px = max(10, min(_LABEL_MAX_FONT, font_px))
            candidates[path] = (clipped, color, anchor, font_px)
            char_px = max(5.0, font_px * 0.62)
            avail = clipped.width() - font_px * 1.2
            budgets[path] = max(4, min(_LABEL_MAX_CHARS,
                                       int(avail / char_px)))
        if not candidates:
            overlay.clear_labels()
            return
        # Uniqueness is decided across all active highlights, not only labels
        # currently large enough to be drawn.
        names = module_labels(
            [path for path, _color in self._highlights], max_chars=budgets)
        entries = []
        for path, (rect, color, anchor, font_px) in candidates.items():
            text = names.get(path)
            if text:
                entries.append((path, text, color, rect, anchor, font_px))
        overlay.set_entries(entries)

    def _on_transform_changed(self, _view=None):
        if not hasattr(self, "_detail_timer"):
            return
        if self._kind == "layout":
            if self._cells_item is not None and self._cells_item.isVisible():
                # Keep vector detail up while the view stays within budget;
                # fall back to the raster only when the frame would be too heavy.
                if not self._detail_allowed():
                    self._detail_suspended = True
                    self._cells_item.hide()
            self._sync_base_visibility()
            self._refresh_overlay_visibility()
            self._refresh_labels()
        self._detail_timer.start()

    def _finish_navigation(self):
        self._detail_suspended = False
        self._update_detail_visibility()

    def _ensure_instance_index(self):
        if getattr(self._physical, "_box_index", None) is not None:
            return
        try:
            n = len(self._physical._geom)
        except Exception:
            return
        if n <= 250_000:
            try:
                self._physical._box_index = BoxIndex(
                    self._physical._geom, self._physical.extent,
                    self._physical.grid_size)
            except Exception:
                self._physical._box_index = None
        else:
            self._detail_index_token += 1
            self._index_worker.request(self._physical, self._detail_index_token)

    def _on_index_ready(self, token, index):
        if token != self._detail_index_token:
            return
        self._physical._box_index = index
        if self._cells_item is not None:
            self._cells_item.set_index(index)
            self._sync_detail_layers()
            self._update_detail_visibility()

    def _update_layout_controls(self):
        numeric = self._kind != "layout"
        self._legend.setVisible(numeric)
        # With external controls these widgets belong to the metal toolbar (or are not
        # placed at all); only the physical controls row toggles them here. The two
        # labels are never placed in metal mode, so they must stay explicitly hidden.
        if self._external_controls:
            self.min_label.hide()
            self.max_label.hide()
            for btn in (self.region_btn, self.instance_btn, self.layers_btn,
                        self.labels_btn):
                btn.hide()
            return
        for widget in (self.min_label, self.min_spin,
                       self.max_label, self.max_spin):
            widget.setVisible(numeric)
        usable = (not numeric) and self._boxes and self._selectable
        for btn in (self.region_btn, self.instance_btn):
            btn.setVisible(True)
            btn.setEnabled(usable)
        self.layers_btn.setVisible((not numeric) and bool(self._layer_actions))
        self.labels_btn.setVisible((not numeric) and self._boxes)
        self.region_btn.setToolTip(
            "Drag/click to select tile-aligned regions (region metrics)")
        self.instance_btn.setToolTip(
            "Click/drag on the Layout map to select individual cells" if usable
            else "Instance selection is available on the Layout map")

    def _viewport_point_to_physical(self, pt):
        x0, y0, _x1, y1 = self._physical.extent
        scene_pt = self._view.mapToScene(pt)
        return scene_pt.x(), y0 + y1 - scene_pt.y()

    def _selection_from_viewport_rect(self, rect):
        p0 = self._viewport_point_to_physical(rect.topLeft())
        p1 = self._viewport_point_to_physical(rect.bottomRight())
        return selection_from_points(
            p0[0], p0[1], p1[0], p1[1], self._physical.extent,
            self._physical.grid_size, self._physical.rows, self._physical.cols)

    def _scene_rect_for(self, physical_rect):
        x0, y0, _x1, y1 = self._physical.extent
        rx0, ry0, rx1, ry1 = physical_rect
        return QRectF(rx0, y0 + y1 - ry1, rx1 - rx0, ry1 - ry0).normalized()

    def _remove_rubber(self):
        if self._rubber_item is not None:
            self._view.scene().removeItem(self._rubber_item)
            self._rubber_item = None

    def _on_select_dragged(self, rect):
        """Update the rubber band during a left drag; no statistics yet."""
        if not self._selectable or self._ruler.active:
            return
        scene_rect = self._view.mapToScene(rect).boundingRect()
        if self._rubber_item is None:
            color = (_INSTANCE_COLOR if self._mode == "instances"
                     else _SELECTION_COLOR)
            pen = QPen(color, 2)
            pen.setStyle(Qt.DashLine)
            pen.setCosmetic(True)
            self._rubber_item = QGraphicsRectItem(scene_rect)
            self._rubber_item.setPen(pen)
            self._rubber_item.setBrush(QBrush(Qt.NoBrush))
            self._rubber_item.setZValue(29)
            self._rubber_item.setAcceptedMouseButtons(Qt.NoButton)
            self._view.scene().addItem(self._rubber_item)
        else:
            self._rubber_item.setRect(scene_rect)

    def _on_select_area(self, rect):
        if not self._selectable or self._ruler.active:
            return
        self._remove_rubber()
        if self._mode == "instances" and self._kind == "layout" and self._boxes:
            self._instance_drag(rect)
            return
        selection = self._selection_from_viewport_rect(rect)
        if selection is None or selection.tile_count <= 1:
            self._set_selection(None)
        else:
            self._set_selection(selection)

    def _on_select_pos(self, pt):
        if not self._selectable or self._ruler.active:
            return
        self._remove_rubber()
        if self._mode == "instances" and self._kind == "layout" and self._boxes:
            self._instance_click(pt)
            return
        # A plain click is not a region selection: a single tile's hierarchy
        # tree is meaningless, so it clears the selected region instead.
        self._set_selection(None)

    # -- instance selection -------------------------------------------------
    def _instance_index(self):
        return getattr(self._physical, "_box_index", None)

    def _visible_box_mask(self):
        key = frozenset(self._visible_classes)
        if self._visible_mask_cache is None or key != self._visible_mask_key:
            self._visible_mask_cache = visible_mask(
                self._physical, self._visible_classes)
            self._visible_mask_key = key
        return self._visible_mask_cache

    def _selection_op(self):
        mods = getattr(self._view, "last_modifiers", Qt.NoModifier)
        if mods & Qt.ShiftModifier:
            return "add"
        if mods & Qt.ControlModifier:
            return "remove"
        return "replace"

    def _set_candidates(self, indices):
        arr = np.asarray([] if indices is None else indices, dtype=np.int32)
        self._candidates = arr
        self._candidate_total = int(arr.size)
        self.instance_candidates_changed.emit(arr if arr.size else None)

    def _apply_index_op(self, indices, op):
        if op == "add":
            self._instance_selection.add(indices)
        elif op == "remove":
            self._instance_selection.remove(indices)
        else:
            self._instance_selection.replace(indices)
        self._apply_instance_selection()

    def _instance_click(self, pt):
        index = self._instance_index()
        if index is None:
            self.status_message.emit("Preparing instance index…")
            return
        px, py = self._viewport_point_to_physical(pt)
        vis = self._visible_box_mask()
        x0, y0, x1, y1 = self._physical.extent
        op = self._selection_op()
        resolved_scale = self._detail_shown()
        point_cand = index.point(px, py, mask=vis)
        is_macro = self._physical._is_macro
        macros = (point_cand[is_macro[point_cand]] if point_cand.size
                  else point_cand)
        if macros.size:
            # Macros are always drawn as vector objects, so they are pickable
            # even in the fitted/overview view where individual cells are not.
            if macros.size == 1:
                self._set_candidates(None)
                self._apply_index_op(
                    np.asarray([macros[0]], dtype=np.int32), op)
                return
            total = int(macros.size)
            shown = macros[:_CANDIDATE_LIMIT]
            self._candidates = shown
            self._candidate_total = total
            self.instance_candidates_changed.emit(shown)
            self.status_message.emit(
                f"{total} overlapping macros here — choose a candidate")
            return
        point_cand = point_cand[~is_macro[point_cand]] if point_cand.size else point_cand
        if resolved_scale:
            cand = point_cand
        else:
            scale = max(self._current_scale(), 1e-9)
            radius = 3.0 / scale
            cand = index.rect(px - radius, py - radius, px + radius, py + radius,
                              mask=vis)
            if cand.size:
                cand = cand[~is_macro[cand]]
            if cand.size == 0:
                cand = point_cand
        if cand.size == 0:
            self._set_candidates(None)
            if op == "replace":
                self._instance_selection.clear()
                self._set_focus_bbox(None)
                self._apply_instance_selection()
            return
        if not resolved_scale or cand.size != 1:
            total = int(cand.size)
            shown = cand[:_CANDIDATE_LIMIT]
            self._candidates = shown
            self._candidate_total = total
            self.instance_candidates_changed.emit(shown)
            self.status_message.emit(
                f"{total} instance{'' if total == 1 else 's'} here — "
                "zoom in to select precisely")
            return
        self._set_candidates(None)
        self._apply_index_op(np.asarray([cand[0]], dtype=np.int32), op)

    def _instance_drag(self, rect):
        index = self._instance_index()
        if index is None:
            self.status_message.emit("Preparing instance index…")
            return
        p0 = self._viewport_point_to_physical(rect.topLeft())
        p1 = self._viewport_point_to_physical(rect.bottomRight())
        vis = self._visible_box_mask()
        cand = index.rect(p0[0], p0[1], p1[0], p1[1], mask=vis)
        self._set_candidates(None)
        op = self._selection_op()
        if cand.size == 0 and op == "replace":
            self._instance_selection.clear()
            self._apply_instance_selection()
            return
        self._apply_index_op(cand, op)

    def _apply_instance_selection(self):
        self._refresh_selection_visuals()
        self.instance_selection_changed.emit(self._instance_selection)

    def _refresh_selection_visuals(self):
        active = self._mode == "instances" and self._kind == "layout"
        sel = self._instance_selection.indices if active else np.empty(0, np.int32)
        if self._cells_item is not None:
            self._cells_item.set_selection(sel)
            if self._cells_item.isVisible():
                self._cells_item.update()
        self._selection_token += 1
        self._selection_overlay_item.clear_levels()
        self._selection_marker_overlay_item.clear_levels()
        self._selection_levels_present = False
        self._selection_overlay_mode = None
        self._selection_marker_present = False
        if active and sel.size:
            self._selection_overlay_worker.request(
                self._physical, self._visible_box_mask(),
                [(sel, _INSTANCE_ARGB)], self._selection_token)
        else:
            self._selection_overlay_worker.invalidate()
        self._update_selection_macro_item(active, sel)
        self._refresh_overlay_visibility()

    def _update_selection_macro_item(self, active, sel):
        if self._selection_macro_item is not None:
            self._view.scene().removeItem(self._selection_macro_item)
            self._selection_macro_item = None
        if not active or sel.size == 0 or not self._boxes:
            return
        macro = self._physical._is_macro[sel]
        if not macro.any():
            return
        path = self._path_for_boxes(self._physical._geom[sel[macro]])
        if path is None:
            return
        item = QGraphicsPathItem(path)
        pen = QPen(_INSTANCE_COLOR, 2)
        pen.setCosmetic(True)
        item.setPen(pen)
        item.setBrush(QBrush(Qt.NoBrush))
        item.setZValue(28.5)
        item.setAcceptedMouseButtons(Qt.NoButton)
        self._view.scene().addItem(item)
        self._selection_macro_item = item

    def _on_selection_overlay_ready(self, token, payload):
        if token != self._selection_token:
            return
        kind, data, palette = self._unpack_overlay_payload(payload)
        active = self._mode == "instances" and self._kind == "layout"
        if active and kind == "markers" and data:
            self._selection_overlay_item.clear_levels()
            self._selection_levels_present = False
            self._selection_marker_overlay_item.set_highlight_data(data)
            self._selection_overlay_mode = "markers"
            self._selection_marker_present = True
        elif active and kind == "mip" and data:
            self._selection_marker_overlay_item.clear_levels()
            self._selection_marker_present = False
            self._selection_overlay_item.set_highlight_data(data, palette)
            self._selection_overlay_mode = "mip"
            self._selection_levels_present = True
        else:
            self._selection_overlay_item.clear_levels()
            self._selection_marker_overlay_item.clear_levels()
            self._selection_overlay_mode = None
            self._selection_levels_present = False
            self._selection_marker_present = False
        self._refresh_overlay_visibility()

    def clear_instance_selection(self):
        self._set_candidates(None)
        self._instance_selection.clear()
        self._set_focus_bbox(None)
        self._apply_instance_selection()

    def select_instance_indices(self, indices, op="replace"):
        self._set_candidates(None)
        self._apply_index_op(np.asarray(indices, dtype=np.int32), op)

    def set_selection_mode(self, mode):
        if mode not in ("region", "instances"):
            return
        if mode == "instances" and not (
                self._boxes and self._selectable and self._kind == "layout"):
            self.status_message.emit(
                "Instance selection is available on the Layout map")
            self._sync_mode_buttons()
            return
        if mode == self._mode:
            self._sync_mode_buttons()
            return
        self._mode = mode
        self._set_candidates(None)
        self._sync_mode_buttons()
        self._refresh_selection_visuals()
        if mode == "instances" and self._kind == "layout":
            self._ensure_instance_index()
        self.selection_mode_changed.emit(mode)

    def _sync_mode_buttons(self):
        if not hasattr(self, "region_btn"):
            return
        self.region_btn.setChecked(self._mode == "region")
        self.instance_btn.setChecked(self._mode == "instances")

    def zoom_to_bbox(self, bbox, padding=0.08):
        if bbox is None:
            return
        rx0, ry0, rx1, ry1 = bbox
        if rx1 <= rx0 or ry1 <= ry0:
            return
        self._view.setRange(self._scene_rect_for((rx0, ry0, rx1, ry1)),
                            padding=padding)
        self._detail_timer.start()

    def _set_focus_bbox(self, bbox):
        self._focus_path = None
        self._focus_indices = None
        if self._focus_item is not None:
            self._view.scene().removeItem(self._focus_item)
            self._focus_item = None
        if bbox is None:
            return
        pen = QPen(QColor(0xFF, 0xD4, 0x00), 2)
        pen.setStyle(Qt.DashLine)
        pen.setCosmetic(True)
        item = QGraphicsRectItem(self._scene_rect_for(bbox))
        item.setPen(pen)
        item.setBrush(QBrush(Qt.NoBrush))
        item.setZValue(27)
        item.setAcceptedMouseButtons(Qt.NoButton)
        self._view.scene().addItem(item)
        self._focus_item = item

    def locate_path(self, path):
        """Zoom to a hierarchy's visible cells and leave a focus outline."""
        if not self._boxes:
            return False
        if self._kind != "layout":
            self.set_kind("layout")
        sl = self._physical._slice_for(path)
        idx = np.arange(sl.start, sl.stop, dtype=np.int32)
        if idx.size:
            idx = idx[self._visible_box_mask()[idx]]
        if idx.size == 0:
            self._set_focus_bbox(None)
            self.status_message.emit(f"No visible instances under {path}")
            return False
        g = self._physical._geom[idx]
        bbox = (float(g[:, 0].min()), float(g[:, 1].min()),
                float(g[:, 2].max()), float(g[:, 3].max()))
        self._set_focus_bbox(bbox)
        self._focus_path = path
        self.zoom_to_bbox(bbox)
        self.status_message.emit(f"Located {path}")
        return True

    def locate_instance_text(self, text, limit=_CANDIDATE_LIMIT):
        """Exact or prefix leaf-instance lookup -> select and zoom."""
        if not self._boxes:
            return 0
        vis = self._visible_box_mask()
        idx, total = find_instances(
            self._physical, text, limit=limit, mask=vis)
        if total == 0:
            self._set_candidates(None)
            self.status_message.emit(f"No instance matches {text!r}")
            return 0
        if self._kind != "layout":
            self.set_kind("layout")
        if self._mode != "instances":
            self.set_selection_mode("instances")
        if idx.size == 0:
            self._set_candidates(None)
            self.status_message.emit("Matching instances are hidden by layer filters")
            return 0
        idx = np.asarray(idx, dtype=np.int32)
        self.select_instance_indices(idx, "replace")
        g = self._physical._geom[idx]
        bbox = (float(g[:, 0].min()), float(g[:, 1].min()),
                float(g[:, 2].max()), float(g[:, 3].max()))
        self._set_focus_bbox(bbox)
        self._focus_indices = idx.copy()
        self.zoom_to_bbox(bbox)
        if total == 1:
            self.status_message.emit(f"Selected {self._physical._leaf_paths[idx[0]]}")
        else:
            self.status_message.emit(
                f"{total} instances match; selected {idx.size}")
        return total

    def _on_layer_action(self, _checked=False):
        if self._syncing_layer_actions:
            return
        self.set_visible_classes({
            key for key, action in self._layer_actions.items()
            if action.isChecked()})

    def _sync_layer_actions(self):
        self._syncing_layer_actions = True
        try:
            for key, action in self._layer_actions.items():
                action.blockSignals(True)
                action.setChecked(key in self._visible_classes)
                action.blockSignals(False)
        finally:
            self._syncing_layer_actions = False

    def _prune_focus(self, vis):
        if self._focus_item is None:
            return
        keep = True
        if self._focus_path is not None:
            sl = self._physical._slice_for(self._focus_path)
            keep = bool(vis[sl].any())
        elif self._focus_indices is not None:
            idx = self._focus_indices
            keep = bool(idx.size and vis[idx].any())
            if keep:
                self._focus_indices = idx[vis[idx]]
        if not keep:
            self._set_focus_bbox(None)

    def set_visible_classes(self, classes):
        new = set(classes)
        if not self._boxes or new == self._visible_classes:
            return
        self._visible_classes = new
        self._visible_mask_cache = None
        self._visible_mask_key = None
        self._sync_layer_actions()
        self._shadow_pixmap_cache = None
        self._shadow_key = None
        vis = self._visible_box_mask()

        selection_changed = False
        old_sel = self._instance_selection.indices
        if old_sel.size:
            keep = old_sel[vis[old_sel]]
            if keep.size != old_sel.size:
                self._instance_selection.replace(keep)
                selection_changed = True

        old_cand = self._candidates
        if old_cand.size:
            keep = old_cand[vis[old_cand]]
            if keep.size != old_cand.size:
                hidden = old_cand.size - keep.size
                if keep.size:
                    self._candidates = keep
                    self._candidate_total = max(
                        0, self._candidate_total - hidden)
                    self.instance_candidates_changed.emit(keep)
                else:
                    self._set_candidates(None)

        self._prune_focus(vis)
        self.refresh()
        if (selection_changed and self._mode == "instances"
                and self._kind == "layout"):
            self._refresh_selection_visuals()
            self.instance_selection_changed.emit(self._instance_selection)
        if self._highlights or self._group_highlights:
            self._reapply_highlights(sync_detail=False)

    def _set_selection(self, selection):
        """Draw the persistent outline and notify the window; None clears."""
        if self._sel_item is not None:
            self._view.scene().removeItem(self._sel_item)
            self._sel_item = None
        if selection is not None:
            pen = QPen(_SELECTION_COLOR, 2)
            pen.setCosmetic(True)
            item = QGraphicsRectItem(self._scene_rect_for(selection.rect))
            item.setPen(pen)
            item.setBrush(QBrush(_SELECTION_FILL))
            item.setZValue(30)   # above contours (20)
            item.setAcceptedMouseButtons(Qt.NoButton)
            self._view.scene().addItem(item)
            self._sel_item = item
        self.region_selected.emit(selection)

    def clear_selection(self):
        """Clear the active selection (instance or region)."""
        if not self._selectable:
            return
        self._remove_rubber()
        if self._mode == "instances" and self._kind == "layout":
            self.clear_instance_selection()
        else:
            self._set_selection(None)

    def _flip_y(self, x, y):
        x0, y0, _x1, y1 = self._physical.extent
        return QPointF(x, y0 + y1 - y)

    def _build_boundaries(self):
        """One polygon item per block boundary, built once (the geometry never changes)."""
        top = getattr(self._physical, "top_name", None)
        for name, pts in self._physical.boundary_polys:
            poly = QPolygonF([self._flip_y(x, y) for (x, y) in pts])
            item = QGraphicsPolygonItem(poly)
            # The die outline is brighter than the sub-block ones. On a dark map "outside the
            # die" and "inside with no metal" are the same colour, so the edge is the only
            # thing separating them.
            item.setPen(QPen(QColor(0xE8, 0xEE, 0xF2) if name == top
                             else QColor(0x5A, 0x6A, 0x7A), 0))
            item.setBrush(QBrush(Qt.NoBrush))
            item.setZValue(10)
            item.setAcceptedMouseButtons(Qt.NoButton)
            self._view.scene().addItem(item)
            self._boundary_items.append(item)

    # -- hierarchy contour overlay ----------------------------------------
    def toggle_contour(self, path: str):
        """Show the contour for ``path``; click again (same path) hides it.

        The contour is computed on a background worker so the GUI stays
        responsive; the dashed overlay appears when the result arrives. Clicking
        the same node again clears it immediately (a stale result is discarded).

        A no-op for a source with no contours - the metal grids have no instance boxes to
        outline. Nothing reaches here in metal mode anyway, since the tree that would call
        it is not shown, but a no-op is cheaper to reason about than an unreachable one.
        """
        if self._kind == "layout":
            self.status_message.emit("Contour is not shown on the Layout map")
            return
        if not self._contour_enabled:
            return
        if not getattr(self._physical, "contour_enabled", True):
            self.status_message.emit("Contour computation disabled")
            return
        if self._contour_path == path:
            self._clear_contour()
            self.status_message.emit("")
            return
        self._clear_contour()
        self._contour_path = path
        self._contour_token += 1
        self.status_message.emit(f"Computing contour for {path}…")
        self._contour_worker.request(self._physical, path, self._contour_token)

    def _on_contour_ready(self, path, token, loops):
        """Draw the computed contour unless a newer selection superseded it."""
        if token != self._contour_token or path != self._contour_path:
            return  # stale result from an older click
        path_geom = QPainterPath()
        for loop in loops:
            pts = [self._flip_y(x, y) for (x, y) in loop]
            if not pts:
                continue
            path_geom.moveTo(pts[0])
            for pt in pts[1:]:
                path_geom.lineTo(pt)
        if not path_geom.isEmpty():
            item = QGraphicsPathItem(path_geom)
            pen = QPen(QColor(0xFF, 0xD4, 0x00), 2)
            pen.setStyle(Qt.DashLine)
            item.setPen(pen)
            item.setBrush(QBrush(Qt.NoBrush))
            item.setZValue(20)  # above boundary outlines (z=10)
            item.setAcceptedMouseButtons(Qt.NoButton)
            self._view.scene().addItem(item)
            self._contour_items.append(item)
        self._update_contour_visibility()
        self.status_message.emit(f"Contour: {path}")

    def _update_contour_visibility(self):
        visible = self._kind != "layout"
        for item in self._contour_items:
            item.setVisible(visible)

    def _clear_contour(self):
        self._contour_worker.invalidate()
        for it in self._contour_items:
            self._view.scene().removeItem(it)
        self._contour_items = []
        self._contour_path = None

    def _map_scene_rect(self):
        """The die's scene rect; rulers must not widen what Fit frames."""
        return self._pix_item.sceneBoundingRect()

    def refresh(self):
        x0, y0, x1, y1 = self._physical.extent
        if self._kind == "layout":
            self._ensure_highlight_macro_items()
            pixmap = self._layout_pixmap()
            if pixmap is not None:
                self._pix_item.setPixmap(pixmap)
            self._pix_item.setPos(QPointF(
                x0, y1 - self._pix_item.pixmap().height()
                * self._physical._layout_pixel))
            self._pix_item.setOffset(QPointF(0, 0))
            self._pix_item.setScale(self._physical._layout_pixel)
            self._pix_item.setTransformationMode(Qt.FastTransformation)
            if self._macro_item is not None:
                self._macro_item.setVisible(CLASS_MACRO in self._visible_classes)
            for item in self._highlight_macro_items:
                item.setVisible(CLASS_MACRO in self._visible_classes)
            self._sync_detail_layers()
        else:
            cache_key = (self._kind, self._lo, self._hi)
            pixmap = self._heat_pixmap_cache.get(cache_key)
            if pixmap is None:
                arr = self._physical.heat(self._kind)
                img = grid_to_image(arr, self._lo, self._hi).mirrored(False, True)
                pixmap = QPixmap.fromImage(img)
                self._heat_pixmap_cache[cache_key] = pixmap
                while len(self._heat_pixmap_cache) > _HEAT_PIXMAP_CACHE_MAX:
                    self._heat_pixmap_cache.popitem(last=False)
            else:
                self._heat_pixmap_cache.move_to_end(cache_key)
            self._pix_item.setPixmap(pixmap)
            self._pix_item.setPos(QPointF(
                x0, y1 - pixmap.height() * self._physical.grid_size))
            self._pix_item.setOffset(QPointF(0, 0))
            self._pix_item.setScale(self._physical.grid_size)
            self._pix_item.setTransformationMode(Qt.FastTransformation)
            if self._macro_item is not None:
                self._macro_item.setVisible(False)
            for item in self._highlight_macro_items:
                item.setVisible(False)
        self._update_contour_visibility()
        if self._focus_item is not None:
            self._focus_item.setVisible(self._kind == "layout")
        self._update_detail_visibility()
        self._view.updateBoundingRect(self._map_scene_rect())
        if self._needs_initial_fit:
            self._needs_initial_fit = False
            self._fit()

    def _fit(self):
        self._view.updateBoundingRect(self._map_scene_rect())
        self._view.fit()


    def shutdown_workers(self):
        for name in ("_contour_worker", "_overlay_worker", "_index_worker",
                     "_selection_overlay_worker"):
            worker = getattr(self, name, None)
            if worker is not None:
                worker.shutdown()

    def closeEvent(self, event):
        self.shutdown_workers()
        super().closeEvent(event)


class LegendWidget(QWidget):
    """A vertical thermal legend overlaid on the layout view.

    Paints a navy(0) -> near-white(1) gradient bar (the INNOVUS ramp) with value ticks
    at 0/25/50/75/100% of the current (lo, hi) range. It is a child widget of the
    graphics view (not a scene item), so pan / zoom / fit never move it.
    """

    _W = 92
    _H = 200
    _BAR_W = 18
    _BAR_X = 6
    _TOP = 8
    _BOTTOM = 190

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lo = 0.0
        self._hi = 1.0
        self.setFixedSize(self._W, self._H)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def set_range(self, lo, hi):
        self._lo = lo
        self._hi = hi
        self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))  # readable backdrop
        bar_h = self._BOTTOM - self._TOP

        for y in range(self._TOP, self._BOTTOM):
            t = 1.0 - (y - self._TOP) / max(1, bar_h - 1)
            p.setPen(QColor(*thermal_color(t)))
            p.drawLine(self._BAR_X, y, self._BAR_X + self._BAR_W, y)

        p.setPen(QColor(0xE8, 0xEE, 0xF2))
        p.drawRect(self._BAR_X, self._TOP, self._BAR_W, bar_h)

        for f in (0.0, 0.25, 0.5, 0.75, 1.0):
            y = self._BOTTOM - int(round(f * bar_h))  # 0% at bottom, 100% at top
            val = self._lo + f * (self._hi - self._lo)
            p.setPen(QColor(0xE8, 0xEE, 0xF2))
            p.drawLine(self._BAR_X + self._BAR_W, y, self._BAR_X + self._BAR_W + 4, y)
            p.setPen(QColor(255, 255, 255))
            p.drawText(self._BAR_X + self._BAR_W + 7, y + 4, f"{val:.3g}")
        p.end()
