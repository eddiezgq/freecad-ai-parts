"""ADR-0243：HHT 的功能平衡核查——功率 Q·q̇ − λᵀν 在每个接受步上累加（与积分器同一状态），不再按输出点积分；α < 0 时也判，
数值耗散单独列出。算例：钢棒分成 20 段、梁元件相连、一端铰在地上下摆（很硬的梁链），只输出 5 个点。不联网、不调用 LLM。"""

from __future__ import annotations

import pytest

from analysis.mbd.dae.run import run_model
from tests.test_mbd_hht_jac import beam_chain

pytest.importorskip("scipy")


def _ev(alpha, steps=5):
    m = beam_chain(20, end=0.05, steps=steps)
    m["analysis"]["hht_alpha"] = alpha
    d, _ = run_model(m)
    return next(v for v in d["verification"] if v["key"] == "energy_drift")


def test_sparse_output_beam_chain_trapezoid_alpha_zero():
    ev = _ev(0.0)
    assert ev["status"] == "pass" and ev["work_method"] == "按积分步累加"
    assert ev["value"] < 1e-5                       # 按输出点积分时 50 段、10 点为 6.8e-4（限值 1e-3）
    assert ev["kinetic_change_j"] > 0


def test_negative_alpha_is_judged_and_dissipation_reported():
    ev = _ev(-0.1)
    assert ev["status"] == "pass" and ev["value"] < 1e-4    # 原来 α < 0 直接判 unknown
    assert "numerical_dissipation_j" in ev
    assert abs(ev["numerical_dissipation_j"]) < 1e-3 * ev["kinetic_change_j"]
