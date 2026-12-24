"""ADR-0303：面铣回字形转角倒圆 + 行距上限（对标清单 A1）"""
import math
from itertools import pairwise

import numpy as np
import pytest

from freecad_addon.fc import cam_fc
from tests.test_cam_face_patterns_0285 import BOX, SPEC, _outside, _sim

SP = {**SPEC, "pattern": "spiral", "finish_step_mm": 0.0}


def _turns(lp):
    """一圈里相邻两段的转角（度）"""
    out = []
    for a, b, c in zip(lp, lp[1:], lp[2:], strict=False):
        u, v = (b[0] - a[0], b[1] - a[1]), (c[0] - b[0], c[1] - b[1])
        out.append(abs(math.degrees(math.atan2(u[0] * v[1] - u[1] * v[0], u[0] * v[0] + u[1] * v[1]))))
    return out


def test_rmax_standard():
    """上限公式：R = 25、行距 35 → ρ ≤ ((1+√2)·25 − √2·35)/(√2−1) × 0.98 ≈ 25.69；行距 = (1+√2)/√2·R 时为 0"""
    from tests.verification import record

    r = cam_fc.face_corner_rmax(50.0, 35.0)
    exp = ((1 + math.sqrt(2)) * 25 - math.sqrt(2) * 35) / (math.sqrt(2) - 1) * 0.98
    assert r == pytest.approx(exp)
    record(("面铣回字形转角半径上限（φ50、行距 35）", "Face offset-pattern corner radius limit (φ50, stepover 35)"),
           r, exp, tol=1e-9, rel=False, unit="mm", formula="((1+√2)R − √2·step)/(√2−1) × 0.98")
    assert cam_fc.face_corner_rmax(50.0, (1 + math.sqrt(2)) / math.sqrt(2) * 25) == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize("cr", [5.0, 20.0, 100.0])
def test_rounded_loops_cover_and_smooth(cr):
    """120 × 100、φ50、行距 70 %：转角倒圆后照样全部铣到 0；每圈顺时针、圈内转角每步 ≤ 5°（没有尖角）、
    圆角半径 = min(给定, 上限, 半宽 / 半高)；从毛坯外下刀"""
    mv = cam_fc.face_moves({**SP, "corner_r_mm": cr}, BOX, 2.0)
    assert float(np.abs(_sim(mv)).max()) < 0.01
    plunges = [b for a, b in pairwise(mv) if b["t"] == "feed" and b["z"] < a["z"] - 1e-9]
    assert plunges and all(_outside(p) for p in plunges)
    loops = cam_fc._face_spiral(*BOX, 50.0, 35.0, cr)
    rmax = cam_fc.face_corner_rmax(50.0, 35.0)
    for lp in loops[:-1]:
        assert sum(a[0] * b[1] - b[0] * a[1] for a, b in pairwise(lp)) < 0
        assert lp[0] == lp[-1]
        assert max(_turns(lp + [lp[1]])) <= 5.0 + 1e-6
        xs, ys = [p[0] for p in lp], [p[1] for p in lp]
        a, b, c, e = min(xs), min(ys), max(xs), max(ys)
        r = min(cr, rmax, (c - a) / 2, (e - b) / 2)
        assert lp[0] == pytest.approx((a, b + r))
        far = min(math.dist(p, (a, b)) for p in lp)     # 左下角到路径最近 = √2·r − r
        assert far == pytest.approx((math.sqrt(2) - 1) * r, abs=0.02 * r + 1e-6)


def test_bound_is_needed(monkeypatch):
    """上限放大 1.3 倍就在角上留料：公式不是随便取的"""
    f = cam_fc.face_corner_rmax
    monkeypatch.setattr(cam_fc, "face_corner_rmax", lambda d, s: f(d, s) * 1.3)
    assert float(np.abs(_sim(cam_fc.face_moves({**SP, "corner_r_mm": 100.0}, BOX, 2.0))).max()) > 1.0


def test_default_unchanged_and_step_cap():
    """不填转角半径刀路与原来一样；行距 90 %（原来四角留整层料）按 85.3 % 走、铣满"""
    assert cam_fc.face_moves({**SP, "corner_r_mm": 0.0}, BOX, 2.0) == cam_fc.face_moves(SP, BOX, 2.0)
    for so in (90, 100):
        mv = cam_fc.face_moves({**SP, "step_over_pct": so}, BOX, 2.0)
        assert float(np.abs(_sim(mv)).max()) < 0.01
    loops = cam_fc._face_spiral(*BOX, 50.0, 45.0)
    ins = [lp[0][0] for lp in loops[:-1]]
    assert all(b - a == pytest.approx(cam_fc.FACE_SPIRAL_MAX_STEP * 50.0) for a, b in pairwise(ins))


@pytest.mark.freecad
def test_fc_op_corner_and_panel():
    """FreeCAD：面铣工序回字形 + 转角半径 10 写进刀路规格、整件计算出程序无错误；负数报错；面板“连接”页能改"""
    import os
    from pathlib import Path

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_cam_finish3d_ui_0173 import _cavity

    doc = App.newDocument("face0303")
    doc.UndoMode = 1
    try:
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)   # 库里没有面铣刀：面铣用最大的平底刀
        job.StockTop = 1.0
        s = CO.setups(job)[0]
        op = CO.add_op(s, "face")
        assert op.FaceCornerR == pytest.approx(0.0)
        op.FacePattern = "spiral"
        op.FaceCornerR = 10.0
        assert CO._mill_spec(job, op)["corner_r_mm"] == pytest.approx(10.0)
        pk = CO.add_op(s, "pocket")
        for o in (op, pk):
            CO.confirm(o)
        res = CO.calculate(job)
        p = res["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        op.FaceCornerR = -1.0
        with pytest.raises(CO.CamObjError, match="转角半径"):
            CO._mill_spec(job, op)
        op.FacePattern = "zigzag"
        op.FaceCornerR = 10.0
        assert "corner_r_mm" not in CO._mill_spec(job, op)      # 只有回字形用
        op.FacePattern = "spiral"
        if os.environ.get("DISPLAY"):
            import FreeCADGui

            FreeCADGui.showMainWindow()
            from freecad_addon.gui import cam_tree_panels as PN

            pn = PN.edit(op)
            assert pn.fc_cr.value() == pytest.approx(10.0)
            assert pn.tool.currentData() == op.ToolId != ""         # 面铣的刀下拉框原来是空的，应用会把刀清掉
            pn.fc_cr.setValue(4.0)
            assert pn.apply() is True, pn.status.text()
            assert op.FaceCornerR == pytest.approx(4.0)
            PN._close()
    finally:
        App.closeDocument(doc.Name)
