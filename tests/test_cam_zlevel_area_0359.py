"""ADR-0359：等高精加工按岛排序（对标清单 B4，对照 Fusion Contour 的 Order by Area）；复制工序带上等高精加工参数"""

from __future__ import annotations

import itertools
import json

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import heightfield
from tests.verification import record, record_verdict

BALL = {"kind": "ballend", "d": 6.0}


def _cones(dx):
    """高度场：A 锥 (25,30) 高 20、坡 45°；B 锥 (dx,30) 高 15；dx = 75 两锥分开，dx = 50 两锥在 Z6 以下连成一片"""
    def f(X, Y):
        a = np.maximum(0, 20 - np.hypot(X - 25, Y - 30))
        b = np.maximum(0, 15 - np.hypot(X - dx, Y - 30))
        return np.maximum(a, b)
    M = F.Mesh(heightfield(f, (0, 0), (100, 60), 100))
    c = F.Cutter.from_spec(BALL)
    r = F.contour_finish(M, c, (0, 0), (100, 60), floor=0.0, stepover=1.5, stepdown=2.0, add_cuts=False, flats=False)
    link = 2 * r["stepover"] + r["stepdown"] / np.tan(np.radians(15))
    return r, link


def _who(P, dx):
    """刀路属于哪个锥：A、B，或连起来以后的环 / 底面一圈（AB）"""
    x0, x1 = float(P[:, 0].min()), float(P[:, 0].max())
    if x0 < 25 and x1 > dx:                               # 套住两个锥心
        return "AB"
    return "A" if float(P[:, 0].mean()) < (25 + dx) / 2 else "B"


def _runs(tags):
    return 1 + sum(a != b for a, b in itertools.pairwise(tags))


def _travel(paths):
    return sum(float(np.hypot(*(b[0, :2] - a[-1, :2]))) for a, b in itertools.pairwise(paths))


def test_area_order_two_islands():
    """分开的两个锥：按岛 = A 全部、B 全部、底面一圈（3 段连续）；按层两锥交替 ≥ 10 次；同一批刀路只换顺序；岛内高度不升；空走变少"""
    r, link = _cones(75)
    lvl = r["paths"]
    area, n = F.area_order(lvl, r["z"], link)
    tl, ta = [_who(P, 75) for P in lvl], [_who(P, 75) for P in area]
    assert n == 3 and _runs(ta) == 3 and ta[-1] == "AB"
    assert _runs(tl) >= 10
    key = lambda P: (round(float(P[0, 0]), 6), round(float(P[0, 1]), 6), round(float(P[0, 2]), 6), len(P))
    assert sorted(map(key, lvl)) == sorted(map(key, area))
    for t in ("A", "B"):
        zz = [float(P[0, 2]) for P in area if _who(P, 75) == t]
        assert all(a >= b - 1e-9 for a, b in itertools.pairwise(zz))
    ratio = _travel(area) / _travel(lvl)
    record(("等高精加工按岛排序：两锥件空走 / 按层空走", "Z-level order by area: travel on two-cone part / by-level travel"),
           ratio, 0.0, tol=0.6, rel=False, unit="1", formula="≤ 0.6")
    assert ratio < 0.6


def test_area_order_merge_after_parents():
    """两个锥在根部连成一个环：连起来以后的环都排在两个锥的刀路之后"""
    r, link = _cones(50)
    area, n = F.area_order(r["paths"], r["z"], link)
    tags = [_who(P, 50) for P in area]
    last_single = max(i for i, t in enumerate(tags) if t in ("A", "B"))
    first_merged = min(i for i, t in enumerate(tags) if t == "AB")
    assert n >= 3 and first_merged > last_single
    record_verdict(("等高精加工按岛排序：岛在根部连起来后的环排在两岛之后", "Z-level order by area: merged loops come after both islands"),
                   first_merged > last_single, True)


def _part():
    import FreeCAD as App
    import Part

    base = Part.makeBox(100, 60, 5)
    return base.fuse([Part.makeCone(12, 4, 15, App.Vector(25, 30, 5)), Part.makeCone(10, 4, 10, App.Vector(75, 30, 5))]).removeSplitter()


def _job(name):
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Cones")
    m.Shape = _part()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    return doc, job, CO.setups(job)[0]


@pytest.mark.freecad
def test_fc_zlevel_area_calculate_and_copy():
    """整步：两凸台件等高精加工按岛 → 计算没有错误级检查，注释写“按岛排序”；顺序写错报错；
    复制工序带上等高精加工参数（修之前副本的缓处加层、补刀、顺逆铣、加层最小层深都回到缺省）"""
    import FreeCAD as App

    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO

    doc, job, s = _job("zl0359")
    try:
        op = CO.add_op(s, "zlevel")
        op.StepOver, op.ZOrder = 0.5, "area"
        op.AddCuts, op.FlatCuts, op.CutDir, op.MinStepDown = False, False, "conventional", 0.2
        CO.regenerate(op)
        txt = " ".join(m.get("text", "") for m in json.loads(op.Moves) if m.get("t") == "comment")
        assert "按岛排序" in txt, txt
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        cp = CO.copy_op(op)
        same = all(getattr(cp, k) == getattr(op, k) for k in CO.ZLEVEL_PROPS)
        assert same, {k: (getattr(cp, k), getattr(op, k)) for k in CO.ZLEVEL_PROPS}
        op.ZOrder = "random"
        with pytest.raises(cam_fc.CamFcError, match="顺序只能是"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_zlevel_order():
    """界面：等高精加工页有“顺序”，应用后写进工序、按岛重算"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, _, s = _job("zl0359g")
    try:
        op = CO.add_op(s, "zlevel")
        op.StepOver = 0.5
        pn = GP.edit(op)
        assert pn.zl_order.currentData() == "level"
        pn.zl_order.setCurrentIndex(pn.zl_order.findData("area"))
        assert pn.apply() is True, pn.status.text()
        assert op.ZOrder == "area"
        assert "按岛排序" in " ".join(m.get("text", "") for m in json.loads(op.Moves) if m.get("t") == "comment")
        GP._close()
    finally:
        App.closeDocument(doc.Name)
