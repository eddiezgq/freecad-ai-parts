"""开源整机模板 → 多体动力学模型（问渠 CAD 0.7.3 工业演示，Eddie 12-03“按建议”：模板转成装配体）。

不依赖 FreeCAD，只用 MuJoCo 读模板（TemplateModel）。按给定关节角（缺省是模板的初始姿态）取出：
- 每个连杆在地面系的位姿、质量、质心、惯性张量（MJCF 的 <inertial>：主惯量 + 主轴方向，转到地面系）；
- 每个关节的位置、轴向（MuJoCo 正运动学的 xanchor、xaxis），转动关节 → 转动副，滑动关节 → 移动副；
- 关节之间的线性等式约束（<equality><joint> 的 polycoef 一次项，如夹爪两指反向联动）→ 传动比约束；
- 没有关节、挂在世界上的连杆（底座）→ 地面的一部分。

MuJoCo 模型里的执行器转子惯量（armature）、关节摩擦（frictionloss）、阻尼不是连杆的质量属性，这里不带；
要和 MuJoCo 交叉对比时，MuJoCo 那边把它们关掉（mujoco_passive）。单位：毫米、千克、千克·米²、度。
"""

from __future__ import annotations

import re

import numpy as np


def safe_id(name: str) -> str:
    """mbd-model 的 id：字母开头，只用字母、数字、_ -（wx250s/shoulder_link → wx250s_shoulder_link）"""
    s = re.sub(r"[^A-Za-z0-9_\-]", "_", name)
    if not s or not s[0].isalpha():
        s = "b_" + s
    return s[:64]


def links(tm, qpos=None) -> dict:
    """{"bodies": [...], "joints": [...], "couplers": [...], "ground_bodies": [MuJoCo 连杆 id]}"""
    import mujoco

    m = tm.m
    d = mujoco.MjData(m)
    d.qpos[:] = tm.qpos if qpos is None else qpos
    mujoco.mj_kinematics(m, d)
    jnt_of = {}
    for j in range(m.njnt):
        jnt_of.setdefault(int(m.jnt_bodyid[j]), []).append(j)
    ground = set()
    for b in range(1, m.nbody):                         # 没有关节、一路挂到世界的连杆算地面
        p, chain = b, True
        while p != 0:
            if p in jnt_of:
                chain = False
                break
            p = int(m.body_parentid[p])
        if chain:
            ground.add(b)
    name = {b: safe_id(tm.bname(b)) for b in range(1, m.nbody)}

    def owner(b):
        return "ground" if b == 0 or b in ground else name[b]

    bodies = []
    for b in range(1, m.nbody):
        if b in ground or m.body_mass[b] <= 0:
            continue
        R = np.asarray(d.ximat[b]).reshape(3, 3)            # 惯性主轴 → 地面
        Iw = R @ np.diag(m.body_inertia[b]) @ R.T
        bodies.append({"id": name[b], "name": tm.bname(b), "mj_body": b, "mass_kg": float(m.body_mass[b]),
                       "cm_mm": [float(x) * 1000 for x in d.xipos[b]],
                       "inertia_kg_m2": {"ixx": float(Iw[0, 0]), "iyy": float(Iw[1, 1]), "izz": float(Iw[2, 2]),
                                         "ixy": float(Iw[0, 1]), "ixz": float(Iw[0, 2]), "iyz": float(Iw[1, 2])},
                       "pos_mm": [float(x) * 1000 for x in d.xpos[b]], "quat": [float(x) for x in d.xquat[b]]})
    joints, by_mj = [], {}
    J = mujoco.mjtJoint
    for b in range(1, m.nbody):
        if b in ground:
            continue
        js = jnt_of.get(b, [])
        if not js:                                          # 焊在上一个连杆上
            joints.append({"id": safe_id(f"fix_{tm.bname(b)}"), "type": "fixed", "body_i": owner(int(m.body_parentid[b])),
                           "body_j": name[b], "point_mm": [float(x) * 1000 for x in d.xpos[b]]})
            continue
        if len(js) > 1:
            raise ValueError(f"连杆 {tm.bname(b)} 有 {len(js)} 个关节，还不支持（每个连杆一个关节）")
        j = js[0]
        t = int(m.jnt_type[j])
        if t not in (int(J.mjJNT_HINGE), int(J.mjJNT_SLIDE)):
            raise ValueError(f"关节 {tm.jname(j)} 是自由 / 球关节，还不支持")
        jid = safe_id(tm.jname(j))
        by_mj[j] = jid
        joints.append({"id": jid, "type": "revolute" if t == int(J.mjJNT_HINGE) else "translational",
                       "body_i": owner(int(m.body_parentid[b])), "body_j": name[b],
                       "point_mm": [float(x) * 1000 for x in d.xanchor[j]], "axis": [float(x) for x in d.xaxis[j]]})
    couplers = []
    for e in range(m.neq):
        if int(m.eq_type[e]) != int(mujoco.mjtEq.mjEQ_JOINT) or not m.eq_active0[e]:
            continue
        j1, j2 = int(m.eq_obj1id[e]), int(m.eq_obj2id[e])
        c = m.eq_data[e]
        if j2 < 0 or any(abs(x) > 1e-12 for x in c[2:5]):
            raise ValueError("关节等式约束只支持两个关节的一次关系")
        # MuJoCo：q1 = c0 + c1·q2 → Δq1 = c1·Δq2：主动侧 joint_i = j2，从动侧 joint_j = j1
        couplers.append({"id": safe_id(f"eq_{by_mj[j1]}"), "joint_i": by_mj[j2], "joint_j": by_mj[j1], "ratio": float(c[1])})
    return {"bodies": bodies, "joints": joints, "couplers": couplers, "ground_bodies": sorted(ground)}


def model(tm, qpos=None, analysis=None, gravity_mm_s2=(0, 0, -9810), name=None) -> dict:
    """mbd-model/1 实例；每个关节带位移、速度测量（angle_ / disp_ 前缀，同装配体面板）"""
    lk = links(tm, qpos)
    bodies = [{k: b[k] for k in ("id", "name", "mass_kg", "cm_mm", "inertia_kg_m2")} for b in lk["bodies"]]
    joints = [{k: v for k, v in j.items()} for j in lk["joints"]]
    meas = []
    for j in joints:
        if j["type"] == "revolute":
            meas += [{"id": f"angle_{j['id']}"[:64], "type": "joint_angle", "joint": j["id"]},
                     {"id": f"speed_{j['id']}"[:64], "type": "joint_speed", "joint": j["id"]}]
        elif j["type"] == "translational":
            meas += [{"id": f"disp_{j['id']}"[:64], "type": "joint_displacement", "joint": j["id"]},
                     {"id": f"vel_{j['id']}"[:64], "type": "joint_velocity", "joint": j["id"]}]
    out = {"format": "mbd-model/1", "name": name or tm.path.stem, "gravity_mm_s2": list(gravity_mm_s2),
           "bodies": bodies, "joints": joints, "measures": meas,
           "analysis": analysis or {"type": "dynamic", "end_time_s": 1.0, "output_steps": 100}}
    if lk["couplers"]:
        out["couplers"] = lk["couplers"]
    return out


def mujoco_passive(tm, qpos, t_end, dt=1e-5, every=None, equality=True):
    """MuJoCo 算同一台机器人只受重力的运动（交叉对比用）：关掉执行器、接触、限位、转子惯量、关节摩擦与阻尼，
    RK4、步长 dt。返回 (时刻, 各关节 qpos)（转动 rad、移动 m）"""
    import mujoco

    m = tm.m.__copy__() if hasattr(tm.m, "__copy__") else mujoco.MjModel.from_xml_path(str(tm.path))
    m.dof_armature[:] = 0
    m.dof_frictionloss[:] = 0
    m.dof_damping[:] = 0
    m.opt.integrator = int(mujoco.mjtIntegrator.mjINT_RK4)
    m.opt.timestep = dt
    m.opt.disableflags |= int(mujoco.mjtDisableBit.mjDSBL_ACTUATION) | int(mujoco.mjtDisableBit.mjDSBL_CONTACT) | \
        int(mujoco.mjtDisableBit.mjDSBL_LIMIT)
    if not equality:
        m.opt.disableflags |= int(mujoco.mjtDisableBit.mjDSBL_EQUALITY)
    d = mujoco.MjData(m)
    d.qpos[:] = qpos
    d.qvel[:] = 0
    n = round(t_end / dt)
    every = every or max(1, n // 100)
    ts, qs = [0.0], [d.qpos.copy()]
    for k in range(1, n + 1):
        mujoco.mj_step(m, d)
        if k % every == 0:
            ts.append(k * dt)
            qs.append(d.qpos.copy())
    return np.array(ts), np.array(qs)
