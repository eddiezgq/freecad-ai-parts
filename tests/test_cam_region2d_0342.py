"""ADR-0342：2.5 轴工序与按链铣轮廓的加工边界和避让区"""

import math
from pathlib import Path

import pytest

from analysis.cam import region2d as RG
from tests.verification import record, record_verdict

SQ = [[15, 5], [25, 5], [25, 15], [15, 15]]       # 避让区 [15, 25] × [5, 15]
SAFE = 5.0


def _line(y, z=-2.0, x0=0.0, x1=40.0):
    return [{"t": "rapid", "x": x0, "y": y, "z": SAFE}, {"t": "rapid", "x": x0, "y": y, "z": 1.0},
            {"t": "feed", "x": x0, "y": y, "z": z, "f": 300.0}, {"t": "feed", "x": x1, "y": y, "z": z, "f": 1000.0},
            {"t": "rapid", "x": x1, "y": y, "z": SAFE}]


def _cut_xs(mv):
    """低于安全高度的进给段（XY 有移动）的端点 x"""
    out, pv = [], None
    for m in mv:
        if pv is not None and m["t"] == "feed" and abs(m["x"] - pv["x"]) > 1e-9:
            out.append((pv["x"], m["x"]))
        pv = m
    return out


# ---------------------------------------------------------------- 纯函数
def test_avoid_square_breaks_line_at_tool_plus_clear():
    """y = 10 穿过方形避让区，R = 3、间隙 1 → 在 x = 11、29 断开；y = 3（离下边 2）断在 x = 15 − √12、25 + √12"""
    reg = RG.Region(3.0, avoid=[SQ], clear=1.0)
    mv, info = RG.clip_moves(_line(10.0), reg, top=0.0)
    segs = _cut_xs(mv)
    assert len(segs) == 2 and info["cuts"] == 1
    assert segs[0] == pytest.approx((0.0, 11.0), abs=0.005) and segs[1] == pytest.approx((29.0, 40.0), abs=0.005)
    record(("避让区断点（方形边外 R + 间隙）", "avoid region break point (R + clearance off the square)"), segs[0][1], 11.0,
           tol=0.005, rel=False, unit="mm")
    mv3, _ = RG.clip_moves(_line(3.0), reg, top=0.0)
    s3 = _cut_xs(mv3)
    assert s3[0][1] == pytest.approx(15 - math.sqrt(12), abs=0.005) and s3[1][0] == pytest.approx(25 + math.sqrt(12), abs=0.005)
    record(("避让区断点（绕方形拐角的圆弧）", "avoid region break point (arc round the square corner)"), s3[0][1], 15 - math.sqrt(12),
           tol=0.005, rel=False, unit="mm")
    mv0, info0 = RG.clip_moves(_line(-2.0), reg, top=0.0)      # 离下边 7 > 4：不动
    assert mv0 == _line(-2.0) and info0["cuts"] == 0


def test_link_lifts_and_plunges():
    """断开处：抬到安全高度 → 快移到下一段起点上方 → 降到顶面以上 1 mm → 下刀进给直插"""
    reg = RG.Region(3.0, avoid=[SQ], clear=1.0)
    mv, _ = RG.clip_moves(_line(10.0), reg, top=0.0, plunge_f=200.0)
    i = next(k for k, m in enumerate(mv) if m["t"] == "feed" and m["x"] == pytest.approx(11.0, abs=0.005))
    a, b, c, d = mv[i + 1:i + 5]
    assert (a["t"], a["z"]) == ("rapid", SAFE) and a["x"] == pytest.approx(11.0, abs=0.005)
    assert (b["t"], b["z"]) == ("rapid", SAFE) and b["x"] == pytest.approx(29.0, abs=0.005)
    assert (c["t"], c["z"]) == ("rapid", 1.0) and (d["t"], d["z"], d["f"]) == ("feed", -2.0, 200.0)
    lowest_in = [m for m in mv if m["z"] < SAFE - 1e-9 and 11.01 < m["x"] < 28.99]
    record_verdict(("避让区里没有低于安全高度的点", "no point below safe height inside the avoid region"), lowest_in, [])


def test_containment_circle_three_positions():
    """圆形边界半径 10，R = 3：整把刀在里 |x| ≤ 7，刀心 |x| ≤ 10，刀刃可压到外 |x| ≤ 13"""
    circ = [[10 * math.cos(a), 10 * math.sin(a)] for a in [k * 2 * math.pi / 720 for k in range(720)]]
    for contain, lim in (("inside", 7.0), ("center", 10.0), ("outside", 13.0)):
        mv, _ = RG.clip_moves(_line(0.0, x0=-20.0, x1=20.0), RG.Region(3.0, polys=[circ], contain=contain), top=0.0)
        segs = _cut_xs(mv)
        assert len(segs) == 1 and segs[0] == pytest.approx((-lim, lim), abs=0.01)
        record((f"加工边界保留范围（{contain}）", f"containment kept range ({contain})"), segs[0][1], lim, tol=0.01, rel=False, unit="mm")
    mv, _ = RG.clip_moves(_line(0.0, x0=-20.0, x1=20.0), RG.Region(3.0, polys=[circ], contain="center", offset=2.0), top=0.0)
    assert _cut_xs(mv)[0][1] == pytest.approx(12.0, abs=0.01)


def test_rapids_above_safe_kept_and_all_cut():
    """安全高度上的快移从避让区上方过去照旧；整条刀路都在避让区里 → 没有切削"""
    reg = RG.Region(3.0, avoid=[[[-50, -50], [50, -50], [50, 50], [-50, 50]]])
    mv, _ = RG.clip_moves(_line(0.0), reg, top=0.0)
    assert all(m["z"] >= SAFE - 1e-9 for m in mv) and not RG.has_cut(mv)
    assert RG.has_cut(_line(0.0))
    with pytest.raises(ValueError):
        RG.Region(3.0, contain="middle")


# ---------------------------------------------------------------- FreeCAD
def _job(name):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Step")
    m.Shape = Part.makeBox(60, 40, 20).cut(Part.makeBox(20, 15, 8, App.Vector(40, 25, 12)))
    doc.recompute()
    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
    job.StockTop = 1.0
    return doc, m, job, CO.setups(job)[0]


def _loop(doc, name, pts, z=20.0):
    import FreeCAD as App
    import Part

    o = doc.addObject("Part::Feature", name)
    o.Shape = Part.makePolygon([App.Vector(x, y, z) for x, y in pts + pts[:1]])
    doc.recompute()
    return o


def _low(mv, safe):
    return [m for m in mv if "x" in m and m["z"] < safe - 1e-6]


@pytest.mark.freecad
def test_fc_face_avoid_region():
    """面铣加避让区（压板 [20, 30] × [10, 20]，间隙 1）：低于安全高度的刀位都离压板 ≥ 刀具半径 + 1，有抬刀越过、注释写裁掉几处；
    计算没有错误级检查"""
    import json

    import FreeCAD as App

    from analysis.cam.boundary import poly_sd
    from freecad_addon.fc import cam_objects as CO

    doc, _m, job, s = _job("region0342a")
    try:
        op = CO.add_op(s, "face")
        CO.regenerate(op)
        base = json.loads(op.Moves)
        clamp = [[20, 10], [30, 10], [30, 20], [20, 20]]
        op.AvoidSketches = [_loop(doc, "Clamp", clamp)]
        op.AvoidClear = 1.0
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        R = float(CO._mill_spec(job, op)["tool"]["diameter_mm"]) / 2
        safe = max(x["z"] for x in mv if x.get("t") == "rapid")
        low = _low(mv, safe)
        sd = poly_sd([clamp], [(x["x"], x["y"]) for x in low])
        assert any("加工边界 / 避让区：裁掉" in x.get("text", "") for x in mv)
        assert len(mv) > len(base)
        margin = float(-sd.max())
        assert margin >= R + 1.0 - 0.01
        record_verdict(("面铣避让区：刀位都在压板外", "face mill avoid region: every point outside the clamp"), margin > 1.0, True)
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        assert CO._coord_bound(op)                        # 有避让草图：设工件坐标前要先删（草图在零件坐标）
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_fc_chain_boundary_and_errors():
    """按链铣轮廓（台阶根部 L 形链，刀心 x = 45 一段 + y = 30 一段）加草图边界 x ≤ 52（刀心在边界上）：
    低于安全高度的刀位 x ≤ 52；设零件影子、选中面报错"""
    import json

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, m, _jb, s = _job("region0342b")
    try:
        root = next(f"Edge{i + 1}" for i, e in enumerate(m.Shape.Edges)
                    if abs(e.BoundBox.ZMin - 12) < 1e-6 and e.BoundBox.ZLength < 1e-6 and abs(e.BoundBox.XMin - 40) < 1e-6
                    and e.BoundBox.XLength < 1e-6)
        op = CO.add_op(s, "chain", edges=[root])
        op.BoundaryMode = "curves"
        op.BoundarySketches = [_loop(doc, "Bnd", [[-10, -10], [52, -10], [52, 50], [-10, 50]])]
        op.Containment = "center"
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        safe = max(x["z"] for x in mv if x.get("t") == "rapid")
        low = _low(mv, safe)
        assert low and max(x["x"] for x in low) <= 52.0 + 0.005
        assert any(x["x"] > 51.9 for x in low)
        record(("按链铣轮廓加工边界：最远刀位", "chain contour boundary: farthest point"), max(x["x"] for x in low), 52.0,
               tol=0.005, rel=False, unit="mm")
        op.BoundaryMode = "silhouette"
        with pytest.raises(CO.CamObjError, match="零件外形框或选中的草图"):
            CO.regenerate(op)
        op.BoundaryMode = "curves"
        op.SurfMode = "avoid"
        op.SurfFaces = [(m, ["Face1"])]
        with pytest.raises(CO.CamObjError, match="选中面"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_pocket_boundary_tab():
    """界面：铣型腔面板有“加工边界”页，边界下拉没有零件影子，接触点、选中面、只在接触处走刀灰掉；应用写回避让间隙"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, _m, _j, s = _job("region0342g")
    try:
        op = CO.add_op(s, "pocket")
        pn = GP.edit(op)
        assert pn.bd_mode.findData("silhouette") < 0 and pn.bd_mode.findData("curves") >= 0
        assert not pn.bd_cp.isEnabled() and not pn.bd_surf.isEnabled() and not pn.bd_co.isEnabled()
        pn.bd_clear.setValue(2.0)
        pn.apply()
        assert op.AvoidClear == pytest.approx(2.0)
    finally:
        App.closeDocument(doc.Name)
