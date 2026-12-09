"""函数里的 IF（wenquest-cad 细则-0.7.6 第九节第 3 项，对标 Adams 1.15 函数编辑器）。

标准题（手算）：
- IF(x, a, b, c)：x < 0 取 a、x = 0 取 b、x > 0 取 c，值和对时间的一、二阶导数都取那一支；Adams 写法 IF(x: a, b, c) 一样；
- 开关力：2 kg 滑块沿移动副，0.503 s 之前受 10 N、之后 0：x = ½(F/m)t²（t ≤ t*），之后匀速 v = (F/m)t*；
- 条件是 time 的一次式时，换支时刻 t* 进变步长积分的必经点。
"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.mbd.dae import expr as X
from analysis.mbd.dae import run as R
from tests.test_mbd_dae import box, model


@pytest.mark.parametrize("src", ["IF(time - 0.5, 2*time, 7, time^2)", "if(time-0.5: 2*time, 7, time^2)"])
def test_if_picks_branch_by_sign_with_its_derivatives(src):
    f = X.compile_expr(src)
    assert f.jet(0.2) == pytest.approx((0.4, 2.0, 0.0))
    assert f.jet(0.5) == pytest.approx((7.0, 0.0, 0.0))
    assert f.jet(0.8) == pytest.approx((0.64, 1.6, 2.0))


@pytest.mark.parametrize("bad", ["IF(time, 1, 2)", "IF(time 1, 2, 3)", "IF(time; 1, 2, 3)", "IF(time, 1, 2, 3, 4)"])
def test_if_rejects_bad_forms(bad):
    with pytest.raises(X.ExprError):
        X.compile_expr(bad)(0.1)


def test_if_switch_time_is_a_time_break():
    assert X.compile_expr("IF(2*time - 1.006, 10, 10, 0)").time_breaks() == [(0.503, 0.503)]
    assert X.compile_expr("IF(sin(time), 1, 0, 2)").time_breaks() == []          # 不是一次式：不猜


def test_if_with_measure_variable():
    f = X.compile_expr("IF(gap - 5, -200, 0, 0)", variables=("gap",))
    assert f(0.0, {"gap": 3.0}) == -200.0
    assert f(0.0, {"gap": 7.0}) == 0.0


def test_switched_force_matches_hand_solution():
    ts, F, m = 0.503, 10.0, 2.0
    md = model([box("s", m, (0, 0, 0))],
               [{"id": "P", "type": "translational", "body_i": "ground", "body_j": "s", "point_mm": [0, 0, 0], "axis": [1, 0, 0]}],
               forces=[{"id": "F", "type": "force", "body": "s", "point_mm": [0, 0, 0], "fx_n": f"IF(time - {ts}, {F}, {F}, 0)",
                        "fy_n": 0, "fz_n": 0}],
               analysis_={"type": "dynamic", "end_time_s": 1, "output_steps": 100})
    d, _ = R.run_model(md)
    t = np.array(d["times_s"])
    x = np.array(d["bodies"]["s"]["cm_mm"])[:, 0] / 1000
    a = F / m
    hand = np.where(t <= ts, 0.5 * a * t ** 2, 0.5 * a * ts ** 2 + a * ts * (t - ts))
    assert np.max(np.abs(x - hand)) < 1e-6
