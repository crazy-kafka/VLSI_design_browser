"""CLI parsing for the three input flows.

The flags are now grouped under subcommands (``json`` / ``verilog`` / ``def``), so the
bare-flags form is a usage error - the tests below pin both that break and the shape of
each subcommand.
"""
import json

import pytest

from vlsi_viewer import config
from vlsi_viewer.cli import parse_args, resolve_inputs

SAMPLE = "sample_data/eda"
JSON_ARGS = ["json", "--cell_info", "cell.json", "--block_info", "a.json"]
VERILOG_ARGS = ["verilog", "--verilog", "core.v", "--lef", "cells.lef", "--top", "core"]
DEF_ARGS = ["def", "--def", "core.def", "--lef", "cells.lef"]


def test_json_defaults():
    args = parse_args(JSON_ARGS)
    assert args.cmd == "json"
    assert args.cell_info == "cell.json"
    assert args.block_info == ["a.json"]
    assert args.min_instances == config.DEFAULT_MIN_INST_COUNT
    assert args.include_macros is False
    assert args.compare_block_info is None
    assert args.cache_dir is None
    assert args.force is False
    assert args.verbose is False
    assert args.grid_size == config.DEFAULT_GRID_SIZE
    assert args.contour_gap is None
    assert args.contour_backend == config.DEFAULT_CONTOUR_BACKEND
    assert args.contour_pixel is None
    assert args.contour_max_side is None
    assert args.physical_mode is False


def test_json_multiple_blocks_and_flags():
    args = parse_args([
        "json",
        "--cell_info", "cell.json",
        "--block_info", "a.json", "b.json", "c.json",
        "--compare_block_info", "a2.json", "b2.json",
        "--min-instances", "0",
        "--include-macros",
        "--cache-dir", "/tmp/cache",
        "--force",
        "--verbose",
        "--grid_size", "5.0",
        "--contour_gap", "12.0",
        "--contour_backend", "exact",
        "--contour_pixel", "0.57",
        "--contour_max_side", "2048",
    ])
    assert args.block_info == ["a.json", "b.json", "c.json"]
    assert args.compare_block_info == ["a2.json", "b2.json"]
    assert args.min_instances == 0
    assert args.include_macros is True
    assert args.cache_dir == "/tmp/cache"
    assert args.force is True
    assert args.verbose is True
    assert args.grid_size == 5.0
    assert args.contour_gap == 12.0
    assert args.contour_backend == "exact"
    assert args.contour_pixel == 0.57
    assert args.contour_max_side == 2048


def test_contour_backend_none_is_accepted():
    args = parse_args(JSON_ARGS + ["--contour_backend", "none"])
    assert args.contour_backend == "none"


def test_json_required_flags():
    with pytest.raises(SystemExit):
        parse_args(["json"])
    with pytest.raises(SystemExit):
        parse_args(["json", "--cell_info", "cell.json"])  # missing --block_info


def test_version_flag():
    with pytest.raises(SystemExit):
        parse_args(["--version"])


def test_subcommand_is_required():
    """Breaking change: the flags moved under subcommands, so bare flags now fail."""
    with pytest.raises(SystemExit):
        parse_args([])
    with pytest.raises(SystemExit):
        parse_args(["--cell_info", "cell.json", "--block_info", "a.json"])


def test_verilog_subcommand():
    args = parse_args(VERILOG_ARGS + ["--compare_verilog", "v2.v"])
    assert args.cmd == "verilog"
    assert args.verilog == ["core.v"]
    assert args.lef == ["cells.lef"]
    assert args.top == "core"
    assert args.compare_verilog == ["v2.v"]
    assert args.compare_top is None       # falls back to --top
    assert args.out is None
    assert args.verbose is False

    with pytest.raises(SystemExit):
        parse_args(["verilog", "--verilog", "core.v"])   # missing --lef and --top


def test_verilog_has_no_physical_mode():
    """A netlist has no placement, so the flag is absent rather than rejected later."""
    with pytest.raises(SystemExit):
        parse_args(VERILOG_ARGS + ["--physical_mode"])
    with pytest.raises(SystemExit):
        parse_args(VERILOG_ARGS + ["--grid_size", "2.0"])


def test_def_subcommand():
    args = parse_args(DEF_ARGS + ["--physical_mode", "--grid_size", "2.0"])
    assert args.cmd == "def"
    assert args.def_files == ["core.def"]     # dest is not `def`: that is a keyword
    assert args.physical_mode is True
    assert args.grid_size == 2.0
    assert args.top is None              # falls back to the DEF DESIGN name

    # physical and compare stay mutually exclusive, as in the json flow
    with pytest.raises(SystemExit):
        parse_args(DEF_ARGS + ["--physical_mode", "--compare_def", "v2.def"])
    assert parse_args(DEF_ARGS + ["--compare_def", "v2.def"]).compare_def == ["v2.def"]


def test_resolve_inputs_def_returns_in_memory_data(tmp_path):
    """`def` converts to the very structures the `json` subcommand reads - in memory."""
    from vlsi_viewer.loader import load_block, load_cell_info

    args = parse_args(["def", "--def", f"{SAMPLE}/core.def", "--lef", f"{SAMPLE}/cells.lef"])
    cells, blocks, compare, pins = resolve_inputs(args)
    assert compare is None
    assert isinstance(cells, dict) and isinstance(blocks[0], dict)
    # The def flow is the one that can carry pin geometry, for the pin-density map. The
    # sample LEF's rails are already out of it: USE POWER/GROUND never reaches this table.
    assert pins and set(pins) <= set(cells)
    assert all(centres for centres in pins.values())

    name, df, boundary = load_block(blocks[0])
    assert name == "core" and boundary is not None and len(df) > 0
    assert len(load_cell_info(cells)) == 20


def test_def_flow_passes_the_cell_table_to_both_conversions(monkeypatch):
    """The FILL*-instance rule needs the LEF-derived is_physical_only flag."""
    import vlsi_viewer.parsers.convert as convert

    calls = []
    real = convert.instance_info_from_def

    def spy(path, top=None, cells=None):
        calls.append(cells)
        return real(path, top, cells=cells)

    monkeypatch.setattr(convert, "instance_info_from_def", spy)
    cells, _blocks, _compare, _pins = resolve_inputs(parse_args([
        "def", "--def", f"{SAMPLE}/core.def",
        "--compare_def", f"{SAMPLE}/core.def",
        "--lef", f"{SAMPLE}/cells.lef"]))

    assert len(calls) == 2 and all(c is cells for c in calls)


def test_no_file_is_written_without_out(tmp_path):
    """A def/verilog run must leave the input directory exactly as it found it."""
    import os

    before = _tree(SAMPLE)
    for argv in (["def", "--def", f"{SAMPLE}/core.def", "--lef", f"{SAMPLE}/cells.lef"],
                 ["verilog", "--verilog", f"{SAMPLE}/core.v",
                  "--lef", f"{SAMPLE}/cells.lef", "--top", "core"]):
        resolve_inputs(parse_args(argv))
    assert _tree(SAMPLE) == before
    # The sample ships its power data for `--json`, and that is the only JSON in it: a run that
    # dumped a converted copy beside its inputs would show up right here.
    assert [p for p in _tree(SAMPLE) if p.endswith(".json")] == ["core.power.json"]


def _block_name(top, compare=False):
    """``<top>.instance_info.json`` / ``<top>.instance_info.compare.json`` - the rule.

    The name follows the design's top cell, not the input file.
    """
    return f"{top}.instance_info" + (".compare" if compare else "") + ".json"


# Per flow: the CLI arguments, and the name the instance JSON is dumped under. Both
# flows produce a design whose top is `core`.
OUT_FLOWS = {
    "def": (["def", "--def", f"{SAMPLE}/core.def", "--lef", f"{SAMPLE}/cells.lef"],
            _block_name("core")),
    "verilog": (["verilog", "--verilog", f"{SAMPLE}/core.v",
                 "--lef", f"{SAMPLE}/cells.lef", "--top", "core"],
                _block_name("core")),
}


@pytest.mark.parametrize("flow", sorted(OUT_FLOWS))
def test_out_dump_is_a_faithful_copy(tmp_path, flow):
    """`--out` must write the converted structures exactly, not an approximation.

    Both the cell library and the block are checked for content equality with the
    in-memory data, and then loaded back to confirm the dumped *pair* reproduces the
    same design - which is the point of dumping them at all.
    """
    import pandas as pd

    from vlsi_viewer.loader import load_block, load_cell_info
    from vlsi_viewer.metrics import build_design

    argv, block_name = OUT_FLOWS[flow]
    cells, blocks, _compare, _pins = resolve_inputs(parse_args(argv + ["--out", str(tmp_path)]))

    cell_path = tmp_path / "cell_info.json"
    block_path = tmp_path / block_name
    assert cell_path.exists() and block_path.exists()
    assert json.loads(cell_path.read_text(encoding="utf-8")) == cells
    assert json.loads(block_path.read_text(encoding="utf-8")) == blocks[0]

    load_block(str(block_path))
    load_cell_info(str(cell_path))
    from_memory = build_design(blocks, cells)
    from_disk = build_design([str(block_path)], str(cell_path))
    pd.testing.assert_frame_equal(from_memory.hier, from_disk.hier)
    assert from_memory.roots == from_disk.roots


@pytest.mark.parametrize("flow", sorted(OUT_FLOWS))
def test_compare_dump_keeps_both_sides(tmp_path, flow):
    """Neither side of a diff may be lost, even when both name the same top cell.

    A diff's two sides are normally the *same* file name in different directories
    (`v1/core.def` against `v2/core.def`) and describe the same design, so both infer the
    top `core`; only the `.compare` suffix keeps them apart.
    """
    import os
    import shutil

    argv, block_name = OUT_FLOWS[flow]
    flag = "--def" if flow == "def" else "--verilog"
    source = argv[argv.index(flag) + 1]

    v1, v2 = tmp_path / "v1", tmp_path / "v2"
    v1.mkdir(), v2.mkdir()
    for directory in (v1, v2):
        shutil.copyfile(source, directory / os.path.basename(source))

    out = tmp_path / "out"
    argv = [a.replace(source, str(v1 / os.path.basename(source))) for a in argv]
    argv += (["--compare_def", str(v2 / os.path.basename(source))] if flow == "def"
             else ["--compare_verilog", str(v2 / os.path.basename(source))])
    resolve_inputs(parse_args(argv + ["--out", str(out)]))

    assert (out / block_name).exists()
    assert (out / _block_name("core", compare=True)).exists()
    assert len(os.listdir(out)) == 3      # both blocks, plus the one shared cell library


def test_merged_lefs_write_one_cell_dump(tmp_path):
    """Several LEF files are ONE library, so `--out` writes a single `cell_info.json`."""
    import os
    import shutil

    second = tmp_path / "extra.lef"
    shutil.copyfile(f"{SAMPLE}/cells.lef", second)
    out = tmp_path / "out"
    resolve_inputs(parse_args([
        "def", "--def", f"{SAMPLE}/core.def",
        "--lef", f"{SAMPLE}/cells.lef", str(second), "--out", str(out)]))
    assert sorted(os.listdir(out)) == ["cell_info.json", _block_name("core")]


def test_merged_verilog_files_write_one_dump(tmp_path):
    """Several Verilog files are ONE netlist, so `--out` writes one block file."""
    import os
    import shutil

    second = tmp_path / "extra.v"
    shutil.copyfile(f"{SAMPLE}/core.v", second)
    out = tmp_path / "out"
    _cells, blocks, _compare, _pins = resolve_inputs(parse_args([
        "verilog", "--verilog", f"{SAMPLE}/core.v", str(second),
        "--lef", f"{SAMPLE}/cells.lef", "--top", "core", "--out", str(out)]))
    assert len(blocks) == 1
    assert sorted(os.listdir(out)) == ["cell_info.json", _block_name("core")]


def test_block_dump_is_named_after_the_top_cell(tmp_path):
    """The name follows the design, not the input file.

    In def mode the top is inferred from the DEF `DESIGN` statement; `--top` overrides it,
    and so overrides the dump name with it.
    """
    import os

    for extra, top in (([], "core"), (["--top", "renamed"], "renamed")):
        out = tmp_path / f"out_{top}"
        resolve_inputs(parse_args([
            "def", "--def", f"{SAMPLE}/core.def", "--lef", f"{SAMPLE}/cells.lef"]
            + extra + ["--out", str(out)]))
        assert sorted(os.listdir(out)) == ["cell_info.json", _block_name(top)]


def test_dump_warns_when_two_inputs_share_an_output_name(tmp_path, caplog):
    """Two same-named DEFs are separate blocks, so their dumps must not be silent."""
    import logging
    import os
    import shutil

    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    for directory in (a, b):
        shutil.copyfile(f"{SAMPLE}/core.def", directory / "core.def")

    with caplog.at_level(logging.WARNING, logger="vlsi_viewer.cli"):
        resolve_inputs(parse_args([
            "def", "--def", str(a / "core.def"), str(b / "core.def"),
            "--lef", f"{SAMPLE}/cells.lef", "--out", str(tmp_path / "out")]))
    assert any("same output name" in r.message for r in caplog.records)


def test_resolve_inputs_verilog_multi_file_is_one_design(tmp_path):
    args = parse_args(["verilog", "--verilog", f"{SAMPLE}/core.v",
                       f"{SAMPLE}/core.v",      # the same netlist twice
                       "--compare_verilog", f"{SAMPLE}/core.v",
                       "--lef", f"{SAMPLE}/cells.lef", "--top", "core"])
    cells, blocks, compare, pins = resolve_inputs(args)
    assert pins is None          # verilog has no LEF geometry to take pins from
    # several files make ONE design, so one block here and one in the compare set
    assert len(blocks) == 1 and len(compare) == 1
    assert set(blocks[0]["instances"]) == set(compare[0]["instances"])


def _tree(root):
    """Relative paths of every file under ``root``."""
    import os

    return {os.path.relpath(os.path.join(dirpath, name), root)
            for dirpath, _dirnames, filenames in os.walk(root)
            for name in filenames}


def test_resolve_inputs_json_passes_through():
    args = parse_args(JSON_ARGS)
    assert resolve_inputs(args) == ("cell.json", ["a.json"], None, None)


def test_quickstart_shortcuts_are_valid():
    """Every quickstart shortcut must parse, and its sample files must exist."""
    import os

    import quickstart

    for name in quickstart.SHORTCUTS:
        argv = quickstart.argv_for(name)
        parse_args(argv)          # raises SystemExit if a shortcut drifts from the CLI
        sources = [a for a in argv if a.endswith((".json", ".def", ".v", ".lef"))]
        assert sources, argv
        for path in sources:
            assert os.path.exists(path), f"{name}: missing sample {path}"


def test_quickstart_cparser_switch_reaches_the_cli(monkeypatch):
    """`--cparser` is a shortcut for the CLI's `--def-parser c`."""
    import quickstart
    import vlsi_viewer.cli as cli

    seen = {}

    def fake_main(argv):
        seen["argv"] = list(argv)
        return 0

    monkeypatch.setattr(cli, "main", fake_main)
    assert quickstart.main(["def", "--cparser"]) == 0
    argv = seen["argv"]
    assert "--cparser" not in argv
    index = argv.index("--def-parser")
    assert argv[index + 1] == "c"

    seen.clear()
    assert quickstart.main(["metal", "--def-parser", "c"]) == 0
    index = seen["argv"].index("--def-parser")
    assert seen["argv"][index + 1] == "c"


# -- --json: the incremental fill -------------------------------------------------

# The parse-only fixtures above use bare names; a run that reads files needs the sample paths.
POWER_ARGS = ["def", "--def", f"{SAMPLE}/core.def", "--lef", f"{SAMPLE}/cells.lef",
              "--json", f"{SAMPLE}/core.power.json"]


def test_json_flag_parses_on_the_flows_that_need_it():
    """`--json` exists exactly where the input carries no attributes of its own.

    Not on `json`, whose files *are* the data, and not on `metal`, where `--j` would become an
    ambiguous abbreviation of `--jobs` - the same "the flag is simply absent" shape that keeps
    physical mode off the verilog subcommand.
    """
    assert parse_args(DEF_ARGS).json_files is None
    assert parse_args(VERILOG_ARGS).json_files is None
    assert parse_args(DEF_ARGS + ["--json", "a.json", "b.json"]).json_files == ["a.json", "b.json"]
    assert parse_args(VERILOG_ARGS + ["--json", "p.json"]).json_files == ["p.json"]

    for argv in (JSON_ARGS + ["--json", "a.json"],
                 ["metal", "--lef", "l.lef", "--tech-lef", "t.lef", "--json", "a.json"]):
        with pytest.raises(SystemExit):
            parse_args(argv)


def test_the_power_warning_only_fires_when_nothing_was_filled(caplog):
    """The old message stays for a run that was given no data, and gives way to what happened.

    A user who passed `--json` and got no power is the case that must not read like the case
    where they passed nothing at all.
    """
    import logging

    with caplog.at_level(logging.INFO, logger="vlsi_viewer.cli"):
        resolve_inputs(parse_args(["def", "--def", f"{SAMPLE}/core.def",
                                   "--lef", f"{SAMPLE}/cells.lef"]))
    assert "carries no power data" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="vlsi_viewer.cli"):
        resolve_inputs(parse_args(POWER_ARGS))
    assert "carries no power data" not in caplog.text
    assert "annotated 3994 of 3994 design instance(s) (100.0%) from 1 file(s)" in caplog.text
    assert "JSON records matched 3994 of 3994 (100.0%)" in caplog.text


def test_a_json_file_that_matches_nothing_says_so(caplog, tmp_path):
    """The warning that matters most: data was supplied and none of it was used."""
    import logging

    other = tmp_path / "other.json"
    other.write_text(json.dumps({"top_name": "something_else", "instances": {"a": {}}}))
    stale = ["def", "--def", f"{SAMPLE}/core.def", "--lef", f"{SAMPLE}/cells.lef",
             "--json", str(other)]
    with caplog.at_level(logging.WARNING, logger="vlsi_viewer.cli"):
        resolve_inputs(parse_args(stale))
    assert "still carries no power data" in caplog.text


def test_the_out_dump_carries_the_fill_and_reloads(tmp_path):
    """The incremental contract: what `--out` writes is an ordinary input to the `json` flow.

    Filling before the dump is what makes that true, and it is also why the dump stays
    content-identical to the in-memory blocks `resolve_inputs` returns.
    """
    from vlsi_viewer.loader import load_block

    out = tmp_path / "out"
    args = parse_args(POWER_ARGS + ["--out", str(out)])
    _cells, blocks, _compare, _pins = resolve_inputs(args)

    with open(out / "core.instance_info.json", encoding="utf-8") as fh:
        dumped = json.load(fh)
    assert dumped == blocks[0]
    powered = [record for record in dumped["instances"].values() if "leakage_power" in record]
    assert len(powered) == len(dumped["instances"])

    # ... and the `json` flow reads it back with the values intact.
    name, df, _boundary = load_block(str(out / "core.instance_info.json"))
    assert name == "core" and df["leakage_power"].sum() > 0


def test_a_flattened_override_survives_the_out_dump(tmp_path):
    """A per-placement value rides in the root block's ``power_overrides`` and reloads."""
    from vlsi_viewer.loader import load_block
    from vlsi_viewer.parsers.convert import instance_info_from_def

    metal = "sample_data/metal"
    sub = instance_info_from_def(f"{metal}/sub.def")
    leaf = sorted(sub["instances"])[0]
    power = tmp_path / "power.json"
    power.write_text(json.dumps({"top_name": "TOP", "instances": {
        f"u0/{leaf}": {"leakage_power": 0.5}}}))

    out = tmp_path / "out"
    _cells, blocks, _compare, _pins = resolve_inputs(parse_args([
        "def", "--def", f"{metal}/top.def", f"{metal}/sub.def",
        "--lef", f"{metal}/cells.lef", "--json", str(power), "--out", str(out)]))

    with open(out / "TOP.instance_info.json", encoding="utf-8") as fh:
        dumped = json.load(fh)
    assert dumped == blocks[0]
    override = {f"TOP/u0/{leaf}": {"leakage_power": 0.5}}
    assert dumped["power_overrides"] == override

    name, df, _boundary = load_block(str(out / "TOP.instance_info.json"))
    assert name == "TOP"
    assert df.attrs["power_overrides"] == override


def test_a_missing_json_file_is_a_cli_error(capsys, tmp_path):
    """A path that is not there is a wrong argument, not a run with a partial fill."""
    from vlsi_viewer.cli import main

    argv = ["def", "--def", f"{SAMPLE}/core.def", "--lef", f"{SAMPLE}/cells.lef",
            "--json", str(tmp_path / "nope.json"), "--out", str(tmp_path)]
    assert main(argv) == 1
    assert "error: instance json" in capsys.readouterr().err

# -- physical mode loads its inputs once ---------------------------------------------

class _FakeApp:
    def __init__(self, *_args, **_kwargs):
        pass

    def exec_(self):
        return 0


class _FakeWindow:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    def show(self):
        pass


def _fake_qt(monkeypatch):
    from PyQt5 import QtWidgets
    from vlsi_viewer import theme, ui_main

    monkeypatch.setattr(QtWidgets, "QApplication", _FakeApp)
    monkeypatch.setattr(theme, "apply_theme", lambda app: None)
    monkeypatch.setattr(ui_main, "MainWindow", _FakeWindow)


def test_physical_cli_loads_json_inputs_once(tmp_path, monkeypatch):
    from vlsi_viewer import cli as cli_mod
    from vlsi_viewer import metrics as metrics_mod

    cell = tmp_path / "cell.json"
    cell.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    top = tmp_path / "top.json"
    top.write_text(json.dumps({
        "top_name": "TOP",
        "boundary": [(0, 0), (20, 20)],
        "instances": {"c": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
    }))
    calls = []
    orig_block = metrics_mod.load_block
    orig_cells = metrics_mod.load_cell_info
    monkeypatch.setattr(metrics_mod, "load_block",
                        lambda src: calls.append("block") or orig_block(src))
    monkeypatch.setattr(metrics_mod, "load_cell_info",
                        lambda src: calls.append("cell") or orig_cells(src))
    _fake_qt(monkeypatch)

    rc = cli_mod.main(["json", "--cell_info", str(cell), "--block_info", str(top),
                       "--physical_mode"])
    assert rc == 0
    assert calls == ["block", "cell"]


def test_physical_cli_loads_in_memory_inputs_once(monkeypatch):
    from vlsi_viewer import cli as cli_mod
    from vlsi_viewer import metrics as metrics_mod

    cells = {"C1": {"area": 4, "size_x": 2, "size_y": 2}}
    block = {"top_name": "TOP", "boundary": [[0, 0], [20, 20]],
             "instances": {"c": {"cell_name": "C1", "location_x": 0, "location_y": 0}}}
    monkeypatch.setattr(cli_mod, "resolve_inputs",
                        lambda args: (cells, [block], None, None))
    calls = []
    orig_block = metrics_mod.load_block
    orig_cells = metrics_mod.load_cell_info
    monkeypatch.setattr(metrics_mod, "load_block",
                        lambda src: calls.append("block") or orig_block(src))
    monkeypatch.setattr(metrics_mod, "load_cell_info",
                        lambda src: calls.append("cell") or orig_cells(src))
    _fake_qt(monkeypatch)

    rc = cli_mod.main(["json", "--cell_info", "cell.json", "--block_info", "block.json",
                       "--physical_mode"])
    assert rc == 0
    assert calls == ["block", "cell"]


def test_compare_reuses_the_cell_table_between_designs(tmp_path, monkeypatch):
    from vlsi_viewer import cli as cli_mod
    from vlsi_viewer import metrics as metrics_mod

    cell = tmp_path / "cell.json"
    cell.write_text(json.dumps({"C1": {"area": 4, "size_x": 2, "size_y": 2}}))
    b1 = tmp_path / "b1.json"
    b1.write_text(json.dumps({
        "top_name": "TOP",
        "instances": {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
    }))
    b2 = tmp_path / "b2.json"
    b2.write_text(json.dumps({
        "top_name": "TOP",
        "instances": {"a": {"cell_name": "C1", "location_x": 0, "location_y": 0}},
    }))
    calls = []
    orig_cells = metrics_mod.load_cell_info
    monkeypatch.setattr(metrics_mod, "load_cell_info",
                        lambda src: calls.append("cell") or orig_cells(src))
    _fake_qt(monkeypatch)

    rc = cli_mod.main(["json", "--cell_info", str(cell), "--block_info", str(b1),
                       "--compare_block_info", str(b2),
                       "--cache-dir", str(tmp_path / "cache")])
    assert rc == 0
    assert calls == ["cell"]

# -- lazy imports --------------------------------------------------------------------

def test_package_help_and_metal_avoid_heavy_imports():
    import os
    import subprocess
    import sys

    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def run(code):
        return subprocess.check_output([sys.executable, "-c", code],
                                       text=True, cwd=repo).strip().splitlines()[-1]

    assert run("import sys, vlsi_viewer; print('pandas' in sys.modules, "
               "'shapely' in sys.modules)") == "False False"
    assert run(
        "import contextlib, io, sys\n"
        "from vlsi_viewer import cli\n"
        "with contextlib.redirect_stdout(io.StringIO()):\n"
        "    try:\n"
        "        cli.main(['--help'])\n"
        "    except SystemExit:\n"
        "        pass\n"
        "print('pandas' in sys.modules, 'shapely' in sys.modules)\n"
    ) == "False False"
    assert run("import sys, vlsi_viewer.metal; print('pandas' in sys.modules, "
               "'shapely' in sys.modules)") == "False False"


def test_package_exports_still_resolve():
    import vlsi_viewer
    from vlsi_viewer import (DesignData, MACRO_METRICS, METRICS, MetricSpec,
                             STD_METRICS, build_design, load_or_build)

    assert callable(build_design) and callable(load_or_build)
    assert DesignData is not None and MetricSpec is not None
    assert len(METRICS) == len(STD_METRICS) + len(MACRO_METRICS)
    with pytest.raises(AttributeError):
        getattr(vlsi_viewer, "no_such_export")


def _fill_summary(**kw):
    from vlsi_viewer.parsers.convert import FillSummary
    return FillSummary(**kw)


def test_fill_report_prints_annotation_and_match_ratios_without_warning(caplog):
    import logging
    from argparse import Namespace
    from vlsi_viewer.cli import ANNOTATION_WARN_THRESHOLD, _report_fill

    assert ANNOTATION_WARN_THRESHOLD == 0.10
    filled = _fill_summary(files=1, records=100, matched=100, instances=100,
                           total=100, json_records=100, unmatched_records=0)
    with caplog.at_level(logging.INFO, logger="vlsi_viewer.cli"):
        _report_fill(filled, Namespace(cmd="def"), None)
    text = caplog.text
    assert "annotated 100 of 100 design instance(s) (100.0%) from 1 file(s)" in text
    assert "JSON records matched 100 of 100 (100.0%); 0 unmatched, 0 cell mismatch(es)" in text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_fill_report_warns_on_low_coverage_and_high_mismatch(caplog):
    import logging
    from argparse import Namespace
    from vlsi_viewer.cli import _report_fill

    low = _fill_summary(files=1, records=80, matched=80, instances=80, total=100,
                        json_records=80, unmatched_records=0)
    with caplog.at_level(logging.WARNING, logger="vlsi_viewer.cli"):
        _report_fill(low, Namespace(cmd="def"), None)
    assert "low annotation coverage: 20.0% of design instance(s) lack JSON data (20 of 100)" in caplog.text
    assert "high JSON/DEF mismatch" not in caplog.text

    caplog.clear()
    high = _fill_summary(files=1, records=90, matched=90, instances=100, total=100,
                         json_records=100, unmatched_records=8, mismatched_cells=2)
    with caplog.at_level(logging.WARNING, logger="vlsi_viewer.cli"):
        _report_fill(high, Namespace(cmd="def"), None)
    assert "high JSON/DEF mismatch: 10.0% of JSON record(s) mismatched" in caplog.text
    assert "(10 of 100: 8 unmatched, 2 cell mismatches)" in caplog.text
    assert "low annotation coverage" not in caplog.text


def test_fill_report_does_not_warn_below_threshold_or_when_nothing_matched(caplog):
    import logging
    from argparse import Namespace
    from vlsi_viewer.cli import _report_fill

    low = _fill_summary(files=1, records=95, matched=95, instances=95, total=100,
                        json_records=100, unmatched_records=5)
    with caplog.at_level(logging.WARNING, logger="vlsi_viewer.cli"):
        _report_fill(low, Namespace(cmd="def"), None)
    assert "low annotation coverage" not in caplog.text
    assert "high JSON/DEF mismatch" not in caplog.text

    caplog.clear()
    none = _fill_summary(files=1, records=0, matched=0, instances=0, total=100,
                         json_records=100, unmatched_records=100)
    with caplog.at_level(logging.WARNING, logger="vlsi_viewer.cli"):
        _report_fill(none, Namespace(cmd="def"), None)
    assert "still carries no power data" in caplog.text
    assert "low annotation coverage" not in caplog.text
    assert "high JSON/DEF mismatch" not in caplog.text


def test_fill_report_handles_zero_denominators(caplog):
    import logging
    from argparse import Namespace
    from vlsi_viewer.cli import _report_fill

    filled = _fill_summary(files=0, records=0, matched=1, instances=0, total=0,
                           json_records=0)
    with caplog.at_level(logging.INFO, logger="vlsi_viewer.cli"):
        _report_fill(filled, Namespace(cmd="def"), None)
    assert "annotated 0 of 0 design instance(s)" in caplog.text
    assert "low annotation coverage" not in caplog.text
    assert "high JSON/DEF mismatch" not in caplog.text


def test_def_parser_flag_defaults_and_reaches_conversion(monkeypatch):
    """`--def-parser` defaults to pure Python and is forwarded to the converter."""
    import vlsi_viewer.parsers.convert as convert

    assert parse_args(DEF_ARGS).def_parser == "python"
    assert parse_args(DEF_ARGS + ["--def-parser", "c"]).def_parser == "c"

    seen = []

    def fake_cells(lefs, with_pins=False):
        return ({}, None) if with_pins else {}

    def fake_def(path, top=None, cells=None, def_parser="python"):
        seen.append(def_parser)
        return {"top_name": "core", "instances": {}}

    monkeypatch.setattr(convert, "cell_info_from_lef", fake_cells)
    monkeypatch.setattr(convert, "instance_info_from_def", fake_def)
    resolve_inputs(parse_args(DEF_ARGS + ["--def-parser", "c"]))
    assert seen == ["c"]
