"""在视图里直接画加工边界 / 避让区（ADR-0351，对标清单 H3）：点出来的点 → 检查 → 草图（Sketcher，可以再进草图编辑）→ 挂到工序上。
纯计算部分（射线落到画图平面、吸附到零件顶点、多边形检查、输入坐标解析）不依赖 FreeCAD；生成草图要 FreeCAD。"""

from __future__ import annotations

import math
import re

KINDS = ("polygon", "rect", "circle")     # 多边形 / 矩形（两个对角）/ 圆（圆心 + 圆上一点，或 X Y R）
ROLES = ("boundary", "avoid")             # 画的是加工边界 / 避让区
MIN_LEN = 1e-3                            # 相邻两点近于 0.001 mm 算同一点
MIN_AREA = 1e-4                           # 面积小于 0.0001 mm² 算没围出地方


class DrawError(ValueError):
    pass


def ray_plane(p, d, z: float):
    """视线（过 p、方向 d）落到 Z = z 平面上的点 (x, y)；视线和平面平行（侧视）返回 None"""
    if abs(d[2]) < 1e-9:
        return None
    t = (z - p[2]) / d[2]
    return (p[0] + t * d[0], p[1] + t * d[1])


def snap_xy(q, verts, tol: float):
    """q 离零件某个顶点（只看 XY）不到 tol 就吸到那个顶点；返回 (x, y), 吸上了没有"""
    best, bd = None, tol
    for v in verts:
        dd = math.hypot(v[0] - q[0], v[1] - q[1])
        if dd <= bd:
            best, bd = v, dd
    return ((float(best[0]), float(best[1])), True) if best is not None else ((float(q[0]), float(q[1])), False)


def _cross(o, a, b) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _seg_hit(a, b, c, d) -> bool:
    """线段 ab 与 cd 相交（含端点碰到、共线重叠）"""
    d1, d2, d3, d4 = _cross(c, d, a), _cross(c, d, b), _cross(a, b, c), _cross(a, b, d)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and 0 not in (d1, d2, d3, d4):
        return True

    def on(p, q, r, s):
        return abs(s) < 1e-12 and min(p[0], q[0]) - 1e-12 <= r[0] <= max(p[0], q[0]) + 1e-12 \
            and min(p[1], q[1]) - 1e-12 <= r[1] <= max(p[1], q[1]) + 1e-12
    return on(c, d, a, d1) or on(c, d, b, d2) or on(a, b, c, d3) or on(a, b, d, d4)


def area(pts) -> float:
    """多边形有向面积（逆时针为正）"""
    return 0.5 * sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))


def clean_polygon(pts) -> list:
    """点出来的多边形 → 去掉重复点（含最后点回到第一点）、检查至少三个点、围出面积、边不自相交；不行报 DrawError"""
    out = []
    for p in pts:
        p = (float(p[0]), float(p[1]))
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) >= MIN_LEN:
            out.append(p)
    while len(out) > 1 and math.hypot(out[0][0] - out[-1][0], out[0][1] - out[-1][1]) < MIN_LEN:
        out.pop()
    if len(out) < 3:
        raise DrawError("画边界：多边形至少要三个不同的点")
    n = len(out)
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):        # 相邻的两条边共一个端点，不算
                continue
            if _seg_hit(out[i], out[(i + 1) % n], out[j], out[(j + 1) % n]):
                raise DrawError(f"画边界：第 {i + 1} 条边和第 {j + 1} 条边交叉了，边界不能自己打结")
    if abs(area(out)) < MIN_AREA:
        raise DrawError("画边界：这些点在一条线上，没围出地方")
    return out


def rect_points(a, b) -> list:
    """两个对角点 → 矩形四个角（逆时针）"""
    x0, x1 = sorted((float(a[0]), float(b[0])))
    y0, y1 = sorted((float(a[1]), float(b[1])))
    if x1 - x0 < MIN_LEN or y1 - y0 < MIN_LEN:
        raise DrawError("画边界：矩形的两个对角点要在 X、Y 两个方向都错开")
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def circle_of(c, p) -> tuple:
    """圆心 c、圆上一点 p → (cx, cy, r)"""
    r = math.hypot(float(p[0]) - float(c[0]), float(p[1]) - float(c[1]))
    if r < MIN_LEN:
        raise DrawError("画边界：圆的半径不能是 0")
    return (float(c[0]), float(c[1]), r)


def parse_points(text: str) -> list:
    """输入的坐标“X Y; X Y; …”（也认逗号、换行分隔，数字可带 X / Y 字母）→ [(x, y), …]；圆可以写一组“X Y R”→ [(x, y, r)]"""
    groups = [g for g in re.split(r"[;\n]+", (text or "").replace(chr(0xFF1B), ";")) if g.strip()]
    out = []
    for g in groups:
        nums = re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", g)
        if len(nums) not in (2, 3) or (len(nums) == 3 and len(groups) > 1):
            raise DrawError(f"画边界：看不懂“{g.strip()}”——每组写 X Y，组之间用分号隔开（圆可以只写一组 X Y R）")
        out.append(tuple(float(v) for v in nums))
    return out


def shape_of(kind: str, pts) -> dict:
    """画法 + 点 → {"kind": "polygon", "pts": […]} 或 {"kind": "circle", "c": (x, y), "r": r}；点数不对、形状不对报 DrawError"""
    if kind not in KINDS:
        raise DrawError(f"画边界：画法“{kind}”不认识（polygon / rect / circle）")
    if kind == "circle":
        if len(pts) == 1 and len(pts[0]) == 3:
            if pts[0][2] < MIN_LEN:
                raise DrawError("画边界：圆的半径不能是 0")
            return {"kind": "circle", "c": (float(pts[0][0]), float(pts[0][1])), "r": float(pts[0][2])}
        if len(pts) != 2:
            raise DrawError("画边界：圆要两个点（圆心、圆上一点），或者写一组 X Y R")
        cx, cy, r = circle_of(pts[0], pts[1])
        return {"kind": "circle", "c": (cx, cy), "r": r}
    if any(len(p) != 2 for p in pts):
        raise DrawError("画边界：多边形、矩形的每个点只写 X Y")
    if kind == "rect":
        if len(pts) != 2:
            raise DrawError("画边界：矩形要两个对角点")
        return {"kind": "polygon", "pts": rect_points(pts[0], pts[1])}
    return {"kind": "polygon", "pts": clean_polygon(pts)}


def plane_z(job) -> float:
    """画图平面高度：毛坯顶面（零件最高处 + 毛坯顶面高出零件的量）"""
    from freecad_addon.fc import cam_objects as CO

    m = getattr(job, "Model", None)
    top = float(m.Shape.BoundBox.ZMax) if m is not None and getattr(m, "Shape", None) is not None and not m.Shape.isNull() else 0.0
    return top + CO.stock_top(job)


def model_vertices(job) -> list:
    """零件顶点的 XY（吸附用）"""
    m = getattr(job, "Model", None)
    if m is None or getattr(m, "Shape", None) is None or m.Shape.isNull():
        return []
    return [(float(v.X), float(v.Y)) for v in m.Shape.Vertexes]


def make_sketch(doc, shape: dict, z: float, label: str, job=None):
    """形状 → 草图（放在 Z = z 的水平面上；多边形各边首尾重合约束，可以进草图编辑再改）；放进作业里"""
    import FreeCAD as App
    import Part

    sk = doc.addObject("Sketcher::SketchObject", "WqCamDrawn")
    sk.Label = label
    sk.Placement = App.Placement(App.Vector(0, 0, z), App.Rotation())
    if shape["kind"] == "circle":
        (cx, cy), r = shape["c"], shape["r"]
        sk.addGeometry(Part.Circle(App.Vector(cx, cy, 0), App.Vector(0, 0, 1), r), False)
    else:
        import Sketcher

        pts = shape["pts"]
        n = len(pts)
        for i in range(n):
            a, b = pts[i], pts[(i + 1) % n]
            sk.addGeometry(Part.LineSegment(App.Vector(a[0], a[1], 0), App.Vector(b[0], b[1], 0)), False)
        for i in range(n):
            sk.addConstraint(Sketcher.Constraint("Coincident", i, 2, (i + 1) % n, 1))
    doc.recompute()
    if job is not None and hasattr(job, "addObject"):
        job.addObject(sk)
    return sk


def draw(op, job, role: str, kind: str, pts):
    """画好的点 → 草图并挂到工序上：边界 → 加到 BoundarySketches、边界方式改成“选中的草图”；避让区 → 加到 AvoidSketches。返回草图"""
    if role not in ROLES:
        raise DrawError(f"画边界：用途“{role}”不认识（boundary / avoid）")
    shape = shape_of(kind, pts)
    doc = op.Document
    doc.openTransaction("画加工边界" if role == "boundary" else "画避让区")
    try:
        label = f"{op.Label} 加工边界" if role == "boundary" else f"{op.Label} 避让区"
        sk = make_sketch(doc, shape, plane_z(job), label, job)
        if role == "boundary":
            op.BoundarySketches = list(op.BoundarySketches or []) + [sk]
            op.BoundaryMode = "curves"
        else:
            op.AvoidSketches = list(op.AvoidSketches or []) + [sk]
    finally:
        doc.commitTransaction()
    return sk
