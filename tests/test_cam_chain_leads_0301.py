"""ADR-0301：按链铣轮廓的切入切出圆弧——在空的一边与路径相切、每层在圆弧起点下刀；碰零件自动缩小半径，还碰就直插"""

import json
import math

import pytest

from analysis.cam import paths as P


def _feeds(mv):
    return [m for m in mv if m.get("t") == "feed"]


# ---------------------------------------------------------------- 纯函数
def test_leads_geometry_closed_square():
    """顺时针方形刀心路径（空的一边在左 = 外边）、r = 3：S = P + r·n0 − r·t0，切入弧在 P 与路径相切；切出到 E + r·n1 + r·t1"""
    sq = [(0, 0), (0, 10), (10, 10), (10, 0), (0, 0)]       # 顺时针：起点切线 t0 = +Y，左法向 n0 = −X
    lin, lout = P.chain_leads(sq, 3.0)
    assert len(lin) == 18 and len(lout) == 18
    assert lin[0] == pytest.approx((-3.0, -3.0))
    c0 = (-3.0, 0.0)
    assert all(math.dist(q, c0) == pytest.approx(3.0) for q in lin)
    assert lin[-1][0] < 0 and lin[-1][1] < 0 and lin[-1][1] > -0.5     # 最后一点就在 P 前面、P 左边
    # 终点 E = (0, 0)，终点切线 t1 = −X，左法向 n1 = −Y → Q = (0, 0) + 3·(0, −1) + 3·(−1, 0)
    assert lout[-1] == pytest.approx((-3.0, -3.0))
    assert all(math.dist(q, (0.0, -3.0)) == pytest.approx(3.0) for q in lout)
    assert P.chain_leads(sq, 0.0) == ([], [])


def test_contour_with_leads_layers():
    """开放直线链、两层、r = 2：每层在 S 下刀（进给 = 下刀进给）→ 圆弧 → 链 → 圆弧 → 抬到顶 + 2；最后抬到顶 + 5"""
    c = {"pts": [(0, 0), (20, 0)], "closed": False, "z": -4.0, "lead_r": 2.0}
    mv = P.chain_contour([c], 0.0, 2.0, 500, 100)
    f = _feeds(mv)
    plunges = [m for m in f if m["f"] == 100]
    assert [round(m["z"], 6) for m in plunges] == [-2.0, -4.0]
    assert all((m["x"], m["y"]) == pytest.approx((-2.0, 2.0)) for m in plunges)     # S = P + r·n0 − r·t0，n0 = +Y
    ends = [m for m in mv if m["t"] == "rapid" and m["z"] == pytest.approx(2.0) and (m["x"], m["y"]) == pytest.approx((22.0, 2.0))]
    assert len(ends) == 2                                                          # 每层切出到 Q = (22, 2) 抬刀
    per = len(f) // 2
    assert per == 1 + 17 + 2 + 18
    assert mv[-1]["t"] == "rapid" and mv[-1]["z"] == pytest.approx(5.0)


def test_contour_without_lead_r_unchanged():
    """不带 lead_r（或为 0）：刀路与 ADR-0300 一模一样"""
    sq = [(0, 0), (0, 10), (10, 10), (10, 0)]
    a = P.chain_contour([{"pts": sq, "closed": True, "z": -6.0}], 2.0, 3.0, 600, 200)
    b = P.chain_contour([{"pts": sq, "closed": True, "z": -6.0, "lead_r": 0.0}], 2.0, 3.0, 600, 200)
    assert a == b


# ---------------------------------------------------------------- FreeCAD
def _pocket(w):
    """60×40×20 方块，顶面挖一个封闭的 20 × w × 8 的槽（x 20–40、y 14 起）"""
    import FreeCAD as App
    import Part

    return Part.makeBox(60, 40, 20).cut(Part.makeBox(20, w, 8, App.Vector(20, 14, 12)))


def _edge(shape, pred):
    return next(f"Edge{i + 1}" for i, e in enumerate(shape.Edges) if pred(e.BoundBox))


def _floor_left(b):
    return abs(b.ZMin - 12) < 1e-6 and b.ZLength < 1e-6 and abs(b.XMin - 20) < 1e-6 and b.XLength < 1e-6


def _section_clear(shape, pts, z, r):
    import FreeCAD as App
    import Part

    ws = shape.slice(App.Vector(0, 0, 1), z)
    for x, y in pts:
        v = App.Vector(x, y, z)
        assert not shape.isInside(v, 1e-7, True)
        assert min(w.distToShape(Part.Vertex(v))[0] for w in ws) >= r - 0.01


def _spec(shape, side="inside", **kw):
    return {"edges": [_edge(shape, _floor_left)], "tool": {"diameter_mm": 6.0}, "feed_mm_min": 600, "plunge_mm_min": 200,
            "step_down_mm": 4.0, "chain_side": side, **kw}


@pytest.mark.freecad
def test_fc_closed_pocket_start_mid_and_shrink():
    """封闭槽里边：起点挪到最长一段中点、圆弧照刀具半径加（槽宽 12）；槽宽 8 → 半径缩到 1.5；槽宽 6.4 → 直插、注释写明；
    圆弧刀心点到零件截面的距离 ≥ 刀具半径"""
    from freecad_addon.fc import cam_chain as C

    for w, r_want in ((12.0, 3.0), (8.0, 1.5), (6.4, 0.0)):
        sh = _pocket(w)
        mv = C.moves(sh, _spec(sh), 20.0, 20.0)
        f = _feeds(mv)
        deep = [m for m in f if abs(m["z"] + 8) < 1e-6]
        if r_want:
            assert "直插" not in mv[0]["text"]
            S = (deep[0]["x"], deep[0]["y"])
            assert S == pytest.approx((30.0 + r_want, 14 + w - 3 - r_want))      # 起点 = 上边中点 (30, 14 + w − 3)，走 −X
            _section_clear(sh, [(m["x"], m["y"]) for m in deep[:18] + deep[-18:]], 12.05, 3.0)
        else:
            assert "第 1 条链切入切出圆弧会碰零件，改成直插" in mv[0]["text"]
            assert len(deep) < 36


@pytest.mark.freecad
def test_fc_lead_off_same_as_0300():
    """ChainLead 关：刀路与 ADR-0300（不带圆弧）一样"""
    from freecad_addon.fc import cam_chain as C

    sh = _pocket(12.0)
    off = C.moves(sh, _spec(sh, chain_lead=False), 20.0, 20.0)
    cs = C.curves(sh, _spec(sh)["edges"], "inside", 3.0, 20.0)
    assert off == P.chain_contour(cs, 20.0, 4.0, 600, 200, note=off[0]["text"])


@pytest.mark.freecad
def test_fc_op_and_panel(monkeypatch):
    """整步：加按链铣轮廓工序（封闭槽底边），刀路带圆弧、计算无错误级检查；面板“链”页关掉圆弧、应用 → 写回、刀路变短"""
    import os

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("leads0301")
    doc.UndoMode = 1
    try:
        m = doc.addObject("Part::Feature", "Pocket")
        m.Shape = _pocket(24.0)
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        s = CO.setups(job)[0]
        op = CO.add_op(s, "chain", edges=[_edge(m.Shape, _floor_left)])
        op.ChainSide = "inside"
        CO.regenerate(op)
        assert op.ChainLead is True and op.ChainLeadR == 0.0
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        n_on = len(_feeds(json.loads(op.Moves)))
        if os.environ.get("DISPLAY"):
            import FreeCADGui

            FreeCADGui.showMainWindow()
            from freecad_addon.gui import cam_tree_panels as PN

            pn = PN.edit(op)
            assert pn.chain_lead.isChecked()
            pn.chain_lead.setChecked(False)
            assert pn.apply() is True, pn.status.text()
            assert op.ChainLead is False
            assert len(_feeds(json.loads(op.Moves))) < n_on
            PN._close()
    finally:
        App.closeDocument(doc.Name)
