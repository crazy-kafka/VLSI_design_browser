# DEF parsing performance review and fast shared pipeline

Status: current.

Review of DEF parsing in every mode and the approved enhancement plan. Scope agreed with
the user: **Fast shared pipeline** — speed up the component scan/conversion and block
loading shared by `def` tree/compare/physical and `metal` pass 1. No CLI or behaviour
changes; caching, downstream hierarchy/physical work, `--json` fill and the documented metal
deferred items stay out of scope.

## Per-mode flow

| Mode | DEF reads | Notes |
|---|---|---|
| `def` tree-only | `DefParser` components | Stops at `END COMPONENTS`; no pickle cache (in-memory input). |
| `def --compare_def` | Two DEFs, sequentially | LEF parsed once; both designs load/build separately. |
| `def --physical_mode` | Same component parse | Loaded blocks/dataframes are shared with `build_design`; placement is used. |
| `metal` | Component pass, then wiring pass | Pass 1 uses `instance_info_from_def` + `load_block`; pass 2 streams nets and skips components. Wiring parser already optimized (`dev_plan/metal/`); pool and db reuse exist. |
| `json` / `verilog` | None | No DEF parsing. |

## Findings

1. **Component objects then a second walk.** `DefParser.__extractComponents` ran
   `re_component.search`, `groupdict()`, allocated a `DefComponent` per matched line and
   stored it in a dict. `instance_info_from_def` then walked the list again to drop
   filler/unplaced components, scale coordinates and build a dict-of-dicts.
2. **Generic per-row block loading.** `loader._block_from_data` built one 7-attribute row
   dict per instance through `_apply_spec`/`_coerce`, then made a DataFrame from the list
   of rows.
3. **Metal pass 2 component skip scanned line by line through the section dispatcher.**
   With `skip_comp=True`, COMPONENTS had no handler, so the main loop checked every component
   line against every section prefix before reaching NETS.
4. **Adjacent costs, not in this change** (see Deferred): hierarchy flatten/interning,
   physical walk/rasterization, the `--json` fill record loop (~7 µs/record on the sample),
   absence of a DEF pickle cache, and the metal items already documented as deferred
   (single pass for flat DEFs, filtered-layer fast path, per-worker file re-reads).

Baseline on `sample_data/metal/sub.def` (13,550 components, this development machine; the
same benchmark script on the previous commit, two runs) was: raw component parse 0.047–0.049 s,
`instance_info_from_def` 0.056–0.074 s, `load_block` 0.049–0.050 s, `build_design`
0.059–0.062 s. That is 4–5 µs per instance for each of the two input stages before this work.

## As built

### Phase 1 — fast component scan and direct conversion

- `vlsi_viewer/parsers/DEF/defParser.py`:
  - `parse_component_line` handles canonical single-space component lines with `split()`
    (optional `+ SOURCE`, `FIXED`/`COVER`/`PLACED` with coords/orient, or `UNPLACED`). Any
    unusual whitespace/token/coordinate form returns `None` and the existing
    `CompiledRe.re_component` regex remains the authority; the regex's coordinate grammar
    (`-?\d+`) is checked so the fast path accepts no line the regex would reject.
  - `DefParser(component_sink=...)` hands accepted components to a callback
    `(comp_name, model_name, source, pstatus, x, y, orient, db_unit)` instead of
    allocating/storing `DefComponent`; `getAllComponents()`/`getComponent()` stay unchanged
    without a sink. Existing `IGNORE_PHY`/`IGNORE_FILLER` filtering is preserved.
  - `END COMPONENTS` is detected with the equivalent substring check; a skipped COMPONENTS
    section is consumed by `__skipComponents` without per-line section dispatch (kept only
    when a later section is actually read, preserving the old early stop otherwise).
- `vlsi_viewer/parsers/convert.py`: `instance_info_from_def` uses the sink to filter filler,
  skip unplaced records, scale coordinates and fill `instances` directly while parsing.
  `_is_filler` now takes fields (shared by the sink) and avoids allocating an upper-cased
  full name for the common non-filler case. Warnings (missing UNITS, declared count),
  duplicate-name last-wins, gzip handling and `--top` are preserved.

### Phase 2 — columnar block loading

- `vlsi_viewer/loader.py`: `_instance_columns` builds each schema column directly from the
  instance entries, using raw values only where the key is present, native values without
  `_coerce` when already of the right type, and `_coerce` otherwise. Columns with no key at
  all are filled from the scalar default instead of being walked per row. `has_power`
  tracks raw non-None power values (including supplied `0.0`), and overrides, boundary,
  dtypes, column order, empty tables and attrs are unchanged. `load_cell_info` still uses
  `_apply_spec`.

### Phase 3 — benchmark, tests, verification

- `sample_data/bench_def_components.py` generates a canonical DEF with N components and
  times raw parse, conversion, block load and hierarchy build (or times an existing
  `--def PATH`).
- Tests added: fast-component/regex parity over all committed DEF component lines and edge
  variants, component-sink equivalence, skipped-components net equivalence (in
  `tests/test_parsers_eda.py`), and column-loader coercion/empty-table behaviour (in
  `tests/test_loader.py`). Full suite: **963 passed (~74 s)**.
- Output equivalents checked directly: new `instance_info_from_def` equals the previous
  `getAllComponents` conversion on `core.def`, `sub.def` and `gcd_nangate45.def`; new
  `load_block` frames (values and dtypes) equal the previous row loader on the converted
  block, the committed JSON samples (102,442 / 98,346 / 20 instances), mixed-type and empty
  blocks.
- Metal tests (`test_metal_sample`, `test_metal_diagnostics`, `test_metal_cli`, `test_routing`,
  `test_def_nets`, `test_def_ndr`, `test_def_tracks`, `test_cli`) all pass.

Measured with the benchmark script (shared development machine; single-run timings vary by
roughly 10–20 %, so ranges are shown; the 200k rows are two interleaved old/new runs):

| Workload / stage | Before | After | Change |
|---|---|---|---|
| `sub.def` (13,550 instances), raw component parse | 0.047–0.049 s | 0.035–0.048 s | ~1.0–1.4× |
| `sub.def`, `instance_info_from_def` (parse+convert) | 0.056–0.074 s | 0.039–0.051 s | ~1.2–1.5× |
| `sub.def`, `load_block` | 0.049–0.050 s | 0.017–0.019 s | ~2.6–2.9× |
| `sub.def`, input prep (convert + load) | 0.105–0.124 s | 0.056–0.070 s | ~1.6–1.9× |
| synthetic 200,000 components, `instance_info_from_def` | 0.975–1.167 s | 0.764–0.768 s | ~1.3–1.5× |
| synthetic 200,000 components, `load_block` | 0.434–0.519 s | 0.224–0.225 s | ~1.9–2.3× |
| synthetic 200,000 components, input prep | 1.409–1.686 s | 0.988–0.992 s | ~1.4–1.7× |
| synthetic 200,000 components, `build_design` (unchanged, context) | 0.594–0.610 s | 0.559–0.560 s | — |

At 1,000,000 components the same synthetic run took 10.4–11.5 s after the change vs 13.8 s
before (`instance_info_from_def` 3.1–3.5 s vs 4.5 s, `load_block` 1.1 s vs 2.2 s,
`build_design` ~3.2 s unchanged); one run under machine load was 15.0 s, so treat the 1M
single-run figures as indicative. The large wins are in block loading and the input-prep
total; the raw parser's own share is smaller, and `build_design` remains the next-largest
fixed cost (deferred). No real-design DEF was timed in this workspace; the 3.35 M-instance
component pass previously recorded at 25.2 s is the reference point for that scale.

## Deferred

- `build_design` / `_flatten` / `_build_leaves` (roughly 3–7 µs/instance on the samples).
- `physical.walk` + rasterization, pin density and eager physical work.
- `--json` fill per-record loop.
- DEF pickle caching (the `def` flow still writes nothing unless `--out`).
- Metal deferred items in `dev_plan/metal/` (single pass for flat DEFs, filtered-layer fast
  path, per-worker file re-reads); the component pass benefits from this change.
