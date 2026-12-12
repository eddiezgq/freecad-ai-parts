"""有限元前查模型、修相切零壁厚、去小特征（ADR-0218 S10）。要 OpenCascade（可选依赖 occ：cadquery-ocp）；不联网、不调用 LLM。

网格划不出最常见的原因不是自相交，而是“相切零壁厚”：一个圆柱面和另一个面沿一条线相切，两者在拓扑上不相连（那条线
不是两面的公共边）。OpenCascade 的严格检查（BRepCheck）照样通过，网格器（gmsh、Netgen）却在接触线上分不清两侧。

- `contacts(shape)`：每条边取中点、每个顶点，各与不含它的面算距离，小于 tol 的就是接触；零长度边单列。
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
            on = []
            for k in range(21):                    # 沿切线取点：两面都含、又不在两面公共边上的点（公共边上是圆角正常相接）
                v = v0 + (v1 - v0) * k / 20
                pt = gp_Pnt(foot[0] + v * d.X(), foot[1] + v * d.Y(), foot[2] + v * d.Z())
                if boxes[ci].IsOut(pt) or boxes[pi].IsOut(pt):
                    continue
                vx = BRepBuilderAPI_MakeVertex(pt).Vertex()
                if _dist(vx, fs[ci]) < tol and _dist(vx, fs[pi]) < tol and all(_dist(vx, e) >= tol for e in shared):
                    on.append(v)
            if len(on) < 2:
                continue
            a_, b_ = min(on), max(on)
            p0 = [foot[k] + a_ * (d.X(), d.Y(), d.Z())[k] for k in range(3)]
            p1 = [foot[k] + b_ * (d.X(), d.Y(), d.Z())[k] for k in range(3)]
            out.append({"cyl": ci, "plane": pi, "line": ([round(x, 6) for x in p0], [round(x, 6) for x in p1]),
                        "radius_mm": R, "normal": [sg * n.X(), sg * n.Y(), sg * n.Z()], "length_mm": abs(b_ - a_)})
    del BRep_Tool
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
    th = R / 4
    w = math.sqrt(2 * R * th) + th
    corner = gp_Pnt(*(p0[k] - w * lat[k] for k in range(3)))
    t.update({"thickness_mm": th, "half_width_mm": w})
    # gp_Ax2(原点, Z = 接触线方向, X = 平面朝轴的法向)：长方体 dx 沿法向（厚）、dy 沿 Z×X（宽）、dz 沿接触线（长）
    return BRepPrimAPI_MakeBox(gp_Ax2(corner, gp_Dir(*u), gp_Dir(*n)), th, 2 * w, L).Shape()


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
    lines, odd = list(con["tangents"]), []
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
        out.update(ok=False, why=f"有 {len(odd)} 处接触不是“圆柱与平面沿直母线相切”，不自动修（要在模型里修）", unrecognized=odd)
        return out
    shape = old
    if lines:
        tools = [_fill_box(t) for t in lines]
        shape, left = _fuse_all(old, tools)
        if shape is None:
            out.update(ok=False, why=f"补料的布尔运算有 {len(left)} 块做不成", fills=lines)
            return out
        out["fills"] = lines
        again = contacts(shape)
        if again["edges"] or again["vertices"] or again["zero_length_edges"] or again["tangents"]:
            out.update(ok=False, why="补料后仍有接触", after=again)
            return out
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
    out.update(ok=True, volume_after_mm3=volume(new), added_mm3=volume(mid) - v0, face_map=fm)
    return out
