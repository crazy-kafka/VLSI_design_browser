"""Generate a realistic out-of-order CPU-cluster physical sample (~1.5M instances).

Top-level ``CPU_CLUSTER`` holds six larger cores in a 3x2 array (all four rotations
plus both axis flips), a ring of 16 cluster-level L2 slices with L2 SRAM banks, and
uncore logic. Each core models a modern superscalar pipeline:

    CORE -> IFU (BPU -> BTB/TAGE, IFETCH -> ICACHE/ITAG)
         -> OOO (DECODE, RENAME, DISPATCH)
         -> IEX (ISSUE_QUEUE, REGFILE, BYPASS, BRU, ALU)
         -> LSU (L1D, LDST)

The cell library is enriched from the vendored Nangate45 open-source library naming
and adds drive/Vt variants, sequential/clock cells, physical-only cells and three
memory-macro sizes. ``place_std_rows`` keeps the earlier distributed-whitespace
placement so the density map remains a realistic utilisation field.

Run:  python sample_data/physical/generate_physical.py
"""
import json
import math
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(os.path.dirname(HERE))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)


# ---------------------------------------------------------------------------
# Cell library (Nangate45-style names/classes, site height 1.0)
# ---------------------------------------------------------------------------

CELLS = {}


def _cell(name, width, height=1.0, **attrs):
    drive = int(attrs.pop("drive_size", 1))
    vt = attrs.pop("vt", "SVT")
    d = {"area": round(width * height, 3), "size_x": float(width),
         "size_y": float(height), "drive_size": drive}
    d["is_" + vt] = True
    d.update(attrs)
    CELLS[name] = d


def _comb(name, width, drive=1, vt="SVT"):
    _cell(name, width, drive_size=drive, vt=vt, is_combinational_cell=True)


def _seq(name, width, drive=1, vt="SVT", **attrs):
    _cell(name, width, drive_size=drive, vt=vt, is_register_cell=True,
          register_bit_count=1, **attrs)


def _clock(name, width, drive=2, vt="LVT", inverter=False):
    _cell(name, width, drive_size=drive, vt=vt, is_clock_cell=True,
          is_inverter=inverter, is_buffer=not inverter)


# Inverters / buffers / clock cells
for _n, _w, _d, _vt in (("INV_X1", 0.4, 1, "SVT"), ("INV_X2", 0.6, 2, "LVT"),
                        ("INV_X4", 0.8, 4, "ULVT")):
    _cell(_n, _w, drive_size=_d, vt=_vt, is_inverter=True)
for _n, _w, _d, _vt in (("BUF_X1", 0.6, 1, "SVT"), ("BUF_X2", 0.8, 2, "LVT"),
                        ("BUF_X4", 1.2, 4, "LVT"), ("BUF_X8", 2.0, 8, "ULVT")):
    _cell(_n, _w, drive_size=_d, vt=_vt, is_buffer=True)
_clock("CLKBUF_X2", 0.8, 2)
_clock("CLKBUF_X4", 1.2, 4)
_clock("CLKINV_X2", 0.6, 2, inverter=True)

# Combinational logic
_comb("NAND2_X1", 0.8, 1, "SVT")
_comb("NAND2_X2", 1.2, 2, "LVT")
_comb("NAND3_X1", 1.0, 1, "SVT")
_comb("NAND4_X1", 1.4, 1, "LVT")
_comb("NOR2_X1", 0.8, 1, "SVT")
_comb("NOR2_X2", 1.2, 2, "LVT")
_comb("NOR3_X1", 1.0, 1, "SVT")
_comb("NOR4_X1", 1.4, 1, "LVT")
_comb("AND2_X1", 1.0, 1, "SVT")
_comb("AND3_X1", 1.2, 1, "LVT")
_comb("AND4_X1", 1.6, 1, "LVT")
_comb("OR2_X1", 1.0, 1, "SVT")
_comb("OR3_X1", 1.2, 1, "LVT")
_comb("OR4_X1", 1.6, 1, "LVT")
_comb("XOR2_X1", 1.4, 1, "ULVT")
_comb("XNOR2_X1", 1.4, 1, "ULVT")
_comb("XOR3_X1", 1.8, 1, "ULVT")
_comb("AOI21_X1", 0.8, 1, "SVT")
_comb("AOI22_X1", 1.0, 1, "LVT")
_comb("OAI21_X1", 0.8, 1, "SVT")
_comb("OAI22_X1", 1.0, 1, "LVT")
_comb("MUX2_X1", 1.2, 1, "LVT")
_comb("MUX2_X2", 1.6, 2, "ULVT")
_comb("MUX4_X1", 2.0, 1, "LVT")
_comb("FA_X1", 2.4, 1, "LVT")
_comb("HA_X1", 1.6, 1, "SVT")

# Sequential and clock gating
_seq("DFF_X1", 1.6, 1, "SVT")
_seq("DFF_X2", 2.0, 2, "LVT")
_seq("DFFR_X1", 1.8, 1, "SVT")
_seq("DFFS_X1", 1.8, 1, "SVT")
_seq("SDFF_X1", 2.2, 1, "LVT")
_seq("EDFF_X1", 2.2, 1, "LVT")
_cell("DLH_X1", 1.4, vt="SVT", is_pulse_latch=True)
_cell("DLL_X1", 1.4, vt="SVT", is_pulse_latch=True)
for _n, _w, _d in (("ICG_X1", 1.0, 1), ("ICG_X2", 1.4, 2)):
    _cell(_n, _w, drive_size=_d, vt="LVT", is_clock_cell=True,
          is_integrated_clock_gating_cell=True)

# Physical-only cells
for _n, _w in (("TAP_X1", 0.6), ("DCAP_X2", 1.2),
               ("FILL_X1", 0.4), ("FILL_X2", 0.8), ("FILL_X4", 1.6)):
    _cell(_n, _w, is_physical_only=True)

# Memory macros
CELLS["SRAM_S"] = {"area": 320.0, "size_x": 20.0, "size_y": 16.0,
                   "is_macro": True, "is_sram": True}
CELLS["SRAM"] = {"area": 1280.0, "size_x": 40.0, "size_y": 32.0,
                 "is_macro": True, "is_sram": True}
CELLS["L2_MEM"] = {"area": 1620.0, "size_x": 45.0, "size_y": 36.0,
                   "is_macro": True, "is_sram": True}


def _pool(spec):
    return [name for name, weight in spec for _ in range(weight)]


STD_POOL = _pool([
    ("INV_X1", 4), ("INV_X2", 3), ("BUF_X2", 4), ("BUF_X4", 2),
    ("NAND2_X1", 5), ("NAND2_X2", 3), ("NOR2_X1", 5), ("NOR2_X2", 3),
    ("AND2_X1", 4), ("OR2_X1", 4), ("AOI21_X1", 3), ("OAI21_X1", 3),
    ("AOI22_X1", 2), ("OAI22_X1", 2), ("XOR2_X1", 3), ("MUX2_X1", 4),
    ("FA_X1", 1), ("HA_X1", 1), ("DFF_X1", 5), ("DFF_X2", 3),
    ("DFFR_X1", 1), ("SDFF_X1", 1), ("EDFF_X1", 1),
    ("CLKBUF_X2", 2), ("ICG_X1", 1), ("TAP_X1", 1),
])
POOLS = {
    "datapath": _pool([("XOR2_X1", 6), ("XNOR2_X1", 3), ("XOR3_X1", 2),
                       ("MUX2_X1", 6), ("MUX2_X2", 3), ("MUX4_X1", 3),
                       ("FA_X1", 4), ("HA_X1", 2), ("AND2_X1", 3),
                       ("OR2_X1", 3), ("NAND2_X1", 4), ("NOR2_X1", 3),
                       ("BUF_X4", 2), ("INV_X2", 3), ("DFF_X1", 2)]),
    "control": _pool([("NAND2_X1", 6), ("NOR2_X1", 6), ("AOI21_X1", 5),
                      ("OAI21_X1", 5), ("AOI22_X1", 4), ("OAI22_X1", 4),
                      ("NAND3_X1", 3), ("NOR3_X1", 3), ("AND3_X1", 2),
                      ("OR3_X1", 2), ("INV_X1", 4), ("BUF_X2", 4),
                      ("DFF_X1", 3), ("DFFR_X1", 1), ("CLKBUF_X2", 1)]),
    "register": _pool([("DFF_X1", 8), ("DFF_X2", 5), ("DFFR_X1", 2),
                       ("DFFS_X1", 1), ("SDFF_X1", 2), ("EDFF_X1", 2),
                       ("DLH_X1", 1), ("DLL_X1", 1), ("MUX2_X1", 3),
                       ("CLKBUF_X2", 2), ("ICG_X1", 1), ("BUF_X2", 3)]),
    "cache_ctrl": _pool([("NAND2_X1", 5), ("NOR2_X1", 5), ("AOI21_X1", 3),
                         ("OAI21_X1", 3), ("DFF_X1", 3), ("DFF_X2", 2),
                         ("BUF_X2", 4), ("INV_X1", 4), ("CLKBUF_X2", 2),
                         ("MUX2_X1", 2), ("TAP_X1", 1)]),
    "bpu": _pool([("NAND2_X1", 5), ("NOR2_X1", 5), ("XOR2_X1", 4),
                  ("AOI21_X1", 4), ("OAI21_X1", 4), ("MUX2_X1", 4),
                  ("DFF_X1", 4), ("DFF_X2", 2), ("INV_X1", 4),
                  ("BUF_X2", 4), ("ICG_X1", 1), ("CLKBUF_X2", 2)]),
}
MEAN_STD_W = sum(CELLS[n]["size_x"] for n in STD_POOL) / len(STD_POOL)

# ---------------------------------------------------------------------------
# Floorplan constants
# ---------------------------------------------------------------------------
CORE_SIZE = 640.0
MARGIN = 20.0
CORE_GAP = 220.0
CORES_X, CORES_Y = 3, 2
L2_W, L2_H = 200.0, 200.0
UNCORE_W, UNCORE_H = 200.0, 180.0
L2_SLICES = 16

SITE = 0.2
ROW_H = 1.0


def die_size():
    return (CORES_X * CORE_SIZE + (CORES_X - 1) * CORE_GAP + 2 * MARGIN,
            CORES_Y * CORE_SIZE + (CORES_Y - 1) * CORE_GAP + 2 * MARGIN)


def core_placements():
    """(instance key, orient, x, y) for the 3x2 core array."""
    out = []
    for row, row_orients in enumerate((("N", "W", "S"), ("E", "FN", "FS"))):
        for col, orient in enumerate(row_orients):
            out.append((f"core_{row * CORES_X + col}", orient,
                        MARGIN + col * (CORE_SIZE + CORE_GAP),
                        MARGIN + row * (CORE_SIZE + CORE_GAP)))
    return out


# ---------------------------------------------------------------------------
# Placement helpers (non-overlapping by construction)
# ---------------------------------------------------------------------------

def _activity(x, y, phase):
    v = (0.70
         + 0.16 * math.sin(x / 53.0 + phase)
         + 0.13 * math.sin(y / 27.0 + 2.1)
         + 0.09 * math.sin((x + y) / 29.0 + 1.3)
         + 0.06 * math.sin(x / 11.0 + 0.4))
    return min(1.0, max(0.0, v))


def _row_util(x, y, phase):
    return min(0.95, max(0.15, 0.20 + 0.70 * _activity(x, y, phase)))


def _attrs(name, rng):
    cell = CELLS.get(name, {})
    width = float(cell.get("size_x", 1.0))
    vt = 0.65 if cell.get("is_ULVT") else 0.82 if cell.get("is_LVT") else 1.0
    return {
        "cell_name": name,
        "orient": "N",
        "leakage_power": round(0.015 * width * vt * rng.uniform(0.7, 1.3), 4),
        "dynamic_power": round(0.03 * width * rng.uniform(0.6, 1.4), 4),
    }


def _row_segments(x0, w, y, blocked):
    segs = [(x0, x0 + w)]
    for bx0, by0, bx1, by1 in blocked:
        if by1 <= y or by0 >= y + ROW_H:
            continue
        trimmed = []
        for s0, s1 in segs:
            if bx1 <= s0 or bx0 >= s1:
                trimmed.append((s0, s1))
            else:
                if bx0 > s0:
                    trimmed.append((s0, bx0))
                if bx1 < s1:
                    trimmed.append((bx1, s1))
        segs = trimmed
    return segs


def place_std_rows(cells, x0, y0, w, h, blocked=(), phase=0.0, rng=random):
    placed = []
    top = y0 + h
    y = y0
    i = 0
    while i < len(cells) and y + ROW_H <= top:
        for s0, s1 in _row_segments(x0, w, y, blocked):
            x = s0
            owed = 0.0
            while i < len(cells):
                name = cells[i]
                sx = max(SITE, round(CELLS[name]["size_x"] / SITE) * SITE)
                if x + sx > s1:
                    break
                placed.append((name, x, y, ("N", "FN")[i % 2]))
                x += sx
                i += 1
                owed += (1.0 - _row_util(x, y, phase)) * sx
                sites = int(owed / SITE)
                if sites > 0:
                    sites = max(1, sites + rng.choice((-1, 0, 0, 1)))
                    x += sites * SITE
                    owed -= sites * SITE
        y += ROW_H
    return placed, len(cells) - i


def place_macro_grid(cell, cols, rows, x0, y0, gap=2.0, orient="N"):
    w, h = CELLS[cell]["size_x"], CELLS[cell]["size_y"]
    return [(cell, x0 + c * (w + gap), y0 + r * (h + gap), orient)
            for r in range(rows) for c in range(cols)]


def _insts(prefix, placed, rng):
    out = {}
    for k, (name, x, y, orient) in enumerate(placed):
        attrs = _attrs(name, rng)
        attrs["orient"] = orient
        attrs["location_x"] = round(x, 3)
        attrs["location_y"] = round(y, 3)
        out[f"{prefix}_{k}"] = attrs
    return out


def _write(path, data, indent=None):
    with open(os.path.join(HERE, path), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=indent)


def _rect_poly(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


# ---------------------------------------------------------------------------
# Block builders
# ---------------------------------------------------------------------------

def leaf_block(name, w, h, n_std, macros, pool, phase, rng):
    blocked = [(x, y, x + CELLS[m]["size_x"], y + CELLS[m]["size_y"])
               for m, x, y, _o in macros]
    cells = [rng.choice(POOLS[pool]) for _ in range(n_std)]
    std, dropped = place_std_rows(cells, 0.0, 0.0, w, h, blocked=blocked,
                                  phase=phase, rng=rng)
    assert not dropped, f"{name}: {dropped} std cells did not fit in {w}x{h}"
    insts = _insts("std", std, rng)
    insts.update(_insts("mem", macros, rng))
    return {"top_name": name, "boundary": _rect_poly(0, 0, w, h),
            "instances": insts}


def composite_block(name, w, h, children, rng):
    insts = {}
    for key, child, x, y, orient in children:
        attrs = _attrs(child, rng)
        attrs.update(cell_name=child, orient=orient,
                     location_x=round(float(x), 3),
                     location_y=round(float(y), 3))
        insts[key] = attrs
    return {"top_name": name, "boundary": _rect_poly(0, 0, w, h),
            "instances": insts}


def build_leaf_blocks(rng):
    spec = {
        "BTB": (135, 240, 20000, [("SRAM_S", 2, 2, 8, 8)], "bpu", 0.2),
        "TAGE": (135, 240, 20000, [("SRAM_S", 2, 3, 8, 8)], "bpu", 1.1),
        "ICACHE": (220, 240, 30000, [("SRAM", 2, 2, 8, 8)], "cache_ctrl", 2.2),
        "ITAG": (150, 240, 22000, [("SRAM_S", 2, 1, 8, 8)], "cache_ctrl", 3.0),
        "DECODE": (200, 150, 20000, [], "control", 0.7),
        "RENAME": (210, 150, 14000, [], "register", 1.6),
        "DISPATCH": (230, 150, 23000, [], "control", 2.5),
        "ISSUE_QUEUE": (145, 125, 7500, [("SRAM_S", 2, 1, 6, 6)],
                        "register", 3.3),
        "REGFILE": (150, 125, 7500, [("SRAM_S", 2, 2, 6, 6)],
                    "register", 4.1),
        "BYPASS": (155, 125, 10000, [], "datapath", 0.9),
        "BRU": (170, 125, 10000, [], "datapath", 1.9),
        "ALU": (280, 125, 16000, [], "datapath", 2.8),
        "L1D": (190, 125, 12000, [("SRAM", 2, 2, 8, 8)], "cache_ctrl", 3.6),
        "LDST": (190, 125, 15000, [], "control", 4.5),
        "L2_SLICE": (L2_W, L2_H, 18000, [("L2_MEM", 4, 2, 7, 8)],
                     "cache_ctrl", 5.0),
        "UNCORE": (UNCORE_W, UNCORE_H, 14000, [], "control", 5.8),
    }
    out = {}
    for name, (w, h, n, macro_specs, pool, phase) in spec.items():
        macros = []
        for mcell, cols, rows, x0, y0 in macro_specs:
            macros.extend(place_macro_grid(mcell, cols, rows, x0, y0))
        out[name] = leaf_block(name, w, h, n, macros, pool, phase, rng)
    return out


def build(seed=0):
    rng = random.Random(seed)
    blocks = build_leaf_blocks(rng)
    blocks["BPU"] = composite_block("BPU", 270, 240, [
        ("btb", "BTB", 0, 0, "N"), ("tage", "TAGE", 135, 0, "N")], rng)
    blocks["IFETCH"] = composite_block("IFETCH", 370, 240, [
        ("icache", "ICACHE", 0, 0, "N"), ("itag", "ITAG", 220, 0, "N")], rng)
    blocks["IFU"] = composite_block("IFU", 640, 240, [
        ("bpu", "BPU", 0, 0, "N"), ("ifetch", "IFETCH", 270, 0, "N")], rng)
    blocks["OOO"] = composite_block("OOO", 640, 150, [
        ("decode", "DECODE", 0, 0, "N"), ("rename", "RENAME", 200, 0, "N"),
        ("dispatch", "DISPATCH", 410, 0, "N")], rng)
    blocks["IEX"] = composite_block("IEX", 450, 250, [
        ("issue_queue", "ISSUE_QUEUE", 0, 125, "N"),
        ("regfile", "REGFILE", 145, 125, "N"),
        ("bypass", "BYPASS", 295, 125, "N"),
        ("bru", "BRU", 0, 0, "N"), ("alu", "ALU", 170, 0, "N")], rng)
    blocks["LSU"] = composite_block("LSU", 190, 250, [
        ("l1d", "L1D", 0, 125, "N"), ("ldst", "LDST", 0, 0, "N")], rng)
    blocks["CORE"] = composite_block("CORE", CORE_SIZE, CORE_SIZE, [
        ("ifu", "IFU", 0, 400, "N"), ("ooo", "OOO", 0, 250, "N"),
        ("iex", "IEX", 0, 0, "N"), ("lsu", "LSU", 450, 0, "N")], rng)

    width, height = die_size()
    top_insts = {}
    for key, orient, x, y in core_placements():
        attrs = _attrs("CORE", rng)
        attrs.update(cell_name="CORE", orient=orient,
                     location_x=round(x, 3), location_y=round(y, 3))
        top_insts[key] = attrs

    # 12 L2 slices across the horizontal band between the core rows.
    band_y = MARGIN + CORE_SIZE + (CORE_GAP - L2_H) / 2.0
    x0 = (width - 12 * L2_W) / 2.0
    l2_index = 0
    for k in range(12):
        key = f"l2_{l2_index}"
        attrs = _attrs("L2_SLICE", rng)
        attrs.update(cell_name="L2_SLICE", orient="N",
                     location_x=round(x0 + k * L2_W, 3),
                     location_y=round(band_y, 3))
        top_insts[key] = attrs
        l2_index += 1

    # Two vertical gap columns: two L2 slices + one uncore block per gap.
    for gap_col in (0, 1):
        gx = MARGIN + CORE_SIZE + gap_col * (CORE_SIZE + CORE_GAP)
        sx = gx + (CORE_GAP - L2_W) / 2.0
        for k, y in enumerate((MARGIN + 15.0,
                               MARGIN + CORE_SIZE - L2_H - 15.0)):
            key = f"l2_{l2_index}"
            attrs = _attrs("L2_SLICE", rng)
            attrs.update(cell_name="L2_SLICE", orient="N",
                         location_x=round(sx, 3), location_y=round(y, 3))
            top_insts[key] = attrs
            l2_index += 1
        uy = MARGIN + (CORE_SIZE - UNCORE_H) / 2.0
        attrs = _attrs("UNCORE", rng)
        attrs.update(cell_name="UNCORE", orient="N",
                     location_x=round(sx, 3), location_y=round(uy, 3))
        top_insts[f"uncore_{gap_col}"] = attrs

    top = {"top_name": "CPU_CLUSTER",
           "boundary": _rect_poly(0, 0, width, height),
           "instances": top_insts}
    return blocks, top


BLOCK_NAMES = [
    "BTB", "TAGE", "BPU", "ICACHE", "ITAG", "IFETCH", "IFU",
    "DECODE", "RENAME", "DISPATCH", "OOO",
    "ISSUE_QUEUE", "REGFILE", "BYPASS", "BRU", "ALU", "IEX",
    "L1D", "LDST", "LSU", "CORE", "L2_SLICE", "UNCORE",
]


def block_files():
    """Every block JSON passed to the CLI/benchmarks (instance_info first)."""
    return ["instance_info.json"] + [f"{name}.json" for name in BLOCK_NAMES]


def _expand_count(insts, blocks):
    total = 0
    for attrs in insts.values():
        if attrs["cell_name"] in blocks:
            total += _expand_count(blocks[attrs["cell_name"]], blocks)
        else:
            total += 1
    return total


def _required_hierarchy_paths():
    req = []
    for core in ("core_0", "core_5"):
        for sub in ("ifu/bpu/btb", "ifu/bpu/tage", "ifu/ifetch/icache",
                    "ifu/ifetch/itag", "ooo/decode", "ooo/rename",
                    "ooo/dispatch", "iex/issue_queue", "iex/regfile",
                    "iex/bypass", "iex/bru", "iex/alu", "lsu/l1d",
                    "lsu/ldst"):
            req.append(f"CPU_CLUSTER/{core}/{sub}/")
    req += [f"CPU_CLUSTER/l2_{k}/" for k in (0, 12, 15)]
    return req


def main():
    rng = random.Random(0)
    blocks, top = build()
    _write("cell_info.json", CELLS, indent=2)
    for name in BLOCK_NAMES:
        _write(f"{name}.json", blocks[name], indent=2)
    _write("instance_info.json", top, indent=None)
    with open(os.path.join(HERE, "block_files.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(block_files()) + "\n")

    refs = {b["top_name"]: b["instances"] for b in blocks.values()}
    expanded = _expand_count(top["instances"], refs)
    width, height = die_size()
    print("wrote physical sample:")
    print(f"  files: {len(block_files())} block files + cell_info.json")
    print(f"  block types         : {len(BLOCK_NAMES)}")
    print(f"  expanded instances  : {expanded:,}")
    print(f"  die                 : {width:g} x {height:g}")
    verify()


def verify():
    try:
        from vlsi_viewer.physical import build_physical
    except ImportError:
        print("  verify: vlsi_viewer not importable; skipped")
        return
    import numpy as np

    paths = [os.path.join(HERE, f) for f in block_files()]
    pd_ = build_physical(paths, os.path.join(HERE, "cell_info.json"))

    n = len(pd_._geom)
    x0, y0, x1, y1 = pd_.extent
    total_area = float(pd_._box_area.sum())
    avg = total_area / ((x1 - x0) * (y1 - y0))
    dens = pd_.density
    dmax = float(dens.max())
    vals = dens[dens > 0.0]
    saturated = float((vals >= 0.99).mean())
    midrange = float(((vals >= 0.2) & (vals <= 0.95)).mean())
    distinct = len(np.unique(np.round(vals, 4)))
    roughness = float(np.abs(np.diff(dens, axis=1))[dens[:, 1:] > 0].mean())

    paths_set = set(map(str, pd_._leaf_paths))
    missing = [p for p in _required_hierarchy_paths()
               if not any(q.startswith(p) for q in paths_set)]
    l2_mem = sum(1 for i in range(n)
                 if pd_._is_macro[i]
                 and "/l2_" in str(pd_._leaf_paths[i]))

    print(f"  verify: {n:,} leaf boxes, avg density {avg:.3f}, max bin {dmax:.3f}")
    print(f"  verify: {vals.size:,} occupied bins -> {100 * saturated:.1f}% saturated, "
          f"{100 * midrange:.1f}% mid-range, {distinct} distinct values, "
          f"roughness {roughness:.3f}")
    print(f"  verify: L2 memory macros {l2_mem}, required hierarchy missing {len(missing)}")

    assert 1_350_000 <= n <= 1_750_000, f"instance count {n:,} out of range"
    assert not missing, f"missing hierarchy paths: {missing[:3]}"
    assert l2_mem >= 64, f"only {l2_mem} cluster-level L2 memory macros"
    assert 0.55 <= avg <= 0.65, f"avg density {avg:.3f} not ~0.60"
    assert dmax <= 1.0 + 1e-9, f"max density {dmax} exceeds 1.0"
    assert dmax > 0.85, f"no dense bins (max {dmax})"
    assert float(dens.min()) < 0.05, "no empty bins (no density variety)"
    assert saturated < 0.40, (
        f"{100 * saturated:.1f}% of occupied bins are fully packed")
    assert midrange > 0.45, (
        f"only {100 * midrange:.1f}% of occupied bins land mid-range")
    assert distinct > 30, f"only {distinct} distinct density values"
    assert roughness < 0.12, f"bin-to-bin roughness {roughness:.3f}"
    print("  verify: OK")


if __name__ == "__main__":
    main()
