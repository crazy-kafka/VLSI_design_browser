"""Shared parser-type logging utility and integration checks."""
import contextlib
import io
import logging

import pytest

from vlsi_viewer.parsers import parser_log
from vlsi_viewer.parsers.DEF import cparser


def test_describe_parser_and_tag_variants():
    assert parser_log.describe_parser("python") == (
        "selected=python (pure Python default), effective=python")
    c_text = parser_log.describe_parser("c", protocol="2")
    assert "selected=c (beta CPython extension, protocol 2)" in c_text
    assert "effective=c" in c_text
    fb = parser_log.describe_parser("c", effective="python_fallback",
                                    reason="multiline DIEAREA", protocol="2")
    assert "effective=python_fallback (multiline DIEAREA)" in fb
    assert parser_log.parser_tag("python") == "python"
    assert parser_log.parser_tag("c") == "c"
    assert parser_log.parser_tag("c", effective="python_fallback",
                                 reason="non-ascii DEF") == "python_fallback(non-ascii DEF)"


def test_log_parser_info_summary_and_outcome(caplog):
    logger = logging.getLogger("vlsi_viewer.test_parser_log")
    with caplog.at_level(logging.INFO, logger=logger.name):
        parser_log.log_parser_info(logger, "metal", "c", protocol="2")
        parser_log.log_fallback_summary(
            logger, "metal", {"fallbacks": 2,
                              "reasons": {"multiline DIEAREA": 1, "non-ascii DEF": 1}})
        parser_log.log_parser_outcome(
            logger, "worker", "c",
            {"c_parses": 3, "fallbacks": 1, "reasons": {"multiline DIEAREA": 1}},
            protocol="2")
        parser_log.log_parser_outcome(logger, "def", "python")
    text = caplog.text
    assert "metal: DEF parser: selected=c (beta CPython extension, protocol 2), effective=c" in text
    assert "fallback summary: 2 fallback(s)" in text
    assert "multiline DIEAREA=1" in text and "non-ascii DEF=1" in text
    assert "worker: DEF parser outcome:" in text
    assert "effective=python_fallback (multiline DIEAREA)" in text
    assert "c_parses=3, fallbacks=1" in text
    assert "def: DEF parser outcome: selected=python (pure Python default), effective=python" in text


def test_convert_and_parse_def_log_parser_type(caplog):
    from vlsi_viewer.parsers.convert import instance_info_from_def
    from vlsi_viewer.parsers.routing import TechRouting, parse_def

    with caplog.at_level(logging.INFO, logger="vlsi_viewer.parsers.convert"):
        with contextlib.redirect_stdout(io.StringIO()):
            instance_info_from_def("sample_data/eda/core.def")
    assert "[parser=python]" in caplog.text

    with contextlib.redirect_stdout(io.StringIO()):
        tech = TechRouting.read(["sample_data/metal/tech.lef"])
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="vlsi_viewer.parsers.routing"):
        with contextlib.redirect_stdout(io.StringIO()):
            routing = parse_def("sample_data/metal/sub.def", def_parser="python")
    assert routing.parser_backend == "python"
    assert "parse_def: DEF parser" in caplog.text
    assert "selected=python (pure Python default), effective=python" in caplog.text


def test_build_metal_logs_parser_type_for_default_python(caplog):
    from vlsi_viewer.metal import build_metal

    with caplog.at_level(logging.INFO, logger="vlsi_viewer.metal"):
        with contextlib.redirect_stdout(io.StringIO()):
            build_metal(["sample_data/metal/sub.def"],
                        ["sample_data/metal/cells.lef"],
                        ["sample_data/metal/tech.lef"], grid_size=10.0)
    text = caplog.text
    assert "metal: DEF parser: selected=python (pure Python default), effective=python" in text
    assert "metal: DEF parser outcome: selected=python (pure Python default), effective=python" in text


def test_worker_formatter_carries_parser_fields():
    from vlsi_viewer.parallel import _worker_formatter

    record = logging.LogRecord(
        "vlsi_viewer.parallel", logging.INFO, __file__, 1,
        "parallel worker: DEF parser: %s",
        (parser_log.describe_parser("c", effective="c", protocol="2"),), None)
    formatted = _worker_formatter(3).format(record)
    assert formatted.startswith(
        "[w3] INFO vlsi_viewer.parallel: parallel worker: DEF parser: selected=c "
        "(beta CPython extension, protocol 2), effective=c")


@pytest.mark.skipif(not cparser.is_available(), reason="C DEF parser extension not built")
def test_convert_c_and_fallback_logs_effective_parser(tmp_path, caplog):
    from vlsi_viewer.parsers.convert import instance_info_from_def

    with caplog.at_level(logging.INFO, logger="vlsi_viewer.parsers.convert"):
        with contextlib.redirect_stdout(io.StringIO()):
            instance_info_from_def("sample_data/eda/core.def", def_parser="c")
    assert "[parser=c]" in caplog.text

    caplog.clear()
    path = tmp_path / "nonascii.def"
    path.write_text(
        "VERSION 5.8 ;\nDESIGN parité ;\nUNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 1000 1000 ) ;\nCOMPONENTS 1 ;\n"
        "- u1 C1 + PLACED ( 0 0 ) N ;\nEND COMPONENTS\nEND DESIGN\n", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="vlsi_viewer.parsers.convert"):
        with contextlib.redirect_stdout(io.StringIO()):
            instance_info_from_def(str(path), def_parser="c")
    assert "[parser=python_fallback(non-ascii DEF)]" in caplog.text


@pytest.mark.skipif(not cparser.is_available(), reason="C DEF parser extension not built")
def test_build_metal_logs_c_parser_selection_and_outcome(caplog):
    from vlsi_viewer.metal import build_metal

    with caplog.at_level(logging.INFO, logger="vlsi_viewer.metal"):
        with contextlib.redirect_stdout(io.StringIO()):
            build_metal(["sample_data/metal/sub.def"],
                        ["sample_data/metal/cells.lef"],
                        ["sample_data/metal/tech.lef"], grid_size=10.0,
                        def_parser="c")
    text = caplog.text
    assert "metal: DEF parser: selected=c (beta CPython extension, protocol 2), effective=c" in text
    assert "metal: DEF parser outcome:" in text
    assert "effective=c" in text and "c_parses=" in text


def test_parser_stats_delta_is_per_task_not_cumulative():
    before = {"c_parses": 2, "fallbacks": 1, "last_reason": "old",
              "reasons": {"old": 1}}
    after = {"c_parses": 5, "fallbacks": 2, "last_reason": "new",
             "reasons": {"old": 1, "new": 1}}
    delta = parser_log.parser_stats_delta(before, after)
    assert delta == {"c_parses": 3, "fallbacks": 1, "last_reason": "new",
                     "reasons": {"new": 1}}
