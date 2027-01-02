"""有限元 F25（细则-F25 PR ③，ADR-0384）：变幅载荷与应变寿命。不联网、不调用 LLM。

参考值与出处：
- 雨流计数：ASTM E1049-85 图 6、图 7 的算例历程，按重复历程数出 3、4、7、9 各一个循环。
- 应变寿命：本文件里另写的逐步解方程的程序（_hand，不查表、不向量化），与产品代码没有共用的部分。
- 统一材料律：Bäumel & Seeger 1990 的非合金、低合金钢与铝、钛合金两组系数。
材料参数 SAMPLE 是格式样例，不是真实材料。
"""

from __future__ import annotations

import json
import math
import time

import numpy as np
import pytest

import analysis
from analysis import fatigue as FM
from analysis.common import materials
from analysis.fea import fatigue_fe as F
from analysis.fea import fatigue_history as H
from analysis.fea import study as S
from tests.test_fea_bench import _need_fea
from tests.test_fea_fatigue_f11 import STEEL, R, _ends, _shaft

SAMPLE = {"name": "样例", "family": "steel", "elastic_modulus_mpa": 200000.0, "yield_strength_mpa": 900.0,
          "cyclic": {"fatigue_strength_coefficient_mpa": 1500.0, "fatigue_strength_exponent": -0.09, "fatigue_ductility_coefficient": 0.6,
                     "fatigue_ductility_exponent": -0.62, "cyclic_strength_coefficient_mpa": 1600.0, "cyclic_hardening_exponent": 0.13}}
ASTM = [-2, 1, -3, 5, -1, 3, -4, 4, -2]
SC = {"surface_factor": 1.0, "size_factor": 1.0, "method": "strain_life", "loading": "history", "repeats_required": 100}


# ---------- 独立手算 ----------

def _seg(d, f, c, E, g):
    """弹性应力变化 d → 局部应力、应变变化（f=1 初载，f=2 之后各段；g=1 Neuber，否则 Glinka）"""
    K, n = c["cyclic_strength_coefficient_mpa"], c["cyclic_hardening_exponent"]
    lo, hi = 0.0, d
    for _ in range(200):
        s = (lo + hi) / 2
        if s * (s / E + g * f * (s / f / K) ** (1 / n)) > d * d / E:
            hi = s
        else:
            lo = s
    return lo, lo / E + f * (lo / f / K) ** (1 / n)


def _life(ea, sm, smax, c, E, mean):
    """约定：寿命超过 1e12 次不计损伤；SWT 在最大应力不为拉时不损伤"""
    if mean == "swt" and smax <= 0:
        return math.inf
    sf, b = c["fatigue_strength_coefficient_mpa"], c["fatigue_strength_exponent"]
    ef, cc = c["fatigue_ductility_coefficient"], c["fatigue_ductility_exponent"]

    def left(n):
        r = 2 * n
        if mean == "swt":
            return (sf * sf / E * r ** (2 * b) + sf * ef * r ** (b + cc)) / smax
        return (sf - max(sm, 0)) / E * r ** b + ef * r ** cc
    if left(1e12) > ea:
        return math.inf
    lo, hi = -0.301, 12.0
    for _ in range(200):
        x = (lo + hi) / 2
        lo, hi = (x, hi) if left(10 ** x) > ea else (lo, x)
    return 10 ** lo


def _hand(h, mat, mean="morrow", rule="neuber"):
    """逐点走重复历程：返回每遍损伤"""
    c, E = mat["cyclic"], mat["elastic_modulus_mpa"]
    g = 1.0 if rule == "neuber" else 2 / (1 + c["cyclic_hardening_exponent"])
    i = max(range(len(h)), key=lambda k: abs(h[k]))
    r = FM.reversals(list(h[i:]) + list(h[:i + 1]))
    s, e = _seg(abs(r[0]), 1, c, E, g)
    q = math.copysign(1, r[0])
    st, D = [(r[0], q * s, q * e)], 0.0
    for x in r[1:]:
        while len(st) > 1 and abs(x - st[-1][0]) >= abs(st[-1][0] - st[-2][0]) - 1e-9:
            a, b = st[-2], st[-1]
            D += 1 / _life(abs(a[2] - b[2]) / 2, (a[1] + b[1]) / 2, max(a[1], b[1]), c, E, mean)
            st = st[:-2] or [a]
            if st == [a]:
                break
        o = st[-1]
        if abs(x - o[0]) > 1e-9:
            s, e = _seg(abs(x - o[0]), 2, c, E, g)
            q = math.copysign(1, x - o[0])
            st.append((x, o[1] + q * s, o[2] + q * e))
    return D


# ---------- 数循环 ----------

def test_astm_example_counts():
    sa, _sm, w = H.Path(ASTM).nominal()
    assert sorted((2 * sa).tolist()) == [3, 4, 7, 9] and w.tolist() == [1, 1, 1, 1]


def test_rainflow_agrees_with_fatigue_module():
    """与疲劳小模块（ASTM 三点法）数出的循环一样：200 条随机历程"""
    rng = np.random.default_rng(3)
    for _ in range(200):
        x = np.round(rng.normal(size=60) * 100, 3)
        sa, sm, _w = H.Path(x).nominal()
        want = sorted(FM.rainflow(x.tolist()))
        assert np.allclose(sorted(zip(sa, sm, strict=True)), want)


def test_constant_history_refused():
    with pytest.raises(H.HistoryError, match="没有变化"):
        H.Path([1.0, 1.0, 1.0])


def test_blocks_equal_written_out_history():
    """分级块只走两遍再加权：损伤与把每级逐次写开的历程相同（相对 1e-6），循环数也相同"""
    blocks = [{"max": 1.0, "min": 0.0, "cycles": 40}, {"max": 1.5, "min": -0.2, "cycles": 2}, {"max": 0.7, "min": 0.3, "cycles": 300},
              {"max": 1.0, "min": -1.0, "cycles": 1}]
    full = [v for b in blocks for _ in range(b["cycles"]) for v in (b["max"], b["min"])]
    a, b = H.Path(*H.expand_blocks(blocks)), H.Path(full)
    assert a.cycles == pytest.approx(b.cycles)
    p = H.params(SAMPLE)
    for c in (300.0, 700.0, -700.0):
        assert H.strain_damage(a, c, p)[0] == pytest.approx(H.strain_damage(b, c, p)[0], rel=1e-6)


# ---------- 应变寿命 ----------

@pytest.mark.parametrize("mean", ["morrow", "swt"])
@pytest.mark.parametrize("rule", ["neuber", "glinka"])
def test_strain_damage_matches_step_by_step(mean, rule):
    rng = np.random.default_rng(7)
    hs = [[1.0, -1.0], [1.0, 0.0], ASTM, (rng.normal(size=80)).tolist()]
    p = H.params(SAMPLE)
    for h in hs:
        h = (np.array(h, float) / np.abs(h).max()).tolist()
        for c in (250.0, 600.0, 1100.0, -800.0):
            want = _hand([c * v for v in h], SAMPLE, mean, rule)
            assert H.strain_damage(H.Path(h), c, p, mean, rule)[0] == pytest.approx(want, rel=2e-3), (h[:4], c)


def test_fully_reversed_agrees_with_f11_formula():
    """对称循环没有平均应力：与 F11 的逐点写法一致"""
    n = F.strain_life(np.array([500.0, 900.0]), np.zeros(2), SAMPLE, 1.0)
    assert 1 / H.strain_damage(H.Path([1.0, -1.0]), [500.0, 900.0], H.params(SAMPLE)) == pytest.approx(n, rel=2e-3)


def test_glinka_gives_longer_life():
    path, p = H.Path(ASTM), H.params(SAMPLE)
    assert H.strain_damage(path, 200.0, p, rule="glinka")[0] < H.strain_damage(path, 200.0, p)[0]


def test_overload_residual_stress_changes_life():
    """先拉过载再小循环：缺口留下残余压应力，小循环的损伤比没有过载时小；先压过载则相反"""
    p = H.params(SAMPLE)

    def small(over):
        path = H.Path([over, *([0.9, 0.3] * 30)])
        ea, sm, smax = H.walk(path, 700.0, p)
        k = np.isclose(path.nominal()[0], 0.3)
        return float((1 / H.cycles_to_initiation(ea, sm, smax, p, "morrow"))[k].mean())
    assert small(2.0) < small(0.91) < small(-2.0)


def test_scale_table_is_accurate():
    """上千个节点查表，与逐个精算差 ≤ 1 %"""
    path, p = H.Path(ASTM), H.params(SAMPLE)
    c = np.r_[np.linspace(20, 250, 900), -np.linspace(20, 250, 300)]
    want = np.array([H.strain_damage(path, v, p)[0] for v in c[::37]])
    got = H.by_scale(lambda v: H.strain_damage(path, v, p), c)[::37]
    assert np.allclose(got, want, rtol=0.01, atol=1e-13)


def test_universal_material_law():
    e = H.estimate({"family": "steel", "ultimate_strength_mpa": 600.0, "elastic_modulus_mpa": 206000.0})
    assert (e["fatigue_strength_coefficient_mpa"], e["fatigue_ductility_coefficient"]) == (900.0, 0.59)
    e = H.estimate({"family": "steel", "ultimate_strength_mpa": 1080.0, "elastic_modulus_mpa": 210000.0})
    assert e["fatigue_ductility_coefficient"] == pytest.approx(0.59 * (1.375 - 125 * 1080 / 210000))
    assert H.estimate({"family": "aluminum", "ultimate_strength_mpa": 310.0, "elastic_modulus_mpa": 68900.0})["cyclic_hardening_exponent"] == 0.11
    for fam in ("cast_iron", "stainless", "polymer", None):
        assert H.estimate({"family": fam, "ultimate_strength_mpa": 400.0, "elastic_modulus_mpa": 1e5}) is None


# ---------- 整个网格 ----------

def _one(cfg, *cases, mat=SAMPLE, n=1):
    nb = {i: 0 for i in range(1, n + 1)}
    return H.compute({**SC, **cfg}, [{i: list(c) for i in nb} for c in cases], nb, [mat], {i: [0.0, 0, 0] for i in nb}, tets={0: np.array([[1, 1, 1, 1]])})


def test_stress_life_history_matches_fatigue_module():
    m = materials.get(STEEL)
    cfg = {"method": "stress_life", "history": {"channels": [{"case": "a", "points": ASTM}]}}
    r = _one(cfg, [80.0, 0, 0, 0, 0, 0], mat=m)
    want = 0.0
    for a, mean in FM.rainflow([80.0 * v for v in ASTM]):
        want += 1 / F.sn_life(F.goodman(np.array([a]), np.array([mean]), m["ultimate_strength_mpa"]),
                              m["fatigue_limit_bending_mpa"], m["sn_knee_cycles"], m["sn_exponent"])[0]
    assert r["worst"]["life_cycles"] == pytest.approx(1 / want, rel=1e-9) and not r["unknown"]
    assert sum(x["cycles"] for x in r["distribution"]) == 4 and sum(x["damage_share"] for x in r["distribution"]) == pytest.approx(1)


def test_two_channels_add_up():
    """两个工况应力成比例（一正一负）：与先把历程合成一条再算相同"""
    a, b = [1.0, 0, 0.5, -0.4, 1.0], [0.0, 1.0, 0.2, 0.3, 0.1]
    cfg = {"history": {"channels": [{"case": "a", "points": a}, {"case": "b", "points": b}]}}
    r = _one(cfg, [600.0, 0, 0, 0, 0, 0], [-200.0, 0, 0, 0, 0, 0])
    want = _hand([600 * x - 200 * y for x, y in zip(a, b, strict=True)], SAMPLE)
    assert not r["unknown"] and 1 / r["worst"]["life_cycles"] == pytest.approx(want, rel=2e-3)


def test_rotating_direction_is_unknown():
    cfg = {"history": {"channels": [{"case": "a", "points": [1.0, 0, 0]}, {"case": "b", "points": [0, 1.0, 0]}]}}
    r = _one(cfg, [600.0, 0, 0, 0, 0, 0], [0, 0, 0, 300.0, 0, 0])
    assert any("方向随载荷变化" in x for x in r["unknown"]) and "worst" not in r and not r["life_field"]


def test_missing_cyclic_data_never_passes():
    m = {k: v for k, v in SAMPLE.items() if k != "cyclic"} | {"ultimate_strength_mpa": 1000.0}
    cfg = {"history": {"channels": [{"case": "a", "points": ASTM}]}}
    r = _one(cfg, [100.0, 0, 0, 0, 0, 0], mat=m)
    assert "循环性能" in r["unknown"][0] and "worst" not in r
    r = _one({**cfg, "estimate_cyclic": True}, [100.0, 0, 0, 0, 0, 0], mat=m)
    assert r["worst"]["life_cycles"] and r["estimated_cyclic"] == ["样例"] and "估算" in r["unknown"][0]
    r = _one({**cfg, "estimate_cyclic": True}, [100.0, 0, 0, 0, 0, 0], mat={**m, "family": "cast_iron"})
    assert "worst" not in r and "不能按抗拉强度估算" in r["unknown"][0]


def test_beyond_data_range_is_flagged():
    cfg = {"history": {"channels": [{"case": "a", "points": ASTM}]}}
    assert _one(cfg, [40.0, 0, 0, 0, 0, 0]).get("too_long")
    assert not _one(cfg, [200.0, 0, 0, 0, 0, 0]).get("too_long")


def test_pure_shear_takes_worse_sign():
    """纯剪的最大、最小主应力一样大，符号由舍入定：两种符号都算，结果不随剪应力正负变"""
    cfg = {"history": {"channels": [{"case": "a", "points": [1.0, 0.0, 0.6]}]}}
    a, b = (_one(cfg, [0, 0, 0, q, 0, 0])["worst"]["life_cycles"] for q in (400.0, -400.0))
    assert a == pytest.approx(b, rel=1e-9)
    assert 1 / a == pytest.approx(_hand([400 * 3 ** 0.5 * v for v in (1.0, 0.0, 0.6)], SAMPLE), rel=2e-3)


def _bar(n=10):
    """n 段方杆，每段 6 个四面体"""
    pos, tets, idx = {}, [], {}
    for i in range(n + 1):
        for j, (y, z) in enumerate(((0, 0), (1, 0), (1, 1), (0, 1))):
            k = idx[i, j] = 1 + 4 * i + j
            pos[k] = [float(i), float(y), float(z)]
    for i in range(n):
        a, b, c, d = (idx[i, j] for j in range(4))
        e, f, g, h = (idx[i + 1, j] for j in range(4))
        tets += [[a, b, c, g], [a, c, d, g], [a, d, h, g], [a, h, e, g], [a, e, f, g], [a, f, b, g]]
    return np.array(tets), pos


def test_yield_through_a_section():
    tets, pos = _bar()
    whole = {n: 500.0 if abs(p[0] - 5) <= 1 else 100.0 for n, p in pos.items()}
    assert H.section_yielded(tets, pos, whole, 400.0)
    corner = {n: 500.0 if p[0] == 5 and p[1] == 0 else 100.0 for n, p in pos.items()}
    assert not H.section_yielded(tets, pos, corner, 400.0)


def test_large_model_is_fast():
    """30 万节点、2000 个转折点：不含应力求解 ≤ 60 秒"""
    n = 300_000
    rng = np.random.default_rng(1)
    amp = rng.uniform(1, 500, n)
    st = dict(enumerate(np.c_[amp, np.zeros((n, 5))].tolist(), 1))
    h = rng.normal(size=3000)
    h = (h / np.abs(h).max())[:3000]
    assert len(H.Path(h).x) > 1900
    t = time.time()
    r = H.compute({**SC, "history": {"channels": [{"case": "a", "points": h.tolist()}]}}, [st], dict.fromkeys(st, 0), [SAMPLE],
                  {k: [0.0, 0, 0] for k in st}, tets={0: np.array([[1, 2, 3, 4]])})
    assert time.time() - t < 60 and len(r["life_field"]) == n
    assert r["worst"]["sigma_a_mpa"] == pytest.approx(amp.max() * np.ptp(h) / 2, rel=1e-6)


# ---------- 算例 ----------

def _study(**fat):
    return {"format": "fea-study/1", "name": "x", "bodies": [{"id": "A", "step_path": "a.step", "material": STEEL}],
            "load_cases": [{"id": "a", "kind": "operating"}], "supports": [{"type": "fixed", "body": "A", "faces": [1]}],
            "loads": [{"type": "force", "body": "A", "faces": [2], "vector_n": [0, 0, 1], "case": "a"}],
            "steps": [{"id": "s1", "type": "static"}],
            "fatigue": {**SC, "history": {"case": "a", "blocks": [{"max": 1, "min": 0, "cycles": 20}]}, **fat}}


def test_history_validation():
    S.validate(_study())
    for h, why in (({"case": "b", "blocks": [{"max": 1, "min": 0, "cycles": 1}]}, "load_cases"),
                   ({"case": "a", "blocks": [{"max": 0, "min": 0, "cycles": 1}]}, "大于最小值"),
                   ({"case": "a", "blocks": [{"max": 1, "min": 0, "cycles": 0.2}]}, "不能小于 1"),
                   ({"channels": [{"case": "a", "points": [1, 1, 1]}]}, "没有变化")):
        with pytest.raises(S.StudyInvalid, match=why):
            S.validate(_study(history=h))
    st = _study()
    with pytest.raises(S.StudyInvalid, match="大变形"):
        S.validate({**st, "steps": [{"id": "s1", "type": "static", "large_deformation": True}]})
    with pytest.raises(S.StudyInvalid, match="不为零的位移"):
        S.validate({**st, "supports": [*st["supports"], {"type": "displacement", "body": "A", "faces": [3], "ux_mm": 0.1}]})


def test_single_case_reuses_the_static_step():
    """只有一个工况：用静力步的应力，不重算（30 万节点要多花一倍时间，2027-01-01 本机验收发现）"""
    st = _study()
    assert S._same_as_step(st, ["a"], {"s1": {"stress": 1}}) == {"stress": 1}
    two = {**st, "load_cases": [*st["load_cases"], {"id": "b", "kind": "operating"}]}
    comb = {**st, "steps": [{"id": "s1", "type": "static", "combination": "c"}]}
    assert S._same_as_step(two, ["a"], {"s1": 1}) is None and S._same_as_step(comb, ["a"], {"s1": 1}) is None


def test_fe_history_matches_hand(tmp_path):
    """悬臂圆轴端部力矩乘分级块，42CrMo 没有循环数据、按抗拉强度估算：应力对 Mc/I ≤ 3 %，
    寿命对“该点应力 + 手算”≤ 1 %；结论是“未知”，不给“通过”"""
    _need_fea()
    step = _shaft(tmp_path)
    root, tip = _ends(step)
    M = 500.0
    blocks = [{"max": 1.0, "min": 0.0, "cycles": 20}, {"max": 1.5, "min": 0.0, "cycles": 2}]
    st = {"format": "fea-study/1", "name": "f25", "bodies": [{"id": "A", "step_path": step, "material": "42CrMo-QT"}],
          "load_cases": [{"id": "a", "kind": "operating"}], "supports": [{"type": "fixed", "body": "A", "faces": [root]}],
          "loads": [{"type": "moment", "body": "A", "faces": [tip], "vector_nm": [0, 0, M], "case": "a"}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 3.0}, "checks": {"convergence": False},
          "fatigue": {**SC, "estimate_cyclic": True, "history": {"case": "a", "blocks": blocks}}}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    fat = r["data"]["fatigue"]
    m = materials.get("42CrMo-QT")
    m = {**m, "cyclic": H.estimate(m)}
    w = fat["worst"]
    ref = w["sigma_a_mpa"] * 2 / 1.5                                         # 系数 1 时的应力
    assert ref == pytest.approx(M * 1000 * R / (math.pi * R ** 4 / 4), rel=0.03)
    h = [ref * v for b in blocks for _ in range(b["cycles"]) for v in (b["max"], b["min"])]
    got = 1 / w["life_cycles"]
    assert min(abs(got / _hand(h, m) - 1), abs(got / _hand([-v for v in h], m) - 1)) < 0.01
    assert fat["verdict"] == "unknown" and "估算" in fat["text"]
    assert fat["history"]["cycles_per_repeat"] == 22 and set(fat["range"]["life"]) == {"neuber_morrow", "neuber_swt", "glinka_morrow", "glinka_swt"}
    assert fat["range"]["life"]["glinka_morrow"] >= fat["range"]["life"]["neuber_morrow"]
    json.dumps(fat, allow_nan=False)
