"""优化出来的截面（直线、圆弧、整圆）→ FreeCAD 草图加拉伸，草图完全约束（细则-F22，ADR-0362）。

标注的办法：段与段相切；每段圆弧标半径；一圈里隔一段定一个圆心。这样改一个半径只动它和两边的邻居，
别处不动。约束一条条加：求解器说多余、矛盾，或自由度没有变少的，就不要。
"""

from __future__ import annotations

import math

FLAT = 1e-7                                                        # 横平竖直：两头差多少以内（mm）


class SketchError(ValueError):
    pass


def _tangent(e: dict, end: bool) -> tuple[float, float]:
    x, y = e["end"] if end else e["start"]
    if e["kind"] == "line":
        d = (e["end"][0] - e["start"][0], e["end"][1] - e["start"][1])
    else:
        s = 1 if e["ccw"] else -1
        d = (-(y - e["center"][1]) * s, (x - e["center"][0]) * s)
    n = math.hypot(*d)
    return d[0] / n, d[1] / n


def smooth_joint(a: dict, b: dict) -> bool:
    """a 的终点接 b 的起点：是不是相切"""
    p, q = _tangent(a, True), _tangent(b, False)
    return p[0] * q[0] + p[1] * q[1] > 1 - 1e-8


def order(ring: list[dict]) -> list[int]:
    """一圈里先定哪些圆弧的圆心：隔一段定一个，前后两段都没定过的才定；半径小的先挑（大弧的圆心在老远，标出来没法看）"""
    n, done = len(ring), set()
    for i in sorted((i for i, e in enumerate(ring) if e["kind"] == "arc"), key=lambda i: ring[i]["radius_mm"]):
        near = [(i + d) % n for d, a, b in ((-1, i - 1, i), (1, i, (i + 1) % n)) if n > 1 and smooth_joint(ring[a], ring[b])]
        if not any(k in done for k in near):
            done.add(i)
    return sorted(done)


class _Maker:
    def __init__(self, sk):
        import Sketcher

        self.sk, self.C, self.free = sk, Sketcher.Constraint, None
        self.names: dict[str, int] = {}

    def dof(self) -> int:
        ok = self.sk.solve()
        return ok if ok < 0 else self._dof()

    def _dof(self) -> int:
        return int(self.sk.DoF) if hasattr(self.sk, "DoF") else int(self.sk.getLastDoF())

    def add(self, *args, name: str | None = None) -> bool:
        """加一条；多余、矛盾或不减少自由度的撤掉"""
        i = self.sk.addConstraint(self.C(*args))
        now = self.dof()
        if now < 0 or now >= self.free:
            self.sk.delConstraint(i)
            self.sk.solve()
            return False
        self.free = now
        if name:
            self.names[name] = self.names.get(name, 0) + 1
            self.sk.renameConstraint(i, f"{name}{self.names[name]}")
        return True


def draw(sk, rings: list[list[dict]]) -> dict:
    """把各圈画进草图并约束好。返回 {dof, constraints, moved_mm}"""
    import FreeCAD
    import Part

    V = FreeCAD.Vector
    ids: list[list[int]] = []
    for ring in rings:
        one = []
        for e in ring:
            if e["kind"] == "line":
                g = Part.LineSegment(V(*e["start"], 0), V(*e["end"], 0))
            else:
                g = Part.Circle(V(*e["center"], 0), V(0, 0, 1), e["radius_mm"])
                if e["kind"] == "arc":
                    a, b = (math.atan2(e[k][1] - e["center"][1], e[k][0] - e["center"][0]) for k in (("start", "end") if e["ccw"] else ("end", "start")))
                    g = Part.ArcOfCircle(g, a, b if b > a else b + 2 * math.pi)
            one.append(sk.addGeometry(g, False))
        ids.append(one)
    m = _Maker(sk)
    m.free = m.dof()

    def first(e):
        return 2 if e["kind"] == "arc" and not e["ccw"] else 1

    def place(i, pos, p, tag, axes="xy"):
        for k in axes:
            v = p["xy".index(k)]
            if abs(v) < FLAT:                                       # 正好在轴上
                m.add("PointOnObject", i, pos, -2 if k == "x" else -1)
            else:
                m.add("DistanceX" if k == "x" else "DistanceY", -1, 1, i, pos, v, name=f"{tag}{k.upper()}")
    for ring, one in zip(rings, ids):
        if ring[0]["kind"] == "circle":
            place(one[0], 3, ring[0]["center"], "Hole")
            m.add("Diameter", one[0], 2 * ring[0]["radius_mm"], name="HoleD")
            continue
        n = len(ring)
        for i, e in enumerate(ring):                                # 首尾相接，能相切的相切
            j = (i + 1) % n
            f = ring[j]
            both = e["kind"] == "line" and f["kind"] == "line"
            m.add("Tangent" if smooth_joint(e, f) and not both else "Coincident", one[i], 3 - first(e), one[j], first(f))
        for i, e in enumerate(ring):                                # 横平竖直的边：原零件的边框
            if e["kind"] != "line":
                continue
            for k, kind in ((1, "Horizontal"), (0, "Vertical")):
                if abs(e["start"][k] - e["end"][k]) < FLAT and m.add(kind, one[i]):
                    place(one[i], 1, e["start"], "Edge", "xy"[k])
        for i, e in enumerate(ring):
            if e["kind"] == "arc":
                m.add("Radius", one[i], e["radius_mm"], name="R")
        for i in order(ring):
            place(one[i], 3, ring[i]["center"], "C")
        for i, e in enumerate(ring):                                # 通到边框上的端点
            if not smooth_joint(ring[i - 1], e):
                place(one[i], first(e), e["start"], "P")
        for i, e in enumerate(ring):                                # 还没定死的：其余圆心、端点
            if m.free and e["kind"] == "arc":
                place(one[i], 3, e["center"], "C")
        for i, e in enumerate(ring):
            if m.free:
                place(one[i], first(e), e["start"], "P")
    moved = 0.0
    for ring, one in zip(rings, ids):
        for e, i in zip(ring, one):
            pairs = [(3, e["center"])] if e["kind"] == "circle" else [(first(e), e["start"]), (3 - first(e), e["end"])]
            for pos, q in pairs:
                p = sk.getPoint(i, pos)
                moved = max(moved, math.hypot(p.x - q[0], p.y - q[1]))
    return {"dof": m.free, "constraints": sk.ConstraintCount, "moved_mm": moved}


def build(doc, sketch: dict, name: str = "Optimized"):
    """草图加拉伸放进 doc，返回（实体对象 Body, 说明）。没有完全约束、约束后形状动了、体积不对都算没做成"""
    import FreeCAD

    ax = "xyz".index(sketch["axis"])
    unit = [FreeCAD.Vector(*(1.0 if k == i else 0.0 for k in range(3))) for i in range(3)]
    at = unit[ax] * sketch["at_mm"]
    body = doc.addObject("PartDesign::Body", name)
    sk = body.newObject("Sketcher::SketchObject", name + "Sketch")
    sk.Placement = FreeCAD.Placement(at, FreeCAD.Rotation(unit[(ax + 1) % 3], unit[(ax + 2) % 3], unit[ax], "ZXY"))
    told = draw(sk, sketch["rings"])
    if told["dof"]:
        raise SketchError(f"草图还差 {told['dof']} 个尺寸没有定死")
    if told["moved_mm"] > 1e-3:
        raise SketchError(f"加上约束后草图动了 {told['moved_mm']:.3f} mm")
    pad = body.newObject("PartDesign::Pad", name + "Pad")
    pad.Profile = sk
    pad.Length = sketch["length_mm"]
    if hasattr(sk, "ViewObject") and sk.ViewObject is not None:
        sk.ViewObject.Visibility = False
    doc.recompute()
    if not pad.Shape.isValid() or len(pad.Shape.Solids) != 1:
        raise SketchError("草图拉伸不出一个完整的实体")
    return body, told
