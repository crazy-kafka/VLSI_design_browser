# Metrics reference

The hierarchy tree displays one of three **metric groups**, chosen by the
**Metrics: Common / Power / Custom** toolbar button. The same switch drives the
physical-mode selected-region tree and Compare's V1 / V2 / Diff trees.

- **Common** — area, cell counts and cell-class makeup for standard cells. Macro
  columns appear when *Include macros* is checked.
- **Power** — dynamic/leakage power, its breakdown by cell class, and each
  hierarchy's share of design power.
- **Custom** — one column per metric computed from user-defined instance groups.

Menu entries are enabled independently: Common is always available; Power is
enabled when at least one loaded design carries power data (a supplied `0.0`
counts); Custom is enabled when at least one custom metric is applied. The
default group is **Common**. Applying the first custom metric switches to
Custom; removing the last one falls back to Common.

## The model: instance group + computation

Every metric — builtin or custom — is an **instance group** (a named population
of instances matching attribute conditions) plus one of the twelve builtin
**computations**. Builtin Common and Power metrics are read-only definitions in
`vlsi_viewer/builtin_metrics.json`; user-defined metrics are written with the
exact same `metrics` + `instance_group` structure.

All groups match the **logic population**: known leaf instances that are not
physical-only. Macros are included; missing-cell instances and filler/tap/decap
cells are excluded. Builtin Common metrics add `is_macro == false` so their
"standard cell" population is unchanged; builtin Power metrics use all logic
instances, matching the leakage/dynamic heat maps.

### Computations

| Config name | Panel label | Value on a group at a hierarchy node | Kind / gradient |
|---|---|---|---|
| `area` | Area (sum) | Σ `area` over matched descendants | area / none |
| `count` | Count | number of matched descendants | count / none |
| `ULVT_ratio` | ULVT ratio | Σ(`area` where `is_ULVT`) / Σ `area` in the group | percent / lower-better |
| `mb_ratio` | MB ratio | Σ(bits where register and bits > 1) / Σ(bits where register) in the group | percent / higher-better |
| `D1D2_ratio` | D1D2 ratio | count(`drive_size <= 2`) / group count | percent / higher-better |
| `bit_count` | Bit count | Σ `register_bit_count` where `is_register_cell` | count / none |
| `dynamic_power` | Dynamic power (sum) | Σ `dynamic_power` | power / none |
| `leakage_power` | Leakage power (sum) | Σ `leakage_power` | power / none |
| `total_power` | Total power (sum) | Σ(`dynamic_power` + `leakage_power`) | power / none |
| `dynamic_ratio` | Dynamic ratio | node group dynamic / design dynamic total | percent / none |
| `leakage_ratio` | Leakage ratio | node group leakage / design leakage total | percent / none |
| `total_ratio` | Total ratio | node group total power / design total power | percent / none |

- All values aggregate over the subtree (**hierarchy flatten**). Group-relative
  ratios aggregate numerator and denominator per node and divide afterwards; a
  zero denominator gives NaN (rendered `—`).
- `dynamic_ratio`, `leakage_ratio` and `total_ratio` are shares of the full
  design total (sum over all roots), exactly like builtin Dyn/Lk/Total Ratio,
  including inside a partial regional selection.
- Kind and quality gradient come from the computation method: a custom
  `ULVT_ratio` formats and colours like builtin ULVT%. Count/area/power columns
  get the usual bars; percent columns use their value as the bar.
- In the selected-region tree, counts are unweighted and area, bits and power
  are multiplied by selection-overlap fractions, matching the builtin metrics.

### Matchable attributes

| Section | Attributes | Type / input |
|---|---|---|
| Names | `instance_name` (full hierarchy path), `cell_name` | str — regular-expression search, case-sensitive |
| Counts | `drive_size`, `register_bit_count` | int — inclusive min / max |
| Measures | `area`, `size_x`, `size_y`, `dynamic_power`, `leakage_power` | float — inclusive min / max |
| Cell flags | `is_combinational_cell`, `is_pulse_latch`, `is_register_cell`, `is_SVT`, `is_LVT`, `is_ULVT`, `is_sram`, `is_macro`, `is_buffer`, `is_inverter`, `is_clock_cell`, `is_integrated_clock_gating_cell` | bool — true / false |

Placement coordinates and `is_physical_only` are not group attributes.

## Custom instance groups and metrics

Open the **Instance Groups** dock with the **Groups** toolbar button. A group
has a name and one or more **conditions** joined by OR. Each condition shows
every matchable attribute; **untouched attributes are ignored**, while the
attributes that are filled in inside one condition are AND-ed. Add a condition
with **Add condition (OR)**.

- A text box left blank is ignored; filled text is a case-sensitive regex searched against the value (`^BUF|^INV` matches cell names beginning with BUF or INV; use `^...$` for an exact match).
- A numeric attribute is untouched when both min and max are blank; bounds are
  inclusive and either side may be left open.
- A boolean checkbox is tri-state: **Any** (indeterminate, ignored), **True** or
  **False**. Explicit False is a real constraint.

Example: group `B/I` with Condition 1 `is_buffer = true` and Condition 2
`is_inverter = true`. Add the single condition `is_buffer = true` AND
`is_clock_cell = false` to exclude clock buffers.

Each condition card has a fold button (`▾`/`▸`) that hides its attribute grid
without discarding entered values. After **Apply**, the Groups list and the
editor show how many logic instances the group matches (for example
`2 conditions · 1 metric · 31,900 matched` and `Matches: 31,900 instances`).

One group can produce **any number of metrics** — check one or more of the 12
computations. Each checked computation gets a metric name box prefilled with
`<group>_<compute>` (`B/I_dynamic_power`, `B/I_area`, …); any unique name can be
typed instead (for example `B/I_dyn`). The six power computations
(`dynamic_power`, `leakage_power`, `total_power`, `dynamic_ratio`,
`leakage_ratio`, `total_ratio`) are disabled with a *No power data in this
design* tooltip when the loaded design carries no power data; loading a config
that selects them is rejected with an error. Group names are unique
(case-insensitive), as are metric names. **Apply** validates everything and
refreshes the Custom metric group; **Revert** restores the selected applied
group; **Delete group** removes the group and all metrics computed from it.

### Config files

**Dump JSON…** writes all applied custom groups and metrics; **Load JSON…**
validates a file and replaces the current custom definitions atomically. An
invalid file reports the offending entry and leaves the current definitions
untouched.

```json
{
  "metrics": [
    {
      "name": "B/I_dyn",
      "metric_group": "custom",
      "instance_group": "B/I",
      "compute": "dynamic_power"
    },
    {
      "name": "B/I_area",
      "metric_group": "custom",
      "instance_group": "B/I",
      "compute": "area"
    }
  ],
  "instance_group": [
    {
      "name": "B/I",
      "match": [
        {"is_buffer": true},
        {"is_inverter": true}
      ]
    }
  ]
}
```

- `match` is a list of conditions (OR). Each object is a set of attribute
  constraints (AND); attributes that are absent are untouched. A condition with
  no keys is invalid.
- Constraint encodings: bool → `true`/`false`; numeric →
  `{"min": 1, "max": 4}` with either bound optional; string →
  `{"regex": "^BUF_X(1|2)$"}`.
- Every metric needs a unique non-empty `name`, `metric_group: "custom"`, an
  existing `instance_group`, and a known `compute`. Duplicate group or metric
  names, or two metrics using the same computation for one group, are rejected.
- Builtin entries add two optional fields: `key` (the stable builtin metric key,
  e.g. `ulvt_ratio`, `bi_count`) and `show: "include_macros"` (used by Macro Cnt /
  Macro Area). An empty `match` list on a builtin group means all logic
  instances; the panel never emits an empty match and requires at least one
  filled condition.

### Highlighting an instance group

The **Hierarchy Highlight** dock lists every applied instance group below the
hierarchy rows. Check a group to recolour its members in the Layout map; the
swatch opens the colour chooser. Group highlights paint above hierarchy
highlights, and overlapping checked groups paint in list order (later wins), for
standard cells and hard macros alike. One group with several metrics still has
one highlight row. Removing or renaming a group removes its highlight.

While the Layout map recomposes, the status bar and a status label in the dock show
`Rendering highlight…` (or `Clearing highlight…`), followed by the final summary such as
`Highlight applied: 1 hierarchy · 1 group` or `Highlight cleared`. **Dehighlight All**
clears every hierarchy row and unchecks every instance-group highlight in one click,
keeping the defined group rows and their colours.

Highlight JSON remains backward compatible: a legacy flat `{path: color}` file
still loads. When group highlights are present, Dump writes:

```json
{
  "hierarchies": {"CPU_CLUSTER/core_0/ifu": "#e6194b"},
  "instance_groups": {"B/I": "#3cb44b"}
}
```

Group names in the file that are not currently defined are ignored.

## Builtin metric tables

The tables below are the contents of `vlsi_viewer/builtin_metrics.json`; the
Common metrics use a standard-cell group (`is_macro == false`) and the Power
metrics use the all-logic group. **Macro Cnt / Macro Area** carry
`show: "include_macros"`.

### Common metrics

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

Macro columns (only with `--include-macros` / the *Include macros* checkbox):

| Key | Label | Definition |
|---|---|---|
| `macro_count` | Macro Cnt | count(`is_macro`) |
| `macro_area` | Macro Area | Σ(`area` where `is_macro`) |

### Power metrics

| Key | Label | Definition |
|---|---|---|
| `dynamic_power` | Dynamic | Σ `dynamic_power` |
| `leakage_power` | Leakage | Σ `leakage_power` |
| `total_power` | Total | Dynamic + Leakage |
| `comb_dynamic_power` | Comb Dyn | Σ `dynamic_power` over the **comb** bucket |
| `seq_dynamic_power` | Seq Dyn | Σ `dynamic_power` over the **seq** bucket |
| `clock_dynamic_power` | Clock Dyn | Σ `dynamic_power` over the **clock** bucket |
| `macro_dynamic_power` | Macro Dyn | Σ `dynamic_power` over the **macro** bucket |
| `bi_dynamic_power` | B/I Dyn | Σ `dynamic_power` where (`is_buffer` or `is_inverter`) and not `is_clock_cell` — data-path only |
| `comb_leakage_power` | Comb Lk | Σ `leakage_power` over the **comb** bucket |
| `seq_leakage_power` | Seq Lk | Σ `leakage_power` over the **seq** bucket |
| `clock_leakage_power` | Clock Lk | Σ `leakage_power` over the **clock** bucket |
| `macro_leakage_power` | Macro Lk | Σ `leakage_power` over the **macro** bucket |
| `dyn_ratio` | Dyn Ratio | node Dynamic / design Dynamic total |
| `lk_ratio` | Lk Ratio | node Leakage / design Leakage total |
| `total_ratio` | Total Ratio | node Total / design Total |

### Cell-class buckets

Every logic instance falls into exactly one power bucket, in this priority:

1. **macro** — `is_macro`
2. **clock** — `is_clock_cell` (takes precedence over seq)
3. **seq** — `is_register_cell` or `is_pulse_latch`
4. **comb** — everything else (the remainder)

A macro that also carries a clock flag stays in macro. Therefore
`comb + seq + clock + macro` equals Dynamic (and the same for Leakage). In
`builtin_metrics.json` these are ordinary groups (`macros`, `clock`, `seq`,
`comb`, `bi_no_clock`), written with multi-attribute conditions.

### Ratios and compare mode

- `dyn_ratio = dynamic_power / design dynamic total`,
  `lk_ratio = leakage_power / design leakage total`,
  `total_ratio = (dynamic_power + leakage_power) / design total power`.
  For a single-root design the root ratio is 1.0 when the total is positive; with
  multiple roots each root is its share of the combined total; a zero
  denominator renders `—`.
- Count columns are integers; area/power use two decimals; percent columns show
  `xx.xx%`; missing values show `—`.
- Compare mode shows V1 and V2 with the active group's columns (including
  Custom), and the Diff tab with `ΔX` (absolute delta) and `ΔX%` (relative delta
  = `(v2 - v1) / v1`) for every metric in the group. Percent Δabs uses percentage
  points. Diff `ΔX%` columns use the default lower-better gradient over
  `[-0.5, 0.5]`.
- The **Metrics** menu (single-design modes) lists only the active group's
  columns and toggles their visibility. Hidden keys survive a group switch,
  threshold/macro rebuild and custom-metric edits.
- `Density%` is appended only to the single physical-mode tree's **Common**
  group and is not a config metric.

## Extending metrics

- **User metric on existing data/computations:** use the Instance Groups dock,
  or write a config file and Load it. No code change is needed.
- **New builtin metric using an existing group and computation:** add an entry
  to `vlsi_viewer/builtin_metrics.json` (and a group there if needed). The
  registry, tree, region tree and Compare pick it up automatically via
  `schema.METRICS` / `specs_for`.
- **New matchable cell attribute:** add it to `schema.CELL_ATTRS` for loading, add an
  `AttrSpec` to `GROUP_ATTRS` in `vlsi_viewer/instance_groups.py`, and it is picked up
  by `metrics._cell_group_arrays` (tree) and `physical._cell_attr_arrays`
  (region/highlight) automatically. A per-instance attribute (beyond `instance_name`
  and the two power fields already handled in `match_mask`) also needs a field on
  `InstanceView` and the corresponding physical box arrays.
- **New computation method:** add a `ComputeSpec` to `COMPUTES` and a branch in
  `compute_values` in `instance_groups.py`; the panel, config validation and all
  views follow automatically. Add its kind/gradient default if needed. Bump
  `metrics.CACHE_VERSION` only when persisted design/instance-table structure
  changes.

The main tests are `tests/test_instance_groups.py` (definitions/config,
matcher, computations, builtin parity with `builtin_metrics.json`),
`tests/test_metrics.py`, `tests/test_region.py`, `tests/test_highlight.py` and
the GUI tests in `tests/test_gui_smoke.py`.
