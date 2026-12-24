"""ADR-0305：面铣回字形从里往外 + 沿刀路斜线下刀（对标清单 A1）"""
import math
from itertools import pairwise

import numpy as np
import pytest

from freecad_addon.fc import cam_fc
from tests.test_cam_face_patterns_0285 import BOX, SPEC, _sim

SO = {**SPEC, "pattern": "spiral_out", "finish_step_mm": 0.0}


def _area(lp):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in pairwise(lp)) / 2


def _check_entries(mv, deg, top=2.0):
    """竖直往下的进给只在空中：终点不低于此前切到的最低面（第一层 = 毛坯顶面）；斜线段斜度 ≤ 设定角"""
    low = top
    for a, b in pairwise(mv):
        if b["t"] == "feed" and b["z"] < a["z"] - 1e-9:
            L = math.hypot(b["x"] - a["x"], b["y"] - a["y"])
            if L < 1e-9:
                assert b["z"] >= low - 1e-6, (a, b, low)
            else:
                assert (a["z"] - b["z"]) / L <= math.tan(math.radians(deg)) + 1e-6
        if b["t"] == "feed":
            low = min(low, b["z"])


@pytest.mark.parametrize("cr", [0.0, 15.0])
def test_inside_out_cover_order_climb(cr):
    """120 × 100、φ50、行距 70 %：仿真铣满；第一刀走中线；之后每圈逆时针、一圈比一圈大；刀位集合与从外往里相同"""
    from tests.verification import record

    spec = {**SO, "corner_r_mm": cr}
    mv = cam_fc.face_moves(spec, BOX, 2.0)
    dev = float(np.abs(_sim(mv)).max())
    assert dev < 0.01
    if cr == 0.0:
        record(("面铣回字形从里往外铣满（120×100、φ50、行距 70 %）", "Face spiral inside-out full coverage (120×100, φ50, 70 % stepover)"),
               dev, 0.0, tol=0.01, rel=False, unit="mm", formula="仿真高度图最大残留 = 0")
    loops = cam_fc._face_spiral(*BOX, 50.0, 35.0, cr)
    path = cam_fc.face_inside_out_path(loops)
    c = loops[-1]
    assert {path[0], path[1]} == {c[0], c[1]}
    rings = [lp[::-1] for lp in loops[-2::-1]]
    sizes = []
    for lp in rings:
        assert _area(lp) > 0                                    # 逆时针
        xs = [p[0] for p in lp]
        sizes.append(max(xs) - min(xs))
    assert all(b > a for a, b in pairwise(sizes))               # 由里往外
    out_pts = {(round(x, 9), round(y, 9)) for lp in loops for x, y in lp}
    assert {(round(x, 9), round(y, 9)) for x, y in path} == out_pts


@pytest.mark.parametrize("deg", [2.0, 5.0])
def test_ramp_entry_angle(deg):
    """每层沿刀路斜线下刀：斜度 ≤ 设定角，没有在料里的直插；两层都下到深度"""
    mv = cam_fc.face_moves({**SO, "link": {"ramp_deg": deg}}, BOX, 2.0)
    _check_entries(mv, deg)
    zs = sorted({round(m["z"], 6) for m in mv if m["t"] == "feed"}, reverse=True)
    assert zs[-1] == 0.0 and 1.0 in zs
    assert float(np.abs(_sim(mv)).max()) < 0.01


def test_square_and_tiny_stock():
    """方形毛坯（中线长度 0）、小毛坯（刀路短，斜线要折返）都能下到深度、铣满"""
    sq = (0.0, 0.0, 100.0, 100.0)
    mv = cam_fc.face_moves(SO, sq, 2.0)
    _check_entries(mv, 2.0)
    assert float(np.abs(_sim(mv, box=sq)).max()) < 0.01
    tiny = (0.0, 0.0, 14.0, 12.0)
    sp = {**SO, "tool": {"kind": "endmill", "diameter_mm": 10.0}, "step_down_mm": 2.0}
    mv = cam_fc.face_moves(sp, tiny, 2.0)
    path = cam_fc.face_inside_out_path(cam_fc._face_spiral(*tiny, 10.0, 7.0))
    total = sum(math.dist(a, b) for a, b in pairwise(path))
    assert total < 2.0 / math.tan(math.radians(2.0))            # 斜线比整条刀路还长：要折返
    _check_entries(mv, 2.0)
    assert float(np.abs(_sim(mv, d=10.0, box=tiny)).max()) < 0.01


def test_ramp_walk_standard():
    """斜线折返：直线长 10、下 1 mm、2° → 水平走 1/tan2° ≈ 28.64，来回 2 个半趟，终点在离起点 8.64 处"""
    w = cam_fc.ramp_walk([(0.0, 0.0), (10.0, 0.0)], 1.0, math.tan(math.radians(2.0)))
    need = 1.0 / math.tan(math.radians(2.0))
    assert w[-1][1] == pytest.approx(1.0)
    assert w[-1][0][0] == pytest.approx(need - 20.0)
    assert [q for q, _ in w[:-1]] == [(10.0, 0.0), (0.0, 0.0)]
    assert cam_fc.ramp_walk([(0.0, 0.0), (0.0, 0.0)], 1.0, 0.1) == []


@pytest.mark.freecad
def test_fc_op_inside_out_and_panel():
    """FreeCAD：FacePattern = spiral_out 写进刀路规格（转角半径也写）、整件计算出程序；面板下拉框有这个选项、应用写回"""
    import os
    from pathlib import Path

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_cam_finish3d_ui_0173 import _cavity

    doc = App.newDocument("face0305")
    doc.UndoMode = 1
    try:
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
        job.StockTop = 1.0
        s = CO.setups(job)[0]
        op = CO.add_op(s, "face")
        op.FacePattern = "spiral_out"
        op.FaceCornerR = 8.0
        sp = CO._mill_spec(job, op)
        assert sp["pattern"] == "spiral_out" and sp["corner_r_mm"] == pytest.approx(8.0)
        CO.confirm(op)
        res = CO.calculate(job)
        p = res["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        if os.environ.get("DISPLAY"):
            import FreeCADGui

            FreeCADGui.showMainWindow()
            from freecad_addon.gui import cam_tree_panels as PN

            op.FacePattern = "spiral"
            pn = PN.edit(op)
            i = pn.fc_pat.findData("spiral_out")
            assert i >= 0
            pn.fc_pat.setCurrentIndex(i)
            assert pn.apply() is True, pn.status.text()
            assert op.FacePattern == "spiral_out"
            PN._close()
    finally:
        App.closeDocument(doc.Name)
