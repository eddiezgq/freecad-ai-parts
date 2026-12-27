"""远端点（细则-F19，ADR-0348）：刚性 / 柔性连接、远端约束、带转动惯量的附加质量；连接件过硬的算前检查；变形动画。不联网、不调用 LLM。

参考值：铁木辛柯梁（剪切系数 5/6），端部刚体的平动、转动惯量并进梁的有限元（本文件自己写的，不用被测代码）。"""

from __future__ import annotations

import math

import numpy as np
import pytest
import scipy.linalg as sl

import analysis
from analysis.fea import remote as RP
from analysis.fea import safety
from analysis.fea.study import StudyInvalid, validate
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.verification import record, record_verdict

E, NU, RHO, B, L = 206000.0, 0.3, 7.85e-9, 20.0, 400.0          # Q235；方梁 20 × 20 × 400
AREA, INERTIA, G = B * B, B ** 4 / 12, E / 2 / (1 + NU)
MASS = {"mass_kg": 2.0, "inertia_kg_m2": {"ixx": 0.005, "iyy": 0.003, "izz": 0.003}}


@pytest.fixture(scope="module")
def beam(tmp_path_factory):
    _need_fea()
    step = _write(tmp_path_factory.mktemp("f19") / "beam.step", lambda o: o.addBox(0, -B / 2, -B / 2, L, B, B))
    f = _faces(step)
    return step, _plane(f, 0, 0), _plane(f, 0, L)


def _at(face, kind, **kw):
    return {"type": kind, "body": "s", "faces": [face], **kw}


def _run(beam, supports=(), loads=(), step=None):
    st = {"format": "fea-study/1", "name": "f19", "bodies": [{"id": "s", "step_path": beam[0], "material": "Q235"}],
          "supports": [_at(beam[1], "fixed"), *supports], "loads": list(loads), "steps": [step or {"id": "a", "type": "static"}],
          "mesh": {"size_mm": 8}, "checks": {"convergence": False}}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"][0]


def _beam_freqs(mass_t, jy, off, n=60):
    """悬臂梁端部带刚体（质心在端面外 off）的弯曲频率"""
    le, ph = L / n, 0.0
    ph = 12 * E * INERTIA / (5 / 6 * G * AREA * le * le)
    K, M = np.zeros((2 * n + 2,) * 2), np.zeros((2 * n + 2,) * 2)
    k = E * INERTIA / ((1 + ph) * le ** 3) * np.array([[12, 6 * le, -12, 6 * le], [6 * le, (4 + ph) * le ** 2, -6 * le, (2 - ph) * le ** 2],
                                                      [-12, -6 * le, 12, -6 * le], [6 * le, (2 - ph) * le ** 2, -6 * le, (4 + ph) * le ** 2]])
    m = RHO * AREA * le / 420 * np.array([[156, 22 * le, 54, -13 * le], [22 * le, 4 * le ** 2, 13 * le, -3 * le ** 2],
                                          [54, 13 * le, 156, -22 * le], [-13 * le, -3 * le ** 2, -22 * le, 4 * le ** 2]])
    for i in range(n):
        s = slice(2 * i, 2 * i + 4)
        K[s, s] += k
        M[s, s] += m
    t = np.array([1.0, off])
    M[-2:, -2:] += mass_t * np.outer(t, t)
    M[-1, -1] += jy
    return np.sqrt(sl.eigh(K[2:, 2:], M[2:, 2:], eigvals_only=True)[:2]) / 2 / math.pi


# ---------- 纯计算 ----------

@pytest.mark.parametrize("inertia", [(5.0, 3.0, 3.0), (2.0, 1.0, 1.0), (1.0, 4.0, 4.5)])
def test_box_reproduces_inertia(inertia):
    """带质量和惯量的小长方体：匀质时三个惯量 = 给定值"""
    a, b, c = RP._half_sides(2e-3, inertia, 1e-3)
    m = 2e-3
    assert (m * (b * b + c * c) / 3, m * (a * a + c * c) / 3, m * (a * a + b * b) / 3) == pytest.approx(inertia, rel=1e-6)


def test_no_mass_elements_on_a_rigid_body():
    """质点单元挂在刚体上，CalculiX 2.23 报 add_bo_st 错、2.21 不报（Windows 服务器验收才发现；修之前红、修之后绿）：质量只由长方体单元带"""
    X = {1: [0.0, 0, 0], 2: [10.0, 0, 0], 3: [0.0, 10, 0], 4: [5.0, 0, 0], 5: [5.0, 5, 0], 6: [0.0, 5, 0]}
    B = {"P": X, "fixed": set(), "cyl": [], "rect": [], "dsp": [], "conn": {5: np.array([[1, 2, 3, 4, 5, 6]])}, "masses": {},
         "remote": [{"type": "mass", "faces": [5], "mass_t": 2e-3, "point_mm": [0, 0, 50], "inertia_tmm2": [5.0, 3.0, 3.0], "behavior": "rigid"}]}
    rigid, soft, _off = RP.build([B], 10, set())
    text, _eid = RP.cards(rigid, soft, 1)
    assert B["masses"] == {} and "TYPE=C3D8" in text and "*EQUATION" not in text
    assert set(rigid[0]["corners"]) == {n for n, _q, _a in soft[0]["corners"]} and sum(m for _n, m in RP.soft_masses(soft)) == pytest.approx(2e-3)


def test_impossible_input_is_refused():
    base = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "s", "step_path": "a.step", "material": "Q235"}],
            "supports": [_at(1, "fixed")], "steps": [{"id": "m", "type": "modal"}]}
    ok = {**base, "loads": [_at(2, "mass", point_mm=[0, 0, 0], **MASS)]}
    validate(ok)
    bad = {**base, "loads": [_at(2, "mass", point_mm=[0, 0, 0], mass_kg=2, inertia_kg_m2={"ixx": 0.01, "iyy": 0.003, "izz": 0.003})]}
    with pytest.raises(StudyInvalid, match="不成立"):
        validate(bad)
    with pytest.raises(StudyInvalid, match="线性分析"):
        validate({**base, "loads": [_at(2, "remote_load", point_mm=[0, 0, 0], force_n=[0, 0, 1], behavior="rigid")],
                  "steps": [{"id": "a", "type": "static", "large_deformation": True}]})
    with pytest.raises(StudyInvalid, match="分析步"):
        validate({**ok, "steps": [{"id": "r", "type": "rotor", "axis": {"origin_mm": [0, 0, 0], "dir": [1, 0, 0]}, "max_speed_rpm": 100}]})


def test_notes():
    """说明里写明：刚性连接面附近的应力不可信；没填转动惯量时，动力学分析提醒，静力不提"""
    st = {"supports": [], "loads": [_at(2, "mass", point_mm=[0, 0, 0], mass_kg=2, label="电机", behavior="rigid")]}
    assert ["刚性连接" in x for x in RP.notes(st, "modal")] == [True, False] and "电机" in RP.notes(st, "modal")[1]
    assert len(RP.notes(st, "static")) == 1
    st["loads"][0].update(inertia_kg_m2=MASS["inertia_kg_m2"], behavior="deformable")
    assert RP.notes(st, "modal") == []


def test_too_stiff_connector_is_flagged():
    """弹性支承、弹簧比零件硬 1e6 倍以上：未知，说出是哪一个、填多少就够（对标表 8.3）"""
    st = {"supports": [{"type": "elastic_support", "body": "s", "faces": [3], "stiffness_n_per_mm3": 1e12}]}
    it = safety.stiff_connector_item(st, {"s": E}, 400.0)
    record_verdict(("弹性支承比零件硬得多", "elastic support far stiffer than the part"), it["verdict"] if it else "pass", "unknown")
    assert it["verdict"] == "unknown" and "面 3" in it["text"] and "固定" in it["fix"]
    assert safety.stiff_connector_item({"supports": [{**st["supports"][0], "stiffness_n_per_mm3": 100.0}]}, {"s": E}, 400.0) is None
    k = {"connections": [{"type": "spring", "id": "k1", "a": {"body": "s", "faces": [1]}, "stiffness_n_per_mm": 1e15}]}
    assert "k1" in safety.stiff_connector_item(k, {"s": E}, 400.0)["text"]
    assert safety.stiff_connector_item({}, {"s": E}, 400.0) is None


# ---------- 求解器算例 ----------

def _tip(F, a):
    return F * L ** 3 / (3 * E * INERTIA) + F * a * L ** 2 / (2 * E * INERTIA) + F * L / (5 / 6 * G * AREA)


def test_rigid_remote_load(beam):
    """端面外 100 mm 处加 100 N，刚性连接：端面形心的挠度、转角对梁；没约束的方向没有反力"""
    s = _run(beam, loads=[_at(beam[2], "remote_load", point_mm=[L + 100, 0, 0], force_n=[0, 0, 100], behavior="rigid")])
    p = s["remote_points"][0]
    record(("端面形心挠度", "deflection at the end-face centre"), p["displacement_mm"][2], _tip(100, 100), tol=0.02, unit="mm",
           formula="FL³/3EI + FaL²/2EI + FL/κGA")
    assert p["displacement_mm"][2] == pytest.approx(_tip(100, 100), rel=0.02)
    assert -p["rotation_rad"][1] == pytest.approx(100 * L ** 2 / 2 / E / INERTIA + 100 * 100 * L / E / INERTIA, rel=0.02)
    assert p["free_residual"] < 1e-4 and {i["name"]: i["verdict"] for i in s["trust"]["items"]}["远端点"] == "pass"
    assert s["balance"]["force_error_ratio"] < 1e-3 and s["balance"]["moment_error_ratio"] < 1e-3


@pytest.mark.parametrize("behavior", ["rigid", "deformable"])
def test_remote_displacement_reaction(beam, behavior):
    """端部平动为零、转角 0.1°：反力矩、反力对梁理论"""
    hold = {k: 0 for k in ("ux_mm", "uy_mm", "uz_mm", "rx_deg", "rz_deg")}
    s = _run(beam, supports=[_at(beam[2], "remote_displacement", point_mm=[L, 0, 0], behavior=behavior, ry_deg=0.1, **hold)])
    p, th, ph = s["remote_points"][0], math.radians(0.1), 12 * E * INERTIA / (5 / 6 * G * AREA * L * L)
    ref = (4 + ph) / (1 + ph) * E * INERTIA / L * th
    record((f"给定转角的反力矩（{'刚性' if behavior == 'rigid' else '柔性'}）", f"moment for a prescribed rotation ({behavior})"), p["moment_nmm"][1], ref,
           tol=0.03, unit="N·mm", formula="(4+φ)/(1+φ)·EIθ/L")
    assert p["moment_nmm"][1] == pytest.approx(ref, rel=0.03)
    assert p["force_n"][2] == pytest.approx(6 * E * INERTIA * th / L ** 2 / (1 + ph), rel=0.03)
    assert p["rotation_rad"] == pytest.approx([0, th, 0], abs=1e-7) and p["displacement_mm"] == pytest.approx([0, 0, 0], abs=1e-6)
    assert s["balance"]["force_error_ratio"] < 1e-3


@pytest.mark.parametrize("behavior", ["rigid", "deformable"])
def test_mass_with_rotary_inertia(beam, behavior):
    """端面外 100 mm 处 2 kg、带转动惯量：前两阶弯曲、扭转频率"""
    s = _run(beam, loads=[_at(beam[2], "mass", point_mm=[L + 100, 0, 0], behavior=behavior, **MASS)], step={"id": "m", "type": "modal", "n_modes": 6})
    hz = [x["hz"] for x in s["freqs"]]
    ref = _beam_freqs(2e-3, 3.0, 100.0)
    tors = math.sqrt(G * 0.1406 * B ** 4 / L / (5.0 + RHO * L * B ** 4 / 6 / 3)) / 2 / math.pi
    zh = "刚性" if behavior == "rigid" else "柔性"
    for (a, b), got, want in ((("第一阶弯曲", "first bending"), hz[0], ref[0]), (("扭转", "torsion"), hz[2], tors), (("第二阶弯曲", "second bending"), hz[3], ref[1])):
        record((f"{a}频率（{zh}连接）", f"{b} frequency ({behavior})"), got, want, tol=0.02, unit="Hz", formula="Timoshenko beam with a rigid end body")
        assert got == pytest.approx(want, rel=0.02)
    assert bool([x for x in s["trust"]["notes"] if "刚性连接的面" in x]) == (behavior == "rigid")
    assert _beam_freqs(2e-3, 0.0, 100.0)[1] > 1.05 * ref[1]             # 不计转动惯量会错多少：这道题分得出来


def test_mass_weight_acts_at_its_centre(beam):
    """带质心位置的质量随重力受力：支承反力 = 梁自重 + 质量，力矩按质心算"""
    s = _run(beam, loads=[_at(beam[2], "mass", point_mm=[L + 100, 0, 0], mass_kg=2.0), {"type": "gravity", "body": "s", "acceleration_m_s2": [0, 0, -9.81]}])
    r = s["support_reactions"][0]
    w = RHO * AREA * L * 9810
    assert r["force_n"][2] == pytest.approx(w + 2 * 9.81, rel=1e-3)
    assert r["moment_nmm"][1] == pytest.approx(-(w * L / 2 + 2 * 9.81 * (L + 100)), rel=2e-3)


def test_rigid_keeps_the_ring_round(tmp_path):
    """薄圆筒端面被横向拉：柔性连接时端面会变椭圆，刚性的不会"""
    _need_fea()

    def build(o):
        o.cut([(3, o.addCylinder(0, 0, 0, 0, 0, 60, 30))], [(3, o.addCylinder(0, 0, 0, 0, 0, 60, 28))])
    step = _write(tmp_path / "tube.step", build)
    f = _faces(step)
    lo, hi = _plane(f, 2, 0), _plane(f, 2, 60)
    out = {}
    for b in ("rigid", "deformable"):
        st = {"format": "fea-study/1", "name": "ring", "bodies": [{"id": "s", "step_path": step, "material": "Q235"}], "supports": [_at(lo, "fixed")],
              "loads": [_at(hi, "remote_load", point_mm=[0, 0, 60], force_n=[500, 0, 0], behavior=b)], "steps": [{"id": "a", "type": "static"}],
              "mesh": {"size_mm": 5}, "checks": {"convergence": False}}
        r = analysis.run("fea", st)
        assert r["status"] == "ok", r["messages"]
        sf = r["data"]["steps"][0]["surface"]
        X, U = np.array(sf["positions"]), np.array(sf["u"])
        i = np.abs(X[:, 2] - 60) < 1e-6
        A = np.zeros((3 * i.sum(), 6))                                  # 端面节点的位移减去最接近的刚体运动
        x = X[i]
        for c in range(3):
            A[c::3, c] = 1
        A[0::3, 4], A[0::3, 5], A[1::3, 3], A[1::3, 5], A[2::3, 3], A[2::3, 4] = x[:, 2], -x[:, 1], -x[:, 2], x[:, 0], x[:, 1], -x[:, 0]
        u = U[i].ravel()
        out[b] = np.abs(u - A @ np.linalg.lstsq(A, u, rcond=None)[0]).max()
    record(("刚性连接的端面形状变化", "distortion of a rigidly coupled face"), out["rigid"], 0.0, tol=1e-6, rel=False, unit="mm")
    assert out["rigid"] < 1e-6 and out["deformable"] > 20 * max(out["rigid"], 1e-7)


def test_overlapping_constraints_are_refused(beam):
    """刚性连接的侧面和固定端面共用一条边：那条边被约束了两遍，拒算并说清原因"""
    side = _plane(_faces(beam[0]), 1, B / 2)
    st = {"format": "fea-study/1", "name": "f19", "bodies": [{"id": "s", "step_path": beam[0], "material": "Q235"}], "supports": [_at(beam[1], "fixed")],
          "loads": [_at(side, "remote_load", point_mm=[0, 0, 0], force_n=[0, 0, 1], behavior="rigid")], "steps": [{"id": "a", "type": "static"}]}
    r = analysis.run("fea", st)
    assert r["status"] != "ok" and "约束了两遍" in "".join(r["messages"])


# ---------- 变形动画 ----------

def _shape(kind="static"):
    X = np.array([[0, 0, 0], [100, 0, 0], [100, 20, 0], [0, 20, 0], [0, 0, 5], [100, 0, 5], [100, 20, 5], [0, 20, 5]], float)
    tri = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])
    u = np.zeros((8, 3))
    u[:, 2] = -0.01 * X[:, 0] / 100
    return {"step": "a", "name": "x", "kind": kind, "positions": X, "triangles": tri, "u": u}


@pytest.mark.parametrize("kind", ["static", "modal"])
def test_animation_frames_and_scale(tmp_path, kind):
    """自动放大到零件尺寸的 8 % 以内、取整；各帧真的在动；最大一帧 = 位移 × 倍数"""
    from PIL import Image

    from freecad_addon.fc import fem_anim as AN

    sh = _shape(kind)
    out = AN.render(sh, tmp_path / "a.gif")
    diag = float(np.linalg.norm(np.ptp(sh["positions"], axis=0)))
    assert 0.03 * diag < out["scale"] * 0.01 <= 0.08 * diag and out["peak_mm"] == pytest.approx(out["scale"] * 0.01, rel=1e-6)
    im = Image.open(out["path"])
    assert im.n_frames == out["frames"] == AN.FRAMES
    fr = []
    for k in (0, AN.FRAMES // 4, AN.FRAMES // 2):
        im.seek(k)
        fr.append(np.asarray(im.convert("RGB"), int))
    assert np.abs(fr[1] - fr[0]).max() > 60
    assert AN.render(sh, tmp_path / "b.gif", scale=100)["scale"] == 100


def test_animation_refuses_huge_surfaces(tmp_path, monkeypatch):
    from freecad_addon.fc import fem_anim as AN

    monkeypatch.setattr(AN, "MAX_TRI", 5)
    with pytest.raises(AN.AnimError):
        AN.render(_shape(), tmp_path / "a.gif")
