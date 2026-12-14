"""有限元前查模型、修相切零壁厚、去小特征（ADR-0218 S10）。要 OpenCascade（可选依赖 occ：cadquery-ocp）；不联网、不调用 LLM。

网格划不出最常见的原因不是自相交，而是“相切零壁厚”：一个圆柱面和另一个面沿一条线相切，两者在拓扑上不相连（那条线
不是两面的公共边）。OpenCascade 的严格检查（BRepCheck）照样通过，网格器（gmsh、Netgen）却在接触线上分不清两侧。

- `contacts(shape)`：每条边取中点、每个顶点，各与不含它的面算距离，小于 tol 的就是接触；零长度边单列。
- `bad_vertices(shape)`：公差大于 BAD_TOL 的顶点（坏角）；`repair` 把它们连同周围挖掉一小块（偏保守：少了材料，变形算大）。
- `repair(step_in, step_out, ...)`：接触全是“圆柱与平面沿直母线相切”时补料修掉（从平面朝圆柱轴补一块长方体，
  厚 t = R/4，宽 2w，w = √(2Rt) + t，补块边与圆柱面约 30° 相交、不留薄片）；有不认得的接触就不修、照实返回。
  可选去小圆角（半径不超过上限、转角不超过 100° 的圆柱面、圆环面，和球面；孔不去；算例要用的面保留），只为划网格。原始面号按几何对到新面号。

面号：与 `tools/fixture_m1/extract_part*.py` 相同，`TopExp.MapShapes(FACE)` 的顺序、从 0 起（gmsh 面号 = 它 + 1）。
"""

from __future__ import annotations

import math
from pathlib import Path

TOL = 1e-4                 # 接触判定（mm）
SAME = 1e-6                # 对面号时“点在面上”（mm）
FILLET_SPAN = math.radians(100)   # 去小特征时算圆角的最大转角（标准圆角 90°）
FILL_EXT = 0.5                    # 第二遍（或贴在曲面上）的补块两端各伸出（mm）
FILL_T_MAX = 2.0                  # 补块最厚（mm）：大半径相切时 R/4 太厚（ADR-0218 S13）
SMALL_EDGE = 1e-4                 # 零长度边：短于它的边用 ShapeFix_Wireframe 去掉（ADR-0218 S13）
BAD_TOL = 0.5                     # 顶点公差超过它（mm）：几条边在这点差这么远、靠公差“接上”（圆角没做全），网格器在那里划不出（S13）
NOTCH_MARGIN = 1.0                # 挖掉坏角的方块在公差球外再放出（mm）
NOTCH_MAX = 20.0                  # 挖的方块最长边（mm）：超过就不挖（几个坏角并成大块，挖掉的材料太多）


def _occ():
    try:
        import OCP  # noqa: F401
    except ImportError as e:                                  # pragma: no cover - 没装可选依赖
        raise RuntimeError('查模型要 OpenCascade：pip install -e ".[occ]"') from e


def load(step: str | Path):
    """读 STEP，返回第一个实体（问渠的 STEP 外面包着一层空的组合体）"""
    _occ()
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    r = STEPControl_Reader()
    if r.ReadFile(str(step)) != IFSelect_RetDone:
        raise ValueError(f"STEP 读不出：{step}")
    r.TransferRoots()
    ex = TopExp_Explorer(r.OneShape(), TopAbs_SOLID)
    if not ex.More():
        raise ValueError(f"STEP 里没有实体：{step}")
    return ex.Current()


def save(shape, step: str | Path) -> None:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    Interface_Static.SetIVal_s("write.step.verbose", 0)
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    if w.Write(str(step)) != IFSelect_RetDone:
        raise ValueError(f"STEP 写不出：{step}")


def _items(shape, kind):
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, m)
    return [m.FindKey(i) for i in range(1, m.Extent() + 1)]


def faces(shape):
    from OCP.TopAbs import TopAbs_FACE
    return _items(shape, TopAbs_FACE)


def _sub_ids(shape, kind) -> set:
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    k = {"edge": TopAbs_EDGE, "vertex": TopAbs_VERTEX}[kind]
    out, ex = set(), TopExp_Explorer(shape, k)
    while ex.More():
        out.add(ex.Current().__hash__())
        ex.Next()
    return out


def _box(shape, enlarge):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b, True)
    b.Enlarge(enlarge)
    return b


def _dist(a, b) -> float:
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    d = BRepExtrema_DistShapeShape(a, b)
    d.Perform()
    return d.Value() if d.IsDone() else math.inf


def _near_surface(f, p, tol) -> bool:
    """点离面所在的曲面（不管面的边界）是否不到 tol：快速筛，过了再用 BRepExtrema 算到面（含边界）的距离"""
    from OCP.BRep import BRep_Tool
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.TopoDS import TopoDS
    pr = GeomAPI_ProjectPointOnSurf(p, BRep_Tool.Surface_s(TopoDS.Face_s(f)))
    return pr.NbPoints() == 0 or pr.LowerDistance() < tol


def _xyz(p) -> list[float]:
    return [round(p.X(), 4), round(p.Y(), 4), round(p.Z(), 4)]


def volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    return g.Mass()


def contacts(shape, tol: float = TOL) -> dict:
    """{"edges": [{edge, owners, face, point}], "vertices": [{vertex, owners, face, point}], "zero_length_edges": [{edge, point}],
    "tangents": 圆柱与平面相切零壁厚的切线（见 tangent_lines；切线上不一定有边，边、角点查不全）}"""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.GCPnts import GCPnts_AbscissaPoint
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX
    from OCP.TopoDS import TopoDS
    fs = faces(shape)
    fe = [_sub_ids(f, "edge") for f in fs]
    fv = [_sub_ids(f, "vertex") for f in fs]
    boxes = [_box(f, tol) for f in fs]
    out = {"edges": [], "vertices": [], "zero_length_edges": []}
    for k, e in enumerate(_items(shape, TopAbs_EDGE)):
        ed = TopoDS.Edge_s(e)
        if BRep_Tool.Degenerated_s(ed):
            continue
        c = BRepAdaptor_Curve(ed)
        a, b = c.FirstParameter(), c.LastParameter()
        p = c.Value(0.5 * (a + b))
        owners = [i for i in range(len(fs)) if e.__hash__() in fe[i]]
        if GCPnts_AbscissaPoint.Length_s(c, a, b) < tol:
            out["zero_length_edges"].append({"edge": k, "owners": owners, "point": _xyz(p)})
            continue
        v = BRepBuilderAPI_MakeVertex(p).Vertex()
        for i, f in enumerate(fs):
            if e.__hash__() in fe[i] or boxes[i].IsOut(p) or not _near_surface(f, p, tol):
                continue
            if _dist(v, f) < tol:
                out["edges"].append({"edge": k, "owners": owners, "face": i, "point": _xyz(p)})
    for k, vx in enumerate(_items(shape, TopAbs_VERTEX)):
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(vx))
        owners = [i for i in range(len(fs)) if vx.__hash__() in fv[i]]
        for i, f in enumerate(fs):
            if vx.__hash__() in fv[i] or boxes[i].IsOut(p) or not _near_surface(f, p, tol):
                continue
            if _dist(vx, f) < tol:
                out["vertices"].append({"vertex": k, "owners": owners, "face": i, "point": _xyz(p)})
    out["tangents"] = tangent_lines(shape, tol)
    return out


def _edge_list(f) -> list:
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    out, ex = [], TopExp_Explorer(f, TopAbs_EDGE)
    while ex.More():
        out.append(ex.Current())
        ex.Next()
    return out


def _run(test, v0: float, v1: float) -> list[float]:
    """沿母线取 21 个点，返回最长一段相邻取样点都接触的那段（取样值）。只有两头两个点接触、中间不接触（比如平面在那里挖了缺口，
    只在两个公共顶点上碰着）不算一段接触线（ADR-0218 S13：上件 F287/F112 那样）"""
    vals = [v0 + (v1 - v0) * k / 20 for k in range(21)]
    best, cur = [], []
    for v in vals:
        if test(v):
            cur.append(v)
            if len(cur) > len(best):
                best = list(cur)
        else:
            cur = []
    return best


def _ends(test, on: list, v0: float, v1: float) -> tuple[float, float]:
    """沿母线取样得到的接触段两端（取样点）往外二分到 1e-4 mm：取样只有 21 个点，端点差一个步长，补块会短一截、留下一段接触"""
    step = (v1 - v0) / 20
    a, b = min(on), max(on)
    lo, hi = max(v0, a - step), a                       # lo 不在接触上（或已到面的边界）
    if lo < a and not test(lo):
        for _ in range(40):
            if hi - lo < 1e-4:
                break
            m = (lo + hi) / 2
            lo, hi = (lo, m) if test(m) else (m, hi)
        a = hi
    lo, hi = b, min(v1, b + step)
    if hi > b and not test(hi):
        for _ in range(40):
            if hi - lo < 1e-4:
                break
            m = (lo + hi) / 2
            lo, hi = (m, hi) if test(m) else (lo, m)
        b = lo
    return a, b


def tangent_lines(shape, tol: float = TOL) -> list[dict]:
    """圆柱面与平面相切、又不是两面的公共边的地方（相切零壁厚）：圆柱轴与平面平行、轴到平面的距离等于半径，
    切线上有一段既在圆柱面上、又在平面上，而且那段不在两面的公共边上（圆角与平面正常相接时切线就是公共边，不算）。
    返回 [{cyl, plane, line: (p0, p1), radius_mm, normal（平面朝圆柱轴一侧）, length_mm}]"""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS
    fs = faces(shape)
    cyls, planes = [], []
    for i, f in enumerate(fs):
        a = BRepAdaptor_Surface(TopoDS.Face_s(f))
        if a.GetType() == GeomAbs_Cylinder:
            cyls.append((i, a.Cylinder(), BRepTools.UVBounds_s(TopoDS.Face_s(f))))
        elif a.GetType() == GeomAbs_Plane:
            planes.append((i, a.Plane()))
    boxes = [_box(f, tol) for f in fs]
    edges = [_sub_ids(f, "edge") for f in fs]
    out = []
    for ci, cy, (_u0, _u1, v0, v1) in cyls:
        ax, R = cy.Axis(), cy.Radius()
        d, o = ax.Direction(), ax.Location()
        for pi, pl in planes:
            n = pl.Axis().Direction()
            if abs(d.X() * n.X() + d.Y() * n.Y() + d.Z() * n.Z()) > 1e-7:       # 轴与平面平行（留一点 STEP 导出的数值噪声）
                continue
            q = pl.Location()
            h = (o.X() - q.X()) * n.X() + (o.Y() - q.Y()) * n.Y() + (o.Z() - q.Z()) * n.Z()   # 轴到平面的有向距离
            if abs(abs(h) - R) > 1e-6 * max(1.0, R):
                continue
            sg = 1.0 if h > 0 else -1.0                                                    # 平面朝轴的一侧
            foot = (o.X() - h * n.X(), o.Y() - h * n.Y(), o.Z() - h * n.Z())               # 轴在平面上的投影：切线过它
            shared = [e for e in _edge_list(fs[ci]) if e.__hash__() in edges[pi]]
            def test(v, ci=ci, pi=pi, foot=foot, d=d, shared=shared):
                pt = gp_Pnt(foot[0] + v * d.X(), foot[1] + v * d.Y(), foot[2] + v * d.Z())
                if boxes[ci].IsOut(pt) or boxes[pi].IsOut(pt):
                    return False
                vx = BRepBuilderAPI_MakeVertex(pt).Vertex()
                return _dist(vx, fs[ci]) < tol and _dist(vx, fs[pi]) < tol and all(_dist(vx, e) >= tol for e in shared)
            # 沿切线取点：两面都含、又不在两面公共边上的点（公共边上是圆角正常相接）
            on = _run(test, v0, v1)
            if len(on) < 2:
                continue
            a_, b_ = _ends(test, on, v0, v1)
            p0 = [foot[k] + a_ * (d.X(), d.Y(), d.Z())[k] for k in range(3)]
            p1 = [foot[k] + b_ * (d.X(), d.Y(), d.Z())[k] for k in range(3)]
            out.append({"cyl": ci, "plane": pi, "line": ([round(x, 6) for x in p0], [round(x, 6) for x in p1]),
                        "radius_mm": R, "normal": [sg * n.X(), sg * n.Y(), sg * n.Z()], "length_mm": abs(b_ - a_)})
    out += _tangent_freeform(fs, cyls, boxes, edges, tol, {(t["cyl"], t["plane"]) for t in out})
    del BRep_Tool
    return out


def _tangent_freeform(fs, cyls, boxes, edges, tol, done) -> list[dict]:
    """圆柱面贴在一般曲面（铸件拔模壁常是 B 样条）上：圆柱轴线段到那个面的距离等于半径，接触点处取面朝轴的方向当法向，
    沿轴取点核对“既在圆柱面上、又在那个面上、又不在公共边上”的一段（ADR-0218 S13）"""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS
    out = []
    kinds = [BRepAdaptor_Surface(TopoDS.Face_s(f)).GetType() for f in fs]
    for ci, cy, (_u0, _u1, v0, v1) in cyls:
        ax, R = cy.Axis(), cy.Radius()
        d, o = ax.Direction(), ax.Location()
        dv = (d.X(), d.Y(), d.Z())
        A = gp_Pnt(o.X() + v0 * dv[0], o.Y() + v0 * dv[1], o.Z() + v0 * dv[2])
        B = gp_Pnt(o.X() + v1 * dv[0], o.Y() + v1 * dv[1], o.Z() + v1 * dv[2])
        if A.Distance(B) < 1e-6:
            continue
        seg = BRepBuilderAPI_MakeEdge(A, B).Edge()
        sb = _box(seg, R + tol)
        for fi, f in enumerate(fs):
            if fi == ci or kinds[fi] in (GeomAbs_Plane, GeomAbs_Cylinder) or (ci, fi) in done or sb.IsOut(boxes[fi]):
                continue
            ex = BRepExtrema_DistShapeShape(seg, f)
            ex.Perform()
            if not ex.IsDone() or abs(ex.Value() - R) > tol:
                continue
            pa, pf = ex.PointOnShape1(1), ex.PointOnShape2(1)
            nn = [pa.X() - pf.X(), pa.Y() - pf.Y(), pa.Z() - pf.Z()]
            L = math.sqrt(sum(x * x for x in nn))
            if L < 1e-9:
                continue
            nn = [x / L for x in nn]                                   # 面朝圆柱轴
            if abs(sum(nn[k] * dv[k] for k in range(3))) > 1e-6:      # 只认与轴垂直的接触（沿母线贴着）
                continue
            shared = [e for e in _edge_list(fs[ci]) if e.__hash__() in edges[fi]]
            def test(v, ci=ci, fi=fi, f=f, nn=nn, shared=shared, o=o, dv=dv, R=R):
                pt = gp_Pnt(o.X() + v * dv[0] - R * nn[0], o.Y() + v * dv[1] - R * nn[1], o.Z() + v * dv[2] - R * nn[2])
                if boxes[ci].IsOut(pt) or boxes[fi].IsOut(pt):
                    return False
                vx = BRepBuilderAPI_MakeVertex(pt).Vertex()
                return _dist(vx, fs[ci]) < tol and _dist(vx, f) < tol and all(_dist(vx, e) >= tol for e in shared)
            on = _run(test, v0, v1)
            if len(on) < 2:
                continue
            a_, b_ = _ends(test, on, v0, v1)
            p0 = [o.X() + a_ * dv[0] - R * nn[0], o.Y() + a_ * dv[1] - R * nn[1], o.Z() + a_ * dv[2] - R * nn[2]]
            p1 = [o.X() + b_ * dv[0] - R * nn[0], o.Y() + b_ * dv[1] - R * nn[1], o.Z() + b_ * dv[2] - R * nn[2]]
            out.append({"cyl": ci, "plane": fi, "line": ([round(x, 6) for x in p0], [round(x, 6) for x in p1]),
                        "radius_mm": R, "normal": nn, "length_mm": abs(b_ - a_), "freeform": True})
    return out


def _fill_box(t: dict):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    p0, p1 = t["line"]
    R, n = t["radius_mm"], t["normal"]
    u = [p1[k] - p0[k] for k in range(3)]
    L = math.sqrt(sum(x * x for x in u))
    u = [x / L for x in u]
    lat = [u[1] * n[2] - u[2] * n[1], u[2] * n[0] - u[0] * n[2], u[0] * n[1] - u[1] * n[0]]
    th = min(R / 4, FILL_T_MAX)
    w = math.sqrt(2 * R * th) + th
    ff = bool(t.get("freeform") or t.get("wrap"))
    # 往壁里伸：贴在曲面（拔模壁）上伸一个厚度，壁略弯也不留缝；贴平面的第二遍只伸 FILL_EXT——背面与壁面共面时布尔运算做不成
    # （上件 5 块），伸一个厚度又会穿出薄壁（上件 R38 那处）
    pen = th if t.get("freeform") else (FILL_EXT if ff else 0.0)
    ext = FILL_EXT if ff else 0.0                    # 两端各伸出一点：端面与凸台顶面、底面共面时布尔结果无效或留接触（上件四角凸台）
    corner = gp_Pnt(*(p0[k] - w * lat[k] - pen * n[k] - ext * u[k] for k in range(3)))
    t.update({"thickness_mm": th, "half_width_mm": w, "into_wall_mm": pen, "end_ext_mm": ext})
    # gp_Ax2(原点, Z = 接触线方向, X = 平面朝轴的法向)：长方体 dx 沿法向（厚）、dy 沿 Z×X（宽）、dz 沿接触线（长）
    return BRepPrimAPI_MakeBox(gp_Ax2(corner, gp_Dir(*u), gp_Dir(*n)), th + pen, 2 * w, L + 2 * ext).Shape()


def _end_slabs(t: dict) -> list:
    """补块伸出接触线两端的部分（各长 end_ext_mm）"""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    ext = t.get("end_ext_mm", 0.0)
    if not ext:
        return []
    p0, p1 = t["line"]
    n, th, w, pen = t["normal"], t["thickness_mm"], t["half_width_mm"], t["into_wall_mm"]
    u = [p1[k] - p0[k] for k in range(3)]
    L = math.sqrt(sum(x * x for x in u))
    u = [x / L for x in u]
    lat = [u[1] * n[2] - u[2] * n[1], u[2] * n[0] - u[0] * n[2], u[0] * n[1] - u[1] * n[0]]
    out = []
    for s0 in (-ext, L):
        c = gp_Pnt(*(p0[k] - w * lat[k] - pen * n[k] + s0 * u[k] for k in range(3)))
        out.append(BRepPrimAPI_MakeBox(gp_Ax2(c, gp_Dir(*u), gp_Dir(*n)), th + pen, 2 * w, ext).Shape())
    return out


def _outside(t: dict, old) -> list:
    """伸出部分里落在原零件外面（空气里）的块：补料真正“长出”零件外形的地方"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.TopAbs import TopAbs_SOLID
    out = []
    for sl in _end_slabs(t):
        c = BRepAlgoAPI_Cut(sl, old)
        if c.IsDone():
            out += [x for x in _items(c.Shape(), TopAbs_SOLID) if volume(x) > 1e-6]
    return out


def bad_vertices(shape, thr: float = BAD_TOL) -> list[dict]:
    """公差大于 thr 的顶点：[{point, tol_mm}]。BRepCheck 照样通过（顶点公差把差着的边“包”在一起），网格器在那里一维网格就自相交"""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopoDS import TopoDS
    out = []
    for v in _items(shape, TopAbs_VERTEX):
        t = BRep_Tool.Tolerance_s(TopoDS.Vertex_s(v))
        if t > thr:
            out.append({"point": _xyz(BRep_Tool.Pnt_s(TopoDS.Vertex_s(v))), "tol_mm": t})
    return out


def _notch_boxes(bad: list[dict], margin: float = NOTCH_MARGIN) -> list[tuple[list, list]]:
    """每个坏顶点取边长 2(公差 + margin) 的方块，相交的并成一块（包围盒），直到不再相交"""
    boxes = [([b["point"][k] - b["tol_mm"] - margin for k in range(3)], [b["point"][k] + b["tol_mm"] + margin for k in range(3)])
             for b in bad]
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                (a0, a1), (b0, b1) = boxes[i], boxes[j]
                if all(a0[k] <= b1[k] and b0[k] <= a1[k] for k in range(3)):
                    boxes[i] = ([min(a0[k], b0[k]) for k in range(3)], [max(a1[k], b1[k]) for k in range(3)])
                    del boxes[j]
                    merged = True
                    break
            if merged:
                break
    return boxes


def _notch(shape, boxes):
    """把方块从零件里挖掉；返回 (新实体或 None, 挖掉的体积 = 各方块与零件的交的体积)"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopTools import TopTools_ListOfShape
    tools = [BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape() for lo, hi in boxes]
    a, b = TopTools_ListOfShape(), TopTools_ListOfShape()
    a.Append(shape)
    for t in tools:
        b.Append(t)
    c = BRepAlgoAPI_Cut()
    c.SetArguments(a)
    c.SetTools(b)
    c.Build()
    if not c.IsDone():
        return None, None
    sol = _items(c.Shape(), TopAbs_SOLID)
    if len(sol) != 1 or not _valid(sol[0]):
        return None, None
    removed = 0.0
    for t in tools:
        m = BRepAlgoAPI_Common(shape, t)
        if m.IsDone():
            removed += volume(m.Shape())
    return sol[0], removed


def _in_wall(t: dict, old) -> bool:
    """补块往壁里伸 into_wall_mm 的那一层（厚 into_wall_mm、宽 2w、长同补块）要整个在原零件材料里：减去原零件后剩下的
    不到这层体积的 10⁻³，否则伸穿了薄壁。用布尔运算而不是取点判内外（取点的射线在相切处判不准）"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    p0, p1 = t["line"]
    n, w, pen, ext = t["normal"], t["half_width_mm"], t["into_wall_mm"], t.get("end_ext_mm", 0.0)
    u = [p1[k] - p0[k] for k in range(3)]
    L = math.sqrt(sum(x * x for x in u))
    u = [x / L for x in u]
    lat = [u[1] * n[2] - u[2] * n[1], u[2] * n[0] - u[0] * n[2], u[0] * n[1] - u[1] * n[0]]
    c = gp_Pnt(*(p0[k] - w * lat[k] - pen * n[k] - ext * u[k] for k in range(3)))
    layer = BRepPrimAPI_MakeBox(gp_Ax2(c, gp_Dir(*u), gp_Dir(*n)), pen, 2 * w, L + 2 * ext).Shape()
    cut = BRepAlgoAPI_Cut(layer, old)
    return cut.IsDone() and volume(cut.Shape()) <= 1e-3 * pen * 2 * w * (L + 2 * ext)


def _drop_small_edges(shape):
    from OCP.ShapeFix import ShapeFix_Wireframe
    from OCP.TopAbs import TopAbs_SOLID
    w = ShapeFix_Wireframe(shape)
    w.SetPrecision(SMALL_EDGE)
    w.ModeDropSmallEdges = True
    w.FixSmallEdges()
    sol = _items(w.Shape(), TopAbs_SOLID)
    return sol[0] if len(sol) == 1 and _valid(sol[0]) else None


def _solids(shape) -> int:
    from OCP.TopAbs import TopAbs_SOLID
    return len(_items(shape, TopAbs_SOLID))


def _valid(shape) -> bool:
    from OCP.BRepCheck import BRepCheck_Analyzer
    return not shape.IsNull() and BRepCheck_Analyzer(shape).IsValid()


def _fuse_all(shape, tools: list):
    """逐块并上；某块并不上（布尔运算失败、结果无效、体积变小）就放到后面再试，一轮没有进展就停"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.TopTools import TopTools_ListOfShape
    pending, res = list(range(len(tools))), shape
    while pending:
        left = []
        for k in pending:
            a, b = TopTools_ListOfShape(), TopTools_ListOfShape()
            a.Append(res)
            b.Append(tools[k])
            fu = BRepAlgoAPI_Fuse()
            fu.SetArguments(a)
            fu.SetTools(b)
            fu.Build()
            out = fu.Shape() if fu.IsDone() else None
            if out is not None and _valid(out) and _solids(out) == 1 and volume(out) >= volume(res) - 1e-6 and faces(out):
                res = out
            else:
                left.append(k)
        if len(left) == len(pending):
            return None, left
        pending = left
    return res, []


def _samples(f, n: int = 12) -> list:
    """面内的点（三角化后各三角形的形心，最多 n 个）"""
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.gp import gp_Pnt
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    face = TopoDS.Face_s(f)
    loc = TopLoc_Location()
    tr = BRep_Tool.Triangulation_s(face, loc)
    if tr is None:
        BRepMesh_IncrementalMesh(face, 0.5, False, 0.3, True)
        tr = BRep_Tool.Triangulation_s(face, loc)
    if tr is None:
        return []
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    surf = BRep_Tool.Surface_s(face)
    T = loc.Transformation()
    nt = tr.NbTriangles()
    step = max(1, nt // n)
    pts = []
    for j in range(1, nt + 1, step):
        a, b, c = tr.Triangle(j).Get()
        q = [tr.Node(i).Transformed(T) for i in (a, b, c)]
        g = gp_Pnt(sum(p.X() for p in q) / 3, sum(p.Y() for p in q) / 3, sum(p.Z() for p in q) / 3)
        pr = GeomAPI_ProjectPointOnSurf(g, surf)               # 平三角形的形心在弦上，投回曲面
        if pr.NbPoints():
            pts.append(pr.NearestPoint())
    return pts


def face_map(old, new) -> dict[int, list[int]]:
    """原始面号 → 新面号：原始面内的点落在哪些新面上（点到面距离 < SAME）。补料、去特征后没了的面对到 []"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    of, nf = faces(old), faces(new)
    nb = [_box(f, 1e-3) for f in nf]
    out = {}
    for i, f in enumerate(of):
        got = set()
        for p in _samples(f):
            v = BRepBuilderAPI_MakeVertex(p).Vertex()
            for j, g in enumerate(nf):
                if not nb[j].IsOut(p) and _near_surface(g, p, SAME) and _dist(v, g) < SAME:
                    got.add(j)
                    break
        out[i] = sorted(got)
    return out


def _small_faces(shape, rmax: float, keep: set) -> list:
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Sphere, GeomAbs_Torus
    from OCP.TopoDS import TopoDS
    out = []
    for i, f in enumerate(faces(shape)):
        if i in keep:
            continue
        face = TopoDS.Face_s(f)
        s = BRepAdaptor_Surface(face)
        t = s.GetType()
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
        # 只去圆角：圆柱面转过的角度（u）、圆环面小圆转过的角度（v）不超过 FILLET_SPAN；孔、轴（整圈、半圈）不去
        if t == GeomAbs_Cylinder and u1 - u0 <= FILLET_SPAN:
            r = s.Cylinder().Radius()
        elif t == GeomAbs_Torus and v1 - v0 <= FILLET_SPAN:
            r = s.Torus().MinorRadius()
        elif t == GeomAbs_Sphere:
            r = s.Sphere().Radius()
        else:
            continue
        if r <= rmax + 1e-9:
            out.append((i, f))
    return out


def repair(step_in: str | Path, step_out: str | Path, *, defeature_radius_mm: float | None = None, keep_faces=()) -> dict:
    """查接触、能修就修、可选去小特征，写 step_out。返回
    {ok, contacts, fills, why?, volume_before_mm3, volume_after_mm3, added_mm3, defeatured: [原始面号], face_map: {原始面号: [新面号]}}；
    ok 假时不写 step_out。keep_faces：算例要用的原始面号（去特征时保留）"""
    old = load(step_in)
    con = contacts(old)
    v0 = volume(old)
    out = {"contacts": con, "volume_before_mm3": v0, "fills": [], "defeatured": []}
    base = old
    if con["zero_length_edges"]:
        # 零长度边（两个曲面在一点上收成尖）：ShapeFix_Wireframe 去掉短边；体积变化不到 10⁻⁵、实体有效、再查不到才用（ADR-0218 S13）
        fixed = _drop_small_edges(old)
        if fixed is not None and abs(volume(fixed) - v0) <= 1e-5 * v0:
            c2 = contacts(fixed)
            if not c2["zero_length_edges"]:
                base, con = fixed, c2
                out["small_edges_dropped"] = len(out["contacts"]["zero_length_edges"])
    lines, odd = [], []
    def key(t):
        return (tuple(sorted(tuple(round(x, 3) for x in q) for q in t["line"])), tuple(round(x, 3) for x in t["normal"]))
    for t in con["tangents"]:                        # 同一条切线（凸台分成两半个圆柱面时各报一次）只补一块
        if all(key(t) != key(u_) for u_ in lines):
            lines.append(t)
    def on_line(p):
        for t in lines:
            a, b = t["line"]
            u = [b[k] - a[k] for k in range(3)]
            L2 = sum(x * x for x in u)
            s = max(0.0, min(1.0, sum((p[k] - a[k]) * u[k] for k in range(3)) / L2))
            if math.dist(p, [a[k] + s * u[k] for k in range(3)]) < 10 * TOL:
                return True
        return False
    odd += [e for e in con["edges"] if not on_line(e["point"])]      # 边、角点接触落在切线上的，由切线修掉
    odd += [v for v in con["vertices"] if not on_line(v["point"])]
    odd += con["zero_length_edges"]
    if odd:
        out.update(ok=False, why=f"有 {len(odd)} 处接触不是“圆柱沿母线贴在平面或壁面上”，不自动修（要在模型里修）", unrecognized=odd)
        return out
    shape = base
    if lines:
        # 第一遍：补块只填接触线那一段；补不上或补完还有接触（补块端面与凸台顶面、底面齐平），第二遍所有补块两端各伸 FILL_EXT、
        # 往壁里伸一个厚度（ADR-0218 S13）。伸到零件外面的部分记体积，不许碰算例要用的面
        for wrap in (False, True):
            for t in lines:
                t["wrap"] = wrap
            tools = [_fill_box(t) for t in lines]
            shape, left = _fuse_all(base, tools)
            if shape is None:
                out.update(ok=False, why=f"补料的布尔运算有 {len(left)} 块做不成", fills=lines)
                continue
            again = contacts(shape)
            if again["edges"] or again["vertices"] or again["zero_length_edges"] or again["tangents"]:
                out.update(ok=False, why="补料后仍有接触", after=again, fills=lines)
                continue
            out.pop("why", None)
            out.pop("after", None)
            break
        if out.get("why"):
            return out
        out["fills"], out["fill_pass"] = lines, 2 if lines[0]["wrap"] else 1
        kf = [faces(old)[i] for i in keep_faces]
        for t in lines:
            parts = _outside(t, old)
            t["outside_mm3"] = sum(volume(x) for x in parts)
            if any(_dist(x, f) < 10 * TOL for x in parts for f in kf):
                out.update(ok=False, why=f"补块（圆柱面 {t['cyl']} 贴面 {t['plane']}）伸出零件外形、碰到算例要用的面，不自动修")
                return out
            if t["into_wall_mm"] and not _in_wall(t, old):
                out.update(ok=False, why=f"补块（圆柱面 {t['cyl']} 贴面 {t['plane']}）往壁里伸 {t['into_wall_mm']:g} mm 穿出了壁，不自动修")
                return out
        out["outside_mm3"] = sum(t["outside_mm3"] for t in lines)
    filled = volume(shape) - volume(base)                     # 补进的体积：补料前后之差（原模型有坏角时整体体积不准，差是准的）
    bad = bad_vertices(shape)
    if bad:
        # 坏角（顶点公差大于 BAD_TOL，圆角没做全）：连同周围挖掉一小块。少了材料，刚度略小、变形算大，偏保守；
        # 方块碰到算例要用的面就不修（ADR-0218 S13）
        boxes = _notch_boxes(bad)
        out["bad_vertices"], out["notches"] = bad, [{"min_mm": lo, "max_mm": hi} for lo, hi in boxes]
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Pnt
        kf = [faces(old)[i] for i in keep_faces]
        big = [b for b in boxes if max(b[1][k] - b[0][k] for k in range(3)) > NOTCH_MAX]
        if big:
            out.update(ok=False, why=f"坏角（顶点公差超过 {BAD_TOL} mm）要挖的方块最长边超过 {NOTCH_MAX:g} mm，不自动修（要在模型里修）")
            return out
        for lo, hi in boxes:
            bx = BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()
            if any(_dist(bx, f) < 10 * TOL for f in kf):
                out.update(ok=False, why=f"坏角（顶点公差超过 {BAD_TOL} mm）挖掉的方块碰到算例要用的面，不自动修（要在模型里修）")
                return out
        cut, removed = _notch(shape, boxes)
        if cut is None:
            out.update(ok=False, why=f"坏角（顶点公差超过 {BAD_TOL} mm）挖不掉（布尔运算不成），要在模型里修")
            return out
        left = bad_vertices(cut)
        again = contacts(cut)
        if left or again["edges"] or again["vertices"] or again["zero_length_edges"] or again["tangents"]:
            out.update(ok=False, why="挖掉坏角后仍有坏角或接触", after=again, bad_left=left)
            return out
        shape, out["notch_removed_mm3"] = cut, removed
    mid = shape
    if defeature_radius_mm:
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing
        from OCP.TopTools import TopTools_ListOfShape
        m1 = face_map(old, mid)
        keep = {j for i in keep_faces for j in m1.get(i, [])}
        small = _small_faces(mid, float(defeature_radius_mm), keep)
        if small:
            lst = TopTools_ListOfShape()
            for _, f in small:
                lst.Append(f)
            d = BRepAlgoAPI_Defeaturing()
            d.SetShape(mid)
            d.AddFacesToRemove(lst)
            d.Build()
            res = d.Shape() if d.IsDone() else None
            if res is not None and _valid(res):
                shape = res
            else:
                out["defeature_failed"] = True
    save(shape, step_out)
    new = load(step_out)                                      # 面号按写出后再读进来的顺序（gmsh 读的就是这个文件）
    fm = face_map(old, new)
    lost = [i for i in keep_faces if not fm.get(i)]
    if lost:
        Path(step_out).unlink(missing_ok=True)
        out.update(ok=False, why=f"算例要用的面修完对不上：{lost}")
        return out
    out["defeatured"] = sorted(i for i, js in fm.items() if not js)          # 实际去掉的原始面
    out.update(ok=True, volume_after_mm3=volume(new), added_mm3=filled, face_map=fm)
    return out
