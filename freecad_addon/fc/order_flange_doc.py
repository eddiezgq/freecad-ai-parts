"""订货图（ADR-0319）：把所配电机的安装法兰画成三维和工程图。数据由 core/order_flange.py 给，这里只画、只核对。

每个尺寸加完后读回来和样本数据核对，差 > 0.01 mm 就报错，不交一张错图。要在 FreeCAD 里运行。
"""

from __future__ import annotations

import time

import FreeCAD

from assist.i18n import tr as T
from freecad_addon.core import order_flange
from freecad_addon.fc.ai_design_doc import (
    DIM_TOL_MM,
    TEXTS,
    DrawingError,
    _vertices,
    _wait,
    _wenquest,
    template_file,
    text_width_mm,
    wrap_note,
)

SCALE = 1.0


def solid(d: dict):
    import Part

    V = FreeCAD.Vector
    a, t = d["outline"], order_flange.THICKNESS_MM
    if d["square"]:
        body = Part.makeBox(a, a, t, V(-a / 2, -a / 2, 0))
        outer = body.fuse(Part.makeCylinder(d["pilot"] / 2, order_flange.PILOT_MM, V(0, 0, t))) if d["pilot_male"] else body
    else:
        body = Part.makeCylinder(a / 2, t)
        outer = body.fuse(Part.makeCylinder(d["pilot"] / 2, order_flange.PILOT_MM, V(0, 0, t))) if d["pilot_male"] else body
    if not d["pilot_male"]:
        outer = outer.cut(Part.makeCylinder(d["pilot"] / 2, order_flange.PILOT_MM, V(0, 0, t - order_flange.PILOT_MM)))
    for x, y in d["centres"]:
        outer = outer.cut(Part.makeCylinder(d["hole"] / 2, t * 3, V(x, y, -t)))
    return outer.removeSplitter()


def _edge(view, radius: float, centre=None) -> int:
    for i in range(256):
        try:
            e = view.getEdgeByIndex(i)
        except Exception:  # noqa: BLE001 — 越界就是取完了
            break
        if e is None:
            break
        c = e.Curve
        if abs(getattr(c, "Radius", -1.0) - radius) < 1e-3 and (centre is None or (abs(c.Center.x - centre[0]) < 1e-3 and abs(c.Center.y - centre[1]) < 1e-3)):
            return i
    raise DrawingError(T(f"视图上找不到直径 {2 * radius:g} 的圆"))


def _centre(view, x: float, y: float) -> int:
    best = min(_vertices(view), key=lambda v: (v[1] - x) ** 2 + (v[2] - y) ** 2, default=None)
    if best is None or abs(best[1] - x) > 1e-3 or abs(best[2] - y) > 1e-3:
        raise DrawingError(T(f"视图上找不到孔心 ({x:.2f}, {y:.2f})"))
    return best[0]


def _tol(d: dict) -> str:
    lo, hi = d["pilot_tol"]
    return "" if lo is None or hi is None else f" ({hi:+g}/{lo:+g})" if hi else f" (0/{lo:+g})"


def drawing(doc, part, d: dict, n: int = 1):
    """一张 A3：正视图标分度圆、孔、止口、方形边长，侧视图看止口；返回 (page, checks)"""
    import TechDraw  # noqa: F401 — 注册 TechDraw 的文档对象

    wq = _wenquest()                                       # 问渠 CAD 里用国标图框、中心线、自动排尺寸（ADR-0318）
    page = doc.addObject("TechDraw::DrawPage", "OrderFlangeDrawing")
    page.Label = T("电机侧法兰订货图")
    tpl = doc.addObject("TechDraw::DrawSVGTemplate", "OrderFlangeTemplate")
    tpl.Template = wq.gbsheets.path() if wq else str(template_file())
    page.Template = tpl
    want = {**TEXTS, "title": T("法兰订货图"), "identification_number": f"OF-{n:02d}", "drawing_number": f"OF-{n:02d}", "part_material": "",
            "creator": T("AI 设计，代码校核"), "document_type": T("订货图"), "scale": "1 : 1", "designer": "AI", "designer_date": time.strftime("%Y-%m-%d"), "sheet_count": "1",
            "language_code": "ZH" if T("零件图") == "零件图" else "EN"}
    if wq:
        want["sheet_number"] = "1"                          # 国标标题栏是“共 1 张 第 1 张”
    tpl.EditableTexts = {k: want.get(k, v) for k, v in dict(tpl.EditableTexts).items()}
    views = []
    for name, direction, xdir, x in (("OrderFlangeFront", (0, 0, 1), (1, 0, 0), 130.0), ("OrderFlangeSide", (1, 0, 0), (0, 1, 0), 270.0)):
        v = doc.addObject("TechDraw::DrawViewPart", name)
        page.addView(v)
        v.Source = [part]
        v.Direction, v.XDirection = FreeCAD.Vector(*direction), FreeCAD.Vector(*xdir)
        v.Scale = SCALE
        v.X, v.Y = x, 200.0
        views.append(v)
    doc.recompute()
    for v in views:
        _wait(v)
    front, dims = views[0], []
    half = d["outline"] / 2

    def add(kind, refs, value, what, spec, x, y):
        q = doc.addObject("TechDraw::DrawViewDimension", "OrderFlangeDim")
        q.Type, q.MeasureType = kind, "Projected"
        q.References2D = [(front, r) for r in refs]
        q.FormatSpec = spec
        page.addView(q)
        q.X, q.Y = x, y
        dims.append((q, value, what))

    front.makeCosmeticCircle(FreeCAD.Vector(0, 0, 0), d["pcd"] / 2, 4, 0.18)   # 分度圆：细点画线
    c0, c1 = d["centres"][0], d["centres"][d["holes"] // 2]
    try:
        refs = [f"Vertex{_centre(front, *c0)}", f"Vertex{_centre(front, *c1)}"]
    except DrawingError:                                   # 视图没有给孔心点：自己加
        front.makeCosmeticVertex3D(FreeCAD.Vector(*c0, 0))
        front.makeCosmeticVertex3D(FreeCAD.Vector(*c1, 0))
        doc.recompute()
        refs = [f"Vertex{_centre(front, *c0)}", f"Vertex{_centre(front, *c1)}"]
    add("Distance", refs, d["pcd"], T("分度圆直径"), "PCD ⌀%.4w", -half - 28, half + 10)
    add("Diameter", [f"Edge{_edge(front, d['hole'] / 2, c0)}"], d["hole"], T("孔径"), f"{d['holes']}×⌀%.4w", half + 22, half + 6)
    add("Diameter", [f"Edge{_edge(front, d['pilot'] / 2)}"], d["pilot"], T("止口直径"), "⌀%.4w" + _tol(d), half + 24, -half - 6)
    if d["square"]:
        vs = _vertices(front)
        a = min(vs, key=lambda v: (v[1] + half) ** 2 + (v[2] + half) ** 2)
        b = min(vs, key=lambda v: (v[1] - half) ** 2 + (v[2] + half) ** 2)
        add("DistanceX", [f"Vertex{a[0]}", f"Vertex{b[0]}"], d["square"], T("方形边长"), "□%.4w", 0, -half - 16)
    doc.recompute()
    checks = []
    for q, value, what in dims:
        got = float(q.getRawValue())
        checks.append({"what": what, "design": value, "drawing": round(got, 4)})
        if abs(got - value) > DIM_TOL_MM:
            raise DrawingError(T(f"订货图尺寸与样本不符：{what}，图上 {got:g}"))
    note = doc.addObject("TechDraw::DrawViewAnnotation", "OrderFlangeNotes")
    if hasattr(note, "TextSize"):
        note.TextSize = 4.0
    sep = "，" if T("零件图") == "零件图" else ", "
    raw = [T("说明："), *[f"{i}. {T(x)}" for i, x in enumerate(order_flange.notes(d), 1)], *[f"{T('数据出处：')}{T(src)}{sep}" + sep.join(f"{T(a)} {T(b)}" for a, b in v) for src, v in order_flange.sources(d).items()]]
    note.Text = [w for x in raw for w in wrap_note(x)]
    page.addView(note)
    note.X, note.Y = max(120.0, 34.0 + max(text_width_mm(x) for x in note.Text) / 2), 18.0 + 4.5 * len(note.Text)     # 整块按中心定位，离下边框留空
    if wq:
        for v in views:
            wq.axislines.annotate_view(v)
    doc.recompute()
    return page, checks


def create(orders: list[dict], resolve, doc=None):
    """每条定制要求一份三维和一张图，放进新文档；返回文档"""
    datas = [order_flange.flange_data(o, resolve) for o in orders]    # 缺数先报错，不留半个文档
    doc = doc or FreeCAD.newDocument("OrderFlange")
    build(doc, datas)
    return doc


def build(doc, datas: list[dict]) -> list[dict]:
    out = []
    for n, d in enumerate(datas, 1):
        part = doc.addObject("Part::Feature", "OrderFlange")
        part.Label = T("电机侧法兰（按电机样本）")
        part.Shape = solid(d)
        doc.recompute()
        page, checks = drawing(doc, part, d, n)
        if FreeCAD.GuiUp:
            page.ViewObject.show()
        out.append({"part": part, "page": page, "checks": checks})
    return out
