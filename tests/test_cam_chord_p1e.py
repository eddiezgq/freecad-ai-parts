"""M49 P1 包 E：弦高与段中过切（书 10 章③、13 章②、14 章②、15 章④、20 章⑤、21 章①③④）——圆弧拆线用割线、
侧刃铣刀具按平底量、封闭直纹面成环、直纹线条数按弦高容差（FreeCAD 一侧的精度参数见 test_fc_cam_chord_p1e.py）。"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from analysis.cam import fiveaxis as FA
from freecad_addon.fc import cam_fc
from tests.verification import record


@pytest.mark.parametrize("r", [5.0, 60.0])
def test_arc_polyline_is_secant_not_inscribed(r):
    """书 10 章③(b)：圆弧拆线原来全是内接弦（外轮廓、绕岛时切进零件最多一个弦高）；现在中间折点外移，
    折线在真圆弧两侧各偏一半弦高——到圆心的距离在 r ± ARC_SAG/2 之内，两侧都有"""
    mv = cam_fc._arc((r, 0.0, 0.0), (0.0, r, 0.0), (0.0, 0.0), False, 100.0)
    pts = [(r, 0.0)] + [(m["x"], m["y"]) for m in mv]
    worst_in, worst_out = 0.0, 0.0
    for (x0, y0), (x1, y1) in itertools.pairwise(pts):
        for t in np.linspace(0, 1, 21):
            d = math.hypot(x0 + t * (x1 - x0), y0 + t * (y1 - y0)) - r
            worst_in, worst_out = min(worst_in, d), max(worst_out, d)
    record((f"R{r:g} 圆弧拆线最大切进", f"R{r:g} arc polyline: deepest inside"), -worst_in, cam_fc.ARC_SAG / 2, tol=cam_fc.ARC_SAG / 2 + 1e-12,
           unit="mm", formula="r' = r·2/(1 + cos(h/2)); |dev| ≤ sag/2")
    assert -worst_in <= cam_fc.ARC_SAG / 2 + 1e-9 and worst_out <= cam_fc.ARC_SAG / 2 + 1e-9
    assert worst_out > 0.2 * cam_fc.ARC_SAG / 2                     # 确实有外侧（不是内接弦）


def test_swarf_tool_measured_with_flat_end():
    """书 21 章③：刀具按平底立铣刀量（侧面 + 端面），不再当两头半球。刀轴竖直、刀尖在原点、R5：
    刀尖正下方 1 mm 的点离刀具 1 mm；侧面外 1 mm、刀尖下 1 mm 的点离刀具 √2 mm（原来按半球量：6 − √26 偏小）"""
    tips, axes = np.array([[0.0, 0.0, 0.0]]), np.array([[0.0, 0.0, 1.0]])
    pts = np.array([[2.0, 0.0, -1.0], [6.0, 0.0, -1.0], [6.0, 0.0, 3.0]])
    d, _ = FA._line_dist(pts, tips, axes, 50.0, 5.0)
    gap = d - 5.0
    record(("平底立铣刀到刀尖斜下方点的距离", "flat end mill: distance to a point below and outside the tip"), float(gap[1]), math.sqrt(2.0),
           tol=1e-12, unit="mm", formula="hypot(ρ − R, s)")
    assert gap == pytest.approx([1.0, math.sqrt(2.0), 1.0], abs=1e-12)


def test_closed_ruled_surface_seam_is_continuous():
    """书 21 章④：封闭面（首末点重合）成环算法向：接缝处的刀位与其他刀位一样落在 r + R 上（原来首末单边差分，偏 12 µm 级）"""
    n, r, R = 37, 10.0, 3.0
    ang = np.linspace(0, 2 * math.pi, n)
    b = np.c_[r * np.cos(ang), r * np.sin(ang), np.zeros(n)]
    t = b + [0.0, 0.0, 20.0]
    nr = np.c_[np.cos(ang), np.sin(ang), np.zeros(n)]
    tips, _ = FA.swarf(b, t, R, normals=nr, closed=True)
    dev = np.abs(np.hypot(tips[:, 0], tips[:, 1]) - (r + R))
    assert dev.max() < 1e-9
    tips0, _ = FA.swarf(b, t, R, normals=nr)
    assert abs(np.hypot(*tips0[0, :2]) - (r + R)) > 1e-3             # 不传 closed：接缝偏
