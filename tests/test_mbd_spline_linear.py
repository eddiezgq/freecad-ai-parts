"""样条（mbd-model/1 splines）：折线 method linear 原来建不起来（scipy 的一次样条求不了二阶导数），0.7.6 导入曲线时查出并修好；
SPLINE(名, time) 的节点进变步长积分的必经点。

标准题：力矩按折线 (0, 0)、(0.1, 2)、(0.3, 2)、(0.4, 0)、(1, 0) mN·m 加在绕 x 轴转动的零件上（I = 0.001 kg·m²），
曲线面积 0.6 mN·m·s，末速度 ω = 0.6 rad/s；折线的值、一阶导数对手算，二阶导数为 0。
"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.mbd.dae import expr as X
from analysis.mbd.dae import run as R
from tests.test_mbd_dae import box, model, rev

PTS = ([0, 0.1, 0.3, 0.4, 1], [0, 0.002, 0.002, 0, 0])


def test_linear_spline_values_and_derivatives():
    s = X.Spline(*PTS, method="linear")
    assert s.jet(X.Jet(0.05, 1.0, 0.0)).v == pytest.approx(0.001)
    j = s.jet(X.Jet(0.35, 1.0, 0.0))
    assert (j.v, j.d, j.dd) == pytest.approx((0.001, -0.02, 0.0))


def test_spline_of_time_knots_are_time_breaks():
    e = X.compile_expr("SPLINE(p, time)", splines={"p": X.Spline(*PTS, method="linear")})
    assert sorted({a for a, _ in e.time_breaks()}) == PTS[0]


def test_torque_impulse_from_linear_spline():
    md = model([box("s", 2.0, (0, 0, 0), iz=0.01, ix=0.001)], [rev("A", "ground", "s", (0, 0, 0), (1, 0, 0))],
               forces=[{"id": "T", "type": "torque", "body": "s", "frame": "ground", "tx_n_m": "SPLINE(pulse, time)",
                        "ty_n_m": 0, "tz_n_m": 0}],
               analysis_={"type": "dynamic", "end_time_s": 1, "output_steps": 100})
    md["splines"] = [{"id": "pulse", "x": PTS[0], "y": PTS[1], "method": "linear"}]
    d, _ = R.run_model(md)
    w = np.radians(np.array(d["bodies"]["s"]["w_deg_s"])[:, 0])
    assert abs(w[-1] - 0.6) < 1e-6 * 0.6
