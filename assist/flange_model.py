"""法兰盘设计 → STEP → 回读核对 → 有限元、BOM（ADR-0330）。纯计算与本机几何内核、求解器：不联网、不调用 AI。

螺纹孔按底孔直径建（公称 − 螺距），不建螺纹。
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path

from assist import flange_design as D
from assist import part_loop as L

TOL_D, TOL_XY = 0.01, 0.01
VOL_REL = 1e-3
FEA_TIME_LIMIT_S = 900
STATES = ("pass", "unconfirmed")


class ModelError(RuntimeError):
    pass


def build_step(g: Mapping, path: str | Path) -> str:
    from analysis.fea.geometry import _LOCK, _gmsh

    a, b, t, h = g["a"], g["b"], g["thickness_mm"], g["boss_height_mm"]
    total = t + h
    with _LOCK:
        gm = _gmsh()
        gm.clear()
        gm.model.add("flange")
        occ = gm.model.occ
        body = [(3, occ.addCylinder(0, 0, h, 0, 0, t, g["diameter_mm"] / 2))]
        if h > 0:
            body = occ.fuse(body, [(3, occ.addCylinder(0, 0, 0, 0, 0, h, g["boss_diameter_mm"] / 2))])[0]
        if g["root_fillet_mm"] > 0:
            occ.synchronize()
            R, edges = g["boss_diameter_mm"] / 2, []
            for _, e in gm.model.getEntities(1):
                bb = gm.model.getBoundingBox(1, e)
                if abs(bb[2] - h) < 1e-5 and abs(bb[5] - h) < 1e-5 and abs((bb[3] - bb[0]) / 2 - R) < 1e-5:
                    edges.append(e)
            body = occ.fillet([body[0][1]], edges, [g["root_fillet_mm"]])
        cut = []
        if g["bore_mm"] > 0:
            cut.append(occ.addCylinder(0, 0, -1, 0, 0, total + 2, g["bore_mm"] / 2))
        for x, y in D.centers(a):
            cut.append(occ.addCylinder(x, y, -1, 0, 0, total + 2, a["hole_d_mm"] / 2))
            cut.append(occ.addCylinder(x, y, total - a["cb_depth_mm"], 0, 0, a["cb_depth_mm"] + 1, a["cb_d_mm"] / 2))
        for x, y in D.centers(b):
            cut.append(occ.addCylinder(x, y, -1, 0, 0, total + 2, D.tap_drill(b) / 2))
        out = occ.cut(body, [(3, c) for c in cut])[0]
        occ.synchronize()
        if len(out) != 1:
            gm.clear()
            raise ModelError(f"造型后不是一个实体（{len(out)} 个）")
        gm.write(str(path))
        gm.clear()
    return str(path)


def _cylinders(faces: list[dict]) -> list[dict]:
    """轴线平行 z 的圆柱面：{x, y, d, z0, z1, id}"""
    out = []
    for f in faces:
        if f["kind"] == "cylinder" and f.get("axis") and abs(abs(f["axis"][2]) - 1) < 1e-4:
            out.append({"id": f["id"], "x": f["axis_origin"][0], "y": f["axis_origin"][1], "d": 2 * f["radius_mm"], "z0": f["bbox"][2], "z1": f["bbox"][5]})
    return out


def expected(g: Mapping) -> list[tuple[str, float, float, float, float, float]]:
    """该量到的圆柱面：(名称, x, y, 直径, z0, z1)"""
    a, b, t, h = g["a"], g["b"], g["thickness_mm"], g["boss_height_mm"]
    total, deep = t + h, t + h - a["cb_depth_mm"]
    rows = [("外圆", 0.0, 0.0, g["diameter_mm"], h, total)]
    if h > 0:
        rows.append(("凸台", 0.0, 0.0, g["boss_diameter_mm"], 0.0, h - g["root_fillet_mm"]))
    if g["bore_mm"] > 0:
        rows.append(("中心孔", 0.0, 0.0, g["bore_mm"], 0.0, total))
    for i, (x, y) in enumerate(D.centers(a), 1):
        rows += [(f"A 面通孔 {i}", x, y, a["hole_d_mm"], 0.0, deep), (f"沉孔 {i}", x, y, a["cb_d_mm"], deep, total)]
    z = h if b["pcd_mm"] > g["boss_diameter_mm"] else 0.0
    return rows + [(f"B 面螺纹底孔 {i}", x, y, D.tap_drill(b), z, total) for i, (x, y) in enumerate(D.centers(b), 1)]


def readback(g: Mapping, step: str | Path, material: str) -> dict:
    from analysis.common import materials
    from analysis.fea.geometry import faces
    from assist.measure import sha256_file

    fs, solid = faces(step)
    left, rows, problems = _cylinders(fs), [], []
    for name, x, y, d, z0, z1 in expected(g):
        hit = next((c for c in left if math.hypot(c["x"] - x, c["y"] - y) <= TOL_XY and abs(c["d"] - d) <= TOL_D
                    and abs(c["z0"] - z0) <= 0.05 and abs(c["z1"] - z1) <= 0.05), None)
        if hit is None:
            problems.append(f"{name}：模型上找不到 Ø{d:g}、位置 ({x:.2f}, {y:.2f})、z {z0:g}～{z1:g}")
        else:
            left.remove(hit)
        rows.append({"what": name, "design": {"d": d, "x": round(x, 4), "y": round(y, 4), "z0": z0, "z1": z1}, "ok": hit is not None})
    if left:
        problems.append(f"模型上多出 {len(left)} 个圆柱面")
    want = D.volume_mm3(g)
    if abs(solid["volume_mm3"] - want) > VOL_REL * want:
        problems.append(f"体积：设计 {want:.0f}，模型 {solid['volume_mm3']:.0f} mm³")
    rho = materials.get(material)["density_kg_m3"]
    return {"overall": "fail" if problems else "pass", "rows": rows, "problems": problems,
            "measurement": {"file": Path(step).name, "sha256": sha256_file(step), "volume_mm3": solid["volume_mm3"], "material": material,
                            "density_kg_m3": rho, "mass_kg": round(solid["volume_mm3"] * rho * 1e-9, 4)}}


MESH_MM = 4.0                       # 起始网格；之后按误差自动加密
TARGET_ERROR = 0.10                 # 总误差（能量范数）目标；最大应力另有“最后两轮相差 ≤ 5%”的核查


def study(g: Mapping, step: str | Path, material: str, ld: Mapping) -> dict:
    from analysis.fea.geometry import faces

    fs = _cylinders(faces(step)[0])

    def walls(centers, d):
        out = [c["id"] for c in fs if abs(c["d"] - d) <= TOL_D and any(math.hypot(c["x"] - x, c["y"] - y) <= TOL_XY for x, y in centers)]
        if len(out) < len(centers):
            raise ModelError("有限元选不到全部孔壁")
        return sorted(out)
    return {"format": "fea-study/1", "name": ld["name"], "bodies": [{"id": "b", "step_path": str(step), "material": material}],
            "supports": [{"type": "fixed", "body": "b", "faces": walls(D.centers(g["a"]), g["a"]["hole_d_mm"])}],
            "loads": [{"type": "remote_load", "body": "b", "faces": walls(D.centers(g["b"]), D.tap_drill(g["b"])),
                       "point_mm": [0.0, 0.0, ld["radial_offset_mm"]], "force_n": [ld["radial_force_n"], 0.0, ld["axial_force_n"]],
                       "vector_nm": [0.0, 0.0, ld["torque_nm"]]}],
            "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": MESH_MM, "adaptive": {"target_error_ratio": TARGET_ERROR, "max_rounds": 4}},
            "time_limit_s": FEA_TIME_LIMIT_S}


def judge(res: Mapping, material: str, ld: Mapping, required: float, limits: Mapping | None = None) -> dict:
    """一个工况的有限元 → 一项结论。静载看屈服（脆性材料看抗拉）；反复作用的另看疲劳极限。

    limits：灰铸铁按壁厚折减（ADR-0334）的 {scale, fatigue_mpa, note}；缺省用材料库的数"""
    from analysis.common import materials

    name = f"有限元强度（{ld['name']}）"
    if res.get("status") != "ok":
        return L.item(name, "unknown", note="没算成：" + "；".join(res.get("messages") or []))
    s = res["data"]["steps"][0]
    tr, sf, vm = (s.get("trust") or {}), s.get("safety_factor"), s.get("vm_max_mpa")
    if tr.get("verdict") != "pass" or sf is None or vm is None:
        bad = [f"{i['name']}：{i['text']}" for i in tr.get("items", []) if i.get("verdict") != "pass"]
        return L.item(name, "unknown", note="可信度核查没过：" + ("；".join(bad) or str(s.get("safety_factor_withheld") or "")))
    if limits is not None:
        if limits.get("scale") is None:
            return L.item(name, "unknown", note=str(limits.get("note") or ""))
        sf *= limits["scale"]
    digits = 1 if vm < 10 else 0
    note = f"最大当量应力 {vm:.{digits}f} MPa，对静强度 {sf:.2f}"
    worst = sf
    if ld["alternating"] and limits is not None:
        worst = min(sf, limits["fatigue_mpa"] / vm)
        note += f"、对拉压疲劳极限 {limits['fatigue_mpa'] / vm:.2f}（按对称循环，偏保守）；{limits['note']}"
    elif ld["alternating"]:
        se = materials.get(material).get("fatigue_limit_bending_mpa")
        if se is None:
            return L.item(name, "unknown", round(sf, 2), required, note + f"；材料 {material} 没有疲劳极限，反复作用的载荷判不了")
        worst = min(sf, se / vm)
        note += f"、对弯曲疲劳极限 {se / vm:.2f}（按对称循环，偏保守）"
    return L.item(name, "pass" if worst >= required else "fail", round(worst, 2), required, note)


def run_cases(g: Mapping, cond: Mapping, work: str | Path, build, study_of, extra=None, limits=None) -> dict:
    """逐个工况做有限元；extra(步骤结果, 工况) → 另加的校核项。各种零件共用"""
    import analysis

    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    items, runs = [], []
    try:
        step = build(g, work / "fea-part.step")
        for ld in cond["loads"]:
            res = analysis.run("fea", study_of(g, step, cond["material"], ld))
            items.append(judge(res, cond["material"], ld, cond["required_safety"], limits))
            s = ((res.get("data") or {}).get("steps") or [{}])[0]
            if extra is not None:
                items += extra(s, ld)
            runs.append({"load": ld["name"], "vm_max_mpa": s.get("vm_max_mpa"), "vm_max_at": s.get("vm_max_at"), "u_max_mm": s.get("u_max_mm"),
                         "trust": (s.get("trust") or {}).get("verdict"), "balance": s.get("balance")})
    except (ModelError, RuntimeError, ValueError) as ex:
        items.append(L.item("有限元强度", "unknown", note=f"建不成算例：{ex}"))
    return {"items": items, "overall": L.overall(items), "runs": runs, "mesh_mm": MESH_MM}


def fea(g: Mapping, cond: Mapping, work: str | Path) -> dict:
    return run_cases(g, cond, work, build_step, study)


def chosen(result: Mapping) -> dict:
    return result["rounds"][result["chosen_round"] - 1]


def bom_rows(result: Mapping, rb: Mapping, screws: list[tuple[Mapping, int]], *, drawing_no: str, name: str) -> list[dict]:
    """零件一行；各组螺钉一行（长度没定：对面零件的螺纹深度、板厚都不是本零件的数据）"""
    m = rb["measurement"]
    rows = [{"item": 1, "kind": "custom_part", "drawing_no": drawing_no, "name": name, "qty": 1, "material": m["material"], "mass_kg": m["mass_kg"],
             "mass_source": "回读模型的体积 × 材料密度"}]
    for spec, count in screws:
        rows.append({"item": len(rows) + 1, "kind": "fastener", "name": f"ISO 4762 {spec['size']} {spec['property_class']}", "qty": count})
    return rows


def deliver(result: Mapping, out_dir: str | Path, build, readback_of, screws_of, *, drawing_no: str, name: str) -> dict:
    """采用的方案 → out_dir 下 part.step、readback.json、bom.json；返回摘要。各种零件共用"""
    if result.get("status") not in STATES:
        raise ModelError(f"设计没有通过（{result.get('status')}），不生成模型")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    g = chosen(result)["geometry"]
    build(g, out_dir / "part.step")
    rb = readback_of(g, out_dir / "part.step", result["conditions"]["material"])
    (out_dir / "readback.json").write_text(json.dumps(rb, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    out = {"readback": rb["overall"], "problems": rb["problems"], "step": "part.step", "readback_rows": len(rb["rows"]),
           "mass_kg": rb["measurement"]["mass_kg"], "volume_mm3": rb["measurement"]["volume_mm3"], "delivered": rb["overall"] == "pass"}
    if out["delivered"]:
        out["bom"] = bom_rows(result, rb, screws_of(g, result["conditions"]), drawing_no=drawing_no, name=name)
        (out_dir / "bom.json").write_text(json.dumps(out["bom"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return out


def generate(result: Mapping, out_dir: str | Path, get=None, *, drawing_no: str = "AI-FLANGE-1", name: str = "连接法兰（AI 设计）") -> dict:
    return deliver(result, out_dir, build_step, readback, lambda g, c: [(c["bolts_a"], g["a"]["count"]), (c["bolts_b"], g["b"]["count"])],
                   drawing_no=drawing_no, name=name)
