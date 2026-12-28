"""AI 设计的轴承座放进 FreeCAD（ADR-0334）：尺寸表驱动的 PartDesign 零件、三视图。由 ai_part_doc.place 调用。"""

from __future__ import annotations

import math

import FreeCAD

from assist import flange_model as FM
from assist import housing_design as D
from assist.flange_design import tap_drill
from assist.i18n import tr as T
from assist.shaft_tolerance import it_um
from freecad_addon.fc import ai_bracket_doc as K
from freecad_addon.fc import ai_design_doc as A
from freecad_addon.fc import ai_part_doc as P

V = FreeCAD.Vector
DrawingError = A.DrawingError


def build_body(doc, g: dict, label: str):
    from assist.housing_model import inner_edges

    cv, two, tr = g["cover"], g["holes_per_side"] == 2, g["rib_thickness_mm"]
    s = K.Sizes(doc, T(f"{label} 尺寸表"))
    rows = [("Width", "底脚宽", g["width_mm"]), ("Length", "长度", g["length_mm"]), ("BaseThk", "底脚厚", g["base_thickness_mm"]),
            ("BarrelD", "孔筒外径", g["barrel_diameter_mm"]), ("AxisHeight", "轴线高", g["axis_height_mm"]), ("InnerR", "内角圆角", g["fillet_mm"]),
            ("BoreD", "轴承孔径", g["bore_d_mm"]), ("BoreDepth", "轴承孔深", g["bore_depth_mm"]), ("BoreR", "孔底圆角", g["bore_fillet_mm"]),
            ("ShoulderD", "挡肩孔径", g["shoulder_d_mm"]), ("CoverPCD", "端盖螺孔分布圆", cv["pcd_mm"]), ("CoverTap", "端盖螺孔底孔径", tap_drill(cv)),
            ("CoverDepth", "端盖螺孔光孔深", cv["drill_depth_mm"]), ("HoleD", "底脚孔径", g["base"]["hole_d_mm"]), ("HolePitchY", "底脚孔左右间距", g["hole_pitch_y_mm"])]
    if two:
        rows += [("HolePitchX", "底脚孔前后间距", g["hole_pitch_x_mm"]), ("HoleXa", "底脚孔 x（近）", "=(Length - HolePitchX) / 2"), ("HoleXb", "底脚孔 x（远）", "=(Length + HolePitchX) / 2")]
    else:
        rows.append(("HoleXa", "底脚孔 x", g["hole_x_mm"][0]))
    if tr:
        rows += [("RibThk", "筋厚", tr), ("RibLand", "筋的平头", g["rib_land_mm"]), ("RibTop", "筋顶高", f"=BaseThk + {D.RIB_HEIGHT:g} * (AxisHeight - BaseThk)")]
    for alias, name, value in rows:
        s.add(alias, T(name), value)
    doc.recompute()
    body = doc.addObject("PartDesign::Body", "AiHousing")
    body.Label = label
    sk = K.Sketch(body, s, "YZ_Plane", T("底脚和立座 草图"))
    sk.polygon([("-(Width / 2)", "0"), ("Width / 2", "0"), ("Width / 2", "BaseThk"), ("BarrelD / 2", "BaseThk"), ("BarrelD / 2", "AxisHeight"),
                ("-(BarrelD / 2)", "AxisHeight"), ("-(BarrelD / 2)", "BaseThk"), ("-(Width / 2)", "BaseThk")])
    K.pad(body, sk, s, T("底脚和立座"), "Length")
    sk = K.Sketch(body, s, "YZ_Plane", T("孔筒 草图"))
    sk.circle("0", "AxisHeight", "BarrelD")
    K.pad(body, sk, s, T("孔筒"), "Length")
    doc.recompute()
    # 轴承孔趁形体简单时先切：放在筋和铸造圆角后面，Windows 上的问渠 CAD 认不出孔底的整圆（2026-12-25 服务器实测）
    sk = K.Sketch(body, s, "YZ_Plane", T("轴承孔 草图"))
    sk.circle("0", "AxisHeight", "BoreD")
    bore = K.through(body, sk, s, T("轴承孔"), "BoreDepth")
    doc.recompute()
    if g["bore_fillet_mm"]:
        K.settle(doc, body)
        K.fillet(body, bore, [], "BoreR", s, T("孔底圆角"), circles=[((g["bore_depth_mm"], 0.0, g["axis_height_mm"]), g["bore_d_mm"] / 2)])
    sk = K.Sketch(body, s, "YZ_Plane", T("挡肩孔 草图"))
    sk.circle("0", "AxisHeight", "ShoulderD")
    tip = K.through(body, sk, s, T("挡肩孔"), "Length")
    if tr:
        sk = K.Sketch(body, s, "YZ_Plane", T("筋 草图"), offset="(Length - RibThk) / 2")
        sk.polygon([("BarrelD / 2", "BaseThk"), ("Width / 2", "BaseThk"), ("Width / 2", "BaseThk + RibLand"), ("BarrelD / 2", "RibTop")])
        rib = K.pad(body, sk, s, T("筋"), "RibThk")
        doc.recompute()
        tip = body.newObject("PartDesign::Mirrored", "Mirrored")
        tip.Originals, tip.Label = [rib], T("另一侧的筋")
        tip.MirrorPlane = (next(o for o in body.Origin.OriginFeatures if o.Role == "XZ_Plane"), [""])
        body.Tip = tip
    doc.recompute()
    K.settle(doc, body)
    K.fillet(body, tip, inner_edges(g), "InnerR", s, T("内角圆角"))
    sk = K.Sketch(body, s, "YZ_Plane", T(f"端盖螺孔 {cv['size']} 草图"))
    for i in range(cv["count"]):
        deg = (cv["offset_deg"] + 360 * i / cv["count"]) % 360
        c, sn = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        ref = math.degrees(math.acos(min(1.0, abs(c))))
        x = "0" if abs(c) < 1e-9 else f"{'-' if c < 0 else ''}(CoverPCD / 2 * cos({ref:.10g} deg))"
        y = "AxisHeight" if abs(sn) < 1e-9 else f"AxisHeight {'-' if sn < 0 else '+'} CoverPCD / 2 * sin({ref:.10g} deg)"
        sk.circle(x, y, "CoverTap")
    K.through(body, sk, s, T(f"端盖螺孔 {cv['size']}（螺纹底孔）"), "CoverDepth")
    sk = K.Sketch(body, s, "XY_Plane", T("底脚孔 草图"))
    for x in ("HoleXa", "HoleXb") if two else ("HoleXa",):
        for y in ("-(HolePitchY / 2)", "HolePitchY / 2"):
            sk.circle(x, y, "HoleD")
    K.through(body, sk, s, T("底脚孔"), "BaseThk")
    doc.recompute()
    bad = [o.Label for o in body.Group if "Invalid" in o.State]
    if bad or not body.Shape.Solids:
        raise DrawingError(T(f"三维特征算不出来：{'、'.join(bad)}"))
    return body


def plan(result: dict) -> dict:
    g, c = FM.chosen(result)["geometry"], result["conditions"]
    b, d = g["base"], g["bore_d_mm"]
    pb = (b["hole_d_mm"] - float(b["size"][1:])) / 2
    it3, it4 = it_um(d, 3), it_um(d, 4)
    marks = [f"轴承孔 Ø{d:g} H7：外圈不转、载荷方向不随外圈转（NTN 2203E 表 7.2、Coolen，两家一致）",
             f"底脚孔位置度 ⌀{pb:g}：{b['size']} 螺钉配 Ø{b['hole_d_mm']:g} 通孔（ISO 273 中等系列），间隙的一半给本件",
             f"挡肩孔 Ø{g['shoulder_d_mm']:g}、孔底圆角 R{g['bore_fillet_mm']:g}：轴承 {c['bearing']['model']} 样本的安装尺寸"]
    if it3 and it4:
        marks.append(f"轴承孔圆柱度 {it4 / 2000:g}（IT4/2）、挡肩跳动 {it3 / 1000:g}（IT3）、Ra {D.RA_BORE_UM:g}：NSK E1103c Part A 表 13.1，取较严的一头")
    todo = ["轴承孔轴线对底面的平行度、轴线高的公差：看整机要求，没有依据，请人定",
            "端盖止口与轴承孔的配合、止口长度：看端盖", "底脚螺钉长度：试验台或机架的螺纹深度不是本零件的数据", "拔模斜度、加工余量、铸件尺寸公差等级：和铸造厂定"]
    if result.get("status") != "pass":
        todo.insert(0, "有限元校核没有得出结论，出图前要人确认强度")
    return {"pos_base": pb, "cylindricity": it4 / 2000 if it4 else None, "runout": it3 / 1000 if it3 else None, "marks": marks, "todo": todo,
            "surface_todo": ["底面的平面度和粗糙度：没有依据，请人定（摩擦系数是按原话给的）"]}


def drawing(doc, body, result: dict, pl: dict, *, name: str, drawing_no: str, mass_kg: float | None):
    from wenquest import partdraw

    wq = A._wenquest()
    g, material = FM.chosen(result)["geometry"], result["conditions"]["material"]
    Lx, W, tb, Do, tr, H, top = (g[k] for k in ("length_mm", "width_mm", "base_thickness_mm", "barrel_diameter_mm", "rib_thickness_mm", "axis_height_mm", "height_mm"))
    cv, depth, dsh, dbo = g["cover"], g["bore_depth_mm"], g["shoulder_d_mm"], g["bore_d_mm"]
    page, tpl = P.new_page(doc, wq, name)
    scale = next((s for s in (1.0, 0.5, 0.2) if (top + W) * s <= 165), 0.1)
    k = scale
    xm, ym = 95.0, 285.0 - 38.0 - top * k / 2                        # 主视图中心；端面视图在右、俯视图在下（第一角）
    xs, yt = xm + Lx * k / 2 + 62 + W * k / 2, ym - top * k / 2 - 44 - W * k / 2
    sec, _cut = partdraw.full_section(page, body, V(0, 0, 0), V(0, -1, 0), V(1, 0, 0), xm, ym, k)
    end = partdraw.plain_view(page, body, V(-1, 0, 0), V(0, -1, 0), xs, ym, k, "AiPartEnd")
    plan_v = partdraw.plain_view(page, body, V(0, 0, 1), V(1, 0, 0), xm, yt, k, "AiPartTop")
    doc.recompute()
    for v in (sec, end, plan_v):
        A._wait(v)
    ch = [V(0, y, z) for y, z in D.cover_holes(g)]
    bh = [V(x, y, tb) for x, y in D.base_holes(g)]
    axis = V(0, 0, H)
    partdraw.mark_points(end, [axis])
    partdraw.mark_points(plan_v, bh)
    doc.recompute()
    d = P.Dims(doc, page)
    ms = d.map(sec, lambda x, z: (x - Lx / 2, z - top / 2))
    ed = d.map(end, lambda y, z: (-y, z - top / 2))
    tp = d.map(plan_v, lambda x, y: (x - Lx / 2, y))
    left, bottom, ws = -Lx * k / 2, -top * k / 2, W * k / 2
    d.dim(sec, "DistanceX", ms(0, 0), ms(Lx, 0), Lx, T(f"长度 {Lx:g}"), 0, bottom - 22)
    d.dim(sec, "DistanceX", ms(0, H + dbo / 2), ms(depth, H + dsh / 2), depth, T(f"轴承孔深 {depth:g}"), left + depth * k / 2, -bottom + 10)
    d.dim(sec, "DistanceY", ms(Lx, H - dsh / 2), ms(Lx, H + dsh / 2), dsh, T(f"挡肩孔 Ø{dsh:g}"), -left + 14, bottom + H * k, "⌀%.4w")
    d.dim(end, "DistanceX", ed(W / 2, 0), ed(-W / 2, 0), W, T(f"底脚宽 {W:g}"), 0, bottom - 14)
    d.dim(end, "DistanceY", ed(-W / 2, 0), ed(0, H), H, T(f"轴线高 {H:g}"), ws + 14, bottom + H * k / 2)
    d.dim(end, "DistanceY", ed(W / 2, 0), ed(W / 2, tb), tb, T(f"底脚厚 {tb:g}"), -ws - 12, bottom + (tb * k / 2 if tb * k > 8 else tb * k + 8))
    d.dim(end, "DistanceX", ed(Do / 2, H), ed(-Do / 2, H), Do, T(f"孔筒外径 Ø{Do:g}"), 0, -bottom + 12, "⌀%.4w")
    d.circle(end, dbo, (0.0, H - top / 2), T(f"轴承孔 Ø{dbo:g}"), "⌀%.4w", -Do * k / 2 - 24, bottom + H * k + 4, fit=D.FIT)
    hy, hz = max(D.cover_holes(g), key=lambda p: (round(p[1], 6), -p[0]))
    d.circle(end, tap_drill(cv), (-hy, hz - top / 2), T(f"端盖螺孔 {cv['size']} 底孔 Ø{tap_drill(cv):g}"),
             f"{cv['count']}× {cv['size']} ↧{cv['thread_depth_mm']:g} (⌀%.4w ↧{cv['drill_depth_mm']:.4g})", ws + 22, -bottom + 8)
    partdraw.pitch_circle3d(end, axis, cv["pcd_mm"])
    doc.recompute()
    taken = [cv["offset_deg"] + 360 * i / cv["count"] for i in range(cv["count"])]
    deg = math.radians(partdraw.free_angle(-18.0, taken, 6))       # 数字放在立座右边的空处
    far = Do * k / 2 + 14
    d.circle(end, cv["pcd_mm"], (0.0, H - top / 2), T(f"分布圆 Ø{cv['pcd_mm']:g}"), "⌀%.4w", far * math.cos(deg), bottom + H * k + far * math.sin(deg))
    xh, py, hd = g["hole_x_mm"], g["hole_pitch_y_mm"], g["base"]["hole_d_mm"]
    x1, x2 = xh[0], xh[-1]
    d.dim(plan_v, "DistanceX", tp(0, -W / 2), tp(x1, -py / 2), x1, T(f"底脚孔到端面 {x1:g}"), left + x1 * k / 2, -ws - 9)
    if x2 > x1:
        d.dim(plan_v, "DistanceX", tp(x1, -py / 2), tp(x2, -py / 2), x2 - x1, T(f"底脚孔前后孔距 {x2 - x1:g}"), left + (x1 + x2) / 2 * k,
              -ws - (9 if min(x1, x2 - x1) * k > 16 else 18))
    d.dim(plan_v, "DistanceY", tp(x2, -py / 2), tp(x2, py / 2), py, T(f"底脚孔左右间距 {py:g}"), -left + 14, 0)
    d.circle(plan_v, hd, (x2 - Lx / 2, py / 2), T(f"底脚孔 Ø{hd:g}"), f"{2 * g['holes_per_side']}× ⌀%.4w THRU", -left + 32, ws + 6)
    if tr:
        xa, xb = (Lx - tr) / 2, (Lx + tr) / 2
        d.dim(plan_v, "DistanceX", tp(xa, W / 2), tp(xb, W / 2), tr, T(f"筋厚 {tr:g}"), 0, ws + 9)
    doc.recompute()
    checks = d.check()
    for p in ch:
        partdraw.center_cross(end, p, cv["thread_d_mm"] / 2 + 1)
    partdraw.thread_circles(end, ch, cv["thread_d_mm"])
    partdraw.center_cross(end, axis, Do / 2)
    for p in bh:
        partdraw.center_cross(plan_v, p, hd / 2 + 1)
    partdraw.dash_dot(sec, V(0, 0, H), V(Lx, 0, H))
    bot = P._edge(sec, P.line_at(ms.xy(0, 0), ms.xy(Lx, 0)))
    low = P._edge(sec, lambda e: abs(e.Vertexes[0].Point.y - ms.xy(0, H - dbo / 2)[1]) < 2e-3 and abs(e.Vertexes[-1].Point.y - ms.xy(0, H - dbo / 2)[1]) < 2e-3
                  and not hasattr(e.Curve, "Radius") and e.Length > 1)
    up = P._edge(sec, lambda e: abs(e.Vertexes[0].Point.y - ms.xy(0, H + dbo / 2)[1]) < 2e-3 and abs(e.Vertexes[-1].Point.y - ms.xy(0, H + dbo / 2)[1]) < 2e-3
                 and not hasattr(e.Curve, "Radius") and e.Length > 1)
    shoulder = P._edge(sec, lambda e: P.line_on_x(ms.xy(depth, 0)[0], min_len=0.3)(e) and e.Vertexes[0].Point.y > ms.xy(0, H)[1])
    if bot:
        wq.gdt.add_datum(sec, bot, "A")
    if low and up and pl["cylindricity"]:
        wq.gdt.add_datum(sec, low, "B", toward=(0.0, 1.0))
        wq.gdt.add_tolerance(sec, up, "cylindricity", f"{pl['cylindricity']:g}", offset=(depth * k / 2 + 12, 10.0))
        ra = wq.roughness.add(sec, low, f"{D.RA_BORE_UM:g}")
        wq.roughness.layout(ra, sec, low, f"{D.RA_BORE_UM:g}", (-depth * k / 2 - 16, 4.0))      # 引到零件左边外面，不压剖面线
        if shoulder:
            tol = wq.gdt.add_tolerance(sec, shoulder, "circular_runout", f"{pl['runout']:g}", datums=["B"])
            at = max((0.06, 0.94), key=lambda a: wq.gdt._edge_point(sec, shoulder, a)[0].y)
            q = wq.gdt._edge_point(sec, shoulder, at)[0]
            wq.gdt.layout_tolerance(tol, sec, shoulder, ["circular_runout", f"{pl['runout']:g}", False, "", ["B"]],
                                    (-left + 8 - q.x * k, -bottom + 6 - q.y * k), at=at)      # 框格放在右上角，不压 Ø 挡肩孔的尺寸
    wq.gdt.add_tolerance(plan_v, P._circle_edge(plan_v, hd / 2, x1 - Lx / 2, py / 2), "position", f"{pl['pos_base']:g}", diameter=True, datums=["A"],
                         offset=(x1 * k + 10, 6.0))
    texts = [T(f"未注铸造圆角 R{g['fillet_mm']:g}"), T(f"轴承孔底圆角 R{g['bore_fillet_mm']:g}"), T("铸件不得有气孔、砂眼、裂纹")]
    if tr:                                                   # 交点藏在两侧圆角之间，图上没有点可标
        texts.insert(0, T(f"筋：外端平头高 {g['rib_land_mm']:g}，斜面与立座的理论交点高 {g['rib_top_mm']:g}"))
    P.finish_page(doc, wq, page, tpl, body, pl, texts, name=name, drawing_no=drawing_no, material=material, mass_kg=mass_kg)
    P.fill_tolerances(wq, page, pl)
    return page, checks
