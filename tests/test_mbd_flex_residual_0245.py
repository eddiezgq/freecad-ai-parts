"""ADR-0245（问渠 CAD 细则-0.7.6 第十七节）：柔性零件模态阻尼比全为 0 时提示残余振动。不联网、不调用 LLM。

标准题：铝悬臂梁 500 mm × 10 mm × 10 mm，t = 0 时从未变形状态突加自重，之后绕静挠度自由振动，
频率（整机线性化得到，不是柔性零件自由–自由的模态频率）应为悬臂第一阶 f₁ = 1.8751²·√(EI/(ρAL⁴)) / 2π（Blevins）。无阻尼时振动不衰减，要提示并报出 f₁；
阻尼比 0.1 时末段已衰减到几乎没有，不提示。
"""

from __future__ import annotations

import math

import pytest

from analysis.mbd.dae import run as R
from tests.test_mbd_flex import G, c_beam, model, pin, rod
from tests.verification import record

L, D = 500.0, 10.0
F1 = 1.875104 ** 2 * c_beam(L, D) / (2 * math.pi)


def _run(**flex_kw):
    return R.run_model(model([{"id": "rod", "flex": rod(L=L, d=D, fim=10, **flex_kw)}],
                             [pin(typ="fixed")],
                             {"type": "dynamic", "end_time_s": 0.4, "output_steps": 400},
                             gravity=(0, 0, -G * 1000)))


def test_undamped_cantilever_reports_residual_vibration_at_first_bending_frequency():
    data, msgs = _run()
    r = data["flex"]["rod"]["residual_vibration"]
    record(("无阻尼悬臂梁残余振动频率", "residual vibration frequency of an undamped cantilever"),
           r["frequency_hz"], F1, tol=1e-2, unit="Hz", formula="1.8751²√(EI/ρAL⁴)/2π")
    assert r["fit_frequency_hz"] == pytest.approx(F1, rel=3e-2)   # 末段拟合的正弦确实在这个频率附近
    assert r["frequency_hz"] == pytest.approx(F1, rel=1e-2)
    assert r["share"] > R.RESIDUAL_SHARE
    assert any("没有阻尼" in str(m) and "rod" in str(m) for m in msgs)


def test_damped_cantilever_gives_no_residual_hint():
    data, msgs = _run(damping_ratio=0.1)
    assert "residual_vibration" not in data["flex"]["rod"]          # 有阻尼不查
    assert not any("没有阻尼" in str(m) for m in msgs)
