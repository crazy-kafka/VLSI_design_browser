"""Convert LEF / DEF / Verilog into the viewer's JSON structures.

The outputs are plain ``dict``s that :func:`vlsi_viewer.loader.load_block` and
:func:`vlsi_viewer.loader.load_cell_info` already accept - there is no second format,
so everything downstream (metrics, physical mode, the GUI) works unchanged.

Units: LEF ``SIZE`` is in microns and DEF coordinates are integers in DEF database
units, so every DEF coordinate is divided by ``DefParser.dbUnit()`` to match.
"""
import gzip
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import AnyStr, Dict, List, Sequence

# schema/loader (pandas) are imported lazily where they are used so the DEF/LEF parsing
# path - including metal mode - does not pay for pandas at import time.

logger = logging.getLogger(__name__)

# Filler cells tiled across every row gap. These are dropped rather than flagged
# physical-only: they cover the whole core, so counting them would drive the density
# heat map to 100% and hide the real utilisation. A component is filler when its LEF
# master starts with FILL, or when its own leaf name does and the instance is
# physical-only (the LEF cell table's is_physical_only flag, or the DEF's + SOURCE DIST).
# The instance-name rule matters because some flows place decap/other area cells as row
# fill, so the master name alone misses them. DCAP/GDCAP masters whose instance names do
# not start with FILL are *not* dropped - they are sparse, legitimately physical-only area.
FILL_PREFIX = "FILL"

# Cell-name heuristics. These are library conventions, not LEF syntax: nothing in a
# LEF file says which cell is a buffer or how many bits a flop holds. The rules follow
# dev_plan/reference/code_sample/extractCellInfo.py (the LinxCore library these samples target),
# with two changes noted at their use sites. Edit this block for another library.
PHYSICAL_ONLY_PATTERNS = ("FILL", "BOUNDARY", "BHD", "ANTENNA", "DCAP", "TIE", "TAP",
                          "GDCAP", "HDDI")

# (regex, schema field) pairs applied to CORE cells only.
_NAME_FLAGS = (
    (r"^(?:BUF|CKBD)", "is_buffer"),
    (r"^(?:INV|CKND)", "is_inverter"),
    (r"^(?:CK|DCCK)", "is_clock_cell"),
    (r"^CKLN", "is_integrated_clock_gating_cell"),
)
# Mutually exclusive, and the order matters: "..._ULVT" also ends with "LVT".
_VT_SUFFIXES = (("ULVT", "is_ULVT"), ("LVT", "is_LVT"), ("SVT", "is_SVT"))
_DRIVE_COT = re.compile(r"D(\d+)(?:PUL)?COT.*VT")   # LinxCore: D4PULCOT...VT
_DRIVE_X = re.compile(r"_X(\d+)")                   # common: INV_X1, BUF_X2_LVT
_MB_BITS = re.compile(r"MB(\d+)")


def _is_physical_only_name(name: str) -> bool:
    """Whether a cell is area-only (filler, tap, decap, antenna, boundary...)."""
    upper = name.upper()
    return any(p in upper for p in PHYSICAL_ONLY_PATTERNS)


def _drive_size(name: str) -> int:
    """Drive strength: LinxCore's ``D<n>...COT...VT`` form, else an ``_X<n>`` infix.

    The ``_X<n>`` search is deliberately not anchored: names carry a Vt suffix after it
    (``INV_X2_LVT``), so anchoring on the end would miss most of the library.
    """
    match = _DRIVE_COT.search(name)
    if match:
        return int(match.group(1))
    match = _DRIVE_X.search(name.upper())
    return int(match.group(1)) if match else 0


def is_macro_class(macro_class: str) -> bool:
    """Whether a LEF ``CLASS`` value names a hard macro rather than a standard cell.

    Only the *first* word names the class. The reference grammar is
    ``CLASS {COVER [BUMP] | RING | BLOCK [BLACKBOX|SOFT] | PAD [INPUT|...|SPACER|AREAIO]
    | CORE [FEEDTHRU|TIEHIGH|TIELOW|SPACER|ANTENNACELL|WELLTAP] | ENDCAP {...}}``, so
    ``CLASS CORE SPACER ;`` is a CORE cell. Comparing the whole string against "CORE" made
    every filler, antenna and welltap cell a hard macro, and a macro removes capacity from
    the layers it blocks: on the real Nangate45 library that is 8 cells, worth 1 % of a
    32.7 um block's bottom-layer capacity.

    Public because the metal-density blockage model asks the same question of the same LEF
    values, and two copies of this rule would drift.
    """
    classes = (macro_class or "").upper().split()
    return (classes[0] if classes else "") != "CORE"


def _cell_attrs(name: str, macro) -> dict:
    """One ``cell_info.json`` entry, shaped exactly like ``schema.CELL_ATTRS``."""
    from .. import schema

    attrs = {spec.name: spec.default for spec in schema.CELL_ATTRS}
    size_x, size_y = macro.size()
    attrs["area"] = size_x * size_y
    attrs["size_x"] = size_x
    attrs["size_y"] = size_y
    # Divergence from extractCellInfo.py, which used ``drive_size != 0``: the viewer's
    # is_macro drives the macro columns and the Density% metric, so it has to mean
    # "LEF hard macro", which is what a non-CORE CLASS encodes. The rule itself lives in
    # `is_macro_class`, shared with the metal-density blockage model.
    attrs["is_macro"] = is_macro_class(macro.macroClass())
    attrs["is_physical_only"] = _is_physical_only_name(name)
    if attrs["is_macro"]:
        attrs["is_sram"] = "SRAM" in name.upper()
        return attrs
    if attrs["is_physical_only"]:
        return attrs        # filler/tap carry no logic flags

    upper = name.upper()
    for pattern, field in _NAME_FLAGS:
        attrs[field] = re.search(pattern, upper) is not None
    attrs["is_pulse_latch"] = "PUL" in upper
    is_ff = "SDF" in upper
    attrs["is_register_cell"] = is_ff
    # Divergence from extractCellInfo.py's ``r'^MB(d)'``: that is a literal "d", so
    # int('d') raises for any MBd... cell. Multi-bit flops carry the bit count here.
    mb = _MB_BITS.search(upper)
    attrs["register_bit_count"] = int(mb.group(1)) if mb else (1 if is_ff else 0)
    attrs["is_combinational_cell"] = not (is_ff or "LN" in upper or "LH" in upper)
    attrs["drive_size"] = _drive_size(name)
    for suffix, field in _VT_SUFFIXES:
        if upper.endswith(suffix):
            attrs[field] = True
            break
    return attrs


def cell_info_from_lef(lef_paths, with_obstructions: bool = False, with_pins: bool = False):
    """``cell_info.json`` data from one or more macro LEF files.

    Every macro is emitted, including filler and tap cells: the viewer needs their
    ``size_x``/``size_y`` to draw their area, and their absence would silently drop
    them from the density map (``physical.py`` skips cells missing from cell_info) and
    show them as zero-area leaves in the tree.

    ``with_obstructions`` returns the macros' own ``OBS`` geometry alongside, keyed by cell and
    then by layer, for the metal-density blockage model. ``with_pins`` returns each macro's
    signal-pin centres instead, keyed by cell, for the pin-density map - one ``(x, y)`` per pin,
    in the macro's own microns, with power and ground pins already dropped. Both cost nothing to
    ask for: the ``LefParser`` walk already reads this geometry while building each macro, so the
    choice is between carrying it out of that parse and parsing the whole library a second time -
    which is what the blockage stage used to do, and what a caller with both needs avoids. They
    are separate tables, so ask for one at a time.
    """
    from .LEF import LefParser

    if with_obstructions and with_pins:
        raise ValueError("cell_info_from_lef returns one extra table, not two")

    macros = LefParser(list(lef_paths)).getMacros()
    logger.info("lef: %d macro(s) from %d file(s)", len(macros), len(lef_paths))
    info = {name: _cell_attrs(name, macro) for name, macro in macros.items()}
    if with_obstructions:
        obstructions = {}
        for name, macro in macros.items():
            if not is_macro_class(macro.macroClass()):
                continue                 # a standard cell's OBS is pin access, not a keep-out
            declared = macro.obstructions()
            if declared:
                obstructions[name] = declared
        return info, obstructions
    if with_pins:
        pins = {}
        for name, macro in macros.items():
            declared = [pin.centre for pin in macro.pins() if _counts_as_pin(pin)]
            if declared:
                pins[name] = declared
        return info, pins
    return info


# Power and ground pins, which the pin-density map excludes: a rail pin sits on every
# instance of a cell in a row, so it measures the row, not the design. The LEF's ``USE``
# is the authority and is not always spelled in upper case; the name is the fallback for
# the libraries that write ``USE SIGNAL`` on a VDD pin.
_POWER_PIN_NAME = re.compile(r"^(VDD|VSS|VCC|GND|VPP|VBB|VPW|VNW)", re.IGNORECASE)


def _counts_as_pin(pin) -> bool:
    if pin.centre is None:
        return False                     # no geometry, so no point to count
    if (pin.use or "").upper() in ("POWER", "GROUND"):
        return False
    return _POWER_PIN_NAME.match(pin.pin_name or "") is None


def instance_info_from_verilog(verilog_paths, top) -> dict:
    """``instance_info.json`` data from one gate-level netlist.

    ``verilog_paths`` is one file or several; a netlist split across files is one
    design, so they are merged before the walk and produce a single result.
    ``InstExtractor`` already flattens the hierarchy to ``{rel/path: cell_name}``, which
    is exactly the ``instances`` mapping. There is no placement in a netlist, so the
    result carries no ``boundary`` - which is why this path cannot drive physical mode.
    """
    from .verilog import InstExtractor

    found = InstExtractor(verilog_paths, top).insts
    logger.info("verilog: %s -> %d instance(s) under %s",
                verilog_paths, len(found), top)
    return {"top_name": top,
            "instances": {rel: {"cell_name": cell} for rel, cell in found.items()}}


def _read_head(path, limit: int = 65536) -> str:
    """The first ``limit`` characters of a DEF, transparently handling ``.gz``."""
    try:
        if str(path).endswith(".gz"):
            with gzip.open(path, "rt", encoding="utf-8", errors="ignore") as fh:
                return fh.read(limit)
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def _is_filler(comp_name, model_name, source, cells=None) -> bool:
    """Whether a DEF component is filler and must be dropped.

    Two rules: (1) the LEF master starts with ``FILL``; (2) the instance's own leaf
    name - the last ``/`` segment, since flattened DEFs name components
    ``u0/b0/fill_16_25`` - starts with ``FILL`` and the instance is physical-only. It is
    physical-only when the cell table says so, or when the DEF marks it ``+ SOURCE DIST``.

    ``cells`` is ``cell_info_from_lef``'s table. Without it the LEF-name heuristic stands
    in for the flag, so callers that have no cell table (``metal.py``) still apply rule 2
    to DCAP/TAP/... masters.
    """
    model = model_name if type(model_name) is str else str(model_name)
    if model and (model[0] == "F" or model[0] == "f") and \
            model[:len(FILL_PREFIX)].upper() == FILL_PREFIX:
        return True
    name = comp_name if type(comp_name) is str else str(comp_name)
    cut = name.rfind("/")
    leaf = name[cut + 1:] if cut >= 0 else name
    if not leaf or (leaf[0] != "F" and leaf[0] != "f"):
        return False
    if leaf[:len(FILL_PREFIX)].upper() != FILL_PREFIX:
        return False
    if (source or "").upper() == "DIST":
        return True
    attrs = (cells or {}).get(model)
    if attrs is None:
        return _is_physical_only_name(model)
    return bool(attrs.get("is_physical_only"))


def _other_parser(def_parser):
    from .DEF.cparser import parser_class
    return parser_class(def_parser)


def instance_info_from_def(def_path, top=None, cells=None, def_parser="python") -> dict:
    """``instance_info.json`` data from one DEF (placement).

    ``top`` overrides the DEF ``DESIGN`` name. Coordinates are converted from DEF
    database units to microns; ``orient`` is passed through because DEF's
    ``N/S/W/E/FN/FS/FW/FE`` already match ``Orient.orient_map``.

    ``cells`` is the ``cell_info_from_lef`` table. Only its ``is_physical_only`` flag is
    read, to decide whether a ``FILL*`` instance is physical-only filler; when it is
    omitted the cell-name heuristic stands in for the flag, so callers without a LEF
    table keep working. See ``_is_filler`` for the two drop rules.

    DEF carries no power data, so ``leakage_power``/``dynamic_power`` are left out and
    the loader defaults them to 0.0 - the leakage and dynamic heat maps come out empty.

    ``def_parser`` selects the DEF parser backend: ``"python"`` (default, pure Python) or
    ``"c"`` (beta CPython C extension, built with ``deploy_def_c_ext.py``).
    """
    from .DEF import DefParser

    parser_cls = DefParser if def_parser == "python" else _other_parser(def_parser)

    instances = {}
    counts = [0, 0, 0]          # parsed components, dropped filler, skipped unplaced

    def sink(comp_name, model_name, source, pstatus, x, y, orient, db_unit):
        counts[0] += 1
        if _is_filler(comp_name, model_name, source, cells):
            counts[1] += 1
            return
        if pstatus == "UNPLACED":
            # Kept at (0, 0) by the parser, which would pile every unplaced instance
            # onto the die origin in physical mode.
            counts[2] += 1
            return
        instances[comp_name] = {
            "cell_name": str(model_name),
            "location_x": x / db_unit,
            "location_y": y / db_unit,
            "orient": orient,
        }

    parser = parser_cls(def_path, component_sink=sink)
    db_unit = parser.dbUnit()
    head = _read_head(def_path)
    if not re.search(r"UNITS\s+DISTANCE\s+MICRONS", head):
        logger.warning("%s declares no 'UNITS DISTANCE MICRONS'; assuming %d database "
                       "units per micron, which may scale the design incorrectly",
                       def_path, db_unit)

    parsed, dropped_fill, unplaced = counts
    declared = re.search(r"COMPONENTS\s+(\d+)\s*;", head)
    if declared and int(declared.group(1)) != parsed:
        # DefParser reads one line at a time, so a component statement wrapped over
        # several lines is dropped silently.
        logger.warning("%s declares %s components but %d were parsed; wrapped "
                       "component statements may have been skipped",
                       def_path, declared.group(1), parsed)

    name = top or parser.designName or ""
    if not name:
        raise ValueError(f"DEF {def_path} has no DESIGN name; pass --top")

    boundary = [[x / db_unit, y / db_unit] for x, y in parser.shape()]
    from . import parser_log
    effective = parser_log.effective_backend(parser, def_parser)
    tag = parser_log.parser_tag(def_parser, effective=effective,
                                reason=parser_log.fallback_reason(parser))
    logger.info("def: %s -> %d instance(s) (dropped %d filler, skipped %d unplaced), "
                "%d boundary point(s) [parser=%s]", def_path, len(instances),
                dropped_fill, unplaced, len(boundary), tag)
    return {"top_name": name, "boundary": boundary, "instances": instances}




# ------------------------------------------------------------------ incremental fill
#
# DEF and a netlist describe structure and placement and carry no power, so the leakage and
# dynamic heat maps come out flat for those flows. `--json` closes that gap: instance data from
# files the `json` subcommand already reads is filled into the converted blocks *here*, before
# anything loads them.
#
# Here rather than after loading, because absence is only expressible in a dict like this: the
# loader turns a missing attribute into its default (0.0 for power), and a default cannot be told
# from a value somebody meant. And it happens before the hierarchy is expanded, so one block-level
# record for a sub-block's leaf fills *every* placement of that block - `metrics.load_blocks` and
# `physical.walk` both expand these same dicts later, each of them reading power off the entry.
# A flattened record (a file whose `top_name` is the design root) may instead carry a different
# power value per placement; those go into the root block's `power_overrides`, keyed by the
# absolute hierarchy path, which both readers apply after expansion.


# How often the record loop says how far it has read. A chip-level power file is millions of
# records, and the loop is otherwise silent from the first record to the per-file summary - which
# is exactly how one 3.35M-instance run came to be reported as a hang. A count rather than a clock,
# so the lines are reproducible in a test.
FILL_PROGRESS_RECORDS = 1_000_000


@dataclass
class FillSummary:
    """What one fill did, for the summary `cli` prints and for the tests.

    ``instances`` and ``total`` are counted over *design* instances, not over records: a
    block-level record for a sub-block's leaf that the design places many times fills every
    placement, while a flattened power record fills only the placement its key names. They are
    walk counts rather than a tally kept while filling, because two files may fill one
    instance's different attributes and a per-file tally would call that two instances.
    """

    files: int = 0
    records: int = 0                 # records offering at least one fillable value
    matched: int = 0                 # records that resolved to a leaf of the design
    instances: int = 0               # design instances that carry a filled attribute
    total: int = 0                   # design instances in all, for the partial-fill denominator
    conflicts: int = 0               # the input already had the attribute: the file's is dropped
    unusable: int = 0                # a record or value that could not be used
    mismatched_cells: int = 0        # a record whose cell_name is not the design's
    placement_conflicts: int = 0     # structural value for a block placed more than once: dropped
    json_records: int = 0            # JSON records read (including unknown-top files)
    unmatched_records: int = 0       # records resolving to no DEF leaf (incl. container keys)

    @property
    def annotated_ratio(self):
        """Share of design instances carrying a value from JSON (None when no instances)."""
        return self.instances / self.total if self.total else None

    @property
    def unannotated_ratio(self):
        ratio = self.annotated_ratio
        return None if ratio is None else 1.0 - ratio

    @property
    def mismatch_records(self):
        """JSON records that missed the DEF or named a different cell."""
        return self.unmatched_records + self.mismatched_cells

    @property
    def json_mismatch_ratio(self):
        return (self.mismatch_records / self.json_records
                if self.json_records else None)


def _names(names, limit: int = 5) -> str:
    """``a, b, c`` for a warning: enough to recognise the design, not a listing of it."""
    ordered = sorted(str(name) for name in names)
    shown = ", ".join(ordered[:limit])
    return shown + (f", +{len(ordered) - limit}" if len(ordered) > limit else "")


def _read_instance_json(path) -> dict:
    """One ``--json`` file as written - no defaults, because absence is what the fill reads."""
    try:
        with open(str(path), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        # A missing or malformed file is a wrong argument rather than a partial fill, so this
        # reaches `cli.main`, which prints `error: ...` and exits 1 - the same as a bad --def.
        raise ValueError(f"instance json {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"instance json {path}: expected an object with 'instances'")
    return data


def _block_instances(blocks) -> Dict[str, dict]:
    """One instance table per block name, built once for the whole fill.

    A design normally holds one block per name, and then that block's own dict *is* the table: the
    entries are the objects the fill writes into, so nothing is copied. Two files sharing a
    ``top_name`` are merged the way ``metrics._merge_blocks`` merges them, the earlier file's entry
    for a duplicate leaf winning.

    Built once, and that is the whole point of it existing: resolving a record used to rebuild the
    block's dict per lookup, so a flat 3.35M-instance design copied 3.35M entries for *each* of its
    3.35M records - days of CPU for a fill that should take seconds (see
    ``dev_plan/eda/power_json_fill.md``).
    """
    groups: Dict[str, List[dict]] = {}
    for block in blocks:
        groups.setdefault(str(block.get("top_name") or ""), []).append(block)
    tables: Dict[str, dict] = {}
    for name, group in groups.items():
        if len(group) == 1:
            tables[name] = group[0]["instances"]
            continue
        merged: dict = {}
        for block in group:
            for leaf, entry in block["instances"].items():
                merged.setdefault(leaf, entry)       # earlier file wins, as `_merge_blocks` does
        tables[name] = merged
    return tables


def _resolve(tables: Dict[str, dict], name: str, key: str, seen=frozenset()):
    """``(block, entry)`` for the instance ``key`` names under ``name``, or ``None``.

    The key is tried whole first: a DEF that flattens its hierarchy into the component names
    (``sample_data/eda`` writes ``- u0/b0/tap_1_0 TAP_1 ...``) holds ``u0/b0/tap_1_0`` as one
    instance, while one that really instantiates a sub-block holds ``u0`` and the key descends
    through it. A real DEF may flatten several levels into one name
    (``U_GPU_SHADER_TOP/u_gpu_shc_top/gen_sp_1_u_sp``), so every ``/``-prefix is tried,
    longest first, and a shorter one only when the longer remainder misses. Descending is by
    ``cell_name`` naming another block - the same rule `metrics.load_blocks` and
    `physical.walk` use to expand the hierarchy - so an entry this accepts is one both of them
    will place and read power off. The block name comes back because a fill writer needs it:
    a value for a leaf inside a sub-block belongs to the placement, not the block definition.
    """
    if name not in tables or name in seen:
        return None
    instances = tables[name]                         # already merged, and only read here
    if key in instances:
        return name, instances[key]
    cut = key.rfind("/")
    while cut > 0:
        entry = instances.get(key[:cut])
        if entry is not None:
            child = str(entry.get("cell_name") or "")
            if child in tables:
                found = _resolve(tables, child, key[cut + 1:], seen | {name})
                if found is not None:
                    return found
        cut = key.rfind("/", 0, cut)
    return None


def _target(tables: Dict[str, dict], top: str, raw_key):
    """``(_resolve(...), relative key)`` for one record, or ``(None, None)``.

    The hierarchy paths the viewer shows and ``--out`` writes start with the top name
    (``core/u0/b0/x``), so a leading ``<top>/`` is stripped and the key retried. The
    relative key is the form that resolved, which is what makes the absolute hierarchy
    path ``top + "/" + relative`` correct for both forms: a component genuinely called
    ``<top>/x`` resolves whole and becomes ``<top>/<top>/x``, matching the readers.
    """
    key = str(raw_key).replace("\\", "/").strip("/")
    found = _resolve(tables, top, key)
    if found is not None:
        return found, key
    if key.startswith(top + "/"):
        relative = key[len(top) + 1:]
        found = _resolve(tables, top, relative)
        if found is not None:
            return found, relative
    return None, None


def _placements(tables: Dict[str, dict]):
    """``(design roots, how many placements each block has)``.

    Same reference graph `_shape` walks, counting paths rather than leaves: a block used
    twice by one parent has two placements, and a block used by a parent that is itself
    placed twice has two as well. A block referenced on a cycle stops at the cycle, like
    both readers do.
    """
    referenced = {str(entry.get("cell_name") or "")
                  for entries in tables.values() for entry in entries.values()}
    roots = [name for name in tables if name not in referenced] or list(tables)
    counts = {name: 0 for name in tables}
    visiting = set()

    def walk(name: str) -> None:
        if name in visiting:
            return
        counts[name] += 1
        visiting.add(name)
        for entry in tables[name].values():
            child = str(entry.get("cell_name") or "")
            if child in tables:
                walk(child)
        visiting.discard(name)

    for name in roots:
        walk(name)
    return roots, counts


def _shape(tables: Dict[str, dict], written, written_paths, roots) -> List[int]:
    """``[design instances, the ones carrying an attribute this run filled]``.

    The same walk the hierarchy does, counting rather than placing: a block placed K times
    counts its leaves K times - which is what makes "N of M instance(s)" mean instances on
    screen. A block-level value is read off the shared entry at every placement, so
    ``written`` holds the ``id`` of each entry a shared value was written into. A flattened
    power record writes no entry; it lights the one absolute ``written_paths`` path instead.
    """
    counts = [0, 0]
    visiting = set()

    def walk(name: str, prefix: str) -> None:
        if name in visiting:            # a cycle: the walks warn and stop, and so does the count
            return
        visiting.add(name)
        for leaf_name, entry in tables[name].items():
            if str(entry.get("cell_name") or "") in tables:
                continue
            counts[0] += 1
            path = f"{prefix}/{leaf_name}" if prefix else str(leaf_name)
            if id(entry) in written or path in written_paths:
                counts[1] += 1
        for leaf_name, entry in tables[name].items():
            child = str(entry.get("cell_name") or "")
            if child in tables:
                walk(child, f"{prefix}/{leaf_name}" if prefix else str(leaf_name))
        visiting.discard(name)

    for name in roots:
        walk(name, name)
    return counts


def fill_instances(blocks, json_paths) -> FillSummary:
    """Fill instance attributes from ``--json`` files into converted blocks, **in place**.

    The file's ``top_name`` names the block its record keys are relative to, and that is what
    chooses the scope. A file naming a sub-block fills the block definition: its values apply
    to every placement of that block, and structural attributes belong in this form. A file
    naming a design root fills placements: a key resolving to a leaf of the root itself writes
    the unique top-table entry, while a key resolving inside a sub-block writes power per
    placement into the root block's ``power_overrides`` - reused blocks can have a different
    switching toggle at each placement. Structural attributes cannot be per placement: on a
    block placed more than once they are not written and are counted as placement conflicts,
    with a warning to use a block-level file.

    Either form, in any order, so a ``TOP.json`` covering the design and a ``sub_A.json``
    covering one sub-block both apply, and an override wins over a block-level default for the
    placement it names. An attribute the converted input already has is never overwritten: its
    cell name and placement are facts about the design, not gaps, so the file's value for one
    is dropped and counted. A record naming an instance the design does not have is ignored
    and counted. Nothing here is fatal, because a partial fill is the normal case - one file
    per sub-block is exactly that.
    """
    from .. import schema
    # The loader's own coercion, so a value this accepts is a value the loader accepts: one
    # definition of what a JSON attribute may look like ("1" for a bool, "2.5" for a float).
    from ..loader import _coerce

    tables = _block_instances(blocks)
    roots, placements = _placements(tables)
    root_blocks: Dict[str, dict] = {}
    for block in blocks:
        root_blocks.setdefault(str(block.get("top_name") or ""), block)
    # A root block may already carry overrides (an input authored that way); they are input
    # data, so the file fills only what is absent and a disagreement is a conflict.
    overrides = {
        name: {path: dict(attrs)
               for path, attrs in (root_blocks[name].get("power_overrides") or {}).items()}
        for name in roots if name in root_blocks
    }
    summary = FillSummary(files=len(json_paths))
    written = set()              # id(entry) for shared values this run wrote
    written_paths = set()        # absolute paths this run wrote a placement value for
    for path in json_paths:
        # The file can be hundreds of megabytes and takes a while to load, so say so before the
        # wait rather than after it: everything here is silent otherwise.
        logger.info("power: reading %s", path)
        started = time.perf_counter()
        data = _read_instance_json(path)
        top = str(data.get("top_name") or "")
        records = data.get("instances")
        if top not in tables:
            if isinstance(records, dict):
                summary.json_records += len(records)
                summary.unmatched_records += len(records)
            logger.warning(
                "power: %s names '%s', which is no block of this design (%s); its %d record(s) "
                "are unused", path, top or "<no top_name>", _names(tables),
                len(records) if isinstance(records, dict) else 0)
            continue
        if not isinstance(records, dict):
            raise ValueError(f"instance json {path}: 'instances' must be an object")

        is_root_file = top in roots
        unmatched: List[str] = []
        containers: List[str] = []
        mismatched: List[tuple] = []
        placement_conflicts: List[tuple] = []
        unusable = applied = 0
        offered = filled_records = 0
        total_records = len(records)
        summary.json_records += total_records
        for read, (raw_key, record) in enumerate(records.items(), 1):
            if read % FILL_PROGRESS_RECORDS == 0:
                # A record loop that can run for minutes says where it is: a silent one is
                # indistinguishable from a hung job, which is how one run was reported.
                logger.info("power: %s: %d of %d record(s) read (%.0fs)", path, read,
                            total_records, time.perf_counter() - started)
            if not isinstance(record, dict):
                unusable += 1
                summary.unmatched_records += 1
                continue
            found, relative = _target(tables, top, raw_key)
            if found is None:
                unmatched.append(str(raw_key))
                continue
            owner, entry = found
            if str(entry.get("cell_name") or "") in tables:
                containers.append(str(raw_key))      # a sub-block's own instance, not a leaf
                continue
            summary.matched += 1
            values = {}
            for spec in schema.INSTANCE_ATTRS:
                if spec.name not in record or record[spec.name] is None:
                    continue
                try:
                    values[spec.name] = _coerce(record[spec.name], spec.type)
                except (TypeError, ValueError):
                    unusable += 1
            if not values:
                continue                             # not a record this feature can use
            summary.records += 1
            offered += 1
            wrote = 0
            for name, value in values.items():
                if is_root_file and owner != top and name in schema.PLACEMENT_ATTRS:
                    # A placement, not the block definition: the same leaf may switch
                    # differently in another placement of the same block, and an override
                    # wins over a block-level default for the placement it names.
                    absolute = f"{top}/{relative}" if relative else top
                    own = overrides[top].setdefault(absolute, {})
                    if name in own:
                        if own[name] != value:
                            summary.conflicts += 1
                        continue
                    own[name] = value
                    written_paths.add(absolute)
                    applied += 1
                    wrote += 1
                    continue
                if name in entry:
                    # The input's own value stands. Only a real disagreement is a conflict - a
                    # file restating a placement it agrees with has ignored nothing - and a
                    # disagreeing cell name is the strongest sign the file belongs to another
                    # version of the design, so that one is said out loud.
                    if entry[name] != value:
                        summary.conflicts += 1
                        if name == "cell_name":
                            summary.mismatched_cells += 1
                            mismatched.append((str(raw_key), value, entry[name]))
                    continue
                if is_root_file and owner != top and placements.get(owner, 0) > 1:
                    # An absent structural value for a reused block has no placement to
                    # belong to, and applying it to the definition would change every
                    # placement - the conflict this rule refuses to guess at.
                    summary.placement_conflicts += 1
                    placement_conflicts.append((str(raw_key), name))
                    continue
                entry[name] = value
                written.add(id(entry))         # what the design ends up *carrying* from the file
                applied += 1
                wrote += 1
            if wrote:
                filled_records += 1
        summary.unusable += unusable
        summary.unmatched_records += len(unmatched) + len(containers)
        # The seconds cover the load and the loop together, which is what the user waited for.
        logger.info("power: %s -> %d of %d record(s) filled (%.1fs)", path, filled_records,
                    offered, time.perf_counter() - started)
        if unmatched or containers:
            logger.warning(
                "power: %s: %d of %d record(s) filled no instance of '%s'%s (e.g. %s)", path,
                len(unmatched) + len(containers), len(records), top,
                f", {len(containers)} of them naming a sub-block rather than a leaf"
                if containers else "", _names(unmatched or containers, 3))
        if mismatched:
            key, value, own = mismatched[0]
            logger.warning("power: %s: %d record(s) name a different cell than the design "
                           "(e.g. %s: %s, where the design places %s); the design keeps its own",
                           path, len(mismatched), key, value, own)
        if placement_conflicts:
            key, name = placement_conflicts[0]
            logger.warning(
                "power: %s: %d structural value(s) for a block placed more than once were not "
                "written (e.g. %s: %s); use a file whose top_name is the block itself to fill "
                "it for every placement", path, len(placement_conflicts), key, name)
        if unusable:
            logger.warning("power: %s: %d record(s) or value(s) could not be used",
                           path, unusable)
        if not applied:
            logger.warning("power: %s: nothing was filled under '%s'; its data is unused",
                           path, top)

    # The dump writes block dicts verbatim, so the overrides ride along with the root and the
    # json subcommand reloads them without a second format.
    for name, mapping in overrides.items():
        if mapping:
            root_blocks[name]["power_overrides"] = mapping

    # Counted even when nothing was filled, so "0 of N instance(s)" is a real denominator: the
    # number to read next to the warning that says no record matched.
    summary.total, summary.instances = _shape(tables, written, written_paths, roots)
    return summary
