#!/usr/bin/env python3
"""Reproducible benchmark for the opt-in C DEF parser extension (beta).

Generates small deterministic DEF fixtures, runs every workload in a fresh
subprocess for each backend (pure Python vs C) with an untimed warmup and timed
repeats, verifies output parity, and reports timing, throughput, fallback counts
and peak memory.  Run from any directory:

    python sample_data/bench_def_c_parser.py
    python sample_data/bench_def_c_parser.py --reps 5 --json bench.json
    python sample_data/bench_def_c_parser.py --include-jobs --jobs 2

The C extension must be built first (``python deploy_def_c_ext.py``).  The
default pure-Python DEF parser remains unchanged.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import gc
import hashlib
import io
import json
import logging
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "sample_data"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
logging.disable(logging.CRITICAL)

ALL = dict(parse_net=True, parse_specialnet=True, parse_ndr=True,
           parse_pin=True, parse_blockage=True)
NETS = dict(parse_net=True, parse_specialnet=True, parse_ndr=True)
IMPLS = ("python", "c")

# Small, deterministic sizes: big enough that C-vs-Python differences dominate
# process startup, small enough that a full run finishes in well under a minute.
COMPONENTS_N = 20_000
ROUTED_NETS = 2_000
ROUTED_SPECIAL_FORMS = 160
GIANT_FORMS = 20_000

MODELS = ["INV_X1_SVT", "BUF_X2_LVT", "NAND2_X1_ULVT", "SDF_X1_SVT",
          "NOR2_X1_LVT", "AOI21_X1_SVT", "FILL_8", "TAP_1"]
ORIENTS = ["N", "S", "E", "W", "FN", "FS", "FW", "FE"]


def _write_components(path: Path) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("VERSION 5.8 ;\nDESIGN bench_components ;\n"
                 "UNITS DISTANCE MICRONS 1000 ;\n"
                 "DIEAREA ( 0 0 ) ( 100000000 100000000 ) ;\n")
        fh.write(f"COMPONENTS {COMPONENTS_N} ;\n")
        for i in range(COMPONENTS_N):
            x = (i % 10000) * 1000
            y = (i // 10000) * 1000
            model = MODELS[i % len(MODELS)]
            if i % 17 == 0:
                fh.write(f"- u0/b0/inst_{i} {model} + UNPLACED ;\n")
            else:
                fh.write(f"- u0/b0/inst_{i} {model} + SOURCE DIST + "
                         f"PLACED ( {x} {y} ) {ORIENTS[i % len(ORIENTS)]} ;\n")
        fh.write("END COMPONENTS\nEND DESIGN\n")


def _header(design: str) -> str:
    return (
        "VERSION 5.8 ;\n"
        f"DESIGN {design} ;\n"
        "UNITS DISTANCE MICRONS 2000 ;\n"
        "DIEAREA ( 0 0 ) ( 520000 400000 ) ;\n"
        "TRACKS X 2000 DO 1857 STEP 280 LAYER M1 ;\n"
        "TRACKS Y 2000 DO 1428 STEP 280 LAYER M2 ;\n"
        "NONDEFAULTRULES 2 ;\n"
        "- CTS_2W2S\n  + LAYER M2 WIDTH 280 SPACING 280\n"
        "  + LAYER M3 WIDTH 280 SPACING 280\n  ;\n"
        "- PG_WIDE\n  + HARDSPACING\n"
        "  + LAYER M9 WIDTH 4800 SPACING 3200\n  ;\n"
        "END NONDEFAULTRULES\n"
    )


def _write_special_forms(fh, count: int) -> None:
    half = count // 2
    fh.write("  + ROUTED M9 4800 + SHAPE STRIPE ( 1000 1000 ) ( 1000 390000 )\n")
    for i in range(half):
        x = 2000 + (i % 1000) * 400
        y = 2000 + ((i // 1000) % 100) * 1000
        fh.write(f"  NEW M8 2000 + SHAPE STRIPE ( {x} {y} ) ( * {y + 400} )\n")
    for i in range(count - half):
        x = 1000 + (i % 500) * 500
        y = 1000 + (i % 200) * 500
        fh.write(f"  + VIA via1_2 N ( {x} {y} )\n")


def _write_routed_mixed(path: Path) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_header("bench_mixed"))
        fh.write("COMPONENTS 4 ;\n")
        for i in range(4):
            fh.write(f"- u{i} {MODELS[i]} + SOURCE DIST + "
                     f"PLACED ( {1000 + i * 2000} 1000 ) N ;\n")
        fh.write("END COMPONENTS\n")
        fh.write("PINS 2 ;\n"
                 "    - clk + NET clk + DIRECTION INPUT + USE SIGNAL\n"
                 "      + PORT\n"
                 "        + LAYER M2 ( -140 -140 ) ( 140 140 )\n"
                 "        + PLACED ( 2000 2000 ) N ;\n"
                 "    - out + NET out + DIRECTION OUTPUT + USE SIGNAL\n"
                 "      + PORT\n"
                 "        + LAYER M3 ( -140 -140 ) ( 140 140 )\n"
                 "        + PLACED ( 4000 4000 ) S ;\n"
                 "END PINS\n")
        fh.write("BLOCKAGES 1 ;\n"
                 "    - LAYER M4 RECT ( 1000 1000 ) ( 2000 2000 ) ;\n"
                 "END BLOCKAGES\n")
        fh.write("SPECIALNETS 2 ;\n")
        fh.write("- VDD ( * VDD ) + USE POWER\n")
        _write_special_forms(fh, ROUTED_SPECIAL_FORMS)
        fh.write("  ;\n")
        fh.write("- VSS ( * VSS ) + USE GROUND\n"
                 "  + ROUTED M7 2400 + SHAPE FOLLOWPIN ( 0 0 ) ( 100000 0 ) ;\n")
        fh.write("END SPECIALNETS\n")
        fh.write(f"NETS {ROUTED_NETS} ;\n")
        for i in range(ROUTED_NETS):
            x = 1000 + (i % 500) * 300
            y = 1000 + ((i // 500) % 200) * 500
            x2 = x + 800
            y2 = y + 600
            x3 = x2 + 400
            y3 = y2 + 400
            rule = " + NONDEFAULTRULE CTS_2W2S" if i % 11 == 0 else ""
            if i % 7 == 0:
                wiring = (f"  + ROUTED M1 ( {x} {y} ) ( {x2} {y} ) "
                          f"VIRTUAL ( {x2} {y2} ) ( {x3} {y2} )\n"
                          f"  NEW M2 ( {x3} {y2} ) VIA12 N ( {x3} {y3} ) "
                          f"RECT ( -50 -50 50 50 ) ( {x2} {y3} ) ;\n")
            elif i % 50 == 0:
                wiring = (f"  + ROUTED M1 ( {x} {y} ) ( {x2} {y} ) ( {x2} {y2} )\n"
                          f"  NEW M2 ( {x2} {y2} ) ( {x3} {y3} ) ;\n")
            else:
                wiring = (f"  + ROUTED M1 ( {x} {y} ) ( {x2} {y} ) ( {x2} {y2} )\n"
                          f"  NEW M2 ( {x2} {y2} ) VIA12 N ( {x3} {y2} ) ( {x3} {y3} ) ;\n")
            fh.write(f"- net_{i} ( u{i % 4} A ){rule}\n{wiring}")
            if i % 13 == 0:
                fh.write(f"- extra_{i} ( PIN clk ) + ROUTED M3 ( {x} {y} ) ( * {y3} ) ;\n")
        fh.write("END NETS\nEND DESIGN\n")


def _write_giant_specialnet(path: Path) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_header("bench_giant"))
        fh.write("COMPONENTS 1 ;\n- u1 INV_X1_SVT + PLACED ( 0 0 ) N ;\nEND COMPONENTS\n")
        fh.write("SPECIALNETS 1 ;\n- VDD ( * VDD ) + USE POWER\n")
        _write_special_forms(fh, GIANT_FORMS)
        fh.write("  ;\nEND SPECIALNETS\nEND DESIGN\n")


def write_fixtures(directory: Path) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    paths = {
        "components": directory / "components.def",
        "routed_mixed": directory / "routed_mixed.def",
        "giant_specialnet": directory / "giant_specialnet.def",
    }
    _write_components(paths["components"])
    _write_routed_mixed(paths["routed_mixed"])
    _write_giant_specialnet(paths["giant_specialnet"])
    manifest = {}
    for name, path in paths.items():
        raw = path.read_bytes()
        manifest[name] = {
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    return manifest


def _workloads(include_jobs: bool, jobs: int) -> dict:
    w = {
        "components_parse": dict(
            mode="parser", fixture="components", options={}, reps=5),
        "components_convert": dict(
            mode="convert", fixture="components", options={}, reps=5),
        "routed_mixed_parse": dict(
            mode="parser", fixture="routed_mixed", options=ALL, reps=3),
        "routed_mixed_stream": dict(
            mode="stream", fixture="routed_mixed", options={}, reps=3),
        "routed_mixed_parse_def_stream": dict(
            mode="parse_def", fixture="routed_mixed", options={}, reps=3),
        "giant_specialnet_parse": dict(
            mode="parser", fixture="giant_specialnet", options=NETS, reps=3),
        "metal_sample": dict(
            mode="metal", path=SAMPLE / "metal" / "sub.def", options={}, reps=3),
    }
    if include_jobs:
        w[f"metal_sample_jobs{jobs}"] = dict(
            mode="metal", path=SAMPLE / "metal" / "sub.def", options={},
            reps=2, jobs=jobs)
    return w


def peak_working_set_mb():
    try:
        if sys.platform == "win32":
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            k32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            if psapi.GetProcessMemoryInfo(
                    k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return pmc.PeakWorkingSetSize / (1024.0 * 1024.0)
        else:
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            # Linux reports KiB, macOS reports bytes.
            return peak / (1024.0 * 1024.0) if sys.platform == "darwin" else peak / 1024.0
    except Exception:
        pass
    return None


def _classes(backend):
    from vlsi_viewer.parsers.DEF.defParser import DefParser
    if backend == "python":
        return DefParser
    from vlsi_viewer.parsers.DEF.cparser import CDefParser
    return CDefParser


class CountingSink:
    def __init__(self):
        self.reset()

    def reset(self):
        self.rects = self.diagonals = self.polygons = 0
        self.checksum = 0.0

    def add_rects(self, layer_index, scope, x0, y0, x1, y1):
        self.rects += len(x0)
        self.checksum += float(x0.sum() + y0.sum() + x1.sum() + y1.sum())

    def add_diagonal(self, layer_index, scope, x0, y0, x1, y1, half):
        self.diagonals += 1
        self.checksum += float(x0 + y0 + x1 + y1 + half)

    def add_polygon(self, layer_index, scope, ring):
        self.polygons += 1
        self.checksum += float(ring.sum())


def _normalize(obj):
    if isinstance(obj, dict):
        return {str(k): _normalize(v) for k, v in
                sorted(obj.items(), key=lambda kv: str(kv[0]))}
    if isinstance(obj, (list, tuple)):
        return [_normalize(x) for x in obj]
    if isinstance(obj, (set, frozenset)):
        return sorted(_normalize(x) for x in obj)
    if isinstance(obj, float):
        return repr(obj)
    return obj


def _digest(obj) -> str:
    payload = json.dumps(_normalize(obj), sort_keys=True,
                         separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _parser_state_digest(parser) -> str:
    state = {
        "design": parser.designName,
        "db": parser.dbUnit(),
        "area": list(parser.getDieArea()),
        "shape": list(parser.shape()),
        "width": parser.getWidth(),
        "height": parser.getHeight(),
        "tracks": [(t.layer_name, t.direction, t.offset, t.step, t.mask,
                    t.num_tracks) for t in parser.getTracks()],
        "ndrs": {k: (v.rule_name, v.hardspacing,
                     {ln: (l.width, l.spacing, l.diagwidth, l.wireext)
                      for ln, l in v.layers.items()}, list(v.unparsed))
                 for k, v in parser.getNdrRules().items()},
        "pins": [(x.pin_name, x.direction, x.layer, x.pstatus,
                  x.pos_x, x.pos_y, x.orient) for x in parser.getAllPins()],
        "blockages": [(b.layer_name, b.shape_type, list(b.pts))
                      for b in parser.getBlockages()],
        "components": [(c.comp_name, c.model_name, c.source, c.pstatus,
                        c.pos_x, c.pos_y, c.orient)
                       for c in parser.getAllComponents()],
        "nets": [(n.net_name, list(n.connect_pins), n.is_special, n.use,
                  n.via_points, dict(n.via_points_by_layer), n.virtual_points,
                  list(n.rects),
                  [(w.layer_name, w.rule, w.from_pt, w.to_pt, w.via, w.via_orient)
                   for w in n.wiring],
                  [(s.layer_name, s.width, s.x0, s.y0, s.e0, s.x1, s.y1, s.e1,
                    s.via, s.via_orient, s.shape) for s in n.swiring],
                  [(q.layer_name, list(q.pts)) for q in n.polygons])
                 for n in parser.getAllNets()],
        "stats": parser.getStats(),
    }
    return _digest(state)


def _worker(backend: str, workload_name: str, fixture_dir: str,
            jobs_override=None, reps_override=None) -> dict:
    from vlsi_viewer.parsers.DEF import cparser
    from vlsi_viewer.parsers.convert import instance_info_from_def
    from vlsi_viewer.parsers.routing import ShapeStream, TechRouting, parse_def
    from vlsi_viewer.metal import build_metal

    workloads = _workloads(True, jobs_override or 2)
    if reps_override:
        for item in workloads.values():
            item["reps"] = reps_override
    w = workloads[workload_name]
    mode = w["mode"]
    options = dict(w["options"])
    if "fixture" in w:
        path = str(Path(fixture_dir) / {
            "components": "components.def",
            "routed_mixed": "routed_mixed.def",
            "giant_specialnet": "giant_specialnet.def",
        }[w["fixture"]])
    else:
        path = str(w["path"])
    cls = _classes(backend)
    if backend == "c":
        cparser.reset_stats()

    sink_counts = {"nets": 0, "wiring": 0, "swiring": 0, "via_points": 0,
                   "virtual_points": 0, "polygons": 0, "rects": 0}
    sink_obj = CountingSink()
    tech = None
    if mode == "parse_def":
        with contextlib.redirect_stdout(io.StringIO()):
            tech = TechRouting.read([str(SAMPLE / "metal" / "tech.lef")])

    def reset_sink():
        for key in sink_counts:
            sink_counts[key] = 0
        sink_obj.reset()

    def sink(net, db_unit, ndrs):
        sink_counts["nets"] += 1
        sink_counts["wiring"] += len(net.wiring)
        sink_counts["swiring"] += len(net.swiring)
        sink_counts["via_points"] += net.via_points
        sink_counts["virtual_points"] += net.virtual_points
        sink_counts["polygons"] += len(net.polygons)
        sink_counts["rects"] += len(net.rects)

    if mode == "parser":
        def run():
            with contextlib.redirect_stdout(io.StringIO()):
                return cls(path, **options)
    elif mode == "convert":
        def run():
            with contextlib.redirect_stdout(io.StringIO()):
                return instance_info_from_def(path, def_parser=backend)
    elif mode == "stream":
        def run():
            reset_sink()
            with contextlib.redirect_stdout(io.StringIO()):
                return cls(path, parse_net=True, parse_specialnet=True,
                           parse_ndr=True, skip_comp=True, sink=sink)
    elif mode == "parse_def":
        def run():
            reset_sink()
            stream = ShapeStream(tech, sink_obj)
            with contextlib.redirect_stdout(io.StringIO()):
                result = parse_def(path, stream=stream, skip_components=True,
                                   def_parser=backend)
            stream.flush()
            run.stream = stream
            return result
    elif mode == "metal":
        jobs = int(w.get("jobs", 1))
        def run():
            with contextlib.redirect_stdout(io.StringIO()):
                return build_metal(
                    [path], [str(SAMPLE / "metal" / "cells.lef")],
                    [str(SAMPLE / "metal" / "tech.lef")], grid_size=10.0,
                    jobs=jobs, def_parser=backend)
    else:
        raise ValueError(mode)

    with contextlib.redirect_stdout(io.StringIO()):
        result = run()
    if backend == "c":
        cparser.reset_stats()
    reset_sink()

    times = []
    for _ in range(int(w["reps"])):
        gc.collect()
        gc.disable()
        t0 = time.perf_counter()
        result = run()
        dt = time.perf_counter() - t0
        gc.enable()
        times.append(dt)

    meta = {}
    if mode == "parser":
        meta = {"components": len(result.getAllComponents()),
                "nets": len(result.getAllNets()),
                "pins": len(result.getAllPins()),
                "stats": result.getStats()}
        parity = _parser_state_digest(result)
    elif mode == "convert":
        meta = {"instances": len(result.get("instances", {})),
                "boundary": len(result.get("boundary", []))}
        parity = _digest(result)
    elif mode == "stream":
        meta = {"stream_counts": dict(sink_counts),
                "parser": {"components": len(result.getAllComponents()),
                           "nets": len(result.getAllNets()),
                           "stats": result.getStats()}}
        parity = _digest({"state": _parser_state_digest(result),
                          "sink": sink_counts})
    elif mode == "parse_def":
        stream = run.stream
        stream_state = {
            "vias": stream.n_via, "jogs": stream.n_jog,
            "diagonals": stream.n_diagonal, "virtual": stream.n_virtual,
            "degenerate": stream.n_degenerate,
            "polygon_edges": stream.n_polygon_edge,
            "unusable": stream.n_usable_layer_missing,
            "unknown": stream.n_unknown_layer, "filtered": stream.n_filtered,
            "emitted": stream.n_emitted, "by_layer": stream.by_layer,
            "via_points_by_layer": stream.via_points_by_layer,
            "via_unattributed": stream.n_via_unattributed,
        }
        meta = {"rects": sink_obj.rects, "diagonals": sink_obj.diagonals,
                "polygons": sink_obj.polygons,
                "checksum": sink_obj.checksum,
                "stats": result.stats,
                "counts": {"components": len(result.components),
                           "tracks": len(result.tracks),
                           "ndrs": len(result.ndrs)},
                "stream": stream_state}
        parity = _digest(meta)
    else:
        try:
            result.set_scope("all")
        except Exception:
            pass
        layers = [layer.name for layer in result.layers]
        heat = None
        try:
            heat = result.heat(result.group_kind(layers))
        except Exception:
            pass
        heat_sum = float(sum(float(x) for row in heat for x in row)) if heat is not None else None
        meta = {"totals": result.totals,
                "stats": {k: (sorted(v) if isinstance(v, set) else v)
                          for k, v in result.stats.items()},
                "heat_sum": heat_sum}
        parity = _digest(meta)

    stats = cparser.get_stats() if backend == "c" else {}
    used = getattr(result, "backend_used", backend)
    return {"impl": backend, "workload": workload_name, "times": times,
            "metadata": meta, "parity_digest": parity,
            "backend_used": used, "backend_stats": stats,
            "peak_ws_mb": peak_working_set_mb()}


def _throughput(workload_name: str, mode: str, meta: dict, med: float):
    if med <= 0:
        return "-"
    if mode == "convert":
        n = meta.get("instances", 0)
        return f"{n / med:,.0f} inst/s"
    if mode == "parser":
        stats = meta.get("stats", {})
        pts = stats.get("points", 0)
        if pts:
            return f"{pts / med:,.0f} pts/s"
        return f"{stats.get('lines', 0) / med:,.0f} lines/s"
    if mode == "stream":
        stats = meta.get("parser", {}).get("stats", {})
        pts = stats.get("points", 0)
        return f"{pts / med:,.0f} pts/s" if pts else "-"
    if mode == "parse_def":
        pts = meta.get("stats", {}).get("points", 0)
        return f"{pts / med:,.0f} pts/s" if pts else "-"
    return "-"


def _detail(meta: dict, mode: str) -> str:
    if mode == "convert":
        return f"{meta.get('instances', 0)} instances"
    if mode == "parser":
        stats = meta.get("stats", {})
        return (f"{meta.get('components', 0)} comps, {meta.get('nets', 0)} nets, "
                f"{stats.get('points', 0)} pts")
    if mode == "stream":
        sc = meta.get("stream_counts", {})
        return (f"{sc.get('nets', 0)} nets, {sc.get('wiring', 0)}+"
                f"{sc.get('swiring', 0)} segs, {sc.get('rects', 0)} rects")
    if mode == "parse_def":
        return (f"{meta.get('rects', 0)} rects, {meta.get('diagonals', 0)} diag, "
                f"{meta.get('polygons', 0)} poly")
    totals = meta.get("totals", {})
    return f"emitted={totals.get('emitted', 0)}, vias={totals.get('vias', 0)}"


def render(doc: dict, workloads: dict) -> str:
    lines = [
        "# C DEF Parser Beta — Reproducible Benchmark",
        "",
        f"Generated: {doc['metadata']['timestamp']}",
        f"Host: {doc['metadata']['platform']}  |  "
        f"Python: {doc['metadata']['python']}",
        f"Build: {doc['metadata']['build']}",
        "",
        "Fixtures are generated deterministically per run; hashes:",
        "",
    ]
    for name, info in doc["metadata"]["fixtures"].items():
        lines.append(f"- `{name}`: {info['bytes']:,} bytes, sha256 `{info['sha256'][:16]}…`")
    lines += [
        "",
        "Each (backend, workload) runs in a fresh subprocess after an untimed warmup "
        "and `gc.collect()`, with GC disabled inside the timed run. Timings are median "
        "seconds with min–max; peak memory is peak working set of the worker process.",
        "",
        "## Timings",
        "",
        "| Workload | python median s (min–max) | c median s (min–max) | speedup | parity | c fallbacks | peak WS py/c MB |",
        "|---|---:|---:|---:|:---:|---:|---:|",
    ]
    failures = []
    for wname, rows in doc["results"].items():
        by = {r["impl"]: r for r in rows}
        py, ca = by["python"], by["c"]
        py_med = statistics.median(py["times"])
        c_med = statistics.median(ca["times"])
        ok = py["parity_digest"] == ca["parity_digest"]
        if not ok:
            failures.append(wname)
        pws = py.get("peak_ws_mb")
        cws = ca.get("peak_ws_mb")
        ws = (f"{pws:.0f}/{cws:.0f}" if pws is not None and cws is not None else "n/a")
        fb = ca.get("backend_stats", {}).get("fallbacks", 0)
        lines.append(
            f"| {wname} | {py_med:.4f} ({min(py['times']):.4f}–{max(py['times']):.4f}) | "
            f"{c_med:.4f} ({min(ca['times']):.4f}–{max(ca['times']):.4f}) | "
            f"{py_med / c_med:.2f}x | {'OK' if ok else 'FAIL'} | {fb} | {ws} |")
    lines += [
        "",
        "## Detail",
        "",
        "| Workload | backend | median s | key counts | throughput |",
        "|---|---|---:|---|---:|",
    ]
    for wname, rows in doc["results"].items():
        mode = workloads[wname]["mode"]
        for r in rows:
            med = statistics.median(r["times"])
            lines.append(
                f"| {wname} | {r['impl']} | {med:.4f} | "
                f"{_detail(r['metadata'], mode)} | "
                f"{_throughput(wname, mode, r['metadata'], med)} |")
    lines += ["", "Parity: " + ("all workloads matched." if not failures else
                                 "MISMATCH in " + ", ".join(failures))]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--worker", nargs=3, metavar=("IMPL", "WORKLOAD", "FIXTURE_DIR"))
    ap.add_argument("--worker-jobs", type=int, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--reps", type=int, default=None,
                    help="override repeat count for every workload")
    ap.add_argument("--workloads", default=None,
                    help="comma-separated workload names to run")
    ap.add_argument("--json", default=None, help="also write the raw results as JSON")
    ap.add_argument("--include-jobs", action="store_true",
                    help="include an opt-in metal --jobs workload")
    ap.add_argument("--jobs", type=int, default=2,
                    help="worker count for --include-jobs (default 2)")
    args = ap.parse_args()

    if args.worker:
        backend, workload, fixture_dir = args.worker
        work = _workloads(True, args.worker_jobs or 2)
        if args.reps:
            for item in work.values():
                item["reps"] = args.reps
        if workload not in work:
            raise SystemExit(f"unknown workload {workload!r}")
        print(json.dumps(_worker(backend, workload, fixture_dir,
                                 args.worker_jobs, args.reps), sort_keys=True))
        return 0

    try:
        from vlsi_viewer.parsers.DEF import cparser
        if not cparser.is_available():
            print("C DEF parser extension is not built. Run: python deploy_def_c_ext.py",
                  file=sys.stderr)
            return 2
    except Exception as exc:
        print(f"Cannot load C DEF parser extension: {exc}", file=sys.stderr)
        return 2

    workloads = _workloads(args.include_jobs, args.jobs)
    if args.reps:
        for item in workloads.values():
            item["reps"] = args.reps
    names = list(workloads)
    if args.workloads:
        allowed = set(args.workloads.split(","))
        names = [n for n in names if n in allowed]
        missing = allowed - set(names)
        if missing:
            raise SystemExit(f"unknown workload(s): {', '.join(sorted(missing))}")

    with tempfile.TemporaryDirectory(prefix="def_c_bench_") as tmp:
        fixtures = write_fixtures(Path(tmp))
        results = {}
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        for wi, wname in enumerate(names):
            entry = []
            order = list(IMPLS)
            rot = wi % len(IMPLS)
            order = order[rot:] + order[:rot]
            print(f"== {wname} (order {order}) ==", flush=True)
            for impl in order:
                cmd = [sys.executable, str(Path(__file__).resolve()),
                       "--worker", impl, wname, tmp]
                if args.reps:
                    cmd += ["--reps", str(args.reps)]
                if args.include_jobs:
                    cmd += ["--worker-jobs", str(args.jobs)]
                proc = subprocess.run(cmd, cwd=str(ROOT), env=env,
                                      capture_output=True, text=True, timeout=1800)
                if proc.returncode != 0:
                    print("worker failed:", proc.stderr[-3000:], file=sys.stderr)
                    return 1
                res = json.loads(proc.stdout.strip().splitlines()[-1])
                entry.append(res)
                med = statistics.median(res["times"])
                fallbacks = res["backend_stats"].get("fallbacks", 0)
                print(f"  {impl:<6} median={med:.4f}s "
                      f"times={[round(t, 4) for t in res['times']]} "
                      f"fallbacks={fallbacks} digest={res['parity_digest']}",
                      flush=True)
            entry.sort(key=lambda r: IMPLS.index(r["impl"]))
            results[wname] = entry
        doc = {
            "metadata": {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "platform": platform.platform(),
                "python": sys.version.split()[0],
                "build": "CDefParser/_def_parser_c.c beta with ShapeStream fast path; "
                         "pure Python default unchanged",
                "fixtures": fixtures,
            },
            "results": results,
        }
        text = render(doc, workloads)
        print("\n" + text)
        if args.json:
            Path(args.json).write_text(json.dumps(doc, indent=2), encoding="utf-8")
        failures = [wname for wname, rows in results.items()
                    if len({r["parity_digest"] for r in rows}) != 1]
        return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
