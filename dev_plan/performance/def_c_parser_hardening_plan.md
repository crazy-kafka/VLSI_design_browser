# C DEF Parser Beta — Hardening and Next-Performance Plan

## Context

The beta C DEF parser (`vlsi_viewer/parsers/DEF/_def_parser_c.c` + `cparser.py`) is committed on
`feature/def-parser-c-extension` and benchmarks well on parsing (5.3–7.9x parser/stream, 2.8–5.1x
`parse_def` + `ShapeStream`, 1.9–2.3x components; 1064 tests pass). An external review proposed
hardening and performance follow-ups. Independent analysis confirms several points and identifies an
additional defect:

1. **Real C defect found during analysis (not in the review):** in `parse_ndr_statement`
   (`_def_parser_c.c`), `rname` is `Py_DECREF`'d immediately after constructing `DefNdrRule`, then
   used again in the no-layer warning (`PyUnicode_FromFormat(..., rname)`): use-after-free. Several
   early `return unsup(...)` branches inside the NDR layer loop also leak `layers`, `unparsed`, and
   `rule`.
2. **Fallback/heartbeat interaction is a real bug:** `CDefParser._side_effects` is set by `puts` and
   every `_heartbeat` call, so a routine 30-second progress line permanently blocks safe fallback;
   a rare late `UnsupportedDef` after minutes of parsing becomes a hard `RuntimeError` even when no
   data callback has fired. Only component/net sink output needs to block fallback; logging/progress
   should not (duplicate progress lines are acceptable and can be noted).
3. **Memory delta is real but partly explainable:** C mode peaks ~4–53 MB higher on the local
   cases. Some of this is per-segment temporary Python allocation in C (`make_wire`/`make_swire`
   rebuild layer/rule/width/shape strings/ints for every segment instead of per form), plus chunk/
   line buffers; repeated-parse profiling is needed to distinguish retention/leaks from allocator
   high-water marks. The NDR bug also needs correction before trusting memory measurements.
4. **Differential tests are thin:** 11 tests leave chunk-boundary splits of tokens/`;`/`VIRTUAL`/
   `RECT`/glued `*`, EOF without `;`, malformed-line parity, no-layer NDR warnings, non-ASCII
   fallback, and heartbeat/log-side-effect fallback untested.
5. **ShapeStream is now the end-to-end metal bottleneck:** local `parse_def` C time is 1.69 s on
   `routed_mixed` versus 0.52 s parser-only (~1.17 s in `ShapeStream`/geometry). However, releasing
   the GIL only matters for internal threads (not used; `--jobs` uses processes), and a full C
   `ShapeStream`/batch sink would duplicate complex semantics (layer/NDR rules, jogs, diagonals,
   polygons, frames, DB `on_batch`, counters). The first step should be profiling and a low-risk
   optimized fast path in the existing Python `ShapeStream`, with a full native batch sink deferred
   unless profiling shows it is still necessary.
6. **`--jobs` floor is confirmed:** workers still use the Python `Reader` statement scan and one
   giant power-net statement is atomic; C helps per-worker parsing but wall speedup tapers at high
   `--jobs`. Reader-scan acceleration or giant-statement splitting are separate, larger changes.
7. **Benchmark reproducibility:** the production benchmark scripts currently live only in untracked
   `_def_c_bench_tmp/`; a tracked, self-contained benchmark script should be added.
8. **C file structure:** keep one translation unit (required for the single deployment script), but
   add a clear section index/headers rather than splitting into multiple files.

## Recommended Approach

### Task 1 — Correctness fixes in C and the fallback policy

Files: `vlsi_viewer/parsers/DEF/_def_parser_c.c`, `vlsi_viewer/parsers/DEF/cparser.py`,
`tests/test_def_c_parser.py` (plus new parity test module if cleaner).

- Fix `parse_ndr_statement`: retain a reference to the rule-name string until after the no-layer
  warning (or use `PyObject_Repr` on the rule's `rule_name`), route every failure inside/after
  allocation through a single cleanup label that decrefs `layers`/`unparsed`/`rule`/`lay` and frees
  any temporary, and audit similar early-return paths in `parse_diearea_line`, `parse_net_statement`,
  `parse_tracks_line` and `extract_blockages` for missing frees/refcounts.
- In `cparser.py`, split side-effect tracking into **data side effects** (component/net sink
  callbacks) versus **log/progress side effects** (`puts`, warnings, `_heartbeat`). Allow safe
  fallback after only log/progress output; continue raising the beta error if a data callback has
  emitted. Ensure the fallback wrapper suppresses the duplicate `Load DEF file` line and add a
  visible fallback warning/info record.
- Add regression tests:
  - C vs Python parity for an NDR rule with no `LAYER` clause (warning text/rule kept, no crash),
    malformed NDR lines with fallback, and repeated parses (refcount/cleanup).
  - Heartbeat firing (`HEARTBEAT_SECONDS = 0` or tiny) before a late `UnsupportedDef` on no-sink
    parsing must fall back successfully (no `RuntimeError`), while the same case with a
    component/net sink callback must still refuse fallback to avoid duplicates.
  - late unsupported syntax after warnings but no sink falls back.

### Task 2 — Differential hardening and memory reduction

Files: `tests/test_def_c_parser.py` (or new `tests/test_def_c_parser_parity.py`),
`vlsi_viewer/parsers/DEF/_def_parser_c.c`, `vlsi_viewer/parsers/DEF/cparser.py`.

- Expand differential tests with deterministic random/targeted chunk splitting (including 1–17
  char chunks and boundaries landing inside tokens, inside `( ... )` points, between `-`/name,
  around `;`, `VIRTUAL`, `RECT`, `VIA`, glued `*`, comments and multi-line statements), EOF without
  terminating `;`, malformed statements/expected errors, non-ASCII identifiers (fallback path),
  `.gz`, `lines=` lists/generators, warnings/puts, and cancel/heartbeat behavior. Compare full
  canonical state/stats/callbacks/exception types, not just successful cases.
- Reduce C allocation/memory high-water marks without changing behavior:
  - Build/cache per-form Python objects once in C: resolve layer/rule/width/shape strings and
    `DefSWire` shape constants per form/net instead of per segment; reuse immutable Python objects
    where the Python baseline reuses them.
  - Add a fast `lines=` path that consumes a concrete list/tuple of lines directly in C (or in
    bounded slices without the current `list(lines)` copy plus `"".join` copy), while preserving
    snapshot/fallback behavior for iterators and the same line/statement statistics.
  - Free/reuse temporary buffers promptly; check `Buf`/`TokVec` capacities left alive across the
    whole parse.
- Profile repeated C vs Python parses on the benchmark fixtures (peak RSS and Python `tracemalloc`
  where applicable) before/after; record whether any actual leaks remain. Add regression coverage
  that catches leaked NDR/error objects (e.g., repeated warning/fallback paths and `sys.getrefcount`
  checks on cached/global classes where practical).

### Task 3 — Profiling-guided ShapeStream fast path

Files: `vlsi_viewer/parsers/routing.py`, `sample_data/bench_def_c_parser.py` (new tracked
benchmark), benchmark report.

- Profile `parse_def` with `def_parser="c"` and `ShapeStream` on `routed_mixed`/`sub.def` to
  confirm the ~1.17 s (69%) breakdown among `add_net`, `_add_regular`, `_add_special`, `_rules`,
  `_add_box`, `_emit`, `flush`, and sink calls.
- Implement a conservative fast path in `ShapeStream.add_net` for the common rectilinear
  regular/special wire case: cache layer/rule/width/spacing resolution per `(layer, rule)` during
  a net/batch, inline the common no-frame/no-jog rectangle emission into local bucket lists and
  counters, and reuse the existing `_add_box`/`_add_wire` path for diagonals, polygons, unknown/
  filtered layers, NDR edge cases and frames. Preserve exact counters, `on_batch` DB writer calls,
  frame placement and sink batches; verify against the full metal test suites and golden values.
- Measure local end-to-end speedup and update the report. Keep the decision point explicit: if the
  Python fast path does not materially reduce the remaining metal bottleneck, write a focused
  design note for a future C batch `ShapeStream` interface (packed rectangle batches via
  `bytes`/buffer without NumPy headers, per-net complex-case fallback); do not attempt a full C
  `ShapeStream` rewrite in this pass. No internal threading/GIL-release work: `--jobs` process
  parallelism remains the multi-core mechanism.

### Task 4 — Tracked benchmark harness, C organization, docs

Files: `sample_data/bench_def_c_parser.py` (new), `README.md`, `PARSERS.md`,
`dev_plan/performance/def_c_extension_implementation_report.md`,
`vlsi_viewer/parsers/DEF/_def_parser_c.c`.

- Add a self-contained reproducible benchmark script under `sample_data/` that generates small
  deterministic fixtures (component-only, routed mixed, giant specialnet) and benchmarks Python vs
  C (`parser`, `convert`, `stream`, `parse_def`+ShapeStream, sample metal, optional `--jobs`
  scaling), checking output parity and reporting median/min/max, throughput, fallback counts and
  peak memory. Document it in README/PARSERS.
- Add a section index/comment headers to `_def_parser_c.c` (reader/input, lexer/tokens, form grammar,
  object builders/net builders, section handlers, entry point) so the single translation unit stays
  navigable without changing the deployment script.
- Update the implementation report with: the NDR fix, fallback-policy fix, new differential test
  coverage, memory measurements, ShapeStream fast-path results, and remaining known limits
  (`--jobs` Python Reader scan/giant-statement atomicity deferred; C batch ShapeStream design note
  if needed).

## Verification

- Rebuild extension: `python deploy_def_c_ext.py --cc "<zig> cc -target x86_64-windows-gnu"` (and
  document Linux/CentOS command remains valid); smoke import passes.
- `python -m pytest tests/test_def_c_parser.py -q` and new differential tests pass; warnings/errors
  parity includes no-layer NDR and heartbeat-then-fallback cases.
- Full suite: `python -m pytest -q` (expect 1064+ passed), including metal sequential/parallel
  tests and default pure-Python paths unchanged.
- `python sample_data/bench_def_c_parser.py` produces reproducible parity + timing/memory tables;
  compare pre/post ShapeStream fast path and update benchmark report.
- Verify default runs still never import `_def_parser_c` and `--def-parser c`/`--jobs` behavior is
  unchanged.
