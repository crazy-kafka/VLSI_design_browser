# Hierarchy Highlight in the Layout Map — Implementation Plan

Status: approved 2026-12-12. Source requirement: [hierarchy_highlight.md](hierarchy_highlight.md).

## Context

The requirement asks for a way to color selected hierarchical modules in the layout map, so an
engineer can compare placement against the micro-architecture and dataflow. Two entry points are
required:

1. A **Highlight** button opening a **Hierarchy Highlight Panel**: rows of hierarchy name + color,
   add-row, a color chooser (predefined colors or RGB/color-name), and a JSON config dump
   (`{"hierarchy_name": "color"}`).
2. Right-click **Highlight / Dehighlight** in the hierarchy tree; Highlight opens the color chooser,
   and the panel updates simultaneously.

**What already exists (verified):**
- Every placed box carries its full hierarchy path in `PhysicalData._leaf_paths` (sorted object
  array), and `PhysicalData._slice_for(path)` (`physical.py:123`) returns the contiguous slice for a
  path plus descendants (sentinel `path + "/￿"` excludes lookalike siblings). Contours,
  `Density%` and the region tree already use it — no new parsing is needed.
- The layout map is one cached binary lavender silhouette `QPixmap` (`layout_map.py`,
  `LayoutView._shadow_pixmap`, `ui_layout.py:362`) plus one amber macro `QGraphicsPathItem` at z=5
  (`_build_macro_item`, `ui_layout.py:334`). There are no per-cell scene items by design.
- The hierarchy tree already has a right-click menu with Copy actions (`ui_tree.py:360`).
- There is no color picker, file-dialog config, or dock widget anywhere yet.
- Baseline at approval: **847 passed, 5 failed**; all five failures come from the working tree's
  uncommitted `SHADOW_OVERSAMPLE = 10` / `SHADOW_MAX_SIDE = 2048 * 8` change while tests hardcode
  8× sizes.

**Decisions confirmed with the user:**
- Panel is a `QDockWidget`, hidden by default, toggled by a **Highlight** toolbar action (physical
  mode only).
- Name matching is **exact path only**, accepting the full path with or without the top-level block
  name (`CPU_CLUSTER/core_0/ifu` or `core_0/ifu`).
- Highlight recolors **standard cells and hard macros**.
- Fix the five baseline tests (test-only; product constants untouched).
- Also support **Load JSON** and per-row removal, since the config is meant "for next use".

## Approach

- Recolor standard cells by compositing each highlighted hierarchy's non-macro boxes into the
  existing silhouette ARGB buffer, then rebuilding the cached `QPixmap`. Rasterize each layer only
  in the slice's bounding-box window on the global pixel lattice — never a full-image accumulator
  per layer.
- Recolor macros with one additional vector path item per highlighted hierarchy, above the amber
  baseline macro item and below the boundary layer.
- Keep the panel as the single source of truth for rows; the window only applies the emitted
  mapping. No sync-back loop.
- Commit edits on `editingFinished` / picker accept / row add/remove — never per keystroke.

## Changes

### 0. Baseline test updates (test-only, do first)

Do **not** change `SHADOW_OVERSAMPLE`, `SHADOW_MAX_SIDE`, `build_shadow` or `rasterize_boxes`.
Derive expectations from `shadow_grid()` / the exported constants instead of hardcoded 8× values:

- `tests/test_layout_map.py::test_shadow_grid_oversamples_then_caps` — assert
  `pixel == approx(4.0 / SHADOW_OVERSAMPLE)` and sizes via `ceil(20 / pixel - 1e-9)`; for the cap
  case use `20000 / SHADOW_MAX_SIDE` and assert `max(width, height) == SHADOW_MAX_SIDE`.
- `tests/test_layout_map.py::test_build_shadow_excludes_macros_but_keeps_other_boxes` — take
  `(pixel, w, h)` from `shadow_grid`, assert the returned pixel/shape, and sample pixel centers
  (`(1,1)` and `(4.5,4.5)` occupied; `(11,11)` — inside the macro — empty) via
  `mask[int(y / pixel), int(x / pixel)]`.
- `tests/test_physical.py::test_layout_shadow_is_built_with_the_physical_data` — same derivation;
  expected occupied count is `ceil(2/pixel - 1e-9)**2 + ceil(1/pixel - 1e-9)**2` (STD 2×2 plus
  physical-only TAP 1×1; macro excluded), sample centers `(1,1)`, `(4.5,0.5)` occupied, `(11,11)` not.
- `tests/test_gui_smoke.py::test_layout_shadow_pixels_and_mirroring` — image size from
  `shadow_grid`; occupied bottom-left pixel e.g. `image.pixelColor(2, h - 3)`; empty at `(0,0)` and
  the far edge. Keeps the mirroring assertion.
- `tests/test_gui_smoke.py::test_layout_pixmap_and_macros_follow_a_nonzero_origin` — same; scene
  rect assertions unchanged.

Verify: the five tests above, then `python -m pytest -q` → **852 passed, 0 failed**.

### 1. `vlsi_viewer/layout_map.py` (pure NumPy)

Leave `rasterize_boxes`, `build_shadow`, `shadow_argb` and the constants untouched. Add:

- `rasterize_box_range(boxes, include, lo, hi, extent, pixel, width, height, chunk=1 << 20)
  -> (mask | None, row0, col0)`
  - Compute the clipped bounding box of `boxes[lo:hi]` (honouring `include`), convert it to global
    pixel columns/rows, build a pixel-aligned sub-extent, and call the existing `rasterize_boxes`
    on the slice views with that sub-extent. Return the local mask plus its global origin.
  - `(None, 0, 0)` for an empty range, a range with no included boxes, or a range outside `extent`.
  - Cost scales with the slice's bounding-box area plus O(k) boxes, not with the whole die.
- `composite_shadow(base_mask, boxes, include, extent, pixel, highlights, chunk=1 << 20)
  -> np.uint32 (H, W)`
  - `highlights` is an ordered iterable of `(lo, hi, argb)`; later entries win.
  - Start from `shadow_argb(base_mask)`.
  - Full-range fast path: `(lo, hi) == (0, len(boxes))` recolors `out[base_mask] = argb` with no
    re-rasterization (a top-level highlight then costs only the pixmap rebuild).
  - Otherwise use `rasterize_box_range` and assign `out[row0:row0+h, col0:col0+w][mask] = argb`.
  - No highlights → byte-identical to `shadow_argb(base_mask)`.

Tests in `tests/test_layout_map.py`:
- A range raster equals the corresponding window of a full raster (pixel=1.0, integer boxes).
- `None` for empty/all-excluded/outside ranges; works with `chunk=1`.
- Composite priority (later layer wins), untouched pixels keep `SHADOW_ARGB` or 0.
- Full-range fast path recolors base pixels only; empty inputs produce a zero buffer without crash.

### 2. New `vlsi_viewer/ui_highlight.py`

Pure helpers (testable without dialogs):
- `PRESET_COLORS`: 16 saturated hex colors, registered with `QColorDialog.setCustomColor` so they
  appear in the standard chooser.
- `canonical_path(top_name, text) -> str | None`: trim, split on `/`, drop empty segments; `None` for
  empty; keep the path if it already equals `top_name` or starts with `top_name + "/"`, otherwise
  prefix `top_name + "/"`. Case-sensitive, exact, no wildcards.
- `parse_highlight_config(data, top_name) -> dict[str, QColor]`: require a JSON object; non-empty
  string keys; string values parsed by `QColor` and required to be valid (hex or color name), alpha
  forced to 255; `ValueError` naming the offending key. Canonical collisions resolve last-wins.
- `highlight_config_text(mapping) -> str`: sorted canonical keys, `color.name()` values,
  `indent=2`, `ensure_ascii=False`, trailing newline.
- `read_highlight_config(path, top_name)` / `write_highlight_config(path, mapping)`: UTF-8.

`HighlightPanel(QWidget)`:
- `changed = pyqtSignal(dict)` (canonical path → `QColor`).
- Rows live in a `QScrollArea`/`QVBoxLayout`: `QLineEdit` (stretch, placeholder
  "e.g. core_0/ifu"), a 24 px swatch `QToolButton` with a filled `QPixmap` icon (not a stylesheet,
  which platform styles can override) and hex tooltip, and a `✕` remove button.
- Buttons: **Add row**, **Load JSON…**, **Dump JSON…**. File dialogs live only in the button
  handlers; `load_from(path)` / `dump_to(path)` are callable directly by tests.
- Commit on `QLineEdit.editingFinished`, swatch accept, add/remove, and tree actions. Never on
  `textChanged`. `dump_to` reads live row text, so an uncommitted edit is still dumped.
- `_syncing` guard suppresses emissions while rebuilding rows.
- `highlights()` canonicalizes current text (empty rows ignored, duplicate canonical paths last-row
  wins); `set_highlights(mapping)` is a silent programmatic reset (used by Load/tests);
  `highlight_path(path, color)` updates all matching rows or adds one and emits once;
  `dehighlight_path(path)` removes matches and emits only if something changed; `color_for(path)`,
  `next_color()`, `pick_color(initial)` via an injectable `_color_picker` (default
  `QColorDialog.getColor`; tests replace it).
- `load_from` parses atomically first, then applies and emits once; invalid input raises and leaves
  current rows unchanged. The button handler shows `QMessageBox.warning`.
- The panel is the single source of truth for rows; the window must not write back in response to
  `changed`.

### 3. `vlsi_viewer/ui_tree.py`

- Add `highlight_requested = pyqtSignal(str)` and `dehighlight_requested = pyqtSignal(str)`.
- Add `self._highlight_enabled = False` and `set_highlight_enabled(enabled)`; default keeps the
  region and compare trees unchanged.
- Extract `_build_context_menu(path) -> QMenu` from `_on_context_menu` (keep the item/column checks
  in `_on_context_menu`). The menu always keeps the two Copy actions; when enabled it adds a
  separator, **Highlight…** and **Dehighlight**, emitting the full `UserRole` path.

### 4. `vlsi_viewer/ui_layout.py`

- Import `composite_shadow`. In `__init__` add `self._highlights = []` and
  `self._highlight_macro_items = []` (create no items — preserves the scene-count invariant).
- Extract `_path_for_boxes(boxes) -> QPainterPath | None` from `_build_macro_item` (same clipping,
  winding fill, y flip); the baseline macro item keeps its brush/pen/z/visibility exactly.
- `set_highlights(sequence[(path, QColor)])`:
  - Coerce and sort by `path.count("/")` ascending (deeper paths painted later → win).
  - No-op if equal to the current list (keeps the cached pixmap object).
  - Rebuild macro overlay items; invalidate `_shadow_pixmap_cache`; `refresh()` only when
    `self._kind == "layout"` (numeric maps show no highlights).
- `_rebuild_highlight_macro_items()`: one `QGraphicsPathItem` per highlighted hierarchy containing
  its `_is_macro` boxes; brush = chosen color alpha 235; pale cosmetic pen; `z = min(6.0 + 0.1 * i,
  9.9)` (never covers boundaries at z=10); `Qt.NoButton`; visible only on the Layout map; skip paths
  with no macros.
- `_shadow_pixmap()`: no highlights → existing `shadow_argb` path. Otherwise build layers
  `[(sl.start, sl.stop, int(color.rgb()) | 0xFF000000)]` and call
  `composite_shadow(mask, _geom, ~_is_macro, extent, _layout_pixel, layers)`; cache only the
  `QPixmap` and keep the NumPy ARGB buffer alive through `QPixmap.fromImage` (existing pattern).
- `refresh()`: Layout branch shows the baseline macro item and every highlight macro item; numeric
  branch hides both. Highlights remain configured and return when switching back.

### 5. `vlsi_viewer/ui_main.py`

- Default `self._highlight_panel = None` and `self._highlight_dock = None` (note: `self._panel` is
  already the metal panel).
- Physical branch only, after the layout/status wiring:
  - `HighlightPanel(physical.top_name, self)`.
  - `QDockWidget("Hierarchy Highlight", self)`, `setWidget(panel)`,
    `addDockWidget(Qt.RightDockWidgetArea, dock)`, `dock.hide()`.
  - Connect `panel.changed`; `self._tree.set_highlight_enabled(True)`; connect both tree signals.
- `_build_toolbar`: when `self._highlight_dock` exists, add a separator and
  `dock.toggleViewAction()` with text **Highlight**. Do not add a second toolbar (metal mode asserts
  exactly one).
- Handlers:
  - `_on_highlights_changed(mapping)`: `self._layout.set_highlights(list(mapping.items()))`;
    status message with the count or "Highlight cleared".
  - `_on_highlight_requested(path)`: canonicalize; initial color = current color or `next_color()`;
    `panel.pick_color(initial)`; if chosen, `panel.highlight_path(path, color)`, then
    `dock.show()` and `dock.raise_()`.
  - `_on_dehighlight_requested(path)`: canonicalize and `panel.dehighlight_path(path)`.
- Design-only and metal modes keep the dock/action absent.

### 6. Tests

- `tests/test_layout_map.py` — update two resolution tests; add four raster/composite tests.
- `tests/test_highlight.py` (new, offscreen, module `app` fixture) — canonicalization; config parse
  valid/invalid; dump/read round-trip; row add/update/remove/duplicates; silent `set_highlights`;
  one emit per committed action; injected color picker; tree menu actions present only when enabled,
  with signal payloads; copy actions unchanged.
- `tests/test_gui_smoke.py` — update two resolution tests; add:
  - std-cell highlight recolors silhouette pixels and clearing restores base;
  - equal re-apply keeps the same cached `QPixmap`; changed config invalidates once;
  - macro highlight creates one overlay item (color, z>5, below 10) and leaves the baseline macro
    item (`#66cdaa`, z=5) untouched;
  - highlights hide on numeric maps and return on Layout; unknown/empty path is a no-op;
  - scene item growth equals highlighted hierarchies with macros, never cell count;
  - MainWindow physical: dock exists/hidden, toolbar action text "Highlight", toggling shows/hides
    it, tree Highlight adds a row + recolors the map + raises the dock, Dehighlight removes both;
    region tree stays disabled; design-only and metal windows have no dock/action.
- `tests/test_physical.py` — update one resolution test.

### 7. Documentation

- This plan file, plus an **As built** section when implementation completes.
- Add rows for `hierarchy_highlight.md` and this plan to the GUI table in `dev_plan/README.md`.
- `README.md`: add a **Hierarchy highlight** subsection under “Physical layout mode” covering the
  button/panel, exact-path semantics, JSON Load/Dump format, tree right-click actions, macro
  recoloring, Layout-map-only display, and nested precedence; extend the physical-mode feature
  bullet.
- Do not change `docs/capture.py` or regenerate screenshots: it deliberately captures the first
  screen with no clicking, and this feature needs interaction to show anything.

## Behaviour summary

| Item | Behaviour |
|---|---|
| Entry points | Toolbar **Highlight** toggles the dock; tree right-click **Highlight… / Dehighlight** |
| Panel | Scrollable name+swatch+remove rows; Add row; Load JSON…; Dump JSON… |
| Matching | Exact slash path, top prefix optional and normalized; no wildcards; unknown path = no-op |
| Standard cells | Highlighted hierarchy's non-macro boxes recolored in the silhouette raster |
| Hard macros | Per-hierarchy recolored vector overlay above the amber macro layer, below boundaries |
| Precedence | Nested highlights: deeper path wins (sorted by depth) |
| Numeric heat maps | Highlights hidden, config retained; restored on Layout |
| JSON | `{"path": "#rrggbb"}`, sorted keys; invalid files warn and leave config unchanged |
| Sync | Panel is the single source of truth; tree actions update rows and the map |
| Modes | Physical mode only; design/compare and metal modes unchanged |

## Performance

- Sub-window rasterization costs roughly the highlighted slice's bounding-box fraction plus O(k)
  boxes; a top-level (full-range) highlight uses the base mask without re-rasterizing.
- Do not cache per-path masks: at the 16384 px cap a bool mask is ~0.2 GB and an ARGB layer ~1 GB.
  The existing pixmap cache plus the equal-config short-circuit is the right level.
- A committed change is synchronous (an explicit user action); no debounce or threading. The pixmap
  rebuild already exists on every Layout display/map switch and dominates at multi-million cells.
- Edit commits on Enter/focus-out keep the large-design case from freezing per keystroke.

## Edge cases / risks

- Misspelled exact paths are silent no-ops; the panel placeholder and README state “exact path”.
- Duplicate rows after normalization: last row wins; tree Highlight updates all matching rows.
- Invalid JSON/color: warning, current config unchanged (atomic load).
- Zero-leaf source: transparent die-sized pixmap, no crash.
- More than ~39 highlight layers: macro z capped at 9.9, insertion order resolves ties.
- ARGB alpha is forced opaque for raster colors even if a config color carries alpha.
- Never open `QColorDialog`/`QFileDialog` in tests: inject `_color_picker`, call
  `load_from`/`dump_to` directly.
- Keep the NumPy ARGB buffer alive only through `QPixmap.fromImage`; store the `QPixmap`.
- The pre-existing 16384² max-side memory cost is unchanged; highlights repeat only the existing
  pixmap rebuild.
- Preserve existing invariants: no per-cell scene items, baseline macro item shape/color/z,
  pixmap caching, one metal toolbar, region/compare tree menus unchanged.

## Implementation order (TDD)

1. Baseline test updates → verify the five tests, then full suite green.
2. `layout_map.py` `rasterize_box_range` + `composite_shadow` → verify `tests/test_layout_map.py`.
3. `ui_highlight.py` helpers + `HighlightPanel` → verify new `tests/test_highlight.py`.
4. `ui_tree.py` signals/menu → verify tree tests.
5. `ui_layout.py` highlight rendering → verify layout/MainWindow additions.
6. `ui_main.py` dock/button/wiring → verify integration tests.
7. Full serial suite (`python -m pytest -q`; avoid `-n` per the known GUI-worker issue).
8. Docs (`dev_plan/README.md`, `README.md`).
9. Manual checks on the bundled samples.

## Verification

```bash
# Phase by phase
python -m pytest tests/test_layout_map.py tests/test_physical.py -q
python -m pytest tests/test_highlight.py -q
python -m pytest tests/test_gui_smoke.py tests/test_ruler.py tests/test_metal_gui.py -q
# Full serial suite
python -m pytest -q          # expect 0 failures
```

Manual, `python quickstart.py physical` (top `CPU_CLUSTER`):
1. Click **Highlight** → dock appears with no rows.
2. Add `core_0/ifu`, pick red → IFU cells under `core_0` turn red.
3. Add `CPU_CLUSTER/core_0/ifu` blue → normalizes to the same path; last row wins.
4. Highlight `core_0` red and `core_0/ifu` blue → IFU is blue, the rest of `core_0` red; a macro in
   a highlighted block is recolored.
5. Switch to Cell density → highlights disappear; switch back → colored map and macro overlays return.
6. Right-click a tree node → Highlight… → row appears, dock raises, map updates; Dehighlight removes
   the row and restores base colors.
7. Dump JSON → inspect canonical full-path keys; remove a row; Load JSON → rows and colors restored.
8. Type `no/such/path` → no crash, no visual change.
9. `python quickstart.py json` and `python quickstart.py metal` → no Highlight action or dock.

## Files changed

- `vlsi_viewer/layout_map.py` — sub-window rasterizer + composite helper.
- `vlsi_viewer/ui_highlight.py` (new) — config helpers + `HighlightPanel`.
- `vlsi_viewer/ui_tree.py` — highlight signals, enable flag, testable context-menu build.
- `vlsi_viewer/ui_layout.py` — `set_highlights`, raster compositing, macro overlays, visibility.
- `vlsi_viewer/ui_main.py` — dock, toolbar action, tree/panel wiring.
- `tests/test_layout_map.py`, `tests/test_physical.py`, `tests/test_gui_smoke.py`,
  `tests/test_highlight.py` (new).
- `dev_plan/README.md`, `README.md`.

## As built (2026-12-12)

- `vlsi_viewer/ui_highlight.py` (new): `HighlightPanel` rows (name, swatch, remove), Add row,
  Load/Dump JSON, preset colours registered as colour-dialog custom swatches, canonical path
  normalization, and atomic config parsing/dumping.
- `vlsi_viewer/layout_map.py`: `rasterize_box_range` rasterizes a hierarchy slice only in its
  pixel-aligned bounding-box window through a shared `_rasterize_window`. Box→pixel indices use
  the same float32 global arithmetic as the full raster: an earlier version derived the window
  origin from a NumPy scalar (promoted to float64), so `15.0/0.3` floored to 50 instead of the
  rasterizer's 49 and shifted the layer by one pixel — the lavender specks reported on the bundled
  sample. `composite_shadow` still applies ordered recolours with a full-range fast path. A
  float32-boundary test and a non-pixel-aligned die-edge test pin exact agreement with a full
  raster.
- `vlsi_viewer/ui_layout.py`: `set_highlights` (depth-sorted, equal-config short-circuit),
  composited cached `QPixmap`, one macro overlay per highlighted hierarchy at z 6.0–9.9, and
  per-map-kind visibility.
- `vlsi_viewer/ui_tree.py`: opt-in Highlight…/Dehighlight actions and signals; the context menu
  builder is split out for tests, and region/compare trees stay disabled.
- `vlsi_viewer/ui_main.py`: physical-mode-only `QDockWidget` and **Highlight** toolbar toggle;
  panel → layout wiring with status counts; tree actions add/update/remove rows.
- Tests: new `tests/test_highlight.py`; new layout/MainWindow highlight tests in
  `tests/test_gui_smoke.py`; a metal-mode absence test; pure raster/composite tests; the five
  pre-existing resolution tests re-derived from `shadow_grid`/`SHADOW_*` (test-only).
- Full suite: **891 passed** (serial). Offscreen sample end-to-end: 153,650 boxes; highlight
  apply ≈0.1 s; three macro overlays for `core_0/iex`; JSON round-trip. After the float32-index
  fix, `composite_shadow` matched a full-image raster in **every pixel (0 differing)** on the
  bundled sample with `core_0` red / `core_0/iex` yellow / `uncore` green.
- Deferred review minors (not required for the feature): tests for applying a highlight while a
  numeric map is displayed then returning to Layout, nested macro-overlay precedence, a
  macro-only highlight leaving the raster untouched, `load_from` emitting exactly once,
  `dump_to` including an uncommitted row edit, and a direct compare-mode absence test; optional
  status feedback when an exact path matches no placed boxes.
- `docs/capture.py` and the screenshots are unchanged: the capture deliberately records the
  first screen, and this feature needs interaction to show anything.
