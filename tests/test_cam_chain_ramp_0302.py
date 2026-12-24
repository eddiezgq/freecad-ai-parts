"""ADR-0302：按链铣轮廓的斜线下刀——封闭链沿轮廓螺旋一路斜下、开放链每层来回之字；斜度不超过设定角"""

import json
import math
from itertools import pairwise

import pytest

from analysis.cam import paths as P
from analysis.cam.paths import CamError

TAN2 = math.tan(math.radians(2.0))


def _feeds(mv):
    return [m for m in mv if m.get("t") == "feed"]


def _slopes(f):
    """相邻进给刀位：(水平距离, 下降量)"""
    return [(math.dist((a["x"], a["y"]), (b["x"], b["y"])), a["z"] - b["z"]) for a, b in pairwise(f)]


# ---------------------------------------------------------------- 纯函数
def test_closed_spiral_no_retract_and_slope():
    """方形封闭链（周长 80）、深 6、每层 2、角 2°：z 一路不升、斜度 ≤ tan 2°、最后一整圈平在底、中途不抬刀"""
    sq = [(0, 0), (0, 20), (20, 20), (20, 0)]
    mv = P.chain_contour([{"pts": sq, "closed": True, "z": -6.0, "ramp_deg": 2.0}], 0.0, 2.0, 600, 200)
    f = _feeds(mv)
    assert f[0]["z"] == pytest.approx(0.0) and f[0]["f"] == 200          # 只在毛坯顶面下刀一次（刀还没碰料）
    assert min(m["z"] for m in f) == pytest.approx(-6.0)
    for d, dz in _slopes(f):
        assert dz >= -1e-9
        if d > 1e-9:
            assert dz / d <= TAN2 + 1e-9
    assert all(m["z"] == pytest.approx(-6.0) for m in f[-4:])               # 最后一整圈（4 段）平在底
    assert (f[-1]["x"], f[-1]["y"]) == pytest.approx((0.0, 0.0))
    body = mv[mv.index(f[0]):mv.index(f[-1])]
    assert not [m for m in body if m["t"] == "rapid"]                       # 中途没有抬刀


def test_closed_spiral_multi_laps_when_steep():
    """周长太短一圈降不下一层（周长 8、每层 2、角 2°）：一层用多圈，斜度仍 ≤ tan 2°"""
    sq = [(0, 0), (0, 2), (2, 2), (2, 0)]
    f = _feeds(P.chain_contour([{"pts": sq, "closed": True, "z": -2.0, "ramp_deg": 2.0}], 0.0, 2.0, 600, 200))
    assert all(dz / d <= TAN2 + 1e-9 for d, dz in _slopes(f) if d > 1e-9)
    assert len(f) > 4 * math.ceil(2 / (8 * TAN2))


def test_open_zigzag_layers():
    """开放直线链（长 40）、深 4、每层 2、角 2°：每层从上一层高度（第一层 = 毛坯顶面）在起点开始，之字回到起点正好到本层，再走整条链"""
    mv = P.chain_contour([{"pts": [(0, 0), (40, 0)], "closed": False, "z": -4.0, "ramp_deg": 2.0}], 0.0, 2.0, 600, 200)
    f = _feeds(mv)
    plunges = [m for m in f if m["f"] == 200]
    assert [round(m["z"], 6) for m in plunges] == [0.0, -2.0]                # 下到上一层高度，不直接扎到本层
    for d, dz in _slopes(f):
        if d > 1e-9:
            assert dz / d <= TAN2 + 1e-9
    for z in (-2.0, -4.0):
        at = [i for i, m in enumerate(f) if m["z"] == pytest.approx(z)]
        assert (f[at[0]]["x"], f[at[0]]["y"]) == pytest.approx((0.0, 0.0))  # 到本层时回到起点
        assert f[at[0] + 1]["x"] == pytest.approx(40.0)                     # 然后走整条链


def test_leads_with_ramp_closed_once():
    """封闭链带切入圆弧 + 斜线下刀：只在开头（毛坯顶面高度）切入一次、结尾（底）切出一次"""
    sq = [(0, 0), (0, 20), (20, 20), (20, 0)]
    mv = P.chain_contour([{"pts": sq, "closed": True, "z": -6.0, "ramp_deg": 2.0, "lead_r": 3.0}], 0.0, 2.0, 600, 200)
    f = _feeds(mv)
    assert len([m for m in f if m["f"] == 200]) == 1
    assert all(m["z"] == pytest.approx(0.0) for m in f[:19])                 # 下刀点 + 17 个圆弧点 + 起点 P，都在顶面
    assert all(m["z"] == pytest.approx(-6.0) for m in f[-18:])               # 切出圆弧在底
    _lin, lout = P.chain_leads(sq + [sq[0]], 3.0)
    assert (f[-1]["x"], f[-1]["y"]) == pytest.approx(lout[-1])


def test_ramp_default_unchanged_and_bad_angle():
    """不带 ramp_deg：与 ADR-0301 一样；总深 0 不斜下；角度越界报错"""
    sq = [(0, 0), (0, 10), (10, 10), (10, 0)]
    a = P.chain_contour([{"pts": sq, "closed": True, "z": -6.0, "lead_r": 2.0}], 2.0, 3.0, 600, 200)
    b = P.chain_contour([{"pts": sq, "closed": True, "z": -6.0, "lead_r": 2.0, "ramp_deg": 0.0}], 2.0, 3.0, 600, 200)
    assert a == b
    c = P.chain_contour([{"pts": sq, "closed": True, "z": 2.0}], 2.0, 3.0, 600, 200)
    d = P.chain_contour([{"pts": sq, "closed": True, "z": 2.0, "ramp_deg": 2.0}], 2.0, 3.0, 600, 200)
    assert c == d
    with pytest.raises(CamError, match="0–30"):
        P.chain_contour([{"pts": sq, "closed": True, "z": -6.0, "ramp_deg": 45.0}], 2.0, 3.0, 600, 200)


# ---------------------------------------------------------------- FreeCAD
def _step_part():
    """60×40×20 方块，右后角挖去 20×15×8 的台阶（ADR-0300 的例子）"""
    import FreeCAD as App
    import Part

    return Part.makeBox(60, 40, 20).cut(Part.makeBox(20, 15, 8, App.Vector(40, 25, 12)))


def _root(shape):
    return next(f"Edge{i + 1}" for i, e in enumerate(shape.Edges)
                if abs(e.BoundBox.ZMin - 12) < 1e-6 and e.BoundBox.ZLength < 1e-6
                and abs(e.BoundBox.XMin - 40) < 1e-6 and e.BoundBox.XLength < 1e-6)


@pytest.mark.freecad
def test_fc_op_ramp_and_panel():
    """整步：台阶根部开放链、开斜线下刀：计算无错误级检查，没有竖直扎到最深一层的进给；面板“链”页有斜线下刀勾选和角度，应用后写回"""
    import os

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("ramp0302")
    doc.UndoMode = 1
    try:
        m = doc.addObject("Part::Feature", "Step")
        m.Shape = _step_part()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        s = CO.setups(job)[0]
        op = CO.add_op(s, "chain", edges=[_root(m.Shape)])
        assert op.ChainRamp is False and op.ChainRampDeg == pytest.approx(2.0)
        op.ChainRamp = True
        CO.regenerate(op)
        mv = [x for x in json.loads(op.Moves) if x["t"] in ("rapid", "feed")]
        zmin = min(x["z"] for x in _feeds(mv))
        assert zmin == pytest.approx(-8.0)
        vert = [b for a, b in pairwise(mv) if b["t"] == "feed" and math.dist((a["x"], a["y"]), (b["x"], b["y"])) < 1e-9
                and b["z"] < a["z"] - 1e-9]
        assert vert and all(b["z"] > zmin + 1e-6 for b in vert)
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        op.ChainRampDeg = 40.0
        with pytest.raises(CO.CamObjError, match="0–30"):
            CO.regenerate(op)
        op.ChainRampDeg = 2.0
        if os.environ.get("DISPLAY"):
            import FreeCADGui

            FreeCADGui.showMainWindow()
            from freecad_addon.gui import cam_tree_panels as PN

            pn = PN.edit(op)
            assert pn.chain_ramp.isChecked()
            pn.chain_ramp_deg.setValue(5.0)
            pn.chain_ramp.setChecked(False)
            assert pn.apply() is True, pn.status.text()
            assert op.ChainRamp is False and op.ChainRampDeg == pytest.approx(5.0)
            PN._close()
    finally:
        App.closeDocument(doc.Name)
