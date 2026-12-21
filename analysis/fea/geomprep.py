"""几何准备的执行（ADR-0289，细则-F12）：按算例的 geometry_prep 处理 STEP，生成处理后的算例。原 STEP 不改，处理后的几何写到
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
