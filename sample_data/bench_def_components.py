"""Time the shared DEF component/input path at a chosen instance count.

    python sample_data/bench_def_components.py --components 200000
    python sample_data/bench_def_components.py --components 3355697

Generates a canonical placed DEF (the form `def` and metal pass 1 read), then times the
stages every DEF mode shares: the raw component parser, `instance_info_from_def`, block
loading and hierarchy construction. It is a fixture for performance work, not a layout.
"""
import argparse
import contextlib
import io
import logging
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LEF = os.path.join(ROOT, "sample_data", "eda", "cells.lef")


def _cell_names():
    from vlsi_viewer.parsers.convert import cell_info_from_lef

    cells = cell_info_from_lef([LEF])
    names = [name for name in cells if not name.upper().startswith("FILL")]
    return cells, names or list(cells)


def _write_def(path, count, models):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("VERSION 5.8 ;\nDESIGN bench ;\n")
        fh.write("UNITS DISTANCE MICRONS 1000 ;\n")
        fh.write("DIEAREA ( 0 0 ) ( 100000000 100000000 ) ;\n")
        fh.write(f"COMPONENTS {count} ;\n")
        for i in range(count):
            x = (i % 100000) * 1000
            y = (i // 100000) * 1000
            fh.write(f"- u0/b0/inst_{i} {models[i % len(models)]} "
                     f"+ SOURCE DIST + PLACED ( {x} {y} ) N ;\n")
        fh.write("END COMPONENTS\nEND DESIGN\n")


def _quiet(fn, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*args, **kwargs)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--components", type=int, default=200000)
    parser.add_argument("--def", dest="def_path", metavar="PATH",
                        help="time this existing DEF instead of generating one")
    args = parser.parse_args(argv)
    logging.disable(logging.CRITICAL)

    from vlsi_viewer.loader import load_block
    from vlsi_viewer.metrics import build_design, load_inputs
    from vlsi_viewer.parsers import DefParser
    from vlsi_viewer.parsers.convert import instance_info_from_def

    with tempfile.TemporaryDirectory(prefix="def_bench_") as tmp:
        path = args.def_path
        if path is None:
            cells, models = _quiet(_cell_names)
            path = os.path.join(tmp, "bench.def")
            _write_def(path, args.components, models)
        else:
            cells, _ = _quiet(_cell_names)

        with open(path, encoding="utf-8", errors="ignore") as fh:
            n_lines = sum(1 for _ in fh)
        timings = {}

        started = time.perf_counter()
        _quiet(DefParser, path)
        timings["parse"] = time.perf_counter() - started

        started = time.perf_counter()
        block = _quiet(instance_info_from_def, path, cells=cells)
        timings["convert"] = time.perf_counter() - started

        started = time.perf_counter()
        _quiet(load_block, block)
        timings["load"] = time.perf_counter() - started

        loaded = _quiet(load_inputs, [block], cells)
        started = time.perf_counter()
        _quiet(build_design, [block], cells, loaded=loaded)
        timings["build"] = time.perf_counter() - started

        n = len(block["instances"])
        print(f"file {path}  lines {n_lines:,}  instances {n:,}")
        for name in ("parse", "convert", "load", "build"):
            seconds = timings[name]
            print(f"  {name:<8} {seconds:8.3f} s  {seconds / max(1, n) * 1e6:7.2f} us/inst")
        print(f"  {'total':<8} {sum(timings.values()):8.3f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
