"""热分析：Gmsh 二阶四面体 → CalculiX 稳态 / 瞬态温度场，或热—结构耦合（温度 + 热应力、热变形）。
搬自问渠数字工厂第 14 轮（ADR-0056）。

单位制（与有限元一致：mm、N、t、s）：能量 mJ、功率 mW、温度 ℃。
  导热系数 W/(m·K) = mW/(mm·K)（数值不变）；比热 J/(kg·K) × 10⁶ → mJ/(t·K)；
  换热系数 W/(m²·K) × 10⁻³ → mW/(mm²·K)；功率 W × 10³ → mW。
"""

from __future__ import annotations

import os
import tempfile
import time

import numpy as np

from analysis.common import materials
from analysis.fea import safety
from analysis.fea.geometry import _LOCK, _gmsh, load_step
from analysis.fea.solve import (
    GMSH2CCX_TET10,
    MAX_ELEMENTS,
    SOLVER,
    SUPPORT_DOFS,
    SUPPORTS,
    TIME_LIMIT_S,
    _axis,
    _ccx,
    _nset,
    consistent_loads,
    face_area_centroid,
    face_tris,
    mesh,
    tri_points,
    von_mises,
)

MECH_TYPES = ("fixed", "cyl_support", "symmetry", "displacement", "force", "pressure", "torque", "moment")  # 其余（弹性支承等）拒绝

# C3D10 的面（按角点，CalculiX 编号）：F1 1-2-3，F2 1-4-2，F3 2-4-3，F4 3-4-1
TET_FACES = [(0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0)]


def _face_index(tets):
    """角点三元组（排序后）→ (单元号, 面号)"""
    idx = {}
    for e, t in enumerate(tets, 1):
        for k, (a, b, c) in enumerate(TET_FACES, 1):
            idx[tuple(sorted((int(t[a]), int(t[b]), int(t[c]))))] = (e, k)
    return idx


def _tri_area(P, t):
    return float(np.linalg.norm(np.cross(P[t[1]] - P[t[0]], P[t[2]] - P[t[0]])) / 2)


def read_frd_all(path):
    """所有结果块：[(时间, 名称, {节点: 值列表})]"""
    out, cur, name, tval = [], None, None, 0.0
    with open(path, errors="replace") as f:
        for line in f:
            if line.startswith("  100C"):
                try:
                    tval = float(line[12:24])
                except ValueError:
                    pass
                continue
            if line.startswith(" -4"):
                name = line.split()[1]
                cur = {}
                out.append((tval, name, cur))
                continue
            if cur is None:
                continue
            if line.startswith(" -3"):
                cur = None
                continue
            if line.startswith(" -1"):
                nid = int(line[3:13])
                cur[nid] = [float(line[13 + 12 * i:25 + 12 * i]) for i in range((len(line.rstrip()) - 13) // 12)]
    return out


def solve(step_path, setup, ccx, workdir=None):
    t0 = time.time()
    mat = setup["material"]
    kind = setup.get("analysis", "thermal")
    th = setup.get("thermal") or []
    tr = setup.get("transient")
    mech = setup.get("loads") or [] if kind == "thermo_mech" else []
    if not any(l["type"] in ("temperature", "convection") for l in th):
        raise ValueError("至少要有一个固定温度或对流换热的面，否则热量散不出去、温度算不出来")
    if kind == "thermo_mech" and not any(l["type"] in SUPPORTS for l in mech):
        raise ValueError("热—结构耦合至少要有一个固定或支承面")
    k = float(mat["thermal_conductivity_w_per_m_k"])
    c = float(mat["specific_heat_j_per_kg_k"]) * 1e6
    rho = float(mat["density_kg_m3"]) * 1e-12
    with _LOCK, tempfile.TemporaryDirectory(dir=workdir) as tmp:
        gmsh = _gmsh()
        load_step(gmsh, step_path, tmp)
        all_faces = [t for _, t in gmsh.model.getEntities(2)]
        named = {f for l in th + mech if isinstance(l.get("faces"), list) for f in l["faces"]}
        bad = sorted(f for f in named if f not in all_faces)
        if bad:
            raise ValueError(f"没有这些面：{bad}")
        size = (setup.get("mesh") or {}).get("size_mm")
        ntags, xyz, tets = mesh(gmsh, size, [], setup.get("max_elements", MAX_ELEMENTS))  # 温度场平滑，不用加密
        h_mesh = float(gmsh.option.getNumber("Mesh.MeshSizeMax"))
        P = {int(t): p for t, p in zip(ntags, xyz)}
        tris_of = {f: face_tris(gmsh, f) for f in all_faces}
        fidx = _face_index(tets)
        vol = 0.0
        for t in tets:
            a, b, cc, d = (P[int(t[i])] for i in range(4))
            vol += abs(np.dot(b - a, np.cross(cc - a, d - a))) / 6
        # “其余面”
        used = {f for l in th if isinstance(l.get("faces"), list) for f in l["faces"]}
        rest = [f for f in all_faces if f not in used]
        films, dflux, fixed_t = [], [], {}
        film_groups, power_in = [], 0.0
        for gi, l in enumerate(th):
            faces = rest if l.get("faces") == "rest" else (l.get("faces") or [])
            tris = np.concatenate([tris_of[f] for f in faces]) if faces else np.zeros((0, 6), np.int64)
            if l["type"] == "temperature":
                for n in tris.ravel():
                    fixed_t[int(n)] = float(l["value_c"])
            elif l["type"] == "convection":
                hh = float(l["h_w_m2k"]) * 1e-3
                for t in tris:
                    films.append((fidx[tuple(sorted(map(int, t[:3])))], float(l["t_inf_c"]), hh))
                film_groups.append((gi, faces, float(l["h_w_m2k"]), float(l["t_inf_c"])))
            elif l["type"] == "heat_flux":
                A = sum(_tri_area(P, t) for t in tris)
                if A <= 0:
                    raise ValueError("发热面面积为 0")
                q = float(l["power_w"]) * 1e3 / A
                for t in tris:
                    e, fn = fidx[tuple(sorted(map(int, t[:3])))]
                    dflux.append(f"{e},S{fn},{q:.9g}")
                power_in += float(l["power_w"])
            elif l["type"] == "heat_body":
                q = float(l["power_w"]) * 1e3 / vol
                dflux.append(f"EALL,BF,{q:.9g}")
                power_in += float(l["power_w"])
            else:
                raise ValueError("不认识的热载荷 {}".format(l["type"]))
        # 机械（耦合）
        fixed, cyl, forces, constrained = set(), [], {}, set()
        dsp, rect = [], []                                  # 给定位移、对称面（ADR-0201 F1-4：原来悄悄跳过）
        for l in mech:
            if l["type"] not in MECH_TYPES:
                raise ValueError("热—结构耦合本版不支持“{}”：请改用固定、圆柱面支承、对称面、给定位移，或在有限元模块里算".format(
                    l["type"]))
            tris = np.concatenate([tris_of[f] for f in l["faces"]]) if l.get("faces") else np.zeros((0, 6), np.int64)
            nodes = {int(n) for n in tris.ravel()}
            if not nodes:
                raise safety.no_nodes(l.get("name") or l["type"], l.get("faces") or "没有给面")
            if l["type"] == "symmetry":
                ns = np.array([q[3] for q in tri_points(tris, P)])
                m = ns.mean(0)
                m /= np.linalg.norm(m)
                if np.min(np.abs(ns @ m)) < 1 - 1e-6:
                    raise ValueError("对称面必须是平面：面 {} 不是".format(l["faces"]))
                ax = int(np.argmax(np.abs(m)))
                if abs(m[ax]) > 1 - 1e-9:
                    dsp.append((nodes, {ax + 1: 0.0}))
                else:
                    rect.append((nodes, m, np.cross(m, [1, 0, 0] if abs(m[0]) < 0.9 else [0, 1, 0]), [1]))
                # 对称面不是真支承，不计入评估时排除的约束面（同有限元模块，《有限元》第 41 章线索第 35 条）
            elif l["type"] == "displacement":
                vals = {i + 1: float(l[k]) for i, k in enumerate(("ux_mm", "uy_mm", "uz_mm")) if k in l}
                if not vals:
                    raise ValueError("给定位移至少要写 ux_mm、uy_mm、uz_mm 之一")
                dsp.append((nodes, vals))
                constrained |= nodes
            elif l["type"] in ("torque", "moment"):
                pts = tri_points(tris, P)
                if l["type"] == "moment":
                    mv = np.array(l["vector_nmm"], float)
                    if not np.linalg.norm(mv):
                        raise ValueError("力矩的大小是 0")
                    o, d, T = face_area_centroid(tris, P)[1], mv / np.linalg.norm(mv), float(np.linalg.norm(mv))
                else:
                    (o, d), T = _axis(l), float(l["value_nmm"])
                o, d = np.asarray(o, float), np.asarray(d, float)
                J = sum(float(np.dot(r, r)) * wj for _k, _N, x, _n, wj in pts for r in [(x - o) - d * np.dot(x - o, d)])
                tr_ = lambda x, n, o=o, d=d, T=T, J=J: T / J * np.cross(d, (x - o) - d * np.dot(x - o, d))
                for n, f in consistent_loads(tris, P, tr_, pts).items():
                    forces[n] = forces.get(n, 0) + f
            if l["type"] == "fixed":
                fixed |= nodes
                constrained |= nodes
            elif l["type"] == "cyl_support":
                o, d = _axis(l)
                cyl.append((nodes, o, d, sorted({SUPPORT_DOFS[x] for x in l.get("dofs") or ["radial"]})))
                constrained |= nodes
            elif l["type"] == "force":
                A = sum(_tri_area(P, t) for t in tris)
                v = np.array(l["vector_n"], float)
                for n, f in consistent_loads(tris, P, lambda cc, nn, v=v, A=A: v / A).items():
                    forces[n] = forces.get(n, 0) + f
            elif l["type"] == "pressure":
                p = float(l["value_mpa"])
                for n, f in consistent_loads(tris, P, lambda cc, nn, p=p: -p * nn).items():
                    forces[n] = forces.get(n, 0) + f
        seen = set(fixed)
        for nodes, o, d, dofs in cyl:
            nodes -= seen
            seen |= nodes
        cyl = [x for x in cyl if x[0]]
        ref = float(setup.get("ref_temp_c", 20.0))
        T0 = float((tr or {}).get("t0_c", ref))
        inp = os.path.join(tmp, "job.inp")
        with open(inp, "w") as w:
            w.write("*HEADING\nWenQuest thermal\n*NODE, NSET=NALL\n")
            for t, p in zip(ntags, xyz):
                w.write("{},{:.9g},{:.9g},{:.9g}\n".format(t, *p))
            w.write("*ELEMENT, TYPE=C3D10, ELSET=EALL\n")
            for i, e in enumerate(tets, 1):
                w.write("{},{}\n".format(i, ",".join(str(int(e[j])) for j in GMSH2CCX_TET10)))
            if fixed:
                _nset(w, "FIX", fixed)
            for kk, (nodes, o, d, dofs) in enumerate(cyl, 1):
                _nset(w, f"CYL{kk}", nodes)
                a, b = np.asarray(o, float), np.asarray(o, float) + 100 * np.asarray(d, float)
                w.write("*TRANSFORM, NSET=CYL{}, TYPE=C\n{}\n".format(kk, ",".join(f"{x:.9g}" for x in [*a, *b])))
            for kk, (nodes, a, b, _dofs) in enumerate(rect, 1):
                _nset(w, f"REC{kk}", nodes)
                w.write("*TRANSFORM, NSET=REC{}, TYPE=R\n{}\n".format(kk, ",".join(f"{x:.9g}" for x in [*a, *b])))
            for kk, (nodes, _vals) in enumerate(dsp, 1):
                _nset(w, f"DSP{kk}", nodes)
            w.write(f"*MATERIAL, NAME=M\n*CONDUCTIVITY\n{k:.9g}\n*SPECIFIC HEAT\n{c:.9g}\n*DENSITY\n{rho:.9g}\n")
            if kind == "thermo_mech":
                w.write("*ELASTIC\n{:.9g},{:.9g}\n*EXPANSION, ZERO={:.9g}\n{:.9g}\n".format(
                    mat["elastic_modulus_mpa"], mat["poisson_ratio"], ref, mat["thermal_expansion_per_k"]))
            w.write("*SOLID SECTION, ELSET=EALL, MATERIAL=M\n")
            w.write(f"*INITIAL CONDITIONS, TYPE=TEMPERATURE\nNALL,{T0:.9g}\n")
            w.write("*STEP{}\n".format(", INC=100000" if tr else ""))
            if kind == "thermo_mech":
                w.write(f"*COUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE, SOLVER={SOLVER}\n1.,1.\n")
            elif tr:
                # 隐式（后向欧拉）时间积分：步长取 时长/（4×输出点数），至少 200、至多 400 步，误差约 1–2%
                n_inc = min(400, max(200, 4 * int(tr.get("steps", 50))))
                # ADR-0201 F1-8：步长比 h²/α 小得多时，一致质量的后向欧拉会出“比初温还冷”的假冷点——
                # 步长下限取 h²/(60α)（h²/(6α) 的十分之一），时长太短时减少增量数（至少 10 个）
                alpha = k / (rho * c)                                  # mm²/s
                dt_min = h_mesh ** 2 / (60 * alpha)
                n_inc = max(10, min(n_inc, int(float(tr["duration_s"]) / dt_min)))
                dt = float(tr["duration_s"]) / n_inc
                w.write("*HEAT TRANSFER, DIRECT, SOLVER={}\n{:.9g},{:.9g}\n".format(SOLVER, dt, float(tr["duration_s"])))
            else:
                w.write(f"*HEAT TRANSFER, STEADY STATE, SOLVER={SOLVER}\n1.,1.\n")
            if fixed_t or fixed or cyl or rect or dsp:
                w.write("*BOUNDARY\n")
                for n, v in fixed_t.items():
                    w.write(f"{n},11,11,{v:.9g}\n")
                if fixed:
                    w.write("FIX,1,3,0\n")
                for kk, (_, _, _, dofs) in enumerate(cyl, 1):
                    w.writelines(f"CYL{kk},{dof},{dof},0\n" for dof in dofs)
                for kk, (_, _, _, dofs) in enumerate(rect, 1):
                    w.writelines(f"REC{kk},{dof},{dof},0\n" for dof in dofs)
                for kk, (_, vals) in enumerate(dsp, 1):
                    w.writelines(f"DSP{kk},{dof},{dof},{v:.9g}\n" for dof, v in sorted(vals.items()))
            if films:
                w.write("*FILM\n")
                for (e, fn), tinf, hh in films:
                    w.write(f"{e},F{fn},{tinf:.9g},{hh:.9g}\n")
            if dflux:
                w.write("*DFLUX\n" + "\n".join(dflux) + "\n")
            if forces:
                w.write("*CLOAD\n")
                for n, f in forces.items():
                    for dd in range(3):
                        if abs(f[dd]) > 0:
                            w.write(f"{int(n)},{dd + 1},{f[dd]:.9g}\n")
            freq = max(1, n_inc // min(int(tr.get("steps", 50)), 100)) if tr else 1
            w.write("*NODE FILE{}\nNT{}\n".format(f", FREQUENCY={freq}" if tr else "", ",U" if kind == "thermo_mech" else ""))
            if kind == "thermo_mech":
                w.write("*EL FILE\nS\n")
            w.write("*END STEP\n")
        cards = {"BOUNDARY": "固定温度 / 支承"} if (fixed_t or fixed or cyl or rect or dsp) else {}
        if films:
            cards["FILM"] = "对流换热"
        if dflux:
            cards["DFLUX"] = "热流 / 体发热"
        if forces:
            cards["CLOAD"] = "机械载荷"
        nsets = {"FIX": "固定支承"} if fixed else {}
        nsets.update({f"CYL{kk}": "圆柱面支承" for kk in range(1, len(cyl) + 1)})
        nsets.update({f"REC{kk}": "对称面" for kk in range(1, len(rect) + 1)})
        nsets.update({f"DSP{kk}": "给定位移 / 对称面" for kk in range(1, len(dsp) + 1)})
        safety.verify_inp(inp, cards, nsets)                # ADR-0201 F1-4
        r = _ccx(ccx, tmp, setup.get("time_limit_s", TIME_LIMIT_S))
        frd = os.path.join(tmp, "job.frd")
        if r.returncode != 0 or not os.path.exists(frd) or "*ERROR" in r.stdout:
            err = [x for x in (r.stdout + r.stderr).splitlines() if "ERROR" in x or "error" in x]
            raise RuntimeError("求解失败：" + ("；".join(err[-3:]) or (r.stdout + r.stderr)[-400:]))
        blocks = read_frd_all(frd)
        surf = np.concatenate([tris_of[f] for f in all_faces])
        face_of = np.concatenate([np.full(len(tris_of[f]), f) for f in all_faces])
        n_el, n_nodes = len(tets), len(ntags)
    temps = [(t, b) for t, nm, b in blocks if nm == "NDTEMP"]
    if not temps:
        raise RuntimeError("求解结果里没有温度")
    T = {n: v[0] for n, v in temps[-1][1].items()}
    corner = surf[:, :3]
    used_nodes = np.unique(corner)
    pos = np.array([P[int(n)] for n in used_nodes])
    TS = np.array([T.get(int(n), T0) for n in used_nodes])
    tri_idx = np.searchsorted(used_nodes, corner)
    allid = np.array(sorted(T), np.int64)
    allT = np.array([T[int(n)] for n in allid])
    imax, imin = int(allT.argmax()), int(allT.argmin())

    def mean_on(faces):
        A = Tsum = 0.0
        for f in faces:
            for t in tris_of[f]:
                a = _tri_area(P, t)
                A += a
                Tsum += a * np.mean([T.get(int(n), T0) for n in t[:3]])
        return Tsum / A if A else None, A
    out_w, groups = 0.0, []
    for gi, faces, hcoef, tinf in film_groups:
        tm, A = mean_on(faces)
        q = hcoef * A * 1e-6 * (tm - tinf)
        out_w += q
        groups.append({"load": gi, "area_m2": round(A * 1e-6, 6), "mean_c": round(float(tm), 3), "heat_w": round(float(q), 3)})
    stats = {"analysis": kind, "nodes": n_nodes, "elements": n_el, "mesh_size_mm": round(h_mesh, 3),
             "seconds": round(time.time() - t0, 1), "volume_mm3": round(vol, 1),
             "t_max_c": round(float(allT[imax]), 3), "t_max_at": [round(float(x), 3) for x in P[int(allid[imax])]],
             "t_min_c": round(float(allT[imin]), 3), "t_min_at": [round(float(x), 3) for x in P[int(allid[imin])]],
             "t_surface_mean_c": round(mean_on(all_faces)[0], 3), "heat_in_w": round(power_in, 3),
             "heat_out_convection_w": round(out_w, 3), "film_groups": groups}
    if tr:
        # ADR-0201 F1-8：全过程（每个输出时刻）的最低、最高温度不应越过初温与给定温度的范围（没有热源时上限也不越）
        bounds = [T0, *fixed_t.values(), *(g[3] for g in film_groups)]
        lo, hi = min(bounds), max(bounds)
        tmin = min(min(v[0] for v in b.values()) for _t, b in temps)
        tmax = max(max(v[0] for v in b.values()) for _t, b in temps)
        span = max(hi - lo, 1.0)
        under = lo - tmin
        over = (tmax - hi) if power_in <= 0 else 0.0
        stats["range_check"] = {"bound_low_c": round(lo, 4), "bound_high_c": round(hi, 4), "min_c": round(float(tmin), 4),
                                "max_c": round(float(tmax), 4), "undershoot_k": round(float(under), 4),
                                "overshoot_k": round(float(over), 4), "increments": n_inc, "ok": bool(max(under, over) <= 0.01 * span)}
        stats["series"] = [[0.0, T0, T0]] + [[round(t, 4), round(float(max(b[n][0] for n in b)), 4),
                            round(float(np.mean([v[0] for v in b.values()])), 4)] for t, b in temps]
    surface = {"positions": np.round(pos, 4), "triangles": tri_idx.astype(np.int32),
               "face_of_triangle": face_of.astype(np.int32), "temp": np.round(TS, 4),
               "vm": np.zeros(len(pos)), "u": np.zeros((len(pos), 3))}
    if kind == "thermo_mech":
        disp = {n: v for t, nm, b in blocks if nm == "DISP" for n, v in b.items()}
        stress = {n: v for t, nm, b in blocks if nm == "STRESS" for n, v in b.items()}
        vm_all = {n: von_mises(s) for n, s in stress.items()}
        U = np.array([disp.get(int(n), [0, 0, 0])[:3] for n in used_nodes])
        surface["u"] = np.round(U, 7)
        surface["vm"] = np.round(np.array([vm_all.get(int(n), 0.0) for n in used_nodes]), 4)
        vid = np.array(sorted(vm_all), np.int64)
        vv = np.array([vm_all[int(n)] for n in vid])
        ok = np.ones(len(vid), bool)
        if constrained:
            from scipy.spatial import cKDTree
            cp = np.array([P[n] for n in constrained])
            dist, _ = cKDTree(cp).query(np.array([P[int(n)] for n in vid]))
            ok = dist > 1.5 * h_mesh
            if not ok.any():
                ok[:] = True
        ie = int(np.argmax(np.where(ok, vv, -1)))
        umag = np.linalg.norm(U, axis=1)
        stats.update(vm_max_mpa=round(float(vv[ie]), 3), vm_max_at=[round(float(x), 3) for x in P[int(vid[ie])]],
                     vm_peak_all_mpa=round(float(vv.max()), 3), u_max_mm=round(float(umag.max()), 6),
                     u_max_at=[round(float(x), 3) for x in pos[int(umag.argmax())]])
        materials.safety(stats, mat, optional=bool(setup.get("strength_optional")))
    aux = {"T": T, "nodes": P}
    if kind == "thermo_mech":
        aux.update(U=disp, vm=vm_all)
    return stats, surface, aux
