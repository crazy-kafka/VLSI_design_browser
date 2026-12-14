# Split Power Metrics and Metrics Documentation — Plan / As-built

Status: current. Requirements: [split_power_metrics.md](split_power_metrics.md).

## Context and decisions

- Add Total and per-class power split: comb / seq / clock / macro dynamic and leakage,
  plus dyn / lk / total ratios; keep Dynamic, Leakage and B/I Dyn.
- Split metrics into **common** and **power** groups; a toolbar switch changes the
  hierarchy trees (single tree, physical region tree, Compare V1/V2/Diff) between groups.
- **Ratios are share of design total:** `dyn ratio = node Dynamic / top-level Dynamic
  total`, `lk ratio = node Leakage / top-level Leakage total`, `total ratio = node Total /
  top-level Total` (top-level = sum over design roots; NaN when denominator is 0).
- **Exhaustive buckets:** every powered instance (non-missing, non-physical-only; macros
  included) is in exactly one bucket with priority macro (`is_macro`) -> clock
  (`is_clock_cell`) -> seq (`is_register_cell` or `is_pulse_latch`) -> comb (remainder).
  The four dyn buckets sum to Dynamic and the four lk buckets sum to Leakage.
- **Switch disabled without power data:** single/physical uses `design1.has_power`;
  compare uses either design's `has_power`. The button stays Common and disabled with a
  "No power data in this design" tooltip.
- **Clock detection unchanged:** `parsers/convert.py` `_NAME_FLAGS` heuristics are kept
  as-is (sufficient for the real TSMC-like library). Buckets read input cell flags.

## Implementation

### Schema and metrics

- `schema.MetricSpec` gains `group: str = "common"` (`"common"` | `"power"`).
- `schema.metrics_for(include_macros=False, group="common")` returns the group's specs
  with macro metrics only when `include_macros`; `POWER_METRIC_KEYS` = all power-group
  keys (including ratios).
- Registry order: common = area, count, ulvt_ratio, mb_ratio, d1d2_ratio, bits,
  ckb_count, icg_count, pul_count, bi_count, bi_area; macro common = macro_count,
  macro_area; power = dynamic_power, leakage_power, total_power, comb_dynamic_power,
  seq_dynamic_power, clock_dynamic_power, macro_dynamic_power, bi_dynamic_power,
  comb_leakage_power, seq_leakage_power, clock_leakage_power, macro_leakage_power,
  dyn_ratio, lk_ratio, total_ratio.
- Labels: Total, Comb Dyn, Seq Dyn, Clock Dyn, Macro Dyn, Comb Lk, Seq Lk, Clock Lk,
  Macro Lk, Dyn Ratio, Lk Ratio, Total Ratio. Ratios use `kind="percent"`, no quality
  gradient.
- `metrics.py`: append the 8 split raw columns to `RAW_COLS` / `_POWER_COLS`; bump
  `CACHE_VERSION` to `"5"`; `_flatten` computes bucket masks with the priority above on
  the existing `powered` set.
- Ratio compute reads `g.attrs["design_totals"]` when present (region frames), else sums
  `parent == ""` rows of the design hierarchy.
- Region: `physical._cell_attr_arrays` adds `is_register`; `RegionData` stores design
  totals from `design.hier` roots, sets `frame.attrs["design_totals"]`, and `stats` emits
  the 8 split raw fields with the same masks weighted by selection overlap.

### UI switch

- `model.py` view/column builders accept `group="common"` and use
  `schema.metrics_for`; Density% remains appended to the single physical tree in the
  Common group only.
- `ui_main.py`: `metric_group_button` QToolButton with popup actions Common metrics /
  Power metrics; `_metric_group` state; enabled only when power data exists; passes the
  group to single views, Compare, region panel and search; Metrics menu lists the active
  group; switching rebuilds the trees, visible region tree (preserving expansion) and
  menu. Remove automatic power-column hiding by `has_power`.
- `ui_compare.py`: active group passed to V1/V2/Diff views; no Metrics menu; switch
  button from MainWindow.
- `ui_region.py`: `show_region(..., group="common")`.
- `ui_tree.py`: reset/clamp the index-based sort column when the view's column keys
  change (group switch / macro toggle); hidden keys preserved.

### Documentation

- New `docs/metrics.md`: metric groups and switch, full common and power metric tables
  (meaning, formula, source, format), classification priority, ratio denominators,
  compare delta semantics, disabled switch rule, and a guide for adding custom metrics
  (attrs, raw aggregation + cache version, region/physical support, MetricSpec, group,
  formatting, tests). Linked from README `## Metrics`.
- README metrics section updated: common vs power groups, new power columns/formulas,
  switch behavior, link to `docs/metrics.md`.

## Verification

`python -m pytest -q`; metrics/region/parser tests; GUI tests for switch enabled/disabled,
Common/Power columns, menu filtering, compare/region wiring, hidden columns and sort reset;
manual quickstart checks in JSON/physical/DEF modes; cross-check Total = Dynamic + Leakage,
bucket sums, and ratio values against the tree.

## As built

- `schema.py`: `MetricSpec.group`, `metrics_for(include_macros, group)`, `METRIC_GROUPS`;
  power group = Dynamic, Leakage, Total, Comb/Seq/Clock/Macro Dyn, B/I Dyn,
  Comb/Seq/Clock/Macro Lk, Dyn/Lk/Total Ratio; common = 11 std metrics + 2 macro metrics
  (`include_macros`). Ratios are percent metrics computed from design root totals
  (`frame.attrs["design_totals"]` for region frames), no quality gradient.
- `metrics.py`: 8 split raw columns added to `RAW_COLS` / `_POWER_COLS`; `_flatten` uses
  the macro → clock → seq (register or pulse latch) → comb partition on the powered set;
  `CACHE_VERSION` bumped to `"5"`.
- `physical.py` / `region.py`: `_cell_attr_arrays` adds `is_register`; `RegionData.stats`
  emits the split fields with the same masks and selection-overlap weights; design totals
  are stored on `RegionData` and attached to metric frames so full-die region metrics
  match the main tree and partial-selection ratios stay shares of the full design.
- `model.py`: group-aware column/view builders (default `"common"`); `Density%` remains
  appended last in the single physical tree's Common group only (not shown in Power).
- `ui_main.py`: toolbar `metric_group_button` (QToolButton menu: Common metrics / Power
  metrics, label `Metrics: Common|Power`); disabled with tooltip when neither design has
  power; passes the group to single views, Compare, region panel and search; Metrics menu
  lists the active group; switching rebuilds trees, region tree (preserving expansion) and
  menu. Removed the old automatic hiding of power columns when `has_power` is false.
- `ui_compare.py`: active group drives V1/V2/Diff; no Metrics menu, no power auto-hide.
- `ui_region.py`: `show_region(..., group="common")`.
- `ui_tree.py`: column-layout change (group switch / macro toggle) resets the index-based
  sort to column 1 descending; hidden keys persist.
- `parsers/convert.py`: unchanged (clock heuristics left as-is per user).
- Docs: `docs/metrics.md` (full common/power tables, classification, ratios, compare
  semantics, custom-metric guide), README `## Metrics` updated and linked.

Verification: full suite **959 passed** (new tests cover power partition and priority,
ratios share of design total / multi-root / zero denominator, region split and partial
ratios, group helper/registry, switch enabled/disabled, Common/Power columns, menu
filtering, region/compare wiring, hidden-column persistence, sort reset, density column,
macros and search in the power group). Contour/density benchmark gates still pass.

