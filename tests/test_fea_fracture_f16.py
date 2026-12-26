"""裂纹：应力强度因子、失效评定、扩展寿命（细则-F16，ADR-0326）。不联网、不调用 LLM。

参考值：
- 无限大物体里的圆形裂纹：KI = 2σ√(a/π)；与拉力斜交时 KI = 2σcos²β√(a/π)、KII、KIII 见 Tada, Paris & Irwin《The Stress Analysis of Cracks Handbook》；
- 有限板里的表面裂纹、孔边角裂纹：Newman & Raju，NASA-TM-85793（1984）式 1–13、62–74（拟合公式，自称误差约 5 %）；
- 失效评定曲线：SSM 2018:18 式 2.12–2.20。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis.common import crack_growth as CG
from analysis.fea import crack as CK
from analysis.fea import fracture as FR
from analysis.fea.study import StudyInvalid, validate
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.verification import record, record_verdict


def newman_raju(a, c, t, b, phi, s, hole=None):
    """MPa·√m。a/c ≤ 1，远处拉应力 s；t 板厚，b 半宽，phi 从表面量起；hole：孔半径，单侧一条角裂纹"""
    r, ph = a / c, np.asarray(phi, float)
    q = 1 + 1.464 * r ** 1.65
    m = 1.13 - .09 * r + (-.54 + .89 / (.2 + r)) * (a / t) ** 2 + (.5 - 1 / (.65 + r) + 14 * (1 - r) ** 24) * (a / t) ** 4
    f = (r * r * np.cos(ph) ** 2 + np.sin(ph) ** 2) ** .25 * (1 + (.1 + .35 * (a / t) ** 2) * (1 - np.sin(ph)) ** 2)
    k = s * math.sqrt(math.pi * a / q) * m * f / 1000 ** .5
    if hole is None:
        return k / math.sqrt(math.cos(math.pi * c / 2 / b * math.sqrt(a / t)))
    lam = 1 / (1 + c / hole * np.cos(.85 * ph))
    k = k * (1 + .358 * lam + 1.425 * lam ** 2 - 1.578 * lam ** 3 + 2.156 * lam ** 4) / (1 + .13 * lam ** 2)
    k = k * (1 + .04 * r) * (1 + .1 * (1 - np.cos(ph)) ** 2) * (.85 + .15 * (a / t) ** .25) * (1 - .7 * (1 - a / t) * (r - .2) * (1 - r))
    fw = 1 / math.sqrt(math.cos(math.pi * hole / 2 / b) * math.cos(math.pi * (2 * hole + c) / (4 * (b - c) + 2 * c) * math.sqrt(a / t)))
    return k * fw * math.sqrt((4 / math.pi + a * c / 2 / t / hole) / (4 / math.pi + a * c / t / hole))


def _study(step, height, crack, steps, *, stress=100.0, frac=None, size=6.0, width=None, back=None):
    """底面对称、顶面均匀拉；再用很软的弹性支承去掉另外的刚体移动"""
    f = _faces(step)
    top, bot = _plane(f, 2, height / 2), _plane(f, 2, -height / 2)
    soft = [{"type": "elastic_support", "body": "b", "faces": [_plane(f, i, v)], "stiffness_n_per_mm3": 1e-3} for i, v in ((0, -width / 2), (1, back))]
    return {"format": "fea-study/1", "name": "f16", "bodies": [{"id": "b", "step_path": step, "material": "45-QT", **({"fracture": frac} if frac else {})}],
            "supports": [{"type": "symmetry", "body": "b", "faces": [bot]}, *soft],
            "loads": [{"type": "pressure", "body": "b", "faces": [top], "value_mpa": -stress}],
            "cracks": [{"id": "k", "body": "b", "size_basis": "标准题", "normal": [0, 0, 1], **crack}], "steps": steps, "mesh": {"size_mm": size}}


FRACTURE = [{"id": "f", "type": "fracture", "crack": "k"}]


def _run(st):
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"][0]


def _items(s):
    return {i["name"]: i for i in s["trust"]["items"]}


def _box(tmp_path, w, t, h, hole=0):
    def build(o):
        v = o.addBox(-w / 2, 0, -h / 2, w, t, h)
        if hole:
            o.cut([(3, v)], [(3, o.addCylinder(0, -1, 0, 0, t + 2, 0, hole))])
    return _write(tmp_path / "p.step", build)


# ---------- 纯计算 ----------

def test_assessment_curve_against_hand_values():
    """手算：Q355 钢 σY = 355、σU = 470、E = 206000"""
    sy, su, e = 355.0, 470.0, 206000.0
    mu = min(0.001 * e / sy, 0.6)
    for lr in (0.0, 0.3, 0.8):
        want = (0.3 + 0.7 * math.exp(-mu * lr ** 6)) / math.sqrt(1 + 0.5 * lr * lr)
        assert FR.fad_curve(lr, sy, su, e) == pytest.approx(want, rel=1e-9)
    assert FR.fad_curve(0.5, sy, su, e) == pytest.approx(0.93685, abs=2e-5)                      # (0.3 + 0.7·e^(−0.58028/64))/√1.125 = 0.993682/1.060660
    n = 0.3 * (1 - sy / su)
    assert FR.fad_curve(1.1, sy, su, e) == pytest.approx(FR.fad_curve(1.0, sy, su, e) * 1.1 ** ((n - 1) / 2 / n), rel=1e-9)
    assert FR.lr_max(sy, su) == pytest.approx(825 / 710)
    assert FR.fad_curve(1.17, sy, su, e) == 0
    lam = 1 + e * 0.0375 * (1 - 0.355) / sy
    assert FR.fad_curve(1.0, sy, su, e, plateau=True) == pytest.approx(1 / math.sqrt(lam + 1 / (2 * lam)), rel=1e-9)
    assert FR.fad_curve(1.01, sy, None, e) == 0                                                    # 没有抗拉强度：截止点 1.0


def test_load_margin_and_needed_toughness_agree():
    sy, su, e = 355.0, 470.0, 206000.0

    def curve(x):
        return FR.fad_curve(x, sy, su, e, True)
    cut = FR.lr_max(sy, su)
    m = FR.load_margin(0.3, 0.4, curve, cut)
    assert m * 0.3 == pytest.approx(curve(m * 0.4), rel=1e-6)
    assert FR.load_margin(0.01, 0.4, curve, cut) == pytest.approx(cut / 0.4, rel=0.2) and FR.load_margin(0.5, 0.0, curve, cut) == pytest.approx(2)
    nt = FR.needed_toughness(20, 0.4, 1.8, curve)
    assert FR.load_margin(20 / nt, 0.4, curve, cut) == pytest.approx(1.8, rel=1e-6)               # 正好用这个韧度时，余量正好是要求的倍数
    assert FR.needed_toughness(20, 0.4, 3.0, curve) is None                                       # 塑性垮塌已经不够


def _nr_solver(t=10.0, b=25.0, s=100.0, fail_at=None):
    def k_at(a, c):
        if fail_at and a > fail_at:
            raise CK.CrackError("划不了网格")
        k = (float(newman_raju(a, max(a, c), t, b, math.pi / 2, s)), float(newman_raju(a, max(a, c), t, b, 0.0, s)))
        return {"k": k, "k_total": max(k), "mixed": 0.0, "state": "open"}
    return k_at


LAW = {"c": 7e-9, "n": 3.0}


def test_growth_integration_against_fine_steps():
    """a/c 自由变化：25 % 的步长对 200 分之一的细步"""
    st = {"min_over_max": 0, "growth_step": 0.25}
    g = FR.grow(st, 2, 4, LAW, 12.0, _nr_solver())
    k_at, a, c, n = _nr_solver(), 2.0, 4.0, 0.0
    while True:
        k = k_at(a, c)
        if k["k_total"] >= 12:
            break
        r = [7e-9 * x ** 3 for x in k["k"]]
        da = 0.002 * a
        a, c, n = a + da, c + da * r[1] / r[0], n + da / r[0]
    assert g["end"] == "critical" and g["cycles"] == pytest.approx(n, rel=0.02)
    assert g["points"][-1]["size"][0] == pytest.approx(a, rel=0.03) and g["step_difference"] < 0.05
    assert FR.grow({**st, "growth_step": 0.5}, 2, 4, LAW, 12.0, _nr_solver())["step_difference"] > g["step_difference"]


def test_end_values_are_extended_to_the_free_surface():
    phi = np.linspace(0.2, math.pi - 0.2, 9)
    k = 10 + np.abs(phi - math.pi / 2)
    a, c = FR.ends(phi, k, (0.0, math.pi))
    assert a == pytest.approx(10) and c == pytest.approx(10 + math.pi / 2)            # 朝表面升高：外推到表面
    assert FR.ends(phi, 20 - k, (0.0, math.pi))[1] == pytest.approx(20 - k[0])        # 朝表面降低：不往下外推
    assert FR.ends(phi, k)[1] == pytest.approx(k[0])


def test_growth_stops_for_the_right_reason():
    st = {"min_over_max": 0}
    assert FR.grow(st, 2, 2, {**LAW, "threshold_mpa_sqrt_m": 8}, 30, _nr_solver())["end"] == "no_growth"
    assert FR.grow(st, 2, 2, LAW, 3.0, _nr_solver())["end"] == "critical"
    g = FR.grow(st, 2, 2, LAW, 50.0, _nr_solver(fail_at=5))
    assert g["end"] == "geometry" and g["points"][-1]["size"][0] <= 5
    law = {**LAW, "coverage": [{"r": 0, "delta_k_min_mpa_sqrt_m": 3, "delta_k_max_mpa_sqrt_m": 9}]}
    d = FR.grow(st, 2, 2, law, 50.0, _nr_solver())
    assert d["end"] == "data" and max(d["points"][-1]["dk"]) == pytest.approx(9, rel=1e-6)        # 停在数据上限，不外推
    assert max(FR.grow(st, 5, 5, law, 50.0, _nr_solver())["points"][0]["dk"]) > 9 and FR.grow(st, 5, 5, law, 50.0, _nr_solver())["end"] == "data"


def test_negative_ratio_counts_only_the_tensile_half():
    a = FR.grow({"min_over_max": -1}, 2, 2, LAW, 12.0, _nr_solver())["cycles"]
    b = FR.grow({"min_over_max": 0}, 2, 2, LAW, 12.0, _nr_solver())["cycles"]
    half = FR.grow({"min_over_max": 0.5}, 2, 2, LAW, 12.0, _nr_solver())["cycles"]
    assert a == b and half == pytest.approx(8 * b, rel=1e-6)


def test_missing_input_is_refused_not_guessed():
    base = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "b", "step_path": "b.step", "material": "45-QT"}],
            "supports": [{"type": "fixed", "body": "b", "faces": [1]}], "loads": [{"type": "pressure", "body": "b", "faces": [2], "value_mpa": -1}],
            "cracks": [{"id": "k", "body": "b", "shape": "surface", "center_mm": [0, 0, 0], "depth_mm": 1, "half_length_mm": 1, "size_basis": "测"}], "steps": FRACTURE}
    validate(base)
    for bad, word in (({"steps": [{"id": "f", "type": "fracture", "crack": "no"}]}, "没有裂纹"),
                      ({"steps": [{"id": "g", "type": "crack_growth", "crack": "k", "min_over_max": 0, "cycles_required": 1}]}, "扩展数据"),
                      ({"bodies": [{**base["bodies"][0], "plasticity": {"model": "perfectly_plastic"}}]}, "线弹性"),
                      ({"cracks": [{k: v for k, v in base["cracks"][0].items() if k != "size_basis"}]}, "size_basis"),
                      ({"supports": [*base["supports"], {"type": "displacement", "body": "b", "faces": [3], "uz_mm": 1}]}, "强制位移")):
        with pytest.raises(StudyInvalid, match=word):
            validate({**base, **bad})


# ---------- 有限元 ----------

def test_penny_crack_exact_solution(tmp_path):
    _need_fea()
    s = _run(_study(_box(tmp_path, 50, 50, 50), 50, {"shape": "embedded", "center_mm": [0, 25, 0], "depth_mm": 5, "half_length_mm": 5}, FRACTURE, size=9, width=50, back=50))
    ref = 200 * math.sqrt(5 / math.pi) / 1000 ** .5
    k = np.array(s["front"]["k1_mpa_sqrt_m"])
    worst = float(k[np.abs(k - ref).argmax()])
    record(("前缘上偏得最多处的 KI", "KI at the worst point on the front"), worst, ref, tol=0.02, unit="MPa·√m", formula="2σ√(a/π)")
    assert np.abs(k / ref - 1).max() < 0.02
    it = _items(s)
    assert all(it[n]["verdict"] == "pass" for n in ("积分范围", "两种算法", "裂纹张开", "反力平衡"))
    assert it["失效评定"]["verdict"] == "unknown" and "断裂韧度至少" in it["失效评定"]["text"]    # 没给韧度：不下结论，反算
    assert "vm_max_mpa" not in s and "safety_factor" not in s                                       # 裂纹尖端的应力是奇异的，不报


def test_inclined_crack_three_modes(tmp_path):
    """45° 斜的圆形裂纹：三种方式都有。参考解是无限大物体，这里半径 / 半宽 = 0.13"""
    _need_fea()
    b = math.pi / 4
    s = _run(_study(_box(tmp_path, 60, 60, 60), 60, {"shape": "embedded", "center_mm": [0, 30, 0], "depth_mm": 4, "half_length_mm": 4, "normal": [math.sin(b), 0, math.cos(b)],
                                                    "depth_direction": [0, 1, 0]}, FRACTURE, size=11, width=60, back=60))
    k0, nu = 100 * math.sqrt(4 / math.pi) / 1000 ** .5, 0.3
    ang = np.radians(s["front"]["angle_deg"])
    k1, k2, k3 = (np.array(s["front"][f"k{i}_mpa_sqrt_m"]) for i in (1, 2, 3))
    r1, r2, r3 = 2 * k0 * math.cos(b) ** 2, 4 / (2 - nu) * .5 * k0, 4 * (1 - nu) / (2 - nu) * .5 * k0       # 滑开沿 along 方向（角 0）最大，撕开在 90° 最大
    for zh, en, got, ref in (("张开分量", "opening mode", float(k1.mean()), r1), ("滑开分量的最大值", "largest sliding mode", float(np.abs(k2).max()), r2),
                             ("撕开分量的最大值", "largest tearing mode", float(np.abs(k3).max()), r3)):
        record((zh, en), got, ref, tol=0.06, unit="MPa·√m", formula="Tada, Paris & Irwin")
        assert got == pytest.approx(ref, rel=0.06), zh
    assert np.abs(k2) == pytest.approx(np.abs(r2 * np.cos(ang)), abs=0.08 * r2)


@pytest.mark.parametrize("a,c", [(4, 4), (3, 6)])
def test_surface_crack_against_newman_raju(tmp_path, a, c):
    _need_fea()
    s = _run(_study(_box(tmp_path, 50, 10, 50), 50, {"shape": "surface", "center_mm": [0, 0, 0], "depth_mm": a, "half_length_mm": c}, FRACTURE, width=50, back=10))
    ph, k = np.radians(s["front"]["angle_deg"]), np.array(s["front"]["k1_mpa_sqrt_m"])
    ref = newman_raju(a, c, 10, 25, np.arcsin(np.abs(np.sin(ph))), 100)
    i = int(np.abs(ph - math.pi / 2).argmin())
    record(("最深点的 KI", "KI at the deepest point"), float(k[i]), float(ref[i]), tol=0.03, unit="MPa·√m", formula="Newman & Raju, NASA-TM-85793")
    assert k[i] == pytest.approx(ref[i], rel=0.03) and np.abs(k / ref - 1).max() < 0.05


def test_corner_crack_at_a_hole(tmp_path):
    _need_fea()
    s = _run(_study(_box(tmp_path, 60, 10, 80, hole=5), 80, {"shape": "corner", "center_mm": [5, 0, 0], "depth_mm": 3, "half_length_mm": 3, "depth_direction": [0, 1, 0]},
                    FRACTURE, width=60, back=10))
    ph, k = np.radians(s["front"]["angle_deg"]), np.array(s["front"]["k1_mpa_sqrt_m"])
    ref = newman_raju(3, 3, 10, 30, np.arcsin(np.abs(np.sin(ph))), 100, hole=5)
    i = int(np.abs(k / ref - 1).argmax())
    record(("前缘上偏得最多处的 KI", "KI at the worst point on the front"), float(k[i]), float(ref[i]), tol=0.06, unit="MPa·√m", formula="Newman & Raju, NASA-TM-85793")
    assert np.abs(k / ref - 1).max() < 0.06


def test_closed_crack_is_not_reported_as_dangerous(tmp_path):
    """受压：J 换算出来仍是一个大正数，只看它会误判"""
    _need_fea()
    s = _run(_study(_box(tmp_path, 50, 10, 50), 50, {"shape": "surface", "center_mm": [0, 0, 0], "depth_mm": 4, "half_length_mm": 4}, FRACTURE, stress=-100, width=50, back=10))
    record_verdict(("裂纹面状态", "crack state"), s["crack_state"], "closed")
    assert s["crack_state"] == "closed" and max(s["front"]["k1_mpa_sqrt_m"]) == 0 and s["k_max_mpa_sqrt_m"] < 0.1
    assert max(s["front"]["j_n_per_mm"]) > 0.2


def test_growth_life_of_a_penny_crack_exact(tmp_path):
    """圆形内裂纹长大：KI = 2σ√(a/π) 是精确解，n = 3 时次数 = 2(a0^−½ − a1^−½) / (C·(2σ/√π)³)。
    裂纹要长到两倍以上：只长到 1.5 倍时终点尺寸主导次数，K 差 1 % 次数就差 7 %，这道题就成了考网格的偶然误差；方块 100 mm，近似无限大体"""
    _need_fea()
    law = {"c": 6.892e-9, "n": 3.0, "source": "标准题"}
    step = [{"id": "g", "type": "crack_growth", "crack": "k", "min_over_max": 0, "cycles_required": 1e5, "growth_step": 0.5}]
    s = _run(_study(_box(tmp_path, 100, 100, 100), 100, {"shape": "embedded", "center_mm": [0, 50, 0], "depth_mm": 3, "half_length_mm": 3}, step, width=100, back=100, size=20,
                    frac={"toughness_mpa_sqrt_m": 10, "toughness_basis": "标准题", "growth": law}))
    q = 200 / math.sqrt(math.pi) / 1000 ** .5                      # K = q·√a
    a1 = (10 / q) ** 2
    ref = 2 * (3 ** -.5 - a1 ** -.5) / (law["c"] * q ** 3)
    record(("长到断裂韧度的循环次数", "cycles to reach the toughness"), s["cycles"], ref, tol=0.05, formula="2(a0^-1/2 - a1^-1/2)/(C(2σ/√π)^3)")
    assert s["cycles"] == pytest.approx(ref, rel=0.05) and math.sqrt(math.prod(s["critical_size_mm"])) == pytest.approx(a1, rel=0.03)      # 长成微椭圆，按等面积半径比


def test_growth_life_against_newman_raju(tmp_path):
    """参照公式是拟合的（自称误差约 5 %），K 差 2 % 寿命就差 6 %：容差取 8 %；精确的核对看上一题"""
    _need_fea()
    law = {"c": 6.892e-9, "n": 3.0, "source": "标准题"}
    step = [{"id": "g", "type": "crack_growth", "crack": "k", "min_over_max": 0, "cycles_required": 1e5, "growth_step": 0.5, "inspection_factor": 3}]
    s = _run(_study(_box(tmp_path, 50, 10, 50), 50, {"shape": "surface", "center_mm": [0, 0, 0], "depth_mm": 3, "half_length_mm": 4.5}, step, width=50, back=10,
                    frac={"toughness_mpa_sqrt_m": 11, "toughness_basis": "标准题", "growth": law}))
    ref = FR.grow({"min_over_max": 0, "growth_step": 0.02}, 3, 4.5, law, 11, _nr_solver())
    record(("长到断裂韧度的循环次数", "cycles to reach the toughness"), s["cycles"], ref["cycles"], tol=0.08, formula="∫da/(C·ΔK^n), Newman & Raju")
    assert s["end"] == "critical" and s["cycles"] == pytest.approx(ref["cycles"], rel=0.08)
    assert s["critical_size_mm"][0] == pytest.approx(ref["points"][-1]["size"][0], rel=0.05)
    assert s["inspection_interval_cycles"] == pytest.approx(s["cycles"] / 3, rel=1e-4) and _items(s)["扩展寿命"]["verdict"] == "pass"


def test_plastic_limit_of_a_cracked_bar(tmp_path):
    """理想弹塑性拉伸：极限在“净截面屈服”附近（下限 0.95，上限 1.155 是平面应变的约束系数）"""
    _need_fea()
    sy = 355.0                                             # 45-QT
    step = [{"id": "f", "type": "fracture", "crack": "k", "limit_load": {"method": "compute", "time_limit_s": 900}}]
    s = _run(_study(_box(tmp_path, 20, 10, 40), 40, {"shape": "surface", "center_mm": [0, 0, 0], "depth_mm": 5, "half_length_mm": 5}, step, size=4, width=20, back=10,
                    frac={"toughness_mpa_sqrt_m": 60, "toughness_basis": "标准题"}))
    net = sy * (1 - math.pi * 25 / 2 / 200) / 100
    f = s["limit_load"]["factor"]
    assert 0.95 * net < f < 1.155 * sy / 100
    assert s["fad"]["lr"] == pytest.approx(1 / f, rel=1e-5) and s["load_margin"] > 1 and s["fad"]["kr"] == pytest.approx(s["k_max_mpa_sqrt_m"] / 60, rel=1e-4)


def test_face_numbers_survive_when_the_crack_cuts_a_narrow_face(tmp_path):
    """裂纹切断一条窄的圆角面：面会重新编号，载荷和支承必须还在原来的面上"""
    _need_fea()

    def build(o):
        v = o.addBox(0, 0, 0, 40, 10, 10)
        o.synchronize()
        import gmsh
        e = next(t for _d, t in gmsh.model.getEntities(1) if np.allclose(o.getCenterOfMass(1, t), (20, 0, 10)))
        o.fillet([v], [e], [1.5])
    step = _write(tmp_path / "f.step", build)
    f = _faces(step)
    st = {"format": "fea-study/1", "name": "f16", "bodies": [{"id": "b", "step_path": step, "material": "45-QT"}],
          "supports": [{"type": "fixed", "body": "b", "faces": [_plane(f, 0, 0)]}], "loads": [{"type": "force", "body": "b", "faces": [_plane(f, 0, 40)], "vector_n": [5000, 0, 0]}],
          "cracks": [{"id": "k", "body": "b", "shape": "surface", "center_mm": [20, 0.44, 9.56], "depth_mm": 3, "half_length_mm": 3, "size_basis": "标准题"}], "steps": FRACTURE,
          "mesh": {"size_mm": 4}}
    s = _run(st)
    assert s["applied_force_n"] == pytest.approx([5000, 0, 0], abs=1e-2) and _items(s)["反力平衡"]["verdict"] == "pass"
    assert abs(s["crack"]["normal"][0]) > 0.999 and s["crack"]["normal_source"] == "principal"     # 法向自动取最大主应力方向
    assert s["crack"]["nominal_stress_mpa"] == pytest.approx(50, rel=0.05) and s["crack_state"] == "open"


def test_crack_that_does_not_fit_is_refused(tmp_path):
    _need_fea()
    step = _box(tmp_path, 50, 10, 50)
    for crk, word in (({"shape": "surface", "center_mm": [0, 0, 0], "depth_mm": 11, "half_length_mm": 11}, "穿透"),
                      ({"shape": "surface", "center_mm": [0, 5, 0], "depth_mm": 2, "half_length_mm": 2}, "请点在表面上"),
                      ({"shape": "embedded", "center_mm": [0, 2, 0], "depth_mm": 3, "half_length_mm": 3}, "碰到了表面"),
                      ({"shape": "surface", "center_mm": [0, 0, 0], "depth_mm": 2, "half_length_mm": 2, "normal": [0, 1, 0]}, "平行")):
        r = analysis.run("fea", _study(step, 50, crk, FRACTURE, width=50, back=10))
        assert r["status"] != "ok" and any(word in m for m in r["messages"]), (word, r["messages"])


def test_law_in_library_reaches_the_result():
    law = CG.get("7075-T651-LT")
    g = FR.grow({"min_over_max": 0.1}, 3, 3, law, None, _nr_solver(s=150))
    assert g["end"] == "data" and g["range"] == CG.trusted_range(law, 0.1)
