"""数字孪生的前置环节：状态估计、参数识别、变化检测（《多体动力学》书第 48 章线索第 88 条；问渠 CAD 0.7 细则第 3 项）。

对象：一个关节（减速器输出侧），量测编码器角度与关节力矩。纯 Python + NumPy，不要求解器、不联网。

1. 卡尔曼滤波：状态 (θ, θ̇, θ̈)，三阶积分器模型（白噪声 jerk，谱密度 q），量测为角度（噪声 σ）；
2. 递推最小二乘（遗忘因子 λ = 1 − 1/(记忆时长·采样率)）：τ = φᵀπ，φ = (θ̈, cos θ, θ̇, tanh(θ̇/ε))，π = (J, G, fv, fc)
   ——转动惯量、重力矩幅值、粘性摩擦、库仑摩擦。用开头一段的批量最小二乘初始化；协方差的迹超过上限就整体缩小（防“协方差爆发”）；
3. 逐周期 CUSUM：每个运动周期求残差平均（看负载等偏差）与“残差 × sign θ̇”平均（看摩擦），按基准段归一后做双边 CUSUM；
   报警后等一段、用随后一段的批量最小二乘重定模型与基准，再继续；
4. 运行记录：按报警把时间分段，每段用这一段的模型（检测时的分段拟合，没有就用段末的递推识别）算力矩 τ̂ = φᵀπ，
   写成寿命模块要的记录（当量扭矩、平均转速、最大扭矩）。

做法与书里的 mini-mbd/ch48_twin 相同；缺省参数取书里的（采样 1 kHz、编码器噪声 2e-5 rad、q = 100、记忆 10 s、k = 0.5、h = 5），
用到缺省时在结果里注明。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping

import numpy as np

PARAMS = ("inertia_kg_m2", "gravity_nm", "viscous_nm_s_per_rad", "coulomb_nm")
DEFAULTS = {"encoder_noise_rad": 2e-5, "jerk_psd": 100.0, "memory_s": 10.0, "init_s": 10.0, "coulomb_eps_rad_s": 0.01,
            "cusum_k": 0.5, "cusum_h": 5.0, "base_s": [10.0, 50.0], "settle_s": 10.0, "refit_s": 20.0,
            "p0": 0.0025, "trace_max": 0.01, "hours_per_s": 1 / 3600}
LABELS = {"encoder_noise_rad": "编码器噪声", "jerk_psd": "jerk 谱密度", "memory_s": "识别记忆时长", "init_s": "初始化时长",
          "coulomb_eps_rad_s": "库仑摩擦平滑速度", "cusum_k": "CUSUM 参考值 k", "cusum_h": "CUSUM 门限 h", "base_s": "检测基准段",
          "settle_s": "报警后等待", "refit_s": "重定模型时长", "p0": "协方差初值", "trace_max": "协方差迹上限",
          "hours_per_s": "运行小时 / 记录秒"}


class EstimateError(ValueError):
    pass


def kf_matrices(dt, q, r):
    F = np.array([[1, dt, dt * dt / 2], [0, 1, dt], [0, 0, 1]])
    Q = q * np.array([[dt ** 5 / 20, dt ** 4 / 8, dt ** 3 / 6], [dt ** 4 / 8, dt ** 3 / 3, dt ** 2 / 2], [dt ** 3 / 6, dt ** 2 / 2, dt]])
    return F, Q


def kalman(z, dt, q, r):
    """角度量测 → 逐点 (θ, θ̇, θ̈) 估计与最后的增益"""
    F, Q = kf_matrices(dt, q, r)
    x = np.array([z[0], 0.0, 0.0])
    P = np.eye(3)
    out = np.zeros((len(z), 3))
    K = np.zeros(3)
    for k, zk in enumerate(z):
        x = F @ x
        P = F @ P @ F.T + Q
        S = P[0, 0] + r
        K = P[:, 0] / S
        x = x + K * (zk - x[0])
        P = P - np.outer(K, P[0, :])
        out[k] = x
    return out, K


def steady_gain(dt, q, r):
    """稳态增益（离散 Riccati 方程，先验协方差），与逐点滤波的最后增益对照"""
    from scipy.linalg import solve_discrete_are

    F, Q = kf_matrices(dt, q, r)
    H = np.array([[1.0, 0.0, 0.0]])
    Pp = solve_discrete_are(F.T, H.T, Q, np.array([[r]]))
    return (Pp @ H.T / (H @ Pp @ H.T + r)).ravel()


def regressor(x, eps):
    th, om, al = x[:, 0], x[:, 1], x[:, 2]
    return np.column_stack([al, np.cos(th), om, np.tanh(om / eps)])


def rls(Phi, y, lam, pi0, P0, trace_max):
    n = Phi.shape[1]
    pi = np.asarray(pi0, float).copy()
    P = np.eye(n) * P0
    out = np.zeros((len(y), n))
    for k in range(len(y)):
        ph = Phi[k]
        Pp = P @ ph
        g = Pp / (lam + ph @ Pp)
        pi = pi + g * (y[k] - ph @ pi)
        P = (P - np.outer(g, Pp)) / lam
        tr = P[0, 0] + P[1, 1] + P[2, 2] + P[3, 3]
        if trace_max is not None and tr > trace_max:
            P *= trace_max / tr
        out[k] = pi
    return out


def cusum(r, k, h):
    """双边 CUSUM（r 已归一），返回第一个报警的序号，没有为 None"""
    sp = sm = 0.0
    for i, v in enumerate(r):
        sp = max(0.0, sp + v - k)
        sm = max(0.0, sm - v - k)
        if sp > h or sm > h:
            return i
    return None


def _batch(Phi, y, fs, a, b):
    i, j = round(a * fs), round(b * fs)
    return np.linalg.lstsq(Phi[i:j], y[i:j], rcond=None)[0]


def detect(Phi, y, om, t, fs, period, k, h, base, settle, refit):
    """逐周期 CUSUM（书第 48 章的 detect）：返回 ([{t_s, kind}], [各段的批量最小二乘模型])，kind 为“负载等偏差”“摩擦”。
    第 0 段的模型是基准段的拟合，之后每段是报警后重定的拟合（不受报警前后过渡的影响）"""
    n = round(period * fs)

    def stats(pi0, a, b):
        i, j = round(a * fs), round(b * fs)
        m = (j - i) // n
        r = (y[i:i + m * n] - Phi[i:i + m * n] @ pi0).reshape(m, n)
        sg = np.sign(om[i:i + m * n]).reshape(m, n)
        return np.column_stack([r.mean(1), (r * sg).mean(1)]), t[i:i + m * n:n] + period

    alarms, fits, a, b = [], [], float(base[0]), float(base[1])
    while b + period <= t[-1]:
        pi0 = _batch(Phi, y, fs, a, b)
        fits.append(pi0)
        s0, _ = stats(pi0, a, b)
        if len(s0) < 3:
            raise EstimateError("检测基准段太短：至少要 3 个运动周期")
        mu, sd = s0.mean(0), s0.std(0, ddof=1)
        sd = np.where(sd > 0, sd, 1e-300)
        st, tc = stats(pi0, b, t[-1])
        if not len(st):
            break
        z = (st - mu) / sd
        hits = [(x, kind) for x, kind in ((cusum(z[:, 0], k, h), "负载等偏差"), (cusum(z[:, 1], k, h), "摩擦")) if x is not None]
        if not hits:
            break
        x = min(hh[0] for hh in hits)
        ta = float(tc[x])
        alarms.append({"t_s": ta, "kind": "、".join(kind for xx, kind in hits if xx == x)})
        a, b = ta + settle, ta + settle + refit
    return alarms, fits


def _cfg(est: Mapping) -> tuple[dict, list[str]]:
    cfg, used = {}, []
    for key, v in DEFAULTS.items():
        if est.get(key) is None:
            cfg[key] = v
            used.append(key)
        else:
            cfg[key] = est[key]
    return cfg, used


def _samples(est: Mapping):
    s = est.get("samples")
    if s is None and est.get("csv"):
        import csv

        with open(est["csv"], newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        try:
            s = {k: [float(r[k]) for r in rows] for k in ("t_s", "angle_rad", "torque_nm")}
        except (KeyError, ValueError) as exc:
            raise EstimateError("量测 CSV 要有 t_s、angle_rad、torque_nm 三列，都是数") from exc
    if not isinstance(s, Mapping) or any(k not in s for k in ("t_s", "angle_rad", "torque_nm")):
        raise EstimateError("estimate 要给量测 samples {t_s, angle_rad, torque_nm} 或 csv 文件")
    t, z, y = (np.asarray(s[k], float) for k in ("t_s", "angle_rad", "torque_nm"))
    if not (len(t) == len(z) == len(y)) or len(t) < 10 or not np.all(np.isfinite(np.concatenate([t, z, y]))):
        raise EstimateError("量测序列要一样长、至少 10 个点、都是有限的数")
    dt = np.diff(t)
    if np.any(dt <= 0) or np.max(np.abs(dt - dt.mean())) > 1e-6 * dt.mean() + 1e-12:
        raise EstimateError("量测要等间隔、时间递增（卡尔曼滤波按固定步长）")
    return t, z, y, float(dt.mean())


def run(est: Mapping) -> dict:
    """setup.estimate → {kalman, identified, alarms, records, defaults}。缺必要的设置抛 EstimateError"""
    if not est.get("instance"):
        raise EstimateError("estimate 要写 instance：识别结果记到哪个零件（减速器实例）")
    cfg, used = _cfg(est)
    t, z, y, dt = _samples(est)
    fs = 1.0 / dt
    if cfg["init_s"] * fs < 10 or t[-1] - t[0] < cfg["init_s"]:
        raise EstimateError("量测时长不够做初始化（init_s）")
    xe, K = kalman(z, dt, float(cfg["jerk_psd"]), float(cfg["encoder_noise_rad"]) ** 2)
    Ks = steady_gain(dt, float(cfg["jerk_psd"]), float(cfg["encoder_noise_rad"]) ** 2)
    Phi = regressor(xe, float(cfg["coulomb_eps_rad_s"]))
    tt = t - t[0]
    pi_init = _batch(Phi, y, fs, 0.0, cfg["init_s"])
    lam = 1.0 - 1.0 / (float(cfg["memory_s"]) * fs)
    pis = rls(Phi, y, lam, pi_init, float(cfg["p0"]), cfg["trace_max"])
    alarms, fits = [], []
    if est.get("period_s") is not None:
        alarms, fits = detect(Phi, y, xe[:, 1], tt, fs, float(est["period_s"]), float(cfg["cusum_k"]), float(cfg["cusum_h"]),
                        cfg["base_s"], float(cfg["settle_s"]), float(cfg["refit_s"]))
    # 运行记录：按报警分段；每段的模型取检测时这一段的批量拟合（基准段、报警后重定的那段），没有就取段末的递推识别；
    # 用它算 τ̂（当量扭矩、最大扭矩），输出转速取滤波的 θ̇
    from analysis.twin import equivalent_load

    edges = [0.0] + [a["t_s"] for a in alarms] + [float(tt[-1]) + dt]
    records = []
    for n, (a, b) in enumerate(itertools.pairwise(edges)):
        i, j = round(a * fs), min(round(b * fs), len(tt))
        if j - i < 2:
            continue
        pi = fits[n] if n < len(fits) else pis[j - 1]
        tau = Phi[i:j] @ pi
        rpm = xe[i:j, 1] * 60 / (2 * math.pi)
        eq = equivalent_load(tau, rpm)
        if eq["output_torque_avg_nm"] is None:
            continue
        records.append({"instance": est["instance"], "hours": (j - i) * dt * float(cfg["hours_per_s"]),
                        "output_torque_avg_nm": eq["output_torque_avg_nm"], "output_speed_rpm": eq["output_speed_rpm"],
                        "output_torque_max_nm": float(np.max(np.abs(tau))), "source": "estimate",
                        "from_s": float(a), "to_s": float(min(b, tt[-1])),
                        "model": "检测时的分段拟合" if n < len(fits) else "段末的递推识别",
                        "identified": dict(zip(PARAMS, map(float, pi), strict=True))})
    step = max(1, len(tt) // 600)
    return {"samples": len(tt), "rate_hz": fs,
            "kalman": {"gain": K.tolist(), "gain_steady": Ks.tolist(),
                       "gain_rel_err": float(np.max(np.abs(K - Ks) / np.abs(Ks)))},
            "identified": {"names": list(PARAMS), "end": dict(zip(PARAMS, map(float, pis[-1]), strict=True)),
                           "t_s": tt[::step].tolist(), "values": pis[::step].tolist()},
            "alarms": alarms, "records": records,
            "defaults": [f"{LABELS[k]}（缺省 {DEFAULTS[k]:g}）" if not isinstance(DEFAULTS[k], list)
                         else f"{LABELS[k]}（缺省 {DEFAULTS[k][0]:g}–{DEFAULTS[k][1]:g} s）" for k in used],
            "detection": "做了" if est.get("period_s") is not None else "没做（要给运动周期 period_s）"}


def states(est: Mapping) -> np.ndarray:
    """只做卡尔曼滤波（测试与画图用）"""
    cfg, _ = _cfg(est)
    _, z, _, dt = _samples(est)
    return kalman(z, dt, float(cfg["jerk_psd"]), float(cfg["encoder_noise_rad"]) ** 2)[0]
