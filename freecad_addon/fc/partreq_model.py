"""读真实零件给三维标注用（ADR-0164 第 13.1 节第 1、5 条）。只能在 FreeCAD 的 Python 中导入。

- 读 STEP、算文件指纹；
- 把每个面的几何摘要读出来（平面、圆柱、圆锥的参数，形心，面积），交给 `engine.partreq` 核对指面；
- 严格检查：先做 FreeCAD 的基本检查，再逐面做布尔前检查（BOP check），有缺陷的面逐个报出（面号、类型、形心），不悄悄修；
  面与面之间的自相交逐面查不出来，用包围盒相交的面对两两再查一遍；
- 剖分成三角网格（每个三角形记着来自哪个面），给外包长方体组、网格距离用（`engine.meshgeom`）。
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

import FreeCAD  # noqa: F401  须先于 Part 导入，否则在普通 Python 中会段错误
import Part

_ERR = re.compile(r"Error in (\w+): BOPAlgo[ _](\w+)")  # FreeCAD 1.0 自相交写 “BOPAlgo SelfIntersect”，其余带下划线
KINDS = {  # OCC 的检查项 → 中文
    "BOPAlgo_InvalidCurveOnSurface": "曲线不在曲面上",
    "BOPAlgo_SelfIntersect": "自相交",
    "BOPAlgo_TooSmallEdge": "边太短",
    "BOPAlgo_NonRecoverableFace": "面无法恢复",
    "BOPAlgo_IncompatibilityOfVertex": "顶点不一致",
    "BOPAlgo_IncompatibilityOfEdge": "边不一致",
    "BOPAlgo_IncompatibilityOfFace": "面不一致",
    "BOPAlgo_OperationAborted": "检查中止",
    "BOPAlgo_GeomAbs_C0": "曲面只有 C0 连续",
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_step(path: str) -> Part.Shape:
    s = Part.Shape()
    s.read(path)
    return s


def load_assembly(paths) -> tuple[Part.Shape, str]:
    """合件：几个零件的 STEP（已在装配坐标里）在内存里拼成一个复合体，面序号按文件先后接着排。
    不另存成一个 STEP 再读：有缺陷的实体（如机壳上件）经 STEP 写读一遍会变（实测一个面的包围盒变成上百万毫米）。
    指纹 = 各文件 SHA-256 按顺序用“+”连起来再取 SHA-256；任一零件模型变了，指纹就变。"""
    parts = [load_step(p) for p in paths]
    sha = hashlib.sha256("+".join(sha256_file(p) for p in paths).encode()).hexdigest()
    return Part.makeCompound(parts), sha


def _v(p) -> list[float]:
    return [float(p.x), float(p.y), float(p.z)]


def _unit(p) -> list[float]:
    n = math.sqrt(p.x * p.x + p.y * p.y + p.z * p.z)
    return [float(p.x / n), float(p.y / n), float(p.z / n)]


def face_summary(i: int, f: Part.Face) -> dict:
    """一个面的几何摘要（`engine.partreq.faces.ModelFace.from_dict` 读）。"""
    s = f.Surface
    c = f.CenterOfMass
    out = {"index": i, "center": _v(c), "area_mm2": float(f.Area)}
    if isinstance(s, Part.Plane):
        u, v = f.Surface.parameter(c)
        out.update(surface="plane", normal=_unit(f.normalAt(u, v)), point=_v(c))  # normalAt 已按面的朝向翻转
    elif isinstance(s, Part.Cylinder):
        out.update(surface="cylinder", axis_point=_v(s.Center), axis_dir=_unit(s.Axis), radius_mm=float(s.Radius))
        try:  # 孔还是外圆：面的外法向（已按朝向翻转）指向轴线的是孔
            u, v = s.parameter(c)
            p, n = f.valueAt(u, v), f.normalAt(u, v)
            a = s.Axis
            a.normalize()
            r = p - s.Center
            r = r - a * r.dot(a)
            out["inner"] = bool(n.dot(r) < 0)
        except Exception:  # noqa: BLE001  取不到就不写，核对时不查孔轴
            out.pop("inner", None)
    elif isinstance(s, Part.Cone):
        out.update(surface="cone", axis_point=_v(s.Apex), axis_dir=_unit(s.Axis), half_angle_deg=math.degrees(abs(s.SemiAngle)))
    else:
        out["surface"] = "other"
        out["surface_type"] = type(s).__name__
    return out


def read_faces(shape: Part.Shape) -> list[dict]:
    return [face_summary(i, f) for i, f in enumerate(shape.Faces)]


def _errors(shape) -> Counter:
    try:
        shape.check(True)
    except ValueError as e:  # FreeCAD 用 ValueError 报 BOP 检查的结果；别的异常照常抛出，不当作“没问题”
        found = Counter("BOPAlgo_" + k for _, k in _ERR.findall(str(e)))
        return found or Counter({f"检查出错：{str(e)[:200]}": 1})
    return Counter()


def strict_check(shape: Part.Shape, pairs: bool = True) -> dict:
    """严格检查（不修）：返回整体结论、逐面缺陷、面与面的自相交。

    `pairs=False` 时不做两两复查（大模型很慢时用），自相交只给整体计数。
    """
    if shape.isNull() or not shape.Faces:
        return {"valid": False, "ok": False, "whole": {"模型是空的": 1}, "faces": [], "self_intersections": [], "n_faces": 0,
                "orientation": None}
    whole = _errors(shape)
    # 实体朝向反了，读出的平面外法向会全部朝里（标注全指错）：当作缺陷报出
    reversed_solids = [i for i, so in enumerate(shape.Solids) if so.Volume < 0 or so.Orientation == "Reversed"]
    if reversed_solids:
        whole["实体朝向反了"] = len(reversed_solids)
    faces = []
    for i, f in enumerate(shape.Faces):
        k = _errors(f)
        if k:
            faces.append({"index": i, "surface": type(f.Surface).__name__, "center": _v(f.CenterOfMass),
                          "kinds": {KINDS.get(x, x): n for x, n in k.items()}})
    inter = []
    if pairs and whole.get("BOPAlgo_SelfIntersect"):
        F = shape.Faces
        bb = [f.BoundBox for f in F]
        for i in range(len(F)):
            for j in range(i + 1, len(F)):
                if bb[i].intersect(bb[j]) and _errors(Part.makeCompound([F[i], F[j]])).get("BOPAlgo_SelfIntersect"):
                    inter.append({"faces": [i, j], "centers": [_v(F[i].CenterOfMass), _v(F[j].CenterOfMass)]})
    valid = bool(shape.isValid())
    return {"valid": valid, "ok": valid and not whole and not faces, "orientation": shape.Orientation,
            "whole": {KINDS.get(x, x): n for x, n in whole.items()}, "faces": faces, "self_intersections": inter,
            "n_faces": len(shape.Faces)}


def mesh_whole(shape: Part.Shape, deflection_mm: float):
    """整体剖分（面与面共用边上的点，没有面间细缝）：给 `meshgeom.contains` 判里外用。"""
    pts, tris = shape.tessellate(deflection_mm)
    return [_v(p) for p in pts], [list(t) for t in tris]


def mesh(shape: Part.Shape, deflection_mm: float):
    """逐面剖分成三角网格：返回顶点、三角形、每个三角形来自的面号（报“哪个面最近”用）。
    弦高不是严格上限，后面的外扩、余量取 meshgeom.CHORD_FACTOR × deflection_mm。"""
    V: list[list[float]] = []
    T: list[list[int]] = []
    owner: list[int] = []
    for i, f in enumerate(shape.Faces):
        pts, tris = f.tessellate(deflection_mm)
        base = len(V)
        V += [_v(p) for p in pts]
        T += [[base + a, base + b, base + c] for a, b, c in tris]
        owner += [i] * len(tris)
    return V, T, owner
