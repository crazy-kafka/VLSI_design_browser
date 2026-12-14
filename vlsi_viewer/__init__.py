"""VLSI Design Hierarchy Visualization Tool."""

__version__ = "0.1.0"

__all__ = [
    "DesignData",
    "build_design",
    "load_or_build",
    "METRICS",
    "STD_METRICS",
    "MACRO_METRICS",
    "MetricSpec",
]

# Imported on first access so `import vlsi_viewer` (and `--help`) does not pull pandas/numpy.
_LAZY = {
    "DesignData": (".metrics", "DesignData"),
    "build_design": (".metrics", "build_design"),
    "load_or_build": (".metrics", "load_or_build"),
    "METRICS": (".schema", "METRICS"),
    "STD_METRICS": (".schema", "STD_METRICS"),
    "MACRO_METRICS": (".schema", "MACRO_METRICS"),
    "MetricSpec": (".schema", "MetricSpec"),
}


def __getattr__(name):
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    value = getattr(importlib.import_module(target[0], __name__), target[1])
    globals()[name] = value
    return value
