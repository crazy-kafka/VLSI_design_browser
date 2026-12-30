# Layout map instance inspection and legible highlights — plan

Issues #16 and #17. Approved 2026-12-30.

## Problem

- #16: the Layout map is one raster pixmap. Hover reports coordinates only, click/drag selects
  tile regions (region metrics), and zoom only enlarges pixels. Individual cells cannot be seen,
  identified, or selected.
- #17: hierarchy/group highlights are painted into the same raster and downscaled in the fitted
  view, so sparse marks disappear and dense marks are hard to locate.

The shared fix is a view-aware instance layer over the existing path-sorted box arrays, without
creating per-cell Qt items.

## Settled decisions

- Selection is an explicit `Region | Instances` mode; `Region` stays default and keeps the
  existing `RegionSelection`/Selected region panel untouched.
- Locate = hierarchy locate from tree/search + exact/prefix leaf-instance lookup in the
  inspector. No full-design wildcard/regex leaf scan.
- The detail degree (when vector cells replace the raster, and the maximum cells drawn per
  frame) is chosen from a benchmark, not guessed.

## Design

### 1. Instance data and spatial index

- `physical.py`: retain effective leaf orientation (uint8, composed through ancestor frames when
  available); add an on-demand placed-instance helper: index, name, full path, master, class
  (standard logic / physical-only / macro), bbox, orientation.
- New pure-NumPy `instances.py`: `BoxIndex` (compact CSR bucket index over heat-grid tiles;
  ordinary cells in a few buckets, oversized macros separate; point and intersecting-rectangle
  queries with class filters) and `InstanceSelection` (sorted unique `int32` indices,
  replace/add/remove/toggle, count, class breakdown, bbox).
- Bind lazily on a worker when the Layout map is first shown; arrays stay read-only.

### 2. Zoom-dependent cell rendering

- Precompute standard-logic and physical-only layout masks in `build_physical`; visible
  silhouette is their union (macros remain vector).
- One custom `QGraphicsItem` (`ui_layout_cells.py`) paints only cells in the visible scene rect,
  only when the scale makes cells readable and the benchmarked cost fits the frame budget.
  Paths are batched by colour; labels only for hovered/selected. During pan/zoom/drag, show the
  cached raster and restore detail after a short idle timer.
- Keep z-order: silhouette, highlight overlay, detail cells, macros, boundaries, selection
  overlays, ruler.

### 3. Region/Instance modes and inspector

- Visible mode switch on the physical Layout map; Region default. Numeric maps disable instance
  mode and keep existing selection behavior.
- `GenericGraphicsView` selection signals carry modifiers.
- Instance mode:
  - click selects only when the target is drawn as a discrete cell and exactly one candidate
    contains the point; otherwise show candidates/zoom guidance, never silently pick;
  - Shift+click add, Ctrl+click remove, plain click replace; drag selects every intersecting
    box; Shift/Ctrl drag add/remove; empty click clears; Esc clears active selection/ruler;
  - hover outline + tooltip (name, full path, master, class, bbox, orientation) and short
    status text;
  - instance selection style/label is distinct from magenta tile region selection and never
    emits `RegionSelection`.
- New `InstanceInspector` pane beneath the map (separate from Selected region): single fields,
  multi count/breakdown + virtualized list, candidates, Zoom/Copy path/Clear.

### 4. Locate, search, layers

- Tree context menu and search results get Locate in Layout: switch to Layout, zoom to the
  hierarchy slice bbox (visible classes), leave a focus outline.
- Inspector exact/prefix lookup over sorted `_leaf_paths` via `np.searchsorted`; exact selects
  and zooms, prefix zooms/selects/lists up to a cap.
- Layout layers overlay: Standard cells / Physical-only / Macros with counts and checkboxes;
  note that fillers are dropped at import. Hidden classes leave silhouette, detail, hit-testing,
  overlays and selection. Heat maps and region metric definitions unchanged.

### 5. Scale-aware highlights (#17)

- Base silhouette stays cached; a worker builds a transparent highlight overlay from ordered
  highlight layers, max-pooled into mip levels and composited in layer order. Whole-silhouette
  layers reuse the base mask. Async token semantics stay.
- Overview item picks the mip level matching screen scale and draws marks with ~3 px minimum
  footprint, luminance-derived contrast rim and capped opacity. Sparse marks survive downscaling;
  dense clusters remain readable.
- At detail zoom hide the overview overlay and draw true highlighted cells (colour + rim) in the
  detail item. Selection/focus reuse the overlay machinery.

### 6. Benchmark-driven LOD calibration

- Add `sample_data/bench_layout_render.py`: offscreen paint of the real detail/overlay items for
  the bundled sample and synthetic designs; sweep visible cells/markers (1k–100k), record
  median/p95 paint, query, index and overlay build times; include settled vs navigating frames.
- Choose threshold, max drawn cells, fallback and budget from results; re-run after
  implementation and record numbers here. Keep a lightweight budget regression test.

## Implementation order

1. Pure foundation: orientation, instance lookup, `BoxIndex`, `InstanceSelection`, class masks.
2. Benchmark + detail item + highlight overlay/mip rework (delivers #17).
3. Instance mode, gestures, ambiguity/candidates, inspector (core of #16).
4. Locate/search, layer overlay, polish/docs; full regression.

## Verification

- Unit: index point/rect/class/oversized boxes; selection ops; orientation/master; mip pyramid
  preserves isolated marks and layer order; constant scene-item count.
- GUI: Region default and unchanged; unresolved vs resolved click; modifiers/drag intersection;
  inspector fields/count/unit; locate and exact/prefix lookup; layer filters; selection and
  highlights survive zoom/pan; existing heat-map/metal/ruler tests stay green.
- Visual: single-cell mark visible at fit; dense remains readable; zoom shows true geometry;
  compare with #17 references on bundled sample and real design if available.
- Performance: async index/overlay; point query ≤ 2 ms, small drag ≤ 20 ms on synthetic 10M
  boxes; benchmark-derived p95 frame budget target ≤ 16 ms (never > 33 ms) with raster fallback.
  Record numbers and chosen thresholds below.

## As built

Implemented 2026-12-30.

- **Instance data/index:** `physical.py` retains effective leaf orientation (composed
  through ancestor frames) and per-class layout masks; `instances.py` provides
  `placed_instance`, exact/prefix `find_instances`, `BoxIndex` (CSR over heat-grid tiles
  with an oversized-box list) and `InstanceSelection`.
- **Rendering:** `ui_layout_cells.py` adds `CellDetailItem` (one paint-only scene item,
  batched `drawRects`, viewport query, budget fallback) and `MipOverlayItem`. Detail is
  suspended during navigation and restored by an 80 ms idle timer. Layer filtering uses
  precomputed standard/physical masks; macros stay vector.
- **Interaction:** `LayoutView` adds Region (default) / Instances mode switches, free
  intersection drag, Shift/Ctrl add/remove, ambiguity candidates, hover tooltip/status,
  separate cyan selection overlay, locate/zoom/focus, exact/prefix instance lookup and
  layer visibility. `InstanceInspector` is a pane under the map (distinct from the
  Selected region panel); tree/search gain Locate in Layout.
- **Highlights:** base silhouette is no longer recomputed on highlight changes.
  `build_highlight_pyramid` rasterizes each layer at shadow resolution, max-pools a
  mip pyramid, composites layers in order and adds a contrast rim. `OverlayWorker`
  builds it off the GUI thread; selection reuses the same worker/overlay pipeline.
- **Deviation:** hovered/selected cell names are exposed through the tooltip, status bar
  and inspector; the detail item does not draw text labels (avoids a Qt font-paint crash
  seen in offscreen repeated tests).

### Benchmark (`sample_data/bench_layout_render.py`)

Offscreen detail paint, 1000×700 (median / p95 ms):

| visible cells | median | p95 |
|---:|---:|---:|
| 1,026 | 4.0 | 4.6 |
| 3,055 | 8.0 | 8.6 |
| 4,028 | 11.2 | 13.7 |
| 5,015 | 15.1 | 18.7 |
| 10,080 | 20.0 | 24.6 |
| 25,137 | 35.2 | 39.5 |
| 50,196 | 68.8 | 73.9 |
| 100,170 | 144.9 | 155.4 |

Chosen constants: `DETAIL_MAX_CELLS = 4000`, `DETAIL_MIN_PX = 18`. The 4k cell budget
keeps p95 under 16 ms and keeps a ~1400×800 viewport under budget at the zoom threshold;
above it the overview raster/overlay remains visible.

- Highlight overlay build (153k boxes, 2000×1320): 100 marks 151 ms, 1k 163 ms, 10k
  178 ms, 100k 204 ms (async; base silhouette untouched).
- `BoxIndex` on 9,998,244 boxes: build 6.2 s (background when >500k boxes), point query
  0.012 ms, small rectangle query 0.065 ms.
- Tests: new `tests/test_instances.py`, `tests/test_layout_overlay.py`,
  `tests/test_layout_instances_gui.py`; updated highlight GUI tests for the separate
  overlay. Full suite: 1181 passed.

## Follow-up after testcase feedback (2026-12-31)

Addressed the snapshot issues:

- **Borderless, fit-readable highlights.** Removed the contrast rim from the overlay and the
  highlight outline from `CellDetailItem`; highlighted cells are flat layer-colour fills.
  `MipOverlayItem` chooses the mip level nearest a 3.5 px screen target (max-pool preserves
  scattered cells). The overview overlay is hidden in detail mode.
- **Bounded overlay at 10M scale.** Replaced the ARGB+coverage pyramid with a single layer-ID
  pyramid (`build_highlight_ids`: uint8/uint16, 0 = none, layer order = priority, max-pooled).
  Only the displayed level is converted; levels over 4M px are cropped to the viewport, and
  conversions are cached per view key. Selection overlays use the same path.
- **Layers off the map.** Removed the floating top-right `LayoutLayersWidget`; layers are now a
  `Layers` popup menu in the map header (checkable actions with counts and the filler note).
- **No raster under vector cells.** In detail mode `_pix_item` is hidden; the raster returns
  during navigation and in the overview/budget fallback. The detail budget check includes a
  small viewport margin so paint cannot outrun the budget.
- **Region clicks.** A plain click clears the region selection; only a drag covering more than
  one tile creates a region (a single-tile drag clears too). Instance-mode clicks are unchanged.

### 10M highlight benchmark (`sample_data/bench_layout_render.py`)

Measured at 2600×1800 µm, default grid 3.0 shadow raster 8667×6000 (52M px), 10M synthetic
boxes, 100k highlighted marks:

| overlay | build | retained arrays |
|---|---:|---:|
| old full ARGB + coverage pyramid | 1458 ms | 330.6 MB |
| new layer-ID pyramid | 1324–1475 ms | 66.1 MB |

New ID pyramid with 1M marked boxes: 1581 ms, 66.1 MB. At the grid-2.28 shadow raster
11404×7895 (90M px), 100k marks: 2330 ms, 114.5 MB (the old representation would retain
~5× that, plus up to ~344 MB for one displayed ARGB level). The displayed overlay is now
converted/cropped only for the current viewport; the build remains off the GUI thread. On the
bundled 153k sample the overlay pyramid is ~3.4 MB and builds in ~45–80 ms.

Detail paint benchmark after the follow-up still gives 4,028 cells at 10.5 ms median / 13.2 ms
p95 (16 ms budget); `DETAIL_MAX_CELLS = 4000`, `DETAIL_MIN_PX = 18` remain in force.
- Follow-up tests: borderless overlay/detail, viewport crop, no raster in detail, Layers menu,
  click/single-tile region clearing; full suite 1182 passed.

## Module-name labels (2026-12-31)

- `module_labels.py` implements the short-name heuristic: shortest unique suffix among
  active highlight paths, middle elision preserving earliest context + leaf, leaf fallback,
  middle-elided oversized leaves, post-shortening collision growth, and suppression when
  no unambiguous budget-fitting label exists.
- `ui_module_labels.py` renders mouse-transparent QLabel pills over the viewport with
  highlight-colour accents. `ui_layout.py` caches highlighted hierarchy bboxes on
  highlight/layer changes, projects and clips them per view, hides labels in detail LOD
  and during navigation, place smaller/deeper modules first, skips labels that do not fit
  or collide, and exposes a header **Labels** toggle (hierarchy highlights only; group
  highlights unlabeled).

## Highlight fidelity follow-up (2026-12-31)

- **Density-faithful highlights.** `build_highlight_coverage` now packs a layer ID and
  an averaged coverage fraction into one 16-bit value per pixel (32-bit fallback for
  >255 layers) and averages coverage when pooling. `MipOverlayItem` targets one screen
  pixel per mip pixel (`OVERLAY_TARGET_PX = 1.0`) and renders coverage-dependent opacity
  (60 % floor, sqrt ramp), so sparse groups such as BUF no longer saturate the fitted map;
  isolated cells keep non-zero coverage. No rim.
- **Detail cell borders.** Highlighted cells in `CellDetailItem` use the same neutral
  cosmetic instance edge as ordinary cells, so adjacent highlighted instances stay
  separated without reintroducing the white halo.
- **Labels.** Label geometry caches an area-weighted centroid alongside the bbox; pills
  are centred on the centroid (clamped inside the clipped module) and scale with the
  module's visible area (10–28 px font, scaled padding/accent). Collisions try small
  offsets around the centroid; if the scaled pill does not fit, the font steps down before
  the label is omitted.

### Coverage-pyramid benchmark (`sample_data/bench_layout_render.py`)

10M boxes, 100k highlighted, 8667x6000 raster (52M px): 1822 ms, **132.3 MB**
(one-byte version was 66.1 MB; old ARGB pyramid 1458 ms / 330.6 MB). At 11404x7895
(90M px): 3021 ms, **229.0 MB** (old ARGB pyramid ~5x + displayed ARGB). The extra byte
per pixel is the cost of preserving density instead of saturating sparse highlights.

## Final interaction polish (2026-12-31)

- **Overview macro picking.** Hard macros are always vector objects, so hover/click now
  resolves a hard macro (or reports overlapping macros) even when `_detail_shown()` is
  false; standard-cell clicks still require detail zoom and otherwise report candidates.
- **Redundant highlight renders.** `HighlightPanel` suppresses unchanged group mappings,
  unchanged group-definition re-application and same-colour swatch picks. `LayoutView`
  compares semantic highlight keys (paths, group names/matches, RGBA) so recreated equal
  objects are no-ops. Rendered overlay payloads are cached by highlight configuration +
  visible classes (bounded LRU, 4 entries / 300 MB), so turning the same group off and on
  again reuses the overlay synchronously (no worker request, status jumps directly to
  `Highlight applied: …`).
- Full suite: 1200 passed.


## Sparse markers and earlier detail LOD (2026-12-31)

Follow-up to the [#16/#17 solution assessment](../issues/issues_16_17_solution_assessment.md),
recorded in detail in [issues_16_17_enhancement.md](../issues/issues_16_17_enhancement.md).

- **Sparse highlights/selection:** `build_sparse_highlights()` returns compact final-colour
  boxes for small selections; `MarkerOverlayItem` paints solid 3 px device-space markers
  (or true cell rects when larger) without a raster pyramid. Dense pooling now averages
  coverage only for the winning layer id, and dense highlight grids are capped by
  `HIGHLIGHT_MAX_SIDE = 6,144` (~67 MB per 10M config, cacheable four times).
- **Chosen constants:** `SPARSE_MAX_BOXES = 12,000` (12k markers p95 ~14 ms),
  `SPARSE_MIN_GRID_PIXELS = 1,000,000`, `DETAIL_MIN_PX = 8.0`,
  `DETAIL_CLOSE_PX = 18.0`, `DETAIL_MAX_CELLS = 12,000` (12k cells p95 ~14 ms).
- **Detail/navigation:** mid-tier flat fills with a 1 px inset gap; close tier keeps
  outlines; in-budget pan/zoom keeps vectors visible instead of hiding for 80 ms.
- **Verification:** `sample_data/bench_layout_render.py --sparse-drive --grid-caps`
  covers the sparse `drive_size >= 16` proxy and grid caps; full suite 1,238 passed.
