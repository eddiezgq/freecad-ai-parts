"""ADR-0271：清根对标补全——加厚找圆角、里外顺序、顺逆铣、只下坡/只上坡、参数面板"""

import itertools
import math

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import BALL, fillet_wall, heightfield


def vgroove():
    return np.array([[(-20, -20, 20), (0, -20, 0), (0, 20, 0)], [(-20, -20, 20), (0, 20, 0), (-20, 20, 20)],
                     [(0, -20, 0), (20, -20, 20), (20, 20, 20)], [(0, -20, 0), (20, 20, 20), (0, 20, 0)]], float)


def _x_med(P):
    return float(np.median(P[np.abs(P[:, 1]) < 15][:, 0]))


def test_overthickness_finds_big_fillet():
    """R5 内圆角、R3 球头：不加厚找不到；加厚 2.5（假想 R5.5）时清根线在 x = 10 − 5.5 = 4.5；圆角从 x = 5 起，
    真刀在 x = 4.5 时球心离圆角轴 √(0.5² + 2²) > 5 − 3，碰不到圆角，刀尖落在底面 z = 0；加厚 4（假想 R7）时 x = 3，同样 z = 0"""
    M = F.Mesh(fillet_wall(5.0))
    c = F.Cutter.from_spec(BALL)
    assert F.pencil(M, c, (-10, -10), (20, 30), tol=0.01) == []
    L = F.pencil(M, c, (-10, -10), (20, 30), tol=0.01, overthickness=2.5)
    assert len(L) == 1
    mid = L[0][(L[0][:, 1] > -5) & (L[0][:, 1] < 25)]
    assert np.abs(mid[:, 0] - 4.5).max() <= 0.012
    assert math.hypot(0.5, 2.0) > 5 - 3 and np.abs(mid[:, 2]).max() < 1e-9
    assert F.check(M, c, L, 0.01) == []
    L7 = F.pencil(M, c, (-10, -10), (20, 30), tol=0.01, overthickness=4.0)
    mid7 = L7[0][(L7[0][:, 1] > -5) & (L7[0][:, 1] < 25)]
    assert len(L7) == 1 and np.abs(mid7[:, 0] - 3.0).max() <= 0.012


def test_order_inside_out_and_outside_in():
    M = F.Mesh(vgroove())
    c = F.Cutter.from_spec(BALL)
    kw = {"tol": 0.01, "n_offsets": 2, "stepover": 0.5}
    io = F.pencil(M, c, (-20, -20), (20, 20), order="inside_out", **kw)
    oi = F.pencil(M, c, (-20, -20), (20, 20), order="outside_in", **kw)
    xs_io = [_x_med(P) for P in io]
    xs_oi = [_x_med(P) for P in oi]
    # 中线、+1、−1、+2、−2（+ = 中线走向的左侧）：只看到中线的距离
    assert [round(abs(x) / 0.5) for x in xs_io] == [0, 1, 1, 2, 2]
    assert [round(abs(x) / 0.5) for x in xs_oi] == [2, 2, 1, 1, 0]
    assert xs_io[1] == pytest.approx(-xs_io[2], abs=0.02) and xs_io[3] == pytest.approx(-xs_io[4], abs=0.02)


def _uncut_on_right(P, outward):
    """偏置刀路：没铣的一侧（从中线往外时 = 外侧）是不是在走刀方向右边"""
    sel = np.abs(P[:, 1]) < 15
    Q = P[sel]
    t = Q[-1, :2] - Q[0, :2]
    away = np.sign(np.median(Q[:, 0]))                  # 外侧 = 离 x = 0 更远的方向
    uncut = np.array([away if outward else -away, 0.0])
    right = np.array([t[1], -t[0]])
    return float(uncut @ right) > 0


@pytest.mark.parametrize("order", ["inside_out", "outside_in", "shortest"])
def test_climb_conventional(order):
    M = F.Mesh(vgroove())
    c = F.Cutter.from_spec(BALL)
    kw = {"tol": 0.01, "n_offsets": 2, "stepover": 0.5, "order": order}
    outward = order != "outside_in"
    cl = F.pencil(M, c, (-20, -20), (20, 20), direction="climb", **kw)
    cv = F.pencil(M, c, (-20, -20), (20, 20), direction="conventional", **kw)
    offs_cl = [P for P in cl if abs(_x_med(P)) > 0.25]
    offs_cv = [P for P in cv if abs(_x_med(P)) > 0.25]
    assert len(offs_cl) == len(offs_cv) == 4
    assert all(_uncut_on_right(P, outward) for P in offs_cl)
    assert not any(_uncut_on_right(P, outward) for P in offs_cv)


def test_both_starts_near_previous_end():
    M = F.Mesh(vgroove())
    c = F.Cutter.from_spec(BALL)
    seq = F.pencil(M, c, (-20, -20), (20, 20), tol=0.01, n_offsets=2, stepover=0.5, order="inside_out", direction="both")
    for a, b in itertools.pairwise(seq):
        assert np.hypot(*(b[0, :2] - a[-1, :2])) <= np.hypot(*(b[-1, :2] - a[-1, :2]))


def test_updown_split():
    """槽底起伏（z = |x| + 2 sin(y/5)）：只下坡每段 Z 不增、只上坡不减，总长不变"""
    M = F.Mesh(heightfield(lambda X, Y: np.abs(X) + 2 * np.sin(Y / 5), (-20, -20), (20, 20), 80))
    c = F.Cutter.from_spec(BALL)
    base = F.pencil(M, c, (-20, -20), (20, 20), tol=0.01)
    assert len(base) == 1
    zb = base[0][:, 2]
    turns = int((np.diff(np.sign(np.diff(zb[np.abs(np.diff(zb, append=zb[-1])) > 1e-6]))) != 0).sum())
    assert turns >= 2

    def length(P):
        return float(np.linalg.norm(np.diff(P, axis=0), axis=1).sum())

    for want, sgn in (("down", -1), ("up", 1)):
        seg = F.pencil(M, c, (-20, -20), (20, 20), tol=0.01, updown=want)
        assert len(seg) >= turns + 1
        for P in seg:
            assert (sgn * np.diff(P[:, 2]) >= -1e-6).all()
        assert sum(length(P) for P in seg) == pytest.approx(length(base[0]), rel=1e-9)


def test_default_unchanged():
    M = F.Mesh(vgroove())
    c = F.Cutter.from_spec(BALL)
    a = F.pencil(M, c, (-20, -20), (20, 20), tol=0.01, n_offsets=1, stepover=0.5)
    b = F.pencil(M, c, (-20, -20), (20, 20), tol=0.01, n_offsets=1, stepover=0.5, overthickness=0.0, order=None,
                 direction="any", updown="both")
    assert len(a) == len(b) and all(np.array_equal(p, q) for p, q in zip(a, b))


def test_bad_options():
    M = F.Mesh(vgroove())
    c = F.Cutter.from_spec(BALL)
    for kw in ({"order": "x"}, {"direction": "x"}, {"updown": "x"}, {"overthickness": -1}):
        with pytest.raises(ValueError):
            F.pencil(M, c, (-20, -20), (20, 20), **kw)


def test_pencil_spec_defaults_and_checks():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    assert CO.pencil_spec(SimpleNamespace(Label="清根")) == {}
    op = SimpleNamespace(Label="清根", PencilAngle=15.0, PencilOverthick=1.0, PencilOffsets=2, PencilOrder="inside_out",
                         PencilDir="climb", PencilUpDown="down")
    assert CO.pencil_spec(op) == {"bitangency_deg": 15.0, "pencil_overthick_mm": 1.0, "pencil_offsets": 2,
                                  "pencil_order": "inside_out", "pencil_dir": "climb", "pencil_updown": "down"}
    for k, v in (("PencilOrder", "x"), ("PencilDir", "x"), ("PencilUpDown", "x"), ("PencilOverthick", -1.0),
                 ("PencilOffsets", -1), ("PencilAngle", 0.0), ("PencilAngle", 90.0)):
        bad = SimpleNamespace(**{**vars(op), k: v})
        with pytest.raises(CO.CamObjError):
            CO.pencil_spec(bad)


@pytest.mark.freecad
def test_freecad_pencil_options_end_to_end():
    """平板上立一个方块，球头 Ø6 清根：缺省参数与不给这些参数时出的动作表完全相同；各选项都出得来（每道都过了逐点过切自查）；
    工序属性改了重算、复制工序带着走"""
    import json

    import FreeCAD as App
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO

    shape = Part.makeBox(60, 60, 5).fuse(Part.makeBox(20, 20, 10, App.Vector(20, 20, 5))).removeSplitter()
    bn = TL.get(TL.load(), "BN6")
    base = {"type": "pencil", "tool": bn, "number": 1, "rpm": 8000, "feed_mm_min": 2000, "plunge_mm_min": 600,
            "step_over_mm": 0.6, "tolerance_mm": 0.01}

    def run(**kw):
        prog, _ = cam_fc.program(shape, [{**base, **kw}])
        return prog["ops"][0]["moves"]

    m0 = run()
    assert any(m["t"] == "feed" for m in m0)
    assert m0 == run(bitangency_deg=20.0, pencil_offsets=0, pencil_overthick_mm=0.0, pencil_order="shortest", pencil_dir="any",
                     pencil_updown="both")
    for kw in ({"pencil_offsets": 2, "pencil_order": "inside_out", "pencil_dir": "climb"},
               {"pencil_offsets": 1, "pencil_order": "outside_in", "pencil_dir": "both", "pencil_updown": "down"},
               {"pencil_overthick_mm": 1.0, "bitangency_deg": 15.0}):
        assert any(m["t"] == "feed" for m in run(**kw)), kw

    doc = App.newDocument("pc0271")
    try:
        part = doc.addObject("Part::Feature", "Part")
        part.Shape = shape
        doc.recompute()
        job = CO.new_job(doc, part, "mill", machine="EX-VMC", post="fanuc")
        op = CO.add_op(CO.setups(job)[0], "pencil")
        op.StepOver = 0.1
        op.PencilOffsets, op.PencilOrder, op.PencilDir = 1, "inside_out", "climb"
        CO.regenerate(op)
        assert any(x["t"] == "feed" for x in json.loads(op.Moves))
        c2 = CO.copy_op(op)
        assert c2.PencilOffsets == 1 and c2.PencilOrder == "inside_out" and c2.PencilDir == "climb"
    finally:
        App.closeDocument(doc.Name)
