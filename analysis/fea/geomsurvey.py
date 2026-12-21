"""几何体检单（细则-F12 决定 7、8）：把一个算例的几何里能处理的地方逐条列出来，给 AI 读、给“几何准备”面板勾选。

每条：编号 G1、G2……，种类，零件，位置（三维视图高亮用），量出来的数，采纳时写进算例的那一段（action），
以及不能采纳的原因（blocked）。程序只列、只核，不替人决定；采纳与否由人（或 AI 建议、人确认）定。

种类：
- overlap        一个 STEP 里或零件之间互相重叠（不能处理，只能回 CAD 改）
- assembly       一个 STEP 里几组互不相连的实体：拆成几个零件（multi_solid split）
- contact        两个零件贴合的面：绑定（缺省）或接触
- gap            两个零件的面之间有小缝隙：绑定跨缝隙粘上（TIE 位置容差 = 间隙 × 1.5）
- narrow_face    窄条面：合并碎面（merge_faces）
- small_feature  小圆角、小孔（半径不超过单元尺寸）：只为划网格去掉（defeature）；有载荷、支承、连接的面不许去
- thin_wall      等厚薄壁件：抽中面改成壳（midsurface），厚度从成对面量出
- member         等截面直杆：抽梁（beams）
- symmetry       几何的镜像对称面（过形心、垂直于主惯性轴）：对称切割（symmetry_cut）；载荷对称在计算前再核

拆装配之后的零件（id 写成 <原零件>__<序号>）上的候选连接、薄壁、直杆也一并列出，action 里注明要先采纳哪一条（needs）。
"""

from __future__ import annotations

import copy
import math
import tempfile
from pathlib import Path

import numpy as np

from analysis.fea import geomcheck as GC
from analysis.fea import geometry as G
from analysis.fea import geomprep as GP

SMALL_RATIO = 1.0            # 小特征：半径（或平均宽度）不超过单元尺寸的这个倍数
GAP_TIE = 1.5                # 跨缝隙绑定的位置容差 = 间隙 × 1.5（细则-F12 决定 1）


def _h(study: dict, diag: float) -> float:
    return float((study.get("mesh") or {}).get("size_mm") or diag / 40)


def _round(v, n=4):
    return [round(float(x), n) + 0.0 for x in v]


def _split_bodies(b: dict, rep: dict, tmp: Path) -> tuple[list[dict], dict]:
    """拆装配：每块实体拆成一个零件，材料先照原零件（面板上再改）。返回 (新零件列表, multi_solid 那一段)"""
    mat = {"material": b["material"]} if b.get("material") else {}       # 还没选材料（分析设置之前）：留给分析设置填
    rows = [{"id": f"{b['id']}__{k}", "solid": {"volume_mm3": s["volume_mm3"], "center_mm": s["center_mm"]}, **mat}
            for k, s in enumerate(rep["solids"], 1)]
    paths = GP._write_solids(b["step_path"], rows, tmp, b["id"])
    out = [{"id": r["id"], "step_path": p, **mat} for r, p in zip(rows, paths)]
    return out, {"body": b["id"], "action": "split", "solids": rows}


def _small_features(step_path: str, h: float, refs: set[int]) -> list[dict]:
    """小圆角（圆环面、半径不超过 h 的圆柱面非整圆）与小孔（半径不超过 h 的整圆柱面）"""
    faces, _ = G.faces(step_path)
    out = []
    for f in faces:
        if f["kind"] == "cylinder" and f.get("radius_mm") is not None and f["radius_mm"] <= SMALL_RATIO * h:
            full = abs(f["area_mm2"] - 2 * math.pi * f["radius_mm"] * _length_along(f)) <= 0.02 * f["area_mm2"]
            out.append({"face": f["id"], "what": "hole" if full else "fillet", "radius_mm": f["radius_mm"],
                        "center_mm": f["center"], "loaded": f["id"] in refs})
        elif f["kind"] == "torus":
            w = 2 * f["area_mm2"] / max(_perimeter(step_path, f["id"]), 1e-12)   # 平均宽度 2A / 周长：圆角的弧长量级
            if w <= SMALL_RATIO * h:
                out.append({"face": f["id"], "what": "fillet", "width_mm": round(w, 4), "center_mm": f["center"],
                            "loaded": f["id"] in refs})
    return out


def _perimeter(step_path: str, face: int) -> float:
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        G.load_step(gmsh, step_path, tmp)
        bnd = gmsh.model.getBoundary([(2, face)], oriented=False)
        out = sum(gmsh.model.occ.getMass(1, abs(t)) for _, t in bnd)
        gmsh.clear()
    return out


def _length_along(f: dict) -> float:
    """圆柱面沿轴线的长度（包围盒投影到轴线）"""
    bb = np.asarray(f["bbox"], float)
    ax = np.abs(np.asarray(f.get("axis") or [0, 0, 1], float))
    return float(np.dot(bb[3:] - bb[:3], ax / (np.linalg.norm(ax) or 1)))


def _thin(step_path: str, tmp: Path) -> dict | str:
    try:
        r = GP._build_midsurface(step_path, tmp / f"mid_{Path(step_path).stem}.step")
        return {"thickness_mm": round(float(r["thickness_mm"]), 6)}
    except GP.PrepError as exc:
        return str(exc)


def _member(step_path: str) -> dict | str:
    try:
        m = GP._member(step_path)
        return {"section": m["section"], "length_mm": round(m["length_mm"], 4)}
    except GP.PrepError as exc:
        return str(exc)


def symmetry_planes(step_path: str) -> list[dict]:
    """几何的镜像对称面：过体积形心、法向为主惯性轴的三个平面里，镜像后表面样点都落回表面的那些"""
    with G._LOCK, tempfile.TemporaryDirectory() as tmp:
        gmsh = G._gmsh()
        vols = G.load_step(gmsh, step_path, tmp)
        if len(vols) != 1:
            gmsh.clear()
            return []
        c = np.asarray(gmsh.model.occ.getCenterOfMass(3, vols[0][1]), float)
        J = np.asarray(gmsh.model.occ.getMatrixOfInertia(3, vols[0][1]), float).reshape(3, 3)
        gmsh.clear()
    _w, V = np.linalg.eigh(J)
    samples, diag = GP._face_samples_all(step_path)
    allp = np.vstack(list(samples.values()))
    cands = []                                 # 主惯性轴（重根时不唯一）再加坐标轴
    for n in [V[:, k] for k in range(3)] + [np.eye(3)[k] for k in range(3)]:
        n = n / np.linalg.norm(n)
        n = np.where(np.abs(n) < 1e-9, 0.0, n)
        if n[np.argmax(np.abs(n))] < 0:
            n = -n
        if all(abs(float(np.dot(n, m))) < 1 - 1e-6 for m in cands):
            cands.append(n)
    out = []
    for n in cands:
        d = GP._surface_dist(step_path, GP._mirror(allp, n, c))
        if float(d.max()) <= GP.SYM_REL * diag * 10:
            out.append({"normal": _round(n, 6), "point_mm": _round(c, 6)})
    return out


def survey(study: dict) -> dict:
    """几何体检单：{tolerance_mm, mesh_size_mm, items: [...]}。只读，不改算例"""
    rep, _stop = GC.check_study(study)
    items: list[dict] = []

    def add(kind, body, where, detail, action=None, blocked=None, needs=None):
        it = {"id": f"G{len(items) + 1}", "kind": kind, "body": body, "where_mm": _round(where, 3) if where is not None else None,
              "detail": detail, "action": action, "blocked": blocked}
        if needs:
            it["needs"] = needs
        items.append(it)
        return it

    work = tempfile.TemporaryDirectory(prefix="wq_survey_")
    tmp = Path(work.name)
    bodies = []
    for b in study["bodies"]:
        if b.get("kind", "solid") != "solid":
            continue
        r = rep["bodies"].get(b["id"]) or {}
        h = _h(study, r.get("diag_mm") or 100.0)
        for ov in r.get("overlaps") or []:
            add("overlap", b["id"], ov.get("center_mm"), {"solids": [i + 1 for i in ov["solids"]], "volume_mm3": ov["volume_mm3"]},
                blocked="重叠的实体只能回 CAD 改")
        if len(r.get("solids") or []) > 1 and not r.get("overlaps"):
            parts, ms = _split_bodies(b, r, tmp)
            cen = np.mean([s["center_mm"] for s in r["solids"]], axis=0)
            # 几组互不相连 → 必须拆（不拆不算）；几块都贴合 → 可以粘成一个零件，也可以拆开各选材料
            it = add("assembly", b["id"], cen, {"solids": len(parts), "groups": len(r["groups"]), "new_ids": [p["id"] for p in parts],
                                                "volumes_mm3": [s["volume_mm3"] for s in r["solids"]], "must_split": len(r["groups"]) > 1},
                     action={"geometry_prep": {"multi_solid": [ms]}})
            for p in parts:
                bodies.append({**p, "_needs": it["id"], "_h": h})
        else:
            bodies.append({**b, "_needs": None, "_h": h})
        nfs = r.get("narrow_faces") or []
        if nfs:                                        # 一个零件一条：合并碎面按零件做；有载荷的面合并后面积须不变（geomprep 核）
            refs = GP._referenced(study, b["id"])
            add("narrow_face", b["id"], nfs[0]["center_mm"],
                {"faces": [x["face"] for x in nfs], "width_min_mm": min(x["width_mm"] for x in nfs), "mesh_size_mm": h,
                 "loaded_faces": sorted({x["face"] for x in nfs} & refs)},
                action={"geometry_prep": {"merge_faces": [b["id"]]}})

    # 零件之间：拆装配之后的零件也算在内
    if len(bodies) >= 2:
        bt = GC.between([{"id": b["id"], "step_path": b["step_path"]} for b in bodies], rep.get("tolerance_mm"),
                        (study.get("mesh") or {}).get("size_mm"))
        need = {b["id"]: b["_needs"] for b in bodies}
        for ov in bt["overlaps"]:
            add("overlap", ov["bodies"][0], ov.get("center_mm"), {"bodies": ov["bodies"], "volume_mm3": ov["volume_mm3"]},
                blocked="零件之间重叠：压装请写接触（过盈）；否则回 CAD 改")
        faces = {b["id"]: {f["id"]: f for f in G.faces(b["step_path"])[0]} for b in bodies}
        touch = {(c["a"]["body"], c["a"]["faces"][0], c["b"]["body"], c["b"]["faces"][0]) for c in bt["candidates"]}
        for kind, rows in (("contact", bt["candidates"]), ("gap", bt["gaps"])):
            for c in rows:
                a, bb = c["a"], c["b"]
                if kind == "gap" and (a["body"], a["faces"][0], bb["body"], bb["faces"][0]) in touch:
                    continue                           # 同一对面已经贴合（另一处有缝），按贴合列一条
                ns = sorted({x for x in (need.get(a["body"]), need.get(bb["body"])) if x})
                conn = {"type": "bonded", "a": a, "b": bb, "detected": True}
                if kind == "gap":
                    conn["tolerance_mm"] = round(c["distance_mm"] * GAP_TIE, 9)
                where = c.get("center_mm") or faces[a["body"]][a["faces"][0]]["center"]
                add(kind, a["body"], where, {"a": a, "b": bb, "surface": c["kind"], "distance_mm": c["distance_mm"],
                                             "overlap_share": c["overlap_share"]},
                    action={"connections": [conn]}, needs=ns or None)

    for b in bodies:
        h = b["_h"]
        refs = GP._referenced(study, b["id"]) if not b["_needs"] else set()
        ns = [b["_needs"]] if b["_needs"] else None
        for sf in _small_features(b["step_path"], h, refs):
            add("small_feature", b["id"], sf["center_mm"], {k: v for k, v in sf.items() if k not in ("center_mm", "loaded")} | {"mesh_size_mm": h},
                action={"geometry_prep": {"defeature": [{"body": b["id"], "faces": [sf["face"]]}]}},
                blocked="这个面上有载荷、支承或连接" if sf["loaded"] else None, needs=ns)
        th = _thin(b["step_path"], tmp)
        _, solid = G.faces(b["step_path"])
        cen = np.mean(np.asarray(solid["bbox_mm"], float).reshape(2, 3), axis=0)
        if isinstance(th, dict):
            add("thin_wall", b["id"], cen, th, action={"geometry_prep": {"midsurface": [b["id"]]}}, needs=ns)
        mb = _member(b["step_path"])
        if isinstance(mb, dict):
            add("member", b["id"], cen, mb, action={"geometry_prep": {"beams": [b["id"]]}}, needs=ns)
        if len(bodies) == 1 and not b["_needs"]:
            planes = symmetry_planes(b["step_path"])
            blocked = None
            if any(s["type"] != "static" for s in study.get("steps") or []):
                blocked = "对称切割只用于静力：模态、屈曲、动力学切了会漏掉反对称的振型"
            for pl in planes:
                add("symmetry", b["id"], pl["point_mm"], {"plane": pl},
                    action={"geometry_prep": {"symmetry_cut": {"planes": [pl]}}}, blocked=blocked)
            for i in range(len(planes)):
                for j in range(i + 1, len(planes)):
                    p1, p2 = planes[i], planes[j]
                    if abs(float(np.dot(p1["normal"], p2["normal"]))) > 1e-6:
                        continue
                    add("symmetry", b["id"], p1["point_mm"], {"planes": [p1, p2], "quarter": True},
                        action={"geometry_prep": {"symmetry_cut": {"planes": [p1, p2]}}}, blocked=blocked)
    work.cleanup()
    return {"tolerance_mm": rep.get("tolerance_mm"), "items": items}


def _merge(dst: dict, frag: dict) -> None:
    for k, v in frag.items():
        if k == "connections":
            dst.setdefault("connections", []).extend(copy.deepcopy(v))
            continue
        gp = dst.setdefault("geometry_prep", {})
        for kk, vv in v.items():
            if kk == "symmetry_cut":
                gp["symmetry_cut"] = copy.deepcopy(vv)
            else:
                cur = gp.setdefault(kk, [])
                for x in vv:
                    if x not in cur:
                        cur.append(copy.deepcopy(x))


def apply(study: dict, sv: dict, chosen: dict[str, str | bool]) -> tuple[dict, list[str]]:
    """把勾选的条目写进算例副本。chosen：{条目编号: True | "bonded" | "contact"}。返回 (新算例, 没写进去的原因)。
    拒绝：编号不存在、条目没有可做的处理、被挡住（blocked）、依赖的条目没勾、两个对称切割都勾了、
    同一零件既抽中面又抽梁、对称切割配上抽中面 / 抽梁 / 连接（对称切割本版只切不带连接的实体）"""
    st = copy.deepcopy(study)
    by = {x["id"]: x for x in sv["items"]}
    refused = []
    on = [k for k, v in chosen.items() if v and k in by]
    sym = [k for k in on if by[k]["kind"] == "symmetry"]
    ideal: dict[str, list[str]] = {}
    for k in on:
        if by[k]["kind"] in ("thin_wall", "member"):
            ideal.setdefault(by[k]["body"], []).append(k)
    conn = [k for k in on if by[k]["kind"] in ("contact", "gap")]
    split = {by[k]["body"]: k for k in on if by[k]["kind"] == "assembly"}
    for k, v in chosen.items():
        if not v:
            continue
        it = by.get(k)
        if it is None:
            refused.append(f"{k}：体检单里没有这一条")
            continue
        if it["action"] is None or it["blocked"]:
            refused.append(f"{k}：{it['blocked'] or '这一条没有可做的处理'}")
            continue
        if it["kind"] != "assembly" and it["body"] in split:
            refused.append(f"{k}：零件 {it['body']} 已按 {split[it['body']]} 拆开，这一条对拆开前的零件，不再适用")
            continue
        miss = [n for n in it.get("needs") or [] if not chosen.get(n)]
        if miss:
            refused.append(f"{k}：要先采纳 {'、'.join(miss)}（拆装配）")
            continue
        if it["kind"] == "symmetry" and len(sym) > 1:
            refused.append(f"{k}：对称切割只能选一条（{'、'.join(sym)}）")
            continue
        if it["kind"] in ("thin_wall", "member") and len(ideal[it["body"]]) > 1:
            refused.append(f"{k}：零件 {it['body']} 只能抽中面或抽梁其一（{'、'.join(ideal[it['body']])}）")
            continue
        if it["kind"] == "symmetry" and (ideal or conn):
            refused.append(f"{k}：对称切割本版只切不带连接的实体：与 {'、'.join([x for v in ideal.values() for x in v] + conn)} 不能同时采纳")
            continue
        frag = copy.deepcopy(it["action"])
        if it["kind"] in ("contact", "gap") and v == "contact":
            c = frag["connections"][0]
            frag["connections"][0] = {"type": "contact", "a": c["a"], "b": c["b"], "detected": True}
        _merge(st, frag)
    return st, refused
