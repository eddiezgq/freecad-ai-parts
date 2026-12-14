"""细则-F3 第二节第 2 条：求解时限、界面里不设时限、“停止”、进度回调、免费版单元上限（用假的求解器脚本，不调 CalculiX）"""

import os
import stat
import sys
import threading
import time

import pytest

from analysis.fea import solve as S

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="假求解器是 sh 脚本")


@pytest.fixture
def fake_ccx(tmp_path, monkeypatch):
    p = tmp_path / "ccx"
    p.write_text('#!/bin/sh\necho "start"\nsleep "$FAKE_CCX_SLEEP"\necho "Job finished"\n')
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    work = tmp_path / "w"
    work.mkdir()
    S.CANCEL.clear()
    yield str(p), str(work), monkeypatch
    S.CANCEL.clear()
    S.set_progress(None)


def test_finishes_and_returns_output(fake_ccx):
    ccx, work, mp = fake_ccx
    mp.setenv("FAKE_CCX_SLEEP", "0")
    r = S._ccx(ccx, work, 10)
    assert r.returncode == 0 and "Job finished" in r.stdout and r.stderr == ""


def test_time_limit_raises_toobig(fake_ccx):
    ccx, work, mp = fake_ccx
    mp.setenv("FAKE_CCX_SLEEP", "30")
    t = time.monotonic()
    with pytest.raises(S.TooBig, match="超过 1 秒"):
        S._ccx(ccx, work, 1)
    assert time.monotonic() - t < 10


def test_interactive_has_no_time_limit(fake_ccx):
    ccx, work, mp = fake_ccx
    mp.setenv("FAKE_CCX_SLEEP", "2")
    with S.interactive():
        r = S._ccx(ccx, work, 1)
    assert r.returncode == 0
    with pytest.raises(S.TooBig):          # 出了 with 恢复时限
        S._ccx(ccx, work, 1)


def test_cancel_stops_and_is_not_a_solver_failure(fake_ccx):
    ccx, work, mp = fake_ccx
    mp.setenv("FAKE_CCX_SLEEP", "30")
    threading.Timer(0.5, S.CANCEL.set).start()
    t = time.monotonic()
    with pytest.raises(S.Cancelled) as ei:
        S._ccx(ccx, work, 0)
    assert time.monotonic() - t < 10
    assert not isinstance(ei.value, (RuntimeError, ValueError))   # 流程里按“求解失败”接的地方不会吞掉


def test_progress_reports_stage_and_seconds(fake_ccx):
    ccx, work, mp = fake_ccx
    mp.setenv("FAKE_CCX_SLEEP", "2")
    got = []
    S.set_progress(lambda text, sec: got.append((text, sec)))
    S.stage("网格收敛核查：第 2/3 层（在最大应力处加密）")
    try:
        S._ccx(ccx, work, 10)
    finally:
        S.stage(None)
    assert got[0] == ("网格收敛核查：第 2/3 层（在最大应力处加密）", None)
    assert any(t.startswith("网格收敛核查") and s and s >= 1 for t, s in got[1:])


def test_no_element_cap_in_solver_free_edition_keeps_200k(monkeypatch):
    from assist import fea_edition

    assert S.MAX_ELEMENTS is None
    monkeypatch.setenv("FAP_EDITION", "full")
    assert fea_edition.element_cap() is None
    monkeypatch.setenv("FAP_EDITION", "fea")
    monkeypatch.setattr(fea_edition, "pro_allowed", lambda: False)
    assert fea_edition.element_cap() == 200000
    assert os.environ["FAP_EDITION"] == "fea"


def test_crash_codes():
    """Windows 安装包 CalculiX 2.22 大模型直接法崩溃退出码 0xC0000005（12-12 标定）；正常报错（*ERROR）不算崩溃"""
    import subprocess

    def r(rc, out=""):
        return subprocess.CompletedProcess(["ccx"], rc, stdout=out, stderr="")

    assert S._crashed(r(3221225477))
    assert S._crashed(r(-9))
    assert not S._crashed(r(201, "*ERROR in linstatic: the PASTIX library is not linked"))
    assert not S._crashed(r(0))
