"""Instance metadata, spatial lookup, and selection model (no Qt)."""
import json

import numpy as np
import pytest

from vlsi_viewer.instances import (
    BoxIndex, InstanceSelection, class_masks, find_instances, placed_instance,
    visible_mask,
)
from vlsi_viewer.physical import build_physical


def _write_cells(path, specs):
    data = {}
    for name, attrs in specs.items():
        base = {"area": attrs.get("size_x", 1) * attrs.get("size_y", 1)}
        base.update(attrs)
        data[name] = base
    path.write_text(json.dumps(data))


def _write_block(tmp_path, name, instances, boundary, fname=None):
    p = tmp_path / (fname or f"{name}.json")
    p.write_text(json.dumps({"top_name": name, "instances": instances,
                             "boundary": boundary}))
    return str(p)


def _sample(tmp_path):
    cells = tmp_path / "cells.json"
    _write_cells(cells, {
        "STD": {"size_x": 2, "size_y": 1},
        "FILL": {"size_x": 1, "size_y": 1, "is_physical_only": True},
        "MAC": {"size_x": 8, "size_y": 4, "is_macro": True},
    })
    top = _write_block(tmp_path, "TOP", {
        "a": {"cell_name": "STD", "location_x": 0, "location_y": 0},
        "b": {"cell_name": "STD", "location_x": 4, "location_y": 0, "orient": "FN"},
        "f": {"cell_name": "FILL", "location_x": 0, "location_y": 4},
        "m": {"cell_name": "MAC", "location_x": 10, "location_y": 10},
    }, boundary=[(0, 0), (20, 20)])
    return build_physical([top], str(cells), grid_size=4.0)


def test_class_masks_partition_the_placed_boxes(tmp_path):
    data = _sample(tmp_path)
    masks = class_masks(data)
    assert masks["standard"].tolist() == [True, True, False, False]
    assert masks["physical"].tolist() == [False, False, True, False]
    assert masks["macro"].tolist() == [False, False, False, True]
    assert visible_mask(data, {"standard"}).tolist() == masks["standard"].tolist()
    assert visible_mask(data, {"standard", "macro"}).tolist() == [True, True, False, True]


def test_layout_class_masks_split_the_silhouette_by_class(tmp_path):
    from vlsi_viewer.layout_map import build_class_masks

    data = _sample(tmp_path)
    masks, pixel = build_class_masks(
        data._geom, data._is_macro, data._is_phys_only, data.extent,
        data.grid_size)

    def at(mask, x, y):
        return bool(mask[int(y / pixel), int(x / pixel)])

    assert at(masks["standard"], 1, 0.5)       # a
    assert at(masks["standard"], 5, 0.5)       # b
    assert not at(masks["physical"], 1, 0.5)
    assert at(masks["physical"], 0.5, 4.5)     # FILL
    assert not at(masks["standard"], 0.5, 4.5)
    # macros are vector overlays, not in either raster class
    assert not at(masks["standard"], 12, 12)
    assert not at(masks["physical"], 12, 12)
    assert np.array_equal(
        data._layout_mask, masks["standard"] | masks["physical"])


def test_placed_instance_reads_identity_master_class_box_and_orientation(tmp_path):
    data = _sample(tmp_path)
    a = placed_instance(data, 0)
    assert (a.name, a.path, a.master, a.cls) == ("a", "TOP/a", "STD", "standard")
    assert a.bbox == pytest.approx((0.0, 0.0, 2.0, 1.0))
    assert a.orient is None                     # no orient supplied
    b = placed_instance(data, 1)
    assert b.orient == "FN"
    f = placed_instance(data, 2)
    assert f.cls == "physical"
    m = placed_instance(data, 3)
    assert (m.cls, m.master) == ("macro", "MAC")
    assert m.bbox == pytest.approx((10.0, 10.0, 18.0, 14.0))


def test_effective_orientation_composes_through_ancestor_frames(tmp_path):
    cells = tmp_path / "cells.json"
    _write_cells(cells, {"C1": {"size_x": 2, "size_y": 2}})
    top = _write_block(tmp_path, "TOP", {
        "sub": {"cell_name": "SUB", "location_x": 4, "location_y": 0, "orient": "W"},
    }, boundary=[(0, 0), (20, 20)], fname="top.json")
    sub = _write_block(tmp_path, "SUB", {
        "leaf": {"cell_name": "C1", "location_x": 0, "location_y": 0, "orient": "S"},
    }, boundary=[(0, 0), (10, 10)], fname="sub.json")
    data = build_physical([top, sub], str(cells), grid_size=4.0)
    info = placed_instance(data, 0)
    assert info.path == "TOP/sub/leaf"
    assert info.orient == "E"                   # W @ S = E


def test_ancestor_orientation_is_kept_when_a_leaf_omits_orient(tmp_path):
    cells = tmp_path / "cells.json"
    _write_cells(cells, {"C1": {"size_x": 2, "size_y": 2}})
    top = _write_block(tmp_path, "TOP", {
        "sub": {"cell_name": "SUB", "location_x": 4, "location_y": 0, "orient": "W"},
    }, boundary=[(0, 0), (20, 20)], fname="top_inherit.json")
    sub = _write_block(tmp_path, "SUB", {
        "leaf": {"cell_name": "C1", "location_x": 0, "location_y": 0},
    }, boundary=[(0, 0), (10, 10)], fname="sub_inherit.json")
    data = build_physical([top, sub], str(cells), grid_size=4.0)
    assert placed_instance(data, 0).orient == "W"


def test_find_instances_exact_and_prefix_over_sorted_paths(tmp_path):
    data = _sample(tmp_path)
    idx, total = find_instances(data, "TOP/b")
    assert (idx.tolist(), total) == ([1], 1)
    idx, total = find_instances(data, "b")       # top name may be omitted
    assert (idx.tolist(), total) == ([1], 1)
    idx, total = find_instances(data, "TOP")
    assert (idx.tolist(), total) == ([0, 1, 2, 3], 4)
    idx, total = find_instances(data, "TOP", limit=2)
    assert (idx.tolist(), total) == ([0, 1], 4)
    idx, total = find_instances(data, "TOP/missing")
    assert idx.size == 0 and total == 0


def test_box_index_point_and_rect_queries_use_true_intersection(tmp_path):
    data = _sample(tmp_path)
    index = BoxIndex(data._geom, data.extent, data.grid_size)
    assert index.point(1.0, 0.5).tolist() == [0]
    assert index.point(4.5, 0.5).tolist() == [1]
    assert index.point(10.5, 10.5).tolist() == [3]
    assert index.point(19.0, 19.0).size == 0
    # The rectangle touches a and b but does not contain either box fully.
    assert index.rect(1.5, 0.25, 4.5, 0.75).tolist() == [0, 1]
    assert index.rect(2.5, 0.0, 3.5, 1.0).size == 0
    mask = class_masks(data)["macro"]
    assert index.point(1.0, 0.5, mask=mask).size == 0
    assert index.rect(0, 0, 20, 20, mask=mask).tolist() == [3]


def test_box_index_multi_chunk_preserves_every_bucket_entry():
    # Eight boxes overlap bucket 0 across four chunks (chunk=2). A scatter
    # without per-bucket write cursors leaves only the last chunk and garbage.
    boxes = np.array([[0, 0, 1, 1], [0, 1, 1, 2], [0.2, 0.2, 1.2, 1.2],
                      [0.5, 0, 1.5, 1], [0.1, 0.4, 0.9, 1.4], [0, 0.5, 1, 1.5],
                      [0.3, 0.1, 1.3, 1.1], [0.4, 0.3, 1.4, 1.3]],
                     dtype=np.float32)
    index = BoxIndex(boxes, (0, 0, 20, 20), 4.0, chunk=2)
    expected = list(range(len(boxes)))
    for bucket in range(25):
        lo, hi = int(index._starts[bucket]), int(index._starts[bucket + 1])
        got = sorted(int(v) for v in index._items[lo:hi])
        want = expected if bucket == 0 else []
        assert got == want, f"bucket {bucket}: {got} != {want}"
    assert index.point(0.5, 1.0).tolist() == expected
    assert index.rect(0.0, 0.0, 2.0, 2.0).tolist() == expected


def test_box_index_handles_boxes_larger_than_the_bucket_limit(tmp_path):
    # grid_size=1 makes the 8x4 macro span 32 buckets -> the large-box path.
    data = _sample(tmp_path)
    index = BoxIndex(data._geom, data.extent, 1.0, max_buckets=16)
    assert index.point(17.5, 13.5).tolist() == [3]
    assert index.rect(16.0, 12.0, 17.0, 13.0).tolist() == [3]
    assert index.point(19.5, 13.5).size == 0


def test_instance_selection_operations_are_sorted_and_unique():
    sel = InstanceSelection()
    sel.replace([2, 1, 2])
    assert sel.indices.tolist() == [1, 2]
    sel.add([0, 2])
    assert sel.indices.tolist() == [0, 1, 2]
    sel.remove([1, 9])
    assert sel.indices.tolist() == [0, 2]
    sel.toggle([2, 3])
    assert sel.indices.tolist() == [0, 3]
    assert len(sel) == 2
    sel.clear()
    assert sel.indices.size == 0


def test_instance_selection_bbox_and_class_breakdown(tmp_path):
    data = _sample(tmp_path)
    sel = InstanceSelection([0, 1, 3])
    assert sel.bbox(data._geom) == pytest.approx((0.0, 0.0, 18.0, 14.0))
    assert sel.class_counts(data) == {"standard": 2, "macro": 1}
    empty = InstanceSelection()
    assert empty.bbox(data._geom) is None
    assert empty.class_counts(data) == {}
