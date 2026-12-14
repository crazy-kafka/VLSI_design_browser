# Metrics reference

The hierarchy and selected-region trees display two groups of metrics, selected by the
**Metrics: Common / Power** button in the toolbar:

- **Common metrics** describe area, cell counts and cell-class makeup.
- **Power metrics** describe dynamic/leakage power, its breakdown by cell class, and each
  hierarchy's share of the design power.

The default group is **Common**. The button is disabled (with a *No power data in this
design* tooltip) when the loaded input carries no power data — for a single design
`DesignData.has_power` is false; for Compare neither version has power. A supplied `0.0`
counts as data. The switch applies to the main hierarchy tree, the physical-mode selected
region tree, and Compare's V1 / V2 / Diff trees.

All values aggregate over the subtree (**hierarchy flatten**: a node's value is the sum of
its descendants). The two counted sets differ:

- **Common counted set**: standard cells (`is_macro == false`), not physical-only
  (`is_physical_only == false`), with a known `cell_name` (not missing from the cell
  library).
- **Power counted set**: every non-physical-only, non-missing instance, **macros
  included** (matching the leakage/dynamic heat maps). Physical-only fillers/taps and
  instances whose cell is missing carry no power.

The registry lives in `vlsi_viewer/schema.py` (`CELL_ATTRS`, `INSTANCE_ATTRS`,
`MetricSpec`, `METRICS`, `metrics_for`); leaf aggregation is in `vlsi_viewer/metrics.py`
(`RAW_COLS`, `_flatten`); region aggregation is in `vlsi_viewer/region.py`
(`RegionData.stats`).

## Common metrics

| Key | Label | Definition | Format / bar |
|---|---|---|---|
| `area` | Area | Σ `area` | two decimals; bar = value / root total |
| `count` | Count | number of instances | integer; bar = value / root total |
| `ulvt_ratio` | ULVT% | Σ(`area` where `is_ULVT`) / Area | percent; gradient lower-better, default 0.00–0.35 |
| `mb_ratio` | MB% | Σ(`register_bit_count` where `is_register_cell` and `> 1`) / Σ(`register_bit_count` where `is_register_cell`) | percent; gradient higher-better, default 0.50–0.90 |
| `d1d2_ratio` | D1D2% | count(`drive_size <= 2`) / Count | percent; gradient higher-better, default 0.55–0.90 |
| `bits` | bit count | Σ `register_bit_count` where `is_register_cell` | integer; bar = value / root total |
| `ckb_count` | CKB Cnt | count((`is_buffer` or `is_inverter`) and `is_clock_cell`) | integer; bar = value / root total |
| `icg_count` | ICG Cnt | count(`is_integrated_clock_gating_cell`) | integer; bar = value / root total |
| `pul_count` | PUL Cnt | count(`is_pulse_latch`) | integer; bar = value / root total |
| `bi_count` | B/I Cnt | count(`is_buffer` or `is_inverter`) | integer; bar = value / root total |
| `bi_area` | B/I Area | Σ(`area` where `is_buffer` or `is_inverter`) | area; bar = value / root total |

Common macro columns (only with `--include-macros` / the *Include macros* checkbox):

| Key | Label | Definition |
|---|---|---|
| `macro_count` | Macro Cnt | count(`is_macro`) |
| `macro_area` | Macro Area | Σ(`area` where `is_macro`) |

## Power metrics

All power values are sums over the **power counted set**, weighted by the supplied per
instance `dynamic_power` / `leakage_power` (per-placement overrides applied). Values are
shown with two decimals.

| Key | Label | Definition |
|---|---|---|
| `dynamic_power` | Dynamic | Σ `dynamic_power` |
| `leakage_power` | Leakage | Σ `leakage_power` |
| `total_power` | Total | Dynamic + Leakage |
| `comb_dynamic_power` | Comb Dyn | Σ `dynamic_power` over the **comb** bucket |
| `seq_dynamic_power` | Seq Dyn | Σ `dynamic_power` over the **seq** bucket |
| `clock_dynamic_power` | Clock Dyn | Σ `dynamic_power` over the **clock** bucket |
| `macro_dynamic_power` | Macro Dyn | Σ `dynamic_power` over the **macro** bucket |
| `bi_dynamic_power` | B/I Dyn | Σ `dynamic_power` where (`is_buffer` or `is_inverter`) and not `is_clock_cell` — data-path buffers/inverters only; clock cells are excluded and belong to Clock Dyn |
| `comb_leakage_power` | Comb Lk | Σ `leakage_power` over the **comb** bucket |
| `seq_leakage_power` | Seq Lk | Σ `leakage_power` over the **seq** bucket |
| `clock_leakage_power` | Clock Lk | Σ `leakage_power` over the **clock** bucket |
| `macro_leakage_power` | Macro Lk | Σ `leakage_power` over the **macro** bucket |
| `dyn_ratio` | Dyn Ratio | node Dynamic / top-level Dynamic total |
| `lk_ratio` | Lk Ratio | node Leakage / top-level Leakage total |
| `total_ratio` | Total Ratio | node Total / top-level Total |

### Cell-class buckets

Every instance in the power counted set falls into exactly one bucket, in this priority:

1. **macro** — `is_macro`
2. **clock** — `is_clock_cell` (clock buffers/inverters/ICG; takes precedence over seq)
3. **seq** — `is_register_cell` or `is_pulse_latch`
4. **comb** — everything else (the remainder)

A macro that also carries a clock flag stays in macro. Therefore
`comb + seq + clock + macro` equals Dynamic (and the same for Leakage). The flags come from
the cell library (`cell_info.json`, or the LEF conversion heuristics in
`vlsi_viewer/parsers/convert.py`); the metric code does not trace clock nets.

### Ratios

The three ratio metrics are shares of the **design total** (sum over all design roots,
`parent == ""` in the hierarchy):

- `dyn_ratio = dynamic_power / design dynamic total`
- `lk_ratio = leakage_power / design leakage total`
- `total_ratio = (dynamic_power + leakage_power) / design total power`

For a single-root design the root node's ratio is 1.0 when its total is positive; with
multiple roots each root's ratio is its share of the combined design total. Node shares
sum to 1.0, and the ratio is `NaN` (rendered as an em dash) when the denominator is 0.
Ratios are `percent` metrics: they format as `xx.xx%`, compare-mode `Δ` columns show
absolute differences in percentage points (`ΔDyn Ratio`) and relative differences
(`ΔDyn Ratio%`), and their bars use the percentage value directly. They have no quality
gradient in V1/V2 (a share is neither good nor bad); in Compare's Diff tab every `ΔX%`
column — including ratio columns — uses the default lower-better gradient over
`[-0.5, 0.5]`.

### Formatting and compare mode

- Count columns are comma-separated integers; area and power columns use two decimals
  (as supplied by the input); percent columns show `xx.xx%`; `NaN`/missing show `—`.
- Compare mode shows V1 and V2 with the active group's columns, and the Diff tab with
  `ΔX` (absolute delta) and `ΔX%` (relative delta = `(v2 - v1) / v1`) for every metric in
  the group. Power Δ columns therefore change with the group switch, like the other
  columns.
- The **Metrics** menu (single-design modes) lists only the active group's columns and
  toggles their visibility. Hidden keys survive a group switch and threshold/macro
  rebuilds.
- `Density%` is appended to the single physical-mode tree in the **Common** group only
  and remains its last column; the Power group shows only power metrics (no Density%
  column and no Density% entry in the Metrics menu). The power heat maps in the map
  selector are unchanged (Leakage, Dynamic, B/I dynamic).

## Adding a custom metric

A new hierarchy metric is a small, repeatable change. Follow this checklist:

1. **Input attribute (if new data is needed).**
   - Add an `AttrSpec` to `schema.INSTANCE_ATTRS` (per placement, like `dynamic_power`)
     or `schema.CELL_ATTRS` (per library cell) with type and default.
   - Make sure the loaders/converters populate it: `loader._block_from_data` /
     `load_cell_info` read JSON attributes from `schema.*_ATTRS`; for LEF/DEF/Verilog
     inputs add the rule in `parsers/convert.py` (cell-name heuristics in `_NAME_FLAGS`
     or attribute extraction). Physical-only cells carry no logic attributes by
     convention.
2. **Per-leaf raw aggregation (`metrics.py`).**
   - Compute the leaf contribution in `_flatten` alongside the existing `std`, `macro` or
     `power` frames (honouring the counted-set rules: non-missing; standard-only vs
     `powered` which includes macros and excludes physical-only).
   - Append the raw column name to `RAW_COLS` and to the matching column list
     (`_STD_COLS`, `_MACRO_COLS`, `_POWER_COLS`) so it is placed into the aggregate frame
     and rolled up to ancestors.
   - Bump `CACHE_VERSION` so old pickle caches rebuild.
3. **Region support (if the metric should appear in the selected-region tree).**
   - Add any cell flag arrays it needs to `physical._cell_attr_arrays` (indexed by
     `PhysicalData._cell_codes`).
   - Produce the raw column in `RegionData.stats` by weighting the per-box value by the
     selection overlap `frac`, keeping the same counted set and bucket priority as
     `_flatten`.
   - If the metric needs a design-wide denominator, add it to `RegionData._design_totals`
     and read it from `frame.attrs["design_totals"]` in the compute function (see
     `schema._design_total` and the ratio metrics).
4. **Physical heat map (optional).** Add an array to `build_physical` and expose it via
   `PhysicalData.heat(kind)` and `ui_layout.POWER_TYPES` / `_kinds_for` if the value
   should be drawable on the map.
5. **MetricSpec (`schema.py`).**
   - Define a compute function reading the raw DataFrame columns produced by
     `DesignData.metric_values` (the frame has one row per hierarchy path plus `parent`
     and `depth`; use `_ratio` for percentages and handle 0/0 -> NaN).
   - Append `MetricSpec(key, label, kind, is_macro, compute, gradient, group)` to
     `METRICS`. `kind` is one of `"count" | "area" | "percent" | "power"`; existing
     kinds get formatting and compare delta rules automatically. Add a branch in
     `format_metric` / `diff_values` / `format_delta_abs` only if a genuinely new kind
     is needed.
   - Set `gradient` for a V1/V2 quality metric (`"lower_better"` / `"higher_better"`) and
     add a default range in `_GRADIENT_RANGES`. Compare Diff `ΔX%` columns always get a
     gradient (`m.gradient or "lower_better"`), with ranges defaulting to `[-0.5, 0.5]`.
   - Set `group="common"` (default) or `"power"`; set `is_macro=True` only for a
     common metric that should appear when *Include macros* is checked. Power metrics
     already include macros in their sums and stay in the power group regardless of the
     macro checkbox.
6. **Tests and docs.** Add unit tests in `tests/test_metrics.py` (formula, counted-set
   boundaries, NaN/zero cases, region parity), update `tests/test_region.py` if region
   support is added, and update the tables above and the README metrics section. The
   `test_region_view_columns_follow_schema_metrics` test asserts the region tree follows
   the registry automatically.
