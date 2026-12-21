# Instance Groups UI Follow-ups — Implementation Plan

**Goal:** Fix eight UI/usability and diagnostics issues around highlighting, dock tabs, condition editing, group match feedback, contour display, group-highlight clearing, power-metric availability and DEF/JSON annotation reporting.

**Context:** The instance-group feature is implemented on `feature/instance-groups`, but real use exposed these gaps:

1. Highlight rendering is backgrounded for large layouts, yet the status bar immediately shows the final summary (or nothing while work is pending).
2. The two right-hand docks are tabified. Showing the other dock via its toolbar action leaves the previously active tab on top.
3. Condition cards are always expanded, so a group with a few conditions fills the whole editor.
4. The panel shows condition/metric counts but not how many instances the applied group actually matches.
5. `LayoutView.toggle_contour` works in every map kind and contour graphics stay visible over the Layout (standard-cell) map.
6. The Highlight dock has no one-click way to clear all hierarchy and instance-group highlights.
7. Power-dependent computations stay selectable in the group editor even when the loaded design carries no power data.
8. Loading a DEF with `--json` reports raw fill counts but no annotation/match ratios, and does not warn when a large share of JSON records or DEF instances fail to match.

### Decisions

- **Highlight status (both surfaces):** show a transient status in the main window status bar **and** a compact status label inside the Highlight dock. Status transitions:
  - change starts / async shadow render starts: `Rendering highlight…` (or `Clearing highlight…` when the last highlight is removed);
  - render completes / sync change on a non-Layout map finishes: final summary such as `Highlight applied: 1 hierarchy · 1 group` or `Highlight cleared` (add `· shown on Layout map` when the active map is a heat map).
  - Status must reflect the *pending* state while the previous pixmap is still visible, and clear to the summary only when the new pixmap is installed or when no render was needed.
- **Dock stacking:** keep the docks tabified and keep the existing `toggleViewAction`s (so check state/close behaviour is unchanged). After showing a dock, raise it so the newly opened panel becomes the active tab on top. Same rule when a dock is opened from the tree context menu.
- **Condition folding:** each condition card gets an explicit fold/unfold toggle in its header. Folding hides only the attribute grid; entered values stay intact and `clause()` still reads them. New/reloaded cards start expanded. No persistence across group switches.
- **Matching count:** count matches against the logic population (same matcher as tree/physical highlighting). Show the count for every applied group in the Groups list and for the group currently in the editor, e.g. `B/I   2 conditions · 2 metrics · 31,900 matched` and `Matches: 31,900 instances`. Draft/unapplied groups show `Matches: apply to count` or `—`.
- **Contour on Layout map:** contours are a heat-map overlay only. Toggling a node while the Layout map is selected is ignored with a status message (`Contour is not shown on the Layout map`). A contour already selected on a heat map is hidden while the Layout map is active and reappears when a heat map is selected again; pending contour results are stored hidden rather than discarded.
- **Dehighlight All (confirmed addition):** one button clears every hierarchy highlight row and unchecks every instance-group highlight (keeping the defined group rows and their colours), refreshes the layout, and updates status.
- **Power computations without power data (confirmed addition):** power-dependent computations are disabled in the editor. Loading/applying a config that selects them on a no-power design is rejected with a clear error rather than silently creating dead metrics.
- **DEF + JSON annotation report (confirmed with user):** the log shows both the **DEF annotation coverage** (`instances with JSON values / total design instances`) and the **JSON match rate** (`JSON records matching a DEF leaf by key and cell_name / total JSON records`). Warn when either the unannotated share or the JSON-mismatch share is **≥ 10%** (constant, non-zero affected count required).

### 1. Highlight status notifications (`ui_layout.py`, `ui_main.py`, `ui_highlight.py`)

- Add signals to `LayoutView`: `highlight_render_started` and `highlight_render_finished` (or one `highlight_busy_changed(bool)` signal).
- Track a pending shadow render in `LayoutView`:
  - Set pending and emit started before/when a background shadow request is issued (`_request_shadow`), and when `set_highlights` starts a synchronously rendered change.
  - On `_on_shadow_ready` for the current token, install the pixmap, clear pending and emit finished. Ignore stale tokens; a superseding request must not emit a premature finish.
  - When `set_highlights` changes the configuration but needs no async render (heat-map active, or synchronous first render), emit finished immediately after the change is applied.
  - Avoid emitting started/finished for ordinary map switches/initial layout construction that have no highlight change or active highlights.
- Add `HighlightPanel.set_status(text)` and a small status label under the hierarchy/group rows. `MainWindow._apply_highlights` no longer writes the final summary eagerly; instead it connects LayoutView's signals to:
  - `_on_highlight_render_started`: set status bar and panel label to `Rendering highlight…` / `Clearing highlight…`.
  - `_on_highlight_render_finished`: compute the current hierarchy/group counts and show the final summary in both places.
- Status summary counts stay in sync with the latest panel/config state even if a render was superseded.

### 2. Newly opened dock goes on top (`ui_main.py`)

- Add a helper `_raise_dock_if_open(dock)` that, after the toggle has been applied, calls `dock.show(); dock.raise_()` when the dock is not hidden. Schedule it after the action's own toggle with `QTimer.singleShot(0, ...)` so it runs after Qt's internal `toggleViewAction` slot.
- Connect both toolbar actions (`groups_action`, `highlight_action`) to this helper. Keep `_on_highlight_requested` showing + raising the highlight dock; also ensure a group dock opened via its action raises over a visible highlight dock.
- Closing the active tab still hides the dock normally; re-opening either action raises that dock to the front.
- Tests: physical `MainWindow`; trigger Groups then Highlight (and reverse), process events, assert both docks are open, the newly opened dock is the visible/raised tab, and hiding via the action still works.

### 3. Foldable condition cards (`ui_groups.py`)

- In `ConditionCard`:
  - Put the existing attribute grid in a body widget (`self.body`).
  - Add a small checkable toggle button in the card header (next to Remove), with expanded/collapsed arrow text (`▾` / `▸`) and tooltip.
  - `set_collapsed(bool)` / `is_collapsed()` hide/show `body`; the QGroupBox title/header and Remove button remain visible.
  - Values are untouched by folding; `clause()` and `set_clause()`/`reset()` keep working while collapsed.
- Tests: add two conditions, collapse one, assert its body is hidden and its entered values still serialize on Apply; expand it again and edit values; Remove still works when collapsed.

### 4. Matching count in group status (`metrics.py`, `ui_groups.py`, `ui_main.py`)

- Add a cached `DesignData.group_match_count(group) -> int` (uses `instance_groups.match_mask(group, self.instances.view)` and counts `True`; cache keyed by the canonical match predicate, cleared by `_reset_caches`).
- `GroupPanel`:
  - Store `self._match_counts = {}`; add a status/`match_label` in the editor.
  - Group list row text appends `· N matched` when a count is known.
  - `set_match_counts(mapping)` updates row text and the current label in place **without reloading the editor or discarding edits**.
  - Selecting an applied group updates the label; `New group`/draft shows the placeholder. Clear stale counts when definitions are applied/deleted/loaded until fresh counts arrive.
- `MainWindow._on_groups_changed` computes `{group.name: design1.group_match_count(group)}` (empty when `design1` is absent) and calls `group_panel.set_match_counts(...)`. Compare mode uses design 1's population.
- Tests: design with B/I group shows `2 matched` in the row and `Matches: 2 instances` in the editor after Apply; count changes after editing the condition or loading config; no count is shown for an unapplied draft; a zero-match group shows `0 matched`.

### 5. No contour on the Layout map (`ui_layout.py`, tests)

- `toggle_contour(path)`:
  - If `self._kind == "layout"`: emit `status_message` saying contour is not shown on the Layout map and return without changing `_contour_path` or starting work.
  - Heat-map kinds keep the existing toggle/compute behavior.
- Visibility:
  - When entering Layout, hide existing contour items; when switching back to a heat map, show them again. `_on_contour_ready` also respects the current kind so a result arriving while Layout is active is hidden until a heat map is shown.
  - `_clear_contour` still removes items; switching map kinds alone does not clear the selected contour path.
- Update existing contour tests that use the default Layout map to call `set_kind("density")` first. Add tests:
  - default Layout: `toggle_contour` does nothing and reports the disabled message;
  - density: contour shows; switch to Layout: contour items hidden and a click is ignored; switch back to density: contour visible again; toggling the same path clears it.

### 6. Dehighlight All (`ui_highlight.py`, tests)

- Add a **Dehighlight All** button to `HighlightPanel` (near Add row / footer). It clears all hierarchy rows and unchecks every instance-group row while keeping the defined group rows and their swatch colours; emits `changed({})` and `groups_changed({})` once (only when something was highlighted) so the Layout map refreshes through the existing path.
- Method `dehighlight_all() -> bool`: clear hierarchy rows silently, uncheck group rows silently, then commit; return whether anything changed.
- Tests: panel with hierarchy rows + checked groups → `dehighlight_all()` empties both mappings, preserves group rows/colours unchecked, emits once; MainWindow integration → layout has no hierarchy/group highlights and status settles on `Highlight cleared`.

### 7. Disable power computations when no power data (`instance_groups.py`, `ui_groups.py`, `ui_main.py`, tests)

- Add `needs_power: bool` to `ComputeSpec` and mark the six power-dependent methods: `dynamic_power`, `leakage_power`, `total_power`, `dynamic_ratio`, `leakage_ratio`, `total_ratio`. (`area`, `count`, `ULVT_ratio`, `mb_ratio`, `D1D2_ratio`, `bit_count` remain selectable.)
- `GroupPanel.set_power_available(available: bool)`:
  - disable those six checkboxes when unavailable and set a tooltip (`No power data in this design`); re-enable them when power data exists;
  - keep the editor's current selections safe: `load_from` and Apply reject configs containing a power computation while unavailable with a clear `ValueError` (naming the metrics) and leave current definitions untouched; programmatically loaded groups cannot check disabled power rows.
- `MainWindow` passes power availability (same rule as the Power metric-group entry: `design1.has_power or design2.has_power`) when building the panel, and updates it if needed.
- Update existing no-power custom-metric tests to use non-power computations (e.g. `area`/`count`) instead of `dynamic_power`. Add tests: no-power panel has the six checkboxes disabled with tooltip, non-power ones enabled; loading/applying a power-metric config fails cleanly; a powered design keeps all 12 selectable.

### 8. DEF + JSON annotation ratio and mismatch warning (`parsers/convert.py`, `cli.py`, `README.md`, tests)

- Extend `FillSummary` with JSON-side counters beyond the existing `matched`/`instances`/`total`/`mismatched_cells`:
  - `json_records`: total JSON records read (including records in a file whose `top_name` names no block);
  - `unmatched_records`: JSON records resolving to no DEF leaf, including container keys and records from an unknown-top file.
  - Keep `instances`/`total` as the annotated-design-instance counts.
- Compute shares safely (zero denominator → ratio `None`, never warn):
  - annotated coverage = `instances / total`, unannotated share = `1 - coverage`;
  - JSON mismatch count = `unmatched_records + mismatched_cells` (disjoint: a record that reaches a leaf and has a cell mismatch is not unmatched); mismatch share = mismatch count / `json_records`.
- In `cli._report_fill`, replace/extend the current aggregate INFO line so the log always reports both results, e.g.:
  - `power: annotated 3994 of 3994 design instance(s) (100.0%) from 1 file(s)`
  - `power: JSON records matched 3994 of 3994 (100.0%); 0 unmatched, 0 cell mismatch(es)`
  Keep the existing conflict/placement-conflict suffixes and per-file warnings.
- Add an aggregate WARNING when either share is at least 10% (constant `ANNOTATION_WARN_THRESHOLD = 0.10`, non-zero count):
  - low coverage: `power: low annotation coverage: 20.0% of design instance(s) lack JSON data (200 of 1000)`;
  - high mismatch: `power: high JSON/DEF mismatch: 15.0% of JSON record(s) mismatched (150 of 1000: 120 unmatched, 30 cell mismatches)`.
  Suppress these aggregate warnings when no record matched at all (the existing "carries no power data" warning already covers that case). Per-file detailed warnings remain unchanged.
- Tests in `tests/test_parsers_eda.py` for summary counter correctness (unmatched/containers/unknown-top/cell mismatch) and in `tests/test_cli.py` for log lines, 100% no-warning run, <10% no warning, ≥10% coverage and mismatch warnings, zero-denominator safety, and the no-match suppression. Update the documented sample log output in README (`--json` section).

### Files

| File | Change |
|---|---|
| `vlsi_viewer/ui_layout.py` | highlight render status signals/pending state, contour layout guard and visibility |
| `vlsi_viewer/ui_main.py` | dock raise helper, highlight status handlers, match count + power availability propagation |
| `vlsi_viewer/ui_highlight.py` | status label + `set_status`, **Dehighlight All** button and `dehighlight_all()` |
| `vlsi_viewer/ui_groups.py` | foldable `ConditionCard`, match count row/label + `set_match_counts`, `set_power_available` |
| `vlsi_viewer/metrics.py` | `DesignData.group_match_count` cache |
| `vlsi_viewer/instance_groups.py` | `ComputeSpec.needs_power` metadata for the six power computations |
| `vlsi_viewer/parsers/convert.py` | `FillSummary` JSON counters (`json_records`, `unmatched_records`) |
| `vlsi_viewer/cli.py` | aggregate annotation/match ratio log lines and ≥10% warning policy |
| `README.md` | sample fill log output and matching-count/contour/highlight notes |
| `tests/test_gui_smoke.py`, `tests/test_instance_groups.py`, `tests/test_parsers_eda.py`, `tests/test_cli.py` | regression tests for all eight fixes; update contour and no-power custom-metric tests |

### Verification

- `python -m pytest tests/test_gui_smoke.py tests/test_instance_groups.py tests/test_parsers_eda.py tests/test_cli.py -q`
- Full suite: `python -m pytest -q` → all tests pass.
- Manual/offscreen checks with `_tiny_physical`/`sample_data/physical`:
  - highlight change shows `Rendering highlight…` while the old pixmap is still visible, then `Highlight applied: …`; clearing shows `Clearing highlight…` then `Highlight cleared`; **Dehighlight All** clears both hierarchy and group highlights and reaches `Highlight cleared`;
  - Groups → Highlight → Groups via toolbar, each newly opened dock is on top;
  - collapse/expand condition cards, apply, confirm values preserved;
  - group status shows the matched instance count on Apply and after config edits;
  - contour is ignored on Layout and hidden there when switching from a density map, reappearing on density;
  - on a no-power sample the six power computations are disabled with tooltips and a power-metric JSON config is rejected; on `sample_data/eda` all 12 stay selectable;
  - `python main.py def --def sample_data/eda/core.def --lef sample_data/eda/cells.lef --json sample_data/eda/core.power.json` logs annotated coverage and JSON match percentages; a deliberately mismatched JSON file (≥10%) logs the aggregate warning.
