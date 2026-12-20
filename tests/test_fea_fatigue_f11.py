"""有限元 F11（细则-F11 PR ④）：疲劳接上有限元。不联网、不调用 LLM。

参考值与出处：
- 应力寿命：Goodman + Basquin（σᵏN = 常数）+ Miner，与疲劳模块的手算 analysis.fatigue.hand_check 同一套公式；
  有限元的寿命对“危险点应力 + S-N 手算”一致（相对 1e-6）。
- Findley 临界面法（Findley 1959；Socie & Marquis《Multiaxial Fatigue》2000 第 6 章）：f = max(τa + k·σn,max)，
  纯扭对称循环 f = τa·√(1 + k²)，纯弯 f = σa(√(1 + k²) + k)/2；k 由 τ₋₁/σ₋₁ 定。
- 应变寿命：Neuber σ·ε = σe²/E，Coffin–Manson–Basquin + Morrow（Dowling《Mechanical Behavior of Materials》第 14 章的做法）；
  这一版对自洽解核对（反算回去的应变幅值一致），没有对教材数值算例。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis import fatigue as FM
from analysis.common import materials
from analysis.fea import fatigue_fe as F
from analysis.fea import study as S
from tests.test_fea_bench import _faces, _need_fea, _write

STEEL = "45-QT"
CFG = {"loading": "fully_reversed", "cycles_required": 1e6, "surface_factor": 0.9, "size_factor": 0.85}


def test_stress_life_matches_hand_check():
    """对称、脉动两种载荷：逐节点结果与疲劳模块的恒幅手算一致（相对 1e-6）"""
    m = materials.get(STEEL)
    S0 = {1: [300.0, 0, 0, 0, 0, 0], 2: [200.0, 0, 0, 0, 0, 0], 3: [0, 0, 0, 120.0, 0, 0]}
    nb = dict.fromkeys(S0, 0)
    pos = {n: [float(n), 0, 0] for n in S0}
    r = F.compute(CFG, S0, None, nb, [m], pos)
    want = FM.hand_check(300.0, 0.0, m, 0.9, 0.85, haibach=True)
    assert r["worst"]["life_cycles"] == pytest.approx(want, rel=1e-6)
    assert r["worst"]["node"] == 1
    r2 = F.compute({**CFG, "loading": "pulsating"}, S0, None, nb, [m], pos)
    sa_eq = 150.0 / (1 - 150.0 / m["ultimate_strength_mpa"])
    want2 = F.sn_life(np.array([sa_eq]), m["fatigue_limit_bending_mpa"] * 0.9 * 0.85, m["sn_knee_cycles"], m["sn_exponent"])[0]
    assert r2["worst"]["life_cycles"] == pytest.approx(want2, rel=1e-6)
    assert r2["worst"]["damage"] == pytest.approx(1e6 / want2, rel=1e-9)


def test_findley_limits():
    k = F.findley_k(275.0, 155.0)
    assert (math.sqrt(1 + k * k) + k) / (2 * math.sqrt(1 + k * k)) == pytest.approx(155 / 275, rel=1e-9)
    f, _ = F.findley([0, 0, 0, 100.0, 0, 0], [0, 0, 0, -100.0, 0, 0], k)
    assert f == pytest.approx(100 * math.sqrt(1 + k * k), rel=1e-4)
    f, _ = F.findley([200.0, 0, 0, 0, 0, 0], [-200.0, 0, 0, 0, 0, 0], k)
    assert 2 * f / (math.sqrt(1 + k * k) + k) == pytest.approx(200.0, rel=1e-4)       # 纯弯对称：等效幅值就是 σa


def test_proportional_detection():
    a = np.array([[100.0, 0, 0, 0, 0, 0], [100.0, 0, 0, 0, 0, 0]])
    b = np.array([[-50.0, 0, 0, 0, 0, 0], [0, 0, 0, 60.0, 0, 0]])
    assert F.proportional(a, b).tolist() == [True, False]


def test_alternate_nonproportional_uses_findley():
    """弯 ↔ 扭交替（同一点 σ 与 τ 轮流出现）：判非比例，按 Findley 算；材料没有扭转疲劳极限 → 未知"""
    m = materials.get(STEEL)
    A = {1: [200.0, 0, 0, 0, 0, 0]}
    B = {1: [0, 0, 0, 0, 0, 115.0]}
    r = F.compute({**CFG, "loading": "alternate_cases"}, A, B, {1: 0}, [m], {1: [0, 0, 0]})
    assert r["nonproportional_nodes"] == 1 and r["findley_nodes"] == 1 and r["worst"]["nonproportional"]
    k = F.findley_k(m["fatigue_limit_bending_mpa"], m["fatigue_limit_torsion_mpa"])
    f, _ = F.findley(A[1], B[1], k)
    assert r["worst"]["sigma_a_eq_mpa"] == pytest.approx(2 * f / (math.sqrt(1 + k * k) + k), rel=1e-3)
    m2 = {k_: v for k_, v in m.items() if k_ != "fatigue_limit_torsion_mpa"}
    r2 = F.compute({**CFG, "loading": "alternate_cases"}, A, B, {1: 0}, [m2], {1: [0, 0, 0]})
    assert r2["unknown"] and "扭转疲劳极限" in r2["unknown"][0]


def test_strain_life_needs_cyclic_data_and_is_self_consistent():
    m = materials.get(STEEL)
    r = F.compute({**CFG, "method": "strain_life"}, {1: [400.0, 0, 0, 0, 0, 0]}, None, {1: 0}, [m], {1: [0, 0, 0]})
    assert r["unknown"] and "循环性能" in r["unknown"][0]
    cyc = {"fatigue_strength_coefficient_mpa": 1200.0, "fatigue_strength_exponent": -0.09, "fatigue_ductility_coefficient": 0.6,
           "fatigue_ductility_exponent": -0.6, "cyclic_strength_coefficient_mpa": 1300.0, "cyclic_hardening_exponent": 0.15}
    mm = {"elastic_modulus_mpa": 200000.0, "cyclic": cyc}                     # 格式样例参数（非真实材料）：只验求解自洽
    N = float(F.strain_life(np.array([700.0]), np.array([0.0]), mm, 1.0)[0])
    lo, hi = 0.0, 700.0                                                     # 独立反算：Neuber 局部应变幅值
    for _ in range(200):
        s = (lo + hi) / 2
        lo, hi = (s, hi) if s * (s / 2e5 + (s / 1300) ** (1 / 0.15)) < 700 ** 2 / 2e5 else (lo, s)
    ea = s / 2e5 + (s / 1300) ** (1 / 0.15)
    assert 1200 / 2e5 * (2 * N) ** -0.09 + 0.6 * (2 * N) ** -0.6 == pytest.approx(ea, rel=1e-6)


def test_fatigue_validation():
    st = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "A", "step_path": "a.step", "material": STEEL}],
          "supports": [{"type": "fixed", "body": "A", "faces": [1]}],
          "loads": [{"type": "force", "body": "A", "faces": [2], "vector_n": [0, 0, 1]}],
          "steps": [{"id": "s1", "type": "static"}], "fatigue": dict(CFG)}
    S.validate(st)
    with pytest.raises(S.StudyInvalid, match="不存在"):
        S.validate({**st, "fatigue": {**CFG, "step": "nope"}})
    with pytest.raises(S.StudyInvalid, match="工况"):
        S.validate({**st, "fatigue": {**{k: v for k, v in CFG.items()}, "loading": "alternate_cases", "cases": ["a", "b"]}})


R, L = 10.0, 120.0


def _shaft(tmp_path):
    return _write(tmp_path / "shaft.step", lambda o: o.addCylinder(0, 0, 0, L, 0, 0, R))


def _ends(step):
    fs = _faces(step)
    root = next(f["id"] for f in fs if f["kind"] == "plane" and abs(f["center"][0]) < 1e-6)
    tip = next(f["id"] for f in fs if f["kind"] == "plane" and abs(f["center"][0] - L) < 1e-6)
    return root, tip


def test_fe_fully_reversed_matches_hand_check(tmp_path):
    """悬臂圆轴端部力矩 ±M（纯弯）：有限元疲劳的最危险点寿命 = 该点应力按 S-N 手算（相对 1e-6）；应力对 Mc/I ≤ 3 %"""
    _need_fea()
    step = _shaft(tmp_path)
    root, tip = _ends(step)
    M = 150.0                                                              # N·m
    st = {"format": "fea-study/1", "name": "fat1", "bodies": [{"id": "A", "step_path": step, "material": STEEL}],
          "supports": [{"type": "fixed", "body": "A", "faces": [root]}],
          "loads": [{"type": "moment", "body": "A", "faces": [tip], "vector_nm": [0, 0, M]}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 3.0}, "checks": {"convergence": False},
          "fatigue": dict(CFG)}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    fat = r["data"]["fatigue"]
    w = fat["worst"]
    m = materials.get(STEEL)
    assert w["life_cycles"] == pytest.approx(FM.hand_check(w["sigma_a_mpa"], 0.0, m, 0.9, 0.85, haibach=True), rel=1e-6)
    assert w["sigma_a_mpa"] == pytest.approx(M * 1000 * R / (math.pi * R ** 4 / 4), rel=0.03)
    assert fat["verdict"] == "unknown"                                       # 关了收敛核查：静力可信度未知，疲劳结论不给
    assert "没算" in fat["notch_support"]


def test_fe_alternate_bending_torsion_findley(tmp_path):
    """弯（工况 A）↔ 扭（工况 B）交替：主方向变化，按 Findley；最危险点等效幅值对按 Mc/I、Tr/J 解析应力算的 Findley ≤ 10 %"""
    _need_fea()
    step = _shaft(tmp_path)
    root, tip = _ends(step)
    M, T = 150.0, 150.0
    st = {"format": "fea-study/1", "name": "fat2", "bodies": [{"id": "A", "step_path": step, "material": STEEL}],
          "load_cases": [{"id": "bend", "kind": "operating"}, {"id": "twist", "kind": "operating"}],
          "supports": [{"type": "fixed", "body": "A", "faces": [root]}],
          "loads": [{"type": "moment", "body": "A", "faces": [tip], "vector_nm": [0, 0, M], "case": "bend"},
                    {"type": "torque", "body": "A", "faces": [tip], "value_nm": T,
                     "axis": {"origin_mm": [0, 0, 0], "dir": [1, 0, 0]}, "case": "twist"}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 3.0}, "checks": {"convergence": False},
          "fatigue": {**CFG, "loading": "alternate_cases", "cases": ["bend", "twist"]}}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    fat = r["data"]["fatigue"]
    assert fat["nonproportional_nodes"] > 0 and fat["findley_nodes"] > 0 and fat["worst"]["nonproportional"]
    m = materials.get(STEEL)
    k = F.findley_k(m["fatigue_limit_bending_mpa"], m["fatigue_limit_torsion_mpa"])
    sig = M * 1000 * R / (math.pi * R ** 4 / 4)
    tau = T * 1000 * R / (math.pi * R ** 4 / 2)
    f, _ = F.findley([sig, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, tau], k)
    assert fat["worst"]["sigma_a_eq_mpa"] == pytest.approx(2 * f / (math.sqrt(1 + k * k) + k), rel=0.10)


def test_fatigue_result_lines():
    from freecad_addon.fc import fem_results as R
    a = R.fatigue_lines({"worst": {"life_cycles": 4.6e7}, "cycles_required": 1e6, "verdict": "pass", "text": "x"})
    assert a[0] == "疲劳：最危险点寿命 4.6e+07 次，要求 1e+06 次；通过"


def test_fatigue_life_vtu():
    """寿命云图（FreeCAD 里另建的管线）：四面体角点、节点上 lg(寿命)，无限寿命和没算的节点画成上限"""
    from freecad_addon.fc import fem_results as R

    nodes = {1: (0, 0, 0), 2: (1, 0, 0), 3: (0, 1, 0), 4: (0, 0, 1)}
    x = R.fatigue_vtu(nodes, [[1, 2, 3, 4]], {"1": 1e6, "2": None, "3": 1e15})
    assert 'NumberOfPoints="4" NumberOfCells="1"' in x and ">10</DataArray></Cells>" in x
    vals = x.split('format="ascii">')[-1].split("</DataArray>")[0].split()
    assert [float(v) for v in vals] == [6.0, 12.0, 12.0, 12.0]
