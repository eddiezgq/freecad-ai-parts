"""ADR-0218 S8：工序装夹的零件变形（F9 有限元，变形可接受）。要本机 CalculiX（ccx）和零件 STEP（不入库，按指纹核对）。

    python -m tools.fixture_m1.f9_job <作业.json> <零件.step> <库 key> [网格尺寸 …] [--stick]

--stick：不先试摩擦，直接按全粘着算（零件大、摩擦回映跑不完时用，结论只作近似，ADR-0218 S14）。

拼装、校核照 `run_job.py`（同一套纯函数）；这里把最终夹具的接触点、夹紧点、最不利的切削载荷换回零件 STEP 的坐标，
交给 `analysis.fea.fixture_deform`：支承、挡块是只推不拉的点弹簧（接触刚度按 Boussinesq 平面接触，元件当刚体），
夹紧力、切削力是片上的力；先只夹紧（算回弹 = 平面度），再加切削（算让刀）。数和出处见作业文件 conditions.deform。
写 `<作业名>_f9_<库 key>.json`，`run_job.py` 读它填“变形可接受”。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path

from analysis.common import materials
from analysis.fea import fixture_deform as FD
from engine.fixture import assemble as A
from engine.fixture import plan as P
from engine.fixture import realpart as R
from engine.workholding import stiffness as K
from tools.fixture_m1 import run_job as J

ROOT = J.ROOT
MAT = "HT250（作业工况）"


def _t(m):
    return [[m[c][r] for c in range(3)] for r in range(3)]


def frames(geom: R.Geometry, res: R.Result):
    """底板坐标 → 零件 STEP 坐标（点、方向）：先退掉拼装位姿，再退掉转向与平移（realpart.run 里的 T）"""
    m = res.rotation
    lo, hi = geom.bbox
    corners = [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    off = tuple(-min(P._apply(m, c)[k] for c in corners) for k in range(3))
    rot, tx, ty, tz = res.assembly.pose
    mt = _t(m)

    def point(q):
        x, y = A._rot(q[0] - tx, q[1] - ty, -rot)
        return P._apply(mt, (x - off[0], y - off[1], q[2] - tz - off[2]))

    def direction(d):
        x, y = A._rot(d[0], d[1], -rot)
        return P._apply(mt, (x, y, d[2]))
    return point, direction


def face_of(geom: R.Geometry, p, outward) -> tuple[int, tuple]:
    """点所在的平面（法向与 outward 同向、点离平面不到 0.5 mm、在面内或离面边不到 1 mm），返回 (面序号, 面内的点)；
    几个面都合适时取离平面最近的"""
    best = None
    for f in geom.faces:
        if f["surface"] != "plane" or "outline" not in f:
            continue
        n = f["normal"]
        if sum(n[k] * outward[k] for k in range(3)) < 1.0 - 1e-6:
            continue
        gap = abs(sum((p[k] - f["point"][k]) * n[k] for k in range(3)))
        if gap > 0.5:
            continue
        face = R.to_face(f)
        if R._inside_face(face, p):
            cand = (gap, f["index"], tuple(p))
        else:
            cands = R.candidate_points(face, 1.0)
            if not cands:
                continue
            q = min((R.to_3d(face, c) for c in cands), key=lambda q: math.dist(q, p))
            if math.dist(q, p) > 1.0:
                continue
            cand = (math.dist(q, p), f["index"], q)
        if best is None or cand[0] < best[0]:
            best = cand
    if best is None:
        raise ValueError(f"点 {tuple(round(x, 2) for x in p)} 不在任何朝 {outward} 的平面上")
    return best[1], best[2]


def snap(geom: R.Geometry, idx: int, p, margin: float = 3.0):
    """把切削力作用点挪到加工面内离它最近的点（刀心在面角上时，刀刃上的点可能落在面外）"""
    face = R.to_face(geom.faces[idx])
    if R._inside_face(face, p):
        return tuple(p)
    for m in (margin, 1.0, 0.2):                         # 窄面上离边 margin 的点可能一个都没有：退到更小的边距
        cands = R.candidate_points(face, m)
        if cands:
            return min((R.to_3d(face, c) for c in cands), key=lambda q: math.dist(q, p))
    raise ValueError(f"面 {idx} 太窄，面内取不到点")


def build(job_path: Path, key: str):
    job, geom, setup, feats, rj = J.load(job_path)
    st, cond = J.conditions(job)
    rp, rc = J.real_library()
    plates, stock, comps, cands = J.library(key, job["libraries"][key], rp, rc)
    res = R.run(geom, setup, feats, rj, plates, stock, comps, settings=st, candidates=cands, cond=cond)
    if res.assembly is None or res.assembly.status != "ok":
        raise ValueError(f"{key}：夹具没拼出来，算不了变形")
    return job, geom, feats, cond, res


def fea_name(n: str) -> str:
    """有限元算例的点名只许字母、数字、_、-（L1.1 → L1_1）"""
    return n.replace(".", "_")


def near_face(geom: R.Geometry, p, tol: float = 0.5) -> tuple[int, tuple]:
    """离点最近的零件面（平面：点到平面距离且在面内或离面边不到 1 mm；圆柱面：点到轴的距离与半径之差），返回 (面序号, 面上的点)；
    都不到 tol 时报错。圆柱面没有轴向范围，同轴几段都合适时取面心最近的"""
    best = None
    for f in geom.faces:
        if f["surface"] == "plane" and "outline" in f:
            n = f["normal"]
            gap = abs(sum((p[k] - f["point"][k]) * n[k] for k in range(3)))
            if gap > tol:
                continue
            q = tuple(p[k] - sum((p[j] - f["point"][j]) * n[j] for j in range(3)) * n[k] for k in range(3))
            face = R.to_face(f)
            if not R._inside_face(face, q):
                cands = R.candidate_points(face, 1.0)
                if not cands:
                    continue
                q2 = min((R.to_3d(face, c) for c in cands), key=lambda c: math.dist(c, q))
                if math.dist(q2, q) > 1.0:
                    continue
                q = q2
            cand = (gap, math.dist(p, f["center"]), f["index"], q)
        elif f["surface"] == "cylinder":
            a, u, r = f["axis_point"], f["axis_dir"], f["radius_mm"]
            w = [p[k] - a[k] for k in range(3)]
            t = sum(w[k] * u[k] for k in range(3))
            rad = [w[k] - t * u[k] for k in range(3)]
            d = math.sqrt(sum(x * x for x in rad))
            if abs(d - r) > tol or d < 1e-9:
                continue
            q = tuple(a[k] + t * u[k] + rad[k] * r / d for k in range(3))
            cand = (abs(d - r), math.dist(p, f["center"]), f["index"], q)
        else:
            continue
        if best is None or cand[:2] < best[:2]:
            best = cand
    if best is None:
        raise ValueError(f"点 {[round(x, 2) for x in p]} 附近没有零件面（平面、圆柱面）")
    return best[2], best[3]


def study(job: dict, geom: R.Geometry, feats: dict, cond: R.Conditions, res: R.Result, step: Path, size: float):
    if res.fea_pins:
        return study_pins(job, geom, feats, cond, res, step, size)
    dd = job["conditions"]["deform"]
    v = lambda k: dd[k]["value"]
    E, nu, dc = float(v("elastic_modulus_mpa")), float(v("poisson_ratio")), float(v("contact_diameter_mm"))
    point, direction = frames(geom, res)
    kn, kt = K.flat_normal(dc, E, nu), K.flat_tangential(dc, E, nu)
    sup, names = [], []
    for n, q, d in res.assembly.contacts:
        p, dn = point(q), direction(d)
        idx, at = face_of(geom, p, tuple(-x for x in dn))
        sup.append({"type": "point_spring", "body": "b", "faces": [idx + 1], "name": fea_name(n), "point_mm": list(at), "direction": list(dn),
                    "radius_mm": dc / 2, "normal_stiffness_n_per_mm": kn, "tangential_stiffness_n_per_mm": kt})
        names.append(n)
    f3 = res.checks.get("F3")
    if f3 is None or getattr(f3, "worst_case", None) is None:
        raise ValueError("F3 没算（缺工况数据或夹紧力），没有最不利切削工况，算不了变形")
    loads, clamps, forces = [], set(), {}
    for c in res.assembly.columns:
        if c.press is None:
            continue
        f, src = f3.clamp_forces.get((c.target, tuple(c.cell)), (None, None))      # 与 F3 同一个数（表优先、工况核过）
        if f is None:
            raise ValueError(f"{c.target} 的夹紧力 F3 也没有，算不了变形")
        forces[c.target] = [f, src]
        p, dn = point(c.press), direction(c.press_dir)
        idx, at = face_of(geom, p, tuple(-x for x in dn))
        loads.append({"type": "patch_force", "body": "b", "faces": [idx + 1], "name": fea_name(c.target), "point_mm": list(at),
                      "radius_mm": dc / 2, "vector_n": [f * x for x in dn]})
        clamps.add(c.target)
    fea_clamps = {fea_name(n) for n in clamps}
    # 切削：F3 最不利的那个工况（粗铣），按工步 2 的主切削力缩放（同一位置、同一方向；切削力与 fz^(1−mc)·ap 成正比由 Kienzle 算）
    worst = f3.worst_case
    case = next(c for c in res.cases if c.name == worst)
    ld = case.loads[0]
    c2 = cut_w2(job, cond)
    scale = c2.fc_n / cond.cutting.fc_n
    got, _ = R.feature_faces(feats[v("feature").split(":", 1)[-1]], geom.model_faces())
    if len(got) != 1 or got[0] not in res.machined:
        raise ValueError(f"算变形的加工面 {v('feature')} 要正好是这道工序做出的一个面，模型上是 {got}")
    target = got[0]
    at = snap(geom, target, point(ld.point))
    loads.append({"type": "patch_force", "body": "b", "faces": [target + 1], "name": "Fc", "point_mm": list(at),
                  "radius_mm": float(v("cut_patch_radius_mm")), "vector_n": [x * scale for x in direction(ld.force)]})
    st = {"format": "fea-study/1", "name": "机壳下件工序 10 装夹变形", "bodies": [{"id": "b", "step_path": str(step), "material": MAT}],
          "supports": sup, "loads": loads, "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": size}, "time_limit_s": 6000}
    machined = [{"name": f"底面 A（面 {target}）", "faces": [target + 1], "normal": list(geom.faces[target]["normal"]),
                 "tol_mm": float(v("tol_mm"))}]
    info = {"worst_case": worst, "clamp_forces": forces, "cut_w1_n": cond.cutting.fc_n, "cut_w2_n": c2.fc_n, "cut_w2_text": c2.text,
            "contact_stiffness_n_per_mm": [kn, kt], "supports": names, "clamps": sorted(clamps)}
    return st, machined, {fea_name(n): float(v("friction")) for n in names}, fea_clamps, info


def along_hole(fd: dict, p, inset: float) -> tuple:
    """孔轴上的点 p 沿轴挪进圆柱面的轴向范围里（离两端至少 inset；面太短就取面中点）。圆柱面的轴向范围：面心 ± 孔长/2，孔长 = 面积 / 周长"""
    a, u, r = fd["axis_point"], fd["axis_dir"], float(fd["radius_mm"])
    tc = sum((fd["center"][k] - a[k]) * u[k] for k in range(3))
    half = float(fd["area_mm2"]) / (2 * math.pi * r) / 2
    t = sum((p[k] - a[k]) * u[k] for k in range(3))
    lo, hi = tc - half + inset, tc + half - inset
    t = tc if lo > hi else min(max(t, lo), hi)
    return tuple(a[k] + t * u[k] for k in range(3))


def feat(feats: dict, key: str) -> dict:
    """特征：先按带前缀的键（“l:bottom”），再按不带前缀的（S9 起两种都有）"""
    return feats[key] if key in feats else feats[key.split(":", 1)[-1]]


def study_pins(job: dict, geom: R.Geometry, feats: dict, cond: R.Conditions, res: R.Result, step: Path, size: float):
    """一面两销夹具的有限元算例（ADR-0218 S11）：主基准面支承同 S8；定位销每个接触方向在孔壁正对的两点各一个只推不拉的法向弹簧
    （不设切向、不加摩擦）；
    拉紧缸是螺孔孔口一圈上的分布力（F3 的拉紧力）；辅助支承作业给了刚度、推力才进（S16：预载 + 只受压弹簧），否则不进（偏保守）；切削取 deform.cut 那一工步在 F3 里 s* 最小的工况"""
    dd = job["conditions"]["deform"]
    v = lambda k: dd[k]["value"]
    E, nu, dc = float(v("elastic_modulus_mpa")), float(v("poisson_ratio")), float(v("contact_diameter_mm"))
    point, direction = frames(geom, res)
    kn, kt = K.flat_normal(dc, E, nu), K.flat_tangential(dc, E, nu)
    sup, names = [], []
    for n, q, d in res.assembly.contacts:
        p, dn = point(q), direction(d)
        idx, at = face_of(geom, p, tuple(-x for x in dn))
        sup.append({"type": "point_spring", "body": "b", "faces": [idx + 1], "name": fea_name(n), "point_mm": list(at), "direction": list(dn),
                    "radius_mm": dc / 2, "normal_stiffness_n_per_mm": kn, "tangential_stiffness_n_per_mm": kt})
        names.append(n)
    fp = res.fea_pins
    pin_names = []
    for k, (n, q, d, hole) in enumerate(fp["pins"]):
        # 销顶孔壁：沿接触法向 ±n 各一个只推不拉的点弹簧，挂在孔壁上正对的两点（插入段中点那一圈上）；受拉的那一侧自动去掉
        r = float(geom.faces[hole]["radius_mm"])
        c, dn = along_hole(geom.faces[hole], point(q), 0.5), direction(d)
        for sgn, tag in ((1.0, "a"), (-1.0, "b")):
            nm = f"pin{k + 1}{tag}"
            sup.append({"type": "point_spring", "body": "b", "faces": [hole + 1], "name": nm,
                        "point_mm": [c[j] + sgn * r * dn[j] for j in range(3)], "direction": [sgn * x for x in dn],
                        "radius_mm": dc / 2, "normal_stiffness_n_per_mm": kn})
            pin_names.append([nm, n, hole])
    # 辅助支承（ADR-0218 S16）：拉紧时只有弹簧推着（预载，第一步当力），锁紧后是只受压的法向弹簧（第二步）；
    # 两项数据都给了才进，缺一项照旧不进（S11）
    aux_names = []
    aux_k = dd.get("aux_stiffness_n_per_mm", {}).get("value")
    aux_f = dd.get("aux_preload_n", {}).get("value")
    if fp["aux"] and aux_k is not None and aux_f is not None:
        faces = {str(k): int(f) for k, f in dd.get("aux_faces", {}).get("value", {}).items()}
        for n, q, d in fp["aux"]:
            mt = re.match(r"辅助支承 (\d+)", n)                   # 工序数据里的序号（不在零件上的点 F3 已跳过，序号照原样）
            if mt is None:
                raise ValueError(f"辅助支承名“{n}”里没有序号，对不上作业 aux_faces")
            no = mt.group(1)
            p, dn = point(q), direction(d)
            if no in faces:
                # 作业给了面号（撑在曲面上，零件几何里曲面只有面心；在 STEP 上量的，见出处）：先用它，不让“附近的面”误认
                idx, at = faces[no], tuple(p)
            else:
                try:
                    idx, at = face_of(geom, p, tuple(-x for x in dn))
                except ValueError:
                    try:
                        idx, at = near_face(geom, p)
                    except ValueError:
                        raise ValueError(f"{n} 的点不在零件的平面、圆柱面上，作业变形数据 aux_faces 也没给面号，算不了变形") from None
            nm = f"aux{no}"
            sup.append({"type": "point_spring", "body": "b", "faces": [idx + 1], "name": nm, "point_mm": list(at),
                        "direction": list(dn), "radius_mm": dc / 2, "normal_stiffness_n_per_mm": float(aux_k),
                        "preload_n": float(aux_f)})
            aux_names.append([nm, n])
    f3 = res.checks.get("F3")
    if f3 is None or getattr(f3, "worst_case", None) is None:
        raise ValueError("F3 没算（缺工况数据或夹紧力），算不了变形")
    loads, forces = [], {}
    for nm, hole, q, d, f, src in fp["pulls"]:
        if f is None:
            raise ValueError(f"{nm} 的拉紧力没给（工况数据 pull_force），算不了变形")
        r = float(geom.faces[hole]["radius_mm"])
        dn = direction(d)
        at = along_hole(geom.faces[hole], point(q), r)          # 孔口有倒角时圆柱面从倒角下沿起：中心挪到圆柱面起点以里一个半径
        loads.append({"type": "patch_force", "body": "b", "faces": [hole + 1], "name": f"pull_F{hole}", "point_mm": list(at),
                      "radius_mm": 1.5 * r, "vector_n": [f * x for x in dn]})
        forces[nm] = [f, src]
    for k, (nm, q, d, f, src) in enumerate(fp.get("pushes", [])):
        # 侧推（ADR-0218 S15）：推力是零件外表面上一小片的力（片半径取接触直径的一半，同支承），夹紧载荷
        if f is None:
            raise ValueError(f"{nm} 的推力没给（工况数据 side_push_force_n），算不了变形")
        try:
            idx, at = near_face(geom, point(q))
        except ValueError:
            # 顶在曲面（铸件拔模的 B 样条外表面）上：零件几何里曲面只有面心，用作业给的面号和点（射线打出来的，见出处）
            sp = job["settings"].get("side_push", {})
            if k >= len(sp.get("faces", [])):
                raise ValueError(f"{nm} 的点不在零件的平面、圆柱面上，作业 side_push 也没给面号，算不了变形") from None
            idx, at = int(sp["faces"][k]), tuple(point(q))
        loads.append({"type": "patch_force", "body": "b", "faces": [idx + 1], "name": f"push_{k + 1}", "point_mm": list(at),
                      "radius_mm": dc / 2, "vector_n": [f * x for x in direction(d)]})
        forces[nm] = [f, src]
    clamps = {x["name"] for x in loads}
    cut = v("cut")
    per = getattr(f3, "per_case", {}) or {}
    cands = [c for c in res.cases if c.name == cut or c.name.startswith(cut + " ")]
    if not cands:
        raise ValueError(f"变形数据的工步“{cut}”在 F3 工况里没有")
    known = [c for c in cands if per.get(c.name) is not None]
    if not known:
        raise ValueError(f"工步“{cut}”的工况 F3 都没算出 s*，算不了变形")
    case = min(known, key=lambda c: per[c.name])
    rc = float(v("cut_patch_radius_mm"))
    spec = next((c for c in cond.cuts if c.name == cut), None)
    cut_faces = sorted({i for f in (spec.features if spec else ()) for i in R.feature_faces(feat(feats, f), geom.model_faces())[0]})
    for k, ld in enumerate(x for x in case.loads if x.scaled):
        p = point(ld.point)
        try:
            if spec is not None and spec.kind == "mill":          # 铣削力的点在刀心：直接挪到这一工步的加工面上，不找“碰巧近”的别的面
                raise ValueError
            idx, at = near_face(geom, p)
        except ValueError:
            # 铣削的作用点在刀心（可能在面外）：挪到这一工步加工面上离它最近的点（同 S8 的 snap）
            got_ = []
            for i in cut_faces:
                if geom.faces[i]["surface"] == "plane":
                    try:
                        got_.append((math.dist(snap(geom, i, p), p), i, snap(geom, i, p)))
                    except ValueError:
                        continue
            if not got_:
                raise
            _, idx, at = min(got_)
        loads.append({"type": "patch_force", "body": "b", "faces": [idx + 1], "name": f"Fc{k + 1}", "point_mm": list(at),
                      "radius_mm": rc, "vector_n": list(direction(ld.force))})
    got, _ = R.feature_faces(feat(feats, v("feature")), geom.model_faces())
    nrm = [geom.faces[i].get("normal") for i in got]
    coplanar = got and all(geom.faces[i]["surface"] == "plane" for i in got) and all(
        sum(n[k] * nrm[0][k] for k in range(3)) > 1 - 1e-9
        and abs(sum((geom.faces[i]["point"][k] - geom.faces[got[0]]["point"][k]) * nrm[0][k] for k in range(3))) < 1e-6
        for i, n in zip(got, nrm))
    if not coplanar or any(i not in res.machined for i in got):
        raise ValueError(f"算变形的加工面 {v('feature')} 要是这道工序做出的、共面的平面，模型上是 {got}")
    target = got[0]
    st = {"format": "fea-study/1", "name": str(dd.get("study_name", {}).get("value", "一面两销装夹变形")),
          "bodies": [{"id": "b", "step_path": str(step), "material": MAT}],
          "supports": sup, "loads": loads, "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": size}, "time_limit_s": 6000}
    machined = [{"name": f"{v('feature').split(':', 1)[-1]}（面 {'、'.join(map(str, got))}）", "faces": [i + 1 for i in got],
                 "normal": list(geom.faces[target]["normal"]), "tol_mm": float(v("tol_mm"))}]
    info = {"worst_case": case.name, "clamp_forces": forces, "contact_stiffness_n_per_mm": [kn, kt], "supports": names,
            "pins": pin_names, "clamps": sorted(clamps),
            **({"aux": aux_names, "aux_stiffness_n_per_mm": float(aux_k), "aux_preload_n": float(aux_f),
                "note": (f"辅助支承 {len(aux_names)} 个进了有限元（ADR-0218 S16）：只夹紧时只有弹簧推力 {float(aux_f):g} N，"
                         f"锁紧后加切削时是只受压的弹簧、刚度 {float(aux_k):g} N/mm；推力、刚度都是示意值（没选型号）")}
               if aux_names else
               {"aux_not_in_fea": [a[0] for a in fp["aux"]],
                "note": ("辅助支承没进有限元（作业变形数据没给 aux_stiffness_n_per_mm、aux_preload_n；"
                         "不进偏保守，回弹、让刀算大）（ADR-0218 S11、S16）") if fp["aux"] else ""})}
    return st, machined, {fea_name(n): float(v("friction")) for n in names}, clamps, info


def fingerprint(st: dict, machined: list, mu: dict, clamps: set, job: dict) -> str:
    """输入指纹：算例（不含 STEP 路径）、加工面、摩擦、夹紧点、作业的变形数据。记录接回时重算比对，
    夹紧力、点的位置、材料、网格、公差改了都对不上（ADR-0218 S8）"""
    s2 = json.loads(json.dumps(st))
    for b in s2["bodies"]:
        b.pop("step_path", None)
    s2["mesh"].pop("size_mm", None)
    key = {"study": s2, "machined": machined, "mu": mu, "clamps": sorted(clamps), "deform": job["conditions"]["deform"]}
    return hashlib.sha256(json.dumps(key, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def cut_w2(job: dict, cond: R.Conditions) -> R.Cutting:
    j = json.loads(json.dumps(job))
    c, d = j["conditions"]["cutting"], j["conditions"]["deform"]
    c["feed_per_rev_mm"], c["ap_mm"] = d["feed_per_rev_mm"], d["ap_mm"]
    return J.conditions(j)[1].cutting


def heal_step(job: dict, step: Path, st: dict, machined: list, workdir: Path) -> dict:
    """有限元前查模型（ADR-0218 S10）：有相切零壁厚就补料修掉、去小圆角，算例和加工面的面号换成修过的模型的面号，
    study 里的 STEP 换成修过的；修不了照实返回原因（列出接触位置）。返回 {ok, why?, record}"""
    dd = job["conditions"]["deform"]
    rmax = float(dd["defeature_radius_mm"]["value"]) if "defeature_radius_mm" in dd else None
    used = sorted({f - 1 for x in st["supports"] + st["loads"] for f in x.get("faces", [])} | {f - 1 for m in machined for f in m["faces"]})
    out_step = workdir / (step.stem + "_healed.step")
    r = repair_isolated(step, out_step, rmax, used)
    c = r["contacts"]
    n_con = len(c["edges"]) + len(c["vertices"]) + len(c["zero_length_edges"])
    rec = {"contacts": n_con, "contact_list": (c["edges"] + c["vertices"] + c["zero_length_edges"])[:40],
           "fills": r.get("fills", []), "added_mm3": r.get("added_mm3"), "volume_before_mm3": r["volume_before_mm3"],
           "volume_after_mm3": r.get("volume_after_mm3"), "defeatured": r.get("defeatured", []), "defeature_radius_mm": rmax,
           "defeature_failed": bool(r.get("defeature_failed"))}
    for k in ("fill_pass", "outside_mm3", "small_edges_dropped", "bad_vertices", "notches", "notch_removed_mm3"):  # ADR-0218 S13
        if k in r:
            rec[k] = r[k]
    if not r["ok"]:
        return {"ok": False, "why": f"有限元前查模型：{r['why']}；{contact_text(c)}", "record": rec}
    fm = r["face_map"]
    for x in st["supports"] + st["loads"]:
        if "faces" in x:
            x["faces"] = sorted({j + 1 for f in x["faces"] for j in fm[f - 1]})
    for m in machined:
        m["faces"] = sorted({j + 1 for f in m["faces"] for j in fm[f - 1]})
    for b in st["bodies"]:
        b["step_path"] = str(out_step)
    return {"ok": True, "record": rec}


HEAL_KEYS = ("fills", "defeatured", "added_mm3", "volume_before_mm3", "volume_after_mm3", "defeature_radius_mm")


def reusable(prev: dict, out: dict) -> bool:
    """上次摩擦没收住的那次能不能拿来用（不重算约 100 分钟）：零件 STEP 指纹、输入指纹、网格尺寸、修模型的结果都要一样"""
    if not friction_stuck(prev.get("friction_stuck_result") or prev.get("result") or {}):
        return False
    same = all(prev.get(k) == out.get(k) for k in ("step_sha256", "input_sha256", "mesh_sizes_mm"))
    ph, oh = prev.get("heal") or {}, out.get("heal") or {}
    return same and all(ph.get(k) == oh.get(k) for k in HEAL_KEYS)


def friction_stuck(result: dict) -> bool:
    """第一层网格就因摩擦回映没收住（“轮还没收住”）而停下"""
    lv = (result.get("levels") or [{}])[0]
    return not lv.get("ok", True) and any(str((lv.get(k) or {}).get("message", "")).find("轮还没收住") >= 0
                                          and (lv.get(k) or {}).get("status") == "no_converge" for k in ("clamp", "full"))


def repair_isolated(step: Path, out_step: Path, rmax, used) -> dict:
    """在子进程里跑 heal.repair：cadquery-ocp 与 gmsh 各带一份 OpenCascade，同一进程先后用会段错误（CI 上出现过）"""
    import subprocess
    code = ("import json, sys\nfrom analysis.fea import heal as H\na = json.loads(sys.argv[1])\n"
            "r = H.repair(a['step'], a['out'], defeature_radius_mm=a['r'], keep_faces=a['keep'])\n"
            "r['face_map'] = {str(k): v for k, v in r.get('face_map', {}).items()}\n"
            "sys.stdout.write('\\n@@' + json.dumps(r))\n")
    arg = json.dumps({"step": str(step), "out": str(out_step), "r": rmax, "keep": list(used)})
    p = subprocess.run([sys.executable, "-c", code, arg], capture_output=True, text=True, cwd=ROOT, check=False)
    if p.returncode or "@@" not in p.stdout:
        raise RuntimeError(f"查模型的子进程出错：{p.stderr[-500:]}")
    r = json.loads(p.stdout.rsplit("@@", 1)[1])
    r["face_map"] = {int(k): v for k, v in r.get("face_map", {}).items()}
    return r


def contact_text(c: dict, n: int = 6) -> str:
    """接触清单的文字：零件面号（从 0 起，与零件几何文件一致）和位置"""
    parts = [f"F{'/F'.join(str(i) for i in e['owners'])} 的边贴在 F{e['face']} 上 @({', '.join(f'{v:g}' for v in e['point'])})" for e in c["edges"]]
    parts += [f"F{'/F'.join(str(i) for i in v['owners'])} 的角点落在 F{v['face']} 上 @({', '.join(f'{x:g}' for x in v['point'])})" for v in c["vertices"]]
    parts += [f"零长度边（F{'/F'.join(str(i) for i in z['owners'])}）@({', '.join(f'{x:g}' for x in z['point'])})" for z in c["zero_length_edges"]]
    total = len(parts)
    tg = f"（另按几何查出圆柱与平面相切 {len(c['tangents'])} 段）" if c.get("tangents") else ""
    return (f"共 {total} 处接触{tg}：" + "；".join(parts[:n]) + ("……" if total > n else "")) if total else f"没查出边、角点接触{tg}"


def run(job_path: Path, step: Path, key: str, sizes: list[float], ccx: str, workdir: Path | None = None,
        previous: dict | None = None, stick: bool = False) -> dict:
    job, geom, feats, cond, res = build(job_path, key)
    workdir = workdir or step.parent
    sha = hashlib.sha256(step.read_bytes()).hexdigest()
    if sha != geom.step_sha256:
        raise ValueError(f"STEP 指纹 {sha[:12]} 与零件几何 {geom.step_sha256[:12]} 对不上")
    dd = job["conditions"]["deform"]
    mat = {MAT: {"id": MAT, "name": "HT250（作业给的弹性常数）", "elastic_modulus_mpa": float(dd["elastic_modulus_mpa"]["value"]),
                 "poisson_ratio": float(dd["poisson_ratio"]["value"]), "density_kg_m3": float(dd["density_kg_m3"]["value"]),
                 "source": "；".join(f"{k}：{dd[k]['source']}" for k in ("elastic_modulus_mpa", "poisson_ratio", "density_kg_m3"))}}
    st, machined, mu, clamps, info = study(job, geom, feats, cond, res, step, sizes[0])
    out = {"format": "fixture-f9/1", "job": str(job_path.relative_to(ROOT)), "library": key, "step_sha256": sha,
           "input_sha256": fingerprint(st, machined, mu, clamps, job), "mesh_sizes_mm": sizes, "info": info,
           "note": "定位误差按 0 计：平面度是形状公差，与定位误差无关（ADR-0218 S8）"}
    healed = heal_step(job, step, st, machined, workdir)
    out["heal"] = healed["record"]
    if not healed["ok"]:
        out["error"] = healed["why"]
        return out
    with materials.job_materials(mat):
        try:
            prev = previous or {}
            if stick:
                # 直接按全粘着算（ADR-0218 S14）：大零件摩擦回映一层要几十轮、每轮约 10 分钟，本环境跑不完；
                # 与“摩擦没收住”的退路同一口径，结论只作近似（全粘着偏刚，通过降为提醒，不通过仍成立）
                out["friction"] = "全粘着（直接按全粘着算、没先试摩擦：零件大、摩擦回映要几十小时；全粘着偏刚，回弹、让刀偏小）"
                out["result"] = FD.evaluate(st, ccx, machined, mu={}, clamp_loads=clamps,
                                            locating_mm={m["name"]: 0.0 for m in machined},
                                            mesh_sizes=sizes if len(sizes) > 1 else None, checkpoint_dir=workdir)
                return out
            if reusable(prev, out):
                out["result"] = prev.get("friction_stuck_result") or prev["result"]     # 同一输入上次摩擦没收住：不重算那一次（约 100 分钟）
            else:
                out["result"] = FD.evaluate(st, ccx, machined, mu=mu, clamp_loads=clamps,
                                            locating_mm={m["name"]: 0.0 for m in machined},
                                            mesh_sizes=sizes if len(sizes) > 1 else None, checkpoint_dir=workdir)
            if friction_stuck(out["result"]):
                # 摩擦回映 40 轮没收住（ADR-0218 S10）：改按全粘着（切向弹簧不设 μN 上限、不滑）再算，结论只作近似、至少提醒；
                # 加工面的回弹、让刀主要沿法向，切向按粘着算对它们影响小。原来那次照实留在 friction_stuck_result 里
                out["friction_stuck_result"] = out["result"]
                out["friction"] = "全粘着（摩擦回映没收住，见 friction_stuck_result；全粘着偏刚，回弹、让刀偏小）"
                out["result"] = FD.evaluate(st, ccx, machined, mu={}, clamp_loads=clamps,
                                            locating_mm={m["name"]: 0.0 for m in machined},
                                            mesh_sizes=sizes if len(sizes) > 1 else None, checkpoint_dir=workdir)
        except Exception as e:                       # 网格划不出（零件模型有自相交、重叠的面）等：照实记下，交给人修模型
            if not any(w in str(e) for w in ("3D mesh failed", "Invalid boundary mesh", "overlapping facets")):
                raise
            out["error"] = f"有限元网格划不出（{e}）：{diagnose(step)}"
    return out


def diagnose(step: Path) -> str:
    """网格划不出时查是哪几个面：用 Delaunay 再划一次，它会点名边界网格重叠的面（gmsh 面号从 1 起，零件面号 = 它 − 1）"""
    import re

    import gmsh
    if gmsh.isInitialized():                         # 有限元那一步出错时没收尾
        gmsh.finalize()
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(str(step))
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.Algorithm3D", 1)
        try:
            gmsh.model.mesh.generate(3)
            if len(gmsh.model.mesh.getElementsByType(4)[0]):
                return "换 Delaunay 能划出，原因不明"
            return "换 Delaunay 也没有体单元"
        except Exception as e:  # noqa: BLE001  gmsh 出错只抛 Exception
            m = re.search(r"overlapping facets\) on surface (\d+) surface (\d+)", str(e))
            if m:
                a, b = int(m.group(1)) - 1, int(m.group(2)) - 1
                return f"零件面 F{a} 与 F{b} 的表面网格重叠（模型有自相交的面）"
            return str(e)[:200]
    finally:
        gmsh.finalize()


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--stick"]
    stick = "--stick" in sys.argv[1:]
    job, step, key = Path(args[0]).resolve(), Path(args[1]), args[2]
    jd = json.loads(job.read_text(encoding="utf-8"))
    sizes = [float(x) for x in args[3:]] or [float(x) for x in jd["conditions"]["deform"]["mesh_sizes_mm"]["value"]]
    path = job.with_name(job.stem + f"_f9_{key}.json")
    prev = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    out = run(job, step, key, sizes, os.environ.get("FAP_CCX") or "ccx", previous=prev, stick=stick)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=FD_json) + "\n", encoding="utf-8")
    if "error" in out:
        print(out["error"])
    for m in out.get("result", {}).get("machined", []):
        print(m["name"], m["cutting_mm"], m["springback_mm"], [f["message"] for f in m["findings"]])


def FD_json(o):
    import numpy as np
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, np.floating | np.integer):
        return o.item()
    raise TypeError(type(o))


if __name__ == "__main__":
    main()
