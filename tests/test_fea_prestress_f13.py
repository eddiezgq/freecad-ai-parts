"""细则-F13 PR ②（ADR-0299）：预应力模态——旋转件、接触压紧、螺栓预紧、失稳时不给频率。不联网、不调用 LLM。

参考值与出处：
- 旋转悬臂梁（无量纲转速 η = Ω√(ρAL⁴/EI) = 3，轮毂半径 0）：挥舞一阶 4.7973（Wright, Smith, Thresher, Wang 1982, J. Appl. Mech. 49；
  Banerjee 2000, J. Sound Vib. 233(5)）；摆振一阶 = √(4.7973² − η²)（面内振动多一项旋转软化）。
- 两段杆压紧接触：贴合面不张开、不滑动时就是一根整杆；另与 Timoshenko 悬臂梁（剪切、转动惯量、端面跟随压力）的一阶频率比。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis.fea import modal
from analysis.fea import study as S
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.verification import record

STEEL = "45-QT"
E, RHO = 210000.0, 7850e-12                 # 45-QT：MPa、t/mm³


def _go(bodies, supports, loads, conns=(), size=8.0, **step):
    st = {"format": "fea-study/1", "name": "f13", "bodies": [{"id": i, "step_path": p, "material": STEEL} for i, p in bodies],
          "supports": supports, "loads": loads, "connections": list(conns), "mesh": {"size_mm": size}, "checks": {"convergence": False},
          "steps": [{"id": "m", "type": "modal", "n_modes": 4, "prestress": True, **step}]}
    return analysis.run("fea", st)


def _ok(r):
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    return s, {x["name"]: x["verdict"] for x in s["trust"]["items"]}


# ------------------------------------------------------------------ 频率表的两种格式


def test_eigenvalue_table_both_layouts(tmp_path):
    head = "\n     E I G E N V A L U E   O U T P U T\n\n MODE NO    EIGENVALUE   FREQUENCY\n\n"
    p = tmp_path / "a.dat"
    p.write_text(head + "      1   0.2774505E+08   0.5267357E+04   0.8383259E+03   0.0000000E+00\n"
                        "      2  -0.1000000E+07   0.0000000E+00   0.0000000E+00   0.1000000E+04\n\n     P A R T I C I P A T I O N\n      1 9 9 9 9\n")
    assert modal.read_freqs(p) == [(1, 838.3259), (2, 0.0)]
    assert modal.read_eigen(p)[1][2] == pytest.approx(1000 / (2 * math.pi))
    p.write_text(head + "      1   0.5266013E+04   0.8381120E+03   0.0000000E+00\n"           # 带摩擦接触（不对称）：少一列
                        "      2   0.3140832E+05   0.4998790E+04   0.6283185E+01\n\n     P A R T\n")
    assert modal.read_freqs(p) == [(1, 838.112), (2, 4998.79)]
    assert modal.read_eigen(p)[1][2] == pytest.approx(1.0, rel=1e-6)


# ------------------------------------------------------------------ 旋转悬臂梁


def test_rotating_cantilever(tmp_path):
    _need_fea()
    L, b = 300.0, 10.0
    step = _write(tmp_path / "blade.step", lambda o: o.addBox(0, 0, 0, L, b, b))
    f = _faces(step)
    w0 = math.sqrt(E * b * b / 12 / (RHO * L ** 4))                                   # √(EI/ρAL⁴)
    om = 3.0 * w0
    s, v = _ok(_go([("b", step)], [{"type": "fixed", "body": "b", "faces": [_plane(f, 0, 0)]}],
                   [{"type": "centrifugal", "body": "b", "speed_rpm": om * 60 / (2 * math.pi),
                     "axis": {"origin_mm": [0, b / 2, b / 2], "dir": [0, 0, 1]}}], size=5.0))
    lag, flap = (2 * math.pi * s["freqs"][i]["hz"] / w0 for i in (0, 1))
    for (zh, en), got, ref in (((("挥舞一阶系数", "flapwise coefficient")), flap, 4.7973),
                               ((("摆振一阶系数", "lagwise coefficient")), lag, math.sqrt(4.7973 ** 2 - 9))):
        record((zh, en), got, ref, tol=0.015, formula="ω/√(EI/ρAL⁴), η = 3")
        assert got == pytest.approx(ref, rel=0.015)
    assert v["零频个数"] == "pass"
    assert any("陀螺" in n for n in s["trust"]["notes"])


# ------------------------------------------------------------------ 接触压紧、螺栓预紧


def _halves(tmp_path, b, L, gap=0.0):
    a = _write(tmp_path / "a.step", lambda o: o.addBox(0, 0, 0, L / 2, b, b))
    c = _write(tmp_path / "c.step", lambda o: o.addBox(L / 2 + gap, 0, 0, L / 2, b, b))
    w = _write(tmp_path / "w.step", lambda o: o.addBox(0, 0, 0, L, b, b))
    return a, c, w


def _timoshenko_hz(b, L, p_n):
    """方截面 Timoshenko 悬臂梁受端面跟随压力 p_n（始终垂直于端面）的一阶弯曲频率。状态量 [w, θ, Q, M]，逐频率用矩阵指数推到自由端。"""
    from scipy.linalg import expm
    from scipy.optimize import brentq

    area, inertia, flex = b * b, b ** 4 / 12, 1 / (5 / 6 * E / 2.6 * b * b)            # k = 5/6，ν = 0.3
    c = 1 / (1 - flex * p_n)
    slope = np.array([0, c, flex * c, 0])                                              # w' = θ + V/(kGA)，V = Q + P·w'

    def end(hz):
        w2 = (2 * math.pi * hz) ** 2
        a = np.array([slope, [0, 0, 0, 1 / (E * inertia)], [-RHO * area * w2, 0, 0, 0], -(np.array([0, 0, 1, 0]) + p_n * slope)])
        a[3, 1] -= RHO * inertia * w2
        t = expm(a * L)[:, 2:]
        q = t[2] + p_n * t[1]                                                          # 自由端：M = 0，Q = −P·θ（压力跟着端面转）
        return t[3, 0] * q[1] - t[3, 1] * q[0]

    f0 = 3.516 / (2 * math.pi) * math.sqrt(E * inertia / (RHO * area)) / L ** 2
    return brentq(end, 0.85 * f0, 1.05 * f0)


@pytest.mark.parametrize("mu", [0.0, 0.3])
def test_pressed_contact_equals_whole_bar(tmp_path, mu):
    _need_fea()
    b, L = 20.0, 120.0
    a, c, w = _halves(tmp_path, b, L)
    fa, fc, fw = _faces(a), _faces(c), _faces(w)
    con = {"type": "contact", "id": "c1", "a": {"body": "c", "faces": [_plane(fc, 0, L / 2)]}, "b": {"body": "a", "faces": [_plane(fa, 0, L / 2)]}}
    if mu:
        con["friction_coefficient"] = mu
    fix = {"type": "fixed", "body": "a", "faces": [_plane(fa, 0, 0)]}
    s, v = _ok(_go([("a", a), ("c", c)], [fix], [{"type": "pressure", "body": "c", "faces": [_plane(fc, 0, L)], "value_mpa": 20}], [con]))
    whole, _v = _ok(_go([("w", w)], [{"type": "fixed", "body": "w", "faces": [_plane(fw, 0, 0)]}],
                        [{"type": "pressure", "body": "w", "faces": [_plane(fw, 0, L)], "value_mpa": 20}]))
    assert v["接触状态"] == "pass"
    assert s["frozen_contact"][0]["normal_force_n"] == pytest.approx(20 * b * b, rel=0.03)
    if mu:                                                                            # 有摩擦：贴合面不滑，就是一根整杆
        record(("压紧两段杆的一阶频率", "first frequency of the pressed two-piece bar"), s["freqs"][0]["hz"], whole["freqs"][0]["hz"],
               tol=0.01, unit="Hz", formula="整杆 / whole bar")
        assert s["freqs"][0]["hz"] == pytest.approx(whole["freqs"][0]["hz"], rel=0.01)
        ref = _timoshenko_hz(b, L, 20 * b * b)                                        # 不经过求解器的参考值
        record(("压紧两段杆的一阶频率（梁理论）", "first frequency of the pressed two-piece bar (beam theory)"), s["freqs"][0]["hz"], ref,
               tol=0.01, unit="Hz", formula="Timoshenko 梁 + 端面跟随压力 / Timoshenko beam with follower end pressure")
        assert s["freqs"][0]["hz"] == pytest.approx(ref, rel=0.01)
    else:                                                                             # 无摩擦：贴合面能横向滑开，频率明显低，且照实给出
        assert s["freqs"][0]["hz"] < 0.5 * whole["freqs"][0]["hz"]
    assert any("冻结" in n for n in s["trust"]["notes"])


def test_bolt_preload_clamps_two_blocks(tmp_path):
    _need_fea()
    w, h = 40.0, 20.0
    d, t = 12.0, 2.0                                                                  # 上下各一个小凸台当螺栓头 / 螺母的承压面

    def block(z, boss_z):
        return lambda o: o.fuse([(3, o.addBox(0, 0, z, w, w, h))], [(3, o.addBox((w - d) / 2, (w - d) / 2, boss_z, d, d, t))])
    a, b = _write(tmp_path / "a.step", block(h, 2 * h)), _write(tmp_path / "b.step", block(0, -t))
    fa, fb = _faces(a), _faces(b)
    con = {"type": "contact", "id": "c1", "a": {"body": "a", "faces": [_plane(fa, 2, h)]}, "b": {"body": "b", "faces": [_plane(fb, 2, h)]},
           "friction_coefficient": 0.2}
    bolt = {"type": "bolt", "id": "m8", "head": {"body": "a", "faces": [_plane(fa, 2, 2 * h + t)]}, "thread": {"body": "b", "faces": [_plane(fb, 2, -t)]},
            "nominal_diameter_mm": 8, "pitch_mm": 1.25, "material": STEEL, "property_class": "10.9", "preload_n": 15000}
    glue = {**con, "type": "bonded"}
    glue.pop("friction_coefficient")
    fix = [{"type": "fixed", "body": "b", "faces": [_plane(fb, 0, 0)]}]
    s, v = _ok(_go([("a", a), ("b", b)], fix, [], [con, bolt], size=12.0))
    g, _ = _ok(_go([("a", a), ("b", b)], fix, [], [glue, bolt], size=12.0))
    assert v["接触状态"] == "pass" and v["零频个数"] == "pass"
    assert s["frozen_contact"][0]["normal_force_n"] == pytest.approx(15000, rel=0.03)
    assert 0.85 * g["freqs"][0]["hz"] < s["freqs"][0]["hz"] < g["freqs"][0]["hz"]      # 螺栓头小、只压住中间，边缘略张开：比整面粘死软一点


def test_open_contact_is_unknown(tmp_path):
    _need_fea()
    b, L = 20.0, 120.0
    a, c, _w = _halves(tmp_path, b, L, gap=0.05)
    fa, fc = _faces(a), _faces(c)
    con = {"type": "contact", "id": "c1", "a": {"body": "c", "faces": [_plane(fc, 0, L / 2 + 0.05)]}, "b": {"body": "a", "faces": [_plane(fa, 0, L / 2)]}}
    s, v = _ok(_go([("a", a), ("c", c)], [{"type": "fixed", "body": "a", "faces": [_plane(fa, 0, 0)]},
                                          {"type": "fixed", "body": "c", "faces": [_plane(fc, 0, L + 0.05)]}],
                   [{"type": "force", "body": "c", "faces": [_plane(fc, 2, b)], "vector_n": [0, 0, -10]}], [con]))
    assert v["接触状态"] == "unknown" and s["trust"]["verdict"] == "unknown"


# ------------------------------------------------------------------ 失稳、不许的组合


def test_beyond_buckling_gives_no_frequency(tmp_path):
    _need_fea()
    L, b = 200.0, 10.0
    step = _write(tmp_path / "col.step", lambda o: o.addBox(0, 0, 0, L, b, b))
    f = _faces(step)
    pcr = math.pi ** 2 * E * (b ** 4 / 12) / (2 * L) ** 2                             # 一端固定一端自由
    r = _go([("b", step)], [{"type": "fixed", "body": "b", "faces": [_plane(f, 0, 0)]}],
            [{"type": "force", "body": "b", "faces": [_plane(f, 0, L)], "vector_n": [-1.3 * pcr, 0, 0]}])
    assert r["status"] != "ok"
    assert "失稳" in str(r["messages"])


def test_contact_needs_prestress():
    st = {"format": "fea-study/1", "name": "x", "bodies": [{"id": k, "step_path": f"{k}.step", "material": STEEL} for k in "ab"],
          "supports": [{"type": "fixed", "body": "a", "faces": [1]}], "loads": [{"type": "force", "body": "b", "faces": [2], "vector_n": [0, 0, 1]}],
          "connections": [{"type": "contact", "a": {"body": "a", "faces": [2]}, "b": {"body": "b", "faces": [1]}}],
          "steps": [{"id": "m", "type": "modal"}]}
    with pytest.raises(S.StudyInvalid, match="预应力"):
        S.validate(st)
    S.validate({**st, "steps": [{"id": "m", "type": "modal", "prestress": True}]})
    with pytest.raises(S.StudyInvalid, match="预应力"):
        S.validate({**st, "steps": [{"id": "m", "type": "modal", "prestress": True},
                                    {"id": "h", "type": "harmonic", "f_min_hz": 1, "f_max_hz": 9, "damping_ratio": 0.02}]})
