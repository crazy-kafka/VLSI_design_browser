"""Shared parser-type logging helpers for DEF parsing flows.

The beta C DEF parser is opt-in, so runs need to make it visible which backend was requested,
which backend actually parsed each input (including a safe pure-Python fallback), and which
extension protocol is in use. Keeping the formatting here avoids ad-hoc log lines drifting
between convert/routing/metal/parallel workers.
"""
from __future__ import annotations

PARSER_PYTHON = "python"
PARSER_C = "c"
PARSER_FALLBACK = "python_fallback"


def _protocol_version(protocol=None):
    if protocol is not None:
        return str(protocol)
    try:
        from .DEF import cparser
    except Exception:
        return None
    ext = getattr(cparser, "_EXT", None)
    if ext is not None:
        value = getattr(ext, "protocol_version", None)
        if value is not None:
            return str(value)
    value = getattr(cparser, "_PROTOCOL_VERSION", None)
    return None if value is None else str(value)


def describe_parser(def_parser="python", *, effective=None, reason=None, protocol=None) -> str:
    """Return a human-readable description of selected/effective DEF parser type."""
    selected = def_parser or PARSER_PYTHON
    eff = effective or (PARSER_C if selected == PARSER_C else PARSER_PYTHON)
    if selected == PARSER_C:
        version = _protocol_version(protocol)
        label = "c (beta CPython extension"
        label += f", protocol {version})" if version else ")"
    elif selected == PARSER_PYTHON:
        label = "python (pure Python default)"
    else:
        label = str(selected)
    if eff == selected:
        return f"selected={label}, effective={eff}"
    detail = f" ({reason})" if reason else ""
    return f"selected={label}, effective={eff}{detail}"


def parser_tag(def_parser="python", *, effective=None, reason=None) -> str:
    """Compact parser label for embedding in an existing per-file/summary log line."""
    eff = effective or (PARSER_C if def_parser == PARSER_C else PARSER_PYTHON)
    if eff == PARSER_FALLBACK and reason:
        return f"{eff}({reason})"
    return str(eff)


def effective_backend(parser=None, def_parser="python") -> str:
    if parser is not None:
        value = getattr(parser, "backend_used", None)
        if value:
            return str(value)
    return PARSER_C if def_parser == PARSER_C else PARSER_PYTHON


def fallback_reason(parser=None):
    if parser is None:
        return None
    value = getattr(parser, "fallback_reason", None)
    return None if value is None else str(value)


def log_parser_info(logger, flow, def_parser="python", *, parser=None, path=None,
                    protocol=None) -> str:
    """Log selected/effective parser type (and fallback reason/protocol when relevant)."""
    effective = effective_backend(parser, def_parser)
    reason = fallback_reason(parser)
    if protocol is None and parser is not None:
        protocol = getattr(parser, "backend_protocol", None)
    description = describe_parser(def_parser, effective=effective, reason=reason,
                                  protocol=protocol)
    where = f" for {path}" if path else ""
    logger.info("%s: DEF parser%s: %s", flow, where, description)
    return description


def log_fallback_summary(logger, flow, stats) -> None:
    """Log a compact fallback summary after a C-parser run, if any fallback occurred."""
    fallbacks = int((stats or {}).get("fallbacks", 0) or 0)
    if not fallbacks:
        return
    reasons = (stats or {}).get("reasons") or {}
    parts = ", ".join(f"{reason}={count}" for reason, count in sorted(reasons.items()))
    suffix = f" ({parts})" if parts else ""
    logger.info("%s: DEF parser fallback summary: %d fallback(s)%s",
                flow, fallbacks, suffix)

def parser_stats_delta(before, after) -> dict:
    """Difference between two ``cparser.get_stats()`` snapshots (for one build/worker)."""
    before = before or {}
    after = after or {}
    before_reasons = before.get("reasons") or {}
    reasons = {}
    for reason, count in (after.get("reasons") or {}).items():
        delta = int(count) - int(before_reasons.get(reason, 0))
        if delta:
            reasons[reason] = delta
    return {
        "c_parses": int(after.get("c_parses", 0)) - int(before.get("c_parses", 0)),
        "fallbacks": int(after.get("fallbacks", 0)) - int(before.get("fallbacks", 0)),
        "last_reason": after.get("last_reason"),
        "reasons": reasons,
    }


def log_parser_outcome(logger, flow, def_parser="python", stats=None, protocol=None) -> None:
    """Log the effective parser outcome / fallback counts for a completed flow or worker."""
    stats = stats or {}
    if def_parser != PARSER_C:
        logger.info("%s: DEF parser outcome: %s", flow, describe_parser(PARSER_PYTHON))
        return
    fallbacks = int(stats.get("fallbacks", 0) or 0)
    c_parses = int(stats.get("c_parses", 0) or 0)
    if c_parses == 0 and fallbacks == 0:
        version = _protocol_version(protocol)
        label = "c (beta CPython extension"
        label += f", protocol {version})" if version else ")"
        logger.info("%s: DEF parser outcome: selected=%s, effective=none "
                    "(no DEF parsed)", flow, label)
        return
    reasons = stats.get("reasons") or {}
    reason_text = ", ".join(sorted(reasons)) if fallbacks and reasons else None
    effective = PARSER_FALLBACK if fallbacks else PARSER_C
    logger.info("%s: DEF parser outcome: %s (c_parses=%d, fallbacks=%d)",
                flow, describe_parser(PARSER_C, effective=effective,
                                      reason=reason_text, protocol=protocol),
                c_parses, fallbacks)

