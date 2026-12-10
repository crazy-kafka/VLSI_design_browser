# Layout Map for Physical Mode — Implementation Plan

## Context

`dev_plan/gui/layout_map.md` asks for a layout map in physical mode that shows hard macros
and the design boundary, with standard cells handled without creating millions of PyQt
objects. It must be the default map. The user chose the **raster-shadow** strategy:
standard cells become one pre-rendered silhouette; hard macros and block boundaries stay
crisp vector overlays.

What already exists (verified):
- `PhysicalData._geom` holds every leaf placement as an axis-aligned box
  `(N,4) float32 [x0,y0,x1,y1]`, sorted by leaf path; `_is_macro` is an `(N,)` mask.
  `boundary_polys` holds block/die outlines; `extent`, `grid_size`, `rows`, `cols`
  describe the die. No per-cell names/orientations survive, which a shadow does not need.
- Bundled physical sample: 153,650 boxes (153,600 std + 50 SRAM macros), die 750×495,
  grid 3.0 → 165×250. EDA DEF sample: 3,994 boxes / 4 macros. A recorded real run had
  13.7M leaves.
- `LayoutView` currently assumes every map is a numeric heat array in `_autoset_range`,
  `_on_hover`, `refresh`, and the range setters. `_fixed_ratio = hasattr(physical,
  "kinds")` is the metal sentinel: **never add `kinds()` to `PhysicalData`**.
- Overlay z-order: pixmap 0, boundaries 10, contour 20, rubber 29, selection 30, ruler
  40/41. Fit frames the pixmap rect (`_map_scene_rect`), so overlays cannot widen it.

Prototype of the exact shadow rasterizer: **~20–25 ms** for the 153,650-box sample at
1000×660, **~0.3–0.5 s** for ~3.4M boxes, projected **~2 s** for 13.7M — pre-window work
comparable to the existing physical build, not a GUI freeze.

## Approach

1. New pure-NumPy `vlsi_viewer/layout_map.py`: rasterize the non-macro boxes into one
   binary occupancy mask at 4× the heat-grid resolution (capped at 2048 px per side),
   physical row order (bottom-up), using a chunked difference-array + `bincount`.
2. `build_physical` builds the mask once, after the heat grids, and stores
   `_layout_mask` / `_layout_pixel` on `PhysicalData`. This follows the pin-density
   precedent: pay the cost before the window exists.
3. `LayoutView` gains a layout branch: one cached `QPixmap` from the mask, one
   `QGraphicsPathItem` for all macro rectangles (z=5), existing boundaries unchanged.
   The layout map is first in the selector and the default. Legend and Min/Max controls
   hide on layout; hover shows coordinates only.
4. `HEAT_TYPES` stays numeric; only `_kinds_for()` prepends the layout entry. Metal's
   `kinds()` path and fixed [0,1] ramp are untouched.

## Changes

### 1. New `vlsi_viewer/layout_map.py` (NumPy only, no Qt)

Constants:
```python
SHADOW_OVERSAMPLE = 4
SHADOW_MAX_SIDE = 2048
SHADOW_RGB = (0x8A, 0x99, 0xAB)          # cool slate; reads on the black view
SHADOW_ARGB = 0xFF8A99AB
```

- `shadow_grid(extent, grid_size, max_side=2048) -> (pixel, width, height)`:
  `pixel = max(grid_size / 4, max(extent_w, extent_h) / max_side)`;
  `width/height = ceil(extent / pixel)` (min 1). This caps both sides at `max_side`
  and gives 1.0 µm/px for the tiny 20×20/grid-4 test fixture.
- `rasterize_boxes(boxes, extent, pixel, width, height, include=None, chunk=1<<20)`:
  clip boxes to `extent`, convert to pixel spans with floor/ceil and a `1e-9`
  tolerance, accumulate a `(h+1)×(w+1)` int64 difference array via four
  `np.bincount` calls per chunk, double `cumsum`, return `> 0`. Applying `include`
  per chunk avoids a full `geom[~is_macro]` copy at 13.7M boxes.
- `build_shadow(geom, is_macro, extent, grid_size)`:
  `rasterize_boxes(..., include=~is_macro) -> (mask, pixel)`. Physical-only taps/decaps
  are included (they are real layout content); fillers are already dropped upstream.
- `shadow_argb(mask)`: zero background, `SHADOW_ARGB` where occupied (binary silhouette;
  overlaps saturate).

### 2. `vlsi_viewer/physical.py`

- Import `build_shadow`; after the heat grids and before `PhysicalData(...)`, build the
  mask and log dimensions/pixel/occupied count/time.
- Add `self._layout_mask = None` and `self._layout_pixel = None` to `PhysicalData.__init__`;
  attach the built values after construction (same pattern as `_cell_codes`/`_pins`).
- No signature changes; no Qt imports.

### 3. `vlsi_viewer/ui_layout.py`

- `LAYOUT_TYPE = ("layout", "Layout")`; `_kinds_for()` returns `[LAYOUT_TYPE] + density
  + optional pins + power`. `HEAT_TYPES` unchanged. `self._kind = self._kinds[0][0]`
  becomes `"layout"` for physical sources; metal still supplies its own kinds.
- Store the Min/Max labels as `self.min_label` / `self.max_label` in `_build_controls`.
- After the pixmap item is created: `self._shadow_pixmap_cache = None`; build
  `self._macro_item` once for physical sources (skip when `_fixed_ratio`/no macros):
  - one `QGraphicsPathItem` containing every `_geom[_is_macro]` rectangle, clipped to
    the extent and converted to scene coords with the `y0+y1-y` flip;
  - `Qt.WindingFill` (overlapping macros stay solid), fill `#A8732B` alpha ~230,
    cosmetic `#D9A35B` outline, `z=5`, `Qt.NoButton`.
- `_update_layout_controls()`: hide `self._legend`, `min_label`, `min_spin`,
  `max_label`, `max_spin` when `_kind == "layout"`; show them otherwise. Hide (not
  disable) so tests can assert `isHidden()`; call after `_build_legend()` and from
  `set_kind`.
- `set_kind(kind)`: save the outgoing numeric range when `self._kind != "layout"`;
  set the kind; for layout skip `_autoset_range`; otherwise restore/autoset; update
  controls; `refresh()`; re-emit hover for the last scene point.
- `_autoset_range`: return immediately for layout. `_apply_range`/`set_range`: return
  for layout (hidden controls can still be poked).
- `_on_hover`: keep the coordinate/grid math, but for layout emit
  `f"x={px:.2f}  y={py:.2f}"` only (still emit `cell_hovered`); numeric kinds keep the
  existing value text.
- `refresh`:
  - layout: `self._pix_item.setPixmap(_shadow_pixmap())`, offset `(x0,y0)`, scale
    `self._physical._layout_pixel`, `SmoothTransformation`; show `_macro_item`.
  - numeric: existing heat pixmap, `FastTransformation`; hide `_macro_item`.
  - `_rebuild_boundaries()` and `updateBoundingRect(self._map_scene_rect())` in both.
- `_shadow_pixmap()`: convert the cached mask to a packed ARGB `QImage`
  (`Format_ARGB32`, `shadow_argb` buffer), `.mirrored(False, True)`, then
  `QPixmap.fromImage`; cache the `QPixmap` on the view.
- `_map_scene_rect()` remains the pixmap rect; Fit stays the die extent. The tiny
  20×20/grid-4 fixture yields a 20×20 image at 1.0 µm/px, so `QRectF(0,0,20,20)`
  remains exact (the ruler Fit test keeps passing).

### 4. Tests

New `tests/test_layout_map.py` (pure NumPy):
- `shadow_grid` oversamples then caps (20×20/grid 4 → 20×20 px; 20,000×15,000 → ≤2048).
- Rasterizer: one 2×2 box → 4 px; duplicate overlaps still 4; clipping drops outside
  pixels; degenerate boxes ignored; rows are physical bottom-up.
- `build_shadow` excludes macros but includes physical-only boxes.
- `shadow_argb` packs `0xFF8A99AB` only where occupied.

`tests/test_physical.py`:
- Build a data set with a std cell, a physical-only cell and a macro; assert
  `_layout_mask.shape`, `_layout_pixel`, expected occupied count, and an empty macro
  footprint in the mask.

`tests/test_gui_smoke.py` (update + add):
- Update the map-selector order test: `HEAT_TYPES` unchanged; physical `_kinds` start
  with `"layout"`; combo index 0 is "Layout"; indices of pins/power shift by one;
  `_fixed_ratio` stays False.
- Update legend, range-preservation, auto-range, spin-box-visibility and hover tests to
  select `"density"` explicitly instead of assuming index 0.
- New: layout is default/first; legend and Min/Max are hidden on layout and shown after
  switching to density; layout hover is coordinates-only and switching to density
  re-emits the value; layout pixmap is die-sized and Fit is unchanged; macro item is one
  vector item at z=5, visible only on layout, with the expected scene rect; scene has no
  per-cell items as cell count grows; shadow pixmap is cached; a 2×2 cell produces the
  expected mirrored pixels.
- Metal (`tests/test_metal_gui.py`) and ruler (`tests/test_ruler.py`) stay unchanged as
  the regression gate.

### 5. Documentation

- New `dev_plan/gui/layout_map_plan.md` (this plan, after approval) and a row for it and
  `layout_map.md` in the `dev_plan/README.md` GUI table.
- `README.md`: add Layout as the first/default physical map; explain the standard-cell
  silhouette, amber macros, boundaries, coordinates-only hover, and that the thermal
  legend/Min-Max apply only to numeric maps; update the feature bullet and map table.
- Regenerate `docs/physical.png` with `python docs/capture.py` (the default map changed)
  and update its alt text/caption from "cell-density heat map" to the layout map.

## Behaviour summary

| Item | Layout map |
|---|---|
| Selector | First entry, label "Layout"; default in physical mode |
| Standard cells | One binary silhouette pixmap, 4× heat-grid resolution, capped 2048 px |
| Hard macros | One amber vector path item at z=5 |
| Boundaries/contours | Existing z=10/20 items, unchanged |
| Hover | `x=… y=…` only |
| Legend / Min / Max | Hidden |
| Selection / ruler / Fit / pan / zoom | Unchanged; Fit remains the die rect |
| Metal mode | Unaffected (`kinds()`/fixed ratio) |

## Performance gate

Measured prototype: ~20–25 ms (153,650 boxes, 1000×660), ~0.3–0.5 s (~3.4M boxes),
projected ~2 s at 13.7M; the mask is built once in `build_physical` and the QPixmap once
per view. Gate: ≤100 ms at 153k, ≤0.75 s at 3.35M, ≤3 s projected at 13.7M. If exceeded,
lower `SHADOW_MAX_SIDE` to 1024; no runtime fallback.

## Edge cases / risks

- Test index churn: several GUI tests assume density is index 0; update them together.
- Never add `PhysicalData.kinds()`; metal must keep `_fixed_ratio=True`.
- Fit exactness depends on the tiny fixture's 1.0 µm/px image; keep `_map_scene_rect` on
  the pixmap only.
- QImage lifetime: mirror/copy before the NumPy ARGB buffer is freed.
- Overlapping macros need `Qt.WindingFill`; empty macro sets / zero-cell data must
  produce `None` macro item and a fully transparent (but die-sized) shadow.
- Float32 edges use floor/ceil with a `1e-9` tolerance; errors are bounded by one pixel.
- The shadow is a silhouette only: no per-cell detail, names, or orientations; cell
  rows are visible at 4× but blur beyond the 2048 px cap. A zoomed-in vector LOD layer
  is deliberately out of scope.

## Implementation order (TDD)

1. Write `tests/test_layout_map.py`; watch it fail; implement `layout_map.py`; run it.
2. Benchmark the rasterizer on the bundled sample and synthetic ~1.2M/3.35M inputs; record
   the numbers against the gate.
3. Add the `PhysicalData` shadow test; implement the `build_physical` call, fields and log;
   run `tests/test_physical.py`.
4. Add/update the GUI tests; implement the `ui_layout.py` branches; run
   `tests/test_gui_smoke.py`, `tests/test_ruler.py`, `tests/test_metal_gui.py`.
5. Full suite serially: `python -m pytest -q`.
6. Docs: plan/index/README/screenshot.
7. Manual: `python quickstart.py def` (fast, 4 macros) and `python quickstart.py physical`
   (153k, 50 macros) — verify layout is the default, the shadow shows cell structure,
   macros are amber, boundaries/contours/selection/ruler work, hover is coordinates-only,
   and switching to density restores the heat map, legend, Min/Max and numeric hover.

## Files changed

- `vlsi_viewer/layout_map.py` (new)
- `vlsi_viewer/physical.py` (build/cache the shadow)
- `vlsi_viewer/ui_layout.py` (map entry/default, macro layer, controls, hover, refresh)
- `tests/test_layout_map.py` (new), `tests/test_physical.py`, `tests/test_gui_smoke.py`,
  `tests/test_metal_gui.py`
- `dev_plan/gui/layout_map_plan.md` (new), `dev_plan/README.md`, `README.md`,
  `docs/physical.png`

## As built (2026-12-11)

- `vlsi_viewer/layout_map.py`: chunked difference-array rasterizer; 8 unit tests.
- Resolution refinement: **8x oversample / 2048 px cap** (2000x1320 on the bundled
  750x495 die, 0.375 um/px). Measured 64 ms at 153,650 boxes and 470 ms at 3.38M
  (43 MB peak); projected ~1.9 s at 13.7M.
- `build_physical` attaches `_layout_mask` / `_layout_pixel`; 37 physical tests pass.
- Palette refinement: **ICC2-inspired** lavender standard cells (`#B39DDB`) and
  aquamarine hard macros (`#66CDAA`, pale `#C8F7E8` outline). Both vendor palettes were
  rendered from the bundled design (`icc2_style_map.png` / `innovus_style_map.png`) and
  the ICC2 style was chosen. Exact vendor defaults are internal, so the palette is an
  approximation of the documented conventions.
- `LayoutView`: Layout is first/default, one macro path at z=5, legend/Min-Max hidden on
  Layout, coordinates-only hover; 71 GUI smoke tests pass; ruler 63 / metal 53 pass.
  Two regression tests pin a nonzero-origin die (the pixmap uses setPos + zero offset,
  fixing a latent heat-map placement bug) and that metal mode does not show the
  unplaced Min/Max labels.
- Full suite: 852 passed.
- `docs/physical.png` regenerated: the default screen shows the lavender standard-cell
  silhouette, aquamarine hard macros, block boundaries, the Layout selector and Fit;
  Min/Max are hidden.
