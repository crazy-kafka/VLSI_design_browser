import json
import math
import threading
import time

import pytest

from vlsi_viewer import contour, raster_contour
from vlsi_viewer.layout_map import shadow_grid
from vlsi_viewer.physical import build_physical


def _cell(path, cell_name, area, size_x, size_y, leakage=1.0, dynamic=2.0, **extra):
    d = {"area": area, "size_x": size_x, "size_y": size_y,
         "leakage_power": leakage, "dynamic_power": dynamic}
    d.update(extra)
    path.write_text(json.dumps({cell_name: d}))


def _block(tmp_path, name, instances, boundary, fname=None):
    p = tmp_path / (fname or f"{name}.json")
    p.write_text(json.dumps({"top_name": name, "instances": instances,
                             "boundary": boundary}))
    return str(p)


def test_flat_cell_density(tmp_path):
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2, leakage=1.0)
    b = _block(tmp_path, "TOP",
               {"c": {"cell_name": "C1", "location_x": 0, "location_y": 0,
                      "leakage_power": 1.0, "dynamic_power": 2.0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0)
    assert pd_.rows == 5 and pd_.cols == 5
    assert pd_.density[0, 0] == pytest.approx(4 / 16)
    assert pd_.leakage[0, 0] == pytest.approx(1.0)
    assert pd_.dynamic[0, 0] == pytest.approx(2.0)


def test_nested_block_placement(tmp_path):
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2, leakage=1.0)
    top = _block(tmp_path, "TOP", {"b": {"cell_name": "B", "location_x": 4, "location_y": 0}},
                 boundary=[(0, 0), (20, 20)], fname="top.json")
    sub = _block(tmp_path, "B", {"c": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
                 boundary=[(0, 0), (6, 6)], fname="sub.json")
    pd_ = build_physical([top, sub], str(cell), grid_size=4.0)
    # cell global box = [4, 0, 6, 2] -> grid cell (1, 0)
    assert pd_.density[0, 1] == pytest.approx(4 / 16)
    assert pd_.density[0, 0] == 0.0


def test_nested_rotated_block(tmp_path):
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2, leakage=1.0)
    top = _block(tmp_path, "TOP", {"b": {"cell_name": "B", "location_x": 4, "location_y": 0,
                                         "orient": "W"}},
                 boundary=[(0, 0), (20, 20)], fname="top.json")
    sub = _block(tmp_path, "B", {"c": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
                 boundary=[(0, 0), (6, 6)], fname="sub.json")
    pd_ = build_physical([top, sub], str(cell), grid_size=4.0)
    # B's 6x6 boundary at (4, 0) W anchors the oriented bbox's lower-left at (4, 0), so
    # the frame origin is (10, 0); the 2x2 cell lands at global [8, 10]x[0, 2] -> cell (0, 2).
    assert pd_.density[0, 2] == pytest.approx(4 / 16)
    assert pd_.density[0, 1] == 0.0


def test_cell_box_crosses_grid_boundary(tmp_path):
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=9, size_x=3, size_y=3, leakage=1.0)
    b = _block(tmp_path, "TOP", {"c": {"cell_name": "C1", "location_x": 3, "location_y": 3}},
               boundary=[(0, 0), (8, 8)])
    pd_ = build_physical([b], str(cell), grid_size=4.0)
    # 3x3 cell at [3,3,6,6] overlaps all four 4x4 grid cells
    for ix in (0, 1):
        for iy in (0, 1):
            assert pd_.density[iy, ix] > 0.0
    assert abs(pd_.density.sum() - 9 / 16) < 1e-9  # area preserved / grid_area


def test_nested_rotated_block_two_levels(tmp_path):
    """A rotated parent composed with a translated child block must place the
    leaf cell correctly (frames applied innermost-first)."""
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    top = _block(tmp_path, "TOP",
                 {"b": {"cell_name": "B", "location_x": 10, "location_y": 10, "orient": "W"}},
                 boundary=[(0, 0), (40, 40)], fname="top.json")
    sub = _block(tmp_path, "B",
                 {"s": {"cell_name": "S", "location_x": 5, "location_y": 5}},
                 boundary=[(0, 0), (10, 10)], fname="sub.json")
    leaf = _block(tmp_path, "S",
                  {"c": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
                  boundary=[(0, 0), (10, 10)], fname="leaf.json")
    pd_ = build_physical([top, sub, leaf], str(cell), grid_size=10.0)
    # S occupies B-local [5,7]x[5,7]; B's 10x10 boundary at (10, 10) W gives the frame
    # origin (20, 10), so it maps (x,y) -> (20-y, 10+x) and the cell lands at [13,15]x[15,17].
    assert pd_.boxes[0][0] == pytest.approx(13.0)
    assert pd_.boxes[0][1] == pytest.approx(15.0)
    assert pd_.boxes[0][2] == pytest.approx(15.0)
    assert pd_.boxes[0][3] == pytest.approx(17.0)


def test_fn_placed_sibling_keeps_its_contents_inside_the_die(tmp_path):
    """The reported case: two identical block placements, N and FN, at the die's edge.

    DEF anchors the lower-left of the oriented bbox at the placement, so the FN copy
    occupies x [0, 10], not [-10, 0] - where the die clip erases every box.
    """
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    top = _block(tmp_path, "TOP",
                 {"n": {"cell_name": "SUB", "location_x": 20, "location_y": 0, "orient": "N"},
                  "f": {"cell_name": "SUB", "location_x": 0, "location_y": 0, "orient": "FN"}},
                 boundary=[(0, 0), (30, 4)], fname="top.json")
    sub = _block(tmp_path, "SUB",
                 {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
                  "b": {"cell_name": "C1", "location_x": 8, "location_y": 0}},
                 boundary=[(0, 0), (10, 4)], fname="sub.json")
    data = build_physical([top, sub], str(cell), grid_size=2.0)

    boxes = sorted(tuple(float(v) for v in box) for box in data.boxes_for("TOP"))
    assert boxes == [(0.0, 0.0, 2.0, 2.0), (8.0, 0.0, 10.0, 2.0),
                     (20.0, 0.0, 22.0, 2.0), (28.0, 0.0, 30.0, 2.0)]
    # Both lobes are populated; before the fix the whole FN copy sat at x < 0.
    for ix in (0, 4, 10, 14):
        assert data.density[0, ix] == pytest.approx(1.0)


def test_n_placed_block_with_a_nonzero_origin_boundary(tmp_path):
    """The N translation fast path must subtract the boundary's own lower-left corner."""
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    top = _block(tmp_path, "TOP",
                 {"b": {"cell_name": "B", "location_x": 4, "location_y": 5, "orient": "N"}},
                 boundary=[(0, 0), (20, 20)], fname="top.json")
    sub = _block(tmp_path, "B",
                 {"c": {"cell_name": "C1", "location_x": 2, "location_y": 3}},
                 boundary=[(2, 3), (12, 13)], fname="sub.json")
    data = build_physical([top, sub], str(cell), grid_size=4.0)

    box = tuple(float(v) for v in data.boxes_for("TOP")[0])
    assert box == (4.0, 5.0, 6.0, 7.0)
    assert data.density[1, 1] == pytest.approx(0.25)
    assert data.density[2, 1] == 0.0


def test_ulvt_density_grid(tmp_path):
    """The ULVT density grid counts only is_ULVT cells (area / bin area)."""
    import json as _json
    cell = tmp_path / "cell.json"
    cell.write_text(_json.dumps({
        "U": {"area": 4, "size_x": 2, "size_y": 2, "is_ULVT": True},
        "S": {"area": 4, "size_x": 2, "size_y": 2, "is_SVT": True},
    }))
    b = _block(tmp_path, "TOP",
               {"u": {"cell_name": "U", "location_x": 0, "location_y": 0},
                "s": {"cell_name": "S", "location_x": 10, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0)
    assert pd_.density[0, 0] == pytest.approx(4 / 16)   # ULVT cell
    assert pd_.ulvt[0, 0] == pytest.approx(4 / 16)
    assert pd_.density[0, 2] == pytest.approx(4 / 16)   # SVT cell at x=10
    assert pd_.ulvt[0, 2] == 0.0                        # SVT excluded from ulvt


def test_bi_dynamic_grid_counts_only_data_path_buffers_and_inverters(tmp_path):
    """The B/I grid is the dynamic map filtered to non-clock is_buffer/is_inverter cells."""
    cell = tmp_path / "cell.json"
    cell.write_text(json.dumps({
        "BUF": {"area": 4, "size_x": 2, "size_y": 2, "is_buffer": True},
        "INV": {"area": 4, "size_x": 2, "size_y": 2, "is_inverter": True},
        "CKBUF": {"area": 4, "size_x": 2, "size_y": 2,
                  "is_buffer": True, "is_clock_cell": True},
        "NAND": {"area": 4, "size_x": 2, "size_y": 2},
        "TAP": {"area": 4, "size_x": 2, "size_y": 2},
    }))
    b = _block(tmp_path, "TOP", {
        "buf": {"cell_name": "BUF", "location_x": 0, "location_y": 0,
                "dynamic_power": 2.0},
        "inv": {"cell_name": "INV", "location_x": 2, "location_y": 0,
                "dynamic_power": 3.0},
        "nand": {"cell_name": "NAND", "location_x": 4, "location_y": 0,
                 "dynamic_power": 10.0},
        "tap": {"cell_name": "TAP", "location_x": 6, "location_y": 0,
                "is_physical_only": True, "dynamic_power": 1000.0},
        "ckbuf": {"cell_name": "CKBUF", "location_x": 8, "location_y": 0,
                  "dynamic_power": 7.0},
    }, boundary=[(0, 0), (10, 2)])
    pd_ = build_physical([b], str(cell), grid_size=2.0)

    assert pd_.bi_dynamic[0, 0] == pytest.approx(2.0)   # BUF
    assert pd_.bi_dynamic[0, 1] == pytest.approx(3.0)   # INV
    assert pd_.bi_dynamic[0, 2] == pytest.approx(0.0)   # NAND is logic, not B/I
    assert pd_.bi_dynamic[0, 3] == pytest.approx(0.0)   # physical-only excluded
    assert pd_.bi_dynamic[0, 4] == pytest.approx(0.0)   # clock buffer excluded
    assert pd_.dynamic[0, 2] == pytest.approx(10.0)
    assert pd_.dynamic[0, 3] == pytest.approx(0.0)
    assert pd_.dynamic[0, 4] == pytest.approx(7.0)
    assert pd_.heat("bi_dynamic") is pd_.bi_dynamic


def test_cell_codes_and_attrs_align_with_sorted_boxes(tmp_path):
    """The region tree needs a per-box cell code plus a tiny library-side attribute table."""
    cell = tmp_path / "cell.json"
    cell.write_text(json.dumps({
        "INV": {"area": 1.0, "size_x": 2, "size_y": 1,
                "is_inverter": True, "drive_size": 1},
        "DFF": {"area": 3.0, "size_x": 2, "size_y": 2, "is_register_cell": True,
                "register_bit_count": 2, "drive_size": 4},
        "SRAM": {"area": 100.0, "size_x": 10, "size_y": 10, "is_macro": True},
    }))
    b = _block(tmp_path, "TOP", {
        "a": {"cell_name": "INV", "location_x": 0, "location_y": 0},
        "b": {"cell_name": "DFF", "location_x": 4, "location_y": 0},
        "m": {"cell_name": "SRAM", "location_x": 10, "location_y": 10},
    }, boundary=[(0, 0), (30, 30)])
    pd_ = build_physical([b], str(cell), grid_size=5.0)

    expected = {
        "TOP/a": dict(area=1.0, reg_bits=0.0, drive=1, bi=True, macro=False),
        "TOP/b": dict(area=3.0, reg_bits=2.0, drive=4, bi=False, macro=False),
        "TOP/m": dict(area=100.0, reg_bits=0.0, drive=0, bi=False, macro=True),
    }
    assert pd_._cell_codes is not None
    assert len(pd_._cell_codes) == len(pd_._leaf_paths) == len(pd_._geom)
    for i, path in enumerate(pd_._leaf_paths):
        code = int(pd_._cell_codes[i])
        want = expected[str(path)]
        assert pd_._cell_attrs["area"][code] == pytest.approx(want["area"])
        assert pd_._cell_attrs["reg_bits"][code] == pytest.approx(want["reg_bits"])
        assert pd_._cell_attrs["mb_bits"][code] == pytest.approx(
            want["reg_bits"] if want["reg_bits"] > 1 else 0.0)
        assert int(pd_._cell_attrs["drive_size"][code]) == want["drive"]
        assert bool(pd_._cell_attrs["is_bi"][code]) is want["bi"]
        assert bool(pd_._is_macro[i]) is want["macro"]


def test_layout_shadow_is_built_with_the_physical_data(tmp_path):
    cell = tmp_path / "cell.json"
    cell.write_text(json.dumps({
        "STD": {"area": 4.0, "size_x": 2, "size_y": 2},
        "TAP": {"area": 1.0, "size_x": 1, "size_y": 1, "is_physical_only": True},
        "SRAM": {"area": 25.0, "size_x": 5, "size_y": 5, "is_macro": True},
    }))
    b = _block(tmp_path, "TOP", {
        "s": {"cell_name": "STD", "location_x": 0, "location_y": 0},
        "t": {"cell_name": "TAP", "location_x": 4, "location_y": 0},
        "m": {"cell_name": "SRAM", "location_x": 10, "location_y": 10},
    }, boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0)

    pixel, width, height = shadow_grid(pd_.extent, 4.0)
    assert pd_._layout_pixel == pytest.approx(pixel)
    assert pd_._layout_mask.shape == (height, width)
    # STD (2x2) and the physical-only TAP (1x1) are in the shadow; the macro is not.
    assert pd_._layout_mask.sum() == (
        math.ceil(2 / pixel - 1e-9) ** 2 + math.ceil(1 / pixel - 1e-9) ** 2)

    def at(x, y):
        return bool(pd_._layout_mask[int(y / pixel), int(x / pixel)])

    assert at(1, 1)
    assert at(4.5, 0.5)
    assert not at(11, 11)


def test_path_tagging_and_hierarchy_density(tmp_path):
    import json as _json
    cell = tmp_path / "cell.json"
    cell.write_text(_json.dumps({
        "M": {"area": 4, "size_x": 2, "size_y": 2, "is_macro": True},
        "S": {"area": 4, "size_x": 2, "size_y": 2, "is_SVT": True},
    }))
    b = _block(tmp_path, "TOP",
               {"m": {"cell_name": "M", "location_x": 0, "location_y": 0},
                "s": {"cell_name": "S", "location_x": 5, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0)
    # boxes carry their full hierarchy path and macro flag
    paths = {box[7] for box in pd_.boxes}
    assert paths == {"TOP/m", "TOP/s"}
    macro_flags = {box[7]: box[8] for box in pd_.boxes}
    assert macro_flags["TOP/m"] is True and macro_flags["TOP/s"] is False
    # slice-based path access returns exactly that hierarchy's boxes
    assert len(pd_.boxes_for("TOP")) == 2
    assert len(pd_.boxes_for("TOP/m")) == 1
    # density = non_macro_area / (contour_area - macro_area); both in [0,1]
    d = pd_.density_for("TOP")
    assert 0.0 <= d <= 1.0


def test_density_and_contour_share_one_merge(tmp_path, monkeypatch):
    """The area and loop products share the same merged rectangles."""
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _block(tmp_path, "TOP",
               {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
                "b": {"cell_name": "C1", "location_x": 5, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0,
                         contour_backend="exact")

    calls = []
    real = contour.merge_rects

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(contour, "merge_rects", counted)
    pd_.density_for("TOP")
    pd_.contour_for("TOP")
    assert len(calls) == 1

    # The other order reuses the same entry too.
    pd_.clear_contour_cache()
    pd_.contour_for("TOP")
    pd_.density_for("TOP")
    assert len(calls) == 2


def test_slice_for_is_cached(tmp_path):
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _block(tmp_path, "TOP",
               {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0)
    assert pd_._slice_for("TOP") is pd_._slice_for("TOP")


def test_density_matches_the_manual_formula(tmp_path):
    cell = tmp_path / "cell.json"
    cell.write_text(json.dumps({
        "M": {"area": 4, "size_x": 2, "size_y": 2, "is_macro": True},
        "S": {"area": 4, "size_x": 2, "size_y": 2},
        "T": {"area": 1, "size_x": 1, "size_y": 1, "is_physical_only": True},
    }))
    b = _block(tmp_path, "TOP",
               {"m": {"cell_name": "M", "location_x": 0, "location_y": 0},
                "s": {"cell_name": "S", "location_x": 5, "location_y": 0},
                "t": {"cell_name": "T", "location_x": 10, "location_y": 10}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0,
                         contour_backend="exact")

    sl = pd_._slice_for("TOP")
    area = contour.contour_area(pd_.boxes_for("TOP"), pd_.contour_gap)
    phys = pd_._is_phys_only[sl]
    box_area = ((pd_._geom[sl, 2] - pd_._geom[sl, 0])
                * (pd_._geom[sl, 3] - pd_._geom[sl, 1]))
    mac = float(box_area[pd_._is_macro[sl] & ~phys].sum())
    non = float(box_area[~pd_._is_macro[sl] & ~phys].sum())
    expected = min(1.0, non / (area - mac))
    assert pd_.density_for("TOP") == pytest.approx(expected)


def test_concurrent_density_single_flight(tmp_path, monkeypatch):
    """Eight threads asking for the same density must merge only once."""
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _block(tmp_path, "TOP",
               {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
                "b": {"cell_name": "C1", "location_x": 5, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0,
                         contour_backend="exact")

    calls = []
    real = contour.merge_rects

    def slow(*args, **kwargs):
        calls.append(1)
        time.sleep(0.05)
        return real(*args, **kwargs)

    monkeypatch.setattr(contour, "merge_rects", slow)
    barrier = threading.Barrier(8)
    results, errors = [], []

    def work():
        try:
            barrier.wait()
            results.append(pd_.density_for("TOP"))
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(calls) == 1
    assert all(value == results[0] for value in results)


def test_heavy_contour_cache_is_bounded(tmp_path):
    """Evicting heavy exact payloads keeps areas and rematerializes identical loops."""
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _block(tmp_path, "TOP",
               {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
                "b": {"cell_name": "C1", "location_x": 5, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0, contour_backend="exact")
    pd_._max_cached_rects = 1
    pd_._max_cached_points = 1

    pd_.density_for("TOP")                 # area for TOP
    loops_before = pd_.contour_for("TOP")  # rects + loops for TOP
    pd_.contour_for("TOP/a")               # pushes TOP out of the LRU

    entry = pd_._contour_cache[("TOP", pd_.contour_gap)]
    assert entry.area is not None          # area survives eviction
    assert entry.rects is None and entry.loops is None
    assert pd_._heavy_rects <= 1 or len(pd_._heavy_order) == 1
    assert pd_._heavy_points <= 1 or len(pd_._heavy_order) == 1

    assert pd_.contour_for("TOP") == loops_before


def test_pixel_loop_cache_is_bounded(tmp_path):
    """The pixel backend's loop points use the same bounded heavy LRU."""
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _block(tmp_path, "TOP",
               {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
                "b": {"cell_name": "C1", "location_x": 5, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0, contour_backend="pixel")
    pd_._max_cached_points = 1

    pd_.density_for("TOP")
    loops_before = pd_.contour_for("TOP")
    pd_.contour_for("TOP/a")               # pushes TOP out of the LRU

    entry = pd_._contour_cache[("TOP", pd_.contour_gap)]
    assert entry.area is not None
    assert entry.loops is None
    assert pd_.contour_for("TOP") == loops_before


def test_slice_for_excludes_path_extending_sibling(tmp_path):
    """`TOP/cpu` must not include the sibling `TOP/cpu_aux`."""
    import json as _json
    cell = tmp_path / "cell.json"
    cell.write_text(_json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    b = _block(tmp_path, "TOP",
               {"cpu": {"cell_name": "C1", "location_x": 0, "location_y": 0},
                "cpu_aux": {"cell_name": "C1", "location_x": 10, "location_y": 0}},
               boundary=[(0, 0), (30, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0)
    assert {box[7] for box in pd_.boxes} == {"TOP/cpu", "TOP/cpu_aux"}
    assert len(pd_.boxes_for("TOP/cpu")) == 1
    assert len(pd_.boxes_for("TOP/cpu_aux")) == 1
    assert len(pd_.boxes_for("TOP")) == 2


def test_negative_contour_gap_rejected(tmp_path):
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _block(tmp_path, "TOP", {"c": {"cell_name": "C1"}},
               boundary=[(0, 0), (10, 10)])
    with pytest.raises(ValueError, match="contour gap"):
        build_physical([b], str(cell), grid_size=4.0, contour_gap=-1.0)


def test_density_nan_not_one_when_undefined(tmp_path):
    """Density must be NaN (not 1.0) when there is no non-macro area."""
    import json as _json
    import math
    cell = tmp_path / "cell.json"
    cell.write_text(_json.dumps({"M": {"area": 4, "size_x": 2, "size_y": 2, "is_macro": True}}))
    b = _block(tmp_path, "TOP",
               {"m": {"cell_name": "M", "location_x": 0, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0)
    assert math.isnan(pd_.density_for("TOP"))  # all-macro -> no non-macro area


def test_density_clamped_to_one(tmp_path):
    """Two fully-overlapping cells produce raw density 2.0; the grid clamps it
    to exactly 1.0 so fully-packed bins render white (not red/white noise)."""
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _block(tmp_path, "TOP",
               {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
                "b": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
               boundary=[(0, 0), (2, 2)])
    pd_ = build_physical([b], str(cell), grid_size=2.0)
    assert pd_.density.max() == 1.0
    assert pd_.density.min() >= 0.0


def test_multiple_top_blocks_error(tmp_path):
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    a = _block(tmp_path, "A", {"c": {"cell_name": "C1"}}, boundary=[(0, 0), (5, 5)], fname="a.json")
    c2 = _block(tmp_path, "C", {"c": {"cell_name": "C1"}}, boundary=[(0, 0), (5, 5)], fname="c.json")
    with pytest.raises(ValueError, match="exactly one top-level"):
        build_physical([a, c2], str(cell))


def test_missing_top_boundary_error(tmp_path):
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    p = tmp_path / "top.json"
    p.write_text(json.dumps({"top_name": "A", "instances": {"c": {"cell_name": "C1"}}}))
    with pytest.raises(ValueError, match="boundary"):
        build_physical([str(p)], str(cell))


def test_boundary_polys_collected(tmp_path):
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    top = _block(tmp_path, "TOP", {"b": {"cell_name": "B", "location_x": 10, "location_y": 0}},
                 boundary=[(0, 0), (20, 20)], fname="top.json")
    sub = _block(tmp_path, "B", {"c": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
                 boundary=[(0, 0), (6, 6)], fname="sub.json")
    pd_ = build_physical([top, sub], str(cell))
    names = {n for n, _ in pd_.boundary_polys}
    assert names == {"TOP", "B"}
    # sub-block boundary translated to global: starts at (10, 0)
    sub_poly = dict(pd_.boundary_polys)["B"]
    assert min(x for x, _ in sub_poly) == 10.0


@pytest.mark.parametrize("where", ["cell", "instance"])
def test_physical_only_is_density_only(tmp_path, where):
    """Physical-only area is real area: it raises density and nothing else.

    Three builds of the same design - the filler present and ordinary, present and
    physical-only, and absent altogether - pin down each surface independently: the
    density grid must match the "ordinary" build, while leakage, dynamic, ULVT,
    boxes_for, the contour and Density% must all match the "absent" build.
    """
    FILL_SIZE = 4  # 2x2 -> exactly one quarter of a 4.0 grid bin

    def build(mode):
        fill = {"area": FILL_SIZE, "size_x": 2, "size_y": 2, "is_ULVT": True}
        if mode == "physical" and where == "cell":
            fill["is_physical_only"] = True
        cell = tmp_path / f"cell_{mode}.json"
        cell.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2},
                                    "FILL": fill}))
        inst = {"c1": {"cell_name": "C1", "location_x": 0, "location_y": 0,
                       "leakage_power": 1.0, "dynamic_power": 2.0}}
        if mode != "absent":
            f1 = {"cell_name": "FILL", "location_x": 4, "location_y": 0,
                  "leakage_power": 5.0, "dynamic_power": 7.0}
            if mode == "physical" and where == "instance":
                f1["is_physical_only"] = True
            inst["f1"] = f1
        b = _block(tmp_path, "TOP", inst, boundary=[(0, 0), (20, 20)],
                   fname=f"top_{mode}.json")
        return build_physical([b], str(cell), grid_size=4.0)

    ordinary, physical, absent = build("ordinary"), build("physical"), build("absent")

    # density keeps the filler's area (bin (0, 1) spans x 4..8)
    assert physical.density[0, 1] == pytest.approx(FILL_SIZE / 16)
    assert physical.density[0, 1] == pytest.approx(ordinary.density[0, 1])
    assert absent.density[0, 1] == pytest.approx(0.0)

    # the other three grids drop it entirely
    for kind in ("leakage", "dynamic", "ulvt"):
        assert getattr(ordinary, kind)[0, 1] > 0.0, f"{kind} should see the filler"
        assert getattr(physical, kind)[0, 1] == pytest.approx(0.0), kind
        assert getattr(physical, kind)[0, 1] == pytest.approx(getattr(absent, kind)[0, 1]), kind

    # hierarchy surfaces exclude it: only the contour tree and Density% are affected
    assert len(ordinary.boxes_for("TOP")) == 2
    assert len(physical.boxes_for("TOP")) == 1
    assert len(physical.boxes_for("TOP")) == len(absent.boxes_for("TOP"))
    assert physical.contour_for("TOP") == absent.contour_for("TOP")
    assert physical.density_for("TOP") == pytest.approx(absent.density_for("TOP"))


# -- pin density ---------------------------------------------------------------
#
# The one grid that is not built from the boxes: it walks every placement again, transforms
# each cell's own pin geometry, and counts one point per pin. What it must get right is the
# placement rule - DEF puts the *lower-left corner of the oriented bounding box* at the
# instance's location (LEF/DEF reference), so a macro-local pin has to be rotated and then
# shifted by that corner before it lands where the view draws the cell.

ORIENTS = ("N", "S", "W", "E", "FN", "FS", "FW", "FE")


def _pin_design(tmp_path, size=(4.0, 2.0), pin=(1.0, 0.5)):
    """One ``size`` cell with a single pin at ``pin``, placed once per orientation.

    The placements sit 20 um apart along x on a 4 um grid, so each instance's box covers a
    column range of its own: a pin that landed outside its box would be counted against a
    different instance, or against none.
    """
    cell = tmp_path / "pin_cell.json"
    cell.write_text(json.dumps({"P1": {"area": size[0] * size[1], "size_x": size[0],
                                       "size_y": size[1], "leakage_power": 1.0,
                                       "dynamic_power": 2.0}}))
    inst = {}
    for i, orient in enumerate(ORIENTS):
        inst[f"u{i}"] = {"cell_name": "P1", "location_x": 20.0 * i, "location_y": 0.0,
                         "orient": orient, "leakage_power": 1.0, "dynamic_power": 2.0}
    b = _block(tmp_path, "TOP", inst, boundary=[(0, 0), (170, 20)])
    return b, str(cell), {"P1": [pin]}


def test_pin_offsets_follow_the_placement_rule():
    """The eight offsets that move a macro-local pin point onto the placed box.

    Zero for N and FW, whose transform leaves the local lower-left corner at the origin, and
    the macro's own extent for the rest - for W it is the height, for E the width.
    """
    import numpy as np
    from vlsi_viewer.physical import _PIN_ORIENTS, _pin_offsets

    offx, offy = _pin_offsets(np.array([4.0]), np.array([2.0]))
    got = {o: (float(offx[i][0]), float(offy[i][0])) for i, o in enumerate(_PIN_ORIENTS)}
    assert got == {"N": (0.0, 0.0), "S": (4.0, 2.0), "W": (2.0, 0.0), "E": (0.0, 4.0),
                   "FN": (4.0, 0.0), "FS": (0.0, 2.0), "FW": (0.0, 0.0), "FE": (2.0, 4.0)}


def test_pin_density_counts_one_point_per_placed_pin(tmp_path):
    b, cell, pins = _pin_design(tmp_path)
    data = build_physical([b], cell, grid_size=4.0, pins=pins)
    assert data.has_pins
    # Built with the other grids, before any window exists. It used to be built on first use,
    # and that first use was the map selector's own signal handler: on a chip-level design the
    # window froze for the whole build (0.25-0.34 us per pin point, ~3 s at 3.36M instances).
    assert data._pins is not None

    grid = data.heat("pins")
    assert grid is data._pins            # the same array, nothing built here
    assert grid.sum() == 8               # one point per placement, in every orientation

    # Every counted point falls inside the box the density map draws for its own instance.
    # The boxes come from the box pass, so this is an independent check of the transform: a
    # pin placed one macro extent away - the failure mode of ignoring the offset - lands in a
    # neighbouring instance's columns, or outside the die entirely.
    boxes = data.boxes_for("TOP")
    for i in range(len(ORIENTS)):
        x0, y0, x1, y1 = (float(v) for v in boxes[i])
        ix0, ix1 = int(x0 // 4.0), int((x1 - 1e-9) // 4.0)
        iy0, iy1 = int(y0 // 4.0), int((y1 - 1e-9) // 4.0)
        assert grid[iy0:iy1 + 1, ix0:ix1 + 1].sum() == 1, ORIENTS[i]


def test_pin_density_of_a_reused_sub_block(tmp_path):
    """A block placed twice contributes its instances twice, through their placement frames."""
    cell = tmp_path / "sub_cell.json"
    cell.write_text(json.dumps({"P1": {"area": 8.0, "size_x": 4.0, "size_y": 2.0,
                                       "leakage_power": 1.0, "dynamic_power": 2.0}}))
    top = _block(tmp_path, "TOP",
                 {"b1": {"cell_name": "B", "location_x": 0, "location_y": 0},
                  "b2": {"cell_name": "B", "location_x": 40, "location_y": 0}},
                 boundary=[(0, 0), (80, 20)], fname="top.json")
    sub = _block(tmp_path, "B",
                 {"p": {"cell_name": "P1", "location_x": 0, "location_y": 0},
                  "q": {"cell_name": "P1", "location_x": 8, "location_y": 0}},
                 boundary=[(0, 0), (12, 2)], fname="sub.json")
    data = build_physical([top, sub], str(cell), grid_size=4.0, pins={"P1": [(1.0, 0.5)]})
    grid = data.heat("pins")
    assert grid.sum() == 4                       # two instances, two placements
    # sub-block 1 puts pins at x = 1 and x = 9 -> grid columns 0 and 2; sub-block 2 at 41, 49
    assert [(ix, int(round(float(grid[0, ix])))) for ix in (0, 2, 10, 12)] == [
        (0, 1), (2, 1), (10, 1), (12, 1)]


def test_a_source_without_pins_offers_no_pin_map(tmp_path):
    """The json path: no pin geometry exists to count, so the map is not offered."""
    b, cell, _pins = _pin_design(tmp_path)
    data = build_physical([b], cell, grid_size=4.0)
    assert not data.has_pins
    with pytest.raises(KeyError):
        data.heat("pins")


@pytest.mark.parametrize("orient, expected_box, expected_col", [
    ("W", (40.0, 0.0, 42.0, 4.0), 10),
    ("FN", (48.0, 0.0, 52.0, 2.0), 12),
    ("FS", (40.0, 0.0, 44.0, 2.0), 10),
])
def test_pin_density_under_a_rotated_sub_block(tmp_path, orient, expected_box, expected_col):
    """The leaf's orientation composes *inside* its block's, not the other way round.

    A pin goes through its cell's orientation, then the placement, then the block's frame.
    The block is placed at (40, 0) with a 12x2 boundary; W/FN/FS cover a rotation and both
    axis mirrors, so the frame origin, the drawn box and the pin's bin all move.
    """
    cell = tmp_path / "rot_cell.json"
    cell.write_text(json.dumps({"P1": {"area": 8.0, "size_x": 4.0, "size_y": 2.0,
                                       "leakage_power": 1.0, "dynamic_power": 2.0}}))
    top = _block(tmp_path, "TOP",
                 {"b": {"cell_name": "B", "location_x": 40.0, "location_y": 0.0,
                        "orient": orient}},
                 boundary=[(0, 0), (80, 20)], fname="top.json")
    sub = _block(tmp_path, "B",
                 {"p": {"cell_name": "P1", "location_x": 0.0, "location_y": 0.0}},
                 boundary=[(0, 0), (12, 2)], fname="sub.json")

    data = build_physical([top, sub], str(cell), grid_size=4.0, pins={"P1": [(1.0, 0.5)]})
    grid = data.heat("pins")
    assert grid.sum() == 1
    assert grid[0, expected_col] == 1.0
    x0, y0, x1, y1 = (float(v) for v in data.boxes_for("TOP")[0])
    assert (x0, y0, x1, y1) == expected_box


def test_a_macro_apportions_its_power_like_a_std_cell(tmp_path):
    """A macro's leakage and dynamic are spread over the bins it covers, by area - in full.

    The macro patch is rasterised as an outer product, and the power weight was that patch
    divided by the box area, which is a fraction *per bin*: it sums to 1/gs2 over the box, so a
    macro's power came out divided by the grid area. At the default 2 um grid that is a factor
    of four, and the sample's leakage map was 2 % light because of it.
    """
    cell = tmp_path / "cell.json"
    _cell(cell, "MACRO", area=36, size_x=6, size_y=6, leakage=1.0, dynamic=2.0)
    block = _block(tmp_path, "TOP",
                   {"m": {"cell_name": "MACRO", "location_x": 0, "location_y": 0,
                          "leakage_power": 3.0, "dynamic_power": 6.0}},
                   boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([block], str(cell), grid_size=2.0)

    # 6x6 at (0,0) covers a 3x3 patch of 2 um bins, and density is the covered fraction.
    assert pd_.density[:3, :3].sum() == pytest.approx(36 / 4)
    assert pd_.leakage.sum() == pytest.approx(3.0)
    assert pd_.dynamic.sum() == pytest.approx(6.0)
    # ... apportioned by area, so every bin of the patch carries the same 1/9 of it.
    assert pd_.leakage[:3, :3] == pytest.approx(3.0 / 9)


def test_filled_power_reaches_the_power_maps(tmp_path):
    """One record for a sub-block's leaf, four placements, four times the power on the map.

    The end of the whole path: `--json` fills the converted dicts, the physical walk places that
    block at every instance the design gives it, and the leakage grid sums to what those
    placements carry. It is also the proof that the fill's idea of an instance path and the
    walk's are the same one - a record the walk did not read would leave the grid at zero.
    """
    from vlsi_viewer.parsers.convert import fill_instances

    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2, leakage=1.0, dynamic=2.0)
    sub = {"top_name": "SUB",
           "boundary": [[0, 0], [4, 0], [4, 4], [0, 4]],
           "instances": {"u1": {"cell_name": "C1", "location_x": 0, "location_y": 0},
                         "u2": {"cell_name": "C1", "location_x": 2, "location_y": 0}}}
    top = {"top_name": "TOP", "boundary": [[0, 0], [20, 0], [20, 20], [0, 20]],
           "instances": {f"b{i}": {"cell_name": "SUB", "location_x": 4 * i,
                                   "location_y": 0, "orient": "N"} for i in range(4)}}
    power = tmp_path / "power.json"
    power.write_text(json.dumps({"top_name": "SUB",
                                 "instances": {"u1": {"leakage_power": 0.5,
                                                      "dynamic_power": 0.25}}}))
    summary = fill_instances([top, sub], [str(power)])
    # SUB's two leaves, placed four times each - and the four SUB instances themselves are
    # containers, so they are not design instances to fill.
    assert (summary.instances, summary.total) == (4, 8)

    pd_ = build_physical([top, sub], str(cell), grid_size=2.0)

    assert pd_.leakage.sum() == pytest.approx(4 * 0.5)
    assert pd_.dynamic.sum() == pytest.approx(4 * 0.25)


def test_flat_power_fills_one_placement_of_a_reused_block(tmp_path):
    """A flattened key names a placement, so a reused block may switch differently twice.

    One SUB leaf gets 0.5 at the first placement and 1.5 at the second through a top file;
    the other placements stay at the loader default. The shared block definition keeps no
    power at all - the value is read off the placement path the walk is at.
    """
    from vlsi_viewer.parsers.convert import fill_instances

    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2, leakage=1.0, dynamic=2.0)
    sub = {"top_name": "SUB",
           "boundary": [[0, 0], [4, 0], [4, 4], [0, 4]],
           "instances": {"u1": {"cell_name": "C1", "location_x": 0, "location_y": 0},
                         "u2": {"cell_name": "C1", "location_x": 2, "location_y": 0}}}
    top = {"top_name": "TOP", "boundary": [[0, 0], [20, 0], [20, 20], [0, 20]],
           "instances": {f"b{i}": {"cell_name": "SUB", "location_x": 4 * i,
                                   "location_y": 0, "orient": "N"} for i in range(4)}}
    power = tmp_path / "power.json"
    power.write_text(json.dumps({"top_name": "TOP", "instances": {
        "b0/u1": {"leakage_power": 0.5, "dynamic_power": 0.25},
        "b1/u1": {"leakage_power": 1.5, "dynamic_power": 0.75}}}))
    summary = fill_instances([top, sub], [str(power)])
    assert (summary.instances, summary.total) == (2, 8)
    assert top["power_overrides"] == {
        "TOP/b0/u1": {"leakage_power": 0.5, "dynamic_power": 0.25},
        "TOP/b1/u1": {"leakage_power": 1.5, "dynamic_power": 0.75}}

    pd_ = build_physical([top, sub], str(cell), grid_size=2.0)

    assert pd_.leakage.sum() == pytest.approx(0.5 + 1.5)
    assert pd_.dynamic.sum() == pytest.approx(0.25 + 0.75)


def test_the_build_says_what_it_is_computing(tmp_path, caplog):
    """Every phase announces itself before it runs, and its result line follows.

    The window does not exist during this build, so the log is the only thing that can say what
    a long run is doing - and a notice that arrives after the work is not a notice.
    """
    import logging

    b, cell, pins = _pin_design(tmp_path)
    with caplog.at_level(logging.INFO, logger="vlsi_viewer.physical"):
        data = build_physical([b], cell, grid_size=4.0, pins=pins)

    said = [record.getMessage() for record in caplog.records]

    def first(fragment):
        return next(i for i, text in enumerate(said) if fragment in text)

    assert first("walking") < first("walked")                          # the box pass
    assert first("computing density") < first("cell box(es), grid")    # the four grids
    assert first("computing pin density") < first("pin density computed")   # the fifth
    assert data.heat("pins").sum() == 8


# -- pixel / none contour backends -------------------------------------------------

def _dense_contour_fixture(tmp_path):
    cell = tmp_path / "cell_pixel.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    spots = [(0, 0), (2, 0), (0, 2), (2, 2), (4, 0), (4, 2), (6, 0), (6, 2)]
    inst = {f"c{i}": {"cell_name": "C1", "location_x": x, "location_y": y}
            for i, (x, y) in enumerate(spots)}
    return _block(tmp_path, "TOP", inst, boundary=[(0, 0), (20, 20)])


def test_pixel_density_is_close_to_exact_on_dense_boxes(tmp_path):
    cell = tmp_path / "cell_pixel.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _dense_contour_fixture(tmp_path)
    exact = build_physical([b], str(cell), grid_size=4.0, contour_backend="exact")
    pixel = build_physical([b], str(cell), grid_size=4.0, contour_backend="pixel")
    assert pixel.contour_pixel == pytest.approx(2.0)
    assert abs(pixel.density_for("TOP") - exact.density_for("TOP")) <= 0.02


def test_pixel_loops_are_closed(tmp_path):
    cell = tmp_path / "cell_pixel.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _dense_contour_fixture(tmp_path)
    pd_ = build_physical([b], str(cell), grid_size=4.0, contour_backend="pixel")
    loops = pd_.contour_for("TOP")
    assert loops
    assert all(loop[0] == loop[-1] and len(loop) >= 5 for loop in loops)


def test_none_backend_disables_density_and_contour(tmp_path, monkeypatch):
    cell = tmp_path / "cell_none.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _block(tmp_path, "TOP",
               {"c": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0, contour_backend="none")

    def boom(*_args, **_kwargs):
        raise AssertionError("none backend must not compute")

    monkeypatch.setattr(raster_contour, "raster_union_mask", boom)
    monkeypatch.setattr(contour, "merge_rects", boom)
    assert pd_.contour_enabled is False
    assert math.isnan(pd_.density_for("TOP"))
    assert pd_.contour_for("TOP") == []
    assert pd_._contour_cache == {}


def test_pixel_density_single_flight(tmp_path, monkeypatch):
    cell = tmp_path / "cell_pixel.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _dense_contour_fixture(tmp_path)
    pd_ = build_physical([b], str(cell), grid_size=4.0, contour_backend="pixel")

    calls = []
    real = raster_contour.raster_union_mask

    def slow(*args, **kwargs):
        calls.append(1)
        time.sleep(0.05)
        return real(*args, **kwargs)

    monkeypatch.setattr(raster_contour, "raster_union_mask", slow)
    barrier = threading.Barrier(8)
    results, errors = [], []

    def work():
        try:
            barrier.wait()
            results.append(pd_.density_for("TOP"))
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(calls) == 1
    assert all(value == results[0] for value in results)


def test_pixel_contour_first_supplies_area_then_density_rerasters(tmp_path, monkeypatch):
    cell = tmp_path / "cell_pixel.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _dense_contour_fixture(tmp_path)
    pd_ = build_physical([b], str(cell), grid_size=4.0, contour_backend="pixel")
    calls = []
    real = raster_contour.raster_union_mask

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(raster_contour, "raster_union_mask", counted)
    assert pd_.contour_for("TOP")
    pd_.density_for("TOP")
    assert len(calls) == 1              # contour stored the area too

    pd_.clear_contour_cache()
    pd_.density_for("TOP")
    pd_.contour_for("TOP")
    assert len(calls) == 3              # density first; contour re-rasterizes for loops


def test_pixel_loop_coordinates_follow_the_window_offset(tmp_path):
    cell = tmp_path / "cell_offset_pixel.json"
    _cell(cell, "C1", area=16, size_x=4, size_y=4)
    b = _block(tmp_path, "TOP",
               {"c": {"cell_name": "C1", "location_x": 100, "location_y": 100}},
               boundary=[(0, 0), (200, 200)])
    pd_ = build_physical([b], str(cell), grid_size=4.0,
                         contour_backend="pixel", contour_pixel=2.0)
    loops = pd_.contour_for("TOP")
    assert loops
    xs = [x for loop in loops for x, _y in loop]
    ys = [y for loop in loops for _x, y in loop]
    # gap 8 -> box expanded to 96..108; the raster window starts near it.
    assert min(xs) >= 95.9 and max(xs) <= 108.1
    assert min(ys) >= 95.9 and max(ys) <= 108.1
    assert min(xs) > 50          # an ignored window offset would park this near 0


def test_pixel_macros_stay_in_the_mask_and_are_subtracted(tmp_path):
    cell = tmp_path / "cell_macro_only.json"
    cell.write_text(json.dumps({
        "M": {"area": 4, "size_x": 2, "size_y": 2, "is_macro": True},
    }))
    b = _block(tmp_path, "TOP",
               {"m": {"cell_name": "M", "location_x": 0, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0, contour_backend="pixel")
    assert pd_._ensure_pixel_area("TOP", pd_.contour_gap) > 0
    assert math.isnan(pd_.density_for("TOP"))


def test_pixel_density_formula_and_whole_die_area_include_macros(tmp_path):
    cell = tmp_path / "cell_macro_mix.json"
    cell.write_text(json.dumps({
        "M": {"area": 16, "size_x": 4, "size_y": 4, "is_macro": True},
        "S": {"area": 4, "size_x": 2, "size_y": 2},
    }))
    inst = {f"s{i}": {"cell_name": "S", "location_x": x, "location_y": y}
            for i, (x, y) in enumerate([(x, y) for x in (0, 2, 4, 6)
                                        for y in (0, 2, 4, 6)])}
    inst["m"] = {"cell_name": "M", "location_x": 12, "location_y": 12}
    b = _block(tmp_path, "TOP", inst, boundary=[(0, 0), (20, 20)])

    pixel = build_physical([b], str(cell), grid_size=4.0, contour_backend="pixel")
    exact = build_physical([b], str(cell), grid_size=4.0, contour_backend="exact")
    sl = pixel._slice_for("TOP")
    phys = pixel._is_phys_only[sl]
    box_area = pixel._box_area[sl]
    mac = float(box_area[pixel._is_macro[sl] & ~phys].sum())
    non = float(box_area[~pixel._is_macro[sl] & ~phys].sum())
    pixel_area = pixel._ensure_pixel_area("TOP", pixel.contour_gap)
    expected = min(1.0, non / (pixel_area - mac))
    assert pixel.density_for("TOP") == pytest.approx(expected)
    assert abs(pixel_area - exact._ensure_area("TOP", exact.contour_gap)) / exact._ensure_area(
        "TOP", exact.contour_gap) <= 0.03

# -- cleanup and lazy imports --------------------------------------------------------

def test_product_locks_are_released_after_each_request(tmp_path):
    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _block(tmp_path, "TOP",
               {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0},
                "b": {"cell_name": "C1", "location_x": 5, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    pd_ = build_physical([b], str(cell), grid_size=4.0)
    for path in ("TOP", "TOP/a", "TOP/b"):
        pd_.density_for(path)
        pd_.contour_for(path)
        assert pd_._product_locks == {}


def test_pixel_backend_does_not_import_shapely(tmp_path):
    import os
    import subprocess
    import sys

    cell = tmp_path / "cell.json"
    _cell(cell, "C1", area=4, size_x=2, size_y=2)
    b = _block(tmp_path, "TOP",
               {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
               boundary=[(0, 0), (20, 20)])
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys\n"
        "from vlsi_viewer.physical import build_physical\n"
        f"pd_ = build_physical([{b!r}], {str(cell)!r}, grid_size=4.0)\n"
        "pd_.density_for('TOP')\n"
        "pd_.contour_for('TOP')\n"
        "print('shapely' in sys.modules)\n"
    )
    out = subprocess.check_output([sys.executable, "-c", code], text=True, cwd=repo)
    assert out.strip().splitlines()[-1] == "False"
