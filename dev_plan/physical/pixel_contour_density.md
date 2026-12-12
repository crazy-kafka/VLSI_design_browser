# Pixel-Based Density and Contour — Implementation Plan

Status: approved 2026-12-13. Implements the coarse-raster fallback previously noted in
[contour_density_performance.md](contour_density_performance.md).

## Why

Density% and contour loops are currently exact geometry: `contour.merge_rects` pads every box by
`contour_gap/2`, `rect_union_area` sweeps the merged rectangles for the density denominator, and
`loops_from_rects` builds shapely polygons for the overlay. At scale this dominates:

- bundled sample 153,650 boxes: all 27 densities **468 ms**, root area 169 ms, root loops
  ~150–300 ms;
- documented 3.35 M projection: whole-die area **~4.4 s**;
- real die 2600×1800, `--grid_size 2.28` (~10 M cells, tiled stand-ins): exact area **3.40–4.56 s
  at 2.34–3.42 M boxes / 10.92 s at ~8.31 M**; exact loops **5.57–7.73 s**.

The layout map already proves the rasterizer is fast (`rasterize_box_range`), and the gap
semantics are just `gap/2` box padding — a raster can reproduce the spacing scope directly. The
plan moves the **default** Density% area and contour loops to a raster, keeps the exact algorithm
as a selectable fallback, and adds a `none` backend.

## Measured basis

Bundled sample (grid 3.0, gap 6.0):

| Case | Exact | Pixel 1.5 µm | Pixel 3 µm | Area error (1.5 / 3 µm) |
|---|---:|---:|---:|---:|
| All 27 densities | 468 ms | 68 ms | 66 ms | — |
| Whole-die area | 169 ms | 35 ms | 32 ms | +0.92% / +1.51% |
| Root loops (mask+trace) | ~150–300 ms | ~53 ms | ~36 ms | quantized |

Real die 2600×1800, grid 2.28 (1.14 µm nominal), sample geometry tiled:

| Workload | Exact area | Pixel area @1.14 | Area err | Exact loops | Pixel mask+trace |
|---|---:|---:|---:|---:|---:|
| 2.34 M boxes | 3.40 s | 0.64 s (5.3×) | +1.09% | 5.57 s | 0.91 s |
| 3.42 M boxes | 4.56 s | 0.95 s (4.8×) | +0.93% | 7.73 s | 1.17 s |
| 8.31 M boxes (10 M proxy) | 10.92 s | **2.11 s (5.2×)** | +0.11% | ~18 s (proj.) | ~2.4 s (proj.) |

At 10 M proxy, other raster sizes: 0.57 µm → 3.60 s, 232 MB, +0.07%; 0.228 µm (layout display
oversample) → **12.88 s, 1.45 GB**, +0.04% — slower than exact, not viable. The chosen analysis
raster is **grid/2 = 1.14 µm**: ~3.6 M px, ~58 MB per raster, two-slot semaphore ~115 MB.

Accuracy caveat: dense blocks are accurate (whole die ~0.1–1%), but isolated/sparse geometry can
inflate area by 14–33% at these pixel sizes. Small dense sample blocks showed up to ~2.9% area /
~1.2 pp Density% error. The exact backend exists for sparse/accuracy-critical cases;
`--contour_pixel` exposes 0.57/0.228.

## Approach

### Density mask and area

1. `sl = _slice_for(path)`; boxes = `_geom[sl][~_is_phys_only[sl]]` (macros included,
   physical-only excluded).
2. Pad each box by `contour_gap/2`.
3. Rasterize on an extent expanded by `contour_gap/2` (**both** paddings are required because
   `rasterize_box_range` clips to its extent).
4. `area = mask.sum() * pixel²`.
5. Keep the exact numerator/macro terms and formula in `density_for`; only the area source changes.

### Resolution and memory

- `pixel = max(grid_size * 0.5 or --contour_pixel, padded_long_side / max_side)`;
  default `max_side = 4096`.
- The 4096 cap binds above ~4669 µm at grid 2.28; the 2600×1800 die uses 1.14 µm uncapped.
- Worst-case raster memory is ~2 int64 grid-sized arrays (`acc` + `bincount` temporary): ~268 MB
  at 4096². Rasterization is gated by `BoundedSemaphore(2)`; the 4-thread density pool otherwise
  risks ~1.3 GB. `max_side=3072` or one slot is the low-memory fallback.

### Contour loops

New pure-NumPy/Python `vlsi_viewer/raster_contour.py`:

- Extract directed boundary sides from the padded mask, filled cell on the left.
- Build a successor permutation vectorized (`sort` + `searchsorted`) with left → straight → right
  turn priority; the left-turn rule keeps diagonal components separate.
- Cap at 2 M boundary edges; walk loops, drop collinear points, close `loop[0] == loop[-1]`.
- Map lattice vertices to physical coordinates; signed area sums to the mask pixel area.

### Backends and caches

`--contour_backend {pixel,exact,none}`, default pixel, fixed per `PhysicalData`:

- `pixel`: raster area/loops; masks are never cached; areas survive LRU, loop points use the
  existing heavy LRU. Contour-first stores area+loops; density-first stores area only and a later
  contour re-rasters for that node.
- `exact`: current merge/sweep/shapely path unchanged (byte-for-byte fallback).
- `none`: `density_for` → NaN, `contour_for` → `[]`; no jobs, rasters, or cache entries.
  `_LazyDensity.get` short-circuits without scheduling; `LayoutView.toggle_contour` emits
  “Contour computation disabled”.

One per-path pixel lock makes density/contour single-flight; the semaphore is held only around
the raster call, never the trace. `--contour_pixel`/`--contour_max_side` are ignored (and logged)
for exact/none.

## Changes

- `vlsi_viewer/raster_contour.py` (new): `raster_grid`, `raster_union_mask`, `mask_loops`.
- `vlsi_viewer/physical.py`: backend/grid attrs, semaphore, `_pixel_mask`,
  `_ensure_pixel_area`/`_ensure_pixel_loops`, dispatch in `_ensure_area`/`_ensure_loops`, none
  guards, `build_physical` params.
- `vlsi_viewer/config.py`: `DEFAULT_CONTOUR_BACKEND="pixel"`, pixel factor 0.5, max side 4096,
  raster slots 2, max trace edges 2,000,000.
- `vlsi_viewer/cli.py`: `--contour_backend {pixel,exact,none}`, `--contour_pixel`,
  `--contour_max_side`; pass to `build_physical`.
- `vlsi_viewer/model.py`: `_LazyDensity` none short-circuit.
- `vlsi_viewer/ui_layout.py`: “Computing contour…” status; none-mode contour guard.
- Tests: new `tests/test_raster_contour.py`; pixel/none/exact-mode updates in
  `tests/test_physical.py`; GUI/status and CLI/metal-CLI tests; keep `tests/test_contour.py` exact.
- `sample_data/bench_pixel_contour_density.py` (new); `sample_data/bench_contour_density.py` builds
  with `contour_backend="exact"`.
- README, this plan, `dev_plan/README.md`, status note in `contour_density_performance.md`.

## Verification

```bash
python -m pytest tests/test_raster_contour.py -q
python -m pytest tests/test_contour.py tests/test_physical.py -q
python -m pytest tests/test_gui_smoke.py tests/test_ruler.py tests/test_metal_gui.py -q
python -m pytest tests/test_cli.py tests/test_metal_cli.py -q
python -m pytest -q
python sample_data/bench_pixel_contour_density.py --repeat 3 --check
python sample_data/bench_pixel_contour_density.py --real-design --check
python sample_data/bench_pixel_contour_density.py --scale 8 --repeat 2
python sample_data/bench_contour_density.py --repeat 1
python quickstart.py physical --contour_backend exact
python quickstart.py physical --contour_backend none
```

Gates: sample all-node pixel density ≤0.5× exact and ≤150 ms; root pixel area ≤100 ms; per-node
area error ≤3% / |Δdensity| ≤0.015; real-design pixel area ≤1.2/1.5/3 s at 2.34/3.42/8.31 M boxes;
contour mask+trace ≤1.5/1.8/3.5 s; area error ≤2% at 1.14 µm; loops closed; two-slot memory
budget respected; 0.57/0.228 rows reported, not gated.

## Next round: bottom-up / DP — conclusion: defer

The benchmark previews the opportunity. On the bundled sample (pixel, grid/2):

- unique non-physical boxes 153,650; subtree box sums are **2.00× unique** for the initial visible
  set and **2.88×** for all 27 nodes;
- measured density times: **root-only 18–21 ms, initial visible 35–38 ms (1.9× root), all 27
  46–48 ms (2.3–2.5× root)**.

Time tracks box redundancy, but the root-only time is an **unattainable lower bound**: a bottom-up
DP still rasterizes every node's direct boxes once and ORs child mask windows into parent windows.
With 2.88× lazy box work, the best realistic reduction is roughly 1.0–2.0× unique box work plus
the OR cost — likely **20–30%**, not the 50–60% implied by comparing to root-only. On the
2600×1800 design, lazy all-node density is projected at ~2.3–2.5× the 1.14 µm root time
(~1.6 s at 2.34 M, ~2.2 s at 3.42 M, ~5.2 s at 8.31 M, assuming the sample's tree shape), so a
20–30% DP saving is ~0.3–1.5 s at the cost of per-node masks (16.8 MB at 4096²), window
alignment, batching, and new tests.

**Conclusion: do not implement the DP now.** Gate it on a benchmark of the actual real hierarchy
showing all-visible-node density time materially above root-only (e.g., ≥2×) *and* missing the
target. If that happens, build one shared die-wide lattice, walk post-order, rasterize each node's
direct boxes, OR child windows into the parent (union is associative and `rasterize_box_range` is
window-consistent, so this is identical to the lazy raster), cache areas for all nodes, and cache
loops only for the selected node or under a bounded byte budget. Prior art: the unmerged
`origin/performance_dev` branch's `_merged_node_sets` (commit `d9178dc`) is the exact-geometry
analogue. The benchmark now prints root-only vs initial/all ratios alongside the box redundancy.

## As built (2026-12-13)

- `vlsi_viewer/raster_contour.py` (new): `raster_grid`, `raster_union_mask`, and a vectorized
  boundary tracer (`mask_loops`) with a left-turn saddle rule, collinear simplification, and a
  2M-edge cap. 13 pure tests.
- `PhysicalData`: fixed `contour_backend` (`pixel`/`exact`/`none`), `contour_pixel`,
  `_contour_grid`, 2-slot raster semaphore, `_pixel_mask`, `_ensure_pixel_area`/`_loops`.
  Contour-first stores area+loops; density-first re-rasters for a later contour click. Exact
  caches/algorithm unchanged; exact-internals tests opt in explicitly.
- CLI/config: `--contour_backend {pixel,exact,none}`, `--contour_pixel`,
  `--contour_max_side`; defaults 0.5×grid, 4096 px, 2 slots, 2M trace edges.
- `model._LazyDensity` schedules no jobs for `none`; `LayoutView.toggle_contour` is a status
  no-op; the status text is “Computing contour…”.
- `sample_data/bench_pixel_contour_density.py` (new); the old exact benchmark builds with
  `contour_backend="exact"`.

### Measured

Bundled sample (grid 3.0, 1.5 µm analysis; `--repeat 1 --check`):

- all 27 densities **46 ms vs 437 ms exact (9.5×)**; initial visible set 37 vs 312 ms (8.5×);
- per-node area error max **2.92%**, |ΔDensity| max **1.20 pp**; total trace 17 ms;
- DP preview: unique 153,650, Σsubtrees 2.88×, initial 2.00×.

Real design 2600×1800, grid 2.28 (1.14 µm analysis; tiled sample; `--real-design --check`):

| Boxes | Exact area | Pixel area | Area err | Exact loops | Pixel mask+trace |
|---:|---:|---:|---:|---:|---:|
| 2.34 M | 2.51 s | 0.67 s | +1.09% | 4.54 s | 0.75 s (86 loops) |
| 3.42 M | 3.73 s | 0.96 s | +0.93% | 6.63 s | 1.03 s (79 loops) |
| 8.31 M | 9.27 s | 2.21 s | +0.11% | 15.89 s | 2.25 s (48 loops) |

- 0.57 µm: 1.24/1.68/3.69 s, ~231 MB peak, +0.54/+0.48/+0.07%.
- 0.228 µm (layout display oversample): 5.02/6.39/13.11 s, ~1447 MB peak,
  +0.24/+0.18/+0.04% — slower than exact at every size; not viable for the analysis path.
- Full suite: **920 passed**; exact benchmark still passes with the exact backend.
- Review fixes: the sample benchmark's all-node gate now compares seconds to 0.150 s;
  the exact heavy-rect LRU test opts into exact; added pixel loop-LRU, window-offset,
  macro-mask, density-formula-with-macro, and whole-die-area tests.

The DP round remains gated on a benchmark showing the lazy all-node time is insufficient; the
current 8.5–9.5× sample win and 4–7× real-scale win mean it is not needed for this round.
