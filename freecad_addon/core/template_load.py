"""模板关节要扛多大力矩（ADR-0142 第 9 节二）：MuJoCo 按模型明写的质量算重力力矩，交给 engine/smart_actuator 判。

不依赖 FreeCAD。速度、加速度为零时 MuJoCo 的关节偏置力（mj_rne，不含加速度项）就是重力力矩：
  连续需求 = 当前姿态；峰值需求 = 这条链上的转动关节各取 5 个角度（限位下限、¼、½、¾、上限；没限位按 −180°…180°）
  全部组合里绝对值最大的；链上超过 7 个关节只取离被换关节最近的 7 个。
  末端负载加在链上最远那个连杆的原点：力矩 = −Jᵀ·(m·g)。
缺数据就不给数（unknown）：被换关节以远有连杆没明写惯性参数（MuJoCo 按几何体和默认密度估的），或模板是浮动底座。
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping
from dataclasses import dataclass, field

from engine import smart_actuator

POINTS = 5            # 每个关节取几个角度
MAX_JOINTS = 7        # 最多对几个关节做组合
NOTE = "需求按开源模型的质量算，只含重力（不含加速度）；换上的执行器不改模型质量（模型里这个连杆已含原来的电机）"


@dataclass
class Need:
    joint: str
    cont_nm: float | None = None          # 当前姿态的重力力矩（绝对值）
    peak_nm: float | None = None          # 最不利姿态的
    worst: dict[str, float] = field(default_factory=dict)   # 最不利那组角度（度）
    payload_kg: float = 0.0
    reason: str = ""                      # 为什么是 unknown
    forcerange_nm: float | None = None    # 模型里写的执行器力矩上限，只作参考


def _subtree(m, body: int) -> list[int]:
    out = [body]
    for b in range(body + 1, m.nbody):
        if int(m.body_parentid[b]) in out:
            out.append(b)
    return out


def _ancestors(m, body: int) -> list[int]:
    out = []
    while body > 0:
        out.append(body)
        body = int(m.body_parentid[body])
    return out[::-1]


def _depth(m, b: int) -> int:
    return len(_ancestors(m, b))


def chain(model, joint: str) -> list[str]:
    """被换关节所在那条链上的转动关节，从根到末端：上游各关节 + 本关节以远各关节"""
    m, jid = model.m, model.jid(joint)
    body = int(m.jnt_bodyid[jid])
    bodies = set(_ancestors(m, body)) | set(_subtree(m, body))
    hinge = {j.name for j in model.joints if j.kind == "hinge"}
    return [n for n in (model.jname(j) for j in range(m.njnt)
                        if int(m.jnt_bodyid[j]) in bodies) if n in hinge]


def missing_inertials(model, joint: str) -> list[str]:
    """被换关节以远、质量是 MuJoCo 按几何体估的（没明写 inertial）那些连杆"""
    import mujoco

    m = model.m
    spec = mujoco.MjSpec.from_file(str(model.path))
    from_geom = int(spec.compiler.inertiafromgeom) == int(mujoco.mjtInertiaFromGeom.mjINERTIAFROMGEOM_TRUE)
    explicit = {b.name for b in spec.bodies if b.name and b.explicitinertial}
    sub = _subtree(m, int(m.jnt_bodyid[model.jid(joint)]))
    return [model.bname(b) for b in sub if m.body_mass[b] > 0 and (from_geom or model.bname(b) not in explicit)]


def floating(model) -> bool:
    import mujoco

    return any(int(t) == int(mujoco.mjtJoint.mjJNT_FREE) for t in model.m.jnt_type)


def _forcerange(model, joint: str) -> float | None:
    m, jid = model.m, model.jid(joint)
    for a in range(m.nu):
        if int(m.actuator_trnid[a][0]) == jid and m.actuator_forcelimited[a]:
            return float(max(abs(m.actuator_forcerange[a][0]), abs(m.actuator_forcerange[a][1])))
    return None


def _grid(model, j) -> list[float]:
    lo, hi = (j.lower, j.upper) if j.lower is not None else (-180.0, 180.0)
    return [lo + (hi - lo) * k / (POINTS - 1) for k in range(POINTS)]


def need(model, joint: str, payload_kg: float = 0.0) -> Need:
    import mujoco
    import numpy as np

    out = Need(joint, payload_kg=float(payload_kg), forcerange_nm=_forcerange(model, joint))
    if floating(model):
        out.reason = "浮动底座的模板，静态力矩要看哪几条腿着地，本步不算"
        return out
    miss = missing_inertials(model, joint)
    if miss:
        out.reason = "这些连杆模型没写质量（MuJoCo 按几何体估的）：" + "、".join(miss[:5]) + ("…" if len(miss) > 5 else "")
        return out
    m = model.m
    d = mujoco.MjData(m)
    jid = model.jid(joint)
    dof = int(m.jnt_dofadr[jid])
    sub = _subtree(m, int(m.jnt_bodyid[jid]))
    tip = max(sub, key=lambda b: (_depth(m, b), -b))
    force = np.asarray(m.opt.gravity) * float(payload_kg)
    jacp = np.zeros((3, m.nv))
    res = np.zeros(m.nv)

    def tau(q) -> float:
        d.qpos[:] = q
        d.qvel[:] = 0.0
        mujoco.mj_kinematics(m, d)
        mujoco.mj_comPos(m, d)
        mujoco.mj_rne(m, d, 0, res)
        t = float(res[dof])
        if payload_kg:
            mujoco.mj_jacBody(m, d, jacp, None, tip)
            t -= float(jacp[:, dof] @ force)
        return t

    q0 = np.array(model.qpos, dtype=float)
    out.cont_nm = abs(tau(q0))
    by = {j.name: j for j in model.joints}
    names = chain(model, joint)
    i = names.index(joint)
    near = sorted(names, key=lambda n: (abs(names.index(n) - i), names.index(n)))[:MAX_JOINTS]
    grids = [[by[n].to_q(v) for v in _grid(model, by[n])] for n in near]
    adr = [by[n].qpos for n in near]
    best, arg = -1.0, None
    q = q0.copy()
    for combo in itertools.product(*grids):
        q[adr] = combo
        t = abs(tau(q))
        if t > best + 1e-12:
            best, arg = t, combo
    out.peak_nm = best
    got = dict(zip(near, arg, strict=True))
    out.worst = {n: by[n].from_q(got[n]) for n in names if n in got}       # 按链上从根到末端的顺序
    return out


def requirement(n: Need, safety_factor: float = 1.2, speed_rpm: float | None = None) -> dict:
    """转成选型需求的写法（requirement.schema.json 输出端各项）；没有的项不写"""
    req: dict = {"safety_factor": float(safety_factor)}
    if n.cont_nm is not None:
        req["output_torque_cont_nm"] = n.cont_nm
    if n.peak_nm is not None:
        req["output_torque_peak_nm"] = n.peak_nm
    if speed_rpm is not None:
        req["output_speed_rpm"] = float(speed_rpm)
    return req


def judge(n: Need, comp: Mapping, safety_factor: float = 1.2, speed_rpm: float | None = None) -> dict:
    """engine/smart_actuator.check 的结果，加上需求从哪来"""
    r = smart_actuator.check(requirement(n, safety_factor, speed_rpm), comp)
    r["note"] = NOTE if n.peak_nm is not None else f"力矩需求不知道：{n.reason}"
    r["need"] = {"cont_nm": n.cont_nm, "peak_nm": n.peak_nm, "worst": n.worst, "payload_kg": n.payload_kg,
                 "forcerange_nm": n.forcerange_nm}
    return r


def describe(n: Need) -> str:
    if n.peak_nm is None:
        return f"{n.joint}：力矩需求不知道（{n.reason}）"
    worst = "，".join(f"{k} {v:.0f}°" for k, v in n.worst.items())
    s = f"{n.joint}：当前姿态 {n.cont_nm:.3g} N·m；最不利姿态 {n.peak_nm:.3g} N·m（{worst}）"
    if n.payload_kg:
        s += f"；含末端负载 {n.payload_kg:g} kg"
    if n.forcerange_nm is not None:
        s += f"；模型里写的力矩上限 {n.forcerange_nm:g} N·m 只作参考"
    return s
