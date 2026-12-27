"""ADR-0347：按链铣轮廓三维链——刀尖沿选中的空间边走（倒角、去毛刺、刻线）"""

import json
import math

import pytest

from tests.verification import record, record_verdict


# ---------------------------------------------------------------- 纯函数
def test_trace3d_moves():
    """chain_trace3d：起点上方快移 → 下刀到起点 z → 沿点切削 → 抬刀；封闭链补回首点"""
    from analysis.cam import paths as P

    mv = P.chain_trace3d([{"pts": [(0, 0, -1), (10, 0, -3), (10, 5, -3)], "closed": True}], 0.0, 600.0, 200.0, note="t")
    assert mv[0] == {"t": "comment", "text": "t"}
    assert mv[1] == {"t": "rapid", "x": 0.0, "y": 0.0, "z": 5.0} and mv[2]["z"] == 2.0
    assert mv[3] == {"t": "feed", "x": 0.0, "y": 0.0, "z": -1.0, "f": 200.0}
    assert [(m["x"], m["z"]) for m in mv[4:7]] == [(10.0, -3.0), (10.0, -3.0), (0.0, -1.0)]
    assert mv[-1]["t"] == "rapid" and mv[-1]["z"] == 5.0
    mv = P.chain_trace3d([{"pts": [(0, 0, 3), (5, 0, 3)], "closed": False}], 0.0, 600.0, 200.0)
    assert mv[2]["z"] == 5.0                     # 起点在毛坯顶面以上：快移到起点 z + 2


# ---------------------------------------------------------------- FreeCAD
def _slope():
    """60×40 斜顶块：顶面从 x=0 处 z=20 斜到 x=60 处 z=10"""
    import FreeCAD as App
    import Part

    w = Part.makePolygon([App.Vector(0, 0, 0), App.Vector(60, 0, 0), App.Vector(60, 0, 10), App.Vector(0, 0, 20), App.Vector(0, 0, 0)])
    return Part.Face(w).extrude(App.Vector(0, 40, 0))


def _sloped(sh, y):
    """斜顶面在 y 处的那条斜棱"""
    return [f"Edge{i + 1}" for i, e in enumerate(sh.Edges)
            if abs(e.BoundBox.YMin - y) < 1e-6 and e.BoundBox.YLength < 1e-6 and e.BoundBox.ZLength > 9 and e.BoundBox.XLength > 59]


def _top_loop(sh):
    """斜顶面的 4 条边"""
    f = next(f for f in sh.Faces if f.BoundBox.ZLength > 9 and f.BoundBox.XLength > 59 and f.BoundBox.YLength > 39)
    return [f"Edge{i + 1}" for i, e in enumerate(sh.Edges) if any(e.isSame(x) for x in f.Edges)]


def _spec(edges, **kw):
    s = {"type": "chain", "edges": edges, "tool": {"diameter_mm": 10.0}, "feed_mm_min": 600.0, "plunge_mm_min": 200.0,
         "step_down_mm": 4.0, "chain_side": "on", "chain_mode": "3d"}
    s.update(kw)
    return s


def _cut(mv):
    return [m for m in mv if m.get("t") == "feed"]


@pytest.mark.freecad
def test_fc_3d_sloped_edge():
    """前面那条斜棱：一条开放链，刀尖 Z 沿边线性下降（z = 边高 − 顶面 − 下压 1）；auto / window 下这条边进不来"""
    from freecad_addon.fc import cam_chain as C
    from freecad_addon.fc import cam_objects as CO

    sh = _slope()
    e = _sloped(sh, 0.0)
    assert len(e) == 1
    assert C.grow(sh, e, "3d") == [[int(e[0][4:]) - 1]]
    mv = C.moves(sh, _spec(e, chain_depth=1.0), 20.0, 20.0)
    assert "三维链" in mv[0]["text"] and "1 条链" in mv[0]["text"] and "下压 1 mm" in mv[0]["text"]
    f = _cut(mv)
    err = max(abs(m["z"] - ((20 - m["x"] / 6) - 20 - 1)) for m in f)
    assert err < 1e-6 and all(abs(m["y"]) < 1e-9 for m in f)
    assert {round(f[0]["z"], 6), round(f[-1]["z"], 6)} == {-1.0, -11.0}
    record(("三维链：刀尖沿斜边的 Z 偏差", "3D chain: tool-tip Z error along sloped edge"), err, 0.0, tol=1e-6, rel=False, unit="mm")
    with pytest.raises(C.ChainError, match="不水平"):
        C.grow(sh, e, "auto")
    with pytest.raises(C.ChainError, match="没有水平边"):
        C.grow(sh, e, "window")
    assert CO.chain_pick(sh, e) == (e, "3d")
    with pytest.raises(C.ChainError, match="没有边"):
        C.grow(sh, ["Face1"], "3d")


@pytest.mark.freecad
def test_fc_3d_loop_side_dir_start():
    """斜顶面一圈 4 条边 → 一条封闭链；左 / 右偏置刀心离边水平 5；外边报错；逆铣点序反过来；坐标起点落在链中间"""
    from freecad_addon.fc import cam_chain as C

    sh = _slope()
    loop = _top_loop(sh)
    assert len(loop) == 4
    g = C.grow(sh, loop, "3d")
    assert len(g) == 1 and len(g[0]) == 4
    mv = C.moves(sh, _spec(loop), 20.0, 20.0)
    f = _cut(mv)
    assert math.dist((f[0]["x"], f[0]["y"], f[0]["z"]), (f[-1]["x"], f[-1]["y"], f[-1]["z"])) < 1e-6   # 封闭
    # 只选前面斜棱、刀在左 / 右：刀心离边（y = 0）水平距离 5，两边相反
    e = _sloped(sh, 0.0)
    ys = {}
    for side in ("left", "right"):
        p = _cut(C.moves(sh, _spec(e, chain_side=side), 20.0, 20.0))
        ys[side] = {round(m["y"], 6) for m in p}
        assert len(ys[side]) == 1 and abs(abs(next(iter(ys[side]))) - 5.0) < 1e-6
        txt = C.moves(sh, _spec(e, chain_side=side), 20.0, 20.0)[0]["text"]    # ADR-0352 起偏置刀路查过切：在零件上方的一侧抬高
        assert ("防过切" in txt) if next(iter(ys[side])) > 0 else ("不碰零件" in txt)
    assert ys["left"] == {-v for v in ys["right"]}
    record_verdict(("三维链左右偏置对称", "3D chain left/right offsets mirror"), ys["left"] == {-v for v in ys["right"]}, True)
    with pytest.raises(C.ChainError, match="外边 / 里边"):
        C.moves(sh, _spec(loop, chain_side="outside"), 20.0, 20.0)
    a = _cut(C.moves(sh, _spec(e), 20.0, 20.0))
    b = _cut(C.moves(sh, _spec(e, chain_dir="conventional"), 20.0, 20.0))
    assert (a[0]["x"], a[-1]["x"]) == (b[-1]["x"], b[0]["x"]) and "反向走" in C.moves(sh, _spec(e, chain_dir="conventional"), 20, 20)[0]["text"]
    s = _cut(C.moves(sh, _spec(loop, chain_start="X30 Y40"), 20.0, 20.0))
    assert (s[0]["x"], s[0]["y"]) == pytest.approx((30.0, 40.0), abs=1e-6) and s[0]["z"] == pytest.approx(-5.0, abs=1e-6)
    record(("三维链坐标起点的 Z（斜面中点）", "3D chain point start Z (mid-slope)"), s[0]["z"], -5.0, tol=1e-6, rel=False, unit="mm")


def _job(name):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Slope")
    m.Shape = _slope()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    return doc, m, job, CO.setups(job)[0]


@pytest.mark.freecad
def test_fc_op_3d_calculate():
    """整步：新建工序只选斜棱 → ChainMode = 3d；下压深度进 spec；刀心在链上按刻线比对、计算没有错误级检查；偏置不算刻线；负的下压深度报错"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, m, job, s = _job("chain0347")
    try:
        e = _sloped(m.Shape, 0.0)
        op = CO.add_op(s, "chain", edges=e)
        assert op.ChainMode == "3d"
        op.ChainDepth = 0.5
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        assert "三维链" in mv[0]["text"] and "下压 0.5 mm" in mv[0]["text"]
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        assert any("刻字 / 刻线 1 道" in c["text"] for c in cks)   # 刀心在链上：刻进模型按刻线处理（ADR-0347 第 2 条）
        assert CO._engrave_like(op)
        op.ChainSide = "left"
        assert not CO._engrave_like(op)
        op.ChainSide = "on"
        op.ChainDepth = -1.0
        with pytest.raises(CO.CamObjError, match="负的"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_chain_3d():
    """界面：接链下拉有三维链；下压深度写回 ChainDepth"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, m, _j, s = _job("chain0347g")
    try:
        op = CO.add_op(s, "chain", edges=_sloped(m.Shape, 0.0))
        pn = GP.edit(op)
        assert pn.chain_mode.currentData() == "3d"
        pn.chain_depth.setValue(0.3)
        assert pn.apply() is True, pn.status.text()
        assert op.ChainDepth == pytest.approx(0.3) and "下压 0.3 mm" in json.loads(op.Moves)[0]["text"]
        GP._close()
    finally:
        App.closeDocument(doc.Name)
