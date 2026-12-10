"""ADR-0218 S4 约束求解选柱：与原来的分支限界逐条比对。

口径（ADR-0218 第 4 节）：可行性一致；件数不多于分支限界；并列最优时元件清单不要求相同。规模：给出耗时对比。
输入：5 个自建零件（tests/test_fixture_assemble.py 的 PARTS）、台阶板两种、机壳下件工序 10 四套库。
无解例要给出互相冲突的功能点。
"""

import time
from dataclasses import replace

import pytest

from engine.fixture import assemble as A
from engine.fixture import cpsat
from tests import test_fixture_assemble as T

pytestmark = pytest.mark.skipif(not cpsat.available(), reason="没装 OR-Tools（pip install ortools）")


def _both(plates, prob):
    t0 = time.perf_counter()
    a = A.search(plates, prob)
    t1 = time.perf_counter()
    b = A.search(plates, replace(prob, solver="cpsat"))
    t2 = time.perf_counter()
    return a, b, t1 - t0, t2 - t1


CASES = {**{k: (T.PLATES, f) for k, f in T.PARTS.items()},
         "stepped-adjustable": (T.PLATES, lambda: T.stepped_plate(True)),
         "stepped-rigid": (T.PLATES, lambda: T.stepped_plate(False))}


@pytest.mark.parametrize("name", list(CASES))
def test_same_feasibility_and_not_more_pieces(name):
    plates, make = CASES[name]
    prob = make()
    a, b, ta, tb = _both(plates, prob)
    assert (a.status == "ok") <= (b.status == "ok"), (a.stuck, b.stuck)       # 分支限界拼得出的，约束求解也要拼得出
    if b.status == "ok":
        T.verify(b, prob)                                   # 同一套独立核对：点位、叠法、库存
    if a.status == "ok":
        assert sum(b.bom.values()) <= sum(a.bom.values())
        sa = A._spread(a.columns)
        assert A._spread(b.columns) >= sa - 1e-6            # 压紧点最小间距不比分支限界小
    print(f"{name}: 分支限界 {ta:.2f} s，约束求解 {tb:.2f} s")


def test_infeasible_gives_core():
    """两个侧面点都只能用同一个孔上的挡块（库存 1 件）：无解，冲突的两点都报出来"""
    from engine.fixture.cpsat import select

    class C:
        def __init__(self, n):
            self.count, self.n = 1, n
    c1, c2 = C("a"), C("b")
    r = select([("P1", [c1], 1), ("P2", [c2], 1), ("P3", [C("c")], 1)],
               clash=lambda x, y: {x.n, y.n} == {"a", "b"}, counts=lambda c: {"stop": 1}, stock={"stop": 3})
    assert r.status == "infeasible" and r.core == ["P1", "P2"]


def test_stock_limits_and_minimum():
    from engine.fixture.cpsat import select

    class C:
        def __init__(self, n, cnt, comp):
            self.n, self.count, self.comp = n, cnt, comp
    big, small, other = C("big", 3, "x"), C("small", 1, "x"), C("other", 2, "y")
    r = select([("P1", [big, small], 1), ("P2", [small, other], 1)], clash=lambda a, b: False,
               counts=lambda c: {c.comp: c.count}, stock={"x": 1, "y": 5})
    assert r.status == "optimal" and r.count == 3                       # 库存 x 只有 1：P1 选 small，P2 只能选 other
    assert {c.n for c in r.cols} == {"small", "other"}


@pytest.mark.parametrize("key", ["real", "test"])
def test_op10_same_result(key):
    """机壳下件工序 10：公开库真实件那套（定位 + 侧压 10 件）、测试件那套（只拼定位 7 件），两种选柱结果相同"""
    from pathlib import Path

    from engine.fixture import realpart as R
    from tools.fixture_m1 import run_job as J
    root = Path(__file__).resolve().parent.parent
    job, geom, setup, feats, rj = J.load(root / "examples" / "fixtures" / "m1" / "wqls_l_op10.json")
    rp, rc = J.real_library()
    if key == "real":
        plates, comps, stock = rp, rc, {k: J.REAL_STOCK for k in rc}
    else:
        _, stock, comps, _ = J.D.load_stock(root / job["libraries"]["test"]["stock"])
        plates = rp
    out = []
    for sv in ("bnb", "cpsat"):
        a = R.run(geom, setup, feats, rj, plates, stock, comps, candidates={}, solver=sv).assembly
        out.append((a.status, sum(a.bom.values()), sum(1 for c in a.columns if c.press is not None)))
    assert out[0][0] != "ok" or out[1][0] == "ok"
    assert out[1][1] <= out[0][1] and out[1][2] >= out[0][2]
