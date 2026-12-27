"""带特征树的 L 形支架（细则-F17）：测试和界面验收共用。底板长 80、厚 a，竖板高 70、厚 b，宽 50，内圆角 r，竖板两个 φ9 孔。需要 FreeCAD。"""

from __future__ import annotations

import math

HOLE_R = 4.5


def volume(a, b, r, lx=80.0, lz=70.0, w=50.0):
    return (lx * a + (lz - a) * b + (1 - math.pi / 4) * r * r) * w - 2 * math.pi * HOLE_R ** 2 * b


def bracket(path, a=8.0, b=8.0, r=6.0, dress="Fillet"):
    """参数化 L 形支架存成 FCStd，关掉，返回路径。dress：Fillet / Chamfer / Outer（内圆角之外再给外侧两条边倒圆）"""
    import FreeCAD as App
    import Part
    import Sketcher

    V, C = App.Vector, Sketcher.Constraint
    doc = App.newDocument("bracket")
    body = doc.addObject("PartDesign::Body", "Body")

    def plane(n):
        return [(next(o for o in body.Origin.OriginFeatures if n in o.Name), "")]

    sk = body.newObject("Sketcher::SketchObject", "Profile")
    sk.AttachmentSupport, sk.MapMode = plane("XZ"), "FlatFace"
    P = [(0, 0), (80, 0), (80, a), (b, a), (b, 70), (0, 70)]
    for i in range(6):
        sk.addGeometry(Part.LineSegment(V(*P[i], 0), V(*P[(i + 1) % 6], 0)), False)
    for i in range(6):
        sk.addConstraint(C("Coincident", i, 2, (i + 1) % 6, 1))
        sk.addConstraint(C("Vertical" if i % 2 else "Horizontal", i))
    sk.addConstraint(C("Coincident", 0, 1, -1, 1))
    for g, v, n in ((0, 80.0, "lx"), (5, 70.0, "lz"), (1, a, "a"), (4, b, "b")):
        sk.renameConstraint(sk.addConstraint(C("Distance", g, v)), n)
    pad = body.newObject("PartDesign::Pad", "Pad")
    pad.Profile, pad.Length, pad.Midplane = sk, 50, True
    doc.recompute()

    def edge(sh, x, z):
        return next(f"Edge{i}" for i, e in enumerate(sh.Edges, 1)
                    if e.Length > 40 and abs(e.CenterOfMass.x - x) < 1e-6 and abs(e.CenterOfMass.z - z) < 1e-6
                    and abs(e.CenterOfMass.y) < 1e-6)

    kind = "Chamfer" if dress == "Chamfer" else "Fillet"
    f = body.newObject(f"PartDesign::{kind}", "Inner")
    f.Base = (pad, [edge(pad.Shape, b, a)] + ([edge(pad.Shape, 80, a), edge(pad.Shape, b, 70)] if dress == "Outer" else []))
    setattr(f, "Size" if kind == "Chamfer" else "Radius", r)
    doc.recompute()
    hs = body.newObject("Sketcher::SketchObject", "Holes")
    hs.AttachmentSupport, hs.MapMode = plane("YZ"), "FlatFace"
    for y in (-14, 14):
        hs.addGeometry(Part.Circle(V(y, 55, 0), V(0, 0, 1), HOLE_R), False)
    pk = body.newObject("PartDesign::Pocket", "Drill")
    pk.Profile, pk.Type, pk.Midplane = hs, 1, True
    doc.recompute()
    assert all("Invalid" not in o.State for o in doc.Objects)
    doc.saveAs(str(path))
    App.closeDocument(doc.Name)
    return str(path)
