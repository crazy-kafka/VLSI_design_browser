"""Differential hardening tests for the opt-in C DEF parser (beta).

Every case compares the C backend against the pure-Python baseline for the same
logical input, covering chunk/line boundaries, warnings/puts, callbacks, gzip,
EOF/malformed inputs, cancellation and fallback paths.
"""
import contextlib
import gzip
import io
import logging
import random

import pytest

from vlsi_viewer.parsers.DEF import cparser
from vlsi_viewer.parsers.DEF.defParser import DefParser
from vlsi_viewer.parsers._util import Cancelled

pytestmark = pytest.mark.skipif(
    not cparser.is_available(),
    reason="C DEF parser extension is not built; run python deploy_def_c_ext.py")

ALL = dict(parse_net=True, parse_specialnet=True, parse_ndr=True,
           parse_pin=True, parse_blockage=True)

PARITY_DEF = """\
VERSION 5.8 ;
# leading comment
DESIGN parity ;
UNITS DISTANCE MICRONS 2000 ;
PROPERTYDEFINITIONS
  COMPONENTPROPERTY foo STRING "bar" ;
END PROPERTYDEFINITIONS
DIEAREA ( 0 0 ) ( 100 100 ) ( 200 100 ) ( 200 200 ) ( 0 200 ) ;
TRACKS Y 10 DO 5 STEP 20 LAYER M1 ;
TRACKS X 0 DO 4 STEP 25 MASK 3 LAYER M2;
TRACKS BAD STUFF ;
NONDEFAULTRULES 2 ;
- RULE_1
  + HARDSPACING
  + LAYER M1 WIDTH 10 SPACING 20 DIAGWIDTH 5 WIREEXT 2.5
  + LAYER M2 WIDTH 20
  + VIARULE V1
  + MINCUTS 2
  + PROPERTY x y
  ;
- RULE_2
  + LAYER M3 WIDTH 30.5
  ;
END NONDEFAULTRULES
COMPONENTS 3 ;
# component comment
- u1 CELL1 + SOURCE NETLIST + PLACED ( -10 20 ) E ;
- u2 CELL2 + FIXED ( 30 40 ) S ;
- u3 CELL3 + UNPLACED ;
END COMPONENTS
PINS 3 ;
- p1 + NET n1 + DIRECTION OUTPUT + USE SIGNAL + LAYER M1 ( -5 -5 ) ( 5 5 ) + PLACED ( 10 10 ) W ;
- p2 + NET n2 + DIRECTION INOUT + USE CLOCK + LAYER M2 ( 0 0 ) ( 4 4 ) + FIXED ( 20 20 ) N ;
- p3 + DIRECTION INPUT + USE ANALOG + PLACED ( 30 30 ) S ;
END PINS
BLOCKAGES 2 ;
- LAYER M1 POLYGON ( 0 0 ) ( 10 0 ) ( 10 10 ) ( 0 10 ) ;
- LAYER M2 RECT ( 5 5 ) ( 15 15 ) ;
END BLOCKAGES
SPECIALNETS 2 ;
- VDD ( * VDD ) + USE POWER
  + FIXED M1 100 + SHAPE STRIPE ( 0 0 ) ( 100 0 )
  + COVER M2 50 ( 0 0 ) ( * 50 )
  + SHIELD M3 20 + SHAPE RING ( 0 0 ) ( 50 50 )
  + ROUTED M4 100 TAPER ( 0 0 ) ( 10 10 ) VIA1 ( 20 20 ) ( * 30 )
  + VIA via2 E ( 70 70 )
  + RECT M5 ( 1 2 ) ( 3 4 ) ;
- VSS ( * VSS ) + USE GROUND
  + ROUTED M1 10
      ( 0 0 )
      VIRTUAL
      ( 100 0 )
      ( 100 100 )
    NEW M2 20 ( 200 200 ) ( * * )
    NEW M3 30 ( 300 300 ) VIRTUAL ( 400 400 ) RECT ( 1 1 2 2 ) ;
END SPECIALNETS
NETS 3 ;
- n1 ( u1 A ) ( u2 B ) + NONDEFAULTRULE RULE_1
  + ROUTED M1 TAPERRULE RULE_2 ( 0 0 ) ( 10 0 ) ( 10 10 ) ;
- n2 ( u1 Y ) + USE CLOCK
  + ROUTED M2 ( 0 0 ) VIA1 N ( 10 0 ) ( * 20 )
  NEW M1 ( 0 0 ) ( 10 10 ) ( 20 20 ) ;
- n3 ( PIN p1 ) + ROUTED M1 ( 0 0 ) VIRTUAL ( 5 5 ) ( * 6 ) ;
END NETS
END DESIGN
"""


def _capture(cls, *args, **kwargs):
    msgs = []
    out = io.StringIO()

    def puts(msg, *a, **k):
        msgs.append(msg if not a else msg.format(*a))

    with contextlib.redirect_stdout(out):
        parser = cls(*args, puts=puts, **kwargs)
    return parser, msgs


def _net_record(n):
    return (n.net_name, tuple(n.connect_pins), n.is_special, n.use,
            n.via_points, dict(n.via_points_by_layer), n.virtual_points,
            list(n.rects),
            [(w.layer_name, w.rule, w.from_pt, w.to_pt, w.via, w.via_orient)
             for w in n.wiring],
            [(s.layer_name, s.width, s.x0, s.y0, s.e0, s.x1, s.y1, s.e1,
              s.via, s.via_orient, s.shape) for s in n.swiring],
            [(q.layer_name, list(q.pts)) for q in n.polygons])


def _state(p):
    return {
        "design": p.designName,
        "db": p.dbUnit(),
        "area": list(p.getDieArea()),
        "shape": list(p.shape()),
        "width": p.getWidth(),
        "height": p.getHeight(),
        "tracks": [(t.layer_name, t.direction, t.offset, t.step, t.mask,
                    t.num_tracks) for t in p.getTracks()],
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
        "nets": [_net_record(n) for n in p.getAllNets()],
        "stats": p.getStats(),
        "n_nets": p.n_nets,
        "n_special_nets": p.n_special_nets,
        "declared_nets": p.declared_nets,
        "declared_special_nets": p.declared_special_nets,
    }


def _run_compare(tmp_path, text, options=None, mode="file"):
    path = tmp_path / "parity.def"
    path.write_text(text)
    opts = dict(ALL if options is None else options)

    def make_kwargs():
        if mode == "file":
            return dict(def_file=str(path), **opts)
        if mode == "lines":
            return dict(def_file=str(path), lines=text.splitlines(True), **opts)
        if mode == "nonl":
            return dict(def_file=str(path), lines=text.splitlines(), **opts)
        if mode == "tuple":
            return dict(def_file=str(path), lines=tuple(text.splitlines(True)), **opts)
        if mode == "gen":
            return dict(def_file=str(path),
                        lines=(line for line in text.splitlines(True)), **opts)
        raise AssertionError(mode)

    py, py_msgs = _capture(DefParser, **make_kwargs())
    got, c_msgs = _capture(cparser.CDefParser, **make_kwargs())
    return py, got, py_msgs, c_msgs


def test_tiny_file_chunks_and_random_chunk_splits_match_python(tmp_path, monkeypatch):
    path = tmp_path / "parity.def"
    path.write_text(PARITY_DEF)
    base = _capture(DefParser, str(path), **ALL)[0]
    expected = _state(base)

    for size in (1, 2, 3, 5, 7, 11, 13, 17, 31, 64):
        monkeypatch.setattr(cparser, "_CHUNK_CHARS", size)
        monkeypatch.setattr(cparser, "_CHUNK_BYTES", size)
        got = _capture(cparser.CDefParser, str(path), **ALL)[0]
        assert got.backend_used == "c"
        assert _state(got) == expected

    monkeypatch.setattr(cparser, "_CHUNK_CHARS", 1 << 20)
    monkeypatch.setattr(cparser, "_CHUNK_BYTES", 1 << 20)
    real_chunks_for = cparser._chunks_for
    for seed in range(12):
        def fake_chunks(def_file, lines, _seed=seed):
            rng = random.Random(_seed)
            pos = 0
            while pos < len(PARITY_DEF):
                step = rng.randint(1, 17)
                if rng.random() < 0.1:
                    yield ""
                yield PARITY_DEF[pos:pos + step]
                pos += step
        monkeypatch.setattr(cparser, "_chunks_for", fake_chunks)
        got = _capture(cparser.CDefParser, str(path), **ALL)[0]
        assert got.backend_used == "c"
        assert _state(got) == expected
    monkeypatch.setattr(cparser, "_chunks_for", real_chunks_for)


def test_lines_forms_and_no_newline_lists_match_python(tmp_path):
    for mode in ("lines", "nonl", "tuple", "gen"):
        py, got, _, _ = _run_compare(tmp_path, PARITY_DEF, mode=mode)
        assert got.backend_used == "c"
        assert _state(got) == _state(py)
    # A generator is snapshotted for a safe fallback when a late non-ASCII line arrives.
    text = PARITY_DEF.replace("DESIGN parity", "DESIGN parité")
    path = tmp_path / "nonascii.def"
    path.write_text(text)
    expected = _state(_capture(DefParser, str(path), lines=text.splitlines(True), **ALL)[0])
    got = _capture(cparser.CDefParser, str(path),
                   lines=(line for line in text.splitlines(True)), **ALL)[0]
    assert got.backend_used == "python_fallback"
    assert _state(got) == expected


def test_gz_tiny_byte_chunks_and_non_ascii_fallback(tmp_path, monkeypatch):
    path = tmp_path / "parity.def.gz"
    with gzip.open(path, "wb") as fh:
        fh.write(PARITY_DEF.encode("utf-8"))
    py = _capture(DefParser, str(path), **ALL)[0]
    expected = _state(py)
    for size in (1, 2, 3, 5, 7, 11, 13):
        monkeypatch.setattr(cparser, "_CHUNK_BYTES", size)
        got = _capture(cparser.CDefParser, str(path), **ALL)[0]
        assert got.backend_used == "c"
        assert _state(got) == expected

    text = PARITY_DEF.replace("DESIGN parity", "DESIGN parité")
    gz2 = tmp_path / "nonascii.def.gz"
    with gzip.open(gz2, "wb") as fh:
        fh.write(text.encode("utf-8"))
    monkeypatch.setattr(cparser, "_CHUNK_BYTES", 3)
    expected2 = _state(_capture(DefParser, str(gz2), **ALL)[0])
    got2 = _capture(cparser.CDefParser, str(gz2), **ALL)[0]
    assert got2.backend_used == "python_fallback"
    assert _state(got2) == expected2


def test_warnings_and_puts_match_python(tmp_path):
    path = tmp_path / "parity.def"
    path.write_text(PARITY_DEF)
    py, py_msgs = _capture(DefParser, str(path), **ALL)
    got, c_msgs = _capture(cparser.CDefParser, str(path), **ALL)
    assert got.backend_used == "c"
    assert _state(got) == _state(py)

    def stable(msgs):
        return [m for m in msgs if not m.startswith("End DEF parsing in ")]

    assert stable(py_msgs) == stable(c_msgs)
    assert any("unrecognised TRACKS clause" in m for m in c_msgs)
    assert any("non-orthogonal segment" in m for m in c_msgs)


def test_component_and_net_sink_callbacks_match_python(tmp_path):
    path = tmp_path / "parity.def"
    path.write_text(PARITY_DEF)

    def collect(cls):
        comps = []
        nets = []

        def net_sink(net, dbu, ndrs):
            nets.append((_net_record(net), dbu,
                         tuple(sorted((k, v.rule_name) for k, v in ndrs.items()))))

        with contextlib.redirect_stdout(io.StringIO()):
            cls(str(path), component_sink=lambda *a: comps.append(a),
                sink=net_sink, **ALL)
        return comps, nets

    assert collect(cparser.CDefParser) == collect(DefParser)


@pytest.mark.parametrize("name, text", [
    ("eof_no_semicolon",
     "VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
     "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nNETS 1 ;\n"
     "- n1 ( u1 A ) + ROUTED M1 ( 0 0 ) ( 100 0 ) ( 100 100 )"),
    ("eof_with_newline",
     "VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
     "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nNETS 1 ;\n"
     "- n1 ( u1 A ) + ROUTED M1 ( 0 0 ) ( 100 0 )\n"),
    ("semi_on_own_line",
     "VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
     "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nNETS 1 ;\n"
     "- n1 ( u1 A ) + ROUTED M1 ( 0 0 ) ( 100 0 )\n;\nEND NETS\n"),
    ("multi_line_tokens",
     "VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
     "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nNETS 1 ;\n"
     "- n1 ( u1 A )\n + ROUTED\n M1\n ( 0 0 )\n VIRTUAL\n"
     " ( 100 0 )\n RECT\n ( 1 2 3 4 )\n ( 200 0 )\n;\nEND NETS\n"),
])
@pytest.mark.parametrize("mode", ["file", "lines", "nonl"])
def test_eof_and_multiline_statement_parity(tmp_path, name, text, mode):
    py, got, _, _ = _run_compare(tmp_path, text, mode=mode)
    assert got.backend_used == "c"
    assert _state(got) == _state(py)


@pytest.mark.parametrize("text, options", [
    ("VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS abc ;\n", {}),
    ("VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
     "DIEAREA ( 0 0 ) ;\n", {}),
    ("VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
     "DIEAREA ( 0 0 ) ( 100 100 ) ;\nCOMPONENTS 1 ;\n"
     "- u1 C + PLACED ;\nEND COMPONENTS\n", {}),
    ("VERSION 5.8 ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
     "DIEAREA ( 0 0 ) ( 100 100 ) ;\nNONDEFAULTRULES 1 ;\n"
     "- BAD\n  + LAYER ;\nEND NONDEFAULTRULES\n", {"parse_ndr": True}),
])
@pytest.mark.parametrize("mode", ["file", "lines"])
def test_malformed_input_exception_parity(tmp_path, text, options, mode):
    path = tmp_path / "bad.def"
    path.write_text(text)

    def outcome(cls):
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                cls(str(path), lines=(text.splitlines(True) if mode == "lines" else None),
                    **options)
            except Exception as exc:  # noqa: BLE001 - comparing parser failure policy
                return type(exc), str(exc)
        return "ok"

    # Compare only that both backends fail identically; the C path may safely fall back.
    assert outcome(cparser.CDefParser) == outcome(DefParser)


def test_cancel_and_heartbeat_parity(tmp_path, monkeypatch):
    path = tmp_path / "parity.def"
    path.write_text(PARITY_DEF)
    monkeypatch.setattr(DefParser, "HEARTBEAT_SECONDS", 0.0)
    monkeypatch.setattr(cparser.CDefParser, "HEARTBEAT_SECONDS", 0.0)
    results = []
    for cls in (DefParser, cparser.CDefParser):
        calls = []

        def cancel():
            calls.append(1)
            return len(calls) >= 5

        msgs = []
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                cls(str(path), cancel=cancel,
                    puts=lambda msg, *a, **k: msgs.append(msg), **ALL)
            except Exception as exc:  # noqa: BLE001 - compare cancellation behavior
                results.append((type(exc), str(exc), any(
                    m.startswith("Read DEF ") for m in msgs)))
            else:
                results.append(("no exception", len(msgs)))
    assert results[0][0] is Cancelled
    assert results[1][0] is Cancelled
    assert results[0][1] == results[1][1]
    assert results[0][2] and results[1][2]

    # Heartbeats alone (no cancel) leave parsing results unchanged.
    expected = _state(_capture(DefParser, str(path), **ALL)[0])
    for backend in (DefParser, cparser.CDefParser):
        with contextlib.redirect_stdout(io.StringIO()):
            p = backend(str(path), puts=lambda *a, **k: None, **ALL)
        assert _state(p) == expected


def test_fallback_after_log_only_keeps_state_and_logs_reason(tmp_path, caplog):
    path = tmp_path / "nonascii.def"
    path.write_text(PARITY_DEF.replace("DESIGN parity", "DESIGN parité"))
    cparser.reset_stats()
    with caplog.at_level(logging.WARNING, logger="vlsi_viewer.parsers.DEF.cparser"):
        got = _capture(cparser.CDefParser, str(path), **ALL)[0]
    py = _capture(DefParser, str(path), **ALL)[0]
    assert got.backend_used == "python_fallback"
    assert cparser.get_stats()["fallbacks"] == 1
    assert _state(got) == _state(py)
    assert any("fell back to pure Python" in rec.getMessage()
               for rec in caplog.records)
