"""减速箱箱体设计 → 箱座、箱盖两个 STEP → 回读核对 → 有限元、BOM（ADR-0335）。螺孔按底孔直径建，不建螺纹。"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path

from assist import flange_model as FM
from assist import gearbox_design as D
from assist import housing_design as H
from assist import part_loop as L
from assist.flange_design import tap_drill

ModelError = FM.ModelError
PARTS = (("base", "箱座"), ("lid", "箱盖"))
MESH_MM, CURVE = (12.0, 8.0), (6, 9)  # 粗、细两套网格：单元尺寸、圆角一整圈的单元数，按同一比例加密
GCI_FACTOR, GCI_ORDER = 3.0, 2.0    # Roache：只有两套网格时的安全系数、理论阶


def _box(occ, x0, x1, y0, y1, z0, z1):
    return (3, occ.addBox(x0, y0, z0, x1 - x0, y1 - y0, z1 - z0))


def _rbox(occ, x, y0, y1, z0, z1, r):
    """四角倒圆的方块，对称于 x = 0"""
    f = occ.addRectangle(-x, y0, z0, 2 * x, y1 - y0, roundedRadius=r)
    return next(t for t in occ.extrude([(2, f)], 0, 0, z1 - z0) if t[0] == 3)


def _concave(gm, vol: int) -> list[int]:
    """内凹的棱：两面不相切，棱外侧（两个外法向的角平分线反向）还在实体里"""
    out = []
    for _, e in gm.model.getEntities(1):
        up, _ = gm.model.getAdjacencies(1, e)
        if len(up) != 2:
            continue
        lo, hi = gm.model.getParametrizationBounds(1, e)
        p = gm.model.getValue(1, e, [(lo[0] + hi[0]) / 2])
        n1, n2 = (gm.model.getNormal(f, gm.model.getParametrization(2, f, p)) for f in up)
        if abs(sum(a * b for a, b in zip(n1, n2, strict=True))) > 0.999:
            continue
        # 凹棱：沿一个面的外法向走一点、再沿另一个面往里退一点，仍在实体里（两个方向都要成立）
        if all(gm.model.isInside(3, vol, [c + 0.02 * a - 0.02 * b for c, a, b in zip(p, m, n, strict=True)]) for m, n in ((n1, n2), (n2, n1))):
            out.append(e)
    return out


def _outside(occ, g: Mapping, part: str) -> tuple[int, int]:
    """外形毛坯：part 为 base、lid 或 both（一体）"""
    xi, X, t, tf, tb, H0 = (g[k] for k in ("inner_half_mm", "half_length_mm", "wall_mm", "flange_thickness_mm", "foot_thickness_mm", "axis_height_mm"))
    (y0, y1), rp, tr = g["inner_y_mm"], g["plate_r_mm"], g["rib_thickness_mm"]
    lo, hi = (0.0 if part != "lid" else H0), (g["height_mm"] if part != "base" else H0)
    first = _rbox(occ, xi + t, y0 - t, y1 + t, lo, hi, g["cavity_r_mm"] + t)
    we, wf = t + g["end_flange_mm"], t + g["foot_end_mm"]
    rest = [_rbox(occ, X, y0 - we, y1 + we, H0 if part == "lid" else H0 - tf, H0 if part == "base" else H0 + tf, rp)]
    if part != "lid":
        rest.append(_rbox(occ, X, y0 - wf, y1 + wf, 0.0, tb, rp))
    for b in g["bores"]:
        for s in (-1, 1):
            rest.append((3, occ.addCylinder(s * (xi + t / 2), b["y"], H0, s * (X - xi - t / 2), 0, 0, b["boss_d"] / 2)))
            if part != "lid":
                rest.append(_box(occ, *sorted((s * (xi + t / 2), s * g["rib_x_mm"])), b["y"] - tr / 2, b["y"] + tr / 2, tb / 2, H0 - b["d"] / 2 - g["boss_wall_mm"] / 2))
    out = occ.fuse([first], rest)[0]
    if part != "both":
        big = 10 * (X + y1 - y0)
        out = occ.cut(out, [_box(occ, -big, big, -big, big, *((H0 - big, H0) if part == "lid" else (H0, H0 + big)))])[0]
    if len(out) != 1:
        raise ModelError("外形不是一个实体")
    return out[0]


def _cavity(gm, occ, g: Mapping, part: str) -> tuple[int, int]:
    """内腔：底（顶）一圈倒圆"""
    (y0, y1), H0, tb, roof, R = g["inner_y_mm"], g["axis_height_mm"], g["foot_thickness_mm"], g["roof_mm"], g["fillet_mm"]
    lo, hi = (H0 - R - 1 if part == "lid" else tb), (H0 + R + 1 if part == "base" else roof)
    c = _rbox(occ, g["inner_half_mm"], y0, y1, lo, hi, g["cavity_r_mm"])
    occ.synchronize()
    levels = [z for z, on in ((tb, part != "lid"), (roof, part != "base")) if on]
    edges = [e for e in _edges_of(gm, c) if any(abs(gm.model.getBoundingBox(1, e)[i] - z) < 1e-3 for z in levels for i in (2,))
             and gm.model.getBoundingBox(1, e)[5] - gm.model.getBoundingBox(1, e)[2] < 1e-3]
    return occ.fillet([c[1]], edges, [R])[0]


def _edges_of(gm, vol) -> list[int]:
    faces = gm.model.getBoundary([vol], combined=False, oriented=False)
    return sorted({abs(e) for f in faces for _, e in gm.model.getBoundary([f], combined=False, oriented=False)})


def build_part(g: Mapping, path: str | Path, part: str, *, half: bool = False, small_holes: bool = True) -> dict:
    """part：base、lid、both；half：只留 x > 0（有限元）；small_holes：合箱螺孔、端盖螺孔。返回 {step, unfilleted_mm3, volume_mm3}"""
    from analysis.fea.geometry import _LOCK, _gmsh

    X, H0, tf, tb, cv = (g[k] for k in ("half_length_mm", "axis_height_mm", "flange_thickness_mm", "foot_thickness_mm", "cover"))
    with _LOCK:
        gm = _gmsh()
        gm.clear()
        gm.model.add("gearbox")
        occ = gm.model.occ
        try:
            body = _outside(occ, g, part)
            occ.synchronize()
            before = occ.getMass(*body)
            body = occ.fillet([body[1]], _concave(gm, body[1]), [g["fillet_mm"]])[0]
            occ.synchronize()
            gain = occ.getMass(*body) - before
            cut = [_cavity(gm, occ, g, part)]
            cut += [(3, occ.addCylinder(-X - 1, b["y"], H0, 2 * X + 2, 0, 0, b["d"] / 2)) for b in g["bores"]]
            if part != "lid":
                cut += [(3, occ.addCylinder(x, y, -1, 0, 0, tb + 2, g["base"]["hole_d_mm"] / 2)) for x, y in D.base_holes(g)]
            if small_holes and part != "both":
                d = g["joint"]["hole_d_mm"] if part == "lid" else tap_drill(g["joint"])
                z = H0 - 1 if part == "lid" else H0 - tf - 1
                cut += [(3, occ.addCylinder(x, y, z, 0, 0, tf + 2, d / 2)) for x, y in D.joint_holes(g)]
                cut += [(3, occ.addCylinder(s * (X + 1), y, z_, -s * (cv["drill_depth_mm"] + 1), 0, 0, tap_drill(cv) / 2))
                        for y, z_ in D.cover_holes(g, part == "lid") for s in (-1, 1)]
            if half:
                cut.append(_box(occ, -2 * X, 0, -1e4, 1e4, -1e4, 1e4))
            out = occ.cut([body], cut)[0]
            occ.synchronize()
            if len(out) != 1:
                raise ModelError(f"造型后不是一个实体（{len(out)} 个）")
            vol = occ.getMass(*out[0])
            gm.write(str(path))
        except ModelError:
            raise
        except Exception as ex:
            raise ModelError(f"造型做不出来：{ex}") from ex
        finally:
            gm.clear()
    return {"step": str(path), "volume_mm3": vol, "fillet_gain_mm3": gain}


def expected(g: Mapping, part: str) -> list[dict]:
    """该量到的孔。轴承孔是半圆，合箱后镗"""
    X, H0, tf, tb, Lb, cv = (g[k] for k in ("half_length_mm", "axis_height_mm", "flange_thickness_mm", "foot_thickness_mm", "boss_length_mm", "cover"))
    lid, rows = part == "lid", []
    ends = ((-X, -X + Lb, "左"), (X - Lb, X, "右"))
    for b, side in zip(g["bores"], ("小齿轮轴", "大齿轮轴"), strict=True):
        rows += [{"what": f"{side}轴承孔（{e}）", "axis": 0, "at": (b["y"], H0), "d": b["d"], "span": (p, q)} for p, q, e in ends]
    dd = cv["drill_depth_mm"]
    for i, p in enumerate(D.cover_holes(g, lid), 1):
        rows += [{"what": f"端盖螺孔 {i}（{e}）", "axis": 0, "at": p, "d": tap_drill(cv), "span": (-X, -X + dd) if e == "左" else (X - dd, X)} for _, _, e in ends]
    j = g["joint"]
    rows += [{"what": f"合箱螺孔 {i}", "axis": 2, "at": p, "d": j["hole_d_mm"] if lid else tap_drill(j), "span": (H0, H0 + tf) if lid else (H0 - tf, H0)}
             for i, p in enumerate(D.joint_holes(g), 1)]
    if not lid:
        rows += [{"what": f"地脚孔 {i}", "axis": 2, "at": p, "d": g["base"]["hole_d_mm"], "span": (0.0, tb)} for i, p in enumerate(D.base_holes(g), 1)]
    return rows


def planes_at(g: Mapping, part: str) -> list[tuple[str, int, float]]:
    xi, X, t, tf, tb, H0 = (g[k] for k in ("inner_half_mm", "half_length_mm", "wall_mm", "flange_thickness_mm", "foot_thickness_mm", "axis_height_mm"))
    y0, y1 = g["inner_y_mm"]
    we, wf = t + g["end_flange_mm"], t + g["foot_end_mm"]
    out = [("接合面", 2, H0), ("凸台左端面", 0, -X), ("凸台右端面", 0, X), ("左内壁", 0, -xi), ("右内壁", 0, xi), ("左外壁", 0, -xi - t), ("右外壁", 0, xi + t),
           ("小齿轮一端内壁", 1, y0), ("大齿轮一端内壁", 1, y1), ("小齿轮一端外壁", 1, y0 - t), ("大齿轮一端外壁", 1, y1 + t),
           ("小齿轮一端凸缘边", 1, y0 - we), ("大齿轮一端凸缘边", 1, y1 + we)]
    if part == "lid":
        return [*out, ("凸缘上面", 2, H0 + tf), ("箱顶内壁", 2, g["roof_mm"]), ("箱顶", 2, g["height_mm"])]
    out += [("底面", 2, 0.0), ("箱底内壁", 2, tb), ("凸缘下面", 2, H0 - tf), ("小齿轮一端底脚边", 1, y0 - wf), ("大齿轮一端底脚边", 1, y1 + wf),
            ("左筋外端", 0, -g["rib_x_mm"]), ("右筋外端", 0, g["rib_x_mm"])]
    return out + [(f"{side}下面的筋（{e}）", 1, b["y"] + s * g["rib_thickness_mm"] / 2)
                  for b, side in zip(g["bores"], ("小齿轮轴", "大齿轮轴"), strict=True) for s, e in ((-1, "左侧面"), (1, "右侧面"))]


def readback(g: Mapping, step: str | Path, material: str, part: str) -> dict:
    from analysis.common import materials
    from analysis.fea.geometry import faces
    from assist.bracket_model import _holes, _match
    from assist.measure import sha256_file

    fs, solid = faces(step)
    left, rows, problems = _holes(fs), [], []
    for w in expected(g, part):
        hit = _match(left, w)
        if hit is None:
            problems.append(f"{w['what']}：模型上找不到 Ø{w['d']:g}")
        left = [c for c in left if not _match([c], w)]       # 半圆孔的面可能被分成两片
        rows.append({"what": w["what"], "design": {k: w[k] for k in ("d", "at", "span")}, "ok": hit is not None})
    for b, side in zip(g["bores"], ("小齿轮轴", "大齿轮轴"), strict=True):
        hit = [c for c in left if c["axis"] == 0 and math.dist(c["at"], (b["y"], g["axis_height_mm"])) <= FM.TOL_XY and abs(c["d"] - b["boss_d"]) <= FM.TOL_D]
        rows.append({"what": f"{side}轴承凸台", "design": {"d": b["boss_d"]}, "ok": len(hit) >= 2})
        if len(hit) < 2:
            problems.append(f"{side}轴承凸台：模型上找不到 Ø{b['boss_d']:g}")
        left = [c for c in left if c not in hit]
    known = [2 * r for r in (g["fillet_mm"], g["cavity_r_mm"], g["cavity_r_mm"] + g["wall_mm"], g["plate_r_mm"])]
    odd = [c for c in left if min(abs(c["d"] - k) for k in known) > FM.TOL_D]
    if odd:
        problems.append(f"模型上多出 {len(odd)} 个圆柱面")
    planes = {(i, round(f["bbox"][i], 2)) for f in fs if f["kind"] == "plane" for i in range(3) if f["bbox"][i + 3] - f["bbox"][i] < 1e-3}
    for name, i, v in planes_at(g, part):
        ok = any(a == i and abs(x - v) <= 0.02 for a, x in planes)
        rows.append({"what": name, "design": {"axis": i, "at": v}, "ok": ok})
        if not ok:
            problems.append(f"{name}：模型上没有位于 {v:g} 的平面")
    k = part == "lid"
    want, gain = D.volumes_mm3(g)[k], D.fillet_gain_mm3(g)[k]
    if not want * (1 - 1e-4) <= solid["volume_mm3"] <= want + 1.5 * gain:
        problems.append(f"体积：设计 {want:.0f}～{want + 1.5 * gain:.0f}（圆角在内），模型 {solid['volume_mm3']:.0f} mm³")
    rho = materials.get(material)["density_kg_m3"]
    return {"part": part, "overall": "fail" if problems else "pass", "rows": rows, "problems": problems,
            "measurement": {"file": Path(step).name, "sha256": sha256_file(step), "volume_mm3": solid["volume_mm3"], "material": material,
                            "density_kg_m3": rho, "mass_kg": round(solid["volume_mm3"] * rho * 1e-9, 4)}}


def probe_points(g: Mapping) -> dict[str, list[tuple[float, float, float]]]:
    """x > 0 那一端两个轴承孔：中间截面上下左右四点（中心位移），里外两端各上下左右四点（孔的倾斜）"""
    xi, X, out = g["inner_half_mm"], g["half_length_mm"], {}
    for k, b in enumerate(g["bores"]):
        for tag, x in (("m", (xi + X) / 2), ("i", xi), ("o", X)):
            r, h = b["d"] / 2, g["axis_height_mm"]
            out[f"{tag}{k}"] = [(x, b["y"], h + r), (x, b["y"], h - r), (x, b["y"] + r, h), (x, b["y"] - r, h)]
    return out


def study(g: Mapping, step: str | Path, material: str, ld: Mapping, size: float, curve: int = 16) -> dict:
    """x > 0 的一半：地脚孔壁固定，剖面加对称支承，轴承力按余弦分布压在轴承孔上"""
    from analysis.fea.geometry import faces
    from assist.bracket_model import _holes

    fs = faces(step)[0]
    holes = _holes(fs)

    def pick(axis, at, d):
        out = sorted(c["id"] for c in holes if c["axis"] == axis and math.dist(c["at"], at) <= FM.TOL_XY and abs(c["d"] - d) <= FM.TOL_D)
        if not out:
            raise ModelError("有限元选不到孔壁")
        return out
    H0 = g["axis_height_mm"]
    feet = sorted(i for x, y in D.base_holes(g) if x > 0 for i in pick(2, (x, y), g["base"]["hole_d_mm"]))
    cut = [f["id"] for f in fs if f["kind"] == "plane" and abs(f["bbox"][0]) < 1e-3 and abs(f["bbox"][3]) < 1e-3]
    if not cut:
        raise ModelError("有限元选不到对称面")
    loads = [{"type": "bearing_load", "body": "b", "faces": pick(0, (y, H0), b["d"]), "force_n": [0.0, fy, fz], "axis": {"origin_mm": [0.0, y, H0], "dir": [1.0, 0.0, 0.0]}}
             for b, (y, fy, fz) in zip(g["bores"], ld["bearings"], strict=True)]
    return {"format": "fea-study/1", "name": ld["name"], "bodies": [{"id": "b", "step_path": str(step), "material": material}],
            "supports": [{"type": "fixed", "body": "b", "faces": feet}, {"type": "symmetry", "body": "b", "faces": cut}], "loads": loads,
            "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": size, "curvature_elements": curve}, "checks": {"convergence": False},
            "probes": [{"id": f"{k}{i}", "point_mm": list(p)} for k, pts in probe_points(g).items() for i, p in enumerate(pts)], "time_limit_s": FM.FEA_TIME_LIMIT_S}


def movement(g: Mapping, s: Mapping, size: float) -> dict | None:
    """两轴中心距的变化 mm、轴承孔两端的倾斜 mm/mm（取两孔中大的）"""
    us: dict[str, list] = {}
    for p in s.get("probes") or []:
        if p.get("u_mm") is not None and p.get("distance_mm", 1e9) <= size:
            us.setdefault(str(p["id"])[:2], []).append(p["u_mm"])
    if any(len(us.get(f"{t}{k}", [])) != 4 for t in "mio" for k in (0, 1)):
        return None
    mean = {k: [sum(u[i] for u in v) / 4 for i in range(3)] for k, v in us.items()}
    a = g["center_distance_mm"]
    change = math.hypot(a + mean["m1"][1] - mean["m0"][1], mean["m1"][2] - mean["m0"][2]) - a
    tilt = max(math.dist(mean[f"o{k}"][1:], mean[f"i{k}"][1:]) for k in (0, 1)) / g["boss_length_mm"]
    return {"center_change_mm": change, "tilt": tilt}


def error_margin(coarse: float, fine: float, ratio: float) -> float:
    """两套网格的差 → 离散误差的保守估计（Roache 的网格收敛指数）"""
    return GCI_FACTOR * abs(fine - coarse) / (ratio ** GCI_ORDER - 1)


def judge(g: Mapping, cond: Mapping, ld: Mapping, runs: list[Mapping]) -> tuple[list[dict], dict]:
    """粗、细两次结果 → 结论。最大应力加上离散误差再比；疲劳按对称循环"""
    name, out = f"有限元强度（{ld['name']}）", {"load": ld["name"]}
    steps = []
    for res in runs:
        if res.get("status") != "ok":
            return [L.item(name, "unknown", note="没算成：" + "；".join(res.get("messages") or []))], out
        s = res["data"]["steps"][0]
        bad = [f"{i['name']}：{i['text']}" for i in (s.get("trust") or {}).get("items", []) if i.get("verdict") != "pass" and i["name"] != "网格收敛"]
        if bad or s.get("vm_max_mpa") is None:
            return [L.item(name, "unknown", note="可信度核查没过：" + "；".join(bad))], out
        steps.append(s)
    al = H.allowable(cond["material"], D.wall_mm(g))
    if al["static_mpa"] is None:
        return [L.item(name, "unknown", note=al["note"])], out
    v0, v1 = (s["vm_max_mpa"] for s in steps)
    err = error_margin(v0, v1, MESH_MM[0] / MESH_MM[1])
    limit, what = (al["fatigue_mpa"], "拉压疲劳极限") if ld["alternating"] else (al["static_mpa"], "抗拉强度")
    sf, S = limit / (v1 + err), cond["required_safety"]
    items = [L.item(name, "pass" if sf >= S else "fail", H._down(sf), S,
                    f"最大当量应力 {v1:.1f} MPa，加网格误差 {err:.1f} MPa，对{what}（按对称循环，偏保守）；{al['note']}" if ld["alternating"]
                    else f"最大当量应力 {v1:.1f} MPa，加网格误差 {err:.1f} MPa，对{what}；{al['note']}")]
    mv = [movement(g, s, h) for s, h in zip(steps, MESH_MM, strict=True)]
    lim = cond.get("max_center_change_mm")
    out.update(vm_mpa=[v0, v1], vm_error_mpa=round(err, 3), vm_max_at=steps[1].get("vm_max_at"), u_max_mm=steps[1].get("u_max_mm"), balance=steps[1].get("balance"),
               movement=mv[1], nodes=[s.get("nodes") for s in steps])
    if lim:
        item = f"中心距变化（{ld['name']}）"
        if None in mv:
            items.append(L.item(item, "unknown", note="有限元没有读到轴承孔的位移"))
        else:
            c = [abs(m["center_change_mm"]) for m in mv]
            worst = c[1] + error_margin(c[0], c[1], MESH_MM[0] / MESH_MM[1])
            items.append(L.item(item, "pass" if worst <= lim else "fail", round(worst, 5), f"≤ {lim:g} mm",
                                f"含网格误差；轴承孔两端倾斜 {mv[1]['tilt'] * 1000:.3f} mm/m；不算轴、轴承的变形"))
    return items, out


def fea(g: Mapping, cond: Mapping, work: str | Path) -> dict:
    import analysis

    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    items, runs = [], []
    try:
        step = build_part(g, work / "fea-half.step", "both", half=True)["step"]
        for ld in D.cases(cond):
            res = [analysis.run("fea", study(g, step, cond["material"], ld, h, n)) for h, n in zip(MESH_MM, CURVE, strict=True)]
            got, run = judge(g, cond, ld, res)
            items += got
            runs.append(run)
    except (ModelError, RuntimeError, ValueError) as ex:
        items.append(L.item("有限元强度", "unknown", note=f"建不成算例：{ex}"))
    return {"items": items, "overall": L.overall(items), "runs": runs, "mesh_mm": list(MESH_MM)}


def generate(result: Mapping, out_dir: str | Path, get=None, *, drawing_no: str = "AI-GEARBOX", name: str = "减速箱箱体（AI 设计）") -> dict:
    """采用的方案 → base.step、lid.step、readback.json、bom.json；返回摘要"""
    if result.get("status") not in FM.STATES:
        raise ModelError(f"设计没有通过（{result.get('status')}），不生成模型")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    g, cond, parts, rbs = FM.chosen(result)["geometry"], result["conditions"], [], []
    for i, (part, what) in enumerate(PARTS, 1):
        build_part(g, out_dir / f"{part}.step", part)
        rb = readback(g, out_dir / f"{part}.step", cond["material"], part)
        rbs.append(rb)
        m = rb["measurement"]
        parts.append({"part": part, "name": what, "drawing_no": f"{drawing_no}-{i}", "step": f"{part}.step", "mass_kg": m["mass_kg"], "volume_mm3": m["volume_mm3"]})
    (out_dir / "readback.json").write_text(json.dumps(rbs, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    problems = [f"{p['name']}：{x}" for p, rb in zip(parts, rbs, strict=True) for x in rb["problems"]]
    out = {"readback": "fail" if problems else "pass", "problems": problems, "step": "base.step", "parts": parts, "readback_rows": sum(len(rb["rows"]) for rb in rbs),
           "mass_kg": round(sum(p["mass_kg"] for p in parts), 4), "volume_mm3": sum(p["volume_mm3"] for p in parts), "delivered": not problems}
    if out["delivered"]:
        rows = [{"item": i, "kind": "custom_part", "drawing_no": p["drawing_no"], "name": f"{p['name']}（AI 设计）", "qty": 1, "material": cond["material"],
                 "mass_kg": p["mass_kg"], "mass_source": "回读模型的体积 × 材料密度"} for i, p in enumerate(parts, 1)]
        for spec, n, what in ((cond["bolts_joint"], 2 * len(g["joint"]["y_mm"]), "合箱"), (cond["bolts_base"], 4, "地脚")):
            rows.append({"item": len(rows) + 1, "kind": "fastener", "name": f"ISO 4762 {spec['size']} {spec['property_class']}（{what}）", "qty": n})
        out["bom"] = rows
        (out_dir / "bom.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return out
