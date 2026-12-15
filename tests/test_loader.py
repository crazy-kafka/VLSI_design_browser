import json
import os

import pandas as pd
import pytest

from vlsi_viewer import schema
from vlsi_viewer.loader import load_block, load_cell_info


def test_load_block_top_and_relative_paths(sample_dir):
    top_name, df, boundary = load_block(os.path.join(sample_dir, "instance_info.json"))
    assert boundary is None
    assert top_name == "TOP"
    df = df.set_index("leaf_instance_name")

    # relative paths (no TOP prefix) + attribute defaulting
    assert df.loc["MACROA/UNIT1/inv_a", "is_physical_only"] == False
    assert df.loc["tap_a", "is_physical_only"] == True
    assert df.loc["MACROA/UNIT1/inv_a", "orient"] == ""
    assert df.loc["MACROA/UNIT1/missing_a", "cell_name"] == "UNKNOWN"


def test_cell_defaults_and_types(sample_dir):
    df = load_cell_info(os.path.join(sample_dir, "cell_info.json"))
    df = df.set_index("cell_name")

    assert df.loc["INV_X1", "area"] == 1.0
    assert df.loc["INV_X1", "is_inverter"] == True
    assert df.loc["INV_X1", "is_register_cell"] == False
    assert df.loc["INV_X1", "register_bit_count"] == 0
    assert df["is_inverter"].dtype == bool
    assert df["register_bit_count"].dtype.kind == "i"
    assert df["area"].dtype.kind == "f"


def test_string_bool_coercion(tmp_path):
    inst = tmp_path / "inst.json"
    inst.write_text(json.dumps({
        "top_name": "TOP",
        "instances": {"a": {"cell_name": "C1", "is_physical_only": "true"}},
    }))
    top_name, df, _ = load_block(str(inst))
    assert top_name == "TOP"
    assert df.loc[0, "is_physical_only"] == True

    cell = tmp_path / "cell.json"
    cell.write_text(json.dumps({
        "C1": {"area": "2.5", "is_macro": 1, "register_bit_count": "3"},
    }))
    cdf = load_cell_info(str(cell))
    assert cdf.loc[0, "area"] == 2.5
    assert cdf.loc[0, "is_macro"] == True
    assert cdf.loc[0, "register_bit_count"] == 3


def test_load_block_boundary_two_points(tmp_path):
    inst = tmp_path / "b.json"
    inst.write_text(json.dumps({
        "top_name": "T", "instances": {},
        "boundary": [(0, 0), (10, 20)],
    }))
    _, _, boundary = load_block(str(inst))
    assert boundary == [(0.0, 0.0), (10.0, 0.0), (10.0, 20.0), (0.0, 20.0)]


def test_load_block_boundary_rectilinear_polygon(tmp_path):
    inst = tmp_path / "b.json"
    inst.write_text(json.dumps({
        "top_name": "T", "instances": {},
        "boundary": [(0, 0), (10, 0), (10, 5), (5, 5), (5, 10), (0, 10)],
    }))
    _, _, boundary = load_block(str(inst))
    assert boundary == [(0.0, 0.0), (10.0, 0.0), (10.0, 5.0), (5.0, 5.0), (5.0, 10.0), (0.0, 10.0)]


def test_load_block_boundary_invalid(tmp_path):
    inst = tmp_path / "b.json"
    # non-axis-aligned edge -> must raise
    inst.write_text(json.dumps({
        "top_name": "T", "instances": {},
        "boundary": [(0, 0), (10, 0), (10, 10), (2, 3)],
    }))
    with pytest.raises(ValueError):
        load_block(str(inst))


def test_load_block_accepts_already_parsed_data(sample_dir):
    """The EDA flows hold the block in memory; no file needs to exist for it."""
    path = os.path.join(sample_dir, "instance_info.json")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)

    by_path = load_block(path)
    by_dict = load_block(data)

    assert by_path[0] == by_dict[0]            # top_name
    assert by_path[2] == by_dict[2]            # boundary
    pd.testing.assert_frame_equal(by_path[1], by_dict[1])


def test_load_cell_info_accepts_already_parsed_data(sample_dir):
    path = os.path.join(sample_dir, "cell_info.json")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)

    pd.testing.assert_frame_equal(load_cell_info(path), load_cell_info(data))


def test_load_block_records_whether_power_was_supplied(tmp_path):
    """After loading, 0.0 means both "zero" and "absent", so presence is recorded here."""
    def attrs(instances):
        path = tmp_path / "block.json"
        path.write_text(json.dumps({"top_name": "T", "instances": instances}))
        return load_block(str(path))[1].attrs

    assert attrs({"a": {"cell_name": "C", "leakage_power": 0.0}})["has_power"]
    assert attrs({"a": {"cell_name": "C", "dynamic_power": 1.5}})["has_power"]
    assert not attrs({"a": {"cell_name": "C"}})["has_power"]
    assert not attrs({"a": {"cell_name": "C", "leakage_power": None}})["has_power"]


def test_load_block_column_path_keeps_coercion_and_empty_table(tmp_path):
    """The column builder must match `_apply_spec` for odd values and an empty block."""
    path = tmp_path / "mixed.json"
    path.write_text(json.dumps({
        "top_name": "T",
        "instances": {
            "a": {"cell_name": "C1", "is_physical_only": "false",
                  "leakage_power": "0", "location_x": "2.5", "orient": 7},
            "b": {"cell_name": "C2", "is_physical_only": "1",
                  "dynamic_power": 0.0, "location_x": 3},
            "c": None,
            "d": {"cell_name": "C4", "leakage_power": None},
        },
    }))
    df = load_block(str(path))[1]
    assert list(df["leaf_instance_name"]) == ["a", "b", "c", "d"]
    assert list(df["is_physical_only"]) == [False, True, False, False]
    assert list(df["location_x"]) == [2.5, 3.0, 0.0, 0.0]
    assert list(df["orient"]) == ["7", "", "", ""]
    assert list(df["leakage_power"]) == [0.0, 0.0, 0.0, 0.0]
    assert df["is_physical_only"].dtype == bool
    assert df["location_x"].dtype.kind == "f"
    assert df["leakage_power"].dtype.kind == "f"
    assert df.attrs["has_power"] is True

    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"top_name": "T", "instances": {}}))
    name, edf, boundary = load_block(str(empty))
    assert name == "T" and len(edf) == 0 and boundary is None
    assert list(edf.columns) == ["leaf_instance_name"] + \
        [spec.name for spec in schema.INSTANCE_ATTRS]
    assert edf["is_physical_only"].dtype == bool
    assert edf["location_x"].dtype.kind == "f"
    assert str(edf["cell_name"].dtype) == "object"
    assert not edf.attrs["has_power"]

