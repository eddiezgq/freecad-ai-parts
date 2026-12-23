"""细则-F13 PR ③（ADR-0299）：响应谱。不联网、不调用 LLM。

参考值与出处：
- 单自由度（弹性地基上的刚块）：相对位移 = Sa/ω²；支承反力 = m·Sa（Chopra《Dynamics of Structures》第 6 章）。
- 各阶合并的相关系数：Der Kiureghian 1981；U.S. NRC Regulatory Guide 1.92 第 3 版（2012）式 4。
- 缺失质量：频率很高的件跟着支承一起动，支承反力 = 总质量 × ZPA（同一导则，Kennedy 的缺失质量法）；
  端部位移 = ρaL²/(2E)（等截面杆受自身惯性力拉伸，材料力学）。
- 冲击：由时程逐个单自由度积分得到谱，再用谱算；对同一冲击的瞬态分析。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis.fea import dynamics as D
from analysis.fea import study as S
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.verification import record

STEEL = "45-QT"
E, RHO = 210000.0, 7850e-12
FLAT = [{"frequency_hz": 1, "accel_m_s2": 10}, {"frequency_hz": 5000, "accel_m_s2": 10}]


def _rs(i="r", spec=FLAT, d=((0, 0, 1),), z=0.05, **kw):
    return {"id": i, "type": "response_spectrum", "spectrum": spec, "damping_ratio": z, "directions": [{"direction": list(x)} for x in d], **kw}


def _go(step, sup, steps, size, loads=(), probes=()):
    return analysis.run("fea", {"format": "fea-study/1", "name": "f13", "bodies": [{"id": "b", "step_path": step, "material": STEEL}],
                                "supports": sup, "loads": list(loads), "steps": steps, "mesh": {"size_mm": size}, "probes": list(probes),
                                "checks": {"convergence": False}})


def _ok(r):
    assert r["status"] == "ok", r["messages"]
    return {s["id"]: (s, {x["name"]: x["verdict"] for x in s["trust"]["items"]}) for s in r["data"]["steps"]}


def _bar(tmp_path, L, b=10.0):
    _need_fea()
    step = _write(tmp_path / "bar.step", lambda o: o.addBox(0, 0, 0, L, b, b))
    return step, [{"type": "fixed", "body": "b", "faces": [_plane(_faces(step), 0, 0)]}]


# ------------------------------------------------------------------ 公式


def test_cqc_coefficients():
    om, z = np.array([100.0, 105.0, 300.0]), 0.05
    R = D.cqc_matrix(om, z)
    r = 1.05
    assert R[0, 1] == pytest.approx(8 * z * z * (1 + r) * r ** 1.5 / ((1 - r * r) ** 2 + 4 * z * z * r * (1 + r) ** 2), rel=1e-12)
    assert np.allclose(R, R.T) and np.allclose(np.diag(R), 1) and R[0, 2] < 0.01      # 对称；自己和自己 = 1；分得开的几乎不相关
    assert D.close_pairs([10, 10.9, 20], 0.02) == [(1, 2)] and D.close_pairs([10, 12.4, 20], 0.05) == [(1, 2)]


def test_spectrum_interpolates_log_log():
    assert D.spectrum_at([(1, 1.0), (100, 100.0)], 10) == pytest.approx(10.0)


# ------------------------------------------------------------------ 单自由度


def test_sdof(tmp_path):
    _need_fea()
    ks = 0.062
    step = _write(tmp_path / "cube.step", lambda o: o.addBox(0, 0, 0, 20, 20, 20))
    sup = [{"type": "elastic_support", "body": "b", "faces": [_plane(_faces(step), 2, 0)], "stiffness_n_per_mm3": ks}]
    s, v = _ok(_go(step, sup, [_rs(n_modes=8)], 5.0, probes=[{"id": "top", "point_mm": [10, 10, 20]}]))["r"]
    k, m = ks * 400, RHO * 8000
    record(("响应谱：单自由度相对位移", "response spectrum: SDOF relative displacement"), s["probes"][0]["u_mm"][2], 1e4 * m / k, tol=0.01,
           unit="mm", formula="Sa/ω²")
    assert s["probes"][0]["u_mm"][2] == pytest.approx(1e4 * m / k, rel=0.01)
    assert s["base_force_n"][2] == pytest.approx(m * 1e4, rel=0.01)
    assert v["谱的高频端"] == "pass"


# ------------------------------------------------------------------ 相近频率


def test_close_modes_need_cqc(tmp_path):
    step, sup = _bar(tmp_path, 200.0)
    q = math.sqrt(0.5)
    r = _ok(_go(step, sup, [_rs("y", d=((0, 1, 0),)), _rs("yz", d=((0, q, q),)), _rs("s", d=((0, 1, 0),), mode_combination="srss")], 5.0,
                probes=[{"id": "tip", "point_mm": [200, 0, 0]}]))
    uy, uyz = (np.array(r[k][0]["probes"][0]["u_mm"]) for k in ("y", "yz"))
    assert np.linalg.norm(uyz) == pytest.approx(np.linalg.norm(uy), rel=0.005)        # 方截面：往哪个方向摇，端部位移大小都一样
    assert uyz[1] == pytest.approx(uyz[2], rel=0.01) and uy[2] < 0.02 * uy[1]          # 斜着摇两个分量相等；沿 y 摇不会往 z 动
    assert r["s"][1]["相近频率"] == "unknown" and "相近频率" not in r["y"][1]


# ------------------------------------------------------------------ 缺失质量


def test_missing_mass(tmp_path):
    step, sup = _bar(tmp_path, 40.0, 20.0)
    r = _ok(_go(step, sup, [_rs("a", spec=[{"frequency_hz": 1, "accel_m_s2": 10}, {"frequency_hz": 100, "accel_m_s2": 10}], d=((1, 0, 0),), n_modes=1),
                            _rs("b", spec=[{"frequency_hz": 1, "accel_m_s2": 10}, {"frequency_hz": 100, "accel_m_s2": 10}], d=((1, 0, 0),), n_modes=1,
                                missing_mass=False)], 5.0))
    w = RHO * 40 * 20 * 20 * 1e4                                                       # 总质量 × ZPA
    a, b = r["a"][0]["base_force_n"][0], r["b"][0]["base_force_n"][0]
    record(("响应谱：刚性件的支承反力", "response spectrum: base force of a rigid part"), a, w, tol=0.02, unit="N", formula="M·ZPA")
    assert a == pytest.approx(w, rel=0.02)
    ref = RHO * 1e4 * 40 ** 2 / (2 * E)                                                # 固定端不能横向收缩，实体解略小
    record(("响应谱：刚性件的端部位移", "response spectrum: tip displacement of a rigid part"), r["a"][0]["u_max_mm"], ref, tol=0.03, unit="mm",
           formula="ρaL²/(2E)")
    assert r["a"][0]["u_max_mm"] == pytest.approx(ref, rel=0.03)
    assert b < 0.5 * w and r["b"][1]["模态够不够"] == "unknown"                          # 不补：明显偏小，判未知
    # 位移、应力 = 同样加速度的静力（重力）
    g = _ok(_go(step, sup, [{"id": "g", "type": "static"}], 5.0, [{"type": "gravity", "body": "b", "acceleration_m_s2": [-1e6, 0, 0]}]))["g"][0]
    assert r["a"][0]["u_max_mm"] == pytest.approx(g["u_max_mm"] / 1e5, rel=0.02)


# ------------------------------------------------------------------ 冲击：谱 与 时程


def test_half_sine_shock_matches_transient(tmp_path):
    step, sup = _bar(tmp_path, 200.0)
    z, T, A = 0.05, 0.004, 100.0                                                       # 半正弦 4 ms、100 m/s²
    ts = np.linspace(0, T, 41)
    amp = [{"time_s": float(t), "factor": float(math.sin(math.pi * t / T))} for t in ts] + [{"time_s": 0.03, "factor": 0.0}]
    amp[40]["factor"] = 0.0
    tt = np.unique(np.concatenate([np.linspace(0, 0.03, 6001), ts]))
    p = np.interp(tt, [a["time_s"] for a in amp], [a["factor"] for a in amp]) * A
    fr = np.geomspace(20, 20000, 90)
    spec = [{"frequency_hz": float(f), "accel_m_s2": float(np.abs(D.sdof_piecewise_linear(2 * math.pi * f, z, tt, p)).max() * (2 * math.pi * f) ** 2)}
            for f in fr]
    r = _ok(_go(step, sup, [_rs(spec=spec, z=z), {"id": "t", "type": "transient", "end_time_s": 0.03, "time_step_s": 1e-5, "damping_ratio": z,
                                                  "amplitude": amp}], 5.0,
                [{"type": "gravity", "body": "b", "acceleration_m_s2": [0, 0, A]}]))
    record(("响应谱对时程：冲击峰值位移", "response spectrum vs time history: shock peak displacement"), r["r"][0]["u_max_mm"], r["t"][0]["u_max_mm"],
           tol=0.02, unit="mm", formula="同一冲击的瞬态 / transient of the same shock")
    assert r["r"][0]["u_max_mm"] == pytest.approx(r["t"][0]["u_max_mm"], rel=0.02)


# ------------------------------------------------------------------ 核查与拒绝


def test_range_and_plateau(tmp_path):
    step, sup = _bar(tmp_path, 200.0)
    steep = [{"frequency_hz": 1, "accel_m_s2": 40}, {"frequency_hz": 1000, "accel_m_s2": 10}]
    r = _ok(_go(step, sup, [_rs("a", spec=steep, n_modes=6), _rs("b", spec=steep, n_modes=6, zpa_m_s2=10)], 8.0))
    assert r["a"][1]["谱的高频端"] == "unknown" and "谱的高频端" not in r["b"][1]
    assert all(x["hz"] <= 1000 for x in r["a"][0]["modes"])                             # 谱以上的阶归缺失质量
    bad = _go(step, sup, [_rs(spec=[{"frequency_hz": 500, "accel_m_s2": 10}, {"frequency_hz": 1000, "accel_m_s2": 10}])], 8.0)
    assert bad["status"] != "ok" and "不外推" in str(bad["messages"])


def test_invalid_directions_and_spectrum():
    base = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "b", "step_path": "b.step", "material": STEEL}],
            "supports": [{"type": "fixed", "body": "b", "faces": [1]}]}
    S.validate({**base, "steps": [_rs(d=((1, 0, 0), (0, 0, 1)))]})
    for st, msg in ((_rs(d=((1, 0, 0), (1, 1, 0))), "垂直"), (_rs(d=((0, 0, 0),)), "零向量"), (_rs(spec=FLAT[::-1]), "递增")):
        with pytest.raises(S.StudyInvalid, match=msg):
            S.validate({**base, "steps": [st]})
