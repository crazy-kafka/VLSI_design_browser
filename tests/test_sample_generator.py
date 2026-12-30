"""Placement invariants of the physical sample generator.

`sample_data/physical/generate_physical.py` is a standalone script, so it is loaded
by path here. These guard the properties that make its density heat map read as a
real utilisation field rather than solid rectangles - a regression in any of them is
invisible in the extremes of the map (the old flat version passed `verify()`'s
max/min checks), so they are asserted directly on the placement.
"""
import importlib.util
import os
import random

import pytest

_GEN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "sample_data", "physical", "generate_physical.py")

# the IFU sub-block region, as build_subblock lays it out
REGION_W, REGION_H = 170.0, 67.2


@pytest.fixture(scope="module")
def gp():
    spec = importlib.util.spec_from_file_location("generate_physical", _GEN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _place(gp, n=8000, seed=0, phase=0.4):
    rng = random.Random(seed)
    cells = [rng.choice(gp.STD_POOL) for _ in range(n)]
    return gp.place_std_rows(cells, 0.0, 0.0, REGION_W, REGION_H, phase=phase, rng=rng)


def _rows(gp, placed):
    """row y -> list of (x0, x1) spans."""
    rows = {}
    for name, x, y, _orient in placed:
        rows.setdefault(round(y, 6), []).append((x, x + gp.CELLS[name]["size_x"]))
    return rows


def test_placement_is_legal(gp):
    placed, dropped = _place(gp)
    assert dropped == 0
    assert len(placed) == 8000
    for name, x, y, _orient in placed:
        sx, sy = gp.CELLS[name]["size_x"], gp.CELLS[name]["size_y"]
        assert 0.0 <= x and x + sx <= REGION_W + 1e-9, f"{name} escapes the region in x"
        assert 0.0 <= y and y + sy <= REGION_H + 1e-9, f"{name} escapes the region in y"
        assert abs(x / gp.SITE - round(x / gp.SITE)) < 1e-9, f"{name} is off the site grid"
    for y, spans in _rows(gp, placed).items():
        spans.sort()
        for (a0, a1), (b0, b1) in zip(spans, spans[1:]):
            assert b0 >= a1 - 1e-9, f"cells overlap in row y={y}: {a1} > {b0}"


def test_whitespace_is_inside_rows_not_one_stripe(gp):
    """The old bug: one `util` stripe at a fixed x left every interior bin at 1.0."""
    placed, _ = _place(gp)
    rows = _rows(gp, placed)
    interior_holes = 0
    for spans in rows.values():
        order = sorted(spans)
        right_edge = max(x1 for _, x1 in order)
        for (_a0, a1), (b0, _b1) in zip(order, order[1:]):
            if b0 - a1 > 1e-9 and b0 < right_edge - 1e-9:
                interior_holes += 1
    # ~8000 cells over ~67 rows: a per-row constant here would be < 100
    assert interior_holes > 300, f"only {interior_holes} whitespace holes inside rows"


def test_the_committed_sample_shows_all_block_orientations(gp):
    """The quickstart demo must keep both axis flips (FN/FS) and all four rotations."""
    import json

    path = os.path.join(os.path.dirname(_GEN), "instance_info.json")
    with open(path, encoding="utf-8") as fh:
        top = json.load(fh)
    expected = {key: (orient, x, y) for key, orient, x, y in gp.core_placements()}
    cores = {key: attrs for key, attrs in top["instances"].items()
             if attrs["cell_name"] == "CORE"}
    assert set(cores) == set(expected)
    assert sorted(v["orient"] for v in cores.values()) == [
        "E", "FN", "FS", "N", "S", "W"]
    for key, (orient, x, y) in expected.items():
        attrs = cores[key]
        assert (attrs["orient"], attrs["location_x"], attrs["location_y"]) == (
            orient, x, y)


def _load_blocks():
    import json
    root = os.path.dirname(_GEN)
    with open(os.path.join(root, "block_files.txt"), encoding="utf-8") as fh:
        files = [line.strip() for line in fh if line.strip()]
    blocks = {}
    top = None
    for name in files:
        with open(os.path.join(root, name), encoding="utf-8") as fh:
            data = json.load(fh)
        if name == "instance_info.json":
            top = data
        else:
            blocks[data["top_name"]] = data["instances"]
    return files, top, blocks


def _hierarchy_paths(insts, blocks, prefix):
    out = []
    leaf_count = 0
    for key, attrs in insts.items():
        cell = attrs["cell_name"]
        if cell in blocks:
            path = f"{prefix}/{key}"
            out.append((path, cell))
            sub_paths, sub_leaves = _hierarchy_paths(blocks[cell], blocks, path)
            out.extend(sub_paths)
            leaf_count += sub_leaves
        else:
            leaf_count += 1
    return out, leaf_count


def test_committed_sample_is_a_ten_x_superscalar_cluster(gp):
    files, top, blocks = _load_blocks()
    assert files == gp.block_files()
    paths, leaves = _hierarchy_paths(top["instances"], blocks, "CPU_CLUSTER")
    assert 1_350_000 <= leaves <= 1_750_000
    assert leaves > 9 * 153_650
    node_paths = {path for path, _cell in paths}
    required = [
        "CPU_CLUSTER/core_0/ifu/bpu/btb",
        "CPU_CLUSTER/core_0/ifu/bpu/tage",
        "CPU_CLUSTER/core_0/ifu/ifetch/icache",
        "CPU_CLUSTER/core_0/ifu/ifetch/itag",
        "CPU_CLUSTER/core_0/ooo/decode",
        "CPU_CLUSTER/core_0/ooo/rename",
        "CPU_CLUSTER/core_0/ooo/dispatch",
        "CPU_CLUSTER/core_0/iex/issue_queue",
        "CPU_CLUSTER/core_0/iex/regfile",
        "CPU_CLUSTER/core_0/iex/bypass",
        "CPU_CLUSTER/core_0/iex/bru",
        "CPU_CLUSTER/core_0/iex/alu",
        "CPU_CLUSTER/core_0/lsu/l1d",
        "CPU_CLUSTER/core_0/lsu/ldst",
        "CPU_CLUSTER/l2_0",
        "CPU_CLUSTER/l2_15",
    ]
    assert set(required) <= node_paths
    l2_slices = [p for p, c in paths if c == "L2_SLICE"]
    assert len(l2_slices) == 16
    l2_banks = sum(1 for attrs in blocks["L2_SLICE"].values()
                   if attrs["cell_name"] == "L2_MEM")
    assert l2_banks == 8                      # 16 slices * 8 = 128 L2 memories


def test_committed_cell_family_is_richer_and_flagged(gp):
    import json

    root = os.path.dirname(_GEN)
    with open(os.path.join(root, "cell_info.json"), encoding="utf-8") as fh:
        cells = json.load(fh)
    std = [name for name, attrs in cells.items() if not attrs.get("is_macro")]
    assert len(std) >= 35
    assert cells["AOI21_X1"]["is_combinational_cell"] is True
    assert cells["SDFF_X1"]["is_register_cell"] is True
    assert cells["ICG_X1"]["is_integrated_clock_gating_cell"] is True
    assert cells["TAP_X1"]["is_physical_only"] is True
    assert cells["L2_MEM"]["is_macro"] and cells["L2_MEM"]["is_sram"]
    assert cells["SRAM_S"]["size_x"] < cells["SRAM"]["size_x"] < cells["L2_MEM"]["size_x"]


def test_bin_scale_fill_varies(gp):
    """Fill measured in heat-map-bin windows must span a wide range.

    The heat map samples 3.0-wide bins, so this mirrors what it renders. The old
    one-stripe layout held every interior bin at ~1.0 (spread ~0.15); a real
    utilisation field spans most of the range.
    """
    placed, _ = _place(gp, n=12000)
    assert placed
    BIN = 3.0
    filled = {}
    for name, x, y, _o in placed:
        key = (round(y, 6), int(x // BIN))
        filled[key] = filled.get(key, 0.0) + gp.CELLS[name]["size_x"]
    vals = [min(v / BIN, 1.0) for v in filled.values()]
    spread = max(vals) - min(vals)
    assert spread > 0.5, f"bin fill barely varies (spread {spread:.2f})"
    assert sum(v < 0.7 for v in vals) > 0.1 * len(vals), "almost no sparse bins"
    assert sum(v > 0.9 for v in vals) > 0.1 * len(vals), "almost no dense bins"
