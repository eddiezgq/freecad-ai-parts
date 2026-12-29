"""有限元 F4（细则-F4 PR ③）：连接单元——弹簧、衬套、轴承、关节。不联网、不调用 LLM。

参考值与出处（每题都是静定的，连接上的力由静力平衡唯一确定，相对运动 = 力 / 刚度）：
- 弹簧：两块钢之间一根弹簧，拉力 F → 相对位移 F/k（胡克定律）。
- 衬套：板只靠衬套挂在固定块上，端部力 → 衬套受力 F、力矩 F·a，相对位移、转角 = 刚度矩阵求逆；衬套远软于板时，
  板端位移 = 刚体运动（平移 + 转角 × 力臂），板自身弯曲 FL³/3EI 只占 0.2 % 以下。
- 轴承：阶梯轴两端轴承（可转、可偏摆）、中间均布载荷 → 简支梁跨中挠度，按变截面梁的单位载荷法积分（弯曲 + 剪切，
  Timoshenko 剪切系数 κ = 6(1+ν)/(7+6ν)，Cowper 1966）；对比把轴承位夹死。
- 转动关节 + 弹簧：杆绕关节轴的力矩平衡 → 弹簧力 = F·a/b；关节在绕轴方向不受力矩。
- 移动 / 圆柱 / 球铰 / 固定：被放开的方向由衬套承担（相对运动 = 力 / 刚度），被锁住的方向相对运动 ≈ 0、关节承担其余的力。
"""

from __future__ import annotations

import numpy as np
import pytest

import analysis
from analysis.fea import links as LK
from analysis.fea import study as S
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.verification import record

STEEL = "45-QT"
E_STEEL = 210000.0          # 45-QT 的弹性模量（材料库），算参考值用
NU = 0.3


# ---------- 纯计算 ----------

def test_frame_and_dofs():
    F = LK.frame([0, 0, 2], [1, 0, 1])
    assert F == pytest.approx(np.eye(3))
    F, tr, ro = LK.dofs({"type": "joint", "kind": "revolute", "axis_dir": [0, 1, 0]})
    assert F[2] == pytest.approx([0, 1, 0]) and tr == [LK.LOCK] * 3 and ro == [LK.LOCK, LK.LOCK, None]
    _F, tr, ro = LK.dofs({"type": "bearing", "axis_dir": [1, 0, 0]})
    assert tr == [LK.LOCK, LK.LOCK, None] and ro == [None] * 3          # 轴向缺省放开；转动、偏摆不限
    _F, tr, _ro = LK.dofs({"type": "bearing", "axis_dir": [1, 0, 0], "radial_stiffness_n_per_mm": 5e4, "axial": "fixed"})
    assert tr == [5e4, 5e4, LK.LOCK]
    _F, tr, ro = LK.dofs({"type": "bushing", "translational_stiffness_n_per_mm": [1, 0, 3],
                          "rotational_stiffness_nmm_per_rad": [0, 5, 0]})
    assert tr == [1.0, None, 3.0] and ro == [None, 5.0, None]


def test_side_operator_recovers_rigid_motion():
    """面上节点按刚体运动（平移 t + 小转角 θ）走，算子给出的连接点平移、转角就是 t + θ×(p−c) 与 θ"""
    rng = np.random.default_rng(1)
    P = {i + 1: p for i, p in enumerate(rng.uniform(-5, 5, (12, 3)))}
    w = {n: 1 / 12 for n in P}
    t, th, p = np.array([0.1, -0.2, 0.05]), np.array([1e-3, -2e-3, 5e-4]), np.array([3.0, 1.0, -2.0])
    nodes, A, info = LK.side_operator(w, P, p)
    u = np.concatenate([t + np.cross(th, P[n] - info["centroid"]) for n in nodes])
    g = A @ u
    assert g[3:] == pytest.approx(th, rel=1e-9) and g[:3] == pytest.approx(t + np.cross(th, p - info["centroid"]), rel=1e-9)


def test_grounded_spring_preload_refused():
    st = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "b1", "step_path": "a.step", "material": STEEL}],
          "supports": [{"type": "fixed", "body": "b1", "faces": [1]}], "loads": [],
          "steps": [{"id": "s1", "type": "static"}],
          "connections": [{"type": "spring", "a": {"body": "b1", "faces": [2]}, "direction": [0, 0, 1],
                           "stiffness_n_per_mm": 10, "preload_n": 5}]}
    with pytest.raises(S.StudyInvalid, match="预载方向不定"):
        S.validate(st)


def test_link_item_flags_soft_lock():
    ok = [{"id": "j1", "locked_slip_mm": 1e-5}]
    assert LK.link_item(ok, 2.0)["verdict"] == "pass"
    assert LK.link_item([{"id": "j1", "locked_slip_mm": 0.05}], 2.0)["verdict"] == "unknown"
    assert LK.link_item([], 2.0) is None


# ---------- 求解器算例 ----------

def _run(bodies, supports, loads, connections, size, **kw):
    st = {"format": "fea-study/1", "name": "f4l",
          "bodies": [{"id": i, "step_path": p, "material": STEEL} for i, p in bodies],
          "supports": supports, "loads": loads, "connections": connections,
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": size}, "checks": {"convergence": False}}
    st.update(kw)
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    v = {x["name"]: x["verdict"] for x in s["trust"]["items"]}
    assert v.get("反力平衡") == "pass", s["trust"]
    if connections:
        assert v.get("连接单元") == "pass", s["trust"]
    return s


def _link(s, i):
    return next(x for x in s["links"] if x["id"] == i)


def _base(tmp_path, box=(-10, -10, 0, 130, 40, 10)):
    A = _write(tmp_path / "A.step", lambda o: o.addBox(*box))
    fa = _faces(A)
    return A, {"type": "fixed", "body": "A", "faces": [_plane(fa, 2, 0)]}, _plane(fa, 2, 10)


def test_spring_between_blocks(tmp_path):
    """两块钢之间一根弹簧（k = 1000 N/mm），拉力 100 N → 相对位移 0.1 mm"""
    _need_fea()
    A, fix, top = _base(tmp_path, (0, 0, 0, 30, 30, 10))
    B = _write(tmp_path / "B.step", lambda o: o.addBox(5, 5, 12, 20, 20, 10))
    fb = _faces(B)
    s = _run([("A", A), ("B", B)],
             [fix, {"type": "displacement", "body": "B", "faces": [_plane(fb, 0, 5)], "ux_mm": 0},
              {"type": "displacement", "body": "B", "faces": [_plane(fb, 1, 5)], "uy_mm": 0}],
             [{"type": "force", "body": "B", "faces": [_plane(fb, 2, 22)], "vector_n": [0, 0, 100]}],
             [{"type": "spring", "id": "k1", "a": {"body": "B", "faces": [_plane(fb, 2, 12)]}, "b": {"body": "A", "faces": [top]},
               "direction": [0, 0, 1], "stiffness_n_per_mm": 1000}], 4.0)
    k = _link(s, "k1")
    record(("弹簧两端的相对位移", "relative displacement across the spring"), k["relative_translation_mm"][2], 0.1, tol=1e-3, unit="mm", formula="F/k")
    assert k["relative_translation_mm"][2] == pytest.approx(0.1, rel=1e-3)
    assert k["force_n"][2] == pytest.approx(-100, rel=1e-3)


def test_bushing_hanging_plate(tmp_path):
    """板（80×10×20）只靠衬套挂在固定块上，板端向下 50 N：衬套受 50 N、力矩 50 × 80 = 4000 N·mm"""
    _need_fea()
    A, fix, top = _base(tmp_path, (-10, 0, 0, 100, 30, 10))
    B = _write(tmp_path / "B.step", lambda o: o.addBox(0, 10, 12, 80, 10, 20))
    fb = _faces(B)
    kt, kr = 50.0, 1e5
    s = _run([("A", A), ("B", B)], [fix],
             [{"type": "force", "body": "B", "faces": [_plane(fb, 0, 80)], "vector_n": [0, 0, -50]}],
             [{"type": "bushing", "id": "bu", "a": {"body": "B", "faces": [_plane(fb, 0, 0)]}, "b": {"body": "A", "faces": [top]},
               "translational_stiffness_n_per_mm": [kt, kt, kt], "rotational_stiffness_nmm_per_rad": [kr, kr, kr]}], 4.0)
    bu = _link(s, "bu")
    assert bu["force_n"] == pytest.approx([0, 0, 50], abs=1e-3)
    assert bu["moment_nmm"] == pytest.approx([0, -4000, 0], abs=0.05)
    dz, th = -50 / kt, 4000 / kr                               # 刚度矩阵求逆
    record(("衬套的相对位移", "bushing relative displacement"), bu["relative_translation_mm"][2], dz, tol=1e-3, unit="mm", formula="F/k")
    record(("衬套的相对转角", "bushing relative rotation"), bu["relative_rotation_rad"][1], th, tol=1e-3, unit="rad", formula="F·a/k_r")
    assert bu["relative_translation_mm"][2] == pytest.approx(dz, rel=1e-3)
    assert bu["relative_rotation_rad"][1] == pytest.approx(th, rel=1e-3)
    # 板端位移 ≈ 衬套的刚体运动（板远比衬套硬）：最远角点 (80, y, 12 / 32)
    p = np.array([0, 15, 22])
    tip = max(np.linalg.norm(np.array([0, 0, dz]) + np.cross([0, th, 0], np.array([80, y, z]) - p))
              for y in (10, 20) for z in (12, 32))
    assert s["u_max_mm"] == pytest.approx(tip, rel=0.02)


def _shaft(tmp_path, name, r=10.0, rj=8.0, L=200.0, lj=10.0):
    """半根阶梯轴（y ≥ 0）：主段 x ∈ [lj, lj+L] 半径 r，两端轴颈长 lj 半径 rj"""
    def build(o):
        c = o.addCylinder(0, 0, 0, lj, 0, 0, rj)
        m = o.addCylinder(lj, 0, 0, L, 0, 0, r)
        e = o.addCylinder(lj + L, 0, 0, lj, 0, 0, rj)
        u, _ = o.fuse([(3, c)], [(3, m), (3, e)])
        box = o.addBox(-1, 0, -2 * r, L + 2 * lj + 2, 2 * r, 4 * r)
        o.intersect(u, [(3, box)])
    return _write(tmp_path / name, build)


def _ss_deflection(L_span, a, x1, x2, w, E, nu, sections):
    """变截面简支梁、[x1, x2] 上均布载荷 w 的跨中挠度（单位载荷法，弯曲 + 剪切）。sections(x) → (I, A, κ)"""
    G = E / (2 * (1 + nu))
    x = np.linspace(0, L_span, 200001)
    W = w * (x2 - x1)
    xc = 0.5 * (x1 + x2)
    Ra = W * (L_span - xc) / L_span
    load = np.clip(x - x1, 0, x2 - x1)
    M = Ra * x - w * load ** 2 / 2
    V = Ra - w * load
    m = np.where(x <= L_span / 2, x / 2, (L_span - x) / 2)
    v = np.where(x <= L_span / 2, 0.5, -0.5)
    Iv, Av, kv = (np.array(t) for t in zip(*[sections(xi) for xi in x]))
    return float(np.trapezoid(M * m / (E * Iv), x) + np.trapezoid(V * v / (kv * G * Av), x))


def test_shaft_on_two_bearings(tmp_path):
    """半根阶梯轴两端轴承接地（可转、可偏摆，一端限轴向），主段均布 500 N（整根 1000 N）→ 简支梁跨中挠度；夹死轴承位偏硬"""
    _need_fea()
    r, rj, L, lj = 10.0, 8.0, 200.0, 10.0
    sh = _shaft(tmp_path, "shaft.step", r, rj, L, lj)
    f = _faces(sh)
    cyl = [x for x in f if x["kind"] == "cylinder"]
    j1 = next(x["id"] for x in cyl if x["center"][0] < lj)
    j2 = next(x["id"] for x in cyl if x["center"][0] > lj + L)
    main = next(x["id"] for x in cyl if lj < x["center"][0] < lj + L)
    sym = [x["id"] for x in f if x["kind"] == "plane" and abs(x["center"][1]) < 1e-6]
    sup = [{"type": "displacement", "body": "s", "faces": sym, "uy_mm": 0}]
    load = [{"type": "force", "body": "s", "faces": [main], "vector_n": [0, 0, -500]}]
    probe = [{"id": "mid", "point_mm": [lj + L / 2, 0, 0]}]
    s = _run([("s", sh)], sup, load,
             [{"type": "bearing", "id": "b1", "a": {"body": "s", "faces": [j1]}, "axis_dir": [1, 0, 0], "axial": "fixed"},
              {"type": "bearing", "id": "b2", "a": {"body": "s", "faces": [j2]}, "axis_dir": [1, 0, 0]}], 2.5, probes=probe)
    kap = lambda rr: 6 * (1 + NU) / (7 + 6 * NU)
    span = L + lj                                                     # 两轴颈中点之间
    ref = _ss_deflection(span, lj / 2, lj / 2, lj / 2 + L, 1000 / L, E_STEEL, NU,
                         lambda x: (np.pi * (r if lj / 2 <= x <= lj / 2 + L else rj) ** 4 / 4,
                                    np.pi * (r if lj / 2 <= x <= lj / 2 + L else rj) ** 2, kap(r)))
    uz = -s["probes"][0]["u_mm"][2]
    record(("两轴承之间阶梯轴的跨中挠度", "mid-span deflection of a stepped shaft on two bearings"), uz, ref, tol=0.03, unit="mm",
           formula="Timoshenko beam, unit-load method")
    assert uz == pytest.approx(ref, rel=0.03)
    assert _link(s, "b1")["force_global_n"][2] == pytest.approx(250, rel=1e-3)        # 半模型：每个轴承 250 N
    assert any("理想刚性" in x for x in s["trust"]["notes"])
    clamp = _run([("s", sh)], sup + [{"type": "fixed", "body": "s", "faces": [j1, j2]}], load, [], 2.5, probes=probe)
    assert -clamp["probes"][0]["u_mm"][2] < 0.9 * uz                    # 夹死轴承位：挠度偏小（偏硬）


def _rod_block(tmp_path, rod=(0, 0, 12, 100, 10, 10)):
    A, fix, top = _base(tmp_path)
    B = _write(tmp_path / "B.step", lambda o: o.addBox(*rod))
    return A, fix, top, _faces(B), B


def test_revolute_joint_and_spring(tmp_path):
    """杆一端转动关节（轴 z）、另一端弹簧（y 向），杆顶面横向 100 N（合力作用在 x = 50）→ 弹簧力 50 N，关节绕轴不受力矩"""
    _need_fea()
    A, fix, top, fb, B = _rod_block(tmp_path)
    s = _run([("A", A), ("B", B)], [fix],
             [{"type": "force", "body": "B", "faces": [_plane(fb, 2, 22)], "vector_n": [0, 100, 0]}],
             [{"type": "joint", "kind": "revolute", "id": "j", "a": {"body": "B", "faces": [_plane(fb, 0, 0)]},
               "b": {"body": "A", "faces": [top]}, "axis_dir": [0, 0, 1], "point_mm": [0, 5, 17]},
              {"type": "spring", "id": "k", "a": {"body": "B", "faces": [_plane(fb, 0, 100)]}, "b": {"body": "A", "faces": [top]},
               "direction": [0, 1, 0], "stiffness_n_per_mm": 200}], 4.0)
    j, k = _link(s, "j"), _link(s, "k")
    record(("转动关节另一端弹簧的力", "force in the spring opposite the revolute joint"), k["force_global_n"][1], -50.0, tol=2e-3, unit="N", formula="F·a/b")
    assert k["force_global_n"][1] == pytest.approx(-50, rel=2e-3)
    assert k["relative_translation_mm"][2] == pytest.approx(0.25, rel=2e-3)          # 50 / 200
    assert j["force_global_n"] == pytest.approx([0, -50, 0], abs=0.1)
    assert j["moment_nmm"][2] == 0.0                                                   # 绕轴放开
    assert j["moment_global_nmm"] == pytest.approx([500, 0, 0], abs=1.0)               # 力臂 5 mm 的翻转力矩由关节承担


F_B = [40.0, 30.0, -20.0]       # 加在 B 顶面（形心 (15, 15, 22)）；关节点 = B 底面形心 (15, 15, 12)，力臂 (0, 0, 10)
ARM = np.array([0, 0, 10.0])


def _joint_case(tmp_path, kind, bushing=None, moment=None, axis=(1, 0, 0)):
    A, fix, top, fb, B = _rod_block(tmp_path, (5, 5, 12, 20, 20, 10))
    loads = [{"type": "force", "body": "B", "faces": [_plane(fb, 2, 22)], "vector_n": F_B}]
    if moment:
        # 每个分量单独一个力矩载荷：现在的“力矩”载荷对斜着的力矩方向（弯 + 扭混合）合力矩不对（另开问题修，见 STATUS）
        loads += [{"type": "moment", "body": "B", "faces": [_plane(fb, 2, 22)], "vector_nm": [m / 1000 if j == i else 0 for j in range(3)]}
                  for i, m in enumerate(moment) if m]
    bottom = {"body": "B", "faces": [_plane(fb, 2, 12)]}
    j = {"type": "joint", "kind": kind, "id": "j", "a": bottom, "b": {"body": "A", "faces": [top]}}
    if kind in ("revolute", "cylindrical", "translational"):
        j["axis_dir"] = list(axis)
    conns = [j]
    if bushing:
        conns.append({"type": "bushing", "id": "bu", "a": bottom, "b": {"body": "A", "faces": [top]},
                      "translational_stiffness_n_per_mm": bushing[0], "rotational_stiffness_nmm_per_rad": bushing[1]})
    s = _run([("A", A), ("B", B)], [fix], loads, conns, 4.0)
    m_p = np.cross(ARM, F_B) + np.array(moment or [0, 0, 0])                       # 对关节点的合力矩
    return s, m_p


def test_translational_joint(tmp_path):
    """移动关节（沿 x）：x 向由衬套（200 N/mm）承担 → 相对位移 40/200 = 0.2 mm；关节承担 y、z 向力和全部力矩"""
    _need_fea()
    s, m_p = _joint_case(tmp_path, "translational", ([200, 0, 0], [0, 0, 0]))
    j, bu = _link(s, "j"), _link(s, "bu")
    assert bu["relative_translation_mm"][0] == pytest.approx(0.2, rel=2e-3)
    assert j["force_global_n"] == pytest.approx([0, -30, 20], abs=0.05)
    assert j["moment_global_nmm"] == pytest.approx(-m_p, abs=0.5)


def test_cylindrical_joint(tmp_path):
    """圆柱关节（沿 x）：x 向移动和绕 x 转动由衬套承担（相对位移 0.2 mm、转角 Mx/kθ）"""
    _need_fea()
    s, m_p = _joint_case(tmp_path, "cylindrical", ([200, 0, 0], [1e5, 0, 0]), moment=[1000, 0, 0])
    j, bu = _link(s, "j"), _link(s, "bu")
    assert bu["relative_translation_mm"][0] == pytest.approx(0.2, rel=2e-3)
    assert bu["relative_rotation_rad"][0] == pytest.approx(m_p[0] / 1e5, rel=2e-3)    # (1000 − 300) / 1e5
    assert j["force_global_n"] == pytest.approx([0, -30, 20], abs=0.05)
    assert j["moment_global_nmm"][0] == pytest.approx(0, abs=0.5)
    assert j["moment_global_nmm"][1:] == pytest.approx(-m_p[1:], abs=0.5)


def test_spherical_joint(tmp_path):
    """球铰：三个转动由衬套承担（转角 = 对关节点的力矩 / kθ），关节只受力、不受力矩"""
    _need_fea()
    kr = 1e5
    s, m_p = _joint_case(tmp_path, "spherical", ([0, 0, 0], [kr, kr, kr]), moment=[1000, 0, 500])
    j, bu = _link(s, "j"), _link(s, "bu")
    assert bu["relative_rotation_rad"] == pytest.approx(list(m_p / kr), rel=2e-3)
    assert j["force_global_n"] == pytest.approx([-x for x in F_B], abs=0.05)
    assert j["moment_global_nmm"] == pytest.approx([0, 0, 0], abs=1e-9)


def test_fixed_joint(tmp_path):
    """固定关节：六个方向都锁住，关节承担全部力和力矩，相对运动 ≈ 0"""
    _need_fea()
    s, m_p = _joint_case(tmp_path, "fixed", moment=[1000, 0, 500])
    j = _link(s, "j")
    assert j["force_global_n"] == pytest.approx([-x for x in F_B], abs=0.05)
    assert j["moment_global_nmm"] == pytest.approx(-m_p, abs=0.5)
    assert j["locked_slip_mm"] < 1e-4
