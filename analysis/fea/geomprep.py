"""几何准备的执行（ADR-0290，细则-F12）：按算例的 geometry_prep 处理 STEP，生成处理后的算例。原 STEP 不改，处理后的几何写到
工作目录；载荷、支承、连接引用的面按面的形心与面积对到新面号，对不上的不猜、报错。只用 gmsh 自带的 OpenCascade；不联网、不调用 LLM。

PR ②：multi_solid（一个 STEP 里几块实体拆成几个零件）。后续 PR 加合并面、修几何、去特征、抽中面、抽梁、对称切割、切分。
"""

from __future__ import annotations

import copy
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
            bodies.append({**nb, "id": s["id"], "step_path": p, "material": s["material"]})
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
        fmap = {}
        for i in sorted(used):
            if i in exact:
                fmap[i] = exact[i][1]
                continue
            if i not in oldby:
                raise PrepError(f"零件 {bid} 的面 {i} 不存在")
            nid, why = facesig.match(facesig.signature(oldby[i]), new, diag)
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


def _apply_map(st: dict, bid: str, fmap: dict) -> None:
    def fix(side):
        if isinstance(side, dict) and side.get("body") == bid and side.get("faces"):
            side["faces"] = [fmap[int(f)] for f in side["faces"]]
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
