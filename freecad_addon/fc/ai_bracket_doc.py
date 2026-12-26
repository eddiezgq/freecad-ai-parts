"""AI 设计的电机安装支架放进 FreeCAD（ADR-0331 第五节）：尺寸表驱动的 PartDesign 零件、三视图。由 ai_part_doc.place 调用。"""

from __future__ import annotations

import math

import FreeCAD

from assist import bracket_design as D
from assist import flange_model as FM
from assist.flange_design import tap_drill
from assist.i18n import tr as T
from freecad_addon.fc import ai_design_doc as A
from freecad_addon.fc import ai_part_doc as P

V = FreeCAD.Vector
DrawingError = A.DrawingError


class Sizes:
    """尺寸表：一格一个尺寸，有别名；草图约束和特征参数都引用它"""

    def __init__(self, doc, label: str):
        self.sheet = doc.addObject("Spreadsheet::Sheet", "AiPartSizes")
        self.sheet.Label = label
        self.sheet.set("A1", T("尺寸"))
        self.sheet.set("B1", "mm")
        self.row = 1

    def add(self, alias: str, name: str, value) -> None:
        """value：数，或引用别的格子的算式（以 = 开头）"""
        self.row += 1
        self.sheet.set(f"A{self.row}", name)
        self.sheet.set(f"B{self.row}", value if isinstance(value, str) else f"{value:.10g}")
        self.sheet.setAlias(f"B{self.row}", alias)

    def ref(self, expr: str) -> str:
        """算式里的别名换成“表名.别名”"""
        import re

        return re.sub(r"\b([A-Z][A-Za-z0-9]*)\b", lambda m: f"{self.sheet.Name}.{m[1]}", expr)


def _plus(y: str, r: str) -> str:
    """y + r；y 是负的（-(…)）时写成 -(… - r)，尺寸约束才是正数"""
    return f"-({y[2:-1]} - ({r}))" if y.startswith("-(") else f"{y} + ({r})"


class Sketch:
    """每个点的坐标都由尺寸表给的草图。expr 是用别名写的算式，"0" 表示在坐标轴上"""

    def __init__(self, body, sizes: Sizes, plane: str, label: str, offset: str = "0"):
        self.s, self.sk = sizes, P._sketch(body, plane, 0.0, label)
        if offset != "0":
            self.sk.setExpression("AttachmentOffset.Base.z", sizes.ref(offset))

    def _value(self, expr: str) -> float:
        cells = {}
        for r in range(2, self.s.row + 1):
            cells[self.s.sheet.getAlias(f"B{r}")] = float(self.s.sheet.get(f"B{r}"))
        text = expr.replace("sin(", "_sin(").replace("cos(", "_cos(").replace(" deg", "")
        return float(eval(text, {"__builtins__": {}}, {**cells, "_sin": lambda a: math.sin(math.radians(a)), "_cos": lambda a: math.cos(math.radians(a))}))

    def _bind(self, kind: str, geo: int, pos: int, expr: str) -> None:
        import Sketcher

        if expr == "0":
            self.sk.addConstraint(Sketcher.Constraint("PointOnObject", geo, pos, -2 if kind == "DistanceX" else -1))
            return
        neg = expr.startswith("-")
        body = expr[1:] if neg else expr
        ends = (geo, pos, -1, 1) if neg else (-1, 1, geo, pos)
        k = self.sk.addConstraint(Sketcher.Constraint(kind, *ends, abs(self._value(body))))
        self.sk.setExpression(f"Constraints[{k}]", self.s.ref(body))

    def _num(self, expr: str) -> float:
        return -self._value(expr[1:]) if expr.startswith("-") else (0.0 if expr == "0" else self._value(expr))

    def polygon(self, pts: list[tuple[str, str]]) -> None:
        import Part
        import Sketcher

        xy = [V(self._num(x), self._num(y), 0) for x, y in pts]
        ids = [self.sk.addGeometry(Part.LineSegment(a, b), False) for a, b in zip(xy, [*xy[1:], xy[0]], strict=True)]
        for i, k in enumerate(ids):
            self.sk.addConstraint(Sketcher.Constraint("Coincident", k, 2, ids[(i + 1) % len(ids)], 1))
        for k, (x, y) in zip(ids, pts, strict=True):
            self._bind("DistanceX", k, 1, x)
            self._bind("DistanceY", k, 1, y)

    def circle(self, x: str, y: str, d: str) -> None:
        import Part
        import Sketcher

        i = self.sk.addGeometry(Part.Circle(V(self._num(x), self._num(y), 0), V(0, 0, 1), self._value(d) / 2), False)
        self._bind("DistanceX", i, 3, x)
        self._bind("DistanceY", i, 3, y)
        k = self.sk.addConstraint(Sketcher.Constraint("Diameter", i, self._value(d)))
        self.sk.setExpression(f"Constraints[{k}]", self.s.ref(d))


    def rounded(self, x: str, y0: str, y1: str, r: str) -> None:
        """对称于 x = 0 的圆角矩形：x 半宽，y0、y1 下、上边"""
        import Part
        import Sketcher

        X, a, b, R = self._num(x), self._num(y0), self._num(y1), self._num(r)
        c = Sketcher.Constraint
        ends = [((-X + R, a), (X - R, a)), ((X, a + R), (X, b - R)), ((X - R, b), (-X + R, b)), ((-X, b - R), (-X, a + R))]
        lines = [self.sk.addGeometry(Part.LineSegment(V(*p, 0), V(*q, 0)), False) for p, q in ends]
        arcs = [self.sk.addGeometry(Part.ArcOfCircle(Part.Circle(V(cx, cy, 0), V(0, 0, 1), R), math.radians(d), math.radians(d + 90)), False)
                for cx, cy, d in ((X - R, a + R, 270), (X - R, b - R, 0), (-X + R, b - R, 90), (-X + R, a + R, 180))]
        # 八个接头的坐标直接由尺寸表给、圆心和接头对齐，不用相切约束。用“相切”时求解器在接头处留下极小的缝，
        # 拉伸出来的面在 Windows 上的问渠 CAD 里不合格，后面的倒圆全做不成（2026-12-26 服务器实测）
        for i in range(4):                                   # 边 i 的终点接圆角 i 的起点，圆角 i 的终点接下一条边
            self.sk.addConstraint(c("Coincident", lines[i], 2, arcs[i], 1))
            self.sk.addConstraint(c("Coincident", arcs[i], 2, lines[(i + 1) % 4], 1))
        xr, up, dn = f"{x} - ({r})", _plus(y0, r), f"{y1} - ({r})"
        for i, (p, q) in enumerate((((f"-({xr})", y0), (xr, y0)), ((x, up), (x, dn)), ((xr, y1), (f"-({xr})", y1)), ((f"-({x})", dn), (f"-({x})", up)))):
            for pos, (u, v) in ((1, p), (2, q)):
                self._bind("DistanceX", lines[i], pos, u)
                self._bind("DistanceY", lines[i], pos, v)
        for i in range(4):                                   # 圆心：和一头对齐；到两头等距，另一头自然也对齐
            self.sk.addConstraint(c("Horizontal" if i % 2 else "Vertical", arcs[i], 3, arcs[i], 1))

    def half_disc(self, x: str, y: str, d: str, upper: bool) -> None:
        """半圆片：直边水平、过圆心"""
        import Part
        import Sketcher

        cx, cy, R = self._num(x), self._num(y), self._value(d) / 2
        c, a0 = Sketcher.Constraint, 0.0 if upper else math.pi
        arc = self.sk.addGeometry(Part.ArcOfCircle(Part.Circle(V(cx, cy, 0), V(0, 0, 1), R), a0, a0 + math.pi), False)
        s = 1 if upper else -1
        line = self.sk.addGeometry(Part.LineSegment(V(cx - s * R, cy, 0), V(cx + s * R, cy, 0)), False)
        self.sk.addConstraint(c("Coincident", arc, 2, line, 1))
        self.sk.addConstraint(c("Coincident", line, 2, arc, 1))
        self.sk.addConstraint(c("Horizontal", line))
        self.sk.addConstraint(c("PointOnObject", arc, 3, line))
        self._bind("DistanceX", arc, 3, x)
        self._bind("DistanceY", arc, 3, y)
        k = self.sk.addConstraint(c("Diameter", arc, 2 * R))
        self.sk.setExpression(f"Constraints[{k}]", self.s.ref(d))


def through(body, sk: Sketch, sizes: Sizes, label: str, depth: str):
    f = body.newObject("PartDesign::Pocket", "Pocket")
    f.Profile, f.Label, f.Type, f.Reversed = sk.sk, label, "Length", True
    f.setExpression("Length", sizes.ref(depth))
    sk.sk.Visibility = False
    return f


def pad(body, sk: Sketch, sizes: Sizes, label: str, length: str):
    f = body.newObject("PartDesign::Pad", "Pad")
    f.Profile, f.Label = sk.sk, label
    f.setExpression("Length", sizes.ref(length))
    sk.sk.Visibility = False
    return f


def settle(doc, body) -> None:
    """重算到棱的内部名字不再变。FreeCAD 1.1.4 里由草图顶点拉出来的棱，头两三次重算名字各不相同；
    倒圆特征按名字记棱，名字没稳就记下，改一次尺寸圆角就报“棱找不到”（2026-12-25 实测）"""
    def names():
        shape = body.Tip.Shape
        get = getattr(shape, "getElementMappedName", None)
        return [get(f"Edge{i}") for i in range(1, len(shape.Edges) + 1)] if get else []
    old = None
    for _ in range(8):
        now = names()
        if now == old:
            return
        old = now
        for o in body.Group:
            o.touch()
        doc.recompute()


def _on_segment(edges, a, b) -> list[str]:
    """合起来正好盖住线段 a–b 的棱（通常一条；共面的面没有合并时会断成几条）"""
    length = (b - a).Length
    d = (b - a) / length
    hit, total = [], 0.0
    for name, p, q in edges:
        inside = all(-1e-4 <= (x - a).dot(d) <= length + 1e-4 and (x - a - d * (x - a).dot(d)).Length < 1e-4 for x in (p, q))
        if inside and (q - p).Length > 1e-6:
            hit.append(name)
            total += (q - p).Length
    return hit if abs(total - length) < 1e-3 else []


def _is_circle(e, center, r: float) -> bool:
    try:
        c = e.Curve
    except TypeError:                                        # 圆角交汇处的棱，FreeCAD 说不出是什么曲线
        return False
    return e.isClosed() and hasattr(c, "Radius") and abs(c.Radius - r) < 1e-4 and (c.Center - center).Length < 1e-4


def fillet(body, base, segments, radius: str, sizes: Sizes, label: str, circles=()):
    """segments：要倒圆的直棱（两端点）；circles：要倒圆的整圆（圆心, 半径）"""
    names = []
    for c, r in circles:
        hit = [f"Edge{i}" for i, e in enumerate(base.Shape.Edges, 1) if _is_circle(e, V(*c), r)]
        if len(hit) != 1:
            raise DrawingError(T("三维特征算不出来：找不到要倒圆的内棱"))
        names += hit
    edges = [(f"Edge{i}", e.Vertexes[0].Point, e.Vertexes[-1].Point) for i, e in enumerate(base.Shape.Edges, 1) if e.Vertexes]
    for a, b in segments:
        hit = _on_segment(edges, V(*a), V(*b))
        if not hit:
            near = [f"{n} {tuple(round(c, 3) for c in p)}-{tuple(round(c, 3) for c in q)}" for n, p, q in edges
                    if min((p - V(*a)).Length, (q - V(*a)).Length, (p - V(*b)).Length, (q - V(*b)).Length) < 1e-3]
            print(f"AI part fillet: no edge on {a}-{b} of {base.Name}; touching: {near}", flush=True)
            raise DrawingError(T("三维特征算不出来：找不到要倒圆的内棱"))
        names += hit
    f = body.newObject("PartDesign::Fillet", "Fillet")
    f.Base, f.Label = (base, names), label
    f.setExpression("Radius", sizes.ref(radius))
    base.Visibility = False
    return f


def build_body(doc, g: dict, label: str):
    from assist.bracket_model import inner_edges

    m = g["motor"]
    s = Sizes(doc, T(f"{label} 尺寸表"))
    for alias, name, value in (
            ("Length", "底板长", g["length_mm"]), ("Width", "支架宽", g["width_mm"]), ("BaseThk", "底板厚", g["base_thickness_mm"]),
            ("PlateThk", "立板厚", g["plate_thickness_mm"]), ("RibThk", "筋厚", g["rib_thickness_mm"]), ("AxisHeight", "电机轴线高", g["axis_height_mm"]),
            ("PlateHeight", "总高", f"=AxisHeight + {g['height_mm'] - g['axis_height_mm']:g}"), ("InnerR", "内角圆角", g["fillet_mm"]), ("RibLand", "筋的平头", g["rib_land_mm"]),
            ("HoleXa", "底板孔 x（近）", g["hole_x1_mm"]), ("HoleXb", "底板孔 x（远）", g["hole_x2_mm"]), ("HolePitchY", "底板孔横向孔距", g["hole_pitch_y_mm"]),
            ("HoleD", "底板孔径", g["base"]["hole_d_mm"]), ("PilotD", "止口孔径", g["pilot_mm"]), ("MotorPCD", "电机孔分布圆", m["pcd_mm"]),
            ("MotorTap", "电机孔底孔径", tap_drill(m))):
        s.add(alias, T(name), value)
    doc.recompute()
    body = doc.addObject("PartDesign::Body", "AiBracket")
    body.Label = label
    sk = Sketch(body, s, "XZ_Plane", T("L 形轮廓 草图"), offset="-(Width / 2)")
    sk.polygon([("0", "0"), ("Length", "0"), ("Length", "BaseThk"), ("PlateThk", "BaseThk"), ("PlateThk", "PlateHeight"), ("0", "PlateHeight")])
    tip = pad(body, sk, s, T("底板和立板"), "Width")
    if g["rib_thickness_mm"]:
        sk = Sketch(body, s, "XZ_Plane", T("筋 草图"), offset="Width / 2 - RibThk")
        sk.polygon([("PlateThk", "BaseThk"), ("Length", "BaseThk"), ("Length", "BaseThk + RibLand"), ("PlateThk + RibLand", "PlateHeight"), ("PlateThk", "PlateHeight")])
        rib = pad(body, sk, s, T("筋"), "RibThk")
        doc.recompute()
        tip = body.newObject("PartDesign::Mirrored", "Mirrored")
        tip.Originals, tip.Label = [rib], T("另一侧的筋")
        tip.MirrorPlane = (next(o for o in body.Origin.OriginFeatures if o.Role == "XZ_Plane"), [""])
        body.Tip = tip
    doc.recompute()
    settle(doc, body)
    fillet(body, tip, inner_edges(g), "InnerR", s, T("内角圆角"))
    sk = Sketch(body, s, "YZ_Plane", T("止口孔 草图"))
    sk.circle("0", "AxisHeight", "PilotD")
    through(body, sk, s, T("止口孔"), "PlateThk")
    sk = Sketch(body, s, "YZ_Plane", T(f"电机安装孔 {m['size']} 草图"))
    for i in range(m["count"]):
        deg = (m["offset_deg"] + 360 * i / m["count"]) % 360
        c, sn = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        ref = math.degrees(math.acos(min(1.0, abs(c))))
        x = "0" if abs(c) < 1e-9 else f"{'-' if c < 0 else ''}(MotorPCD / 2 * cos({ref:.10g} deg))"
        y = "AxisHeight" if abs(sn) < 1e-9 else f"AxisHeight {'-' if sn < 0 else '+'} MotorPCD / 2 * sin({ref:.10g} deg)"
        sk.circle(x, y, "MotorTap")
    through(body, sk, s, T(f"电机安装孔 {m['size']}（螺纹底孔）"), "PlateThk")
    sk = Sketch(body, s, "XY_Plane", T("底板孔 草图"))
    for x in ("HoleXa", "HoleXb"):
        for y in ("-(HolePitchY / 2)", "HolePitchY / 2"):
            sk.circle(x, y, "HoleD")
    through(body, sk, s, T("底板孔"), "BaseThk")
    doc.recompute()
    bad = [o.Label for o in body.Group if "Invalid" in o.State]
    if bad or not body.Shape.Solids:
        raise DrawingError(T(f"三维特征算不出来：{'、'.join(bad)}"))
    return body


def plan(result: dict) -> dict:
    g, c = FM.chosen(result)["geometry"], result["conditions"]
    m, b = c["motor"], g["base"]
    pm, pb = (m["hole_d_mm"] - g["motor"]["thread_d_mm"]) / 2, (b["hole_d_mm"] - float(b["size"][1:])) / 2
    marks = [f"电机安装孔位置度 ⌀{pm:g}：电机法兰是 Ø{m['hole_d_mm']:g} 通孔，配 {m['size']} 螺钉，间隙的一半给本件",
             f"底板孔位置度 ⌀{pb:g}：{b['size']} 螺钉配 Ø{b['hole_d_mm']:g} 通孔（ISO 273 中等系列），间隙的一半给本件",
             f"止口孔 Ø{g['pilot_mm']:g} H7：电机止口上偏差为 0，与 H7 孔是间隙配合（ISO 286）"]
    todo = ["电机轴线对底面的平行度、安装面对底面的垂直度：看皮带传动要求，没有依据，请人定",
            "接合面的平面度和粗糙度：没有依据，请人定（摩擦系数是按原话给的）",
            "螺钉长度：机架的螺纹深度、电机法兰厚度都不是本零件的数据",
            "皮带张紧：孔是圆孔，没有调整量；要在支架上张紧时改成长圆孔"]
    if result.get("status") != "pass":
        todo.insert(0, "有限元校核没有得出结论，出图前要人确认强度")
    return {"pos_motor": pm, "pos_base": pb, "marks": marks, "todo": todo}


def drawing(doc, body, result: dict, pl: dict, *, name: str, drawing_no: str, mass_kg: float | None):
    from wenquest import partdraw

    wq = A._wenquest()
    g, material = FM.chosen(result)["geometry"], result["conditions"]["material"]
    L_, W, tb, tv, tr, H, top = (g[k] for k in ("length_mm", "width_mm", "base_thickness_mm", "plate_thickness_mm", "rib_thickness_mm", "axis_height_mm", "height_mm"))
    m = g["motor"]
    page, tpl = P.new_page(doc, wq, name)
    scale = next((s for s in (1.0, 0.5, 0.2) if (top + W) * s <= 165), 0.1)
    k = scale
    xm, ym = 100.0, 285.0 - 38.0 - top * k / 2                       # 主视图中心；侧视图在右、俯视图在下（第一角）
    xs, yt = xm + L_ * k / 2 + 60 + W * k / 2, ym - top * k / 2 - 46 - W * k / 2
    sec, _cut = partdraw.full_section(page, body, V(0, 0, 0), V(0, -1, 0), V(1, 0, 0), xm, ym, k)
    side = partdraw.plain_view(page, body, V(-1, 0, 0), V(0, -1, 0), xs, ym, k, "AiPartSide")
    plan_v = partdraw.plain_view(page, body, V(0, 0, 1), V(1, 0, 0), xm, yt, k, "AiPartTop")
    doc.recompute()
    for v in (sec, side, plan_v):
        A._wait(v)
    mh = [V(0, y, z) for y, z in D.motor_holes(g)]
    bh = [V(x, y, tb) for x, y in D.base_holes(g)]
    axis = V(0, 0, H)
    partdraw.mark_points(side, [axis])
    partdraw.mark_points(plan_v, bh)
    doc.recompute()
    d = P.Dims(doc, page)
    ms = d.map(sec, lambda x, z: (x - L_ / 2, z - top / 2))
    sd = d.map(side, lambda y, z: (-y, z - top / 2))
    tp = d.map(plan_v, lambda x, y: (x - L_ / 2, y))
    left, bottom = -L_ * k / 2, -top * k / 2
    d.dim(sec, "DistanceX", ms(0, 0), ms(L_, 0), L_, T(f"底板长 {L_:g}"), 0, bottom - 22)
    d.dim(sec, "DistanceY", ms(0, 0), ms(0, top), top, T(f"总高 {top:g}"), left - 14, 0)
    d.dim(sec, "DistanceY", ms(L_, 0), ms(L_, tb), tb, T(f"底板厚 {tb:g}"), -left + 14, bottom + (tb * k / 2 if tb * k > 8 else tb * k + 8))
    d.dim(sec, "DistanceX", ms(0, top), ms(tv, top), tv, T(f"立板厚 {tv:g}"), left + tv * k / 2, -bottom + 10)
    ws = W * k / 2
    d.dim(side, "DistanceX", sd(W / 2, 0), sd(-W / 2, 0), W, T(f"支架宽 {W:g}"), 0, bottom - 14)
    d.dim(side, "DistanceY", sd(-W / 2, 0), sd(0, H), H, T(f"电机轴线高 {H:g}"), ws + 14, bottom + H * k / 2)
    d.circle(side, g["pilot_mm"], (0.0, H - top / 2), T(f"止口孔 Ø{g['pilot_mm']:g}"), "⌀%.4w", -ws - 16, bottom + H * k + 6, fit="H7")
    hy, hz = max(D.motor_holes(g), key=lambda p: (p[1], -p[0]))      # 视图右上角的孔（y 小的在右）
    d.circle(side, tap_drill(m), (-hy, hz - top / 2), T(f"电机安装孔 {m['size']} 底孔 Ø{tap_drill(m):g}"),
             f"{m['count']}× {m['size']} THRU (⌀%.4w)", ws + 28, -bottom + 12)
    partdraw.pitch_circle3d(side, axis, m["pcd_mm"])
    doc.recompute()
    taken = [m["offset_deg"] + 360 * i / m["count"] for i in range(m["count"])]
    deg = math.radians(partdraw.free_angle(-115.0, taken, 20))
    d.circle(side, m["pcd_mm"], (0.0, H - top / 2), T(f"分布圆 Ø{m['pcd_mm']:g}"), "⌀%.4w", (ws + 14) * math.cos(deg) - 8, bottom + H * k + (ws + 8) * math.sin(deg))
    x1, x2, py, hd = g["hole_x1_mm"], g["hole_x2_mm"], g["hole_pitch_y_mm"], g["base"]["hole_d_mm"]
    d.dim(plan_v, "DistanceX", tp(0, -W / 2), tp(x1, -py / 2), x1, T(f"底板孔到立板外侧 {x1:g}"), left + x1 * k / 2, -ws - 9)
    d.dim(plan_v, "DistanceX", tp(x1, -py / 2), tp(x2, -py / 2), x2 - x1, T(f"底板孔纵向孔距 {x2 - x1:g}"), left + (x1 + x2) / 2 * k,
          -ws - (9 if min(x1, x2 - x1) * k > 16 else 18))         # 两个尺寸挨得太近，数字放不下时错开一行
    d.dim(plan_v, "DistanceY", tp(x2, -py / 2), tp(x2, py / 2), py, T(f"底板孔横向孔距 {py:g}"), -left + 14, 0)
    d.circle(plan_v, hd, (x2 - L_ / 2, py / 2), T(f"底板孔 Ø{hd:g}"), "4× ⌀%.4w THRU", -left + 32, ws + 6)
    if tr:
        d.dim(plan_v, "DistanceY", tp(L_, -W / 2), tp(L_, tr - W / 2), tr, T(f"筋厚 {tr:g}"), -left + 14, -ws - 8)
    doc.recompute()
    checks = d.check()
    for p in mh:
        partdraw.center_cross(side, p, m["thread_d_mm"] / 2 + 1)
    partdraw.thread_circles(side, mh, m["thread_d_mm"])
    partdraw.center_cross(side, axis, g["pilot_mm"] / 2)
    for p in bh:
        partdraw.center_cross(plan_v, p, hd / 2 + 1)
    partdraw.dash_dot(sec, V(0, 0, H), V(tv, 0, H))
    partdraw.dash_dot(plan_v, V(0, 0, tb), V(L_, 0, tb))
    bot = P._edge(sec, P.line_at(ms.xy(0, 0), ms.xy(L_, 0)))
    face = P._edge(sec, P.line_on_x(ms.xy(tv, 0)[0], min_len=1.0))
    if bot:
        wq.gdt.add_datum(sec, bot, "A")
    if face:
        wq.gdt.add_datum(sec, face, "B", toward=(1.0, 0.0))
    lo = min(D.motor_holes(g), key=lambda p: (-p[0], p[1]))             # 视图左下的电机孔
    wq.gdt.add_tolerance(side, P._circle_edge(side, tap_drill(m) / 2, -lo[0], lo[1] - top / 2), "position", f"{pl['pos_motor']:g}", diameter=True, datums=["B"],
                         offset=(ws + 8 - lo[0] * k, -4.0))
    wq.gdt.add_tolerance(plan_v, P._circle_edge(plan_v, hd / 2, x1 - L_ / 2, py / 2), "position", f"{pl['pos_base']:g}", diameter=True, datums=["A"],
                         offset=(x1 * k + 10, 6.0))
    P.finish_page(doc, wq, page, tpl, body, pl, [T(f"内角圆角 R{g['fillet_mm']:g}"), T("先装支架，再装电机")], name=name, drawing_no=drawing_no, material=material, mass_kg=mass_kg)
    return page, checks

