"""M49 P1 包 D 第一部分：五轴运动学（书 18 章①②④⑤、19 章①③④⑥）——整圈等价角按行程算、没有上一点以零位为参照、
子问题 2 补高斯–牛顿（极点附近刀轴往返）、奇异判据改 σmin（斜摆头可达边界）、超速汇总与缺速度报未知。"""

from __future__ import annotations

import copy
import itertools
import math

import numpy as np
import pytest

from analysis.cam import fiveaxis as FA
from analysis.cam import kinematics as K
from analysis.cam import machines, sim
from tests.verification import record

AC = machines.get("EX-5AX-AC")["model"]
BC = machines.get("EX-5AX-BC")["model"]


def _cone(turns: float, tilt: float, step: float, c0: float = 0.0):
    """刀轴倒 tilt 度、方位角从 c0 起每 step 度绕 turns 圈；刀尖在原点上方（只看回转轴）"""
    n = round(360.0 * turns / step)
    phis = [math.radians(c0 + step * k) for k in range(n + 1)]
    s, c = math.sin(math.radians(tilt)), math.cos(math.radians(tilt))
    axes = [[s * math.cos(p), s * math.sin(p), c] for p in phis]
    return np.zeros((n + 1, 3)) + [0.0, 0.0, 100.0], np.array(axes)


@pytest.mark.parametrize("continuous", [True, False])
def test_five_turns_track_c_without_wrap_jump(continuous):
    """书 18 章②、19 章①：示例 AC 刀轴倒 15° 绕 5 圈、每步 1°。C 连续轴，或有限行程 ±9999°（不标 continuous）：
    C 每步都是 1°、5 圈转满 1800°，不再在第 4 圈跳回（原来等价角只列 ±3 圈）"""
    m = copy.deepcopy(AC)
    c = next(a for a in m["axes"] if a["id"] == "C")
    if continuous:
        c["continuous"] = True
    else:
        c.pop("continuous", None)
        c["min"], c["max"] = -9999.0, 9999.0
    tips, axes = _cone(5, 15.0, 1.0)
    r = FA.solve(m, tips, axes)
    assert not [x for x in r["issues"] if x["level"] == "error"], r["issues"][:3]
    cs = np.array([q["C"] for q in r["q"]])
    steps = np.abs(np.diff(cs))
    record(("连续回转轴绕 5 圈：C 每步最大转角", "continuous rotary axis over 5 turns: largest C step"), float(steps.max()), 1.0,
           tol=1e-6, unit="°", formula="k = round((near − θ)/360°)")
    assert steps.max() == pytest.approx(1.0, abs=1e-6)
    assert abs(cs[-1] - cs[0]) == pytest.approx(1800.0, abs=1e-6)


def test_wrap_candidates_follow_travel():
    """有限行程轴的整圈候选按 ⌈(min − θ)/360⌉…⌊(max − θ)/360⌋ 取，多于两个留离 near 最近的两个"""
    ax = {"min": -9999.0, "max": 9999.0}
    assert K._wrap(-177.0, ax, -1620.0) == [-1977.0, -1617.0]
    assert K._wrap(-177.0, {"continuous": True}, -1620.0) == [-1617.0]
    assert K._wrap(10.0, {"min": -220.0, "max": 220.0}, None) == [10.0]
    assert K._wrap(-170.0, {"min": -220.0, "max": 220.0}, None) == [-170.0, 190.0]


def test_inverse_without_prefer_takes_solution_nearest_zero():
    """书 F.18.3 第 5 条：没有上一点时以回转轴零位为参照，C 行程 ±9999° 时不取离零位几圈的解"""
    m = copy.deepcopy(AC)
    c = next(a for a in m["axes"] if a["id"] == "C")
    c.pop("continuous", None)
    c["min"], c["max"] = -9999.0, 9999.0
    s = math.sin(math.radians(20))
    q = K.inverse(m, [0.0, 0.0, 100.0], [s, 0.0, math.cos(math.radians(20))])
    assert abs(q["C"]) <= 180.0 + 1e-9


def test_tool_axis_round_trip_near_pole():
    """书 18 章④：摆头 BC 刀轴倾角 δ = 1e-9 … 1e-3 rad，逆解再正解，刀轴往返误差在舍入级（原来 δ≈1e-8 时 1e-8 rad）"""
    worst = 0.0
    for d in (1e-9, 1e-8, 3e-8, 1e-7, 1e-6, 1e-5, 1e-4, 1e-3):
        v = np.array([math.sin(d) * math.cos(0.7), math.sin(d) * math.sin(0.7), math.cos(d)])
        q = K.inverse(BC, [0.0, 0.0, 0.0], v, prefer={"B": 0.0, "C": 40.0})
        _, w = K.forward(BC, q)
        worst = max(worst, float(np.linalg.norm(w - v)))
    record(("极点附近刀轴往返（δ = 1e-9…1e-3 rad）", "tool-axis round trip near the pole (δ = 1e-9…1e-3 rad)"), worst, 0.0, tol=1e-12,
           unit="rad", formula="‖forward(inverse(v)) − v‖")
    assert worst < 1e-12


def _nutating():
    """书 18 章设定的斜摆头 BK-NUT45：C 绕 +Z，B 绕 (0, sin45°, cos45°)；B = 180° 时刀轴倒 90°（可达边界）"""
    m = copy.deepcopy(BC)
    b = next(a for a in m["axes"] if a["id"] == "B")
    b["direction"] = [0.0, math.sqrt(0.5), math.sqrt(0.5)]
    b["min"], b["max"] = -200.0, 200.0
    return m


def test_singular_margin_uses_smallest_singular_value():
    """书 18 章①、19 章④：判据改刀轴雅可比的最小奇异值。正交摆头 BC：B = 10° 时就是刀轴离 C 轴的 10°、指向 C；
    斜摆头 B = 180°（可达边界，两列平行、每列都不为零）：原来报离奇异 45°，现在接近 0，并说是可达边界（不指某根轴）"""
    m, which = FA.singular_margin(BC, {"B": 10.0, "C": 30.0})
    assert m == pytest.approx(10.0, abs=0.01) and which == "C"
    nut = _nutating()
    m, which = FA.singular_margin(nut, {"B": 180.0, "C": 0.0})
    record(("斜摆头可达边界的离奇异角", "nutating head at the reach boundary: angle from singularity"), m, 0.0, tol=0.6, unit="°",
           formula="arcsin σmin([∂v/∂θ1, ∂v/∂θ2])")
    assert m < 0.6 and which is None
    assert "可达边界" in FA.singular_text(1, m, which, line=True)


def test_missing_rotary_speed_reported_unknown():
    """书 19 章③：机床文件没写回转轴速度，五轴联动段的降速不静默跳过，报未知"""
    m = machines.get("EX-5AX-AC")
    model = copy.deepcopy(m["model"])
    for a in model["axes"]:
        if a["type"] == "rotary":
            a.pop("rapid", None)
    mm = {**m, "model": model}
    mv = {"t": "feed", "a": (0, 0, 0), "b": (1, 0, 0), "line": 7, "tool": 1, "f": 500.0, "per_rev": False, "css": None, "rpm": 5000,
          "smax": None, "rot_a": {"A": 10.0, "C": 0.0}, "rot_b": {"A": 10.0, "C": 5.0}}
    parsed = {"moves": [mv], "warnings": [], "lathe": False, "rpm_req": 0.0}
    out = sim.machine_checks(parsed, mm)
    assert any(c["level"] == "unknown" and "回转轴 C 的最高速度" in c["text"] for c in out)


# ---------------- 第二部分：整条刀路选解、近极点刀路、非 RTCP 拆段、避碰光顺 ----------------

def _old_rotary_path(machine, axes, breaks, flip=30.0):
    """改之前的挑法（对照用）：每段起点按（突变次数，离上一段末尾的转角，段内总转角）各挑各的"""
    rots = [a for a in machine["axes"] if a["type"] == "rotary"]
    W = [FA._unit(w) for w in axes]

    def cands(i, pref):
        return [c for c in K._rotary_solutions(machine, W[i], pref) if not K.in_limits({"axes": rots}, c)]

    def dist(a, b):
        return sum(abs(a[k] - b.get(k, 0.0)) for k in a)

    cuts = sorted({0, *breaks}) + [len(W)]
    out = []
    for s0, s1 in itertools.pairwise(cuts):
        prev = out[-1] if out else {}
        best = None
        for st in cands(s0, prev):
            seg, fl, tot = [st], 0, 0.0
            for i in range(s0 + 1, s1):
                q = min(cands(i, seg[-1]), key=lambda c, seg=seg: dist(c, seg[-1]))
                fl += max(abs(q[k] - seg[-1][k]) for k in q) > flip
                tot += dist(q, seg[-1])
                seg.append(q)
            key = (fl, round(dist(st, prev), 6) if prev else 0.0, round(tot, 6))
            if best is None or key < best[0]:
                best = (key, seg)
        out += best[1]
    return out


def _path_cost(qs, breaks):
    flips = sum(max(abs(b[k] - a[k]) for k in a) > 30 and i + 1 not in breaks for i, (a, b) in enumerate(itertools.pairwise(qs)))
    return flips, sum(sum(abs(b[k] - a[k]) for k in a) for a, b in itertools.pairwise(qs))


def test_rotary_path_chooses_over_whole_toolpath():
    """书 20 章①：整条刀路一起挑（含快移里的转角）。示例 BC 上随机三段锥面刀路：突变不比原来多、总转角不比原来大，并有明显更省的"""
    rng = np.random.default_rng(0)
    better = 0
    for _ in range(40):
        axes, br = [], []
        for _k in range(3):
            a0, span, tilt = rng.uniform(-180, 180), rng.uniform(-200, 200), rng.uniform(10, 60)
            if axes:
                br.append(len(axes))
            axes += [[math.sin(math.radians(tilt)) * math.cos(math.radians(a)), math.sin(math.radians(tilt)) * math.sin(math.radians(a)),
                      math.cos(math.radians(tilt))] for a in np.linspace(a0, a0 + span, 30)]
        try:
            old = _old_rotary_path(BC, axes, br)
        except (K.KinematicsError, TypeError, ValueError):
            continue
        new = FA.rotary_path(BC, axes, breaks=br)
        co, cn = _path_cost(old, set(br)), _path_cost(new, set(br))
        assert cn[0] <= co[0] and (cn[0] < co[0] or cn[1] <= co[1] + 1e-6), (co, cn)
        better += cn[1] < co[1] - 30
    assert better >= 3


def test_pole_eps_and_pass_through_pole():
    """书式 (19.6.1)：ε* = arcsin(k·F / Ċmax)；离极点 0.67° 的一行（不到 ε*/2）平移到正好穿过极点：
    原来 C 在这一行里要甩约 180°，现在只在平移窗两头的过渡段里转十几度，A 过零"""
    tips = np.array([[x, 0.0, 0.0] for x in np.linspace(-10, 10, 41)])
    phi = np.radians(np.linspace(-10, 10, 41))
    off = math.radians(0.67)
    axes = np.array([[math.sin(p), math.sin(off) * math.cos(p), math.cos(off) * math.cos(p)] for p in phi])   # 离极点 0.67° 的大圆
    k = max(FA.angle_deg(axes[i], axes[i + 1]) / 0.5 for i in range(40))
    eps = FA.pole_eps_deg(tips, axes, 800.0, 10800.0)
    record(("近极点让开角 ε* = arcsin(kF/Ċmax)", "pole clearance angle ε* = arcsin(kF/Ċmax)"), eps,
           math.degrees(math.asin(k * 800.0 / 10800.0)), tol=1e-9, unit="°", formula="ε* = arcsin(k·F/Ċmax)")
    na, runs = FA.avoid_pole(axes, [0.0, 0.0, 1.0], 3.0, eps)
    assert runs and min(FA.angle_deg(a, [0.0, 0.0, 1.0]) for a in na) < 1e-6
    q = FA.rotary_path(AC, na)
    cs = [x["C"] for x in q]
    assert max(cs) - min(cs) < 30.0 and min(x["A"] for x in q) < 0 < max(x["A"] for x in q)
    q0 = FA.rotary_path(AC, axes)
    assert max(x["C"] for x in q0) - min(x["C"] for x in q0) > 150.0


def test_nonrtcp_split_refused_when_still_off_at_max_depth():
    """书 20 章②：非 RTCP 拆段拆到最深一层刀尖还偏，报错，不再放行"""
    a = np.array([[math.sin(math.radians(30)), 0.0, math.cos(math.radians(30))],
                  [-math.sin(math.radians(30)), 0.0, math.cos(math.radians(30))]])
    tips = np.array([[0.0, 0.0, 100.0], [1.0, 0.0, 100.0]])
    rots = [K.inverse(AC, tips[0], a[0]), K.inverse(AC, tips[1], a[1])]
    rots = [{k: v for k, v in r.items() if k in ("A", "C")} for r in rots]
    with pytest.raises(FA.FiveAxisError, match="拆成 4 段仍超过"):
        FA.machine_points(AC, tips, a, rots, 0.0, [0, 0, 0], chord=1e-6, max_depth=2)
