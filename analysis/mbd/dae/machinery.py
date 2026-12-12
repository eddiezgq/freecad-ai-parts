"""Machinery 力元（ADR-0230，对标 Adams Machinery；wenquest-cad 细则-0.7.6 第十四节）。

每种力元三件事：build（模型条目 → 求解器用的字典，检查不合法的地方）、wrenches（加到各构件的力和力矩上）、
state（某一时刻的输出量，给结果和曲线）。单位：内部 SI（m、rad、N、N·m），对外按字段后缀。
"""

from __future__ import annotations

import math

import numpy as np

KINDS = ("motor",)
RPM = 2 * math.pi / 60
ENVELOPE_RAMP = 0.02            # envelope / curve：最高转速前 2 % 内转矩线性降到零，免得在最高转速处来回跳（数值上）


class MachineryError(ValueError):
    pass


# ------------------------------------------------------------------ 电机
def _motor(f, sysm):
    fid = f["id"]
    if f["joint"] not in sysm.joints or sysm.joints[f["joint"]]["type"] != "revolute":
        raise MachineryError(f"电机 {fid}：{f['joint']} 要是转动副")
    jt = sysm.joints[f["joint"]]
    m = {"id": fid, "joint": f["joint"], "i": jt["i"], "j": jt["j"], "law": f["law"],
         "ratio": float(f.get("ratio", 1.0)), "eff": float(f.get("efficiency", 1.0)), "throttle": float(f.get("throttle", 1.0))}
    if f["law"] == "dc":
        m["Ts"], m["w0"] = float(f["stall_torque_n_m"]), float(f["no_load_speed_rpm"]) * RPM
    elif f["law"] == "envelope":
        m["curve"] = np.array([[0.0, f["peak_torque_n_m"]], [(1 - ENVELOPE_RAMP) * f["max_speed_rpm"], f["peak_torque_n_m"]],
                               [f["max_speed_rpm"], 0.0]], float)
    else:
        pts = np.asarray(f["curve_points"], float)
        if pts[0, 0] != 0 or np.any(np.diff(pts[:, 0]) <= 0):
            raise MachineryError(f"电机 {fid}：转矩—转速点要从 0 rpm 开始、转速递增")
        if np.any(pts[:, 1] < 0):
            raise MachineryError(f"电机 {fid}：转矩—转速点的转矩不能小于 0")
        if pts[-1, 1] > 0:                                # 最后一点以后不出力：最后一点后 2 % 内线性降到零
            pts = np.vstack([pts, [pts[-1, 0] * (1 + ENVELOPE_RAMP), 0.0]])
        m["curve"] = pts
    if m["law"] != "dc":
        m["curve_si"] = np.column_stack([m["curve"][:, 0] * RPM, m["curve"][:, 1]])
    return m


def motor_torque(m, w_joint, cmd=None):
    """电机在运动副角速度 w_joint（rad/s）下的输出。cmd：控制器给的运动副侧力矩命令（N·m，None = 按油门）。
    返回 (运动副上的力矩 N·m, 电机轴转矩 N·m, 电机转速 rad/s, 是否削顶)"""
    wm = m["ratio"] * w_joint
    k = m["ratio"] * m["eff"]
    if m["law"] == "dc":
        lo, hi = m["Ts"] * (-1 - wm / m["w0"]), m["Ts"] * (1 - wm / m["w0"])
        want = m["Ts"] * (m["throttle"] - wm / m["w0"]) if cmd is None else cmd / k
    else:
        c = m["curve_si"]
        tmax = float(np.interp(abs(wm), c[:, 0], c[:, 1], right=0.0))
        lo, hi = -tmax, tmax
        want = m["throttle"] * tmax if cmd is None else cmd / k
    tm = min(max(want, lo), hi)
    return k * tm, tm, wm, cmd is not None and abs(tm - want) > 1e-12 * max(1.0, abs(want))


def _motor_cmd(sysm, m):
    act = getattr(sysm, "act", None) or {}
    return act.get(m["id"])


# ------------------------------------------------------------------ 公共入口
def build(f, sysm):
    """模型 forces[] 里的一条 → (kind, 求解器字典)"""
    if f["type"] == "motor":
        return "motor", _motor(f, sysm)
    raise MachineryError(f"不认识的 Machinery 力元 {f['type']}")


def wrenches(sysm, q, qd, kind, f, F, N):
    if kind == "motor":
        jt = sysm.joints[f["joint"]]
        _ang, w, _x, _v = sysm.joint_kin(q, qd, jt)
        tj = motor_torque(f, w, _motor_cmd(sysm, f))[0]
        if tj == 0.0:
            return
        h = sysm.joint_frame(q, jt)[2]
        if jt["j"] >= 0:
            N[jt["j"]] += tj * h
        if jt["i"] >= 0:
            N[jt["i"]] -= tj * h


def state(sysm, q, qd, kind, f, act=None):
    if kind == "motor":
        jt = sysm.joints[f["joint"]]
        _ang, w, _x, _v = sysm.joint_kin(q, qd, jt)
        cmd = (act or {}).get(f["id"])
        tj, tm, wm, sat = motor_torque(f, w, cmd)
        return {"joint_torque_n_m": tj, "motor_torque_n_m": tm, "motor_speed_rpm": wm / RPM, "power_w": tm * wm,
                "saturated": bool(sat)}
    return {}


def series(sysm, rec) -> dict:
    """每个 Machinery 力元在各输出点的状态（结果里的 machinery）"""
    items = [(kind, f) for kind, f in sysm.forces if kind in KINDS]
    if not items:
        return {}
    ctrl = getattr(rec, "ctrl", None) or []
    out = {}
    for kind, f in items:
        rows = [state(sysm, q, qd, kind, f, ctrl[k] if k < len(ctrl) else None)
                for k, (q, qd) in enumerate(zip(rec.q, rec.qd, strict=True))]
        d = {"type": kind}
        for key in rows[0] if rows else []:
            d[key] = [r[key] for r in rows]
        out[f["id"]] = d
    return out
