# Code review: commit `02d9084`

- **Commit:** `02d9084` (`Add instance-level layout map, labels, and 10x CPU sample`)
- **Date:** 2026-12-31
- **Scope:** Static review of non-generated code, tests, docs, and the `CPU_CLUSTER` sample generator in `02d9084`, plus visual notes from the attached post-commit screenshot.
- **Status:** resolved (see [commit_02d9084_code_review_fixes.md](commit_02d9084_code_review_fixes.md))

---

## Critical

### 1. `BoxIndex.__init__` corrupts bucket entries when `len(geom) > chunk` (`500,000`)

- **Location:** [`vlsi_viewer/instances.py`](../../vlsi_viewer/instances.py) (lines 183–214)
- **Cause:** `items` is allocated with `np.empty(int(starts[-1]), dtype=np.int32)`, and the second `for start in range(0, n, chunk):` loop always scatters into `starts[ids_sorted] + (arange - group_first)` without advancing a per-bucket write cursor between chunks.
- **Impact:** On the new 1.68M-instance `CPU_CLUSTER` (4 chunks), any bucket touched by multiple chunks has earlier chunks' box indices overwritten and the tail of its CSR slice left as uninitialized `int32` heap garbage — causing silently dropped hits, bogus indices, or `IndexError` crashes during hover/click/drag/detail paint.
- **Test gap:** [`tests/test_instances.py`](../../tests/test_instances.py) only tests 4-box inputs, and [`sample_data/bench_layout_render.py`](../../sample_data/bench_layout_render.py) does not assert query correctness on `--large-index`.
- **Suggested fix:** Maintain `cursor = starts[:-1].copy()`, scatter relative to `cursor[ids_sorted]`, and increment `cursor` per bucket after each chunk. Add a multi-chunk unit test (e.g., `chunk=2`).

---

## High

### 2. Highlight changes made on a heat map show a stale overview overlay on return to Layout

- **Location:** [`vlsi_viewer/ui_layout.py`](../../vlsi_viewer/ui_layout.py) (lines 819–843, 1761–1774)
- **Cause:** When `self._kind != "layout"`, `_reapply_highlights()` increments `_shadow_token` and finishes without clearing `_overlay_item` / `_overlay_levels_present` or recording that the installed overlay is stale.
- **Impact:** Switching back to `"layout"` runs `refresh()`, which updates macro overlays and `CellDetailItem` to the new highlights, then `_refresh_overlay_visibility()` re-shows the old `_overlay_item` (including highlights cleared while on the heat map).
- **Suggested fix:** Track the token/config key of the currently installed overlay and trigger a cache lookup or worker request in `refresh()` when it does not match `_shadow_token` / `_overlay_config_key()`.

### 3. Hiding `Macros` in the Layers menu fails to hide highlighted macros

- **Location:** [`vlsi_viewer/ui_layout.py`](../../vlsi_viewer/ui_layout.py) (lines 891–906, 1619–1638)
- **Cause:** `_ensure_highlight_macro_items()` sets `item.setVisible(self._kind == "layout")` without checking `CLASS_MACRO in self._visible_classes`.
- **Impact:** In `set_visible_classes()`, `self.refresh()` hides `_highlight_macro_items`, and then `self._reapply_highlights()` resets `_macro_items_key = None` and immediately rebuilds them visible. Any highlight edit while Macros are hidden also brings them back.
- **Suggested fix:** Set `item.setVisible(self._kind == "layout" and CLASS_MACRO in self._visible_classes)`.

### 4. Uncropped `MipOverlayItem` mip levels misalign vertically on non-divisible / odd-padded rasters

- **Location:** [`vlsi_viewer/ui_layout_cells.py`](../../vlsi_viewer/ui_layout_cells.py) (lines 118–140)
- **Cause:** The cropped branch (line 130) places the top edge at `y1e - r1 * pixel`, whereas the uncropped branch (line 137) uses `self.setPos(x0e, y0e)` instead of `self.setPos(x0e, y1e - height * pixel)`.
- **Impact:** Whenever `height * pixel > y1e - y0e` (common at coarser mip levels because `_pool2_max` / `_pool2_coverage` pad odd heights upward), the overlay shifts by `height * pixel - (y1e - y0e)`. On `CPU_CLUSTER` (2400×1540 @ 0.3 µm/px), level 5 is `161 × 9.6 = 1545.6` → 5.6 µm shift; on small odd-height rasters it can shift substantially relative to the die.
- **Suggested fix:** Use `self.setPos(x0e, y1e - height * pixel)`. Note the same `setPos(QPointF(x0, y0))` pattern on `_pix_item` at [`vlsi_viewer/ui_layout.py`](../../vlsi_viewer/ui_layout.py) (line 1766).

### 5. Panning a large highlight overlay completely offscreen triggers a full-resolution conversion

- **Location:** [`vlsi_viewer/ui_layout_cells.py`](../../vlsi_viewer/ui_layout_cells.py) (lines 120–136)
- **Cause:** When `ids.size > OVERLAY_MAX_FULL_PIXELS` and `view_rect is None` (or `c1 <= c0` / `r1 <= r0`), `update_level()` falls through to line 136 and converts the entire uncropped level to ARGB.
- **Impact:** On a 90M-px raster, converting the full level allocates ~360 MB ARGB plus `.copy()` and `.mirrored()` (>1 GB spike) to render nothing visible.
- **Suggested fix:** When `ids.size > OVERLAY_MAX_FULL_PIXELS` and the viewport does not intersect the array, call `self.hide()` and `return`.

---

## Medium

### 6. `HighlightPanel` deduplication can silently drop real updates

- **Location:** [`vlsi_viewer/ui_highlight.py`](../../vlsi_viewer/ui_highlight.py) (lines 350–361, 450–517, 555–567)
- **Issues:**
  - `_groups_key()` hashes only `(name, rgba)` and omits `row.group.match`. Editing a checked group's predicate while keeping its name and color causes `set_group_defs()` → `_commit_groups()` to suppress `groups_changed`, leaving `LayoutView` highlighting the old predicate.
  - `set_highlights()` and `set_group_highlights()` do not update `_last_emitted_key` / `_last_groups_key`, so a later `load_from()`, `highlight_path()`, or `dehighlight_all()` matching the pre-setter key is suppressed.
- **Suggested fix:** Include canonical `match` in `_groups_key()` and update the last-emitted keys inside both programmatic setters.

### 7. Stale-result race on lazy `BoxIndex` loading

- **Location:** [`vlsi_viewer/ui_layout.py`](../../vlsi_viewer/ui_layout.py) (lines 1206–1210), [`vlsi_viewer/model.py`](../../vlsi_viewer/model.py) (lines 375–389)
- **Issues:**
  - `_on_index_ready(self, token, index)` ignores `token` (never checks `self._detail_index_token`).
  - `_IndexJob.run()` assigns `self._physical._box_index = index` before checking `self._owner.is_current(self._token)`.
- **Suggested fix:** Guard `_on_index_ready()` with `token == self._detail_index_token`, and check `is_current(self._token)` before assigning `_box_index` (or assign it on the GUI thread).

### 8. Ancestor block orientation is lost when a leaf omits `orient`

- **Location:** [`vlsi_viewer/physical.py`](../../vlsi_viewer/physical.py) (lines 759–761)
- **Cause:** `ORIENT_CODE[compose_orientation(frame_orient, orient)] if raw_orient else ORIENT_UNKNOWN` records `ORIENT_UNKNOWN` (`None`) even inside a rotated/flipped ancestor (e.g., `core_1` with `orient="W"`).
- **Suggested fix:** Use `if raw_orient or frame_orient != "N" else ORIENT_UNKNOWN` so top-level `"N"` leaves without explicit `orient` stay `None`.

### 9. Redundant work and stale state in `set_visible_classes()`

- **Location:** [`vlsi_viewer/ui_layout.py`](../../vlsi_viewer/ui_layout.py) (lines 1619–1638)
- **Issues:**
  - Calls `_sync_detail_layers()`, then `refresh()` (builds macro items and syncs detail again), then `_apply_instance_selection()` (emits `instance_selection_changed` even in Region mode or when nothing changed), then `_reapply_highlights()` (clears `_macro_items_key`, rebuilds macro items a second time, syncs detail a third time).
  - Does not filter/clear `_candidates` (double-clicking a stale candidate row selects and zooms to a hidden instance) or clear `_focus_item` if hiding a layer empties the selection.

---

## Low / Performance & Cleanup

- **Label overlay churn during pan/zoom** ([`vlsi_viewer/ui_module_labels.py`](../../vlsi_viewer/ui_module_labels.py) lines 52–94; [`vlsi_viewer/ui_layout.py`](../../vlsi_viewer/ui_layout.py) line 1181): `_on_transform_changed` calls `_refresh_labels()` on every wheel/drag event, destroying/recreating all `QLabel`s and re-parsing QSS across the font step-down loop. `_refresh_label_bboxes()` also scans full hierarchy slices (up to 1.68M+ boxes) synchronously on the GUI thread.
- **`module_labels()` edge case & dead parameter** ([`vlsi_viewer/module_labels.py`](../../vlsi_viewer/module_labels.py) lines 51, 110–123): `top_name` is unused. When one colliding path hits full length and is suppressed while the other can still grow, the survivor stays alone on the next iteration and keeps the colliding short label.
- **Inspector perf & UX** ([`vlsi_viewer/ui_instance.py`](../../vlsi_viewer/ui_instance.py) lines 152–170, 264–278; [`vlsi_viewer/ui_search.py`](../../vlsi_viewer/ui_search.py) lines 535–545):
  - `_breakdown()` runs `np.unique` on `dtype=object` cell-name strings instead of `int32` `codes`, and calls `class_masks()` (allocating 3 full-size bool masks) on every selection update.
  - Multi-selection truncates the table at `_LIST_CAP = 2000` with no indicator, and **Copy path** stays enabled as a silent no-op when no row is selected.
  - `SearchDialog._locate_selected()` emits `locate_requested` while keeping the modal dialog open over the layout.
- **Redundant `.copy()` in `_image_from_argb`** ([`vlsi_viewer/ui_layout_cells.py`](../../vlsi_viewer/ui_layout_cells.py) lines 38–39): `.mirrored(False, True)` already returns a copy.
- **`locate_instance_text()` limit-before-filter & duplication** ([`vlsi_viewer/ui_layout.py`](../../vlsi_viewer/ui_layout.py) lines 1565–1600): applies `limit` before `vis`, so if the first 256 prefix matches are hidden it wrongly reports no visible matches; lines 1584–1589 duplicate 1592–1597.
- **Minor leftovers:**
  - `_selection_pending` ([`vlsi_viewer/ui_layout.py`](../../vlsi_viewer/ui_layout.py) line 1433) is never reset to `False` in `_on_selection_overlay_ready()`.
  - `_pick_row_color()` ([`vlsi_viewer/ui_highlight.py`](../../vlsi_viewer/ui_highlight.py) line 322) lacks the same-color early return added to `_pick_group_color()`.
  - `CellDetailItem._layer_colors()` ([`vlsi_viewer/ui_layout_cells.py`](../../vlsi_viewer/ui_layout_cells.py) line 226) uses `np.isin` despite `_in_sorted` existing in the same file (only hit if an integer array is passed directly).
- **Sample generator & repo size** ([`sample_data/physical/generate_physical.py`](../../sample_data/physical/generate_physical.py) lines 132–165, 318, 391, 463):
  - `STD_POOL`, `MEAN_STD_W`, and `rng` in `main()` are unused; `composite_block()` calls `_attrs(child, rng)`, assigning default `leakage_power`/`dynamic_power` onto block instances.
  - `x0 = (width - 12 * L2_W) / 2.0` evaluates to `0.0`, placing the horizontal L2 band flush into the 20 µm left/right die margins.
  - The 25 committed JSON files under `sample_data/physical/` (24 block files plus `cell_info.json`) total **49.0 MB** (~2.08M added lines in git history).

---

## Observations from screenshot

- **`core_0` label pill placement:** `core_0`'s centroid falls inside `ooo`; because `ooo` is placed first and `core_0` tries `(0, -dy)` next, the `core_0` pill floats in the empty band between `ifu` and `ooo` (unused top rows of `OOO`), while `core_0`'s red color is fully covered by its highlighted children. `lsu` has no pill because its projected width is below `_LABEL_MIN_BOX_W` (64 px).
- **Horizontal L2 band:** touches the outer left/right die borders, matching `x0 = 0.0` in `generate_physical.py`.
- **Left tree truncation (pre-existing):** with the right dock open, columns such as `Area`, `Count`, and `Density%` are left-truncated (`...305.20`, `...57,884`, `...0.16%`, `...0.00%`, `...9.95%`), which reads misleadingly at a glance.

---

## Verification notes

- `python -m pytest ...` could not run in the review sandbox because importing `numpy` failed with `OSError: [WinError 1114]` (DLL initialization failure).
- Findings are based on static inspection of `git diff HEAD~1 HEAD` and the full new/modified modules, plus pure-Python checks confirming:
  - `vlsi_viewer/instances.py` line 137 and `vlsi_viewer/physical.py` line 158 both use `"\uffff"` as the `searchsorted` sentinel.
  - `sample_data/physical/*.json` contains 25 files (24 block files listed in `block_files.txt` plus `cell_info.json`) totaling 49.0 MB.
