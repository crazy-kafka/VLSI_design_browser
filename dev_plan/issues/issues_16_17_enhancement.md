# Issues #16/#17 enhancement pass

- **Date:** 2026-12-31
- **Inputs:** [`issues_16_17_solution_assessment.md`](issues_16_17_solution_assessment.md),
  [`commit_02d9084_code_review_fixes.md`](commit_02d9084_code_review_fixes.md)
- **Status:** implemented and verified (full suite: 1,238 passed)
- **Base commit:** `5df36db` (`Fix code review findings for 02d9084`)

## What was already done

The assessment's correctness/stability list and the low-risk UX fixes were delivered by
the review-fix pass (`5df36db`): multi-chunk `BoxIndex`, stale overlay/layer/mip fixes,
panel dedupe, index tokens, orientation, visible-class pruning, label reuse, inspector
truncation/copy state, visibility-first lookup, and search-dialog close. This pass did not
redo them.

## Implemented in this pass

### Sparse highlight/selection markers (#17)

- `layout_map.py`: added `build_sparse_highlights()` (final-colour resolution in painter
  order, compact `[(boxes, argb)]` payload or `None` above the box cap) and
  `highlight_grid()` (bounded dense raster).
- `model.py` / `ui_layout.py`: overlay payloads are tagged `mip` or `markers`; both
  highlight and selection overlays route through the compact marker path when the selection
  is sparse and the dense raster would be large. Dense payload extraction remains
  compatible with legacy tuple payloads.
- `ui_layout_cells.py`: added paint-only `MarkerOverlayItem`; boxes below the device-space
  footprint draw as solid full-opacity markers (3 px), larger boxes scale to true cell
  rectangles, later layers overwrite earlier ones, and no rim/halo is added.
- Fixed dense cross-layer coverage bleed: `_pool2_coverage()` now averages only cells
  carrying the winning layer id, so dense lower-layer coverage cannot saturate a sparse
  upper layer.
- Dense highlight raster is decoupled from the shadow raster and capped at
  `HIGHLIGHT_MAX_SIDE`.

Benchmarks (10M boxes, 2600×1800 extent, 1400×800 fit):

| sparse marks | build | payload | paint median | paint p95 |
|---:|---:|---:|---:|---:|
| 5,000 | 0.5 ms | 78 KB | 5.0 ms | 7.7 ms |
| 12,000 | 1.0 ms | 192 KB | 11.2 ms | 14.1 ms |
| 15,000 | 1.2 ms | 234 KB | 14.5 ms | 17.1 ms |
| 50,000 | 3.4 ms | 781 KB | 49.1 ms | 53.6 ms |
| 100,000 | 9.0 ms | 1.6 MB | 97.1 ms | 101.4 ms |

Chosen: `SPARSE_MAX_BOXES = 12,000`, `SPARSE_MARKER_PX = 3.0`,
`SPARSE_MIN_GRID_PIXELS = 1,000,000`. A single selection on a real-size design now uses
the marker path; large sparse sets fall back to the bounded dense grid.

Dense grid cap sweep (10M boxes, base pixel 0.3, 100k / 1M marks):

| cap | grid | retained | build 100k | build 1M |
|---:|---:|---:|---:|---:|
| 2,048 | 2048×1418 | 7.4 MB | 97 ms | 285 ms |
| 4,096 | 4096×2836 | 29.5 MB | 394 ms | 612 ms |
| 6,144 | 6144×4254 | 66.5 MB | 964 ms | 1,199 ms |
| 8,192 | 8192×5672 | 118.2 MB | 1,675 ms | 1,930 ms |

Chosen: `HIGHLIGHT_MAX_SIDE = 6,144` (~67 MB per dense config; four fit in the 300 MB
overlay cache, versus one before; ~1 s build instead of ~3 s).

### Earlier detail LOD and steady navigation (#16)

- `ui_layout_cells.py`: two-tier `CellDetailItem` — mid zoom uses flat fills with a
  1-device-pixel inset hairline gap and no per-cell outline pen; close zoom keeps the
  existing crisp neutral outlines plus selection/hover outlines.
- Benchmark-selected constants: `DETAIL_MIN_PX = 8.0`, `DETAIL_CLOSE_PX = 18.0`,
  `DETAIL_MAX_CELLS = 12,000`.

Detail paint benchmark (1400×800, full-viewport tiling, worst case):

| cells | cell px | median | p95 |
|---:|---:|---:|---:|
| 3,024 (close tier) | 19.2 | 8.7 ms | 9.2 ms |
| 6,018 | 13.6 | 8.2 ms | 12.5 ms |
| 8,024 | 11.8 | 10.9 ms | 14.4 ms |
| 10,032 | 10.6 | 11.2 ms | 12.3 ms |
| 12,035 | 9.6 | 11.6 ms | 14.3 ms |
| 16,032 | 8.4 | 17.7 ms | 21.1 ms |

- `ui_layout.py`: pan/zoom no longer unconditionally hides vector detail for 80 ms.
  In-budget transforms keep cells visible; only over-budget/out-of-range transforms fall
  back immediately to the raster/overlay, and the idle timer restores detail. Hover/click
  resolution uses the same `_detail_shown()` predicate, so single cells become clickable
  as soon as they are drawn.
- Layers menu now notes that physical-only cells stay in Layout/Cell density but are
  excluded from Region metrics.

### Target-population verification

`sample_data/bench_layout_render.py` now includes `bench_sparse_markers()` (10M-box
`drive_size >= 16` proxy, build/payload/paint and optional fit/mid/close PNG snapshots),
`bench_grid_caps()`, and the 1400×800 two-tier detail benchmark. Run:

```
python sample_data/bench_layout_render.py --sparse-drive --grid-caps \
    --snapshot-dir /tmp/vlsi_snapshots
```

The bundled sample has no drive > 8 cells, so this synthetic sparse population is the
repeatable target check; the 1.68M sample is checked manually for overlay/cache/pan
behavior.

## Deferred

- Full-design leaf-name/wildcard search (preserves the settled locate scope).
- Parent `core_0` label placement polish and paint-event label rewrite.
- Sample-generator data regeneration, 49 MB generated JSON/LFS policy, and generator
  cleanup.
