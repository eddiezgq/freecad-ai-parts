"""ADR-0356：按链铣轮廓按高度范围筛边、三维链用窗口"""

import json

import pytest

from tests.test_cam_chain_3d_0347 import _slope
from tests.verification import record, record_verdict


# ---------------------------------------------------------------- 纯函数
def test_parse_zrange():
    """高度范围文字：空 = 不筛；两个数（反着写也行）；逗号、全角逗号、~、Z 前缀可认；一个数、三个数、乱写报错"""
    from freecad_addon.fc import cam_chain as C

    assert C.parse_zrange("") is None and C.parse_zrange("  ") is None
    assert C.parse_zrange("19 21") == (19.0, 21.0)
    assert C.parse_zrange("21, 19") == (19.0, 21.0)
    assert C.parse_zrange("Z-5" + chr(0xFF0C) + "Z2.5") == (-5.0, 2.5)
    assert C.parse_zrange("10~20") == (10.0, 20.0) and C.parse_zrange(".5 1") == (0.5, 1.0)
    for bad in ("20", "1 2 3", "a b", "10 X20"):
        with pytest.raises(C.ChainError, match="高度范围"):
            C.parse_zrange(bad)


# ---------------------------------------------------------------- FreeCAD
def _tiers():
    """80×40×10 底板 + (10,10) 起 15×15×10 凸台（顶 Z20）+ (14,14) 起 7×7×5 小台阶（顶 Z25）"""
    import FreeCAD as App
    import Part

    base = Part.makeBox(80, 40, 10)
    return base.fuse([Part.makeBox(15, 15, 10, App.Vector(10, 10, 10)),
                      Part.makeBox(7, 7, 5, App.Vector(14, 14, 20))]).removeSplitter()


def _corner_cut():
    """20×20×20 方块切掉一个角（(20,10,20)、(10,20,20)、(20,20,10) 三点的斜面）：角上的顶点接 3 条不竖直的边"""
    import FreeCAD as App
    import Part

    P = [App.Vector(20, 20, 20), App.Vector(20, 10, 20), App.Vector(10, 20, 20), App.Vector(20, 20, 10)]
    faces = [Part.Face(Part.makePolygon([P[a], P[b], P[c], P[a]])) for a, b, c in ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))]
    tet = Part.makeSolid(Part.makeShell(faces))
    return Part.makeBox(20, 20, 20).cut(tet)


def _spec(edges, **kw):
    s = {"type": "chain", "edges": edges, "tool": {"diameter_mm": 6.0}, "feed_mm_min": 600.0, "plunge_mm_min": 200.0,
         "step_down_mm": 4.0, "chain_side": "on", "chain_mode": "window"}
    s.update(kw)
    return s


def _hz(sh, pred):
    return [f"Edge{i + 1}" for i, e in enumerate(sh.Edges) if e.BoundBox.ZLength < 1e-6 and pred(e.BoundBox)]


@pytest.mark.freecad
def test_fc_window_zrange_tiers():
    """窗口框住凸台：不写范围铣到最低（根部 Z10 + 小台阶根部 Z20）；写 19–21 → 两条链都在 Z20（凸台顶那圈挑中了）"""
    from freecad_addon.fc import cam_chain as C

    sh = _tiers()
    win = C.parse_window("5 5; 30 30")
    names, dup = C.window_pick(sh, win, "in")
    cs = C.curves(sh, names, "on", 0.0, 25.0, mode="window")
    assert dup == 8 and sorted(round(c["z"], 6) for c in cs) == [-15.0, -5.0]
    names, dup, zout = C.window_pick_ex(sh, win, "in", zr=C.parse_zrange("19 21"))
    cs = C.curves(sh, names, "on", 0.0, 25.0, mode="window")
    assert zout == 8 and len(cs) == 2 and all(c["closed"] and abs(c["z"] + 5) < 1e-9 for c in cs)
    record(("高度范围：框住凸台写 19–21 挑中 Z20 那层的链数", "Z range: chains at Z20 picked by 19–21"), len(cs), 2, tol=0, rel=False, unit="")
    mv = C.moves(sh, _spec([], chain_window="5 5; 30 30", chain_zrange="19 21"), 25.0, 25.0)
    assert "2 条链" in mv[0]["text"] and "高度 19–21 mm 外的 8 条没用" in mv[0]["text"]
    assert min(round(m["z"], 6) for m in mv if m.get("t") == "feed") == -5.0     # 切到 Z20、不往下
    with pytest.raises(C.ChainError, match="里没有水平边（高度 30–40 mm 外的 16 条没用）"):
        C.moves(sh, _spec([], chain_window="5 5; 30 30", chain_zrange="30 40"), 25.0, 25.0)


@pytest.mark.freecad
def test_fc_selected_zrange_and_errors():
    """框选（选中的边）混着三层：写 24–26 只剩小台阶顶那一圈；“点一条自动接”写范围报错；范围写错报错"""
    from freecad_addon.fc import cam_chain as C

    sh = _tiers()
    sel = _hz(sh, lambda b: b.ZMin > 9.9 and b.XMin > 5 and b.XMax < 30 and b.YMin > 5 and b.YMax < 30)
    assert len(sel) == 16
    assert len(C.curves(sh, sel, "on", 0.0, 25.0, mode="window")) == 4
    mv = C.moves(sh, _spec(sel, chain_zrange="24 26"), 25.0, 25.0)
    assert "1 条链" in mv[0]["text"] and "框选 4 条水平边" in mv[0]["text"] and "高度 24–26 mm 外的 12 条没用" in mv[0]["text"]
    assert min(round(m["z"], 6) for m in mv if m.get("t") == "feed") == 0.0
    with pytest.raises(C.ChainError, match="只对窗口框选、三维链有用"):
        C.moves(sh, _spec(sel[:1], chain_mode="auto", chain_zrange="24 26"), 25.0, 25.0)
    with pytest.raises(C.ChainError, match="高度范围 24 写错了"):
        C.moves(sh, _spec(sel, chain_zrange="24"), 25.0, 25.0)


@pytest.mark.freecad
def test_fc_3d_window():
    """三维链用窗口：斜顶块框住整块 → 顶圈 + 底圈 2 条封闭链（竖边不要）；范围 9.9–20.1 → 只剩斜顶那圈；
    切角方块框住整块 → 分叉报错并提示写高度范围，写 19.9–20.1 → 顶面一圈；窗口里没边报错"""
    from freecad_addon.fc import cam_chain as C

    sh = _slope()
    win = C.parse_window("-1 -1; 61 41")
    names, zout = C.window_pick3d(sh, win, "in")
    assert len(names) == 8 and zout == 0
    mv = C.moves(sh, _spec([], chain_mode="3d", chain_window="-1 -1; 61 41"), 20.0, 20.0)
    assert "2 条链" in mv[0]["text"] and "窗口框内 8 条边" in mv[0]["text"]
    mv = C.moves(sh, _spec([], chain_mode="3d", chain_window="-1 -1; 61 41", chain_zrange="9.9 20.1"), 20.0, 20.0)
    assert "1 条链" in mv[0]["text"] and "高度 9.9–20.1 mm 外的 4 条没用" in mv[0]["text"]
    f = [m for m in mv if m.get("t") == "feed"]
    err = max(abs(m["z"] - ((20 - m["x"] / 6) - 20)) for m in f)
    assert err < 1e-6 and min(m["z"] for m in f) < -9.9
    record(("三维链用窗口：刀尖沿斜顶圈的 Z 偏差", "3D chain via window: tool-tip Z error on sloped loop"), err, 0.0, tol=1e-6, rel=False, unit="mm")
    cc = _corner_cut()
    with pytest.raises(C.ChainError, match="分叉.*写高度范围只挑一层"):
        C.moves(cc, _spec([], chain_mode="3d", chain_window="-1 -1; 21 21"), 20.0, 20.0)
    mv = C.moves(cc, _spec([], chain_mode="3d", chain_window="-1 -1; 21 21", chain_zrange="19.9 20.1"), 20.0, 20.0)
    assert "1 条链" in mv[0]["text"]
    assert {round(m["z"], 6) for m in mv if m.get("t") == "feed"} == {0.0}
    with pytest.raises(C.ChainError, match="窗口（框内）里没有边"):
        C.moves(sh, _spec([], chain_mode="3d", chain_window="100 100; 120 120"), 20.0, 20.0)
    record_verdict(("三维链用窗口：竖边不进链", "3D chain via window: vertical edges excluded"),
                   all(sh.getElement(n).BoundBox.XLength + sh.getElement(n).BoundBox.YLength > 1e-3 for n in names), True)


def _job(name):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Tiers")
    m.Shape = _tiers()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    return doc, m, job, CO.setups(job)[0]


@pytest.mark.freecad
def test_fc_op_zrange_calculate():
    """整步：工序写窗口 + 高度范围 → 计算没有错误级检查，_mill_spec 带上 chain_zrange；自动接下写范围、范围写错报错"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, m, job, s = _job("chain0356")
    try:
        e0 = _hz(m.Shape, lambda b: abs(b.ZMin - 10) < 1e-6 and b.XMin > 9 and b.XMax < 26 and b.YMin > 9 and b.YMax < 26)[:1]
        op = CO.add_op(s, "chain", edges=e0)
        op.ChainMode, op.ChainSide, op.ChainWindow, op.ChainZRange = "window", "outside", "5 5; 30 30", "19 21"
        CO.regenerate(op)
        txt = json.loads(op.Moves)[0]["text"]
        assert "2 条链" in txt and "高度 19–21 mm 外的 8 条没用" in txt
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        assert CO._mill_spec(job, op)["chain_zrange"] == "19 21"
        op.ChainZRange = "abc"
        with pytest.raises(CO.CamObjError, match="高度范围 abc 写错了"):
            CO.regenerate(op)
        op.ChainZRange, op.ChainMode, op.ChainWindow = "19 21", "auto", ""
        with pytest.raises(CO.CamObjError, match="只对窗口框选、三维链有用"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_chain_zrange():
    """界面：“链”页有高度范围框，应用后写进工序、按范围重算"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, m, _j, s = _job("chain0356g")
    try:
        e0 = _hz(m.Shape, lambda b: abs(b.ZMin - 10) < 1e-6 and b.XMin > 9 and b.XMax < 26 and b.YMin > 9 and b.YMax < 26)[:1]
        op = CO.add_op(s, "chain", edges=e0)
        pn = GP.edit(op)
        assert pn.chain_zr.text() == ""
        pn.chain_side.setCurrentIndex(pn.chain_side.findData("outside"))
        pn.chain_win.setText("5 5; 30 30")
        pn.chain_zr.setText("19 21")
        assert pn.apply() is True, pn.status.text()
        assert op.ChainMode == "window" and op.ChainZRange == "19 21"
        assert "高度 19–21 mm 外的 8 条没用" in json.loads(op.Moves)[0]["text"]
        GP._close()
    finally:
        App.closeDocument(doc.Name)
