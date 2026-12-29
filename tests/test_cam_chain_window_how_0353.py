"""ADR-0353：按链铣轮廓窗口框选的判法——框内 / 框内 + 相交 / 相交 / 框外 + 相交 / 框外（Mastercam 串连窗口）"""

import json

import pytest

from tests.test_cam_chain_window_0346 import _boss_box_sel, _bosses, _job, _spec
from tests.verification import record, record_verdict

SQ = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]


# ---------------------------------------------------------------- 纯函数
def test_parse_window():
    """窗口文字：3 个以上点 = 多边形；2 个点 = 矩形对角；全角分号、X/Y 前缀可认；共线、单点、同 X 的对角、乱写报错"""
    from freecad_addon.fc import cam_chain as C

    assert C.parse_window("") == [] and C.parse_window("  ") == []
    assert C.parse_window("0 0; 40 0; 40 30") == [(0, 0), (40, 0), (40, 30)]
    assert C.parse_window("0 0" + chr(0xFF1B) + "40 30") == [(0, 0), (40, 0), (40, 30), (0, 30)]
    assert C.parse_window("X-5 Y2.5; X5,Y8") == [(-5, 2.5), (5, 2.5), (5, 8), (-5, 8)]
    for bad, msg in (("0 0; 1 1; 2 2", "一条线"), ("0 0", "至少"), ("0 0; 0 5", "对角"), ("abc", "写错"),
                     ("0 0 1; 4 4", "写错"), ("0 0; 4 Z4", "写错")):
        with pytest.raises(C.ChainError, match=msg):
            C.parse_window(bad)


def test_classify_and_pick():
    """边相对窗口：全在里面 = in，全在外面 = out，跨边界 = cross——两头都在外面但从窗口中间穿过去也算相交"""
    from freecad_addon.fc import cam_chain as C

    assert C.classify([(2, 2), (8, 3)], SQ) == "in"
    assert C.classify([(12, 2), (18, 3)], SQ) == "out"
    assert C.classify([(5, 5), (15, 5)], SQ) == "cross"
    assert C.classify([(-5, 5), (15, 5)], SQ) == "cross"          # 两头在外、穿过窗口
    assert C.classify([(-5, -5), (-5, 15), (15, 15)], SQ) == "out"  # 绕着窗口走，不碰
    tri = [(0, 0), (10, 0), (5, 10)]                               # 非矩形窗口
    assert C.classify([(1, 8), (2, 9)], tri) == "out" and C.classify([(4, 2), (6, 2)], tri) == "in"
    table = {"in": {"in"}, "in_cross": {"in", "cross"}, "cross": {"cross"}, "out_cross": {"out", "cross"}, "out": {"out"}}
    for how, ok in table.items():
        for cls in ("in", "out", "cross"):
            assert C.pick(cls, how) == (cls in ok), (how, cls)
    record_verdict(("窗口判法：穿过窗口的边算相交", "window mode: edge passing through counts as crossing"),
                   C.classify([(-5, 5), (15, 5)], SQ) == "cross", True)


# ---------------------------------------------------------------- FreeCAD
def _chains(sh, poly, how):
    from freecad_addon.fc import cam_chain as C

    names, dup = C.window_pick(sh, C.parse_window(poly), how)
    return names, dup, C.curves(sh, names, "on", 0.0, 20.0, mode="window")


@pytest.mark.freecad
def test_fc_window_how_on_bosses():
    """两个凸台（A 在 X10–25，B 在 X50–65，Y10–25，根部 Z10、顶 Z20）上各种判法挑出的边和链"""
    from freecad_addon.fc import cam_chain as C

    sh = _bosses()
    names, dup, cs = _chains(sh, "5 5; 30 30", "in")              # 框住 A：顶边、根部边同一轮廓只留根部
    assert len(names) == 4 and dup == 4 and len(cs) == 1 and cs[0]["closed"] and abs(cs[0]["z"] + 10) < 1e-9
    record(("窗口框内：框住一个凸台成链条数", "window inside: chains around one boss"), len(cs), 1, tol=0, rel=False, unit="")
    names, dup, cs = _chains(sh, "5 5; 30 30", "out")             # 框外：底板外圈（只留最低 Z0）+ 凸台 B
    zs = sorted(round(c["z"], 6) for c in cs)
    assert len(cs) == 2 and all(c["closed"] for c in cs) and zs == [-20.0, -10.0]
    _n, _d, cs = _chains(sh, "20 5; 55 30", "cross")              # 窗口从 A 中间到 B 中间：只有跨过去的 Y 向边
    assert len(cs) == 4 and not any(c["closed"] for c in cs)
    _n, _d, cs = _chains(sh, "20 5; 55 30", "in_cross")           # 再加上框内的竖边 → 两个“U”
    assert len(cs) == 2 and not any(c["closed"] for c in cs)
    _n, _d, cs = _chains(sh, "20 5; 55 30", "out_cross")          # 框外 + 相交：底板外圈 + 两个“U”的另一半
    assert len(cs) == 3 and sum(c["closed"] for c in cs) == 1
    with pytest.raises(C.ChainError, match="判法"):
        C.window_pick(sh, C.parse_window("5 5; 30 30"), "lasso")
    mv = C.moves(sh, _spec([], chain_window="5 5; 30 30", chain_window_how="in"), 20.0, 20.0)
    assert "1 条链" in mv[0]["text"] and "窗口框内 4 条水平边（同一轮廓更高的 4 条没用" in mv[0]["text"]
    with pytest.raises(C.ChainError, match="里没有水平边"):
        C.moves(sh, _spec([], chain_window="30 30; 45 35", chain_window_how="in"), 20.0, 20.0)


@pytest.mark.freecad
def test_fc_op_window_how_calculate():
    """整步：工序写窗口 + 判法 → 选中的边不用；计算没有错误级检查；判法、窗口写错报错"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, m, job, s = _job("chain0353")
    try:
        top, _junk = _boss_box_sel(m.Shape)
        op = CO.add_op(s, "chain", edges=top[:1])
        op.ChainMode, op.ChainSide, op.ChainWindow, op.ChainWindowHow = "window", "outside", "45 5" + chr(0xFF1B) + "70 30", "in"
        CO.regenerate(op)
        txt = json.loads(op.Moves)[0]["text"]
        assert "1 条链" in txt and "窗口框内 4 条水平边" in txt
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        spec = CO._mill_spec(job, op)
        assert spec["chain_window"].endswith("70 30") and spec["chain_window_how"] == "in"
        op.ChainWindowHow = "lasso"
        with pytest.raises(CO.CamObjError, match="判法"):
            CO.regenerate(op)
        op.ChainWindowHow, op.ChainWindow = "in", "0 0; 1 1; 2 2"
        with pytest.raises(CO.CamObjError, match="一条线"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_chain_window_how():
    """界面：“链”页有窗口输入、判法下拉；写了窗口、接链还是“点一条自动接”时，应用后改成窗口框选"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, m, _j, s = _job("chain0353g")
    try:
        top, _junk = _boss_box_sel(m.Shape)
        op = CO.add_op(s, "chain", edges=top[:1])
        pn = GP.edit(op)
        assert pn.chain_win.text() == "" and pn.chain_win_how.count() == 5 and pn.chain_win_how.currentData() == "in"
        pn.chain_side.setCurrentIndex(pn.chain_side.findData("outside"))
        pn.chain_win.setText("5 5; 70 30")
        pn.chain_win_how.setCurrentIndex(pn.chain_win_how.findData("in"))
        assert pn.apply() is True, pn.status.text()
        assert op.ChainMode == "window" and op.ChainWindow == "5 5; 70 30" and op.ChainWindowHow == "in"
        assert "2 条链" in json.loads(op.Moves)[0]["text"]
        pn.chain_win_clear.click()
        assert pn.chain_win.text() == ""
        n0 = len(doc.Objects)
        pn.chain_win_rect.click()                                 # 在视图里画矩形窗口：两个对角点，写进窗口框、不生成草图
        dr = pn._drawer
        assert dr is not None and dr.kind == "rect"
        dr.add((5.3, 5.2))
        assert dr.add((30.0, 30.0)) is None and pn._drawer is None
        assert len(doc.Objects) == n0
        assert tuple(map(float, pn.chain_win.text().split(";")[0].split())) == (5.3, 5.2)
        pn.chain_win_poly.click()
        assert pn._drawer.kind == "polygon"
        pn._drawer.cancel()
        assert pn._drawer is None
        GP._close()
    finally:
        App.closeDocument(doc.Name)
