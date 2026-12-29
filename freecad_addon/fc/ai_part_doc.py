"""把 AI 设计的法兰盘放进 FreeCAD 文档（ADR-0330 第五节）：可编辑的 PartDesign 零件、工程图、BOM。

- 三维：草图 + 凸台 / 孔 / 圆周阵列，尺寸都是草图约束或特征参数，改了能重算；造好后与回读过的 STEP 比体积，不一致就不放；
- 人改了形状：零件标签加“（校核结论已过期）”，图纸上加一行同样的话；改回来就去掉；
- 工程图：在问渠 CAD 里用旋转剖视 + 圆视图，标尺寸、孔、位置度，依据写进 marks，没有依据的写进 todo。
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

import FreeCAD

from assist import flange_design as F
from assist import flange_model as FM
from assist import part_tolerances as PT
from assist.i18n import tr as T
from freecad_addon.fc import ai_design_doc as A

V = FreeCAD.Vector
VOL_REL = 1e-4
SIG = "AiDesignSignature"
STATE = "AiDesignState"
DrawingError = A.DrawingError


# ---------------------------------------------------------------- 三维


def _prop(o, name: str, value) -> None:
    if hasattr(o, name):
        setattr(o, name, value)


def _sketch(body, plane: str, z: float, label: str):
    sk = body.newObject("Sketcher::SketchObject", "Sketch")
    sk.Label = label
    origin = next(o for o in body.Origin.OriginFeatures if o.Role == plane)
    _prop(sk, "AttachmentSupport" if hasattr(sk, "AttachmentSupport") else "Support", [(origin, "")])
    sk.MapMode = "FlatFace"
    sk.AttachmentOffset = FreeCAD.Placement(V(0, 0, z), FreeCAD.Rotation())
    return sk


def _circle_at_origin(sk, d: float, name: str) -> None:
    import Part
    import Sketcher

    i = sk.addGeometry(Part.Circle(V(0, 0, 0), V(0, 0, 1), d / 2), False)
    sk.addConstraint(Sketcher.Constraint("Coincident", i, 3, -1, 1))
    k = sk.addConstraint(Sketcher.Constraint("Diameter", i, d))
    sk.renameConstraint(k, name)


def _circle_on_pcd(sk, d: float, pcd: float, deg: float, hole: str) -> None:
    """分布圆上的一个孔：分布圆直径、起始角、孔径三个约束"""
    import Part
    import Sketcher

    c = V(pcd / 2 * math.cos(math.radians(deg)), pcd / 2 * math.sin(math.radians(deg)), 0)
    ring = sk.addGeometry(Part.Circle(V(0, 0, 0), V(0, 0, 1), pcd / 2), True)
    sk.addConstraint(Sketcher.Constraint("Coincident", ring, 3, -1, 1))
    sk.renameConstraint(sk.addConstraint(Sketcher.Constraint("Diameter", ring, pcd)), "PCD")
    ray = sk.addGeometry(Part.LineSegment(V(0, 0, 0), c), True)
    sk.addConstraint(Sketcher.Constraint("Coincident", ray, 1, -1, 1))
    sk.addConstraint(Sketcher.Constraint("PointOnObject", ray, 2, ring))
    if abs(deg) < 1e-9:
        sk.addConstraint(Sketcher.Constraint("Horizontal", ray))
    else:
        sk.renameConstraint(sk.addConstraint(Sketcher.Constraint("Angle", -1, 1, ray, 1, math.radians(deg))), "StartAngle")
    i = sk.addGeometry(Part.Circle(c, V(0, 0, 1), d / 2), False)
    sk.addConstraint(Sketcher.Constraint("Coincident", i, 3, ray, 2))
    sk.renameConstraint(sk.addConstraint(Sketcher.Constraint("Diameter", i, d)), hole)


def _pad(body, sk, length: float, label: str):
    f = body.newObject("PartDesign::Pad", "Pad")
    f.Profile, f.Length, f.Label = sk, length, label
    sk.Visibility = False
    return f


def _pocket(body, sk, label: str, depth: float | None):
    """depth 为 None：从草图面（A 面）往零件里打穿；否则从草图面（B 面）往下打这么深"""
    f = body.newObject("PartDesign::Pocket", "Pocket")
    f.Profile, f.Label = sk, label
    if depth is None:
        f.Type, f.Reversed = "ThroughAll", True
    else:
        f.Type, f.Length = "Length", depth
    sk.Visibility = False
    return f


def _pattern(body, feature, sk, count: int, label: str):
    f = body.newObject("PartDesign::PolarPattern", "PolarPattern")
    f.Originals, f.Axis, f.Angle, f.Occurrences, f.Label = [feature], (sk, ["N_Axis"]), 360, count, label
    body.Tip = f
    return f


def build_body(doc, g: dict, label: str):
    a, b, t, h = g["a"], g["b"], g["thickness_mm"], g["boss_height_mm"]
    total = t + h
    body = doc.addObject("PartDesign::Body", "AiFlange")
    body.Label = label
    sk = _sketch(body, "XY_Plane", h, T("盘 草图"))
    _circle_at_origin(sk, g["diameter_mm"], "DiscDiameter")
    _pad(body, sk, t, T("盘"))
    if h > 0:
        sk = _sketch(body, "XY_Plane", 0.0, T("A 面凸台 草图"))
        _circle_at_origin(sk, g["boss_diameter_mm"], "BossDiameter")
        boss = _pad(body, sk, h, T("A 面凸台"))
        if g["root_fillet_mm"] > 0:
            doc.recompute()
            r = g["boss_diameter_mm"] / 2
            edge = next(i for i, e in enumerate(boss.Shape.Edges, 1) if e.Closed and hasattr(e.Curve, "Radius") and abs(e.Curve.Radius - r) < 1e-6
                        and abs(e.Curve.Center.z - h) < 1e-6)
            f = body.newObject("PartDesign::Fillet", "Fillet")
            f.Base, f.Radius, f.Label = (boss, [f"Edge{edge}"]), g["root_fillet_mm"], T("凸台根部圆角")
            boss.Visibility = False
    if g["bore_mm"] > 0:
        sk = _sketch(body, "XY_Plane", 0.0, T("中心孔 草图"))
        _circle_at_origin(sk, g["bore_mm"], "BoreDiameter")
        _pocket(body, sk, T("中心孔"), None)
    rows = [(a, a["hole_d_mm"], 0.0, None, T(f"A 面 {a['size']} 通孔")), (a, a["cb_d_mm"], total, a["cb_depth_mm"], T(f"A 面 {a['size']} 沉孔")),
            (b, F.tap_drill(b), 0.0, None, T(f"B 面 {b['size']} 螺纹底孔"))]
    for grp, d, z, depth, name in rows:
        sk = _sketch(body, "XY_Plane", z, T(f"{name} 草图"))
        _circle_on_pcd(sk, d, grp["pcd_mm"], grp["offset_deg"], "HoleDiameter")
        doc.recompute()
        _pattern(body, _pocket(body, sk, name, depth), sk, grp["count"], T(f"{name} 圆周阵列"))
    doc.recompute()
    bad = [o.Label for o in body.Group if "Invalid" in o.State]
    if bad or not body.Shape.Solids:
        raise DrawingError(T(f"三维特征算不出来：{'、'.join(bad)}"))
    return body


# ---------------------------------------------------------------- 校核结论过期


def signature(shape) -> str:
    """形状本身的指纹：零件整个挪动、掉头（改位置）不算改形状；包围盒按几何精确算（显示过的形体，BoundBox 按显示网格算会变）"""
    from freecad_addon.fc.cam_fc import exact_bbox

    shape = shape.copy()
    shape.Placement = FreeCAD.Placement()
    c, bb = shape.CenterOfGravity, exact_bbox(shape)
    return json.dumps([round(x, 3) for x in (shape.Volume, shape.Area, c.x, c.y, c.z, bb.XLength, bb.YLength, bb.ZLength, 2)])     # 末尾 2 = 指纹第 2 版


def _same(a: str, b: str) -> bool:
    x, y = json.loads(a), json.loads(b)
    if len(x) != len(y):                       # 旧文件的指纹（第 1 版）包围盒按显示网格量，不可比：只比体积、面积、重心
        x, y = x[:5], y[:5]
    return all(abs(p - q) <= 1e-5 * max(1.0, abs(p)) + 2e-3 for p, q in zip(x, y, strict=True))


def track(body, status: str) -> None:
    """记下校核时的形状；以后形状变了就标过期"""
    for name, tip in ((SIG, "校核时的形状"), (STATE, "校核结论还算不算数")):
        if name not in body.PropertiesList:
            body.addProperty("App::PropertyString", name, "AiDesign", T(tip))
            body.setEditorMode(name, 1)
    setattr(body, SIG, signature(body.Shape))
    setattr(body, STATE, status)
    watch()


def check_stale(doc) -> list[str]:
    """形状与校核时不一样的零件标“已过期”，改回来的去掉。返回过期的零件标签"""
    mark = T("（校核结论已过期）")
    out = []
    for o in doc.Objects:
        if SIG not in o.PropertiesList or not getattr(o, SIG):
            continue
        stale = o.Shape.isNull() or not _same(getattr(o, SIG), signature(o.Shape))
        was = getattr(o, STATE).endswith("|stale")
        if stale != was:
            state = getattr(o, STATE).split("|")[0]
            setattr(o, STATE, state + ("|stale" if stale else ""))
            o.Label = o.Label + mark if stale else o.Label.replace(mark, "")
            for n in doc.Objects:
                if n.TypeId == "TechDraw::DrawViewAnnotation" and getattr(n, "AiDesignPart", "") == o.Name:
                    n.Text = [T("模型已改动，校核结论和本图标注的依据已过期，请重新校核")] if stale else [""]
        if stale:
            out.append(o.Label)
    return out


class _Observer:
    busy = False

    def slotRecomputedDocument(self, doc):
        if _Observer.busy:
            return
        _Observer.busy = True
        try:
            check_stale(doc)
        except Exception as ex:  # noqa: BLE001 — 观察者里抛异常会打断别人的重算
            FreeCAD.Console.PrintWarning(f"AI design state check: {ex}\n")
        finally:
            _Observer.busy = False


_WATCH = None


def watch() -> None:
    """挂上观察者（只挂一次）。插件启动时也调用，重新打开的文件照样能标过期"""
    global _WATCH
    if _WATCH is None:
        _WATCH = _Observer()
        FreeCAD.addDocumentObserver(_WATCH)


# ---------------------------------------------------------------- 工程图


def plan(result: dict) -> dict:
    """图上位置度的依据、没有依据要人补的（不依赖界面，可单测）"""
    g = FM.chosen(result)["geometry"]
    a, b = g["a"], g["b"]
    hb = F.seats()["iso4762"][b["size"]]["dh"]
    pa, pb = (a["hole_d_mm"] - float(a["size"][1:])) / 2, (hb - b["thread_d_mm"]) / 2
    marks = [f"A 面孔位置度 ⌀{pa:g}：{a['size']} 螺钉配 Ø{a['hole_d_mm']:g} 通孔，间隙的一半给本件、一半给对面的螺纹孔",
             f"B 面螺纹孔位置度 ⌀{pb:g}：对面零件按 ISO 273 中等系列开 Ø{hb:g} 通孔，间隙的一半给本件",
             f"沉孔 Ø{a['cb_d_mm']:g} 深 {a['cb_depth_mm']:g}：GB/T 152.3，配 ISO 4762 {a['size']} 螺钉"]
    tol = PT.disc(g)
    marks += tol["marks"]
    todo = ["定心止口：零件库没有收录上游零件输出端的止口，要对中请人补；没有止口时，装配用外圆 B 找正",
            f"A 面螺钉长度：零件库没有收录上游零件的螺纹深度；沉孔底到 A 面 {g['thickness_mm'] + g['boss_height_mm'] - a['cb_depth_mm']:g} mm",
            "B 面螺钉长度、下游零件的头下压强：看下游零件"]
    if result.get("status") != "pass":
        todo.insert(0, "有限元校核没有得出结论，出图前要人确认强度")
    return {"pos_a": pa, "pos_b": pb, "marks": marks, "todo": todo, "tol": tol}


def _edge(view, ok) -> str | None:
    i = 0
    while True:
        try:
            e = view.getEdgeByIndex(i)
        except Exception:  # noqa: BLE001 — 越界就是取完了
            return None
        if e is None:
            return None
        if ok(e):
            return f"Edge{i}"
        i += 1


def _circle_edge(view, r: float, x: float | None = None, y: float | None = None) -> str:
    """视图上的整圆：半径、圆心（没乘比例，视图中心为原点）"""
    def ok(e):
        c = e.Curve
        return (hasattr(c, "Radius") and e.Closed and abs(c.Radius - r) < 2e-3
                and (x is None or math.hypot(c.Center.x - x, c.Center.y - y) < 2e-3))
    hit = _edge(view, ok)
    if hit is None:
        raise DrawingError(T(f"视图上找不到圆 Ø{2 * r:g}"))
    return hit


def line_at(a, b, tol=2e-3):
    """两端点落在 a、b 的直线边"""
    def ok(e):
        p, q = e.Vertexes[0].Point, e.Vertexes[-1].Point
        near = lambda u, v: math.hypot(u.x - v[0], u.y - v[1]) < tol
        return (near(p, a) and near(q, b)) or (near(p, b) and near(q, a))
    return ok


def line_on_x(x, min_len=0.0, tol=2e-3):
    """落在竖线 x 上的直线边"""
    def ok(e):
        p, q = e.Vertexes[0].Point, e.Vertexes[-1].Point
        return not hasattr(e.Curve, "Radius") and abs(p.x - x) < tol and abs(q.x - x) < tol and e.Length > min_len
    return ok


class Dims:
    """往几个视图上加尺寸，最后逐个读回和设计核对"""

    def __init__(self, doc, page):
        self.doc, self.page, self.rows = doc, page, []

    def map(self, view, f):
        """f：零件坐标 → 视图坐标（没乘比例、视图中心为原点）。返回 (坐标) → 顶点号；.xy 给坐标"""
        verts = A._vertices(view)

        def g(a, b):
            return A._find(verts, *f(a, b), tol=2e-3)
        g.xy = f
        return g

    def _new(self, kind, refs, value, what, x, y, fmt):
        d = self.doc.addObject("TechDraw::DrawViewDimension", "AiPartDim")
        d.Type, d.MeasureType = kind, "Projected"
        d.References2D = refs
        if fmt:
            d.FormatSpec = fmt
        self.page.addView(d)
        d.X, d.Y = x, y
        self.rows.append((d, value, what))
        return d

    def dim(self, view, kind, p, q, value, what, x, y, fmt=None):
        return self._new(kind, [(view, f"Vertex{p}"), (view, f"Vertex{q}")], value, what, x, y, fmt)

    def circle(self, view, value, center, what, fmt, x, y, fit=None):
        d = self._new("Diameter", [(view, _circle_edge(view, value / 2, *center))], value, what, x, y, fmt)
        if fit:
            self.doc.recompute()
            A._wenquest().fitcmd.apply(d, fit)
            d.X, d.Y = x, y
        return d

    def check(self) -> list[dict]:
        out = []
        for d, value, what in self.rows:
            got = float(d.getRawValue())
            out.append({"what": what, "design": value, "drawing": round(got, 4)})
            if abs(got - value) > A.DIM_TOL_MM:
                raise DrawingError(T(f"工程图尺寸与设计不符：{what}，图上 {got:g}"))
        return out


def new_page(doc, wq, name: str):
    page = doc.addObject("TechDraw::DrawPage", "AiPartDrawing")
    page.Label = T(f"{name} 工程图")
    tpl = doc.addObject("TechDraw::DrawSVGTemplate", "AiPartTemplate")
    tpl.Template = wq.gbsheets.path()
    page.Template = tpl
    return page, tpl


def finish_page(doc, wq, page, tpl, body, pl: dict, texts: list[str], *, name, drawing_no, material, mass_kg) -> None:
    """技术要求、标题栏、“结论已过期”的占位"""
    d = wq.techreq.defaults()
    ticked = getattr(wq.techreq, "ticked", lambda _k, on: on)
    grade = material.removesuffix("-QT")      # 材料库的“45-QT”：标题栏写牌号和标准号，调质写进技术要求
    if grade != material:
        texts = texts + [d["qt"]]
    try:
        from wenquest import gbmaterials

        material = gbmaterials.with_standard(grade)
    except (ImportError, AttributeError):                # 旧版界面层：只写牌号
        material = grade
    texts = texts + [d[x] for x in ("size_tol", "geo_tol", "deburr") if ticked(x, True)]
    if not ticked("geo_tol", True):
        pl["todo"].append("未注几何公差：ISO 2768-2 已作废，按 ISO 22081 要自己定数值")
    wq.techreq.put(page, texts)
    wq.drawing.autofill_title_block(page)
    et = dict(tpl.EditableTexts)
    want = {"title": name, "drawing_number": drawing_no or "—", "material": material, "designer": "AI", "designer_date": time.strftime("%Y-%m-%d"),
            "sheet_count": "1", "sheet_number": "1", "language_code": "en", "weight": f"{mass_kg:.4g}" if mass_kg else ""}
    tpl.EditableTexts = {x: want.get(x, v) for x, v in et.items()}
    note = doc.addObject("TechDraw::DrawViewAnnotation", "AiPartState")   # 平时空着；模型改了就写“已过期”（check_stale）
    note.addProperty("App::PropertyString", "AiDesignPart", "AiDesign", "")
    note.AiDesignPart = body.Name
    note.Text = [""]
    page.addView(note)
    note.X, note.Y = 210.0, 285.0
    doc.recompute()


def fill_tolerances(wq, page, pl: dict) -> None:
    """支架、轴承座、箱体：配合、位置度以外的公差按问渠“自动标公差”同一套规则补齐（ADR-0357）。
    标了什么、依据写进 marks；没有依据的写进 todo。界面层太旧、没有这个功能：原来那几条照旧请人补。"""
    if getattr(wq, "autotolcmd", None) is None:
        pl["todo"] += pl.pop("surface_todo", [])
        return
    pl.pop("surface_todo", None)
    done, asks = wq.autotolcmd.fill(page)
    pl["marks"] += done
    pl["todo"] += asks


def drawing(doc, body, result: dict, pl: dict, *, name: str, drawing_no: str, mass_kg: float | None):
    from wenquest import drawviews, partdraw

    wq = A._wenquest()
    g = FM.chosen(result)["geometry"]
    a, b, t, h, D = g["a"], g["b"], g["thickness_mm"], g["boss_height_mm"], g["diameter_mm"]
    total, material = t + h, result["conditions"]["material"]
    page, tpl = new_page(doc, wq, name)
    scale = next((s for s in (2.0, 1.0, 0.5, 0.4, 0.2) if D * s <= 130), 0.1)
    # 旋转剖视（上半过 A 面孔、下半过 B 面孔）加从 B 面看的圆视图
    # 视图的上方是 −X：上半取最靠近 180° 的 A 面孔，下半取最靠近 0° 的 B 面孔
    def near(grp, deg):
        return min((grp["offset_deg"] + 360 * i / grp["count"] for i in range(grp["count"])), key=lambda d: abs((d - deg + 180) % 360 - 180))
    ang_a, ang_b = near(a, 180.0), near(b, 0.0)
    # 圆视图是从 B 面（剖视图的右边）看的：第一角画在剖视图左边，第三角画在右边
    x_sec, x_rnd = (105.0, 270.0) if str(drawviews.projection_of(page)).startswith("Third") else (325.0, 145.0)
    sec, _cut = partdraw.aligned_section(page, body, ang_b, ang_a, x_sec, 175.0, scale)
    rnd = doc.addObject("TechDraw::DrawViewPart", "AiPartRound")
    page.addView(rnd)
    rnd.Source = [body]
    rnd.Direction, rnd.XDirection = V(0, 0, 1), V(1, 0, 0)
    rnd.ScaleType = "Custom"
    rnd.Scale = scale
    rnd.X, rnd.Y = x_rnd, 175.0
    doc.recompute()
    A._wait(sec)
    A._wait(rnd)
    verts = A._vertices(sec)
    cx, cy = (min(v[1] for v in verts) + max(v[1] for v in verts)) / 2, (min(v[2] for v in verts) + max(v[2] for v in verts)) / 2
    # 视图：右 = +Z，上 = u×n。Direction −Y、XDirection +Z 时上方向 = n × u = −Y × Z = −X
    k = (max(v[1] for v in verts) - min(v[1] for v in verts)) / total

    def at(z, x):
        return A._find(verts, cx + k * (z - total / 2), cy - k * x, tol=2e-3 * max(1.0, k))
    dims, checks = [], []

    def dim(kind, p, q, value, what, dx, dy, fmt=None):
        d = doc.addObject("TechDraw::DrawViewDimension", "AiPartDim")
        d.Type, d.MeasureType = kind, "Projected"
        d.References2D = [(sec, f"Vertex{p}"), (sec, f"Vertex{q}")]
        if fmt:
            d.FormatSpec = fmt
        page.addView(d)
        d.X, d.Y = dx, dy
        dims.append((d, value, what))
        return d
    fits = {}                                            # 哪个尺寸 → 图上的尺寸对象
    R, rb, half = D / 2, g["boss_diameter_mm"] / 2, D / 2 * scale
    fits["total"] = dim("DistanceX", at(0.0 if h else h, rb), at(total, R), total, T(f"总厚 {total:g}"), 0, -half - 22)
    if h:
        fits["boss_h"] = dim("DistanceX", at(0.0, rb), at(h, rb + g["root_fillet_mm"]), h, T(f"凸台高 {h:g}"), -total * scale / 2 - 6, -half - 12)
        fits["boss"] = dim("DistanceY", at(0.0, -rb), at(0.0, rb), 2 * rb, T(f"凸台直径 Ø{2 * rb:g}"), -total * scale / 2 - 26, 0, "⌀%.4w")
    fits["outer"] = dim("DistanceY", at(total, -R), at(total, R), D, T(f"外径 Ø{D:g}"), total * scale / 2 + 28, 0, "⌀%.4w")
    if g["bore_mm"]:
        fits["bore"] = dim("DistanceY", at(total, -g["bore_mm"] / 2), at(total, g["bore_mm"] / 2), g["bore_mm"], T(f"中心孔 Ø{g['bore_mm']:g}"), total * scale / 2 + 14, 0, "⌀%.4w")

    def callout(r, x, y, value, what, fmt, dx, dy):
        d = doc.addObject("TechDraw::DrawViewDimension", "AiPartHole")
        d.Type, d.MeasureType = "Diameter", "Projected"
        d.References2D = [(rnd, _circle_edge(rnd, r, x, y))]
        d.FormatSpec = fmt
        page.addView(d)
        d.X, d.Y = dx, dy
        dims.append((d, value, what))
        return d
    ca, cb = F.centers(a), F.centers(b)
    top_a, top_b = max(ca, key=lambda p: (p[1], p[0])), max(cb, key=lambda p: (p[0] + p[1], p[0]))
    side = half + 30
    fits["hole_a"] = callout(a["hole_d_mm"] / 2, *top_a, a["hole_d_mm"], T(f"A 面通孔 Ø{a['hole_d_mm']:g}"),
            f"{a['count']}× ⌀%.4w THRU ⌴⌀{a['cb_d_mm']:g}H13 ↧{a['cb_depth_mm']:g}", top_a[0] * scale - 32, half + 32)
    callout(F.tap_drill(b) / 2, *top_b, F.tap_drill(b), T(f"B 面 {b['size']} 底孔 Ø{F.tap_drill(b):g}"),
            f"{b['count']}× {b['size']}-{pl['tol']['thread']} THRU (⌀%.4w)", side, half + 6)
    taken = [math.degrees(math.atan2(y, x)) for x, y in ca + cb]
    for grp, val, deg in ((a, a["pcd_mm"], partdraw.free_angle(-125.0, taken)), (b, b["pcd_mm"], partdraw.free_angle(-55.0, taken))):
        rad = grp.get("cb_d_mm", grp.get("thread_d_mm")) / 2 + 2 / scale
        partdraw.pitch_circle(rnd, val, total, [(x, y, rad) for x, y in F.centers(grp)])
        d = callout(val / 2, 0.0, 0.0, val, T(f"分布圆 Ø{val:g}"), "⌀%.4w", (half + 16) * math.cos(math.radians(deg)), (half + 16) * math.sin(math.radians(deg)))
        d.Label = T(f"分布圆 Ø{val:g}")
    partdraw.thread_marks((sec, b["pcd_mm"] / 2), rnd, cb, h if b["pcd_mm"] / 2 > rb else 0.0, total, b["thread_d_mm"])
    doc.recompute()
    for d, value, what in dims:
        got = float(d.getRawValue())
        checks.append({"what": what, "design": value, "drawing": round(got, 4)})
        if abs(got - value) > A.DIM_TOL_MM:
            raise DrawingError(T(f"工程图尺寸与设计不符：{what}，图上 {got:g}"))
    lines = {z: _edge(sec, lambda e, z=z, r=r: not hasattr(e.Curve, "Radius") and abs(e.Vertexes[0].Point.x - e.Vertexes[-1].Point.x) < 1e-6
                             and abs(e.Vertexes[0].Point.x - (cx + k * (z - total / 2))) < 1e-3 and e.Length > 1.0
                             and (e.Vertexes[0].Point.y + e.Vertexes[-1].Point.y) / 2 < cy) for z, r in ((0.0, rb), (total, R))}
    rim = _edge(sec, lambda e: not hasattr(e.Curve, "Radius") and all(abs(abs(q.Point.y - cy) - k * R) < 1e-3 and q.Point.y > cy for q in e.Vertexes))
    for key, d in fits.items():
        try:
            wq.fitcmd.apply(d, pl["tol"]["fits"][key])
        except ValueError as e:                          # 旧版界面层没有这一级公差：说出来，不悄悄漏掉
            pl["todo"].append(T(f"公差 {pl['tol']['fits'][key]} 没标上：{e}"))
    doc.recompute()
    face_a, face_b = lines[0.0], lines[total]
    if face_a:
        wq.gdt.add_datum(sec, face_a, "A")
        wq.gdt.add_tolerance(sec, face_a, "flatness", f"{pl['tol']['flat']:g}")
        wq.roughness.add(sec, face_a, pl["tol"]["ra"])
    if rim:
        wq.gdt.add_datum(sec, rim, "B")
    if face_b:
        wq.gdt.add_tolerance(sec, face_b, "parallelism", f"{pl['tol']['parallel']:g}", datums=["A"])
        wq.roughness.add(sec, face_b, pl["tol"]["ra"])
    wq.roughness.add_rest(page, pl["tol"]["ra_rest"])
    left = {id(q): min(q, key=lambda p: (round(p[0], 6), -p[1])) for q in (ca, cb)}      # 各组最左边的孔；框格放到零件外面
    y_a, y_b = left[id(ca)][1] * scale + 4.0, left[id(cb)][1] * scale + 16.0
    if abs(y_b - y_a) < 12.0:                                          # 两个框格差不多高会叠住：谁的孔在下面，框格就放下面
        y_b = y_a + (12.0 if left[id(cb)][1] >= left[id(ca)][1] else -12.0)
    for d_, pts, val, y in ((a["hole_d_mm"], ca, pl["pos_a"], y_a), (F.tap_drill(b), cb, pl["pos_b"], y_b)):
        px, py = left[id(pts)]
        wq.gdt.add_tolerance(rnd, _circle_edge(rnd, d_ / 2, px, py), "position", f"{val:g}", diameter=True, datums=["A", "B"] if rim else ["A"],
                             offset=(half + 6 + px * scale, y - py * scale))
    partdraw.section_axes(sec, 0.0, total, [0.0, -a["pcd_mm"] / 2, b["pcd_mm"] / 2])
    finish_page(doc, wq, page, tpl, body, pl, [T(f"上半剖过沉孔，下半剖过螺纹孔（剖切面转 {abs(ang_b):g}°）")]
                + ([T(f"凸台根部圆角 R{g['root_fillet_mm']:g}")] if g["root_fillet_mm"] else []), name=name, drawing_no=drawing_no, material=material, mass_kg=mass_kg)
    if hasattr(partdraw, "cut_marks"):                   # 旋转剖的剖切符号、“A—A”（GB/T 4458.6）；旧版界面层没有
        partdraw.cut_marks(rnd, sec, ang_b, ang_a, D / 2)
    wq.arrange.arrange(page)                             # 加了公差，字变长了：重新排开
    doc.recompute()
    return page, checks


def _kind(result: dict):
    """各种零件自己的造型、出图（build_body、plan、drawing）"""
    if result.get("part_type") == "bracket":
        from freecad_addon.fc import ai_bracket_doc

        return ai_bracket_doc
    if result.get("part_type") == "housing":
        from freecad_addon.fc import ai_housing_doc

        return ai_housing_doc
    import sys

    return sys.modules[__name__]


def place(doc, run_out: dict, *, name: str, drawing_no: str = "", get=None) -> dict:
    gen = run_out.get("model") or {}
    if gen.get("readback") != "pass":
        raise DrawingError(T("模型没有生成或回读不一致，不放进文档"))
    result = run_out["result"]
    if result.get("part_type") == "gearbox":                 # 两个零件、两张图（ADR-0335）
        from freecad_addon.fc import ai_gearbox_doc

        return ai_gearbox_doc.place(doc, run_out, name=name, drawing_no=drawing_no)
    g = FM.chosen(result)["geometry"]
    kind = _kind(result)
    body = kind.build_body(doc, g, name)
    want = gen["volume_mm3"]
    if abs(body.Shape.Volume - want) > VOL_REL * want:
        raise DrawingError(T(f"可编辑模型与校核过的模型不一致：体积 {body.Shape.Volume:.0f}，应为 {want:.0f} mm³"))
    pl = kind.plan(result)
    page, checks = None, []
    if A._wenquest() is not None:
        page, checks = kind.drawing(doc, body, result, pl, name=name, drawing_no=drawing_no, mass_kg=gen.get("mass_kg"))
    else:
        pl["marks"], pl["todo"] = [], ["工程图要在问渠 CAD 里出", *pl["todo"]]
    sheet = A.bom_sheet(doc, gen.get("bom") or [])
    track(body, result["status"])
    return {"part": body, "page": page, "sheet": sheet, "dimension_checks": checks, "marks": pl["marks"], "todo": pl["todo"]}


def step_path(run_out: dict) -> Path:
    return Path(run_out["out_dir"]) / run_out["model"]["step"]
