"""ADR-0218 S5 配库优化：零件族最少要备哪些元件、各几件。

验收（ADR-0218 第 S5 条）：
- 零件族：5 个自建零件（tests/test_fixture_assemble.py 的 PARTS）加机壳下件工序 10（公开库真实件那套）；
- 基线：各工序默认方案的元件清单逐型号取最大值（贪心）；优化结果件数不多于基线；
- 求解器报最优，或写明上下界差；
- 第 5 节的小例子（工序 A 用压板 3 件、工序 B 用 2 件：不同时装备 3 件，同时装备 5 件）写成测试。
另：选法与工序、方案的先后无关（打乱后要备的件数不变）。
"""

import random
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import stocking as S
from tests import test_fixture_assemble as T

ROOT = Path(__file__).resolve().parent.parent


def _fixed(name, *boms):
    """方案固定的工序（不调搜索）：库存够就给第一个能用的方案"""
    def solve(st):
        for b in boms:
            if all(st.get(t, 0) >= n for t, n in b.items()):
                return dict(b)
        return None
    return S.Op(name, solve, {t: 99 for b in boms for t in b})


def test_small_example_3_or_5():
    """第 5 节：工序 A 用压板 3 件、工序 B 用 2 件；不同时装 → 备 3 件，同时装 → 备 5 件"""
    ops = [_fixed("A", {"clamp": 3}), _fixed("B", {"clamp": 2})]
    assert S.plan(ops).need == {"clamp": 3}
    assert S.plan(ops, groups=[["A", "B"]]).need == {"clamp": 5}
    p = S.plan(ops, groups=[["A", "B"]], held={"clamp": 4})
    assert p.buy == {"clamp": 1} and p.status == "optimal"


def test_shared_choice_beats_greedy():
    """各工序默认方案用不同的件，贪心逐型号取最大要 2 + 2；两道都换成同一种件只要 2"""
    ops = [_fixed("A", {"x": 2}, {"y": 2}), _fixed("B", {"y": 2}, {"x": 2})]
    p = S.plan(ops)
    assert p.baseline == {"x": 2, "y": 2} and p.baseline_total == 4
    assert p.total == 2 and len(p.need) == 1
    assert any("价格缺" in n for n in p.notes)


def test_price_when_known():
    """价格全有时按新买的代价最少：x 贵、y 便宜，选 y"""
    ops = [_fixed("A", {"x": 2}, {"y": 3})]
    p = S.plan(ops, price={"x": 100.0, "y": 10.0})
    assert p.need == {"y": 3} and p.cost == 30.0
    assert not any("价格缺" in n for n in p.notes)


def test_held_stock_is_free():
    """已有 x 2 件：选 x 不用买；总件数比基线（y 1 件）多，但按目标（新买代价优先）不差，不报异常"""
    ops = [_fixed("A", {"y": 1}, {"x": 2})]
    p = S.plan(ops, held={"x": 2})
    assert p.need == {"x": 2} and p.buy == {}
    assert p.total == 2 and p.baseline_total == 1
    assert not any("异常" in n for n in p.notes)


def test_partial_price_falls_back_to_pieces():
    """只有一部分元件有价：判不了代价，按件数优化，cost 不给"""
    ops = [_fixed("A", {"x": 2}, {"y": 3})]
    p = S.plan(ops, price={"x": 100.0})
    assert p.need == {"x": 2} and p.cost is None
    assert any("价格缺" in n and "y" in n for n in p.notes)


def test_bad_inputs_rejected():
    ops = [_fixed("A", {"x": 1}), _fixed("B", {"x": 1})]
    with pytest.raises(ValueError, match="工序名重复"):
        S.plan([*ops, _fixed("A", {"y": 1})])
    with pytest.raises(ValueError, match="不认识的工序"):
        S.plan(ops, groups=[["A", "C"]])
    with pytest.raises(ValueError, match="价格不对"):
        S.plan(ops, price={"x": -1.0})


def test_groups_dedup_and_overlap():
    """组内重复的工序只算一次；一道工序在两个组里：各组相加后取最大"""
    ops = [_fixed("A", {"x": 2}), _fixed("B", {"x": 1}), _fixed("C", {"x": 3})]
    assert S.plan(ops, groups=[["A", "A"]]).need == {"x": 3}          # C 单独 3 件最多
    p = S.plan(ops, groups=[["A", "B"], ["A", "C"]])                   # A+B = 3，A+C = 5
    assert p.need == {"x": 5}
    assert S.need_of({"A": {"x": 2}, "B": {"x": 1}, "C": {"x": 3}}, [["A", "B"], ["A", "C"]]) == {"x": 5}


def test_shared_option_found_by_dropping_one_type():
    """B 的默认方案不用 x；去掉默认方案里的一种（y 或 w）后，B 改用 A 也在用的 x，两道工序共用 2 件"""
    def a(st):
        if st.get("x", 0) >= 2:
            return {"x": 2}
        if st.get("z", 0) >= 2:
            return {"z": 2}
        return None

    def b(st):
        if st.get("y", 0) >= 2 and st.get("w", 0) >= 1:
            return {"y": 2, "w": 1}
        if st.get("x", 0) >= 2:
            return {"x": 2}
        return None
    ops = [S.Op("A", a, {"x": 9, "z": 9}), S.Op("B", b, {"x": 9, "y": 9, "w": 9})]
    first = {n: S.options(o) for n, o in zip("AB", ops)}
    assert first["B"][0] == {"y": 2, "w": 1} and {"x": 2} in first["B"]
    p = S.plan(ops)
    assert p.need == {"x": 2} and p.total == 2


def test_keeps_previous_round_when_a_later_round_fails(monkeypatch):
    """后一轮在上限内没解出来：保留上一轮的解，写明"""
    calls = []
    real = S._choose

    def flaky(*a, **k):
        calls.append(1)
        return real(*a, **k) if len(calls) == 1 else ("unknown", {}, {}, "模拟超时")
    monkeypatch.setattr(S, "_choose", flaky)

    def grow(st):                                       # 限在已备的件里时给出一个新（更差的）方案，逼出第二轮
        x = st.get("x", 0)
        return {"x": 1} if x >= 5 else ({"y": 2} if x == 0 else {"x": 1, "z": 1})
    ops = [S.Op("A", grow, {"x": 9, "y": 9})]
    p = S.plan(ops)
    assert len(calls) == 2 and p.status == "optimal" and p.need == {"x": 1}
    assert any("用的是上一轮的解" in n for n in p.notes)


def test_infeasible_op_is_named():
    ops = [_fixed("A", {"x": 1}), S.Op("B", lambda st: None, {})]
    p = S.plan(ops)
    assert p.status == "infeasible" and "B" in p.notes[0]


@pytest.mark.parametrize("kw", [{}, {"price": {"x": 3.0, "y": 2.0, "z": 0.5}}, {"held": {"y": 2}}])
def test_enumeration_fallback_matches_solver(monkeypatch, kw):
    """没装 OR-Tools 时穷举：need、buy、cost 与求解器相同（有价格、有已有件各一次）"""
    pytest.importorskip("ortools")
    ops = [_fixed("A", {"x": 2}, {"y": 2}), _fixed("B", {"y": 2}, {"x": 2}), _fixed("C", {"x": 1, "z": 1}, {"y": 3})]
    want = S.plan(ops, **kw)
    for m in ("ortools", "ortools.sat", "ortools.sat.python", "ortools.sat.python.cp_model"):
        monkeypatch.setitem(sys.modules, m, None)
    p = S.plan(ops, **kw)
    assert p.status == "optimal"
    assert (p.need, p.buy, p.cost) == (want.need, want.buy, want.cost)


def _part_op(name, make):
    prob = make()

    def solve(st):
        a = A.search(T.PLATES, replace(prob, stock=dict(st)))
        return dict(a.bom) if a.status == "ok" else None
    return S.Op(name, solve, dict(prob.stock))


def _op10_op():
    from engine.fixture import realpart as R
    from tools.fixture_m1 import run_job as J
    _, geom, setup, feats, rj = J.load(ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10.json")
    rp, rc = J.real_library()

    def solve(st):
        a = R.run(geom, setup, feats, rj, rp, dict(st), rc, candidates={}).assembly
        return dict(a.bom) if a is not None and a.status == "ok" else None
    return S.Op("机壳下件工序 10", solve, {k: J.REAL_STOCK for k in rc})


@pytest.fixture(scope="module")
def family():
    pytest.importorskip("ortools")
    ops = [_part_op(n, f) for n, f in T.PARTS.items()] + [_op10_op()]
    return ops, S.plan(ops)


def test_family_not_more_than_greedy_and_optimal(family):
    """零件族 6 道工序：优化结果件数不多于基线，求解器证明了最优（在候选方案集里）"""
    ops, p = family
    assert p.status == "optimal" and not p.gap
    assert p.total <= p.baseline_total
    assert p.total < p.baseline_total                     # 这个零件族确有可省的（各工序的侧面元件能统一）
    assert any("求解器证明了最优" in n for n in p.notes)
    for op in ops:                                       # 每道工序选的方案都在它的方案集里，而且用备的件拼得出
        b = p.pick[op.name]
        assert b in p.options[op.name]
        assert all(p.need.get(t, 0) >= n for t, n in b.items())
    print(f"零件族：基线 {p.baseline_total} 件，优化 {p.total} 件；各工序方案数 "
          + "、".join(f"{k} {len(v)}" for k, v in p.options.items()))


def test_family_picks_assemble_with_the_stocked_parts(family):
    """独立核对：每道工序只用备好的件（件数上限 = 要备的件数）重新拼一次，拼得出"""
    ops, p = family
    for op in ops:
        st = {t: min(op.stock.get(t, 0), p.need.get(t, 0)) for t in op.stock}
        assert op.solve(st) is not None, op.name


def test_order_independence(family):
    """工序先后打乱，要备的总件数不变"""
    ops, _ = family
    small = ops[:5]                                     # 工序 10 单跑较慢，打乱只用 5 个自建零件
    want = S.plan(small).total
    for seed in range(2):
        o = list(small)
        random.Random(seed).shuffle(o)
        assert S.plan(o).total == want
