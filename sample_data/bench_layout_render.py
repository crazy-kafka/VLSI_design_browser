"""Benchmark the Layout map detail renderer and highlight overlay.

Run from the repository root:

    python sample_data/bench_layout_render.py
    python sample_data/bench_layout_render.py --large-index 10000000
    python sample_data/bench_layout_render.py --overlay-boxes 10000000 \\
        --overlay-marks 100000 1000000 --legacy-overlay
    python sample_data/bench_layout_render.py --overlay-boxes 10000000 \\
        --overlay-pixel 0.228
    python sample_data/bench_layout_render.py --sparse-drive --grid-caps \\
        --snapshot-dir /tmp/vlsi_snapshots

The detail section measures the real ``CellDetailItem`` paint path on an
offscreen QImage; navigation frames stay on the cached raster. The highlight
section compares the coverage-aware layer-ID pyramid with the old
full-resolution ARGB+coverage pyramid; ``--sparse-drive --grid-caps`` adds the
sparse marker and bounded-grid checks. Chosen LOD constants live in
``vlsi_viewer/ui_layout_cells.py`` (DETAIL_MAX_CELLS / DETAIL_MIN_PX /
DETAIL_CLOSE_PX / OVERLAY_TARGET_PX).
"""
import argparse
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
from PyQt5.QtCore import QRectF, Qt
from PyQt5.QtGui import QImage, QPainter
from PyQt5.QtWidgets import QApplication, QGraphicsScene

from vlsi_viewer.instances import BoxIndex
from vlsi_viewer.layout_map import (
    SPARSE_MARKER_PX, build_highlight_coverage, build_sparse_highlights,
    highlight_grid, rasterize_box_indices, rasterize_box_range,
)
from vlsi_viewer.ui_layout_cells import CellDetailItem, MarkerOverlayItem


class _FakePhysical:
    """Only the arrays CellDetailItem and BoxIndex actually read."""

    def __init__(self, geom, extent):
        self._geom = geom
        self.extent = extent
        self.grid_size = 3.0
        self._is_macro = np.zeros(len(geom), dtype=bool)
        self._is_phys_only = np.zeros(len(geom), dtype=bool)


def _grid_boxes(cols, rows, cell=2.0):
    xs = (np.arange(cols * rows) % cols) * cell
    ys = (np.arange(cols * rows) // cols) * cell
    geom = np.column_stack([xs, ys, xs + cell, ys + cell]).astype(np.float32)
    extent = (0.0, 0.0, float(cols * cell), float(rows * cell))
    return geom, extent


def _stats(fn, repeats=7):
    times = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1000.0)
    arr = np.asarray(times)
    return float(np.median(arr)), float(np.percentile(arr, 95))


def bench_detail(app, counts, width=1000, height=700):
    rows = []
    for target in counts:
        cols = max(1, int(round((target * width / height) ** 0.5)))
        nrows = max(1, int(np.ceil(target / cols)))
        geom, extent = _grid_boxes(cols, nrows)
        index = BoxIndex(geom, extent, 3.0)
        physical = _FakePhysical(geom, extent)
        item = CellDetailItem(physical, index, max_cells=len(geom))
        item.show()
        scene = QGraphicsScene()
        scene.setSceneRect(QRectF(*extent))
        scene.addItem(item)
        image = QImage(width, height, QImage.Format_ARGB32)

        def paint_once():
            image.fill(0)
            painter = QPainter(image)
            scene.render(painter, QRectF(0, 0, width, height), QRectF(*extent))
            painter.end()

        paint_once()
        drawn = item.last_drawn
        median, p95 = _stats(paint_once)
        rows.append((len(geom), drawn, median, p95))
    return rows


def _packed_boxes(n_boxes, raster):
    """Synthetic boxes tiling ``raster`` (width, height) exactly."""
    cols = max(1, int(round((n_boxes * raster[0] / raster[1]) ** 0.5)))
    rows = max(1, int(np.ceil(n_boxes / cols)))
    n = cols * rows
    cw, ch = raster[0] / cols, raster[1] / rows
    xs = (np.arange(n) % cols) * cw
    ys = (np.arange(n) // cols) * ch
    geom = np.column_stack([xs, ys, xs + cw, ys + ch]).astype(np.float32)
    return geom, (0.0, 0.0, float(raster[0]), float(raster[1]))


def bench_highlight_build(counts, raster=(750.0, 495.0), pixel=0.375):
    geom, extent = _packed_boxes(153_600, raster)
    width = int(np.ceil(raster[0] / pixel))
    height = int(np.ceil(raster[1] / pixel))
    out = []
    rng = np.random.default_rng(0)
    for n in counts:
        n = min(n, len(geom))
        sel = np.sort(rng.choice(len(geom), size=n, replace=False))
        layers = [(sel, 0xFFFF0000)]

        def once():
            return build_highlight_coverage(geom, None, extent, pixel, width,
                                       height, layers)

        levels, _palette = once()
        median, p95 = _stats(once, repeats=3)
        out.append((n, median, p95, sum(ids.nbytes for _p, ids in levels)))
    return out


def _pool2(mask):
    h, w = mask.shape
    ph, pw = h + (h & 1), w + (w & 1)
    if ph != h or pw != w:
        padded = np.zeros((ph, pw), dtype=mask.dtype)
        padded[:h, :w] = mask
        mask = padded
    return np.maximum(np.maximum(mask[0::2, 0::2], mask[1::2, 0::2]),
                      np.maximum(mask[0::2, 1::2], mask[1::2, 1::2]))


def _legacy_highlight(boxes, extent, pixel, width, height, layers):
    """The pre-follow-up ARGB + coverage pyramid, for the memory comparison."""
    shapes = [(height, width)]
    while max(shapes[-1]) > 1:
        h, w = shapes[-1]
        shapes.append(((h + 1) // 2, (w + 1) // 2))
    outs = [np.zeros(shape, dtype=np.uint32) for shape in shapes]
    covs = [np.zeros(shape, dtype=bool) for shape in shapes]
    for layer in layers:
        if isinstance(layer[0], slice):
            mask, row0, col0 = rasterize_box_range(
                boxes, None, layer[0].start or 0,
                layer[0].stop if layer[0].stop is not None else len(boxes),
                extent, pixel, width, height)
        else:
            mask, row0, col0 = rasterize_box_indices(
                boxes, None, layer[0], extent, pixel, width, height)
        if mask is None:
            continue
        full = np.zeros((height, width), dtype=bool)
        h, w = mask.shape
        full[row0:row0 + h, col0:col0 + w] = mask
        argb = np.uint32(layer[1])
        for k in range(len(shapes)):
            outs[k][full] = argb
            covs[k] |= full
            if k + 1 < len(shapes):
                full = _pool2(full)
    return outs, covs


def bench_highlight_scale(n_boxes, marks_list, raster=(2600.0, 1800.0),
                          pixel=0.3, legacy=False):
    geom, extent = _packed_boxes(n_boxes, raster)
    width = int(np.ceil(raster[0] / pixel))
    height = int(np.ceil(raster[1] / pixel))
    rng = np.random.default_rng(0)
    rows = []
    for marks in marks_list:
        if marks >= len(geom):
            layers = [(slice(0, len(geom)), 0xFFFF0000)]
        else:
            sel = np.sort(rng.choice(len(geom), size=marks, replace=False))
            layers = [(sel, 0xFFFF0000)]
        t0 = time.perf_counter()
        levels, palette = build_highlight_coverage(
            geom, None, extent, pixel, width, height, layers)
        new_ms = (time.perf_counter() - t0) * 1000.0
        new_bytes = (sum(ids.nbytes for _p, ids in levels)
                     + palette.nbytes)
        old_ms = old_bytes = None
        if legacy:
            t0 = time.perf_counter()
            outs, covs = _legacy_highlight(
                geom, extent, pixel, width, height, layers)
            old_ms = (time.perf_counter() - t0) * 1000.0
            old_bytes = sum(a.nbytes + c.nbytes for a, c in zip(outs, covs))
            del outs, covs
        rows.append((marks, width, height, new_ms, new_bytes,
                     old_ms, old_bytes))
        del levels
    return rows


def bench_index(n_boxes):
    side = max(1, int(np.sqrt(n_boxes)))
    n_boxes = side * side
    geom, extent = _grid_boxes(side, side, cell=2.5)
    t0 = time.perf_counter()
    index = BoxIndex(geom, extent, 3.0)
    build_ms = (time.perf_counter() - t0) * 1000.0
    cx, cy = float(geom[n_boxes // 2, 0] + 1.0), float(geom[n_boxes // 2, 1] + 0.5)
    rx0, ry0 = float(geom[n_boxes // 2, 0]), float(geom[n_boxes // 2, 1])
    for got, want in (
            (index.point(cx, cy),
             np.flatnonzero((geom[:, 0] <= cx) & (cx <= geom[:, 2])
                            & (geom[:, 1] <= cy) & (cy <= geom[:, 3]))),
            (index.rect(rx0, ry0, rx0 + 20.0, ry0 + 20.0),
             np.flatnonzero((geom[:, 0] < rx0 + 20.0) & (geom[:, 2] > rx0)
                            & (geom[:, 1] < ry0 + 20.0) & (geom[:, 3] > ry0)))):
        if not np.array_equal(got, np.sort(want.astype(np.int32))):
            raise AssertionError("BoxIndex query does not match brute force")
    point_ms = _stats(lambda: index.point(cx, cy), repeats=25)[0]
    rect_ms = _stats(lambda: index.rect(rx0, ry0, rx0 + 20.0, ry0 + 20.0),
                     repeats=25)[0]
    return n_boxes, build_ms, point_ms, rect_ms


def _print_detail(rows, width=1400, height=800):
    print(f"\nDetail paint (CellDetailItem, {width}x{height} offscreen)")
    print(f"{'cells':>8} {'cell px':>8} {'drawn':>8} {'median ms':>10} {'p95 ms':>8}")
    for n, drawn, median, p95 in rows:
        cell_px = (width * height / max(1, n)) ** 0.5
        print(f"{n:8,d} {cell_px:8.1f} {drawn:8,d} {median:10.1f} {p95:8.1f}")
    budget = [n for n, drawn, median, p95 in rows if p95 <= 16.0]
    limit = [n for n, drawn, median, p95 in rows if p95 <= 33.0]
    print("Largest tested count within 16 ms p95:",
          f"{max(budget):,}" if budget else "none")
    print("Largest tested count within 33 ms p95:",
          f"{max(limit):,}" if limit else "none")


def _render_item_image(item, extent, width, height, view_rect=None,
                       scale=None, background=(0x18, 0x1F, 0x26)):
    """Render one scene item to an ARGB image for timing/snapshots."""
    from PyQt5.QtGui import QColor
    from PyQt5.QtCore import QRectF
    scene = QGraphicsScene()
    scene.setSceneRect(QRectF(*extent))
    scene.addItem(item)
    item.show()
    x0, y0, x1, y1 = extent
    if view_rect is None:
        source = QRectF(x0, y0, x1 - x0, y1 - y0)
    else:
        rx0, ry0, rx1, ry1 = view_rect
        source = QRectF(rx0, y0 + y1 - ry1, rx1 - rx0, ry1 - ry0)
    if scale is not None and hasattr(item, "update_level"):
        item.update_level(scale, view_rect)
    image = QImage(width, height, QImage.Format_ARGB32)
    image.fill(QColor(*background))
    painter = QPainter(image)
    scene.render(painter, QRectF(0, 0, width, height), source)
    painter.end()
    scene.removeItem(item)
    return image


def bench_sparse_markers(n_boxes=10_000_000, marks_list=(5_000, 15_000,
                         50_000, 100_000), raster=(2600.0, 1800.0),
                         width=1400, height=800, snapshot_dir=None):
    """Sparse drive>=16 population proxy: build/payload/paint at fit view."""
    geom, extent = _packed_boxes(n_boxes, raster)
    rng = np.random.default_rng(4)
    rows = []
    for marks in marks_list:
        sel = np.sort(rng.choice(len(geom), size=min(marks, len(geom)),
                                 replace=False)).astype(np.int32)
        t0 = time.perf_counter()
        groups = build_sparse_highlights(geom, None, [(sel, 0xFFFF0000)],
                                         max_boxes=max(marks_list))
        build_ms = (time.perf_counter() - t0) * 1000.0
        if groups is None:
            continue
        nbytes = sum(boxes.nbytes for boxes, _argb in groups)
        item = MarkerOverlayItem(extent, marker_px=SPARSE_MARKER_PX)
        item.set_highlight_data(groups)
        scale = width / (extent[2] - extent[0])
        paint_once = lambda: _render_item_image(
            item, extent, width, height, view_rect=extent, scale=scale)
        paint_once()
        times = [_stats(paint_once, repeats=1)[0] for _ in range(7)]
        arr = np.asarray(times)
        rows.append((int(len(sel)), build_ms, float(np.median(arr)),
                     float(np.percentile(arr, 95)), nbytes))
        if snapshot_dir:
            out = Path(snapshot_dir)
            out.mkdir(parents=True, exist_ok=True)
            paint_once().save(str(out / f"sparse_markers_{marks}.png"))
            if marks == max(marks_list):
                for tag, view_rect in (
                        ("mid", (800.0, 600.0, 1600.0, 1100.0)),
                        ("close", (1100.0, 850.0, 1250.0, 950.0))):
                    vscale = width / (view_rect[2] - view_rect[0])
                    _render_item_image(
                        item, extent, width, height, view_rect=view_rect,
                        scale=vscale).save(
                            str(out / f"sparse_markers_{marks}_{tag}.png"))
    return rows


def bench_grid_caps(n_boxes=10_000_000, marks_list=(100_000, 1_000_000),
                    raster=(2600.0, 1800.0), base_pixel=0.3,
                    caps=(2048, 4096, 6144, 8192)):
    """Measure dense coverage-grid memory/time for candidate long-side caps."""
    geom, extent = _packed_boxes(n_boxes, raster)
    rng = np.random.default_rng(5)
    rows = []
    for cap in caps:
        pixel, width, height = highlight_grid(extent, base_pixel, max_side=cap)
        for marks in marks_list:
            sel = np.sort(rng.choice(len(geom), size=min(marks, len(geom)),
                                     replace=False)).astype(np.int32)
            t0 = time.perf_counter()
            levels, palette = build_highlight_coverage(
                geom, None, extent, pixel, width, height,
                [(sel, 0xFFFF0000)])
            ms = (time.perf_counter() - t0) * 1000.0
            nbytes = (sum(ids.nbytes for _p, ids in levels)
                      + int(getattr(palette, "nbytes", 0)))
            rows.append((cap, width, height, pixel, int(len(sel)), ms, nbytes))
            del levels
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--large-index", type=int, default=2_000_000,
                        help="synthetic box count for the index query benchmark")
    parser.add_argument("--overlay-boxes", type=int, default=1_000_000,
                        help="box count for the 2600x1800 highlight benchmark "
                             "(use 10000000 for the real-scale run)")
    parser.add_argument("--overlay-marks", type=int, nargs="+",
                        default=[100_000, 1_000_000],
                        help="highlighted-box counts for the overlay benchmark")
    parser.add_argument("--overlay-pixel", type=float, default=0.3,
                        help="shadow microns/px (0.228 reproduces the 90M-px "
                             "grid-2.28 real-design case)")
    parser.add_argument("--legacy-overlay", action="store_true",
                        help="also run the old full-resolution ARGB pyramid")
    parser.add_argument("--sparse-drive", action="store_true",
                        help="run the sparse drive>=16 marker benchmark at 10M boxes")
    parser.add_argument("--grid-caps", action="store_true",
                        help="run the dense highlight-grid cap sweep at 10M boxes")
    parser.add_argument("--snapshot-dir", default=None,
                        help="write sparse marker snapshots to this directory")
    args = parser.parse_args()

    app = QApplication.instance() or QApplication([])
    detail = bench_detail(app, [3_000, 6_000, 8_000, 10_000, 12_000, 16_000],
                          width=1400, height=800)
    _print_detail(detail, width=1400, height=800)

    print("\nHighlight overlay build (153k boxes, 2000x1320 raster)")
    print(f"{'marks':>8} {'median ms':>10} {'p95 ms':>8} {'pyramid MB':>11}")
    for n, median, p95, nbytes in bench_highlight_build(
            [100, 1_000, 10_000, 100_000]):
        print(f"{n:8,d} {median:10.1f} {p95:8.1f} {nbytes / 2**20:11.1f}")

    rows = bench_highlight_scale(args.overlay_boxes, args.overlay_marks,
                                 pixel=args.overlay_pixel,
                                 legacy=args.legacy_overlay)
    for marks, width, height, new_ms, new_bytes, old_ms, old_bytes in rows:
        print(f"\nHighlight {marks:,} of {args.overlay_boxes:,} boxes, "
              f"{width}x{height} raster")
        print(f"  ID+cov pyr:   {new_ms:8.0f} ms  {new_bytes / 2**20:8.1f} MB")
        if old_ms is not None:
            print(f"  old ARGB pyr: {old_ms:8.0f} ms  "
                  f"{old_bytes / 2**20:8.1f} MB")

    n, build_ms, point_ms, rect_ms = bench_index(args.large_index)
    print(f"\nBoxIndex on {n:,} boxes: build {build_ms:.0f} ms, "
          f"point {point_ms:.3f} ms, small rect {rect_ms:.3f} ms")

    if args.sparse_drive:
        rows = bench_sparse_markers(snapshot_dir=args.snapshot_dir)
        print("\nSparse marker path (10M boxes, 2600x1800 extent, 1400x800 fit)")
        print(f"{'marks':>8} {'build ms':>9} {'payload KB':>11} "
              f"{'paint med':>10} {'p95 ms':>8}")
        for marks, build_ms, med, p95, nbytes in rows:
            print(f"{marks:8,d} {build_ms:9.2f} {nbytes / 1024:11.1f} "
                  f"{med:10.1f} {p95:8.1f}")

    if args.grid_caps:
        rows = bench_grid_caps()
        print("\nDense highlight grid caps (10M boxes, base pixel 0.3)")
        print(f"{'cap':>6} {'grid':>11} {'marks':>8} {'build ms':>9} {'MB':>7}")
        for cap, width, height, _pixel, marks, ms, nbytes in rows:
            print(f"{cap:6d} {width:5d}x{height:<5d} {marks:8,d} "
                  f"{ms:9.0f} {nbytes / 2**20:7.1f}")


if __name__ == "__main__":
    main()
