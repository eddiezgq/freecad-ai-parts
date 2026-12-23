"""细则-F13 PR ④（ADR-0299）：完全法瞬态。不联网、不调用 LLM。

参考值与出处：
- 弹性：同一悬臂、同一载荷的模态叠加（analysis/fea/dynamics.py，另有解析解标准题）；另与欧拉–伯努利悬臂突加端力的级数解比
  （前 5 阶，端部振型值² = 4/M；Chopra《Dynamics of Structures》第 17 章）。
- 弹塑性：集中质量 + 双线性拉杆，突加恒力 F；最大位移由能量平衡 F·x = ∫R dx（Biggs《Introduction to Structural Dynamics》第 2 章；
  Newmark 1959）。
- 弹性细杆撞挡块（一维波动解）：接触力 ρcvA、接触时间 2L/c、冲量 2mv（Johnson《Impact Strength of Materials》第 1 章；Goldsmith《Impact》）。
- 瑞利阻尼：ζ(ω) = α/(2ω) + βω/2（Chopra《Dynamics of Structures》第 11 章）。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis.fea import direct as DT
from analysis.fea import study as S
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.verification import record

STEEL = "45-QT"
E, RHO = 210000.0, 7850e-12
STEP = [{"time_s": 0, "factor": 1}, {"time_s": 1, "factor": 1}]


def _tr(t_end, dt, dmax, **kw):
    return {"id": "t", "type": "transient", "method": "direct", "end_time_s": t_end, "time_step_s": dt, "max_increment_s": dmax, "amplitude": STEP, **kw}


def _go(bodies, sup, loads, steps, size, conns=(), probes=()):
    return analysis.run("fea", {"format": "fea-study/1", "name": "f13", "bodies": bodies, "supports": sup, "loads": loads, "connections": list(conns),
                                "steps": steps, "mesh": {"size_mm": size}, "probes": list(probes), "checks": {"convergence": False}})


def _ok(r):
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"]
    return s, {x["name"]: x["verdict"] for x in s[0]["trust"]["items"]}


# ------------------------------------------------------------------ 纯计算


def test_rayleigh_and_helpers():
    a, b = DT.rayleigh(0.02, 50, 500)
    assert DT.ratio_at(a, b, 50) == pytest.approx(0.02) and DT.ratio_at(a, b, 500) == pytest.approx(0.02) and DT.ratio_at(a, b, 1000) > 0.03
    assert np.allclose(DT.output_times(1.0, 0.25), [0.25, 0.5, 0.75, 1.0]) and np.allclose(DT.output_times(1.0, 0.4), [0.4, 0.8, 1.0])
    t = np.linspace(0, 1, 6)
    y = 4 * t * (1 - t)                                                               # 顶点在 0.5、为 1，采样点最高 0.96
    assert DT.parabola_peak(t, y) == pytest.approx(1.0, abs=0.01)


# ------------------------------------------------------------------ 弹性：对模态叠加


def _cantilever_step_peak(L, b, force, zeta, t_end):
    """方截面悬臂端部突加恒力的端部峰值位移：u = Σ 4F/(M·ω²)·[1 − e^(−ζωt)(cos ω_d t + ζω/ω_d·sin ω_d t)]。"""
    m, t, u = RHO * b * b * L, np.linspace(0, t_end, 20001), 0.0
    for bl in (1.87510407, 4.69409113, 7.85475744, 10.99554073, 14.13716839):
        w = bl ** 2 * math.sqrt(E * b * b / 12 / RHO) / L ** 2
        wd = w * math.sqrt(1 - zeta * zeta)
        u = u + 4 * force / (m * w * w) * (1 - np.exp(-zeta * w * t) * (np.cos(wd * t) + zeta * w / wd * np.sin(wd * t)))
    return float(u.max())


def test_cantilever_matches_modal_superposition(tmp_path):
    _need_fea()
    L, b = 200.0, 10.0
    p = _write(tmp_path / "c.step", lambda o: o.addBox(0, 0, 0, L, b, b))
    f = _faces(p)
    T = 1 / (3.516 / (2 * math.pi) * math.sqrt(E * b * b / 12 / RHO) / L ** 2)
    ray = {"damping_ratio": 0.02, "f1_hz": 1 / T, "f2_hz": 6 / T}
    (d, m), v = _ok(_go([{"id": "b", "step_path": p, "material": STEEL}], [{"type": "fixed", "body": "b", "faces": [_plane(f, 0, 0)]}],
                        [{"type": "force", "body": "b", "faces": [_plane(f, 0, L)], "vector_n": [0, 0, -50]}],
                        [_tr(1.5 * T, T / 50, T / 50, rayleigh=ray),
                         {"id": "m", "type": "transient", "end_time_s": 1.5 * T, "time_step_s": T / 50, "damping_ratio": 0.02, "amplitude": STEP}], 8.0,
                        probes=[{"id": "tip", "point_mm": [L, 0, 0]}]))
    record(("完全法瞬态：悬臂突加力的峰值位移", "direct transient: peak displacement of a suddenly loaded cantilever"), d["u_max_mm"], m["u_max_mm"],
           tol=0.03, unit="mm", formula="模态叠加 / modal superposition")
    assert d["u_max_mm"] == pytest.approx(m["u_max_mm"], rel=0.03)
    ref = _cantilever_step_peak(L, b, 50.0, 0.02, 1.5 * T)                             # 不经过求解器的参考值
    record(("完全法瞬态：悬臂突加力的峰值位移（级数解）", "direct transient: peak displacement of a suddenly loaded cantilever (series)"), d["u_max_mm"], ref,
           tol=0.02, unit="mm", formula="Σ 4F/(Mω²)·[1 − e^(−ζωt)(cos ω_d t + …)]")
    assert d["u_max_mm"] == pytest.approx(ref, rel=0.02)
    assert v["步长"] == "pass" and v["输出间隔"] == "pass" and d["completed"]
    a, c = np.array(d["probes"][0]["u_mm"][2]), np.array(m["probes"][0]["u_mm"][2])
    assert len(a) == len(c) and np.abs(a - c).max() < 0.05 * np.abs(c).max()            # 整条曲线
    assert d["surface"]["vm"] and d["rayleigh"]["alpha_per_s"] > 0


# ------------------------------------------------------------------ 弹塑性


def test_elastoplastic_bar_with_end_mass(tmp_path):
    _need_fea()
    L, b, M = 100.0, 10.0, 50.0                                                        # 端部 50 kg，杆自身 0.08 kg
    p = _write(tmp_path / "bar.step", lambda o: o.addBox(0, 0, 0, L, b, b))
    f = _faces(p)
    sy, H = 355.0, 2100.0
    body = {"id": "b", "step_path": p, "material": STEEL,
            "plasticity": {"model": "curve", "source": "标准题：双线性", "points": [{"true_stress_mpa": sy, "plastic_strain": 0}, {"true_stress_mpa": sy + H * 0.1, "plastic_strain": 0.1}]}}
    A, k = b * b, E * b * b / L
    Fy, xy = sy * A, sy * A / k
    F, kt = 0.75 * Fy, E * H / (E + H) * A / L
    B, C = Fy - F, k * xy * xy / 2 - F * xy                                             # k·xy²/2 + Fy·d + kt·d²/2 = F·(xy + d)
    x = xy + (-B + math.sqrt(B * B - 2 * kt * C)) / kt
    T = 2 * math.pi / math.sqrt(k / (M / 1000))
    sup = [{"type": "displacement", "body": "b", "faces": [_plane(f, 0, 0)], "ux_mm": 0}, {"type": "displacement", "body": "b", "faces": [_plane(f, 1, 0)], "uy_mm": 0},
           {"type": "displacement", "body": "b", "faces": [_plane(f, 2, 0)], "uz_mm": 0}]
    end = _plane(f, 0, L)
    (s,), v = _ok(_go([body], sup, [{"type": "force", "body": "b", "faces": [end], "vector_n": [F, 0, 0]}, {"type": "mass", "body": "b", "faces": [end], "mass_kg": M}],
                      [_tr(T, T / 60, T / 60)], 10.0, probes=[{"id": "end", "point_mm": [L, 0, 0]}]))
    got = max(s["probes"][0]["u_mm"][0])
    record(("完全法瞬态：弹塑性拉杆突加恒力的最大位移", "direct transient: elastoplastic bar under a suddenly applied force"), got, x, tol=0.02, unit="mm",
           formula="F·x = ∫R dx")
    assert got == pytest.approx(x, rel=0.02)
    assert s["peeq_max"] > 0 and v["步长"] == "pass"


# ------------------------------------------------------------------ 有间隙的接触


def test_bar_hits_a_stop(tmp_path):
    """细杆在惯性力下先匀加速走过间隙，再撞上挡块：接触力 ρcA(v + g·t)、接触时间 2L/c、冲量 2mv + mg·2L/c（一维波动解）"""
    _need_fea()
    L, b, gap, g = 60.0, 5.0, 0.0125, 1.0e7                                              # g：mm/s²（10⁴ m/s²）
    bar = _write(tmp_path / "bar.step", lambda o: o.addBox(0, 0, gap, b, b, L))
    stop = _write(tmp_path / "stop.step", lambda o: o.addBox(0, 0, -b, b, b, b))
    fb, fs = _faces(bar), _faces(stop)
    sup = [{"type": "displacement", "body": "k", "faces": [_plane(fb, 0, 0)], "ux_mm": 0}, {"type": "displacement", "body": "k", "faces": [_plane(fb, 1, 0)], "uy_mm": 0},
           {"type": "fixed", "body": "s", "faces": [_plane(fs, 2, -b)]}]
    con = {"type": "contact", "id": "c1", "a": {"body": "k", "faces": [_plane(fb, 2, gap)]}, "b": {"body": "s", "faces": [_plane(fs, 2, 0)]}}
    c, m = math.sqrt(E / RHO), RHO * L * b * b
    t0, v0, Tc = math.sqrt(2 * gap / g), math.sqrt(2 * gap * g), 2 * L / c
    r = _go([{"id": "k", "step_path": bar, "material": STEEL}, {"id": "s", "step_path": stop, "material": STEEL}], sup,
            [{"type": "gravity", "body": "k", "acceleration_m_s2": [0, 0, -g / 1000]}], [_tr(t0 + 1.3 * Tc, 1e-6, 1e-6, increment_check=False)], 5.0, [con],
            probes=[{"id": "far", "point_mm": [0, 0, L + gap]}])
    (s,), v = _ok(r)
    t, u = np.array(s["times_s"]), np.array(s["probes"][0]["u_mm"][2])
    free = t < 0.98 * t0
    assert np.abs(u[free] + g * t[free] ** 2 / 2).max() < 0.02 * gap                    # 碰上之前：匀加速
    fc = np.array([0.0 if x is None else x for x in s["contact_forces"][0]["normal_force_n"]])
    J, want = float(np.trapezoid(fc, t)), 2 * m * v0 + m * g * Tc
    mid = (t > t0 + 0.2 * Tc) & (t < t0 + 0.8 * Tc)
    ratio = float(np.mean(fc[mid] / (RHO * c * b * b * (v0 + g * (t[mid] - t0)))))
    record(("完全法瞬态：撞击的冲量", "direct transient: impulse of an impact"), J, want, tol=0.03, unit="N·s", formula="2mv + mg·2L/c")
    assert fc[free].max() == 0 and J == pytest.approx(want, rel=0.03)
    assert ratio == pytest.approx(1.0, rel=0.05)
    assert v["步长"] == "unknown"                                                       # 没做减半核查：不判通过


# ------------------------------------------------------------------ 核查


def test_coarse_increment_is_unknown(tmp_path):
    _need_fea()
    L, b = 200.0, 10.0
    p = _write(tmp_path / "c.step", lambda o: o.addBox(0, 0, 0, L, b, b))
    f = _faces(p)
    T = 1 / (3.516 / (2 * math.pi) * math.sqrt(E * b * b / 12 / RHO) / L ** 2)
    (s,), v = _ok(_go([{"id": "b", "step_path": p, "material": STEEL}], [{"type": "fixed", "body": "b", "faces": [_plane(f, 0, 0)]}],
                      [{"type": "force", "body": "b", "faces": [_plane(f, 0, L)], "vector_n": [0, 0, -50]}], [_tr(2 * T, T / 2.5, T / 2.5)], 10.0))
    assert v["步长"] == "unknown" or v["输出间隔"] == "unknown"
    assert s["trust"]["verdict"] == "unknown"


def test_preload_carries_into_transient(tmp_path):
    """绑定加螺栓：先拧紧（静力）再开始瞬态，预紧应力要原样带进来（外载只有 1 N）"""
    _need_fea()
    w, h, d, t = 20.0, 10.0, 8.0, 2.0

    def block(z, boss_z):
        return lambda o: o.fuse([(3, o.addBox(0, 0, z, w, w, h))], [(3, o.addBox((w - d) / 2, (w - d) / 2, boss_z, d, d, t))])
    a, b = _write(tmp_path / "a.step", block(h, 2 * h)), _write(tmp_path / "b.step", block(0, -t))
    fa, fb = _faces(a), _faces(b)
    con = [{"type": "bonded", "id": "c1", "a": {"body": "a", "faces": [_plane(fa, 2, h)]}, "b": {"body": "b", "faces": [_plane(fb, 2, h)]}},
           {"type": "bolt", "id": "m5", "head": {"body": "a", "faces": [_plane(fa, 2, 2 * h + t)]}, "thread": {"body": "b", "faces": [_plane(fb, 2, -t)]},
            "nominal_diameter_mm": 5, "pitch_mm": 0.8, "material": STEEL, "property_class": "8.8", "preload_n": 5000}]
    bodies = [{"id": "a", "step_path": a, "material": STEEL}, {"id": "b", "step_path": b, "material": STEEL}]
    (s, st), _v = _ok(_go(bodies, [{"type": "fixed", "body": "b", "faces": [_plane(fb, 0, 0)]}],
                          [{"type": "force", "body": "a", "faces": [_plane(fa, 0, w)], "vector_n": [0, 0, -1]}],
                          [_tr(3e-5, 1e-5, 1e-5, increment_check=False), {"id": "s", "type": "static"}], 10.0, con))
    assert s["completed"] and st["vm_peak_all_mpa"] > 50
    assert all(x == pytest.approx(st["vm_peak_all_mpa"], rel=0.01) for x in s["vm_max_curve_mpa"][1:])


def test_first_increment_is_small_when_already_pressed(tmp_path, monkeypatch):
    """回归：CalculiX 起步的初始加速度没算进接触力，压着起步时第一步取大了，接触力会假波动 30 %（细则-F13 PR ④）——
    几何上压进去（过盈）或先拧紧时第一步取上限的千分之一；只是贴着、有间隙的不用（不然白白多算近百步）"""
    import os

    from analysis.fea import solve
    _need_fea()
    p = _write(tmp_path / "c.step", lambda o: o.addBox(0, 0, 0, 10, 10, 10))
    seen = []

    def stop(ccx, tmp, *a, **k):
        with open(os.path.join(tmp, "job.inp")) as f:
            seen.append(f.read())
        raise RuntimeError("只看输入")
    monkeypatch.setattr(solve, "_ccx", stop)
    fp = _faces(p)
    for k, z in enumerate((9.999, 10.0, 10.05)):                                       # 压进 1 μm、贴着、留缝
        q = _write(tmp_path / f"d{k}.step", lambda o, z=z: o.addBox(0, 0, z, 10, 10, 10))
        fq = _faces(q)
        _go([{"id": "a", "step_path": p, "material": STEEL}, {"id": "b", "step_path": q, "material": STEEL}],
            [{"type": "fixed", "body": "a", "faces": [_plane(fp, 2, 0)]}, {"type": "displacement", "body": "b", "faces": [_plane(fq, 0, 0)], "ux_mm": 0, "uy_mm": 0}],
            [{"type": "force", "body": "b", "faces": [_plane(fq, 2, z + 10)], "vector_n": [0, 0, -1000]}], [_tr(4e-6, 2e-6, 2e-6)], 10.0,
            [{"type": "contact", "id": "c1", "a": {"body": "b", "faces": [_plane(fq, 2, z)]}, "b": {"body": "a", "faces": [_plane(fp, 2, 10)]}}])
    dt = [float(x.split("*DYNAMIC")[1].splitlines()[1].split(",")[0]) for x in seen if "*DYNAMIC" in x]
    assert dt == pytest.approx([2e-9, 2e-6, 2e-6])


def test_stop_keeps_what_was_computed(tmp_path, monkeypatch):
    from analysis.fea import solve
    _need_fea()
    p = _write(tmp_path / "c.step", lambda o: o.addBox(0, 0, 0, 100, 10, 10))
    f = _faces(p)
    real, n = DT.step_times, [0]

    def times(sta, step):                                                              # 算出 8 个增量时，相当于人点了“停止”
        r = real(sta, step)
        if len(r) >= 8 and not n[0]:
            n[0] = 1
            solve.CANCEL.set()
        return r
    monkeypatch.setattr(DT, "step_times", times)
    r = _go([{"id": "b", "step_path": p, "material": STEEL}], [{"type": "fixed", "body": "b", "faces": [_plane(f, 0, 0)]}],
            [{"type": "force", "body": "b", "faces": [_plane(f, 0, 100)], "vector_n": [0, 0, -50]}], [_tr(0.3, 1e-4, 1e-4), {"id": "s", "type": "static"}], 4.0)
    solve.CANCEL.clear()
    (s,), v = _ok(r)
    assert s["stopped"] and not s["completed"] and v["算完没有"] == "unknown"
    assert 2 <= len(s["times_s"]) < 10000 and s["u_max_mm"] > 0
    assert len(r["data"]["steps"]) == 1                                                 # 后面的分析步不再算


def test_validate_direct():
    base = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "b", "step_path": "b.step", "material": STEEL, "plasticity": {"model": "perfectly_plastic"}}],
            "supports": [{"type": "fixed", "body": "b", "faces": [1]}], "loads": [{"type": "force", "body": "b", "faces": [2], "vector_n": [0, 0, 1]}]}
    S.validate({**base, "steps": [_tr(1, 0.1, 0.1)]})
    with pytest.raises(S.StudyInvalid, match="完全法"):
        S.validate({**base, "steps": [_tr(1, 0.1, 0.1), {"id": "m", "type": "modal"}]})
    with pytest.raises(S.StudyInvalid, match="第二个频率"):
        S.validate({**base, "steps": [_tr(1, 0.1, 0.1, rayleigh={"damping_ratio": 0.02, "f1_hz": 9, "f2_hz": 5})]})
