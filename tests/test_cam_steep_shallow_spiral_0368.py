"""ADR-0368：陡缓分区缓区等残高——连续螺旋、偏置倒圆、交汇处补刀在缓区里真起作用（对标清单 B5、B6）"""

from __future__ import annotations

import json

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import heightfield
from tests.verification import record, record_verdict

BALL = {"kind": "ballend", "d": 6.0}


def _part():
    """60 × 60 方底板上 (30, 30) 一个 R20、坡 45° 往上收的圆台（顶 R8 平台，高 12）：圆台侧面陡、底板和顶台缓"""
    def f(X, Y):
        r = np.hypot(X - 30, Y - 30)
        return np.clip(20 - r, 0, 12)
    return F.Mesh(heightfield(f, (0, 0), (60, 60), 120))


def _run(**kw):
    M = _part()
    c = F.Cutter.from_spec(BALL)
    r = F.steep_shallow(M, c, (2, 2), (58, 58), stepover=1.5, stepdown=1.0, threshold_deg=30.0, floor=0.0,
                        shallow_type="scallop", **kw)
    return M, c, r


def test_shallow_spiral():
    """连续螺旋：缓区等残高的圈少一大截（接成螺旋），陡区照旧接；所有刀路不过切"""
    M, c, a = _run()
    _, _, b = _run(continuous=True)
    assert b["shallow_spirals"] >= 1 and a["shallow_spirals"] == 0
    ratio = len(b["shallow"]) / len(a["shallow"])        # 缓区是方底板的环带 + 顶台：两边往里推的圈有些对不上一一，接不成螺旋的照旧
    assert ratio <= 0.7
    assert F.check(M, c, b["shallow"] + b["steep"], 0.01, floor=0.0) == []
    record(("陡缓分区缓区连续螺旋：缓区刀路条数 / 一圈圈时", "steep-shallow shallow spiral: shallow path count / ring-by-ring"),
           ratio, 0.0, tol=0.7, rel=False, unit="1", formula="≤ 0.7")


def test_shallow_smooth_and_junction():
    """缓区等残高的偏置倒圆真起作用：外圈改了（最大偏移 > 0.2 mm）、每点离原圈不超过倒圆距离 1 mm（+ 网格步长）；
    交汇处补刀：缓区多出圈；都不过切（倒圆的曲率效果见 test_cam_scallop_0270）"""
    M, c, a = _run()
    _, _, s = _run(smooth=1.0)
    outer = lambda r: max(r["shallow"], key=lambda P: float(np.ptp(P[:, 0]) + np.ptp(P[:, 1])))
    A, S = outer(a)[:, :2], outer(s)[:, :2]
    dev = float(np.sqrt(((S[:, None, :] - A[None, :, :]) ** 2).sum(-1)).min(1).max())
    assert 0.2 < dev <= 1.0 + 0.1
    record_verdict(("陡缓分区缓区偏置倒圆起作用：外圈偏移在 0.2–1.1 mm（倒圆距离 1 mm）",
                    "steep-shallow shallow smooth offsets take effect: outer ring moved 0.2–1.1 mm (smooth 1 mm)"),
                   "pass" if 0.2 < dev <= 1.1 else f"{dev:.3f}", "pass")
    _, _, j = _run(junction=True)
    assert len(j["shallow"]) > len(a["shallow"])
    assert F.check(M, c, s["shallow"] + j["shallow"], 0.01, floor=0.0) == []


@pytest.mark.freecad
def test_fc_steep_shallow_spiral_end_to_end():
    """整步：陡缓分区（缓区等残高）勾连续螺旋 → 注释写“缓区连续螺旋”，计算没有错误级检查"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("ss0368")
    try:
        base = Part.makeBox(80, 60, 5)
        cone = Part.makeCone(20, 8, 12, App.Vector(40, 30, 5))
        m = doc.addObject("Part::Feature", "Boss")
        m.Shape = base.fuse(cone).removeSplitter()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        op = CO.add_op(CO.setups(job)[0], "steep_shallow")
        op.StepOver, op.ShallowType, op.Continuous = 1.0, "scallop", True
        CO.regenerate(op)
        txt = " ".join(x.get("text", "") for x in json.loads(op.Moves) if x.get("t") == "comment")
        assert "缓区连续螺旋" in txt, txt
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
    finally:
        App.closeDocument(doc.Name)
