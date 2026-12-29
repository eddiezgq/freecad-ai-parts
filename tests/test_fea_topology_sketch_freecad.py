"""优化出来的截面放进 FreeCAD：草图完全约束、形状不动，改半径、改厚度零件跟着变，孔不动（细则-F22 PR 3，ADR-0362）"""

from __future__ import annotations

import math

import pytest

pytestmark = pytest.mark.freecad
FreeCAD = pytest.importorskip("FreeCAD")
pytest.importorskip("Sketcher")

from freecad_addon.fc import topo_sketch as K


def _chain(start, heading, parts):
    """从一点出发相切地走：parts 每段（长度, 曲率）"""
    x, y, th, out = *start, heading, []
    for n, k in parts:
        a = (x, y)
        if k == 0:
            x, y = x + n * math.cos(th), y + n * math.sin(th)
            out.append({"kind": "line", "start": list(a), "end": [x, y]})
            continue
        c = (x - math.sin(th) / k, y + math.cos(th) / k)
        th += n * k
        x, y = c[0] + math.sin(th) / k, c[1] - math.cos(th) / k
        out.append({"kind": "arc", "start": list(a), "end": [x, y], "center": list(c), "radius_mm": 1 / abs(k), "ccw": k > 0})
    return out


def _hole(x, y, r):
    return [{"kind": "circle", "center": [x, y], "radius_mm": r}]


def _plate():
    """圆角矩形 44×84，四个 R10 都标得出"""
    q = math.pi / 2 * 10
    ring = _chain((18, 8), 0.0, [(24, 0), (q, .1), (64, 0), (q, .1), (24, 0), (q, .1), (64, 0), (q, .1)])
    ring[-1]["end"] = ring[0]["start"]
    return [ring, _hole(30, 30, 8), _hole(30, 70, 8)]


def _arm():
    """一段接一段的圆弧（正反弯都有），两头通到板边"""
    side = _chain((20, 0), math.pi / 2 - .3, [(15, .02), (12, -.05), (20, .03), (9, -.08)])
    x, y = side[-1]["end"]
    back = [{**e, "start": [100 - e["start"][0], e["start"][1]], "end": [100 - e["end"][0], e["end"][1]], "center": [100 - e["center"][0], e["center"][1]], "ccw": not e["ccw"]} for e in side]
    return [[
        {"kind": "line", "start": [20, 0], "end": [80, 0]}, *back, {"kind": "line", "start": [100 - x, y], "end": [x, y]},
        *[{**e, "start": e["end"], "end": e["start"], "ccw": not e["ccw"]} for e in reversed(side)]], _hole(50, 15, 5)]


@pytest.fixture
def doc():
    d = FreeCAD.newDocument("TopoSketch")
    yield d
    FreeCAD.closeDocument(d.Name)


@pytest.mark.parametrize("rings", [_plate(), _arm()], ids=["圆角板", "圆弧连着圆弧"])
@pytest.mark.parametrize("axis", "xyz")
def test_fully_constrained_and_editable(doc, rings, axis):
    ax = "xyz".index(axis)
    body, told = K.build(doc, {"axis": axis, "at_mm": 5.0, "length_mm": 20.0, "rings": rings})
    sk, pad = doc.getObject("OptimizedSketch"), doc.getObject("OptimizedPad")
    assert told["dof"] == 0 and sk.solve() == 0 and told["moved_mm"] < 1e-6
    b = body.Shape.BoundBox
    lo, hi = ((b.XMin, b.XMax), (b.YMin, b.YMax), (b.ZMin, b.ZMax))[ax]
    assert (lo, hi) == (pytest.approx(5, abs=1e-6), pytest.approx(25, abs=1e-6))
    u = ((b.XMin, b.XMax), (b.YMin, b.YMax), (b.ZMin, b.ZMax))[(ax + 1) % 3]
    ends = [e["start"][0] for e in rings[0]]
    assert u[0] <= min(ends) + 1e-6 and u[1] >= max(ends) - 1e-6

    def holes():
        return sorted((round(f.Surface.Center[(ax + 1) % 3], 6), round(f.Surface.Center[(ax + 2) % 3], 6), round(f.Surface.Radius, 6))
                      for f in body.Shape.Faces if type(f.Surface).__name__ == "Cylinder" and len(f.Edges) == 3)
    v0, h0 = body.Shape.Volume, holes()
    assert len(h0) == len(rings) - 1
    radii = [c for c in sk.Constraints if c.Name.startswith("R")]
    assert len(radii) == sum(e["kind"] == "arc" for e in rings[0])
    for c in radii:                                                 # 每个半径都能单独改大 2 mm，再改回来
        r = c.Value
        sk.setDatum(c.Name, FreeCAD.Units.Quantity(f"{r + 2} mm"))
        doc.recompute()
        assert pad.isValid() and len(body.Shape.Solids) == 1 and abs(body.Shape.Volume - v0) > 1e-3 and holes() == h0
        sk.setDatum(c.Name, FreeCAD.Units.Quantity(f"{r} mm"))
        doc.recompute()
    assert body.Shape.Volume == pytest.approx(v0, rel=1e-9)
    pad.Length = 25.0
    doc.recompute()
    assert body.Shape.Volume == pytest.approx(v0 * 25 / 20, rel=1e-9) and holes() == h0


def test_plate_size_is_exact(doc):
    body, _ = K.build(doc, {"axis": "y", "at_mm": 0.0, "length_mm": 20.0, "rings": _plate()})
    assert body.Shape.Volume == pytest.approx(20 * (44 * 84 - (4 - math.pi) * 100 - 2 * math.pi * 64), rel=1e-9)


def test_broken_outline_is_refused(doc):
    """首尾没接上的轮廓：约束会把它拽到一起、形状就变了，不能算做成"""
    rings = _plate()
    rings[0][2]["end"] = [rings[0][2]["end"][0], rings[0][2]["end"][1] - 5]
    with pytest.raises(K.SketchError):
        K.build(doc, {"axis": "y", "at_mm": 0.0, "length_mm": 20.0, "rings": rings})
