"""F9 零件变形在 FreeCAD 里显示（ADR-0184 实现记录 PR ④）。需要 FreeCAD。

表面结果（`analysis.fea.fixture_contact` 的 surface，或两次相减的增量）做成网格对象：顶点按放大倍数移到变形后的位置，
按沿加工面法向的位移着发散色（蓝压进、红离开、灰为 0，`core.deform_colors`）；对象上记结论（让刀、回弹、判定、可信度）。
零件原样另放一份半透明的作对照由调用方决定。
"""

from __future__ import annotations

import numpy as np

from assist.i18n import tr as T
from freecad_addon.core.deform_colors import diverging


def _prop(obj, name: str, value: str) -> None:
    if name not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", name, T("零件库结论"), T("零件库 / 有限元的结论（只读）"))
        obj.setEditorMode(name, 1)
    setattr(obj, name, value)


def _nearest(X: np.ndarray, Q: np.ndarray) -> np.ndarray:
    """Q 每一点在 X 里最近点的下标（有 scipy 用 KD 树，没有就分块暴力找）"""
    try:
        from scipy.spatial import cKDTree

        return cKDTree(X).query(Q)[1]
    except ImportError:
        out = np.empty(len(Q), int)
        for i in range(0, len(Q), 512):
            d = ((Q[i:i + 512, None, :] - X[None, :, :]) ** 2).sum(axis=2)
            out[i:i + 512] = d.argmin(axis=1)
        return out


def show(doc, surface: dict, normal, *, name: str = "F9_deformation", scale: float = 1.0, vmax: float | None = None,
         notes: dict[str, str] | None = None):
    """建一个着色网格对象并返回它。scale：变形放大倍数（只影响显示）；vmax：色标的端点（mm），不给取最大值"""
    import Mesh

    P = np.asarray(surface["positions"], float)
    U = np.asarray(surface["u"], float)
    T3 = np.asarray(surface["triangles"], int)
    X = P + float(scale) * U
    m = Mesh.Mesh()
    m.addFacets([[tuple(X[a]), tuple(X[b]), tuple(X[c])] for a, b, c in T3])
    obj = doc.addObject("Mesh::Feature", name)
    obj.Mesh = m
    un = U @ np.asarray(normal, float)
    # Mesh 合并重合的顶点、坐标按单精度存：按合并后的顶点位置找回最近的原节点，取那个节点的值
    #（按四舍五入的坐标查表会因单精度对不上、落到默认节点，颜色成斑）
    vals = un[_nearest(X, np.array([[p.x, p.y, p.z] for p in m.Points], float))] if len(X) else []
    obj.addProperty("App::PropertyColorList", "VertexColors", T("零件库结论"), T("按沿加工面法向的位移着色"))
    obj.VertexColors = diverging(vals, vmax)
    _prop(obj, "DeformationScale", f"×{scale:g}")
    _prop(obj, "ColorRange", f"±{(vmax if vmax is not None else float(np.max(np.abs(un)) if len(un) else 0.0)):.4g} mm")
    for k, v in (notes or {}).items():
        _prop(obj, k, v)
    doc.recompute()
    if getattr(obj, "ViewObject", None) is not None:
        obj.ViewObject.Coloring = True
        obj.ViewObject.Lighting = "Two side"
    return obj
