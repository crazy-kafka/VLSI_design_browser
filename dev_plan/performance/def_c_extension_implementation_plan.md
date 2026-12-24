# DEF Parser CPython C Extension — Implementation Plan

## Context

The benchmark study in `_def_c_bench_tmp/` and the real-design logs in `dev_plan/issues/` showed:

- The metal-mode pain is **NETS/SPECIALNETS wiring parsing**: physical/def mode finishes in ~25–27 s on 3.36 M components, while metal-mode routing took 5,940.63 s single-core and ~1,697–1,781 s with `--jobs 8` on 284.9 M lines / 373.4 M points.
- A full C parser prototype matches Python outputs on a 31-case parity matrix and reaches **5.3–7.9x** on routing/streaming parser workloads and **2–2.3x** on component workloads; partial hot-path C only reaches **1.4–1.75x**.
- `--jobs` uses a process pool (`vlsi_viewer/parallel.py`), so the C extension can run inside each worker process without GIL issues; its wall-clock gain is smaller than single-core parser speedup because of the ~910 s giant power-net statement chunk, ~211 s/worker statement scan, `ShapeStream`/Shapely work and merge/startup overhead. Internal C threads are not part of this implementation; process-level `--jobs` remains the multi-core mechanism.
- The prototype C parser currently buffers the whole input text; production integration must consume bounded chunks so `.gz`/large DEFs do not multiply memory per process.

User requirements: implement the CPython C extension; keep the pure-Python API and behavior as the default; gate the C extension as a beta feature behind an argument; make the C code and deployment compiler path portable for Python 3.9 environments; and redo the benchmark with concrete local results and real-case estimates.

## Design Decisions

- **Full C parser, not partial hot paths**: port the prototype full parser (`_def_c_bench_tmp/src/def_full.c` / `def_full.py`) into package code, keeping the conservative Python fallback behavior.
- **Pure Python remains default and unchanged**:
  - `vlsi_viewer.parsers.DEF.defParser.DefParser` stays pure Python with the same constructor and behavior.
  - New keyword argument `def_parser="python"` on `instance_info_from_def`, `parse_def`, `build_metal`, `parse_parallel`, `parse_chunk`; only `"python"` (default) or `"c"` accepted.
  - New CLI argument `--def-parser {python,c}` (default `python`) on the `def` and `metal` subcommands; `quickstart.py` extra flags pass through automatically.
  - If `"c"` is requested but the extension is not built/importable, fail with a clear error telling the user to run the deployment script; never silently fall back when explicitly selected.
- **Streaming C input**: refactor the prototype’s full-text C parser to consume bounded input chunks from the Python facade (`parse_chunks(iterator/callable, ...)` or incremental buffer): plain files use `open(..., "r")` chunk reads matching baseline encoding/newlines; `.gz` uses `gzip.open(..., "rb")` + incremental UTF-8 decoder (matching existing `.gz` binary decode behavior); `lines=` feeds chunks of the supplied line sequence. The C parser stops reading once `last_type` is reached (so physical mode never reads past `END COMPONENTS`), preserves `lines`/statistics/sink streaming/heartbeat/cancel behavior, and never holds the whole DEF file in memory. Existing giant-statement size limits remain the same class as Python; line/chunk boundaries must not alter statement text or stats.
- **Fallback safety**: `CDefParser` reruns the pure-Python parser on `UnsupportedDef` only when no sink/component callback has been invoked yet (safe for parse-only calls, header/regex-swap detections); once side effects have been emitted, an unsupported construct raises a clear beta error instead of double-emitting callbacks. C grammar covers all committed fixtures/tests; fallback count is reported in benchmark output.
- **Portable C and single deployment script**:
  - C source uses only standard C99 + CPython 3.9 public API (no platform headers, no external libs, compatibility macro for `Py_NewRef` on <3.10).
  - Root-level `deploy_def_c_ext.py` (pure Python 3.9 stdlib, cross-platform): checks `Python.h`, `sysconfig` include/lib and `EXT_SUFFIX`; builds `vlsi_viewer/parsers/DEF/_def_parser_c.c` into `vlsi_viewer/parsers/DEF/_def_parser_c<EXT_SUFFIX>` using setuptools/distutils `build_ext` by default (MSVC on Windows, gcc/clang on POSIX), with `--cc`/`DEF_C_CC` direct-compiler fallback for portable toolchains (e.g. zig/gcc) and actionable errors for missing headers/compiler; smoke-imports the built module in a fresh subprocess; idempotent; no network/no third-party packages.
  - Add build artifacts to `.gitignore`; do not commit `.so/.pyd`.
- **Multi-core**: no internal threading/GIL release in this phase; `--def-parser c` must work inside `--jobs` worker processes by passing the backend string through the task tuple into `parse_chunk`/`parse_def`. Keep the existing process partition/statement-atomicity behavior unchanged.

## Files

**New**
- `vlsi_viewer/parsers/DEF/_def_parser_c.c` — cleaned portable C parser (streaming input layer around the prototype grammar/emitters).
- `vlsi_viewer/parsers/DEF/cparser.py` — `CDefParser` API-compatible facade, lazy extension loading (`ensure_available()`, `parser_class(def_parser)`), chunk source construction for path/`.gz`/`lines`, safe fallback/stats.
- `deploy_def_c_ext.py` — single cross-platform build/deploy script.
- `tests/test_def_c_parser.py` — C-mode parity/API/error/fallback tests (skippable if extension not built).
- `dev_plan/performance/def_c_extension_implementation_report.md` — final benchmark report and real-case estimates.

**Modified**
- `vlsi_viewer/parsers/convert.py`: `instance_info_from_def(..., def_parser="python")`.
- `vlsi_viewer/parsers/routing.py`: `parse_def(..., def_parser="python")`.
- `vlsi_viewer/metal.py`: `build_metal(..., def_parser="python")`; propagate to pass-1 `instance_info_from_def`, sequential `parse_def`, and `parse_parallel`; validate backend up front and log when beta C parser is active.
- `vlsi_viewer/parallel.py`: `parse_parallel(..., def_parser="python")`, `parse_chunk(..., def_parser="python")`, pass backend through the worker task tuple to `parse_def`; defaults unchanged.
- `vlsi_viewer/cli.py`: add `--def-parser {python,c}` to `def` and `metal` subparsers; pass `args.def_parser` in `resolve_inputs` and `_run_metal`.
- `README.md` / `PARSERS.md`: document build script, beta flag, process-worker behavior/limitations.
- `.gitignore`, existing CLI/metal tests updated for the new flag/default.
- `_def_c_bench_tmp/` benchmark harness updated to call production `CDefParser`/`def_parser="c"` for the redo (kept untracked).

## Tasks

1. **Port and stream C parser**
   - Copy the prototype parser grammar/emitters into `_def_parser_c.c`; remove prototype-only artifacts/leaks and define a clean extension entry point (e.g. `parse_chunks(chunks_iterable, options..., callbacks...)` or a small state object).
   - Implement incremental line reading over a reusable buffer + Python chunk iterator; audit every handler that holds a `Line` across `read_line` (copy if needed), handle partial lines at chunk boundaries, preserve exact `line_count`, `statement_lines_max/chars_max`, early stop at `last_type`, warning/puts ordering, sink streaming and cancel/heartbeat semantics.
   - Ensure non-ASCII/unsupported constructs raise `UnsupportedDef` without corrupting state; maintain safe fallback signaling.
   - Verify by compiling with Python 3.9 headers and running parity against baseline on `edge_cases.def`, `core.def`, `sub.def`, `gcd_nangate45.def`, `routed_mixed.def`, `giant_specialnet.def`.

2. **Implement Python facade and selection API**
   - Add `CDefParser` with the same public constructor signature/methods/attributes as `DefParser`, lazy `_def_parser_c` import, input chunk generator matching baseline file/`.gz`/`lines` decoding, `backend_used`/fallback counters, and the safe-fallback rule.
   - Add `parser_class(def_parser)` validation raising `ValueError` for unknown values and `RuntimeError` with build instructions when `"c"` is unavailable.
   - Add optional `def_parser="python"` parameters to `instance_info_from_def`, `parse_def`, `build_metal`, `parse_parallel`, `parse_chunk`; defaults must remain byte-for-byte behavior-compatible with existing Python paths.
   - Verify with a focused parity script comparing returned objects, stats, sink callback sequences, warnings/errors and `.gz`/`lines`/option-matrix cases.

3. **Wire CLI and parallel workers**
   - Add `--def-parser` to `def`/`metal` CLI and propagate through `resolve_inputs`, `_run_metal`, `build_metal`, pass-1 conversion, sequential `parse_def`, `parse_parallel` task tuple and `parse_chunk`.
   - Ensure `--def-parser c --jobs N` works in spawned worker processes; parent validates availability before launching workers; extension/package import works in worker environment.
   - Preserve default output/log behavior for `python`; add a single beta info line only when C is selected.

4. **Add portable deployment script**
   - Implement `deploy_def_c_ext.py` with stdout/stderr diagnostics, `--cc`/`DEF_C_CC` support, temp build directory + atomic copy to package, post-build import smoke test, and clear prerequisite messages (`Python.h`/compiler).
   - Test on this machine with the portable compiler (`--cc` using the existing `_def_c_bench_tmp/toolchain` zig, or system compiler if available) and verify the script path itself works; document Python 3.9 + C compiler prerequisites for deployment.

5. **Tests and documentation**
   - Add C-mode parity tests (skip cleanly when extension not built) covering parsers, convert, routing, metal sequential and `--jobs` equivalence, CLI flag default/propagation/error, fallback safety, `.gz`/`lines`/sink/IGNORE filters.
   - Run the existing targeted DEF/metal/CLI suites with default pure-Python paths; run C-enabled variants where extension is built.
   - Update README/PARSERS with beta usage (`--def-parser c`), build command, and known limits (no internal threads; C parser still benefits from `--jobs`; giant statement/Reader scan remain separate bottlenecks).

6. **Redo benchmark and write report**
   - Update the `_def_c_bench_tmp` harness to use the production `CDefParser`/`def_parser="c"` and benchmark local cases: 200k component parse/convert, `sub.def`/`gcd` full/stream, synthetic `routed_mixed`/`giant_specialnet` full/stream, and `--jobs`-style 1/2/4/8 process scaling (parser-only and `parse_def`/metal where practical), recording median/min/max, throughput, peak working set, fallback counts and exact parity.
   - Produce concrete local results and real-case estimates using the recorded real-design counts/timings (3.36 M instances, 284.9 M lines, 373.4 M points, 25–27 s physical parse, 5,940.63 s single-core metal, 1,697–1,781 s at `--jobs 8`, ~910 s giant chunk, ~211 s/worker scan): report parser-only vs end-to-end projections honestly, including ShapeStream and `--jobs` critical-path caveats and the memory risk of buffering.
   - Write `dev_plan/performance/def_c_extension_implementation_report.md` and summarize in the final response.

## Verification

- `python deploy_def_c_ext.py --help` and `python deploy_def_c_ext.py [--cc ...]` build + smoke-import `_def_parser_c`; fail clearly without compiler/headers.
- `python -m pytest tests/test_def_c_parser.py -q` (with C built) and `python -m pytest -q` (full suite, default pure Python paths) pass.
- Targeted parity: C vs Python outputs/stats/sinks/errors on all committed DEFs, `.gz`, `lines=`, option matrix, and `--jobs` workers; zero mismatches, fallback stats reported.
- CLI checks: default `--def-parser` is `python`; `--def-parser c` reaches `resolve_inputs`/`build_metal`; missing extension produces a clear CLI error; `--def-parser c --jobs N` propagates into `parse_chunk`/`parse_def`.
- Benchmark redo completes; report contains local measured tables (Python vs C, single/multi-process), consistency/API status, and real-case estimate with assumptions.
- Default pure-Python behavior remains unchanged: no C extension import occurs unless `def_parser="c"`/`--def-parser c` is explicitly selected.
