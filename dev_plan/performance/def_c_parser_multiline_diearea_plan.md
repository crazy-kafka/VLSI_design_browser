# C DEF Parser Launch & Multiline DIEAREA Fix Plan

## Context

Issue #14 (https://github.com/crazy-kafka/VLSI_design_browser/issues/14) reports that the beta C DEF
parser falls back to pure Python on a multiline `DIEAREA` statement from a real 3.3M-instance design.
The fallback produces correct output, but loses the C fast path. `parse_diearea_line()` in
`vlsi_viewer/parsers/DEF/_def_parser_c.c` explicitly rejects any line without `;`:

```c
if (!contains(line.p, line.n, ";")) return unsup(c, "multiline DIEAREA");
```

The Python baseline (`DefParser.__extractDieSize`) concatenates raw physical lines until the first
line containing `;` and extracts `( int int )` points with `CompiledRe.re_pt`; an 8+ vertex polygon
therefore works in Python but not in C.

Following the request to also check other potential issues that could cause the C parser to fail to
launch/run on real designs, independent review found two additional concrete risks:

1. **Stale extension / protocol mismatch can crash launch.** `parse_chunks` gained an optional 16th
   `lines_mode` argument in the hardening pass, but `protocol_version` stayed `"1"` and
   `cparser._extension()` never validates it. A previously deployed `.so`/`.pyd` will be loaded and
   called with 16 arguments, raising raw `TypeError` instead of a rebuild hint. The deploy script's
   smoke test only imports the module and checks version `"1"`, so it does not validate the current
   parser API or a real `CDefParser` launch.
2. **Late fallback after data callbacks becomes a hard failure.** `CDefParser` refuses fallback once
   any `component_sink`/`sink` callback has emitted, raising `RuntimeError`. On a multi-million
   instance/net DEF, any later `UnsupportedDef` (for example non-ASCII in a later 1 MiB chunk, a
   malformed component, or a future grammar gap) aborts the run instead of safely falling back.
   This is the same family of "C parser failed on a real design" risk as Issue #14.
3. **Minor launch UX:** `sample_data/metal/quickstart.py --check --cparser` lets a missing/stale
   extension traceback escape instead of printing the build hint like the CLI does; rebuilding while
   the `.pyd` is loaded on Windows produces a generic compiler hint rather than a clear close-the-
   viewer/rebuild message.
4. **Parser-type visibility is inconsistent:** `metal.build_metal` logs only the `c` selection,
   `convert`/`parse_def`/parallel workers do not consistently report the selected or effective
   backend, and fallback information is scattered. Add a shared logging utility so notable parser
   type/effective backend/fallback/protocol details appear consistently across flows and workers.

Also confirmed while testing DIEAREA: current single-line C parsing diverges from Python for a point
after `;` on the final line (`DIEAREA ( 0 0 ) ( 100 100 ) ; ( 200 200 )`): Python includes the
trailing point, C stops at `;` and still reports `backend_used == "c"`. The DIEAREA rewrite below
should fix this parity gap too.

## Recommended Approach

### Task 1 — Parse multiline DIEAREA in C with baseline-exact semantics

Files: `vlsi_viewer/parsers/DEF/_def_parser_c.c`, `tests/test_def_c_parser.py`,
`tests/test_def_c_parser_parity.py`.

- Keep the pure-Python `DefParser` unchanged.
- Rework `parse_diearea_line()`:
  - Validate the initial line mirrors baseline entry requirements (`DIEAREA` + whitespace + `(`;
    `END DESIGN` on the initial line falls back). If the initial line is just `DIEAREA` or lacks
    `(`, return `unsup(...)` so baseline preserves its `IndexError` behavior.
  - Append the initial line's raw bytes (including newline) to a local `Buf`.
  - If it has no `;`, read continuation lines with `read_line()` until the first line containing `;`,
    appending raw bytes including newline and any trailing text on the terminator line. This
    preserves baseline line counts, `CURRENT_LINE_CNT`, heartbeat, cancel and `Cancelled` timing.
  - On EOF, `contains_end_design`, or a safety cap (e.g. 1 MiB) before `;`, free the buffer and
    return `unsup(...)`; malformed/unclosed cases continue through safe fallback.
  - Do **not** call `read_statement()`: it joins with spaces, strips `;`/terminator tail, prefetches
    an extra line, and updates statement stats, all differing from `__extractDieSize`.
  - Parse points from the accumulated buffer with a `re_pt`-equivalent left-to-right scanner:
    `(` + one-or-more whitespace + optional `-` digits + one-or-more whitespace + optional `-`
    digits + one-or-more whitespace + `)`. Ignore intervening text and include points after `;` on
    the final line, matching baseline `findall`. Use existing `parse_int_slice`; overflow returns
    `unsup(...)`.
  - Reuse existing result construction: `<2` points -> `unsup(...)` (fallback preserves baseline
    `IndexError`); exactly 2 -> rectangle `shape` expansion; 3+ -> `shape = die_area`; min/max
    width/height. Free `Buf` and decref `pts`/`shape` on every path; do not update statement stats
    (`n_forms`/`n_points`/`statement_*`).
- Tests:
  - Issue-like 8-point multiline polygon in `test_def_c_parser.py`: assert
    `backend_used == "c"`, `fallbacks == 0`, exact `die_area`/`shape`/width/height parity.
  - In `test_def_c_parser_parity.py`: differential tests for 8/10-point multiline DIEAREA over
    file, `.gz`, `lines=` list/tuple/generator/no-newline lists, tiny chunk sizes and random chunk
    splits; exact state/stats parity and `backend_used == "c"`.
  - Edge tests: 2-point multiline rectangle; blank lines/whitespace and tokens split across lines;
    trailing point/text after `;` parity; garbage between points; `DIEAREA` with no `(`, one point,
    unclosed EOF/`END DESIGN` before `;` fallback/exception parity; heartbeat/cancel line-tracking
    parity; repeated-parse cleanup check.

### Task 2 — Extension launch/ABI hardening and deploy smoke test

Files: `vlsi_viewer/parsers/DEF/_def_parser_c.c`, `vlsi_viewer/parsers/DEF/cparser.py`,
`deploy_def_c_ext.py`, `sample_data/metal/quickstart.py`, `tests/test_def_c_parser.py`,
`tests/test_def_c_parser_cli.py` or `tests/test_cli.py`, README/PARSERS.

- Introduce protocol version `"2"` in C module (`PyModule_AddStringConstant`) and
  `cparser._PROTOCOL_VERSION = "2"`.
- In `cparser._extension()`:
  - validate `getattr(ext, "protocol_version", None) == _PROTOCOL_VERSION` both on fresh import and
    cached `_EXT`; on mismatch/missing version raise a clear `RuntimeError` saying the extension is
    outdated/incompatible and to rebuild with `python deploy_def_c_ext.py` (never let raw `TypeError`
    escape for stale builds);
  - keep `is_available()` returning `False` for broken/mismatched extension and preserve the
    missing-extension build hint.
- Update `deploy_def_c_ext.py`:
  - define `PROTOCOL_VERSION = "2"` and use it in the smoke assertion;
  - extend `SMOKE_CODE` to actually launch `CDefParser` on a tiny in-memory DEF via concrete
    `lines=` (exercising the 16-argument `parse_chunks` path and `lines_mode`), assert
    `backend_used == "c"` and design name, in a fresh interpreter;
  - improve `_replace_target` failure handling for `PermissionError`/replace failure with a clear
    "close running viewer / rebuild" message instead of the generic compiler hint.
- Quickstart UX: make `sample_data/metal/quickstart.py --check --cparser` catch missing/incompatible
  extension `RuntimeError`, print `error: ...` to stderr and return non-zero (CLI path already
  catches; root quickstart delegates to it).
- Tests:
  - fake extension with missing/wrong `protocol_version` -> `is_available() == False`,
    `parser_class("c")` raises `RuntimeError` containing `deploy_def_c_ext.py`;
  - deploy script protocol constant matches `cparser._PROTOCOL_VERSION` and current loaded extension;
  - quickstart `--check --cparser` gracefully reports a build error when `build_metal` raises the
    extension `RuntimeError`;
  - rebuild smoke still passes with Python 3.9 (current host) and document Python 3.12 verification
    remains a deployment check.

### Task 3 — Safe fallback after data callbacks via prefix-skipping replay

Files: `vlsi_viewer/parsers/DEF/cparser.py`, `tests/test_def_c_parser.py`,
`tests/test_def_c_parser_parity.py`, README.md, PARSERS.md.

- Replace the current "raise RuntimeError after any sink/component callback" policy with a safe
  deterministic prefix-skip fallback:
  - track successful emitted callback counts in `CDefParser` wrappers
    (`_components_emitted`, `_nets_emitted`) separately from log/progress tracking;
  - on `UnsupportedDef`, rerun `BASE_DEF_PARSER` with wrapper callbacks that discard the first
    `_components_emitted`/`_nets_emitted` baseline callbacks (already received by the caller from C)
    and forward the remaining callbacks exactly once; keep the existing `_SkipFirstLoad` log
    suppression and fallback warning/stats;
  - if baseline produces fewer callbacks than the skipped prefix (C/Python divergence), raise a
    clear `RuntimeError` after the fallback rather than silently succeeding; propagate baseline
    exceptions normally.
- This removes the hard failure mode where a late unsupported construct after component/net output
  aborts a real design conversion, while preserving no-duplicate callback semantics.
- Update existing tests that expected refusal (`test_fallback_is_refused_after_callbacks_have_emitted`,
  `test_heartbeat_and_net_sink_callback_block_fallback`): now assert
  `backend_used == "python_fallback"`, external callbacks equal Python baseline exactly once, and
  state/stats parity. Add late-non-ASCII-after-sink cases for file/gz/lines/tiny chunks and a
  malformed component after an emitted component sink; add a synthetic skip-mismatch test.
- Update README/PARSERS fallback wording: logging/progress may repeat; fallback after data callbacks
  replays only remaining callbacks with no duplicates.

### Task 4 — Parser-type logging utility (notable runtime information)

Files: new small helper `vlsi_viewer/parsers/parser_log.py` (or shared helper in
`vlsi_viewer/parsers/_util.py`), `vlsi_viewer/parsers/DEF/cparser.py`,
`vlsi_viewer/parsers/convert.py`, `vlsi_viewer/parsers/routing.py`, `vlsi_viewer/metal.py`,
`vlsi_viewer/parallel.py`, tests (`tests/test_parser_log.py` or relevant existing modules),
README/PARSERS.

Add one shared logging utility so every DEF flow reports parser type consistently instead of only
logging `c` in `build_metal` and emitting silence for the default Python backend or per-file
effective backend:

- Provide a helper that formats and logs notable parser information with consistent fields:
  - `flow` (e.g. `def`, `metal`, `parse_def`, worker), input path/block when useful;
  - `selected` backend (`python` default or `c` beta extension);
  - `effective` backend actually used (`python`, `c`, or `python_fallback`);
  - for C: extension protocol/version and availability;
  - for `python_fallback`: reason (e.g. `multiline DIEAREA`, `non-ascii DEF`) and cumulative
    fallback/parse counts where useful.
  Example log line: `metal: DEF parser: selected=c (beta CPython extension, protocol 2), effective=c`;
  fallback line retains the existing warning with path + reason and adds `effective=python_fallback`.
- Reuse the helper at all DEF launch/parse boundaries:
  - `convert.instance_info_from_def`: append effective parser label to the existing per-file
    `def: ... -> N instance(s)` summary (and keep fallback warning).
  - `routing.parse_def`: record the effective backend on `DefRouting` (e.g. `parser_backend`) and
    log it at info/debug so callers and logs agree.
  - `metal.build_metal`: log selected/effective parser even for the default Python backend (not only
    when `def_parser == "c"`), and log a compact fallback summary after the run if any C fallback
    occurred (`python_fallback` count + reasons); include worker context.
  - `parallel.parse_parallel`/worker startup: log selected backend in the parent and effective
    parser per worker through the existing `[wN]` tagged logging setup, so `--jobs` logs identify
    which workers used C vs fell back.
  - `CDefParser` fallback warning: use the helper fields while preserving existing message wording
    expectations where tests assert `fell back to pure Python`.
- Keep logging lightweight (no per-shape/per-net logs) and safe in worker processes; do not change
  parser return values except optional effective-backend metadata on `DefRouting`.
- Tests: formatter/helper unit tests for `python`, `c`, fallback reason and missing protocol;
  caplog assertions that `build_metal`/`instance_info_from_def`/`parse_def` log parser type for the
  default Python path and C/fallback paths (extension-dependent tests skip cleanly if unbuilt);
  verify worker logs carry `[wN]` and parser fields.

### Task 5 — Verification, docs, dev plan record

- Rebuild extension locally with `deploy_def_c_ext.py --cc "<zig> cc -target x86_64-windows-gnu"`;
  smoke import/launch passes.
- Run focused C tests (`tests/test_def_c_parser.py`, `tests/test_def_c_parser_parity.py`), CLI/
  quickstart tests (`tests/test_cli.py`, `tests/test_metal_sample.py`), parser-log tests, then full
  `python -m pytest -q` (currently 1101 passing; add new cases and report exact count).
- Benchmark sanity:
  `python sample_data/bench_def_c_parser.py --workloads routed_mixed_parse,routed_mixed_parse_def_stream --reps 3`
  (parity OK, 0 fallbacks, no timing regression).
- Verify Issue #14 fixture reports `backend_used == "c"`, `fallbacks == 0`, exact multiline polygon
  state; verify stale-extension and late-callback tests pass.
- Update `dev_plan/performance/def_c_extension_implementation_report.md` and sync this plan to
  `dev_plan/performance/def_c_parser_multiline_diearea_plan.md` after implementation.

## Non-goals / notes

- Do not change the pure-Python `DefParser` behavior; malformed DIEAREA and unclosed multiline forms
  that baseline errors on must keep failing identically through fallback.
- `DIEAREA` on its own line (`DIEAREA\n(...)`) currently raises `IndexError` in Python; C must not
  silently accept a case Python rejects.
- Non-ASCII input still triggers safe fallback (performance cost only); the prefix-skip replay makes
  late non-ASCII safe after data callbacks.
- No reader/giant-statement or full C ShapeStream rewrite in this pass.
