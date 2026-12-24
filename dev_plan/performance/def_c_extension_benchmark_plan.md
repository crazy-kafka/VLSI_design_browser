# DEF Parser C-Extension Feasibility Benchmark — Plan

## Context

The user wants an evidence-based answer on whether the DEF parser should be accelerated with a CPython C extension (full rewrite vs partial hot-path rewrite). The real-design logs in `dev_plan/issues/` establish the motivating gap:

- On the chip-level `lx956c_ioe` routed DEF (2.1 GB gzipped; **284,908,802 lines**, **373,423,631 points**, **253,607,592 shapes**, 3,355,697 instances), **physical/def mode** reads only COMPONENTS and finishes in ~25–30 s (`End DEF parsing in 25.17 s` / `26.54 s`).
- **Metal mode** reads the same DEF twice: component pass ~44 s, then **routing pass (SPECIALNETS + NETS) = 5,940.63 s single-core (~102 min total)**; with `--jobs 8` the routing stage is still ~1,780 s (09-15) / ~1,697 s (09-16). The parser therefore costs **thousands of seconds** in metal mode versus ~30 s in physical mode.
- The 2026-09-14 `cProfile` (`real_design_log_0914.md`) shows the cost is concentrated in the **wiring parser**, not COMPONENTS:
  - `__scan_tokens`: 2,007.58 s tottime, 3,139.66 s cumtime (~275.7 M calls)
  - `__add_regular_wiring`: 788.90 s tottime, 3,665.37 s cumtime
  - `__add_special_wiring`: 699.80 s tottime, 1,998.78 s cumtime
  - `re.Match.group`: 498.02 s tottime (~4.87 B calls)
  - `_split_points`: 337.99 s tottime (~275.7 M calls)
  - `re.Pattern.finditer`: 246.52 s tottime (~279 M calls)
  - `fetchLineGz`: 244.73 s tottime
  - `_resolve_coord`: 174.97 s tottime (~291.8 M calls)
  - `_emit_special`: 167.02 s tottime (~74.8 M calls)
  - Shapely (`ShapeStream` downstream sink, not parser): 256.11 s tottime / 1,465.88 s cumtime
- Parallel notes (`dev_plan/metal/metal_round3.md`) add other wall-time factors: one giant power-net statement (~58.7 M lines) creates an ~830 s critical slice, and each of 8 workers rescans the whole file (~211 s each). Those are architectural/parallelism issues adjacent to parser speed; the benchmark will report parser time separately from sink/parallel overhead.
- The parser already streams lines and bounds giant statements (`__read_statement`, statement chunking), and existing Python optimizations sped up component parsing; the remaining multi-billion-call wiring loop is the prime C-extension target. Component-only C acceleration will not solve the 5,940 s metal-mode cost.

**This is a benchmark/feasibility study**, not a production integration. All work goes in one temporary directory in the working tree (`_def_c_bench_tmp/`), left untracked and not committed; no production parser files are modified.

**Environment findings:** Python 3.9.7 (win-amd64), headers/libs present (`include/Python.h`, `libs/python39.lib`). No `cl`, `gcc`, `clang`, or Visual Studio Build Tools installed. Network works; portable `ziglang` 0.17.1 wheel (win_amd64, ~102 MB) is available from PyPI. Bootstrap `zig cc` inside `_def_c_bench_tmp/toolchain/` (no system install); if the probe extension fails to build/link, fall back to a portable MinGW-w64 archive extracted in the same temp dir.

## Approaches Compared

1. **Baseline (`py`)**: unmodified repository `DefParser` / `instance_info_from_def` / `parse_def`.
2. **Partial hot-path C (`partial`)**: keep Python orchestration, statement reading/joining, form regex/lookahead, section dispatch, net bookkeeping, object model, and sink/stream code; replace the dominant wiring inner kernels with CPython C functions:
   - `scan_form_c`: a single C call per wiring form replacing `__scan_tokens` + `_resolve_coord` + `_split_points` (regex token stream, `*` coordinates, `VIRTUAL`, `RECT`, vias, keyword skipping, errors); returns points/vias/rects in the existing tuple shapes, so Python still runs the form loop, stats, and builds `DefWire`/`DefSWire` objects.
   - `parse_component_line_c`: canonical component-line parser equivalent to `parse_component_line` (secondary, for the physical/def component path); returns `None` for unusual forms so the existing regex remains authoritative.
   - Fallback to the Python kernels for unsupported/non-ASCII cases; measure fallback count.
3. **Full C rewrite (`full`)**: a CPython C extension that parses the whole DEF in C (section dispatch, components, pins, blockages, tracks, NDR rules, regular/special nets and wiring, stats), builds the same Python objects, and invokes the same sinks/callbacks. A Python facade preserves `DefParser`'s public API, class attributes, options, warnings, cancellation/heartbeat, stats, and streaming behavior. If C meets syntax/options it cannot reproduce exactly, it raises an internal unsupported marker and the facade reruns with the Python baseline, so parity is never silently broken; fallback counts are reported and C speedups only quoted for inputs parsed entirely in C.
   - Design for the real giant-statement memory case: the prototype may consume a text buffer for benchmark fixtures, but must also evaluate/record peak memory and document that a production full rewrite needs an incremental C reader/statement chunker instead of loading a 5 GB statement into memory; benchmark a single huge-statement fixture to expose this.

## Workspace Layout

Create `_def_c_bench_tmp/` in the repository root (untracked):
- `bootstrap_toolchain.py` — download/extract portable `ziglang` wheel, locate `zig.exe`, build/import a trivial CPython probe; portable MinGW fallback.
- `src/def_partial.c` — partial hot-path kernels.
- `src/def_full.c` — full C parser extension.
- `def_partial.py` — temp backend wiring (monkeypatch/subclass of baseline parser using C kernels).
- `def_full.py` — `FullDefParser` API-compatible facade and fallback wrapper.
- `make_fixtures.py` — deterministic synthetic fixtures under `fixtures/`.
- `profile_baseline.py` — cProfile reports for component conversion and full routing/net parsing.
- `parity.py` — canonical output digest/comparison and API-surface checks.
- `bench.py` — isolated subprocess benchmark runner writing `results.json` and console tables.
- `run_tests_with_backend.py` — run existing DEF-related pytest files with a temp shim swapping `partial` or `full`.
- `results.md` — final tables, consistency/API findings, and recommendation.

## Workloads and Methodology

**Primary workload is the metal/wiring parser.** Fixtures/workloads:
- `sample_data/metal/sub.def` — 13,550 components, 14,777 nets, 2 specialnets; full `DefParser` (`parse_net`, `parse_specialnet`, `parse_ndr`) and `parse_def`-style streaming sink; also component conversion as a small baseline.
- `sample_data/real/nangate45/gcd_nangate45.def` — real OpenROAD/Nangate45 DEF with indented pins, specialnets, nets, NDRs.
- **Real-shaped synthetic routed DEF** generated in `fixtures/`: proportions matching the chip-level log where practical — many regular nets with multi-point wires (including `*`, vias, `VIRTUAL`, `RECT`, multiple forms/layers), and a **single giant special-net statement** with hundreds of thousands of lines/forms/points (e.g. `+ VIA` / routed path forms) to exercise `__scan_tokens`, `_resolve_coord`, `_split_points`, `__add_special_wiring`, `_emit_special`, and the giant-statement path. Tune size so baseline runs in a few seconds to ~20 s; record exact line/form/point counts and scale measurements to the real log counts separately (clearly marked as extrapolation).
- **Physical/def component workload (secondary):** 200,000-component synthetic DEF from the same generator style as `sample_data/bench_def_components.py`; raw `DefParser` and `instance_info_from_def` — to show component-path gains versus the wiring-path payoff.
- **Option/edge matrix on small fixtures:** `parse_pin`, `parse_blockage`, `parse_net`, `parse_specialnet`, `parse_ndr`, `skip_comp`, `IGNORE_PHY`/`IGNORE_FILLER`, component sink, net sink, `lines=`, `.gz`, `cancel`/`puts`, unusual component lines, `*`/RECT/virtual/RECT/POLYGON/VIA wiring edge cases.

**Timing method:** each implementation/workload runs in its own subprocess; LEF/setup outside timed region; warm-up then adaptive timed repetitions (at least 3, capped for practicality), `gc.collect()` before timing and GC disabled only inside timed region; report median/min, seconds, throughput (lines/s, forms/s, points/s), and speedup. Interleave implementations/rounds and record machine/date. Separate parser-only timing (e.g. counting/no-op sink) from downstream `ShapeStream`/sink timing so parser gains are isolated; also report combined `parse_def`/stream timing where feasible. Record peak memory for the giant-statement fixture (via Windows process APIs or `tracemalloc` labeled as Python-only) to expose buffer-copy/memory risks.

**Consistency / API checks:**
- Compare exact canonical digests of `designName`, `dbUnit`, die area/shape/width/height, tracks, NDR rules/layers, components, pins, blockages, nets (connections, wiring, swiring, polygons, via-point counts, rects, use/special flags), stats, declared vs parsed counters, and `instance_info_from_def` / `parse_def` outputs across all fixtures.
- Check object types and attributes match `DefComponent`, `DefPin`, `DefNet`, `DefWire`, `DefSWire`, `DefSPolygon`, `DefTrack`, `DefNdrRule`, `DefBlockage`; check warnings, `*`/RECT error behavior, sink callback argument order/order of calls, cancel exception, stats, and option defaults.
- Run existing DEF parser tests via the temp backend shim (`tests/test_def_nets.py`, `test_def_ndr.py`, `test_def_tracks.py`, `test_parsers_eda.py`, `test_routing.py`, `test_metal_diagnostics.py`, relevant `test_real_samples.py`) and record pass/fallback counts.

## Execution Steps

1. **Bootstrap temp workspace and toolchain.** Create `_def_c_bench_tmp/`, download/extract `ziglang`, locate compiler, compile/import `_probe.pyd` with Python 3.9 headers/libs; record exact flags; fall back to portable MinGW if needed. Verify: probe imports and returns sentinel.
2. **Create fixtures and profile baseline.** Generate deterministic fixtures + manifest; profile baseline on `sub.def`, `gcd`, and the real-shaped routing fixture; confirm top hotspots match the log-derived list and record form/point counts. Verify: profile output quantifies scan/split/resolve/emit/object vs sink/IO.
3. **Measure baseline (`py`).** Run `bench.py` across all workloads/options; save raw timings and parity digests. Verify: baseline variance measured; parser-only vs sink/stream times separated.
4. **Implement/validate partial C kernels.** Write `src/def_partial.c` (`scan_form_c`, `parse_component_line_c`), wire via `def_partial.py` without editing repo files; run `parity.py` across samples, synthetic, and edge cases; check fallback counts. Verify: parity equality; `run_tests_with_backend.py --backend partial` passes targeted tests.
5. **Implement/validate full C parser.** Write `src/def_full.c` parsing text buffers in C with all sections/options used by repo, constructing existing Python classes, supporting component/net sinks, puts/warnings, cancel/heartbeat, filters, stats, early-stop; facade handles `.gz`/`lines`; unsupported syntax/options fall back to baseline. Verify: `parity.py` zero C-path mismatches; all targeted DEF tests pass with `--backend full`; fallback cases recorded.
6. **Run final benchmark and produce analysis.** Run all three implementations across workloads with repeats; write `results.json` and `results.md` with timings, speedups, throughput, scaling/extrapolation to the 284.9 M-line / 373 M-point real log, memory observations, fallback rates, parity/API results, and test results. Verify: identical canonical outputs on compared workloads; raw repeats included.
7. **Give conclusion and recommendation.** Report measured differences per path, consistency/API equivalence, build/maintenance/memory/portability costs (including giant-statement streaming requirement and that ShapeStream/parallel scheduling remain separate costs), and whether full or partial C rewrite is justified. Do not modify production code in this task.

## Critical Existing Files (reference/read-only)

- `vlsi_viewer/parsers/DEF/defParser.py`, `compiledRe.py`, `defNet.py`, `defWire.py`, `defSWire.py`, `defPin.py`, `defTrack.py`, `defBlockage.py`, `defNdr.py`, `defSPolygon.py`
- `vlsi_viewer/parsers/convert.py` (`instance_info_from_def`), `vlsi_viewer/parsers/routing.py` (`parse_def`, `ShapeStream`)
- `sample_data/bench_def_components.py`, `sample_data/real/nangate45/gcd_nangate45.def`, `sample_data/metal/sub.def`, `sample_data/eda/core.def`
- `tests/test_def_nets.py`, `tests/test_def_ndr.py`, `tests/test_def_tracks.py`, `tests/test_parsers_eda.py`, `tests/test_routing.py`, `tests/test_real_samples.py`, `tests/test_metal_diagnostics.py`
- `dev_plan/performance/def_parsing_review.md`, `dev_plan/issues/real_design_log_0914.md`, `dev_plan/issues/real_design_log_0915.md`, `dev_plan/issues/real_design_log_0916.md`, `dev_plan/metal/metal_round3.md`

## Verification

- `python _def_c_bench_tmp/bootstrap_toolchain.py` — toolchain probe builds/imports.
- `python _def_c_bench_tmp/profile_baseline.py` — hotspot profile generated and compared with log expectations.
- `python _def_c_bench_tmp/parity.py` — zero mismatches on compared workloads; object types, attrs, warnings, errors, sinks, and option matrix checked; fallback counts reported.
- `python _def_c_bench_tmp/run_tests_with_backend.py --backend partial` and `--backend full` — targeted DEF tests pass (fallback cases documented).
- `python _def_c_bench_tmp/bench.py` — writes timing/throughput/speedup tables and consistency summary to `_def_c_bench_tmp/results.json` and `results.md`.
- `git status --short` — no tracked repository files modified; only `_def_c_bench_tmp/` untracked (existing untracked files untouched).
