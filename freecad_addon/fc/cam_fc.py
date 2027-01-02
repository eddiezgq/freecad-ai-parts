"""问渠CAM：2.5 轴铣用 FreeCAD 自带的 CAM 工作台出刀路（ADR-0104 第 2 节“刀路”块，C1）。

FreeCAD CAM 的 2.5 轴铣（型腔、外轮廓、钻孔）成熟，直接用它算刀路；但**不用它的后处理**：
它的刀路命令（Path.Command）在这里换成问渠CAM 的中间格式（工序 → 刀具、转速、动作表），交给 `analysis.cam.run` 的 program 模式，
走同一套切削仿真、整机仿真、后处理与回读比对（ADR-0104 安全底线）。

- 型腔：零件上所有朝上的、低于顶面的平面当型腔底（PocketShape）；
- 外轮廓：整个零件外轮廓（Profile，外侧）；
- 钻孔：FreeCAD 找出能钻的孔（Drillable），只取直径等于钻头直径的（Drilling，G81 / G83 换成我们的钻孔动作）；通孔多钻一个钻尖长。
程序坐标：XY 与零件相同，Z0 在零件顶面（FreeCAD 里是零件的最高点）。
刀具从 cam-tool/1 刀具库来：平底立铣刀用 FreeCAD 的 endmill 形状，钻头用 drill 形状，只把直径、刃长、柄径、总长、钻尖角传过去。
FreeCAD 1.0 在没有界面时，作业里有多把刀会在新建工序时报错（findToolController 要弹窗问用户），所以先建工序、再加刀、最后指定。
"""

from __future__ import annotations

import contextlib
import itertools
import math
from pathlib import Path

SHAPES = {"flat_endmill": "endmill.fcstd", "bull_endmill": "bullnose.fcstd", "ball_endmill": "ballend.fcstd",
          "drill": "drill.fcstd", "chamfer_mill": "chamfer.fcstd", "face_mill": "endmill.fcstd"}
ARC_DEG = 5.0      # 圆弧拆成直线段，每段不超过 5°
ARC_SAG = 0.002    # 而且弦高不超过 0.002 mm：大半径的圆弧按 5° 拆，弦在圆弧里面最多 R·(1 − cos 2.5°)，R60 就切进 0.057（三维比对查出来的）
AREA_ACCURACY = 0.001     # FreeCAD 偏置（Path.Area）的精度与离散弦高：显式设，不跟界面或上一次运行的状态走（书 10 章③、13 章②；
AREA_DEFLECTION = 0.001   # FreeCAD 缺省 0.01 时轮廓过切 0.01–0.03 mm）。算完恢复原值，用的值写进程序（fc_precision）
SURF_DEFLECTION = 0.0025  # 曲面工序（Surface、Waterline）三角化的线性偏差：目标误差 0.01 的 1/4（书 14 章②，缺省 0.01 时球冠等高过切 0.006）


class CamFcError(ValueError):
    pass


def _bit(tool: dict, doc=None):
    """cam-tool/1 刀具 → FreeCAD 刀具。FreeCAD 1.1 换了刀具系统（Path.Tool.toolbit：ToolBit.from_shape_id 再 attach_to_doc），
    1.0 用 Path.Tool.Bit.Factory；有新的用新的（书 10 章①）。属性按有没有设，圆鼻刀 1.1 叫 CornerRadius、1.0 叫 FlatRadius（书 5 章⑤）"""
    shape = SHAPES.get(tool["kind"])
    if shape is None:
        raise CamFcError(f"刀具 {tool['id']} 的种类 {tool['kind']} 在 2.5 轴铣里还不支持")
    try:
        from Path.Tool.toolbit import ToolBit
    except ImportError:
        ToolBit = None
    if ToolBit is not None and hasattr(ToolBit, "from_shape_id"):
        import FreeCAD

        bit = ToolBit.from_shape_id(shape).attach_to_doc(doc=doc or FreeCAD.ActiveDocument)
        bit.Label = tool["id"]
    else:
        import Path.Tool.Bit as PathToolBit

        bit = PathToolBit.Factory.Create(tool["id"], PathToolBit.findToolShape(shape))
    bit.Diameter = float(tool["diameter_mm"])
    for k, prop in (("flute_length_mm", "CuttingEdgeHeight"), ("overall_length_mm", "Length"),
                    ("shank_diameter_mm", "ShankDiameter"), ("tip_angle_deg", "TipAngle")):
        if k in tool and hasattr(bit, prop):
            setattr(bit, prop, float(tool[k]))
    if tool["kind"] == "chamfer_mill":           # 倒角刀：FreeCAD 的锥角叫 CuttingEdgeAngle、刀尖平头叫 TipDiameter（缺省 60° / Ø5，不能用缺省）
        bit.CuttingEdgeAngle = float(tool["tip_angle_deg"])
        bit.TipDiameter = float(tool.get("tip_diameter_mm", 0.0))
    if tool["kind"] == "bull_endmill" and "corner_radius_mm" in tool:
        if hasattr(bit, "CornerRadius"):
            bit.CornerRadius = float(tool["corner_radius_mm"])
        elif hasattr(bit, "FlatRadius"):
            bit.FlatRadius = float(tool["diameter_mm"]) / 2 - float(tool["corner_radius_mm"])
    return bit


def _zigzag_offset(op) -> None:
    """之字形 + 最后贴壁一圈：FreeCAD 1.1 把 OffsetPattern 改名 ClearingPattern（书 10 章①）"""
    for name in ("ClearingPattern", "OffsetPattern"):
        if hasattr(op, name):
            if "ZigZagOffset" in op.getEnumerationsOfProperty(name):
                setattr(op, name, "ZigZagOffset")
            else:                                # 26.3 起拆成“之字形 + 一道贴壁”；旧文件升级时 FreeCAD 自己也这样换算
                setattr(op, name, "ZigZag")
                op.FinishingPasses, op.FinishingOffset = 1, 0.0
            return
    raise CamFcError("这个 FreeCAD 版本的工序没有 ClearingPattern / OffsetPattern 属性")


def pocket_floors(shape, top: float) -> list[str]:
    """型腔底：朝上、低于顶面的平面。孔上的平面不算（ADR-0106 Q3b；书第 30 章 30-④）：
    边全是以某个孔的轴为圆心的整圆的平面——沉孔的环形底面（沉孔另有工序）、平底盲孔的孔底（归孔，钻孔或螺旋铣孔做）。"""
    from freecad_addon.fc import cam_doc

    axes = [(h["x"], h["y"]) for h in cam_doc.mill_holes(shape)]
    out = []
    for i, f in enumerate(shape.Faces):
        if type(f.Surface).__name__ != "Plane":
            continue
        n = f.normalAt(*f.ParameterRange[0::2])
        if n.z > 1 - 1e-9 and shape.BoundBox.ZMin + 1e-6 < f.BoundBox.ZMax < top - 1e-6:
            if axes and _on_hole(f, axes):
                continue
            out.append(f"Face{i + 1}")
    return out


DEPTH_GROUP_TOL = 1e-4      # 型腔底面按深度分组（ADR-0276）：高度差不超过它算同一深度


def open_edges(shape, face: str, length: float, tol: float = 1e-6) -> list[str]:
    """型腔底面外边界上的开放边（ADR-0277）：边外侧没有高出底面的料，刀可以从这边铣出去。
    判法：只认直线边；从边往外 length 宽、从底面到零件顶面的长条和零件不相交（体积 < tol）——
    封闭边外面是墙（长条整个在墙里），开放边外面是空的或比底面低。返回 FreeCAD 型腔扩展要的边名 EdgeN。"""
    import FreeCAD
    import Part

    f = shape.getElement(face)
    z = f.BoundBox.ZMax
    top = shape.BoundBox.ZMax
    names = {}
    for i, e in enumerate(shape.Edges):
        names.setdefault(e.hashCode(), []).append((i, e))
    out = []
    for e in f.OuterWire.Edges:
        if type(e.Curve).__name__ not in ("Line", "LineSegment") or e.Length < tol:
            continue
        a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
        d = b - a
        n = FreeCAD.Vector(d.y, -d.x, 0)
        n.normalize()
        mid = (a + b) * 0.5
        if f.isInside(mid + n * 1e-3, 1e-7, True):   # 法向朝底面里了，翻过来朝外
            n = -n
        strip = Part.Face(Part.makePolygon([a, b, b + n * length, a + n * length, a]))
        strip.translate(FreeCAD.Vector(0, 0, 1e-4))       # 稍抬一点，不算底面那层贴合
        if top - z - 2e-4 > 0 and strip.extrude(FreeCAD.Vector(0, 0, top - z - 2e-4)).common(shape).Volume > tol:
            continue
        idx = [i for i, g in names.get(e.hashCode(), []) if g.isSame(e)]
        if idx:
            out.append(f"Edge{idx[0] + 1}")
    return out


def floor_groups(shape, floors: list[str]) -> list[list[str]]:
    """型腔底面按深度分组，浅的在前（ADR-0276）：FreeCAD PocketShape 把选中的底面都挪到同一个最终深度
    （PocketShape.py：h.translate(FinalDepth − h.ZMin)），深浅不一的型腔一起给它，深的只铣到浅的那层。
    每组单独建一个型腔工序，各自按本组底面定最终深度"""
    zs = sorted({round(shape.getElement(n).BoundBox.ZMax / DEPTH_GROUP_TOL) for n in floors}, reverse=True)
    return [[n for n in floors if round(shape.getElement(n).BoundBox.ZMax / DEPTH_GROUP_TOL) == z] for z in zs]


def hole_floor(shape, x: float, y: float, top: float) -> str | None:
    """孔 (x, y) 的平底（朝上、只有一圈圆边、圆心在孔轴上的平面）的面名；没有（通孔、钻尖底）为 None"""
    for i, f in enumerate(shape.Faces):
        if type(f.Surface).__name__ != "Plane" or len(f.Edges) != 1:
            continue
        n = f.normalAt(*f.ParameterRange[0::2])
        if n.z > 1 - 1e-9 and f.BoundBox.ZMax < top - 1e-6 and _on_hole(f, [(x, y)]):
            return f"Face{i + 1}"
    return None


def tip_fits(shape, face: str, tip_angle_deg: float = 118.0) -> bool:
    """孔的圆柱面下面放得下整个钻尖（孔底往下一个钻尖锥的范围里没有料）→ 可以多钻一个钻尖长、孔底整圈钻透。
    孔口开在哪个高度都算：开在台阶面上的通孔（底面比零件最低面高）原来按“孔底 = 零件最低面”判，少钻一个钻尖长，没钻穿。"""
    import FreeCAD
    import Part

    f = shape.getElement(face)
    r = f.Surface.Radius
    L = r / math.tan(math.radians(tip_angle_deg / 2))
    c, bb = f.Surface.Center, f.BoundBox
    cone = Part.makeCone(0.0, r, L, FreeCAD.Vector(c.x, c.y, bb.ZMin - L))
    return shape.common(cone).Volume <= 1e-6 * cone.Volume


def _on_hole(face, axes) -> bool:
    """平面的边全是圆、圆心都在同一个孔的轴上：孔底或沉孔底"""
    cs = []
    for e in face.Edges:
        if type(e.Curve).__name__ != "Circle":
            return False
        cs.append((e.Curve.Center.x, e.Curve.Center.y))
    return any(all(abs(cx - x) < 1e-3 and abs(cy - y) < 1e-3 for cx, cy in cs) for x, y in axes)


OWN = ("csink", "tap", "cbore", "chamfer", "thread_mill", "helix", "engrave", "spot", "ream", "fine_bore", "back_bore", "thread_ext", "chain")   # 问渠自己出刀路的工序（FreeCAD CAM 1.0 没有攻丝；锪孔口、沉孔按孔特征直接算；
                                             # 倒角 FreeCAD Deburr 遇到型腔口的倒角算不出来，改为按倒角面自己算）
SURF_SAMPLE = 0.05       # 曲面刀路的采样间距（mm）：等高线的位置按它取整，0.25 时 20° 斜面上多留 0.09（ADR-0106 Q3c 评估）
CHAMFER_EXTRA = 0.5      # 倒角刀刀尖比倒角底边再低 0.5 mm，不用刀尖切


def sim_tool(t: dict, n: int) -> dict:
    """cam-tool/1 刀具 → 中间格式程序里的刀（仿真用的种类、直径；丝锥的螺距，倒角刀的锥角、刀尖直径）"""
    kind = {"drill": "drill", "tap": "tap", "chamfer_mill": "chamfer", "thread_mill": "thread_mill", "ball_endmill": "ballend",
            "probe": "probe"}.get(t["kind"], "endmill")      # 测头（ADR-0245）：d = 测针球直径，仿真按球头形状查碰、不切料
    out = {"n": n, "name": t.get("name", t["id"]), "d": float(t["diameter_mm"]), "kind": kind}
    if kind == "tap":
        out["pitch"] = float(t["pitch_mm"])
    if t["kind"] == "center_drill" and t.get("tip_angle_deg"):          # 点钻刀（ADR-0288）：按锥形刀仿真（同倒角刀）
        kind = out["kind"] = "chamfer"
    if t["kind"] == "bull_endmill" and t.get("corner_radius_mm"):       # 牛鼻刀按圆角仿真（ADR-0167：三维开粗用牛鼻刀时不误报过切）
        out["kind"], out["corner_r"] = "bullnose", float(t["corner_radius_mm"])
    if t["kind"] == "taper_endmill":                                     # 锥度立铣刀（ADR-0188）：刀尖直径 + 半锥角
        out["kind"], out["half_angle"] = "taper", float(t["taper_half_angle_deg"])
        if t.get("flute_length_mm"):
            out["L"] = float(t["flute_length_mm"])
        if t.get("corner_radius_mm"):
            out["corner_r"] = float(t["corner_radius_mm"])
    if t["kind"] == "barrel_endmill":                                    # 圆弧段刀具（ADR-0259）
        out.update(kind="barrel", form=t["barrel_form"], seg_r=float(t["segment_radius_mm"]), corner_r=float(t["corner_radius_mm"]),
                   L=float(t["flute_length_mm"]))
        if t.get("barrel_taper_deg"):
            out["taper"] = float(t["barrel_taper_deg"])
    if kind == "chamfer":
        out["angle"] = float(t["tip_angle_deg"])
        out["tip_d"] = float(t.get("tip_diameter_mm", 0.0))
    if t.get("flutes"):                       # 齿数、钻尖角：程序模式算切削功率、扭矩用（M49 P1 包 C，书 F.11.3 第 2 条）
        out["flutes"] = int(t["flutes"])
    if kind == "drill" and t.get("tip_angle_deg"):
        out["tip_angle_deg"] = float(t["tip_angle_deg"])
    return out


def chamfer_moves(shape, faces, tool: dict, f: float, f_plunge: float, safe: float = 5.0, seg: float = ARC_SAG) -> list[dict]:
    """倒角（ADR-0106 Q3b）：倒角面的下边（与竖直壁相交的那圈）往空的一侧偏 (刀尖半径 + 多下的深度·tan(半锥角))，
    刀尖低于倒角底边 CHAMFER_EXTRA，锥面正好贴着倒角面。外轮廓往外偏，型腔口往里偏（按下边内侧是不是实体判断）。
    圆弧按弦高 seg 拆成直线。程序坐标 Z0 在零件顶面。"""
    import FreeCAD
    import Part

    top = exact_bbox(shape).ZMax                 # 零件顶面 = 程序 Z0：按几何精确算（B 样条面的 BoundBox 偏大，ADR-0248 例子 06 查出）
    half = math.radians(float(tool["tip_angle_deg"]) / 2)
    r0 = float(tool.get("tip_diameter_mm", 0.0)) / 2
    fs = [shape.getElement(n) for n in faces]
    zb = min(f_.BoundBox.ZMin for f_ in fs)
    if float(tool["diameter_mm"]) / 2 < r0 + (CHAMFER_EXTRA + top - zb) * math.tan(half) - 1e-9:
        raise CamFcError(f"倒角刀 Ø{tool['diameter_mm']:g} 不够大：锥面盖不住整个倒角")
    low = [e for f_ in fs for e in f_.Edges if abs(e.BoundBox.ZMin - zb) < 1e-6 and abs(e.BoundBox.ZMax - zb) < 1e-6]
    if not low:
        raise CamFcError("倒角：找不到倒角面的下边")
    off = r0 + CHAMFER_EXTRA * math.tan(half)
    mv = [{"t": "comment", "text": f"倒角：倒角刀 {tool['tip_angle_deg']:g}°，刀尖低于倒角底边 {CHAMFER_EXTRA:g}"}]
    for edges in Part.sortEdges(low):
        w = Part.Wire(edges)
        if not w.isClosed():
            raise CamFcError("倒角面的下边不是封闭的一圈（只倒了一部分边），还不支持")
        e0 = w.Edges[0]
        p = e0.valueAt((e0.FirstParameter + e0.LastParameter) / 2)
        t = e0.tangentAt((e0.FirstParameter + e0.LastParameter) / 2)
        n = FreeCAD.Vector(-t.y, t.x, 0).normalize()
        face = Part.Face(w)
        inward = n if face.isInside(p + n * 0.01, 1e-6, True) else -n        # 指向这圈里面
        solid_inside = shape.isInside(p + inward * 0.01 + FreeCAD.Vector(0, 0, -0.01), 1e-6, True)
        ow = w.makeOffset2D(off if solid_inside else -off, 0, False, False, False)
        pts = ow.discretize(Deflection=seg)
        z = zb - CHAMFER_EXTRA - top
        p0 = pts[0]
        mv += [{"t": "rapid", "x": p0.x, "y": p0.y, "z": safe}, {"t": "rapid", "x": p0.x, "y": p0.y, "z": z + 2.0},
               {"t": "feed", "x": p0.x, "y": p0.y, "z": z, "f": f_plunge}]
        mv += [{"t": "feed", "x": q.x, "y": q.y, "z": z, "f": f} for q in pts[1:]]
        mv += [{"t": "feed", "x": p0.x, "y": p0.y, "z": z, "f": f}, {"t": "rapid", "x": p0.x, "y": p0.y, "z": safe}]
    return mv


DEBURR_WIDTH = 0.3       # 去毛刺缺省倒角宽 mm（在上面那个平面上量；C0.3，图纸“锐边倒钝”的常见值）


def deburr_edges_info(shape, names) -> list[dict]:
    """去毛刺（ADR-0382）：点选的边逐条判——水平边（Z 不变）、上面是朝上的水平面、下面是竖直壁、凸边（壁外侧下方是空的）。
    → [{"name", "edge", "z", "n"（壁朝外的水平法向，边中点）}]；不满足的报 CamFcError 说明哪条、为什么"""
    import FreeCAD
    import Part

    out = []
    for nm in names:
        e = shape.getElement(nm)
        if e.BoundBox.ZLength > 1e-6:
            raise CamFcError(f"去毛刺：{nm} 不是水平边（三轴去毛刺只做水平边；斜面上的边用倾斜面装夹）")
        u = (e.FirstParameter + e.LastParameter) / 2
        p = e.valueAt(u)
        up, wall = None, None
        for f in shape.ancestorsOfType(e, Part.Face):
            uv = f.Surface.parameter(p)
            n = f.normalAt(*uv)
            if n.z > 1 - 1e-6:
                up = f
            elif abs(n.z) < 1e-6:
                wall = n
        if up is None or wall is None:
            raise CamFcError(f"去毛刺：{nm} 不是“上面水平、下面竖直”的边（壁不竖直或上面不是朝上的平面）")
        wn = FreeCAD.Vector(wall.x, wall.y, 0).normalize()
        if shape.isInside(p + wn * 0.02 - FreeCAD.Vector(0, 0, 0.02), 1e-7, True):
            raise CamFcError(f"去毛刺：{nm} 是凹边（壁外侧是实体），不是锐边")
        out.append({"name": nm, "edge": e, "z": float(p.z), "n": wn, "p": p})
    return out


def sharp_edges(shape) -> list[str]:
    """零件上三轴够得着的锐边（ADR-0382）：水平、上面朝上的水平面、下面竖直壁、凸边——外轮廓上边、凸台上边、孔口、型腔口"""
    out = []
    for i, e in enumerate(shape.Edges):
        if e.BoundBox.ZLength > 1e-6:
            continue
        try:
            deburr_edges_info(shape, [f"Edge{i + 1}"])
        except CamFcError:
            continue
        out.append(f"Edge{i + 1}")
    return out


DEBURR5_STEP = 1.0       # 五轴去毛刺沿边采样步长 mm（曲线边按它取点，直线边也按它取点：刀轴在弯边上逐点变）
DEBURR5_TURN_DEG = 3.0   # 弯边上相邻两点切向最多转多少度（小孔口那样的小圆，按长度取点太稀，刀轴一步转太多）


def _edge_faces(shape, e, nm):
    import Part

    fs = []
    for f in shape.ancestorsOfType(e, Part.Face):
        if not any(f.isSame(g) for g in fs):
            fs.append(f)
    if len(fs) != 2:
        raise CamFcError(f"五轴去毛刺：{nm} 不是两个面的交线（缝合边或自由边）")
    return fs


def _face_normal(f, p):
    uv = f.Surface.parameter(p)
    return f.normalAt(*uv)


def deburr5_edge_ok(shape, nm) -> None:
    """五轴去毛刺的边（ADR-0386）：两个面的交线、凸边（两面法向之和的方向外侧是空的、内侧是实体）、不相切。不满足报 CamFcError"""
    import math as _m

    e = shape.getElement(nm)
    f1, f2 = _edge_faces(shape, e, nm)
    u = (e.FirstParameter + e.LastParameter) / 2
    p = e.valueAt(u)
    n1, n2 = _face_normal(f1, p), _face_normal(f2, p)
    if _m.degrees(n1.getAngle(n2)) < 10.0:
        raise CamFcError(f"五轴去毛刺：{nm} 两边的面几乎相切，不是锐边")
    b = n1 + n2
    b.normalize()
    c = n1 - n2                                   # 凸边两侧（n1 − n2、n2 − n1）都在料外，凹边都在料里；只看法向之和分不出凹边（槽底、盲孔底，ADR-0392）
    c.normalize()
    if shape.isInside(p + b * 0.02, 1e-7, True) or not shape.isInside(p - b * 0.02, 1e-7, True) \
            or shape.isInside(p + c * 0.02, 1e-7, True) or shape.isInside(p - c * 0.02, 1e-7, True):
        raise CamFcError(f"五轴去毛刺：{nm} 是凹边，不是锐边")


def spatial_sharp_edges(shape) -> list[str]:
    """零件上所有凸锐边（ADR-0386，五轴去毛刺用）：两个面的交线、凸、不相切；三轴去毛刺够得着的（sharp_edges）、
    碰到零件底面的（底面压在夹具上）不算"""
    flat = set(sharp_edges(shape))
    bottom = exact_bbox(shape).ZMin
    out = []
    for i, e in enumerate(shape.Edges):
        nm = f"Edge{i + 1}"
        if nm in flat or e.BoundBox.ZMax < bottom + 1e-6:      # 零件底面上的边：底面压在夹具上，这次装夹不倒
            continue
        try:
            deburr5_edge_ok(shape, nm)
        except CamFcError:
            continue
        out.append(nm)
    return out


def deburr5_chains(shape, names, top: float, step: float = DEBURR5_STEP) -> list[list[dict]]:
    """点选的边 → 五轴去毛刺的链（ADR-0386）：Part.sortEdges 连成链，每条边按 step 取点，每点给 p（程序坐标：Z 减去零件顶面 top）、
    t（边切向）、n1、n2（两个面朝外的法向）。边要过 deburr5_edge_ok"""
    import math as _m

    import Part

    byname = {}
    for nm in names:
        deburr5_edge_ok(shape, nm)
        byname[nm] = shape.getElement(nm)
    chains = []
    for grp in Part.sortEdges(list(byname.values())):
        samples, last = [], None
        for e_ in grp:                                # sortEdges 给的是复制（可能反向），按中点、长度认回原来的边
            mid = e_.valueAt((e_.FirstParameter + e_.LastParameter) / 2)
            nm = min(byname, key=lambda k: byname[k].distToShape(Part.Vertex(mid))[0] + abs(byname[k].Length - e_.Length))
            e = byname[nm]
            f1, f2 = _edge_faces(shape, e, nm)
            u0, u1 = e.FirstParameter, e.LastParameter
            if last is not None and (e.valueAt(u1) - last).Length < (e.valueAt(u0) - last).Length:
                u0, u1 = u1, u0
            turn = 0.0                                # 边切向一共转了多少度：弯边按每 DEBURR5_TURN_DEG 至少一个点（刀轴跟着平滑转）
            tp = None
            for k in range(33):
                tk = e.tangentAt(u0 + (u1 - u0) * k / 32)
                if tp is not None and tk.Length > 1e-12 and tp.Length > 1e-12:
                    turn += _m.degrees(tk.getAngle(tp))
                tp = tk
            n = max(2, _m.ceil(e.Length / step) + 1, _m.ceil(turn / DEBURR5_TURN_DEG) + 1)
            for k in range(n):
                u = u0 + (u1 - u0) * k / (n - 1)
                p = e.valueAt(u)
                t = e.tangentAt(u)
                n1, n2 = _face_normal(f1, p), _face_normal(f2, p)
                samples.append({"p": [p.x, p.y, p.z - top], "t": [t.x, t.y, t.z], "n1": [n1.x, n1.y, n1.z], "n2": [n2.x, n2.y, n2.z],
                                **({"joint": True} if k == 0 and samples else {})})   # 链上接头（换了一条边：两个面可能不一样）
            last = e.valueAt(u1)
        chains.append(samples)
    return chains


DEBURR_TESS = 0.02       # 查刀身碰零件用的网格弦高（mm）
DEBURR_SKIP = "去毛刺没倒全"      # 这句开头的注释：有边段没倒，工序说明里也写（regenerate_mill）


def deburr_body(shape, top: float, tool: dict, width: float):
    """倒角刀刀身对零件的碰撞检查（ADR-0392）；top：程序 Z0 在零件坐标里的高度"""
    import numpy as np

    from analysis.cam import deburr_clear as DC

    v, fc = shape.tessellate(DEBURR_TESS)
    tris = np.array([[p.x, p.y, p.z - top] for p in v])[np.array(fc)]
    return DC.Body(tris, width, float(tool["tip_angle_deg"]) / 2, float(tool.get("tip_diameter_mm", 0.0)) / 2, float(tool["diameter_mm"]),
                   DC.body_length(tool))


def deburr_moves(shape, names, tool: dict, width: float, f: float, f_plunge: float, safe: float = 5.0, seg: float = ARC_SAG) -> list[dict]:
    """去毛刺（ADR-0382，对标清单 A9）：点选的锐边（水平、上平下直的凸边，任意高度、开口或封闭的链）用倒角刀倒 width 宽。
    倒角刀半锥角 α：平面上倒 width，壁上倒 width / tanα；刀尖低于倒角底边 CHAMFER_EXTRA，XY 从边往壁外偏 r0 + CHAMFER_EXTRA·tanα
    （与 chamfer_moves 同一个关系：锥面正好贴着这条假想倒角面）。链按 Part.sortEdges 连，开口的链用 makeOffset2D 的开口偏置，
    偏哪边按壁朝外的法向定。程序坐标 Z0 在零件顶面。
    刀身会切进零件的那一段（锐边旁边有立壁，ADR-0392）不倒、刀路在那里断开，并加一句 DEBURR_SKIP 开头的注释；全都倒不了报错"""
    import Part

    from analysis.cam import deburr_clear as DC

    if width <= 0:
        raise CamFcError("去毛刺：倒角宽要大于 0")
    top = exact_bbox(shape).ZMax
    half = math.radians(float(tool["tip_angle_deg"]) / 2)
    r0 = float(tool.get("tip_diameter_mm", 0.0)) / 2
    wv = width / math.tan(half)
    if float(tool["diameter_mm"]) / 2 < r0 + width + CHAMFER_EXTRA * math.tan(half) - 1e-9:
        raise CamFcError(f"倒角刀 Ø{tool['diameter_mm']:g} 不够大：锥面盖不住 {width:g} 宽的倒角")
    info = {i["name"]: i for i in deburr_edges_info(shape, names)}
    off = r0 + CHAMFER_EXTRA * math.tan(half)
    mv = [{"t": "comment", "text": f"去毛刺：倒角刀 {tool['tip_angle_deg']:g}°，倒 {width:g} 宽"}]
    body = deburr_body(shape, top, tool, width)
    total = bad = 0.0
    for edges in Part.sortEdges([i["edge"] for i in info.values()]):
        zs = {round(e.BoundBox.ZMin, 6) for e in edges}
        if len(zs) != 1:
            raise CamFcError("去毛刺：一条链上的边要在同一高度")
        w = Part.Wire(edges)
        ref = min(info.values(), key=lambda i: min(i["edge"].distToShape(e)[0] for e in edges))   # 这条链上的一条点选边
        best = None
        straight = all(isinstance(e.Curve, Part.Line) for e in edges) and \
            all(abs(e.tangentAt(e.FirstParameter).cross(edges[0].tangentAt(edges[0].FirstParameter)).Length) < 1e-9 for e in edges)
        for sgn in (1.0, -1.0):
            if straight:                              # 一条直线（或共线的几段）定不出平面，makeOffset2D 不收：沿壁法向平移
                ow = w.translated(ref["n"] * (sgn * off))
            else:
                ow = None
                try:
                    ow = w.makeOffset2D(sgn * off, 0, False, not w.isClosed(), False)
                except Exception:                     # noqa: BLE001, S110  OCC 偏置失败（边太碎、自交）：换另一侧试，都不行下面报错
                    pass
                if ow is None:
                    continue
            d = ow.distToShape(Part.Vertex(ref["p"] + ref["n"] * off))[0]
            if best is None or d < best[0]:
                best = (d, ow)
        if best is None or best[0] > off * 0.5:
            raise CamFcError("去毛刺：这条链偏不出去（边太碎或自交），分开点选")
        ow = best[1]
        pts = ow.discretize(Deflection=seg)
        if ow.isClosed() and (pts[0] - pts[-1]).Length > 1e-6:
            pts.append(pts[0])
        z = zs.pop() - top - wv - CHAMFER_EXTRA
        fine = [pts[0]]                            # 直线段只有两个端点：按 1 mm 加密了逐点查
        for a_, b_ in itertools.pairwise(pts):
            n_ = max(1, math.ceil((b_ - a_).Length / DEBURR5_STEP))
            fine += [a_ + (b_ - a_) * (k / n_) for k in range(1, n_ + 1)]
        flags = [body.ok((q.x, q.y, z), (0.0, 0.0, 1.0)) for q in fine]
        total += len(fine)
        bad += len(fine) - sum(flags)
        for run in ([pts] if all(flags) else [fine[i:j + 1] for i, j in DC.runs(flags)]):
            p0 = run[0]
            mv += [{"t": "rapid", "x": p0.x, "y": p0.y, "z": safe}, {"t": "rapid", "x": p0.x, "y": p0.y, "z": z + wv + CHAMFER_EXTRA + 2.0},
                   {"t": "feed", "x": p0.x, "y": p0.y, "z": z, "f": f_plunge}]
            mv += [{"t": "feed", "x": q.x, "y": q.y, "z": z, "f": f} for q in run[1:]]
            mv += [{"t": "rapid", "x": run[-1].x, "y": run[-1].y, "z": safe}]
    if not any(m["t"] == "feed" for m in mv):
        raise CamFcError("去毛刺：刀身会切进锐边旁边的立壁，一段也倒不了：换小一点的倒角刀")
    if bad:
        mv.insert(1, {"t": "comment", "text": f"{DEBURR_SKIP}：{100 * bad / total:.0f}% 的长度刀身会切进旁边的零件，要换小刀或手工倒"})
    return mv


def default_font() -> str:
    """刻字缺省字体：FreeCAD 自带的 osifont（TechDraw 的字体，LGPL；没有中文）"""
    import FreeCAD

    return str(Path(FreeCAD.getResourceDir()) / "Mod" / "TechDraw" / "Resources" / "fonts" / "osifont-lgpl3fe.ttf")


def text_wires(eng: dict):
    """刻字：文字 → 笔画轮廓线（Part.Wire 表，程序坐标的 XY，Z = eng["z"]）"""
    import FreeCAD
    import Part

    text = str(eng.get("text") or "")
    if not text.strip():
        raise CamFcError("刻字：没有文字")
    font = str(eng.get("font") or "") or default_font()
    if not Path(font).is_file():
        raise CamFcError(f"刻字：找不到字体文件 {font}")
    size = float(eng.get("size") or 0)
    if size <= 0:
        raise CamFcError("刻字：字高要大于 0")
    chars = Part.makeWireString(text, font, size, 0)
    ws = [w for c in chars for w in c]
    if not ws:
        raise CamFcError(f"刻字：字体 {Path(font).name} 里没有这些字（写中文要给一个带中文的字体文件）")
    m = FreeCAD.Matrix()
    m.rotateZ(math.radians(float(eng.get("angle") or 0.0)))
    m.move(FreeCAD.Vector(float(eng.get("x") or 0.0), float(eng.get("y") or 0.0), float(eng.get("z") or 0.0)))
    out = []
    for w in ws:
        w2 = w.copy()
        w2.transformShape(m)
        out.append(w2)
    return out


def engrave_moves(shape, edges, eng: dict, tool: dict, f: float, f_plunge: float, step_down: float, safe: float = 5.0,
                  seg: float = ARC_SAG) -> list[dict]:
    """刻线 / 刻字 / V 刻（ADR-0241）。程序坐标 Z0 在零件顶面。
    edges：零件上点选的边（沿边本身走，刀尖跟着边的 Z）；eng["text"]：文字笔画轮廓（Z = eng["z"]）。
    eng["mode"] = "vcarve"：封闭轮廓走中轴线，刻深随笔画宽变（要 V 形刀）"""
    import Part

    from analysis.cam import paths as P
    from analysis.cam import vcarve as VC

    top = exact_bbox(shape).ZMax                 # 零件顶面 = 程序 Z0：按几何精确算（B 样条面的 BoundBox 偏大，ADR-0248 例子 06 查出）
    depth = float(eng.get("depth") or 0.0)
    if depth <= 0:
        raise CamFcError("刻字 / 刻线：刻深要大于 0")
    mode = eng.get("mode") or "trace"
    vbit = tool["kind"] == "chamfer_mill"
    half = float(tool.get("tip_angle_deg", 0.0)) / 2
    r0 = float(tool.get("tip_diameter_mm", 0.0)) / 2
    if vbit:
        h_cone = (float(tool["diameter_mm"]) / 2 - r0) / math.tan(math.radians(half))
        if depth > h_cone + 1e-9:
            raise CamFcError(f"刻深 {depth:g} 超过 V 形刀锥面高度 {h_cone:.3f}：刀杆会蹭到工件")
    wires = []
    for n in edges or []:
        e = shape.getElement(n)
        if not isinstance(e, Part.Edge):
            raise CamFcError(f"刻线只能选边：{n} 不是边")
        wires.append(e)
    groups = [Part.Wire(es) for es in Part.sortEdges(wires)] if wires else []
    edge_z = True
    if eng.get("text"):
        groups += text_wires(eng)
    if not groups:
        raise CamFcError("刻字 / 刻线：先在视图里点选要刻的边，或者填要刻的文字")

    def pts_of(w, from_model):
        ps = w.discretize(Deflection=seg)
        dz = -top if from_model else 0.0
        return [(p.x, p.y, p.z + dz) for p in ps]

    n_edge = len(Part.sortEdges(wires)) if wires else 0
    curves = [pts_of(w, i < n_edge and edge_z) for i, w in enumerate(groups)]
    if mode == "vcarve":
        if not vbit:
            raise CamFcError("V 刻要用 V 形刀（倒角刀）")
        for c in curves:
            if math.dist(c[0][:2], c[-1][:2]) > 1e-3:
                raise CamFcError("V 刻只能刻封闭轮廓（文字、封闭的边）")
        zs = {round(c[0][2], 6) for c in curves}
        if len(zs) != 1 or any(abs(p[2] - c[0][2]) > 1e-6 for c in curves for p in c):
            raise CamFcError("V 刻的轮廓要在同一个平面上（同一个 Z）")
        polys, note = VC.vcarve([[p[:2] for p in c] for c in curves], depth, half, 2 * r0, z_surface=zs.pop())
    else:
        polys = [[(x, y, z, z - depth) for x, y, z in c] for c in curves]
        note = f"刻线：刻深 {depth:g}"
        if vbit:
            note += f"，{2 * half:g}° V 形刀线宽 {P.vbit_width(depth, half, 2 * r0):.3f}"
    return P.engrave(polys, step_down, f, f_plunge, clear=safe, note=note)


def _own(spec: dict) -> bool:
    """问渠自己出刀路的：OWN 里的，加上带孔表的钻孔（FreeCAD 判为不能钻的孔，例如孔口在斜面上，ADR-0209）"""
    return spec["type"] in OWN or (spec["type"] == "drill" and bool(spec.get("holes")))


def thread_core_d(kind: str, tool_d: float, hd: dict) -> float:
    """螺纹铣刀仿真去料用的齿根圆柱直径：内螺纹 = 刀径 − 2 × 内螺纹牙深（ISO 68-1：0.5413P，扫到小径）；
    外螺纹（ADR-0294）= 2 ×（刀心半径 − 大径/2），刚好扫到大径——模型上螺柱画成大径、螺纹没画，不报过切"""
    if kind == "thread_ext":
        from analysis.cam.threads import mill_center_radius_ext

        return max(2 * (mill_center_radius_ext(float(hd["d"]), float(hd["pitch"]), tool_d)["rc"] - float(hd["d"]) / 2), 0.1)
    return tool_d - 1.0825 * float(hd["pitch"])


def own_moves(spec: dict, shape=None) -> list[dict]:
    """spec["holes"]：程序坐标（Z0 在零件顶面）。csink [(x, y, 孔口 z)]；tap [(x, y, 孔口 z, 攻到 z)]；cbore [(x, y, 孔口 z, 深)]；
    drill [(x, y, 孔口最高处 z, 钻到 z)]；
    chamfer 按 spec["faces"]（要零件形体）"""
    from analysis.cam import paths as P

    t, k = spec["tool"], spec["type"]
    if k == "engrave":
        return engrave_moves(shape, spec.get("edges") or [], spec.get("engrave") or {}, t, spec["feed_mm_min"],
                             spec.get("plunge_mm_min", spec["feed_mm_min"]), spec.get("step_down_mm") or 1.0)
    if k == "chamfer" and spec["faces"] and all(str(n).startswith("Edge") for n in spec["faces"]):   # 点选的是边：去毛刺（ADR-0382）
        return deburr_moves(shape, spec["faces"], t, float(spec.get("deburr_width") or DEBURR_WIDTH), spec["feed_mm_min"],
                            spec.get("plunge_mm_min", spec["feed_mm_min"]))
    if k == "chamfer":
        return chamfer_moves(shape, spec["faces"], t, spec["feed_mm_min"], spec.get("plunge_mm_min", spec["feed_mm_min"]))
    if k == "csink":
        return P.mill_csink(spec["holes"], spec["d"], float(t["tip_angle_deg"]), spec["feed_mm_min"],
                            tip_d=float(t.get("tip_diameter_mm", 0.0)))
    if k == "tap":
        return P.mill_tap(spec["holes"], float(t["pitch_mm"]), hand=spec.get("hand", "R"), peck=float(spec.get("peck_mm", 0.0)),
                         peck_retract=float(spec.get("peck_retract_mm", 0.0)))
    if k == "spot":                              # 点钻、铰孔、精镗孔（ADR-0288）
        return P.mill_spot([tuple(h[:3]) for h in spec["holes"]], spec["d"], float(t["tip_angle_deg"]), spec["feed_mm_min"],
                           tip_d=float(t.get("tip_diameter_mm", 0.0)))
    if k == "ream":
        return P.mill_ream(spec["holes"], spec["feed_mm_min"])
    if k == "fine_bore":
        return P.mill_fine_bore(spec["holes"], spec["feed_mm_min"], spec.get("retract", "orient"), spec.get("shift_mm", 0.1),
                                 dwell=spec.get("dwell_s", 0.0))
    if k == "back_bore":                         # 背镗（ADR-0293）
        return P.mill_back_bore(spec["holes"], spec["d"], spec["thru_d"], spec["depth"], spec.get("offset_mm"), spec.get("edge_mm"),
                                spec["feed_mm_min"], dwell=spec.get("dwell_s", 0.0))
    if k == "drill":
        return P.mill_drill(spec["holes"], spec["feed_mm_min"])
    if k in ("thread_mill", "thread_ext"):        # 内 / 外螺纹，右旋 / 左旋（ADR-0294）
        teeth = float(t.get("flute_length_mm", 0.0)) if t.get("pitch_mm") else 0.0     # 多齿（写了螺距）按有齿长度；单齿走多圈
        return P.mill_thread(spec["holes"], spec["d"], spec["pitch"], float(t["diameter_mm"]), spec["feed_mm_min"], teeth_len=teeth,
                             hand=spec.get("hand", "R"), external=k == "thread_ext", starts=spec.get("starts", 1),
                             form=spec.get("form", "iso"), taper=spec.get("taper", 0.0))
    mv = []                                      # cbore 铣沉孔、helix 螺旋铣孔：同一个螺旋下刀 + 到底整圈
    for x, y, ze, dp in spec["holes"]:
        mv += P.mill_cbore(x, y, spec["d"], dp, ze, float(t["diameter_mm"]), spec["step_down_mm"], spec["feed_mm_min"])
    return mv


def exact_bbox(shape):
    """毛坯用的包围盒：按几何精确算（optimalBoundingBox）。shape.BoundBox 在形体已经三角化（有界面显示）时按三角网格算，
    圆柱边上会往里缩（Ø120 的法兰缩 0.085），毛坯侧面落进零件里，三维比对就报过切（CI 里查出来的）"""
    return shape.optimalBoundingBox(False, False) if hasattr(shape, "optimalBoundingBox") else shape.BoundBox


def top_faces(shape, top: float) -> list[str]:
    """零件顶面（朝上、在最高处的平面）：面铣的几何"""
    out = []
    for i, f in enumerate(shape.Faces):
        if type(f.Surface).__name__ == "Plane" and f.BoundBox.ZMin > top - 1e-6 and f.normalAt(*f.ParameterRange[0::2]).z > 1 - 1e-9:
            out.append(f"Face{i + 1}")
    return out


def _apply_heights(op, spec: dict, stock_z: float) -> None:
    """余量与高度（ADR-0106 Q3b）：allow_side 侧壁余量（型腔往里让、外轮廓往外让、自适应 StockToLeave），
    allow_floor 底面余量（最终深度抬高），safe_h / clear_h 安全高度、快移高度（毛坯顶面以上）。没给的用 FreeCAD 缺省。"""
    side = float(spec.get("allow_side") or 0.0)
    if side > 0:
        if hasattr(op, "StockToLeave"):
            op.StockToLeave = side
        elif hasattr(op, "OffsetExtra"):
            op.OffsetExtra = side
        elif hasattr(op, "ExtraOffset"):
            op.ExtraOffset = side                 # PocketShape：正数是往里让（实测：−0.3 型腔反而大了 0.6）
    floor = float(spec.get("allow_floor") or 0.0)
    if floor > 0 and hasattr(op, "FinalDepth"):
        op.recompute()                           # 先算出缺省的最终深度，再抬高
        z = float(op.FinalDepth.Value) + floor
        op.setExpression("FinalDepth", None)
        op.FinalDepth = z
    for key, prop in (("safe_h", "SafeHeight"), ("clear_h", "ClearanceHeight")):
        if spec.get(key) and hasattr(op, prop):
            op.setExpression(prop, None)
            setattr(op, prop, stock_z + float(spec[key]))


def finish_of(spec: dict) -> dict | None:
    """型腔精修设置（ADR-0283）：侧壁、底面精修量都 > 0 才分开精修，否则 None（原来的一道工序）"""
    fin = spec.get("finish") or {}
    w, f = float(fin.get("wall_mm") or 0.0), float(fin.get("floor_mm") or 0.0)
    if w <= 0 or f <= 0:
        return None
    out = {"wall_mm": w, "floor_mm": f}
    if float(fin.get("wall_step_down_mm") or 0.0) > 0:
        out["wall_step_down_mm"] = float(fin["wall_step_down_mm"])
    n = int(1 if fin.get("passes") is None else fin["passes"])   # 侧壁精修刀数、光刀、精修进给（ADR-0304）：缺省不写，结果与原来一样
    if n < 1:
        raise CamFcError(f"侧壁精修刀数要 ≥ 1（给的是 {n}）")
    if n > 1:
        out["passes"] = n
    if fin.get("spring"):
        out["spring"] = True
    if float(fin.get("feed_mm_min") or 0.0) > 0:
        out["feed_mm_min"] = float(fin["feed_mm_min"])
    return out


def wall_pass_offsets(fin: dict, side: float) -> list[float]:
    """侧壁精修每一刀的侧壁留量（ADR-0304）：精修量平均分 N 刀、由外往里，最后一刀留到最终余量；光刀再重复最后一刀"""
    n = int(fin.get("passes") or 1)
    w = float(fin["wall_mm"])
    out = [side + w * (n - i) / n for i in range(1, n + 1)]
    return out + out[-1:] if fin.get("spring") else out


def finish_feed(moves: list[dict], f: float) -> list[dict]:
    """精修段的水平进给换成精修进给（ADR-0304）；只沿 Z 的下刀、抬刀照旧"""
    out, p = [], None
    for m in moves:
        if m["t"] == "feed" and p is not None and math.hypot(m["x"] - p[0], m["y"] - p[1]) > 1e-9:
            m = {**m, "f": f}
        out.append(m)
        if "x" in m:
            p = (m["x"], m["y"])
    return out


FACE_PATTERNS = ("keep", "zigzag", "oneway", "spiral", "spiral_out")   # 面铣走刀方式（ADR-0285）：沿用原来（FreeCAD 之字形 + 沿边一圈）/ 之字形 / 单向；回字形（ADR-0287）；回字形从里往外（ADR-0305）
FACE_RETRACT_MM, FACE_CLEAR_MM = 3.0, 5.0      # 问渠面铣的退刀、安全高度：毛坯顶面以上，同 FreeCAD 缺省（SafeHeight / ClearanceHeight）
FACE_OVERRUN_MM = 1.0                          # 行两端刀具完全切出毛坯后再多走这么多（Mastercam 超出量、Fusion Pass Extension）


def face_own(spec: dict) -> bool:
    """面铣由问渠自己算（ADR-0285）：选了之字形 / 单向，或者填了最后一刀精铣"""
    return spec["type"] == "face" and ((spec.get("pattern") or "keep") != "keep"
                                       or float(spec.get("finish_step_mm") or 0.0) > 0)


def _clip_line(p0, u, rect):
    """过 p0、方向 u 的直线裁到长方形 rect = (x0, y0, x1, y1) → (s0, s1) 或 None"""
    lo, hi = -1e18, 1e18
    for i in (0, 1):
        a, b = rect[i], rect[i + 2]
        if abs(u[i]) < 1e-12:
            if not a <= p0[i] <= b:
                return None
            continue
        t0, t1 = (a - p0[i]) / u[i], (b - p0[i]) / u[i]
        lo, hi = max(lo, min(t0, t1)), min(hi, max(t0, t1))
    return (lo, hi) if hi - lo > 1e-9 else None


def face_moves(spec: dict, box, stock_top: float, floor: float = 0.0) -> list[dict]:
    """问渠面铣刀路（ADR-0285，纯函数）：box = 毛坯顶面长方形 (x0, y0, x1, y1)，程序坐标（Z0 在零件顶面），
    从 stock_top 铣到 floor（底面余量）。行沿 angle_deg、行距 step_over_pct × 刀径，两头切出毛坯（刀半径 + FACE_OVERRUN_MM）；
    之字形行间在毛坯外进给连接，单向每行同向、行间抬刀快移；回字形（ADR-0287）从外往里顺铣一圈圈，不管走刀角度；
    finish_step_mm > 0 时最后单走一层精铣（finish_feed_mm_min）"""
    import math

    d = float(spec["tool"]["diameter_mm"])
    step = float(spec.get("step_over_pct", 70)) / 100 * d
    if step <= 0:
        raise CamFcError("面铣：行距必须大于 0")
    oneway = (spec.get("pattern") or "keep") == "oneway"
    a = math.radians(float(spec.get("angle_deg") or 0.0))
    u, v = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    x0, y0, x1, y1 = (float(c) for c in box)
    top, bot = float(stock_top), float(floor)
    if top - bot <= 1e-9:
        return []
    fin = float(spec.get("finish_step_mm") or 0.0)
    rough_bot = bot + fin if 0 < fin < top - bot - 1e-9 else bot
    zs = []
    if top - rough_bot > 1e-9 and not (fin > 0 and rough_bot == bot):
        n = max(1, math.ceil((top - rough_bot) / float(spec["step_down_mm"]) - 1e-9))
        zs = [(top - (top - rough_bot) * (i + 1) / n, False) for i in range(n)]
    if fin > 0:
        zs.append((bot, True))
    f_rough = float(spec["feed_mm_min"])
    f_fin = float(spec.get("finish_feed_mm_min") or 0.0) or f_rough
    f_plunge = float(spec.get("plunge_mm_min") or f_rough)
    safe = top + float(spec.get("safe_h") or FACE_RETRACT_MM)
    clear = top + float(spec.get("clear_h") or FACE_CLEAR_MM)
    ext = d / 2 + FACE_OVERRUN_MM
    big = (x0 - ext, y0 - ext, x1 + ext, y1 + ext)
    vs = [c[0] * v[0] + c[1] * v[1] for c in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
    vmin, vmax = min(vs), max(vs)
    n_l = max(1, math.ceil((vmax - vmin) / step - 1e-9)) + 1 if vmax - vmin > 1e-9 else 1
    lines = []
    for k in range(n_l):
        c = vmin + (vmax - vmin) * k / max(1, n_l - 1)
        p0 = (c * v[0], c * v[1])
        st = _clip_line(p0, u, big)
        if st:
            lines.append(((p0[0] + st[0] * u[0], p0[1] + st[0] * u[1]), (p0[0] + st[1] * u[0], p0[1] + st[1] * u[1])))
    out: list[dict] = []

    def go(t, p, z, f=None):
        m = {"t": t, "x": p[0], "y": p[1], "z": z}
        if f is not None:
            m["f"] = f
        out.append(m)

    if (spec.get("pattern") or "keep") == "spiral_out":     # 回字形从里往外（ADR-0305）：中线 → 最里一圈 → … → 最外一圈，逆时针（顺铣）
        loops = _face_spiral(x0, y0, x1, y1, d, step, float(spec.get("corner_r_mm") or 0.0))
        path = face_inside_out_path(loops)
        tan_a = math.tan(math.radians(float((spec.get("link") or {}).get("ramp_deg", 2.0))))
        zp = top
        for z, is_fin in zs:
            f = f_fin if is_fin else f_rough
            p0 = path[0]
            go("rapid", p0, clear if not out else safe)
            go("rapid", p0, min(safe, zp + 1.0))
            go("feed", p0, zp, f_plunge)
            walk = ramp_walk(path, zp - z, tan_a)
            for q, dz in walk:                       # 沿刀路斜着往下
                go("feed", q, zp - dz, f_plunge)
            for q, _ in walk[-2::-1]:                # 沿原路平着退回起点，把斜坡底下的楔形料铣平
                go("feed", q, z, f)
            if walk:
                go("feed", p0, z, f)
            for q in path[1:]:
                go("feed", q, z, f)
            go("rapid", (out[-1]["x"], out[-1]["y"]), safe)
            zp = z
        if out:
            go("rapid", (out[-1]["x"], out[-1]["y"]), clear)
        return out

    if (spec.get("pattern") or "keep") == "spiral":
        loops = _face_spiral(x0, y0, x1, y1, d, step, float(spec.get("corner_r_mm") or 0.0))
        for z, is_fin in zs:
            f = f_fin if is_fin else f_rough
            p0 = loops[0][0]
            pa = (p0[0], y0 - ext)                   # 从毛坯外面（第一条边延长线上）下刀、进给切进来
            go("rapid", pa, clear if not out else safe)
            go("rapid", pa, min(safe, top + 1.0))
            go("feed", pa, z, f_plunge)
            for lp in loops:
                for q in lp:
                    go("feed", q, z, f)
            go("rapid", (out[-1]["x"], out[-1]["y"]), safe)
        if out:
            go("rapid", (out[-1]["x"], out[-1]["y"]), clear)
        return out

    for z, is_fin in zs:
        f = f_fin if is_fin else f_rough
        for i, (pa, pb) in enumerate(lines):
            if not oneway and i % 2:
                pa, pb = pb, pa
            if oneway or i == 0:
                go("rapid", pa, clear if not out else safe)
                go("rapid", pa, min(safe, top + 1.0))
                go("feed", pa, z, f_plunge)
            else:
                go("feed", pa, z, f)                 # 之字形：在毛坯外进给接到下一行
            go("feed", pb, z, f)
            if oneway:
                go("rapid", pb, safe)
        if not oneway:
            go("rapid", (out[-1]["x"], out[-1]["y"]), safe)
    if out:
        go("rapid", (out[-1]["x"], out[-1]["y"]), clear)
    return out


FACE_SPIRAL_MAX_STEP = (1 + math.sqrt(2)) / math.sqrt(2) / 2 * 0.999   # 回字形行距上限（× 刀径，≈ 85.3 %）：再大相邻两圈尖角之间对角线上留料（ADR-0303）


def face_corner_rmax(d: float, step: float) -> float:
    """回字形转角半径上限（ADR-0303）：相邻两圈（最外一圈与毛坯边同理）在对角线上的刀覆盖要接上——
    外圈往里盖到 √2(s+R)，内圈倒圆后往外盖到 √2(s+step+ρ) − ρ − R，得 ρ ≤ ((1+√2)R − √2·step)/(√2−1)，再乘 0.98 留余量"""
    R = d / 2
    return max(0.0, ((1 + math.sqrt(2)) * R - math.sqrt(2) * step) / (math.sqrt(2) - 1) * 0.98)


def _arc_pts(c, r, a0, a1, seg_deg=5.0):
    """圆心 c、半径 r，从角 a0 到 a1（度）的点，不含起点"""
    k = max(2, math.ceil(abs(a1 - a0) / seg_deg))
    return [(c[0] + r * math.cos(math.radians(a0 + (a1 - a0) * i / k)), c[1] + r * math.sin(math.radians(a0 + (a1 - a0) * i / k)))
            for i in range(1, k + 1)]


def _face_spiral(x0, y0, x1, y1, d, step, corner_r=0.0):
    """回字形面铣（ADR-0287）：从外往里一圈圈的长方形，顺时针走（主轴正转时料在刀右边 = 顺铣）。
    第 k 圈刀心离毛坯边 s_k = step − d/2 + k·step（第一圈切宽 = 行距，相邻圈间距 = 行距）；
    长方形缩没了就在最后沿长边中线走一刀，把中间剩的带清掉。返回 [[点, …], …]，每圈从左下角起、回到左下角，
    下一圈的左下角接着走（斜着进给一个行距）。
    ADR-0303：行距最大按刀径 85.3 % 走（再大尖角之间留料）；corner_r > 0 时每圈四角倒圆，半径取
    min(corner_r, face_corner_rmax, 本圈半宽 / 半高)，每圈从左边直线段下端 (a, b+ρ) 起、回到这里"""
    step = min(step, FACE_SPIRAL_MAX_STEP * d)
    rmax = face_corner_rmax(d, step) if corner_r > 0 else 0.0
    hw, hh = (x1 - x0) / 2, (y1 - y0) / 2
    hmin = min(hw, hh)
    loops, s = [], step - d / 2
    while hmin - s > 1e-6:
        a, b, c, e = x0 + s, y0 + s, x1 - s, y1 - s
        r = min(corner_r, rmax, (c - a) / 2, (e - b) / 2)
        if r < 1e-6:
            loops.append([(a, b), (a, e), (c, e), (c, b), (a, b)])
        else:
            lp = [(a, b + r), (a, e - r), *_arc_pts((a + r, e - r), r, 180, 90), (c - r, e), *_arc_pts((c - r, e - r), r, 90, 0),
                  (c, b + r), *_arc_pts((c - r, b + r), r, 0, -90), (a + r, b), *_arc_pts((a + r, b + r), r, -90, -180)]
            lp[-1] = lp[0]
            loops.append([q for i, q in enumerate(lp) if i == 0 or math.dist(q, lp[i - 1]) > 1e-9])
        s += step
    if hw >= hh:
        yc = (y0 + y1) / 2
        loops.append([(x0 + hmin, yc), (x1 - hmin, yc)])
    else:
        xc = (x0 + x1) / 2
        loops.append([(xc, y0 + hmin), (xc, y1 - hmin)])
    return loops


def face_inside_out_path(loops) -> list[tuple[float, float]]:
    """回字形从里往外（ADR-0305）：_face_spiral 的圈倒过来——先走中线（终点挑离最里一圈起点近的一头），
    再从最里一圈往外，每圈反向（逆时针，料在圈外、在刀右边 = 顺铣），相邻圈在左下角斜着接上。返回一条连续折线"""
    center, rings = list(loops[-1]), [lp[::-1] for lp in loops[-2::-1]]
    if rings and math.dist(center[0], rings[0][0]) < math.dist(center[-1], rings[0][0]):
        center = center[::-1]
    out: list[tuple[float, float]] = []
    for q in center + [q for lp in rings for q in lp]:
        if not out or math.dist(q, out[-1]) > 1e-9:
            out.append(q)
    return out


def ramp_walk(path, depth: float, tan_a: float) -> list[tuple[tuple[float, float], float]]:
    """沿折线 path 从 path[0] 斜着往下 depth（ADR-0305）：斜度 tan_a（每走 1 mm 往下 tan_a mm），走到头就折返。
    返回 [(点, 已下降深度), …]，最后一点下降 = depth；不含起点。path 长度为 0 或 depth ≤ 0 时返回 []（调用方直插）"""
    total = sum(math.dist(a, b) for a, b in itertools.pairwise(path))
    if depth <= 1e-9 or total <= 1e-9 or tan_a <= 0:
        return []
    need, done, out = depth / tan_a, 0.0, []
    fwd = list(path)
    while True:
        for a, b in itertools.pairwise(fwd):
            L = math.dist(a, b)
            if L <= 1e-12:
                continue
            if done + L >= need - 1e-9:
                t = (need - done) / L
                out.append(((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t), depth))
                return out
            done += L
            out.append((b, done * tan_a))
        fwd = fwd[::-1]


PROFILE_MAX_PASSES = 200    # 外轮廓按毛坯余量分圈（ADR-0284）最多这么多圈：再多说明毛坯余量相对刀太大，该先开粗


def contour_offsets(stock_shape, part_shape, d: float, step: float, allow: float = 0.0) -> list[float]:
    """外轮廓按毛坯余量分圈（ADR-0284）：零件高度中间取毛坯截面、零件投影外形，偏置量从 allow 起每圈加 step，
    直到“外形往外放（最外一圈偏置 + 刀径 d）”盖住整个毛坯截面。返回各圈偏置量，从最外一圈到最后一圈（= allow）"""
    import FreeCAD
    import Part
    from PathScripts import PathUtils

    bb = part_shape.BoundBox
    z = bb.ZMin + 0.5 * bb.ZLength
    up = FreeCAD.Vector(0, 0, 1)
    sil = Part.makeFace(PathUtils.getEnvelope(part_shape).slice(up, z), "Part::FaceMakerBullseye")
    st = Part.makeFace(stock_shape.slice(up, z), "Part::FaceMakerBullseye")
    offs = [float(allow)]
    while st.cut(sil.makeOffset2D(offs[-1] + d, join=0)).Area > 1e-3:
        if len(offs) >= PROFILE_MAX_PASSES:
            raise CamFcError(f"外轮廓：毛坯余量要铣 {PROFILE_MAX_PASSES} 圈以上，先用型腔 / 自适应开粗")
        offs.append(offs[-1] + step)
    return offs[::-1]


def side4(stock_side) -> tuple[float, float, float, float]:
    """毛坯四周余量 → (X−, X+, Y−, Y+)：一个数是四边一样（ADR-0284），四个数是毛坯模型包围盒各向（ADR-0286）"""
    if isinstance(stock_side, (tuple, list)):
        return tuple(max(0.0, float(v)) for v in stock_side)
    return (max(0.0, float(stock_side)),) * 4


def check_stock_model(stock_shape, part_shape) -> None:
    """毛坯模型必须盖住零件（ADR-0286）：零件在模型外面的体积超过零件体积的 0.1 % 报错"""
    out = part_shape.Volume - part_shape.common(stock_shape).Volume
    if out > 1e-3 * part_shape.Volume:
        raise CamFcError(f"毛坯模型没有盖住零件（零件有 {out:.1f} mm³ 在毛坯外面）")


@contextlib.contextmanager
def _exact_extension_side():
    """FreeCAD 型腔扩展判断“往哪边扩”用点到零件的距离：边外 0.01 mm 处的点离零件 < 0.005 mm 就当在零件里，两边都“在里面”时不扩、也不报错。
    边外是陡着落下去的圆柱面时正好碰上（Ø10 轴上深 0.5 的平面：边外 0.01 mm 处离圆柱面只有 0.0044 mm），平面铣不出刀路。
    FreeCAD 判不出来时用 1e-6 再判一次；判得出来的不变（ADR-0309）"""
    from Path.Op import FeatureExtension as FE

    old = FE.Extension._getDirectedNormal

    def directed(self, p0, normal):
        n = old(self, p0, normal)
        if n is None:
            shape = self.obj.Shape
            n = next((v for v in (normal, normal.negative()) if not shape.isInside(p0 + v * 0.01, 1e-6, True)), None)
        return n

    FE.Extension._getDirectedNormal = directed
    try:
        yield
    finally:
        FE.Extension._getDirectedNormal = old


@_exact_extension_side()
def build_job(doc, model, ops: list[dict], stock_top: float = 0.0, stock_box: dict | None = None,
              stock_side=0.0, stock_bottom: float = 0.0, stock_shape=None):
    """ops：[{"type": "face" | "pocket" | "profile" | "drill", "tool": cam-tool/1 刀具, "number": 刀号, "rpm", "feed_mm_min",
             "plunge_mm_min", "step_down_mm", "step_over_pct", "faces": 点选的面（可选：型腔底面、孔的圆柱面；不给时自动找）}]。
    返回 (作业, [(op 设置, FreeCAD 工序)])"""
    import Path.Tool.Controller as PathToolController
    from Path.Base import Drillable
    from Path.Main import Job as PathJob
    from Path.Op import Drilling, MillFace, PocketShape, Profile

    # 曲面、自适应工序用到时再 import（Surface 要 OpenCamLib，没装时连型腔也建不了；书 10 章①）

    job = PathJob.Create("Job", [model])
    if stock_box:                                # 倾斜面（ADR-0106 C2a）：真实毛坯（长方体）转到平面坐标里，是斜放的长方体
        import FreeCAD
        from Path.Main import Stock as PathStock

        old = job.Stock
        R = stock_box["rotation"]
        m = FreeCAD.Matrix(R[0][0], R[0][1], R[0][2], 0, R[1][0], R[1][1], R[1][2], 0, R[2][0], R[2][1], R[2][2], 0, 0, 0, 0, 1)
        job.Stock = PathStock.CreateBox(job, FreeCAD.Vector(*stock_box["extent"]),
                                        FreeCAD.Placement(FreeCAD.Vector(*stock_box["corner"]), FreeCAD.Rotation(m)))
        doc.removeObject(old.Name)
        doc.recompute()
    elif stock_top > 0 or max(side4(stock_side)) > 0 or stock_bottom > 0:
        job.Stock.ExtZpos = float(stock_top)     # 毛坯顶面高出零件顶面 stock_top（面铣余量；ADR-0106 Q3b）
        for prop, v in zip(("ExtXneg", "ExtXpos", "ExtYneg", "ExtYpos"), side4(stock_side)):
            setattr(job.Stock, prop, v)          # 四周、底面余量（ADR-0284）；毛坯模型按包围盒各向不同（ADR-0286）
        job.Stock.ExtZneg = float(stock_bottom)
        doc.recompute()
    jm = job.Model.Group[0]
    top = exact_bbox(jm.Shape).ZMax
    made = []                                    # [(工序设置, [FreeCAD 工序])]：型腔按底面深度分组，一条设置可能对应几个工序（ADR-0276）
    n_made = 0

    def make(spec, k, floors, n_op):
        if k in ("pocket", "rest"):
            op = PocketShape.Create(f"Pocket{n_op}")
            op.Base = [(jm, floors)]
            if spec.get("open_edges", True) and hasattr(op, "ExtensionFeature"):   # 开放边往外扩一个刀半径，铣出零件（ADR-0277）
                r = float(spec["tool"]["diameter_mm"]) / 2
                ext = [f"{fl}:{e}" for fl in floors for e in open_edges(jm.Shape, fl, r)]
                if ext:
                    op.setExpression("ExtensionLengthDefault", None)
                    op.ExtensionLengthDefault = r
                    op.ExtensionCorners = True
                    op.ExtensionFeature = [(jm, ext)]
            op.StepOver = round(float(spec.get("step_over_pct", 40)))
            _zigzag_offset(op)                     # 之字形清中间 + 最后贴壁一圈：直角转角铣到刀具够得着的地方（ADR-0106 Q2 色差图查出来的）
            if k == "rest":                        # 残料清角：只铣前面工序（同一个 FreeCAD 作业里排在前面的）留下的料（ADR-0106 Q3b）
                op.UseRestMachining = True
        elif k == "adaptive":                      # 自适应开粗（恒定切宽）：FreeCAD Adaptive，型腔底面内侧
            floors = list(spec.get("faces") or []) or pocket_floors(jm.Shape, top)
            if not floors:
                raise CamFcError("零件上没有找到型腔底面（朝上、低于顶面的平面）")
            from Path.Op import Adaptive

            op = Adaptive.Create(f"Adaptive{n_op}")
            op.Base = [(jm, floors)]
            op.Side = "Inside"
            setattr(op, "StepOverPercent" if hasattr(op, "StepOverPercent") else "StepOver",      # 26.3 改名
                    round(float(spec.get("step_over_pct", 20))))
            op.StockToLeave = float(spec.get("stock_to_leave", 0.0))
        elif k == "surface":                       # 曲面平行精铣（FreeCAD 3D Surface，OCL 投影）：整个零件，行距按残留高度定（ADR-0106 Q3c）
            from Path.Op import Surface

            op = Surface.Create(f"Surface{n_op}")
            op.StepOver = float(spec["step_over_pct"])
            op.SampleInterval = SURF_SAMPLE
        elif k == "waterline":                     # 曲面等高精铣（FreeCAD Waterline）：要多层模式，采样间距小，等高线才不偏（Q3c 评估）
            from Path.Op import Waterline

            op = Waterline.Create(f"Waterline{n_op}")
            op.LayerMode = "Multi-pass"
            op.SampleInterval = SURF_SAMPLE
        elif k == "profile":
            op = Profile.Create(f"Profile{n_op}")
            if stock_bottom > 0:                   # 毛坯底面低于零件（ADR-0284）：FreeCAD 缺省铣到毛坯底，改回零件底面
                op.setExpression("FinalDepth", None)
                op.FinalDepth = exact_bbox(jm.Shape).ZMin
        elif k == "face":
            faces = top_faces(jm.Shape, top)
            if not faces or stock_top <= 0:
                raise CamFcError("面铣：毛坯顶面要高出零件顶面（作业的“面铣余量”大于 0）")
            op = MillFace.Create(f"Face{n_op}")
            op.Base = [(jm, faces)]
            op.BoundaryShape = "Stock"           # 整个毛坯顶面铣平
            op.ClearEdges = True
            op.StepOver = round(float(spec.get("step_over_pct", 70)))
            _zigzag_offset(op)                   # 之字形 + 最后沿边一圈：只走之字形时边上每两行之间留三角形的料（色差查出来的）
            op.ExtraOffset = float(spec["tool"]["diameter_mm"]) / 2   # 边界往外放一个刀具半径：刀心走到毛坯边上，四个角才铣得到
        elif k == "drill":
            d = float(spec["tool"]["diameter_mm"])
            picked = set(spec.get("faces") or [])
            holes = [h for h in Drillable.getDrillableTargets(jm)
                     if abs(2 * jm.Shape.getElement(h[1]).Surface.Radius - d) < 1e-6 and (not picked or h[1] in picked)]
            if not holes:
                raise CamFcError(f"零件上没有直径 {d:g} 的孔")
            op = Drilling.Create(f"Drill{n_op}")
            op.Base = [(jm, [h[1] for h in holes])]
            if all(tip_fits(jm.Shape, h[1], float(spec["tool"].get("tip_angle_deg") or 118.0)) for h in holes):
                # 通孔：多钻一个钻尖长，孔底整圈钻透（ADR-0106 Q2 色差图查出来的）；26.3 改名 Tool Tip
                op.ExtraOffset = "Drill Tip" if "Drill Tip" in op.getEnumerationsOfProperty("ExtraOffset") else "Tool Tip"
        else:
            raise CamFcError(f"工序类型 {k!r} 不认识：face、pocket、rest、adaptive、profile、drill、surface、waterline")
        if k in ("surface", "waterline"):          # 三角化偏差、边界外扩一个刀半径（书 14 章②、15 章④：球冠外缘陡坡一圈原来没走到）
            if hasattr(op, "LinearDeflection"):
                op.LinearDeflection = SURF_DEFLECTION
            if hasattr(op, "BoundaryAdjustment"):
                op.BoundaryAdjustment = float(spec["tool"]["diameter_mm"]) / 2
        _apply_heights(op, spec, top + float(stock_top))
        if "step_down_mm" in spec and hasattr(op, "StepDown"):
            op.setExpression("StepDown", None)      # FreeCAD 缺省按刀径的表达式，会盖掉我们给的每层切深
            op.StepDown = float(spec["step_down_mm"])
        return op

    for spec in ops:
        k = spec["type"]
        if k in ("pocket", "rest"):
            floors = list(spec.get("faces") or []) or pocket_floors(jm.Shape, top)
            if not floors:
                raise CamFcError("零件上没有找到型腔底面（朝上、低于顶面的平面）")
            groups = floor_groups(jm.Shape, floors)
        else:
            groups = [None]
        fops = []
        fin = finish_of(spec) if k == "pocket" else None
        if fin:                                  # 底面、侧壁分开精修（ADR-0283）：开粗多留精修量，再精修底面、侧壁
            side, floor = float(spec.get("allow_side") or 0.0), float(spec.get("allow_floor") or 0.0)
            rough = {**spec, "allow_side": side + fin["wall_mm"], "allow_floor": floor + fin["floor_mm"]}
            for g in groups:
                n_made += 1
                fops.append(make(rough, k, g, n_made))
            for g in groups:
                n_made += 1
                op = make({**rough, "step_down_mm": fin["floor_mm"] + 1.0}, k, g, n_made)
                op.recompute()
                z = float(op.FinalDepth.Value)
                for prop, v in (("StartDepth", z), ("FinalDepth", z - fin["floor_mm"])):
                    op.setExpression(prop, None)
                    setattr(op, prop, v)
                fops.append(op)
            for g in groups:
                for off in wall_pass_offsets(fin, side):     # 多刀由外往里、光刀（ADR-0304）；缺省一刀，留 allow_side
                    n_made += 1
                    op = Profile.Create(f"Profile{n_made}")
                    op.Base = [(jm, g)]
                    op.Side = "Inside"
                    op.processPerimeter = True
                    op.processHoles = True
                    _apply_heights(op, spec, top + float(stock_top))
                    op.OffsetExtra = off
                    op.recompute()
                    op.setExpression("StepDown", None)
                    op.StepDown = float(fin.get("wall_step_down_mm") or (float(op.StartDepth.Value) - float(op.FinalDepth.Value)) or 1.0)
                    fops.append(op)
            spec = {**spec, "_rough_ops": len(groups)}       # 前几个是开粗，后面都是精修（精修进给用）
        elif k == "profile" and (max(side4(stock_side)) > 0 or stock_shape is not None) and not spec.get("faces"):
            d = float(spec["tool"]["diameter_mm"])      # 外轮廓按毛坯余量分圈（ADR-0284）；毛坯模型按它本身的截面（ADR-0286）
            offs = contour_offsets(stock_shape if stock_shape is not None else job.Stock.Shape, jm.Shape, d, float(spec.get("step_over_pct", 40)) / 100 * d,
                                   float(spec.get("allow_side") or 0.0))
            for off in offs:
                n_made += 1
                op = make(spec, k, None, n_made)
                op.OffsetExtra = off
                fops.append(op)
        else:
            for g in groups:
                n_made += 1
                fops.append(make(spec, k, g, n_made))
        made.append((spec, fops))
    default = list(job.Tools.Group)
    tcs = {}
    for spec, fops in made:
        n = int(spec["number"])
        if n not in tcs:
            tc = PathToolController.Create(f"T{n}", _bit(spec["tool"], doc), n)
            tc.SpindleSpeed = float(spec["rpm"])
            tc.HorizFeed = f"{float(spec['feed_mm_min'])} mm/min"
            tc.VertFeed = f"{float(spec.get('plunge_mm_min', spec['feed_mm_min']))} mm/min"
            job.Proxy.addToolController(tc)
            tcs[n] = tc
        for op in fops:
            op.ToolController = tcs[n]
    for tc in default:
        job.Tools.removeObject(tc)
        doc.removeObject(tc.Name)
    for _spec, fops in made:                     # 换了刀以后要重算（Deburr 不会自己重算，还用着缺省刀的锥角、刀尖和进给）
        for op in fops:
            op.touch()
    import FreeCAD
    import Path

    gui = FreeCAD.GuiUp
    old = Path.Area.getDefaultParams()
    try:
        # Adaptive 有界面时边算边在当前视图里画进度、藏工序的显示；我们的临时文档不一定是当前文档、也可能没有视图，
        # 测试里先跑了别的界面测试就会算不出来（CI 查出来的）。算刀路时按无界面算，算完恢复
        FreeCAD.GuiUp = 0
        Path.Area.setDefaultParams(Accuracy=AREA_ACCURACY, Deflection=AREA_DEFLECTION)    # 书 10 章③、13 章②：显式设，算完恢复
        doc.recompute()
    finally:
        FreeCAD.GuiUp = gui
        Path.Area.setDefaultParams(Accuracy=old["Accuracy"], Deflection=old["Deflection"])
    return job, made, top


def _arc(p0, p1, c, cw, f):
    """XY 平面圆弧（可带 Z 螺旋）拆成直线段"""
    a0 = math.atan2(p0[1] - c[1], p0[0] - c[0])
    a1 = math.atan2(p1[1] - c[1], p1[0] - c[0])
    r = math.hypot(p0[0] - c[0], p0[1] - c[1])
    sweep = a1 - a0
    if cw and sweep >= -1e-12:
        sweep -= 2 * math.pi
    if not cw and sweep <= 1e-12:
        sweep += 2 * math.pi
    step = min(math.radians(ARC_DEG), 2 * math.acos(max(-1.0, 1 - ARC_SAG / r))) if r > ARC_SAG else math.radians(ARC_DEG)
    n = max(1, math.ceil(abs(sweep) / step - 1e-9))
    # 割线（书 10 章③(b)）：折点放在 r' = r·2/(1 + cos(h/2)) 上、角度在各段中间（a0 + (i − ½)·h），弦中点在 r'·cos(h/2)——
    # 折线在真圆弧两侧各偏一半弦高，不再整段落在圆弧里面（外轮廓、绕岛时内接弦切进零件）。两端点仍在圆弧上，首末两段只占半步
    h = abs(sweep) / n
    rr = r * 2.0 / (1.0 + math.cos(h / 2))
    # 平面圆弧在折线上标出真圆弧（ADR-0180）：后处理打开圆弧时按它写 G02 / G03；别的模块不认这个字段，照旧按折线用
    tag = {"arc": {"cx": float(c[0]), "cy": float(c[1]), "cw": bool(cw), **({} if abs(p1[2] - p0[2]) <= 1e-9 else {"helix": 1})}}   # 带 Z：螺旋（ADR-0307）
    out = []
    for i in range(1, n + 1):
        a = a0 + sweep * (i - 0.5) / n
        z = p0[2] + (p1[2] - p0[2]) * (i - 0.5) / n
        out.append({"t": "feed", "x": c[0] + rr * math.cos(a), "y": c[1] + rr * math.sin(a), "z": z, "f": f, **tag})
    out.append({"t": "feed", "x": p1[0], "y": p1[1], "z": p1[2], "f": f, **tag})
    return out


def commands_to_moves(cmds, top: float) -> list[dict]:
    """FreeCAD Path 命令（mm、mm/s）→ 中间格式动作（程序坐标 Z0 在零件顶面，进给 mm/min）"""
    pos = [0.0, 0.0, None]
    f = None
    out: list[dict] = []
    for c in cmds:
        name, p = c.Name, c.Parameters
        if name.startswith("(") or name in ("G90", "G98", "G99", "G80", "G17", "G21", "G40", "G49", "M6", "M3", "M5"):
            continue
        if "F" in p and p["F"] > 0:
            f = round(p["F"] * 60.0, 4)
        tgt = [p.get("X", pos[0]), p.get("Y", pos[1]), p["Z"] - top if "Z" in p else pos[2]]
        if tgt[2] is not None and 5e-7 < abs(tgt[2] - round(tgt[2], 5)) < 2e-6:      # 26.3 的型腔底抬高 1e-6 mm：和孔、别的层对不上，拉回来
            tgt[2] = round(tgt[2], 5)
        if name in ("G0", "G00"):
            if tgt[2] is not None:
                out.append({"t": "rapid", "x": tgt[0], "y": tgt[1], "z": tgt[2]})
            pos = tgt
        elif name in ("G1", "G01"):
            out.append({"t": "feed", "x": tgt[0], "y": tgt[1], "z": tgt[2], "f": f})
            pos = tgt
        elif name in ("G2", "G02", "G3", "G03"):
            c0 = (pos[0] + p.get("I", 0.0), pos[1] + p.get("J", 0.0))
            out += _arc(pos, tgt, c0, name in ("G2", "G02"), f)
            pos = tgt
        elif name in ("G81", "G82", "G83", "G73"):
            safe = pos[2]
            q = float(p.get("Q", 0.0)) if name in ("G83", "G73") else 0.0
            mv = {"t": "drill", "x": tgt[0], "y": tgt[1], "z": p["Z"] - top, "r": p["R"] - top, "q": q, "f": f, "safe": safe}
            if name == "G73" and q > 0:              # 断屑（G73：每次回退一点、不退回 R），不当成排屑 G83（书 12-④，ADR-0179）
                mv["chip_break"] = True
            if name == "G82" and float(p.get("P", 0.0)) > 0:      # 孔底暂停：FreeCAD 的 P 是秒
                mv["dwell_s"] = float(p["P"])
            out.append(mv)
            pos = [tgt[0], tgt[1], safe]
        else:
            raise CamFcError(f"FreeCAD 刀路里有还不认识的命令 {name}")
    return out


_RELOADED = False


def _reload_draft_for_gui() -> None:
    """Draft 的一些模块按导入时有没有界面决定带不带显示部分（`if App.GuiUp:`）。同一进程里先无界面导入过、后来界面才起来
    （例如测试），FreeCAD CAM 建作业时会报 Gui / ViewProviderClone 没定义：把这些模块按依赖顺序重新加载一次。
    真实使用时界面总是先起来，不会走到这里。"""
    global _RELOADED
    import FreeCAD

    if not FreeCAD.GuiUp:
        return
    import Path.Op.Adaptive as _adaptive

    if not hasattr(_adaptive, "FreeCADGui"):     # Adaptive 同样按导入时有没有界面决定 import FreeCADGui（CI 里先无界面导入、后起界面）
        import FreeCADGui

        _adaptive.FreeCADGui = FreeCADGui
    if _RELOADED:
        return
    import importlib
    import sys

    names = [n for n, m in list(sys.modules.items())
             if n.startswith(("draftutils", "draftmake", "draftobjects", "draftviewproviders", "draftfunctions"))
             and getattr(m, "__file__", None) and "GuiUp" in Path(m.__file__).read_text(encoding="utf-8", errors="ignore")]
    if names:
        order = ("draftutils", "draftviewproviders", "draftobjects", "draftfunctions", "draftmake")
        for n in sorted(names, key=lambda n: next(i for i, p in enumerate(order) if n.startswith(p))):
            importlib.reload(sys.modules[n])
    _RELOADED = True


def _prog_frame(frame: dict | None, top: float) -> dict | None:
    """倾斜面装夹的平面（原点在工件坐标）→ 这个装夹里工序的 Frame（程序 Z0 在零件沿法向的最高处 top，同 cam_objects.regenerate_mill）"""
    if not frame:
        return None
    from analysis.cam import tilt

    R = tilt.matrix(frame)
    o = tilt.to_work(frame, [0.0, 0.0, top])
    return {"origin": [float(v) for v in o], "x": [float(v) for v in R[:, 0]], "z": [float(v) for v in R[:, 2]]}


def _rest5x_top(frame, top: float, stock_work, ops, shape, spec: dict, stock_tri=None):
    """本装夹程序坐标里的料顶函数（ADR-0258）：工件坐标的毛坯减去前面的工序，三向 dexel，只多不少；
    离零件不到“余量 + 忽略薄于”的料不算（前面工序留的余量层）。stock_tri：毛坯模型的三角形（工件坐标；ADR-0337），给了按模型形状"""
    from analysis.cam import rest5x

    from . import cam_rough3d

    R, o = rest5x.frame_of(_prog_frame(frame, top))
    lo, hi = stock_work
    radial = float(spec.get("stock_to_leave", spec.get("allow_side", 0.3)))
    axial = float(spec.get("stock_to_leave_axial", spec.get("allow_floor", radial)))
    ignore = float(spec.get("ignore_mm") or axial)
    return rest5x.stock_top(lo, hi, R, o, ops, part_tri=cam_rough3d.triangles(shape, top, 0.1), gap=radial + ignore, stock_tri=stock_tri)


def _stock_model_top(top: float, lo, hi, stock_shape):
    """毛坯模型 → 三轴程序坐标里的料顶函数（ADR-0337）：三向 dexel 按模型三角网格求交，不减任何工序、不扣零件附近"""
    from analysis.cam import rest5x

    R, o = rest5x.frame_of(_prog_frame(None, top))
    return rest5x.stock_top(lo, hi, R, o, stock_tri=triangles_of(stock_shape, top))


def triangles_of(shape, top: float):
    """毛坯模型 → 工件坐标（Z0 在零件顶面）的三角形（ADR-0337）"""
    from . import cam_rough3d

    return cam_rough3d.triangles(shape, top, 0.1)


LINK_KINDS = ("face", "pocket", "rest", "profile")     # 刀路连接（ADR-0274）对这几种 FreeCAD 工序生效
REST2D_SOURCES = ("ops", "stock", "ref")               # 残料清角的残料来源（ADR-0275）：ops = FreeCAD 原来的做法


def floor_outlines(shape, faces) -> list[list[tuple[float, float]]]:
    """型腔底面的外圈（俯视多边形，ADR-0275 加工边界）：每个面的外轮廓线离散到弦高 0.01 mm"""
    out = []
    for n in faces:
        w = shape.getElement(n).OuterWire
        pts = [(p.x, p.y) for p in w.discretize(Deflection=0.01)]
        if len(pts) > 1 and math.dist(pts[0], pts[-1]) < 1e-9:
            pts.pop()
        if len(pts) >= 3:
            out.append(pts)
    return out


def rest2d_spec(spec: dict, shape, top: float) -> dict:
    """残料清角的残料来源 = 在制毛坯 / 参考刀（ADR-0275）→ 三维残料开粗（ADR-0167、0266）的 spec，加工边界 = 选中型腔底面的外圈
    （刀心不出底面外圈）；余量缺省 0（清角铣到尺寸，同 FreeCAD 残料清角）；ADR-0274 的连接设置换成三维开粗的下刀与不抬刀"""
    src = str(spec.get("rest_source") or "ops")
    if src not in REST2D_SOURCES:
        raise CamFcError(f"残料清角：没有这种残料来源 {src!r}（ops = 前面的工序，stock = 在制毛坯，ref = 参考刀）")
    floors = list(spec.get("faces") or []) or pocket_floors(shape, top)
    if not floors:
        raise CamFcError("零件上没有找到型腔底面（朝上、低于顶面的平面）")
    if src == "ref" and not spec.get("rest_ref"):
        raise CamFcError("残料清角：残料来源是参考刀，但没填参考刀直径")
    lk = spec.get("link") or {}
    side = float(spec.get("allow_side", 0.0))
    out = {k: v for k, v in spec.items() if k not in ("link", "rest_source", "faces", "allow_side", "allow_floor")}
    if src == "stock":
        out.pop("rest_ref", None)
    out.update({"type": "rest3d", "title": spec.get("title", "残料清角"), "rest2d": src,
                "boundary": {"mode": "curves", "polys": floor_outlines(shape, floors), "contain": "center"},
                "stock_to_leave": side, "stock_to_leave_axial": float(spec.get("allow_floor", side))})
    if lk.get("entry") == "plunge":
        out["ramp_type"] = "plunge"
    if lk.get("ramp_deg"):
        out["helix_deg"] = float(lk["ramp_deg"])
    for a, b in (("helix_d_mm", "helix_d_mm"), ("stay_down_mm", "stay_down_mm")):
        if lk.get(a):
            out[b] = float(lk[a])
    return out


def _region(mv: list[dict], spec: dict, shape, label: str, tilted, top: float) -> list[dict]:
    """加工边界、避让区（ADR-0342）：出完刀路后、刀路连接前按 spec["region"] 裁；没设原样返回"""
    rg = spec.get("region")
    if not rg:
        return mv
    if tilted:
        raise CamFcError(f"{label}：倾斜面（3+2）装夹里还不能用加工边界 / 避让区")
    from analysis.cam import region2d

    mode = rg.get("mode", "none")
    polys = rg.get("polys") or []
    if mode == "box":
        bb = exact_bbox(shape)
        polys = [region2d.box_poly((bb.XMin, bb.YMin), (bb.XMax, bb.YMax))]
    reg = region2d.Region(float(spec["tool"]["diameter_mm"]) / 2, polys=polys if mode in ("box", "curves") else [],
                          avoid=rg.get("avoid_polys") or [], contain=rg.get("contain", "center"),
                          offset=float(rg.get("offset_mm") or 0.0), clear=float(rg.get("avoid_clear_mm") or 0.0))
    out, info = region2d.clip_moves(mv, reg, top=top, plunge_f=spec.get("plunge_mm_min", spec.get("feed_mm_min")),
                                    link=rg.get("avoid_link", "lift"))
    if not region2d.has_cut(out):
        raise CamFcError(f"{label}：加工边界 / 避让区把刀路全裁掉了")
    if info["cuts"]:
        txt = f"加工边界 / 避让区：裁掉 {info['cuts']} 处" + (f"（绕过 {info['detours']} 处）" if info.get("detours") else "")
        out = [{"t": "comment", "text": txt}] + out
    return out


def _avoid_blocked(spec: dict):
    """设了避让区时给刀路连接用的 blocked(a, b)（ADR-0345 决策 4：不抬刀、最小抬刀不能从避让区上方低空平移）；没设返回 None"""
    rg = spec.get("region") or {}
    if not rg.get("avoid_polys"):
        return None
    from analysis.cam import region2d

    reg = region2d.Region(float(spec["tool"]["diameter_mm"]) / 2, avoid=rg["avoid_polys"],
                          clear=float(rg.get("avoid_clear_mm") or 0.0))
    return reg.blocked


def _relink(mv: list[dict], spec: dict, lk: dict, top: float, bb) -> tuple[list[dict], list]:
    """2.5 轴工序的刀路连接（ADR-0274）：进给高度、螺旋 / 斜线下刀、不抬刀、最小抬刀；非中心切削刀还要直插的报错。
    返回 (动作表, 预钻孔 [(x, y, z)])——下刀方式为预钻孔（ADR-0297）时才有孔"""
    from analysis.cam import links2d

    t = spec["tool"]
    d = float(t["diameter_mm"])
    cr = d / 2 if "ball" in str(t.get("kind", "")) else float(t.get("corner_radius_mm") or 0.0)
    if float(lk.get("smooth_r_mm") or 0.0) > 0:      # 拐角圆滑（ADR-0389）：先圆滑本层尖角，再改连接
        mv, _sm = links2d.smooth_corners(mv, d=d, r=float(lk["smooth_r_mm"]))
    try:
        out, info = links2d.relink(mv, d=d, corner_r=cr, top=top, entry=lk.get("entry", "plunge"),
                                   ramp_deg=float(lk.get("ramp_deg", 2.0)), helix_d=float(lk.get("helix_d_mm", 0.0)),
                                   feed_height=bool(lk.get("feed_height", False)), clear=float(lk.get("clear_mm", 1.0)),
                                   stay_down=float(lk.get("stay_down_mm", 0.0)), retract=lk.get("retract", "full"),
                                   stock_box=None if bb is None else (bb.XMin, bb.YMin, bb.XMax, bb.YMax),
                                   blocked=_avoid_blocked(spec))
    except ValueError as e:
        raise CamFcError(str(e)) from e
    if t.get("center_cutting") is False and lk.get("entry", "plunge") != "plunge" and info["plunge_left"]:
        raise CamFcError("{}：刀具不是中心切削的，有 {} 处螺旋、斜线都放不下、只能直插".format(spec.get("title", spec["type"]),
                                                                          info["plunge_left"]))
    return out, info.get("holes", [])


def predrill_op(spec: dict, holes: list, top: float, label: str) -> dict:
    """预钻孔（ADR-0297）：在 2.5 轴工序的下刀点先钻孔，铣刀在孔里直插。spec["link"]["predrill"] =
    {"tool": cam-tool 钻头, "number", "rpm", "feed_mm_min", "extra_mm"（孔底比下刀深度再深，缺省 0）, "peck_mm"（0 = G81）}。
    钻头直径不能大于铣刀（下刀点是铣刀刀心能到的点，同心的小孔不碰壁）；钻尖落在“最深的下刀 z − extra_mm”"""
    from analysis.cam import paths as P

    pd = spec["link"]["predrill"]
    t, d = pd["tool"], float(spec["tool"]["diameter_mm"])
    dd = float(t["diameter_mm"])
    name = spec.get("title", spec["type"])
    if t.get("kind") != "drill":
        raise CamFcError(f"{name}：预钻孔要用钻头（刀具库里类型为 drill 的刀）")
    if dd > d + 1e-9:
        raise CamFcError(f"{name}：预钻孔的钻头 Ø{dd:g} 比铣刀 Ø{d:g} 大，孔会碰到侧壁；换不大于铣刀的钻头")
    extra, peck = float(pd.get("extra_mm", 0.0)), float(pd.get("peck_mm", 0.0))
    if extra < 0 or peck < 0:
        raise CamFcError(f"{name}：预钻孔加深、啄钻每次进刀不能是负数")
    if spec["tool"].get("center_cutting") is False:          # 钻尖锥留料：非中心切削刀最后一层扎不下去
        if not t.get("tip_angle_deg"):
            raise CamFcError(f"{name}：铣刀不是中心切削的，要按钻尖角算孔底锥高；钻头没写钻尖角，请在刀具库里补上")
        cone = dd / 2 / math.tan(math.radians(float(t["tip_angle_deg"])) / 2)
        if extra < cone - 1e-6:
            raise CamFcError(f"{name}：铣刀不是中心切削的，孔底钻尖锥（高 {cone:.2f} mm）里的料扎不下去；"
                             f"把预钻孔加深设到不小于 {cone:.2f} mm（注意别钻穿底面）")
    mv = P.mill_drill([(x, y, top, z - extra) for x, y, z in holes], float(pd["feed_mm_min"]))
    if peck > 0:
        mv = [{**m, "q": peck} if m["t"] == "drill" else m for m in mv]
    mv[0] = {"t": "comment", "text": f"预钻孔 Ø{dd:g}（{label} 的下刀点）"}
    st = sim_tool(t, int(pd["number"]))
    return {"tool": st, "spindle": {"rpm": float(pd["rpm"])}, "moves": mv, "title": f"{label} 预钻孔",
            "safe": max((m.get("safe", 5.0) for m in mv if m["t"] == "drill"), default=5.0)}


def program(shape, ops: list[dict], *, number: int = 6001, title: str = "2.5 轴铣（FreeCAD CAM 刀路）", stock_top: float = 0.0,
            stock_box: dict | None = None, frame: dict | None = None, rest_from=(), stock_work=None,
            stock_side=0.0, stock_bottom: float = 0.0, stock_shape=None) -> dict:
    """零件（Part.Shape，Z 向上）+ 工序 → (中间格式程序, 毛坯)。毛坯取零件包围盒（四周放大 stock_side、底面低 stock_bottom，
    ADR-0284），零件顶面为程序 Z0。
    三维开粗、残料开粗（ADR-0258）：frame = 倾斜面装夹的平面（工件坐标，shape 已转到平面坐标），stock_work = 工件坐标的毛坯
    (lo, hi)，rest_from = 前面装夹的工序 [{"tool": sim_tool, "moves", "frame": 工序的 Frame 或 None}]"""

    _reload_draft_for_gui()
    from freecad_addon.fc import tempdoc

    if stock_shape is not None and not stock_box:     # 毛坯模型（ADR-0286）：范围取它的包围盒，各向余量 = 包围盒与零件之差
        check_stock_model(stock_shape, shape)
        bs, bp = exact_bbox(stock_shape), exact_bbox(shape)
        stock_side = (bp.XMin - bs.XMin, bs.XMax - bp.XMax, bp.YMin - bs.YMin, bs.YMax - bp.YMax)
        stock_top, stock_bottom = max(0.0, bs.ZMax - bp.ZMax), max(0.0, bp.ZMin - bs.ZMin)
    elif stock_box:
        stock_shape = None
    s4 = side4(stock_side)
    with tempdoc.opened("WenQuestCamTmp") as doc:     # 隐藏临时文档、期间按无界面走：不提交用户文档的撤销事务（ADR-0234）
        m = doc.addObject("Part::Feature", "Part")
        m.Shape = shape
        doc.recompute()
        from . import cam_finish3d, cam_rough3d

        mine = cam_rough3d.KINDS + cam_finish3d.KINDS
        top0 = exact_bbox(shape).ZMax
        ops = [rest2d_spec(o, m.Shape, top0) if o["type"] == "rest" and (o.get("rest_source") or "ops") != "ops" else o
               for o in ops]                       # 残料清角按在制毛坯 / 参考刀（ADR-0275）：走三维残料开粗，边界 = 型腔底面外圈
        fc_ops = [o for o in ops if not _own(o) and o["type"] not in mine and not face_own(o)]
        _job, made, top = build_job(doc, m, fc_ops, stock_top, stock_box, s4, float(stock_bottom), stock_shape) if fc_ops else (None, [], exact_bbox(shape).ZMax)
        done = iter(made)
        prog_ops = []
        kinds_done: list[tuple[str, dict]] = []        # 已出工序的 (类型, 刀具外形)：三维残料精加工取参考刀
        for spec0 in ops:
            holes: list = []                            # 预钻孔下刀的孔（ADR-0297）
            if spec0["type"] in cam_finish3d.KINDS:      # 三维精加工四件套（ADR-0168）：问渠自己算精确刀位
                if stock_box:
                    raise CamFcError("三维精加工还不支持倾斜面（3+2）；先用三轴")
                try:
                    mv, _info = cam_finish3d.moves(m.Shape, spec0, top=top, stock_hi_z=float(stock_top), prev_ops=kinds_done)
                except cam_finish3d.Finish3dError as e:
                    raise CamFcError(str(e)) from e
                spec, label = spec0, spec0.get("title", cam_finish3d.TITLES[spec0["type"]])
            elif spec0["type"] in cam_rough3d.KINDS:      # 三维开粗、残料开粗（ADR-0167）：问渠自己分层，每层用 Adaptive2d 清料
                bb0 = exact_bbox(shape)
                ss = (0.0,) * 4 if stock_box else s4      # 倾斜面的毛坯已在 stock_work 里（ADR-0284）
                lo = (bb0.XMin - ss[0], bb0.YMin - ss[2], bb0.ZMin - top - (0.0 if stock_box else float(stock_bottom)))
                hi = (bb0.XMax + ss[1], bb0.YMax + ss[3], float(stock_top))
                prev = [(cam_rough3d.R3_spec(o), o["moves"]) for o in prog_ops]
                rest = spec0["type"] == "rest3d"
                by_ops = rest and not spec0.get("rest_ref")   # 残料来源 = 参考刀（ADR-0266）：不看前面的工序
                fn = sm_top = None
                # 毛坯模型（ADR-0337）：三轴的三维开粗按模型的料顶分层（模型外面是空气）；按工序算残料的残料开粗，料顶的初始毛坯按模型形状
                use_sm = stock_shape is not None and not frame and not spec0.get("rest_ref")
                if use_sm and not rest:
                    sm_top = _stock_model_top(top, lo, hi, stock_shape)
                    hi = (hi[0], hi[1], min(hi[2], sm_top.z_max)) if math.isfinite(sm_top.z_max) else hi
                if frame or (by_ops and rest_from) or (use_sm and rest):   # 倾斜面里、或前面有别的装夹的工序（ADR-0258）：料顶按 dexel 算
                    fn = _rest5x_top(frame, top, stock_work or (lo, hi),
                                     ([{"tool": o["tool"], "moves": o["moves"], "frame": _prog_frame(frame, top)} for o in prog_ops]
                                      + list(rest_from)) if by_ops else [], m.Shape, spec0,
                                     stock_tri=triangles_of(stock_shape, top) if use_sm else None)
                    if by_ops and not prog_ops and not rest_from:
                        raise CamFcError("残料开粗前面要有别的铣削工序（它只铣前面工序剩下的料）")
                    if not math.isfinite(fn.z_max):
                        raise CamFcError("{}：这个方向上已经没有料了".format(spec0.get("title", "三维开粗")))
                    hi = (hi[0], hi[1], max(fn.z_max, bb0.ZMax - top))
                    prev = []
                try:
                    if (spec0.get("link") or {}).get("entry") == "predrill" and (frame or stock_box):
                        raise CamFcError("{}：倾斜面装夹里的三维开粗还不支持预钻孔下刀，改螺旋或直插".format(spec0.get("title", "三维开粗")))
                    mv, _info = cam_rough3d.moves(m.Shape, spec0, top=top, stock_lo=lo, stock_hi=hi, prev_ops=prev, stock_top=fn,
                                                  stock_model=sm_top)
                except cam_rough3d.Rough3dError as e:
                    raise CamFcError(str(e)) from e
                holes = _info.get("holes", [])           # 预钻孔下刀（ADR-0298）
                spec, label = spec0, spec0.get("title", "三维残料开粗" if spec0["type"] == "rest3d" else "三维开粗")
            elif spec0["type"] == "chain":              # 按链铣轮廓（ADR-0300）：从毛坯顶面切到链的高度
                from . import cam_chain

                if frame or stock_box:
                    raise CamFcError("{}：倾斜面（3+2）装夹里还不能按链铣轮廓".format(spec0.get("title", "按链铣轮廓")))
                try:
                    mv = cam_chain.moves(m.Shape, spec0, float(stock_top), top)
                except cam_chain.ChainError as e:
                    raise CamFcError(str(e)) from e
                spec, label = spec0, spec0.get("title", "按链铣轮廓")
                mv = _region(mv, spec, shape, label, frame or stock_box, float(stock_top))
            elif _own(spec0):
                spec, mv, label = spec0, own_moves(spec0, m.Shape), spec0.get("title", spec0["type"])
            elif face_own(spec0):                       # 面铣之字形 / 单向 / 最后一刀精铣：问渠自己算（ADR-0285）
                if stock_box:
                    raise CamFcError("倾斜面上的面铣只能用“沿用原来”的走刀方式")
                bb0 = exact_bbox(shape)
                spec, label = spec0, spec0.get("title", "面铣")
                mv = face_moves(spec0, (bb0.XMin - s4[0], bb0.YMin - s4[2], bb0.XMax + s4[1], bb0.YMax + s4[3]), float(stock_top),
                                float(spec0.get("allow_floor") or 0.0))
                mv = _region(mv, spec, shape, label, False, float(stock_top))
                lk = spec.get("link") or {}
                if lk:
                    mv, holes = _relink(mv, spec, lk, float(stock_top), bb0)
            else:
                spec, fops = next(done)              # 型腔按深度分组的几个 FreeCAD 工序（ADR-0276）：刀路按浅到深接起来，算一道工序
                fin = finish_of(spec) if spec["type"] == "pocket" else None
                nr = int(spec.get("_rough_ops") or len(fops))
                mv = []
                for i, op in enumerate(fops):
                    seg = commands_to_moves(op.Path.Commands, top)
                    if fin and i >= nr and fin.get("feed_mm_min"):     # 底面、侧壁精修单独进给（ADR-0304）
                        seg = finish_feed(seg, fin["feed_mm_min"])
                    mv += seg
                op, label = fops[0], fops[0].Label
                cm = str(getattr(op, "CutMode", "") or "")               # 型腔声明的顺 / 逆铣：仿真逐刀位核对（书 10 章④）
                if cm in ("Climb", "Conventional"):
                    spec = {**spec, "_cut_mode": cm.lower()}
                lk = spec.get("link") or {}
                if spec["type"] == "profile" and spec.get("lead", True):      # 外轮廓：圆弧切入切出（半径缺省 = 刀具半径，ADR-0274 可设）
                    from analysis.cam import paths as P

                    mv = P.lead_arcs(mv, float(lk.get("lead_r_mm") or 0.0) or float(spec["tool"]["diameter_mm"]) / 2,
                                     safe=max((x["z"] for x in mv if x["t"] == "rapid"), default=5.0), comp=spec.get("comp"))
                mv = _region(mv, spec, shape, label, frame or stock_box, float(stock_top))
                if lk and spec["type"] in LINK_KINDS:
                    mv, holes = _relink(mv, spec, lk, float(stock_top), None if stock_box else exact_bbox(shape))
            if not mv:
                raise CamFcError(f"FreeCAD 的 {label} 没有出刀路")
            if (spec.get("link") or {}).get("entry") == "predrill":
                if not (spec["link"].get("predrill") or {}).get("tool"):
                    raise CamFcError(f"{label}：下刀方式是预钻孔，但没有选钻头")
                if holes:                                # 下面都没料（例如从毛坯外下刀）就不用钻
                    prog_ops.append(predrill_op(spec, holes, float(stock_top), label))
            t = spec["tool"]
            extra = ({"ae_set": float(spec.get("step_over_pct", 20)) / 100 * float(t["diameter_mm"])}
                     if spec["type"] in ("adaptive", "rough3d", "rest3d") else {})
            st = sim_tool(t, int(spec["number"]))
            if st["kind"] == "thread_mill":           # 按齿根圆柱去料（ADR-0294：外螺纹刚好扫到大径）
                st["core_d"] = thread_core_d(spec["type"], float(t["diameter_mm"]), spec)
            kinds_done.append((spec["type"], cam_rough3d.R3_spec({"tool": st})))
            if spec.get("_cut_mode"):
                extra = {**extra, "cut_mode": spec["_cut_mode"]}
            if spec["type"] in ("pocket", "rest"):      # 型腔逐环接触角（书 36 章④）
                extra = {**extra, "ae_step": float(spec.get("step_over_pct", 40)) / 100 * float(t["diameter_mm"])}
            prog_ops.append({**extra, "tool": st,
                             "spindle": {"rpm": float(spec["rpm"])}, "moves": mv, "title": label,
                             "safe": max((x["z"] for x in mv if x["t"] == "rapid"), default=5.0)})
        bb = exact_bbox(shape)
        stock = {"box": [bb.XMin - s4[0], bb.YMin - s4[2], bb.XMax + s4[1], bb.YMax + s4[3]], "top": float(stock_top),
                 "height": bb.ZLength + float(stock_top) + float(stock_bottom)}
        return {"number": number, "title": title, "ops": prog_ops, "generator": "FreeCAD CAM",
                "fc_precision": {"area_accuracy_mm": AREA_ACCURACY, "area_deflection_mm": AREA_DEFLECTION,
                                 "surface_deflection_mm": SURF_DEFLECTION, "arc_sag_mm": ARC_SAG}}, stock


# ---------------------------------------------------------------- 测头测量（ADR-0245）
PROBE_AXIS_TOL = 1e-6        # 竖直圆柱、法向沿坐标轴：方向余弦差不超过它


def _axis_of(v):
    """单位向量沿哪根坐标轴：('x' | 'y' | 'z', ±1)，都不沿返回 None"""
    for i, a in enumerate("xyz"):
        c = (v.x, v.y, v.z)[i]
        if abs(abs(c) - 1.0) < PROBE_AXIS_TOL:
            return a, (1 if c > 0 else -1)
    return None


def _plane_normal(f):
    u0, u1, v0, v1 = f.ParameterRange
    return f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)


def probe_items(shape, faces, ball_d: float) -> list[dict]:
    """点选的面 → 测量项（ADR-0245 第 2 条，程序坐标：Z0 在零件顶面）。
    一个竖直圆柱面：凹 = 孔、凸 = 外圆；两个平行竖直平面（法向沿 X 或 Y）：法向相对 = 槽、相背 = 凸台；一个平面：单面（±X、±Y、+Z）"""
    top = shape.BoundBox.ZMax
    r = float(ball_d) / 2
    need_h = float(ball_d) + 2.0
    fs = [shape.getElement(n) for n in faces]
    if not fs:
        raise CamFcError("测头测量：先在视图里点选要测的面")

    def mid_z(zlo, zhi, what):
        if zhi - zlo < need_h - 1e-9:
            raise CamFcError(f"测头测量：{what}高 {zhi - zlo:.3f} mm，放不下 Ø{ball_d:g} 的测针球（至少要球径 + 2 mm）")
        return (zlo + zhi) / 2 - r - top          # 球心在面的高度中间；Z 写刀尖（球最低点）

    if len(fs) == 1 and type(fs[0].Surface).__name__ == "Cylinder":
        f = fs[0]
        c = f.Surface
        if _axis_of(c.Axis) is None or _axis_of(c.Axis)[0] != "z":
            raise CamFcError("测头测量：圆柱面的轴线要竖直（沿 Z）")
        u0, u1, v0, v1 = f.ParameterRange
        if u1 - u0 < 2 * math.pi - 1e-6:
            raise CamFcError("测头测量：圆柱面不是整圈（四个测点要都在面上）")
        p = f.valueAt(u0, (v0 + v1) / 2)
        n = f.normalAt(u0, (v0 + v1) / 2)
        out = (p.x - c.Center.x) * n.x + (p.y - c.Center.y) * n.y
        bb = f.BoundBox
        kind = "boss" if out > 0 else "bore"
        it = {"kind": kind, "x": float(c.Center.x), "y": float(c.Center.y), "z": mid_z(bb.ZMin, bb.ZMax, "圆柱面"),
              "d": 2 * float(c.Radius)}
        if kind == "boss":
            it["top"] = float(bb.ZMax) - top
        return [it]
    if any(type(f.Surface).__name__ != "Plane" for f in fs) or len(fs) > 2:
        raise CamFcError("测头测量：只认一个竖直圆柱面（孔 / 外圆）、两个平行竖直平面（槽 / 凸台）或一个平面（单面）")
    if len(fs) == 1:
        f = fs[0]
        ax = _axis_of(_plane_normal(f))
        if ax is None or ax == ("z", -1):
            raise CamFcError("测头测量：单面的法向要沿 ±X、±Y 或 +Z（朝下的面测不到）")
        a, s = ax
        cm = f.CenterOfMass
        if not f.isInside(cm, 1e-6, True):
            raise CamFcError("测头测量：面的中心不在面上（环形或不规则的面），换一个面测")
        bb = f.BoundBox
        if a == "z":
            return [{"kind": "surface", "axis": "z", "sign": -1, "x": float(cm.x), "y": float(cm.y), "z": float(bb.ZMax) - top}]
        it = {"kind": "surface", "axis": a, "sign": -s, "x": float(cm.x), "y": float(cm.y), "z": mid_z(bb.ZMin, bb.ZMax, "平面")}
        return [it]
    (fa, fb) = fs
    na, nb = _axis_of(_plane_normal(fa)), _axis_of(_plane_normal(fb))
    if na is None or nb is None or na[0] != nb[0] or na[0] == "z" or na[1] == nb[1]:
        raise CamFcError("测头测量：两个面要平行、法向沿 X 或 Y 且方向相反（槽或凸台的两侧）")
    a = na[0]
    i = "xyz".index(a)
    pa, pb = (fa.BoundBox, fb.BoundBox)
    ca = (pa.XMin + pa.XMax) / 2 if a == "x" else (pa.YMin + pa.YMax) / 2
    cb = (pb.XMin + pb.XMax) / 2 if a == "x" else (pb.YMin + pb.YMax) / 2
    lo_f, hi_f, lo_n = (fa, fb, na[1]) if ca < cb else (fb, fa, nb[1])
    kind = "pocket" if lo_n > 0 else "web"           # 槽：低的那面法向朝 +（朝槽里）；凸台：朝 −（朝外）
    w = abs(cb - ca)
    o = "y" if a == "x" else "x"
    j = "xyz".index(o)
    blo = [lo_f.BoundBox.XMin, lo_f.BoundBox.YMin][j], [lo_f.BoundBox.XMax, lo_f.BoundBox.YMax][j]
    bhi = [hi_f.BoundBox.XMin, hi_f.BoundBox.YMin][j], [hi_f.BoundBox.XMax, hi_f.BoundBox.YMax][j]
    olo, ohi = max(blo[0], bhi[0]), min(blo[1], bhi[1])
    if ohi - olo < float(ball_d) - 1e-9:
        raise CamFcError("测头测量：两个面在侧向重叠的部分放不下测针球")
    zlo = max(fa.BoundBox.ZMin, fb.BoundBox.ZMin)
    zhi = min(fa.BoundBox.ZMax, fb.BoundBox.ZMax)
    ctr = [0.0, 0.0]
    ctr[i] = (ca + cb) / 2
    ctr[j] = (olo + ohi) / 2
    it = {"kind": kind, "axis": a, "x": ctr[0], "y": ctr[1], "z": mid_z(zlo, zhi, "两面重叠部分"), "w": float(w)}
    if kind == "web":
        it["top"] = float(max(fa.BoundBox.ZMax, fb.BoundBox.ZMax)) - top
    return [it]
