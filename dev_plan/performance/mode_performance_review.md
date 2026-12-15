# Cross-mode performance review and fix plan

Status: current (review) — fixes tracked below; see "As built" at the end.

This review covers the data and UI hot paths of every mode: JSON hierarchy (single and
compare), DEF/Verilog hierarchy, Physical (`--physical_mode`), and Metal. It was done
statically against the code (line references are from the review date) and cross-checked
against the existing benchmarks and studies under `dev_plan/` so that items already measured
and rejected or deferred are not re-proposed as new.

Fix scope agreed with the user: **hot paths + quick wins** — UI responsiveness, redundant
startup/rebuild work, lazy imports and unbounded caches. Deep data-pipeline rewrites are
deferred and listed at the end.

## Per-mode pipeline

| Mode | Entry | Pipeline |
|---|---|---|
| JSON hierarchy (single) | `json` | `load_or_build` -> `load_blocks`/`load_cell_info` (per-instance Python rows) -> `build_design` -> `metric_values` -> tree |
| JSON compare | `json` + `--compare_block_info` | two `load_or_build` (same `cell_info` loaded twice on cache miss) -> `CompareWidget` builds V1/V2/Diff; `diff_table` recomputes both metric tables |
| DEF / Verilog | `def` / `verilog` | `resolve_inputs` converts to in-memory dicts -> `load_or_build` (pickle cache skipped for dicts) -> loader walk |
| Physical (JSON/DEF) | `json/def --physical_mode` | `load_or_build` (design1) -> `build_physical` **reloads/re-walks the same blocks and cell_info**, builds grids, eager layout shadow (+ eager pin density for DEF); heat/highlight/contour/region UI |
| Metal | `metal` | tech LEF + DEF parse -> grids -> `MetalData`; UI heat map, hover cell detail, layer/scope panel, auto-range, caches |

## Findings

### Shared startup (all modes)

1. **Eager heavy imports.** `physical.py` imported `contour`, whose module top imports
   shapely even for the default `pixel`/`none` backends; `vlsi_viewer/__init__.py` imported
   `metrics` (pandas/numpy) on package import, and `cli.py` imported `metrics` at module
   import so `--help` and the metal converter pulled pandas/numpy before argument parsing.
   Cost: ~0.5–1.5 s startup and extra RSS in every mode; shapely is never needed for
   pixel/none physical runs.

### Hierarchy single & Compare

2. **Threshold/macro changes recompute every metric and rebuild every tree; Compare does it
   4×.** Every spin-box `valueChanged` calls `view_for_single`; `DesignData.metric_values`
   recomputed every metric with no cache; `CompareWidget` rebuilt V1, V2 and Diff even for
   hidden tabs, and `diff_table` called `metric_values` on both designs again.
3. **Eager per-cell tree formatting/sorting.** `_make_item` formatted text, set several
   roles, called `gradient_range` and allocated a new `QColor` per gradient cell for every
   item at creation; `HierarchyItem.__lt__` read Qt roles on both sides for every
   comparison; `BarDelegate.paint` allocated `QFont(option.font)` and re-read three roles
   per painted bar cell; `resizeColumnToContents(0)` ran per rebuild.
4. **Redundant view updates.** `resizeEvent` called `setRange` (which calls `updateMatrix`)
   and then `updateMatrix` again; middle-drag emitted `sigDeviceRangeChanged` twice;
   `pixelSize` inverted the transform on every move. Low impact, cheap to tidy.

### Physical mode

5. **Inputs loaded/parsed twice.** `cli.main` ran `load_or_build(blocks, cell_info)`, then
   `build_physical` called `_load_blocks_and_cells`, which re-opened and `json.load`ed the
   same files and called `load_cell_info` again. For DEF/Verilog dicts the loader walk was
   repeated and the pickle cache is skipped for dicts. The loader is itself the Python hot
   loop (per-instance dict row plus several `_apply_spec`/`_coerce` calls). Compare mode
   likewise reloaded `cell_info` for the second design when not cache-hit.
6. **Highlight edits freeze the GUI.** `set_highlights` invalidated the whole shadow pixmap
   and rebuilt every macro `QGraphicsPathItem` (Python per-box loop) even when the current
   map was a heat map. `_shadow_pixmap` ran `composite_shadow` on the GUI thread: it copies
   the full base ARGB image (up to ~360 MB at 90M px) and rasterizes each highlight slice.
7. **Heat range/kind refresh re-renders and rebuilds static boundaries.** Spin-box
   `valueChanged` connected straight to `refresh`; `refresh` ran `grid_to_image` (float64
   copy, temporaries, `QImage.copy`) + `.mirrored(False, True)` + `QPixmap.fromImage` on
   every tick, then unconditionally called `_rebuild_boundaries()`, removing and recreating
   every boundary polygon although boundaries never change.
8. **Map selection is synchronous on the GUI thread.** A single click constructed
   `RegionData` synchronously: scan over all boxes with boolean masks (O(N)), fractions,
   per-path stats, plus `_RegionChildren.get` calling `any_selected` for every child and
   `prefetch` building pandas frames for all of them. On 10M boxes this stalls the click.
9. **Hover updates every mouse move.** `_on_hover` recomputed strings and emitted
   `hover_changed`/`cell_hovered` on every pixel move; the window called `QLabel.setText`
   each time; the view emitted the scene point unconditionally.
10. **Deliberate trade-off, not changed.** Eager pin density in `build_physical` (moved off
    first-use freeze; documented ~3 s at 3.36M) and eager layout shadow (default map).

### Metal mode

11. **Hover rebuilds the cell-detail table and allocates full grids per mouse move.**
    `CellDetailPanel.on_cell` stored `_last_cell` but never skipped unchanged cells;
    `_fill_grid` created a fresh `QWidget` + `QGridLayout` + three `QLabel`s per layer with
    per-label stylesheets, and `_install_grid` called `setWidget`, deleting the old scroll
    content on every move; `_blank` did the same on every outside hover. `MetalData.capacity`
    allocated a full-grid array per call; `_consumed` allocated a full-grid sum for
    `SCOPE_ALL`; `cell_detail` called `capacity(layer)` per layer per hover — one full-grid
    float64 allocation per selected layer per mouse move. `_apply_kind` also triggered
    `selection_changed` -> `detail.refresh` -> `on_cell`, duplicating the `set_kind` ->
    `_on_hover` emission.
12. **Selection change recomputes every layer mean; startup renders twice.** `_update_details`
    called `layer_util(layer)` for every layer, recomputing capacity/mask/division arrays
    per layer per call. `LayoutView.__init__` rendered the default first layer, then
    `MetalPanel.__init__` called `_apply_kind()` and rendered the real selection again.
13. **Unbounded heat cache.** Every `(kind, scope)` full grid stays cached forever (float32,
    4·rows·cols bytes; 16 MB per 4M-bin grid); `set_scope` clears it but exploring many
    layer groups within one scope grows without bound.
14. **Known deferred metal parser work** (documented under `dev_plan/metal/`): per-shape
    `DefWire`/`DefSWire` objects and re-visiting in `ShapeStream`, DEF parsed in two passes,
    `RANGE_WORK_UNITS=False` (measured loss at 2 workers), filtered-layer fast path.

### Cross-cutting / small

15. **Contour overlay items.** One `QGraphicsPolygonItem` and a fresh pen per loop with
    Python vertex mapping; many-hole contours create many scene items.
16. **Unbounded small structures.** `physical._product_locks` grew per
    `(path, gap, product)` forever; `_LazyDensity._cache` and per-instance region caches are
    unbounded in principle (bounded by visible paths in practice; low).
17. **Already accepted/deliberate** — pixel contour density-first re-rasterization for loops
    (masks never cached, by design), DP bottom-up density (deferred, benchmarked), exact
    contour sweep/mask-trace internals, layout hit-test fix (done).

### Deferred data-path findings (not fixed in this pass)

- `loader.py` per-instance Python row/attr coercion (vectorize column-wise). — done in
  [def_parsing_review.md](def_parsing_review.md) along with the DEF component fast path.
- `physical.walk` builds 11 Python lists + `argsort` of an object path array (10M
  instances: time/memory); `HierarchyAssembler._child_frames` rescans every block's full
  table via `itertuples` per placement and recomputes `boundary_bounds` /
  `placement_origin` per placement; metal walks the hierarchy 3×.
- Metal parser/parallel items in finding 14; `DefParser.__extractPins` O(L²); Verilog
  parser full-string copies + per-statement module objects; metal double DEF read.
- Region `prefetch` batching by parent rather than frontier.
- Compare hidden-tab tree rebuilds (metrics behind them are cached by the fix; tree
  rebuilds remain).

## Fix plan (agreed scope: hot paths + quick wins)

Implemented in order, test-first, with the full suite run after each phase.

- **Phase 1 — Metal hot path:** cache per-layer capacity, composed consumed per
  `(layer, scope)` and `layer_util` per `(scope, layer)` in `MetalData`; bound the heat
  cache (LRU); update `CellDetailPanel` incrementally (skip unchanged `(kind, scope, ix, iy)`,
  reuse grid/labels via `setText`); make metal startup render once (`LayoutView` defers its
  constructor render until `MetalPanel._apply_kind`).
- **Phase 2 — Physical hot paths:** build boundary items once with `NoButton`; cache heat
  `QPixmap` by `(kind, lo, hi)`; composite highlights off the GUI thread via a `ShadowWorker`
  (token, keep previous pixmap until ready) and rebuild macro overlay items only while the
  layout map is shown; build `RegionData` off the GUI thread with a token; throttle hover
  emission (cell-change guard + ~30 ms text coalescing); draw all contour loops as one
  `QGraphicsPathItem` with a shared pen.
- **Phase 3 — Data reuse & metrics:** load inputs once for physical mode (shared loader
  helper returning `(blocks, cells, power_overrides)`, accepted by `build_design` and
  `build_physical`); reuse the cell table for the compare design; cache
  `DesignData.metric_values` per `include_macros` so `diff_table`/Compare reuse it.
- **Phase 4 — Startup / caches / small wins:** lazy `contour` (shapely) import inside the
  exact-backend methods, lazy package/CLI imports so `--help`/metal avoid pandas and
  shapely; tidy `GenericGraphicsView` redundant updates; remove `_product_locks` entries
  when done.
- **Docs:** this document, `dev_plan/README.md` index row, scope note in
  `contour_density_performance.md`.

## As built and measurements

Implemented 2026-12-14 on `master` (uncommitted with the earlier zoom-box hit-test fix).

| Area | Change | Files |
|---|---|---|
| Metal data | Per-layer `capacity` cache; composed `_consumed` cached per `(layer, scope)`; `layer_util` cached per `(scope, layer)`; `HEAT_CACHE_MAX = 4` LRU bound on the heat cache | `metal.py` |
| Metal UI | `CellDetailPanel` skips unchanged `(kind, scope, ix, iy)`; builds the label table once per layer count and updates text/style in place (style only when the bottleneck changes); scroll area re-installed only when the table structure changes. `LayoutView(defer_refresh=True)` for metal so the window renders once; scope combo synced without emitting | `ui_metal.py`, `ui_layout.py`, `ui_main.py` |
| Physical UI | Boundary items built once with `NoButton`; heat `QPixmap` cache by `(kind, lo, hi)` (4 entries); highlight composite off the GUI thread via `ShadowWorker` (token, previous pixmap kept until ready) and macro overlay items built only while Layout map is shown; region selection via `RegionWorker` (token, stale ignored); hover emits `cell_hovered` only on cell change and coalesces text on a 30 ms timer; all contour loops drawn as one `QGraphicsPathItem` | `ui_layout.py`, `model.py`, `ui_main.py` |
| Data reuse | `metrics.load_inputs` loads blocks + cell library once; `build_design`/`build_physical` accept `loaded=(blocks, cells)`; `load_or_build` shares `cell_cache` between compare designs; `DesignData.metric_values` cached per `include_macros` | `metrics.py`, `physical.py`, `cli.py` |
| Startup / cleanup | `contour` (shapely) imported only inside exact backend methods; package exports lazy (`PEP 562`); `cli` imports `metrics` after argument parsing; metal/convert import pandas/loader lazily; `GenericGraphicsView` double matrix update removed, single range emit per middle-drag move, `pixelSize` from transform coefficients; per-product locks released with reference counting | `physical.py`, `__init__.py`, `cli.py`, `metal.py`, `parsers/convert.py`, `genericView.py` |

### Measurements (bundled samples, Windows 11, offscreen Qt; "old" emulated by clearing the
new caches / forcing the old rebuild so both sides run the same code path)

| Operation | Old | Now |
|---|---:|---:|
| Metal `cell_detail`, 12 layers, 62×92 grid | ~49–53 µs | ~23–24 µs (2×) |
| Metal `layer_util` | ~37 µs | 0.2 µs (cached) |
| Metal hover readout update (`CellDetailPanel.on_cell`) | ~2.3 ms | ~0.09 ms (26×) |
| Layout highlight composite, 4.1M px mask (sample) | 18 ms on GUI thread | GUI `set_highlights` returns in 0.3 ms; worker 31–40 ms |
| Heat map `refresh()` | 0.45 ms + 25 boundary items rebuilt | 0.45 ms miss / 2.6 µs cached, no boundary rebuild |
| Hover, 1000 moves in one cell | 1000 `cell_hovered` + 1000 `hover_changed` | 1 `cell_hovered`, 2 `hover_changed` |
| `metric_values`, 27 nodes (first vs cached) | 1.1 ms per call | 0.1 µs cached |
| Region build (12,337 boxes sample) | 3 ms on GUI thread | 3 ms on worker; GUI call returns immediately |
| Physical input load (bundled JSON) | 2× (~220 ms saved) | 1× |
| Startup `vlsi_viewer --help` | imported pandas | ~106 ms, no pandas/shapely (`import pandas` alone ~730 ms) |
| `import vlsi_viewer` / `metal` / `physical` | package pulled pandas; physical pulled shapely | 41 ms / 341 ms (no pandas, no shapely) / 772 ms (no shapely) |

Notes: the sample layout mask is 4.1M px; the real 2600×1800 design's display mask is ~90M
px, where the moved highlight composite is the multi-hundred-ms save. Region build and metric
recompute scale with box/node count; both are now off the click path / cached respectively.
The 10M-instance DEF/JSON pipeline items remain deferred (see above).

Verification: full suite **950 passed** (28 new tests: metal cache/hover/startup, boundaries/
heat cache/hover/contour/shadow worker/region worker, shared input loading, metric cache,
lazy-import subprocess checks, lock release, view update tidy). Benchmark gates pass:
`bench_pixel_contour_density.py --check` (pixel all 47 ms vs exact 635 ms; error 2.92%;
trace 18 ms) and `bench_contour_density.py --check` (root 212.8 ms; all 597 ms).
