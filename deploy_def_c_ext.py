#!/usr/bin/env python3
"""Build the optional CPython C-extension DEF parser in place.

Portable single-file deployment script for Python 3.9 environments:

    python deploy_def_c_ext.py
    python deploy_def_c_ext.py --cc "gcc"
    python deploy_def_c_ext.py --cc "zig cc -target x86_64-windows-gnu"

By default it uses setuptools/distutils ``build_ext`` (MSVC on Windows, gcc/clang on
POSIX).  ``--cc`` (or the ``DEF_C_CC`` environment variable) selects a direct
Unix-style compiler driver instead; this is useful for portable/MinGW/zig toolchains
where the standard distutils compiler discovery is unavailable.  The script checks
for Python headers, builds into the package directory, and smoke-imports the result
in a fresh interpreter.  No network access or third-party package is required.

Prerequisites: Python 3.9 (headers included in the official Windows installer; on
Linux install ``python3.9-dev`` or use an interpreter whose include directory has
``Python.h``) and a C99 compiler for that platform.
"""
import argparse
import os
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PACKAGE_DIR = ROOT / "vlsi_viewer" / "parsers" / "DEF"
SOURCE = PACKAGE_DIR / "_def_parser_c.c"
MODULE_NAME = "vlsi_viewer.parsers.DEF._def_parser_c"
PROTOCOL_VERSION = "2"
SMOKE_DEF = (
    "VERSION 5.8 ;\nDESIGN smoke ;\nUNITS DISTANCE MICRONS 1000 ;\n"
    "DIEAREA ( 0 0 ) ( 10 10 ) ;\nCOMPONENTS 0 ;\nEND COMPONENTS\nEND DESIGN\n"
)
SMOKE_CODE = (
    "import vlsi_viewer.parsers.DEF._def_parser_c as ext; "
    "assert getattr(ext, 'protocol_version', None) == %r; "
    "from vlsi_viewer.parsers.DEF.cparser import CDefParser; "
    "text = %r; "
    "p = CDefParser('smoke.def', lines=text.splitlines(True), puts=lambda *a, **k: None); "
    "assert p.backend_used == 'c' and p.designName == 'smoke'; "
    "print('smoke import ok')"
) % (PROTOCOL_VERSION, SMOKE_DEF)


class _TargetWriteError(RuntimeError):
    """The built extension could not replace the installed artifact."""


def _target_path():
    package_dir = PACKAGE_DIR
    target = package_dir / ("_def_parser_c" + _extension_suffix())
    return target


def _replace_target(tmp_output, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(target.name + ".tmp")
    try:
        try:
            shutil.copy2(str(tmp_output), str(staging))
            os.replace(str(staging), str(target))
        except PermissionError as exc:
            raise _TargetWriteError(
                f"could not replace {target}: {exc}. Close any running viewer/process "
                "that has loaded the extension and rerun deploy_def_c_ext.py") from exc
        except OSError as exc:
            raise _TargetWriteError(
                f"could not write extension to {target}: {exc}. Check that the package "
                "directory is writable") from exc
    finally:
        if staging.exists():
            try:
                staging.unlink()
            except OSError:
                pass


def _extension_suffix():
    suffix = sysconfig.get_config_var("EXT_SUFFIX")
    if not suffix:
        suffix = ".pyd" if os.name == "nt" else ".so"
    return suffix


def _include_dirs():
    dirs = []
    for key in ("include", "platinclude"):
        path = sysconfig.get_path(key)
        if path and path not in dirs:
            dirs.append(path)
    return [Path(p) for p in dirs]


def _check_source_and_headers():
    if not SOURCE.exists():
        raise SystemExit(f"error: C source not found: {SOURCE}")
    includes = _include_dirs()
    if not any((d / "Python.h").exists() for d in includes):
        hint = ("install python3.9-dev (Debian/Ubuntu) or python3.9-devel (RHEL)"
                if os.name != "nt" else
                "use the official Python 3.9 installer (which includes Include/ and libs/)")
        raise SystemExit(
            "error: Python.h was not found in the interpreter's include paths "
            f"({', '.join(str(d) for d in includes) or 'none'}); {hint}")
    return includes


def _build_with_distutils(target, includes):
    try:
        from setuptools import Extension, Distribution
        from setuptools.command.build_ext import build_ext
    except ImportError:
        from distutils.core import Extension, Distribution
        from distutils.command.build_ext import build_ext

    ext = Extension(MODULE_NAME, [str(SOURCE)])
    dist = Distribution({"name": "vlsi-viewer-def-c", "ext_modules": [ext]})
    cmd = build_ext(dist)
    with tempfile.TemporaryDirectory(prefix="vlsi_def_c_build_") as tmp:
        cmd.build_lib = os.path.join(tmp, "lib")
        cmd.build_temp = os.path.join(tmp, "temp")
        cmd.inplace = 0
        cmd.ensure_finalized()
        compiler_type = getattr(getattr(cmd, "compiler", None), "compiler_type", "")
        if compiler_type == "msvc":
            ext.extra_compile_args = ["/O2"]
        else:
            ext.extra_compile_args = ["-O3", "-std=c99"]
        cmd.run()
        candidates = []
        for p in Path(tmp).rglob("_def_parser_c*"):
            if not p.is_file():
                continue
            if p.name.endswith((".c", ".o", ".obj", ".lib", ".exp", ".pdb", ".ilk")):
                continue
            if p.name.startswith("_def_parser_c"):
                candidates.append(p)
        if not candidates:
            raise RuntimeError("build_ext produced no extension file")
        _replace_target(candidates[0], target)


def _split_cc_command(cc_command, windows=None):
    """Split ``--cc`` preserving Windows backslash paths and quoted executable paths."""
    if not isinstance(cc_command, str):
        return list(cc_command)
    if windows is None:
        windows = os.name == "nt"
    args = shlex.split(cc_command, posix=not windows)
    if windows:
        cleaned = []
        for arg in args:
            if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in ("'", '"'):
                arg = arg[1:-1]
            cleaned.append(arg)
        return cleaned
    return args


def _build_with_cc(cc_command, target, includes):
    args = _split_cc_command(cc_command)
    if not args:
        raise RuntimeError("empty --cc command")
    exe_name = Path(args[0]).name.lower()
    if exe_name in ("cl", "cl.exe"):
        raise RuntimeError(
            "--cc direct mode accepts gcc/clang/zig-style drivers, not cl.exe; "
            "omit --cc to use the default distutils/MSVC build")
    tmp_target = target.with_name(target.name + ".buildtmp")
    try:
        if tmp_target.exists():
            tmp_target.unlink()
        cmd = list(args) + ["-O3", "-std=c99"]
        if os.name == "nt":
            cmd += ["-shared"]
        else:
            cmd += ["-fPIC", "-shared"]
        for inc in includes:
            cmd += ["-I", str(inc)]
        if os.name == "nt":
            libs = Path(sys.base_prefix) / "libs"
            pyver = f"{sys.version_info.major}{sys.version_info.minor}"
            if not (libs / f"python{pyver}.lib").exists():
                # Python 3.9 official layout uses libs/python39.lib.
                alt = list(Path(sys.base_prefix).rglob(f"python{pyver}.lib"))
                if alt:
                    libs = alt[0].parent
            if not (libs / f"python{pyver}.lib").exists():
                raise RuntimeError(
                    f"python{pyver}.lib not found under {libs}; cannot link the Windows extension")
            cmd += ["-L", str(libs), f"-lpython{pyver}"]
        elif sys.platform == "darwin":
            cmd += ["-undefined", "dynamic_lookup"]
        cmd += [str(SOURCE), "-o", str(tmp_target)]
        print("$ " + " ".join(cmd))
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        if proc.returncode != 0:
            raise RuntimeError(f"compiler exited with status {proc.returncode}")
        if not tmp_target.exists():
            raise RuntimeError(f"compiler did not create {tmp_target}")
        _replace_target(tmp_target, target)
    finally:
        if tmp_target.exists():
            try:
                tmp_target.unlink()
            except OSError:
                pass


def _smoke_import():
    proc = subprocess.run(
        [sys.executable, "-c", SMOKE_CODE], cwd=str(ROOT),
        capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        raise RuntimeError("the built extension failed its import smoke test")
    print(proc.stdout.strip())


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Build the optional CPython C-extension DEF parser in place.")
    ap.add_argument(
        "--cc", default=os.environ.get("DEF_C_CC"),
        help="optional Unix-style C compiler command (e.g. 'gcc' or "
             "'zig cc -target x86_64-windows-gnu'); default uses setuptools/distutils")
    args = ap.parse_args(argv)
    try:
        includes = _check_source_and_headers()
        target = _target_path()
        if args.cc:
            print(f"building {MODULE_NAME} with direct compiler: {args.cc}", flush=True)
            _build_with_cc(args.cc, target, includes)
        else:
            print(f"building {MODULE_NAME} with setuptools/distutils build_ext", flush=True)
            _build_with_distutils(target, includes)
        if not target.exists():
            raise RuntimeError(f"extension was not written to {target}")
        print(f"built: {target}")
        _smoke_import()
        return 0
    except SystemExit:
        raise
    except _TargetWriteError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        print("hint: install a C compiler for this platform and ensure the Python "
              "headers are present, or pass --cc for a portable gcc/clang/zig driver.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
