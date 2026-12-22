# Ruler Enhancement (Manhattan Border Snap + Ruler Colour) — Implementation Plan

**Goal:** Add screen-pixel border snapping to Manhattan rulers against the die and sub-block boundaries, and let the user choose the ruler colour from the toolbar.

**Context:** The ruler overlay (`vlsi_viewer/ruler.py`, `RulerTool`) receives scene-space points from `LayoutView` (`ui_layout.py`) and draws yellow Manhattan/Euclidean/Circle measurements. The physical data already carries every die and sub-block boundary in `physical.boundary_polys`, and `LayoutView._build_boundaries` converts those polygons to scene coordinates (Y-flipped). Rulers currently accept the raw cursor position and always use the fixed `RULER_COLOR` (`#FFD400`).

### Decisions

- **Snapping is Manhattan-only** and applies to both the start (anchor) click and the end click, plus the live draft preview while placing. Euclidean and Circle rulers keep raw coordinates.
- **Borders are the die outline and all sub-block outlines** already listed in `physical.boundary_polys` (the same polygons drawn by `_build_boundaries`). No new geometry is computed.
- **Snap tolerance is in screen pixels (8 px), not microns**, converted to scene units using the current view scale, so the feel stays constant while zooming.
- **Manhattan snap works per axis:** X snaps to the nearest vertical boundary edge within tolerance (when the cursor's Y is within that edge's span, with the same tolerance), and Y snaps independently to the nearest horizontal boundary edge. A click near a corner snaps both axes. Non-rectilinear edges are ignored for Manhattan snapping.
- **Colour is a single live ruler colour:** a swatch button beside Ruler opens a colour dialog with preset ruler colours. Changing it recolours all existing completed rulers and any active draft, and future rulers use it; the choice survives mode switches/clear and lasts for the session (no persistence).
- Existing default colour `RULER_COLOR` and existing direct `RulerTool` APIs (called with no tolerance) keep their current behaviour, so current ruler tests remain valid unless they exercise the new features.

## 1. Snap engine in `RulerTool` (`vlsi_viewer/ruler.py`)

- Add constant `SNAP_PIXELS = 8` (in `ui_layout.py` or `ruler.py`).
- Add snap state/setup:
  - `set_snap_edges(vertical, horizontal)` where each entry is a scene-space edge `(coord, lo, hi)` (vertical: `x, y0, y1`; horizontal: `y, x0, x1`). Empty/cleared by passing empty lists.
  - `snap_point(pt, tolerance) -> (QPointF, bool)` applying the per-axis Manhattan rule; tolerance `<= 0` or no candidate returns the original point.
  - `_snap_enabled` only when `mode == "manhattan"`.
- Update entry points:
  - `on_click(pt, snap_tolerance=0.0)` snaps the anchor on the first click and the end point on the second click.
  - `on_move(pt, snap_tolerance=0.0)` snaps the live preview end point.
  - Existing no-argument tests behave identically (no tolerance → no snapping).
- Feedback: add one reusable, mouse-transparent snap marker item (small ring/cross in the current ruler colour) that is shown when the current anchor/preview point actually snapped and hidden when not snapped or after finishing. Keep it outside the completed/draft item groups so existing group ordering/length tests stay unchanged.
- Snapped coordinates are the ones used for the path, ticks and ΔX/ΔY/total labels, so displayed measurements match the snapped geometry.

## 2. Wire scene boundaries and zoom-aware tolerance in `LayoutView` (`ui_layout.py`)

- After building boundaries (or once in `__init__`), convert every polygon in `physical.boundary_polys` through the existing `_flip_y` scene transform and collect vertical/horizontal edges into the two lists passed to `self._ruler.set_snap_edges(...)`. If there are no boundary polygons (e.g. external/metal sources), pass empty lists → snapping is a no-op.
- Add `_ruler_snap_tolerance()`: `SNAP_PIXELS / max(abs(view.transform().m11()), abs(view.transform().m22()), 1e-12)` (fallback to 0 when the view has no valid scale). Convert the current view scale on each mouse event so zooming changes the scene tolerance while the screen tolerance stays 8 px.
- Route mouse moves through a small handler `_on_ruler_move(scene_pt)` that calls `self._ruler.on_move(scene_pt, self._ruler_snap_tolerance())` instead of the direct signal connection.
- `_on_ruler_click` calls `self._ruler.on_click(scene_pt, self._ruler_snap_tolerance())`.
- No snap in `toggle_contour`, selection, hover or other tools.

## 3. Ruler colour (`ruler.py`, `ui_layout.py`, `ui_main.py`)

- `RulerTool`:
  - Store `self._color = QColor(RULER_COLOR)`; `color` property; `set_color(color)` normalises alpha to 255, ignores invalid colours, and recolours every item in completed rulers and the active draft (`QPen` colour for geometry/ticks/radius lines, `QBrush` colour for text labels, and the snap marker). Future items use the current colour.
  - Keep `RULER_COLOR` as the default export.
- `LayoutView`:
  - Add `self.ruler_color_btn` (fixed 30×30 QToolButton with a colour-swatch icon and tooltip `Ruler colour — click to choose`) next to `ruler_btn` / `ruler_mode_combo`. The button stays available even when the ruler is off so a colour can be chosen beforehand.
  - `set_ruler_color(color)`: validate via `QColor`, call `self._ruler.set_color`, update the button swatch icon/tooltip.
  - Clicking opens `QColorDialog` with a small preset palette (default yellow + high-contrast cyan/magenta/orange/green/white/blue/red) registered as custom swatches; injectable picker attribute (`_ruler_color_picker`) for deterministic tests like `HighlightPanel`.
  - Presets live in `ruler.py` (`RULER_PRESET_COLORS`).
- `ui_main.py`: add `self._layout.ruler_color_btn` to the tools capsule (and the metal toolbar's ruler group) beside Ruler and the mode combo. Existing ruler-control tests continue to find Ruler and mode in the same capsule.

## Files

| File | Change |
|---|---|
| `vlsi_viewer/ruler.py` | snap edges/point logic, snap marker, ruler colour state + preset list |
| `vlsi_viewer/ui_layout.py` | scene-space boundary edges, zoom-aware tolerance, ruler move/click wiring, colour button + picker |
| `vlsi_viewer/ui_main.py` | place ruler colour button in the main tools capsule and metal toolbar |
| `tests/test_ruler.py` | snap unit/integration tests, colour state/recolour/button tests |
| `README.md` | short Ruler section notes for border snapping and colour |

## Verification

- `python -m pytest tests/test_ruler.py -q`
- Full suite: `python -m pytest -q` → all existing tests pass.
- New tests:
  - `RulerTool.snap_point` snaps X near a vertical edge, Y near a horizontal edge, both near a corner, leaves points outside tolerance unchanged, and returns input for non-Manhattan modes / empty edges.
  - Start and end clicks plus draft preview use snapped points; labels show snapped distances; the snap marker appears only while snapped.
  - LayoutView integration with a die boundary and a sub-block boundary (physical fixture): clicks near each boundary snap; tolerance scales with view zoom; no snap when no boundaries exist.
  - Existing Euclidean/Circle ruler tests unchanged; default yellow remains `RULER_COLOR`.
  - `set_color` recolours completed rulers, active draft and labels; new rulers inherit; LayoutView colour button + injected picker updates the tool and existing items; button is present in the physical toolbar capsule and metal toolbar.
- Manual: on `python quickstart.py physical`, draw a Manhattan ruler close to the die edge and near a sub-block corner (preview snaps and marker appears), zoom in/out and confirm the 8 px feel stays consistent, switch to Euclidean/Circle (no snapping), choose a new ruler colour and confirm existing + new rulers recolour.
