"""F2 定位点在哪（ADR-0164 第 3a 节）：落在零件面上的接触点要在面内、离边够远，不在这次要加工的面上。

零件面：编号、平面上一点、外法向、外轮廓多边形（可带内孔），以及这次装夹是否加工它。边缘余量由人或企业给，
程序不猜；没给时报出实际距离，判 unknown。ON_FACE_MM、NORMAL_RAD 是数值容差，不是工程数值。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from engine.result import FAIL, PASS, UNKNOWN, CheckResult, Finding
from engine.workholding.contacts import Contact, _perp
from engine.workholding.linalg import Vec, cross, dot, sub, unit

CHECK = "locator_placement"
ON_FACE_MM = 1e-3
NORMAL_RAD = 1e-3


@dataclass(frozen=True)
class Face:
    id: str
    origin: Vec
    normal: Vec                                   # 外法向（指向零件外面）
    outline: tuple[Vec, ...]                      # 外轮廓，三维点，按顺序
    holes: tuple[tuple[Vec, ...], ...] = field(default_factory=tuple)
    machined: bool = False                        # 这次装夹加工这个面

    @staticmethod
    def make(id: str, origin, normal, outline, holes=(), machined: bool = False) -> Face:
        """建面并查几何自洽：轮廓和内孔的点都在平面上，内孔的顶点都在外轮廓里（多边形自交不查）"""
        def pts(seq):
            out = tuple(tuple(float(x) for x in p) for p in seq)
            if len(out) < 3:
                raise ValueError(f"面 {id} 的轮廓至少要三个点")
            if not all(math.isfinite(x) for p in out for x in p):
                raise ValueError(f"面 {id} 的轮廓坐标不是有限数")
            return out
        f = Face(id, tuple(float(x) for x in origin), unit(tuple(float(x) for x in normal)), pts(outline),
                 tuple(pts(h) for h in holes), bool(machined))
        for p in [*f.outline, *(q for h in f.holes for q in h)]:
            if abs(dot(sub(p, f.origin), f.normal)) > ON_FACE_MM:
                raise ValueError(f"面 {id} 的轮廓点 {p} 不在面的平面上")
        outer = [_flat(f, q) for q in f.outline]
        for h in f.holes:
            if not all(_inside(_flat(f, q), outer) or _edge_distance(_flat(f, q), outer) <= ON_FACE_MM for q in h):
                raise ValueError(f"面 {id} 的内孔不在外轮廓里")
        return f


def _axes(n: Vec) -> tuple[Vec, Vec]:
    u = _perp(n)
    return u, cross(n, u)


def _flat(face: Face, p: Vec) -> tuple[float, float]:
    u, v = _axes(face.normal)
    d = sub(p, face.origin)
    return dot(d, u), dot(d, v)


def _inside(pt: tuple[float, float], poly: Sequence[tuple[float, float]]) -> bool:
    x, y = pt
    inside = False
    for (x1, y1), (x2, y2) in zip(poly, [*poly[1:], poly[0]], strict=True):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _edge_distance(pt: tuple[float, float], poly: Sequence[tuple[float, float]]) -> float:
    best = math.inf
    for a, b in zip(poly, [*poly[1:], poly[0]], strict=True):
        ab = (b[0] - a[0], b[1] - a[1])
        ap = (pt[0] - a[0], pt[1] - a[1])
        L2 = ab[0] ** 2 + ab[1] ** 2
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, (ap[0] * ab[0] + ap[1] * ab[1]) / L2))
        best = min(best, math.hypot(ap[0] - t * ab[0], ap[1] - t * ab[1]))
    return best


def check_placement(contacts: Sequence[Contact], faces: Sequence[Face], margin_mm: float | None) -> CheckResult:
    """F2：落在零件面上的接触点（contact.face 不为空的）逐条查；销等不在平面上的接触不查落点（由 F5 查配合）"""
    if margin_mm is not None and not (math.isfinite(margin_mm) and margin_mm >= 0):
        raise ValueError("边缘余量要为不小于 0 的有限数")
    res = CheckResult(CHECK)
    by_id = {f.id: f for f in faces}
    on_faces = [k for k in contacts if k.face is not None]
    if not on_faces:
        res.reason = "没有落在零件平面上的接触点"
        return res
    for k in on_faces:
        f = by_id.get(k.face)
        if f is None:
            res.findings.append(Finding(FAIL, f"{k.name}：零件上没有面 {k.face}", ports=[k.name]))
            continue
        if f.machined:
            res.findings.append(Finding(FAIL, f"{k.name} 落在这次要加工的面 {f.id} 上", ports=[k.name]))
            continue
        off = abs(dot(sub(k.point, f.origin), f.normal))
        if off > ON_FACE_MM:
            res.findings.append(Finding(FAIL, f"{k.name} 不在面 {f.id} 上（离面 {off:.3g} mm）", ports=[k.name]))
            continue
        angle = math.acos(max(-1.0, min(1.0, -dot(k.normal, f.normal))))
        if angle > NORMAL_RAD:
            res.findings.append(Finding(FAIL, f"{k.name} 的接触方向没有垂直顶住面 {f.id}（差 {math.degrees(angle):.1f}°）",
                                        ports=[k.name]))
            continue
        p = _flat(f, k.point)
        outer = [_flat(f, q) for q in f.outline]
        holes = [[_flat(f, q) for q in h] for h in f.holes]
        d = min([_edge_distance(p, outer), *(_edge_distance(p, h) for h in holes)])
        on_edge = d <= ON_FACE_MM                                   # 边上的点统一按“在边上、离边 0”算，不看射线法的偶然结果
        if not on_edge and (not _inside(p, outer) or any(_inside(p, h) for h in holes)):
            res.findings.append(Finding(FAIL, f"{k.name} 落在面 {f.id} 外面（或落在孔里）", ports=[k.name]))
            continue
        d = 0.0 if on_edge else d
        if margin_mm is None:
            res.findings.append(Finding(UNKNOWN, f"{k.name} 离面 {f.id} 的边 {d:.1f} mm；边缘余量没给，判不了",
                                        ports=[k.name], measured=round(d, 6), unit="mm"))
        elif d < margin_mm:
            res.findings.append(Finding(FAIL, f"{k.name} 离面 {f.id} 的边 {d:.1f} mm，小于要求的 {margin_mm:g} mm",
                                        ports=[k.name], measured=round(d, 6), unit="mm"))
        else:
            res.findings.append(Finding(PASS, f"{k.name} 在面 {f.id} 内，离边 {d:.1f} mm（要求不小于 {margin_mm:g} mm）",
                                        ports=[k.name], measured=round(d, 6), unit="mm"))
    return res
