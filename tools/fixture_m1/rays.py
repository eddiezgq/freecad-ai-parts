"""直线和零件求交、点在不在零件里（ADR-0260 S40）。求交和几何库原来的一样；判里外只在离表面不到 1e-4 mm 的点上可能不同（几何库算“在面上”）。先按每个面的外框筛掉碰不到的面：面有几百个时快几倍到几十倍。
平面上有很多整圆孔的（刹车盘），孔用距离判，不让几何库一个个圈去查（S42）"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

TOL = 1e-4                                      # 求交和判里外的容差，同原来
SKEW = ((0.4871, 0.3217, 0.8119), (-0.2963, 0.8417, 0.4513))      # 判里外用的斜线方向：不和常见的面、棱平行
MANY = 16                                       # 平面的边多到几条，才自己判
JOIN = 1e-3                                     # 前后两条边的头尾离这么近算接上
EDGE = 1e-2                                     # 交点离孔边这么近，还交给几何库判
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
        self.faces, self.plain, box = [], [], []
        for f in X._items(shape, TopAbs_FACE):
            f, b = TopoDS.Face_s(f), Bnd_Box()
            BRepBndLib.Add_s(f, b, False)
            self.faces.append(IntCurvesFace_Intersector(f, TOL))
            self.plain.append(_plain(f))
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
            if (q := self.plain[i]) is not None and (w := q.hit(p, d)) is not None:
                out += [w[0]] if w[1] and t0 <= w[0] <= t1 else []
                continue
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


class Plain:
    """边很多的平面（刹车盘：240 个圆孔、60 段花边）：圆孔按距离判，别的边界按密密的折线判；离边界太近的不判，交给几何库"""

    def __init__(self, o, n, c, r, loops, slack: float):
        self.o, self.n, self.c, self.r, self.slack = np.array(o), np.array(n), np.array(c).reshape(-1, 3), np.array(r), slack
        u = np.cross(self.n, (1.0, 0.0, 0.0) if abs(self.n[0]) < 0.9 else (0.0, 1.0, 0.0))
        self.u = u / np.linalg.norm(u)
        self.v = np.cross(self.n, self.u)
        q = [np.c_[(x - self.o) @ self.u, (x - self.o) @ self.v] for x in map(np.array, loops)]
        self.a, self.b = np.concatenate(q), np.concatenate([np.roll(x, -1, axis=0) for x in q])

    def hit(self, p, d) -> tuple[float, bool] | None:
        """(直线在哪碰到这个平面, 是不是落在面里)；说不准返回 None"""
        s = float(self.n @ d)
        if abs(s) < 1e-3:
            return None
        t = float(self.n @ (self.o - p)) / s
        x = np.asarray(p) + t * np.asarray(d)
        if len(self.r):
            g = float(np.min(np.linalg.norm(self.c - x, axis=1) - self.r))
            if abs(g) <= EDGE:
                return None
            if g < 0:
                return t, False
        y = np.array([(x - self.o) @ self.u, (x - self.o) @ self.v])
        e = self.b - self.a
        k = np.clip(((y - self.a) * e).sum(axis=1) / np.maximum((e * e).sum(axis=1), 1e-30), 0.0, 1.0)
        if float(np.min(np.linalg.norm(self.a + k[:, None] * e - y, axis=1))) <= self.slack:
            return None
        up = (self.a[:, 1] > y[1]) != (self.b[:, 1] > y[1])
        cross = self.a[up, 0] + (y[1] - self.a[up, 1]) * e[up, 0] / e[up, 1]
        return t, bool(np.count_nonzero(cross > y[0]) % 2)


def _plain(face) -> Plain | None:
    """边不少于 MANY 条的平面才值得自己判；别的面 None"""
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line, GeomAbs_Plane
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_WIRE
    from OCP.TopoDS import TopoDS

    from tools.fixture_m1 import extract_part_occ as X
    s = BRepAdaptor_Surface(face)
    if s.GetType() != GeomAbs_Plane or len(X._items(face, TopAbs_EDGE)) < MANY:
        return None
    c, r, loops, bow, outer = [], [], [], 0.0, BRepTools.OuterWire_s(face)

    def at(e, t):
        q = e.Value(t)
        return q.X(), q.Y(), q.Z()
    for w in X._items(face, TopAbs_WIRE):
        x, es = BRepTools_WireExplorer(TopoDS.Wire_s(w), face), []
        while x.More():
            es.append(BRepAdaptor_Curve(x.Current()))
            x.Next()
        if not es or len(es) != len(X._items(w, TopAbs_EDGE)):
            return None                                         # 边没走全：不自己判
        cs = [e.Circle() for e in es] if all(e.GetType() == GeomAbs_Circle for e in es) else []
        o = [(q.Location().X(), q.Location().Y(), q.Location().Z()) for q in cs]
        if cs and all(math.dist(q, o[0]) < 1e-6 and abs(y.Radius() - cs[0].Radius()) < 1e-6 for q, y in zip(o, cs, strict=True)) and abs(sum(abs(e.LastParameter() - e.FirstParameter()) for e in es) - 2 * math.pi) < 1e-6 and not TopoDS.Wire_s(w).IsSame(outer):
            c.append(o[0])
            r.append(cs[0].Radius())
            continue
        pts: list = []
        for e in es:                                            # 一条接一条；方向看哪头接得上
            a, b, n = e.FirstParameter(), e.LastParameter(), 1 if e.GetType() == GeomAbs_Line else 64
            q = [at(e, a + (b - a) * k / n) for k in range(n + 1)]
            if n > 1:                                           # 折线离真边多远：每段中点的偏差
                bow = max(bow, *(math.dist(at(e, a + (b - a) * (k + 0.5) / n), [(y + z) / 2 for y, z in zip(q[k], q[k + 1], strict=True)]) for k in range(n)))
            if pts and min(math.dist(pts[-1], q[0]), math.dist(pts[-1], q[-1])) > JOIN and e is es[1]:
                pts.reverse()                                   # 第一条的方向猜反了
            if pts and math.dist(pts[-1], q[0]) > math.dist(pts[-1], q[-1]):
                q.reverse()
            if pts and math.dist(pts[-1], q[0]) > JOIN:
                return None                                     # 前后接不上：不自己判
            pts += q[1:] if pts else q
        if math.dist(pts[0], pts[-1]) > JOIN:
            return None
        loops.append(pts[:-1])
    pl = s.Plane()
    o, n = pl.Location(), pl.Axis().Direction()
    return Plain((o.X(), o.Y(), o.Z()), (n.X(), n.Y(), n.Z()), c, r, loops, max(0.02, 3 * bow))
