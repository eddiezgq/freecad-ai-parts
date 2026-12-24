"""超弹性（细则-F14 决定 1、2，ADR-0308）。不联网、不调用 LLM。

参考值：
- 不可压缩方块单轴、等双轴、平面拉伸：由应变能直接求的名义应力（本文件里另写闭式，不用被测模块的数值求导）；
- 平面应变厚壁筒 neo-Hookean，内半径 a → k·a：p = G ∫ (λ² − λ⁻²) dr / r，λ = r / R（不可压缩）；
- 圆柱压平板（线接触、平面应变）：Hertz，逼近量 δ = F/(πE′)·(2 ln(4R/b) − 1)，b = √(4FR/(πE′))，E′ = E/(1 − ν²)。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis.fea import hyper as HY
from analysis.fea import trust
from analysis.fea.study import StudyInvalid, validate
from tests.test_fea_bench import _need_fea, _write
from tests.verification import record

MR = {"name": "MR", "model": "mooney_rivlin", "c10_mpa": 0.16, "c01_mpa": 0.04, "source": "标准题用的参数，非真实材料"}
NH = {"name": "NH", "model": "neo_hookean", "c10_mpa": 0.5, "source": "标准题用的参数，非真实材料"}
YE = {"name": "YE", "model": "yeoh", "c10_mpa": 0.17, "c20_mpa": -0.002, "c30_mpa": 5e-5, "source": "标准题用的参数，非真实材料"}
OG = {"name": "OG", "model": "ogden", "source": "标准题用的参数，非真实材料",
      "ogden": [{"mu_mpa": 0.3, "alpha": 1.3}, {"mu_mpa": 0.0012, "alpha": 5.0}, {"mu_mpa": -0.01, "alpha": -2.0}]}


def _closed_uniaxial(h, x):
    if h["model"] == "ogden":
        return sum(2 * t["mu_mpa"] / t["alpha"] * (x ** (t["alpha"] - 1) - x ** (-t["alpha"] / 2 - 1)) for t in h["ogden"])
    i1 = x * x + 2 / x
    d1 = h["c10_mpa"] + 2 * h.get("c20_mpa", 0) * (i1 - 3) + 3 * h.get("c30_mpa", 0) * (i1 - 3) ** 2
    return 2 * (x - x ** -2) * (d1 + h.get("c01_mpa", 0) / x)


def _compressible_uniaxial(h, x, k):
    """体积模量 k 时的单轴名义应力：W = W̄(λ̄) + k/2·(J − 1)²，横向应力为 0（对横向伸长比取极小），再对 λ 求导"""
    def w(l1):
        def tot(lt):
            j = l1 * lt * lt
            return float(HY.energy(h, l1 / j ** (1 / 3), lt / j ** (1 / 3))) + k / 2 * (j - 1) ** 2
        lo, hi = 0.8 * l1 ** -0.5, 1.2 * l1 ** -0.5
        for _ in range(200):
            a, b = lo + (hi - lo) * 0.382, lo + (hi - lo) * 0.618
            lo, hi = (lo, b) if tot(a) < tot(b) else (a, hi)
        return tot((lo + hi) / 2)
    return (w(x + 1e-3) - w(x - 1e-3)) / 2e-3


def _faces(p):
    return analysis.run("fea", {"analysis": "faces", "step_path": p})["data"]["faces"]


def _run(p, hyper, supports, loads=(), size=1.0, **kw):
    st = {"format": "fea-study/1", "name": "rubber", "bodies": [{"id": "r", "step_path": p, "hyperelastic": hyper}],
          "supports": supports, "loads": list(loads), "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": size},
          "checks": {"convergence": False}}
    st.update(kw)
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"][0]


def _item(s, name):
    return next(i for i in s["trust"]["items"] if i["name"] == name)


def _sup(f, **kw):
    return {"type": "displacement", "body": "r", "faces": [f], **kw}


def _cube(tmp_path):
    p = _write(tmp_path / "c.step", lambda o: o.addBox(0, 0, 0, 10, 10, 10))
    f = _faces(p)
    at = lambda i, v: next(x["id"] for x in f if abs(x["center"][i] - v) < 1e-6)
    return p, [_sup(at(0, 0), ux_mm=0), _sup(at(1, 0), uy_mm=0), _sup(at(2, 0), uz_mm=0)], at


def _force(s):
    return max(np.linalg.norm(r["force_n"]) for r in s["support_reactions"])


@pytest.mark.parametrize("h", [NH, MR, YE, OG], ids=lambda h: h["model"])
def test_nominal_stress_matches_closed_form(h):
    for x in (0.6, 0.9, 1.2, 2.0, 4.0):
        assert float(HY.nominal(h, "uniaxial", x)) == pytest.approx(_closed_uniaxial(h, x), rel=1e-6)


@pytest.mark.parametrize("h", [NH, MR, YE, OG], ids=lambda h: h["model"])
def test_block_in_tension(tmp_path, h):
    """10 mm 方块拉到 2 倍：反力 / 原截面积对解析的名义应力 ≤ 0.5 %（体积模量取剪切模量的 100 倍，参考值计入体积变化）"""
    _need_fea()
    p, sym, at = _cube(tmp_path)
    k = 100 * HY.shear_modulus(h)
    s = _run(p, {**h, "stretch_range": [0.5, 3.0], "bulk_modulus_mpa": k}, [*sym, _sup(at(2, 10), uz_mm=10.0)], size=8)
    ref = _compressible_uniaxial(h, 2.0, k)
    assert ref == pytest.approx(_closed_uniaxial(h, 2.0), rel=0.02)
    got = _force(s) / 100
    record((f"超弹性方块拉到 2 倍（{HY.NAMES[h['model']]}）", f"hyperelastic block stretched to 2x ({HY.NAMES[h['model']]})"), got, ref, tol=0.005,
           formula="P = dW/dλ, σt = 0")
    assert got == pytest.approx(ref, rel=0.005)
    assert s["rubber"][0]["stretch_max"] == pytest.approx(2.0, rel=1e-3)
    assert _item(s, "材料适用范围")["verdict"] == trust.PASS
    assert "safety_factor" not in s


def _tube_pressure(g, a, b, k):
    r = np.linspace(k * a, math.sqrt(b * b + (k * k - 1) * a * a), 20001)
    lam = r / np.sqrt(r * r - (k * k - 1) * a * a)
    return g * float(np.trapezoid((lam ** 2 - lam ** -2) / r, r))


@pytest.mark.parametrize("element", ["tet", "hex"])
def test_thick_tube_expanded(tmp_path, element):
    """橡胶厚壁筒（a = 10、b = 20，平面应变）内壁加压：内壁位移代回闭式解得到的压力对所加压力。
    六面体用 1000 倍体积模量，四面体填 1000 倍会按 100 倍算并说明"""
    _need_fea()

    def geo(o):
        t = o.cut([(3, o.addCylinder(0, 0, 0, 0, 0, 3, 20))], [(3, o.addCylinder(0, 0, 0, 0, 0, 3, 10))])[0]
        o.intersect(t, [(3, o.addBox(0, 0, 0, 30, 30, 3))])
    p = _write(tmp_path / "t.step", geo)
    f = _faces(p)
    pl = [x for x in f if x["kind"] == "plane"]
    inner = next(x["id"] for x in f if x["kind"] == "cylinder" and abs(x["radius_mm"] - 10) < 1e-6)
    sup = [_sup(x["id"], **{k: 0}) for x in pl for i, k in enumerate(("ux_mm", "uy_mm")) if abs(x["center"][i]) < 1e-6]
    sup += [_sup(x["id"], uz_mm=0) for x in pl if abs(abs(x["normal"][2]) - 1) < 1e-6]
    q = 0.3
    s = _run(p, {**NH, "bulk_modulus_mpa": 1000.0, "stretch_range": [0.3, 3]}, sup,
             [{"type": "pressure", "body": "r", "faces": [inner], "value_mpa": q}], size=2.0,
             mesh={"size_mm": 2.0, **({"element": "hex"} if element == "hex" else {})})
    row = s["rubber"][0]
    assert row["element"] == element and row["bulk_origin"] == ("given" if element == "hex" else "capped")
    # 载荷按原面积、原方向加：换算成变形后内壁上的真实压力 q / k（平面应变，k = 变形后 / 原内半径）
    k = 1 + s["u_max_mm"] / 10
    got, tol = _tube_pressure(1.0, 10, 20, k) * k, 0.02 if element == "tet" else 0.01
    record((f"橡胶厚壁筒受内压（{'六面体' if element == 'hex' else '四面体'}）", f"rubber thick tube under internal pressure ({element})"), got, q, tol=tol,
           formula="p = G∫(λ² − λ⁻²)dr/r")
    assert got == pytest.approx(q, rel=tol)
    if element == "tet":
        assert _item(s, "体积模量的影响")["verdict"] == trust.PASS
        assert any("静水压力会振荡" in n for n in s["trust"]["notes"])


def test_bonded_thin_pad_needs_real_bulk_modulus(tmp_path):
    """粘牢的薄橡胶垫（形状系数大）：四面体按 100 倍体积模量算，减半后反力变化大 → 未知"""
    _need_fea()
    p = _write(tmp_path / "pad.step", lambda o: o.addBox(0, 0, 0, 30, 30, 2))
    f = _faces(p)
    at = lambda i, v: next(x["id"] for x in f if abs(x["center"][i] - v) < 1e-6)
    s = _run(p, {**NH, "stretch_range": [0.5, 2]},
             [_sup(at(0, 0), ux_mm=0), _sup(at(1, 0), uy_mm=0), _sup(at(2, 0), ux_mm=0, uy_mm=0, uz_mm=0), _sup(at(2, 2), ux_mm=0, uy_mm=0, uz_mm=-0.05)],
             size=2.5)
    it = _item(s, "体积模量的影响")
    assert it["verdict"] == trust.UNKNOWN and "六面体" in it["fix"]
    assert s["trust"]["verdict"] != trust.PASS


def test_round_cord_pressed_by_flat_plate(tmp_path):
    """O 形圈截面（直径 6 mm，四分之一，平面应变）被钢板压 2 %：压缩力对 Hertz 线接触解 ≤ 3 %"""
    _need_fea()

    def cord(o):
        c = o.addCylinder(0, 0, 0, 0, 0, 1, 3)
        o.intersect([(3, c)], [(3, o.addBox(0, 0, 0, 5, 5, 1))])
    a = _write(tmp_path / "cord.step", cord)
    b = _write(tmp_path / "plate.step", lambda o: o.addBox(0, 3, 0, 4, 1, 1))
    fa, fb = _faces(a), _faces(b)
    cyl = next(x["id"] for x in fa if x["kind"] == "cylinder")
    comp = 0.06

    def sup(body, faces, i, v, **kw):
        return [{"type": "displacement", "body": body, "faces": [x["id"]], **kw} for x in faces if x["kind"] == "plane" and abs(x["center"][i] - v) < 1e-6]
    s = {"format": "fea-study/1", "name": "cord", "bodies": [{"id": "cord", "step_path": a, "hyperelastic": {**NH, "stretch_range": [0.5, 2]}},
                                                            {"id": "plate", "step_path": b, "material": "45-QT"}],
         "supports": [*sup("cord", fa, 0, 0, ux_mm=0), *sup("cord", fa, 1, 0, uy_mm=0), *sup("cord", fa, 2, 0, uz_mm=0), *sup("cord", fa, 2, 1, uz_mm=0),
                      *sup("plate", fb, 1, 4, ux_mm=0, uy_mm=-comp, uz_mm=0)],
         "loads": [], "connections": [{"type": "contact", "id": "c", "a": {"body": "cord", "faces": [cyl]},
                                       "b": {"body": "plate", "faces": [x["id"] for x in fb if abs(x["center"][1] - 3) < 1e-6]}}],
         "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": 0.45}, "checks": {"convergence": False}}
    r = analysis.run("fea", s)
    assert r["status"] == "ok", r["messages"]
    st = r["data"]["steps"][0]
    got = 2 * abs(st["support_reactions"][-1]["force_n"][1])
    k = 100.0
    nu = (3 * k - 2) / (6 * k + 2)
    es = 9 * k / (3 * k + 1) / (1 - nu * nu)

    def approach(f):
        return f / (math.pi * es) * (2 * math.log(4 * 3 / math.sqrt(4 * f * 3 / (math.pi * es))) - 1)
    lo, hi = 1e-4, 5.0
    for _ in range(80):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if approach(mid) < comp else (lo, mid)
    record(("橡胶圆条被平板压 2 %", "rubber cord pressed 2 % by a flat plate"), got, lo, tol=0.03, formula="Hertz")
    assert got == pytest.approx(lo, rel=0.03)


def _data(h, modes, lam):
    return [{"mode": m, "points": [{"stretch": float(x), "nominal_stress_mpa": float(HY.nominal(h, m, x))} for x in lam]} for m in modes]


def test_fit_recovers_known_parameters():
    r = HY.fit(_data(MR, HY.PATHS, np.linspace(1.1, 3, 12)))
    m = next(x for x in r["models"] if x["model"] == "mooney_rivlin")
    assert m["c10_mpa"] == pytest.approx(0.16, rel=1e-3) and m["c01_mpa"] == pytest.approx(0.04, rel=1e-3)
    assert r["models"][r["recommended"]]["model"] == "mooney_rivlin"
    o = next(x for x in HY.fit(_data(OG, HY.PATHS, np.linspace(1.1, 3, 12)))["models"] if x["terms"] == 3)
    assert sorted(t["alpha"] for t in o["ogden"]) == pytest.approx([-2.0, 1.3, 5.0], rel=1e-3)


def test_fit_rejects_bad_data():
    with pytest.raises(ValueError, match="太少"):
        HY.fit([{"mode": "uniaxial", "points": [{"stretch": 1.0, "nominal_stress_mpa": 0.0}, {"stretch": 1.1, "nominal_stress_mpa": 0.1}]}])
    with pytest.raises(ValueError, match="正负号"):
        HY.fit([{"mode": "uniaxial", "points": [{"stretch": x, "nominal_stress_mpa": 0.1} for x in (0.8, 1.2, 1.4)]}])


def test_instability_found_and_reported():
    """C01 < 0 的 Mooney–Rivlin（只拟合单轴数据时常见）：双轴很早就失稳；进了失稳区不判通过"""
    bad = {**MR, "c10_mpa": 0.25, "c01_mpa": -0.05}
    st = HY.stability(bad)
    assert 1.5 < st["equibiaxial"]["tension"] < 1.8 and all(v is None for m in HY.stability(MR).values() for v in m.values())
    from analysis.fea import nlmat

    lam = np.array([[1.9, 1.9, 1 / 1.9 ** 2], [1.2, 1.2, 1 / 1.44]])
    items = nlmat.rubber_items({**bad, "stretch_range": [0.2, 3]}, lam, {"stretch_max": 1.9})
    assert items[0]["name"] == "材料稳定性" and items[0]["verdict"] == trust.UNKNOWN


def test_data_coverage():
    """只有单轴拉伸数据：单轴受力在范围内通过、超出范围未知；双轴受力没有依据、未知"""
    from analysis.fea import nlmat

    h = {**MR, "test_data": _data(MR, ["uniaxial"], [1.2, 1.5, 2.0])}

    def verdict(rows):
        return next(i for i in nlmat.rubber_items(h, np.array(rows, float), {"stretch_max": 1.0}) if i["name"] == "试验数据范围")["verdict"]
    assert verdict([[1.8, 1.8 ** -0.5, 1.8 ** -0.5]]) == trust.PASS
    assert verdict([[2.4, 2.4 ** -0.5, 2.4 ** -0.5]]) == trust.UNKNOWN
    assert verdict([[1.5, 1.5, 1.5 ** -2]]) == trust.UNKNOWN
    assert nlmat.rubber_items(MR, np.array([[1.1, 1.0, 1 / 1.1]]), {"stretch_max": 1.1})[1]["verdict"] == trust.UNKNOWN      # 什么范围都没给


def test_rubber_refused_with_unsupported_steps():
    base = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "b", "step_path": "b.step", "hyperelastic": MR}],
            "supports": [{"type": "fixed", "body": "b", "faces": [1]}],
            "loads": [{"type": "force", "body": "b", "faces": [2], "vector_n": [0, 0, 1]}], "steps": [{"id": "s", "type": "static"}]}
    validate(base)
    with pytest.raises(StudyInvalid, match="超弹性"):
        validate({**base, "steps": [{"id": "m", "type": "modal"}]})
    with pytest.raises(StudyInvalid, match="密度"):
        validate({**base, "loads": [{"type": "gravity", "body": "b", "acceleration_m_s2": [0, 0, -9.81]}]})
