"""ADR-0300：按链铣轮廓——选一条边自动成链、开放 / 封闭链、自动判刀在哪一侧、顺铣、分层（对标清单 H3、A3）"""

import json
import math

import pytest

from analysis.cam import paths as P


def _feeds(mv):
    return [m for m in mv if m.get("t") == "feed"]


# ---------------------------------------------------------------- 纯函数
def test_closed_chain_layers_no_lift():
    """封闭链：毛坯顶 2、链 −6、每层 3 → 3 层等分（−0.667、−3.333、−6），层间在起点直接下、不抬刀"""
    sq = [(0, 0), (0, 10), (10, 10), (10, 0)]
    mv = P.chain_contour([{"pts": sq, "closed": True, "z": -6.0}], 2.0, 3.0, 600, 200)
    f = _feeds(mv)
    zs = sorted({round(m["z"], 3) for m in f}, reverse=True)
    assert zs == [-0.667, -3.333, -6.0]
    first = next(i for i, m in enumerate(mv) if m["t"] == "feed")
    last = max(i for i, m in enumerate(mv) if m["t"] == "feed")
    assert all(m["t"] == "feed" for m in mv[first:last + 1])           # 层间不抬刀
    plunges = [m for m in f if m["f"] == 200]
    assert len(plunges) == 3 and all((m["x"], m["y"]) == (0, 0) for m in plunges)
    assert sum(1 for m in f if (m["x"], m["y"]) == (0, 0) and m["f"] == 600) == 3   # 每层回到起点、整圈


def test_open_chain_same_end_lift_between():
    """开放链：每层都从同一端起（保持顺铣），层间抬到毛坯顶 + 2、快移回起点"""
    mv = P.chain_contour([{"pts": [(0, 0), (20, 0), (20, 5)], "closed": False, "z": -4.0}], 0.0, 2.0, 500, 100)
    f = _feeds(mv)
    plunges = [m for m in f if m["f"] == 100]
    assert [round(m["z"], 6) for m in plunges] == [-2.0, -4.0]
    assert all((m["x"], m["y"]) == (0, 0) for m in plunges)
    lifts = [m for m in mv if m["t"] == "rapid" and m["z"] == pytest.approx(2.0)]
    assert any((m["x"], m["y"]) == (20, 5) for m in lifts) and any((m["x"], m["y"]) == (0, 0) for m in lifts)
    assert mv[-1]["t"] == "rapid" and mv[-1]["z"] == pytest.approx(5.0)


def test_zero_depth_single_pass_and_errors():
    mv = P.chain_contour([{"pts": [(0, 0), (5, 0)], "closed": False, "z": 0.0}], 0.0, 2.0, 500, 100)
    assert {m["z"] for m in _feeds(mv)} == {0.0}
    with pytest.raises(P.CamError, match="每层切深"):
        P.chain_contour([{"pts": [(0, 0), (5, 0)], "closed": False, "z": -1.0}], 0.0, 0.0, 500, 100)


# ---------------------------------------------------------------- FreeCAD
def _seg_dist(p, a, b):
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)


def _step_part():
    """60×40×20 方块，右后角挖去 20×15×8 的台阶（x 40–60、y 25–40、z 12–20）"""
    import FreeCAD as App
    import Part

    return Part.makeBox(60, 40, 20).cut(Part.makeBox(20, 15, 8, App.Vector(40, 25, 12)))


def _edge(shape, pred):
    return next(f"Edge{i + 1}" for i, e in enumerate(shape.Edges) if pred(e.BoundBox))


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
def test_fc_grow_and_sides():
    """台阶根部选一条边 → 接成两条边的开放链（不顺着台阶底面外沿接下去）、刀在台阶那边、刀心到链 = r、顺铣；
    底边选一条 → 整圈、刀在外、顺时针；墙顶边 auto 报错、right 能出；竖边报错"""
    from freecad_addon.fc import cam_chain as C

    sh = _step_part()
    root = _edge(sh, lambda b: abs(b.ZMin - 12) < 1e-6 and b.ZLength < 1e-6 and abs(b.XMin - 40) < 1e-6 and b.XLength < 1e-6)
    ch = C.grow(sh, [root])
    assert len(ch) == 1 and len(ch[0]) == 2
    cs = C.curves(sh, [root], "auto", 5.3, 20.0)
    assert len(cs) == 1 and not cs[0]["closed"] and cs[0]["z"] == pytest.approx(-8.0)
    L = [(40, 40), (40, 25), (60, 25)]
    for p in cs[0]["pts"]:
        assert p[0] > 40 and p[1] > 25                                         # 刀在台阶（空的）那边
        assert min(_seg_dist(p, L[0], L[1]), _seg_dist(p, L[1], L[2])) == pytest.approx(5.3, abs=0.01)
    (x0, y0), (x1, y1) = cs[0]["pts"][0], cs[0]["pts"][1]
    assert y1 < y0 and abs(x1 - x0) < 1e-6                                     # 顺铣：沿墙往 −Y 走，墙（x < 40）在右边

    bot = _edge(sh, lambda b: b.ZMax < 1e-6 and b.ZLength < 1e-6)
    cb = C.curves(sh, [bot], "auto", 5.0, 20.0)
    assert len(cb) == 1 and cb[0]["closed"] and cb[0]["z"] == pytest.approx(-20.0)
    p = cb[0]["pts"]
    area = sum(p[i][0] * p[i + 1][1] - p[i + 1][0] * p[i][1] for i in range(len(p) - 1)) / 2
    assert area == pytest.approx(-(70 * 50 - 4 * (25 - 25 * math.pi / 4)), rel=1e-3)   # 刀在外、顺时针（顺铣）

    top = _edge(sh, lambda b: b.ZMin > 20 - 1e-6 and b.ZLength < 1e-6)
    with pytest.raises(C.ChainError, match="判断不了"):
        C.curves(sh, [top], "auto", 5.0, 20.0)
    ct = C.curves(sh, [top], "right", 5.0, 20.0)
    assert ct and ct[0]["closed"] and ct[0]["z"] == pytest.approx(0.0)
    vert = _edge(sh, lambda b: b.ZLength > 1)
    with pytest.raises(C.ChainError, match="不水平"):
        C.grow(sh, [vert])
    with pytest.raises(C.ChainError, match="外边 / 里边"):
        C.curves(sh, [root], "outside", 5.0, 20.0)


@pytest.mark.freecad
def test_fc_chain_op_calculate():
    """加“按链铣轮廓”工序（选台阶根部一条边）：最深 = 链高度、刀心到链 = 刀具半径、算程序没有错误（过切是错误级）；
    没选边报错且整步撤回"""
    import FreeCAD as App

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_objects as CO

    doc, m, job, s = _job("chain0300")
    try:
        with pytest.raises(CO.CamObjError, match="点选"):
            CO.add_op(s, "chain")
        assert not [o for o in CO.ops(s) if o.OpKind == "chain"]
        root = _edge(m.Shape, lambda b: abs(b.ZMin - 12) < 1e-6 and b.ZLength < 1e-6 and abs(b.XMin - 40) < 1e-6 and b.XLength < 1e-6)
        op = CO.add_op(s, "chain", edges=[root])
        t = TL.get(CO._lib(job), op.ToolId)
        assert t["kind"] == "flat_endmill"
        r = float(t["diameter_mm"]) / 2
        f = _feeds(json.loads(op.Moves))
        assert min(x["z"] for x in f) == pytest.approx(-8.0)
        assert max(x["z"] for x in f) < 0
        L = [(40, 40), (40, 25), (60, 25)]
        deep = [x for x in f if abs(x["z"] + 8) < 1e-6]
        # 切入切出圆弧缺省开（ADR-0301）：最深一层头 18 个（下刀点 + 切入圆弧）、尾 18 个（切出圆弧）是圆弧，都在空的一边、离链 ≥ r；
        # 中间每个刀位到链的距离 = 刀具半径
        assert len(deep) > 36 and all(min(_seg_dist((x["x"], x["y"]), L[0], L[1]), _seg_dist((x["x"], x["y"]), L[1], L[2])) == pytest.approx(r, abs=0.01)
                                      for x in deep[18:-18])
        for x in deep[:18] + deep[-18:]:
            assert x["x"] > 40 and x["y"] > 25
            assert min(_seg_dist((x["x"], x["y"]), L[0], L[1]), _seg_dist((x["x"], x["y"]), L[1], L[2])) >= r - 0.01
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_chain_command_and_panel(monkeypatch):
    """界面：选中台阶根部一条边点“按链铣轮廓”→ 加工序；面板“链”页改成“刀心在链上”、应用 → 刀路走在链上"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc, m, _j, s = _job("chain0300g")
    try:
        root = _edge(m.Shape, lambda b: abs(b.ZMin - 12) < 1e-6 and b.ZLength < 1e-6 and abs(b.XMin - 40) < 1e-6 and b.XLength < 1e-6)
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(m, root)
        P.AddOpCommand("chain", False).Activated()
        op = [o for o in CO.ops(s) if o.OpKind == "chain"][-1]
        pn = P._LAST if isinstance(P._LAST, P.OpPanel) else P.edit(op)
        assert pn.tabs.tabText(pn.tabs.count() - 1) in ("链", "Chain")
        pn.chain_side.setCurrentIndex(pn.chain_side.findData("on"))
        assert pn.apply() is True, pn.status.text()
        assert op.ChainSide == "on"
        L = [(40, 40), (40, 25), (60, 25)]
        for x in _feeds(json.loads(op.Moves)):
            assert min(_seg_dist((x["x"], x["y"]), L[0], L[1]), _seg_dist((x["x"], x["y"]), L[1], L[2])) < 0.01
        P._close()
    finally:
        App.closeDocument(doc.Name)
