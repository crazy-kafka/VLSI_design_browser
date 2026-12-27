# Review Follow-Up Fix Plan — C DEF Parser Safety, Launch Robustness, General Bugs, Performance

## Context

`dev_plan/performance/code_and_def_c_parser_review.md` was treated as a reference, not as an
authority. Independent inspection confirmed most of its P0/P1 findings, identified a few nuances,
and rejected/outdated one claim:

**Confirmed in current tree**
- **C extension safety/UB:** `parse_int_slice`/`parse_uint_slice` overflow math is off by 10× and
  `INT64_MIN` conversion is UB; NDR float-to-int cast happens before range checks; `snprintf`
  truncation length can over-read in `nb_emit_regular`; `vias_setdefault` ignores `tokvec_via`
  failure; `buf_reserve` lacks `size_t` overflow guards; cached `line_total` can go stale if a
  callback mutates a `lines=` list; DIEAREA signed width/height subtraction can overflow; trailing
  `\t` escapes `parse_component_canonical`'s tab scan.
- **Facade/deploy/logging:** plain-file `_chunks_for` omits UTF-8; baseline `DefParser` and
  `parallel` readers also mix platform default decoding with raw UTF-8 assumptions; parallel
  workers report cumulative `cparser` stats instead of per-task deltas; `parser_log` reports
  `effective=c` when zero DEFs were parsed; `deploy_def_c_ext.py` uses POSIX `shlex.split` on
  Windows.
- **High-impact general bugs:** `ui_metal.py` connects `stateChanged` before `_boxes` has an entry
  (unusable-layer crash); `PhysicalData._slice_for` includes sibling paths such as `cpu-0`/`cpu.1`;
  `TlefParser.__skipTo` double-prepends `END` for VIA/VIARULE and `__readProperty` skips one-line
  properties; `LefParser` pin/macro closing uses substring matching and has bounds/OBS bugs;
  ShapeStream uses `max(e0,e1)` for special extensions and `add_batch` skips counters/flush;
  `_NAME_FLAGS` applies uppercase patterns case-sensitively without grouping; `parallel.Reader`
  crashes on `END   ` / encoding mismatch / temp-name collisions; `metal.py` leaves a writer open
  on non-Cancelled exceptions; `genericView.py` typo/root import and worker pools lack shutdown.
- **C performance:** `via_get` is O(points × vias); `find_next_form` retries grammar at every byte;
  `scan_tail`/`parse_net_statement` repeat passes; `time(NULL)` runs per line; pins/blockages copy
  byte-by-byte.

**Not reproduced / needs decision**
- Review A3 claims `metrics._flatten` crashes on empty designs at `metrics.py:313-326`; current code
  has no `_flatten` there and `_build_hierarchy`/`InstanceTable.flatten` already guard empty arrays.
  Add an empty-design regression test to confirm; do not rewrite without a reproduction.
- Single-point `DefSWire` with `PATH` width (review A10) needs a focused semantic test against the
  reference behavior before changing; leave deferred unless a test demonstrates the expected fix.
- Review A13 macro/physical-only semantics, Verilog parser overhaul, pure-Python DEF dialect
  overhaul, giant power-net streaming/bytes ingest/C ShapeStream batching/Reader acceleration, and
  Part A performance rewrites are deferred (P2/large); keep this pass surgical and verified.

## Recommended Approach

### Task 1 — C extension memory safety and correctness

Files: `vlsi_viewer/parsers/DEF/_def_parser_c.c`, `tests/test_def_c_parser*.py`.

- Fix `parse_int_slice`/`parse_uint_slice` using a `uint64_t` accumulator and a loop check
  `acc > (limit - digit) / 10` with `limit = INT64_MAX` or `INT64_MAX + 1` for negative; return
  `INT64_MIN` without casting an out-of-range positive value; keep overflow returning failure
  (safe fallback). Add boundary tests for 17/19-digit coordinates, `INT64_MAX`, `INT64_MIN`, and
  overflow.
- Reorder NDR float conversion to bounds-check `dv >= -9e18 && dv <= 9e18` before casting to
  `long long`; treat NaN/out-of-range as float (or fallback).
- In `nb_emit_regular`, retry allocation with `snprintf`'s reported length or clamp copied length
  to `cap - 1` on truncation; bound `size_t` to `int` precision casts.
- Make `vias_setdefault` return `int`, propagate `tokvec_via` OOM through `scan_tail` to
  `pymem(c)` (freeing any owned buffer).
- Harden `buf_reserve` against `size_t` overflow (`extra > SIZE_MAX - len - 1`, cap doubling
  clamp).
- In `lines_mode`, re-read `PyList_GET_SIZE` before `PyList_GET_ITEM` (or detect mutation relative
  to the cached size and fall back safely).
- Compute DIEAREA width/height with unsigned span arithmetic; return `unsup` fallback if span
  exceeds `int64_t`.
- Fix the trailing-`\t` scan in `parse_component_canonical` (check `i < n` for `\t`, `i + 1 < n`
  for double spaces).
- Add focused regressions alongside existing parity tests; keep all fallback/error parity.

### Task 2 — Facade decoding, worker logging, deploy portability

Files: `vlsi_viewer/parsers/DEF/cparser.py`, `vlsi_viewer/parsers/DEF/defParser.py`,
`vlsi_viewer/parallel.py`, `vlsi_viewer/parsers/parser_log.py`, `deploy_def_c_ext.py`, tests.

- Make plain-file DEF reads explicitly UTF-8 in `cparser._chunks_for` and baseline `DefParser`
  (plain/gzip) so fallback behavior is consistent; close file handles safely on parse exceptions
  (baseline `DefParser.__init__` try/finally) and accept `pathlib.Path` where baseline uses
  `.endswith`/open. Align `parallel.Reader`/`scan_work_units` decoding to the same UTF-8 policy
  where they read text/binary.
- Snapshot `cparser.get_stats()` at worker entry in `_worker` and report the per-task delta in the
  worker parser outcome log.
- Update `parser_log.log_parser_outcome` for the `c_parses == 0 and fallbacks == 0` case to report
  no DEF parsed (e.g. `effective=none (no DEF parsed)`) instead of `effective=c`.
- Add a small `threading.Lock` around global `cparser.STATS` mutations/reset/get (fallback cost
  remains documented).
- Fix `deploy_def_c_ext.py` compiler splitting for Windows: `shlex.split(..., posix=(os.name !=
  "nt"))` with surrounding quote stripping (extract a testable helper) and remove the duplicated
  Windows/POSIX import branch in `_build_with_distutils`.
- Add tests for UTF-8 non-ASCII plain/gz fallback, Path input, worker stat deltas, zero-parse log,
  Windows-style `--cc` parsing, and file-handle cleanup.

### Task 3 — General high-impact correctness fixes (verified findings)

Files: `vlsi_viewer/ui_metal.py`, `vlsi_viewer/physical.py`, `vlsi_viewer/parsers/LEF/*`,
`vlsi_viewer/parsers/routing.py`, `vlsi_viewer/parsers/convert.py`,
`vlsi_viewer/parallel.py`, `vlsi_viewer/metal.py`, `vlsi_viewer/genericView.py`,
`vlsi_viewer/coordinateProcess.py`, `vlsi_viewer/model.py`, `vlsi_viewer/ui_main.py`,
`vlsi_viewer/ui_layout.py`, tests.

- **MetalPanel:** set initial checkbox state and register `_boxes[layer.name]` before connecting
  `stateChanged` (or use `_syncing`), and test construction/toggling with an unusable layer.
- **PhysicalData._slice_for:** start descendants at `searchsorted(path + "/", side="left")`, handle
  an exact leaf match separately, and test paths with `-`, `.`, `$`, `#`, spaces and an exact leaf
  query.
- **LEF parsers:**
  - pass bare `VIA`/`VIARULE` names to `__skipTo` (which already prepends `END`);
  - skip `NONDEFAULTRULE` blocks and strip `;` from layer names;
  - apply `__applyProperty` for one-line properties and make multi-line quote/semicolon scanning
    quote-aware;
  - anchor/escape exact `END <name>` checks with bounds guards for pins/macros, fix OBS
    final-line bound, and relax/namespace regexes for real LEF names (`[^\s;]+`, `\s+`).
- **ShapeStream:** preserve per-end extensions `e0`/`e1` through `_add_special`, `_add_wire`,
  `_add_box` and the rectilinear fast path (map extension to the lower/upper end correctly,
  including reversed endpoints); update `add_batch` to maintain `_count`, auto-flush,
  `n_emitted`/`by_layer` consistently for rects/diagonals/polygons; handle
  `MultiPolygon`/`GeometryCollection` after `buffer(0)` in `_add_polygon`. Add focused geometry/
  counter/db-replay/self-intersecting-polygon tests.
- **Convert:** apply `_NAME_FLAGS` to uppercased names with grouped regexes
  (`^(?:BUF|CKBD)`, etc.); test lower-case and substring cases.
- **Parallel/metal/UI cleanup:** guard `END   ` split in `Reader._lines`; use collision-safe temp
  names for unpacked gz; close/cleanup `SectionWriter` on all exceptions in `metal.py`; fix
  `genericView.py` `disconncet` typo and root `utils` imports; add worker pool
  `shutdown()`/`waitForDone` hooks called from `MainWindow`/`LayoutView` close handlers (verify
  headless GUI tests).
- Do not change the ambiguous single-point PATH behavior or Verilog grammar in this task.

### Task 4 — C parser performance quick wins (benchmark-gated)

Files: `vlsi_viewer/parsers/DEF/_def_parser_c.c`, `sample_data/bench_def_c_parser.py`,
`_def_c_bench_tmp` validation, tests/bench report.

- Replace per-segment `via_get` linear scans with a monotonic via cursor threaded through
  `nb_emit_regular`/`nb_emit_special` (O(points + vias)).
- Optimize `find_next_form`: skip non-candidate bytes early, precompute keyword lengths instead of
  `strlen` in inner loops, and avoid work for plain coordinate digits/whitespace.
- Reuse the `first_fi` already computed by `find_next_form` instead of reparsing the first form.
- Merge redundant `scan_tail` pre-scan checks into one pass where safe; use length-bounded
  `memchr`-based `contains` (do not substitute unbounded `strstr` on slices).
- Copy contiguous spans instead of `buf_append_char` per byte in `extract_pins`/`extract_blockages`.
- Throttle `time(NULL)` heartbeat checks when `heartbeat_seconds > 0` (keep exact per-line behavior
  for `HEARTBEAT_SECONDS == 0` and existing cancel tests); optionally combine component canonical
  pre-scan/tokenization and precompute enum lengths if benchmarks justify.
- Benchmark before/after with `sample_data/bench_def_c_parser.py` and existing fixtures, keeping
  exact parity and 0 fallbacks. Defer direct inbuf/linebuf slices (pointer-lifetime risk), bytes
  ingest, giant power-net incremental streaming, C native ShapeStream batches, and Reader
  acceleration.

### Task 5 — Verification, docs, review status

- Rebuild extension with `deploy_def_c_ext.py --cc "<zig> ..."`; smoke launch passes.
- Add empty-design regression test for the review's unconfirmed `_flatten` claim; if it passes,
  record it as not applicable/outdated instead of changing metrics code.
- Run focused suites (`test_def_c_parser.py`, `test_def_c_parser_parity.py`,
  `test_deploy_def_c_ext.py`, `test_parser_log.py`, LEF/physical/UI/routing/metal tests), then full
  `python -m pytest -q` (baseline 1132 passed).
- Run benchmark sanity (`routed_mixed_parse`, `routed_mixed_parse_def_stream`) and record
  before/after P1 micro-optimization numbers.
- Update implementation report and append a resolution/deferred note to the review doc or dev_plan
  record; explicitly list deferred P2/large items and the rejected/unreproduced `_flatten` claim.

## Non-goals / deferred backlog

- Verilog parser rewrite (token gluing/comments/escaped IDs/cycle writers), pure-Python DEF
  grammar/encoding dialect overhaul, giant power-net streaming in C/Python, C `bytes` ingest,
  native C ShapeStream batches, `Reader` statement-scan acceleration, vectorized
  `build_physical`/assembler walks, `layout_map` raster memory, `fill_instances` sample bounds, UI
  spinbox/tree performance, `_read_head` 64 KiB limit, and macro physical-only semantic redesign.
