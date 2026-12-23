"""几何准备的执行（ADR-0290，细则-F12）：按算例的 geometry_prep 处理 STEP，生成处理后的算例。原 STEP 不改，处理后的几何写到
工作目录；载荷、支承、连接引用的面按面的形心与面积对到新面号，对不上的不猜、报错。只用 gmsh 自带的 OpenCascade；不联网、不调用 LLM。

PR ②：multi_solid（一个 STEP 里几块实体拆成几个零件）。后续 PR 加合并面、修几何、去特征、抽中面、抽梁、对称切割、切分。
"""

from __future__ import annotations

import copy
import json
import math
import tempfile
from pathlib import Path

import numpy as np

from analysis.fea import geometry as G


class PrepError(ValueError):
    pass


def _match_solid(gmsh, vols: list[int], ref: dict, diag: float) -> int | None:
    best = None
    for v in vols:
        vol = gmsh.model.occ.getMass(3, v)
        c = np.asarray(gmsh.model.occ.getCenterOfMass(3, v))
        if abs(vol - ref["volume_mm3"]) <= 1e-3 * ref["volume_mm3"] and np.linalg.norm(c - ref["center_mm"]) <= 1e-3 * diag:
            if best is not None:
                return None                     # 两块一样大、同一形心：认不准
            best = v
    return best


def _write_solids(step_path: str, refs: list[dict], out_dir: Path, stem: str) -> list[str]:
    """把 STEP 里按签名认出的各块实体各存成一个 STEP；认不出、或有块没被认领就报错"""
    paths = []
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        p = str(Path(tmp) / "part.step")
        Path(p).write_bytes(Path(step_path).read_bytes())
        for k, ref in enumerate(refs):
            gmsh.clear()
            gmsh.model.add(f"split{k}")
            gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
            gmsh.model.occ.importShapes(p)
            gmsh.model.occ.synchronize()
            vols = [t for _, t in gmsh.model.getEntities(3)]
            if k == 0 and len(vols) != len(refs):
                raise PrepError(f"{stem}：STEP 里有 {len(vols)} 块实体，拆分写了 {len(refs)} 块；每块都要写明归哪个零件")
            bb = gmsh.model.getBoundingBox(-1, -1)
            v = _match_solid(gmsh, vols, ref["solid"], math.dist(bb[:3], bb[3:]))
            if v is None:
                raise PrepError(f"{stem}：认不出拆分里的第 {k + 1} 块（体积 {ref['solid']['volume_mm3']:g} mm³、形心 "
                                f"{ref['solid']['center_mm']}）：几何可能改过，请重新做几何体检")
            gmsh.model.occ.remove([(3, x) for x in vols if x != v], recursive=True)
            gmsh.model.occ.synchronize()
            q = out_dir / f"{stem}__{ref['id']}.step"
            gmsh.write(str(q))
            paths.append(str(q))
        gmsh.clear()
    return paths


def face_map(old_faces: list[dict], new_faces: dict[str, list[dict]], diag: float) -> dict[int, tuple[str, int]]:
    """旧面号 → (新零件, 新面号)：形心距离 ≤ 1e-6·对角线（至少 1e-4 mm）、面积相对差 ≤ 1e-6、类型相同才算同一个面"""
    out = {}
    tol = max(1e-6 * diag, 1e-4)
    for f in old_faces:
        hits = [(bid, g["id"]) for bid, fs in new_faces.items() for g in fs
                if g["kind"] == f["kind"] and abs(g["area_mm2"] - f["area_mm2"]) <= 1e-6 * f["area_mm2"] + 1e-6
                and math.dist(g["center"], f["center"]) <= tol]
        if len(hits) == 1:
            out[f["id"]] = hits[0]
    return out


def _remap_side(side: dict, body: str, fmap: dict, what: str) -> dict:
    if side.get("body") != body:
        return side
    new = [fmap.get(int(f)) for f in side.get("faces") or []]
    if any(x is None for x in new):
        miss = [f for f, x in zip(side["faces"], new) if x is None]
        raise PrepError(f"{what}引用的面 {miss} 拆分后找不到（可能是几块实体之间贴合的面）：请在拆分后的零件上重新选面")
    owners = {b for b, _ in new}
    if len(owners) > 1:
        raise PrepError(f"{what}的面跨了拆分后的几个零件 {sorted(owners)}：请分成几条，各选一个零件上的面")
    return {**side, "body": owners.pop(), "faces": [f for _, f in new]}


def split(study: dict, out_dir: str | Path) -> tuple[dict, list[str]]:
    """multi_solid 里 action = split 的零件拆成几个零件（新 STEP 写到 out_dir），载荷、支承、连接、探针的面按几何对过去。
    返回 (新算例, 说明)。没有要拆的就原样返回"""
    todo = {x["body"]: x for x in (study.get("geometry_prep") or {}).get("multi_solid") or [] if x["action"] == "split"}
    if not todo:
        return study, []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    st = copy.deepcopy(study)
    notes = []
    bodies = []
    for b in st["bodies"]:
        x = todo.get(b["id"])
        if not x:
            bodies.append(b)
            continue
        if not x.get("solids"):
            raise PrepError(f"零件 {b['id']} 要拆分：每块实体写一行（新零件 id、材料、体积与形心）")
        paths = _write_solids(b["step_path"], x["solids"], out_dir, b["id"])
        old, solid = G.faces(b["step_path"])
        diag = math.dist(solid["bbox_mm"][:3], solid["bbox_mm"][3:])
        new = {s["id"]: G.faces(p)[0] for s, p in zip(x["solids"], paths)}
        fmap = face_map(old, new, diag)
        for s, p in zip(x["solids"], paths):
            nb = {k: v for k, v in b.items() if k not in ("id", "step_path", "material", "step_sha256", "face_signatures")}
            bodies.append({**nb, "id": s["id"], "step_path": p, **({"material": s["material"]} if s.get("material") else {})})
        for key in ("supports", "loads"):
            st[key] = [_remap_side(it, b["id"], fmap, f"{key}[{i}]") if it.get("body") == b["id"] else it
                       for i, it in enumerate(st.get(key) or [])]
        for i, c in enumerate(st.get("connections") or []):
            for k in ("a", "b", "head", "thread"):
                if isinstance(c.get(k), dict):
                    c[k] = _remap_side(c[k], b["id"], fmap, f"connections[{i}].{k}")
        for i, pr in enumerate(st.get("probes") or []):
            if pr.get("section"):
                pr["section"] = _remap_side(pr["section"], b["id"], fmap, f"probes[{i}]")
        notes.append(f"零件 {b['id']} 的 STEP 有 {len(paths)} 块实体，按几何准备拆成 {'、'.join(s['id'] for s in x['solids'])}")
    st["bodies"] = bodies
    return st, notes


# ---------------------------------------------------------------- PR ③：合并碎面、修几何、去小特征

DEFEATURE_AREA = 0.05        # 去特征后，被引用的面面积变化超过 5 % 就不认（载荷面积变了，总力会跟着变）
MERGE_AREA = 1e-3            # 合并碎面后，被引用的面面积必须不变（变了说明它被并进了更大的面）


def _referenced(study: dict, bid: str) -> set[int]:
    from analysis.fea import facesig

    out = {int(f) for b, fs in facesig._refs(study) if b == bid for f in fs}
    for pr in study.get("probes") or []:
        s = pr.get("section") or {}
        if s.get("body") == bid:
            out |= {int(f) for f in s.get("faces") or []}
    return out


def _inside_point(gmsh, v: int):
    c = gmsh.model.occ.getCenterOfMass(3, v)
    if gmsh.model.isInside(3, v, list(c)):
        return c
    bb = gmsh.model.getBoundingBox(3, v)
    for i in range(1, 8):
        for j in range(1, 8):
            for k in range(1, 8):
                p = [bb[0] + (bb[3] - bb[0]) * i / 8, bb[1] + (bb[4] - bb[1]) * j / 8, bb[2] + (bb[5] - bb[2]) * k / 8]
                if gmsh.model.isInside(3, v, p):
                    return p
    return None


def _process(step_path: str, out_path: Path, *, repair: bool, defeature: list[int], merge: bool, tol: float) -> dict:
    """在 gmsh 里按顺序修几何 → 去特征 → 合并碎面，存成 STEP。返回体积等记录；做不成抛 PrepError"""
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        vols = G.load_step(gmsh, step_path, tmp)
        v0 = sum(gmsh.model.occ.getMass(3, t) for _, t in vols)
        rec: dict = {"volume_before_mm3": round(v0, 4)}
        if repair:
            gmsh.model.occ.healShapes(vols, tolerance=tol, fixDegenerated=True, fixSmallEdges=True, fixSmallFaces=True,
                                      sewFaces=True, makeSolids=True)
            gmsh.model.occ.synchronize()
            vols = gmsh.model.getEntities(3)
            rec["volume_after_repair_mm3"] = round(sum(gmsh.model.occ.getMass(3, t) for _, t in vols), 4)
        if defeature:
            have = {t for _, t in gmsh.model.getEntities(2)}
            miss = [f for f in defeature if f not in have]
            if miss:
                raise PrepError(f"要去掉的面 {miss} 不在这个零件上")
            try:
                gmsh.model.occ.defeature([t for _, t in vols], list(defeature), removeVolume=True)
                gmsh.model.occ.synchronize()
            except Exception as e:  # noqa: BLE001 — OpenCascade 去不掉时抛的是通用异常
                raise PrepError(f"去不掉面 {defeature}（OpenCascade：{e}）：少选几个面再试，或回 CAD 改") from None
            vols = gmsh.model.getEntities(3)
            rec["volume_after_defeature_mm3"] = round(sum(gmsh.model.occ.getMass(3, t) for _, t in vols), 4)
        if merge:
            gmsh.option.setNumber("Geometry.OCCUnionUnify", 1)
            bb = gmsh.model.getBoundingBox(-1, -1)
            s = 1e-3 * math.dist(bb[:3], bb[3:])
            p = _inside_point(gmsh, vols[0][1])
            if p is None:
                raise PrepError("找不到实体内部的点，合并碎面做不成")
            box = gmsh.model.occ.addBox(p[0] - s / 2, p[1] - s / 2, p[2] - s / 2, s, s, s)
            # 与实体内部的小块求并：并完按同一曲面合并相邻面。一个零件由几块贴合的实体组成时一起并成一块（同一种材料）
            gmsh.model.occ.fuse([vols[0]], list(vols[1:]) + [(3, box)])
            gmsh.model.occ.synchronize()
            vols = gmsh.model.getEntities(3)
        v1 = sum(gmsh.model.occ.getMass(3, t) for _, t in vols)
        rec["volume_after_mm3"] = round(v1, 4)
        gmsh.write(str(out_path))
        gmsh.clear()
    return rec


def heal(study: dict, out_dir: str | Path) -> tuple[dict, list[str], list[dict]]:
    """geometry_prep 的 repair、defeature、merge_faces：每个零件处理后另存 STEP，被引用的面按几何对到新面号。
    返回 (新算例, 说明, 去掉的特征 [{body, face, center_mm, bbox}]——算完查它们是否在最大应力附近)"""
    from analysis.fea import facesig

    prep = study.get("geometry_prep") or {}
    rep, mrg = set(prep.get("repair") or []), set(prep.get("merge_faces") or [])
    dft = {}
    for x in prep.get("defeature") or []:
        dft.setdefault(x["body"], []).extend(int(f) for f in x["faces"])
    todo = rep | mrg | set(dft)
    if not todo:
        return study, [], []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    st = copy.deepcopy(study)
    notes, removed = [], []
    ids = [b["id"] for b in st["bodies"]]
    for bid in sorted(todo):
        if bid not in ids:
            raise PrepError(f"几何准备里的零件 {bid} 不在算例里")
        b = st["bodies"][ids.index(bid)]
        used = _referenced(st, bid)
        clash = sorted(set(dft.get(bid, [])) & used)
        if clash:
            raise PrepError(f"零件 {bid} 的面 {clash} 上有载荷、支承或连接，不能去掉")
        old, solid = G.faces(b["step_path"])
        oldby = {int(f["id"]): f for f in old}
        for f in dft.get(bid, []):
            if f in oldby:
                removed.append({"body": bid, "face": f, "kind": oldby[f]["kind"], "center_mm": oldby[f]["center"],
                                "bbox": oldby[f]["bbox"], **({"radius_mm": oldby[f]["radius_mm"]} if "radius_mm" in oldby[f] else {})})
        diag = math.dist(solid["bbox_mm"][:3], solid["bbox_mm"][3:])
        q = out_dir / f"{bid}__prep.step"
        rec = _process(b["step_path"], q, repair=bid in rep, defeature=sorted(set(dft.get(bid, []))), merge=bid in mrg,
                       tol=prep.get("tolerance_mm") or 1e-6 * diag)
        new, _ = G.faces(str(q))
        exact = face_map([oldby[i] for i in used if i in oldby], {bid: new}, diag)
        free = _area_free(st, bid)
        fmap = {}
        for i in sorted(used):
            if i in exact:
                fmap[i] = exact[i][1]
                continue
            if i not in oldby:
                raise PrepError(f"零件 {bid} 的面 {i} 不存在")
            nid, why = facesig.match(facesig.signature(oldby[i]), new, diag)
            if bid in mrg and i in free:              # 合并碎面：并进了相邻的大面，而这个面上只有与面积无关的支承、力、连接
                host = _host_face(str(q), oldby[i], new, diag)
                if host is not None:
                    nid, why = host, ""
                    ratio = next(float(f["area_mm2"]) for f in new if int(f["id"]) == nid) / float(oldby[i]["area_mm2"])
                    if abs(ratio - 1) > MERGE_AREA:
                        notes.append(f"零件 {bid} 的面 {i} 合并碎面后并进面 {nid}（面积 {ratio:.4g} 倍）；"
                                     "上面只有固定、对称、强制位移、合力或连接，与面积无关，照用")
                    fmap[i] = nid
                    continue
            if nid is None:
                raise PrepError(f"零件 {bid} 处理后认不出原来的面 {i}：{why}")
            ratio = next(float(f["area_mm2"]) for f in new if int(f["id"]) == nid) / float(oldby[i]["area_mm2"])
            if bid in mrg and abs(ratio - 1) > MERGE_AREA:
                raise PrepError(f"零件 {bid} 的面 {i} 合并碎面后面积变成原来的 {ratio:.3g} 倍（被并进了更大的面）：上面有载荷、"
                                "支承或连接，这个零件不合并碎面，或先把那条载荷改到整面上")
            if abs(ratio - 1) > DEFEATURE_AREA:
                raise PrepError(f"零件 {bid} 的面 {i} 处理后面积变成原来的 {ratio:.3g} 倍：上面的载荷、支承会跟着变，不处理")
            if abs(ratio - 1) > 1e-6:
                notes.append(f"零件 {bid} 的面 {i} 去特征后面积变成原来的 {ratio:.4g} 倍（与去掉的特征相邻）")
            fmap[i] = nid
        _apply_map(st, bid, fmap)
        b["step_path"] = str(q)
        for k in ("step_sha256", "face_signatures"):
            b.pop(k, None)
        what = [w for w, on in (("修几何", bid in rep), (f"去掉 {len(set(dft.get(bid, [])))} 个小特征面", bid in dft),
                                ("合并同一曲面上的碎面", bid in mrg)) if on]
        notes.append(f"零件 {bid}：{'、'.join(what)}；体积 {rec['volume_before_mm3']:g} → {rec['volume_after_mm3']:g} mm³；"
                     f"面数 {len(old)} → {len(new)}")
    return st, notes, removed


AREA_FREE = {"fixed", "displacement", "symmetry", "force", "bonded", "contact"}     # 结果与面积无关的支承、载荷、连接


def _area_free(st: dict, bid: str) -> set[int]:
    """零件 bid 上只被“与面积无关”的条目引用的面（合并碎面后面变大也照用）：固定、强制位移、对称、合力、绑定、接触"""
    use: dict[int, set] = {}
    for x in (st.get("supports") or []) + (st.get("loads") or []):
        if x.get("body") == bid:
            for f in x.get("faces") or []:
                use.setdefault(int(f), set()).add(x["type"])
    for lc in st.get("load_cases") or []:
        for x in lc.get("loads") or []:
            if x.get("body") == bid:
                for f in x.get("faces") or []:
                    use.setdefault(int(f), set()).add(x["type"])
    for c in st.get("connections") or []:
        for k in ("a", "b", "head", "thread"):
            sd = c.get(k) or {}
            if sd.get("body") == bid:
                for f in sd.get("faces") or []:
                    use.setdefault(int(f), set()).add(c["type"])
    for pr in st.get("probes") or []:
        sd = pr.get("section") or {}
        if sd.get("body") == bid:
            for f in sd.get("faces") or []:
                use.setdefault(int(f), set()).add("probe")
    return {f for f, ts in use.items() if ts <= AREA_FREE}


def _host_face(step_path: str, old: dict, new: list[dict], diag: float) -> int | None:
    """旧面并进了哪个新面：同类型、旧面中心落在新面上、新面面积不小于旧面"""
    cand = [f for f in new if f["kind"] == old["kind"] and float(f["area_mm2"]) >= float(old["area_mm2"]) * (1 - 1e-6)]
    if not cand:
        return None
    D = _dist_to_faces(step_path, [int(f["id"]) for f in cand], [old["center"]])[0]
    hit = [int(cand[j]["id"]) for j in range(len(cand)) if D[j] <= max(1e-6 * diag, 1e-6)]
    return hit[0] if len(hit) == 1 else None


def _apply_map(st: dict, bid: str, fmap: dict) -> None:
    def fix(side):
        if isinstance(side, dict) and side.get("body") == bid and side.get("faces"):
            side["faces"] = list(dict.fromkeys(fmap[int(f)] for f in side["faces"]))      # 几面并成一面时去重
    for x in (st.get("supports") or []) + (st.get("loads") or []) + (st.get("probes") or []):
        fix(x)
        if x.get("section"):
            fix(x["section"])
    for lc in st.get("load_cases") or []:
        for x in lc.get("loads") or []:
            fix(x)
    for c in st.get("connections") or []:
        for k in ("a", "b", "head", "thread"):
            fix(c.get(k))
    rf = (st.get("mesh") or {}).get("refine_faces")
    if rf and len(st["bodies"]) == 1:
        st["mesh"]["refine_faces"] = [fmap.get(int(f), int(f)) for f in rf]


def near_removed(removed: list[dict], point, h: float) -> list[dict]:
    """去掉的特征里，离 point 不超过 2h（按面的包围盒算）的那些"""
    out = []
    for r in removed:
        bb = r["bbox"]
        d = math.sqrt(sum(max(bb[i] - point[i], point[i] - bb[i + 3], 0.0) ** 2 for i in range(3)))
        if d <= 2 * h:
            out.append({**r, "distance_mm": round(d, 3)})
    return out


# ---------------------------------------------------------------- PR ④：抽中面（等厚薄壁 → 壳）

PAIR_PARALLEL = 0.9999       # 成对面：平面法向反平行、圆柱轴线平行的余弦门槛
THICK_TOL = 0.02             # 各对面的间距与厚度相差超过 2 % 就算不等厚
THIN_RATIO = 0.1             # 厚度不超过零件尺度（包围盒最长边）的 1/10 才算薄壁
STUB_RATIO = 0.75            # 中面拼接处伸出去的“短舌”：平均宽度小于 0.75 t 的块删掉


def _pairs(gmsh, infos: dict, tol: float) -> list[tuple[int, int, float]]:
    """等厚薄壁的成对面：(面 a, 面 b, 间距)。平面：法向反平行、在对方上有投影；圆柱：同轴"""
    out = []
    ids = sorted(infos)
    for x, a in enumerate(ids):
        A = infos[a]
        for b in ids[x + 1:]:
            B = infos[b]
            if A["kind"] == B["kind"] == "plane" and "normal" in A and "normal" in B:
                if float(np.dot(A["normal"], B["normal"])) > -PAIR_PARALLEL:
                    continue
                d = abs(float(np.dot(np.asarray(B["center"]) - A["center"], A["normal"])))
            elif A["kind"] == B["kind"] == "cylinder" and "axis" in A and "axis" in B:
                if abs(float(np.dot(A["axis"], B["axis"]))) < PAIR_PARALLEL:
                    continue
                v = np.asarray(B["axis_origin"], float) - A["axis_origin"]
                ax = np.asarray(A["axis"], float)
                if np.linalg.norm(v - np.dot(v, ax) * ax) > tol + 1e-3 * A["radius_mm"]:
                    continue
                d = abs(A["radius_mm"] - B["radius_mm"])
            else:
                continue
            if d <= tol:
                continue
            pts = np.asarray(gmsh.model.occ.getCenterOfMass(2, a))[None, :]
            _, xyz, _ = gmsh.model.mesh.getNodes(2, a, includeBoundary=False)
            if len(xyz):
                pts = np.vstack([pts, np.asarray(xyz, float).reshape(-1, 3)[::max(1, len(xyz) // 60)]])
            cl = np.asarray(gmsh.model.getClosestPoint(2, b, pts.ravel().tolist())[0], float).reshape(-1, 3)
            if np.any(np.abs(np.linalg.norm(cl - pts, axis=1) - d) <= 1e-3 * d + tol):
                out.append((a, b, d))
    return out


def _tool_surface(gmsh, A: dict, B: dict, d: float, diag: float):
    """一对面的中面所在的大曲面（平面：中间平面上的大矩形；圆柱：中间半径的圆柱面）"""
    if A["kind"] == "plane":
        n = np.asarray(A["normal"], float)
        c = np.asarray(A["center"], float) + n * np.dot(np.asarray(B["center"]) - A["center"], n) / 2
        L = 3 * diag
        r = gmsh.model.occ.addRectangle(-L / 2, -L / 2, 0, L, L)
        z = np.array([0.0, 0.0, 1.0])
        ax = np.cross(z, n)
        if np.linalg.norm(ax) > 1e-9:
            ang = math.acos(max(-1.0, min(1.0, float(np.dot(z, n)))))
            gmsh.model.occ.rotate([(2, r)], 0, 0, 0, *ax, ang)
        elif n[2] < 0:
            gmsh.model.occ.rotate([(2, r)], 0, 0, 0, 1, 0, 0, math.pi)
        gmsh.model.occ.translate([(2, r)], *c)
        return [(2, r)]
    ax = np.asarray(A["axis"], float)
    o = np.asarray(A["axis_origin"], float) - ax * 2 * diag
    rm = (A["radius_mm"] + B["radius_mm"]) / 2
    v = gmsh.model.occ.addCylinder(*o, *(ax * 4 * diag), rm)
    gmsh.model.occ.synchronize()
    side = [(2, abs(t)) for _, t in gmsh.model.getBoundary([(3, v)], oriented=False)
            if gmsh.model.getType(2, abs(t)) == "Cylinder"]
    others = [(2, abs(t)) for _, t in gmsh.model.getBoundary([(3, v)], oriented=False) if (2, abs(t)) not in side]
    gmsh.model.occ.remove([(3, v)])
    gmsh.model.occ.remove(others, recursive=True)
    return side


def _width(gmsh, f: int) -> float:
    """面的平均宽度 2A / 周长（长条面 ≈ 条宽）"""
    bnd = [abs(t) for _, t in gmsh.model.getBoundary([(2, f)], oriented=False)]
    per = sum(gmsh.model.occ.getMass(1, e) for e in bnd)
    return 2 * gmsh.model.occ.getMass(2, f) / per if per > 0 else 0.0


def _build_midsurface(step_path: str, out_path: Path) -> dict:
    """等厚薄壁的实体 → 中面 STEP。返回 {thickness_mm, pairs, faces}；不是等厚薄壁就抛 PrepError（写明哪里不行）"""
    infos = {int(f["id"]): f for f in G.faces(step_path)[0]}
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        vols = G.load_step(gmsh, step_path, tmp)
        bb = gmsh.model.getBoundingBox(-1, -1)
        diag = math.dist(bb[:3], bb[3:])
        span = max(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2])
        tol = REL_TOL_PREP * diag
        gmsh.option.setNumber("Mesh.MeshSizeMax", diag / 30)
        gmsh.model.mesh.generate(2)
        allp = _pairs(gmsh, infos, tol)
        near = {}                                    # 每个面最近的对面
        for a, b, d in allp:
            for x, y in ((a, b), (b, a)):
                if x not in near or d < near[x][1]:
                    near[x] = (y, d)
        pairs = [(a, b, d) for a, b, d in allp if near.get(a, (None,))[0] == b and near.get(b, (None,))[0] == a]
        if not pairs:
            raise PrepError("找不到成对的面（平行平面、同轴圆柱面）：不是等厚薄壁件，照实体算")
        main = max(pairs, key=lambda x: infos[x[0]]["area_mm2"] + infos[x[1]]["area_mm2"])   # 面积最大的一对定壁厚
        t = main[2]
        width = {f: _width(gmsh, f) for f in infos}
        wall = [(a, b, d) for a, b, d in pairs if abs(d - t) <= THICK_TOL * t]
        for a, b, d in pairs:
            if abs(d - t) > THICK_TOL * t and (width[a] > 1.5 * t or width[b] > 1.5 * t):
                raise PrepError(f"不等厚：面 {a} 与面 {b} 相距 {d:.4g} mm，主壁厚 {t:.4g} mm；照实体算")
        pairs = wall
        if t > THIN_RATIO * span:
            raise PrepError(f"厚度 {t:.4g} mm 超过零件尺度 {span:.4g} mm 的 1/10，不算薄壁；照实体算")
        paired = {a for a, _, _ in pairs} | {b for _, b, _ in pairs}
        loose = [f for f in infos if f not in paired and width[f] > 1.5 * t]
        if loose:
            raise PrepError(f"面 {loose[:5]} 找不到对面、又比壁厚宽（不是侧边）：不是等厚薄壁件，照实体算")
        tools = []
        seen = set()
        for a, b, d in pairs:
            key = frozenset((a, b))
            if key in seen:
                continue
            seen.add(key)
            tools += _tool_surface(gmsh, infos[a], infos[b], d, diag)
        gmsh.model.occ.synchronize()
        pieces = []
        for tl in tools:
            out, _ = gmsh.model.occ.intersect([tl], list(vols), removeObject=True, removeTool=False)
            gmsh.model.occ.synchronize()
            pieces += [x for x in out if x[0] == 2]
        gmsh.model.occ.remove(list(vols), recursive=True)
        gmsh.model.occ.synchronize()
        if len(pieces) > 1:
            out, _ = gmsh.model.occ.fragment(pieces[:1], pieces[1:])
            gmsh.model.occ.synchronize()
            pieces = [x for x in out if x[0] == 2]
        stubs = [x for x in pieces if _width(gmsh, x[1]) < STUB_RATIO * t]
        if stubs:
            gmsh.model.occ.remove(stubs, recursive=True)
            gmsh.model.occ.synchronize()
        keep = gmsh.model.getEntities(2)
        if not keep:
            raise PrepError("抽中面没有得到任何面：照实体算")
        gmsh.model.mesh.clear()
        gmsh.write(str(out_path))
        gmsh.clear()
    return {"thickness_mm": round(t, 6), "pairs": len(seen), "faces": len(keep)}


REL_TOL_PREP = 1e-6


def _dist_to_faces(step_path: str, faces: list[int], pts: list) -> np.ndarray:
    """各点到实体上这些面的最近距离（矩阵：点 × 面）"""
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        G.load_step(gmsh, step_path, tmp)
        out = np.full((len(pts), len(faces)), np.inf)
        flat = np.asarray(pts, float).ravel().tolist()
        for j, f in enumerate(faces):
            if not pts:
                break
            cl = np.asarray(gmsh.model.getClosestPoint(2, f, flat)[0], float).reshape(-1, 3)
            out[:, j] = np.linalg.norm(cl - np.asarray(pts, float), axis=1)
        gmsh.clear()
    return out


def midsurface(study: dict, out_dir: str | Path) -> tuple[dict, list[str]]:
    """geometry_prep.midsurface 的零件抽中面、改成壳：厚度取成对面间距；被引用的面：宽面 → 对应的中面，
    侧边窄面 → 落在它上面的中面边；窄面上的压力、找不到对应的面 → 报错"""
    todo = list((study.get("geometry_prep") or {}).get("midsurface") or [])
    if not todo:
        return study, []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    st = copy.deepcopy(study)
    notes = []
    ids = [b["id"] for b in st["bodies"]]
    for bid in todo:
        if bid not in ids:
            raise PrepError(f"几何准备里的零件 {bid} 不在算例里")
        b = st["bodies"][ids.index(bid)]
        if b.get("kind", "solid") != "solid":
            raise PrepError(f"零件 {bid} 已经是壳或梁，不再抽中面")
        if b.get("plasticity"):
            raise PrepError(f"零件 {bid} 写了弹塑性：壳本版只算线弹性，不抽中面")
        q = out_dir / f"{bid}__mid.step"
        info = _build_midsurface(b["step_path"], q)
        t = info["thickness_mm"]
        mid_faces, solid = G.faces(str(q))
        edges = solid["edge_list"]
        used = sorted(_referenced(st, bid))
        old = {int(f["id"]): f for f in G.faces(b["step_path"])[0]}
        D_face = _dist_to_faces(b["step_path"], used, [f["center"] for f in mid_faces])
        D_edge = _dist_to_faces(b["step_path"], used, [e["center"] for e in edges])
        wide, narrow = {}, {}
        for j, fid in enumerate(used):
            hit = [int(mid_faces[i]["id"]) for i in range(len(mid_faces)) if abs(D_face[i, j] - t / 2) <= 0.02 * t]
            if hit:
                wide[fid] = hit
                continue
            eh = [int(edges[i]["id"]) for i in range(len(edges)) if D_edge[i, j] <= 0.02 * t]
            if eh:
                narrow[fid] = eh
                continue
            raise PrepError(f"零件 {bid} 抽中面后，面 {fid}（{old.get(fid, {}).get('kind', '?')}）上的载荷、支承找不到落脚的中面或边")

        def conv(x, what, bid=bid, wide=wide, narrow=narrow):
            if x.get("body") != bid or not x.get("faces"):
                return x
            fs = [int(f) for f in x["faces"]]
            if all(f in wide for f in fs):
                return {**x, "faces": sorted({g for f in fs for g in wide[f]})}
            if all(f in narrow for f in fs):
                if x.get("type") == "pressure":
                    raise PrepError(f"{what}：压力加在侧边窄面上，抽中面后没有面可加；请改成力")
                y = {k: v for k, v in x.items() if k != "faces"}
                y["edges"] = sorted({e for f in fs for e in narrow[f]})
                return y
            raise PrepError(f"{what}：同一条里既有宽面又有侧边窄面，抽中面后请分成两条")
        st["supports"] = [conv(x, f"supports[{i}]") for i, x in enumerate(st.get("supports") or [])]
        st["loads"] = [conv(x, f"loads[{i}]") for i, x in enumerate(st.get("loads") or [])]
        for k in ("step_sha256", "face_signatures", "plasticity"):
            b.pop(k, None)
        b.update(kind="shell", thickness_mm=t, step_path=str(q))
        notes.append(f"零件 {bid} 是等厚薄壁件（壁厚 {t:g} mm，{info['pairs']} 对面），抽中面改成壳：中面 {info['faces']} 块")
    return st, notes


# ---------------------------------------------------------------- PR ④：抽梁（直杆 → 梁）

SLENDER = 10.0               # 长度不小于截面最大尺寸的 10 倍才算杆


def _member(step_path: str) -> dict:
    """一个零件若是等截面直杆：两个端面（平面、形状相同、法向反平行）、其余面都平行于轴线。
    返回 {p0, p1, axis, section, end_faces, side_faces}；不是就抛 PrepError"""
    fs, solid = G.faces(step_path)
    if solid.get("solids", 1) != 1:
        raise PrepError("不是一块实体")
    planes = [f for f in fs if f["kind"] == "plane" and "normal" in f]
    best = None
    for i, a in enumerate(planes):
        for b in planes[i + 1:]:
            if float(np.dot(a["normal"], b["normal"])) > -PAIR_PARALLEL:
                continue
            if abs(a["area_mm2"] - b["area_mm2"]) > 1e-4 * a["area_mm2"]:
                continue
            v = np.asarray(b["center"], float) - a["center"]
            L = float(np.linalg.norm(v))
            if L <= 0 or abs(float(np.dot(v / L, a["normal"]))) < PAIR_PARALLEL:
                continue
            if best is None or L > best[2]:
                best = (a, b, L)
    if best is None:
        raise PrepError("找不到一对形状相同、正对着的端面：不是等截面直杆")
    a, b, L = best
    ax = (np.asarray(b["center"], float) - a["center"]) / L
    sides = [f for f in fs if f["id"] not in (a["id"], b["id"])]
    for f in sides:
        if f["kind"] == "plane" and abs(float(np.dot(f.get("normal", [0, 0, 0]), ax))) > 1 - PAIR_PARALLEL:
            raise PrepError(f"面 {f['id']} 不平行于杆轴：不是等截面直杆")
        if f["kind"] == "cylinder" and abs(float(np.dot(f.get("axis", [0, 0, 0]), ax))) < PAIR_PARALLEL:
            raise PrepError(f"圆柱面 {f['id']} 的轴不沿杆轴：不是等截面直杆")
        if f["kind"] not in ("plane", "cylinder"):
            raise PrepError(f"面 {f['id']} 是 {f['kind']}：不是等截面直杆")
    sec = _section_of(a, sides, ax)
    size = max(sec.get("width_mm", 0), sec.get("height_mm", 0), sec.get("diameter_mm", 0), sec.get("outer_diameter_mm", 0))
    if L < SLENDER * size:
        raise PrepError(f"长 {L:.4g} mm，不到截面尺寸 {size:.4g} mm 的 {SLENDER:g} 倍：不算杆，照实体算")
    return {"p0": [float(x) for x in a["center"]], "p1": [float(x) for x in b["center"]], "axis": ax.tolist(),
            "section": sec, "end_faces": [a["id"], b["id"]], "side_faces": [f["id"] for f in sides], "length_mm": L}


def _section_of(end: dict, sides: list[dict], ax: np.ndarray) -> dict:
    """从侧面认截面：圆（一个圆柱面）、圆管（两个同轴圆柱面）、矩形（四个平面）、方管（八个平面，四周壁厚相同）"""
    cyl = [f for f in sides if f["kind"] == "cylinder"]
    pl = [f for f in sides if f["kind"] == "plane"]
    r6 = lambda x: round(float(x), 6)
    if cyl and not pl:
        rs = sorted({r6(f["radius_mm"]) for f in cyl})
        if len(rs) == 1:
            return {"shape": "circle", "diameter_mm": 2 * rs[0]}
        if len(rs) == 2:
            return {"shape": "pipe", "outer_diameter_mm": 2 * rs[1], "wall_mm": r6(rs[1] - rs[0])}
        raise PrepError("圆截面有两个以上半径：不认这种截面，照实体算")
    if pl and not cyl:
        c = np.asarray(end["center"], float)
        dirs = []                                                          # (法向, 到轴的距离)
        for f in pl:
            n = np.asarray(f["normal"], float)
            dirs.append((n, float(np.dot(np.asarray(f["center"], float) - c, n))))
        e1 = dirs[0][0]
        e2 = np.cross(ax, e1)

        def offs(e):
            return sorted(r6(d * np.dot(n, e)) for n, d in dirs if abs(abs(float(np.dot(n, e))) - 1) < 1e-6)
        o1, o2 = offs(e1), offs(e2)
        if len(o1) + len(o2) != len(pl):
            raise PrepError("侧面不都互相垂直：不认这种截面，照实体算")
        if len(o1) == 2 and len(o2) == 2:
            return {"shape": "rect", "width_mm": r6(o1[1] - o1[0]), "height_mm": r6(o2[1] - o2[0]),
                    "orientation": [r6(x) for x in e1]}
        if len(o1) == 4 and len(o2) == 4:
            w, h = o1[3] - o1[0], o2[3] - o2[0]
            t1, t2, t3, t4 = o1[1] - o1[0], o1[3] - o1[2], o2[1] - o2[0], o2[3] - o2[2]
            if max(t1, t2, t3, t4) - min(t1, t2, t3, t4) > 1e-6 * max(w, h):
                raise PrepError("方管四周壁厚不同：本版只认四周一样厚的方管，照实体算")
            return {"shape": "box", "width_mm": r6(w), "height_mm": r6(h), "wall_mm": r6(t1), "orientation": [r6(x) for x in e1]}
    raise PrepError("截面不是矩形、圆、圆管、方管之一：本版不认，照实体算")


def _line_join(segs: list[list[np.ndarray]], tol: float) -> list[list[np.ndarray]]:
    """几根杆的轴线：端点离另一根杆的轴线（直线）不超过 tol 的，移到两轴线的交点（框架的焊接角、T 形接头）"""
    out = [[p.copy() for p in s] for s in segs]
    for i, s in enumerate(out):
        for k in (0, 1):
            p = s[k]
            for j, o in enumerate(segs):
                if j == i:
                    continue
                a, b = o[0], o[1]
                d = (b - a) / np.linalg.norm(b - a)
                u = s[1] - s[0]
                u = u / np.linalg.norm(u)
                w0 = s[0] - a
                bb, dd, ee = float(np.dot(u, d)), float(np.dot(u, w0)), float(np.dot(d, w0))
                den = 1 - bb * bb
                if den < 1e-9:
                    continue                                     # 平行
                sc = (bb * ee - dd) / den
                q = s[0] + sc * u                                # 本杆轴线上离另一根轴线最近的点
                foot = a + float(np.dot(q - a, d)) * d
                if np.linalg.norm(q - foot) <= 1e-6 * tol + 1e-9 and np.linalg.norm(q - p) <= tol:
                    s[k] = q
    return out


def beams(study: dict, out_dir: str | Path) -> tuple[dict, list[str]]:
    """geometry_prep.beams 的零件抽梁：每个零件是一根等截面直杆；几根杆（同材料、同截面）合成一个梁零件，
    轴线在接头处连到交点，原来杆与杆之间的连接（绑定）变成刚接。被引用的面：端面 → 轴线端点（顶点），侧面 → 轴线（边）"""
    todo = list((study.get("geometry_prep") or {}).get("beams") or [])
    if not todo:
        return study, []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    st = copy.deepcopy(study)
    ids = [b["id"] for b in st["bodies"]]
    miss = [x for x in todo if x not in ids]
    if miss:
        raise PrepError(f"几何准备里的零件 {miss} 不在算例里")
    if set(ids) != set(todo):
        raise PrepError("梁本版只能单独一个零件：要抽梁就把算例里的零件都列进去（同材料、同截面），不与实体混算")
    mem = {}
    for bid in todo:
        try:
            mem[bid] = _member(st["bodies"][ids.index(bid)]["step_path"])
        except PrepError as e:
            raise PrepError(f"零件 {bid}：{e}") from None
    mats = {st["bodies"][ids.index(b)].get("material") for b in todo}
    if len(mats) > 1:
        raise PrepError(f"几根杆材料不同（{sorted(mats, key=str)}）：梁本版一个零件一种材料")
    secs = {json.dumps({k: v for k, v in m["section"].items() if k != "orientation"}, sort_keys=True) for m in mem.values()}
    if len(secs) > 1:
        raise PrepError("几根杆截面不同：梁本版一个零件一种截面")
    sec = mem[todo[0]]["section"]
    size = max(sec.get("width_mm", 0), sec.get("height_mm", 0), sec.get("diameter_mm", 0), sec.get("outer_diameter_mm", 0))
    segs = _line_join([[np.asarray(mem[b]["p0"]), np.asarray(mem[b]["p1"])] for b in todo], tol=size)
    q = out_dir / "beams__axis.step"
    with G._LOCK:
        gmsh = G._gmsh()
        gmsh.clear()
        gmsh.model.add("beams")
        lines = []
        for s in segs:
            p0 = gmsh.model.occ.addPoint(*s[0])
            p1 = gmsh.model.occ.addPoint(*s[1])
            lines.append(gmsh.model.occ.addLine(p0, p1))
        if len(lines) > 1:
            gmsh.model.occ.fragment([(1, lines[0])], [(1, x) for x in lines[1:]])
        gmsh.model.occ.removeAllDuplicates()
        gmsh.model.occ.synchronize()
        gmsh.write(str(q))
        gmsh.clear()
    _, solid = G.faces(str(q))
    verts, edges = solid["vertex_list"], solid["edge_list"]

    def vert_at(p):
        best = min(verts, key=lambda v: math.dist(v["point"], p))
        if math.dist(best["point"], p) > 1e-6 * size + 1e-6:
            raise PrepError("轴线端点对不上")
        return int(best["id"])

    def edges_of(k):
        a, b = segs[k]
        u = (b - a) / np.linalg.norm(b - a)
        out = []
        for e in edges:
            c = np.asarray(e["center"], float)
            if np.linalg.norm((c - a) - np.dot(c - a, u) * u) <= 1e-6 * size + 1e-6 and -1e-6 <= np.dot(c - a, u) <= np.linalg.norm(b - a) + 1e-6:
                out.append(int(e["id"]))
        return out

    def conv(x, what):
        bid = x.get("body")
        if bid not in mem or not x.get("faces"):
            return x
        k = todo.index(bid)
        m = mem[bid]
        y = {kk: v for kk, v in x.items() if kk != "faces"}
        fs = [int(f) for f in x["faces"]]
        if all(f in m["end_faces"] for f in fs):
            if x.get("type") == "pressure":
                raise PrepError(f"{what}：梁没有面，端面上的压力请改成力")
            y["vertices"] = sorted({vert_at(segs[k][m["end_faces"].index(f)]) for f in fs})
        elif all(f in m["side_faces"] for f in fs):
            if x.get("type") in ("pressure", "fixed"):
                raise PrepError(f"{what}：梁没有面，侧面上的{'压力请改成力' if x['type'] == 'pressure' else '固定请改到端面'}")
            y["edges"] = edges_of(k)
        else:
            raise PrepError(f"{what}：同一条里既有端面又有侧面，请分成两条")
        y["body"] = "beams"
        return y
    st["supports"] = [conv(x, f"supports[{i}]") for i, x in enumerate(st.get("supports") or [])]
    st["loads"] = [conv(x, f"loads[{i}]") for i, x in enumerate(st.get("loads") or [])]
    dropped = [c for c in st.get("connections") or [] if c.get("type") == "bonded"]
    others = [c for c in st.get("connections") or [] if c.get("type") != "bonded"]
    if others:
        raise PrepError("杆与杆之间只认绑定（抽梁后变成刚接），不认接触、螺栓、弹簧")
    st["connections"] = []
    st["bodies"] = [{"id": "beams", "step_path": str(q), "material": mats.pop(), "kind": "beam", "section": sec}]
    note = (f"零件 {'、'.join(todo)} 都是等截面直杆（{sec['shape']}），抽梁合成一个梁零件 beams：{len(segs)} 根轴线，"
            f"接头处连到轴线交点{f'，原来的 {len(dropped)} 处绑定变成刚接' if dropped else ''}")
    return st, [note]


# ---------------------------------------------------------------- PR ⑤：切分、对称切割

SYM_REL = 1e-5               # 镜像核对：镜像后的样点到表面的距离不超过对角线 × 1e-5
SYM_LOADS = {"fixed", "symmetry", "displacement", "force", "pressure", "gravity"}


def _cut_by_plane(gmsh, vols, n, p, diag, keep_positive=True):
    """用平面切实体，留 n·(x − p) ≥ 0（keep_positive）的一侧"""
    L = 4 * diag
    r = gmsh.model.occ.addRectangle(-L / 2, -L / 2, 0, L, L)
    z = np.array([0.0, 0.0, 1.0])
    ax = np.cross(z, n)
    if np.linalg.norm(ax) > 1e-9:
        gmsh.model.occ.rotate([(2, r)], 0, 0, 0, *ax, math.acos(max(-1.0, min(1.0, float(np.dot(z, n))))))
    elif n[2] < 0:
        gmsh.model.occ.rotate([(2, r)], 0, 0, 0, 1, 0, 0, math.pi)
    gmsh.model.occ.translate([(2, r)], *p)
    side = -1.0 if keep_positive else 1.0
    slab = gmsh.model.occ.extrude([(2, r)], *(side * n * L))
    tool = [x for x in slab if x[0] == 3]
    gmsh.model.occ.cut(list(vols), tool, removeObject=True, removeTool=True)
    gmsh.model.occ.synchronize()
    for x in gmsh.model.getEntities(2):                           # 残留的矩形（extrude 的底面）删掉
        if not gmsh.model.getAdjacencies(2, x[1])[0].size:
            gmsh.model.occ.remove([x], recursive=True)
    gmsh.model.occ.synchronize()
    return gmsh.model.getEntities(3)


def apply_splits(study: dict, out_dir: str | Path) -> tuple[dict, list[str]]:
    """geometry_prep.splits：按平面把零件切成几块（各块贴合、粘成共节点）。切分后的面号以切分后的几何为准——
    面板上选面时显示的就是切分后的几何（细则-F12 决定 6）。faces（只切这些面的印记）也按切开实体做：网格共节点，力学上相同"""
    todo = {}
    for x in (study.get("geometry_prep") or {}).get("splits") or []:
        todo.setdefault(x["body"], []).append(x)
    if not todo:
        return study, []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    st = copy.deepcopy(study)
    ids = [b["id"] for b in st["bodies"]]
    notes = []
    for bid, cuts in todo.items():
        if bid not in ids:
            raise PrepError(f"几何准备里的零件 {bid} 不在算例里")
        b = st["bodies"][ids.index(bid)]
        q = out_dir / f"{bid}__split.step"
        b["step_path"] = str(split_step(b["step_path"], [(c["plane"]["point_mm"], c["plane"]["normal"]) for c in cuts], q))
        for k in ("step_sha256", "face_signatures"):
            b.pop(k, None)
        notes.append(f"零件 {bid} 按 {len(cuts)} 个平面切分（面号以切分后的几何为准）")
    return st, notes


def split_step(step_path: str, planes: list, out_path: Path) -> Path:
    """把 STEP 按几个平面切开、各块粘在一起，存成 STEP（面板显示切分后的面号用同一个函数）"""
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        vols = G.load_step(gmsh, step_path, tmp)
        bb = gmsh.model.getBoundingBox(-1, -1)
        L = 4 * math.dist(bb[:3], bb[3:])
        for p, n in planes:
            n = np.asarray(n, float) / np.linalg.norm(n)
            r = gmsh.model.occ.addRectangle(-L / 2, -L / 2, 0, L, L)
            z = np.array([0.0, 0.0, 1.0])
            ax = np.cross(z, n)
            if np.linalg.norm(ax) > 1e-9:
                gmsh.model.occ.rotate([(2, r)], 0, 0, 0, *ax, math.acos(max(-1.0, min(1.0, float(np.dot(z, n))))))
            elif n[2] < 0:
                gmsh.model.occ.rotate([(2, r)], 0, 0, 0, 1, 0, 0, math.pi)
            gmsh.model.occ.translate([(2, r)], *p)
            out, _ = gmsh.model.occ.fragment(list(vols), [(2, r)])
            gmsh.model.occ.synchronize()
            vols = [x for x in out if x[0] == 3]
            loose = [x for x in gmsh.model.getEntities(2) if not len(gmsh.model.getAdjacencies(2, x[1])[0])]
            if loose:
                gmsh.model.occ.remove(loose, recursive=True)
                gmsh.model.occ.synchronize()
            vols = gmsh.model.getEntities(3)
        if len(vols) < 2:
            raise PrepError("切分平面没有穿过零件")
        gmsh.write(str(out_path))
        gmsh.clear()
    return out_path


def _mirror(pts: np.ndarray, n: np.ndarray, p: np.ndarray) -> np.ndarray:
    return pts - 2 * np.outer((pts - p) @ n, n)


def _face_samples_all(step_path: str, n_per: int = 30) -> tuple[list, float]:
    """各面上的样点（面号 → 点阵）与对角线"""
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        G.load_step(gmsh, step_path, tmp)
        bb = gmsh.model.getBoundingBox(-1, -1)
        diag = math.dist(bb[:3], bb[3:])
        gmsh.option.setNumber("Mesh.MeshSizeMax", diag / 25)
        gmsh.model.mesh.generate(2)
        out = {}
        for _, f in gmsh.model.getEntities(2):
            _, xyz, _ = gmsh.model.mesh.getNodes(2, f, includeBoundary=False)
            pts = np.asarray(xyz, float).reshape(-1, 3)
            if not len(pts):
                pts = np.asarray([gmsh.model.occ.getCenterOfMass(2, f)], float)
            out[int(f)] = pts[np.linspace(0, len(pts) - 1, min(n_per, len(pts))).astype(int)]
        gmsh.clear()
    return out, diag


def _surface_dist(step_path: str, pts: np.ndarray) -> np.ndarray:
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        G.load_step(gmsh, step_path, tmp)
        best = np.full(len(pts), np.inf)
        flat = pts.ravel().tolist()
        for _, f in gmsh.model.getEntities(2):
            cl = np.asarray(gmsh.model.getClosestPoint(2, f, flat)[0], float).reshape(-1, 3)
            best = np.minimum(best, np.linalg.norm(cl - pts, axis=1))
        gmsh.clear()
    return best


def _mirror_face_map(faces: list[dict], n, p, diag) -> dict[int, int | None]:
    """每个面的镜像面（类型、面积相同，镜像后的中心对上）；找不到为 None"""
    tol = max(SYM_REL * diag, 1e-6)
    out = {}
    for f in faces:
        mc = _mirror(np.asarray([f["center"]], float), n, p)[0]
        hit = [g["id"] for g in faces if g["kind"] == f["kind"] and abs(g["area_mm2"] - f["area_mm2"]) <= 1e-4 * f["area_mm2"] + 1e-6
               and np.linalg.norm(np.asarray(g["center"]) - mc) <= tol * 10]
        out[int(f["id"])] = int(hit[0]) if len(hit) == 1 else None
    return out


def symmetry_cut(study: dict, out_dir: str | Path) -> tuple[dict, list[str], dict]:
    """geometry_prep.symmetry_cut：几何、载荷与支承、连接都镜像对称才切；只用于静力。返回 (新算例, 说明, {factor, planes})"""
    cfg = (study.get("geometry_prep") or {}).get("symmetry_cut")
    if not cfg:
        return study, [], {}
    if any(s["type"] != "static" for s in study.get("steps") or []):
        raise PrepError("对称切割只用于静力：模态、屈曲、动力学切了会漏掉反对称的振型")
    if study.get("connections"):
        raise PrepError("对称切割本版不带连接（绑定、接触、螺栓）：照整件算")
    if study.get("load_cases") or study.get("fatigue"):
        raise PrepError("对称切割本版不带工况、疲劳：照整件算")
    planes = [(np.asarray(x["normal"], float) / np.linalg.norm(x["normal"]), np.asarray(x["point_mm"], float)) for x in cfg["planes"]]
    if len(planes) == 2 and abs(float(np.dot(planes[0][0], planes[1][0]))) > 1e-6:
        raise PrepError("两个对称面要互相垂直")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    st = copy.deepcopy(study)
    for b in st["bodies"]:
        if b.get("kind", "solid") != "solid":
            raise PrepError(f"零件 {b['id']} 是壳或梁：对称切割本版只切实体")
        samples, diag = _face_samples_all(b["step_path"])
        allp = np.vstack(list(samples.values()))
        for n, p in planes:
            d = _surface_dist(b["step_path"], _mirror(allp, n, p))
            if float(d.max()) > SYM_REL * diag * 10:
                raise PrepError(f"零件 {b['id']} 的几何对平面（法向 {n.round(4).tolist()}）不对称：镜像后最远偏出 {float(d.max()):.3g} mm")
        faces = G.faces(b["step_path"])[0]
        for n, p in planes:
            mm = _mirror_face_map(faces, n, p, diag)
            for i, x in enumerate((st.get("supports") or []) + (st.get("loads") or [])):
                if x.get("body") != b["id"]:
                    continue
                if x["type"] not in SYM_LOADS:
                    raise PrepError(f"{x['type']} 这类支承、载荷本版不切对称：照整件算")
                fs = {int(f) for f in x.get("faces") or []}
                if x.get("edges") or x.get("vertices"):
                    raise PrepError("作用在边、顶点上的支承、载荷本版不切对称：照整件算")
                if any(mm.get(f) not in fs for f in fs):
                    raise PrepError(f"第 {i + 1} 条支承 / 载荷（{x['type']}）的面镜像后不在同一条里：载荷不对称，不切")
                vec = x.get("vector_n") or ([0, 0, -1] if x["type"] == "gravity" else None)
                if x["type"] in ("force",) and abs(float(np.dot(vec, n))) > 1e-9 * (np.linalg.norm(vec) or 1):
                    raise PrepError(f"第 {i + 1} 条力有垂直于对称面的分量：载荷不对称，不切")
                if x["type"] == "displacement" and abs(sum((x.get(k) or 0) * n[j] for j, k in enumerate(("ux_mm", "uy_mm", "uz_mm")))) > 0:
                    raise PrepError(f"第 {i + 1} 条强制位移有垂直于对称面的分量：不对称，不切")
        for x in st.get("loads") or []:
            if x.get("body") == b["id"] and x["type"] == "gravity":
                g = np.asarray(x.get("acceleration_m_s2") or [0, 0, -9.81], float)
                if any(abs(float(np.dot(g, n))) > 1e-9 for n, _ in planes):
                    raise PrepError("重力有垂直于对称面的分量：不对称，不切")
    factor = 2 ** len(planes)
    for b in st["bodies"]:
        old = G.faces(b["step_path"])[0]
        q = out_dir / f"{b['id']}__sym.step"
        with G._LOCK, tempfile.TemporaryDirectory() as tmp:
            gmsh = G._gmsh()
            vols = G.load_step(gmsh, b["step_path"], tmp)
            bb = gmsh.model.getBoundingBox(-1, -1)
            diag = math.dist(bb[:3], bb[3:])
            for n, p in planes:
                vols = _cut_by_plane(gmsh, vols, n, p, diag)
            gmsh.write(str(q))
            gmsh.clear()
        new, _ = G.faces(str(q))
        rf = [int(f) for f in (st.get("mesh") or {}).get("refine_faces") or []] if len(st["bodies"]) == 1 else []
        used = sorted(_referenced(st, b["id"]) | set(rf))
        samp, _ = _face_samples_all(str(q), 5)          # 面上的样点（圆柱面的“中心”在轴线上，不在面上）
        owner = [int(f["id"]) for f in new for _ in samp.get(int(f["id"]), [])]
        pts = [x for f in new for x in samp.get(int(f["id"]), [])]
        Dp = _dist_to_faces(b["step_path"], used, pts)
        D = np.full((len(new), len(used)), np.inf)
        for i, f in enumerate(new):
            rows = [k for k, o in enumerate(owner) if o == int(f["id"])]
            if rows:
                D[i] = Dp[rows].max(axis=0)
        tol = max(1e-5 * diag, 1e-5)
        fmap = {}
        for j, fid in enumerate(used):
            kind = next(f["kind"] for f in old if int(f["id"]) == fid)
            hit = [int(new[i]["id"]) for i in range(len(new)) if D[i, j] <= tol and new[i]["kind"] == kind]
            fmap[fid] = hit
        cut_faces = [[int(f["id"]) for f in new if f["kind"] == "plane" and "normal" in f          # 每个对称面一组切面
                      and abs(abs(float(np.dot(f["normal"], n))) - 1) < 1e-6
                      and abs(float(np.dot(np.asarray(f["center"]) - p, n))) < 1e-6 * diag] for n, p in planes]
        for key in ("supports", "loads"):
            items = []
            for x in st.get(key) or []:
                if x.get("body") != b["id"]:
                    items.append(x)
                    continue
                if x.get("faces"):
                    nf = sorted({g for f in x["faces"] for g in fmap[int(f)]})
                    if not nf:
                        continue
                    x = {**x, "faces": nf}
                if x["type"] == "force":
                    x["vector_n"] = [v / factor for v in x["vector_n"]]
                items.append(x)
            st[key] = items
        st["supports"] = list(st["supports"]) + [{"type": "symmetry", "body": b["id"], "faces": cf} for cf in cut_faces if cf]
        if rf:
            st["mesh"]["refine_faces"] = sorted({g for f in rf for g in fmap.get(f, [])})
        st["probes"] = [pr for pr in st.get("probes") or [] if not pr.get("point_mm")
                        or all(float(np.dot(np.asarray(pr["point_mm"]) - p, n)) >= -1e-9 for n, p in planes)]
        b["step_path"] = str(q)
        for k in ("step_sha256", "face_signatures"):
            b.pop(k, None)
    info = {"factor": factor, "planes": [{"normal": n.tolist(), "point_mm": p.tolist()} for n, p in planes]}
    note = (f"按 {len(planes)} 个对称面切成 1/{factor} 模型（几何、支承与载荷都核过镜像对称），切面加对称约束，"
            f"力按 1/{factor} 加；反力写回整件时平行于对称面的分量乘 {factor}、垂直分量为 0")
    return st, [note], info
