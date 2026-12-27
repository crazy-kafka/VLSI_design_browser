"""Deployment/launch checks for the optional C DEF parser extension."""
import pytest

import deploy_def_c_ext as deploy
from vlsi_viewer.parsers.DEF import cparser


def test_protocol_version_matches_loaded_extension():
    if not cparser.is_available():
        pytest.skip("C DEF parser extension is not built")
    ext = cparser._extension()
    assert deploy.PROTOCOL_VERSION == cparser._PROTOCOL_VERSION == ext.protocol_version == "2"
    assert "CDefParser" in deploy.SMOKE_CODE and "backend_used" in deploy.SMOKE_CODE


def test_replace_target_reports_loaded_artifact_clearly(tmp_path, monkeypatch):
    source = tmp_path / "built.pyd"
    source.write_bytes(b"built")
    target = tmp_path / "pkg" / "mod.pyd"
    target.parent.mkdir()
    target.write_bytes(b"old")

    def locked(*args, **kwargs):
        raise PermissionError("file is in use")

    monkeypatch.setattr(deploy.os, "replace", locked)
    with pytest.raises(deploy._TargetWriteError, match="Close any running viewer"):
        deploy._replace_target(source, target)
    assert not target.with_name(target.name + ".tmp").exists()


def test_smoke_code_checks_protocol_and_real_launch():
    code = deploy.SMOKE_CODE
    assert f"protocol_version', None) == {deploy.PROTOCOL_VERSION!r}" in code
    assert "text.splitlines(True)" in code
    assert "p.backend_used == 'c'" in code


def test_split_cc_command_preserves_windows_paths():
    assert deploy._split_cc_command(
        r"C:\tools\zig\zig.exe cc -target x86_64-windows-gnu", windows=True
    ) == [r"C:\tools\zig\zig.exe", "cc", "-target", "x86_64-windows-gnu"]
    assert deploy._split_cc_command(
        r'"C:\Program Files\zig\zig.exe" cc', windows=True
    ) == [r"C:\Program Files\zig\zig.exe", "cc"]
    assert deploy._split_cc_command("gcc -O2", windows=False) == ["gcc", "-O2"]
