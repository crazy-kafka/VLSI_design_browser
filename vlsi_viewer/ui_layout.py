"""Layout view: 2-D heat map + boundary outlines, driven by GenericGraphicsView."""
import json
from collections import OrderedDict

from PyQt5.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import (
    QBrush, QColor, QIcon, QImage, QKeySequence, QPainter, QPainterPath, QPen,
    QPixmap, QPolygonF,
)
from PyQt5.QtWidgets import (
    QColorDialog, QComboBox, QDoubleSpinBox, QFrame, QGraphicsPathItem,
    QGraphicsPixmapItem, QGraphicsPolygonItem, QGraphicsRectItem, QHBoxLayout,
    QLabel, QPushButton, QShortcut, QSizePolicy, QToolButton, QVBoxLayout,
    QWidget,
)

from . import icons, theme
from .genericView import GenericGraphicsView
from .heatmap import grid_to_image, thermal_color
from .layout_map import composite_shadow, shadow_argb
from .physical import PhysicalData
from .region import selection_from_points
from .ruler import MODES, RULER_PRESET_COLORS, SNAP_PIXELS, RulerTool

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
        self._last_shadow_pixmap = None
        self._shadow_shown = False
        self._shadow_token = 0
        self._shadow_ready_token = None
        self._shadow_pending = False
        self._highlight_status_active = False
        self._heat_pixmap_cache = OrderedDict()
        self._highlights = []            # [(path, QColor)], depth-sorted
        self._group_highlights = []      # [(InstanceGroupDef, QColor)], list order
        self._highlight_macro_items = []
        self._macro_items_key = None
        self._non_macro_mask = (
            ~physical._is_macro if hasattr(physical, "_is_macro") else None)
        self._macro_item = None if self._fixed_ratio else self._build_macro_item()
        self._boundary_items = []
        self._build_boundaries()
        self._contour_items = []
        self._contour_path = None
        self._contour_token = 0
        from .model import ContourWorker, ShadowWorker
        self._contour_worker = ContourWorker()
        self._contour_worker.contour_ready.connect(self._on_contour_ready)
        self._shadow_worker = ShadowWorker()
        self._shadow_worker.shadow_ready.connect(self._on_shadow_ready)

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
        """Create a vertical legend widget pinned to the view's top-right."""
        self._legend = LegendWidget(self._view)
        self._view.installEventFilter(self)
        self._position_legend()

    def _position_legend(self):
        m = 8
        self._legend.move(self._view.width() - self._legend.width() - m, m)

    def eventFilter(self, obj, ev):
        if obj is self._view and ev.type() == QEvent.Resize:
            self._position_legend()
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
        if self._kind != "layout":
            self._ranges[self._kind] = (self._lo, self._hi)  # remember where we came from
        self._kind = kind
        if kind != "layout":
            saved = self._ranges.get(kind)
            if saved is None:
                self._autoset_range()   # first visit to this map: derive from the data
            else:
                self._set_range(*saved)  # revisit: restore what the user left behind
        self._update_layout_controls()
        self.refresh()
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
            else:
                val = self._physical.heat(self._kind)[iy, ix]
                text = f"x={px:.2f}  y={py:.2f}   {self._kind}[{iy},{ix}] = {val:.3f}"
        else:
            ix, iy = -1, -1
            text = f"x={px:.2f}  y={py:.2f}"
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
        """Recolour hierarchies and instance groups in the Layout map.

        ``highlights`` are ``(path, QColor)`` hierarchies, deeper paths painted
        last so a nested highlight wins. ``group_highlights`` are
        ``(InstanceGroupDef, QColor)`` pairs painted after the hierarchy
        highlights in list order (later wins). An equal configuration is a
        no-op, which keeps the cached pixmap object.
        """
        new = [(str(path), QColor(color)) for path, color in highlights]
        new.sort(key=lambda item: item[0].count("/"))
        new_groups = [(group, QColor(color)) for group, color in group_highlights]
        if new == self._highlights and new_groups == self._group_highlights:
            return
        self._highlights = new
        self._group_highlights = new_groups
        self._shadow_token += 1
        self._shadow_pixmap_cache = None
        self._shadow_ready_token = None
        self._macro_items_key = None
        self._highlight_status_active = True
        self.highlight_render_started.emit()
        if self._kind == "layout":
            self._ensure_highlight_macro_items()
            self.refresh()
        else:
            self._clear_highlight_macro_items()
            # No Layout render is needed now; any older in-flight result is stale.
            self._shadow_pending = False
        if not self._shadow_pending:
            self._finish_highlight_render()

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
            item.setVisible(self._kind == "layout")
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

    def _shadow_pixmap(self):
        """Synchronous shadow pixmap for the current highlights (cached)."""
        if (self._shadow_ready_token == self._shadow_token
                and self._shadow_pixmap_cache is not None):
            return self._shadow_pixmap_cache
        mask = self._physical._layout_mask
        if self._highlights or self._group_highlights:
            argb = composite_shadow(
                mask, self._physical._geom, self._non_macro_mask,
                self._physical.extent, self._physical._layout_pixel,
                self._highlight_layers())
        else:
            argb = shadow_argb(mask)
        height, width = mask.shape
        img = QImage(argb.data, width, height, width * 4,
                     QImage.Format_ARGB32).mirrored(False, True)
        pixmap = QPixmap.fromImage(img)
        self._shadow_pixmap_cache = pixmap
        self._shadow_ready_token = self._shadow_token
        if self._shadow_pending:
            self._finish_highlight_render()
        return pixmap

    def _layout_pixmap(self):
        """The pixmap to show for the Layout map, scheduling work when it is not ready."""
        if (self._shadow_ready_token == self._shadow_token
                and self._shadow_pixmap_cache is not None):
            return self._shadow_pixmap_cache
        if not self._shadow_shown:
            return self._shadow_pixmap()
        self._request_shadow()
        return self._last_shadow_pixmap

    def _request_shadow(self):
        if self._shadow_worker.is_current(self._shadow_token):
            return
        self._shadow_pending = True
        if ((self._highlights or self._group_highlights)
                and not self._highlight_status_active):
            self._highlight_status_active = True
            self.highlight_render_started.emit()
        self._shadow_worker.request(self._physical, self._non_macro_mask,
                                    self._highlight_layers(), self._shadow_token)

    def _finish_highlight_render(self):
        self._shadow_pending = False
        if self._highlight_status_active:
            self._highlight_status_active = False
            self.highlight_render_finished.emit()

    def _on_shadow_ready(self, token, width, height, argb):
        """Install a background composite unless a newer highlight superseded it."""
        if token != self._shadow_token:
            return
        if self._shadow_pixmap_cache is not None:
            self._finish_highlight_render()
            return
        img = QImage(argb.data, width, height, width * 4,
                     QImage.Format_ARGB32).mirrored(False, True)
        pixmap = QPixmap.fromImage(img)
        self._shadow_pixmap_cache = pixmap
        self._shadow_ready_token = token
        if self._kind == "layout":
            self._pix_item.setPixmap(pixmap)
            self._shadow_shown = True
            self._last_shadow_pixmap = pixmap
        self._finish_highlight_render()

    def _update_layout_controls(self):
        numeric = self._kind != "layout"
        self._legend.setVisible(numeric)
        # With external controls these widgets belong to the metal toolbar (or are not
        # placed at all); only the physical controls row toggles them here. The two
        # labels are never placed in metal mode, so they must stay explicitly hidden.
        if self._external_controls:
            self.min_label.hide()
            self.max_label.hide()
            return
        for widget in (self.min_label, self.min_spin,
                       self.max_label, self.max_spin):
            widget.setVisible(numeric)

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
            pen = QPen(_SELECTION_COLOR, 2)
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
        self._set_selection(self._selection_from_viewport_rect(rect))

    def _on_select_pos(self, pt):
        if not self._selectable or self._ruler.active:
            return
        self._remove_rubber()
        px, py = self._viewport_point_to_physical(pt)
        self._set_selection(selection_from_points(
            px, py, px, py, self._physical.extent,
            self._physical.grid_size, self._physical.rows, self._physical.cols))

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
        """Clear the selected region, if this view is selectable."""
        if not self._selectable:
            return
        self._remove_rubber()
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
                self._shadow_shown = True
                self._last_shadow_pixmap = pixmap
            self._pix_item.setPos(QPointF(x0, y0))
            self._pix_item.setOffset(QPointF(0, 0))
            self._pix_item.setScale(self._physical._layout_pixel)
            self._pix_item.setTransformationMode(Qt.FastTransformation)
            if self._macro_item is not None:
                self._macro_item.setVisible(True)
            for item in self._highlight_macro_items:
                item.setVisible(True)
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
            self._pix_item.setPos(QPointF(x0, y0))
            self._pix_item.setOffset(QPointF(0, 0))
            self._pix_item.setScale(self._physical.grid_size)
            self._pix_item.setTransformationMode(Qt.FastTransformation)
            if self._macro_item is not None:
                self._macro_item.setVisible(False)
            for item in self._highlight_macro_items:
                item.setVisible(False)
        self._update_contour_visibility()
        self._view.updateBoundingRect(self._map_scene_rect())
        if self._needs_initial_fit:
            self._needs_initial_fit = False
            self._fit()

    def _fit(self):
        self._view.updateBoundingRect(self._map_scene_rect())
        self._view.fit()


    def shutdown_workers(self):
        for name in ("_contour_worker", "_shadow_worker"):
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
