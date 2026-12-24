"""ADR-0307：长边两侧敞开、只有两头有墙的平面按两头墙距选刀；单条直边按链铣（wenquest-cad 平缝机卡点 65、66）"""

from __future__ import annotations

import pytest

from tests.test_cam_pocket_open_0277 import _run

pytestmark = pytest.mark.freecad

ONLY = {"pocket": True, "profile": False, "chamfer": False, "drill": False, "holes": False}


def _flat_shaft():
    """Ø10×60 的轴（轴线沿 X），中间铣一处平面：x 20 ~ 38、z = 4.5（宽 2√(5² − 4.5²) = 4.359）——同上轴 LS-101 的紧定螺钉平面"""
    import FreeCAD as App
    import Part

    V = App.Vector
    return Part.makeCylinder(5, 60, V(0, 0, 0), V(1, 0, 0)).cut(Part.makeBox(18, 20, 5, V(20, -10, 4.5)))


def _channel():
    """100×10×20 的条，横着开一道槽：x 30 ~ 60、深 6（槽宽 30 大于走向长度 10）"""
    import FreeCAD as App
    import Part

    return Part.makeBox(100, 10, 20).cut(Part.makeBox(30, 10, 6, App.Vector(30, 0, 14)))


def _lib():
    from analysis.cam import tools as TL

    return TL.load()


@pytest.mark.parametrize(("make", "w"), [(_flat_shaft, 18.0), (_channel, 30.0)])
def test_open_flat_is_slot_between_walls(make, w):
    from freecad_addon.fc import cam_doc, cam_fc

    sh = make()
    fl, = cam_fc.pocket_floors(sh, sh.BoundBox.ZMax)
    assert cam_doc.floor_kind(sh, fl) == {"kind": "slot", "width": pytest.approx(w, abs=1e-3)}
    p = cam_doc.mill_plan(sh, _lib(), "P", **ONLY)
    assert [c["title"] for c in p["card"]] == [f"铣槽 宽 {w:g}"] and not [n for n in p["notes"] if "没编程" in n], p["notes"]
    ends = [t["diameter_mm"] for t in _lib()["tools"] if t["kind"] == "flat_endmill"]
    assert p["ops"][0]["tool"]["diameter_mm"] == max(d for d in ends if d < w)


def test_step_and_one_wall_unchanged():
    """只有一头有墙（台阶）、三面有墙：还归型腔"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_doc, cam_fc

    V = App.Vector
    for cut in (Part.makeBox(30, 10, 6, V(70, 0, 14)), Part.makeBox(30, 6, 6, V(30, 0, 14))):
        sh = Part.makeBox(100, 10, 20).cut(cut)
        fl, = cam_fc.pocket_floors(sh, 20)
        assert cam_doc.floor_kind(sh, fl)["kind"] == "pocket"


@pytest.mark.parametrize(("make", "reg"), [(_flat_shaft, (20, 38, -2.18, 2.18, -0.5)), (_channel, (30, 60, 0, 10, -6.0))])
def test_open_flat_cleared_no_overcut(make, reg):
    """刀从敞开的长边出去：平面铣满（两头墙根也是直的），两头墙不过切"""
    from freecad_addon.fc import cam_fc

    sh = make()
    b = cam_fc.exact_bbox(sh)
    spec = {"type": "pocket", "tool": next(t for t in _lib()["tools"] if t["kind"] == "flat_endmill" and t["diameter_mm"] == 10),
            "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500, "step_down_mm": 3.0, "step_over_pct": 40}
    H, X, Y, left, _over = _run(sh, spec, (b.XMin, -5, b.XMax, 10), [reg])
    assert left == 0
    inside = (X > b.XMin) & (X < b.XMax) & (Y > b.YMin) & (Y < b.YMax)
    wall = inside & ((X < reg[0] - 0.2) | (X > reg[1] + 0.2))
    assert float(H[wall].min()) >= -1e-6


def _edge(shape, x, z):
    return next(f"Edge{i + 1}" for i, e in enumerate(shape.Edges)
                if type(e.Curve).__name__ in ("Line", "LineSegment") and abs(e.BoundBox.XMin - x) < 1e-6 and abs(e.BoundBox.XMax - x) < 1e-6
                and abs(e.BoundBox.ZMin - z) < 1e-6 and abs(e.BoundBox.ZMax - z) < 1e-6)


@pytest.mark.parametrize(("x", "xc"), [(20.0, 25.0), (38.0, 33.0)])
def test_single_straight_edge(x, xc):
    """平面一头的墙根线单独成链（Ø10 刀）：刀心离墙正好 5 mm，走 4.359 长；左边 / 右边各在一侧；原来报“刀太大”"""
    from freecad_addon.fc import cam_chain

    sh = _flat_shaft()
    e = _edge(sh, x, 4.5)
    c, = cam_chain.curves(sh, [e], "auto", 5.0, 5.0)
    assert not c["closed"] and c["z"] == pytest.approx(-0.5)
    assert [p[0] for p in c["pts"]] == pytest.approx([xc] * len(c["pts"]))
    assert abs(c["pts"][-1][1] - c["pts"][0][1]) == pytest.approx(4.3589, abs=1e-3)
    xs = sorted(cam_chain.curves(sh, [e], s, 5.0, 5.0)[0]["pts"][0][0] for s in ("left", "right"))
    assert xs == pytest.approx([x - 5, x + 5])
