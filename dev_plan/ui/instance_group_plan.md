# Instance Groups and Custom Metrics — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a PD engineer define named instance groups from cell/instance attribute conditions, derive one or more metrics from each group, show those metrics in a new **Custom** metric group, and highlight group members in the Layout map — with existing Common/Power metrics driven by the same group + computation model.

**Architecture:** A metric is `(metric name, instance group, computation)`. One instance group can own many metrics. Builtin Common/Power metrics move into one JSON file using the same `metrics` + `instance_group` format as user configs. A pure-Python/NumPy engine matches leaf instances for a group once and applies the builtin computation methods; the main tree, region tree, Compare and Layout highlighting reuse it. Qt only edits definitions and renders results.

**Spec:** `dev_plan/ui/instance_group.md` (updated 2026-12-21)

## Context

Today `schema.METRICS` hardcodes 28 Common/Power metrics, and `metrics.py::_flatten`, `region.py::RegionData.stats` and compute functions in `schema.py` each encode parts of their formulas. An engineer cannot define "all buffers and inverters, dynamic power and area" without writing Python and touching several modules.

The updated requirement makes instance groups and their metrics separate, reusable definitions:

1. A panel defines an **instance group**: a name and one or more attribute conditions (OR between conditions).
2. Each condition is a form of cell/instance attributes; untouched attributes are ignored, touched attributes in that condition are AND-ed.
3. Any combination of the 12 builtin computation methods can be selected for a group; each becomes a metric whose default name is `<group>_<compute>` and can be renamed uniquely.
4. A new **Custom** metric group displays one column per custom metric.
5. Common and Power metrics become read-only builtin definitions in the same config format.
6. Custom groups can be highlighted in the existing Highlight panel / Layout map.

## Decisions

- **Logic-cell population (confirmed):** groups match known leaf instances that are **not physical-only**. Macros are included; missing-cell instances and filler/tap/decap cells are excluded. A condition selects macros with `is_macro == true`; builtin Common metrics add `is_macro == false` for standard cells.
- **Ratio computations (confirmed: same as builtin metrics; all computations come from builtin methods):**
  - `ULVT_ratio`, `mb_ratio`, `D1D2_ratio` are group-relative, exactly as the builtin formulas.
  - `dynamic_ratio`, `leakage_ratio`, `total_ratio` are share-of-design-total, exactly like the existing Dyn/Lk/Total Ratio metrics. No custom-only formulas exist.
- **Condition semantics:** `match` is a list of conditions (OR). Each condition is an object of attribute constraints (AND). An attribute absent from a condition is untouched and ignored; an explicit `false` is a real constraint. A condition with no constraints is invalid; an empty `match` list means "all logic instances" and is needed by builtin groups such as all-logic power (the panel never emits it and requires at least one non-empty condition).
- **Condition input types:**
  - String (`instance_name`, `cell_name`): case-sensitive regex search (anchors supported); a blank box means untouched. Invalid regex is rejected.
  - Numeric (int or float): inclusive min/max; a blank bound means open; both blank means untouched; min > max is rejected.
  - Boolean: tri-state checkbox — indeterminate (default) = untouched/Any, checked = `true`, unchecked = `false`.
- **Instance group vs metric:** a group is only a named population (name + conditions); it has no computation of its own. A metric is a named output of one group and one computation. For example, group `B/I` (buffer or inverter) can produce `B/I_dyn` = `dynamic_power` and `B/I_area` = `area`. Default metric name is `<group>_<compute>` (group `B/I` + `dynamic_power` → `B/I_dynamic_power`); `B/I_dyn` is a user-assigned unique name for that metric. Group names are unique (case-insensitive); metric names are unique (case-insensitive) and non-empty.
- **All views follow the model:** custom metrics work in the single-design tree, selected-region tree and Compare V1/V2/Diff. Compare applies the same definitions to both designs. `Density%` stays a physical-only special column and is not converted to config.
- **Explicit Apply / file persistence:** panel edits affect metrics only after **Apply**. Configs persist only through Dump/Load JSON; there is no automatic settings file.
- **Highlight semantics:** group highlights are evaluated against physical boxes with the same matcher, so membership matches the tree. Group highlights paint above hierarchy highlights; overlapping checked groups paint in list order (later wins), for standard cells and hard macros alike.

## Data model

### Instance group

`InstanceGroupDef(name, match)` — a name and OR-ed conditions; it carries no computation. Example: group `B/I` has two one-attribute conditions `{"is_buffer": true}` OR `{"is_inverter": true}`. Metric `B/I_dyn` then means "group `B/I`, compute `dynamic_power`". A condition may contain several attributes: `{"is_buffer": true, "is_clock_cell": false}` means buffer AND not clock.

### Matchable attributes

One declarative catalog (`GROUP_ATTRS`) drives validation, the condition panel layout and the constraint widget.

| Group | Attributes | Type / input |
|---|---|---|
| Names | `instance_name` (full hierarchy path), `cell_name` | str — regexp text box, blank = untouched |
| Counts | `drive_size`, `register_bit_count` | int — min / max boxes |
| Measures | `area`, `size_x`, `size_y`, `dynamic_power`, `leakage_power` | float — min / max boxes |
| Cell flags | `is_combinational_cell`, `is_pulse_latch`, `is_register_cell`, `is_SVT`, `is_LVT`, `is_ULVT`, `is_sram`, `is_macro`, `is_buffer`, `is_inverter`, `is_clock_cell`, `is_integrated_clock_gating_cell` | bool — tri-state checkbox |

`is_physical_only` and placement-coordinate attributes are not matchable (scope is fixed to logic cells; conditions describe cell/instance properties, not where a leaf sits).

### Computations

All 12 methods are available to custom groups in the panel; builtins use the same table.

| Config name | Panel label | Value on a group at a hierarchy node | Kind / gradient |
|---|---|---|---|
| `area` | Area (sum) | Σ `area` over matched descendants | area / none |
| `count` | Count | number of matched descendants | count / none |
| `ULVT_ratio` | ULVT ratio | Σ(`area` where `is_ULVT`) / Σ `area` | percent / lower-better |
| `mb_ratio` | MB ratio | Σ(bits where register and bits > 1) / Σ(bits where register) | percent / higher-better |
| `D1D2_ratio` | D1D2 ratio | count(`drive_size <= 2`) / count | percent / higher-better |
| `bit_count` | Bit count | Σ `register_bit_count` where `is_register_cell` | count / none |
| `dynamic_power` | Dynamic power (sum) | Σ `dynamic_power` | power / none |
| `leakage_power` | Leakage power (sum) | Σ `leakage_power` | power / none |
| `total_power` | Total power (sum) | Σ(`dynamic_power` + `leakage_power`) | power / none |
| `dynamic_ratio` | Dynamic ratio | node group dynamic / design dynamic total | percent / none |
| `leakage_ratio` | Leakage ratio | node group leakage / design leakage total | percent / none |
| `total_ratio` | Total ratio | node group total power / design total power | percent / none |

- Group-relative ratios aggregate numerator and denominator over each node's matched subtree and divide **after** aggregation; zero denominator gives NaN (rendered `—`).
- Design-share ratios use all logic instances for the design total (root sums, same as today), including in a partial region selection. A group's own dynamic total is not the denominator.
- A group matching nothing gives 0 for sums/counts and `—` for ratios.
- Kind and gradient come from the computation metadata, so a custom `ULVT_ratio` looks and formats like builtin `ULVT%`. Gradient default ranges stay keyed by the computation's base metric. Custom columns get the usual background bars.

### Metrics and default names

`MetricDef(name, metric_group, instance_group, compute, key=None, show="always")` references a group by name.

- A group can own zero, one or many metrics (one per selected computation, each with a unique name). The group holds only membership; names like `B/I_dyn` belong to metrics, never to groups.
- Default name is `f"{instance_group}_{compute}"`; the panel fills it when a computation is checked and updates it if the group is renamed while the name was not customized. Customized names (such as `B/I_dyn`) are kept.
- Internal key for a custom metric is `custom:<metric name>`; builtin keys stay unchanged (`ulvt_ratio`, `bi_count`, …), so hidden columns, gradient ranges, diff keys and existing tests are unaffected.
- Custom metrics are labelled by metric name in tree headers. `show="include_macros"` applies only to builtin Macro Cnt/Area; custom metrics are never hidden by Include macros.

### Builtin coverage

`vlsi_viewer/builtin_metrics.json` has the same `metrics` + `instance_group` structure with two optional presentation fields: `key` (unchanged builtin key) and `show` (`"include_macros"` for Macro Cnt/Area). Kind and gradient are derived from `compute`; metric order is list order.

Examples proving every current Common and Power metric is expressible with the 12 methods:

- `ULVT%` → group `std_cells` (`is_macro == false`), compute `ULVT_ratio`; `bits` → same group, `bit_count`.
- `B/I Cnt` / `B/I Area` → group `std_bi_cells` (`{is_buffer: true, is_macro: false}` OR `{is_inverter: true, is_macro: false}`), computes `count` / `area`.
- `CKB Cnt` → group `clock_buffers` (`{is_clock_cell: true, is_buffer: true, is_macro: false}` OR `{is_clock_cell: true, is_inverter: true, is_macro: false}`), compute `count`; `ICG Cnt` / `PUL Cnt` likewise add `is_macro: false` so every Common group keeps the existing standard-cell counted set.
- `B/I Dyn` → group `bi_no_clock` (`{is_buffer: true, is_clock_cell: false}` OR `{is_inverter: true, is_clock_cell: false}`), compute `dynamic_power`.
- `Comb Dyn` → group `comb` (`{is_macro: false, is_clock_cell: false, is_register_cell: false, is_pulse_latch: false}`), compute `dynamic_power`; Seq/Clock/Macro use the same priority partition as today.
- `Dynamic`, `Leakage`, `Total` → group `all_logic` (`match: []`), the matching sum; `Dyn Ratio` / `Lk Ratio` / `Total Ratio` → `all_logic`, the matching ratio computation.
- `Macro Cnt` / `Macro Area` → group `macros` (`is_macro == true`), computes `count` / `area`, `show: "include_macros"`.

## Config format

One JSON document for builtin and user files, using the shape from the spec. Panel **Dump JSON…** writes custom groups and metrics; **Load JSON…** replaces all custom groups and metrics.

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

- Constraints: bool → `true`/`false`; numeric → `{"min": 1, "max": 4}` with either bound optional; string → `{"regex": "^BUF_X(1|2)$"}`. Omitting an attribute leaves it unconstrained; multiple keys in one `match` object are AND-ed; separate objects are OR-ed.
- User files must use `metric_group: "custom"`; `common`/`power` are read only from the builtin file. Every metric must reference an existing instance group; duplicate group names, duplicate metric names and metrics with no group are rejected with a message naming the entry.
- Builtin entries add optional `"key"` and `"show": "include_macros"`; all other fields are identical to a user metric.
- Dump writes groups in panel order, then their metrics in panel order, pretty-printed and newline-terminated. Load parses and validates the whole file before changing state; on error current definitions are untouched. Replacing non-empty definitions asks for confirmation.

## User interface

### Window placement and metric switch

The Instance Groups and Hierarchy Highlight docks live on the right and share the dock area as tabs when both are open. The toolbar gains **Groups** (toggles the Instance Groups dock); the metric switch becomes **Metrics: Common / Power / Custom**.

```
┌ Main window — physical mode ─────────────────────────────────────────────────────────┐
│ [Search…][Exact▾][Find] │ Min [100] □ Include macros │ Metrics: Custom ▾ │ Metrics ▾ │
│ Ruler ▾ │ [Highlight] │ [Groups]                                                   │
├──────────────────────────────────────────────────────┬───────────────────────────────┤
│ Hierarchy tree                                       │ Layout map                    │
│ Hierarchy │ B/I_dyn │ B/I_area │ …                     │                               │
│ ├─ top                                               │                               │
│ └─ …                                                 │                               │
├──────────────────────────────────────────────────────┤                               │
│ Selected region                                      │                               │
│ Hierarchy │ B/I_dyn │ B/I_area │ …                     │                               │
└──────────────────────────────────────────────────────┴───────────────────────────────┘
                                          right dock tabs: [Instance Groups] [Hierarchy Highlight]
```

- Menu entries are enabled independently: Common always; Power when the design(s) carry power data; Custom when at least one custom metric is applied. Tooltips explain disabled entries.
- Applying the first custom metric switches the active metric group to Custom so its column is visible. Removing the last custom metric / group while Custom is active falls back to Common and disables Custom.
- One column per custom metric, labelled by metric name. Editing an applied group/metric refreshes values in place; the Metrics menu and hidden-column keys follow the same lifecycle as today. Include macros does not hide custom columns.
- Available in single-design, Compare and physical modes (Compare gets the switch and Groups dock; it still has no Metrics menu). Metal mode has no hierarchy and is unchanged.
- The single-design Metrics menu lists applied custom metric names while Custom is active.

### Instance Groups dock

A group owns conditions (top) and the set of metrics computed from it (bottom). The editor scrolls; the sketch shows the parts.

```
┌ Instance Groups ──────────────────────────────────────────────────────────────┐
│ Groups                                                                        │
│ ┌───────────────────────────────────────────────────────────────────────────┐ │
│ │ B/I               2 conditions   2 metrics                               │ │
│ │ Clock buffers     1 condition    1 metric                                │ │
│ └───────────────────────────────────────────────────────────────────────────┘ │
│ [ + New group ]   [ Delete group ]                                            │
│ ── Edit group ─────────────────────────────────────────────────────────────── │
│ Name  [ B/I                                                    ]              │
│                                                                               │
│ Match ANY condition (OR). Inside a condition, filled attributes are ANDed;    │
│ untouched attributes are ignored.                                             │
│ ┌─ Condition 1 ────────────────────────────────────────────────── [Remove] ─┐ │
│ │ instance name (regex)  [                                   ]             │ │
│ │ cell name (regex)      [                                   ]             │ │
│ │ area                   min [        ] max [        ]                      │ │
│ │ size_x / size_y        min [        ] max [        ] / [   ] [   ]        │ │
│ │ drive_size             min [        ] max [        ]                      │ │
│ │ register_bit_count     min [        ] max [        ]                      │ │
│ │ dynamic_power          min [        ] max [        ]                      │ │
│ │ leakage_power          min [        ] max [        ]                      │ │
│ │ cell flags (tri-state) is_buffer [✓]  is_inverter [–]  is_clock_cell [–]  │ │
│ │                        is_macro [–]  is_register_cell [–]  …              │ │
│ └───────────────────────────────────────────────────────────────────────────┘ │
│ ┌─ Condition 2 ────────────────────────────────────────────────── [Remove] ─┐ │
│ │ is_inverter [✓]   (all other attributes untouched → ignored)             │ │
│ └───────────────────────────────────────────────────────────────────────────┘ │
│ [ + Add condition (OR) ]                                                      │
│                                                                               │
│ Computations for this group (check any; metric names are editable):           │
│ ┌─────────────────────────┬───────────────────────────────────────────────┐   │
│ │ [✓] dynamic_power       │ [ B/I_dyn                                   ] │   │
│ │ [✓] area                │ [ B/I_area                                  ] │   │
│ │ [ ] count               │ [ B/I_count                                 ] │   │
│ │ [ ] ULVT_ratio …        │ …                                             │   │
│ └─────────────────────────┴───────────────────────────────────────────────┘   │
│ error / hint line                                                             │
│ [ Apply ]   [ Revert ]                                                        │
│ ───────────────────────────────────────────────────────────────────────────── │
│ [ Load JSON… ]                                             [ Dump JSON… ]     │
└───────────────────────────────────────────────────────────────────────────────┘
```

- Hidden by default; toggled by **Groups**. Empty state shows a short "New group to define a custom metric" hint. The list shows each applied group with condition and metric counts; selecting a row loads it into the editor.
- Every condition card shows all attributes in a fixed order; untouched inputs start blank. `[–] Any / [✓] True / [ ] False` is the tri-state bool legend. Add condition creates another card; Remove deletes it. Apply requires at least one condition and at least one touched attribute per condition.
- Checking a computation enables its metric-name box prefilled with the default; unchecking removes that metric from the group. Apply validates at least one condition (each with a touched attribute), at least one checked computation, unique group/metric names, non-empty names, regexes and bounds; errors appear inline and leave applied definitions unchanged.
- Changing the selected group discards unapplied edits; Revert restores the selected applied group. Dump writes applied definitions only.
- MainWindow owns the applied definitions; the panel emits the whole validated config on Apply/Delete/Load and the window refreshes open views.

### Highlight panel with instance groups

```
┌ Hierarchy Highlight ─────────────────────────────────────────────────────────┐
│ Hierarchy paths                                                     [ + ]    │
│ ┌──────────────────────────────────────────────────────────────────────────┐ │
│ │ CPU_CLUSTER/core_0/ifu                                  [■]          ✕   │ │
│ │ CPU_CLUSTER/core_0/lsu                                  [■]          ✕   │ │
│ └──────────────────────────────────────────────────────────────────────────┘ │
│ Instance groups                                                              │
│ ┌──────────────────────────────────────────────────────────────────────────┐ │
│ │ [✓] B/I                                                 [■]              │ │
│ │ [ ] Clock buffers                                       [■]              │ │
│ └──────────────────────────────────────────────────────────────────────────┘ │
│ [ Load JSON… ]                                               [ Dump JSON… ]   │
└──────────────────────────────────────────────────────────────────────────────┘
```

- The section lists every applied instance group in group order with a checkbox and colour swatch; a group with several metrics is still one highlight entry. Checking highlights members; the swatch opens the existing colour picker/presets.
- Definition changes sync the section: new groups start unchecked with the next preset colour; removed/renamed groups lose their highlight.
- Group highlights paint after hierarchy highlights; later checked groups win. Hard macros selected by a group receive the same coloured overlay as hierarchy highlights. Highlights are Layout-map only, as today.
- Highlight JSON stays backward compatible. A legacy flat `{path: "#rrggbb"}` file still loads. When group highlights exist, dump uses `{"hierarchies": {...}, "instance_groups": {"B/I": "#3cb44b"}}`; the reader accepts both forms. Group names not currently defined are ignored on load.

## Implementation tasks

### Task 1 — Definitions, config I/O, attribute catalog, matcher and computations

Create `vlsi_viewer/instance_groups.py` and `tests/test_instance_groups.py`.

- `GROUP_ATTRS`: ordered attribute catalog with dtype and UI section; `COMPUTES`: the 12 computation methods with kind, gradient and panel label.
- `@dataclass(frozen=True) InstanceGroupDef(name, match)`, `MetricDef(name, metric_group, instance_group, compute, key=None, show="always")`, `MetricConfig(instance_groups, metrics)` with lookup helpers; `default_metric_name(group_name, compute) -> str`.
- `parse_metric_config(data: dict, user: bool = True) -> MetricConfig`, `load_metric_config(path)`, `metric_config_text(config, user=True) -> str`, `write_metric_config(path, config)`, `load_builtin_config() -> MetricConfig`. Builtin reading uses the JSON file beside the module. Validate types, known attrs/computes, constraints, cross-references, name uniqueness and user-vs-builtin `metric_group`.
- Matcher: compile each condition into per-attribute predicates; evaluate cell-only attributes once on the unique cell table and index by cell code; evaluate `instance_name` regex and per-instance power on leaf arrays. Conditions combine with OR, attributes inside a condition with AND, absent attributes are unconstrained. Exclude missing and physical-only leaves. Cache group masks by canonicalized match.
- Computation helpers: group raw sums → final value for all 12 names. Unit tests cover every validation error, config round-trip with two metrics per group, untouched vs explicit false, multi-attribute conditions, numeric bounds, regex search semantics, all 12 values, zero matches, zero denominators, design-share ratios and multi-root totals.

### Task 2 — Builtin definitions and parity baseline

Create `vlsi_viewer/builtin_metrics.json`; tests in `tests/test_instance_groups.py`, `tests/test_metrics.py`.

- Encode all 13 Common (including macros-only) and 15 Power metrics using groups + metrics and only the 12 computations. Give every builtin metric its existing `key` to preserve internal identity, and `show: "include_macros"` on the two macro columns. Keep the old `schema.METRICS` formulas in place during this task so the suite stays green.
- Tests load the file with `load_builtin_config()` and assert every current registry key matches (label, metric group, order, kind, gradient, macro visibility); builtin config cannot be loaded as a user config.
- Capture expected Common/Power values on sampled fixtures as parity goldens for Task 3.

### Task 3 — Generic engine in `DesignData` and schema switch

Modify `vlsi_viewer/metrics.py`, `vlsi_viewer/schema.py`; tests in `tests/test_metrics.py`.

- While building leaves in `build_design`, also build a compact `InstanceTable`: full paths, cell codes, cell-name list and cell-attribute arrays, per-instance power arrays, logical validity mask, each leaf's parent hierarchy-node index, plus node parent indices/depths. Store it on `DesignData`; do not add another DataFrame.
- Keep hierarchy construction and the structural node table (`parent`, `depth`, count for threshold filtering). Remove the hardcoded RAW_COLS metric aggregation; compute the standard-cell count needed by the tree through the same group definition.
- `DesignData.metric_values_for(metrics, groups) -> DataFrame` (or equivalent engine entry point) matches each group once, computes all metrics that reference it, caches by definition and returns node-indexed columns keyed by internal metric key. Keep `metric_values(include_macros)` as a compatibility wrapper over builtin definitions. Design totals for share ratios come from root sums as today.
- Switch `schema.py` to build all metrics from `load_builtin_config()`: replace the hardcoded list and `_m_*` functions with specs. Expose `specs_for(include_macros: bool, metric_group: str, custom_config=None) -> list[MetricSpec]`; `MetricSpec` carries label, group, kind, gradient, key and the resolved compute/group; formatting stays `format_metric(kind, value)` and custom gradients reuse the base computation's default range. Keep `metrics_for` as a thin builtin-only wrapper until Task 4 updates callers.
- Bump `CACHE_VERSION` and reject cached objects without `InstanceTable`; computed metric caches are not pickled.
- Tests: parity goldens for every builtin; macro columns only with `include_macros`; custom group with multiple metrics shares one match; sums/ratios over a small hierarchy; exclusion of physical-only/missing and inclusion of macros; zero denominators; multiple roots; cache stale detection.

### Task 4 — Region, Compare and column plumbing

Modify `vlsi_viewer/region.py`, `vlsi_viewer/model.py`, `vlsi_viewer/metrics.py` (`diff_table`), `vlsi_viewer/ui_compare.py`, `vlsi_viewer/ui_region.py`, `vlsi_viewer/ui_main.py`; tests in `tests/test_region.py`, `tests/test_metrics.py`, `tests/test_gui_smoke.py`.

- Region: reuse the matcher on selected physical boxes with selection-overlap weights, preserving current conventions — counts unweighted, area/bits/power weighted, ratios computed from weighted aggregates. Design-share ratio metrics keep the full-design denominator.
- Region computes group values lazily per node as today, caching per requested path so memory stays bounded.
- `view_for_single`, `view_for_region`, `view_for_diff` and `diff_columns` take `custom_config=None` and select specs via `specs_for`; `diff_table` computes absolute/relative deltas for the active specs from both designs.
- Region/Compare/RegionPanel/MainWindow propagate custom definitions alongside the active metric group. Tests cover identical custom values in tree and region (full selection), partial-overlap weighting, Compare deltas, multi-metric groups, and refresh after edit/delete.

### Task 5 — Instance Groups dock, metric naming and toolbar switch

Create `vlsi_viewer/ui_groups.py`; modify `vlsi_viewer/ui_main.py`, `vlsi_viewer/ui_tree.py` if header tooltips are needed; tests in `tests/test_gui_smoke.py`.

- `GroupPanel(QWidget)` implements the dock above: group list, name editor, condition cards with all attribute widgets (regex boxes, min/max pairs, tri-state bools), Add/Remove condition, computation checklist with editable names, inline validation, New/Delete/Apply/Revert, Load/Dump. Emits the validated `MetricConfig` via `config_changed(object)`; `set_config(config)` fills it without emitting.
- A condition card converts only touched fields into its clause; untouched fields are omitted. Applying with an untouched condition card, zero conditions or zero checked computations shows an error. Group rename updates uncustomized metric names; checking a computation fills the default name; duplicate/blank names block Apply.
- MainWindow adds the `QDockWidget("Instance Groups")` (hidden initially) and toolbar **Groups** action in hierarchy modes. It owns `_custom_config`; `_on_config_changed` updates definitions, metric-switch availability, Views/Compare/Region/Search inputs, Metrics menu and the Highlight panel group list. First applied custom metric switches to Custom; removing the last one falls back to Common.
- Rework metric-group enabling from one window-wide flag to per-entry rules (Common/Power/Custom). Add Custom to the button menu, label and tooltip logic. Compare gets the same switch and dock without a Metrics menu.
- GUI tests: add/edit/delete group, add/remove conditions, touched/untouched behavior, all attribute widget types, tri-state bool, multiple computations with default and custom names, duplicate name errors, invalid regex/bounds, load/dump round-trip with multi-metric config, first-metric auto-switch, last-delete fallback, disabled entries, custom columns in tree/region/compare, Metrics menu and hidden-column behavior, Include macros leaving custom columns alone.

### Task 6 — Instance-group highlighting in the Layout map

Modify `vlsi_viewer/ui_highlight.py`, `vlsi_viewer/physical.py`, `vlsi_viewer/layout_map.py`, `vlsi_viewer/ui_layout.py`, `vlsi_viewer/ui_main.py`; tests in `tests/test_highlight.py`, `tests/test_layout_map.py`, `tests/test_gui_smoke.py`.

- PhysicalData/helper exposes box-level matching attributes (cell codes + attributes, paths, power, physical-only) so the shared matcher returns a boolean mask over boxes. Cache a group's mask and invalidate it when its definition changes.
- Generalize Layout-map compositing from contiguous path slices to arbitrary box selections. Rasterize only the selection's clipped bounding-box window on the global pixel lattice (keep the full-selection fast path and existing path-slice behavior). Extend `LayoutView.set_highlights(highlights, group_highlights=())` so hierarchy layers paint first, then group layers in order; rebuild macro vector overlays for selected macro boxes. The existing shadow worker/token flow stays.
- HighlightPanel adds the instance-group section (one row per group, checkbox + swatch), a `groups_changed(dict)` signal, group sync, colour picking and the backward-compatible JSON format above. MainWindow passes both highlight sets to the LayoutView.
- Tests: non-contiguous group selection recolours only matched cells; macro members get overlays; ordering/overlap; toggling/removing/editing a group updates the map; selection excludes physical-only boxes; legacy highlight JSON still loads and new nested form round-trips; unchecked groups are not dumped.

### Task 7 — Documentation and full verification

- Update `docs/metrics.md` with the instance-group + computation model, attribute table, 12 computations, config schema/example (including untouched attributes and multi-metric groups) and how to add builtin or custom metrics. Update README Metrics/Highlight sections and feature bullets. Record the approved plan as `dev_plan/ui/instance_group_plan.md` per project instructions.
- Run the full suite and manual checks below.

## Files at a glance

| File | Responsibility |
|---|---|
| `vlsi_viewer/instance_groups.py` (new) | definitions, JSON validation/I/O, attribute catalog, matcher, 12 computations |
| `vlsi_viewer/builtin_metrics.json` (new) | read-only Common/Power definitions in the shared format |
| `vlsi_viewer/ui_groups.py` (new) | Instance Groups dock UI |
| `vlsi_viewer/schema.py` | specs from builtin/custom definitions, formatting, groups |
| `vlsi_viewer/metrics.py` | hierarchy + compact instance table, engine-backed values, diff, cache |
| `vlsi_viewer/region.py` | weighted group evaluation for selected region |
| `vlsi_viewer/model.py` | spec-driven columns/views for tree, region, diff |
| `vlsi_viewer/physical.py`, `layout_map.py`, `ui_layout.py` | box matching metadata and arbitrary-selection highlight compositing |
| `vlsi_viewer/ui_highlight.py`, `ui_groups.py`, `ui_main.py`, `ui_compare.py`, `ui_region.py` | panels, switch and wiring |

## Verification

- `python -m pytest -q` — all existing tests plus new suites pass. Before removing the old formulas, parity tests pin every builtin value on the bundled samples.
- **Automated edge cases:** invalid configs and cross-references, untouched vs explicit-false attributes, empty match (builtin only), zero-match groups, zero denominators, multi-root design totals, macros-only nodes, partial region overlap, removing the last custom metric, non-contiguous sparse highlights, legacy highlight JSON.
- **Manual (`python quickstart.py physical`):** define instance group `B/I` with Condition 1 `is_buffer = true` and Condition 2 `is_inverter = true`. Check computations `dynamic_power` and `area`; keep the custom name `B/I_dyn` for the first (replacing the default `B/I_dynamic_power`) and `B/I_area` for the second. Apply switches to Custom and columns `B/I_dyn` / `B/I_area` appear. Verify untouched attributes do not restrict matching (e.g. set `cell_name` regex and confirm it ANDs inside its condition). Dump, delete the group, load the file; confirm identical definitions and values. Select a region and check the same custom columns. Check group `B/I` in Hierarchy Highlight (not the metric names) and confirm buffers/inverters recolour in Layout while other cells stay baseline grey; a macro group gets overlays. Switch back to Common/Power and confirm their columns are unchanged.
- **Manual (`python quickstart.py json`):** apply the same config in Compare and confirm V1, V2 and Diff columns.
- **Performance sanity:** on the physical sample / large design, applying a cell-attribute group is vectorized, one match serves all metrics of a group, and the Layout highlight composite stays on the existing background worker with no full-die raster for a sparse selection.
