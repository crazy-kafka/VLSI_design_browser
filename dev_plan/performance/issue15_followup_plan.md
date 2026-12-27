# Issue #15 Follow-Up Plan — Warning-Free C Build and Real-Design Routing Diagnostics

## Context

GitHub Issue #15 (`https://github.com/crazy-kafka/VLSI_design_browser/issues/15`, open, no
comments) is a real-design validation log for the beta C DEF parser (protocol 2) on
`lx956c_ioe` (2,083.9 MB gzip DEF). It reports:

- **Deployment:** `deploy_def_c_ext.py` built the `.so` and passed `smoke import ok`; only four
  `-Wunused-*` warnings.
- **`def` mode:** C 9.931 s vs Python 23.0587 s (2.32x); identical instances (3,336,890),
  boundary points (8), hierarchy (28,029 nodes), boxes (3,336,888), pin points (11,838,473).
- **`metal` mode:** routing stage 764.74 s vs 1,631.39 s (2.13x); total stages 809.90 s vs
  1,693.43 s (2.09x); `effective=c`, `fallbacks=0` (`c_parses=9` per worker, `c_parses=1` in
  parent component pass); all emitted/filtered/via/jog/virtual/input-text counters and all 11
  per-layer rows match exactly.
- **Gap in evidence:** aggregate counters match, but this is not object-level parity proof, and
  the stage RSS in the log is parent RSS, not worker peak RSS.

Analysis against HEAD `352ef32`:

1. **The four compiler warnings are real and still present** in
   `vlsi_viewer/parsers/DEF/_def_parser_c.c`: unused static `starts_with` (~line 90), unused
   `first_pos` (~1451), assigned-but-unread `new_net` (~1482/1488), assigned-but-unread `cur`
   (~1630/1673). `form_pos` / `(void)form_pos` in the same hot loop is also dead leftover.
   Removing them is behavior-neutral (`nb.reused = 1` remains the real reused-net marker; nothing
   reads `new_net`).
2. **No functional defect, fallback, or deployment bug is indicated by Issue #15.** Existing
   fixture differential tests already cover C/Python parity; a deployment-host object-level check
   is optional extra verification, not a bug fix.
3. **The lower `metal` speedup is expected from scope, not a C-parser regression:** the C parser
   replaces only DEF grammar. `metal` still pays Python `Reader` scanning/statement accumulation
   (one statement is 57,548,205 lines / 4,895,829,387 chars), per-wire Python object creation and
   `ShapeStream` geometry work across 326,576,549 shapes. Existing deferred P2 items (giant power
   net incremental streaming/splitting, `Reader` acceleration, C packed `ShapeStream` batches)
   should be judged only after profiling, not guessed at.
4. **Missing diagnostic data already exists partially:** `parse_parallel` collects per-worker
   `seconds` and `rss_mb` in `note`, but `metal.py` discards them; there is no reader-vs-parse
   split and no worker peak RSS (VmHWM), so the 764.74 s routing stage cannot be attributed from
   the Issue #15 snapshot.

Recommended approach: a small, behavior-neutral warning cleanup plus lightweight diagnostic
logging that makes the next real-design run answer where routing time and worker memory go. Do
not change parser semantics, fallback logic, or attempt the large deferred perf rewrites now.

### Task 1 — Warning-free C build

Files: `vlsi_viewer/parsers/DEF/_def_parser_c.c`.

- Delete the unused static helper `starts_with`.
- In `parse_net_statement`, delete dead locals `first_pos`, `new_net` (and its assignments; keep
  `nb.reused = 1` and existing-net handling intact), `cur`, and stale `form_pos` /
  `(void)form_pos`. No control-flow or behavior changes.
- Save this approved plan as `dev_plan/performance/issue15_followup_plan.md` per project
  convention (do not touch the unrelated pre-existing change in `dev_plan/README.md`).

Verification:
- Build locally with the existing zig toolchain and warning-as-error flags:
  `python deploy_def_c_ext.py --cc "_def_c_bench_tmp/toolchain/ziglang_pkg/ziglang/zig.exe cc -target x86_64-windows-gnu -Wall -Werror=unused-variable -Werror=unused-but-set-variable -Werror=unused-function"`
  — succeeds with no diagnostics from `_def_parser_c.c`, prints `smoke import ok`.
- Run C parser/parity/deploy tests.

### Task 2 — Per-worker timing and peak-RSS diagnostics for `--jobs` routing

Files: `vlsi_viewer/parallel.py`, `vlsi_viewer/metal.py`, `tests/test_metal_parallel.py`.

- In `parallel._worker`, measure and return three diagnostic values alongside the existing
  `seconds`/`rss_mb`:
  - `reader_seconds`: time consuming `_chunks` (`Reader` scan + statement accumulation),
  - `parse_seconds`: time inside `parse_chunk` (`parse_def` including C/Python parsing and
    `ShapeStream.add_net`, plus `stream.flush`),
  - `peak_rss_mb`: peak RSS from a single `resident_mb()` call (fall back to `rss_mb` if peak is
    unavailable).
  Keep cancel/stopped/chunk behavior and the worker result shape compatible; use `perf_counter`
  only around the existing chunk loop. Handle `Cancelled` from chunk iteration without losing the
  already accumulated reader time.
- In `parse_parallel.drain`, append these per-worker values to `note` lists
  (`worker_reader_seconds`, `worker_parse_seconds`, `worker_peak_rss_mb`) in task/worker index
  order, alongside existing `worker_seconds`/`worker_rss_mb`.
- In `metal.parse_block`'s `jobs > 1` branch, after `parse_parallel` returns, log one INFO line
  for the block with: slowest worker index and total seconds, its reader seconds, its
  parse+stream seconds, and max worker peak RSS (or `n/a`). Do not change the `metal-summary:`
  JSON schema or any counters.
- Tests: extend the existing `_worker` test to assert the new return fields are present and
  non-negative (and reader+parse does not exceed total beyond tolerance); add a pooled
  `build_metal` caplog test asserting the new `parallel routing workers` line appears with
  `read` and `parse+stream` fields. Existing parallel equivalence/cancel tests stay green.

### Task 3 — Record Issue #15 findings and follow-up check

File: `dev_plan/performance/def_c_extension_implementation_report.md`.

- Add a concise Issue #15 section with the real-design def/metal comparison table, conclusions
  above (deployment ok; warnings fixed; aggregate parity only; expected attenuation; giant
  statement/Reader/ShapeStream costs), and the new diagnostic logging.
- Document the deployment-host follow-up procedure (cannot run the 2 GB design locally):
  1. rebuild warning-free and rerun `metal --def-parser c --jobs 8` on `lx956c_ioe`;
  2. inspect the new worker line: if slowest worker's `read` dominates -> prioritize `Reader` /
     giant-statement handling; if `parse+stream` dominates -> prioritize incremental giant-net
     streaming / packed C `ShapeStream`; if worker times are heavily skewed -> giant-statement
     splitting/load balance; inspect peak RSS for memory risk;
  3. optional object-level parity on a real/subset DEF (sink geometry/counter digest C vs
     Python), since Issue #15 is aggregate-only.
- List deferred large items so they are not conflated with this fix pass.

## Verification

- Warning-free rebuild (command above) + existing smoke launch.
- Focused: `python -m pytest -q tests/test_def_c_parser.py tests/test_def_c_parser_parity.py tests/test_deploy_def_c_ext.py tests/test_metal_parallel.py tests/test_metal_diagnostics.py tests/test_review_fixes.py`.
- Full suite: `python -m pytest -q` (current baseline: 1152 passed; expect all pass plus new
  diagnostic tests).
- Benchmark sanity: `python sample_data/bench_def_c_parser.py --workloads routed_mixed_parse,routed_mixed_parse_def_stream`
  — parity OK, 0 fallbacks, timings within noise.
- Review diff is limited to the C warning cleanup, diagnostic fields/log line/tests, and the
  plan/report docs; no commit unless requested.

## Non-goals / deferred (measure first)

- No giant power-net streaming/splitting, no `Reader` acceleration, no C `bytes` ingest or native
  packed `ShapeStream` batch rewrite, no parser semantic/fallback changes, no default-backend
  behavior changes, and no change to the fixed `metal-summary` section contract.
