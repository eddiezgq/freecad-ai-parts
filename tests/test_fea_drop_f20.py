"""冲击与跌落（细则-F20，ADR-0350）的标准题与核查。不联网、不调用 LLM。

参考值：一维弹性波（σ = ρcv，接触时间 2L/c）、赫兹撞击、能量法、Taylor 铜杆的公开计算结果（AFRL-RW-EG-TR-2011-167 汇总的三家）。"""

from __future__ import annotations

import copy
import math

import numpy as np
import pytest

import analysis
from analysis.fea import drop as DP
from analysis.fea import materials
from analysis.fea.study import StudyInvalid, validate
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.verification import record, record_verdict

E, NU, RHO = 206000.0, 0.3, 7.85e-9                     # Q235
C = math.sqrt(E / RHO)


def _study(step, st, mesh=None, **body):
    return {"format": "fea-study/1", "name": "f20", "bodies": [{"id": "s", "step_path": step, "material": "Q235", **body}], "supports": [], "loads": [],
            "steps": [{"id": "d", "type": "drop", "down": [0, 0, -1], "friction": 0, "increment_check": False, **st}], "mesh": mesh or {"size_mm": 5},
            "checks": {"convergence": False}}


def _run(st):
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"][0]


def _items(s):
    return {i["name"]: i["verdict"] for i in s["trust"]["items"]}


@pytest.fixture(scope="module")
def bar(tmp_path_factory):
    _need_fea()
    return _write(tmp_path_factory.mktemp("f20") / "bar.step", lambda o: o.addBox(-5, -5, 0, 10, 10, 200))      # 细长：参考值是细杆的一维理论


# ---------- 纯计算 ----------

def test_speed_from_height():
    assert DP.speed({"drop_height_mm": 1000}) == pytest.approx(4428.7, rel=1e-4) and DP.speed({"impact_speed_m_s": 5}) == 5000


BASE = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "s", "step_path": "a.step", "material": "Q235"}], "supports": [], "loads": [],
        "steps": [{"id": "d", "type": "drop", "drop_height_mm": 500, "down": [0, 0, -1], "friction": 0}]}


@pytest.mark.parametrize(("change", "why"), [
    (lambda s: s["steps"][0].update(down=[0, 0, 0]), "零向量"), (lambda s: s.update(mesh={"element": "hex"}), "四面体"),
    (lambda s: s["steps"][0].update(end_time_s=1, time_step_s=1e-6), "20000"), (lambda s: s["steps"][0].update(impact_speed_m_s=1), "格式"),
    (lambda s: s.update(supports=[{"type": "fixed", "body": "s", "faces": [1]}]), "格式"),
    (lambda s: s.update(loads=[{"type": "mass", "body": "s", "faces": [1], "mass_kg": 1, "point_mm": [0, 0, 9]}]), "质心位置")])
def test_wrong_drop_is_refused(change, why):
    s = copy.deepcopy(BASE)
    validate(s)
    change(s)
    with pytest.raises(StudyInvalid, match=why):
        validate(s)


@pytest.mark.parametrize(("iv", "why"), [([{"body": "zz", "velocity_m_s": [0, 0, 1]}], "没有的零件"), ([{"body": "s", "velocity_m_s": [0, 0, 0]}], "全是零"),
                                         ([{"body": "s", "velocity_m_s": [0, 0, 1]}] * 2, "两次")])
def test_wrong_initial_velocity_is_refused(iv, why):
    s = copy.deepcopy(BASE)
    s["steps"] = [{"id": "t", "type": "transient", "method": "direct", "end_time_s": 1e-3, "time_step_s": 1e-5, "max_increment_s": 1e-5,
                   "amplitude": [{"time_s": 0, "factor": 1}, {"time_s": 1, "factor": 1}], "initial_velocity": iv}]
    s["supports"] = [{"type": "fixed", "body": "s", "faces": [1]}]
    with pytest.raises(StudyInvalid, match=why):
        validate(s)


def _raw(loss=0.0, v_end=-900.0, f=None, end=2e-3):
    """1 kg、以 1 m/s 落地、力是半个正弦、弹起的假结果"""
    m, v0 = 1e-3, 1000.0
    t = np.linspace(0, end, 401)[1:]
    J = m * (v0 - v_end + DP.G_MM_S2 * end)
    f = np.where(t < 1e-3, np.sin(np.pi * t / 1e-3) * J * np.pi / 2 / 1e-3, 0) if f is None else f(t)
    ke1, ke0 = 0.5 * m * v_end ** 2, 0.5 * m * v0 ** 2
    com = np.array([[0.0] * 7, [end, 0, 0, 0, 0, 0, -v_end]])
    return {"force": np.c_[t, 0 * t, 0 * t, -f], "internal": np.array([[end, (1 - loss) * ke0 - ke1]]), "kinetic": np.array([[end, ke1]]), "com": com, "mass_ke": 0.0}


def _sum(**kw):
    end = kw.get("end", 2e-3)
    r = DP.summarize(_raw(**kw), np.array([0, 0, -1.0]), 1000.0, 1e-3, end)
    return {**r, "end_time_s": end, "contact_faces_max": 20, "contact_softness_ratio": 0.0}


def test_checks_pass_on_a_clean_impact():
    r = _sum()
    assert r["rebound_ratio"] == pytest.approx(0.9) and r["contact_time_s"] == pytest.approx(1e-3, rel=0.02) and r["left_floor"]
    assert r["deceleration_max_g"] == pytest.approx(r["force_max_n"] / 9.80665, rel=1e-4)
    assert {i["verdict"] for i in DP.items_of(r, 0, True)} == {"pass"}


def test_checks_catch_bad_impacts():
    """能量少了 8 %、力不对、没离开地面、只有几个单元面着地：各自判未知，说出怎么改"""
    get = lambda r, mu=0.0: {i["name"]: i for i in DP.items_of(r, mu, False)}
    a = get(_sum(loss=0.08))
    record_verdict(("能量对不上", "energy does not balance"), a["能量守恒"]["verdict"], "unknown")
    assert a["能量守恒"]["verdict"] == "unknown" and a["冲量核对"]["verdict"] == "pass"
    assert "摩擦" in get(_sum(loss=0.08), 0.3)["能量守恒"]["text"] and "摩擦耗掉" not in a["能量守恒"]["text"]
    b = get(_sum(f=lambda t: np.where(t < 1e-3, 2900.0, 0)))
    record_verdict(("撞击力与动量变化对不上", "impulse does not match momentum change"), b["冲量核对"]["verdict"], "unknown")
    assert b["冲量核对"]["verdict"] == "unknown"
    c = get(_sum(end=0.6e-3))
    record_verdict(("时长太短，还没弹起来", "run ends before the part leaves the floor"), c["离开地面"]["verdict"], "unknown")
    assert c["离开地面"]["verdict"] == "unknown" and "0.0012 s" in c["离开地面"]["fix"]
    assert get({**_sum(), "contact_faces_max": 2})["着地处网格"]["verdict"] == "unknown"
    assert "没有碰到" in get(_sum(f=lambda t: 0 * t))["离开地面"]["text"]


def test_nodal_mass_of_a_curved_part(tmp_path):
    """曲面零件的质量按实际形状积分：球的总质量差 < 0.5 %（按直边算会少 4 %，能量、冲量核对就会错；修之前红、修之后绿）"""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.clear()                                       # 程序让 gmsh 一直开着：前面的测试可能留着模型和选项
        gmsh.option.restoreDefaults()
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("ball")
        gmsh.model.occ.addSphere(0, 0, 0, 10)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 5)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.setOrder(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        tets = gmsh.model.mesh.getElementsByType(11)[1].reshape(-1, 10)
    finally:
        gmsh.finalize()
    B = {"P": dict(zip(tags.tolist(), xyz.reshape(-1, 3), strict=True)), "tets": tets, "mat": {"density_kg_m3": 7850.0}, "masses": {1: 1e-3}}
    m = DP.nodal_mass([B])
    assert sum(m.values()) - 1e-3 == pytest.approx(4 / 3 * math.pi * 1000 * RHO, rel=5e-3)


def test_contact_softness_measure():
    """只看压得最紧的那一刻 / 接触期间的平均，不被刚碰上的尖峰带偏"""
    assert DP.softness([0, 0.5, 0.02, 0], np.array([0, 0.1, 1.0, 0.5])) == pytest.approx(0.02)
    assert DP.softness_between([0, 0.01, 0.01, 0], 1.0) == pytest.approx(0.015) and DP.softness_between([0, 0], 1.0) == 0


def test_impulse_of_a_sudden_force():
    """方波力：真实积分落在分辨不出的范围里；平滑的力，范围可以忽略"""
    t = np.linspace(0, 1.3, 53)
    f = np.where((t > 0) & (t < 0.99), 100.0, 0.0)
    J, blur = DP.impulse(t, f)
    assert abs(J - 99.0) <= blur + 1e-9 and blur < 1.3
    g = np.where(t < 1, np.sin(np.pi * np.minimum(t, 1)) * 100, 0)
    J, blur = DP.impulse(t, g)
    assert J == pytest.approx(200 / np.pi, rel=2e-3) and blur < 0.15


def test_small_side_becomes_the_slave():
    """接触对两侧选反了也一样算（界面里重块砸梁慢几十倍；修之前红、修之后绿）"""
    tri = lambda s: {"P": {1: [0, 0, 0], 2: [s, 0, 0], 3: [0, s, 0]}, "conn": {7: np.array([[1, 2, 3]])}}
    c = {"type": "contact", "a_body": 0, "a_faces": [7], "b_body": 1, "b_faces": [7]}
    DP.small_side_first(c, [tri(10.0), tri(1.0)])
    assert (c["a_body"], c["b_body"]) == (1, 0)
    DP.small_side_first(c, [tri(10.0), tri(1.0)])
    assert (c["a_body"], c["b_body"]) == (1, 0)


def test_soft_contact_is_stiffened():
    """接触太软就加硬；已经最硬还软，判未知"""
    assert DP.stiffer(0.01, 0.01) is None and DP.stiffer(0.06, 0.01) == pytest.approx(0.04, rel=0.1)
    assert DP.stiffer(0.5, 0.001) == pytest.approx(0.039) and DP.stiffer(1.0, 0.001) == 10.0
    assert DP.stiffer(0.5, 9.0) == 10.0 and DP.stiffer(0.5, 10.0) is None
    assert {i["name"]: i["verdict"] for i in DP.items_of({**_sum(), "contact_softness_ratio": 0.08}, 0, True)}["接触刚度"] == "unknown"


def test_impact_output_is_by_increment():
    """撞击按增量输出：按输出时刻输出时，CalculiX 重试后会多走一个零长度增量"""
    from analysis.fea import direct

    times = direct.output_times(1.2e-4, 1.2e-5)
    assert direct.output_every({"times": times, "dt_max": 1e-6}) == ", TIME POINTS=TPTS"
    for dt, k in ((1.2e-5, 1), (4e-6, 3), (5e-6, 2), (3e-5, 1)):
        assert direct.output_every({"times": times, "dt_max": dt, "velocity": {0: [0, 0, -1]}}) == f", FREQUENCY={k}"


def test_zero_length_increment_is_noticed(tmp_path):
    """平常的瞬态仍按输出时刻输出：真碰上 CalculiX 的零长度增量，要数得出来（好判未知）"""
    from analysis.fea import direct

    p, row = tmp_path / "job.sta", "     1         {}     {}     2  0.600000E-04  0.600000E-04  {}\n"
    p.write_text("SUMMARY OF JOB INFORMATION\n  STEP      INC     ATT  ITRS     TOT TIME     STEP TIME      INC TIME\n"
                 + row.format(15, "2", "0.120000E-04") + row.format(16, "1", "0.000000E+00") + row.format(17, "1U", "0.000000E+00") + row.format(18, "1", "0.458281E-11"))
    assert direct.zero_increments(str(p), 1) == 1 and direct.zero_increments(str(p), 2) == 0


def test_ideal_flat_slap_is_explained():
    """铝壳 1 m 平着落地算出 70 万 g，是理想平面同时拍地：要提醒；斜着 1300 g 不提"""
    assert "斜几度" in DP.flat_note({"deceleration_max_g": 7.0e5})[0] and DP.flat_note({"deceleration_max_g": 1281.0}) == [] == DP.flat_note({"deceleration_max_g": None})


def test_period_estimate_uses_one_face_only(monkeypatch):
    """估周期用的软地基只加在最大的一个面上：每个节点都加，5 万节点的外壳让求解器崩掉"""
    from analysis.fea import geometry, solve

    seen = {}
    monkeypatch.setattr(geometry, "faces", lambda p: ([{"id": "a", "area_mm2": 10.0}, {"id": "b", "area_mm2": 40.0}, {"id": "c", "area_mm2": 30.0}],))
    monkeypatch.setattr(solve, "solve_bodies", lambda bodies, setup, ccx: (seen.update(b=bodies[0]) or {"freqs_hz": [3.0, 9.0, 500.0]}, None, None))
    assert DP.first_period({"bodies": [{"id": "s", "step_path": "x", "material": {"density_kg_m3": 7850.0}, "loads": []}]}, "ccx") == pytest.approx(0.002)
    assert [x["faces"] for x in seen["b"]["loads"]] == [["b"]]


# ---------- 求解器算例 ----------

def test_elastic_bar_hits_rigid_floor(bar):
    """弹性杆竖直落地：杆中应力 ρcv、接触时间 2L/c；能量、冲量核查通过；弹性算出的应力超过屈服要说"""
    st = _study(bar, {"impact_speed_m_s": 5, "end_time_s": 1e-4, "time_step_s": 1e-6, "max_increment_s": 1e-6})
    st["probes"] = [{"id": "mid", "point_mm": [0, 0, 100]}]
    s = _run(st)
    t, vm = np.array(s["times_s"]), np.array(s["probes"][0]["vm_mpa"])
    T = 400 / C                                               # 波走两遍
    plateau = float(vm[(t > 0.35 * T) & (t < 0.65 * T)].mean())
    record(("杆中应力", "stress at mid-length"), plateau, RHO * C * 5000, tol=0.03, unit="MPa", formula="σ = ρcv")
    record(("接触时间", "contact time"), s["contact_time_s"] * 1e6, T * 1e6, tol=0.03, unit="µs", formula="t = 2L/c")
    assert plateau == pytest.approx(RHO * C * 5000, rel=0.03) and s["contact_time_s"] == pytest.approx(T, rel=0.03)
    it = _items(s)
    assert it["能量守恒"] == it["冲量核对"] == it["离开地面"] == it["着地处网格"] == "pass" and it["超过屈服"] == "unknown" and it["步长"] == "unknown"
    assert 0.9 < s["rebound_ratio"] < 1.0


def test_too_short_run_is_unknown(bar):
    s = _run(_study(bar, {"impact_speed_m_s": 5, "end_time_s": 2e-5, "time_step_s": 1e-6, "max_increment_s": 1e-6}))
    assert _items(s)["离开地面"] == "unknown" and s["trust"]["verdict"] == "unknown"


def test_steel_ball_hits_rigid_floor(tmp_path):
    """钢球 R10 以 20 m/s 落地：最大力、接触时间对赫兹撞击"""
    _need_fea()
    R, a = 10.0, 3.0                                          # 着地处的球冠（半径 a）单独成面，好加密

    def ball(o):
        z = R - math.sqrt(R * R - a * a)
        p = [o.addPoint(*x) for x in ((0, 0, 0), (a, 0, z), (R, 0, R), (0, 0, 2 * R), (0, 0, R))]
        ln = [o.addCircleArc(p[0], p[4], p[1]), o.addCircleArc(p[1], p[4], p[2]), o.addCircleArc(p[2], p[4], p[3]), o.addLine(p[3], p[0])]
        o.revolve([(2, o.addPlaneSurface([o.addCurveLoop(ln)]))], 0, 0, 0, 0, 0, 1, 2 * math.pi)
    step = _write(tmp_path / "ball.step", ball)
    cap = min(_faces(step), key=lambda f: f["area_mm2"])["id"]
    v, Es, m = 20000.0, E / (1 - NU ** 2), 4 / 3 * math.pi * R ** 3 * RHO
    K = 4 / 3 * Es * math.sqrt(R)
    depth = (5 * m * v * v / (4 * K)) ** 0.4
    s = _run(_study(step, {"impact_speed_m_s": 20, "end_time_s": 3.6e-5, "time_step_s": 6e-7, "max_increment_s": 6e-7}, mesh={"size_mm": 4, "refine_faces": [cap]}))
    record(("最大撞击力", "peak impact force"), s["force_max_n"], K * depth ** 1.5, tol=0.03, unit="N", formula="Hertz impact")
    record(("接触时间", "contact time"), s["contact_time_s"] * 1e6, 2.9432 * depth / v * 1e6, tol=0.05, unit="µs", formula="t = 2.943 δ/v")
    assert s["force_max_n"] == pytest.approx(K * depth ** 1.5, rel=0.03)
    assert s["contact_time_s"] == pytest.approx(2.9432 * depth / v, rel=0.05)


def test_taylor_copper_bar(tmp_path, monkeypatch):
    """铜杆 φ6.4 × 32.4 以 227 m/s 撞光滑墙（塑性大变形，四分之一模型，底面不许穿过墙，同 ABAQUS 手册 1.3.10 的做法）：
    末长、底面半径落在公开结果的范围内"""
    _need_fea()
    real = materials.get
    monkeypatch.setattr(materials, "get", lambda i: {**real("Q235"), "elastic_modulus_mpa": 117000.0, "poisson_ratio": 0.35, "density_kg_m3": 8930.0,
                                                     "yield_strength_mpa": 400.0} if i == "Q235" else real(i))
    step = _write(tmp_path / "rod.step", lambda o: o.addCylinder(0, 0, 0, 0, 0, 32.4, 3.2, angle=math.pi / 2))
    f = _faces(step)
    st = {"format": "fea-study/1", "name": "taylor", "bodies": [{"id": "s", "step_path": step, "material": "Q235", "plasticity": {
        "model": "curve", "source": "Taylor bar benchmark", "points": [{"true_stress_mpa": 400, "plastic_strain": 0}, {"true_stress_mpa": 600, "plastic_strain": 2}]}}],
        "supports": [{"type": "symmetry", "body": "s", "faces": [_plane(f, 0, 0)]}, {"type": "symmetry", "body": "s", "faces": [_plane(f, 1, 0)]},
                     {"type": "displacement", "body": "s", "faces": [_plane(f, 2, 0)], "uz_mm": 0}], "loads": [], "mesh": {"size_mm": 1.4}, "checks": {"convergence": False},
        "steps": [{"id": "t", "type": "transient", "method": "direct", "end_time_s": 8e-5, "time_step_s": 4e-6, "max_increment_s": 5e-7, "increment_check": False,
                   "large_deformation": True, "amplitude": [{"time_s": 0, "factor": 1}, {"time_s": 1, "factor": 1}], "initial_velocity": [{"body": "s", "velocity_m_s": [0, 0, -227]}]}],
        "probes": [{"id": "top", "point_mm": [0, 0, 32.4]}, {"id": "foot", "point_mm": [3.2, 0, 0]}]}
    s = _run(st)
    p = {x["id"]: x for x in s["probes"]}
    length, radius = 32.4 + p["top"]["u_mm"][2][-1], 3.2 + p["foot"]["u_mm"][0][-1]
    record(("撞后长度", "final length"), length, 21.35, tol=0.09, rel=False, unit="mm", formula="published 21.26–21.44")
    record(("底面半径", "final foot radius"), radius, 7.105, tol=0.135, rel=False, unit="mm", formula="published 6.97–7.24")
    assert 21.26 <= length <= 21.44 and 6.97 <= radius <= 7.24
    assert _items(s)["能量守恒"] == "pass" and s["peeq_max"] > 1


def _direct(bodies, contact, iv, end, dt, size, supports=()):
    return {"format": "fea-study/1", "name": "f20", "bodies": [{"id": k, "step_path": p, "material": "Q235"} for k, p in bodies], "supports": list(supports), "loads": [],
            "connections": [{"type": "contact", "id": "c", "a": contact[0], "b": contact[1], "friction_coefficient": 0}], "mesh": {"size_mm": size}, "checks": {"convergence": False},
            "steps": [{"id": "t", "type": "transient", "method": "direct", "end_time_s": end, "time_step_s": end / 50, "max_increment_s": dt, "increment_check": False,
                       "large_deformation": True, "amplitude": [{"time_s": 0, "factor": 1}, {"time_s": 1, "factor": 1}], "initial_velocity": iv}]}


def test_two_equal_bars_swap_velocity(tmp_path):
    """一根杆以 5 m/s 撞上另一根静止的同样的杆：撞后速度互换（精确解），接触应力减半"""
    _need_fea()
    pa = _write(tmp_path / "a.step", lambda o: o.addBox(-5, -5, 0, 10, 10, 100))
    pb = _write(tmp_path / "b.step", lambda o: o.addBox(-5, -5, -100, 10, 10, 100))
    T = 200 / C
    s = _run(_direct([("a", pa), ("b", pb)], ({"body": "a", "faces": [_plane(_faces(pa), 2, 0)]}, {"body": "b", "faces": [_plane(_faces(pb), 2, 0)]}),
                     [{"body": "a", "velocity_m_s": [0, 0, -5]}], 1.5 * T, 8e-7, 5))
    v = {x["body"]: x["velocity_m_s"][2] for x in s["final_velocities"]}
    record(("被撞杆撞后速度", "velocity of the struck bar"), v["b"], -5.0, tol=0.03, unit="m/s", formula="equal bars exchange velocities")
    assert v["b"] == pytest.approx(-5, rel=0.03) and abs(v["a"]) < 0.15


def test_block_strikes_cantilever(tmp_path):
    """2 kg 重块以 0.5 m/s 砸悬臂梁端：重块质心最多下降多少，对能量法 δ = v√(m/k)"""
    _need_fea()
    L, b, xc = 100.0, 10.0, 97.0
    beam = _write(tmp_path / "beam.step", lambda o: o.addBox(0, -b / 2, -b / 2, L, b, b))

    def block(o):                                        # 底脚比梁窄：两条边重合时，边上的接触点时有时无，步长会缩到零
        o.fuse([(3, o.addBox(xc - 2, -4, b / 2, 4, 8, 5))], [(3, o.addBox(xc - 30, -30, b / 2 + 5, 60, 60, 70))])
    bl = _write(tmp_path / "block.step", block)
    fb = _faces(beam)
    foot = min((f for f in _faces(bl) if abs(f["center"][2] - b / 2) < 1e-6), key=lambda f: f["area_mm2"])["id"]
    inertia, m = b ** 4 / 12, (60 * 60 * 70 + 4 * 8 * 5) * RHO
    k = 1 / (xc ** 3 / (3 * E * inertia) + xc / (5 / 6 * E / 2 / (1 + NU) * b * b))
    ref = 500 * math.sqrt(m / k)
    st = _direct([("beam", beam), ("block", bl)], ({"body": "block", "faces": [foot]}, {"body": "beam", "faces": [_plane(fb, 2, b / 2)]}),
                 [{"body": "block", "velocity_m_s": [0, 0, -0.5]}], 3.6e-3, 5e-5, 20, [{"type": "fixed", "body": "beam", "faces": [_plane(fb, 0, 0)]}])
    s = _run(st)
    got = -next(x["max_mm"][2] for x in s["body_travel"] if x["body"] == "block")
    record(("重块的最大下降", "maximum drop of the block"), got, ref, tol=0.03, unit="mm", formula="δ = v√(m/k)")
    assert got == pytest.approx(ref, rel=0.03) and _items(s)["能量守恒"] == "pass"


def test_flat_plastic_part_with_friction_does_not_stall(tmp_path, monkeypatch):
    """平底盒子带摩擦、带塑性从 1 m 落地：修之前第 5 个输出时刻出现零长度增量，之后步长一路缩到 1e-12 s 也算不下去"""
    _need_fea()
    from analysis.fea import solve

    zero, plain = [], solve._ccx

    def ccx(exe, tmp, *a, **k):
        r = plain(exe, tmp, *a, **k)
        with open(f"{tmp}/job.sta") as f:
            zero.append([x for x in f if len(x.split()) >= 7 and x.split()[0] == "1" and float(x.split()[6]) < 1e-15])
        return r
    monkeypatch.setattr(solve, "_ccx", ccx)
    monkeypatch.setattr(DP, "stiffer", lambda *_a: None)                   # 只看求解走不走得通，不加硬重算
    p = _write(tmp_path / "box.step", lambda o: o.cut([(3, o.addBox(0, 0, 0, 80, 50, 20))], [(3, o.addBox(3, 3, 3, 74, 44, 40))]))
    s = _run(_study(p, {"drop_height_mm": 1000, "friction": 0.2, "end_time_s": 7.2e-5, "time_step_s": 1.2e-5, "max_increment_s": 1.2e-5}, {"size_mm": 10},
                    material="6061-T6", plasticity={"model": "perfectly_plastic"}))
    assert s["completed"] and s["force_max_n"] > 0 and not any(zero)
