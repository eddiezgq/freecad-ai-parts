"""三维标注里“指到面”的核对（ADR-0164 第 13.1 节）：用几何条件在模型的面里找，必须正好找到一个。

模型的面由 FreeCAD 一侧读出（`freecad_addon/fc/partreq_faces.py`），这里只拿数据比对，不读文件、不调 FreeCAD。
TOL_MM、TOL_RAD 是数值容差（模型浮点误差），不是工程公差；某个面要放宽，在该面的 `tol_mm` 里写。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from engine.workholding.linalg import Vec, cross, dot, norm, sub

TOL_MM = 1e-3
TOL_RAD = 1e-4


@dataclass(frozen=True)
class ModelFace:
    """模型上的一个面（FreeCAD 读出的几何摘要）。index 是读出时的面序号（只用于报告，模型一改就变）。"""

    index: int
    surface: str                      # plane / cylinder / cone / other
    center: Vec                       # 形心
    area_mm2: float
    normal: Vec | None = None         # 平面：外法向（已按面的朝向翻转）
    point: Vec | None = None          # 平面：面上一点
    axis_point: Vec | None = None     # 圆柱、圆锥：轴线上一点
    axis_dir: Vec | None = None       # 圆柱、圆锥：轴线方向（单位向量，正负不论）
    radius_mm: float | None = None    # 圆柱半径
    half_angle_deg: float | None = None  # 圆锥半角
    inner: bool | None = None         # 圆柱：孔（内圆柱，面朝轴线）为 True，外圆柱为 False；读不出为 None

    @staticmethod
    def from_dict(d: Mapping) -> ModelFace:
        def v(key):
            x = d.get(key)
            return None if x is None else tuple(float(t) for t in x)

        def f(key):
            x = d.get(key)
            return None if x is None else float(x)

        inner = d.get("inner")
        return ModelFace(int(d["index"]), str(d["surface"]), v("center"), float(d["area_mm2"]), v("normal"), v("point"),
                         v("axis_point"), v("axis_dir"), f("radius_mm"), f("half_angle_deg"),
                         None if inner is None else bool(inner))


def _unit(a: Sequence[float]) -> Vec | None:
    n = norm(a)
    return None if n == 0 or not math.isfinite(n) else tuple(x / n for x in a)


def _angle(a: Vec, b: Vec) -> float:
    return math.atan2(norm(cross(a, b)), dot(a, b))


def _axis_angle(a: Vec, b: Vec) -> float:
    """两条轴线的夹角（方向正负不论）。"""
    t = _angle(a, b)
    return min(t, math.pi - t)


def _line_distance(p: Vec, line_point: Vec, line_dir: Vec) -> float:
    return norm(cross(sub(p, line_point), line_dir))


def selector_matches(sel: Mapping, face: ModelFace) -> bool:
    """这个几何条件是否指到这个面。"""
    tol = float(sel.get("tol_mm", TOL_MM))
    surface = sel["surface"]
    if surface != face.surface:
        return False
    center = tuple(float(x) for x in sel["center"])
    if face.center is None or norm(sub(center, face.center)) > tol:
        return False
    if "area_mm2" in sel and abs(float(sel["area_mm2"]) - face.area_mm2) > max(tol * math.sqrt(face.area_mm2), 1e-6):
        return False
    if surface == "plane":
        n = _unit(sel["normal"])
        if n is None or face.normal is None or face.point is None or _angle(n, face.normal) > TOL_RAD:
            return False
        return abs(dot(sub(tuple(sel["point"]), face.point), face.normal)) <= tol
    if surface in ("cylinder", "cone"):
        a = _unit(sel["axis_dir"])
        if a is None or face.axis_dir is None or face.axis_point is None or _axis_angle(a, face.axis_dir) > TOL_RAD:
            return False
        if _line_distance(tuple(sel["axis_point"]), face.axis_point, face.axis_dir) > tol:
            return False
        if surface == "cylinder":
            return face.radius_mm is not None and abs(float(sel["radius_mm"]) - face.radius_mm) <= tol
        return face.half_angle_deg is not None and abs(float(sel["half_angle_deg"]) - face.half_angle_deg) <= math.degrees(TOL_RAD)
    return True  # other：只凭形心（和面积）


def find(sel: Mapping, faces: Sequence[ModelFace]) -> list[ModelFace]:
    """几何条件在模型里指到的全部面；正确时正好一个。"""
    return [f for f in faces if selector_matches(sel, f)]


def selector_from_face(face: ModelFace) -> dict:
    """人点选一个面时，按读到的几何写出几何条件（面板用；人确认后存进 part-requirements）。"""
    out: dict = {"surface": face.surface, "center": list(face.center), "area_mm2": face.area_mm2}
    if face.surface == "plane":
        out.update(normal=list(face.normal), point=list(face.point))
    elif face.surface == "cylinder":
        out.update(axis_point=list(face.axis_point), axis_dir=list(face.axis_dir), radius_mm=face.radius_mm)
    elif face.surface == "cone":
        out.update(axis_point=list(face.axis_point), axis_dir=list(face.axis_dir), half_angle_deg=face.half_angle_deg)
    return out
