# Assessment of current solution for GitHub issues #16 and #17

- **Issues:** #16 (*Possibility for layout map to show more detail*), #17 (*Buffer/inverter highlights are difficult to see in the Layout map*)
- **Evaluated commit:** `02d9084` (`Add instance-level layout map, labels, and 10x CPU sample`)
- **Date:** 2026-12-31
- **Related docs:** [`commit_02d9084_code_review.md`](commit_02d9084_code_review.md), [`commit_02d9084_code_review_fixes.md`](commit_02d9084_code_review_fixes.md) (later uncommitted fix pass addressing the review findings), [`../gui/layout_instance_gui_plan.md`](../gui/layout_instance_gui_plan.md)
- **Status:** addressed by [`commit_02d9084_code_review_fixes.md`](commit_02d9084_code_review_fixes.md) and [`issues_16_17_enhancement.md`](issues_16_17_enhancement.md)

---

## Short verdict

**No — the current solution (`02d9084`) has the right core direction, but it is not good enough yet for either #16 or #17.**

The architecture choice (no per-cell `QGraphicsItem`s, CSR spatial index over path-sorted `_geom`, paint-only `CellDetailItem`, separate highlight overlay, explicit `Region | Instances` switch) is sound. What falls short is correctness at real scale, the rendering/visibility model for sparse highlights, and the LOD transition.

---

## Issue #16 — Layout map detail & instance inspection

### What is good enough

- Single paint-only `CellDetailItem` + CSR `BoxIndex` over existing arrays scales conceptually to millions of cells.
- Explicit `Region | Instances` mode separation keeps region metrics intact.
- Ambiguity candidate list instead of silently picking a cell in the overview, plus overview picking for hard macros.
- Header-based `Layers` menu and separate `InstanceInspector` pane.

### Where it falls short against #16's requirements

1. **Broken above 500k boxes (`BoxIndex` bug):** On `CPU_CLUSTER` (1.68M) and real chip designs (10M+), the chunk-overwrite bug in [`vlsi_viewer/instances.py`](../../vlsi_viewer/instances.py) (lines 183–214) drops instances and leaves uninitialized `int32` garbage in shared buckets. Point/rect queries, hover, selection, and detail paint are unsafe.
2. **Inspection zoom threshold is too late and flickers (Req 1 & 8):** With `DETAIL_MIN_PX = 18.0` ([`vlsi_viewer/ui_layout_cells.py`](../../vlsi_viewer/ui_layout_cells.py) line 17) and typical std-cell short side ≈ 0.8–1.0 µm, on a ~750×650 map pane only ~33×29 µm (~500 cells) is visible before outlines appear — well below the 4k budget. At normal working zooms (6–12 px/cell) the user still sees enlarged grey pixels and cannot click a single standard cell. On every pan/wheel tick, `_detail_suspended` immediately hides vectors for 80 ms, causing raster/vector flashing.
3. **Layer filtering honesty is broken (Req 7):** Highlighted macros stay visible when `Macros` is unchecked; hiding layers leaves stale `_candidates` (allowing selection/zoom of hidden instances); `Layers` notes fillers are dropped at import, but does not clarify that `physical-only` cells are kept in the map/`Cell density` while excluded from `Region` metrics.
4. **Lookup gap (Req 5):** Inspector `locate_instance_text` only supports exact/prefix full paths, and `SearchDialog` only searches hierarchy nodes (and stays modal over the map), so finding a leaf instance without knowing its full hierarchy prefix is not possible. Minor gaps: ancestor orientation lost when leaf `orient` is omitted, 2,000-row table truncation is silent, and **Copy path** is a silent no-op when no row is selected.

---

## Issue #17 — Legible sparse highlights (`BUF/INV`, `drive_size >= 16`)

### What is good enough

- Separating highlights from the cached base silhouette and running builds asynchronously with tokens is the right foundation.
- Coverage-aware pooling is much better than raw binary OR-ing for dense groups.

### Where it falls short against #17's requirements

1. **Still too weak for sparse populations (Req 1, 2, 3, 6):** The implementation oscillated between two extremes:
   - Earlier `OR + 3.5px + rim` made sparse marks pop, **but saturated dense groups into solid color**.
   - Current `average coverage + 1.0px target + 0.60 alpha + no rim` ([`vlsi_viewer/layout_map.py`](../../vlsi_viewer/layout_map.py) lines 359–360; [`vlsi_viewer/ui_layout_cells.py`](../../vlsi_viewer/ui_layout_cells.py) line 14) avoids saturating dense groups, **but shrinks an isolated `BUF_X16` in a fitted 2600×1800 µm view back to a single 1×1 semi-transparent pixel** (`~#d9636a` over `#a0a8b0`). That is nowhere near Innovus's crisp red dots, and close non-detail zoom (5–15 px/cell) still has the same weak visibility.
2. **Cross-layer coverage bleed:** `_pool2_max` picks the highest-priority layer ID while `_pool2_coverage` averages coverage across *all* layers ([`vlsi_viewer/layout_map.py`](../../vlsi_viewer/layout_map.py) lines 329–356). One sparse `BUF` pixel inside a dense highlighted parent block inherits `cov = 255` and paints the whole coarse pixel solid with the `BUF` color.
3. **Heavy memory/build cost for sparse sets (Req 9):** Per [`layout_instance_gui_plan.md`](../gui/layout_instance_gui_plan.md) (lines 240–242), highlighting 100k of 10M boxes at `11404×7895` (90M px) takes **3.0 s and 229 MB**. Because `_OVERLAY_CACHE_BYTES = 300 MB` ([`vlsi_viewer/ui_layout.py`](../../vlsi_viewer/ui_layout.py) line 57), two such entries cannot coexist — toggling between two groups misses the cache and waits 3 s every time. A sparse set of 10k–100k cells is only ~80 KB–800 KB of coordinates.
4. **Stability & alignment bugs (Req 7 & 9):** Stale overlay when editing/clearing highlights on a heat map and returning to Layout; vertical misalignment of uncropped odd-padded mip levels; >1 GB spike when panning a large overlay offscreen; edited group definitions silently ignored by `HighlightPanel._groups_key()`. (Details in [`commit_02d9084_code_review.md`](commit_02d9084_code_review.md).)
5. **Never verified on the actual target population:** The plan tested all `BUF` on synthetic `CPU_CLUSTER` (unchecked in the post-commit screenshot), not a sparse `drive_size >= 16` BUF/INV distribution side-by-side against Innovus.

---

## Proposed plan to address #16 and #17

Keep the existing architecture (path-sorted arrays, `BoxIndex`, paint-only scene items, async workers, `Region | Instances` split) and fix the core flaws in 4 focused phases:

1. **Fix correctness & stability first** *(verify: unit/GUI tests covering every item)*
   - Fix `BoxIndex.__init__` multi-chunk cursor bug + add a `chunk=2` regression test and query assertions in `sample_data/bench_layout_render.py`.
   - Fix stale overlay across map switches, `_ensure_highlight_macro_items()` respecting `CLASS_MACRO`, uncropped `MipOverlayItem` Y-positioning (`y1e - height * pixel`), offscreen full-conversion guard, `HighlightPanel` key bugs (`match` + programmatic setters), `_on_index_ready()` token check, and ancestor orientation when leaf `orient` is omitted.
   - Clean up `set_visible_classes()` so it filters `_candidates`, clears `_focus_item`, and avoids rebuilding overlays/macro items multiple times.

2. **Split highlight rendering into sparse vs dense paths for #17** *(verify: side-by-side captures at sparse 0.05–1%, medium 5–10%, and dense 50%+ on 1.68M and 10M boxes; memory & latency benchmarks)*
   - **Sparse layers** (e.g., ≤ 200k visible boxes, threshold calibrated by benchmark — covers `BUF/INV drive >= 16` and single-instance selection): skip the 229 MB raster pyramid completely. Store just the layer's box indices/centers and draw crisp, solid, full-contrast **device-space markers** (e.g., 2.5–3 px filled dots/squares at overview scale, scaling smoothly to true cell rectangles on zoom, clipped to the viewport). Isolated cells stay clearly visible over `#A0A8B0` without rims/halos and without saturating dense layers; toggling/recoloring is effectively instant and uses minimal RAM.
   - **Dense layers** (large hierarchy blocks, > threshold): keep the coverage-aware ID pyramid, but separate per-layer coverage (or composite in screen order at the displayed resolution / use a lower-cap dedicated highlight grid, e.g., 2k–4k max side, instead of coupling highlights to the 16k silhouette raster) so dense layers never saturate and never bleed coverage into sparse layers above them.
   - Slightly dim the unhighlighted background silhouette while any highlight is active so sparse red points pop immediately with no extra workflow.

3. **Close the LOD & UX gap for #16** *(verify: offscreen frame-time benchmark + interaction tests)*
   - **Earlier readable cell LOD:** Benchmark dropping `DETAIL_MIN_PX` from `18` down to ~`6–8 px` with a two-tier detail path:
     - *Mid-zoom (6–18 px):* flat filled cell rectangles with fast hairline separation (keeping pan/zoom ≤ 16–33 ms).
     - *Close-zoom (≥ 18 px):* full crisp outlines, selection/hover highlight, and optional instance/master labels for hovered/selected cells (or cells wide enough to fit text) drawn cleanly with `QPainter`.
   - **Stop flashing during pan/zoom:** Keep the last rendered frame / viewport-cropped tile visible or only suspend detail when the frame actually exceeds the time budget, instead of unconditionally hiding vectors for 80 ms on every tiny pan.
   - **Honest class & label polish:** Explicitly note `physical-only` treatment in the `Layers` menu; fix `core_0` parent label placement (avoid placing a parent label directly over a fully covered child, or use non-intrusive header-style placement); stop recreating `QLabel` widgets and re-parsing QSS on every pan/zoom tick (paint labels inside a single lightweight `paintEvent` overlay or cache/move existing labels).
   - **Complete lookup/inspector UX:** Add a clear truncation note (`Showing first 2,000 of N`), fix **Copy path** enablement, fix `locate_instance_text()` limit-before-filter, speed up `_breakdown()` by counting integer `codes`, and close or offer non-modal behavior for `SearchDialog` on **Locate in Layout**.

4. **Realistic verification & repo hygiene**
   - Add a repeatable **sparse `BUF/INV drive_size >= 16` benchmark & visual snapshot check** on a real/synthetic 10M-cell layout at fit, mid-zoom, and close-zoom — not just dense `BUF` on `CPU_CLUSTER`.
   - Stop committing 49 MB of raw generated JSON to git (keep `generate_physical.py` + compact config/manifest or Git LFS if needed, and clean up the dead code and `x0 = 0.0` L2 band margin bug in the generator).

---

## Verification notes

- GitHub issues #16 and #17 were fetched from `crazy-kafka/VLSI_design_browser` on 2026-12-31 (both open, 0 comments at the time of inspection).
- `pytest` could not run in the sandbox (`OSError: [WinError 1114]` on `numpy` DLL initialization), so this assessment relies on the GitHub issue specs, static inspection of commit `02d9084`, and benchmark numbers recorded in [`layout_instance_gui_plan.md`](../gui/layout_instance_gui_plan.md).


---

## Resolution (2026-12-31)

- The review-fix pass (`5df36db`) resolved the Phase 1 correctness/stability items and
  most Phase 3/4 UX cleanups listed in this assessment.
- [`issues_16_17_enhancement.md`](issues_16_17_enhancement.md) records the follow-up
  implementation: sparse marker payloads for small highlight/selection sets, winner-id
  coverage pooling, bounded dense highlight grids, two-tier detail LOD, non-flashing
  in-budget navigation, the Layers physical-only note, and the target-population
  benchmark/snapshot harness. Full suite: 1,238 passed.
