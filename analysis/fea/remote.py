"""远端点（细则-F19，ADR-0348）：刚性 / 柔性连接、远端约束、带质心位置与转动惯量的附加质量。纯计算，不调用求解器。

- 刚性：这些面的节点连成 CalculiX 的刚体（*RIGID BODY，参考点 + 转动点），给定的位移、转角写在这两个点上。
  力不用写在参考点上：按静力等效分到面上的节点力，在刚体上做的功与作用在远端点的力完全相同。
- 柔性：面的平均平移与平均转角（links.side_operator，和“连接单元”相同）等于给定值，不把面变硬。写成精确的约束方程，
  不用罚弹簧：CalculiX 线性静力里，非零的给定值经方程传不到弹簧另一端（细则-F19 实测，与螺栓连接同一个毛病）。
- 转动惯量：CalculiX 没有转动惯量单元，用一个几乎没有刚度的匀质小长方体单元带质量和惯量，两者都精确。八个角点跟着刚体
  （刚性）或面的平均运动（柔性）走。不用质点单元：挂在约束方程上报 add_sm_ei，挂在刚体上 2.23 报 add_bo_st（2.21 不报）。
只用于线性分析（小转动）。
"""

from __future__ import annotations

import numpy as np

from analysis.fea import links as LK

DOFS = ("ux_mm", "uy_mm", "uz_mm", "rx_deg", "ry_deg", "rz_deg")
FREE_TOL = 1e-3        # 没约束的方向上，远端点的反力（矩）占全部受力的比例


def values(x: dict) -> dict:
    """远端约束写了的方向：{0..5: mm 或 rad}"""
    return {i: float(x[k]) if i < 3 else float(np.radians(x[k])) for i, k in enumerate(DOFS) if x.get(k) is not None}


def is_remote(l: dict) -> bool:
    return l["type"] == "remote_displacement" or (l["type"] == "mass" and l.get("point_mm") is not None) \
        or (l["type"] == "remote_load" and l.get("behavior") == "rigid")


def inertia_error(i: dict) -> str | None:
    """三个转动惯量：任意两个之和不小于第三个（真实物体都满足）"""
    a, b, c = (float(i[k]) for k in ("ixx", "iyy", "izz"))
    if max(a, b, c) > (a + b + c) / 2 * (1 + 1e-9):
        return f"附加质量的三个转动惯量 {a:g}、{b:g}、{c:g} kg·m² 不成立：最大的一个不能超过另外两个之和，请核对样本"
    return None


def build(Bs, off: int, conn_nodes: set) -> tuple[list, list, int]:
    """各实体的远端点 → (刚体组, 柔性的连接方程, 下一个空的节点号)。conn_nodes：绑定、接触、连接单元已经用掉的节点。
    附加质量都在“柔性”那一列里（kind = mass），刚性连接的带 rigid = True：角点在刚体里，不写方程"""
    from analysis.fea.solve import nodal_areas

    P = {}
    for B in Bs:
        P.update(B["P"])
    held = set().union(*(B["fixed"] for B in Bs), *(set(c[0]) for B in Bs for c in B["cyl"] + B["rect"] + B["dsp"]))
    local = set().union(*(set(c[0]) for B in Bs for c in B["cyl"] + B["rect"]))
    rigid, soft, taken, dependent = {}, [], {}, set()
    for k, B in enumerate(Bs):
        for l in B.get("remote") or []:
            name = {"remote_displacement": "远端约束", "mass": "附加质量", "remote_load": "远端载荷"}[l["type"]]
            tris = np.concatenate([B["conn"][f] for f in l["faces"]])
            nodes = {int(n) for n in np.unique(tris)}
            corner = []
            if l["type"] == "mass":
                half = _half_sides(l["mass_t"], l.get("inertia_tmm2"), 1e-3 * float(np.sqrt(sum(nodal_areas(tris, P).values()))))
                corner = [(off + i, np.asarray(l["point_mm"], float) + half * np.array(sg)) for i, sg in enumerate(_HEX)]
                off += 8
                soft.append({"kind": "mass", "rigid": l.get("behavior") == "rigid", "body": k, "faces": list(l["faces"]), "mass": l["mass_t"],
                             "density": l["mass_t"] / (8 * float(np.prod(half))), "bc": {}, "nodes": [], "corners": [(n, q, None) for n, q in corner]})
            if l.get("behavior") == "rigid":
                key = (k, tuple(sorted(set(l["faces"]))))
                g = rigid.get(key)
                if g is None:
                    if nodes & (held | conn_nodes):
                        raise ValueError(f"{name}：刚性连接的面和支承、绑定、接触或别的连接共用节点，同一处被约束了两遍："
                                         "请把面分开，或改用柔性连接")
                    if nodes & set(taken):
                        raise ValueError(f"{name}：两组刚性连接的面有共用的边：请合成一组，或改用柔性连接")
                    taken.update(dict.fromkeys(nodes, key))
                    g = rigid[key] = {"body": k, "faces": list(key[1]), "nodes": nodes, "ref": off, "rot": off + 1, "bc": {}, "point": None,
                                      "corners": [], "what": [], "centroid": LK.side_operator(LK.weights(tris, P), P, None)[2]["centroid"]}
                    off += 2
                g["what"].append(l["type"])
                if l["type"] == "remote_displacement":
                    if g["bc"]:
                        raise ValueError("同一组面上写了两个刚性的远端约束：请合成一个")
                    g["bc"], g["point"] = values(l), np.asarray(l["point_mm"], float)
                g["corners"] += [n for n, _q in corner]
                continue
            if nodes & local:
                raise ValueError(f"{name}的面和圆柱面支承 / 斜对称面共用节点（那些节点用局部坐标）：请把面分开")
            w = LK.weights(tris, P)
            if l["type"] == "remote_displacement":
                bc = values(l)
                n, A, info = LK.side_operator(w, P, l["point_mm"])
                rows = sorted(bc)
                T, dep = _solve_for(A[rows], [int(x) for x in n], held | conn_nodes | set(taken) | dependent, float(np.sqrt(info["rho2"])), rows)
                dependent |= {int(n[d // 3]) for d in dep}
                soft.append({"kind": "support", "body": k, "faces": list(l["faces"]), "nodes": n, "G": A, "rows": rows, "T": T, "dep": dep,
                             "ct": off, "cr": off + 1, "bc": bc, "point": np.asarray(l["point_mm"], float)})
                off += 2
            if corner:
                ops = [LK.side_operator(w, P, q) for _n, q in corner]
                soft[-1].update(nodes=ops[0][0], corners=[(n, q, A[:3]) for (n, q), (_n, A, _i) in zip(corner, ops, strict=True)])
    out = list(rigid.values())
    for g in out:
        if g["point"] is None:
            g["point"] = g["centroid"]
    return out, soft, off


def _half_sides(mass_t: float, inertia_tmm2, small: float) -> np.ndarray:
    """匀质长方体的三个半边长，使三个惯量等于给定值：m·a²/3 = (Iy + Iz − Ix)/2。为零的方向取很小的边长（单元不能没有厚度）"""
    if inertia_tmm2 is None:
        return np.full(3, small)
    ix, iy, iz = inertia_tmm2
    s = np.array([(iy + iz - ix) / 2, (ix + iz - iy) / 2, (ix + iy - iz) / 2])
    return np.maximum(np.sqrt(np.maximum(3 * s / mass_t, 0.0)), small)


_HEX = ((-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1), (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1))


def _solve_for(G, nodes, banned: set, arm: float, rows) -> tuple[np.ndarray, list]:
    """G·u = d → 解出一组自由度（每行一个）：u_dep = T_u·u + T_d·d。返回 ([T_u | T_d]，被解出的自由度的列号)。
    被别处约束了的节点不能选；用选主元的 QR 挑，条件数最好"""
    import scipy.linalg as sl

    ok = np.array([m for m, n in enumerate(nodes) if n not in banned], int)
    cols = np.array([3 * m + c for m in ok for c in range(3)], int)
    scale = np.array([1.0 if r < 3 else arm for r in rows])
    Gs = G * scale[:, None]
    if len(cols) < len(G):
        raise ValueError("远端约束的面都被别的约束占了：请把面分开")
    _q, r, piv = sl.qr(Gs[:, cols], mode="economic", pivoting=True)
    if abs(r[len(G) - 1, len(G) - 1]) < 1e-10 * abs(r[0, 0]):
        raise ValueError("远端约束的面定不出这几个方向：换成一个完整的面，或少约束几个方向")
    dep = [int(c) for c in cols[piv[:len(G)]]]
    inv = np.linalg.inv(Gs[:, dep])
    Tu = -inv @ Gs
    Tu[:, dep] = 0.0
    return np.hstack([Tu, inv * scale[None, :]]), dep


def points(rigid, soft) -> list[tuple[int, np.ndarray]]:
    """要写进 *NODE 的点"""
    out = []
    for g in rigid:
        out += [(g["ref"], g["point"]), (g["rot"], g["point"])]
    for s in soft:
        out += [(n, q) for n, q, _a in s["corners"]] if s["kind"] == "mass" else [(s[x], s["point"]) for x in ("ct", "cr")]
    return out


def _terms(nodes, g) -> list:
    top = float(np.abs(g).max()) or 1.0
    return [(nodes[m // 3], m % 3 + 1, float(g[m])) for m in range(len(g)) if abs(g[m]) > 1e-12 * top]


def cards(rigid, soft, eid: int) -> tuple[str, int]:
    """模型部分的卡片：刚体、方程、罚弹簧"""
    out = []
    for j, g in enumerate(rigid, 1):
        ns = sorted(g["nodes"]) + g["corners"]
        out.append(f"*NSET, NSET=RB{j}\n" + "".join(",".join(map(str, ns[i:i + 10])) + ",\n" for i in range(0, len(ns), 10)))
        out.append(f"*RIGID BODY, NSET=RB{j}, REF NODE={g['ref']}, ROT NODE={g['rot']}\n")
    for j, s in enumerate(soft, 1):
        eqs = []
        if s.get("rigid"):
            pass                                                   # 角点已经在刚体里
        elif s["kind"] == "mass":                                  # 角点跟着面的平均运动走
            for n, _q, a in s["corners"]:
                eqs += [[(n, r + 1, 1.0), *_terms(s["nodes"], -a[r])] for r in range(3)]
        else:
            n3 = 3 * len(s["nodes"])
            for d, t in zip(s["dep"], s["T"], strict=True):
                ctl = [(s["ct"] if r < 3 else s["cr"], r % 3 + 1, -float(v)) for r, v in zip(s["rows"], t[n3:], strict=True) if v]
                eqs.append([(s["nodes"][d // 3], d % 3 + 1, 1.0), *ctl, *_terms(s["nodes"], -t[:n3])])
        if eqs:
            out.append("*EQUATION\n" + "".join(f"{len(e)}\n" + "".join(",".join("{},{},{:.12g}".format(*x) for x in e[q:q + 4]) + "\n"
                                                                        for q in range(0, len(e), 4)) for e in eqs))
        if s["kind"] == "mass":                                    # 弹性模量 1e-6 MPa：零件本身不受影响，单元又不奇异
            eid += 1
            out.append(f"*ELEMENT, TYPE=C3D8, ELSET=RM{j}\n{eid},{','.join(str(n) for n, _q, _a in s['corners'])}\n"
                       f"*MATERIAL, NAME=RM{j}\n*ELASTIC\n1e-6,0\n*DENSITY\n{s['density']:.9g}\n*SOLID SECTION, ELSET=RM{j}, MATERIAL=RM{j}\n")
    return "".join(out), eid


def soft_masses(soft) -> list[tuple[int, float]]:
    """附加质量摊在长方体八个角上：加惯性力用"""
    return [(n, s["mass"] / 8) for s in soft if s["kind"] == "mass" for n, _q, _a in s["corners"]]


def boundary(rigid, soft) -> list[str]:
    out = []
    for g in rigid:
        out += [f"{g['ref'] if i < 3 else g['rot']},{i % 3 + 1},{i % 3 + 1},{v:.12g}\n" for i, v in sorted(g["bc"].items())]
    for s in soft:
        if s["kind"] == "support":
            out += [f"{s['ct'] if i < 3 else s['cr']},{i % 3 + 1},{i % 3 + 1},{s['bc'].get(i, 0.0):.12g}\n" for i in range(6)]
    return out


def printed(rigid, soft) -> set:
    """要在 .dat 里打印位移的点"""
    return {n for g in rigid for n in (g["ref"], g["rot"])}


def _wrench(forces: dict, P, at) -> tuple[np.ndarray, np.ndarray]:
    F, M = np.zeros(3), np.zeros(3)
    for n, f in forces.items():
        F += f
        M += np.cross(np.asarray(P[n], float) - at, f)
    return F, M


def result(rigid, soft, disp, forc, ext, aux, P) -> tuple[list[dict], dict]:
    """算完：每个远端点的位移、转角、约束反力（矩），以及约束给各节点的力（并进支承反力核对平衡）"""
    r = lambda v, d: [round(float(x), d) for x in v]
    out, push = [], {}
    for g in rigid:
        f = {n: np.asarray(forc.get(n, [0, 0, 0])[:3], float) - np.asarray(ext.get(n, np.zeros(3)), float) for n in g["nodes"]}
        F, M = _wrench(f, P, g["point"])
        size = max(float(np.linalg.norm(np.asarray(P[n]) - g["point"])) for n in g["nodes"])
        sf = sum(float(np.linalg.norm(ext.get(n, np.zeros(3)))) for n in g["nodes"]) + float(np.linalg.norm(F)) or 1.0
        free = max([abs(F[i]) / sf for i in range(3) if i not in g["bc"]] + [abs(M[i]) / (sf * size) for i in range(3) if i + 3 not in g["bc"]], default=0.0)
        for n, v in f.items():
            push[n] = push.get(n, np.zeros(3)) + v
        out.append({"behavior": "rigid", "use": sorted(set(g["what"])), "body_index": g["body"], "faces": g["faces"], "point_mm": r(g["point"], 4),
                    "displacement_mm": r(aux.get(g["ref"], [0, 0, 0])[:3], 9), "rotation_rad": r(aux.get(g["rot"], [0, 0, 0])[:3], 9),
                    "held": [DOFS[i] for i in sorted(g["bc"])], "force_n": r(F, 6), "moment_nmm": r(M, 4), "free_residual": round(float(free), 9)})
    for s in soft:
        if s["kind"] != "support":
            continue
        f = {int(n): np.asarray(forc.get(int(n), [0, 0, 0])[:3], float) - np.asarray(ext.get(int(n), np.zeros(3)), float) for n in s["nodes"]}
        F, M = _wrench(f, P, s["point"])
        for n, v in f.items():
            push[n] = push.get(n, np.zeros(3)) + v
        u = s["G"] @ np.concatenate([np.asarray(disp.get(int(n), [0, 0, 0])[:3], float) for n in s["nodes"]])
        miss = max(abs(u[i] - v) for i, v in s["bc"].items())
        out.append({"behavior": "deformable", "use": ["remote_displacement"], "body_index": s["body"], "faces": s["faces"], "point_mm": r(s["point"], 4),
                    "displacement_mm": r(u[:3], 9), "rotation_rad": r(u[3:], 9), "held": [DOFS[i] for i in sorted(s["bc"])],
                    "force_n": r(F, 6), "moment_nmm": r(M, 4), "miss": float(miss)})
    return out, push


def item(pts: list[dict]) -> dict | None:
    """可信度：刚性连接没约束的方向上不该有反力"""
    from analysis.fea import trust

    rig = [p for p in pts if p["behavior"] == "rigid"]
    if not rig:
        return None
    w = max(p["free_residual"] for p in rig)
    if w <= FREE_TOL:
        return trust.item("远端点", trust.PASS, f"{len(rig)} 个刚性连接；没约束的方向上残余反力占 {w:.2g}（要 ≤ {FREE_TOL:g}）")
    return trust.item("远端点", trust.UNKNOWN, f"刚性连接在没约束的方向上有反力，占 {w:.2g}（要 ≤ {FREE_TOL:g}）：结果不能用",
                      "把刚性连接的面与别的约束分开，或改用柔性连接")


DYNAMIC = ("modal", "harmonic", "random", "response_spectrum", "transient")


def notes(study: dict, step_type: str) -> list[str]:
    """写进结果说明的话（ADR-0348 规则 2、4）"""
    items = [*(study.get("supports") or []), *(study.get("loads") or [])]
    out = []
    faces = sorted({(x["body"], f) for x in items if x.get("behavior") == "rigid" for f in x.get("faces") or []})
    if faces and step_type != "buckling":
        out.append(f"刚性连接的面（{'、'.join(f'{b} 面 {f}' for b, f in faces)}）被连成一整块：这些面和紧邻处的应力不能当设计依据，最大应力不从这些面上取")
    lack = [x.get("label") or f"面 {x['faces']}" for x in study.get("loads") or [] if x["type"] == "mass" and x.get("point_mm") is not None and "inertia_kg_m2" not in x]
    if lack and step_type in DYNAMIC:
        out.append(f"附加质量 {'、'.join(lack)} 只按集中质量算，没计自身的转动惯量：频率可能偏高，伸得远、个头大的请填转动惯量")
    return out
