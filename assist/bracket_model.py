"""电机安装支架设计 → STEP → 回读核对 → 有限元、BOM（ADR-0331）。螺纹孔按底孔直径建，不建螺纹。"""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path

from assist import bracket_design as D
from assist import flange_model as FM
from assist import part_loop as L
from assist.flange_design import tap_drill

ModelError = FM.ModelError


def inner_edges(g: Mapping) -> list[tuple[tuple[float, float, float], tuple[float, float, float]]]:
    """要倒圆的内棱（两端点）：立板与底板；有筋时再加筋与立板、筋与底板各两条"""
    tv, tb, W, tr = g["plate_thickness_mm"], g["base_thickness_mm"], g["width_mm"], g["rib_thickness_mm"]
    y = W / 2 - tr
    out = [((tv, -y, tb), (tv, y, tb))]
    if tr:
        for s in (-1, 1):
            out += [((tv, s * y, tb), (tv, s * y, g["height_mm"])), ((tv, s * y, tb), (g["length_mm"], s * y, tb))]
    return out


def build_step(g: Mapping, path: str | Path) -> str:
    from analysis.fea.geometry import _LOCK, _gmsh

    L_, W, tb, tv, tr, H = (g[k] for k in ("length_mm", "width_mm", "base_thickness_mm", "plate_thickness_mm", "rib_thickness_mm", "height_mm"))
    with _LOCK:
        gm = _gmsh()
        gm.clear()
        gm.model.add("bracket")
        occ = gm.model.occ

        def prism(profile, y0, w):
            """(x, z) 轮廓沿 y 拉伸"""
            pts = [occ.addPoint(x, y0, z) for x, z in profile]
            wire = occ.addCurveLoop([occ.addLine(a, b) for a, b in zip(pts, [*pts[1:], pts[0]], strict=True)])
            return next(t for t in occ.extrude([(2, occ.addPlaneSurface([wire]))], 0, w, 0) if t[0] == 3)
        # 整个轮廓分段一次成形，侧面不留多余的缝
        body = prism([(0, 0), (L_, 0), (L_, tb), (tv, tb), (tv, H), (0, H)], -W / 2, W)
        if tr:
            ribs = [prism(D.rib_profile(g), y0, tr) for y0 in (-W / 2, W / 2 - tr)]
            body = occ.fuse([body], ribs)[0][0]
        occ.synchronize()
        edges = []
        for a, b in inner_edges(g):
            mid = [(p + q) / 2 for p, q in zip(a, b, strict=True)]
            hit = []
            for _, e in gm.model.getEntities(1):
                bb = gm.model.getBoundingBox(1, e)
                c = [(bb[i] + bb[i + 3]) / 2 for i in range(3)]
                size = [bb[i + 3] - bb[i] for i in range(3)]
                if math.dist(c, mid) < 1e-3 and all(abs(s - abs(p - q)) < 1e-3 for s, p, q in zip(size, a, b, strict=True)):
                    hit.append(e)
            if len(hit) != 1:
                gm.clear()
                raise ModelError(f"认不出要倒圆的内棱（找到 {len(hit)} 条）")
            edges += hit
        try:
            body = occ.fillet([body[1]], edges, [g["fillet_mm"]])[0]
        except Exception as ex:
            gm.clear()
            raise ModelError(f"圆角做不出来：{ex}") from ex
        cut = [occ.addCylinder(-1, 0, g["axis_height_mm"], tv + 2, 0, 0, g["pilot_mm"] / 2)]
        cut += [occ.addCylinder(-1, y, z, tv + 2, 0, 0, tap_drill(g["motor"]) / 2) for y, z in D.motor_holes(g)]
        cut += [occ.addCylinder(x, y, -1, 0, 0, tb + 2, g["base"]["hole_d_mm"] / 2) for x, y in D.base_holes(g)]
        out = occ.cut([body], [(3, c) for c in cut])[0]
        occ.synchronize()
        if len(out) != 1:
            gm.clear()
            raise ModelError(f"造型后不是一个实体（{len(out)} 个）")
        gm.write(str(path))
        gm.clear()
    return str(path)


def expected(g: Mapping) -> list[dict]:
    """该量到的孔：轴向、孔心、直径、起止"""
    tv, tb, H = g["plate_thickness_mm"], g["base_thickness_mm"], g["axis_height_mm"]
    rows = [{"what": "止口孔", "axis": 0, "at": (0.0, H), "d": g["pilot_mm"], "span": (0.0, tv)}]
    rows += [{"what": f"电机安装孔 {i}", "axis": 0, "at": p, "d": tap_drill(g["motor"]), "span": (0.0, tv)} for i, p in enumerate(D.motor_holes(g), 1)]
    return rows + [{"what": f"底板孔 {i}", "axis": 2, "at": p, "d": g["base"]["hole_d_mm"], "span": (0.0, tb)} for i, p in enumerate(D.base_holes(g), 1)]


def _holes(faces: list[dict]) -> list[dict]:
    """轴线平行 x 或 z 的圆柱面"""
    out = []
    for f in faces:
        if f["kind"] != "cylinder" or not f.get("axis"):
            continue
        for ax in (0, 2):
            if abs(abs(f["axis"][ax]) - 1) < 1e-4:
                at = tuple(v for i, v in enumerate(f["axis_origin"]) if i != ax)
                out.append({"id": f["id"], "axis": ax, "at": at, "d": 2 * f["radius_mm"], "span": (f["bbox"][ax], f["bbox"][ax + 3])})
    return out


def _match(rows: list[dict], want: Mapping) -> dict | None:
    return next((c for c in rows if c["axis"] == want["axis"] and math.dist(c["at"], want["at"]) <= FM.TOL_XY and abs(c["d"] - want["d"]) <= FM.TOL_D
                 and all(abs(p - q) <= 0.05 for p, q in zip(c["span"], want["span"], strict=True))), None)


def readback(g: Mapping, step: str | Path, material: str) -> dict:
    from analysis.common import materials
    from analysis.fea.geometry import faces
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
    r = g["fillet_mm"]
    odd = [c for c in left if abs(c["d"] - 2 * r) > FM.TOL_D]
    if odd:
        problems.append(f"模型上多出 {len(odd)} 个圆柱面")
    planes = {(i, round(f["bbox"][i], 2)) for f in fs if f["kind"] == "plane" for i in range(3) if f["bbox"][i + 3] - f["bbox"][i] < 1e-3}
    W, tr = g["width_mm"], g["rib_thickness_mm"]
    faces_at = [("底面", 2, 0.0), ("底板上面", 2, g["base_thickness_mm"]), ("顶面", 2, g["height_mm"]), ("立板外侧", 0, 0.0),
                ("电机安装面", 0, g["plate_thickness_mm"]), ("底板外端", 0, g["length_mm"]), ("左侧面", 1, -W / 2), ("右侧面", 1, W / 2)]
    if tr:
        faces_at += [("左筋内侧", 1, -(W / 2 - tr)), ("右筋内侧", 1, W / 2 - tr)]
    for name, i, v in faces_at:
        ok = any(a == i and abs(x - v) <= 0.02 for a, x in planes)
        rows.append({"what": name, "design": {"axis": i, "at": v}, "ok": ok})
        if not ok:
            problems.append(f"{name}：模型上没有位于 {v:g} 的平面")
    base = D.volume_mm3(g)
    top, _ = D.fillet_gain_mm3(g)
    if not base * (1 - 1e-4) <= solid["volume_mm3"] <= (base + top) * (1 + 1e-4):
        problems.append(f"体积：设计 {base:.0f}～{base + top:.0f}（圆角在内），模型 {solid['volume_mm3']:.0f} mm³")
    rho = materials.get(material)["density_kg_m3"]
    return {"overall": "fail" if problems else "pass", "rows": rows, "problems": problems,
            "measurement": {"file": Path(step).name, "sha256": sha256_file(step), "volume_mm3": solid["volume_mm3"], "material": material,
                            "density_kg_m3": rho, "mass_kg": round(solid["volume_mm3"] * rho * 1e-9, 4)}}


def study(g: Mapping, step: str | Path, material: str, ld: Mapping, cond: Mapping) -> dict:
    from analysis.fea.geometry import faces

    rows = _holes(faces(step)[0])

    def walls(prefix):
        out = [_match(rows, w) for w in expected(g) if w["what"].startswith(prefix)]
        if None in out:
            raise ModelError("有限元选不到全部孔壁")
        return sorted(c["id"] for c in out)
    motor = walls("电机安装孔")
    loads = [{"type": "remote_load", "body": "b", "faces": motor, "point_mm": list(p), "force_n": list(f), "vector_nm": [0.0, 0.0, 0.0]}
             for p, f in D.point_forces(ld, g, cond)]
    loads[-1]["vector_nm"] = [ld["torque_nm"], 0.0, 0.0]
    return {"format": "fea-study/1", "name": ld["name"], "bodies": [{"id": "b", "step_path": str(step), "material": material}],
            "supports": [{"type": "fixed", "body": "b", "faces": walls("底板孔")}], "loads": loads, "steps": [{"id": "s1", "type": "static"}],
            "mesh": {"size_mm": FM.MESH_MM, "adaptive": {"target_error_ratio": FM.TARGET_ERROR, "max_rounds": 4}}, "time_limit_s": FM.FEA_TIME_LIMIT_S}


def fea(g: Mapping, cond: Mapping, work: str | Path) -> dict:
    lim = cond.get("max_displacement_mm")

    def displacement(s, ld):
        if not lim:
            return []
        u, name = s.get("u_max_mm"), f"有限元位移（{ld['name']}）"
        if u is None or (s.get("trust") or {}).get("verdict") != "pass":
            return [L.item(name, "unknown", note="有限元没有可信的结果")]
        return [L.item(name, "pass" if u <= lim else "fail", round(u, 4), f"≤ {lim:g} mm", "支架上位移最大的一点")]
    return FM.run_cases(g, cond, work, build_step, lambda g, step, mat, ld: study(g, step, mat, ld, cond), displacement)


def generate(result: Mapping, out_dir: str | Path, get=None, *, drawing_no: str = "AI-BRACKET-1", name: str = "电机安装支架（AI 设计）") -> dict:
    return FM.deliver(result, out_dir, build_step, readback, lambda g, c: [(c["bolts_motor"], g["motor"]["count"]), (c["bolts_base"], 4)],
                      drawing_no=drawing_no, name=name)
