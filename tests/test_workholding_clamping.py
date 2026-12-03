"""F3 夹紧平衡（ADR-0164 第 3b 节）：教材式标准题，答案是手算的；线性规划与 scipy 对照（装了 scipy 时）。
不联网、不需要 FreeCAD。零件是 100 × 60 × 40 的方块，占 [0, 100] × [0, 60] × [0, 40]（mm）。"""

from __future__ import annotations

import math
import random

import pytest

from engine.result import FAIL, PASS, UNKNOWN
from engine.workholding import cutting
from engine.workholding.clamping import (
    Clamp,
    Friction,
    Load,
    LoadCase,
    Support,
    check_clamping,
    gravity,
)
from engine.workholding.contacts import Contact
from engine.workholding.lp import maximize

C = Contact.make
MU = Friction(0.2, "测试用")
FREE = Friction(0.0, "测试用：按无摩擦")


def bottom(f=MU, pts=((20, 10), (80, 10), (50, 50))):
    return [Support(C(f"A{i}", (x, y, 0), (0, 0, 1)), f) for i, (x, y) in enumerate(pts, 1)]


def top_clamp(q=1000.0, f=MU, at=(50, 30, 40)):
    return [Clamp(C("Q", at, (0, 0, -1)), q, f, "测试用")]


def case(*loads):
    return [LoadCase("工况", tuple(loads))]


def test_friction_alone_holds_a_side_force():
    """只靠摩擦：能承受的横向力 = μ(Q + W) + μ_c·Q = 0.2 × 1000 + 0.2 × 1000 = 400 N；加 200 N，s* = 2"""
    r = check_clamping(bottom(), top_clamp(), case(Load("横向力", (200, 0, 0), (50, 30, 20))))
    assert r.status == PASS and r.s_star == pytest.approx(2.0, rel=1e-6)


def test_weight_adds_friction():
    """加上 10 kg 自重：μ(Q + W) + μ_c·Q = 0.2 × (1000 + 98.0665) + 200 = 419.61 N"""
    r = check_clamping(bottom(), top_clamp(), [LoadCase("w", (Load("横向力", (200, 0, 0), (50, 30, 20)),
                                                            gravity(10, (50, 30, 20))))])
    assert r.s_star == pytest.approx((0.2 * (1000 + 10 * 9.80665) + 200) / 200, rel=1e-6)


def test_side_force_into_a_stop_does_not_depend_on_size():
    stop = [Support(C("S", (100, 30, 20), (-1, 0, 0)), MU)]
    r = check_clamping(bottom() + stop, top_clamp(), case(Load("横向力", (5000, 0, 0), (50, 30, 20))))
    assert r.status == PASS and math.isinf(r.s_star) and "顶住" in r.result.findings[0].message


def test_upward_force_lifts_the_part_off():
    """向上 500 N 作用在夹紧点正下方：s* = Q / F = 2"""
    r = check_clamping(bottom(), top_clamp(), case(Load("上抬", (0, 0, 500), (50, 30, 40))))
    assert r.s_star == pytest.approx(2.0, rel=1e-6)
    assert check_clamping(bottom(), top_clamp(), case(Load("上抬", (0, 0, 500), (50, 30, 40))),
                          required_safety=2.5).status == FAIL


def test_tipping_about_the_stop_edge():
    """无摩擦；支承 (100, 10)、(100, 50)、(0, 30)，挡块在 (100, 30, 0) 的棱上。高 100 mm 处横向力 500 N：
    绕 x = 100 棱翻倒，翻倒力矩 F·h = 50 000，复位力矩 Q·a = 1000 × 50 —— s* = Q·a / (F·h) = 1"""
    sup = bottom(FREE, ((100, 10), (100, 50), (0, 30))) + [Support(C("S", (100, 30, 0), (-1, 0, 0)), FREE)]
    r = check_clamping(sup, top_clamp(f=FREE), case(Load("高处横向力", (500, 0, 0), (50, 30, 100))))
    assert r.s_star == pytest.approx(1.0, rel=1e-6)
    r2 = check_clamping(sup, top_clamp(f=FREE), case(Load("高处横向力", (500, 0, 0), (50, 30, 50))))
    assert r2.s_star == pytest.approx(2.0, rel=1e-6)                 # 力的高度减半，倍数加倍


def test_missing_data_is_unknown_never_pass():
    load = case(Load("横向力", (1, 0, 0), (50, 30, 20)))
    assert check_clamping(bottom(Friction(None)), top_clamp(), load).status == UNKNOWN
    assert check_clamping(bottom(Friction(0.2, "")), top_clamp(), load).status == UNKNOWN          # 没写出处
    assert check_clamping(bottom(), top_clamp(q=None), load).status == UNKNOWN
    r = check_clamping(bottom(), top_clamp(), load, missing=["径向力与主切削力之比"])
    assert r.status == UNKNOWN and "径向力" in r.result.findings[0].message


def test_clamp_pushing_with_nothing_behind_cannot_balance():
    side = [Clamp(C("Q", (0, 30, 20), (1, 0, 0)), 1000.0, FREE, "测试用")]
    r = check_clamping(bottom(FREE), side, case(Load("小", (0, 0, -1), (50, 30, 20))))
    assert r.status == FAIL and "平衡不了" in r.result.findings[0].message


def test_worst_case_is_named():
    cases = [LoadCase("轻", (Load("x", (100, 0, 0), (50, 30, 20)),)), LoadCase("重", (Load("x", (300, 0, 0), (50, 30, 20)),))]
    r = check_clamping(bottom(), top_clamp(), cases)
    assert r.worst_case == "重" and r.s_star == pytest.approx(400 / 300, rel=1e-6)


# ---------- 切削力 ----------

def test_tooth_force_matches_hand_calculation():
    """k_c1.1 = 2000 MPa、m_c = 0.25（测试用数值）、f_z = 0.1、a_p = 5、满槽：F_c = 2000 × 5 × 0.1^0.75 = 1778.28 N"""
    assert cutting.tooth_force_max_n(2000, 0.25, 0.1, 5, 20, 20) == pytest.approx(2000 * 5 * 0.1 ** 0.75)
    # a_e = D/10：sin φ_max = 2√(0.1 × 0.9) = 0.6
    assert cutting.tooth_force_max_n(2000, 0.25, 0.1, 5, 2, 20) == pytest.approx(2000 * 5 * 0.06 ** 0.75)
    assert cutting.teeth_engaged(4, 20, 20) == 2                     # 满槽 φ_e = π：4 齿里 2 齿在切
    assert cutting.teeth_engaged(4, 2, 20) == 1


def test_milling_cases_need_the_force_ratios():
    cases, missing = cutting.milling_cases(500, (50, 30, 40), (0, 0, 1), 20, None, 0.3)
    assert not cases and missing == ["径向力与主切削力之比"]
    cases, missing = cutting.milling_cases(500, (50, 30, 40), (0, 0, 1), 20, 0.4, 0.3, extra=[gravity(5, (50, 30, 20))])
    assert not missing and len(cases) == 96 and all(len(c.loads) == 2 for c in cases)
    f = cases[0].loads[0].force
    assert math.dist(f, (0, 0, 0)) == pytest.approx(500 * math.sqrt(1 + 0.4**2 + 0.3**2))
    r = check_clamping(bottom(), top_clamp(), cases)
    assert r.status in (PASS, FAIL) and r.worst_case and r.s_star == min(r.per_case.values())


# ---------- 线性规划对照 ----------

def test_lp_against_scipy():
    scipy = pytest.importorskip("scipy.optimize")
    rnd = random.Random(7)
    for _ in range(40):
        m, n = rnd.randint(2, 6), rnd.randint(4, 12)
        a = [[rnd.uniform(-1, 1) for _ in range(n)] for _ in range(m)]
        x0 = [rnd.uniform(0, 1) for _ in range(n)]
        b = [sum(r[j] * x0[j] for j in range(n)) for r in a]                 # 保证可行
        a = [[*r, 0.0] for r in a] + [[1.0] * (n + 1)]                          # Σx + 松弛 = Σx0 + 1：保证有界
        b.append(sum(x0) + 1)
        n += 1
        c = [rnd.uniform(-1, 1) for _ in range(n)]
        ours = maximize(c, a, b)
        ref = scipy.linprog([-v for v in c], A_eq=a, b_eq=b, bounds=[(0, None)] * n, method="highs")
        assert ours.status == "optimal" and ref.status == 0
        assert ours.value == pytest.approx(-ref.fun, abs=1e-7)


# ---------- 审查后补的 ----------

def test_duplicate_case_names_are_refused():
    """重名的工况会互相覆盖，可能把危险的那个丢掉：拒收"""
    cases = [LoadCase("a", (Load("x", (900, 0, 0), (50, 30, 20)),)), LoadCase("a", (Load("x", (100, 0, 0), (50, 30, 20)),))]
    with pytest.raises(ValueError, match="重名"):
        check_clamping(bottom(), top_clamp(), cases)


def test_bad_or_empty_loads():
    with pytest.raises(ValueError, match="有限数"):
        check_clamping(bottom(), top_clamp(), case(Load("x", (float("nan"), 0, 0), (50, 30, 20))))
    assert check_clamping(bottom(), top_clamp(), [LoadCase("空", ())]).status == UNKNOWN
    assert check_clamping(bottom(), top_clamp(), case(Load("零", (0, 0, 0), (50, 30, 20)))).status == UNKNOWN
    only_weight = [LoadCase("w", (gravity(10, (50, 30, 20)),))]
    assert check_clamping(bottom(), top_clamp(), only_weight).status == UNKNOWN       # 只有重力：没有要放大的
    for fc in (-500.0, float("nan")):
        with pytest.raises(ValueError):
            cutting.milling_cases(fc, (50, 30, 40), (0, 0, 1), 20, 0.4, 0.3)


def test_lp_rows_are_scaled():
    """容差相对每行：系数 1e-10 的等式照样解出 x = 1e10"""
    r = maximize([1.0], [[1e-10]], [1.0])
    assert r.status == "optimal" and r.x[0] == pytest.approx(1e10)
