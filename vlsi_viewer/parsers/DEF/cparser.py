"""Opt-in CPython C-extension DEF parser (beta).

The pure-Python :class:`~vlsi_viewer.parsers.DEF.defParser.DefParser` remains the default.
Selecting ``def_parser="c"`` anywhere in the public entry points routes through
:class:`CDefParser`, which streams bounded input chunks into the compiled parser and presents
the same public API as the Python class.  The extension is built on demand by
``deploy_def_c_ext.py``.
"""
from __future__ import annotations

import logging
import threading
import time

from . import defParser as dp
from .. import parser_log
from .._util import Cancelled, Print

BASE_DEF_PARSER = dp.DefParser
_ORIG_SPECIAL_FORM = dp.CompiledRe.re_special_wiring_form
_ORIG_REGULAR_FORM = dp.CompiledRe.re_regular_wiring_form
_ORIG_WIRE_TOKEN = dp.CompiledRe.re_wire_token
_PATTERNS = ("re_special_wiring_form", "re_regular_wiring_form", "re_wire_token")
_CHUNK_CHARS = 1 << 20
_CHUNK_BYTES = 1 << 20
_LINES_CHUNK_LINES = 4096
_PROTOCOL_VERSION = "2"

logger = logging.getLogger(__name__)

STATS = {"c_parses": 0, "fallbacks": 0, "last_reason": None, "reasons": {}}
_STATS_LOCK = threading.Lock()
_EXT = None
_EXT_ERROR = None
_BUILD_HINT = (
    "The C DEF parser extension is not built. Build it in this environment with:\n"
    "    python deploy_def_c_ext.py\n"
    "(requires Python headers and a C compiler; see README.md / PARSERS.md)"
)


def _check_protocol(ext):
    version = getattr(ext, "protocol_version", None)
    if version == _PROTOCOL_VERSION:
        return
    raise RuntimeError(
        "The C DEF parser extension is outdated or incompatible with this source tree "
        f"(found protocol {version!r}, need {_PROTOCOL_VERSION!r}). Rebuild it in this "
        "environment with:\n    python deploy_def_c_ext.py\n"
        "(requires Python headers and a C compiler; see README.md / PARSERS.md)")


def _extension():
    global _EXT, _EXT_ERROR
    if _EXT is not None:
        _check_protocol(_EXT)
        return _EXT
    if _EXT_ERROR is not None:
        if isinstance(_EXT_ERROR, RuntimeError):
            raise RuntimeError(str(_EXT_ERROR)) from _EXT_ERROR
        raise RuntimeError(_BUILD_HINT) from _EXT_ERROR
    try:
        from . import _def_parser_c as ext
    except Exception as exc:  # ImportError or a broken binary for this ABI
        _EXT_ERROR = exc
        raise RuntimeError(_BUILD_HINT) from exc
    try:
        _check_protocol(ext)
    except RuntimeError as exc:
        _EXT_ERROR = exc
        raise
    _EXT = ext
    return ext


def is_available():
    try:
        _extension()
        return True
    except RuntimeError:
        return False


def validate_def_parser(def_parser):
    if def_parser not in ("python", "c"):
        raise ValueError(
            f"def_parser must be 'python' or 'c', got {def_parser!r}")
    return def_parser


def parser_class(def_parser="python"):
    """Return the parser class selected by ``def_parser``; validates/checks availability."""
    validate_def_parser(def_parser)
    if def_parser == "python":
        return dp.DefParser
    _extension()
    return CDefParser


def _chunks_for(def_file, lines):
    if lines is not None:
        batch = []
        size = 0
        for line in lines:
            batch.append(line)
            size += len(line)
            if size >= _CHUNK_CHARS or len(batch) >= _LINES_CHUNK_LINES:
                yield "".join(batch)
                batch, size = [], 0
        if batch:
            yield "".join(batch)
        return

    if str(def_file).endswith(".gz"):
        import codecs
        import gzip
        decoder = codecs.getincrementaldecoder("utf-8")()
        with gzip.open(def_file, "rb") as fh:
            while True:
                raw = fh.read(_CHUNK_BYTES)
                if not raw:
                    break
                text = decoder.decode(raw)
                if text:
                    yield text
        tail = decoder.decode(b"", final=True)
        if tail:
            yield tail
        return

    with open(def_file, encoding="utf-8") as fh:
        while True:
            text = fh.read(_CHUNK_CHARS)
            if not text:
                break
            yield text


class _SkipFirstLoad:
    """Suppress the baseline's duplicate Load line when falling back after our own print."""

    def __init__(self, puts):
        self.puts = puts
        self.skipped = False

    def __call__(self, msg, *args, **kwargs):
        if not self.skipped and str(msg).startswith("Load DEF file "):
            self.skipped = True
            return None
        return self.puts(msg, *args, **kwargs)


class CDefParser:
    CURRENT_LINE_CNT = 0
    HEARTBEAT_SECONDS = 30.0
    IGNORE_PHY = False
    IGNORE_FILLER = False
    IGNORE_COVER = False

    def __init__(self, def_file, skip_comp=False, parse_pin=False, batch_mode=False,
                 parse_net=False, parse_blockage=False, parse_specialnet=False,
                 parse_ndr=True, sink=None, cancel=None, lines=None, puts=None,
                 component_sink=None):
        ext = _extension()
        self.puts = puts if puts is not None else (print if batch_mode is True else Print)
        self.puts(f'Load DEF file {def_file}')
        self.def_file = def_file
        self._started_at = time.time()
        self._reported_at = self._started_at
        self._section = None
        self._section_started_at = self._started_at
        self._section_start_count = 0
        self._cancel = cancel
        self._data_side_effects = False
        self._log_side_effects = False
        self._components_emitted = 0
        self._nets_emitted = 0
        self.fallback_reason = None
        self.backend_protocol = _PROTOCOL_VERSION
        if lines is not None and not isinstance(lines, (list, tuple)):
            # Snapshot generic iterables so a safe fallback can replay them; concrete
            # list/tuple inputs are already random-access and are consumed directly.
            lines = list(lines)
        self._lines = lines
        self.CURRENT_LINE_CNT = 0
        self.n_nets = 0
        self.n_special_nets = 0
        self.declared_nets = None
        self.declared_special_nets = None
        self._fallback = None
        self.backend_used = "c"
        self._tracks = []
        self._ndrs = {}
        self._components = {}
        self._nets = {}
        self._pins = {}
        self._blockages = []
        self._die_area = []
        self._shape = []
        self._width = 0
        self._height = 0
        self._design_name = ""
        self._db_unit = 2000
        self.n_forms = 0
        self.n_points = 0
        self.statement_lines_max = 0
        self.statement_chars_max = 0
        self.points_max = 0
        self.n_virtual = 0
        self.n_rects = 0
        self.layers_used = set()

        def component_sink_wrapper(*args):
            result = component_sink(*args)
            self._components_emitted += 1
            self._data_side_effects = True
            return result

        def sink_wrapper(*args):
            result = sink(*args)
            self._nets_emitted += 1
            self._data_side_effects = True
            return result

        def c_puts(msg, *args, **kwargs):
            self._log_side_effects = True
            return self.puts(msg, *args, **kwargs)

        try:
            if (dp.CompiledRe.re_special_wiring_form is not _ORIG_SPECIAL_FORM or
                    dp.CompiledRe.re_regular_wiring_form is not _ORIG_REGULAR_FORM or
                    dp.CompiledRe.re_wire_token is not _ORIG_WIRE_TOKEN):
                raise ext.UnsupportedDef("swapped regex pattern")
            if self._lines is not None:
                source, lines_mode = self._lines, True
            else:
                source, lines_mode = _chunks_for(def_file, None), False
            result = ext.parse_chunks(
                source, bool(skip_comp), bool(parse_pin),
                bool(parse_blockage), bool(parse_net), bool(parse_specialnet),
                bool(parse_ndr), bool(self.IGNORE_PHY), bool(self.IGNORE_FILLER),
                component_sink_wrapper if component_sink is not None else None,
                sink_wrapper if sink is not None else None,
                c_puts, cancel, self._heartbeat, float(self.HEARTBEAT_SECONDS),
                lines_mode)
        except ext.UnsupportedDef as exc:
            reason = str(exc)
            with _STATS_LOCK:
                STATS["fallbacks"] += 1
                STATS["last_reason"] = reason
                STATS["reasons"][reason] = STATS["reasons"].get(reason, 0) + 1
            logger.warning(
                "DEF C parser fell back to pure Python for %s: %s (%s)",
                def_file, reason,
                parser_log.describe_parser(
                    "c", effective="python_fallback", reason=reason,
                    protocol=_PROTOCOL_VERSION))
            skip_components = self._components_emitted
            skip_nets = self._nets_emitted
            comp_left = [skip_components]
            net_left = [skip_nets]

            def fallback_component_sink(*args):
                if comp_left[0] > 0:
                    comp_left[0] -= 1
                    return None
                return component_sink(*args)

            def fallback_sink(*args):
                if net_left[0] > 0:
                    net_left[0] -= 1
                    return None
                return sink(*args)

            fallback = BASE_DEF_PARSER(
                def_file, skip_comp=skip_comp, parse_pin=parse_pin,
                batch_mode=batch_mode, parse_net=parse_net,
                parse_blockage=parse_blockage, parse_specialnet=parse_specialnet,
                parse_ndr=parse_ndr,
                sink=fallback_sink if sink is not None else None,
                cancel=cancel, lines=self._lines,
                puts=_SkipFirstLoad(self.puts),
                component_sink=(fallback_component_sink
                                if component_sink is not None else None))
            if comp_left[0] or net_left[0]:
                raise RuntimeError(
                    f"C DEF parser emitted {skip_components} component and {skip_nets} net "
                    f"callback(s) before falling back ({reason}), but the pure-Python "
                    f"fallback did not reproduce that prefix (missing {comp_left[0]} "
                    f"component and {net_left[0]} net callback(s))")
            self._fallback = fallback
            self.backend_used = "python_fallback"
            self.fallback_reason = reason
            self._copy_fallback_stats()
            return
        with _STATS_LOCK:
            STATS["c_parses"] += 1
        self._apply_result(result)
        if result.get("ended_at_last_type"):
            self.puts(f'End DEF parsing in {round(time.time() - self._started_at, 4)}s',
                      flush=True)

    def _heartbeat(self, line_count, section_id, n_nets, declared_nets,
                   n_special_nets, declared_special_nets):
        self._log_side_effects = True
        now = time.time()
        self.CURRENT_LINE_CNT = line_count
        self.n_nets = n_nets
        self.declared_nets = declared_nets
        self.n_special_nets = n_special_nets
        self.declared_special_nets = declared_special_nets
        section = {1: "NETS", 2: "SPECIALNETS"}.get(section_id)
        if section != self._section:
            self._section = section
            self._section_started_at = now
            self._section_start_count = (n_nets if section == "NETS"
                                         else n_special_nets if section == "SPECIALNETS" else 0)
        elapsed = now - self._started_at
        rate = line_count / elapsed if elapsed > 0 else 0.0
        eta = ""
        if section == "NETS":
            done, declared = n_nets, declared_nets
        elif section == "SPECIALNETS":
            done, declared = n_special_nets, declared_special_nets
        else:
            done, declared = 0, None
        if section in ("NETS", "SPECIALNETS"):
            if not declared:
                eta = f"  {section} {done:,}"
            else:
                span = now - self._section_started_at
                pace = (done - self._section_start_count) / span if span > 0 else 0.0
                if pace <= 0:
                    eta = f"  {section} {done:,}/{declared:,}"
                else:
                    eta = (f"  {section} {done:,}/{declared:,}"
                           f"  ~{(declared - done) / pace / 60:.1f} min left")
        self.puts(f"Read DEF {line_count:,} lines  {rate:,.0f} lines/s  "
                  f"{elapsed / 60:.0f} min elapsed{eta}", flush=True)
        if self._cancel is not None and self._cancel():
            raise Cancelled(f"stopped after {line_count:,} lines")

    def _apply_result(self, res):
        self._design_name = res["design_name"]
        self._db_unit = res["db_unit"]
        self._components = res["components"]
        self._nets = res["nets"]
        self._pins = res["pins"]
        self._ndrs = res["ndrs"]
        self._blockages = res["blockages"]
        self._tracks = res["tracks"]
        self._die_area = res["die_area"]
        self._shape = res["shape"]
        self._width = res["width"]
        self._height = res["height"]
        self.CURRENT_LINE_CNT = res["line_count"]
        self.n_nets = res["n_nets"]
        self.n_special_nets = res["n_special_nets"]
        self.declared_nets = res["declared_nets"]
        self.declared_special_nets = res["declared_special_nets"]
        stats = res["stats"]
        self.n_forms = stats["forms"]
        self.n_points = stats["points"]
        self.statement_lines_max = stats["statement_lines_max"]
        self.statement_chars_max = stats["statement_chars_max"]
        self.points_max = stats["points_max"]
        self.n_virtual = stats["virtual"]
        self.n_rects = stats["rects"]
        self.layers_used = stats["layers_used"]

    def _copy_fallback_stats(self):
        fp = self._fallback
        for name in ("CURRENT_LINE_CNT", "n_nets", "n_special_nets",
                     "declared_nets", "declared_special_nets", "n_forms",
                     "n_points", "statement_lines_max", "statement_chars_max",
                     "points_max", "n_virtual", "n_rects", "layers_used"):
            if hasattr(fp, name):
                setattr(self, name, getattr(fp, name))

    @property
    def designName(self):
        if self._fallback is not None:
            return self._fallback.designName
        return self._design_name

    def dbUnit(self):
        if self._fallback is not None:
            return self._fallback.dbUnit()
        return self._db_unit

    def getTracks(self):
        if self._fallback is not None:
            return self._fallback.getTracks()
        return self._tracks

    def getNdrRules(self):
        if self._fallback is not None:
            return self._fallback.getNdrRules()
        return self._ndrs

    def getStats(self):
        if self._fallback is not None:
            return self._fallback.getStats()
        return {"forms": self.n_forms, "points": self.n_points,
                "lines": self.CURRENT_LINE_CNT,
                "statement_lines_max": self.statement_lines_max,
                "statement_chars_max": self.statement_chars_max,
                "points_max": self.points_max,
                "virtual": self.n_virtual,
                "rects": self.n_rects,
                "layers_used": sorted(self.layers_used)}

    def getComponent(self, comp_name):
        if self._fallback is not None:
            return self._fallback.getComponent(comp_name)
        return self._components[comp_name]

    def getAllComponents(self):
        if self._fallback is not None:
            return self._fallback.getAllComponents()
        return list(self._components.values())

    def getAllPins(self):
        if self._fallback is not None:
            return self._fallback.getAllPins()
        return list(self._pins.values())

    def getPin(self, pin_name):
        if self._fallback is not None:
            return self._fallback.getPin(pin_name)
        return self._pins[pin_name]

    def getAllNets(self):
        if self._fallback is not None:
            return self._fallback.getAllNets()
        return list(self._nets.values())

    def getNet(self, net_name):
        if self._fallback is not None:
            return self._fallback.getNet(net_name)
        return self._nets[net_name]

    def getBlockages(self):
        if self._fallback is not None:
            return self._fallback.getBlockages()
        return self._blockages

    def getDieArea(self):
        if self._fallback is not None:
            return self._fallback.getDieArea()
        return self._die_area

    def shape(self):
        if self._fallback is not None:
            return self._fallback.shape()
        return self._shape

    def getHeight(self):
        if self._fallback is not None:
            return self._fallback.getHeight()
        return self._height

    def getWidth(self):
        if self._fallback is not None:
            return self._fallback.getWidth()
        return self._width

    def fetchLine(self):
        if self._fallback is not None:
            return self._fallback.fetchLine()
        raise AttributeError("'CDefParser' object has no attribute 'fh'")

    def fetchLineGz(self):
        if self._fallback is not None:
            return self._fallback.fetchLineGz()
        raise AttributeError("'CDefParser' object has no attribute 'fh'")

    def fetchLineMemory(self):
        if self._fallback is not None:
            return self._fallback.fetchLineMemory()
        return ''

    def __repr__(self):
        if self._fallback is not None:
            return repr(self._fallback)
        return f'''
DEF parser for {self.def_file}
    DESIGN   {self._design_name}
    DIESHAPE {self._die_area}
    HEIGHT   {self._height}
    WIDTH    {self._width}
    INST_CNT {len(self._components)}
    NET_CNT  {len(self._nets)}
    PIN_CNT  {len(self._pins)}
'''


def reset_stats():
    with _STATS_LOCK:
        STATS.update({"c_parses": 0, "fallbacks": 0, "last_reason": None,
                      "reasons": {}})


def get_stats():
    with _STATS_LOCK:
        snapshot = dict(STATS)
        snapshot["reasons"] = dict(STATS["reasons"])
        return snapshot
