"""Regression tests for verified findings from the comprehensive code review."""
import contextlib
import gzip
import io
import json
import logging
import pathlib
from types import SimpleNamespace

import numpy as np
import pytest


# -- PhysicalData path slicing --------------------------------------------------------

def _write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def test_physical_slice_excludes_punctuation_siblings(tmp_path):
    from vlsi_viewer.physical import build_physical

    cells = tmp_path / "cells.json"
    _write_json(cells, {
        "C1": {"area": 4, "size_x": 2, "size_y": 2},
        "CPU": {"area": 16, "size_x": 4, "size_y": 4, "is_macro": True},
    })
    cpu = tmp_path / "cpu.json"
    _write_json(cpu, {"top_name": "CPU", "boundary": [(0, 0), (4, 4)],
                      "instances": {"x": {"cell_name": "C1", "location_x": 0,
                                          "location_y": 0}}})
    top = tmp_path / "top.json"
    _write_json(top, {
        "top_name": "TOP", "boundary": [(0, 0), (100, 100)],
        "instances": {
            "cpu": {"cell_name": "CPU", "location_x": 0, "location_y": 0},
            "cpu-0": {"cell_name": "CPU", "location_x": 10, "location_y": 0},
            "cpu.1": {"cell_name": "CPU", "location_x": 20, "location_y": 0},
            "cpu_aux": {"cell_name": "CPU", "location_x": 30, "location_y": 0},
            "leaf": {"cell_name": "C1", "location_x": 40, "location_y": 0},
        }})
    with contextlib.redirect_stdout(io.StringIO()):
        data = build_physical([str(top), str(cpu)], str(cells), grid_size=10.0)
    assert len(data.boxes_for("TOP/cpu")) == 1
    assert len(data.boxes_for("TOP/cpu-0")) == 1
    assert len(data.boxes_for("TOP/cpu.1")) == 1
    assert len(data.boxes_for("TOP/cpu_aux")) == 1
    # An exact leaf path is still addressable.
    assert len(data.boxes_for("TOP/leaf")) == 1


# -- LEF parser robustness ------------------------------------------------------------

def test_tlef_skips_via_viarule_nond_and_reads_one_line_properties(tmp_path):
    from vlsi_viewer.parsers.LEF.lefParser import TlefParser

    text = """\
VIA V1 DEFAULT
  LAYER M1 ;
END V1
VIARULE VR GENERATE
  LAYER M1 ;
END VR
NONDEFAULTRULE NR
  LAYER M1 ;
END NR
LAYER M1
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  WIDTH 0.1 ;
  SPACING 0.1 ;
  PITCH 0.2 ;
  PROPERTY LEF58_REGION REGION R1 BASEDLAYER M1 ;
END M1
LAYER M2;
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
  WIDTH 0.1 ;
  SPACING 0.1 ;
  PITCH 0.2 ;
END M2
"""
    path = tmp_path / "tech.lef"
    path.write_text(text, encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        layers = TlefParser(str(path)).layers
    assert list(layers) == ["M1", "M2"]
    assert layers["M1"].region_layer is True


def test_tlef_property_semicolon_inside_quotes_does_not_end_early(tmp_path):
    from vlsi_viewer.parsers.LEF.lefParser import TlefParser

    text = """\
LAYER M1
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  WIDTH 0.1 ;
  SPACING 0.1 ;
  PITCH 0.2 ;
  PROPERTY LEF58_REGION "
    REGION R1 BASEDLAYER M1 ;
  " ;
END M1
"""
    path = tmp_path / "tech.lef"
    path.write_text(text, encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        layers = TlefParser(str(path)).layers
    assert layers["M1"].region_layer is True


def test_lef_exact_end_matching_and_pin_shape(tmp_path):
    from vlsi_viewer.parsers.LEF.lefParser import LefParser

    text = """\
MACRO A
  CLASS CORE ;
  SIZE 1 BY 1 ;
  PIN P
    DIRECTION INPUT ;
    USE SIGNAL ;
    PORT
      LAYER M1 ;
      RECT 0.1 0.1 0.3 0.3 ;
    END
  END P
END A
MACRO AND2
  CLASS CORE ;
  SIZE 1 BY 1 ;
  PIN P
    DIRECTION INPUT ;
    USE SIGNAL ;
    PORT
      LAYER M1 ;
      RECT 0.2 0.2 0.4 0.4 ;
    END
  END P
END AND2
"""
    path = tmp_path / "cells.lef"
    path.write_text(text, encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        parser = LefParser([str(path)])
    assert parser._end_matches("  END P", "P")
    assert parser._end_matches("  END AND2", "AND2")
    assert not parser._end_matches("  END PORT", "P")
    assert not parser._end_matches("  END AND2", "A")
    macros = parser.getMacros()
    assert set(macros) == {"A", "AND2"}
    assert macros["A"].pin("P").shape == [(0.1, 0.1), (0.3, 0.3)]
    assert macros["AND2"].pin("P").shape == [(0.2, 0.2), (0.4, 0.4)]


# -- ShapeStream geometry / counters ---------------------------------------------------

class _CollectSink:
    def __init__(self):
        self.rects = []
        self.diagonals = []
        self.polygons = []

    def add_rects(self, layer_index, scope, x0, y0, x1, y1):
        for i in range(len(x0)):
            self.rects.append((layer_index, scope, round(float(x0[i]), 4),
                               round(float(y0[i]), 4), round(float(x1[i]), 4),
                               round(float(y1[i]), 4)))

    def add_diagonal(self, *args):
        self.diagonals.append(args)

    def add_polygon(self, *args):
        self.polygons.append(args)


def _stream():
    from vlsi_viewer.parsers.routing import RouteLayer, ShapeStream, TechRouting

    layer = RouteLayer("M1", 0, "HORIZONTAL", 0.2, 0.1, 0.1)
    sink = _CollectSink()
    stream = ShapeStream(TechRouting([layer]), sink)
    stream.configure(1000, {})
    return stream, sink


def test_special_wire_asymmetric_extensions_preserved_in_both_paths():
    from vlsi_viewer.parsers.routing import SIGNAL

    for x0, x1, e0, e1, expected in (
            (0, 1000, 10, 500, (-0.06, -0.1, 1.55, 0.1)),
            (1000, 0, 10, 500, (-0.55, -0.1, 1.06, 0.1))):
        swire = SimpleNamespace(shape="PATH", layer_name="M1", width=100,
                                x0=x0, y0=0, e0=e0, x1=x1, y1=0, e1=e1)
        net = SimpleNamespace(wiring=[], swiring=[swire], polygons=[], rects=[],
                              via_points=0, virtual_points=0, use=None,
                              is_special=True)
        stream, sink = _stream()
        stream.add_net(net)
        stream.flush()
        assert sink.rects[0][2:] == expected
        stream2, sink2 = _stream()
        stream2._add_special(swire, SIGNAL)
        stream2.flush()
        assert sink2.rects[0][2:] == expected


def test_add_batch_updates_counters_and_flushes():
    from vlsi_viewer.parsers.routing import L_DIAGONALS, L_SHAPES, L_SIGNAL, SIGNAL

    stream, sink = _stream()
    stream.batch = 1
    stream.add_batch("rects", 0, SIGNAL,
                     np.array([[0, 0, 10, 10]], dtype=np.int32))
    assert stream.n_emitted == 1
    assert stream.by_layer[0][L_SHAPES] == 1
    assert stream.by_layer[0][L_SIGNAL] == 1
    assert stream._pending == {}             # batch=1 flushed immediately
    assert len(sink.rects) == 1

    stream.batch = 100
    stream.add_batch("diagonals", 0, SIGNAL,
                     np.array([[0, 0, 10, 10, 5]], dtype=np.int32))
    assert stream.by_layer[0][L_DIAGONALS] == 1
    stream.flush()
    assert stream.n_emitted == 2            # rect + diagonal
    assert len(sink.diagonals) == 1


def test_self_intersecting_polygon_does_not_crash():
    pytest.importorskip("shapely")
    from vlsi_viewer.parsers.DEF.defSPolygon import DefSPolygon
    from vlsi_viewer.parsers.routing import SIGNAL

    stream, sink = _stream()
    polygon = DefSPolygon("M1", [(0, 0), (1000, 1000), (1000, 0), (0, 1000)])
    stream._add_polygon(polygon, SIGNAL)
    stream.flush()
    assert stream.n_emitted >= 1
    assert len(sink.polygons) >= 1


# -- convert cell name flags -----------------------------------------------------------

def test_name_flags_case_insensitive_and_grouped(tmp_path):
    from vlsi_viewer.parsers.convert import cell_info_from_lef

    text = """\
MACRO buf_x1
  CLASS CORE ;
  SIZE 1 BY 1 ;
END buf_x1
MACRO X_CKBD
  CLASS CORE ;
  SIZE 1 BY 1 ;
END X_CKBD
MACRO INV_x2
  CLASS CORE ;
  SIZE 1 BY 1 ;
END INV_x2
"""
    path = tmp_path / "cells.lef"
    path.write_text(text, encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        info = cell_info_from_lef([str(path)])
    assert info["buf_x1"]["is_buffer"] is True
    assert info["X_CKBD"]["is_buffer"] is False
    assert info["INV_x2"]["is_inverter"] is True


# -- parallel / metal / cleanup / empty design ----------------------------------------

def test_reader_does_not_crash_on_end_without_section_name(tmp_path):
    from vlsi_viewer.parallel import Reader

    path = tmp_path / "end.def"
    path.write_text("VERSION 5.8 ;\nDESIGN t ;\nEND   \n", encoding="utf-8")
    lines = list(Reader(str(path))._lines())
    assert any(line.startswith("END") for line in lines)


def test_parser_log_zero_parse_outcome(caplog):
    from vlsi_viewer.parsers import parser_log

    logger = logging.getLogger("vlsi_viewer.test_zero_parse")
    with caplog.at_level(logging.INFO, logger=logger.name):
        parser_log.log_parser_outcome(logger, "metal", "c",
                                      {"c_parses": 0, "fallbacks": 0}, protocol="2")
    assert "effective=none (no DEF parsed)" in caplog.text


def test_empty_design_builds_without_flatten_crash(tmp_path):
    from vlsi_viewer.metrics import build_design

    block = tmp_path / "empty.json"
    _write_json(block, {"top_name": "TOP", "instances": {},
                        "boundary": [[0, 0], [10, 10]]})
    with contextlib.redirect_stdout(io.StringIO()):
        design = build_design([str(block)], "sample_data/cell_info.json")
    assert len(design.hier) == 0
    assert design.metric_values().shape[0] == 0


def test_generic_view_cleanup_and_worker_shutdown_api():
    root = pathlib.Path(__file__).resolve().parent.parent
    generic = (root / "vlsi_viewer" / "genericView.py").read_text(encoding="utf-8")
    coord = (root / "vlsi_viewer" / "coordinateProcess.py").read_text(encoding="utf-8")
    assert "disconncet" not in generic
    assert "from utils import" not in generic
    assert "from utils import" not in coord
    from vlsi_viewer.model import ContourWorker, RegionWorker, ShadowWorker, _LazyDensity
    for cls in (ContourWorker, RegionWorker, ShadowWorker, _LazyDensity):
        assert hasattr(cls, "shutdown")


def test_def_plain_and_gz_utf8_path_and_handle_cleanup(tmp_path, monkeypatch):
    import builtins
    from vlsi_viewer.parsers.DEF.defParser import DefParser

    text = ("VERSION 5.8 ;\nDESIGN parité ;\nUNITS DISTANCE MICRONS 1000 ;\n"
            "DIEAREA ( 0 0 ) ( 100 100 ) ;\nEND DESIGN\n")
    plain = tmp_path / "nonascii.def"
    plain.write_text(text, encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        assert DefParser(plain).designName == "parité"

    packed = tmp_path / "nonascii.def.gz"
    with gzip.open(packed, "wb") as fh:
        fh.write(text.encode("utf-8"))
    with contextlib.redirect_stdout(io.StringIO()):
        assert DefParser(packed).designName == "parité"

    bad = tmp_path / "bad.def"
    bad.write_text("VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS abc ;\n",
                   encoding="utf-8")
    opened = []
    real_open = open

    def tracking_open(*args, **kwargs):
        handle = real_open(*args, **kwargs)
        opened.append(handle)
        return handle

    monkeypatch.setattr(builtins, "open", tracking_open)
    with pytest.raises(AttributeError):
        with contextlib.redirect_stdout(io.StringIO()):
            DefParser(bad)
    assert opened and all(handle.closed for handle in opened)


def test_c_parser_utf8_and_path_inputs(tmp_path):
    from vlsi_viewer.parsers.DEF import cparser
    from vlsi_viewer.parsers.DEF.defParser import DefParser

    if not cparser.is_available():
        pytest.skip("C DEF parser extension not built")
    text = ("VERSION 5.8 ;\nDESIGN parité ;\nUNITS DISTANCE MICRONS 1000 ;\n"
            "DIEAREA ( 0 0 ) ( 100 100 ) ;\nCOMPONENTS 1 ;\n"
            "- u1 C1 + PLACED ( 0 0 ) N ;\nEND COMPONENTS\nEND DESIGN\n")
    path = tmp_path / "nonascii.def"
    path.write_text(text, encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        py = DefParser(path)
        got = cparser.CDefParser(path)
    assert got.backend_used == "python_fallback"
    assert got.designName == py.designName == "parité"


def test_metal_writer_closed_and_part_removed_on_parse_error(tmp_path, monkeypatch):
    from vlsi_viewer import metal as metal_mod
    from vlsi_viewer.metal import build_metal

    def boom(*args, **kwargs):
        raise ValueError("simulated parse failure")

    monkeypatch.setattr(metal_mod, "parse_def", boom)
    with pytest.raises(ValueError, match="simulated parse failure"):
        with contextlib.redirect_stdout(io.StringIO()):
            build_metal(["sample_data/metal/sub.def"],
                        ["sample_data/metal/cells.lef"],
                        ["sample_data/metal/tech.lef"], grid_size=10.0,
                        dump_db=str(tmp_path))
    assert not list(tmp_path.glob("*.part*"))


def test_c_parser_lines_list_mutation_does_not_read_out_of_bounds(tmp_path):
    from vlsi_viewer.parsers.DEF import cparser

    if not cparser.is_available():
        pytest.skip("C DEF parser extension not built")
    text = ("VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
            "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nNONDEFAULTRULES 1 ;\n"
            "- R1\n  + VIA v\n  ;\nEND NONDEFAULTRULES\n"
            "COMPONENTS 1 ;\n- u1 C1 + PLACED ( 0 0 ) N ;\n"
            "END COMPONENTS\nEND DESIGN\n")
    lines = text.splitlines(True)
    seen = []

    def puts(msg, *args, **kwargs):
        seen.append(str(msg))
        if "WARNING" in str(msg):
            lines.clear()

    with contextlib.redirect_stdout(io.StringIO()):
        parser = cparser.CDefParser("mutated.def", lines=lines, parse_ndr=True, puts=puts)
    assert parser.backend_used == "python_fallback"
    assert len(seen) >= 2
