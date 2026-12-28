"""几何体检（ADR-0290，细则-F12 决定 1、2）：求解前查一个 STEP 里的几块实体（重叠、贴合、分开）、零件之间的重叠与缝隙、
窄条面与短边，自动认出零件之间贴合的面（候选连接）。只用 gmsh 自带的 OpenCascade；不联网、不调用 LLM。

面号：与 `geometry.faces` 相同——每个零件单独读入时的面号（一个 STEP 里几块贴合的实体先粘合再编号）。几个零件放进同一个 gmsh
模型时面号会变，这里按面的形心与面积对回各零件自己的面号；对不上的面（一个 STEP 里几块实体还没拆分 / 合并时）不参与认接触。
"""

from __future__ import annotations

import math
import tempfile
from pathlib import Path

import numpy as np

from analysis.fea import geometry as G

REL_TOL = 1e-6              # 布尔容差缺省：模型包围盒对角线 × 1e-6（线索 #59(2)）
OVERLAP_REL = 1e-6          # 两块重叠体积超过较小一块的这个比例才算重叠（吸收贴合面的数值残余）
NARROW_RATIO = 0.1          # 窄条面、短边：宽度 / 长度小于单元尺寸的这个比例（细则-F12 决定 1）
PARALLEL = 0.999            # 两平面法向反平行、两圆柱轴线平行的余弦门槛
SAMPLE = 25                 # 认贴合时每个面取的样点数上限


def _bbox_gap(a, b) -> float:
    """两个包围盒之间的距离（重叠时为 0）"""
    d = [max(a[i] - b[i + 3], b[i] - a[i + 3], 0.0) for i in range(3)]
    return math.sqrt(sum(x * x for x in d))


def _solids_report(gmsh, tol: float) -> dict:
    """当前模型（一个 STEP、没粘合）里各块实体：体积、形心、两两关系（重叠 / 贴合 / 分开）"""
    vols = [t for _, t in gmsh.model.getEntities(3)]
    solids = [{"volume_mm3": round(gmsh.model.occ.getMass(3, v), 4),
               "center_mm": [round(x, 4) for x in gmsh.model.occ.getCenterOfMass(3, v)]} for v in vols]
    boxes = [gmsh.model.getBoundingBox(3, v) for v in vols]
    overlaps, touching, separate = [], [], []
    for i in range(len(vols)):
        for j in range(i + 1, len(vols)):
            if _bbox_gap(boxes[i], boxes[j]) > tol:
                separate.append([i, j])
                continue
            out, _ = gmsh.model.occ.intersect([(3, vols[i])], [(3, vols[j])], removeObject=False, removeTool=False)
            gmsh.model.occ.synchronize()
            ov = sum(gmsh.model.occ.getMass(d, t) for d, t in out if d == 3)
            cen = None
            if out:
                cen = [round(x, 3) for x in gmsh.model.occ.getCenterOfMass(*out[0])]
                gmsh.model.occ.remove(out, recursive=True)
                gmsh.model.occ.synchronize()
            small = min(solids[i]["volume_mm3"], solids[j]["volume_mm3"])
            if ov > OVERLAP_REL * small:
                overlaps.append({"solids": [i, j], "volume_mm3": round(ov, 4), "center_mm": cen})
                continue
            d = gmsh.model.occ.getDistance(3, vols[i], 3, vols[j])[0]
            (touching if 0 <= d <= tol else separate).append([i, j])
    groups = _components(len(vols), touching)
    return {"solids": solids, "overlaps": overlaps, "touching": touching, "groups": groups}


def _components(n: int, pairs: list) -> list[list[int]]:
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b in pairs:
        parent[find(a)] = find(b)
    out: dict = {}
    for i in range(n):
        out.setdefault(find(i), []).append(i)
    return sorted(out.values())


def _narrow(gmsh, h: float) -> tuple[list, list]:
    """窄条面（面积 / 最长边 < 0.1 h，即平均宽度）与短边（长 < 0.1 h），面号为当前模型的面号"""
    faces, edges = [], []
    lim = NARROW_RATIO * h
    for _, f in gmsh.model.getEntities(2):
        bnd = [abs(t) for _, t in gmsh.model.getBoundary([(2, f)], oriented=False)]
        lmax = max((gmsh.model.occ.getMass(1, e) for e in bnd), default=0.0)
        if lmax <= 0:
            continue
        w = gmsh.model.occ.getMass(2, f) / lmax
        if w < lim:
            faces.append({"face": int(f), "width_mm": round(w, 6),
                          "center_mm": [round(x, 3) for x in gmsh.model.occ.getCenterOfMass(2, f)]})
    for _, e in gmsh.model.getEntities(1):
        ln = gmsh.model.occ.getMass(1, e)
        if ln < lim:
            edges.append({"edge": int(e), "length_mm": round(ln, 6),
                          "center_mm": [round(x, 3) for x in gmsh.model.occ.getCenterOfMass(1, e)]})
    return faces, edges


def body(step_path: str, tol: float | None = None, mesh_size_mm: float | None = None) -> dict:
    """一个零件的 STEP：几块实体的关系、窄条面、短边。tol 不写取对角线 × 1e-6；mesh_size_mm 不写取对角线 / 40"""
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        p = str(Path(tmp) / "part.step")
        Path(p).write_bytes(Path(step_path).read_bytes())
        gmsh.clear()
        gmsh.option.restoreDefaults()
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.Verbosity", 1)
        gmsh.model.add("check")
        gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
        gmsh.model.occ.importShapes(p)
        gmsh.model.occ.synchronize()
        bb = gmsh.model.getBoundingBox(-1, -1)
        diag = math.dist(bb[:3], bb[3:])
        tol = tol or REL_TOL * diag
        h = mesh_size_mm or diag / 40
        out = {"diag_mm": round(diag, 4), "tolerance_mm": tol, "mesh_size_mm": h}
        if len(gmsh.model.getEntities(3)) > 1:
            out.update(_solids_report(gmsh, tol))
        else:
            out["solids"] = [{"volume_mm3": round(sum(gmsh.model.occ.getMass(3, t) for _, t in gmsh.model.getEntities(3)), 4)}]
        gmsh.clear()
    nf, ne = _narrow_in_study_numbering(step_path, h)
    out["narrow_faces"], out["short_edges"] = nf, ne
    out["counts"] = {"solids": len(out["solids"]), "narrow_faces": len(nf), "short_edges": len(ne)}   # 报告引用（数字要有出处）
    return out


def _narrow_in_study_numbering(step_path: str, h: float) -> tuple[list, list]:
    """窄条面、短边按算例的面号（geometry.load_step 读法：几块贴合的实体先粘合）"""
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        try:
            G.load_step(gmsh, step_path, tmp, require_solid=False)
        except ValueError:
            return [], []
        return _narrow(gmsh, h)


def _face_samples(gmsh, f: int, n: int = SAMPLE) -> np.ndarray:
    """面上的样点：面网格的节点（模型已划过 2 维网格），太多时均匀抽取"""
    _, xyz, _ = gmsh.model.mesh.getNodes(2, f, includeBoundary=False)
    pts = np.asarray(xyz, float).reshape(-1, 3)
    if not len(pts):
        pts = np.asarray([gmsh.model.occ.getCenterOfMass(2, f)], float)
    if len(pts) > n:
        pts = pts[np.linspace(0, len(pts) - 1, n).astype(int)]
    return pts


def _compatible(a: dict, b: dict) -> bool:
    """能面对面贴合的一对面：两平面法向反平行；或两圆柱轴线平行、同轴（轴心距小于两半径之差加 1 % 半径）"""
    if a["kind"] == b["kind"] == "plane" and "normal" in a and "normal" in b:
        return float(np.dot(a["normal"], b["normal"])) < -PARALLEL
    if a["kind"] == b["kind"] == "cylinder" and "axis" in a and "axis" in b:
        if abs(float(np.dot(a["axis"], b["axis"]))) < PARALLEL:
            return False
        d = np.asarray(a["axis"], float)
        v = np.asarray(b["axis_origin"], float) - np.asarray(a["axis_origin"], float)
        off = float(np.linalg.norm(v - np.dot(v, d) * d))
        return off <= abs(a["radius_mm"] - b["radius_mm"]) + 0.01 * max(a["radius_mm"], b["radius_mm"])
    return False


def between(bodies: list[dict], tol: float | None = None, gap_max_mm: float | None = None) -> dict:
    """几个零件之间：重叠（体积）、贴合的面（候选连接）、缝隙（大于容差、不超过 gap_max_mm 的面对面间隙）。
    bodies：[{"id", "step_path"}]。面号是各零件自己的面号（与算例一致）"""
    infos = {b["id"]: {f["id"]: f for f in G.faces(b["step_path"])[0]} for b in bodies}
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        gmsh.clear()
        gmsh.option.restoreDefaults()
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.Verbosity", 1)
        gmsh.model.add("between")
        gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
        owner, vols = {}, {}
        for k, b in enumerate(bodies):
            p = str(Path(tmp) / f"b{k}.step")
            Path(p).write_bytes(Path(b["step_path"]).read_bytes())
            got = gmsh.model.occ.importShapes(p)
            gmsh.model.occ.synchronize()
            vols[b["id"]] = [t for d, t in got if d == 3]
            for d, t in got:
                for _, f in gmsh.model.getBoundary([(d, t)], oriented=False, recursive=False) if d == 3 else [(2, t)] if d == 2 else []:
                    owner[abs(f)] = b["id"]
        bb = gmsh.model.getBoundingBox(-1, -1)
        diag = math.dist(bb[:3], bb[3:])
        tol = tol or REL_TOL * diag
        gmax = gap_max_mm or diag / 40
        gmsh.option.setNumber("Mesh.MeshSizeMax", diag / 30)
        gmsh.model.mesh.generate(2)
        # 合并模型里的面 → 各零件自己的面号（形心、面积对上）
        local = {}
        for _, f in gmsh.model.getEntities(2):
            bid = owner.get(f)
            if bid is None:
                continue
            c = np.asarray(gmsh.model.occ.getCenterOfMass(2, f))
            a = gmsh.model.occ.getMass(2, f)
            for fid, inf in infos[bid].items():
                if abs(inf["area_mm2"] - a) <= 1e-3 * max(a, 1e-9) + 1e-3 and np.linalg.norm(c - inf["center"]) <= 1e-3 * diag + 1e-4:
                    local[f] = (bid, fid)
                    break
        overlaps = []
        ids = [b["id"] for b in bodies]
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                for va in vols[ids[i]]:
                    for vb in vols[ids[j]]:
                        if _bbox_gap(gmsh.model.getBoundingBox(3, va), gmsh.model.getBoundingBox(3, vb)) > tol:
                            continue
                        out, _ = gmsh.model.occ.intersect([(3, va)], [(3, vb)], removeObject=False, removeTool=False)
                        gmsh.model.occ.synchronize()
                        ov = sum(gmsh.model.occ.getMass(d, t) for d, t in out if d == 3)
                        if out:
                            cen = [round(x, 3) for x in gmsh.model.occ.getCenterOfMass(*out[0])]
                            gmsh.model.occ.remove(out, recursive=True)
                            gmsh.model.occ.synchronize()
                        small = min(gmsh.model.occ.getMass(3, va), gmsh.model.occ.getMass(3, vb))
                        if ov > OVERLAP_REL * small:
                            overlaps.append({"bodies": [ids[i], ids[j]], "volume_mm3": round(ov, 4), "center_mm": cen})
        cands, gaps = [], []
        fl = sorted(local)
        boxes = {f: gmsh.model.getBoundingBox(2, f) for f in fl}
        for x in range(len(fl)):
            fa = fl[x]
            ba, ia = local[fa]
            for y in range(x + 1, len(fl)):
                fb = fl[y]
                bb_, ib = local[fb]
                if ba == bb_ or _bbox_gap(boxes[fa], boxes[fb]) > gmax:
                    continue
                A, B = infos[ba][ia], infos[bb_][ib]
                if not _compatible(A, B):
                    continue
                d = gmsh.model.occ.getDistance(2, fa, 2, fb)[0]
                if d < 0 or d > gmax:
                    continue
                if A["kind"] == "plane" and d > tol:          # 缝隙要面对面：两平面沿法向的间距就是最近距离（错开的两面不算）
                    sep = abs(float(np.dot(np.asarray(B["center"], float) - A["center"], A["normal"])))
                    if abs(sep - d) > max(tol, 1e-3 * d) + 1e-6:
                        continue
                pts = _face_samples(gmsh, fa)
                cl = np.asarray(gmsh.model.getClosestPoint(2, fb, pts.ravel().tolist())[0], float).reshape(-1, 3)
                share = float(np.mean(np.linalg.norm(cl - pts, axis=1) <= d + max(tol, 1e-3 * d) + 1e-9))
                if share <= 0:
                    continue                         # 只在边上碰到（例如两块垂直相接），不是面对面
                rec = {"a": {"body": ba, "faces": [ia]}, "b": {"body": bb_, "faces": [ib]}, "kind": A["kind"],
                       "distance_mm": round(d, 9), "overlap_share": round(share, 3)}
                if d <= tol:
                    cands.append(rec)
                else:
                    rec["center_mm"] = [round((p + q) / 2, 3) for p, q in zip(gmsh.model.occ.getDistance(2, fa, 2, fb)[1:4],
                                                                                 gmsh.model.occ.getDistance(2, fa, 2, fb)[4:7])]
                    gaps.append(rec)
        unmatched = sorted({owner[f] for _, f in gmsh.model.getEntities(2) if f in owner and f not in local})
        gmsh.clear()
    return {"tolerance_mm": tol, "gap_max_mm": gmax, "overlaps": overlaps, "candidates": cands, "gaps": gaps,
            "unmatched_bodies": unmatched}


def connected_bodies(study: dict) -> list[list[str]]:
    """按算例里的连接把零件分组（连通块）"""
    ids = [b["id"] for b in study["bodies"]]
    pairs = []
    for c in study.get("connections") or []:
        a = (c.get("a") or c.get("head") or {}).get("body")
        b = (c.get("b") or c.get("thread") or {}).get("body")
        if a in ids and b in ids:
            pairs.append([ids.index(a), ids.index(b)])
    return [[ids[i] for i in g] for g in _components(len(ids), pairs)]


def _conn_faces(study: dict) -> set:
    out = set()
    for c in study.get("connections") or []:
        for k in ("a", "b", "head", "thread"):
            s = c.get(k)
            if isinstance(s, dict):
                out |= {(s["body"], int(f)) for f in s.get("faces") or []}
    return out


def check_study(study: dict) -> tuple[dict, list[str]]:
    """算前几何体检（细则-F12 决定 1）。返回 (报告, 拦下的原因)；原因非空就不求解。只查实体零件；壳、梁不查。
    报告：tolerance_mm、bodies（各零件：几块实体、重叠、贴合、窄条面、短边）、between（零件之间的重叠、候选连接、缝隙）、
    unconnected（没约束也没连到别的零件的一组零件）"""
    prep = study.get("geometry_prep") or {}
    tol = prep.get("tolerance_mm")
    h = (study.get("mesh") or {}).get("size_mm")
    decided = {x["body"]: x["action"] for x in prep.get("multi_solid") or []}
    solids = [b for b in study["bodies"] if b.get("kind", "solid") == "solid"]
    rep: dict = {"bodies": {}, "between": None, "unconnected": []}
    stop: list[str] = []
    for b in solids:
        r = body(b["step_path"], tol, h)
        r["id"] = b["id"]
        rep["bodies"][b["id"]] = r
        rep.setdefault("tolerance_mm", r["tolerance_mm"])
        for ov in r.get("overlaps") or []:
            i, j = ov["solids"]
            stop.append(f"零件 {b['id']} 的 STEP 里第 {i + 1}、{j + 1} 块实体互相重叠 {ov['volume_mm3']:g} mm³（在 {ov['center_mm']} 附近）："
                        "重叠的实体不能粘成一个零件；请回 CAD 改，或拆成几个零件（geometry_prep.multi_solid）")
        if len(r.get("groups") or []) > 1 and not r.get("overlaps") and decided.get(b["id"]) != "split":
            stop.append(f"零件 {b['id']} 的 STEP 里有 {len(r['groups'])} 组互不相连的实体：像是装配体。"
                        "请拆成几个零件、各选材料（geometry_prep.multi_solid 写 split）")
    if len(solids) >= 2:
        bt = between([{"id": b["id"], "step_path": b["step_path"]} for b in solids], tol, h)
        rep["between"] = bt
        fits = {frozenset(((c.get("a") or {}).get("body"), (c.get("b") or {}).get("body")))
                for c in study.get("connections") or [] if c.get("type") == "contact"}
        for ov in bt["overlaps"]:
            if frozenset(ov["bodies"]) in fits:            # 两零件之间写了接触：重叠就是过盈量（压装），照算
                ov["interference_fit"] = True
                continue
            stop.append(f"零件 {ov['bodies'][0]} 与 {ov['bodies'][1]} 互相重叠 {ov['volume_mm3']:g} mm³（在 {ov['center_mm']} 附近）："
                        "重叠的零件算不出对的结果；请回 CAD 改")
        used = _conn_faces(study)
        for c in bt["candidates"]:
            c["connected"] = (c["a"]["body"], c["a"]["faces"][0]) in used or (c["b"]["body"], c["b"]["faces"][0]) in used
        for g in bt["gaps"]:
            g["connected"] = (g["a"]["body"], g["a"]["faces"][0]) in used or (g["b"]["body"], g["b"]["faces"][0]) in used
    if all(st["type"] in ("modal",) for st in study.get("steps") or []):
        return rep, stop                               # 自由模态可以不约束
    held = {x["body"] for x in study.get("supports") or []}
    held |= {c["a"]["body"] for c in study.get("connections") or []           # 另一侧接地的弹簧、衬套、轴承、运动副也是支承（细则-F18）
             if c["type"] in ("spring", "bushing", "bearing", "joint") and not c.get("b")}
    groups = connected_bodies(study)
    if any(st["type"] == "drop" for st in study.get("steps") or []) and groups:
        held |= set(max(groups, key=len))                  # 跌落（细则-F20）：整个产品是自由的，但零件之间要连成一体
    held |= {x["body"] for st in study.get("steps") or [] for x in st.get("initial_velocity") or []}    # 有起步速度的本来就是飞过来的
    for grp in groups:
        if held & set(grp):
            continue
        rep["unconnected"].append(grp)
        near = ""
        bt = rep.get("between") or {}
        cand = [x for x in (bt.get("candidates") or []) + (bt.get("gaps") or []) if {x["a"]["body"], x["b"]["body"]} & set(grp)]
        if cand:
            x = min(cand, key=lambda r: r["distance_mm"])
            near = (f"；离它最近的是零件 {x['b']['body'] if x['a']['body'] in grp else x['a']['body']}：面 {x['a']['faces'][0]} 与面 "
                    f"{x['b']['faces'][0]} 相距 {x['distance_mm']:g} mm，要绑定或接触吗？")
        stop.append(f"零件 {'、'.join(grp)} 没有约束、也没连到别的零件（没连上），算不出来{near}")
    return rep, stop
