# Fix pass for review of commit `02d9084`

- **Date:** 2026-12-31
- **Review:** [commit_02d9084_code_review.md](commit_02d9084_code_review.md)
- **Status:** implemented and verified (full suite: 1,227 passed)

## Result

All Critical, High, and Medium findings were fixed with regression tests written first.
The low-risk Low items listed below were also fixed; sample-generator data changes and
repository-size policy were deferred to keep the committed 49 MB sample untouched.

### Critical

- **Multi-chunk `BoxIndex` corruption:** the CSR scatter now advances a per-bucket write
  cursor across chunks instead of rewriting from `starts`. Added `chunk=2` regression coverage
  in `tests/test_instances.py` and a brute-force query check in
  `sample_data/bench_layout_render.py` (`bench_index`).

### High

- **Stale highlight overlay after heat-map edits:** added installed/pending overlay config
  tracking, cleared/invalidated overlays when highlights change off Layout, and reconciled
  cached/current overlays on return to Layout. Added regression tests for clearing,
  replacing, and cached installation after heat-map edits.
- **Highlighted macros ignored the Macros layer filter:** macro highlight overlays now use
  `kind == "layout" and CLASS_MACRO in _visible_classes`, including after highlight edits
  while hidden.
- **Uncropped mip and base-raster vertical anchoring:** uncropped mip levels now anchor by
  their top edge (`y1 - height * pixel`); the base layout/heat `_pix_item` uses the same
  rule for ceil-padded rasters. Tests cover odd-height mip levels and a non-divisible extent.
- **Large offscreen overlay full conversion:** oversized levels now hide without conversion
  when the viewport does not intersect them; intersecting crops still render.

### Medium

- **HighlightPanel dedupe:** group keys now include canonical `match`; silent setters update
  dedupe baselines while `load_from()` restores previous keys so real changes still emit;
  same-colour row picks are no-ops. Added panel tests for all cases.
- **Lazy index token race:** `_on_index_ready()` guards the token, and `_IndexJob.run()` no
  longer writes the physical cache; installation happens in the guarded GUI callback.
- **Ancestor orientation:** leaves omitting `orient` now inherit a rotated/flipped ancestor
  frame; top-level un-oriented leaves remain unknown.
- **`set_visible_classes()` cleanup:** prunes hidden candidates/selection and stale focus,
  avoids duplicate detail/macro rebuilds, and only emits selection changes for actual
  Instance-mode selection edits. Tests cover candidates, focus, signals, and macro-item reuse.

### Low / cleanup

- Module label widgets are reused across pan/zoom refreshes; label geometry is cached by
  `(path, visible classes)`. `module_labels()` collision handling no longer leaves an
  ambiguous survivor after a peer is suppressed, and its unused `top_name` parameter is gone.
- Inspector breakdown counts integer cell codes and selected class arrays directly, reports
  table truncation at `_LIST_CAP`, and keeps **Copy path** disabled until a row is selectable.
- Search locate closes the modal dialog; instance lookup filters visibility before applying
  the limit and deduplicates selection/zoom code.
- Removed the unused `_selection_pending` flag, added the same-colour guard to
  `_pick_row_color()`, switched integer detail selections to `_in_sorted`, and removed the
  redundant `.copy()` in `_image_from_argb()`.

### Deferred

- Sample-generator data changes (block-instance default power attrs, horizontal L2 band
  margin) and repository-size/LFS policy: deferred because they require regenerating and
  recommitting the 49 MB sample. `STD_POOL` is used by tests and is not dead.
- Pre-existing left-tree column truncation and the screenshot-only `core_0` label placement
  observation remain outside this fix pass.

## Verification

- Targeted suites: `python -m pytest -q tests/test_instances.py tests/test_layout_overlay.py
  tests/test_layout_instances_gui.py tests/test_highlight.py tests/test_module_labels.py
  tests/test_gui_smoke.py` → 224 passed.
- Full suite: `python -m pytest -q` → 1,227 passed (1 pre-existing warning).
- `bench_index(1_200_000)` correctness assertion → passed on 1,199,025 boxes.
