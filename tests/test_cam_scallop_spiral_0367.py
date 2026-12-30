"""ADR-0367：等残高连续螺旋（对标清单 B6，对照 PowerMill 三维偏置的螺旋）"""

from __future__ import annotations

import json

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import heightfield
from tests.verification import record, record_verdict

BALL = {"kind": "ballend", "d": 6.0}
SO = 1.5


def _dome():
    """60 × 60 底板上 (30, 30) 一个 R20 半球"""
    return F.Mesh(heightfield(lambda X, Y: np.sqrt(np.maximum(0, 400.0 - (X - 30) ** 2 - (Y - 30) ** 2)), (0, 0), (60, 60), 120))


def _run(**kw):
    M = _dome()
    c = F.Cutter.from_spec(BALL)
    return M, c, F.scallop(M, c, (2, 2), (58, 58), stepover=SO, floor=0.0, **kw)


def _rev_gap(S):
    """螺旋上每点到“转一整圈后”那一点的三维距离（只看半球上 r 4–17 mm、圈是同心圆的地方）"""
    xy = S[:, :2] - 30
    th = np.unwrap(np.arctan2(xy[:, 1], xy[:, 0]))
    if th[-1] < th[0]:
        th = -th
    ok = th <= th[-1] - 2 * np.pi
    q = np.column_stack([np.interp(th[ok] + 2 * np.pi, th, S[:, k]) for k in range(3)])
    d = np.linalg.norm(q - S[ok], axis=1)
    r = np.hypot(*xy[ok].T)
    return d[(r > 4) & (r < 17)]


def _ring_gap(paths, lv):
    """一圈圈时相邻两圈的最大距离（同样只看 r 4–17 mm）"""
    by: dict[int, list] = {}
    for P, k in zip(paths, lv, strict=True):
        by.setdefault(k, []).append(P)
    worst = 0.0
    for k, ring in by.items():
        if k + 1 not in by:
            continue
        A, B = np.vstack(ring), np.vstack(by[k + 1])
        ra = np.hypot(*(A[:, :2] - 30).T)
        A = A[(ra > 4) & (ra < 17)]
        if len(A):
            worst = max(worst, float(np.sqrt(((A[:, None, :] - B[None, :, :]) ** 2).sum(-1)).min(1).max()))
    return worst


def test_spiral_one_path_no_gouge():
    """半球件：一圈圈 25 条 → 连续螺旋 1 条（一次下刀）；不过切；相邻两圈的间距不比一圈圈时稀（≤ 一圈圈的最大间距 + 0.05），也不小于行距"""
    M, c, rings = _run()
    _, _, sp = _run(spiral=True)
    assert len(rings["paths"]) > 20 and len(sp["paths"]) == 1 and sp["spirals"] == 1
    assert F.check(M, c, sp["paths"], 0.01, floor=0.0) == []
    d = _rev_gap(sp["paths"][0])
    ref = _ring_gap(rings["paths"], rings["level"])
    assert d.min() >= SO - 0.02 and d.max() <= ref + 0.05
    record(("等残高连续螺旋：半球上相邻两圈最大间距 − 一圈圈的最大间距", "scallop spiral: max revolution gap minus max ring gap on dome"),
           float(d.max()) - ref, 0.0, tol=0.05, rel=False, unit="mm", formula="≤ 0.05")
    record_verdict(("等残高连续螺旋：半球件一次下刀", "scallop spiral: one plunge on dome"), len(sp["paths"]), 1)


def test_spiral_direction_and_order():
    """顺铣从外往里：螺旋顺时针转；从里往外：整条倒着走（逆时针、从中心起）；往复 + 螺旋报错"""
    _, _, a = _run(spiral=True, direction="climb")
    _, _, b = _run(spiral=True, direction="climb", order="inside_out")

    def turn(S):
        xy = S[:, :2] - 30
        return float(np.unwrap(np.arctan2(xy[:, 1], xy[:, 0]))[-1] - np.arctan2(xy[0, 1], xy[0, 0]))
    sa, sb = a["paths"][0], b["paths"][0]
    assert turn(sa) < 0 and turn(sb) > 0
    assert np.hypot(*(sa[0, :2] - 30)) > np.hypot(*(sa[-1, :2] - 30))
    assert np.hypot(*(sb[0, :2] - 30)) < np.hypot(*(sb[-1, :2] - 30))
    with pytest.raises(ValueError, match="不能往复"):
        _run(spiral=True, direction="both")


def test_spec_spiral():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    assert CO.scallop_spec(SimpleNamespace(Label="等残高", ScallopSpiral=True))["scallop_spiral"] is True
    assert "scallop_spiral" not in CO.scallop_spec(SimpleNamespace(Label="等残高"))
    with pytest.raises(CO.CamObjError, match="不能往复"):
        CO.scallop_spec(SimpleNamespace(Label="等残高", ScallopSpiral=True, ScallopDir="both"))
    assert "ScallopSpiral" in CO.SCALLOP_PROPS


@pytest.mark.freecad
def test_fc_scallop_spiral_end_to_end():
    """整步：圆顶件等残高连续螺旋 → 注释写“连续螺旋”，计算没有错误级检查；复制工序带上"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("sc0365")
    try:
        blk = Part.makeBox(80, 60, 20)
        m = doc.addObject("Part::Feature", "Dome")
        m.Shape = blk.common(Part.makeSphere(60, App.Vector(40, 30, -40))).removeSplitter()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        op = CO.add_op(CO.setups(job)[0], "scallop")
        op.StepOver, op.ScallopSpiral = 1.0, True
        CO.regenerate(op)
        txt = " ".join(x.get("text", "") for x in json.loads(op.Moves) if x.get("t") == "comment")
        assert "连续螺旋" in txt, txt
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        assert CO.copy_op(op).ScallopSpiral is True
    finally:
        App.closeDocument(doc.Name)
