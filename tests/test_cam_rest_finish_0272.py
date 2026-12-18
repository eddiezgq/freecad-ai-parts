"""ADR-0272：三维残料精加工对标补全——指定参考刀、检测下限、顺角 / 横角"""

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import box

REF = F.Cutter.from_spec({"kind": "ballend", "d": 6})
CUR = F.Cutter.from_spec({"kind": "ballend", "d": 2})
SO = 0.4


@pytest.fixture(scope="module")
def block():
    """平板上立 10×20×10 方块（x 10–20、y 0–20）"""
    T = np.array([[(-10, -10, 0), (30, -10, 0), (30, 30, 0)], [(-10, -10, 0), (30, 30, 0), (-10, 30, 0)]] + box(10, 20, 0, 20, 0, 10), float)
    return F.Mesh(T)


def _run(M, pattern, **kw):
    return F.rest_finish(M, REF, CUR, (-10, -10), (30, 30), tol=0.01, floor=0.0, pattern=pattern, stepover=SO, **kw)


def _left_wall(Q):
    return (Q[:, 0] < 10) & (Q[:, 1] > 4) & (Q[:, 1] < 16)


def test_along_constant_distance(block):
    """顺角：左墙（x = 10）直边旁每条刀路离墙距离不变，各条距离 = 3 − k × 0.4，落在 [R本, R参]"""
    r = _run(block, "along")
    ds = []
    for Q in r["paths"]:
        sel = _left_wall(Q)
        if sel.sum() > 3:
            d = 10 - Q[sel, 0]
            assert np.ptp(d) <= 0.01
            ds.append(float(d.mean()))
    ds = sorted(ds)
    assert len(ds) >= 4
    assert ds[0] >= CUR.R - 0.01 and ds[-1] <= REF.R + 0.01
    assert np.allclose(np.diff(ds), SO, atol=0.01)
    assert F.check(block, CUR, r["paths"], 0.01, floor=0.0) == []


def test_across_perpendicular(block):
    """横角：左墙旁每条刀路是垂直于墙的直线（y 不变），相邻两条间距 = 行距，离墙距离在 [R本, R参]"""
    r = _run(block, "across")
    q = [Q for Q in r["paths"] if _left_wall(Q).all()]
    assert len(q) >= 20
    for Q in q:
        assert np.ptp(Q[:, 1]) <= 0.01
        d = 10 - Q[:, 0]
        assert d.min() >= CUR.R - 0.01 and d.max() <= REF.R + 0.01
    ys = np.sort([float(Q[:, 1].mean()) for Q in q])
    assert np.allclose(np.diff(ys), SO, atol=0.02)
    assert F.check(block, CUR, r["paths"], 0.01, floor=0.0) == []


@pytest.mark.parametrize("pattern", ["along", "across"])
def test_coverage(block, pattern):
    """残料区（未外扩）里本刀刀心够得着的结点（离方块 ≥ R本）离最近刀路的 XY 距离不超过 半个行距 + 网格步长"""
    r = _run(block, pattern)
    g, left = r["rest_grid"], r["left"]
    X, Y = np.meshgrid(g.x0 + np.arange(g.nx) * g.h, g.y0 + np.arange(g.ny) * g.h)
    dx = np.maximum(np.maximum(10 - X, X - 20), 0)
    dy = np.maximum(np.maximum(-Y, Y - 20), 0)
    dist_blk = np.hypot(dx, dy)
    need = (left > 0.05) & (dist_blk >= CUR.R) & (dist_blk > 0)
    pts = np.column_stack([X[need], Y[need]])
    assert len(pts) > 100
    P = np.vstack([Q[:, :2] for Q in r["paths"]])
    from scipy.spatial import cKDTree

    d, _ = cKDTree(P).query(pts)
    assert d.max() <= SO / 2 + g.h + 0.01


def test_thickness_limit(block):
    r0 = _run(block, "steep_shallow")
    big = float(r0["left"].max()) + 1.0
    r = _run(block, "along", thickness=big)
    assert r["paths"] == [] and not r["rest_mask"].any()


def test_default_unchanged(block):
    a = F.rest_finish(block, REF, CUR, (-10, -10), (30, 30), tol=0.01, floor=0.0, stepover=SO)
    b = _run(block, "steep_shallow", bitangency_deg=20.0)
    for k in ("steep", "shallow"):
        assert len(a[k]) == len(b[k]) and all(np.array_equal(p, q) for p, q in zip(a[k], b[k], strict=True))


def test_bad_pattern(block):
    with pytest.raises(ValueError):
        _run(block, "zigzag")


def test_rest_finish_spec():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    assert CO.rest_finish_spec(SimpleNamespace(Label="残料")) == {}
    op = SimpleNamespace(Label="残料", RestSource="ref", RefDiameter=6.0, RefCornerR=3.0, RestThickness=0.1, RestPattern="across",
                         PencilAngle=25.0)
    assert CO.rest_finish_spec(op) == {"rest_ref": {"d": 6.0, "corner_r": 3.0}, "rest_thickness_mm": 0.1, "rest_pattern": "across",
                                       "bitangency_deg": 25.0}
    for k, v in (("RestSource", "x"), ("RefDiameter", 0.0), ("RefCornerR", 4.0), ("RestThickness", -1.0), ("RestPattern", "x"),
                 ("PencilAngle", 0.0)):
        with pytest.raises(CO.CamObjError):
            CO.rest_finish_spec(SimpleNamespace(**{**vars(op), k: v}))


@pytest.mark.freecad
def test_freecad_rest_finish_options_end_to_end():
    """平板上立方块，前面一道球头 Ø6 清根，本刀球头 Ø2：缺省参数与不给这些参数时出的动作表相同；指定参考刀 Ø6 与“前面有 Ø6”相同；
    参考刀不比本刀大报错；顺角、横角出得来（都过了逐点过切自查）；工序属性改了重算、复制工序带着走"""
    import json

    import FreeCAD as App
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.fc.cam_finish3d import Finish3dError

    shape = Part.makeBox(60, 60, 5).fuse(Part.makeBox(20, 20, 10, App.Vector(20, 20, 5))).removeSplitter()
    from pathlib import Path

    libp = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    lib = TL.load(libp)
    b6 = TL.get(lib, "GM-2B-R3.0")
    b2 = TL.get(lib, "GM-2B-R1.0")
    first = {"type": "pencil", "tool": b6, "number": 1, "rpm": 8000, "feed_mm_min": 2000, "plunge_mm_min": 600, "tolerance_mm": 0.01}
    base = {"type": "rest_finish", "tool": b2, "number": 2, "rpm": 12000, "feed_mm_min": 1500, "plunge_mm_min": 500,
            "step_over_mm": 0.3, "tolerance_mm": 0.01}

    def run(prev=True, **kw):
        prog, _ = cam_fc.program(shape, ([first] if prev else []) + [{**base, **kw}])
        return prog["ops"][-1]["moves"]

    m0 = run()
    assert any(m["t"] == "feed" for m in m0)
    assert m0 == run(rest_pattern="steep_shallow")
    assert m0 == run(prev=False, rest_ref={"d": 6.0, "corner_r": 3.0})
    with pytest.raises((Finish3dError, cam_fc.CamFcError), match="要比本刀大"):
        run(prev=False, rest_ref={"d": float(b2["diameter_mm"]), "corner_r": float(b2["diameter_mm"]) / 2})
    for kw in ({"rest_pattern": "along"}, {"rest_pattern": "across", "bitangency_deg": 25.0}):
        assert any(m["t"] == "feed" for m in run(**kw)), kw

    doc = App.newDocument("rf0272")
    try:
        part = doc.addObject("Part::Feature", "Part")
        part.Shape = shape
        doc.recompute()
        job = CO.new_job(doc, part, "mill", machine="EX-VMC", post="fanuc", tool_library=libp)
        CO.add_op(CO.setups(job)[0], "pencil")          # 前面要有一道精加工（新建残料精加工时按它起草）
        op = CO.add_op(CO.setups(job)[0], "rest_finish")
        op.ToolId = "GM-2B-R1.0"
        op.RestSource, op.RefDiameter, op.RefCornerR, op.RestPattern = "ref", 6.0, 3.0, "along"
        CO.regenerate(op)
        assert any(x["t"] == "feed" for x in json.loads(op.Moves))
        c2 = CO.copy_op(op)
        assert c2.RestSource == "ref" and c2.RefDiameter == 6.0 and c2.RestPattern == "along"
    finally:
        App.closeDocument(doc.Name)
