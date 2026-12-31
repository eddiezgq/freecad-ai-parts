"""安装包里有两份 CalculiX 时，不开界面也要拿过了接触自检的那份（细则-F24；修之前拿到的是 PATH 里算错接触的那份）"""

import os

from analysis.common import solvers


def _touch(p):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("")
    p.chmod(0o755)
    return str(p)


def test_bundled_contact_safe_ccx_comes_before_path(tmp_path, monkeypatch):
    exe = "ccx.exe" if os.name == "nt" else "ccx"
    bad, good = _touch(tmp_path / "Library/bin" / exe), _touch(tmp_path / "Library/ccx" / exe)
    monkeypatch.delenv("FAP_CCX", raising=False)
    monkeypatch.setattr(solvers, "_freecad_ccx", lambda: None)
    monkeypatch.setattr(solvers.sys, "executable", str(tmp_path / "python"))
    monkeypatch.setattr(solvers.shutil, "which", lambda _n: bad)
    assert solvers.find_ccx() == good
    os.remove(good)
    assert solvers.find_ccx() == bad
    monkeypatch.setenv("FAP_CCX", bad)
    _touch(tmp_path / "Library/ccx" / exe)
    assert solvers.find_ccx() == bad                              # 人指定的照旧最优先
