"""M1 几何读取的 OpenCascade 版（ADR-0218 S9）：与 `extract_part.py` 输出同一格式（fixture-part-geometry/1），
不用 FreeCAD，只用 OpenCascade 的 Python 绑定（pip 包 cadquery-ocp，FreeCAD 1.0 用的也是 OCCT 7.8）。

    python tools/fixture_m1/extract_part_occ.py <零件.step> <输出.json> [<来源说明>]

面序号、面的几何摘要、外轮廓与内孔折线、外包长方体组的算法都照 FreeCAD 版：
- 面序号 = TopExp::MapShapes(shape, FACE) 的顺序（FreeCAD 的 shape.Faces 就是这个）；
- 平面法向、圆柱孔/外圆判断用 BRepGProp_Face（已按面的朝向翻转，同 FreeCAD 的 Face.normalAt）；
- 折线 = BRepAdaptor_CompCurve + GCPnts_UniformDeflection（同 FreeCAD 的 Wire.discretize(Deflection=...)）；
- 整体剖分 = BRepMesh_IncrementalMesh，各面的点按坐标合并（面与面共用边上的点，没有面间细缝）。
换实现后用机壳下件对照 FreeCAD 版的结果（tests/test_fixture_extract_occ_0218.py）。

面邻接图（ADR-0256 T1）：`edges` 每条是两个面的一条公共棱——凹凸、二面角、棱长、中点。已有的几何文件补这一项：

    python tools/fixture_m1/extract_part_occ.py --edges <零件.step> <几何.json>    （核对 STEP 指纹，只加 edges，别的不动）
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from OCP.Bnd import Bnd_Box, Bnd_OBB
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_CompCurve, BRepAdaptor_Curve, BRepAdaptor_Curve2d
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools
from OCP.ElSLib import ElSLib
from OCP.GCPnts import GCPnts_UniformDeflection
from OCP.GeomAbs import GeomAbs_SurfaceType as ST
from OCP.GeomAdaptor import GeomAdaptor_Surface
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.gp import gp_Pnt, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_WIRE
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

from engine import meshgeom

CELL_MM = 5.0
DEFLECTION_MM = 0.2
WIRE_DEFLECTION_MM = 0.05

# FreeCAD 的曲面类名（face_summary 写进 surface_type），按 GeomAbs 类型对应
_OTHER = {ST.GeomAbs_Torus: "Toroid", ST.GeomAbs_Sphere: "Sphere", ST.GeomAbs_BSplineSurface: "BSplineSurface",
          ST.GeomAbs_BezierSurface: "BezierSurface", ST.GeomAbs_SurfaceOfRevolution: "SurfaceOfRevolution",
          ST.GeomAbs_SurfaceOfExtrusion: "SurfaceOfExtrusion", ST.GeomAbs_OffsetSurface: "OffsetSurface"}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_step(path: str):
    r = STEPControl_Reader()
    if r.ReadFile(path) != IFSelect_RetDone:
        raise ValueError(f"STEP 读不了：{path}")
    r.TransferRoots()
    return r.OneShape()


def _items(shape, kind) -> list:
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, m)
    return [m.FindKey(i) for i in range(1, m.Extent() + 1)]


def _v(p) -> list[float]:
    return [float(p.X()), float(p.Y()), float(p.Z())]


def _unit(d) -> list[float]:
    x, y, z = float(d.X()), float(d.Y()), float(d.Z())
    n = math.sqrt(x * x + y * y + z * z)
    return [x / n, y / n, z / n]


def _normal(face, u: float, v: float):
    p, n = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal(u, v, p, n)
    return p, n


def face_summary(i: int, face) -> dict:
    """同 `freecad_addon.fc.partreq_model.face_summary`。"""
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    c = g.CentreOfMass()
    out = {"index": i, "center": _v(c), "area_mm2": float(g.Mass())}
    surf = BRep_Tool.Surface_s(face)
    ad = GeomAdaptor_Surface(surf)
    t = ad.GetType()
    if t == ST.GeomAbs_Plane:
        u, v = ElSLib.Parameters_s(ad.Plane(), c)
        _, n = _normal(face, u, v)
        out.update(surface="plane", normal=_unit(n), point=_v(c))
    elif t == ST.GeomAbs_Cylinder:
        cy = ad.Cylinder()
        ax = cy.Axis()
        out.update(surface="cylinder", axis_point=_v(ax.Location()), axis_dir=_unit(ax.Direction()), radius_mm=float(cy.Radius()))
        try:  # 孔还是外圆：面的外法向指向轴线的是孔
            u, v = ElSLib.Parameters_s(cy, c)  # 解析投影：质心在轴线上也有解（FreeCAD 的 Surface.parameter 同样取得到）
            p, n = _normal(face, u, v)
            a = gp_Vec(ax.Direction())
            r = gp_Vec(ax.Location(), p)
            r = r - a * r.Dot(a)
            out["inner"] = bool(n.Dot(r) < 0)
        except Exception:  # noqa: BLE001  取不到就不写，核对时不查孔轴
            out.pop("inner", None)
    elif t == ST.GeomAbs_Cone:
        co = ad.Cone()
        out.update(surface="cone", axis_point=_v(co.Apex()), axis_dir=_unit(co.Axis().Direction()),
                   half_angle_deg=math.degrees(abs(co.SemiAngle())))
    else:
        out["surface"] = "other"
        out["surface_type"] = _OTHER.get(t, str(t).split("_")[-1])
    return out


def _poly(wire) -> list[list[float]]:
    curve = BRepAdaptor_CompCurve(wire)
    d = GCPnts_UniformDeflection(curve, WIRE_DEFLECTION_MM)
    out = [[round(float(p.X()), 6), round(float(p.Y()), 6), round(float(p.Z()), 6)]
           for p in (d.Value(k) for k in range(1, d.NbPoints() + 1))]
    if len(out) > 1 and out[0] == out[-1]:
        out.pop()
    return out


def mesh_whole(shape, faces, deflection_mm: float):
    BRepMesh_IncrementalMesh(shape, deflection_mm)
    V: list[list[float]] = []
    T: list[list[int]] = []
    seen: dict[tuple, int] = {}
    for f in faces:
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(TopoDS.Face_s(f), loc)
        if tri is None:
            continue
        tr = loc.Transformation()
        ids = []
        for k in range(1, tri.NbNodes() + 1):
            p = tri.Node(k).Transformed(tr)
            key = (p.X(), p.Y(), p.Z())
            if key not in seen:
                seen[key] = len(V)
                V.append([float(p.X()), float(p.Y()), float(p.Z())])
            ids.append(seen[key])
        rev = f.Orientation().name == "TopAbs_REVERSED"
        for k in range(1, tri.NbTriangles() + 1):
            a, b, c = tri.Triangle(k).Get()
            T.append([ids[a - 1], ids[c - 1], ids[b - 1]] if rev else [ids[a - 1], ids[b - 1], ids[c - 1]])
    return V, T


SMOOTH_DEG = 1.0          # 两面法向夹角小于它算相切光滑（圆角接平面）；B-rep 里相切的面法向理论上相同，留 1° 给数值误差


def _face_normal_at(face, p, edge=None, t=None):
    """面在棱上一点的外法向（已按面的朝向翻转）。先用棱在这个面上的参数曲线取 (u, v)（准，不会落到曲面别的地方）；
    取不到再把点投影到曲面上"""
    if edge is not None:
        try:
            c2 = BRepAdaptor_Curve2d(edge, face)
            uv = c2.Value(t)
            _, n = _normal(face, uv.X(), uv.Y())
            if n.Magnitude() > 1e-12:
                return n
        except Exception:  # noqa: BLE001, S110  参数曲线取不到（个别 STEP 没写），退回投影
            pass
    pr = GeomAPI_ProjectPointOnSurf(p, BRep_Tool.Surface_s(face))
    if pr.NbPoints() == 0:
        raise ValueError("棱上的点投影不到邻面上")
    u, v = pr.LowerDistanceParameters()
    _, n = _normal(face, u, v)
    return n


def _orient_in(edge, face):
    """棱在这个面的边界里的朝向（面的外边界逆时针、内边界顺时针，从面外看）"""
    for e in _items(face, TopAbs_EDGE):
        if e.IsSame(edge):
            return e.Orientation()
    return edge.Orientation()


def adjacency(shape, faces_: list) -> list[dict]:
    """面邻接图的边（ADR-0256 T1）：每条两面共有的棱一条，接缝棱（同一个面自己接自己，如圆柱的接缝）不记。
    凹凸按 B-rep 的通行判法：棱的中点处，取棱在面 a 边界里的走向 t，两面的外法向 na、nb；
    (na × nb)·t > 0 是凸棱（材料角小于 180°），< 0 是凹棱；两法向夹角 < SMOOTH_DEG 是相切光滑。
    二面角记材料一侧的角：凸棱 180° − 法向夹角，凹棱 180° + 法向夹角，光滑 180°。"""
    fm = TopTools_IndexedMapOfShape()                      # 面序号同 _items（MapShapes 的顺序）
    TopExp.MapShapes_s(shape, TopAbs_FACE, fm)
    if fm.Extent() != len(faces_):
        raise ValueError("面表与零件对不上")

    def find(f):
        i = fm.FindIndex(f)
        if i == 0:
            raise KeyError("棱的邻面不在面表里")
        return i - 1
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, m)
    out = []
    for k in range(1, m.Extent() + 1):
        edge = TopoDS.Edge_s(m.FindKey(k))
        if BRep_Tool.Degenerated_s(edge):
            continue
        anc = [TopoDS.Face_s(f) for f in m.FindFromIndex(k)]
        ids = sorted({find(f) for f in anc})
        if len(ids) != 2:                                  # 接缝棱（一个面）或非流形（三个面以上）不进图
            continue
        fa, fb = (next(f for f in anc if find(f) == i) for i in ids)
        c = BRepAdaptor_Curve(edge)
        t0, t1 = c.FirstParameter(), c.LastParameter()
        p, d = gp_Pnt(), gp_Vec()
        tm = 0.5 * (t0 + t1)
        c.D1(tm, p, d)
        if _orient_in(edge, fa) == TopAbs_REVERSED:
            d = d.Reversed()
        na, nb = _face_normal_at(fa, p, edge, tm), _face_normal_at(fb, p, edge, tm)
        na.Normalize()
        nb.Normalize()
        ang = math.degrees(na.Angle(nb))
        g = GProp_GProps()
        BRepGProp.LinearProperties_s(edge, g)
        if ang < SMOOTH_DEG:
            kind, dihedral = "smooth", 180.0
        else:
            convex = na.Crossed(nb).Dot(d) > 0
            kind, dihedral = ("convex", 180.0 - ang) if convex else ("concave", 180.0 + ang)
        out.append({"faces": ids, "kind": kind, "dihedral_deg": round(dihedral, 4), "length_mm": round(float(g.Mass()), 4),
                    "mid": [round(x, 4) for x in _v(p)]})
    out.sort(key=lambda e: (e["faces"], e["mid"]))
    return out


def faces_only(shape):
    """只留面：NIST 件的 STEP 里带实体以外的线（标注），量外包时要去掉（ADR-0260 S15）"""
    c, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(c)
    for f in _items(shape, TopAbs_FACE):
        b.Add(c, f)
    return c


def obb(shape) -> dict:
    """有向外包（ADR-0256 T2）：OpenCascade 的最优有向外包（BRepBndLib::AddOBB，按三角网格），三条边从长到短，
    轴向是单位向量（符号不定，只表示方向）"""
    o = Bnd_OBB()
    BRepBndLib.AddOBB_s(faces_only(shape), o, True, True, False)
    axes = [(2 * o.XHSize(), o.XDirection()), (2 * o.YHSize(), o.YDirection()), (2 * o.ZHSize(), o.ZDirection())]
    axes.sort(key=lambda a: -a[0])
    c = o.Center()
    return {"center": [round(float(c.X()), 4), round(float(c.Y()), 4), round(float(c.Z()), 4)],
            "size_mm": [round(float(a[0]), 4) for a in axes],
            "axes": [[round(float(a[1].X()), 9), round(float(a[1].Y()), 9), round(float(a[1].Z()), 9)] for a in axes]}


def extract(step: str, note: str = "") -> dict:
    shape = load_step(step)
    faces_ = [TopoDS.Face_s(f) for f in _items(shape, TopAbs_FACE)]
    faces = []
    for i, f in enumerate(faces_):
        d = face_summary(i, f)
        if d["surface"] == "plane":
            outer = BRepTools.OuterWire_s(f)
            d["outline"] = _poly(outer)
            d["holes"] = [_poly(TopoDS.Wire_s(w)) for w in _items(f, TopAbs_WIRE) if not w.IsSame(outer)]
        else:                                                  # 这个面占的三维范围：查压板正下方是不是全是实体用（ADR-0260 S18）
            fb = Bnd_Box()
            BRepBndLib.AddOptimal_s(f, fb, False, False)
            v = fb.Get()
            d["bbox_mm"] = [[round(x, 4) for x in v[:3]], [round(x, 4) for x in v[3:]]]
        faces.append(d)
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    V, T = mesh_whole(shape, faces_, DEFLECTION_MM)
    bb = Bnd_Box()  # 同 FreeCAD 的 BoundBox：剖分以后按三角网格取，间隙 0
    BRepBndLib.Add_s(faces_only(shape), bb, True)
    bb.SetGap(0.0)
    lo, hi = bb.CornerMin(), bb.CornerMax()
    pad = meshgeom.CHORD_FACTOR * DEFLECTION_MM
    boxes = meshgeom.box_cover(V, T, CELL_MM, pad)
    return {"format": "fixture-part-geometry/1", "note": note, "step": Path(step).name, "step_sha256": sha256_file(step),
            "bbox_mm": [_v(lo), _v(hi)], "volume_mm3": float(g.Mass()), "centroid_mm": _v(g.CentreOfMass()),
            "obb": obb(shape), "faces": faces, "edges": adjacency(shape, faces_), "cover": {"cell_mm": CELL_MM, "deflection_mm": DEFLECTION_MM, "pad_mm": pad,
                                      "boxes": [[[round(x, 4) for x in b[0]], [round(x, 4) for x in b[1]]] for b in boxes]}}


def add_edges(step: str, geom_path: str) -> dict:
    """已有的几何文件补面邻接图和有向外包：STEP 指纹要对得上，面数要一样，别的字段不动"""
    g = json.loads(Path(geom_path).read_text(encoding="utf-8"))
    if sha256_file(step) != g["step_sha256"]:
        raise ValueError("STEP 指纹与几何文件对不上")
    shape = load_step(step)
    faces_ = [TopoDS.Face_s(f) for f in _items(shape, TopAbs_FACE)]
    if len(faces_) != len(g["faces"]):
        raise ValueError(f"面数对不上：STEP {len(faces_)}，几何文件 {len(g['faces'])}")
    out = {}
    for k, v in g.items():                                 # obb 放在 faces 前面、edges 放在 faces 后面，同 extract 的顺序
        if k in ("obb", "edges"):
            continue
        if k == "faces":
            out["obb"] = obb(shape)
        out[k] = v
        if k == "faces":
            out["edges"] = adjacency(shape, faces_)
    return out


if __name__ == "__main__" and sys.argv[1] == "--edges":
    out = add_edges(sys.argv[2], sys.argv[3])
    Path(sys.argv[3]).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(out["edges"]), "条公共棱")
elif __name__ == "__main__":
    out = extract(sys.argv[1], sys.argv[3] if len(sys.argv) > 3 else "")
    Path(sys.argv[2]).parent.mkdir(parents=True, exist_ok=True)
    Path(sys.argv[2]).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(out["faces"]), "面，", len(out["cover"]["boxes"]), "个外包长方体")
