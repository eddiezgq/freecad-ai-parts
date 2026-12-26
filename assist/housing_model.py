"""轴承座设计 → STEP → 回读核对 → 有限元、BOM（ADR-0332）。端盖螺孔按底孔直径建（平底），不建螺纹。"""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path

from assist import flange_model as FM
from assist import housing_design as D
from assist import part_loop as L
from assist.flange_design import tap_drill

ModelError = FM.ModelError
P3 = tuple[float, float, float]


def inner_edges(g: Mapping) -> list[tuple[P3, P3]]:
    """要倒圆的铸造内棱（两端点）：立座根部；有筋时再加筋的两侧。

    筋顶与立座的钝角不倒圆：那里应力低，和两条竖棱的圆角汇在一点，Windows 上的问渠 CAD 改尺寸后会算出无效实体（2026-12-25）"""
    r, tb, Lx, tr, w, top = (g["barrel_diameter_mm"] / 2, g["base_thickness_mm"], g["length_mm"], g["rib_thickness_mm"], g["width_mm"] / 2, g["rib_top_mm"])
    out: list[tuple[P3, P3]] = []
    x0, x1 = Lx / 2 - tr / 2, Lx / 2 + tr / 2
    for s in (-1, 1):
        if not tr:
            out.append(((0.0, s * r, tb), (Lx, s * r, tb)))
            continue
        out += [((0.0, s * r, tb), (x0, s * r, tb)), ((x1, s * r, tb), (Lx, s * r, tb))]
        for x in (x0, x1):
            out += [((x, s * r, tb), (x, s * w, tb)), ((x, s * r, tb), (x, s * r, top))]
    return out


def _find(gm, wanted) -> list[int]:
    edges = []
    boxes = {e: gm.model.getBoundingBox(1, e) for _, e in gm.model.getEntities(1)}
    for a, b in wanted:
        lo, hi = [min(p, q) for p, q in zip(a, b, strict=True)], [max(p, q) for p, q in zip(a, b, strict=True)]
        hit = [e for e, bb in boxes.items() if all(abs(u - v) < 1e-3 for u, v in zip(bb, [*lo, *hi], strict=True))]
        if len(hit) != 1:
            raise ModelError(f"认不出要倒圆的内棱（找到 {len(hit)} 条）")
        edges += hit
    return edges


def build_step(g: Mapping, path: str | Path) -> str:
    from analysis.fea.geometry import _LOCK, _gmsh

    Lx, W, tb, Do, tr, H = (g[k] for k in ("length_mm", "width_mm", "base_thickness_mm", "barrel_diameter_mm", "rib_thickness_mm", "axis_height_mm"))
    r, cv = Do / 2, g["cover"]
    with _LOCK:
        gm = _gmsh()
        gm.clear()
        gm.model.add("housing")
        occ = gm.model.occ
        try:
            pt = lambda y, z, x=0.0: occ.addPoint(x, y, z)
            ps = [pt(-W / 2, 0), pt(W / 2, 0), pt(W / 2, tb), pt(r, tb), pt(r, H), pt(0, H + r), pt(-r, H), pt(-r, tb), pt(-W / 2, tb)]
            c = pt(0, H)
            lines = [occ.addLine(ps[i], ps[i + 1]) for i in range(4)]
            lines += [occ.addCircleArc(ps[4], c, ps[5]), occ.addCircleArc(ps[5], c, ps[6])]
            lines += [occ.addLine(ps[6], ps[7]), occ.addLine(ps[7], ps[8]), occ.addLine(ps[8], ps[0])]
            body = next(t for t in occ.extrude([(2, occ.addPlaneSurface([occ.addCurveLoop(lines)]))], Lx, 0, 0) if t[0] == 3)
            if tr:
                ribs = []
                for s in (-1, 1):
                    q = [pt(s * y, z, Lx / 2 - tr / 2) for y, z in D.rib_profile(g)]
                    loop = occ.addCurveLoop([occ.addLine(a, b) for a, b in zip(q, [*q[1:], q[0]], strict=True)])
                    ribs.append(next(t for t in occ.extrude([(2, occ.addPlaneSurface([loop]))], tr, 0, 0) if t[0] == 3))
                body = occ.fuse([body], ribs)[0][0]
            occ.synchronize()
            body = occ.fillet([body[1]], _find(gm, inner_edges(g)), [g["fillet_mm"]])[0]
            seat = (3, occ.addCylinder(-1, 0, H, g["bore_depth_mm"] + 1, 0, 0, g["bore_d_mm"] / 2))
            if g["bore_fillet_mm"]:                          # 孔底圆角：先倒在“刀具”上再切
                occ.synchronize()
                x, R = g["bore_depth_mm"], g["bore_d_mm"] / 2
                seat = occ.fillet([seat[1]], _find(gm, [((x, -R, H - R), (x, R, H + R))]), [g["bore_fillet_mm"]])[0]
            cut = [seat, (3, occ.addCylinder(-1, 0, H, Lx + 2, 0, 0, g["shoulder_d_mm"] / 2))]
            cut += [(3, occ.addCylinder(-1, y, z, cv["drill_depth_mm"] + 1, 0, 0, tap_drill(cv) / 2)) for y, z in D.cover_holes(g)]
            cut += [(3, occ.addCylinder(x, y, -1, 0, 0, tb + 2, g["base"]["hole_d_mm"] / 2)) for x, y in D.base_holes(g)]
            out = occ.cut([body], cut)[0]
            occ.synchronize()
            if len(out) != 1:
                raise ModelError(f"造型后不是一个实体（{len(out)} 个）")
            gm.write(str(path))
        except ModelError:
            raise
        except Exception as ex:
            raise ModelError(f"造型做不出来：{ex}") from ex
        finally:
            gm.clear()
    return str(path)


def expected(g: Mapping) -> list[dict]:
    """该量到的孔：轴向、孔心、直径、起止"""
    H, Lx, cv = g["axis_height_mm"], g["length_mm"], g["cover"]
    rows = [{"what": "轴承孔", "axis": 0, "at": (0.0, H), "d": g["bore_d_mm"], "span": (0.0, g["bore_depth_mm"] - g["bore_fillet_mm"])},
            {"what": "挡肩孔", "axis": 0, "at": (0.0, H), "d": g["shoulder_d_mm"], "span": (g["bore_depth_mm"], Lx)}]
    rows += [{"what": f"端盖螺孔 {i}", "axis": 0, "at": p, "d": tap_drill(cv), "span": (0.0, cv["drill_depth_mm"])} for i, p in enumerate(D.cover_holes(g), 1)]
    return rows + [{"what": f"底脚孔 {i}", "axis": 2, "at": p, "d": g["base"]["hole_d_mm"], "span": (0.0, g["base_thickness_mm"])} for i, p in enumerate(D.base_holes(g), 1)]


def readback(g: Mapping, step: str | Path, material: str) -> dict:
    from analysis.common import materials
    from analysis.fea.geometry import faces
    from assist.bracket_model import _holes, _match
    from assist.measure import sha256_file

    fs, solid = faces(step)
    left, rows, problems = _holes(fs), [], []
    for w in expected(g):
        hit = _match(left, w)
        if hit is None:
            problems.append(f"{w['what']}：模型上找不到 Ø{w['d']:g}")
        else:
            left.remove(hit)
        rows.append({"what": w["what"], "design": {k: w[k] for k in ("d", "at", "span")}, "ok": hit is not None})
    Do, H, Lx, W, tr = g["barrel_diameter_mm"], g["axis_height_mm"], g["length_mm"], g["width_mm"], g["rib_thickness_mm"]
    barrel = [c for c in left if c["axis"] == 0 and math.dist(c["at"], (0.0, H)) <= FM.TOL_XY and abs(c["d"] - Do) <= FM.TOL_D]
    rows.append({"what": "孔筒外圆", "design": {"d": Do, "at": (0.0, H)}, "ok": bool(barrel)})
    if not barrel:
        problems.append(f"孔筒外圆：模型上找不到 Ø{Do:g}")
    odd = [c for c in left if c not in barrel and abs(c["d"] - 2 * g["fillet_mm"]) > FM.TOL_D]
    if odd:
        problems.append(f"模型上多出 {len(odd)} 个圆柱面")
    planes = {(i, round(f["bbox"][i], 2)) for f in fs if f["kind"] == "plane" for i in range(3) if f["bbox"][i + 3] - f["bbox"][i] < 1e-3}
    at = [("底面", 2, 0.0), ("底脚上面", 2, g["base_thickness_mm"]), ("装端盖的端面", 0, 0.0), ("里端面", 0, Lx), ("挡肩面", 0, g["bore_depth_mm"]),
          ("底脚左侧", 1, -W / 2), ("底脚右侧", 1, W / 2), ("立座左侧", 1, -Do / 2), ("立座右侧", 1, Do / 2)]
    if tr:
        at += [("筋前面", 0, Lx / 2 - tr / 2), ("筋后面", 0, Lx / 2 + tr / 2)]
    for name, i, v in at:
        ok = any(a == i and abs(x - v) <= 0.02 for a, x in planes)
        rows.append({"what": name, "design": {"axis": i, "at": v}, "ok": ok})
        if not ok:
            problems.append(f"{name}：模型上没有位于 {v:g} 的平面")
    base, (top, _) = D.volume_mm3(g), D.fillet_gain_mm3(g)
    if not base * (1 - 1e-4) <= solid["volume_mm3"] <= (base + top) * (1 + 1e-4):
        problems.append(f"体积：设计 {base:.0f}～{base + top:.0f}（圆角在内），模型 {solid['volume_mm3']:.0f} mm³")
    rho = materials.get(material)["density_kg_m3"]
    return {"overall": "fail" if problems else "pass", "rows": rows, "problems": problems,
            "measurement": {"file": Path(step).name, "sha256": sha256_file(step), "volume_mm3": solid["volume_mm3"], "material": material,
                            "density_kg_m3": rho, "mass_kg": round(solid["volume_mm3"] * rho * 1e-9, 4)}}


def seat_points(g: Mapping) -> list[P3]:
    """轴承中间截面上孔壁的上、下、左、右四点"""
    x, H, r = g["bearing_x_mm"], g["axis_height_mm"], g["bore_d_mm"] / 2
    return [(x, 0.0, H + r), (x, 0.0, H - r), (x, r, H), (x, -r, H)]


def study(g: Mapping, step: str | Path, material: str, ld: Mapping) -> dict:
    from analysis.fea.geometry import faces
    from assist.bracket_model import _holes, _match

    fs = faces(step)[0]
    rows = _holes(fs)

    def walls(prefix):
        out = [_match(rows, w) for w in expected(g) if w["what"].startswith(prefix)]
        if None in out:
            raise ModelError("有限元选不到全部孔壁")
        return sorted(c["id"] for c in out)
    bore, H = walls("轴承孔"), g["axis_height_mm"]
    fx, fy, fz = D.force(ld)
    loads = []
    if fy or fz:
        loads.append({"type": "bearing_load", "body": "b", "faces": bore, "force_n": [0.0, fy, fz], "axis": {"origin_mm": [0.0, 0.0, H], "dir": [1.0, 0.0, 0.0]}})
    if fx:                                                   # 轴向力压在挡肩上
        ring = [f["id"] for f in fs if f["kind"] == "plane" and f["bbox"][3] - f["bbox"][0] < 1e-3 and abs(f["bbox"][0] - g["bore_depth_mm"]) < 0.01]
        if len(ring) != 1:
            raise ModelError("有限元选不到挡肩面")
        loads.append({"type": "force", "body": "b", "faces": ring, "vector_n": [fx, 0.0, 0.0]})
    return {"format": "fea-study/1", "name": ld["name"], "bodies": [{"id": "b", "step_path": str(step), "material": material}],
            "supports": [{"type": "fixed", "body": "b", "faces": walls("底脚孔")}], "loads": loads, "steps": [{"id": "s1", "type": "static"}],
            "probes": [{"id": f"seat{i}", "point_mm": list(p)} for i, p in enumerate(seat_points(g), 1)],
            "mesh": {"size_mm": FM.MESH_MM, "adaptive": {"target_error_ratio": FM.TARGET_ERROR, "max_rounds": 4}}, "time_limit_s": FM.FEA_TIME_LIMIT_S}


def center_shift(s: Mapping) -> float | None:
    """轴承中心的位移：四个探针的平均"""
    us = [p["u_mm"] for p in s.get("probes") or [] if str(p.get("id", "")).startswith("seat") and p["distance_mm"] <= FM.MESH_MM]
    return math.sqrt(sum((sum(u[i] for u in us) / 4) ** 2 for i in range(3))) if len(us) == 4 else None


def fea(g: Mapping, cond: Mapping, work: str | Path) -> dict:
    lim = cond.get("max_displacement_mm")

    def displacement(s, ld):
        if not lim:
            return []
        u, name = center_shift(s), f"轴承中心位移（{ld['name']}）"
        if u is None or (s.get("trust") or {}).get("verdict") != "pass":
            return [L.item(name, "unknown", note="有限元没有可信的结果")]
        return [L.item(name, "pass" if u <= lim else "fail", round(u, 5), f"≤ {lim:g} mm", "只算轴承座自己的变形，不算轴承和试验台")]
    return FM.run_cases(g, cond, work, build_step, study, displacement, D.allowable(cond["material"], D.wall_mm(g)))


def generate(result: Mapping, out_dir: str | Path, get=None, *, drawing_no: str = "AI-HOUSING-1", name: str = "轴承座（AI 设计）") -> dict:
    return FM.deliver(result, out_dir, build_step, readback, lambda g, c: [(c["bolts_base"], 2 * g["holes_per_side"])],
                      drawing_no=drawing_no, name=name)
