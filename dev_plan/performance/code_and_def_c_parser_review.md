# Comprehensive Code Review & DEF C Parser Deep-Dive

Recorded for future triage and decision-making. No source code changes were made as part of
this review.

- **Initial project review date:** 2026-12-16 (baseline `python -m pytest -q`: **963 passed** in 81.48 s)
- **DEF C parser follow-up review date:** 2026-12-27 (covers working tree on top of `8f5a3b1`, including `vlsi_viewer/parsers/DEF/_def_parser_c.c`, `cparser.py`, `parser_log.py`, `deploy_def_c_ext.py`, and integration diffs in `metal.py`, `parallel.py`, `convert.py`, `routing.py`)

---

## Part A — General Project Code Review

### A.1 Bug Fixes

#### High-Impact / Crash Bugs

1. **`MetalPanel` crashes with `KeyError` when any routing layer is unusable**
   - **Location:** `vlsi_viewer/ui_metal.py:164-183`, `current_kind` (`224-234`)
   - **Cause:** `check.stateChanged.connect(self._on_layers)` is wired before `if not layer.usable: check.setChecked(False)` and before `self._boxes[layer.name] = (check, value)`. Toggling to `False` synchronously emits `stateChanged` → `_apply_kind()` → `current_kind()`, indexing missing keys in `self._boxes`.
   - **Fix:** Set initial checked/enabled state and populate `self._boxes` before connecting `stateChanged`, or wrap the loop in `self._syncing = True/False`.

2. **`PhysicalData._slice_for` leaks sibling hierarchies containing `-`, `.`, `$`, `#`, or spaces**
   - **Location:** `vlsi_viewer/physical.py:138-150`
   - **Cause:** `_slice_for(path)` slices between `searchsorted(path)` and `searchsorted(path + "/\uffff")`. Since `'/'` is ASCII `47`, characters `< 47` (`'-'`=45, `'.'`=46, `' '`=32, `'$'`=36) sort between `path` and `path + "/\uffff"`. Querying `TOP/cpu` includes `TOP/cpu-0/...` and `TOP/cpu.1/...` in `boxes_for`, `density_for`, `contour_for`, `RegionData.stats`, and highlight overlays.
   - **Fix:** Start descendant slices at `searchsorted(self._leaf_paths, path + "/", side="left")` (check exact `path` only if leaf queries are supported).

3. **`_flatten` crashes with `ValueError` on empty / all-missing / all-physical-only designs**
   - **Location:** `vlsi_viewer/metrics.py:313-326`
   - **Cause:** When `nodes` is empty, `depth.max()` is `NaN` and `int(depth.max())` raises `ValueError: cannot convert float NaN to integer`.
   - **Fix:** Guard `if len(agg):` before the depth loop and create empty `depth` with `dtype="int64"`.

4. **`TlefParser.__skipTo` double-prepends `END`, dropping all layers after `VIA` / `VIARULE`**
   - **Location:** `vlsi_viewer/parsers/LEF/lefParser.py:46-69`
   - **Cause:** Lines 47 and 49 pass `f'END {name}'` into `__skipTo(..., raw=False)`, which searches for `^\s*END\s+END\ <name>`, skipping to EOF and discarding subsequent `LAYER` blocks.
   - **Fix:** Pass the bare name (without `END `) to `__skipTo`.

5. **`TlefParser.__readProperty` skips unquoted single-line properties and mis-handles quoted `;`**
   - **Location:** `vlsi_viewer/parsers/LEF/lefParser.py:177-198`
   - **Cause:** `re_property_one_line` returns before calling `__applyProperty`, ignoring unquoted single-line `LEF58_REGION` / `LEF58_TYPE`. Also `text.count('"') % 2 == 0 and ';' in text` stops early if an earlier line contained `;` before quotes balanced.
   - **Fix:** Call `__applyProperty` on one-line properties and check `;` outside quotes.

6. **`LefParser` bounds, substring-match, and regex defects**
   - **Location:** `vlsi_viewer/parsers/LEF/lefParser.py:275-394`, `vlsi_viewer/parsers/LEF/compiledRe.py:15-30, 53`
   - **Causes:**
     - Pin loop (`while pin_end not in lef_lines[cursor]:`, line 298) lacks a `cursor < self.lines_len` guard (`IndexError` on missing `END`), and substring `in` closes pin `P` on `END PORT` or macro `A` on `END AND2`.
     - `__readObstructions` (line 373) checks `cursor < self.lines_len - 1`, skipping the final line.
     - `MACRO_START` (`[0-9a-zA-Z_]+`) truncates names with `-`, `.`, `$`; `PIN_START`/`RECT` require single spaces and are unanchored.
     - `TlefParser` has no skip rule for `NONDEFAULTRULE` (and `re_layer_name` captures `;` on `LAYER M1;`), overwriting real routing `LefLayer` entries.
   - **Fix:** Anchor line-start regexes with `^\s*`, use `\s+`, allow `[^\s;]+` in names, match `^\s*END\s+{re.escape(name)}\b` with bounds checks, and skip `NONDEFAULTRULE` blocks in `TlefParser`.

7. **Verilog parser token gluing, missing comment stripping, and cyclic recursion**
   - **Location:** `vlsi_viewer/parsers/verilog/verilogParser.py:26-57`, `compileRe.py:6-38`, `module.py:24-38`, `instExtract.py:47-58`, `verilogWriter.py:16-28`
   - **Causes:** `.replace('\n', '')` glues tokens across newlines and leaves `\r`/comments; `re_module` lacks `\b`; `re_module_name`/`re_module_declare` fail on `module top(a);`, `module top;`, or `#(...)`; `re_net_declare` is unanchored; `__NAME__` excludes escaped identifiers; `__deriveInsts` has no cycle guard (`RecursionError`); `VerilogWriter.write` unconditionally slices `self.outputs[-1][:-1]` (corrupts 0-port modules) and `saveNetlist` omits trailing `\n`.
   - **Fix:** Strip comments and collapse `\s+` to `' '`; add `\b`, optional `#(...)`/`(...)`, escaped-identifier support, and a `visiting` set in `__deriveInsts`.

8. **Self-intersecting `+ POLYGON` crashes `ShapeStream._add_polygon`**
   - **Location:** `vlsi_viewer/parsers/routing.py` (`ShapeStream._add_polygon`)
   - **Cause:** `shape.buffer(0)` can return a `MultiPolygon` or `GeometryCollection`, causing `shape.exterior.coords` to raise `AttributeError`.
   - **Fix:** Iterate `shape.geoms` when `hasattr(shape, "geoms")` and emit each `Polygon` part with `area > 0`.

#### Correctness, Geometry, & Edge-Case Bugs

9. **DEF pure-Python parser grammar, ordering, encoding, and handle leaks**
   - **Location:** `vlsi_viewer/parsers/DEF/defParser.py`, `compiledRe.py`, `defBlockage.py`
   - **Issues:**
     - `self.def_file.endswith('.gz')` fails on `pathlib.Path`; plain `open()` omits `encoding='utf-8'`; `self.fh` is not closed in `try/finally` if `__parsingStart()` raises.
     - `__parsingStart` uses `line.startswith(mtype)` (misses indented sections, false-matches `DESIGN_*`) and returns early at `last_type` (skips `SPECIALNETS` if ordered after `NETS`).
     - `re_design`/`re_db_unit` require space before `;` and crash on `DESIGN top;`/`UNITS DISTANCE MICRONS 2000;`; `re_track` rejects negative offsets.
     - Component parsing drops multi-line components, misses `+ SOURCE DIST` after `+ PLACED`, and crashes (`int(None)`) when `PLACED` lacks inner spaces in `(x y)`.
     - `__extractPins` joins lines without space, calls `_addPin` before `;`, and can overrun `END PINS`; `__extractBlockages` drops clauses between `LAYER` and `RECT`/`POLYGON`; `DefBlockage` crashes if `< 2` points match.
     - `__read_statement` drops trailing text after `;` on the same line.
     - `NAME`/`WIRE_LAYER` omit `.`, `-`, `$` (net collisions like `clk.1`/`clk.2`).
     - `re_special_wiring_form` makes prefix optional even for `LAYER_WITH_WIDTH`; `re_wire_token` parses integers after `MASK`/`DO..BY..STEP` as bogus vias; `via_orient` lacks `\b`; `if layer:` under `if via_name:` (`defParser.py:758`) is dead code.

10. **Special-wire asymmetric extensions and single-point `PATH` classification**
    - **Location:** `vlsi_viewer/parsers/routing.py` (`_add_special`, `_add_box`)
    - **Cause:** Applies `max(e0, e1)` symmetrically to both ends instead of `e0` at `(x0, y0)` and `e1` at `(x1, y1)`; single-point `DefSWire` with `width > 0` is misclassified as `jog` (V layer) or `degenerate` (H layer) instead of a via.

11. **`ShapeStream.add_batch` skips `_count`/flush and drops counters**
    - **Location:** `vlsi_viewer/parsers/routing.py` (`ShapeStream.add_batch`)
    - **Cause:** Does not update `_count`/auto-flush or `n_emitted`/`by_layer` for `"rects"`/`"polygons"` (while `flush()` increments `n_emitted` for `"diagonals"`).

12. **`_NAME_FLAGS` case-sensitivity/anchoring and 64 KB `_read_head` limit**
    - **Location:** `vlsi_viewer/parsers/convert.py:41-46, 112-114, 290-303`
    - **Cause:** `_NAME_FLAGS` matches `name` instead of `upper` and lacks grouping (`r"^BUF|CKBD"` only anchors `BUF`). `_read_head` inspects only 64 KiB, risking false `UNITS` warnings and missed wrapped-component checks.

13. **`is_physical_only` macro inconsistency between tree and region selection**
    - **Location:** `vlsi_viewer/metrics.py:255` vs `vlsi_viewer/region.py:99`
    - **Cause:** `_flatten` counts physical-only macros in `macros`, whereas `RegionData` excludes all `is_physical_only` instances.

14. **`metal.py` & `parallel.py` edge cases**
    - **Location:** `vlsi_viewer/metal.py:1277-1296`, `vlsi_viewer/parallel.py:444, 488-491, 532`
    - **Causes:**
      - `metal.py` (`jobs == 1`): non-`Cancelled` exception leaves `writer` (`SectionWriter`) open and `.part0` orphaned.
      - `parallel.py:444`: `line.split()[1] == "DESIGN"` raises `IndexError` on `"END   \n"`.
      - `parallel.py`: `scan_work_units` decodes UTF-8 while `Reader._open` uses platform default encoding.
      - `parallel.py:532`: unpacked `.gz` temp file uses basename only (collides across directories when `RANGE_WORK_UNITS` is enabled).

15. **GUI teardown, typo, and root-import coupling**
    - **Location:** `vlsi_viewer/ui_main.py:137-143`, `vlsi_viewer/ui_layout.py:150-154`, `vlsi_viewer/genericView.py:9, 179`, `vlsi_viewer/coordinateProcess.py:8`
    - **Causes:** No `closeEvent` invalidating/`waitForDone()` on the four `QThreadPool`s (`_density`, `_region_worker`, `_contour_worker`, `_shadow_worker`); `genericView.py:179` typo `disconncet` (not caught by `except (TypeError, RuntimeError):`); `genericView.py` and `coordinateProcess.py` import `from utils import Print` from the repo root.

### A.2 Performance Improvements

1. **Vectorize `build_physical` leaf geometry walk** (`vlsi_viewer/physical.py:649-704`): replace per-leaf `df.itertuples()` with per-block/per-orientation NumPy ops matching `_pin_density`.
2. **Pre-filter `HierarchyAssembler._child_frames`** (`vlsi_viewer/assembly.py:228-241`): use `isin(known)` / `~isin(self.cells.index)` instead of `itertuples()` over all leaf cells.
3. **Avoid per-form slicing, per-line `time.time()`, and binary-line `.decode()` in `DefParser`** (`vlsi_viewer/parsers/DEF/defParser.py:740, 814, 831, 934-936, 962-966`).
4. **Stream giant power nets incrementally when `sink` is set** (`defParser.py:464-503, 724-794`; replace `sorted((a, b))` in `routing.py:_add_box`).
5. **Remove redundant UCS-4 `dtype=str` copies and double string scans in `metrics.py`** (`metrics.py:209-211, 239-294`).
6. **Bound `layout_map._rasterize_window` peak memory** (`vlsi_viewer/layout_map.py:35-91`): `int64` `acc` + four `bincount` temporaries can exceed 4 GB at `SHADOW_MAX_SIDE = 16384`; use `int32` or strip-tiling.
7. **Bound unmatched/diagnostic sample lists in `convert.fill_instances`** (`vlsi_viewer/parsers/convert.py:590-677`): avoid storing/sorting millions of dropped-filler keys just to log 3 examples; drop `_read_head` re-open.
8. **Eliminate quadratic `+=` string loops in `DefParser.__extractPins` / `TlefParser.__readProperty` and triple full-file string copies in `VerilogParser`**.
9. **Debounce/disable keyboard tracking on spinboxes, avoid root-walk restore per expanded node, and skip `bar_series` in search** (`ui_main.py:203, 483-493`; `ui_layout.py:190, 197`; `ui_tree.py:264-265`).
10. **Stream `Reader._range_lines`** (`vlsi_viewer/parallel.py:476-486`): replace `io.BytesIO(handle.read(end - start))` with a bounded-read wrapper.

---

## Part B — DEF C Parser Deep-Dive Review

Scope: `vlsi_viewer/parsers/DEF/_def_parser_c.c` (2,976 lines), `vlsi_viewer/parsers/DEF/cparser.py` (499 lines), `vlsi_viewer/parsers/parser_log.py` (130 lines), `deploy_def_c_ext.py` (259 lines), and integration changes in `vlsi_viewer/metal.py`, `vlsi_viewer/parallel.py`, `vlsi_viewer/parsers/convert.py`, and `vlsi_viewer/parsers/routing.py`.

Note: Deliberate baseline-parity behaviors documented in `def_c_parser_multiline_diearea_plan.md` (e.g., multiline `DIEAREA` matching `re_pt` past `;`, `lines_mode` treating `""` as EOF, ASCII-only fast path with safe fallback) are **not** flagged as bugs below.

### B.1 Bug Fixes, UB, & Safety Issues

#### C Extension (`vlsi_viewer/parsers/DEF/_def_parser_c.c`)

1. **Integer overflow check is off by 10× (plus `INT64_MIN` UB)**
   - **Location:** `_def_parser_c.c:130, 133-134, 142` (`parse_int_slice`, `parse_uint_slice`)
   - **Cause:** `922337203685477580ULL` is *already* `INT64_MAX / 10`. Dividing it by `10U` again caps parsing at `~9.22e17` (17 full digits instead of 19). In addition, when `neg == 1` and `v == 9223372036854775808ULL`, `-(int64_t)v` invokes signed-conversion UB.
   - **Fix:** Check `v > 922337203685477580ULL || (v == 922337203685477580ULL && d > (neg ? 8U : 7U))`, and special-case `INT64_MIN` cleanly without casting `> INT64_MAX` to `int64_t`.

2. **Undefined behavior in `parse_ndr_statement` float-to-int range check**
   - **Location:** `_def_parser_c.c:2098-2102`
   - **Cause:** `if (dv == (double)(long long)dv && dv >= -9e18 && dv <= 9e18)` casts `dv` to `long long` *before* checking whether `dv` is within `[-9e18, 9e18]`. Values such as `1e25` trigger C UB before the bounds check runs.
   - **Fix:** Reorder to `if (isfinite(dv) && dv >= -9e18 && dv <= 9e18 && dv == (double)(long long)dv)`.

3. **Heap buffer over-read risk when `snprintf` truncates in `nb_emit_regular`**
   - **Location:** `_def_parser_c.c:1370-1380`
   - **Cause:** `nw = snprintf(tmp, cap, ...)` returns the *would-be* length on truncation (`nw >= (int)cap`), and `mk_str(tmp, (size_t)nw)` reads past `tmp`'s allocation. Also `size_t` lengths are cast to `(int)` without bounding.
   - **Fix:** Clamp length to `(size_t)nw < cap ? (size_t)nw : cap - 1` (or retry with `malloc((size_t)nw + 1)`).

4. **Silent OOM drop in `vias_setdefault`**
   - **Location:** `_def_parser_c.c:710-713`
   - **Cause:** `vias_setdefault` returns `void` and ignores the `-1` return value of `tokvec_via`, silently losing via annotations on allocation failure.
   - **Fix:** Return `int` and propagate `-1` up through `scan_tail` into `pymem(c)`.

5. **Potential `size_t` wraparound in `buf_reserve`**
   - **Location:** `_def_parser_c.c:157-166`
   - **Cause:** `b->len + extra + 1 <= b->cap` and `cap *= 2` do not guard against `size_t` overflow on extreme allocations.
   - **Fix:** Check `extra > SIZE_MAX - b->len - 1` and cap doubling with `cap > SIZE_MAX / 2 ? required : cap * 2`.

6. **Stale cached `line_total` in `lines_mode` if a callback mutates the list**
   - **Location:** `_def_parser_c.c:396-405, 2776`
   - **Cause:** `c.line_total` is cached once before parsing; if a `puts`/`heartbeat`/sink callback shrinks a passed `list`, `PyList_GET_ITEM(c->line_seq, c->line_pos)` reads out of bounds.
   - **Fix:** Check `PyList_GET_SIZE(c->line_seq)` (or reject mutation) before `PyList_GET_ITEM`.

7. **Signed `int64_t` subtraction UB in `parse_diearea_line` width/height**
   - **Location:** `_def_parser_c.c:1878`
   - **Cause:** `c->width = maxx - minx; c->height = maxy - miny;` can overflow signed `int64_t` for extreme negative-to-positive spans.
   - **Fix:** Compute span with `uint64_t` / fall back to `unsup` or Python `PyLong` if out of `int64_t` range.

8. **Trailing `\t` missed in `parse_component_canonical`**
   - **Location:** `_def_parser_c.c:2192-2195`
   - **Cause:** `for (size_t i = p; i + 1 < n; i++)` never inspects `s[n - 1]` for `'\t'`.
   - **Fix:** Check `s[i] == '\t'` over `i < n` (and double-space over `i + 1 < n`).

#### Python Facade, Logging, & Deploy Script

9. **Plain-file `_chunks_for` omits `encoding="utf-8"`**
   - **Location:** `vlsi_viewer/parsers/DEF/cparser.py:112-135`
   - **Cause:** `.gz` explicitly uses UTF-8 incremental decoding, while plain files use `open(def_file)` (platform locale encoding, e.g. `cp1252`/GBK on Windows). A UTF-8 file with a non-ASCII byte can fail with `UnicodeDecodeError` instead of cleanly raising `UnsupportedDef("non-ascii DEF")` and falling back.
   - **Fix:** Specify `encoding="utf-8"` (matching `.gz`), or read/decode consistently with `DefParser` once `DefParser` is also updated to UTF-8.

10. **Parallel worker logs cumulative `cparser.get_stats()` instead of per-task delta**
    - **Location:** `vlsi_viewer/parallel.py:861-867`
    - **Cause:** `_worker` calls `parser_stats_delta({}, _cparser.get_stats())` without snapshotting `stats_before` at worker entry (unlike `metal.py:863`). In a reused `ProcessPoolExecutor` across multiple blocks (or under `fork`), workers report cumulative counts from prior tasks/parent.
    - **Fix:** Snapshot `stats_before = _cparser.get_stats()` at the start of `_worker` and pass it to `parser_stats_delta(stats_before, _cparser.get_stats())`.

11. **`log_parser_outcome` reports `effective=c` when zero DEFs were parsed**
    - **Location:** `vlsi_viewer/parsers/parser_log.py:121-129`
    - **Cause:** When all blocks come from `--db` (`c_parses=0, fallbacks=0`), `effective = PARSER_FALLBACK if fallbacks else PARSER_C` logs `effective=c (c_parses=0, fallbacks=0)`.
    - **Fix:** Consider logging `effective=none (cached/db)` or noting no DEF was parsed when `c_parses == 0 and fallbacks == 0`.

12. **`deploy_def_c_ext.py` uses `shlex.split(..., posix=True)` on Windows**
    - **Location:** `deploy_def_c_ext.py:159`
    - **Cause:** `posix=True` strips backslashes from Windows paths (e.g. `--cc "C:\tools\zig\zig.exe cc"`).
    - **Fix:** Use `posix=(os.name != "nt")` and strip surrounding quotes if needed (also remove the identical `if os.name == "nt": / else:` branch in `_build_with_distutils` lines 115-129).

13. **Fallback cost / global `STATS` thread-safety note**
    - **Location:** `vlsi_viewer/parsers/DEF/cparser.py:30, 244-292`
    - **Note:** On a late `UnsupportedDef` after emitting callbacks (e.g., one non-ASCII byte near the end of a multi-GB DEF), the prefix-skipping fallback is *correct* (no duplicates) but re-parses the entire file in pure Python from byte 0. Also `STATS` has no lock if `CDefParser` is ever invoked concurrently from multiple threads in one process.

### B.2 Performance Improvements (DEF C Parser)

1. **Fix `O(points * vias)` quadratic lookup in `via_get`** (`_def_parser_c.c:823-829, 1305, 1387`)
   - `via_get(&nb.tv, i)` linearly scans `tv->vias` from index `0` for every segment `i`. On a long path with many vias, pass/advance a monotonic cursor `size_t via_pos = 0;` to make it `O(points + vias)`.

2. **Speed up `find_next_form` hot scan** (`_def_parser_c.c:1138-1148`)
   - Currently runs `parse_prefix_at` → `match_special_prefix` → `parse_wire_layer` / `WIRE_KEYWORDS` `strlen` loop at every character of every wiring tail, including coordinate digits and whitespace. Skip straight to `'+'` / alpha / `'_'`, precompute keyword lengths once (remove `strlen` inside inner loops), and check the trailing digit before testing `WIRE_KEYWORDS`.

3. **Remove redundant passes in `parse_net_statement` and `scan_tail`**
   - `_def_parser_c.c:1407, 1585`: reuse `first_fi` from `find_next_form` instead of re-parsing the first form.
   - `_def_parser_c.c:719-728`: `scan_tail` pre-scans every tail for non-ASCII, digit runs, and glued `*`, duplicating work already checked during chunk ingest (`PyUnicode_IS_ASCII`) and `Scan`. Fold digit-run and glued-`*` checks into the single scan pass.
   - `_def_parser_c.c:94-102, 1533, 1556`: replace naive byte-loop `contains()` with `strstr` (buffers are NUL-terminated) so libc SIMD handles `"USE"` / `"NONDEFAULTRULE"` checks on multi-GB statements.

4. **Eliminate per-line `memcpy` into `c->linebuf`** (`_def_parser_c.c:368-386, 418-428`)
   - In streaming mode, return direct slices into `c->inbuf` (compacting only before `fetch_chunk`). In `lines_mode`, point `Line.p` directly at `PyUnicode_AsUTF8AndSize` (valid while `c->line_seq` retains the string).

5. **Throttle `time(NULL)` in `read_line`** (`_def_parser_c.c:308, 391`)
   - Gate `now_seconds()` behind `(c->line_count & 4095) == 0` instead of calling it on every line (285M+ lines on chip-level DEFs).

6. **Replace byte-by-byte `buf_append_char` in `extract_pins` and `extract_blockages`** (`_def_parser_c.c:2581-2585, 2656-2660`)
   - Copy contiguous spans between `'\n'` bytes with `memchr` + `buf_append` rather than reserving and NUL-terminating one byte at a time.

7. **Combine `parse_component_canonical` pre-scan and tokenization; precompute enum lengths** (`_def_parser_c.c:83-89, 2192-2206`)
   - Avoid scanning every component line twice for `"  "`/`"\t"` vs tokenization, and avoid repeated `strlen()` in `in_list`.

8. **Cache/intern repeated `via` names and `taper_rule` strings in `make_wire` / `make_swire`** (`_def_parser_c.c:512-557`)
   - Reuse recent `PyObject *` strings (just as `lay`, `rule`, `width_obj`, and `shape_obj` are already reused per form).

9. **Stream giant power-net batches incrementally when `net_sink` is set** (`_def_parser_c.c:1298-1315, 1675-1708`)
   - Avoid buffering an entire 58M-line power net as a multi-GB contiguous `Buf` plus tens of millions of live `DefSWire` Python objects before calling `net_sink`.

10. **Remaining cross-layer C-mode bottlenecks (larger architectural items)**
    - `cparser.py:112-135` (`_chunks_for`): feeding raw `bytes` chunks directly to C avoids Python UTF-8 decode → C UTF-8 re-read round-trips.
    - `parallel.py`: accelerating `Reader`'s Python statement scan (~211 s/worker on real designs) and splitting giant power-net statements remain the biggest `--jobs` wall-clock levers.
    - `routing.py` (`ShapeStream`): a narrow packed-rectangle `bytes`/buffer batch interface from C would bypass per-segment Python `DefWire`/`DefSWire` construction altogether if real-design profiling shows `ShapeStream` dominating after the existing Python fast path.

---

## Part C — Suggested Priority Order for Future Decisions

| Priority | Item | Category | Effort | Impact |
|---|---|---|---|---|
| **P0** | `MetalPanel` `KeyError` on unusable layer (`ui_metal.py`) | Bug | Small | Prevents GUI crash |
| **P0** | `PhysicalData._slice_for` delimiter bug (`physical.py`) | Bug | Small | Fixes silent data corruption for `-`/`.` hierarchy names |
| **P0** | `_flatten` crash on empty/all-missing design (`metrics.py`) | Bug | Small | Prevents crash |
| **P0** | `TlefParser.__skipTo` double-`END` + `__readProperty` (`lefParser.py`) | Bug | Small | Prevents silently dropped routing layers |
| **P0** | `_def_parser_c.c` UB fixes: `parse_ndr_statement` cast order, `snprintf` clamp, `parse_int_slice` 10× cap, `vias_setdefault` OOM check | Bug / Safety | Small | Eliminates C UB & silent errors |
| **P1** | `parallel.py` worker `parser_stats_delta` snapshot + `cparser.py` UTF-8 plain open + `deploy_def_c_ext.py` Windows `shlex.split` | Bug | Small | Accurate worker logs & Windows portability |
| **P1** | `_def_parser_c.c` quick wins: `via_get` cursor (`O(N^2)` → `O(N)`), `find_next_form` skip, `strstr` for `contains`, throttle `time(NULL)`, reuse `first_fi`, drop `linebuf` copy | Perf | Small–Medium | Measurable speedup on large routed DEFs |
| **P1** | `build_physical` vectorized leaf walk + `HierarchyAssembler._child_frames` pre-filter | Perf | Medium | Major speedup on 10M+ instance physical designs |
| **P1** | `MainWindow`/`LayoutView` `closeEvent` pool teardown + `genericView.py` typo/import cleanup | Bug | Small | Cleaner shutdown / removes test flake risk |
| **P2** | Pure-Python `DefParser` / `VerilogParser` / `LefParser` grammar hardening | Bug | Medium–Large | Broad EDA dialect compatibility |
| **P2** | Giant power-net streaming in C + `bytes`-chunk ingest + C packed-rect `ShapeStream` batching + `Reader` acceleration | Perf | Large | Multi-GB / `--jobs` real-chip turnaround |
| **P2** | Spinbox debounce / tree expand restore / `SearchDialog` skip bars / `layout_map` `int32` acc | Perf | Small–Medium | Smoother UI and lower peak RAM |

---

## Resolution status (follow-up pass, 2026-12-27)

**Implemented and verified** (full suite 1152 passed):
- C extension safety: integer boundary/overflow fixes and `INT64_MIN`, NDR float range-check ordering and
  safe fallback for out-of-range huge values, `snprintf` truncation clamping, `vias_setdefault` OOM
  propagation, `buf_reserve` overflow guards, `lines=` list mutation detection, DIEAREA span overflow
  fallback, component trailing-tab scan.
- Facade/deploy: explicit UTF-8 DEF decoding across C/Python/parallel paths, Path support and file-handle
  cleanup, per-worker parser stats deltas, `effective=none (no DEF parsed)` logging, Windows-safe `--cc`
  splitting, and a lock around global C-parser stats.
- General correctness: MetalPanel unusable-layer initialization, PhysicalData descendant slicing,
  TlefParser skipTo/property/NONDEFAULTRULE/layer-name fixes, LefParser exact END matching/bounds/regexes,
  ShapeStream per-end special-wire extensions + `add_batch` counters/flush + multipart polygons,
  convert `_NAME_FLAGS` case/grouping fixes, Reader `END   ` guard/encoding/collision-safe unpacking, metal
  writer cleanup on failure, genericView typo/import cleanup, and GUI worker-pool shutdown hooks.
- C performance quick wins: monotonic via cursor, `find_next_form` candidate skip, first-form reuse,
  combined `scan_tail` pass, length-bounded `memchr` `contains`, span copies in pins/blockages, and
  heartbeat clock throttling (preserving `HEARTBEAT_SECONDS == 0` behavior). Benchmark sanity on
  `routed_mixed`: parse 0.0122 s (5.08x), parse_def+ShapeStream 0.0250 s (3.91x), parity OK, 0 fallbacks.

**Not reproduced / not applicable:**
- Part A item A3 (`metrics._flatten` empty-design crash at cited lines): current `_build_hierarchy` and
  `InstanceTable.flatten` handle empty designs (added regression test `test_empty_design_builds_without_flatten_crash`);
  no metrics rewrite was made.

**Deferred (P2 / needs separate design):**
- Verilog parser grammar/comment/cycle rewrite; pure-Python DEF dialect overhaul; giant power-net
  incremental streaming; C `bytes` chunk ingest; native C ShapeStream batches; Parallel Reader scan
  acceleration; vectorized physical/assembler walks; layout-map memory bounds; fill sample-list bounds;
  UI spinbox/tree perf; `_read_head` 64 KiB limit; macro/physical-only semantic redesign; single-point
  `DefSWire` PATH classification (needs a reference-semantics test).
