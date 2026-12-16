"""ADR-0264 等高精加工（对标清单 B4，对照 Fusion Contour 的 Machine Shallow Areas、Flat Area Detection）：
缓处加层、平面高度加层、平缓处补刀、坡度范围、顺逆铣；对照半球解析解"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import heightfield, hemisphere
from tests.verification import record

BALL = {"kind": "ballend", "d": 6.0}
LO, HI = (-26, -26), (26, 26)


def _contact_gaps(paths):
    """半径 20 的半球、球头 R3：刀尖高 z 的等高环，刀心在半径 23 的球面上仰角 e = asin((z + 3) / 23)；
    接触点在零件球面上同一仰角，相邻两层接触点沿面的距离 = 20·Δe。返回 (各层仰角, 相邻层沿面距离)"""
    zs = np.array(sorted({round(float(P[0, 2]), 5) for P in paths}))
    e = np.arcsin(np.minimum(1.0, (zs + 3.0) / 23.0))
    return e, np.diff(e) * 20.0


def test_add_cuts_keep_surface_spacing_within_stepover():
    """行距 1：不加层时缓处（坡度 10°~20°）相邻两层沿面隔 2 mm 以上；加层后坡度大于补刀上限的地方都不超过行距"""
    M = F.Mesh(hemisphere())
    c = F.Cutter.from_spec(BALL)
    plain = F.contour_finish(M, c, LO, HI, floor=0.0, stepover=1.0, add_cuts=False, flats=False)
    _e0, g0 = _contact_gaps(plain["paths"])
    assert g0.max() > 2.0
    res = F.contour_finish(M, c, LO, HI, floor=0.0, stepover=1.0)
    assert res["added"] and res["flat_deg"] == pytest.approx(math.degrees(math.asin(1 / 16)))
    e, g = _contact_gaps(res["paths"])
    slope = 90.0 - np.degrees(e[1:])                      # 相邻两层里上面那层处的坡度（更缓的一侧）
    m = slope > res["flat_deg"]
    worst = float(g[m].max())
    record(("等高精加工缓处加层：半球上相邻两层沿面最大距离 / 行距", "contour finishing shallow cuts: max surface spacing / stepover"),
           worst, 0.5, tol=0.5, rel=False, unit="mm", formula="0 ~ 行距 1（20·Δe，e = asin((z + 3) / 23)）")
    assert worst <= 1.0
    assert F.check(M, c, res["paths"] + res["flat"], 0.01, floor=0.0) == []


def test_flats_fill_top_only_and_slope_range():
    """补刀只铣坡度小于 arcsin(1/16) 的半球顶（刀心水平半径 ≤ 23·sin 3.58° + 重叠带一个行距）；
    只铣 40°~90°：环上刀心水平半径都不小于 23·sin(40° − 半带 3.6°)；坡度起点大于 0 不补刀"""
    M = F.Mesh(hemisphere())
    c = F.Cutter.from_spec(BALL)
    res = F.contour_finish(M, c, LO, HI, floor=0.0, stepover=1.0)
    fl = np.concatenate(res["flat"])
    r_flat = float(np.hypot(fl[:, 0], fl[:, 1]).max())
    assert r_flat <= 23.0 * math.sin(math.radians(res["flat_deg"] + 3.6)) + 1.0
    steep = F.contour_finish(M, c, LO, HI, floor=0.0, stepover=1.0, slope_from=40.0)
    assert steep["flat"] == []
    pts = np.concatenate(steep["paths"])
    assert np.hypot(pts[:, 0], pts[:, 1]).min() >= 23.0 * math.sin(math.radians(40.0 - 3.6)) - 0.5
    with pytest.raises(ValueError):
        F.contour_finish(M, c, LO, HI, stepover=1.0, slope_from=50, slope_to=40)
    with pytest.raises(ValueError):
        F.contour_finish(M, c, LO, HI, stepover=1.0, direction="both")


def _signed_area(P):
    x, y = P[:, 0], P[:, 1]
    return 0.5 * float(np.sum(x[:-1] * y[1:] - x[1:] * y[:-1]))


def test_climb_and_conventional():
    """凸台外圈等高：顺铣时零件在刀路右手边 = 顺时针（面积为负），逆铣反过来"""
    M = F.Mesh(hemisphere())
    c = F.Cutter.from_spec(BALL)
    kw = {"floor": 0.0, "stepover": 2.0, "add_cuts": False, "flats": False, "slope_from": 30.0}
    a = [_signed_area(P) for P in F.contour_finish(M, c, LO, HI, **kw)["paths"] if np.allclose(P[0], P[-1])]
    b = [_signed_area(P) for P in F.contour_finish(M, c, LO, HI, direction="conventional", **kw)["paths"] if np.allclose(P[0], P[-1])]
    assert a and all(x < 0 for x in a)
    assert b and all(x > 0 for x in b)


def test_flat_level_detected():
    """两级台阶（顶 z = 9、中间平台 z = 5、底 z = 0，台阶 45° 斜坡）：层深 4 排成 9、6、3、0，排不到 5，平面检测在 5 加一层"""
    def f(X, Y):
        r = np.maximum(np.abs(X), np.abs(Y))
        return np.where(r < 12.0, np.clip(13.0 - r, 5.0, 9.0), np.clip(17.0 - r, 0.0, 5.0))
    M = F.Mesh(heightfield(f, (-20, -20), (20, 20), 80))
    c = F.Cutter.from_spec(BALL)
    kw = {"floor": 0.0, "stepover": 1.0, "stepdown": 4.0, "add_cuts": False, "flats": False}
    with_fl = F.contour_finish(M, c, (-20, -20), (20, 20), **kw)
    without = F.contour_finish(M, c, (-20, -20), (20, 20), flat_levels=False, **kw)
    assert any(abs(z - 5.0) < 0.02 for z in with_fl["levels"])
    assert len(with_fl["levels"]) == len(without["levels"]) + 1


@pytest.mark.freecad
def test_zlevel_op_end_to_end_vs_plain_levels():
    """碗形型腔 + 锥台（ADR-0167 的零件），球头 Ø6、行距 0.6：以密行距（0.15、交叉）平行精加工的仿真高度图为基准，
    问渠等高精加工（加层 + 补刀）残留 99 % 分位不到 0.15 mm、不比基准多切；同一工序关掉加层和补刀（= FreeCAD Waterline 的做法，
    固定层深）99 % 分位是它的 3 倍以上。与 FreeCAD Waterline 本身的对照（算 28 分钟）一次性测过，数写在 ADR-0264；
    界面函数加工序、改坡度范围和方向、重算"""
    import json

    import FreeCAD as App
    import Part

    from analysis.cam import sim as SM
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO

    blk = Part.makeBox(100, 80, 30)
    bowl = blk.cut(Part.makeSphere(45, App.Vector(50, 40, 60)))
    shape = bowl.fuse(Part.makeCone(10, 3, 12, App.Vector(50, 40, 14))).removeSplitter()
    bn = TL.get(TL.load(), "BN6")
    base = {"tool": bn, "number": 1, "rpm": 8000, "feed_mm_min": 2000, "plunge_mm_min": 600}

    def run(sp):
        prog, _ = cam_fc.program(shape, [{**base, **sp}])
        segs, p = [], None
        for m in prog["ops"][0]["moves"]:
            if "x" in m:
                q = [m["x"], m["y"], m["z"]]
                if p is not None and m["t"] != "rapid":
                    segs.append({"t": "feed", "tool": 1, "a": p, "b": q, "line": 1, "f": 2000.0})
                p = q
        return SM.simulate_mill({"moves": segs}, {"box": (0, 0, 100, 80), "top": 0.0}, {1: {"kind": "ballend", "d": 6.0}}, h=0.4)["H"]

    H_ref = run({"type": "parallel", "step_over_mm": 0.15, "tolerance_mm": 0.005, "cross": True})
    H_new = run({"type": "zlevel", "step_over_mm": 0.6, "tolerance_mm": 0.01})
    H_plain = run({"type": "zlevel", "step_over_mm": 0.6, "tolerance_mm": 0.01, "add_cuts": False, "flats": False})
    d_new, d_plain = (H_new - H_ref)[8:-8, 8:-8], (H_plain - H_ref)[8:-8, 8:-8]
    p_new, p_plain = float(np.percentile(d_new, 99)), float(np.percentile(d_plain, 99))
    record(("等高精加工（加层 + 补刀）残留 99 % 分位", "contour finishing (shallow cuts + fill) 99th-percentile leftover"),
           p_new, 0.075, tol=0.075, rel=False, unit="mm", formula="0 ~ 0.15（基准为行距 0.15 交叉平行精加工，仿真格 0.4）")
    assert p_new < 0.15
    assert p_plain > 3.0 * p_new
    assert float(d_new.min()) > -0.05                    # 不比基准多切（仿真格 0.4 mm 的离散误差以内）

    doc = App.newDocument("zl0264")
    try:
        m = doc.addObject("Part::Feature", "Bowl")
        m.Shape = shape
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        op = CO.add_op(CO.setups(job)[0], "zlevel")
        assert op.ToolId == "BN6" and json.loads(op.Moves)
        op.SlopeFrom, op.CutDir, op.FlatCuts = 30.0, "conventional", False
        CO.regenerate(op)
        assert [x for x in json.loads(op.Moves) if x["t"] == "feed"]
    finally:
        App.closeDocument(doc.Name)
