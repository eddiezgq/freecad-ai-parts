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

import contextlib
import hashlib
import json
import math
import multiprocessing as mp
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import numpy as np
import OCP
from OCP.BinTools import BinTools
from OCP.Bnd import Bnd_Box, Bnd_OBB
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import (
    BRepAdaptor_CompCurve,
    BRepAdaptor_Curve,
    BRepAdaptor_Curve2d,
    BRepAdaptor_Surface,
)
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy, BRepBuilderAPI_Transform
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools, BRepTools_ReShape
from OCP.ElSLib import ElSLib
from OCP.GCPnts import GCPnts_UniformDeflection
from OCP.GeomAbs import GeomAbs_SurfaceType as ST
from OCP.GeomAdaptor import GeomAdaptor_Surface
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.GeomConvert import GeomConvert_SurfToAnaSurf
from OCP.gp import gp_Pnt, gp_Quaternion, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.Message import Message, Message_PrinterOStream
from OCP.ShapeFix import ShapeFix_Edge, ShapeFix_Face, ShapeFix_Shape
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import (
    TopAbs_EDGE,
    TopAbs_FACE,
    TopAbs_FORWARD,
    TopAbs_REVERSED,
    TopAbs_SOLID,
    TopAbs_WIRE,
)
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Face, TopoDS_Iterator, TopoDS_Shape
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

from engine import meshgeom

CELL_MM = 5.0
UNIFY_S = 60.0                   # 并面最多算多久：个别零件（连杆，118 个面）几何库算不完，停不下来（ADR-0260 S30）
_STUCK: set[tuple] = set()       # 本进程里试过、并不完的零件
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
    """读 STEP，并整理成好认的面。整理过的面号和原文件不一样：要按面号找原文件里的面，用 matched_step"""
    return _tidy(path)[0]


def _tidy(path: str) -> tuple:
    """(整理好的零件, 转正时转了多少度)。整理一次最慢要一两分钟，而一趟选路要读几十次：结果按文件指纹和整理程序的指纹存在本机临时目录（ADR-0260 S40）。
    每次都从盘上重读一份，不共用：后面的程序会往形状上剖网格。并面没算完的（机器忙、被杀掉）不存，免得把没并好的样子一直用下去"""
    home = Path(tempfile.gettempdir()) / f"fap-tidy-{os.getuid() if hasattr(os, 'getuid') else 0}"
    key = hashlib.sha256(f"{sha256_file(path)} {sha256_file(__file__)} {getattr(OCP, '__version__', '')}".encode()).hexdigest()[:32]
    shp, deg = home / f"{key}.bin", home / f"{key}.json"
    with contextlib.suppress(Exception):                       # 没存过、存坏了、别人建的目录：都重算
        if _mine(home):
            s, d = TopoDS_Shape(), json.loads(deg.read_text(encoding="utf-8"))
            if BinTools.Read_s(s, str(shp)) and not s.IsNull():
                return s, d
    s, d = straight(canonical(raw_step(path)))
    s, done = _whole(s)
    if not done:
        return s, d
    with contextlib.suppress(OSError):                         # 存不下不要紧，下次重算
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _mine(home):
            return s, d
        t = home / f"{key}-{os.getpid()}"
        if BinTools.Write_s(s, f"{t}.bin"):
            os.replace(f"{t}.bin", shp)
            Path(f"{t}.json").write_text(json.dumps(d), encoding="utf-8")
            os.replace(f"{t}.json", deg)                       # 形状先落盘，再放这个，别的进程看见它就能用
    return s, d


def _mine(home: Path) -> bool:
    """临时目录是大家共用的：只认自己建、别人写不进的"""
    st = home.stat()
    return not hasattr(os, "getuid") or st.st_uid == os.getuid() and not st.st_mode & 0o022


TILT_MAX_DEG, TILT_MIN_DEG = 0.1, 1e-3
SQUARE_MIN = 0.01        # 正对坐标轴的平面、圆柱占不到这么多，就当整件是斜着放的
TILT_GAIN = 2.0          # 转完，正对坐标轴的面积至少翻一倍才算“原来是歪的”


def _directions(shape) -> list[tuple[np.ndarray, float]]:
    """平面法向、圆柱轴线（不分正反）和它们的面积，方向相差不到 TILT_MIN_DEG 的并成一组，大的在前"""
    out: list = []
    for x in _items(shape, TopAbs_FACE):
        f, g = TopoDS.Face_s(x), GProp_GProps()
        s = BRepAdaptor_Surface(f)
        if s.GetType() not in (ST.GeomAbs_Plane, ST.GeomAbs_Cylinder):
            continue
        d = np.array(_v((s.Plane() if s.GetType() == ST.GeomAbs_Plane else s.Cylinder()).Axis().Direction()))
        d *= np.sign(d[np.argmax(np.abs(d))])
        BRepGProp.SurfaceProperties_s(f, g)
        for r in out:
            if np.linalg.norm(np.cross(r[0], d)) < math.radians(TILT_MIN_DEG):
                r[1] += g.Mass()
                break
        else:
            out.append([d, g.Mass()])
    return sorted(((d, a) for d, a in out), key=lambda r: -r[1])


def straight(shape) -> tuple:
    """模型整体歪了就转正，只转不改形状（ADR-0260 S40）：有的零件是按装配里的位置导出来的，差 0.04° 就认不出朝下的端面。
    歪不到 TILT_MAX_DEG 的直接转；歪得多的，要整件几乎没有一块面正对坐标轴才转：有基准面在轴上、别处斜着的，是设计的。
    面积最大的那组方向偏了才转，再看和它垂直的里面最大的一组；最大的就在轴上，旁边的小斜面是设计的拔模，不动。
    整个顶面设计成一点点斜、面积正好比底面大的，转了反而把底面弄歪：转完正对坐标轴的面积没有翻倍，就用原样。返回 (零件, 转了多少度)"""
    square = lambda s: sum(a for d, a in _directions(s) if np.linalg.norm(np.cross(d, np.eye(3)[int(np.argmax(np.abs(d)))])) < math.radians(TILT_MIN_DEG))
    was, total, first, dirs = shape, gp_Quaternion(), None, _directions(shape)
    most = math.sin(math.radians(TILT_MAX_DEG)) if square(shape) > SQUARE_MIN * sum(a for _, a in dirs) else 1.0
    for _ in range(2):                                         # 先转正最大的一组，再绕它转，转正另一根轴
        d = next((d for d, _ in _directions(shape) if first is None or abs(d[first]) < math.sin(math.radians(TILT_MAX_DEG))), None)      # 第二根轴只在和第一根垂直的里面找
        k = int(np.argmax(np.abs(d))) if d is not None else 0
        if d is None or np.linalg.norm(np.cross(d, np.eye(3)[k])) > most:
            break
        if first is not None:
            d = np.where(np.arange(3) == first, 0.0, d)
        first = k if first is None else first
        if np.linalg.norm(np.cross(d, np.eye(3)[k])) / np.linalg.norm(d) < math.radians(TILT_MIN_DEG):
            continue
        q, t = gp_Quaternion(gp_Vec(*map(float, d)), gp_Vec(*map(float, np.eye(3)[k]))), gp_Trsf()
        t.SetRotation(q)
        shape, total = BRepBuilderAPI_Transform(shape, t, True).Shape(), q * total
    if shape is not was and square(shape) < TILT_GAIN * square(was):
        return was, 0.0
    return shape, round(math.degrees(2 * math.acos(min(1.0, abs(total.W())))), 4)


def matched_step(path: str, geom: dict, out: str) -> tuple[str, dict]:
    """有限元读的 STEP 要和几何文件里的面号对得上（ADR-0260 S25）。原文件对得上就用原文件；对不上（几何是整理过的面）就把整理过的零件写到 out，
    按面心、面积逐个对好，返回 (STEP, 面号改好的几何)。对不齐的抛 ValueError，不猜"""
    def pair(shape):
        got = [face_summary(i, TopoDS.Face_s(f)) for i, f in enumerate(_items(shape, TopAbs_FACE))]
        if len(got) != len(geom["faces"]):
            return None
        left, ids = set(range(len(got))), []
        for f in geom["faces"]:
            i = min(left, key=lambda k: math.dist(got[k]["center"], f["center"]) + abs(got[k]["area_mm2"] - f["area_mm2"]) / max(f["area_mm2"], 1.0))
            if math.dist(got[i]["center"], f["center"]) > 0.02 or abs(got[i]["area_mm2"] - f["area_mm2"]) > 5e-3 * f["area_mm2"] + 0.01 or got[i]["surface"] != f["surface"]:
                return None
            left.discard(i)
            ids.append(i)
        return ids
    raw = raw_step(path)
    if (ids := pair(raw)) == [f["index"] for f in geom["faces"]]:
        return path, geom
    if ids is None:
        Message.DefaultMessenger_s().RemovePrinters(Message_PrinterOStream.get_type_descriptor_s())      # 写文件时别往屏幕上刷统计
        w = STEPControl_Writer()
        w.Transfer(load_step(path), STEPControl_AsIs)
        if w.Write(out) != IFSelect_RetDone or (ids := pair(raw_step(out))) is None:
            raise ValueError("整理过的零件写出去再读回来，面对不上号")
        path = out
    return path, {**geom, "faces": [{**f, "index": i} for f, i in zip(geom["faces"], ids, strict=True)]}


def raw_step(path: str):
    r = STEPControl_Reader()
    if r.ReadFile(path) != IFSelect_RetDone:
        raise ValueError(f"STEP 读不了：{path}")
    r.TransferRoots()
    return r.OneShape()


ANA_TOL_MM = 1e-3       # 样条面离标准面最远多少还算同一个面
ANA_VOL_REL = 1e-4      # 换完、并完体积差超过这个比例就不算数，用原样


def _volume(shape) -> float:
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g, 1e-6)
    return float(g.Mass())


def _meshed(shape) -> bool:
    """每个面都剖得出网格：有的换法几何检查、体积都对，面却剖不出来，后面查碰撞的外包就会缺一块"""
    s = BRepBuilderAPI_Copy(shape).Shape()
    BRepMesh_IncrementalMesh(s, DEFLECTION_MM, False, 0.5)
    for x in _items(s, TopAbs_FACE):
        t = BRep_Tool.Triangulation_s(TopoDS.Face_s(x), TopLoc_Location())
        if t is None or t.NbTriangles() == 0:
            return False
    return True


def canonical(shape):
    """有的软件把平面、圆柱、圆锥也写成样条面，认不出底面和孔（ADR-0260 S25）。离标准面不超过 ANA_TOL_MM 的换成标准面，边不动；
    没有这种面的零件原样返回。换完几何无效、体积对不上、有面剖不出网格的，锥面不换再试一次，还不行就原样返回，不冒险。"""
    for kinds in ((ST.GeomAbs_Plane, ST.GeomAbs_Cylinder, ST.GeomAbs_Cone), (ST.GeomAbs_Plane, ST.GeomAbs_Cylinder)):
        got = _to_analytic(shape, kinds)
        if got is None:
            return shape
        same = len(_items(got, TopAbs_SOLID)) == len(_items(shape, TopAbs_SOLID)) and abs(_volume(got) - _volume(shape)) <= ANA_VOL_REL * abs(_volume(shape))
        if same and BRepCheck_Analyzer(got).IsValid() and _meshed(got):
            return got
    return shape


def _to_analytic(shape, kinds):
    """样条面里其实是 kinds 这几种标准面的换掉；一个都没有返回 None"""
    rs, b, n = BRepTools_ReShape(), BRep_Builder(), 0
    for x in _items(shape, TopAbs_FACE):
        f, loc = TopoDS.Face_s(x), TopLoc_Location()
        surf = BRep_Tool.Surface_s(f, loc)
        if GeomAdaptor_Surface(surf).GetType() not in (ST.GeomAbs_BSplineSurface, ST.GeomAbs_BezierSurface):
            continue
        conv = GeomConvert_SurfToAnaSurf(surf)
        ana = conv.ConvertToAnalytical(ANA_TOL_MM)
        if ana is None or conv.Gap() > ANA_TOL_MM or GeomAdaptor_Surface(ana).GetType() not in kinds:
            continue
        g, it, fix = TopoDS_Face(), TopoDS_Iterator(f.Oriented(TopAbs_FORWARD)), ShapeFix_Edge()
        b.MakeFace(g, ana, loc, BRep_Tool.Tolerance_s(f))
        while it.More():
            b.Add(g, it.Value())
            it.Next()
        for e in _items(g, TopAbs_EDGE):
            fix.FixAddPCurve(TopoDS.Edge_s(e), g, BRep_Tool.IsClosed_s(TopoDS.Edge_s(e), f), ANA_TOL_MM)
        sf = ShapeFix_Face(g)
        sf.FixOrientationMode = 0
        sf.Perform()
        g = sf.Face()
        g.Orientation(f.Orientation())
        rs.Replace(f, g)
        n += 1
    if not n:
        return None
    fx = ShapeFix_Shape(rs.Apply(shape))
    fx.Perform()
    return fx.Shape()


def _mesh_volume(shape) -> float:
    s = BRepBuilderAPI_Copy(shape).Shape()                    # 网格留在副本上，不带给后面的程序
    BRepMesh_IncrementalMesh(s, 0.05, False, 0.1)
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(s, g, False, False, True)
    return float(g.Mass())


def _unify(shape):
    u = ShapeUpgrade_UnifySameDomain(shape, True, True, False)
    u.Build()
    return u.Shape()


def _unify_to(shape, path: str) -> None:
    if not BinTools.Write_s(_unify(shape), path):
        raise OSError(path)


def _finishes(fn, *args, limit_s: float) -> bool:
    """fn 在时限内算不算得完：几何库在自己的代码里转圈时打断不了，先在子进程里试一遍"""
    q = mp.get_context("fork").Process(target=fn, args=args)
    q.start()
    q.join(limit_s)
    if q.is_alive():
        q.kill()
        q.join()
        return False
    return q.exitcode == 0


def whole(shape):
    """见 _whole；只要零件"""
    return _whole(shape)[0]


def _whole(shape) -> tuple:
    """有的软件把一个整圆柱写成两个半圆柱、一个平面写成几块，认不出整圈的外圆和孔（ADR-0260 S25）。同一个面上相邻的几块并成一块。
    体积用网格核对：解析积分在并好的圆柱面上会差千分之几，不能拿来判。对不上、几何无效、到时间并不完就用原样。返回 (零件, 算没算完)"""
    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b)
    key = (len(_items(shape, TopAbs_FACE)), *(round(v, 3) for v in b.Get()))
    if key in _STUCK:
        return shape, False
    with tempfile.TemporaryDirectory() as t:                   # 子进程算完写出来，这边直接用，不再算一遍
        if not _finishes(_unify_to, shape, f"{t}/u.bin", limit_s=UNIFY_S):
            _STUCK.add(key)
            return shape, False
        out = TopoDS_Shape()
        if not BinTools.Read_s(out, f"{t}/u.bin") or out.IsNull():
            return shape, False
    if len(_items(out, TopAbs_FACE)) == len(_items(shape, TopAbs_FACE)):
        return shape, True
    v = _mesh_volume(shape)
    same = len(_items(out, TopAbs_SOLID)) == len(_items(shape, TopAbs_SOLID)) and abs(_mesh_volume(out) - v) <= ANA_VOL_REL * abs(v)
    return (out if same and BRepCheck_Analyzer(out).IsValid() and (_meshed(out) or not _meshed(shape)) else shape), True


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
    shape, turned = _tidy(step)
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
            **({"turned_deg": turned} if turned else {}), "bbox_mm": [_v(lo), _v(hi)], "volume_mm3": float(g.Mass()), "centroid_mm": _v(g.CentreOfMass()),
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
