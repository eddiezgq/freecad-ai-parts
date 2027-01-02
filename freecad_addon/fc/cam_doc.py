"""问渠CAM 在 FreeCAD 文档里的事（ADR-0104 产品化第 2 步）：从回转体读车削轮廓、画刀路、画仿真后的形状。

- 车削件约定轴线沿 Z，右端是 Z 最大处（程序 Z0），左端夹在卡盘里。
- 读轮廓只认圆柱面、圆锥面（倒角）：外圆柱面给各段直径与长度；比两边都小、宽度不超过 8 mm 的一段当成槽；
  内圆柱面从右端往里给内孔各段。螺纹在实体上通常不画，要手填。
- 刀路与仿真结果放在一个组 “WenQuestCAM” 里，再算一次会先清掉旧的。
"""

from __future__ import annotations

import itertools
import math

GROUP = "WenQuestCAM"
GROOVE_MAX_W = 8.0


class CamDocError(ValueError):
    pass


def turn_alignment(shape):
    """车削件轴线不沿 Z（平缝机卡点 ⑤，ADR-0322）：找面积最大的那组同轴圆柱面，返回把它的轴线转到 Z 轴、过原点的 FreeCAD.Placement；
    已经在 Z 轴上、或找不到圆柱面返回 None"""
    import FreeCAD

    groups: list = []                        # [(方向, 轴上一点, 面积)]
    for f in shape.Faces:
        srf = f.Surface
        if type(srf).__name__ != "Cylinder":
            continue
        d = FreeCAD.Vector(srf.Axis).normalize()
        c = FreeCAD.Vector(srf.Center)
        for g in groups:
            gd, gc = g[0], g[1]
            if abs(abs(gd.dot(d)) - 1) < 1e-6 and (c - gc).cross(gd).Length < 1e-4:
                g[2] += f.Area
                break
        else:
            groups.append([d, c, f.Area])
    if not groups:
        return None
    d, c, _a = max(groups, key=lambda g: g[2])
    if abs(abs(d.z) - 1) < 1e-6 and c.cross(d).Length < 1e-6:     # 已经沿 Z、过原点
        return None
    if d.z < -1e-9 or (abs(d.z) <= 1e-9 and (d.x < 0 or (abs(d.x) < 1e-9 and d.y < 0))):
        d = -d                                # 方向取向上 / 向 +X：同一零件每次摆的一样
    rot = FreeCAD.Rotation(d, FreeCAD.Vector(0, 0, 1))
    cr = rot.multVec(c)
    return FreeCAD.Placement(FreeCAD.Vector(-cr.x, -cr.y, 0.0), rot)


def aligned(shape, pl):
    """形体按摆正的位姿刚体变换（不改曲面类型）"""
    sh = shape.copy()
    sh.transformShape(pl.toMatrix())
    return sh


def turn_features(shape) -> dict:
    """回转体 → {"segments": [[d, L], …]（从左到右）, "chamfer_mm", "grooves": [...], "bore": [[d, 深], …] 或 []}"""
    bb = shape.optimalBoundingBox(False, False)            # BoundBox 按三角化估、偏松：端面上有斜孔时 ZMax 高出端面几 mm（ADR-0196）
    z0, z1 = bb.ZMin, bb.ZMax
    outer, inner, cones, inner_cones, curved = [], [], [], [], []
    off_axis = 0                                            # 轴线不在 Z 轴上的回转面：动力刀铣的键槽、端面槽两端（ADR-0106 C2b）
    face_grooves, fg_faces = _face_grooves(shape, z1)
    for f in shape.Faces:
        s = f.Surface
        name = type(s).__name__
        if name in ("Toroid", "Sphere", "BSplineSurface", "SurfaceOfRevolution") and not _is_inner(f):
            curved.append(f)                                # 外圆上的圆弧过渡等：按截面轮廓车
        if name not in ("Cylinder", "Cone") or any(f.isSame(g) for g in fg_faces):
            continue
        ax = s.Axis
        if abs(abs(ax.z) - 1) > 1e-6 or math.hypot(s.Center.x if name == "Cylinder" else s.Apex.x,
                                                      s.Center.y if name == "Cylinder" else s.Apex.y) > 1e-6:
            off_axis += 1
            continue
        fb = f.BoundBox
        if name == "Cone":
            if _is_inner(f):
                inner_cones.append((fb.ZMin, fb.ZMax))
            else:
                cones.append((fb.ZMin, fb.ZMax))
            continue
        r = s.Radius
        # 法向朝外（离开轴线）是外圆，朝里是内孔
        u, v = f.ParameterRange[0], (f.ParameterRange[2] + f.ParameterRange[3]) / 2
        p, n = f.valueAt(u, v), f.normalAt(u, v)
        (outer if (p.x * n.x + p.y * n.y) > 0 else inner).append((fb.ZMin, fb.ZMax, r))
    if not outer:
        if off_axis:
            raise CamDocError("回转面的轴线不在 Z 轴上：车削件要让轴线沿 Z、过原点")
        raise CamDocError("没有找到外圆柱面：选中的不是回转体零件")
    outer.sort()
    segs = [[2 * r, za, zb] for za, zb, r in outer]
    # 倒角：两端的圆锥面，长度相同时当成 45° 倒角
    ch = 0.0
    ends = [c for c in cones if abs(c[0] - z0) < 1e-6 or abs(c[1] - z1) < 1e-6]      # 外圆两端的锥面（内孔口的倒角不算）
    if ends:
        ch = round(max(c[1] - c[0] for c in ends), 6)
        segs[0][1] = z0
        segs[-1][2] = z1
    _snap_to_shoulders(shape, segs, z0, z1, cones, curved)
    grooves, keep = [], []
    for i, (d, za, zb) in enumerate(segs):
        w = zb - za
        if 0 < i < len(segs) - 1 and w <= GROOVE_MAX_W and d < segs[i - 1][0] and d < segs[i + 1][0]:
            grooves.append({"z": round(zb - z1, 6), "width": round(w, 6), "d": round(d, 6)})
            # 槽并进两边直径小的那一段（退刀槽开在小直径一侧的轴肩根部）；成品轮廓按没槽算，槽单独切
            if segs[i + 1][0] <= segs[i - 1][0]:
                segs[i + 1][1] = za
            else:
                keep[-1][2] = zb
            continue
        keep.append([d, za, zb])
    segments = [[round(d, 6), round(zb - za, 6)] for d, za, zb in keep]
    bore = []
    opens = any(abs(zb - z1) < 1e-6 for _za, zb, _r in inner) or any(abs(zb - z1) < 1e-6 for _za, zb in inner_cones)
    out = {"segments": segments, "chamfer_mm": ch, "grooves": grooves, "bore": bore, "length_mm": round(z1 - z0, 6),
           "z_right": z1}
    if off_axis:
        out["off_axis_faces"] = off_axis                    # 有不是车出来的面：车铣中心上用动力刀工序点选加工
    if face_grooves:
        out["face_grooves"] = face_grooves
    mid_cones = [c for c in cones if not (abs(c[0] - z0) < 1e-6 or abs(c[1] - z1) < 1e-6)]
    end_unequal = len({round(c[1] - c[0], 6) for c in ends}) > 1
    if mid_cones or curved or end_unequal:               # 外圆有锥面、圆弧或两端倒角不一样：按截面轮廓车（ADR-0106 Q3a）
        out["profile"] = outer_profile(shape, grooves)
    if not opens:
        return out                                          # 内孔要从右端开口
    if not inner_cones:
        for za, zb, r in sorted(inner, key=lambda x: -x[1]):
            if not bore and abs(zb - z1) > 1e-6:
                break
            bore.append([round(2 * r, 6), round(zb - za, 6)])
        return out
    # 内孔有锥面、倒角：按截面轮廓仿形镗（ADR-0106 Q3a）；segments 按轮廓每一段的较大直径给（选刀、工艺卡用）
    prof = bore_profile(shape)
    out["bore_profile"] = prof
    for (za, da), (zb, db) in itertools.pairwise(prof):
        if za - zb > 1e-9:
            bore.append([round(max(da, db), 6), round(za - zb, 6)])
    return out


def _snap_to_shoulders(shape, segs, z0, z1, cones, curved):
    """段长量到台阶面（ADR-0292 ①）：台阶根部的圆角、外缘的倒角不属于哪一段，原来按圆柱面两端量，段量短了
    （上轴 Ø10 → Ø12 台阶内 R0.5、外 C0.3：Ø12 段 10 读成 9.2）。相邻两段之间正好夹一个垂直于轴线的台阶平面时，两段都量到这个平面；
    两端只隔着圆角 / 倒角（没有别的平面）时量到端面。中间是锥面过渡、没有台阶平面的不动（按截面轮廓车，ADR-0106 Q3a）。"""
    planes = []
    for f in shape.Faces:
        if type(f.Surface).__name__ != "Plane":
            continue
        fb = f.BoundBox
        if fb.ZMax - fb.ZMin > 1e-6 or not (fb.XMin < 0 < fb.XMax and fb.YMin < 0 < fb.YMax):
            continue                                        # 只要绕轴线一整圈的台阶面 / 端面（铣出的小平面两端不算）
        planes.append(fb.ZMin)
    for i in range(len(segs) - 1):
        za, zb = segs[i][2], segs[i + 1][1]
        if zb - za <= 1e-9 or abs(segs[i][0] - segs[i + 1][0]) < 1e-9:
            continue
        hit = sorted({round(p, 9) for p in planes if za - 1e-6 <= p <= zb + 1e-6})
        if len(hit) == 1:
            segs[i][2] = segs[i + 1][1] = hit[0]
    trans = [(c[0], c[1]) for c in cones] + [(f.BoundBox.ZMin, f.BoundBox.ZMax) for f in curved]

    def only_trans(a, b):                               # (a, b) 之间只有圆角 / 倒角面、没有台阶平面
        return (not any(a + 1e-6 < p < b - 1e-6 for p in planes)
                and any(ta <= a + 1e-6 and tb >= b - 1e-6 or abs(ta - a) < 1e-6 or abs(tb - b) < 1e-6 for ta, tb in trans))

    if segs[0][1] > z0 + 1e-6 and only_trans(z0, segs[0][1]):
        segs[0][1] = z0
    if segs[-1][2] < z1 - 1e-6 and only_trans(segs[-1][2], z1):
        segs[-1][2] = z1


def _face_grooves(shape, z1):
    """右端面上的端面槽：一个朝 +Z 的环形平面（槽底），内外各一圈圆柱面一直通到右端面。返回 ([{d_in, d_out, depth}], 这些面)"""
    out, faces = [], []
    cyls = [f for f in shape.Faces if type(f.Surface).__name__ == "Cylinder"]
    for f in shape.Faces:
        if type(f.Surface).__name__ != "Plane":
            continue
        n = f.normalAt(0, 0)
        zp = f.BoundBox.ZMin
        if abs(abs(n.z) - 1) > 1e-6 or n.z < 0 or zp >= z1 - 1e-6 or abs(f.BoundBox.ZMax - zp) > 1e-6:
            continue
        radii = sorted({round(e.Curve.Radius, 6) for e in f.Edges if type(e.Curve).__name__ == "Circle"})
        if len(radii) != 2:
            continue
        r1, r2 = radii
        walls = []
        for c in cyls:
            cb = c.BoundBox
            if abs(cb.ZMin - zp) < 1e-6 and abs(cb.ZMax - z1) < 1e-6:
                inner_side = _is_inner(c)
                if abs(c.Surface.Radius - r1) < 1e-6 and not inner_side or abs(c.Surface.Radius - r2) < 1e-6 and inner_side:
                    walls.append(c)
        if len(walls) == 2:
            out.append({"d_in": round(2 * r1, 6), "d_out": round(2 * r2, 6), "depth": round(z1 - zp, 6)})
            faces += walls + [f]
    return out, faces


def _section_segments(shape):
    """XZ 半平面（x ≥ 0）上的截面边界 → 线段 [(x, z, x, z), …]。一条边一条边地离散（ADR-0309）：直线只取两端，
    曲线按弦高 0.002 mm——截面的顶点一个不丢，台阶面、倒角的位置和模型一致。"""
    import FreeCAD

    segs = []
    for w in shape.slice(FreeCAD.Vector(0, 1, 0), 0.0):
        for e in w.Edges:
            if type(e.Curve).__name__ in ("Line", "LineSegment"):
                pts = [v.Point for v in e.Vertexes]
            else:
                pts = e.discretize(Deflection=0.002)
            for a, b in itertools.pairwise(pts):
                if a.x < -1e-9 and b.x < -1e-9:
                    continue
                if min(a.x, b.x) < -1e-9:                   # 跨过轴线的边（端面、孔底）：从轴线截开，只留 x ≥ 0 的一半
                    t = a.x / (a.x - b.x)
                    m = a + (b - a) * t
                    a, b = (a, m) if a.x > 0 else (m, b)
                segs.append((max(a.x, 0.0), a.z, max(b.x, 0.0), b.z))
    return segs


def _strips(segs, z0, z1, pick):
    """截面边界的顶点把 z0 ~ z1 分成若干条带，条带里边界都是直线、互不相交：每条带取 pick(从小到大的交点) 那一条
    → [(za, xa, zb, xb), …]（没有就是 None）。台阶面 = 相邻两条带在同一个 z 上半径不同（ADR-0309）。"""
    zs = [z0]
    for z in sorted({z for s in segs for z in (s[1], s[3])} | {z1}):
        if z0 + 1e-6 < z <= z1 and z - zs[-1] > 1e-6:
            zs.append(z)
    zs[-1] = z1
    out = []
    for za, zb in itertools.pairwise(zs):
        zm = (za + zb) / 2
        hit = []
        for ax, az, bx, bz in segs:
            if min(az, bz) <= zm < max(az, bz):
                k = (bx - ax) / (bz - az)
                x = ax + k * (zm - az)
                if x > 1e-6:
                    hit.append((x, x + k * (za - zm), x + k * (zb - zm)))
        c = pick(sorted(hit))
        out.append(None if c is None else (za, c[1], zb, c[2]))
    return out


def outer_profile(shape, grooves=()) -> list[list[float]]:
    """外圆轮廓 [[t, d], …]（t 从左端 0 起向右，d 直径）：截面边界上最外的一条，直接用截面的顶点——台阶面是同一个 t 上的两个直径
    （ADR-0309；原来每 0.05 mm 取一点，台阶面成了斜线，小圆弧刀片据此判残留、过切）。
    退刀槽（单独切）按槽两边较小的那个直径填平，与 segments 的做法一致。"""
    bb = shape.BoundBox
    z0, z1 = bb.ZMin, bb.ZMax
    strips = [s for s in _strips(_section_segments(shape), z0, z1, lambda h: h[-1] if h else None) if s]
    for g in grooves:
        zb = z1 + g["z"]
        za = zb - g["width"]
        xl = next((s[3] for s in reversed(strips) if s[2] <= za + 1e-5), None)
        xr = next((s[1] for s in strips if s[0] >= zb - 1e-5), None)
        fill = min(x for x in (xl, xr) if x is not None)
        strips = [(s[0], fill, s[2], fill) if s[0] >= za - 1e-5 and s[2] <= zb + 1e-5 else s for s in strips]
    from analysis.cam import paths as P

    pts = [p for a, xa, b, xb in strips for p in ((a, 2 * xa), (b, 2 * xb))]
    return [[round(z - z0, 4), round(d, 4)] for z, d in P.simplify(pts)]


def _is_inner(face) -> bool:
    """回转面法向朝轴线 → 内孔一侧"""
    u = (face.ParameterRange[0] + face.ParameterRange[1]) / 2
    v = (face.ParameterRange[2] + face.ParameterRange[3]) / 2
    p, n = face.valueAt(u, v), face.normalAt(u, v)
    return (p.x * n.x + p.y * n.y) < 0


def bore_profile(shape) -> list[list[float]]:
    """回转体在 XZ 半平面上的截面 → 内孔轮廓 [[z, d], …]（z 从右端孔口 0 往里为负，到孔底为止）。
    与 outer_profile 同一种取法（ADR-0309）：交点两个以上的条带里最小的那个是内孔半径，直接用截面的顶点；锥面、倒角是直线段，圆弧按折线。"""
    bb = shape.BoundBox
    z1 = bb.ZMax
    pts = []
    for s in reversed(_strips(_section_segments(shape), bb.ZMin, z1, lambda h: h[0] if len(h) >= 2 else None)):
        if s is None:                                       # 孔底（或孔口没有孔）
            break
        pts += [(s[2] - z1, 2 * s[3]), (s[0] - z1, 2 * s[1])]
    if not pts:
        return []
    from analysis.cam import paths as P

    return [[round(z, 4), round(d, 4)] for z, d in P.simplify(pts)]


def _group(doc):
    from assist.i18n import tr as T

    g = doc.getObject(GROUP)
    if g is None:
        g = doc.addObject("App::DocumentObjectGroup", GROUP)
        g.Label = T("问渠CAM")
    return g


def clear(doc) -> None:
    g = doc.getObject(GROUP)
    if g is None:
        return
    for o in list(g.Group):
        doc.removeObject(o.Name)


def draw_toolpath(doc, parsed: dict, *, lathe: bool, offset=(0.0, 0.0, 0.0), label: str = "刀路"):
    """快移、切削各一个线框对象（车床的 X 是直径，画在 XZ 平面里）"""
    import FreeCAD
    import Part

    from assist.i18n import tr as T

    g = _group(doc)
    out = []
    for kind, color in (("rapid", (1.0, 0.55, 0.0)), ("cut", (0.1, 0.45, 0.95))):
        edges = []
        for m in parsed["moves"]:
            if (m["t"] == "rapid") != (kind == "rapid"):
                continue
            a, b = m["a"], m["b"]
            if lathe:
                a, b = (a[0] / 2, 0.0, a[2]), (b[0] / 2, 0.0, b[2])
            pa = FreeCAD.Vector(a[0] + offset[0], a[1] + offset[1], a[2] + offset[2])
            pb = FreeCAD.Vector(b[0] + offset[0], b[1] + offset[1], b[2] + offset[2])
            if (pa - pb).Length > 1e-9:
                edges.append(Part.LineSegment(pa, pb).toShape())
        if not edges:
            continue
        o = doc.addObject("Part::Feature", f"CamPath_{kind}")
        o.Label = f"{T(label)}（{T('快移') if kind == 'rapid' else T('切削')}）"
        o.Shape = Part.Compound(edges)
        g.addObject(o)
        vo = getattr(o, "ViewObject", None)
        if vo is not None:
            vo.LineColor = color
            vo.LineWidth = 1.0 if kind == "rapid" else 2.0
            if kind == "rapid":
                vo.DrawStyle = "Dashed"
        out.append(o)
    doc.recompute()
    return out


def draw_turned(doc, sim_res: dict, *, z_offset: float = 0.0, label: str = "仿真后的形状"):
    """车削仿真结果（半径网格 r、内径 ri）→ 回转体"""
    import FreeCAD
    import Part

    z, r = sim_res["z"], sim_res["r"]
    ri = sim_res.get("ri")
    pts_out = [(float(zz), float(rr)) for zz, rr in zip(z, r, strict=True)]
    pts_in = [(float(zz), float(rr)) for zz, rr in zip(z, ri, strict=True)] if ri is not None else [(float(zz), 0.0) for zz in z]
    poly = [FreeCAD.Vector(rr, 0, zz + z_offset) for zz, rr in pts_out] + \
        [FreeCAD.Vector(rr, 0, zz + z_offset) for zz, rr in reversed(pts_in)]
    poly.append(poly[0])
    face = Part.Face(Part.makePolygon(poly))
    solid = face.revolve(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 360)
    o = doc.addObject("Part::Feature", "CamResult")
    o.Label = label
    o.Shape = solid
    _group(doc).addObject(o)
    doc.recompute()
    return o


def draw_milled(doc, sim_res: dict, *, offset=(0.0, 0.0, 0.0), label: str = "仿真后的形状", step: int = 2):
    """铣削仿真高度图 → 网格（只画毛坯范围内的顶面），step 隔几格取一格"""
    import Mesh

    x, y, H, inside = sim_res["x"][::step], sim_res["y"][::step], sim_res["H"][::step, ::step], sim_res["inside"][::step, ::step]
    tris = []
    for i in range(len(x) - 1):
        for j in range(len(y) - 1):
            if not (inside[i, j] and inside[i + 1, j] and inside[i, j + 1] and inside[i + 1, j + 1]):
                continue

            def p(a, b):
                return (float(x[a] + offset[0]), float(y[b] + offset[1]), float(H[a, b] + offset[2]))
            tris += [[p(i, j), p(i + 1, j), p(i + 1, j + 1)], [p(i, j), p(i + 1, j + 1), p(i, j + 1)]]
    m = Mesh.Mesh(tris)
    o = doc.addObject("Mesh::Feature", "CamResult")
    o.Label = label
    o.Mesh = m
    _group(doc).addObject(o)
    doc.recompute()
    return o


# ISO 261 粗牙螺纹的攻丝底孔直径（ISO 2306 / DIN 336 常用值）：底孔 → (公称直径, 螺距)
TAP_DRILL = {2.5: (3, 0.5), 3.3: (4, 0.7), 4.2: (5, 0.8), 5.0: (6, 1.0), 6.8: (8, 1.25), 8.5: (10, 1.5),
             10.2: (12, 1.75), 12.0: (14, 2.0), 14.0: (16, 2.0), 17.5: (20, 2.5)}


# ISO 261 / DIN 13-1 粗牙螺距（FreeCAD 孔特征 ThreadType = ISOMetricProfile 列出的 M1–M68，ADR-0312）：公称直径 → 螺距
ISO_COARSE_PITCH = {1: 0.25, 1.1: 0.25, 1.2: 0.25, 1.4: 0.3, 1.6: 0.35, 1.8: 0.35, 2: 0.4, 2.2: 0.45, 2.5: 0.45, 3: 0.5, 3.5: 0.6,
                    4: 0.7, 4.5: 0.75, 5: 0.8, 6: 1.0, 7: 1.0, 8: 1.25, 9: 1.25, 10: 1.5, 11: 1.5, 12: 1.75, 14: 2.0, 16: 2.0,
                    18: 2.5, 20: 2.5, 22: 2.5, 24: 3.0, 27: 3.0, 30: 3.5, 33: 3.5, 36: 4.0, 39: 4.0, 42: 4.5, 45: 4.5, 48: 5.0,
                    52: 5.0, 56: 5.5, 60: 5.5, 64: 6.0, 68: 6.0}
# ASME B1.1-2019 统一螺纹每英寸牙数（FreeCAD 孔特征 UNC / UNF / UNEF 列出的规格，ADR-0314）：规格 → TPI
UN_TPI = {
    "UNC": {"#1": 64, "#2": 56, "#3": 48, "#4": 40, "#5": 40, "#6": 32, "#8": 32, "#10": 24, "#12": 24, "1/4": 20, "5/16": 18,
            "3/8": 16, "7/16": 14, "1/2": 13, "9/16": 12, "5/8": 11, "3/4": 10, "7/8": 9, "1": 8, "1 1/8": 7, "1 1/4": 7,
            "1 3/8": 6, "1 1/2": 6, "1 3/4": 5, "2": 4.5, "2 1/4": 4.5, "2 1/2": 4, "2 3/4": 4, "3": 4, "3 1/4": 4,
            "3 1/2": 4, "3 3/4": 4, "4": 4},
    "UNF": {"#0": 80, "#1": 72, "#2": 64, "#3": 56, "#4": 48, "#5": 44, "#6": 40, "#8": 36, "#10": 32, "#12": 28, "1/4": 28,
            "5/16": 24, "3/8": 24, "7/16": 20, "1/2": 20, "9/16": 18, "5/8": 18, "3/4": 16, "7/8": 14, "1": 12, "1 1/8": 12, "1 3/16": 16,
            "1 1/4": 12, "1 3/8": 12, "1 1/2": 12},
    "UNEF": {"#12": 32, "1/4": 32, "5/16": 32, "3/8": 32, "7/16": 28, "1/2": 28, "9/16": 24, "5/8": 24, "11/16": 24,
             "3/4": 20, "13/16": 20, "7/8": 20, "15/16": 20, "1": 20, "1 1/16": 18, "1 1/8": 18, "1 1/4": 18, "1 5/16": 18,
             "1 3/8": 18, "1 7/16": 18, "1 1/2": 18, "1 9/16": 18, "1 5/8": 18, "1 11/16": 18},
}
INCH = 25.4


def un_major_d(size: str) -> float:
    """统一螺纹规格 → 基本大径（mm）：号数 #N = 0.060 + 0.013·N in（ASME B1.1）；分数如 "1 1/8" 按英寸算（ADR-0314）"""
    if size.startswith("#"):
        return (0.060 + 0.013 * int(size[1:])) * INCH
    whole, _, frac = size.rpartition(" ") if " " in size else ("", "", size)
    n, _, m = frac.partition("/")
    return (int(whole or 0) + (int(n) / int(m) if m else int(n))) * INCH


PITCH_TOL = 1e-3       # 丝锥、螺纹铣刀按直径和螺距配刀的容差（mm）：英制 25.4/TPI 是长小数，刀具库可能只存三位（ADR-0314）
MARK_TOL = 1e-3        # 孔特征螺纹标记与几何孔对位：轴线距离、主孔直径的容差（mm，ADR-0312）


def hole_thread_marks(model, matrix=None) -> list[dict]:
    """零件模型（PartDesign 实体）里带螺纹的孔特征 → 螺纹标记（ADR-0312）：
    [{"p": 轴上一点, "dir": 轴向单位向量, "d_hole": 孔径, "feature": 孔特征名, "type", "size",
      "d": 公称直径, "pitch" | 没有（表里没有的规格）, "name"（英制：如 "1/4-20 UNC"，ADR-0314）, "hand": "R" | "L", "depth": 螺纹深 | None}]（模型坐标；给 matrix 时按它变换到平面坐标）。
    不是 PartDesign 实体、没有带螺纹的孔特征 → []。"""
    import re

    feats = []
    if getattr(model, "TypeId", "") == "PartDesign::Body":
        feats = [o for o in model.Group if getattr(o, "TypeId", "") == "PartDesign::Hole"]
        pl = model.Placement
    elif getattr(model, "TypeId", "") == "PartDesign::Hole":
        feats, pl = [model], model.Placement
    out = []
    for h in feats:
        if not getattr(h, "Threaded", False) or getattr(h, "Suppressed", False) or str(h.ThreadType) == "None":
            continue
        tt, size = str(h.ThreadType), str(h.ThreadSize)
        mk = {"feature": h.Label, "type": tt, "size": size, "hand": "L" if str(h.ThreadDirection) == "Left" else "R",
              "d_hole": float(h.Diameter.Value),
              "depth": float(h.ThreadDepth.Value) if str(h.ThreadDepthType) in ("Dimension", "Tapped (DIN76)") else None}
        if tt == "ISOMetricProfile":
            m = re.fullmatch(r"M([\d.]+)(?:x[\d.]+)?", size)        # 1.0 写 M10，1.1 起写 M10x1.5：只认前一种会不声不响漏掉攻丝
            if not m or float(m[1]) not in ISO_COARSE_PITCH:
                continue
            mk["d"], mk["pitch"] = float(m[1]), ISO_COARSE_PITCH[float(m[1])]
        elif tt == "ISOMetricFineProfile":
            m = re.fullmatch(r"M([\d.]+)x([\d.]+)", size)
            if not m:
                continue
            mk["d"], mk["pitch"] = float(m[1]), float(m[2])
        elif size in UN_TPI.get(tt, {}):           # 英制统一螺纹（ADR-0314）
            tpi = UN_TPI[tt][size]
            mk["d"], mk["pitch"], mk["name"] = un_major_d(size), INCH / tpi, f"{size}-{tpi:g} {tt}"
        sh = h.AddSubShape.copy()
        sh.Placement = pl.multiply(sh.Placement)
        if matrix is not None:
            sh.transformShape(matrix)
        seen = []
        for f in sh.Faces:
            sf = f.Surface
            if type(sf).__name__ != "Cylinder" or abs(sf.Radius - mk["d_hole"] / 2) > MARK_TOL / 2:
                continue
            a = sf.Axis * (1.0 / sf.Axis.Length)
            c = sf.Center
            if any(abs(abs(a.dot(b)) - 1) < 1e-6 and (c - q).cross(b).Length < MARK_TOL for q, b in seen):
                continue
            seen.append((c, a))
            out.append({**mk, "p": (c.x, c.y, c.z), "dir": (a.x, a.y, a.z)})
    return out


def _mark_of(gr, d, marks):
    """几何孔组（_hole_groups 的一项）与主孔直径 d → 对上的螺纹标记（ADR-0312 ②）或 None"""
    import FreeCAD

    a = FreeCAD.Vector(*gr["axis"])
    for mk in marks or ():
        b = FreeCAD.Vector(*mk["dir"])
        if abs(abs(a.dot(b)) - 1) > 1e-6 or abs(mk["d_hole"] - d) > MARK_TOL:
            continue
        if (FreeCAD.Vector(*mk["p"]) - gr["c"]).cross(a).Length < MARK_TOL:
            return mk
    return None


def _model_thread(h, mk) -> None:
    """对上螺纹标记的孔：写 thread（公制、ASME B1.1 表里的英制，ADR-0314）或 thread_note（表里没有的规格）"""
    if "pitch" in mk:
        h["thread"] = {"d": mk["d"], "pitch": mk["pitch"], "src": "model", "feature": mk["feature"], "hand": mk["hand"],
                       "depth": mk["depth"], **({"name": mk["name"]} if mk.get("name") else {})}
    else:
        h["thread"] = None
        h["thread_note"] = f"孔特征 {mk['feature']} 标的螺纹 {mk['size']} {mk['type']} 不在螺距表里，没编攻丝"


FULL_TURN_TOL = 1e-4   # 孔面绕轴的张角之和与 2π 的容差（rad）：不足整圈的凹圆柱是转角圆角，不是孔（书第 30 章 30-①）
END_PROBE = 0.01       # 判断孔端开口：沿孔轴在孔两端外侧 0.01 mm 处取点，点不在实体里 = 这一端开口（30-②）


def _hole_groups(shape) -> list[dict]:
    """凹的圆柱面、圆锥面按孔轴（方向 + 轴线位置）归组，只留绕轴整圈的（同一半径的圆柱面张角之和 ≥ 2π；OCC 整圆柱
    一个面张角就是 2π，被接缝分开时各占一部分）。→ [{"axis": (ax, ay, az), "c": 轴上一点, "cyl": [(d, 面号, 面)], "cone": [(面号, 面)]}]"""
    groups: dict = {}
    for i, f in enumerate(shape.Faces):
        sf = f.Surface
        kind = type(sf).__name__
        if kind not in ("Cylinder", "Cone"):
            continue
        a = sf.Axis
        a = a * (1.0 / a.Length)
        if next(v for v in (a.x, a.y, a.z) if abs(v) > 1e-6) < 0:   # 轴向取正：同一轴线上正反两个方向的面归到一起
            a = a * -1.0
        c = sf.Center if kind == "Cylinder" else sf.Apex
        u = (f.ParameterRange[0] + f.ParameterRange[1]) / 2
        v = (f.ParameterRange[2] + f.ParameterRange[3]) / 2
        p, n = f.valueAt(u, v), f.normalAt(u, v)
        q = p - c
        radial = q - a * q.dot(a)
        if radial.dot(n) >= 0:                                    # 法向背着轴线：外圆柱面（凸台），不是孔
            continue
        c0 = c - a * c.dot(a)                                     # 轴线上离原点最近的点：同一轴线的面这一点相同
        key = (round(a.x, 4), round(a.y, 4), round(a.z, 4), round(c0.x, 3), round(c0.y, 3), round(c0.z, 3))
        g = groups.setdefault(key, {"axis": (a.x, a.y, a.z), "c": c0, "cyl": [], "cone": []})
        span = f.ParameterRange[1] - f.ParameterRange[0]
        if kind == "Cylinder":
            g["cyl"].append((2 * sf.Radius, i, f, span))
        else:
            g["cone"].append((i, f, span))
    out = []
    for key, g in sorted(groups.items(), key=lambda kv: kv[0]):
        turn: dict = {}
        for d, _i, _f, span in g["cyl"]:
            r = round(d, 4)
            turn[r] = turn.get(r, 0.0) + span
        full = {r for r, s in turn.items() if s >= 2 * math.pi - FULL_TURN_TOL}
        cyl = [(d, i, f) for d, i, f, _s in g["cyl"] if round(d, 4) in full]
        if not cyl:
            continue                                               # 没有整圈的圆柱面：转角圆角之类，不是孔
        cone = [(i, f) for i, f, span in g["cone"] if span >= 2 * math.pi - FULL_TURN_TOL]
        out.append({"axis": g["axis"], "c": g["c"], "cyl": cyl, "cone": cone})
    return out


def _axis_name(a) -> str:
    """沿坐标轴时 "X" / "Y" / "Z"，斜的为空串"""
    for k, v in zip("XYZ", a, strict=True):
        if abs(abs(v) - 1) < 1e-6:
            return k
    return ""


def side_holes(shape) -> list[dict]:
    """轴线不沿 Z 的孔（30-③）：当前（+Z）装夹做不了，只报出来，不编程。
    → [{"axis": "X" | "Y" | ""（斜的）, "dir": [ax, ay, az], "point": 轴线上一点, "d": 最小整圈圆柱的直径}]"""
    out = []
    for g in _hole_groups(shape):
        if abs(abs(g["axis"][2]) - 1) <= 1e-6:
            continue
        lo = min(g["cyl"], key=lambda t: t[0])
        f = lo[2]
        cb = f.BoundBox.Center
        out.append({"axis": _axis_name(g["axis"]), "dir": [round(v, 6) for v in g["axis"]],
                    "point": [round(cb.x, 4), round(cb.y, 4), round(cb.z, 4)], "d": round(lo[0], 4)})
    return out


MOUTH_FLAT = 0.01   # 孔口边沿孔轴方向的高低差不超过它（mm）算孔口垂直于孔轴；超过 = 孔口在斜面 / 曲面上（ADR-0209）


def all_holes(shape) -> list[dict]:
    """任意方向的孔（ADR-0209，对标清单 A10）：每个孔（同一轴线上的整圈凹圆柱、圆锥面）→
    {"d": 最小整圈圆柱的直径, "axis": 轴向（单位向量，第一个非零分量为正）, "open": 开口方向的列表（指向孔外）,
     "through", "mouth": {开口方向键: 孔口中心（轴线上，模型坐标）}, "length": 孔沿轴线的总长, "faces": 主孔圆柱面名,
     "mouth_tilt_deg": {开口方向键: 孔口斜角（孔口边沿轴线的高低差 / 孔口直径的反正切；0 = 孔口面垂直于孔轴）}}。
    开口按 30-② 的办法判：沿孔轴在这个孔所有面的最外处之外 0.01 mm 取点，不在实体里 = 这一端开口。"""
    import FreeCAD

    from analysis.cam import tilt

    out = []
    for gr in _hole_groups(shape):
        a = FreeCAD.Vector(*gr["axis"])
        c0 = gr["c"]
        faces = [f for _d, _i, f in gr["cyl"]] + [f for _i, f in gr["cone"]]
        ts, ends = [], []                                   # 各面的边离散点沿轴线的位置；非直线边各自的 (最低, 最高, 直径)
        for f in faces:
            for e in f.Edges:
                pts = e.discretize(24)
                tt = [(p - c0).dot(a) for p in pts]
                ts += tt
                if type(e.Curve).__name__ != "Line":
                    rr = [((p - c0) - a * (p - c0).dot(a)).Length for p in pts]
                    ends.append((min(tt), max(tt), 2 * max(rr)))
        t0, t1 = min(ts), max(ts)
        d = min(x[0] for x in gr["cyl"])
        h = {"d": round(d, 4), "axis": [round(v, 6) for v in gr["axis"]], "open": [], "mouth": {}, "mouth_tilt_deg": {},
             "through": False, "length": round(t1 - t0, 4),
             "faces": [f"Face{i + 1}" for dd, i, _f in gr["cyl"] if abs(dd - d) < 1e-6]}
        for sgn, t in ((1.0, t1), (-1.0, t0)):
            if shape.isInside(c0 + a * (t + sgn * END_PROBE), 1e-7, True):
                continue
            dvec = [sgn * v for v in gr["axis"]]
            k = tilt.key_text(dvec)
            h["open"].append([0.0 if abs(v) < tilt.DIR_TOL else v for v in dvec])
            edge = max(ends, key=lambda e: sgn * (e[1] if sgn > 0 else e[0]))      # 这一端最外的那条边（孔口边）
            dz = edge[1] - edge[0]
            m = c0 + a * ((edge[0] + edge[1]) / 2)                                # 孔口中心：孔口边沿轴线的中间
            h["mouth"][k] = [round(m.x, 4), round(m.y, 4), round(m.z, 4)]
            h["mouth_tilt_deg"][k] = round(math.degrees(math.atan2(dz, edge[2])), 3) if dz > MOUTH_FLAT else 0.0
        h["through"] = len(h["open"]) == 2
        out.append(h)
    return out


def mill_holes(shape, threads=None) -> list[dict]:
    """铣削件上沿 Z 的孔（ADR-0106 Q3b 孔特征识别）：按孔轴（x, y）把内圆柱面、圆锥面归成一个孔，
    → [{"x", "y", "d", "z_top", "z_bottom", "through", "open_ends", "approach", "faces",
        "cbore": {"d", "depth"} | None, "csink": {"d", "angle"} | None,
        "tip": 钻尖锥（盲孔底）, "thread": {"d", "pitch", "guess": True} | None}]（Z 是模型坐标）。
    - 孔面要绕轴整圈（30-①）：型腔竖直转角的圆角（张角 90°）不是孔；
    - 主孔：最小直径的圆柱面；z_top / z_bottom 是几何上的顶、底（主孔底；孔口在哪一端看 open_ends）；
    - 开口（30-②）：沿孔轴在这个孔所有面的最高处之上、最低处之下各取一点，不在实体里的那一端开口：
      open_ends ⊆ ["+Z", "-Z"]；两端都开口是通孔（through）；approach 是进刀方向（"+Z" 从顶面、"-Z" 从底面、都不开口为 None）；
    - faces：主孔圆柱面的面名（FreeCAD 钻孔按面点选用）；
    - 沉孔：比主孔大、底在主孔顶的圆柱面；锪孔口：开口朝上的圆锥面（孔口直径、锥角）；
    - 螺纹孔：threads（hole_thread_marks 的螺纹标记）对上这个孔时按零件模型的孔特征（thread 带 src = "model"、hand、depth；
      英制没接，thread 为 None、写 thread_note，ADR-0312）；否则主孔直径正好是粗牙螺纹的攻丝底孔（TAP_DRILL）时**推测**为螺纹孔，标 guess，要人确认。
    轴线不沿 Z 的孔不在这张表里，见 side_holes。"""
    import FreeCAD

    out = []
    for gr in _hole_groups(shape):
        if abs(abs(gr["axis"][2]) - 1) > 1e-6:
            continue
        x, y = round(gr["c"].x, 3), round(gr["c"].y, 3)
        g = {"cyl": [], "cone": []}
        for d, _i, f in gr["cyl"]:                     # 精确包围盒：倾斜面（ADR-0209）里孔面是斜着转过来的，BoundBox 会放大（孔底深 0.08）
            bb = f.optimalBoundingBox(False, False) if hasattr(f, "optimalBoundingBox") else f.BoundBox
            g["cyl"].append((d, bb.ZMin, bb.ZMax))
        for _i, f in gr["cone"]:
            sf = f.Surface
            c = sf.Apex
            u = (f.ParameterRange[0] + f.ParameterRange[1]) / 2
            r_lo = math.hypot(f.valueAt(u, f.ParameterRange[2]).x - c.x, f.valueAt(u, f.ParameterRange[2]).y - c.y)
            r_hi = math.hypot(f.valueAt(u, f.ParameterRange[3]).x - c.x, f.valueAt(u, f.ParameterRange[3]).y - c.y)
            z_lo, z_hi = f.valueAt(u, f.ParameterRange[2]).z, f.valueAt(u, f.ParameterRange[3]).z
            (ra, za), (rb, zb) = sorted([(r_lo, z_lo), (r_hi, z_hi)], key=lambda t: t[1])   # a 在下、b 在上
            g["cone"].append({"r_bot": ra, "z_bot": za, "r_top": rb, "z_top": zb})
        d, zb, zt = min(g["cyl"])
        z_lo = min([c[1] for c in g["cyl"]] + [c["z_bot"] for c in g["cone"]])
        z_hi = max([c[2] for c in g["cyl"]] + [c["z_top"] for c in g["cone"]])
        ends = []
        if not shape.isInside(FreeCAD.Vector(x, y, z_hi + END_PROBE), 1e-7, True):
            ends.append("+Z")
        if not shape.isInside(FreeCAD.Vector(x, y, z_lo - END_PROBE), 1e-7, True):
            ends.append("-Z")
        h = {"x": x, "y": y, "d": round(d, 4), "z_bottom": zb, "z_top": max(t for _, _, t in g["cyl"]),
             "through": len(ends) == 2, "open_ends": ends, "approach": ends[0] if ends else None,
             "faces": [f"Face{i + 1}" for dd, i, _f in gr["cyl"] if abs(dd - d) < 1e-6],
             "cbore": None, "csink": None, "tip": None, "thread": None}
        big = [c for c in g["cyl"] if c[0] > d + 1e-6 and abs(c[1] - zt) < 1e-6]
        if big:
            cb = min(big)
            h["cbore"] = {"d": round(cb[0], 4), "depth": round(cb[2] - cb[1], 4)}
        for cn in g["cone"]:
            if cn["r_top"] > cn["r_bot"] + 1e-6 and cn["z_bot"] >= zt - 1e-6:       # 开口朝上、在主孔（或沉孔）上面：锪孔口
                ang = 2 * math.degrees(math.atan2(cn["r_top"] - cn["r_bot"], cn["z_top"] - cn["z_bot"]))
                h["csink"] = {"d": round(2 * cn["r_top"], 4), "angle": round(ang, 2)}
                h["z_top"] = max(h["z_top"], cn["z_top"])
            elif cn["z_top"] <= zb + 1e-6:                                       # 盲孔底的钻尖锥（尖朝下）
                h["tip"] = {"angle": round(2 * math.degrees(math.atan2(cn["r_top"] - cn["r_bot"], cn["z_top"] - cn["z_bot"])), 2)}
        if h["cbore"]:
            h["z_top"] = max(h["z_top"], zt + h["cbore"]["depth"])
        back = [c for c in g["cyl"] if c[0] > d + 1e-6 and abs(c[2] - zb) < 1e-6]
        if back and h["through"]:                  # 底面沉孔（背镗，ADR-0293）：比主孔大、顶在主孔底的圆柱面
            bc = min(back)
            h["bcbore"] = {"d": round(bc[0], 4), "depth": round(bc[2] - bc[1], 4), "z_under": bc[1]}
        mk = _mark_of(gr, d, threads)                # 零件模型的孔特征标了螺纹：按它（ADR-0312），不再按底孔径推测
        m = next((v for k, v in TAP_DRILL.items() if abs(k - d) < 1e-3), None)
        if mk:
            _model_thread(h, mk)
        elif m:
            h["thread"] = {"d": float(m[0]), "pitch": m[1], "guess": True}
        out.append(h)
    return out


TAP_RUNOUT_P = 3.0     # 攻丝：盲孔攻到孔深 − 3P（丝锥前端倒锥留空）；通孔攻出底面 2P（规则值，人确认）


def mill_bosses(shape) -> list[dict]:
    """竖直（轴线沿 Z）的外圆柱面（螺柱、凸台；ADR-0294）：绕轴整圈、法向朝外、顶上和四周是空的。
    → [{"x", "y", "d", "z_top", "z_bottom", "faces", "thread": {"d", "pitch", "guess": True} | None}]（Z 是模型坐标）。
    直径正好是粗牙公制螺纹的公称直径（攻丝底孔表 TAP_DRILL 里的 M3–M20）时**推测**为外螺纹，要人确认（模型上一般不画螺纹）。"""
    import FreeCAD
    import Part

    groups: dict = {}
    for i, f in enumerate(shape.Faces):
        sf = f.Surface
        if not isinstance(sf, Part.Cylinder) or abs(abs(sf.Axis.z) - 1) > 1e-6:
            continue
        u0, u1, v0, v1 = f.ParameterRange
        p = f.valueAt((u0 + u1) / 2, (v0 + v1) / 2)
        n = f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
        rx, ry = p.x - sf.Center.x, p.y - sf.Center.y
        if n.x * rx + n.y * ry <= 0:              # 法向朝轴：孔，不是螺柱
            continue
        bb = f.optimalBoundingBox(False, False) if hasattr(f, "optimalBoundingBox") else f.BoundBox
        k = (round(sf.Center.x, 3), round(sf.Center.y, 3), round(sf.Radius, 4))
        groups.setdefault(k, []).append((abs(u1 - u0), bb.ZMin, bb.ZMax, i))
    out = []
    for (x, y, r), fs in sorted(groups.items()):
        if sum(a for a, *_ in fs) < 2 * math.pi - FULL_TURN_TOL:     # 不足整圈：外圆角，不是螺柱
            continue
        zb, zt = min(f[1] for f in fs), max(f[2] for f in fs)
        if shape.isInside(FreeCAD.Vector(x + r + 0.2, y, (zb + zt) / 2), 1e-7, True) or \
                shape.isInside(FreeCAD.Vector(x + r * 0.5, y, zt + END_PROBE), 1e-7, True):
            continue                               # 四周或顶上有料：刀下不去
        d = round(2 * r, 4)
        m = next((v for v in TAP_DRILL.values() if abs(v[0] - d) < 1e-3), None)
        out.append({"x": x, "y": y, "d": d, "z_top": zt, "z_bottom": zb, "faces": [f"Face{f[3] + 1}" for f in fs],
                    "thread": {"d": float(m[0]), "pitch": m[1], "guess": True} if m else None})
    return out


def boss_thread_ops(shape, lib: dict) -> list[dict]:
    """推测的外螺纹（mill_bosses）→ 铣外螺纹工序（ADR-0294）：同（公称直径、螺距）的螺柱归一道；从圆柱面顶铣到底。
    刀：刀具库里刀径最大的、螺距相符（或单齿）、60° 的螺纹铣刀；没有就 tool 为 None、note 写明"""
    from freecad_addon.fc import cam_fc

    top = cam_fc.exact_bbox(shape).ZMax          # 程序 Z0：精确包围盒（B 样条面的 BoundBox 偏大，ADR-0248）
    bs = [b for b in mill_bosses(shape) if b["thread"]]
    out = []
    for d, pch in sorted({(b["thread"]["d"], b["thread"]["pitch"]) for b in bs}):
        grp = [b for b in bs if (b["thread"]["d"], b["thread"]["pitch"]) == (d, pch)]
        tm = sorted((t for t in lib["tools"] if t["kind"] == "thread_mill" and "diameter_mm" in t
                     and t["diameter_mm"] > 1.3 * pch + 1e-9
                     and (not t.get("pitch_mm") or abs(t["pitch_mm"] - pch) < 1e-6)
                     and abs(float(t.get("thread_angle_deg", 60)) - 60) < 0.5), key=lambda t: -t["diameter_mm"])
        guess = f"Ø{d:g} 的外圆柱是 M{d:g}×{pch:g} 的公称直径，推测是外螺纹（模型上没画螺纹），确认后再用"
        out.append({"kind": "thread_ext", "title": f"铣外螺纹 M{d:g}×{pch:g}（推测）", "tool": tm[0] if tm else None, "d": d, "pitch": pch,
                    "holes": [(b["x"], b["y"], b["z_top"] - top, b["z_bottom"] - top) for b in grp], "guess": guess,
                    "note": "；".join([guess, "从圆柱面顶铣到底"] + ([] if tm else [f"刀具库里没有能铣 M{d:g}×{pch:g} 外螺纹的螺纹铣刀"]))})
    return out


def hole_ops(shape, lib: dict, threads=None) -> list[dict]:
    """孔特征 → 孔工序（钻孔以外的）：[{"kind": "cbore" | "csink" | "tap", "title", "tool" | None, "d", "holes": 程序坐标, "note"}]。
    同一种（直径、锥角、螺纹）的孔归一道工序；刀具库里没有合适的刀，tool 为 None、note 写明。
    只取从顶面（+Z）进刀的孔；只在底面开口的孔要翻面装夹，由 mill_plan 写进说明。"""
    from freecad_addon.fc import cam_fc

    top = cam_fc.exact_bbox(shape).ZMax          # 程序 Z0：精确包围盒（B 样条面的 BoundBox 偏大，ADR-0248）
    hs = [h for h in mill_holes(shape, threads) if h["approach"] == "+Z"]   # 只从底面开口的孔不在这次（+Z）装夹里做（30-②）
    out = []
    ends = sorted((t for t in lib["tools"] if t["kind"] == "flat_endmill" and "diameter_mm" in t), key=lambda t: -t["diameter_mm"])
    for D in sorted({h["cbore"]["d"] for h in hs if h["cbore"]}):
        grp = [h for h in hs if h["cbore"] and h["cbore"]["d"] == D]
        t = next((t for t in ends if D / 2 - 1e-9 <= t["diameter_mm"] < D - 1e-9), None)
        out.append({"kind": "cbore", "title": f"铣沉孔 Ø{D:g}", "tool": t, "d": D,
                    "holes": [(h["x"], h["y"], h["z_top"] - top, h["cbore"]["depth"]) for h in grp],
                    "note": "" if t else f"沉孔 Ø{D:g}：刀具库里没有刀径在 Ø{D / 2:g} ~ Ø{D:g} 之间的平底立铣刀"})
    for D, ang in sorted({(h["csink"]["d"], h["csink"]["angle"]) for h in hs if h["csink"]}):
        grp = [h for h in hs if h["csink"] and (h["csink"]["d"], h["csink"]["angle"]) == (D, ang)]
        t = next((t for t in lib["tools"] if t["kind"] == "chamfer_mill" and abs(float(t.get("tip_angle_deg", -1)) - ang) < 0.5
                  and t.get("diameter_mm", 0) > D), None)
        out.append({"kind": "csink", "title": f"锪孔口 Ø{D:g}×{ang:g}°", "tool": t, "d": D,
                    "holes": [(h["x"], h["y"], h["z_top"] - top) for h in grp],
                    "note": "" if t else f"锪孔口 Ø{D:g}×{ang:g}°：刀具库里没有锥角 {ang:g}°、直径大于 {D:g} 的倒角刀"})
    def tkey(h):                                 # 同一道工序：同直径、螺距、旋向、规格名，同是推测或同是模型标的（ADR-0312、0313）
        t = h["thread"]
        return (t["d"], t["pitch"], t.get("hand", "R"), bool(t.get("guess")), t.get("name", ""))
    for d, pch, hand, guessed, name in sorted({tkey(h) for h in hs if h["thread"]}):
        grp = [h for h in hs if h["thread"] and tkey(h) == (d, pch, hand, guessed, name)]
        nm = name or f"M{d:g}×{pch:g}"             # 英制写规格名（1/4-20 UNC），螺距按 mm 是 25.4/TPI 的长小数，不写
        t = next((t for t in lib["tools"] if t["kind"] == "tap" and abs(t.get("diameter_mm", -1) - d) < PITCH_TOL
                  and abs(t.get("pitch_mm", -1) - pch) < PITCH_TOL), None)
        holes, deep = [], []
        for h in grp:
            ze = (h["z_top"] - (h["cbore"]["depth"] if h["cbore"] else 0.0)) - top
            zb = (h["z_bottom"] - top) - 2 * pch if h["through"] else (h["z_bottom"] - top) + TAP_RUNOUT_P * pch
            if h["thread"].get("depth"):            # 孔特征指定螺纹深：攻到孔口 − 螺纹深，不深过原规则（ADR-0312 ⑤）
                zb = max(zb, ze - h["thread"]["depth"])
                deep.append(h["thread"]["depth"])
            holes.append((h["x"], h["y"], ze, zb))
        rule = f"盲孔攻到孔深 − {TAP_RUNOUT_P:g}P，通孔攻出底面 2P"
        if deep:
            rule = f"螺纹深按孔特征（{'、'.join(f'{v:g}' for v in sorted(set(deep)))} mm，不深过：{rule}）"
        if guessed:
            guess = f"Ø{grp[0]['d']:g} 是 M{d:g}×{pch:g} 的攻丝底孔，推测是螺纹孔（模型上没画螺纹），确认后再用"
            tt_tap, tt_mill = f"攻丝 M{d:g}×{pch:g}（推测）", f"铣螺纹 M{d:g}×{pch:g}（推测）"
            ex = {"guess": guess}
        else:
            fs = "、".join(sorted({h["thread"]["feature"] for h in grp}))
            guess = (f"零件模型的孔特征 {fs} 标的螺纹 {nm}，左旋" if hand == "L"
                     else f"零件模型的孔特征 {fs} 标的螺纹 {nm}")
            if hand == "L":
                tt_tap, tt_mill = f"攻丝 {nm} 左旋", f"铣螺纹 {nm} 左旋"
            else:
                tt_tap, tt_mill = f"攻丝 {nm}", f"铣螺纹 {nm}"
            ex = {"src": "model", **({"hand": "L"} if hand == "L" else {}), **({"name": name} if name else {})}
        miss = f"刀具库里没有 {nm} 的丝锥"
        out.append({"kind": "tap", "title": tt_tap, "tool": t, "d": d, "pitch": pch, "holes": holes, **ex,
                    "note": "；".join([guess, rule] + ([] if t else [miss]))})
        d1 = d - 1.0825 * pch                      # 螺纹铣刀要比小径小，留 0.5 mm 让刀
        tm = sorted((t for t in lib["tools"] if t["kind"] == "thread_mill" and t.get("diameter_mm", 99) < d1 - 0.5
                     and (not t.get("pitch_mm") or abs(t["pitch_mm"] - pch) < PITCH_TOL)
                     and abs(float(t.get("thread_angle_deg", 60)) - 60) < 0.5), key=lambda t: -t["diameter_mm"])
        out.append({"kind": "thread_mill", "title": tt_mill, "tool": tm[0] if tm else None, "d": d, "pitch": pch,
                    "holes": holes, **ex,
                    "note": "；".join([guess, rule] + ([] if tm else [f"刀具库里没有能铣 {nm} 的螺纹铣刀"]))})
    return out


CHAMFER_MAX_SLANT = 10.0   # 倒角面斜长（沿斜面量）超过它不算倒角、算斜面（ADR-0388）：倒角刀的锥面刃长一般就几毫米；
                           # 更大的斜面归按斜面建装夹面铣（ADR-0387，有回转轴）或曲面精铣（三轴）


def chamfer_faces(shape) -> list[dict]:
    """零件顶部边上的倒角面（ADR-0106 Q3b）：斜面（平面或竖直轴的锥面），顶边在零件顶面；孔口的锥面归锪孔口，不算。
    → [{"face": "FaceN", "width": 水平宽, "depth": 竖直深, "angle": 倒角刀锥角（= 2 ×（90° − 斜面与水平的夹角））,
    "slant": 沿斜面的斜长}]，按宽、角归组前的逐面表；斜长超过 CHAMFER_MAX_SLANT 的由 mill_plan 当斜面、不当倒角"""
    from freecad_addon.fc import cam_fc

    top = cam_fc.exact_bbox(shape).ZMax          # 程序 Z0：精确包围盒（B 样条面的 BoundBox 偏大，ADR-0248）
    holes = [(h["x"], h["y"]) for h in mill_holes(shape)]
    out = []
    for i, f in enumerate(shape.Faces):
        kind = type(f.Surface).__name__
        if kind not in ("Plane", "Cone") or f.BoundBox.ZMax < top - 1e-6 or f.BoundBox.ZLength < 1e-6:
            continue
        if kind == "Cone":
            ax = f.Surface.Axis
            if abs(abs(ax.z) - 1) > 1e-6 or any(abs(f.Surface.Apex.x - x) < 1e-3 and abs(f.Surface.Apex.y - y) < 1e-3 for x, y in holes):
                continue
        u = (f.ParameterRange[0] + f.ParameterRange[1]) / 2
        v = (f.ParameterRange[2] + f.ParameterRange[3]) / 2
        nz = f.normalAt(u, v).z
        if not 0.05 < nz < 0.995:                     # 朝上的斜面
            continue
        slope = math.degrees(math.acos(nz))           # 斜面与水平的夹角
        dz = f.BoundBox.ZLength
        out.append({"face": f"Face{i + 1}", "width": round(dz / math.tan(math.radians(slope)), 4), "depth": round(dz, 4),
                    "angle": round(2 * (90.0 - slope), 2), "slant": round(dz / math.sin(math.radians(slope)), 4)})
    return out


def floor_kind(shape, name: str) -> dict:
    """型腔底按四周的壁分类（书第 30 章表 30.3.2 的简化：只看底面包围盒四条边的中点外侧有没有壁）→ {"kind", "width"}：
    - "slot" 通槽：长方形底面，沿窄边方向两侧是壁、两端都开口；"blind_slot" 盲槽：一端开口；
    - 两条长边都敞开、两头是壁（轴上铣出的平面、短而宽的通槽）：也是 "slot"，width 是两头壁的间距（底面长边，ADR-0309）；
    - "pocket"：其余（四周是壁的封闭型腔、台阶、十字槽等）。其余的 width 是底面窄边长。"""
    import FreeCAD

    f = shape.getElement(name)
    bb = f.BoundBox
    e, z = SIDE_PROBE, bb.ZMax + SIDE_PROBE
    cx, cy = bb.Center.x, bb.Center.y

    def wall(x, y):
        return shape.isInside(FreeCAD.Vector(x, y, z), 1e-7, True)
    w = {"x-": wall(bb.XMin - e, cy), "x+": wall(bb.XMax + e, cy), "y-": wall(cx, bb.YMin - e), "y+": wall(cx, bb.YMax + e)}
    narrow_x = bb.XLength < bb.YLength
    width = min(bb.XLength, bb.YLength)
    sides, tips = (("x-", "x+"), ("y-", "y+")) if narrow_x else (("y-", "y+"), ("x-", "x+"))
    rect = abs(f.Area - bb.XLength * bb.YLength) <= 1e-6 * max(1.0, f.Area)
    kind = "pocket"
    if rect and abs(bb.XLength - bb.YLength) > 1e-6 and w[sides[0]] and w[sides[1]] and not (w[tips[0]] and w[tips[1]]):
        kind = "slot" if not (w[tips[0]] or w[tips[1]]) else "blind_slot"
    elif rect and abs(bb.XLength - bb.YLength) > 1e-6 and w[tips[0]] and w[tips[1]] and not (w[sides[0]] or w[sides[1]]):
        kind, width = "slot", max(bb.XLength, bb.YLength)      # 刀从敞开的长边进出（ADR-0277），只受两头的壁限制
    return {"kind": kind, "width": round(width, 4)}


SIDE_PROBE = 0.01   # 型腔底分类：在底面边外 0.01 mm、底面上 0.01 mm 处取点，点在实体里 = 那一侧是壁


SCALLOP = 0.01      # 曲面精铣的目标残留高度（mm，按曲面法向量；平面上就是竖直，斜面上竖直量会大 1/cos θ 倍——书 15 章③）：
                    # 行距 s = 2√(2Rh − h²)，等高步距取 s·sin45°（ADR-0106 Q3c）


def scallop_step(r: float, h: float = SCALLOP) -> float:
    """球头刀半径 r、残留高度 h → 行距 s = 2√(2rh − h²)"""
    return 2 * math.sqrt(max(2 * r * h - h * h, 0.0))


ZONE_SPLIT_DEG = 45.0   # 平行精铣与等高精铣分区的坡度（书 15 章①）
STEEP_CAP_DEG = 75.0    # 只用平行精铣时行距按最陡坡算，但不陡于 75°（更陡的面平行行距太密，交给等高）


def surface_slopes(shape, tess: float = 0.05) -> tuple[float, float] | None:
    """零件朝上的面的坡度范围（度）：(最缓的非平面坡度, 最陡的非竖直坡度)。平面（< 1°）、竖直壁（> 85°）不算；
    读不出来返回 None（书 15 章①：曲面精铣行距按坡度取）"""
    try:
        v, f = shape.tessellate(tess)
    except (AttributeError, RuntimeError, ValueError):     # 不是形体、OCC 三角化失败：读不出来
        return None
    lo, hi = None, None
    for a, b, c in f:
        p, q, r = v[a], v[b], v[c]
        n = (q - p).cross(r - p)
        if n.Length < 1e-12:
            continue
        nz = n.z / n.Length
        if nz <= 0:
            continue
        th = math.degrees(math.acos(min(1.0, nz)))
        if th < 1.0 or th > 85.0:
            continue
        lo = th if lo is None else min(lo, th)
        hi = th if hi is None else max(hi, th)
    return None if lo is None else (lo, hi)


def surface_steps(shape, r: float, surface: bool, waterline: bool, h: float = SCALLOP) -> tuple[float, float, list[str]]:
    """曲面精铣的行距、等高步距（书 15 章①）：残留高度按曲面法向，平行精铣在坡度 θ 上的面上间距是 s/cos θ，等高精铣是 Δz/sin θ。
    - 平行 + 等高：按 45° 分区，行距 s0·cos 45°、步距 s0·sin 45°；
    - 只平行：行距 s0·cos θmax（θmax 不超过 75°，更陡的面残留超标，列说明）；
    - 只等高：步距 s0·sin θmin（θmin 不小于 45°，更缓的面留给平行，列说明）。
    → (行距, 等高步距, 说明[])；坡度读不出来按 45° 算并列说明"""
    s0 = scallop_step(r, h)
    notes = []
    sl = surface_slopes(shape)
    if sl is None:
        notes.append("曲面坡度读不出来：行距、等高步距按 45° 算，更陡（平行）或更缓（等高）的面残留高度没保证")
        sl = (ZONE_SPLIT_DEG, ZONE_SPLIT_DEG)
    if surface and waterline:
        th_p = th_w = ZONE_SPLIT_DEG
    else:
        th_p = min(sl[1], STEEP_CAP_DEG)
        th_w = max(sl[0], ZONE_SPLIT_DEG)
        if surface and sl[1] > STEEP_CAP_DEG:
            notes.append(f"曲面平行精铣：零件最陡的面 {sl[1]:.0f}°，行距按 {STEEP_CAP_DEG:.0f}° 取，更陡的面残留超过 {h:g} mm——加等高精铣")
        if waterline and sl[0] < ZONE_SPLIT_DEG:
            notes.append(f"曲面等高精铣：零件最缓的面 {sl[0]:.0f}°，步距按 {ZONE_SPLIT_DEG:.0f}° 取，更缓的面残留超过 {h:g} mm——加平行精铣")
    return s0 * math.cos(math.radians(th_p)), s0 * math.sin(math.radians(th_w)), notes


def floor_corner_radius(shape, names) -> float | None:
    """型腔底面（竖直壁）的最小转角圆角 ρ_min（mm，16-①）：底面外轮廓上“圆心在底面内”的圆弧边的最小半径；
    外轮廓上两条直线边直接相交的凸角（尖角）算 0；几块底面取最小。读不出来（接口不对、没有外轮廓）返回 None——
    调用方按“没读出来”处理，不当 0 也不当无穷大。"""
    import FreeCAD

    try:
        rho = None
        for name in names if isinstance(names, (list, tuple)) else [names]:
            f = shape.getElement(name)
            edges = f.OuterWire.OrderedEdges
            for i, e in enumerate(edges):
                if type(e.Curve).__name__ == "Circle":
                    if f.isInside(e.Curve.Center, 1e-6, True):
                        r = float(e.Curve.Radius)
                        rho = r if rho is None else min(rho, r)
                    continue
                nxt = edges[(i + 1) % len(edges)]
                if type(e.Curve).__name__ != "Line" or type(nxt.Curve).__name__ != "Line":
                    continue
                v = next((p for p in e.Vertexes if any(p.isSame(q) for q in nxt.Vertexes)), None)
                if v is None:
                    continue
                far = []
                for ed in (e, nxt):
                    o = next(p for p in ed.Vertexes if not p.isSame(v))
                    d = FreeCAD.Vector(o.X - v.X, o.Y - v.Y, 0.0)
                    if d.Length < 1e-9:
                        break
                    far.append(d.normalize())
                if len(far) == 2 and (far[0] + far[1]).Length > 1e-6:
                    bis = (far[0] + far[1]).normalize()
                    probe = FreeCAD.Vector(v.X + 1e-3 * bis.x, v.Y + 1e-3 * bis.y, v.Z)
                    if f.isInside(probe, 1e-7, True):            # 角平分线朝里：底面在这个角处是凸的，刀圆不进去
                        rho = 0.0
        return rho
    except Exception:  # noqa: BLE001 —— 读不出来就是未知，不猜
        return None


def concave_radii(shape) -> dict:
    """零件上内凹圆角的半径（mm，ADR-0173）：{"vertical": 轴线竖直的内凹圆柱（型腔竖角）, "all": 全部内凹圆柱、圆环（取小半径）、球}。
    凹凸判断：面中点的外法向指向曲率中心（轴线 / 圆环中心圆 / 球心）一侧就是内凹。自由曲面（B 样条等）不算，读不出来的面跳过——
    只用来选刀，不当加工结论。"""
    import FreeCAD

    out: dict = {"vertical": [], "all": []}
    for f in shape.Faces:
        s = f.Surface
        name = type(s).__name__
        if name not in ("Cylinder", "Toroid", "Sphere"):
            continue
        try:
            u0, u1, v0, v1 = f.ParameterRange
            p = f.valueAt((u0 + u1) / 2, (v0 + v1) / 2)
            n = f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
            if name == "Cylinder":
                ax, c = FreeCAD.Vector(s.Axis), FreeCAD.Vector(s.Center)
                foot = c + ax * (p - c).dot(ax)
                if n.dot(foot - p) > 1e-9:
                    out["all"].append(float(s.Radius))
                    if abs(ax.z) > 0.99:
                        out["vertical"].append(float(s.Radius))
            elif name == "Toroid":
                ax, c = FreeCAD.Vector(s.Axis), FreeCAD.Vector(s.Center)
                d = p - c
                rad = d - ax * d.dot(ax)
                if rad.Length < 1e-9:
                    continue
                cc = c + FreeCAD.Vector(rad).normalize() * float(s.MajorRadius)
                if n.dot(cc - p) > 1e-9:
                    out["all"].append(float(s.MinorRadius))
            elif n.dot(FreeCAD.Vector(s.Center) - p) > 1e-9:
                out["all"].append(float(s.Radius))
        except Exception:  # noqa: BLE001, S112 —— 读不出来的面不算（只用来选刀）
            continue
    return out


def finish3d_tools(balls: list[dict], radii: dict) -> dict:
    """三维精加工选刀（ADR-0173）：balls 是刀具库里的球头刀（有直径），radii 是 concave_radii 的结果。
    - 精加工：刀半径不超过型腔最小竖角半径的最大球头刀（竖角一刀成形）；没有竖角就取最大的；
    - 残料精加工：从精加工刀往下逐级减半（取不超过“上一把的一半、或最小内凹圆角”里大的那个的最大球头刀），
      到刀半径不超过最小内凹圆角为止，最多 3 级；每一级的参考刀是上一级；
    - 清根：刀半径大于最小内凹圆角（刀同时碰到圆角两侧才有清根线）的最小球头刀。
    返回 {"finish": 刀, "rest": [刀…], "pencil": 刀 | None, "why": [说明…]}"""
    bs = sorted(balls, key=lambda t: t["diameter_mm"])
    def R(t):
        return t["diameter_mm"] / 2
    why = []
    rv = min(radii.get("vertical") or [], default=None)
    ra = min(radii.get("all") or [], default=None)
    fit = [t for t in bs if rv is None or R(t) <= rv + 1e-9]
    fin = fit[-1] if fit else bs[0]
    if rv is not None:
        why.append(f"型腔最小竖角 R{rv:g}：精加工取不超过它的最大球头刀 Ø{fin['diameter_mm']:g}")
    rest: list = []
    cur = fin
    while ra is not None and R(cur) > ra + 1e-9 and len(rest) < 3:
        smaller = [t for t in bs if R(t) < R(cur) - 1e-9]
        if not smaller:
            break
        want = max(ra, R(cur) / 2)
        pick = [t for t in smaller if R(t) <= want + 1e-9]
        cur = pick[-1] if pick else smaller[0]
        rest.append(cur)
    if ra is not None:
        why.append(f"最小内凹圆角 R{ra:g}：残料精加工 " + (" → ".join(f"Ø{t['diameter_mm']:g}" for t in [fin, *rest]) if rest
                                                       else "不需要（精加工刀已经不大于它）"))
    pen = next((t for t in bs if ra is not None and R(t) > ra + 1e-9), None)
    return {"finish": fin, "rest": rest, "pencil": pen, "why": why}


REAM_THROUGH = 1.0     # 通孔铰 / 镗出孔底多少 mm（刀具库没写铰刀导锥长度，按 1 mm，ADR-0288）
RULE_KIND = {"rough3d": "adaptive", "rest3d": "adaptive",   # 三维开粗按自适应开粗的规则取切削参数（ADR-0167）
             "thread_ext": "thread_mill",                        # 铣外螺纹按铣螺纹（ADR-0294）
             "steep_shallow": "surface", "scallop": "surface", "pencil": "surface", "rest_finish": "surface", "flat": "surface",
             "spiral": "surface", "radial": "surface", "parallel": "surface", "zlevel": "surface",
             "project": "surface", "flowline": "surface", "blend": "surface"}   # 三维精加工按曲面精铣（ADR-0168）；平行 ADR-0263、等高 ADR-0264、投影 ADR-0363


def mill_plan(shape, lib: dict, iso: str, *, pocket: bool = True, adaptive: bool = False, rest: bool = False, profile: bool = True,
              surface: bool = False, waterline: bool = False, rough3d: bool = False, rest3d: bool = False,
              steep_shallow: bool = False, scallop: bool = False, pencil: bool = False, rest_finish: bool = False,
              flat: bool = False, spiral: bool = False, radial: bool = False, parallel: bool = False, zlevel: bool = False, project: bool = False, flowline: bool = False, blend: bool = False,
              drill: bool = True,
              holes: bool = True, taps: bool = False, thread_mill: bool = False, face: bool = False, chamfer: bool = True,
              stock_top: float = 0.0,
              max_rpm: float = 1e9, other_holes_note: bool = True, own_drill: bool = False,
              spot: bool = True, ream: bool = True, fine_bore: bool = False, back_bore: bool = False,
              thread_ext: bool = False, threads: list | None = None) -> dict:
    """铣削件（零件实体）→ FreeCAD CAM 的工序（cam_fc.program 的 ops）与工艺卡的工序表。
    选刀：每块型腔底各自选——封闭型腔等取刀径不超过底面窄边一半的最大平底刀，槽取刀径小于槽宽的最大平底刀，选不到的那一块写进说明；
    外轮廓取最大的平底刀；孔表（mill_holes，只取从顶面进刀的）每种主孔直径取直径相同的钻头，没有就螺旋铣孔。
    只从底面进刀的孔、轴线不沿 Z 的孔不编程，写进说明（“未知”）；other_holes_note = False 时不写（按孔方向另建装夹的会自己报，ADR-0209）。
    own_drill = True：FreeCAD 判为不能钻的孔（孔口在斜面上等）由问渠按孔表直接出钻孔循环（ADR-0209），不再报“没编程”。
    threads：零件模型孔特征的螺纹标记（hole_thread_marks，ADR-0312）——对上的孔按标的螺纹攻丝（起草也加），不再推测。
    参数：刀具样本范围的中间值（assist.cam_process 的规则值）；转速 n = 1000·vc/(π·d)（不超过机床最高转速），进给 = fz·刃数·n。"""
    from analysis.cam import paths as P
    from assist import cam_process as CP
    from freecad_addon.fc import cam_fc

    top = cam_fc.exact_bbox(shape).ZMax          # 程序 Z0：精确包围盒（B 样条面的 BoundBox 偏大，ADR-0248）
    ends = [t for t in lib["tools"] if t["kind"] == "flat_endmill" and "diameter_mm" in t]
    ops, card, notes = [], [], []

    def add(kind, title, tool, extra):
        params, status = CP._rule_params({"kind": RULE_KIND.get(kind, kind)}, tool, iso)
        d = float(tool["diameter_mm"])
        rpm = min(1000.0 * params["vc"] / (math.pi * d), max_rpm)
        n = len(ops) + 1
        if kind == "holes":
            feed = params["f"] * rpm
            spec = {"type": "drill", "tool": tool, "number": n, "rpm": round(rpm), "feed_mm_min": round(feed, 1), **extra}
        elif kind in ("csink", "tap", "spot", "ream", "fine_bore", "back_bore"):
            spec = {"type": kind, "tool": tool, "number": n, "rpm": round(rpm),
                    "feed_mm_min": 0.0 if kind == "tap" else round(params["f"] * rpm, 1), **extra}
        elif kind in ("thread_mill", "thread_ext"):   # 刀心进给 = 刀刃处进给 × 刀心半径 / 螺纹半径（外螺纹刀心在外，ADR-0294）
            z = tool.get("flutes") or CP.TEACH_Z["thread_mill"]
            rc = (extra["d"] + d) / 2 if kind == "thread_ext" else (extra["d"] - d) / 2
            spec = {"type": kind, "tool": tool, "number": n, "rpm": round(rpm),
                    "feed_mm_min": round(params["fz"] * z * rpm * rc / (extra["d"] / 2), 1), **extra}
        elif kind == "chamfer":
            z = tool.get("flutes") or CP.TEACH_Z["chamfer"]
            feed = params["fz"] * z * rpm
            spec = {"type": "chamfer", "tool": tool, "number": n, "rpm": round(rpm), "feed_mm_min": round(feed, 1),
                    "plunge_mm_min": round(feed / 3, 1), **extra}
        else:
            z = tool.get("flutes")
            if z is None:
                z = CP.TEACH_Z[RULE_KIND.get(kind, "pocket")] if kind in RULE_KIND else CP.TEACH_Z["pocket"]
                notes.append(f"{title}：刀 {tool['id']} 没写刃数，按 {z} 刃算进给，待确认")
            feed = params["fz"] * z * rpm
            spec = {"type": kind if kind in ("pocket", "cbore", "face", "adaptive", "rest", "helix", "surface", "waterline", "rough3d", "rest3d",
                                                  "steep_shallow", "scallop", "pencil", "rest_finish", "flat", "spiral", "radial",
                                                  "parallel", "zlevel", "project", "flowline", "blend")
                    else "profile",
                    "tool": tool, "number": n, "rpm": round(rpm),
                    "feed_mm_min": round(feed, 1), "plunge_mm_min": round(feed / 3, 1), "step_down_mm": params["ap"], **extra}
        if status == "unknown":
            notes.append(f"{title}：刀 {tool['id']} 的样本没有 {iso} 组的参数，用教学示意值，待确认")
        ops.append(spec)
        card.append({"id": f"f{n}", "title": title, "tool": tool["id"], "tool_name": tool.get("name", ""), "params": params,
                     "status": status, "reason": ""})

    if face and stock_top > 0:                  # 面铣：面铣刀（没有就用最大的平底刀），分层铣掉面铣余量
        fms = [t for t in lib["tools"] if t["kind"] == "face_mill" and "diameter_mm" in t] or ends
        if not fms:
            raise CamDocError("刀具库里没有面铣刀，也没有平底立铣刀，面铣不了")
        t = max(fms, key=lambda t: t["diameter_mm"])
        c = _cut(t, iso, "face")
        so = min(70.0, 100 * c["ae_max_mm"] / t["diameter_mm"]) if c and "ae_max_mm" in c else 70.0
        add("face", "面铣", t, {"step_over_pct": so})
    hs_all = mill_holes(shape, threads) if (pocket or adaptive or rest or drill or holes or spot or ream or fine_bore or back_bore) else []
    hs_up = [h for h in hs_all if h["approach"] == "+Z"]
    drills = {round(float(t["diameter_mm"]), 4) for t in lib["tools"] if t["kind"] == "drill" and "diameter_mm" in t}

    def tool_of(kind, dd):                      # 刀具库里这个直径的某种刀
        return next((t for t in lib["tools"] if t["kind"] == kind and abs(float(t.get("diameter_mm", -1)) - dd) < 1e-3), None)

    def ream_route(dd):                         # 铰孔路线（ADR-0288）：有同径铰刀、有余量合适的铰前钻头 → (铰刀, 钻头)；否则 None
        rt = tool_of("reamer", dd) if ream else None
        if rt is None:
            return None
        pre = P.ream_predrill(dd, sorted(x for x in drills if x < dd - 1e-9))
        return (rt, tool_of("drill", pre)) if pre is not None else (rt, None)

    # 沉孔先铣（ADR-0292 ②）：原来钻孔、螺旋铣孔在前，沉孔排在最后——螺旋铣孔从沉孔底起刀，快移扎进还没铣的料
    # （wenquest-cad 平缝机机壳 Ø32 沉孔 + Ø20 孔，整机仿真拦下）。铣沉孔是螺旋下刀、刀径 ≥ 沉孔一半，不用先有孔
    hops = hole_ops(shape, lib, threads) if holes else []
    notes += [h["thread_note"] for h in hs_up if h.get("thread_note")]     # 英制螺纹孔还没接（ADR-0312 ⑥）
    milled_cb = {(round(x, 4), round(y, 4)) for ho in hops if ho["kind"] == "cbore" and ho["tool"] is not None
                 for x, y, *_ in ho["holes"]}

    def cb_depth(h):                            # 沉孔已经先铣掉的深度（没铣的沉孔从顶面钻起）
        return h["cbore"]["depth"] if h["cbore"] and (round(h["x"], 4), round(h["y"], 4)) in milled_cb else 0.0

    def mouth(h):                               # 孔口（程序坐标）：钻头从这里进；沉孔先铣了从沉孔底起
        return h["z_top"] - cb_depth(h) - top

    def ream_holes(grp):                        # 铰 / 镗到哪里：盲孔到圆柱段底，通孔多走 REAM_THROUGH 让导锥出孔（ADR-0288）
        return [(h["x"], h["y"], mouth(h), h["z_bottom"] - top - (REAM_THROUGH if h["through"] else 0.0)) for h in grp]

    def helix_mill(dd):                         # 螺旋铣孔用的平底立铣刀：刀径在孔径一半到孔径之间，取最大的
        return next((x for x in sorted(ends, key=lambda x: -x["diameter_mm"]) if dd / 2 - 1e-9 <= x["diameter_mm"] < dd - 1e-9), None)

    if pocket or adaptive or rest:
        auto = cam_fc.pocket_floors(shape, top)        # 孔底、沉孔底不在里面（30-④）
        # 平底盲孔既没有同径钻头、也没有能螺旋铣的刀（例如大的圆形沉槽）：孔底按型腔铣
        rescued = [fl for h in hs_up if not h["through"] and h["tip"] is None and h["d"] not in drills and helix_mill(h["d"]) is None
                   for fl in [cam_fc.hole_floor(shape, h["x"], h["y"], top)] if fl]
        floors = auto + [fl for fl in rescued if fl not in auto]
        # 每块型腔底各自选刀（30-④⑤）：槽（两壁平行相对、至少一端开口）刀径小于槽宽，取最大的
        # （FreeCAD 型腔走刀，刀径等于槽宽时算不出刀路；assist.cam_process 的“刀径 = 槽宽、一刀铣出”要单独的槽工序，没做）；
        # 其余（封闭型腔、台阶等）刀径不超过底面窄边一半。选不到刀的那一块写进说明，其余照常起草
        groups: dict = {}
        for fl in floors:
            fk = floor_kind(shape, fl)
            w = fk["width"]
            if fk["kind"] in ("slot", "blind_slot"):
                fit = [t for t in ends if t["diameter_mm"] < w - 1e-6]
                miss = f"槽 {fl}（宽 {w:g}）：刀具库里没有刀径小于槽宽的平底立铣刀，没编程"
            else:
                fit = [t for t in ends if t["diameter_mm"] <= w / 2 + 1e-9]
                miss = f"型腔 {fl}（底面窄边 {w:g}）：刀具库里没有刀径 ≤ {w / 2:g} 的平底立铣刀，没编程"
            if not fit:
                notes.append(miss)
                continue
            t = max(fit, key=lambda t: t["diameter_mm"])
            slot = fk["kind"] != "pocket"
            gk = (t["id"], fk["width"] if slot else None)
            groups.setdefault(gk, {"tool": t, "slot": slot, "width": fk["width"], "faces": []})["faces"].append(fl)
        for g in sorted(groups.values(), key=lambda g: (g["slot"], -g["tool"]["diameter_mm"])):
            t = g["tool"]
            fx = {} if g["faces"] == auto else {"faces": g["faces"]}      # 正好是全部型腔底时不点选（同以前）
            name = f"铣槽 宽 {g['width']:g}" if g["slot"] else "铣型腔"
            c = _cut(t, iso, "pocket")
            so = min(45.0, 100 * c["ae_max_mm"] / t["diameter_mm"]) if c and "ae_max_mm" in c else 45.0
            if pocket:
                add("pocket", name, t, {"step_over_pct": so, **fx})
            if adaptive:                        # 自适应开粗：切宽取样本 ae 上限与 20% 刀径的小者，每层切深可以大（样本 ap）
                add("adaptive", "自适应开粗", t, {"step_over_pct": min(so, 20.0), **fx})
            if rest:                            # 残料清角（16-①④）：按型腔竖直转角的最小圆角选刀，不是“小一号”
                rho = floor_corner_radius(shape, g["faces"])
                rt = CP.rest_cleanup(t, rho, ends)
                if rt["note"]:
                    notes.append(rt["note"])
                if rt["need"] and rt["tool"] is not None:
                    t2 = rt["tool"]
                    c2 = _cut(t2, iso, "rest")
                    so2 = min(45.0, 100 * c2["ae_max_mm"] / t2["diameter_mm"]) if c2 and "ae_max_mm" in c2 else 45.0
                    add("rest", "残料清角", t2, {"step_over_pct": so2, **fx})
                    if rt["unknown"]:
                        card[-1]["status"] = "unknown"          # 清不到或转角没读出来：待确认
    if profile:
        if not ends:
            raise CamDocError("刀具库里没有平底立铣刀，外轮廓铣不了")
        add("contour", "铣外轮廓", max(ends, key=lambda t: t["diameter_mm"]), {})
    for ho in hops:                             # 铣沉孔：排在点钻、钻孔、螺旋铣孔前（ADR-0292 ②）
        if ho["kind"] != "cbore":
            continue
        if ho["tool"] is None:
            notes.append(ho["note"])
            continue
        add("cbore", ho["title"], ho["tool"], {"holes": ho["holes"], "d": ho["d"], "title": ho["title"]})
        if ho["note"]:
            card[-1]["reason"] = ho["note"]
    spots = [t for t in lib["tools"] if t["kind"] == "center_drill" and "diameter_mm" in t and "tip_angle_deg" in t]
    if spot and spots and hs_up:                # 点钻（ADR-0288）：要钻的孔（有同径钻头，或走铰孔路线有铰前钻头）先点出锥口定心
        st_ = max(spots, key=lambda t: float(t["diameter_mm"]))
        by_ds: dict = {}
        for h in hs_up:
            rr = ream_route(h["d"])
            dd = (float(rr[1]["diameter_mm"]) if rr and rr[1] else None) if rr else (h["d"] if h["d"] in drills else None)
            if dd is None:
                continue
            ds = round(min(dd, float(st_["diameter_mm"])), 4)    # 锥口直径 = 钻径（点钻刀小于钻头时点到刀径）
            by_ds.setdefault(ds, []).append((h["x"], h["y"], mouth(h)))
        for ds, hl in sorted(by_ds.items()):
            if ds <= float(st_.get("tip_diameter_mm", 0.0)) + 1e-9:
                notes.append(f"点钻 Ø{ds:g}：点钻刀 {st_['id']} 的刀尖直径不小于锥口直径，没点")
                continue
            add("spot", f"点钻 Ø{ds:g}", st_, {"holes": hl, "d": ds})
    if drill:
        import FreeCAD
        from Path.Base import Drillable

        doc = FreeCAD.newDocument("WenQuestCamHoles")
        try:
            o = doc.addObject("Part::Feature", "P")
            o.Shape = shape
            doc.recompute()
            can: dict = {}                      # FreeCAD 认为能钻的面：直径 → 面名
            for h in Drillable.getDrillableTargets(o):
                can.setdefault(round(2 * o.Shape.getElement(h[1]).Surface.Radius, 4), set()).add(h[1])
        finally:
            from freecad_addon.fc import tempdoc

            tempdoc.close(doc)   # 撤销步骤进行中先不关（ADR-0234）
        # 钻哪些孔按问渠的孔表（主孔直径）定，Drillable 只用来核对 FreeCAD 能不能钻（30-⑧：沉孔的 Ø11 圆柱不是要钻的孔）
        for dd in sorted({h["d"] for h in hs_up}):
            grp = [h for h in hs_up if abs(h["d"] - dd) < 1e-3]
            rr = ream_route(dd)
            if rr and rr[1] is None:
                lo, hi = P.ream_stock(dd)
                notes.append(f"孔 Ø{dd:g}：刀具库有铰刀 {rr[0]['id']}，但没有铰前钻头（余量 {lo * P.REAM_WINDOW[0]:.2f} ~ "
                             f"{hi * P.REAM_WINDOW[1]:.2f}），按原来的办法加工、不铰")
            elif rr:                            # 铰孔路线（ADR-0288）：小一号的钻头钻 → 铰刀铰到尺寸
                rt, tp = rr
                pre = float(tp["diameter_mm"])
                ext = pre / 2 / math.tan(math.radians(float(tp.get("tip_angle_deg") or 118.0) / 2))
                add("holes", f"钻孔 Ø{pre:g}（铰 Ø{dd:g} 前）", tp,
                    {"holes": [(h["x"], h["y"], mouth(h), h["z_bottom"] - top - (ext if h["through"] else 0.0)) for h in grp], "d": pre})
                add("ream", f"铰孔 Ø{dd:g}", rt, {"holes": ream_holes(grp), "d": dd})
                card[-1]["reason"] = (f"刀具库有 Ø{dd:g} 铰刀：先钻 Ø{pre:g}（余量 {dd - pre:.2f}），再铰（G85）；"
                                      "模型不带公差，要不要铰请人确认")
                card[-1]["status"] = "unknown"
                continue
            t = next((t for t in lib["tools"] if t["kind"] == "drill" and abs(t.get("diameter_mm", -1) - dd) < 1e-6), None)
            if t is None:                       # 没有这个直径的钻头：用平底立铣刀螺旋铣孔（刀径在孔径一半到孔径之间）
                em = helix_mill(dd)
                if em is None:
                    left = [h for h in grp if not (pocket and not h["through"] and h["tip"] is None)]   # 平底盲孔已按型腔铣
                    if left:
                        notes.append(f"孔 Ø{dd:g}：刀具库里没有这个直径的钻头，也没有刀径在 Ø{dd / 2:g} ~ Ø{dd:g} 之间的平底立铣刀，没编程")
                    continue
                holes_h = []
                for h in grp:                   # 孔口（沉孔先铣了从沉孔底起）到孔底；通孔多铣 0.5 mm 铣透
                    ze = mouth(h)
                    zb = h["z_bottom"] - top - (0.5 if h["through"] else 0.0)
                    holes_h.append((h["x"], h["y"], ze, ze - zb))
                add("helix", f"螺旋铣孔 Ø{dd:g}", em, {"holes": holes_h, "d": dd, "title": f"螺旋铣孔 Ø{dd:g}"})
                continue
            fc_faces = can.get(round(dd, 4), set())
            mine = {f for h in grp for f in h["faces"]}
            ok = sorted(mine & fc_faces)
            refused = [h for h in grp if not set(h["faces"]) & fc_faces]
            if own_drill and refused:           # 问渠按孔表直接钻（ADR-0209）：孔口最高处起 R 平面，钻尖到孔底；通孔多钻一个钻尖长
                tip = float(t.get("tip_angle_deg") or 118.0)
                ext = dd / 2 / math.tan(math.radians(tip / 2))
                add("holes", f"钻孔 Ø{dd:g}", t, {"holes": [(h["x"], h["y"], mouth(h), h["z_bottom"] - top - (ext if h["through"] else 0.0))
                                                           for h in refused], "d": dd})
            else:
                for h in refused:
                    notes.append(f"孔 Ø{dd:g}（{h['x']:g}, {h['y']:g}）：FreeCAD 判为不能钻，没编程（未知）")
            if not ok:
                continue
            # FreeCAD 同直径能钻的面里有不在本装夹孔表里的（例如只从底面开口的孔）：按面点选，只钻表里的
            add("holes", f"钻孔 Ø{dd:g}", t, {} if fc_faces <= mine else {"faces": ok})
    if ream and not drill:                      # 单加“铰孔”（ADR-0288）：有同径铰刀的孔，铰前的钻孔另加
        for dd in sorted({h["d"] for h in hs_up}):
            rt = tool_of("reamer", dd)
            if rt is not None:
                add("ream", f"铰孔 Ø{dd:g}", rt, {"holes": ream_holes([h for h in hs_up if abs(h["d"] - dd) < 1e-3]), "d": dd})
    if fine_bore:                               # 精镗孔（ADR-0288）：铣床镗刀（kind = bore，写 diameter_mm = 调好的镗孔直径）
        for dd in sorted({h["d"] for h in hs_up}):
            bt = tool_of("bore", dd)
            grp = [h for h in hs_up if abs(h["d"] - dd) < 1e-3]
            if bt is None:
                notes.append(f"孔 Ø{dd:g}：刀具库里没有调到这个直径的镗刀（kind = bore，diameter_mm = {dd:g}），没加精镗")
                continue
            add("fine_bore", f"精镗孔 Ø{dd:g}", bt, {"holes": ream_holes(grp), "d": dd})
    if back_bore:                               # 背镗（ADR-0293）：通孔底面的沉孔，镗刀 kind = bore、diameter_mm = 沉孔直径
        grps: dict = {}
        for h in hs_up:
            if h["through"] and h.get("bcbore"):
                b = h["bcbore"]
                grps.setdefault((b["d"], h["d"], b["depth"]), []).append(h)
        for (bd, td, dep), grp in sorted(grps.items()):
            bt = tool_of("bore", bd)
            if bt is None:
                notes.append(f"底面沉孔 Ø{bd:g}：刀具库里没有调到这个直径的镗刀（kind = bore，diameter_mm = {bd:g}），没加背镗")
                continue
            add("back_bore", f"背镗 Ø{bd:g} 深 {dep:g}", bt,
                {"holes": [(h["x"], h["y"], h["z_top"] - top, h["bcbore"]["z_under"] - top) for h in grp],
                 "d": bd, "thru_d": td, "depth": dep})
    if (drill or holes) and other_holes_note:   # 这次（+Z）装夹做不了的孔：写进说明，不静默漏掉（30-②③）
        for h in hs_all:
            if h["approach"] == "+Z":
                continue
            if h["approach"] == "-Z":
                notes.append(f"未知：孔 Ø{h['d']:g}（{h['x']:g}, {h['y']:g}）只在底面开口，要从底面（−Z）进刀、翻面装夹，本装夹没编程")
            else:
                notes.append(f"未知：孔 Ø{h['d']:g}（{h['x']:g}, {h['y']:g}）两端都不开口，本装夹没编程")
        for sh in side_holes(shape):
            p_, a_ = sh["point"], sh["dir"]
            if sh["axis"]:
                notes.append(f"未知：孔 Ø{sh['d']:g}（轴线沿 {sh['axis']}，过 {p_[0]:g}, {p_[1]:g}, {p_[2]:g}）不沿 Z，"
                             "本装夹没编程；要另一次装夹或倾斜面（3+2）")
            else:
                notes.append(f"未知：孔 Ø{sh['d']:g}（轴线方向 {a_[0]:g}, {a_[1]:g}, {a_[2]:g}，过 {p_[0]:g}, {p_[1]:g}, {p_[2]:g}）"
                             "不沿 Z，本装夹没编程；要另一次装夹或倾斜面（3+2）")
    if surface or waterline:                    # 曲面精铣：最大的球头刀，行距 / 等高步距按目标残留高度
        balls = [t for t in lib["tools"] if t["kind"] == "ball_endmill" and "diameter_mm" in t]
        if not balls:
            notes.append("曲面精铣：刀具库里没有球头刀")
        else:
            t = max(balls, key=lambda t: t["diameter_mm"])
            s_, dz_, sn = surface_steps(shape, t["diameter_mm"] / 2, surface, waterline)
            notes += sn
            if surface:
                add("surface", "曲面平行精铣", t, {"step_over_pct": round(100 * s_ / t["diameter_mm"], 2)})
            if waterline:
                add("waterline", "曲面等高精铣", t, {"step_down_mm": round(dz_, 3)})
    if rough3d or rest3d:                       # 三维开粗 / 残料开粗（ADR-0167）：开粗取最大的平底刀，残料取不大于它一半的最大平底刀（没有就取比它小的最大的，ADR-0182）
        if not ends:
            notes.append("三维开粗：刀具库里没有平底立铣刀")
        else:
            big = max(ends, key=lambda t: t["diameter_mm"])
            if rough3d:
                add("rough3d", "三维开粗", big, {"step_over_pct": 20.0})
            if rest3d:
                half = [t for t in ends if t["diameter_mm"] <= big["diameter_mm"] / 2 + 1e-9]   # ADR-0182：残料刀不大于开粗刀一半
                small = half or [t for t in ends if t["diameter_mm"] < big["diameter_mm"] - 1e-9]
                if not small:
                    notes.append(f"三维残料开粗：刀具库里没有比 Ø{big['diameter_mm']:g} 小的平底立铣刀")
                else:
                    t2 = max(small, key=lambda t: t["diameter_mm"])
                    ap2 = min(1.0, 0.25 * t2["diameter_mm"])
                    add("rest3d", "三维残料开粗", t2, {"step_over_pct": 20.0})
                    ops[-1]["step_down_mm"] = ap2         # 残料层深取小：大刀留下的台阶都要铣到（层深 1 mm 或 1/4 刀径）
    if steep_shallow or scallop or pencil or rest_finish or spiral or radial or parallel or zlevel or project or flowline or blend:   # 平行（ADR-0263）、等高（ADR-0264）同选刀； 三维精加工四件套（螺旋、放射 ADR-0231 同选刀）（ADR-0168）：最大的球头刀精加工，残料精加工、清根用比它小的
        balls = sorted((t for t in lib["tools"] if t["kind"] == "ball_endmill" and "diameter_mm" in t), key=lambda t: t["diameter_mm"])
        if not balls:
            notes.append("三维精加工：刀具库里没有球头刀")
        else:
            # 按零件的内凹圆角选刀（ADR-0173）：原来取最大 / 小一号 / 最小的球头刀，与零件形状无关
            ch = finish3d_tools(balls, concave_radii(shape))
            big = ch["finish"]
            notes += [f"三维精加工选刀：{w}" for w in ch["why"]]
            if steep_shallow:
                add("steep_shallow", "陡缓分区精加工", big, {})
            if scallop:
                add("scallop", "等残高精加工", big, {})
            if parallel:
                add("parallel", "平行精加工", big, {})
            if zlevel:
                add("zlevel", "等高精加工", big, {})
            if project:                               # 投影精加工（ADR-0363）：多半是曲面上刻线，用最小的球头刀
                add("project", "投影精加工", balls[0], {})
            if flowline:                              # 流线精加工（ADR-0364）：同精加工刀
                add("flowline", "流线精加工", big, {})
            if blend:                                 # 混合精加工（ADR-0370）：同精加工刀
                add("blend", "混合精加工", big, {})
            if spiral:
                add("spiral", "螺旋精加工", big, {})
            if radial:
                add("radial", "放射精加工", big, {})
            if rest_finish:
                if ch["rest"]:
                    for k, t in enumerate(ch["rest"]):
                        add("rest_finish", "三维残料精加工" + (f"（第 {k + 1} 级）" if len(ch["rest"]) > 1 else ""), t, {})
                else:
                    small = [t for t in balls if t["diameter_mm"] < big["diameter_mm"] - 1e-9]
                    if small:
                        add("rest_finish", "三维残料精加工", small[-1], {})
                        notes.append(f"三维残料精加工：零件上没读出比 Ø{big['diameter_mm']:g} 的半径还小的内凹圆角，按小一号的球头刀起草，请核对")
                    else:
                        notes.append(f"三维残料精加工：刀具库里没有比 Ø{big['diameter_mm']:g} 小的球头刀")
            if pencil:
                add("pencil", "清根", ch["pencil"] or big, {})
    if flat:                                    # 平坦区精加工（ADR-0188，书 15 章⑤）：最大的圆鼻刀；没有就最大的平底刀（平面上一样不留残高）
        bulls = [t for t in lib["tools"] if t["kind"] == "bull_endmill" and "diameter_mm" in t and "corner_radius_mm" in t]
        flats = [t for t in lib["tools"] if t["kind"] == "flat_endmill" and "diameter_mm" in t]
        if not bulls and flats:
            notes.append("平坦区精加工：刀具库里没有写了刀尖圆角的圆鼻刀，用最大的平底刀（真平面上一样不留残高；有缓坡时行距会很小）")
        if bulls or flats:
            add("flat", "平坦区精加工", max(bulls or flats, key=lambda t: t["diameter_mm"]), {})
            for o in ops:
                if o.get("type") == "steep_shallow":
                    o["flat_deg"] = 0.1         # 平坦处（真平面）让给平坦区工序（同 cam_objects.FLAT_DEG）
        else:
            notes.append("平坦区精加工：刀具库里没有圆鼻刀，也没有平底刀")
    if holes:                                   # 钻孔以后：锪孔口 → 攻丝（ADR-0106 Q3b）；沉孔已在钻孔前铣（ADR-0292 ②）
        for ho in hops:
            if ho["kind"] == "cbore":
                continue
            if ho["kind"] == "tap" and not taps and ho.get("src") != "model":   # 推测的螺纹孔：起草不自动加攻丝，写进说明，人确认后“新建工序 → 攻丝”
                notes.append(ho["guess"] + "；" + "要攻丝就在“新建工序”里加“攻丝”")
                continue
            if ho["kind"] == "thread_mill" and not thread_mill:      # 铣螺纹同理：只在“新建工序 → 铣螺纹”时加
                continue
            if ho["tool"] is None:
                notes.append(ho["note"])
                continue
            add(ho["kind"], ho["title"], ho["tool"], {"holes": ho["holes"], "d": ho["d"], "title": ho["title"],
                                                      **({"pitch": ho["pitch"]} if "pitch" in ho else {}),
                                                      **({"hand": ho["hand"]} if "hand" in ho else {})})
            if ho["note"]:
                card[-1]["reason"] = ho["note"]
                if ho["kind"] in ("tap", "thread_mill") and ho.get("guess"):
                    card[-1]["status"] = "unknown"          # 推测的螺纹孔：一定要人确认（模型孔特征标的不算推测，ADR-0312）
    if thread_ext:                              # 铣外螺纹（ADR-0294）：推测的，只在“新建工序 → 铣外螺纹”时加
        for bo in boss_thread_ops(shape, lib):
            if bo["tool"] is None:
                notes.append(bo["note"])
                continue
            add("thread_ext", bo["title"], bo["tool"], {"holes": bo["holes"], "d": bo["d"], "title": bo["title"], "pitch": bo["pitch"]})
            card[-1]["reason"] = bo["note"]
            card[-1]["status"] = "unknown"         # 推测的外螺纹：一定要人确认
    if chamfer:                                 # 顶边倒角：倒角刀沿边走（FreeCAD Deburr），同宽同角的一道工序
        groups: dict = {}
        for c in chamfer_faces(shape):
            if c["slant"] > CHAMFER_MAX_SLANT:       # 大斜面不是倒角（ADR-0388）
                notes.append(f"{c['face']} 是斜面（斜长 {c['slant']:g} mm），不当倒角：有回转轴时按斜面建装夹面铣，三轴用曲面精铣")
                continue
            groups.setdefault((c["width"], c["angle"]), []).append(c["face"])
        for (w, ang), faces in sorted(groups.items()):
            t = next((t for t in lib["tools"] if t["kind"] == "chamfer_mill" and abs(float(t.get("tip_angle_deg", -1)) - ang) < 0.5), None)
            if t is None:
                notes.append(f"倒角 {w:g}×{ang / 2:g}°：刀具库里没有锥角 {ang:g}° 的倒角刀，没编程")
                continue
            add("chamfer", f"倒角 {w:g}×{90 - ang / 2:g}°", t, {"faces": faces, "width": w})
    if not ops:                                 # 起草不出来时把具体原因说出来（ADR-0173：原来只报“没找到型腔”，真正原因在说明里）
        raise CamDocError("；".join(notes) if notes else "没有可以加工的：零件上没找到型腔、也没选外轮廓和钻孔")
    return {"ops": ops, "card": card, "notes": notes}


def _cut(tool, iso, kind=None):
    """刀具样本里这个材料组、这道工序工况的参数（ADR-0162 T1：面铣、铣槽不借侧铣的条目）"""
    from analysis.cam import tools as TL

    return TL.cutting_for(tool, iso, TL.operation_for(kind))
