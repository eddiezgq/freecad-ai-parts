"""按 DH（标准 / 改进）或 POE 零位描述的串联臂（问渠 CAD 0.6 细则第 6 项；《多体动力学》书线索第 42 条）。

原来的臂模板只能写“底座转 + 竖直平面杆链 + 质点负载”，近似有偏置、有手腕的臂（UR 类 6R）时重力矩差 −7.7 % 到 +3.6 %、
j1 转动惯量少 9 %–26 %。这里按 DH 或 POE 生成 MJCF，各杆给质量、质心、惯量，负载给质量、质心偏置、惯量；生成后用
与 MuJoCo 无关的正运动学（DH / 指数积公式）在几个姿态上互核工具点，差超过 1e-9 m 就报错。

写法（长度 mm、角度 °、质量 kg、惯量 kg·m²；关节依次叫 j1、j2 …）：
  {"kind": "arm",
   "dh": {"convention": "standard" | "modified",
          "rows": [{"a_mm", "alpha_deg", "d_mm", "theta_offset_deg"?}, …]}      每行一个转动关节
     或 "poe": {"joints": [{"axis", "point_mm"}, …]}                            零位时各关节轴（基座系）
   "links": [{"mass_kg", "com_mm", "inertia_kg_m2": {"ixx", "iyy", "izz", "ixy"?, "ixz"?, "iyz"?}}, …]   与关节一一对应：
            DH 时质心、惯量写在该杆的 DH 坐标系里（标准 DH：关节 i 转动后的系 i；改进 DH：系 i），POE 时写在零位的基座系里
   "tool_mm": [x, y, z]                工具点：DH 时在最后一个杆的系里，POE 时在零位基座系里（缺省原点）
   "payload": {"mass_kg", "com_mm"?, "inertia_kg_m2"?}   负载：质心偏置相对工具点，方向同上
   "base_height_mm"?: 0}
"""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np

from analysis.mbd.arm import ArmError

FK_TOL_M = 1e-9



class ArmDHError(ArmError):
    pass


def _rz(t):
    c, s = math.cos(t), math.sin(t)
    return np.array([[c, -s, 0, 0], [s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1.0]])


def _rx(t):
    c, s = math.cos(t), math.sin(t)
    return np.array([[1, 0, 0, 0], [0, c, -s, 0], [0, s, c, 0], [0, 0, 0, 1.0]])


def _tr(x, y, z):
    T = np.eye(4)
    T[:3, 3] = (x, y, z)
    return T


def _vec(x, name):
    a = np.asarray(x, float)
    if a.shape != (3,) or not np.all(np.isfinite(a)):
        raise ArmDHError(f"{name} 要 3 个数")
    return a


def _num(x, name, positive=False):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        raise ArmDHError(f"{name} 须为数字")
    if positive and x <= 0:
        raise ArmDHError(f"{name} 须大于 0")
    return float(x)


def _inertia(d, name):
    if d is None:
        return np.zeros((3, 3))
    g = {k: _num(d.get(k, 0.0), f"{name}.{k}") for k in ("ixx", "iyy", "izz", "ixy", "ixz", "iyz")}
    return np.array([[g["ixx"], g["ixy"], g["ixz"]], [g["ixy"], g["iyy"], g["iyz"]], [g["ixz"], g["iyz"], g["izz"]]])


def frames(spec: Mapping) -> list[tuple[np.ndarray, np.ndarray]]:
    """每个关节的 (pre, post)：父系 → pre → 绕 z 转 q → post → 杆系（POE 时 pre 是关节轴所在的系、post 回到基座方向）"""
    if "dh" in spec:
        dh = spec["dh"]
        conv = dh.get("convention", "standard")
        if conv not in ("standard", "modified"):
            raise ArmDHError("dh.convention 只能是 standard 或 modified")
        rows = dh.get("rows") or []
        out = []
        for k, r in enumerate(rows, 1):
            a = _num(r.get("a_mm", 0.0), f"第 {k} 行 a_mm") / 1000
            al = math.radians(_num(r.get("alpha_deg", 0.0), f"第 {k} 行 alpha_deg"))
            d = _num(r.get("d_mm", 0.0), f"第 {k} 行 d_mm") / 1000
            th0 = math.radians(_num(r.get("theta_offset_deg", 0.0), f"第 {k} 行 theta_offset_deg"))
            if conv == "standard":
                out.append((np.eye(4), _rz(th0) @ _tr(0, 0, d) @ _tr(a, 0, 0) @ _rx(al)))
            else:
                out.append((_rx(al) @ _tr(a, 0, 0), _rz(th0) @ _tr(0, 0, d)))
        return out
    poe = spec.get("poe") or {}
    out = []
    for k, j in enumerate(poe.get("joints") or [], 1):
        w = _vec(j.get("axis"), f"第 {k} 个关节 axis")
        if np.linalg.norm(w) < 1e-12:
            raise ArmDHError(f"第 {k} 个关节 axis 不能是零向量")
        w = w / np.linalg.norm(w)
        p = _vec(j.get("point_mm", [0, 0, 0]), f"第 {k} 个关节 point_mm") / 1000
        # 关节系：原点在轴上一点、z 沿轴；post 把它转回基座方向、原点放回基座原点（POE 各杆的量都写在零位基座系里）
        z = w
        x = np.cross([0, 0, 1.0], z) if abs(z[2]) < 0.9 else np.cross([1.0, 0, 0], z)
        x /= np.linalg.norm(x)
        R = np.column_stack([x, np.cross(z, x), z])
        pre = np.eye(4)
        pre[:3, :3], pre[:3, 3] = R, p
        out.append((pre, np.linalg.inv(pre)))
    return out


def _chain(spec):
    fr = frames(spec)
    if not 1 <= len(fr) <= 8:
        raise ArmDHError("关节数要 1–8 个（dh.rows 或 poe.joints）")
    links = spec.get("links") or []
    if len(links) != len(fr):
        raise ArmDHError(f"links 要与关节一一对应：{len(fr)} 个关节，{len(links)} 根杆")
    return fr, links


def fk_tool(spec: Mapping, q_rad) -> np.ndarray:
    """与 MuJoCo 无关的正运动学：工具点（基座系，m，含 base_height）"""
    fr, _ = _chain(spec)
    T = _tr(0, 0, _num(spec.get("base_height_mm", 0.0), "base_height_mm") / 1000)
    poe = "poe" in spec
    if poe:
        # 指数积：T = Π exp([S_i] q_i) · M，等价于逐个绕零位轴转
        P = np.eye(4)
        for (pre, _post), q in zip(fr, q_rad, strict=True):
            P = P @ pre @ _rz(q) @ np.linalg.inv(pre)
        T = T @ P
    else:
        for (pre, post), q in zip(fr, q_rad, strict=True):
            T = T @ pre @ _rz(q) @ post
    tool = _vec(spec.get("tool_mm", [0, 0, 0]), "tool_mm") / 1000
    return (T @ np.append(tool, 1.0))[:3]


def _f(v):
    return " ".join(f"{float(x):.12g}" for x in np.ravel(v))


def _pose(T):
    from scipy.spatial.transform import Rotation

    q = Rotation.from_matrix(T[:3, :3]).as_quat()            # x y z w
    return f'pos="{_f(T[:3, 3])}" quat="{_f([q[3], q[0], q[1], q[2]])}"'


def _inertial(m, com, I):
    if m <= 0:
        return ""
    full = f"{I[0, 0]:.12g} {I[1, 1]:.12g} {I[2, 2]:.12g} {I[0, 1]:.12g} {I[0, 2]:.12g} {I[1, 2]:.12g}"
    if not np.any(I):
        full = "1e-9 1e-9 1e-9 0 0 0"
    return f'<inertial pos="{_f(com)}" mass="{m:.12g}" fullinertia="{full}"/>'


def mjcf(spec: Mapping) -> str:
    fr, links = _chain(spec)
    h = _num(spec.get("base_height_mm", 0.0), "base_height_mm") / 1000
    tool = _vec(spec.get("tool_mm", [0, 0, 0]), "tool_mm") / 1000
    opens, closes = [], []
    for k, ((pre, post), link) in enumerate(zip(fr, links, strict=True), 1):
        m = _num(link.get("mass_kg"), f"第 {k} 根杆的 mass_kg", positive=True)
        com = _vec(link.get("com_mm", [0, 0, 0]), f"第 {k} 根杆的 com_mm") / 1000
        inertia = _inertia(link.get("inertia_kg_m2"), f"第 {k} 根杆的 inertia_kg_m2")
        opens.append(f'<body name="link{k}" {_pose(pre)}><joint name="j{k}" type="hinge" axis="0 0 1"/>'
                     f'<geom type="sphere" size="0.02" mass="0" rgba="0.24 0.47 0.67 1"/>'
                     f'<body name="frame{k}" {_pose(post)}>{_inertial(m, com, inertia)}')
        closes.append("</body></body>")
    pl = spec.get("payload") or {}
    end = f'<site name="tool" pos="{_f(tool)}"/>'
    if pl:
        pm = _num(pl.get("mass_kg"), "payload.mass_kg", positive=True)
        pc = tool + _vec(pl.get("com_mm", [0, 0, 0]), "payload.com_mm") / 1000
        end += f'<body name="payload" pos="0 0 0">{_inertial(pm, pc, _inertia(pl.get("inertia_kg_m2"), "payload.inertia_kg_m2"))}</body>'
    inner = "".join(opens) + end + "".join(reversed(closes))
    xml = ('<mujoco model="arm"><compiler angle="radian" autolimits="true"/><option timestep="0.0005"/>'
           f'<worldbody><body name="base" pos="0 0 {h}">{inner}</body></worldbody></mujoco>')
    _check_fk(spec, xml, len(fr))
    return xml


def _check_fk(spec, xml, n):
    """生成的 MJCF 与独立的正运动学在零位和几个固定姿态上比工具点"""
    import mujoco

    model = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    sid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_SITE, "tool")
    rng = np.random.default_rng(7)
    for q in [np.zeros(n), *rng.uniform(-math.pi, math.pi, (4, n))]:
        data.qpos[:n] = q
        mujoco.mj_kinematics(model, data)
        err = float(np.linalg.norm(data.site_xpos[sid] - fk_tool(spec, q)))
        if err > FK_TOL_M:
            raise ArmDHError(f"生成的模型与正运动学对不上（工具点差 {err:.3g} m）：请检查 DH / POE 写法")


def joint_names(spec: Mapping) -> list[str]:
    return [f"j{k}" for k in range(1, len(frames(spec)) + 1)]


# ---------------------------------------------------------------- 雅可比、奇异、末端直线（ADR-0148 第 2–4 条，线索第 43 条）
SINGULAR_REL = 0.02          # 最小奇异值 / 最大奇异值低于它报“接近奇异”
CLASS_TOL = 0.05             # 判别奇异类别的几何容差（方向夹角的正弦、相对臂展的距离）


def poses(spec: Mapping, q_rad) -> tuple[list[np.ndarray], np.ndarray]:
    """各关节转动前的系（关节轴为 z，世界系）与工具位姿（4×4，工具点为原点，姿态同最后一个杆系）"""
    fr, _ = _chain(spec)
    T = _tr(0, 0, _num(spec.get("base_height_mm", 0.0), "base_height_mm") / 1000)
    joints = []
    poe = "poe" in spec
    for (pre, post), q in zip(fr, q_rad, strict=True):
        Tj = T @ pre
        joints.append(Tj)
        T = Tj @ _rz(q) @ (np.linalg.inv(pre) if poe else post)
    tool = _vec(spec.get("tool_mm", [0, 0, 0]), "tool_mm") / 1000
    Tt = T.copy()
    Tt[:3, 3] = (T @ np.append(tool, 1.0))[:3]
    return joints, Tt


def jacobian(spec: Mapping, q_rad) -> np.ndarray:
    """工具点的几何雅可比（6×n：线速度 m/s、角速度 rad/s 对关节角速度 rad/s）"""
    joints, Tt = poses(spec, q_rad)
    p = Tt[:3, 3]
    J = np.zeros((6, len(joints)))
    for i, Tj in enumerate(joints):
        z, o = Tj[:3, 2], Tj[:3, 3]
        J[:3, i], J[3:, i] = np.cross(z, p - o), z
    return J


def singularity(spec: Mapping, q_rad) -> dict:
    """最小 / 最大奇异值、可操作度 √det(JJᵀ)，以及奇异类别（6R 常见的腕、肘、肩奇异按几何判别；判不出写 None）"""
    J = jacobian(spec, q_rad)
    s = np.linalg.svd(J, compute_uv=False)
    rel = float(s[-1] / s[0]) if s[0] > 0 else 0.0
    out = {"sigma_min": float(s[-1]), "sigma_max": float(s[0]), "sigma_rel": rel,
           "manipulability": float(math.sqrt(max(np.linalg.det(J @ J.T), 0.0))) if J.shape[1] >= 6 else None, "kind": None}
    if rel >= SINGULAR_REL or J.shape[1] < 6:
        return out
    joints, Tt = poses(spec, q_rad)
    z = [T[:3, 2] for T in joints]
    o = [T[:3, 3] for T in joints]
    reach = max(np.linalg.norm(Tt[:3, 3] - o[0]), 1e-9)
    kinds = []
    if np.linalg.norm(np.cross(z[3], z[5])) < CLASS_TOL:
        kinds.append("腕奇异（j4、j6 轴共线）")
    a, b = o[2] - o[1], o[3] - o[1]
    if np.linalg.norm(a) > 1e-9 and np.linalg.norm(b) > 1e-9 and np.linalg.norm(np.cross(a, b)) / (np.linalg.norm(a) * np.linalg.norm(b)) < CLASS_TOL:
        kinds.append("肘奇异（大臂、小臂共线，伸直或折回）")
    wc = o[4]
    d = wc - o[0]
    if np.linalg.norm(d - (d @ z[0]) * z[0]) < CLASS_TOL * reach:
        kinds.append("肩奇异（腕部在 j1 轴线上）")
    out["kind"] = "、".join(kinds) or "奇异（类别没判出）"
    return out


def _pose_error(T, Td):
    """Td 相对 T 的误差（世界系）：位置差、姿态差的转动向量"""
    e = np.zeros(6)
    e[:3] = Td[:3, 3] - T[:3, 3]
    R = Td[:3, :3] @ T[:3, :3].T
    ang = math.acos(min(max((np.trace(R) - 1) / 2, -1.0), 1.0))
    if ang > 1e-12:
        e[3:] = ang / (2 * math.sin(ang)) * np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]])
    return e


def track_line(spec: Mapping, q0_rad, target: Mapping, duration_s: float, *, damping: float = 0.1,
               kp: float = 50.0, dt: float = 1e-3) -> dict:
    """末端直线（ADR-0148 第 3 条）：工具点沿直线、姿态按球面插值，时间按 u = (1 − cos πt/T)/2；
    关节速率 q̇ = Jᵀ(JJᵀ + λ²I)⁻¹(ẋ_d + kp·e)（λ = 0 即伪逆）。target：{"tool_mm": [x, y, z]}（姿态不变）或
    {"pose_of_deg": [各关节角]}（取那组关节角的工具位姿）。返回时间、关节角（rad）、关节速度峰值、末端位置偏差最大值等"""
    from scipy.spatial.transform import Rotation, Slerp

    q = np.asarray(q0_rad, float).copy()
    _, Ta = poses(spec, q)
    if "pose_of_deg" in target:
        _, Tb = poses(spec, np.radians(np.asarray(target["pose_of_deg"], float)))
    else:
        Tb = Ta.copy()
        Tb[:3, 3] = _vec(target.get("tool_mm"), "cartesian_line.to.tool_mm") / 1000
    T = _num(duration_s, "cartesian_line 的时长", positive=True)
    n = max(2, round(T / dt) + 1)
    dt = T / (n - 1)
    sl = Slerp([0, 1], Rotation.from_matrix([Ta[:3, :3], Tb[:3, :3]]))
    path = []
    for k in range(n):
        u = 0.5 - 0.5 * math.cos(math.pi * k / (n - 1))
        M = np.eye(4)
        M[:3, :3] = sl(u).as_matrix()
        M[:3, 3] = (1 - u) * Ta[:3, 3] + u * Tb[:3, 3]
        path.append(M)
    m = len(q)
    qs, qds, errs, smins = [q.copy()], [np.zeros(m)], [0.0], []
    for k in range(1, n):
        xd = _pose_error(path[k - 1], path[k]) / dt
        e = _pose_error(poses(spec, q)[1], path[k - 1])
        J = jacobian(spec, q)
        qd = J.T @ np.linalg.solve(J @ J.T + damping ** 2 * np.eye(6), xd + kp * e)
        q = q + dt * qd
        qs.append(q.copy())
        qds.append(qd)
        errs.append(float(np.linalg.norm(_pose_error(poses(spec, q)[1], path[k])[:3])))
        if k % 10 == 0:
            smins.append(float(np.linalg.svd(J, compute_uv=False)[-1]))
    qds = np.array(qds)
    return {"t_s": np.linspace(0, T, n), "q_rad": np.array(qs), "qd_max_rad_s": float(np.abs(qds).max()),
            "qd_max_joint": f"j{int(np.argmax(np.abs(qds).max(axis=0))) + 1}", "tool_error_max_mm": float(max(errs) * 1000),
            "distance_mm": float(np.linalg.norm(Tb[:3, 3] - Ta[:3, 3]) * 1000),
            "rotation_deg": float(np.degrees(Rotation.from_matrix(Tb[:3, :3] @ Ta[:3, :3].T).magnitude())),
            "sigma_min": float(min(smins)) if smins else None, "damping": damping}


def tool_envelope(spec: Mapping, q_series_rad, force_n: float = 0.0, speed_mm_s: float = 0.0) -> dict:
    """末端需求换算（ADR-0148 第 4 条）：沿运动每个姿态，末端力 |F| 在最不利方向时各关节的力矩 |F|·‖J_v 第 i 列‖，
    末端速度 |v| 在最不利方向时各关节要的角速度 |v|·‖(J_v⁺) 第 i 行‖；取全程最大值。返回 {关节: (N·m, rpm)}"""
    n = len(frames(spec))
    tau, wq = np.zeros(n), np.zeros(n)
    for q in q_series_rad:
        Jv = jacobian(spec, q)[:3]
        tau = np.maximum(tau, force_n * np.linalg.norm(Jv, axis=0))
        if speed_mm_s:
            wq = np.maximum(wq, speed_mm_s / 1000 * np.linalg.norm(np.linalg.pinv(Jv), axis=1))
    return {f"j{k + 1}": (float(tau[k]), float(wq[k] * 60 / (2 * math.pi))) for k in range(n)}
