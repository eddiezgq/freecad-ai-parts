"""ADR-0339：按链铣轮廓手改走刀方向（顺铣 / 逆铣）和起点（零件顶点）"""

import json
import math

import pytest

from analysis.cam import paths as P
from tests.verification import record, record_verdict


def _feeds(mv):
    return [m for m in mv if m.get("t") == "feed"]


def _cross_side(path, chain_pt):
    """chain_pt 在走刀方向哪边：> 0 左边，< 0 右边（取路径上离 chain_pt 最近的一段）"""
    i = min(range(len(path) - 1), key=lambda k: math.dist(path[k], chain_pt) + math.dist(path[k + 1], chain_pt))
    (x0, y0), (x1, y1) = path[i], path[i + 1]
    return (x1 - x0) * (chain_pt[1] - y0) - (y1 - y0) * (chain_pt[0] - x0)


# ---------------------------------------------------------------- 纯函数
def test_start_at_projects_and_keeps_direction():
    """封闭方形路径（顺时针）：q 正对第二段中间 → 起点就是投影点、方向不变、点数 +1；q 正对已有拐点 → 不重复插"""
    from freecad_addon.fc import cam_chain as C

    sq = [(0, 0), (0, 10), (10, 10), (10, 0), (0, 0)]
    a = C._start_at(sq, (4.0, 13.0))
    assert a[0] == pytest.approx((4.0, 10.0))
    assert len(a) == 5 and a[1:] == [(10, 10), (10, 0), (0, 0), (0, 10)]
    record(("链起点：投影到路径上的距离", "chain start: distance from vertex to start"), math.dist(a[0], (4.0, 13.0)), 3.0,
           tol=1e-9, rel=False, unit="mm")
    b = C._start_at(sq, (11.0, 11.0))
    assert b == [(10, 10), (10, 0), (0, 0), (0, 10)]
    assert C._start_at(sq, (0.0, -1.0))[0] == (0, 0)


def test_leads_on_right_side_for_conventional():
    """side = −1：切入圆弧在走刀方向右边，圆心 P + r·n（n 右法向），和左边的镜像对称"""
    line = [(0, 0), (20, 0)]
    lin_l, lout_l = P.chain_leads(line, 2.0)
    lin_r, lout_r = P.chain_leads(line, 2.0, side=-1)
    assert lin_r[0] == pytest.approx((-2.0, -2.0)) and lout_r[-1] == pytest.approx((22.0, -2.0))
    assert all(q == pytest.approx((p[0], -p[1])) for p, q in zip(lin_l + lout_l, lin_r + lout_r))
    assert all(math.dist(q, (0.0, -2.0)) == pytest.approx(2.0) for q in lin_r)
    record_verdict(("逆铣切入圆弧在右边", "conventional lead-in arc on the right"), all(q[1] <= 1e-12 for q in lin_r + lout_r), True)


# ---------------------------------------------------------------- FreeCAD
def _step_part():
    """60×40×20 方块，右后角挖去 20×15×8 的台阶（同 ADR-0300 的例子）"""
    import FreeCAD as App
    import Part

    return Part.makeBox(60, 40, 20).cut(Part.makeBox(20, 15, 8, App.Vector(40, 25, 12)))


def _edge(shape, pred):
    return next(f"Edge{i + 1}" for i, e in enumerate(shape.Edges) if pred(e.BoundBox))


def _vertex(shape, xyz):
    return next(f"Vertex{i + 1}" for i, v in enumerate(shape.Vertexes) if math.dist((v.X, v.Y, v.Z), xyz) < 1e-6)


def _root(sh):
    return _edge(sh, lambda b: abs(b.ZMin - 12) < 1e-6 and b.ZLength < 1e-6 and abs(b.XMin - 40) < 1e-6 and b.XLength < 1e-6)


def _spec(edges, **kw):
    s = {"type": "chain", "edges": edges, "tool": {"diameter_mm": 10.0}, "feed_mm_min": 600.0, "plunge_mm_min": 200.0,
         "step_down_mm": 4.0, "chain_side": "auto"}
    s.update(kw)
    return s


@pytest.mark.freecad
def test_fc_direction_and_open_start():
    """台阶根部开放链：逆铣 = 顺铣路径正好反过来、墙在走刀方向左边、切入切出圆弧仍在空的一边；
    顺铣时指定远端顶点为起点 → 从那头起、注释写“按指定起点改为逆铣”"""
    from freecad_addon.fc import cam_chain as C

    sh = _step_part()
    root = _root(sh)
    a = C.curves(sh, [root], "auto", 5.0, 20.0)[0]
    b = C.curves(sh, [root], "auto", 5.0, 20.0, direction="conventional")[0]
    assert b["pts"] == a["pts"][::-1]
    assert _cross_side(a["pts"], (39.0, 32.0)) < 0 < _cross_side(b["pts"], (39.0, 32.0))   # 墙（x < 40）：顺铣在右、逆铣在左
    record_verdict(("逆铣：墙在走刀方向左边", "conventional: wall on the left of travel"), _cross_side(b["pts"], (39.0, 32.0)) > 0, True)
    with pytest.raises(C.ChainError, match="走刀方向"):
        C.curves(sh, [root], "auto", 5.0, 20.0, direction="up")

    L = [(40, 40), (40, 25), (60, 25)]
    mv = C.moves(sh, _spec([root], chain_dir="conventional"), 20.0, 20.0)
    assert "逆铣" in mv[0]["text"]
    deep = [x for x in _feeds(mv) if abs(x["z"] + 8) < 1e-6]
    for x in deep[:18] + deep[-18:]:                                      # 圆弧点都在空的一边（台阶里）、离链 ≥ r
        assert x["x"] > 40 and x["y"] > 25
        assert min(math.dist((x["x"], x["y"]), q) for q in L) >= 5.0 - 0.01 or x["x"] > 45 - 0.01 or x["y"] > 30 - 0.01

    far = _vertex(sh, (60, 25, 12))
    mv2 = C.moves(sh, _spec([root], chain_start=far), 20.0, 20.0)
    assert "起点 " + far in mv2[0]["text"] and "按指定起点改为逆铣" in mv2[0]["text"]
    deep2 = [x for x in _feeds(mv2) if abs(x["z"] + 8) < 1e-6]
    p0 = deep2[18]                                                        # 切入圆弧之后的第一个刀位 = 路径起点
    assert math.dist((p0["x"], p0["y"]), (60.0, 30.0)) < 1e-6
    record(("开放链指定起点：路径起点", "open chain with start vertex: path start"), math.dist((p0["x"], p0["y"]), (60.0, 30.0)), 0.0,
           tol=1e-6, rel=False, unit="mm")
    with pytest.raises(C.ChainError, match="不是零件上的顶点"):
        C.moves(sh, _spec([root], chain_start="Vertex999"), 20.0, 20.0)


@pytest.mark.freecad
def test_fc_closed_start_vertex():
    """底边整圈（刀在外、半径 5）：指定角点 (60, 0, 0) 为起点 → 路径起点离该角点 = 5（外形偏置的圆角上、离它最近处），
    方向仍顺时针；切入圆弧的终点就是这一点"""
    from freecad_addon.fc import cam_chain as C

    sh = _step_part()
    bot = _edge(sh, lambda b: b.ZMax < 1e-6 and b.ZLength < 1e-6)
    vx = _vertex(sh, (60, 0, 0))
    c = C.curves(sh, [bot], "auto", 5.0, 20.0, start=(60.0, 0.0))[0]
    assert c["closed"] and c["start_set"]
    d = math.dist(c["pts"][0], (60.0, 0.0))
    assert d == pytest.approx(5.0, abs=0.01)
    record(("封闭链指定起点：起点到顶点", "closed chain with start vertex: start to vertex"), d, 5.0, tol=0.01, rel=False, unit="mm")
    p = c["pts"] + [c["pts"][0]]
    area = sum(p[i][0] * p[i + 1][1] - p[i + 1][0] * p[i][1] for i in range(len(p) - 1)) / 2
    assert area < 0                                                       # 顺时针（顺铣）
    mv = C.moves(sh, _spec([bot], chain_start=vx), 20.0, 20.0)
    assert "起点 " + vx in mv[0]["text"]
    deep = [x for x in _feeds(mv) if abs(x["z"] + 20) < 1e-6]
    assert math.dist((deep[18]["x"], deep[18]["y"]), (60.0, 0.0)) == pytest.approx(5.0, abs=0.01)


def _job(name):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Step")
    m.Shape = _step_part()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    return doc, m, job, CO.setups(job)[0]


@pytest.mark.freecad
def test_fc_op_dir_start_calculate():
    """整步：加按链铣轮廓工序，改逆铣、指定起点，计算没有错误级检查；顶点名不对报错"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, m, job, s = _job("chain0339")
    try:
        root = _root(m.Shape)
        op = CO.add_op(s, "chain", edges=[root])
        assert op.ChainDir == "climb" and op.ChainStart == ""
        op.ChainDir = "conventional"
        op.ChainStart = _vertex(m.Shape, (40, 40, 12))       # 逆铣本来从 (60, 25) 那头起；起点给另一头 → 改回顺铣
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        assert "逆铣" in mv[0]["text"] and "按指定起点改为顺铣" in mv[0]["text"]
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        op.ChainStart = "Edge1"
        with pytest.raises(CO.CamObjError, match="不是零件上的顶点"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_chain_dir_start(monkeypatch):
    """界面：“链”页走刀方向下拉、起点栏；选中顶点点“取选中的顶点”写入，应用后写回工序"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, m, _j, s = _job("chain0339g")
    try:
        op = CO.add_op(s, "chain", edges=[_root(m.Shape)])
        pn = GP.edit(op)
        vx = _vertex(m.Shape, (60, 25, 12))
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(m, vx)
        pn._chain_pick_start()
        assert pn.chain_start.text() == vx
        pn.chain_dir.setCurrentIndex(pn.chain_dir.findData("conventional"))
        assert pn.apply() is True, pn.status.text()
        assert op.ChainDir == "conventional" and op.ChainStart == vx
        pn.chain_clear.click()
        assert pn.apply() is True
        assert op.ChainStart == ""
        GP._close()
    finally:
        App.closeDocument(doc.Name)
