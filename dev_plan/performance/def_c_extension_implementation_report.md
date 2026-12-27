# DEF Parser CPython C Extension — Implementation Report

## Summary

Implemented the CPython C-extension DEF parser as an **opt-in beta feature**, keeping the
pure-Python `DefParser` and all existing call signatures as the default:

- New streaming portable C parser `vlsi_viewer/parsers/DEF/_def_parser_c.c` and API-compatible
  facade `vlsi_viewer/parsers/DEF/cparser.py` (`CDefParser`).
- New cross-platform build script `deploy_def_c_ext.py` (Python 3.9 + system C compiler, no
  network/third-party dependencies; `--cc`/`DEF_C_CC` for portable gcc/clang/zig drivers).
- CLI switch `--def-parser {python,c}` on `def` and `metal`; Python keyword `def_parser="python"`
  on `instance_info_from_def`, `parse_def`, `build_metal`, `parse_parallel`, `parse_chunk`.
- Propagated through `--jobs` workers (each worker process uses the selected backend).
- C input is consumed as bounded text chunks (file / `.gz` / `lines=`), stops at the last enabled
  section (so component-only modes stop at `END COMPONENTS`), and preserves warnings, heartbeat,
  cancel, streaming sinks and stats.
- Unsupported syntax falls back safely to pure Python; any sink/component callbacks already
  emitted by C are skipped during the fallback replay so outputs are never duplicated.
  Requesting `c` without a built, protocol-compatible extension fails with a rebuild hint.

### Hardening and performance pass (after external review + independent analysis)

- **Fixed a real C NDR defect found during independent review:** `parse_ndr_statement` used the
  rule-name string after decref in its no-layer warning and leaked `DefNdrLayer`/rule objects on
  early `UnsupportedDef` returns. The reference is now kept until the warning, and every failure
  path routes through one cleanup label that releases `rname`, `rule`, `layers`, `unparsed` and
  the in-progress layer. Regression tests verify warning parity, fallback and stable instance
  counts/refcounts over repeated good and malformed parses.
- **Split fallback side-effect tracking:** logging/progress output (`puts` warnings, heartbeats)
  no longer blocks safe fallback. A late unsupported construct after a routine heartbeat or
  warning falls back to Python (duplicating only log lines, not data). The later launch-hardening
  pass below extends this to callbacks emitted before fallback via prefix-skipping replay.
  Fallback logs a visible warning with the reason and suppresses the duplicate `Load DEF file` line.
- **Reduced C allocation overhead and input copies:** layer/rule/width/shape Python objects are
  built once per wiring form and reused across all its segments/rectangles, and shape strings
  are module-level interned constants. Concrete list/tuple `lines=` inputs are consumed directly
  by the C reader (each element is one line, including no-trailing-newline lists) without the
  previous list copy plus `"".join` chunk pass; generic iterators are snapshotted for safe
  fallback.
- **Differential coverage:** expanded `tests/test_def_c_parser.py` (now 22 tests) and added
  `tests/test_def_c_parser_parity.py` (now 42 tests): tiny file/gz chunk boundaries, deterministic
  random chunk splits with empty chunks, tokens/`;`/`VIRTUAL`/`RECT`/`VIA`/glued `*`/multi-line
  statements split across chunks, EOF without `;`, malformed input exception parity, non-ASCII
  fallback, warnings/puts, component/net sinks, `lines=` lists/tuples/generators/no-newline lists,
  cancel and heartbeat behavior.
- **ShapeStream fast path:** `ShapeStream.add_net` now handles common rectilinear regular/special
  wires and inline `RECT`s inline with cached layer metadata/rule resolution and direct bucket
  appends, delegating diagonals, polygons, unknown/filtered/unusable layers, NDR edge cases and
  complex forms to the original methods. Counters, sink batches, frame placement and `on_batch`
  are byte-for-byte identical to the previous implementation across fixtures/options.
- **C source organization:** kept the single translation unit required by `deploy_def_c_ext.py`
  and added a top-level section index plus numbered section headers.
- **Tracked reproducible benchmark:** added `sample_data/bench_def_c_parser.py` (deterministic
  temporary fixtures, fresh subprocesses, parity digests, timings, throughput, fallback counts,
  peak working set; optional `--include-jobs --jobs N`) and documented it in README/PARSERS.


### Issue #14 and launch-hardening pass

- **Multiline DIEAREA (Issue #14):** `parse_diearea_line()` now accumulates raw physical lines
  through the first line containing `;` using `read_line()` (preserving line counts, heartbeat,
  cancel and `Cancelled` behavior), then scans points with a `CompiledRe.re_pt`-equivalent scanner
  over the whole collected text. Multiline 8/10-point polygons now parse in C with
  `backend_used == "c"` and 0 fallbacks. The scanner also fixes the existing single-line parity
  gap where Python includes points after `;` on the final line while C stopped at `;`. Malformed
  cases (`DIEAREA` alone, one point, unclosed EOF/END DESIGN) fall back or raise with exact
  Python parity.
- **Extension protocol/launch check:** protocol version bumped to `"2"`; `cparser._extension()`
  validates protocol on fresh and cached modules and raises a rebuild-hint `RuntimeError` for
  stale/incompatible binaries instead of letting a signature mismatch surface as raw `TypeError`.
  `deploy_def_c_ext.py` smoke test now asserts protocol 2 and actually launches `CDefParser` on a
  tiny in-memory DEF through the list/tuple `lines=` path; extension replacement failures from a
  loaded artifact report a close-running-viewer/rebuild message. `sample_data/metal/quickstart.py
  --check --cparser` catches missing-extension `RuntimeError` and reports it cleanly.
- **Prefix-skipping fallback after data callbacks:** `CDefParser` tracks emitted component/net
  callbacks; on `UnsupportedDef` the pure-Python replay skips the already-emitted prefix and
  forwards the remaining callbacks once. A C/Python prefix mismatch raises a clear `RuntimeError`.
  Late non-ASCII/malformed input after sink output now succeeds via fallback with no duplicate
  callbacks instead of aborting the run.
- **Parser-type logging utility:** new `vlsi_viewer/parsers/parser_log.py` formats selected vs
  effective backend, extension protocol, fallback reason and fallback summaries. `convert`
  summaries include `[parser=...]`; `parse_def` records `DefRouting.parser_backend` and logs parser
  type; `build_metal` logs selected parser even for the Python default and logs outcome/fallback
  counts; parallel parent/workers report selected/effective parser through the existing `[wN]`
  tagged logging.
- **New tests:** 8/10-point multiline DIEAREA across file/gz/lines/tiny/random chunks and edge/
  error/heartbeat cases; protocol mismatch, deploy smoke/replace-target and quickstart launch-error
  tests; late callback replay tests; parser-log unit/integration tests.


### Review follow-up pass (2026-12-27)

- Fixed C extension UB/safety issues identified by independent review: integer parsing overflow
  (previously capped at 17 digits; `INT64_MIN` UB), NDR float cast range ordering with safe fallback
  for huge values, `snprintf` truncation clamping, `vias_setdefault` OOM propagation, `buf_reserve`
  overflow guards, `lines=` list mutation detection, DIEAREA span overflow fallback, and component
  trailing-tab scanning.
- Hardened facade/launch portability: explicit UTF-8 decoding for C/Python/parallel DEF readers,
  Path support and guaranteed file-handle close, per-worker `cparser` stats deltas, zero-parse
  logging (`effective=none (no DEF parsed)`), Windows-safe `deploy_def_c_ext.py` compiler splitting,
  and a lock around global C-parser stats.
- Fixed verified general review findings: MetalPanel unusable-layer init, PhysicalData delimiter
  slicing, TlefParser/LefParser skip/END/property/regex defects, ShapeStream asymmetric extensions /
  `add_batch` counters / multipart polygons, convert `_NAME_FLAGS`, parallel Reader END/encoding/temp
  handling, metal writer cleanup, genericView typo/imports, and GUI worker-pool shutdown.
- Applied benchmark-gated C hot-path micro-optimizations: monotonic via lookup cursor,
  `find_next_form` candidate filtering, first-form reuse, combined `scan_tail` pass, `memchr`-based
  `contains`, contiguous span copies in pins/blockages, and heartbeat clock throttling (0-second
  heartbeat behavior preserved).
- Added `tests/test_review_fixes.py` (16 tests) and extended deploy/parser-log/C tests. Full suite:
  **1152 passed**. Benchmark sanity on `routed_mixed`: parse 0.0122 s (5.08x), `parse_def` +
  ShapeStream 0.0250 s (3.91x), parity OK, 0 fallbacks (prior run 0.0129 s / 0.0298 s; host variation
  applies). Review A3 (`metrics._flatten` empty crash) was not reproduced; an empty-design regression
  test now guards it. Larger P2 items (Verilog/DEF grammar rewrites, giant-net streaming, bytes/C
  batches, Reader acceleration, vectorized physical walk, etc.) remain deferred and are listed in
  `dev_plan/performance/review_followup_fix_plan.md` / the review document.

### Issue #15 real-design validation (2026-12-27)

GitHub Issue #15 records a real `lx956c_ioe` run (2,083.9 MB gzip DEF, 281,546,018 lines,
326,576,549 shapes, one power-net statement of 57,548,205 lines / 4,895,829,387 chars) comparing
the beta C parser with the Python default:

| Mode | Python | C | C result |
|---|---:|---:|---|
| `def` DEF parse | 23.0587 s | 9.931 s | 2.32x; identical instances (3,336,890), boundary (8), hierarchy (28,029 nodes), boxes (3,336,888), pin points (11,838,473) |
| `metal` routing stage | 1,631.39 s | 764.74 s | 2.13x; total stages 1,693.43 s -> 809.90 s (2.09x); last worker chunk 9.4552 s -> 1.7111 s (5.53x) |
| Parser selection | `effective=python` | `effective=c`, `fallbacks=0` | worker `c_parses=9`, parent `c_parses=1`; all displayed shape/per-layer/input-text counters match |

Conclusions:

- **No functional defect, fallback, or deployment failure appears in the report.** Deployment
  built the extension and passed `smoke import ok`; only four unused-symbol compiler warnings
  were emitted. Those warnings are now removed from `_def_parser_c.c` (`starts_with`, `first_pos`,
  `new_net`, `cur`, and stale `form_pos`) and the local extension rebuilds with unused-symbol
  warnings treated as errors.
- **The lower `metal` speedup is expected from the C parser's scope, not a regression.** C replaces
  DEF grammar (5.53x on the last chunk; 2.32x whole-DEF in `def` mode), while `metal` still pays
  Python `Reader` scanning/statement accumulation, per-wire Python objects and `ShapeStream`
  geometry work, plus `def`-mode LEF/tree/physical costs outside DEF parsing. Giant power-net
  atomicity and deferred P2 items (Reader acceleration, giant-net incremental streaming/splitting,
  packed C `ShapeStream` batches) remain candidates only after profiling.
- **Issue #15 proves aggregate parity, not object-level parity.** Existing fixture differential
  tests cover C/Python parity; an optional object-level check on a real/subset DEF (sink geometry
  or counter digest) would close the remaining evidence gap.

Follow-up diagnostics added (Issue #15 plan): `parallel._worker` now records `reader_seconds`,
`parse_seconds` and `peak_rss_mb` (Linux VmHWM; falls back to end RSS), `parse_parallel` collects
them per worker, and `metal.parse_block` logs one INFO line for `--jobs` runs:
`metal: <block>: parallel routing workers: slowest w<i> <total>s (read <s>, parse+stream <s>), peak rss <MB>`.
This does not change counters or the `metal-summary:` schema.

Deployment-host follow-up procedure (the 2 GB design cannot be rerun in this repo):

1. Rebuild with `python3 deploy_def_c_ext.py` and confirm a warning-free build; rerun
   `metal --def-parser c --jobs 8` on `lx956c_ioe`.
2. Read the new worker line: if the slowest worker's `read` dominates, prioritize `Reader` /
   giant-statement handling; if `parse+stream` dominates, prioritize incremental giant-net
   streaming or packed C `ShapeStream` batches; if worker times are heavily skewed, prioritize
   giant-statement splitting/load balance; use worker peak RSS to judge giant-net memory risk.
3. Optionally compare an object-level sink/geometry digest between C and Python on a real/subset
   DEF, since Issue #15 logs are aggregate-only.

Local verification of this Issue #15 follow-up: warning-free rebuild with unused-symbol warnings
as errors (`smoke import ok`), **1153 passed** full suite, benchmark parity OK / 0 fallbacks
(`routed_mixed_parse` 6.34x, `routed_mixed_parse_def_stream` 3.86x).

## Verification

- Rebuilt with
  `python deploy_def_c_ext.py --cc "<zig> cc -target x86_64-windows-gnu"` on Python 3.9.7
  (smoke import passed). On this dev host the default setuptools/distutils path reports a clean
  error because no MSVC compiler is installed; deployment hosts with a system compiler/MSVC use
  the normal `build_ext` path, and the Linux/CentOS `--cc gcc`/devtoolset commands in
  `PARSERS.md` remain valid.
- Full repository test suite: **1152 passed** with the built extension present; pure-Python paths
  are unchanged and default runs never import `_def_parser_c`.
- C parser test modules: **66 passed** (`tests/test_def_c_parser.py` 22 +
  `tests/test_def_c_parser_parity.py` 44); deploy/launch tests: 4 passed; parser-log tests: 8
  passed; review regression tests: 16 passed. Benchmark sanity after the fixes:
  `routed_mixed_parse` parity OK / 0 fallbacks (5.08x), `routed_mixed_parse_def_stream` parity OK /
  0 fallbacks (3.91x).
- Routing/metal regression subset after the ShapeStream fast path: **188 passed**
  (`test_routing`, `test_metal_sample`, `test_metal_metric`, `test_metal_db`,
  `test_metal_diagnostics`, `test_metal_parallel`).
- ShapeStream old-vs-new equivalence checked on `edge_cases`, `sub.def`, `gcd_nangate45.def`,
  `routed_mixed` and `giant_specialnet` with default/small batches, frames, `on_batch`,
  `min_segment=0`/custom: counters, sink arrays, batch payloads and pending state were exactly
  equal in every case.
- Local differential probe over 800 deterministic whitespace/comment/semicolon mutations across
  file, `lines=` (with/without newlines) and chunked modes reported 0 mismatches and 0 unexpected
  errors (202 safe fallbacks, all state-equal to Python).

## ShapeStream profiling and fast path

Profiling `parse_def(..., def_parser="c", stream=ShapeStream)` on `routed_mixed` showed the
ShapeStream Python layer dominating after C parse acceleration: method-call chains through
`add_net -> _add_regular/_add_special -> _add_wire -> _add_box -> _emit`, property calls
(`RouteLayer.is_horizontal`), layer/rule lookups and per-shape list/dict work. A conservative
fast path was added in `ShapeStream.add_net` rather than rewriting ShapeStream in C:

- caches usable-layer metadata (index, direction, horizontal flag, width, spacing, pitch,
  half-spacing) in `_fast_layers`; unknown/filtered/unusable layers still go through `_layer()`
  so diagnostic counters stay exact;
- inlines default-rule lookup (NDR overrides cached per layer/rule per net), jog filtering,
  bookkeeping and rectilinear box expansion/bucket appends;
- preserves batch flush thresholds, frame placement counts, `on_batch` delivery, sink ordering,
  and all counters; complex cases sync local state and call the existing methods.

Same-session A/B on the production `routed_mixed` fixture (old `add_net` from git HEAD vs new,
C parser feeding both): median `parse_def` + ShapeStream **2.361 s -> 1.194 s (~1.98x)** with
exact equality of counters and sink contents. Tracked small-fixture benchmark shows
`routed_mixed_parse_def_stream` at **3.31x** Python/C (0.1686 s -> 0.0510 s) and `metal_sample`
at **2.29x**. This materially reduces the remaining Python metal-stage cost, so a full C batch
ShapeStream rewrite is deferred; if profiling on the real design still shows ShapeStream
dominating after this path, the next step is a narrow packed-rectangle batch interface
(`bytes`/buffer, no NumPy headers in C) with per-net complex-case fallback as described in the
plan, not a duplicate full ShapeStream implementation.

## Memory and leak checks

- Repeated C parses of `sample_data/metal/sub.def` (4 iterations, `tracemalloc`): traced current
  memory after each parse + GC stayed at 0.00–0.01 MB, i.e. no per-parse retention; C `lines=`
  peak was 26.13 MB vs 28.74 MB for file input (and 25.34 MB Python `lines=`), consistent with
  removing the list copy/join pass.
- NDR regression tests run 20 good + 10 malformed parses and assert live `DefNdrRule`/
  `DefNdrLayer` counts and class refcounts are unchanged; the malformed path includes the
  value-too-long failure after a `DefNdrLayer` allocation that previously leaked.
- Selected production-fixture spot checks after hardening (same host; peak working set MB,
  Python/C): `components_200k_parse` 252/286 (unchanged), `routed_mixed_parse` 452/476
  (previously 452/505), `giant_specialnet_parse` 209/225 (previously 210/256),
  `routed_mixed_parse_def_stream` 69/75 (previously 69/78). Per-form object reuse removed
  roughly 25–30 MB of transient Python-object high-water marks on the routed/giant fixtures.

## Local benchmark (tracked, reproducible)

`python sample_data/bench_def_c_parser.py` generates deterministic temporary fixtures
(components 20k / 1,404,147 bytes; routed_mixed 2k nets / 323,768 bytes; giant_specialnet 20k
forms / 896,813 bytes), runs each backend in a fresh subprocess after warmup and reports
median/min–max timings, parity, throughput, fallbacks and peak working set. Final default run
(Python 3.9.7, Windows):

| Workload | Python median s | C median s | Speedup | Parity | Fallbacks | Peak WS py/c MB |
|---|---:|---:|---:|:---:|---:|---:|
| `components_parse` | 0.1165 | 0.0449 | **2.59x** | OK | 0 | 64/60 |
| `components_convert` | 0.1432 | 0.0637 | **2.25x** | OK | 0 | 54/54 |
| `routed_mixed_parse` | 0.1408 | 0.0240 | **5.88x** | OK | 0 | 52/48 |
| `routed_mixed_stream` | 0.1341 | 0.0214 | **6.27x** | OK | 0 | 33/34 |
| `routed_mixed_parse_def_stream` | 0.1686 | 0.0510 | **3.31x** | OK | 0 | 36/37 |
| `giant_specialnet_parse` | 0.2225 | 0.0256 | **8.69x** | OK | 0 | 47/44 |
| `metal_sample` | 0.8083 | 0.3528 | **2.29x** | OK | 0 | 77/80 |

All workload parity digests matched; C fallbacks = 0. The script supports `--reps N`,
`--workloads` filtering, `--json PATH`, and an opt-in `--include-jobs --jobs N` workload (on the
small sample metal input, process startup dominates so it demonstrates the integrated path and
parity rather than scaling).

## Production fixture spot checks (selected, post-hardening)

Measured with the retained production fixtures and `_def_c_bench_tmp/bench_prod.py` worker
protocol (fresh subprocess, warmup + GC-controlled repeats). The host was under a slower load
than the initial beta run (Python parser times roughly 1.8x higher), so compare speedup ratios
and memory rather than absolute seconds to the initial table:

| Workload | Python median s | C median s | Speedup | Fallbacks | Peak WS py/c MB |
|---|---:|---:|---:|---:|---:|
| `components_200k_parse` | 1.0750 | 0.3484 | **3.09x** | 0 | 252/286 |
| `routed_mixed_parse` | 5.9349 | 1.0237 | **5.80x** | 0 | 452/476 |
| `giant_specialnet_parse` | 5.2956 | 0.5730 | **9.24x** | 0 | 209/225 |
| `routed_mixed_parse_def_stream` | 7.5983 | 2.1861 | **3.48x** | 0 | 69/75 |

Initial beta full-set results (for historical comparison) were: components parse 2.31x,
convert 1.92x, sub parse 3.77x, gcd parse 5.77x, routed parse 5.30x, giant parse 7.79x, sub
stream 4.02x, gcd stream 6.33x, routed stream 5.75x, giant stream 7.93x, sub parse_def 2.88x,
gcd parse_def 5.14x, routed parse_def 2.80x, metal sample 2.11x, all with 0 fallbacks.

### `--jobs` interaction

The extension works in each process worker, but wall-clock speedup attenuates with `--jobs`
because the Python `Reader` statement scan, chunk assembly, process startup and ShapeStream
remain; the single giant statement cannot be split across workers at all. The production
interaction table from the initial run (parser-only counting sink, Windows spawn):

| Fixture | jobs | Python wall s | C wall s | wall speedup | Python max worker s | C max worker s |
|---|---:|---:|---:|---:|---:|---:|
| `routed_mixed` | 1 | 4.060 | 1.789 | 2.27x | 4.058 | 1.730 |
| `routed_mixed` | 2 | 3.067 | 1.339 | 2.29x | 2.498 | 0.913 |
| `routed_mixed` | 4 | 2.292 | 1.176 | 1.95x | 1.719 | 0.685 |
| `routed_mixed` | 8 | 2.246 | 1.327 | 1.69x | 1.556 | 0.681 |
| `giant_specialnet` | 1 | 3.394 | 0.927 | 3.66x | 3.390 | 0.895 |
| `giant_specialnet` | 2 | 3.708 | 1.231 | 3.01x | 3.241 | 0.812 |
| `giant_specialnet` | 4 | 3.756 | 1.301 | 2.89x | 3.178 | 0.819 |
| `giant_specialnet` | 8 | 3.884 | 1.519 | 2.56x | 3.216 | 0.905 |

`Reader` scan acceleration and giant-statement splitting are separate follow-ups and remain
deferred (out of scope for this pass).

## Real-case estimation (not a live real-design run)

Inputs from `dev_plan/issues/` logs: 284,908,802 lines, 373,423,631 points, 3,355,697 instances;
physical/def parse ~25–27 s; metal routing 5,940.63 s single-core, ~1,696.70–1,780.64 s at
`--jobs 8`; ~909.78 s largest giant-chunk read (54% of the 09-16 stage); ~211 s per-worker scan.

- **Single-core parser-only estimate:** local parser/streaming speedups of ~5.3–9.2x apply to
  the 5,940.63 s routing stage, giving roughly **~650–1,120 s** (~11–19 min), 4–9x saved
  wall-clock if the parser-only ratio held for the whole stage.
- **Single-core end-to-end (with ShapeStream):** local `parse_def` + ShapeStream ratios are now
  2.9–5.1x (initial) and 3.31–3.48x on the routed mixed workloads after the ShapeStream fast
  path; applying ~2.9–5.1x gives **~1,160–2,050 s** (~19–34 min). The lower end is more
  realistic for wire-heavy routed DEFs, and the ShapeStream fast path further reduces the
  Python geometry share on rectilinear routing.
- **Physical/def component mode:** local component parse/convert speedups 1.9–3.1x applied to
  the ~25–27 s DEF read give **~9–14 s** for the DEF-parsing portion (downstream tree/heat-map
  construction unchanged).
- **`--jobs 8` estimate:** the routing stage is already ~1,697–1,781 s; the ~910 s power-net
  chunk is atomic and each worker spends ~211 s scanning statements. The C parser can reduce the
  parse portion in every worker, but fixed critical-path terms and ShapeStream cap the effect.
  A reasonable estimate remains **~1.5–2.5x further wall reduction on the 8-worker stage**,
  roughly **~680–1,130 s** (~11–19 min). This is an estimate; the exact result needs a run on the
  real 2.1 GB DEF with `--jobs 8` and full ShapeStream. Byte-range work units or giant-statement
  splitting remain complementary opportunities.
- **Memory note:** streaming avoids whole-file buffering; after per-form allocation reuse,
  routed/giant spot-check peak working sets are ~25–30 MB lower than initial beta runs, but the
  real 2.1 GB gzipped DEF behavior and peak RSS must still be checked in the deployment
  environment.

## Known limits / next steps

- No internal C threads or GIL release; `--jobs` process pool remains the multi-core path.
  `Reader`'s Python statement scan (~211 s/worker on the real design) is not accelerated here.
- Giant power-net statements are atomic for `--jobs`; splitting them is a separate parser/reader
  design change.
- Fallback after warnings/heartbeats may repeat warning/progress log lines; the baseline's
  duplicate `Load DEF file` line is suppressed. Fallback after sink/component callbacks uses
  prefix-skipping replay (no duplicate callbacks); a C/Python prefix mismatch raises an error.
- Full C batch ShapeStream rewrite is intentionally not done in this pass: the Python fast path
  preserved exact semantics and gave ~2x on the stream stage. If real-design profiling shows the
  remaining Python ShapeStream cost still matters, add a narrow packed-rectangle batch interface
  (buffer/`bytes` batches, per-net complex-case fallback) rather than duplicating all rules in C.
- The beta C parser is ASCII-fast-path with conservative fallback; non-ASCII/unsupported syntax
  falls back safely only before data side effects.
- The extension must be rebuilt per platform/Python ABI with `deploy_def_c_ext.py`; validate on
  the real deployment host and real DEF before promoting beyond beta.
