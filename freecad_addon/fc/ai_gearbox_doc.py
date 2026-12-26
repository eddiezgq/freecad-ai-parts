"""AI 设计的减速箱箱体放进 FreeCAD（ADR-0335）：箱座、箱盖两个尺寸表驱动的 PartDesign 零件，各一张工程图。由 ai_part_doc.place 调用。

两个零件用同一张尺寸表：改中心距、壁厚，两件一起变。"""

from __future__ import annotations

import math

import FreeCAD

from assist import flange_model as FM
from assist import gearbox_design as D
from assist.flange_design import tap_drill
from assist.gearbox_model import PARTS
from assist.i18n import tr as T
from assist.shaft_tolerance import it_um
from freecad_addon.fc import ai_bracket_doc as K
from freecad_addon.fc import ai_design_doc as A
from freecad_addon.fc import ai_part_doc as P

V = FreeCAD.Vector
DrawingError = A.DrawingError
SIDES = ("小齿轮轴", "大齿轮轴")


def size_table(doc, g: dict, label: str) -> K.Sizes:
    s, cv, j, b = K.Sizes(doc, T(f"{label} 尺寸表")), g["cover"], g["joint"], g["base"]
    y0, y1 = g["inner_y_mm"]
    rows = [("CenterDist", "中心距", g["center_distance_mm"]), ("AxisHeight", "轴线高", g["axis_height_mm"]), ("WallThk", "箱壁厚", g["wall_mm"]),
            ("InnerHalf", "内腔半宽", g["inner_half_mm"]), ("InnerLeft", "内腔到小齿轮轴线", -y0), ("InnerRight", "内腔到大齿轮轴线", round(y1 - g["center_distance_mm"], 6)),
            ("RoofHeight", "内腔顶到轴线", round(g["roof_mm"] - g["axis_height_mm"], 6)), ("FlangeThk", "凸缘厚", g["flange_thickness_mm"]), ("FootThk", "底脚板厚", g["foot_thickness_mm"]),
            ("SideOut", "轴承一侧伸出", g["side_flange_mm"]), ("FlangeOut", "两端凸缘伸出", g["end_flange_mm"]), ("FootOut", "两端底脚伸出", g["foot_end_mm"]),
            ("BossWall", "轴承孔壁厚", g["boss_wall_mm"]), ("RibThk", "筋厚", g["rib_thickness_mm"]), ("RibInset", "筋端缩进", D.RIB_INSET_MM), ("InnerR", "内角圆角", g["fillet_mm"]),
            ("CavityR", "内腔竖棱圆角", g["cavity_r_mm"]), ("PlateR", "凸缘和底脚四角圆角", g["plate_r_mm"]),
            ("BoreDa", "小齿轮轴轴承孔径", g["bores"][0]["d"]), ("BoreDb", "大齿轮轴轴承孔径", g["bores"][1]["d"]),
            ("HalfLen", "凸台端面到中间面", "=InnerHalf + WallThk + SideOut"), ("OutHalf", "箱壁外面到中间面", "=InnerHalf + WallThk"),
            ("MidWall", "箱壁中间面", "=InnerHalf + WallThk / 2"), ("CavityY", "内腔大端", "=CenterDist + InnerRight"),
            ("BossDa", "小齿轮轴凸台直径", "=BoreDa + 2 * BossWall"), ("BossDb", "大齿轮轴凸台直径", "=BoreDb + 2 * BossWall"),
            ("CoverPCDa", "小齿轮轴端盖螺孔分布圆", "=BoreDa + BossWall"), ("CoverPCDb", "大齿轮轴端盖螺孔分布圆", "=BoreDb + BossWall"),
            ("CoverTap", "端盖螺孔底孔径", tap_drill(cv)), ("CoverDepth", "端盖螺孔光孔深", cv["drill_depth_mm"]),
            ("JointX", "合箱螺孔到中间面", j["x_mm"]), ("JointTap", "合箱螺孔底孔径", tap_drill(j)), ("JointHole", "合箱通孔径", j["hole_d_mm"]),
            ("BaseX", "地脚孔到中间面", b["x_mm"]), ("BaseLeft", "地脚孔到小齿轮轴线", -b["y_mm"][0]), ("BaseRight", "地脚孔到大齿轮轴线", round(b["y_mm"][1] - g["center_distance_mm"], 6)),
            ("BaseHole", "地脚孔径", b["hole_d_mm"])]
    a = g["center_distance_mm"]
    rows += [(f"JointY{chr(97 + i)}", f"合箱螺孔 {i + 1} 到小齿轮轴线", abs(y) if y < 0 else y if y < a else f"=CenterDist + {y - a:.10g}") for i, y in enumerate(j["y_mm"])]
    for alias, name, value in rows:
        s.add(alias, T(name), value)
    doc.recompute()
    return s


def concave_edges(shape, tol: float = 0.02) -> list[str]:
    """内凹、不相切的棱（铸造内角）：做法同 assist.gearbox_model._concave"""
    import Part

    out = []
    for i, e in enumerate(shape.Edges, 1):
        fs = shape.ancestorsOfType(e, Part.Face)
        if len(fs) != 2:
            continue
        p = e.valueAt((e.FirstParameter + e.LastParameter) / 2)
        n1, n2 = (f.normalAt(*f.Surface.parameter(p)) for f in fs)
        if abs(n1.dot(n2)) > 0.999:
            continue
        if all(shape.isInside(p + (m - n) * tol, 1e-6, False) for m, n in ((n1, n2), (n2, n1))):
            out.append(f"Edge{i}")
    return out


def _trial(doc, g, s):
    """临时：几种造型次序在 Windows 上哪种合格"""
    for mode in ("bossfirst", "norefine", "trim", "circle", "trim+circle"):
        for lid in (False, True):
            body = doc.addObject("PartDesign::Body", "T")
            trim, circ = "trim" in mode, "circle" in mode
            X = "HalfLen + 5" if trim else "HalfLen"
            made = []

            def plate(z, x, y0, y1, r, length, sharp=False):
                sk = K.Sketch(body, s, "XY_Plane", "t", offset=z)
                if sharp:
                    sk.polygon([(f"-({x})", y0), (x, y0), (x, y1), (f"-({x})", y1)])
                else:
                    sk.rounded(x, y0, y1, r)
                made.append(K.pad(body, sk, s, "t", length))

            def bosses():
                sk = K.Sketch(body, s, "YZ_Plane", "t", offset=f"-({X})")
                for y, d in (("0", "BossDa"), ("CenterDist", "BossDb")):
                    if circ:
                        sk.circle(y, "AxisHeight", d)
                    else:
                        sk.half_disc(y, "AxisHeight", d, lid)
                made.append(K.pad(body, sk, s, "t", f"2 * ({X})"))
            wl, wr = "-(InnerLeft + WallThk)", "CavityY + WallThk"
            if mode == "bossfirst":
                bosses()
            if lid:
                plate("AxisHeight + FlangeThk / 2", "OutHalf", wl, wr, "CavityR + WallThk", "RoofHeight + WallThk - FlangeThk / 2")
                plate("AxisHeight", X, "-(InnerLeft + WallThk + FlangeOut)", "CavityY + WallThk + FlangeOut", "PlateR", "FlangeThk", trim)
            else:
                plate("FootThk / 2", "OutHalf", wl, wr, "CavityR + WallThk", "AxisHeight - FlangeThk / 2 - FootThk / 2")
                plate("0", X, "-(InnerLeft + WallThk + FootOut)", "CavityY + WallThk + FootOut", "PlateR", "FootThk", trim)
                plate("AxisHeight - FlangeThk", X, "-(InnerLeft + WallThk + FlangeOut)", "CavityY + WallThk + FlangeOut", "PlateR", "FlangeThk", trim)
            if mode != "bossfirst":
                bosses()
            if mode == "norefine":
                for o in made:
                    o.Refine = False
            if circ:
                sk = K.Sketch(body, s, "XY_Plane", "t", offset="AxisHeight" if not lid else "AxisHeight - 200")
                sk.polygon([("-(HalfLen + 50)", "-(400)"), ("HalfLen + 50", "-(400)"), ("HalfLen + 50", "600"), ("-(HalfLen + 50)", "600")])
                made.append(K.through(body, sk, s, "t", "200"))
            if trim:
                for z in ("HalfLen", "-(HalfLen + 20)"):
                    sk = K.Sketch(body, s, "YZ_Plane", "t", offset=z)
                    sk.polygon([("-(400)", "-(10)"), ("600", "-(10)"), ("600", "900"), ("-(400)", "900")])
                    made.append(K.through(body, sk, s, "t", "20"))
            doc.recompute()
            ok = [o.Shape.isValid() if not o.Shape.isNull() else None for o in made]
            row = "-"
            try:
                sh = made[-1].Shape
                es = [sh.getElement(n) for n in concave_edges(sh)]
                fl = sh.makeFillet(g["fillet_mm"], es)
                row = (len(es), fl.isValid(), round(fl.Volume, 1), len(sh.Edges))
            except Exception as ex:  # noqa: BLE001
                row = str(ex)[:60]
            print("GBX trial", mode, "lid" if lid else "base", ok, "fillet", row, flush=True)


def ring_edges(shape, g: dict, z: float, tol: float = 1e-3) -> list[str]:
    """内腔底（顶）那一圈棱。看棱上的点、不看包围盒：Windows 上包围盒比棱大一圈"""
    (y0, y1), xi, out = g["inner_y_mm"], g["inner_half_mm"], []
    for i, e in enumerate(shape.Edges, 1):
        ps = [e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k / 4) for k in range(5)]
        if all(abs(p.z - z) < tol and abs(p.x) < xi + tol and y0 - tol < p.y < y1 + tol for p in ps):
            out.append(f"Edge{i}")
    return out


def _fillet(body, base, names: list[str], s: K.Sizes, label: str):
    if not names:
        raise DrawingError(T("三维特征算不出来：找不到要倒圆的内棱"))
    f = body.newObject("PartDesign::Fillet", "Fillet")
    f.Base, f.Label = (base, names), label
    f.setExpression("Radius", s.ref("InnerR"))
    base.Visibility = False
    return f


def build_part(doc, g: dict, s: K.Sizes, part: str, label: str):
    lid = part == "lid"
    if not lid:
        _trial(FreeCAD.newDocument("T"), g, None) if False else _trial(doc, g, s)
    body = doc.addObject("PartDesign::Body", "AiGearLid" if lid else "AiGearBase")
    body.Label = label

    def plate(name, z, x, y0, y1, r, length):
        sk = K.Sketch(body, s, "XY_Plane", T(f"{name} 草图"), offset=z)
        sk.rounded(x, y0, y1, r)
        return K.pad(body, sk, s, T(name), length)
    # 箱壁只伸到凸缘、底脚板厚度的中间：上下表面和它们共面时，Windows 上的问渠 CAD 合并后是无效实体（2026-12-26 服务器实测）
    if lid:
        plate("箱壁", "AxisHeight + FlangeThk / 2", "OutHalf", "-(InnerLeft + WallThk)", "CavityY + WallThk", "CavityR + WallThk", "RoofHeight + WallThk - FlangeThk / 2")
        plate("凸缘", "AxisHeight", "HalfLen", "-(InnerLeft + WallThk + FlangeOut)", "CavityY + WallThk + FlangeOut", "PlateR", "FlangeThk")
    else:
        plate("箱壁", "FootThk / 2", "OutHalf", "-(InnerLeft + WallThk)", "CavityY + WallThk", "CavityR + WallThk", "AxisHeight - FlangeThk / 2 - FootThk / 2")
        plate("底脚板", "0", "HalfLen", "-(InnerLeft + WallThk + FootOut)", "CavityY + WallThk + FootOut", "PlateR", "FootThk")
        plate("凸缘", "AxisHeight - FlangeThk", "HalfLen", "-(InnerLeft + WallThk + FlangeOut)", "CavityY + WallThk + FlangeOut", "PlateR", "FlangeThk")
    # 凸台和筋从左端贯穿到右端，中间那段由内腔挖掉。左右分开画时，右边凸台的端面和凸缘侧面共面，
    # Windows 上的问渠 CAD 合并后是无效实体，后面的倒圆全做不成（2026-12-26 服务器实测）
    sk = K.Sketch(body, s, "YZ_Plane", T("轴承凸台 草图"), offset="-(HalfLen)")
    sk.half_disc("0", "AxisHeight", "BossDa", lid)
    sk.half_disc("CenterDist", "AxisHeight", "BossDb", lid)
    tip = K.pad(body, sk, s, T("轴承凸台"), "2 * HalfLen")
    if not lid:
        sk = K.Sketch(body, s, "YZ_Plane", T("筋 草图"), offset="-(HalfLen - RibInset)")
        for lo, hi, d in (("-(RibThk / 2)", "RibThk / 2", "BoreDa"), ("CenterDist - RibThk / 2", "CenterDist + RibThk / 2", "BoreDb")):
            top = f"AxisHeight - {d} / 2 - BossWall / 2"
            sk.polygon([(lo, "FootThk / 2"), (hi, "FootThk / 2"), (hi, top), (lo, top)])
        tip = K.pad(body, sk, s, T("筋"), "2 * (HalfLen - RibInset)")
    doc.recompute()
    K.settle(doc, body)
    names = concave_edges(tip.Shape)
    print("GBX", part, [(o.Name, o.Shape.isValid()) for o in body.Group if o.TypeId == "PartDesign::Pad"], len(names), flush=True)
    f = _fillet(body, tip, names, s, T("内角圆角"))
    doc.recompute()
    print("GBX", part, f.State, f.getStatusString()[:80], flush=True)
    sk = K.Sketch(body, s, "XY_Plane", T("内腔 草图"), offset="AxisHeight" if lid else "FootThk")
    sk.rounded("InnerHalf", "-(InnerLeft)", "CavityY", "CavityR")
    cav = K.through(body, sk, s, T("内腔"), "RoofHeight" if lid else "AxisHeight - FootThk")
    doc.recompute()
    K.settle(doc, body)
    z = g["roof_mm"] if lid else g["foot_thickness_mm"]
    ring = ring_edges(cav.Shape, g, z)
    if not ring:                                             # 只在 Windows 上见过：把形状的样子留在日志里
        sh = cav.Shape
        print(f"AI gearbox: no cavity ring at z={z:g}; {[(o.Name, o.State) for o in body.Group if o.State]} volume {sh.Volume:.1f}, {len(sh.Solids)} solids, {len(sh.Edges)} edges; near:",
              [tuple(round(c, 6) for c in e.valueAt((e.FirstParameter + e.LastParameter) / 2)) for e in sh.Edges
               if abs(e.BoundBox.Center.z - z) < 0.5 and e.BoundBox.ZLength < 0.5][:20], flush=True)
    _fillet(body, cav, ring, s, T("箱顶内圈圆角") if lid else T("箱底内圈圆角"))
    sk = K.Sketch(body, s, "YZ_Plane", T("轴承孔 草图"), offset="-(HalfLen)")
    sk.circle("0", "AxisHeight", "BoreDa")
    sk.circle("CenterDist", "AxisHeight", "BoreDb")
    K.through(body, sk, s, T("轴承孔（合箱后镗）"), "2 * HalfLen")
    j, cv = g["joint"], g["cover"]
    sk = K.Sketch(body, s, "XY_Plane", T(f"合箱螺孔 {j['size']} 草图"), offset="AxisHeight" if lid else "AxisHeight - FlangeThk")
    for i, y in enumerate(j["y_mm"]):
        for x in ("-(JointX)", "JointX"):
            sk.circle(x, f"-(JointY{chr(97 + i)})" if y < 0 else f"JointY{chr(97 + i)}", "JointHole" if lid else "JointTap")
    K.through(body, sk, s, T(f"合箱通孔 {j['size']}") if lid else T(f"合箱螺孔 {j['size']}（螺纹底孔）"), "FlangeThk")
    for side in ("左", "右"):
        sk = K.Sketch(body, s, "YZ_Plane", T(f"端盖螺孔 {cv['size']}（{side}） 草图"), offset="-(HalfLen)" if side == "左" else "HalfLen - CoverDepth")
        for y0, d in (("", "CoverPCDa"), ("CenterDist", "CoverPCDb")):
            for i in range(cv["count"]):
                deg = (cv["offset_deg"] + 360 * i / cv["count"]) % 360
                if (deg < 180) != lid:
                    continue
                c, sn = math.cos(math.radians(deg)), math.sin(math.radians(deg))
                ref = math.degrees(math.acos(abs(c)))
                off = f"{d} / 2 * cos({ref:.10g} deg)"
                y = f"{y0} {'-' if c < 0 else '+'} {off}" if y0 else (f"-({off})" if c < 0 else off)
                sk.circle(y, f"AxisHeight {'-' if sn < 0 else '+'} {d} / 2 * sin({ref:.10g} deg)", "CoverTap")
        K.through(body, sk, s, T(f"端盖螺孔 {cv['size']}（{side}，螺纹底孔）"), "CoverDepth")
    if not lid:
        sk = K.Sketch(body, s, "XY_Plane", T("地脚孔 草图"))
        for x in ("-(BaseX)", "BaseX"):
            for y in ("-(BaseLeft)", "CenterDist + BaseRight"):
                sk.circle(x, y, "BaseHole")
        K.through(body, sk, s, T("地脚孔"), "FootThk")
    doc.recompute()
    bad = [o.Label for o in body.Group if "Invalid" in o.State]
    if bad or len(body.Shape.Solids) != 1:
        raise DrawingError(T(f"三维特征算不出来：{'、'.join(bad)}"))
    return body


def plan(result: dict) -> dict:
    g = FM.chosen(result)["geometry"]
    j, b = g["joint"], g["base"]
    pj, pb = (j["hole_d_mm"] - j["thread_d_mm"]) / 2, (b["hole_d_mm"] - float(b["size"][1:])) / 2
    cyl = [it_um(x["d"], 4) for x in g["bores"]]
    marks = ["轴承孔 H7：外圈不转、载荷方向不随外圈转（NTN 2203E 表 7.2、Coolen，两家一致）；箱座、箱盖合箱后一起镗",
             f"合箱螺孔位置度 ⌀{pj:g}：{j['size']} 螺钉配 Ø{j['hole_d_mm']:g} 通孔（ISO 273 中等系列），间隙的一半给每一件",
             f"地脚孔位置度 ⌀{pb:g}：{b['size']} 螺钉配 Ø{b['hole_d_mm']:g} 通孔，间隙的一半给本件"]
    if all(cyl):
        marks.append(f"轴承孔圆柱度 {'、'.join(f'{x / 2000:g}' for x in cyl)}（IT4/2）、Ra {D.RA_BORE_UM:g}：NSK E1103c Part A 表 13.1，取较严的一头")
    todo = ["中心距极限偏差、两轴承孔轴线的平行度：看齿轮精度等级，原话没给，请人定", "定位销的直径和位置：合箱镗孔前要打，请人定",
            "接合面的平面度、粗糙度和密封胶：没有依据，请人定（摩擦系数是按原话给的）", "视孔、通气、油标、放油孔、吊耳、轴承润滑油沟：没有设计，请人补",
            "端盖止口、油封：看端盖", "地脚螺钉长度：机架的螺纹深度不是本零件的数据", "拔模斜度、加工余量、铸件尺寸公差等级：和铸造厂定"]
    if result.get("status") != "pass":
        todo.insert(0, "有限元校核没有得出结论，出图前要人确认强度")
    return {"pos_joint": pj, "pos_base": pb, "cylindricity": [x / 2000 if x else None for x in cyl], "marks": marks, "todo": todo}


def _arc(d: P.Dims, view, value, center, what, x, y, fmt="⌀%.4w", fit=None):
    """半圆的直径尺寸"""
    def ok(e):
        c = e.Curve
        return hasattr(c, "Radius") and abs(c.Radius - value / 2) < 2e-3 and math.hypot(c.Center.x - center[0], c.Center.y - center[1]) < 2e-3
    edge = P._edge(view, ok)
    if edge is None:
        raise DrawingError(T(f"视图上找不到圆 Ø{value:g}"))
    dim = d._new("Diameter", [(view, edge)], value, what, x, y, fmt)
    if fit:
        d.doc.recompute()
        A._wenquest().fitcmd.apply(dim, fit)
        dim.X, dim.Y = x, y
    return edge


def drawing(doc, body, result: dict, pl: dict, part: str, *, name: str, drawing_no: str, mass_kg: float, sheet: int):
    from wenquest import partdraw

    wq, lid = A._wenquest(), part == "lid"
    g, material = FM.chosen(result)["geometry"], result["conditions"]["material"]
    a, H0, t, tf, tb, X, xi = (g[k] for k in ("center_distance_mm", "axis_height_mm", "wall_mm", "flange_thickness_mm", "foot_thickness_mm", "half_length_mm", "inner_half_mm"))
    (y0, y1), j, b, cv, tr = g["inner_y_mm"], g["joint"], g["base"], g["cover"], g["rib_thickness_mm"]
    yl, yr = y0 - t - g["end_flange_mm"], y1 + t + g["end_flange_mm"]
    fl, fr = y0 - t - g["foot_end_mm"], y1 + t + g["foot_end_mm"]
    zlo, zhi = (H0, g["height_mm"]) if lid else (0.0, H0)
    lo, hi = (yl, yr) if lid else (fl, fr)
    page, tpl = P.new_page(doc, wq, name)
    k = next((s for s in (1.0, 0.5, 0.4, 0.2) if (hi - lo) * s <= 200 and (zhi - zlo + 2 * X) * s <= 150), 0.1)
    wide, tall, deep = (hi - lo) * k, (zhi - zlo) * k, 2 * X * k
    xm, ym = 48.0 + wide / 2, 287.0 - 46.0 - tall / 2                # 主视图（沿轴线看）；左视剖在右、俯视图在下（第一角）
    xs, yt = xm + wide / 2 + 52 + deep / 2, ym - tall / 2 - 50 - deep / 2
    front = partdraw.plain_view(page, body, V(1, 0, 0), V(0, 1, 0), xm, ym, k, "AiPartFront")
    ys = a if lid else round(a - tr / 2 - 2, 3)                      # 箱座的剖面让开筋：筋按规定不剖
    sec, _cut = partdraw.full_section(page, body, V(0, ys, 0), V(0, -1, 0), V(1, 0, 0), xs, ym, k)
    top = partdraw.plain_view(page, body, V(0, 0, 1), V(0, 1, 0), xm, yt, k, "AiPartTop")
    doc.recompute()
    for v in (front, sec, top):
        A._wait(v)
    mid, zc = (lo + hi) / 2, (zlo + zhi) / 2
    axes = [V(X, x["y"], H0) for x in g["bores"]]
    ztop = zhi if lid else H0
    jh = [V(x, y, H0 + tf if lid else H0) for x, y in D.joint_holes(g)]
    bh = [V(x, y, tb) for x, y in D.base_holes(g)]
    partdraw.mark_points(front, axes)
    partdraw.mark_points(top, [V(0, 0, ztop), *jh, *([] if lid else bh)])
    doc.recompute()
    d = P.Dims(doc, page)
    fm = d.map(front, lambda y, z: (y - mid, z - zc))
    sm = d.map(sec, lambda x, z: (x, z - zc))
    tm = d.map(top, lambda x, y: (y - mid, -x))
    L_, R_, B_, T_ = -wide / 2, wide / 2, -tall / 2, tall / 2
    fy = lambda y: (y - mid) * k
    fz = lambda z: (z - zc) * k
    s = -1 if lid else 1                                                  # 轴线在图的上边（箱座）或下边（箱盖）：尺寸往外放
    edge_z = T_ if not lid else B_
    d.dim(front, "DistanceX", fm(0, H0), fm(a, H0), a, T(f"中心距 {a:g}"), fy(a / 2), edge_z + s * 9)
    d.dim(front, "DistanceX", fm(yl, H0), fm(yr, H0), yr - yl, T(f"凸缘总长 {yr - yl:g}"), 0, T_ + (10 if lid else 40))
    if not lid:
        d.dim(front, "DistanceX", fm(fl, 0), fm(fr, 0), fr - fl, T(f"底脚总长 {fr - fl:g}"), 0, B_ - 12)
        d.dim(front, "DistanceY", fm(fl, 0), fm(yl, H0), H0, T(f"轴线高 {H0:g}"), L_ - 24, 0)
        d.dim(front, "DistanceY", fm(fl, 0), fm(fl, tb), tb, T(f"底脚厚 {tb:g}"), L_ - 10, fz(tb) + 8)
        d.dim(front, "DistanceY", fm(yr, H0 - tf), fm(yr, H0), tf, T(f"凸缘厚 {tf:g}"), R_ + 8, T_ - tf * k - 10)
        d.dim(front, "DistanceX", fm(a - tr / 2, tb + g["fillet_mm"]), fm(a + tr / 2, tb + g["fillet_mm"]), tr, T(f"筋厚 {tr:g}"), fy(a) + 22, fz(tb) + 9) \
            if _has(fm, a - tr / 2, tb + g["fillet_mm"]) and _has(fm, a + tr / 2, tb + g["fillet_mm"]) else None
    else:
        d.dim(front, "DistanceY", fm(yl, H0), fm(yl, H0 + tf), tf, T(f"凸缘厚 {tf:g}"), L_ - 10, fz(H0 + tf) + 9)
    out = [(b_["y"], b_["d"], b_["boss_d"], side) for b_, side in zip(g["bores"], SIDES, strict=True)]
    bore_edges = []
    for i, (y, dia, boss, side) in enumerate(out):
        sx = -1 if i == 0 else 1
        z_out = -s * 0.5
        bore_edges.append(_arc(d, front, dia, (y - mid, H0 - zc), T(f"{side}轴承孔 Ø{dia:g}"), fy(y) + sx * 18, edge_z + s * 22, fit=D.FIT))
        _arc(d, front, boss, (y - mid, H0 - zc), T(f"{side}轴承凸台 Ø{boss:g}"), fy(y) + sx * (boss * k / 2 + (6 if lid else 13)), fz(H0) + z_out * (boss * k + (24 if lid else 10)))
    hy, hz = max((q for q in D.cover_holes(g, lid) if q[0] < g["bores"][0]["boss_d"] / 2), key=lambda q: q[0])          # 小孔靠中间的那个，字放在两孔之间
    d.circle(front, tap_drill(cv), (hy - mid, hz - zc), T(f"端盖螺孔 {cv['size']} 底孔 Ø{tap_drill(cv):g}"), f"{2 * cv['count']}× {cv['size']} ↧{cv['thread_depth_mm']:g} (⌀%.4w)",
             fy(a / 2) + 6, fz(H0) - s * (g["bores"][1]["boss_d"] * k / 2 + 12))
    half = X * k
    d.dim(sec, "DistanceX", sm(-X, H0), sm(X, H0), 2 * X, T(f"凸台两端面 {2 * X:g}"), 0, edge_z + s * 18)
    zi = H0
    d.dim(sec, "DistanceX", sm(-xi, zi), sm(xi, zi), 2 * xi, T(f"内腔宽 {2 * xi:g}"), 0, edge_z + s * 9)
    if lid:
        d.dim(sec, "DistanceY", sm(X, H0), _corner(sm, [(xi + t, zhi)]), zhi - H0, T(f"箱盖高 {zhi - H0:g}"), half + 12, 0)
    # 俯视图：合箱螺孔（箱座是螺孔、箱盖是通孔）、地脚孔
    jx, jy = j["x_mm"], j["y_mm"]
    zero = tm(0, 0)
    base_y = -deep / 2
    d.dim(top, "DistanceY", tm(jx, jy[-1]), tm(-jx, jy[-1]), 2 * jx, T(f"合箱螺孔间距 {2 * jx:g}"), R_ + 10 if lid else fy(jy[-1]) - 9, 0)
    for y in jy:
        d.dim(top, "DistanceX", zero, tm(jx, y), abs(y), T(f"合箱螺孔到小齿轮轴线 {abs(y):g}"), fy(y / 2), base_y - 8 - 7 * _rank(jy, y))
    hole = j["hole_d_mm"] if lid else tap_drill(j)
    n = 2 * len(jy)
    d.circle(top, hole, (jy[1] - mid, jx), T(f"合箱通孔 Ø{hole:g}") if lid else T(f"合箱螺孔 {j['size']} 底孔 Ø{hole:g}"),
             f"{n}× ⌀%.4w THRU" if lid else f"{n}× {j['size']} THRU (⌀%.4w)", fy(jy[1]) + 24, deep / 2 + 13)
    if not lid:
        bx, by = b["x_mm"], b["y_mm"]
        d.dim(top, "DistanceY", tm(bx, by[0]), tm(-bx, by[0]), 2 * bx, T(f"地脚孔间距 {2 * bx:g}"), L_ - 10, 0)
        d.dim(top, "DistanceX", tm(bx, by[0]), tm(bx, by[1]), by[1] - by[0], T(f"地脚孔纵向间距 {by[1] - by[0]:g}"), 0, base_y - 8 - 7 * len(jy))
        d.dim(top, "DistanceX", tm(-bx, by[0]), zero, -by[0], T(f"地脚孔到小齿轮轴线 {-by[0]:g}"), fy(by[0] / 2), deep / 2 + 9)
        d.circle(top, b["hole_d_mm"], (by[1] - mid, bx), T(f"地脚孔 Ø{b['hole_d_mm']:g}"), "4× ⌀%.4w THRU", R_ - 30, deep / 2 + 12)
    doc.recompute()
    checks = d.check()
    for p in axes:
        partdraw.dash_dot(front, V(X, p.y, zlo + (zhi - zlo) * (0.0 if lid else 0.35)), V(X, p.y, zlo + (zhi - zlo) * (0.65 if lid else 1.0)))
        partdraw.dash_dot(top, V(-X, p.y, ztop), V(X, p.y, ztop))
    for p in jh:
        partdraw.center_cross(top, p, hole / 2 + 1)
    if not lid:
        partdraw.thread_circles(top, jh, j["thread_d_mm"])
        for p in bh:
            partdraw.center_cross(top, p, b["hole_d_mm"] / 2 + 1)
    partdraw.thread_circles(front, [V(X, y, z) for y, z in D.cover_holes(g, lid)], cv["thread_d_mm"])
    partdraw.dash_dot(sec, V(0, ys, zlo), V(0, ys, zhi))
    zf = fm.xy(0, H0 if lid else 0)[1]                               # 接合面或底面在主视图上的那条线（可能断成几段）
    flat = lambda e: not hasattr(e.Curve, "Radius") and all(abs(v.Point.y - zf) < 2e-3 for v in (e.Vertexes[0], e.Vertexes[-1])) and e.Length > 5
    face = P._edge(front, flat)
    if face:
        wq.gdt.add_datum(front, face, "A")
        wq.gdt.add_tolerance(top, P._circle_edge(top, hole / 2, jy[-1] - mid, -jx), "position", f"{pl['pos_joint']:g}", diameter=True, datums=["A"], offset=(16.0, 20.0))
        if not lid:
            wq.gdt.add_tolerance(top, P._circle_edge(top, b["hole_d_mm"] / 2, b["y_mm"][1] - mid, b["x_mm"]), "position", f"{pl['pos_base']:g}", diameter=True,
                                 datums=["A"], offset=(7.0, 26.0))
    texts = [T("箱座、箱盖合箱打定位销后一起镗轴承孔，成对使用"), T(f"未注铸造圆角 R{g['fillet_mm']:g}，内腔竖棱 R{g['cavity_r_mm']:g}，凸缘和底脚四角 R{g['plate_r_mm']:g}"),
             T(f"轴承孔圆柱度 {' / '.join(f'{x:g}' for x in pl['cylindricity'])}，Ra {D.RA_BORE_UM:g}") if all(pl["cylindricity"]) else "",
             T(f"端盖螺孔 {cv['size']}：底孔深 {cv['drill_depth_mm']:.4g}，前后两面都有"), T(f"箱壁厚 {t:g}") + (T(f"，筋厚 {tr:g}；右边剖面让开筋") if not lid else ""), T("铸件不得有气孔、砂眼、裂纹")]
    P.finish_page(doc, wq, page, tpl, body, pl, [x for x in texts if x], name=name, drawing_no=drawing_no, material=material, mass_kg=mass_kg)
    et = dict(tpl.EditableTexts)
    tpl.EditableTexts = {**et, **{q: v for q, v in (("sheet_count", "2"), ("sheet_number", str(sheet))) if q in et}}
    return page, checks


def _has(m, a, b) -> bool:
    try:
        m(a, b)
    except DrawingError:
        return False
    return True


def _corner(m, pts):
    for p in pts:
        if _has(m, *p):
            return m(*p)
    raise DrawingError(T("视图上找不到要标的角点"))


def _rank(ys: list[float], y: float) -> int:
    """尺寸线排第几层：同一边离零点近的排里面"""
    return sorted((v for v in ys if (v < 0) == (y < 0)), key=abs).index(y)


def place(doc, run_out: dict, *, name: str, drawing_no: str = "") -> dict:
    gen, result = run_out["model"], run_out["result"]
    g = FM.chosen(result)["geometry"]
    sizes = size_table(doc, g, name)
    pl = plan(result)
    bodies, pages, checks = [], [], []
    for i, ((part, what), row) in enumerate(zip(PARTS, gen["parts"], strict=True), 1):
        label = f"{name} {T(what)}"
        body = build_part(doc, g, sizes, part, label)
        if abs(body.Shape.Volume - row["volume_mm3"]) > P.VOL_REL * row["volume_mm3"]:
            raise DrawingError(T(f"可编辑模型与校核过的模型不一致：体积 {body.Shape.Volume:.0f}，应为 {row['volume_mm3']:.0f} mm³"))
        bodies.append(body)
        if A._wenquest() is not None:
            page, rows = drawing(doc, body, result, pl, part, name=label, drawing_no=f"{drawing_no}-{i}" if drawing_no else "", mass_kg=row["mass_kg"], sheet=i)
            pages.append(page)
            checks += rows
    if not pages:
        pl["marks"], pl["todo"] = [], ["工程图要在问渠 CAD 里出", *pl["todo"]]
    sheet = A.bom_sheet(doc, gen.get("bom") or [])
    for body in bodies:
        P.track(body, result["status"])
    return {"part": bodies[0], "parts": bodies, "page": pages[0] if pages else None, "pages": pages, "sheet": sheet, "dimension_checks": checks,
            "marks": pl["marks"], "todo": list(dict.fromkeys(pl["todo"]))}
