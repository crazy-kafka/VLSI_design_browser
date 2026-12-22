# GUI Controls & Command Bar Enhancement — Implementation Plan

**Goal:** Turn the crowded, inconsistent toolbar and secondary controls into a cohesive, user-friendly control system without changing existing analysis behaviour.

**Context:** The current toolbar mixes native-looking inputs, plain text buttons, two similarly named “Metrics” controls, a raw checkbox, and a second misaligned “Map: Layout / Fit” row inside the map pane. Buttons lack hover/checked emphasis, icons and tooltips, and the window title does not identify the loaded design. The existing light “cleanroom silicon” theme (`vlsi_viewer/theme.py`: off-white surfaces, `#0E7C86` accent, slate text) already gives a visual direction to extend.

### Decisions (confirmed with user)

- **Single grouped row**, not a two-row bar: keep all top-level commands in one compact toolbar, visually grouped into capsules and separated by subtle rules.
- **Scope covers all four areas:** main toolbar, map controls, search/command usability, and dock panel buttons/inputs.
- **Window title:** show the top name, e.g. `VLSI Design Browser — <top_name>` (correcting the requested “Brower” spelling). Physical/metal use their `top_name`; compare shows both distinct tops (`top1 ↔ top2`); multiple roots show `root1 +N`; no data shows `VLSI Design Browser`.
- Keep existing public widget attributes and action text where tests rely on them (`search_edit`, `mode_combo`, `min_spin`, `macro_check`, `metric_group_button` text `Metrics: Common|Power|Custom`, `metrics_button`/`metrics_menu`, `highlight_action`/`groups_action` with texts `Highlight`/`Groups`, `layout.type_combo`, `layout.fit_btn`, `layout.ruler_btn`, `layout.ruler_mode_combo`). The column-visibility menu is renamed from **Metrics** to **Columns** with a tooltip; no test depends on the old text.
- All polish is styling/widget-level; no metric, highlight, group or file-format semantics change.

## Visual system

Extend `theme.py` into a small control design system and add `vlsi_viewer/icons.py` for crisp, theme-coloured line icons drawn with `QPainter` (no external image assets or new dependencies):

- **Tokens:** keep the existing palette; add subtle hover/pressed/selected-tinted surfaces, disabled text, input border-focus ring, danger red, success/active accent tint, and shared control metrics (`CONTROL_H = 30`, radius `6`, horizontal padding `10`).
- **Controls (QSS):**
  - `QToolBar#main_toolbar`: white surface, 8 px side padding, 6 px spacing, 6 px top/bottom padding, hairline bottom; separators as 1 px × 20 px rules.
  - Toolbar groups as rounded capsules (`QFrame#toolGroup`: `#F7F9FB` fill, 1 px `HAIRLINE`, 8 px radius, 4 px padding) with 8 px gaps between groups.
  - `QToolButton`: 30 px height, 6 px radius, icon+text, hover fill, pressed/checked teal tint + teal text/border, disabled muted; menu indicator shown consistently.
  - `QLineEdit`, `QComboBox`, `QSpinBox`, `QDoubleSpinBox`: 30 px height, same radius/border, clear focus ring in accent; combo drop-down area styled; disabled state readable.
  - `QPushButton` variants via dynamic property `variant`: default outline, `primary` (Apply: accent fill, white text), `danger` (Delete group / Dehighlight All: red text/border, tinted hover), `quiet` (Revert/Add/Remove/collapse). QCheckBox and QGroupBox get matching spacing/colour.
  - `QListWidget`, `QScrollArea`, `QGroupBox` in docks: consistent hairline borders, rounded panels, selected-row tint.
- **Icons:** small monochrome line icons for search, match mode, filter/min, macros, metrics, columns, ruler, highlight, groups, map, fit and close/remove. They inherit text/accent colours and provide a 2× pixmap for crisp HiDPI rendering. Existing text labels stay visible; icons lead them.

## 1. Main toolbar — single grouped row (`ui_main.py`)

```
┌ main toolbar ─────────────────────────────────────────────────────────────────────────────┐
│ ( 🔍 Search hierarchy… ×  Exact ▾  Find ) │ ( Min [100]  Include macros ) │             │
│ ( Metrics: Common ▾  Columns ▾ ) │ ( Ruler  Manhattan ▾  Highlight  Groups )              │
└───────────────────────────────────────────────────────────────────────────────────────────┘
```

- **Search capsule:** search line with embedded search icon, clear button (`setClearButtonEnabled(True)`), tooltip/placeholder `Search hierarchy… (Ctrl+F)`; mode combo tooltip `Search matching mode`; Find button with icon/tooltip `Find matching hierarchy (Enter)`. Add `Ctrl+F`/`QKeySequence.Find` shortcut that focuses and selects the search box.
- **Filter capsule:** clearer label `Min inst.` with tooltip `Minimum instance count shown in the tree`; right-aligned compact spin box with width bound like map range boxes; **Include macros** becomes a checkable chip button (retain attribute name `macro_check`; `setChecked`/`isChecked` work, connect `toggled`) with icon and active teal state + tooltip explaining macro columns.
- **Metrics capsule:** styled metric-group menu button (keep text `Metrics: Common/Power/Custom`, add icon and consistent menu indicator); column-visibility button labelled **Columns** with column icon and tooltip `Show or hide metric columns` (keeps `self.metrics_button` / `self.metrics_menu`). This removes the confusing duplicate “Metrics” labels.
- **Tools capsule:** Ruler toggle, ruler mode combo, Highlight and Groups toggle actions in one group. Ruler mode combo is disabled until Ruler is on, with tooltip `Enable Ruler to choose a mode`; Highlight/Groups checkable states use the pressed/checked style and existing raise-tab logic. Keep `highlight_action` and `groups_action` as toolbar actions with their current texts so existing dock-tab tests/shortcuts keep working.
- Add accessible names/tooltips to every button and keep keyboard focus states visible. Existing Min/Metrics/macro handlers are unchanged.

## 2. Map controls (`ui_layout.py`)

- Wrap the existing controls row in a `QFrame#mapHeader` strip above the map, styled like the toolbar (surface, bottom hairline, 6–8 px padding) so **Map**, range fields and **Fit** align with the rest of the app instead of floating on the canvas.
- Keep `type_combo`, `min_label`, `min_spin`, `max_label`, `max_spin`, `fit_btn` attributes and behaviour. Add a map icon before the selector, group the numeric range as `Min [..] Max [..]`, and put the Fit button with icon at the right edge of the header (stretch between range and Fit).
- Keep range labels/spins hidden for the Layout map and shown for numeric maps (existing tests); hide the whole header for external-controls/metal mode as before. Cap combo/spin widths so narrow windows still fit.
- Ruler controls move visually with the toolbar styling; no geometry/measurement logic changes.

## 3. Search and command usability (`ui_main.py`, `ui_highlight.py`, `ui_groups.py`)

- `Ctrl+F` focus/select search; clear button clears the query; Enter still opens the search dialog.
- Distinct **Columns** label/icon; disabled menu entries and disabled metric-group button keep explanatory tooltips.
- Dock toggle buttons show clear active state; tooltips mention where the panel appears.
- Group/Highlight status labels and error labels share spacing/wording conventions (`Rendering…`, `Highlight applied…`, `Matches: …`).

## 4. Dock panel controls (`ui_groups.py`, `ui_highlight.py`, `theme.py`)

- Apply button variants: **Apply** primary; **Delete group**, **Dehighlight All** danger; **New group**, **Revert**, **Add condition**, **Load JSON…**, **Dump JSON…**, **Add row** quiet/outline.
- Give buttons icons where helpful (Add `+`, Load/Dump file, Apply check, Delete/Remove ×, collapse arrow), consistent 30 px heights and spacing; group headers (`Groups`, `Instance groups`, condition titles, status/match labels) get the muted-semibold style.
- Style condition cards (`QGroupBox`) with rounded hairline panels, compact body spacing, checkboxes aligned to the same 24 px rows, and error/status labels with semantic colours (red error, accent when active).
- Highlight rows: path line edits, colour swatches and remove buttons align on one 30 px row; group checkboxes use the same accent checked style; the status label gets a subtle pill/quiet line.
- No changes to panel behaviour, signals, JSON formats or match-count/power-gating logic.

## 5. Window title (`ui_main.py`)

- Add `MainWindow._design_top_name()` / `_update_window_title()` called during construction:
  - physical → `physical.top_name`; metal → `metal.top_name`;
  - single design → `design1.roots` (first root, or `root +N` if several);
  - compare → `top1 ↔ top2` when different, otherwise one name;
  - empty → no suffix.
- Set `VLSI Design Browser — <top>` (or plain `VLSI Design Browser` with no top). Keep the title static after load per current app lifecycle.

## Files

| File | Change |
|---|---|
| `vlsi_viewer/theme.py` | control tokens, variants, full toolbar/input/button/dock QSS |
| `vlsi_viewer/icons.py` (new) | small QPainter-drawn icon set |
| `vlsi_viewer/ui_main.py` | grouped toolbar capsules, search shortcut/clear, Columns label, toggle chip, ruler-mode enablement, window title |
| `vlsi_viewer/ui_layout.py` | styled map header, icon/alignment, ruler controls styling |
| `vlsi_viewer/ui_groups.py`, `vlsi_viewer/ui_highlight.py` | button variants/icons, card/list/status styling |
| `tests/test_gui_smoke.py`, `tests/test_highlight.py` | control-state, shortcut, title and geometry/visibility regressions |

## Verification

- `python -m pytest tests/test_gui_smoke.py tests/test_highlight.py -q`
- Full suite: `python -m pytest -q` → all existing 1039+ tests pass; update only tests that assumed the old “Metrics” column-menu label or raw checkbox signal.
- New tests:
  - window title for single design, compare (same/different top), physical, metal, and no-data;
  - `Ctrl+F` focuses search, clear button clears text, Enter still calls search;
  - `Columns` button label/menu behavior; metric group labels unchanged;
  - `Include macros` chip toggles macro columns; Ruler mode enabled/disabled with Ruler state;
  - map controls remain hidden/shown per map kind and map header stays aligned;
  - dock button variants and existing Apply/Delete/Dehighlight behaviour unchanged.
- Manual visual check with `python quickstart.py physical` and `python quickstart.py json`: grouped bar fits at 1400 px (overflow menu on narrower widths), hover/checked/focus states are distinct, map header aligns with the toolbar, and the window title shows the top name.
