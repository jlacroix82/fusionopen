import os
import sys

import pytest

from fusionopen import exe


@pytest.mark.skipif(os.name != "nt", reason="WindowsApps folders only exist on Windows")
def test_which_skips_packaged_app_folders(tmp_path, monkeypatch):
    pf = tmp_path / "Program Files"
    packaged = pf / "WindowsApps" / "Some.App_1.0_arm64__x" / "tools"
    normal = tmp_path / "bin"
    for d in (packaged, normal):
        d.mkdir(parents=True)
        (d / "tool.exe").write_bytes(b"")
    monkeypatch.setenv("ProgramW6432", str(pf))
    monkeypatch.setenv("PATH", os.pathsep.join([str(packaged), str(normal)]))
    monkeypatch.setenv("PATHEXT", ".EXE")
    assert os.path.normcase(exe.which("tool")) == os.path.normcase(str(normal / "tool.exe"))


def test_which_finds_python():
    found = exe.which(os.path.basename(sys.executable).split(".")[0])
    assert found is None or os.path.exists(found)
