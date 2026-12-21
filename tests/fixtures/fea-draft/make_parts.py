"""生成 AI 起草评测（ADR-0212 F9-1）扩充样例的零件 STEP：按给定尺寸用 Gmsh 的 OpenCASCADE 内核建模。

这些是教科书式的典型构件（阶梯轴、空心轴、带孔块、法兰、支座、方板、钣金、梁、框架），尺寸是本脚本给定的，
不是某个真实设计。实体零件写 *.step；壳只写中面，梁只写轴线。重跑：python tests/fixtures/fea-draft/make_parts.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import gmsh

OUT = Path(__file__).resolve().parent / "parts"


def stepped_shaft(segs, bore=None):
    """沿 +z 的阶梯轴：segs = [(直径, 长)]；bore = 通孔直径"""
    occ, z, vols = gmsh.model.occ, 0.0, []
    for d, length in segs:
        vols.append((3, occ.addCylinder(0, 0, z, 0, 0, length, d / 2)))
        z += length
    v = occ.fuse(vols[:1], vols[1:])[0] if len(vols) > 1 else vols
    if bore:
        v = occ.cut(v, [(3, occ.addCylinder(0, 0, -1, 0, 0, z + 2, bore / 2))])[0]
    return v


def block_with_hole(dx, dy, dz, hole_d, hx, hy):
    occ = gmsh.model.occ
    b = occ.addBox(0, 0, 0, dx, dy, dz)
    return occ.cut([(3, b)], [(3, occ.addCylinder(hx, hy, -1, 0, 0, dz + 2, hole_d / 2))])[0]


def flange(d_out, t, d_hub, h_hub, d_bore):
    occ = gmsh.model.occ
    a = occ.addCylinder(0, 0, 0, 0, 0, t, d_out / 2)
    b = occ.addCylinder(0, 0, t, 0, 0, h_hub, d_hub / 2)
    v = occ.fuse([(3, a)], [(3, b)])[0]
    return occ.cut(v, [(3, occ.addCylinder(0, 0, -1, 0, 0, t + h_hub + 2, d_bore / 2))])[0]


def angle_block(lx, ly, t, h):
    """实体 L 形角座：底板 lx × ly × t，x = 0 处立板 t × ly × h"""
    occ = gmsh.model.occ
    a = occ.addBox(0, 0, 0, lx, ly, t)
    b = occ.addBox(0, 0, t, t, ly, h - t)
    return occ.fuse([(3, a)], [(3, b)])[0]


def pillow(dx, dy, dz, d_bore, h_axis):
    """轴承座：底座方块，y 向通孔（孔轴线在 z = h_axis）"""
    occ = gmsh.model.occ
    b = occ.addBox(-dx / 2, 0, 0, dx, dy, dz)
    return occ.cut([(3, b)], [(3, occ.addCylinder(0, -1, h_axis, 0, dy + 2, 0, d_bore / 2))])[0]


def joint_cap(a, t, z0, holes, d_hole):
    """关节端盖（方板 a × a × t，底面在 z0），四角通孔（细则-F11 螺栓样例）"""
    occ = gmsh.model.occ
    b = occ.addBox(-a / 2, -a / 2, z0, a, a, t)
    cs = [(3, occ.addCylinder(x, y, z0 - 1, 0, 0, t + 2, d_hole / 2)) for x, y in holes]
    return occ.cut([(3, b)], cs)[0]


def joint_housing(a, h, holes, d_tap, depth, d_bore):
    """关节壳体（方块 a × a × h，顶面在 z = h），顶面四个盲螺纹孔（按小径建圆柱孔）、中心通孔"""
    occ = gmsh.model.occ
    b = occ.addBox(-a / 2, -a / 2, 0, a, a, h)
    cs = [(3, occ.addCylinder(x, y, h - depth, 0, 0, depth + 1, d_tap / 2)) for x, y in holes]
    cs.append((3, occ.addCylinder(0, 0, -1, 0, 0, h + 2, d_bore / 2)))
    return occ.cut([(3, b)], cs)[0]


def rect_plate(a, b):
    return [(2, gmsh.model.occ.addRectangle(0, 0, 0, a, b))]


def l_sheet(a, b, h):
    """钣金 L：底板 z = 0（x 0…a，y 0…b），立板在 x = a 处向上 h"""
    occ = gmsh.model.occ
    p = [occ.addPoint(*x) for x in ((0, 0, 0), (a, 0, 0), (a, b, 0), (0, b, 0), (a, 0, h), (a, b, h))]
    ln = [occ.addLine(p[i], p[j]) for i, j in ((0, 1), (1, 2), (2, 3), (3, 0), (1, 4), (4, 5), (5, 2))]
    s1 = occ.addPlaneSurface([occ.addCurveLoop([ln[0], ln[1], ln[2], ln[3]])])
    s2 = occ.addPlaneSurface([occ.addCurveLoop([ln[4], ln[5], ln[6], -ln[1]])])
    return occ.fragment([(2, s1)], [(2, s2)])[0]


def u_sheet(a, b, h):
    """钣金槽：底 z = 0（x 0…a），两侧 x = 0、x = a 处向上 h，沿 y 长 b"""
    occ = gmsh.model.occ
    p = [occ.addPoint(*x) for x in ((0, 0, 0), (a, 0, 0), (a, b, 0), (0, b, 0), (0, 0, h), (0, b, h), (a, 0, h), (a, b, h))]
    ln = {k: occ.addLine(p[i], p[j]) for k, (i, j) in {"b0": (0, 1), "b1": (1, 2), "b2": (2, 3), "b3": (3, 0),
                                                          "l0": (0, 4), "l1": (4, 5), "l2": (5, 3),
                                                          "r0": (1, 6), "r1": (6, 7), "r2": (7, 2)}.items()}
    s = [occ.addPlaneSurface([occ.addCurveLoop([ln["b0"], ln["b1"], ln["b2"], ln["b3"]])]),
         occ.addPlaneSurface([occ.addCurveLoop([ln["l0"], ln["l1"], ln["l2"], ln["b3"]])]),
         occ.addPlaneSurface([occ.addCurveLoop([ln["r0"], ln["r1"], ln["r2"], -ln["b1"]])])]
    return occ.fragment([(2, s[0])], [(2, s[1]), (2, s[2])])[0]


def polyline(points, chains):
    """梁：points 是节点坐标，chains 是按序连线的节点下标列表"""
    occ = gmsh.model.occ
    p = [occ.addPoint(*x) for x in points]
    lines = [(1, occ.addLine(p[c[i]], p[c[i + 1]])) for c in chains for i in range(len(c) - 1)]
    return occ.fragment(lines[:1], lines[1:])[0] if len(lines) > 1 else lines


PARTS = {
    "SH-30": lambda: stepped_shaft([(20, 30), (25, 60), (20, 30)]),
    "SH-BRG": lambda: stepped_shaft([(30, 25), (40, 80), (30, 25), (24, 40)]),
    "SH-HOLLOW": lambda: stepped_shaft([(60, 120)], bore=30),
    "SH-GEAR": lambda: stepped_shaft([(35, 20), (45, 50), (35, 20), (28, 45)]),
    "SH-PIN": lambda: stepped_shaft([(16, 80)]),
    "SH-SPLINE": lambda: stepped_shaft([(50, 15), (40, 40), (38.5, 30)], bore=16),
    "BLK-HOLE": lambda: block_with_hole(100, 60, 20, 20, 70, 30),
    "BLK-COL": lambda: block_with_hole(40, 40, 120, 10, 20, 20),
    "FLG-120": lambda: flange(120, 15, 60, 30, 40),
    "FLG-80": lambda: flange(80, 10, 45, 20, 25),
    "ANG-80": lambda: angle_block(80, 50, 10, 70),
    "PB-40": lambda: pillow(120, 40, 70, 40, 40),
    "PL-300": lambda: rect_plate(300, 200),
    "PL-STRIP": lambda: rect_plate(250, 40),
    "PL-SQ": lambda: rect_plate(500, 500),
    "SHT-L2": lambda: l_sheet(120, 80, 50),
    "SHT-U": lambda: u_sheet(100, 300, 60),
    "BM-SS": lambda: polyline([(0, 0, 0), (1500, 0, 0), (3000, 0, 0)], [[0, 1, 2]]),
    "BM-CANT2": lambda: polyline([(0, 0, 0), (400, 0, 0), (800, 0, 0)], [[0, 1, 2]]),
    "BM-ROD": lambda: polyline([(0, 0, 0), (0, 0, 600)], [[0, 1]]),
    "FR-L": lambda: polyline([(0, 0, 0), (0, 0, 1200), (800, 0, 1200)], [[0, 1, 2]]),
    "FR-PORTAL2": lambda: polyline([(0, 0, 0), (0, 0, 1500), (1500, 0, 1500), (3000, 0, 1500), (3000, 0, 0)],
                                   [[0, 1, 2, 3, 4]]),
    "FR-TRI": lambda: polyline([(0, 0, 0), (1000, 0, 0), (500, 0, 800)], [[0, 1, 2, 0]]),
    "BM-STEP": lambda: polyline([(0, 0, 0), (300, 0, 0), (600, 0, 0), (900, 0, 0)], [[0, 1, 2, 3]]),
    # 细则-F11：螺栓连接的两件（端盖 + 壳体，4 × M8：通孔 Ø9、螺纹孔按小径 Ø6.8、深 16）
    "JT-CAP": lambda: joint_cap(80, 10, 40, [(-30, -30), (30, -30), (-30, 30), (30, 30)], 9),
    "JT-HSG": lambda: joint_housing(80, 40, [(-30, -30), (30, -30), (-30, 30), (30, 30)], 6.8, 16, 30),
}


def make(name: str) -> Path:
    gmsh.model.add(name)
    PARTS[name]()
    gmsh.model.occ.synchronize()
    out = OUT / f"{name}.step"
    gmsh.write(str(out))
    gmsh.model.remove()
    return out


def main(names: list[str]) -> None:
    OUT.mkdir(exist_ok=True)
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        for n in names or PARTS:
            print(make(n))
    finally:
        gmsh.finalize()


if __name__ == "__main__":
    main(sys.argv[1:])
