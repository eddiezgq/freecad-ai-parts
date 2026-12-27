"""转子动力学（细则-F18，ADR-0344）。不联网、不调用 LLM。

参考值：Nelson & McVaugh (1976) 转子的公开临界转速（ANSYS 验证手册 VM247），以及独立写的梁—刚性盘模型 tests/rotor_beam.py
（它自己先对公开值核过）。"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

import analysis
from analysis.common import materials
from analysis.fea import geomcheck
from analysis.fea import rotor as R
from analysis.fea.study import StudyInvalid, validate
from tests import rotor_beam as RB
from tests.test_fea_bench import _faces, _need_fea, _write
from tests.verification import record, record_verdict

RHO = 7.85e-9
AXIS = {"origin_mm": [0, 0, 0], "dir": [0, 0, 1]}
DISC = {"m": RHO * math.pi * 100 ** 2 * 20}                       # 钢盘 φ200 × 20
DISC.update(ip=DISC["m"] * 100 ** 2 / 2, idd=DISC["m"] * (3 * 100 ** 2 + 20 ** 2) / 12)


def _shaft(tmp_path, seg, name="shaft.step", shape="round"):
    """阶梯轴，沿 z；seg = [(z0, z1, 内径, 外径)]"""
    def build(o):
        vs = []
        for a, b, di, do in seg:
            v = (3, o.addCylinder(0, 0, a, 0, 0, b - a, do / 2) if shape == "round" else o.addBox(-do / 2, -do / 2, a, do, do, b - a))
            if di:
                v = o.cut([v], [(3, o.addCylinder(0, 0, a, 0, 0, b - a, di / 2))])[0][0]
            vs.append(v)
        if len(vs) > 1:
            o.fuse(vs[:1], vs[1:])
    return _write(tmp_path / name, build)


def _at(step, z, kind):
    ids = [f["id"] for f in _faces(step) if f["kind"] == kind and abs(f["center"][2] - z) < 0.05]
    assert ids, (z, kind)
    return ids


def _attachment(faces, off=0.0, **drop):
    a = {"body": "s", "faces": faces, "label": "盘", "mass_kg": DISC["m"] * 1e3, "polar_inertia_kg_m2": DISC["ip"] * 1e-3,
         "diametral_inertia_kg_m2": DISC["idd"] * 1e-3, "offset_mm": off}
    return {k: v for k, v in a.items() if k not in drop}


def _study(step, rotor, *, fixed=None, bearings=(), size=8.0, conv=False, material="Q235"):
    return {"format": "fea-study/1", "name": "f18", "bodies": [{"id": "s", "step_path": step, "material": material}],
            "supports": [{"type": "fixed", "body": "s", "faces": fixed}] if fixed else [],
            **({"connections": [{"type": "bearing", "id": n, "a": {"body": "s", "faces": f}, "axis_dir": [0, 0, 1],
                                 **({"radial_stiffness_n_per_mm": k} if k else {})} for n, f, k in bearings]} if bearings else {}),
            "steps": [{"id": "r", "type": "rotor", "axis": AXIS, **rotor}], "mesh": {"size_mm": size}, "checks": {"convergence": conv}}


def _run(st):
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"][0]


def _items(s):
    return {i["name"]: i["verdict"] for i in s["trust"]["items"]}


def _rpm(s, way=None):
    return [c["rpm"] for c in s["criticals"] if way in (None, c["whirl"])]


# ---------- 参考解与纯计算 ----------

def test_beam_reference_against_published_criticals():
    """参考解先要站得住：对公开值（公开解不计剪切）前 5 阶 ≤ 1 %"""
    b = RB.Beam(RB.NELSON_SEG, RB.NELSON_E, RB.NELSON_RHO, h=3, shear=False).disc(**RB.NELSON_DISC)
    for z in RB.NELSON_BEARINGS:
        b.bearing(z, np.eye(2) * RB.NELSON_K)
    assert np.allclose(b.criticals()[:5], RB.NELSON_CRITICALS[:5], rtol=0.01)


def _model(kx=1000.0, ky=1000.0, m=0.01, ip=0.0, idd=1.0, kt=1e6, kc=0.0, c=0.0):
    """刚性盘在各向弹簧上：4 个自由度，有手算解"""
    M, K, G = np.diag([m, m, idd, idd]), np.diag([kx, ky, kt, kt]).astype(float), np.zeros((4, 4))
    K[0, 1], K[1, 0] = kc, -kc
    G[2, 3], G[3, 2] = ip, -ip
    L = np.zeros((4, 4))
    L[0, 1], L[1, 0], L[2, 3], L[3, 2] = m, -m, idd, -idd
    return R.Model(M, K, G, np.eye(4) * c, L)


def test_small_model_against_hand_formulas():
    """平动：Ω = √(k/m)；倾斜：正进动 Ω² = kt/(Id − Ip)（薄盘 Ip > Id 时没有），反进动 Ω² = kt/(Id + Ip)"""
    c = _model(ip=0.4).criticals()
    want = sorted([(math.sqrt(1e5), 1), (math.sqrt(1e5), -1), (math.sqrt(1e6 / 0.6), 1), (math.sqrt(1e6 / 1.4), -1)])
    assert np.allclose([x[0] for x in c], [x[0] for x in want], rtol=1e-9)
    assert {round(x[1]) for x in c if abs(x[0] - math.sqrt(1e6 / 0.6)) < 1} == {1}      # 陀螺效应抬高的是正进动
    assert {round(x[1]) for x in c if abs(x[0] - math.sqrt(1e6 / 1.4)) < 1} == {-1}
    thin = _model(ip=2.0, idd=1.0).criticals()
    assert len(thin) == 3 and not any(d > 0.5 and om > 400 for om, d in thin)


def test_only_excited_criticals_count_for_the_margin():
    md = _model(ip=0.4)
    same = R.critical_list(md, False, 2000.0)
    assert [c["excited"] for c in same if c["whirl"] == "backward"] == [False] * sum(c["whirl"] == "backward" for c in same)
    assert all(c["excited"] for c in R.critical_list(_model(1000.0, 500.0), True, 2000.0))
    crit = [{"rpm": 900.0, "whirl": "backward", "excited": False}, {"rpm": 1500.0, "whirl": "forward", "excited": True}]
    assert R.margin(crit, [900.0], 0.2) == {"operating_rpm": [900.0, 900.0], "required_ratio": 0.2, "ratio": 0.4, "nearest_rpm": 1500.0, "verdict": "pass"}
    assert R.margin(crit, [1000.0, 1600.0], 0.2)["verdict"] == "fail"
    assert R.margin(crit, [1000.0, 1600.0], 0.2)["ratio"] == 0
    assert R.margin(crit, [900.0], None)["verdict"] == "unknown"                         # 没填要求：只报距离
    assert R.margin(crit[:1], [900.0], 0.2)["verdict"] == "unknown"
    assert R.margin(crit, None, 0.2) is None


def test_unbalance_response_and_stability_of_a_disc_on_springs():
    """单圆盘（Jeffcott）转子：振幅 = m·e·Ω²/|k − mΩ² + icΩ|；交叉刚度 kc 失稳条件 kc > c·√(k/m)"""
    md = _model(c=0.2)
    om, me = 250.0, 3e-4
    q = md.response(om, me * om ** 2 * np.array([1, -1j, 0, 0]))
    assert R.semi_major(q[0], q[1]) == pytest.approx(me * om ** 2 / abs(1000 - 0.01 * om ** 2 + 0.2j * om), rel=1e-9)
    edge = 0.2 * math.sqrt(1e5)
    assert R.threshold(_model(c=0.2, kc=0.98 * edge), 1000.0) is None
    assert R.threshold(_model(c=0.2, kc=1.02 * edge), 1000.0) == 0.0


def test_campbell_lines_follow_the_mode_through_crossings():
    """倾斜振型的反进动频率随转速下降、穿过平动频率：线要跟着振型走，不能按大小接"""
    sp, lines = R.campbell(_model(kt=2e5, ip=0.9), 1500.0, 500.0)
    tilt = [2e5 + (0.45 * o) ** 2 for o in sp]
    want = np.array([math.sqrt(t) - 0.45 * o for t, o in zip(tilt, sp, strict=True)])
    err = min(np.abs(np.array([w.imag for w in x["w"]]) - want).max() for x in lines)
    assert err < 1e-2 * want[0]
    assert sum(np.ptp([w.imag for w in x["w"]]) < 1e-3 * 316 for x in lines) == 2        # 平动两条不随转速变


def test_grounded_links_hold_a_part():
    """只靠接地轴承、没有别的支承的轴：几何体检不能说“没有约束”（修之前会拦住）"""
    con = {"type": "bearing", "id": "a", "a": {"body": "s", "faces": [1]}, "axis_dir": [0, 0, 1]}
    st = {"bodies": [], "supports": [], "steps": [{"type": "rotor"}], "connections": [con]}
    st["bodies"] = [{"id": "s", "step_path": "x"}]
    real, geomcheck.body = geomcheck.body, lambda *a: {"tolerance_mm": 1e-6}
    try:
        assert geomcheck.check_study(st)[1] == []
        st["connections"] = [{**con, "b": {"body": "t", "faces": [1]}}]
        assert "没连上" in geomcheck.check_study({**st, "bodies": [*st["bodies"], ]})[1][0]
    finally:
        geomcheck.body = real


@pytest.mark.parametrize(("change", "words"), [
    ({"axis": {"origin_mm": [0, 0, 0], "dir": [0, 0, 0]}}, "零向量"),
    ({"axis": {"origin_mm": [0, 0, 0], "dir": [1, 0, 0]}}, "不平行"),
    ({"x_dir": [0, 0, 2]}, "平行"),
    ({"operating_speed_rpm": [9000]}, "最高转速"),
    ({"bearings": [{"connection": "zz", "basis": "x"}]}, "不存在"),
    ({"bearings": [{"connection": "a", "basis": "x"}] * 2}, "写了两遍"),
    ({"unbalance": [{"body": "q", "faces": [1], "unbalance_g_mm": 1}]}, "没有实体"),
])
def test_bad_rotor_input_is_rejected(change, words):
    st = _study("x.step", {"max_speed_rpm": 5000, **change}, bearings=[("a", [1], 100.0), ("b", [2], 100.0)])
    with pytest.raises(StudyInvalid, match=words):
        validate(st)


def test_rotor_study_limits():
    ok = _study("x.step", {"max_speed_rpm": 5000}, bearings=[("a", [1], 100.0), ("b", [2], 100.0)])
    validate(ok)
    two = {**ok, "bodies": [*ok["bodies"], {"id": "h", "step_path": "h.step", "material": "Q235"}]}
    two["connections"] = [{**ok["connections"][0], "b": {"body": "h", "faces": [1]}}, ok["connections"][1]]
    with pytest.raises(StudyInvalid, match="接地"):
        validate(two)
    with pytest.raises(StudyInvalid, match="四面体"):
        validate({**ok, "connections": [], "supports": [{"type": "fixed", "body": "s", "faces": [1]}], "mesh": {"element": "hex"}})


# ---------- 实体网格 ----------

@pytest.fixture(scope="module")
def overhung(tmp_path_factory):
    """悬臂轴 φ20 × 300，端部实心盘 φ200 × 20 画在几何里"""
    _need_fea()
    step = _shaft(tmp_path_factory.mktemp("rotor"), [(0, 300, 0, 20), (300, 320, 0, 200)])
    return _run(_study(step, {"max_speed_rpm": 20000, "operating_speed_rpm": [1450], "required_margin_ratio": 0.2},
                       fixed=_at(step, 0, "plane"), size=12.0, conv=True))


def _overhung_beam():
    return RB.Beam([(0, 300, 0, 20), (300, 320, 0, 200)], fixed0=True)


def test_overhung_disc_against_beam(overhung):
    want = _overhung_beam().criticals()
    b, f = _rpm(overhung, "backward")[0], _rpm(overhung, "forward")[0]
    for name, got, ref in ((("第一阶反进动临界转速", "First backward critical speed"), b, want[0]),
                           (("第一阶正进动临界转速", "First forward critical speed"), f, want[1])):
        record(name, got, ref, tol=0.015, unit="rpm", formula="Timoshenko beam + rigid disc, K x = Ω²(M − iG)x")
        assert got == pytest.approx(ref, rel=0.015)
    top = [x["hz"] for x in overhung["campbell"]["lines"]]
    at20k = _overhung_beam().eigs(20000).imag[:2] / 2 / math.pi
    assert sorted(x[-1] for x in top)[:2] == pytest.approx(list(at20k), rel=0.015)
    assert [x["kind"] for x in overhung["other_modes"]][:1] == ["torsion"]               # 扭转振型单列，不算临界转速
    tors = overhung["other_modes"][0]["hz"] * 60
    assert min(abs(x / tors - 1) for x in _rpm(overhung)) > 0.05
    assert overhung["margin"]["nearest_rpm"] == f and overhung["margin"]["verdict"] == "fail"      # 1450 对 1759 只差 18 %
    it = _items(overhung)
    assert overhung["trust"]["verdict"] == "pass"                                        # 核查都做了、都过了，才给“不够远”的结论
    assert it["是不是回转体"] == it["振型够不够"] == it["积分核对"] == "pass"


def test_disc_as_attachment_matches_the_modelled_disc(overhung, tmp_path):
    step = _shaft(tmp_path, [(0, 300, 0, 20)])
    st = _study(step, {"max_speed_rpm": 20000, "attachments": [_attachment(_at(step, 300, "plane"), 10.0)]}, fixed=_at(step, 0, "plane"))
    s = _run(st)
    for way in ("backward", "forward"):
        got, ref = _rpm(s, way)[0], _rpm(overhung, way)[0]
        record(("临界转速：盘写成附件对画在几何里", "Critical speed: attached disc vs modelled disc"), got, ref, tol=0.02, unit="rpm")
        assert got == pytest.approx(ref, rel=0.02)
        record(("临界转速对梁参考解", "Critical speed vs beam reference"), got, _overhung_beam().criticals()[int(way == "forward")], tol=0.015, unit="rpm")
        assert got == pytest.approx(_overhung_beam().criticals()[int(way == "forward")], rel=0.015)
    del st["steps"][0]["attachments"][0]["polar_inertia_kg_m2"]                          # 惯量没给：不当成零
    s = _run(st)
    assert _items(s)["附件的转动惯量"] == "unknown" and s["trust"]["verdict"] == "unknown"


def test_nelson_mcvaugh_rotor_solid_mesh(tmp_path, monkeypatch):
    """18 段阶梯轴，实体网格对公开值：前 4 阶 ≤ 5 %（实体计入了台阶处的柔度，偏低是对的方向）"""
    _need_fea()
    real = materials.get
    monkeypatch.setattr(materials, "get", lambda i: {**real("Q235"), "elastic_modulus_mpa": RB.NELSON_E, "poisson_ratio": 0.3,
                                                     "density_kg_m3": RB.NELSON_RHO * 1e12} if i == "Q235" else real(i))
    rings = [(z - 1.5, z + 1.5) for z in (RB.NELSON_DISC["z"], *RB.NELSON_BEARINGS)]      # 轴承、盘所在的窄圈，直径大 0.02 mm，好选面
    seg = []
    for a, b, di, do in RB.NELSON_SEG:
        cuts = sorted({a, b, *[x for r in rings for x in r if a < x < b]})
        seg += [(p, q, di, do + (0.02 if any(u - 1e-9 <= p and q <= v + 1e-9 for u, v in rings) else 0))
                for p, q in itertools.pairwise(cuts)]
    step = _shaft(tmp_path, seg)
    d = RB.NELSON_DISC
    s = _run(_study(step, {"max_speed_rpm": 60000, "n_modes": 40,
                           "attachments": [{"body": "s", "faces": _at(step, d["z"], "cylinder"), "mass_kg": d["m"] * 1e3,
                                            "polar_inertia_kg_m2": d["ip"] * 1e-3, "diametral_inertia_kg_m2": d["idd"] * 1e-3}]},
                    bearings=[(f"b{i}", _at(step, z, "cylinder"), RB.NELSON_K) for i, z in enumerate(RB.NELSON_BEARINGS)], size=6.0))
    for i, (got, ref) in enumerate(zip(_rpm(s)[:4], RB.NELSON_CRITICALS, strict=False), 1):
        record((f"第 {i} 个临界转速", f"Critical speed {i}"), got, ref, tol=0.05, unit="rpm", formula="Nelson & McVaugh (1976); VM247")
        assert got == pytest.approx(ref, rel=0.05)


BEARING_SHAFT = [(0, 10, 0, 18), (10, 290, 0, 20), (290, 310, 0, 22), (310, 490, 0, 20), (490, 500, 0, 18)]


def test_unequal_bearings_and_unbalance_against_beam(tmp_path):
    """两端轴承两个方向刚度不同、带阻尼：正、反进动都会被激起来；离开共振处的振幅"""
    step = _shaft(tmp_path, BEARING_SHAFT)
    kx, ky, c = 2000.0, 1000.0, 0.05
    brg = [{"connection": n, "basis": "标准题", "k_xx_n_per_mm": kx, "k_yy_n_per_mm": ky, "c_xx_n_s_per_mm": c, "c_yy_n_s_per_mm": c} for n in "ab"]
    mid = _at(step, 300, "cylinder")
    s = _run(_study(step, {"max_speed_rpm": 12000, "operating_speed_rpm": [2000], "bearings": brg, "attachments": [_attachment(mid)],
                           "unbalance": [{"body": "s", "faces": mid, "unbalance_g_mm": 100.0}]},
                    bearings=[("a", _at(step, 5, "cylinder"), None), ("b", _at(step, 495, "cylinder"), None)]))
    b = RB.Beam(BEARING_SHAFT).disc(300, DISC["m"], DISC["ip"], DISC["idd"])
    for z in (5, 495):
        b.bearing(z, np.diag([kx, ky]), np.eye(2) * c)
    for i, (got, ref) in enumerate(zip(_rpm(s)[:3], b.criticals(), strict=False), 1):
        record((f"第 {i} 个临界转速", f"Critical speed {i}"), got, ref, tol=0.03, unit="rpm", formula="Timoshenko beam + rigid disc + springs")
        assert got == pytest.approx(ref, rel=0.03)
    assert s["anisotropic"] and all(x["excited"] for x in s["criticals"])
    p = {x["name"]: x for x in s["response"]["places"]}
    got, ref = p["1"]["at_operating_um"][0], b.orbit(2000, 300, 1e-4, 300) * 1e3
    record(("2000 转/分时盘处的振幅", "Orbit semi-major axis at the disc, 2000 rpm"), got, ref, tol=0.03, unit="µm", formula="(K − Ω²M + iΩ(C + ΩG))q = F")
    assert got == pytest.approx(ref, rel=0.03)
    assert p["a"]["force_at_operating_n"][0] > 0
    assert s["stability"]["stable_to_max"]
    assert "轴承刚度" not in _items(s)


def test_cross_coupling_instability_speed_against_beam(tmp_path):
    """交叉刚度推着反进动走：反进动频率随转速下降，降到 kc/c 以下就失稳"""
    seg = [(0, 10, 0, 18), (10, 190, 0, 20), (190, 200, 0, 22), (200, 400, 0, 20)]
    step = _shaft(tmp_path, seg)
    k, c, zs = 5000.0, 0.5, (5, 195)
    b = RB.Beam(seg).disc(400, DISC["m"], DISC["ip"], DISC["idd"], 10)
    for z in zs:
        b.bearing(z, np.eye(2) * k)
    kc = -c * 0.8 * b.eigs(1e-3).imag[0]
    b2 = RB.Beam(seg).disc(400, DISC["m"], DISC["ip"], DISC["idd"], 10)
    for z in zs:
        b2.bearing(z, [[k, kc], [-kc, k]], np.eye(2) * c)
    want = b2.unstable_from(1.0, 12000.0)
    brg = [{"connection": n, "basis": "标准题", "k_xx_n_per_mm": k, "k_yy_n_per_mm": k, "k_xy_n_per_mm": kc, "k_yx_n_per_mm": -kc,
            "c_xx_n_s_per_mm": c, "c_yy_n_s_per_mm": c} for n in "ab"]
    s = _run(_study(step, {"max_speed_rpm": 12000, "bearings": brg, "attachments": [_attachment(_at(step, 400, "plane"), 10.0)]},
                    bearings=[(n, _at(step, z, "cylinder"), None) for n, z in zip("ab", zs, strict=True)]))
    got = s["stability"]["threshold_rpm"]
    record(("失稳转速", "Onset speed of instability"), got, want, tol=0.05, unit="rpm", formula="max Re λ(Ω) = 0")
    assert got == pytest.approx(want, rel=0.05)
    assert min(x["log_decrement"][-1] for x in s["campbell"]["lines"]) < 0


def test_missing_stiffness_and_square_shaft_are_unknown(tmp_path):
    """轴承刚度没给、不是回转体：都不能给“通过”"""
    step = _shaft(tmp_path, BEARING_SHAFT)
    s = _run(_study(step, {"max_speed_rpm": 30000, "operating_speed_rpm": [100], "required_margin_ratio": 0.2},
                    bearings=[("a", _at(step, 5, "cylinder"), None), ("b", _at(step, 495, "cylinder"), None)], conv=True))
    it = _items(s)
    record_verdict(("轴承刚度没给", "Bearing stiffness missing"), it.get("轴承刚度"), "unknown")
    assert it.get("轴承刚度") == "unknown" and it["网格收敛"] == "pass"
    assert s["margin"]["verdict"] == "unknown"
    sq = _shaft(tmp_path, [(0, 300, 0, 20)], "sq.step", "square")
    s = _run(_study(sq, {"max_speed_rpm": 20000}, fixed=_at(sq, 0, "plane")))
    record_verdict(("方轴不是回转体", "Square shaft is not axisymmetric"), _items(s)["是不是回转体"], "unknown")
    assert _items(s)["是不是回转体"] == "unknown"


def test_unsupported_rotor_is_refused(tmp_path):
    """只有一个轴承：轴会倾倒，不能给临界转速"""
    _need_fea()
    step = _shaft(tmp_path, BEARING_SHAFT)
    r = analysis.run("fea", _study(step, {"max_speed_rpm": 5000}, bearings=[("a", _at(step, 5, "cylinder"), 2000.0)]))
    assert r["status"] != "ok" and "没有被支承住" in "".join(r["messages"])
