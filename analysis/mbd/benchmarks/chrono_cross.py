"""与 Project Chrono 交叉对比（对标表 6.4，ADR-0226，wenquest-cad 细则-0.7.6 第十三节 8）。

把 mbd-model/1 的刚体模型（构件、转动 / 移动 / 固定 / 球副、重力；可选球对平面接触）原样搭进 Chrono，
用显式 RK4 小步长积分，逐帧比构件质心位置。只在 CI 的 conda 环境里跑（conda-forge 的 pychrono，Chrono 10.x）；
PyPI 上同名的“pychrono”是无关的包（计时工具），不能用 pip 装。

单位：模型 mm、kg、kg·m²；Chrono 用 SI（m）。
"""

from __future__ import annotations

import math

import numpy as np

MM = 1e-3


def _quat_z_to(axis):
    """把 z 轴转到 axis 的四元数（Chrono 运动副的轴是坐标系的 z）"""
    import pychrono as chrono

    a = np.asarray(axis, float)
    a = a / np.linalg.norm(a)
    z = np.array([0.0, 0.0, 1.0])
    c = float(z @ a)
    if c > 1 - 1e-12:
        return chrono.ChQuaterniond(1, 0, 0, 0)
    if c < -1 + 1e-12:
        return chrono.ChQuaterniond(0, 1, 0, 0)
    v = np.cross(z, a)
    s = math.sqrt((1 + c) * 2)
    return chrono.ChQuaterniond(s / 2, v[0] / s, v[1] / s, v[2] / s)


def build(model, *, smc=False):
    """mbd-model → (Chrono 系统, {构件 id: ChBody})"""
    import pychrono as chrono

    sysm = chrono.ChSystemSMC() if smc else chrono.ChSystemNSC()
    g = np.asarray(model.get("gravity_mm_s2", [0, 0, 0]), float) * MM
    sysm.SetGravitationalAcceleration(chrono.ChVector3d(*g))
    ground = chrono.ChBody()
    ground.SetFixed(True)
    sysm.Add(ground)
    bodies = {"ground": ground}
    for b in model["bodies"]:
        if b.get("flex"):
            raise ValueError("交叉对比只做刚体")
        cb = chrono.ChBody()
        cb.SetMass(float(b["mass_kg"]))
        ii = b["inertia_kg_m2"]
        if isinstance(ii, dict):
            I = [[ii["ixx"], ii.get("ixy", 0.0), ii.get("ixz", 0.0)], [ii.get("ixy", 0.0), ii["iyy"], ii.get("iyz", 0.0)],
                 [ii.get("ixz", 0.0), ii.get("iyz", 0.0), ii["izz"]]]
        else:
            I = ii
        cb.SetInertiaXX(chrono.ChVector3d(I[0][0], I[1][1], I[2][2]))
        cb.SetInertiaXY(chrono.ChVector3d(I[0][1], I[0][2], I[1][2]))
        cb.SetPos(chrono.ChVector3d(*(np.asarray(b["cm_mm"], float) * MM)))
        sysm.Add(cb)
        bodies[b["id"]] = cb
    for j in model.get("joints", []):
        bi, bj = bodies[j["body_i"]], bodies[j["body_j"]]
        p = chrono.ChVector3d(*(np.asarray(j["point_mm"], float) * MM))
        t = j["type"]
        if t == "revolute":
            lk = chrono.ChLinkLockRevolute()
        elif t == "translational":
            lk = chrono.ChLinkLockPrismatic()
        elif t == "fixed":
            lk = chrono.ChLinkLockLock()
        elif t == "spherical":
            lk = chrono.ChLinkLockSpherical()
        else:
            raise ValueError(f"交叉对比不支持运动副类型 {t}")
        q = _quat_z_to(j.get("axis", [0, 0, 1]))
        lk.Initialize(bj, bi, chrono.ChFramed(p, q))
        sysm.Add(lk)
    return sysm, bodies


def simulate(model, times_s, dt=1e-5, *, smc=False, setup=None):
    """按 times_s 取样各构件质心（mm）。setup(sysm, bodies) 可加接触等"""
    import pychrono as chrono

    sysm, bodies = build(model, smc=smc)
    if setup is not None:
        setup(sysm, bodies)
    # 显式四阶龙格–库塔（运动副在加速度层满足）：HHT、Newmark、梯形法在 Chrono 10 里实测只有一阶收敛
    # （步长缩 10 倍、差缩 10 倍，1e-4 s 时仍差 0.09 mm），RK4 在 1e-3 s 步长就到约束漂移的底（~5e-4 mm）
    sysm.SetTimestepperType(chrono.ChTimestepper.Type_RUNGE_KUTTA)
    sysm.SetSolverType(chrono.ChSolver.Type_SPARSE_QR)       # 直接法（缺省的迭代法精度不够）
    out = {bid: [] for bid in bodies if bid != "ground"}
    t = 0.0
    for T in times_s:
        while t < T - 1e-12:
            h = min(dt, T - t)
            sysm.DoStepDynamics(h)
            t += h
        for bid, cb in bodies.items():
            if bid != "ground":
                p = cb.GetPos()
                out[bid].append([p.x / MM, p.y / MM, p.z / MM])
    return {bid: np.asarray(v) for bid, v in out.items()}


def max_cm_difference(ours, theirs):
    """两边各构件质心轨迹的最大差（mm）"""
    return max(float(np.max(np.abs(np.asarray(ours["bodies"][bid]["cm_mm"]) - theirs[bid]))) for bid in theirs)


def double_pendulum():
    """空间双摆：两根 300 mm 钢杆（1 kg），第一个转动副轴 y、第二个轴斜 30°（不共面，真正的三维运动），从水平释放"""
    I = 1.0 * 0.3 ** 2 / 12
    ax2 = [0.0, math.cos(math.radians(30)), math.sin(math.radians(30))]
    return {"format": "mbd-model/1", "name": "空间双摆", "gravity_mm_s2": [0, 0, -9810.0],
            "bodies": [{"id": "b1", "mass_kg": 1.0, "cm_mm": [150, 0, 0], "inertia_kg_m2": {"ixx": 1e-4, "iyy": I, "izz": I}},
                       {"id": "b2", "mass_kg": 1.0, "cm_mm": [450, 0, 0], "inertia_kg_m2": {"ixx": 1e-4, "iyy": I, "izz": I}}],
            "joints": [{"id": "j1", "type": "revolute", "body_i": "ground", "body_j": "b1", "point_mm": [0, 0, 0], "axis": [0, 1, 0]},
                       {"id": "j2", "type": "revolute", "body_i": "b1", "body_j": "b2", "point_mm": [300, 0, 0], "axis": ax2}],
            "analysis": {"type": "dynamic", "end_time_s": 1.0, "output_steps": 100, "rtol": 1e-11, "atol": 1e-13}}


def hertz_ball(k_n_per_mm15=1e4, R_mm=10.0, m_kg=0.1, v_mm_s=1000.0):
    """赫兹落球（无阻尼）：我们的接触 F = k·δ^1.5；Chrono SMC 的 Hertz 模型按 k = (4/3)·E*·√R 换算 E（两边 ν = 0、E 相同，E* = E/2）"""
    m = {"format": "mbd-model/1", "name": "赫兹落球", "gravity_mm_s2": [0, 0, 0.0],
         "bodies": [{"id": "ball", "mass_kg": m_kg, "cm_mm": [0, 0, R_mm + 0.5],
                     "inertia_kg_m2": {"ixx": 0.4 * m_kg * (R_mm * MM) ** 2, "iyy": 0.4 * m_kg * (R_mm * MM) ** 2,
                                       "izz": 0.4 * m_kg * (R_mm * MM) ** 2},
                     "v0_mm_s": [0, 0, -v_mm_s]}],
         "joints": [],
         "geometries": [{"id": "floor", "body": "ground", "type": "plane", "point_mm": [0, 0, 0], "normal": [0, 0, 1]},
                        {"id": "s", "body": "ball", "type": "sphere", "center_mm": [0, 0, R_mm + 0.5], "radius_mm": R_mm}],
         "contacts": [{"id": "c", "geometry_i": "floor", "geometry_j": "s", "stiffness_n_per_mm": k_n_per_mm15, "exponent": 1.5,
                       "damping_n_s_per_mm": 0.0, "penetration_mm": 1e-3}],
         "analysis": {"type": "dynamic", "end_time_s": 0.0016, "output_steps": 1600, "rtol": 1e-10, "atol": 1e-13}}
    k_si = k_n_per_mm15 * 1000 ** 1.5
    E_star = 3 * k_si / (4 * math.sqrt(R_mm * MM))
    return m, {"E_pa": 2 * E_star, "R_m": R_mm * MM, "m": m_kg, "v": v_mm_s * MM, "k_si": k_si}


def chrono_ball(par, t_end=0.0016, dt=1e-7):
    """Chrono SMC Hertz：球（初速 v 向下，起始离地 0.5 mm）落到固定的大方块上；返回 (时刻, 球心高度 m, 法向力 N)"""
    import pychrono as chrono

    sysm = chrono.ChSystemSMC()
    sysm.SetGravitationalAcceleration(chrono.ChVector3d(0, 0, 0))
    sysm.SetContactForceModel(chrono.ChSystemSMC.Hertz)
    sysm.UseMaterialProperties(True)
    sysm.SetCollisionSystemType(chrono.ChCollisionSystem.Type_BULLET)
    # Chrono 的 Bullet 碰撞不给球对方块的曲率，SMC Hertz 用缺省等效曲率半径（0.1 m）——改成球的半径（平面曲率 0），
    # 才是 k = (4/3)·E*·√R；不改的话接触刚度大 √10 倍、最大力大 58 %
    chrono.ChCollisionInfo.SetDefaultEffectiveCurvatureRadius(par["R_m"])
    mat = chrono.ChContactMaterialSMC()
    mat.SetYoungModulus(par["E_pa"])
    mat.SetPoissonRatio(0.0)
    mat.SetRestitution(1.0)
    mat.SetFriction(0.0)
    R = par["R_m"]
    ball = chrono.ChBodyEasySphere(R, par["m"] / (4 / 3 * math.pi * R ** 3), True, True, mat)
    ball.SetPos(chrono.ChVector3d(0, 0, R + 0.5e-3))
    ball.SetPosDt(chrono.ChVector3d(0, 0, -par["v"]))
    sysm.Add(ball)
    floor = chrono.ChBodyEasyBox(1.0, 1.0, 0.2, 1000, True, True, mat)
    floor.SetPos(chrono.ChVector3d(0, 0, -0.1))
    floor.SetFixed(True)
    sysm.Add(floor)
    ts, zs, fs = [], [], []
    t = 0.0
    while t < t_end - 1e-15:
        sysm.DoStepDynamics(dt)
        t += dt
        ts.append(t)
        zs.append(ball.GetPos().z)
        fs.append(ball.GetContactForce().z)
    return np.asarray(ts), np.asarray(zs), np.asarray(fs)
