"""《多体动力学》书第 6 章线索第 15 条（问渠 CAD 0.5 细则 A1-1）：接近极限位置、采样点落在死点上。

验证题：非 Grashof 四杆（60、70、50、100 mm）曲柄 10 rpm 从 60° 起，在离极限位置 Δt = 1e-2 s 时已提示“接近极限位置”，
并按趋势估出到极限位置的时刻；滑块驱动的曲柄滑块（x = −r·sin 2πt，400 步）报 4 次经过死点，落在死点上的采样点
曲柄角速度不再是 0（极限值 2π/√(1 ∓ r/l)）。"""
import math

import numpy as np

from analysis.mbd.dae.run import run_model

MM = 1000.0
INERT = {"ixx": 1e-4, "iyy": 1e-4, "izz": 1e-4}


def _body(bid, c):
    return {"id": bid, "mass_kg": 0.2, "cm_mm": (np.asarray(c, float) * MM).tolist(), "inertia_kg_m2": INERT}


def _rev(jid, i, j, p):
    return {"id": jid, "type": "revolute", "body_i": i, "body_j": j, "point_mm": (np.asarray(p, float) * MM).tolist(),
            "axis": [0, 0, 1]}


def _fourbar_solve(a, b, c, d, th):
    """曲柄角 th 时摇杆角（上支）"""
    A = np.array([a * math.cos(th), a * math.sin(th)])
    O4 = np.array([d, 0.0])
    e = np.linalg.norm(O4 - A)
    ang = math.atan2(*(O4 - A)[::-1])
    gam = math.acos((e * e + c * c - b * b) / (2 * e * c))
    p4 = ang + math.pi - gam
    return A, O4 + c * np.array([math.cos(p4), math.sin(p4)])


def _limit_time():
    a, b, c, d = 0.06, 0.07, 0.05, 0.10
    # 连杆与摇杆共线：|O4A| = b + c
    th = math.acos((a * a + d * d - (b + c) ** 2) / (2 * a * d))
    return a, b, c, d, (th - math.radians(60)) / (10 * 2 * math.pi / 60)


def test_near_limit_warning():
    a, b, c, d, t_lim = _limit_time()
    A, B = _fourbar_solve(a, b, c, d, math.radians(60))
    O4 = np.array([d, 0, 0])
    A3, B3 = np.r_[A, 0], np.r_[B, 0]
    model = {"format": "mbd-model/1", "name": "非 Grashof 四杆", "gravity_mm_s2": [0, 0, 0],
             "bodies": [_body("crank", A3 / 2), _body("coupler", (A3 + B3) / 2), _body("rocker", (B3 + O4) / 2)],
             "joints": [_rev("R1", "ground", "crank", [0, 0, 0]), _rev("R2", "crank", "coupler", A3),
                        _rev("R3", "coupler", "rocker", B3), _rev("R4", "ground", "rocker", O4)],
             "motions": [{"id": "m1", "joint": "R1", "dof": "rotation", "speed": 10.0}],
             "analysis": {"type": "kinematic", "end_time_s": t_lim - 1e-2, "output_steps": 10}}
    data, msgs = run_model(model)
    hit = [m for m in msgs if m.startswith("接近极限位置")]
    assert hit, msgs
    tl = float(hit[0].split("约 t = ")[1].split(" s")[0])
    assert abs(tl - t_lim) < 1e-3
    assert len(data["jacobian_sigma_rel"]) == len(data["times_s"])
    # 离极限位置远时不提示
    model["analysis"]["end_time_s"] = 0.3
    _, msgs2 = run_model(model)
    assert not [m for m in msgs2 if m.startswith("接近极限位置")]


def test_dead_point_sample_velocity():
    r, l = 0.04, 0.14
    xs = lambda th: r * math.cos(th) + math.sqrt(l * l - (r * math.sin(th)) ** 2)
    xmid = (xs(0) + xs(math.pi)) / 2
    lo, hi = 0.0, math.pi
    for _ in range(80):
        m = (lo + hi) / 2
        lo, hi = (m, hi) if xs(m) > xmid else (lo, m)
    th0 = (lo + hi) / 2
    A = r * np.array([math.cos(th0), math.sin(th0), 0])
    B = np.array([xs(th0), 0, 0])
    model = {"format": "mbd-model/1", "name": "曲柄滑块", "gravity_mm_s2": [0, 0, 0],
             "bodies": [_body("crank", A / 2), _body("rod", (A + B) / 2), _body("slider", B)],
             "joints": [_rev("R1", "ground", "crank", [0, 0, 0]), _rev("R2", "crank", "rod", A),
                        {"id": "S3", "type": "spherical", "body_i": "rod", "body_j": "slider", "point_mm": (B * MM).tolist()},
                        {"id": "P4", "type": "translational", "body_i": "ground", "body_j": "slider",
                         "point_mm": (B * MM).tolist(), "axis": [1, 0, 0]}],
             "motions": [{"id": "m1", "joint": "P4", "dof": "translation", "function": f"{-r * MM:.12f}*sin(2*PI*time)"}],
             "analysis": {"type": "kinematic", "end_time_s": 2.0, "output_steps": 400}}
    data, msgs = run_model(model)
    assert any(m.startswith("经过死点 4 次") for m in msgs), msgs
    assert any("正好落在死点上" in m for m in msgs)
    t = np.array(data["times_s"])
    w = np.radians(np.array(data["bodies"]["crank"]["w_deg_s"])[:, 2])
    lim_bdc = 2 * math.pi / math.sqrt(1 - r / l)
    lim_tdc = 2 * math.pi / math.sqrt(1 + r / l)
    for tt, lim in ((0.25, lim_bdc), (0.75, lim_tdc), (1.25, lim_bdc), (1.75, lim_tdc)):
        i = int(np.argmin(np.abs(t - tt)))
        assert abs(abs(w[i]) / lim - 1) < 1e-3, (tt, w[i], lim)
