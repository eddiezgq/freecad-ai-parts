"""刀具与刀柄的图形化编辑（ADR-0324，对标清单 E1）：画出来的刃部就是仿真用的形状；剖面取刀柄外包络；刀柄外形的毛病提示。"""

from __future__ import annotations

import copy
import itertools
import json
import math
from pathlib import Path

import numpy as np

from analysis.cam import dexel as DX
from freecad_addon.core import cam_tool_outline as O
from freecad_addon.fc.cam_fc import sim_tool
from tests.verification import record, record_verdict

EX = json.loads((Path(__file__).resolve().parents[1] / "analysis/cam/tools_example.json").read_text(encoding="utf-8"))["tools"][0]


def test_cutter_outline_is_the_simulated_shape():
    """平底、球头、牛鼻、钻头、倒角刀、锥度刀：画出的刃部顶点就是仿真刀具（dexel.Tool）截圆锥的端点，球头弧上的点都精确在刀尖球面上"""
    cases = [{"kind": "flat_endmill"}, {"kind": "ball_endmill"}, {"kind": "bull_endmill", "corner_radius_mm": 2.0},
             {"kind": "drill"}, {"kind": "chamfer_mill", "tip_angle_deg": 90.0, "tip_diameter_mm": 1.0},
             {"kind": "taper_endmill", "taper_half_angle_deg": 5.0}]
    worst = 0.0
    for c in cases:
        t = {**copy.deepcopy(EX), **c}
        ol = O.outline(t)
        spec = sim_tool(t, 1)
        spec["L"] = t["flute_length_mm"]
        dt = DX.Tool.from_spec(spec)
        pts = np.array(ol["cutter"][1:-1] if ol["cutter"][0][0] == 0.0 and dt.sphere is None and dt.frusta[0][2] > 0 else ol["cutter"][:-1])
        ring = np.array(sorted({(round(r, 12), round(z, 12)) for z0, z1, r0, r1 in dt.frusta for r, z in ((r0, z0), (r1, z1))}, key=lambda p: (p[1], p[0])))
        if dt.sphere:
            cz, rr = dt.sphere
            arc = pts[pts[:, 1] <= cz + 1e-12]
            worst = max(worst, float(np.abs(np.hypot(arc[:, 0], arc[:, 1] - cz) - rr).max()))
            pts = pts[pts[:, 1] >= cz - 1e-12]
        for r, z in ring:
            worst = max(worst, float(np.min(np.hypot(pts[:, 0] - r, pts[:, 1] - z))))
        assert ol["cutter"][0][0] == 0.0 and ol["cutter"][-1][0] == 0.0
    assert worst < 1e-9
    record(("刀具图形：画出的刃部顶点与仿真刀具形状的最大差（6 种刀）", "tool drawing: max difference between drawn cutter vertices and the simulated tool (6 kinds)"),
           worst, 0.0, tol=1e-9, rel=False, unit="mm", formula="dexel.Tool")


def test_outline_parts_and_notes():
    ol = O.outline(EX)
    assert ol["cutter"] == [(0.0, 0.0), (5.0, 0.0), (5.0, 22.0), (0.0, 22.0)]
    assert ol["shank"] == [(0.0, 22.0), (5.0, 22.0), (5.0, 35.0), (0.0, 35.0)]
    assert ol["holder"] == [(0.0, 35.0), (17.5, 35.0), (17.5, 70.0), (31.75, 70.0), (31.75, 110.0), (0.0, 110.0)]
    assert ol["notes"] == [] and ol["dims"]["diameter_mm"] == 10.0
    t = {k: v for k, v in EX.items() if k not in ("holder", "shank_diameter_mm")}
    ol = O.outline(t)
    assert ol["holder"] == [] and ol["shank"] == [] and len(ol["notes"]) == 2
    ol = O.outline({"id": "x", "kind": "flat_endmill"})
    assert ol["cutter"] == [] and "直径" in ol["notes"][0]


def test_envelope_profile():
    """BT40-ER32 样子的剖面（带内孔线、端面线）取外包络；锥面与圆柱相交处是拐点；台阶同一 z 两个点"""
    segs = [((17.5, 35), (17.5, 70)), ((17.5, 70), (31.75, 70)), ((31.75, 70), (31.75, 110)), ((31.75, 110), (0, 110)),
            ((0, 35), (17.5, 35)), ((5, 35), (5, 110)), ((0, 35), (0, 110))]
    assert O.envelope_profile(segs) == [[17.5, 35.0], [17.5, 70.0], [31.75, 70.0], [31.75, 110.0]]
    assert O.envelope_profile([((10, 0), (30, 40)), ((20, 0), (20, 40))]) == [[20.0, 0.0], [20.0, 20.0], [30.0, 40.0]]
    pts = [(10 + 2 * math.cos(a), 50 + 2 * math.sin(a)) for a in np.linspace(-math.pi / 2, math.pi / 2, 9)]
    arc = list(itertools.pairwise(pts))
    env = O.envelope_profile([((8, 0), (8, 48)), *arc, ((8, 52), (8, 80))])
    assert env[0] == [8.0, 0.0] and env[-1] == [8.0, 80.0] and max(r for r, _ in env) == 12.0
    assert O.envelope_profile([((1, 5), (3, 5))]) == []
    record_verdict(("刀柄外形：剖面线段取外包络（内孔线不算、相交处拐点、台阶两点）", "holder profile: outer envelope of section segments"), True, True)


def test_check_profile():
    assert O.check_profile(EX) == []
    bad = copy.deepcopy(EX)
    bad["holder"]["profile_mm"] = [[17.5, 30.0], [17.5, 70.0]]
    assert any("比伸出长" in m for m in O.check_profile(bad))
    bad["holder"]["profile_mm"] = [[17.5, 40.0], [17.5, 35.0]]
    assert any("往回走" in m for m in O.check_profile(bad))
    bad["holder"]["profile_mm"] = [[4.0, 35.0], [4.0, 60.0]]
    assert any("刀杆半径" in m for m in O.check_profile(bad))
    bad["holder"]["profile_mm"] = [[4.0, 35.0]]
    assert O.check_profile(bad) == ["刀柄外形至少要两个点"]
    assert O.check_profile({"id": "x"}) == []
