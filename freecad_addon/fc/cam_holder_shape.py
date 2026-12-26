"""从三维模型取刀柄外形（ADR-0324，对标清单 E1）：模型的 Z 轴是刀轴（主轴方向朝 +Z，夹刀的一端在下面），
用过刀轴的平面（XZ 平面）剖开，剖面线段取外包络，得到 holder.profile_mm [[半径, 离刀尖的距离], …]。
厂家给的刀柄 STEP（海德汉、山特维克等都提供）导进 FreeCAD 后直接用；不是回转体时取的是 XZ 剖面上的最大半径。"""

from __future__ import annotations

from itertools import pairwise

from freecad_addon.core import cam_tool_outline as O


class HolderShapeError(ValueError):
    pass


def profile_from_shape(shape, start_z: float = 0.0, flip: bool = False, deflection: float = 0.01) -> list[list[float]]:
    """shape → 刀柄外形；刀柄下端（夹刀端）放在离刀尖 start_z 处（一般 = 伸出长）；flip：模型夹刀端朝上时翻过来"""
    import FreeCAD

    if shape is None or shape.isNull():
        raise HolderShapeError("没有形状")
    wires = shape.slice(FreeCAD.Vector(0, 1, 0), 0.0)
    segs = []
    for w in wires:
        for e in w.Edges:
            pts = e.discretize(Deflection=deflection)
            for a, b in pairwise(pts):
                za, zb = (-a.z, -b.z) if flip else (a.z, b.z)
                segs.append(((abs(a.x), za), (abs(b.x), zb)))
    prof = O.envelope_profile(segs)
    if len(prof) < 2:
        raise HolderShapeError("模型过刀轴（XZ 平面）剖不出轮廓：刀柄的轴线要在模型的 Z 轴上")
    z0 = prof[0][1]
    return [[r, round(z - z0 + float(start_z), 4)] for r, z in prof]
