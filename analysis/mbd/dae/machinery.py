"""Machinery 力元（ADR-0230，对标 Adams Machinery；wenquest-cad 细则-0.7.6 第十四节）。

每种力元三件事：build（模型条目 → 求解器用的字典，检查不合法的地方）、wrenches（加到各构件的力和力矩上）、
state（某一时刻的输出量，给结果和曲线）。单位：内部 SI（m、rad、N、N·m），对外按字段后缀。
"""

from __future__ import annotations

import itertools
import math

import numpy as np

KINDS = ("motor", "bearing", "belt", "chain", "cable")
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


# ------------------------------------------------------------------ 轴承
LIFE_EXP = {"deep_groove": 3.0, "angular_contact": 3.0, "cylindrical_roller": 10 / 3, "tapered_roller": 10 / 3}
# ISO 281:2007 表 3（深沟球轴承，单列、游隙普通）：f0·Fa/C0 → e、Y（X = 0.56）
ISO281_DG = np.array([[0.172, 0.19, 2.30], [0.345, 0.22, 1.99], [0.689, 0.26, 1.71], [1.03, 0.28, 1.55], [1.38, 0.30, 1.45],
                      [2.07, 0.34, 1.31], [3.45, 0.38, 1.15], [5.17, 0.42, 1.04], [6.89, 0.44, 1.00]])


def _unit3(v, what):
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if n < 1e-12:
        raise MachineryError(f"{what} 不能是零向量")
    return v / n


def _bearing(f, sysm, body=None, local=None):
    fid = f["id"]
    b = {"id": fid, "kind_b": f["bearing_kind"], "C": float(f["dynamic_load_rating_n"]),
         "C0": f.get("static_load_rating_n"), "f0": f.get("f0"), "p": LIFE_EXP[f["bearing_kind"]]}
    if "joint" in f:
        if f["joint"] not in sysm.joints or sysm.joints[f["joint"]]["type"] != "revolute":
            raise MachineryError(f"轴承 {fid}：{f['joint']} 要是转动副")
        jt = sysm.joints[f["joint"]]
        return b | {"mode": "joint", "joint": f["joint"], "i": jt["i"], "j": jt["j"]}
    i, j = body(f["body_i"], fid), body(f["body_j"], fid)
    if i == j:
        raise MachineryError(f"轴承 {fid}：轴承座和轴不能是同一个构件")
    P = np.asarray(f["point_mm"], float) / 1000.0
    a = _unit3(f["axis"], f"轴承 {fid} 的轴线")
    Ai = np.eye(3) if i < 0 else _A(sysm, i)
    return b | {"mode": "elastic", "i": i, "j": j, "s_i": local(i, P), "s_j": local(j, P), "a_i": Ai.T @ a,
                "kr": float(f["radial_stiffness_n_per_mm"]) * 1000.0 ** float(f.get("radial_exponent", 1.0)),
                "n": float(f.get("radial_exponent", 1.0)), "ka": float(f["axial_stiffness_n_per_mm"]) * 1000.0,
                "kt": float(f.get("tilt_stiffness_n_m_per_deg", 0.0)) * 180 / math.pi,
                "c": float(f.get("damping_n_s_per_mm", 0.0)) * 1000.0}


def _A(sysm, k, q=None):
    from analysis.mbd.dae.system import A_of

    q = sysm.q0() if q is None else q
    return A_of(sysm.rp(q, k)[1])


def _bearing_kin(sysm, q, qd, f):
    """弹性轴承：j 上的点相对 i 上的点的位移（i 系）、变形速度（i 系）、i 系里的轴线、相对转动向量（i 系）"""
    i, j = f["i"], f["j"]
    Ai = np.eye(3) if i < 0 else _A(sysm, i, q)
    Pi, Vi = sysm._pv(q, qd, i, f["s_i"])
    Pj, Vj = sysm._pv(q, qd, j, f["s_j"])
    wi = sysm.omega(q, qd, i) if i >= 0 else np.zeros(3)
    d = Ai.T @ (Pj - Pi)
    dd = Ai.T @ (Vj - Vi - np.cross(wi, Pj - Pi))
    return Ai, Pj, d, dd, sysm.rel_rotvec(q, i, j)


def _bearing_force(f, d, dd, th):
    """弹性轴承在 i 系里作用在 j 上的力、力矩，以及径向力、轴向力大小"""
    a = f["a_i"]
    da, dr = float(d @ a), d - float(d @ a) * a
    delta = float(np.linalg.norm(dr))
    Fr_vec = np.zeros(3) if delta < 1e-15 else -f["kr"] * delta ** f["n"] * dr / delta
    Fa_vec = -f["ka"] * da * a
    Fc = -f["c"] * dd
    F = Fr_vec + Fa_vec + Fc
    th_perp = th - float(th @ a) * a
    T = -f["kt"] * th_perp
    fa = float(F @ a)
    return F, T, float(np.linalg.norm(F - fa * a)), abs(fa)


def equivalent_load(b, Fr, Fa):
    """ISO 281 当量动载荷 P；缺 C0 / f0（有轴向力的深沟球）或角接触、圆锥滚子有轴向力（要接触角）时返回 None（unknown）"""
    if Fa <= 1e-9 * max(Fr, 1.0):
        return Fr
    if b["kind_b"] == "cylindrical_roller":
        return None
    if b["kind_b"] != "deep_groove" or not b.get("C0") or not b.get("f0"):
        return None
    x = b["f0"] * Fa / b["C0"]
    e = float(np.interp(x, ISO281_DG[:, 0], ISO281_DG[:, 1]))
    Y = float(np.interp(x, ISO281_DG[:, 0], ISO281_DG[:, 2]))
    return Fr if Fa / max(Fr, 1e-30) <= e else 0.56 * Fr + Y * Fa


def bearing_life(b, t, Fr, Fa, w):
    """变载荷寿命（ISO 281）：按转数加权的当量载荷 P_m = (Σ Pᵖ|ω|Δt / Σ|ω|Δt)^(1/p)，L10 = (C/P_m)ᵖ × 10⁶ 转；
    平均转速 n_m = 总转数 / 时长。返回 dict（缺数据时 status = unknown 并写原因）"""
    t, w = np.asarray(t, float), np.abs(np.asarray(w, float))
    P = [equivalent_load(b, fr, fa) for fr, fa in zip(Fr, Fa, strict=True)]
    out = {"p": b["p"], "C_n": b["C"]}
    if any(x is None for x in P):
        why = ("缺 C0 或 f0" if b["kind_b"] == "deep_groove" else
               "圆柱滚子轴承不承受轴向力" if b["kind_b"] == "cylindrical_roller" else "要接触角（模型里没有）")
        return out | {"status": "unknown", "reason": f"有轴向力，当量动载荷要查 ISO 281 的 e、X、Y：{why}"}
    P = np.asarray(P, float)
    if len(t) < 2:
        return out | {"status": "unknown", "reason": "只有一个输出点，算不了转数"}
    dt = np.diff(t)
    wm = 0.5 * (w[1:] + w[:-1])
    pm = 0.5 * (P[1:] ** b["p"] + P[:-1] ** b["p"])
    rev = float(np.sum(wm * dt)) / (2 * math.pi)
    out |= {"max_equivalent_load_n": float(P.max()), "revolutions": rev}
    if rev <= 0:
        return out | {"status": "unknown", "reason": "轴没有转，不算疲劳寿命（只看静载荷 P 与 C0）"}
    Pm = float((np.sum(pm * wm * dt) / np.sum(wm * dt)) ** (1 / b["p"]))
    n_m = rev / (t[-1] - t[0]) * 60
    if Pm <= 0:
        return out | {"status": "ok", "equivalent_load_n": 0.0, "mean_speed_rpm": n_m, "l10_rev": math.inf, "l10_h": math.inf}
    L10 = (b["C"] / Pm) ** b["p"] * 1e6
    return out | {"status": "ok", "equivalent_load_n": Pm, "mean_speed_rpm": n_m, "l10_rev": L10, "l10_h": L10 / (60 * n_m)}


# ------------------------------------------------------------------ 皮带
def _two_pulleys(f, sysm, what):
    """两个转动副：同一支承构件、轴线平行、不同的运动构件。返回 (j1, j2, 轴向符号, 中心距 m, 中心线单位向量 i→j 地面系)"""
    fid = f["id"]
    for k in ("joint_i", "joint_j"):
        if f[k] not in sysm.joints or sysm.joints[f[k]]["type"] != "revolute":
            raise MachineryError(f"{what} {fid}：{f[k]} 要是转动副")
    j1, j2 = sysm.joints[f["joint_i"]], sysm.joints[f["joint_j"]]
    if j1["i"] != j2["i"]:
        raise MachineryError(f"{what} {fid}：两个转动副要装在同一个支承构件上（body_i 相同）")
    if j1["j"] < 0 or j2["j"] < 0 or j1["j"] == j2["j"]:
        raise MachineryError(f"{what} {fid}：两个轮要是不同的运动构件（body_j）")
    s = float(j1["h"] @ j2["h"])
    if abs(abs(s) - 1) > 1e-6:
        raise MachineryError(f"{what} {fid}：两轴要平行")
    d = j2["P"] - j1["P"]
    d = d - (d @ j1["h"]) * j1["h"]
    a = float(np.linalg.norm(d))
    if a < 1e-9:
        raise MachineryError(f"{what} {fid}：两轴重合")
    return j1, j2, math.copysign(1.0, s), a


def _belt(f, sysm):
    fid = f["id"]
    j1, j2, sax, a = _two_pulleys(f, sysm, "皮带")
    r1, r2 = float(f["radius_i_mm"]) / 1000, float(f["radius_j_mm"]) / 1000
    crossed = bool(f.get("crossed", False))
    if crossed:
        if a <= r1 + r2:
            raise MachineryError(f"皮带 {fid}：交叉带的中心距 {a * 1000:.4g} mm 要大于两轮半径之和")
        theta, beta = math.pi + 2 * math.asin((r1 + r2) / a), math.asin((r1 + r2) / a)
    else:
        if a <= abs(r1 - r2):
            raise MachineryError(f"皮带 {fid}：中心距 {a * 1000:.4g} mm 要大于两轮半径之差")
        theta, beta = math.pi - 2 * math.asin(abs(r1 - r2) / a), math.asin(abs(r1 - r2) / a)
    mu, F0 = float(f["friction_coefficient"]), float(f["preload_n"])
    e = math.exp(mu * theta)
    return {"id": fid, "joint_i": f["joint_i"], "joint_j": f["joint_j"], "i": j1["j"], "j": j2["j"], "r1": r1, "r2": r2,
            "sgn": (-1.0 if crossed else 1.0) * sax, "sax": sax, "k": float(f["span_stiffness_n_per_mm"]) * 1000,
            "c": float(f.get("damping_n_s_per_mm", 0.0)) * 1000, "F0": F0, "wrap_rad": theta, "beta": beta,
            "fmax": 2 * F0 * (e - 1) / (e + 1), "unwrap": (f["joint_i"], f["joint_j"]), "ref": [0.0, 0.0]}


def _unwrapped(sysm, q, qd, jid, f, k):
    """转动副转角取离参考最近的一支（可多圈）。参考只在积分器接受的状态上更新（accept；积分每段转角不超过 0.5 rad），
    试探步再远也不改参考；返回 (角, 角速度)"""
    ang, w, _x, _v = sysm.joint_kin(q, qd, sysm.joints[jid])
    ref = f["ref"][k]
    return ref + math.remainder(ang - ref, 2 * math.pi), w


def accept(sysm, q, qd=None):
    """积分器接受了状态 q：把皮带、链的多圈转角参考挪到这里（每次离上一次接受的状态转角小于 π）"""
    for _kind, f in getattr(sysm, "forces", ()):
        if "unwrap" in f:
            for k, jid in enumerate(f["unwrap"]):
                ang = sysm.joint_kin(q, np.zeros_like(q) if qd is None else qd, sysm.joints[jid])[0]
                f["ref"][k] += math.remainder(ang - f["ref"][k], 2 * math.pi)


def belt_state(sysm, q, qd, f):
    t1, w1 = _unwrapped(sysm, q, qd, f["joint_i"], f, 0)
    t2, w2 = _unwrapped(sysm, q, qd, f["joint_j"], f, 1)
    dl = f["r1"] * t1 - f["sgn"] * f["r2"] * t2
    dd = f["r1"] * w1 - f["sgn"] * f["r2"] * w2
    stretch = f["k"] * dl + f["c"] * dd
    ta, tb = max(0.0, f["F0"] + stretch), max(0.0, f["F0"] - stretch)
    fd = ta - tb
    slip = abs(fd) > f["fmax"]
    if slip:                                              # 欧拉公式打滑：有效拉力差封顶；带长不变，两段拉力之和回到 2F0
        fd = math.copysign(f["fmax"], fd)                 # （不记打滑量：否则累计的打滑位移会把两段拉力之和越拉越大）
        ta, tb = f["F0"] + 0.5 * fd, f["F0"] - 0.5 * fd
    return {"tight_n": max(ta, tb), "slack_n": min(ta, tb), "effective_n": fd, "slip": bool(slip), "_ta": ta, "_tb": tb}


def _belt_wrenches(sysm, q, qd, f, F, N):
    st = belt_state(sysm, q, qd, f)
    fd = st["effective_n"]
    for jid, gen in ((f["joint_i"], -fd * f["r1"]), (f["joint_j"], fd * f["sgn"] * f["r2"])):
        jt = sysm.joints[jid]
        h = sysm.joint_frame(q, jt)[2]
        if jt["j"] >= 0:
            N[jt["j"]] += gen * h
        if jt["i"] >= 0:
            N[jt["i"]] -= gen * h
    _hub(sysm, q, qd, f, (st["_ta"] + st["_tb"]) * math.cos(f["beta"]), F, N)


def _hub(sysm, q, qd, f, hub, F, N):
    """两轴互相拉近（沿中心线，两段拉力之和 × cos β）"""
    if not hub:
        return
    ji, jj = sysm.joints[f["joint_i"]], sysm.joints[f["joint_j"]]
    Pa = sysm._pv(q, qd, ji["j"], ji["sj"])[0]
    Pb = sysm._pv(q, qd, jj["j"], jj["sj"])[0]
    h = sysm.joint_frame(q, ji)[2]
    d = Pb - Pa
    d = d - (d @ h) * h
    u = d / np.linalg.norm(d)
    for b, P, sign in ((f["i"], Pa, 1.0), (f["j"], Pb, -1.0)):
        Fw = sign * hub * u
        F[b] += Fw
        N[b] += np.cross(P - sysm.rp(q, b)[0], Fw)


# ------------------------------------------------------------------ 滚子链
def _chain(f, sysm):
    fid = f["id"]
    j1, j2, sax, a = _two_pulleys(f, sysm, "链")
    p = float(f["pitch_mm"]) / 1000
    z1, z2 = int(f["teeth_i"]), int(f["teeth_j"])
    R1, R2 = p / (2 * math.sin(math.pi / z1)), p / (2 * math.sin(math.pi / z2))
    if a <= abs(R1 - R2) + 1e-9:
        raise MachineryError(f"链 {fid}：中心距 {a * 1000:.4g} mm 要大于两链轮节圆半径之差")
    return {"id": fid, "joint_i": f["joint_i"], "joint_j": f["joint_j"], "i": j1["j"], "j": j2["j"], "p": p, "z1": z1, "z2": z2,
            "R1": R1, "R2": R2, "ph1": float(f.get("phase_i", 0.0)), "ph2": float(f.get("phase_j", 0.0)), "sgn": sax,
            "k": float(f["span_stiffness_n_per_mm"]) * 1000, "c": float(f.get("damping_n_s_per_mm", 0.0)) * 1000,
            "F0": float(f.get("preload_n", 0.0)), "beta": math.asin(abs(R1 - R2) / a),
            "unwrap": (f["joint_i"], f["joint_j"]), "ref": [0.0, 0.0]}


def _sprocket_raw(theta, z, R, p, phase):
    s = theta / (2 * math.pi / z) + phase
    n = math.floor(s + 0.5)
    phi = (s - n) * 2 * math.pi / z
    return n * p + R * math.sin(phi), R * math.cos(phi)


def sprocket(theta, z, R, p, phase=0.0):
    """正多边形链轮：转角 θ（装配位置为 0）时链在链轮上走过的长度 x（装配位置为 0）和 dx/dθ = R cos φ
    （φ ∈ [−π/z, π/z)，多边形效应；phase 是装配位置在一个齿距里的位置，0 = 链节正在节圆最高点正中）"""
    x, g = _sprocket_raw(theta, z, R, p, phase)
    return x - _sprocket_raw(0.0, z, R, p, phase)[0], g


def chain_state(sysm, q, qd, f):
    t1, w1 = _unwrapped(sysm, q, qd, f["joint_i"], f, 0)
    t2, w2 = _unwrapped(sysm, q, qd, f["joint_j"], f, 1)
    x1, g1 = sprocket(t1, f["z1"], f["R1"], f["p"], f["ph1"])
    x2, g2 = sprocket(t2, f["z2"], f["R2"], f["p"], f["ph2"])
    dl = x1 - f["sgn"] * x2
    dd = g1 * w1 - f["sgn"] * g2 * w2
    stretch = f["k"] * dl + f["c"] * dd
    ta, tb = max(0.0, f["F0"] + stretch), max(0.0, f["F0"] - stretch)
    return {"tight_n": max(ta, tb), "slack_n": min(ta, tb), "effective_n": ta - tb, "chain_speed_mm_s": g1 * w1 * 1000,
            "_ta": ta, "_tb": tb, "_g1": g1, "_g2": g2}


def _chain_wrenches(sysm, q, qd, f, F, N):
    st = chain_state(sysm, q, qd, f)
    fd = st["effective_n"]
    for jid, gen in ((f["joint_i"], -fd * st["_g1"]), (f["joint_j"], fd * f["sgn"] * st["_g2"])):
        jt = sysm.joints[jid]
        h = sysm.joint_frame(q, jt)[2]
        if jt["j"] >= 0:
            N[jt["j"]] += gen * h
        if jt["i"] >= 0:
            N[jt["i"]] -= gen * h
    _hub(sysm, q, qd, f, (st["_ta"] + st["_tb"]) * math.cos(f["beta"]), F, N)


# ------------------------------------------------------------------ 绳索
def _cable(f, sysm, body, local):
    fid = f["id"]
    pts = []
    for k, pt in enumerate(f["points"]):
        b = body(pt["body"], f"{fid}.points[{k}]")
        P = np.asarray(pt["point_mm"], float) / 1000.0
        pts.append((b, local(b, P), P))
    L = sum(float(np.linalg.norm(b[2] - a[2])) for a, b in itertools.pairwise(pts))
    L0 = float(f["free_length_mm"]) / 1000 if "free_length_mm" in f else L
    if L0 <= 0:
        raise MachineryError(f"绳索 {fid}：自由长度要大于 0（几个点不能重合在一起）")
    return {"id": fid, "pts": [(b, s) for b, s, _P in pts], "EA": float(f["axial_stiffness_n"]), "L0": L0,
            "c": float(f.get("damping_n_s_per_mm", 0.0)) * 1000, "bodies": sorted({b for b, _s, _P in pts if b >= 0})}


def cable_state(sysm, q, qd, f):
    P, V = zip(*(sysm._pv(q, qd, b, s) for b, s in f["pts"]), strict=True)
    L, Ld, units = 0.0, 0.0, []
    for k in range(len(P) - 1):
        d = P[k + 1] - P[k]
        n = float(np.linalg.norm(d))
        u = d / n if n > 1e-15 else np.zeros(3)
        units.append(u)
        L += n
        Ld += float(u @ (V[k + 1] - V[k]))
    T = max(0.0, f["EA"] * (L - f["L0"]) / f["L0"] + f["c"] * Ld)
    return {"tension_n": T, "length_mm": L * 1000, "slack": T == 0.0, "_P": P, "_u": units}


def _cable_wrenches(sysm, q, qd, f, F, N):
    st = cable_state(sysm, q, qd, f)
    T = st["tension_n"]
    if T == 0.0:
        return
    P, u = st["_P"], st["_u"]
    for k, (b, _s) in enumerate(f["pts"]):
        if b < 0:
            continue
        Fw = np.zeros(3)
        if k + 1 < len(P):
            Fw += T * u[k]                                # 被拉向下一个点
        if k > 0:
            Fw -= T * u[k - 1]                            # 被拉向上一个点
        F[b] += Fw
        N[b] += np.cross(P[k] - sysm.rp(q, b)[0], Fw)


# ------------------------------------------------------------------ 公共入口
def build(f, sysm, body=None, local=None):
    """模型 forces[] 里的一条 → (kind, 求解器字典)；body、local 是 model.py 里查构件、换局部坐标的函数"""
    if f["type"] == "motor":
        return "motor", _motor(f, sysm)
    if f["type"] == "bearing":
        return "bearing", _bearing(f, sysm, body, local)
    if f["type"] == "belt":
        return "belt", _belt(f, sysm)
    if f["type"] == "chain":
        return "chain", _chain(f, sysm)
    if f["type"] == "cable":
        return "cable", _cable(f, sysm, body, local)
    raise MachineryError(f"不认识的 Machinery 力元 {f['type']}")


def wrenches(sysm, q, qd, kind, f, F, N):
    if kind == "belt":
        _belt_wrenches(sysm, q, qd, f, F, N)
        return
    if kind == "chain":
        _chain_wrenches(sysm, q, qd, f, F, N)
        return
    if kind == "cable":
        _cable_wrenches(sysm, q, qd, f, F, N)
        return
    if kind == "bearing":
        if f["mode"] != "elastic":
            return
        Ai, Pj, d, dd, th = _bearing_kin(sysm, q, qd, f)
        Fl, Tl, _fr, _fa = _bearing_force(f, d, dd, th)
        Fw, Tw = Ai @ Fl, Ai @ Tl
        for b, sign in ((f["j"], 1.0), (f["i"], -1.0)):
            if b >= 0:
                F[b] += sign * Fw
                N[b] += sign * (np.cross(Pj - sysm.rp(q, b)[0], Fw) + Tw)
        return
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


def state(sysm, q, qd, kind, f, act=None, react=None):
    if kind == "belt":
        return {k: v for k, v in belt_state(sysm, q, qd, f).items() if not k.startswith("_")}
    if kind == "chain":
        return {k: v for k, v in chain_state(sysm, q, qd, f).items() if not k.startswith("_")}
    if kind == "cable":
        return {k: v for k, v in cable_state(sysm, q, qd, f).items() if not k.startswith("_")}
    if kind == "bearing":
        if f["mode"] == "joint":
            jt = sysm.joints[f["joint"]]
            h = sysm.joint_frame(q, jt)[2]
            Fv = np.asarray((react or {}).get(f["joint"], {}).get("force", np.zeros(3)), float)
            w = sysm.joint_kin(q, qd, jt)[1]
            fa = float(Fv @ h)
            return {"radial_n": float(np.linalg.norm(Fv - fa * h)), "axial_n": abs(fa), "speed_rpm": w / RPM}
        Ai, _Pj, d, dd, th = _bearing_kin(sysm, q, qd, f)
        _F, _T, fr, fa = _bearing_force(f, d, dd, th)
        a = f["a_i"]
        jt = {"i": f["i"], "j": f["j"]}
        wi = sysm.omega(q, qd, jt["i"]) if jt["i"] >= 0 else np.zeros(3)
        wj = sysm.omega(q, qd, jt["j"]) if jt["j"] >= 0 else np.zeros(3)
        w = float((Ai @ a) @ (wj - wi))
        dr = d - float(d @ a) * a
        return {"radial_n": fr, "axial_n": fa, "speed_rpm": w / RPM, "radial_deflection_mm": float(np.linalg.norm(dr)) * 1000,
                "axial_deflection_mm": float(d @ a) * 1000}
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
    react = getattr(rec, "react", None) or []
    out = {}
    for kind, f in items:
        rows = []
        saved = list(f["ref"]) if "unwrap" in f else None  # 边算边画时积分还在跑：参考用完要还回去
        if "unwrap" in f:                                 # 多圈转角从头跟：按上一点的转角加转速 × 时间预估，取离预估最近的一支
            f["ref"] = [0.0] * len(f["ref"])
            prev = None
        for k, (q, qd) in enumerate(zip(rec.q, rec.qd, strict=True)):
            if "unwrap" in f:
                ws = [sysm.joint_kin(q, qd, sysm.joints[jid])[1] for jid in f["unwrap"]]
                if prev is not None:
                    dt = rec.t[k] - rec.t[k - 1]
                    f["ref"] = [r + 0.5 * (w0 + w1) * dt for r, w0, w1 in zip(prev[0], prev[1], ws, strict=True)]
                accept(sysm, q, qd)
                prev = (list(f["ref"]), ws)
            rows.append(state(sysm, q, qd, kind, f, ctrl[k] if k < len(ctrl) else None, react[k] if k < len(react) else None))
        if saved is not None:
            f["ref"] = saved
        d = {"type": kind}
        for key in rows[0] if rows else []:
            d[key] = [r[key] for r in rows]
        if kind == "chain":
            d |= {"pitch_radius_i_mm": f["R1"] * 1000, "pitch_radius_j_mm": f["R2"] * 1000,
                  "speed_fluctuation": 1 - math.cos(math.pi / f["z1"])}
        if kind == "belt":
            d |= {"wrap_angle_deg": math.degrees(f["wrap_rad"]), "slip_limit_n": f["fmax"]}
        if kind == "bearing" and rows:
            d["mode"] = f["mode"]
            d["life"] = bearing_life(f, rec.t[:len(rows)], d["radial_n"], d["axial_n"], [x * RPM for x in d["speed_rpm"]])
        out[f["id"]] = d
    return out


def notes(data) -> list[str]:
    """结果说明里每个 Machinery 力元一行（轴承寿命；电机削顶）"""
    out = []
    for mid, mc in (data.get("machinery") or {}).items():
        if mc.get("type") == "bearing":
            life = mc.get("life") or {}
            if life.get("status") == "ok":
                out.append("轴承 {}：L10 寿命 {:.4g} 转 = {:.4g} 小时（当量动载荷 {:.4g} N，平均转速 {:.4g} rpm，C = {:.4g} N，ISO 281）".format(
                    mid, life["l10_rev"], life["l10_h"], life["equivalent_load_n"], life["mean_speed_rpm"], life["C_n"]))
            elif life:
                out.append("轴承 {}：寿命不判——{}".format(mid, life.get("reason", "")))
        elif mc.get("type") == "belt" and any(mc.get("slip") or []):
            k = next(i for i, v in enumerate(mc["slip"]) if v)
            out.append(f"皮带 {mid}：有效拉力差到了打滑极限 {mc['slip_limit_n']:.4g} N（欧拉公式，小轮包角 {mc['wrap_angle_deg']:.4g}°），"
                       f"从第 {k + 1} 个输出点起打滑；打滑不记状态，打滑后再卸载的那一段只作参考")
        elif mc.get("type") == "cable" and any(mc.get("slack") or []) and not all(mc["slack"]):
            k = next(i for i, v in enumerate(mc["slack"]) if v)
            out.append(f"绳索 {mid}：从第 {k + 1} 个输出点起有松弛（拉力为零）")
        elif mc.get("type") == "motor" and any(mc.get("saturated") or []):
            k = next(i for i, v in enumerate(mc["saturated"]) if v)
            out.append(f"电机 {mid}：控制器命令超过电机特性，按特性削顶（第一次在第 {k + 1} 个输出点）")
    return out
