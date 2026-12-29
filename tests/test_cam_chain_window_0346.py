"""ADR-0346：按链铣轮廓窗口框选（只用选中的水平边）、链上任意点（坐标）当起点"""

import json
import math

import pytest

from tests.verification import record, record_verdict


# ---------------------------------------------------------------- 纯函数
def test_parse_start():
    """起点文字：顶点名、X Y 坐标（大小写、逗号、负数、小数）都认；缺 Y、乱写报错"""
    from freecad_addon.fc import cam_chain as C

    assert C.parse_start("") is None and C.parse_start("  ") is None
    assert C.parse_start("Vertex7") == ("vertex", "Vertex7")
    assert C.parse_start("X12.5 Y30") == ("xy", (12.5, 30.0))
    assert C.parse_start("x-3,y.5") == ("xy", (-3.0, 0.5))
    assert C.parse_start(" X 1.  Y -2.25 ") == ("xy", (1.0, -2.25))
    for bad in ("X12", "12 30", "Vertex", "Edge3", "X1 Y2 Z3"):
        with pytest.raises(C.ChainError, match="也不是坐标"):
            C.parse_start(bad)
    record_verdict(("链起点坐标解析", "chain start coordinate parsing"), C.parse_start("x-3,y.5")[1] == (-3.0, 0.5), True)


# ---------------------------------------------------------------- FreeCAD
def _bosses():
    """80×40×10 底板上两个 15×15×10 凸台：(10, 10) 和 (50, 10) 起"""
    import FreeCAD as App
    import Part

    base = Part.makeBox(80, 40, 10)
    return base.fuse([Part.makeBox(15, 15, 10, App.Vector(10, 10, 10)), Part.makeBox(15, 15, 10, App.Vector(50, 10, 10))]).removeSplitter()


def _step_part():
    """60×40×20 方块，右后角挖去 20×15×8 的台阶（同 ADR-0300 的例子）"""
    import FreeCAD as App
    import Part

    return Part.makeBox(60, 40, 20).cut(Part.makeBox(20, 15, 8, App.Vector(40, 25, 12)))


def _names(shape, kind, pred):
    items = {"Edge": shape.Edges, "Face": shape.Faces, "Vertex": shape.Vertexes}[kind]
    return [f"{kind}{i + 1}" for i, e in enumerate(items) if pred(e.BoundBox)]


def _boss_box_sel(sh):
    """模拟 Shift+E 框住两个凸台：根部（底板顶面上）一圈边 8 条 + 竖边 8 条 + 顶面 2 个 + 顶点 2 个"""
    top = _names(sh, "Edge", lambda b: abs(b.ZMin - 10) < 1e-6 and b.ZLength < 1e-6 and b.XMin > 5 and b.XMax < 70
                 and b.YMin > 5 and b.YMax < 30)
    vert = _names(sh, "Edge", lambda b: b.ZMin > 10 - 1e-6 and b.ZLength > 1e-6)
    faces = _names(sh, "Face", lambda b: abs(b.ZMin - 20) < 1e-6 and b.ZLength < 1e-6)
    vx = _names(sh, "Vertex", lambda b: abs(b.ZMin - 20) < 1e-6)[:2]
    assert len(top) == 8 and len(vert) == 8 and len(faces) == 2
    return top, vert + faces + vx


def _spec(edges, **kw):
    s = {"type": "chain", "edges": edges, "tool": {"diameter_mm": 10.0}, "feed_mm_min": 600.0, "plunge_mm_min": 200.0,
         "step_down_mm": 4.0, "chain_side": "outside", "chain_mode": "window"}
    s.update(kw)
    return s


def _feeds(mv):
    return [m for m in mv if m.get("t") == "feed"]


@pytest.mark.freecad
def test_fc_window_two_bosses():
    """框选两个凸台（混着竖边、顶面、顶点）：window → 2 条封闭链、注释写丢掉的个数；auto 下同样的选中报错（竖边）"""
    from freecad_addon.fc import cam_chain as C
    from freecad_addon.fc import cam_objects as CO

    sh = _bosses()
    top, junk = _boss_box_sel(sh)
    names = junk[:3] + top + junk[3:]            # 第一个名字不是边：参照边要取第一条水平边
    keep, drop = C.window_edges(sh, names)
    assert len(keep) == 8 and drop == 12
    cs = C.curves(sh, names, "outside", 5.0, 20.0, mode="window")
    assert len(cs) == 2 and all(c["closed"] and abs(c["z"] + 10) < 1e-9 for c in cs)
    record(("窗口框选：两个凸台成链条数", "window chaining: chains from two bosses"), len(cs), 2, tol=0, rel=False, unit="")
    for c in cs:                                  # 外形偏置 5：刀心路径包围盒 = 凸台 15 + 2×5
        xs, ys = [p[0] for p in c["pts"]], [p[1] for p in c["pts"]]
        assert max(xs) - min(xs) == pytest.approx(25.0, abs=0.01) and max(ys) - min(ys) == pytest.approx(25.0, abs=0.01)
    mv = C.moves(sh, _spec(names), 20.0, 20.0)
    assert "2 条链" in mv[0]["text"] and "框选 8 条水平边（另有 12 个不是水平边的没用）" in mv[0]["text"]
    with pytest.raises(C.ChainError, match="不水平|不是边"):
        C.grow(sh, names, "auto")
    assert CO.chain_pick(sh, names) == ([n for n in names if n.startswith("Edge")], "window")
    assert CO.chain_pick(sh, top[:1]) == (top[:1], "auto")
    with pytest.raises(CO.CamObjError, match="先在视图里点选"):
        CO.chain_pick(sh, junk[8:])              # 只有面和顶点
    with pytest.raises(C.ChainError, match="没有水平边"):
        C.grow(sh, junk[8:], "window")


@pytest.mark.freecad
def test_fc_window_does_not_grow():
    """台阶根部只框一条边：window 只铣这一条；auto 接成整条（两条）"""
    from freecad_addon.fc import cam_chain as C

    sh = _step_part()
    root = _names(sh, "Edge", lambda b: abs(b.ZMin - 12) < 1e-6 and b.ZLength < 1e-6 and abs(b.XMin - 40) < 1e-6 and b.XLength < 1e-6)
    assert len(C.grow(sh, root, "auto")[0]) == 2
    w = C.grow(sh, root, "window")
    assert w == [[int(root[0][4:]) - 1]]
    record_verdict(("窗口框选不往框外接", "window chaining does not grow beyond selection"), len(w[0]) == 1, True)
    with pytest.raises(C.ChainError, match="不认识"):
        C.grow(sh, root, "polygon")


@pytest.mark.freecad
def test_fc_window_two_heights_and_fork():
    """凸台顶边一条（z 20）+ 底板顶面外沿一条（z 10）：各成一条链、z 不同；三条边交在一点报分叉"""
    from freecad_addon.fc import cam_chain as C

    sh = _bosses()
    hi = _names(sh, "Edge", lambda b: abs(b.ZMin - 20) < 1e-6 and b.ZLength < 1e-6 and abs(b.YMin - 10) < 1e-6 and b.YLength < 1e-6
                and b.XMin < 30)
    lo = _names(sh, "Edge", lambda b: abs(b.ZMin - 10) < 1e-6 and b.ZLength < 1e-6 and b.YMax < 1e-6)
    assert len(hi) == 1 and len(lo) == 1
    cs = C.curves(sh, hi + lo, "on", 0.0, 20.0, mode="window")
    assert sorted(round(c["z"], 6) for c in cs) == [-10.0, 0.0]
    # 分叉：两个凸台在 (20, 20) 共一个角，底边在那一点交 4 条
    import FreeCAD as App
    import Part

    t = Part.makeBox(40, 40, 10).fuse([Part.makeBox(10, 10, 5, App.Vector(10, 10, 10)),
                                        Part.makeBox(10, 10, 5, App.Vector(20, 20, 10))])
    corner = _names(t, "Edge", lambda b: abs(b.ZMin - 10) < 1e-6 and b.ZLength < 1e-6
                    and min(math.dist((b.XMin, b.YMin), (20, 20)), math.dist((b.XMax, b.YMax), (20, 20))) < 1e-6)
    assert len(corner) >= 3
    with pytest.raises(C.ChainError, match="分叉"):
        C.grow(t, corner, "window")


@pytest.mark.freecad
def test_fc_point_start_mid_edge():
    """凸台外形链（刀在外、半径 5）：起点给凸台前边中点坐标 X17.5 Y10 → 最深一层切入点离它 = 5、在它正前方"""
    from freecad_addon.fc import cam_chain as C

    sh = _bosses()
    top, _ = _boss_box_sel(sh)
    one = [n for n in top if sh.getElement(n).BoundBox.XMax < 30]
    mv = C.moves(sh, _spec(one, chain_start="X17.5 Y10"), 20.0, 20.0)
    assert "起点 X17.5 Y10" in mv[0]["text"]
    deep = [x for x in _feeds(mv) if abs(x["z"] + 10) < 1e-6]
    c = C.curves(sh, one, "outside", 5.0, 20.0, start=(17.5, 10.0), mode="window")[0]
    assert c["pts"][0] == pytest.approx((17.5, 5.0), abs=1e-6)
    d = min(math.dist((x["x"], x["y"]), (17.5, 5.0)) for x in deep)
    assert d < 1e-6
    record(("链上任意点起点：切入点到指定点", "chain start at point: entry to given point"), math.dist(c["pts"][0], (17.5, 10.0)), 5.0,
           tol=1e-6, rel=False, unit="mm")
    with pytest.raises(C.ChainError, match="也不是坐标"):
        C.moves(sh, _spec(one, chain_start="X17.5"), 20.0, 20.0)


def _job(name):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Bosses")
    m.Shape = _bosses()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    return doc, m, job, CO.setups(job)[0]


@pytest.mark.freecad
def test_fc_op_window_calculate():
    """整步：新建工序时选中里有面、竖边 → ChainMode = window、只存边名；计算没有错误级检查；坐标起点格式错报错"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, m, job, s = _job("chain0346")
    try:
        top, junk = _boss_box_sel(m.Shape)
        op = CO.add_op(s, "chain", edges=top + junk)
        assert op.ChainMode == "window" and list(op.Geometry[0][1]) == top + [n for n in junk if n.startswith("Edge")]
        mv = json.loads(op.Moves)
        assert "2 条链" in mv[0]["text"] and "框选 8 条水平边（另有 8 个不是水平边的没用）" in mv[0]["text"]
        op.ChainStart = "X17.5 Y10"
        CO.regenerate(op)
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        op.ChainStart = "X17.5"
        with pytest.raises(CO.CamObjError, match="也不是坐标"):
            CO.regenerate(op)
        op.ChainStart = ""
        op.ChainMode = "lasso"
        with pytest.raises(CO.CamObjError, match="不认识"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_chain_window(monkeypatch):
    """界面：“链”页有接链下拉、框选、用选中的边按钮；“用选中的边”写回 Geometry、改成窗口框选；“取选中的点”点在边上写坐标"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, m, _j, s = _job("chain0346g")
    try:
        top, junk = _boss_box_sel(m.Shape)
        op = CO.add_op(s, "chain", edges=top[:1])
        assert op.ChainMode == "auto"
        pn = GP.edit(op)
        assert pn.chain_mode.currentData() == "auto" and pn.chain_boxsel.text() and pn.chain_usesel.text()
        ran = []
        monkeypatch.setattr(FreeCADGui, "runCommand", lambda c, *a: ran.append(c))
        pn.chain_boxsel.click()
        assert ran == ["Std_BoxElementSelection"]
        FreeCADGui.Selection.clearSelection()
        for n in top + junk:
            FreeCADGui.Selection.addSelection(m, n)
        pn._chain_use_sel()
        assert pn.chain_mode.currentData() == "window" and len(op.Geometry[0][1]) == 16
        FreeCADGui.Selection.clearSelection()
        e = next(n for n in top if m.Shape.getElement(n).BoundBox.XMax < 30)
        FreeCADGui.Selection.addSelection(m, e, 12.0, 10.0, 10.0)
        pn._chain_pick_start()
        assert pn.chain_start.text() == "X12.000 Y10.000"
        assert pn.apply() is True, pn.status.text()
        assert op.ChainMode == "window" and op.ChainStart == "X12.000 Y10.000"
        assert "2 条链" in json.loads(op.Moves)[0]["text"]
        GP._close()
    finally:
        App.closeDocument(doc.Name)
