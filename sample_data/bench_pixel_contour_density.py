"""Benchmark pixel vs exact hierarchy Density% and contour loops.

    python sample_data/bench_pixel_contour_density.py --repeat 3
    python sample_data/bench_pixel_contour_density.py --repeat 3 --check
    python sample_data/bench_pixel_contour_density.py --real-design --check
    python sample_data/bench_pixel_contour_density.py --scale 8 --repeat 2

Default mode uses the bundled physical sample. ``--real-design`` tiles the sample's placed
boxes to fill a 2600 x 1800 um die at grid_size 2.28 (the user's real-design parameters) at
sample density, dense, and 10M-cell-proxy sizes. ``--scale K`` replicates the root node's
boxes K times side by side for a raw area/mask scaling probe.

Exact numbers are the current merge+sweep area and shapely loops. Pixel numbers use the same
rasterizer/production ``PhysicalData`` path (`raster_contour.raster_union_mask` / `mask_loops`).
"""
import argparse
import math
import os
import statistics
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vlsi_viewer import config, contour, raster_contour  # noqa: E402
from vlsi_viewer.metrics import build_design  # noqa: E402
from vlsi_viewer.physical import build_physical  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE = os.path.join(HERE, "physical")
BLOCKS = [os.path.join(SAMPLE, name) for name in
          ("instance_info.json", "CORE.json", "IFU.json", "IEX.json", "LSU.json")]
CELLS = os.path.join(SAMPLE, "cell_info.json")
REAL_WIDTH, REAL_HEIGHT, REAL_GRID = 2600.0, 1800.0, 2.28


def _timed(fn, repeat):
    times = []
    out = None
    for _ in range(repeat):
        t0 = time.perf_counter()
        out = fn()
        times.append(time.perf_counter() - t0)
    return out, statistics.median(times)


def _loop_points(loops):
    return sum(len(loop) for loop in loops)


def _check(ok, label, value, failures):
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {value}")
    if not ok:
        failures.append(f"{label}: {value}")


def _sample(args):
    design = build_design(BLOCKS, CELLS)
    pixel = build_physical(BLOCKS, CELLS, grid_size=3.0,
                           contour_backend="pixel", contour_pixel=args.pixel)
    exact = build_physical(BLOCKS, CELLS, grid_size=3.0, contour_backend="exact")
    gap = pixel.contour_gap
    pixel_size, width, height, _ext = pixel._contour_grid
    slots = config.DEFAULT_CONTOUR_RASTER_SLOTS
    print(f"sample: {len(pixel._geom):,} boxes, {len(design.hier.index)} nodes, "
          f"grid {pixel.rows}x{pixel.cols}, gap {gap:g}")
    print(f"pixel: {pixel_size:g} um/px, raster {width}x{height} "
          f"({width * height / 1e6:.2f}M px), peak ~{2 * 8 * width * height / 1e6:.0f} MB "
          f"per raster, {slots} slots")

    paths = list(design.hier.index)
    failures = []
    rows = []
    print(f"\n{'node':34s} {'boxes':>8s} {'exact area':>11s} {'pixel area':>11s} "
          f"{'err':>7s} {'dDens':>7s} {'exact loops':>12s} {'px loops':>9s} {'trace':>8s}")
    for path in paths:
        boxes = pixel.boxes_for(path)
        if len(boxes) == 0:
            continue
        exact_area, _t_ea = _timed(lambda b=boxes: contour.contour_area(b, gap), args.repeat)
        exact_loops, _t_el = _timed(lambda b=boxes: contour.contour_loops(b, gap), args.repeat)
        mask, row0, col0 = pixel._pixel_mask(path)
        trace_t = 0.0
        pixel_loops = []
        if mask is not None:
            origin_x = pixel._contour_grid[3][0] + col0 * pixel_size
            origin_y = pixel._contour_grid[3][1] + row0 * pixel_size
            pixel_loops, trace_t = _timed(
                lambda m=mask, x=origin_x, y=origin_y: raster_contour.mask_loops(
                    m, x, y, pixel_size), max(1, args.repeat))
            pixel_area = float(mask.sum()) * pixel_size * pixel_size
        else:
            pixel_area = 0.0
        err = (pixel_area - exact_area) / exact_area * 100 if exact_area else 0.0
        exact_d = exact.density_for(path)
        pixel_d = pixel.density_for(path)
        dd = (pixel_d - exact_d) * 100 if not (math.isnan(pixel_d) or math.isnan(exact_d)) else 0.0
        rows.append((path, len(boxes), exact_area, pixel_area, err, dd,
                     len(exact_loops), len(pixel_loops), trace_t,
                     all(loop[0] == loop[-1] for loop in pixel_loops)))
        print(f"{path:34s} {len(boxes):8d} {exact_area:11.0f} {pixel_area:11.0f} "
              f"{err:+6.2f}% {dd:+6.2f}pp {len(exact_loops):5d}/{_loop_points(exact_loops):5d} "
              f"{len(pixel_loops):5d}/{_loop_points(pixel_loops):4d} {trace_t * 1000:6.1f}ms")

    # All hierarchy densities, cold caches, as the tree asks for them.
    exact.clear_contour_cache()
    t0 = time.perf_counter()
    for path in paths:
        exact.density_for(path)
    t_exact_all = time.perf_counter() - t0

    pixel.clear_contour_cache()
    t0 = time.perf_counter()
    for path in paths:
        pixel.density_for(path)
    t_pixel_all = time.perf_counter() - t0

    root = design.roots[0]
    visible = [root] + [c for c in design.children.get(root, [])
                        if float(design.hier.loc[c, "count"]) >= config.DEFAULT_MIN_INST_COUNT]
    exact.clear_contour_cache()
    t0 = time.perf_counter()
    for path in visible:
        exact.density_for(path)
    t_exact_visible = time.perf_counter() - t0
    pixel.clear_contour_cache()
    t0 = time.perf_counter()
    for path in visible:
        pixel.density_for(path)
    t_pixel_visible = time.perf_counter() - t0

    pixel.clear_contour_cache()
    t0 = time.perf_counter()
    pixel.density_for(root)
    t_pixel_root = time.perf_counter() - t0

    print(f"\nall {len(paths)} densities: exact {t_exact_all * 1000:.0f} ms | "
          f"pixel {t_pixel_all * 1000:.0f} ms ({t_exact_all / t_pixel_all:.1f}x)")
    print(f"initial visible set ({len(visible)}): exact {t_exact_visible * 1000:.0f} ms | "
          f"pixel {t_pixel_visible * 1000:.0f} ms "
          f"({t_exact_visible / t_pixel_visible:.1f}x)")
    print(f"root-only pixel density: {t_pixel_root * 1000:.0f} ms | "
          f"initial {t_pixel_visible / t_pixel_root:.2f}x root | "
          f"all {t_pixel_all / t_pixel_root:.2f}x root")

    # DP preview: how much duplicate descendant work the lazy path does.
    sizes = {p: pixel._slice_for(p).stop - pixel._slice_for(p).start for p in paths}
    unique = int((~pixel._is_phys_only).sum())
    print(f"DP preview: unique non-physical boxes {unique:,}; "
          f"sum(all subtrees) {sum(sizes.values()):,} "
          f"({sum(sizes.values()) / unique:.2f}x); "
          f"sum(initial) {sum(sizes[p] for p in visible):,} "
          f"({sum(sizes[p] for p in visible) / unique:.2f}x). "
          f"A bottom-up DP still rasterizes each node's direct boxes and ORs child "
          f"masks, so its realistic saving is below the root-only bound.")

    if args.check:
        print()
        worst_err = max(abs(r[4]) for r in rows)
        worst_dd = max(abs(r[5]) for r in rows)
        trace_total = sum(r[8] for r in rows) * 1000
        _check(t_pixel_all <= 0.5 * t_exact_all, "pixel all-node density <= 0.5x exact",
               f"{t_pixel_all * 1000:.0f} vs {t_exact_all * 1000:.0f} ms", failures)
        _check(t_pixel_all <= 0.150, "pixel all-node density <= 150 ms",
               f"{t_pixel_all * 1000:.0f} ms", failures)
        _check(worst_err <= 3.0, "per-node area error <= 3%", f"{worst_err:.2f}%", failures)
        _check(worst_dd <= 1.5, "per-node |density delta| <= 0.015", f"{worst_dd:.3f} pp",
               failures)
        _check(trace_total <= 500, "total pixel trace <= 500 ms", f"{trace_total:.0f} ms",
               failures)
        _check(all(r[9] for r in rows), "pixel loops closed", "yes", failures)
        target = args.pixel if args.pixel is not None else 1.5
        _check(abs(pixel_size - target) < 1e-9, "resolved pixel matches target",
               f"{pixel_size:g} um", failures)
        if failures:
            print("\nfailures: " + "; ".join(failures))
            return 1
        print("\nall checks passed")


def _tiled_boxes(physical, nx, ny, width, height):
    base = physical._geom[~physical._is_phys_only].astype(np.float64)
    sx, sy = width / nx, height / ny
    parts = []
    for i in range(nx):
        for j in range(ny):
            b = base + np.array([i * sx, j * sy, i * sx, j * sy])
            b[:, 0] = np.clip(b[:, 0], 0.0, width)
            b[:, 2] = np.clip(b[:, 2], 0.0, width)
            b[:, 1] = np.clip(b[:, 1], 0.0, height)
            b[:, 3] = np.clip(b[:, 3], 0.0, height)
            keep = (b[:, 2] > b[:, 0]) & (b[:, 3] > b[:, 1])
            parts.append(b[keep])
    return np.concatenate(parts)


def _real(args):
    template = build_physical(BLOCKS, CELLS, grid_size=3.0, contour_backend="exact")
    gap = 2.0 * REAL_GRID
    extent = (0.0, 0.0, REAL_WIDTH, REAL_HEIGHT)
    failures = []
    print(f"real design: {REAL_WIDTH:g}x{REAL_HEIGHT:g} um, grid {REAL_GRID:g}, gap {gap:g}; "
          f"tiled bundled geometry")
    for nx, ny, label in ((4, 4, "2.3M (sample density)"),
                          (5, 5, "3.4M (dense)"),
                          (8, 8, "8.3M (10M proxy)")):
        boxes = _tiled_boxes(template, nx, ny, REAL_WIDTH, REAL_HEIGHT)
        t0 = time.perf_counter()
        exact_area = contour.contour_area(boxes, gap)
        t_exact = time.perf_counter() - t0
        t0 = time.perf_counter()
        exact_loops = contour.contour_loops(boxes, gap)
        t_exact_loops = time.perf_counter() - t0
        print(f"\n{label}: {len(boxes):,} boxes; exact area {exact_area:,.0f} in "
              f"{t_exact:.2f}s; exact loops {len(exact_loops)}/"
              f"{_loop_points(exact_loops)} in {t_exact_loops:.2f}s")
        for pixel in (REAL_GRID / 2, REAL_GRID / 4, REAL_GRID / 10):
            max_side = 4096 if pixel >= REAL_GRID / 2 - 1e-9 else 16384
            pixel_size, width, height, padded = raster_contour.raster_grid(
                extent, gap, REAL_GRID, pixel=pixel, max_side=max_side)
            t0 = time.perf_counter()
            mask, row0, col0 = raster_contour.raster_union_mask(
                boxes, None, gap, pixel_size, padded, width, height)
            t_mask = time.perf_counter() - t0
            area = 0.0 if mask is None else float(mask.sum()) * pixel_size * pixel_size
            err = (area - exact_area) / exact_area * 100 if exact_area else 0.0
            t_trace = 0.0
            loops = []
            if pixel == REAL_GRID / 2 and mask is not None:
                ox = padded[0] + col0 * pixel_size
                oy = padded[1] + row0 * pixel_size
                loops, t_trace = _timed(
                    lambda m=mask, x=ox, y=oy: raster_contour.mask_loops(
                        m, x, y, pixel_size), 1)
            peak = 2 * 8 * width * height / 1e6
            print(f"  pixel {pixel_size:.3f} um: {width}x{height} "
                  f"({width * height / 1e6:.1f}M px) mask {t_mask:.2f}s"
                  + (f" + trace {t_trace:.2f}s ({len(loops)} loops)"
                     if pixel == REAL_GRID / 2 else "")
                  + f"; area {area:,.0f} err {err:+.2f}%; peak ~{peak:.0f} MB")
            if pixel == REAL_GRID / 2:
                if args.check:
                    gate = {(4, 4): 1.2, (5, 5): 1.5, (8, 8): 3.0}[(nx, ny)]
                    _check(t_mask <= gate, f"{label} pixel mask <= {gate}s",
                           f"{t_mask:.2f}s", failures)
                    if nx * ny == 64:
                        _check(t_mask + t_trace <= 3.5,
                               "8.3M contour mask+trace <= 3.5s",
                               f"{t_mask + t_trace:.2f}s", failures)
                    _check(abs(err) <= 2.0, f"{label} area error <= 2%",
                           f"{err:+.2f}%", failures)
                    _check(max(width, height) <= 4096.0
                           if pixel_size == REAL_GRID / 2 else True,
                           f"{label} raster side <= 4096", f"{max(width, height)}", failures)
    if args.check:
        if failures:
            print("\nfailures: " + "; ".join(failures))
            return 1
        print("\nall checks passed")


def _scale(args, repeat):
    physical = build_physical(BLOCKS, CELLS, grid_size=3.0, contour_backend="exact")
    root = "CPU_CLUSTER"
    boxes = physical.boxes_for(root)
    gap = physical.contour_gap
    x0, _y0, x1, _y1 = physical.extent
    shift = (x1 - x0) + 10.0
    big = np.concatenate([boxes + np.array([i * shift, 0.0, i * shift, 0.0])
                          for i in range(args.scale)])
    exact, t_exact = _timed(lambda: contour.contour_area(big, gap), repeat)
    print(f"scale {args.scale}x: {len(big):,} boxes; exact area {exact:,.0f} in "
          f"{t_exact:.2f}s ({t_exact / len(big) * 1e6:.2f} us/box)")
    for pixel in (1.5, 3.0):
        pixel_size, width, height, padded = raster_contour.raster_grid(
            (0.0, 0.0, (x1 - x0) * args.scale, _y1 - _y0), gap, 3.0,
            pixel=pixel, max_side=4096)
        mask, _r0, _c0 = _timed(
            lambda: raster_contour.raster_union_mask(
                big, None, gap, pixel_size, padded, width, height), repeat)[0]
        area = 0.0 if mask is None else float(mask.sum()) * pixel_size * pixel_size
        print(f"  pixel {pixel_size:.3f}: mask {width}x{height} area {area:,.0f} "
              f"err {100 * (area - exact) / exact:+.2f}%")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--pixel", type=float, default=None,
                    help="analysis pixel size in um (default: grid_size/2)")
    ap.add_argument("--real-design", action="store_true",
                    help="tile the sample to 2600x1800 / grid 2.28")
    ap.add_argument("--scale", type=int, default=0,
                    help="replicate the root boxes K times for an area/mask probe")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if args.real_design:
        return _real(args)
    if args.scale > 1:
        _scale(args, max(1, args.repeat))
        return 0
    return _sample(args)


if __name__ == "__main__":
    raise SystemExit(main())
