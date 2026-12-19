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
