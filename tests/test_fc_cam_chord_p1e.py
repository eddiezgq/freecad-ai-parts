"""M49 P1 包 E 的 FreeCAD 一侧（书 10 章③、13 章②、21 章①）：FreeCAD 偏置精度显式设、算完恢复、写进程序；
外轮廓刀心折线（量线段，不量折点）离零件不小于刀具半径 − 0.001；侧刃铣直纹线条数按弦高定。"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from analysis.cam import tools as TL

pytestmark = pytest.mark.freecad
LIB = TL.load()


def _seg_to_rect(p, q, x0, y0, x1, y1):
    """线段 pq 到矩形（实心）的最短距离：采样 41 点（每段很短，足够）"""
    best = math.inf
    for t in np.linspace(0, 1, 41):
        x, y = p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])
        dx, dy = max(x0 - x, 0.0, x - x1), max(y0 - y, 0.0, y - y1)
        best = min(best, math.hypot(dx, dy))
    return best


def test_profile_centre_path_keeps_radius_and_precision_restored():
    pytest.importorskip("FreeCAD")
    import Part
    import Path

    from freecad_addon.fc import cam_fc

    shape = Part.makeBox(100, 60, 10)
    em = TL.get(LIB, "EM10")
    Path.Area.setDefaultParams(Accuracy=0.1, Deflection=0.1)          # 上一次运行、界面留下的状态
    try:
        prog, _stock = cam_fc.program(shape, [{"type": "profile", "tool": em, "number": 1, "rpm": 4000, "feed_mm_min": 600,
                                               "plunge_mm_min": 200, "step_down_mm": 10, "lead": False}])
        p = Path.Area.getDefaultParams()
        assert (p["Accuracy"], p["Deflection"]) == (0.1, 0.1)          # 算完恢复
    finally:
        Path.Area.setDefaultParams(Accuracy=0.01, Deflection=0.01)
    assert prog["fc_precision"]["area_accuracy_mm"] == cam_fc.AREA_ACCURACY
    mv = prog["ops"][0]["moves"]
    zmin = min(m["z"] for m in mv if m["t"] == "feed")
    pts = [(m["x"], m["y"]) for m in mv if m["t"] == "feed" and abs(m["z"] - zmin) < 1e-9]
    worst = min(_seg_to_rect(a, b, 0, 0, 100, 60) for a, b in itertools.pairwise(pts))
    assert worst >= 5.0 - 0.001, worst


def test_ruling_count_follows_chord_tolerance():
    """Ø20 凸台侧面、刀具 R5：间距 ≤ √(8·0.01·ρ)，原来按周长 / 4 只有 16 条"""
    pytest.importorskip("FreeCAD")
    import Part

    from freecad_addon.fc import cam_5axis as C5

    cyl = Part.makeCylinder(10, 20)
    face = next(f for f in cyl.Faces if type(f.Surface).__name__ == "Cylinder")
    n = C5.ruling_count(face, 5.0)
    need = math.ceil(2 * math.pi * 10 / math.sqrt(8 * 0.01 * 10)) + 1
    assert n >= need and n > 16
