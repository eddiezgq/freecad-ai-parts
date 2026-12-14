"""ADR-0244：五轴刀轴控制全套——背离线、固定方向、插值、倾角范围限定；曲面精加工与沿曲线都认，工序窗口“刀轴”页。"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from analysis.cam import fiveaxis as FA
from tests.verification import record

C = np.array([[10.0, 0, 0], [0, 10, 0], [-7, -3, 2], [3, 4, -5]])


def _ang(a, b):
    return FA.angle_deg(np.asarray(a, float), np.asarray(b, float))


def test_away_line_opposite_of_toward_line():
    """背离线 = 指向线反过来，两者所在直线都过线上的最近点"""
    line = ([0, 0, 50], [1, 0, 0])
    T = FA.strategy_axes(C, "toward_line", line=line)
    A = FA.strategy_axes(C, "away_line", line=line)
    assert np.allclose(A, -T)
    for c, a in zip(C, A):
        q = np.array([c[0], 0.0, 50.0])
        assert np.linalg.norm(np.cross(q - c, a)) < 1e-9 and float((c - q) @ a) > 0


def test_fixed_direction_all_same():
    A = FA.strategy_axes(C, "fixed", direction=[0, 1, 1])
    assert np.allclose(A, np.array([0, 1, 1]) / math.sqrt(2))
    with pytest.raises(FA.FiveAxisError):
        FA.strategy_axes(C, "fixed", direction=[0, 0, 0])


def test_interp_keys_and_bisector():
    """插值：关键点处等于关键刀轴；两个关键点正中间等于两刀轴的角平分方向；反向刀轴中点报错"""
    k1, k2 = np.array([0.0, 0, 0]), np.array([20.0, 0, 0])
    a1, a2 = np.array([0.0, 0, 1]), FA._unit([1.0, 0, 1])
    keys = [(k1, a1), (k2, a2)]
    A = FA.strategy_axes([k1, k2, [10.0, 0, 0], [5.0, 0, 0]], "interp", keys=keys)
    assert np.allclose(A[0], a1) and np.allclose(A[1], a2)
    got = _ang(A[2], a1)
    record(("刀轴插值：两关键刀位正中间与第一刀轴夹角", "axis interpolation: midway angle to first key axis"), got, 22.5,
           tol=1e-9, rel=False, unit="°", formula="反距离平方加权、两权相等 → 角平分线，45°/2")
    assert got == pytest.approx(22.5, abs=1e-9)
    assert _ang(A[3], a1) < got                                    # 离 k1 近 → 更靠近 a1
    with pytest.raises(FA.FiveAxisError):
        FA.strategy_axes([[10.0, 0, 0]], "interp", keys=[(k1, a1), (k2, -a1)])
    with pytest.raises(FA.FiveAxisError):
        FA.strategy_axes(C, "interp", keys=[(k1, a1)])


def test_tilt_max_clamps_only_outside():
    """倾角上限 30°：超出的转回 30°（在 Z 与原刀轴的平面里），本来在范围内的一点不动"""
    rng = np.random.default_rng(3)
    A = np.array([FA._unit(v) for v in rng.normal(size=(200, 3)) + [0, 0, 1.2]])
    A = A[A[:, 2] > 0]
    out, st = FA.limit_axes(A, tilt_max=30.0)
    th = np.array([_ang(a, [0, 0, 1]) for a in out])
    record(("刀轴倾角上限 30° 钳位后的最大倾角", "max tilt after 30° clamp"), float(th.max()), 30.0, tol=1e-6, rel=False, unit="°",
           formula="大圆转回上限")
    assert th.max() <= 30.0 + 1e-6
    inside = np.array([_ang(a, [0, 0, 1]) <= 30.0 for a in A])
    assert np.allclose(out[inside], A[inside]) and st["max"] == int((~inside).sum())
    for a, b in zip(A[~inside], out[~inside]):                    # 方位角不变
        assert abs(math.atan2(a[1], a[0]) - math.atan2(b[1], b[0])) < 1e-9


def test_tilt_min_and_normal_max():
    """下限 10°：竖直刀轴往法向的水平分量方向倒 10°；法向夹角上限 15°"""
    n = FA._unit([0.0, 1.0, 2.0])
    out, st = FA.limit_axes([[0, 0, 1.0]], [n], tilt_min=10.0)
    assert _ang(out[0], [0, 0, 1]) == pytest.approx(10.0, abs=1e-9) and out[0][1] > 0 and abs(out[0][0]) < 1e-12
    assert st["min"] == 1
    out, _ = FA.limit_axes([[0, 0, 1.0]], [[0, 0, 1.0]], tilt_min=10.0)          # 法向也竖直：往 +X
    assert out[0][0] > 0
    w = FA._unit([1.0, 0, 0.3])
    out, st = FA.limit_axes([w], [[0, 0, 1.0]], normal_max=15.0)
    assert _ang(out[0], [0, 0, 1]) == pytest.approx(15.0, abs=1e-9) and st["normal"] == 1
    # 冲突：法向 60° 倾斜、刀轴上限 20° → 按上限，计冲突
    nn = FA._unit([math.sin(math.radians(60)), 0, math.cos(math.radians(60))])
    out, st = FA.limit_axes([nn], [nn], tilt_max=20.0, normal_max=10.0)
    assert _ang(out[0], [0, 0, 1]) == pytest.approx(20.0, abs=1e-9) and st["conflict"] == 1
    assert "冲突" in FA.limit_text(st)
    with pytest.raises(FA.FiveAxisError):
        FA.limit_axes([[0, 0, 1.0]], tilt_min=30, tilt_max=20)
    with pytest.raises(FA.FiveAxisError):
        FA.strategy_axes(C, "sideways")


# ---------------------------------------------------------------- FreeCAD
def _cap_job(doc):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    box = Part.makeBox(60, 60, 20)
    sph = Part.makeSphere(60.0, App.Vector(30, 30, -35))
    cap = sph.common(Part.makeBox(60, 60, 5, App.Vector(0, 0, 20)))
    m = doc.addObject("Part::Feature", "Part")
    m.Shape = box.fuse(cap).removeSplitter()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
    job.ToolLengths = json.dumps({"EM10": 120, "BN6": 110})
    face = next(f"Face{i + 1}" for i, f in enumerate(m.Shape.Faces) if f.Surface.__class__.__name__ == "Sphere")
    return m, job, face


def _feeds(op):
    return [x for x in json.loads(op.Moves) if x["t"] == "feed"]


@pytest.mark.freecad
def test_surface_fixed_and_limited_axes():
    """球冠曲面精加工：固定方向 → 进给刀轴全相同；指向高处一点 + 倾角上限 8° → 进给刀轴都在 8° 以内，计算无错误、不过切"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc = App.newDocument("ax0244s")
    try:
        m, job, face = _cap_job(doc)
        op = P.FiveOpCommand("surface5").run(m, [face])
        op.Vc, op.Feed = op.Vc or 150.0, op.Feed or 0.04
        op.AvoidCollision, op.StepOver, op.PoleMin = False, 0.5, 0.0   # 测刀轴，不测避碰、不让奇异点（让开会再倒刀轴）；行距放大省时间
        op.AxisMode, op.AxisRef = "fixed", "[0, 0.2, 1]"
        CO.regenerate(op)
        fd = _feeds(op)
        want = FA._unit([0, 0.2, 1])
        assert fd and all(np.allclose(x["axis"], want, atol=1e-6) for x in fd)
        op.AxisMode, op.AxisRef, op.TiltMax = "away_point", "[30, 30, -35]", 8.0      # 背离球心 = 法向（最大约 24°）
        CO.regenerate(op)
        fd = _feeds(op)
        assert fd and max(_ang(x["axis"], [0, 0, 1]) for x in fd) <= 8.0 + 1e-4
        assert "倾角上限" in op.Reason
        CO.confirm(op)
        r = CO.calculate(job)
        p = r["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert not any("过切" in c["text"] for c in p["checks"] if c["level"] == "error")
        op.AxisMode, op.AxisRef = "interp", "[[0, 0, 0]]"
        with pytest.raises(CO.CamObjError):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_curve_away_line_tilts_outward():
    """凸台顶边沿曲线：背离凸台轴线 + 倾角上限 20° → 刀轴水平分量朝外、倾角 20°、球心不动"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc = App.newDocument("ax0244c")
    try:
        m = doc.addObject("Part::Feature", "Part")
        m.Shape = Part.makeBox(60, 60, 20).fuse(Part.makeCylinder(15, 10, App.Vector(30, 30, 20))).removeSplitter()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
        job.ToolLengths = json.dumps({"BN6": 110})
        e = next(f"Edge{i + 1}" for i, ed in enumerate(m.Shape.Edges)
                 if ed.Curve.__class__.__name__ == "Circle" and abs(ed.Vertexes[0].Point.z - 30) < 1e-9)
        op = P.FiveOpCommand("curve5").run(m, [e])
        op.Vc, op.Feed = op.Vc or 150.0, op.Feed or 0.04
        CO.regenerate(op)
        base = _feeds(op)
        op.AxisMode, op.AxisRef, op.TiltMax = "away_line", "[[30, 30, 0], [0, 0, 1]]", 20.0
        CO.regenerate(op)
        fd = _feeds(op)
        R = 3.0
        cz = max(x["z"] for x in base if x["z"] < 0) + R                      # 原来刀轴竖直：球心 = 刀尖 + R
        cut = [x for x in fd if x["z"] < 1.0]                                  # 切削刀位（进退刀点在上面）
        assert cut and len(cut) == len([x for x in base if x["z"] < 0])
        for x in fd:
            a = np.array(x["axis"])
            assert _ang(a, [0, 0, 1]) == pytest.approx(20.0, abs=1e-4)
            assert float(a[:2] @ np.array([x["x"] - 30.0, x["y"] - 30.0])) > 0      # 往外倒
        for x in cut:                                                          # 球心不动：还在 R15 的圆上、高度不变
            c = np.array([x["x"], x["y"], x["z"]]) + R * np.array(x["axis"])
            assert math.hypot(c[0] - 30.0, c[1] - 30.0) == pytest.approx(15.0, abs=1e-6)
            assert c[2] == pytest.approx(cz, abs=1e-6)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_panel_axis_tab_writes_and_regenerates():
    """工序窗口“刀轴”页：改成固定方向 + 上限，应用后属性写回、刀路重算；参考没填报错不改"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc = App.newDocument("ax0244p")
    doc.UndoMode = 1
    try:
        m, _job, face = _cap_job(doc)
        op = P.FiveOpCommand("surface5").run(m, [face])
        op.Vc, op.Feed = op.Vc or 150.0, op.Feed or 0.04
        op.AvoidCollision, op.StepOver = False, 0.5
        CO.regenerate(op)
        panel = P.OpPanel(op)
        names = [panel.tabs.tabText(i) for i in range(panel.tabs.count())]
        assert any("刀轴" in n or "axis" in n.lower() for n in names)
        panel.ax_mode.setCurrentIndex(panel.ax_mode.findData("fixed"))
        assert not panel.ax_lead.isEnabled() and panel.ax_ref.isEnabled()
        panel.ax_ref.setText("")
        assert not panel.apply() and op.AxisMode == ""
        panel.ax_ref.setText("[0, 0.1, 1]")
        panel.ax_tmax.setValue(8.0)                                    # 固定方向 5.7°，在上限以内
        panel.ax_pole.setValue(0.0)                                     # 不让奇异点（让开会再倒刀轴）
        assert panel.apply(), panel.status.text()
        assert op.AxisMode == "fixed" and op.TiltMax == 8.0 and op.PoleMin == 0.0
        fd = _feeds(op)
        assert fd and all(np.allclose(x["axis"], FA._unit([0, 0.1, 1]), atol=1e-6) for x in fd)
    finally:
        App.closeDocument(doc.Name)
