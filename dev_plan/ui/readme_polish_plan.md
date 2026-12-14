# README Polish — Plan / As-built

Status: current (documentation-only task).

## Goal

Make README.md accurate, easier to scan, shorter, and more attractive at the top while
preserving the existing anchors used by the hero image links and external references
(`#usage`, `#physical-layout-mode`, `#metal-density-mode`, `#input-format`,
`#eda-input-formats`, `#metrics`, `#hierarchy-contours--density`, `#architecture`,
`#testing`, `#requirements--install`, `#quick-start`).

## Changes

- Restructured README: hero title/value proposition + three screenshot links +
  compact Highlights; Requirements & install; merged Quick start (all five shortcuts
  in a table, accurate "what gets written" note); bulleted Contents; condensed
  Features; Usage with four subcommands, flag table and condensed metal db/`--jobs`
  notes; Input format and EDA input formats tables; condensed Metrics summary linking
  docs/metrics.md; Physical layout mode with Selected region tree, Contours & density,
  Ruler and Highlight subsections; Metal density mode; updated Architecture table;
  updated Testing section.
- Accuracy fixes applied from the fact-check:
  - disk writes: JSON pickle cache under `.vlsi_cache/`, `--out`, `--dump-db`,
    `--profile`; def/verilog in-memory runs write only with `--out`; cache flags only
    affect `json`.
  - four subcommands (`json`, `verilog`, `def`, `metal`) consistently; `.gz` applies to
    LEF/DEF/Verilog, not JSON.
  - heat-map default ranges `0 – max` (autoscale, `0–1` fallback when max is 0).
  - physical-only wording (cell density counts them; ULVT/leakage/dynamic/B-I exclude;
    pin density walks all placed instances with pins; absent from tree/contours/Density%).
  - selected-region tree has no Density% column; follows the active metric group.
  - `--min-layer`/`--max-layer` are 1-based positions in the tech-LEF routing stack.
  - physical grids are also built before the window; contours/Density% and region
    building are lazy/background.
  - macro fallback wording (bottom N of whole stack; does not shift upward onto M5+).
  - Layout-map macros are aquamarine; boundary example is valid JSON arrays.
  - documented `--compare_top`, Ruler tool (`K`, Manhattan/Euclidean/Circle, Esc clears
    rulers first), fixed quickstart `def` flags, `--verbose` scope, metal sample size
    (~81k placed instances), `power_overrides`, double-click search jump, contour pixel
    formulas/grid context, `bit count` label, `--jobs` giant-statement caveat, 45° shape
    wording, highlight misspelled-path/colour-input behaviour.
  - gradient wording reconciled: ratio columns have no V1/V2 gradient, all Diff `ΔX%`
    columns use `[-0.5, 0.5]`; multi-root ratio behaviour documented.
  - refreshed Architecture table (added metal/region/ruler/parallel/raster/assembly/etc.
    and corrected `utils.py` location) and Testing section (fixtures, current coverage,
    ~75 s serial, 959 tests).
- `docs/metrics.md`: multi-root ratio wording and ratio/diff gradient wording aligned
  with README and `model.diff_columns`.
- No code changes. Non-README code mismatches noted in review (pin density counts
  physical-only instances with pins; metal layer panel shows names not row numbers) are
  documented as current behaviour and left as possible follow-ups.

## Verification

- Link/anchor/path check script over README and docs/metrics.md; code fences/tables
  inspected.
- Full test suite run after edits (no code changes) to confirm quoted count/time.
- Screenshots left as-is (existing files verified present).
