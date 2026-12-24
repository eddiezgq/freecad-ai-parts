"""ADR-0307：车削轮廓直接用截面的顶点（wenquest-cad 平缝机实战卡点 61）。

原来每 0.05 mm 取一条水平线求交，台阶面成了斜线（上轴 LS-101 差 0.044 mm）：R0.4 刀片报残留 0.136、R0.2 报过切 0.013，都不放行。
"""

from __future__ import annotations

import itertools
import math

import pytest

pytestmark = pytest.mark.freecad


def _rev(pts):
    import FreeCAD as App
    import Part

    V = App.Vector
    poly = Part.makePolygon([V(x, 0, z) for x, z in pts] + [V(pts[0][0], 0, pts[0][1])])
    return Part.Face(poly).revolve(V(0, 0, 0), V(0, 0, 1), 360)


def _upper_shaft():
    from tests.test_fc_cam_ls_fixes_0292 import _upper_shaft as f

    return f()


def test_outer_profile_shoulders_vertical_and_arcs_on_radius():
    """上轴：台阶面是同一个 t 上的两个直径；R0.5 圆角的点都在圆弧上（半径差 ≤ 1e-4），弦高 ≤ 0.002"""
    from freecad_addon.fc import cam_doc

    prof = cam_doc.turn_features(_upper_shaft())["profile"]
    assert prof[0] == pytest.approx([0, 9], abs=1e-4) and prof[1] == pytest.approx([0.5, 10], abs=1e-4)
    # 台阶面（圆角顶 → 外缘倒角起点 / 外圆）：t = 22、32、247、257
    want = {22.0: (11.0, 11.4), 32.0: (13.0, 16.0), 247.0: (16.0, 13.0), 257.0: (11.4, 11.0)}
    got = {a[0]: (a[1], b[1]) for a, b in itertools.pairwise(prof) if a[0] == b[0]}
    assert set(got) == set(want)
    for t, (da, db) in want.items():
        assert got[t] == pytest.approx((da, db), abs=2e-4), t
    c = (21.5, 5.5)                                          # 第一处圆角：圆心 (21.5, 半径 5.5)，R0.5
    arc = [(t, d / 2) for t, d in prof if 21.5 - 1e-6 <= t <= 22 + 1e-6 and d <= 11 + 1e-4]
    assert len(arc) >= 5
    for t, r in arc:
        assert math.hypot(t - c[0], r - c[1]) == pytest.approx(0.5, abs=1e-4)
    for (t0, r0), (t1, r1) in itertools.pairwise(arc):
        assert 0.5 - math.hypot((t0 + t1) / 2 - c[0], (r0 + r1) / 2 - c[1]) <= 0.0021


def test_outer_profile_shoulder_position_off_grid():
    """台阶在 z = 10.123（不在 0.05 的格子上）、两端倒角不等：位置还是准的"""
    from freecad_addon.fc import cam_doc

    prof = cam_doc.outer_profile(_rev([(0, 0), (9, 0), (10, 1), (10, 10.123), (6, 10.123), (6, 19.7), (5.7, 20), (0, 20)]))
    want = [[0, 18], [1, 20], [10.123, 20], [10.123, 12], [19.7, 12], [20, 11.4]]
    assert len(prof) == len(want)
    for p, w in zip(prof, want, strict=True):
        assert p == pytest.approx(w, abs=1e-4)


def test_outer_profile_groove_filled():
    """退刀槽按两边较小的直径填平：槽 4 宽、底 Ø26，左 Ø30、右 Ø40 → 槽处 Ø30，台阶在 t = 40"""
    from freecad_addon.fc import cam_doc

    sh = _rev([(0, 0), (15, 0), (15, 36), (13, 36), (13, 40), (20, 40), (20, 99), (19, 100), (0, 100)])
    prof = cam_doc.outer_profile(sh, [{"z": -60.0, "width": 4.0, "d": 26.0}])
    want = [[0, 30], [40, 30], [40, 40], [99, 40], [100, 38]]
    assert len(prof) == len(want)
    for p, w in zip(prof, want, strict=True):
        assert p == pytest.approx(w, abs=1e-4)


def test_bore_profile_shoulder_vertical():
    """内孔：Ø22 倒角 → Ø20 深 12.34 → 台阶 → Ø16 到底 26，台阶面竖直"""
    from freecad_addon.fc import cam_doc

    prof = cam_doc.bore_profile(_rev([(0, 0), (20, 0), (20, 30), (11, 30), (10, 29), (10, 17.66), (8, 17.66), (8, 4), (0, 4)]))
    want = [[0, 22], [-1, 20], [-12.34, 20], [-12.34, 16], [-26, 16]]
    assert len(prof) == len(want)
    for p, w in zip(prof, want, strict=True):
        assert p == pytest.approx(w, abs=1e-4)


def test_upper_shaft_default_insert_releases():
    """上轴用规则起草的缺省刀片直接出程序：检查清单里没有错误（原来报残留 0.136 mm）"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("ls101")
    try:
        m = doc.addObject("Part::Feature", "Shaft")
        m.Shape = _upper_shaft()
        doc.recompute()
        job = CO.new_job(doc, m, "turn")
        CO.draft(job)
        for s in CO.setups(job):
            for o in CO.ops(s):
                CO.confirm(o)
        r = CO.calculate(job)
        errs = [c["text"] for p in r["data"]["programs"] for c in p["checks"] if c["level"] == "error"]
        assert not errs, errs
    finally:
        App.closeDocument(doc.Name)
