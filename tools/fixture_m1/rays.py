"""直线和零件求交、点在不在零件里（ADR-0260 S40）。求交和几何库原来的一样；判里外只在离表面不到 1e-4 mm 的点上可能不同（几何库算“在面上”）。先按每个面的外框筛掉碰不到的面：面有几百个时快几倍到几十倍"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

TOL = 1e-4                                      # 求交和判里外的容差，同原来
SKEW = ((0.4871, 0.3217, 0.8119), (-0.2963, 0.8417, 0.4513))      # 判里外用的斜线方向：不和常见的面、棱平行
NEAR = 2e-3                                     # 交点离这个点这么近，就不数了，交给几何库判


class Rays:
    def __init__(self, shape):
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        from OCP.BRepClass3d import BRepClass3d_SolidClassifier
        from OCP.IntCurvesFace import IntCurvesFace_Intersector
        from OCP.TopAbs import TopAbs_FACE
        from OCP.TopoDS import TopoDS

        from tools.fixture_m1 import extract_part_occ as X
        self.faces, box = [], []
        for f in X._items(shape, TopAbs_FACE):
            f, b = TopoDS.Face_s(f), Bnd_Box()
            BRepBndLib.Add_s(f, b, False)
            self.faces.append(IntCurvesFace_Intersector(f, TOL))
            box.append(b.Get())
        b = np.array(box)
        self.lo, self.hi = b[:, :3] - 1e-3, b[:, 3:] + 1e-3
        self.at, self.asked = BRepClass3d_SolidClassifier(shape), 0
        self.skew = [tuple(x / math.hypot(*s) for x in s) for s in SKEW]

    def line(self, p: Sequence[float], d: Sequence[float], t0: float, t1: float) -> list[float]:
        """过 p 沿 d（单位长）的直线，参数 t0–t1 之间碰到零件表面的几处，从小到大；正好穿过棱的，同一个点会报两次"""
        from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
        near, far = np.full(len(self.faces), t0), np.full(len(self.faces), t1)
        for k in range(3):
            if abs(d[k]) < 1e-12:
                far = np.where((self.lo[:, k] <= p[k]) & (p[k] <= self.hi[:, k]), far, -np.inf)
                continue
            a, b = (self.lo[:, k] - p[k]) / d[k], (self.hi[:, k] - p[k]) / d[k]
            near, far = np.maximum(near, np.minimum(a, b)), np.minimum(far, np.maximum(a, b))
        ln, out = gp_Lin(gp_Pnt(*map(float, p)), gp_Dir(*map(float, d))), []
        for i in np.nonzero(near <= far)[0]:
            f = self.faces[i]
            f.Perform(ln, t0, t1)
            if f.IsDone():
                out += [f.WParameter(k) for k in range(1, f.NbPnt() + 1)]
        return sorted(out)

    def inside(self, p: Sequence[float]) -> bool:
        """p 在不在零件里。斜线往前、往后各穿过几次面：两头都是单数在里面，都是双数在外面；对不上就换一条线；离表面太近，或两条线都对不上，交给几何库判"""
        for d in self.skew:
            t = self.line(p, d, -1e5, 1e5)
            if min((abs(w) for w in t), default=1.0) <= NEAR:
                break
            if len(t) % 2 == 0:
                return sum(w > 0 for w in t) % 2 == 1
        from OCP.gp import gp_Pnt
        from OCP.TopAbs import TopAbs_IN
        self.asked += 1
        self.at.Perform(gp_Pnt(*map(float, p)), TOL)
        return self.at.State() == TopAbs_IN
