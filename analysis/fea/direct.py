"""完全法瞬态（细则-F13 决定 4，ADR-0299）：CalculiX *DYNAMIC 隐式直接积分的输入卡片与结果读取。

纯计算与文件读取：不联网、不调用 LLM；求解由 solve.solve_bodies(dynamic=…) 启动。
"""

from __future__ import annotations

import math
import os
import re

import numpy as np

MAX_NODE_OUTPUTS = 1.5e7        # 节点数 × 输出时刻数的上限：结果文件约 2 GB
CHECK_TOL = 0.05                # 步长减半后峰值差超过 5 % → 未知
ASK_SECONDS = 300.0             # 估计超过 5 分钟先问


def rayleigh(zeta: float, f1: float, f2: float) -> tuple[float, float]:
    """在 f1、f2 上阻尼比都等于 zeta 的瑞利系数 (α 1/s, β s)：ζ(ω) = α/(2ω) + βω/2"""
    w1, w2 = 2 * math.pi * f1, 2 * math.pi * f2
    return 2 * zeta * w1 * w2 / (w1 + w2), 2 * zeta / (w1 + w2)


def ratio_at(alpha: float, beta: float, hz: float) -> float:
    w = 2 * math.pi * hz
    return alpha / (2 * w) + beta * w / 2


def amplitude_card(amp) -> str:
    return "*AMPLITUDE, NAME=TAMP\n" + "".join(f"{t:.9g},{f:.9g}\n" for t, f in amp)


def output_times(t_end: float, dt: float) -> np.ndarray:
    t = np.arange(1, math.floor(t_end / dt + 1e-9) + 1) * dt
    return np.append(t, t_end) if not len(t) or t_end - t[-1] > 1e-6 * t_end else t


def time_points_card(times) -> str:
    return "*TIME POINTS, NAME=TPTS\n" + "".join(f"{t:.9g}\n" for t in times)


def output_every(dyn: dict) -> str:
    """输出卡的选项。平常：按输出时刻。撞击（有起步速度）：每 k 个增量输出一次，不让 CalculiX 去凑输出时刻——
    面对面接触第一次没收敛时它用原步长重试（checkconvergence.c），这一步要是正好落在输出时刻，“下一个输出时刻”退了一格没补回来，
    会多走一个长度为 0 的增量，加速度除以步长的平方，后面就乱了（细则-F20：盒子平着落地，算到第 5 个输出时刻就再也不收敛）"""
    if not dyn.get("velocity"):
        return ", TIME POINTS=TPTS"
    return f", FREQUENCY={max(1, int(float(dyn['times'][0]) / dyn['dt_max'] + 1e-6))}"


def step_times(sta: str, step: int) -> dict[int, float]:
    """.sta 里这一步各个收敛增量的步内时间 {增量号: 秒}（尝试号后面带 U 的没收敛，不算）"""
    out = {}
    if os.path.exists(sta):
        with open(sta, errors="replace") as f:
            for line in f:
                v = line.split()
                if len(v) >= 7 and v[0] == str(step) and v[1].isdigit() and not v[2].endswith("U"):
                    try:
                        out[int(v[1])] = float(v[5])
                    except ValueError:
                        continue
    return out


def zero_increments(sta: str, step: int) -> int:
    """.sta 里这一步长度为 0 的增量有几个（见 output_every）"""
    if not os.path.exists(sta):
        return 0
    with open(sta, errors="replace") as f:
        rows = [line.split() for line in f]
    return sum(len(v) >= 7 and v[0] == str(step) and v[1].isdigit() and not v[2].endswith("U") and re.fullmatch(r"0?\.0+(E[+-]?\d+)?", v[6]) is not None for v in rows)


def frames(frd: str, step: int):
    """逐个输出时刻读 .frd：产生 (增量号, {块名: {节点: 数值}})。一次只留一个时刻，不把整个文件放进内存"""
    here, blocks, cur = None, {}, None
    with open(frd, errors="replace") as f:
        for line in f:
            if line.startswith(" -1"):
                if cur is not None:
                    try:
                        cur[int(line[3:13])] = [float(line[13 + 12 * i:25 + 12 * i]) for i in range((len(line.rstrip("\n")) - 13) // 12)]
                    except ValueError:                     # 中途停下时最后一行可能只写了一半
                        return
            elif line.startswith("    1PSTEP"):
                v = line.split()
                now = (int(v[3]), int(v[2])) if len(v) >= 4 else here
                if now != here:
                    if here and here[0] == step and blocks:
                        yield here[1], blocks
                    here, blocks = now, {}
                cur = None
            elif line.startswith(" -4"):
                cur = blocks.setdefault(line.split()[1], {}) if here and here[0] == step else None
            elif line.startswith(" -3"):
                cur = None
            elif line.startswith(" 9999"):                 # 文件写完整的结尾：最后一个时刻才算完整
                if here and here[0] == step and blocks:
                    yield here[1], blocks
                return


def parabola_peak(t, y) -> float:
    """采样曲线的最大值，用它和左右两点作抛物线估出的顶点值（估计“输出间隔粗、漏掉多少峰值”）"""
    i = int(np.argmax(y))
    if i == 0 or i == len(y) - 1:
        return float(y[i])
    c = np.polyfit(np.asarray(t[i - 1:i + 2]) - t[i], y[i - 1:i + 2], 2)
    return float(max(y[i], c[2] - c[1] ** 2 / (4 * c[0]))) if c[0] < 0 else float(y[i])


def read(tmp: str, step: int, ids, xyz, surf_nodes, pairs, probes, impact=None) -> dict:
    """结果：全模型最大位移、最大应力随时间，峰值的时刻与位置，探针、接触力随时间，峰值应力时刻的表面位移与应力。
    pairs：[(名字, {从面节点: 分摊面积})]。应力、位移取全部节点"""
    from analysis.fea.dynamics import _vm

    sta = step_times(os.path.join(tmp, "job.sta"), step)
    ids = np.asarray(ids)
    near = [(p["id"], int(np.argmin(np.linalg.norm(xyz - np.asarray(p["point_mm"], float), axis=1)))) for p in probes if p.get("point_mm")]
    t, gu, gv = [0.0], [0.0], [0.0]
    pu, pv = {k: [[0.0] * 3] for k, _j in near}, {k: [0.0] for k, _j in near}
    cf = {k: [None] for k, _a in pairs}
    best, peeq = {"u": (0.0, 0, 0.0), "vm": (0.0, 0, 0.0)}, (0.0, 0)
    surf_at = {"u": np.zeros((len(surf_nodes), 3)), "vm": np.zeros(len(surf_nodes))}
    row = np.searchsorted(ids, surf_nodes)
    com, touch, shots, deep = [[0.0] * 7], 0, [], [0.0]
    w = np.array([impact["mass"].get(int(n), 0.0) for n in ids]) if impact else None
    for inc, bl in frames(os.path.join(tmp, "job.frd"), step):
        d, s = bl.get("DISP"), bl.get("STRESS")
        if inc not in sta or not d or not s:
            continue
        U = np.array([d.get(int(n), (0, 0, 0))[:3] for n in ids], float)
        V = _vm(np.array([s.get(int(n), (0,) * 6)[:6] for n in ids], float))
        mag = np.linalg.norm(U, axis=1)
        ju, jv = int(np.argmax(mag)), int(np.argmax(V))
        t.append(sta[inc])
        gu.append(float(mag[ju]))
        gv.append(float(V[jv]))
        if mag[ju] > best["u"][0]:
            best["u"] = (float(mag[ju]), ju, sta[inc])
        if V[jv] > best["vm"][0]:
            best["vm"] = (float(V[jv]), jv, sta[inc])
            surf_at = {"u": U[row], "vm": V[row]}
        for k, j in near:
            pu[k].append([float(x) for x in U[j]])
            pv[k].append(float(V[j]))
        cont = bl.get("CONTACT") or {}
        for k, areas in pairs:
            cf[k].append(sum(float(cont[n][3]) * a for n, a in areas.items() if n in cont and len(cont[n]) > 3))
        if impact:                                         # 质心的位移、速度；着地的单元面个数；表面形状（按真实时间放动画）
            vb = bl.get("VELO") or {}
            W = np.nan_to_num(np.array([vb.get(int(n), (0, 0, 0))[:3] for n in ids], float), nan=0.0)    # 固定住的节点 CalculiX 会写成 nan
            com.append([sta[inc], *(w @ U / w.sum()), *(w @ W / w.sum())])
            impact["_ke"] = 0.5 * sum(m * float(np.dot(W[r], W[r])) for n, m in impact["masses"].items() for r in [int(np.searchsorted(ids, n))])
            impact["_v_end"] = W
            for k, ns in impact["bodies"]:                 # 各零件质心走过的最大距离
                r = np.searchsorted(ids, ns)
                g = w[r] @ U[r] / w[r].sum()
                if np.linalg.norm(g) > np.linalg.norm(impact.setdefault("_go", {}).get(k, (0, 0, 0))):
                    impact["_go"][k] = g
            impact["_v"] = [(k, wb @ W[r] / wb.sum()) for k, ns in impact["bodies"] for r in [np.searchsorted(ids, ns)] for wb in [w[r]]]
            shots.append((sta[inc], U[row].astype(np.float32)))
            pen = max((-float(v[0]) for v in (bl.get("CONTACT") or {}).values() if len(v) > 3 and v[3] > 0), default=0.0)
            if impact["floor"]:
                fl = impact["floor"]
                z = (xyz + U) @ fl["down"] - fl["level"]
                on = z[np.searchsorted(ids, impact["corners"])] > -1e-6 * max(1.0, float(np.ptp(xyz, axis=0).max()))
                touch = max(touch, int(on.any(axis=1).sum()))
                pen = max(pen, float(z.max()))
            deep.append(pen)
        for n, v in (bl.get("PE") or {}).items():
            if v[0] > peeq[0]:
                peeq = (float(v[0]), n)
    pos = {int(n): i for i, n in enumerate(ids)}
    at = lambda j: [round(float(x), 3) for x in xyz[j]]
    out = {"times_s": [round(x, 9) for x in t], "u_max_curve_mm": [round(x, 9) for x in gu], "vm_max_curve_mpa": [round(x, 6) for x in gv],
           "u_max_mm": round(best["u"][0], 9), "u_max_time_s": round(best["u"][2], 9), "u_max_at_mm": at(best["u"][1]),
           "vm_max_mpa": round(best["vm"][0], 6), "vm_max_time_s": round(best["vm"][2], 9), "vm_max_at_mm": at(best["vm"][1]),
           "peak_estimate": {"u_max_mm": round(parabola_peak(t, gu), 9), "vm_max_mpa": round(parabola_peak(t, gv), 6)},
           "increments": len(sta), "zero_increments": zero_increments(os.path.join(tmp, "job.sta"), step), "time_reached_s": round(max(sta.values(), default=0.0), 9),
           "probes": [{"id": k, "node_at_mm": [round(float(x), 4) for x in xyz[j]], "u_mm": [[round(r[i], 9) for r in pu[k]] for i in range(3)],
                       "vm_mpa": [round(x, 6) for x in pv[k]]} for k, j in near]}
    if pairs:
        out["contact_forces"] = [{"id": k, "normal_force_n": [None if x is None else round(x, 6) for x in cf[k]]} for k, _a in pairs]
    if peeq[0] > 0 and peeq[1] in pos:
        out["peeq_max"], out["peeq_max_at_mm"] = round(peeq[0], 6), at(pos[peeq[1]])
    out["_surface_at_peak"] = surf_at
    if impact:
        out["_impact"] = {"com": np.array(com), "mass_t": float(w.sum()), "mass_ke": impact.get("_ke", 0.0), "shots": shots, "penetration": deep}
        out["body_travel"] = [{"body": k, "max_mm": [round(float(x), 9) for x in g]} for k, g in impact.get("_go", {}).items()]
        out["final_velocities"] = [{"body": k, "velocity_m_s": [round(float(x) / 1000, 9) for x in v]} for k, v in impact.get("_v", [])]
        if impact["floor"]:
            out["contact_faces_max"] = touch
    return out
