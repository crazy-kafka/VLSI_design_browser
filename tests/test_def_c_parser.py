"""Opt-in CPython C-extension DEF parser (beta) parity and integration tests.

Skipped cleanly when the extension has not been built in this checkout
(``python deploy_def_c_ext.py``).  The default pure-Python paths are covered by the
existing DEF/metal test suites.
"""
import contextlib
import gc
import gzip
import inspect
import io
import logging
import re
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from vlsi_viewer.parsers.DEF import cparser
from vlsi_viewer.parsers.DEF.compiledRe import CompiledRe
from vlsi_viewer.parsers.DEF import defParser as dp
from vlsi_viewer.parsers.DEF.defParser import DefParser

pytestmark = pytest.mark.skipif(
    not cparser.is_available(),
    reason="C DEF parser extension is not built; run python deploy_def_c_ext.py")

ALL = dict(parse_net=True, parse_specialnet=True, parse_ndr=True,
           parse_pin=True, parse_blockage=True)

EDGE = """\
VERSION 5.8 ;
DESIGN edge ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 10000 10000 ) ;
TRACKS X 0 DO 10 STEP 100 MASK 1 SAMEMASK LAYER M1 M2 ;
NONDEFAULTRULES 1 ;
- RULE_A
  + LAYER M1 WIDTH 100 SPACING 200 DIAGWIDTH 50 WIREEXT 10
  + LAYER M2 WIDTH 120
  ;
END NONDEFAULTRULES
COMPONENTS 4 ;
- u1 INV_X1 + PLACED ( 100 200 ) N ;
  - u2 BUF_X1 + SOURCE DIST + FIXED ( 300 400 ) FS ;
- u3 FILL_8 + SOURCE DIST + COVER ( 500 600 ) W ;
- u4 DCAP_4 + UNPLACED ;
END COMPONENTS
PINS 1 ;
- p1 + NET n1 + DIRECTION INPUT + USE SIGNAL + LAYER M1 ( -10 -10 ) ( 10 10 ) + PLACED ( 100 100 ) N ;
END PINS
BLOCKAGES 1 ;
- LAYER M1 RECT ( 100 100 ) ( 300 200 ) ;
END BLOCKAGES
SPECIALNETS 2 ;
- VDD ( * VDD ) + USE POWER
  + RECT M2 ( 0 0 ) ( 300 200 )
  + POLYGON M3 ( 0 0 ) ( 100 0 ) ( 100 100 ) ( 0 100 )
  + VIA via1 N ( 500 600 ) ( 700 800 )
  + ROUTED M4 100 + SHAPE RING ( 0 0 ) ( 1000 0 ) ( * * ) ;
- VSS ( * VSS ) + USE GROUND
  + ROUTED M1 10 ( 0 0 ) VIRTUAL ( 100 0 ) ( 100 100 )
  NEW M2 20 ( 200 200 ) RECT ( 10 20 30 40 ) ( 300 300 ) ;
END SPECIALNETS
NETS 3 ;
- n1 ( u1 A ) ( u2 Z ) + NONDEFAULTRULE RULE_A
  + ROUTED M1 ( 0 0 ) ( 100 0 ) ( 100 100 ) ;
- n2 ( u1 Z ) ( u2 A ) + USE CLOCK
  + ROUTED M2 ( -100 200 ) VIA1 N ( 300 200 ) ( * 400 )
  NEW M1 ( 300 400 ) VIRTUAL ( 400 400 ) ( * 500 ) ;
- n3 ( u2 Z ) + ROUTED M1 ( 0 0 ) ( 100 0 ) RECT ( 10 20 30 40 ) ( 200 0 ) ;
END NETS
END DESIGN
"""


def _quiet(fn, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*args, **kwargs)


def _state(p):
    return {
        "design": p.designName,
        "db": p.dbUnit(),
        "area": list(p.getDieArea()),
        "shape": list(p.shape()),
        "width": p.getWidth(),
        "height": p.getHeight(),
        "tracks": [(t.layer_name, t.direction, t.offset, t.step, t.mask, t.num_tracks)
                   for t in p.getTracks()],
        "ndrs": {k: (v.rule_name, v.hardspacing,
                     {ln: (l.width, l.spacing, l.diagwidth, l.wireext)
                      for ln, l in v.layers.items()},
                     list(v.unparsed))
                 for k, v in p.getNdrRules().items()},
        "components": [(c.comp_name, c.model_name, c.source, c.pstatus,
                        c.pos_x, c.pos_y, c.orient)
                       for c in p.getAllComponents()],
        "pins": [(x.pin_name, x.direction, x.layer, x.pstatus,
                  x.pos_x, x.pos_y, x.orient) for x in p.getAllPins()],
        "blockages": [(b.layer_name, b.shape_type, list(b.pts))
                      for b in p.getBlockages()],
        "nets": [(n.net_name, list(n.connect_pins), n.is_special, n.use,
                  n.via_points, dict(n.via_points_by_layer), n.virtual_points,
                  list(n.rects),
                  [(w.layer_name, w.rule, w.from_pt, w.to_pt, w.via, w.via_orient)
                   for w in n.wiring],
                  [(s.layer_name, s.width, s.x0, s.y0, s.e0, s.x1, s.y1, s.e1,
                    s.via, s.via_orient, s.shape) for s in n.swiring],
                  [(q.layer_name, list(q.pts)) for q in n.polygons])
                 for n in p.getAllNets()],
        "stats": p.getStats(),
        "n_nets": p.n_nets,
        "n_special_nets": p.n_special_nets,
        "declared_nets": p.declared_nets,
        "declared_special_nets": p.declared_special_nets,
    }


def _params(cls):
    return [(name, p.default, p.kind) for name, p in
            inspect.signature(cls.__init__).parameters.items()]


def test_public_api_matches_pure_python_class():
    assert _params(cparser.CDefParser) == _params(DefParser)
    expected = {n for n in dir(DefParser)
                if not n.startswith("_") and callable(getattr(DefParser, n, None))}
    got = {n for n in dir(cparser.CDefParser)
           if not n.startswith("_") and callable(getattr(cparser.CDefParser, n, None))}
    assert got == expected
    assert cparser.parser_class("python") is DefParser
    assert cparser.parser_class("c") is cparser.CDefParser
    with pytest.raises(ValueError):
        cparser.parser_class("unknown")


@pytest.mark.parametrize("path, options", [
    ("sample_data/eda/core.def", {}),
    ("sample_data/metal/sub.def", ALL),
    ("sample_data/real/nangate45/gcd_nangate45.def", ALL),
])
def test_c_parser_matches_python_on_committed_samples(path, options):
    cparser.reset_stats()
    base = _quiet(DefParser, path, **options)
    got = _quiet(cparser.CDefParser, path, **options)
    assert got.backend_used == "c"
    assert cparser.get_stats()["fallbacks"] == 0
    assert _state(got) == _state(base)


def test_c_parser_matches_python_for_gz_lines_and_tiny_chunks(tmp_path, monkeypatch):
    text = EDGE
    path = tmp_path / "edge.def"
    path.write_text(text, encoding="utf-8")
    gz = tmp_path / "edge.def.gz"
    with gzip.open(gz, "wb") as fh:
        fh.write(text.encode("utf-8"))
    lines = text.splitlines(True)
    # Force every chunk boundary to split lines and statements.
    monkeypatch.setattr(cparser, "_CHUNK_CHARS", 11)
    monkeypatch.setattr(cparser, "_CHUNK_BYTES", 7)
    monkeypatch.setattr(cparser, "_LINES_CHUNK_LINES", 2)
    base_state = _state(_quiet(DefParser, str(path), **ALL))
    for target, kwargs in ((path, {}), (gz, {}), (path, {"lines": lines})):
        got = _quiet(cparser.CDefParser, str(target), **ALL, **kwargs)
        assert got.backend_used == "c"
        assert _state(got) == base_state


def test_c_parser_callbacks_filters_and_skip_components(tmp_path):
    path = tmp_path / "filters.def"
    path.write_text(EDGE, encoding="utf-8")

    def collect(backend):
        calls = []
        cls = DefParser if backend == "python" else cparser.CDefParser
        with contextlib.redirect_stdout(io.StringIO()):
            old_phy = cls.IGNORE_PHY
            old_fill = cls.IGNORE_FILLER
            cls.IGNORE_PHY = True
            cls.IGNORE_FILLER = True
            try:
                parser = cls(str(path), component_sink=lambda *a: calls.append(a))
            finally:
                cls.IGNORE_PHY = old_phy
                cls.IGNORE_FILLER = old_fill
        return calls, parser

    py_calls, _ = collect("python")
    c_calls, c_parser = collect("c")
    assert c_parser.backend_used == "c"
    assert c_calls == py_calls

    def net_calls(backend):
        seen = []
        cls = DefParser if backend == "python" else cparser.CDefParser
        with contextlib.redirect_stdout(io.StringIO()):
            cls(str(path), parse_net=True, parse_specialnet=True, parse_ndr=True,
                skip_comp=True, sink=lambda net, dbu, ndrs: seen.append(
                    (net.net_name, net.is_special, net.use, list(net.connect_pins),
                     len(net.wiring), len(net.swiring), len(net.polygons),
                     sorted(net.via_points_by_layer.items()))))
        return seen

    assert net_calls("c") == net_calls("python")


def test_convert_routing_and_metal_accept_def_parser(tmp_path):
    from vlsi_viewer.metal import SCOPE_ALL, build_metal
    from vlsi_viewer.parsers.convert import instance_info_from_def
    from vlsi_viewer.parsers.routing import TechRouting, parse_def

    for path in ("sample_data/eda/core.def", "sample_data/metal/sub.def"):
        assert (_quiet(instance_info_from_def, path, def_parser="c")
                == _quiet(instance_info_from_def, path, def_parser="python"))

    tech = _quiet(TechRouting.read, ["sample_data/metal/tech.lef"])
    class Sink:
        def __init__(self):
            self.rects = 0
            self.diagonals = 0
            self.polygons = 0
        def add_rects(self, *args):
            self.rects += len(args[-1])
        def add_diagonal(self, *args):
            self.diagonals += 1
        def add_polygon(self, *args):
            self.polygons += 1

    def routing_state(backend):
        sink = Sink()
        from vlsi_viewer.parsers.routing import ShapeStream
        stream = ShapeStream(tech, sink)
        with contextlib.redirect_stdout(io.StringIO()):
            r = parse_def("sample_data/real/nangate45/gcd_nangate45.def",
                          stream=stream, skip_components=True, def_parser=backend)
        stream.flush()
        return (r.design_name, r.db_unit, r.boundary, r.stats,
                sink.rects, sink.diagonals, sink.polygons)

    assert routing_state("c") == routing_state("python")

    def metal_state(backend):
        with contextlib.redirect_stdout(io.StringIO()):
            data = build_metal(
                ["sample_data/metal/top.def", "sample_data/metal/sub.def"],
                ["sample_data/metal/cells.lef"], ["sample_data/metal/tech.lef"],
                grid_size=10.0, def_parser=backend)
        data.set_scope(SCOPE_ALL)
        layers = [layer.name for layer in data.layers]
        return (data.totals, data.stats,
                np.asarray(data.heat(data.group_kind(layers)), dtype=np.float64))

    py_totals, py_stats, py_heat = metal_state("python")
    c_totals, c_stats, c_heat = metal_state("c")
    assert c_totals == py_totals
    assert c_stats == py_stats
    assert np.allclose(c_heat, py_heat, rtol=1e-6, atol=1e-6)


def test_c_parser_works_in_metal_jobs_workers(monkeypatch):
    from vlsi_viewer import parallel
    from vlsi_viewer.metal import SCOPE_ALL, build_metal

    monkeypatch.setattr(parallel, "BYTES_PER_WORKER", 0)
    monkeypatch.setattr(parallel, "DEFAULT_CHUNK_STATEMENTS", 250)

    def build(backend):
        with contextlib.redirect_stdout(io.StringIO()):
            data = build_metal(
                ["sample_data/metal/sub.def"], ["sample_data/metal/cells.lef"],
                ["sample_data/metal/tech.lef"], grid_size=10.0, jobs=2,
                def_parser=backend)
        data.set_scope(SCOPE_ALL)
        layers = [layer.name for layer in data.layers]
        return data.totals, data.stats, np.asarray(data.heat(data.group_kind(layers)),
                                                   dtype=np.float64)

    py_totals, py_stats, py_heat = build("python")
    c_totals, c_stats, c_heat = build("c")
    assert c_totals == py_totals
    assert c_stats == py_stats
    assert np.allclose(c_heat, py_heat, rtol=1e-6, atol=1e-6)


def test_c_parser_falls_back_safely_on_swapped_regex(tmp_path):
    path = tmp_path / "edge.def"
    path.write_text(EDGE, encoding="utf-8")
    previous = CompiledRe.re_wire_token
    swapped = re.compile("(?:" + previous.pattern + ")")
    try:
        CompiledRe.re_wire_token = swapped
        cparser.reset_stats()
        got = _quiet(cparser.CDefParser, str(path), **ALL)
        assert got.backend_used == "python_fallback"
        assert cparser.get_stats()["fallbacks"] == 1
        assert _state(got) == _state(_quiet(DefParser, str(path), **ALL))
    finally:
        CompiledRe.re_wire_token = previous


def test_fallback_after_component_callbacks_replays_without_duplicates(tmp_path, monkeypatch):
    path = tmp_path / "nonascii.def"
    path.write_text(
        "VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nCOMPONENTS 2 ;\n"
        "- u1 C1 + PLACED ( 0 0 ) N ;\n"
        "# padding " + "x" * 120 + "\n"
        "- u2 中 + PLACED ( 10 10 ) N ;\nEND COMPONENTS\nEND DESIGN\n", encoding="utf-8")
    monkeypatch.setattr(cparser, "_CHUNK_CHARS", 64)
    sink = []
    with contextlib.redirect_stdout(io.StringIO()):
        got = cparser.CDefParser(str(path), component_sink=lambda *a: sink.append(a))
    py_sink = []
    with contextlib.redirect_stdout(io.StringIO()):
        py = DefParser(str(path), component_sink=lambda *a: py_sink.append(a))
    assert got.backend_used == "python_fallback"
    assert got.fallback_reason == "non-ascii DEF"
    assert sink == py_sink
    assert [item[0] for item in sink] == ["u1", "u2"]   # each callback once, no duplicates
    assert _state(got) == _state(py)


def test_missing_extension_reports_build_hint(monkeypatch, tmp_path):
    monkeypatch.setattr(cparser, "_EXT", None)
    monkeypatch.setattr(cparser, "_EXT_ERROR", ImportError("simulated missing extension"))
    with pytest.raises(RuntimeError, match="deploy_def_c_ext.py"):
        cparser.parser_class("c")


@pytest.mark.parametrize("fake", [
    SimpleNamespace(protocol_version="1"),
    SimpleNamespace(),
])
def test_extension_protocol_mismatch_reports_rebuild_hint(monkeypatch, fake):
    monkeypatch.setattr(cparser, "_EXT", fake)
    monkeypatch.setattr(cparser, "_EXT_ERROR", None)
    assert not cparser.is_available()
    with pytest.raises(RuntimeError, match="deploy_def_c_ext.py"):
        cparser.parser_class("c")


MULTILINE_DIEAREA = """\
VERSION 5.8 ;
DESIGN multiline ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 1000 0 )
  ( 1000 400 ) ( 800 400 )
  ( 800 800 ) ( 200 800 )
  ( 200 400 ) ( 0 400 ) ;
COMPONENTS 1 ;
- u1 C1 + PLACED ( 0 0 ) N ;
END COMPONENTS
END DESIGN
"""


def test_multiline_diearea_parses_in_c_issue_14(tmp_path):
    path = tmp_path / "multiline.def"
    path.write_text(MULTILINE_DIEAREA, encoding="utf-8")
    py = _quiet(DefParser, str(path), **ALL)
    cparser.reset_stats()
    got = _quiet(cparser.CDefParser, str(path), **ALL)
    assert got.backend_used == "c"
    assert cparser.get_stats()["fallbacks"] == 0
    assert cparser.get_stats()["c_parses"] == 1
    assert got.getDieArea() == py.getDieArea()
    assert got.shape() == py.shape()
    assert got.getWidth() == py.getWidth() == 1000
    assert got.getHeight() == py.getHeight() == 800
    assert _state(got) == _state(py)


def test_fallback_prefix_mismatch_is_reported(tmp_path, monkeypatch):
    path = tmp_path / "nonascii.def"
    path.write_text(
        "VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nCOMPONENTS 2 ;\n"
        "- u1 C1 + PLACED ( 0 0 ) N ;\n"
        "# padding " + "x" * 120 + "\n"
        "- u2 中 + PLACED ( 10 10 ) N ;\nEND COMPONENTS\nEND DESIGN\n", encoding="utf-8")
    monkeypatch.setattr(cparser, "_CHUNK_CHARS", 64)

    class FakeParser:
        def __init__(self, *args, **kwargs):
            self.designName = "fake"

    monkeypatch.setattr(cparser, "BASE_DEF_PARSER", FakeParser)
    with pytest.raises(RuntimeError, match="did not reproduce that prefix"):
        with contextlib.redirect_stdout(io.StringIO()):
            cparser.CDefParser(str(path), component_sink=lambda *a: None)


NDR_EDGE = """\
VERSION 5.8 ;
DESIGN ndr ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 1000 1000 ) ;
NONDEFAULTRULES 2 ;
- RULE_EMPTY
  + VIA somevia
  ;
- RULE_LAYER
  + LAYER M1 WIDTH 100 SPACING 20
  ;
END NONDEFAULTRULES
COMPONENTS 1 ;
- u1 C1 + PLACED ( 0 0 ) N ;
END COMPONENTS
END DESIGN
"""


def _capture(cls, *args, **kwargs):
    msgs = []

    def puts(msg, *a, **k):
        msgs.append(msg if not a else msg.format(*a))

    with contextlib.redirect_stdout(io.StringIO()):
        parser = cls(*args, puts=puts, **kwargs)
    return parser, msgs


def test_ndr_without_layer_matches_python_warning_and_state(tmp_path):
    path = tmp_path / "ndr.def"
    path.write_text(NDR_EDGE, encoding="utf-8")
    py, py_msgs = _capture(DefParser, str(path), **ALL)
    got, c_msgs = _capture(cparser.CDefParser, str(path), **ALL)
    assert got.backend_used == "c"
    expected = ("WARNING: non-default rule 'RULE_EMPTY' names no readable layer; "
                "nets using it fall back to the layer defaults")
    assert py_msgs == c_msgs
    assert expected in c_msgs
    assert _state(got) == _state(py)


@pytest.mark.parametrize("bad_clause", [
    "+ LAYER ;",
    "+ LAYER M1 WIDTH " + "9" * 80,
])
def test_malformed_ndr_falls_back_safely(tmp_path, caplog, bad_clause):
    path = tmp_path / "bad_ndr.def"
    path.write_text(NDR_EDGE.replace("+ LAYER M1 WIDTH 100 SPACING 20", bad_clause), encoding="utf-8")
    cparser.reset_stats()
    with caplog.at_level(logging.WARNING, logger="vlsi_viewer.parsers.DEF.cparser"):
        got, c_msgs = _capture(cparser.CDefParser, str(path), **ALL)
    py, _ = _capture(DefParser, str(path), **ALL)
    assert got.backend_used == "python_fallback"
    assert cparser.get_stats()["fallbacks"] == 1
    assert "NDR" in cparser.get_stats()["last_reason"]
    assert any("fell back to pure Python" in rec.getMessage() for rec in caplog.records)
    assert _state(got) == _state(py)
    assert any("RULE_EMPTY" in msg for msg in c_msgs)


def test_repeated_ndr_parses_do_not_leak_or_crash(tmp_path):
    good = tmp_path / "ndr_good.def"
    good.write_text(NDR_EDGE, encoding="utf-8")
    bad = tmp_path / "ndr_bad.def"
    bad.write_text(NDR_EDGE.replace(
        "+ LAYER M1 WIDTH 100 SPACING 20", "+ LAYER M1 WIDTH " + "9" * 80), encoding="utf-8")
    expected = _state(_capture(DefParser, str(good), **ALL)[0])
    # Warm up both success and fallback paths so module-level class caches exist
    # before measuring refcounts.
    p, _ = _capture(cparser.CDefParser, str(good), **ALL)
    del p
    p, _ = _capture(cparser.CDefParser, str(bad), **ALL)
    del p
    gc.collect()
    before = (sum(isinstance(o, dp.DefNdrRule) for o in gc.get_objects()),
              sum(isinstance(o, dp.DefNdrLayer) for o in gc.get_objects()))
    rule_ref = sys.getrefcount(dp.DefNdrRule)
    layer_ref = sys.getrefcount(dp.DefNdrLayer)

    for _ in range(20):
        p, _ = _capture(cparser.CDefParser, str(good), **ALL)
        assert p.backend_used == "c"
        assert _state(p) == expected
        del p
    for _ in range(10):
        p, _ = _capture(cparser.CDefParser, str(bad), **ALL)
        assert p.backend_used == "python_fallback"
        del p
    gc.collect()
    after = (sum(isinstance(o, dp.DefNdrRule) for o in gc.get_objects()),
             sum(isinstance(o, dp.DefNdrLayer) for o in gc.get_objects()))
    after_rule_ref = sys.getrefcount(dp.DefNdrRule)
    after_layer_ref = sys.getrefcount(dp.DefNdrLayer)
    assert after == before
    assert after_rule_ref == rule_ref
    assert after_layer_ref == layer_ref


def test_heartbeat_or_warning_does_not_block_fallback(tmp_path, monkeypatch):
    path = tmp_path / "late_unsupported.def"
    path.write_text(
        NDR_EDGE.replace(
            "- u1 C1 + PLACED ( 0 0 ) N ;\n",
            "- u1 C1 + PLACED ( 0 0 ) N ;\n- u2 中 + PLACED ( 10 10 ) N ;\n")
        .replace("COMPONENTS 1 ;", "COMPONENTS 2 ;"), encoding="utf-8")
    lines = path.read_text(encoding="utf-8").splitlines(True)
    py, _ = _capture(DefParser, str(path), **ALL)

    # Warning-only (no heartbeat): C emits the NDR warning, then falls back.
    got, msgs = _capture(cparser.CDefParser, str(path), lines=lines, **ALL)
    assert got.backend_used == "python_fallback"
    assert got._log_side_effects
    assert sum(msg.startswith("Load DEF file ") for msg in msgs) == 1
    assert any("RULE_EMPTY" in msg for msg in msgs)
    assert _state(got) == _state(py)

    # Heartbeat fired before the late unsupported line: still falls back safely.
    beats = []
    orig = cparser.CDefParser._heartbeat

    def beat(self, *args):
        beats.append(args)
        return orig(self, *args)

    monkeypatch.setattr(cparser.CDefParser, "HEARTBEAT_SECONDS", 0.0)
    monkeypatch.setattr(cparser.CDefParser, "_heartbeat", beat)
    cparser.reset_stats()
    got, msgs = _capture(cparser.CDefParser, str(path), lines=lines, **ALL)
    assert beats
    assert got.backend_used == "python_fallback"
    assert cparser.get_stats()["fallbacks"] == 1
    assert [c.comp_name for c in got.getAllComponents()] == ["u1", "u2"]
    assert _state(got) == _state(py)
    assert sum(msg.startswith("Load DEF file ") for msg in msgs) == 1
    assert any(msg.startswith("Read DEF ") for msg in msgs)


def test_heartbeat_and_net_sink_fallback_replays_without_duplicates(tmp_path, monkeypatch):
    path = tmp_path / "sink_late_unsupported.def"
    path.write_text(
        "VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nNETS 3 ;\n"
        "- n1 ( u1 A ) + ROUTED M1 ( 0 0 ) ( 100 0 ) ;\n"
        "- n2 ( u1 Z ) + ROUTED M1 ( 0 0 ) ( 100 0 ) ;\n"
        "- n3 中 ( u2 A ) + ROUTED M1 ( 0 0 ) ( 100 0 ) ;\n"
        "END NETS\nEND DESIGN\n", encoding="utf-8")
    monkeypatch.setattr(cparser.CDefParser, "HEARTBEAT_SECONDS", 0.0)
    lines = path.read_text(encoding="utf-8").splitlines(True)
    seen = []
    with contextlib.redirect_stdout(io.StringIO()):
        got = cparser.CDefParser(str(path), lines=lines, parse_net=True,
                                 sink=lambda net, *a: seen.append(net.net_name))
    py_seen = []
    with contextlib.redirect_stdout(io.StringIO()):
        py = DefParser(str(path), lines=lines, parse_net=True,
                       sink=lambda net, *a: py_seen.append(net.net_name))
    assert got.backend_used == "python_fallback"
    assert seen == py_seen == ["n1", "n2", "n3"]
    assert _state(got) == _state(py)

    # A late unsupported line after a component sink callback also replays the remainder.
    comp_path = tmp_path / "comp_late_unsupported.def"
    comp_path.write_text(
        "VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nCOMPONENTS 2 ;\n"
        "- u1 C1 + PLACED ( 0 0 ) N ;\n"
        "- u2 中 + PLACED ( 10 10 ) N ;\nEND COMPONENTS\nEND DESIGN\n", encoding="utf-8")
    lines = comp_path.read_text(encoding="utf-8").splitlines(True)
    seen_comp = []
    with contextlib.redirect_stdout(io.StringIO()):
        got = cparser.CDefParser(str(comp_path), lines=lines,
                                 component_sink=lambda *a: seen_comp.append(a))
    py_comp = []
    with contextlib.redirect_stdout(io.StringIO()):
        py = DefParser(str(comp_path), lines=lines,
                       component_sink=lambda *a: py_comp.append(a))
    assert got.backend_used == "python_fallback"
    assert seen_comp == py_comp
    assert [item[0] for item in seen_comp] == ["u1", "u2"]
    assert _state(got) == _state(py)


def test_malformed_component_after_callback_matches_python_exception(tmp_path):
    path = tmp_path / "bad_comp.def"
    path.write_text(
        "VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nCOMPONENTS 2 ;\n"
        "- u1 C1 + PLACED ( 0 0 ) N ;\n"
        "- u2 C2 + PLACED ;\nEND COMPONENTS\nEND DESIGN\n", encoding="utf-8")
    outcomes = []
    for cls in (DefParser, cparser.CDefParser):
        calls = []
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                cls(str(path), lines=path.read_text(encoding="utf-8").splitlines(True),
                    component_sink=lambda *a: calls.append(a))
            except Exception as exc:  # noqa: BLE001 - compare failure policy
                outcomes.append((type(exc), str(exc), [c[0] for c in calls]))
    assert outcomes[0] == outcomes[1]
    assert outcomes[1][2] == ["u1"]
