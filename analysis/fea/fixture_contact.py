"""夹具接触迭代（ADR-0184 第 1 节；F9 零件变形用）。纯计算：不联网、不调用 LLM；调用本机 CalculiX。

在有限元算例里，定位、支承点是点弹簧（`point_spring`），压紧点、切削力是片上的力（`patch_force`）。这里在单次线性求解外面套一层迭代：
- **只推不拉**：`compression_only`（缺省真）的点，合法向力受拉就整点去掉（法向、切向一起）重算；
- **摩擦**：切向弹簧的力超过 μ × 法向力时，这个点去掉切向弹簧，改成沿原切向力方向、大小 μN 的片上的力，再算到法向力稳定；
  已在滑的点不再回到粘着（单调加载下偏保守的近似，结论里写明）；
- **预载**（锁住的压紧件、液压支撑）：分两步叠加——第一步带预载的点当力（预载沿 direction 推零件），只加 clamp_loads 里点名的
  载荷（夹紧力）；第二步所有点都是弹簧，加其余载荷（切削力等）和摩擦力。线性叠加：合力 = 第一步 + 第二步（带预载的点第一步的力就是预载）。
两步、各轮用同一套网格（所有点、片所在的面都加密，网格一致才能把位移相加）。

返回各点的法向、切向合力，离开、滑动的点，表面各点的合位移（按 STEP 面编号），可信度（最后一轮的反力平衡、网格质量）。
"""

from __future__ import annotations

import copy

import numpy as np

from analysis.common import materials
from analysis.fea import study as S

MAX_ROUNDS = 20


def _mats(study: dict) -> dict:
    out = {}
    for b in study["bodies"]:
        out[b["id"]] = materials.get(b["material"])
        materials.require(out[b["id"]], ["elastic_modulus_mpa", "poisson_ratio", "density_kg_m3"], "有限元")
    return out


def _run(study: dict, ccx: str, mats: dict):
    from analysis.fea import solve

    inner = S._inner(study, mats)
    stats, surface, _ = solve.solve_bodies(inner["bodies"], inner, ccx)
    return stats, surface


def solve(study: dict, ccx: str, mu: dict[str, float] | None = None, clamp_loads: set[str] | frozenset = frozenset()) -> dict:
    """study：只有一个实体、只有静力步的算例；mu：{点名: 摩擦系数}，没给的点切向弹簧照挂、不核摩擦；
    clamp_loads：锁住前就有的载荷（夹紧力）的名字，有带预载的点时第一步只加它们"""
    S.validate(study)
    if len(study["bodies"]) != 1:
        raise ValueError("夹具接触迭代只算一个零件")
    mu = mu or {}
    mats = _mats(study)
    pts = {s["name"]: s for s in study["supports"] if s["type"] == "point_spring"}
    if not pts:
        raise ValueError("算例里没有点弹簧")
    faces = sorted({f for x in study["supports"] + study.get("loads", []) if x["type"] in ("point_spring", "patch_force")
                    for f in x.get("faces") or []})
    base = copy.deepcopy(study)
    m = base.setdefault("mesh", {})
    m["refine_faces"] = sorted(set(m.get("refine_faces") or []) | set(faces))
    pre = {n for n, s in pts.items() if s.get("preload_n")}
    removed: set[str] = set()
    sliding: dict[str, np.ndarray] = {}
    fric_n: dict[str, float] = {}
    hist = []
    result = None
    for rnd in range(MAX_ROUNDS):
        try:
            totals, surf, stats = _two_steps(base, ccx, mats, pts, pre, removed, sliding, fric_n, set(clamp_loads))
        except (RuntimeError, ValueError) as exc:
            return {"status": "unstable", "message": f"第 {rnd + 1} 轮算不出（去掉受拉的点后可能约束不住零件）：{exc}",
                    "removed": sorted(removed), "sliding": sorted(sliding), "rounds": hist}
        changed = False
        for n, t in totals.items():
            s = pts[n]
            if s.get("compression_only", True) and t["normal_n"] < -1e-6 * max(1.0, abs(t["normal_n"])) and n not in removed:
                removed.add(n)
                sliding.pop(n, None)
                changed = True
        if not changed:
            for n, t in totals.items():
                if n in removed or n not in mu or not pts[n].get("tangential_stiffness_n_per_mm"):
                    continue
                N = max(t["normal_n"], 0.0)
                ft = np.asarray(t["tangential_n"], float)
                cap = mu[n] * N
                if n not in sliding and float(np.linalg.norm(ft)) > cap * (1 + 1e-6) + 1e-9:
                    sliding[n] = ft / float(np.linalg.norm(ft))
                    fric_n[n] = cap
                    changed = True
                elif n in sliding and abs(fric_n[n] - cap) > 1e-4 * max(1.0, cap):
                    fric_n[n] = cap                                 # 摩擦力随法向力更新，再算一轮
                    changed = True
        hist.append({"round": rnd + 1, "removed": sorted(removed), "sliding": sorted(sliding)})
        result = (totals, surf, stats)
        if not changed:
            break
    else:
        return {"status": "no_converge", "message": f"{MAX_ROUNDS} 轮接触状态还在变", "rounds": hist}
    totals, surf, stats = result
    return {"status": "ok", "points": totals, "removed": sorted(removed), "sliding": sorted(sliding), "rounds": hist,
            "surface": surf, "balance": stats.get("balance"), "mesh_quality": stats.get("mesh_quality"),
            "mesh_size_mm": stats.get("mesh_size_mm"), "coarse": sorted(n for n, t in totals.items() if t.get("coarse")),
            "notes": ["已在滑的点不再回到粘着：单调加载下偏保守的近似"] if sliding else []}


def _variant(base: dict, pts: dict, *, removed, sliding, fric_n, as_force: set, loads_filter, add_friction: bool) -> dict:
    st = copy.deepcopy(base)
    sup, extra = [], []
    for x in st["supports"]:
        if x["type"] != "point_spring":
            sup.append(x)
            continue
        n = x["name"]
        if n in removed:
            continue
        if n in as_force:                                        # 第一步：带预载的点当力
            extra.append({"type": "patch_force", "body": x["body"], "faces": x["faces"], "name": n + "·预载",
                          "point_mm": x["point_mm"], "radius_mm": x["radius_mm"],
                          "vector_n": [float(x["preload_n"]) * float(v) for v in x["direction"]]})
            continue
        x = {k: v for k, v in x.items() if k != "preload_n"}
        if n in sliding:
            x.pop("tangential_stiffness_n_per_mm", None)
            if add_friction:
                extra.append({"type": "patch_force", "body": x["body"], "faces": x["faces"], "name": n + "·摩擦",
                              "point_mm": x["point_mm"], "radius_mm": x["radius_mm"],
                              "vector_n": [float(fric_n[n]) * float(v) for v in sliding[n]]})
        sup.append(x)
    if not any(x["type"] != "point_spring" or x["name"] not in as_force for x in sup):
        raise ValueError("没有弹簧了")
    st["supports"] = sup
    st["loads"] = [x for x in st.get("loads", []) if loads_filter(x)] + extra
    return st


def _two_steps(base, ccx, mats, pts, pre, removed, sliding, fric_n, clamp_loads):
    active_pre = pre - removed
    runs = []
    if active_pre:
        s1 = _variant(base, pts, removed=removed, sliding=sliding, fric_n=fric_n, as_force=active_pre,
                      loads_filter=lambda x: x.get("name") in clamp_loads, add_friction=False)
        s2 = _variant(base, pts, removed=removed, sliding=sliding, fric_n=fric_n, as_force=set(),
                      loads_filter=lambda x: x.get("name") not in clamp_loads, add_friction=True)
        runs = [_run(s1, ccx, mats), _run(s2, ccx, mats) if s2["loads"] else None]
    else:
        s = _variant(base, pts, removed=removed, sliding=sliding, fric_n=fric_n, as_force=set(),
                     loads_filter=lambda x: True, add_friction=True)
        runs = [_run(s, ccx, mats)]
    totals: dict[str, dict] = {}
    for k, r in enumerate(runs):
        if r is None:
            continue
        st, _surf = r
        for n, v in (st.get("point_springs") or {}).items():
            t = totals.setdefault(n, {"normal_n": 0.0, "tangential_n": np.zeros(3), "coarse": False})
            t["normal_n"] += v["normal_n"]
            t["tangential_n"] = t["tangential_n"] + np.asarray(v["tangential_n"], float)
            t["coarse"] = t["coarse"] or v["coarse"]
    for n in active_pre:                                         # 第一步里它是力：力就是预载
        t = totals.setdefault(n, {"normal_n": 0.0, "tangential_n": np.zeros(3), "coarse": False})
        t["normal_n"] += float(pts[n]["preload_n"])
    for n in sliding:                                            # 在滑的点：切向是摩擦力（作用在零件上）
        if n in totals:
            totals[n]["tangential_n"] = totals[n]["tangential_n"] + float(fric_n[n]) * sliding[n]
    for n in removed:
        totals[n] = {"normal_n": 0.0, "tangential_n": np.zeros(3), "coarse": False}
    surf = None
    for r in runs:
        if r is None:
            continue
        s_ = r[1]
        if surf is None:
            surf = {k: (v.copy() if hasattr(v, "copy") else v) for k, v in s_.items()}
        else:
            if s_["positions"].shape != surf["positions"].shape or not np.allclose(s_["positions"], surf["positions"]):
                raise RuntimeError("两步的网格不一致，位移不能相加")
            surf["u"] = surf["u"] + s_["u"]
    for t in totals.values():
        t["normal_n"] = round(float(t["normal_n"]), 6)
        t["tangential_n"] = [round(float(x), 6) for x in t["tangential_n"]]
    return totals, surf, runs[-1][0] if runs[-1] is not None else runs[0][0]


def face_displacement(surface: dict, face_ids, direction=None) -> dict:
    """某几个 STEP 面上节点的位移：沿 direction（不给就是位移的模）的最小、最大、极差，以及扣掉刚体（最小二乘平面）后的残差极差"""
    tri = surface["triangles"][np.isin(surface["face_of_triangle"], list(face_ids))]
    if not len(tri):
        raise ValueError(f"表面结果里没有面 {list(face_ids)}")
    idx = np.unique(tri.ravel())
    X = np.asarray(surface["positions"], float)[idx]
    U = np.asarray(surface["u"], float)[idx]
    v = U @ np.asarray(direction, float) if direction is not None else np.linalg.norm(U, axis=1)
    A = np.hstack([X, np.ones((len(X), 1))])
    coef, *_ = np.linalg.lstsq(A, v, rcond=None)
    res = v - A @ coef
    return {"min_mm": float(v.min()), "max_mm": float(v.max()), "range_mm": float(v.max() - v.min()),
            "form_mm": float(res.max() - res.min()), "nodes": len(idx)}
