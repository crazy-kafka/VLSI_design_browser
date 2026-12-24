# DEF Parser CPython C Extension — Implementation Report

## Summary

Implemented the full CPython C-extension DEF parser as an **opt-in beta feature**, keeping the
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
- Unsupported syntax falls back to pure Python only before side effects; after callbacks have
  emitted, the beta path raises a clear error instead of double-emitting. Requesting `c` without
  a built extension fails with a build hint.

## Verification

- `python deploy_def_c_ext.py --cc "<zig> cc -target x86_64-windows-gnu"` built and smoke-imported
  `_def_parser_c` on Python 3.9.7. On this dev machine the default setuptools/distutils path
  reports a clean error because no MSVC compiler is installed; on deployment machines with a
  system compiler/MSVC it uses the normal `build_ext` path.
- Full repository test suite: **1064 passed** with the built extension present (pure-Python paths
  untouched); new `tests/test_def_c_parser.py`: **11 passed** (parity, `.gz`, `lines`, tiny chunk
  boundaries, callbacks/filters, convert/routing/metal sequential + `--jobs`, fallback safety,
  missing-extension hint).
- Default pure-Python runs never import `_def_parser_c` (verified by module inspection).
- C outputs/stats/sinks matched Python exactly on all local benchmark cases; zero C fallbacks.

## Local benchmark (production backend)

Measured with `_def_c_bench_tmp/bench_prod.py` (fresh subprocess per implementation/workload,
warmup then 3–5 GC-controlled repeats; full details in `_def_c_bench_tmp/results_prod.md`).
Speedup is Python median / C median.

| Workload | Python median s | C median s | Speedup | C fallbacks |
|---|---:|---:|---:|---:|
| `components_200k_parse` | 0.5000 | 0.2169 | **2.31x** | 0 |
| `components_200k_convert` | 0.5599 | 0.2920 | **1.92x** | 0 |
| `sub_parse_all` | 0.2491 | 0.0661 | **3.77x** | 0 |
| `gcd_parse_all` | 0.0435 | 0.0075 | **5.77x** | 0 |
| `routed_mixed_parse` | 3.0949 | 0.5841 | **5.30x** | 0 |
| `giant_specialnet_parse` | 2.9090 | 0.3736 | **7.79x** | 0 |
| `sub_stream` | 0.2179 | 0.0542 | **4.02x** | 0 |
| `gcd_stream` | 0.0411 | 0.0065 | **6.33x** | 0 |
| `routed_mixed_stream` | 3.0008 | 0.5219 | **5.75x** | 0 |
| `giant_specialnet_stream` | 2.9171 | 0.3680 | **7.93x** | 0 |
| `sub_parse_def_stream` (ShapeStream) | 0.3501 | 0.1216 | **2.88x** | 0 |
| `gcd_parse_def_stream` (ShapeStream) | 0.0424 | 0.0083 | **5.14x** | 0 |
| `routed_mixed_parse_def_stream` (ShapeStream) | 4.7480 | 1.6946 | **2.80x** | 0 |
| `metal_sample` (`build_metal` on sample) | 0.4659 | 0.2210 | **2.11x** | 0 |

Peak working set (process peak, MB, Python/C) in the same runs: components 252/286,
convert 209/213, sub parse 88/96, routed mixed parse 452/505, giant parse 210/256,
sub parse_def 38/42, routed parse_def 69/78. Streaming avoids a whole-file buffer in the C
layer, but C objects/statements still have a modest overhead over Python's memory footprint.

### `--jobs` interaction (production backend)

`_def_c_bench_tmp/jobs_interaction_prod.py` uses the repository `Reader` stride partition and a
`ProcessPoolExecutor` (parser-only, replacing `ShapeStream` with a counting sink; Windows spawn
on this host):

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

The C extension works in each process worker, but wall-clock speedup attenuates with `--jobs`
because Reader/file scanning, chunk assembly, process startup and `ShapeStream` remain; the
single giant statement cannot be split across workers at all.

## Real-case estimation (not a live real-design run)

Inputs from `dev_plan/issues/` logs: 284,908,802 lines, 373,423,631 points, 3,355,697 instances;
physical/def parse ~25–27 s; metal routing 5,940.63 s single-core, ~1,696.70–1,780.64 s at
`--jobs 8`; ~909.78 s largest giant-chunk read (54% of the 09-16 stage); ~211 s per-worker scan.

- **Single-core parser-only estimate:** local parser/streaming speedups of 5.30–7.93x applied to
  the 5,940.63 s routing stage give **~750–1,120 s** (~12.5–18.7 min), roughly 4–4.8x saved
  wall-clock. This assumes the parser-only ratio applies to the whole stage.
- **Single-core end-to-end (with ShapeStream):** local `parse_def` + `ShapeStream` speedups are
  2.80–5.14x; applying that range gives **~1,160–2,120 s** (~19–35 min). The lower end is more
  realistic for wire-heavy routed DEFs because `ShapeStream`/NumPy/Shapely work is not
  accelerated by the C parser.
- **Physical/def component mode:** local component parse/convert speedups 1.92–2.31x applied to
  the ~25–27 s DEF read give **~11–14 s** for the DEF-parsing portion (downstream tree/heat-map
  construction unchanged).
- **`--jobs 8` estimate:** the routing stage is already ~1,697–1,781 s; the ~910 s power-net
  chunk is atomic and each worker spends ~211 s scanning statements. The C parser can reduce the
  parse portion in every worker, but fixed critical-path terms and `ShapeStream` cap the effect.
  A reasonable estimate is **~1.5–2.5x further wall reduction on the 8-worker stage**, i.e.
  roughly **~680–1,130 s** (~11–19 min), rather than the 5–8x single-core parser ratio. This is
  an estimate; the exact result needs a run on the real 2.1 GB DEF with `--jobs 8` and full
  `ShapeStream`. Enabling byte-range work units or splitting the giant statement remains a
  separate, complementary opportunity.
- **Memory note:** the streaming facade avoids whole-file buffering, but the C parser still
  holds statements/objects of the same order as Python; real 2.1 GB gzipped DEF behavior and
  peak RSS must be checked in the deployment environment.

## Known limits / next steps

- No internal C threads or GIL release; `--jobs` process pool remains the multi-core path.
  `Reader`'s Python statement scan (~211 s/worker on the real design) is not accelerated here.
- Giant power-net statements are atomic for `--jobs`; splitting them is a separate parser/reader
  design change.
- The beta C parser is ASCII-fast-path with conservative fallback; non-ASCII/unsupported syntax
  falls back only before side effects, otherwise raises a descriptive beta error.
- The extension must be rebuilt per platform/Python ABI with `deploy_def_c_ext.py`; validate on
  the real deployment host and real DEF before promoting beyond beta.
