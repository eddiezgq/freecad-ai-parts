"""有限元 F11（细则-F11 PR ②）：螺栓连接（不建螺栓实体）、拧紧力矩换算、松脱与强度核查、截面合力探针。不联网、不调用 LLM。

参考值与出处：
- 螺栓分担外载：Shigley《Mechanical Engineering Design》第 8 章（螺栓接头的刚度与外载分配）——C = kb /(kb + km)，
  螺栓力 Fb = F0 + C·P，被连件 Fm = F0 − (1 − C)·P，P ≥ F0 /(1 − C) 时分开。本题被连件是两块等截面方块（四分之一模型，
  对称面上只限法向位移），压缩应力均匀，km = E·A /(L1 + L2) 精确；kb = E·As / Lc。
- 拧紧力矩：F0 = T /(K·d)（Shigley 第 8 章 式 8-27）。
- 应力截面积：As = π/4·(d − 0.9382 P)²（ISO 898-1）；M8×1.25 → 36.6 mm²（Bossard F.004 表）。
- 截面合力：悬臂梁（两段绑定）端部力 P，中间截面的剪力 = P、弯矩 = P·a（静定，静力平衡）。
"""

from __future__ import annotations

import math

import pytest

import analysis
from analysis.fea import bolts as BT
from analysis.fea import study as S
from tests.test_fea_bench import _faces, _need_fea, _plane, _write

STEEL = "45-QT"
E_STEEL = 210000.0          # 45-QT 的弹性模量（材料库）


# ---------- 纯计算 ----------

def test_torque_to_preload_and_stress_area():
    c = {"nominal_diameter_mm": 8, "tightening_torque_nm": 25, "torque_coefficient": 0.2, "pitch_mm": 1.25}
    assert BT.preload_n(c) == pytest.approx(25000 / (0.2 * 8), rel=1e-12)
    assert BT.preload_n({"preload_n": 12000}) == 12000
    assert BT.stress_area_mm2(c) == pytest.approx(36.6, abs=0.05)          # 表值 36.6
    assert BT.stress_area_mm2({**c, "stress_area_mm2": 36.6}) == 36.6


def test_proof_stress_table():
    assert BT.proof_stress("10.9", 8)["proof_stress_mpa"] == 830
    assert BT.proof_stress("8.8", 16)["proof_stress_mpa"] == 580
    assert BT.proof_stress("8.8", 20)["proof_stress_mpa"] == 600
    assert BT.proof_stress("9.8", 20) is None                               # 表里 9.8 只到 d ≤ 16
    assert BT.proof_stress(None, 8) is None


def test_strength_and_loosening_verdicts():
    base = {"id": "b1", "stress_area_mm2": 36.6, "nominal_diameter_mm": 8, "preload_n": 15000, "force_n": 16000}
    assert BT.strength(base)["verdict"] == "unknown"                         # 没给等级
    r = BT.strength({**base, "property_class": "10.9"})
    assert r["verdict"] == "unknown" and r["utilization_axial"] == pytest.approx(16000 / 36.6 / 830, rel=1e-3)
    r = BT.strength({**base, "property_class": "10.9", "tightening_torque_nm": 25})
    ds = math.sqrt(4 * 36.6 / math.pi)
    tau = 16 * 25000 / (math.pi * ds ** 3)
    assert r["utilization"] == pytest.approx(math.hypot(16000 / 36.6, math.sqrt(3) * tau) / 830, rel=1e-3)
    assert BT.strength({**base, "property_class": "4.6", "tightening_torque_nm": 25})["verdict"] == "fail"
    assert BT.loosening(base)["verdict"] == "unknown"                        # 没有接触，判不了
    assert BT.loosening({**base, "residual_clamp_n": 5000})["verdict"] == "pass"
    assert BT.loosening({**base, "residual_clamp_n": 0.0})["verdict"] == "fail"


def _study(**kw):
    st = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "A", "step_path": "a.step", "material": STEEL},
                                                          {"id": "B", "step_path": "b.step", "material": STEEL}],
          "supports": [{"type": "fixed", "body": "B", "faces": [1]}],
          "loads": [{"type": "force", "body": "A", "faces": [2], "vector_n": [0, 0, 1]}],
          "steps": [{"id": "s1", "type": "static"}],
          "connections": [{"type": "bolt", "id": "m8", "head": {"body": "A", "faces": [2]}, "thread": {"body": "B", "faces": [1]},
                           "nominal_diameter_mm": 8, "pitch_mm": 1.25, "material": STEEL, "preload_n": 10000}]}
    st.update(kw)
    return st


def test_bolt_validation():
    S.validate(_study())
    bad = _study()
    bad["connections"][0]["thread"]["body"] = "A"
    with pytest.raises(S.StudyInvalid, match="不同的实体"):
        S.validate(bad)
    with pytest.raises(S.StudyInvalid, match="屈曲"):
        S.validate(_study(steps=[{"id": "s1", "type": "buckling", "n_modes": 2}]))


def test_new_fields_accepted():
    """ADR-0281 过渡期结束：温度（PR ③）、疲劳（PR ④）都已接上，写了不再报“还没实现”"""
    S.validate(_study(reference_temperature_c=25,
                      loads=[{"type": "face_temperature", "body": "A", "faces": [2], "temperature_c": 90}]))
    S.validate(_study(fatigue={"loading": "fully_reversed", "cycles_required": 1e6, "surface_factor": 0.9, "size_factor": 0.9}))


# ---------- 求解器算例 ----------

W, H1, H2 = 20.0, 15.0, 15.0          # 方块截面 W×W（四分之一模型的一角在原点），上块高 H1、下块高 H2


def _joint(tmp_path, p_n, contact=True, **bolt):
    A = _write(tmp_path / "A.step", lambda o: o.addBox(0, 0, H2, W, W, H1))
    B = _write(tmp_path / "B.step", lambda o: o.addBox(0, 0, 0, W, W, H2))
    fa, fb = _faces(A), _faces(B)
    sym = [{"type": "displacement", "body": k, "faces": [_plane(f, 0, 0)], "ux_mm": 0} for k, f in (("A", fa), ("B", fb))] + \
          [{"type": "displacement", "body": k, "faces": [_plane(f, 1, 0)], "uy_mm": 0} for k, f in (("A", fa), ("B", fb))]
    conn = {"type": "contact", "id": "c1", "a": {"body": "A", "faces": [_plane(fa, 2, H2)]}, "b": {"body": "B", "faces": [_plane(fb, 2, H2)]}} \
        if contact else {"type": "bonded", "id": "c1", "a": {"body": "A", "faces": [_plane(fa, 2, H2)]}, "b": {"body": "B", "faces": [_plane(fb, 2, H2)]}}
    b = {"type": "bolt", "id": "m8", "head": {"body": "A", "faces": [_plane(fa, 2, H1 + H2)]}, "thread": {"body": "B", "faces": [_plane(fb, 2, 0)]},
         "nominal_diameter_mm": 8, "pitch_mm": 1.25, "material": STEEL, "property_class": "10.9",
         "tightening_torque_nm": 25, "torque_coefficient": 0.2, **bolt}
    st = {"format": "fea-study/1", "name": "f11b",
          "bodies": [{"id": "A", "step_path": A, "material": STEEL}, {"id": "B", "step_path": B, "material": STEEL}],
          "supports": [{"type": "displacement", "body": "B", "faces": [_plane(fb, 2, 0)], "uz_mm": 0}, *sym],
          "loads": [{"type": "force", "body": "A", "faces": [_plane(fa, 2, H1 + H2)], "vector_n": [0, 0, p_n]}],
          "connections": [conn, b], "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 10.0},
          "checks": {"convergence": False}}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    return s, next(x for x in s["bolts"] if x["id"] == "m8"), {x["name"]: x for x in s["trust"]["items"]}


def _hand(p_n):
    f0 = 25000 / (0.2 * 8)
    as_ = math.pi / 4 * (8 - 0.9382 * 1.25) ** 2
    kb = E_STEEL * as_ / (H1 + H2)
    km = E_STEEL * W * W / (H1 + H2)
    c = kb / (kb + km)
    return f0, f0 + c * p_n, f0 - (1 - c) * p_n, kb


def test_bolt_joint_shigley(tmp_path):
    """外载 5 kN（未分开）：螺栓工作力、剩余夹紧力对 Shigley 手算 ≤ 3 %"""
    _need_fea()
    _s, b, items = _joint(tmp_path, 5000.0)
    f0, fb, fm, kb = _hand(5000.0)
    assert b["preload_n"] == pytest.approx(f0, rel=1e-9)
    assert b["axial_stiffness_n_per_mm"] == pytest.approx(kb, rel=1e-6)
    assert b["force_n"] == pytest.approx(fb, rel=0.03)
    assert b["residual_clamp_n"] == pytest.approx(fm, rel=0.03)
    assert b["force_n"] - b["residual_clamp_n"] == pytest.approx(5000.0, rel=0.01)       # 头部一侧的力平衡
    assert items["螺栓松脱"]["verdict"] == "pass"
    assert items["反力平衡"]["verdict"] == "pass", items["反力平衡"]
    assert b["strength"]["proof_stress_mpa"] == 830


def test_bolt_joint_separates(tmp_path):
    """外载 20 kN > F0 /(1 − C) ≈ 17 kN：被连件分开，判松脱不通过；螺栓承担全部外载"""
    _need_fea()
    s, b, items = _joint(tmp_path, 20000.0)
    assert items["螺栓松脱"]["verdict"] == "fail"
    assert b["residual_clamp_n"] <= 1e-3 * b["preload_n"]
    assert b["force_n"] == pytest.approx(20000.0, rel=0.01)
    assert s["trust"]["verdict"] == "fail"


def test_bolt_joint_bonded_loosening_unknown(tmp_path):
    """被连件绑定：剩余夹紧力判不了 → 松脱未知（不判通过）"""
    _need_fea()
    _s, b, items = _joint(tmp_path, 5000.0, contact=False)
    assert "residual_clamp_n" not in b
    assert items["螺栓松脱"]["verdict"] == "unknown"
    assert b["preload_n"] == pytest.approx(15625.0, rel=1e-9)
    # 线性模型两步相加（细则-F11 PR ⑤）：没分开时绑定与接触的螺栓工作力一样（Shigley 手算 ≤ 3 %）；以前绑定的第二步读成 k·u_adj
    _f0, fb, _fm, _kb = _hand(5000.0)
    assert b["force_n"] == pytest.approx(fb, rel=0.03)
    assert items["反力平衡"]["verdict"] == "pass", items["反力平衡"]


def test_bolt_bonded_unloaded_keeps_preload(tmp_path):
    """绑定的接头不加外载：螺栓力就是预紧力（以前读成 k·u_adj，大 9 %）"""
    _need_fea()
    _s, b, _items = _joint(tmp_path, 0.0, contact=False)
    assert b["force_n"] == pytest.approx(b["preload_n"], rel=1e-6)


def test_section_probe_cantilever(tmp_path):
    """悬臂梁 100 × 10 × 10，两段在 x = 50 绑定，端部向下 100 N：固定段在 x = 50 的面上传过来的力 (0, 0, −100)、
    对面形心的力矩 (0, 100 × 50, 0)；固定面探针 = 支承反力 (0, 0, 100)、力矩 (0, −100 × 100, 0)"""
    _need_fea()
    A = _write(tmp_path / "A.step", lambda o: o.addBox(0, 0, 0, 50, 10, 10))
    B = _write(tmp_path / "B.step", lambda o: o.addBox(50, 0, 0, 50, 10, 10))
    fa, fb = _faces(A), _faces(B)
    st = {"format": "fea-study/1", "name": "f11p",
          "bodies": [{"id": "A", "step_path": A, "material": STEEL}, {"id": "B", "step_path": B, "material": STEEL}],
          "supports": [{"type": "fixed", "body": "A", "faces": [_plane(fa, 0, 0)]}],
          "loads": [{"type": "force", "body": "B", "faces": [_plane(fb, 0, 100)], "vector_n": [0, 0, -100]}],
          "connections": [{"type": "bonded", "a": {"body": "A", "faces": [_plane(fa, 0, 50)]}, "b": {"body": "B", "faces": [_plane(fb, 0, 50)]}}],
          "probes": [{"id": "mid", "section": {"body": "A", "faces": [_plane(fa, 0, 50)]}},
                     {"id": "root", "section": {"body": "A", "faces": [_plane(fa, 0, 0)]}}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 2.5}, "checks": {"convergence": False}}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    pr = {p["id"]: p for p in r["data"]["steps"][0]["probes"]}
    assert pr["mid"]["force_n"] == pytest.approx([0, 0, -100], abs=0.5)
    assert pr["mid"]["moment_nmm"][1] == pytest.approx(5000, rel=5e-3)
    assert pr["root"]["force_n"] == pytest.approx([0, 0, 100], abs=0.5)
    assert pr["root"]["moment_nmm"][1] == pytest.approx(-10000, rel=5e-3)


def test_section_probe_single_body(tmp_path):
    """单个实体的悬臂梁：固定面探针 = 支承反力"""
    _need_fea()
    A = _write(tmp_path / "A.step", lambda o: o.addBox(0, 0, 0, 100, 10, 10))
    fa = _faces(A)
    st = {"format": "fea-study/1", "name": "f11p1", "bodies": [{"id": "A", "step_path": A, "material": STEEL}],
          "supports": [{"type": "fixed", "body": "A", "faces": [_plane(fa, 0, 0)]}],
          "loads": [{"type": "force", "body": "A", "faces": [_plane(fa, 0, 100)], "vector_n": [0, 0, -100]}],
          "probes": [{"id": "root", "section": {"body": "A", "faces": [_plane(fa, 0, 0)]}}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 2.5}, "checks": {"convergence": False}}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    pr = r["data"]["steps"][0]["probes"][0]
    assert pr["force_n"] == pytest.approx([0, 0, 100], abs=0.5)
    assert pr["moment_nmm"][1] == pytest.approx(-10000, rel=5e-3)


def test_result_lines_for_bolts_and_sections():
    """结果对象上的“螺栓”“截面”两栏文字（FreeCAD 结果对象属性；不需要 FreeCAD）"""
    from freecad_addon.fc import fem_results as R
    st = {"bolts": [{"id": "m8", "kind": "connector", "preload_n": 15625.0, "force_n": 16044.2, "increment_n": 419.2,
                     "residual_clamp_n": 11044.2, "loosening": {"verdict": "pass"},
                     "strength": {"utilization": 0.9875, "verdict": "pass"}},
                    {"id": "m6", "kind": "connector", "preload_n": 8000.0, "force_n": 8100.0, "increment_n": 100.0,
                     "loosening": {"verdict": "unknown"}, "strength": {"utilization_axial": 0.5, "verdict": "unknown"}}],
          "probes": [{"id": "mid", "kind": "section", "force_n": [0, 0, -100], "moment_nmm": [0, 5000, 0]},
                     {"id": "p1", "point_mm": [0, 0, 0]}]}
    b = R.bolt_lines(st)
    assert b[0] == "螺栓 m8：预紧力 1.562e+04 N，工作力 1.604e+04 N（增量 419.2 N），剩余夹紧力 1.104e+04 N；保证应力利用率 98.8 %；松脱通过，强度通过"
    assert "—（被连件绑定，判不了）" in b[1] and "50.0 %（只算轴向）" in b[1] and "松脱未知" in b[1]
    assert R.section_lines(st) == ["截面 mid：合力 (0, 0, -100) N，对面形心的合力矩 (0, 5000, 0) N·mm"]


def test_four_bolts_share_flange_face(tmp_path):
    """法兰一整圈端面上 4 颗螺栓（头部面共用、螺纹一侧各选螺纹孔圆柱面）：各螺栓的孔轴落在各自孔心、预紧力都是给定值，
    对称拉开时 4 颗工作力相同、都比预紧力大（被连件绑定：线性、算得快；剩余夹紧力判不了，松脱未知）"""
    _need_fea()
    holes = [(15, 15), (45, 15), (15, 45), (45, 45)]

    def plate(z0, r):
        def build(o):
            b = o.addBox(0, 0, z0, 60, 60, 10)
            cs = [(3, o.addCylinder(x, y, z0, 0, 0, 10, r)) for x, y in holes]
            o.cut([(3, b)], cs)
        return build
    A = _write(tmp_path / "A.step", plate(10, 3.3))                     # M6 通孔 Ø6.6
    B = _write(tmp_path / "B.step", plate(0, 3.4))
    fa, fb = _faces(A), _faces(B)
    cyl_b = {(round(f["center"][0]), round(f["center"][1])): f["id"] for f in fb if f["kind"] == "cylinder"}
    conns = [{"type": "bonded", "id": "c1", "a": {"body": "A", "faces": [_plane(fa, 2, 10)]}, "b": {"body": "B", "faces": [_plane(fb, 2, 10)]}}]
    for k, (x, y) in enumerate(holes):
        conns.append({"type": "bolt", "id": f"m6_{k}", "head": {"body": "A", "faces": [_plane(fa, 2, 20)]},
                      "thread": {"body": "B", "faces": [cyl_b[(x, y)]]}, "nominal_diameter_mm": 6, "pitch_mm": 1.0,
                      "material": STEEL, "property_class": "8.8", "preload_n": 8000})
    st = {"format": "fea-study/1", "name": "f11b4",
          "bodies": [{"id": "A", "step_path": A, "material": STEEL}, {"id": "B", "step_path": B, "material": STEEL}],
          "supports": [{"type": "fixed", "body": "B", "faces": [_plane(fb, 2, 0)]},
                       {"type": "displacement", "body": "A", "faces": [_plane(fa, 0, 0)], "ux_mm": 0},
                       {"type": "displacement", "body": "A", "faces": [_plane(fa, 1, 0)], "uy_mm": 0}],
          "loads": [{"type": "force", "body": "A", "faces": [_plane(fa, 2, 20)], "vector_n": [0, 0, 6000]}],
          "connections": conns, "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 8.0},
          "checks": {"convergence": False}}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    bs = {b["id"]: b for b in r["data"]["steps"][0]["bolts"]}
    for k, (x, y) in enumerate(holes):
        b = bs[f"m6_{k}"]
        assert b["point_mm"][0] == pytest.approx(x, abs=0.05) and b["point_mm"][1] == pytest.approx(y, abs=0.05)
        assert abs(b["axis"][2]) == pytest.approx(1.0, abs=1e-6)
        assert b["preload_n"] == 8000
    fs = [b["force_n"] for b in bs.values()]
    assert max(fs) - min(fs) < 0.02 * max(fs) and min(fs) > 8000
    assert all(b["loosening"]["verdict"] == "unknown" for b in bs.values())
