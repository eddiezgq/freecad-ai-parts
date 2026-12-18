"""ADR-0270 等残高对标补全：里外顺序、顺逆铣、限圈数、坡度范围、偏置倒圆、交汇处补刀、参数面板（对标清单 B6）"""

import math

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import BALL, hemisphere

PLATE = np.array([[(-30, -30, 0), (30, -30, 0), (30, 30, 0)], [(-30, -30, 0), (30, 30, 0), (-30, 30, 0)]], float)
LO, HI = (-10.0, -10.0), (10.0, 10.0)


@pytest.fixture(scope="module")
def plate():
    return F.Mesh(PLATE), F.Cutter.from_spec(BALL)


def _sq(M, c, **kw):
    return F.scallop(M, c, LO, HI, tol=0.01, stepover=1.0, floor=0.0, **kw)


def _area(P):
    return F._ring_area(P[:-1])


def _max_curv(P):
    """折线上最大曲率（转角 / 两段平均长度）"""
    d = np.diff(P[:-1, :2], axis=0)
    d = d[np.hypot(*d.T) > 1e-6]
    L = np.hypot(*d.T)
    a = np.arctan2(d[:, 1], d[:, 0])
    t = np.abs((np.diff(a) + np.pi) % (2 * np.pi) - np.pi)
    return float((t / (0.5 * (L[1:] + L[:-1]))).max())


def test_order_and_direction(plate):
    """平顶上的方形区域：从里往外 = 从外往里整组倒序；顺铣（从外往里）每圈顺时针，逆铣逆时针，往复交替；从里往外时顺铣逆时针"""
    M, c = plate
    a = _sq(M, c)
    b = _sq(M, c, order="inside_out")
    assert len(a["paths"]) >= 8 and len(b["paths"]) == len(a["paths"])
    for P, Q in zip(a["paths"], b["paths"][::-1]):
        assert np.array_equal(P, Q)
    assert b["level"] == a["level"][::-1]
    cl = _sq(M, c, direction="climb")
    assert all(_area(P) < 0 for P in cl["paths"])
    cv = _sq(M, c, direction="conventional")
    assert all(_area(P) > 0 for P in cv["paths"])
    bo = _sq(M, c, direction="both")
    assert [(_area(P) < 0) for P in bo["paths"]] == [k % 2 == 0 for k in range(len(bo["paths"]))]
    io = _sq(M, c, order="inside_out", direction="climb")
    assert all(_area(P) > 0 for P in io["paths"])
    sh = _sq(M, c, order="shortest")
    assert len(sh["paths"]) == len(a["paths"]) and sorted(sh["level"]) == sorted(a["level"])


def test_limit_levels(plate):
    """限 3 圈：只出前 3 层，与不限时的前 3 层完全相同"""
    M, c = plate
    a = _sq(M, c)
    b = _sq(M, c, max_levels=3)
    assert set(b["level"]) == {0, 1, 2}
    keep = [P for P, k in zip(a["paths"], a["level"]) if k < 3]
    assert len(keep) == len(b["paths"])
    for P, Q in zip(keep, b["paths"]):
        assert np.array_equal(P, Q)


def test_slope_range_on_hemisphere():
    """半球只铣坡度 0–30°：接触点坡度都在 30° + 网格误差以内；30–90° 时接触点都不小于 30° − 网格误差"""
    M = F.Mesh(hemisphere(20, 120, 40))
    c = F.Cutter.from_spec(BALL)
    for lo_, hi_, ok in ((0.0, 30.0, lambda s: s <= 30 + 3), (30.0, 90.0, lambda s: s >= 30 - 3)):
        r = F.scallop(M, c, (-24, -24), (24, 24), tol=0.02, stepover=1.5, floor=0.0, slope_from=lo_, slope_to=hi_)
        assert r["paths"]
        P = np.vstack(r["paths"])
        d = F.drop(M, c, P[:, :2])
        s = F.slope_deg(d["normal"])[d["kind"] > 0]
        assert len(s) > 100 and ok(s).all(), (lo_, hi_, s.min(), s.max())


def test_junction_cusp(plate):
    """方形区域的交汇处（中心）：不补刀时有结点离刀路超过 0.6 个行距；补刀后第一圈以里所有结点离刀路不超过 0.5 个行距 + 网格步长"""
    M, c = plate
    so = 1.0
    for junction, bound in ((False, None), (True, 0.5 * so)):
        r = _sq(M, c, junction=junction)
        g = r["grid"]
        N = g.nodes()
        inside = (np.abs(N[:, 0]) <= 10 - so) & (np.abs(N[:, 1]) <= 10 - so)
        P = np.vstack([np.column_stack([Q[:, :2], np.zeros(len(Q))]) for Q in r["paths"]])
        segs = [(Q[:-1, :2], Q[1:, :2]) for Q in r["paths"]]
        sa = np.vstack([np.column_stack([a, np.zeros(len(a))]) for a, _ in segs])
        sb = np.vstack([np.column_stack([b, np.zeros(len(b))]) for _, b in segs])
        Nq = np.column_stack([N[inside], np.zeros(inside.sum())])
        d = F._dist3(Nq, sa, sb, 5.0)
        assert len(P)
        if bound is None:
            assert d.max() > 0.6 * so
        else:
            assert d.max() <= bound + g.h, d.max()


def test_smooth_offsets(plate):
    """偏置倒圆 0.3 mm：每点离未倒圆的圈不超过 0.3 mm + 公差；方形区域的直角圈变圆（离方角更远、最大曲率减半以上）；过切自查通过"""
    M, c = plate
    a = _sq(M, c)
    b = _sq(M, c, smooth=0.3)
    assert len(a["paths"]) == len(b["paths"])
    for P, Q in zip(a["paths"], b["paths"]):
        d = F._dist3(np.column_stack([Q[:, :2], np.zeros(len(Q))]), np.column_stack([P[:-1, :2], np.zeros(len(P) - 1)]),
                     np.column_stack([P[1:, :2], np.zeros(len(P) - 1)]), 2.0)
        assert d.max() <= 0.3 + 0.02
    outer_a, outer_b = a["paths"][0], b["paths"][0]
    corner = lambda P: np.hypot(P[:, 0] + 9, P[:, 1] + 9).min()      # 第一圈是离边 1 mm 的方圈，角在 (−9, −9)
    assert corner(outer_b) >= corner(outer_a) + 0.2
    assert _max_curv(outer_b) < 0.5 * _max_curv(outer_a)
    assert F.check(M, c, b["paths"], 0.01, floor=0.0) == []


def test_smooth_ring_basics():
    """光顺：位移不超过给定距离、闭环仍闭、圆不变形（圆上拉普拉斯只往里缩一点）"""
    sq = np.array([(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)], float)
    Q = F.smooth_ring(sq, 0.5)
    assert np.allclose(Q[0], Q[-1])
    ang = np.linspace(0, 2 * np.pi, 200)
    circ = np.column_stack([10 * np.cos(ang), 10 * np.sin(ang)])
    C = F.smooth_ring(circ, 0.05)
    assert np.abs(np.hypot(*C.T) - 10).max() <= 0.05 + 1e-9
    assert np.array_equal(F.smooth_ring(sq, 0.0), sq)


def test_bad_options(plate):
    M, c = plate
    for kw in ({"order": "x"}, {"direction": "x"}, {"slope_from": 40, "slope_to": 30}, {"max_levels": -1}, {"smooth": -1}):
        with pytest.raises(ValueError):
            _sq(M, c, **kw)


def test_default_unchanged(plate):
    """缺省参数 = 原来：不给新参数与显式给缺省值完全相同"""
    M, c = plate
    a = _sq(M, c)
    b = _sq(M, c, order="outside_in", direction="any", max_levels=0, slope_from=0.0, slope_to=90.0, smooth=0.0, junction=False)
    assert len(a["paths"]) == len(b["paths"]) and all(np.array_equal(P, Q) for P, Q in zip(a["paths"], b["paths"]))


def test_scallop_spec_defaults_and_checks():
    """工序属性 → spec：旧文档（没有这些属性）取缺省 = 原来的做法；选项写错报错；陡缓分区缓区等残高时带上倒圆、补刀"""
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    old = CO.scallop_spec(SimpleNamespace(Label="等残高"))
    assert old == {"scallop_order": "outside_in", "scallop_dir": "any", "scallop_passes": 0, "slope_from_deg": 0.0, "slope_to_deg": 90.0}
    op = SimpleNamespace(Label="等残高", ScallopOrder="inside_out", ScallopDir="climb", ScallopPasses=3, SlopeFrom=10.0, SlopeTo=60.0,
                         SmoothDist=0.2, ScallopJunction=True)
    sp = CO.scallop_spec(op)
    assert sp == {"scallop_order": "inside_out", "scallop_dir": "climb", "scallop_passes": 3, "slope_from_deg": 10.0, "slope_to_deg": 60.0,
                  "smooth_mm": 0.2, "junction": True}
    for bad in ({"ScallopOrder": "x"}, {"ScallopDir": "x"}, {"ScallopPasses": -1}, {"SlopeFrom": 70.0}, {"SmoothDist": -0.1}):
        with pytest.raises(CO.CamObjError):
            CO.scallop_spec(SimpleNamespace(**{**vars(op), **bad}))
    ss = CO.steep_shallow_spec(SimpleNamespace(Label="陡缓分区", ShallowType="scallop", SmoothDist=0.2, ScallopJunction=True))
    assert ss["smooth_mm"] == 0.2 and ss["junction"]
    assert "smooth_mm" not in CO.steep_shallow_spec(SimpleNamespace(Label="陡缓分区", SmoothDist=0.2))


@pytest.mark.freecad
def test_freecad_scallop_options_end_to_end():
    """平板上一个 60° 锥台，球头 Ø6 等残高：缺省参数与不给这些参数时出的动作表完全相同；各选项都出得来（每道都过了逐点过切自查）；
    工序属性改了重算、复制工序带着走"""
    import json

    import FreeCAD as App
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO

    h = 12.0
    r0 = 20.0
    r1 = r0 - h / math.tan(math.radians(60))
    shape = Part.makeBox(80, 80, 5).fuse(Part.makeCone(r0, r1, h, App.Vector(40, 40, 5))).removeSplitter()
    bn = TL.get(TL.load(), "BN6")
    base = {"type": "scallop", "tool": bn, "number": 1, "rpm": 8000, "feed_mm_min": 2000, "plunge_mm_min": 600,
            "step_over_mm": 2.0, "tolerance_mm": 0.01}

    def run(**kw):
        prog, _ = cam_fc.program(shape, [{**base, **kw}])
        return prog["ops"][0]["moves"]

    m0 = run()
    assert m0 == run(scallop_order="outside_in", scallop_dir="any", scallop_passes=0, slope_from_deg=0.0, slope_to_deg=90.0)
    for kw in ({"scallop_order": "inside_out", "scallop_dir": "climb"}, {"scallop_order": "shortest", "scallop_dir": "both"},
               {"scallop_passes": 3}, {"slope_from_deg": 30.0}, {"smooth_mm": 0.3, "junction": True}):
        assert any(m["t"] == "feed" for m in run(**kw)), kw

    doc = App.newDocument("sc0270")
    try:
        part = doc.addObject("Part::Feature", "Part")
        part.Shape = shape
        doc.recompute()
        job = CO.new_job(doc, part, "mill", machine="EX-VMC", post="fanuc")
        op = CO.add_op(CO.setups(job)[0], "scallop")
        op.StepOver = 2.0 / 6
        op.ScallopPasses, op.ScallopDir, op.SmoothDist = 3, "climb", 0.2
        CO.regenerate(op)
        assert any(x["t"] == "feed" for x in json.loads(op.Moves))
        c2 = CO.copy_op(op)
        assert c2.ScallopPasses == 3 and c2.ScallopDir == "climb" and c2.SmoothDist == 0.2
    finally:
        App.closeDocument(doc.Name)
