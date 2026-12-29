"""有限元 F11（细则-F11 PR ③）：按面给温度、带入热分析的温度场、参考温度、温度相关材料。不联网、不调用 LLM。

参考值与出处：
- 直杆两端不同温度、自由：线性温度场与热应变相容，应力为零；伸长 = ∫αΔT dx = α·L·(ΔT₁ + ΔT₂)/2。
- 两端固定的杆、上下表面不同温度：杆的轴向应变、曲率都被约束，侧面自由 → 跨中 σx = −Eα(T − T_ref)（逐点单向受压）。
- 厚壁圆筒内外不同温度（稳态，ln r 分布）：Timoshenko & Goodier《Theory of Elasticity》§ 151，
  σθ(r) = EαΔT / (2(1−ν)ln(b/a)) · [1 − ln(b/r) − a²/(b²−a²)·(b²/r² + 1)·ln(b/a)]，ΔT = Ta − Tb（两端 uz = 0 时 σr、σθ 不变）。
- 6061-T6 拉杆均匀 150 ℃：伸长 = FL/(E₁₅₀A) + α₁₅₀(150 − 20)L，E₁₅₀、α₁₅₀ 按材料温度表插值；温度超出表 → 未知。
"""

from __future__ import annotations

import json
import math

import pytest

import analysis
from analysis.common import materials
from analysis.fea import study as S
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.verification import record

STEEL = "45-QT"                     # 温度表：E 在 20–100 ℃ 为常数（EN 1993-1-2 k_E = 1）；线膨胀没有温度表 → 室温值
E, ALPHA, NU = 210000.0, 1.12e-5, 0.30


def _run(st):
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"][0]


def test_at_temperature_lookup():
    m = materials.get("6061-T6")
    assert materials.at_temperature(m, "elastic_modulus_mpa", 150) == pytest.approx(68900 * 0.93, abs=1)
    assert materials.at_temperature(m, "yield_strength_mpa", 100) == 262
    assert materials.at_temperature(m, "elastic_modulus_mpa", 400) is None            # 表到 350 ℃，不外推
    assert materials.at_temperature(materials.get("40Cr-QT"), "yield_strength_mpa", 80) is None   # 没有温度表、不是室温
    assert materials.at_temperature(materials.get("40Cr-QT"), "yield_strength_mpa", 20) == 540


def test_validation_static_only():
    st = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "A", "step_path": "a.step", "material": STEEL}],
          "supports": [{"type": "fixed", "body": "A", "faces": [1]}],
          "loads": [{"type": "face_temperature", "body": "A", "faces": [2], "temperature_c": 90}],
          "steps": [{"id": "s1", "type": "static"}]}
    S.validate(st)
    with pytest.raises(S.StudyInvalid, match="只用于静力"):
        S.validate({**st, "steps": [{"id": "m", "type": "modal", "n_modes": 3}]})
    with pytest.raises(S.StudyInvalid, match="均匀温升"):
        S.validate({**st, "loads": st["loads"] + [{"type": "temperature", "body": "A", "delta_t_k": 10}]})


def test_bar_linear_temperature_free(tmp_path):
    """两端 20 ℃ 与 100 ℃，其余自由：应力≈0，伸长 = α·L·40。沿杆长的温度梯度让截面翘曲（ux 含 −0.4α(y² + z²)），
    所以 x 向不能整面限位：x = 0 面只给极软的弹性支承挡刚体位移，y、z 两个对称面只限法向（与翘曲相容）"""
    _need_fea()
    A = _write(tmp_path / "bar.step", lambda o: o.addBox(0, 0, 0, 100, 10, 10))
    f = _faces(A)
    st = {"format": "fea-study/1", "name": "t1", "bodies": [{"id": "A", "step_path": A, "material": STEEL}],
          "supports": [{"type": "elastic_support", "body": "A", "faces": [_plane(f, 0, 0)], "stiffness_n_per_mm3": 1e-6},
                       {"type": "displacement", "body": "A", "faces": [_plane(f, 1, 0)], "uy_mm": 0},
                       {"type": "displacement", "body": "A", "faces": [_plane(f, 2, 0)], "uz_mm": 0}],
          "loads": [{"type": "face_temperature", "body": "A", "faces": [_plane(f, 0, 0)], "temperature_c": 20},
                    {"type": "face_temperature", "body": "A", "faces": [_plane(f, 0, 100)], "temperature_c": 100}],
          "probes": [{"id": "start", "point_mm": [0, 5, 5]}, {"id": "end", "point_mm": [100, 5, 5]}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 5}, "checks": {"convergence": False}}
    s = _run(st)
    assert s["vm_max_mpa"] < 0.05
    pr = {p["id"]: p for p in s["probes"]}
    assert pr["end"]["u_mm"][0] - pr["start"]["u_mm"][0] == pytest.approx(ALPHA * 100 * 40, rel=0.005)
    t = s["temperatures"][0]
    assert (t["t_min_c"], t["t_max_c"]) == (pytest.approx(20), pytest.approx(100))
    items = {x["name"]: x for x in s["trust"]["items"]}
    assert items["温度相关性能"]["verdict"] == "pass"


def test_bar_clamped_through_thickness(tmp_path):
    """两端固定，上表面 100 ℃、下表面 20 ℃：跨中上表面 σx = −Eα·80，下表面 ≈ 0"""
    _need_fea()
    A = _write(tmp_path / "bar.step", lambda o: o.addBox(0, 0, 0, 200, 10, 10))
    f = _faces(A)
    st = {"format": "fea-study/1", "name": "t2", "bodies": [{"id": "A", "step_path": A, "material": STEEL}],
          "supports": [{"type": "fixed", "body": "A", "faces": [_plane(f, 0, 0), _plane(f, 0, 200)]}],
          "loads": [{"type": "face_temperature", "body": "A", "faces": [_plane(f, 2, 10)], "temperature_c": 100},
                    {"type": "face_temperature", "body": "A", "faces": [_plane(f, 2, 0)], "temperature_c": 20}],
          "probes": [{"id": "top", "point_mm": [100, 5, 10]}, {"id": "bot", "point_mm": [100, 5, 0]}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 2.5}, "checks": {"convergence": False}}
    s = _run(st)
    pr = {p["id"]: p for p in s["probes"]}
    record(("两端固定、上热下冷的杆：热面轴向应力", "clamped bar heated on top: axial stress at the hot face"), pr["top"]["stress_mpa"]["xx"],
           -E * ALPHA * 80, tol=0.02, unit="MPa", formula="−EαΔT")
    assert pr["top"]["stress_mpa"]["xx"] == pytest.approx(-E * ALPHA * 80, rel=0.02)
    assert abs(pr["bot"]["stress_mpa"]["xx"]) < 0.02 * E * ALPHA * 80


A_IN, B_OUT, LZ = 20.0, 40.0, 20.0


def _hoop(r, dt):
    lab = math.log(B_OUT / A_IN)
    c = E * ALPHA * dt / (2 * (1 - NU) * lab)
    return c * (1 - math.log(B_OUT / r) - A_IN ** 2 / (B_OUT ** 2 - A_IN ** 2) * (B_OUT ** 2 / r ** 2 + 1) * lab)


def _tube(tmp_path):
    def build(o):
        c1 = o.addCylinder(0, 0, 0, 0, 0, LZ, B_OUT)
        c2 = o.addCylinder(0, 0, 0, 0, 0, LZ, A_IN)
        box = o.addBox(0, 0, 0, B_OUT + 1, B_OUT + 1, LZ)
        t, _ = o.cut([(3, c1)], [(3, c2)])
        o.intersect(t, [(3, box)])
    return _write(tmp_path / "tube.step", build)


def _cyl_faces(step):
    """四分之一圆筒：内、外圆柱面按半径分"""
    fs = _faces(step)
    inner = [f["id"] for f in fs if f["kind"] == "cylinder" and abs(f["radius_mm"] - A_IN) < 1e-6]
    outer = [f["id"] for f in fs if f["kind"] == "cylinder" and abs(f["radius_mm"] - B_OUT) < 1e-6]
    return fs, inner, outer


def _tube_study(step, fs, loads):
    return {"format": "fea-study/1", "name": "t3", "bodies": [{"id": "A", "step_path": step, "material": STEEL}],
            "supports": [{"type": "displacement", "body": "A", "faces": [_plane(fs, 0, 0)], "ux_mm": 0},
                         {"type": "displacement", "body": "A", "faces": [_plane(fs, 1, 0)], "uy_mm": 0},
                         {"type": "displacement", "body": "A", "faces": [_plane(fs, 2, 0), _plane(fs, 2, LZ)], "uz_mm": 0}],
            "loads": loads,
            "probes": [{"id": "in", "point_mm": [A_IN, 0, LZ / 2]}, {"id": "out", "point_mm": [B_OUT, 0, LZ / 2]}],
            "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 2.0}, "checks": {"convergence": False}}


def test_thick_cylinder_faces_and_field(tmp_path):
    """内壁 100 ℃、外壁 20 ℃：按面给温度、先算稳态热再带温度场，两种给法的环向应力都对 Timoshenko 解 ≤ 2 %，彼此 ≤ 1 %"""
    _need_fea()
    step = _tube(tmp_path)
    fs, inner, outer = _cyl_faces(step)
    assert inner and outer
    s1 = _run(_tube_study(step, fs, [{"type": "face_temperature", "body": "A", "faces": inner, "temperature_c": 100},
                                     {"type": "face_temperature", "body": "A", "faces": outer, "temperature_c": 20}]))
    th = analysis.run("thermal", {"step_path": step, "material": STEEL, "mesh": {"size_mm": 3.0},
                                  "thermal": [{"type": "temperature", "faces": inner, "value_c": 100},
                                              {"type": "temperature", "faces": outer, "value_c": 20}]})
    assert th["status"] == "ok", th["messages"]
    src = tmp_path / "thermal.result.json"
    src.write_text(json.dumps(th, ensure_ascii=False), encoding="utf-8")
    s2 = _run(_tube_study(step, fs, [{"type": "temperature_field", "body": "A", "source": str(src)}]))
    for s, how in ((s1, ("按面给温度", "face temperatures")), (s2, ("带入热分析的温度场", "mapped temperature field"))):
        pr = {p["id"]: p for p in s["probes"]}
        record((f"厚壁圆筒内壁环向热应力（{how[0]}）", f"thick cylinder, hoop thermal stress at the bore ({how[1]})"), pr["in"]["stress_mpa"]["yy"],
               _hoop(A_IN, 80), tol=0.02, unit="MPa", formula="Timoshenko & Goodier §151")
        assert pr["in"]["stress_mpa"]["yy"] == pytest.approx(_hoop(A_IN, 80), rel=0.02)
        assert pr["out"]["stress_mpa"]["yy"] == pytest.approx(_hoop(B_OUT, 80), rel=0.02)
    p1 = {p["id"]: p for p in s1["probes"]}
    p2 = {p["id"]: p for p in s2["probes"]}
    assert p2["in"]["stress_mpa"]["yy"] == pytest.approx(p1["in"]["stress_mpa"]["yy"], rel=0.01)
    assert s2["temperatures"][0]["source"] == "field"


def test_field_source_refusals(tmp_path):
    from analysis.fea import thermal_field as TF
    p = tmp_path / "x.json"
    p.write_text(json.dumps({"module": "thermal", "status": "ok", "setup": {"transient": {"duration_s": 10}}, "data": {}}))
    with pytest.raises(ValueError, match="瞬态"):
        TF.load_source(str(p))
    p.write_text(json.dumps({"module": "fea", "status": "ok"}))
    with pytest.raises(ValueError, match="热分析"):
        TF.load_source(str(p))
    with pytest.raises(ValueError, match="找不到"):
        TF.load_source(str(tmp_path / "none.json"))


def _rod(tmp_path, dt):
    A = _write(tmp_path / "rod.step", lambda o: o.addBox(0, 0, 0, 100, 10, 10))
    f = _faces(A)
    st = {"format": "fea-study/1", "name": "t4", "bodies": [{"id": "A", "step_path": A, "material": "6061-T6"}],
          "supports": [{"type": "displacement", "body": "A", "faces": [_plane(f, 0, 0)], "ux_mm": 0},
                       {"type": "displacement", "body": "A", "faces": [_plane(f, 1, 0)], "uy_mm": 0},
                       {"type": "displacement", "body": "A", "faces": [_plane(f, 2, 0)], "uz_mm": 0}],
          "loads": [{"type": "temperature", "body": "A", "delta_t_k": dt},
                    {"type": "force", "body": "A", "faces": [_plane(f, 0, 100)], "vector_n": [5000, 0, 0]}],
          "probes": [{"id": "end", "point_mm": [100, 5, 5]}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 5}, "checks": {"convergence": False}}
    return _run(st)


def test_rod_6061_at_150c(tmp_path):
    """均匀 150 ℃ 的 6061-T6 拉杆：伸长对手算 ≤ 0.5 %；安全系数按 150 ℃ 的屈服强度"""
    _need_fea()
    s = _rod(tmp_path, 130.0)
    m = materials.get("6061-T6")
    e150 = materials.at_temperature(m, "elastic_modulus_mpa", 150)
    a150 = materials.at_temperature(m, "thermal_expansion_per_k", 150)
    u = 5000 * 100 / (e150 * 100) + a150 * 130 * 100
    assert s["probes"][0]["u_mm"][0] == pytest.approx(u, rel=0.005)
    fy = materials.at_temperature(m, "yield_strength_mpa", 150)
    assert s["strength_mpa"] == pytest.approx(fy, rel=1e-3)                # 关了收敛核查，可信度未知时不给安全系数，看强度与温度信息
    assert s["temperatures"][0]["safety_factor"] == pytest.approx(fy / 50.0, rel=0.02)
    assert s["temperatures"][0]["t_max_c"] == pytest.approx(150)


def test_rod_6061_out_of_table_unknown(tmp_path):
    """升到 400 ℃：模量、强度都超出 6061-T6 的温度表 → 温度相关性能“未知”，不给安全系数"""
    _need_fea()
    s = _rod(tmp_path, 380.0)
    items = {x["name"]: x for x in s["trust"]["items"]}
    assert items["温度相关性能"]["verdict"] == "unknown"
    assert s.get("safety_factor") is None and s["temperatures"][0].get("safety_unknown")


def test_temperature_result_lines():
    from freecad_addon.fc import fem_results as R
    st = {"temperatures": [{"id": "A", "source": "faces", "t_min_c": 20.0, "t_max_c": 90.0, "safety_factor": 2.5,
                            "at_temperature_c": 88.0, "strength_mpa": 262.0, "table": True},
                           {"id": "B", "source": "uniform", "t_min_c": 60.0, "t_max_c": 60.0, "table": False}]}
    a, b = R.temperature_lines(st)
    assert a == "实体 A：按面温度插值，20–90 ℃；安全系数 2.5（88 ℃ 处，强度 262 MPa）"
    assert b == "实体 B：均匀温升，60–60 ℃；材料没有温度表，按室温性能"
