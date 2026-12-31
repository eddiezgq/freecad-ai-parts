"""ADR-0370：混合精加工——两条引导线之间渐变（沿）或横跨（对标清单 B9，对照 Mastercam Blend）"""

from __future__ import annotations

import itertools
import json
import math

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.verification import record


def _circle(r, n=181, phase=0.0, cw=False):
    t = np.linspace(0, 2 * math.pi, n) + phase
    if cw:
        t = t[::-1]
    return np.column_stack([r * np.cos(t), r * np.sin(t)])


def test_along_open_lines_auto_orient():
    """两条平行线（Y0 与 Y40，第二条故意反着画）、行距 2：21 条，第 k 条就是 Y = 2k 的直线，往复；第二条方向自动对齐（不交叉）"""
    c0 = np.array([[0.0, 0.0], [60.0, 0.0]])
    c1 = np.array([[60.0, 40.0], [0.0, 40.0]])
    out = F.blend_curves(c0, c1, 2.0, mode="along")
    assert len(out) == 21
    for k, L in enumerate(out):
        assert np.allclose(L[:, 1], 2.0 * k, atol=1e-9)
        assert np.ptp(L[:, 0]) == pytest.approx(60.0)
        assert (L[-1, 0] > L[0, 0]) == (k % 2 == 0)          # 往复
    record(("混合精加工：两条平行引导线之间相邻两条的行距误差", "blend: stepover error between two parallel guides"),
           max(abs(float(b[0, 1] - a[0, 1]) - 2.0) for a, b in itertools.pairwise(out)), 0.0, tol=1e-9, rel=False, unit="mm")


def test_along_closed_circles_concentric_rings():
    """R10 逆时针、R30 顺时针且起点错开：同向、起点对齐后渐变成同心圆——11 圈，每圈半径恒定（= 10 + 2k），方向都一样（封闭线不往复）"""
    out = F.blend_curves(_circle(10.0), _circle(30.0, phase=1.3, cw=True), 2.0, mode="along")
    assert len(out) == 11
    dev = 0.0
    for k, L in enumerate(out):
        r = np.hypot(L[:, 0], L[:, 1])
        dev = max(dev, float(np.abs(r - (10 + 2 * k)).max()))
        area = 0.5 * float(np.sum(L[:-1, 0] * L[1:, 1] - L[1:, 0] * L[:-1, 1]))
        assert area > 0                                      # 都逆时针
    record(("混合精加工：两同心圆之间的中间圈半径误差", "blend: radius error of intermediate rings between concentric circles"),
           dev, 0.0, tol=0.02, rel=False, unit="mm", formula="R10 → R30，行距 2，中间圈 R = 10 + 2k")
    assert dev <= 0.02


def test_across_lines_and_3d_spacing():
    """横跨：Y0 与 Y40 两条线之间，31 条 X = 2k 的横线，每条长 40、往复；
    给刀尖高度 z = x（45° 斜面）时按三维距离排：相邻两条 X 间距 ≤ 2·cos45° ≈ 1.414（XY 上排会超行距 √2 倍），各档一样宽（不留薄片）"""
    c0 = np.array([[0.0, 0.0], [60.0, 0.0]])
    c1 = np.array([[0.0, 40.0], [60.0, 40.0]])
    out = F.blend_curves(c0, c1, 2.0, mode="across")
    assert len(out) == 31
    xs = [float(L[0, 0]) for L in out]
    assert np.allclose(np.diff(xs), 2.0, atol=1e-6)
    assert all(abs(float(np.ptp(L[:, 1])) - 40.0) < 1e-9 for L in out)
    assert out[0][0, 1] < out[0][-1, 1] and out[1][0, 1] > out[1][-1, 1]
    tilt = F.blend_curves(c0, c1, 2.0, mode="across", zfun=lambda P: P[:, 0])
    d = np.diff([float(L[0, 0]) for L in tilt])
    lim = 2.0 / math.sqrt(2.0)
    assert d.max() <= lim * 1.01 and d.min() >= 0.95 * lim and np.ptp(d) < 0.02 * lim   # 60 ÷ 1.414 = 42.4 档 → 匀成 43 档、各 1.395


def test_errors():
    line = np.array([[0.0, 0.0], [10.0, 0.0]])
    with pytest.raises(ValueError, match="都开口或都封闭"):
        F.blend_curves(line, _circle(5.0), 1.0)
    with pytest.raises(ValueError, match="方式只能是"):
        F.blend_curves(line, line + [0, 5], 1.0, mode="zigzag")
    with pytest.raises(ValueError, match="都要有长度"):
        F.blend_curves([[0.0, 0.0]], line, 1.0)


def _dome():
    import FreeCAD as App
    import Part

    blk = Part.makeBox(80, 60, 20)
    return blk.common(Part.makeSphere(60, App.Vector(40, 30, -40))).removeSplitter()


def _job(name, mode="along"):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Dome")
    m.Shape = _dome()
    s1 = doc.addObject("Sketcher::SketchObject", "Guide1")
    s1.addGeometry(Part.LineSegment(App.Vector(15, 10, 0), App.Vector(65, 10, 0)))
    s2 = doc.addObject("Sketcher::SketchObject", "Guide2")
    s2.addGeometry(Part.ArcOfCircle(Part.Circle(App.Vector(40, 20, 0), App.Vector(0, 0, 1), 30.0), 0.6, math.pi - 0.6))
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
    with pytest.raises(CO.CamObjError, match="两个草图"):
        CO.add_op(CO.setups(job)[0], "blend", sketches=[s1])
    op = CO.add_op(CO.setups(job)[0], "blend", sketches=[s1, s2])
    op.BlendMode = mode
    return doc, job, op, (s1, s2)


@pytest.mark.freecad
@pytest.mark.parametrize("mode", ["along", "across"])
def test_fc_blend_end_to_end(mode):
    """穹顶件（R60 球冠）上，直线与圆弧两条引导线之间混合：刀尖高度与解析解（球头刀心在 R60 + r 球上）差 ≤ 0.02，
    计算没有错误级检查，注释写了方式；复制工序带上引导线与方式；少一个草图报错"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, job, op, sks = _job(f"bl0370_{mode}", mode)
    try:
        op.StepOver = 0.25                                   # 行距占刀径的比例（Ø6 → 1.5 mm）
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        txt = " ".join(x.get("text", "") for x in mv if x.get("t") == "comment")
        assert ("沿引导线渐变" if mode == "along" else "横跨两条引导线") in txt, txt
        t = next(t for t in CO._lib(job)["tools"] if t["id"] == op.ToolId)
        r = float(t["diameter_mm"]) / 2
        cuts = [x for x in mv if x.get("t") == "feed" and not x.get("lead") and not x.get("entry")]   # 下刀点、切入切出本来就离开曲面
        assert len(cuts) > 100
        # 动作的 Z 以零件顶（Z20）为 0；球头刀心在 R60 + r 球上 → 刀尖 = −40 + √((60 + r)² − ρ²) − r
        err = max(abs((x["z"] + 20.0) - (-40 + math.sqrt((60 + r) ** 2 - (x["x"] - 40) ** 2 - (x["y"] - 30) ** 2) - r)) for x in cuts)
        record((f"混合精加工（{mode}）：穹顶上刀尖高度与解析解最大差", f"blend ({mode}): tool-tip height vs analytic on dome"),
               err, 0.0, tol=0.02, rel=False, unit="mm")
        assert err <= 0.02
        ys = [x["y"] for x in cuts]
        assert min(ys) < 12 and max(ys) > 40                 # 从直线（Y10）一直铺到圆弧（顶 Y50）
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        cp = CO.copy_op(op)
        assert list(cp.ProjectSketches) == list(sks) and cp.BlendMode == mode
        op.ProjectSketches = [sks[0]]
        with pytest.raises(CO.CamObjError, match="两个草图"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_blend_tab():
    """界面：混合精加工页有两个草图按钮、方式下拉框，应用后写进工序"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.gui import cam_tree_panels as GP

    doc, _, op, sks = _job("bl0370g")
    try:
        pn = GP.edit(op)
        assert pn.pj_sk == list(sks) and pn.bl_mode.currentData() == "along"
        pn.bl_mode.setCurrentIndex(pn.bl_mode.findData("across"))
        assert pn.apply() is True, pn.status.text()
        assert op.BlendMode == "across"
        GP._close()
    finally:
        App.closeDocument(doc.Name)
