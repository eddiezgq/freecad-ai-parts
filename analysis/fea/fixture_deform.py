"""零件变形进 F7 精度预算（ADR-0164 第 12 节十一之 2；ADR-0184）。调用本机 CalculiX；不联网、不调用 LLM。

一个夹具状态（零件 STEP + 点弹簧支承 + 夹紧力 + 切削力）在同一套网格上算两次：
- 只夹紧（only_loads = 夹紧力）：加工面在夹紧下的形状。加工把它切平，松开后回弹，平面度误差 = 夹紧下的形状误差（扣掉最小二乘平面后的极差）；
- 全部载荷：减去只夹紧，得切削力引起的增量；加工面沿法向的最大增量就是让刀（尺寸误差，按最坏的位置取）。
两项与定位误差（F7）一起按 `engine.fixture.f9.deformation_findings` 判（≤ T/3 通过、≤ T 提醒、> T 不通过）。

可信度：两次都要 status ok（反力平衡过、接触收敛）、网格质量不是 fail；给了三层以上网格尺寸时，每个变形量都要过网格收敛
（`trust.convergence`，让刀、回弹逐量判），没过的那一量、或只算了一两层，只作估计（当缺数据，数照报）。有点在滑时注明“近似”。
"""

from __future__ import annotations

import copy
import itertools

import numpy as np

from analysis.fea import fixture_contact as FC
from analysis.fea import trust
from engine.fixture.f9 import deformation_findings


def _one(study: dict, ccx: str, mu, clamp_loads, size: float | None, checkpoint_dir=None):
    st = copy.deepcopy(study)
    if size is not None:
        st.setdefault("mesh", {})["size_mm"] = float(size)
    ck = (lambda k: None) if checkpoint_dir is None else (lambda k: f"{checkpoint_dir}/f9_ckpt_{size}_{k}.json")
    clamp = FC.solve(st, ccx, mu, clamp_loads, only_loads=set(clamp_loads), checkpoint=ck("clamp"))
    full = FC.solve(st, ccx, mu, clamp_loads, start=clamp if clamp.get("status") == "ok" else None,  # 先夹紧、再切削
                    checkpoint=ck("full"))
    return clamp, full


def _ok(r: dict) -> bool:
    return r.get("status") == "ok" and r["balance"]["verdict"] == trust.PASS and r["mesh_quality"]["verdict"] != trust.FAIL


def evaluate(study: dict, ccx: str, machined: list[dict], *, mu: dict[str, float] | None = None,
             clamp_loads=frozenset(), locating_mm: dict[str, float | None] | None = None,
             mesh_sizes: list[float] | None = None, conv_tol: float = 0.05, keep_surfaces: bool = False,
             checkpoint_dir=None) -> dict:
    """machined：[{name, faces: [STEP 面号], normal: 加工面外法向, tol_mm, cut_applies?}]（只适用于平面）；cut_applies 假：
    算例里的切削力不是加工这个面时的力，这个面只算回弹、让刀当缺；locating_mm：{name: F7 定位误差}；
    切削力只放在算例给的一个位置：刀走到别处（如筋端部）让刀可能更大——要判最坏，把几个位置分别算（结果里注明）；
    mesh_sizes：从粗到细的网格尺寸（≥ 3 层才判网格收敛），不给就用算例里的一层。返回各层原始结果摘要、每个加工面的数和判定；
    keep_surfaces：再返回最后算成的一层的表面结果（"clamp" 只夹紧、"cut" 切削增量），出图用；
    checkpoint_dir：每轮接触状态写在这里，长算被打断后重跑从上次算到的地方接着算（ADR-0218 S16）"""
    sizes = list(mesh_sizes) if mesh_sizes else [None]
    if len(sizes) > 1 and any(b >= a for a, b in itertools.pairwise(sizes)):
        raise ValueError("mesh_sizes 要从粗到细")
    loads = {x.get("name") for x in study.get("loads", []) if x["type"] == "patch_force"}
    if not set(clamp_loads) and not any(x.get("preload_n") for x in study["supports"] if x["type"] == "point_spring"):
        raise ValueError("没有夹紧力（clamp_loads 空、也没有带预载的点）：“只夹紧”这一次没有载荷，算不出回弹")
    if set(clamp_loads) - loads:
        raise ValueError(f"clamp_loads 里有算例没有的片上的力：{sorted(set(clamp_loads) - loads)}")
    locating_mm = locating_mm or {}
    levels, values, surfaces = [], {m["name"]: {"cut": [], "spring": []} for m in machined}, None
    for h in sizes:
        clamp, full = _one(study, ccx, mu, clamp_loads, h, checkpoint_dir)
        lv = {"mesh_size_mm": h if h is not None else (study.get("mesh") or {}).get("size_mm"),
              "clamp": _summary(clamp), "full": _summary(full), "ok": _ok(clamp) and _ok(full)}
        levels.append(lv)
        if not lv["ok"]:
            break
        try:
            inc = FC.difference(full["surface"], clamp["surface"])
        except FC.MeshMismatch as exc:                              # 不该发生（两次同一套网格）；发生了也不丢前面算好的层
            lv["ok"] = False
            lv["message"] = str(exc)
            break
        surfaces = {"clamp": clamp["surface"], "cut": inc}
        for m in machined:
            d = FC.face_displacement(inc, m["faces"], m["normal"])
            values[m["name"]]["cut"].append(max(abs(d["min_mm"]), abs(d["max_mm"])))
            values[m["name"]]["spring"].append(FC.face_displacement(clamp["surface"], m["faces"], m["normal"])["form_mm"])
        lv["approximate"] = bool(full.get("approximate") or clamp.get("approximate"))
    all_ok = all(lv["ok"] for lv in levels) and len(levels) == len(sizes)
    r = sizes[0] / sizes[1] if len(sizes) > 1 and sizes[0] and sizes[1] else 1.5
    out = []
    for m in machined:
        v = values[m["name"]]
        conv = {}
        if all_ok and len(sizes) >= 3:
            for k, what in (("cut", "让刀"), ("spring", "回弹")):
                vals = v[k]
                conv[k] = trust.convergence(vals, r, conv_tol, what, hs=[float(h) for h in sizes]) if max(vals) > 0 else \
                    trust.item(f"网格收敛（{what}）", trust.PASS, "各层都是 0")
        trusted = all_ok and len(sizes) >= 3 and all(c["verdict"] == trust.PASS for c in conv.values())
        why = ("有一层结果不可信（接触没收敛、反力不平衡或网格太差）" if not all_ok else
               "只算了一两层网格，没判网格收敛" if len(sizes) < 3 else
               "网格收敛没过：" + "、".join(w for k, w in (("cut", "让刀"), ("spring", "回弹"))
                                         if conv.get(k, {}).get("verdict") != trust.PASS) if not trusted else "")
        cut = v["cut"][-1] if v["cut"] and m.get("cut_applies", True) else None
        spring = v["spring"][-1] if v["spring"] else None
        base_ok = all_ok and len(sizes) >= 3                        # 网格收敛逐量判：让刀收敛了、回弹没收敛，让刀照样算进预算
        f = deformation_findings(m["name"], float(m["tol_mm"]), locating_mm.get(m["name"]), cut, spring, base_ok,
                                 cut_ok=conv.get("cut", {}).get("verdict") == trust.PASS,
                                 spring_ok=conv.get("spring", {}).get("verdict") == trust.PASS)
        out.append({"name": m["name"], "tol_mm": m["tol_mm"], "locating_mm": locating_mm.get(m["name"]),
                    "cut_applies": bool(m.get("cut_applies", True)),
                    "cutting_mm": cut, "springback_mm": spring, "levels_cutting_mm": v["cut"], "levels_springback_mm": v["spring"],
                    "convergence": conv, "trusted": trusted, "why_not_trusted": why,
                    "findings": [{"status": x.status, "message": x.message, "measured": x.measured, "limit": x.limit} for x in f]})
    res = {"levels": levels, "machined": out,
           "approximate": any(lv.get("approximate") for lv in levels),
           "notes": (["有点滑过：摩擦按单调加载处理，变形是近似"] if any(lv.get("approximate") for lv in levels) else []) +
           ["让刀按算例里切削力的一个位置算；刀走到别处（如薄壁端部）可能更大，要判最坏须把几个位置分别算",
            "回弹按扣掉最小二乘平面后的极差（平面度）；加工面相对定位基准的整体平移、倾斜（尺寸、平行度）不在内"]}
    if keep_surfaces:
        res["surfaces"] = surfaces
    return res


def _summary(r: dict) -> dict:
    keep = ("status", "message", "removed", "sliding", "approximate", "coarse", "offset", "coarse_loads", "mesh_size_mm")
    s = {k: r[k] for k in keep if k in r}
    if "points" in r:
        s["points"] = {n: {"normal_n": t["normal_n"], "tangential_n": t["tangential_n"]} for n, t in r["points"].items()}
    for k in ("balance", "mesh_quality"):
        if k in r:
            s[k] = r[k]
    s["surface_u_max_mm"] = float(np.abs(r["surface"]["u"]).max()) if r.get("surface") is not None else None
    return s


def write_vtk(surface: dict, path, normal=None, title: str = "F9 workpiece deformation") -> None:
    """表面结果写成 VTK 旧格式（POLYDATA，ASCII）：FreeCAD 有限元后处理的管线能直接读（着色、变形放大、剖切）。
    点数据：位移向量 displacement（mm）、位移大小 displacement_magnitude；给了 normal 再加沿它的分量 displacement_normal"""
    P = np.asarray(surface["positions"], float)
    T = np.asarray(surface["triangles"], int)
    U = np.asarray(surface["u"], float)
    lines = ["# vtk DataFile Version 3.0", title, "ASCII", "DATASET POLYDATA",
             f"POINTS {len(P)} double"]
    lines += [f"{x:.6g} {y:.6g} {z:.6g}" for x, y, z in P]
    lines.append(f"POLYGONS {len(T)} {4 * len(T)}")
    lines += [f"3 {a} {b} {c}" for a, b, c in T]
    lines.append(f"POINT_DATA {len(P)}")
    lines.append("VECTORS displacement double")
    lines += [f"{x:.7g} {y:.7g} {z:.7g}" for x, y, z in U]
    for name, vals in [("displacement_magnitude", np.linalg.norm(U, axis=1))] + \
            ([("displacement_normal", U @ np.asarray(normal, float))] if normal is not None else []):
        lines += [f"SCALARS {name} double 1", "LOOKUP_TABLE default"] + [f"{v:.7g}" for v in vals]
    lines.append(f"CELL_DATA {len(T)}")
    lines += ["SCALARS step_face int 1", "LOOKUP_TABLE default"] + [str(int(f)) for f in surface["face_of_triangle"]]
    from pathlib import Path

    Path(path).write_text("\n".join(lines) + "\n", encoding="ascii")
