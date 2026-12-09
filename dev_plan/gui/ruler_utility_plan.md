# Ruler Utility on the Layout Map

## Context

`dev_plan/gui/ruler_utility.md` asks for a measurement ruler on the layout map: toggled by
"K" or a ruler button, with a dropdown for Manhattan (default), Euclidean, and Circle
rulers; yellow, and the top-most layer in the graphics scene.

The app is PyQt5. Both physical and metal modes render through `LayoutView`
(`vlsi_viewer/ui_layout.py`), which wraps one `GenericGraphicsView`
(`vlsi_viewer/genericView.py`). Scene coordinates are **microns** and Y-flipped for
display; `_flip_y` / `_viewport_point_to_physical` handle mapping, and distances are
unaffected by the flip. Existing overlay z-order: boundaries 10, contour 20, rubber band
29, selection 30; the ruler therefore belongs at z=40 (labels 41). No ruler/measure code
exists today.

User decisions:
- Available in **both** physical and metal modes.
- Manhattan shows an **L-shaped path with separate ΔX and ΔY labels**; a later
  refinement adds the `|ΔX| + |ΔY|` total at the far end (see Refinements).
- **Multiple** completed rulers persist.
- Gesture is **click, move, click**.
- Toggling ruler mode off **or Escape** clears all rulers.

## Approach

Add a small state class `RulerTool` in a new `vlsi_viewer/ruler.py`. It owns the scene
items, receives already-converted scene-space `QPointF`s, and has no signals and no view
reference. `LayoutView` owns one instance plus the toolbar widgets and routes existing
view signals to it. `MainWindow` only places the widgets in the two toolbars and owns the
Escape dispatcher. `genericView.py` is not touched.

## Changes

### 1. New `vlsi_viewer/ruler.py`

Module constants:
```python
RULER_COLOR = QColor(0xFF, 0xD4, 0x00)   # the app's existing yellow overlay colour
_Z_RULER = 40                            # above selection (30)
_Z_LABEL = 41
MODES = (("manhattan", "Manhattan"), ("euclidean", "Euclidean"), ("circle", "Circle"))

_TICK_FRAC = 0.15                        # minor tick length / nice step
_CAP_FRAC = 0.30                         # end cap length / nice step

def _fmt(value):                         # three decimal places, no unit
    return f"{abs(value):.3f}"
```

Refinement: labels are unitless with exactly three decimal places (see the
Refinements section at the end).

`RulerTool(scene: QGraphicsScene)` — plain class, no QObject:
- State: `_active` (False), `_mode` ("manhattan"), `_anchor` (`QPointF | None`),
  `_draft` (items of the in-progress ruler), `_completed` (list of item lists, one per
  finished ruler).
- API: `active` property, `set_active(on)`, `set_mode(key)`, `on_click(pt)`,
  `on_move(pt)`, `clear()`.
- State machine:
  - inactive: `on_click`/`on_move` no-op.
  - active, no anchor: first click sets `_anchor` and creates draft items; preview is
    rendered at zero size until the mouse moves.
  - active, anchored: `on_move` updates draft geometry/labels; next click finalizes at
    the clicked point, appends the draft list to `_completed`, resets for the next ruler.
  - `set_active(False)`: `clear()`.
  - `set_mode(new)`: discards an in-progress draft (item composition differs per mode),
    keeps completed rulers.
  - `clear()`: removes draft and all completed items; leaves `_active` unchanged.
- Shared item helpers:
  - Geometry: `QGraphicsLineItem` / `QGraphicsPathItem` / `QGraphicsEllipseItem` with a
    cosmetic 2 px `QPen(RULER_COLOR)`, `setZValue(40)`,
    `setAcceptedMouseButtons(Qt.NoButton)`.
  - Labels: `QGraphicsSimpleTextItem`, 9 pt bold, yellow brush,
    `QGraphicsItem.ItemIgnoresTransformations` (constant readability across zoom),
    `setZValue(41)`, `NoButton`.
- Geometry per mode (scene coordinates = microns). Every ruler also owns one
  `QGraphicsPathItem` tick layer, so the group order is
  `[main geometry, tick path, *extra geometry, labels]` (only circle has an extra
  geometry item, its radius line):
  - **Manhattan**, anchor `A`, cursor `B`: one `QGraphicsPathItem` through
    `A → (B.x, A.y) → B` (horizontal leg first). ΔX label at the horizontal midpoint with
    `f"ΔX = {_fmt(abs(B.x-A.x))}"`; ΔY label at the vertical midpoint with
    `f"ΔY = {_fmt(abs(B.y-A.y))}"`; total label at `B` with
    `f"total = {_fmt(abs(B.x-A.x) + abs(B.y-A.y))}"`.
  - **Euclidean**: one line `A–B`; label at the midpoint, `f"d = {_fmt(length)}"`
    (`QLineF.length()`).
  - **Circle**: center `A`, radius `|AB|`; `QGraphicsEllipseItem` rect
    `(cx-r, cy-r, 2r, 2r)`; a `QGraphicsLineItem` radius line `A–B` carries the ticks;
    label at the radius midpoint, `f"r = {_fmt(r)}"`.
- `_cancel_draft()` removes draft items and resets `_anchor`; `clear()` additionally
  removes every completed group.

### 2. `vlsi_viewer/ui_layout.py`

Imports: `QKeySequence` (QtGui), `QShortcut`, `QToolButton` (QtWidgets), and
`from .ruler import RulerTool`.

In `__init__` (replacing the wiring around lines 86–92):
```python
self._view = GenericGraphicsView(self)
self._view.enableFitKet(Qt.Key_F)
self._ruler = RulerTool(self._view.scene())
self._build_ruler_controls()

self._view.sigSceneMouseMoved.connect(self._on_hover)
self._view.sigSceneMouseMoved.connect(self._ruler.on_move)
self._view.sigSelectPos.connect(self._on_ruler_click)     # both modes
if selectable:
    ... existing dragged/area/pos connections ...
self._ruler_key = QShortcut(QKeySequence(Qt.Key_K), self._view)
self._ruler_key.setContext(Qt.WidgetWithChildrenShortcut)
self._ruler_key.setAutoRepeat(False)
self._ruler_key.activated.connect(self.ruler_btn.toggle)
```
The view-scoped shortcut fires only when the map view has focus, so typing "k" in the
search box or tree type-ahead is unaffected. The checkable button is the single source of
truth; nothing else sets its checked state, avoiding signal recursion.

`_build_ruler_controls()`:
- `ruler_btn = QToolButton()`: text `"Ruler"`, `setCheckable(True)`,
  `setToolButtonStyle(Qt.ToolButtonTextOnly)` (the project has no icons),
  tooltip `"Measure on the map (K): click anchor, move, click to finish"`;
  `toggled` → `_on_ruler_toggled`.
- `ruler_mode_combo = QComboBox()`: `addItem(label, key)` from `MODES`, so
  `currentData()` gives a stable key; `currentIndexChanged` → `_on_ruler_mode`.

Handlers:
- `_on_ruler_toggled(active)`: `self._remove_rubber()` then `self._ruler.set_active(active)`.
- `_on_ruler_mode(_index)`: `self._ruler.set_mode(self.ruler_mode_combo.currentData())`.
- `_on_ruler_click(viewport_pt)`: if `self._ruler.active`, call
  `self._ruler.on_click(self._view.mapToScene(viewport_pt))`.
- Public helpers: `ruler_active` property and `clear_rulers()`.

Gate the existing selection handlers while the ruler is active:
```python
def _on_select_dragged(self, rect):
    if not self._selectable or self._ruler.active:
        return
    ...
```
Same guard in `_on_select_area` and `_on_select_pos`. In physical mode both the ruler slot
and the selection slot receive a click, and the guard keeps them exclusive; in metal mode
only the ruler slot is connected (`selectable=False`).

**Fit isolation:** `GenericGraphicsView.updateBoundingRect()` defaults to the whole
scene's items, so rulers drawn outside the die would silently expand the Fit target.
Add `_map_scene_rect()` returning `self._pix_item.sceneBoundingRect()` and pass it to
`updateBoundingRect(...)` in both `refresh()` and `_fit()`. This preserves current Fit
behaviour for the die/boundaries/contours and makes rulers unable to change it.

Ruler items are scene items, so they survive `refresh()`/map-kind switches automatically.

### 3. `vlsi_viewer/ui_main.py`

`_build_toolbar()` (serves physical and single/compare): at the end of the controls,
guarded because single/compare have no `LayoutView`:
```python
if self._layout is not None:
    tb.addSeparator()
    tb.addWidget(self._layout.ruler_btn)
    tb.addWidget(self._layout.ruler_mode_combo)
```

`_build_metal_toolbar()`: insert the ruler controls between `fit_btn` and the existing
separator, keeping `peak_label` as the toolbar's **last** item (the
`test_the_peak_readout_is_not_clipped` expectation depends on it):
```python
tb.addWidget(self._layout.fit_btn)
tb.addSeparator()
tb.addWidget(self._layout.ruler_btn)
tb.addWidget(self._layout.ruler_mode_combo)
tb.addSeparator()
tb.addWidget(self._panel.peak_label)
```

Escape: remove the physical-only shortcut at lines 127–128 and create one common block
after the mode branches:
```python
if self._layout is not None:
    self._escape = QShortcut(QKeySequence(Qt.Key_Escape), self)
    self._escape.activated.connect(self._on_escape)
```
```python
def _on_escape(self):
    if self._layout is None:
        return
    if self._layout.ruler_active:
        self._layout.clear_rulers()   # mode stays active
    else:
        self._layout.clear_selection()  # existing physical behaviour; no-op in metal
```

### 4. Tests

New `tests/test_ruler.py` following the existing offscreen convention
(`QT_QPA_PLATFORM=offscreen` before PyQt imports, module-scoped `QApplication` fixture,
plain pytest, no pytest-qt). Duplicate the small `_tiny_physical` helper (extent 20×20,
grid 4) locally.

Pure `RulerTool` tests (drive `on_click`/`on_move` with exact `QPointF`s):
1. Manhattan `(2,17) → (12,12)`: path has 3 elements at `(2,17)`, `(12,17)`, `(12,12)`;
   labels exactly `"ΔX = 10.000"`, `"ΔY = 5.000"`, `"total = 15.000"`; the total sits
   at `(12,12)`; tick path has 30 elements; draft empty, one completed ruler.
2. Euclidean `(0,20) → (3,16)`: line endpoints; label `"d = 5.000"`; tick path has
   22 elements.
3. Circle center `(2,18)`, cursor `(5,18)`: ellipse rect `(-1,15,6,6)`; radius line
   `(2,18)–(5,18)`; label `"r = 3.000"` at `(3.5,18)`; tick path has 32 elements.
4. Two finalized rulers both persist (`len(_completed) == 2`; all items still in a scene).
5. `set_active(False)` removes draft + completed; every captured item's `scene()` is None.
6. Switching mode cancels the draft but keeps completed rulers; next ruler uses new mode.
7. Second click at the anchor finalizes a zero-length ruler (`0.000`, empty tick paths).
8. Every item: z 40/41, `NoButton`, yellow pen/brush; labels have
   `ItemIgnoresTransformations`.

`LayoutView` integration:
9. Button is checkable; combo items/data are Manhattan/manhattan, Euclidean/euclidean,
   Circle/circle; checking activates and switching index changes `_ruler._mode`.
10. K shortcut: parent is the view, context is `WidgetWithChildrenShortcut`, key is K;
    emitting `activated` flips button and tool state.
11. Click/move/click through `sigSelectPos`/`sigSceneMouseMoved` reaches the tool and
    completes a ruler.
12. Region selection is suppressed while the ruler is active (no `region_selected`, no
    `_sel_item`, no `_rubber_item`); it works again after deactivating.
13. Rulers survive `refresh()` and a ruler outside the die does not change
    `_view.boundingRect` (still the pixmap rect), including after `_fit()`.
14. Non-selectable view (`external_controls=True, selectable=False`, the metal code path)
    supports measuring.
15. `clear_rulers()` empties the scene but leaves ruler mode active.

`MainWindow`:
16. Physical toolbar contains `_layout.ruler_btn` and `ruler_mode_combo`.
17. `MainWindow(design)` and compare mode add no ruler controls (`_layout is None`).
18. `_on_escape()` clears rulers but keeps ruler mode/button active.
19. `_on_escape()` with the ruler off still clears the region selection (existing
    behaviour preserved).

Update `tests/test_metal_gui.py`:
- `test_metal_mode_has_no_hierarchy_toolbar` asserts
  `toolbar.findChildren(QComboBox) == []` (around line 82). The ruler combo is now a
  legitimate toolbar child; change the assertion to
  `== [window._layout.ruler_mode_combo]` and update the docstring.
- Add `test_ruler_controls_are_in_the_metal_toolbar` (button + combo present; checking
  the button sets `ruler_active`).

### 5. Documentation (required by CLAUDE.md §5)

After implementation, record the plan/as-built in `dev_plan/gui/ruler_utility_plan.md`
and add a `## GUI (gui/)` section to `dev_plan/README.md` indexing
`ruler_utility.md` (requirements) and `ruler_utility_plan.md` (current plan).

## Edge-case decisions

| Case | Behaviour |
|---|---|
| Click outside the die | Allowed; measurement is in scene microns. Fit is unaffected. |
| Left drag while ruler active | Ignored (no anchor, no region selection). |
| Toggle off | Clears draft + all completed rulers. |
| Escape while active | Clears draft + all completed rulers; ruler mode stays active/checked. |
| Escape while inactive | Existing physical clear-selection; metal no-op. |
| Mode switch mid-measurement | Draft discarded, completed rulers kept. |
| Map kind / layer switch | Rulers persist (scene items; refresh only rebuilds map). |
| Zero-length click | Finalized as a `0.00` ruler with an empty tick path (uniform state machine). |
| Middle-drag pan / wheel zoom | Unaffected; ruler items are scene-attached with cosmetic pens. |

## Verification

Automated (serial, as the project's README requires):
```bash
python -m pytest tests/test_ruler.py -q
python -m pytest tests/test_gui_smoke.py tests/test_metal_gui.py -q
python -m pytest -q
```

Manual:
```bash
python quickstart.py physical
python quickstart.py metal
```
Check: K and the toolbar button both toggle; Manhattan draws the L-path with unitless
three-sig-fig ΔX/ΔY plus the total at the far end, with minor ticks and stronger caps;
Euclidean shows a straight distance; Circle expands and shows radius; two rulers remain;
Escape clears them; toggling off clears them; region selection still works after leaving
ruler mode; labels stay a constant size while zooming; wheel zoom and middle-button pan
still work; in metal mode rulers survive layer/map changes and Fit still frames the die.

## Known limitations

- K is view-scoped: it only works while the map has focus (deliberate, so it cannot steal
  typed text). The toolbar button always works.
- Labels are fixed-size with no collision avoidance; very short measurements can overlap.
- Yellow-on-yellow contrast over the heat ramp's bright band is possible (the spec fixes
  yellow); a dark label backdrop would be a follow-up if visual review requires it.

## Refinements (2026-12-09): unitless labels, Manhattan total, tick marks

User-requested changes after the initial implementation:

1. Labels drop the `"um"` unit and keep their prefixes.
2. Every distance shows exactly three decimal places.
3. Manhattan adds `total = |ΔX| + |ΔY|` at the L's final point.
4. Unit-based tick marks: a rounded 1-2-5 um interval with stronger end caps; the
   circle draws a radius line and puts its ticks there.

### Formatter

`_fmt(value)` (module-level) replaces `_fmt_um`: `return f"{abs(value):.3f}"`.
Examples: `10 -> "10.000"`, `5 -> "5.000"`, `123 -> "123.000"`,
`0.1234 -> "0.123"`, `0.01234 -> "0.012"`, `1 -> "1.000"`, `0.1 -> "0.100"`,
`0 -> "0.000"`, `9.999 -> "9.999"`, `99.99 -> "99.990"`, `1234 -> "1234.000"`,
`9999 -> "9999.000"`. Fixed notation, no unit, exactly three decimal places.

### Tick interval and geometry

`_nice_step(length, target=10)` picks the rounded 1-2-5 x 10^n step nearest
`length/target`, giving about 6-15 intervals. `_interior_multiples(length, step)`
returns `1*step .. k*step` strictly inside `(0, length)` with a `1e-9` tolerance.

Each ruler owns one `QGraphicsPathItem` tick layer at group index 1, so the group order
is `[main geometry, tick path, *labels]`. Tick lengths are `0.15 * step` (minor) and
`0.30 * step` (end cap); the cosmetic 2 px pen keeps the stroke constant. Scene-unit
lengths scale with the ruler (no view reference in `RulerTool`).

- **Manhattan**: one shared step from `max(|dx|, |dy|)`; perpendicular minor ticks on
  each non-degenerate leg; caps at A and B perpendicular to the first/last leg. Purely
  horizontal or vertical rulers get both caps perpendicular to that axis; the corner
  gets no tick or cap.
- **Euclidean**: perpendicular ticks at interior multiples along A-B; caps at both ends.
- **Circle**: a radius line A-B carries perpendicular ticks at the same interior
  multiples as the Euclidean ruler, with end caps at the center and circumference.

### Tests

`tests/test_ruler.py` now has 63 tests, including `_fmt` and `_nice_step` tables, tick
orientation/count checks (Manhattan 15 segments / 30 elements, Euclidean 11 / 22,
circle 16 / 32 on the radius line), the Manhattan total's position, the group-order
contract, and draft updates on mouse move. Unitless three-decimal strings replace the
old `um` expectations; two Manhattan rulers now count 10 items.

### Accepted limitations

- The total label at B can overlap the B cap or the ΔY label on short rulers.
- The circle's radius label sits on the radius line, where its ticks also pass.
- Tick lengths and density scale with the measured geometry (1-2-5 unit marks); very
  short rulers can render sub-pixel ticks until zoomed in.
