"""模型 → 分析 → 结果（对外单位）与核查（ADR-0097 D1、D2）。"""

from __future__ import annotations

import math

import numpy as np

from analysis.mbd.dae import model as M
from analysis.mbd.dae import solve as S
from analysis.mbd.dae.system import A_of, B_of, E_of, G_of

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"
RESID_LIMIT_M = 1e-8        # 约束残差判据（m 或无量纲）
ENERGY_LIMIT = 1e-6         # 保守系统能量相对漂移判据
HHT_ENERGY_LIMIT = 1e-5     # HHT 的能量漂移下限（ADR-0139：α = 0、rtol 1e-5–1e-8 实测 2.4e-6–5.2e-6）


class _Slice:
    """记录器的一段（第 i0 到 i1 个输出点），给 _series 用：边算边画时只换算新记下的点"""

    FIELDS = ("t", "q", "qd", "qdd", "react", "motion", "energy", "resid", "fric", "ctrl")

    def __init__(self, rec, i0, i1):
        for f in self.FIELDS:
            v = getattr(rec, f, None)
            if v is not None:
                setattr(self, f, list(v[i0:i1]))


def live_series(rec, i0):
    """计算中途：记录器第 i0 个输出点以后的结果，同算完时的格式（times_s、bodies、joints、motions、measures、contacts、energy），
    算线程里调。没有新点返回 None"""
    i1 = len(rec.t)
    if i1 <= i0:
        return None
    sl = _Slice(rec, i0, min(i1, len(rec.qdd), len(rec.react), len(rec.energy)))
    if not sl.t:
        return None
    bodies, joints, motions, reqs, energy, meas, cont = _series(sl, rec.s)
    bodies.pop("_flex", None)
    bodies.pop("_act", None)
    mach = bodies.pop("_mach", {})
    return {"times_s": list(sl.t), "bodies": bodies, "joints": joints, "motions": motions, "requests": reqs,
            "energy": energy, "measures": meas, "contacts": cont, "machinery": mach, "end": i0 + len(sl.t)}


def _series(rec, sysm):
    s = sysm
    out_b = {}
    for k, b in enumerate(s.bodies):
        out_b[b.name] = {
            "cm_mm": [(q[7 * k:7 * k + 3] * 1000).tolist() for q in rec.q],
            "v_mm_s": [(qd[7 * k:7 * k + 3] * 1000).tolist() for qd in rec.qd],
            "euler_parameters": [q[7 * k + 3:7 * k + 7].tolist() for q in rec.q],
            "w_deg_s": [np.degrees(2 * E_of(q[7 * k + 3:7 * k + 7]) @ qd[7 * k + 3:7 * k + 7]).tolist()
                        for q, qd in zip(rec.q, rec.qd, strict=True)],
        }
    joints = {}
    for jid in s.joints:
        joints[jid] = {"on": rec.react[0][jid]["on"] if rec.react else "", "complete": rec.react[0][jid]["complete"],
                       "force_n": [r[jid]["force"].tolist() for r in rec.react],
                       "torque_n_m": [r[jid]["torque"].tolist() for r in rec.react]}
        if any(jid in f for f in getattr(rec, "fric", ())):   # 0.7.6：摩擦力矩 / 摩擦力曲线（沿轴，作用在 body_j 上）
            joints[jid]["friction"] = {"unit": "N·m" if s.joints[jid]["type"] == "revolute" else "N",
                                       "values": [f.get(jid, 0.0) for f in rec.fric]}
    motions = {}
    for mid, mo in s.motions.items():
        vals = [m.get(mid, float("nan")) for m in rec.motion]
        arr = np.array([v for v in vals if math.isfinite(v)])
        motions[mid] = {"joint": mo["joint"], "unit": "N·m" if mo["dof"] == "rotation" else "N", "effort": vals,
                        "peak": float(np.max(np.abs(arr))) if arr.size else None,
                        "rms": float(np.sqrt(np.mean(arr ** 2))) if arr.size else None}
    reqs = {}
    for r in getattr(s, "requests", []):
        b, sv = r["body"], r["s"]
        pos, vel, acc = [], [], []
        for q, qd, qdd in zip(rec.q, rec.qd, rec.qdd, strict=True):
            rr, p = q[7 * b:7 * b + 3], q[7 * b + 3:7 * b + 7]
            pd, pdd = qd[7 * b + 3:7 * b + 7], qdd[7 * b + 3:7 * b + 7]
            pos.append(((rr + A_of(p) @ sv) * 1000).tolist())
            vel.append(((qd[7 * b:7 * b + 3] + B_of(p, sv) @ pd) * 1000).tolist())
            acc.append(((qdd[7 * b:7 * b + 3] + B_of(p, sv) @ pdd + B_of(pd, sv) @ pd) * 1000).tolist())
        if r.get("node") is not None:                   # D6：柔性构件界面节点，加上弹性变形
            fx, o = s.bodies[b].flex, s.foff[b]
            Pt = fx.Phit[r["node"]]
            pos, vel, acc = [], [], []
            for q, qd, qdd in zip(rec.q, rec.qd, rec.qdd, strict=True):
                A = A_of(q[7 * b + 3:7 * b + 7])
                eta, etad, etadd = q[o:o + fx.nm], qd[o:o + fx.nm], qdd[o:o + fx.nm]
                x = fx.x0[r["node"]] + Pt @ eta
                w = s.omega(q, qd, b)
                wb = A.T @ w
                wdb = 2 * G_of(q[7 * b + 3:7 * b + 7]) @ qdd[7 * b + 3:7 * b + 7]
                u, ud = Pt @ etad, Pt @ etadd
                pos.append(((q[7 * b:7 * b + 3] + A @ x) * 1000).tolist())
                vel.append(((qd[7 * b:7 * b + 3] + A @ (np.cross(wb, x) + u)) * 1000).tolist())
                acc.append(((qdd[7 * b:7 * b + 3] + A @ (np.cross(wdb, x) + np.cross(wb, np.cross(wb, x))
                                                           + 2 * np.cross(wb, u) + ud)) * 1000).tolist())
        reqs[r["id"]] = {"pos_mm": pos, "vel_mm_s": vel, "acc_mm_s2": acc}
    energy = {"kinetic_j": [e[0] for e in rec.energy], "potential_j": [e[1] for e in rec.energy]}
    meas = {}
    units = {"joint_angle": "deg", "joint_speed": "deg/s", "joint_displacement": "mm", "joint_velocity": "mm/s",
             "point_distance": "mm", "point_distance_rate": "mm/s"}
    if getattr(s, "measure_defs", None):
        vals = [s.measures(q, qd) for q, qd in zip(rec.q, rec.qd, strict=True)]
        for m in s.measure_defs:
            meas[m["id"]] = {"type": m["type"], "unit": units[m["type"]], "values": [v[m["id"]] for v in vals]}
    cont = {}
    for kind, f in s.forces:
        if kind not in ("contact", "gear"):
            continue
        from analysis.mbd.dae.contact import contact_wrenches, gear_mesh_state, gear_wrenches
        normal, fric, npts, te, kk, pairs, at = [], [], [], [], [], [], []
        for q, qd in zip(rec.q, rec.qd, strict=True):
            F, N = np.zeros((s.nb, 3)), np.zeros((s.nb, 3))
            if kind == "gear":
                normal.append(gear_wrenches(s, q, qd, f, F, N))
                dl, _dd, k, pr = gear_mesh_state(s, q, qd, f)
                te.append(dl * 1e6)                             # μm
                kk.append(k * 1e-3)                            # N/mm
                pairs.append(pr if normal[-1] > 0 else 0)
                continue
            pts = contact_wrenches(s, q, qd, f, F, N)
            normal.append(sum(p[1] for p in pts))
            fric.append(sum(p[2] for p in pts))
            npts.append(len(pts))
            # 三维显示用（ADR-0170）：每个受力接触点 [x, y, z（mm）, 法向力 N, 作用在构件 j 上的合力 Fx, Fy, Fz（N）]
            at.append([[*(p[0] * 1000).tolist(), p[1], *(p[1] * p[3] + p[4]).tolist()] for p in pts if p[1] > 0])
        cont[f["id"]] = {"type": "gear_mesh" if kind == "gear" else "contact", "normal_force_n": normal,
                         "peak_n": max(normal) if normal else None}
        if kind == "contact":
            cont[f["id"]] |= {"friction_force_n": fric, "points": npts, "contact_points": at}
        elif te:
            # ADR-0138：传动误差（沿啮合线的变形，按基节取余）、啮合刚度、接触齿对数；峰峰与啮合频率取后半段
            late = slice(len(te) // 2, None)
            g = {"transmission_error_um": te, "mesh_stiffness_n_per_mm": kk, "te_pp_um": float(np.ptp(te[late])),
                 "separated": bool(any(n <= 0 for n in normal[late]))}
            if "k1" in f:
                g |= {"teeth_in_contact": pairs, "contact_ratio": f["eps"], "contact_ratio_source": f["eps_src"]}
            j1 = s.joints[f["joint_i"]]
            w = [s.joint_kin(q, qd, j1)[1] for q, qd in list(zip(rec.q, rec.qd, strict=True))[late]]
            if w:                                          # f_m = |ω₁|·z₁/(2π) = |ω₁|·r_b1/p_b
                g["mesh_frequency_hz"] = float(abs(np.mean(w)) * f["rb1"] / f["pb"])
            cont[f["id"]] |= g
    flex = {}
    for k, bd in enumerate(s.bodies):
        if bd.flex is None:
            continue
        fx, o = bd.flex, s.foff[k]
        nodes = {}
        for n in fx.interface:
            nodes[str(n)] = [((q[7 * k:7 * k + 3] + A_of(q[7 * k + 3:7 * k + 7]) @ (fx.x0[n] + fx.Phit[n] @ q[o:o + fx.nm]))
                              * 1000).tolist() for q in rec.q]
        stress = None
        if getattr(fx, "stress_shapes", None) is not None:      # D6b：应力回放 σ(t) = Σ ηₖ σₖ
            from analysis.mbd.flexsolid import von_mises

            vmax, where = [], []
            for q in rec.q:
                vm = von_mises(np.einsum("k,kni->ni", q[o:o + fx.nm], fx.stress_shapes))
                j = int(np.argmax(vm))
                vmax.append(float(vm[j]))
                where.append(int(fx.stress_nodes[j]))
            kmax = int(np.argmax(vmax))
            stress = {"max_von_mises_mpa": vmax, "max_node": where, "peak_mpa": vmax[kmax], "peak_time_s": rec.t[kmax],
                      "peak_node": where[kmax],
                      "peak_node_mm": (fx.nodes_world0[where[kmax]] * 1000).tolist() if fx.nodes_world0 is not None else None}
        flex[bd.name] = {"modes": fx.nm, "stress": stress, "frequencies_hz": (fx.freqs / (2 * math.pi)).tolist(),
                         "eta": [q[o:o + fx.nm].tolist() for q in rec.q],
                         "elastic_energy_j": [0.5 * float(q[o:o + fx.nm] @ fx.K @ q[o:o + fx.nm]) for q in rec.q],
                         "interface_nodes_mm": nodes}
    flex.update(_nlbeam_out(s, rec))
    out_b["_flex"] = flex
    from analysis.mbd.dae import machinery
    out_b["_mach"] = machinery.series(s, rec)
    if getattr(rec, "ctrl", None):
        acts = sorted({a for d in rec.ctrl for a in d} | {f["id"] for kind, f in s.forces if kind == "actuator"})
        out_b["_act"] = {a: [float(d.get(a, 0.0)) for d in rec.ctrl] for a in acts}
    return out_b, joints, motions, reqs, energy, meas, cont


def _coupler_series(rec, sysm) -> dict:
    """传动比约束传过去的广义力（作用在 joint_j 的相对坐标上；0.7.1 装配体齿轮的啮合力由它和节圆半径算）"""
    out = {}
    cps = getattr(sysm, "couplers", None) or {}
    for cid, c in cps.items():
        unit = "N" if sysm.joints[c["joint_j"]]["type"] == "translational" else "N·m"
        out[cid] = {"joint_i": c["joint_i"], "joint_j": c["joint_j"], "unit": unit,
                    "generalized_j": [r.get(("cp", cid), {}).get("generalized_j", float("nan")) for r in rec.react]}
        if c.get("joint_k"):
            out[cid]["joint_k"] = c["joint_k"]
    _equal_share(cps, out)
    return out


def _equal_share(cps, out) -> None:
    """ADR-0208：几个相同的行星轮（同一太阳轮、同一行星架、同样的传动比）同时啮合时，传动比约束有冗余，求解器删掉的那几条
    没有反力，载荷全落在留下的那个行星轮上——刚体模型定不了怎么分。按均载（ISO 6336 的 K_γ = 1）把同一组的总量平分，
    并标出来；和这组行星轮同一批的另一组啮合（如固定内齿圈）一起平分"""
    def sig(c):
        return (c["joint_i"], c.get("joint_k"), round(c["ratio"], 9))

    groups = {}
    for cid, c in cps.items():
        groups.setdefault(sig(c), []).append(cid)
    groups = {k: v for k, v in groups.items() if len(v) > 1}
    planets = {frozenset(cps[c]["joint_j"] for c in v) for v in groups.values()
               if any(np.isnan(g) for c in v for g in out[c]["generalized_j"])}
    for v in groups.values():
        if frozenset(cps[c]["joint_j"] for c in v) not in planets:
            continue
        tot = np.nansum(np.array([out[c]["generalized_j"] for c in v], float), axis=0)
        for c in v:
            out[c]["generalized_j"] = (tot / len(v)).tolist()
            out[c]["shared"] = {"rule": "equal", "with": sorted(v)}


def _nlbeam_out(s, rec):
    """大变形梁（ADR-0101）：每帧每个单元的截面内力（轴力、两个剪力 N，扭矩、两个弯矩 N·m）、节点位置、最大正应力"""
    from analysis.mbd.dae.nlbeam import element

    out = {}
    for name, info in (getattr(s, "nlbeams", None) or {}).items():
        els = [f for kind, f in s.forces if kind == "nlbeam" and f["beam"] == name]
        nodes = [next(k for k, b in enumerate(s.bodies) if b.name == nid) for nid in info["nodes"]]
        A, (Iy, Iz) = info["area_m2"], info["I"]
        fy, fz = info["fiber"]
        frames = {"axial_n": [], "shear_y_n": [], "shear_z_n": [], "torque_n_m": [], "moment_y_n_m": [], "moment_z_n_m": [],
                  "max_stress_mpa": [], "nodes_mm": []}
        for q, qd in zip(rec.q, rec.qd, strict=True):
            nm = np.array([element(s, q, qd, f)[:2] for f in els])            # 单元 × (n, m) × 3
            n, m = nm[:, 0, :], nm[:, 1, :]
            for key, col in (("axial_n", n[:, 0]), ("shear_y_n", n[:, 1]), ("shear_z_n", n[:, 2]), ("torque_n_m", m[:, 0]),
                             ("moment_y_n_m", m[:, 1]), ("moment_z_n_m", m[:, 2])):
                frames[key].append(col.tolist())
            if fy and fz:
                sig = np.abs(n[:, 0]) / A + np.abs(m[:, 1]) * fz * 1e-3 / Iy + np.abs(m[:, 2]) * fy * 1e-3 / Iz
                frames["max_stress_mpa"].append(float(sig.max() / 1e6))
            frames["nodes_mm"].append([(q[7 * k:7 * k + 3] * 1000).tolist() for k in nodes])
        if not (fy and fz):
            frames["max_stress_mpa"] = None
        out[name] = {"type": "nonlinear_beam", "nodes": info["nodes"], "elements": len(els), **frames}
    return out


def _conservative(sysm) -> bool:
    if sysm.motions:
        return False
    if any(b.flex is not None and b.flex.zeta > 0 for b in sysm.bodies):
        return False
    if any(info.get("friction") for info in sysm.joints.values()):
        return False
    for kind, f in sysm.forces:
        if kind in ("bushing", "beam", "field", "clearance", "contact", "gear", "actuator", "nlbeam",
                    "motor", "belt", "chain", "bearing", "cable"):
            return False          # 衬套、梁的阻尼和间隙碰撞耗能；势能也没单独算
        if kind == "rspring" and (f["c"] > 0 or f["pre"]):
            return False
        if kind == "spring" and f["c"] > 0:
            return False
        if kind in ("force", "torque"):
            if any(not fn.expr.constant for fn in f["fn"]):
                return False
            if kind == "force" and any(fn(0.0) for fn in f["fn"]):
                return False          # 恒力也做功，但不进势能：不按能量守恒判
            if kind == "torque" and any(fn(0.0) for fn in f["fn"]):
                return False
    return True


CONTACT_PEAK_GAP = 1.05      # 内部步上的峰值超过输出点上的最大值这么多倍：峰值在输出点之间
MULTI_OVERLAP = 0.0          # 两个接触对的碰撞事件时间上重叠（且共用一个构件）：多点冲击


def _contact_summary(sysm, cont, dt_out):
    """线索第 32、33 条（问渠 CAD 0.5 细则 A3-11、A3-12）：把积分内部步上记到的接触峰值、碰撞事件并进结果；
    峰值在输出点之间、接触时间短于输出间隔时提示；两个以上接触对同时受力（共用构件）时记为多点冲击，提示结果对刚度敏感"""
    scan = getattr(sysm, "contact_scan", None)
    if not scan:
        return []
    out, ev_all = [], []
    fdef = {f["id"]: f for kind, f in sysm.forces if kind == "contact"}
    for cid, c in scan.items():
        if c["cur"] is not None:                       # 算到最后还在接触
            c["events"].append(c["cur"] | {"t_end_s": None})
            c["cur"] = None
        row = cont.get(cid)
        if row is None:
            continue
        sampled = row.get("peak_n") or 0.0
        row["peak_n"] = max(sampled, c["peak_n"])
        row["peak_sampled_n"] = sampled
        row["t_peak_s"] = c["t_peak_s"]
        row["impacts"] = c["events"]
        if c["peak_n"] > CONTACT_PEAK_GAP * max(sampled, 1e-12) and c["peak_n"] > 0:
            short = [e for e in c["events"] if e["t_end_s"] is not None and e["t_end_s"] - e["t_start_s"] < dt_out]
            out.append("接触 {} 的峰值力 {:.4g} N（t ≈ {:.6g} s）在输出点之间，输出点上最大只有 {:.4g} N。已按积分内部步记下峰值、"
                       "每次碰撞的起止时刻和冲量（结果里接触的 impacts）".format(cid, c["peak_n"], c["t_peak_s"], sampled))
            if short:
                out.append(f"接触 {cid} 有 {len(short)} 次碰撞的接触时间短于输出间隔 {dt_out:.3g} s，曲线上看不全")
        f = fdef[cid]
        bodies = {f["ga"].body, f["gb"].body} - {-1}
        ev_all += [(cid, bodies, e) for e in c["events"]]
    seen = set()
    for i, (ca, ba, ea) in enumerate(ev_all):
        for cb, bb, eb in ev_all[i + 1:]:
            if ca == cb or not (ba & bb):
                continue
            ta1 = ea["t_end_s"] if ea["t_end_s"] is not None else math.inf
            tb1 = eb["t_end_s"] if eb["t_end_s"] is not None else math.inf
            if min(ta1, tb1) - max(ea["t_start_s"], eb["t_start_s"]) > MULTI_OVERLAP:
                key = tuple(sorted((ca, cb)))
                if key in seen:
                    continue
                seen.add(key)
                out.append("多点冲击（{}、{}）：t ≈ {:.6g} s 起两个接触对同时受力、共用一个构件。刚体碰撞这时结果由两处接触刚度之比决定，"
                           "对刚度很敏感；接触刚度请按材料和几何（Hertz）给，或把刚度改一改看结论变不变".format(
                               key[0], key[1], max(ea["t_start_s"], eb["t_start_s"])))
    return out


WORK_LIMIT = 1e-3     # 功能平衡的相对误差限（功按输出点用端点修正的梯形公式积分，输出点稀时偏大）


def _work_balance(sysm, rec, hht_alpha=None):
    """《多体动力学》书第 32 章线索第 51 条（问渠 CAD 0.5 细则 A2-8）：有外力、驱动、阻尼时能量核查原来直接判 unknown
    （Andrews 机构有恒力矩和弹簧就不判）。改按动能定理核查：动能的变化 = 外力（含重力、弹簧、阻尼、力元）和驱动做的功
    （理想约束不做功）。功按输出点上的功率 Q·q̇ + Σ 驱动力 × 驱动速度积分（端点修正的梯形公式）。
    运动副摩擦、接触、间隙的力不在 Q 里（另算），有这些时仍判 unknown 并写明原因"""
    from analysis.mbd.dae.expr import Jet

    name = "功能平衡（动能变化 = 外力和驱动做的功）"
    why = []
    if any(info.get("friction") for info in sysm.joints.values()):
        why.append("运动副摩擦")
    if any(c.get("efficiency") is not None and min(c["efficiency"], c["efficiency_back"]) < 1.0
           for c in (getattr(sysm, "couplers", None) or {}).values()):
        why.append("传动比约束的效率损耗")             # ADR-0160：损耗按摩擦加在运动副上，不在 Q 里；原来判“对不上”是误报
    kinds = {kind for kind, _ in sysm.forces}
    for k, txt in (("contact", "接触"), ("clearance", "间隙副"), ("nlbeam", "大变形梁")):
        if k in kinds:
            why.append(txt)
    if any(b.flex is not None for b in sysm.bodies):
        why.append("柔性构件")
    stepwise = len(getattr(rec, "work", None) or []) == len(rec.t)      # ADR-0243：积分器逐步累加了功（HHT）
    if hht_alpha and not stepwise:
        why.append(f"HHT 的数值阻尼（α = {hht_alpha:g}，专门耗掉高频能量）")
    if getattr(getattr(sysm, "ctrl", None), "items", None):
        why.append("控制器")
    if why or len(rec.t) < 2:
        return {"key": "energy_drift", "name": name, "value": None, "limit": WORK_LIMIT, "status": UNKNOWN,
                "note": "有{}，它们做的功没单独算，不判".format("、".join(why)) if why else "输出点太少，不判"}
    T, P = [], []
    for t, q, qd, mot in zip(rec.t, rec.q, rec.qd, rec.motion, strict=True):
        q, qd = np.asarray(q), np.asarray(qd)
        T.append(0.5 * float(qd @ sysm.mass(q) @ qd))
        p = float(sysm.Q(q, qd, t) @ qd)
        for mid, mo in sysm.motions.items():
            p += float(mot.get(mid, 0.0)) * sysm.rows[mo["row"]].fn(Jet(float(t), 1.0, 0.0)).d
        P.append(p)
    T, P, ts = np.array(T), np.array(P), np.array(rec.t, float)
    W = np.concatenate([[0.0], np.cumsum(0.5 * (P[1:] + P[:-1]) * np.diff(ts))])
    if stepwise:
        W = np.asarray(rec.work, float)
    elif len(ts) >= 3 and np.allclose(np.diff(ts), ts[1] - ts[0], rtol=1e-9):
        # 端点修正的梯形公式（误差 −h²/12·(P′(t) − P′(0))，P′ 用二阶差分）：输出点稀时也到 h⁴ 级
        h = float(ts[1] - ts[0])
        dP = np.gradient(P, h, edge_order=2)
        W -= h * h / 12.0 * (dP - dP[0])
    Wabs = np.concatenate([[0.0], np.cumsum(0.5 * (np.abs(P[1:]) + np.abs(P[:-1])) * np.diff(ts))])
    scale = max(float(np.max(np.abs(T))), float(Wabs[-1]), 1e-12)
    err = float(np.max(np.abs(T - T[0] - W))) / scale
    out = {"key": "energy_drift", "name": name, "value": err, "limit": WORK_LIMIT, "status": PASS if err <= WORK_LIMIT else FAIL,
           "work_j": float(W[-1]), "kinetic_change_j": float(T[-1] - T[0]),
           "note": "" if err <= WORK_LIMIT else ("动能变化与做功对不上：积分结果可能不可信；可收紧 rtol、减小最大步长" if stepwise else
                                                  "动能变化与做功对不上：积分结果可能不可信，或输出点太稀（功按输出点积分）；可加密输出点、收紧 rtol")}
    if stepwise:
        out["work_method"] = "按积分步累加"
        if hht_alpha:                                   # HHT 数值耗散掉的能量：做功 − 动能变化（正值 = 被耗掉）
            out["numerical_dissipation_j"] = float(W[-1] - (T[-1] - T[0]))
    return out


def _force_elements(sysm, rec):
    """弹簧、衬套、扭簧作用在 body_j 上的力（地面系，N）和对连接点的力矩（N·m）（线索第 26 条：原来衬套力不输出）。
    做法：只留这一个力元、重力置零，调用同一个 body_wrenches（不另写一份力元公式）"""
    out = {}
    kinds = ("spring", "bushing", "field", "rspring", "force", "torque")        # 0.7.2：外加力 / 力矩也输出（界面画箭头、出曲线）
    items = [(kind, f) for kind, f in sysm.forces if kind in kinds]
    if not items:
        return out
    saved_f, saved_g = sysm.forces, sysm.g
    try:
        sysm.g = np.zeros(3)
        for kind, f in items:
            if kind in ("force", "torque"):
                b, sj = f["body"], f.get("s")
                if b < 0:
                    continue                                          # 加在地面上的力：不动，不输出
            else:
                b = f["j"] if f["j"] >= 0 else f["i"]
                sj = f.get("s_j") if f["j"] >= 0 else f.get("s_i")
            sysm.forces = [(kind, f)]
            Fs, Ts = [], []
            for q, qd, t in zip(rec.q, rec.qd, rec.t, strict=True):
                q, qd = np.asarray(q), np.asarray(qd)
                F, N = sysm.body_wrenches(q, qd, t)
                r = sysm.rp(q, b)[0]
                P = r + A_of(sysm.rp(q, b)[1]) @ np.asarray(sj if sj is not None else np.zeros(3), float)
                Fs.append(F[b].tolist())
                Ts.append((N[b] - np.cross(P - r, F[b])).tolist())
            note = ("作用在这个构件上" if kind in ("force", "torque") else
                    "作用在 body_j 上（body_j 是地面时为 body_i）" if f["j"] >= 0 else "作用在 body_i 上（body_j 是地面）")
            out[f["id"]] = {"type": kind, "on": sysm.bodies[b].name, "force_n": Fs, "torque_n_m": Ts, "note": note}
    finally:
        sysm.forces, sysm.g = saved_f, saved_g
    return out


BEAM_STATIONS = 11


def _fiber(sec):
    """截面到中性轴最远距离（m）：矩形 (c_y, c_z) = (b/2, h/2)；圆、圆管返回半径（合成弯矩用）"""
    if sec["kind"] == "rect":
        return ("rect", sec["b"] / 2000, sec["h"] / 2000)
    return ("round", sec["d"] / 2000, sec["d"] / 2000)


def _beam_results(sysm, rec):
    """梁沿长度的内力和应力（ADR-0221，对标 Adams 3.6 梁应力云图）。
    做法同 _force_elements：只留这一根梁、重力置零，调同一个 body_wrenches 得到梁作用在 j 端零件上的力 F、对 Pⱼ 的力矩 T；
    截面 X 处的内力矩 M(X) = T + (Pⱼ − X) × F，轴力 N = −F·x（拉为正）。分量沿梁坐标系（i 构件系里的 x 沿梁、y、z 截面主轴）。
    应力 σ = |N|/A + |M_y|·c_z/I_y + |M_z|·c_y/I_z（矩形角点）或 |N|/A + √(M_y² + M_z²)·r/I（圆、圆管）"""
    beams = [f for kind, f in sysm.forces if kind == "beam"]
    if not beams:
        return {}
    out = {}
    saved_f, saved_g = sysm.forces, sysm.g
    s_list = np.linspace(0.0, 1.0, BEAM_STATIONS)
    try:
        sysm.g = np.zeros(3)
        for f in beams:
            sysm.forces = [("beam", f)]
            i, j = f["i"], f["j"]
            N, Mb, Mt, sig = [], [], [], []
            fib = _fiber(f["section"]) if f.get("section") else None
            for q, qd, t in zip(rec.q, rec.qd, rec.t, strict=True):
                q, qd = np.asarray(q), np.asarray(qd)
                Fb, Nb = sysm.body_wrenches(q, qd, t)
                Pi = sysm._pv(q, qd, i, f["s_i"])[0]
                Pj = sysm._pv(q, qd, j, f["s_j"])[0]
                b = j if j >= 0 else i
                sign = 1.0 if j >= 0 else -1.0                 # j 是地面：用 i 端零件受的力，反号就是梁给 j 端的（求解器把力加在 Pⱼ）
                r = sysm.rp(q, b)[0]
                F = sign * Fb[b]
                T = sign * (Nb[b] - np.cross(Pj - r, Fb[b]))
                Ai = np.eye(3) if i < 0 else A_of(sysm.rp(q, i)[1])
                B = Ai @ f["Bm"]
                n_row, mb_row, mt_row, s_row = [], [], [], []
                for s in s_list:
                    X = Pi + s * (Pj - Pi)
                    M = T + np.cross(Pj - X, F)
                    nx, my, mz, mx = -float(F @ B[:, 0]), float(M @ B[:, 1]), float(M @ B[:, 2]), float(M @ B[:, 0])
                    n_row.append(nx)
                    mb_row.append(math.hypot(my, mz))
                    mt_row.append(mx)
                    if fib is not None:
                        if fib[0] == "rect":
                            sv = abs(nx) / f["A"] + abs(my) * fib[2] / f["Iy"] + abs(mz) * fib[1] / f["Iz"]
                        else:
                            sv = abs(nx) / f["A"] + math.hypot(my, mz) * fib[1] / f["Iy"]
                        s_row.append(sv / 1e6)
                N.append(n_row)
                Mb.append(mb_row)
                Mt.append(mt_row)
                if fib is not None:
                    sig.append(s_row)
            res = {"stations": s_list.tolist(), "length_mm": float(np.linalg.norm(f["d0"])) * 1000, "axial_n": N,
                   "bending_n_m": Mb, "torsion_n_m": Mt,
                   "note": "沿梁从端点 i（0）到端点 j（1）；轴力拉为正；弯矩是两个截面主轴方向的合成"}
            if fib is not None:
                arr = np.asarray(sig)
                k, m = np.unravel_index(int(np.argmax(arr)), arr.shape)
                res.update({"stress_mpa": sig, "max_stress_mpa": float(arr[k, m]), "max_time_s": float(rec.t[k]),
                            "max_station": float(s_list[m])})
            out[f["id"]] = res
    finally:
        sysm.forces, sysm.g = saved_f, saved_g
    return out


PID_KD_RATIO = 2.0       # K_d·Δt/J 超过它：增益可能按错的单位填了（线索第 45 条）


def _sampling_notes(sysm, dt_out=0.0):
    """采样控制器（ADR-0137，线索第 44 条）：没计延迟的提示；sensor 是同一运动副转角 / 位移的数字 PID，按初始位形的等效惯量
    估 ωₙT_s 与“二阶对象 + 零阶保持 + n 拍延迟 + 执行器滞后”的离散闭环谱半径"""
    from analysis.mbd.dae import control as C

    ctrl = getattr(sysm, "ctrl", None)
    if ctrl is None or not ctrl.any:
        return [], [], []
    msgs, items, div = [], [], []
    no_delay = [it["c"]["id"] for it in ctrl.items] + [d.id for d in ctrl.dpids if not d.delay] + [f.id for f in ctrl.fmus if not f.delay]
    if no_delay:
        msgs.append("控制器 {} 没计计算延迟（连续控制器没有采样，采样控制器 delay_steps = 0）：真实控制器至少晚一拍，"
                    "这里调稳的增益上机可能发散；给 sample_time_s、delay_steps（和执行器滞后 actuator_lag_s）核一下".format("、".join(no_delay)))
    meas = {m["id"]: m for m in getattr(sysm, "measure_defs", [])}
    acts = {f["id"]: f for kind, f in sysm.forces if kind == "actuator"}
    for it_ in ctrl.items:
        # 《多体动力学》书第 44 章线索第 45 条（问渠 CAD 0.5 细则 A2-9）：PID 增益按测量量的单位（N·m/°、N/mm）计，
        # 把 N·m/rad 的增益直接填进去（放大 57.3 倍）连续仿真照样稳、不报错。按“输出间隔当采样周期”估 K_d·T/J，
        # 超过 2 时数字实现必然发散，多半是单位填错
        c = it_["c"]
        ms, a = meas.get(c.get("sensor")), acts.get(c.get("actuator"))
        if not ms or not a or ms["type"] not in ("joint_angle", "joint_displacement") or ms.get("joint") != a["joint"] or dt_out <= 0:
            continue
        J = _joint_inertia(sysm, a)
        if not J or J <= 0:
            continue
        sc = 180 / math.pi if ms["type"] == "joint_angle" else 1000.0
        kd = c.get("kd", 0.0) * sc
        r = kd * dt_out / J
        if r > PID_KD_RATIO:
            u = "N·m/°" if ms["type"] == "joint_angle" else "N/mm"
            msgs.append(f"PID {c['id']} 的增益可能过大：K_d·Δt/J = {r:.3g}（Δt 取输出间隔 {dt_out:.3g} s，等效惯量 {J:.4g}），"
                        f"按这个周期做数字控制必然发散。增益的单位是 {u}（按测量量的单位），"
                        "是不是把 N·m/rad（或 N/m）的增益直接填进来了？")
    for d in ctrl.dpids:
        c = d.c
        ms, a = meas.get(c["sensor"]), acts.get(c["actuator"])
        if not ms or not a or ms["type"] not in ("joint_angle", "joint_displacement") or ms.get("joint") != a["joint"]:
            continue
        J = _joint_inertia(sysm, a)
        if not J or J <= 0:
            continue
        sc = 180 / math.pi if ms["type"] == "joint_angle" else 1000.0      # 增益按对外单位（°、mm）给的，换成 SI
        kp, kd = c["kp"] * sc, c.get("kd", 0.0) * sc
        if kp <= 0:
            continue
        wn = math.sqrt(kp / J)
        lag = float(c.get("actuator_lag_s") or 0.0)
        rho = C.sampled_pd_radius(J, kp, kd, d.h, d.delay, lag)
        it = {"controller": d.id, "sample_time_s": d.h, "delay_steps": d.delay, "actuator_lag_s": lag, "inertia": J,
              "wn_rad_s": wn, "zeta": kd / (2 * math.sqrt(kp * J)), "wn_ts": wn * d.h, "spectral_radius": rho}
        items.append(it)
        if rho >= 1:
            div.append(f"数字 PID {d.id} 按采样和延迟估算闭环会发散：ωₙT_s = {wn * d.h:.3g}（ωₙ = {wn:.4g} rad/s、T_s = {d.h:.3g} s、延迟 {d.delay} 拍），"
                        f"离散闭环谱半径 {rho:.4g} ≥ 1（单关节近似）；减小增益或缩短采样周期")
            msgs.append(div[-1])
    return msgs, items, div


def _joint_inertia(sysm, act):
    """执行器所在运动副在初始位形的等效惯量（kg·m² 或 kg）：加单位广义力前后的相对加速度之差的倒数"""
    try:
        q = sysm.q0()
        keep, _ = S.independent_rows(sysm, q, 0.0)
        rows = S._rows(sysm, keep)
        q = S.assemble(sysm, q, 0.0, rows)
        qd = np.zeros(sysm.n)
        info = sysm.joints[act["joint"]]
        old = dict(getattr(sysm, "act", {}) or {})
        out = []
        for u in (0.0, 1.0):
            sysm.act = {**{k: 0.0 for k in old}, act["id"]: u}
            out.append(S.accel(sysm, q, qd, 0.0, rows)[0])
        sysm.act = old
        _, w, _, v = sysm.joint_kin(q, out[1] - out[0], info)
        a = w if act.get("dof", "rotation") == "rotation" and info["type"] != "translational" else v
        return 1.0 / abs(a) if abs(a) > 1e-300 else None
    except Exception:  # noqa: BLE001 — 只是提示，算不出就不报
        return None


def _fast_spin(sysm, rec, info):
    """能量核查不通过时找高速转动构件：最大角速度最高的构件，且独立坐标重选次数多（≥ 10）"""
    rep = int(info.get("repartitions", 0) or 0)
    if rep < 10:
        return None
    best = None
    for k, b in enumerate(sysm.bodies):
        w = max(2 * float(np.linalg.norm(G_of(q[7 * k + 3:7 * k + 7]) @ qd[7 * k + 3:7 * k + 7]))
                for q, qd in zip(rec.q, rec.qd, strict=True))
        if best is None or w > best["w_rad_s"]:
            best = {"body": b.name, "w_rad_s": w, "repartitions": rep}
    return best


def _thread_notes(sysm) -> list[str]:
    """ADR-0144 第二步：螺旋副的螺纹摩擦——导程角、当量摩擦角、正驱 / 反驱效率与是否自锁；传动比约束的效率（ADR-0160）"""
    out = []
    for jid, info in sysm.joints.items():
        th = (info.get("friction") or {}).get("thread")
        if th:
            lam, rho = th["lam"], th["rho"]
            ef, eb = math.tan(lam) / math.tan(lam + rho), math.tan(lam - rho) / math.tan(lam)
            out.append(f"螺旋副 {jid}：导程角 {math.degrees(lam):.4g}°、当量摩擦角 {math.degrees(rho):.4g}°，正驱效率 {ef:.4g}、"
                       f"反驱效率 {eb:.4g}" + ("——自锁（负载推不动丝杠）" if eb <= 0 else "——不自锁，负载能倒拖"))
    for cid, c in (getattr(sysm, "couplers", None) or {}).items():       # ADR-0160
        if c.get("efficiency") is not None:
            eb = c["efficiency_back"]
            out.append(f"传动比约束 {cid}：正驱效率 {c['efficiency']:.4g}、反驱效率 {eb:.4g}"
                       + ("——自锁（负载倒拖不动）" if eb <= 0 else "——不自锁，负载能倒拖"))
    return out


def _creep_summary(sysm, rec) -> list[str]:
    """ADR-0145（书线索第 30 条）：正则化摩擦在速度为 0 时摩擦也为 0，本该静止的运动副会慢慢蠕滑。
    后一半时间里相对速度一直在静摩擦区（< stiction_speed）却仍在动的，报出蠕滑速度与累计滑移，并说明蠕滑公式"""
    out = []
    if not rec.q or len(rec.q) < 4:
        return out
    half = len(rec.q) // 2
    for jid, info in sysm.joints.items():
        fr = info.get("friction")
        if not fr or fr.get("law") == "stick_slip":
            continue
        rot = info["type"] == "revolute"
        ks = [sysm.joint_kin(np.asarray(q), np.asarray(qd), info) for q, qd in zip(rec.q, rec.qd, strict=True)]
        vel = np.array([k[1] if rot else k[3] for k in ks])
        pos = np.array([k[0] if rot else k[2] for k in ks])
        late = np.abs(vel[half:])
        if late.max() >= fr["vs"] or late.max() < 1e-3 * fr["vs"]:
            continue
        sc, u = (180 / math.pi, "°") if rot else (1000.0, "mm")
        out.append(f"运动副 {jid} 在静摩擦区里蠕滑：后一半时间相对速度 {np.mean(late) * sc:.3g} {u}/s（静摩擦过渡速度 {fr['vs'] * sc:.3g} {u}/s），"
                   f"全程累计滑移 {abs(pos[-1] - pos[0]) * sc:.3g} {u}。正则化摩擦在速度为 0 时摩擦为 0，蠕滑速度约为"
                   f"“把静摩擦要承担的力按 μ 随速度线性升到 μs 反推出的速度”，不能真正静止；要静止请用 friction.law = stick_slip（ADR-0145）")
    return out


STAGE_KEYS = ("bodies", "joints", "motions", "requests", "measures", "contacts", "energy", "force_elements", "couplers",
              "actuators")


def _run_stages(model, base_dir=None, partial_on_error=False):
    """多段仿真脚本（ADR-0220，对标 Adams 仿真脚本）：按 analysis.stages 依次算，每段接着上一段的状态；结果按时间接起来"""
    import copy

    from analysis.mbd.study import StudyError, _pointer_set

    an = model["analysis"]
    stages = an["stages"]
    cur = copy.deepcopy(model)
    off, t, state, data, msgs, spans = set(), 0.0, None, None, [], []
    base = {k: v for k, v in an.items() if k not in ("type", "stages", "end_time_s", "output_steps")}
    total = float(max((st.get("end_time_s", 0.0) for st in stages), default=1.0)) or 1.0
    for k, st in enumerate(stages):
        for item in st.get("set") or []:
            try:
                _pointer_set(cur, item["path"], float(item["value"]))
            except (StudyError, KeyError, IndexError, ValueError, TypeError) as exc:
                raise M.ModelError(f"第 {k + 1} 段：改不了 {item['path']}（{exc}）") from None
        ids = {m_["id"] for m_ in cur.get("motions") or []}
        bad = [x for x in st.get("deactivate") or [] if x not in ids]
        if bad:
            raise M.ModelError(f"第 {k + 1} 段：要停用的驱动不存在：{'、'.join(bad)}")
        off |= set(st.get("deactivate") or [])
        m = copy.deepcopy(cur)
        m["motions"] = [x for x in m.get("motions") or [] if x["id"] not in off]
        typ = st["type"]
        if typ != "static":
            end = float(st["end_time_s"])
            if end <= t:
                raise M.ModelError(f"第 {k + 1} 段：结束时刻 {end:g} s 要比上一段（{t:g} s）晚")
            n = int(st.get("output_steps") or max(1, round(int(an.get("output_steps", 100)) * (end - t) / total)))
            m["analysis"] = {**base, "type": typ, "end_time_s": end - t, "output_steps": n}
        else:
            m["analysis"] = {**base, "type": "static"}
        try:
            d, ms = run_model(m, base_dir, partial_on_error, _start=state if state is not None else (None, None, 0.0))
        except S.SolveError as exc:
            raise _more(exc, f"（多段脚本第 {k + 1} 段，{typ}，从 t = {t:g} s 起）") from None
        fin = d.pop("_final", None)
        i0 = 0 if data is None else len(data["times_s"])
        data = d if data is None else _join(data, d)
        spans.append({"stage": k + 1, "type": typ, "t_start_s": t, "t_end_s": float(data["times_s"][-1]),
                      "first_point": i0, "points": len(data["times_s"]) - i0,
                      "deactivated": sorted(off), "set": st.get("set") or []})
        msgs += [f"第 {k + 1} 段（{typ}）：{x}" for x in ms]
        if fin is None:
            break
        q, qd, t = fin
        state = (q, qd, t)
        if d.get("problems") or (d.get("verification") and any(v.get("key") == "completed" for v in d["verification"])):
            msgs.append(f"第 {k + 1} 段没算完，后面的段不算了")
            break
    data["analysis"] = "stages"
    data["stages"] = spans
    msgs.insert(0, "多段仿真脚本（ADR-0220）：{} 段，{}".format(len(spans), "；".join(
        f"{sp['stage']} {sp['type']} {sp['t_start_s']:g}–{sp['t_end_s']:g} s" for sp in spans)))
    return data, msgs


def _join(a, b):
    """前段结果 a 接上后段 b：时间序列接起来（b 的第一个点与 a 的最后一点同一时刻，去掉）；后段没有的（停用的驱动）补 NaN"""
    na, nb = len(a["times_s"]), len(b["times_s"])
    skip = 1 if nb and na and abs(b["times_s"][0] - a["times_s"][-1]) < 1e-12 else 0
    out = dict(a)
    out["times_s"] = list(a["times_s"]) + list(b["times_s"][skip:])
    for key in STAGE_KEYS:
        if key in a or key in b:
            out[key] = _join_node(a.get(key), b.get(key), na, nb, skip)
    out["verification"] = list(a.get("verification") or []) + [
        {**v, "name": f"{v['name']}（后段）"} for v in b.get("verification") or []]
    for k in ("problems", "solver"):
        if b.get(k):
            out[k] = b[k]
    return out


def _nan_like(x):
    if isinstance(x, list):
        return [_nan_like(v) for v in x]
    return float("nan")


def _join_node(a, b, na, nb, skip):
    if isinstance(a, dict) or isinstance(b, dict):
        a, b = a or {}, b or {}
        return {k: _join_node(a.get(k), b.get(k), na, nb, skip) for k in list(a) + [k for k in b if k not in a]}
    if isinstance(a, list) and len(a) == na and na:
        if isinstance(b, list) and len(b) == nb:
            return list(a) + list(b[skip:])
        return list(a) + [_nan_like(a[-1])] * (nb - skip)
    if a is None and isinstance(b, list) and len(b) == nb and nb:
        return [_nan_like(b[0])] * na + list(b[skip:])
    return a if a is not None else b


def run_model(model: dict, base_dir=None, partial_on_error=False, _start=None):
    """partial_on_error（0.7.6 第十节 2.6）：动力学中途失败时不抛异常，已算好的部分照常出结果，
    data["problems"] 写明出错时刻和涉及的运动副（界面用它在模型上指出、动画停到出错时刻）。
    _start = (q, qd, t)：多段脚本（ADR-0220）里接着上一段的状态算，end_time_s 是这一段的时长；结果里带 _final"""
    if model["analysis"]["type"] == "stages":
        return _run_stages(model, base_dir, partial_on_error)
    sysm = M.build(model, base_dir)
    an = model["analysis"]
    typ = an["type"]
    q_s, qd_s, t_s = _start if _start is not None else (None, None, 0.0)
    steps = int(an.get("output_steps", 100))
    t_end = float(an.get("end_time_s", 1.0))
    from analysis.mbd.dae import advise

    adv_msgs = []
    if an.get("integrator"):
        method = an["integrator"]
        rtol, atol = float(an.get("rtol", 1e-8)), float(an.get("atol", 1e-10))
        fs = advise.fast_spin(model) if typ in advise.DYNAMIC else None
        if fs and method == "HHT":
            # 线索第 3 条（问渠 CAD 0.5 细则 A2-6）：HHT（缺省 rtol 1e-6）对高速转动误差大，tilt30 轴向误差 0.36 rad
            adv_msgs.append("{}是 {:.4g} rad/s，每个输出间隔转 {:.3g} rad：高速转动用 HHT 误差大、能量漂移大；"
                            "建议改用 DOP853、rtol 1e-10，输出点加到 {} 个以上".format(
                                fs["what"], fs["w_rad_s"], fs["per_step_rad"], fs["steps_needed"]))
        elif fs:
            adv_msgs.append("{}是 {:.4g} rad/s，每个输出间隔转 {:.3g} rad：高速转动，建议输出点加到 {} 个以上、rtol 收紧到 1e-10".format(
                fs["what"], fs["w_rad_s"], fs["per_step_rad"], fs["steps_needed"]))
    else:
        # 线索第 50 条（问渠 CAD 0.5 细则 A2-7）：直接调 run_model 不写积分器时原来一律 DOP853，
        # 大变形梁算例十几分钟算不完；现在与界面一样按模型选，并说明选了什么、为什么
        sug = advise.suggest(model)
        method = sug.get("integrator", "DOP853")
        rtol = float(an.get("rtol", sug.get("rtol", 1e-8)))
        atol = float(an.get("atol", sug.get("atol", 1e-10)))
        if sug and (method != "DOP853" or rtol != 1e-8):      # 和原来的缺省一样（DOP853、1e-8）就不啰嗦
            adv_msgs.append("模型没写积分器，按模型选了 {}（rtol {:.0e}）：{}".format(method, rtol, sug["reason"]))
    stick = [jid for jid, info in sysm.joints.items() if (info.get("friction") or {}).get("law") == "stick_slip"]
    locks = [cid for cid, c in (getattr(sysm, "couplers", None) or {}).items()
             if c.get("efficiency") is not None and c["efficiency_back"] <= 0]          # ADR-0160：自锁要能真正静止
    if (stick or locks) and method == "HHT" and typ in advise.DYNAMIC:
        what = (f"运动副 {'、'.join(stick)} 用了 stick_slip 摩擦律" if stick else "") + \
               ("，" if stick and locks else "") + (f"传动比约束 {'、'.join(locks)} 反驱自锁" if locks else "")
        if an.get("integrator"):
            raise M.ModelError(f"{what}（ADR-0145、0160），HHT 积分器还不支持，请改用 DOP853 或 Radau")
        method = "DOP853"                   # 自动选的 HHT 换成 DOP853，并说明
        adv_msgs.append(f"{what}，HHT 还不支持，改用 DOP853")
    if method == "HHT":                     # ADR-0098：二阶隐式，缺省容差放宽到它的精度档
        from analysis.mbd.dae import hht

        if an.get("integrator"):
            rtol, atol = float(an.get("rtol", 1e-6)), float(an.get("atol", 1e-9))

        def dyn(sysm_, t_end_, steps_, **kw):
            kw.pop("method")
            return hht.dynamic(sysm_, t_end_, steps_, alpha=float(an.get("hht_alpha", -0.1)),
                               max_step=an.get("max_step_s"), **kw)
    else:
        def dyn(sysm_, t_end_, steps_, **kw):
            # 保守系统（没有阻尼、摩擦、接触、随速度变的力）物理上没有衰减模态：线性化看到的“快衰减”是近奇异位形的
            # 数值假象，不自动换隐式积分器（IFToMM 曲柄滑块基准题查出：过死点时误判换 Radau，能量差 2.7 J）
            return S.dynamic(sysm_, t_end_, steps_, auto_stiff=not an.get("integrator") and not _conservative(sysm_),
                             max_step=an.get("max_step_s"), **kw)
    hint = _axis_hint(model)
    try:
        S.check_structure(sysm, sysm.q0() if q_s is None else q_s, t_s)   # 问渠 CAD 0.3.6 细则 C3：锁死在分析入口报出来
    except S.SolveError as exc:
        if hint:
            raise _more(exc, hint) from None
        raise
    messages = ([hint] if hint else []) + adv_msgs + list(getattr(sysm, "build_notes", []))
    messages += _thread_notes(sysm)
    stab = None
    samp_msgs, samp_items, samp_div = _sampling_notes(sysm, t_end / max(steps, 1)) if typ in ("dynamic", "static_then_dynamic") else ([], [], [])
    messages += samp_msgs
    if typ == "kinematic":
        try:
            if t_s > 0:
                raise M.ModelError("多段脚本里运动学段只能放在第一段（ADR-0220）：运动学从 t = 0 的装配位置按驱动函数算")
            rec, info = S.kinematic(sysm, t_end, steps, branch=an.get("dead_point", "continue"))   # ADR-0130
        except S.SolveError as exc:
            if hint:
                raise _more(exc, hint) from None
            raise
    elif typ == "static":
        rec, info = S.static(sysm, t=t_s, q=q_s, load_steps=int(an.get("load_steps", 1)))
        stab = _stability(sysm, rec.q[-1], rec.t[-1])
    elif typ == "dynamic":
        try:
            rec, info = dyn(sysm, t_end, steps, method=method, rtol=rtol, atol=atol, q=q_s, qd=qd_s, t0=t_s)
        except S.SolveError as exc:
            if partial_on_error and exc.partial is not None:
                rec, info = exc.partial
            else:
                div = samp_div
                if div:
                    raise _more(exc, div[0]) from None
                raise
    elif typ in ("linear", "static_then_linear"):
        return _run_linear(model, sysm, typ)
    else:  # static_then_dynamic
        st, info0 = S.static(sysm, load_steps=int(an.get("load_steps", 1)))
        messages.append("先做静平衡（残差 {:.2g}），从平衡位置开始动力学".format(info0["residual"]))
        stab = _stability(sysm, st.q[0], 0.0)
        if stab["status"] == FAIL:
            messages.append("注意：静平衡找到的是不稳定平衡，动力学从这里出发会长时间“静止”（舍入误差要很久才放大），"
                            "看起来像稳定，其实一碰就倒。给一点初始扰动或改用稳定的平衡位置")
        rec, info = dyn(sysm, t_end, steps, method=method, rtol=rtol, atol=atol, q=st.q[0], qd=np.zeros(sysm.n))
    sw = info.get("stiff_switch")
    if sw:
        messages.append("t = {:.4g} s 起积分器自动从 {} 换成隐式 Radau：系统里有很快的衰减（时间常数约 {:.3g} s，远小于输出间隔，"
                        "如陡的电机特性、大阻尼），显式积分器要极小步长才稳（同 Adams 缺省用隐式积分器）".format(sw["t_s"], method, sw["tau_s"]))
        method = f"{method}→Radau"
    const_damp = [f["id"] for kind, f in sysm.forces if kind == "contact" and "rest" not in f]
    if const_damp and typ in ("dynamic", "static_then_dynamic"):
        # ADR-0130（线索第 31 条）：常值阻尼的实际恢复系数随碰撞速度、质量变（0.01 m/s 时近 1，10 m/s 时 0.84）
        messages.append("接触对 {} 没给恢复系数 restitution，按常值阻尼算：实际恢复系数随碰撞速度、质量变，"
                        "低速碰撞几乎不耗能、落下的零件可能停不住；知道恢复系数就给 restitution".format("、".join(const_damp)))
    no_len = [jid for jid, j in sysm.joints.items()
              if j.get("friction") and j["type"] == "translational" and not j["friction"].get("L")]
    if no_len:
        # ADR-0135（线索第 28 条）：不给导轨长度时摩擦只按横向反力，偏心推（抽屉效应）、曲柄滑块的力矩会少算
        messages.append("移动副 {} 的摩擦没给导轨长度 guide_length_mm，没计反力矩引起的两端接触（抽屉效应），"
                        "偏心受力时摩擦和驱动力会少算；知道导轨（滑块）接触长度就给 guide_length_mm".format("、".join(no_len)))
    const_g = [f["id"] for kind, f in sysm.forces if kind == "gear" and "k1" not in f]
    if const_g:
        # ADR-0138（线索第 34 条）：常值啮合刚度没有单 / 双齿交替
        messages.append("齿轮啮合 {} 用常值刚度：没有单 / 双齿交替，算不出啮合激励和传动误差波动（齿轮箱振动、噪声、拍齿）；"
                        "知道单齿刚度就给 single_tooth_stiffness_n_per_mm".format("、".join(const_g)))
    messages += _drive_continuity(sysm, t_end)
    tb = info.get("time_breaks") or []
    if tb:
        messages.append("按时间函数（STEP、STEP5、HAVSIN）的过渡点分段积分，必经时刻 {} 个：{}".format(
            len(tb), "、".join(f"{x:.6g} s" for x in tb[:12]) + ("……" if len(tb) > 12 else "")))
    if info.get("stopped"):
        messages.append(info["stopped"]["message"])
    if info.get("coarse_step_deg"):
        messages.append("一个输出步里驱动最多转了约 {}°（超过 {}°）：步长相对转速太大，相邻两点之间的运动没算到，"
                        "曲线会失真、可能误报死点；请加密输出点（output_steps），或检查转速、减速比是否写反".format(
                            f"{info['coarse_step_deg']:.0f}", f"{S.KIN_STEP_DEG:.0f}"))
    if typ == "kinematic" and info.get("dead_points"):
        dp = info["dead_points"]
        messages.append("经过死点 {} 次（雅可比奇异；缺省让原动件推着越过死点继续往前走）：{}".format(
            len(dp), "；".join(_dead_txt(x) for x in dp[:12]) + ("……" if len(dp) > 12 else "")))
    if typ == "kinematic" and info.get("on_dead_samples"):
        # 线索第 15 条（问渠 CAD 0.5）：采样点正好落在死点上，那一刻速度由运动副定不了
        od = info["on_dead_samples"]
        messages.append("有 {} 个输出时刻正好落在死点上（{}）：那一刻速度由运动副定不了，按前后两点的中心差分给出；"
                        "原动件经过死点时从动件速度方向会突变，逆动力学的驱动力会出现与步长有关的尖峰".format(
                            len(od), "、".join(f"{x:.6g} s" for x in od[:12]) + ("……" if len(od) > 12 else "")))
    if typ == "kinematic" and info.get("near_limit"):
        # 线索第 15 条（问渠 CAD 0.5）：推向极限位置时从动件速度按 Δt^(−1/2) 放大，原来没有提示
        nl = info["near_limit"]
        tl = nl["t_limit_s"]
        messages.append("接近极限位置：算到 t = {} s 时雅可比最小奇异值只有最大值的 {}，还在按平方根趋零（不是死点）{}。"
                        "从动件速度、加速度会急剧放大，再往前机构走不下去；请检查驱动行程是否超出机构的运动范围".format(
                            f"{nl['t_s']:.6g}", f"{nl['sigma_rel']:.2g}",
                            "" if tl is None else f"，按趋势约 t = {tl:.6g} s 到极限位置"))
    messages += getattr(sysm, "init_velocity_notes", [])
    if info.get("redundant"):
        messages.append("删掉了 {} 条冗余约束（反力里这些方向的分量不唯一，标为不完整）：{}".format(
            len(info["redundant"]), "、".join(info["redundant"])))
    nr = getattr(sysm, "near_redundant", None)
    if nr:
        messages.append("运动副近冗余：{} 这组约束的奇异值只有最大值的 {:.2g}（制造误差级），按冗余处理；"
                        "被删约束在运动中实际拉开多少，见“约束残差（全部约束）”核查".format("、".join(nr["joints"]), nr["sigma_rel"]))
    bodies, joints, motions, reqs, energy, meas, cont = _series(rec, sysm)
    messages += _contact_summary(sysm, cont, t_end / max(steps, 1))
    messages += _creep_summary(sysm, rec)


    if joints and rec.q:
        filled = _initial_joint_speeds(sysm, np.asarray(rec.q[0]), np.asarray(rec.qd[0]), joints)
        if filled:
            # 线索第 62 条（问渠 CAD 0.5 细则 A1-3）：没写的运动副初速度由程序补成与约束相容的值，原来不说，
            # 别的软件（MJCF 关键帧没写的 qvel 为 0）读同一模型会得到不同的初始状态
            messages.append("没写初速度的运动副，初速度按与运动副、给定初速度相容并且动能最小补全（不是 0）：{}。"
                            "每个运动副 t = 0 的初速度见结果里运动副的 initial_speed；导出到别的软件时请把这些值显式写上".format(
                                "、".join(f"{j} {v:+.4g}{u}" for j, v, u in filled)))
    stress = None
    if joints and rec.q:
        # 线索第 26 条：“完整”按全部约束的左零空间判每个运动副的反力是否唯一，报自平衡力系
        uniq, stress = S.self_stress(sysm, np.asarray(rec.q[0]), float(rec.t[0]))
        for jid, ok in uniq.items():
            joints[jid]["complete"] = bool(ok)
        bad = [jid for jid, ok in uniq.items() if not ok]
        if bad:
            messages.append("这些运动副的反力不唯一（有 {} 组自平衡力系可以叠加上去，取决于装配误差和刚度，刚体模型定不了）：{}。"
                            "要可信的反力，把冗余的连接写成衬套并给刚度、装配公差".format(len(stress), "、".join(bad)))
            ind = S.indeterminate(sysm, np.asarray(rec.q[0]), float(rec.t[0]))
            for jid, dirs in ind["joints"].items():
                joints[jid]["indeterminate"] = dirs
            messages += _indeterminate_txt(sysm, ind, info.get("redundant", []))
    fe = _force_elements(sysm, rec)
    beams = _beam_results(sysm, rec)
    for bid, b in beams.items():
        if "max_stress_mpa" in b:
            messages.append("梁 {} 最大正应力 {:.4g} MPa（t = {:.4g} s，离端点 i {:.4g} mm）".format(
                bid, b["max_stress_mpa"], b["max_time_s"], b["max_station"] * b["length_mm"]))
    rigid_pairs = {frozenset((j["i"], j["j"])) for j in sysm.joints.values()}
    both = [f["id"] for kind, f in sysm.forces if kind in ("bushing", "beam", "field") and frozenset((f["i"], f["j"])) in rigid_pairs]
    if both:
        messages.append("衬套 / 梁 {} 与刚性运动副连在同样两个构件之间：刚性副方向上的载荷几乎全被刚性副吸走，衬套力很小；"
                        "要分配载荷就把这里的刚性副也写成衬套".format("、".join(both)))
    asym = [f["id"] for kind, f in sysm.forces if kind == "field" and f["asym"]]
    if asym:
        messages.append("场力 {} 的刚度矩阵不对称：力会做功，能量不守恒（ADR-0221）；"
                        "除非有意（例如有限元缩减出的非保守连接），一般应写成对称".format("、".join(asym)))
    flex = bodies.pop("_flex")
    act = bodies.pop("_act", {})
    mach = bodies.pop("_mach", {})
    resid = max(rec.resid) if rec.resid else 0.0
    mag = _magnitude_check(model)
    verification = [{"key": "constraint_residual", "name": "约束残差（全部约束，含删掉的冗余约束）", "value": resid,
                     "limit": RESID_LIMIT_M, "status": PASS if resid <= RESID_LIMIT_M else FAIL}]
    verification.append({"key": "magnitude", "name": "量级检查（重力、长度单位、铰点位置、惯量）", "value": None, "count": len(mag),
                         "status": UNKNOWN if mag else PASS,
                         "note": "量级可疑，见消息；确认模型没写错之前结果不判" if mag else ""})
    messages += mag
    hht_alpha = float(an.get("hht_alpha", -0.1)) if method == "HHT" else None
    if typ in ("dynamic", "static_then_dynamic"):
        if _conservative(sysm):
            tot = [k + p for k, p in zip(energy["kinetic_j"], energy["potential_j"], strict=True)]
            scale = max(max(abs(x) for x in energy["kinetic_j"]), abs(tot[0]), 1e-12)
            drift = max(abs(x - tot[0]) for x in tot) / scale
            # 能量核查限值随积分器精度档（线索第 10 条）：HHT 每步把速度投影回约束，α = 0 时漂移停在 2e-6–5e-6，与 rtol 无关
            lim = max(HHT_ENERGY_LIMIT, 10 * rtol) if hht_alpha is not None else ENERGY_LIMIT
            verification.append({"key": "energy_drift", "name": "能量守恒（无驱动、无阻尼、无外力时的相对漂移）", "value": drift,
                                 "limit": lim, "status": PASS if drift <= lim else FAIL})
            if drift > lim:            # 线索第 16 条：能量核查不通过时原来结果仍标“完成”，看不出不可信
                messages.append(f"能量核查不通过：守恒系统的总能量相对漂移 {drift:.3g}（限值 {lim:.0e}），积分结果不可信。"
                                "请收紧 rtol、增加输出步数，或检查高速转动、很硬的力元")
                fast = _fast_spin(sysm, rec, info)
                if fast:
                    # 线索第 2 条（ADR-0139）：高速转动构件每转半弧度重选一次独立坐标，重选处会引入跳变
                    messages.append(f"原因多半是高速转动构件 {fast['body']}（最大 {fast['w_rad_s']:.4g} rad/s）：积分每转 0.5 rad 重选一次"
                                    f"独立坐标，这次重选了 {fast['repartitions']} 次，重选处的误差会累积成章动、能量漂移。"
                                    "把 rtol 收紧到 1e-10 以下、增加输出步数，或改用 HHT（hht_alpha = 0）")
        else:
            verification.append(_work_balance(sysm, rec, hht_alpha))
    if typ in ("dynamic", "static_then_dynamic"):
        _spin_stiffening(model, sysm, rec, messages)
        _flex_residual(sysm, rec, flex, messages)
    if info.get("stopped"):                         # 线索第 14、75 条：没算完要标出来
        verification.append({"key": "completed", "name": "分析算完了要求的时间", "value": info["stopped"]["t_s"],
                             "limit": float(an.get("end_time_s", 1.0)), "status": FAIL})
    fl = _friction_check(sysm, messages)
    if fl is not None:
        verification.append(fl)
    dof_g = M.grubler(sysm)
    # 问渠 CAD 0.3.6 细则 C3：原来比的是“秩算自由度”和“Grübler + 冗余数”，冗余数 = 约束数 − 秩，两边按定义恒等，永远通过。
    # 改成比两个独立算出的数：起始位形和结束位形上只看运动副的结构自由度——相同说明冗余是结构上的；不同说明碰上了奇异位形
    s0 = S.structural(sysm, sysm.q0(), 0.0)
    s1 = S.structural(sysm, np.asarray(rec.q[-1]), float(rec.t[-1])) if len(rec.t) > 1 else s0
    verification.append({"key": "dof", "name": "结构自由度（只看运动副的秩，起始与结束位形各算一次）", "value": s0["dof"],
                         "end_value": s1["dof"], "grubler": dof_g + len(sysm.motions), "drives": len(sysm.motions),
                         "redundant": len(info.get("redundant", [])),
                         "status": PASS if s0["dof"] == s1["dof"] else UNKNOWN,
                         "note": "两个位形的结构自由度相同时通过（冗余是结构上的）；不同说明运动中经过奇异位形，请检查模型。"
                                 "Grübler 数只作参考（有冗余约束时它偏小）"})
    data = {"model": model["name"], "analysis": typ, "dof": info["dof"], "redundant_constraints": info.get("redundant", []),
            "times_s": rec.t, "bodies": bodies, "joints": joints, "motions": motions, "requests": reqs, "measures": meas,
            "contacts": cont, "machinery": mach, "flex": flex, "actuators": act, "energy": energy, "couplers": _coupler_series(rec, sysm),
            "force_elements": fe, "beams": beams, "self_stress": stress or [],
            "verification": verification,
            "solver": {k: info[k] for k in ("rhs", "segments", "repartitions", "steps", "rejected", "jacobians", "newton",
                                                       "newton_fail", "error_fail", "h_min", "h_max", "max_step_s")
                       if k in info} | {"integrator": method, "rtol": rtol,
                                                                                               "atol": atol}}
    if samp_items:
        data["control_sampling"] = samp_items
    if typ == "kinematic" and info.get("sigma_rel"):
        data["jacobian_sigma_rel"] = info["sigma_rel"]     # 线索第 15 条：每个输出时刻雅可比最小 / 最大奇异值
    if stab is not None:
        verification.append(stab)
        if stab["status"] == FAIL:
            messages.append("静平衡不稳定：平衡位置有 {} 个特征值实部为正（最大 {:.3g} 1/s），一碰就会离开；"
                            "这是结论，不是计算错误。要找稳定平衡可换初始位置，或用 static_then_dynamic 加扰动和阻尼".format(
                                stab["value"], stab["max_real"]))
    probs = _problems(info, typ)
    if probs:
        data["problems"] = probs
    if _start is not None and rec.q:
        data["_final"] = (np.asarray(rec.q[-1]), np.asarray(rec.qd[-1]) if typ != "static" else None, float(rec.t[-1]))
    return data, messages


def _more(exc, text):
    """在错误信息后面补一句说明，涉及的运动副、时刻和已算好的部分照带（0.7.6 第十节 2.6）"""
    w = getattr(exc, "where", None) or {}
    err = S.SolveError(f"{exc}。{text}", joints=w.get("joints") or (), bodies=w.get("bodies") or (), t_s=w.get("t_s"))
    err.partial = getattr(exc, "partial", None)
    return err


def _problems(info, typ) -> list[dict]:
    """在模型上能指出来的问题（0.7.6 第十节 2.6，对标 Adams 2.6）：中途失败（时刻、涉及的运动副）、经过死点。
    每条 {"level", "text", "joints", "bodies", "t_s"}，界面列出、点一条选中运动副并把动画停到这一时刻"""
    out = []
    st = info.get("stopped") or {}
    if st.get("failed"):
        w = st.get("where") or {}
        out.append({"level": "error", "text": st["message"], "joints": list(w.get("joints") or []),
                    "bodies": list(w.get("bodies") or []), "t_s": float(w.get("t_s", st["t_s"]) or st["t_s"])})
    if typ == "kinematic":
        for dp in info.get("dead_points") or []:
            out.append({"level": "warning", "text": f"经过死点：{_dead_txt(dp)}",
                        "joints": list(dp.get("joints") or []), "bodies": [], "t_s": float(dp["t_s"])})
    return out


SPIN_RATIO = 0.3     # 转速 / 第一阶弯曲频率超过它，几何刚化（离心刚化）不能忽略


def _spin_stiffening(model, sysm, rec, messages):
    """《多体动力学》书第 26 章线索第 49 条（问渠 CAD 0.3.8 细则）：模态柔性梁（flex.type = beam）不计几何刚化，
    Kane 旋转梁升速到 2、4 rad/s 时梢部变形偏大 3.0 %、12.3 %，不提示。大变形梁（nonlinear_beam）同工况差 0.5 % 以内。
    转速与悬臂第一阶弯曲频率 1.875²·√(EI/ρAL⁴) 之比超过 SPIN_RATIO 时提示改用 nonlinear_beam"""
    for b in model.get("bodies", []):
        f = b.get("flex") or {}
        if f.get("type") != "beam" or b["id"] not in sysm.names:
            continue
        L = float(np.linalg.norm(np.subtract(f["to_mm"], f["from_mm"]))) / 1000
        EI = f["youngs_modulus_mpa"] * 1e6 * min(f["iyy_mm4"], f["izz_mm4"]) * 1e-12
        rhoA = f["density_kg_m3"] * f["area_mm2"] * 1e-6
        w1 = 1.875104 ** 2 * math.sqrt(EI / (rhoA * L ** 4))
        k = sysm.names[b["id"]]
        # 转速：根部转动副有转角驱动时取驱动的转速（离心场由轮毂转速定）；没有驱动才看浮动坐标系的角速度
        # （它随振动来回甩，比轮毂转速大得多，书里 0.5 rad/s 的轮毂量出 0.9 rad/s）
        hubs = {jid for jid, info in sysm.joints.items() if info["type"] == "revolute" and k in (info["i"], info["j"])}
        drives = [sysm.rows[mo["row"]].fn for mo in sysm.motions.values() if mo["joint"] in hubs and mo["dof"] == "rotation"]
        w, h = 0.0, 1e-6
        for t, q, qd in zip(rec.t, rec.q, rec.qd, strict=True):
            if drives:
                w = max(w, *(abs(fn(t + h) - fn(t - h)) / (2 * h) for fn in drives))
            else:
                p, pd = np.asarray(q)[7 * k + 3:7 * k + 7], np.asarray(qd)[7 * k + 3:7 * k + 7]
                w = max(w, float(np.linalg.norm(2 * E_of(p) @ pd)))
        if w1 > 0 and w / w1 > SPIN_RATIO:
            messages.append("柔性梁“{}”转得快：最大角速度 {:.3g} rad/s，是它悬臂第一阶弯曲频率 {:.3g} rad/s 的 {:.2f} 倍"
                            "（超过 {}）。模态柔性梁（beam）不计几何刚化（离心力使梁变硬），变形会算大、频率会算低；"
                            "请改用大变形梁 nonlinear_beam".format(b["id"], w, w1, w / w1, SPIN_RATIO))


RESIDUAL_SHARE = 0.05   # 无阻尼柔性零件末段固有频率附近的振动占应力（或弹性变形）超过它就提示（ADR-0250）


def _fit_amp(t, y, f):
    """y 用 [1, t, cos 2πft, sin 2πft] 最小二乘拟合，返回正弦振幅"""
    w = 2 * math.pi * f * (t - t[0])
    A = np.column_stack([np.ones_like(t), t - t.mean(), np.cos(w), np.sin(w)])
    c = np.linalg.lstsq(A, y, rcond=None)[0]
    return float(math.hypot(c[2], c[3]))


def _drive_speeds_hz(sysm, t):
    """终点时刻各转角驱动的转速（Hz），用来判断固有频率是否接近驱动转速的整数倍（共振）"""
    out, h = [], 1e-6
    for mo in sysm.motions.values():
        if mo.get("dof") == "rotation":
            fn = sysm.rows[mo["row"]].fn
            w = abs(fn(t + h) - fn(t - h)) / (2 * h)
            if w > 0:
                out.append(w / (2 * math.pi))
    return out


def _flex_residual(sysm, rec, flex, messages):
    """细则-0.7.6 第十七节（ADR-0250）：柔性零件模态阻尼比全为 0 时，起动、变速激起的弹性振动永不衰减，接近共振的强迫振动
    也没有阻尼限制，稳速段应力里一直混着它们（平缝机柔性上轴：5000 r/min 的两倍转频 166.7 Hz 紧挨整机固有频率 165.8 Hz）。
    在终点状态线性化求整机（含约束、驱动、转动）的固有频率——柔性零件自己的模态频率是自由–自由的，装上约束后振动频率不是它们。
    取最后 1/4 时段的最大 von Mises 应力（没有应力振型时用弹性变形 √(ηᵀKη)），对每个能看清（末段至少 3 个周期、采样够密）的
    固有频率在 ±5 % 内扫频拟合正弦（固有频率随机构位形变），振幅最大的那个超过平均值的 RESIDUAL_SHARE 就提示。
    只提示不判；阻尼比不替用户填"""
    t_all = np.asarray(rec.t, float)
    cand = [bd for bd in sysm.bodies if bd.flex is not None and bd.name in flex and "eta" in flex[bd.name]
            and not np.any(np.asarray(bd.flex.zeta) != 0)]
    if not cand or len(t_all) < 16:
        return
    late = t_all >= t_all[0] + 0.75 * (t_all[-1] - t_all[0])
    t = t_all[late]
    Tw = float(t[-1] - t[0])
    if len(t) < 16 or Tw <= 0:
        return
    fs = (len(t) - 1) / Tw
    from analysis.mbd.dae import linear as L
    try:
        lin = L.linearize(sysm, np.asarray(rec.q[-1], float), np.asarray(rec.qd[-1], float), float(t_all[-1]))[0]
    except Exception:              # noqa: BLE001 —— 线性化不成（奇异位形等）就不查，不影响结果
        return
    freqs = sorted({round(m["damped_frequency_hz"], 9) for m in lin["modes"]
                    if m["oscillatory"] and not m["rigid_body"] and 3.0 / Tw <= m["damped_frequency_hz"] <= fs / 2.5})
    if not freqs:
        return
    drives = _drive_speeds_hz(sysm, float(t_all[-1]))
    for bd in cand:
        fx = bd.flex
        st = flex[bd.name].get("stress")
        if st is not None:
            y = np.asarray(st["max_von_mises_mpa"], float)[late]
        else:
            y = np.array([math.sqrt(max(float(e @ fx.K @ e), 0.0)) for e in np.asarray(flex[bd.name]["eta"], float)[late]])
        base = float(np.mean(y))
        if base <= 0:
            continue
        best = None
        for fe in freqs:
            for f in np.linspace(0.95 * fe, 1.05 * fe, 101):
                share = _fit_amp(t, y, f) / base
                if best is None or share > best[2]:
                    best = (fe, float(f), share)
        near = [(k, k * fd) for fd in drives for k in range(1, 7) if abs(k * fd - best[0]) <= 0.05 * best[0]]
        flex[bd.name]["residual_vibration"] = {"frequency_hz": float(best[0]), "fit_frequency_hz": best[1], "share": best[2],
                                               "basis": "stress" if st is not None else "elastic_deformation",
                                               "near_drive_harmonic": ({"order": near[0][0], "frequency_hz": near[0][1]}
                                                                       if near else None)}
        if best[2] > RESIDUAL_SHARE:
            what = "应力" if st is not None else "弹性变形"
            if near:
                tpl = ("柔性零件“{}”没有阻尼：末段{}里整机固有频率 {:.4g} Hz 附近的振动幅值约为平均值的 {:.0f} %，"
                                "与驱动转速的 {} 倍（{:.4g} Hz）相差不到 5 %，可能是共振；起动、变速激起的振动也不会衰减。"
                                "可避开这个转速、放慢起动，或在“按柔性体算”表的“阻尼比”一栏（模型文件里是该零件 flex 的 damping_ratio）按实测或手册填模态阻尼比")
                messages.append(tpl.format(bd.name, what, best[0], best[2] * 100, near[0][0], near[0][1]))
            else:
                tpl = ("柔性零件“{}”没有阻尼：末段{}里整机固有频率 {:.4g} Hz 附近的振动幅值约为平均值的 {:.0f} %，"
                                "起动、变速激起的这种振动不会衰减。"
                                "可放慢起动、变速，或在“按柔性体算”表的“阻尼比”一栏（模型文件里是该零件 flex 的 damping_ratio）按实测或手册填模态阻尼比")
                messages.append(tpl.format(bd.name, what, best[0], best[2] * 100))

def _dirs_txt(dirs, vert):
    """["Fx", "Fz", "Tx", "Ty"] → “沿 x、z（竖直）的力，绕 x、y 的力矩”"""
    def ax(a):
        return a + ("（竖直）" if a == vert else "")
    f = [ax(d[1]) for d in dirs if d[0] == "F"]
    m = [ax(d[1]) for d in dirs if d[0] == "T"]
    parts = (["沿 {} 的力".format("、".join(f))] if f else []) + (["绕 {} 的力矩".format("、".join(m))] if m else [])
    return "，".join(parts)


def _indeterminate_txt(sysm, ind, dropped):
    """《多体动力学》书第 8 章线索第 18、81 条（问渠 CAD 0.5 细则 A1-2）：原来只说“删掉 R4 z、R4 f_i·h_j……”（内部记号）、
    整个运动副“不完整”，看不出哪个方向的力是任意分配的。现在按方向说，平面机构分平面外 / 平面内，并给更合适的写法"""
    g = np.asarray(sysm.g, float)
    vert = "xyz"[int(np.argmax(np.abs(g)))] if np.linalg.norm(g) > 0 and np.max(np.abs(g)) > 0.99 * np.linalg.norm(g) else None
    groups = {}
    for jid, dirs in ind["joints"].items():
        groups.setdefault(tuple(dirs), []).append(jid)
    body = "；".join("{}：{}".format("、".join(js), _dirs_txt(list(d), vert)) for d, js in groups.items())
    plane = ""
    if ind.get("plane_normal") is not None:
        if ind["in_plane"]:
            plane = "转动副轴线都平行：其中平面外 {} 组、平面内 {} 组（平面内的反力也有不唯一的）。".format(
                ind["out_of_plane"], ind["in_plane"])
        else:
            plane = ("{} 组全在平面外（平面机构用空间运动副写成的重复限制：平面外的力、力矩不唯一，"
                     "平面内的运动和反力不受影响）。".format(ind["out_of_plane"]))
    pairs = {}
    for jid, info in sysm.joints.items():
        pairs.setdefault(frozenset((info["i"], info["j"])), []).append(jid)
    twin = [js for js in pairs.values() if len(js) > 1]
    if twin:
        hint = ("同一对构件之间有几个运动副（{}，例如两个合页）：写成一个转动副 + 一个球铰，或两个球铰加转角约束，冗余会少，"
                "要各自的真实受力就写成衬套并给刚度".format("、".join("、".join(js) for js in twin)))
    elif ind.get("plane_normal") is not None and not ind["in_plane"]:
        hint = "只关心平面内的结果可以不管，要平面外的受力，把闭环里的转动副换掉一两个（例如一个球铰 + 一个万向副）消去重复限制"
    else:
        hint = "要可信的反力，把冗余的连接写成衬套并给刚度、装配公差"
    drop = "删掉的约束行（{}）只是挑独立约束的一种取法，换一种取法这些方向在各运动副之间的分配会变，对构件的总作用不变。".format("、".join(dropped)) if dropped else ""
    return [x for x in (f"反力不唯一的方向（其余方向唯一、可信）：{body}。", plane, drop, hint) if x]


DRIVE_SAMPLES = 4000       # 驱动函数在分析时长上的采样点数（线索第 53 条）
DRIVE_JUMP_REL = 1e-3      # 跳变量比函数在这一级导数上的量级小于它就不算跳变
DRIVE_SPEED_MAX = {"rotation": 1e5, "translation": 1e4}   # °/s（约 16700 rpm）、mm/s（10 m/s）：超过就提示检查量级


def _drive_continuity(sysm, t_end):
    """《多体动力学》书第 31 章线索第 53 条（问渠 CAD 0.5 细则 A1-4）：驱动规律原来不查连续性和量级——
    根部转角驱动 −30·min(max((t − 0.5)/0.0001, 0), 1) 度（0.1 ms 内转 30°）照算，驱动力矩峰值 2.1e6 N·m、无提示。
    这里在分析时长上采样驱动的射流（位移、速度、加速度），相邻两点之间与按下一级导数积分的预测对不上的区间再二分，
    区间缩到 1e-9 s 跳变还在就是不连续：位移、速度不连续是警告（驱动力有与步长有关的尖峰），加速度不连续是提示。
    另报驱动最大速度超出一般机械量级（多半是单位或函数写错）"""
    from analysis.mbd.dae.expr import Jet

    out = []
    if not sysm.motions or t_end <= 0:
        return out
    ts = np.linspace(0.0, t_end, DRIVE_SAMPLES + 1)
    for mid, mo in sysm.motions.items():
        fn = sysm.rows[mo["row"]].fn
        rot = mo["dof"] == "rotation"
        conv, unit = (math.degrees, "°") if rot else ((lambda x: x * 1e3), " mm")

        def jet(t, fn=fn):
            j = fn(Jet(t, 1.0, 0.0))
            return j.v, j.d, j.dd

        js = np.array([jet(float(t)) for t in ts])
        scale = [max(float(np.max(np.abs(js[:, k]))), 1e-12) for k in range(3)]

        def gap(a, b, lvl, jet=jet, scale=scale):
            """[a, b] 上第 lvl 级（0 位移、1 速度、2 加速度）与下一级积分预测之差，按该级量级归一"""
            ja, jb = jet(a), jet(b)
            if lvl < 2:
                pred = 0.5 * (ja[lvl + 1] + jb[lvl + 1]) * (b - a)
                return abs(jb[lvl] - ja[lvl] - pred) / scale[lvl], ja[lvl], jb[lvl]
            return abs(jb[2] - ja[2]) / scale[2], ja[2], jb[2]

        dt = np.diff(ts)
        coarse = [np.abs(np.diff(js[:, 0]) - 0.5 * (js[1:, 1] + js[:-1, 1]) * dt) / scale[0],
                  np.abs(np.diff(js[:, 1]) - 0.5 * (js[1:, 2] + js[:-1, 2]) * dt) / scale[1],
                  np.abs(np.diff(js[:, 2])) / scale[2]]
        found = {0: [], 1: [], 2: []}
        for lvl in (0, 1, 2):
            thr = DRIVE_JUMP_REL if lvl < 2 else 0.05
            for n in np.nonzero(coarse[lvl] > thr)[0][:50]:
                a, b = float(ts[n]), float(ts[n + 1])
                for _ in range(60):                      # 二分：真跳变缩到很小的区间还在
                    m = 0.5 * (a + b)
                    a, b = (a, m) if gap(a, m, lvl)[0] >= gap(m, b, lvl)[0] else (m, b)
                    if b - a < 1e-9:
                        break
                g, va, vb = gap(a, b, lvl)
                if g > thr and (not found[lvl] or abs(found[lvl][-1][0] - a) > 1e-6):
                    found[lvl].append((0.5 * (a + b), va, vb))
        names = {0: "位移", 1: "速度", 2: "加速度"}
        units = {0: unit, 1: unit + "/s", 2: unit + "/s²"}
        for lvl in (0, 1):
            if found[lvl]:
                pts = "、".join(f"t ≈ {t:.6g} s（{conv(a) or 0.0:.4g} → {conv(b) or 0.0:.4g}{units[lvl]}）"
                               for t, a, b in found[lvl][:6]) + ("……" if len(found[lvl]) > 6 else "")
                out.append("驱动 {}（运动副 {}）的{}不连续 {} 处：{}。驱动力、反力在这些时刻会有与步长有关的尖峰（不是真实载荷）；"
                           "请改用位移、速度都连续的规律（例如 STEP5、HAVSIN 过渡，或给足过渡时间）".format(
                               mid, mo["joint"], names[lvl], len(found[lvl]), pts))
        if found[2]:
            pts = "、".join(f"{t:.6g} s" for t, _, _ in found[2][:6]) + ("……" if len(found[2]) > 6 else "")
            out.append("驱动 {}（运动副 {}）的加速度不连续 {} 处（{}）：驱动力在这些时刻跳变；"
                       "要平顺就用加速度也连续的规律（例如 STEP5）".format(mid, mo["joint"], len(found[2]), pts))
        vmax = conv(scale[1])
        lim = DRIVE_SPEED_MAX["rotation" if rot else "translation"]
        if vmax > lim:
            out.append("驱动 {}（运动副 {}）的最大速度 {:.4g}{}/s，超出一般机械的量级（{:.0e}{}/s）：请检查函数和单位"
                       "（转角按度、位移按 mm、时间按 s）".format(mid, mo["joint"], vmax, unit, lim, unit))
    return out


G_MM = 9810.0             # mm/s²
MAG_G_REL = 0.05          # 重力模长偏离 9810 mm/s² 超过它
MAG_RANGE = 50.0          # 质心坐标范围 / 运动副点坐标范围超出 [1/50, 50]
MAG_FAR = 10.0            # 运动副点离两侧构件质心的距离超过各运动副这一距离中位数的倍数
MAG_FAR_SCALE = 0.1       # 中位数接近 0 时的比较下限：质心坐标范围的这一比例（ADR-0189）
MAG_GYR = 10.0            # 回转半径超过模型尺度的倍数


def _magnitude_check(model):
    """《多体动力学》书第 37 章线索第 57 条（问渠 CAD 0.5 细则 A1-5）：四种量级错误原来都能算完、三项核查全 pass——
    重力按 m/s² 填成 [0, −9.81, 0]；质心按 m 填而运动副点仍是 mm；铰点多写一个 0；惯量按 kg·mm² 填（×1e6）。
    这里在建模时比量级，可疑就写一条消息，核查结果判“不判”。没有几何时回转半径与模型尺度比（有几何的“包络半对角线”比对未做）"""
    out = []
    g = float(np.linalg.norm(model.get("gravity_mm_s2") or [0, 0, 0]))
    if g > 0 and abs(g / G_MM - 1) > MAG_G_REL:
        out.append(f"重力模长 {g:.4g} mm/s²，偏离 9810 mm/s² 超过 {MAG_G_REL:.0%}：gravity_mm_s2 的单位是 mm/s²"
                   "（按 m/s² 填成 9.81 了？）；确实要别的重力就忽略这条")
    bodies = {b["id"]: b for b in model.get("bodies") or [] if "cm_mm" in b}
    cms = np.array([b["cm_mm"] for b in bodies.values()], float).reshape(-1, 3)
    pts = np.array([j["point_mm"] for j in model.get("joints") or [] if "point_mm" in j], float).reshape(-1, 3)
    rc = float(np.max(np.ptp(cms, axis=0))) if len(cms) > 1 else 0.0
    rp = float(np.max(np.ptp(pts, axis=0))) if len(pts) > 1 else 0.0
    if rc > 0 and rp > 0 and not 1 / MAG_RANGE <= rc / rp <= MAG_RANGE:
        out.append(f"质心坐标的范围 {rc:.4g} mm 与运动副点坐标的范围 {rp:.4g} mm 差了 {max(rc / rp, rp / rc):.3g} 倍："
                   "cm_mm、point_mm 都按 mm 填（是不是有一种按 m 填了？）")
    far = []
    for j in model.get("joints") or []:
        if "point_mm" not in j:
            continue
        ds = [float(np.linalg.norm(np.subtract(j["point_mm"], bodies[b]["cm_mm"])))
              for b in (j.get("body_i"), j.get("body_j")) if b in bodies]
        if ds:
            far.append((j["id"], min(ds)))
    if len(far) >= 3:
        med = float(np.median([d for _, d in far]))
        floor = max(med, 1.0, MAG_FAR_SCALE * rc)          # ADR-0189：运动副落在质心上、中位数近 0 时不按 1 mm 比
        for jid, d in far:
            if d <= MAG_FAR * floor:
                continue
            if floor > max(med, 1.0):                      # 按机构跨度比的：说跨度，不说中位数的倍数
                out.append(f"运动副 {jid} 的点离两侧构件质心都有 {d:.4g} mm，超过整台机构的跨度（质心坐标范围 {rc:.4g} mm）："
                           "检查 point_mm 是否多写或少写了一个 0")
            else:
                out.append(f"运动副 {jid} 的点离两侧构件质心 {d:.4g} mm，是各运动副这一距离中位数（{med:.4g} mm）的 "
                           f"{d / floor:.3g} 倍：检查 point_mm 是否多写或少写了一个 0")
    scale = max(rc, rp, float(np.median([d for _, d in far])) if far else 0.0)
    if scale > 0:
        for bid, b in bodies.items():
            it, m = b.get("inertia_kg_m2"), b.get("mass_kg")
            if not it or not m:
                continue
            imax = max(float(it.get(k, 0.0)) for k in ("ixx", "iyy", "izz"))
            rg = math.sqrt(max(imax, 0.0) / float(m)) * 1000.0
            if rg > MAG_GYR * scale:
                out.append(f"构件 {bid} 的回转半径 {rg:.4g} mm，是模型尺度（{scale:.4g} mm）的 {rg / scale:.3g} 倍："
                           "inertia_kg_m2 的单位是 kg·m²（按 kg·mm² 填了？）")
    return out


FILLED_MIN = 1e-2       # °/s 或 mm/s：补出来的运动副初速度小于它当 0（投影的数值噪声），不报


def _initial_joint_speeds(sysm, q, qd, joints):
    """t = 0 各运动副的相对初速度（j 相对 i、沿轴：转动副 °/s，移动副 mm/s）写进 joints[jid]["initial_speed"]。
    给的初速度条件定不死全部初速度时，返回没写初速度、补出来不为 0 的运动副 [(jid, 值, 单位)]"""
    def wv(b):
        if b < 0:
            return np.zeros(3), np.zeros(3)
        p = sysm.rp(q, b)[1]
        return qd[7 * b:7 * b + 3], 2 * E_of(p) @ qd[7 * b + 3:7 * b + 7]

    any_given = getattr(sysm, "init_velocity_underdetermined", False)   # 给的条件定不死初速度时才是“补出来的”
    filled = []
    for jid, info in sysm.joints.items():
        typ = info.get("type")
        if typ not in ("revolute", "translational", "cylindrical") or jid not in joints or info.get("h") is None:
            continue
        i, j = info["i"], info["j"]
        h = info["h"] if i < 0 else A_of(sysm.rp(q, i)[1]) @ info["h"]
        (vi, wi), (vj, wj) = wv(i), wv(j)
        if typ == "revolute":
            val, unit = math.degrees(float(h @ (wj - wi))), "°/s"
        else:
            def pv(b, v, w, s_):
                return v + np.cross(w, A_of(sysm.rp(q, b)[1]) @ s_) if b >= 0 else np.zeros(3)
            val, unit = float(h @ (pv(j, vj, wj, info["sj"]) - pv(i, vi, wi, info["si"]))) * 1e3, "mm/s"
        given = "initial_speed" in info
        joints[jid]["initial_speed"] = {"value": val, "unit": unit, "given": given}
        if any_given and not given and abs(val) > FILLED_MIN:
            filled.append((jid, val, unit))
    return filled


def _dead_txt(x):
    if x.get("collinear"):
        a, b, j = x["collinear"]
        return "t ≈ {:.4g} s，“{}”与“{}”在运动副“{}”处共线".format(x["t_s"], a, b, j)
    return "t ≈ {:.4g} s，运动副 {}".format(x["t_s"], "、".join(x["joints"]))


def _friction_check(sysm, messages):
    """运动副摩擦的不动点迭代有没有收敛（《多体动力学》书线索第 29 条，问渠 CAD 0.3.8 细则）"""
    if not any(info.get("friction") for info in sysm.joints.values()):
        return None
    log = sysm.__dict__.get("friction_log") or {}
    fail = log.get("fail", 0)          # 自锁（增益 ≥ 1）在求解时就停下报错，到不了这里
    item = {"key": "friction_iteration", "name": "运动副摩擦迭代收敛（摩擦力与约束反力一致）", "value": fail,
            "limit": 0, "status": PASS if fail == 0 else FAIL}
    if log.get("gain_max", 0.0) >= S.FRICTION_LOCK_GAIN:
        messages.append("接近自锁：t = {:.6g} s 运动副摩擦的迭代增益到 {:.3g}（1 就卡死），摩擦最大的是运动副“{}”；"
                        "这附近的驱动力矩、反力对摩擦系数非常敏感".format(log["gain_t"], log["gain_max"], log["gain_joint"]))
    if fail:
        messages.append("摩擦迭代不收敛：t = {:.6g} s 起共 {} 次，摩擦最大的是运动副“{}”，这些时刻的结果不可信".format(
            log["t_first"], fail, log["joint"]))
    return item


def _axis_hint(model):
    """平面机构里个别转动副的轴不平行：多半写错了（例如把 z 写成 x）。《多体动力学》书线索第 76 条（问渠 CAD 0.3.9 细则）：
    原来报数值库的 LinAlgError: Singular matrix 或“还剩 1 个自由度”，不指名运动副。
    三个以上转动副里，除了一两个，其余的轴都平行时，指出那一两个；只有两个转动副时，不平行就两个都指出"""
    axes = {}
    for j in model.get("joints", []):
        if j.get("type") == "revolute" and j.get("axis") is not None:
            a = np.asarray(j["axis"], float)
            if np.linalg.norm(a) > 1e-12:
                axes[j["id"]] = a / np.linalg.norm(a)
    if len(axes) < 2:
        return ""
    if len(axes) == 2:
        a, b = axes.values()
        return "" if abs(float(a @ b)) > 0.9999 else "运动副 {} 的轴不平行；如果这是平面机构，多半是其中一个轴写错了".format(
            "、".join(axes))
    ids = list(axes)
    best = max(ids, key=lambda k: sum(abs(float(axes[k] @ axes[m])) > 0.9999 for m in ids))
    odd = [k for k in ids if abs(float(axes[k] @ axes[best])) <= 0.9999]
    if not odd or len(odd) > 2 or len(ids) - len(odd) < 2:
        return ""
    return "运动副 {} 的轴与其余转动副（{} 个，轴都平行）不平行；如果这是平面机构，多半是轴写错了".format(
        "、".join(odd), len(ids) - len(odd))


def _plant_inputs(model, sysm):
    names = {b.name: k for k, b in enumerate(sysm.bodies)}
    out = []
    for u in (model["analysis"].get("plant") or {}).get("inputs", []):
        if u["body"] not in names:
            raise M.ModelError(f"状态空间输入 {u['id']}：没有构件 {u['body']}（地面上加力没有意义）")
        k = names[u["body"]]
        d = np.asarray(u["direction"], float)
        if np.linalg.norm(d) < 1e-12:
            raise M.ModelError(f"状态空间输入 {u['id']}：方向不能是零向量")
        P = np.asarray(u.get("point_mm", (sysm.bodies[k].r0 * 1000).tolist()), float) * 1e-3
        out.append({"id": u["id"], "type": u["type"], "body": k, "dir": d / np.linalg.norm(d), "s": P - sysm.bodies[k].r0})
    return out


def _stability(sysm, q, t):
    """静平衡位置的稳定性：在平衡位置线性化，特征值实部有正的就不稳定（问渠 CAD 0.3.6 细则 C4，
    《多体动力学》书第 21 章线索第 21 条：原来静平衡不判稳定，倒立杆、四杆机构可能落在不稳定平衡上，核查全部通过）"""
    from analysis.mbd.dae import linear as L
    item = {"key": "stability", "name": "静平衡的稳定性（平衡位置线性化，特征值实部都不大于 0）"}
    try:
        lin, _, _ = L.linearize(sysm, np.asarray(q), np.zeros(sysm.n), float(t), xc=getattr(sysm, "static_xc", None))
    except Exception as exc:  # noqa: BLE001 — 线性化做不了时如实标“未知”，不影响静平衡结果
        return item | {"value": None, "status": UNKNOWN, "note": f"线性化没做成，稳定性未判：{str(exc)[:120]}"}
    reals = [m["eigenvalue"][0] for m in lin["modes"]]
    unstable = [m for m in lin["modes"] if not m.get("rigid_body")
                and m["eigenvalue"][0] > 1e-6 * max(1.0, abs(complex(*m["eigenvalue"])))]
    note = "有实部为正的特征值说明平衡不稳定（例如倒立摆顶点），这是结论不是计算错误"
    if L.nonsmooth(sysm):
        note += "；模型里有摩擦、接触、间隙或齿轮侧隙，线性化只在平衡点附近、接触状态不变时成立"
    return item | {"value": len(unstable), "max_real": max(reals) if reals else 0.0,
                   "status": PASS if not unstable else FAIL, "note": note}


EQ_ALPHA_LIMIT = 1e-3     # rad/s²：静止工作点上构件角加速度超过它，就不算平衡点（线索第 48 条）
EQ_ACC_LIMIT = 1.0        # mm/s²（约 1e-4 g）


def _working_point(sysm, q, qd, qdd):
    """工作点各刚体的加速度：最大线加速度、最大角加速度和所在构件；静止（速度近零）时据此判是不是平衡点"""
    a_max, al_max, who = 0.0, 0.0, None
    v_max, w_max = 0.0, 0.0
    for k in range(sysm.nb):
        p = q[7 * k + 3:7 * k + 7]
        a = float(np.linalg.norm(qdd[7 * k:7 * k + 3]))
        al = float(np.linalg.norm(2 * G_of(p) @ qdd[7 * k + 3:7 * k + 7]))
        v_max = max(v_max, float(np.linalg.norm(qd[7 * k:7 * k + 3])))
        w_max = max(w_max, float(np.linalg.norm(2 * G_of(p) @ qd[7 * k + 3:7 * k + 7])))
        if al / EQ_ALPHA_LIMIT + a / EQ_ACC_LIMIT > al_max / EQ_ALPHA_LIMIT + a_max / EQ_ACC_LIMIT:
            a_max, al_max, who = a, al, sysm.bodies[k].name
    static = v_max <= 1e-6 and w_max <= 1e-9
    return {"static": static, "equilibrium": a_max <= EQ_ACC_LIMIT and al_max <= EQ_ALPHA_LIMIT,
            "a_mm_s2": a_max, "alpha_rad_s2": al_max, "body": who}


def _run_linear(model, sysm, typ):
    from analysis.mbd.dae import linear as L
    an = model["analysis"]
    messages = []
    outputs = (an.get("plant") or {}).get("outputs", [])
    known = {m["id"] for m in getattr(sysm, "measure_defs", [])}
    for o in outputs:
        if o not in known:
            raise M.ModelError(f"状态空间输出 {o} 不在 measures 里")
    inputs = _plant_inputs(model, sysm)
    xc = None
    if typ == "static_then_linear":
        st, info0 = S.static(sysm, load_steps=int(an.get("load_steps", 1)))
        messages.append("先做静平衡（残差 {:.2g}），在平衡位置线性化".format(info0["residual"]))
        q, qd = st.q[0], np.zeros(sysm.n)
        xc = getattr(sysm, "static_xc", None)
    else:
        q = sysm.q0()
        keep, _ = S.independent_rows(sysm, q, 0.0)
        rows = S._rows(sysm, keep)
        q = S.assemble(sysm, q, 0.0, rows)
        qd = S.initial_velocity(sysm, q, 0.0, rows)
    if L.nonsmooth(sysm):
        messages.append("模型里有摩擦、接触、间隙或齿轮侧隙：这些力不光滑，线性化结果只在工作点附近、接触状态不变时成立")
    ctrl = getattr(sysm, "ctrl", None)
    if ctrl is not None and ctrl.fmus:
        messages.append("模型里有 FMU 控制器：它是采样（离散）控制器，线性化不含它，模态和稳定性按没有这个控制器算")
    if ctrl is not None and ctrl.dpids:
        messages.append("数字 PID {} 在线性化里按连续、无延迟的比例 + 微分算（不含积分、采样和延迟）".format(
            "、".join(d.id for d in ctrl.dpids)))
    lin, q, qd = L.linearize(sysm, q, qd, 0.0, inputs, outputs, an.get("modes"), xc=xc)
    rec = S.Recorder(sysm)
    keep, _ = S.independent_rows(sysm, q, 0.0)
    rows = S._rows(sysm, keep)
    qdd, lam = S.accel(sysm, q, qd, 0.0, rows)
    rec.add(0.0, q, qd, qdd, keep, lam)
    bodies, joints, motions, reqs, energy, meas, cont = _series(rec, sysm)
    flex = bodies.pop("_flex")
    act = bodies.pop("_act", {})
    mach = bodies.pop("_mach", {})
    resid = max(rec.resid) if rec.resid else 0.0
    unstable = [m for m in lin["modes"] if not m.get("rigid_body")
                and m["eigenvalue"][0] > 1e-6 * max(1.0, abs(complex(*m["eigenvalue"])))]
    wp = _working_point(sysm, q, qd, qdd)
    stab_item = {"key": "stability", "name": "工作点稳定性（特征值实部都不大于 0）", "value": len(unstable),
                 "status": PASS if not unstable else FAIL,
                 "note": "有实部为正的特征值说明工作点不稳定（例如倒立摆顶点），这是结论不是计算错误"}
    if wp["static"] and not wp["equilibrium"]:
        # 《多体动力学》书第 32 章线索第 48 条（问渠 CAD 0.3.8 细则）：原来不查工作点是不是平衡点，
        # 软关节柔性臂零位（弹簧不受力、角加速度 24.5 rad/s²）照样线性化、稳定性判通过，第一阶频率差 18 %
        stab_item |= {"status": UNKNOWN, "note": "工作点不是平衡点（静止但有加速度），在这里线性化没有意义，稳定性不判"}
        messages.append("工作点不是平衡点：静止时构件“{}”的加速度 {:.3g} mm/s²、角加速度 {:.3g} rad/s²，"
                        "模态和稳定性只在平衡点上才有意义。请改用 static_then_linear（先找静平衡再线性化），"
                        "或确认这就是想要的工作点".format(wp["body"], wp["a_mm_s2"], wp["alpha_rad_s2"]))
    verification = [{"key": "constraint_residual", "name": "约束残差（工作点）", "value": resid, "limit": RESID_LIMIT_M,
                     "status": PASS if resid <= RESID_LIMIT_M else FAIL},
                    {"key": "equilibrium", "name": "工作点是平衡点（静止时各构件加速度近零）",
                     "value": wp["alpha_rad_s2"], "a_mm_s2": wp["a_mm_s2"], "body": wp["body"],
                     "limit": EQ_ALPHA_LIMIT, "limit_a_mm_s2": EQ_ACC_LIMIT,
                     "status": (PASS if wp["equilibrium"] else FAIL) if wp["static"] else UNKNOWN,
                     **({} if wp["static"] else {"note": "工作点有速度（稳态运动），不要求是平衡点，不判"})},
                    stab_item]
    if lin["redundant"]:
        messages.append("删掉了 {} 条冗余约束：{}".format(len(lin["redundant"]), "、".join(lin["redundant"])))
    data = {"model": model["name"], "analysis": typ, "dof": lin["dof"], "redundant_constraints": lin["redundant"],
            "times_s": rec.t, "bodies": bodies, "joints": joints, "motions": motions, "requests": reqs, "measures": meas,
            "contacts": cont, "machinery": mach, "flex": flex, "actuators": act, "energy": energy, "couplers": _coupler_series(rec, sysm), "linear": {k: v for k, v in lin.items() if k != "redundant"},
            "verification": verification, "solver": {"linearization": "中心差分（相对步长 1e-6），B 精确"}}
    return data, messages
