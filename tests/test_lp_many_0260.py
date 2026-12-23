"""ADR-0260 S5 第七步提速：同一组约束多个目标共用第一阶段，结果与逐个求逐位相同。"""

from __future__ import annotations

import random

from engine.workholding import lp


def test_maximize_many_matches_maximize_bit_for_bit():
    rnd = random.Random(1)
    for _ in range(200):
        n, m = rnd.randint(4, 40), rnd.randint(2, 8)
        a = [[rnd.uniform(-1, 1) for _ in range(n)] for _ in range(m)]
        x0 = [rnd.uniform(0, 1) for _ in range(n)]
        b = [sum(p * q for p, q in zip(r, x0, strict=True)) for r in a]
        cs = [[rnd.uniform(-1, 1) for _ in range(n)] for _ in range(4)]
        for c, got in zip(cs, lp.maximize_many(cs, a, b), strict=True):
            one = lp.maximize(c, a, b)
            assert (got.status, got.x, got.value) == (one.status, one.x, one.value)


def test_maximize_many_infeasible_and_empty():
    a, b = [[1.0, 1.0]], [-1.0]                       # x ≥ 0 时 x1 + x2 = −1 无解
    assert [r.status for r in lp.maximize_many([[1.0, 0.0], [0.0, 1.0]], a, b)] == ["infeasible"] * 2
    assert lp.maximize_many([], a, b) == []


def test_tie_break_slack_is_not_an_error():
    """ADR-0260 S7：比值差在平手容差里、选了编号小的那行时，另一行右端项变成 −差值 × 系数，不当数值错误（两套实现都是）；
    差得超过平手容差的照旧按真正最小的比值选"""
    from engine.workholding import lp
    # 两行约束 x0 + s0 = 1 + 9e-10，50·x0 + s1 = 50：比值差 9e-10（平手），选第一行后第二行右端项 = −4.5e-8
    for simplex, table in ((lp._simplex, lambda r: [list(v) for v in r]), (lp._simplex_np, lambda r: lp._np.array(r, dtype=float))):
        t = table([[1.0, 0.0, 1.0, 0.0, 1.0 + 9e-10], [50.0, 1.0, 0.0, 1.0, 50.0]])
        assert simplex(t, [2, 3], [1.0, 0.1, 0.0, 0.0], 4) == "optimal"


def test_tie_slack_carries_from_phase_one_to_phase_two():
    """第一阶段平手留下的负右端项，第二阶段照样认得（审查意见）；三个入口都是"""
    from engine.workholding import lp
    for k in (50.0, 5000.0):
        args = [0.0, 0.0, 0.0, 1.0], [[1.0, 0.0, 1.0, 0.0], [1.0, 1.0 / k, 0.0, 1.0 / k]], [1.0 + 9e-10, 1.0]
        for r in (lp._maximize_np(*args), lp._maximize_py(*args), lp.maximize_many([args[0]], *args[1:])[0]):
            assert r.status == "optimal" and abs(r.value - k) < 1e-4 * k


def test_really_negative_rhs_still_raises():
    import pytest

    from engine.workholding import lp
    with pytest.raises(RuntimeError, match="不是舍入误差"):
        lp._simplex([[1.0, 1.0, -1e-6]], [1], [1.0, 0.0], 2)
    with pytest.raises(RuntimeError, match="不是舍入误差"):
        lp._simplex_np(lp._np.array([[1.0, 1.0, -1e-6]]), [1], [1.0, 0.0], 2)
