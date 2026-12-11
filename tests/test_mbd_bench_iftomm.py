"""IFToMM 多体基准库两题（对标表 6.2，wenquest-cad 细则-0.7.6 第十三节 6）：对库里公开的参考解"""

import pytest

from analysis.mbd.benchmarks import iftomm as B
from analysis.mbd.dae.run import run_model


def test_bricard_overconstrained_moves_and_matches_reference():
    m = B.bricard()
    d, msgs = run_model(m)
    assert d["dof"] == 1                                             # 按公式 0，实际 1：冗余约束删掉了
    assert any("冗余" in x for x in msgs)
    c = B.bricard_compare(d, m)
    assert max(v["err_m"] for v in c.values()) < 1e-5, c             # 参考解之间互差 ~1e-4 m
    assert d["verification"] and all(v["status"] != "fail" for v in d["verification"])


def test_double_four_bar_through_singular_positions():
    m = B.double_four_bar()
    d, _ = run_model(m)
    c = B.double_four_bar_compare(d, m)
    assert max(v["err_m"] for v in c.values()) < 1e-6, c
    assert c[10]["got"] == pytest.approx(0.328458370408902, abs=1e-6)
