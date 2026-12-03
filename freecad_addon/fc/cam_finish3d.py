"""问渠CAM 三维精加工（ADR-0168，对标清单 B5–B8）：FreeCAD 里把零件三角化，交给 analysis.cam.finish3d 出刀路，
再拼成中间格式动作。第 2 步先接陡缓分区（steep_shallow）。

程序坐标：XY 与零件相同，Z0 在零件顶面（同 cam_fc）。刀轴竖直（三轴）。
"""

from __future__ import annotations

from analysis.cam import finish3d as F3

KINDS = ("steep_shallow",)
TITLES = {"steep_shallow": "陡缓分区精加工"}


class Finish3dError(ValueError):
    pass


def moves(shape, spec: dict, *, top: float, stock_hi_z: float) -> tuple[list[dict], dict]:
    """陡缓分区精加工 → (动作表, 摘要 {"levels", "steep", "shallow", "stepover"})。出刀路后逐点查过切，有就报错不出程序。

    spec 里可选：tolerance_mm（公差，缺省 0.01）、cusp_mm（残留高度，缺省 0.005）、step_over_mm（行距，填了就不按残留高度算）、
    step_down_fixed_mm（固定层深，不填按残留高度）、threshold_deg（分界角，缺省 45）、overlap_mm（重叠距离，缺省 = 行距）、
    wall_clearance_mm（离陡壁距离，缺省 0）、angle_deg（平行角度，缺省沿零件长边）、allow_side / allow_floor（径向 / 轴向余量，缺省 0）、
    safe_mm（安全距离，缺省 5）。"""
    from . import cam_rough3d

    t = spec["tool"]
    try:
        ts = cam_rough3d.tool_spec(t)
    except cam_rough3d.Rough3dError as e:
        raise Finish3dError(str(e).replace("三维开粗", "三维精加工")) from e
    tol = float(spec.get("tolerance_mm", 0.01))
    radial = float(spec.get("allow_side", 0.0))
    axial = float(spec.get("allow_floor", radial))
    c = F3.Cutter.from_spec(ts, radial=radial)
    tri = cam_rough3d.triangles(shape, top, max(tol / 2, 0.002))
    mesh = F3.Mesh(tri)
    lo, hi = mesh.bounds()
    floor = float(lo[2])
    so = spec.get("step_over_mm")
    if so is None and c.rc <= 0:
        so = 0.5 * float(t["diameter_mm"])           # 平底刀没有残留高度可算：缺省半个刀径
    try:
        res = F3.steep_shallow(mesh, c, lo[:2], hi[:2], tol=tol, cusp=float(spec.get("cusp_mm", 0.005)),
                               stepover=None if so is None else float(so), stepdown=spec.get("step_down_fixed_mm"),
                               threshold_deg=float(spec.get("threshold_deg", 45.0)), overlap=spec.get("overlap_mm"),
                               wall_clearance=float(spec.get("wall_clearance_mm", 0.0)), angle_deg=spec.get("angle_deg"),
                               floor=floor)
    except ValueError as e:
        raise Finish3dError(str(e)) from e
    so = res["stepover"]
    off = axial                                        # 放大的刀（加径向余量）刀尖比真刀尖低 radial；真刀尖按轴向余量抬：刀位 + axial
    raw = F3.order_paths(res["steep"]) + list(res["shallow"])
    safe = float(stock_hi_z) + float(spec.get("safe_mm", 5.0))
    f = float(spec["feed_mm_min"])
    fp = float(spec.get("plunge_mm_min", f / 3))
    title = spec.get("title", TITLES[spec["type"]])
    mv = F3.path_moves(mesh, c, raw, safe=safe - off, f=f, f_plunge=fp, link_max=2 * so, lead_r=so,
                       floor=floor, comment=f"{title} 行距 {so:.3f}")
    bad = F3.moves_check(mesh, c, mv, tol, floor=floor)
    if bad:
        raise Finish3dError(f"{title}刀路自查有过切，不出程序：" + "；".join(bad))
    for m in mv:
        if "z" in m:
            m["z"] = float(m["z"]) + off
    return mv, {"levels": len(res["levels"]), "steep": len(res["steep"]), "shallow": len(res["shallow"]), "stepover": so}
