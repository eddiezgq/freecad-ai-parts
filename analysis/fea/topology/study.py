"""拓扑优化的整个流程（细则-F21）：找形状 → 核查 → 变回实体 → 重新做有限元。

优化器自己的数只用来找形状；强度、变形的结论只来自对新实体重新做的有限元。核查过不了：判未知，或直接不给实体。
"""

from __future__ import annotations

import copy
import json
import math
import tempfile
from pathlib import Path

import numpy as np

from analysis.fea import trust
from analysis.fea.topology import core, model, profile, skin, smooth, solid

ENERGY_TOL = 0.10                    # 格子模型与正式有限元的应变能差
GREY_TOL = core.GREY
VOLUME_TOL = 0.03
DELIVER_TOL = 0.15                   # 新实体的应变能与优化预测之差
THICK_SHARE = 0.80
FORM_TOL = 0.01                      # 倒扣、不对称、截面不一致的上限
FILTER_SHARE = 1.6                   # 过滤长度 ÷ 最小壁厚：支架实测 1.0 倍时最薄处只有要求的 6 成，1.6 倍到 8 成半
ROUND_SHARE = 0.36                   # 凹角抹圆的长度 ÷ 最小壁厚：不抹时最大应力随网格加密一直涨，抹后两层只差 2 %
LIMITS = [
    "拓扑优化的结果是小平面拼成的实体，不能像草图那样改尺寸",
    "找到的是局部最优：离参考下限还差多少写在结果里，不保证没有更好的形状",
    "复核的应力按光滑曲面算（节点挪到了小平面所近似的光滑面上）；实体上小平面之间的折痕、打印的表面粗糙没有计入",
    "优化只管刚度；应力、疲劳、振动要看重新做的有限元，优化时没有当作目标",
]


LIMITS_BY = {
    "facet": LIMITS,
    "surface": ["结果是几百张光滑曲面组成的实体：可以接着切、打孔、倒角，但没有草图尺寸", LIMITS[1], "复核的应力按光滑曲面实体本身算；打印的表面粗糙没有计入", LIMITS[3]],
    "sketch": ["截面用直线和圆弧拟合，与优化出的形状差多少写在核查里；半径、长度是拟合出来的数，没有凑整", LIMITS[1], LIMITS[3]],
}


def validate(spec: dict) -> None:
    from analysis.fea import study as S
    from kb.validation import errors

    errs = errors("fea-topology.schema.json", spec)
    if errs:
        raise model.TopologyInvalid("优化要求不符合格式：" + "；".join(errs[:5]))
    S.validate(spec["study"])
    model.check_study(spec["study"])


def _by_case(study: dict, inner: dict, ccx: str, size: float | None) -> dict:
    """每个工况做一次线性静力（一层网格），返回 {工况: 外力功 N·mm}"""
    from analysis.fea import solve

    body = inner["bodies"][0]
    own = [None] * len(study["supports"]) + [ld.get("case") for ld in study["loads"]]
    out = {}
    for cid in [c["id"] for c in study.get("load_cases") or []] or [None]:
        ld = [x for x, o in zip(body["loads"], own) if x["type"] in model.SUPPORTS or o == cid]
        if all(x["type"] in model.SUPPORTS for x in ld):
            continue
        r = solve.solve_bodies([{**body, "loads": ld}], {**inner, "mesh": {**inner.get("mesh", {}), "size_mm": size}}, ccx)
        out[cid] = float(r[2]["work_nmm"])
    return out


def _match_faces(old: dict, step: str, wanted) -> dict:
    """保留面在新实体上的面号：同类、面积、中心、外包都对得上。一个面被切成几块也认（同一平面 / 圆柱上、面积合计相等）"""
    from analysis.fea import geometry

    new, _info = geometry.faces(step)
    out = {}
    for f in wanted:
        a = old[f]
        tol = 0.02 + 1e-3 * math.sqrt(a["area_mm2"])
        got = [b for b in new if b["kind"] == a["kind"] and abs(b["area_mm2"] / a["area_mm2"] - 1) < 5e-3 and math.dist(b["center"], a["center"]) < tol]
        if not got and a["kind"] in ("plane", "cylinder"):
            lo, hi = np.array(a["bbox"][:3]) - tol, np.array(a["bbox"][3:]) + tol
            same = [b for b in new if b["kind"] == a["kind"] and (np.array(b["bbox"][:3]) >= lo).all() and (np.array(b["bbox"][3:]) <= hi).all()
                    and (abs(abs(np.dot(b.get("normal") or (0, 0, 0), a.get("normal") or (0, 0, 0))) - 1) < 1e-3 if a["kind"] == "plane"
                         else abs((b.get("radius_mm") or 0) - (a.get("radius_mm") or -1)) < 0.01)]
            if same and abs(sum(b["area_mm2"] for b in same) / a["area_mm2"] - 1) < 5e-3:
                got = same
        if not got or (len(got) > 1 and abs(sum(b["area_mm2"] for b in got) / a["area_mm2"] - 1) > 5e-3):
            raise solid.SolidFailed(f"新实体上找不到原来的面 {f}（{a['kind']}，{a['area_mm2']:.1f} mm²）：保留区没有留住它，请把保留厚度加大")
        out[f] = [b["id"] for b in got]
    return out


def new_study(study: dict, step: str, faces: dict, size: float | None = None) -> dict:
    """同样的材料、载荷、约束，换成新实体。size：网格尺寸上限（比小平面粗的网格看不出圆角，收敛核查没有意义）"""
    s = copy.deepcopy(study)
    s["name"] = f"{study['name']}（优化后）"
    s["bodies"][0]["step_path"] = str(step)
    s["bodies"][0].pop("face_signatures", None)
    for x in [*s["supports"], *s["loads"]]:
        x["faces"] = [n for f in x["faces"] for n in faces[f]]
    s.pop("probes", None)
    m = s.get("mesh") or {}
    m.pop("refine_faces", None)
    m.pop("element", None)
    if size:
        m["size_mm"] = round(min(size, m.get("size_mm", size)), 3)
    if (s.get("checks") or {}).get("convergence", True) and size:
        s["checks"] = {**(s.get("checks") or {}), "levels": 4}   # 曲面多、峰值处圆角小：三层常常还没平到位（支架三层估 8.9 %）
    s["mesh"] = m
    if not m:
        s.pop("mesh")
    return s


def _one(M, P, ratio, spec, study, ccx, out, base_work, E, watch) -> dict:
    from analysis.fea import solve

    r = P.optimize(ratio, watch=watch, max_iterations=spec.get("max_iterations"))
    items, res = [], {"volume_ratio": ratio, "iterations": r["iterations"], "greyness": round(r["grey"], 4),
                      "above_bound_ratio": round(r["energy"] / r["bound"] - 1, 4),
                      "strain_energy_nmm": {c["id"] or "all": e / E / 2 for c, e in zip(M["cases"], r["cases"])}}
    items.append(trust.item("黑白", trust.PASS if r["grey"] <= GREY_TOL else trust.UNKNOWN,
                            f"中间密度指标 {r['grey'] * 100:.1f} %（限 {GREY_TOL * 100:.0f} %）", "把最小壁厚调小，或把用料比提高一些再算"))
    rho, thin = solid.drop_thin(M, r["rho"], float(spec["min_size_mm"]))
    rho, piece = solid.largest_piece(M, rho)
    res.update(pieces=piece["pieces"], thin_removed_ratio=round(thin, 4))
    np.savez_compressed(Path(out) / f"density-{round(ratio * 100):02d}.npz", rho=rho.astype(np.float32), size=M["size"], origin=M["origin"])
    if not piece["keep_connected"]:
        items.append(trust.item("连通", trust.FAIL, "受力面和约束面没有连成一块：这个用料比做不出能传力的零件", "把用料比提高，或把最小壁厚调小"))
        return {**res, "trust": {"items": items, "verdict": trust.FAIL}}
    items.append(trust.item("连通", trust.PASS, "受力面与约束面连成一块" + (f"，去掉了 {piece['pieces'] - 1} 个孤岛" if piece["pieces"] > 1 else "")))
    want = ratio * M["volume_mm3"]
    solve.progress("把密度变成光顺的实体")
    p, t, iso, _v, field = solid.shape(M, rho, want, ROUND_SHARE * float(spec["min_size_mm"]), float(spec["min_size_mm"]))
    thick = solid.thickness(M, p, t)
    if math.isfinite(thick):
        res["thinnest_mm"] = round(thick, 2)
    items.append(trust.item("最小壁厚", trust.PASS if thick >= THICK_SHARE * spec["min_size_mm"] else trust.UNKNOWN,
                            f"最薄处约 {thick:.1f} mm（要求 {spec['min_size_mm']:g} mm，限 {THICK_SHARE * 100:.0f} %）；原零件自己的薄壁、保留区不算" if math.isfinite(thick)
                            else "没有新做出来的薄壁", "把最小壁厚调大一些再算"))
    if M["form"].any:
        worst = max(solid.form_violation(M, p, t), key=lambda v: v[1])
        items.append(trust.item("制造约束", trust.PASS if worst[1] <= FORM_TOL else trust.UNKNOWN,
                                f"{worst[0]}占 {worst[1] * 100:.1f} %（限 {FORM_TOL * 100:.0f} %）", "把最小壁厚调小（格子变细）再算"))
        res["form_violation_ratio"] = round(worst[1], 4)
    step = Path(out) / f"optimized-{round(ratio * 100):02d}.step"
    try:
        w = solid.write_step(M, p, t, step)
    except Exception as e:  # noqa: BLE001 — 几何内核的错误五花八门：一律写明原因，不给实体
        items.append(trust.item("体积", trust.FAIL, f"没有做成实体：{e}", "把最小壁厚调大（格子变粗、小平面变少）再算"))
        return {**res, "trust": {"items": items, "verdict": trust.FAIL}}
    smooth.save(step, field)
    res.update(step_path=str(step), volume_mm3=round(w["volume_mm3"], 1), facets=w["facets"], iso=round(iso, 3))
    off = w["volume_mm3"] / want - 1
    good = abs(off) <= VOLUME_TOL and w["solids"] == 1
    items.append(trust.item("体积", trust.PASS if good else trust.FAIL,
                            f"实体体积是原零件的 {w['volume_mm3'] / M['volume_mm3'] * 100:.1f} %（目标 {ratio * 100:.0f} %），共 {w['solids']} 块",
                            "把最小壁厚调小或用料比调高再算"))
    if not good:
        return {**res, "trust": {"items": items, "verdict": trust.FAIL}}
    if spec.get("verify", True) is False:
        items.append(trust.item("复核", trust.UNKNOWN, "没有对新实体重新做有限元", "打开“变回实体后重新做有限元”再算"))
        return {**res, "trust": {"items": items, "verdict": trust.verdict(items)}}
    more: dict = {}
    if spec.get("cad", True):                                     # 细则-F22：先用可以接着改的模型复核；有一项没过，退回小平面实体
        more["cad"], again = _cad(M, field, w["volume_mm3"], spec, out, ratio)
        if again:
            checked = _recheck(M, r, spec, study, ccx, out, base_work, E, ratio, again)
            if checked["trust"]["verdict"] == trust.PASS:
                more["cad"]["adopted"] = True
                more.update(facet_step_path=str(step), step_path=again, volume_mm3=more["cad"]["volume_mm3"], facets=more["cad"]["faces"])
                items += checked["trust"]["items"]
                return {**res, **checked, **more, "trust": {"items": items, "verdict": trust.verdict(items)}}
            bad = next(k for k in checked["trust"]["items"] if k["verdict"] != trust.PASS)
            more["cad"]["reason"] = f"新模型复核没有全过（{bad['name']}：{bad['text']}），改用小平面版"
    checked = _recheck(M, r, spec, study, ccx, out, base_work, E, ratio, str(step))
    items += checked["trust"]["items"]
    return {**res, **checked, **more, "trust": {"items": items, "verdict": trust.verdict(items)}}


def _cad(M: dict, field, facet_mm3: float, spec: dict, out, ratio: float) -> tuple[dict, str | None]:
    """能接着改的模型：等截面 → 草图加拉伸；其余，或草图没做成 → 光滑曲面实体"""
    along = (spec.get("manufacturing") or {}).get("uniform_along")
    if not along:
        return _smooth_solid(M, field, facet_mm3, spec, out, ratio)
    cad, step = _sketch_solid(M, field, facet_mm3, spec, out, ratio, "xyz".index(along))
    if step:
        return cad, step
    other, step = _smooth_solid(M, field, facet_mm3, spec, out, ratio)
    return {**other, "sketch_reason": cad["reason"]}, step


def _sketch_solid(M: dict, field, facet_mm3: float, spec: dict, out, ratio: float, ax: int) -> tuple[dict, str | None]:
    """直线、圆弧组成的截面拉伸成的实体和它的核查"""
    from analysis.fea import geometry, solve

    size = float(spec["min_size_mm"])
    step = Path(out) / f"sketch-{round(ratio * 100):02d}.step"
    solve.progress("把截面还原成直线和圆弧")
    try:
        got = profile.build(M, field, size, ax, step)
    except profile.ProfileFailed as e:
        step.unlink(missing_ok=True)
        return {"kind": "sketch", "adopted": False, "reason": f"截面没有还原成草图（{e}）"}, None
    _f, _i, mesh = geometry.faces(str(step), with_mesh=True)
    p = np.concatenate([np.asarray(x, float) for x, _t in mesh.values()])
    base = np.cumsum([0] + [len(x) for x, _t in mesh.values()])
    t = np.concatenate([np.asarray(q, int).reshape(-1, 3) + b for (_x, q), b in zip(mesh.values(), base)])
    n = sum(len(r) for r in got["sketch"]["rings"])
    items = [trust.item("草图", trust.PASS, f"{len(got['sketch']['rings'])} 圈、{n} 段直线和圆弧，与优化形状最多差 {got['deviation_max_mm']:.2f} mm"),
             *skin.common_checks(M, got["volume_mm3"], (p, t), facet_mm3, size, THICK_SHARE, FORM_TOL)]
    cad = {"kind": "sketch", "adopted": False, "step_path": str(step), "faces": got["facets"], "volume_mm3": round(got["volume_mm3"], 1), "items": items,
           "deviation_max_mm": got["deviation_max_mm"], "sketch": got["sketch"]}
    bad = next((i for i in items if i["verdict"] != trust.PASS), None)
    return ({**cad, "reason": f"草图有一项没过（{bad['name']}：{bad['text']}）"}, None) if bad else (cad, str(step))


def _smooth_solid(M: dict, field, facet_mm3: float, spec: dict, out, ratio: float) -> tuple[dict, str | None]:
    """光滑曲面实体和它自己的核查。返回（写进结果的说明, STEP）；没做成或没过，STEP 为 None，说明里有原因"""
    from analysis.fea import solve

    size = float(spec["min_size_mm"])
    step = Path(out) / f"smooth-{round(ratio * 100):02d}.step"
    solve.progress("把小平面换成光滑曲面")
    try:
        got = skin.build(M, field, size, step, lambda _k: not solve.CANCEL.is_set())
    except skin.SkinFailed as e:
        step.unlink(missing_ok=True)
        return {"kind": "surface", "adopted": False, "reason": f"没有做成光滑曲面（{e}），用小平面版"}, None
    items = skin.checks(M, got, facet_mm3, size, THICK_SHARE, FORM_TOL)
    cad = {"kind": "surface", "adopted": False, "step_path": str(step), "faces": got["facets"], "volume_mm3": round(got["volume_mm3"], 1), "items": items,
           **{k: got[k] for k in ("deviation_99_mm", "deviation_max_mm", "fold_max_deg", "radius_min_mm")}}
    bad = next((i for i in items if i["verdict"] != trust.PASS), None)
    if bad:
        return {**cad, "reason": f"光滑曲面有一项没过（{bad['name']}：{bad['text']}），用小平面版"}, None
    return cad, str(step)


def _recheck(M: dict, r: dict, spec: dict, study: dict, ccx: str, out, base_work: dict, E: float, ratio: float, step: str,
             folder: str | None = None, deliver: bool = True) -> dict:
    """用原来的载荷对实体重新做有限元：刚度兑现、可信度核查。返回要并进结果的各项。deliver：与优化预测比刚度（人改过形状的不比）"""
    from analysis import fea
    from analysis.fea import solve

    res: dict = {}
    items: list[dict] = []
    faces = _match_faces(M["faces"], step, M["keep_faces"])
    solve.progress("对新实体重新做有限元")
    size = max(M["size"]) * 1.3
    again = new_study(study, step, faces, size)
    res["study"] = again
    try:
        work = _by_case(again, _inner(again)[0], ccx, size)
    except solve.Cancelled:
        raise
    except (ValueError, RuntimeError) as e:                       # 新实体划不出网格一类：实体照给，结论不给
        items.append(trust.item("复核", trust.UNKNOWN, f"新实体的有限元没有算成：{str(e)[:200]}", "把最小壁厚改一点（小平面的位置会变）再算"))
        return {**res, "trust": {"items": items, "verdict": trust.verdict(items)}}
    ratio_w = {c["id"]: work[c["id"]] / (e / E) for c, e in zip(M["cases"], r["cases"])}
    worst = max(ratio_w.values(), key=lambda v: abs(v - 1))
    if deliver:
        items.append(trust.item("刚度兑现", trust.PASS if abs(worst - 1) <= DELIVER_TOL else trust.UNKNOWN,
                                f"新实体的应变能是优化预测的 {worst:.2f} 倍（限差 {DELIVER_TOL * 100:.0f} %）", "把最小壁厚调小（格子变细）再算"))
    res["softer_than_original"] = {k or "all": round(work[k] / base_work[k], 3) for k in work}
    vd = Path(out) / (folder or f"verify-{round(ratio * 100):02d}")             # 与“计算并核查”的工作目录同一布局：界面直接接着看云图、出报告
    vd.mkdir(exist_ok=True)
    full = fea.run_study(again, str(vd / "solver"))
    for name, x in (("study", again), ("result", full)):
        (vd / f"{name}.json").write_text(json.dumps(x, ensure_ascii=False) + "\n", encoding="utf-8")
    res["verify_dir"] = str(vd)
    if full["status"] != "ok":
        items.append(trust.item("复核", trust.UNKNOWN, "新实体的有限元没有算成：" + "；".join(full["messages"])[:200], "按提示改好后单独打开新实体再算"))
    else:
        d = full["data"]
        s = next(x for x in d["steps"] if x["type"] == "static")
        res["verify"] = {k: s.get(k) for k in ("vm_max_mpa", "u_max_mm", "safety_factor", "nodes") if s.get(k) is not None}
        bad = [i for i in s["trust"]["items"] if i["verdict"] != trust.PASS]
        items.append(trust.item("复核", s["trust"]["verdict"], "新实体重新做有限元，核查全过" if not bad else "新实体重新做有限元，没过的项：" + "、".join(i["name"] for i in bad),
                                bad[0].get("fix") or "看复核结果里各项的改法" if bad else None))
        res["verify_items"] = s["trust"]["items"]
    return {**res, "trust": {"items": items, "verdict": trust.verdict(items)}}


def _inner(study):
    from analysis.common import materials
    from analysis.fea import study as S

    b = study["bodies"][0]
    m = materials.get(b["material"])
    materials.require(m, ["elastic_modulus_mpa", "poisson_ratio", "density_kg_m3"], "拓扑优化")
    return S._inner(study, {b["id"]: m}), m


def run(spec: dict, ccx: str, out_dir=None, watch=None) -> tuple[dict, list[str]]:
    """返回（结果, 局限说明）。watch(用料比序号, 步, 级, 总级数, 应变能, 密度) 返回 False 就停"""
    from analysis.fea import solve

    validate(spec)
    study = spec["study"]
    out = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="fap-topology-"))
    out.mkdir(parents=True, exist_ok=True)
    inner, mat = _inner(study)
    M = model.build(study, inner, spec, ccx)
    E = float(mat["elastic_modulus_mpa"])
    P = core.Problem(M["n"], M["size"], M["active"], M["keep"], M["fixed"], [(c["weight"], c["f"]) for c in M["cases"]], FILTER_SHARE * float(spec["min_size_mm"]),
                     float(mat["poisson_ratio"]), M["skew"], M["form"] if M["form"].any else None)
    solve.progress("核对格子模型准不准")
    # 格子模型准不准：原零件两边各算一次
    base = _by_case(study, inner, ccx, max(1.5 * max(M["size"]), (M["volume_mm3"] / 5000) ** (1 / 3)))
    _c, _d, each, res = P.energy(M["active"].astype(float), 1.0, 1e-5)
    rel = {c["id"]: e / E / base[c["id"]] - 1 for c, e in zip(M["cases"], each)}
    worst = max(rel.values(), key=abs)
    head = [trust.item("格子模型", trust.PASS if abs(worst) <= ENERGY_TOL and res <= 1e-4 else trust.UNKNOWN,
                       f"原零件用格子算的应变能与正式有限元差 {worst * 100:+.1f} %（限 {ENERGY_TOL * 100:.0f} %）", "把最小壁厚或格子边长调小再算")]
    data = {"kind": "topology", "name": spec["name"], "cells": int(M["active"].sum()), "cell_mm": [round(s, 4) for s in M["size"]], "grid": list(M["n"]),
            "min_size_mm": spec["min_size_mm"], "keep_faces": M["keep_faces"], "keep_ratio": round(float(M["keep"].sum() / M["active"].sum()), 4),
            "original": {"volume_mm3": M["volume_mm3"], "mass_kg": round(M["volume_mm3"] * 1e-9 * float(mat["density_kg_m3"]), 5),
                         "strain_energy_nmm": {k or "all": v / 2 for k, v in base.items()}},
            "cases": [{"id": c["id"], "weight": c["weight"], "resultant_n": [round(v, 6) for v in c["resultant_n"]]} for c in M["cases"]], "designs": []}
    for k, ratio in enumerate(sorted(spec["volume_ratios"], reverse=True)):
        one = _one(M, P, ratio, spec, study, ccx, out, base, E, (lambda *a, k=k: watch(k, *a)) if watch else None)
        one["trust"]["items"] = head + one["trust"]["items"]
        one["trust"]["verdict"] = trust.verdict(one["trust"]["items"])
        if one.get("volume_mm3"):
            one["mass_kg"] = round(one["volume_mm3"] * 1e-9 * float(mat["density_kg_m3"]), 5)
        data["designs"].append(one)
    kinds = {d["cad"]["kind"] if (d.get("cad") or {}).get("adopted") else "facet" for d in data["designs"] if d.get("step_path")} or {"facet"}
    return data, list(dict.fromkeys(x for k in ("facet", "surface", "sketch") if k in kinds for x in LIMITS_BY[k]))
